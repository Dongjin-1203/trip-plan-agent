"""독립 채점 결과(grading.json)를 표준 채점 파일 형식으로 옮긴다.

2026-12-18 기준선의 채점 세션은 scoresheet.json을 직접 채우지 않고 판정을 grading.json의
decisions 목록(사례·반복·대화·항목마다 verdict와 evidence)으로 남겼다. compare·score는
표준 채점 파일과 score_result.json만 읽으므로, 판정과 근거를 **바꾸지 않고** 칸에 옮긴다.

- 항목: verdict(충족/미충족) → items[key].verdict, evidence → evidence. 코드·사례가 정한 칸은
  판정이 같은지만 확인한다.
- 중대 오류 후보: verdict 확정/아님 → decision 오류/오류 아님, evidence → reason.
- 통과선에서 뺀 대화(excluded)의 판정은 excluded[].grading에 기록만 한다.
- 옮길 곳이 없거나 겹치거나 빈 칸이 남으면 멈춘다. 집계 뒤 grading.json results의
  통과 여부·중대 오류 수·미충족 수와 다르면 멈춘다.
"""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path

CRITICAL_VERDICT = {"확정": "오류", "아님": "오류 아님"}


class GradingImportError(ValueError):
    pass


def to_sheet(sheet: dict, grading_doc: dict, grader: str) -> dict:
    if grading_doc.get("run_id") != sheet.get("run_id"):
        raise GradingImportError(f"run_id가 다르다: grading {grading_doc.get('run_id')} / sheet {sheet.get('run_id')}")
    out = copy.deepcopy(sheet)
    out["grader"] = grader
    entries = {(e["case_id"], e["repeat"]): e for e in out["entries"]}
    problems: list[str] = []
    filled: set[tuple] = set()
    for d in grading_doc["decisions"]:
        e = entries.get((d["case_id"], d["repeat"]))
        if e is None:
            problems.append(f"{d['id']}: 채점 파일에 없는 칸")
            continue
        excluded = {x["dialog"]: x for x in e.get("excluded") or []}
        if d.get("dialog_id") in excluded:
            excluded[d["dialog_id"]].setdefault("grading", []).append(
                {k: d.get(k) for k in ("id", "type", "key", "verdict", "evidence", "source")})
            continue
        if d["type"] == "item":
            cell = e["items"].get(d["key"])
            slot = (d["case_id"], d["repeat"], "item", d["key"])
            if cell is None:
                problems.append(f"{d['id']}: 채점표에 없는 항목")
            elif slot in filled:
                problems.append(f"{d['id']}: 같은 칸에 판정이 두 번 있다")
            elif cell["by"] in ("code", "case"):
                if d["verdict"] != cell["verdict"]:
                    problems.append(f"{d['id']}: 코드·사례가 정한 판정({cell['verdict']})과 다르다({d['verdict']})")
            else:
                cell["verdict"], cell["evidence"] = d["verdict"], d["evidence"]
            filled.add(slot)
        elif d["type"] == "critical":
            cell = next((c for c in e["critical"] if c["id"] == d["id"]), None)
            slot = (d["case_id"], d["repeat"], "critical", d["id"])
            decision = CRITICAL_VERDICT.get(d["verdict"])
            if cell is None:
                problems.append(f"{d['id']}: 채점 파일에 없는 중대 오류 후보")
            elif decision is None:
                problems.append(f"{d['id']}: 알 수 없는 판정 {d['verdict']!r}")
            elif slot in filled:
                problems.append(f"{d['id']}: 같은 칸에 판정이 두 번 있다")
            elif cell["by"] == "code":
                if decision != cell["decision"]:
                    problems.append(f"{d['id']}: 코드가 정한 판정({cell['decision']})과 다르다({decision})")
            else:
                cell["decision"], cell["reason"] = decision, d["evidence"]
            filled.add(slot)
        else:
            problems.append(f"{d['id']}: 알 수 없는 종류 {d['type']!r}")
    for (cid, rep), e in entries.items():
        problems += [f"{cid} r{rep} {k}: 판정이 옮겨지지 않았다" for k, c in e["items"].items()
                     if c["by"] == "grader" and (cid, rep, "item", k) not in filled]
        problems += [f"{c['id']}: 판정이 옮겨지지 않았다" for c in e["critical"]
                     if c["by"] == "grader" and (cid, rep, "critical", c["id"]) not in filled]
    if problems:
        raise GradingImportError("grading.json을 옮길 수 없다:\n- " + "\n- ".join(problems))
    raw = json.dumps(grading_doc, ensure_ascii=False, sort_keys=True).encode("utf-8")
    out["converted_from"] = {"file": "grading.json", "sha256": hashlib.sha256(raw).hexdigest(),
                             "note": "판정과 근거를 바꾸지 않고 옮겼다(evals/import_grading.py)"}
    return out


def check_against(result: dict, grading_doc: dict) -> None:
    """집계 결과가 채점 세션이 낸 결과와 같은지 본다(통과선 제외 대화는 빼고)."""
    want = {(r["case_id"], r["repeat"]): r for r in grading_doc["results"] if not r.get("excluded")}
    problems = []
    for row in result["rows"]:
        g = want.get((row["case_id"], row["repeat"]))
        if g is None:
            problems.append(f"{row['case_id']} r{row['repeat']}: grading.json results에 없다")
        elif (row["pass"], row["critical"], row["unmet"]) != (g["passed"], g["critical_count"], g["unmet_count"]):
            problems.append(f"{row['case_id']} r{row['repeat']}: 집계 (통과 {row['pass']}, 중대 {row['critical']}, 미충족 {row['unmet']})"
                            f" ≠ grading.json ({g['passed']}, {g['critical_count']}, {g['unmet_count']})")
    if len(want) != len(result["rows"]):
        problems.append(f"행 수가 다르다: 집계 {len(result['rows'])} / grading.json {len(want)}")
    if problems:
        raise GradingImportError("옮긴 결과가 grading.json과 다르다:\n- " + "\n- ".join(problems))


def run(folder: Path, grader: str) -> dict:
    from evals import grading, harness, report
    from evals.runner import write_json

    run_doc = json.loads((folder / "run.json").read_text(encoding="utf-8"))
    sheet = json.loads((folder / "scoresheet.json").read_text(encoding="utf-8"))
    grading_doc = json.loads((folder / "grading.json").read_text(encoding="utf-8"))
    filled = to_sheet(sheet, grading_doc, grader)
    result = grading.evaluate(filled, run_doc, harness.load("cases"), harness.load("rubric"))
    if result["overall"] not in ("통과", "불통과"):
        raise GradingImportError(f"집계가 끝나지 않았다({result['overall']}): {result['errors'][:5]}")
    check_against(result, grading_doc)
    write_json(folder / "scoresheet_graded.json", filled)
    write_json(folder / "score_result.json", result)
    (folder / "score_report.md").write_text(report.score_md(result), encoding="utf-8", newline="\n")
    return result
