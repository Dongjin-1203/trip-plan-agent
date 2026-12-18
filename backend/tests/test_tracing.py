"""Langfuse 추적. 모델·외부 API는 대역이고, trace는 이 PC 안의 수집기(tracekit.Collector)로만 보낸다.

확인하는 것: 키 없음·일부만 있음, 추적 서버 실패·지연, 추적 코드 예외, 스트리밍 중 오류, 동시에 들어온 질문,
한 질문의 모든 단계가 trace 하나에 묶임(버전·모델·session·토큰), 민감 값 차단."""
import json
import threading
import time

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
    assert cost["web_search_call"] == pytest.approx(0.01) and cost["total"] > 0.01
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


def test_web_search_outside_a_question_records_nothing(collector, monkeypatch):
    import place_info

    enable(monkeypatch, collector)
    fake_web_search(monkeypatch)
    place_info.lookup_places_info([{"name": "첨성대", "address": ADDRESS}])
    tracing.flush(5)
    assert collector.spans() == []


# ── 웹 검색 비용 계산 ─────────────────────────────────────────────────
def test_web_search_usage_and_cost():
    usage, cost, meta = tracing.web_search_usage("gpt-4o-mini-2024-07-18", input_tokens=10_000, cached_tokens=2_000, output_tokens=300, calls=1)
    assert usage == {"input": 8_000, "input_cached_tokens": 2_000, "output": 300, "web_search_call": 1}
    assert cost["web_search_call"] == pytest.approx(0.01)
    assert cost["input"] == pytest.approx(8_000 * 0.15 / 1e6)
    assert cost["input_cached_tokens"] == pytest.approx(2_000 * 0.075 / 1e6)
    assert cost["output"] == pytest.approx(300 * 0.60 / 1e6)
    assert cost["total"] == pytest.approx(sum(v for k, v in cost.items() if k != "total"))
    assert meta["web_search_fee_usd"] == pytest.approx(0.01)


def test_web_search_cost_for_unpriced_model_is_left_out():
    usage, cost, meta = tracing.web_search_usage("gpt-6-luna", 1000, 0, 10, 2)
    assert cost is None and usage["web_search_call"] == 2
    assert meta["web_search_fee_usd"] == pytest.approx(0.02) and "gpt-6-luna" in meta["unpriced"]
