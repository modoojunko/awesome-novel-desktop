/**
 * c-agent-client-sync 3.1：AssistantSync 的 React 使用入口。
 *
 * 只负责「持有/订阅纯 store + 把 action 包成方法 + ChatAnywhere 消息桥」：
 * - 不 fetch、不读网络、不创建订阅管理器（3.2 的 Aui2Dock 重写再决定怎么注入）。
 * - store 是唯一 source of truth；hook 不在 React ref 里镜像业务状态。
 * - snapshot 由外部取好传进来（applyThreadSnapshot），transient overlay 也是显式
 *   applyTransientFrame——没有隐式副作用。
 */

import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import type {
  CommandReceipt,
  HeartbeatFrame,
  ScopeEventEnvelope,
  ScopeEventsPage,
  SessionEventEnvelope,
  SessionEventsPage,
  SnapshotRequiredFrame,
  BookOverviewResponse,
  BookScopeDataset,
  ThreadHistoryResponse,
  ThreadSnapshotResponse,
  TransientFrame,
} from "./protocol";
import {
  createAssistantSyncStore,
  createEmptySyncState,
  type AssistantSyncState,
  type AssistantSyncStore,
  type SyncAction,
  type SyncTransition,
} from "./reducer";
import {
  applyChatMessageDiff,
  diffChatSessionViews,
  type ChatMessageDiff,
  type ChatMessageSink,
} from "./chatAdapter";
import {
  chatSessionRemountKey,
  createChatSessionViewSelector,
  type ChatSessionView,
  type ChatSessionViewSelector,
  type ChatViewOptions,
} from "./conversationAssembler";

// ── store 容器 hook ─────────────────────────────────────────────────────

export interface AssistantSyncActions {
  dispatch(action: SyncAction): SyncTransition;
  applyThreadSnapshot(
    response: ThreadSnapshotResponse,
    messageMode?: "replace" | "merge",
  ): SyncTransition;
  applyBookOverview(response: BookOverviewResponse): SyncTransition;
  applyThreadHistory(
    novelId: string,
    threadKey: string,
    response: ThreadHistoryResponse,
    append?: boolean,
  ): SyncTransition;
  applySessionEvent(event: SessionEventEnvelope): SyncTransition;
  applyScopeEvent(event: ScopeEventEnvelope): SyncTransition;
  applySessionEventsPage(page: SessionEventsPage): SyncTransition;
  applyScopeEventsPage(page: ScopeEventsPage): SyncTransition;
  applyBookScopeDataset(dataset: BookScopeDataset): SyncTransition;
  applyTransientFrame(frame: TransientFrame): SyncTransition;
  applyHeartbeatFrame(frame: HeartbeatFrame): SyncTransition;
  applySnapshotRequiredFrame(frame: SnapshotRequiredFrame): SyncTransition;
  applyCommandReceipt(receipt: CommandReceipt): SyncTransition;
  clearRequired(): SyncTransition;
}

/**
 * 把纯 store.dispatch 包装成具名 action（无 React 依赖，订阅管理器 / 测试也可用）。
 * 所有方法都只是同步 dispatch，不包含 fetch、重试或命令语义。
 */
export function createAssistantSyncActions(
  store: AssistantSyncStore,
): AssistantSyncActions {
  const dispatch = (action: SyncAction): SyncTransition => store.dispatch(action);
  return {
    dispatch,
    applyThreadSnapshot(response, messageMode) {
      return dispatch({
        type: "thread_snapshot",
        response,
        ...(messageMode ? { messageMode } : {}),
      });
    },
    applyBookOverview(response) {
      return dispatch({ type: "book_overview", response });
    },
    applyThreadHistory(novelId, threadKey, response, append) {
      return dispatch({
        type: "thread_history",
        novelId,
        threadKey,
        response,
        ...(append ? { append: true } : {}),
      });
    },
    applySessionEvent(event) {
      return dispatch({ type: "session_event", event });
    },
    applyScopeEvent(event) {
      return dispatch({ type: "scope_event", event });
    },
    applySessionEventsPage(page) {
      return dispatch({ type: "session_events_page", page });
    },
    applyScopeEventsPage(page) {
      return dispatch({ type: "scope_events_page", page });
    },
    applyBookScopeDataset(dataset) {
      return dispatch({ type: "book_scope_dataset", dataset });
    },
    applyTransientFrame(frame) {
      return dispatch({ type: "transient", frame });
    },
    applyHeartbeatFrame(frame) {
      return dispatch({ type: "heartbeat", frame });
    },
    applySnapshotRequiredFrame(frame) {
      return dispatch({ type: "snapshot_required", frame });
    },
    applyCommandReceipt(receipt) {
      return dispatch({ type: "command_receipt", receipt });
    },
    clearRequired() {
      return dispatch({ type: "clear_required" });
    },
  };
}

export interface UseAssistantSyncStoreOptions {
  /** 外部持有（例如 3.2 订阅管理器）的 store；不传则 hook 内部 lazy 创建。 */
  store?: AssistantSyncStore;
  /** 仅在内部创建 store 时作为初始 state（可用 createSyncStateFromThreadSnapshot）。 */
  initialState?: AssistantSyncState;
}

export type UseAssistantSyncStoreInput =
  | AssistantSyncStore
  | UseAssistantSyncStoreOptions
  | undefined;

function isAssistantSyncStore(
  value: UseAssistantSyncStoreInput,
): value is AssistantSyncStore {
  return (
    Boolean(value) &&
    typeof (value as AssistantSyncStore).getState === "function" &&
    typeof (value as AssistantSyncStore).dispatch === "function" &&
    typeof (value as AssistantSyncStore).subscribe === "function"
  );
}

export interface UseAssistantSyncStoreResult {
  store: AssistantSyncStore;
  state: AssistantSyncState;
  actions: AssistantSyncActions;
  dispatch: AssistantSyncActions["dispatch"];
}

/**
 * 订阅整个 AssistantSyncState（含 thread/queue/grants/scope）。
 * 只要纯 store 变化就重渲染；需要按会话裁剪渲染面时配合 useAssistantSyncSession。
 */
export function useAssistantSyncStore(
  input?: UseAssistantSyncStoreInput,
): UseAssistantSyncStoreResult {
  const options: UseAssistantSyncStoreOptions = isAssistantSyncStore(input)
    ? { store: input }
    : input ?? {};
  const fallbackRef = useRef<AssistantSyncStore | null>(null);
  if (!options.store && fallbackRef.current === null) {
    fallbackRef.current = createAssistantSyncStore(
      options.initialState ?? createEmptySyncState(),
    );
  }
  const store = options.store ?? fallbackRef.current!;
  const state = useSyncExternalStore(store.subscribe, store.getState, store.getState);
  const actions = useMemo(() => createAssistantSyncActions(store), [store]);
  return { store, state, actions, dispatch: actions.dispatch };
}

/**
 * 细粒度订阅：只在本 selector 选中值变化时重渲染。
 * 同 state 引用直接命中缓存；next 与上次 selected 按 isEqual 相同则继续返回旧引用。
 * 用于高频 transient 更新时隔离 Aui2Dock 的控制态/历史消息订阅。
 */
export function useAssistantSyncSelector<T>(
  store: AssistantSyncStore,
  selector: (state: AssistantSyncState) => T,
  isEqual: (a: T, b: T) => boolean = Object.is,
): T {
  const selectorRef = useRef(selector);
  selectorRef.current = selector;
  const equalRef = useRef(isEqual);
  equalRef.current = isEqual;
  const cacheRef = useRef<{
    store: AssistantSyncStore;
    state: AssistantSyncState;
    selector: (state: AssistantSyncState) => T;
    isEqual: (a: T, b: T) => boolean;
    selected: T;
  } | null>(null);
  const getSnapshot = useCallback(() => {
    const state = store.getState();
    const cache = cacheRef.current;
    const selector = selectorRef.current;
    const isEqual = equalRef.current;
    if (
      cache &&
      cache.store === store &&
      cache.state === state &&
      cache.selector === selector &&
      cache.isEqual === isEqual
    ) {
      return cache.selected;
    }
    const next = selector(state);
    if (cache && cache.store === store && isEqual(cache.selected, next)) {
      cacheRef.current = { store, state, selector, isEqual, selected: cache.selected };
      return cache.selected;
    }
    cacheRef.current = { store, state, selector, isEqual, selected: next };
    return next;
  }, [store]);
  return useSyncExternalStore(store.subscribe, getSnapshot, getSnapshot);
}

/** Aui2Dock 等宿主只需要控制态，不订阅消息正文；避免每个流式帧整组件重渲染。 */
export interface ChatSessionControlView {
  sessionId: string | null;
  remountKey: string;
  hasSession: boolean;
  readOnly: boolean;
  isCurrent: boolean;
  streaming: boolean;
  run: ChatSessionView["run"];
  contextCapacity: ChatSessionView["contextCapacity"];
}

export function selectChatSessionControlView(
  state: AssistantSyncState,
  sessionId: string | null,
): ChatSessionControlView {
  const session = sessionId ? state.sessions[sessionId] : undefined;
  const run = session?.run ?? null;
  return {
    sessionId,
    remountKey: chatSessionRemountKey(sessionId),
    hasSession: Boolean(session),
    readOnly: !session || session.readOnly || session.isCurrent === false,
    isCurrent: Boolean(session?.isCurrent),
    streaming: Boolean(run),
    run,
    contextCapacity: session?.contextCapacity ?? null,
  };
}

function sameChatSessionControlView(
  a: ChatSessionControlView,
  b: ChatSessionControlView,
): boolean {
  return (
    a.sessionId === b.sessionId &&
    a.remountKey === b.remountKey &&
    a.hasSession === b.hasSession &&
    a.readOnly === b.readOnly &&
    a.isCurrent === b.isCurrent &&
    a.streaming === b.streaming &&
    a.run === b.run &&
    a.contextCapacity === b.contextCapacity
  );
}

export function useAssistantSyncControlView(
  store: AssistantSyncStore,
  sessionId: string | null,
): ChatSessionControlView {
  return useAssistantSyncSelector(
    store,
    (state) => selectChatSessionControlView(state, sessionId),
    sameChatSessionControlView,
  );
}

// ── 会话视图 hook ───────────────────────────────────────────────────────

export interface UseAssistantSyncSessionResult {
  view: ChatSessionView;
  messages: ChatSessionView["messages"];
  session: AssistantSyncState["sessions"][string] | null;
  remountKey: string;
}

/**
 * 只订阅一个 session 的渲染视图：view 只在相关 state 变化时换引用；
 * 其他 session/scope 的 state 更新返回同一个 view（不重建 ChatAnywhere 消息）。
 * 卡片/消息里包含全部 snapshot + event 归一化后的审批/交互/产物/计划。
 */
export function useAssistantSyncSession(
  store: AssistantSyncStore,
  sessionId: string | null,
  options: ChatViewOptions = {},
): UseAssistantSyncSessionResult {
  const selectorRef = useRef<ChatSessionViewSelector | null>(null);
  if (!selectorRef.current) selectorRef.current = createChatSessionViewSelector();
  const selector = selectorRef.current;
  const sessionIdRef = useRef(sessionId);
  sessionIdRef.current = sessionId;
  const optionsRef = useRef(options);
  optionsRef.current = options;

  const getSnapshot = useCallback(
    () =>
      selector.select(
        store.getState(),
        sessionIdRef.current,
        optionsRef.current,
      ),
    [selector, store],
  );
  const view = useSyncExternalStore(store.subscribe, getSnapshot, getSnapshot);
  const session = sessionId ? store.getState().sessions[sessionId] ?? null : null;
  return {
    view,
    messages: view.messages,
    session,
    remountKey: view.remountKey,
  };
}

// ── ChatAnywhere 消息桥 ─────────────────────────────────────────────────

export interface ChatMessageSinkRef {
  current: ChatMessageSink | null;
}

const SINK_RETRY_MS = 16;
const SINK_MAX_RETRIES = 120;

/**
 * 把 view.messages 用最小 diff 写进 ChatAnywhere ref（或任何同形状 sink）。
 * - 同一个 sessionId 内：只 update/remove 变化的消息，未变化对象的引用保持不变；
 * - `view.sessionId` 切换：整体重置；消费方还可以给 <ChatAnywhere key={view.remountKey}>
 *   让 ChatAnywhere 真正重挂（key 只在 sessionId 变化时变）。
 * - ref 在首帧 commit 后才可用时做有限次重试（与旧 dock 的 ref 就绪竞速同款）。
 * 不读取 ChatAnywhere 内部消息当业务事实，仅把它当渲染 sink。
 */
export function useChatMessageBridge(
  sinkRef: ChatMessageSinkRef,
  view: ChatSessionView,
  /** false=不接管 sink（旧 ChatAnywhere 路径或 v2 显式回退关闭）；重新启用时整表重放。 */
  enabled = true,
): void {
  const appliedRef = useRef<ChatSessionView | null>(null);
  const appliedSinkRef = useRef<ChatMessageSink | null>(null);
  const [retry, setRetry] = useState(0);

  useEffect(() => {
    if (!enabled) {
      // 交还 sink：清掉 diff 基线，重新启用时从当前 view 整体重放（不误用旧消息）。
      appliedRef.current = null;
      appliedSinkRef.current = null;
      return;
    }
    const sink = sinkRef.current;
    if (!sink) {
      if (retry >= SINK_MAX_RETRIES) return;
      const timer = window.setTimeout(() => setRetry((n) => n + 1), SINK_RETRY_MS);
      return () => window.clearTimeout(timer);
    }

    if (appliedSinkRef.current !== sink) {
      const fresh = diffChatSessionViews(null, view);
      applyChatMessageDiff(sink, fresh, view.messages);
      appliedSinkRef.current = sink;
      appliedRef.current = view;
      return;
    }

    const diff: ChatMessageDiff = diffChatSessionViews(appliedRef.current, view);
    if (
      diff.reset ||
      diff.orderChanged ||
      diff.added.length > 0 ||
      diff.updated.length > 0 ||
      diff.removed.length > 0
    ) {
      applyChatMessageDiff(sink, diff, view.messages);
    }
    appliedRef.current = view;
  }, [enabled, view, sinkRef, retry]);
}
