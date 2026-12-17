"""서비스 전체 하루 상한과 요청당 웹 검색 상한. 모델과 외부 API는 모두 대역이다."""
import importlib
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessageChunk
from sqlalchemy import create_engine, select
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker

import chatbot
import config
import place_info
from api import ratelimit, settings
from api.db import RateCounter, SessionLocal
from conftest import CLIENT_A, headers, parse_sse

KST = timezone(timedelta(hours=9))


def post(client, n=0, message="안녕", **body):
    """n마다 다른 사용자·다른 IP로 보낸다."""
    h = {**headers(f"client-{n:012d}"), "X-Forwarded-For": f"10.0.{n // 250}.{n % 250}"}
    return client.post("/api/chat", json={"message": message, **body}, headers=h)


def set_time(monkeypatch, *args):
    ts = datetime(*args, tzinfo=KST).timestamp()
    monkeypatch.setattr(ratelimit, "time", SimpleNamespace(time=lambda: ts))


def service_count() -> int:
    with SessionLocal() as db:
        return db.scalar(select(RateCounter.count).where(RateCounter.key.startswith("service:"))) or 0


# ── 서비스 전체 하루 상한 ──
def test_default_cap_allows_200_and_blocks_201st_across_users_and_ips(client, fake_ask):
    assert settings.SERVICE_RATE_LIMIT_PER_DAY == 200
    assert all(post(client, n).status_code == 200 for n in range(200))
    res = post(client, 200)
    assert res.status_code == 429
    assert len(fake_ask.calls) == 200 and service_count() == 200


def test_blocked_request_calls_nothing_and_tells_when_to_retry(client, monkeypatch):
    """에이전트를 대역으로 바꾸지 않고, 그 아래의 모델·외부 API 진입점이 불리지 않는지 본다."""
    called = []
    for target, name in ((chatbot, "ChatOpenAI"), (place_info, "OpenAI")):
        monkeypatch.setattr(target, name, lambda *a, _n=name, **k: called.append(_n))
    monkeypatch.setattr("requests.sessions.Session.request", lambda *a, **k: called.append("http"))
    monkeypatch.setattr(settings, "SERVICE_RATE_LIMIT_PER_DAY", 0)
    set_time(monkeypatch, 2026, 12, 17, 21, 30)
    food = {"start_date": "2026-12-20", "days": 2, "departure": "10:00", "return_time": "19:00"}
    for body in ({}, {"food_request": food}):
        res = post(client, 1, **body)
        assert res.status_code == 429
        assert res.json()["retry_after"] == int(res.headers["retry-after"]) == 2.5 * 3600
        assert "자정" in res.json()["detail"]
    assert called == []
    assert client.get("/api/sessions", headers=headers("client-000000000001")).json() == []


def test_cap_resets_at_korean_midnight(client, fake_ask, monkeypatch):
    monkeypatch.setattr(settings, "SERVICE_RATE_LIMIT_PER_DAY", 1)
    set_time(monkeypatch, 2026, 12, 17, 23, 59, 59)
    assert post(client, 1).status_code == 200
    blocked = post(client, 2)
    assert blocked.status_code == 429 and blocked.json()["retry_after"] == 1
    set_time(monkeypatch, 2026, 12, 18, 0, 0, 0)
    assert post(client, 3).status_code == 200
    set_time(monkeypatch, 2026, 12, 18, 9, 0, 1)  # UTC 날짜가 바뀌는 시각에는 초기화되지 않는다
    assert post(client, 4).status_code == 429


def test_per_user_daily_limit_still_resets_on_utc_day(client, fake_ask, monkeypatch):
    monkeypatch.setattr(settings, "RATE_LIMIT_PER_DAY", 1)
    set_time(monkeypatch, 2026, 12, 17, 23, 59)
    assert post(client, 1).status_code == 200
    set_time(monkeypatch, 2026, 12, 18, 0, 1)
    assert post(client, 1).status_code == 429
    set_time(monkeypatch, 2026, 12, 18, 9, 1)
    assert post(client, 1).status_code == 200


def test_requests_rejected_earlier_do_not_use_the_cap(client, fake_ask, monkeypatch):
    sid = parse_sse(post(client, 1).text)[0][1]["id"]
    assert service_count() == 1
    assert post(client, 2, session_id=sid).status_code == 404
    assert post(client, 2, message=" ").status_code == 422
    fake_ask.mode = "error"
    failed = parse_sse(post(client, 3).text)[0][1]["id"]
    assert service_count() == 2  # 처리하다 실패한 요청은 센다
    assert post(client, 3, session_id=failed, regenerate=True).status_code == 409
    monkeypatch.setattr(settings, "RATE_LIMIT_PER_MINUTE", 1)
    assert post(client, 1).status_code == 429
    monkeypatch.setattr(settings, "IP_RATE_LIMIT_PER_MINUTE", 1)
    assert post(client, 1).status_code == 429
    assert service_count() == 2


def test_retry_regenerate_and_food_form_count_once_each(client, fake_ask):
    sid = parse_sse(post(client, 1).text)[0][1]["id"]
    food = {"start_date": "2026-12-20", "days": 2, "departure": "10:00", "return_time": "19:00"}
    for body in ({"regenerate": True}, {"retry": True}, {"food_request": food}):
        assert post(client, 1, session_id=sid, **body).status_code == 200
    assert service_count() == 4


def test_blocked_regenerate_keeps_saved_answer(client, fake_ask, monkeypatch):
    sid = parse_sse(post(client, 1).text)[0][1]["id"]
    monkeypatch.setattr(settings, "SERVICE_RATE_LIMIT_PER_DAY", 1)
    assert post(client, 1, session_id=sid, regenerate=True).status_code == 429
    saved = client.get(f"/api/sessions/{sid}", headers=headers("client-000000000001")).json()["messages"]
    assert [m["role"] for m in saved] == ["user", "assistant"]


def test_other_endpoints_work_and_do_not_count_when_cap_is_reached(client, fake_ask, monkeypatch):
    sid = parse_sse(post(client, 1).text)[0][1]["id"]
    monkeypatch.setattr(settings, "SERVICE_RATE_LIMIT_PER_DAY", 1)
    h = headers("client-000000000001")
    assert client.get("/healthz").status_code == client.get("/readyz").status_code == 200
    assert client.get("/api/sessions", headers=h).status_code == 200
    assert client.get(f"/api/sessions/{sid}", headers=h).status_code == 200
    assert client.post(f"/api/sessions/{sid}/offer/dismiss", headers=h).status_code == 204
    assert client.delete(f"/api/sessions/{sid}", headers=h).status_code == 204
    assert service_count() == 1


def test_route_list_is_reviewed_for_the_cap(client):
    """경로를 추가하면 여기서 실패한다. 모델이나 외부 API를 부르는 경로라면 전체 상한에 넣고 목록을 고친다."""
    paths = {(m.upper(), path) for path, ops in client.get("/openapi.json").json()["paths"].items() for m in ops}
    assert paths == {
        ("POST", "/api/chat"),  # 집계 대상
        ("GET", "/healthz"), ("GET", "/readyz"), ("GET", "/api/sessions"), ("GET", "/api/sessions/{session_id}"),
        ("DELETE", "/api/sessions/{session_id}"), ("POST", "/api/sessions/{session_id}/offer/dismiss"),
    }


def test_two_servers_sharing_db_never_exceed_cap_under_concurrency(monkeypatch):
    """연결 풀이 다른 엔진 두 개(서버 두 대)가 같은 DB에 동시에 요청한다."""
    monkeypatch.setattr(settings, "SERVICE_RATE_LIMIT_PER_DAY", 20)
    engines = [create_engine(settings.DATABASE_URL, connect_args={"check_same_thread": False, "timeout": 30}) for _ in range(2)]
    servers = [sessionmaker(e) for e in engines]
    start = threading.Barrier(16)

    def hit(i):
        if i < 16:
            start.wait()
        with servers[i % 2]() as db:
            try:
                ratelimit.check_service(db)
                return True
            except ratelimit.RateLimited:
                return False

    with ThreadPoolExecutor(16) as pool:
        passed = sum(pool.map(hit, range(60)))
    for e in engines:
        e.dispose()
    assert passed == 20 == service_count()


def test_concurrent_http_requests_stop_at_cap(client, fake_ask, monkeypatch):
    monkeypatch.setattr(settings, "SERVICE_RATE_LIMIT_PER_DAY", 5)
    with ThreadPoolExecutor(8) as pool:
        codes = list(pool.map(lambda n: post(client, n).status_code, range(16)))
    assert codes.count(200) == 5 == len(fake_ask.calls) and codes.count(429) == 11


def test_raising_cap_mid_day_reopens_immediately(client, fake_ask, monkeypatch):
    """막힌 요청이 횟수에 쌓이지 않으므로, 상한을 올리면 올린 만큼 바로 쓸 수 있다."""
    monkeypatch.setattr(settings, "SERVICE_RATE_LIMIT_PER_DAY", 1)
    assert [post(client, n).status_code for n in range(4)] == [200, 429, 429, 429]
    monkeypatch.setattr(settings, "SERVICE_RATE_LIMIT_PER_DAY", 2)
    assert [post(client, n).status_code for n in range(4, 6)] == [200, 429]


def test_postgresql_statement_checks_and_counts_in_one_step(monkeypatch):
    """실제 PostgreSQL 없이 운영 DB용 문장의 모양만 확인한다."""
    seen = []

    class Db:
        def get_bind(self):
            return SimpleNamespace(dialect=postgresql.dialect())

        def execute(self, stmt):
            seen.append(str(stmt.compile(dialect=postgresql.dialect())))
            return SimpleNamespace(scalar_one_or_none=lambda: 1)

        def commit(self):
            pass

    ratelimit.check_service(Db())
    sql = " ".join(seen[0].split())
    assert len(seen) == 1 and "ON CONFLICT (key) DO UPDATE SET count = (rate_counters.count +" in sql
    assert "WHERE rate_counters.count <" in sql and sql.endswith("RETURNING rate_counters.count")


# ── DB 오류·설정 ──
@pytest.mark.parametrize("step", ["check", "check_service"])
def test_db_error_blocks_instead_of_passing(client, fake_ask, monkeypatch, caplog, step):
    def broken(*a):
        raise OperationalError("SELECT secret-sql", {"key": CLIENT_A}, Exception("db down"))

    monkeypatch.setattr(ratelimit, step, broken)
    res = post(client, 1)
    assert res.status_code == 503 and "detail" in res.json()
    assert fake_ask.calls == []
    assert "secret-sql" not in res.text + caplog.text and CLIENT_A not in caplog.text


def test_missing_counter_table_blocks(client, fake_ask):
    with SessionLocal() as db:
        RateCounter.__table__.drop(db.get_bind())
    assert post(client, 1).status_code == 503 and fake_ask.calls == []


@pytest.mark.parametrize("raw,expected", [
    ("", 200), ("  ", 200), ("-1", 200), ("abc", 200), ("1.5", 200), ("inf", 200), ("0", 0), ("50", 50), (" 300 ", 300),
])
def test_limit_setting_values(monkeypatch, raw, expected):
    monkeypatch.setenv("SOME_LIMIT", raw)
    assert config.get_limit("SOME_LIMIT", 200) == expected


def test_caps_are_changed_by_environment(monkeypatch):
    try:
        monkeypatch.setenv("SERVICE_RATE_LIMIT_PER_DAY", "7")
        assert importlib.reload(settings).SERVICE_RATE_LIMIT_PER_DAY == 7
        monkeypatch.setenv("SERVICE_RATE_LIMIT_PER_DAY", "-7")
        assert importlib.reload(settings).SERVICE_RATE_LIMIT_PER_DAY == 200
    finally:
        monkeypatch.delenv("SERVICE_RATE_LIMIT_PER_DAY")
        importlib.reload(settings)


def test_existing_limit_defaults_are_unchanged():
    assert (settings.RATE_LIMIT_PER_MINUTE, settings.RATE_LIMIT_PER_DAY, settings.IP_RATE_LIMIT_PER_MINUTE) == (8, 150, 30)


# ── 요청당 웹 검색 상한 ──
@pytest.fixture
def searches(monkeypatch):
    """웹 검색 대역. 검색한 장소 이름을 모으고, 캐시는 메모리에 둔다."""
    out = SimpleNamespace(names=[], cache={})

    def fake(name, address, kind):
        out.names.append(name)
        return '{"found": true, "closed_note": "월요일 휴무"}', [{"title": "t", "url": "https://example.com/a"}]

    monkeypatch.setattr(place_info, "_web_search", fake)
    monkeypatch.setattr(place_info, "_cache_get", out.cache.get)
    monkeypatch.setattr(place_info, "_cache_put", lambda k, v, days: out.cache.__setitem__(k, v))
    return out


def call(start, n, kind="attraction"):
    places = [{"name": f"장소{i}", "address": "서울"} for i in range(start, start + n)]
    return {"name": "get_places_info", "args": {"places": places, "kind": kind}, "id": f"t{start}-{kind}"}


def run_turn(monkeypatch, calls):
    """모델 대역이 한 번에 calls를 요청한 뒤 답하는 질문 한 개를 처리하고 final 이벤트를 돌려준다."""
    class FakeModel:
        def __init__(self, **kwargs):
            self.turn = 0

        def bind_tools(self, tools):
            return self

        def stream(self, messages):
            self.turn += 1
            if self.turn == 1:
                yield AIMessageChunk(content="", tool_calls=calls)
            else:
                yield AIMessageChunk(content="정리했어요")

    monkeypatch.setenv("OPENAI_API_KEY", "test-only")
    monkeypatch.setattr(chatbot, "ChatOpenAI", FakeModel)
    final = list(chatbot.ask_events("질문", [], {}))[-1]
    assert final["type"] == "final" and final["answer"] == "정리했어요"  # 상한에 닿아도 요청은 끝까지 처리된다
    return [info for step in final["trace"]["steps"] for info in step["infos"]]


def test_search_cap_is_shared_by_parallel_searches_and_tool_calls(monkeypatch, searches):
    infos = run_turn(monkeypatch, [call(0, 6), call(6, 6), call(12, 6)])
    assert len(searches.names) == 12 and len(infos) == 18
    limited = infos[12:]
    assert all(i["status"] == "not_found" and i["search_limited"] and i["sources"] == [] for i in limited)
    assert place_info.compact_for_model(limited[0])["상태"] == "확인 못 함"
    assert len(searches.cache) == 12  # 검색하지 않은 결과를 '못 찾음'으로 캐시하지 않는다


def test_cached_answers_do_not_use_the_search_cap(monkeypatch, searches):
    place_info.lookup_places_info([{"name": f"장소{i}", "address": "서울"} for i in range(6)])
    searches.names.clear()
    infos = run_turn(monkeypatch, [call(0, 6), call(6, 6), call(12, 6), call(0, 6, "restaurant")])
    assert len(searches.names) == 12
    assert [i["status"] for i in infos] == ["found"] * 18 + ["not_found"] * 6


def test_cached_places_are_answered_after_cap_is_reached(monkeypatch, searches):
    monkeypatch.setenv("WEB_SEARCH_LIMIT_PER_REQUEST", "3")
    infos = run_turn(monkeypatch, [call(0, 3), call(0, 4)])
    assert len(searches.names) == 3
    assert [i["status"] for i in infos] == ["found"] * 6 + ["not_found"]


def test_search_cap_resets_for_each_request(monkeypatch, searches):
    for start in (0, 100):
        searches.names.clear()
        run_turn(monkeypatch, [call(start, 6), call(start + 6, 6), call(start + 12, 6)])
        assert len(searches.names) == 12


def test_failed_searches_also_use_the_cap(monkeypatch, searches):
    def failing(name, address, kind):
        searches.names.append(name)
        raise RuntimeError("timeout")

    monkeypatch.setattr(place_info, "_web_search", failing)
    infos = run_turn(monkeypatch, [call(0, 6), call(6, 6), call(12, 6)])
    assert len(searches.names) == 12
    assert [i["status"] for i in infos] == ["error"] * 12 + ["not_found"] * 6


@pytest.mark.parametrize("raw,expected", [("2", 2), ("0", 0), ("-1", 12), ("많이", 12), ("", 12)])
def test_search_cap_is_changed_by_environment(monkeypatch, searches, raw, expected):
    monkeypatch.setenv("WEB_SEARCH_LIMIT_PER_REQUEST", raw)
    run_turn(monkeypatch, [call(0, 6), call(6, 6), call(12, 6)])
    assert len(searches.names) == expected


def test_search_budget_counts_exactly_under_contention(monkeypatch):
    monkeypatch.setenv("WEB_SEARCH_LIMIT_PER_REQUEST", "50")
    budget = place_info.SearchBudget()
    with ThreadPoolExecutor(16) as pool:
        assert sum(pool.map(lambda _: budget.take(), range(500))) == 50
