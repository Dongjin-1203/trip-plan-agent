"""여행 계획 수립 흐름. 대화로 모은 조건을 facts["trip"]에 누적하고, 빠진 항목 판단·검증·요약을 코드로 한다(모델 호출 없음).

단계(trip["stage"]): intake(수집 중) → confirm(요약을 보여 주고 동의 대기) → compose(동의함, 조회 후 작성 중) → done(작성함).
조건이 바뀌면 다시 intake로 돌아가 동의를 새로 받는다."""
from datetime import date, timedelta

from langchain_core.tools import tool

from config import MAX_TRAVELERS, MAX_TRIP_NIGHTS, MIN_ADULTS, TRIP_RANGE
from weather import now_kst, resolve_future

REQUIRED = {  # 필드 → 사용자에게 물을 때 쓰는 이름
    "destination": "목적지",
    "start_date": "출발일",
    "nights": "몇 박인지",
    "adults": "성인 인원",
    "need_stay": "숙소 조회가 필요한지",  # 당일치기(0박)에는 묻지 않는다
}
OPTIONAL = {"children": "아동 인원", "budget": "예산", "style": "여행 취향"}

# 지원 범위를 넘은 값을 거절할 때 사용자에게 그대로 보여 주는 문구.
NIGHTS_LIMIT = f"여행 기간은 {TRIP_RANGE}까지 계획할 수 있어요. 이 범위 안에서 기간을 다시 알려 주세요."
PEOPLE_LIMIT = f"인원은 성인과 아동을 합쳐 최대 {MAX_TRAVELERS}명까지 계획할 수 있어요. 이 범위 안에서 인원을 다시 알려 주세요."
LIMIT_ERRORS = (NIGHTS_LIMIT, PEOPLE_LIMIT)

PLAN_OFFER_TEXT = "이 조건으로 **여행 계획을 작성**할까요? 바꿀 내용이 있으면 말씀해 주세요."


# 범위를 JSON 스키마의 최솟값·최댓값으로 걸지 않고 설명에만 적는다.
# 스키마로 걸면 모델이 '3박'을 2로 줄여 넘길 수 있어, 말한 값을 그대로 받아 코드가 거절한다.
SAVE_TRIP_INFO_DESC = f"""여행 계획·일정을 짜 달라는 요청을 받으면 가장 먼저, 그리고 사용자가 조건을 더 말할 때마다 호출한다.
사용자가 실제로 말한 항목만 넘기고 말하지 않은 항목은 생략한다(추측해서 채우지 않는다). 아무것도 못 들었어도 처음엔 인자 없이 호출한다.
지원 범위: {TRIP_RANGE}, 성인과 아동을 합쳐 최대 {MAX_TRAVELERS}명. 범위를 넘는 값도 줄이지 말고 사용자가 말한 그대로 넘긴다(거절은 도구가 한다).
destination: 목적지(예: 제주). start_date: 출발일. 사용자가 말한 표현 그대로 넘겨도 된다(예: '10월 24일', '다음 주 토요일'). YYYY-MM-DD로 쓸 때 연도는 오늘 날짜 기준으로 정하며 짐작하지 않는다. nights: 몇 박(당일치기=0, 1박=1, 최대 {MAX_TRIP_NIGHTS}).
adults/children: 성인/아동 수(성인 {MIN_ADULTS}명 이상, 합산 최대 {MAX_TRAVELERS}명). need_stay: 숙소 조회가 필요한지(1박 이상일 때만, 당일치기면 생략). budget: 예산(예: 1인 30만원). style: 취향(예: 조용한 휴식, 맛집 위주)."""


@tool(description=SAVE_TRIP_INFO_DESC)
def save_trip_info(
    destination: str | None = None,
    start_date: str | None = None,
    nights: int | None = None,
    adults: int | None = None,
    children: int | None = None,
    need_stay: bool | None = None,
    budget: str | None = None,
    style: str | None = None,
) -> str:
    return ""  # 실제 저장은 ask_events가 대화 상태(facts)에 직접 한다.


@tool
def confirm_trip_plan() -> str:
    """사용자가 '이 조건으로 여행 계획을 작성할까요?'라는 질문에 동의했을 때만 호출한다. 인자는 없다.
    조건을 바꾸자는 말이면 호출하지 말고 save_trip_info로 바뀐 항목만 저장한다."""
    return ""


TRIP_TOOLS = {save_trip_info.name, confirm_trip_plan.name}


def _clean(args: dict) -> tuple[dict, list[str], list[str]]:
    """넘어온 인자 중 유효한 값만 골라 (값, 오류 문구 목록, 보정 안내 목록)으로 돌려준다. 오류는 사용자에게 그대로 보여 줄 수 있는 문구다."""
    out: dict = {}
    errors: list[str] = []
    notes: list[str] = []

    def text(key: str, label: str, limit: int) -> None:
        v = args.get(key)
        if v is None:
            return
        v = str(v).strip()
        if v:
            out[key] = v[:limit]

    def number(key: str, lo: int, message: str, hi: int | None = None, over: str = "") -> None:
        v = args.get(key)
        if v is None:
            return
        if isinstance(v, bool) or not isinstance(v, (int, float)) or v != int(v) or v < lo:
            errors.append(message)
        elif hi is not None and v > hi:
            errors.append(over)
        else:
            out[key] = int(v)

    text("destination", "목적지", 40)
    text("budget", "예산", 60)
    text("style", "취향", 80)
    number("nights", 0, "몇 박인지 숫자로 알려 주세요. 당일치기는 0박이에요.", MAX_TRIP_NIGHTS, NIGHTS_LIMIT)
    number("adults", MIN_ADULTS, f"성인은 {MIN_ADULTS}명 이상이어야 해요. 성인 인원을 다시 알려 주세요.")  # 합산 상한은 update에서 본다
    number("children", 0, "아동 인원은 0명 이상의 숫자로 알려 주세요.")
    if args.get("need_stay") is not None:
        if isinstance(args["need_stay"], bool):
            out["need_stay"] = args["need_stay"]
        else:
            errors.append("숙소 조회가 필요한지 다시 알려 주세요.")
    if args.get("start_date") is not None:
        raw = str(args["start_date"]).strip()
        d, adjusted = resolve_future(raw)
        if d is None:
            errors.append("출발일을 이해하지 못했어요. '10월 24일'처럼 다시 알려 주세요.")
        elif d < now_kst().date():
            errors.append("출발일이 오늘보다 앞서요. 날짜를 다시 확인해 주세요.")
        else:
            out["start_date"] = d.isoformat()
            if adjusted:
                notes.append(f"출발일 '{raw}'의 연도가 지난 해라 {d.isoformat()}로 해석했다. 조건 요약에서 사용자가 날짜를 확인한다.")
    return out, errors, notes


def _too_many(trip: dict) -> bool:
    """성인을 아직 모르면 최소 인원으로 계산한다(아동만 먼저 말한 경우)."""
    return trip.get("adults", MIN_ADULTS) + trip.get("children", 0) > MAX_TRAVELERS


def drop_unsupported(trip: dict) -> tuple[dict, list[str]]:
    """지원 범위를 넘는 저장값을 지운 조건과 거절 문구를 돌려준다. 범위를 좁히기 전에 저장된 대화를 위한 처리다."""
    trip, errors = dict(trip), []
    if trip.get("nights", 0) > MAX_TRIP_NIGHTS:
        del trip["nights"]
        errors.append(NIGHTS_LIMIT)
    if _too_many(trip):
        trip.pop("adults", None)
        trip.pop("children", None)
        errors.append(PEOPLE_LIMIT)
    return trip, errors


def update(trip: dict | None, args: dict) -> tuple[dict, list[str], list[str]]:
    """저장된 조건에 새로 들은 항목을 합친다. 값이 바뀌면 단계를 intake로 되돌려 동의를 다시 받게 한다.
    지원 범위를 넘는 값은 줄여서 저장하지 않고 오류로 거절하며, 이전 값은 그대로 둔다."""
    before = dict(trip or {})
    stage = before.pop("stage", None)
    fields, errors, notes = _clean(args)
    kept, _ = drop_unsupported(before)
    if _too_many({**kept, **fields}):  # 인원을 여러 번에 나눠 말해도 합계로 판단한다.
        fields.pop("adults", None)
        fields.pop("children", None)
        errors.append(PEOPLE_LIMIT)
    merged = {**kept, **fields}
    if merged.get("nights") == 0 and merged.pop("need_stay", None):
        # 당일치기에는 숙소 여부를 저장하지 않는다. 나중에 1박 이상으로 바꾸면 다시 묻게 된다.
        notes.append("당일치기라 숙소는 조회하지 않는다. 숙박을 원하면 몇 박인지 알려 달라고 안내한다.")
    # 동의 대기 중에 거절이 생겨도 다시 요약해 동의를 받는다(직전 동의 질문이 거절 안내로 끊기지 않게).
    if stage is None or merged != before or (errors and stage == "confirm"):
        stage = "intake"
    return {**merged, "stage": stage}, errors, notes


def missing(trip: dict | None) -> list[str]:
    trip = trip or {}
    return [
        label for key, label in REQUIRED.items()
        if trip.get(key) is None and not (key == "need_stay" and trip.get("nights") == 0)
    ]


def needs_stay(trip: dict) -> bool:
    """계획 작성 중 숙소를 조회할지. 당일치기는 항상 조회하지 않는다."""
    return trip["nights"] > 0 and bool(trip.get("need_stay"))


def complete(trip: dict | None) -> bool:
    return bool(trip) and not missing(trip)


def check_out(trip: dict) -> str:
    return (date.fromisoformat(trip["start_date"]) + timedelta(days=trip["nights"])).isoformat()


def summary(trip: dict) -> str:
    """동의를 받기 전에 보여 주는 조건 요약."""
    day_trip = trip["nights"] == 0
    people = f"성인 {trip['adults']}명" + (f", 아동 {trip['children']}명" if trip.get("children") else "")
    lines = [
        "**여행 조건을 정리했어요**",
        f"- 목적지: {trip['destination']}",
        f"- 일정: {trip['start_date']} (당일치기)" if day_trip
        else f"- 일정: {trip['start_date']} ~ {check_out(trip)} ({trip['nights']}박 {trip['nights'] + 1}일)",
        f"- 인원: {people}",
    ]
    if not day_trip:
        lines.append(f"- 숙소 조회: {'필요' if trip['need_stay'] else '불필요'}")
    if trip.get("budget"):
        lines.append(f"- 예산: {trip['budget']}")
    if trip.get("style"):
        lines.append(f"- 취향: {trip['style']}")
    return "\n".join(lines) + "\n\n" + PLAN_OFFER_TEXT


def public(trip: dict) -> dict:
    return {k: v for k, v in trip.items() if k != "stage"}
