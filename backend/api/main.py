"""FastAPI 앱. 챗봇 로직(chatbot.ask_events)을 HTTP API로 감싸고, 대화는 DB에 사용자별로 저장한다. 계약: docs/API.md"""
import asyncio
import json
import logging
import re
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response, StreamingResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

import config
import place_info
import tracing
from api import infocache, ratelimit, settings, store
from api.db import SessionLocal, init_db
from api.schemas import ChatRequest
from api.serialize import public_message
from chatbot import ChatbotError, ask_events

logger = logging.getLogger("travel_api")
logging.basicConfig(level=logging.INFO)

GENERIC_ERROR = "답변을 가져오는 중 오류가 발생했습니다. 잠시 후 다시 시도해 주세요."
LIMIT_DETAILS = {  # ratelimit.RateLimited.scope별 안내
    None: "요청이 너무 많아요. 잠시 후 다시 시도해 주세요.",
    "ip": "지금 접속한 네트워크에서 오늘 쓸 수 있는 횟수를 모두 사용했어요. 한국 시간 자정 이후에 다시 이용해 주세요.",
    "service": "오늘 서비스 전체의 이용 횟수가 모두 사용됐어요. 한국 시간 자정 이후에 다시 이용해 주세요.",
}
CLIENT_ID_RE = re.compile(r"^[A-Za-z0-9-]{16,64}$")
SESSION_ID_RE = re.compile(r"^[0-9a-f]{32}$")


@asynccontextmanager
async def lifespan(app: FastAPI):
    try:
        init_db()
    except Exception:  # 인스턴스가 동시에 시작해 테이블 생성이 겹쳐도 서버는 뜨게 한다
        logger.exception("init_db failed")
    place_info.set_cache(infocache.get, infocache.put)
    # 추적 클라이언트는 별도 스레드에서 만든다(요청 처리에서 기다리지 않는다). 시작을 오래 막지 않도록 기다림에는 상한을 둔다.
    await asyncio.to_thread(tracing.warm_up)
    yield
    await asyncio.to_thread(tracing.shutdown)  # 남은 전송은 SHUTDOWN_WAIT_SECONDS까지만 기다린다


app = FastAPI(title="Travel Chatbot API", version="1.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.ALLOWED_ORIGINS,
    allow_methods=["GET", "POST", "DELETE"],
    allow_headers=["Content-Type", "X-Client-Id", "X-Client-Ip"],
)


# ── 의존성 ──────────────────────────────────────────────────────────────
def get_client_id(x_client_id: str | None = Header(default=None)) -> str:
    if not x_client_id or not CLIENT_ID_RE.fullmatch(x_client_id):
        raise HTTPException(400, "X-Client-Id 헤더가 필요합니다. (영문·숫자·-, 16~64자)")
    return x_client_id


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def client_ip(request: Request) -> str:
    """요청 제한에 쓸 접속자 IP. 웹 서버(BFF)가 보낸 X-Client-Ip는 TRUST_CLIENT_IP_HEADER가 켜졌을 때만 믿는다."""
    if settings.TRUST_CLIENT_IP_HEADER:
        value = request.headers.get("x-client-ip", "").split(",")[0].strip()
        if value:
            return value[:64]
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:  # Cloud Run은 실제 접속자 IP를 목록 맨 끝에 붙인다
        return forwarded.split(",")[-1].strip()[:64]
    return request.client.host if request.client else "unknown"


def daily_ip(request: Request) -> str:
    """IP별 하루 제한에 쓸 접속자 IP. 확인할 수 없으면 빈 문자열이고, 이런 요청은 모두 미확인 묶음 하나로 센다.
    운영(TRUST_CLIENT_IP_HEADER 켜짐)에서는 BFF가 넘긴 공개 IP만 쓴다. 이때 연결 상대는 접속자가 아니라 웹 서버라서 대신 쓰지 않는다.
    로컬 개발(꺼짐)에서는 분당 제한과 같은 주소(X-Forwarded-For 마지막 값, 없으면 연결 상대)를 쓴다."""
    if settings.TRUST_CLIENT_IP_HEADER:
        return ratelimit.public_ip(request.headers.get("x-client-ip", ""))
    return client_ip(request)


def _own_session_or_404(db, client_id: str, session_id: str):
    session = store.get_session(db, client_id, session_id) if SESSION_ID_RE.fullmatch(session_id) else None
    if session is None:  # 없는 세션과 남의 세션을 구분하지 않는다
        raise HTTPException(404, "대화를 찾을 수 없습니다.")
    return session


# ── 상태 확인 ───────────────────────────────────────────────────────────
@app.get("/healthz")
def healthz():
    return {"status": "ok"}


@app.get("/readyz")
def readyz(db=Depends(get_db)):
    try:
        db.execute(text("SELECT 1"))
    except Exception:
        raise HTTPException(503, "데이터베이스에 연결할 수 없습니다.") from None
    return {"status": "ok"}


# ── 세션 ────────────────────────────────────────────────────────────────
@app.get("/api/sessions")
def list_sessions(client_id: str = Depends(get_client_id), db=Depends(get_db)):
    return [
        {"id": s.id, "title": s.title, "updated_at": s.updated_at.isoformat(timespec="seconds") + "Z"}
        for s in store.list_sessions(db, client_id)
    ]


@app.get("/api/sessions/{session_id}")
def get_session(session_id: str, client_id: str = Depends(get_client_id), db=Depends(get_db)):
    session = _own_session_or_404(db, client_id, session_id)
    return {
        "id": session.id, "title": session.title,
        "updated_at": session.updated_at.isoformat(timespec="seconds") + "Z",
        "messages": [public_message(m) for m in store.load_messages(db, session.id)],
    }


@app.delete("/api/sessions/{session_id}", status_code=204)
def delete_session(session_id: str, client_id: str = Depends(get_client_id), db=Depends(get_db)):
    _own_session_or_404(db, client_id, session_id)
    store.delete_session(db, client_id, session_id)
    return Response(status_code=204)


@app.post("/api/sessions/{session_id}/offer/dismiss", status_code=204)
def dismiss_offer(session_id: str, client_id: str = Depends(get_client_id), db=Depends(get_db)):
    session = _own_session_or_404(db, client_id, session_id)
    store.dismiss_offer(db, session)
    return Response(status_code=204)


# ── 채팅(SSE) ───────────────────────────────────────────────────────────
def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def flush_traces() -> None:
    """이번 질문의 trace를 보낸다. 마지막 SSE 이벤트(final·error)를 보낸 뒤, 응답을 닫기 전에 부른다.
    요청 기반 결제의 Cloud Run은 요청을 처리하는 동안에만 CPU를 준다. 응답이 끝난 뒤의 백그라운드 작업은 CPU가 보장되지 않아
    응답을 닫기 전에 보낸다. 사용자는 답을 이미 받았고(화면은 final 이벤트에서 끝난다) 기다림은 FLUSH_WAIT_SECONDS를 넘지 않는다."""
    tracing.flush()


def _chat_stream(session_id: str, client_id: str, question: str, food_request: dict | None, retry: bool, regenerate: bool = False):
    """한 턴을 처리하며 SSE 이벤트를 내보낸다. 성공·실패 모두 대화를 저장한다(실패하면 '다시 시도'로 이어 간다)."""
    db = SessionLocal()
    try:
        session = store.get_session(db, client_id, session_id)
        yield _sse("session", {"id": session.id, "title": session.title})
        if retry:
            store.drop_trailing_error(db, session)
        elif regenerate:
            store.drop_last_turn(db, session)

        messages = store.load_messages(db, session.id)
        history = [m for m in messages if not m.get("error")]  # 실패한 턴은 모델 기억에 넣지 않는다
        last_ai = next((m for m in reversed(messages) if m["role"] == "assistant" and not m.get("error")), None)
        facts = (last_ai or {}).get("facts", {})
        offer_pending = last_ai.get("offer") if last_ai and messages[-1] is last_ai else False
        # 추적에는 대화 ID만 넘긴다. 사용자 격리용 client id와 IP는 넘기지 않는다.
        trace = {"session_id": session.id, "tags": ["web", "food_form" if food_request else "chat"]}

        result: dict = {}
        error = None
        try:
            for ev in ask_events(question, history, facts, offer_pending, food_request, trace=trace):
                if ev["type"] == "status":
                    yield _sse("status", {"label": ev["label"], "line": ev["line"]})
                elif ev["type"] == "token":
                    yield _sse("token", {"text": ev["text"]})
                else:
                    result.update(ev)
        except ChatbotError as e:
            error = str(e)
        except Exception:
            logger.exception("chat failed")
            error = GENERIC_ERROR
        if error is None and "answer" not in result:
            error = GENERIC_ERROR

        if error is None:
            assistant = {
                "role": "assistant", "content": result["answer"], "question": question, "trace": result["trace"],
                "facts": result["facts"], "offer": result["offer"], "draft": result.get("draft"), "food": result.get("food"),
            }
            store.append_messages(db, session, [{"role": "user", "content": question}, assistant])
            yield _sse("final", {"message": public_message(assistant)})
        else:
            store.append_messages(db, session, [
                {"role": "user", "content": question, "error": True},
                {"role": "assistant", "content": error, "question": question, "error": True},
            ])
            yield _sse("error", {"message": error, "retryable": True})
        db.close()
        flush_traces()
    finally:
        db.close()


def _limit_response(check) -> JSONResponse | None:
    """사용량 제한을 확인한다. 통과하면 None. 횟수를 셀 수 없으면(DB 오류) 통과시키지 않고 503으로 막는다."""
    try:
        check()
    except ratelimit.RateLimited as e:
        return JSONResponse(
            status_code=429,
            content={"detail": LIMIT_DETAILS[e.scope], "retry_after": e.retry_after, **({"scope": e.scope} if e.scope else {})},
            headers={"Retry-After": str(e.retry_after)},
        )
    except SQLAlchemyError as e:  # 원문에는 SQL과 사용자 ID·IP가 들어갈 수 있어 종류만 남긴다
        logger.error("usage limit check failed: %s", type(e).__name__)
        return JSONResponse(status_code=503, content={"detail": "지금은 요청을 처리할 수 없어요. 잠시 후 다시 시도해 주세요."})
    return None


@app.post("/api/chat")
def chat(req: ChatRequest, request: Request, client_id: str = Depends(get_client_id)):
    # 추적에 넘기지 않는 값이지만, 질문 글 등에 섞여 나가지 않도록 가리기 목록에 올린다(추적이 꺼져 있으면 하지 않는다).
    for value in (client_id, client_ip(request), daily_ip(request)):
        tracing.register_sensitive(value)
    with SessionLocal() as db:
        if blocked := _limit_response(lambda: ratelimit.check(db, client_id, client_ip(request))):
            return blocked
        session = None
        if req.session_id:
            session = _own_session_or_404(db, client_id, req.session_id)
            if req.regenerate:
                stored = store.last_turn_question(db, session)
                if stored is None:
                    raise HTTPException(409, "다시 생성할 답변이 없어요.")
                req.message = stored  # 저장된 질문으로 다시 처리한다(클라이언트가 보낸 문장은 쓰지 않는다)
        # 모델·외부 API를 부르게 될 요청만 하루 상한(IP별, 전체)에 넣는다(위에서 거절된 요청은 세지 않는다).
        if blocked := _limit_response(lambda: ratelimit.check_daily(db, daily_ip(request))):
            return blocked
        if session is None:
            session = store.create_session(db, client_id, req.message)
        session_id = session.id

    food_request = req.food_request.to_dict() if req.food_request else None
    return StreamingResponse(
        _chat_stream(session_id, client_id, req.message, food_request, req.retry, req.regenerate),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
