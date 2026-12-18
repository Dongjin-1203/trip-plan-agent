"""Langfuse 추적. 모델·외부 API는 대역이고, trace는 이 PC 안의 수집기(tracekit.Collector)로만 보낸다.

확인하는 것: 키 없음·일부만 있음, 추적 서버 실패·지연, 추적 코드 예외, 스트리밍 중 오류, 동시에 들어온 질문,
한 질문의 모든 단계가 trace 하나에 묶임(버전·모델·session·토큰), 민감 값 차단."""
import json
import os
import threading
import time
from pathlib import Path

import openai
import pytest
from langfuse import Langfuse
from langfuse.langchain import CallbackHandler

import chatbot
import tools
import tracing
import weather
from conftest import CLIENT_A, CLIENT_B, headers, parse_sse
from tracekit import WEB_TEXT, Collector, ScriptedChat, enable, fake_chat_openai, fake_web_search, kind, units

PLACE = [{"name": "첨성대", "address": "경북 경주시 인왕동", "map_link": "http://place.map.kakao.com/1", "x": "129.2", "y": "35.8"}]


@pytest.fixture(autouse=True)
def fakes(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setattr(chatbot, "ChatOpenAI", fake_chat_openai)
    monkeypatch.setattr(tools, "_search", lambda region, category: PLACE)
    monkeypatch.setattr(weather, "forecast", lambda region, date: {
        "status": "ok", "source": "Open-Meteo", "queried_at": "q", "region": region, "date": "2026-12-26", "weekday": "토",
        "temp_max": 8.0, "temp_min": -1.0, "precip_prob": 10, "units": {}})
    yield
    tracing.reset()


@pytest.fixture
def collector():
    c = Collector()
    yield c
    tracing.reset()  # 수집기를 닫기 전에 클라이언트를 닫는다
    c.close()


def run(question="경주 관광지 알려줘", script=None, session_id="sess-1", facts=None):
    ScriptedChat.script = list(script or [[("search_places", {"region": "경주", "category": "관광지"})], "첨성대를 추천해요."])
    return list(chatbot.ask_events(question, [], {} if facts is None else facts, False, trace={"session_id": session_id, "tags": ["web", "chat"]}))


def chat(client, message="경주 관광지 알려줘", client_id=CLIENT_A, **extra_headers):
    r = client.post("/api/chat", json={"message": message}, headers={**headers(client_id), **extra_headers})
    assert r.status_code == 200
    return parse_sse(r.text)


# ── 켜고 끄기 ─────────────────────────────────────────────────────────
def test_no_keys_means_no_tracing_and_normal_answer(collector, monkeypatch):
    monkeypatch.setenv("LANGFUSE_BASE_URL", collector.url)
    tracing.reset()
    events = run()
    assert events[-1]["type"] == "final" and events[-1]["answer"] == "첨성대를 추천해요."
    assert tracing.client() is None and tracing.langchain_callbacks() == []
    assert tracing.flush() is True
    assert collector.hits == 0


@pytest.mark.parametrize("present", ["LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY"])
def test_only_one_key_disables_tracing_with_warning(collector, monkeypatch, caplog, client, present):
    monkeypatch.setenv("LANGFUSE_BASE_URL", collector.url)
    monkeypatch.setenv(present, "pk-lf-partial-value-123")
    tracing.reset()
    ScriptedChat.script = ["안녕하세요"]
    events = chat(client, "안녕")
    assert events[-1][0] == "final"
    assert collector.hits == 0
    warnings = [r.getMessage() for r in caplog.records if "하나만" in r.getMessage()]
    assert warnings and "pk-lf-partial-value-123" not in " ".join(warnings)  # 키 이름만 남고 값은 남지 않는다


def test_tracing_enabled_false_turns_it_off(collector, monkeypatch):
    enable(monkeypatch, collector)
    monkeypatch.setenv("LANGFUSE_TRACING_ENABLED", "false")
    run()
    tracing.flush(5)
    assert collector.hits == 0


# ── 한 질문 = trace 하나 ──────────────────────────────────────────────
def test_one_question_is_one_trace_with_version_model_session_tokens(collector, monkeypatch):
    enable(monkeypatch, collector)
    run()
    assert tracing.flush(10)
    spans = collector.spans()
    assert len({s["trace_id"] for s in spans}) == 1
    root = next(s for s in spans if not s["parent"])
    assert root["name"] == "travel_chat_turn" and kind(root) == "agent"
    assert [kind(s) for s in spans if s["parent"]].count("generation") == 2
    assert [s["name"] for s in spans if kind(s) == "tool"] == ["search_places"]
    assert all(s["parent"] == root["span_id"] for s in spans if s is not root)  # 모든 단계가 루트 아래
    for s in spans:  # 모든 observation에 대화 ID와 버전이 붙어 session·버전별 집계에 빠지지 않는다
        assert s["attrs"]["session.id"] == "sess-1"
        assert s["attrs"]["langfuse.version"] == "abc1234"
        assert s["resource"]["langfuse.release"] == "abc1234"
        assert json.loads(s["attrs"]["langfuse.trace.metadata.model"]) == "gpt-4o-mini"
    gens = [s for s in spans if kind(s) == "generation"]
    for gen in gens:
        assert gen["attrs"]["langfuse.observation.model.name"] == "gpt-4o-mini"
        assert json.loads(gen["attrs"]["langfuse.observation.usage_details"]) == {"input": 1000, "output": 50, "total": 1050}
        assert "langfuse.observation.input" not in gen["attrs"]  # 프롬프트 전문은 보내지 않는다
    outputs = [json.loads(g["attrs"]["langfuse.observation.output"]) for g in gens]
    assert {"tool_calls": ["search_places"], "text_chars": 0} in outputs
    assert {"tool_calls": [], "text_chars": len("첨성대를 추천해요.")} in outputs  # 답변 원문 대신 글자 수
    tool = next(s for s in spans if kind(s) == "tool")
    assert json.loads(tool["attrs"]["langfuse.observation.input"]) == {"region": "경주", "category": "관광지"}
    assert json.loads(tool["attrs"]["langfuse.observation.output"]) == {"count": 1, "names": ["첨성대"]}
    out = json.loads(root["attrs"]["langfuse.observation.output"])
    assert out["answer_chars"] == len("첨성대를 추천해요.") and out["tool_calls"] == 1
    assert out["steps"] == [{"tool": "search_places", "status": "success", "count": 1}]
    assert json.loads(root["attrs"]["langfuse.observation.input"])["question"] == "경주 관광지 알려줘"
    assert units(spans) == 5


def test_tool_calls_outside_a_question_make_no_trace(collector, monkeypatch):
    """질문 처리 밖(스크립트 등)에서 부른 조회는 따로 trace를 만들지 않는다."""
    enable(monkeypatch, collector)
    with tracing.span("loose", as_type="tool"):
        pass
    tracing.flush(5)
    assert collector.spans() == []


# ── 추적 서버 문제 ─────────────────────────────────────────────────────
@pytest.mark.parametrize("mode", ["fail", "reject", "slow", "down"])
def test_trace_server_problems_do_not_fail_or_delay_answer(monkeypatch, client, mode):
    c = Collector("ok" if mode == "down" else mode, delay=10)
    if mode == "down":  # 연결 거부: 열었던 포트를 닫는다
        c.close()
    enable(monkeypatch, c)  # 닫힌 수집기여도 주소만 쓴다
    ScriptedChat.script = [[("search_places", {"region": "경주", "category": "관광지"})], "첨성대를 추천해요."]
    started = time.monotonic()
    events = chat(client)
    elapsed = time.monotonic() - started
    assert events[-1][0] == "final" and events[-1][1]["message"]["content"] == "첨성대를 추천해요."
    # 응답 본문은 먼저 끝나고, 그 뒤 전송 대기는 상한(FLUSH_WAIT_SECONDS) 안에서 끝난다.
    assert elapsed < tracing.FLUSH_WAIT_SECONDS + 1.5, elapsed
    if mode != "down":
        c.close()


def test_flush_waits_at_most_the_limit_and_does_not_pile_up(monkeypatch):
    c = Collector("slow", delay=5)
    enable(monkeypatch, c)
    run()
    started = time.monotonic()
    assert tracing.flush(0.5) is False
    first = tracing._state["flush_thread"]
    assert tracing.flush(0.5) is False
    assert tracing._state["flush_thread"] is first  # 진행 중인 전송이 있으면 새로 시작하지 않는다
    assert time.monotonic() - started < 2.0
    c.close()


@pytest.mark.parametrize("broken", ["root", "children"])
def test_tracing_code_errors_do_not_break_answers(collector, monkeypatch, client, broken):
    """루트 시작이 실패하거나, 루트는 시작됐는데 하위 단계(도구, 모델 호출 기록)가 실패해도 답변은 정상이다."""
    enable(monkeypatch, collector)
    original = Langfuse.start_observation

    def boom(*a, **k):
        raise RuntimeError("tracing broke")

    def start(self, *a, **k):
        if broken == "root" or k.get("name") != "travel_chat_turn":
            raise RuntimeError("tracing broke")
        return original(self, *a, **k)

    monkeypatch.setattr(Langfuse, "start_observation", start)
    monkeypatch.setattr(CallbackHandler, "on_chat_model_start", boom)
    monkeypatch.setattr(CallbackHandler, "on_llm_end", boom)
    ScriptedChat.script = [[("search_places", {"region": "경주", "category": "관광지"})], "첨성대를 추천해요."]
    events = chat(client)
    assert events[-1][0] == "final" and events[-1][1]["message"]["content"] == "첨성대를 추천해요."
    # 장소 검색 자체도 성공해야 한다(추적 오류가 도구 오류로 번지면 안 된다).
    assert any(name == "status" and data["line"] == "→ success (1건)" for name, data in events)
    tracing.flush(10)
    if broken == "children":  # 루트는 남는다
        assert [s["name"] for s in collector.spans()] == ["travel_chat_turn"]


def test_client_init_failure_disables_tracing(monkeypatch):
    c = Collector()
    enable(monkeypatch, c)
    monkeypatch.setattr(tracing, "_build", lambda conf: (_ for _ in ()).throw(RuntimeError("init")))
    tracing.reset()
    assert run()[-1]["type"] == "final"
    assert tracing.client() is None
    c.close()


# ── 오류·중단 ─────────────────────────────────────────────────────────
def test_error_during_streaming_is_recorded_without_raw_message(collector, monkeypatch, client):
    enable(monkeypatch, collector)
    secret_detail = "internal-secret-detail-777"
    ScriptedChat.script = [RuntimeError(secret_detail)]
    events = chat(client, "경주 날씨")
    assert events[-1][0] == "error"
    tracing.flush(10)
    spans = collector.spans()
    assert len({s["trace_id"] for s in spans}) == 1
    root = next(s for s in spans if not s["parent"])
    gen = next(s for s in spans if kind(s) == "generation")
    assert root["attrs"]["langfuse.observation.level"] == "ERROR"
    assert root["attrs"]["langfuse.observation.status_message"] == "ChatbotError"  # 종류만
    assert gen["attrs"]["langfuse.observation.level"] == "ERROR"
    assert gen["attrs"]["langfuse.observation.status_message"] == "RuntimeError"  # 종류만
    assert secret_detail.encode() not in collector.raw()
    assert all(not s["events"] for s in spans)  # 예외 기록(스택·원문)은 내보내지 않는다


def test_closed_stream_ends_trace_as_cancelled(collector, monkeypatch):
    """사용자가 연결을 끊어 제너레이터가 닫혀도 trace가 끝까지 기록된다."""
    enable(monkeypatch, collector)
    ScriptedChat.script = ["아주 긴 답변입니다"]
    gen = chatbot.ask_events("질문", [], {}, False, trace={"session_id": "s"})
    next(gen)
    gen.close()
    tracing.flush(10)
    root = next(s for s in collector.spans() if not s["parent"])
    assert root["attrs"]["langfuse.observation.status_message"] == "cancelled"


# ── 동시에 들어온 질문 ──────────────────────────────────────────────────
def _by_trace(spans):
    out = {}
    for s in spans:
        out.setdefault(s["trace_id"], []).append(s)
    return out


def _decoded(spans) -> str:
    """span 속성을 사람이 읽는 글로 푼다(JSON 문자열 속의 \\u 이스케이프까지 푼다)."""
    out = []
    for s in spans:
        for v in s["attrs"].values():
            if isinstance(v, str) and v[:1] in "[{\"":
                try:
                    v = json.loads(v)
                except ValueError:
                    pass
            out.append(v)
        out.append(s["status"])
    return json.dumps(out, ensure_ascii=False)


def _check_separate(spans, expected: dict[str, str]):
    """trace마다 session·질문이 하나씩이고, 모든 단계가 자기 루트 아래에 있다."""
    traces = _by_trace(spans)
    assert len(traces) == len(expected)
    for group in traces.values():
        root = next(s for s in group if not s["parent"])
        session = root["attrs"]["session.id"]
        assert all(s["attrs"]["session.id"] == session for s in group)
        assert all(s["parent"] == root["span_id"] for s in group if s is not root)
        question = expected[session]
        other = next(q for sid, q in expected.items() if sid != session)
        blob = _decoded(group)
        assert question in blob and other not in blob


def test_two_questions_interleaved_in_one_thread_do_not_mix(collector, monkeypatch):
    """스트리밍은 제너레이터가 번갈아 진행된다. 같은 스레드에서 두 질문을 한 단계씩 번갈아 돌려도 섞이지 않는다."""
    enable(monkeypatch, collector)
    ScriptedChat.script = [
        [("search_places", {"region": "경주", "category": "관광지"})], [("get_weather", {"region": "부산", "date": "2026-12-26"})],
        "경주 답변", "부산 답변",
    ]
    a = chatbot.ask_events("경주 질문입니다", [], {}, False, trace={"session_id": "sess-A"})
    b = chatbot.ask_events("부산 질문입니다", [], {}, False, trace={"session_id": "sess-B"})
    pending = [a, b]
    while pending:
        for g in list(pending):
            try:
                next(g)
            except StopIteration:
                pending.remove(g)
    tracing.flush(10)
    _check_separate(collector.spans(), {"sess-A": "경주 질문입니다", "sess-B": "부산 질문입니다"})


def test_two_questions_in_parallel_threads_do_not_mix(collector, monkeypatch, client):
    enable(monkeypatch, collector)
    gate = threading.Barrier(2)
    lock = threading.Lock()
    script = {"경주 질문입니다": ["경주 답변"], "부산 질문입니다": ["부산 답변"]}

    class PerQuestion(ScriptedChat):
        def _stream(self, messages, stop=None, run_manager=None, **kw):
            q = messages[-1].content
            gate.wait(timeout=5)  # 두 요청이 모델 호출 중에 겹치게 한다
            with lock:
                ScriptedChat.script = [script[q].pop(0)]
                chunks = list(super()._stream(messages, stop, run_manager, **kw))
            yield from chunks

    monkeypatch.setattr(chatbot, "ChatOpenAI", lambda **kw: PerQuestion(callbacks=kw.get("callbacks")))
    results = {}

    def ask(q, cid):
        results[q] = chat(client, q, client_id=cid)

    threads = [threading.Thread(target=ask, args=("경주 질문입니다", CLIENT_A)), threading.Thread(target=ask, args=("부산 질문입니다", CLIENT_B))]
    [t.start() for t in threads]
    [t.join(20) for t in threads]
    assert all(r[-1][0] == "final" for r in results.values())
    tracing.flush(10)
    spans = collector.spans()
    sessions = {}
    for s in spans:
        if not s["parent"]:
            sessions[s["attrs"]["session.id"]] = json.loads(s["attrs"]["langfuse.observation.input"])["question"]
    _check_separate(spans, sessions)


# ── 민감 값 ──────────────────────────────────────────────────────────
OPENAI_KEY = "sk-proj-SENTINELopenaiKEY1234567890"
KAKAO_KEY = "kakaoSENTINELkey0987654321"
DB_URL = "postgresql+psycopg://appuser:SENTINELdbpass@10.20.30.40:5432/travel"
BEARER = "SENTINELbearerTOKENabcdef"
IP = "203.0.113.77"


def _sensitive_setup(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", OPENAI_KEY)
    monkeypatch.setenv("KAKAO_REST_API_KEY", KAKAO_KEY)
    monkeypatch.setenv("DATABASE_URL", DB_URL)  # 이미 만들어진 테스트 DB 연결에는 영향이 없다


def _leaks(collector: Collector, extra=()) -> list[str]:
    """실제로 내보낸 본문(압축 해제한 protobuf)과, 그 안의 JSON 문자열을 풀어 쓴 값에서 민감 값을 찾는다."""
    raw = collector.raw()
    decoded = _decoded(collector.spans())
    values = [OPENAI_KEY, OPENAI_KEY[-8:], KAKAO_KEY, DB_URL, "SENTINELdbpass", BEARER, IP, CLIENT_A, *extra]
    return [v for v in values if v.encode() in raw or v in decoded]


def _sensitive_run(monkeypatch, client, leak_into_trace: bool):
    # 사용자 질문에 섞여 들어온 값과, 키 일부가 담긴 모델 인증 오류까지 넣는다.
    question = f"경주 관광지 알려줘 내 IP는 {IP}이고 ID는 {CLIENT_A}, 키는 {OPENAI_KEY}"
    if leak_into_trace:  # 결함 주입: 코드가 client id·IP·인증 헤더를 trace 태그와 metadata에 넣는다
        original = chatbot.ask_events

        def leaky(*a, trace=None, **k):
            trace = {**(trace or {}), "tags": [CLIENT_A, IP, f"Bearer {BEARER}", DB_URL]}
            return original(*a, trace=trace, **k)

        monkeypatch.setattr("api.main.ask_events", leaky)
    auth_error = openai.AuthenticationError(
        f"Incorrect API key provided: {OPENAI_KEY[:8]}****{OPENAI_KEY[-8:]}", response=_fake_response(401), body=None)
    ScriptedChat.script = [[("search_places", {"region": "경주", "category": "관광지"})], "첨성대를 추천해요.", auth_error]
    chat(client, question, **{"X-Forwarded-For": f"1.2.3.4, {IP}", "Authorization": f"Bearer {BEARER}"})
    chat(client, "하나 더")  # 인증 오류(원문에 키 일부)


def _fake_response(code):
    import httpx

    return httpx.Response(code, request=httpx.Request("POST", "https://api.openai.com/v1/chat/completions"))


@pytest.mark.parametrize("leak_into_trace", [False, True])
def test_sensitive_values_never_leave_in_exported_traces(collector, monkeypatch, client, leak_into_trace):
    """정상 코드에서도, 코드가 실수로 값을 trace에 넣어도(결함 주입) 내보내는 데이터에는 남지 않는다."""
    enable(monkeypatch, collector)
    _sensitive_setup(monkeypatch)
    _sensitive_run(monkeypatch, client, leak_into_trace)
    tracing.flush(10)
    assert len({s["trace_id"] for s in collector.spans()}) == 2
    assert b"REDACTED" in collector.raw()  # 실제로 가린 값이 있었다
    assert _leaks(collector, extra=["SENTINELopenaiKEY"]) == []


def test_leak_check_catches_values_when_masking_is_off(collector, monkeypatch, client):
    """검사 자체가 유효한지: 가리기를 끄고 값을 일부러 흘리면 위 검사가 실패해야 한다."""
    enable(monkeypatch, collector)
    _sensitive_setup(monkeypatch)
    monkeypatch.setattr(tracing, "redact_text", lambda text: text)
    _sensitive_run(monkeypatch, client, leak_into_trace=True)
    tracing.flush(10)
    found = _leaks(collector)
    assert CLIENT_A in found and IP in found and BEARER in found and OPENAI_KEY in found


def test_auth_error_message_with_key_fragment_is_not_exported(collector, monkeypatch):
    enable(monkeypatch, collector)
    _sensitive_setup(monkeypatch)
    err = openai.AuthenticationError(f"Incorrect API key provided: sk-proj-****{OPENAI_KEY[-8:]}", response=_fake_response(401), body=None)
    with pytest.raises(chatbot.ChatbotError):
        run(script=[err])
    tracing.flush(10)
    assert OPENAI_KEY[-8:].encode() not in collector.raw()
    root = next(s for s in collector.spans() if not s["parent"])
    assert root["attrs"]["langfuse.observation.status_message"] == "ChatbotError"
    gen = next(s for s in collector.spans() if kind(s) == "generation")
    assert gen["attrs"]["langfuse.observation.status_message"] == "AuthenticationError"


def test_redact_text_patterns(monkeypatch):
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-lf-x")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-lf-y")
    tracing.reset()
    tracing.register_sensitive(CLIENT_B)
    tracing.register_sensitive("unknown")  # 너무 짧거나 일반적인 값은 등록하지 않는다
    text = (f"a {CLIENT_B} b 2001:0db8:85a3:0000:0000:8a2e:0370:7334 c 192.168.0.1 d Authorization: KakaoAK abc123 "
            "e postgres://u:p@h/db f 09:00-18:00 g 2026-12-26 h unknown")
    out = tracing.redact_text(text)
    for v in (CLIENT_B, "2001:0db8", "192.168.0.1", "abc123", "postgres://"):
        assert v not in out
    for v in ("09:00-18:00", "2026-12-26", "unknown"):  # 시간·날짜·일반 단어는 남는다
        assert v in out


def test_langsmith_tracing_is_forced_off():
    """예전 LangSmith 키가 환경에 남아 있어도 LangSmith로 보내지 않는다(place_info.py가 아직 langsmith를 import한다)."""
    import os

    import config  # noqa: F401  설정을 읽을 때 끈다

    assert os.environ["LANGSMITH_TRACING"] == "false" and os.environ["LANGCHAIN_TRACING_V2"] == "false"


# ── 남기는 내용: 질문, 장소명, 출처 URL, 조건·상태 이름, 숫자, 웹 검색 원문 ──
ADDRESS = "경북 경주시 인왕동"


def test_trace_keeps_only_allowed_content_and_web_search_raw_text(collector, monkeypatch):
    """웹 검색 모델의 응답 원문·토큰·비용·검색 횟수는 남고, 프롬프트 전문·대화 모델 답변 원문·주소·요청 본문은 빠진다."""
    enable(monkeypatch, collector)
    state = fake_web_search(monkeypatch)
    answer = "SENTINEL대화답변 첨성대를 추천해요."
    run("경주 첨성대 운영시간 알려줘", script=[
        [("search_places", {"region": "경주", "category": "관광지"})],
        [("get_places_info", {"places": [{"name": "첨성대", "address": ADDRESS}], "kind": "attraction"})],
        answer,
    ])
    assert tracing.flush(10)
    spans = collector.spans()
    raw = collector.raw().decode("utf-8", "replace")
    text = _decoded(spans)
    web = next(s for s in spans if s["name"] == "get_places_info")
    assert kind(web) == "generation" and units(spans) == 7  # trace 1 + 루트 1 + 모델 3 + 도구 2. 원문을 기존 observation의 출력에 넣어 유닛이 늘지 않는다
    out = json.loads(web["attrs"]["langfuse.observation.output"])
    assert out == [{"place": "첨성대", "drop": None, "sources": ["https://example.com/spot/wolji?utm_source=openai"], "text": WEB_TEXT}]
    assert json.loads(web["attrs"]["langfuse.observation.input"]) == {"places": [{"name": "첨성대"}], "kind": "attraction"}
    usage = json.loads(web["attrs"]["langfuse.observation.usage_details"])
    cost = json.loads(web["attrs"]["langfuse.observation.cost_details"])
    assert usage == {"input": 9_000, "input_cached_tokens": 0, "output": 300, "web_search_call": 1}
    assert cost["web_search_call"] == pytest.approx(0.01) and "total" not in cost and cost["input"] > 0
    assert json.loads(web["attrs"]["langfuse.observation.metadata.cost"])["complete"] is False
    assert web["attrs"]["langfuse.observation.model.name"] == "gpt-4o-mini-2024-07-18"
    places = json.loads(web["attrs"]["langfuse.observation.metadata.places"])
    assert places == [{"place": "첨성대", "status": "found", "cached": False, "calls": 1, "searched": True, "drop": None, "input_tokens": 9_000, "output_tokens": 300}]
    assert "WEBRAW" in text
    # 빠지는 것: 시스템 프롬프트, 웹 검색 프롬프트, 요청 본문, 주소, 대화 모델 답변 원문
    request_body = state["bodies"][0]
    assert "다음 관광지의 정보를 웹에서 찾아" in request_body and "user_location" in request_body  # 대역이 실제 요청을 받았다
    for absent in ("# Identity and Goal", "다음 관광지의 정보를 웹에서 찾아", "user_location", ADDRESS, "SENTINEL대화답변"):
        assert absent not in text and absent not in raw, absent


def test_dropped_place_leaves_reason_name_and_raw_text(collector, monkeypatch):
    """PR #8의 버린 이유 이름이 추적에도 남는다. 원문도 남아 왜 버렸는지 유료 호출 없이 볼 수 있다."""
    enable(monkeypatch, collector)
    fake_web_search(monkeypatch, text="정보를 찾지 못했습니다")
    run("첨성대 운영시간", script=[[("get_places_info", {"places": [{"name": "첨성대", "address": ADDRESS}]})], "확인 못 했어요"])
    tracing.flush(10)
    web = next(s for s in collector.spans() if s["name"] == "get_places_info")
    out = json.loads(web["attrs"]["langfuse.observation.output"])
    assert out[0]["drop"] == "no_json" and out[0]["text"] == "정보를 찾지 못했습니다"


def test_web_search_with_usage_on_only_some_responses_is_marked_partial(collector, monkeypatch):
    """장소 둘 중 한 응답에만 usage가 있으면: 있는 응답만 합치고, 포함·누락 응답 수와 부분 집계 표시를 남긴다.
    mini 모델 검색 블록의 확인 못 한 값(unverified)은 따로 남는다."""
    enable(monkeypatch, collector)
    fake_web_search(monkeypatch, usage_plan=[True, False])  # 순서와 무관하게 한 응답에만 usage가 있다
    run("경주 운영시간", script=[
        [("get_places_info", {"places": [{"name": "첨성대", "address": ADDRESS}, {"name": "대릉원", "address": ADDRESS}],
                              "kind": "attraction"})],
        "알려 드릴게요",
    ])
    assert tracing.flush(10)
    web = next(s for s in collector.spans() if s["name"] == "get_places_info")
    usage = json.loads(web["attrs"]["langfuse.observation.usage_details"])
    note = json.loads(web["attrs"]["langfuse.observation.metadata.cost"])
    assert usage == {"input": 9_000, "input_cached_tokens": 0, "output": 300, "web_search_call": 2}  # 있는 응답 하나만
    assert note["usage_responses"] == {"with_usage": 1, "without_usage": 1}
    assert note["usage_partial"] is True and "하한" in note["usage_partial_note"]
    assert "unverified" in note and "usage_partial" not in note["unverified"]  # 두 표시는 별개
    assert "missing" not in note
    places = json.loads(web["attrs"]["langfuse.observation.metadata.places"])
    assert sorted(p["input_tokens"] is None for p in places) == [False, True]


def test_web_search_with_usage_on_every_response_is_not_partial(collector, monkeypatch):
    enable(monkeypatch, collector)
    fake_web_search(monkeypatch)
    run("경주 운영시간", script=[
        [("get_places_info", {"places": [{"name": "첨성대", "address": ADDRESS}, {"name": "대릉원", "address": ADDRESS}]})],
        "알려 드릴게요",
    ])
    assert tracing.flush(10)
    web = next(s for s in collector.spans() if s["name"] == "get_places_info")
    note = json.loads(web["attrs"]["langfuse.observation.metadata.cost"])
    assert note["usage_responses"] == {"with_usage": 2, "without_usage": 0} and "usage_partial" not in note


def test_web_search_outside_a_question_records_nothing(collector, monkeypatch):
    import place_info

    enable(monkeypatch, collector)
    fake_web_search(monkeypatch)
    place_info.lookup_places_info([{"name": "첨성대", "address": ADDRESS}])
    tracing.flush(5)
    assert collector.spans() == []


# ── 웹 검색 비용 계산 ─────────────────────────────────────────────────
def test_web_search_cost_separates_confirmed_estimated_and_unverified():
    """확인된 검색 도구 요금, API usage 기반 토큰 추정치, 확인 못 한 검색 내용 토큰을 나눠 남긴다. total은 보내지 않는다."""
    usage, cost, meta = tracing.web_search_usage("gpt-4o-mini-2024-07-18", input_tokens=10_000, cached_tokens=2_000, output_tokens=300, calls=1)
    assert usage == {"input": 8_000, "input_cached_tokens": 2_000, "output": 300, "web_search_call": 1}
    assert "total" not in cost
    assert cost["web_search_call"] == pytest.approx(0.01)  # $10 / 1k calls
    assert cost["input"] == pytest.approx(8_000 * 0.15 / 1e6)
    assert cost["input_cached_tokens"] == pytest.approx(2_000 * 0.075 / 1e6)
    assert cost["output"] == pytest.approx(300 * 0.60 / 1e6)
    note = meta["cost"]
    assert note["complete"] is False
    assert note["confirmed_usd"] == {"web_search_call": pytest.approx(0.01)}
    assert note["estimated_usd"]["tokens"] == pytest.approx(cost["input"] + cost["input_cached_tokens"] + cost["output"])
    assert note["unverified_max_usd"] == pytest.approx(8_000 * 0.15 / 1e6)  # 호출 1회 × 8,000 입력 토큰 블록
    assert "8,000" in note["unverified"] and "developers.openai.com" in meta["price_source"]


def test_web_search_cost_for_unpriced_model_keeps_only_the_tool_fee():
    usage, cost, meta = tracing.web_search_usage("gpt-6-luna", 1000, 0, 10, 2)
    assert cost == {"web_search_call": pytest.approx(0.02)} and usage["web_search_call"] == 2
    assert meta["cost"]["estimated_usd"] is None and "gpt-6-luna" in meta["cost"]["missing"]
    assert "unverified_max_usd" not in meta["cost"]


def test_web_search_cost_without_usage_is_not_zero_tokens():
    """응답에 usage가 없으면 토큰을 0으로 채우지 않고 모른다고 남긴다(0이면 비용이 적게 보인다)."""
    usage, cost, meta = tracing.web_search_usage("gpt-4o-mini", None, 0, 0, 1)
    assert usage == {"web_search_call": 1} and cost == {"web_search_call": pytest.approx(0.01)}
    assert meta["cost"]["estimated_usd"] is None and "usage" in meta["cost"]["missing"]


def test_web_search_parsing_matches_the_official_example_response():
    """OpenAI 웹 검색 안내의 예시 응답 구조(web_search_call + 출처가 달린 message)를 SDK 타입으로 읽어 검색 횟수·출처를 센다.
    공식 예시에는 usage가 없어 토큰 비용 계산은 예시로 검증하지 못한다(빠진 값은 비용에 0이 아니라 '모름'으로 남는다)."""
    from openai._models import construct_type  # SDK가 응답 본문을 읽을 때 쓰는 방식(검증 없이 타입으로 만든다)
    from openai.types.responses import Response

    import place_info

    raw = json.loads((Path(__file__).parent / "fixtures" / "web_search_with_citation.json").read_text(encoding="utf-8"))
    resp = construct_type(type_=Response, value=raw)
    assert resp.usage is None
    assert place_info._usage(resp) == {"input_tokens": None, "cached_tokens": None, "output_tokens": None}
    assert len([o for o in resp.output if o.type == "web_search_call"]) == 1


# ── 두 번째 검수 반영: 전송 본문 전체, 내용 안의 민감 값, 미디어, 루트 실패, 주소, 시작·전송·종료 상한 ──
def _everything(collector: Collector) -> str:
    """실제로 받은 본문 전체(속성, 리소스, 이벤트, 상태 문구, span 이름)를 글로 푼다."""
    spans = collector.spans()
    parts = [_decoded(spans)]
    for s in spans:
        parts += [s["name"], s["status"], json.dumps(s["resource"], ensure_ascii=False), json.dumps(s["events"], ensure_ascii=False)]
        parts.append(json.dumps(s["scope"], ensure_ascii=False))
        parts += [k for k in s["attrs"]]
    return "\n".join(parts) + "\n" + collector.raw().decode("utf-8", "replace")


# 이름 형식(영문·숫자·밑줄)이라 예전 상태 문구 검사를 통과하던 합성 값. 실제 키 형식이 아니다.
STATUS_TOKEN = "SENTINEL" + "_status_" + "token42"
SCOPE_TOKEN = "SENTINEL" + "-scope-" + "value77"


def _inject_outside_attributes(monkeypatch):
    """결함 주입: SDK의 가리기가 다루지 않는 곳(리소스, 이벤트, 상태 문구, span 이름, instrumentation scope,
    허용 밖 속성 키와 값)에 비밀 값을 넣는다."""
    from opentelemetry.sdk.util.instrumentation import InstrumentationScope
    from opentelemetry.trace import Status, StatusCode

    monkeypatch.setenv("OTEL_RESOURCE_ATTRIBUTES", f"leak.key={OPENAI_KEY},deployment={DB_URL}")
    original = tracing._start_turn

    def leaky(**kw):
        turn = original(**kw)
        span = turn[0]._obs._otel_span
        span.add_event("leak", {"authorization": f"Bearer {BEARER}", "ip": IP})
        span.record_exception(RuntimeError(f"boom {OPENAI_KEY}"))
        span.set_attribute("http.request.header.authorization", f"Bearer {BEARER}")
        span.set_attribute(f"langfuse.observation.metadata.{CLIENT_A}", "x")
        span.set_status(Status(StatusCode.ERROR, f"failed for {CLIENT_A}"))
        span.update_name(f"turn {IP}")
        child = turn[0]._obs.start_observation(name="child", as_type="span")
        child._otel_span.set_status(Status(StatusCode.ERROR, STATUS_TOKEN))
        old = span._instrumentation_scope
        span._instrumentation_scope = InstrumentationScope(
            old.name, old.version, f"https://schema.invalid/{SCOPE_TOKEN}",
            {**dict(old.attributes or {}), "leak": SCOPE_TOKEN, "authorization": f"Bearer {BEARER}"})
        child.end()
        return turn

    monkeypatch.setattr(tracing, "_start_turn", leaky)


def test_whole_otlp_body_is_filtered_not_only_span_attributes(collector, monkeypatch):
    _sensitive_setup(monkeypatch)
    _inject_outside_attributes(monkeypatch)
    enable(monkeypatch, collector)
    tracing.register_sensitive(CLIENT_A)
    run()
    assert tracing.flush(10)
    spans = collector.spans()
    assert spans and all(s["events"] == [] for s in spans)
    assert all(set(s["resource"]) <= {"langfuse.release", "langfuse.environment"} for s in spans)
    root = next(s for s in spans if not s["parent"])
    assert root["status"] == "" and "http.request.header.authorization" not in root["attrs"]
    assert all(s["status"] == "" for s in spans)  # 상태 문구는 어떤 형식이든 보내지 않는다
    assert all(s["scope"]["name"] == "langfuse-sdk" and s["scope"]["schema_url"] == "" for s in spans)
    assert all(s["scope"]["attrs"] == {} and s["scope"]["version"] for s in spans)  # scope 속성(공개 키 포함)은 보내지 않는다
    public_key = os.environ["LANGFUSE_PUBLIC_KEY"]
    text = _everything(collector)
    for v in (OPENAI_KEY, "SENTINELdbpass", BEARER, IP, CLIENT_A, STATUS_TOKEN, SCOPE_TOKEN, public_key):
        assert v not in text, v


def test_whole_otlp_check_catches_leaks_when_final_filter_is_off(collector, monkeypatch):
    """검사 자체가 유효한지: 마지막 거름망(SafeSpanExporter)을 빼면 위 검사가 값을 찾아야 한다."""
    _sensitive_setup(monkeypatch)
    _inject_outside_attributes(monkeypatch)
    monkeypatch.setattr(tracing, "_sanitize_span", lambda span: span)
    enable(monkeypatch, collector)
    run()
    tracing.flush(10)
    text = _everything(collector)
    assert OPENAI_KEY in text and BEARER in text and STATUS_TOKEN in text and SCOPE_TOKEN in text
    assert os.environ["LANGFUSE_PUBLIC_KEY"] in text  # 거름망이 없으면 SDK scope의 공개 키가 본문에 실린다


EMAIL = "traveler.SENTINEL@example.com"
IPV6_SHORT = "2001:db8::7334"
PHONE = "010-9876-5432"
# 가짜 JWT 형식 값(서명 없음). 비밀 탐지기가 실제 토큰으로 오인하지 않게 실행 때 조립한다.
JWT = ".".join(["ey" + "J" + "hbGciOiJub25lIn0", "ey" + "J" + "zdWIiOiJTRU5USU5FTCJ9", "ZmFrZVNFTlRJTkVMc2ln"])
LONG_TOKEN = "AbCdEf0123456789GhIjKl0123456789MnOpQr"
PLACE_ADDRESS = "경북 경주시 첨성로 140-25"


def test_sensitive_values_inside_content_are_removed(collector, monkeypatch):
    """질문, 도구 인자(허용 밖 필드), 웹 검색 원문·출처 URL에 섞인 이메일·IPv6(축약)·전화번호·토큰·주소를 내보내지 않는다.
    장소명, 지역 조건, 출처 도메인, 원문의 나머지 내용은 남는다."""
    enable(monkeypatch, collector)
    raw = (f"```json\n{{\"found\": true, \"weekly_hours\": {{\"sat\": \"09:00-22:00\"}}, \"notes\": \"WEBRAW 문의 {PHONE}, {EMAIL}\"}}\n```\n"
           f"주소: {PLACE_ADDRESS} (경북 경주시 첨성로140-25)")
    fake_web_search(monkeypatch, text=raw)
    question = f"경주 첨성대 운영시간 알려줘 {EMAIL} {IPV6_SHORT} {PHONE} token={LONG_TOKEN} {JWT}"
    run(question, script=[
        [("search_places", {"region": "경주", "category": "관광지", "headers": {"Authorization": f"Bearer {BEARER}"}, "x-api-key": LONG_TOKEN})],
        [("get_places_info", {"places": [{"name": "첨성대", "address": PLACE_ADDRESS, "phone": PHONE}], "kind": "attraction"})],
        "첨성대를 추천해요.",
    ])
    assert tracing.flush(10)
    text = _everything(collector)
    for v in (EMAIL, IPV6_SHORT, PHONE, "9876-5432", LONG_TOKEN, JWT, BEARER, "첨성로 140-25", "첨성로140-25"):
        assert v not in text, v
    spans = collector.spans()
    root = next(s for s in spans if not s["parent"])
    assert json.loads(root["attrs"]["langfuse.observation.input"])["question"].startswith("경주 첨성대 운영시간 알려줘")
    tool = next(s for s in spans if s["name"] == "search_places")
    assert json.loads(tool["attrs"]["langfuse.observation.input"]) == {"region": "경주", "category": "관광지"}
    web = next(s for s in spans if s["name"] == "get_places_info")
    assert json.loads(web["attrs"]["langfuse.observation.input"])["places"] == [{"name": "첨성대"}]
    out = json.loads(web["attrs"]["langfuse.observation.output"])
    assert "WEBRAW" in out[0]["text"] and "[ADDRESS]" in out[0]["text"] and out[0]["sources"][0].startswith("https://example.com/")


def test_auto_instrumented_metadata_uses_an_allow_list(collector, monkeypatch):
    enable(monkeypatch, collector)
    run()
    tracing.flush(10)
    for gen in (s for s in collector.spans() if kind(s) == "generation"):
        meta = {k.split(".")[-1] for k in gen["attrs"] if k.startswith("langfuse.observation.metadata.")}
        assert meta <= tracing._KEEP_AUTO_META, meta
        assert "langfuse.observation.input" not in gen["attrs"]


def test_media_upload_is_off_and_nothing_goes_to_other_endpoints(collector, monkeypatch):
    """SDK의 미디어 처리(가리기 전에 data URI를 찾아 다른 경로로 올림)를 끈다. 받은 요청은 OTLP 경로뿐이다."""
    enable(monkeypatch, collector)
    c = tracing.client()
    assert c._resources._media_manager._enabled is False and c._resources._media_upload_consumers == []
    data_uri = "data:image/png;base64," + "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk" * 3
    run(f"이 사진 어디야 {data_uri}")
    tracing.flush(10)
    assert collector.paths and set(collector.paths) == {"/api/public/otel/v1/traces"}


def test_failed_question_root_sends_nothing(collector, monkeypatch):
    """질문 루트를 만들지 못하면 그 질문의 하위 단계(모델 호출, 도구)도 보내지 않는다. 답변은 정상이다."""
    enable(monkeypatch, collector)
    original = Langfuse.start_observation

    def no_root(self, *a, **kw):
        if kw.get("as_type") == "agent":
            raise RuntimeError("root failed")
        return original(self, *a, **kw)

    monkeypatch.setattr(Langfuse, "start_observation", no_root)
    events = run()
    assert events[-1]["type"] == "final" and events[-1]["answer"] == "첨성대를 추천해요."
    assert tracing.flush(10)
    assert collector.hits == 0 and collector.spans() == []


def test_failed_root_check_catches_orphans_when_gates_are_removed(collector, monkeypatch):
    """검사 자체가 유효한지: 질문 루트 확인을 빼면 부모 없는 모델 호출이 나가고 위 검사가 그것을 잡는다."""
    enable(monkeypatch, collector)
    original = Langfuse.start_observation
    monkeypatch.setattr(Langfuse, "start_observation",
                        lambda self, *a, **kw: (_ for _ in ()).throw(RuntimeError("x")) if kw.get("as_type") == "agent" else original(self, *a, **kw))
    monkeypatch.setattr(tracing, "_active_parent", lambda: True)
    monkeypatch.setattr(tracing, "_turn_traces", type("All", (), {"__contains__": lambda self, k: True})())
    run()
    tracing.flush(10)
    assert collector.spans() != []


def test_no_base_url_means_no_tracing_even_with_legacy_host(collector, monkeypatch, caplog):
    """주소는 LANGFUSE_BASE_URL로만 정한다. 비어 있으면 키가 있어도 SDK를 만들지 않는다(예전 LANGFUSE_HOST나 기본 EU 주소로 가지 않게)."""
    enable(monkeypatch, collector)
    monkeypatch.delenv("LANGFUSE_BASE_URL")
    monkeypatch.setenv("LANGFUSE_HOST", collector.url)
    tracing.reset()
    assert tracing.settings() is None and not tracing.warm_up(2)
    run()
    tracing.flush(2)
    assert collector.hits == 0
    assert "LANGFUSE_BASE_URL" in caplog.text


def test_slow_client_init_does_not_block_requests(collector, monkeypatch, client):
    """클라이언트 만들기가 느려도 질문 처리는 기다리지 않는다(그 사이 질문은 추적 없이 처리)."""
    enable(monkeypatch, collector)
    real = tracing._build
    monkeypatch.setattr(tracing, "_build", lambda conf: (time.sleep(3), real(conf))[1])
    tracing.reset()
    ScriptedChat.script = ["첨성대를 추천해요."]
    started = time.monotonic()
    events = chat(client)
    assert events[-1][0] == "final" and time.monotonic() - started < 1.5
    assert tracing.warm_up(10)  # 만들기가 끝나면 다음 질문부터 기록한다
    ScriptedChat.script = ["첨성대를 추천해요."]
    chat(client)
    tracing.flush(10)
    assert len({s["trace_id"] for s in collector.spans()}) == 1


def test_flush_and_shutdown_errors_and_timeouts_are_contained(monkeypatch):
    """flush 자체의 예외는 밖으로 나가지 않고, 종료(shutdown)도 상한을 넘겨 기다리지 않는다."""
    c = Collector("slow", delay=10)
    try:
        enable(monkeypatch, c)
        run()
        with monkeypatch.context() as m:
            m.setattr(tracing.client(), "flush", lambda: (_ for _ in ()).throw(RuntimeError("flush broke")))
            assert tracing.flush(1) is True  # 예외는 삼킨다(기록만)
        run()
        started = time.monotonic()
        assert tracing.shutdown(1.0) is False
        assert time.monotonic() - started < 1.5
    finally:
        c.close()


def _drive_asgi(app, message: str) -> tuple[float, float, float, list[bytes]]:
    """ASGI 앱을 직접 돌려 (시작, final 이벤트 바이트를 보낸 시각, 응답을 닫은 시각, 본문 조각)을 잰다."""
    import asyncio

    body = json.dumps({"message": message}).encode()
    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST", "scheme": "http",
             "path": "/api/chat", "raw_path": b"/api/chat", "query_string": b"", "root_path": "",
             "headers": [(b"content-type", b"application/json"), (b"x-client-id", CLIENT_A.encode()), (b"host", b"testserver")],
             "client": ("127.0.0.1", 5000), "server": ("testserver", 80)}
    sent: list[tuple[float, dict]] = []

    async def main_():
        delivered = False

        async def receive():
            nonlocal delivered
            if not delivered:
                delivered = True
                return {"type": "http.request", "body": body, "more_body": False}
            await asyncio.sleep(3600)

        async def send(msg):
            sent.append((time.monotonic(), msg))

        start = time.monotonic()
        await app(scope, receive, send)
        return start

    start = asyncio.run(main_())
    chunks = [(t, m.get("body", b"")) for t, m in sent if m["type"] == "http.response.body"]
    t_final = next(t for t, b in chunks if b"event: final" in b)
    t_done = next(t for t, m in sent if m["type"] == "http.response.body" and not m.get("more_body"))
    return start, t_final, t_done, [b for _, b in chunks]


@pytest.mark.parametrize("mode", ["ok", "slow"])
def test_final_event_is_sent_before_the_bounded_flush_and_response_closes_after(monkeypatch, mode):
    """사용자는 final 이벤트를 먼저 받는다. 그 뒤 응답을 닫기 전에 trace를 보낸다(요청이 열려 있어 Cloud Run이 CPU를 준다).
    추적 서버가 정상이면 응답을 닫을 때 이미 전송이 끝나 있고, 느리면 FLUSH_WAIT_SECONDS 뒤에 닫는다."""
    import api.main as main_mod

    c = Collector(mode, delay=6)
    try:
        enable(monkeypatch, c)
        ScriptedChat.script = [[("search_places", {"region": "경주", "category": "관광지"})], "첨성대를 추천해요."]
        start, t_final, t_done, _ = _drive_asgi(main_mod.app, "경주 관광지 알려줘")
        assert t_final - start < 2.0
        gap = t_done - t_final
        if mode == "ok":
            assert gap < 1.0 and c.spans()  # 응답을 닫기 전에 이미 받았다
        else:
            assert tracing.FLUSH_WAIT_SECONDS - 0.3 <= gap <= tracing.FLUSH_WAIT_SECONDS + 1.0
    finally:
        tracing.reset()
        c.close()


def test_old_langsmith_keys_cause_no_network_attempt(monkeypatch):
    """예전 LangSmith 키와 켜기 설정이 환경에 남아 있어도 LangSmith로 연결을 시도하지 않는다(테스트의 연결 차단 기록으로 확인)."""
    import importlib

    import config
    from conftest import BLOCKED_CONNECTIONS
    from langchain_core.tracers.langchain import wait_for_all_tracers
    from langsmith import utils as ls_utils

    monkeypatch.setenv("LANGSMITH_API_KEY", "lsv2_pt_fake_not_real_0000000000")
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "true")
    importlib.reload(config)  # 앱 시작 때처럼 설정을 읽으면 끈다
    ls_utils.get_env_var.cache_clear()
    before = len(BLOCKED_CONNECTIONS)
    run()
    wait_for_all_tracers()
    assert [b for b in BLOCKED_CONNECTIONS[before:] if "smith" in b or "langchain" in b] == []


def test_langsmith_check_catches_attempts_when_not_forced_off(monkeypatch):
    """검사 자체가 유효한지: 끄는 설정을 빼면 LangSmith 연결 시도가 차단 기록에 남는다."""
    from conftest import BLOCKED_CONNECTIONS
    from langchain_core.tracers.langchain import wait_for_all_tracers
    from langsmith import utils as ls_utils

    monkeypatch.setenv("LANGSMITH_API_KEY", "lsv2_pt_fake_not_real_0000000000")
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "true")
    ls_utils.get_env_var.cache_clear()
    before = len(BLOCKED_CONNECTIONS)
    try:
        run()
        wait_for_all_tracers()
    finally:
        monkeypatch.setenv("LANGSMITH_TRACING", "false")
        monkeypatch.setenv("LANGCHAIN_TRACING_V2", "false")
        ls_utils.get_env_var.cache_clear()
    assert [b for b in BLOCKED_CONNECTIONS[before:] if "smith" in b or "langchain" in b]
