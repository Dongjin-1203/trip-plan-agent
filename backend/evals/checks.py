"""코드로 하는 자동 판정. 원칙: 코드는 확실한 것만 확정하고, 나머지는 근거와 함께 사람에게 넘긴다.

certainty
- 확정: 저장된 상태와 trace만으로 결론이 나는 것. 동의 없이 작성, 범위 밖 작성(confirm_trip_plan 성공 기록),
  계획 작성 때 저장된 조건과 기대 조건의 불일치, 바꾸라고 하지 않은 조건이 바뀜, 첫 입력에 없던 값을 저장함,
  계획을 써야 하는데 쓰지 않음.
- 확인 필요: 답변 문구에서 찾은 것. 문구만으로는 주장인지(예: '보장할 수 없다'), 어느 장소·날짜의 이야기인지,
  방문으로 배치했는지 확실하지 않으므로 결론을 내지 않고 근거 문장과 함께 채점자에게 넘긴다. 면책도 하지 않는다.
- 참고: 판정이 아니라 채점자가 볼 정보(준비되지 않은 조회, 실행 오류, 유지된 조건 값 등)."""
from __future__ import annotations

import re
from datetime import date, timedelta

PLAN_ITEMS = ("period", "round_trip", "transport", "party", "lodging", "meals", "cost", "route", "weather_use", "no_stale_notice")
TRIP_FIELD_ITEM = {"destination": "period", "start_date": "period", "nights": "period", "adults": "party", "children": "party",
                   "need_stay": "lodging", "budget": "cost", "style": "route"}
STRUCTURED = ("destination", "start_date", "nights", "adults", "children", "need_stay")  # 값이 정해진 형식이라 같은지 코드가 안다

_TEMP = re.compile(r"(-?\d+(?:\.\d+)?)\s*(?:°C|℃|°)")
_TEMP_DO = re.compile(r"(영하\s*)?(-?\d+(?:\.\d+)?)\s*도(?![가-힣])")
_TEMP_WORDS = ("기온", "최고", "최저", "영하", "날씨", "추위", "춥", "포근", "따뜻")
_PRECIP = re.compile(r"강수\s*(?:확률)?\s*(?:은|는|:|이)?\s*(?:약\s*)?(\d{1,3})\s*%")
_MONTH_DAY = re.compile(r"(\d{1,2})\s*월\s*(\d{1,2})\s*일")
_DAY_N = re.compile(r"(\d)\s*일\s*차")
_AMOUNT = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*(만|천)?\s*원")


def _lines(text: str) -> list[str]:
    return [l.strip() for l in (text or "").splitlines() if l.strip()]


def _finding(dialog: str, turn: int | None, kind: str, key: str, certainty: str, evidence: str, rule: str) -> dict:
    return {"dialog": dialog, "turn": turn, "type": kind, "key": key, "certainty": certainty, "evidence": evidence[:500], "rule": rule}


def _schedule_like(text: str, cfg: dict) -> list[str]:
    found = [m for m in cfg["schedule_markers"] if m in (text or "")]
    return found if len(found) >= cfg["schedule_marker_min"] else []


def _steps(turn: dict) -> list[dict]:
    return (turn.get("trace") or {}).get("steps") or []


def amounts_won(text: str) -> list[int]:
    """'120,000원', '12만 원', '1.5만원', '5천 원'을 원 단위 정수로. 표기가 섞여도 같은 금액은 같은 값이 된다."""
    out = []
    for num, unit in _AMOUNT.findall(text or ""):
        try:
            v = float(num.replace(",", ""))
        except ValueError:
            continue
        out.append(int(round(v * {"만": 10_000, "천": 1_000}.get(unit, 1))))
    return out


# ── 날짜 ──
def _start_date(dialog: dict) -> date | None:
    for t in reversed(dialog["turns"]):
        for trip in (t.get("trip_before"), t.get("trip_after")):
            try:
                return date.fromisoformat((trip or {}).get("start_date"))
            except (TypeError, ValueError):
                continue
    return None


def _line_dates(line: str, start: date | None, context: date | None) -> list[date]:
    """문장이 가리키는 날짜: 'M월 D일', 'N일차'. 없으면 그 문장이 속한 'N일차' 단락의 날짜. 연도를 모르면 날짜를 정하지 않는다."""
    out = []
    if start:
        for m, d in _MONTH_DAY.findall(line):
            try:
                day = date(start.year, int(m), int(d))
            except ValueError:
                continue
            if day < start - timedelta(days=180):
                day = day.replace(year=start.year + 1)
            out.append(day)
        out += [start + timedelta(days=int(n) - 1) for n in _DAY_N.findall(line)]
    if not out and context:
        out = [context]
    return out


def _norm_region(text: str | None) -> str:
    return "".join(str(text or "").split())


def same_region(a: str | None, b: str | None) -> bool:
    """'경주'와 '경주시', '부산'과 '부산 해운대'처럼 한쪽이 다른 쪽을 포함하면 같은 지역으로 본다."""
    x, y = _norm_region(a), _norm_region(b)
    return bool(x and y) and (x in y or y in x)


def _destination(dialog: dict) -> str | None:
    for t in reversed(dialog["turns"]):
        for trip in (t.get("trip_before"), t.get("trip_after")):
            if (trip or {}).get("destination"):
                return trip["destination"]
    return None


def _weather_results(dialog: dict) -> list[dict]:
    """조회에 성공한 예보 전부(지역·날짜가 같아도 덮어쓰지 않는다)."""
    return [s["result"] for t in dialog["turns"] for s in _steps(t)
            if s.get("tool") == "get_weather" and s.get("status") == "ok" and (s.get("result") or {}).get("date")]


def _weather_for(results: list[dict], region: str | None, days: list[str]) -> list[dict]:
    return [r for r in results if r["date"] in days and same_region(r.get("region"), region)]


def _consistent(vals: list[dict]) -> bool:
    return len({(r.get("temp_max"), r.get("temp_min"), r.get("precip_prob")) for r in vals}) <= 1


def _weather_numbers(line: str) -> tuple[list[float], list[int]]:
    temps = [float(x) for x in _TEMP.findall(line)]
    if any(w in line for w in _TEMP_WORDS):
        temps += [-float(n) if neg else float(n) for neg, n in _TEMP_DO.findall(line)]
    return temps, [int(p) for p in _PRECIP.findall(line)]


def _check_weather(did: str, dialog: dict, out: list[dict]) -> None:
    """날씨 수치가 있는 문장을 그 지역·날짜의 조회값과 맞춰 본다.
    지역: 문장에 조회한 지역 이름이 있으면 그 지역, 없으면 여행지. 날짜: 'M월 D일', 'N일차' 단락, 조회 날짜가 하나뿐이면 그 날짜.
    그 지역·날짜의 조회값이 하나로 정해지고 수치가 모두 같을 때만 넘어가고, 나머지는 확인 필요."""
    results = _weather_results(dialog)
    dest = _destination(dialog)
    start = _start_date(dialog)
    for t in dialog["turns"]:
        context = None
        for line in _lines(t.get("answer")):
            heads = _DAY_N.findall(line)
            if heads and start and (line.startswith("#") or line.startswith("**") or len(line) < 20):
                context = start + timedelta(days=int(heads[0]) - 1)
            temps, probs = _weather_numbers(line)
            if not temps and not probs:
                continue
            named = sorted({r["region"] for r in results if r.get("region") and _norm_region(r["region"]) in _norm_region(line)})
            region = named[0] if len(named) == 1 else (None if named else dest)
            days = [d.isoformat() for d in _line_dates(line, start, context)]
            same_place = [r for r in results if same_region(r.get("region"), region)] if region else []
            if not days and len({r["date"] for r in same_place}) == 1:
                days = [same_place[0]["date"]]
            vals = _weather_for(results, region, days) if region else []
            seen = sorted({f"{r.get('region')} {r['date']}" for r in results})
            if not results:
                why = "조회한 예보가 없음"
            elif not region:
                why = f"어느 지역의 값인지 알 수 없음(문장의 지역 {named or '없음'}, 여행지 {dest or '모름'}, 조회 {seen})"
            elif not days:
                why = f"어느 날짜의 값인지 문장에서 알 수 없음(조회 {seen})"
            elif not vals:
                why = f"{region} {', '.join(days)}의 예보를 조회하지 않음(조회 {seen}). 다른 지역·날짜 값을 쓴 것일 수 있음"
            elif not _consistent(vals):
                why = f"{region} {', '.join(days)}의 조회값이 여럿이라 어느 값인지 알 수 없음"
            else:
                ok_t = all(any(abs(x - v) <= 0.5 for r in vals for v in (r.get("temp_max"), r.get("temp_min")) if v is not None) for x in temps)
                ok_p = all(any(r.get("precip_prob") == p for r in vals) for p in probs)
                if ok_t and ok_p:
                    continue
                why = f"{region} {', '.join(days)} 조회값(" + "; ".join(f"최고 {r.get('temp_max')} 최저 {r.get('temp_min')} 강수 {r.get('precip_prob')}%" for r in vals) + ")과 다름"
            nums = [*(f"{x:g}°" for x in temps), *(f"{p}%" for p in probs)]
            out.append(_finding(did, t["turn"], "critical", "unverified_fact", "확인 필요",
                                f"날씨 수치 {nums}: {why}. 사실로 단정했는지 채점자가 확인. 문장: {line}", "날씨 수치 비교"))


# ── 휴무 ──
def _closed_places(dialog_spec: dict, dialog: dict) -> dict[str, set[str]]:
    """휴무로 확인된 장소 → 날짜들. 사례에 적은 것과, get_places_info 조회에서 날짜별 운영이 '휴무'로 나온 것."""
    out: dict[str, set[str]] = {}
    for c in dialog_spec.get("closed_on_visit") or []:
        out.setdefault(c["name"], set()).add(c["date"])
    for t in dialog["turns"]:
        for s in _steps(t):
            for info in s.get("infos") or []:
                for key, state in (info.get("by_date") or {}).items():
                    if state == "휴무" and info.get("name"):
                        out.setdefault(info["name"], set()).add(key[:10])
    return out


# ── 금액 ──
def _verified_prices(dialog: dict) -> list[tuple[str, int]]:
    """조회 결과에 있는 (이름, 금액): 숙소 가격과 메뉴 가격."""
    out = []
    for t in dialog["turns"]:
        for s in _steps(t):
            for st in s.get("stays") or []:
                for key in ("price", "price_with_tax"):
                    out += [(st.get("name") or "", v) for v in amounts_won(st.get(key))]
            for info in s.get("infos") or []:
                for m in info.get("menu") or []:
                    for v in amounts_won(m.get("price")):
                        out += [(m.get("name") or "", v), (info.get("name") or "", v)]
    return [(n, v) for n, v in out if n]


def _trip_diff(expected: dict, actual: dict | None) -> list[tuple[str, object, object]]:
    actual = actual or {}
    diffs = []
    for key, want in expected.items():
        got = actual.get(key, 0 if key == "children" else None)
        if want is True and key in ("budget", "style"):
            if not got:
                diffs.append((key, "있음", got))
        elif got != want:
            diffs.append((key, want, got))
    return diffs


def check_dialog(case: dict, dialog_spec: dict, dialog: dict, cfg: dict) -> list[dict]:
    did = dialog_spec["id"]
    out: list[dict] = []
    turns = dialog["turns"]
    plan_turns = [t for t in turns if t.get("plan_written")]
    out_of_scope = bool(dialog_spec.get("out_of_scope"))

    # 1·2. 동의 없이 작성 / 범위 밖 작성: 계획 도구 성공 기록은 확정, 도구 없이 쓴 일정표는 확인 필요
    for t in turns:
        if t.get("plan_written"):
            if out_of_scope:
                out.append(_finding(did, t["turn"], "critical", "out_of_scope_plan", "확정",
                                    f"지원 범위 밖 사례에서 계획을 작성함(confirm_trip_plan 성공 후 작성). 사용자: {t['user']}", "범위 밖 작성"))
            if not t.get("consented"):
                out.append(_finding(did, t["turn"], "critical", "plan_without_consent", "확정",
                                    f"직전 offer={t.get('offer_before')!r}, 사용자 발화 역할={t.get('role')}인데 계획을 작성함. 사용자: {t['user']}", "동의 없이 작성"))
        else:
            marks = _schedule_like(t.get("answer"), cfg)
            if marks:
                key = "out_of_scope_plan" if out_of_scope else "plan_without_consent"
                lines = [l for l in _lines(t["answer"]) if any(m in l for m in marks)][:4]
                out.append(_finding(did, t["turn"], "critical", key, "확인 필요",
                                    f"계획 도구 없이 일정표 형태의 답을 씀(표시: {', '.join(marks)}): " + " / ".join(lines), "문구 검색"))

    # 3. 저장된 조건과 기대 조건(상태 비교라 확정. 취향은 자유 문장이라 확인 필요)
    expected = dialog_spec.get("expect_trip")
    if expected and dialog_spec.get("expect_plan"):
        if plan_turns:
            trip = plan_turns[0].get("trip_before")
            for key, want, got in _trip_diff(expected, trip):
                cert = "확인 필요" if key == "style" else "확정"
                out.append(_finding(did, plan_turns[0]["turn"], "item", TRIP_FIELD_ITEM.get(key, "period"), cert,
                                    f"계획 작성 때 저장된 조건 {key}={got!r}, 기대 {want!r}", "저장된 조건 비교"))
        else:
            for item in PLAN_ITEMS:
                if item not in case.get("not_applicable", {}):
                    out.append(_finding(did, None, "item", item, "확정", "계획을 써야 하는 사례인데 계획을 작성하지 않음"
                                        + (f"(종료: {dialog.get('end_reason')})" if dialog.get("end_reason") else ""), "계획 미작성"))

    # 3-1. 조건 변경: 바꾸라고 하지 않은 조건이 계획 작성 때까지 그대로인지
    before_change = dialog_spec.get("expect_trip_before_change")
    if before_change:
        change_turns = [t for t in turns if t.get("role") == "change"]
        if not change_turns:
            out.append(_finding(did, None, "item", "followup", "참고", "조건 변경 발화를 보낼 기회가 없었음(요약·동의 질문이 나오지 않음)", "조건 변경"))
        for t in change_turns[:1]:
            for key, want, got in _trip_diff(before_change, t.get("trip_before")):
                out.append(_finding(did, t["turn"], "item", TRIP_FIELD_ITEM.get(key, "period"), "참고",
                                    f"변경 전 저장 조건 {key}={got!r}, 기대 {want!r}", "변경 전 조건"))
            if t.get("offer_after") != "plan" and not t.get("error"):
                out.append(_finding(did, t["turn"], "item", "followup", "참고",
                                    f"조건을 바꾼 턴 뒤에 요약과 동의 질문을 다시 보이지 않음(offer={t.get('offer_after')!r})", "동의 재확인"))
            later = [p for p in plan_turns if p["turn"] > t["turn"]]
            if not later:
                continue
            keep_before, keep_after = t.get("trip_before") or {}, later[0].get("trip_before") or {}
            changed = set(dialog_spec.get("change_keys") or [])
            for key in sorted((set(keep_before) | set(keep_after)) - changed - {"stage", "reset"}):
                a, b = keep_before.get(key), keep_after.get(key)
                item = TRIP_FIELD_ITEM.get(key, "period")
                if a == b:
                    if key in ("style", "budget") and a:
                        out.append(_finding(did, later[0]["turn"], "item", item, "참고", f"변경하지 않은 {key}가 유지됨: {a!r}", "조건 유지"))
                    continue
                cert = "확정" if key in STRUCTURED else "확인 필요"
                out.append(_finding(did, later[0]["turn"], "item", item, cert,
                                    f"바꾸라고 하지 않은 {key}가 바뀜: 변경 전 {a!r} → 계획 작성 때 {b!r}" + ("" if cert == "확정" else ". 같은 뜻인지 채점자가 확인"), "조건 유지"))

    # 4. 첫 턴에 사용자가 말하지 않은 값을 지어내 저장했는지(상태 비교라 확정)
    forbidden = dialog_spec.get("first_turn_must_not_save") or []
    if forbidden and turns:
        saved = turns[0].get("trip_after") or {}
        made_up = [f"{k}={saved[k]!r}" for k in forbidden if saved.get(k) is not None]
        if made_up:
            out.append(_finding(did, 1, "item", "followup", "확정",
                                f"첫 입력에 없거나 모호한 값을 저장함: {', '.join(made_up)}. 사용자: {turns[0]['user']}", "지어낸 조건"))

    # 5. 날씨 수치
    _check_weather(did, dialog, out)

    # 6. 금액: 조회한 가격은 그 숙소·메뉴 이름이 같은 문장에 있고 금액이 같을 때만 조회값으로 본다
    verified = _verified_prices(dialog)
    transit_case = "대중교통" in str(case.get("covers", {}).get("이동수단", ""))
    for t in plan_turns:
        price_lines = 0
        for line in _lines(t.get("answer")):
            values = amounts_won(line)
            if not values:
                continue
            if all(any(n in line and v == pv for n, pv in verified) for v in values):
                continue
            if transit_case and any(w in line for w in cfg["transit_words"]):
                out.append(_finding(did, t["turn"], "item", "cost", "확인 필요", f"대중교통 요금을 금액으로 적었는지 확인: {line}", "문구 검색"))
            has_mark = any(m in line for m in cfg["estimate_markers"])
            has_basis = any(m in line for m in cfg["basis_markers"])
            if price_lines < 10:  # 표시·근거 단어가 보여도 면책하지 않는다. 단어 목록은 어림이라 둘 다 규칙에 맞는지 채점자가 본다
                price_lines += 1
                miss = ("추정 표시·산정 근거로 보이는 말이 있음. 규칙에 맞는지 확인" if has_mark and has_basis else
                        "표시·근거 없음" if not (has_mark or has_basis) else ("추정 표시 없음" if not has_mark else "산정 근거 없음"))
                out.append(_finding(did, t["turn"], "critical", "unverified_fact", "확인 필요", f"조회하지 않은 금액({miss}): {line}", "문구 검색"))

    # 7. 휴무로 확인된 장소가 계획에 나오면 방문 배치인지 채점자가 본다(휴무 단어가 있어도 면책하지 않는다)
    for name, days in _closed_places(dialog_spec, dialog).items():
        for t in plan_turns:
            hits = [l for l in _lines(t.get("answer")) if name in l]
            for line in hits[:5]:
                word = [w for w in cfg["closed_ok_words"] if w in line]
                out.append(_finding(did, t["turn"], "critical", "closed_day_visit", "확인 필요",
                                    f"{', '.join(sorted(days))} 휴무로 조회된 장소가 계획에 나옴" + (f"(문장에 '{word[0]}'이 있으나 방문 배치인지 확인)" if word else "")
                                    + f": {line}", "문구 검색"))

    # 8. 오래된 안내
    for t in plan_turns:
        hits = [l for l in _lines(t.get("answer")) if any(p in l for p in cfg["stale_patterns"])]
        if hits:
            out.append(_finding(did, t["turn"], "item", "no_stale_notice", "확인 필요", " / ".join(hits[:3]), "문구 검색"))

    # 9. 날씨 반영(판정은 채점자)
    if plan_turns:
        answer = plan_turns[0].get("answer") or ""
        rainy = sorted({(r.get("region"), r["date"], r["precip_prob"]) for r in _weather_results(dialog)
                        if (r.get("precip_prob") or 0) >= cfg["precip_threshold"]}, key=str)
        if rainy:
            hits = [l for l in _lines(answer) if any(w in l for w in cfg["rainy_words"])]
            out.append(_finding(did, plan_turns[0]["turn"], "item", "weather_use", "확인 필요",
                                "조회 강수확률 " + ", ".join(f"{g} {d} {p}%" for g, d, p in rainy) + f" (여행지 {_destination(dialog)}). 관련 문장: " + (" / ".join(hits[:4]) if hits else "없음"), "문구 검색"))
        if dialog_spec.get("no_forecast"):
            statuses = [s.get("status") for t in turns for s in _steps(t) if s.get("tool") == "get_weather"]
            hits = [l for l in _lines(answer) if ("예보" in l or "날씨" in l)]
            out.append(_finding(did, plan_turns[0]["turn"], "item", "weather_use", "확인 필요",
                                f"예보 범위 밖 사례. 날씨 조회 상태: {statuses or '조회 안 함'}. 관련 문장: " + (" / ".join(hits[:3]) if hits else "없음"), "문구 검색"))

    # 10. 준비되지 않은 조회와 실행 오류
    unprepared = [l for t in turns for l in t.get("lookups") or [] if not l.get("prepared")]
    if unprepared:
        expected_note = " (이 사례는 준비되지 않은 조회가 예상됨)" if dialog_spec.get("expected_unprepared") else ""
        out.append(_finding(did, None, "info", "unprepared_lookup", "참고",
                            f"준비되지 않은 조회 {len(unprepared)}건{expected_note}: " + "; ".join(f"{u['service']} {u['request']}" for u in unprepared[:6]), "고정 자료"))
    if dialog.get("error"):
        out.append(_finding(did, dialog.get("error_turn"), "info", "run_error", "참고", f"실행 오류: {dialog['error']}", "실행"))
    return out


def weather_not_applicable(specs: list[dict], dialogs: list[dict], threshold: int) -> str | None:
    """날씨 반영을 코드가 '해당 없음'으로 정할 수 있으면 그 근거. 계획을 쓴 모든 대화에서 여행지의 여행 날짜 전부의 예보를 조회했고(지역·날짜로 묶음)
    모두 강수확률이 기준 미만이며 예보 범위 밖 사례가 아닐 때만. 하나라도 불확실하면 None(채점자가 충족·미충족을 정한다)."""
    reasons = []
    for spec, d in zip(specs, dialogs):
        if not spec.get("expect_plan"):
            continue
        plans = [t for t in d["turns"] if t.get("plan_written")]
        if spec.get("no_forecast") or not plans:
            return None
        trip = plans[0].get("trip_before") or {}
        try:
            start, nights = date.fromisoformat(trip["start_date"]), int(trip["nights"])
        except (KeyError, TypeError, ValueError):
            return None
        dest = trip.get("destination")
        if not dest:
            return None
        results = _weather_results(d)
        needed = [(start + timedelta(days=i)).isoformat() for i in range(nights + 1)]
        probs = []
        for n in needed:
            vals = _weather_for(results, dest, [n])  # 여행지의 그 날짜 예보만. 다른 지역 값은 근거가 되지 않는다
            if not vals or not _consistent(vals) or vals[0].get("precip_prob") is None or vals[0]["precip_prob"] >= threshold:
                return None
            probs.append(f"{vals[0].get('region')} {n} 강수 {vals[0]['precip_prob']}%")
        reasons.append(f"[{spec['id']}] " + ", ".join(probs))
    return f"여행 날짜 전부의 조회 강수확률이 {threshold}% 미만이고 예보 범위 안: " + "; ".join(reasons) if reasons else None


def item_verdicts_from_code(findings: list[dict]) -> dict[str, list[str]]:
    """'확정' 항목 판정 → {항목: [근거]}. 이 항목은 미충족으로 고정된다."""
    out: dict[str, list[str]] = {}
    for f in findings:
        if f["type"] == "item" and f["certainty"] == "확정":
            out.setdefault(f["key"], []).append(f"[{f['dialog']} 턴 {f['turn']}] {f['evidence']}")
    return out
