/**
 * c-agent-client-sync 3.2：订阅管理器单测。
 * 覆盖：snapshot→follow 游标、重复/乱序事件、snapshot_required 重取、断线重连、
 * abort 不发取消、命令 id 幂等（submit/cancel 按 runId）、多线程隔离、后台
 * run/overview 重挂恢复、引用计数共享订阅。
 */

// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from "vitest";
import fixtureJson from "./__fixtures__/assistant_sync_contract.json";
import {
  AssistantSyncManager,
  assistantSyncRetryDelay,
  backgroundThreadSummaries,
  bookScopeCursorsFromState,
  cancelCommandIdForRun,
  commandIdForRequest,
  createSyncRequestId,
  getAssistantSyncRuntime,
  resetAssistantSyncRuntimes,
  threadScopeCursorsFromState,
  type AssistantSyncSubscription,
} from "./assistantSyncManager";
import type {
  AssistantSyncCommandEnvelope,
  AssistantSyncFollowFrame,
  AssistantSyncTransport,
  BookScopeCursors,
  BookScopeDatasetQuery,
  BookOverviewQuery,
  EventsQuery,
  ThreadFollowQuery,
  ThreadSnapshotQuery,
} from "./assistantSyncTransport";
import { createChatSessionViewSelector } from "./conversationAssembler";
import type {
  BookOverviewResponse,
  BookScopeDataset,
  CommandReceipt,
  RequestMappingDocument,
  ScopeEventEnvelope,
  ScopeEventsPage,
  SessionEventEnvelope,
  ThreadHistoryResponse,
  ThreadSnapshotResponse,
  TransientFrame,
} from "./protocol";

// ── fixture ───────────────────────────────────────────────────────────

const fixtureJsonAny = fixtureJson as unknown as {
  thread_snapshot: ThreadSnapshotResponse;
  book_overview: BookOverviewResponse;
  session_events: SessionEventEnvelope[];
  scope_events: ScopeEventEnvelope[];
};
const fixture = fixtureJsonAny;

function clone<T>(value: T): T {
  return JSON.parse(JSON.stringify(value)) as T;
}

const snapshotBase = (): ThreadSnapshotResponse => clone(fixture.thread_snapshot);
const overviewBase = (): BookOverviewResponse => clone(fixture.book_overview);

function emptyDataset(): BookScopeDataset {
  return {
    kind: "book_scope_dataset",
    user_id: "u1",
    novel_id: "n1",
    generated_at: "2026-12-15T09:00:00",
    limit: 100,
    scope_versions: { user: 2, book: 2, threads: { tab: 3, chat: 1 } },
    scopes: [],
    has_more: false,
    snapshot_required: false,
    reason: null,
  };
}

/** 把 fixture 的一份 snapshot 改写成另一个线程/会话（用于多线程隔离测试）。 */
function otherThreadSnapshot(): ThreadSnapshotResponse {
  const cloned = snapshotBase();
  const s = cloned.snapshot!;
  s.thread_key = "chat";
  s.thread.thread_key = "chat";
  s.thread.scope = { ...s.thread.scope, scope_id: "n1:chat", version: 1, cursor: 1 };
  s.scopes.thread = { ...s.scopes.thread, scope_id: "n1:chat", version: 1, cursor: 1 };
  s.current_session_id = "s-chat";
  if (s.session) {
    s.session = {
      ...s.session,
      id: "s-chat",
      thread_key: "chat",
      is_current: true,
    };
  }
  s.last_event_cursor = { session_id: "s-chat", session_seq: 7 };
  s.active_run = s.active_run
    ? { ...s.active_run, id: "run-chat", thread_key: "chat", session_id: "s-chat" }
    : null;
  s.active_attempt = s.active_attempt
    ? { ...s.active_attempt, session_id: "s-chat", run_id: "run-chat" }
    : null;
  s.queue = { ...s.queue, active_run_id: "run-chat" };
  s.queue_state = "queued";
  s.queue_reason = "thread_busy";
  s.thread.queue_state = "queued";
  s.thread.queue_reason = "thread_busy";
  cloned.cursor = { session_id: "s-chat", session_seq: 7 };
  return cloned;
}

/** 4 条 fixture 事件，可改写成指定 session/run/文本。 */
function eventsFor(
  sessionId = "s-current",
  runId = "run-1",
  text = "设定，再动笔。",
  messageId = "m-a2",
): SessionEventEnvelope[] {
  const events = clone(fixture.session_events);
  for (const event of events) {
    event.session_id = sessionId;
    event.cursor = { session_id: sessionId, session_seq: event.session_seq };
    if (event.run_id) event.run_id = runId;
    const payload = (event.payload ?? {}) as Record<string, unknown>;
    if (event.type === "assistant.text") {
      payload.text = text;
      payload.attempt_id = "att-1";
    }
    if (event.type === "assistant.attempt_settled") {
      payload.message_id = messageId;
      payload.attempt_id = "att-1";
    }
    if (event.type === "assistant.message") {
      payload.message_id = messageId;
      payload.seq = 2;
    }
    if (event.type === "run.terminal") {
      payload.run_id = runId;
    }
    event.payload = payload;
  }
  return events;
}

/** 带后续事件（cursor=11、m-a2）的第二份 snapshot，用于 snapshot_required 重取。 */
function advancedSnapshot(): ThreadSnapshotResponse {
  const cloned = snapshotBase();
  const s = cloned.snapshot!;
  s.last_event_cursor = { session_id: "s-current", session_seq: 11 };
  s.messages = [
    ...s.messages,
    {
      id: "m-a2",
      seq: 2,
      role: "assistant",
      kind: "text",
      content: "设定，再动笔。",
      payload: {},
      status: "done",
      run_id: "run-1",
      attempt_id: "att-1",
      tool_call_id: null,
      created_at: "2026-12-15T09:00:05",
      updated_at: "2026-12-15T09:00:05",
    },
  ];
  s.active_run = null;
  s.active_attempt = null;
  cloned.cursor = { session_id: "s-current", session_seq: 11 };
  return cloned;
}

// ── 可控 follow 流 ────────────────────────────────────────────────────

function abortError(): Error {
  const error = new Error("aborted");
  error.name = "AbortError";
  return error;
}

class ControlledStream {
  private buffer: AssistantSyncFollowFrame[] = [];
  private done = false;
  private error: unknown = null;
  private notifiers = new Set<() => void>();

  push(...frames: AssistantSyncFollowFrame[]): void {
    this.buffer.push(...frames);
    this.notify();
  }

  end(): void {
    this.done = true;
    this.notify();
  }

  fail(error: unknown): void {
    this.error = error;
    this.done = true;
    this.notify();
  }

  private notify(): void {
    const callbacks = [...this.notifiers];
    this.notifiers.clear();
    for (const callback of callbacks) callback();
  }

  async *iterate(signal?: AbortSignal): AsyncGenerator<AssistantSyncFollowFrame> {
    for (;;) {
      if (signal?.aborted) throw abortError();
      if (this.buffer.length > 0) {
        yield this.buffer.shift()!;
        continue;
      }
      if (this.error) throw this.error;
      if (this.done) return;
      await new Promise<void>((resolve, reject) => {
        const onChange = () => {
          signal?.removeEventListener("abort", onAbort);
          resolve();
        };
        const onAbort = () => {
          this.notifiers.delete(onChange);
          reject(abortError());
        };
        this.notifiers.add(onChange);
        signal?.addEventListener("abort", onAbort, { once: true });
      });
    }
  }
}

interface FollowCall {
  novelId: string;
  threadKey: string;
  query: ThreadFollowQuery | undefined;
  signal: AbortSignal | undefined;
  stream: ControlledStream;
}

// ── Fake transport ────────────────────────────────────────────────────

class FakeTransport implements AssistantSyncTransport {
  historyCalls: {
    novelId: string;
    threadKey: string;
    query?: { limit?: number; offset?: number };
  }[] = [];

  snapshotCalls: {
    novelId: string;
    threadKey: string;
    query: ThreadSnapshotQuery | undefined;
    signal: AbortSignal | undefined;
  }[] = [];
  overviewCalls: {
    novelId: string;
    query: BookOverviewQuery | undefined;
    signal: AbortSignal | undefined;
  }[] = [];
  datasetCalls: {
    novelId: string;
    query: BookScopeDatasetQuery | undefined;
  }[] = [];
  followCalls: FollowCall[] = [];
  commandCalls: AssistantSyncCommandEnvelope[] = [];

  snapshots = new Map<string, ThreadSnapshotResponse[]>();
  overviews: BookOverviewResponse[] = [overviewBase()];
  datasets: BookScopeDataset[] = [emptyDataset()];

  snapshotErrors = 0;
  overviewErrors = 0;
  commandError: unknown = null;

  constructor() {
    this.snapshots.set("tab", [snapshotBase()]);
    this.snapshots.set("chat", [otherThreadSnapshot()]);
  }

  private pick<T>(list: T[]): T {
    const selected = list.length > 1 ? list.shift()! : list[0];
    if (selected === undefined) throw new Error("fake list empty");
    return clone(selected);
  }

  async getThreadHistory(
    novelId: string,
    threadKey: string,
    query?: { limit?: number; offset?: number },
    _signal?: AbortSignal,
  ): Promise<ThreadHistoryResponse> {
    this.historyCalls.push({ novelId, threadKey, query });
    return {
      kind: "thread_history",
      sessions: [],
      page: {
        limit: query?.limit ?? 20,
        offset: query?.offset ?? 0,
        has_more: false,
        next_offset: null,
      },
    };
  }

  async getThreadSnapshot(
    novelId: string,
    threadKey: string,
    query?: ThreadSnapshotQuery,
    signal?: AbortSignal,
  ): Promise<ThreadSnapshotResponse> {
    this.snapshotCalls.push({ novelId, threadKey, query, signal });
    if (this.snapshotErrors > 0) {
      this.snapshotErrors -= 1;
      throw new Error("snapshot boom");
    }
    const list = this.snapshots.get(threadKey);
    if (!list) throw new Error(`no snapshot fixture for ${threadKey}`);
    return this.pick(list);
  }

  async getBookOverview(
    novelId: string,
    query?: BookOverviewQuery,
    signal?: AbortSignal,
  ): Promise<BookOverviewResponse> {
    this.overviewCalls.push({ novelId, query, signal });
    if (this.overviewErrors > 0) {
      this.overviewErrors -= 1;
      throw new Error("overview boom");
    }
    return this.pick(this.overviews);
  }

  async getSessionEvents(
    _sessionId: string,
    _query?: EventsQuery,
    _signal?: AbortSignal,
  ): Promise<never> {
    throw new Error("not used");
  }

  async getUserScopeEvents(): Promise<never> {
    throw new Error("not used");
  }

  async getBookScopeEvents(): Promise<never> {
    throw new Error("not used");
  }

  async getThreadScopeEvents(): Promise<never> {
    throw new Error("not used");
  }

  async getBookScopeDataset(
    novelId: string,
    query?: BookScopeDatasetQuery,
    _signal?: AbortSignal,
  ): Promise<BookScopeDataset> {
    this.datasetCalls.push({ novelId, query });
    return this.pick(this.datasets);
  }

  followThread(
    novelId: string,
    threadKey: string,
    query?: ThreadFollowQuery,
    signal?: AbortSignal,
  ): AsyncGenerator<AssistantSyncFollowFrame> {
    const stream = new ControlledStream();
    this.followCalls.push({ novelId, threadKey, query, signal, stream });
    return stream.iterate(signal);
  }

  async postCommand(envelope: AssistantSyncCommandEnvelope): Promise<CommandReceipt> {
    this.commandCalls.push(clone(envelope));
    if (this.commandError) {
      const error = this.commandError;
      this.commandError = null;
      throw error;
    }
    const isSubmit = envelope.command_type === "submit_input";
    const inboxId = isSubmit ? `inbox-${envelope.request_id}` : null;
    return {
      ok: true,
      command_id: envelope.command_id ?? "cmd",
      request_id: envelope.request_id ?? null,
      command_type: envelope.command_type,
      type: envelope.command_type,
      user_id: "u1",
      scope: { novel_id: "n1", thread_key: "tab", session_id: "s-current" },
      novel_id: "n1",
      thread_key: "tab",
      session_id: "s-current",
      payload: envelope.payload ?? {},
      result: { accepted: true },
      replayed: false,
      persisted: true,
      inbox_id: inboxId,
      run_id: null,
      message_id: null,
      assistant_message_id: null,
      status: "queued",
      status_reason: null,
      dispatch: null,
      outcome: "accepted",
      applied: true,
      mapping: {
        request_id: envelope.request_id ?? null,
        inbox_id: inboxId,
        run_id: null,
        message_id: null,
        assistant_message_id: null,
      },
    } as unknown as CommandReceipt;
  }

  async getCommand(): Promise<CommandReceipt> {
    throw new Error("not used");
  }

  async getRequestMapping(): Promise<RequestMappingDocument> {
    throw new Error("not used");
  }

  followFor(threadKey: string, index = 0): FollowCall {
    const calls = this.followCalls.filter((call) => call.threadKey === threadKey);
    const call = calls[index];
    if (!call) throw new Error(`no follow call for ${threadKey}#${index}`);
    return call;
  }
}

async function waitUntil(check: () => void, timeout = 2000): Promise<void> {
  const started = Date.now();
  for (;;) {
    try {
      check();
      return;
    } catch (error) {
      if (Date.now() - started > timeout) throw error;
      await new Promise((resolve) => setTimeout(resolve, 2));
    }
  }
}

const fastRetry = {
  baseDelayMs: 2,
  maxDelayMs: 8,
  factor: 2,
  jitterRatio: 0,
};

function newManager(transport: FakeTransport): AssistantSyncManager {
  return new AssistantSyncManager({
    transport,
    bookRefreshIntervalMs: 60_000,
    retry: fastRetry,
    random: () => 0.5,
  });
}

afterEach(() => {
  resetAssistantSyncRuntimes();
});

// ── 测试 ──────────────────────────────────────────────────────────────

describe("退避 / 游标工具", () => {
  it("assistantSyncRetryDelay 指数退避并封顶；jitter 可注入", () => {
    const policy = { baseDelayMs: 100, factor: 2, maxDelayMs: 500, jitterRatio: 0 };
    expect([1, 2, 3, 4, 5].map((n) => assistantSyncRetryDelay(n, policy))).toEqual([
      100, 200, 400, 500, 500,
    ]);
    const jittered = assistantSyncRetryDelay(
      1,
      { baseDelayMs: 100, factor: 2, maxDelayMs: 500, jitterRatio: 0.2 },
      () => 0,
    );
    expect(jittered).toBe(80);
    expect(assistantSyncRetryDelay(1, policy, () => 0.5)).toBe(100);
  });

  it("requestId → 稳定 commandId；runId → 稳定 cancel commandId", () => {
    expect(commandIdForRequest("req-abc")).toBe("cmd_req-abc");
    expect(commandIdForRequest("req-abc")).toBe(commandIdForRequest("req-abc"));
    expect(cancelCommandIdForRun("run-9")).toBe("cancel_run-9");
    expect(cancelCommandIdForRun("run-9")).toBe(cancelCommandIdForRun("run-9"));
    expect(createSyncRequestId()).not.toBe(createSyncRequestId());
  });

  it("游标从 store 派生（after_seq 语义，按 book/thread/user）", () => {
    const store = newManager(new FakeTransport()).store;
    store.dispatch({
      type: "book_overview",
      response: overviewBase(),
    });
    store.dispatch({ type: "thread_snapshot", response: snapshotBase() });
    const state = store.getState();
    expect(threadScopeCursorsFromState(state, "n1", "tab")).toEqual({
      user: 2,
      book: 2,
      thread: 3,
    });
    const bookCursors = bookScopeCursorsFromState(state, "n1");
    expect(bookCursors.user).toBe(2);
    expect(bookCursors.book).toBe(2);
    expect(bookCursors.threads?.tab).toBe(3);
  });
});

describe("线程订阅：snapshot → follow 游标", () => {
  it("先用 snapshot 对齐，再从 cursor 打开 follow；重复事件按 seq 幂等", async () => {
    const transport = new FakeTransport();
    const manager = newManager(transport);
    const subscription: AssistantSyncSubscription = manager.subscribeThread("n1", "tab");
    await waitUntil(() => expect(transport.followCalls.length).toBe(1));

    expect(transport.snapshotCalls).toHaveLength(1);
    expect(transport.snapshotCalls[0]!.query).toBeUndefined();
    const firstFollow = transport.followFor("tab");
    expect(firstFollow.query?.session_id).toBe("s-current");
    expect(firstFollow.query?.after_seq).toBe(7);
    expect(firstFollow.query?.scope_cursors).toEqual({ user: 2, book: 2, thread: 3 });
    expect(firstFollow.query?.include_transient).toBe(true);

    firstFollow.stream.push(...eventsFor());
    await waitUntil(() =>
      expect(manager.getState().sessions["s-current"]?.cursor.session_seq).toBe(11),
    );
    const session = manager.getState().sessions["s-current"]!;
    expect(session.run).toBeNull();
    expect(session.messages.map((message) => message.id)).toContain("m-a2");
    expect(session.messages).toHaveLength(2);
    expect(manager.getState().required).toBeNull();

    // 重复投递同样 4 条事件：reducer 忽略 seq <= cursor，不重复消息/不重复应用。
    const messageCount = session.messages.length;
    firstFollow.stream.push(...eventsFor());
    await new Promise((resolve) => setTimeout(resolve, 15));
    expect(manager.getState().sessions["s-current"]?.cursor.session_seq).toBe(11);
    expect(manager.getState().sessions["s-current"]?.messages).toHaveLength(messageCount);
    subscription.stop();
  });

  it("不每事件全量重拉：follow 连收 300 条 session_event 只保留初始 1 次 snapshot（不随之重拉）", async () => {
    const transport = new FakeTransport();
    const manager = newManager(transport);
    const sub = manager.subscribeThread("n1", "tab");
    await waitUntil(() => expect(transport.followCalls.length).toBe(1));
    const snapshotBefore = transport.snapshotCalls.length;
    const overviewBefore = transport.overviewCalls.length;
    const datasetBefore = transport.datasetCalls.length;
    const startSeq = snapshotBase().snapshot!.last_event_cursor!.session_seq;
    const template = clone(fixture.session_events[0]!);
    const many: SessionEventEnvelope[] = Array.from({ length: 300 }, (_, i) => ({
      ...template,
      session_seq: startSeq + 1 + i,
      global_id: 50_000 + i,
      type: "assistant.text",
      payload: { text: "x", attempt_id: "att-1" },
      cursor: { session_id: "s-current", session_seq: startSeq + 1 + i },
    }));
    const start = performance.now();
    transport.followFor("tab").stream.push(...many);
    await waitUntil(() =>
      expect(manager.getState().sessions["s-current"]?.cursor.session_seq).toBe(
        startSeq + many.length,
      ),
    );
    const elapsedMs = performance.now() - start;

    // 300 条 durable 事件不应逐条触发 snapshot/overview/scope dataset 重拉。
    expect(transport.snapshotCalls.length).toBe(snapshotBefore);
    expect(transport.overviewCalls.length).toBe(overviewBefore);
    expect(transport.datasetCalls.length).toBe(datasetBefore);
    console.log(
      `PERF managerEventsWithoutRefetch events=${many.length} snapshotCalls=${transport.snapshotCalls.length - snapshotBefore} overviewCalls=${transport.overviewCalls.length - overviewBefore} elapsedMs=${elapsedMs.toFixed(2)}`,
    );
    expect(elapsedMs).toBeLessThan(2000);
    sub.stop();
  });

  it("乱序事件在缺口处缓冲，补齐后按序 drain 到 cursor", async () => {
    const transport = new FakeTransport();
    const manager = newManager(transport);
    manager.subscribeThread("n1", "tab");
    await waitUntil(() => expect(transport.followCalls.length).toBe(1));
    const events = eventsFor();
    const stream = transport.followFor("tab").stream;

    stream.push(events[1]!); // seq 9，先到
    await new Promise((resolve) => setTimeout(resolve, 10));
    expect(manager.getState().sessions["s-current"]?.cursor.session_seq).toBe(7);
    expect(Object.keys(manager.getState().sessions["s-current"]?.pendingEvents ?? {})).toEqual([
      "9",
    ]);

    stream.push(events[0]!); // seq 8 补齐 → 自动 drain 到 9
    await waitUntil(() =>
      expect(manager.getState().sessions["s-current"]?.cursor.session_seq).toBe(9),
    );
    stream.push(events[2]!, events[3]!);
    await waitUntil(() =>
      expect(manager.getState().sessions["s-current"]?.cursor.session_seq).toBe(11),
    );
    expect(manager.getState().sessions["s-current"]?.run).toBeNull();
  });

  it("tool.step_finished：补一次 merge snapshot，把工具前已落库的 assistant 叙述保留为 durable 消息", async () => {
    const transport = new FakeTransport();
    const toolSnapshot = snapshotBase();
    toolSnapshot.snapshot!.messages = [
      ...toolSnapshot.snapshot!.messages,
      {
        ...toolSnapshot.snapshot!.messages[0]!,
        id: "m-tool-call",
        seq: 2,
        role: "assistant",
        kind: "tool_call",
        content: "先看一眼页面，再决定怎么起草。",
        payload: {},
        status: "done",
        run_id: "run-1",
        attempt_id: "att-tool",
        tool_call_id: "call-1",
      },
    ];
    toolSnapshot.snapshot!.last_event_cursor = { session_id: "s-current", session_seq: 9 };
    transport.snapshots.set("tab", [snapshotBase(), toolSnapshot]);
    const manager = newManager(transport);
    const sub = manager.subscribeThread("n1", "tab");
    await waitUntil(() => expect(transport.followCalls.length).toBe(1));
    const baseEvent = clone(fixture.session_events[1]!);
    const toolPayload = {
      run_id: "run-1",
      message_id: "m-tool-call",
      tool: "read_page_fields",
      tool_call_id: "call-1",
      stepId: "call-1",
      step: 1,
      ok: true,
      resultNote: "读到了",
      args: {},
    };
    const callEvent = {
      ...baseEvent,
      type: "tool.call",
      session_seq: 8,
      cursor: { session_id: "s-current", session_seq: 8 },
      run_id: "run-1",
      payload: toolPayload,
    } as SessionEventEnvelope;
    transport.followFor("tab").stream.push(callEvent);
    // 工具运行中不提前拉 snapshot：保住活的 running 工具卡与叙述气泡。
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(transport.snapshotCalls.length).toBe(1);
    const toolEvent = {
      ...callEvent,
      type: "tool.step_finished",
      session_seq: 9,
      cursor: { session_id: "s-current", session_seq: 9 },
      payload: toolPayload,
    } as SessionEventEnvelope;
    transport.followFor("tab").stream.push(toolEvent);
    await waitUntil(() => expect(transport.snapshotCalls.length).toBe(2));
    expect(transport.snapshotCalls[1]!.query).toEqual({ session_id: "s-current" });
    await waitUntil(() => {
      const message = manager
        .getState()
        .sessions["s-current"]?.messages.find((m) => m.id === "m-tool-call");
      expect(message?.content).toBe("先看一眼页面，再决定怎么起草。");
    });
    sub.stop();
  });

  it("snapshot_required 帧 → 重取 snapshot + 刷新 overview/scope，再用新游标重连", async () => {
    const transport = new FakeTransport();
    transport.snapshots.set("tab", [snapshotBase(), advancedSnapshot()]);
    const manager = newManager(transport);
    manager.subscribeThread("n1", "tab");
    await waitUntil(() => expect(transport.followCalls.length).toBe(1));
    expect(transport.snapshotCalls).toHaveLength(1);
    const overviewsBefore = transport.overviewCalls.length;

    transport.followFor("tab").stream.push({
      kind: "snapshot_required",
      reason: "session_cursor_stale",
      generated_at: "2026-12-15T09:00:10",
      session_id: "s-current",
      after_seq: 7,
      latest_seq: 100,
      cursor: { session_id: "s-current", session_seq: 7 },
    });

    await waitUntil(() => expect(transport.followCalls.length).toBe(2));
    // 重取 snapshot（清 required）+ overview/scope dataset 对齐
    expect(transport.snapshotCalls).toHaveLength(2);
    expect(transport.overviewCalls.length).toBeGreaterThan(overviewsBefore);
    const state = manager.getState();
    expect(state.required).toBeNull();
    expect(state.sessions["s-current"]?.cursor.session_seq).toBe(11);
    expect(state.sessions["s-current"]?.messages.map((message) => message.id)).toContain("m-a2");
    // 第二次 follow 从 snapshot 的新游标继续，不静默跳段。
    expect(transport.followFor("tab", 1).query?.after_seq).toBe(11);
  });

  it("断线后先重新 snapshot 再按最新游标 follow（指数退避可注入，当前测试用短延迟）", async () => {
    const transport = new FakeTransport();
    const manager = newManager(transport);
    manager.subscribeThread("n1", "tab");
    await waitUntil(() => expect(transport.followCalls.length).toBe(1));
    const events = eventsFor();
    transport.followFor("tab").stream.push(events[0]!); // seq 8
    await waitUntil(() =>
      expect(manager.getState().sessions["s-current"]?.cursor.session_seq).toBe(8),
    );
    transport.followFor("tab").stream.end();

    await waitUntil(() => expect(transport.followCalls.length).toBe(2));
    expect(transport.snapshotCalls.length).toBeGreaterThanOrEqual(2);
    expect(transport.followFor("tab", 1).query?.after_seq).toBe(8);
    // 第二次 follow 仍活着，可以继续推进。
    transport.followFor("tab", 1).stream.push(...events.slice(1));
    await waitUntil(() =>
      expect(manager.getState().sessions["s-current"]?.cursor.session_seq).toBe(11),
    );
  });

  it("流抛错也按退避重连；snapshot 临时失败会重试直到成功", async () => {
    const transport = new FakeTransport();
    transport.snapshotErrors = 1;
    transport.overviewErrors = 1;
    const manager = newManager(transport);
    manager.subscribeThread("n1", "tab");
    await waitUntil(() => expect(transport.followCalls.length).toBe(1));
    expect(transport.snapshotCalls.length).toBeGreaterThanOrEqual(2);

    transport.followFor("tab").stream.fail(new Error("stream boom"));
    await waitUntil(() => expect(transport.followCalls.length).toBe(2));
    expect(transport.snapshotCalls.length).toBeGreaterThanOrEqual(3);
  });
});

describe("abort 只断订阅，不发取消命令", () => {
  it("stop() 中断 follow、保留运行中状态与游标、无 cancel_run 写请求", async () => {
    const transport = new FakeTransport();
    const manager = newManager(transport);
    const subscription = manager.subscribeThread("n1", "tab");
    await waitUntil(() => expect(transport.followCalls.length).toBe(1));
    const follow = transport.followFor("tab");

    subscription.stop();
    await waitUntil(() => expect(follow.signal?.aborted).toBe(true));
    await new Promise((resolve) => setTimeout(resolve, 15));

    // 断订阅不产生任何命令/终态：run 仍是 running，lastTerminal 为 null。
    expect(transport.commandCalls).toHaveLength(0);
    const session = manager.getState().sessions["s-current"];
    expect(session?.run?.status).toBe("running");
    expect(session?.lastTerminal).toBeNull();
    expect(manager.getState().threads["n1:tab"]?.activeRun?.id).toBe("run-1");
    expect(manager.getState().required).toBeNull();
    expect(transport.followCalls).toHaveLength(1);
  });
});

describe("多 session / 多订阅隔离", () => {
  it("两个线程各跟各的 session 游标；事件只落到所属 session", async () => {
    const transport = new FakeTransport();
    const manager = newManager(transport);
    const tabSubscription = manager.subscribeThread("n1", "tab");
    const chatSubscription = manager.subscribeThread("n1", "chat");
    await waitUntil(() => {
      expect(transport.followCalls.filter((call) => call.threadKey === "tab")).toHaveLength(1);
      expect(transport.followCalls.filter((call) => call.threadKey === "chat")).toHaveLength(1);
    });

    const tabFollow = transport.followFor("tab");
    const chatFollow = transport.followFor("chat");
    expect(tabFollow.query?.session_id).toBe("s-current");
    expect(chatFollow.query?.session_id).toBe("s-chat");
    expect(chatFollow.query?.after_seq).toBe(7);

    chatFollow.stream.push(...eventsFor("s-chat", "run-chat", "另一个线程的回答", "m-chat-a"));
    await waitUntil(() =>
      expect(manager.getState().sessions["s-chat"]?.cursor.session_seq).toBe(11),
    );
    // 另一个线程的事件绝不能写到 tab 的 session 里。
    expect(manager.getState().sessions["s-current"]?.cursor.session_seq).toBe(7);
    expect(manager.getState().sessions["s-current"]?.messages.map((m) => m.id)).toEqual([
      "m-u1",
    ]);
    expect(manager.getState().sessions["s-chat"]?.messages.map((m) => m.id)).toContain(
      "m-chat-a",
    );

    tabFollow.stream.push(...eventsFor());
    await waitUntil(() =>
      expect(manager.getState().sessions["s-current"]?.cursor.session_seq).toBe(11),
    );
    expect(manager.getState().sessions["s-current"]?.messages.map((m) => m.id)).toContain(
      "m-a2",
    );
    expect(manager.getState().sessions["s-chat"]?.messages.some((m) => m.id === "m-a2")).toBe(
      false,
    );

    // 卸载一个线程订阅不删除另一个线程的 store/游标。
    tabSubscription.stop();
    chatSubscription.stop();
    expect(manager.getState().sessions["s-chat"]?.cursor.session_seq).toBe(11);
    expect(manager.getState().sessions["s-current"]?.cursor.session_seq).toBe(11);
  });

  it("同一线程重复 subscribe 共享一个 follow（引用计数），全部 stop 后才 abort", async () => {
    const transport = new FakeTransport();
    const manager = newManager(transport);
    const a = manager.subscribeThread("n1", "tab");
    const b = manager.subscribeThread("n1", "tab");
    await waitUntil(() => expect(transport.followCalls.length).toBe(1));
    const follow = transport.followFor("tab");

    a.stop();
    await new Promise((resolve) => setTimeout(resolve, 10));
    expect(follow.signal?.aborted).toBe(false);
    expect(transport.followCalls).toHaveLength(1);

    b.stop();
    await waitUntil(() => expect(follow.signal?.aborted).toBe(true));
    expect(transport.followCalls).toHaveLength(1);
    expect(transport.commandCalls).toHaveLength(0);
  });
});

describe("命令：submit_input / cancel_run 幂等", () => {
  it("submit_input 的 requestId/commandId 稳定，重复提交同 id 不换构造", async () => {
    const transport = new FakeTransport();
    const manager = newManager(transport);
    const input = {
      novelId: "n1",
      threadKey: "tab",
      sessionId: "s-current",
      text: "继续写",
      snapshot: { page: "chapter", unsaved: ["正文"], thinking: true },
      requestId: "req-fixed",
    };
    const receipt = await manager.submitInput(input);
    await manager.submitInput(input);
    expect(transport.commandCalls).toHaveLength(2);
    expect(transport.commandCalls[0]).toEqual(transport.commandCalls[1]);
    const envelope = transport.commandCalls[0]!;
    expect(envelope.command_type).toBe("submit_input");
    expect(envelope.command_id).toBe("cmd_req-fixed");
    expect(envelope.request_id).toBe("req-fixed");
    expect(envelope.payload).toMatchObject({
      novel_id: "n1",
      thread_key: "tab",
      session_id: "s-current",
      text: "继续写",
      request_id: "req-fixed",
      snapshot: { page: "chapter", unsaved: ["正文"], thinking: true },
    });
    // 收据入 store（requestId 索引），后续 3.6 echo/receipt 可映射 durable。
    expect(manager.getState().receipts["req-fixed"]?.command_id).toBe("cmd_req-fixed");
    expect(receipt.ok).toBe(true);

    // 另一 manager（重挂/刷新）用同一 requestId 重试仍得同一 command id。
    const manager2 = newManager(transport);
    await manager2.submitInput(input);
    expect(transport.commandCalls[2]!.command_id).toBe("cmd_req-fixed");
    expect(transport.commandCalls[2]).toEqual(envelope);
  });

  it("run 中继续 submit_input 不取消/不触碰当前 run（发送与停止分离）", async () => {
    const transport = new FakeTransport();
    const manager = newManager(transport);
    manager.subscribeThread("n1", "tab");
    await waitUntil(() => expect(transport.followCalls.length).toBe(1));
    await manager.submitInput({
      novelId: "n1",
      threadKey: "tab",
      sessionId: "s-current",
      text: "排队下一条",
      requestId: "req-queue",
    });
    expect(transport.commandCalls).toHaveLength(1);
    expect(transport.commandCalls[0]!.command_type).toBe("submit_input");
    // 没有隐式 cancel_run；当前 run 仍由服务端运行。
    expect(
      transport.commandCalls.some((call) => call.command_type === "cancel_run"),
    ).toBe(false);
    expect(manager.getState().sessions["s-current"]?.run?.status).toBe("running");
  });

  it("cancel_run 只传 run_id，按 runId 派生稳定 commandId；不同 run 不同 id", async () => {
    const transport = new FakeTransport();
    const manager = newManager(transport);
    await manager.cancelRun("run-1");
    await manager.cancelRun("run-1");
    expect(transport.commandCalls).toHaveLength(2);
    expect(transport.commandCalls[0]).toEqual(transport.commandCalls[1]);
    const envelope = transport.commandCalls[0]!;
    expect(envelope.command_type).toBe("cancel_run");
    expect(envelope.command_id).toBe("cancel_run-1");
    expect(envelope.payload).toEqual({ run_id: "run-1" });
    expect(envelope.request_id).toBeUndefined();

    await manager.cancelRun("run-2");
    expect(transport.commandCalls[2]!.command_id).toBe("cancel_run-2");
    expect(transport.commandCalls[2]!.payload).toEqual({ run_id: "run-2" });
  });

  it("停止网络失败后用同一 runId 重试 → 复用同一 commandId", async () => {
    const transport = new FakeTransport();
    const manager = newManager(transport);
    transport.commandError = new Error("network down");
    await expect(manager.cancelRun("run-7")).rejects.toThrow("network down");
    expect(transport.commandCalls).toHaveLength(1);
    await manager.cancelRun("run-7");
    expect(transport.commandCalls).toHaveLength(2);
    expect(transport.commandCalls[0]!.command_id).toBe("cancel_run-7");
    expect(transport.commandCalls[1]!.command_id).toBe("cancel_run-7");
  });

  it("command_conflict 409（同 id 不同载荷被拒）：不写成功收据、不自动重试；requestId 映射可原样读回", async () => {
    const transport = new FakeTransport();
    const manager = newManager(transport);
    transport.commandError = Object.assign(new Error("命令 id 已用于不同命令"), {
      status: 409,
      code: "command_conflict",
      details: { command_id: "cmd_req-conflict" },
    });
    const beforeReceipts = Object.keys(manager.getState().receipts).length;
    await expect(
      manager.submitInput({
        novelId: "n1",
        threadKey: "tab",
        sessionId: "s-current",
        text: "同 id 换载荷",
        requestId: "req-conflict",
      }),
    ).rejects.toMatchObject({
      status: 409,
      code: "command_conflict",
      message: "命令 id 已用于不同命令",
    });
    expect(transport.commandCalls).toHaveLength(1); // 不为 409 自动换 id 重发
    expect(transport.commandCalls[0]!.command_id).toBe("cmd_req-conflict");
    expect(Object.keys(manager.getState().receipts)).toHaveLength(beforeReceipts);
    expect(manager.getState().receipts["req-conflict"]).toBeUndefined();

    const mapping = {
      ok: true,
      request_id: "req-conflict",
      command_id: "cmd_req-conflict",
      inbox_id: "inbox-1",
      run_id: "run-1",
      message_id: "msg-1",
      assistant_message_id: "asst-1",
      status: "running",
    } as unknown as RequestMappingDocument;
    const spy = vi
      .spyOn(transport, "getRequestMapping")
      .mockResolvedValue(mapping);
    expect(await manager.getRequestMapping("req-conflict")).toBe(mapping);
    expect(spy).toHaveBeenCalledWith("req-conflict", undefined);
  });
});

describe("书级 overview / 后台 run 恢复", () => {
  it("overview 填充各线程后台 run/队列摘要；退订后重新订阅能再次恢复", async () => {
    const transport = new FakeTransport();
    const manager = newManager(transport);
    const subscription = manager.subscribeBook("n1");
    await waitUntil(() => expect(manager.getState().threads["n1:tab"]).toBeTruthy());
    const state = manager.getState();
    expect(state.threads["n1:tab"]?.hasOverview).toBe(true);
    expect(state.threads["n1:tab"]?.activeRun?.id).toBe("run-1");
    expect(state.threads["n1:chat"]?.activeRun).toBeNull();
    expect(state.threads["n1:chat"]?.queue.pendingCount).toBe(1);
    expect(state.threads["n1:chat"]?.queue.state).toBe("paused");

    const summaries = backgroundThreadSummaries(state, "n1", "tab");
    expect(summaries.map((row) => row.threadKey)).toEqual(["tab", "chat"]);
    expect(summaries[0]!.isCurrent).toBe(true);
    expect(summaries[0]!.activeRun?.id).toBe("run-1");
    expect(summaries[1]!.pendingCount).toBe(1);

    subscription.stop();
    await new Promise((resolve) => setTimeout(resolve, 10));
    expect(transport.commandCalls).toHaveLength(0);

    // 模拟 Aui2Dock 重挂：新 manager/新 store（registry 之外的重建）重新拉 overview。
    const manager2 = newManager(transport);
    manager2.subscribeBook("n1");
    await waitUntil(() => expect(manager2.getState().threads["n1:tab"]).toBeTruthy());
    expect(transport.overviewCalls.length).toBeGreaterThanOrEqual(2);
    expect(manager2.getState().threads["n1:tab"]?.activeRun?.id).toBe("run-1");
    expect(manager2.getState().threads["n1:chat"]?.queue.pendingCount).toBe(1);
  });

  it("看 chat 线程时也能看到 tab 线程的后台 run（overview+snapshot 同时存在）", async () => {
    const transport = new FakeTransport();
    const manager = newManager(transport);
    manager.subscribeThread("n1", "chat");
    await waitUntil(() => expect(transport.followCalls.length).toBe(1));
    const state = manager.getState();
    expect(state.threads["n1:tab"]?.activeRun?.id).toBe("run-1");
    expect(state.threads["n1:chat"]?.currentSessionId).toBe("s-chat");
    const rows = backgroundThreadSummaries(state, "n1", "chat");
    const tabRow = rows.find((row) => row.threadKey === "tab");
    expect(tabRow?.activeRun?.id).toBe("run-1");
    expect(tabRow?.isCurrent).toBe(false);
  });

  it("registry 跨 hook 重挂保留同一 store；reset 释放订阅", () => {
    const transport = new FakeTransport();
    const runtime = getAssistantSyncRuntime("n1", {
      transport,
      bookRefreshIntervalMs: 60_000,
      retry: fastRetry,
    });
    const again = getAssistantSyncRuntime("n1", { transport, bookRefreshIntervalMs: 60_000 });
    expect(again).toBe(runtime);
    const subscription = runtime.manager.subscribeBook("n1");
    subscription.stop();
    resetAssistantSyncRuntimes();
    expect(getAssistantSyncRuntime("n1", { transport }).store).not.toBe(runtime.store);
  });
});

describe("新书无线程：首次 refreshThread 成功后唤醒 follow", () => {
  it("初始 snapshot 404 后线程循环在长退避中，refreshThread 成功会立即重连 follow", async () => {
    const transport = new FakeTransport();
    const manager = new AssistantSyncManager({
      transport,
      bookRefreshIntervalMs: 60_000,
      retry: { baseDelayMs: 60_000, maxDelayMs: 60_000, factor: 1, jitterRatio: 0 },
      random: () => 0.5,
    });
    const subscription = manager.subscribeThread("n1", "fresh");
    await waitUntil(() =>
      expect(transport.snapshotCalls.some((c) => c.threadKey === "fresh")).toBe(true),
    );
    // 让第一次 snapshot 失败的 catch 进入 60s 长退避。
    await new Promise((resolve) => setTimeout(resolve, 10));
    expect(transport.followCalls).toHaveLength(0);

    const fresh = clone(snapshotBase());
    fresh.snapshot!.thread_key = "fresh";
    fresh.snapshot!.thread.thread_key = "fresh";
    transport.snapshots.set("fresh", [fresh]);
    await manager.refreshThread("n1", "fresh");
    expect(transport.snapshotCalls.some((c) => c.threadKey === "fresh")).toBe(true);
    await waitUntil(() => expect(transport.followCalls).toHaveLength(1), 500);
    expect(transport.followCalls[0]!.threadKey).toBe("fresh");
    subscription.stop();
  });
});

describe("refreshThread（队列命令后主动校准）", () => {
  it("取 thread snapshot 并刷新 overview/scope，游标与 required 对齐", async () => {
    const transport = new FakeTransport();
    const manager = newManager(transport);
    const subscription = manager.subscribeBook("n1");
    await waitUntil(() => expect(transport.overviewCalls.length).toBeGreaterThanOrEqual(1));
    const snapshotsBefore = transport.snapshotCalls.length;
    const overviewsBefore = transport.overviewCalls.length;

    await manager.refreshThread("n1", "tab");
    expect(transport.snapshotCalls.length).toBe(snapshotsBefore + 1);
    expect(transport.overviewCalls.length).toBeGreaterThan(overviewsBefore);
    expect(manager.getState().sessions["s-current"]?.cursor.session_seq).toBe(7);
    expect(manager.getState().required).toBeNull();
    subscription.stop();
  });

  it("snapshot_required 时抛错但 reducer.required 保留（交给 follow 重新对齐，不静默跳段）", async () => {
    const transport = new FakeTransport();
    transport.snapshots.set("tab", [
      {
        kind: "thread_snapshot",
        snapshot_required: true,
        reason: "session_cursor_stale",
        snapshot: null,
        cursor: null,
        scope_cursors: null,
      },
    ]);
    const manager = newManager(transport);
    await expect(manager.refreshThread("n1", "tab")).rejects.toThrow(
      "snapshot_required",
    );
    expect(manager.getState().required?.target).toBe("snapshot");
    expect(transport.overviewCalls).toHaveLength(0);
  });
});


// ── 3.8：scope 事件（user/book/thread）跨窗口收敛 ───────────────────────

function scopePage(
  scopeType: "user" | "book" | "thread",
  scopeId: string,
  threadKey: string | null,
  events: ScopeEventEnvelope[],
  after: number,
): ScopeEventsPage {
  const pageEvents = events.filter((event) => event.scope_seq > after);
  const next = pageEvents[pageEvents.length - 1]?.scope_seq ?? after;
  const latest = Math.max(after, events[events.length - 1]?.scope_seq ?? after);
  return {
    kind: "scope_events",
    scope_type: scopeType,
    scope_id: scopeId,
    thread_key: threadKey,
    events: pageEvents,
    after_seq: after,
    next_after_seq: next,
    has_more: false,
    latest_seq: latest,
    version: latest,
    snapshot_required: false,
    reason: null,
    limit: 100,
    cursor: { scope_type: scopeType, scope_id: scopeId, scope_seq: next },
  };
}

function scopeDatasetFor(
  events: ScopeEventEnvelope[],
  cursors?: BookScopeCursors | null,
): BookScopeDataset {
  const userEvents = events.filter(
    (event) => event.scope_type === "user" && event.scope_id === "u1",
  );
  const bookEvents = events.filter(
    (event) => event.scope_type === "book" && event.scope_id === "n1",
  );
  const tabEvents = events.filter(
    (event) => event.scope_type === "thread" && event.scope_id === "n1:tab",
  );
  const chatEvents = events.filter(
    (event) => event.scope_type === "thread" && event.scope_id === "n1:chat",
  );
  const userAfter = cursors?.user ?? 0;
  const bookAfter = cursors?.book ?? 0;
  const tabAfter = cursors?.threads?.tab ?? 0;
  const chatAfter = cursors?.threads?.chat ?? 0;
  const userPage = scopePage("user", "u1", null, userEvents, userAfter);
  const bookPage = scopePage("book", "n1", null, bookEvents, bookAfter);
  const tabPage = scopePage("thread", "n1:tab", "tab", tabEvents, tabAfter);
  const chatPage = scopePage("thread", "n1:chat", "chat", chatEvents, chatAfter);
  return {
    kind: "book_scope_dataset",
    user_id: "u1",
    novel_id: "n1",
    generated_at: "2026-12-15T09:00:00",
    limit: 100,
    scope_versions: {
      user: userPage.latest_seq,
      book: bookPage.latest_seq,
      threads: { tab: tabPage.latest_seq, chat: chatPage.latest_seq },
    },
    scopes: [userPage, bookPage, tabPage, chatPage],
    has_more: false,
    snapshot_required: false,
    reason: null,
  };
}

function scopeTransport(events: ScopeEventEnvelope[]): FakeTransport {
  const transport = new FakeTransport();
  transport.getBookScopeDataset = async (
    _novelId: string,
    query?: BookScopeDatasetQuery,
  ) => clone(scopeDatasetFor(events, query?.cursors));
  return transport;
}

function comparableScopeState(manager: AssistantSyncManager) {
  const state = manager.getState();
  return {
    user: state.users.u1,
    book: state.books.n1,
    threads: state.threads,
    interactions: state.interactions,
  };
}

describe("3.8 scope dataset：user/book/thread 全类型收敛与多窗口", () => {
  it("一个书的 scope dataset 应用 grants/profile/queue/current/interaction/fence/account/memory", async () => {
    const events = clone(fixture.scope_events);
    const transport = scopeTransport(events);
    let accountRefreshEvents = 0;
    const onAccountRefresh = () => {
      accountRefreshEvents += 1;
    };
    window.addEventListener("account-cleanup-refresh", onAccountRefresh);
    const manager = newManager(transport);
    const subscription = manager.subscribeBook("n1");
    await waitUntil(() =>
      expect(manager.getState().users.u1?.scopeCursor.scope_seq).toBe(6),
    );
    await waitUntil(() =>
      expect(manager.getState().threads["n1:tab"]?.scopeCursor.scope_seq).toBe(8),
    );
    const state = manager.getState();
    expect(state.books.n1?.scopeCursor.scope_seq).toBe(5);
    expect(state.books.n1?.grants.tier).toBe("allow_book");
    expect(state.books.n1?.memoryChangedSeq).toBe(5);
    expect(state.users.u1?.profilePaused).toBe(true);
    expect(state.users.u1?.profileClearedAt).toBe("2026-12-15T09:30:00");
    expect(state.users.u1?.accountState?.deleted).toBe(true);
    expect(state.users.u1?.accountState?.cleanup_status).toBe("pending");
    expect(state.users.u1?.activeFence?.id).toBe("fence-1");
    expect(state.threads["n1:tab"]?.currentSessionId).toBe("s-archived");
    expect(state.threads["n1:tab"]?.queue.state).toBe("queued");
    expect(state.threads["n1:tab"]?.queue.reason).toBe("thread_busy");
    expect(state.threads["n1:tab"]?.queue.items.every((item) => item.status === "queued")).toBe(
      true,
    );
    expect(state.interactions["it-pending"]?.status).toBe("approved");
    expect(state.users.u1?.profilePaused).toBe(true);
    // account.state_changed 经 manager → 窗口事件 → 账号清理页重查 /account/state。
    expect(accountRefreshEvents).toBeGreaterThan(0);
    window.removeEventListener("account-cleanup-refresh", onAccountRefresh);

    // 第二次 refresh 用当前游标，不会重复应用旧事件；多窗口独立 store 收敛到同一状态。
    const transport2 = scopeTransport(events);
    const manager2 = newManager(transport2);
    manager2.subscribeBook("n1");
    await waitUntil(() =>
      expect(manager2.getState().users.u1?.scopeCursor.scope_seq).toBe(6),
    );
    await waitUntil(() =>
      expect(manager2.getState().threads["n1:tab"]?.scopeCursor.scope_seq).toBe(8),
    );
    expect(comparableScopeState(manager2)).toEqual(comparableScopeState(manager));

    // 新事件（book scope seq 6）到达后，两窗口各自带上游标 refresh 都收敛。
    const nextEvent: ScopeEventEnvelope = {
      ...clone(
        fixture.scope_events.find((event) => event.type === "grants.changed")!,
      ),
      scope_seq: 6,
      global_id: 9006,
      payload: { tier: "confirm_each" },
    };
    events.push(nextEvent);
    await manager.refreshBook("n1");
    await manager2.refreshBook("n1");
    expect(manager.getState().books.n1?.grants.tier).toBe("confirm_each");
    expect(manager2.getState().books.n1?.grants.tier).toBe("confirm_each");
    expect(manager.getState().books.n1?.scopeCursor.scope_seq).toBe(6);
    expect(manager2.getState().books.n1?.scopeCursor.scope_seq).toBe(6);
    expect(comparableScopeState(manager2)).toEqual(comparableScopeState(manager));
    subscription.stop();
  });

  it("scope_events_page / dataset snapshot_required → 重取 overview + dataset 后再收敛", async () => {
    const events = clone(fixture.scope_events);
    const transport = scopeTransport(events);
    let staleOnce = true;
    let datasetAttempts = 0;
    const baseDataset = transport.getBookScopeDataset.bind(transport);
    transport.getBookScopeDataset = async (novelId, query) => {
      datasetAttempts += 1;
      if (staleOnce) {
        staleOnce = false;
        return {
          ...emptyDataset(),
          snapshot_required: true,
          reason: "scope_cursor_stale",
        };
      }
      return baseDataset(novelId, query);
    };
    const manager = newManager(transport);
    manager.subscribeBook("n1");
    await waitUntil(() =>
      expect(manager.getState().users.u1?.scopeCursor.scope_seq).toBe(6),
    );
    expect(transport.overviewCalls.length).toBeGreaterThanOrEqual(2);
    expect(datasetAttempts).toBeGreaterThanOrEqual(2);
    expect(manager.getState().required).toBeNull();
    expect(manager.getState().books.n1?.grants.tier).toBe("allow_book");
  });

  it("dataset 里 thread scope 落后（snapshot_required）→ 重取该线程 snapshot，而不是被 overview 清掉", async () => {
    const transport = new FakeTransport();
    let staleOnce = true;
    let datasetAttempts = 0;
    transport.getBookScopeDataset = async (novelId, query) => {
      datasetAttempts += 1;
      if (staleOnce) {
        staleOnce = false;
        const empty = scopeDatasetFor([], query?.cursors);
        const stalePage = {
          ...scopePage("thread", "n1:tab", "tab", [], query?.cursors?.threads?.tab ?? 3),
          snapshot_required: true,
          reason: "scope_cursor_stale",
          latest_seq: 99,
          version: 99,
        };
        return {
          ...empty,
          scopes: empty.scopes.map((page) =>
            page.scope_type === "thread" && page.scope_id === "n1:tab"
              ? stalePage
              : page,
          ),
        };
      }
      return clone(scopeDatasetFor([], query?.cursors));
    };
    const manager = newManager(transport);
    manager.subscribeBook("n1");
    await waitUntil(() =>
      expect(manager.getState().sessions["s-current"]).toBeTruthy(),
    );
    expect(datasetAttempts).toBeGreaterThanOrEqual(2);
    expect(
      transport.snapshotCalls.some((call) => call.threadKey === "tab"),
    ).toBe(true);
    expect(manager.getState().required).toBeNull();
    expect(manager.getState().sessions["s-current"]?.cursor.session_seq).toBe(7);
  });

  it("follow SSE 直接携带 user/book/thread scope 事件（grants/profile/queue）", async () => {
    const transport = new FakeTransport();
    const manager = newManager(transport);
    const subscription = manager.subscribeThread("n1", "tab");
    await waitUntil(() => expect(transport.followCalls.length).toBe(1));
    const stream = transport.followFor("tab").stream;
    const grants = clone(
      fixture.scope_events.find((event) => event.type === "grants.changed")!,
    );
    const profile = clone(
      fixture.scope_events.find(
        (event) => event.type === "user.profile_paused_changed",
      )!,
    );
    const queueState: ScopeEventEnvelope = {
      ...clone(
        fixture.scope_events.find(
          (event) => event.type === "thread.queue_state_changed",
        )!,
      ),
      scope_seq: 4,
      payload: {
        queue_state: "paused",
        queue_reason: "user_stop",
        pending_count: 2,
        counts: {
          queued: 0,
          paused: 2,
          held_after_restart: 0,
          held_after_logout: 0,
        },
        active_run_id: null,
        next_position: 5,
      },
    };
    stream.push(grants, profile, queueState);
    await waitUntil(() =>
      expect(manager.getState().books.n1?.grants.tier).toBe("allow_book"),
    );
    await waitUntil(() =>
      expect(manager.getState().users.u1?.profilePaused).toBe(true),
    );
    await waitUntil(() =>
      expect(manager.getState().threads["n1:tab"]?.queue.state).toBe("paused"),
    );
    expect(manager.getState().threads["n1:tab"]?.queue.reason).toBe("user_stop");
    expect(manager.getState().users.u1?.scopeCursor.scope_seq).toBe(3);
    expect(manager.getState().books.n1?.scopeCursor.scope_seq).toBe(3);
    subscription.stop();
  });
});

describe("3.10 断线重连态（不是 run 终态）", () => {
  it("follow 出错 → reconnecting；store 的 run 仍活跃、无 lastTerminal；恢复后 connected", async () => {
    const transport = new FakeTransport();
    const manager = new AssistantSyncManager({
      transport,
      bookRefreshIntervalMs: 60_000,
      retry: { baseDelayMs: 60_000, maxDelayMs: 60_000, jitterRatio: 0 },
      random: () => 0.5,
    });
    const connectionChanges: string[] = [];
    const unsub = manager.subscribeConnection(() =>
      connectionChanges.push(manager.getThreadConnection("n1", "tab")),
    );
    const subscription = manager.subscribeThread("n1", "tab");
    await waitUntil(() => expect(transport.followCalls.length).toBe(1));
    expect(manager.getThreadConnection("n1", "tab")).toBe("connected");

    transport.followFor("tab").stream.fail(new Error("network down"));
    await waitUntil(() =>
      expect(manager.getThreadConnection("n1", "tab")).toBe("reconnecting"),
    );
    const session = manager.getState().sessions["s-current"];
    expect(session?.run?.status).toBe("running");
    expect(session?.lastTerminal).toBeNull();
    // 不得把断线草率当 interrupted/终态：无终态消息、无 required 缺口
    expect(
      session?.messages.some(
        (message) =>
          message.role === "assistant" &&
          ["interrupted", "cancelled", "failed", "budget_exhausted"].includes(
            message.status,
          ),
      ),
    ).toBe(false);
    expect(manager.getState().required).toBeNull();
    expect(connectionChanges).toContain("reconnecting");
    subscription.stop();
    unsub();
  });

  it("短延迟重连后回到 connected 并继续从游标收会话事件", async () => {
    const transport = new FakeTransport();
    const manager = newManager(transport); // base 2ms
    manager.subscribeThread("n1", "tab");
    await waitUntil(() => expect(transport.followCalls.length).toBe(1));
    transport.followFor("tab").stream.fail(new Error("stream lost"));
    await waitUntil(() => expect(transport.followCalls.length).toBe(2));
    await waitUntil(() =>
      expect(manager.getThreadConnection("n1", "tab")).toBe("connected"),
    );
    // 重连前已 snapshot 对齐；第二次 follow 的 after_seq 不落后。
    expect(transport.followFor("tab", 1).query?.after_seq).toBe(7);
    transport.followFor("tab", 1).stream.push(...eventsFor());
    await waitUntil(() =>
      expect(manager.getState().sessions["s-current"]?.cursor.session_seq).toBe(11),
    );
    expect(manager.getState().sessions["s-current"]?.lastTerminal?.status).toBe(
      "completed",
    );
  });
});

describe("3.5 interaction.changed → snapshot 重取终稿正文", () => {
  it("follow 收到的 interaction.changed 只带元数据：重取 snapshot 后 interactions 有 revised 终稿", async () => {
    const transport = new FakeTransport();
    const changed = snapshotBase();
    const snapshot = changed.snapshot!;
    snapshot.session_interactions = snapshot.session_interactions.map((item) =>
      item.id === "it-pending"
        ? {
            ...item,
            status: "approved" as const,
            is_pending: false,
            revision: 2,
            payload: { original_text: "原始提案", final_text: "作者改后的终稿" },
            decided_at: "2026-12-15T09:03:00",
            decided_by: "u1",
          }
        : item,
    );
    snapshot.pending_interactions = snapshot.pending_interactions.filter(
      (item) => item.id !== "it-pending",
    );
    // snapshot 必须反映刚消费的 book scope 事件（version 3），否则 reducer
    // 的旧 snapshot 保护会拒绝它。
    snapshot.scopes.book = { ...snapshot.scopes.book, version: 3 };
    snapshot.scope_versions = { ...snapshot.scope_versions, book: 3 };
    transport.snapshots.set("tab", [snapshotBase(), changed]);

    const manager = newManager(transport);
    const subscription = manager.subscribeThread("n1", "tab");
    await waitUntil(() => expect(transport.followCalls.length).toBe(1));
    expect(manager.getState().interactions["it-pending"]?.status).toBe("pending");
    expect(manager.getState().interactions["it-pending"]?.revision).toBe(1);

    const fixtureEvent = fixture.scope_events.find(
      (event) => event.type === "interaction.changed",
    )!;
    const event = {
      ...clone(fixtureEvent),
      scope_seq: 3,
      global_id: 9003,
      cursor: { scope_type: "book", scope_id: "n1", scope_seq: 3 },
      payload: {
        ...(fixtureEvent.payload as Record<string, unknown>),
        interaction_id: "it-pending",
        status: "approved",
        revision: 2,
      },
    } as ScopeEventEnvelope;
    transport.followFor("tab").stream.push(event);

    await waitUntil(() => {
      expect(manager.getState().interactions["it-pending"]?.status).toBe("approved");
      expect(
        (manager.getState().interactions["it-pending"]?.payload as Record<string, unknown>)
          ?.final_text,
      ).toBe("作者改后的终稿");
    });
    expect(transport.snapshotCalls.length).toBeGreaterThanOrEqual(2);
    const interaction = manager.getState().interactions["it-pending"]!;
    expect(interaction.revision).toBe(2);
    expect(interaction.payload).toMatchObject({
      original_text: "原始提案",
      final_text: "作者改后的终稿",
    });
    subscription.stop();
  });
});

describe("3.7 thread history 独立分页", () => {
  it("offset=0 替换、offset>0 去重追加；失败保留旧列表不伪装空历史", async () => {
    const transport = new FakeTransport();
    const manager = newManager(transport);
    await manager.refreshThread("n1", "tab");
    const pages = [
      {
        kind: "thread_history" as const,
        sessions: [
          {
            session_id: "s-archived",
            title: "旧对话",
            created_at: "2026-12-14T08:00:00",
            updated_at: "2026-12-14T09:30:00",
            archived_at: "2026-12-14T10:00:00",
            is_current: false,
          },
          {
            id: "s-cleared",
            created_at: "2026-12-13T08:00:00",
            cleared_at: "2026-12-13T09:00:00",
          },
          {
            id: "s-current",
            title: "当前对话",
            created_at: "2026-12-15T08:00:00",
            is_current: true,
          },
        ],
        page: { limit: 3, offset: 0, has_more: true, next_offset: 3 },
      },
      {
        kind: "thread_history" as const,
        sessions: [
          {
            session_id: "s-older",
            title: "更早",
            created_at: "2026-12-12T08:00:00",
          },
        ],
        page: { limit: 3, offset: 3, has_more: false, next_offset: null },
      },
    ];
    let calls = 0;
    transport.getThreadHistory = async (_novelId, _threadKey, query) => {
      expect(query).toEqual({ limit: 3, offset: calls * 3 });
      return clone(pages[calls++]);
    };
    await manager.loadThreadHistory("n1", "tab", { limit: 3, offset: 0 });
    let history = manager.getState().threads["n1:tab"]!.history;
    expect(history.sessions.map((session) => session.id)).toEqual([
      "s-archived",
      "s-current",
    ]);
    expect(history.sessions.find((session) => session.id === "s-current")!.is_current).toBe(
      true,
    );
    expect(history.page.has_more).toBe(true);
    expect(history.page.next_offset).toBe(3);
    await manager.loadThreadHistory("n1", "tab", { limit: 3, offset: 3 });
    history = manager.getState().threads["n1:tab"]!.history;
    expect(history.sessions.map((session) => session.id)).toEqual([
      "s-archived",
      "s-current",
      "s-older",
    ]);
    expect(history.page.has_more).toBe(false);

    transport.getThreadHistory = async () => {
      throw new Error("历史接口 404");
    };
    await expect(
      manager.loadThreadHistory("n1", "tab", { limit: 3, offset: 0 }),
    ).rejects.toThrow("历史接口 404");
    expect(
      manager.getState().threads["n1:tab"]!.history.sessions.map((session) => session.id),
    ).toEqual(["s-archived", "s-current", "s-older"]);
  });
});


function liveThinkingFrame(seq: number, offset: number, text: string): TransientFrame {
  return {
    kind: "transient",
    type: "assistant.thinking",
    phase: "thinking",
    session_id: "s-current",
    run_id: "run-1",
    attempt_id: "att-1",
    message_id: null,
    seq,
    offset,
    payload: {
      text,
      nodeId: "run-1:process:0",
      orderKey: "000000",
    },
    durable: false,
    cursor: null,
    created_at: "2026-12-15T09:00:01",
    user_id: "u1",
    novel_id: "n1",
    thread_key: "tab",
  };
}

describe("流式 transient 帧按动画帧合批", () => {
  it("同一帧内 10 个 thinking chunk 只提交通知一次；每 tick 的 live process 节点状态完整", async () => {
    const transport = new FakeTransport();
    const manager = newManager(transport);
    const subscription = manager.subscribeThread("n1", "tab");
    await waitUntil(() => expect(transport.followCalls.length).toBe(1));
    let notifications = 0;
    const off = manager.store.subscribe(() => {
      notifications += 1;
    });
    const stream = transport.followFor("tab").stream;
    stream.push(
      ...Array.from({ length: 10 }, (_, i) =>
        liveThinkingFrame(i + 1, i, String(i)),
      ),
    );
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(notifications).toBe(1);
    const live = manager.getState().liveProcesses?.["s-current"]?.["run-1"];
    expect(live?.items[0]).toMatchObject({
      kind: "thinking",
      nodeId: "run-1:process:0",
      text: "0123456789",
    });
    off();
    subscription.stop();
  });

  it("durable session_event 到达前强制 flush 排队 transient，不把流前缀排到结算后", async () => {
    const transport = new FakeTransport();
    const manager = newManager(transport);
    const subscription = manager.subscribeThread("n1", "tab");
    await waitUntil(() => expect(transport.followCalls.length).toBe(1));
    const stream = transport.followFor("tab").stream;
    stream.push(
      liveThinkingFrame(1, 0, "先"),
      liveThinkingFrame(2, 1, "想"),
      ...eventsFor().slice(0, 1),
    );
    await waitUntil(() =>
      expect(manager.getState().sessions["s-current"]?.cursor.session_seq).toBe(8),
    );
    expect(
      manager.getState().liveProcesses?.["s-current"]?.["run-1"]?.items[0]?.text,
    ).toBe("先想");
    subscription.stop();
  });
});


describe("提交回执 refreshThread messageMode=merge", () => {
  it("只追加新消息并保留旧 durable message 对象引用（发送瞬间不整表重渲染）", async () => {
    const transport = new FakeTransport();
    const manager = newManager(transport);
    const subscription = manager.subscribeThread("n1", "tab");
    await waitUntil(() => expect(transport.followCalls.length).toBe(1));
    const selector = createChatSessionViewSelector();
    const options = { projectId: "n1" };
    const before = selector.select(manager.getState(), "s-current", options);
    expect(before.messages.length).toBeGreaterThan(0);

    transport.snapshots.set("tab", [advancedSnapshot()]);
    await manager.refreshThread("n1", "tab", { messageMode: "merge" });
    const after = selector.select(manager.getState(), "s-current", options);
    expect(after.messages.some((m) => m.id === "m-a2")).toBe(true);
    for (const oldMessage of before.messages.filter((m) => m.meta.source === "durable")) {
      const same = after.messages.find((m) => m.id === oldMessage.id);
      expect(same, oldMessage.id).toBe(oldMessage);
    }
    subscription.stop();
  });

  it("不传 messageMode 的 refresh 仍走 replace（显式重载/缺口修复语义不变）", async () => {
    const transport = new FakeTransport();
    const manager = newManager(transport);
    const subscription = manager.subscribeThread("n1", "tab");
    await waitUntil(() => expect(transport.followCalls.length).toBe(1));
    transport.snapshots.set("tab", [advancedSnapshot()]);
    await manager.refreshThread("n1", "tab");
    const session = manager.getState().sessions["s-current"]!;
    expect(session.messages.map((m) => m.id)).toEqual(["m-u1", "m-a2"]);
    subscription.stop();
  });
});
