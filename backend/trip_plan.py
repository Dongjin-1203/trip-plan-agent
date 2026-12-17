"""여행 계획 수립 흐름. 대화로 모은 조건을 facts["trip"]에 누적하고, 빠진 항목 판단·검증·요약을 코드로 한다(모델 호출 없음).

단계(trip["stage"]): intake(수집 중) → confirm(요약을 보여 주고 동의 대기) → compose(동의함, 조회 후 작성 중) → done(작성함).
조건이 바뀌면 다시 intake로 돌아가 동의를 새로 받는다.
trip["reset"]: 지원 범위를 좁히기 전에 저장된 대화라 조건을 다시 받아야 할 때의 안내 문구 목록. 조건이 다시 모이면 지운다."""
from dataclasses import dataclass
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

# 조건을 받지 못했을 때 사용자에게 그대로 보여 주는 문구.
NIGHTS_LIMIT = f"여행 기간은 {TRIP_RANGE}까지 계획할 수 있어요. 이 범위 안에서 기간을 다시 알려 주세요."
PEOPLE_LIMIT = f"인원은 성인과 아동을 합쳐 최대 {MAX_TRAVELERS}명까지 계획할 수 있어요. 이 범위 안에서 인원을 다시 알려 주세요."
PEOPLE_UNCLEAR = f"여행 인원을 하나로 정하지 못했어요. 성인과 아동이 각각 몇 명인지 다시 알려 주세요. 합쳐서 최대 {MAX_TRAVELERS}명까지 계획할 수 있어요."
NIGHTS_INVALID = "몇 박인지 숫자로 다시 알려 주세요. 당일치기는 0박이에요."
ADULTS_INVALID = f"성인은 {MIN_ADULTS}명 이상이어야 해요. 성인 인원을 다시 알려 주세요."
CHILDREN_INVALID = "아동 인원은 0명 이상의 숫자로 다시 알려 주세요."
DATE_PAST = "출발일이 오늘보다 앞서요. 날짜를 다시 확인해 주세요."
DATE_UNREADABLE = "출발일을 이해하지 못했어요. '10월 24일'처럼 다시 알려 주세요."
STAY_UNCLEAR = "숙소 조회가 필요한지 다시 알려 주세요."
RESET_NOTICE = "예전에 저장한 여행 조건이 지금의 지원 범위를 넘어서, 이 계획은 이어서 작성하거나 고칠 수 없어요."

PEOPLE = ("adults", "children")
# 거절 문구 → 그 턴에는 바꾸지 않는 항목. 같은 턴에 유효한 값이 함께 와도 쓰지 않는다(모델이 값을 바꿔 다시 저장하는 것을 막는다).
REFUSED_FIELDS = {
    NIGHTS_LIMIT: ("nights",), NIGHTS_INVALID: ("nights",),
    PEOPLE_LIMIT: PEOPLE, PEOPLE_UNCLEAR: PEOPLE, ADULTS_INVALID: PEOPLE, CHILDREN_INVALID: PEOPLE,
    DATE_PAST: ("start_date",),
}
# 값이 아니라 표기가 문제라 모델이 같은 턴에 고쳐 다시 저장해도 되는 오류.
RETRYABLE = {DATE_UNREADABLE: "start_date", STAY_UNCLEAR: "need_stay"}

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
    number("nights", 0, NIGHTS_INVALID, MAX_TRIP_NIGHTS, NIGHTS_LIMIT)
    number("adults", MIN_ADULTS, ADULTS_INVALID)  # 합산 상한은 apply에서 본다
    number("children", 0, CHILDREN_INVALID)
    if args.get("need_stay") is not None:
        if isinstance(args["need_stay"], bool):
            out["need_stay"] = args["need_stay"]
        else:
            errors.append(STAY_UNCLEAR)
    if args.get("start_date") is not None:
        raw = str(args["start_date"]).strip()
        d, adjusted = resolve_future(raw)
        if d is None:
            errors.append(DATE_UNREADABLE)
        elif d < now_kst().date():
            errors.append(DATE_PAST)
        else:
            out["start_date"] = d.isoformat()
            if adjusted:
                notes.append(f"출발일 '{raw}'의 연도가 지난 해라 {d.isoformat()}로 해석했다. 조건 요약에서 사용자가 날짜를 확인한다.")
    return out, errors, notes


def _too_many(trip: dict) -> bool:
    """성인을 아직 모르면 최소 인원으로 계산한다(아동만 먼저 말한 경우)."""
    return trip.get("adults", MIN_ADULTS) + trip.get("children", 0) > MAX_TRAVELERS


def reopen_unsupported(trip: dict) -> tuple[dict, list[str]]:
    """범위를 좁히기 전에 저장된 조건이 지원 범위를 넘으면 그 값을 지우고 조건 수집(intake)으로 되돌린다.
    반환: (조건, 이번에 지운 이유 문구). 범위 안이면 그대로 돌려준다."""
    trip, errors = dict(trip), []
    if trip.get("nights", 0) > MAX_TRIP_NIGHTS:
        del trip["nights"]
        errors.append(NIGHTS_LIMIT)
    if _too_many(trip):
        trip.pop("adults", None)
        trip.pop("children", None)
        errors.append(PEOPLE_LIMIT)
    if errors:
        trip.update(stage="intake", reset=errors)
    return trip, errors


@dataclass
class Applied:
    """한 턴의 저장을 모두 반영한 결과."""
    trip: dict
    errors: list[list[str]]  # 호출별 오류 문구(saves와 같은 순서)
    refused: list[str]       # 거절한 조건의 안내 문구. 사용자가 다음 입력에서 고쳐야 한다.
    unread: list[str]        # 아직 읽지 못한 항목의 안내 문구. 모델이 같은 턴에 표기를 고쳐 저장하면 사라진다.
    notes: list[str]
    waiting: bool            # 인원을 한쪽만 받아, 모델이 다른 쪽을 이어서 저장하는지 한 번 더 볼지


def _combine_people(before: dict, spoken: list[dict]) -> tuple[dict, str | None, bool]:
    """이번 턴에 전달된 인원을 실제 조합으로 묶어 (저장할 인원, 거절 문구, 한쪽만 받았는지)를 돌려준다. spoken: 호출별 인원(말한 쪽만).
    - 성인과 아동을 함께 넘긴 호출은 그대로 한 조합이다. 하나라도 최대 인원을 넘으면 거절하고, 모두 유효하면 마지막 조합을 쓴다.
    - 한쪽만 넘긴 호출끼리는 하나의 조합으로 합친다. 끝까지 한쪽만 왔으면 다른 쪽은 저장된 값으로 본다.
    - 두 방식이 섞였는데 값이 다르거나, 나눠 온 값으로 만든 조합 중 일부만 유효하면 고르지 않고 다시 묻는다."""
    pairs = [p for p in spoken if len(p) == len(PEOPLE)]
    singles = [p for p in spoken if len(p) < len(PEOPLE)]
    if pairs:
        if any(_too_many(p) for p in pairs):
            return {}, PEOPLE_LIMIT, False
        if any(not p.items() <= pairs[-1].items() for p in singles):
            return {}, PEOPLE_UNCLEAR, False
        return pairs[-1], None, False
    values = {key: [p[key] for p in singles if key in p] for key in PEOPLE}
    last = {key: v[-1] for key, v in values.items() if v}
    if len(last) == len(PEOPLE):
        over = {_too_many({"adults": a, "children": c}) for a in values["adults"] for c in values["children"]}
        if over == {False}:
            return last, None, False
        return {}, PEOPLE_LIMIT if over == {True} else PEOPLE_UNCLEAR, False
    if any(_too_many(p) for p in singles):  # 다른 쪽이 몇 명이든 넘는다.
        return {}, PEOPLE_LIMIT, False
    one_sided = any(key in before for key in PEOPLE if key not in last)
    if any(_too_many({**before, **p}) for p in singles):
        return {}, PEOPLE_LIMIT, one_sided
    return last, None, one_sided


def apply(start: dict | None, saves: list[dict], locked=(), stage: str | None = None) -> Applied:
    """턴이 시작할 때의 조건(start)에 이번 턴의 저장 호출 전부(saves)를 반영한 최종 조건을 한 번에 계산한다.
    호출마다 저장했다가 되돌리지 않으므로, 거절된 값이 단계·reset·숙소 여부에 남기는 부수 효과가 없고 유효한 값과 거절된 값의 호출 순서도 결과를 바꾸지 않는다.
    한 항목이라도 거절되면 그 항목은 시작 값을 유지하고, 다른 항목의 유효한 변경은 반영한다.
    locked: 이번 턴에 받지 않는 항목. stage: 이번 턴에 바뀐 단계(동의를 확인했으면 "compose"). 없으면 start의 단계를 쓴다."""
    before = dict(start or {})
    begin, reset = before.pop("stage", None), before.pop("reset", None)
    stage = stage or begin
    cleaned = [_clean({k: v for k, v in args.items() if k not in locked}) for args in saves]
    errors = [errs for _, errs, _ in cleaned]
    notes = [n for _, _, ns in cleaned for n in ns]
    stay_dropped = False
    for fields, _, _ in cleaned:
        if fields.get("nights") == 0:  # 당일치기에 딸려 온 숙소 값은 조건이 아니다.
            stay_dropped = bool(fields.pop("need_stay", None)) or stay_dropped

    refused_fields = {f for errs in errors for e in errs for f in REFUSED_FIELDS.get(e, ())}
    spoken = [people for fields, _, _ in cleaned if (people := {k: fields[k] for k in PEOPLE if k in fields})]
    people, one_sided = {}, False
    if spoken and not refused_fields & set(PEOPLE):
        people, problem, one_sided = _combine_people(before, spoken)
        if problem:
            refused_fields.update(PEOPLE)
            for fields, errs, _ in cleaned:
                if any(key in fields for key in PEOPLE):
                    errs.append(problem)

    changes = {k: v for fields, _, _ in cleaned for k, v in fields.items() if k not in refused_fields}
    changes.update(people)
    merged = {**before, **changes}
    if merged.get("nights") == 0:
        # 당일치기에는 숙소 여부를 저장하지 않는다. 나중에 1박 이상으로 바꾸면 다시 묻게 된다.
        if merged.pop("need_stay", None) or stay_dropped:
            notes.append("당일치기라 숙소는 조회하지 않는다. 숙박을 원하면 몇 박인지 알려 달라고 안내한다.")

    flat = list(dict.fromkeys(e for errs in errors for e in errs))
    refused = [e for e in flat if e in REFUSED_FIELDS]
    waiting = one_sided and set(refused) <= {PEOPLE_LIMIT}
    if waiting:
        notes.append(
            "성인과 아동 중 한쪽만 받아 다른 쪽은 이전에 저장한 인원으로 계산했다. 사용자가 이번에 다른 쪽 인원도 말했으면 말한 그대로 저장한다. "
            "말하지 않았으면 인원을 지어내거나 줄이지 말고 아무것도 쓰지 않고 끝낸다."
        )
    unread = [
        e for e in flat if (field := RETRYABLE.get(e)) and field not in changes and field not in refused_fields
        and not (field == "need_stay" and merged.get("nights") == 0)
    ]
    # 값이 바뀌면 동의를 새로 받는다. 동의 대기 중에 받지 못한 값이 있어도 다시 요약해 동의를 받는다(동의 질문이 거절 안내로 끊기지 않게).
    if stage is None or merged != before or ((refused or unread) and stage in ("confirm", "compose")):
        stage = "intake"
    trip = {**merged, "stage": stage}
    if reset and (refused or unread or not complete(trip)):
        trip["reset"] = reset  # 받지 못한 값 없이 조건이 모두 모여야 차단을 푼다.
    return Applied(trip, errors, refused, unread, notes, waiting)


def missing(trip: dict | None) -> list[str]:
    trip = trip or {}
    return [
        label for key, label in REQUIRED.items()
        if trip.get(key) is None and not (key == "need_stay" and trip.get("nights") == 0)
    ]


def needs_stay(trip: dict) -> bool:
    """계획 작성 중 숙소를 조회할지. 당일치기는 항상 조회하지 않는다."""
    return trip.get("nights", 0) > 0 and bool(trip.get("need_stay"))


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


def ask_again(messages: list[str], trip: dict) -> str:
    """거절 문구 뒤에 아직 필요한 항목을 붙인 안내. 모델 문구에 기대지 않고 코드가 사용자에게 보여 준다."""
    lacking = missing(trip)
    ask = "계획을 세우려면 아래 내용을 알려 주세요.\n" + "\n".join(
        f"- {label}" + (" (당일치기 가능)" if label == REQUIRED["nights"] else "") for label in lacking
    )
    return "\n\n".join([*dict.fromkeys(messages), *([ask] if lacking else [])])


def public(trip: dict) -> dict:
    return {k: v for k, v in trip.items() if k not in ("stage", "reset")}
