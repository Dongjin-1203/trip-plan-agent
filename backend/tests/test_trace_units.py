"""질문 하나가 쓰는 Langfuse 유닛 수(trace 1 + observation 수)를 시나리오별로 잰다.

모델(ScriptedChat)과 외부 API(카카오, Open-Meteo, 마이리얼트립, 웹 검색)는 대역이고, trace는 로컬 수집기로만 보낸다.
모델 응답의 순서(어떤 도구를 한 번에 부르는지)는 실제 모델에 따라 달라진다. 아래 스크립트가 측정 조건이다.
웹 검색은 실제 OpenAI SDK에 HTTP 대역(tracekit.fake_web_search)을 붙여 돌린다. 장소 수는 당일치기 4곳, 1박 6곳,
2박 관광지 6곳 + 식당 6곳(MAX_PLACES=6)이다. 원문은 크기 측정용 대역으로, 같은 글자 3,600자를 반복한 문자열이다
(max_output_tokens=900을 다 쓴다고 본 상한. 실제 원문 내용이 아니다).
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
from tracekit import Collector, ScriptedChat, enable, fake_chat_openai, fake_web_search, kind, units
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
MAX_RAW = "가" * 3_600  # 크기 측정용 대역: 장소 하나의 웹 검색 원문 상한 크기(내용은 의미 없음)


def _info(n: int, kind_: str = "attraction"):
    return ("get_places_info", {"places": [{"name": f"{kind_}{i}", "address": "경주"} for i in range(n)], "kind": kind_, "dates": [START]})


INFO, INFO4, INFO6, INFO_FOOD6 = _info(1), _info(4), _info(6), _info(6, "restaurant")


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
    ("당일치기 계획 작성", "네, 작성해 주세요", [[("confirm_trip_plan", {})], [SP, GW], [INFO4], "## 여행 개요 당일"],
     {"trip": _confirmed(0)}, "plan", None, 8),
    ("1박 계획 작성", "네, 작성해 주세요", [[("confirm_trip_plan", {})], [SP, GW, _stay(1)], [INFO6], "## 여행 개요 1박"],
     {"trip": _confirmed(1)}, "plan", None, 9),
    ("2박 계획 작성", "네, 작성해 주세요", [[("confirm_trip_plan", {})], [SP, SP_FOOD, GW, _stay(2)], [INFO6, INFO_FOOD6], "## 여행 개요 2박"],
     {"trip": _confirmed(2)}, "plan", None, 11),
    ("2박 계획 다시 생성(같은 질문 한 번 더)", "네, 작성해 주세요",
     [[("confirm_trip_plan", {})], [SP, SP_FOOD, GW, _stay(2)], [INFO6, INFO_FOOD6], "## 여행 개요 2박 다시"],
     {"trip": _confirmed(2)}, "plan", None, 11),
    # 최악: 계획 작성 중 도구 한도(9, 동의 확인 포함)와 모델 호출 한도(11)까지 간다. 모델이 한 번에 도구 하나씩 부르면
    # 모델 호출 10번(마지막은 한도 때문에 도구 없이 마무리) + 기록되는 도구 8개가 최대다.
    ("계획 작성 최악(도구·모델 호출 한도까지)", "네, 작성해 주세요",
     [[("confirm_trip_plan", {})], [SP], [SP_FOOD], [("search_places", {"region": "경주", "category": "카페"})], [GW],
      [("get_weather", {"region": "경주", "date": (DAY + timedelta(days=1)).isoformat()})], [_stay(2)], [INFO6], [INFO_FOOD6],
      "## 여행 개요 최악"],
     {"trip": _confirmed(2)}, "plan", None, 19),
    ("실패(모델 오류)", "경주 날씨", [RuntimeError("model down")], {}, False, None, 2),
]


IDS = ["chat", "places", "places_weather", "draft", "food", "intake", "compose_0n", "compose_1n", "compose_2n", "regenerate_2n", "compose_worst", "error"]


@pytest.fixture(autouse=True)
def fakes(monkeypatch):
    _fakes(monkeypatch)
    yield
    tracing.reset()


def _fakes(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setattr(chatbot, "ChatOpenAI", fake_chat_openai)
    monkeypatch.setattr(tools, "_search", lambda region, category: [{"name": "첨성대", "address": "경주", "map_link": "http://place.map.kakao.com/1", "x": "129.2", "y": "35.8"}])
    monkeypatch.setattr(weather, "forecast", lambda region, date: WEATHER)
    monkeypatch.setattr(stays, "search_stays", lambda *a, **k: {"stays": [{"gid": 7, "name": "바다호텔", "booking_link": "https://accommodation.myrealtrip.com/union/products/7"}], "source": "s", "queried_at": "q", "params": {}})
    fake_web_search(monkeypatch, text=MAX_RAW)

    def fake_food(request, region, places):
        yield {"type": "status", "label": "🍽️", "line": ""}
        return {"request": request, "days": [], "total_meals": 2, "picked": [], "failed": False, "notes": []}

    monkeypatch.setattr(chatbot, "plan_food", fake_food)


def _without_tool_spans(monkeypatch):
    """비교용(브랜치에는 적용하지 않음): 도구 observation을 만들지 않는다. 도구별 결과는 루트 출력의 steps에만 남는다."""
    real_span, real_start = tracing.span, tracing.start

    def span(name, *, as_type="span", **kw):
        return real_span(name, as_type=as_type, **kw) if as_type != "tool" else _null()

    def start(name, *, as_type="span", **kw):
        return real_start(name, as_type=as_type, **kw) if as_type != "tool" else tracing.Observation()

    monkeypatch.setattr(tracing, "span", span)
    monkeypatch.setattr(tracing, "start", start)


@__import__("contextlib").contextmanager
def _null():
    yield tracing.Observation()


def measure(monkeypatch, scenario, raw: bool = True, out: dict | None = None, tool_spans: bool = True) -> list[dict]:
    """raw=False면 웹 검색 원문을 빼고 보낸다(원문 포함 전후 비교용). out에는 보낸 본문 바이트를 담는다.
    tool_spans=False면 도구 observation 없이 잰다(루트 단계 요약으로 옮기는 안의 절감량)."""
    name, question, script, facts, offer, food, _ = scenario
    if not tool_spans:
        _without_tool_spans(monkeypatch)
    if not raw:
        orig = tracing.record_web_search
        monkeypatch.setattr(tracing, "record_web_search", lambda m, places: orig(m, [{**p, "text": None} for p in places]))
    c = Collector()
    enable(monkeypatch, c)
    ScriptedChat.script = list(script)
    try:
        list(chatbot.ask_events(question, [], dict(facts), offer, food, trace={"session_id": "s", "tags": ["web"]}))
    except chatbot.ChatbotError:
        pass
    assert tracing.flush(10)
    spans = c.spans()
    if out is not None:
        out["bytes"] = sum(len(b) for b in c.bodies)
        out["max_request"] = max((len(b) for b in c.bodies), default=0)
    tracing.reset()  # 수집기를 닫기 전에 클라이언트를 닫는다(닫힌 수집기로 보내려다 기다리지 않게)
    c.close()
    if not raw:
        monkeypatch.setattr(tracing, "record_web_search", orig)
    if not tool_spans:
        monkeypatch.undo()  # fakes는 아래에서 다시 건다
        _fakes(monkeypatch)
    return spans


@pytest.mark.parametrize("scenario", SCENARIOS, ids=IDS)
def test_units_per_question(monkeypatch, scenario):
    spans = measure(monkeypatch, scenario)
    assert len({s["trace_id"] for s in spans}) == 1
    assert len(spans) == scenario[-1], [(s["name"], kind(s)) for s in spans]


def test_monthly_units_table(monkeypatch, capsys):
    """시나리오별 유닛, 웹 검색 원문 포함 전후, 도구 observation을 뺄 때의 절감량, 하루 200회 기준 월 유닛, 보내는 본문 크기,
    그리고 샘플링 없이 월 5만 유닛 안에 드는 섞임 조건."""
    rows = []
    for sc in SCENARIOS:
        before, after = {}, {}
        u0 = units(measure(monkeypatch, sc, raw=False, out=before))
        spans = measure(monkeypatch, sc, raw=True, out=after)
        u = units(spans)
        assert u == u0  # 원문은 기존 get_places_info observation의 출력에 들어가므로 유닛이 늘지 않는다
        lean = units(measure(monkeypatch, sc, tool_spans=False))
        web = [s for s in spans if s["name"] == "get_places_info"]
        searched = sum(len(json.loads(s["attrs"]["langfuse.observation.output"])) for s in web)
        rows.append((sc[0], u, lean, u + len(web), u + searched, before["bytes"], after["bytes"], after["max_request"]))
    month = PER_DAY * 31
    bound = FREE_UNITS / month
    with capsys.disabled():
        print("\n표 1. 질문 하나의 유닛(대역 측정)과, 하루 200회가 모두 그 질문일 때의 월 유닛(31일)")
        print("| 시나리오 | 유닛 | 31일 | 5만 대비 | 도구 observation 빼면 | 31일 | 원문을 호출마다 새 항목 | 장소마다 새 항목 | 본문(원문 전→후) | 가장 큰 요청 |")
        print("|---|---|---|---|---|---|---|---|---|---|")
        for name, u, lean, per_call, per_place, b0, b1, mx in rows:
            print(f"| {name} | {u} | {u * month:,} | {'이내' if u * month <= FREE_UNITS else '초과'} | {lean} | {lean * month:,} | "
                  f"{per_call} | {per_place} | {b0:,}→{b1:,} B | {mx:,} B |")
        print(f"경계: 질문당 평균 {bound:.2f}유닛(31일), {FREE_UNITS / (PER_DAY * 30):.2f}유닛(30일)")
        light = 3  # 일반 대화·조건 수집·맛집·초안·실패
        print("\n표 2. 가벼운 질문(3유닛)과 무거운 질문을 섞을 때, 월 5만 안에 드는 무거운 질문의 최대 비율(하루 200회, 31일)")
        print("| 무거운 질문 | 유닛 | 최대 비율(지금) | 도구 observation 빼면 유닛 | 최대 비율 |")
        print("|---|---|---|---|---|")
        for name, u, lean, *_ in rows:
            if u <= light:
                continue
            share = min(1.0, (bound - light) / (u - light))
            share_lean = min(1.0, (bound - light) / (lean - light)) if lean > light else 1.0
            print(f"| {name} | {u} | {share:.0%} | {lean} | {share_lean:.0%} |")
    assert rows[0][1] == 3  # 가장 작은 질문: trace 1 + 루트 1 + 모델 호출 1
    assert max(r[7] for r in rows) < 5 * 1024 * 1024  # Langfuse 요청 한도 5MB
