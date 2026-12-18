"""독립 채점 결과(grading.json)를 표준 채점 파일 형식으로 옮긴다.

2026-12-18 기준선의 채점 세션은 scoresheet.json을 직접 채우지 않고 판정을 grading.json의
decisions(판정 행)와 results(집계)로 남겼다. compare·score는 표준 채점 파일과
score_result.json만 읽으므로, 판정과 근거를 **바꾸지 않고** 옮긴다.

순서(하나라도 어긋나면 GradingImportError, 산출물은 쓰지 않는다):
1. 기준 집합: 빈 채점표와 실행 기록에서 (사례, 반복)마다 판정해야 할 행의 키를 만든다.
   - 판정 대상 대화의 항목: (대화, "item", 항목 key) — 채점표의 11개 항목 전부
   - 판정 대상 대화의 중대 오류 후보: (대화, "critical", 후보 key, 후보 id) — 채점표 critical 전부
   - 통과선에서 뺀 대화(excluded)의 항목: 사례가 해당 없음으로 정하지 않은 항목
   - 통과선에서 뺀 대화의 중대 오류 후보: (대화, "critical", 후보 key, 턴) — 실행 기록 auto_checks
2. grading.json 판정 행의 키 집합이 기준 집합과 정확히 같아야 한다(빠짐·모르는 키·중복 모두 오류).
0. 모든 판정 행·결과 행의 필수 필드와 값 종류를 먼저 검사한다(행 번호와 id를 알려 준다).
3. 판정 값 검사: 기준 행마다 코드·사례가 정한 판정(fixed)을 함께 보관하고, 포함·제외 대화
   구분 없이 같은 규칙으로 대조한다. 코드가 확정한 판정은 채점 파일이 바꿀 수 없다.
4. 집계를 판정 행에서 다시 계산해(통과 여부·중대 오류 수·미충족 수·미충족 항목) grading.json
   results와 비교한다. results 행도 (사례, 반복, 대화) 집합이 정확히 같아야 한다.
5. 채운 채점 파일을 기존 evaluate로 집계해 4의 계산과 같은지 다시 본다.

근거 보존: 판정 행의 evidence는 각 칸의 grader_evidence에 그대로 남긴다. 채점자 칸은
evidence(중대 오류는 reason)에도 같은 값을 넣고, 코드·사례 칸은 원래 자동 근거를 유지한다.
"""
from __future__ import annotations

import copy
import hashlib
import json
from collections import Counter
from pathlib import Path

CRITICAL_VERDICT = {"확정": "오류", "아님": "오류 아님"}
ITEM_VERDICTS = ("충족", "미충족", "해당 없음")


class GradingImportError(ValueError):
    pass


def _fail(title: str, problems: list[str]) -> None:
    if problems:
        shown = problems[:40] + ([f"... 외 {len(problems) - 40}건"] if len(problems) > 40 else [])
        raise GradingImportError(title + ":\n- " + "\n- ".join(shown))


def _is_int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _nonempty_str(v) -> bool:
    return isinstance(v, str) and bool(v.strip())


def validate_doc(doc) -> None:
    """변환 전에 모든 행의 필수 필드와 값 종류를 본다. 어긋난 행을 모두 알려 준다."""
    problems: list[str] = []
    if not isinstance(doc, dict):
        _fail("grading.json 형식이 맞지 않는다", ["최상위가 객체가 아니다"])
    if not _nonempty_str(doc.get("run_id")):
        problems.append("run_id가 없거나 문자열이 아니다")
    for name in ("decisions", "results"):
        if not isinstance(doc.get(name), list):
            problems.append(f"{name}가 없거나 목록이 아니다")
    _fail("grading.json 형식이 맞지 않는다", problems)
    allowed = {"item": ITEM_VERDICTS, "critical": tuple(CRITICAL_VERDICT)}
    for i, d in enumerate(doc["decisions"]):
        where = f"decisions[{i}]" + (f"({d.get('id')})" if isinstance(d, dict) and isinstance(d.get("id"), str) else "")
        if not isinstance(d, dict):
            problems.append(f"{where}: 객체가 아니다")
            continue
        for f in ("id", "case_id", "dialog_id", "key"):
            if not _nonempty_str(d.get(f)):
                problems.append(f"{where}: {f}가 없거나 문자열이 아니다")
        if not _is_int(d.get("repeat")):
            problems.append(f"{where}: repeat이 없거나 정수가 아니다")
        if d.get("type") not in allowed:
            problems.append(f"{where}: type이 없거나 item/critical이 아니다({d.get('type')!r})")
        elif "verdict" not in d:
            problems.append(f"{where}: verdict가 없다")
        elif d["verdict"] not in allowed[d["type"]]:
            problems.append(f"{where}: {d['type']} 판정 값이 허용값이 아니다({d['verdict']!r}, 허용 {allowed[d['type']]})")
        if not _nonempty_str(d.get("evidence")):
            problems.append(f"{where}: evidence가 없거나 비었다")
        if d.get("type") == "critical" and "turn" in d and not (d["turn"] is None or _is_int(d["turn"])):
            problems.append(f"{where}: turn이 정수가 아니다")
    for i, r in enumerate(doc["results"]):
        where = f"results[{i}]"
        if not isinstance(r, dict):
            problems.append(f"{where}: 객체가 아니다")
            continue
        for f in ("case_id", "dialog_id"):
            if not _nonempty_str(r.get(f)):
                problems.append(f"{where}: {f}가 없거나 문자열이 아니다")
        for f in ("repeat", "critical_count", "unmet_count"):
            if not _is_int(r.get(f)):
                problems.append(f"{where}: {f}가 없거나 정수가 아니다")
        if "passed" not in r or r["passed"] not in (True, False, None):
            problems.append(f"{where}: passed가 없거나 true/false/null이 아니다")
        if not isinstance(r.get("failures"), list) or not all(isinstance(x, str) for x in r["failures"]):
            problems.append(f"{where}: failures가 없거나 문자열 목록이 아니다")
        if "excluded" in r and not isinstance(r["excluded"], bool):
            problems.append(f"{where}: excluded가 true/false가 아니다")
    _fail("grading.json 행의 필드가 맞지 않는다", problems)


def _judged_dialog(case: dict) -> str:
    ids = [d["id"] for d in case["dialogs"] if not d.get("exclude_from_pass")]
    if len(ids) != 1:
        raise GradingImportError(f"{case['id']}: 판정 대상 대화가 하나가 아니다({ids}). 항목을 어느 대화에 붙일지 정할 수 없다")
    return ids[0]


def expected_rows(sheet: dict, run: dict, cases_doc: dict) -> dict:
    """(사례, 반복) → {행 키: 기준 정보}. 행 키는 판정 행에서도 같은 식으로 만든다(row_key)."""
    cases = {c["id"]: c for c in cases_doc["cases"]}
    results = {(r["case_id"], r["repeat"]): r for r in run["results"]}
    out = {}
    for e in sheet["entries"]:
        case = cases[e["case_id"]]
        judged = _judged_dialog(case)
        # fixed: 코드·사례가 이미 정한 판정(grading.json 표기). 포함·제외 대화 구분 없이 채점 파일이 바꿀 수 없다.
        rows = {}
        for k, cell in e["items"].items():
            rows[(judged, "item", k)] = {"kind": "item",
                                         "fixed": cell["verdict"] if cell["by"] in ("code", "case") else None}
        for c in e["critical"]:
            if c["dialog"] != judged:
                raise GradingImportError(f"{c['id']}: 판정 대상이 아닌 대화({c['dialog']})의 후보가 채점표에 있다")
            rows[(judged, "critical", c["key"], c["id"])] = {"kind": "critical",
                                                             "fixed": "확정" if c["by"] == "code" else None}
        na = case.get("not_applicable", {})
        for x in e.get("excluded") or []:
            d = x["dialog"]
            mine = [f for f in results[(e["case_id"], e["repeat"])].get("auto_checks") or [] if f["dialog"] == d]
            sure_items = {f["key"] for f in mine if f["type"] == "item" and f["certainty"] == "확정"}
            for k in e["items"]:
                if k not in na:
                    rows[(d, "item", k)] = {"kind": "excluded", "fixed": "미충족" if k in sure_items else None}
            found = [f for f in mine if f["type"] == "critical"]
            keys = Counter((d, "critical", f["key"], f["turn"]) for f in found)
            dup = [k for k, n in keys.items() if n > 1]
            if dup:
                raise GradingImportError(f"{e['case_id']} r{e['repeat']}: 제외 대화의 후보를 (key, 턴)으로 구분할 수 없다: {dup}")
            for f in found:
                rows[(d, "critical", f["key"], f["turn"])] = {"kind": "excluded",
                                                              "fixed": "확정" if f["certainty"] == "확정" else None}
        out[(e["case_id"], e["repeat"])] = rows
    return out


def row_key(d: dict, excluded_dialogs: set[str]):
    if d.get("type") == "item":
        return (d.get("dialog_id"), "item", d.get("key"))
    if d.get("type") == "critical":
        last = d.get("turn") if d.get("dialog_id") in excluded_dialogs else d.get("id")
        return (d.get("dialog_id"), "critical", d.get("key"), last)
    return (d.get("dialog_id"), d.get("type"), d.get("key"), d.get("id"))


def recount(rows: list[dict], item_order: list[str]) -> dict:
    """판정 행에서 집계를 다시 계산한다."""
    verdict = {d["key"]: d["verdict"] for d in rows if d["type"] == "item"}
    unmet = [k for k in item_order if verdict.get(k) == "미충족"]
    crit = sum(d["verdict"] == "확정" for d in rows if d["type"] == "critical")
    return {"unmet_items": unmet, "unmet": len(unmet), "critical": crit}


def convert(sheet: dict, run: dict, grading_doc: dict, cases_doc: dict, rubric: dict, grader: str) -> tuple[dict, dict]:
    """채운 채점 파일과, 판정 행에서 다시 계산한 집계({(사례, 반복, 대화): ...})를 돌려준다."""
    validate_doc(grading_doc)
    if grading_doc.get("run_id") != sheet.get("run_id") or sheet.get("run_id") != run.get("run_id"):
        raise GradingImportError(f"run_id가 다르다: grading {grading_doc.get('run_id')} / sheet {sheet.get('run_id')} / run {run.get('run_id')}")
    expected = expected_rows(sheet, run, cases_doc)
    entries = {(e["case_id"], e["repeat"]): e for e in sheet["entries"]}
    excluded_of = {k: {x["dialog"] for x in e.get("excluded") or []} for k, e in entries.items()}

    # 1~2. 판정 행 집합 = 기준 집합
    problems: list[str] = []
    got: dict = {k: Counter() for k in expected}
    by_key: dict = {}
    for d in grading_doc.get("decisions") or []:
        ck = (d.get("case_id"), d.get("repeat"))
        if ck not in expected:
            problems.append(f"{d.get('id')}: 채점표에 없는 (사례, 반복) {ck}")
            continue
        rk = row_key(d, excluded_of[ck])
        got[ck][rk] += 1
        by_key[(ck, rk)] = d
    for ck, rows in expected.items():
        want = set(rows)
        have = got[ck]
        problems += [f"{ck[0]} r{ck[1]}: 판정 행이 없다 {k}" for k in sorted(want - set(have), key=str)]
        problems += [f"{ck[0]} r{ck[1]}: 기준에 없는 판정 행 {k}" for k in sorted(set(have) - want, key=str)]
        problems += [f"{ck[0]} r{ck[1]}: 판정 행이 {n}번 있다 {k}" for k, n in have.items() if n > 1]
    _fail("grading.json의 판정 행이 채점표와 맞지 않는다", problems)

    # 3. 판정 값과 칸 채우기
    out = copy.deepcopy(sheet)
    out["grader"] = grader
    grader_verdicts = set(rubric["grader_verdicts"])
    item_order = [i["key"] for i in rubric["items"]]
    counted: dict = {}
    for ck, rows in expected.items():
        e = next(x for x in out["entries"] if (x["case_id"], x["repeat"]) == ck)
        excluded_rows: dict = {}
        for rk, info in rows.items():
            d = by_key[(ck, rk)]
            ev = d["evidence"]  # 필드·값 종류는 validate_doc에서 이미 확인했다
            # 한 갈래: 코드·사례가 정한 판정은 포함·제외 대화 모두 같은 규칙으로 바꿀 수 없다
            if info["fixed"] is not None:
                if d["verdict"] != info["fixed"]:
                    problems.append(f"{d['id']}: 코드·사례가 정한 판정({info['fixed']})과 다르다({d['verdict']})")
                    continue
            elif info["kind"] in ("item", "excluded") and rk[1] == "item" and d["verdict"] not in grader_verdicts:
                problems.append(f"{d['id']}: 채점자 칸에 허용되지 않는 판정 {d['verdict']!r}")
                continue
            if info["kind"] == "item":
                cell = e["items"][rk[2]]
                if info["fixed"] is None:
                    cell["verdict"], cell["evidence"] = d["verdict"], ev
                cell["grader_evidence"] = ev
            elif info["kind"] == "critical":
                cell = next(c for c in e["critical"] if c["id"] == rk[3])  # out(복사본)의 칸
                if info["fixed"] is None:
                    cell["decision"], cell["reason"] = CRITICAL_VERDICT[d["verdict"]], ev
                cell["grader_evidence"] = ev
            else:
                excluded_rows.setdefault(rk[0], []).append(d)
        judged_rows = [by_key[(ck, rk)] for rk, info in rows.items() if info["kind"] != "excluded"]
        counted[(ck[0], ck[1], rk_dialog(rows))] = {**recount(judged_rows, item_order), "excluded": False}
        for x in e.get("excluded") or []:
            mine = sorted(excluded_rows.get(x["dialog"], []), key=lambda d: (d["type"], str(d.get("key")), str(d.get("turn"))))
            x["grading"] = [{k: d.get(k) for k in ("id", "type", "key", "turn", "verdict", "evidence", "source") if k in d}
                            for d in mine]
            counted[(ck[0], ck[1], x["dialog"])] = {**recount(mine, item_order), "excluded": True}
    _fail("grading.json의 판정 값이 맞지 않는다", problems)
    for (cid, rep, dlg), c in counted.items():
        if not c["excluded"]:
            c["pass"] = c["critical"] <= rubric["pass_line"]["critical_errors"] and c["unmet"] <= rubric["pass_line"]["max_unmet_per_case"]
    raw = json.dumps(grading_doc, ensure_ascii=False, sort_keys=True).encode("utf-8")
    out["converted_from"] = {"file": "grading.json", "sha256": hashlib.sha256(raw).hexdigest(),
                             "note": "판정은 바꾸지 않고 옮겼다. 채점 세션의 근거는 각 칸의 grader_evidence에 있다(evals/import_grading.py)"}
    return out, counted


def rk_dialog(rows: dict) -> str:
    return next(rk[0] for rk, info in rows.items() if info["kind"] == "item")


def check_results(counted: dict, grading_doc: dict) -> None:
    """grading.json results를 판정 행에서 다시 계산한 집계와 비교한다(행 집합·통과·개수·미충족 항목)."""
    problems: list[str] = []
    keys = Counter((r.get("case_id"), r.get("repeat"), r.get("dialog_id")) for r in grading_doc.get("results") or [])
    problems += [f"results 행이 {n}번 있다: {k}" for k, n in keys.items() if n > 1]
    problems += [f"results에 행이 없다: {k}" for k in counted if k not in keys]
    problems += [f"results에 모르는 행이 있다: {k}" for k in keys if k not in counted]
    for r in grading_doc.get("results") or []:
        k = (r.get("case_id"), r.get("repeat"), r.get("dialog_id"))
        c = counted.get(k)
        if c is None:
            continue
        if bool(r.get("excluded")) != c["excluded"]:
            problems.append(f"{k}: excluded 표시가 다르다")
        if (r.get("critical_count"), r.get("unmet_count")) != (c["critical"], c["unmet"]):
            problems.append(f"{k}: 개수 (중대 {r.get('critical_count')}, 미충족 {r.get('unmet_count')}) ≠ 판정 행 ({c['critical']}, {c['unmet']})")
        if sorted(r.get("failures") or []) != sorted(c["unmet_items"]):
            problems.append(f"{k}: 미충족 항목 {r.get('failures')} ≠ 판정 행 {c['unmet_items']}")
        want_pass = None if c["excluded"] else c["pass"]
        if r.get("passed") != want_pass:
            problems.append(f"{k}: 통과 여부 {r.get('passed')} ≠ 판정 행 {want_pass}")
    _fail("grading.json results가 판정 행과 다르다", problems)


def check_evaluate(result: dict, counted: dict) -> None:
    problems = []
    judged = {(k[0], k[1]): v for k, v in counted.items() if not v["excluded"]}
    for row in result["rows"]:
        c = judged.get((row["case_id"], row["repeat"]))
        if c is None or (row["pass"], row["critical"], row["unmet"], row["unmet_items"]) != (c["pass"], c["critical"], c["unmet"], c["unmet_items"]):
            problems.append(f"{row['case_id']} r{row['repeat']}: 표준 집계 {row['pass'], row['critical'], row['unmet_items']} ≠ 판정 행 {c}")
    if len(result["rows"]) != len(judged):
        problems.append(f"행 수가 다르다: 표준 집계 {len(result['rows'])} / 판정 행 {len(judged)}")
    _fail("표준 집계가 판정 행과 다르다", problems)


def build(folder: Path, grader: str) -> tuple[dict, dict]:
    """파일을 쓰지 않고 채운 채점 파일과 표준 집계를 만든다."""
    from evals import grading, harness

    run_doc = json.loads((folder / "run.json").read_text(encoding="utf-8"))
    sheet = json.loads((folder / "scoresheet.json").read_text(encoding="utf-8"))
    try:
        grading_doc = json.loads((folder / "grading.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as err:
        raise GradingImportError(f"grading.json을 읽을 수 없다: {err}") from err
    cases_doc, rubric = harness.load("cases"), harness.load("rubric")
    filled, counted = convert(sheet, run_doc, grading_doc, cases_doc, rubric, grader)
    check_results(counted, grading_doc)
    result = grading.evaluate(filled, run_doc, cases_doc, rubric)
    if result["overall"] not in ("통과", "불통과"):
        raise GradingImportError(f"집계가 끝나지 않았다({result['overall']}): {result['errors'][:5]}")
    check_evaluate(result, counted)
    return filled, result


def run(folder: Path, grader: str) -> dict:
    from evals import report
    from evals.runner import write_json

    filled, result = build(folder, grader)  # 모든 검사를 통과한 뒤에만 쓴다
    write_json(folder / "scoresheet_graded.json", filled)
    write_json(folder / "score_result.json", result)
    (folder / "score_report.md").write_text(report.score_md(result), encoding="utf-8", newline="\n")
    return result
