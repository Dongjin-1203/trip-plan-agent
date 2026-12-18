"""Langfuse 추적. 질문 하나의 처리(모델 호출, 도구 호출)를 trace 하나로 묶어 보낸다.

지키는 것
- 키(LANGFUSE_PUBLIC_KEY, LANGFUSE_SECRET_KEY)가 둘 다 있을 때만 켠다. 하나라도 없거나 LANGFUSE_TRACING_ENABLED=false면
  아무것도 하지 않는다. 주소는 LANGFUSE_BASE_URL로만 받는다(직접 설치로 옮길 수 있게).
- 추적 코드의 예외는 여기서 삼킨다. 추적이 실패해도 사용자 응답은 그대로 나간다.
- 전송은 SDK의 백그라운드 스레드가 하고, 응답 직후의 전송 대기(flush)는 FLUSH_WAIT_SECONDS를 넘기지 않는다.
- 남기는 것은 질문, 장소명, 출처 URL, 조건·상태 이름, 숫자(토큰, 비용, 시간, 횟수), 웹 검색 모델의 응답 원문뿐이다.
  프롬프트 전문, 대화 모델의 답변 원문, 주소, 키, 헤더, 요청 본문은 넣지 않는다.
  - 이 앱이 만든 observation은 위 항목만 골라 넣는다(chatbot, place_info).
  - 그 밖의 observation(LangChain 자동 계측의 모델 호출)은 내보내기 직전에 입력을 지우고, 출력은 도구 이름과 글자 수로 줄인다.
  - 마지막으로 모든 문자열에서 비밀 값(키, DATABASE_URL, 인증 헤더), IP, 사용자 격리용 client id를 지운다.
  - 오류는 예외 종류 이름만 남긴다(원문에 키 일부나 내부 정보가 들어갈 수 있다).

trace 구조(유닛 = trace 1 + observation 수)
  travel_chat_turn (agent, 루트) ─┬─ ChatOpenAI (generation, 모델 호출마다 1)
                                  ├─ 도구 이름 (tool, 외부 조회마다 1)
                                  └─ get_places_info (generation, 장소 정보 조회마다 1: 웹 검색들의 원문·토큰·비용·검색 횟수를 합쳐 기록)
HTTP 요청 단위의 하위 단계(카카오 키워드 검색, 지오코딩, 장소별 웹 검색)는 따로 기록하지 않는다. 유닛만 늘고 도구 단계에서 결과와 시간이 보인다.

스트리밍 응답은 제너레이터가 next()마다 다른 스레드·문맥에서 돌 수 있다. 그래서 '현재 span'을 한 번 붙여 두지 않고,
next() 한 번을 실행하는 동안에만 루트 문맥을 붙였다 뗀다(traced_turn). 동시에 처리되는 질문끼리 섞이지 않는다.
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
from collections import OrderedDict
from contextlib import contextmanager
from typing import Any, Callable, Iterator

logger = logging.getLogger("travel_api")

FLUSH_WAIT_SECONDS = 2.0     # 응답 직후 전송을 기다리는 상한. 넘으면 기다리지 않고 SDK 백그라운드 전송에 맡긴다
EXPORT_TIMEOUT_SECONDS = 3   # 전송 요청 한 번(재시도 포함)의 상한. SDK의 timeout(정수 초)
APP_NAME = "travel-chatbot"

# 웹 검색 비용. 출처: https://developers.openai.com/api/docs/pricing (2026-12-18 확인)
# - 웹 검색 도구: $10.00 / 1k calls (+ 검색 내용 토큰은 모델 단가. gpt-4o-mini·gpt-4.1-mini는 호출당 8,000 입력 토큰 고정 블록)
# - 토큰 단가(1M 토큰당 USD): 입력, 캐시 입력, 출력
# 검색 내용 토큰(호출당 8,000)이 응답의 usage.input_tokens에 들어 있는지는 확인하지 못했다. 그래서 따로 더하지 않으며,
# usage에 없다면 그만큼 비용에서 빠진다. 표에 없는 모델은 토큰 비용을 계산하지 않는다(metadata에 검색 요금만 남긴다).
WEB_SEARCH_USD_PER_CALL = 10.00 / 1000
TOKEN_USD_PER_1M = {
    "gpt-4o-mini": (0.15, 0.075, 0.60),
    "gpt-4.1-mini": (0.40, 0.10, 1.60),
}
PRICE_SOURCE = "https://developers.openai.com/api/docs/pricing (2026-12-18)"

_lock = threading.Lock()
_state: dict[str, Any] = {"client": None, "key": None, "warned": None, "flush_thread": None}
_test_overrides: dict[str, Any] = {}


# ── 설정 ─────────────────────────────────────────────────────────────
def _env(name: str) -> str:
    return os.getenv(name, "").strip()


def settings() -> dict | None:
    """켤 수 있으면 설정 값을, 아니면 None. 키가 하나만 있으면 끄고 이름만 경고한다(값은 쓰지 않는다)."""
    if _env("LANGFUSE_TRACING_ENABLED").lower() in ("false", "0", "no"):
        return None
    public, secret = _env("LANGFUSE_PUBLIC_KEY"), _env("LANGFUSE_SECRET_KEY")
    if not (public and secret):
        if (public or secret) and _state["warned"] != "partial":
            _state["warned"] = "partial"
            logger.warning("LANGFUSE_PUBLIC_KEY와 LANGFUSE_SECRET_KEY 중 하나만 있어 추적을 끕니다.")
        return None
    return {"public_key": public, "secret_key": secret, "base_url": _env("LANGFUSE_BASE_URL") or None}


def enabled() -> bool:
    return settings() is not None


def app_version() -> str:
    """배포된 코드 버전. Cloud Build가 커밋 SHA를 APP_VERSION으로 넘긴다. 없으면 unknown."""
    return _env("APP_VERSION") or "unknown"


def client():
    """Langfuse 클라이언트. 꺼져 있거나 만들지 못하면 None."""
    conf = settings()
    if conf is None:
        return None
    key = (conf["public_key"], conf["secret_key"], conf["base_url"], id(_test_overrides.get("span_exporter")))
    with _lock:
        if _state["key"] == key:
            return _state["client"]
        _state["key"], _state["client"] = key, None
        try:
            _state["client"] = _build(conf)
        except Exception as e:  # 추적을 못 켜도 서비스는 계속한다
            logger.warning("langfuse init failed: %s", type(e).__name__)
        return _state["client"]


def _build(conf: dict):
    from langfuse import Langfuse
    from langfuse._client.attributes import LangfuseOtelSpanAttributes as A
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider

    release = app_version()
    environment = _env("LANGFUSE_TRACING_ENVIRONMENT") or None
    # 전역 TracerProvider를 바꾸지 않도록 전용 provider를 쓴다(다른 OpenTelemetry 계측과 섞이지 않는다).
    resource = Resource.create({k: v for k, v in {A.RELEASE: release, A.ENVIRONMENT: environment}.items() if v})
    return Langfuse(
        public_key=conf["public_key"],
        secret_key=conf["secret_key"],
        base_url=conf["base_url"],
        timeout=EXPORT_TIMEOUT_SECONDS,
        release=release,
        environment=environment,
        tracer_provider=TracerProvider(resource=resource),
        mask=_mask_data,
        mask_otel_spans=_mask_spans,
        span_exporter=_test_overrides.get("span_exporter"),
    )


def reset() -> None:
    """설정을 다시 읽게 한다(테스트용). 이전 클라이언트는 닫되, 전송 상한만큼만 기다린다."""
    with _lock:
        old = _state["client"]
        _state.update(client=None, key=None, warned=None, flush_thread=None)
    if old is not None:
        t = threading.Thread(target=_quiet, args=(old.shutdown,), daemon=True)
        t.start()
        t.join(EXPORT_TIMEOUT_SECONDS + 1)


def _quiet(fn: Callable, *args) -> None:
    try:
        fn(*args)
    except Exception as e:
        logger.warning("langfuse call failed: %s", type(e).__name__)


def flush(timeout: float = FLUSH_WAIT_SECONDS) -> bool:
    """쌓인 trace 전송을 최대 timeout초 기다린다. 다 보냈으면 True.
    Cloud Run은 응답이 끝나면 CPU를 줄이므로 응답 직후 부른다. 앞선 전송이 아직 진행 중이면 새로 시작하지 않고 그것을 기다린다."""
    c = _state["client"]
    if c is None:
        return True
    with _lock:
        t = _state["flush_thread"]
        if t is None or not t.is_alive():
            t = threading.Thread(target=_quiet, args=(c.flush,), daemon=True, name="langfuse-flush")
            _state["flush_thread"] = t
            t.start()
    t.join(timeout)
    if t.is_alive():
        logger.warning("langfuse flush timed out after %.1fs", timeout)
        return False
    return True


# ── 민감 값 가리기 ────────────────────────────────────────────────────
REDACTED = "[REDACTED]"
SECRET_ENVS = ("OPENAI_API_KEY", "KAKAO_REST_API_KEY", "DATABASE_URL", "LANGFUSE_SECRET_KEY", "LANGFUSE_PUBLIC_KEY")
_PATTERNS = [
    re.compile(r"\bsk-[A-Za-z0-9_\-*]{6,}"),                                # OpenAI 키(일부가 가려진 오류 문구 포함)
    re.compile(r"\b(?:Bearer|Basic|KakaoAK)\s+[A-Za-z0-9._~+/=\-]+", re.I),  # 인증 헤더 값
    re.compile(r"\b(?:postgres(?:ql)?|mysql|sqlite)(?:\+\w+)?://\S+", re.I),  # DB 접속 주소
    re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])"),              # IPv4
    re.compile(r"(?<![\w:])(?:[0-9A-Fa-f]{1,4}:){3,7}[0-9A-Fa-f]{1,4}(?![\w:])"),  # IPv6(축약 없는 형태)
]
_TOKEN = re.compile(r"[A-Za-z0-9:.\-]+")  # client id(영문·숫자·-)와 IP(숫자·.·:)를 덮는 토큰
_MAX_IDS = 5000
_app_spans: OrderedDict[str, None] = OrderedDict()  # 이 앱이 만든 observation의 span id. 나머지는 자동 계측으로 본다
_sensitive_ids: OrderedDict[str, None] = OrderedDict()


def register_sensitive(value: str | None) -> None:
    """trace에 나오면 안 되는 요청별 값(client id, 접속 IP)을 등록한다.
    가리기는 SDK 스레드에서도 돌아 요청 문맥을 못 보므로 최근 값을 기억해 둔다. 추적이 꺼져 있으면 기억하지 않는다."""
    if not value or len(value) < 7 or value == "unknown" or not enabled():
        return
    with _lock:
        _sensitive_ids[value] = None
        _sensitive_ids.move_to_end(value)
        while len(_sensitive_ids) > _MAX_IDS:
            _sensitive_ids.popitem(last=False)


def _mark_app(obs) -> None:
    try:
        span_id = obs.id
    except Exception:
        return
    with _lock:
        _app_spans[span_id] = None
        while len(_app_spans) > 20_000:
            _app_spans.popitem(last=False)


def redact_text(text: str) -> str:
    for v in (_env(n) for n in SECRET_ENVS):
        if len(v) >= 6 and v in text:
            text = text.replace(v, REDACTED)
    if _sensitive_ids:
        text = _TOKEN.sub(lambda m: REDACTED if m.group(0).strip(".:-") in _sensitive_ids or m.group(0) in _sensitive_ids else m.group(0), text)
    for p in _PATTERNS:
        text = p.sub(REDACTED, text)
    return text


def _redact(value: Any, depth: int = 0) -> Any:
    if isinstance(value, str):
        return redact_text(value)
    if depth > 30:
        return value
    if isinstance(value, dict):
        return {(redact_text(k) if isinstance(k, str) else k): _redact(v, depth + 1) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_redact(v, depth + 1) for v in value]
    return value


def _mask_data(*, data: Any, **kwargs) -> Any:
    """SDK가 input·output·metadata를 기록할 때 부른다. 실패하면 값 대신 고정 문구를 보낸다."""
    try:
        return _redact(data)
    except Exception:
        return REDACTED


def _mask_spans(*, params):
    """내보내기 직전의 마지막 거름망. 모든 문자열 속성(상태 메시지, 태그, 모델 이름 등)을 한 번 더 거른다.
    여기서 예외가 나면 SDK가 묶음 전체를 버리므로 span 하나라도 실패하면 그 span의 문자열 속성을 지운다."""
    from langfuse.types import MaskOtelSpansResult, OtelSpanPatch

    patches = {}
    for ident, span in params.spans.items():
        try:
            updates, deletes = {}, []
            if span.span_id not in _app_spans:
                updates, deletes = _auto_policy(span.attributes)
            for k, v in span.attributes.items():
                if k in updates or k in deletes:
                    continue
                if isinstance(v, str):
                    masked = redact_text(v)
                    if masked != v:
                        updates[k] = masked
                elif isinstance(v, (list, tuple)) and v and all(isinstance(x, str) for x in v):
                    masked = [redact_text(x) for x in v]
                    if masked != list(v):
                        updates[k] = masked
            if updates or deletes:
                patches[ident] = OtelSpanPatch(set_attributes=updates, delete_attributes=tuple(deletes))
        except Exception:
            patches[ident] = OtelSpanPatch(delete_attributes=tuple(k for k, v in span.attributes.items() if isinstance(v, str)))
    return MaskOtelSpansResult(span_patches=patches)


_KEEP_AUTO_META = ("ls_", "lc_", "is_langchain")  # 자동 계측 metadata 중 남길 것(모델 제공자·이름·종류, 버전)


def _auto_policy(attrs) -> tuple[dict, list]:
    """자동 계측 observation의 내보내기 규칙. 입력(프롬프트 전문)은 지우고, 출력(답변 원문)은 도구 호출 이름과 글자 수로 줄인다."""
    from langfuse._client.attributes import LangfuseOtelSpanAttributes as A

    deletes = [k for k in attrs if k == A.OBSERVATION_INPUT
               or (k.startswith(A.OBSERVATION_METADATA + ".") and not k[len(A.OBSERVATION_METADATA) + 1:].startswith(_KEEP_AUTO_META))]
    updates = {}
    if A.OBSERVATION_OUTPUT in attrs:
        updates[A.OBSERVATION_OUTPUT] = json.dumps(summarize_model_output(attrs[A.OBSERVATION_OUTPUT]))
    return updates, deletes


def summarize_model_output(raw) -> dict:
    """모델 응답을 {도구 호출 이름, 글자 수}로 줄인다. 해석하지 못하면 글자 수만 남긴다."""
    try:
        data = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        return {"text_chars": len(raw) if isinstance(raw, str) else 0}
    if isinstance(data, list):
        data = data[-1] if data else {}
    if not isinstance(data, dict):
        return {"text_chars": len(str(data))}
    calls = data.get("tool_calls") or []
    names = [c.get("name") or (c.get("function") or {}).get("name") for c in calls if isinstance(c, dict)]
    content = data.get("content")
    return {"tool_calls": [n for n in names if isinstance(n, str)], "text_chars": len(content) if isinstance(content, str) else 0}


def error_text(e: BaseException) -> str:
    """오류를 trace에 남길 문구: 예외 종류 이름만."""
    return type(e).__name__


# ── observation ───────────────────────────────────────────────────────
def _active_parent() -> bool:
    """지금 문맥에 진행 중인 질문(trace)이 있는지. 질문 밖(스크립트 등)에서 부른 조회는 따로 trace를 만들지 않는다."""
    from opentelemetry import trace as otel_trace

    return otel_trace.get_current_span().get_span_context().is_valid


class Observation:
    """시작한 observation 하나. 추적이 꺼져 있거나 시작에 실패하면 모든 메서드가 아무 일도 하지 않는다."""

    def __init__(self, obs=None):
        self._obs = obs
        self._ended = False

    def __bool__(self) -> bool:
        return self._obs is not None

    @contextmanager
    def active(self) -> Iterator[None]:
        """이 블록 안에서 만든 observation이 이것의 자식이 되게 한다. 예외는 기록하지 않고 그대로 올려 보낸다."""
        token = None
        if self._obs is not None:
            try:
                from opentelemetry import context as otel_context
                from opentelemetry import trace as otel_trace

                token = otel_context.attach(otel_trace.set_span_in_context(self._obs._otel_span))
            except Exception:
                token = None
        try:
            yield
        finally:
            if token is not None:
                _detach(token)

    def update(self, **kw) -> None:
        if self._obs is not None:
            _quiet(lambda: self._obs.update(**kw))

    def end(self, *, output: Any = None, error: BaseException | None = None, **kw) -> None:
        if self._obs is None or self._ended:
            return
        self._ended = True
        if error is not None:
            kw.update(level="ERROR", status_message=error_text(error))
        if output is not None:
            kw["output"] = output

        def _end():
            if kw:
                self._obs.update(**kw)
            self._obs.end()

        _quiet(_end)


def _detach(token) -> None:
    try:
        from opentelemetry import context as otel_context

        otel_context.detach(token)
    except Exception:
        pass


def start(name: str, *, as_type: str = "span", input: Any = None, metadata: Any = None, model: str | None = None) -> Observation:
    """진행 중인 질문 아래에 observation을 시작한다. 질문 밖이거나 꺼져 있으면 빈 Observation."""
    c = client()
    if c is None:
        return Observation()
    try:
        if not _active_parent():
            return Observation()
        kw = {"name": name, "as_type": as_type, "input": input, "metadata": metadata}
        if model:
            kw["model"] = model
        obs = c.start_observation(**kw)
        _mark_app(obs)
        return Observation(obs)
    except Exception as e:
        logger.warning("langfuse observation failed: %s", type(e).__name__)
        return Observation()


@contextmanager
def span(name: str, *, as_type: str = "span", input: Any = None, model: str | None = None) -> Iterator[Observation]:
    """블록 하나를 observation으로 감싼다. 블록 안의 예외는 종류만 기록하고 그대로 올려 보낸다."""
    obs = start(name, as_type=as_type, input=input, model=model)
    try:
        with obs.active():
            yield obs
    except BaseException as e:
        obs.end(error=e)
        raise
    else:
        obs.end()


def langchain_callbacks() -> list:
    """ChatOpenAI에 넣을 콜백. 모델 호출마다 generation(모델 이름, 입력·출력, 토큰)이 현재 trace 아래에 남는다."""
    c = client()
    if c is None:
        return []
    try:
        return [_callback_handler_class()(public_key=c._resources.public_key)]
    except Exception as e:
        logger.warning("langfuse callback init failed: %s", type(e).__name__)
        return []


_handler_cls = None


def _callback_handler_class():
    global _handler_cls
    if _handler_cls is None:
        from langfuse.langchain import CallbackHandler

        class SafeCallbackHandler(CallbackHandler):
            """오류 원문 대신 예외 종류만 남긴다(OpenAI 인증 오류 문구에는 키 일부가 들어 있다)."""

            def _get_error_level_and_status_message(self, error):
                level, _ = super()._get_error_level_and_status_message(error)
                return level, type(error).__name__

        _handler_cls = SafeCallbackHandler
    return _handler_cls


# ── 질문 하나 = trace 하나 ─────────────────────────────────────────────
def traced_turn(
    events: Iterator[dict],
    *,
    name: str,
    input: Any,
    session_id: str | None = None,
    tags: list[str] | None = None,
    metadata: dict[str, str] | None = None,
    summarize: Callable[[dict | None], Any] = lambda final: final,
) -> Iterator[dict]:
    """이벤트 제너레이터를 감싸 질문 하나를 trace 하나로 기록한다. 추적이 꺼져 있거나 시작에 실패하면 그대로 흘려보낸다.
    events: 아직 시작하지 않은 제너레이터. 결과(final 이벤트)를 summarize로 줄여 루트 output에 남긴다."""
    turn = _start_turn(name=name, input=input, session_id=session_id, tags=tags, metadata=metadata)
    if turn is None:
        yield from events
        return
    root, ctx = turn
    final = None
    try:
        while True:
            token = _attach(ctx)
            try:
                ev = next(events)
            except StopIteration:
                break
            finally:
                _detach(token)
            if isinstance(ev, dict) and ev.get("type") == "final":
                final = ev
            yield ev
    except GeneratorExit:  # 사용자가 연결을 끊었다. 남은 처리를 닫고 중단으로 기록한다
        events.close()
        root.end(level="WARNING", status_message="cancelled")
        raise
    except BaseException as e:
        root.end(error=e)
        raise
    output = None
    try:
        output = summarize(final)
    except Exception:
        pass
    root.end(output=output)


def _attach(ctx):
    try:
        from opentelemetry import context as otel_context

        return otel_context.attach(ctx)
    except Exception:
        return None


def _start_turn(*, name, input, session_id, tags, metadata):
    """루트 observation을 시작하고, 이후 단계에 붙일 문맥(루트 span + trace 속성)을 돌려준다. 실패하면 None."""
    c = client()
    if c is None:
        return None
    try:
        from langfuse import propagate_attributes
        from opentelemetry import context as otel_context
        from opentelemetry import trace as otel_trace

        meta = {"app": APP_NAME, "app_version": app_version(), **(metadata or {})}
        meta = {k: str(v)[:200] for k, v in meta.items() if v is not None}
        # 바깥 문맥(다른 질문의 span)과 이어지지 않도록 빈 문맥에서 시작한다.
        token = otel_context.attach(otel_context.Context())
        try:
            with propagate_attributes(session_id=session_id, tags=tags, metadata=meta, version=app_version(), trace_name=name):
                obs = c.start_observation(name=name, as_type="agent", input=input)
                _mark_app(obs)
                ctx = otel_trace.set_span_in_context(obs._otel_span, otel_context.get_current())
        finally:
            otel_context.detach(token)
        return Observation(obs), ctx
    except Exception as e:
        logger.warning("langfuse trace start failed: %s", type(e).__name__)
        return None


# ── 웹 검색 비용 ──────────────────────────────────────────────────────
def _price(model: str | None):
    m = (model or "").lower()
    for name in sorted(TOKEN_USD_PER_1M, key=len, reverse=True):
        if m == name or m.startswith(name + "-"):
            return TOKEN_USD_PER_1M[name]
    return None


def web_search_usage(model: str | None, input_tokens: int, cached_tokens: int, output_tokens: int, calls: int) -> tuple[dict, dict | None, dict]:
    """웹 검색 generation에 넣을 (usage_details, cost_details, metadata).
    Langfuse는 받은 비용을 자동 계산보다 우선한다. 그래서 단가표에 있는 모델은 토큰 비용과 검색 요금을 함께 넣고,
    없는 모델은 비용을 넣지 않는다(자동 계산이 가능하면 그대로 두려고). 검색 요금은 metadata에 남긴다."""
    cached = max(0, min(cached_tokens or 0, input_tokens or 0))
    usage = {
        "input": max(0, (input_tokens or 0) - cached),
        "input_cached_tokens": cached,
        "output": max(0, output_tokens or 0),
        "web_search_call": max(0, calls or 0),
    }
    fee = round(usage["web_search_call"] * WEB_SEARCH_USD_PER_CALL, 6)
    meta = {"web_search_fee_usd": fee, "price_source": PRICE_SOURCE,
            "unpriced": "search content tokens (8,000/call) unless included in usage.input_tokens"}
    price = _price(model)
    if price is None:
        meta["unpriced"] = f"token cost for model {model!r} (no verified price in code)"
        return usage, None, meta
    p_in, p_cached, p_out = price
    cost = {
        "input": usage["input"] * p_in / 1e6,
        "input_cached_tokens": cached * p_cached / 1e6,
        "output": usage["output"] * p_out / 1e6,
        "web_search_call": fee,
    }
    cost["total"] = sum(cost.values())
    return usage, cost, meta


def record_web_search(model: str | None, places: list[dict]) -> None:
    """장소 정보 조회 한 번(get_places_info)의 장소별 웹 검색을 지금 observation(generation)에 합쳐 기록한다.
    places: [{place, cached, calls, searched, drop, input_tokens, cached_tokens, output_tokens, text, sources, model}]
    observation을 따로 만들지 않으므로 유닛이 늘지 않는다. 장소별 모델 응답 원문은 출력에, 검색 횟수·토큰은 metadata에 남긴다."""
    c = _state["client"]
    if c is None or not places:
        return
    try:
        if not _active_parent():
            return
        searched = [p for p in places if p.get("calls") is not None]
        model = next((p["model"] for p in searched if p.get("model")), model)
        usage, cost, meta = web_search_usage(
            model,
            sum(p.get("input_tokens") or 0 for p in searched),
            sum(p.get("cached_tokens") or 0 for p in searched),
            sum(p.get("output_tokens") or 0 for p in searched),
            sum(p.get("calls") or 0 for p in searched),
        )
        meta["places"] = [{k: p.get(k) for k in ("place", "status", "cached", "calls", "searched", "drop", "input_tokens", "output_tokens")} for p in places]
        output = [{"place": p.get("place"), "drop": p.get("drop"), "sources": p.get("sources") or [], "text": p.get("text")}
                  for p in searched]
        kw = {"model": model, "usage_details": usage, "metadata": meta, "output": output}
        if cost is not None:
            kw["cost_details"] = cost
        c.update_current_generation(**kw)
    except Exception as e:
        logger.warning("langfuse web search record failed: %s", type(e).__name__)
