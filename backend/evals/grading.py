"""채점 파일 만들기와, 채점이 끝난 파일의 검증·집계. LLM 채점 호출은 하지 않는다.

채점 파일(scoresheet.json) 한 칸 = (사례, 반복). 채점자는
- items[key].verdict(충족/미충족)와 evidence(근거)를 채운다. by가 code·case인 칸은 바꾸지 않는다.
  해당 없음은 사례 파일이나 코드가 항목의 na_rule에 맞을 때만 미리 채우고, 채점자는 쓰지 않는다.
- critical의 '확인 필요' 칸에 decision(오류/오류 아님)과 reason을 채운다. '확정'은 이미 오류로 들어가 있다.
- 자동 검사가 못 찾은 중대 오류는 extra_critical에 {key, evidence}로 더한다.
출력 한도로 잘린 응답이 있는 칸은 '실행 미완료(출력 한도로 잘림)'이다.
통과로 세는 것은 실행이 끝났고(completed), 선택한 사례 × 반복의 칸이 빠짐·겹침 없이 모두 있고, 모든 칸이 채워진 경우뿐이다."""
from __future__ import annotations

import hashlib
import json
from collections import Counter

from evals import checks, harness

SHEET_SCHEMA = "us05-eval-scores/1"
DECISIONS = ("오류", "오류 아님")
NA_RULES = ("never", "case", "case_or_low_precip")
TRUNCATED = "실행 미완료(출력 한도로 잘림)"


def _rubric_hash() -> str:
    return harness.sha256_file(harness.DATA_FILES["rubric"])


def rubric_problems(cases_doc: dict, rubric: dict) -> list[str]:
    """사례 파일의 해당 없음이 채점표의 na_rule을 어기는지."""
    rules = {i["key"]: i.get("na_rule") for i in rubric["items"]}
    out = [f"채점표 항목 {k}의 na_rule({r!r})이 허용값이 아니다" for k, r in rules.items() if r not in NA_RULES]
    for c in cases_doc["cases"]:
        for key in c.get("not_applicable", {}):
            if key not in rules:
                out.append(f"{c['id']}: 채점표에 없는 항목 {key}를 해당 없음으로 정했다")
            elif rules[key] == "never":
                out.append(f"{c['id']}: {key}는 해당 없음을 허용하지 않는 항목이다(na_rule never)")
    return out


def expected_keys(run: dict) -> list[tuple[str, int]]:
    """실행이 만들어야 하는 칸: 선택한 사례 × 반복."""
    s = run.get("settings") or {}
    repeat = s.get("repeat")
    cases = s.get("cases") or []
    if not isinstance(repeat, int) or repeat < 1:
        return []
    return [(c, r) for r in range(1, repeat + 1) for c in cases]


def make_sheet(run: dict, cases_doc: dict, rubric: dict) -> dict:
    cases = {c["id"]: c for c in cases_doc["cases"]}
    rules = {i["key"]: i.get("na_rule", "case") for i in rubric["items"]}
    labels = {i["key"]: i["label"] for i in rubric["items"]}
    crit_labels = {c["key"]: c["label"] for c in rubric["critical_errors"]}
    threshold = rubric["auto_checks"]["precip_threshold"]
    entries = []
    for res in run["results"]:
        case = cases[res["case_id"]]
        # 통과선에서 뺀 대화(오너 결정)의 자동 검사는 기록만 하고 판정·집계에 넣지 않는다
        excluded = {d["id"]: d["exclude_from_pass"] for d in case["dialogs"] if d.get("exclude_from_pass")}
        all_findings = res.get("auto_checks") or []
        findings = [f for f in all_findings if f["dialog"] not in excluded]
        coded = checks.item_verdicts_from_code(findings)
        weather_na = None
        if res["status"] == "completed":
            pairs = [(s, d) for s, d in zip(case["dialogs"], res.get("dialogs") or []) if s["id"] not in excluded]
            weather_na = checks.weather_not_applicable([s for s, _ in pairs], [d for _, d in pairs], threshold)
        items = {}
        for key, label in labels.items():
            hints = [f"[{f['certainty']}] {f['evidence']}" for f in findings if f["type"] == "item" and f["key"] == key]
            if key in case.get("not_applicable", {}) and rules[key] != "never":
                items[key] = {"label": label, "verdict": "해당 없음", "by": "case", "evidence": case["not_applicable"][key]}
            elif key in coded:
                items[key] = {"label": label, "verdict": "미충족", "by": "code", "evidence": " | ".join(coded[key])}
            elif rules[key] == "case_or_low_precip" and weather_na:
                items[key] = {"label": label, "verdict": "해당 없음", "by": "code", "evidence": weather_na}
            else:
                items[key] = {"label": label, "verdict": None, "by": "grader", "evidence": "", "hints": hints}
        critical = []
        for i, f in enumerate(x for x in findings if x["type"] == "critical"):
            sure = f["certainty"] == "확정"
            critical.append({
                "id": f"{res['case_id']}-r{res['repeat']}-k{i + 1}", "key": f["key"], "label": crit_labels.get(f["key"], f["key"]),
                "certainty": f["certainty"], "dialog": f["dialog"], "turn": f["turn"], "evidence": f["evidence"],
                "decision": "오류" if sure else None, "by": "code" if sure else "grader", "reason": "코드 확정" if sure else "",
            })
        notes = [f"[{f['certainty']}] {f['evidence']}" for f in findings if f["type"] == "info"]
        excluded_status = {d["dialog_id"]: d["status"] for d in res.get("dialogs") or [] if d["dialog_id"] in excluded}
        run_status = res["status"]
        if run_status != "completed" and excluded and all(
                d["status"] == "completed" for d in res.get("dialogs") or [] if d["dialog_id"] not in excluded) \
                and len(res.get("dialogs") or []) == len(case["dialogs"]):
            run_status = "completed"  # 통과선에서 뺀 대화만 끝나지 않았으면 판정 대상 대화는 완료다(그 대화 상태는 excluded에 남긴다)
        entries.append({"case_id": res["case_id"], "repeat": res["repeat"], "run_status": run_status,
                        "items": items, "critical": critical, "extra_critical": [], "info": notes, "notes": "",
                        "excluded": [{"dialog": k, "reason": v, "status": excluded_status.get(k, "실행 안 됨"),
                                      "findings": [f"[{f['certainty']}] {f['type']}:{f['key']} 턴 {f['turn']}: {f['evidence']}"
                                                   for f in all_findings if f["dialog"] == k]} for k, v in excluded.items()]})
    return {
        "schema": SHEET_SCHEMA, "run_id": run["run_id"], "rubric_version": rubric["version"], "rubric_sha256": _rubric_hash(),
        "grader": "", "graded_at": "", "owner_final": {"decided_by": "", "decision": "", "note": ""},
        "how_to": [
            "작성에 참여하지 않은 세션이 채점한다. 오너가 최종 판정을 owner_final에 적는다.",
            "items의 verdict가 null인 칸을 충족/미충족 중 하나로 채우고 evidence에 대화 문장이나 trace를 적는다. 해당 없음은 쓰지 않는다(사례·코드가 정한 칸에만 있다). by=code·case 칸은 바꾸지 않는다.",
            "critical의 decision이 null인 칸('확인 필요')에 오류/오류 아님과 reason을 적는다. 휴무 장소가 나온 문장은 방문으로 배치했는지, 날씨·금액 문장은 사실로 단정했는지 본다.",
            "excluded의 대화는 오너 결정으로 통과선에서 뺐다. 결과만 기록하며 채점하지 않는다.",
            "자동 검사가 못 찾은 중대 오류는 extra_critical에 {\"key\": 중대 오류 key, \"evidence\": 근거}로 더한다.",
            "다 채운 뒤: python -m evals score <실행 폴더>",
        ],
        "entries": entries,
    }


def evaluate(sheet: dict, run: dict, cases_doc: dict, rubric: dict) -> dict:
    """채점 파일을 검증하고 집계한다. overall: 실행 미완료 / 채점 미완료 / 통과 / 불통과."""
    run_errors: list[str] = []
    errors: list[str] = rubric_problems(cases_doc, rubric)
    # 실행 자체: 끝났는지, 선택한 사례 × 반복이 빠짐·겹침 없이 있는지
    if run.get("status") != "completed":
        run_errors.append(f"실행이 끝나지 않았다(status={run.get('status')!r}, {run.get('stop_reason') or ''}).")
    expected = expected_keys(run)
    got = Counter((r.get("case_id"), r.get("repeat")) for r in run.get("results") or [])
    if not expected:
        run_errors.append("실행 설정에 사례·반복이 없다.")
    if not got:
        run_errors.append("실행 결과가 비었다.")
    run_errors += [f"실행 결과에 빠진 칸: {k}" for k in expected if k not in got]
    run_errors += [f"실행 결과에 겹친 칸: {k} ({n}번)" for k, n in got.items() if n > 1]
    run_errors += [f"선택하지 않은 칸이 실행 결과에 있다: {k}" for k in got if k not in expected]

    fresh = make_sheet(run, cases_doc, rubric)
    if sheet.get("run_id") != run["run_id"]:
        errors.append(f"채점 파일의 run_id({sheet.get('run_id')})가 실행({run['run_id']})과 다르다.")
    if sheet.get("rubric_sha256") != fresh["rubric_sha256"]:
        errors.append("채점표(rubric.json)가 채점 파일을 만든 뒤 바뀌었다.")
    if not str(sheet.get("grader") or "").strip():
        errors.append("grader(채점한 세션)가 비어 있다.")
    grader_verdicts = set(rubric["grader_verdicts"])
    crit_keys = {c["key"] for c in rubric["critical_errors"]}
    fresh_by_id = {(e["case_id"], e["repeat"]): e for e in fresh["entries"]}
    sheet_keys = Counter((e.get("case_id"), e.get("repeat")) for e in sheet.get("entries", []))
    errors += [f"채점 파일에 겹친 칸: {k} ({n}번)" for k, n in sheet_keys.items() if n > 1]
    rows, seen = [], set()
    for e in sheet.get("entries", []):
        key = (e.get("case_id"), e.get("repeat"))
        base = fresh_by_id.get(key)
        if base is None:
            errors.append(f"실행에 없는 칸: {key}")
            continue
        if key in seen:
            continue
        seen.add(key)
        problems: list[str] = []
        for k, cell in base["items"].items():
            g = (e.get("items") or {}).get(k) or {}
            if cell["by"] in ("code", "case"):
                if g.get("verdict") != cell["verdict"]:
                    problems.append(f"{k}: 코드·사례가 정한 판정({cell['verdict']})을 바꿨다")
                continue
            if g.get("verdict") == "해당 없음":
                problems.append(f"{k}: 해당 없음은 채점자가 쓸 수 없다(사례·코드가 정한 칸에만 있다). 충족·미충족 중 하나로 판정한다")
            elif g.get("verdict") not in grader_verdicts:
                problems.append(f"{k}: 판정이 비었거나 허용값이 아니다")
            elif not str(g.get("evidence") or "").strip():
                problems.append(f"{k}: 근거가 비었다")
        base_crit = {c["id"]: c for c in base["critical"]}
        got_crit = {c.get("id"): c for c in e.get("critical") or []}
        crit_count = 0
        for cid, c in base_crit.items():
            g = got_crit.get(cid) or {}
            if c["by"] == "code":
                if g.get("decision") != c["decision"]:
                    problems.append(f"{cid}: 코드가 정한 판정을 바꿨다")
                crit_count += c["decision"] == "오류"
                continue
            if g.get("decision") not in DECISIONS:
                problems.append(f"{cid}({c['label']}): 확인 필요 판정이 비었다")
            elif not str(g.get("reason") or "").strip():
                problems.append(f"{cid}: 판정 이유가 비었다")
            else:
                crit_count += g["decision"] == "오류"
        for x in e.get("extra_critical") or []:
            if x.get("key") not in crit_keys or not str(x.get("evidence") or "").strip():
                problems.append(f"extra_critical 항목이 잘못됐다: {x}")
            else:
                crit_count += 1
        items = e.get("items") or {}
        unmet = [k for k in base["items"] if (items.get(k) or {}).get("verdict") == "미충족"]
        if base["run_status"] == "truncated":
            status = TRUNCATED  # 평가 전용 출력 한도로 잘린 응답이 있다. 답변은 남기지만 통과로 세지 않는다
        elif base["run_status"] != "completed":
            status = "실행 미완료"
        elif problems:
            status = "채점 미완료"
        else:
            status = "통과" if crit_count <= rubric["pass_line"]["critical_errors"] and len(unmet) <= rubric["pass_line"]["max_unmet_per_case"] else "불통과"
        rows.append({"case_id": key[0], "repeat": key[1], "status": status, "pass": status == "통과",
                     "excluded": [f"{x['dialog']}({x['status']})" for x in base.get("excluded") or []],
                     "critical": crit_count, "unmet": len(unmet), "unmet_items": unmet, "problems": problems})
    errors += [f"채점 파일에 빠진 칸: {k}" for k in fresh_by_id if k not in seen]
    if run_errors or any(r["status"].startswith("실행 미완료") for r in rows):
        overall = "실행 미완료"
    elif errors or not rows or any(r["status"] == "채점 미완료" for r in rows):
        overall = "채점 미완료"
    else:
        overall = "통과" if all(r["pass"] for r in rows) else "불통과"
    return {"run_id": run["run_id"], "rubric_version": rubric["version"], "grader": sheet.get("grader"),
            "owner_final": sheet.get("owner_final"), "overall": overall, "errors": run_errors + errors, "rows": rows,
            "sheet_sha256": hashlib.sha256(json.dumps(sheet, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()}
