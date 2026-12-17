"""질문 하나가 쓰는 Langfuse 유닛 수(trace 1 + observation 수)를 시나리오별로 잰다.

모델(ScriptedChat)과 외부 API(카카오, Open-Meteo, 마이리얼트립, 웹 검색)는 대역이고, trace는 로컬 수집기로만 보낸다.
모델 응답의 순서(어떤 도구를 한 번에 부르는지)는 실제 모델에 따라 달라진다. 아래 스크립트가 측정 조건이다.
`pytest tests/test_trace_units.py -s`로 표를 출력한다."""
import json
from datetime import timedelta

import pytest

import chatbot
import place_info
import stays
import tools
import tracing
import trip_plan
import weather
from tracekit import Collector, ScriptedChat, enable, fake_chat_openai, kind, units
from weather import now_kst

DAY = now_kst().date() + timedelta(days=15)
START = DAY.isoformat()
FREE_UNITS = 50_000
PER_DAY = 200


def _trip(nights: int) -> dict:
    args = {"destination": "경주", "start_date": START, "nights": nights, "adults": 2, **({"need_stay": True} if nights else {})}
    applied = trip_plan.apply(None, [[args]])
    assert not applied.errors[0] and trip_plan.complete(applied.trip)
    return applied.trip


def _confirmed(nights: int) -> dict:
    return {**_trip(nights), "stage": "confirm"}


PLACES = {"region": "경주", "category": "관광지", "places": [{"name": "첨성대", "address": "경주", "map_link": "http://place.map.kakao.com/1", "lat": 35.8, "lon": 129.2}]}
WEATHER = {"status": "ok", "source": "Open-Meteo", "queried_at": "q", "region": "경주", "date": START, "weekday": "토",
           "temp_max": 8.0, "temp_min": -1.0, "precip_prob": 10, "units": {"temp": "°C"}}
SP = ("search_places", {"region": "경주", "category": "관광지"})
SP_FOOD = ("search_places", {"region": "경주", "category": "맛집"})
GW = ("get_weather", {"region": "경주", "date": START})
INFO = ("get_places_info", {"places": [{"name": "첨성대", "address": "경주"}], "kind": "attraction", "dates": [START]})
INFO_FOOD = ("get_places_info", {"places": [{"name": "식당", "address": "경주"}], "kind": "restaurant"})


def _stay(nights):
    return ("find_stays", {"keyword": "경주", "check_in": START, "check_out": (DAY + timedelta(days=nights)).isoformat(), "adults": 2})


# (이름, 질문, 모델 스크립트, facts, offer, food_request, 기대 observation 수)
SCENARIOS = [
    ("일반 대화", "안녕하세요", ["안녕하세요! 어디로 여행 가세요?"], {}, False, None, 2),
    ("장소 조회", "경주 관광지 알려줘", [[SP], "첨성대를 추천해요."], {}, False, None, 4),
    ("장소·날씨 조회", "경주 관광지랑 토요일 날씨", [[SP, GW], "첨성대, 맑음"], {}, False, None, 5),
    ("초안 카드 작성(동의)", "네, 작성해", [[("draft_travel_plan", {})]], {"places": PLACES, "weather": WEATHER}, "draft", None, 2),
    ("맛집 폼", "맛집 추천", [], {"places": PLACES, "weather": WEATHER, "draft_places": PLACES["places"]}, "food",
     {"start_date": START, "days": 1, "departure": "09:00", "return_time": "18:00"}, 2),
    ("계획 조건 수집(요약·동의 질문)", "경주 1박 2명 숙소 필요",
     [[("save_trip_info", {"destination": "경주", "start_date": START, "nights": 1, "adults": 2, "need_stay": True})]], {}, False, None, 2),
    ("당일치기 계획 작성", "네, 작성해 주세요", [[("confirm_trip_plan", {})], [SP, GW], [INFO], "## 여행 개요 당일"],
     {"trip": _confirmed(0)}, "plan", None, 8),
    ("1박 계획 작성", "네, 작성해 주세요", [[("confirm_trip_plan", {})], [SP, GW, _stay(1)], [INFO], "## 여행 개요 1박"],
     {"trip": _confirmed(1)}, "plan", None, 9),
    ("2박 계획 작성", "네, 작성해 주세요", [[("confirm_trip_plan", {})], [SP, SP_FOOD, GW, _stay(2)], [INFO, INFO_FOOD], "## 여행 개요 2박"],
     {"trip": _confirmed(2)}, "plan", None, 11),
    ("실패(모델 오류)", "경주 날씨", [RuntimeError("model down")], {}, False, None, 2),
]


IDS = ["chat", "places", "places_weather", "draft", "food", "intake", "compose_0n", "compose_1n", "compose_2n", "error"]


@pytest.fixture(autouse=True)
def fakes(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setattr(chatbot, "ChatOpenAI", fake_chat_openai)
    monkeypatch.setattr(tools, "_search", lambda region, category: [{"name": "첨성대", "address": "경주", "map_link": "http://place.map.kakao.com/1", "x": "129.2", "y": "35.8"}])
    monkeypatch.setattr(weather, "forecast", lambda region, date: WEATHER)
    monkeypatch.setattr(stays, "search_stays", lambda *a, **k: {"stays": [{"gid": 7, "name": "바다호텔", "booking_link": "https://accommodation.myrealtrip.com/union/products/7"}], "source": "s", "queried_at": "q", "params": {}})
    monkeypatch.setattr(place_info, "_cache_get", None)
    monkeypatch.setattr(place_info, "_web_search", lambda n, a, k: (json.dumps({"found": True, "weekly_hours": {"sat": "09:00-18:00"}}), [{"title": "t", "url": "https://example.com/x"}], 1, True))

    def fake_food(request, region, places):
        yield {"type": "status", "label": "🍽️", "line": ""}
        return {"request": request, "days": [], "total_meals": 2, "picked": [], "failed": False, "notes": []}

    monkeypatch.setattr(chatbot, "plan_food", fake_food)
    yield
    tracing.reset()


def measure(monkeypatch, scenario) -> list[dict]:
    name, question, script, facts, offer, food, _ = scenario
    c = Collector()
    enable(monkeypatch, c)
    ScriptedChat.script = list(script)
    try:
        list(chatbot.ask_events(question, [], dict(facts), offer, food, trace={"session_id": "s", "tags": ["web"]}))
    except chatbot.ChatbotError:
        pass
    assert tracing.flush(10)
    spans = c.spans()
    c.close()
    return spans


@pytest.mark.parametrize("scenario", SCENARIOS, ids=IDS)
def test_units_per_question(monkeypatch, scenario):
    spans = measure(monkeypatch, scenario)
    assert len({s["trace_id"] for s in spans}) == 1
    assert len(spans) == scenario[-1], [(s["name"], kind(s)) for s in spans]


def test_monthly_units_table(monkeypatch, capsys):
    """시나리오별 유닛과, 하루 200회를 30일·31일 계속했을 때의 월 유닛. 웹 검색 기록(장소 정보 조회마다 generation 1)은
    place_info.py 연결 뒤에 더해질 예정이라 '예정' 열에 따로 적는다."""
    rows = []
    for sc in SCENARIOS:
        spans = measure(monkeypatch, sc)
        u = units(spans)
        web = sum(1 for s in spans if s["name"] == "get_places_info")
        gens = sum(1 for s in spans if kind(s) == "generation")
        tools_ = sum(1 for s in spans if kind(s) == "tool")
        planned = u + web
        rows.append((sc[0], gens, tools_, u, planned, planned * PER_DAY * 30, planned * PER_DAY * 31))
    with capsys.disabled():
        print("\n| 시나리오 | 모델 호출 | 도구 | 유닛(현재) | 유닛(웹 검색 기록 후) | 30일 | 31일 | 월 5만 대비 |")
        print("|---|---|---|---|---|---|---|---|")
        for name, g, t, u, p, m30, m31 in rows:
            print(f"| {name} | {g} | {t} | {u} | {p} | {m30:,} | {m31:,} | {'초과' if m31 > FREE_UNITS else '이내'} |")
        print(f"경계: 질문당 {FREE_UNITS / (PER_DAY * 31):.2f}유닛(31일), {FREE_UNITS / (PER_DAY * 30):.2f}유닛(30일)")
    assert rows[0][3] == 3  # 가장 작은 질문: trace 1 + 루트 1 + 모델 호출 1
