/**
 * c-agent-client-sync 3.1：按会话归一化的同步 store + 单一纯 reducer。
 *
 * 这一层不依赖 React，也不持有任何模块级可变状态：使用方（后续订阅管理器 /
 * hook）把当前 `AssistantSyncState` 与一个 `SyncAction` 交给 `syncReducer`，
 * 拿到 `{ state, required }` 后自行持久化/渲染。live、replay、gap repair 全部
 * 走同一个 reducer 与同一套事件映射。
 *
 * 归一化原则：
 * - session 拥有 messages / run / active attempt / artifacts / plan / context /
 *   session cursor；approved/记忆交互按 id 归一化（同一 id 只有一份，session
 *   snapshot 与 book overview 都写同一张表）。
 * - thread 拥有队列（四态 queue_state/queue_reason + items）与
 *   current_session_id；线程级队列绝不按 session 复制。
 * - book 拥有 grants / memory 变更标记 / 维护 fence；user 拥有画像暂停、账号
 *   状态；每个 scope 各自保存 scope 游标。
 * - 暂态帧单独放在 `transient` 槽位，永远不改 durable messages / 游标。
 *
 * 顺序与缺口：
 * - seq <= 已消费游标 → 重复，忽略（返回原 state 引用）。
 * - seq === 游标 + 1 → 应用，并继续排空之前缓冲的连续事件（乱序不丢段）。
 * - seq > 游标 + 1 → 先放进 pending 缓冲（不应用、不推进游标）。
 * - 页面边界 / 水位证明中间序号缺失（page.next_after_seq 追不上、
 *   page.after_seq 已经越过本地游标、snapshot_required 帧、heartbeat 水位与
 *   缓冲共同证明 hole）→ `required` 置为 snapshot/overview 重取，state 不再
 *   接受后续事件，直到成功载入 snapshot/overview（或显式 clear）。
 * - `global_id` 不参与任何游标判断。
 *
 * snapshot / overview 是事务边界：成功载入后游标取服务端给的版本；更旧的
 * snapshot/overview 不会把本地游标或状态回退（cursor merge / 旧响应忽略）。
 */

import type {
  AccountCleanupStatus,
  AccountState,
  AgentApproval,
  AgentArtifact,
  AgentAttempt,
  AgentInteraction,
  AgentMessage,
  AgentRun,
  AgentSessionSummary,
  ApprovalEventPayload,
  ApprovalStatus,
  AssistantAttemptPayload,
  AssistantMessageEventPayload,
  AssistantPlanEventPayload,
  AssistantTextEventPayload,
  BookGrants,
  BookOverview,
  BookOverviewResponse,
  BookScopeDataset,
  CommandReceipt,
  ContextCapacity,
  FenceChangedPayload,
  GrantsChangedPayload,
  HeartbeatFrame,
  InteractionChangedPayload,
  InteractionStatus,
  JsonObject,
  JsonValue,
  MessagesPage,
  OverviewThread,
  PageMeta,
  PlanDocument,
  QueueCounts,
  QueueItem,
  QueueItemStatus,
  QueueReason,
  QueueState,
  RunEventPayload,
  RunStatus,
  ScopeCursor,
  ScopeEventEnvelope,
  ScopeEventsPage,
  ScopeType,
  SessionCursor,
  SessionEventEnvelope,
  SessionEventsPage,
  SnapshotRequiredFrame,
  TerminalRunStatus,
  ThreadCurrentSessionChangedPayload,
  ThreadQueueChangedPayload,
  ThreadQueueSnapshot,
  ThreadQueueStateChangedPayload,
  ThreadHistoryResponse,
  ThreadHistorySession,
  ThreadQueueSummary,
  ThreadSnapshot,
  ThreadSnapshotResponse,
  TransientFrame,
  UserQuestion,
  AccountStateChangedPayload,
  ProfilePausedChangedPayload,
  WriteEffectEventPayload,
  WriteEffectUndoneEventPayload,
} from "./protocol";
import type { ProcessItem } from "./conversationTimeline";
import {
  ACCOUNT_CLEANUP_STATUSES,
  ACTIVE_RUN_STATUSES,
  APPROVAL_STATUSES,
  INTERACTION_STATUSES,
  PLAN_SNAPSHOT_ARTIFACT_KIND,
  QUEUE_REASONS,
  QUEUE_STATES,
  TERMINAL_RUN_STATUSES,
  isTransientSessionEventType,
} from "./protocol";
import { approvalReceiptPatch } from "./assistantSyncApproval";
import {
  authReceiptPatch,
  isLegacyAllowAllTier,
  normalizePolicyTier,
} from "./assistantSyncAuth";

// ── state 形状 ────────────────────────────────────────────────────────

export interface UserSyncState {
  id: string;
  scopeCursor: ScopeCursor;
  pendingScopeEvents: Record<number, ScopeEventEnvelope>;
  profilePaused: boolean;
  profilePausedConfigured: boolean;
  /** 最近一次 `user.profile_cleared` 的时间（用于上层决定是否刷新画像）。 */
  profileClearedAt: string | null;
  accountState: AccountState | null;
  activeFence: MaintenanceFenceState | null;
  maintenanceGeneration: number;
}

export interface BookSyncState {
  id: string;
  userId: string | null;
  scopeCursor: ScopeCursor;
  pendingScopeEvents: Record<number, ScopeEventEnvelope>;
  grants: BookGrants;
  memoryChangedAt: string | null;
  memoryChangedSeq: number | null;
  activeFence: MaintenanceFenceState | null;
  maintenanceGeneration: number;
}

export type MaintenanceFenceState = {
  id: string;
  scopeType: string;
  scopeId: string;
  kind: string;
  generation: number;
  status: string;
  startedAt: string | null;
  finishedAt: string | null;
  owner: string | null;
};

/** overview 的队列摘要没有 items；items 永远只在 thread 上保存一份。 */
export interface ThreadQueueState {
  state: QueueState;
  reason: QueueReason | null;
  pendingCount: number;
  counts: QueueCounts;
  activeRunId: string | null;
  nextPosition: number;
  queueLimit?: number;
  userLimit?: number;
  bookLimit?: number;
  runTokenBudget?: number;
  runCostBudget?: number | null;
  maintenanceGeneration?: number;
  items: StoredQueueItem[];
}

/** `payloadLoaded=false`：该条来自 scope 事件（只带元数据），提交快照仍需
 * snapshot 补齐。 */
export interface StoredQueueItem extends QueueItem {
  payloadLoaded: boolean;
}

export interface ThreadHistoryState {
  sessions: AgentSessionSummary[];
  page: PageMeta;
  loaded: boolean;
}

export interface ThreadSyncState {
  scopeId: string;
  novelId: string;
  userId: string | null;
  threadKey: string;
  scopeCursor: ScopeCursor;
  pendingScopeEvents: Record<number, ScopeEventEnvelope>;
  currentSessionId: string | null;
  currentSession: AgentSessionSummary | null;
  queue: ThreadQueueState;
  activeRun: AgentRun | null;
  modelOverride: string | null;
  thinkingOverride: unknown;
  pendingApprovalCount: number | null;
  pendingInteractionCount: number | null;
  updatedAt: string | null;
  queueUpdatedAt: string | null;
  history: ThreadHistoryState;
  hasSnapshot: boolean;
  hasOverview: boolean;
  overviewGeneratedAt: string | null;
}

export interface SessionPlanState {
  plan: PlanDocument;
  artifactId: string | null;
  runId: string | null;
  messageId: string | null;
  status: string | null;
  createdAt: string | null;
}

export interface LastTerminalState {
  runId: string | null;
  status: TerminalRunStatus;
  statusReason: string | null;
  endedAt: string | null;
  inboxId: string | null;
  budget: JsonObject | null;
}

export interface SessionPolicyGateState {
  id: string;
  seq: number | null;
  outcome: string;
  refusal: string;
  tool: string | null;
  feature: string | null;
  missingFeatures: string[];
  tierRequired: string | null;
  effect: string | null;
  approval: string | null;
  approvalId: string | null;
  humanOnly: boolean;
  policyReason: string | null;
  createdAt: string | null;
}

/** c-agent-client-sync 4.4：服务端写 effect（撤销依据）在 store 的权威投影。 */
export interface WriteEffectState {
  id: string;
  novelId: string;
  sessionId: string;
  runId: string | null;
  toolCallId: string | null;
  entityType: string;
  entityId: string;
  fieldPath: string;
  before: JsonValue;
  after: JsonValue;
  versionBefore: number | null;
  versionAfter: number | null;
  undoable: boolean;
  receiptMessageId: string | null;
  /** 服务端 timeline_anchor（普通写=回执消息，adopt=产物所属消息）。 */
  anchorMessageId?: string | null;
  anchorOrderKey?: string | null;
  createdAt: string | null;
  undoneAt: string | null;
  undoReceiptMessageId: string | null;
}

export interface SessionSyncState {
  id: string;
  novelId: string;
  threadKey: string;
  threadScopeId: string;
  userId: string;
  summary: AgentSessionSummary | null;
  isCurrent: boolean;
  readOnly: boolean;
  cursor: SessionCursor;
  pendingEvents: Record<number, SessionEventEnvelope>;
  messages: AgentMessage[];
  messagesPage: MessagesPage;
  /** 当前活跃 run（snapshot.active_run 的语义；终态后为 null）。 */
  run: AgentRun | null;
  /** 当前（最新）attempt；run 终态后为 null。 */
  attempt: AgentAttempt | null;
  artifacts: AgentArtifact[];
  artifactsPage: PageMeta;
  approvalsPage: PageMeta;
  interactionsPage: PageMeta;
  plan: SessionPlanState | null;
  contextCapacity: ContextCapacity | null;
  /**
   * 仅 live 事件可得的终态通知（不在 snapshot 里）；重新载入 snapshot 时清空。
   * UI 的终态文案仍只应来自服务端 run.terminal 事件或 durable message 状态。
   */
  lastTerminal: LastTerminalState | null;
  /** 无 attempt 归属的 durable assistant.text 累积（旧/边界事件兜底）。 */
  durableText: string;
  /** 3.2 policy gate 事件（升级/硬地板/策略拒绝卡；approval 卡仍以 approvals 为准）。 */
  policyGates: SessionPolicyGateState[];
}

export interface TransientTextSegment {
  offset: number;
  text: string;
  seq: number;
  updatedAt: string;
}

/** 一次 run 内实时累积的暂态过程节点（跨 attempt 保留到终态/最终消息）。
 * 与 durable payload.process 共用 conversationTimeline.ProcessItem 同一形状。 */
export interface SessionLiveProcess {
  runId: string;
  startedAt: string | null;
  items: ProcessItem[];
}

/** 一个 run/attempt 的暂态覆盖层：只对应当前流，不是历史事实。 */
export interface TransientAttemptOverlay {
  runId: string;
  attemptId: string | null;
  messageId: string | null;
  textSegments: Record<string, TransientTextSegment>;
  thinkingSegments: Record<string, TransientTextSegment>;
  lastSeq: number;
  lastType: string | null;
  updatedAt: string;
}

export type SessionTransientSlot = Record<string, TransientAttemptOverlay>;

/** c-agent-client-sync：assistant.effect 瞬态 UI 效果的只放内存记录。 */
export interface AssistantUiEffect {
  /** session/run/attempt/seq/type 复合身份：重复 dispatch 不重复触发。 */
  id: string;
  sessionId: string;
  runId: string;
  attemptId: string | null;
  seq: number;
  action: string;
  domain: string;
  target: string | null;
  description: string | null;
  createdAt: string;
}

/** 只保留最近一段 effect UI 信号；更老的可丢（只用于即时宿主动作，不落库）。 */
export const UI_EFFECT_HISTORY_LIMIT = 64;

export function uiEffectEntryId(
  frame: Pick<TransientFrame, "session_id" | "run_id" | "attempt_id" | "seq" | "type">,
): string {
  return [
    frame.session_id,
    frame.run_id,
    frame.attempt_id ?? "",
    String(frame.seq),
    frame.type,
  ].join("\u0000");
}

export type RequiredTarget = "snapshot" | "overview";

export interface RequiredSyncAction {
  target: RequiredTarget;
  /** 后端 reason 同值，或本地缺口检测的 `session_cursor_stale`。 */
  reason: string;
  sessionId?: string;
  novelId?: string;
  threadKey?: string;
  scopeType?: ScopeType;
  scopeId?: string;
  afterSeq?: number;
  latestSeq?: number;
}

export interface AssistantSyncState {
  users: Record<string, UserSyncState>;
  books: Record<string, BookSyncState>;
  threads: Record<string, ThreadSyncState>;
  sessions: Record<string, SessionSyncState>;
  /** 归一化：session snapshot 与 book overview 写同一张表。 */
  approvals: Record<string, AgentApproval>;
  /** 归一化：session_interactions 与 pending_interactions 写同一张表。 */
  interactions: Record<string, AgentInteraction>;
  /** ask_user_question 批次：id → durable 问题（pending 显示在输入区上方）。 */
  questions: Record<string, UserQuestion>;
  required: RequiredSyncAction | null;
  /** 暂态单独槽位：key=session_id → `${runId}:${attemptId ?? ""}` → overlay。 */
  transient: Record<string, SessionTransientSlot>;
  /** 当前 run 实时过程节点：session_id → run_id → live process。
   * 不挂在 SessionSyncState 上，避免每个思考/工具帧让 durable session 引用变化。 */
  liveProcesses?: Record<string, Record<string, SessionLiveProcess>>;
  /** assistant.effect 的 UI 宿主动作（仅内存，按 seq 排序，有界）。 */
  uiEffects: AssistantUiEffect[];
  /** request_id（缺省 command_id）→ 最近一次命令收据（3.6 完整语义后续做）。 */
  receipts: Record<string, CommandReceipt>;
  /** 4.4：effect_id → 服务端写 effect（before/after/version/undoable/receipt）。 */
  writeEffects: Record<string, WriteEffectState>;
}

// ── action 类型 ───────────────────────────────────────────────────────

export type SyncAction =
  | {
      type: "thread_snapshot";
      response: ThreadSnapshotResponse;
      /** 加载更早消息（messages_before_seq）时按 seq 合并而不是整体替换。 */
      messageMode?: "replace" | "merge";
    }
  | { type: "book_overview"; response: BookOverviewResponse }
  | {
      type: "thread_history";
      novelId: string;
      threadKey: string;
      response: ThreadHistoryResponse;
      /** 下一分页按 offset 追加；false/缺省为第一页替换。 */
      append?: boolean;
    }
  | { type: "session_event"; event: SessionEventEnvelope }
  | { type: "scope_event"; event: ScopeEventEnvelope }
  | { type: "session_events_page"; page: SessionEventsPage }
  | { type: "scope_events_page"; page: ScopeEventsPage }
  | { type: "book_scope_dataset"; dataset: BookScopeDataset }
  | { type: "transient"; frame: TransientFrame }
  | { type: "heartbeat"; frame: HeartbeatFrame }
  | { type: "snapshot_required"; frame: SnapshotRequiredFrame }
  | { type: "command_receipt"; receipt: CommandReceipt }
  | { type: "hydrate_write_effects"; effects: WriteEffectState[] }
  | { type: "clear_required" };

export interface SyncTransition {
  state: AssistantSyncState;
  /** 当前仍未满足的重取要求（与 state.required 相同）。 */
  required: RequiredSyncAction | null;
  /** state 引用是否变化。 */
  changed: boolean;
}

// ── 空 state / 默认值 ────────────────────────────────────────────────

export function threadScopeId(novelId: string, threadKey: string): string {
  return `${novelId}:${threadKey}`;
}

function emptyCounts(): QueueCounts {
  return { queued: 0, paused: 0, held_after_restart: 0, held_after_logout: 0 };
}

function emptyGrants(): BookGrants {
  return {
    tier: "confirm_each",
    raw_tier: null,
    configured: false,
    legacy_mapped: false,
    updated_at: null,
  };
}

function emptyQueue(): ThreadQueueState {
  return {
    state: "queued",
    reason: null,
    pendingCount: 0,
    counts: emptyCounts(),
    activeRunId: null,
    nextPosition: 1,
    items: [],
  };
}

function emptyHistory(): ThreadHistoryState {
  return { sessions: [], page: { has_more: false, limit: 0 }, loaded: false };
}

function scopeCursor(type: ScopeType, id: string, seq = 0): ScopeCursor {
  return { scope_type: type, scope_id: id, scope_seq: seq };
}

function emptyUser(id: string): UserSyncState {
  return {
    id,
    scopeCursor: scopeCursor("user", id),
    pendingScopeEvents: {},
    profilePaused: false,
    profilePausedConfigured: false,
    profileClearedAt: null,
    accountState: null,
    activeFence: null,
    maintenanceGeneration: 0,
  };
}

function emptyBook(id: string, userId: string | null): BookSyncState {
  return {
    id,
    userId,
    scopeCursor: scopeCursor("book", id),
    pendingScopeEvents: {},
    grants: emptyGrants(),
    memoryChangedAt: null,
    memoryChangedSeq: null,
    activeFence: null,
    maintenanceGeneration: 0,
  };
}

function emptyThread(
  scopeId: string,
  novelId: string,
  threadKey: string,
  userId: string | null,
): ThreadSyncState {
  return {
    scopeId,
    novelId,
    userId,
    threadKey,
    scopeCursor: scopeCursor("thread", scopeId),
    pendingScopeEvents: {},
    currentSessionId: null,
    currentSession: null,
    queue: emptyQueue(),
    activeRun: null,
    modelOverride: null,
    thinkingOverride: null,
    pendingApprovalCount: null,
    pendingInteractionCount: null,
    updatedAt: null,
    queueUpdatedAt: null,
    history: emptyHistory(),
    hasSnapshot: false,
    hasOverview: false,
    overviewGeneratedAt: null,
  };
}

export function createEmptySyncState(): AssistantSyncState {
  return {
    users: {},
    books: {},
    threads: {},
    sessions: {},
    approvals: {},
    interactions: {},
    questions: {},
    required: null,
    transient: {},
    liveProcesses: {},
    uiEffects: [],
    receipts: {},
    writeEffects: {},
  };
}

export function createSyncStateFromThreadSnapshot(
  response: ThreadSnapshotResponse,
): AssistantSyncState {
  return syncReducer(createEmptySyncState(), { type: "thread_snapshot", response }).state;
}

export function createSyncStateFromBookOverview(
  response: BookOverviewResponse,
): AssistantSyncState {
  return syncReducer(createEmptySyncState(), { type: "book_overview", response }).state;
}

// ── 通用小工具 ────────────────────────────────────────────────────────

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function asRecord(value: unknown): Record<string, unknown> {
  return isRecord(value) ? value : {};
}

function isQueueState(value: unknown): value is QueueState {
  return typeof value === "string" && (QUEUE_STATES as readonly string[]).includes(value);
}

function isQueueReason(value: unknown): value is QueueReason {
  return typeof value === "string" && (QUEUE_REASONS as readonly string[]).includes(value);
}

function isApprovalStatus(value: unknown): value is ApprovalStatus {
  return typeof value === "string" && (APPROVAL_STATUSES as readonly string[]).includes(value);
}

function isInteractionStatus(value: unknown): value is InteractionStatus {
  return (
    typeof value === "string" &&
    (INTERACTION_STATUSES as readonly string[]).includes(value)
  );
}

function isTerminalRunStatus(value: unknown): value is TerminalRunStatus {
  return (
    typeof value === "string" &&
    (TERMINAL_RUN_STATUSES as readonly string[]).includes(value)
  );
}

function asQueueState(value: unknown, fallback: QueueState): QueueState {
  return isQueueState(value) ? value : fallback;
}

function asQueueReason(value: unknown, fallback: QueueReason | null): QueueReason | null {
  if (value === null) return null;
  return isQueueReason(value) ? value : fallback;
}

function asCleanupStatus(value: unknown): AccountCleanupStatus | null {
  return typeof value === "string" &&
    (ACCOUNT_CLEANUP_STATUSES as readonly string[]).includes(value)
    ? (value as AccountCleanupStatus)
    : null;
}

function parseJsonValue(value: unknown, fallback: JsonValue): JsonValue {
  if (value === undefined || value === null) return fallback;
  if (typeof value === "string") {
    try {
      return JSON.parse(value) as JsonValue;
    } catch {
      return value;
    }
  }
  return value as JsonValue;
}

function pickNumber(value: unknown): number | undefined {
  return typeof value === "number" && Number.isFinite(value) ? value : undefined;
}

function transition(prev: AssistantSyncState, next: AssistantSyncState): SyncTransition {
  return { state: next, required: next.required, changed: next !== prev };
}

function withSession(
  state: AssistantSyncState,
  session: SessionSyncState,
): AssistantSyncState {
  return { ...state, sessions: { ...state.sessions, [session.id]: session } };
}

function withThread(
  state: AssistantSyncState,
  thread: ThreadSyncState,
): AssistantSyncState {
  return { ...state, threads: { ...state.threads, [thread.scopeId]: thread } };
}

function withUser(state: AssistantSyncState, user: UserSyncState): AssistantSyncState {
  return { ...state, users: { ...state.users, [user.id]: user } };
}

function withBook(state: AssistantSyncState, book: BookSyncState): AssistantSyncState {
  return { ...state, books: { ...state.books, [book.id]: book } };
}

function requireRefresh(
  state: AssistantSyncState,
  requirement: RequiredSyncAction,
): AssistantSyncState {
  return { ...state, required: requirement };
}

function omitKey<T>(record: Record<number, T>, key: number): Record<number, T> {
  if (!(key in record)) return record;
  const next = { ...record };
  delete next[key];
  return next;
}

function sortedPendingSeqs<T>(record: Record<number, T>, cursorSeq: number): number[] {
  return Object.keys(record)
    .map(Number)
    .filter((seq) => Number.isFinite(seq) && seq > cursorSeq)
    .sort((a, b) => a - b);
}

// ── snapshot / overview 载入 ──────────────────────────────────────────

function queueFromSnapshot(queue: ThreadQueueSnapshot): ThreadQueueState {
  const next: ThreadQueueState = {
    state: asQueueState(queue.state ?? queue.queue_state, "queued"),
    reason: asQueueReason(queue.reason ?? queue.queue_reason, null),
    pendingCount: queue.pending_count,
    counts: { ...emptyCounts(), ...queue.counts },
    activeRunId: queue.active_run_id,
    nextPosition: queue.next_position,
    items: [...(queue.items ?? [])]
      .sort(byQueuePosition)
      .map((item) => ({ ...item, payloadLoaded: true })),
  };
  if (queue.queue_limit !== undefined) next.queueLimit = queue.queue_limit;
  if (queue.user_limit !== undefined) next.userLimit = queue.user_limit;
  if (queue.book_limit !== undefined) next.bookLimit = queue.book_limit;
  if (queue.run_token_budget !== undefined) next.runTokenBudget = queue.run_token_budget;
  if (queue.run_cost_budget !== undefined) next.runCostBudget = queue.run_cost_budget;
  if (queue.maintenance_generation !== undefined) {
    next.maintenanceGeneration = queue.maintenance_generation;
  }
  return next;
}

function byQueuePosition(a: QueueItem, b: QueueItem): number {
  return a.position - b.position || a.id.localeCompare(b.id);
}

function sameSnapshotMessage(a: AgentMessage, b: AgentMessage): boolean {
  if (a === b) return true;
  let payloadA: string;
  let payloadB: string;
  try {
    payloadA = JSON.stringify(a.payload ?? {});
    payloadB = JSON.stringify(b.payload ?? {});
  } catch {
    return false;
  }
  return (
    a.id === b.id &&
    a.seq === b.seq &&
    a.role === b.role &&
    a.kind === b.kind &&
    a.content === b.content &&
    a.status === b.status &&
    a.run_id === b.run_id &&
    a.attempt_id === b.attempt_id &&
    a.tool_call_id === b.tool_call_id &&
    a.created_at === b.created_at &&
    a.updated_at === b.updated_at &&
    payloadA === payloadB
  );
}

function byMessageSeq(a: AgentMessage, b: AgentMessage): number {
  return a.seq - b.seq || a.id.localeCompare(b.id);
}

function planFromArtifacts(artifacts: AgentArtifact[]): SessionPlanState | null {
  let result: SessionPlanState | null = null;
  for (const artifact of artifacts) {
    if (artifact.kind !== PLAN_SNAPSHOT_ARTIFACT_KIND) continue;
    const payload = asRecord(artifact.payload);
    const plan = payload.plan;
    if (!isRecord(plan)) continue;
    result = {
      plan: plan as PlanDocument,
      artifactId: artifact.id,
      runId: artifact.run_id,
      messageId: artifact.message_id,
      status: artifact.status,
      createdAt: artifact.created_at,
    };
  }
  return result;
}

function normalizeHistorySession(
  session: AgentSessionSummary | ThreadHistorySession,
  currentSessionId: string | null,
): AgentSessionSummary {
  const raw = session as unknown as Record<string, unknown>;
  const id =
    (typeof raw.id === "string" && raw.id) ||
    (typeof raw.session_id === "string" && raw.session_id) ||
    "";
  const text = (value: unknown, fallback = "") =>
    typeof value === "string" ? value : fallback;
  const nullable = (value: unknown) =>
    typeof value === "string" && value ? value : null;
  return {
    ...(session as AgentSessionSummary),
    id,
    user_id: text(raw.user_id),
    novel_id: text(raw.novel_id),
    thread_key: text(raw.thread_key),
    page_cursor: text(raw.page_cursor),
    created_at: nullable(raw.created_at),
    archived_at: nullable(raw.archived_at),
    cleared_at: nullable(raw.cleared_at),
    is_current: id === currentSessionId,
    ...(typeof raw.title === "string" && raw.title ? { title: raw.title } : {}),
    ...(typeof raw.updated_at === "string" && raw.updated_at
      ? { updated_at: raw.updated_at }
      : {}),
  };
}

/** 3.7 独立 history endpoint：第一页替换，后续按 offset 去重追加（服务端倒序）。 */
function applyThreadHistory(
  prev: AssistantSyncState,
  action: Extract<SyncAction, { type: "thread_history" }>,
): AssistantSyncState {
  const scopeId = threadScopeId(action.novelId, action.threadKey);
  const thread = prev.threads[scopeId];
  if (!thread) return prev;
  const incoming = (action.response.sessions ?? [])
    .map((session) => normalizeHistorySession(session, thread.currentSessionId))
    .filter((session) => Boolean(session.id) && !session.cleared_at);
  const currentById = new Map(
    incoming.map((session) => [session.id, session] as const),
  );
  let sessions: AgentSessionSummary[];
  if (action.append) {
    const seen = new Set<string>();
    sessions = thread.history.sessions.map((existing) => {
      seen.add(existing.id);
      return currentById.get(existing.id) ?? existing;
    });
    for (const session of incoming) {
      if (!seen.has(session.id)) sessions.push(session);
    }
  } else {
    sessions = incoming;
  }
  const pages = action.response.page;
  const prevPage = thread.history.page;
  const offset = pages.offset ?? (action.append ? prevPage.offset ?? 0 : 0);
  const limit = pages.limit ?? prevPage.limit ?? 0;
  const hasMore = Boolean(pages.has_more);
  const nextOffset =
    typeof pages.next_offset === "number"
      ? pages.next_offset
      : hasMore
        ? offset + limit
        : null;
  const history: ThreadHistoryState = {
    sessions,
    page: { has_more: hasMore, limit, offset, next_offset: nextOffset },
    loaded: true,
  };
  return { ...prev, threads: { ...prev.threads, [scopeId]: { ...thread, history } } };
}

function snapshotCurrentSummary(
  snapshot: ThreadSnapshot,
): AgentSessionSummary | null {
  if (
    snapshot.session &&
    snapshot.session.id === snapshot.current_session_id
  ) {
    return snapshot.session;
  }
  const current = snapshot.history_sessions.find(
    (session) => session.id === snapshot.current_session_id,
  );
  return current
    ? normalizeHistorySession(current, snapshot.current_session_id)
    : null;
}

function normalizeBookGrants(grants: BookGrants): BookGrants {
  const raw = (grants as unknown as { tier?: unknown }).tier;
  if (!isLegacyAllowAllTier(raw)) return grants;
  return {
    ...grants,
    tier: "allow_book",
    raw_tier:
      typeof grants.raw_tier === "string" && grants.raw_tier
        ? grants.raw_tier
        : "allow_all",
    configured: true,
    legacy_mapped: true,
  };
}

/** 把 snapshot 内的新会话状态合并进既有 state。调用方已通过游标新鲜度检查。 */
function applyThreadSnapshot(
  prev: AssistantSyncState,
  response: ThreadSnapshotResponse,
  messageMode: "replace" | "merge" | undefined,
): AssistantSyncState {
  if (response.snapshot_required || !response.snapshot) {
    return requireRefresh(prev, {
      target: "snapshot",
      reason: response.reason ?? "session_cursor_stale",
    });
  }
  const snapshot = response.snapshot;
  const novelId = snapshot.novel_id;
  const threadKey = snapshot.thread_key;
  const scopeId = snapshot.thread.scope.scope_id || threadScopeId(novelId, threadKey);
  const incomingThreadScopeSeq = snapshot.scopes.thread.version;
  const prevThread = prev.threads[scopeId];
  const prevUser = prev.users[snapshot.user_id];
  const prevBook = prev.books[novelId];
  const prevSession = snapshot.session ? prev.sessions[snapshot.session.id] : undefined;
  const incomingSessionSeq =
    snapshot.last_event_cursor?.session_seq ?? 0;

  // 旧 snapshot 不能回退本地已消费的会话/scope 游标。
  if (
    (prevSession && incomingSessionSeq < prevSession.cursor.session_seq) ||
    (prevThread && incomingThreadScopeSeq < prevThread.scopeCursor.scope_seq) ||
    (prevUser &&
      snapshot.scopes.user.version < prevUser.scopeCursor.scope_seq) ||
    (prevBook && snapshot.scopes.book.version < prevBook.scopeCursor.scope_seq)
  ) {
    return prev;
  }

  let state: AssistantSyncState = prev;

  // user scope 最新值
  const user: UserSyncState = {
    ...(prevUser ?? emptyUser(snapshot.user_id)),
    scopeCursor: scopeCursor("user", snapshot.user_id, snapshot.scopes.user.version),
    pendingScopeEvents: keepPendingAbove(
      prevUser?.pendingScopeEvents,
      snapshot.scopes.user.version,
    ),
    profilePaused: snapshot.profile_paused,
    profilePausedConfigured: snapshot.profile_paused_configured,
    accountState: snapshot.account_state,
    activeFence: snapshot.maintenance?.user_fence
      ? fenceFromSnapshot(snapshot.maintenance.user_fence)
      : null,
    maintenanceGeneration: snapshot.maintenance?.user_generation ?? 0,
  };
  state = withUser(state, user);

  // book scope 最新值
  const book: BookSyncState = {
    ...(prevBook ?? emptyBook(novelId, snapshot.user_id)),
    userId: snapshot.user_id,
    scopeCursor: scopeCursor("book", novelId, snapshot.scopes.book.version),
    pendingScopeEvents: keepPendingAbove(
      prevBook?.pendingScopeEvents,
      snapshot.scopes.book.version,
    ),
    grants: normalizeBookGrants(snapshot.grants),
    activeFence: snapshot.maintenance?.book_fence
      ? fenceFromSnapshot(snapshot.maintenance.book_fence)
      : null,
    maintenanceGeneration: snapshot.maintenance?.book_generation ?? 0,
  };
  state = withBook(state, book);

  // thread（唯一一份队列 / current_session_id）
  const queue = queueFromSnapshot(snapshot.queue);
  const historySessions = (snapshot.history_sessions ?? []).map((session) =>
    normalizeHistorySession(session, snapshot.current_session_id),
  );
  const thread: ThreadSyncState = {
    ...(prevThread ??
      emptyThread(scopeId, novelId, threadKey, snapshot.user_id)),
    userId: snapshot.user_id,
    scopeCursor: scopeCursor("thread", scopeId, snapshot.scopes.thread.version),
    pendingScopeEvents: keepPendingAbove(
      prevThread?.pendingScopeEvents,
      snapshot.scopes.thread.version,
    ),
    currentSessionId: snapshot.current_session_id,
    currentSession: snapshotCurrentSummary(snapshot),
    queue,
    activeRun: snapshot.active_run,
    modelOverride: snapshot.thread.model_override,
    thinkingOverride: snapshot.thread.thinking_override,
    updatedAt: snapshot.thread.updated_at,
    queueUpdatedAt: snapshot.thread.queue_updated_at,
    history: {
      sessions: historySessions,
      page: snapshot.history_page ?? { has_more: false, limit: 0 },
      loaded: true,
    },
    hasSnapshot: true,
  };
  state = withThread(state, thread);

  // approvals / interactions 归一化表（snapshot 可能同时出现在多个视图）
  const approvals: Record<string, AgentApproval> = { ...state.approvals };
  for (const approval of [
    ...(snapshot.approval_history ?? []),
    ...(snapshot.pending_approvals ?? []),
  ]) {
    approvals[approval.id] = {
      ...approval,
      is_pending: approval.status === "pending",
    };
  }
  const interactions: Record<string, AgentInteraction> = { ...state.interactions };
  // 先 pending_interactions（书级/账号级），再用 session_interactions 覆盖：
  // 带 read_only 的会话级 actionable 才是本会话可操作性的权威值。
  for (const interaction of [
    ...(snapshot.pending_interactions ?? []),
    ...(snapshot.session_interactions ?? []),
  ]) {
    interactions[interaction.id] = {
      ...interaction,
      is_pending: interaction.status === "pending",
    };
  }
  // questions：并入 snapshot 的问题；同会话里已不在 snapshot 的 pending 视为
  // 已被服务端收口（取消/清空），避免重连后幽灵面板挡住输入。
  const incomingQuestions = snapshot.questions ?? [];
  const incomingQuestionIds = new Set(incomingQuestions.map((q) => q.id));
  const questions: Record<string, UserQuestion> = { ...(state.questions ?? {}) };
  if (snapshot.session) {
    for (const [id, item] of Object.entries(questions)) {
      if (
        item.session_id === snapshot.session.id &&
        item.status === "pending" &&
        !incomingQuestionIds.has(id)
      ) {
        delete questions[id];
      }
    }
  }
  for (const question of incomingQuestions) {
    const existing = questions[question.id];
    if (
      !existing ||
      existing.revision !== question.revision ||
      existing.status !== question.status
    ) {
      questions[question.id] = question;
    }
  }
  state = { ...state, approvals, interactions, questions };

  // session（canonical 数据 + 游标）
  if (snapshot.session) {
    const sessionId = snapshot.session.id;
    const existing = state.sessions[sessionId];
    const incomingCursor: SessionCursor = snapshot.last_event_cursor ?? {
      session_id: sessionId,
      session_seq: 0,
    };
    const cursor: SessionCursor = {
      session_id: sessionId,
      session_seq: Math.max(
        incomingCursor.session_seq,
        existing?.cursor.session_seq ?? 0,
      ),
    };
    let messages: AgentMessage[];
    if (messageMode === "merge" && existing) {
      const byId = new Map<string, AgentMessage>();
      for (const message of existing.messages) byId.set(message.id, message);
      for (const message of snapshot.messages) {
        const current = byId.get(message.id);
        if (!current) {
          byId.set(message.id, message);
          continue;
        }
        // 更早分页与当前页重叠时，以消息 seq 较大的那份内容为准；同 seq 且
        // 内容等价时保留旧对象引用，merge 补一轮消息不能使整份历史换新对象。
        if (message.seq > current.seq) {
          byId.set(message.id, message);
        } else if (
          message.seq === current.seq &&
          !sameSnapshotMessage(current, message)
        ) {
          byId.set(message.id, message);
        }
      }
      messages = Array.from(byId.values()).sort(byMessageSeq);
    } else {
      messages = [...snapshot.messages].sort(byMessageSeq);
    }
    const plan = snapshot.plan
      ? {
          plan: snapshot.plan,
          artifactId: null,
          runId: snapshot.active_run?.id ?? null,
          messageId: null,
          status: null,
          createdAt: null,
        }
      : planFromArtifacts(snapshot.artifacts);

    const session: SessionSyncState = {
      id: sessionId,
      novelId,
      threadKey,
      threadScopeId: scopeId,
      userId: snapshot.user_id,
      summary: snapshot.session,
      isCurrent: snapshot.session.id === snapshot.current_session_id,
      readOnly: snapshot.read_only,
      cursor,
      pendingEvents: keepPendingAbove(
        existing?.pendingEvents,
        cursor.session_seq,
      ),
      messages,
      messagesPage: snapshot.messages_page,
      run: snapshot.active_run,
      attempt: snapshot.active_attempt,
      artifacts: snapshot.artifacts,
      artifactsPage: snapshot.artifacts_page,
      approvalsPage: snapshot.approvals_page,
      interactionsPage: snapshot.interactions_page,
      plan,
      contextCapacity: snapshot.context_capacity,
      lastTerminal: null,
      durableText: existing?.durableText ?? "",
      policyGates: existing?.policyGates ?? [],
    };
    state = withSession(state, session);
    const previousLive =
      snapshot.active_run && state.liveProcesses?.[sessionId]?.[snapshot.active_run.id]
        ? state.liveProcesses[sessionId]![snapshot.active_run.id]!
        : null;
    state = {
      ...state,
      liveProcesses: {
        ...(state.liveProcesses ?? {}),
        [sessionId]: previousLive ? { [snapshot.active_run!.id]: previousLive } : {},
      },
    };

    // 同线程其它已加载 session 的 current/readOnly 标记跟随服务端指针。
    state = updateThreadSessionFlags(state, scopeId, snapshot.current_session_id);
    state = {
      ...state,
      transient: omitRecordKey(state.transient, sessionId),
    };
  } else {
    state = updateThreadSessionFlags(
      state,
      scopeId,
      snapshot.current_session_id,
    );
  }

  // 成功载入这份快照只满足匹配的 snapshot 要求；不能用 unrelated 会话/线程的
  // 快照清掉其它 sessionId/scope 的待重取要求（否则会静默跳过缺口）。
  state = clearSnapshotRequirement(state, snapshot.session?.id, scopeId);
  // snapshot 之后仍留下（序号在 snapshot 版本之后）的乱序缓冲要继续排空。
  if (snapshot.session) state = drainSessionBuffered(state, snapshot.session.id);
  state = drainScopeBuffered(state, "user", snapshot.user_id);
  state = drainScopeBuffered(state, "book", novelId);
  state = drainScopeBuffered(state, "thread", scopeId);
  return state;
}

function keepPendingAbove<T>(
  pending: Record<number, T> | undefined,
  cursorSeq: number,
): Record<number, T> {
  const next: Record<number, T> = {};
  if (!pending) return next;
  for (const [key, event] of Object.entries(pending)) {
    const seq = Number(key);
    if (seq > cursorSeq) next[seq] = event;
  }
  return next;
}

function omitRecordKey<T>(record: Record<string, T>, key: string): Record<string, T> {
  if (!(key in record)) return record;
  const next = { ...record };
  delete next[key];
  return next;
}

function fenceFromSnapshot(fence: {
  id: string;
  scope_type: string;
  scope_id: string;
  kind: string;
  generation: number;
  status: string;
  started_at: string | null;
  finished_at: string | null;
  owner: string | null;
}): MaintenanceFenceState {
  return {
    id: fence.id,
    scopeType: fence.scope_type,
    scopeId: fence.scope_id,
    kind: fence.kind,
    generation: fence.generation,
    status: fence.status,
    startedAt: fence.started_at,
    finishedAt: fence.finished_at,
    owner: fence.owner,
  };
}

function updateThreadSessionFlags(
  state: AssistantSyncState,
  scopeId: string,
  currentSessionId: string | null,
): AssistantSyncState {
  let changed = false;
  let sessions = state.sessions;
  let approvals = state.approvals;
  let interactions = state.interactions;
  for (const [id, session] of Object.entries(state.sessions)) {
    if (session.threadScopeId !== scopeId) continue;
    const isCurrent = id === currentSessionId;
    const readOnly = !isCurrent;
    if (
      session.isCurrent !== isCurrent ||
      session.readOnly !== readOnly ||
      session.summary?.is_current !== isCurrent
    ) {
      if (!changed) sessions = { ...state.sessions };
      changed = true;
      sessions[id] = {
        ...session,
        isCurrent,
        readOnly,
        summary: session.summary
          ? { ...session.summary, is_current: isCurrent }
          : session.summary,
      };
    }
    // 只读历史的卡不可操作：服务端 snapshot 的 pending_interactions 是书级
    // 列表（actionable 不带 read_only），与 session_interactions 合并后必须
    // 以本会话当前是否只读为准重新推导 actionable。
    for (const [approvalId, approval] of Object.entries(state.approvals)) {
      if (approval.session_id !== id) continue;
      const actionable =
        approval.status === "pending" &&
        approval.origin === "runtime" &&
        !readOnly;
      if (approval.actionable !== actionable) {
        if (approvals === state.approvals) approvals = { ...approvals };
        approvals[approvalId] = { ...approval, actionable };
        changed = true;
      }
    }
    for (const [interactionId, interaction] of Object.entries(state.interactions)) {
      if (interaction.session_id !== id) continue;
      const actionable = interaction.status === "pending" && !readOnly;
      if (interaction.actionable !== actionable) {
        if (interactions === state.interactions) interactions = { ...interactions };
        interactions[interactionId] = { ...interaction, actionable };
        changed = true;
      }
    }
  }
  if (!changed) return state;
  return { ...state, sessions, approvals, interactions };
}

function applyBookOverview(
  prev: AssistantSyncState,
  response: BookOverviewResponse,
): AssistantSyncState {
  if (response.snapshot_required || !response.overview) {
    return requireRefresh(prev, {
      target: "overview",
      reason: response.reason ?? "scope_cursor_stale",
    });
  }
  const overview = response.overview;
  const novelId = overview.novel_id;
  const userId = overview.user_id;
  const prevUser = prev.users[userId];
  const prevBook = prev.books[novelId];

  // overview 是较旧的响应时不能回退本地已消费的 scope 游标与状态。
  if (
    (prevUser &&
      overview.scopes.user.version < prevUser.scopeCursor.scope_seq) ||
    (prevBook &&
      overview.scopes.book.version < prevBook.scopeCursor.scope_seq)
  ) {
    // user/book 中的某一个更旧：整体不做回退式覆盖；只清 requirement（若目标匹配）。
    return response.overview
      ? clearOverviewRequirement(prev, response.overview.novel_id)
      : prev;
  }

  let state: AssistantSyncState = prev;
  const user: UserSyncState = {
    ...(prevUser ?? emptyUser(userId)),
    scopeCursor: scopeCursor("user", userId, overview.scopes.user.version),
    pendingScopeEvents: keepPendingAbove(
      prevUser?.pendingScopeEvents,
      overview.scopes.user.version,
    ),
    profilePaused: overview.profile_paused,
    profilePausedConfigured: overview.profile_paused_configured,
    accountState: overview.account_state,
    activeFence: overview.maintenance?.user_fence
      ? fenceFromSnapshot(overview.maintenance.user_fence)
      : null,
    maintenanceGeneration: overview.maintenance?.user_generation ?? 0,
  };
  state = withUser(state, user);

  const book: BookSyncState = {
    ...(prevBook ?? emptyBook(novelId, userId)),
    userId,
    scopeCursor: scopeCursor("book", novelId, overview.scopes.book.version),
    pendingScopeEvents: keepPendingAbove(
      prevBook?.pendingScopeEvents,
      overview.scopes.book.version,
    ),
    grants: overview.grants,
    activeFence: overview.maintenance?.book_fence
      ? fenceFromSnapshot(overview.maintenance.book_fence)
      : null,
    maintenanceGeneration: overview.maintenance?.book_generation ?? 0,
  };
  state = withBook(state, book);

  const approvals: Record<string, AgentApproval> = { ...state.approvals };
  for (const approval of overview.pending_approvals ?? []) {
    approvals[approval.id] = {
      ...approval,
      is_pending: approval.status === "pending",
    };
  }
  const interactions: Record<string, AgentInteraction> = { ...state.interactions };
  for (const interaction of overview.pending_interactions ?? []) {
    interactions[interaction.id] = {
      ...interaction,
      is_pending: interaction.status === "pending",
    };
  }
  state = { ...state, approvals, interactions };

  for (const threadOverview of overview.threads ?? []) {
    state = upsertThreadFromOverview(state, overview, threadOverview);
  }
  state = clearOverviewRequirement(state, novelId);
  state = drainScopeBuffered(state, "user", userId);
  state = drainScopeBuffered(state, "book", novelId);
  for (const threadOverview of overview.threads ?? []) {
    const threadScope =
      threadOverview.scope?.scope_id ||
      threadScopeId(novelId, threadOverview.thread_key);
    state = drainScopeBuffered(state, "thread", threadScope);
  }
  return state;
}

function clearSnapshotRequirement(
  state: AssistantSyncState,
  snapshotSessionId?: string | null,
  snapshotThreadScopeId?: string,
): AssistantSyncState {
  const required = state.required;
  if (required?.target !== "snapshot") return state;
  if (required.sessionId) {
    if (required.sessionId !== snapshotSessionId) return state;
  } else if (
    required.scopeId &&
    required.scopeId !== snapshotThreadScopeId
  ) {
    return state;
  }
  return { ...state, required: null };
}

function clearOverviewRequirement(
  state: AssistantSyncState,
  novelId?: string,
): AssistantSyncState {
  const required = state.required;
  if (required?.target !== "overview") return state;
  if (novelId) {
    if (required.novelId && required.novelId !== novelId) return state;
    if (
      required.scopeType === "book" &&
      required.scopeId &&
      required.scopeId !== novelId
    ) {
      return state;
    }
  }
  return { ...state, required: null };
}

function upsertThreadFromOverview(
  state: AssistantSyncState,
  overview: BookOverview,
  t: OverviewThread,
): AssistantSyncState {
  const scopeId =
    t.scope?.scope_id || threadScopeId(overview.novel_id, t.thread_key);
  const existing = state.threads[scopeId];
  if (
    existing &&
    t.scope?.version !== undefined &&
    t.scope.version < existing.scopeCursor.scope_seq
  ) {
    // 旧 overview 不能覆盖已由 scope 事件推进的线程状态。
    return state;
  }
  const summary = t.queue ?? ({} as ThreadQueueSummary);
  const baseQueue = existing?.queue ?? emptyQueue();
  // overview 不带队列 items；保留已从 snapshot/queue 事件拿到的 items。
  const nextQueue: ThreadQueueState = {
    ...baseQueue,
    state: asQueueState(t.queue_state ?? summary.queue_state, baseQueue.state),
    reason: asQueueReason(
      t.queue_reason ?? summary.queue_reason ?? null,
      baseQueue.reason,
    ),
    pendingCount: summary.pending_count ?? baseQueue.pendingCount,
    counts: summary.counts
      ? { ...emptyCounts(), ...summary.counts }
      : baseQueue.counts,
    activeRunId:
      summary.active_run_id !== undefined
        ? summary.active_run_id
        : baseQueue.activeRunId,
    nextPosition: summary.next_position ?? baseQueue.nextPosition,
  };
  if (summary.queue_limit !== undefined) nextQueue.queueLimit = summary.queue_limit;
  if (summary.user_limit !== undefined) nextQueue.userLimit = summary.user_limit;
  if (summary.book_limit !== undefined) nextQueue.bookLimit = summary.book_limit;
  if (summary.run_token_budget !== undefined) {
    nextQueue.runTokenBudget = summary.run_token_budget;
  }
  if (summary.run_cost_budget !== undefined) {
    nextQueue.runCostBudget = summary.run_cost_budget;
  }
  if (summary.maintenance_generation !== undefined) {
    nextQueue.maintenanceGeneration = summary.maintenance_generation;
  }

  const threadVersion = t.scope?.version ?? existing?.scopeCursor.scope_seq ?? 0;
  const thread: ThreadSyncState = {
    ...(existing ??
      emptyThread(scopeId, overview.novel_id, t.thread_key, overview.user_id)),
    userId: overview.user_id,
    scopeCursor: scopeCursor("thread", scopeId, threadVersion),
    pendingScopeEvents: keepPendingAbove(
      existing?.pendingScopeEvents,
      threadVersion,
    ),
    currentSessionId: t.current_session_id,
    currentSession: t.current_session
      ? normalizeHistorySession(t.current_session, t.current_session_id)
      : null,
    queue: nextQueue,
    activeRun: t.active_run,
    modelOverride: t.model_override,
    thinkingOverride: t.thinking_override,
    pendingApprovalCount: t.pending_approval_count,
    pendingInteractionCount: t.pending_interaction_count,
    updatedAt: t.updated_at,
    queueUpdatedAt: t.queue_updated_at,
    hasOverview: true,
    overviewGeneratedAt: overview.generated_at,
  };
  state = withThread(state, thread);

  // 用 overview 的 current_session 修正已加载 session 的 current/readOnly 标记。
  state = updateThreadSessionFlags(state, scopeId, t.current_session_id);
  return state;
}

// ── session 事件应用 ──────────────────────────────────────────────────

function sessionCursorSeq(session: SessionSyncState): number {
  return session.cursor.session_seq;
}

/** 应用单个 session 事件（已通过序号连续性检查）。调用方负责游标推进/缓冲。 */
function policyGateFromEvent(
  event: SessionEventEnvelope,
  payload: Record<string, unknown>,
): SessionPolicyGateState | null {
  const raw = payload.gate_event;
  const gate = raw && typeof raw === "object" && !Array.isArray(raw)
    ? (raw as Record<string, unknown>)
    : payload;
  const outcome =
    typeof gate.outcome === "string" && gate.outcome ? gate.outcome : null;
  if (!outcome) return null;
  const refusal =
    typeof gate.refusal === "string"
      ? gate.refusal
      : typeof gate.message === "string"
        ? gate.message
        : "";
  const text = (value: unknown) => (typeof value === "string" && value ? value : null);
  return {
    id: `policy-gate-${event.session_seq}`,
    seq: event.session_seq,
    outcome,
    refusal,
    tool: text(gate.tool),
    feature: text(gate.feature),
    missingFeatures: Array.isArray(gate.missing_features)
      ? gate.missing_features.filter((item): item is string => typeof item === "string")
      : [],
    tierRequired: text(gate.tier_required),
    effect: text(gate.effect),
    approval: text(gate.approval),
    approvalId: text(gate.approval_id),
    humanOnly: gate.human_only === true || gate.humanOnly === true,
    policyReason: text(gate.policy_reason) ?? text(gate.reason),
    createdAt: event.created_at ?? null,
  };
}

function applyPolicyGateEvent(
  prev: AssistantSyncState,
  session: SessionSyncState,
  event: SessionEventEnvelope,
  payload: Record<string, unknown>,
): AssistantSyncState {
  const gate = policyGateFromEvent(event, payload);
  if (!gate) return prev;
  if (session.policyGates.some((item) => item.id === gate.id)) return prev;
  return withSession(prev, {
    ...session,
    policyGates: [...session.policyGates, gate],
  });
}

function asNullableNumber(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function asNullableString(value: unknown): string | null {
  return typeof value === "string" && value ? value : null;
}

function writeEffectFromEvent(
  prev: AssistantSyncState,
  event: SessionEventEnvelope,
  payload: Record<string, unknown>,
  novelId: string,
): WriteEffectState | null {
  const raw = payload as WriteEffectEventPayload;
  const id = asNullableString(raw.effect_id);
  if (!id) return null;
  const existing = prev.writeEffects[id];
  const anchor = asRecord(raw.timeline_anchor);
  return {
    id,
    novelId,
    sessionId: event.session_id,
    runId: asNullableString(raw.run_id) ?? event.run_id ?? null,
    toolCallId: asNullableString(raw.tool_call_id),
    entityType: asNullableString(raw.entity_type) ?? "",
    entityId: asNullableString(raw.entity_id) ?? "",
    fieldPath: asNullableString(raw.field_path) ?? "",
    before: (raw.before ?? null) as JsonValue,
    after: (raw.after ?? null) as JsonValue,
    versionBefore: asNullableNumber(raw.version_before),
    versionAfter: asNullableNumber(raw.version_after),
    undoable: raw.undoable === true,
    receiptMessageId: asNullableString(raw.receipt_message_id),
    anchorMessageId:
      asNullableString(anchor.message_id) ??
      existing?.anchorMessageId ??
      null,
    anchorOrderKey:
      asNullableString(anchor.order_key) ??
      existing?.anchorOrderKey ??
      null,
    createdAt: existing?.createdAt ?? event.created_at ?? null,
    undoneAt: existing?.undoneAt ?? null,
    undoReceiptMessageId: existing?.undoReceiptMessageId ?? null,
  };
}

function applyWriteEffectUndoneEvent(
  prev: AssistantSyncState,
  event: SessionEventEnvelope,
  payload: Record<string, unknown>,
): AssistantSyncState {
  const raw = payload as WriteEffectUndoneEventPayload;
  const id = asNullableString(raw.effect_id) ?? asNullableString(raw.undo_of_effect_id);
  if (!id) return prev;
  const existing = prev.writeEffects[id];
  if (!existing) return prev;
  const next: WriteEffectState = {
    ...existing,
    undoneAt: asNullableString(event.created_at) ?? existing.undoneAt,
    undoReceiptMessageId:
      asNullableString(raw.undo_receipt_message_id) ??
      existing.undoReceiptMessageId,
  };
  return { ...prev, writeEffects: { ...prev.writeEffects, [id]: next } };
}

/** undo_effect 成功回执先于/伴随事件到达时，立即把原 effect 标成已撤销。 */
export function applyUndoEffectCommandReceipt(
  effects: AssistantSyncState["writeEffects"],
  receipt: CommandReceipt,
): AssistantSyncState["writeEffects"] {
  const commandType =
    typeof receipt.command_type === "string"
      ? receipt.command_type
      : typeof receipt.type === "string"
        ? receipt.type
        : "";
  if (commandType !== "undo_effect") return effects;
  const raw = (receipt as unknown as { result?: unknown }).result;
  const result =
    raw && typeof raw === "object" && !Array.isArray(raw)
      ? (raw as Record<string, unknown>)
      : {};
  const id =
    asNullableString(result.effect_id) ??
    asNullableString((receipt.payload as Record<string, unknown> | undefined)?.effect_id);
  if (!id) return effects;
  const existing = effects[id];
  if (!existing) return effects;
  const outcome =
    asNullableString(result.outcome) ??
    (typeof receipt.outcome === "string" ? receipt.outcome : null);
  if (outcome !== "undone") return effects;
  return {
    ...effects,
    [id]: {
      ...existing,
      undoneAt:
        asNullableString(result.undone_at) ??
        existing.undoneAt ??
        (receipt.created_at as string | undefined) ??
        null,
      undoReceiptMessageId:
        asNullableString(result.receipt_message_id) ??
        existing.undoReceiptMessageId,
    },
  };
}

function applySessionEventPayload(
  prev: AssistantSyncState,
  event: SessionEventEnvelope,
): AssistantSyncState {
  const session = prev.sessions[event.session_id];
  if (!session) return prev;
  const payload = asRecord(event.payload) as Record<string, unknown>;
  const runId = event.run_id ?? (typeof payload.run_id === "string" ? payload.run_id : null);

  switch (event.type) {
    case "run.started":
    case "run.cancelling":
    case "run.cancel_requested":
    case "run.waiting_approval":
    case "run.resumed": {
      const run = mergeRunFromEvent(session, event, payload as RunEventPayload);
      if (!run) return prev;
      const next: SessionSyncState = {
        ...session,
        run,
        lastTerminal: null,
      };
      return clearLiveProcessForRun(withSession(prev, next), session.id, runId);
    }

    case "run.terminal": {
      const runPayload = payload as RunEventPayload;
      const status = runPayload.status;
      if (!isTerminalRunStatus(status)) return prev;
      const runKey = runPayload.run_id ?? event.run_id ?? null;
      // 迟到的旧 run 终态不能把当前另一个活跃 run 收口。
      if (session.run && session.run.id !== runKey) return prev;
      const budget: Record<string, unknown> = {};
      for (const key of [
        "budget_trigger",
        "cost_triggered",
        "limit_tokens",
        "limit_cost",
        "inbox_id",
        "ended_at",
        "error",
      ]) {
        if (runPayload[key] !== undefined) budget[key] = runPayload[key];
      }
      const lastTerminal: LastTerminalState = {
        runId: runKey,
        status,
        statusReason:
          typeof runPayload.status_reason === "string"
            ? runPayload.status_reason
            : null,
        endedAt:
          typeof runPayload.ended_at === "string" ? runPayload.ended_at : null,
        inboxId:
          typeof runPayload.inbox_id === "string" ? runPayload.inbox_id : null,
        budget: Object.keys(budget).length ? (budget as JsonObject) : null,
      };
      let next: SessionSyncState = {
        ...session,
        run: null,
        attempt: null,
        lastTerminal,
        plan: finalizePlanForTerminal(session.plan, runKey),
        artifacts: settlePlanArtifactsForRun(session.artifacts, runKey),
      };
      let state = withSession(prev, next);
      // 5.1 等价：线程级 activeRun 也必须随本 run 的终态清掉；否则 live 还
      // 挂着旧的 activeRun，而重取 snapshot 后是 null，两边 store 不一致。
      const thread = state.threads[session.threadScopeId];
      if (thread?.activeRun && runKey && thread.activeRun.id === runKey) {
        state = withThread(state, { ...thread, activeRun: null });
      }
      state = clearTransientForRun(state, session.id, runKey);
      state = clearLiveProcessForRun(state, session.id, runKey);
      return state;
    }

    case "run.budget_exhausted": {
      if (!session.lastTerminal) return prev;
      const runKey = payload.run_id ?? event.run_id ?? null;
      if (
        session.lastTerminal.runId &&
        runKey &&
        session.lastTerminal.runId !== runKey
      ) {
        return prev;
      }
      const next: SessionSyncState = {
        ...session,
        lastTerminal: {
          ...session.lastTerminal,
          budget: payload as JsonObject,
        },
      };
      return withSession(prev, next);
    }

    case "assistant.attempt_started": {
      const attemptPayload = payload as AssistantAttemptPayload;
      const attemptId = attemptPayload.attempt_id;
      if (typeof attemptId !== "string" || !attemptId) return prev;
      const attempt: AgentAttempt = {
        id: attemptId,
        session_id: session.id,
        run_id: runId ?? session.run?.id ?? "",
        message_id: null,
        status:
          typeof attemptPayload.status === "string"
            ? attemptPayload.status
            : "streaming",
        content: "",
        content_length: 0,
        tokens_in: 0,
        tokens_out: 0,
        started_at: event.created_at,
        updated_at: event.created_at,
        ...attemptPayload,
      };
      const next: SessionSyncState = {
        ...session,
        attempt,
        run:
          session.run ??
          (runId
            ? {
                id: runId,
                status: "running",
                session_id: session.id,
                novel_id: session.novelId,
                thread_key: session.threadKey,
                user_id: session.userId,
              }
            : null),
      };
      let state = withSession(prev, next);
      state = clearTransientForRun(state, session.id, runId);
      return state;
    }

    case "assistant.text": {
      const textPayload = payload as AssistantTextEventPayload;
      const text = typeof textPayload.text === "string" ? textPayload.text : "";
      if (!text) return prev;
      const attemptId =
        typeof textPayload.attempt_id === "string" ? textPayload.attempt_id : null;
      if (
        session.attempt &&
        attemptId !== null &&
        session.attempt.id === attemptId
      ) {
        const content = session.attempt.content + text;
        const next: SessionSyncState = {
          ...session,
          attempt: {
            ...session.attempt,
            content,
            content_length: content.length,
            updated_at: event.created_at,
          },
        };
        return withSession(prev, next);
      }
      if (attemptId === null && !session.attempt) {
        const next: SessionSyncState = {
          ...session,
          durableText: session.durableText + text,
        };
        return withSession(prev, next);
      }
      return prev;
    }

    case "assistant.attempt_settled": {
      const attemptPayload = payload as AssistantAttemptPayload;
      const attempt = session.attempt;
      if (
        !attempt ||
        (attemptPayload.attempt_id !== undefined &&
          attemptPayload.attempt_id !== attempt.id)
      ) {
        return prev;
      }
      const messageId =
        typeof attemptPayload.message_id === "string"
          ? attemptPayload.message_id
          : attempt.message_id;
      const contentChars = pickNumber(attemptPayload.content_chars);
      const nextAttempt: AgentAttempt = {
        ...attempt,
        status:
          typeof attemptPayload.status === "string"
            ? attemptPayload.status
            : attempt.status,
        message_id: messageId,
        content_length:
          contentChars !== undefined ? contentChars : attempt.content_length,
        tokens_in: pickNumber(attemptPayload.tokens_in) ?? attempt.tokens_in,
        tokens_out: pickNumber(attemptPayload.tokens_out) ?? attempt.tokens_out,
        updated_at: event.created_at,
      };
      let state = withSession(prev, { ...session, attempt: nextAttempt });
      state = clearTransientForAttempt(state, session.id, runId, attempt.id);
      return state;
    }

    case "assistant.message": {
      const messagePayload = payload as AssistantMessageEventPayload;
      const messageId = messagePayload.message_id;
      const seq = messagePayload.seq;
      if (typeof messageId !== "string" || typeof seq !== "number") return prev;
      const attempt = session.attempt;
      const draft =
        attempt && attempt.content.length > 0
          ? attempt.content
          : session.durableText;
      const existing = session.messages.find((message) => message.id === messageId);
      const content =
        draft.length >= (existing?.content.length ?? 0)
          ? draft
          : existing?.content ?? "";
      const status =
        typeof messagePayload.status === "string"
          ? messagePayload.status
          : existing?.status ?? "done";
      const message: AgentMessage = {
        id: messageId,
        seq,
        role: messagePayload.role ?? existing?.role ?? "assistant",
        kind: messagePayload.kind ?? existing?.kind ?? "text",
        content,
        // assistant.message 事件可带完整 durable payload（process/思考轨迹等），
        // 即时合并后过程卡无需等 snapshot 重载才出现；旧服务端不带该字段时保旧值。
        payload: isRecord(messagePayload.payload)
          ? messagePayload.payload
          : existing?.payload ?? {},
        status,
        run_id: event.run_id ?? existing?.run_id ?? null,
        attempt_id: attempt?.id ?? existing?.attempt_id ?? null,
        tool_call_id: existing?.tool_call_id ?? null,
        created_at: existing?.created_at ?? event.created_at,
        updated_at: event.created_at,
      };
      const messages = [...session.messages];
      const index = messages.findIndex((entry) => entry.id === messageId || entry.seq === seq);
      if (index >= 0) messages[index] = message;
      else messages.push(message);
      messages.sort(byMessageSeq);
      const next: SessionSyncState = {
        ...session,
        messages,
        durableText: "",
      };
      let state = withSession(prev, next);
      state = clearTransientForAttempt(
        state,
        session.id,
        runId,
        attempt?.id ?? null,
      );
      state = clearLiveProcessForRun(state, session.id, runId);
      return state;
    }

    case "assistant.plan": {
      const planPayload = payload as AssistantPlanEventPayload;
      if (!isRecord(planPayload.plan)) return prev;
      const plan = planPayload.plan as PlanDocument;
      const previous = session.plan;
      const samePlan =
        previous &&
        previous.runId === runId &&
        (previous.plan.id === plan.id ||
          previous.plan.id === undefined ||
          plan.id === undefined);
      const nextPlan: SessionPlanState = {
        plan,
        artifactId: samePlan ? previous?.artifactId ?? null : null,
        runId,
        messageId: samePlan ? previous?.messageId ?? null : null,
        status: samePlan ? previous?.status ?? null : null,
        createdAt: samePlan ? previous?.createdAt ?? null : event.created_at,
      };
      return withSession(prev, { ...session, plan: nextPlan });
    }

    case "tool.artifact": {
      const artifact = artifactFromToolEvent(session, event, payload);
      if (!artifact) return prev;
      const artifacts = [...session.artifacts];
      const index = artifacts.findIndex((entry) => entry.id === artifact.id);
      if (index >= 0) artifacts[index] = { ...artifacts[index], ...artifact };
      else artifacts.push(artifact);
      let next: SessionSyncState = { ...session, artifacts };
      if (artifact.kind === PLAN_SNAPSHOT_ARTIFACT_KIND) {
        const plan = asRecord(artifact.payload).plan;
        if (isRecord(plan)) {
          next = {
            ...next,
            plan: {
              plan: plan as PlanDocument,
              artifactId: artifact.id,
              runId: artifact.run_id,
              messageId: artifact.message_id,
              status: artifact.status,
              createdAt: artifact.created_at,
            },
          };
        }
      }
      return withSession(prev, next);
    }

    case "approval.created":
    case "approval.decided":
    case "approval.expired":
    case "approval.cancelled":
    case "approval.superseded": {
      return applyApprovalEvent(prev, session, event, payload as ApprovalEventPayload);
    }

    case "assistant.gate": {
      return applyPolicyGateEvent(prev, session, event, payload);
    }

    case "write.effect": {
      const effect = writeEffectFromEvent(prev, event, payload, session.novelId);
      if (!effect) return prev;
      return { ...prev, writeEffects: { ...prev.writeEffects, [effect.id]: effect } };
    }

    case "write.effect.undone": {
      return applyWriteEffectUndoneEvent(prev, event, payload);
    }

    case "interaction.changed": {
      return applyInteractionChanged(
        prev,
        payload as InteractionChangedPayload,
        { scopeType: undefined, scopeId: undefined, sessionId: session.id },
      );
    }

    case "question.changed": {
      const question = payload as UserQuestion;
      if (
        !question ||
        typeof question.id !== "string" ||
        question.session_id !== session.id
      ) {
        return prev;
      }
      const existing = prev.questions[question.id];
      if (existing && existing.revision > question.revision) return prev;
      return {
        ...prev,
        questions: { ...prev.questions, [question.id]: question },
      };
    }

    default:
      // 未知 durable 事件一律推进游标（default durable），但不改业务状态。
      return prev;
  }
}

function mergeRunFromEvent(
  session: SessionSyncState,
  event: SessionEventEnvelope,
  payload: RunEventPayload,
): AgentRun | null {
  const runId =
    typeof payload.run_id === "string" ? payload.run_id : event.run_id ?? null;
  if (!runId) return null;
  const existing = session.run && session.run.id === runId ? session.run : null;
  const status: RunStatus =
    (typeof payload.status === "string" ? (payload.status as RunStatus) : null) ??
    (event.type === "run.cancelling"
      ? "cancelling"
      : event.type === "run.waiting_approval"
        ? "waiting_approval"
        : "running");
  const merged: AgentRun = {
    ...(existing ?? {}),
    ...payload,
    id: runId,
    status,
    session_id: existing?.session_id ?? session.id,
    novel_id: existing?.novel_id ?? session.novelId,
    thread_key: existing?.thread_key ?? session.threadKey,
    user_id: existing?.user_id ?? session.userId,
    inbox_id: payload.inbox_id ?? existing?.inbox_id ?? null,
  };
  return merged;
}

function finalizePlanForTerminal(
  plan: SessionPlanState | null,
  runId: string | null,
): SessionPlanState | null {
  if (!plan) return null;
  if (runId && plan.runId && plan.runId !== runId) return plan;
  const items = Array.isArray(plan.plan.items)
    ? plan.plan.items.map((item) =>
        item && item.status === "active" ? { ...item, status: "pending" } : item,
      )
    : plan.plan.items;
  return { ...plan, plan: { ...plan.plan, items } };
}

/**
 * 5.1 等价：后端 run 终态收口时会把本 run 的 plan_snapshot artifact 里
 * 仍为 active 的项降为 pending（见 agent_plan_snapshot.settle_plan_snapshots），
 * 但不会再发一条 artifact 事件。live 若只在 session.plan 上收口而不更新
 * artifacts，重取 snapshot 后 store 就会和 live 不一致。这里按同一规则
 * 同步 artifacts 内的 plan payload（只动本 run 的快照，其它 run 保留）。
 */
function settlePlanArtifactsForRun(
  artifacts: AgentArtifact[],
  runId: string | null,
): AgentArtifact[] {
  let changed = false;
  const next = artifacts.map((artifact) => {
    if (artifact.kind !== PLAN_SNAPSHOT_ARTIFACT_KIND) return artifact;
    if (runId && artifact.run_id && artifact.run_id !== runId) return artifact;
    const payload = asRecord(artifact.payload);
    const plan = payload.plan;
    if (!isRecord(plan) || !Array.isArray(plan.items)) return artifact;
    const hasActive = plan.items.some(
      (item) => isRecord(item) && item.status === "active",
    );
    if (!hasActive) return artifact;
    changed = true;
    return {
      ...artifact,
      payload: {
        ...payload,
        plan: {
          ...plan,
          items: plan.items.map((item) =>
            isRecord(item) && item.status === "active"
              ? { ...item, status: "pending" }
              : item,
          ),
        },
      } as JsonValue,
    };
  });
  return changed ? next : artifacts;
}

function artifactFromToolEvent(
  session: SessionSyncState,
  event: SessionEventEnvelope,
  payload: Record<string, unknown>,
): AgentArtifact | null {
  const cardId = payload.cardId;
  const kind = payload.kind;
  const artifactId =
    typeof payload.artifact_id === "string" && payload.artifact_id
      ? payload.artifact_id
      : typeof payload.artifactId === "string" && payload.artifactId
        ? payload.artifactId
        : cardId;
  if (
    typeof artifactId !== "string" ||
    !artifactId ||
    typeof kind !== "string" ||
    !kind
  ) {
    return null;
  }
  const artifactPayload = (payload.payload ?? {}) as JsonValue;
  const targetVersion = payload.target_version;
  return {
    id: artifactId,
    session_id: session.id,
    run_id:
      typeof payload.run_id === "string" && payload.run_id
        ? payload.run_id
        : event.run_id,
    message_id:
      typeof payload.message_id === "string" ? payload.message_id : null,
    kind,
    payload: artifactPayload,
    target_key: typeof payload.target_key === "string" ? payload.target_key : null,
    target_version:
      typeof targetVersion === "string" || typeof targetVersion === "number"
        ? targetVersion
        : null,
    status:
      typeof payload.status === "string"
        ? payload.status
        : kind === PLAN_SNAPSHOT_ARTIFACT_KIND
          ? "read_only"
          : "draft",
    adopted_at: typeof payload.adopted_at === "string" ? payload.adopted_at : null,
    created_at:
      typeof payload.created_at === "string" ? payload.created_at : event.created_at,
    origin: typeof payload.origin === "string" ? payload.origin : "runtime",
    stale: payload.stale === true,
    adoptable: payload.adoptable === true,
  };
}

function eventToApproval(
  existing: AgentApproval | undefined,
  event: SessionEventEnvelope,
  session: SessionSyncState,
  payload: ApprovalEventPayload,
): AgentApproval | null {
  const id =
    (typeof payload.approval_id === "string" ? payload.approval_id : null) ??
    existing?.id ??
    null;
  if (!id) return null;
  const status = isApprovalStatus(payload.status)
    ? payload.status
    : existing?.status ?? "pending";
  const origin = payload.origin ?? existing?.origin ?? null;
  const targetVersions =
    payload.target_versions_json !== undefined
      ? parseJsonValue(payload.target_versions_json, {})
      : existing?.target_versions ?? {};
  const approval: AgentApproval = {
    ...(existing ?? {
      id,
      user_id: session.userId,
      novel_id: session.novelId,
      thread_key: session.threadKey,
      session_id: session.id,
      message_id: null,
      run_id: null,
      tool_call_id: null,
      tool_name: null,
      args: {},
      preview: {},
      args_hash: null,
      preview_hash: null,
      human_only: false,
      origin: null,
      legacy_status: null,
      expires_at: null,
      created_at: null,
      decided_at: null,
      decided_by: null,
      tool_policy_hash: null,
      binding_hash: null,
      supersedes_approval_id: null,
      superseded_by_approval_id: null,
      superseded_at: null,
    }),
    status,
    is_pending: status === "pending",
    origin,
    user_id: payload.user_id ?? existing?.user_id ?? session.userId,
    novel_id: payload.novel_id ?? existing?.novel_id ?? null,
    thread_key: payload.thread_key ?? existing?.thread_key ?? null,
    session_id: payload.session_id ?? existing?.session_id ?? session.id,
    message_id: payload.message_id ?? existing?.message_id ?? null,
    run_id: payload.run_id ?? existing?.run_id ?? event.run_id ?? null,
    tool_call_id: payload.tool_call_id ?? existing?.tool_call_id ?? null,
    tool_name: payload.tool_name ?? existing?.tool_name ?? null,
    args_hash: payload.args_hash ?? existing?.args_hash ?? null,
    preview_hash: payload.preview_hash ?? existing?.preview_hash ?? null,
    human_only: payload.human_only ?? existing?.human_only ?? false,
    expires_at: payload.expires_at ?? existing?.expires_at ?? null,
    created_at: payload.created_at ?? existing?.created_at ?? null,
    decided_at: payload.decided_at ?? existing?.decided_at ?? null,
    decided_by: payload.decided_by ?? existing?.decided_by ?? null,
    target_versions: targetVersions,
    tool_policy_hash: payload.tool_policy_hash ?? existing?.tool_policy_hash ?? null,
    binding_hash: payload.binding_hash ?? existing?.binding_hash ?? null,
    supersedes_approval_id:
      payload.supersedes_approval_id ?? existing?.supersedes_approval_id ?? null,
    superseded_by_approval_id:
      payload.superseded_by_approval_id ??
      existing?.superseded_by_approval_id ??
      null,
    superseded_at: payload.superseded_at ?? existing?.superseded_at ?? null,
    actionable:
      status === "pending" && origin === "runtime" && !session.readOnly,
  };
  return approval;
}

function applyApprovalEvent(
  prev: AssistantSyncState,
  session: SessionSyncState,
  event: SessionEventEnvelope,
  payload: ApprovalEventPayload,
): AssistantSyncState {
  const existingId =
    typeof payload.approval_id === "string" ? payload.approval_id : null;
  const approval = eventToApproval(
    existingId ? prev.approvals[existingId] : undefined,
    event,
    session,
    payload,
  );
  if (!approval) return prev;
  return {
    ...prev,
    approvals: { ...prev.approvals, [approval.id]: approval },
  };
}

/**
 * 3.5：interaction_* command 的回执 result 含服务端权威终态/修订/最终文本（事件只带
 * 元数据，不带正文）。收到 command_receipt 时用 result 立即补齐当前 interaction，
 * 避免要等下一份 snapshot 才显示“已按修改后的内容记住”的终稿。
 */
export function applyInteractionCommandReceipt(
  interactions: Record<string, AgentInteraction>,
  receipt: CommandReceipt,
): Record<string, AgentInteraction> {
  const commandType =
    typeof receipt.command_type === "string"
      ? receipt.command_type
      : typeof receipt.type === "string"
        ? receipt.type
        : "";
  if (!commandType.startsWith("interaction_")) return interactions;
  const raw = (receipt as unknown as { result?: unknown }).result;
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return interactions;
  const result = raw as Record<string, unknown>;
  const id =
    typeof result.interaction_id === "string" && result.interaction_id
      ? result.interaction_id
      : null;
  if (!id) return interactions;
  const existing = interactions[id];
  if (!existing) return interactions; // 没有快照上下文时不凭空造交互
  const status = isInteractionStatus(result.status)
    ? result.status
    : existing.status;
  const nextPayload =
    typeof result.final_text === "string"
      ? {
          ...(existing.payload &&
          typeof existing.payload === "object" &&
          !Array.isArray(existing.payload)
            ? (existing.payload as Record<string, unknown>)
            : {}),
          final_text: result.final_text,
        }
      : existing.payload;
  const next: AgentInteraction = {
    ...existing,
    status,
    is_pending: status === "pending",
    revision:
      typeof result.revision === "number" ? result.revision : existing.revision,
    decided_at:
      typeof result.decided_at === "string"
        ? result.decided_at
        : existing.decided_at,
    decided_by:
      typeof result.decided_by === "string"
        ? result.decided_by
        : result.decided_by === null
          ? null
          : existing.decided_by,
    superseded_by_id:
      typeof result.superseded_by_id === "string"
        ? result.superseded_by_id
        : result.superseded_by_id === null
          ? null
          : existing.superseded_by_id,
    payload: nextPayload,
  };
  return {...interactions, [id]: next};
}

/**
 * 3.4：用 approve/deny 回执里的服务端 status/outcome 立即翻授权卡；没有回执说明
 * 时不动 state，交给事件/snapshot。旧卡被 superseded 时 replacement id 来自服务端
 * （新卡正文与 supersedes 关系需刷新 snapshot 才能补全）。
 */
/**
 * 3.1：auth 命令回执先到（scope grants.changed 随后）——书级档位立即用回执的
 * 服务端 tier，旧 allow_all 归一为 allow_book；不本地猜测升级资格。
 */
export function applyAuthCommandReceipt(
  books: AssistantSyncState["books"],
  receipt: CommandReceipt,
): AssistantSyncState["books"] {
  const patch = authReceiptPatch(receipt);
  if (!patch || !patch.novelId || !patch.tier) return books;
  const book = books[patch.novelId];
  if (!book) return books;
  if (
    book.grants.tier === patch.tier &&
    book.grants.raw_tier === patch.tier &&
    book.grants.configured
  ) {
    return books;
  }
  return {
    ...books,
    [patch.novelId]: {
      ...book,
      grants: {
        ...book.grants,
        tier: patch.tier,
        raw_tier: patch.tier,
        configured: true,
        legacy_mapped: false,
      },
    },
  };
}

export function applyApprovalCommandReceipt(
  approvals: Record<string, AgentApproval>,
  receipt: CommandReceipt,
): Record<string, AgentApproval> {
  const patch = approvalReceiptPatch(receipt);
  if (!patch) return approvals;
  const existing = approvals[patch.approvalId];
  if (!existing) return approvals;
  const status = isApprovalStatus(patch.status) ? patch.status : existing.status;
  const next: AgentApproval = {
    ...existing,
    status,
    is_pending: status === "pending",
    actionable: status === "pending" ? existing.actionable : false,
    decided_at:
      patch.decidedAt !== undefined ? patch.decidedAt : existing.decided_at,
    decided_by:
      patch.decidedBy !== undefined ? patch.decidedBy : existing.decided_by,
    superseded_by_approval_id:
      patch.replacementApprovalId ?? existing.superseded_by_approval_id,
  };
  return { ...approvals, [patch.approvalId]: next };
}

function applyInteractionChanged(
  prev: AssistantSyncState,
  payload: InteractionChangedPayload,
  context: { scopeType?: ScopeType; scopeId?: string; sessionId?: string },
): AssistantSyncState {
  const id = payload.interaction_id;
  if (typeof id !== "string" || !id) return prev;
  const existing = prev.interactions[id];
  const status = isInteractionStatus(payload.status)
    ? payload.status
    : existing?.status ?? "pending";
  const interaction: AgentInteraction = {
    ...(existing ?? {
      id,
      user_id: null,
      novel_id: null,
      session_id: null,
      kind: null,
      payload: null,
      source_message_id: null,
      source_run_id: null,
      consent_kind: null,
      consent_message_id: null,
      target_key: null,
      created_at: null,
      updated_at: null,
      decided_at: null,
      decided_by: null,
      superseded_by_id: null,
      revision: 0,
    }),
    kind:
      typeof payload.kind === "string" ? payload.kind : existing?.kind ?? null,
    status,
    is_pending: status === "pending",
    novel_id:
      payload.novel_id !== undefined
        ? payload.novel_id
        : existing?.novel_id ?? null,
    session_id:
      payload.session_id !== undefined
        ? payload.session_id
        : existing?.session_id ?? context.sessionId ?? null,
    target_key:
      payload.target_key !== undefined
        ? payload.target_key
        : existing?.target_key ?? null,
    updated_at:
      payload.updated_at !== undefined
        ? payload.updated_at
        : existing?.updated_at ?? null,
    decided_at:
      payload.decided_at !== undefined
        ? payload.decided_at
        : existing?.decided_at ?? null,
    decided_by:
      payload.decided_by !== undefined
        ? payload.decided_by
        : existing?.decided_by ?? null,
    superseded_by_id:
      payload.superseded_by_id !== undefined
        ? payload.superseded_by_id
        : existing?.superseded_by_id ?? null,
    revision:
      typeof payload.revision === "number"
        ? payload.revision
        : existing?.revision ?? 0,
    user_id:
      existing?.user_id ??
      (context.scopeType === "user" ? context.scopeId ?? null : null),
  };
  return { ...prev, interactions: { ...prev.interactions, [id]: interaction } };
}

// ── 暂态槽位 ──────────────────────────────────────────────────────────

function transientOverlayKey(runId: string, attemptId: string | null): string {
  return `${runId}:${attemptId ?? ""}`;
}

function clearLiveProcessForRun(
  state: AssistantSyncState,
  sessionId: string,
  runId: string | null,
): AssistantSyncState {
  if (!runId) return state;
  const byRun = state.liveProcesses?.[sessionId];
  if (!byRun || !byRun[runId]) return state;
  const nextByRun = { ...byRun };
  delete nextByRun[runId];
  const nextAll = { ...(state.liveProcesses ?? {}) };
  if (Object.keys(nextByRun).length > 0) nextAll[sessionId] = nextByRun;
  else delete nextAll[sessionId];
  return { ...state, liveProcesses: nextAll };
}

function applyLiveProcessFrame(
  state: AssistantSyncState,
  frame: TransientFrame,
): AssistantSyncState {
  const type = frame.type;
  if (
    type !== "assistant.thinking" &&
    type !== "assistant.text_delta" &&
    type !== "tool.step_started" &&
    type !== "tool.step_finished" &&
    type !== "tool.progress"
  ) {
    return state;
  }
  const session = state.sessions[frame.session_id];
  if (!session || !session.run || session.run.id !== frame.run_id) return state;
  const previous =
    state.liveProcesses?.[session.id]?.[frame.run_id] ?? null;
  if (type === "assistant.text_delta" && !previous) return state;
  const payload = asRecord(frame.payload);
  if (type === "assistant.thinking" && !String(payload.text ?? "")) return state;
  if (type === "assistant.text_delta" && previous) {
    if (!previous.items.some((it) => it.kind === "thinking" && it.running)) {
      return state;
    }
  }
  const startedAt = previous?.startedAt ?? frame.created_at ?? null;
  let items = previous ? [...previous.items] : [];
  const clearThinkingRunning = (skip?: string) => {
    let changed = false;
    items = items.map((it) => {
      if (it.kind !== "thinking" || !it.running || it.nodeId === skip) {
        return it;
      }
      changed = true;
      return { ...it, running: false };
    });
    return changed;
  };

  if (type === "assistant.thinking") {
    const text = String(payload.text ?? "");
    const last = items[items.length - 1];
    const payloadNodeId =
      typeof payload.nodeId === "string" && payload.nodeId
        ? payload.nodeId
        : undefined;
    const payloadOrderKey =
      typeof payload.orderKey === "string" && payload.orderKey
        ? payload.orderKey
        : undefined;
    const continues =
      last?.kind === "thinking" &&
      (!payloadNodeId || payloadNodeId === last.nodeId);
    items = items.map((it) =>
      it.kind === "thinking" && it.running && it !== last
        ? { ...it, running: false }
        : it,
    );
    if (continues) {
      items[items.length - 1] = {
        ...last,
        text: (last.text ?? "") + text,
        ...(payloadOrderKey ? { orderKey: payloadOrderKey } : {}),
        running: true,
      };
    } else {
      items.push({
        kind: "thinking",
        nodeId:
          payloadNodeId ??
          `thinking:${frame.run_id}:${frame.attempt_id ?? ""}:${frame.seq}`,
        orderKey:
          payloadOrderKey ?? String(items.length).padStart(8, "0"),
        text,
        running: true,
      });
    }
  } else if (type === "assistant.text_delta") {
    clearThinkingRunning();
  } else if (type === "tool.progress") {
    // 共享阶段帧只更新当前运行中工具节点；不建新节点、不持久化、不拉快照。
    const stepId = typeof payload.stepId === "string" ? payload.stepId : "";
    const toolCallId =
      typeof payload.tool_call_id === "string" ? payload.tool_call_id : "";
    const label =
      typeof payload.label === "string"
        ? payload.label.replace(/\s+/g, " ").trim().slice(0, 120)
        : "";
    if (!label) return state;
    const index = items.findIndex(
      (it) =>
        it.kind === "tool" &&
        it.running === true &&
        ((stepId && it.stepId === stepId) ||
          (toolCallId && it.toolCallId === toolCallId)),
    );
    if (index < 0) return state;
    const current = items[index] as ProcessItem;
    items[index] = { ...current, label };
  } else if (type === "tool.step_started" || type === "tool.step_finished") {
    const stepId = String(payload.stepId ?? `step-${frame.seq}`);
    const toolCallId =
      typeof payload.tool_call_id === "string" ? payload.tool_call_id : null;
    let index = items.findIndex(
      (it) =>
        it.kind === "tool" &&
        (it.stepId === stepId ||
          (toolCallId !== null && it.toolCallId === toolCallId)),
    );
    const finished = type === "tool.step_finished";
    const tool = String(payload.tool ?? "");
    const payloadNodeId =
      typeof payload.nodeId === "string" && payload.nodeId
        ? payload.nodeId
        : undefined;
    const payloadOrderKey =
      typeof payload.orderKey === "string" && payload.orderKey
        ? payload.orderKey
        : undefined;
    if (index < 0 && payloadNodeId) {
      index = items.findIndex(
        (it) => it.kind === "tool" && it.nodeId === payloadNodeId,
      );
    }
    if (index < 0) {
      items.push({
        kind: "tool",
        nodeId:
          payloadNodeId ??
          `tool:${frame.run_id}:${stepId || toolCallId || String(frame.seq)}`,
        orderKey:
          payloadOrderKey ?? String(items.length).padStart(8, "0"),
        stepId,
        tool,
        ...(toolCallId ? { toolCallId } : {}),
        running: !finished,
      });
      index = items.length - 1;
    }
    const current = items[index] as ProcessItem;
    if (!current || current.kind !== "tool") return state;
    const rawArgs = payload.args;
    const args =
      typeof rawArgs === "string"
        ? rawArgs.slice(0, 600)
        : rawArgs && typeof rawArgs === "object"
          ? JSON.stringify(rawArgs).slice(0, 600)
          : undefined;
    const noteRaw = payload.resultNote ?? payload.note;
    const nextTool: ProcessItem = {
      ...current,
      ...(payloadNodeId ? { nodeId: payloadNodeId } : {}),
      ...(payloadOrderKey ? { orderKey: payloadOrderKey } : {}),
      ...(tool ? { tool } : {}),
      ...(toolCallId ? { toolCallId } : {}),
      ...(typeof payload.label === "string" && payload.label
        ? { label: payload.label }
        : {}),
      ...(typeof noteRaw === "string" ? { note: noteRaw.slice(0, 2000) } : {}),
      ...(args ? { args } : {}),
      ...(typeof payload.ok === "boolean" ? { ok: payload.ok } : {}),
      ...(Array.isArray(payload.apiCalls)
        ? { apiCalls: payload.apiCalls }
        : {}),
      running: finished ? false : true,
    };
    items[index] = nextTool;
    clearThinkingRunning();
  }
  const liveProcess: SessionLiveProcess = {
    runId: frame.run_id,
    startedAt,
    items,
  };
  return {
    ...state,
    liveProcesses: {
      ...(state.liveProcesses ?? {}),
      [session.id]: { [frame.run_id]: liveProcess },
    },
  };
}

function applyTransientFrame(
  prev: AssistantSyncState,
  frame: TransientFrame,
): AssistantSyncState {
  if (prev.required) return prev;
  const payload = asRecord(frame.payload);
  const uiEffectId =
    frame.type === "assistant.effect" ? uiEffectEntryId(frame) : null;
  // 同一个瞬态 effect 可能被乱序/重复 dispatch（例如重连）；重复帧是完全 no-op。
  if (uiEffectId && (prev.uiEffects ?? []).some((item) => item.id === uiEffectId)) {
    return prev;
  }
  const slot = prev.transient[frame.session_id] ?? {};
  const key = transientOverlayKey(frame.run_id, frame.attempt_id);
  const existing = slot[key];
  const overlay: TransientAttemptOverlay = existing ?? {
    runId: frame.run_id,
    attemptId: frame.attempt_id,
    messageId: frame.message_id,
    textSegments: {},
    thinkingSegments: {},
    lastSeq: -1,
    lastType: null,
    updatedAt: frame.created_at,
  };
  const next: TransientAttemptOverlay = {
    ...overlay,
    messageId: frame.message_id ?? overlay.messageId,
    lastSeq: Math.max(overlay.lastSeq, frame.seq),
    lastType: frame.type,
    updatedAt: frame.created_at,
    // 必须复制 segment map：reducer 不能改写旧 state 的嵌套对象。
    textSegments: { ...overlay.textSegments },
    thinkingSegments: { ...overlay.thinkingSegments },
  };
  if (frame.type === "assistant.text_delta" || frame.type === "assistant.thinking") {
    const text = typeof payload.text === "string" ? payload.text : "";
    const bucket =
      frame.type === "assistant.thinking"
        ? next.thinkingSegments
        : next.textSegments;
    const segmentKey = String(frame.offset);
    const current = bucket[segmentKey];
    if (!current || text.length >= current.text.length) {
      bucket[segmentKey] = {
        offset: frame.offset,
        text,
        seq: frame.seq,
        updatedAt: frame.created_at,
      };
    }
  }
  const nextSlot: SessionTransientSlot = { ...slot, [key]: next };
  const nextState: AssistantSyncState = {
    ...prev,
    transient: { ...prev.transient, [frame.session_id]: nextSlot },
  };
  const withLive = applyLiveProcessFrame(nextState, frame);
  if (frame.type !== "assistant.effect" || !uiEffectId) return withLive;

  const action = typeof payload.action === "string" ? payload.action : "";
  if (!action) return withLive;
  const entry: AssistantUiEffect = {
    id: uiEffectId,
    sessionId: frame.session_id,
    runId: frame.run_id,
    attemptId: frame.attempt_id,
    seq: frame.seq,
    action,
    domain: typeof payload.domain === "string" ? payload.domain : "",
    target: typeof payload.target === "string" ? payload.target : null,
    description:
      typeof payload.description === "string" ? payload.description : null,
    createdAt: frame.created_at,
  };
  const nextEffects = [...(prev.uiEffects ?? []), entry].sort(
    (a, b) =>
      a.seq - b.seq ||
      a.createdAt.localeCompare(b.createdAt) ||
      a.id.localeCompare(b.id),
  );
  return {
    ...withLive,
    uiEffects: nextEffects.slice(-UI_EFFECT_HISTORY_LIMIT),
  };
}

function clearTransientForAttempt(
  state: AssistantSyncState,
  sessionId: string,
  runId: string | null,
  attemptId: string | null,
): AssistantSyncState {
  const slot = state.transient[sessionId];
  if (!slot) return state;
  let changed = false;
  const nextSlot: SessionTransientSlot = {};
  for (const [key, overlay] of Object.entries(slot)) {
    const matchesRun = runId !== null && overlay.runId === runId;
    const matchesAttempt =
      attemptId !== null && overlay.attemptId === attemptId;
    if (matchesAttempt || (attemptId === null && matchesRun)) {
      changed = true;
      continue;
    }
    nextSlot[key] = overlay;
  }
  if (!changed) return state;
  if (Object.keys(nextSlot).length === 0) {
    return { ...state, transient: omitRecordKey(state.transient, sessionId) };
  }
  return { ...state, transient: { ...state.transient, [sessionId]: nextSlot } };
}

function clearTransientForRun(
  state: AssistantSyncState,
  sessionId: string,
  runId: string | null,
): AssistantSyncState {
  if (!runId) return state;
  const slot = state.transient[sessionId];
  if (!slot) return state;
  let changed = false;
  const nextSlot: SessionTransientSlot = {};
  for (const [key, overlay] of Object.entries(slot)) {
    if (overlay.runId === runId) {
      changed = true;
      continue;
    }
    nextSlot[key] = overlay;
  }
  if (!changed) return state;
  if (Object.keys(nextSlot).length === 0) {
    return { ...state, transient: omitRecordKey(state.transient, sessionId) };
  }
  return { ...state, transient: { ...state.transient, [sessionId]: nextSlot } };
}

// ── session 事件入口（去重 / 乱序缓冲 / 游标） ─────────────────────────

function applyOneSessionEvent(
  prev: AssistantSyncState,
  event: SessionEventEnvelope,
): AssistantSyncState {
  let state = applySessionEventPayload(prev, event);
  const session = state.sessions[event.session_id];
  if (!session) return state;
  const next: SessionSyncState = {
    ...session,
    cursor: { session_id: event.session_id, session_seq: event.session_seq },
    pendingEvents: omitKey(session.pendingEvents, event.session_seq),
  };
  return withSession(state, next);
}

/** 排空当前游标之后连续缓冲的 session 事件（快照/页边界补齐后调用）。 */
function drainSessionBuffered(
  state: AssistantSyncState,
  sessionId: string,
): AssistantSyncState {
  let next = state;
  for (;;) {
    const session = next.sessions[sessionId];
    if (!session) break;
    const buffered = session.pendingEvents[session.cursor.session_seq + 1];
    if (!buffered) break;
    next = applyOneSessionEvent(next, buffered);
  }
  return next;
}

/** 排空当前 scope 游标之后连续缓冲的 scope 事件。 */
function drainScopeBuffered(
  state: AssistantSyncState,
  scopeType: ScopeType,
  scopeId: string,
): AssistantSyncState {
  let next = state;
  for (;;) {
    const holder =
      scopeType === "user"
        ? next.users[scopeId]
        : scopeType === "book"
          ? next.books[scopeId]
          : next.threads[scopeId];
    if (!holder) break;
    const buffered = holder.pendingScopeEvents[holder.scopeCursor.scope_seq + 1];
    if (!buffered) break;
    next = applyOneScopeEvent(next, buffered);
  }
  return next;
}

function applySessionEvent(
  prev: AssistantSyncState,
  event: SessionEventEnvelope,
): AssistantSyncState {
  if (prev.required) return prev;
  // legacy 暂态行不占游标、不进历史。
  if (event.durable === false || isTransientSessionEventType(event.type)) return prev;
  const session = prev.sessions[event.session_id];
  if (!session) return prev;
  if (
    event.cursor &&
    (event.cursor.session_id !== event.session_id ||
      event.cursor.session_seq !== event.session_seq)
  ) {
    return prev;
  }
  const cursorSeq = sessionCursorSeq(session);
  if (event.session_seq <= cursorSeq) return prev;
  if (event.session_seq > cursorSeq + 1) {
    if (session.pendingEvents[event.session_seq]) return prev;
    return withSession(prev, {
      ...session,
      pendingEvents: {
        ...session.pendingEvents,
        [event.session_seq]: event,
      },
    });
  }
  let state = applyOneSessionEvent(prev, event);
  // 排空缓冲中紧邻的后续事件（乱序到达后补齐顺序）。
  for (;;) {
    const current = state.sessions[event.session_id];
    if (!current) break;
    const nextSeq = current.cursor.session_seq + 1;
    const buffered = current.pendingEvents[nextSeq];
    if (!buffered) break;
    state = applyOneSessionEvent(state, buffered);
  }
  return state;
}

function applySessionEventsPage(
  prev: AssistantSyncState,
  page: SessionEventsPage,
): AssistantSyncState {
  if (prev.required) return prev;
  if (page.snapshot_required) {
    return requireRefresh(prev, {
      target: "snapshot",
      reason: page.reason ?? "session_cursor_stale",
      sessionId: page.session_id,
      afterSeq: page.after_seq,
      latestSeq: page.latest_seq,
    });
  }
  const session = prev.sessions[page.session_id];
  if (!session) return prev;
  const cursorSeq = sessionCursorSeq(session);
  if (page.latest_seq < cursorSeq) {
    return requireRefresh(prev, {
      target: "snapshot",
      reason: "session_cursor_stale",
      sessionId: page.session_id,
      afterSeq: cursorSeq,
      latestSeq: page.latest_seq,
    });
  }
  if (page.after_seq > cursorSeq) {
    // 这一页从我们尚未消费的序号之后才开始的 → 中间那段没拿到。
    return requireRefresh(prev, {
      target: "snapshot",
      reason: "session_cursor_stale",
      sessionId: page.session_id,
      afterSeq: cursorSeq,
      latestSeq: page.latest_seq,
    });
  }
  let state = prev;
  for (const event of page.events) {
    if (event.session_id !== page.session_id) {
      return requireRefresh(state, {
        target: "snapshot",
        reason: "session_cursor_stale",
        sessionId: page.session_id,
        afterSeq: cursorSeq,
        latestSeq: page.latest_seq,
      });
    }
    if (event.session_seq <= sessionCursorSeq(state.sessions[page.session_id])) {
      continue;
    }
    state = applySessionEvent(state, event);
    if (state.required) return state;
  }
  const after = state.sessions[page.session_id];
  if (!after) return state;
  if (after.cursor.session_seq < page.next_after_seq) {
    return requireRefresh(state, {
      target: "snapshot",
      reason: "session_cursor_stale",
      sessionId: page.session_id,
      afterSeq: after.cursor.session_seq,
      latestSeq: page.latest_seq,
    });
  }
  if (!page.has_more) {
    const buffered = sortedPendingSeqs(after.pendingEvents, after.cursor.session_seq);
    if (buffered.length > 0 && buffered[0]! > after.cursor.session_seq + 1) {
      return requireRefresh(state, {
        target: "snapshot",
        reason: "session_cursor_stale",
        sessionId: page.session_id,
        afterSeq: after.cursor.session_seq,
        latestSeq: page.latest_seq,
      });
    }
  }
  return state;
}

// ── scope 事件入口 ────────────────────────────────────────────────────

function getScopeCursor(
  state: AssistantSyncState,
  event: ScopeEventEnvelope,
): ScopeCursor | null {
  if (event.scope_type === "user") return state.users[event.scope_id]?.scopeCursor ?? null;
  if (event.scope_type === "book") return state.books[event.scope_id]?.scopeCursor ?? null;
  return state.threads[event.scope_id]?.scopeCursor ?? null;
}

function applyScopedCursor(
  state: AssistantSyncState,
  event: ScopeEventEnvelope,
): AssistantSyncState {
  const cursor: ScopeCursor = {
    scope_type: event.scope_type,
    scope_id: event.scope_id,
    scope_seq: event.scope_seq,
  };
  if (event.scope_type === "user") {
    const user = state.users[event.scope_id];
    if (!user) return state;
    return withUser(state, {
      ...user,
      scopeCursor: cursor,
      pendingScopeEvents: omitKey(user.pendingScopeEvents, event.scope_seq),
    });
  }
  if (event.scope_type === "book") {
    const book = state.books[event.scope_id];
    if (!book) return state;
    return withBook(state, {
      ...book,
      scopeCursor: cursor,
      pendingScopeEvents: omitKey(book.pendingScopeEvents, event.scope_seq),
    });
  }
  const thread = state.threads[event.scope_id];
  if (!thread) return state;
  return withThread(state, {
    ...thread,
    scopeCursor: cursor,
    pendingScopeEvents: omitKey(thread.pendingScopeEvents, event.scope_seq),
  });
}

function applyFenceChanged(
  prev: AssistantSyncState,
  event: ScopeEventEnvelope,
  payload: FenceChangedPayload,
): AssistantSyncState {
  const scopeType = payload.scope_type ?? event.scope_type;
  const scopeId = payload.scope_id ?? event.scope_id;
  const generation = pickNumber(payload.generation) ?? 0;
  const active = payload.active === true || payload.status === "active";
  const fenceId = typeof payload.fence_id === "string" ? payload.fence_id : null;
  const makeFence = (existing: MaintenanceFenceState | null): MaintenanceFenceState | null => {
    if (!active) {
      if (existing && (fenceId === null || existing.id === fenceId)) return null;
      return existing;
    }
    if (!fenceId) return existing;
    return {
      id: fenceId,
      scopeType,
      scopeId,
      kind: typeof payload.kind === "string" ? payload.kind : existing?.kind ?? "",
      generation,
      status: typeof payload.status === "string" ? payload.status : "active",
      startedAt:
        typeof payload.started_at === "string"
          ? payload.started_at
          : existing?.startedAt ?? null,
      finishedAt:
        typeof payload.finished_at === "string" ? payload.finished_at : null,
      owner: typeof payload.owner === "string" ? payload.owner : existing?.owner ?? null,
    };
  };
  if (scopeType === "user") {
    const user = prev.users[scopeId];
    if (!user) return prev;
    return withUser(prev, {
      ...user,
      activeFence: makeFence(user.activeFence),
      maintenanceGeneration: Math.max(user.maintenanceGeneration, generation),
    });
  }
  if (scopeType === "book") {
    const book = prev.books[scopeId];
    if (!book) return prev;
    return withBook(prev, {
      ...book,
      activeFence: makeFence(book.activeFence),
      maintenanceGeneration: Math.max(book.maintenanceGeneration, generation),
    });
  }
  return prev;
}

function applyAccountStateChanged(
  prev: AssistantSyncState,
  event: ScopeEventEnvelope,
  payload: AccountStateChangedPayload,
): AssistantSyncState {
  if (event.scope_type !== "user") return prev;
  const user = prev.users[event.scope_id];
  if (!user) return prev;
  const existing = user.accountState;
  const deleted = payload.deleted ?? existing?.deleted ?? false;
  const cleanupStatus = asCleanupStatus(
    payload.cleanup_status !== undefined
      ? payload.cleanup_status
      : existing?.cleanup_status ?? null,
  );
  const accountState: AccountState = {
    user_id: payload.user_id ?? event.scope_id,
    deleted,
    deleted_at:
      payload.deleted_at !== undefined
        ? payload.deleted_at
        : existing?.deleted_at ?? null,
    cleanup_status: cleanupStatus,
    cleanup_attempts:
      payload.cleanup_attempts ?? existing?.cleanup_attempts ?? 0,
    last_error:
      payload.last_error !== undefined
        ? payload.last_error
        : existing?.last_error ?? null,
    signal_version: payload.signal_version ?? existing?.signal_version ?? 0,
    updated_at:
      payload.occurred_at ??
      event.created_at ??
      existing?.updated_at ??
      null,
    needs_cleanup: deleted && cleanupStatus !== "done",
    cleanup_done: deleted && cleanupStatus === "done",
  };
  return withUser(prev, { ...user, accountState });
}

function applyQueueChanged(
  thread: ThreadSyncState,
  payload: ThreadQueueChangedPayload,
): ThreadSyncState {
  const inboxId = payload.inbox_id;
  if (typeof inboxId !== "string" || !inboxId) return thread;
  const items = [...thread.queue.items];
  const index = items.findIndex((item) => item.id === inboxId);
  const existing = index >= 0 ? items[index] : undefined;
  const terminal =
    payload.status === "removed" ||
    payload.status === "consumed" ||
    payload.action === "removed" ||
    payload.action === "consumed" ||
    payload.action === "purged_invalid_target";
  if (terminal) {
    if (index < 0) return thread;
    items.splice(index, 1);
    return { ...thread, queue: { ...thread.queue, items } };
  }
  const status: QueueItemStatus =
    payload.status ??
    existing?.status ??
    "queued";
  const statusReason: QueueReason | null =
    payload.status_reason !== undefined
      ? asQueueReason(payload.status_reason, existing?.status_reason ?? null)
      : existing?.status_reason ?? null;
  const nextItem: StoredQueueItem = {
    ...(existing ?? {
      id: inboxId,
      session_id:
        typeof payload.session_id === "string"
          ? payload.session_id
          : thread.currentSessionId ?? "",
      request_id: null,
      position: payload.position ?? 0,
      status,
      status_reason: statusReason,
      run_id: payload.run_id ?? null,
      maintenance_generation: payload.maintenance_generation,
      payloadLoaded: false,
    }),
    status,
    status_reason: statusReason,
    position: payload.position ?? existing?.position ?? 0,
    session_id:
      typeof payload.session_id === "string"
        ? payload.session_id
        : existing?.session_id ?? "",
    run_id:
      payload.run_id !== undefined ? payload.run_id : existing?.run_id ?? null,
    maintenance_generation:
      payload.maintenance_generation ?? existing?.maintenance_generation,
    payloadLoaded:
      payload.action === "edited" ? false : existing?.payloadLoaded ?? false,
  };
  if (index >= 0) items[index] = nextItem;
  else items.push(nextItem);
  items.sort(byQueuePosition);
  return { ...thread, queue: { ...thread.queue, items } };
}

function applyScopePayload(
  prev: AssistantSyncState,
  event: ScopeEventEnvelope,
): AssistantSyncState {
  const payload = asRecord(event.payload);
  switch (event.type) {
    case "grants.changed": {
      if (event.scope_type !== "book") return prev;
      const book = prev.books[event.scope_id];
      if (!book) return prev;
      const grantPayload = payload as GrantsChangedPayload;
      const rawIncoming = (grantPayload as unknown as { tier?: unknown }).tier;
      const incoming = normalizePolicyTier(rawIncoming);
      const tier = incoming ?? book.grants.tier;
      const legacy = isLegacyAllowAllTier(rawIncoming);
      return withBook(prev, {
        ...book,
        grants: {
          ...book.grants,
          tier,
          raw_tier: legacy ? "allow_all" : tier,
          configured: true,
          legacy_mapped: legacy,
          updated_at:
            typeof payload.updated_at === "string"
              ? payload.updated_at
              : event.created_at ?? book.grants.updated_at,
        },
      });
    }

    case "thread.current_session_changed": {
      if (event.scope_type !== "thread") return prev;
      const thread = prev.threads[event.scope_id];
      if (!thread) return prev;
      const current = payload as ThreadCurrentSessionChangedPayload;
      const nextSessionId =
        current.current_session_id !== undefined
          ? current.current_session_id
          : typeof current.session_id === "string"
            ? current.session_id
            : null;
      let currentSummary =
        thread.history.sessions.find((session) => session.id === nextSessionId) ??
        null;
      if (!currentSummary && nextSessionId) {
        for (const session of Object.values(prev.sessions)) {
          if (session.id === nextSessionId && session.summary) {
            currentSummary = session.summary;
            break;
          }
        }
      }
      const nextThread: ThreadSyncState = {
        ...thread,
        currentSessionId: nextSessionId,
        currentSession: currentSummary
          ? normalizeHistorySession(currentSummary, nextSessionId)
          : null,
        history: {
          ...thread.history,
          sessions: thread.history.sessions.map((session) =>
            normalizeHistorySession(session, nextSessionId),
          ),
        },
      };
      let state = withThread(prev, nextThread);
      state = updateThreadSessionFlags(state, event.scope_id, nextSessionId);
      return state;
    }

    case "thread.queue_state_changed": {
      if (event.scope_type !== "thread") return prev;
      const thread = prev.threads[event.scope_id];
      if (!thread) return prev;
      const q = payload as ThreadQueueStateChangedPayload;
      const base = thread.queue;
      const nextQueue: ThreadQueueState = {
        ...base,
        state: asQueueState(q.queue_state, base.state),
        reason:
          q.queue_reason !== undefined
            ? asQueueReason(q.queue_reason, base.reason)
            : base.reason,
        pendingCount: q.pending_count ?? base.pendingCount,
        counts: q.counts ? { ...emptyCounts(), ...q.counts } : base.counts,
        activeRunId:
          q.active_run_id !== undefined ? q.active_run_id : base.activeRunId,
        nextPosition: q.next_position ?? base.nextPosition,
      };
      if (q.queue_limit !== undefined) nextQueue.queueLimit = q.queue_limit;
      if (q.user_limit !== undefined) nextQueue.userLimit = q.user_limit;
      if (q.book_limit !== undefined) nextQueue.bookLimit = q.book_limit;
      if (q.run_token_budget !== undefined) {
        nextQueue.runTokenBudget = q.run_token_budget;
      }
      if (q.run_cost_budget !== undefined) {
        nextQueue.runCostBudget = q.run_cost_budget;
      }
      if (q.maintenance_generation !== undefined) {
        nextQueue.maintenanceGeneration = q.maintenance_generation;
      }
      return withThread(prev, { ...thread, queue: nextQueue });
    }

    case "thread.queue_changed": {
      if (event.scope_type !== "thread") return prev;
      const thread = prev.threads[event.scope_id];
      if (!thread) return prev;
      return withThread(prev, applyQueueChanged(thread, payload as ThreadQueueChangedPayload));
    }

    case "user.profile_paused_changed": {
      if (event.scope_type !== "user") return prev;
      const user = prev.users[event.scope_id];
      if (!user) return prev;
      const pausedPayload = payload as ProfilePausedChangedPayload;
      const paused =
        pausedPayload.paused !== undefined
          ? pausedPayload.paused
          : pausedPayload.action === "paused";
      return withUser(prev, {
        ...user,
        profilePaused: paused,
        profilePausedConfigured: true,
      });
    }

    case "user.profile_cleared": {
      if (event.scope_type !== "user") return prev;
      const user = prev.users[event.scope_id];
      if (!user) return prev;
      return withUser(prev, {
        ...user,
        profileClearedAt: event.created_at,
      });
    }

    case "book.memory_changed": {
      if (event.scope_type !== "book") return prev;
      const book = prev.books[event.scope_id];
      if (!book) return prev;
      return withBook(prev, {
        ...book,
        memoryChangedAt: event.created_at,
        memoryChangedSeq: event.scope_seq,
      });
    }

    case "interaction.changed": {
      return applyInteractionChanged(prev, payload as InteractionChangedPayload, {
        scopeType: event.scope_type,
        scopeId: event.scope_id,
      });
    }

    case "fence.changed": {
      return applyFenceChanged(prev, event, payload as FenceChangedPayload);
    }

    case "account.state_changed": {
      return applyAccountStateChanged(
        prev,
        event,
        payload as AccountStateChangedPayload,
      );
    }

    default:
      // 未知 scope 事件仍推进游标（durable）；不猜测状态。
      return prev;
  }
}

function applyOneScopeEvent(
  prev: AssistantSyncState,
  event: ScopeEventEnvelope,
): AssistantSyncState {
  let state = applyScopePayload(prev, event);
  state = applyScopedCursor(state, event);
  return state;
}

function applyScopeEvent(
  prev: AssistantSyncState,
  event: ScopeEventEnvelope,
): AssistantSyncState {
  if (prev.required) return prev;
  const entity = getScopeCursor(prev, event);
  if (!entity) return prev;
  if (event.scope_type !== entity.scope_type || event.scope_id !== entity.scope_id) {
    return prev;
  }
  if (event.scope_seq <= entity.scope_seq) return prev;
  if (event.scope_seq > entity.scope_seq + 1) {
    const holder =
      event.scope_type === "user"
        ? prev.users[event.scope_id]
        : event.scope_type === "book"
          ? prev.books[event.scope_id]
          : prev.threads[event.scope_id];
    if (!holder || holder.pendingScopeEvents[event.scope_seq]) return prev;
    return applyScopedPending(prev, event, holder.pendingScopeEvents);
  }
  let state = applyOneScopeEvent(prev, event);
  for (;;) {
    const cursor = getScopeCursor(state, event);
    if (!cursor) break;
    const holder =
      event.scope_type === "user"
        ? state.users[event.scope_id]
        : event.scope_type === "book"
          ? state.books[event.scope_id]
          : state.threads[event.scope_id];
    if (!holder) break;
    const buffered = holder.pendingScopeEvents[cursor.scope_seq + 1];
    if (!buffered) break;
    state = applyOneScopeEvent(state, buffered);
  }
  return state;
}

function applyScopedPending(
  state: AssistantSyncState,
  event: ScopeEventEnvelope,
  pending: Record<number, ScopeEventEnvelope>,
): AssistantSyncState {
  const nextPending = { ...pending, [event.scope_seq]: event };
  if (event.scope_type === "user") {
    const user = state.users[event.scope_id];
    if (!user) return state;
    return withUser(state, { ...user, pendingScopeEvents: nextPending });
  }
  if (event.scope_type === "book") {
    const book = state.books[event.scope_id];
    if (!book) return state;
    return withBook(state, { ...book, pendingScopeEvents: nextPending });
  }
  const thread = state.threads[event.scope_id];
  if (!thread) return state;
  return withThread(state, { ...thread, pendingScopeEvents: nextPending });
}

function applyScopeEventsPage(
  prev: AssistantSyncState,
  page: ScopeEventsPage,
): AssistantSyncState {
  if (prev.required) return prev;
  const target: RequiredTarget = page.scope_type === "thread" ? "snapshot" : "overview";
  if (page.snapshot_required) {
    return requireRefresh(prev, {
      target,
      reason: page.reason ?? "scope_cursor_stale",
      scopeType: page.scope_type,
      scopeId: page.scope_id,
      threadKey: page.thread_key ?? undefined,
      afterSeq: page.after_seq,
      latestSeq: page.latest_seq,
    });
  }
  const fakeEvent: ScopeEventEnvelope = {
    kind: "scope_event",
    session_id: null,
    session_seq: null,
    scope_type: page.scope_type,
    scope_id: page.scope_id,
    scope_seq: 0,
    thread_key: page.thread_key,
    global_id: 0,
    run_id: null,
    type: "",
    payload: null,
    created_at: null,
    durable: true,
    cursor: page.cursor,
  };
  const cursor = getScopeCursor(prev, fakeEvent);
  if (!cursor) return prev;
  if (page.latest_seq < cursor.scope_seq) {
    return requireRefresh(prev, {
      target,
      reason: "scope_cursor_stale",
      scopeType: page.scope_type,
      scopeId: page.scope_id,
      threadKey: page.thread_key ?? undefined,
      afterSeq: cursor.scope_seq,
      latestSeq: page.latest_seq,
    });
  }
  if (page.after_seq > cursor.scope_seq) {
    return requireRefresh(prev, {
      target,
      reason: "scope_cursor_stale",
      scopeType: page.scope_type,
      scopeId: page.scope_id,
      threadKey: page.thread_key ?? undefined,
      afterSeq: cursor.scope_seq,
      latestSeq: page.latest_seq,
    });
  }
  let state = prev;
  for (const event of page.events) {
    if (
      event.scope_type !== page.scope_type ||
      event.scope_id !== page.scope_id ||
      event.scope_seq <= (getScopeCursor(state, event)?.scope_seq ?? 0)
    ) {
      continue;
    }
    state = applyScopeEvent(state, event);
    if (state.required) return state;
  }
  const after = getScopeCursor(state, fakeEvent);
  if (!after) return state;
  if (after.scope_seq < page.next_after_seq) {
    return requireRefresh(state, {
      target,
      reason: "scope_cursor_stale",
      scopeType: page.scope_type,
      scopeId: page.scope_id,
      threadKey: page.thread_key ?? undefined,
      afterSeq: after.scope_seq,
      latestSeq: page.latest_seq,
    });
  }
  if (!page.has_more) {
    const holder =
      page.scope_type === "user"
        ? state.users[page.scope_id]
        : page.scope_type === "book"
          ? state.books[page.scope_id]
          : state.threads[page.scope_id];
    if (holder) {
      const pending = sortedPendingSeqs(holder.pendingScopeEvents, after.scope_seq);
      if (pending.length > 0 && pending[0]! > after.scope_seq + 1) {
        return requireRefresh(state, {
          target,
          reason: "scope_cursor_stale",
          scopeType: page.scope_type,
          scopeId: page.scope_id,
          threadKey: page.thread_key ?? undefined,
          afterSeq: after.scope_seq,
          latestSeq: page.latest_seq,
        });
      }
    }
  }
  return state;
}

// ── 顶层 reducer ──────────────────────────────────────────────────────

export function syncReducer(
  state: AssistantSyncState | undefined,
  action: SyncAction,
): SyncTransition {
  const prev = state ?? createEmptySyncState();

  switch (action.type) {
    case "thread_snapshot": {
      const next = applyThreadSnapshot(prev, action.response, action.messageMode);
      return transition(prev, next);
    }

    case "book_overview": {
      const next = applyBookOverview(prev, action.response);
      return transition(prev, next);
    }

    case "thread_history": {
      return transition(prev, applyThreadHistory(prev, action));
    }

    case "session_event": {
      const next = applySessionEvent(prev, action.event);
      return transition(prev, next);
    }

    case "scope_event": {
      const next = applyScopeEvent(prev, action.event);
      return transition(prev, next);
    }

    case "session_events_page": {
      return transition(prev, applySessionEventsPage(prev, action.page));
    }

    case "scope_events_page": {
      return transition(prev, applyScopeEventsPage(prev, action.page));
    }

    case "book_scope_dataset": {
      if (prev.required) return transition(prev, prev);
      const dataset = action.dataset;
      if (dataset.snapshot_required) {
        return transition(
          prev,
          requireRefresh(prev, {
            target: "overview",
            reason: dataset.reason ?? "scope_cursor_stale",
            novelId: dataset.novel_id,
          }),
        );
      }
      let next = prev;
      for (const page of dataset.scopes) {
        next = applyScopeEventsPage(next, page);
        if (next.required) break;
      }
      return transition(prev, next);
    }

    case "transient": {
      return transition(prev, applyTransientFrame(prev, action.frame));
    }

    case "heartbeat": {
      const next = applyHeartbeat(prev, action.frame);
      return transition(prev, next);
    }

    case "snapshot_required": {
      const frame = action.frame;
      const target: RequiredTarget =
        frame.scope && frame.scope.scope_type !== "thread"
          ? "overview"
          : frame.session_id
            ? "snapshot"
            : "overview";
      const requirement: RequiredSyncAction = {
        target,
        reason: frame.reason,
      };
      if (frame.session_id) requirement.sessionId = frame.session_id;
      if (frame.scope) {
        requirement.scopeType = frame.scope.scope_type;
        requirement.scopeId = frame.scope.scope_id;
        if (frame.scope.thread_key) requirement.threadKey = frame.scope.thread_key;
        requirement.afterSeq = frame.scope.after_seq;
        requirement.latestSeq = frame.scope.latest_seq;
      } else {
        if (frame.after_seq !== undefined) requirement.afterSeq = frame.after_seq;
        if (frame.latest_seq !== undefined) requirement.latestSeq = frame.latest_seq;
      }
      return transition(prev, requireRefresh(prev, requirement));
    }

    case "command_receipt": {
      const receipt = action.receipt;
      const key = receipt.request_id ?? receipt.command_id;
      if (!key) return transition(prev, prev);
      const interactions = applyInteractionCommandReceipt(
        prev.interactions,
        receipt,
      );
      const approvals = applyApprovalCommandReceipt(prev.approvals, receipt);
      const books = applyAuthCommandReceipt(prev.books, receipt);
      const writeEffects = applyUndoEffectCommandReceipt(
        prev.writeEffects,
        receipt,
      );
      const next: AssistantSyncState = {
        ...prev,
        interactions,
        approvals,
        books,
        writeEffects,
        receipts: { ...prev.receipts, [key]: receipt },
      };
      return transition(prev, next);
    }

    case "hydrate_write_effects": {
      const merged = { ...prev.writeEffects };
      let changed = false;
      for (const effect of action.effects) {
        if (!effect?.id || merged[effect.id]) continue;
        merged[effect.id] = effect;
        changed = true;
      }
      return changed
        ? transition(prev, { ...prev, writeEffects: merged })
        : transition(prev, prev);
    }

    case "clear_required": {
      if (!prev.required) return transition(prev, prev);
      return transition(prev, { ...prev, required: null });
    }

    default: {
      // 穷尽性兜底：未知 action 不改 state。
      return transition(prev, prev);
    }
  }
}

function applyHeartbeat(
  prev: AssistantSyncState,
  frame: HeartbeatFrame,
): AssistantSyncState {
  if (prev.required) return prev;
  if (!frame.session_id) return prev;
  const session = prev.sessions[frame.session_id];
  if (!session) return prev;
  const cursorSeq = session.cursor.session_seq;
  const pending = sortedPendingSeqs(session.pendingEvents, cursorSeq);
  if (
    pending.length > 0 &&
    pending[0]! > cursorSeq + 1 &&
    frame.latest_seq !== null &&
    frame.latest_seq >= pending[0]!
  ) {
    return requireRefresh(prev, {
      target: "snapshot",
      reason: "session_cursor_stale",
      sessionId: frame.session_id,
      afterSeq: cursorSeq,
      latestSeq: frame.latest_seq,
    });
  }
  return prev;
}

// ── 无框架 store 容器（由 hook/订阅管理器持有，不是 React ref） ─────────

export interface AssistantSyncStore {
  getState(): AssistantSyncState;
  dispatch(action: SyncAction): SyncTransition;
  /** 可选批量入口：同一帧的 transient 合并为一次状态提交/一次通知。 */
  dispatchBatch?(actions: SyncAction[]): SyncTransition;
  subscribe(listener: (transition: SyncTransition) => void): () => void;
}

/**
 * 最小状态容器：唯一可变单元是闭包里的 `state`，所有变更都经 `syncReducer`。
 * 不做网络、订阅管理或持久化；框架层（React hook / 订阅管理器）用它持有
 * source of truth，组件只做渲染。
 */
export function createAssistantSyncStore(
  initial?: AssistantSyncState,
): AssistantSyncStore {
  let state = initial ?? createEmptySyncState();
  const listeners = new Set<(transition: SyncTransition) => void>();
  return {
    getState: () => state,
    dispatch(action: SyncAction): SyncTransition {
      const transition = syncReducer(state, action);
      if (transition.changed) {
        state = transition.state;
        for (const listener of [...listeners]) listener(transition);
      }
      return transition;
    },
    dispatchBatch(actions: SyncAction[]): SyncTransition {
      let next = state;
      for (const action of actions) {
        const step = syncReducer(next, action);
        next = step.state;
      }
      const changed = next !== state;
      const transition: SyncTransition = {
        state: next,
        required: next.required ?? null,
        changed,
      };
      if (changed) {
        state = next;
        for (const listener of [...listeners]) listener(transition);
      }
      return transition;
    },
    subscribe(listener: (transition: SyncTransition) => void): () => void {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
  };
}

// ── 游标合并（heartbeat/已知游标补齐） ─────────────────────────────────

/**
 * 只前进不回退地合并游标（cursor merge）。用于 heartbeat 或上层额外读到的
 * snapshot/scope 版本；不会应用任何业务状态。游标比本地更旧时保持原值。
 */
export function mergeSyncCursors(
  state: AssistantSyncState,
  merge: {
    session?: SessionCursor | null;
    scopes?: Array<ScopeCursor | null | undefined>;
  },
): AssistantSyncState {
  let next = state;
  const sessionCursor = merge.session;
  if (sessionCursor) {
    const session = next.sessions[sessionCursor.session_id];
    if (session && sessionCursor.session_seq > session.cursor.session_seq) {
      next = withSession(next, {
        ...session,
        cursor: {
          session_id: sessionCursor.session_id,
          session_seq: sessionCursor.session_seq,
        },
      });
    }
  }
  for (const cursor of merge.scopes ?? []) {
    if (!cursor) continue;
    if (cursor.scope_type === "user") {
      const user = next.users[cursor.scope_id];
      if (user && cursor.scope_seq > user.scopeCursor.scope_seq) {
        next = withUser(next, { ...user, scopeCursor: cursor });
      }
    } else if (cursor.scope_type === "book") {
      const book = next.books[cursor.scope_id];
      if (book && cursor.scope_seq > book.scopeCursor.scope_seq) {
        next = withBook(next, { ...book, scopeCursor: cursor });
      }
    } else {
      const thread = next.threads[cursor.scope_id];
      if (thread && cursor.scope_seq > thread.scopeCursor.scope_seq) {
        next = withThread(next, { ...thread, scopeCursor: cursor });
      }
    }
  }
  return next;
}

// ── selectors（render 适配层与测试共用） ──────────────────────────────

export function selectThread(
  state: AssistantSyncState,
  novelId: string,
  threadKey: string,
): ThreadSyncState | undefined {
  return state.threads[threadScopeId(novelId, threadKey)];
}

export function selectThreadByScopeId(
  state: AssistantSyncState,
  scopeId: string,
): ThreadSyncState | undefined {
  return state.threads[scopeId];
}

export function selectSession(
  state: AssistantSyncState,
  sessionId: string,
): SessionSyncState | undefined {
  return state.sessions[sessionId];
}

export function selectGrants(
  state: AssistantSyncState,
  novelId: string,
): BookGrants | undefined {
  return state.books[novelId]?.grants;
}

export function selectAccountState(
  state: AssistantSyncState,
  userId: string,
): AccountState | null | undefined {
  return state.users[userId]?.accountState;
}

export function selectProfilePaused(
  state: AssistantSyncState,
  userId: string,
): boolean | undefined {
  return state.users[userId]?.profilePaused;
}

export function selectActiveRun(
  state: AssistantSyncState,
  sessionId: string,
): AgentRun | null {
  const run = state.sessions[sessionId]?.run;
  if (!run) return null;
  return (ACTIVE_RUN_STATUSES as readonly string[]).includes(run.status)
    ? run
    : null;
}

function byCreatedAt(a: { created_at: string | null; id: string }, b: { created_at: string | null; id: string }): number {
  const left = a.created_at ?? "";
  if (left !== (b.created_at ?? "")) return left < (b.created_at ?? "") ? -1 : 1;
  return a.id.localeCompare(b.id);
}

export function selectSessionApprovals(
  state: AssistantSyncState,
  sessionId: string,
): AgentApproval[] {
  return Object.values(state.approvals)
    .filter((approval) => approval.session_id === sessionId)
    .sort(byCreatedAt);
}

export function selectSessionInteractions(
  state: AssistantSyncState,
  sessionId: string,
): AgentInteraction[] {
  return Object.values(state.interactions)
    .filter((interaction) => interaction.session_id === sessionId)
    .sort(byCreatedAt);
}

export function selectPendingInteractions(
  state: AssistantSyncState,
  novelId: string,
): AgentInteraction[] {
  return Object.values(state.interactions)
    .filter(
      (interaction) =>
        interaction.is_pending &&
        (interaction.novel_id === novelId || interaction.novel_id === null),
    )
    .sort(byCreatedAt);
}

export function selectThreadPendingApprovals(
  state: AssistantSyncState,
  novelId: string,
  threadKey: string,
): AgentApproval[] {
  return Object.values(state.approvals)
    .filter(
      (approval) =>
        approval.status === "pending" &&
        approval.novel_id === novelId &&
        approval.thread_key === threadKey,
    )
    .sort(byCreatedAt);
}

function joinTransientSegments(
  segments: Record<string, TransientTextSegment>,
  base: string,
): string {
  const sorted = Object.values(segments).sort((a, b) => a.offset - b.offset);
  let text = base;
  for (const segment of sorted) {
    if (segment.offset > text.length) break;
    text = text.slice(0, segment.offset) + segment.text;
  }
  return text;
}

/** 把一个 attempt 的暂态 text_delta 按 offset 叠加到 durable 前缀上。 */
export function selectTransientText(
  state: AssistantSyncState,
  sessionId: string,
  runId: string,
  attemptId: string | null,
): string {
  const slot = state.transient[sessionId];
  if (!slot) return "";
  const overlay = slot[transientOverlayKey(runId, attemptId)];
  if (!overlay) return "";
  const base = state.sessions[sessionId]?.attempt?.content ?? "";
  return joinTransientSegments(overlay.textSegments, base);
}

/** 当前 attempt 的展示文本：durable attempt 前缀 + 暂态 text_delta overlay。 */
export function selectAttemptText(
  state: AssistantSyncState,
  sessionId: string,
): string {
  const attempt = state.sessions[sessionId]?.attempt;
  if (!attempt) return "";
  const overlay = state.transient[sessionId]?.[
    transientOverlayKey(attempt.run_id, attempt.id)
  ];
  return overlay
    ? joinTransientSegments(overlay.textSegments, attempt.content)
    : attempt.content;
}

/** 暂态 thinking 文本（无 durable 前缀，按 offset 拼）。 */
export function selectTransientThinking(
  state: AssistantSyncState,
  sessionId: string,
  runId: string,
  attemptId: string | null,
): string {
  const overlay = state.transient[sessionId]?.[transientOverlayKey(runId, attemptId)];
  if (!overlay) return "";
  return joinTransientSegments(overlay.thinkingSegments, "");
}

export function selectReceipt(
  state: AssistantSyncState,
  requestId: string,
): CommandReceipt | undefined {
  return state.receipts[requestId];
}
