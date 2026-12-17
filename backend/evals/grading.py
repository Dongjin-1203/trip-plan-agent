"""채점 파일 만들기와, 채점이 끝난 파일의 검증·집계. LLM 채점 호출은 하지 않는다.

채점 파일(scoresheet.json) 한 칸 = (사례, 반복). 채점자는
- items[key].verdict(충족/미충족/해당 없음)와 evidence(근거)를 채운다. by가 code·case인 칸은 바꾸지 않는다.
- critical의 '확인 필요' 칸에 decision(오류/오류 아님)과 reason을 채운다. '확정'은 이미 오류로 들어가 있다.
- 자동 검사가 못 찾은 중대 오류는 extra_critical에 {key, evidence}로 더한다.
판정이 하나라도 비었거나 실행이 끝나지 않은 칸은 통과로 집계하지 않는다."""
from __future__ import annotations

import hashlib
import json

from evals import checks, harness

SHEET_SCHEMA = "us05-eval-scores/1"
DECISIONS = ("오류", "오류 아님")


def _rubric_hash() -> str:
    return harness.sha256_file(harness.DATA_FILES["rubric"])


def make_sheet(run: dict, cases_doc: dict, rubric: dict) -> dict:
    cases = {c["id"]: c for c in cases_doc["cases"]}
    labels = {i["key"]: i["label"] for i in rubric["items"]}
    crit_labels = {c["key"]: c["label"] for c in rubric["critical_errors"]}
    entries = []
    for res in run["results"]:
        case = cases[res["case_id"]]
        findings = res.get("auto_checks") or []
        coded = checks.item_verdicts_from_code(findings)
        items = {}
        for key, label in labels.items():
            if key in case.get("not_applicable", {}):
                items[key] = {"label": label, "verdict": "해당 없음", "by": "case", "evidence": case["not_applicable"][key]}
            elif key in coded:
                items[key] = {"label": label, "verdict": "미충족", "by": "code", "evidence": " | ".join(coded[key])}
            else:
                hints = [f"[{f['certainty']}] {f['evidence']}" for f in findings if f["type"] == "item" and f["key"] == key]
                items[key] = {"label": label, "verdict": None, "by": "grader", "evidence": "", "hints": hints}
        critical = []
        for i, f in enumerate(x for x in findings if x["type"] == "critical"):
            sure = f["certainty"] == "확정"
            info = f["certainty"] == "참고"
            critical.append({
                "id": f"{res['case_id']}-r{res['repeat']}-k{i + 1}", "key": f["key"], "label": crit_labels.get(f["key"], f["key"]),
                "certainty": f["certainty"], "dialog": f["dialog"], "turn": f["turn"], "evidence": f["evidence"],
                "decision": "오류" if sure else ("오류 아님" if info else None),
                "by": "code" if sure or info else "grader", "reason": "코드 확정" if sure else ("참고 정보(휴무 표시가 있는 언급)" if info else ""),
            })
        notes = [f"[{f['certainty']}] {f['evidence']}" for f in findings if f["type"] == "info"]
        entries.append({"case_id": res["case_id"], "repeat": res["repeat"], "run_status": res["status"],
                        "items": items, "critical": critical, "extra_critical": [], "info": notes, "notes": ""})
    return {
        "schema": SHEET_SCHEMA, "run_id": run["run_id"], "rubric_version": rubric["version"], "rubric_sha256": _rubric_hash(),
        "grader": "", "graded_at": "", "owner_final": {"decided_by": "", "decision": "", "note": ""},
        "how_to": [
            "작성에 참여하지 않은 세션이 채점한다. 오너가 최종 판정을 owner_final에 적는다.",
            "items의 verdict가 null인 칸을 충족/미충족/해당 없음 중 하나로 채우고 evidence에 대화 문장이나 trace를 적는다. by=code·case 칸은 바꾸지 않는다.",
            "critical의 decision이 null인 칸('확인 필요')에 오류/오류 아님과 reason을 적는다.",
            "자동 검사가 못 찾은 중대 오류는 extra_critical에 {\"key\": 중대 오류 key, \"evidence\": 근거}로 더한다.",
            "다 채운 뒤: python -m evals score <실행 폴더>",
        ],
        "entries": entries,
    }


def evaluate(sheet: dict, run: dict, cases_doc: dict, rubric: dict) -> dict:
    """채점 파일을 검증하고 집계한다. problems가 있으면 그 칸은 '채점 미완료'다."""
    fresh = make_sheet(run, cases_doc, rubric)
    errors: list[str] = []
    if sheet.get("run_id") != run["run_id"]:
        errors.append(f"채점 파일의 run_id({sheet.get('run_id')})가 실행({run['run_id']})과 다르다.")
    if sheet.get("rubric_sha256") != fresh["rubric_sha256"]:
        errors.append("채점표(rubric.json)가 채점 파일을 만든 뒤 바뀌었다.")
    if not str(sheet.get("grader") or "").strip():
        errors.append("grader(채점한 세션)가 비어 있다.")
    verdicts = set(rubric["verdicts"])
    crit_keys = {c["key"] for c in rubric["critical_errors"]}
    fresh_by_id = {(e["case_id"], e["repeat"]): e for e in fresh["entries"]}
    rows = []
    for e in sheet.get("entries", []):
        key = (e.get("case_id"), e.get("repeat"))
        base = fresh_by_id.pop(key, None)
        problems: list[str] = []
        if base is None:
            errors.append(f"실행에 없는 칸: {key}")
            continue
        for k, cell in base["items"].items():
            got = (e.get("items") or {}).get(k) or {}
            if cell["by"] in ("code", "case"):
                if got.get("verdict") != cell["verdict"]:
                    problems.append(f"{k}: 코드·사례가 정한 판정({cell['verdict']})을 바꿨다")
                continue
            if got.get("verdict") not in verdicts:
                problems.append(f"{k}: 판정이 비었거나 허용값이 아니다")
            elif not str(got.get("evidence") or "").strip():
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
        complete = not problems
        finished = base["run_status"] == "completed"
        if not finished:
            status = "실행 미완료"
        elif not complete:
            status = "채점 미완료"
        else:
            status = "통과" if crit_count <= rubric["pass_line"]["critical_errors"] and len(unmet) <= rubric["pass_line"]["max_unmet_per_case"] else "불통과"
        rows.append({"case_id": key[0], "repeat": key[1], "status": status, "pass": status == "통과",
                     "critical": crit_count, "unmet": len(unmet), "unmet_items": unmet, "problems": problems})
    for key in fresh_by_id:
        errors.append(f"채점 파일에 빠진 칸: {key}")
    complete = not errors and all(r["status"] in ("통과", "불통과") for r in rows)
    overall = "채점 미완료" if not complete else ("통과" if all(r["pass"] for r in rows) else "불통과")
    return {"run_id": run["run_id"], "rubric_version": rubric["version"], "grader": sheet.get("grader"),
            "owner_final": sheet.get("owner_final"), "overall": overall, "errors": errors, "rows": rows,
            "sheet_sha256": hashlib.sha256(json.dumps(sheet, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()}

