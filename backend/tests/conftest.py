import ipaddress
import os
import socket
import sys
import tempfile
from pathlib import Path

# api 모듈을 불러오기 전에 테스트용 설정을 정한다(실제 키·DB·트레이싱을 쓰지 않는다).
# .env를 읽지 않는다(config.py). 읽으면 개발용 키와 DB 주소가 아래 값을 덮어쓴다.
os.environ["TRAVEL_SKIP_DOTENV"] = "1"
_TMP = tempfile.mkdtemp(prefix="travel_api_test_")
os.environ["DATABASE_URL"] = f"sqlite:///{Path(_TMP, 'test.db').as_posix()}"
# 실제 키를 지운다. 키가 필요한 테스트는 가짜 값을 직접 넣는다. 추적 테스트는 tracekit의 로컬 수집기로만 켠다.
for _name in ("OPENAI_API_KEY", "KAKAO_REST_API_KEY", "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_BASE_URL", "LANGFUSE_HOST",
              "LANGSMITH_API_KEY", "LANGCHAIN_API_KEY", "LANGSMITH_ENDPOINT", "LANGCHAIN_ENDPOINT", "OTEL_RESOURCE_ATTRIBUTES"):
    os.environ.pop(_name, None)

# 외부 연결 차단: 이 PC(loopback) 밖으로 나가는 연결과 이름 조회를 막고 기록한다. 대역이 빠진 테스트가 실제 OpenAI·카카오·
# Langfuse·LangSmith로 요청을 보내지 못하게 한다. 막힌 시도는 BLOCKED_CONNECTIONS에 남는다.
BLOCKED_CONNECTIONS: list[str] = []
_LOCAL_NAMES = {"localhost", "testserver"}
_real_getaddrinfo = socket.getaddrinfo
_real_connect = socket.socket.connect
_real_connect_ex = socket.socket.connect_ex


def _is_local(host) -> bool:
    if host is None:
        return True
    host = host.decode() if isinstance(host, bytes) else str(host)
    if host in _LOCAL_NAMES:
        return True
    try:
        return ipaddress.ip_address(host.split("%")[0]).is_loopback
    except ValueError:
        return False


def _guarded_getaddrinfo(host, *args, **kwargs):
    if not _is_local(host):
        BLOCKED_CONNECTIONS.append(f"dns:{host}")
        raise socket.gaierror(socket.EAI_NONAME, "external network blocked in tests")
    return _real_getaddrinfo(host, *args, **kwargs)


def _check_address(address):
    if isinstance(address, tuple) and address and not _is_local(address[0]):
        BLOCKED_CONNECTIONS.append(f"connect:{address[0]}")
        raise OSError("external network blocked in tests")


def _guarded_connect(self, address):
    _check_address(address)
    return _real_connect(self, address)


def _guarded_connect_ex(self, address):
    _check_address(address)
    return _real_connect_ex(self, address)


socket.getaddrinfo = _guarded_getaddrinfo
socket.socket.connect = _guarded_connect
socket.socket.connect_ex = _guarded_connect_ex
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import json  # noqa: E402

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import api.main as main  # noqa: E402
from api.db import Base, engine  # noqa: E402
from chatbot import ChatbotError  # noqa: E402

CLIENT_A = "aaaaaaaa-aaaa-4aaa-aaaa-aaaaaaaaaaaa"
CLIENT_B = "bbbbbbbb-bbbb-4bbb-bbbb-bbbbbbbbbbbb"


def headers(client_id: str = CLIENT_A) -> dict:
    return {"X-Client-Id": client_id}


def parse_sse(text: str) -> list[tuple[str, dict]]:
    """SSE 본문을 (이벤트 이름, data) 목록으로."""
    events = []
    for block in text.strip().split("\n\n"):
        name, data = None, None
        for line in block.split("\n"):
            if line.startswith("event: "):
                name = line[len("event: "):]
            elif line.startswith("data: "):
                data = json.loads(line[len("data: "):])
        if name:
            events.append((name, data))
    return events


class FakeAsk:
    """chatbot.ask_events 대역. 받은 인자를 기록하고, 시나리오에 따라 이벤트를 내보내거나 오류를 낸다."""

    def __init__(self):
        self.calls: list[dict] = []
        self.mode = "ok"  # ok | error | draft_offer | food_offer | crash

    def __call__(self, question, history=None, facts=None, offer_pending=False, food_request=None, **kwargs):
        self.calls.append({"question": question, "history": history, "facts": facts, "offer_pending": offer_pending, "food_request": food_request})
        if self.mode == "error":
            raise ChatbotError("OpenAI 서버에 연결할 수 없습니다. 네트워크를 확인해 주세요.")
        if self.mode == "crash":
            raise RuntimeError("secret-internal-detail")
        yield {"type": "status", "label": "🔎 검색 중", "line": "detail"}
        yield {"type": "token", "text": "안녕"}
        yield {"type": "token", "text": "하세요"}
        trace = {"steps": [], "tool_calls": 0, "tool_limit": 4, "model_calls": 1, "model_limit": 6, "end": "도구 불필요", "grounded": True}
        final = {"type": "final", "answer": "안녕하세요", "trace": trace, "facts": {"places": {"region": "경주"}}, "offer": False}
        if self.mode == "draft_offer":
            final["offer"] = "draft"
        if self.mode == "food_offer":
            final["offer"] = "food"
            final["facts"] = {"weather": {"date": "2026-10-24"}, "draft_places": [{"name": "a", "lat": 1.0, "lon": 2.0}]}
            final["draft"] = {"cond": {"region": "경주", "date": "2026-10-24", "preference": "x"}, "warnings": [], "places": [],
                              "weather_source": "Open-Meteo", "weather_state": "ok", "packing": [], "time_slots": []}
        if food_request:
            final["food"] = {"request": food_request, "days": [], "total_meals": 0, "picked": [], "failed": False, "notes": []}
        yield final


@pytest.fixture(autouse=True)
def frozen_rate_window(monkeypatch):
    """요청 제한은 고정 시간 창(분·일)으로 센다. 테스트 도중 분 경계를 넘으면 카운터가 갈라져 결과가 흔들리므로 창의 한가운데로 시간을 고정한다."""
    from types import SimpleNamespace

    from api import ratelimit

    monkeypatch.setattr(ratelimit, "time", SimpleNamespace(time=lambda: 1_800_000_030.0))  # 60초·86400초 창 모두의 안쪽
    yield


@pytest.fixture(autouse=True)
def fresh_db():
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    yield


@pytest.fixture
def fake_ask(monkeypatch):
    fake = FakeAsk()
    monkeypatch.setattr(main, "ask_events", fake)
    return fake


@pytest.fixture
def client():
    with TestClient(main.app) as c:
        yield c
