/**
 * c-agent-client-sync 3.2：按书多路复用的订阅管理器（与 React 生命周期解耦）。
 *
 * 职责：
 * - 书级 overview + scope dataset 轮询/唤醒刷新，供后台线程 run/队列摘要恢复；
 * - 每个 (novel, thread) 一条 follow SSE 订阅：先 snapshot 对齐，再按会话/scope
 *   游标跟随；断线/流结束用指数退避重连，每次重连先重新 snapshot；
 * - `snapshot_required` 时重取 snapshot/overview（由 reducer 置 required，管理器
 *   看到后立即 resync），绝不静默跳段；
 * - abort/stop 只断只读订阅，不发任何取消/终态命令（reducer 游标/状态不落终态）；
 * - 命令：submit_input 带稳定 requestId + 确定性 commandId；cancel_run 按 runId
 *   且同 run 派生稳定 commandId（重复点击/重试幂等）。
 *
 * 注入点（测试）：transport、重试策略/随机数、轮询间隔、onError、store。
 */

import {
  assistantSyncTransport,
  isAssistantSyncAbortError,
  type AssistantSyncCommandEnvelope,
  type AssistantSyncFollowFrame,
  type AssistantSyncTransport,
  type BookScopeCursors,
  type ThreadHistoryQuery,
} from "./assistantSyncTransport";
import type {
  AgentRun,
  CommandReceipt,
  JsonObject,
  OverviewThread,
  QueueCounts,
  QueueState,
  RequestMappingDocument,
  ScopeType,
  TransientFrame,
} from "./protocol";
// type-only imports above keep this module safe for SSR/tests without DOM.
import type {
  BookOverviewResponse,
  ThreadHistoryResponse,
  ThreadSnapshotResponse,
} from "./protocol";
import {
  createAssistantSyncStore,
  threadScopeId,
  type AssistantSyncState,
  type AssistantSyncStore,
  type SyncAction,
  type ThreadSyncState,
} from "./reducer";

// ── 重试策略 ──────────────────────────────────────────────────────────

export interface AssistantSyncRetryPolicy {
  /** 第一次失败后的等待（ms）。 */
  baseDelayMs?: number;
  /** 每次失败翻倍因子。 */
  factor?: number;
  /** 指数退避上限（ms）。 */
  maxDelayMs?: number;
  /** 抖动比例（0..1；0=确定性）。 */
  jitterRatio?: number;
}

export const DEFAULT_RETRY_POLICY: Required<AssistantSyncRetryPolicy> = {
  baseDelayMs: 500,
  factor: 2,
  maxDelayMs: 30_000,
  jitterRatio: 0.2,
};

/**
 * 纯函数：第 `failures` 次失败（从 1 起）后的退避时长。注入 random 便于测试。
 */
export function assistantSyncRetryDelay(
  failures: number,
  policy: AssistantSyncRetryPolicy = {},
  random: () => number = Math.random,
): number {
  const merged = { ...DEFAULT_RETRY_POLICY, ...policy };
  const exponent = Math.max(0, failures - 1);
  const base = Math.max(0, merged.baseDelayMs) * Math.pow(merged.factor, exponent);
  const capped = Math.min(Math.max(0, merged.maxDelayMs), base);
  const ratio = Math.min(1, Math.max(0, merged.jitterRatio));
  const jittered = capped * (1 + ratio * (2 * random() - 1));
  return Math.max(1, Math.round(jittered));
}

// ── 公共类型 ──────────────────────────────────────────────────────────

export interface AssistantSyncSubscription {
  stop(): void;
}

/** 线程 follow 的连接态（只做展示；断线不是 run 终态）。 */
export type AssistantSyncConnectionState = "connected" | "reconnecting";

export interface AssistantSyncManagerOptions {
  store?: AssistantSyncStore;
  transport?: AssistantSyncTransport;
  /** 书级 overview/scope 刷新间隔；默认 15000ms。 */
  bookRefreshIntervalMs?: number;
  /** 断线/失败重连策略（指数退避）。 */
  retry?: AssistantSyncRetryPolicy;
  /** 可注入随机源（抖动）；默认 Math.random。 */
  random?: () => number;
  /** 错误观测（不含 abort）；默认 noop。 */
  onError?: (context: { scope: "book" | "thread" | "command"; error: unknown }) => void;
}

export interface SubmitInputRequest {
  novelId: string;
  threadKey: string;
  sessionId?: string | null;
  text: string;
  /** 提交快照：page/focus/unsaved/prose_text/tool_hint/thinking/api_config_id/model 等。 */
  snapshot?: JsonObject;
  /** 提交回显 + 幂等键。省略时由管理器生成；重试必须复用同一个值。 */
  requestId?: string;
  commandId?: string;
  signal?: AbortSignal;
}

export interface CancelRunRequest {
  runId: string;
  commandId?: string;
  signal?: AbortSignal;
}

export interface BackgroundThreadSummary {
  scopeId: string;
  threadKey: string;
  activeRun: AgentRun | null;
  queueState: QueueState;
  queueReason: string | null;
  pendingCount: number;
  counts: QueueCounts;
  currentSessionId: string | null;
  updatedAt: string | null;
  isCurrent: boolean;
}

// ── 小工具 ────────────────────────────────────────────────────────────

let fallbackIdCounter = 0;

/** requestId 生成（稳定值由调用方传入并复用）。 */
export function createSyncRequestId(): string {
  const cryptoObj = (globalThis as { crypto?: { randomUUID?: () => string } }).crypto;
  if (cryptoObj?.randomUUID) return `req_${cryptoObj.randomUUID()}`;
  fallbackIdCounter += 1;
  return `req_${Date.now().toString(36)}_${fallbackIdCounter.toString(36)}`;
}

/** 同样的 requestId 永远派生同样的 commandId（≤64 字符：req_+36=40，cmd_+40=44）。 */
export function commandIdForRequest(requestId: string): string {
  return `cmd_${requestId}`;
}

/** 同一个 runId 的停止命令永远用同一个 commandId（重复点击/网络重试幂等）。 */
export function cancelCommandIdForRun(runId: string): string {
  return `cancel_${runId}`;
}

function isAbort(error: unknown, signal?: AbortSignal): boolean {
  return Boolean(signal?.aborted) || isAssistantSyncAbortError(error);
}

function threadOf(
  state: AssistantSyncState,
  novelId: string,
  threadKey: string,
): ThreadSyncState | null {
  return (
    state.threads[threadScopeId(novelId, threadKey)] ??
    Object.values(state.threads).find(
      (thread) => thread.novelId === novelId && thread.threadKey === threadKey,
    ) ??
    null
  );
}

/** 当前 store 的 scope 游标（after_seq 语义：已消费到的版本）。 */
export function threadScopeCursorsFromState(
  state: AssistantSyncState,
  novelId: string,
  threadKey: string,
): Partial<Record<ScopeType, number>> {
  const thread = threadOf(state, novelId, threadKey);
  const userId = thread?.userId ?? state.books[novelId]?.userId ?? null;
  const out: Partial<Record<ScopeType, number>> = {
    book: state.books[novelId]?.scopeCursor.scope_seq ?? 0,
    thread: thread?.scopeCursor.scope_seq ?? 0,
  };
  if (userId) out.user = state.users[userId]?.scopeCursor.scope_seq ?? 0;
  return out;
}

export function bookScopeCursorsFromState(
  state: AssistantSyncState,
  novelId: string,
): BookScopeCursors {
  const book = state.books[novelId];
  const userId = book?.userId ?? null;
  const threads: Record<string, number> = {};
  for (const thread of Object.values(state.threads)) {
    if (thread.novelId === novelId) {
      threads[thread.threadKey] = thread.scopeCursor.scope_seq;
    }
  }
  return {
    user: userId ? state.users[userId]?.scopeCursor.scope_seq ?? 0 : 0,
    book: book?.scopeCursor.scope_seq ?? 0,
    threads,
  };
}

export interface OverviewThreadSummary extends BackgroundThreadSummary {
  pendingApprovalCount: number | null;
  pendingInteractionCount: number | null;
}

export function backgroundThreadSummaries(
  state: AssistantSyncState,
  novelId: string,
  currentThreadKey: string | null,
): OverviewThreadSummary[] {
  const out: OverviewThreadSummary[] = [];
  for (const thread of Object.values(state.threads)) {
    if (thread.novelId !== novelId) continue;
    if (!thread.hasOverview && !thread.hasSnapshot) continue;
    out.push({
      scopeId: thread.scopeId,
      threadKey: thread.threadKey,
      activeRun: thread.activeRun,
      queueState: thread.queue.state,
      queueReason: thread.queue.reason,
      pendingCount: thread.queue.pendingCount,
      counts: { ...thread.queue.counts },
      currentSessionId: thread.currentSessionId,
      updatedAt: thread.updatedAt,
      isCurrent: thread.threadKey === currentThreadKey,
      pendingApprovalCount: thread.pendingApprovalCount,
      pendingInteractionCount: thread.pendingInteractionCount,
    });
  }
  out.sort((a, b) => {
    if (a.isCurrent !== b.isCurrent) return a.isCurrent ? -1 : 1;
    return a.threadKey.localeCompare(b.threadKey);
  });
  return out;
}

/** 从 overview 线程摘要构造（导出便于测试/外部只读视图）。 */
export function overviewThreadToSummary(
  thread: OverviewThread,
  currentThreadKey: string | null,
  scopeId: string,
): BackgroundThreadSummary {
  const summary = thread.queue;
  return {
    scopeId,
    threadKey: thread.thread_key,
    activeRun: thread.active_run,
    queueState: summary?.queue_state ?? thread.queue_state,
    queueReason: summary?.queue_reason ?? thread.queue_reason,
    pendingCount: summary?.pending_count ?? 0,
    counts: summary?.counts ?? {
      queued: 0,
      paused: 0,
      held_after_restart: 0,
      held_after_logout: 0,
    },
    currentSessionId: thread.current_session_id,
    updatedAt: thread.updated_at,
    isCurrent: thread.thread_key === currentThreadKey,
  };
}

// ── 可唤醒的等待 ──────────────────────────────────────────────────────

interface LoopWait {
  wait(ms: number, signal: AbortSignal): Promise<"timeout" | "wake" | "aborted">;
  wake(): void;
}

function createLoopWait(): LoopWait {
  let wakeRequested = false;
  let current: (() => void) | null = null;
  return {
    wake() {
      wakeRequested = true;
      const fn = current;
      current = null;
      fn?.();
    },
    wait(ms, signal) {
      if (signal.aborted) return Promise.resolve("aborted");
      if (wakeRequested) {
        wakeRequested = false;
        return Promise.resolve("wake");
      }
      return new Promise((resolve) => {
        let settled = false;
        const finish = (result: "timeout" | "wake" | "aborted") => {
          if (settled) return;
          settled = true;
          clearTimeout(timer);
          signal.removeEventListener("abort", onAbort);
          if (current === wakeFn) current = null;
          resolve(result);
        };
        const onAbort = () => finish("aborted");
        const wakeFn = () => {
          wakeRequested = false;
          finish("wake");
        };
        const timer = setTimeout(() => finish("timeout"), Math.max(0, ms));
        current = wakeFn;
        signal.addEventListener("abort", onAbort, { once: true });
      });
    },
  };
}

class SnapshotRequiredRetry extends Error {
  constructor() {
    super("snapshot_required");
    this.name = "SnapshotRequiredRetry";
  }
}

// ── 管理器 ────────────────────────────────────────────────────────────

interface BookRuntimeState {
  novelId: string;
  refs: number;
  stopped: boolean;
  controller: AbortController;
  wait: LoopWait;
  failures: number;
  chain: Promise<void>;
  loopPromise: Promise<void> | null;
  started: boolean;
}

interface ThreadRuntimeState {
  key: string;
  novelId: string;
  threadKey: string;
  sessionIdHint: string | null;
  refs: number;
  stopped: boolean;
  controller: AbortController;
  wait: LoopWait;
  failures: number;
  loopPromise: Promise<void> | null;
  /** 只读连接态（断流/重试时 reconnecting；成功 snapshot 对齐后 connected）。 */
  connection: AssistantSyncConnectionState;
}

export class AssistantSyncManager {
  readonly store: AssistantSyncStore;
  readonly transport: AssistantSyncTransport;

  private readonly books = new Map<string, BookRuntimeState>();
  private readonly threads = new Map<string, ThreadRuntimeState>();
  private readonly bookRefreshIntervalMs: number;
  private readonly retry: AssistantSyncRetryPolicy;
  private readonly random: () => number;
  private readonly connectionListeners = new Set<() => void>();
  private readonly reportError: NonNullable<AssistantSyncManagerOptions["onError"]>;
  private readonly interactionResyncInFlight = new Set<string>();
  /** tool.step_finished 后按线程串行重取的一次 durable snapshot（补回工具前叙述消息）。 */
  private readonly toolDurableResync = new Map<string, Promise<void>>();
  private disposed = false;
  /** 高频思考/正文/工具 transient 帧按动画帧合批；durable 到达前同步 flush。 */
  private pendingTransients: TransientFrame[] = [];
  private transientFlushKind: "raf" | "timer" | null = null;
  private transientFlushHandle: number | ReturnType<typeof setTimeout> | null = null;

  constructor(options: AssistantSyncManagerOptions = {}) {
    this.store = options.store ?? createAssistantSyncStore();
    this.transport = options.transport ?? assistantSyncTransport;
    this.bookRefreshIntervalMs = options.bookRefreshIntervalMs ?? 15_000;
    this.retry = options.retry ?? {};
    this.random = options.random ?? Math.random;
    this.reportError = options.onError ?? (() => undefined);
  }

  getState(): AssistantSyncState {
    return this.store.getState();
  }

  // ── 书级订阅 ────────────────────────────────────────────────────────

  /** 订阅一本书的 overview + scope 数据集（多消费者引用计数）。 */
  subscribeBook(novelId: string): AssistantSyncSubscription {
    this.assertAlive();
    const state = this.ensureBook(novelId);
    state.refs += 1;
    this.startBookLoop(state);
    let stopped = false;
    return {
      stop: () => {
        if (stopped) return;
        stopped = true;
        state.refs = Math.max(0, state.refs - 1);
        if (state.refs === 0) {
          this.stopBook(state);
          this.books.delete(novelId);
        }
      },
    };
  }

  private ensureBook(novelId: string): BookRuntimeState {
    const existing = this.books.get(novelId);
    if (existing) return existing;
    const state: BookRuntimeState = {
      novelId,
      refs: 0,
      stopped: false,
      controller: new AbortController(),
      wait: createLoopWait(),
      failures: 0,
      chain: Promise.resolve(),
      loopPromise: null,
      started: false,
    };
    this.books.set(novelId, state);
    return state;
  }

  private stopBook(state: BookRuntimeState): void {
    state.stopped = true;
    state.controller.abort();
    state.wait.wake();
  }

  private startBookLoop(state: BookRuntimeState): void {
    if (state.loopPromise || state.stopped) return;
    state.started = true;
    state.loopPromise = (async () => {
      while (!state.stopped) {
        let ok = true;
        try {
          await this.refreshBook(state.novelId);
          state.failures = 0;
        } catch (error) {
          ok = false;
          state.failures += 1;
          if (!isAbort(error, state.controller.signal)) {
            this.reportError({ scope: "book", error });
          }
        }
        if (state.stopped) break;
        const delay = ok
          ? this.bookRefreshIntervalMs
          : assistantSyncRetryDelay(state.failures, this.retry, this.random);
        const outcome = await state.wait.wait(delay, state.controller.signal);
        if (outcome === "aborted" || state.stopped) break;
      }
    })().finally(() => {
      state.loopPromise = null;
    });
  }

  /** 立即刷新一次书级 overview + 全部 scope（排队串行化，避免并发读重叠）。 */
  refreshBook(novelId: string): Promise<void> {
    const state = this.books.get(novelId);
    if (!state) return Promise.reject(new Error(`book ${novelId} 尚未订阅`));
    const task = () => this.refreshBookOnce(state);
    const next = state.chain.then(task, task);
    state.chain = next.then(
      () => undefined,
      () => undefined,
    );
    return next;
  }

  private async refreshBookOnce(state: BookRuntimeState): Promise<void> {
    const signal = state.controller.signal;
    for (let round = 0; round < 4; round += 1) {
      const overview: BookOverviewResponse = await this.transport.getBookOverview(
        state.novelId,
        undefined,
        signal,
      );
      this.dispatch({ type: "book_overview", response: overview });
      if (overview.snapshot_required || !overview.overview) {
        if (round === 3) throw new SnapshotRequiredRetry();
        continue;
      }
      await this.fetchBookScopes(state);
      const required = this.store.getState().required;
      if (!required) return;
      if (required.target === "snapshot") {
        // book scope dataset 里的 thread scope 过期 → reducer 要求 snapshot，而不是
        // overview；必须重取该线程 snapshot，否则下一轮 overview 会无条件清 requirement。
        const threadKey =
          required.threadKey ??
          (required.scopeId && required.scopeId.includes(":")
            ? required.scopeId.slice(required.scopeId.indexOf(":") + 1)
            : null);
        if (!threadKey) throw new SnapshotRequiredRetry();
        const response = await this.transport.getThreadSnapshot(
          state.novelId,
          threadKey,
          undefined,
          signal,
        );
        this.dispatch({ type: "thread_snapshot", response });
        if (response.snapshot_required || !response.snapshot) {
          throw new SnapshotRequiredRetry();
        }
        // snapshot 成功后 required 清掉；再跑一轮 overview + dataset 补其它 scope。
        continue;
      }
      // overview requirement → 下一轮重取 overview（带新 cursor 再补 dataset）。
    }
    throw new SnapshotRequiredRetry();
  }

  private async fetchBookScopes(state: BookRuntimeState): Promise<void> {
    const signal = state.controller.signal;
    for (let page = 0; page < 50; page += 1) {
      if (state.stopped) return;
      const cursors = bookScopeCursorsFromState(this.store.getState(), state.novelId);
      const dataset = await this.transport.getBookScopeDataset(
        state.novelId,
        { cursors },
        signal,
      );
      this.dispatch({ type: "book_scope_dataset", dataset });
      if (
        dataset.scopes?.some((page) =>
          page.events?.some((event) => event.type === "account.state_changed"),
        )
      ) {
        this.notifyAccountCleanup();
      }
      if (
        dataset.scopes?.some((page) =>
          page.events?.some((event) => event.type === "interaction.changed"),
        )
      ) {
        // dataset 游标可能先于 thread follow 消费掉 interaction.changed；此时
        // follow 不会再收到该事件，主动按已订阅线程重取 snapshot 拿终稿正文。
        this.requestInteractionResyncForNovel(state.novelId);
      }
      if (this.store.getState().required) return;
      const hasMore =
        dataset.has_more || dataset.scopes.some((scopePage) => scopePage.has_more);
      if (!hasMore) return;
    }
  }

  /**
   * 主动取一次线程 snapshot + overview/scope 对齐。队列命令回执/409 后校准按钮
   * 用；与 follow 循环并发安全（reducer 按游标/版本去重）。snapshot_required 时
   * 保留 reducer.required 交给 follow 循环的 resync 处理，不静默清缺口。
   */
  async refreshThread(
    novelId: string,
    threadKey: string,
    options: { sessionId?: string | null; messageMode?: "replace" | "merge" } = {},
  ): Promise<void> {
    this.assertAlive();
    const query = options.sessionId ? { session_id: options.sessionId } : undefined;
    const response = await this.transport.getThreadSnapshot(
      novelId,
      threadKey,
      query,
    );
    this.dispatch({
      type: "thread_snapshot",
      response,
      ...(options.messageMode ? { messageMode: options.messageMode } : {}),
    });
    if (response.snapshot_required || !response.snapshot) {
      throw new SnapshotRequiredRetry();
    }
    // 新书/新页面首次 snapshot 404：follow 循环按指数退避休眠（最久 30s）。
    // 提交后 refreshThread 已成功拿到真实线程，必须立刻唤醒它重新对齐并打开
    // follow，否则第一次回复的流式/终态要等到旧退避计时结束才出现。
    this.wakeThreads(novelId, threadKey);
    if (this.books.has(novelId)) {
      try {
        await this.refreshBook(novelId);
      } catch (error) {
        if (!isAbort(error)) this.reportError({ scope: "book", error });
      }
    }
  }

  /**
   * 3.7：线程历史会话独立分页（GET .../history?limit&offset）。
   * offset=0 替换，offset>0 按 id 去重追加；网络失败直接抛给调用方，
   * 不把失败当成空历史，也不清空已有列表。
   */
  async loadThreadHistory(
    novelId: string,
    threadKey: string,
    query: ThreadHistoryQuery = {},
    signal?: AbortSignal,
  ): Promise<ThreadHistoryResponse> {
    this.assertAlive();
    const response = await this.transport.getThreadHistory(
      novelId,
      threadKey,
      query,
      signal,
    );
    this.dispatch({
      type: "thread_history",
      novelId,
      threadKey,
      response,
      append: (query.offset ?? 0) > 0,
    });
    return response;
  }

  // ── 连接态（3.10 断线重连展示；不是 run 终态） ─────────────────────────

  /** 当前线程 follow 是否正在重连：任一 shell 订阅在重连即 reconnecting。 */
  getThreadConnection(
    novelId: string,
    threadKey: string,
  ): AssistantSyncConnectionState {
    for (const state of this.threads.values()) {
      if (state.novelId === novelId && state.threadKey === threadKey) {
        if (state.connection === "reconnecting") return "reconnecting";
      }
    }
    return "connected";
  }

  /** 订阅连接态变化（useSyncExternalStore 可安全使用；返回退订函数）。 */
  subscribeConnection(listener: () => void): () => void {
    this.connectionListeners.add(listener);
    return () => {
      this.connectionListeners.delete(listener);
    };
  }

  private notifyConnection(): void {
    for (const listener of [...this.connectionListeners]) {
      try {
        listener();
      } catch {
        /* 订阅者异常不能打断 follow 循环 */
      }
    }
  }

  private setThreadConnection(
    state: ThreadRuntimeState,
    next: AssistantSyncConnectionState,
  ): void {
    if (state.connection === next) return;
    state.connection = next;
    // 聚合结果可能不变（同线程另一次订阅仍 connected）；useSyncExternalStore 对
    // 相同字符串快照会自行跳过渲染，这里只负责通知。
    this.notifyConnection();
  }

  /** 唤醒书级循环（命令收据/scope 事件后尽快反映 overview/queue）。 */
  wakeBook(novelId: string): void {
    this.books.get(novelId)?.wait.wake();
  }

  /** 线程 snapshot 已对齐后立即唤醒跟随它的 follow 循环并清失败退避。 */
  private wakeThreads(novelId: string, threadKey: string): void {
    for (const state of this.threads.values()) {
      if (
        state.novelId !== novelId ||
        state.threadKey !== threadKey ||
        state.stopped
      ) {
        continue;
      }
      state.failures = 0;
      state.wait.wake();
    }
  }

  // ── 线程 follow 订阅 ────────────────────────────────────────────────

  /**
   * 订阅一个线程：snapshot 对齐 → follow SSE → 断线退避 → 重新 snapshot。
   * 同一线程多个订阅共享一个循环（引用计数）。`sessionId` 显式给定时固定跟该会话
   * （只读历史等）；省略时跟随线程 current，并在 current 变化后重取 snapshot 重连。
   */
  subscribeThread(
    novelId: string,
    threadKey: string,
    options: { sessionId?: string | null } = {},
  ): AssistantSyncSubscription {
    this.assertAlive();
    const sessionHint = options.sessionId ?? null;
    const key = `${novelId}\u0000${threadKey}\u0000${sessionHint ?? ""}`;
    let state = this.threads.get(key);
    if (!state) {
      state = {
        key,
        novelId,
        threadKey,
        sessionIdHint: sessionHint,
        refs: 0,
        stopped: false,
        controller: new AbortController(),
        wait: createLoopWait(),
        failures: 0,
        loopPromise: null,
        connection: "connected",
      };
      this.threads.set(key, state);
    }
    state.refs += 1;
    // 线程订阅默认需要书级 scope/overview 刷新；随订阅一起持有，释放时归还。
    const bookSubscription = this.subscribeBook(novelId);
    this.startThreadLoop(state);
    let stopped = false;
    return {
      stop: () => {
        if (stopped) return;
        stopped = true;
        state!.refs = Math.max(0, state!.refs - 1);
        if (state!.refs === 0) {
          this.flushPendingTransients();
          state!.stopped = true;
          state!.controller.abort();
          state!.wait.wake();
          this.threads.delete(key);
          this.notifyConnection();
        }
        bookSubscription.stop();
      },
    };
  }

  private startThreadLoop(state: ThreadRuntimeState): void {
    if (state.loopPromise || state.stopped) return;
    state.loopPromise = (async () => {
      let snapshotNeeded = true;
      while (!state.stopped) {
        try {
          if (snapshotNeeded) {
            await this.resyncThread(state);
            snapshotNeeded = false;
            state.failures = 0;
            // snapshot 对齐成功（HTTP 可达）后才算重新连上；follow 若随即失败会再次
            // 被 catch 置回 reconnecting。
            this.setThreadConnection(state, "connected");
          }
          const thread = threadOf(
            this.store.getState(),
            state.novelId,
            state.threadKey,
          );
          const pinnedSessionId =
            state.sessionIdHint ?? thread?.currentSessionId ?? null;
          const current = this.store.getState();
          const afterSeq = pinnedSessionId
            ? current.sessions[pinnedSessionId]?.cursor.session_seq ?? 0
            : 0;
          const scopeCursors = threadScopeCursorsFromState(
            current,
            state.novelId,
            state.threadKey,
          );
          const stream = this.transport.followThread(
            state.novelId,
            state.threadKey,
            {
              session_id: pinnedSessionId,
              after_seq: afterSeq,
              scope_cursors: scopeCursors,
              include_transient: true,
            },
            state.controller.signal,
          );
          let needsResync = false;
          try {
          for await (const frame of stream) {
            if (state.stopped) return;
            this.applyFrame(frame);
            if (
              (frame.kind === "session_event" || frame.kind === "scope_event") &&
              frame.type === "interaction.changed"
            ) {
              // interaction.changed 只带元数据（无正文）；3.5 的终稿/原提案来自
              // snapshot。收到后拉一次 snapshot，多窗口也能看到“已按修改记住”的
              // 最终文本。同一线程的并发请求合并。
              this.requestInteractionResync(
                state.novelId,
                state.threadKey,
                state.sessionIdHint,
              );
            }
            state.failures = 0;
            const next = this.store.getState();
            if (next.required) {
              needsResync = true;
              break;
            }
            if (state.sessionIdHint === null) {
              const nextThread = threadOf(next, state.novelId, state.threadKey);
              if ((nextThread?.currentSessionId ?? null) !== pinnedSessionId) {
                needsResync = true;
                break;
              }
            }
            if (frame.kind === "scope_event") {
              // scope 事件往往意味着队列/授权/current 已变：尽快让 overview/scope
              // 数据集对齐（多窗口收敛由书级轮询兜底）。
              this.wakeBook(state.novelId);
            }
          }
          } finally {
            // 断流/停止/异常结束也要交付已收到的流帧，不能让最后几个 chunk 丢在队列里。
            this.flushPendingTransients();
          }
          snapshotNeeded = true;
          if (state.stopped) break;
          if (!needsResync) {
            state.failures += 1;
            // 流断开/异常结束只改连接态，不写任何 run/queue 终态。
            this.setThreadConnection(state, "reconnecting");
          }
          const delay = assistantSyncRetryDelay(
            Math.max(1, state.failures),
            this.retry,
            this.random,
          );
          const outcome = await state.wait.wait(delay, state.controller.signal);
          if (outcome === "aborted" || state.stopped) break;
        } catch (error) {
          if (state.stopped || isAbort(error, state.controller.signal)) return;
          state.failures += 1;
          snapshotNeeded = true;
          this.setThreadConnection(state, "reconnecting");
          this.reportError({ scope: "thread", error });
          const delay = assistantSyncRetryDelay(
            state.failures,
            this.retry,
            this.random,
          );
          const outcome = await state.wait.wait(delay, state.controller.signal);
          if (outcome === "aborted" || state.stopped) break;
        }
      }
    })().finally(() => {
      state.loopPromise = null;
    });
  }

  private scheduleTransient(frame: TransientFrame): void {
    this.pendingTransients.push(frame);
    if (this.transientFlushKind !== null) return;
    const raf =
      typeof globalThis.requestAnimationFrame === "function"
        ? globalThis.requestAnimationFrame.bind(globalThis)
        : null;
    if (raf) {
      this.transientFlushKind = "raf";
      this.transientFlushHandle = raf(() => {
        this.transientFlushKind = null;
        this.transientFlushHandle = null;
        this.flushPendingTransients();
      });
      return;
    }
    this.transientFlushKind = "timer";
    this.transientFlushHandle = globalThis.setTimeout(() => {
      this.transientFlushKind = null;
      this.transientFlushHandle = null;
      this.flushPendingTransients();
    }, 16);
  }

  private cancelTransientFlush(): void {
    if (this.transientFlushKind === "raf" && this.transientFlushHandle !== null) {
      globalThis.cancelAnimationFrame?.(this.transientFlushHandle as number);
    } else if (this.transientFlushKind === "timer" && this.transientFlushHandle !== null) {
      globalThis.clearTimeout(this.transientFlushHandle as ReturnType<typeof setTimeout>);
    }
    this.transientFlushKind = null;
    this.transientFlushHandle = null;
  }

  /** 立即提交排队中的 transient（durable/settlement/run.terminal 之前必须调用）。 */
  private flushPendingTransients(): void {
    if (this.pendingTransients.length === 0) {
      this.cancelTransientFlush();
      return;
    }
    this.cancelTransientFlush();
    const frames = this.pendingTransients;
    this.pendingTransients = [];
    const actions: SyncAction[] = frames.map((frame) => ({
      type: "transient",
      frame,
    }));
    if (this.store.dispatchBatch) {
      this.store.dispatchBatch(actions);
    } else {
      for (const action of actions) this.store.dispatch(action);
    }
  }

  private applyFrame(frame: AssistantSyncFollowFrame): void {
    if (frame.kind === "transient") {
      this.scheduleTransient(frame);
      return;
    }
    // 任何 durable/scope/heartbeat/snapshot_required 之前先把流帧提交，保证
    // settlement 看到完整的已交付前缀，且不让终态排在动画帧之后。
    this.flushPendingTransients();
    switch (frame.kind) {
      case "session_event":
        this.dispatch({ type: "session_event", event: frame });
        // 工具调用前的 assistant 叙述已落成 durable message，但 follow 的
        // assistant.message 事件只在最终答复时发一次；attempt_settled 又清掉
        // 暂态 overlay。等到 tool.step_finished 才补一次 merge snapshot：
        // 工具还在跑的这 10 秒里保持 unmatched live candidate（有正文 + 运行中
        // 工具卡），不会因为过早把 durable message 对上而丢掉 live 过程卡；
        // 工具结束后再补 snapshot，叙述立即转 durable，赶在下一 attempt 前保留。
        if (frame.type === "tool.step_finished") {
          this.requestToolDurableResync(frame.session_id);
        }
        break;
      case "scope_event":
        this.dispatch({ type: "scope_event", event: frame });
        if (frame.type === "account.state_changed") this.notifyAccountCleanup();
        break;
      case "heartbeat":
        this.dispatch({ type: "heartbeat", frame });
        break;
      case "snapshot_required":
        this.dispatch({ type: "snapshot_required", frame });
        break;
      default:
        break; // 未知帧类型：留给未来协议，忽略而不破坏游标。
    }
  }

  /** snapshot 对齐 → 书级 overview/scope 对齐。snapshot_required 时抛可重试错误。 */
  private async resyncThread(state: ThreadRuntimeState): Promise<void> {
    const query = state.sessionIdHint ? { session_id: state.sessionIdHint } : undefined;
    const response: ThreadSnapshotResponse = await this.transport.getThreadSnapshot(
      state.novelId,
      state.threadKey,
      query,
      state.controller.signal,
    );
    this.dispatch({ type: "thread_snapshot", response });
    if (response.snapshot_required || !response.snapshot) {
      throw new SnapshotRequiredRetry();
    }
    try {
      await this.refreshBook(state.novelId);
    } catch (error) {
      if (state.stopped || isAbort(error, state.controller.signal)) throw error;
      this.reportError({ scope: "book", error });
    }
  }

  // ── 命令 ────────────────────────────────────────────────────────────

  async submitInput(request: SubmitInputRequest): Promise<CommandReceipt> {
    this.assertAlive();
    if (!request.text || !request.text.trim()) {
      throw new Error("submit_input 需要非空 text");
    }
    const requestId = request.requestId ?? createSyncRequestId();
    const commandId = request.commandId ?? commandIdForRequest(requestId);
    const payload: JsonObject = {
      novel_id: request.novelId,
      thread_key: request.threadKey,
      ...(request.sessionId ? { session_id: request.sessionId } : {}),
      text: request.text,
      ...(request.snapshot ? { snapshot: request.snapshot } : {}),
      request_id: requestId,
    };
    const receipt = await this.transport.postCommand(
      {
        command_id: commandId,
        request_id: requestId,
        command_type: "submit_input",
        payload,
      },
      request.signal,
    );
    this.applyReceiptAndWake(receipt, request.novelId);
    return receipt;
  }

  /**
   * 停止**具体 runId**（不是线程/输入框）。commandId 由 runId 派生：重复点击、
   * 同 run 网络重试都用同一 id（服务端幂等）；不会顺带取消别的 run。
   */
  async cancelRun(run: string | CancelRunRequest): Promise<CommandReceipt> {
    this.assertAlive();
    const request: CancelRunRequest =
      typeof run === "string" ? { runId: run } : run;
    const runId = request.runId;
    if (!runId) throw new Error("cancel_run 需要 runId");
    const commandId = request.commandId ?? cancelCommandIdForRun(runId);
    const receipt = await this.transport.postCommand(
      {
        command_id: commandId,
        command_type: "cancel_run",
        payload: { run_id: runId },
      },
      request.signal,
    );
    this.applyReceiptAndWake(receipt, receipt.novel_id ?? undefined);
    return receipt;
  }

  /** 原样执行一个已构造好的命令（其它 3.4+ 命令共用入口）；收据写入 store。 */
  async postCommand(
    envelope: AssistantSyncCommandEnvelope,
    signal?: AbortSignal,
  ): Promise<CommandReceipt> {
    this.assertAlive();
    const receipt = await this.transport.postCommand(envelope, signal);
    this.applyReceiptAndWake(receipt, receipt.novel_id ?? undefined);
    return receipt;
  }

  private applyReceiptAndWake(receipt: CommandReceipt, novelId?: string): void {
    this.dispatch({ type: "command_receipt", receipt });
    if (novelId) this.wakeBook(novelId);
  }

  getRequestMapping(
    requestId: string,
    signal?: AbortSignal,
  ): Promise<RequestMappingDocument> {
    return this.transport.getRequestMapping(requestId, signal);
  }

  getCommand(commandId: string, signal?: AbortSignal): Promise<CommandReceipt> {
    return this.transport.getCommand(commandId, signal);
  }

  private dispatch(action: SyncAction): void {
    this.store.dispatch(action);
  }

  /** tool.step_finished 后把已落库的 assistant tool_call 消息 merge 回 store（不重拉整书）。
   *  同一线程串行执行，避免并发 snapshot 旧响应覆盖新响应。 */
  private requestToolDurableResync(sessionId: string | null | undefined): void {
    if (!sessionId) return;
    const session = this.store.getState().sessions[sessionId];
    if (!session || session.readOnly || !session.isCurrent) return;
    const novelId = session.novelId;
    const threadKey = session.threadKey;
    const key = `${novelId}\u0000${threadKey}`;
    const previous = this.toolDurableResync.get(key) ?? Promise.resolve();
    const next = previous
      .catch(() => undefined)
      .then(async () => {
        if (this.disposed) return;
        const response = await this.transport.getThreadSnapshot(
          novelId,
          threadKey,
          { session_id: sessionId },
        );
        if (this.disposed) return;
        this.dispatch({
          type: "thread_snapshot",
          response,
          messageMode: "merge",
        });
        if (response.snapshot_required || !response.snapshot) return;
        this.wakeThreads(novelId, threadKey);
      })
      .catch(() => {
        /* 工具前叙述的补取失败：run 结束的 snapshot/重连仍会收敛；不打断 follow */
      });
    this.toolDurableResync.set(key, next);
    void next.finally(() => {
      if (this.toolDurableResync.get(key) === next) {
        this.toolDurableResync.delete(key);
      }
    });
  }

  /** 合并同一线程的 interaction.changed → snapshot 重取（终稿/原提案只在 snapshot 里）。 */
  private requestInteractionResync(
    novelId: string,
    threadKey: string,
    sessionIdHint: string | null,
  ): void {
    const key = `${novelId}\u0000${threadKey}\u0000${sessionIdHint ?? ""}`;
    if (this.interactionResyncInFlight.has(key)) return;
    this.interactionResyncInFlight.add(key);
    void this.refreshThread(novelId, threadKey, {
      sessionId: sessionIdHint ?? undefined,
    })
      .catch(() => {
        /* 合并刷新失败：等待 follow 重连/后续 snapshot 收敛 */
      })
      .finally(() => {
        this.interactionResyncInFlight.delete(key);
      });
  }

  /** dataset 路径消费到 interaction.changed 时，对已订阅线程批量补 snapshot。 */
  private requestInteractionResyncForNovel(novelId: string): void {
    for (const thread of [...this.threads.values()]) {
      if (thread.novelId !== novelId || thread.stopped) continue;
      this.requestInteractionResync(thread.novelId, thread.threadKey, thread.sessionIdHint);
    }
  }

  /** 账号 scope 事件也可能由 v2 follow/dataset 送到：通知账号清理页重查状态。 */
  private notifyAccountCleanup(): void {
    try {
      if (typeof window !== "undefined" && typeof window.dispatchEvent === "function") {
        window.dispatchEvent(new Event("account-cleanup-refresh"));
      }
    } catch {
      /* 无 DOM 环境忽略 */
    }
  }

  private assertAlive(): void {
    if (this.disposed) throw new Error("AssistantSyncManager 已释放");
  }

  /** 释放全部循环（登出/账号切换/测试隔离）；仅断订阅，不发取消命令。 */
  dispose(): void {
    if (this.disposed) return;
    this.disposed = true;
    this.pendingTransients = [];
    this.cancelTransientFlush();
    for (const state of this.threads.values()) {
      state.stopped = true;
      state.controller.abort();
      state.wait.wake();
    }
    for (const state of this.books.values()) {
      state.stopped = true;
      state.controller.abort();
      state.wait.wake();
    }
    this.threads.clear();
    this.books.clear();
  }
}

export function createAssistantSyncManager(
  options?: AssistantSyncManagerOptions,
): AssistantSyncManager {
  return new AssistantSyncManager(options);
}

// ── 模块级 runtime registry（跨 Aui2Dock 重挂/切页保留 store 与游标） ─────

export interface AssistantSyncRuntime {
  novelId: string;
  store: AssistantSyncStore;
  manager: AssistantSyncManager;
}

const runtimeRegistry = new Map<string, AssistantSyncRuntime>();

/**
 * 取（或创建）一本书的 runtime。store 与游标挂在模块级，Aui2Dock 卸载/切页
 * 不丢本地状态；重挂后 subscribeBook 会重新拉 overview 恢复后台 run 摘要。
 * 账号切换/登出应调用 resetAssistantSyncRuntimes()（3.9 接入）。
 */
export function getAssistantSyncRuntime(
  novelId: string,
  options: AssistantSyncManagerOptions = {},
): AssistantSyncRuntime {
  const existing = runtimeRegistry.get(novelId);
  if (existing) return existing;
  const manager = new AssistantSyncManager(options);
  const runtime: AssistantSyncRuntime = { novelId, store: manager.store, manager };
  runtimeRegistry.set(novelId, runtime);
  return runtime;
}

/** 只读取已存在的 runtime（测试/诊断用）。 */
export function peekAssistantSyncRuntime(
  novelId: string,
): AssistantSyncRuntime | null {
  return runtimeRegistry.get(novelId) ?? null;
}

/** 释放并清空全部 runtime（登出/换号/测试隔离）。 */
export function resetAssistantSyncRuntimes(): void {
  for (const runtime of runtimeRegistry.values()) runtime.manager.dispose();
  runtimeRegistry.clear();
}
