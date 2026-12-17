import json
from datetime import timedelta

import pytest
from langchain_core.messages import AIMessageChunk

import chatbot
import config
import place_info
import stays
import tools
import trip_plan
import weather
from weather import now_kst

START = (now_kst().date() + timedelta(days=15)).isoformat()
FULL = {"destination": "제주", "start_date": START, "nights": 2, "adults": 2, "need_stay": True}


# ── 조건 저장·검증 (모델 없음) ──
def test_update_merges_and_reports_missing():
    trip, errors, _ = trip_plan.update(None, {"destination": "제주", "adults": 2})
    assert errors == [] and trip["stage"] == "intake"
    assert trip_plan.missing(trip) == ["출발일", "몇 박인지", "숙소 조회가 필요한지"]
    trip, _, _ = trip_plan.update(trip, {"start_date": START, "nights": 2, "need_stay": False})
    assert trip_plan.complete(trip)


def test_invalid_values_are_rejected_not_saved():
    trip, errors, _ = trip_plan.update(None, {"start_date": "13월 45일", "nights": 99, "adults": 0, "need_stay": "yes", "destination": "  "})
    assert len(errors) == 4 and trip == {"stage": "intake"}
    _, errors, _ = trip_plan.update(None, {"start_date": "언젠가"})
    assert errors


def test_stale_year_in_start_date_is_corrected_with_a_note():
    """모델이 '2023-10-24'처럼 지난 해를 넣으면 올해 기준으로 바로잡고, 모델에게 알리며, 요약에서 사용자가 확인한다."""
    stale = str(int(START[:4]) - 3) + START[4:]
    trip, errors, notes = trip_plan.update(None, {"start_date": stale})
    assert errors == [] and trip["start_date"] == START
    assert notes and START in notes[0]
    full, _, _ = trip_plan.update(None, {**FULL, "start_date": stale})
    assert START in trip_plan.summary(full)


def test_month_day_and_relative_start_dates_are_resolved():
    trip, errors, notes = trip_plan.update(None, {"start_date": "다음 주 토요일"})
    assert errors == [] and trip["start_date"] > weather.now_kst().date().isoformat() and notes == []


def test_changing_a_condition_reopens_confirmation():
    trip, _, _ = trip_plan.update(None, FULL)
    trip["stage"] = "done"
    same, _, _ = trip_plan.update(trip, {"destination": "제주"})
    assert same["stage"] == "done"  # 같은 값을 다시 말해도 바뀌지 않는다
    changed, _, _ = trip_plan.update(trip, {"nights": 1})
    assert changed["stage"] == "intake"


def test_summary_has_dates_and_question():
    trip, _, _ = trip_plan.update(None, {**FULL, "children": 1, "budget": "1인 30만원"})
    text = trip_plan.summary(trip)
    assert "2박 3일" in text and "성인 2명, 아동 1명" in text and "1인 30만원" in text and "작성**할까요" in text
    assert trip_plan.check_out(trip) > START


# ── 지원 범위: 당일치기~2박 3일, 성인+아동 최대 5명 ──
@pytest.mark.parametrize("nights", [0, 1, 2])
def test_supported_nights_are_saved(nights):
    trip, errors, _ = trip_plan.update(None, {**FULL, "nights": nights})
    assert errors == [] and trip["nights"] == nights and trip_plan.complete(trip)


@pytest.mark.parametrize("nights", [3, 13])
def test_nights_over_limit_are_refused_not_reduced(nights):
    trip, errors, _ = trip_plan.update(None, {**FULL, "nights": nights})
    assert errors == [trip_plan.NIGHTS_LIMIT] and "2박 3일" in errors[0]
    assert "nights" not in trip and trip_plan.missing(trip) == ["몇 박인지"]


def test_negative_nights_are_refused():
    trip, errors, _ = trip_plan.update(None, {"nights": -1})
    assert len(errors) == 1 and "nights" not in trip


@pytest.mark.parametrize("people", [{"adults": 1}, {"adults": 5}, {"adults": 5, "children": 0}, {"adults": 3, "children": 2}, {"adults": 1, "children": 4}])
def test_up_to_five_people_are_saved(people):
    trip, errors, _ = trip_plan.update(None, people)
    assert errors == [] and people.items() <= trip.items()


@pytest.mark.parametrize("people", [{"adults": 6}, {"adults": 5, "children": 1}, {"adults": 1, "children": 5}, {"children": 5}])
def test_six_people_are_refused(people):
    """아동만 먼저 말해도 성인이 최소 1명은 있으므로 5명이면 이미 범위를 넘는다."""
    trip, errors, _ = trip_plan.update(None, people)
    assert errors == [trip_plan.PEOPLE_LIMIT] and "5명" in errors[0] and trip == {"stage": "intake"}


def test_people_told_separately_are_counted_together():
    trip, _, _ = trip_plan.update(None, {"adults": 4})
    trip, errors, _ = trip_plan.update(trip, {"children": 2})
    assert errors == [trip_plan.PEOPLE_LIMIT] and trip["adults"] == 4 and "children" not in trip
    trip, errors, _ = trip_plan.update(trip, {"children": 1})
    assert errors == [] and trip["children"] == 1
    trip, errors, _ = trip_plan.update(trip, {"adults": 3, "children": 2})  # 둘을 함께 바꾸면 새 값끼리 더한다
    assert errors == [] and (trip["adults"], trip["children"]) == (3, 2)


@pytest.mark.parametrize("args", [{"adults": 0}, {"adults": 0, "children": 2}])
def test_at_least_one_adult_is_required(args):
    trip, errors, _ = trip_plan.update(None, args)
    assert len(errors) == 1 and "성인" in errors[0] and "성인 인원" in trip_plan.missing(trip)


def test_day_trip_does_not_need_a_stay_answer():
    trip, errors, _ = trip_plan.update(None, {"destination": "강릉", "start_date": START, "nights": 0, "adults": 2})
    assert errors == [] and trip_plan.complete(trip) and not trip_plan.needs_stay(trip)
    assert trip_plan.check_out(trip) == START  # 출발일과 귀가일이 같다
    text = trip_plan.summary(trip)
    assert f"{START} (당일치기)" in text and "숙소" not in text and "0박" not in text


def test_day_trip_changed_to_overnight_asks_about_stay_again():
    trip, _, _ = trip_plan.update(None, {**FULL, "nights": 0, "need_stay": False})
    trip["stage"] = "confirm"
    trip, _, _ = trip_plan.update(trip, {"nights": 1})
    assert trip["stage"] == "intake" and trip_plan.missing(trip) == ["숙소 조회가 필요한지"]


def test_model_instructions_state_the_same_limits_as_the_code():
    limits = ("당일치기부터 최대 2박 3일", "최대 5명")
    assert (config.MAX_TRIP_NIGHTS, config.MAX_TRAVELERS) == (2, 5)
    for text in (config.SYSTEM_PROMPT, trip_plan.save_trip_info.description):
        assert all(x in text for x in limits)
    assert "{" not in config.SYSTEM_PROMPT  # f-string 값이 모두 채워졌다


# ── 에이전트 흐름 (모델·외부 호출은 가짜) ──
class ScriptedLLM:
    script: list = []
    bound: list = []

    def __init__(self, *a, **k):
        pass

    def bind_tools(self, tools_):
        ScriptedLLM.bound.append({t.name for t in tools_})
        return self

    def stream(self, messages):
        kind, *rest = ScriptedLLM.script.pop(0)
        if kind == "text":
            yield AIMessageChunk(content=rest[0])
        else:
            name, args = rest
            yield AIMessageChunk(content="", tool_call_chunks=[{"name": name, "args": json.dumps(args), "id": f"c{len(ScriptedLLM.script)}", "index": 0}])


@pytest.fixture
def llm(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setattr(chatbot, "ChatOpenAI", ScriptedLLM)
    ScriptedLLM.script, ScriptedLLM.bound = [], []
    return ScriptedLLM


def run(question, facts, offer_pending=False):
    events = list(chatbot.ask_events(question, [], facts, offer_pending))
    return events, events[-1]


def test_missing_info_is_asked_not_assumed(llm):
    llm.script = [("tool", "save_trip_info", {"destination": "제주"}), ("text", "출발일, 몇 박, 인원, 숙소 조회 여부를 알려 주세요.")]
    _, final = run("제주 여행 계획 짜줘", {})
    assert final["type"] == "final" and final["offer"] is False
    assert final["facts"]["trip"]["destination"] == "제주" and final["facts"]["trip"]["stage"] == "intake"
    assert "수집 중" in final["trace"]["end"] and final["trace"]["steps"][0]["missing"]
    assert llm.bound[0] >= {"save_trip_info"} and "confirm_trip_plan" not in llm.bound[0]


def test_complete_info_asks_for_consent_without_another_model_call(llm):
    llm.script = [("tool", "save_trip_info", FULL)]  # 두 번째 모델 호출이 있으면 빈 스크립트에서 실패한다
    events, final = run("제주 ... 모두 말함", {})
    assert final["offer"] == "plan" and final["facts"]["trip"]["stage"] == "confirm"
    assert "작성**할까요" in final["answer"] and "숙소 조회: 필요" in final["answer"]
    assert any(e["type"] == "token" for e in events)


def test_consent_composes_plan_with_wider_limits_and_no_draft_card(llm, monkeypatch):
    monkeypatch.setattr(tools, "_search", lambda region, category: [{"name": "협재해수욕장", "address": "제주", "map_link": "http://place.map.kakao.com/1", "x": "126.2", "y": "33.3"}])
    monkeypatch.setattr(weather, "forecast", lambda region, date: {"status": "ok", "source": "t", "queried_at": "q", "region": region, "date": START, "weekday": "토", "temp_max": 18.0, "temp_min": 10.0, "precip_prob": 10, "units": {}})
    monkeypatch.setattr(place_info, "_cache_get", None)
    monkeypatch.setattr(place_info, "_web_search", lambda n, a, k: (json.dumps({"found": True, "weekly_hours": {"sat": "09:00-18:00"}}), [{"title": "t", "url": "https://example.com/x"}]))
    monkeypatch.setattr(stays, "search_stays", lambda *a, **k: {"stays": [{"gid": 7, "name": "바다호텔", "booking_link": "https://accommodation.myrealtrip.com/union/products/7?x=1"}], "source": "s", "queried_at": "q", "params": {}})
    trip, _, _ = trip_plan.update(None, FULL)
    trip["stage"] = "confirm"
    llm.script = [
        ("tool", "confirm_trip_plan", {}),
        ("tool", "search_places", {"region": "제주", "category": "관광지"}),
        ("tool", "get_weather", {"region": "제주", "date": START}),
        ("tool", "find_stays", {"keyword": "제주", "check_in": START, "check_out": trip_plan.check_out(trip), "adults": 2}),
        ("tool", "get_places_info", {"places": [{"name": "협재해수욕장", "address": "제주"}], "kind": "attraction", "dates": [START]}),
        ("text", "## 여행 개요\n[협재해수욕장](http://place.map.kakao.com/1) / [바다호텔](https://accommodation.myrealtrip.com/union/products/7?x=1)"),
    ]
    _, final = run("네, 작성해 주세요", {"trip": trip, "places": None}, offer_pending="plan")
    assert "confirm_trip_plan" in llm.bound[0]
    assert final["offer"] is False  # 장소+날씨가 있어도 초안 카드를 따로 묻지 않는다
    assert final["facts"]["trip"]["stage"] == "done"
    t = final["trace"]
    assert t["tool_limit"] == 9 and t["tool_calls"] == 5 and t["grounded"] is True and "여행 계획을 작성" in t["end"]
    assert t["steps"][-1]["tool"] == "get_places_info" and t["steps"][-1]["infos"][0]["status"] == "found"


def test_plan_with_unlisted_link_is_flagged(llm, monkeypatch):
    monkeypatch.setattr(tools, "_search", lambda region, category: [{"name": "a", "address": "b", "map_link": "http://place.map.kakao.com/1", "x": "1", "y": "2"}])
    trip, _, _ = trip_plan.update(None, FULL)
    trip["stage"] = "confirm"
    llm.script = [("tool", "confirm_trip_plan", {}), ("tool", "search_places", {"region": "제주", "category": "관광지"}), ("text", "http://place.map.kakao.com/999")]
    _, final = run("네", {"trip": trip}, offer_pending="plan")
    assert final["trace"]["grounded"] is False


def test_confirm_before_ready_is_an_error(llm):
    msg, log, facts = chatbot._run_trip_tool({"name": "confirm_trip_plan", "args": {}, "id": "x"}, {"trip": {"stage": "intake"}})
    assert log["status"] == "error" and msg.content.startswith("도구 오류") and facts["trip"]["stage"] == "intake"


# ── 지원 범위 흐름 (모델·외부 호출은 가짜) ──
@pytest.fixture
def lookups(monkeypatch):
    """장소·날씨·숙소 조회를 가짜로 바꾸고 숙소 조회 호출을 기록한다."""
    calls = []
    monkeypatch.setattr(tools, "_search", lambda region, category: [{"name": "경포대", "address": "강릉", "map_link": "http://place.map.kakao.com/1", "x": "128.9", "y": "37.8"}])
    monkeypatch.setattr(weather, "forecast", lambda region, date: {"status": "ok", "source": "t", "queried_at": "q", "region": region, "date": START, "weekday": "토", "temp_max": 18.0, "temp_min": 10.0, "precip_prob": 10, "units": {}})

    def fake_stays(*args):
        calls.append(args)
        return {"stays": [], "source": "s", "queried_at": "q", "params": {}}

    monkeypatch.setattr(stays, "search_stays", fake_stays)
    return calls


def compose(llm, trip, *, stay_call):
    llm.script = [
        ("tool", "confirm_trip_plan", {}),
        ("tool", "search_places", {"region": "강릉", "category": "관광지"}),
        ("tool", "get_weather", {"region": "강릉", "date": START}),
        *([("tool", "find_stays", {"keyword": "강릉", "check_in": START, "check_out": trip_plan.check_out(trip), "adults": 2})] if stay_call else []),
        ("text", "## 여행 개요\n[경포대](http://place.map.kakao.com/1)"),
    ]
    _, final = run("네", {"trip": {**trip, "stage": "confirm"}}, offer_pending="plan")
    assert llm.script == []  # 준비한 모델 응답을 모두 썼다(중간에 끝나지 않았다)
    return final


def test_day_trip_goes_from_request_to_plan_without_stays(llm, lookups):
    llm.script = [("tool", "save_trip_info", {"destination": "강릉", "start_date": START, "nights": 0, "adults": 3, "children": 2})]
    _, asked = run("강릉 당일치기, 성인 3명 아이 2명", {})
    assert asked["offer"] == "plan" and "당일치기" in asked["answer"] and "숙소" not in asked["answer"]
    final = compose(llm, asked["facts"]["trip"], stay_call=False)
    assert final["facts"]["trip"]["stage"] == "done" and lookups == []
    assert {s["status"] for s in final["trace"]["steps"]} <= {"success", "ok"}


def test_find_stays_is_blocked_while_composing_a_day_trip(llm, lookups):
    """모델이 지시를 어기고 숙소 도구를 불러도 조회하지 않고, 오류로 처리하지 않는다."""
    trip, _, _ = trip_plan.update(None, {**FULL, "nights": 0})
    final = compose(llm, trip, stay_call=True)
    step = final["trace"]["steps"][-1]
    assert lookups == [] and step["tool"] == "find_stays" and step["status"] == "skipped" and "숙소가 필요 없는" in step["note"]
    assert final["facts"]["trip"]["stage"] == "done" and final["answer"].startswith("## 여행 개요")
    msg, _ = chatbot._skip_stay({"name": "find_stays", "args": {}, "id": "x"})
    assert "오류" not in msg.content


@pytest.mark.parametrize("nights", [1, 2])
def test_overnight_trip_still_looks_up_stays(llm, lookups, nights):
    trip, _, _ = trip_plan.update(None, {**FULL, "nights": nights})
    compose(llm, trip, stay_call=True)
    assert len(lookups) == 1 and lookups[0][1:3] == (START, trip_plan.check_out(trip))


def test_overnight_trip_without_stay_is_not_looked_up(llm, lookups):
    trip, _, _ = trip_plan.update(None, {**FULL, "need_stay": False})
    compose(llm, trip, stay_call=True)
    assert lookups == []


def test_confirm_guide_mentions_stays_only_when_needed():
    def guide(**changes):
        trip, _, _ = trip_plan.update(None, {**FULL, **changes})
        msg, _, _ = chatbot._run_trip_tool({"name": "confirm_trip_plan", "args": {}, "id": "x"}, {"trip": {**trip, "stage": "confirm"}})
        return msg.content

    day = guide(nights=0)
    assert "find_stays(" not in day and "당일치기이므로" in day and f"dates=['{START}']" in day
    assert "find_stays(keyword=제주" in guide(nights=1)


def test_refused_change_is_explained_before_the_unchanged_summary(llm):
    trip, _, _ = trip_plan.update(None, FULL)
    trip["stage"] = "confirm"
    llm.script = [("tool", "save_trip_info", {"nights": 3})]
    _, final = run("3박으로 바꿔줘", {"trip": trip}, offer_pending="plan")
    assert final["answer"].startswith(trip_plan.NIGHTS_LIMIT) and "2박 3일)" in final["answer"]
    assert final["offer"] == "plan" and final["facts"]["trip"]["nights"] == 2


def test_refusal_is_shown_even_if_the_model_shrinks_the_value_itself(llm):
    llm.script = [("tool", "save_trip_info", {**FULL, "adults": 6}), ("tool", "save_trip_info", {"adults": 5})]
    _, final = run("제주 2박, 어른 6명", {})
    assert final["answer"].startswith(trip_plan.PEOPLE_LIMIT) and "성인 5명" in final["answer"]


def test_corrected_date_error_is_not_shown_in_summary(llm):
    llm.script = [("tool", "save_trip_info", {**FULL, "start_date": "언젠가"}), ("tool", "save_trip_info", {"start_date": START})]
    _, final = run("제주", {})
    assert final["answer"].startswith("**여행 조건을 정리했어요**")


@pytest.mark.parametrize("old,lost,message", [
    ({"nights": 5}, "몇 박인지", trip_plan.NIGHTS_LIMIT),
    ({"adults": 4, "children": 4}, "성인 인원", trip_plan.PEOPLE_LIMIT),
])
def test_old_conversation_over_the_limit_is_not_composed(llm, lookups, old, lost, message):
    """범위를 좁히기 전에 저장된 조건에 동의해도 계획으로 이어지지 않는다."""
    llm.script = [("tool", "confirm_trip_plan", {}), ("text", message)]
    _, final = run("네", {"trip": {**FULL, **old, "stage": "confirm"}}, offer_pending="plan")
    trip = final["facts"]["trip"]
    assert trip["stage"] == "intake" and trip_plan.missing(trip) == [lost]
    assert final["trace"]["steps"][0]["errors"] == [message] and "수집 중" in final["trace"]["end"]
