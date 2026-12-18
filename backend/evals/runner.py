"""사례 실행기. 고정 대본을 제품의 chatbot.ask_events에 웹 API와 같은 방식(history·facts·offer)으로 넣고 결과를 기록한다.

이름 규칙(나중에 Langfuse 등에 그대로 올릴 수 있게 고정한다)
- 실행 run_id: <UTC 시각>-<모델>-<짧은 해시>
- 사례 case_id(cases.json의 id), 대화 dialog_id, 반복 repeat(1부터), 턴 turn(1부터)
- 점수 항목 key(rubric.json items[].key), 중대 오류 key(rubric.json critical_errors[].key)"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import subprocess
import time
import uuid
from datetime import date, datetime, timedelta, timezone
from importlib import metadata
from pathlib import Path

from evals import checks, harness

SCHEMA = "us05-eval-run/1"
DEFAULT_OUT = harness.EVAL_DIR / "runs"
DEFAULT_MAX_COST = 1.0


def _git_bytes(*args: str) -> bytes | None:
    try:
        return subprocess.run(["git", *args], cwd=harness.EVAL_DIR, capture_output=True, timeout=20, check=True).stdout
    except Exception:
        return None


def _git(*args: str, raw: bool = False) -> str | None:
    """표시용 문자열. 해시는 _git_bytes의 바이트에 직접 한다."""
    out = _git_bytes(*args)
    if out is None:
        return None
    text = out.decode("utf-8", "replace")
    return text if raw else text.strip()


def code_version() -> dict:
    status = _git("status", "--porcelain")
    out = {"commit": _git("rev-parse", "HEAD"), "dirty": bool(status) if status is not None else None,
           "dirty_files": len(status.splitlines()) if status else 0}
    if status:
        # 미커밋 변경을 나중에 커밋과 대조할 수 있게 diff 해시와 바뀐 경로를 남긴다(내용은 남기지 않는다).
        # 해시 대상: git diff HEAD --binary(추적 파일의 스테이지·미스테이지 변경 모두). 추적하지 않는 파일은 경로만.
        diff = _git_bytes("diff", "HEAD", "--binary")  # 디코딩하지 않은 git 출력 바이트에 해시한다
        lines = (_git("status", "--porcelain", raw=True) or "").splitlines()
        out["dirty_paths"] = sorted(line[3:] for line in lines if len(line) > 3)
        out["untracked_paths"] = sorted(line[3:] for line in lines if line.startswith("??"))
        out["diff_sha256"] = hashlib.sha256(diff).hexdigest() if diff is not None else None
        out["diff_note"] = "대조: git diff <commit> <나중 커밋> --binary | sha256sum (추적하지 않는 파일은 해시에 없고 untracked_paths에 경로만 있다)"
    return out


def _versions() -> dict:
    out = {"python": platform.python_version()}
    for pkg in ("langchain-openai", "langchain-core", "openai"):
        try:
            out[pkg] = metadata.version(pkg)
        except metadata.PackageNotFoundError:
            out[pkg] = None
    return out


_SECRET_NAME = re.compile(r"(KEY|SECRET|TOKEN|PASSWORD|DATABASE_URL)", re.I)


def scrub(text: str) -> str:
    """결과 파일에 환경변수의 비밀 값이 들어가지 않게 한 번 더 지운다(기록 항목은 처음부터 골라 담는다)."""
    for name, value in os.environ.items():
        if _SECRET_NAME.search(name) and value and len(value) >= 8 and value != harness.OFFLINE_KEY:
            text = text.replace(value, "[제거됨]")
    return text


def write_json(path: Path, data: dict) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(scrub(json.dumps(data, ensure_ascii=False, indent=1)), encoding="utf-8", newline="\n")
    tmp.replace(path)


def select_cases(cases: list[dict], ids: list[str] | None) -> list[dict]:
    if not ids:
        return cases
    picked = [c for c in cases if any(c["id"] == i or c["id"].split("-")[0] == i for i in ids)]
    unknown = [i for i in ids if not any(c["id"] == i or c["id"].split("-")[0] == i for c in cases)]
    if unknown:
        raise ValueError(f"없는 사례: {', '.join(unknown)}")
    return picked


def _next_utterance(queues: dict, turns: list[dict]) -> tuple[dict | None, str | None]:
    """다음 사용자 발화. (발화, 끝낸 이유)"""
    if queues["opening"]:
        return queues["opening"].pop(0), None
    last = turns[-1]
    if last.get("plan_written"):
        return None, "계획 작성 후 종료"
    if last.get("offer_after") == "plan":
        return (queues["on_offer"].pop(0), None) if queues["on_offer"] else (None, "동의 질문에 보낼 발화가 없음")
    return (queues["answers"].pop(0), None) if queues["answers"] else (None, "보낼 답이 없음")


def _plan_written(trace: dict | None) -> bool:
    return any(s.get("tool") == "confirm_trip_plan" and s.get("status") == "success" for s in (trace or {}).get("steps", []))


def run_dialog(env, fixtures: harness.Fixtures, meter: harness.Meter, case: dict, spec: dict, repeat: int) -> dict:
    chatbot = env.chatbot
    script = spec["script"]
    queues = {k: [dict(u) for u in script.get(k, [])] for k in ("opening", "answers", "on_offer")}
    history: list[dict] = []
    facts: dict = {}
    offer = False
    turns: list[dict] = []
    result = {"dialog_id": spec["id"], "status": "completed", "end_reason": None, "turns": turns, "error": None, "error_turn": None}
    started = time.perf_counter()
    for n in range(1, script["max_turns"] + 1):
        utter, why = _next_utterance(queues, turns)
        if utter is None:
            result["end_reason"] = why
            break
        trip_before = dict((facts.get("trip") or {}))
        offer_before = offer
        meter.context = {"case_id": case["id"], "dialog_id": spec["id"], "repeat": repeat, "turn": n}
        fixtures.take_log()
        calls_before = len(meter.calls)
        t0 = time.perf_counter()
        final, statuses, error = None, [], None
        try:
            for ev in chatbot.ask_events(utter["say"], history, facts, offer):
                if ev["type"] == "status" and ev.get("line"):
                    statuses.append(ev["line"])
                elif ev["type"] == "final":
                    final = ev
        except chatbot.ChatbotError as e:
            error = str(e)
        except harness.NetworkBlocked as e:  # 대개 제품이 잡아 ChatbotError로 바꾸지만 혹시 새어 나오면
            error = str(e)
        if final is None and error is None:
            error = "final 이벤트가 없음"
        trace = (final or {}).get("trace")
        trip_after = dict(((final or {}).get("facts") or {}).get("trip") or {}) if final else trip_before
        turn = {
            "turn": n, "user": utter["say"], "role": utter["role"],
            "offer_before": offer_before,
            "consent_state": "동의 질문에 답하는 턴(offer=plan)" if offer_before == "plan" else "동의 질문 없음",
            "consented": utter["role"] == "consent" and offer_before == "plan",
            "stage_before": trip_before.get("stage"), "stage_after": trip_after.get("stage"),
            "trip_before": {k: v for k, v in trip_before.items() if k != "reset"},
            "trip_after": {k: v for k, v in trip_after.items() if k != "reset"},
            "answer": (final or {}).get("answer"), "offer_after": (final or {}).get("offer") if final else None,
            "plan_written": _plan_written(trace), "trace": trace, "statuses": statuses, "truncated": False,
            "model_calls": [{k: v for k, v in c.items() if k not in ("case_id", "dialog_id", "repeat", "turn")} for c in meter.calls[calls_before:]],
            "lookups": fixtures.take_log(), "sec": round(time.perf_counter() - t0, 3), "error": error,
        }
        turn["truncated"] = any(c.get("truncated") for c in turn["model_calls"])
        turn["plan_complete"] = turn["plan_written"] and not turn["truncated"]
        turns.append(turn)
        if turn["truncated"]:  # 평가 전용 출력 한도로 잘렸다. 답변과 사용량은 남기고, 정상 완료와 구분해 대화를 멈춘다
            result.update(status="truncated", error_turn=n, end_reason="출력 한도로 응답이 잘림",
                          error=error or "출력 토큰 한도에서 응답이 끝남(Chat Completions finish_reason=length 또는 Responses incomplete/max_output_tokens)")
            break
        if error:
            result.update(status="stopped" if meter.stopped else "error", error=meter.stopped or error, error_turn=n,
                          end_reason="상한 도달" if meter.stopped else "실행 오류")
            break
        history += [{"role": "user", "content": utter["say"]}, {"role": "assistant", "content": final["answer"]}]
        facts = final.get("facts") or {}
        offer = final.get("offer") or False
    else:
        result["end_reason"] = f"최대 턴 수({script['max_turns']}) 도달"
    if result["end_reason"] is None:
        result["end_reason"] = "끝"
    dialog_calls = [c for t in turns for c in t["model_calls"]]
    result["usage"] = meter.totals(dialog_calls)
    result["unprepared_lookups"] = sum(1 for t in turns for l in t["lookups"] if not l["prepared"])
    result["sec"] = round(time.perf_counter() - started, 3)
    return result


def new_run_id(model: str) -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", model)
    return f"{stamp}-{safe}-{uuid.uuid4().hex[:6]}"


def run(*, model: str, repeat: int = 1, case_ids: list[str] | None = None, live: bool = False, llm_base: type | None = None,
        max_calls: int, max_cost: float | None = DEFAULT_MAX_COST, temperature: float | None = None,
        out_dir: Path | None = None, allow_unknown_price: bool = False, run_id: str | None = None) -> Path:
    """사례를 실행하고 결과 폴더를 돌려준다. live=True만 실제 모델을 부른다. llm_base를 주면 테스트 대역으로 돈다(네트워크 없음)."""
    if live == (llm_base is not None):
        raise ValueError("live=True(실제 모델)와 llm_base(테스트 대역) 중 하나만 고른다.")
    if isinstance(repeat, bool) or not isinstance(repeat, int) or repeat < 1:
        raise ValueError(f"반복 횟수는 1 이상의 정수여야 합니다(받은 값: {repeat!r}).")
    harness.check_limits(max_calls, max_cost)
    cases_doc, fixtures_doc, rubric, pricing = (harness.load(n) for n in ("cases", "fixtures", "rubric", "pricing"))
    price = pricing["models"].get(model)
    if live and price is None and not allow_unknown_price:
        raise ValueError(f"{model}의 단가가 pricing.json에 없어 비용 상한을 지킬 수 없습니다. 단가를 추가하거나 --allow-unknown-price로 호출 수 상한만 걸고 실행하세요.")
    if live:
        import config  # .env를 읽는다(값은 열어 보지 않고 있는지만 본다)

        if not config.get_api_key():
            raise ValueError("OPENAI_API_KEY가 설정돼 있지 않습니다.")
    cases = select_cases(cases_doc["cases"], case_ids)
    base_date = date.fromisoformat(cases_doc["base_date"])
    run_id = run_id or new_run_id(model)
    folder = Path(out_dir or DEFAULT_OUT) / run_id
    folder.mkdir(parents=True, exist_ok=False)
    out_limit = harness.output_limit(model, pricing)
    meter = harness.Meter(price, max_calls=max_calls, max_cost=max_cost if price is not None else None,
                          max_output_tokens=out_limit, unit=pricing["unit_tokens"])
    fixtures = harness.Fixtures(fixtures_doc)
    overrides = {"stream_usage": True, "max_retries": 0, "max_tokens": out_limit}
    if temperature is not None:
        overrides["temperature"] = temperature
    record = {
        "schema": SCHEMA, "run_id": run_id, "status": "running", "stop_reason": None,
        "started_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "finished_at": None,
        "run_date_kst": datetime.now(timezone(timedelta(hours=9))).date().isoformat(), "base_date": base_date.isoformat(),
        "mode": "live" if live else "offline-fake", "code": code_version(), "data": harness.data_versions(),
        "model": {"requested": model, "response_models": [], "price": price, "price_known": price is not None},
        "settings": {
            "temperature": temperature if temperature is not None else "설정 안 함(제품 기본: 요청에 넣지 않음)",
            "stream_usage": True, "max_retries": "0(제품은 1. 숨은 재시도 호출을 막으려고 평가에서만 0)",
            "max_output_tokens": f"{out_limit}(평가에서만 요청마다 보냄. 제품은 넣지 않음. 호출 전 비용 검사·예상치 최악 비용과 같은 값)",
            "timeout_sec": 60, "repeat": repeat, "cases": [c["id"] for c in cases],
            "place_info_cache": "끔(조회마다 고정 자료를 씀)", "versions": _versions(),
        },
        "limits": {"max_calls": max_calls, "max_cost_usd": max_cost if price is not None else "단가를 몰라 비용 상한을 걸 수 없음"},
        "usage": None, "results": [], "network_blocked": [],
    }
    path = folder / "run.json"
    write_json(path, record)
    started = time.perf_counter()
    try:
        with harness.environment(model=model, base_date=base_date, fixtures=fixtures, meter=meter, llm_base=llm_base,
                                 overrides=overrides, live=live) as env:
            record["settings"].update(env.info)
            for r in range(1, repeat + 1):
                for case in cases:
                    entry = {"case_id": case["id"], "repeat": r, "title": case["title"], "dialogs": [], "status": "completed",
                             "excluded_dialogs": {d["id"]: d["exclude_from_pass"] for d in case["dialogs"] if d.get("exclude_from_pass")}}
                    record["results"].append(entry)
                    for spec in case["dialogs"]:
                        d = run_dialog(env, fixtures, meter, case, spec, r)
                        entry["dialogs"].append(d)
                        if d["status"] != "completed" and entry["status"] in ("completed", "truncated"):
                            entry["status"] = d["status"]
                        if meter.stopped:
                            break
                    entry["auto_checks"] = [f for spec, d in zip(case["dialogs"], entry["dialogs"])
                                            for f in checks.check_dialog(case, spec, d, rubric["auto_checks"])]
                    if len(entry["dialogs"]) < len(case["dialogs"]):
                        entry["status"] = "stopped"
                    record["network_blocked"] = list(env.guard.blocked)
                    _finish(record, meter, started)
                    write_json(path, record)
                    if meter.stopped:
                        raise harness.LimitReached(meter.stopped)
        record["status"] = "completed"
    except harness.LimitReached as e:
        record.update(status="stopped", stop_reason=str(e))
    except Exception as e:  # 그때까지의 결과와 사용량은 남긴다
        record.update(status="failed", stop_reason=f"{type(e).__name__}: {e}")
        raise
    finally:
        _finish(record, meter, started)
        record["finished_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        write_json(path, record)
        from evals import grading, report

        write_json(folder / "scoresheet.json", grading.make_sheet(record, cases_doc, rubric))
        (folder / "summary.md").write_text(scrub(report.summary_md(record)), encoding="utf-8", newline="\n")
        (folder / "transcript.md").write_text(scrub(report.transcript_md(record)), encoding="utf-8", newline="\n")
    return folder


def _finish(record: dict, meter: harness.Meter, started: float) -> None:
    record["usage"] = meter.totals()
    record["model"]["response_models"] = sorted({c["response_model"] for c in meter.calls if c.get("response_model")})
    record["model"]["constructed_with"] = sorted({i["model"] for i in meter.inits if i.get("model")})
    record["elapsed_sec"] = round(time.perf_counter() - started, 3)
    record["truncated_turns"] = [{"case_id": r["case_id"], "repeat": r["repeat"], "dialog": d["dialog_id"], "turn": t["turn"]}
                                 for r in record["results"] for d in r["dialogs"] for t in d["turns"] if t.get("truncated")]
