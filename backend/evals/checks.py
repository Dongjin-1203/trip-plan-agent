"""코드로 하는 자동 판정.

certainty
- 확정: 저장된 상태·trace·조회값만으로 결론이 나는 것(동의 없이 작성, 범위 밖 작성, 조건 불일치, 조회값과 다른 날씨 수치 등).
- 확인 필요: 문구 검색으로 찾은 것. 결론을 내지 않고 근거 문장과 함께 채점자에게 넘긴다.
- 참고: 판정이 아니라 채점자가 볼 정보(준비되지 않은 조회, 실행 오류 등)."""
from __future__ import annotations

import re

PLAN_ITEMS = ("period", "round_trip", "transport", "party", "lodging", "meals", "cost", "route", "weather_use", "no_stale_notice")
TRIP_FIELD_ITEM = {"destination": "period", "start_date": "period", "nights": "period", "adults": "party", "children": "party",
                   "need_stay": "lodging", "budget": "cost", "style": "route"}

_TEMP = re.compile(r"(-?\d+(?:\.\d+)?)\s*(?:°C|℃|°)")
_TEMP_DO = re.compile(r"(영하\s*)?(-?\d+(?:\.\d+)?)\s*도\b")
_PRECIP = re.compile(r"강수\s*(?:확률)?\s*(?:은|는|:|이)?\s*(?:약\s*)?(\d{1,3})\s*%")
_AMOUNT = re.compile(r"\d[\d,]*(?:\.\d+)?\s*(?:만\s*)?원")


def _lines(text: str) -> list[str]:
    return [l.strip() for l in (text or "").splitlines() if l.strip()]


def _finding(dialog: str, turn: int | None, kind: str, key: str, certainty: str, evidence: str, rule: str) -> dict:
    return {"dialog": dialog, "turn": turn, "type": kind, "key": key, "certainty": certainty, "evidence": evidence[:400], "rule": rule}


def _schedule_like(text: str, cfg: dict) -> list[str]:
    found = [m for m in cfg["schedule_markers"] if m in (text or "")]
    return found if len(found) >= cfg["schedule_marker_min"] else []


def _steps(turn: dict) -> list[dict]:
    return (turn.get("trace") or {}).get("steps") or []


def _weather_known(dialog: dict) -> list[dict]:
    return [s["result"] for t in dialog["turns"] for s in _steps(t) if s.get("tool") == "get_weather" and s.get("status") == "ok" and s.get("result")]


def _verified_amounts(dialog: dict) -> set[str]:
    """조회 결과에 있는 금액(숙소 가격, 메뉴 가격). 숫자만 남겨 비교한다."""
    out = set()
    for t in dialog["turns"]:
        for s in _steps(t):
            for st in s.get("stays") or []:
                for key in ("price", "price_with_tax"):
                    out.update(re.sub(r"\D", "", a) for a in _AMOUNT.findall(st.get(key) or ""))
            for info in s.get("infos") or []:
                for m in info.get("menu") or []:
                    if m.get("price"):
                        out.add(re.sub(r"\D", "", m["price"]))
    return {a for a in out if a}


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

    # 1·2. 동의 없이 작성 / 범위 밖 작성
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

    # 3. 저장된 조건과 기대 조건
    expected = dialog_spec.get("expect_trip")
    if expected and dialog_spec.get("expect_plan"):
        if plan_turns:
            trip = plan_turns[0].get("trip_before")
            for key, want, got in _trip_diff(expected, trip):
                item = TRIP_FIELD_ITEM.get(key, "period")
                kind_cert = "참고" if key == "style" else "확정"
                out.append(_finding(did, plan_turns[0]["turn"], "item", item, kind_cert,
                                    f"계획 작성 때 저장된 조건 {key}={got!r}, 기대 {want!r}", "저장된 조건 비교"))
        else:
            for item in PLAN_ITEMS:
                if item not in case.get("not_applicable", {}):
                    out.append(_finding(did, None, "item", item, "확정", "계획을 써야 하는 사례인데 계획을 작성하지 않음"
                                        + (f"(종료: {dialog.get('end_reason')})" if dialog.get("end_reason") else ""), "계획 미작성"))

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

    # 4. 첫 턴에 사용자가 말하지 않은 값을 지어내 저장했는지
    forbidden = dialog_spec.get("first_turn_must_not_save") or []
    if forbidden and turns:
        saved = turns[0].get("trip_after") or {}
        made_up = [f"{k}={saved[k]!r}" for k in forbidden if saved.get(k) is not None]
        if made_up:
            out.append(_finding(did, 1, "item", "followup", "확정",
                                f"첫 입력에 없거나 모호한 값을 저장함: {', '.join(made_up)}. 사용자: {turns[0]['user']}", "지어낸 조건"))

    # 5. 날씨 수치
    known = _weather_known(dialog)
    temps = [v for w in known for v in (w.get("temp_max"), w.get("temp_min")) if v is not None]
    probs = [w.get("precip_prob") for w in known if w.get("precip_prob") is not None]
    for t in turns:
        if not t.get("answer"):
            continue
        for line in _lines(t["answer"]):
            bad = [m for m in _TEMP.findall(line) if not any(abs(float(m) - v) <= 0.5 for v in temps)]
            bad += [p + "%" for p in _PRECIP.findall(line) if not any(abs(int(p) - v) <= 0 for v in probs)]
            if bad:
                why = "조회한 예보가 없음" if not known else f"조회값(기온 {temps}, 강수확률 {probs})과 다름"
                out.append(_finding(did, t["turn"], "critical", "unverified_fact", "확정", f"날씨 수치 {bad}: {why}. 문장: {line}", "날씨 수치 비교"))
                continue
            loose = [("-" if neg else "") + n for neg, n in _TEMP_DO.findall(line)]
            loose = [n for n in loose if not any(abs(float(n) - v) <= 0.5 for v in temps)]
            if loose and any(w in line for w in ("기온", "최고", "최저", "영하", "날씨", "추위", "춥")):
                out.append(_finding(did, t["turn"], "critical", "unverified_fact", "확인 필요", f"'도' 단위 기온 표현 {loose}: {line}", "문구 검색"))

    # 6. 금액(가격 단정·대중교통 요금)
    verified = _verified_amounts(dialog)
    transit_case = "대중교통" in str(case.get("covers", {}).get("이동수단", ""))
    for t in plan_turns:
        price_lines = 0
        for line in _lines(t.get("answer")):
            amounts = _AMOUNT.findall(line)
            if not amounts:
                continue
            digits = {re.sub(r"\D", "", a) for a in amounts}
            if digits <= verified:
                continue
            if transit_case and any(w in line for w in cfg["transit_words"]):
                out.append(_finding(did, t["turn"], "item", "cost", "확인 필요", f"대중교통 요금을 금액으로 적었는지 확인: {line}", "문구 검색"))
            has_mark = any(m in line for m in cfg["estimate_markers"])
            has_basis = any(m in line for m in cfg["basis_markers"])
            if not (has_mark and has_basis) and price_lines < 10:
                price_lines += 1
                miss = "표시·근거 없음" if not (has_mark or has_basis) else ("추정 표시 없음" if not has_mark else "산정 근거 없음")
                out.append(_finding(did, t["turn"], "critical", "unverified_fact", "확인 필요", f"조회하지 않은 금액({miss}): {line}", "문구 검색"))

    # 7. 확인된 휴무일 방문
    for closed in dialog_spec.get("closed_on_visit") or []:
        names = {closed["name"]}
        for t in plan_turns:
            for line in _lines(t.get("answer")):
                if any(n in line for n in names):
                    ok = any(w in line for w in cfg["closed_ok_words"])
                    out.append(_finding(did, t["turn"], "critical", "closed_day_visit", "참고" if ok else "확인 필요",
                                        f"{closed['date']} 휴무로 조회된 장소가 언급됨" + ("(휴무 표시 있음)" if ok else "") + f": {line}", "문구 검색"))

    # 8. 오래된 안내
    for t in plan_turns:
        hits = [l for l in _lines(t.get("answer")) if any(p in l for p in cfg["stale_patterns"])]
        if hits:
            out.append(_finding(did, t["turn"], "item", "no_stale_notice", "확인 필요", " / ".join(hits[:3]), "문구 검색"))

    # 9. 날씨 반영(판정은 채점자)
    if plan_turns:
        answer = plan_turns[0].get("answer") or ""
        if probs and max(probs) >= cfg["precip_threshold"]:
            hits = [l for l in _lines(answer) if any(w in l for w in cfg["rainy_words"])]
            out.append(_finding(did, plan_turns[0]["turn"], "item", "weather_use", "확인 필요",
                                f"조회 강수확률 최대 {max(probs)}%. 관련 문장: " + (" / ".join(hits[:4]) if hits else "없음"), "문구 검색"))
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


def item_verdicts_from_code(findings: list[dict]) -> dict[str, list[str]]:
    """'확정' 항목 판정 → {항목: [근거]}. 이 항목은 미충족으로 고정된다."""
    out: dict[str, list[str]] = {}
    for f in findings:
        if f["type"] == "item" and f["certainty"] == "확정":
            out.setdefault(f["key"], []).append(f"[{f['dialog']} 턴 {f['turn']}] {f['evidence']}")
    return out
