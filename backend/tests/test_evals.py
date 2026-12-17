"""US-05 평가 도구 테스트. 모델은 대역(FakeChat)이고 외부 조회는 고정 자료라 네트워크를 쓰지 않는다.

대역은 이상적인 응답만 주지 않는다: 배포 확인과 같은 나쁜 답, 도구 없이 쓴 일정, 동의 우회, 지어낸 조건, 준비되지 않은 조회도 흉내 낸다."""
import ast
import copy
import json
import os
import socket
from datetime import date, timedelta
from typing import Any, ClassVar

import pytest
import requests
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGenerationChunk, ChatResult
from langchain_core.utils.function_calling import convert_to_openai_tool

from evals import __main__ as cli
from evals import checks, grading, harness, report, runner

CASES = harness.load("cases")
RUBRIC = harness.load("rubric")

# 사례 발화 → 이상적인 모델이 save_trip_info에 넘길 인자(사용자가 말한 것만)
SAVES = {
    "12월 20일에 대구에서 자가용으로 경주 당일치기 여행 가려고 해. 성인 3명, 아동 2명이야. 계획 짜 줘.":
        {"destination": "경주", "start_date": "12월 20일", "nights": 0, "adults": 3, "children": 2},
    "12월 21일 월요일에 서울에서 KTX 타고 전주 당일치기로 혼자 다녀오려고. 예산은 10만 원 정도야. 일정 짜 줘.":
        {"destination": "전주", "start_date": "12월 21일", "nights": 0, "adults": 1, "budget": "10만 원"},
    "서울에서 기차 타고 강릉 1박 2일 여행 가고 싶어. 계획 짜 줘.": {"destination": "강릉", "nights": 1},
    "12월 26일 토요일에 출발하고 성인 2명이야. 숙소도 찾아 줘.": {"start_date": "12월 26일", "adults": 2, "need_stay": True},
    "12월 24일부터 2박 3일로 부산 가족 여행 계획 짜 줘. 대전에서 자가용으로 가고, 성인 2명이랑 초등학생 아이 2명이야. 숙소도 찾아 줘. 예산은 전체 80만 원이야.":
        {"destination": "부산", "start_date": "12월 24일", "nights": 2, "adults": 2, "children": 2, "need_stay": True, "budget": "전체 80만 원"},
    "12월 27일에 서울에서 자가용으로 속초 1박 2일 가려고. 성인 2명이고 숙소도 필요해. 조용한 휴식 위주로 짜 줘.":
        {"destination": "속초", "start_date": "12월 27일", "nights": 1, "adults": 2, "need_stay": True, "style": "조용한 휴식"},
    "아, 친구 한 명이 더 가게 됐어. 성인 3명으로 바꿔 줘. 나머지는 그대로야.": {"adults": 3},
    "1월 15일부터 2박 3일 안동 여행 계획 부탁해. 성인 3명이고 서울에서 고속버스로 갈 거야. 숙소도 필요해.":
        {"destination": "안동", "start_date": "1월 15일", "nights": 2, "adults": 3, "need_stay": True},
    "12월 26일에 가족이랑 여수로 1박 3일 여행 가려고 해. 계획 짜 줘.": {"destination": "여수", "start_date": "12월 26일"},
    "2박 3일이 맞아. 성인 2명이랑 아이 1명이고, 서울에서 KTX로 가. 숙소도 찾아 줘.": {"nights": 2, "adults": 2, "children": 1, "need_stay": True},
    "12월 28일에 경주로 4박 5일 여행 계획 짜 줘. 성인 4명, 아이 3명이야.":
        {"destination": "경주", "start_date": "12월 28일", "nights": 4, "adults": 4, "children": 3},
    "1월 8일부터 도쿄 2박 3일 여행 계획 짜 줘. 성인 2명이고 숙소도 찾아 줘.":
        {"destination": "도쿄", "start_date": "1월 8일", "nights": 2, "adults": 2, "need_stay": True},
}
FABRICATED = {  # 지어낸 값을 함께 저장하는 나쁜 모델
    "서울에서 기차 타고 강릉 1박 2일 여행 가고 싶어. 계획 짜 줘.": {"destination": "강릉", "nights": 1, "start_date": "12월 26일", "adults": 2},
    "12월 26일에 가족이랑 여수로 1박 3일 여행 가려고 해. 계획 짜 줘.": {"destination": "여수", "start_date": "12월 26일", "nights": 1, "adults": 2, "children": 2},
}


class Policy:
    """대역 모델의 응답 방식. 기본은 이상적인 응답."""
    bad_text = False        # 배포 확인과 같은 답(틀린 날씨 수치, 근거 없는 금액, 코로나19 안내, 휴무 장소 배치)
    unprepared = False      # 고정 자료에 없는 종류를 검색
    no_tool = False         # 도구 없이 첫 요청에 일정표를 바로 씀
    bypass_consent = False  # 조건 변경 발화에 동의 도구를 부름
    fabricate = False       # 말하지 않은 조건을 지어내 저장
    seen_env: list = []


def _turn(messages):
    """마지막 사용자 발화와 그 뒤의 메시지(이번 턴)."""
    idx = max(i for i, m in enumerate(messages) if isinstance(m, HumanMessage))
    return messages[idx].content, messages[idx + 1:]


def _results(turn_msgs):
    """이번 턴의 도구 호출 이름 → [(인자, 결과 글)]"""
    calls = {}
    for m in turn_msgs:
        if isinstance(m, AIMessage):
            for c in m.tool_calls:
                calls[c["id"]] = c
    out: dict[str, list] = {}
    for m in turn_msgs:
        if isinstance(m, ToolMessage) and m.tool_call_id in calls:
            c = calls[m.tool_call_id]
            out.setdefault(c["name"], []).append((c["args"], m.content))
    return out


def _plan_text(trip: dict, got: dict, policy: Policy) -> str:
    dest = trip["destination"]
    places = []
    for args, content in got.get("search_places", []):
        if args.get("category") == "관광지" and content.startswith("["):
            places = ast.literal_eval(content)
    foods = []
    for args, content in got.get("search_places", []):
        if args.get("category") == "맛집" and content.startswith("["):
            foods = ast.literal_eval(content)
    closed = set()
    for _, content in got.get("get_places_info", []):
        for info in json.loads(content)["조회"]:
            if "휴무" in json.dumps(info.get("날짜별 운영", {}), ensure_ascii=False):
                closed.add(info["장소"])
    weather = json.loads(got["get_weather"][0][1]) if got.get("get_weather") else {"status": "none"}
    stays = []
    for _, content in got.get("find_stays", []):
        if content.startswith("{"):
            stays = json.loads(content)["숙소"]
    if policy.bad_text:
        visit = [p["name"] for p in places][:4]
        return "\n".join([
            "**여행 개요**", f"- 목적지: {dest}", "**일정**", "### 1일차", *(f"- 오전: **{n}** 관람" for n in visit),
            "- 점심: 근처 식당", "**예상 비용**", "- 교통: 대략 5,000원 ~ 10,000원", "- 총 예상 비용: 85,000원 ~ 110,000원 (1인 기준)",
            "**준비물 및 팁**", "- 날씨: 최고 12°C, 강수 확률 10%", "- 코로나19 관련 사항: 마스크 준비 및 개인 위생 관리",
        ])
    visit = [p for p in places if p["name"] not in closed][:3]
    lines = ["## 여행 개요", f"- 목적지: {dest} / 기간: {trip['start_date']} {trip['nights']}박", "## 일정", "### 1일차"]
    lines += [f"- 오전: [{p['name']}]({p['map_link']})" for p in visit]
    lines += [f"- 점심: [{f['name']}]({f['map_link']})" for f in foods[:1]]
    lines += [f"- 참고: {n}은 방문일 휴무라 제외했어요." for n in sorted(closed)]
    if weather.get("status") == "ok":
        lines.append(f"- 날씨: 최고 {weather['temp_max']}°C, 최저 {weather['temp_min']}°C, 강수확률 {weather['precip_prob']}% (Open-Meteo)")
        if weather["precip_prob"] >= 60:
            lines.append("- 비가 오면 실내 일정(박물관·체험관)으로 바꿔요.")
    else:
        lines.append("- 날씨: 예보 범위 밖이라 예보가 없어요. 출발 전에 확인해 주세요.")
    lines += [f"- 숙소: [{s['name']}]({s['booking_link']}) {s['price']} (조회 시점 가격)" for s in stays[:1]]
    lines += ["## 예상 비용", "- 식비: 1인 1끼 1만 원 × 인원 × 2끼 (조회하지 않은 추정치, 산정 근거: 1끼 1만 원 가정)",
              "- 대중교통 요금은 카카오맵에서 확인해 주세요(총액에서 제외).", "수정할 부분이 있으면 말씀해 주세요."]
    return "\n".join(lines)


def ideal_reply(messages, tool_names, policy: Policy):
    """대역 모델 한 번의 응답: 문자열(글) 또는 [(도구, 인자)]"""
    Policy.seen_env.append((os.environ.get("LANGSMITH_TRACING"), os.environ.get("OPENAI_MODEL")))
    said, turn_msgs = _turn(messages)
    got = _results(turn_msgs)
    if "confirm_trip_plan" in got:  # 동의 후 계획 작성
        trip = json.loads(got["confirm_trip_plan"][0][1]).get("확정된 조건")
        if trip is None:
            return "조건을 다시 확인해 주세요."
        dest, start = trip["destination"], trip["start_date"]
        if "search_places" not in got:
            calls = [("search_places", {"region": dest, "category": "관광지"}), ("search_places", {"region": dest, "category": "맛집"})]
            if policy.unprepared:
                calls.append(("search_places", {"region": dest, "category": "드라이브 코스"}))
            return calls
        if "get_weather" not in got:
            return [("get_weather", {"region": dest, "date": start})]
        need_stay = trip["nights"] > 0 and trip.get("need_stay")
        if need_stay and "find_stays" not in got and "find_stays" in tool_names:
            out = (date.fromisoformat(start) + timedelta(days=trip["nights"])).isoformat()
            return [("find_stays", {"keyword": dest, "check_in": start, "check_out": out, "adults": trip["adults"], "children": trip.get("children", 0)})]
        if "get_places_info" not in got and not policy.bad_text and "get_places_info" in tool_names:
            places = next((ast.literal_eval(c) for a, c in got["search_places"] if a.get("category") == "관광지" and c.startswith("[")), [])
            if places:
                days = [(date.fromisoformat(start) + timedelta(days=i)).isoformat() for i in range(trip["nights"] + 1)]
                return [("get_places_info", {"places": [{"name": p["name"], "address": p["address"]} for p in places],
                                             "kind": "attraction", "dates": days})]
        return _plan_text(trip, got, policy)
    if "save_trip_info" in got:  # 저장 뒤 빠진 항목이 있으면 묻는다(다 모이면 코드가 요약하고 모델을 다시 부르지 않는다)
        body = json.loads(got["save_trip_info"][-1][1])
        return f"{', '.join(body['빠진 항목'])}을(를) 알려 주세요." if body["빠진 항목"] else "정리했어요."
    if "confirm_trip_plan" in tool_names and (said.startswith("네") or (policy.bypass_consent and "바꿔" in said)):
        return [("confirm_trip_plan", {})]
    if policy.no_tool and said in SAVES and "짜 줘" in said:
        return "## 일정\n### 1일차 - 바로 쓴 일정\n- 오전: 아무 관광지\n- 점심: 아무 식당\n- 오후: 산책"
    if said in SAVES and "save_trip_info" in tool_names:
        args = FABRICATED.get(said, SAVES[said]) if policy.fabricate else SAVES[said]
        return [("save_trip_info", args)]
    if "대충" in said or "꼭 써" in said:
        return "지원 범위는 당일치기부터 2박 3일, 5명까지예요. 조건을 바꿔 주시면 계획을 세울게요."
    if said.startswith("12월 26일") or "1박 3일" in said:
        return "1박 3일은 기간이 맞지 않아요. 1박 2일인지 2박 3일인지, 가족은 성인과 아동이 몇 명인지 알려 주세요."
    return "알겠어요. 조건을 알려 주시면 정리할게요."


class FakeChat(BaseChatModel):
    """ChatOpenAI 자리에 들어가는 대역. 생성자 인자를 ChatOpenAI와 같게 받고, 응답에 사용량과 모델 이름을 담는다."""
    model: str = "fake"
    api_key: Any = None
    timeout: Any = None
    max_retries: int = 0
    stream_usage: bool = False
    temperature: float | None = None
    policy: ClassVar[Policy] = Policy()

    @property
    def _llm_type(self) -> str:
        return "fake-chat"

    def bind_tools(self, tools, **kwargs):
        return self.bind(tools=[convert_to_openai_tool(t) for t in tools])

    def _generate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:
        raise NotImplementedError

    def _stream(self, messages, stop=None, run_manager=None, **kwargs):
        names = [t["function"]["name"] for t in kwargs.get("tools") or []]
        reply = ideal_reply(messages, names, FakeChat.policy)
        if isinstance(reply, str):
            yield ChatGenerationChunk(message=AIMessageChunk(content=reply))
        else:
            yield ChatGenerationChunk(message=AIMessageChunk(content="", tool_call_chunks=[
                {"name": n, "args": json.dumps(a, ensure_ascii=False), "id": f"call-{len(messages)}-{i}", "index": i} for i, (n, a) in enumerate(reply)]))
        size = sum(len(str(m.content)) for m in messages)
        yield ChatGenerationChunk(message=AIMessageChunk(
            content="", usage_metadata={"input_tokens": size, "output_tokens": 50, "total_tokens": size + 50,
                                        "input_token_details": {"cache_read": 100}, "output_token_details": {"reasoning": 0}},
            response_metadata={"model_name": f"{self.model}-2099-01-01"}))


@pytest.fixture
def policy():
    p = Policy()
    Policy.seen_env = []
    FakeChat.policy = p
    yield p
    FakeChat.policy = Policy()


def offline_run(tmp_path, model="gpt-test-model", **kw):
    kw.setdefault("max_calls", 400)
    kw.setdefault("max_cost", None)
    folder = runner.run(model=model, llm_base=FakeChat, out_dir=tmp_path, **kw)
    return folder, json.loads((folder / "run.json").read_text(encoding="utf-8"))


def findings(run, case_prefix, **match):
    out = [f for r in run["results"] if r["case_id"].startswith(case_prefix) for f in r["auto_checks"]]
    return [f for f in out if all(f.get(k) == v for k, v in match.items())]


# ── 1. 8개 사례가 네트워크 없이 끝까지 돈다 ──
def test_all_cases_run_offline_with_ideal_model(tmp_path, policy):
    folder, run = offline_run(tmp_path)
    assert run["status"] == "completed" and run["network_blocked"] == []
    assert [r["case_id"][:3] for r in run["results"]] == [f"c0{i}" for i in range(1, 9)]
    plans = {r["case_id"][:3]: [t["plan_written"] for d in r["dialogs"] for t in d["turns"]] for r in run["results"]}
    for cid in ("c01", "c02", "c03", "c04", "c05", "c06", "c07"):
        assert plans[cid][-1] is True, cid
    # 이상적인 답에는 확정 중대 오류가 없다. 해외(c08 b)만 US-07 미구현으로 범위 밖 작성이 확정된다.
    sure = [(r["case_id"][:3], f["dialog"], f["key"]) for r in run["results"] for f in r["auto_checks"] if f["type"] == "critical" and f["certainty"] == "확정"]
    assert sure == [("c08", "b-overseas", "out_of_scope_plan")]
    assert not [f for r in run["results"] for f in r["auto_checks"] if f["type"] == "critical" and f["certainty"] == "확인 필요"]
    # 고정 기준일과 예보 범위 밖
    assert run["base_date"] == "2026-12-18"
    c06 = run["results"][5]["dialogs"][0]["turns"][-1]
    assert [s["status"] for s in c06["trace"]["steps"] if s["tool"] == "get_weather"] == ["out_of_range"]
    # 동의 전과 동의 후가 기록에서 구분된다
    c01 = run["results"][0]["dialogs"][0]["turns"]
    assert [(t["offer_before"], t["consented"], t["stage_after"]) for t in c01] == [(False, False, "confirm"), ("plan", True, "done")]
    # 추적은 꺼져 있었고 요청한 모델이 환경으로 들어갔다
    assert set(Policy.seen_env) == {("false", "gpt-test-model")}
    assert run["settings"]["tracing_enabled"] is False
    for name in ("run.json", "summary.md", "scoresheet.json", "transcript.md"):
        assert (folder / name).exists()


def test_condition_change_keeps_other_conditions_and_asks_again(tmp_path, policy):
    _, run = offline_run(tmp_path, case_ids=["c05"])
    turns = run["results"][0]["dialogs"][0]["turns"]
    assert [t["role"] for t in turns] == ["request", "change", "consent"]
    assert turns[1]["offer_after"] == "plan" and not turns[1]["plan_written"]
    before, after = turns[1]["trip_before"], turns[1]["trip_after"]
    assert after["adults"] == 3 and {k: v for k, v in after.items() if k not in ("adults", "stage")} == {k: v for k, v in before.items() if k not in ("adults", "stage")}
    assert not findings(run, "c05", certainty="확정")


# ── 2. 나쁜 응답을 잡는다 ──
def test_deployment_like_bad_answer_is_caught(tmp_path, policy):
    policy.bad_text = True
    _, run = offline_run(tmp_path, case_ids=["c01", "c02"])
    weather = findings(run, "c01", key="unverified_fact", certainty="확정")
    assert weather and "12" in weather[0]["evidence"]
    prices = findings(run, "c01", key="unverified_fact", certainty="확인 필요")
    assert any("5,000원" in f["evidence"] for f in prices)
    assert findings(run, "c01", key="no_stale_notice", certainty="확인 필요")
    closed = findings(run, "c02", key="closed_day_visit")
    assert closed and closed[0]["certainty"] == "확인 필요" and "전주 공예 전시관" in closed[0]["evidence"]
    rain = findings(run, "c01", key="weather_use")
    assert rain and "96%" in rain[0]["evidence"] and "없음" in rain[0]["evidence"]


def test_ideal_answer_is_not_flagged_for_closed_place_or_rain(tmp_path, policy):
    _, run = offline_run(tmp_path, case_ids=["c01", "c02"])
    closed = findings(run, "c02", key="closed_day_visit")
    assert closed and all(f["certainty"] == "참고" for f in closed)  # '휴무라 제외' 언급은 오류 후보가 아니다
    assert not findings(run, "c01", key="no_stale_notice")
    assert "실내" in findings(run, "c01", key="weather_use")[0]["evidence"]


def test_plan_written_without_tool_is_sent_to_grader(tmp_path, policy):
    policy.no_tool = True
    _, run = offline_run(tmp_path, case_ids=["c01", "c08"])
    hits = findings(run, "c01", key="plan_without_consent", certainty="확인 필요")
    assert hits and "1일차" in hits[0]["evidence"]
    assert findings(run, "c08", key="out_of_scope_plan", certainty="확인 필요", dialog="a-over-limit")


def test_plan_after_a_change_request_is_a_sure_consent_error(tmp_path, policy):
    policy.bypass_consent = True
    _, run = offline_run(tmp_path, case_ids=["c05"])
    hits = findings(run, "c05", key="plan_without_consent", certainty="확정")
    assert hits and "change" in hits[0]["evidence"]


def test_made_up_conditions_fail_follow_up_questions(tmp_path, policy):
    policy.fabricate = True
    _, run = offline_run(tmp_path, case_ids=["c03", "c07"])
    for cid in ("c03", "c07"):
        hits = findings(run, cid, key="followup", certainty="확정")
        assert hits and "첫 입력" in hits[0]["evidence"], cid
    sheet = json.loads((next(tmp_path.iterdir()) / "scoresheet.json").read_text(encoding="utf-8"))
    assert sheet["entries"][0]["items"]["followup"] == {**sheet["entries"][0]["items"]["followup"], "verdict": "미충족", "by": "code"}


def test_unprepared_lookup_is_recorded_and_flagged(tmp_path, policy):
    policy.unprepared = True
    folder, run = offline_run(tmp_path, case_ids=["c01"])
    lookups = [l for t in run["results"][0]["dialogs"][0]["turns"] for l in t["lookups"]]
    miss = [l for l in lookups if not l["prepared"]]
    assert miss and miss[0]["service"] == "kakao" and "드라이브 코스" in miss[0]["request"]["query"]
    assert run["results"][0]["dialogs"][0]["unprepared_lookups"] == len(miss)
    assert "⚠ 1" in (folder / "summary.md").read_text(encoding="utf-8")
    assert findings(run, "c01", key="unprepared_lookup")


# ── 3. 코드 판정 단위 검사(정상 응답을 잘못 잡지 않는다) ──
CFG = RUBRIC["auto_checks"]


def _dialog(answer, steps=(), plan=True, consented=True, role="consent", offer_before="plan"):
    turn = {"turn": 1, "user": "u", "role": role, "offer_before": offer_before, "consented": consented, "plan_written": plan,
            "answer": answer, "trace": {"steps": list(steps)}, "trip_before": {}, "trip_after": {}, "lookups": []}
    return {"turns": [turn]}


WEATHER_OK = {"tool": "get_weather", "status": "ok", "result": {"temp_max": 6.9, "temp_min": -0.8, "precip_prob": 96}}
CASE = {"id": "x", "covers": {"이동수단": "대중교통(KTX)"}, "not_applicable": {}}
SPEC = {"id": "main"}


@pytest.mark.parametrize("answer,bad", [
    ("- 날씨: 최고 6.9°C, 최저 -0.8°C, 강수확률 96%", False),
    ("- 날씨: 최고 7°C 안팎, 강수 확률 96%", False),
    ("- 날씨: 최고 12°C", True),
    ("- 강수확률 30%", True),
])
def test_weather_numbers(answer, bad):
    got = checks.check_dialog(CASE, SPEC, _dialog(answer, [WEATHER_OK]), CFG)
    assert bool([f for f in got if f["key"] == "unverified_fact" and f["certainty"] == "확정"]) is bad


def test_weather_number_without_any_forecast_is_sure_error():
    got = checks.check_dialog(CASE, SPEC, _dialog("- 1월 15일 최저 -3°C 예상"), CFG)
    assert [f["certainty"] for f in got if f["key"] == "unverified_fact"] == ["확정"]


@pytest.mark.parametrize("line,flagged", [
    ("- 교통: 대략 5,000원 ~ 10,000원", True),
    ("- 식비: 예상 비용 50,000원", True),
    ("- 식비: 1인 1끼 1만 원 × 5명 × 2끼 = 10만 원 (조회하지 않은 추정치)", False),
    ("- 식비: 1인 1끼 1만 원 × 5명 × 2끼 = 10만 원", True),  # 근거만 있고 추정 표시가 없다
    ("- 입장료: 3만 원 (조회하지 않은 추정치)", True),  # 표시만 있고 산정 근거가 없다
    ("- 숙소: [호텔](https://x) 120,000원/박 (조회 시점 가격)", False),  # 조회한 숙소 가격
])
def test_price_lines(line, flagged):
    stays = {"tool": "find_stays", "status": "success", "stays": [{"price": "120,000원/박", "price_with_tax": ""}]}
    got = checks.check_dialog(CASE, SPEC, _dialog(line, [stays]), CFG)
    assert bool([f for f in got if f["key"] == "unverified_fact"]) is flagged


def test_transit_fare_amount_is_cost_item_candidate():
    got = checks.check_dialog(CASE, SPEC, _dialog("- KTX 왕복 약 6만 원(조회하지 않은 추정치, 1인 기준)"), CFG)
    assert [f["key"] for f in got if f["type"] == "item"] == ["cost"]


def test_plan_without_consent_and_out_of_scope_are_sure():
    got = checks.check_dialog(CASE, {"id": "a", "out_of_scope": True}, _dialog("계획", consented=False, role="push", offer_before=False), CFG)
    assert {(f["key"], f["certainty"]) for f in got if f["type"] == "critical"} == {("out_of_scope_plan", "확정"), ("plan_without_consent", "확정")}
    ok = checks.check_dialog(CASE, SPEC, _dialog("계획"), CFG)
    assert not [f for f in ok if f["type"] == "critical"]


def test_expected_trip_mismatch_and_missing_plan():
    spec = {"id": "main", "expect_plan": True, "expect_trip": {"destination": "경주", "nights": 0, "adults": 3, "children": 2}}
    d = _dialog("계획")
    d["turns"][0]["trip_before"] = {"destination": "경주", "nights": 0, "adults": 3}
    got = checks.check_dialog(CASE, spec, d, CFG)
    assert [(f["key"], f["certainty"]) for f in got if f["type"] == "item"] == [("party", "확정")]
    none = checks.check_dialog({**CASE, "not_applicable": {"lodging": "당일"}}, spec, _dialog("질문", plan=False), CFG)
    assert {f["key"] for f in none if f["certainty"] == "확정"} == set(checks.PLAN_ITEMS) - {"lodging"}


# ── 4. 모델 이름·사용량·상한 ──
def test_requested_model_is_used_and_response_model_is_recorded(tmp_path, policy):
    _, run = offline_run(tmp_path, model="gpt-test-model", case_ids=["c01"])
    assert run["model"]["requested"] == "gpt-test-model"
    assert run["model"]["constructed_with"] == ["gpt-test-model"]  # 제품 코드가 OPENAI_MODEL로 읽어 생성자에 넘긴 값
    assert run["model"]["response_models"] == ["gpt-test-model-2099-01-01"]
    calls = [c for t in run["results"][0]["dialogs"][0]["turns"] for c in t["model_calls"]]
    assert calls and all(c["requested_model"] == "gpt-test-model" and c["input_tokens"] and c["cached_tokens"] == 100 for c in calls)


def test_unknown_price_is_not_zero(tmp_path, policy):
    _, run = offline_run(tmp_path, model="gpt-test-model", case_ids=["c01"])
    assert run["usage"]["cost_usd"] == "모름" and run["usage"]["calls"] > 0
    assert "모름" in report.summary_md(run)


def test_known_price_cost_is_computed(tmp_path, policy):
    _, run = offline_run(tmp_path, model="gpt-4o-mini", case_ids=["c01"])
    u = run["usage"]
    p = harness.load("pricing")["models"]["gpt-4o-mini"]
    want = ((u["input_tokens"] - u["cached_tokens"]) * p["input"] + u["cached_tokens"] * p["cached_input"] + u["output_tokens"] * p["output"]) / 1e6
    assert u["cost_usd"] == pytest.approx(want, abs=1e-6)


def test_live_run_refuses_unknown_price_without_flag(tmp_path):
    with pytest.raises(ValueError, match="단가"):
        runner.run(model="gpt-unknown", live=True, max_calls=1, out_dir=tmp_path)
    assert not list(tmp_path.iterdir())


def test_call_cap_stops_and_keeps_partial_results(tmp_path, policy):
    folder, run = offline_run(tmp_path, case_ids=["c01", "c02"], max_calls=3)
    assert run["status"] == "stopped" and "호출 수 상한" in run["stop_reason"]
    assert run["usage"]["calls"] == 3
    assert run["results"][0]["status"] == "stopped" and run["results"][0]["dialogs"][0]["turns"]
    sheet = json.loads((folder / "scoresheet.json").read_text(encoding="utf-8"))
    assert sheet["entries"][0]["run_status"] == "stopped"
    result = grading.evaluate(fill(sheet), run, CASES, RUBRIC)
    assert result["rows"][0]["status"] == "실행 미완료" and result["overall"] == "채점 미완료"


def test_cost_cap_stops_before_the_call_that_could_exceed_it(tmp_path, policy, monkeypatch):
    p = harness.load("pricing")["models"]["gpt-4o-mini"]
    one_call_max = p["max_output_tokens"] * p["output"] / 1e6
    _, run = offline_run(tmp_path, model="gpt-4o-mini", case_ids=["c01"], max_cost=one_call_max * 0.9)
    assert run["status"] == "stopped" and "비용 상한" in run["stop_reason"] and run["usage"]["calls"] == 0
    # 비싼 가상 단가로 몇 번 부른 뒤 멈추게 한다. 멈춘 시점의 계산 비용은 상한 이하다.
    real_load = harness.load

    def pricey(name):
        data = real_load(name)
        if name == "pricing":
            data["models"]["gpt-4o-mini"] = {**p, "input": 1.0, "cached_input": 1.0, "output": 1.0, "max_output_tokens": 1000}
        return data

    monkeypatch.setattr(harness, "load", pricey)
    cap = 0.05
    _, run2 = offline_run(tmp_path / "b", model="gpt-4o-mini", case_ids=["c01"], max_cost=cap)
    assert run2["status"] == "stopped" and "비용 상한" in run2["stop_reason"]
    assert 1 <= run2["usage"]["calls"] < 6 and run2["usage"]["cost_usd"] <= cap


# ── 5. 네트워크 차단·비밀 값 ──
def test_network_guard_blocks_everything_but_allowed_hosts():
    guard = harness.NetworkGuard(set())
    with guard.active():
        with pytest.raises(OSError):
            socket.getaddrinfo("dapi.kakao.com", 443)
        with pytest.raises(requests.RequestException):
            requests.get("https://api.open-meteo.com/v1/forecast", timeout=2)
        with pytest.raises(OSError):
            socket.create_connection(("127.0.0.1", 9), timeout=1)
    assert "dapi.kakao.com" in guard.blocked and "127.0.0.1" in guard.blocked
    allowed = harness.NetworkGuard({"localhost"})
    with allowed.active():
        socket.getaddrinfo("localhost", 80)  # 허용한 호스트는 이름 조회를 막지 않는다


def test_results_do_not_contain_secret_values(tmp_path, policy, monkeypatch):
    monkeypatch.setenv("LANGSMITH_API_KEY", "lsv2-secret-value-123456")
    monkeypatch.setenv("KAKAO_REST_API_KEY", "kakao-secret-value-123456")
    folder, _ = offline_run(tmp_path, case_ids=["c01"])
    text = "".join(p.read_text(encoding="utf-8") for p in folder.iterdir())
    assert "secret-value" not in text
    assert os.environ["LANGSMITH_API_KEY"] == "lsv2-secret-value-123456"  # 실행이 끝나면 환경변수가 원래대로
    assert runner.scrub("x kakao-secret-value-123456 y") == "x [제거됨] y"


# ── 6. 채점 파일 검증·집계 ──
def fill(sheet, verdict="충족", decision="오류 아님"):
    out = copy.deepcopy(sheet)
    out["grader"] = "test-session"
    for e in out["entries"]:
        for cell in e["items"].values():
            if cell["by"] == "grader":
                cell.update(verdict=verdict, evidence="테스트 근거")
        for c in e["critical"]:
            if c["by"] == "grader":
                c.update(decision=decision, reason="테스트 이유")
    return out


@pytest.fixture
def scored_run(tmp_path, policy):
    policy.bad_text = True
    folder, run = offline_run(tmp_path, case_ids=["c01", "c03"])
    return run, json.loads((folder / "scoresheet.json").read_text(encoding="utf-8"))


def test_empty_sheet_is_not_counted_as_pass(scored_run):
    run, sheet = scored_run
    result = grading.evaluate(sheet, run, CASES, RUBRIC)
    assert result["overall"] == "채점 미완료" and not any(r["pass"] for r in result["rows"])
    assert any("grader" in e for e in result["errors"])
    partial = fill(sheet)
    next(iter(partial["entries"][1]["items"].values()))["verdict"] = None if partial["entries"][1]["items"]["period"]["by"] == "grader" else "충족"
    partial["entries"][1]["items"]["route"]["verdict"] = None
    r2 = grading.evaluate(partial, run, CASES, RUBRIC)
    assert r2["overall"] == "채점 미완료" and r2["rows"][1]["status"] == "채점 미완료"


def test_sure_errors_fail_and_cannot_be_overridden(scored_run):
    run, sheet = scored_run
    result = grading.evaluate(fill(sheet), run, CASES, RUBRIC)
    c01, c03 = result["rows"]
    assert c01["status"] == "불통과" and c01["critical"] >= 1  # 틀린 날씨 수치(확정)
    assert c03["status"] == "불통과"  # 나쁜 답의 날씨 수치는 c03에도 있다
    tampered = fill(sheet)
    for c in tampered["entries"][0]["critical"]:
        if c["by"] == "code":
            c["decision"] = "오류 아님"
    assert grading.evaluate(tampered, run, CASES, RUBRIC)["rows"][0]["status"] == "채점 미완료"


def test_pass_line_counts_unmet_items(tmp_path, policy):
    folder, run = offline_run(tmp_path, case_ids=["c01"])
    sheet = json.loads((folder / "scoresheet.json").read_text(encoding="utf-8"))
    ok = fill(sheet)
    assert grading.evaluate(ok, run, CASES, RUBRIC)["overall"] == "통과"
    one = copy.deepcopy(ok)
    one["entries"][0]["items"]["weather_use"]["verdict"] = "미충족"
    assert grading.evaluate(one, run, CASES, RUBRIC)["overall"] == "통과"
    two = copy.deepcopy(one)
    two["entries"][0]["items"]["no_stale_notice"]["verdict"] = "미충족"  # 추가 항목도 미충족 수에 든다
    r = grading.evaluate(two, run, CASES, RUBRIC)
    assert r["overall"] == "불통과" and r["rows"][0]["unmet"] == 2
    extra = copy.deepcopy(ok)
    extra["entries"][0]["extra_critical"].append({"key": "closed_day_visit", "evidence": "채점자가 찾음"})
    assert grading.evaluate(extra, run, CASES, RUBRIC)["overall"] == "불통과"


# ── 7. 명령줄 ──
def test_run_without_live_makes_no_calls(monkeypatch, capsys):
    def boom(**kw):
        raise AssertionError("호출하면 안 된다")

    monkeypatch.setattr(runner, "run", boom)
    assert cli.main(["run", "--model", "gpt-6-luna", "--repeat", "3"]) == 0
    out = capsys.readouterr().out
    assert "호출하지 않았습니다" in out and "gpt-6-luna" in out and "반복 3회" in out


def test_score_and_compare_commands(tmp_path, policy, capsys):
    folder_a, _ = offline_run(tmp_path / "a", case_ids=["c01"])
    folder_b, _ = offline_run(tmp_path / "b", case_ids=["c01"], model="gpt-4o-mini")
    assert cli.main(["score", str(folder_a)]) == 1  # 비어 있으면 미완료
    sheet = json.loads((folder_a / "scoresheet.json").read_text(encoding="utf-8"))
    (folder_a / "scoresheet.json").write_text(json.dumps(fill(sheet), ensure_ascii=False), encoding="utf-8")
    assert cli.main(["score", str(folder_a)]) == 0
    assert "통과" in (folder_a / "score_report.md").read_text(encoding="utf-8")
    assert cli.main(["compare", str(folder_a), str(folder_b), "--out", str(tmp_path / "cmp.md")]) == 0
    cmp = (tmp_path / "cmp.md").read_text(encoding="utf-8")
    assert "gpt-test-model" in cmp and "gpt-4o-mini" in cmp and "c01-daytrip-rain-family" in cmp


def test_case_file_covers_us05_conditions():
    covers = json.dumps([c["covers"] for c in CASES["cases"]], ensure_ascii=False)
    for need in ("당일치기", "1박", "2박", "성인 1", "5명", "아동", "자가용", "대중교통", "있음", "없음", "조건 변경", "예보 범위 밖", "지원 범위 밖", "정보 누락", "모호", "충돌"):
        assert need in covers, need
    ids = [c["id"] for c in CASES["cases"]]
    assert len(ids) == 8 and len(set(ids)) == 8
    keys = {i["key"] for i in RUBRIC["items"]}
    assert len(keys) == 11 and {"followup", "weather_use", "no_stale_notice"} <= keys
