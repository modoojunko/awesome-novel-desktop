// SSE 客户端账本（c-wkwebview-sse-sink-probe）——开关闸控＋游标导出＋chatApi 接线。
// 开关是烘焙期常量（sseLedgerEnabled 在模块求值时定格）：用例须先 stubEnv 再
// resetModules+动态 import，翻面才生效。

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

type Ledger = typeof import("@/lib/sseLedger");

async function importLedger(): Promise<Ledger> {
  vi.resetModules();
  return await import("@/lib/sseLedger");
}

function sseResponse(lines: string[]): Response {
  const encoder = new TextEncoder();
  const stream = new ReadableStream<Uint8Array>({
    start(controller) {
      for (const line of lines) controller.enqueue(encoder.encode(`${line}\n`));
      controller.close();
    },
  });
  return new Response(stream, { status: 200 });
}

beforeEach(() => {
  delete (window as { __sseLedger?: unknown }).__sseLedger;
});

afterEach(() => {
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
  vi.useRealTimers();
  localStorage.clear();
});

describe("sseLedger 开关闸控", () => {
  it("默认关＝零记录零导出（生产零行为变更）", async () => {
    const led = await importLedger(); // 不 stubEnv
    led.ledgerRecord({ kind: "chunk", bytes: 10 });
    led.startLedgerFlush("http://127.0.0.1:1/api", "b1");
    led.stopLedgerFlush();
    expect(window.__sseLedger).toBeUndefined();
  });

  it("置 1＝逐条入账顺序保持（t 指纹恒有）", async () => {
    vi.stubEnv("VITE_SSE_LEDGER", "1");
    const led = await importLedger();
    led.ledgerRecord({ kind: "chunk", bytes: 12 });
    led.ledgerRecord({ kind: "event", detail: "run_start", run: "r1", bytes: 30 });
    const arr = window.__sseLedger!;
    expect(arr).toHaveLength(2);
    expect(arr[0]).toMatchObject({ kind: "chunk", bytes: 12 });
    expect(arr[1]).toMatchObject({ kind: "event", detail: "run_start", run: "r1", bytes: 30 });
    expect(arr.every((e) => typeof e.t === "number")).toBe(true);
  });

  it("MAX_ENTRIES=5000 环形裁剪（最老先出）", async () => {
    vi.stubEnv("VITE_SSE_LEDGER", "1");
    const led = await importLedger();
    for (let i = 0; i < 5002; i++) led.ledgerRecord({ kind: "event", detail: `e${i}` });
    const arr = window.__sseLedger!;
    expect(arr).toHaveLength(5000);
    expect(arr[0].detail).toBe("e2"); // e0/e1 被裁
    expect(arr.at(-1)!.detail).toBe("e5001");
  });
});

describe("sseLedger 反向导出", () => {
  it("10s 定时批次 POST 带鉴权头；游标推进不重投；收口补投", async () => {
    vi.stubEnv("VITE_SSE_LEDGER", "1");
    localStorage.setItem("auth_token", "tok-1");
    const led = await importLedger();
    const fetchMock = vi.fn((_url: string, _init?: RequestInit) =>
      Promise.resolve(new Response("{}", { status: 200 })));
    vi.stubGlobal("fetch", fetchMock);
    led.ledgerRecord({ kind: "event", detail: "run_start", run: "r1", bytes: 1 });
    // 假钟须先装再 start——interval 挂上真钟后 advance 假钟无效（12-13 实锤）
    vi.useFakeTimers();
    led.startLedgerFlush("http://127.0.0.1:8787/api", "b1");
    // 第一轮：10s 到点，账本全量出仓（含鉴权头——诊断端点同鉴权面，漏带必 401）
    vi.advanceTimersByTime(10_000);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, init] = fetchMock.mock.calls[0];
    expect(String(url)).toBe("http://127.0.0.1:8787/api/novels/b1/assistant/diagnostics/sse-ledger");
    expect((init as RequestInit).headers).toMatchObject({ Authorization: "Bearer tok-1" });
    const body = JSON.parse((init as RequestInit).body as string);
    expect(body.entries).toHaveLength(1);
    expect(body.entries[0]).toMatchObject({ kind: "event", detail: "run_start", run: "r1" });
    // 第二轮：游标已过＝event 不重投，只送 export 自记条
    vi.advanceTimersByTime(10_000);
    expect(fetchMock).toHaveBeenCalledTimes(2);
    const body2 = JSON.parse((fetchMock.mock.calls[1][1] as RequestInit).body as string);
    expect(body2.entries.every((e: { kind: string }) => e.kind === "export")).toBe(true);
    // 收口补投：stop 把第二轮 export 自记条也送走，随后不再有批次
    led.stopLedgerFlush();
    expect(fetchMock).toHaveBeenCalledTimes(3);
    vi.advanceTimersByTime(10_000);
    expect(fetchMock).toHaveBeenCalledTimes(3);
  });

  it("burst 游标：单批 500 封顶，第二批补齐不丢不重", async () => {
    vi.stubEnv("VITE_SSE_LEDGER", "1");
    const led = await importLedger();
    const fetchMock = vi.fn((_url: string, _init?: RequestInit) =>
      Promise.resolve(new Response("{}", { status: 200 })));
    vi.stubGlobal("fetch", fetchMock);
    for (let i = 0; i < 600; i++) led.ledgerRecord({ kind: "event", detail: `e${i}` });
    vi.useFakeTimers();
    led.startLedgerFlush("http://127.0.0.1:8787/api", "b1");
    vi.advanceTimersByTime(10_000);
    const body = JSON.parse((fetchMock.mock.calls[0][1] as RequestInit).body as string);
    expect(body.entries).toHaveLength(500);
    expect(body.entries[0].detail).toBe("e0");
    expect(body.entries.at(-1).detail).toBe("e499");
    vi.advanceTimersByTime(10_000);
    const body2 = JSON.parse((fetchMock.mock.calls[1][1] as RequestInit).body as string);
    // 第二批 = e500..e599（100 条）＋第一轮 export 自记条
    expect(body2.entries.map((e: { detail?: string }) => e.detail)).toEqual([
      ...Array.from({ length: 100 }, (_, i) => `e${500 + i}`),
      "batch=500",
    ]);
    led.stopLedgerFlush();
  });
});

describe("chatApi 接线（读循环双粒度记账）", () => {
  it("账本 event 序与 mock 流事件全等；chunk 级逐 enqueue 计数", async () => {
    vi.stubEnv("VITE_SSE_LEDGER", "1");
    vi.resetModules();
    const { streamAssistantChat } = await import("@/lib/chatApi");
    vi.stubGlobal(
      "fetch",
      vi.fn(() =>
        Promise.resolve(
          sseResponse([
            'data: {"type":"run_start","runId":"r9"}',
            'data: {"type":"narration","text":"先读主线"}',
            'data: {"type":"run_end","runId":"r9"}',
            "",
          ]),
        ),
      ),
    );
    const events: string[] = [];
    await new Promise<void>((resolve) => {
      streamAssistantChat("b1", { message: "x", page: "" }, {
        onEvent: (e) => events.push(e.type),
        onDone: () => resolve(),
        onError: () => resolve(),
      });
    });
    expect(events).toEqual(["run_start", "narration", "run_end"]);
    const arr = window.__sseLedger!;
    // 行级：event 序与流事件全等（run 指纹对拍用）
    const ev = arr.filter((e) => e.kind === "event");
    expect(ev.map((e) => e.detail)).toEqual(["run_start", "narration", "run_end"]);
    expect(ev.map((e) => e.run)).toEqual(["r9", "-", "r9"]);
    expect(ev.every((e) => (e.bytes ?? 0) > 0)).toBe(true);
    // chunk 级：mock 流逐行 enqueue＝4 chunk（3 data 行＋1 空行各成一次 read），各带字节
    const chunks = arr.filter((e) => e.kind === "chunk");
    expect(chunks).toHaveLength(4);
    expect(chunks.every((c) => (c.bytes ?? 0) > 0)).toBe(true);
    // 收口补投把账本导出（stopLedgerFlush 生命周期与流同界）
    const exports = arr.filter((e) => e.kind === "export");
    expect(exports.length).toBeGreaterThanOrEqual(1);
  });
});
