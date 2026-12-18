import type { ChatEvent } from "./api";

export type TurnHandlers = {
  /** 이벤트 하나를 화면에 반영한다(session·status·token·final·error). */
  onEvent: (ev: ChatEvent) => void | Promise<void>;
  /** 턴이 끝나기 전에 실패했다. error가 null이면 final·error 없이 스트림이 끝난 것이다. started: 이벤트를 하나라도 받았는지. */
  onFail: (error: unknown | null, started: boolean) => void | Promise<void>;
  /** 화면의 턴을 끝낸다(진행 표시를 지우고 입력을 다시 받는다). 한 턴에 한 번만 불린다. */
  release: () => void;
};

/**
 * 질문 하나의 SSE 스트림을 끝까지 읽는다.
 * 서버는 final(또는 error) 이벤트를 보낸 뒤 실행 기록을 전송하느라 응답을 최대 2초 늦게 닫는다. 그래서 final·error를 받으면
 * 그 자리에서 화면의 턴을 끝내고(release), 그 뒤 이 스트림에서 생기는 일(남은 이벤트, 연결 종료, 읽기 오류)은 화면 상태를
 * 바꾸지 않는다. 그 사이 사용자가 다음 질문을 보냈을 수 있기 때문이다. 스트림은 끝까지 읽는다(중간에 끊으면 서버의 전송이 끊긴다).
 */
export async function runTurn(stream: AsyncIterable<ChatEvent>, h: TurnHandlers): Promise<"final" | "error" | "failed"> {
  let ended: "final" | "error" | null = null;
  let started = false;
  let released = false;
  const release = () => {
    if (!released) {
      released = true;
      h.release();
    }
  };
  try {
    for await (const ev of stream) {
      if (ended) continue;
      started = true;
      await h.onEvent(ev);
      if (ev.type === "final" || ev.type === "error") {
        ended = ev.type;
        release();
      }
    }
    if (!ended) await h.onFail(null, started);
  } catch (e) {
    if (!ended) await h.onFail(e, started);
  } finally {
    release();
  }
  return ended ?? "failed";
}
