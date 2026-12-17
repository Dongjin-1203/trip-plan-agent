"""IP별·서비스 전체 하루 상한과 요청당 웹 검색 상한. 모델과 외부 API는 모두 대역이다."""
import importlib
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import openai
import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessageChunk
from sqlalchemy import create_engine, select
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker

import api.main as main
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
        assert "자정" in res.json()["detail"] and res.json()["scope"] == "service"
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
    options = {"check_same_thread": False, "timeout": 30} if settings.DATABASE_URL.startswith("sqlite") else {}
    engines = [create_engine(settings.DATABASE_URL, connect_args=options) for _ in range(2)]
    servers = [sessionmaker(e) for e in engines]
    start = threading.Barrier(16)

    def hit(i):
        if i < 16:
            start.wait()
        with servers[i % 2]() as db:
            try:
                ratelimit.check_daily(db, f"10.1.0.{i}")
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
            seen.append(" ".join(str(stmt.compile(dialect=postgresql.dialect())).split()))
            return SimpleNamespace(scalar_one_or_none=lambda: 1)

        def commit(self):
            pass

    ratelimit.check_daily(Db(), "10.0.0.1")
    assert len(seen) == 2  # IP별, 서비스 전체
    for sql in seen:
        assert "ON CONFLICT (key) DO UPDATE SET count = (rate_counters.count +" in sql
        assert "WHERE rate_counters.count <" in sql and sql.endswith("RETURNING rate_counters.count")


# ── IP별 하루 상한 ──
def from_ip(client, n, ip, message="안녕", **body):
    """사용자 n이 ip에서 보낸다."""
    return client.post("/api/chat", json={"message": message, **body}, headers={**headers(f"client-{n:012d}"), "X-Forwarded-For": ip})


@pytest.fixture
def no_minute_limit(monkeypatch):
    """하루 상한만 보려고 IP별 분당 제한을 넉넉히 둔다."""
    monkeypatch.setattr(settings, "IP_RATE_LIMIT_PER_MINUTE", 10_000)


def test_ip_cap_allows_40_across_users_and_blocks_next(client, fake_ask, no_minute_limit, monkeypatch):
    assert settings.IP_RATE_LIMIT_PER_DAY == 40
    set_time(monkeypatch, 2026, 12, 17, 21, 30)
    assert all(from_ip(client, n, "203.0.113.5").status_code == 200 for n in range(40))
    res = from_ip(client, 40, "203.0.113.5")
    assert res.status_code == 429 and res.json()["scope"] == "ip"
    assert res.json()["retry_after"] == int(res.headers["retry-after"]) == 2.5 * 3600
    assert "네트워크" in res.json()["detail"] and "자정" in res.json()["detail"]
    assert len(fake_ask.calls) == 40 == service_count()  # 막힌 요청은 에이전트를 부르지 않고 전체 상한도 쓰지 않는다
    assert client.get("/api/sessions", headers=headers("client-000000000040")).json() == []
    assert from_ip(client, 41, "203.0.113.6").status_code == 200  # 다른 IP는 영향이 없다


def test_ip_cap_resets_at_korean_midnight(client, fake_ask, monkeypatch):
    monkeypatch.setattr(settings, "IP_RATE_LIMIT_PER_DAY", 1)
    set_time(monkeypatch, 2026, 12, 17, 23, 59, 59)
    assert [from_ip(client, n, "203.0.113.5").status_code for n in (1, 2)] == [200, 429]
    set_time(monkeypatch, 2026, 12, 18, 0, 0, 0)
    assert from_ip(client, 3, "203.0.113.5").status_code == 200
    set_time(monkeypatch, 2026, 12, 18, 9, 0, 1)
    assert from_ip(client, 4, "203.0.113.5").status_code == 429


def test_service_cap_block_does_not_use_ip_cap(client, fake_ask, monkeypatch):
    monkeypatch.setattr(settings, "IP_RATE_LIMIT_PER_DAY", 2)
    monkeypatch.setattr(settings, "SERVICE_RATE_LIMIT_PER_DAY", 1)
    codes = [from_ip(client, n, "203.0.113.5") for n in range(4)]
    assert [r.status_code for r in codes] == [200, 429, 429, 429] and codes[-1].json()["scope"] == "service"
    monkeypatch.setattr(settings, "SERVICE_RATE_LIMIT_PER_DAY", 10)
    assert [from_ip(client, n, "203.0.113.5").status_code for n in range(4, 6)] == [200, 429]


def test_existing_limits_answer_without_scope_and_do_not_use_ip_cap(client, fake_ask, monkeypatch):
    monkeypatch.setattr(settings, "RATE_LIMIT_PER_MINUTE", 1)
    monkeypatch.setattr(settings, "IP_RATE_LIMIT_PER_DAY", 2)
    assert from_ip(client, 1, "203.0.113.5").status_code == 200
    blocked = from_ip(client, 1, "203.0.113.5")
    assert blocked.status_code == 429 and "scope" not in blocked.json()
    assert from_ip(client, 2, "203.0.113.5", session_id="0" * 32).status_code == 404
    assert from_ip(client, 3, "203.0.113.5").status_code == 200


def test_concurrent_requests_from_one_ip_stop_at_ip_cap(client, fake_ask, no_minute_limit, monkeypatch):
    monkeypatch.setattr(settings, "IP_RATE_LIMIT_PER_DAY", 5)
    with ThreadPoolExecutor(8) as pool:
        codes = list(pool.map(lambda n: from_ip(client, n, "203.0.113.5").status_code, range(16)))
    assert codes.count(200) == 5 == len(fake_ask.calls) == service_count() and codes.count(429) == 11


@pytest.mark.parametrize("ip,unit", [
    ("203.0.113.5", "203.0.113.5"), (" 203.0.113.5 ", "203.0.113.5"), ("::ffff:203.0.113.5", "203.0.113.5"),
    ("2001:db8:1:2:aaaa::1", "2001:db8:1:2::/64"), ("2001:0DB8:0001:0002:bbbb::2", "2001:db8:1:2::/64"),
    ("2001:db8:1:3::1", "2001:db8:1:3::/64"),
    ("", "unknown"), ("unknown", "unknown"), ("testclient", "unknown"), ("999.1.1.1", "unknown"),
])
def test_daily_ip_unit(ip, unit):
    assert ratelimit.daily_ip_unit(ip) == unit


def test_requests_without_ip_share_one_cap(client, fake_ask, monkeypatch):
    monkeypatch.setattr(settings, "IP_RATE_LIMIT_PER_DAY", 2)
    assert [from_ip(client, n, ip).status_code for n, ip in enumerate(["", "not-an-ip", "unknown"])] == [200, 200, 429]


def test_ip_cap_uses_only_the_trusted_address(client, fake_ask, monkeypatch):
    """웹 서버가 넘긴 값(신뢰 설정이 켜졌을 때) 또는 인프라가 붙인 X-Forwarded-For 마지막 값만 쓴다."""
    monkeypatch.setattr(settings, "IP_RATE_LIMIT_PER_DAY", 1)

    def send(n, **extra):
        return client.post("/api/chat", json={"message": "m"}, headers={**headers(f"client-{n:012d}"), **extra}).status_code

    real = "203.0.113.5"
    assert send(1, **{"X-Forwarded-For": f"198.51.100.1, {real}", "X-Client-Ip": "198.51.100.1", "X-Real-Ip": "198.51.100.1"}) == 200
    assert send(2, **{"X-Forwarded-For": f"198.51.100.2, {real}", "X-Client-Ip": "198.51.100.2", "X-Real-Ip": "198.51.100.2"}) == 429
    monkeypatch.setattr(settings, "TRUST_CLIENT_IP_HEADER", True)
    assert send(3, **{"X-Client-Ip": "8.8.8.8", "X-Forwarded-For": real}) == 200
    assert send(4, **{"X-Client-Ip": "8.8.8.8", "X-Forwarded-For": "1.1.1.1"}) == 429
    assert send(5, **{"X-Client-Ip": "8.8.4.4", "X-Forwarded-For": "1.1.1.1"}) == 200


def daily_ip_keys() -> dict:
    with SessionLocal() as db:
        rows = db.execute(select(RateCounter.key, RateCounter.count).where(RateCounter.key.startswith("ip-kst-day:")))
        return {key.removeprefix("ip-kst-day:").rsplit(":", 1)[0]: count for key, count in rows}


UNVERIFIED = [None, "", "  ", "unknown", "999.1.1.1", "8.8.8.8, 1.1.1.1", "8.8.8.8:443", "127.0.0.1", "169.254.1.1", "10.0.0.7", "::1", "::ffff:10.0.0.7", "fe80::1"]


def test_unverified_origin_ips_share_one_bucket_in_trusted_mode(client, fake_ask, monkeypatch):
    """운영 모드에서 원본 IP를 확인할 수 없으면 연결 상대나 X-Forwarded-For가 아니라 미확인 묶음 하나로 센다."""
    monkeypatch.setattr(settings, "TRUST_CLIENT_IP_HEADER", True)
    monkeypatch.setattr(settings, "IP_RATE_LIMIT_PER_DAY", len(UNVERIFIED))

    def send(n, value):
        h = {**headers(f"client-{n:012d}"), "X-Forwarded-For": f"9.9.9.{n}"}
        return client.post("/api/chat", json={"message": "m"}, headers=h if value is None else {**h, "X-Client-Ip": value})

    assert all(send(n, value).status_code == 200 for n, value in enumerate(UNVERIFIED))
    assert daily_ip_keys() == {"unknown": len(UNVERIFIED)}
    blocked = send(50, None)
    assert blocked.status_code == 429 and blocked.json()["scope"] == "ip"
    for n, value in enumerate(["8.8.8.8", "2001:4860:4860::8888", "2001:4860:4860::8844"], 60):
        assert send(n, value).status_code == 200  # 확인된 주소는 영향을 받지 않는다
    assert daily_ip_keys() == {"unknown": len(UNVERIFIED), "8.8.8.8": 1, "2001:4860:4860::/64": 2}


def test_local_mode_counts_by_connection_address(fake_ask, monkeypatch):
    """로컬 개발(신뢰 모드 꺼짐)에서는 분당 제한과 같은 주소로 센다. X-Client-Ip는 쓰지 않는다."""
    with TestClient(main.app, client=("127.0.0.1", 5000)) as local:
        for n in range(2):
            assert local.post("/api/chat", json={"message": "m"}, headers={**headers(f"client-{n:012d}"), "X-Client-Ip": "8.8.8.8"}).status_code == 200
    assert daily_ip_keys() == {"127.0.0.1": 2}


def test_minute_limit_address_is_unchanged_without_origin_ip(client, fake_ask, monkeypatch):
    monkeypatch.setattr(settings, "TRUST_CLIENT_IP_HEADER", True)
    monkeypatch.setattr(settings, "IP_RATE_LIMIT_PER_MINUTE", 1)
    assert [from_ip(client, n, ip).status_code for n, ip in enumerate(["1.1.1.1", "1.1.1.1", "9.9.9.9"])] == [200, 429, 200]


def test_ip_is_kept_only_in_expiring_counters(client, fake_ask, caplog):
    from api.db import utcnow

    from_ip(client, 1, "2001:db8:1:2:aaaa::1")
    with SessionLocal() as db:
        rows = db.execute(select(RateCounter.key, RateCounter.expires_at).where(RateCounter.key.startswith("ip-kst-day:"))).all()
    assert len(rows) == 1 and "aaaa" not in rows[0].key  # IPv6는 앞부분만 남긴다
    assert rows[0].expires_at <= utcnow() + timedelta(days=1, minutes=2)
    assert "2001:db8" not in caplog.text


# ── DB 오류·설정 ──
@pytest.mark.parametrize("step", ["check", "check_daily"])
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


@pytest.mark.parametrize("name,default", [("SERVICE_RATE_LIMIT_PER_DAY", 200), ("IP_RATE_LIMIT_PER_DAY", 40)])
def test_daily_caps_are_changed_by_environment(monkeypatch, name, default):
    try:
        for raw, expected in (("7", 7), ("-7", default), ("많이", default), ("", default)):
            monkeypatch.setenv(name, raw)
            assert getattr(importlib.reload(settings), name) == expected
    finally:
        monkeypatch.delenv(name)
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
        return '{"found": true, "closed_note": "월요일 휴무"}', [{"title": "t", "url": "https://example.com/a"}], 1, True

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
        assert sum(pool.map(lambda _: budget.reserve(1), range(500))) == 50


# ── 검색 도구 호출 단위 집계(실제 OpenAI SDK + HTTP 대역) ──
@pytest.fixture
def provider(monkeypatch):
    """SDK가 보낸 요청 본문을 모으고, 모델이 장소마다 wants번 검색하려 할 때의 응답을 만든다.
    obeys=True면 공식 문서대로 max_tool_calls를 넘는 호출은 실행하지 않는다."""
    state = SimpleNamespace(
        bodies=[], wants=1, obeys=True, executed=0, lock=threading.Lock(),
        status="completed", cite=True, first_action="search",
    )

    def handler(request):
        body = json.loads(request.content)
        n = min(state.wants, body["max_tool_calls"]) if state.obeys else state.wants
        with state.lock:
            state.bodies.append(body)
            state.executed += n
        search, page = {"type": "search", "query": "q"}, {"type": "open_page", "url": "https://example.com/a"}
        actions = {"search": [search, page], "open_page": [page], "no-type": [{"query": "q"}], "unknown": [{"type": "other"}], "missing": [None]}[state.first_action]
        output = [{"type": "web_search_call", "id": f"ws{i}", "status": state.status, "action": actions[i % len(actions)]} for i in range(n)]
        if state.first_action == "missing":
            for item in output:
                del item["action"]
        output.append({"type": "message", "id": "m", "role": "assistant", "status": "completed", "content": [{
            "type": "output_text", "text": '{"found": true, "closed_note": "월요일 휴무"}',
            "annotations": [{"type": "url_citation", "start_index": 0, "end_index": 1, "title": "t", "url": "https://example.com/a"}] if state.cite else [],
        }]})
        return httpx.Response(200, json={
            "id": "r", "object": "response", "created_at": 0, "status": "completed", "model": "test", "output": output,
            "parallel_tool_calls": True, "tool_choice": "auto", "tools": [],
        })

    http = httpx.Client(transport=httpx.MockTransport(handler))

    def client(**kwargs):
        return openai.OpenAI(**kwargs, http_client=http)

    monkeypatch.setattr(place_info, "OpenAI", client)
    monkeypatch.setattr(place_info, "_cache_get", None)
    monkeypatch.setattr(place_info, "_cache_put", None)
    return state


def test_tool_call_limit_is_sent_to_the_api(monkeypatch, provider):
    infos = run_turn(monkeypatch, [call(0, 1)])
    assert infos[0]["status"] == "found"
    assert provider.bodies[0]["max_tool_calls"] == place_info.CALLS_PER_PLACE == 1
    assert [t["type"] for t in provider.bodies[0]["tools"]] == ["web_search"]


def test_executed_tool_calls_stay_within_cap_when_model_wants_more(monkeypatch, provider):
    provider.wants = 5
    infos = run_turn(monkeypatch, [call(0, 6), call(6, 6), call(12, 6)])
    assert provider.executed == 12
    assert [i["status"] for i in infos] == ["found"] * 12 + ["not_found"] * 6


def test_response_with_several_tool_calls_is_counted_by_calls(monkeypatch, provider):
    """공급자가 허용 수를 넘겨 실행했더라도 응답에 든 호출 수만큼 예산을 줄여 다음 검색을 막는다."""
    provider.wants, provider.obeys = 4, False
    infos = run_turn(monkeypatch, [call(i, 1) for i in range(4)])
    assert provider.executed == 12 and len(provider.bodies) == 3
    assert [i["status"] for i in infos] == ["found"] * 3 + ["not_found"]


def test_response_without_tool_calls_returns_the_reservation(monkeypatch, provider):
    monkeypatch.setenv("WEB_SEARCH_LIMIT_PER_REQUEST", "1")
    provider.wants = 0
    infos = run_turn(monkeypatch, [call(0, 1), call(1, 1)])
    assert len(provider.bodies) == 2 and not any(i.get("search_limited") for i in infos)


def test_parallel_reservations_never_exceed_the_remaining_budget(monkeypatch):
    monkeypatch.setenv("WEB_SEARCH_LIMIT_PER_REQUEST", "10")
    budget = place_info.SearchBudget()
    with ThreadPoolExecutor(16) as pool:
        assert sum(pool.map(lambda _: budget.reserve(3), range(100))) == 3  # 3 x 3 = 9, 남은 1로는 예약할 수 없다
    assert budget.reserve(1) and not budget.reserve(1)


@pytest.fixture
def cache(monkeypatch, provider):
    """장소 정보 캐시 대역. {키: (내용, 보관 일수)}"""
    saved = {}
    monkeypatch.setattr(place_info, "_cache_get", lambda k: saved[k][0] if k in saved else None)
    monkeypatch.setattr(place_info, "_cache_put", lambda k, v, days: saved.__setitem__(k, (v, days)))
    return saved


@pytest.mark.parametrize("setup", [
    {"wants": 0, "cite": False}, {"wants": 0, "cite": True},
    {"status": "failed"}, {"status": "failed", "cite": False}, {"status": "incomplete"}, {"first_action": "open_page"},
    {"first_action": "missing"}, {"first_action": "no-type"}, {"first_action": "unknown"},
], ids=["no-call", "no-call-with-source", "failed-with-source", "failed", "incomplete", "page-only", "action-missing", "action-type-missing", "action-type-unknown"])
def test_places_without_a_successful_search_are_unverified_and_not_cached(monkeypatch, provider, cache, setup):
    vars(provider).update(setup)
    info = run_turn(monkeypatch, [call(0, 1)])[0]
    assert info["status"] == "not_found" and info["sources"] == [] and info["closed_note"] is None
    assert place_info.compact_for_model(info)["상태"] == "확인 못 함"
    assert cache == {}
    vars(provider).update(wants=1, status="completed", cite=True, first_action="search")
    assert run_turn(monkeypatch, [call(0, 1)])[0]["status"] == "found"  # 다음 요청에서 다시 검색한다
    assert len(provider.bodies) == 2 and [days for _, days in cache.values()] == [place_info.CACHE_DAYS]


@pytest.mark.parametrize("action, warned", [("missing", True), ("no-type", True), ("unknown", True), ("search", False), ("open_page", False)])
def test_unknown_action_type_leaves_one_warning_without_place_details(monkeypatch, provider, cache, caplog, action, warned):
    provider.first_action = action
    info = run_turn(monkeypatch, [call(0, 1)])[0]
    assert (info["status"] == "found") == (action == "search")
    messages = [r.getMessage() for r in caplog.records if r.name == "travel_api"]
    dropped = [] if action == "search" else ["place info dropped: no_completed_search"]
    assert messages == (["web search call completed without a known action type"] if warned else []) + dropped
    assert info["name"] not in caplog.text


def test_completed_search_without_evidence_keeps_the_short_cache(monkeypatch, provider, cache):
    provider.cite = False
    for _ in range(2):
        assert run_turn(monkeypatch, [call(0, 1)])[0]["status"] == "not_found"
    assert len(provider.bodies) == 1 and [days for _, days in cache.values()] == [1]


def test_failed_tool_call_still_uses_the_budget(monkeypatch, provider, cache):
    monkeypatch.setenv("WEB_SEARCH_LIMIT_PER_REQUEST", "1")
    provider.status = "failed"
    infos = run_turn(monkeypatch, [call(0, 1), call(1, 1)])
    assert len(provider.bodies) == 1 and infos[1]["search_limited"]
