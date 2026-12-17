"""지원 범위를 넘은 요청의 대화 흐름. 모델은 지시를 어기는 경우까지 흉내 내는 대역이고, 외부 조회는 모두 가짜다."""
import json
from datetime import timedelta

import pytest
from langchain_core.messages import AIMessageChunk

import chatbot
import stays
import tools
import trip_plan
import weather
from weather import now_kst

DAY = now_kst().date() + timedelta(days=15)
START, NEXT = DAY.isoformat(), (DAY + timedelta(days=1)).isoformat()
FULL = {"destination": "경주", "start_date": START, "nights": 2, "adults": 2, "need_stay": True}
OLD_PLAN = "## 일정\n### 1일차\n### 2일차\n### 3일차\n### 4일차 - 3박 4일 마지막 날"


class FakeLLM:
    """script의 항목 하나가 모델 응답 하나다. 문자열이면 글, 목록이면 한 응답에 담긴 도구 호출들."""
    script: list = []

    def __init__(self, *a, **k):
        pass

    def bind_tools(self, tools_):
        return self

    def stream(self, messages):
        reply = FakeLLM.script.pop(0)
        if isinstance(reply, str):
            yield AIMessageChunk(content=reply)
            return
        yield AIMessageChunk(content="", tool_call_chunks=[
            {"name": name, "args": json.dumps(args), "id": f"c{len(FakeLLM.script)}-{i}", "index": i} for i, (name, args) in enumerate(reply)
        ])


@pytest.fixture(autouse=True)
def fakes(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setattr(chatbot, "ChatOpenAI", FakeLLM)
    monkeypatch.setattr(tools, "_search", lambda region, category: [{"name": "첨성대", "address": "경주", "map_link": "http://place.map.kakao.com/1", "x": "129.2", "y": "35.8"}])
    monkeypatch.setattr(weather, "forecast", lambda region, date: {"status": "ok", "source": "t", "queried_at": "q", "region": region, "date": START, "weekday": "토", "temp_max": 18.0, "temp_min": 10.0, "precip_prob": 10, "units": {}})


@pytest.fixture
def stay_calls(monkeypatch):
    calls = []

    def fake(*args):
        calls.append(args)
        return {"stays": [{"gid": 7, "name": "바다호텔", "price": "150,000원/박", "booking_link": "https://accommodation.myrealtrip.com/union/products/7?x=1"}], "source": "s", "queried_at": "q", "params": {}}

    monkeypatch.setattr(stays, "search_stays", fake)
    return calls


def save(**args):
    return ("save_trip_info", args)


def find_stays(nights=1):
    return ("find_stays", {"keyword": "경주", "check_in": START, "check_out": (DAY + timedelta(days=nights)).isoformat(), "adults": 2})


def talk(script, facts=None, offer=False, question="질문"):
    """한 사용자 턴을 실행하고 (화면에 보낸 글자, final 이벤트)를 돌려준다."""
    FakeLLM.script = list(script)
    events = list(chatbot.ask_events(question, [], facts or {}, offer))
    return "".join(e["text"] for e in events if e["type"] == "token"), events[-1]


def trip_of(final):
    return final["facts"]["trip"]


# ── 1. 거절된 턴에 모델이 값을 줄여 다시 저장하지 못한다 ──
@pytest.mark.parametrize("over,shrunk,message", [
    ({"adults": 6}, {"adults": 5}, trip_plan.PEOPLE_LIMIT),
    ({"adults": 4, "children": 2}, {"children": 1}, trip_plan.PEOPLE_LIMIT),
    ({"nights": 3}, {"nights": 2}, trip_plan.NIGHTS_LIMIT),
])
@pytest.mark.parametrize("same_response", [True, False])
def test_model_cannot_save_a_reduced_value_in_the_refused_turn(over, shrunk, message, same_response):
    calls = [save(**{**FULL, **over}), save(**shrunk)]
    sent, final = talk([calls] if same_response else [[calls[0]], [calls[1]], "정리했어요."])
    assert final["offer"] is False and message in final["answer"] and message in sent
    assert not set(over) & set(trip_of(final))


def test_user_can_correct_the_refused_value_in_the_next_turn():
    _, refused = talk([[save(**{**FULL, "adults": 6})], "몇 명인가요?"])
    _, final = talk([[save(adults=5)]], refused["facts"], question="5명으로 할게요")
    assert final["offer"] == "plan" and trip_of(final)["adults"] == 5 and trip_plan.PEOPLE_LIMIT not in final["answer"]


def test_split_calls_do_not_leave_part_of_the_refused_people():
    """한 턴에 성인 4명과 아동 2명을 나눠 저장해도 성인만 남겨 4명 계획을 권하지 않는다."""
    _, final = talk([[save(**{**FULL, "adults": 4}), save(children=2)], "정리했어요."])
    assert final["offer"] is False and "adults" not in trip_of(final) and "children" not in trip_of(final)


def test_total_over_limit_across_turns_is_not_offered_as_a_smaller_plan():
    """앞 턴의 성인 4명에 아동 2명을 더하면 거절하고, 4명 계획의 동의 버튼을 보여 주지 않는다."""
    _, first = talk([[save(destination="경주", adults=4)], "나머지를 알려 주세요."])
    _, final = talk([[save(start_date=START, nights=1, need_stay=False, children=2)], "정리했어요."], first["facts"])
    assert final["offer"] is False and final["answer"].startswith(trip_plan.PEOPLE_LIMIT)
    _, fixed = talk([[save(adults=4)]], final["facts"], question="그럼 성인 4명만 갈게요")
    assert fixed["offer"] == "plan" and "성인 4명" in fixed["answer"]


def test_other_question_after_a_refusal_is_answered_not_replaced_by_the_summary():
    """조건은 모였지만 거절 때문에 요약을 미룬 상태에서 날씨를 물으면 날씨를 답한다."""
    _, first = talk([[save(destination="경주", adults=4)], "나머지를 알려 주세요."])
    _, refused = talk([[save(start_date=START, nights=1, need_stay=False, children=2)]], first["facts"])
    _, final = talk([[("get_weather", {"region": "경주", "date": START})], "맑아요."], refused["facts"])
    assert final["answer"].startswith("맑아요.")


# ── 2. 거절 안내는 모델 문구와 상관없이 화면과 최종 응답에 나간다 ──
@pytest.mark.parametrize("args,message", [
    ({"nights": 3}, trip_plan.NIGHTS_LIMIT),
    ({"nights": 4}, trip_plan.NIGHTS_LIMIT),
    ({"adults": 4, "children": 2}, trip_plan.PEOPLE_LIMIT),
])
def test_refusal_reaches_the_user_when_conditions_are_missing(args, message):
    sent, final = talk([[save(**args)], "목적지와 출발일을 알려 주세요."])
    for text in (sent, final["answer"]):
        assert text.count(message) == 1 and "목적지" in text and "출발일" in text
    assert final["offer"] is False


@pytest.mark.parametrize("args,word", [({"adults": 0}, "성인"), ({"nights": -1}, "몇 박"), ({"start_date": (now_kst().date() - timedelta(days=1)).isoformat()}, "출발일")])
def test_other_refused_values_are_also_explained(args, word):
    if "start_date" in args and now_kst().date().timetuple().tm_yday == 1:
        pytest.skip("어제가 작년이 되는 날")
    sent, final = talk([[save(**args)], "알겠어요."])
    assert "다시" in final["answer"] and word in final["answer"] and final["answer"] == sent


def test_unreadable_date_is_explained_if_the_model_leaves_it_out():
    sent, final = talk([[save(start_date="언젠가")], "목적지가 어디인가요?"])
    assert "출발일을 이해하지 못했어요" in final["answer"] and final["answer"] == sent


def test_refused_change_to_a_finished_plan_does_not_let_the_model_rewrite_it():
    sent, final = talk([[save(nights=3)], OLD_PLAN], {"trip": {**FULL, "stage": "done"}}, question="3박으로 늘려줘")
    assert "4일차" not in sent + final["answer"] and trip_plan.NIGHTS_LIMIT in final["answer"]
    assert trip_of(final)["nights"] == 2 and trip_of(final)["stage"] == "done"


OLD = [({"nights": 3}, trip_plan.NIGHTS_LIMIT, "몇 박인지"), ({"adults": 4, "children": 4}, trip_plan.PEOPLE_LIMIT, "성인 인원")]


@pytest.mark.parametrize("old,message,lost", OLD)
@pytest.mark.parametrize("stage,offer,script", [
    ("confirm", "plan", [[("confirm_trip_plan", {})], OLD_PLAN]),
    ("confirm", "plan", [OLD_PLAN]),
    ("confirm", "plan", [[("confirm_trip_plan", {}), save(nights=2, adults=2, children=0)], OLD_PLAN]),
    ("done", False, [OLD_PLAN]),
    ("done", False, [[("search_places", {"region": "경주", "category": "맛집"})], OLD_PLAN]),
    ("done", False, [[save(style="맛집 위주")], OLD_PLAN]),
])
def test_old_conversation_over_the_limit_asks_again(old, message, lost, stage, offer, script):
    sent, final = talk(script, {"trip": {**FULL, **old, "stage": stage}}, offer, "2일차 문구만 고쳐줘")
    assert "4일차" not in sent + final["answer"] and message in sent and message in final["answer"]
    assert final["offer"] is False and trip_plan.missing(trip_of(final)) == [lost]
    # 다시 시도해도 조건을 새로 받기 전에는 예전 계획을 고쳐 쓰지 않는다.
    sent, final = talk([OLD_PLAN], final["facts"], question="2일차만 고쳐 달라니까")
    assert "4일차" not in sent + final["answer"] and message in final["answer"]


def test_old_conversation_continues_after_the_user_gives_supported_conditions():
    _, asked = talk([OLD_PLAN], {"trip": {**FULL, "nights": 3, "stage": "done"}})
    _, final = talk([[save(nights=1)]], asked["facts"], question="1박으로 할게요")
    assert final["offer"] == "plan" and "1박 2일" in final["answer"]
    _, plan = talk([[("confirm_trip_plan", {})], "## 여행 개요\n1박 2일"], final["facts"], "plan")
    assert plan["answer"] == "## 여행 개요\n1박 2일" and trip_of(plan)["stage"] == "done"


def test_old_conversation_still_answers_separate_lookups(stay_calls):
    sent, final = talk([[find_stays(3)], OLD_PLAN], {"trip": {**FULL, "nights": 3, "stage": "done"}}, question="경주 숙소 3박 찾아줘")
    assert len(stay_calls) == 1 and "바다호텔" in final["answer"] and "products/7" in final["answer"]
    assert "4일차" not in sent + final["answer"] and final["trace"]["grounded"] is True


def test_lookup_text_shows_only_looked_up_values():
    info = {"name": "첨성대", "status": "found", "weekly_hours": {"sat": "09:00-18:00"}, "menu": [], "sources": [{"title": "t", "url": "https://example.com/x"}]}
    text = chatbot._lookup_text([
        {"tool": "save_trip_info", "status": "success"},
        {"tool": "get_places_info", "status": "partial", "count": 1, "infos": [info, {"name": "미확인", "status": "not_found"}]},
        {"tool": "get_weather", "status": "out_of_range", "result": {}},
    ])
    assert "토 09:00-18:00" in text and "https://example.com/x" in text and "미확인 · 확인 필요" in text and "찾지 못했어요" in text
    assert chatbot._lookup_text([{"tool": "save_trip_info", "status": "success"}]) == ""


# ── 3. 계획에 속한 숙소 조회는 동의와 숙소 필요 여부를 먼저 확인한다 ──
DAY_TRIP = {"destination": "경주", "start_date": START, "nights": 0, "adults": 2}


@pytest.mark.parametrize("calls", [
    [save(**DAY_TRIP), find_stays()],
    [find_stays(), save(**DAY_TRIP)],
    [save(**{**FULL, "nights": 1}), find_stays()],  # 숙소가 필요해도 동의 전에는 조회하지 않는다
])
def test_stays_are_not_looked_up_while_collecting_conditions(stay_calls, calls):
    _, final = talk([calls])
    assert stay_calls == [] and final["offer"] == "plan" and "작성**할까요" in final["answer"]
    assert {s["status"] for s in final["trace"]["steps"]} == {"success", "skipped"}


@pytest.mark.parametrize("trip,expected", [(DAY_TRIP, 0), ({**FULL, "need_stay": False}, 0), ({**FULL, "nights": 1}, 1), (FULL, 1)])
def test_stays_in_the_same_response_as_consent_follow_the_conditions(stay_calls, trip, expected):
    talk([[("confirm_trip_plan", {}), find_stays(max(trip["nights"], 1))], "계획"], {"trip": {**trip, "stage": "confirm"}}, "plan")
    assert len(stay_calls) == expected


@pytest.mark.parametrize("facts", [{}, {"trip": {**DAY_TRIP, "stage": "done"}}, {"trip": {"destination": "경주", "stage": "intake"}}])
def test_separate_stay_question_is_unchanged(stay_calls, facts):
    _, final = talk([[find_stays(3)], "바다호텔을 찾았어요."], facts, question="경주 숙소 3박 찾아줘")
    assert len(stay_calls) == 1 and final["answer"] == "바다호텔을 찾았어요."
