/**
 * c-agent-client-sync 1.1：助手同步读侧协议的稳定 TypeScript 静态契约。
 *
 * 形状以 `client/backend/assistant/agent_sync_contract.py`（envelope 唯一构造点）
 * 与 `agent_snapshot_service.py` / `agent_sync_service.py` 的实际字段为准，
 * 统一使用后端 JSON 的 snake_case，不做字段驼峰化（便于把同一份 fixture
 * 原样喂给前后端契约测试）。
 *
 * 游标约定：
 * - 会话事件游标 `(session_id, session_seq)`；scope 事件游标
 *   `(scope_type, scope_id, scope_seq)`。
 * - `global_id` 只是物理主键，绝不跨会话/跨 scope 当游标使用。
 * - 暂态帧（`kind: "transient"`）的 `cursor` 恒为 null，不占 durable seq。
 *
 * 事件/快照里未知的 payload 字段一律保留（`unknown` / 可选字段），这样后端
 * 新增事件类型不会让客户端编译失败；未知 durable 事件默认仍推进游标。
 */

// ── JSON 基础 ──────────────────────────────────────────────────────────

export type JsonPrimitive = string | number | boolean | null;
export type JsonValue = JsonPrimitive | JsonValue[] | { [key: string]: JsonValue };
export type JsonObject = { [key: string]: JsonValue };

// ── 游标 / scope ──────────────────────────────────────────────────────

export const SCOPE_TYPES = ["user", "book", "thread"] as const;
export type ScopeType = (typeof SCOPE_TYPES)[number];

export interface SessionCursor {
  session_id: string;
  session_seq: number;
}

export interface ScopeCursor {
  scope_type: ScopeType;
  scope_id: string;
  scope_seq: number;
}

export type SyncCursor = SessionCursor | ScopeCursor;

/** 客户端可从 snapshot/overview 的 `scope_versions`/`scopes` 合并的游标对。 */
export interface CursorMerge {
  session?: SessionCursor | null;
  scopes?: Array<ScopeCursor | null | undefined> | null;
}

/** 后端 `agent_snapshot_service.REASON_*` 的同值集合。 */
export const SNAPSHOT_REQUIRED_REASONS = [
  "session_cursor_stale",
  "scope_cursor_stale",
  "session_cleared",
  "session_unavailable",
  "thread_cursor_stale",
] as const;
export type SnapshotRequiredReason = (typeof SNAPSHOT_REQUIRED_REASONS)[number];

// ── 事件 envelope ─────────────────────────────────────────────────────

/** 旧版曾落库的暂态事件类型：读侧兼容 denylist，不是 durable 历史。 */
export const TRANSIENT_SESSION_EVENT_TYPES = [
  "assistant.thinking",
  "assistant.text_delta",
] as const;
export type TransientSessionEventType = (typeof TRANSIENT_SESSION_EVENT_TYPES)[number];

export function isTransientSessionEventType(value: unknown): boolean {
  return (
    typeof value === "string" &&
    (TRANSIENT_SESSION_EVENT_TYPES as readonly string[]).includes(value)
  );
}

/**
 * 会话 durable 事件。`type` 对未知事件开放；`payload` 保留后端原样
 * （坏 JSON 时后端会原样返回字符串，因此默认是 `unknown`）。
 */
export interface SessionEventEnvelope<TPayload = unknown, TType extends string = string> {
  kind: "session_event";
  session_id: string;
  session_seq: number;
  scope_type: null;
  scope_id: null;
  scope_seq: null;
  thread_key: null;
  global_id: number;
  run_id: string | null;
  type: TType;
  payload: TPayload;
  created_at: string | null;
  durable: boolean;
  cursor: SessionCursor;
}

/** scope durable 事件（user/book/thread）。 */
export interface ScopeEventEnvelope<TPayload = unknown, TType extends string = string> {
  kind: "scope_event";
  session_id: null;
  session_seq: null;
  scope_type: ScopeType;
  scope_id: string;
  scope_seq: number;
  thread_key: string | null;
  global_id: number;
  run_id: null;
  type: TType;
  payload: TPayload;
  created_at: string | null;
  durable: boolean;
  cursor: ScopeCursor;
}

/** 运行期暂态帧：不入 events(after)、不占 session_seq、不推进任何游标。 */
export interface TransientFrame<TPayload extends JsonObject = JsonObject> {
  kind: "transient";
  type: string;
  phase: string;
  session_id: string;
  run_id: string;
  attempt_id: string | null;
  message_id: string | null;
  /** run 内单调；与 durable session_seq 无关。 */
  seq: number;
  /** attempt 内字符偏移。 */
  offset: number;
  payload: TPayload;
  durable: false;
  cursor: null;
  created_at: string;
  user_id: string | null;
  novel_id: string | null;
  thread_key: string | null;
}

export type SyncEventEnvelope = SessionEventEnvelope | ScopeEventEnvelope;
export type SyncFrame = SyncEventEnvelope | TransientFrame;

export interface HeartbeatFrame {
  kind: "heartbeat";
  channel: "thread_follow";
  user_id: string;
  novel_id: string;
  thread_key: string;
  session_id: string | null;
  session_seq: number | null;
  cursor: SessionCursor | null;
  latest_seq: number | null;
  run_id: string | null;
  run_status: RunStatus | null;
  run: AgentRunHeartbeatView | null;
  queue_state: QueueState | null;
  queue_reason: QueueReason | null;
  scope_cursors: Partial<Record<ScopeType, ScopeCursor>>;
  heartbeat_interval_seconds: number;
  generated_at: string;
}

/** heartbeat.run 只带 run 的摘要字段（`_heartbeat_run_view`）。 */
export interface AgentRunHeartbeatView {
  id: string;
  status: RunStatus;
  status_reason: string | null;
  session_id: string;
  thread_key: string;
  cancel_requested: boolean;
  started_at: string | null;
  ended_at: string | null;
}

export interface SnapshotRequiredScope {
  scope_type: ScopeType;
  scope_id: string;
  thread_key: string | null;
  after_seq: number;
  latest_seq: number;
  cursor: ScopeCursor;
}

/** SSE `snapshot_required` 帧：游标过期/清空，必须重取 snapshot/overview。 */
export interface SnapshotRequiredFrame {
  kind: "snapshot_required";
  reason: string;
  generated_at: string;
  session_id?: string;
  after_seq?: number;
  latest_seq?: number;
  cursor?: SessionCursor;
  scope?: SnapshotRequiredScope;
}

// ── 事件/scope 分页响应 ────────────────────────────────────────────────

export interface SessionEventsPage {
  kind: "session_events";
  session_id: string;
  events: SessionEventEnvelope[];
  after_seq: number;
  next_after_seq: number;
  has_more: boolean;
  latest_seq: number;
  snapshot_required: boolean;
  reason: string | null;
  include_transient: boolean;
  limit: number;
  cursor: SessionCursor;
}

export interface ScopeEventsPage {
  kind: "scope_events";
  scope_type: ScopeType;
  scope_id: string;
  thread_key: string | null;
  events: ScopeEventEnvelope[];
  after_seq: number;
  next_after_seq: number;
  has_more: boolean;
  latest_seq: number;
  /** `latest_seq` 的别名（后端同时给出，保持原样字段）。 */
  version: number;
  snapshot_required: boolean;
  reason: string | null;
  limit: number;
  cursor: ScopeCursor;
}

/** 2.5 的 user/book/全部 thread scope 聚合数据集（`read_book_scope_dataset`）。 */
export interface BookScopeDataset {
  kind: "book_scope_dataset";
  user_id: string;
  novel_id: string;
  generated_at: string;
  limit: number;
  scope_versions: {
    user: number;
    book: number;
    threads: Record<string, number>;
  };
  scopes: ScopeEventsPage[];
  has_more: boolean;
  snapshot_required: boolean;
  reason: string | null;
}

export interface ThreadSnapshotResponse {
  kind: "thread_snapshot";
  snapshot_required: boolean;
  reason: string | null;
  snapshot: ThreadSnapshot | null;
  cursor: SessionCursor | null;
  scope_cursors: Partial<Record<ScopeType, ScopeCursor>> | null;
}

export interface BookOverviewResponse {
  kind: "book_overview";
  snapshot_required: boolean;
  reason: string | null;
  overview: BookOverview | null;
  scope_cursors: {
    user?: ScopeCursor | null;
    book?: ScopeCursor | null;
    threads?: Record<string, ScopeCursor>;
  } | null;
}

// ── 状态枚举（与后端 repository/service 常量同值） ─────────────────────

export const QUEUE_STATES = [
  "queued",
  "paused",
  "held_after_restart",
  "held_after_logout",
] as const;
export type QueueState = (typeof QUEUE_STATES)[number];

export const QUEUE_REASONS = [
  "thread_busy",
  "concurrency_wait",
  "user_stop",
  "run_failed",
  "budget_exhausted",
  "app_restart",
  "logout",
  "account_switch",
] as const;
export type QueueReason = (typeof QUEUE_REASONS)[number];

export const QUEUE_ITEM_STATUSES = [
  ...QUEUE_STATES,
  "consumed",
  "removed",
] as const;
export type QueueItemStatus = (typeof QUEUE_ITEM_STATUSES)[number];

export const ACTIVE_RUN_STATUSES = [
  "running",
  "waiting_approval",
  "cancelling",
] as const;
export type ActiveRunStatus = (typeof ACTIVE_RUN_STATUSES)[number];

export const TERMINAL_RUN_STATUSES = [
  "completed",
  "cancelled",
  "failed",
  "interrupted",
  "budget_exhausted",
] as const;
export type TerminalRunStatus = (typeof TERMINAL_RUN_STATUSES)[number];

export type RunStatus = ActiveRunStatus | TerminalRunStatus;

export const APPROVAL_STATUSES = [
  "pending",
  "approved",
  "denied",
  "expired",
  "cancelled",
  "superseded",
] as const;
export type ApprovalStatus = (typeof APPROVAL_STATUSES)[number];

/** 记忆确认/敏感画像提案的六态。 */
export const INTERACTION_STATUSES = [
  "pending",
  "approved",
  "denied",
  "expired",
  "superseded",
  "withdrawn",
] as const;
export type InteractionStatus = (typeof INTERACTION_STATUSES)[number];

export const INTERACTION_KINDS = [
  "writing_rule_confirm",
  "profile_proposal",
] as const;
export type InteractionKind = (typeof INTERACTION_KINDS)[number];

export const GRANT_TIERS = ["confirm_each", "allow_book"] as const;
export type GrantTier = (typeof GRANT_TIERS)[number];

export const ACCOUNT_CLEANUP_STATUSES = ["pending", "failed", "done"] as const;
export type AccountCleanupStatus = (typeof ACCOUNT_CLEANUP_STATUSES)[number];

export function isActiveRunStatus(value: unknown): value is ActiveRunStatus {
  return (
    typeof value === "string" &&
    (ACTIVE_RUN_STATUSES as readonly string[]).includes(value)
  );
}

export function isQueueItemPending(value: unknown): boolean {
  return typeof value === "string" && (QUEUE_STATES as readonly string[]).includes(value);
}

// ── 消息 / run / attempt / artifact ──────────────────────────────────

export interface AgentMessage {
  id: string;
  seq: number;
  role: string;
  kind: string;
  content: string;
  payload: JsonValue;
  status: string;
  run_id: string | null;
  attempt_id: string | null;
  tool_call_id: string | null;
  created_at: string | null;
  updated_at: string | null;
}

export interface AgentRun {
  id: string;
  user_id?: string | null;
  novel_id?: string | null;
  thread_key?: string | null;
  session_id?: string | null;
  inbox_id?: string | null;
  status: RunStatus;
  status_reason?: string | null;
  lease_owner?: string | null;
  lease_until?: string | null;
  policy_snapshot?: JsonValue;
  model_snapshot?: JsonValue;
  maintenance_generation?: number;
  cancel_requested?: boolean;
  started_at?: string | null;
  ended_at?: string | null;
  error?: string | null;
  /** snapshot 的 run 视图带稳定 request_id；overview 的 `_run_to_dict` 暂不带。 */
  request_id?: string | null;
  [key: string]: unknown;
}

export interface AgentAttempt {
  id: string;
  session_id: string;
  run_id: string;
  message_id: string | null;
  status: string;
  content: string;
  content_length: number;
  tokens_in: number;
  tokens_out: number;
  started_at: string | null;
  updated_at: string | null;
  /** 事件/调试可携带的额外字段（step/harness 等）。 */
  [key: string]: unknown;
}

/** 服务端签发的快照/实体归属锚点（消息、产物、授权、交互、写入效果共用）。 */
export interface WireTimelineAnchor {
  run_id?: string | null;
  message_id?: string | null;
  step_id?: string | null;
  tool_call_id?: string | null;
  order_key?: string | null;
}

export interface AgentArtifact {
  id: string;
  session_id: string;
  run_id: string | null;
  message_id: string | null;
  timeline_anchor?: WireTimelineAnchor | null;
  kind: string;
  payload: JsonValue;
  target_key: string | null;
  target_version: number | string | null;
  status: string;
  adopted_at: string | null;
  created_at: string | null;
  origin: string | null;
  /** 服务端读时计算：目标版本已变化（仅 draft）。客户端不得自行推算。 */
  stale?: boolean;
  /** 服务端判断这张卡当前是否真的可采纳（draft + 可写形状）。 */
  adoptable?: boolean;
  [key: string]: unknown;
}

/** 计划快照按 `agent_artifacts.kind === "plan_snapshot"` 存储。 */
export const PLAN_SNAPSHOT_ARTIFACT_KIND = "plan_snapshot";

/** 旧过程/工具步导入的只读档案：只做保留与审计，不渲染为作家产物卡。 */
export const TRACE_SNAPSHOT_ARTIFACT_KIND = "trace_snapshot";

export interface PlanItem {
  id?: string;
  title?: string;
  status?: "pending" | "active" | "done" | "failed" | (string & {});
  [key: string]: unknown;
}

export interface PlanDocument {
  id?: string;
  items?: PlanItem[];
  note?: string;
  [key: string]: unknown;
}

/** 快照里的 plan artifact payload 形状：`{"plan": {...}}`。 */
export interface PlanArtifactPayload {
  plan: PlanDocument;
  [key: string]: unknown;
}

export interface AgentApproval {
  id: string;
  user_id: string;
  novel_id: string | null;
  thread_key: string | null;
  session_id: string;
  message_id: string | null;
  timeline_anchor?: WireTimelineAnchor | null;
  run_id: string | null;
  tool_call_id: string | null;
  tool_name: string | null;
  args: JsonValue;
  preview: JsonValue;
  args_hash: string | null;
  preview_hash: string | null;
  human_only: boolean;
  status: ApprovalStatus;
  is_pending: boolean;
  origin: string | null;
  legacy_status: string | null;
  expires_at: string | null;
  created_at: string | null;
  decided_at: string | null;
  decided_by: string | null;
  target_versions: JsonValue;
  tool_policy_hash: string | null;
  binding_hash: string | null;
  /** superseded 新旧卡关联（旧卡 → 新卡 id）。 */
  supersedes_approval_id: string | null;
  superseded_by_approval_id: string | null;
  superseded_at: string | null;
  actionable?: boolean;
  [key: string]: unknown;
}

export interface AgentInteraction {
  id: string;
  user_id: string | null;
  novel_id: string | null;
  session_id: string | null;
  kind: string | null;
  payload: JsonValue | null;
  source_message_id: string | null;
  source_run_id: string | null;
  timeline_anchor?: WireTimelineAnchor | null;
  consent_kind: string | null;
  consent_message_id: string | null;
  target_key: string | null;
  status: InteractionStatus;
  is_pending: boolean;
  created_at: string | null;
  updated_at: string | null;
  decided_at: string | null;
  decided_by: string | null;
  superseded_by_id: string | null;
  revision: number;
  actionable?: boolean;
  [key: string]: unknown;
}

export type UserQuestionStatus = "pending" | "answered" | "skipped" | "cancelled";

export interface UserQuestionOption {
  label: string;
  description?: string | null;
  recommended?: boolean;
}

export interface UserQuestionItem {
  id: string;
  header?: string | null;
  question: string;
  detail?: string | null;
  multiple?: boolean;
  allow_custom?: boolean;
  options?: UserQuestionOption[];
}

export interface UserQuestionAnswer {
  question_id: string;
  selected: string[];
  custom?: string;
}

/** ask_user_question 的一批 durable 问题；答案经 question_answer 命令写入。 */
export interface UserQuestion {
  id: string;
  session_id: string;
  run_id: string;
  tool_call_id: string;
  message_id: string | null;
  status: UserQuestionStatus;
  revision: number;
  questions: UserQuestionItem[];
  answers: UserQuestionAnswer[];
  created_at: string | null;
  updated_at: string | null;
  answered_at: string | null;
  answered_by: string | null;
  [key: string]: unknown;
}

// ── 队列 / grants / context / 账号 / 维护 fence ────────────────────────

export interface QueueCounts {
  queued: number;
  paused: number;
  held_after_restart: number;
  held_after_logout: number;
}

export interface QueueItem {
  id: string;
  session_id: string;
  request_id?: string | null;
  position: number;
  status: QueueItemStatus;
  status_reason: QueueReason | null;
  run_id?: string | null;
  maintenance_generation?: number;
  created_at?: string | null;
  updated_at?: string | null;
  /** 提交快照（snapshot 才带；事件只带元数据，不含 prose_text）。 */
  payload?: JsonValue;
  has_prose_text?: boolean;
}

export interface ThreadQueueSummary {
  queue_state: QueueState;
  queue_reason: QueueReason | null;
  pending_count: number;
  counts: QueueCounts;
  active_run_id: string | null;
  next_position: number;
  queue_limit?: number;
  user_limit?: number;
  book_limit?: number;
  run_token_budget?: number;
  run_cost_budget?: number | null;
  maintenance_generation?: number;
  wait_reason?: QueueReason;
  limit_kind?: string;
  limit_value?: number;
}

/** thread snapshot 的 queue：摘要在前，再叠加 state/reason/items。 */
export interface ThreadQueueSnapshot extends ThreadQueueSummary {
  state: QueueState;
  reason: QueueReason | null;
  items: QueueItem[];
}

export interface BookGrants {
  tier: GrantTier;
  raw_tier: string | null;
  configured: boolean;
  legacy_mapped: boolean;
  updated_at: string | null;
}

export interface ContextCapacityBreakdown {
  messages?: number;
  system?: number;
  tools?: number;
  dynamic_context?: number;
  total?: number;
  [key: string]: unknown;
}

export interface ContextCapacity {
  estimated_tokens: number;
  window: number;
  pct: number;
  ratio?: number;
  should_compact: boolean;
  threshold_tokens?: number;
  threshold_pct?: number;
  remaining_tokens?: number;
  window_source?: string;
  window_matched?: string | null;
  model?: string;
  provider?: string;
  vendor?: string;
  estimator?: string;
  breakdown?: ContextCapacityBreakdown;
  max_output?: number | null;
  cap_tokens?: number;
}

export interface AccountState {
  user_id: string;
  deleted: boolean;
  deleted_at: string | null;
  cleanup_status: AccountCleanupStatus | null;
  cleanup_attempts: number;
  last_error: string | null;
  signal_version: number;
  updated_at: string | null;
  needs_cleanup: boolean;
  cleanup_done: boolean;
}

export interface MaintenanceFence {
  id: string;
  scope_type: "user" | "book" | (string & {});
  scope_id: string;
  kind: string;
  generation: number;
  status: string;
  started_at: string | null;
  finished_at: string | null;
  owner: string | null;
  note: string | null;
  [key: string]: unknown;
}

export interface MaintenanceState {
  user_generation: number;
  book_generation: number;
  user_fence: MaintenanceFence | null;
  book_fence: MaintenanceFence | null;
}

// ── 快照聚合 ──────────────────────────────────────────────────────────

export interface ScopeView {
  scope_type: ScopeType;
  scope_id: string;
  version: number;
  cursor: number;
  consumed: number | null;
}

export interface PageMeta {
  has_more: boolean;
  limit: number;
  /** thread history 独立分页（3.7）；snapshot history_page 可能没有。 */
  offset?: number;
  next_offset?: number | null;
}

export interface MessagesPage {
  mode: "after" | "before" | "latest" | "none";
  limit: number;
  has_more: boolean;
  latest_seq: number;
  next_after_seq: number;
  next_before_seq: number | null;
}

export interface AgentSessionSummary {
  id: string;
  user_id: string;
  novel_id: string;
  thread_key: string;
  page_cursor: string;
  created_at: string | null;
  archived_at: string | null;
  cleared_at: string | null;
  is_current: boolean;
  /** 只在请求了具体会话时由 snapshot 追加（`read_only`）。 */
  read_only?: boolean;
  /** 独立 history endpoint 的标题/最近活动时间；snapshot 可能没有。 */
  title?: string | null;
  updated_at?: string | null;
  /** 3.7 history endpoint 的摘要可能用 session_id 而非 id。 */
  session_id?: string;
}

/** GET /books/{novel_id}/threads/{thread_key}/history 的读模型契约。 */
export interface ThreadHistorySession {
  id?: string | null;
  session_id?: string | null;
  user_id?: string | null;
  novel_id?: string | null;
  thread_key?: string | null;
  page_cursor?: string | null;
  created_at?: string | null;
  updated_at?: string | null;
  archived_at?: string | null;
  cleared_at?: string | null;
  is_current?: boolean;
  read_only?: boolean;
  title?: string | null;
}

export interface ThreadHistoryResponse {
  kind?: "thread_history";
  sessions: ThreadHistorySession[];
  page: PageMeta;
}

export interface ThreadSnapshotThread {
  user_id: string;
  novel_id: string;
  thread_key: string;
  current_session_id: string | null;
  model_override: string | null;
  thinking_override: unknown;
  state: {
    model_override: string | null;
    thinking_override: unknown;
  };
  queue_state: QueueState;
  queue_reason: QueueReason | null;
  queue_updated_at: string | null;
  updated_at: string | null;
  scope: ScopeView;
}

export interface ThreadSnapshot {
  generated_at: string;
  user_id: string;
  novel_id: string;
  thread_key: string;
  current_session_id: string | null;
  read_only: boolean;
  thread: ThreadSnapshotThread;
  session: AgentSessionSummary | null;
  messages: AgentMessage[];
  messages_page: MessagesPage;
  last_event_cursor: SessionCursor | null;
  artifacts: AgentArtifact[];
  artifacts_page: PageMeta;
  active_run: AgentRun | null;
  active_attempt: AgentAttempt | null;
  queue: ThreadQueueSnapshot;
  queue_state: QueueState;
  queue_reason: QueueReason | null;
  pending_approvals: AgentApproval[];
  approval_history: AgentApproval[];
  approvals_page: PageMeta;
  session_interactions: AgentInteraction[];
  pending_interactions: AgentInteraction[];
  interactions_page: PageMeta;
  questions?: UserQuestion[];
  grants: BookGrants;
  account_state: AccountState | null;
  profile_paused: boolean;
  profile_paused_configured: boolean;
  context_capacity: ContextCapacity | null;
  maintenance: MaintenanceState;
  history_sessions: AgentSessionSummary[];
  history_page: PageMeta;
  scopes: {
    user: ScopeView;
    book: ScopeView;
    thread: ScopeView;
  };
  scope_versions: {
    user: number;
    book: number;
    thread: number;
  };
  /** 当前后端把计划作为 `kind=plan_snapshot` 的 artifact 返回；该可选槽位为
   *  未来直接给当前计划预留（若出现则优先采用）。 */
  plan?: PlanDocument | null;
  [key: string]: unknown;
}

export interface OverviewThread {
  thread_key: string;
  current_session_id: string | null;
  current_session: AgentSessionSummary | null;
  model_override: string | null;
  thinking_override: unknown;
  state: {
    model_override: string | null;
    thinking_override: unknown;
  };
  queue_state: QueueState;
  queue_reason: QueueReason | null;
  /** overview 只给摘要，不带 `items`（不塞队列 payload）。 */
  queue: ThreadQueueSummary;
  active_run: AgentRun | null;
  pending_approval_count: number;
  pending_approval_ids: string[];
  pending_interaction_count: number;
  scope: ScopeView;
  scope_versions: { thread: number };
  updated_at: string | null;
  queue_updated_at: string | null;
}

export interface BookOverview {
  generated_at: string;
  user_id: string;
  novel_id: string;
  scopes: {
    user: ScopeView;
    book: ScopeView;
  };
  scope_versions: {
    user: number;
    book: number;
  };
  thread_count: number;
  threads: OverviewThread[];
  threads_has_more: boolean;
  active_runs: AgentRun[];
  pending_approvals: AgentApproval[];
  pending_approval_count: number;
  pending_interactions: AgentInteraction[];
  pending_interaction_count: number;
  grants: BookGrants;
  account_state: AccountState | null;
  profile_paused: boolean;
  profile_paused_configured: boolean;
  maintenance: MaintenanceState;
  [key: string]: unknown;
}

// ── 事件 payload 的最小已知形状（只标 reducer 会读的字段） ─────────────

export interface RunEventPayload {
  run_id?: string;
  status?: RunStatus;
  status_reason?: string | null;
  inbox_id?: string | null;
  previous_status?: string | null;
  cancel_requested?: boolean;
  maintenance_generation?: number;
  request_id?: string | null;
  ended_at?: string | null;
  error?: string | null;
  [key: string]: unknown;
}

export interface AssistantAttemptPayload {
  attempt_id?: string;
  step?: number;
  harness?: string;
  status?: string;
  message_id?: string | null;
  content_chars?: number;
  tokens_in?: number;
  tokens_out?: number;
  [key: string]: unknown;
}

export interface AssistantMessageEventPayload {
  message_id?: string;
  seq?: number;
  role?: string;
  kind?: string;
  status?: string;
  complete?: boolean;
  request_id?: string;
  inbox_id?: string;
  /** durable 消息完整 payload（process/reasoning_content 等；快照同形）。 */
  payload?: JsonValue;
  [key: string]: unknown;
}

export interface AssistantTextEventPayload {
  text?: string;
  attempt_id?: string;
  [key: string]: unknown;
}

export interface AssistantPlanEventPayload {
  plan?: PlanDocument;
  [key: string]: unknown;
}

export interface ApprovalEventPayload {
  action?: string;
  approval_id?: string;
  status?: ApprovalStatus;
  previous_status?: string | null;
  origin?: string | null;
  run_id?: string | null;
  user_id?: string;
  novel_id?: string | null;
  thread_key?: string | null;
  session_id?: string;
  message_id?: string | null;
  tool_call_id?: string | null;
  tool_name?: string | null;
  args_hash?: string | null;
  preview_hash?: string | null;
  target_versions_json?: string | null;
  tool_policy_hash?: string | null;
  binding_hash?: string | null;
  human_only?: boolean;
  expires_at?: string | null;
  created_at?: string | null;
  decided_at?: string | null;
  decided_by?: string | null;
  supersedes_approval_id?: string | null;
  superseded_by_approval_id?: string | null;
  superseded_at?: string | null;
  reason?: string | null;
  [key: string]: unknown;
}

/** c-agent-client-sync 4.4/4.5：成功写 effect 的权威事件（session durable）。 */
export interface WriteEffectEventPayload {
  effect_id?: string;
  run_id?: string | null;
  tool_call_id?: string | null;
  /** 服务端签发的唯一归属；新事件必须有 message_id（可空仅表示非法/无归属）。 */
  timeline_anchor?: {
    run_id?: string | null;
    message_id?: string | null;
    step_id?: string | null;
    tool_call_id?: string | null;
    order_key?: string | null;
  } | null;
  entity_type?: string;
  entity_id?: string;
  field_path?: string;
  before?: JsonValue;
  after?: JsonValue;
  version_before?: number | null;
  version_after?: number | null;
  undoable?: boolean;
  receipt_message_id?: string | null;
  [key: string]: unknown;
}

/** 版本保护撤销成功事件（带撤销回执消息 id / 恢复前后版本）。 */
export interface WriteEffectUndoneEventPayload {
  effect_id?: string;
  undo_of_effect_id?: string;
  entity_type?: string;
  entity_id?: string;
  field_path?: string;
  restored?: JsonValue;
  replaced?: JsonValue;
  version_before?: number | null;
  version_after?: number | null;
  effect_version_before?: number | null;
  effect_version_after?: number | null;
  undo_receipt_message_id?: string | null;
  [key: string]: unknown;
}

export interface InteractionChangedPayload {
  action?: string;
  interaction_id?: string;
  kind?: string;
  status?: InteractionStatus;
  previous_status?: string | null;
  revision?: number;
  novel_id?: string | null;
  session_id?: string | null;
  target_key?: string | null;
  decided_at?: string | null;
  decided_by?: string | null;
  superseded_by_id?: string | null;
  updated_at?: string | null;
  reason?: string | null;
  [key: string]: unknown;
}

export interface ThreadCurrentSessionChangedPayload {
  action?: string;
  session_id?: string | null;
  current_session_id?: string | null;
  previous_session_id?: string | null;
  [key: string]: unknown;
}

export interface ThreadQueueStateChangedPayload extends Partial<ThreadQueueSummary> {
  [key: string]: unknown;
}

export interface ThreadQueueChangedPayload {
  action?: string;
  inbox_id?: string;
  session_id?: string;
  position?: number;
  status?: QueueItemStatus;
  status_reason?: QueueReason | null;
  run_id?: string | null;
  maintenance_generation?: number;
  previous_status?: string | null;
  previous_reason?: string | null;
  [key: string]: unknown;
}

export interface GrantsChangedPayload {
  action?: string;
  user_id?: string;
  novel_id?: string;
  tier?: GrantTier;
  previous_tier?: string | null;
  [key: string]: unknown;
}

export interface ProfilePausedChangedPayload {
  action?: string;
  paused?: boolean;
  previous_paused?: boolean;
  [key: string]: unknown;
}

export interface AccountStateChangedPayload {
  action?: string;
  user_id?: string;
  deleted?: boolean;
  deleted_at?: string | null;
  cleanup_status?: AccountCleanupStatus | null;
  cleanup_attempts?: number;
  last_error?: string | null;
  signal_version?: number;
  occurred_at?: string | null;
  source?: string | null;
  [key: string]: unknown;
}

export interface FenceChangedPayload {
  action?: string;
  fence_id?: string;
  scope_type?: string;
  scope_id?: string;
  kind?: string;
  generation?: number;
  status?: string;
  active?: boolean;
  owner?: string | null;
  started_at?: string | null;
  finished_at?: string | null;
  [key: string]: unknown;
}

// ── 命令收据 / requestId 映射（2.3；3.6 的 UI 语义留给后续） ─────────────

export type CommandType =
  | "submit_input"
  | "cancel_run"
  | "approve"
  | "deny"
  | "adopt_artifact"
  | "undo_effect"
  | "queue_edit"
  | "queue_remove"
  | "continue_one"
  | "continue_all"
  | "new"
  | "compact"
  | "continue_session"
  | "clear_archived_session"
  | "interaction_edit"
  | "interaction_approve"
  | "interaction_deny"
  | "interaction_withdraw"
  | "question_answer"
  | "account.logout"
  | "account.switch"
  | (string & {});

export interface RequestMapping {
  request_id: string | null;
  inbox_id: string | null;
  run_id: string | null;
  message_id: string | null;
  assistant_message_id: string | null;
}

export interface CommandReceipt<TResult = unknown> {
  ok: boolean;
  command_id: string;
  request_id: string | null;
  command_type: CommandType;
  type: CommandType;
  user_id: string;
  scope: {
    novel_id: string | null;
    thread_key: string | null;
    session_id: string | null;
  };
  novel_id: string | null;
  thread_key: string | null;
  session_id: string | null;
  payload: JsonObject;
  result: TResult;
  replayed: boolean;
  persisted: boolean;
  inbox_id: string | null;
  run_id: string | null;
  message_id: string | null;
  assistant_message_id: string | null;
  status: string | null;
  status_reason: string | null;
  dispatch: JsonObject | null;
  outcome: string | null;
  applied: boolean;
  mapping: RequestMapping;
  [key: string]: unknown;
}

/** `GET /requests/{request_id}` 返回的当前映射文档。 */
export interface RequestMappingDocument extends RequestMapping {
  ok: boolean;
  command_id: string | null;
  status: string | null;
  status_reason: string | null;
  inbox_status: string | null;
  inbox_status_reason: string | null;
  run_status: string | null;
  run_status_reason: string | null;
  novel_id: string;
  thread_key: string;
  session_id: string;
  inbox: {
    id: string;
    request_id: string;
    novel_id: string;
    thread_key: string;
    session_id: string;
    status: string;
    status_reason: string | null;
    position: number;
    run_id: string | null;
    created_at: string | null;
    updated_at: string | null;
    consumed_at: string | null;
  };
  run: {
    id: string;
    status: RunStatus;
    status_reason: string | null;
    inbox_id: string | null;
    session_id: string;
    started_at: string | null;
    ended_at: string | null;
  } | null;
  assistant_message: {
    id: string;
    seq: number;
    status: string;
    created_at: string | null;
  } | null;
}
