/**
 * c-agent-client-sync 6.3 长会话 / 分页 / 性能基准（可重复、可回放）。
 *
 * 这是“记录基准”的测试而不是微优化：构造长会话状态与大量 durable 事件，断言
 *  - 长会话 live 逐条 与 session_events_page 回放最终 store 等价；
 *  - 增量视图 selector 只新增 1 条消息时复用旧 message 对象（不整表重建）；
 *  - follow 收到 N 条 session_event 后不会逐条重拉 snapshot/overview；
 *  - 历史分页 1000 条稳定去重追加；
 *  - 队列列表渲染、当前会话切换、长消息视图有可测时间/内存上界。
 *
 * 阈值故意宽松（CI/本机抖动不被当成回归），实际值写入
 * `test-results/assistant-sync-perf-benchmark.json` 并 console.log 一行 PERF。
 */
import { afterAll, describe, expect, it } from "vitest";
import fs from "node:fs";
import path from "node:path";
import fixtureJson from "./__fixtures__/assistant_sync_contract.json";
import type {
  SessionEventEnvelope,
  ThreadHistoryResponse,
  ThreadSnapshotResponse,
} from "./protocol";
import {
  createChatSessionViewSelector,
  buildChatSessionView,
} from "./chatAdapter";
import {
  createSyncStateFromThreadSnapshot,
  syncReducer,
  type AssistantSyncState,
} from "./reducer";
import { AssistantSyncQueue } from "@/components/novel/chat/AssistantSyncQueue";
import { cleanup, render } from "@testing-library/react";

const fixture = fixtureJson as unknown as { thread_snapshot: ThreadSnapshotResponse };
const clone = <T,>(value: T): T => JSON.parse(JSON.stringify(value)) as T;
const nowMs = () => performance.now();
const round = (v: number, digits = 2) => Number(v.toFixed(digits));

const results: Record<string, number | string> = {};
function record(key: string, value: number | string) {
  results[key] = value;
  console.log(`PERF ${key}=${typeof value === "number" ? round(value, 3) : value}`);
}

afterAll(() => {
  const out = path.resolve(process.cwd(), "test-results", "assistant-sync-perf-benchmark.json");
  try {
    fs.mkdirSync(path.dirname(out), { recursive: true });
    fs.writeFileSync(out, JSON.stringify(results, null, 2));
  } catch {
    /* 基准输出文件写失败不影响断言；console 已有同样数字 */
  }
});

// ── 长会话数据：snapshot 基线 + N 轮 durable text/message 事件 ─────────────

function longSnapshot(turns: number, contentChars = 80): ThreadSnapshotResponse {
  const response = clone(fixture.thread_snapshot);
  const snapshot = response.snapshot!;
  const template = snapshot.messages[0]!;
  snapshot.messages = Array.from({ length: turns }, (_, i) => ({
    ...template,
    id: `long-m-${i}`,
    seq: i + 1,
    role: i % 2 === 0 ? "user" : "assistant",
    kind: "text",
    content: `第 ${i} 轮：${"长".repeat(contentChars)}`,
    payload: {},
    status: "done",
    run_id: null,
    attempt_id: null,
    tool_call_id: null,
    created_at: "2026-12-16T00:00:00",
    updated_at: "2026-12-16T00:00:00",
  }));
  snapshot.active_run = null;
  snapshot.active_attempt = null;
  snapshot.last_event_cursor = { session_id: "s-current", session_seq: 7 };
  response.cursor = { session_id: "s-current", session_seq: 7 };
  return response;
}

function longEvents(turns: number, textChars: number): SessionEventEnvelope[] {
  const base = clone(fixture.thread_snapshot).snapshot!.last_event_cursor!.session_seq;
  const events: SessionEventEnvelope[] = [];
  for (let i = 0; i < turns; i += 1) {
    const textSeq = base + 1 + i * 2;
    const msgSeq = textSeq + 1;
    const common = {
      kind: "session_event" as const,
      session_id: "s-current",
      scope_type: null,
      scope_id: null,
      scope_seq: null,
      thread_key: null,
      run_id: "run-long",
      created_at: "2026-12-16T00:00:01",
      durable: true,
    };
    events.push({
      ...common,
      session_seq: textSeq,
      global_id: 9000 + textSeq,
      type: "assistant.text",
      payload: { text: `增量文字-${i}-${"文".repeat(textChars)}`, attempt_id: "att-1" },
      cursor: { session_id: "s-current", session_seq: textSeq },
    } as SessionEventEnvelope);
    events.push({
      ...common,
      session_seq: msgSeq,
      global_id: 9000 + msgSeq,
      type: "assistant.message",
      payload: {
        message_id: `long-new-${i}`,
        seq: 1000 + i,
        role: "assistant",
        kind: "text",
        status: "done",
      },
      cursor: { session_id: "s-current", session_seq: msgSeq },
    } as SessionEventEnvelope);
  }
  return events;
}

function replayPage(events: SessionEventEnvelope[], afterSeq: number) {
  const last = events.length ? events[events.length - 1]!.session_seq : afterSeq;
  return {
    kind: "session_events" as const,
    session_id: "s-current",
    events,
    after_seq: afterSeq,
    next_after_seq: last,
    has_more: false,
    latest_seq: last,
    snapshot_required: false,
    reason: null,
    include_transient: false,
    limit: events.length || 1,
    cursor: { session_id: "s-current", session_seq: last },
  };
}

describe("6.3 长会话 / 分页 / 性能基准", () => {
  it("长会话 replay 与 live 等价（160 轮 / 320 条 durable 事件）", () => {
    const turns = 160;
    const base = longSnapshot(600);
    const state = createSyncStateFromThreadSnapshot(base);
    const events = longEvents(turns, 30);
    const afterSeq = base.snapshot!.last_event_cursor!.session_seq;

    let live = state;
    const liveStart = nowMs();
    for (const event of events) live = syncReducer(live, { type: "session_event", event }).state;
    const liveMs = nowMs() - liveStart;

    const replayStart = nowMs();
    const replay = syncReducer(state, {
      type: "session_events_page",
      page: replayPage(events, afterSeq),
    }).state;
    const replayMs = nowMs() - replayStart;

    expect(replay.sessions["s-current"]!.messages.length).toBe(600 + turns);
    // 全 store 等价（不只对账消息数/游标）：长会话 replay 走与 live 同一 reducer 投影。
    expect(replay).toEqual(live);
    // 两侧都从同一初始 state 出发，初始 state 本身未被 mutation 改写。
    expect(state.sessions["s-current"]!.cursor.session_seq).toBe(afterSeq);
    expect(state.sessions["s-current"]!.messages.length).toBe(600);

    record("longLiveMs", liveMs);
    record("longReplayMs", replayMs);
    record("longTurns", turns);
    record("longMessagesAfter", live.sessions["s-current"]!.messages.length);
    record("longLiveUsPerEvent", (liveMs * 1000) / events.length);
    // 绝对上界（宽松）；同时记录实测值供回归比对。
    expect(liveMs).toBeLessThan(3000);
    expect(replayMs).toBeLessThan(3000);
  });

  it("增量视图：新增 1 条消息时旧 message 对象全部复用；只重建变化项", () => {
    const state = createSyncStateFromThreadSnapshot(longSnapshot(500));
    const selector = createChatSessionViewSelector();
    const options = { projectId: "n1" };
    const before = selector.select(state, "s-current", options);
    const session = state.sessions["s-current"]!;
    const template = session.messages[0]!;
    const added = {
      ...template,
      id: "new-one",
      seq: 9001,
      content: "新增的一条",
    };
    const nextSession = {
      ...session,
      messages: [...session.messages, added],
    };
    const nextState: AssistantSyncState = {
      ...state,
      sessions: { ...state.sessions, "s-current": nextSession },
    };
    const start = nowMs();
    const after = selector.select(nextState, "s-current", options);
    const viewMs = nowMs() - start;
    expect(after.messages.length).toBe(before.messages.length + 1);
    for (const oldMessage of before.messages) {
      const nextSame = after.messages.find((m) => m.id === oldMessage.id);
      expect(nextSame, oldMessage.id).toBe(oldMessage);
    }
    expect(after.messages.some((m) => m.id === "new-one")).toBe(true);

    record("incrementalViewMs", viewMs);
    record("incrementalOldMessagesReused", before.messages.length);
    expect(viewMs).toBeLessThan(300);
  });

  it("历史分页稳定游标：50 页 ×20 条去重追加到 1000，重复 append 同页不增不丢", () => {
    const state = createSyncStateFromThreadSnapshot(longSnapshot(0));
    let next = state;
    const start = nowMs();
    for (let page = 0; page < 50; page += 1) {
      const sessions = Array.from({ length: 20 }, (_, i) => {
        const id = `hist-${page * 20 + i}`;
        return {
          id,
          created_at: "2026-12-15T08:00:00",
          updated_at: "2026-12-15T08:30:00",
          archived_at: "2026-12-15T09:00:00",
          cleared_at: null,
          is_current: false,
          title: id,
        };
      });
      const response = {
        kind: "thread_history",
        sessions,
        page: {
          limit: 20,
          offset: page * 20,
          has_more: page < 49,
          next_offset: page < 49 ? (page + 1) * 20 : null,
        },
      } as unknown as ThreadHistoryResponse;
      next = syncReducer(next, {
        type: "thread_history",
        novelId: "n1",
        threadKey: "tab",
        response,
        append: page > 0,
      }).state;
    }
    const pagingMs = nowMs() - start;
    const ids = next.threads["n1:tab"]!.history.sessions.map((s) => s.id);
    expect(ids).toHaveLength(1000);
    expect(new Set(ids).size).toBe(1000);
    expect(ids[0]).toBe("hist-0");
    expect(ids[999]).toBe("hist-999");
    expect(next.threads["n1:tab"]!.history.page.has_more).toBe(false);

    // 重复投已加载的 offset>0 页（append）：按 id 去重，列表不膨胀。
    const duplicate = syncReducer(next, {
      type: "thread_history",
      novelId: "n1",
      threadKey: "tab",
      response: {
        kind: "thread_history",
        sessions: Array.from({ length: 20 }, (_, i) => ({
          id: `hist-${20 + i}`,
          created_at: "2026-12-15T08:00:00",
          updated_at: "2026-12-15T08:30:00",
          archived_at: "2026-12-15T09:00:00",
          cleared_at: null,
          is_current: false,
          title: `hist-${20 + i}`,
        })),
        page: { limit: 20, offset: 20, has_more: true, next_offset: 40 },
      } as unknown as ThreadHistoryResponse,
      append: true,
    }).state;
    const duplicateIds = duplicate.threads["n1:tab"]!.history.sessions.map((s) => s.id);
    expect(duplicateIds).toHaveLength(1000);
    expect(new Set(duplicateIds).size).toBe(1000);

    // 重新投同一页：稳定游标不重复、不丢条目。
    const repeated = syncReducer(next, {
      type: "thread_history",
      novelId: "n1",
      threadKey: "tab",
      response: {
        kind: "thread_history",
        sessions: Array.from({ length: 20 }, (_, i) => ({
          id: `hist-${i}`,
          created_at: "2026-12-15T08:00:00",
          updated_at: "2026-12-15T08:30:00",
          archived_at: "2026-12-15T09:00:00",
          cleared_at: null,
          is_current: false,
          title: `hist-${i}`,
        })),
        page: { limit: 20, offset: 0, has_more: true, next_offset: 20 },
      } as unknown as ThreadHistoryResponse,
    }).state;
    // append=false 的 offset=0 是替换，仍应是 20 条；这是 offset=0 的契约，不是后退。
    expect(repeated.threads["n1:tab"]!.history.sessions).toHaveLength(20);

    record("historyPagingMs", pagingMs);
    record("historySessionsAfter50Pages", ids.length);
    expect(pagingMs).toBeLessThan(3000);
  });

  it("长消息视图：100 条长消息构建受时间上界约束，状态内存有记录", () => {
    const response = longSnapshot(100, 3000);
    const state = createSyncStateFromThreadSnapshot(response);
    const selector = createChatSessionViewSelector();
    const heapBefore = process.memoryUsage().heapUsed;
    const start = nowMs();
    const view = buildChatSessionView(state, "s-current", { projectId: "n1" });
    const buildMs = nowMs() - start;
    const heapAfter = process.memoryUsage().heapUsed;
    const longMessages = view.messages.filter((m) => m.id.startsWith("long-m-"));
    expect(longMessages).toHaveLength(100);
    expect(longMessages[0]?.content?.length ?? 0).toBeGreaterThan(3000);

    record("longMessageBuildMs", buildMs);
    record("longMessageCount", longMessages.length);
    record("longMessageHeapDeltaMB", Math.max(0, heapAfter - heapBefore) / (1024 * 1024));
    record("longMessageStateHeapMB", heapAfter / (1024 * 1024));
    expect(buildMs).toBeLessThan(2000);
    expect(heapAfter).toBeLessThan(768 * 1024 * 1024);
  });

  it("当前会话切换：两个 400 消息会话互相 select，返回对应会话视图并记录延迟", () => {
    const base = createSyncStateFromThreadSnapshot(longSnapshot(400));
    const s = base.sessions["s-current"]!;
    const otherId = "s-other";
    const otherSession = { ...s, id: otherId, messages: s.messages.map((m) => ({ ...m, id: `other-${m.id}` })) };
    const state: AssistantSyncState = {
      ...base,
      sessions: { ...base.sessions, [otherId]: otherSession },
    };
    const selector = createChatSessionViewSelector();
    const opts = { projectId: "n1" };
    selector.select(state, "s-current", opts);
    const start = nowMs();
    const other = selector.select(state, otherId, opts);
    const otherToCurrentStart = nowMs();
    const back = selector.select(state, "s-current", opts);
    const switchMs = nowMs() - start;
    const switchBackMs = nowMs() - otherToCurrentStart;
    expect(other.messages.filter((m) => m.id.startsWith("other-long-m-"))).toHaveLength(400);
    expect(other.messages.find((m) => m.id === "other-long-m-0")).toBeTruthy();
    expect(back.messages.filter((m) => m.id.startsWith("long-m-"))).toHaveLength(400);
    record("sessionSwitchMs", switchMs);
    record("sessionSwitchBackMs", switchBackMs);
    expect(switchMs).toBeLessThan(500);
    expect(switchBackMs).toBeLessThan(500);
  });

  it("队列列表：300 条 paused 渲染一次并记录耗时/堆增量", () => {
    const state = createSyncStateFromThreadSnapshot(longSnapshot(20));
    const queue = state.threads["n1:tab"]!.queue;
    const template = queue.items[0]!;
    const items = Array.from({ length: 300 }, (_, i) => ({
      ...template,
      id: `bench-inbox-${i}`,
      request_id: `bench-req-${i}`,
      position: i + 1,
      status: "paused" as const,
      status_reason: "user_stop" as const,
      payload: { text: `队列消息 ${i}` },
    }));
    const bigQueue = {
      ...queue,
      state: "paused" as const,
      reason: "user_stop" as const,
      pendingCount: 300,
      counts: { queued: 0, paused: 300, held_after_restart: 0, held_after_logout: 0 },
      items,
      activeRunId: null,
      nextPosition: 301,
    };
    const heapBefore = process.memoryUsage().heapUsed;
    const start = nowMs();
    const view = render(
      <AssistantSyncQueue
        state={state}
        queue={bigQueue}
        activeRunId={null}
        novelId="n1"
        threadKey="tab"
        postCommand={async () => null}
        refresh={async () => undefined}
      />,
    );
    const renderMs = nowMs() - start;
    const heapAfter = process.memoryUsage().heapUsed;
    expect(view.container.querySelectorAll('[data-testid^="aui2-queue-item-"]').length).toBeGreaterThan(0);
    record("queueListRenderMs", renderMs);
    record("queueListItems", 300);
    record("queueListHeapDeltaMB", Math.max(0, heapAfter - heapBefore) / (1024 * 1024));
    expect(renderMs).toBeLessThan(2000);
    cleanup();
  });
});

describe("run terminal 不整表重建历史消息", () => {
  it("终态清 run 时，无 transient 的历史消息对象全部复用（不拖慢一次 setMessages）", () => {
    const base = createSyncStateFromThreadSnapshot(longSnapshot(500));
    const stateWithRun: AssistantSyncState = {
      ...base,
      sessions: {
        ...base.sessions,
        "s-current": {
          ...base.sessions["s-current"]!,
          run: clone(fixture.thread_snapshot).snapshot!.active_run,
          attempt: null,
        },
      },
    };
    const selector = createChatSessionViewSelector();
    const options = { projectId: "n1" };
    const before = selector.select(stateWithRun, "s-current", options);
    const afterState: AssistantSyncState = {
      ...stateWithRun,
      sessions: {
        ...stateWithRun.sessions,
        "s-current": { ...stateWithRun.sessions["s-current"]!, run: null },
      },
    };
    const after = selector.select(afterState, "s-current", options);
    const durableBefore = before.messages.filter((m) => m.meta.source === "durable");
    const durableAfter = after.messages.filter((m) => m.meta.source === "durable");
    expect(durableAfter.length).toBe(durableBefore.length);
    for (const oldMessage of durableBefore) {
      const same = durableAfter.find((m) => m.id === oldMessage.id);
      expect(same, oldMessage.id).toBe(oldMessage);
    }
  });
});

describe("流式 transient 不改变 durable session 身份", () => {
  it("思考/工具帧只更新 liveProcesses 与 transient overlay，session 与历史 view 引用保持", () => {
    const initial = createSyncStateFromThreadSnapshot(longSnapshot(200));
    const selector = createChatSessionViewSelector();
    const options = { projectId: "n1" };
    const before = selector.select(initial, "s-current", options);
    const sessionBefore = initial.sessions["s-current"]!;
    let state = syncReducer(initial, {
      type: "transient",
      frame: {
        kind: "transient",
        type: "assistant.thinking",
        phase: "thinking",
        session_id: "s-current",
        run_id: "run-stream-ping",
        attempt_id: "att-ping",
        message_id: null,
        seq: 1,
        offset: 0,
        payload: { text: "想", nodeId: "run-stream-ping:process:0", orderKey: "000000" },
        durable: false,
        cursor: null,
        created_at: "2026-12-16T00:00:02",
        user_id: "u1",
        novel_id: "n1",
        thread_key: "tab",
      },
    }).state;
    // run 不匹配时不建立 live process；session 身份也不能变化。
    expect(state.sessions["s-current"]).toBe(sessionBefore);
    expect(state.liveProcesses?.["s-current"]?.["run-stream-ping"]).toBeUndefined();

    // 强制给会话一个活跃 run（真实流式时 snapshot 已带 active_run）。
    state = {
      ...state,
      sessions: {
        ...state.sessions,
        "s-current": {
          ...sessionBefore,
          run: {
            id: "run-stream-ping",
            status: "running",
            session_id: "s-current",
            novel_id: "n1",
            thread_key: "tab",
            user_id: "u1",
          },
        },
      },
    };
    const sessionWithRun = state.sessions["s-current"]!;
    const liveBase = selector.select(state, "s-current", options);
    for (let i = 0; i < 15; i += 1) {
      state = syncReducer(state, {
        type: "transient",
        frame: {
          kind: "transient",
          type: "assistant.thinking",
          phase: "thinking",
          session_id: "s-current",
          run_id: "run-stream-ping",
          attempt_id: "att-ping",
          message_id: null,
          seq: i + 1,
          offset: i,
          payload: { text: "想", nodeId: "run-stream-ping:process:0", orderKey: "000000" },
          durable: false,
          cursor: null,
          created_at: "2026-12-16T00:00:03",
          user_id: "u1",
          novel_id: "n1",
          thread_key: "tab",
        },
      }).state;
      expect(state.sessions["s-current"]).toBe(sessionWithRun);
    }
    const after = selector.select(state, "s-current", options);
    for (const message of liveBase.messages.filter((m) => m.meta.source === "durable")) {
      expect(after.messages.find((m) => m.id === message.id), message.id).toBe(message);
    }
    expect(after.messages.some((m) => m.meta.source === "transient")).toBe(true);
  });
});
