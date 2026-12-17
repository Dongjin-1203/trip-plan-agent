"""지원 범위를 넘은 요청의 대화 흐름. 모델은 지시를 어기는 경우까지 흉내 내는 대역이고, 외부 조회는 모두 가짜다."""
import json
from datetime import timedelta
from itertools import permutations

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


# ── 4. 한 턴의 저장은 최종 상태를 한 번에 계산한다 (호출 순서·묶음과 무관) ──
def orders(*calls):
    """같은 저장을 순서대로, 거꾸로 부르는 두 경우."""
    return [list(calls), list(reversed(calls))]


@pytest.mark.parametrize("calls", [
    *orders(save(nights=1), save(nights=4)),
    *orders(save(nights=1, style="맛집"), save(nights=3), save(nights=2)),
])
def test_old_plan_stays_blocked_after_a_mixed_response(calls):
    """유효한 값과 거절된 값이 섞이면 차단이 다음 턴에도 유지되고, 조건이 모두 모여야 풀린다."""
    _, asked = talk([OLD_PLAN], {"trip": {**FULL, "nights": 3, "stage": "done"}})
    _, mixed = talk([calls, OLD_PLAN], asked["facts"])
    assert trip_plan.NIGHTS_LIMIT in mixed["answer"] and mixed["offer"] is False and "nights" not in trip_of(mixed)
    sent, final = talk([OLD_PLAN], mixed["facts"], question="기존 일정 표현만 다듬어줘")
    assert "4일차" not in sent + final["answer"] and trip_plan.RESET_NOTICE in final["answer"]
    _, fixed = talk([[save(nights=1)]], final["facts"], question="1박으로 할게요")
    assert fixed["offer"] == "plan" and "1박 2일" in fixed["answer"]


@pytest.mark.parametrize("calls", [*orders(save(adults=3, children=0), save(nights=4)), [save(adults=3, children=0, nights=4)]])
def test_old_plan_stays_blocked_when_another_condition_is_refused(calls):
    """지워진 인원을 새로 받아 항목이 다 차더라도, 같은 응답에서 기간을 거절했으면 아직 확인된 조건이 아니다."""
    _, asked = talk([OLD_PLAN], {"trip": {**FULL, "adults": 4, "children": 4, "stage": "done"}})
    _, mixed = talk([calls, OLD_PLAN], asked["facts"])
    assert trip_of(mixed)["adults"] == 3 and mixed["offer"] is False
    sent, final = talk([OLD_PLAN], mixed["facts"], question="기존 일정 표현만 다듬어줘")
    assert "4일차" not in sent + final["answer"]
    _, fixed = talk([[save(nights=2)]], final["facts"], question="2박 그대로요")
    assert fixed["offer"] == "plan" and "성인 3명" in fixed["answer"] and "2박 3일" in fixed["answer"]


@pytest.mark.parametrize("stage,offer", [("confirm", "plan"), ("done", False)])
@pytest.mark.parametrize("calls", [
    *orders(save(nights=0), save(nights=4)),
    *orders(save(nights=0, need_stay=False), save(nights=4)),  # 당일치기에 딸려 온 숙소 값도 함께 버린다
])
def test_refused_period_leaves_no_side_effects(calls, stage, offer):
    _, final = talk([calls, "숙소가 필요한가요?"], {"trip": {**FULL, "stage": stage}}, offer)
    assert {k: v for k, v in trip_of(final).items() if k != "stage"} == FULL and trip_of(final)["stage"] == stage
    assert trip_plan.NIGHTS_LIMIT in final["answer"] and final["offer"] == offer
    _, following = talk([[save(style="맛집 위주")]], final["facts"], final["offer"])
    assert following["offer"] == "plan" and "2박 3일" in following["answer"] and "숙소 조회: 필요" in following["answer"]


@pytest.mark.parametrize("calls", [
    *orders(save(nights=0), save(nights=4), save(destination="부산", need_stay=False)),
    *orders(save(nights=0, destination="부산"), save(nights=4, need_stay=False)),
    [save(nights=4, destination="부산", need_stay=False)],
])
def test_separate_valid_changes_are_kept_with_a_refusal(calls):
    _, final = talk([calls], {"trip": {**FULL, "stage": "confirm"}}, "plan")
    assert trip_of(final) == {**FULL, "destination": "부산", "need_stay": False, "stage": "confirm"}
    assert final["answer"].startswith(trip_plan.NIGHTS_LIMIT) and "부산" in final["answer"] and final["offer"] == "plan"


@pytest.mark.parametrize("calls", [
    *orders(save(adults=5), save(adults=6)),
    *orders(save(adults=3), save(children=3)),
    *orders(save(adults=0), save(children=2), save(adults=3)),
    *orders(save(adults=4, children=2), save(adults=2, children=1)),
])
def test_refused_people_are_restored_in_any_order(calls):
    _, final = talk([calls], {"trip": {**FULL, "children": 1, "stage": "confirm"}}, "plan")
    assert (trip_of(final)["adults"], trip_of(final)["children"]) == (2, 1) and "다시 알려 주세요" in final["answer"]


@pytest.mark.parametrize("calls", orders(save(adults=3), save(children=2)))
def test_valid_people_in_separate_calls_replace_the_old_ones_in_any_order(calls):
    """기존 성인 4명에서 성인 3명·아동 2명으로 바꾸면, 나눠 불러도 새 값끼리 더한 5명으로 본다."""
    _, final = talk([calls], {"trip": {**FULL, "adults": 4, "stage": "confirm"}}, "plan")
    assert (trip_of(final)["adults"], trip_of(final)["children"]) == (3, 2) and final["answer"].startswith("**여행 조건을")


def test_refusal_in_a_later_response_undoes_earlier_side_effects_of_the_turn():
    _, final = talk([[save(destination="부산", nights=0)], [save(nights=4)]], {"trip": {**{k: v for k, v in FULL.items() if k != "start_date"}, "stage": "intake"}})
    assert trip_of(final)["nights"] == 2 and trip_of(final)["need_stay"] is True and trip_of(final)["destination"] == "부산"


@pytest.mark.parametrize("calls", orders(save(start_date="언젠가"), save(start_date=NEXT)))
def test_readable_date_wins_over_an_unreadable_one_in_any_order(calls):
    _, final = talk([calls], {"trip": {**FULL, "stage": "confirm"}}, "plan")
    assert trip_of(final)["start_date"] == NEXT and "이해하지 못했어요" not in final["answer"]


@pytest.mark.parametrize("calls", orders(save(nights=1), save(start_date="언젠가")))
def test_old_plan_stays_blocked_while_a_condition_is_unreadable(calls):
    _, asked = talk([OLD_PLAN], {"trip": {**FULL, "nights": 3, "stage": "done"}})
    sent, final = talk([calls, OLD_PLAN], asked["facts"], question="1박, 날짜는 언젠가")
    assert "4일차" not in sent + final["answer"] and trip_plan.DATE_UNREADABLE in final["answer"] and final["offer"] is False
    assert trip_of(final)["reset"]


def test_consent_and_lookups_are_not_run_with_a_refusal(stay_calls):
    _, final = talk([[("confirm_trip_plan", {}), find_stays(2), save(nights=4)]], {"trip": {**FULL, "stage": "confirm"}}, "plan")
    assert stay_calls == [] and [s["tool"] for s in final["trace"]["steps"]] == ["save_trip_info"]
    assert trip_of(final)["stage"] == "confirm" and final["offer"] == "plan"


def test_every_order_of_mixed_saves_gives_the_same_conditions():
    start = {**FULL, "children": 1, "stage": "confirm"}
    saves = [{"nights": 0, "need_stay": False}, {"nights": 4, "style": "맛집"}, {"adults": 5}, {"children": 0, "destination": "부산"}, {"start_date": "언젠가"}]
    results = [trip_plan.apply(start, [list(p)]) for p in permutations(saves)]
    assert all(r.trip == results[0].trip and set(r.refused) == {trip_plan.NIGHTS_LIMIT} for r in results)
    assert results[0].trip == {**FULL, "adults": 5, "children": 0, "destination": "부산", "style": "맛집", "stage": "intake"}


# ── 5. 인원은 실제로 전달된 성인·아동 조합으로 검증한다 ──
FOUR_ONE = {"trip": {**FULL, "adults": 4, "children": 1, "stage": "confirm"}}


def placements(*calls):
    """같은 저장을 한 응답에 모두 담은 경우와 응답마다 하나씩 나눈 경우. 쓰지 않은 모델 응답은 남는다."""
    return [[list(calls)], [[c] for c in calls]]


def people_of(final):
    return trip_of(final)["adults"], trip_of(final)["children"]


@pytest.mark.parametrize("script", [
    *placements(save(adults=4, children=1), save(adults=2, children=3)),
    *placements(save(adults=2, children=3), save(adults=2)),  # 한쪽만 다시 말했지만 조합과 같다
    [[save(children=3), save(adults=2, children=3)]],
    *[[calls] for calls in orders(save(adults=2), save(children=3))],
])
def test_delivered_five_people_are_accepted(script):
    """기존 4+1에서 2+3으로 바꾼다. 전달된 적 없는 4+3을 만들어 거절하지 않고, 동의를 다시 받는다."""
    _, final = talk(script, FOUR_ONE, "plan")
    assert people_of(final) == (2, 3) and trip_of(final)["stage"] == "confirm" and final["offer"] == "plan"
    assert final["answer"].startswith("**여행 조건을") and "성인 2명, 아동 3명" in final["answer"]


@pytest.mark.parametrize("pairs", orders((4, 1), (2, 3), (1, 2)))
def test_last_of_several_valid_combinations_is_summarized(pairs):
    _, final = talk([[save(adults=a, children=c) for a, c in pairs]], {"trip": {**FULL, "stage": "confirm"}}, "plan")
    assert people_of(final) == pairs[-1] and final["answer"].startswith("**여행 조건을") and final["offer"] == "plan"


@pytest.mark.parametrize("script", [
    s for calls in [
        *orders(save(adults=4, children=2), save(adults=2, children=1)),
        *orders(save(adults=4), save(children=2)),
        [save(children=2), save(adults=4, children=2)],
    ] for s in placements(*calls)
    # 유효한 2+1만 온 응답은 그 자리에서 요약으로 끝나므로, 응답을 나눈 '2+1 → 4+2'는 한 턴에 생기지 않는다.
    if s != [[save(adults=2, children=1)], [save(adults=4, children=2)]]
])
def test_delivered_six_people_are_refused(script):
    _, final = talk(script, FOUR_ONE, "plan")
    assert people_of(final) == (4, 1) and final["answer"].startswith(trip_plan.PEOPLE_LIMIT) and final["offer"] == "plan"


@pytest.mark.parametrize("calls", [
    *orders(save(adults=2, children=3), save(adults=4)),
    *orders(save(adults=2, children=2), save(children=1)),
    [save(adults=4), save(children=1), save(adults=2), save(children=3)],
])
def test_unclear_combination_is_asked_again_not_reduced(calls):
    _, final = talk([calls], FOUR_ONE, "plan")
    assert people_of(final) == (4, 1) and final["answer"].startswith(trip_plan.PEOPLE_UNCLEAR) and final["offer"] == "plan"


@pytest.mark.parametrize("unused", [[save(adults=2)], [save(adults=2, children=3)], [("confirm_trip_plan", {})], "인원을 바꿨어요."])
def test_one_side_over_the_limit_ends_the_turn_at_once(stay_calls, unused):
    """아동 3명만 오면 저장된 성인 4명과 7명이다. 모델이 성인을 줄여 저장할 기회 없이 거절하고, 다음 턴의 동의는 4+1에만 적용된다."""
    sent, final = talk([[save(children=3), ("confirm_trip_plan", {}), find_stays()], unused], FOUR_ONE, "plan")
    assert FakeLLM.script == [unused] and stay_calls == [] and len(final["trace"]["steps"]) == 1
    assert people_of(final) == (4, 1) and sent == final["answer"] and sent.startswith(trip_plan.PEOPLE_LIMIT)
    _, agreed = talk([[("confirm_trip_plan", {})], "## 여행 개요"], final["facts"], final["offer"], question="네")
    assert people_of(agreed) == (4, 1) and agreed["facts"]["trip"]["stage"] == "done"


@pytest.mark.parametrize("script", [
    [[save(children=3)], [("draft_travel_plan", {})]],
    *[[calls] for calls in orders(save(children=3), ("draft_travel_plan", {}))],
])
def test_draft_is_not_made_when_people_are_refused(script):
    """장소·날씨를 조회해 초안을 제안한 대화에서도 상한 안내가 초안보다 먼저다."""
    lookups = [("search_places", {"region": "경주", "category": "관광지"}), ("get_weather", {"region": "경주", "date": START})]
    _, offered = talk([lookups, "찾았어요."], {"trip": {**FOUR_ONE["trip"], "stage": "done"}})
    assert offered["offer"] == "draft"
    _, final = talk(script, offered["facts"], "draft", question="아동 3명으로 변경")
    assert "draft" not in final and not final["facts"].get("drafted") and people_of(final) == (4, 1)
    assert final["answer"].startswith(trip_plan.PEOPLE_LIMIT)


def test_one_side_within_the_limit_is_summarized_at_once():
    _, final = talk([[save(adults=2)], "성인 2명으로 바꿨어요."], FOUR_ONE, "plan")
    assert len(FakeLLM.script) == 1 and people_of(final) == (2, 1) and final["answer"].startswith("**여행 조건을") and final["offer"] == "plan"


NO_DATE = {k: v for k, v in FULL.items() if k not in ("start_date", "adults")}


def test_first_people_are_accumulated_over_responses_and_turns():
    _, same_turn = talk([[save(adults=2)], [save(children=3)], "출발일을 알려 주세요."], {"trip": {**NO_DATE, "stage": "intake"}})
    _, first = talk([[save(children=3)], "출발일을 알려 주세요."], {"trip": {**NO_DATE, "stage": "intake"}})
    _, next_turn = talk([[save(adults=2)], "출발일을 알려 주세요."], first["facts"])
    assert people_of(same_turn) == people_of(next_turn) == (2, 3)


@pytest.mark.parametrize("people,calls", [
    ({}, [save(adults=4), save(children=2)]),
    ({}, [save(children=2), save(adults=4)]),
    ({"adults": 2, "children": 1}, [save(adults=4), save(children=2)]),  # 저장된 성인 2명이 아니라 앞 응답의 4명과 더해도 넘는다
    ({"adults": 2, "children": 1}, [save(children=2), save(adults=4)]),
    ({"adults": 4, "children": 1}, [save(adults=2), save(children=3)]),  # 저장된 성인 4명을 기준으로 거절한다
])
def test_people_over_the_limit_across_responses_are_refused(people, calls):
    """다른 조건이 남아 턴이 이어지는 동안 한쪽씩 와도, 초과한 조합을 줄여 저장하지 않는다."""
    _, final = talk([[c] for c in calls], {"trip": {**NO_DATE, **people, "stage": "intake"}})
    assert {k: v for k, v in trip_of(final).items() if k in trip_plan.PEOPLE} == people
    assert final["answer"].startswith(trip_plan.PEOPLE_LIMIT) and final["offer"] is False
