"""명령줄: python -m evals <명령> (backend 폴더에서 실행)

  run      사례 실행. --live가 없으면 호출하지 않고 예상 호출 수·비용만 보여 준다.
  estimate 예상 호출 수·비용만 보여 준다.
  score    채점이 끝난 scoresheet.json을 검증·집계한다.
  compare  두 실행을 비교한다.
  import-grading  채점 세션의 grading.json을 판정 그대로 표준 채점 파일·score_result.json으로 옮긴다."""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

DEFAULT_MODEL = "gpt-4o-mini"  # 제품 기본 모델(config.DEFAULT_MODEL)과 같게 둔다


def _cases(v: str | None) -> list[str] | None:
    return [x.strip() for x in v.split(",") if x.strip()] if v else None


def _load_run(folder: str) -> dict:
    return json.loads((Path(folder) / "run.json").read_text(encoding="utf-8"))


def _score_file(folder: str) -> dict | None:
    p = Path(folder) / "score_result.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def _positive_int(v: str) -> int:
    try:
        n = int(v)
    except ValueError:
        raise argparse.ArgumentTypeError(f"정수가 아닙니다: {v}")
    if n < 1:
        raise argparse.ArgumentTypeError(f"1 이상이어야 합니다: {v}")
    return n


def _cost(v: str) -> float:
    try:
        x = float(v)
    except ValueError:
        raise argparse.ArgumentTypeError(f"숫자가 아닙니다: {v}")
    if not math.isfinite(x) or x <= 0:
        raise argparse.ArgumentTypeError(f"0보다 큰 유한한 금액이어야 합니다: {v}")
    return x


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(prog="python -m evals", description="US-05 계획 품질 평가")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("run", "estimate"):
        s = sub.add_parser(name)
        s.add_argument("--model", default=DEFAULT_MODEL, help="채팅 모델 이름(OPENAI_MODEL로 넘긴다)")
        s.add_argument("--repeat", type=_positive_int, default=1)
        s.add_argument("--cases", help="일부 사례만: c01,c05 또는 전체 id를 쉼표로")
        if name == "run":
            s.add_argument("--live", action="store_true", help="실제 모델을 호출한다(유료). 없으면 예상치만 보여 준다")
            s.add_argument("--max-calls", type=_positive_int, help="총 모델 호출 상한(1 이상). 기본: 최악의 경우 호출 수")
            s.add_argument("--max-cost", type=_cost, default=None, help="계산 비용 상한(USD, 0보다 큰 유한한 수). 기본 1.0")
            s.add_argument("--temperature", type=float, default=None, help="기본: 넣지 않음(제품과 같음)")
            s.add_argument("--out", help="결과 폴더(기본 backend/evals/runs, git 제외)")
            s.add_argument("--allow-unknown-price", action="store_true", help="단가가 없는 모델을 호출 수 상한만으로 실행")
    s = sub.add_parser("score")
    s.add_argument("run_dir")
    s.add_argument("--sheet", help="채점 파일(기본 <run_dir>/scoresheet.json)")
    s = sub.add_parser("import-grading")
    s.add_argument("run_dir")
    s.add_argument("--grader", required=True, help="채점한 세션(채점 파일의 grader 칸)")
    s = sub.add_parser("compare")
    s.add_argument("run_a")
    s.add_argument("run_b")
    s.add_argument("--out", help="비교표를 저장할 파일")
    args = p.parse_args(argv)

    from evals import estimate as est

    if args.cmd == "estimate" or (args.cmd == "run" and not args.live):
        e = est.estimate(args.model, _cases(args.cases), args.repeat)
        print(est.estimate_md(e))
        if args.cmd == "run":
            print("호출하지 않았습니다. 실제로 실행하려면 --live를 붙이세요(유료). 상한: --max-calls, --max-cost")
        return 0

    if args.cmd == "run":
        from evals import runner

        e = est.estimate(args.model, _cases(args.cases), args.repeat)
        max_calls = args.max_calls if args.max_calls is not None else e["worst"]["calls"]
        max_cost = args.max_cost if args.max_cost is not None else runner.DEFAULT_MAX_COST
        print(est.estimate_md(e))
        print(f"실제 모델을 호출합니다: 호출 상한 {max_calls}회, 비용 상한 ${max_cost}")
        try:
            folder = runner.run(model=args.model, repeat=args.repeat, case_ids=_cases(args.cases), live=True, max_calls=max_calls,
                                max_cost=max_cost, temperature=args.temperature, out_dir=Path(args.out) if args.out else None,
                                allow_unknown_price=args.allow_unknown_price)
        except ValueError as err:
            print(f"실행하지 않았습니다: {err}")
            return 2
        print((folder / "summary.md").read_text(encoding="utf-8"))
        print(f"결과: {folder}")
        return 0 if _load_run(str(folder))["status"] == "completed" else 1

    if args.cmd == "score":
        from evals import grading, harness, report
        from evals.runner import write_json

        run = _load_run(args.run_dir)
        sheet = json.loads(Path(args.sheet or Path(args.run_dir) / "scoresheet.json").read_text(encoding="utf-8"))
        result = grading.evaluate(sheet, run, harness.load("cases"), harness.load("rubric"))
        write_json(Path(args.run_dir) / "score_result.json", result)
        md = report.score_md(result)
        (Path(args.run_dir) / "score_report.md").write_text(md, encoding="utf-8", newline="\n")
        print(md)
        return 0 if result["overall"] in ("통과", "불통과") else 1

    if args.cmd == "import-grading":
        from evals import import_grading, report

        try:
            result = import_grading.run(Path(args.run_dir), args.grader)
        except import_grading.GradingImportError as err:
            print(err)
            return 2
        print(report.score_md(result))
        return 0

    if args.cmd == "compare":
        from evals import report

        md = report.compare_md(_load_run(args.run_a), _load_run(args.run_b), _score_file(args.run_a), _score_file(args.run_b))
        if args.out:
            Path(args.out).write_text(md, encoding="utf-8", newline="\n")
        print(md)
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
