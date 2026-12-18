"""호출 없이 예상 호출 수·토큰·비용을 계산한다. 실제 값이 아니라 cases.json의 calls_per_turn과 pricing.json의 가정에 따른 어림이다."""
from __future__ import annotations

import json

from evals import harness


def static_chars() -> int:
    """매 호출에 들어가는 시스템 프롬프트와 도구 설명의 글자 수."""
    from langchain_core.utils.function_calling import convert_to_openai_tool

    import chatbot
    import config
    import place_info
    import trip_plan

    tools = {**chatbot.TOOLS, "get_places_info": place_info.get_places_info}
    specs = [convert_to_openai_tool(t) for t in [*tools.values(), trip_plan.save_trip_info, trip_plan.confirm_trip_plan]]
    return len(config.SYSTEM_PROMPT) + 200 + len(json.dumps(specs, ensure_ascii=False))


def estimate(model: str, case_ids: list[str] | None = None, repeat: int = 1) -> dict:
    from config import PLAN_MODEL_CALLS

    from evals.runner import select_cases

    cases_doc, pricing = harness.load("cases"), harness.load("pricing")
    a = pricing["estimate_assumptions"]
    price = pricing["models"].get(model)
    base = static_chars()
    tpc = a["tokens_per_char"]
    calls = tin = tout = 0
    worst_calls = 0
    per_case = []
    for case in select_cases(cases_doc["cases"], case_ids):
        c_calls = c_in = c_out = 0
        for dl in case["dialogs"]:
            history = 0
            plan_last = dl.get("expect_plan", False) or bool(dl.get("known_failure"))
            per_turn = dl["estimate"]["calls_per_turn"]
            utterances = [u["say"] for k in ("opening", "answers", "on_offer") for u in dl["script"].get(k, [])]
            for ti, n in enumerate(per_turn):
                is_plan = plan_last and ti == len(per_turn) - 1
                for j in range(n):
                    c_in += int((base + history + len(utterances[min(ti, len(utterances) - 1)]) + j * a["tool_result_chars"]) * tpc)
                    last = j == n - 1
                    kind = ("plan" if is_plan else "question") if last else "tool_call"
                    c_out += int(a["answer_chars"][kind] * tpc)
                    c_calls += 1
                history += len(utterances[min(ti, len(utterances) - 1)]) + a["answer_chars"]["plan" if is_plan else "question"]
            worst_calls += dl["script"]["max_turns"] * PLAN_MODEL_CALLS
        per_case.append({"case_id": case["id"], "calls": c_calls, "input_tokens": c_in, "output_tokens": c_out})
        calls, tin, tout = calls + c_calls, tin + c_in, tout + c_out
    calls, tin, tout, worst_calls = calls * repeat, tin * repeat, tout * repeat, worst_calls * repeat

    def cost(i, o):
        return None if price is None else round((i * price["input"] + o * price["output"]) / pricing["unit_tokens"], 4)

    w_in, w_out = a["worst_input_tokens_per_call"], harness.output_limit(model, pricing)
    worst_one = harness.worst_call_usd(price, w_in, w_out, pricing["unit_tokens"])
    return {
        "model": model, "repeat": repeat, "price": price, "static_chars": base,
        "expected": {"calls": calls, "input_tokens": tin, "output_tokens": tout, "cost_usd": cost(tin, tout)},
        "worst": {"calls": worst_calls, "input_tokens": worst_calls * w_in, "output_tokens": worst_calls * w_out,
                  "max_output_tokens_per_call": w_out,
                  "cost_usd": None if worst_one is None else round(worst_calls * worst_one, 4)},
        "per_case": per_case,
        "assumptions": [
            f"예상: cases.json의 calls_per_turn(턴마다 예상 모델 호출 수)과 pricing.json의 글자·토큰 어림(글자당 {tpc}토큰, 도구 결과 1건 {a['tool_result_chars']}자, 계획 답 {a['answer_chars']['plan']}자). 캐시 할인은 넣지 않았다(실제보다 크게 잡힘).",
            f"최악: 모든 턴이 최대 턴 수(max_turns)까지 가고 턴마다 계획 작성 한도({PLAN_MODEL_CALLS}회)를 다 쓰며, 호출마다 입력 {w_in}토큰과 요청에 보내는 출력 한도 {w_out}토큰을 다 쓴다(입력은 캐시 쓰기·일반 입력 중 비싼 단가). 호출 전 비용 검사와 같은 식이다.",
            "실제 실행은 --max-calls와 --max-cost(호출 전 그 호출의 최대 비용까지 더해 검사) 상한에서 멈추므로 비용이 이 상한을 넘지 않는다.",
            "웹 검색·카카오·날씨·숙소는 고정 자료라 호출 비용이 없다.",
        ],
    }


def estimate_md(e: dict) -> str:
    def c(v):
        return "모름(단가 없음)" if v is None else f"${v:.4f}"

    lines = [
        f"## 예상 호출 수와 비용 — {e['model']}, 반복 {e['repeat']}회 (호출하지 않음)", "",
        "| | 모델 호출 | 입력 토큰 | 출력 토큰 | 계산 비용 |", "|---|---|---|---|---|",
        f"| 예상 | {e['expected']['calls']} | {e['expected']['input_tokens']:,} | {e['expected']['output_tokens']:,} | {c(e['expected']['cost_usd'])} |",
        f"| 최악 | {e['worst']['calls']} | {e['worst']['input_tokens']:,} | {e['worst']['output_tokens']:,} | {c(e['worst']['cost_usd'])} |",
        "",
        "| 사례(1회) | 호출 | 입력 | 출력 |", "|---|---|---|---|",
    ]
    lines += [f"| {p['case_id']} | {p['calls']} | {p['input_tokens']:,} | {p['output_tokens']:,} |" for p in e["per_case"]]
    lines += ["", *(f"- {x}" for x in e["assumptions"])]
    if e["price"]:
        lines.append(f"- 단가(100만 토큰당 USD): 입력 {e['price']['input']} · 캐시 입력 {e['price']['cached_input']} · 출력 {e['price']['output']} (확인일 {e['price']['checked']}, {', '.join(e['price']['sources'])})")
    return "\n".join(lines) + "\n"
