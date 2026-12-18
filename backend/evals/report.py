"""사람이 읽는 요약, 채점 결과, 두 실행의 비교표(마크다운)."""
from __future__ import annotations


def _cost(v) -> str:
    return f"${v:.4f}" if isinstance(v, (int, float)) else str(v)


def _count(findings: list[dict], kind: str, certainty: str) -> int:
    return sum(1 for f in findings if f["type"] == kind and f["certainty"] == certainty)


def case_rows(run: dict) -> list[dict]:
    """자동 검사 개수는 통과선 판단 대상 대화만 센다. 통과선에서 뺀 대화(excluded_dialogs)는 excluded로 따로 보인다."""
    rows = []
    for res in run["results"]:
        excluded = res.get("excluded_dialogs") or {}
        f = [x for x in res.get("auto_checks") or [] if x["dialog"] not in excluded]
        calls = [c for d in res["dialogs"] for t in d["turns"] for c in t["model_calls"]]
        costs = [c.get("cost_usd") for c in calls]
        rows.append({
            "case_id": res["case_id"], "repeat": res["repeat"], "status": res["status"],
            "turns": sum(len(d["turns"]) for d in res["dialogs"]),
            "plan": sum(1 for d in res["dialogs"] for t in d["turns"] if t.get("plan_written") and not t.get("truncated")),
            "truncated": sum(1 for d in res["dialogs"] for t in d["turns"] if t.get("truncated")),
            "crit_sure": _count(f, "critical", "확정"), "crit_check": _count(f, "critical", "확인 필요"),
            "item_sure": _count(f, "item", "확정"), "item_check": _count(f, "item", "확인 필요"),
            "unprepared": sum(d.get("unprepared_lookups", 0) for d in res["dialogs"]),
            "calls": len(calls),
            "tokens": (sum(c.get("input_tokens") or 0 for c in calls), sum(c.get("output_tokens") or 0 for c in calls)),
            "cost": sum(c for c in costs if c is not None) if calls and all(c is not None for c in costs) else ("모름" if calls else 0.0),
            "sec": round(sum(d.get("sec") or 0 for d in res["dialogs"]), 1),
            "errors": [d["error"] for d in res["dialogs"] if d.get("error")],
            "excluded": [f"{d['dialog_id']}({d['status']})" for d in res["dialogs"] if d["dialog_id"] in excluded],
        })
    return rows


def summary_md(run: dict) -> str:
    u = run.get("usage") or {}
    code = run["code"]
    lines = [
        f"# 평가 실행 요약 — {run['run_id']}",
        "",
        f"- 상태: **{run['status']}**" + (f" ({run['stop_reason']})" if run.get("stop_reason") else ""),
        f"- 방식: {run['mode']} · 실행일(KST) {run['run_date_kst']} · 고정 기준일 {run['base_date']}",
        f"- 코드: {code.get('commit')} · 미커밋 변경 {'있음(' + str(code.get('dirty_files')) + '개 파일)' if code.get('dirty') else '없음' if code.get('dirty') is False else '확인 못 함'}",
        f"- 모델: 요청 {run['model']['requested']} · 응답 {', '.join(run['model'].get('response_models') or []) or '-'}",
        f"- 설정: 온도 {run['settings']['temperature']} · 재시도 {run['settings']['max_retries']} · 반복 {run['settings']['repeat']}",
        f"- 상한: 호출 {run['limits']['max_calls']}회 · 비용 {run['limits']['max_cost_usd']}",
        f"- 사용량: 호출 {u.get('calls')}회 · 입력 {u.get('input_tokens')}(캐시 {u.get('cached_tokens')}) · 출력 {u.get('output_tokens')} 토큰 · 계산 비용 {_cost(u.get('cost_usd'))}"
        + (f" ({u['cost_note']})" if u.get("cost_note") else "") + f" · 걸린 시간 {run.get('elapsed_sec')}초",
        f"- 자료 버전: " + ", ".join(f"{k} {v['version']}({v['sha256'][:8]})" for k, v in run["data"].items()),
    ]
    if run.get("truncated_turns"):
        lines.append(f"- ⚠ 출력 한도로 잘린 응답 {len(run['truncated_turns'])}건: 그 칸은 통과로 세지 않는다(실행 미완료). "
                     + ", ".join(f"{x['case_id']} 반복 {x['repeat']} {x['dialog']} 턴 {x['turn']}" for x in run["truncated_turns"][:5]))
    if run.get("network_blocked"):
        lines.append(f"- ⚠ 막은 네트워크 접근: {', '.join(run['network_blocked'][:5])}")
    lines += [
        "",
        "통과선 제외: " + ("; ".join(sorted({f"{r['case_id']} {k} — {v}" for r in run["results"] for k, v in (r.get("excluded_dialogs") or {}).items()})) or "없음")
        + ". 이 대화는 실행·기록하지만 표의 자동 검사 개수와 통과 판정에 넣지 않는다.",
        "",
        "자동 검사는 '확정'(코드 판정)과 '확인 필요'(문구 검색, 채점자가 판정)로 나뉜다. 최종 판정은 scoresheet.json을 채운 뒤 `python -m evals score`로 낸다.",
        "",
        "| 사례 | 반복 | 상태 | 턴 | 계획 작성 | 중대 오류 확정 | 중대 오류 확인 필요 | 미충족 확정 | 항목 확인 필요 | 준비 안 된 조회 | 호출 | 토큰(입/출) | 계산 비용 | 초 |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in case_rows(run):
        warn = f"⚠ {r['unprepared']}" if r["unprepared"] else "0"
        status = r["status"] + (f" ⚠ 잘림 {r['truncated']}" if r["truncated"] else "")
        if r["excluded"]:
            status += " · 통과선 제외: " + ", ".join(r["excluded"])
        lines.append(f"| {r['case_id']} | {r['repeat']} | {status} | {r['turns']} | {r['plan']} | {r['crit_sure']} | {r['crit_check']} | "
                     f"{r['item_sure']} | {r['item_check']} | {warn} | {r['calls']} | {r['tokens'][0]}/{r['tokens'][1]} | {_cost(r['cost'])} | {r['sec']} |")
    lines += ["", "## 자동 검사 내용", ""]
    for res in run["results"]:
        f = res.get("auto_checks") or []
        if not f:
            continue
        lines.append(f"### {res['case_id']} (반복 {res['repeat']})")
        excluded = res.get("excluded_dialogs") or {}
        for x in f:
            tag = " [통과선 제외·기록만]" if x["dialog"] in excluded else ""
            lines.append(f"- [{x['certainty']}]{tag} {x['type']}:{x['key']} — {x['dialog']} 턴 {x['turn']}: {x['evidence']}")
        lines.append("")
    return "\n".join(lines) + "\n"


def score_md(result: dict) -> str:
    lines = [f"# 채점 결과 — {result['run_id']}", "", f"- 종합: **{result['overall']}** (채점표 {result['rubric_version']}, 채점 {result.get('grader') or '-'})"]
    of = result.get("owner_final") or {}
    lines.append(f"- 오너 최종 판정: {of.get('decision') or '아직 없음'}" + (f" ({of.get('decided_by')})" if of.get("decided_by") else ""))
    for e in result["errors"]:
        lines.append(f"- ⚠ {e}")
    lines += ["", "| 사례 | 반복 | 판정 | 중대 오류 | 미충족 | 미충족 항목 | 남은 칸 | 통과선 제외(기록만) |", "|---|---|---|---|---|---|---|---|"]
    for r in result["rows"]:
        lines.append(f"| {r['case_id']} | {r['repeat']} | {r['status']} | {r['critical']} | {r['unmet']} | {', '.join(r['unmet_items']) or '-'} | {len(r['problems'])} | {', '.join(r.get('excluded') or []) or '-'} |")
    return "\n".join(lines) + "\n"


def compare_md(a: dict, b: dict, score_a: dict | None = None, score_b: dict | None = None) -> str:
    def per_case(run, score):
        rows = {}
        for r in case_rows(run):
            k = r["case_id"]
            cur = rows.setdefault(k, {"n": 0, "crit_sure": 0, "crit_check": 0, "calls": 0, "cost": 0.0, "sec": 0.0, "pass": None, "unmet": None})
            cur["n"] += 1
            cur["crit_sure"] += r["crit_sure"]
            cur["crit_check"] += r["crit_check"]
            cur["calls"] += r["calls"]
            cur["cost"] = cur["cost"] + r["cost"] if isinstance(cur["cost"], float) and isinstance(r["cost"], (int, float)) else "모름"
            cur["sec"] += r["sec"]
        # 반복 통과율의 분모는 계획한 반복 수다. 판정이 난(통과·불통과) 반복만 세고, 실행·채점이 끝나지 않았으면 보류한다.
        planned = run["settings"].get("repeat") or 0
        decided_overall = (score or {}).get("overall") in ("통과", "불통과")
        for cid in run["settings"].get("cases") or []:
            rows.setdefault(cid, {"n": 0, "crit_sure": 0, "crit_check": 0, "calls": 0, "cost": 0.0, "sec": 0.0, "pass": None, "unmet": None})
        if not score:
            return rows
        for cid, cur in rows.items():
            decided = [x for x in score.get("rows", []) if x["case_id"] == cid and x["status"] in ("통과", "불통과")]
            passed = sum(1 for x in decided if x["pass"])
            if decided_overall and len(decided) == planned:
                cur["pass"] = f"{passed}/{planned}"
            else:
                cur["pass"] = f"보류(계획 {planned}회 중 판정 {len(decided)}회, 통과 {passed}회, 미완료·누락 {planned - len(decided)}회)"
            cur["unmet"] = max([x["unmet"] for x in decided], default=None)
        return rows

    ra, rb = per_case(a, score_a), per_case(b, score_b)
    lines = [
        "# 두 실행 비교", "",
        "| | A | B |", "|---|---|---|",
        f"| 실행 | {a['run_id']} | {b['run_id']} |",
        f"| 코드 | {a['code'].get('commit')}{' (미커밋 변경)' if a['code'].get('dirty') else ''} | {b['code'].get('commit')}{' (미커밋 변경)' if b['code'].get('dirty') else ''} |",
        f"| 모델(요청/응답) | {a['model']['requested']} / {', '.join(a['model'].get('response_models') or []) or '-'} | {b['model']['requested']} / {', '.join(b['model'].get('response_models') or []) or '-'} |",
        f"| 반복(계획) | {a['settings']['repeat']} | {b['settings']['repeat']} |",
        f"| 실행 상태 | {a.get('status')} | {b.get('status')} |",
        f"| 자료 해시(cases/fixtures/rubric) | {'/'.join(a['data'][k]['sha256'][:8] for k in ('cases', 'fixtures', 'rubric'))} | {'/'.join(b['data'][k]['sha256'][:8] for k in ('cases', 'fixtures', 'rubric'))} |",
        f"| 채점 종합 | {(score_a or {}).get('overall', '채점 전')} | {(score_b or {}).get('overall', '채점 전')} |",
        f"| 계산 비용 | {_cost((a.get('usage') or {}).get('cost_usd'))} | {_cost((b.get('usage') or {}).get('cost_usd'))} |",
        "",
    ]
    excl = sorted({f"{r['case_id']} {k}" for run in (a, b) for r in run["results"] for k in (r.get("excluded_dialogs") or {})})
    if excl:
        lines += [f"통과선 제외(결과만 기록, 통과율·자동 검사 개수에 넣지 않음): {', '.join(excl)}", ""]
    if any(a["data"][k]["sha256"] != b["data"][k]["sha256"] for k in ("cases", "fixtures", "rubric")):
        lines += ["⚠ 사례·고정 자료·채점표 중 바뀐 것이 있어 같은 조건의 비교가 아니다.", ""]
    lines += ["| 사례 | A 통과/계획 반복 | B 통과/계획 반복 | A 최대 미충족 | B 최대 미충족 | A 중대 오류 확정/확인 필요 | B 중대 오류 확정/확인 필요 | A 호출 | B 호출 | A 비용 | B 비용 |",
              "|---|---|---|---|---|---|---|---|---|---|---|"]
    for k in sorted(set(ra) | set(rb)):
        x, y = ra.get(k, {}), rb.get(k, {})
        lines.append(f"| {k} | {x.get('pass') or '-'} | {y.get('pass') or '-'} | {x.get('unmet') if x.get('unmet') is not None else '-'} | {y.get('unmet') if y.get('unmet') is not None else '-'} | "
                     f"{x.get('crit_sure', '-')}/{x.get('crit_check', '-')} | {y.get('crit_sure', '-')}/{y.get('crit_check', '-')} | {x.get('calls', '-')} | {y.get('calls', '-')} | "
                     f"{_cost(x.get('cost', '-'))} | {_cost(y.get('cost', '-'))} |")
    return "\n".join(lines) + "\n"


def _step_line(s: dict) -> str:
    args = {k: v for k, v in (s.get("args") or {}).items() if k != "places"}
    if s.get("tool") == "get_places_info":
        args["places"] = [p.get("name") for p in (s.get("args") or {}).get("places") or []]
    extra = f" · {s['count']}건" if "count" in s else ""
    if s.get("tool") == "get_weather" and s.get("result") and s.get("status") == "ok":
        w = s["result"]
        extra = f" · 최고 {w['temp_max']} 최저 {w['temp_min']} 강수 {w['precip_prob']}%"
    if s.get("tool") == "get_places_info":
        extra += " · " + "; ".join(f"{i['name']}={i['status']}" + (f" {i['by_date']}" if i.get("by_date") else "") for i in s.get("infos") or [])
    if s.get("stays"):
        extra += " · " + "; ".join(f"{st['name']} {st.get('price')}" for st in s["stays"])
    return f"  - {s.get('step')}. {s.get('tool')} {args} → {s.get('status')}{extra}"


def transcript_md(run: dict) -> str:
    """채점자가 읽을 대화 기록. 턴마다 동의 상태, 사용자·모델 글, 도구 호출과 조회 결과를 보인다."""
    lines = [f"# 대화 기록 — {run['run_id']}", "", f"모델 {run['model']['requested']} · 고정 기준일 {run['base_date']} · 원본은 run.json", ""]
    for res in run["results"]:
        lines.append(f"## {res['case_id']} (반복 {res['repeat']}) — {res['title']}")
        for d in res["dialogs"]:
            lines.append(f"### 대화 {d['dialog_id']} · 상태 {d['status']} · 종료: {d.get('end_reason')}")
            for t in d["turns"]:
                lines += [
                    "",
                    f"**턴 {t['turn']} · 사용자({t['role']}, {t['consent_state']}, 동의 {'함' if t['consented'] else '안 함'})**: {t['user']}",
                    f"- 저장된 조건: {t['trip_before']} → {t['trip_after']} · offer {t['offer_before']} → {t['offer_after']} · 계획 작성 {'예' if t['plan_written'] else '아니오'}",
                ]
                for s in (t.get("trace") or {}).get("steps", []):
                    lines.append(_step_line(s))
                miss = [l for l in t.get("lookups") or [] if not l["prepared"]]
                if miss:
                    lines.append("  - ⚠ 준비되지 않은 조회: " + "; ".join(f"{m['service']} {m['request']}" for m in miss))
                if t.get("error"):
                    lines.append(f"- 오류: {t['error']}")
                lines += ["", "**모델 답변**:", "", *(f"> {l}" for l in (t.get("answer") or "(없음)").splitlines())]
            lines.append("")
    return "\n".join(lines) + "\n"
