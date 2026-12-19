/**
 * c-agent-client-sync 3.2：Aui2Dock 可用的新 sync runtime React 入口。
 *
 * 组合「模块级 runtime registry + 订阅管理器 + 3.1 store hook」：
 * - enabled 时订阅书级 overview/scope（多路复用）与当前线程 follow；
 * - 组件卸载只释放本组件的订阅：**不发取消命令**，store/游标仍在 registry；
 * - 重挂/切页签后重新订阅会先取 overview/snapshot，后台线程 run 摘要恢复；
 * - 暴露 submitInput / cancelRun（按 runId）：供 Aui2Dock（或后续 3.3+ UI）接入；
 * - backgroundThreads 是从 store 的 thread 摘要派生的只读列表。
 */

import { useCallback, useEffect, useMemo, useRef } from "react";
import { useSyncExternalStore } from "react";
import {
  backgroundThreadSummaries,
  getAssistantSyncRuntime,
  type AssistantSyncConnectionState,
  type AssistantSyncManagerOptions,
  type AssistantSyncRuntime,
  type OverviewThreadSummary,
} from "./assistantSyncManager";
import type { AssistantSyncCommandEnvelope } from "./assistantSyncTransport";
import type {
  AgentRun,
  CommandReceipt,
  JsonObject,
  ThreadHistoryResponse,
} from "./protocol";
import {
  createAssistantSyncStore,
  type AssistantSyncState,
  type AssistantSyncStore,
  type ThreadSyncState,
} from "./reducer";
import { useAssistantSyncSelector } from "./useAssistantSync";

export interface UseAssistantSyncRuntimeOptions {
  novelId: string;
  threadKey?: string | null;
  /** 显式跟某个会话（例如只读历史）；省略=跟随线程 current。 */
  sessionId?: string | null;
  enabled?: boolean;
  /** 测试/外部注入；不传从模块级 registry 取。 */
  runtime?: AssistantSyncRuntime | null;
  /** registry 首次创建 manager 时使用（测试注入 fake transport）。 */
  managerOptions?: AssistantSyncManagerOptions;
  /** 高频宿主不需要整份 state 订阅时传 false，用 selector 单独订阅所需切片。 */
  subscribeState?: boolean;
}

export interface RuntimeSyncSubmitInput {
  text: string;
  snapshot?: JsonObject;
  requestId?: string;
  sessionId?: string | null;
}

export interface UseAssistantSyncRuntimeResult {
  enabled: boolean;
  runtime: AssistantSyncRuntime | null;
  store: AssistantSyncStore;
  state: AssistantSyncState;
  thread: ThreadSyncState | null;
  activeRun: AgentRun | null;
  backgroundThreads: OverviewThreadSummary[];
  submitInput(input: RuntimeSyncSubmitInput): Promise<CommandReceipt>;
  cancelRun(runId?: string | null): Promise<CommandReceipt | null>;
  refreshBook(): Promise<void>;
  /** 队列等通用命令入口（3.3）：command_id 由调用方/纯帮助函数稳定派生。 */
  postCommand(command: AssistantSyncCommandEnvelope): Promise<CommandReceipt | null>;
  /** 主动刷新线程 snapshot + overview；sessionId 可覆盖当前渲染的 pinned 会话。
   * messageMode=merge 仅补变化/新增消息，保留历史 message 引用（提交回执后快照用）。 */
  refreshThread(
    sessionId?: string | null,
    options?: { messageMode?: "replace" | "merge" },
  ): Promise<void>;
  /** 3.7：线程历史会话分页（manager 收到后写 store）。 */
  loadThreadHistory(limit?: number, offset?: number): Promise<ThreadHistoryResponse>;
  /** 当前线程 follow 连接态；reconnecting 时只显示重连中，不代表 run 终态。 */
  connection: AssistantSyncConnectionState;
}

export function useAssistantSyncRuntime(
  options: UseAssistantSyncRuntimeOptions,
): UseAssistantSyncRuntimeResult {
  const enabled = options.enabled ?? true;
  const { novelId, threadKey } = options;

  const runtime = useMemo(() => {
    if (!enabled || !novelId) return null;
    if (options.runtime !== undefined) return options.runtime;
    return getAssistantSyncRuntime(novelId, options.managerOptions);
  }, [enabled, novelId, options.runtime, options.managerOptions]);

  // disabled 时也调用 hook（规则要求无条件）：用内部 fallback store 的空状态。
  const fallbackRef = useRef<AssistantSyncStore | null>(null);
  if (fallbackRef.current === null) fallbackRef.current = createAssistantSyncStore();
  const store = runtime?.store ?? fallbackRef.current;
  const noopSubscribe = useCallback(() => () => undefined, []);
  const state = useSyncExternalStore(
    options.subscribeState === false ? noopSubscribe : store.subscribe,
    store.getState,
    store.getState,
  );
  // threads 只在队列/overview/snapshot 变更时换引用；transient thinking/tool 帧不触发。
  const threads = useAssistantSyncSelector(store, (current) => current.threads);

  const connectionSubscribe = useCallback(
    (onChange: () => void) =>
      runtime ? runtime.manager.subscribeConnection(onChange) : () => undefined,
    [runtime],
  );
  const connectionSnapshot = useCallback(
    (): AssistantSyncConnectionState =>
      runtime && threadKey
        ? runtime.manager.getThreadConnection(novelId, threadKey)
        : "connected",
    [runtime, novelId, threadKey],
  );
  const connection = useSyncExternalStore(
    connectionSubscribe,
    connectionSnapshot,
    connectionSnapshot,
  );

  const sessionId = options.sessionId ?? null;

  useEffect(() => {
    if (!enabled || !runtime || !novelId) return;
    const subscriptions = [runtime.manager.subscribeBook(novelId)];
    if (threadKey) {
      subscriptions.push(
        runtime.manager.subscribeThread(novelId, threadKey, {
          sessionId,
        }),
      );
    }
    return () => {
      // 逆序释放；只断只读订阅，不发任何取消/停止命令，也不 dispose runtime。
      for (let index = subscriptions.length - 1; index >= 0; index -= 1) {
        subscriptions[index]!.stop();
      }
    };
  }, [enabled, runtime, novelId, threadKey, sessionId]);

  const thread = useMemo(() => {
    if (!threadKey) return null;
    for (const candidate of Object.values(threads)) {
      if (candidate.novelId === novelId && candidate.threadKey === threadKey) {
        return candidate;
      }
    }
    return null;
  }, [threads, novelId, threadKey]);

  const backgroundThreads = useMemo(
    () =>
      backgroundThreadSummaries(
        { threads } as AssistantSyncState,
        novelId,
        threadKey ?? null,
      ),
    [threads, novelId, threadKey],
  );

  const submitInput = useCallback(
    async (input: RuntimeSyncSubmitInput): Promise<CommandReceipt> => {
      if (!runtime) throw new Error("助手同步 runtime 尚未启用");
      if (!threadKey) throw new Error("submitInput 需要 threadKey");
      return runtime.manager.submitInput({
        novelId,
        threadKey,
        sessionId: input.sessionId ?? sessionId ?? thread?.currentSessionId ?? null,
        text: input.text,
        snapshot: input.snapshot,
        requestId: input.requestId,
      });
    },
    [runtime, novelId, threadKey, sessionId, thread?.currentSessionId],
  );

  const cancelRun = useCallback(
    async (runId?: string | null): Promise<CommandReceipt | null> => {
      if (!runtime) return null;
      const target =
        runId ?? thread?.activeRun?.id ?? thread?.queue.activeRunId ?? null;
      if (!target) return null;
      return runtime.manager.cancelRun(target);
    },
    [runtime, thread],
  );

  const refreshBook = useCallback(async (): Promise<void> => {
    if (!runtime) return;
    await runtime.manager.refreshBook(novelId);
  }, [runtime, novelId]);

  const postCommand = useCallback(
    async (command: AssistantSyncCommandEnvelope): Promise<CommandReceipt | null> =>
      runtime ? runtime.manager.postCommand(command) : null,
    [runtime],
  );

  const refreshThread = useCallback(
    async (
      overrideSessionId?: string | null,
      options?: { messageMode?: "replace" | "merge" },
    ): Promise<void> => {
      if (!runtime || !threadKey) return;
      const target =
        overrideSessionId !== undefined ? overrideSessionId : sessionId ?? undefined;
      await runtime.manager.refreshThread(novelId, threadKey, {
        sessionId: target ?? undefined,
        ...(options?.messageMode ? { messageMode: options.messageMode } : {}),
      });
    },
    [runtime, novelId, threadKey, sessionId],
  );

  const loadThreadHistory = useCallback(
    async (limit = 20, offset = 0): Promise<ThreadHistoryResponse> => {
      if (!runtime || !threadKey) {
        throw new Error("助手同步 runtime 尚未启用");
      }
      return runtime.manager.loadThreadHistory(novelId, threadKey, {
        limit,
        offset,
      });
    },
    [runtime, novelId, threadKey],
  );

  return {
    enabled: Boolean(runtime),
    runtime,
    store,
    state,
    thread,
    activeRun: thread?.activeRun ?? null,
    backgroundThreads,
    submitInput,
    cancelRun,
    refreshBook,
    postCommand,
    refreshThread,
    loadThreadHistory,
    connection,
  };
}
