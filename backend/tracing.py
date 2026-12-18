"""Langfuse 추적. 질문 하나의 처리(모델 호출, 도구 호출)를 trace 하나로 묶어 보낸다.

지키는 것
- 키(LANGFUSE_PUBLIC_KEY, LANGFUSE_SECRET_KEY)가 둘 다 있을 때만 켠다. 하나라도 없거나 LANGFUSE_TRACING_ENABLED=false면
  아무것도 하지 않는다. 주소는 LANGFUSE_BASE_URL로만 받는다(직접 설치로 옮길 수 있게).
- 추적 코드의 예외는 여기서 삼킨다. 추적이 실패해도 사용자 응답은 그대로 나간다.
- 전송은 SDK의 백그라운드 스레드가 한다. 채팅은 final 이벤트를 보낸 뒤 응답을 닫기 전에 전송을 기다리며(flush),
  기다림은 FLUSH_WAIT_SECONDS를 넘기지 않는다. 클라이언트 생성은 요청 밖(앱 시작)에서, 종료 대기는 SHUTDOWN_WAIT_SECONDS까지.
- 질문 루트를 만든 trace만 보낸다. 실제 전송 직전에 span 전체(속성·리소스·이벤트·상태·이름)를 다시 거른다(SafeSpanExporter).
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

import atexit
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
_state: dict[str, Any] = {"client": None, "key": None, "ready": False, "init_thread": None, "warned": None, "flush_thread": None}
_test_overrides: dict[str, Any] = {}
INIT_WAIT_SECONDS = 5.0      # 시작할 때(lifespan) 클라이언트 생성을 기다리는 상한. 요청 처리 중에는 기다리지 않는다
SHUTDOWN_WAIT_SECONDS = 3.0  # 프로세스 종료 때 남은 전송을 기다리는 상한(Cloud Run은 SIGTERM 뒤 10초 안에 끝내야 한다)


# ── 설정 ─────────────────────────────────────────────────────────────
def _env(name: str) -> str:
    return os.getenv(name, "").strip()


def _warn_once(tag: str, message: str) -> None:
    if _state["warned"] != tag:
        _state["warned"] = tag
        logger.warning(message)


def settings() -> dict | None:
    """켤 수 있으면 설정 값을, 아니면 None. 값이 빠지면 끄고 이름만 경고한다(값은 쓰지 않는다).
    주소는 LANGFUSE_BASE_URL로만 받는다. 비어 있으면 SDK가 예전 LANGFUSE_HOST나 기본 주소(EU)로 보내므로 켜지 않는다."""
    if _env("LANGFUSE_TRACING_ENABLED").lower() in ("false", "0", "no"):
        return None
    public, secret, base_url = _env("LANGFUSE_PUBLIC_KEY"), _env("LANGFUSE_SECRET_KEY"), _env("LANGFUSE_BASE_URL")
    if not (public and secret):
        if public or secret:
            _warn_once("partial", "LANGFUSE_PUBLIC_KEY와 LANGFUSE_SECRET_KEY 중 하나만 있어 추적을 끕니다.")
        return None
    if not base_url:
        _warn_once("no_url", "LANGFUSE_BASE_URL이 없어 추적을 끕니다.")
        return None
    return {"public_key": public, "secret_key": secret, "base_url": base_url.rstrip("/")}


def enabled() -> bool:
    return settings() is not None


def app_version() -> str:
    """배포된 코드 버전. Cloud Build가 커밋 SHA를 APP_VERSION으로 넘긴다. 없으면 unknown."""
    return _env("APP_VERSION") or "unknown"


def client():
    """Langfuse 클라이언트. 꺼져 있거나, 아직 만드는 중이거나, 만들지 못하면 None. 요청 처리 중에 기다리지 않는다:
    만들기는 별도 스레드에서 하고(시작할 때 warm_up), 그 사이의 질문은 추적 없이 처리한다."""
    try:
        conf = settings()
        if conf is None:
            return None
        key = (conf["public_key"], conf["secret_key"], conf["base_url"], id(_test_overrides.get("span_exporter")))
        if _state["key"] == key and _state["ready"]:
            return _state["client"]
        with _lock:
            if _state["key"] != key:
                _state.update(key=key, client=None, ready=False)
                t = threading.Thread(target=_build_into, args=(conf, key), daemon=True, name="langfuse-init")
                _state["init_thread"] = t
                t.start()
        return _state["client"] if _state["key"] == key and _state["ready"] else None
    except Exception as e:
        logger.warning("langfuse client failed: %s", type(e).__name__)
        return None


def warm_up(timeout: float = INIT_WAIT_SECONDS) -> bool:
    """클라이언트 만들기를 시작하고 최대 timeout초 기다린다. 앱 시작(lifespan)과 테스트에서 부른다. 준비되면 True."""
    client()
    t = _state["init_thread"]
    if t is not None:
        t.join(timeout)
    return client() is not None


def _build_into(conf: dict, key) -> None:
    c = None
    try:
        c = _build(conf)
    except Exception as e:  # 추적을 못 켜도 서비스는 계속한다
        logger.warning("langfuse init failed: %s", type(e).__name__)
    with _lock:
        if _state["key"] == key:
            _state.update(client=c, ready=True)
            return
    if c is not None:  # 그 사이 설정이 바뀌었다
        threading.Thread(target=_quiet, args=(c.shutdown,), daemon=True).start()


def _build(conf: dict):
    from langfuse import Langfuse
    from langfuse._client.attributes import LangfuseOtelSpanAttributes as A
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider

    # 미디어 업로드를 끈다. 켜져 있으면 SDK가 가리기 전에 data URI(base64)를 찾아 OTLP와 다른 경로로 올린다.
    # SDK는 생성자에서 이 값을 읽는다(5.3.0 MediaManager, LangfuseResourceManager).
    os.environ["LANGFUSE_MEDIA_UPLOAD_ENABLED"] = "false"
    release = app_version()
    environment = _env("LANGFUSE_TRACING_ENVIRONMENT") or None
    # 전역 TracerProvider를 바꾸지 않도록 전용 provider를 쓴다. 리소스는 Resource.create가 아니라 직접 만들어
    # 기본 속성(service.*, telemetry.*)과 OTEL_RESOURCE_ATTRIBUTES 환경변수가 섞이지 않게 한다.
    # 종료 처리(atexit)는 SDK·OTel 것 대신 상한 있는 shutdown()을 쓴다.
    resource = Resource({k: v for k, v in {A.RELEASE: release, A.ENVIRONMENT: environment}.items() if v})
    provider = TracerProvider(resource=resource, shutdown_on_exit=False)
    inner = _test_overrides.get("span_exporter") or _otlp_exporter(conf)
    c = Langfuse(
        public_key=conf["public_key"],
        secret_key=conf["secret_key"],
        base_url=conf["base_url"],
        timeout=EXPORT_TIMEOUT_SECONDS,
        release=release,
        environment=environment,
        tracer_provider=provider,
        mask=_mask_data,
        mask_otel_spans=_mask_spans,
        span_exporter=SafeSpanExporter(inner, public_key=conf["public_key"]),
    )
    _quiet(lambda: atexit.unregister(c._resources.shutdown))
    _register_atexit()
    return c


def _otlp_exporter(conf: dict):
    """SDK가 기본으로 만드는 것과 같은 OTLP 내보내기(langfuse 5.3.0 span_processor.py). 감싸기 위해 직접 만든다."""
    import base64

    from langfuse._version import __version__ as langfuse_version
    from opentelemetry.exporter.otlp.proto.http import Compression
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

    auth = base64.b64encode(f"{conf['public_key']}:{conf['secret_key']}".encode()).decode("ascii")
    return OTLPSpanExporter(
        endpoint=f"{conf['base_url']}/api/public/otel/v1/traces",
        headers={
            "Authorization": f"Basic {auth}",
            "x-langfuse-sdk-name": "python",
            "x-langfuse-sdk-version": langfuse_version,
            "x-langfuse-public-key": conf["public_key"],
            "x-langfuse-ingestion-version": "4",
        },
        timeout=EXPORT_TIMEOUT_SECONDS,
        compression=Compression.Gzip,
    )


_atexit_registered = False


def _register_atexit() -> None:
    global _atexit_registered
    if not _atexit_registered:
        _atexit_registered = True
        atexit.register(shutdown)


def shutdown(timeout: float = SHUTDOWN_WAIT_SECONDS) -> bool:
    """남은 trace를 보내고 닫는다. 최대 timeout초만 기다린다(넘으면 남은 것은 버린다). 앱 종료와 atexit에서 부른다."""
    with _lock:
        c = _state["client"]
        _state.update(client=None, key=None, ready=False, init_thread=None, flush_thread=None)
    if c is None:
        return True
    t = threading.Thread(target=_quiet, args=(c.shutdown,), daemon=True, name="langfuse-shutdown")
    t.start()
    t.join(timeout)
    if t.is_alive():
        logger.warning("langfuse shutdown timed out after %.1fs", timeout)
        return False
    return True


def reset() -> None:
    """설정을 다시 읽게 한다(테스트용). 이전 클라이언트는 닫되, 전송 상한만큼만 기다린다."""
    shutdown(EXPORT_TIMEOUT_SECONDS + 1)
    with _lock:
        _state["warned"] = None


def _quiet(fn: Callable, *args) -> None:
    try:
        fn(*args)
    except Exception as e:
        logger.warning("langfuse call failed: %s", type(e).__name__)


def flush(timeout: float = FLUSH_WAIT_SECONDS) -> bool:
    """쌓인 trace 전송을 최대 timeout초 기다린다. 다 보냈으면 True. 예외를 내지 않는다.
    채팅 응답은 final 이벤트를 보낸 뒤, 응답을 닫기 전에 이것을 부른다(요청이 열려 있어 Cloud Run이 CPU를 준다).
    앞선 전송이 아직 진행 중이면 새로 시작하지 않고 그것을 기다린다."""
    try:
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
    except Exception as e:
        logger.warning("langfuse flush failed: %s", type(e).__name__)
        return False


# ── 민감 값 가리기 ────────────────────────────────────────────────────
# 문자열 패턴으로 찾을 수 있는 것만 가린다. 사용자가 질문에 쓴 이름, 형식이 없는 비밀번호, 패턴에 맞지 않는 주소처럼
# 형태로 알아볼 수 없는 개인 정보는 질문과 웹 검색 원문에 남을 수 있다(infra/setup-gcp.md에 적었다).
REDACTED = "[REDACTED]"
SECRET_ENVS = ("OPENAI_API_KEY", "KAKAO_REST_API_KEY", "DATABASE_URL", "LANGFUSE_SECRET_KEY", "LANGFUSE_PUBLIC_KEY")
_PATTERNS = [
    re.compile(r"\b(?:sk|pk)-[A-Za-z0-9_\-*]{6,}"),                          # OpenAI·Langfuse 키(일부가 가려진 오류 문구 포함)
    re.compile(r"\b(?:AIza[0-9A-Za-z_\-]{20,}|gh[pousr]_[A-Za-z0-9]{20,}|xox[abprs]-[A-Za-z0-9\-]{10,}|AKIA[0-9A-Z]{16})"),  # 그 밖의 키 형식
    re.compile(r"\beyJ[A-Za-z0-9_\-]{5,}\.[A-Za-z0-9_\-]{5,}\.[A-Za-z0-9_\-]{5,}"),  # JWT
    re.compile(r"\b(?:Bearer|Basic|KakaoAK|Token)\s+[A-Za-z0-9._~+/=\-]+", re.I),  # 인증 헤더 값
    re.compile(r"(?i)\b(?:api[_-]?key|access[_-]?token|refresh[_-]?token|token|secret|password|passwd|pwd|authorization|cookie|x-[a-z-]*key)"
               r"\b(\"?\s*[:=]\s*\"?)[^\s\"',;&]+"),                          # key=value, "key": "value"
    re.compile(r"\b(?:postgres(?:ql)?|mysql|sqlite|redis|mongodb(?:\+srv)?)(?:\+\w+)?://\S+", re.I),  # DB 접속 주소
    re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b"),     # 이메일
    re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])"),              # IPv4
    re.compile(r"(?<!\d)(?:\+82[-.\s]?|0)(?:1[016789]|2|[3-6][1-5]|70|50\d?)[-.\s)]?\d{3,4}[-.\s]?\d{4}(?!\d)"),  # 국내 전화번호
    re.compile(r"(?<!\d)1[5-9]\d{2}-\d{4}(?!\d)"),                           # 대표번호(1588-0000)
    # 도로명·지번 주소의 번지 부분(예: 첨성로 140-25, 인왕동 839-1). 숙박·인원·시각을 뜻하는 숫자는 제외한다.
    re.compile(r"[가-힣]+(?:로|길)\s?\d{1,4}(?:번?길\s?\d{1,4})?(?:-\d{1,4})?(?![\d박일명시분층호])"),
    re.compile(r"[가-힣]+(?:동|리|가)\s?(?:산\s?)?\d{1,5}-\d{1,5}(?!\d)"),
]
_IPV6_CANDIDATE = re.compile(r"(?<![\w:])[0-9A-Fa-f:]*:[0-9A-Fa-f:]*:[0-9A-Fa-f:.]*(?![\w:])")
_TOKEN = re.compile(r"[A-Za-z0-9:.\-]+")  # client id(영문·숫자·-)와 IP(숫자·.·:)를 덮는 토큰
_LONG_SECRET = re.compile(r"(?<![A-Za-z0-9_\-])[A-Za-z0-9_\-]{32,}(?![A-Za-z0-9_\-])")
_MAX_IDS = 5000
_app_spans: OrderedDict[str, None] = OrderedDict()   # 이 앱이 만든 observation의 span id. 나머지는 자동 계측으로 본다
_turn_traces: OrderedDict[str, None] = OrderedDict()  # 질문 루트를 만든 trace id. 이 밖의 span은 내보내지 않는다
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


def _remember(store: OrderedDict, value: str, limit: int = 20_000) -> None:
    with _lock:
        store[value] = None
        while len(store) > limit:
            store.popitem(last=False)


def _mark_app(obs) -> None:
    try:
        _remember(_app_spans, obs.id)
    except Exception:
        pass


def _ipv6(m: re.Match) -> str:
    import ipaddress

    text = m.group(0)
    try:
        ipaddress.IPv6Address(text.split("%")[0])
    except ValueError:
        return text
    return REDACTED


def _long_secret(m: re.Match) -> str:
    """32자 이상이고 영문 대·소문자와 숫자가 섞인 토큰(키·토큰 형태)만 가린다. URL 경로의 긴 슬러그는 대개 소문자뿐이라 남는다."""
    t = m.group(0)
    if re.search(r"[a-z]", t) and re.search(r"[A-Z]", t) and re.search(r"\d", t):
        return REDACTED
    return t


def redact_text(text: str) -> str:
    for v in (_env(n) for n in SECRET_ENVS):
        if len(v) >= 6 and v in text:
            text = text.replace(v, REDACTED)
    if _sensitive_ids:
        text = _TOKEN.sub(lambda m: REDACTED if m.group(0).strip(".:-") in _sensitive_ids or m.group(0) in _sensitive_ids else m.group(0), text)
    for p in _PATTERNS:
        text = p.sub(lambda m: (m.group(0)[: m.start(1) - m.start(0)] + m.group(1) + REDACTED) if p.groups else REDACTED, text)
    text = _IPV6_CANDIDATE.sub(_ipv6, text)
    return _LONG_SECRET.sub(_long_secret, text)


def _redact(value: Any, depth: int = 0) -> Any:
    if isinstance(value, str):
        return redact_text(value)
    if depth > 30:
        return REDACTED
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
    """SDK의 내보내기 단계 거름망. 자동 계측 observation에 허용 목록을 적용하고 모든 문자열 속성을 한 번 더 거른다.
    여기서 예외가 나면 SDK가 묶음 전체를 버리므로 span 하나라도 실패하면 그 span의 문자열 속성을 지운다.
    속성 밖의 것(리소스, 이벤트, 링크, 상태, 이름)은 SafeSpanExporter가 마지막에 거른다."""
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
                masked = _redact_attr(v)
                if masked != v:
                    updates[k] = masked
            if updates or deletes:
                patches[ident] = OtelSpanPatch(set_attributes=updates, delete_attributes=tuple(deletes))
        except Exception:
            patches[ident] = OtelSpanPatch(delete_attributes=tuple(k for k, v in span.attributes.items() if isinstance(v, str)))
    return MaskOtelSpansResult(span_patches=patches)


def _redact_attr(v):
    if isinstance(v, str):
        return redact_text(v)
    if isinstance(v, (list, tuple)) and v and all(isinstance(x, str) for x in v):
        return [redact_text(x) for x in v]
    return v


# 자동 계측(LangChain) observation의 metadata 중 남길 키. 모델 제공자·이름·종류와 생성 설정 숫자뿐이다.
_KEEP_AUTO_META = frozenset({"ls_provider", "ls_model_name", "ls_model_type", "ls_temperature", "ls_max_tokens"})


def _auto_policy(attrs) -> tuple[dict, list]:
    """자동 계측 observation의 내보내기 규칙. 입력(프롬프트 전문)은 지우고, 출력(답변 원문)은 도구 호출 이름과 글자 수로 줄인다.
    metadata는 허용 키만 남기고, 모델 설정은 숫자·참거짓 값만 남긴다."""
    from langfuse._client.attributes import LangfuseOtelSpanAttributes as A

    meta_prefix = A.OBSERVATION_METADATA + "."
    deletes = [k for k in attrs if k == A.OBSERVATION_INPUT or k == A.OBSERVATION_METADATA
               or (k.startswith(meta_prefix) and k[len(meta_prefix):] not in _KEEP_AUTO_META)]
    updates = {}
    if A.OBSERVATION_OUTPUT in attrs:
        updates[A.OBSERVATION_OUTPUT] = json.dumps(summarize_model_output(attrs[A.OBSERVATION_OUTPUT]))
    if A.OBSERVATION_MODEL_PARAMETERS in attrs:
        try:
            params = json.loads(attrs[A.OBSERVATION_MODEL_PARAMETERS])
            params = {k: v for k, v in params.items() if isinstance(k, str) and re.fullmatch(r"[a-z_]{1,40}", k)
                      and isinstance(v, (int, float, bool))}
            updates[A.OBSERVATION_MODEL_PARAMETERS] = json.dumps(params)
        except Exception:
            deletes.append(A.OBSERVATION_MODEL_PARAMETERS)
    return updates, deletes


_TOOL_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")


def summarize_model_output(raw) -> dict:
    """모델 응답을 {도구 호출 이름, 글자 수}로 줄인다. 해석하지 못하면 글자 수만 남긴다. 도구 이름도 이름 형식인 것만 남긴다."""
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
    return {"tool_calls": [n for n in names if isinstance(n, str) and _TOOL_NAME.fullmatch(n)],
            "text_chars": len(content) if isinstance(content, str) else 0}


def error_text(e: BaseException) -> str:
    """오류를 trace에 남길 문구: 예외 종류 이름만."""
    return type(e).__name__


# ── 내보내기 직전의 마지막 거름망 ─────────────────────────────────────
# OTel 상태 문구는 보내지 않는다(오류 종류는 허용 속성 status_message에 이미 있다). 상태는 코드만 남긴다.
_SCOPE_NAME = "langfuse-sdk"
_ALLOWED_ATTRS = frozenset({
    "langfuse.trace.name", "langfuse.trace.tags", "session.id", "langfuse.version", "langfuse.release", "langfuse.environment",
    "langfuse.observation.type", "langfuse.observation.level", "langfuse.observation.status_message",
    "langfuse.observation.input", "langfuse.observation.output", "langfuse.observation.completion_start_time",
    "langfuse.observation.model.name", "langfuse.observation.model.parameters",
    "langfuse.observation.usage_details", "langfuse.observation.cost_details",
    "langfuse.internal.is_app_root", "langfuse.internal.as_root",
})
_ALLOWED_ATTR_PREFIXES = ("langfuse.trace.metadata.", "langfuse.observation.metadata.")
_META_KEY = re.compile(r"[a-z_][a-z0-9_]{0,40}")


class SafeSpanExporter:
    """Langfuse SDK의 가리기(mask_otel_spans)는 span 속성만 바꾼다. 리소스, 이벤트, 링크, 상태 문구, span 이름은 그대로 나간다.
    그래서 실제 전송 직전에 span을 새로 만든다.
    - 질문 루트를 만든 trace의 span만 보낸다(루트를 못 만들었을 때 부모 없는 trace가 따로 나가지 않게).
    - 속성은 허용 키만(metadata는 이름 형식 키만), 문자열은 한 번 더 가린다. 리소스는 release·environment만.
    - 이벤트(예외 기록 등)와 링크는 보내지 않는다. 상태는 코드만 남기고 문구는 버린다.
    - instrumentation scope는 SDK 이름·버전·설정된 public_key만으로 새로 만든다(다른 이름이면 span을 보내지 않는다).
    - schema_url 등 나머지 직렬화 필드는 넘기지 않는다.
    span 하나를 처리하다 실패하면 그 span은 보내지 않는다."""

    def __init__(self, inner, public_key: str | None = None):
        self._inner = inner
        self._public_key = public_key

    def export(self, spans):
        from opentelemetry.sdk.trace.export import SpanExportResult

        out = []
        for span in spans:
            try:
                clean = _sanitize_span(span, self._public_key)
            except Exception:
                clean = None
            if clean is not None:
                out.append(clean)
        if not out:
            return SpanExportResult.SUCCESS
        return self._inner.export(out)

    def shutdown(self):
        return self._inner.shutdown()

    def force_flush(self, timeout_millis: int = 30000):
        return self._inner.force_flush(timeout_millis=timeout_millis)


def _clean_scope(scope, public_key):
    """SDK가 만든 scope만 받는다. 속성은 설정된 public_key와 같은 값만 남긴다(SDK·서버의 프로젝트 구분용)."""
    from langfuse._version import __version__ as sdk_version
    from opentelemetry.sdk.util.instrumentation import InstrumentationScope

    if scope is None or scope.name != _SCOPE_NAME:
        return None
    attrs = (scope.attributes or {})
    keep = {"public_key": public_key} if public_key and attrs.get("public_key") == public_key else None
    return InstrumentationScope(_SCOPE_NAME, sdk_version if scope.version == sdk_version else None, None, keep)


def _sanitize_span(span, public_key=None):
    from langfuse._client.attributes import LangfuseOtelSpanAttributes as A
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import ReadableSpan
    from opentelemetry.trace import Status

    if format(span.context.trace_id, "032x") not in _turn_traces:
        return None
    attrs = {}
    for k, v in (span.attributes or {}).items():
        allowed = k in _ALLOWED_ATTRS or (k.startswith(_ALLOWED_ATTR_PREFIXES) and _META_KEY.fullmatch(k.split(".", 3)[-1]))
        if allowed:
            attrs[k] = _redact_attr(v)
    resource = Resource({k: redact_text(str(v)) for k, v in (span.resource.attributes if span.resource else {}).items()
                         if k in (A.RELEASE, A.ENVIRONMENT)})
    scope = _clean_scope(span.instrumentation_scope, public_key)
    if scope is None:
        return None
    status = Status(span.status.status_code)
    return ReadableSpan(
        name=redact_text(span.name)[:200],
        context=span.context,
        parent=span.parent,
        resource=resource,
        attributes=attrs,
        events=(),
        links=(),
        kind=span.kind,
        status=status,
        start_time=span.start_time,
        end_time=span.end_time,
        instrumentation_scope=scope,
    )


# ── observation ───────────────────────────────────────────────────────
def _active_parent() -> bool:
    """지금 문맥에 진행 중인 질문 루트(traced_turn이 만든 trace)가 있는지.
    질문 밖(스크립트 등)이나 루트를 만들지 못한 질문에서는 하위 단계를 기록하지 않는다(부모 없는 trace가 따로 생기지 않게)."""
    from opentelemetry import trace as otel_trace

    ctx = otel_trace.get_current_span().get_span_context()
    return ctx.is_valid and format(ctx.trace_id, "032x") in _turn_traces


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
        if not _active_parent():  # 질문 루트가 없으면 붙이지 않는다(루트 생성 실패 시 모델 호출이 따로 나가지 않게)
            return []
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
                _remember(_turn_traces, obs.trace_id)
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


SEARCH_BLOCK_TOKENS = 8_000  # gpt-4o-mini·gpt-4.1-mini의 웹 검색 호출당 검색 내용 토큰 고정 블록(가격표)


def web_search_usage(model: str | None, input_tokens: int | None, cached_tokens: int, output_tokens: int, calls: int) -> tuple[dict, dict, dict]:
    """웹 검색 generation에 넣을 (usage_details, cost_details, metadata).
    비용은 세 가지로 나눠 남긴다(Langfuse는 받은 비용을 자동 계산보다 우선하므로 확정처럼 보이지 않게 한다).
    - 확인된 값: 검색 도구 요금(web_search_call, 호출 수 × 공식 단가). cost_details에 넣는다.
    - 추정치: API가 보고한 토큰(usage) × 공식 모델 단가. cost_details의 input·output에 넣고 metadata.cost에 추정이라고 적는다.
    - 확인 못 한 값: mini 모델의 검색 내용 토큰 고정 블록이 usage에 들어 있는지. 금액에 더하지 않고 최대치만 metadata에 적는다.
    cost_details에 total은 넣지 않는다(Langfuse가 키 합계로 계산한다). input_tokens가 None이면 응답에 usage가 없었다는 뜻이다."""
    calls = max(0, calls or 0)
    fee = round(calls * WEB_SEARCH_USD_PER_CALL, 6)
    usage: dict = {"web_search_call": calls}
    cost: dict = {"web_search_call": fee}
    note: dict = {"confirmed_usd": {"web_search_call": fee}, "complete": False}
    price = _price(model)
    if input_tokens is None:
        note["estimated_usd"] = None
        note["missing"] = "응답에 usage가 없어 토큰 수와 토큰 비용을 모른다"
    else:
        cached = max(0, min(cached_tokens or 0, input_tokens))
        usage.update(input=max(0, input_tokens - cached), input_cached_tokens=cached, output=max(0, output_tokens or 0))
        if price is None:
            note["estimated_usd"] = None
            note["missing"] = f"모델 {model!r}의 단가가 코드에 없어 토큰 비용을 계산하지 않았다"
        else:
            p_in, p_cached, p_out = price
            tokens = {"input": usage["input"] * p_in / 1e6, "input_cached_tokens": cached * p_cached / 1e6, "output": usage["output"] * p_out / 1e6}
            cost.update(tokens)
            note["estimated_usd"] = {"tokens": round(sum(tokens.values()), 8), "basis": "API가 보고한 usage × 공식 모델 단가"}
    if price is not None and calls and _price_name(model) in ("gpt-4o-mini", "gpt-4.1-mini"):
        note["unverified"] = (f"검색 내용 토큰(호출당 {SEARCH_BLOCK_TOKENS:,} 입력 토큰 고정 블록)이 usage.input_tokens에 들어 있는지 확인하지 못했다."
                              " 들어 있지 않다면 unverified_max_usd만큼 더 든다")
        note["unverified_max_usd"] = round(calls * SEARCH_BLOCK_TOKENS * price[0] / 1e6, 8)
    meta = {"cost": note, "price_source": PRICE_SOURCE}
    return usage, cost, meta


def _price_name(model: str | None) -> str | None:
    m = (model or "").lower()
    return next((n for n in sorted(TOKEN_USD_PER_1M, key=len, reverse=True) if m == n or m.startswith(n + "-")), None)


_ADDRESS = "[ADDRESS]"


def _scrub_address(text: str | None, address: str | None) -> str | None:
    """웹 검색 모델이 되풀이한 장소 주소(우리가 검색 조건으로 넘긴 값)를 원문에서 뺀다. 공백 차이도 맞춘다."""
    if not text or not address or len(address.strip()) < 4:
        return text
    parts = [re.escape(p) for p in address.split()]
    return re.sub(r"\s*".join(parts), _ADDRESS, text)


def record_web_search(model: str | None, places: list[dict]) -> None:
    """장소 정보 조회 한 번(get_places_info)의 장소별 웹 검색을 지금 observation(generation)에 합쳐 기록한다.
    places: [{place, address, status, cached, calls, searched, drop, input_tokens, cached_tokens, output_tokens, text, sources, model}]
    observation을 따로 만들지 않으므로 유닛이 늘지 않는다. 장소별 모델 응답 원문은 출력에(검색 조건으로 넘긴 주소는 뺀다),
    검색 횟수·토큰은 metadata에 남긴다. 주소(address)는 가리기에만 쓰고 내보내지 않는다."""
    c = _state["client"]
    if c is None or not places:
        return
    try:
        if not _active_parent():
            return
        searched = [p for p in places if p.get("calls") is not None]
        model = next((p["model"] for p in searched if p.get("model")), model)
        known = [p for p in searched if p.get("input_tokens") is not None]
        usage, cost, meta = web_search_usage(
            model,
            sum(p["input_tokens"] for p in known) if known or not searched else None,
            sum(p.get("cached_tokens") or 0 for p in known),
            sum(p.get("output_tokens") or 0 for p in known),
            sum(p.get("calls") or 0 for p in searched),
        )
        # 응답별 usage 유무. 일부에만 있으면 토큰·토큰 비용은 있는 응답만 합친 값이라 부분 집계로 표시한다.
        # (mini 모델 검색 블록이 usage에 들어 있는지 모른다는 unverified 표시와는 별개다.)
        with_usage, without_usage = len(known), len(searched) - len(known)
        meta["cost"]["usage_responses"] = {"with_usage": with_usage, "without_usage": without_usage}
        if with_usage and without_usage:
            meta["cost"]["usage_partial"] = True
            meta["cost"]["usage_partial_note"] = (f"응답 {with_usage + without_usage}개 중 {without_usage}개에 usage가 없어"
                                                  " 토큰 수와 토큰 비용은 usage가 있는 응답만 합친 하한값이다")
        meta["places"] = [{k: p.get(k) for k in ("place", "status", "cached", "calls", "searched", "drop", "input_tokens", "output_tokens")}
                          for p in places]
        output = [{"place": p.get("place"), "drop": p.get("drop"),
                   "sources": [_scrub_address(u, p.get("address")) for u in p.get("sources") or []],
                   "text": _scrub_address(p.get("text"), p.get("address"))}
                  for p in searched]
        c.update_current_generation(model=model, usage_details=usage, cost_details=cost, metadata=meta, output=output)
    except Exception as e:
        logger.warning("langfuse web search record failed: %s", type(e).__name__)
