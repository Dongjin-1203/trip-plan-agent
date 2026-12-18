import json
from datetime import date, timedelta

import openai
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import tool
from langchain_openai import ChatOpenAI

from config import AUTH_ERROR_ANSWER, MAX_HISTORY_MESSAGES, MAX_MODEL_CALLS, MAX_TOOL_CALLS, PLAN_MODEL_CALLS, PLAN_TOOL_CALLS, SYSTEM_PROMPT, get_api_key, get_model_name, missing_setting_message
from meals import food_text, plan_food
from plan import FOOD_OFFER_TEXT, OFFER_TEXT, draft_from_facts, merge_lookup, offer_ready
from run_trace import build_trace
from stays import StaySearchError, find_stays
import place_info
import tracing
import trip_plan
from trip_plan import confirm_trip_plan, save_trip_info
from tools import PlaceAuthError, PlaceSearchError, get_weather, search_places
from weather import now_kst, weekday_name

TOOLS = {t.name: t for t in (search_places, get_weather, find_stays, *([place_info.get_places_info] if place_info.enabled() else []))}


@tool
def draft_travel_plan() -> str:
    """사용자가 '여행 계획 초안을 작성할까요?'라는 제안에 동의했을 때만 호출한다. 인자는 없다.
    이미 조회한 장소와 날씨로 초안을 만든다. 동의하지 않았거나 다른 요청이면 호출하지 않는다."""
    return ""  # 실제 작성은 ask_events가 검사를 거쳐 직접 한다.


DRAFT_TOOL = draft_travel_plan
FOOD_LOG_TOOL = "nearby_restaurants"  # 맛집 추천은 화면 폼으로 조건을 받아 코드가 직접 검색한다(모델 도구 아님).

# 직전에 사용자에게 한 제안의 종류별 안내. draft는 도구로, food는 화면의 입력 폼으로 이어진다.
OFFER_NOTES = {
    "draft": (
        "직전에 사용자에게 '여행 계획 초안을 작성할까요?'라고 물었다. 사용자가 동의하면(예, 응, 좋아, 작성해줘 등) "
        "draft_travel_plan 도구를 호출한다. 동의하지 않거나 다른 요청이면 호출하지 말고 일반 규칙대로 답한다."
    ),
    "plan": (
        "직전에 사용자에게 여행 조건 요약을 보여 주고 '이 조건으로 여행 계획을 작성할까요?'라고 물었다. "
        "사용자가 동의하면(예, 응, 좋아, 작성해줘 등) confirm_trip_plan 도구를 호출한다. "
        "조건을 바꾸자는 말이면 save_trip_info로 바뀐 항목만 저장한다. 동의도 수정도 아니면 일반 규칙대로 답한다."
    ),
    "food": (
        "직전에 사용자에게 '근처 맛집도 추천할까요?'라고 물었고, 화면에는 여행 정보 입력 폼(시작일·여행 일수·출발시간·귀가시간)이 있다. "
        "사용자가 동의하면 도구를 호출하지 말고 '아래 폼에 여행 정보를 입력하고 [맛집 추천받기]를 눌러 주세요'라고 안내한다. "
        "동의하지 않거나 다른 요청이면 일반 규칙대로 답한다."
    ),
}


# 예전에 저장한 조건이 지원 범위를 넘는 대화(trip["reset"])에서 모델에게 주는 안내. 모델이 쓴 글은 화면에 내보내지 않는다.
RESET_NOTE = (
    "저장된 여행 조건이 지원 범위를 넘어 지워졌다. 이전 대화의 여행 계획을 이어 쓰거나 고치지 않는다. "
    "사용자가 새 조건을 말하면 save_trip_info로 저장하고, 장소·날씨·숙소만 따로 묻는 질문이면 해당 조회 도구를 호출한다. 답변 문구는 시스템이 쓴다."
)

LIMIT_NOTICE = (
    "검색 호출 한도에 도달했다. 더 검색하지 말고 지금까지 조회된 결과로만 답한다. "
    "찾지 못했다면 찾지 못했다고 알리고, 조건(장소 종류나 범위)을 완화해도 되는지 묻는다."
)


class ChatbotError(Exception):
    """사용자에게 그대로 보여줄 수 있는 안전한 메시지만 담는다."""


def _run_tool(call: dict, done: set, budget: place_info.SearchBudget | None = None) -> tuple[ToolMessage, dict]:
    """도구를 실행하고 (모델에 돌려줄 메시지, 실행 기록)을 반환한다.
    done: 이번 질문에서 이미 실행한 (도구, 인자) 집합. 같은 인자의 반복 검색은 실행하지 않는다.
    budget: 이번 질문에서 새로 실행할 수 있는 웹 검색 도구 호출 수."""
    args = call["args"]
    log = {"tool": call["name"], "args": args, "status": "success"}
    key = (call["name"], json.dumps(args, sort_keys=True, ensure_ascii=False))  # 목록 인자도 비교할 수 있게
    if key in done:
        log["status"] = "skipped"
        return ToolMessage(
            content="도구 오류: 같은 인자로 이미 검색했습니다. 인자를 바꾸거나 지금까지의 결과로 답하세요.",
            tool_call_id=call["id"],
        ), log
    done.add(key)
    try:
        tool = TOOLS.get(call["name"])
        if tool is None:
            raise PlaceSearchError("알 수 없는 도구입니다.")
        # 장소 정보 조회는 웹 검색 모델 호출이라 generation으로 남긴다(원문·토큰·비용은 place_info가 채운다).
        web = call["name"] == "get_places_info"
        with tracing.span(call["name"], as_type="generation" if web else "tool", input=_tool_input(call["name"], args),
                          model=place_info._model() if web else None) as obs, place_info.use_budget(budget):
            result = tool.invoke(args)
            if not web:
                obs.update(output=_tool_output(result))
        if call["name"] == "find_stays":  # 숙소 서브에이전트: 조회한 숙소와 출처·조회 시각을 기록에 남긴다.
            log.update(source=result["source"], queried_at=result["queried_at"], count=len(result["stays"]), stays=result["stays"])
            shown = [{k: v for k, v in st.items() if k != "image"} for st in result["stays"]]
            note = result.get("date_note")
            body = {"조회조건": result["params"], "숙소": shown, **({"알림": note} if note else {})}
            content = json.dumps(body, ensure_ascii=False) if shown else "검색 결과 0건" + (f" ({note})" if note else "")
        elif call["name"] == "get_places_info":  # 장소 정보(웹검색): 확인된 값과 출처를 기록에 남긴다.
            found = sum(r["status"] == "found" for r in result["results"])
            log.update(
                status="success" if found == len(result["results"]) else "partial" if found else "no_data",
                source=result["source"], queried_at=result["queried_at"], count=found, infos=result["results"],
            )
            content = json.dumps(
                {"조회": [place_info.compact_for_model(r) for r in result["results"]],
                 "안내": "웹 검색 기준이며 틀리거나 오래됐을 수 있다. 없는 항목은 '확인 필요'로 적고 지어내지 않는다. 공휴일·임시 휴업은 방문 전 확인을 안내한다."},
                ensure_ascii=False,
            )
        elif isinstance(result, dict):  # 날씨 도구: 상태·출처·조회 시각을 기록에 그대로 남긴다.
            log.update(status=result["status"], source=result["source"], queried_at=result["queried_at"], result=result)
            content = json.dumps(result, ensure_ascii=False)
        else:
            log["count"] = len(result)
            # 기록에는 지도 표시용 좌표를 남기고(y 위도, x 경도), 모델에게는 좌표를 보여주지 않는다.
            log["places"] = [
                {"name": r["name"], "address": r["address"], "map_link": r["map_link"], "lat": float(r["y"]), "lon": float(r["x"])}
                for r in result
            ]
            shown = [{k: r[k] for k in ("name", "address", "map_link")} for r in result]
            content = str(shown) if result else "검색 결과 0건"
    except StaySearchError as e:
        log["status"] = "error"
        content = f"도구 오류: {e}"
    except PlaceAuthError:
        log["status"] = "auth_error"
        content = "도구 오류: 장소 검색 API 인증 실패"
    except PlaceSearchError as e:
        log["status"] = "error"
        content = f"도구 오류: {e}"
    except Exception:
        log["status"] = "error"
        content = "도구 오류: 장소 검색 중 오류가 발생했습니다."
    return ToolMessage(content=content, tool_call_id=call["id"]), log


# 도구 observation에 남기는 인자. 도구마다 허용 필드만 남긴다(모델이 다른 필드나 헤더 같은 값을 섞어 보내도 빠진다).
TOOL_INPUT_FIELDS = {
    "search_places": ("region", "category"),
    "get_weather": ("region", "date"),
    "find_stays": ("keyword", "check_in", "check_out", "adults", "children", "domestic"),
    "get_places_info": ("places", "kind", "dates"),  # places는 장소명만(주소는 빼고)
    "save_trip_info": ("destination", "start_date", "nights", "adults", "children", "need_stay", "budget", "style"),
    "confirm_trip_plan": (),
    "draft_travel_plan": (),
}
FOOD_INPUT_FIELDS = ("start_date", "days", "departure", "return_time")


def _scalar(v):
    """숫자·참거짓과 짧은 문자열만 남긴다."""
    if isinstance(v, (bool, int, float)) or v is None:
        return v
    if isinstance(v, str):
        return v[:80]
    return None


def _tool_input(name: str, args) -> dict:
    """도구 observation의 입력. 조건(지역, 종류, 날짜, 인원)과 장소명만 남긴다. 모르는 도구는 아무것도 남기지 않는다."""
    if not isinstance(args, dict):
        return {}
    out = {}
    for k in TOOL_INPUT_FIELDS.get(name, ()):
        if k not in args:
            continue
        v = args[k]
        if k == "places":
            v = [{"name": _scalar(p.get("name"))} for p in v if isinstance(p, dict)][:20] if isinstance(v, list) else []
        elif k == "dates":
            v = [_scalar(d) for d in v][:10] if isinstance(v, list) else []
        else:
            v = _scalar(v)
        out[k] = v
    return out


WEATHER_KEYS = ("status", "region", "date", "weekday", "temp_max", "temp_min", "precip_prob", "source")


def _tool_output(result) -> dict:
    """도구 observation의 출력. 장소명, 건수, 상태, 날씨 숫자만 남긴다(주소·연락처·링크는 넣지 않는다)."""
    if isinstance(result, list):  # 장소 검색
        return {"count": len(result), "names": [r.get("name") for r in result if isinstance(r, dict)]}
    if isinstance(result, dict) and isinstance(result.get("stays"), list):  # 숙소
        return {"count": len(result["stays"]), "names": [st.get("name") for st in result["stays"]], "source": result.get("source")}
    if isinstance(result, dict) and "status" in result:  # 날씨
        return {k: result.get(k) for k in WEATHER_KEYS if k in result}
    return {"type": type(result).__name__}


def _traced_food(food_request: dict, region: str, places: list[dict]):
    """맛집 추천(코드가 끼니를 계산하고 반경 검색)을 도구 observation 하나로 기록한다. 끼니별 검색은 따로 기록하지 않는다."""
    obs = tracing.start("plan_food", as_type="tool", input={k: _scalar(food_request.get(k)) for k in FOOD_INPUT_FIELDS})
    try:
        food = yield from plan_food(food_request, region, places)
    except BaseException as e:
        obs.end(error=e)
        raise
    obs.end(output={"total_meals": food["total_meals"], "names": [p.get("name") for p in food["picked"]], "failed": food["failed"]})
    return food


def _limits(facts: dict) -> tuple[int, int]:
    """(도구 호출 한도, 모델 호출 한도). 여행 계획을 작성하는 중에는 한도를 넓힌다."""
    if (facts.get("trip") or {}).get("stage") == "compose":
        return PLAN_TOOL_CALLS, PLAN_MODEL_CALLS
    return MAX_TOOL_CALLS, MAX_MODEL_CALLS


def _confirm_trip(call: dict, facts: dict) -> tuple[ToolMessage, dict, dict]:
    """작성 동의를 대화 상태(facts)에 반영한다. 반환: (모델에 돌려줄 메시지, 실행 기록, 새 facts)."""
    args = call["args"]
    trip = facts.get("trip")
    if not trip_plan.complete(trip) or trip.get("stage") != "confirm":
        log = {"tool": call["name"], "args": args, "status": "error"}
        return ToolMessage(content="도구 오류: 작성 동의를 받을 조건이 아직 준비되지 않았습니다.", tool_call_id=call["id"]), log, facts
    trip = {**trip, "stage": "compose"}
    start = date.fromisoformat(trip["start_date"])
    days = [(start + timedelta(days=i)).isoformat() for i in range(trip["nights"] + 1)]
    if trip["nights"] == 0:
        stay = "3) 당일치기이므로 find_stays를 호출하지 않는다. 출발일 하루 일정만 쓰고, 숙소·숙박비 항목은 넣지 않으며 숙소가 없다고 다시 묻지 않는다."
    elif trip_plan.needs_stay(trip):
        stay = (
            f"3) find_stays(keyword={trip['destination']}, check_in={trip['start_date']}, check_out={trip_plan.check_out(trip)}, "
            f"adults={trip['adults']}, children={trip.get('children', 0)}, domestic는 국내면 true) — 숙소 조회가 필요하므로 호출한다."
        )
    else:
        stay = "3) 숙소 조회는 필요 없다고 했으므로 find_stays를 호출하지 않는다."
    guide = (
        "동의를 받았다. 이제 아래 순서로 조회한 뒤 조회한 값만 근거로 '출력 형식'에 맞춰 여행 계획을 텍스트로 쓴다. "
        f"1) search_places(region={trip['destination']}, category=관광지 등 필요한 종류)로 갈 만한 장소를 찾는다. "
        f"2) get_weather(region={trip['destination']}, date={trip['start_date']})로 날씨를 확인한다. {stay} "
        f"4) 일정에 넣을 관광지를 search_places 결과에서 최대 6곳 골라 get_places_info(kind=attraction, dates={days})로 운영시간과 휴무를 확인한다. "
        "식당을 일정에 넣으려면 search_places로 맛집을 찾은 뒤 get_places_info(kind=restaurant)로 메뉴를 확인한다. 휴무인 날에는 그 장소를 넣지 않는다. "
        "예보 범위 밖이거나 도구 오류가 있으면 그 사실을 밝히고 해당 부분은 '확인 필요'로 적는다."
    )
    content = json.dumps({"확정된 조건": trip_plan.public(trip), "안내": guide}, ensure_ascii=False)
    return ToolMessage(content=content, tool_call_id=call["id"]), {"tool": call["name"], "args": args, "status": "success"}, {**facts, "trip": trip}


def _saved_trip(call: dict, errors: list[str], applied: trip_plan.Applied) -> tuple[ToolMessage, dict]:
    """조건 저장 호출 하나의 결과. 조건과 빠진 항목은 이번 턴의 저장을 모두 반영한 최종 상태다."""
    trip, lacking = applied.trip, trip_plan.missing(applied.trip)
    saved = {k: v for k, v in call["args"].items() if v is not None}
    log = {"tool": call["name"], "args": saved, "status": "error" if errors else "success", "missing": lacking, "errors": errors}
    if lacking:
        hint = "일정을 쓰지 말고 '빠진 항목'만 한 메시지에 모아 짧게 묻는다. 아동 동반·예산·취향은 선택이라 함께 물어봐도 된다."
    elif trip["stage"] == "intake":
        hint = "필수 항목이 모두 모였다. 아무것도 쓰지 말고 끝낸다. 시스템이 조건 요약과 작성 동의 질문을 보여준다."
    else:
        hint = "바뀐 조건이 없다."
    if errors:
        hint = "'오류'가 난 항목은 사용자가 말한 뜻 그대로 표기만 고쳐 다시 저장하거나, 문구를 사용자에게 그대로 알린다. " + hint
    content = json.dumps(
        {"저장된 조건": trip_plan.public(trip), "빠진 항목": lacking, "오류": errors, "알림": applied.notes, "안내": hint}, ensure_ascii=False,
    )
    return ToolMessage(content=content, tool_call_id=call["id"]), log


def _stay_skip_reason(trip: dict, trip_turn: bool) -> str | None:
    """여행 계획에 속한 숙소 조회를 실행하지 않을 이유. 계획과 무관한 단독 숙소 조회면 None이다.
    trip_turn: 이번 턴에 모델이 계획 수립 도구(조건 저장·동의)를 불렀는지."""
    stage = trip.get("stage")
    if stage != "compose" and not trip_turn:
        return None
    if stage not in ("compose", "done"):
        return "여행 계획 작성 동의를 받기 전이라 조회하지 않음"
    return None if trip_plan.needs_stay(trip) else "숙소가 필요 없는 계획이라 조회하지 않음"


def _skip_stay(call: dict, reason: str) -> tuple[ToolMessage, dict]:
    """조회를 건너뛴 결과. 오류가 아니므로 재시도를 유도하지 않는다."""
    log = {"tool": call["name"], "args": call["args"], "status": "skipped", "reason": reason}
    content = f"숙소 조회를 생략했다({reason}). 이번 답변에서는 다시 호출하지 말고 숙소 없이 이어서 진행한다."
    return ToolMessage(content=content, tool_call_id=call["id"]), log


def _info_text(info: dict) -> str:
    """장소 정보 한 건을 한 줄로 쓴다. 값이 없으면 '확인 필요'다."""
    parts = []
    for label, value in place_info.compact_for_model(info).items():
        if label in ("장소", "상태"):
            continue
        if isinstance(value, dict):
            value = [f"{k} {v}" for k, v in value.items()]
        parts.append(f"{label}: {', '.join(value) if isinstance(value, list) else value}")
    return " · ".join(parts) or "확인 필요"


def _lookup_text(logs: list[dict]) -> str:
    """조회 결과를 모델 없이 글로 만든다. 예전 계획을 이어 쓰지 못하게 모델 글을 내보내지 않는 대화에서 쓴다."""
    lines = []
    for log in logs:
        if log["tool"] in trip_plan.TRIP_TOOLS or log["status"] == "skipped":
            continue
        for st in log.get("stays", []):
            lines.append(f"- [{st['name']}]({st['booking_link']})" + (f" · {st['price']}" if st.get("price") else ""))
        for p in log.get("places", []):
            lines.append(f"- [{p['name']}]({p['map_link']}) · {p['address']}")
        for info in log.get("infos", []):
            lines.append(f"- {info['name']} · {_info_text(info)}")
        if log["tool"] == "get_weather" and log["status"] == "ok":
            w = log["result"]
            lines.append(f"- {w['region']} {w['date']}({w['weekday']}) · 최고 {w['temp_max']}°C · 최저 {w['temp_min']}°C · 강수확률 {w['precip_prob']}% (출처: {w['source']})")
        elif not log.get("count"):
            lines.append("- 조회 결과를 찾지 못했어요.")
    if any(log.get("stays") for log in logs):
        lines.append("\n숙소 가격은 조회 시점 기준이며 바뀔 수 있어요. 최종 가격은 예약 페이지에서 확인해 주세요.")
    return "조회한 결과예요.\n" + "\n".join(lines) if lines else ""


def _describe(call: dict) -> str:
    args = call["args"]
    if call["name"] == save_trip_info.name:
        return f"📝 여행 정보 정리 중: {args.get('destination') or ''}".strip()
    if call["name"] == confirm_trip_plan.name:
        return "🧭 여행 계획 작성 준비 중"
    if call["name"] == "get_weather":
        return f"🌤️ 날씨 조회 중: {args.get('region', '')} {args.get('date', '')}".strip()
    if call["name"] == "get_places_info":
        return f"🕒 장소 정보 확인 중: {len(args.get('places') or [])}곳"
    if call["name"] == "find_stays":
        return f"🏨 숙소 조회 중: {args.get('keyword', '')} {args.get('check_in', '')}~{args.get('check_out', '')}".strip()
    return f"🔎 장소 검색 중: {args.get('region', '')} {args.get('category', '')}".strip()


def _result_line(log: dict) -> str:
    detail = f"{log['count']}건" if "count" in log else log["status"]
    return f"→ {log['status']} ({detail})" if "count" in log else f"→ {log['status']}"


def _stream_model(runner, messages, show: bool = True):
    """모델을 스트리밍으로 호출한다. 텍스트 답변이면 토큰을 내보내고(show=False면 내보내지 않는다), 끝에 합쳐진 전체 메시지를 반환한다.
    도구 호출 응답은 화면에 내보내지 않고 모아서 반환한다."""
    full = None
    mode = None  # 첫 의미 있는 조각으로 정한다: "text"(답변) 또는 "tool"(도구 호출)
    for chunk in runner.stream(messages):
        full = chunk if full is None else full + chunk
        if mode is None:
            if chunk.tool_call_chunks:
                mode = "tool"
            elif chunk.text:
                mode = "text" if show else "hidden"
                if not show:
                    continue
                yield {"type": "status", "label": "✍️ 답변 작성 중...", "line": ""}
        if mode == "text" and chunk.text:
            yield {"type": "token", "text": chunk.text}
    if full is None:
        raise RuntimeError("empty response")
    return full


def _trace_output(final: dict | None) -> dict:
    """루트 observation의 출력. 답변 원문은 넣지 않고 종료 이유, 호출 수, 단계별 도구·상태·건수, 답변 글자 수만 남긴다."""
    if final is None:
        return {"answer_chars": None}
    t = final["trace"]
    return {
        "answer_chars": len(final["answer"] or ""), "end": t["end"], "tool_calls": t["tool_calls"], "model_calls": t["model_calls"],
        "grounded": t["grounded"], "offer": final.get("offer"),
        "steps": [{"tool": st.get("tool"), "status": st.get("status"), "count": st.get("count")} for st in t.get("steps") or []],
    }


def ask_events(question: str, history: list[dict] | None = None, facts: dict | None = None, offer_pending=False,
               food_request: dict | None = None, trace: dict | None = None):
    """질문 하나를 처리하며 이벤트를 차례로 내보낸다(_ask_events). 처리 전체(모델 호출·도구 호출)를 Langfuse trace 하나로 묶는다.
    trace: {"session_id": 대화 ID, "tags": [...]}. 같은 session_id의 질문은 Langfuse에서 한 대화로 이어 볼 수 있다.
    루트 입력에는 질문과 조건만 넣는다. 누적 조회 사실(facts)과 대화 기록, 프롬프트 전문은 넣지 않는다."""
    trace = trace or {}
    return tracing.traced_turn(
        _ask_events(question, history, facts, offer_pending, food_request),
        name="travel_chat_turn",
        input={"question": question, "history_messages": len(history or []), "offer_pending": offer_pending,
               "food_request": {k: _scalar(food_request.get(k)) for k in FOOD_INPUT_FIELDS} if isinstance(food_request, dict) else None},
        session_id=trace.get("session_id"),
        tags=trace.get("tags"),
        metadata={"model": get_model_name(), "web_search_model": place_info._model()},
        summarize=_trace_output,
    )


def _ask_events(question: str, history: list[dict] | None = None, facts: dict | None = None, offer_pending=False, food_request: dict | None = None):
    """에이전트를 실행하며 이벤트를 차례로 내보낸다.
    facts: 지금까지 조회한 장소·날씨 사실(None이면 초안 제안 흐름을 쓰지 않는다). offer_pending: 직전에 초안 작성을 물었는지.
    final 이벤트에는 갱신된 facts와, 이번에 초안 작성을 물었는지(offer)가 들어 있다.
    {"type": "status", "label", "line"}: 진행 상황 / {"type": "token", "text"}: 답변 조각 /
    {"type": "final", "answer", "trace"}: 끝. history: [{"role": "user" | "assistant", "content": str}, ...] (이번 질문 제외)"""
    api_key = get_api_key()
    if not api_key:
        raise ChatbotError(missing_setting_message("OPENAI_API_KEY"))

    # 메시지 객체로 직접 만들어 과거 대화의 중괄호가 템플릿 변수로 해석되지 않게 한다.
    today = now_kst().date()
    today_note = (
        f"오늘은 {today.isoformat()}({weekday_name(today)})이다. 올해는 {today.year}년이다. 상대 날짜는 이 날짜 기준으로 해석한다. "
        f"사용자가 연도를 말하지 않은 날짜는 오늘 이후 가장 가까운 날짜로 보며, 도구에 날짜를 넘길 때 연도를 짐작하지 않는다."
    )
    # 대기 중인 제안의 종류: "draft"(초안 작성) 또는 "food"(맛집 추천). 옛 세션의 True는 draft다.
    kind = ("draft" if offer_pending is True else offer_pending) or None
    system = SYSTEM_PROMPT + "\n" + today_note
    track = facts is not None  # facts를 넘긴 호출자(웹 화면)만 계획 수립·초안 제안 흐름을 쓴다.
    facts = dict(facts or {})
    saves: list[list[dict]] = []  # 이번 턴에 나온 조건 저장 호출의 인자 전부(모델 응답별). 매번 턴 시작 조건에서 최종 상태를 다시 계산한다.
    refused: list[str] = []   # 이번 턴에서 거절한 조건의 안내 문구
    unread: list[str] = []    # 아직 읽지 못한 항목의 안내 문구
    locked: set[str] = set()  # 범위 밖이라 방금 지운 예전 조건. 사용자가 안내를 보기 전인 이번 턴에는 받지 않는다.
    if facts.get("trip"):
        facts["trip"], dropped = trip_plan.reopen_unsupported(facts["trip"])
        locked.update(f for e in dropped for f in trip_plan.REFUSED_FIELDS[e])
    start_trip = facts.get("trip") or {}
    was_ready = trip_plan.complete(start_trip) and start_trip["stage"] != "intake"  # 요약을 이미 보여 준 조건인지
    if start_trip.get("reset"):
        system += "\n" + RESET_NOTE
    if kind and not (kind == "plan" and start_trip.get("reset")):
        system += "\n" + OFFER_NOTES[kind]
    messages = [SystemMessage(system)]
    for m in (history or [])[-MAX_HISTORY_MESSAGES:]:
        messages.append(HumanMessage(m["content"]) if m["role"] == "user" else AIMessage(m["content"]))
    messages.append(HumanMessage(question))

    llm = ChatOpenAI(model=get_model_name(), api_key=api_key, timeout=60, max_retries=1, callbacks=tracing.langchain_callbacks())
    # 초안 도구는 제안이 대기 중일 때만 모델에게 보여준다.
    tools = list(TOOLS.values()) + ([DRAFT_TOOL] if kind == "draft" and facts else [])
    if track:  # 계획 수립 도구는 대화 상태를 가진 호출자(웹 화면)만 쓴다.
        tools.append(save_trip_info)
        if kind == "plan" and (facts.get("trip") or {}).get("stage") == "confirm":
            tools.append(confirm_trip_plan)
    llm_with_tools = llm.bind_tools(tools)
    logs: list[dict] = []
    done: set = set()
    budget = place_info.SearchBudget()
    new_lookup = False
    trip_turn = False  # 이번 턴에 계획 수립 도구를 불렀는지

    # 예외 원문에 키 일부가 포함될 수 있어 종류별 고정 문구만 사용한다.
    try:
        if food_request is not None and facts.get("draft_places"):
            # 맛집 추천: 화면 폼으로 받은 조건으로 끼니를 계산하고 반경 검색한다. 모델은 쓰지 않고, 조회한 결과만 보여준다.
            yield {"type": "status", "label": "🍽️ 끼니를 계산하는 중...", "line": f"{food_request['days']}일 · 출발 {food_request['departure']} · 귀가 {food_request['return_time']}"}
            region = (facts.get("places") or {}).get("region", "")
            try:
                food = yield from _traced_food(food_request, region, facts["draft_places"])
            except PlaceAuthError:
                log = {"tool": FOOD_LOG_TOOL, "args": dict(food_request), "status": "auth_error", "count": 0, "places": []}
                yield {"type": "token", "text": AUTH_ERROR_ANSWER}
                yield {"type": "final", "answer": AUTH_ERROR_ANSWER, "trace": build_trace([log], 0, AUTH_ERROR_ANSWER), "facts": facts, "offer": "food"}
                return
            except (ValueError, KeyError):
                raise ChatbotError("입력한 여행 정보를 확인해 주세요. (시작일 · 여행 일수 · 출발시간 · 귀가시간)") from None
            text = food_text(food)
            facts["foods"] = food
            log = {
                "tool": FOOD_LOG_TOOL, "args": {**food_request, "meals": food["total_meals"]},
                "status": "error" if food["failed"] and not food["picked"] else "success",
                "count": len(food["picked"]), "places": food["picked"],
            }
            yield {"type": "final", "answer": text, "trace": build_trace([log], 0, text), "facts": facts, "offer": False, "food": food}
            return
        yield {"type": "status", "label": "🤔 질문을 분석하는 중...", "line": ""}
        model_calls = 0
        while True:
            # 도구 한도나 모델 호출 한도에 닿으면 도구 없이 지금까지의 결과로 마무리한다.
            tool_cap, model_cap = _limits(facts)
            last = model_calls >= model_cap - 1 or len(logs) >= tool_cap
            if last:
                messages.append(SystemMessage(LIMIT_NOTICE))
            hidden = bool((facts.get("trip") or {}).get("reset"))
            response = yield from _stream_model(llm if last else llm_with_tools, messages, show=not hidden)
            model_calls += 1
            if last or not response.tool_calls:
                limit_hit = last and bool(logs)
                answer = response.text
                if hidden:  # 모델이 예전 계획을 이어 쓰거나 고쳐도 내보내지 않고, 조회 결과와 조건 재입력 안내만 보여 준다.
                    trip = facts["trip"]
                    notice = trip_plan.ask_again([trip_plan.RESET_NOTICE, *trip["reset"]], trip)
                    answer = "\n\n".join(t for t in (_lookup_text(logs), notice) if t)
                    yield {"type": "token", "text": answer}
                for text in unread:
                    if text not in answer:
                        yield {"type": "token", "text": "\n\n" + text}
                        answer += "\n\n" + text
                trace = build_trace(logs, model_calls, answer, limit_hit, tool_cap, model_cap, reason="trip_ask" if hidden else None)
                composing = (facts.get("trip") or {}).get("stage") == "compose"
                if composing:  # 계획을 작성한 실행이 끝났다. 조건이 바뀌기 전까지 다시 묻지 않는다.
                    facts = {**facts, "trip": {**facts["trip"], "stage": "done"}}
                # 장소와 날씨를 모두 조회했으면 초안 작성 여부를 한 번 묻는다(근거 검사는 답변 본문만 대상).
                if track and new_lookup and offer_ready(facts) and not composing and not hidden:
                    offer = "draft"
                elif kind == "food" and facts.get("draft_places"):
                    offer = "food"  # 맛집 입력 폼은 제출하거나 '다음에'를 누를 때까지 유지한다.
                else:
                    offer = False
                if offer == "draft":
                    yield {"type": "token", "text": "\n\n---\n" + OFFER_TEXT}
                    answer += "\n\n---\n" + OFFER_TEXT
                yield {"type": "final", "answer": answer, "trace": trace, "facts": facts, "offer": offer}
                return
            messages.append(response)
            # 조건 저장 → 초안·동의 확인 → 조회 순으로 처리한다. 같은 응답의 조회가 새 조건과 동의 여부를 따르게 하기 위해서다.
            calls = response.tool_calls
            save_calls = [c for c in calls if c["name"] == save_trip_info.name]
            trip_turn = trip_turn or any(c["name"] in trip_plan.TRIP_TOOLS for c in calls)
            if save_calls:
                # 하나씩 저장하지 않고 이번 턴의 저장을 모두 모아 최종 상태를 한 번에 계산한다.
                saves.append([c["args"] for c in save_calls])
                applied = trip_plan.apply(start_trip, saves, locked, stage=(facts.get("trip") or {}).get("stage"))
                facts = {**facts, "trip": applied.trip}
                refused, unread = applied.refused, applied.unread
                for call, errors in zip(save_calls, applied.errors[-len(save_calls):]):
                    desc = _describe(call)
                    yield {"type": "status", "label": desc, "line": desc}
                    tool_message, log = _saved_trip(call, errors, applied)
                    messages.append(tool_message)
                    logs.append(log)
                    yield {"type": "status", "label": desc, "line": _result_line(log)}
            if not refused and kind == "draft" and any(c["name"] == DRAFT_TOOL.name for c in response.tool_calls) and facts:
                # 동의를 받았으니 검사를 통과한 조회 결과만 근거로 초안을 만든다. 모델이 다시 쓰지 않는다.
                yield {"type": "status", "label": "📝 여행 계획 초안 작성 중...", "line": "조건·status 검사 후 통과한 결과만 사용"}
                draft = draft_from_facts(facts)  # 글자 스트리밍 없이 final의 draft를 화면이 카드·지도로 그린다.
                logs.append({
                    "tool": DRAFT_TOOL.name, "args": draft["cond"], "status": "partial" if draft["warnings"] else "ok",
                    "warnings": draft["warnings"], "checks": draft["checks"], "places": draft["places"],
                })
                facts["drafted"] = True
                facts["draft_places"] = [p for p in draft["view"]["places"] if "lat" in p and "lon" in p]  # 맛집 검색의 기준 장소
                # 초안 다음에는 근처 맛집 추천 여부를 묻는다(기준 장소의 좌표가 있을 때만).
                offer = "food" if facts["draft_places"] else False
                answer = draft["text"] + ("\n\n---\n" + FOOD_OFFER_TEXT if offer else "")
                yield {"type": "final", "answer": answer, "trace": build_trace(logs, model_calls, draft["text"]), "facts": facts, "offer": offer, "draft": draft["view"]}
                return
            # 거절한 조건이 있으면 안내로 턴을 끝내므로 동의 확인과 조회는 하지 않는다.
            others = [] if refused else sorted((c for c in calls if c not in save_calls), key=lambda c: c["name"] != confirm_trip_plan.name)
            for call in others:
                tool_cap, model_cap = _limits(facts)
                if len(logs) >= tool_cap:
                    messages.append(ToolMessage(content="도구 오류: 호출 한도 도달", tool_call_id=call["id"]))
                    continue
                desc = _describe(call)
                yield {"type": "status", "label": desc, "line": desc}
                if call["name"] == confirm_trip_plan.name:
                    tool_message, log, facts = _confirm_trip(call, facts)
                    messages.append(tool_message)
                    logs.append(log)
                    yield {"type": "status", "label": desc, "line": _result_line(log)}
                    continue
                skip = _stay_skip_reason(facts.get("trip") or {}, trip_turn) if call["name"] == find_stays.name else None
                tool_message, log = _skip_stay(call, skip) if skip else _run_tool(call, done, budget)
                messages.append(tool_message)
                logs.append(log)
                yield {"type": "status", "label": desc.replace("중:", "완료:"), "line": _result_line(log)}
                if log["status"] == "auth_error":
                    # 키 설정 문제는 모델에 맡기지 않고 고정 안내로 끝낸다. 재호출해도 소용없다.
                    yield {"type": "token", "text": AUTH_ERROR_ANSWER}
                    yield {"type": "final", "answer": AUTH_ERROR_ANSWER, "trace": build_trace(logs, model_calls, AUTH_ERROR_ANSWER), "facts": facts, "offer": False}
                    return
                facts, changed = merge_lookup(facts, log)
                new_lookup = new_lookup or changed
            trip = facts.get("trip") or {}
            ready = trip_turn and trip.get("stage") == "intake" and trip_plan.complete(trip) and not trip.get("reset")
            if refused and not (ready and was_ready):
                # 거절한 조건이 있으면 모델에 다시 맡기지 않고 코드가 안내하고 턴을 끝낸다.
                # 사용자가 말한 조건과 다른 값으로 동의를 받지 않도록, 이미 확인한 조건이 있을 때만 요약을 다시 보여 준다.
                text = trip_plan.ask_again([*refused, *unread], trip)
                yield {"type": "token", "text": text}
                yield {"type": "final", "answer": text, "trace": build_trace(logs, model_calls, text, False, *_limits(facts), reason="trip_ask"), "facts": facts, "offer": False}
                return
            if ready:
                # 필수 조건이 모두 모였다. 모델에 맡기지 않고 요약과 동의 질문을 고정 문구로 보여 준다.
                facts = {**facts, "trip": {**trip, "stage": "confirm"}}
                # 받지 못한 값이 있으면 요약이 이전 조건으로 나간 이유를 먼저 알린다.
                text = "\n\n".join([*dict.fromkeys([*refused, *unread]), trip_plan.summary(trip)])
                yield {"type": "token", "text": text}
                yield {"type": "final", "answer": text, "trace": build_trace(logs, model_calls, text, False, *_limits(facts), reason="trip_confirm"), "facts": facts, "offer": "plan"}
                return
    except openai.AuthenticationError:
        raise ChatbotError("API 키가 올바르지 않습니다. .env의 키를 확인해 주세요.") from None
    except openai.RateLimitError:
        raise ChatbotError("요청이 많거나 사용 한도를 초과했습니다. 잠시 후 다시 시도해 주세요.") from None
    except openai.NotFoundError:
        raise ChatbotError("모델을 찾을 수 없습니다. .env의 OPENAI_MODEL을 확인해 주세요.") from None
    except (openai.APIConnectionError, openai.APITimeoutError):
        raise ChatbotError("OpenAI 서버에 연결할 수 없습니다. 네트워크를 확인해 주세요.") from None
    except ChatbotError:
        raise
    except Exception:
        raise ChatbotError("답변을 가져오는 중 오류가 발생했습니다. 잠시 후 다시 시도해 주세요.") from None


def ask(question: str, history: list[dict] | None = None, session_id: str | None = None) -> tuple[str, dict]:
    """스트리밍이 필요 없는 호출(CLI·테스트)용. 반환: (답변 텍스트, 실행 기록 trace).
    session_id를 주면 Langfuse에서 같은 대화(session)로 묶인다."""
    trace = {"session_id": session_id, "tags": ["cli"]} if session_id else None
    final = None
    # 제너레이터를 끝까지 소비한다. 중간에 멈추면 닫히면서 trace가 중단(cancelled)으로 기록된다.
    for event in ask_events(question, history, trace=trace):
        if event["type"] == "final":
            final = event
    if final is None:
        raise ChatbotError("답변을 가져오는 중 오류가 발생했습니다. 잠시 후 다시 시도해 주세요.")
    return final["answer"], final["trace"]
