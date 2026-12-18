// 실행: npm test (node --test, 타입 제거 실행). Next 빌드의 타입 검사에서는 제외한다(tsconfig exclude).
import assert from "node:assert/strict";
import { test } from "node:test";
import type { ChatEvent } from "./api.ts";
import { runTurn } from "./turn.ts";

/** 밖에서 이벤트를 넣고, 끝내거나 읽기 오류를 낼 수 있는 대역 스트림. */
function controlledStream() {
  const queue: Array<{ ev?: ChatEvent; end?: boolean; error?: Error }> = [];
  let wake: (() => void) | null = null;
  const push = (item: { ev?: ChatEvent; end?: boolean; error?: Error }) => {
    queue.push(item);
    wake?.();
  };
  async function* gen(): AsyncGenerator<ChatEvent> {
    while (true) {
      while (!queue.length) await new Promise<void>((r) => (wake = r));
      const item = queue.shift()!;
      if (item.error) throw item.error;
      if (item.end) return;
      yield item.ev!;
    }
  }
  return { stream: gen(), event: (ev: ChatEvent) => push({ ev }), end: () => push({ end: true }), fail: (e: Error) => push({ error: e }) };
}

const tick = () => new Promise((r) => setTimeout(r, 0));
const FINAL = { type: "final", message: { role: "assistant", content: "답" } } as unknown as ChatEvent;

/** Chat.tsx처럼 화면 상태(live·busy)를 바꾸는 처리. */
function screen() {
  const state = { live: null as string | null, busy: false, notices: [] as string[], fails: 0 };
  const start = (name: string) => {
    state.busy = true;
    state.live = name;
    return {
      onEvent: (ev: ChatEvent) => {
        if (ev.type === "token") state.live = `${name}:${ev.text}`;
      },
      onFail: () => {
        state.fails += 1;
        state.notices.push(name);
      },
      release: () => {
        state.live = null;
        state.busy = false;
      },
    };
  };
  return { state, start };
}

for (const ending of ["eof", "read_error"] as const) {
  test(`final 뒤 열린 이전 스트림의 ${ending}가 다음 질문의 진행 표시와 잠금을 지우지 않는다`, async () => {
    const { state, start } = screen();
    const first = controlledStream();
    const t1 = runTurn(first.stream, start("q1"));
    first.event({ type: "token", text: "a" });
    first.event(FINAL);
    await tick();
    assert.equal(state.busy, false); // final에서 입력을 다시 받는다
    assert.equal(state.live, null);

    // 이전 응답이 아직 열려 있는 동안(서버의 추적 전송) 두 번째 질문을 보낸다.
    const second = controlledStream();
    const t2 = runTurn(second.stream, start("q2"));
    second.event({ type: "token", text: "b" });
    await tick();
    assert.equal(state.live, "q2:b");

    if (ending === "eof") first.end();
    else first.fail(new Error("network reset"));
    assert.equal(await t1, "final");
    await tick();
    assert.equal(state.busy, true, "두 번째 질문은 아직 진행 중이다");
    assert.equal(state.live, "q2:b");
    assert.equal(state.fails, 0, "끝난 첫 질문의 연결 오류를 실패로 알리지 않는다");

    second.event(FINAL);
    second.end();
    assert.equal(await t2, "final");
    assert.equal(state.busy, false);
  });
}

test("final 없이 끝나면 실패로 알리고 턴을 끝낸다", async () => {
  const { state, start } = screen();
  const s = controlledStream();
  const t = runTurn(s.stream, start("q"));
  s.event({ type: "token", text: "a" });
  s.end();
  assert.equal(await t, "failed");
  assert.equal(state.fails, 1);
  assert.equal(state.busy, false);
});

test("final 전 읽기 오류는 실패로 알린다", async () => {
  const { state, start } = screen();
  const s = controlledStream();
  const t = runTurn(s.stream, start("q"));
  s.fail(new Error("reset"));
  assert.equal(await t, "failed");
  assert.equal(state.fails, 1);
  assert.equal(state.busy, false);
});
