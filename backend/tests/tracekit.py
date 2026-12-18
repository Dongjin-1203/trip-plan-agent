"""추적 테스트 도구. 외부로 보내지 않는 수집기(이 PC의 127.0.0.1에서만 받는 OTLP 서버)와 콜백을 부르는 가짜 모델.

수집기는 Langfuse SDK가 실제로 보내는 HTTP 본문(gzip + protobuf)을 그대로 받아 저장한다.
그래서 테스트는 SDK가 내보내는 데이터 자체를 검사한다(가리기·거르기가 모두 끝난 뒤의 값)."""
import gzip
import json
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessageChunk
from langchain_core.outputs import ChatGenerationChunk
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest, ExportTraceServiceResponse

import tracing


class Collector:
    """mode: ok(200) | fail(500) | reject(401) | slow(delay초 뒤 200)."""

    def __init__(self, mode: str = "ok", delay: float = 0.0):
        self.mode, self.delay = mode, delay
        self.bodies: list[bytes] = []
        self.hits = 0
        self.paths: list[str] = []  # 받은 요청 경로(OTLP 말고 다른 경로, 예: 미디어 업로드가 오는지 본다)
        collector = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                collector.hits += 1
                collector.paths.append(self.path)
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                if self.headers.get("Content-Encoding") == "gzip":
                    raw = gzip.decompress(raw)
                if collector.mode == "slow":
                    time.sleep(collector.delay)
                code = {"fail": 500, "reject": 401}.get(collector.mode, 200)
                if code == 200:
                    collector.bodies.append(raw)
                body = ExportTraceServiceResponse().SerializeToString() if code == 200 else b"{}"
                try:
                    self.send_response(code)
                    self.send_header("Content-Type", "application/x-protobuf")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                except OSError:
                    pass

            def log_message(self, *a):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def raw(self) -> bytes:
        return b"\n".join(self.bodies)

    def spans(self) -> list[dict]:
        out = []
        for body in self.bodies:
            req = ExportTraceServiceRequest.FromString(body)
            for rs in req.resource_spans:
                resource = {a.key: _value(a.value) for a in rs.resource.attributes}
                for ss in rs.scope_spans:
                    scope = {"name": ss.scope.name, "version": ss.scope.version, "schema_url": ss.schema_url,
                             "attrs": {a.key: _value(a.value) for a in ss.scope.attributes}}
                    for sp in ss.spans:
                        out.append({
                            "trace_id": sp.trace_id.hex(), "span_id": sp.span_id.hex(), "parent": sp.parent_span_id.hex(),
                            "name": sp.name, "attrs": {a.key: _value(a.value) for a in sp.attributes},
                            "status": sp.status.message, "events": [e.name for e in sp.events], "resource": resource,
                            "scope": scope,
                        })
        return out


def _value(v):
    kind = v.WhichOneof("value")
    if kind == "array_value":
        return [_value(x) for x in v.array_value.values]
    return getattr(v, kind) if kind else None


def enable(monkeypatch, collector: Collector) -> str:
    """수집기로 보내도록 추적을 켠다. 공개 키는 테스트마다 새로 만든다(SDK가 공개 키별로 클라이언트를 하나만 만든다)."""
    pk = f"pk-lf-test-{uuid.uuid4().hex[:12]}"
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", pk)
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-lf-test-not-a-real-secret")
    monkeypatch.setenv("LANGFUSE_BASE_URL", collector.url)
    monkeypatch.setenv("APP_VERSION", "abc1234")
    tracing.reset()
    assert tracing.warm_up(10)  # 운영에서는 앱 시작(lifespan) 때 만든다
    return pk


def kind(span: dict) -> str:
    return span["attrs"].get("langfuse.observation.type", "")


def units(spans: list[dict]) -> int:
    """Langfuse 유닛: trace 1개 + observation(span) 1개마다 1."""
    return len({s["trace_id"] for s in spans}) + len(spans)


class ScriptedChat(BaseChatModel):
    """script의 항목 하나가 모델 응답 하나다. 문자열이면 글, 목록이면 도구 호출들, 예외면 스트리밍 도중 오류.
    BaseChatModel을 상속해 실제 ChatOpenAI처럼 LangChain 콜백(Langfuse CallbackHandler)이 불린다."""

    model_name: str = "gpt-4o-mini"
    script: list = []

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools, **kw):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kw):
        raise NotImplementedError

    def _stream(self, messages, stop=None, run_manager=None, **kw):
        reply = ScriptedChat.script.pop(0)
        usage = {"input_tokens": 1000, "output_tokens": 50, "total_tokens": 1050}
        if isinstance(reply, BaseException):
            yield ChatGenerationChunk(message=AIMessageChunk(content="중간까지 "))
            raise reply
        if isinstance(reply, str):
            for piece in (reply[: len(reply) // 2], reply[len(reply) // 2:]):
                yield ChatGenerationChunk(message=AIMessageChunk(content=piece))
            yield ChatGenerationChunk(message=AIMessageChunk(content="", usage_metadata=usage))
            return
        chunks = [{"name": n, "args": json.dumps(a, ensure_ascii=False), "id": f"call-{uuid.uuid4().hex[:6]}", "index": i}
                  for i, (n, a) in enumerate(reply)]
        yield ChatGenerationChunk(message=AIMessageChunk(content="", tool_call_chunks=chunks, usage_metadata=usage))


def fake_chat_openai(**kw):
    """chatbot.ChatOpenAI 자리에 넣는다. 콜백과 모델 이름만 받는다."""
    return ScriptedChat(model_name=kw.get("model") or "gpt-4o-mini", callbacks=kw.get("callbacks"))


WEB_TEXT = "```json\n{\"found\": true, \"weekly_hours\": {\"sat\": \"09:00-22:00\"}, \"closed_note\": null, \"notes\": \"WEBRAW 입장 마감 21:30\"}\n```\n출처: example"


def fake_web_search(monkeypatch, text: str = WEB_TEXT, input_tokens: int = 9_000, output_tokens: int = 300,
                    usage_plan: list[bool] | None = None) -> dict:
    """place_info의 OpenAI 웹 검색을 네트워크 없이 흉내 낸다(실제 SDK + HTTP 대역). 응답은 tests/fixtures의 구조에 사용량을 더한 것.
    usage_plan: 요청 순서대로 응답에 usage를 넣을지(False면 usage 없음). 없으면 모든 응답에 넣는다.
    반환 state["bodies"]: SDK가 보낸 요청 본문(프롬프트가 들어 있다). 추적에 이 값이 들어가면 안 된다."""
    import httpx
    import openai

    import place_info

    base = json.loads((__import__("pathlib").Path(__file__).parent / "fixtures" / "web_search_with_citation.json").read_text(encoding="utf-8"))
    base["output"][1]["content"][0]["text"] = text
    base["model"] = "gpt-4o-mini-2024-07-18"
    base["usage"] = {"input_tokens": input_tokens, "input_tokens_details": {"cached_tokens": 0},
                     "output_tokens": output_tokens, "output_tokens_details": {"reasoning_tokens": 0}, "total_tokens": input_tokens + output_tokens}
    state = {"bodies": []}
    lock = __import__("threading").Lock()

    def handler(request):
        with lock:
            n = len(state["bodies"])
            state["bodies"].append(request.content.decode())
        body = base if usage_plan is None or usage_plan[n] else {k: v for k, v in base.items() if k != "usage"}
        return httpx.Response(200, json=body)

    http = httpx.Client(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(place_info, "OpenAI", lambda **kw: openai.OpenAI(**{**kw, "api_key": "test"}, http_client=http))
    monkeypatch.setattr(place_info, "_cache_get", None)
    monkeypatch.setattr(place_info, "_cache_put", None)
    return state
