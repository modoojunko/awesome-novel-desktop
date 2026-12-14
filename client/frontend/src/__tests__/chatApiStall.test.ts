// 停滞检测与自愈触发（c-agent-sse-stall-selfheal）——chatApi 读流层钉：
// 40s 无任何传输活动判停滞并中止（onStall 一次）；心跳注释行（": ping"）算
// 活动不误判；用户主动停止不触发 onStall。

import { afterEach, describe, expect, it, vi } from "vitest";

import { loadAssistantSession, streamAssistantChat } from "@/lib/chatApi";

/** 可被 abort 信号终结的空转流（真实 fetch 的 body 会响应 signal，mock 须自模拟） */
function stallableFetch() {
  return vi.fn((_url: string, init?: RequestInit) =>
    Promise.resolve(
      new Response(
        new ReadableStream<Uint8Array>({
          start(ctrl) {
            init?.signal?.addEventListener("abort", () => {
              ctrl.error(new DOMException("Aborted", "AbortError"));
            });
          },
        }),
        { status: 200 },
      ),
    ),
  );
}

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("chatApi 停滞检测", () => {
  it("40s 无活动判停滞：onStall 恰好一次、onError 不触发", async () => {
    vi.useFakeTimers();
    vi.stubGlobal("fetch", stallableFetch());
    const onStall = vi.fn();
    const onError = vi.fn();
    streamAssistantChat("b1", { message: "x", page: "" }, {
      onEvent: () => undefined,
      onError,
      onStall,
    });
    await vi.advanceTimersByTimeAsync(50_000); // 跨过 40s 窗＋一个检查节拍
    expect(onStall).toHaveBeenCalledTimes(1);
    expect(onError).not.toHaveBeenCalled();
    // 再推进不重复判定
    await vi.advanceTimersByTimeAsync(60_000);
    expect(onStall).toHaveBeenCalledTimes(1);
  });

  it("心跳注释行算活动：每 20s 一条 : ping → 100s 不判停滞", async () => {
    vi.useFakeTimers();
    const enc = new TextEncoder();
    const fetchMock = vi.fn((_url: string, init?: RequestInit) =>
      Promise.resolve(
        new Response(
          new ReadableStream<Uint8Array>({
            start(ctrl) {
              const beat = setInterval(() => {
                try {
                  ctrl.enqueue(enc.encode(": ping\n\n"));
                } catch {
                  /* closed */
                }
              }, 20_000);
              init?.signal?.addEventListener("abort", () => {
                clearInterval(beat);
                try {
                  ctrl.error(new DOMException("Aborted", "AbortError"));
                } catch {
                  /* closed */
                }
              });
            },
          }),
          { status: 200 },
        ),
      ),
    );
    vi.stubGlobal("fetch", fetchMock);
    const onStall = vi.fn();
    const events: string[] = [];
    streamAssistantChat("b1", { message: "x", page: "" }, {
      onEvent: (e) => events.push(e.type),
      onError: () => undefined,
      onStall,
    });
    await vi.advanceTimersByTimeAsync(100_000);
    expect(onStall).not.toHaveBeenCalled();
    expect(events).toHaveLength(0); // 心跳不进业务事件
  });

  it("用户主动停止不触发 onStall", async () => {
    vi.useFakeTimers();
    vi.stubGlobal("fetch", stallableFetch());
    const onStall = vi.fn();
    const onError = vi.fn();
    const abort = streamAssistantChat("b1", { message: "x", page: "" }, {
      onEvent: () => undefined,
      onError,
      onStall,
    });
    await vi.advanceTimersByTimeAsync(1_000);
    abort(); // 用户点停止
    await vi.advanceTimersByTimeAsync(60_000);
    expect(onStall).not.toHaveBeenCalled();
    expect(onError).not.toHaveBeenCalled();
  });
});

describe("停滞轮询的连接释放（review P2）", () => {
  it("loadAssistantSession 透传 abort signal——超时 abort 可终止底层请求", async () => {
    const ctl = new AbortController();
    const seen: (RequestInit | undefined)[] = [];
    const fetchMock = vi.fn((_url: string, init?: RequestInit) => {
      seen.push(init);
      return Promise.resolve(
        new Response(
          JSON.stringify({ sessionId: "s1", pageCursor: "", grants: {}, messages: [] }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      );
    });
    vi.stubGlobal("fetch", fetchMock);
    await loadAssistantSession("b1", "ch:og", ctl.signal);
    await loadAssistantSession("b1", ""); // 既有调用面不传 signal
    expect(seen[0]?.signal).toBe(ctl.signal);
    expect(seen[1]?.signal).toBeUndefined();
  });
});
