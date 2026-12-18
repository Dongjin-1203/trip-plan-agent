"""평가 실행 환경. 제품 코드는 고치지 않고 실행 중에만 바꿔 끼운다.

- 오늘 날짜: weather.now_kst 등을 고정 기준일로 바꾼다(상대 날짜·예보 범위가 실행일과 무관해진다).
- 외부 조회: 조회 함수의 응답 수준에서 고정 자료(fixtures.json)로 바꾼다. 도구 처리·검증·프롬프트·상태 전환은 제품 코드가 그대로 돈다.
  카카오 tools._kakao_keyword / Open-Meteo(weather 모듈의 requests.get) / 마이리얼트립 stays._rpc / 웹 검색 place_info._web_search.
- 네트워크: 허용한 모델 주소 외의 이름 조회·연결을 막는다. 추적(LangSmith·Langfuse) 환경변수는 끈다. DB 캐시는 끊는다.
- 모델: ChatOpenAI를 호출 전 상한 검사와 사용량 기록을 붙인 하위 클래스로 바꾼다."""
from __future__ import annotations

import hashlib
import json
import math
import os
import socket
import threading
import time
from contextlib import ExitStack, contextmanager
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from urllib.parse import urlparse

EVAL_DIR = Path(__file__).resolve().parent
DATA_FILES = {name: EVAL_DIR / f"{name}.json" for name in ("cases", "fixtures", "rubric", "pricing")}
OFFLINE_KEY = "eval-offline-placeholder"


def load(name: str) -> dict:
    return json.loads(DATA_FILES[name].read_text(encoding="utf-8"))


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def data_versions() -> dict:
    out = {}
    for name, path in DATA_FILES.items():
        out[name] = {"version": json.loads(path.read_text(encoding="utf-8")).get("version"), "sha256": sha256_file(path)}
    return out


# ── 외부 조회 고정 ────────────────────────────────────────────────────────
class FakeResponse:
    def __init__(self, payload: dict):
        self._payload = payload
        self.status_code = 200

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict:
        return self._payload


class Fixtures:
    """고정 자료를 돌려주는 대역. 준비되지 않은 조회는 네트워크로 나가지 않고 제품의 '결과 없음' 형태를 돌려주며 기록한다."""

    def __init__(self, data: dict):
        self.data = data
        self.regions = data["kakao"]["regions"]
        self.log: list[dict] = []
        self._lock = threading.Lock()

    def _record(self, service: str, request: dict, prepared: bool, matched: str | None = None) -> None:
        with self._lock:
            self.log.append({"service": service, "request": request, "prepared": prepared, "matched": matched})

    def take_log(self) -> list[dict]:
        with self._lock:
            out, self.log = self.log, []
        return out

    def _region(self, text: str):
        best = None
        for r in self.regions:
            for n in r["names"]:
                if text.startswith(n) and (best is None or len(n) > best[1]):
                    best = (r, len(n))
        return best

    def _region_by_name(self, text: str):
        for r in self.regions:
            if any(n in text for n in r["names"]):
                return r
        return None

    # 카카오 키워드 검색(tools._kakao_keyword 자리). 반환: documents 목록
    def kakao(self, query: str, size: int, **extra) -> list[dict]:
        q = " ".join(str(query).split())
        req = {"query": q, "size": size, **({"extra": sorted(extra)} if extra else {})}
        hit = None if extra else self._region(q)
        if hit is None:
            self._record("kakao", req, False)
            return []
        region, n = hit
        rest = q[n:].strip()
        if size == 1:  # 좌표 구하기(geocode)
            self._record("kakao", req, True, region["names"][0] + " 중심")
            return [region["center"]]
        for cat in region["categories"]:
            if rest and any(k in rest for k in cat["keywords"]):
                self._record("kakao", req, True, f"{region['names'][0]} {cat['label']}")
                return list(cat["documents"][:size])
        self._record("kakao", req, False)
        return []

    # Open-Meteo(weather 모듈의 requests.get 자리)
    def open_meteo(self, url, params=None, timeout=None, **kwargs):
        import requests

        params = params or {}
        day = params.get("start_date")
        req = {"latitude": params.get("latitude"), "longitude": params.get("longitude"), "date": day}
        name = None
        for r in self.regions:
            c = r["center"]
            if abs(float(c["y"]) - float(params.get("latitude", 0))) < 1e-6 and abs(float(c["x"]) - float(params.get("longitude", 0))) < 1e-6:
                name = r["names"][0]
                key = next((k for k in self.data["weather"] if any(k == n for n in r["names"])), None)
                vals = self.data["weather"].get(key or "", {}).get(day)
                if vals:
                    self._record("open_meteo", req, True, f"{name} {day}")
                    tmax, tmin, prob = vals
                    return FakeResponse({"daily": {"time": [day], "temperature_2m_max": [tmax], "temperature_2m_min": [tmin],
                                                   "precipitation_probability_max": [prob]}})
        self._record("open_meteo", {**req, "region": name}, False)
        raise requests.ConnectionError("eval fixture: forecast not prepared")

    # 마이리얼트립 JSON-RPC(stays._rpc 자리)
    STAY_KEYS = ("checkIn", "checkOut", "adultCount", "childCount", "isDomestic")

    def stays_rpc(self, method: str, params: dict) -> dict:
        """준비한 지역·숙박일·인원·국내 여부가 모두 맞을 때만 후보를 돌려준다. 하나라도 다르면 결과 없음으로 돌려주고 준비되지 않은 조회로 남긴다."""
        args = params.get("arguments", {})
        req = {k: args.get(k) for k in ("keyword", *self.STAY_KEYS)}
        region = self._region_by_name(str(args.get("keyword", "")))
        key = region and next((k for k in self.data["stays"] if k in region["names"]), None)
        entry = self.data["stays"].get(key) if key else None
        want = {k: args.get(k) for k in self.STAY_KEYS}
        if entry is None or not any(want == {k: p.get(k) for k in self.STAY_KEYS} for p in entry["prepared"]):
            self._record("stays", req, False)
            return {"structuredContent": {"stays": []}, "isError": False}
        self._record("stays", req, True, key)
        return {"structuredContent": {"stays": [dict(s) for s in entry["items"]]}, "isError": False}

    # 웹 검색(place_info._web_search 자리). 반환: (모델 글, 출처, 검색 호출 수, 검색했는지)
    def web_search(self, name: str, address: str, kind: str):
        req = {"name": name, "address": address, "kind": kind}
        info = self.data["place_info"].get(name)
        if info is None:
            self._record("web_search", req, False)
            return json.dumps({"found": False}), [], 1, True
        self._record("web_search", req, True, name)
        if not info.get("found"):
            return json.dumps({"found": False}), [], 1, True
        body = {"found": True, "weekly_hours": info.get("weekly_hours"), "closed_note": info.get("closed_note"),
                "menu": info.get("menu", []), "notes": info.get("notes")}
        return json.dumps(body, ensure_ascii=False), [dict(s) for s in info.get("sources", [])], 1, True


# ── 네트워크 차단 ─────────────────────────────────────────────────────────
class NetworkBlocked(OSError):
    pass


class NetworkGuard:
    """허용한 호스트 외의 이름 조회와, 허용 호스트에서 나온 주소 외의 연결을 막는다."""

    def __init__(self, allowed_hosts: set[str]):
        self.allowed_hosts = {h.lower() for h in allowed_hosts}
        self.allowed_addrs: set[str] = set()
        self.blocked: list[str] = []
        self._lock = threading.Lock()

    def _block(self, what: str):
        with self._lock:
            self.blocked.append(what)
        raise NetworkBlocked(f"평가 중 허용하지 않은 네트워크 접근을 막았습니다: {what}")

    @contextmanager
    def active(self):
        real_getaddrinfo = socket.getaddrinfo
        real_connect = socket.socket.connect
        guard = self

        def getaddrinfo(host, *args, **kwargs):
            name = host.decode() if isinstance(host, bytes) else str(host)
            if name.lower() not in guard.allowed_hosts:
                guard._block(name)
            infos = real_getaddrinfo(host, *args, **kwargs)
            with guard._lock:
                guard.allowed_addrs.update(i[4][0] for i in infos)
            return infos

        def connect(sock, address):
            host = address[0] if isinstance(address, tuple) else str(address)
            if host not in guard.allowed_addrs:
                guard._block(str(host))
            return real_connect(sock, address)

        with mock.patch.object(socket, "getaddrinfo", getaddrinfo), mock.patch.object(socket.socket, "connect", connect):
            yield self


# ── 모델 사용량·상한 ──────────────────────────────────────────────────────
class LimitReached(Exception):
    """호출 수·비용 상한에 닿아 실행을 멈춘다."""


def output_limit(model: str, pricing: dict) -> int:
    """평가 요청에 보내는 출력 토큰 한도. 호출 전 비용 검사와 예상치 표의 최악 비용도 이 값을 쓴다."""
    price = pricing["models"].get(model)
    if price and price.get("eval_max_output_tokens"):
        return int(price["eval_max_output_tokens"])
    return int(pricing["estimate_assumptions"]["default_eval_max_output_tokens"])


def worst_call_usd(price: dict | None, input_tokens: int, output_tokens: int, unit: int) -> float | None:
    """호출 한 번이 최대로 쓸 수 있는 계산 비용. 입력은 캐시 쓰기와 일반 입력 중 비싼 단가로 본다. 단가를 모르면 None."""
    if price is None:
        return None
    in_price = max(price["input"], price.get("cache_write") or 0)
    return (input_tokens * in_price + output_tokens * price["output"]) / unit


def check_limits(max_calls, max_cost) -> None:
    """상한 값 검사. 호출 수는 1 이상의 정수, 비용은 없음(단가 모름) 또는 0보다 큰 유한한 수만 받는다."""
    if isinstance(max_calls, bool) or not isinstance(max_calls, int) or max_calls < 1:
        raise ValueError(f"호출 수 상한은 1 이상의 정수여야 합니다(받은 값: {max_calls!r}).")
    if max_cost is not None:
        if isinstance(max_cost, bool) or not isinstance(max_cost, (int, float)) or not math.isfinite(max_cost) or max_cost <= 0:
            raise ValueError(f"비용 상한은 0보다 큰 유한한 수여야 합니다(받은 값: {max_cost!r}).")


class Meter:
    """채팅 모델 호출을 세고 사용량·계산 비용을 기록한다. 호출 전에 상한을 검사해 넘을 것 같으면 호출하지 않는다.
    이번 호출의 최대 비용 = 입력 바이트 수(토큰 수 이상) × 입력 단가 + 요청에 보낸 출력 한도 × 출력 단가."""

    def __init__(self, price: dict | None, max_calls: int, max_cost: float | None, max_output_tokens: int, unit: int = 1_000_000):
        check_limits(max_calls, max_cost)
        if isinstance(max_output_tokens, bool) or not isinstance(max_output_tokens, int) or max_output_tokens < 1:
            raise ValueError(f"출력 토큰 한도는 1 이상의 정수여야 합니다(받은 값: {max_output_tokens!r}).")
        self.price = price
        self.max_calls = max_calls
        self.max_cost = max_cost
        self.max_output_tokens = max_output_tokens
        self.unit = unit
        self.calls: list[dict] = []
        self.inits: list[dict] = []
        self.context: dict = {}
        self.stopped: str | None = None
        self._lock = threading.Lock()

    def note_init(self, kwargs: dict) -> None:
        self.inits.append({k: kwargs.get(k) for k in ("model", "timeout", "max_retries", "max_tokens")})

    def _call_cost(self, rec: dict) -> float | None:
        p = self.price
        if p is None or rec.get("input_tokens") is None or rec.get("output_tokens") is None:
            return None
        cached = rec.get("cached_tokens") or 0
        written = rec.get("cache_write_tokens") or 0
        plain = max(rec["input_tokens"] - cached - written, 0)
        write_price = p.get("cache_write") if p.get("cache_write") is not None else p["input"]
        return (plain * p["input"] + cached * p["cached_input"] + written * write_price + rec["output_tokens"] * p["output"]) / self.unit

    def worst_next(self, input_bytes: int) -> float | None:
        return worst_call_usd(self.price, input_bytes, self.max_output_tokens, self.unit)

    def spent(self) -> float | None:
        if self.price is None:
            return None
        total = 0.0
        for c in self.calls:
            total += c["cost_usd"] if c.get("cost_usd") is not None else (c.get("worst_usd") or 0.0)
        return total

    def begin(self, requested_model: str | None, messages, kwargs: dict, sent_limit=None) -> dict:
        size = sum(len(str(m.content).encode("utf-8")) + len(json.dumps(getattr(m, "tool_calls", None) or [], ensure_ascii=False, default=str).encode("utf-8")) + 16 for m in messages)
        size += len(json.dumps(kwargs.get("tools") or [], ensure_ascii=False, default=str).encode("utf-8"))
        with self._lock:
            if self.stopped:
                raise LimitReached(self.stopped)
            if sent_limit != self.max_output_tokens:  # 요청에 실제로 실리는 한도가 비용 검사의 가정과 다르면 부르지 않는다
                self.stopped = f"요청의 출력 토큰 한도({sent_limit})가 비용 검사의 가정({self.max_output_tokens})과 달라 호출 전에 멈춤"
                raise LimitReached(self.stopped)
            if len(self.calls) >= self.max_calls:
                self.stopped = f"호출 수 상한({self.max_calls}회)에 닿아 멈춤"
                raise LimitReached(self.stopped)
            worst = self.worst_next(size)
            if self.max_cost is not None and worst is not None and (self.spent() or 0.0) + worst > self.max_cost:
                self.stopped = f"비용 상한(${self.max_cost})을 넘을 수 있어 호출 전에 멈춤(다음 호출 최대 ${worst:.4f})"
                raise LimitReached(self.stopped)
            rec = {"n": len(self.calls) + 1, **self.context, "requested_model": requested_model, "response_model": None,
                   "input_bytes": size, "max_output_tokens": sent_limit, "worst_usd": worst, "input_tokens": None, "cached_tokens": None, "cache_write_tokens": None,
                   "output_tokens": None, "reasoning_tokens": None, "cost_usd": None, "finish": None, "truncated": False,
                   "sec": None, "error": None, "_t": time.perf_counter()}
            self.calls.append(rec)
            return rec

    @staticmethod
    def finish_of(message, info: dict | None = None) -> dict:
        """응답이 끝난 방식. Chat Completions는 finish_reason(length = 출력 한도), Responses는 status=incomplete와
        incomplete_details.reason(max_output_tokens = 출력 한도). 정보가 없으면 빈 dict."""
        meta = {**(info or {}), **(getattr(message, "response_metadata", None) or {})}
        out = {}
        if meta.get("finish_reason"):
            out["finish_reason"] = meta["finish_reason"]
        if meta.get("status"):
            out["status"] = meta["status"]
        details = meta.get("incomplete_details")
        if isinstance(details, dict) and details.get("reason"):
            out["incomplete_reason"] = details["reason"]
        if meta.get("normalized_finish_reason"):
            out["normalized_finish_reason"] = meta["normalized_finish_reason"]
        if out:
            out["truncated"] = (out.get("finish_reason") == "length" or out.get("incomplete_reason") == "max_output_tokens"
                                or out.get("normalized_finish_reason") == "length")
        return out

    def observe(self, rec: dict, message, info: dict | None = None) -> None:
        fin = self.finish_of(message, info)
        if fin:
            rec["finish"] = fin
            rec["truncated"] = rec.get("truncated", False) or fin["truncated"]
        meta = getattr(message, "response_metadata", None) or {}
        model = meta.get("model_name") or meta.get("model")
        if model:
            rec["response_model"] = model
        usage = getattr(message, "usage_metadata", None)
        if usage:
            details_in = usage.get("input_token_details") or {}
            details_out = usage.get("output_token_details") or {}
            rec["input_tokens"] = (rec["input_tokens"] or 0) + int(usage.get("input_tokens") or 0)
            rec["output_tokens"] = (rec["output_tokens"] or 0) + int(usage.get("output_tokens") or 0)
            rec["cached_tokens"] = (rec["cached_tokens"] or 0) + int(details_in.get("cache_read") or 0)
            rec["cache_write_tokens"] = (rec["cache_write_tokens"] or 0) + int(details_in.get("cache_creation") or 0)
            rec["reasoning_tokens"] = (rec["reasoning_tokens"] or 0) + int(details_out.get("reasoning") or 0)

    def finish(self, rec: dict, error: str | None = None) -> None:
        rec["sec"] = round(time.perf_counter() - rec.pop("_t"), 3)
        rec["error"] = error
        rec["cost_usd"] = self._call_cost(rec)

    def totals(self, calls: list[dict] | None = None) -> dict:
        calls = self.calls if calls is None else calls
        def s(key):
            vals = [c.get(key) for c in calls]
            return sum(v for v in vals if v is not None), sum(v is None for v in vals)
        tin, tin_missing = s("input_tokens")
        tout, _ = s("output_tokens")
        costs = [c.get("cost_usd") for c in calls]
        known = self.price is not None and all(c is not None for c in costs)
        return {
            "calls": len(calls), "calls_without_usage": tin_missing,
            "input_tokens": tin, "cached_tokens": s("cached_tokens")[0], "cache_write_tokens": s("cache_write_tokens")[0],
            "output_tokens": tout, "reasoning_tokens": s("reasoning_tokens")[0],
            "cost_usd": round(sum(c for c in costs if c is not None), 6) if known else "모름",
            "truncated_calls": sum(1 for c in calls if c.get("truncated")),
            "cost_note": None if known else ("단가가 없는 모델이라 비용을 알 수 없음" if self.price is None else "사용량이 오지 않은 호출이 있어 비용을 확정할 수 없음"),
            "sec": round(sum(c.get("sec") or 0 for c in calls), 3),
        }


def metered_class(base: type, meter: Meter, overrides: dict) -> type:
    """base(ChatOpenAI 또는 테스트 대역)에 호출 전 상한 검사와 사용량 기록을 붙인 클래스."""

    class Metered(base):  # type: ignore[misc, valid-type]
        def __init__(self, **kwargs):
            meter.note_init(kwargs)
            kwargs.update(overrides)
            super().__init__(**kwargs)

        def _requested(self):
            return getattr(self, "model_name", None) or getattr(self, "model", None)

        def _sent_limit(self, kwargs):
            # 호출 인자가 생성자 값을 덮어쓸 수 있으므로 둘 다 본다(제품 코드는 어느 쪽도 넣지 않는다)
            for key in ("max_tokens", "max_completion_tokens", "max_output_tokens"):
                if kwargs.get(key) is not None:
                    return kwargs[key]
            return getattr(self, "max_tokens", None)

        def _stream(self, messages, stop=None, run_manager=None, **kwargs):
            rec = meter.begin(self._requested(), messages, kwargs, self._sent_limit(kwargs))
            try:
                for chunk in super()._stream(messages, stop=stop, run_manager=run_manager, **kwargs):
                    meter.observe(rec, chunk.message, chunk.generation_info)
                    yield chunk
            except BaseException as e:
                meter.finish(rec, error=type(e).__name__)
                raise
            meter.finish(rec)

        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
            rec = meter.begin(self._requested(), messages, kwargs, self._sent_limit(kwargs))
            try:
                result = super()._generate(messages, stop=stop, run_manager=run_manager, **kwargs)
            except BaseException as e:
                meter.finish(rec, error=type(e).__name__)
                raise
            for g in result.generations:
                meter.observe(rec, g.message, g.generation_info)
            meter.finish(rec)
            return result

    Metered.__name__ = "Eval" + base.__name__
    return Metered


# ── 환경 묶음 ─────────────────────────────────────────────────────────────
TRACING_OFF = {"LANGSMITH_TRACING": "false", "LANGCHAIN_TRACING_V2": "false", "LANGCHAIN_TRACING": "false", "LANGFUSE_TRACING_ENABLED": "false"}
DROP_PREFIXES = ("LANGSMITH_API_KEY", "LANGCHAIN_API_KEY", "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_HOST", "LANGFUSE_BASE_URL")


def allowed_model_hosts() -> set[str]:
    base = os.getenv("OPENAI_BASE_URL", "").strip()
    return {urlparse(base).hostname or ""} - {""} if base else {"api.openai.com"}


@contextmanager
def environment(*, model: str, base_date: date, fixtures: Fixtures, meter: Meter, llm_base: type | None, overrides: dict, live: bool):
    """평가 한 번의 실행 환경. llm_base가 None이면 실제 ChatOpenAI(live), 아니면 테스트 대역(네트워크 전부 차단)."""
    import config  # .env를 먼저 읽게 한 뒤 아래에서 덮어쓴다(config는 load_dotenv(override=True)를 한다)
    import tracing

    env = {**TRACING_OFF, "OPENAI_MODEL": model, "PLACE_INFO_ENABLED": "true"}
    if not live:
        env["OPENAI_API_KEY"] = OFFLINE_KEY
    with ExitStack() as stack:
        stack.enter_context(mock.patch.dict(os.environ, env))  # 끝나면 환경변수 전체를 원래대로 되돌린다
        for name in list(os.environ):
            if name.startswith(DROP_PREFIXES):
                del os.environ[name]
        try:
            from langsmith import utils as ls_utils

            getattr(ls_utils.get_env_var, "cache_clear", lambda: None)()
        except Exception:
            pass

        import chatbot
        import place_info
        import stays
        import tools
        import trip_plan
        import weather
        from langchain_openai import ChatOpenAI

        fixed = datetime(base_date.year, base_date.month, base_date.day, 9, 0, tzinfo=weather.KST)
        clock = lambda: fixed  # noqa: E731
        for mod in (weather, chatbot, trip_plan, stays, place_info):
            stack.enter_context(mock.patch.object(mod, "now_kst", clock))
        stack.enter_context(mock.patch.object(tools, "_kakao_keyword", fixtures.kakao))
        stack.enter_context(mock.patch.object(weather, "requests", SimpleNamespace(get=fixtures.open_meteo, RequestException=__import__("requests").RequestException)))
        stack.enter_context(mock.patch.object(stays, "_rpc", fixtures.stays_rpc))
        stack.enter_context(mock.patch.object(place_info, "_web_search", fixtures.web_search))
        stack.enter_context(mock.patch.object(place_info, "_cache_get", None))
        stack.enter_context(mock.patch.object(place_info, "_cache_put", None))
        if "get_places_info" not in chatbot.TOOLS:  # 제품 기본값(켜짐)과 같게 맞춘다
            stack.enter_context(mock.patch.dict(chatbot.TOOLS, {"get_places_info": place_info.get_places_info}))
        stack.enter_context(mock.patch.object(chatbot, "ChatOpenAI", metered_class(llm_base or ChatOpenAI, meter, overrides)))
        guard = NetworkGuard(allowed_model_hosts() if live else set())
        stack.enter_context(guard.active())
        info = {
            "tracing_enabled": tracing.enabled(),  # Langfuse 추적(PR #10). 위 TRACING_OFF로 꺼져 있어야 한다
            "place_info_enabled": "get_places_info" in chatbot.TOOLS,
            "web_search_limit_per_request": place_info.SearchBudget()._left,
            "allowed_hosts": sorted(guard.allowed_hosts),
            "llm_class": "ChatOpenAI" if llm_base is None else llm_base.__name__,
            "system_prompt_sha256": hashlib.sha256(config.SYSTEM_PROMPT.encode("utf-8")).hexdigest(),
            "limits": {"tool_calls": config.MAX_TOOL_CALLS, "model_calls": config.MAX_MODEL_CALLS,
                       "plan_tool_calls": config.PLAN_TOOL_CALLS, "plan_model_calls": config.PLAN_MODEL_CALLS,
                       "history_messages": config.MAX_HISTORY_MESSAGES},
        }
        yield SimpleNamespace(chatbot=chatbot, guard=guard, info=info)
