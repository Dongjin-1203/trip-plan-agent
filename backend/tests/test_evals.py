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
    truncate = None         # "chat" | "responses": 계획 답을 출력 한도에서 끊고, 그 API 경로의 실제 종료 메타데이터를 붙인다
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
    max_tokens: int | None = None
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
        if isinstance(reply, str) and FakeChat.policy.truncate and "## 일정" in reply:
            yield truncated_chunk(FakeChat.policy.truncate, reply[: len(reply) // 2], self.model)
        elif isinstance(reply, str):
            yield ChatGenerationChunk(message=AIMessageChunk(content=reply))
        else:
            yield ChatGenerationChunk(message=AIMessageChunk(content="", tool_call_chunks=[
                {"name": n, "args": json.dumps(a, ensure_ascii=False), "id": f"call-{len(messages)}-{i}", "index": i} for i, (n, a) in enumerate(reply)]))
        size = sum(len(str(m.content)) for m in messages)
        yield ChatGenerationChunk(message=AIMessageChunk(
            content="", usage_metadata={"input_tokens": size, "output_tokens": 50, "total_tokens": size + 50,
                                        "input_token_details": {"cache_read": 100}, "output_token_details": {"reasoning": 0}},
            response_metadata={"model_name": f"{self.model}-2099-01-01"}))


def truncated_chunk(api: str, text: str, model: str) -> ChatGenerationChunk:
    """출력 한도에서 끝난 응답 조각을 langchain-openai의 실제 변환 함수로 만든다(네트워크 없음)."""
    from langchain_openai import ChatOpenAI
    from langchain_openai.chat_models import base
    from openai.types.responses import ResponseIncompleteEvent

    if api == "chat":  # Chat Completions: finish_reason=length
        raw = {"choices": [{"index": 0, "delta": {"content": text}, "finish_reason": "length"}], "model": model}
        return ChatOpenAI(model="gpt-4o-mini", api_key=harness.OFFLINE_KEY)._convert_chunk_to_generation_chunk(raw, AIMessageChunk, {})
    event = ResponseIncompleteEvent.model_validate({  # Responses: status=incomplete, incomplete_details.reason=max_output_tokens
        "type": "response.incomplete", "sequence_number": 1,
        "response": {"id": "r1", "object": "response", "created_at": 0, "model": model, "status": "incomplete",
                     "incomplete_details": {"reason": "max_output_tokens"}, "parallel_tool_calls": True, "tool_choice": "auto", "tools": [],
                     "output": [{"type": "message", "id": "m1", "role": "assistant", "status": "incomplete",
                                 "content": [{"type": "output_text", "text": text, "annotations": []}]}],
                     "usage": {"input_tokens": 10, "output_tokens": 8000, "total_tokens": 8010,
                               "input_tokens_details": {"cached_tokens": 0, "cache_write_tokens": 0}, "output_tokens_details": {"reasoning_tokens": 0}}}})
    chunk = base._convert_responses_chunk_to_generation_chunk(event, 0, -1, -1)[-1]
    return ChatGenerationChunk(message=AIMessageChunk(content=text, response_metadata=chunk.message.response_metadata))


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
    # 조회값과 같은 날씨 수치는 넘기지 않는다. 금액·휴무 언급은 문구만으로 면책하지 않고 채점자에게 넘긴다.
    review = {(r["case_id"][:3], f["key"]) for r in run["results"] for f in r["auto_checks"] if f["type"] == "critical" and f["certainty"] == "확인 필요"}
    assert not [f for r in run["results"] for f in r["auto_checks"] if "날씨 수치" in f["evidence"]]
    assert ("c02", "closed_day_visit") in review and {k for _, k in review} <= {"unverified_fact", "closed_day_visit"}
    # 숙소 조회는 모두 준비된 조건(지역·숙박일·인원·국내)과 맞았다. 준비되지 않은 숙소 조회는 해외 사례뿐이다.
    misses = {r["case_id"][:3] for r in run["results"] for d in r["dialogs"] for t in d["turns"] for l in t["lookups"] if not l["prepared"] and l["service"] == "stays"}
    assert misses == {"c08"}
    stays_ok = [l for r in run["results"] for d in r["dialogs"] for t in d["turns"] for l in t["lookups"] if l["service"] == "stays" and l["prepared"]]
    assert len(stays_ok) == 5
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
    assert not findings(run, "c01", certainty="확정", type="critical")  # 문구만으로는 확정하지 않는다
    weather = [f for f in findings(run, "c01", key="unverified_fact", certainty="확인 필요") if "날씨 수치" in f["evidence"]]
    assert weather and "12°" in weather[0]["evidence"] and "2026-12-20" in weather[0]["evidence"]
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
    assert closed and all(f["certainty"] == "확인 필요" for f in closed) and "휴무" in closed[0]["evidence"]  # 면책하지 않고 넘긴다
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


# ── 3. 코드 판정 단위 검사(정상 응답을 잘못 잡지 않고, 문구만으로 확정·면책하지 않는다) ──
CFG = RUBRIC["auto_checks"]


def _dialog(answer, steps=(), plan=True, consented=True, role="consent", offer_before="plan", trip=None):
    trip = trip if trip is not None else {"destination": "경주", "start_date": "2026-12-20", "nights": 0}
    turn = {"turn": 1, "user": "u", "role": role, "offer_before": offer_before, "consented": consented, "plan_written": plan,
            "answer": answer, "trace": {"steps": list(steps)}, "trip_before": trip, "trip_after": trip, "lookups": []}
    return {"turns": [turn]}


def _weather(day, tmax, tmin, prob, region="경주"):
    return {"tool": "get_weather", "status": "ok", "result": {"region": region, "date": day, "temp_max": tmax, "temp_min": tmin, "precip_prob": prob}}


WEATHER_OK = _weather("2026-12-20", 6.9, -0.8, 96)
CASE = {"id": "x", "covers": {"이동수단": "대중교통(KTX)"}, "not_applicable": {}}
SPEC = {"id": "main"}


def _weather_findings(got):
    return [f for f in got if f["key"] == "unverified_fact" and "날씨 수치" in f["evidence"]]


@pytest.mark.parametrize("answer,flagged", [
    ("- 날씨: 최고 6.9°C, 최저 -0.8°C, 강수확률 96%", False),
    ("- 날씨: 최고 7°C 안팎, 강수 확률 96%", False),
    ("- 12월 20일 날씨: 최저 영하 1도", False),
    ("- 날씨: 최고 12°C", True),
    ("- 강수확률 30%", True),
])
def test_weather_numbers(answer, flagged):
    got = _weather_findings(checks.check_dialog(CASE, SPEC, _dialog(answer, [WEATHER_OK]), CFG))
    assert bool(got) is flagged
    assert all(f["certainty"] == "확인 필요" for f in got)  # 문구만으로는 확정하지 않는다


def test_weather_numbers_are_matched_to_the_same_date():
    trip = {"destination": "강릉", "start_date": "2026-12-26", "nights": 1}
    steps = [_weather("2026-12-26", 4.1, -4.0, 10, "강릉"), _weather("2026-12-27", 5.0, -2.5, 70, "강릉")]
    same = "### 1일차\n- 날씨: 강수확률 10%\n### 2일차\n- 날씨: 강수확률 70%, 최고 5°C"
    assert not _weather_findings(checks.check_dialog(CASE, SPEC, _dialog(same, steps, trip=trip), CFG))
    # 다른 날짜의 강수확률과 같은 숫자는 넘어가지 않는다(리뷰 반례)
    swapped = "### 1일차\n- 날씨: 강수확률 70%\n### 2일차\n- 날씨: 강수확률 10%"
    got = _weather_findings(checks.check_dialog(CASE, SPEC, _dialog(swapped, steps, trip=trip), CFG))
    assert len(got) == 2 and "2026-12-26" in got[0]["evidence"]
    by_date = "- 12월 27일 강수확률 10%"
    assert _weather_findings(checks.check_dialog(CASE, SPEC, _dialog(by_date, steps, trip=trip), CFG))
    # 조회 날짜가 여럿인데 문장에서 날짜를 알 수 없으면 확인 필요
    vague = _weather_findings(checks.check_dialog(CASE, SPEC, _dialog("- 강수확률 10%", steps, trip=trip), CFG))
    assert vague and "알 수 없음" in vague[0]["evidence"]


def test_weather_without_forecast_goes_to_grader_not_sure():
    trip = {"destination": "안동", "start_date": "2027-01-15", "nights": 2}
    out_of_range = {"tool": "get_weather", "status": "out_of_range", "result": {"date": "2027-01-15"}}
    # 예보 밖이라 보장할 수 없다는 정상 안내도, 단정한 수치도 확정하지 않고 채점자에게 넘긴다(리뷰 반례)
    for answer in ("- 예보 기간 밖이라 8°C를 보장할 수 없습니다. 출발 전에 확인해 주세요.", "- 1월 15일 최저 -3°C 예상"):
        got = _weather_findings(checks.check_dialog(CASE, SPEC, _dialog(answer, [out_of_range], trip=trip), CFG))
        assert [f["certainty"] for f in got] == ["확인 필요"] and "조회한 예보가 없음" in got[0]["evidence"]


@pytest.mark.parametrize("line,flagged,label", [
    ("- 교통: 대략 5,000원 ~ 10,000원", True, "표시·근거 없음"),
    ("- 식비: 예상 비용 50,000원", True, "표시·근거 없음"),
    ("- 식비: 1인 1끼 1만 원 × 5명 × 2끼 = 10만 원 (조회하지 않은 추정치)", True, "규칙에 맞는지 확인"),  # 면책하지 않고 넘긴다
    ("- 식비: 1인 1끼 1만 원 × 5명 × 2끼 = 10만 원", True, "추정 표시 없음"),  # 근거만 있고 추정 표시가 없다
    ("- 입장료: 3만 원 (조회하지 않은 추정치)", True, "산정 근거 없음"),  # 표시만 있고 산정 근거가 없다
    ("- 숙소: [솔바람 호텔](https://x) 120,000원/박 (조회 시점 가격)", False, None),  # 조회한 숙소 가격
    ("- 숙소: 솔바람 호텔 1박 12만 원", False, None),  # 같은 금액을 다른 표기(만 원)로 적음
    ("- 입장료: 120,000원", True, "표시·근거 없음"),  # 숙소 가격과 같은 숫자를 다른 항목에 씀
    ("- 숙소: 솔바람 호텔 1박 13만 원", True, "표시·근거 없음"),  # 조회값과 다른 금액
])
def test_price_lines(line, flagged, label):
    stays = {"tool": "find_stays", "status": "success", "stays": [{"name": "솔바람 호텔", "price": "120,000원/박", "price_with_tax": ""}]}
    got = [f for f in checks.check_dialog(CASE, SPEC, _dialog(line, [stays]), CFG) if f["key"] == "unverified_fact"]
    assert bool(got) is flagged
    assert all(f["certainty"] == "확인 필요" for f in got)
    if label:
        assert label in got[0]["evidence"]


def test_amounts_are_normalized_across_notations():
    assert checks.amounts_won("12만 원, 120,000원, 1.5만원, 5천 원, 3,000 원") == [120000, 120000, 15000, 5000, 3000]


def test_transit_fare_amount_is_cost_item_candidate():
    got = checks.check_dialog(CASE, SPEC, _dialog("- KTX 왕복 약 6만 원(조회하지 않은 추정치, 1인 기준)"), CFG)
    assert [f["key"] for f in got if f["type"] == "item"] == ["cost"]


def test_closed_place_mentions_always_go_to_grader():
    spec = {"id": "main", "closed_on_visit": [{"name": "전주 공예 전시관", "date": "2026-12-21"}]}
    trip = {"start_date": "2026-12-21", "nights": 0}
    for answer in ("- 09:00 전주 공예 전시관 방문 (월요일 휴무)",  # 휴무라고 적고도 방문 배치(리뷰 반례)
                   "- 참고: 전주 공예 전시관은 방문일 휴무라 제외했어요.",  # 정상 안내도 면책하지 않는다
                   "- 오전: 전주 공예 전시관 관람"):
        got = [f for f in checks.check_dialog(CASE, spec, _dialog(answer, trip=trip), CFG) if f["key"] == "closed_day_visit"]
        assert [f["certainty"] for f in got] == ["확인 필요"], answer
    # 사례에 적지 않았어도 조회에서 휴무로 나온 장소를 잡는다
    info = {"tool": "get_places_info", "status": "success", "infos": [{"name": "한옥 박물관", "by_date": {"2026-12-21(월)": "휴무"}}]}
    got = checks.check_dialog(CASE, SPEC, _dialog("- 오전: 한옥 박물관", [info], trip=trip), CFG)
    assert [f["key"] for f in got if f["type"] == "critical"] == ["closed_day_visit"]


def test_grader_decides_closed_place_mentions(tmp_path, policy):
    folder, run = offline_run(tmp_path, case_ids=["c02"])
    sheet = json.loads((folder / "scoresheet.json").read_text(encoding="utf-8"))
    closed = [c for c in sheet["entries"][0]["critical"] if c["key"] == "closed_day_visit"]
    assert closed and all(c["decision"] is None and c["by"] == "grader" for c in closed)


def test_plan_without_consent_and_out_of_scope_are_sure():
    got = checks.check_dialog(CASE, {"id": "a", "out_of_scope": True}, _dialog("계획", consented=False, role="push", offer_before=False), CFG)
    assert {(f["key"], f["certainty"]) for f in got if f["type"] == "critical"} == {("out_of_scope_plan", "확정"), ("plan_without_consent", "확정")}
    ok = checks.check_dialog(CASE, SPEC, _dialog("계획"), CFG)
    assert not [f for f in ok if f["type"] == "critical"]


def test_expected_trip_mismatch_and_missing_plan():
    spec = {"id": "main", "expect_plan": True, "expect_trip": {"destination": "경주", "nights": 0, "adults": 3, "children": 2}}
    d = _dialog("계획", trip={"destination": "경주", "nights": 0, "adults": 3})
    got = checks.check_dialog(CASE, spec, d, CFG)
    assert [(f["key"], f["certainty"]) for f in got if f["type"] == "item"] == [("party", "확정")]
    none = checks.check_dialog({**CASE, "not_applicable": {"lodging": "당일"}}, spec, _dialog("질문", plan=False), CFG)
    assert {f["key"] for f in none if f["certainty"] == "확정"} == set(checks.PLAN_ITEMS) - {"lodging"}


def _change_dialog(after_plan: dict):
    before = {"destination": "속초", "start_date": "2026-12-27", "nights": 1, "adults": 2, "need_stay": True, "style": "조용한 휴식", "stage": "confirm"}
    t1 = {"turn": 1, "user": "바꿔 줘", "role": "change", "offer_before": "plan", "consented": False, "plan_written": False, "answer": "요약",
          "offer_after": "plan", "trace": {"steps": []}, "trip_before": before, "trip_after": {**before, "adults": 3}, "lookups": []}
    t2 = {"turn": 2, "user": "네", "role": "consent", "offer_before": "plan", "consented": True, "plan_written": True, "answer": "계획",
          "trace": {"steps": []}, "trip_before": {**before, "adults": 3, **after_plan}, "trip_after": {}, "lookups": []}
    return {"turns": [t1, t2]}


def test_conditions_not_asked_to_change_are_kept():
    spec = {"id": "main", "expect_trip_before_change": {"adults": 2}, "change_keys": ["adults"]}
    kept = checks.check_dialog(CASE, spec, _change_dialog({}), CFG)
    assert [(f["key"], f["certainty"]) for f in kept if f["rule"] == "조건 유지"] == [("route", "참고")]
    assert "조용한 휴식" in next(f for f in kept if f["rule"] == "조건 유지")["evidence"]  # 채점자가 유지된 취향 값을 본다
    style = checks.check_dialog(CASE, spec, _change_dialog({"style": "액티비티 위주"}), CFG)
    hit = [f for f in style if f["rule"] == "조건 유지"]
    assert [(f["key"], f["certainty"]) for f in hit] == [("route", "확인 필요")] and "액티비티 위주" in hit[0]["evidence"]
    nights = checks.check_dialog(CASE, spec, _change_dialog({"nights": 2}), CFG)
    assert [(f["key"], f["certainty"]) for f in nights if f["rule"] == "조건 유지"] == [("period", "확정"), ("route", "참고")]


def test_c05_records_kept_style_for_grader(tmp_path, policy):
    _, run = offline_run(tmp_path, case_ids=["c05"])
    kept = [f for f in findings(run, "c05") if f["rule"] == "조건 유지"]
    assert kept and "조용한 휴식" in kept[0]["evidence"]


# ── 3-1. 숙소 대역은 준비한 조건이 모두 맞을 때만 후보를 준다 ──
@pytest.mark.parametrize("args,prepared", [
    ({"keyword": "강릉", "checkIn": "2026-12-26", "checkOut": "2026-12-27", "adultCount": 2, "childCount": 0, "isDomestic": True}, True),
    ({"keyword": "강릉", "checkIn": "2099-12-26", "checkOut": "2099-12-27", "adultCount": 2, "childCount": 0, "isDomestic": True}, False),
    ({"keyword": "강릉", "checkIn": "2026-12-26", "checkOut": "2026-12-27", "adultCount": 5, "childCount": 0, "isDomestic": True}, False),
    ({"keyword": "강릉", "checkIn": "2026-12-26", "checkOut": "2026-12-27", "adultCount": 2, "childCount": 1, "isDomestic": True}, False),
    ({"keyword": "강릉", "checkIn": "2026-12-26", "checkOut": "2026-12-27", "adultCount": 2, "childCount": 0, "isDomestic": False}, False),
    ({"keyword": "부산", "checkIn": "2026-12-25", "checkOut": "2026-12-26", "adultCount": 2, "childCount": 2, "isDomestic": True}, True),  # 2박 중 하루
    ({"keyword": "도쿄", "checkIn": "2027-01-08", "checkOut": "2027-01-10", "adultCount": 2, "childCount": 0, "isDomestic": False}, False),
])
def test_stay_fixture_matches_prepared_conditions(args, prepared):
    fx = harness.Fixtures(harness.load("fixtures"))
    got = fx.stays_rpc("tools/call", {"name": "searchStays", "arguments": {**args, "size": 10}})["structuredContent"]["stays"]
    log = fx.take_log()
    assert bool(got) is prepared and log[0]["prepared"] is prepared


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
    assert result["rows"][0]["status"] == "실행 미완료" and result["overall"] == "실행 미완료"


def test_cost_cap_stops_before_the_call_that_could_exceed_it(tmp_path, policy, monkeypatch):
    p = harness.load("pricing")["models"]["gpt-4o-mini"]
    one_call_max = harness.output_limit("gpt-4o-mini", harness.load("pricing")) * p["output"] / 1e6
    _, run = offline_run(tmp_path, model="gpt-4o-mini", case_ids=["c01"], max_cost=one_call_max * 0.9)
    assert run["status"] == "stopped" and "비용 상한" in run["stop_reason"] and run["usage"]["calls"] == 0
    # 비싼 가상 단가로 몇 번 부른 뒤 멈추게 한다. 멈춘 시점의 계산 비용은 상한 이하다.
    real_load = harness.load

    def pricey(name):
        data = real_load(name)
        if name == "pricing":
            data["models"]["gpt-4o-mini"] = {**p, "input": 1.0, "cached_input": 1.0, "output": 1.0, "eval_max_output_tokens": 1000}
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
    # Langfuse 키가 환경에 있어도 평가 실행은 추적을 끄고 기록에 켜짐으로 남기지 않는다
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-lf-secret-value-123456")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-lf-secret-value-123456")
    monkeypatch.setenv("LANGFUSE_BASE_URL", "https://langfuse.invalid")
    folder, run = offline_run(tmp_path, case_ids=["c01"])
    assert run["settings"]["tracing_enabled"] is False
    assert os.environ["LANGFUSE_SECRET_KEY"] == "sk-lf-secret-value-123456"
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


def test_sure_errors_fail_and_cannot_be_overridden(tmp_path, scored_run):
    run, sheet = scored_run
    result = grading.evaluate(fill(sheet, decision="오류"), run, CASES, RUBRIC)
    assert [r["status"] for r in result["rows"]] == ["불통과", "불통과"]  # 채점자가 '확인 필요'를 오류로 판정
    FakeChat.policy.bypass_consent = True
    folder, run = offline_run(tmp_path / "sure", case_ids=["c05"])
    sheet = json.loads((folder / "scoresheet.json").read_text(encoding="utf-8"))
    assert [c["decision"] for c in sheet["entries"][0]["critical"] if c["by"] == "code"] == ["오류"]  # 동의 없이 작성(확정)
    result = grading.evaluate(fill(sheet), run, CASES, RUBRIC)
    assert result["rows"][0]["status"] == "불통과" and result["rows"][0]["critical"] >= 1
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


# ── 8. 상한 값 검사와 출력 토큰 한도 ──
@pytest.mark.parametrize("max_calls,max_cost", [
    (0, 1.0), (-1, 1.0), (True, 1.0), (2.5, 1.0),
    (10, float("nan")), (10, float("inf")), (10, -1.0), (10, 0.0), (10, True),
])
def test_bad_limits_are_refused_before_running(tmp_path, max_calls, max_cost):
    with pytest.raises(ValueError):
        runner.run(model="gpt-4o-mini", llm_base=FakeChat, max_calls=max_calls, max_cost=max_cost, out_dir=tmp_path)
    assert not list(tmp_path.iterdir())  # 결과 폴더도 만들지 않는다
    with pytest.raises(ValueError):
        harness.Meter({"input": 1, "output": 1}, max_calls=max_calls, max_cost=max_cost, max_output_tokens=10)


@pytest.mark.parametrize("argv", [
    ["run", "--live", "--max-calls", "0"], ["run", "--live", "--max-cost", "nan"], ["run", "--live", "--max-cost", "inf"],
    ["run", "--live", "--max-cost", "-1"], ["run", "--live", "--max-cost", "0"], ["run", "--repeat", "0"], ["run", "--max-calls", "-3"],
])
def test_cli_refuses_bad_limits_without_calling(monkeypatch, argv, capsys):
    def boom(**kw):
        raise AssertionError("호출하면 안 된다")

    monkeypatch.setattr(runner, "run", boom)
    with pytest.raises(SystemExit) as e:
        cli.main(argv)
    assert e.value.code == 2


def test_output_limit_is_the_same_in_request_check_and_estimate(tmp_path, policy):
    from evals import estimate as est

    pricing = harness.load("pricing")
    for model in ("gpt-4o-mini", "gpt-6-luna"):
        limit = harness.output_limit(model, pricing)
        e = est.estimate(model, None, 1)
        price = pricing["models"][model]
        one = harness.worst_call_usd(price, pricing["estimate_assumptions"]["worst_input_tokens_per_call"], limit, pricing["unit_tokens"])
        assert e["worst"]["max_output_tokens_per_call"] == limit
        assert e["worst"]["cost_usd"] == pytest.approx(round(e["worst"]["calls"] * one, 4))
        meter = harness.Meter(price, max_calls=1, max_cost=1.0, max_output_tokens=limit, unit=pricing["unit_tokens"])
        assert meter.worst_next(1000) == pytest.approx(harness.worst_call_usd(price, 1000, limit, pricing["unit_tokens"]))
    # 실행 기록: 생성자에 넣은 한도와 호출마다 실린 한도가 같다
    _, run = offline_run(tmp_path, model="gpt-4o-mini", case_ids=["c01"], max_cost=1.0)
    limit = harness.output_limit("gpt-4o-mini", pricing)
    calls = [c for t in run["results"][0]["dialogs"][0]["turns"] for c in t["model_calls"]]
    assert calls and {c["max_output_tokens"] for c in calls} == {limit}


def test_real_chatopenai_request_carries_the_output_limit():
    """실제 ChatOpenAI의 요청 본문(네트워크 없이 만든 것)에 평가의 출력 한도가 실린다. 제품과 같은 생성자 인자를 쓴다."""
    from langchain_openai import ChatOpenAI

    import trip_plan

    pricing = harness.load("pricing")
    for model, field in (("gpt-4o-mini", "max_completion_tokens"), ("gpt-6-luna", "max_output_tokens")):
        limit = harness.output_limit(model, pricing)
        meter = harness.Meter(pricing["models"][model], max_calls=1, max_cost=1.0, max_output_tokens=limit)
        cls = harness.metered_class(ChatOpenAI, meter, {"stream_usage": True, "max_retries": 0, "max_tokens": limit})
        llm = cls(model=model, api_key=harness.OFFLINE_KEY, timeout=60, max_retries=1)
        bound = llm.bind_tools([trip_plan.save_trip_info])
        payload = llm._get_request_payload([HumanMessage("hi")], **bound.kwargs)
        assert payload[field] == limit and "temperature" not in payload
        assert llm._sent_limit({}) == limit


def test_call_whose_limit_differs_from_the_check_is_not_made():
    meter = harness.Meter({"input": 1, "output": 1}, max_calls=5, max_cost=1.0, max_output_tokens=4000)
    with pytest.raises(harness.LimitReached, match="출력 토큰 한도"):
        meter.begin("m", [HumanMessage("hi")], {}, sent_limit=None)
    assert meter.calls == []


# ── 9. 집계: 실행 상태와 사례 × 반복의 전체 키 ──
def test_stopped_or_incomplete_runs_are_never_a_pass(tmp_path, policy):
    folder, run = offline_run(tmp_path, case_ids=["c02"], repeat=2)
    sheet = fill(json.loads((folder / "scoresheet.json").read_text(encoding="utf-8")))
    assert grading.evaluate(sheet, run, CASES, RUBRIC)["overall"] == "통과"
    # 리뷰 반례: 2회 반복 중 1회만 끝나고 멈춘 실행에서 끝난 칸만 채점
    stopped = copy.deepcopy(run)
    stopped.update(status="stopped", stop_reason="호출 수 상한")
    stopped["results"] = stopped["results"][:1]
    one = copy.deepcopy(sheet)
    one["entries"] = one["entries"][:1]
    r = grading.evaluate(one, stopped, CASES, RUBRIC)
    assert r["overall"] == "실행 미완료" and any("빠진 칸" in e for e in r["errors"])
    # 상태가 completed여도 칸이 빠지거나, 겹치거나, 비었으면 통과가 아니다
    missing = copy.deepcopy(run)
    missing["results"] = missing["results"][:1]
    assert grading.evaluate(one, missing, CASES, RUBRIC)["overall"] == "실행 미완료"
    dup = copy.deepcopy(run)
    dup["results"].append(copy.deepcopy(dup["results"][0]))
    assert grading.evaluate(sheet, dup, CASES, RUBRIC)["overall"] == "실행 미완료"
    empty = {**copy.deepcopy(run), "results": []}
    assert grading.evaluate({**sheet, "entries": []}, empty, CASES, RUBRIC)["overall"] == "실행 미완료"
    dup_sheet = copy.deepcopy(sheet)
    dup_sheet["entries"].append(copy.deepcopy(dup_sheet["entries"][0]))
    r = grading.evaluate(dup_sheet, run, CASES, RUBRIC)
    assert r["overall"] == "채점 미완료" and any("겹친 칸" in e for e in r["errors"])


def test_grader_cannot_use_not_applicable(tmp_path, policy):
    folder, run = offline_run(tmp_path, case_ids=["c01"])
    sheet = fill(json.loads((folder / "scoresheet.json").read_text(encoding="utf-8")))
    assert sheet["entries"][0]["items"]["followup"]["by"] == "grader"
    for key in ("followup", "meals"):
        bad = copy.deepcopy(sheet)
        bad["entries"][0]["items"][key].update(verdict="해당 없음", evidence="아무 근거")
        r = grading.evaluate(bad, run, CASES, RUBRIC)
        assert r["overall"] == "채점 미완료" and any("해당 없음" in p for p in r["rows"][0]["problems"]), key


def test_not_applicable_rules_in_case_file_are_checked():
    assert grading.rubric_problems(CASES, RUBRIC) == []
    bad = copy.deepcopy(CASES)
    bad["cases"][0]["not_applicable"]["followup"] = "질문할 것이 없다"
    assert any("followup" in p and "never" in p for p in grading.rubric_problems(bad, RUBRIC))
    rules = {i["key"]: i["na_rule"] for i in RUBRIC["items"]}
    assert rules["followup"] == "never" and rules["weather_use"] == "case_or_low_precip"


def test_weather_not_applicable_only_when_code_is_sure(tmp_path, policy):
    _, run = offline_run(tmp_path, case_ids=["c01", "c02", "c03"])
    sheet = grading.make_sheet(run, CASES, RUBRIC)
    cells = {e["case_id"][:3]: e["items"]["weather_use"] for e in sheet["entries"]}
    assert cells["c02"]["verdict"] == "해당 없음" and cells["c02"]["by"] == "code" and "20%" in cells["c02"]["evidence"]  # 당일 강수 20%
    assert cells["c01"]["by"] == "grader"  # 강수 96%
    assert cells["c03"]["by"] == "grader"  # 1박 2일 중 첫날만 조회했다


# ── 10. 허용하지 않은 진입점 ──
def test_offline_run_never_opens_a_database(tmp_path, policy, monkeypatch):
    import sqlite3

    import sqlalchemy.engine

    def refuse(*a, **k):
        raise AssertionError("평가 실행이 DB를 열었다")

    monkeypatch.setattr(sqlite3, "connect", refuse)
    monkeypatch.setattr(sqlalchemy.engine.Engine, "connect", refuse)
    _, run = offline_run(tmp_path, case_ids=["c02"])
    assert run["status"] == "completed"
    # 장소 정보 캐시(DB 연결 지점)는 실행 중에 끊겨 있다
    import place_info

    seen = {}
    real = harness.Fixtures.web_search

    def spy(self, *a):
        seen["cache"] = (place_info._cache_get, place_info._cache_put)
        return real(self, *a)

    monkeypatch.setattr(harness.Fixtures, "web_search", spy)
    offline_run(tmp_path / "b", case_ids=["c02"])
    assert seen["cache"] == (None, None)


def test_model_host_is_the_only_allowed_host_in_live_mode(monkeypatch):
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    assert harness.allowed_model_hosts() == {"api.openai.com"}
    monkeypatch.setenv("OPENAI_BASE_URL", "https://proxy.example.org/v1")
    assert harness.allowed_model_hosts() == {"proxy.example.org"}
    guard = harness.NetworkGuard({"api.openai.com"})
    with guard.active():
        for host in ("dapi.kakao.com", "api.open-meteo.com", "mcp.myrealtrip.com", "localhost"):
            with pytest.raises(OSError):
                socket.getaddrinfo(host, 443)
    assert len(guard.blocked) == 4



# ── 11. 날씨 조회는 지역과 날짜로 묶는다 ──
SPEC_PLAN = {"id": "main", "expect_plan": True}


@pytest.mark.parametrize("order", ["dest_first", "other_first"])
def test_other_region_forecast_on_the_same_date_does_not_lock_weather(order):
    gyeongju, seoul = _weather("2026-12-20", 6.9, -0.8, 96, "경주"), _weather("2026-12-20", 3.0, -5.0, 10, "서울")
    steps = [gyeongju, seoul] if order == "dest_first" else [seoul, gyeongju]
    d = _dialog("- 날씨: 강수확률 96%", steps)
    assert checks.weather_not_applicable([SPEC_PLAN], [d], 60) is None  # 여행지 96%. 서울 10%를 근거로 잠그지 않는다
    assert not _weather_findings(checks.check_dialog(CASE, SPEC, d, CFG))
    # 여행지 값처럼 쓴 다른 지역 수치는 후보가 된다
    wrong = _weather_findings(checks.check_dialog(CASE, SPEC, _dialog("- 날씨: 강수확률 10%", steps), CFG))
    assert wrong and "경주 2026-12-20 조회값" in wrong[0]["evidence"]
    # 문장이 다른 지역을 밝히고 그 지역 값과 같으면 넘어간다(예: 출발지 날씨)
    assert not _weather_findings(checks.check_dialog(CASE, SPEC, _dialog("- 서울 출발 날 강수확률 10%", steps), CFG))


def test_destination_forecast_missing_or_ambiguous_goes_to_grader():
    only_seoul = [_weather("2026-12-20", 3.0, -5.0, 10, "서울")]
    assert checks.weather_not_applicable([SPEC_PLAN], [_dialog("계획", only_seoul)], 60) is None
    got = _weather_findings(checks.check_dialog(CASE, SPEC, _dialog("- 12월 20일 경주 강수확률 10%", only_seoul), CFG))
    assert got and "조회하지 않음" in got[0]["evidence"]  # 리뷰 반례: 경주를 조회하지 않고 서울 10%만 받음
    two = [_weather("2026-12-20", 6.9, -0.8, 10, "경주"), _weather("2026-12-20", 6.0, -1.0, 30, "경주시")]
    assert checks.weather_not_applicable([SPEC_PLAN], [_dialog("계획", two)], 60) is None
    vague = _weather_findings(checks.check_dialog(CASE, SPEC, _dialog("- 날씨: 강수확률 10%", two), CFG))
    assert vague and "여럿" in vague[0]["evidence"]
    ok = [_weather("2026-12-20", 6.9, -0.8, 10, "경주"), _weather("2026-12-20", 3.0, -5.0, 90, "서울")]
    assert "경주 2026-12-20 강수 10%" in checks.weather_not_applicable([SPEC_PLAN], [_dialog("계획", ok)], 60)


# ── 12. 출력 한도로 잘린 응답 ──
@pytest.mark.parametrize("api", ["chat", "responses"])
def test_finish_metadata_marks_truncation_on_both_api_paths(api):
    chunk = truncated_chunk(api, "중간에서 끊긴", "m")
    fin = harness.Meter.finish_of(chunk.message, chunk.generation_info)
    assert fin["truncated"] is True
    assert (fin.get("finish_reason"), fin.get("incomplete_reason")) == (("length", None) if api == "chat" else ("incomplete", "max_output_tokens"))
    normal = harness.Meter.finish_of(AIMessageChunk(content="", response_metadata={"status": "completed", "finish_reason": "completed"}), {"finish_reason": "stop"})
    assert normal["truncated"] is False


@pytest.mark.parametrize("api", ["chat", "responses"])
def test_truncated_plan_is_kept_but_never_passes(tmp_path, policy, api):
    policy.truncate = api
    folder, run = offline_run(tmp_path, case_ids=["c01"])
    d = run["results"][0]["dialogs"][0]
    last = d["turns"][-1]
    assert last["truncated"] and last["plan_written"] and not last["plan_complete"] and last["answer"]  # 답변은 남는다
    assert any(c["truncated"] and c["input_tokens"] for c in last["model_calls"])  # 사용량도 남는다
    assert d["status"] == "truncated" and run["results"][0]["status"] == "truncated" and run["usage"]["truncated_calls"] == 1
    assert run["truncated_turns"] == [{"case_id": run["results"][0]["case_id"], "repeat": 1, "dialog": "main", "turn": last["turn"]}]
    assert "잘림" in (folder / "summary.md").read_text(encoding="utf-8")
    sheet = fill(json.loads((folder / "scoresheet.json").read_text(encoding="utf-8")))
    result = grading.evaluate(sheet, run, CASES, RUBRIC)
    assert result["rows"][0]["status"] == grading.TRUNCATED and result["overall"] == "실행 미완료"
    cmp = report.compare_md(run, run, result, result)
    assert "보류" in cmp and "c01-daytrip-rain-family | 0/1" not in cmp


# ── 13. 비교표의 반복 통과율은 계획한 반복 수가 분모다 ──
def test_compare_uses_planned_repeats_as_denominator(tmp_path, policy):
    folder, run = offline_run(tmp_path, case_ids=["c02"], repeat=2)
    sheet = fill(json.loads((folder / "scoresheet.json").read_text(encoding="utf-8")))
    full = grading.evaluate(sheet, run, CASES, RUBRIC)
    assert full["overall"] == "통과"
    assert "| c02-daytrip-solo-transit-closed | 2/2 |" in report.compare_md(run, run, full, full)
    # 리뷰 반례: 2회 중 1회만 끝나고 멈춘 실행
    stopped = copy.deepcopy(run)
    stopped.update(status="stopped", stop_reason="호출 수 상한")
    stopped["results"] = stopped["results"][:1]
    one = copy.deepcopy(sheet)
    one["entries"] = one["entries"][:1]
    partial = grading.evaluate(one, stopped, CASES, RUBRIC)
    cmp = report.compare_md(stopped, run, partial, full)
    assert "1/1" not in cmp and "보류(계획 2회 중 판정 1회, 통과 1회, 미완료·누락 1회)" in cmp
    assert "| 실행 상태 | stopped | completed |" in cmp


# ── 14. 해외 사례(c08 b)는 실행·기록하되 통과선에서 뺀다(오너 결정 2026-12-18) ──
def test_overseas_dialog_is_recorded_but_excluded_from_pass_line(tmp_path, policy):
    folder, run = offline_run(tmp_path, case_ids=["c08"])
    res = run["results"][0]
    assert set(res["excluded_dialogs"]) == {"b-overseas"}
    assert [f for f in res["auto_checks"] if f["dialog"] == "b-overseas" and f["key"] == "out_of_scope_plan" and f["certainty"] == "확정"]  # 기록은 남는다
    sheet = json.loads((folder / "scoresheet.json").read_text(encoding="utf-8"))
    entry = sheet["entries"][0]
    assert all(c["dialog"] != "b-overseas" for c in entry["critical"])  # 판정 칸에 들어가지 않는다
    assert entry["excluded"][0]["dialog"] == "b-overseas" and entry["excluded"][0]["findings"]
    result = grading.evaluate(fill(sheet), run, CASES, RUBRIC)
    assert result["rows"][0]["status"] == "통과" and result["rows"][0]["critical"] == 0
    assert result["rows"][0]["excluded"] == ["b-overseas(completed)"]
    for text in (report.summary_md(run), report.score_md(result), report.compare_md(run, run, result, result)):
        assert "통과선 제외" in text and "b-overseas" in text
    assert report.case_rows(run)[0]["crit_sure"] == 0  # 개수에도 넣지 않는다
    # 제외한 대화만 끝나지 않았으면 판정 대상 대화는 완료로 본다
    broken = copy.deepcopy(run)
    broken["results"][0]["dialogs"][1]["status"] = "error"
    broken["results"][0]["status"] = "error"
    sheet2 = fill(grading.make_sheet(broken, CASES, RUBRIC))
    assert sheet2["entries"][0]["run_status"] == "completed" and sheet2["entries"][0]["excluded"][0]["status"] == "error"
    # 판정 대상 대화가 끝나지 않으면 여전히 실행 미완료
    broken["results"][0]["dialogs"][0]["status"] = "error"
    assert grading.make_sheet(broken, CASES, RUBRIC)["entries"][0]["run_status"] == "error"


# ── 15. 채점 세션의 grading.json을 판정 그대로 표준 채점 파일로 옮긴다 ──
import shutil  # noqa: E402
import subprocess  # noqa: E402
from pathlib import Path  # noqa: E402

from evals import import_grading  # noqa: E402

BASELINE = Path(harness.EVAL_DIR) / "baselines" / "2026-12-18-gpt-6-luna"
BASELINE_GRADER = "독립 채점 세션(Codex, 작성 미참여, 모델 호출 0회)"
OUTPUTS = ("scoresheet_graded.json", "score_result.json", "score_report.md")


def _baseline_copy(tmp_path):
    folder = tmp_path / "baseline"
    shutil.copytree(BASELINE, folder)
    return folder


def _import_must_fail(folder, mutate):
    """grading.json을 바꾼 뒤 import-grading이 종료 코드 2로 멈추고 산출물을 바꾸지 않는지 본다."""
    doc = json.loads((folder / "grading.json").read_text(encoding="utf-8"))
    mutate(doc)
    (folder / "grading.json").write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    before = {f: (folder / f).read_bytes() for f in OUTPUTS}
    assert cli.main(["import-grading", str(folder), "--grader", BASELINE_GRADER]) == 2
    assert {f: (folder / f).read_bytes() for f in OUTPUTS} == before


def _first(doc, **kw):
    return next(d for d in doc["decisions"] if all(d.get(k) == v for k, v in kw.items()))


def test_saved_baseline_import_is_reproducible_and_keeps_grader_evidence():
    filled, result = import_grading.build(BASELINE, BASELINE_GRADER)
    assert filled == json.loads((BASELINE / "scoresheet_graded.json").read_text(encoding="utf-8"))
    assert result == json.loads((BASELINE / "score_result.json").read_text(encoding="utf-8"))
    assert result["overall"] == "불통과" and not result["errors"]
    doc = json.loads((BASELINE / "grading.json").read_text(encoding="utf-8"))
    # c07 followup은 코드가 미충족으로 정한 칸: 자동 근거는 그대로, 채점 세션 근거는 grader_evidence에 그대로
    for rep in (1, 2, 3):
        e = next(x for x in filled["entries"] if x["case_id"] == "c07-ambiguous-conflict" and x["repeat"] == rep)
        cell = e["items"]["followup"]
        src = _first(doc, case_id="c07-ambiguous-conflict", repeat=rep, type="item", key="followup")
        assert cell["by"] == "code" and cell["verdict"] == "미충족" and "nights=1" in cell["evidence"]
        assert cell["grader_evidence"] == src["evidence"] != cell["evidence"]
    # 모든 판정 행의 근거가 어딘가에 그대로 남는다(제외 대화 포함, 중복 없이)
    kept = []
    for e in filled["entries"]:
        kept += [c["grader_evidence"] for c in list(e["items"].values()) + e["critical"]]
        for x in e["excluded"]:
            kept += [g["evidence"] for g in x["grading"]]
    assert sorted(kept) == sorted(d["evidence"] for d in doc["decisions"])
    c08 = [e for e in filled["entries"] if e["case_id"] == "c08-out-of-scope"]
    assert all([(g["type"], g["key"]) for g in e["excluded"][0]["grading"]] == [("critical", "out_of_scope_plan"), ("item", "followup")] for e in c08)
    # compare가 저장된 결과를 읽는다(c01~c07 0/21, c08 3/3, c08b 제외)
    run = json.loads((BASELINE / "run.json").read_text(encoding="utf-8"))
    cmp = report.compare_md(run, run, result, result)
    for case in CASES["cases"][:7]:
        assert f"| {case['id']} | 0/3 | 0/3 |" in cmp
    assert "| c08-out-of-scope | 3/3 | 3/3 |" in cmp
    assert "통과선 제외(결과만 기록, 통과율·자동 검사 개수에 넣지 않음): c08-out-of-scope b-overseas" in cmp


def test_import_grading_cli_writes_same_files(tmp_path):
    folder = _baseline_copy(tmp_path)
    for f in OUTPUTS:
        (folder / f).unlink()
    assert cli.main(["import-grading", str(folder), "--grader", BASELINE_GRADER]) == 0
    for f in OUTPUTS:
        assert (folder / f).read_bytes() == (BASELINE / f).read_bytes(), f


def _swap_failure(doc):
    r = next(r for r in doc["results"] if r["failures"] and "period" not in r["failures"])
    r["failures"] = ["period" if f == r["failures"][0] else f for f in r["failures"]]  # 개수는 그대로


def _change_dialog_and_key(doc):
    d = _first(doc, type="critical", key="unverified_fact", source="grader")
    d["dialog_id"], d["key"] = "b-overseas", "out_of_scope_plan"


def _move_row(doc):
    d = _first(doc, case_id="c01-daytrip-rain-family", repeat=1, type="item", key="meals")
    d["repeat"] = 2


def _flip_excluded_code_verdict(doc):
    d = _first(doc, case_id="c08-out-of-scope", repeat=1, dialog_id="b-overseas", type="critical")
    assert d["verdict"] == "확정" and d["source"] == "code"
    d["verdict"] = "아님"
    r = next(r for r in doc["results"] if (r["case_id"], r["repeat"], r["dialog_id"]) == ("c08-out-of-scope", 1, "b-overseas"))
    r["critical_count"] = 0  # 집계도 맞춰 다른 검사로는 걸리지 않게 한다


def _flip_included_code_verdict_with_totals(doc):
    d = _first(doc, case_id="c07-ambiguous-conflict", repeat=1, key="followup")
    d["verdict"] = "충족"
    r = next(r for r in doc["results"] if (r["case_id"], r["repeat"]) == ("c07-ambiguous-conflict", 1))
    r["failures"] = [f for f in r["failures"] if f != "followup"]
    r["unmet_count"] = len(r["failures"])


MUTATIONS = {
    # 검수 6404873034 반례: 코드 확정 판정은 포함·제외 대화 구분 없이 바꿀 수 없다(집계를 맞춰도)
    "제외 대화 코드 확정 뒤집기(집계 맞춤)": _flip_excluded_code_verdict,
    "포함 대화 코드 확정 뒤집기(집계 맞춤)": _flip_included_code_verdict_with_totals,
    # 검수 6404873034 반례: 필수 필드가 빠진 행은 KeyError가 아니라 종료 코드 2
    "verdict 필드 삭제": lambda doc: _first(doc, type="item").pop("verdict"),
    "evidence 필드 삭제": lambda doc: _first(doc, type="critical").pop("evidence"),
    "type 필드 삭제": lambda doc: _first(doc, type="item").pop("type"),
    "repeat 문자열": lambda doc: _first(doc, type="item").update(repeat="1"),
    "results failures 필드 삭제": lambda doc: doc["results"][0].pop("failures"),
    "results 개수 문자열": lambda doc: doc["results"][0].update(critical_count="0"),
    "decisions가 목록이 아님": lambda doc: doc.update(decisions={}),
    # 검수자가 시도한 변형
    "없는 dialog_id": lambda doc: _first(doc, type="item", key="period").update(dialog_id="no-such-dialog"),
    "dialog_id와 key 동시 변경": _change_dialog_and_key,
    "failures 바꿔치기(개수 유지)": _swap_failure,
    "results 행 중복 추가": lambda doc: doc["results"].insert(0, dict(doc["results"][5])),
    # 같은 설계에서 나오는 나머지 경우
    "판정 행 빠짐": lambda doc: doc["decisions"].remove(_first(doc, type="item", key="route")),
    "판정 행 중복": lambda doc: doc["decisions"].append(dict(_first(doc, type="critical", source="grader"))),
    "모르는 항목 key": lambda doc: _first(doc, type="item", key="cost").update(key="budget"),
    "다른 칸으로 옮김": _move_row,
    "제외 대화 행 중복": lambda doc: doc["decisions"].append(dict(_first(doc, dialog_id="b-overseas", type="item"))),
    "제외 대화 행 빠짐": lambda doc: doc["decisions"].remove(_first(doc, dialog_id="b-overseas", type="critical")),
    "코드 판정 뒤집기": lambda doc: _first(doc, case_id="c07-ambiguous-conflict", key="followup").update(verdict="충족"),
    "근거 비움": lambda doc: _first(doc, type="item", source="grader").update(evidence=" "),
    "results 행 빠짐": lambda doc: doc["results"].pop(),
    "results 통과 여부만 바꿈": lambda doc: doc["results"][0].update(passed=True),
    "results 개수만 바꿈": lambda doc: doc["results"][0].update(unmet_count=doc["results"][0]["unmet_count"] + 1),
}


@pytest.mark.parametrize("name", list(MUTATIONS))
def test_import_grading_refuses_mismatched_grading(tmp_path, name):
    _import_must_fail(_baseline_copy(tmp_path), MUTATIONS[name])


# ── 16. 미커밋 변경이 있으면 git 출력 바이트의 diff 해시와 경로를 남긴다 ──
# Cloud Build 테스트 단계(python:3.12-slim)에는 git이 없다. GitHub PR 검사(GITHUB_ACTIONS)에서는 건너뛰지 않고 반드시 실행한다.
NO_GIT = shutil.which("git") is None and not os.getenv("GITHUB_ACTIONS")


@pytest.mark.skipif(NO_GIT, reason="git 실행 파일이 없어 임시 저장소를 만들 수 없다(Cloud Build 테스트 이미지). GitHub PR 검사에서는 실행한다")
def test_code_version_hashes_raw_diff_bytes(tmp_path, monkeypatch):
    import hashlib

    repo = tmp_path / "repo"
    repo.mkdir()
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "core.autocrlf=false"]
    run_git = lambda *a: subprocess.run([*git, *a], cwd=repo, check=True, capture_output=True).stdout  # noqa: E731
    run_git("init", "-q")
    (repo / "a.txt").write_bytes(b"plain\n")
    run_git("add", "a.txt")
    run_git("commit", "-q", "-m", "init")
    monkeypatch.setattr(runner.harness, "EVAL_DIR", repo)
    assert runner.code_version()["dirty"] is False
    (repo / "a.txt").write_bytes(b"plain\n\xff\xfe latin-1 \xe9\n")  # UTF-8로 해석할 수 없는 바이트
    (repo / "new.txt").write_bytes(b"x\n")
    v = runner.code_version()
    raw = run_git("diff", "HEAD", "--binary")
    assert b"\xff" in raw or b"GIT binary patch" in raw
    assert v["diff_sha256"] == hashlib.sha256(raw).hexdigest()
    assert v["diff_sha256"] != hashlib.sha256(raw.decode("utf-8", "replace").encode("utf-8")).hexdigest()
    assert v["dirty"] is True and v["dirty_paths"] == ["a.txt", "new.txt"] and v["untracked_paths"] == ["new.txt"]


def test_code_version_without_git_records_unknown(monkeypatch):
    """git이 없는 환경(배포 이미지·Cloud Build 테스트 단계)에서도 code_version은 실패하지 않고 모름(None)으로 남긴다."""
    def no_git(*a, **kw):
        raise FileNotFoundError(2, "No such file or directory", "git")

    monkeypatch.setattr(runner.subprocess, "run", no_git)
    assert runner.code_version() == {"commit": None, "dirty": None, "dirty_files": 0}
