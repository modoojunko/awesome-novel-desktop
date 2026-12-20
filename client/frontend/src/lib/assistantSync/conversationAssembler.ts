/**
 * assistant-conversation-timeline：AssistantSyncState → ConversationTimeline 视图装配层。
 *
 * 纯函数，不依赖 React、不 fetch、不改旧 Aui2Dock 的任何行为。把按会话归一化的
 * sync state 转成 `TMessage` 兼容的稳定视图：
 * - 服务端 message id 原样作为 ChatAnywhere id；transient / 本地 echo 使用
 *   `transient:` / `local:` 前缀，明确不是服务端身份（attempt 结算给出服务端
 *   message_id 后直接采用服务端 id，durable message 到达时同 id 原地替换，不重复）。
 * - streaming attempt（durable 前缀 + 暂态 overlay）与 durable message 合并展示，
 *   同一内容和同一会话的无关 state 更新不会重建未变化的 message 对象。
 * - 授权 / 记忆交互 / 产物 / 计划从 state 投影成 cards；没有 binding message 的
 *   卡有单独、确定性的 adapter message id（`adapter:` 前缀）。
 * - `remountKey` 只随 sessionId 变化；同会话 snapshot / event 更新只做消息 diff。
 *
 * 本模块只负责从规范化的 sync state/过程节点/服务端锚点装配稳定视图；
 * ChatAnywhere ref 的 diff/apply 在 chatAdapter.ts，React 桥在 useAssistantSync.ts。
 */

import type { TMessage } from "@agentscope-ai/chat";
import {
  PLAN_SNAPSHOT_ARTIFACT_KIND,
  TERMINAL_RUN_STATUSES,
  TRACE_SNAPSHOT_ARTIFACT_KIND,
  isActiveRunStatus,
  type AgentApproval,
  type AgentArtifact,
  type AgentInteraction,
  type AgentMessage,
  type AgentRun,
  type ApprovalStatus,
  type ContextCapacity,
  type InteractionStatus,
  type JsonValue,
  type PlanDocument,
  type PlanItem,
  type SessionCursor,
  type TerminalRunStatus,
  type UserQuestion,
} from "./protocol";
import { interactionTexts } from "./assistantSyncInteraction";
import { sessionQuestions } from "./userQuestions";
import {
  artifactAnchorMessageId,
  buildProcessCards,
  effectAnchorMessageId,
  processNodeForItem,
  processTimelineNodesFromMessage,
  type ChatTraceThinkingCardData,
  type ChatTraceTextCardData,
  type ChatTraceToolCardData,
  type ProcessItem,
} from "./conversationTimeline";
export type {
  ChatTraceThinkingCardData,
  ChatTraceTextCardData,
  ChatTraceToolCardData,
} from "./conversationTimeline";
import {
  selectAttemptText,
  selectSessionApprovals,
  selectSessionInteractions,
  selectTransientThinking,
  type AssistantSyncState,
  type SessionPlanState,
  type SessionSyncState,
  type SessionTransientSlot,
  type TransientAttemptOverlay,
  type TransientTextSegment,
  type WriteEffectState,
} from "./reducer";

export type ChatCard = NonNullable<TMessage["cards"]>[number];

// ── 文案（固定文案单源） ────────────────────────────────────────────────

/** 授权六态固定文案（superseded 旧卡只读+新卡追加；不混用 expired/cancelled）。 */
export const APPROVAL_STATUS_LABELS: Record<ApprovalStatus, string> = {
  pending: "等待你确认",
  approved: "已允许",
  denied: "已拒绝 · 这一步没有执行",
  expired: "已过期 · 这一步没有执行",
  cancelled: "已取消 · 这一步没有执行",
  superseded: "已失效 · 需重新确认",
};

export function approvalStatusLabel(status: ApprovalStatus): string {
  return APPROVAL_STATUS_LABELS[status] ?? status;
}

/** 记忆确认/敏感画像提案六态固定文案。 */
export const INTERACTION_STATUS_LABELS = {
  pending: "待确认",
  denied: "未记住",
  expired: "已失效 · 依据已变化",
  superseded: "已由新的确认卡替代",
  withdrawn: "已撤下，未保存",
} as const;

export function interactionStatusLabel(
  kind: string | null,
  status: InteractionStatus,
): string {
  if (status === "approved") {
    if (kind === "writing_rule_confirm") return "已记住 · 用于正文";
    if (kind === "profile_proposal") return "已写入作家画像 · 仅用于助手起草";
    return "已确认";
  }
  return (
    INTERACTION_STATUS_LABELS[status as keyof typeof INTERACTION_STATUS_LABELS] ??
    status
  );
}

export function interactionKindLabel(kind: string | null): string {
  if (kind === "writing_rule_confirm") return "写作规矩确认";
  if (kind === "profile_proposal") return "敏感画像提案";
  return kind ?? "交互";
}

/** 终态徽标（run.terminal / 未完成正文的“未完成 · …”分开取） */
export const TERMINAL_STATUS_LABELS: Record<TerminalRunStatus, string> = {
  completed: "已完成",
  cancelled: "已停止",
  failed: "失败",
  interrupted: "已中断",
  budget_exhausted: "达到用量上限",
};

export function terminalStatusLabel(status: TerminalRunStatus): string {
  return TERMINAL_STATUS_LABELS[status] ?? status;
}

/**
 * 未完成正文前缀的固定文案；只在服务端已确认的终态上使用，completed 返回 null。
 * 断线 / 连接重试不走这个 helper（那不是终态）。
 */
export function incompleteLabelForStatus(
  status: TerminalRunStatus | null | undefined,
): string | null {
  switch (status) {
    case "cancelled":
      return "未完成 · 已停止";
    case "failed":
      return "未完成 · 失败";
    case "interrupted":
      return "未完成 · 已中断";
    case "budget_exhausted":
      return "未完成 · 达到用量上限";
    default:
      return null;
  }
}

/** message.status 的 "done" 归一为 completed；未知/运行态返回 null。 */
function asTerminalStatus(value: string | null | undefined): TerminalRunStatus | null {
  if (!value) return null;
  if (value === "done" || value === "completed") return "completed";
  return (TERMINAL_RUN_STATUSES as readonly string[]).includes(value)
    ? (value as TerminalRunStatus)
    : null;
}

// ── 卡片数据形状（与旧 CARD_REGISTRY 的 data 形状兼容，并带 3.x 服务端字段） ──

export interface ChatApprovalCardData {
  approvalId: string;
  /** 旧 GateCard 使用的 id 字段（同一个服务端 approval id） */
  gateId: string;
  preview: unknown;
  humanOnly: boolean;
  projectId?: string;
  status: ApprovalStatus;
  statusLabel: string;
  actionable: boolean;
  readOnly: boolean;
  messageId: string | null;
  runId: string | null;
  toolName: string | null;
  supersedesApprovalId: string | null;
  supersededByApprovalId: string | null;
  expiresAt: string | null;
  /** 3.4：批准时复核绑定用的服务端快照字段（不本地重算）。 */
  argsHash: string | null;
  previewHash: string | null;
  toolPolicyHash: string | null;
  targetVersions: unknown;
  /** 旧 GateCard 的 resolved/expired 兼容字段；新 UI 用 status/statusLabel/actionable。 */
  resolved?: "approved" | "denied";
  expired?: boolean;
}

export interface ChatInteractionCardData {
  interactionId: string;
  kind: string | null;
  kindLabel: string;
  /** 3.5：原提案（original_text，兼容旧 proposal）与当前终稿（final_text）。 */
  originalText: string;
  finalText: string;
  /** final_text 与 original_text 不同（作者改过后确认）。 */
  edited: boolean;
  status: InteractionStatus;
  statusLabel: string;
  actionable: boolean;
  readOnly: boolean;
  payload: unknown;
  revision: number;
  targetKey: string | null;
  sessionId: string | null;
  sourceMessageId: string | null;
  sourceRunId: string | null;
  decidedAt: string | null;
  decidedBy: string | null;
  supersededById: string | null;
  createdAt: string | null;
  updatedAt: string | null;
}

export interface ChatArtifactCardData {
  artifactId: string;
  /** 旧 ArtifactCard 的 cardId（同一个服务端 artifact id） */
  cardId: string;
  kind: string;
  payload: unknown;
  projectId?: string;
  /** 服务端计算的 adopted/stale/draft 等状态（不做客户端推断） */
  status: string;
  serverStatus: string;
  adopted: boolean;
  stale: boolean;
  /** 服务端计算：当前持久状态是否允许采纳（draft + 可写形状）。 */
  adoptable: boolean;
  readOnly: boolean;
  messageId: string | null;
  runId: string | null;
  targetKey: string | null;
  targetVersion: number | string | null;
  adoptedAt: string | null;
  origin: string | null;
}

export interface ChatPolicyGateCardData {
  gateId: string;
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
  readOnly: boolean;
}

export interface ChatPlanCardData {
  /** items 已归一为旧 PlanCard 认识的 pending/active/done/failed。 */
  plan: PlanDocument & { items: PlanItem[] };
  /** 旧 PlanCard 的“还有 N 件没做” */
  incomplete: number;
  incompleteCount: number;
  readOnly: boolean;
  /** 3.11 重新发起入口的数据 hook：只在可输入的当前会话、计划已终态且有未完成项时为真。 */
  canRestart: boolean;
  /** 仅预填用的说明文本；点击不得自动发送（发送仍是新 run）。 */
  restartPrefill: string | null;
  /** 3.11：计划所属 run 正在活跃（当前 run）；live 计划不给重新发起。 */
  live: boolean;
  /** 3.11：计划所属 run 的真实终态（live 期间 null；来源 run.terminal 或 durable message.status）。 */
  terminalStatus: TerminalRunStatus | null;
  /** 计划卡终态徽标（已中断/已停止/本轮失败/达到用量上限/已完成）；无终态证据时 null。 */
  terminalBadge: string | null;
  /** 计划终态说明（按服务端真实终态）；无对应说明时 null。 */
  terminalNote: string | null;
  /** 3.11：同 run 存在 expired 授权 → 计划说明补固定句。 */
  approvalExpired: boolean;
  artifactId: string | null;
  runId: string | null;
  messageId: string | null;
  status: string | null;
}

/** 4.4：写 effect 的回执卡（绑定 receipt_message_id 上的 tool_result 消息）。 */
export interface ChatWriteEffectCardData {
  effectId: string;
  entityType: string;
  entityId: string;
  fieldPath: string;
  before: JsonValue;
  after: JsonValue;
  versionBefore: number | null;
  versionAfter: number | null;
  undoable: boolean;
  receiptMessageId: string | null;
  undoneAt: string | null;
  undoReceiptMessageId: string | null;
  createdAt: string | null;
  /** 只有可撤销、未撤销、非只读且 v2 已允许动作时才显示撤销按钮。 */
  canUndo: boolean;
  readOnly: boolean;
  domain: string | null;
}

/** 服务端终态的 notice 卡数据（只给未完成正文加固定“未完成 · …”标记）。
 *  只有 message.status / payload.status 解析出服务端终态时才出现；客户端断线不产生。 */
export interface ChatTerminalNoticeData {
  status: TerminalRunStatus | null;
  label: string;
  statusReason: string | null;
  /** 同一 run 有服务端 expired 授权时，注明授权过期说明（不推断因果，只转述）。 */
  approvalExpired: boolean;
}

export const TERMINAL_NOTICE_CARD_CODE = "terminal_notice";

// ── 消息视图 ────────────────────────────────────────────────────────────

export type ChatMessageSource = "durable" | "transient" | "local" | "card";

export interface ChatMessageMeta {
  source: ChatMessageSource;
  seq: number | null;
  kind: string | null;
  /** 原始服务端 status（message.status / attempt.status） */
  status: string | null;
  terminalStatus: TerminalRunStatus | null;
  incomplete: boolean;
  incompleteLabel: string | null;
  streaming: boolean;
  readOnly: boolean;
  requestId: string | null;
  runId: string | null;
  attemptId: string | null;
}

/** 与 ChatAnywhere TMessage 结构兼容；多出的 meta 不影响旧 props。 */
export interface ChatMessage extends TMessage {
  meta: ChatMessageMeta;
}

export interface ChatTerminalView {
  runId: string | null;
  status: TerminalRunStatus;
  label: string;
  statusReason: string | null;
  endedAt: string | null;
  inboxId: string | null;
  budget: JsonValue | null;
}

/** 已回答问题的回显卡：数据只来自 durable question，不本地推算。 */
export interface ChatQuestionAnswerCardData {
  question: UserQuestion;
}

export interface ChatSessionView {
  sessionId: string | null;
  /** 只有 sessionId 变化才变；可直接当作 ChatAnywhere 的 React key。 */
  remountKey: string;
  messages: ChatMessage[];
  hasSession: boolean;
  readOnly: boolean;
  isCurrent: boolean;
  streaming: boolean;
  run: AgentRun | null;
  terminal: ChatTerminalView | null;
  plan: ChatPlanCardData | null;
  approvals: AgentApproval[];
  interactions: AgentInteraction[];
  artifacts: AgentArtifact[];
  contextCapacity: ContextCapacity | null;
  cursor: SessionCursor | null;
}

export interface AssistantLocalEcho {
  requestId: string;
  content: string;
  sessionId?: string | null;
  role?: "user";
}

export interface ChatViewOptions {
  /** 旧 GateCard / ArtifactCard 需要的 projectId（可选）。 */
  projectId?: string;
  /** 提交到接受收据之间、由调用方持有的本地 echo；用 `local:` 临时身份。 */
  localEchoes?: readonly AssistantLocalEcho[];
  /** seq ≤ 该值的消息标记 history（可选；只读历史会话默认全部 history）。 */
  historyBeforeSeq?: number;
  /**
   * 仅把卡片冻结为只读（不改变消息的 history/readOnly 标记）。用于 3.2 的 v2
   * v2 路径：消息已由新 store 渲染，但审批/产物/交互卡按钮的 v2 命令接线分别属于
   * 3.4/3.5；冻结卡片可避免误打旧 approve/adopt 端点。默认 false（旧行为不变）。
   */
  cardsReadOnly?: boolean;
  /**
   * 3.11：v2 的卡片动作仍被 cardsReadOnly 冻结，但计划卡“重新发起”已在本批
   * 接通——仅允许在真实可输入的当前会话（非只读历史）里给出手动预填入口。
   * 默认沿用 !cardsReadOnly（既有 caller 不带此项时行为不变）。
   */
  allowPlanRestart?: boolean;
  /**
   * 3.5：v2 的 cardsReadOnly 仍冻结 gate/artifact 等其它卡；仅放行
   * agent_interactions 的确认/拒绝/撤下/修改命令。默认 false（旧行为不变）。
   */
  allowInteractionActions?: boolean;
  /**
   * 3.4：v2 的 cardsReadOnly 不再冻结授权卡；仅 pending 的当前会话授权卡可按
   * 服务端 approval 记录走 approve/deny 命令。默认 false（旧行为不变）。
   */
  allowApprovalActions?: boolean;
  /**
   * 4.4：v2 的 cardsReadOnly 不再冻结写 effect 的撤销入口；只有 undoable 且
   * 未撤销的 effect 才可操作。默认 false（旧行为不变）。
   */
  allowEffectActions?: boolean;
  /**
   * 1.4：v2 的 cardsReadOnly 不再冻结产物卡的采纳入口；只有服务端计算
   * ``adoptable === true`` 且当前会话可输入的 draft 卡才可按命令采纳。默认
   * false（既有 caller 的卡片仍只读）。
   */
  allowArtifactActions?: boolean;
}

export function chatSessionRemountKey(sessionId: string | null): string {
  return `assistant-sync-chat:${sessionId ?? "none"}`;
}

export function localEchoMessageId(requestId: string): string {
  return `local:${requestId}`;
}

// ── 小工具 ──────────────────────────────────────────────────────────────

function asRecord(value: unknown): Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {};
}

function sameRefList(
  a: readonly unknown[] | undefined,
  b: readonly unknown[] | undefined,
): boolean {
  if (a === b) return true;
  if (!a || !b || a.length !== b.length) return false;
  for (let i = 0; i < a.length; i += 1) {
    if (!Object.is(a[i], b[i])) return false;
  }
  return true;
}

function sameInputs(a: readonly unknown[], b: readonly unknown[]): boolean {
  return a.length === b.length && sameRefList(a, b);
}

function sortedSegments(
  segments: Record<string, TransientTextSegment>,
): TransientTextSegment[] {
  return Object.values(segments).sort((a, b) => a.offset - b.offset);
}

/** 与 reducer 的 joinTransientSegments 同算法（overlay → 绝对 offset 文本）。 */
function joinSegments(segments: Record<string, TransientTextSegment>, base: string): string {
  let text = base;
  for (const segment of sortedSegments(segments)) {
    if (segment.offset > text.length) break;
    text = text.slice(0, segment.offset) + segment.text;
  }
  return text;
}

/**
 * streaming 前缀 + durable 正文：前缀/包含关系取更长者，非前缀时只补重叠、不双写。
 * 暂态 overlay 通常从 durable 前缀末尾 continue；durable settlement 迟到时也不会
 * 让同一段文字出现两次。
 */
export function mergeStreamAndDurable(
  durable: string,
  streaming: string,
): string {
  if (!streaming) return durable;
  if (!durable) return streaming;
  if (durable.startsWith(streaming) || durable.includes(streaming)) return durable;
  if (streaming.startsWith(durable) || streaming.includes(durable)) return streaming;
  const max = Math.min(durable.length, streaming.length);
  for (let overlap = max; overlap > 0; overlap -= 1) {
    if (durable.endsWith(streaming.slice(0, overlap))) {
      return durable + streaming.slice(overlap);
    }
  }
  // 完全不重叠：暂态是此前未交付的续写，补尾部而不是丢掉。
  return durable + streaming;
}

function sortApprovals(list: AgentApproval[]): AgentApproval[] {
  return [...list].sort((a, b) => {
    const left = a.created_at ?? "";
    const right = b.created_at ?? "";
    if (left !== right) return left < right ? -1 : 1;
    return a.id.localeCompare(b.id);
  });
}

function sortInteractions(list: AgentInteraction[]): AgentInteraction[] {
  return [...list].sort((a, b) => {
    const left = a.created_at ?? "";
    const right = b.created_at ?? "";
    if (left !== right) return left < right ? -1 : 1;
    return a.id.localeCompare(b.id);
  });
}

function approvalActionable(approval: AgentApproval, readOnly: boolean): boolean {
  if (readOnly || approval.status !== "pending") return false;
  if (approval.actionable !== undefined) return approval.actionable === true;
  return approval.origin === "runtime";
}

function interactionActionable(
  interaction: AgentInteraction,
  readOnly: boolean,
): boolean {
  if (readOnly || interaction.status !== "pending") return false;
  if (interaction.actionable !== undefined) return interaction.actionable === true;
  return true;
}

// ── 卡片构造 ────────────────────────────────────────────────────────────

function approvalCardData(
  approval: AgentApproval,
  readOnly: boolean,
  projectId: string | undefined,
): ChatApprovalCardData {
  const data: ChatApprovalCardData = {
    approvalId: approval.id,
    gateId: approval.id,
    preview: approval.preview ?? {},
    humanOnly: Boolean(approval.human_only),
    status: approval.status,
    statusLabel: approvalStatusLabel(approval.status),
    actionable: approvalActionable(approval, readOnly),
    // Terminal cards are read-only even when current-session pending cards are
    // allowed to call commands (3.4); superseded/expired/cancelled never act.
    readOnly: readOnly || approval.status !== "pending",
    messageId: approval.message_id,
    runId: approval.run_id,
    toolName: approval.tool_name,
    supersedesApprovalId: approval.supersedes_approval_id,
    supersededByApprovalId: approval.superseded_by_approval_id,
    expiresAt: approval.expires_at,
    argsHash: approval.args_hash ?? null,
    previewHash: approval.preview_hash ?? null,
    toolPolicyHash: approval.tool_policy_hash ?? null,
    targetVersions: approval.target_versions,
  };
  if (projectId !== undefined) data.projectId = projectId;
  if (approval.status === "approved") data.resolved = "approved";
  if (approval.status === "denied") data.resolved = "denied";
  if (approval.status === "expired") data.expired = true;
  return data;
}

function interactionCardData(
  interaction: AgentInteraction,
  readOnly: boolean,
): ChatInteractionCardData {
  const texts = interactionTexts(interaction.payload);
  return {
    interactionId: interaction.id,
    kind: interaction.kind,
    kindLabel: interactionKindLabel(interaction.kind),
    originalText: texts.originalText,
    finalText: texts.finalText,
    edited: texts.edited,
    status: interaction.status,
    statusLabel: interactionStatusLabel(interaction.kind, interaction.status),
    actionable: interactionActionable(interaction, readOnly),
    readOnly,
    payload: interaction.payload,
    revision: interaction.revision,
    targetKey: interaction.target_key,
    sessionId: interaction.session_id,
    sourceMessageId: interaction.source_message_id,
    sourceRunId: interaction.source_run_id,
    decidedAt: interaction.decided_at,
    decidedBy: interaction.decided_by,
    supersededById: interaction.superseded_by_id,
    createdAt: interaction.created_at,
    updatedAt: interaction.updated_at,
  };
}

function artifactCardData(
  artifact: AgentArtifact,
  readOnly: boolean,
  projectId: string | undefined,
): ChatArtifactCardData {
  const status = artifact.status || "draft";
  const stale = artifact.stale === true || status === "stale";
  const adoptable = artifact.adoptable === true;
  const data: ChatArtifactCardData = {
    artifactId: artifact.id,
    cardId: artifact.id,
    kind: artifact.kind,
    payload: artifact.payload,
    status,
    serverStatus: artifact.status,
    adopted: status === "adopted",
    stale,
    adoptable,
    // 只读来源（历史/默认冻结）或服务端不可采纳 → 卡面不给操作。采纳结果
    // 不做本地推算：刷新后由服务端 status/adoptable 决定。
    readOnly: readOnly || !adoptable,
    messageId: artifact.message_id,
    runId: artifact.run_id,
    targetKey: artifact.target_key,
    targetVersion: artifact.target_version,
    adoptedAt: artifact.adopted_at,
    origin: artifact.origin,
  };
  if (projectId !== undefined) data.projectId = projectId;
  return data;
}

function normalizePlan(plan: PlanDocument): PlanDocument & { items: PlanItem[] } {
  const items = Array.isArray(plan.items) ? plan.items : [];
  return {
    ...plan,
    items: items.map((item, index) => {
      const status = item?.status;
      return {
        ...(item ?? {}),
        id: item?.id ?? `plan-item-${index}`,
        title:
          typeof item?.title === "string" ? item.title : String(item?.title ?? ""),
        status:
          status === "done" || status === "active" || status === "failed"
            ? status
            : "pending",
      };
    }),
  };
}

/** 3.11 计划卡终态徽标与说明（故意不混用 run 终态与“未完成”正文标记）。 */
export const PLAN_TERMINAL_COPY: Record<
  TerminalRunStatus,
  { badge: string; note: string | null }
> = {
  completed: { badge: "已完成", note: null },
  cancelled: {
    badge: "已停止",
    note: "你停止了这一轮，已生成的内容保留。未完成项没有执行。",
  },
  failed: {
    badge: "本轮失败",
    note: "这一轮没有完成。已生成的内容保留，可重新发起。",
  },
  interrupted: {
    badge: "已中断",
    note: "应用重新打开，这一轮没有完成。未完成项不会自动继续。",
  },
  budget_exhausted: { badge: "达到用量上限", note: null },
};

/** 重新发起只是可编辑预填说明：必须含未完成项 + 固定检查语，绝不带自动续跑语义。 */
export function buildPlanRestartPrefill(items: PlanItem[]): string {
  const unfinished = items.filter((item) => item.status !== "done");
  const titles = unfinished
    .map((item) => (item.title ?? "").trim())
    .filter(Boolean);
  const rest = titles.length ? `：${titles.join("、")}` : "";
  return (
    "请重新发起这个计划。\n" +
    "先检查当前进度，不要重复已完成内容。\n" +
    `还有 ${unfinished.length} 件没做${rest}`
  );
}

/** 从同 run 的 durable 终态 message（不依赖 live lastTerminal）恢复计划终态。 */
function planTerminalStatus(
  planState: SessionPlanState,
  session: SessionSyncState,
): TerminalRunStatus | null {
  const runId = planState.runId;
  if (runId && session.run?.id === runId) return null; // 本计划所属 run 仍在活跃
  if (!runId) return null;
  if (session.lastTerminal && session.lastTerminal.runId === runId) {
    return session.lastTerminal.status;
  }
  // snapshot 重载没有 lastTerminal：同一 run 的终态 assistant message 是 durable 证据。
  let status: TerminalRunStatus | null = null;
  let bestSeq = -1;
  for (const message of session.messages) {
    if (message.run_id !== runId || message.role !== "assistant") continue;
    const terminal = messageTerminal(message);
    if (terminal && message.seq >= bestSeq) {
      status = terminal;
      bestSeq = message.seq;
    }
  }
  return status;
}

function planCardData(
  planState: SessionPlanState,
  session: SessionSyncState,
  readOnly: boolean,
  approvals: AgentApproval[] = [],
  allowPlanRestart: boolean = !readOnly,
): ChatPlanCardData {
  const plan = normalizePlan(planState.plan);
  const incomplete = plan.items.filter((item) => item.status !== "done").length;
  const activeRunId = session.run?.id ?? null;
  const planLive = Boolean(
    session.run && (planState.runId === null || planState.runId === activeRunId),
  );
  const planReadOnly = readOnly || !planLive;
  const terminalStatus = planTerminalStatus(planState, session);
  const terminalCopy = terminalStatus ? PLAN_TERMINAL_COPY[terminalStatus] : null;
  const canRestart =
    allowPlanRestart &&
    session.readOnly !== true &&
    session.isCurrent !== false &&
    terminalStatus !== null &&
    incomplete > 0;
  const approvalExpired = Boolean(
    planState.runId &&
      approvals.some(
        (approval) =>
          approval.status === "expired" && approval.run_id === planState.runId,
      ),
  );
  return {
    plan,
    incomplete,
    incompleteCount: incomplete,
    readOnly: planReadOnly,
    canRestart,
    restartPrefill: canRestart ? buildPlanRestartPrefill(plan.items) : null,
    live: planLive,
    terminalStatus,
    terminalBadge: terminalCopy?.badge ?? null,
    terminalNote: terminalCopy?.note ?? null,
    approvalExpired,
    artifactId: planState.artifactId,
    runId: planState.runId,
    messageId: planState.messageId,
    status: planState.status,
  };
}

// ── durable message payload（process / tool）→ 旧卡面数据 ────────────────

interface ChronologicalNarration {
  messageId: string;
  stepId: string;
  text: string;
}

/**
 * 旧数据把一轮 run 的旁白聚合进最终 assistant.content、把过程节点集中挂在
 * 最终消息上；直接渲染会把全部旁白排在全部思考/工具之前。这里按
 * process.orderKey 把中间 tool_call 消息的旁白重新插回对应工具节目前，
 * 并从最终聚合正文里剥掉这些旁白（最终回答仍留在 content）。
 *
 * 只有能按 stepId 对上、且旁白确实位于聚合正文开头时才做重排；旧/不完整
 * 数据保持原样，避免误吞正文。
 */
function chronologicalNarrationsByMessage(messages: readonly AgentMessage[]): {
  byMessage: Map<string, ChronologicalNarration[]>;
  coveredMessageIds: Set<string>;
  strippedContent: Map<string, string>;
} {
  const toolCallNarration = new Map<string, ChronologicalNarration>();
  for (const message of messages) {
    if (message.role !== "assistant") continue;
    const payload = asRecord(message.payload);
    const calls = Array.isArray(payload.tool_calls) ? payload.tool_calls : [];
    const text = String(message.content ?? "").trim();
    if (!text) continue;
    for (const rawCall of calls) {
      const call = asRecord(rawCall);
      const stepId = String(call.id ?? "").trim();
      if (stepId && !toolCallNarration.has(stepId)) {
        toolCallNarration.set(stepId, { messageId: message.id, stepId, text });
      }
    }
  }

  const byMessage = new Map<string, ChronologicalNarration[]>();
  const coveredMessageIds = new Set<string>();
  const strippedContent = new Map<string, string>();
  // native 协议的 tool_call_id（call_…）与 process.stepId 可能不同；tool_result
  // 同时带两者，用它做别名桥接，保证 native 多轮工具也能按真实顺序插回旁白。
  const stepAlias = new Map<string, string>();
  for (const message of messages) {
    if (!isToolLikeMessage(message)) continue;
    const payload = asRecord(message.payload);
    const stepId = typeof payload.stepId === "string" ? payload.stepId : "";
    const callId =
      message.tool_call_id ||
      (typeof payload.tool_call_id === "string" ? payload.tool_call_id : "");
    if (stepId && callId && stepId !== callId) stepAlias.set(stepId, callId);
  }
  for (const message of messages) {
    if (message.role !== "assistant") continue;
    const nodes = processTimelineNodesFromMessage(message);
    if (nodes.length === 0) continue;
    const accepted: ChronologicalNarration[] = [];
    const seenMessageIds = new Set<string>();
    let remaining = String(message.content ?? "");
    for (const node of nodes) {
      if (node.data.kind !== "tool" || !node.data.stepId) continue;
      const found =
        toolCallNarration.get(node.data.stepId) ??
        (node.data.toolCallId
          ? toolCallNarration.get(node.data.toolCallId)
          : undefined) ??
        (stepAlias.get(node.data.stepId)
          ? toolCallNarration.get(stepAlias.get(node.data.stepId) ?? "")
          : undefined);
      if (
        !found ||
        found.messageId === message.id ||
        seenMessageIds.has(found.messageId)
      ) {
        continue;
      }
      const leading = remaining.trimStart();
      if (!leading.startsWith(found.text)) {
        // 顺序对不上就不做局部重排，保持旧展示，不能猜着吞正文。
        accepted.length = 0;
        break;
      }
      remaining = leading.slice(found.text.length).trimStart();
      seenMessageIds.add(found.messageId);
      accepted.push(found);
    }
    if (accepted.length === 0) continue;
    byMessage.set(message.id, accepted);
    for (const item of accepted) coveredMessageIds.add(item.messageId);
    strippedContent.set(message.id, remaining);
  }
  return { byMessage, coveredMessageIds, strippedContent };
}

function processCardsForMessage(
  message: AgentMessage,
  narrations: readonly ChronologicalNarration[] = [],
): ChatCard[] {
  const nodes = processTimelineNodesFromMessage(message);
  // 新服务端 payload.process 自带按发生顺序记录的 text 节点：直接交给统一
  // 构造器；旧数据没有 text 节点时才用中间 tool_call 消息的旁白投影补齐。
  if (nodes.some((node) => node.data.kind === "text")) {
    return buildProcessCards(nodes) as ChatCard[];
  }
  const cards: ChatCard[] = [];
  const inserted = new Set<string>();
  for (const node of nodes) {
    if (node.data.kind === "tool" && node.data.stepId) {
      const narration = narrations.find(
        (item) =>
          item.stepId === node.data.stepId && !inserted.has(item.stepId),
      );
      if (narration) {
        inserted.add(narration.stepId);
        cards.push({
          code: "trace_text",
          id: `trace-text:${narration.messageId}:${node.data.stepId}`,
          data: { text: narration.text } satisfies ChatTraceTextCardData,
        });
      }
    }
    cards.push(...(buildProcessCards([node]) as ChatCard[]));
  }
  return cards;
}

function toolMessageCards(message: AgentMessage): ChatCard[] {
  const payload = asRecord(message.payload);
  if (message.kind === "tool_call") {
    const toolCalls = Array.isArray(payload.tool_calls) ? payload.tool_calls : [];
    const first = asRecord(toolCalls[0]);
    const fn = asRecord(first.function);
    const name =
      typeof fn.name === "string" && fn.name
        ? fn.name
        : typeof payload.tool === "string"
          ? payload.tool
          : "tool";
    return [
      {
        code: "trace_tool",
        id: `tool-call-${message.tool_call_id ?? message.id}`,
        data: {
          tool: name,
          args: typeof fn.arguments === "string" ? fn.arguments : undefined,
          running: false,
        } satisfies ChatTraceToolCardData,
      },
    ];
  }
  if (message.kind === "tool_result" || message.role === "tool") {
    return [
      {
        code: "trace_tool",
        id: `tool-result-${message.tool_call_id ?? message.id}`,
        data: {
          tool:
            typeof payload.tool === "string" && payload.tool
              ? payload.tool
              : "tool",
          note: message.content,
          args:
            payload.args === undefined
              ? undefined
              : JSON.stringify(payload.args),
          ok: typeof payload.ok === "boolean" ? payload.ok : undefined,
          running: false,
          interrupted:
            typeof payload.ok === "boolean" ? !payload.ok : undefined,
        } satisfies ChatTraceToolCardData,
      },
    ];
  }
  return [];
}

function messageToolCallIds(message: AgentMessage): string[] {
  const ids = new Set<string>();
  if (message.tool_call_id) ids.add(message.tool_call_id);
  const payload = asRecord(message.payload);
  if (typeof payload.tool_call_id === "string" && payload.tool_call_id) {
    ids.add(payload.tool_call_id);
  }
  if (typeof payload.stepId === "string" && payload.stepId) {
    ids.add(payload.stepId);
  }
  if (Array.isArray(payload.tool_calls)) {
    for (const entry of payload.tool_calls) {
      const call = asRecord(entry);
      if (typeof call.id === "string" && call.id) ids.add(call.id);
    }
  }
  return [...ids];
}

function addProcessToolCallIds(ids: Set<string>, items: readonly ProcessItem[]): void {
  for (const item of items) {
    if (item.kind !== "tool") continue;
    if (item.toolCallId) ids.add(item.toolCallId);
    if (item.stepId) ids.add(item.stepId);
  }
}

function isToolLikeMessage(message: AgentMessage): boolean {
  return (
    message.kind === "tool_call" ||
    message.kind === "tool_result" ||
    message.role === "tool"
  );
}

/** tool_result 的正文只进工具卡；assistant tool_call 的 content 是调用工具前的
 * 已交付叙述，必须保留成气泡正文（不能因 kind=tool_call 丢掉）。 */
function clearsMessageContent(message: AgentMessage): boolean {
  return message.role === "tool" || message.kind === "tool_result";
}

function chatRoleFor(message: AgentMessage): "user" | "assistant" | "system" {
  if (message.role === "user") return "user";
  if (message.role === "system") return "system";
  // ChatAnywhere 只认三种 role；tool/event/未知行由工具卡或 assistant 气泡承接。
  return "assistant";
}

function messageTerminal(message: AgentMessage): TerminalRunStatus | null {
  const payload = asRecord(message.payload);
  return (
    asTerminalStatus(message.status) ??
    asTerminalStatus(typeof payload.status === "string" ? payload.status : null)
  );
}

function messageRequestId(message: AgentMessage): string | null {
  const payload = asRecord(message.payload);
  if (typeof payload.request_id === "string" && payload.request_id) {
    return payload.request_id;
  }
  if (typeof payload.requestId === "string" && payload.requestId) {
    return payload.requestId;
  }
  return null;
}

function messageIsIncomplete(
  message: AgentMessage,
  terminal: TerminalRunStatus | null,
): boolean {
  if (terminal) return terminal !== "completed";
  return asRecord(message.payload).incomplete === true;
}

function displayStatusFor(
  terminal: TerminalRunStatus | null,
  streaming: boolean,
  role: ChatMessage["role"],
): TMessage["msgStatus"] | undefined {
  if (streaming) return "generating";
  if (terminal === "failed") return "error";
  if (terminal && terminal !== "completed") return "interrupted";
  if (role === "assistant") return "finished";
  return undefined;
}

// ── 暂态合并 ────────────────────────────────────────────────────────────

interface TransientCandidate {
  id: string;
  content: string;
  thinking: string;
  processItems: ProcessItem[];
  streaming: boolean;
  status: string | null;
  attemptId: string | null;
  runId: string | null;
  messageId: string | null;
  sourceRefs: unknown[];
  sortKey: string;
}

function addCandidate(
  map: Map<string, TransientCandidate>,
  candidate: TransientCandidate,
): void {
  const previous = map.get(candidate.id);
  if (!previous) {
    map.set(candidate.id, candidate);
    return;
  }
  map.set(candidate.id, {
    ...previous,
    content: mergeStreamAndDurable(previous.content, candidate.content),
    thinking:
      candidate.thinking.length > previous.thinking.length
        ? candidate.thinking
        : previous.thinking,
    processItems:
      candidate.processItems.length >= previous.processItems.length
        ? candidate.processItems
        : previous.processItems,
    streaming: previous.streaming || candidate.streaming,
    status: candidate.status ?? previous.status,
    attemptId: previous.attemptId ?? candidate.attemptId,
    runId: previous.runId ?? candidate.runId,
    messageId: previous.messageId ?? candidate.messageId,
    sourceRefs: [...previous.sourceRefs, ...candidate.sourceRefs],
    sortKey: previous.sortKey || candidate.sortKey,
  });
}

function candidatesForSession(
  state: AssistantSyncState,
  session: SessionSyncState,
  slot: SessionTransientSlot,
): Map<string, TransientCandidate> {
  const result = new Map<string, TransientCandidate>();
  const attempt = session.attempt;
  const slotRef = state.transient[session.id] ?? null;

  if (attempt) {
    const runId = attempt.run_id || session.run?.id || "";
    const content = selectAttemptText(state, session.id);
    const thinking = selectTransientThinking(
      state,
      session.id,
      runId,
      attempt.id,
    );
    const liveProcess = state.liveProcesses?.[session.id]?.[runId] ?? null;
    const liveItems = liveProcess ? liveProcess.items : [];
    const runActive = Boolean(
      session.run && isActiveRunStatus(session.run.status),
    );
    if (content || thinking || liveItems.length > 0 || runActive) {
      const serverMessageId = attempt.message_id ?? null;
      const id =
        serverMessageId ??
        `transient:${session.id}:${runId}:${attempt.id}`;
      addCandidate(result, {
        id,
        content,
        thinking,
        processItems: liveItems,
        streaming: Boolean(
          session.run && isActiveRunStatus(session.run.status),
        ),
        status: attempt.status ?? null,
        attemptId: attempt.id,
        runId,
        messageId: serverMessageId,
        sourceRefs: [attempt, slotRef, liveProcess],
        sortKey: `${runId}:${attempt.id}`,
      });
    }
  }

  for (const overlay of Object.values(slot)) {
    if (
      attempt &&
      overlay.runId === (attempt.run_id || session.run?.id || "") &&
      overlay.attemptId === attempt.id
    ) {
      continue;
    }
    const content = joinSegments(overlay.textSegments, "");
    const thinking = joinSegments(overlay.thinkingSegments, "");
    if (!content && !thinking) continue;
    const serverMessageId = overlay.messageId ?? null;
    const id =
      serverMessageId ??
      `transient:${session.id}:${overlay.runId}:${overlay.attemptId ?? ""}`;
    addCandidate(result, {
      id,
      content,
      thinking,
      processItems: [],
      streaming: Boolean(
        session.run && isActiveRunStatus(session.run.status),
      ),
      status: overlay.lastType,
      attemptId: overlay.attemptId,
      runId: overlay.runId,
      messageId: serverMessageId,
      sourceRefs: [overlay, slotRef],
      sortKey: `${overlay.runId}:${overlay.attemptId ?? ""}`,
    });
  }

  if (!attempt && session.durableText) {
    const runId = session.run?.id ?? "";
    addCandidate(result, {
      id: `transient:durable:${session.id}:${runId || "none"}`,
      content: session.durableText,
      thinking: "",
      processItems: [],
      streaming: Boolean(
        session.run && isActiveRunStatus(session.run.status),
      ),
      status: null,
      attemptId: null,
      runId,
      messageId: null,
      sourceRefs: [session.durableText, session.run],
      sortKey: "zz-durable-text",
    });
  }

  return result;
}

// ── view builder（带同会话 message 对象复用） ────────────────────────────

interface CachedMessage {
  inputs: unknown[];
  message: ChatMessage;
}

interface ViewCache {
  sessionId: string | null;
  session: SessionSyncState | undefined;
  transient: SessionTransientSlot;
  approvals: AgentApproval[];
  interactions: AgentInteraction[];
  questions: UserQuestion[];
  echoes: AssistantLocalEcho[];
  /** thread 队列里已接受的 request_id 会让同 request 的本地 echo 退场；必须进 deps。 */
  queueRequestIds: string[];
  projectId: string | undefined;
  historyBeforeSeq: number | undefined;
  cardsReadOnly: boolean;
  allowPlanRestart: boolean;
  allowInteractionActions: boolean;
  allowApprovalActions: boolean;
  allowEffectActions: boolean;
  allowArtifactActions: boolean;
  view: ChatSessionView;
  records: Map<string, CachedMessage>;
}

function echoEqual(a: AssistantLocalEcho, b: AssistantLocalEcho): boolean {
  return (
    a.requestId === b.requestId &&
    a.content === b.content &&
    (a.role ?? "user") === (b.role ?? "user") &&
    (a.sessionId ?? null) === (b.sessionId ?? null)
  );
}

function filterEchoes(
  echoes: readonly AssistantLocalEcho[] | undefined,
  sessionId: string | null,
): AssistantLocalEcho[] {
  if (!echoes?.length) return [];
  return echoes.filter(
    (echo) => echo.sessionId == null || echo.sessionId === sessionId,
  );
}

function queueRequestIdsFor(
  state: AssistantSyncState,
  session: SessionSyncState | undefined,
): string[] {
  const thread = session ? state.threads[session.threadScopeId] : undefined;
  const ids = new Set<string>();
  for (const item of thread?.queue.items ?? []) {
    if (item.request_id) ids.add(item.request_id);
  }
  return [...ids].sort();
}

function sameEchoList(
  a: readonly AssistantLocalEcho[],
  b: readonly AssistantLocalEcho[],
): boolean {
  if (a === b) return true;
  if (a.length !== b.length) return false;
  for (let i = 0; i < a.length; i += 1) {
    if (!echoEqual(a[i], b[i])) return false;
  }
  return true;
}

function buildViewWithCache(
  state: AssistantSyncState,
  sessionId: string | null,
  options: ChatViewOptions,
  previous: ViewCache | undefined,
): { view: ChatSessionView; cache: ViewCache } {
  const session = sessionId ? state.sessions[sessionId] : undefined;
  const slot = (sessionId && state.transient[sessionId]) || EMPTY_TRANSIENT;
  const approvalsRaw = session ? selectSessionApprovals(state, session.id) : [];
  const interactionsRaw = session
    ? selectSessionInteractions(state, session.id)
    : [];
  const answeredQuestions = session
    ? sessionQuestions(state, session.id).filter(
        (question) =>
          question.status === "answered" || question.status === "skipped",
      )
    : [];
  const echoes = filterEchoes(options.localEchoes, sessionId);
  const queueRequestIds = queueRequestIdsFor(state, session);
  const projectId = options.projectId;
  const historyBeforeSeq = options.historyBeforeSeq;

  const reuse = previous && previous.sessionId === sessionId ? previous.records : undefined;
  const records = new Map<string, CachedMessage>();

  const take = (id: string, inputs: unknown[], build: () => ChatMessage): ChatMessage => {
    const old = reuse?.get(id);
    if (old && sameInputs(old.inputs, inputs)) {
      records.set(id, old);
      return old.message;
    }
    const message = build();
    records.set(id, { inputs, message });
    return message;
  };

  const readOnly = !session || session.readOnly || session.isCurrent === false;
  // 消息的 history/readOnly 语义仍由会话决定；卡片动作另可被 v2 路径冻结。
  const cardsReadOnly = readOnly || options.cardsReadOnly === true;
  const interactionsReadOnly =
    readOnly || (cardsReadOnly && options.allowInteractionActions !== true);
  const approvalsReadOnly =
    readOnly || (cardsReadOnly && options.allowApprovalActions !== true);
  const effectsReadOnly =
    readOnly || (cardsReadOnly && options.allowEffectActions !== true);
  const artifactsReadOnly =
    readOnly || (cardsReadOnly && options.allowArtifactActions !== true);
  const isCurrent = Boolean(session?.isCurrent);
  const run = session?.run ?? null;
  const runActive = Boolean(run && isActiveRunStatus(run.status));
  const historyFlag = (seq: number | null): boolean =>
    readOnly || (seq !== null && historyBeforeSeq !== undefined && seq <= historyBeforeSeq);

  const allowPlanRestart = options.allowPlanRestart ?? !cardsReadOnly;
  const plan = session?.plan
    ? planCardData(
        session.plan,
        session,
        cardsReadOnly,
        approvalsRaw,
        allowPlanRestart,
      )
    : null;

  const messageById = new Map<string, AgentMessage>();
  for (const m of session?.messages ?? []) messageById.set(m.id, m);

  const answerQuestionsByMessage = new Map<string, UserQuestion[]>();
  const standaloneAnsweredQuestions: UserQuestion[] = [];
  for (const question of answeredQuestions) {
    const anchor =
      question.message_id && messageById.has(question.message_id)
        ? question.message_id
        : null;
    if (anchor) {
      const list = answerQuestionsByMessage.get(anchor) ?? [];
      list.push(question);
      answerQuestionsByMessage.set(anchor, list);
    } else {
      standaloneAnsweredQuestions.push(question);
    }
  }

  // 4.4：effect 以 receipt_message_id 回到对应 tool_result 回执；adopt_artifact
  // 等命令型 effect 没有回执消息：按 artifact/tool_call_id/run 时刻归位，
  // 避免写入/撤销卡永远追加在对话末尾。仍找不到才留独立卡。
  const effectByMessage = new Map<string, WriteEffectState[]>();
  const standaloneEffects: WriteEffectState[] = [];
  for (const effect of Object.values(state.writeEffects ?? {})) {
    if (session && effect.sessionId !== session.id) continue;
    const target =
      session !== undefined
        ? effectAnchorMessageId(effect, session.messages, session.artifacts)
        : null;
    if (target) {
      const list = effectByMessage.get(target) ?? [];
      list.push(effect);
      effectByMessage.set(target, list);
    } else {
      standaloneEffects.push(effect);
    }
  }
  const effectCardData = (effect: WriteEffectState): ChatWriteEffectCardData => ({
    effectId: effect.id,
    entityType: effect.entityType,
    entityId: effect.entityId,
    fieldPath: effect.fieldPath,
    before: effect.before,
    after: effect.after,
    versionBefore: effect.versionBefore,
    versionAfter: effect.versionAfter,
    undoable: effect.undoable,
    receiptMessageId: effect.receiptMessageId,
    undoneAt: effect.undoneAt,
    undoReceiptMessageId: effect.undoReceiptMessageId,
    createdAt: effect.createdAt,
    canUndo: effect.undoable && !effect.undoneAt && !effectsReadOnly,
    readOnly: effectsReadOnly,
    domain:
      effect.entityType === "volume"
        ? "volumes"
        : effect.entityType === "kb_entry"
          ? "kb"
          : null,
  });

  // 3.11：session.plan 只指向最新计划；旧 run 的计划快照 artifact 仍要作为只读
  // 历史卡保留（新 run 独立新计划）。排除与当前计划等价的 artifact，避免双卡。
  const historicalPlanEntries: Array<{
    artifact: AgentArtifact;
    state: SessionPlanState;
    card: ChatPlanCardData;
  }> = [];
  if (session) {
    const currentPlanKey = session.plan
      ? `${session.plan.runId ?? ""}::${session.plan.plan?.id ?? ""}`
      : null;
    for (const artifact of session.artifacts) {
      if (artifact.kind !== PLAN_SNAPSHOT_ARTIFACT_KIND) continue;
      if (session.plan?.artifactId && artifact.id === session.plan.artifactId) continue;
      const payload = asRecord(artifact.payload);
      const rawPlan = payload.plan;
      if (typeof rawPlan !== "object" || rawPlan === null || Array.isArray(rawPlan)) {
        continue;
      }
      const planId = (rawPlan as PlanDocument).id ?? "";
      if (currentPlanKey && `${artifact.run_id ?? ""}::${planId}` === currentPlanKey) {
        continue;
      }
      const state: SessionPlanState = {
        plan: rawPlan as PlanDocument,
        artifactId: artifact.id,
        runId: artifact.run_id,
        messageId: artifact.message_id,
        status: artifact.status,
        createdAt: artifact.created_at,
      };
      historicalPlanEntries.push({
        artifact,
        state,
        card: planCardData(
          state,
          session,
          cardsReadOnly,
          approvalsRaw,
          allowPlanRestart,
        ),
      });
    }
    historicalPlanEntries.sort(
      (a, b) =>
        (a.artifact.created_at ?? "").localeCompare(
          b.artifact.created_at ?? "",
        ) || a.artifact.id.localeCompare(b.artifact.id),
    );
  }

  const approvalByMessage = new Map<string, AgentApproval[]>();
  const standaloneApprovals: AgentApproval[] = [];
  for (const approval of sortApprovals(approvalsRaw)) {
    const anchorMessageId =
      approval.timeline_anchor?.message_id ?? approval.message_id;
    const target = anchorMessageId
      ? messageById.get(anchorMessageId)?.id
      : undefined;
    if (target) {
      const list = approvalByMessage.get(target) ?? [];
      list.push(approval);
      approvalByMessage.set(target, list);
    } else {
      standaloneApprovals.push(approval);
    }
  }

  const interactionByMessage = new Map<string, AgentInteraction[]>();
  const standaloneInteractions: AgentInteraction[] = [];
  for (const interaction of sortInteractions(interactionsRaw)) {
    const anchorMessageId =
      interaction.timeline_anchor?.message_id ?? interaction.source_message_id;
    const target = anchorMessageId
      ? messageById.get(anchorMessageId)?.id
      : undefined;
    if (target) {
      const list = interactionByMessage.get(target) ?? [];
      list.push(interaction);
      interactionByMessage.set(target, list);
    } else {
      standaloneInteractions.push(interaction);
    }
  }

  const artifactByMessage = new Map<string, AgentArtifact[]>();
  const standaloneArtifacts: AgentArtifact[] = [];
  for (const artifact of session?.artifacts ?? []) {
    if (artifact.kind === PLAN_SNAPSHOT_ARTIFACT_KIND) continue;
    // trace_snapshot 是旧过程/工具步的只读保留档案（审计可读），不是作家可见
    // 产物卡：其内容已由 message.payload.process/tool 的折叠轨迹卡呈现；若再
    // 映射为 artifact 卡，会把 kind/process/thinking 等内部 JSON 原样倒进对话流。
    if (artifact.kind === TRACE_SNAPSHOT_ARTIFACT_KIND) continue;
    const target = session
      ? artifactAnchorMessageId(artifact, session.messages)
      : null;
    if (target) {
      const list = artifactByMessage.get(target) ?? [];
      list.push(artifact);
      artifactByMessage.set(target, list);
    } else {
      standaloneArtifacts.push(artifact);
    }
  }
  const planMessageId = plan && session?.plan?.messageId
    ? messageById.get(session.plan.messageId)?.id ?? null
    : null;

  // 暂态候选：能对上 durable message（按 id/attempt_id）的合并，其余作为独立叶子。
  const candidates = session
    ? candidatesForSession(state, session, slot)
    : new Map<string, TransientCandidate>();
  const candidateByMessage = new Map<string, TransientCandidate[]>();
  const unmatchedCandidates: TransientCandidate[] = [];
  const durableByAttempt = new Map<string, AgentMessage>();
  for (const m of session?.messages ?? []) {
    // attempt_id 同时写在 assistant tool_call 与 tool_result 上；暂态思考
    // 只能挂回 assistant 消息，不能挂到 tool_result（否则每个工具结果后面
    // 都会重复出现一次“思考过程”）。
    if (m.attempt_id && m.role === "assistant") {
      durableByAttempt.set(m.attempt_id, m);
    }
  }
  for (const candidate of candidates.values()) {
    const match =
      messageById.get(candidate.id) ??
      (candidate.attemptId
        ? durableByAttempt.get(candidate.attemptId)
        : undefined) ??
      (candidate.messageId ? messageById.get(candidate.messageId) : undefined);
    if (match) {
      const list = candidateByMessage.get(match.id) ?? [];
      list.push(candidate);
      candidateByMessage.set(match.id, list);
    } else {
      unmatchedCandidates.push(candidate);
    }
  }

  const durableMessages = [...(session?.messages ?? [])].sort(
    (a, b) => a.seq - b.seq || a.id.localeCompare(b.id),
  );
  const chronological = chronologicalNarrationsByMessage(durableMessages);
  // 同一工具调用有 3 份 durable 事实源：process 节点、tool_call 行、
  // tool_result 行。process（正在运行或已落盘）是唯一展示代表；其覆盖到的
  // tool_call_id 不再让消息派生卡重复出现。旧数据没有 process 时仍保留
  // 原来的工具卡作为兜底。
  const processCoveredToolCallIds = new Set<string>();
  for (const message of durableMessages) {
    const items = processTimelineNodesFromMessage(message).map((node) => node.data);
    addProcessToolCallIds(processCoveredToolCallIds, items);
  }
  const liveProcesses = sessionId ? state.liveProcesses?.[sessionId] : undefined;
  for (const live of Object.values(liveProcesses ?? {})) {
    addProcessToolCallIds(processCoveredToolCallIds, live.items);
  }
  // native harness 的 tool_call_id（call_…）与 process.stepId（内部 id）不同；
  // durable process 节点只带 stepId，而 tool_result 行同时带两者。用消息把
  // 两颗 id 合并成同一覆盖组，否则 native 页面的工具卡仍会 3 倍显示。
  for (const message of durableMessages) {
    if (!isToolLikeMessage(message)) continue;
    const ids = messageToolCallIds(message);
    if (ids.some((id) => processCoveredToolCallIds.has(id))) {
      for (const id of ids) processCoveredToolCallIds.add(id);
    }
  }

  const built: ChatMessage[] = [];

  const questionAnswerMessage = (question: UserQuestion): ChatMessage => {
    const id = `adapter:question-answer:${question.id}`;
    const inputs: unknown[] = [question, readOnly];
    return take(id, inputs, () => ({
      id,
      role: "user",
      content: "",
      cards: [
        {
          id: `question-answer-${question.id}`,
          code: "question_answer",
          data: { question } satisfies ChatQuestionAnswerCardData,
        },
      ],
      meta: {
        source: "card",
        seq: null,
        kind: "question_answer",
        status: question.status,
        terminalStatus: null,
        incomplete: false,
        incompleteLabel: null,
        streaming: false,
        readOnly,
        requestId: null,
        runId: question.run_id,
        attemptId: null,
      },
    } satisfies ChatMessage));
  };

  for (const message of durableMessages) {
    const approvals = approvalByMessage.get(message.id) ?? [];
    const interactions = interactionByMessage.get(message.id) ?? [];
    const artifacts = artifactByMessage.get(message.id) ?? [];
    const writeEffects = effectByMessage.get(message.id) ?? [];
    const attachedPlan =
      plan && planMessageId === message.id && session?.plan ? session.plan : null;
    const transient = candidateByMessage.get(message.id) ?? [];
    const liveThinking = transient
      .map((c) => c.thinking)
      .filter(Boolean)
      .join("\n");
    const hideToolMessageCards =
      isToolLikeMessage(message) &&
      messageToolCallIds(message).some((id) =>
        processCoveredToolCallIds.has(id),
      );
    const chronologicalNarrations =
      chronological.byMessage.get(message.id) ?? [];
    const chronologicalCovered = chronological.coveredMessageIds.has(message.id);
    const chronologicalContent = chronological.strippedContent.get(message.id);
    // take() 用引用比较 inputs；签名用字符串，未受影响的普通消息保持原引用。
    const chronologicalSignature = chronologicalNarrations.length
      ? chronologicalNarrations
          .map((item) => `${item.messageId}\u0001${item.stepId}\u0001${item.text}`)
          .join("\u0002")
      : "";
    const inputs: unknown[] = [
      message,
      hideToolMessageCards,
      chronologicalSignature,
      chronologicalCovered,
      chronologicalContent,
      ...approvals,
      ...interactions,
      ...artifacts,
      ...writeEffects,
      attachedPlan,
      ...transient.flatMap((c) => c.sourceRefs),
      readOnly,
      cardsReadOnly,
      interactionsReadOnly,
      approvalsReadOnly,
      effectsReadOnly,
      projectId ?? null,
      historyBeforeSeq ?? null,
      // run id/active 只影响仍有 transient candidate 的当前消息；历史消息不能
      // 因为 run 开始/结束全部失效，否则终态会整表重建造成卡顿。
      ...(transient.length > 0 ? [run?.id ?? null, runActive] : []),
      ...(attachedPlan && plan
        ? [
            plan.terminalStatus,
            plan.terminalBadge,
            plan.terminalNote,
            plan.approvalExpired,
            plan.incomplete,
            plan.canRestart,
            plan.restartPrefill,
            plan.readOnly,
          ]
        : []),
    ];
    const chatMessage = take(message.id, inputs, () => {
      const durableProcessCards = processCardsForMessage(
        message,
        chronologicalNarrations,
      );
      // live 期间 process 卡可能只在 transient candidate 里；命中同 attempt 的
      // durable 消息时仍要把它们作为工具调用的唯一展示代表，否则覆盖掉消息
      // 派生卡后工具会短暂消失。
      const transientProcessCards =
        durableProcessCards.length > 0
          ? []
          : transient.flatMap((candidate) => {
              if (candidate.processItems.length === 0) return [];
              const nodes = candidate.processItems.map((item) =>
                processNodeForItem(item, {
                  runId: candidate.runId,
                  messageId: message.id,
                  sessionSeq: message.seq,
                }),
              );
              return buildProcessCards(nodes, {
                streaming: runActive,
              }) as ChatCard[];
            });
      const processCards =
        durableProcessCards.length > 0
          ? durableProcessCards
          : transientProcessCards;
      const cards: ChatCard[] = [...processCards];
      if (isToolLikeMessage(message) && !hideToolMessageCards) {
        cards.push(...toolMessageCards(message));
      }
      for (const effect of writeEffects) {
        cards.push({
          code: "write_effect",
          id: `effect-${effect.id}`,
          data: effectCardData(effect),
        });
      }
      // durable 过程卡已包含 thinking 时不再叠加 live-thinking：同一条消息
      // 同时命中 durable 与 transient 候选会把同一段思考显示两次。
      const hasDurableThinking = processCards.some(
        (card) => card.code === "trace_thinking",
      );
      if (liveThinking && !hasDurableThinking) {
        cards.push({
          code: "trace_thinking",
          id: "live-thinking",
          data: {
            text: liveThinking,
            live: runActive,
          } satisfies ChatTraceThinkingCardData,
        });
      }
      for (const approval of approvals) {
        cards.push({
          code: "gate",
          id: approval.id,
          data: approvalCardData(approval, approvalsReadOnly, projectId),
        });
      }
      for (const interaction of interactions) {
        cards.push({
          code: "interaction",
          id: interaction.id,
          data: interactionCardData(interaction, interactionsReadOnly),
        });
      }
      for (const artifact of artifacts) {
        cards.push({
          code: "artifact",
          id: artifact.id,
          data: artifactCardData(artifact, artifactsReadOnly, projectId),
        });
      }
      if (attachedPlan && plan) {
        cards.push({
          code: "plan",
          id: attachedPlan.artifactId ?? attachedPlan.plan?.id ?? "plan",
          data: plan,
        });
      }

      const mergedContent = transient.reduce(
        (text, candidate) => mergeStreamAndDurable(text, candidate.content),
        message.content,
      );
      const content =
        chronologicalNarrations.length > 0 &&
        transient.length === 0 &&
        chronologicalContent !== undefined
          ? chronologicalContent
          : mergedContent;
      const terminal = messageTerminal(message);
      const incomplete = messageIsIncomplete(message, terminal);
      if (incomplete && message.role === "assistant") {
        const payloadRecord = asRecord(message.payload);
        cards.push({
          code: TERMINAL_NOTICE_CARD_CODE,
          id: "incomplete",
          data: {
            status: terminal,
            label: incompleteLabelForStatus(terminal) ?? "未完成",
            statusReason:
              typeof payloadRecord.status_reason === "string"
                ? payloadRecord.status_reason
                : null,
            approvalExpired: Boolean(
              message.run_id &&
                approvalsRaw.some(
                  (approval) =>
                    approval.status === "expired" &&
                    approval.run_id === message.run_id,
                ),
            ),
          } satisfies ChatTerminalNoticeData,
        });
      }
      const streaming = Boolean(
        runActive &&
          terminal === null &&
          transient.some((candidate) => candidate.streaming),
      );
      const role = chatRoleFor(message);
      const renderedContent =
        clearsMessageContent(message) || chronologicalCovered ? "" : content;
      return {
        id: message.id,
        role,
        content: renderedContent,
        ...(cards.length ? { cards } : {}),
        ...(displayStatusFor(terminal, streaming, role)
          ? { msgStatus: displayStatusFor(terminal, streaming, role) }
          : {}),
        ...(historyFlag(message.seq) ? { history: true } : {}),
        meta: {
          source: "durable",
          seq: message.seq,
          kind: message.kind,
          status: message.status,
          terminalStatus: terminal,
          incomplete,
          incompleteLabel: incomplete
            ? (incompleteLabelForStatus(terminal) ?? "未完成")
            : null,
          streaming,
          readOnly,
          requestId: messageRequestId(message),
          runId: message.run_id,
          attemptId: message.attempt_id,
        },
      } satisfies ChatMessage;
    });
    // 中间 tool_call 消息的旁白已经按真实顺序并入最终消息的 timeline cards，
    // 不再单独生成一个把旁白顶到全部过程卡之前的空气泡；若它仍携带审批/
    // 产物等卡片则保留该卡片消息（只清掉已搬走的旁白正文）。
    if (!chronologicalCovered || (chatMessage.cards?.length ?? 0) > 0) {
      built.push(chatMessage);
    }
    for (const question of answerQuestionsByMessage.get(message.id) ?? []) {
      built.push(questionAnswerMessage(question));
    }
  }

  for (const question of standaloneAnsweredQuestions) {
    built.push(questionAnswerMessage(question));
  }

  // 未对上 durable message 的暂态叶子（attempt、offline overlay、durableText）
  const sortedCandidates = [...unmatchedCandidates].sort((a, b) =>
    a.sortKey.localeCompare(b.sortKey) || a.id.localeCompare(b.id),
  );
  for (const candidate of sortedCandidates) {
    const inputs: unknown[] = [
      ...candidate.sourceRefs,
      candidate.id,
      candidate.status,
      readOnly,
      projectId ?? null,
      historyBeforeSeq ?? null,
      run?.id ?? null,
      runActive,
    ];
    const chatMessage = take(candidate.id, inputs, () => {
      const terminal = asTerminalStatus(candidate.status);
      const incomplete = terminal ? terminal !== "completed" : false;
      const streaming = terminal === null && (candidate.streaming || runActive);
      const cards: ChatCard[] = [];
      if (incomplete) {
        const lastTerminal =
          session?.lastTerminal &&
          candidate.runId &&
          session.lastTerminal.runId === candidate.runId
            ? session.lastTerminal
            : null;
        cards.push({
          code: TERMINAL_NOTICE_CARD_CODE,
          id: "incomplete",
          data: {
            status: terminal,
            label: incompleteLabelForStatus(terminal) ?? "未完成",
            statusReason: lastTerminal?.statusReason ?? null,
            approvalExpired: Boolean(
              candidate.runId &&
                approvalsRaw.some(
                  (approval) =>
                    approval.status === "expired" &&
                    approval.run_id === candidate.runId,
                ),
            ),
          } satisfies ChatTerminalNoticeData,
        });
      }
      if (candidate.processItems.length > 0) {
        const nodes = candidate.processItems.map((item) =>
          processNodeForItem(item, {
            runId: candidate.runId,
            messageId: candidate.id,
            sessionSeq: null,
          }),
        );
        cards.push(
          ...(buildProcessCards(nodes, { streaming }) as ChatCard[]),
        );
      } else if (candidate.thinking) {
        cards.push({
          code: "trace_thinking",
          id: "live-thinking",
          data: {
            text: candidate.thinking,
            live: streaming,
          } satisfies ChatTraceThinkingCardData,
        });
      } else if (streaming && runActive && !candidate.content) {
        // 模型首个 token 前（无 thinking / 无暂态过程项）也要有真实等待行：
        // 至少给「运行中 · 思考中 · 第 1 步 · 已等 N 秒」，不留下空白让人以为卡死。
        cards.push({
          code: "trace_status",
          id: "live-waiting",
          data: {
            live: true,
            startedAt: run?.started_at
              ? Date.parse(run.started_at) || undefined
              : undefined,
            stepCount: 0,
            stepNo: 1,
            current: "思考中",
          },
        });
      }
      return {
        id: candidate.id,
        role: "assistant",
        content: candidate.content,
        ...(cards.length ? { cards } : {}),
        msgStatus: displayStatusFor(terminal, streaming, "assistant"),
        ...(readOnly ? { history: true } : {}),
        meta: {
          source: "transient",
          seq: null,
          kind: "transient",
          status: candidate.status,
          terminalStatus: terminal,
          incomplete,
          incompleteLabel: incomplete
            ? (incompleteLabelForStatus(terminal) ?? "未完成")
            : null,
          streaming,
          readOnly,
          requestId: null,
          runId: candidate.runId,
          attemptId: candidate.attemptId,
        },
      } satisfies ChatMessage;
    });
    built.push(chatMessage);
  }

  // 本地 echo（还没被接受收据映射成 durable/queue 的前端临时用户消息）
  const seenRequestIds = new Set<string>();
  for (const message of session?.messages ?? []) {
    const payload = asRecord(message.payload);
    for (const key of ["request_id", "requestId"]) {
      const value = payload[key];
      if (typeof value === "string" && value) seenRequestIds.add(value);
    }
  }
  if (session) {
    const thread = state.threads[session.threadScopeId];
    for (const item of thread?.queue.items ?? []) {
      if (item.request_id) seenRequestIds.add(item.request_id);
    }
  }
  const usedEchoes = new Set<string>();
  for (const echo of echoes) {
    if (seenRequestIds.has(echo.requestId) || usedEchoes.has(echo.requestId)) {
      continue;
    }
    usedEchoes.add(echo.requestId);
    const id = localEchoMessageId(echo.requestId);
    const inputs: unknown[] = [
      "local",
      echo.requestId,
      echo.content,
      echo.role ?? "user",
      readOnly,
    ];
    const chatMessage = take(id, inputs, () => ({
      id,
      role: "user",
      content: echo.content,
      msgStatus: "finished",
      ...(readOnly ? { history: true } : {}),
      meta: {
        source: "local",
        seq: null,
        kind: "local_echo",
        status: "local_echo",
        terminalStatus: null,
        incomplete: false,
        incompleteLabel: null,
        streaming: false,
        readOnly,
        requestId: echo.requestId,
        runId: null,
        attemptId: null,
      },
    }));
    built.push(chatMessage);
  }

  // 没绑定 durable message 的卡：确定性 adapter 临时 message id，只读历史同样渲染。
  for (const approval of standaloneApprovals) {
    const id = `adapter:approval:${approval.id}`;
    const inputs: unknown[] = [approval, readOnly, cardsReadOnly, approvalsReadOnly, projectId ?? null];
    built.push(
      take(id, inputs, () => ({
        id,
        role: "assistant",
        content: "",
        msgStatus: "finished",
        ...(readOnly ? { history: true } : {}),
        cards: [
          {
            code: "gate",
            id: approval.id,
            data: approvalCardData(approval, approvalsReadOnly, projectId),
          },
        ],
        meta: {
          source: "card",
          seq: null,
          kind: "approval",
          status: approval.status,
          terminalStatus: null,
          incomplete: false,
          incompleteLabel: null,
          streaming: false,
          readOnly,
          requestId: null,
          runId: approval.run_id,
          attemptId: null,
        },
      })),
    );
  }
  for (const interaction of standaloneInteractions) {
    const id = `adapter:interaction:${interaction.id}`;
    const inputs: unknown[] = [interaction, readOnly, interactionsReadOnly];
    built.push(
      take(id, inputs, () => ({
        id,
        role: "assistant",
        content: "",
        msgStatus: "finished",
        ...(readOnly ? { history: true } : {}),
        cards: [
          {
            code: "interaction",
            id: interaction.id,
            data: interactionCardData(interaction, interactionsReadOnly),
          },
        ],
        meta: {
          source: "card",
          seq: null,
          kind: "interaction",
          status: interaction.status,
          terminalStatus: null,
          incomplete: false,
          incompleteLabel: null,
          streaming: false,
          readOnly,
          requestId: null,
          runId: interaction.source_run_id,
          attemptId: null,
        },
      })),
    );
  }
  for (const artifact of standaloneArtifacts) {
    const id = `adapter:artifact:${artifact.id}`;
    const inputs: unknown[] = [
      artifact,
      readOnly,
      cardsReadOnly,
      options.allowArtifactActions === true,
      projectId ?? null,
    ];
    built.push(
      take(id, inputs, () => ({
        id,
        role: "assistant",
        content: "",
        msgStatus: "finished",
        ...(readOnly ? { history: true } : {}),
        cards: [
          {
            code: "artifact",
            id: artifact.id,
            data: artifactCardData(artifact, artifactsReadOnly, projectId),
          },
        ],
        meta: {
          source: "card",
          seq: null,
          kind: "artifact",
          status: artifact.status,
          terminalStatus: null,
          incomplete: false,
          incompleteLabel: null,
          streaming: false,
          readOnly,
          requestId: null,
          runId: artifact.run_id,
          attemptId: null,
        },
      })),
    );
  }
  if (plan && !planMessageId && session?.plan) {
    const planState = session.plan;
    const id = `adapter:plan:${planState.artifactId ?? planState.plan?.id ?? planState.runId ?? "current"}`;
    const inputs: unknown[] = [
      planState,
      readOnly,
      cardsReadOnly,
      projectId ?? null,
      session?.run?.id ?? null,
      Boolean(session?.run && isActiveRunStatus(session.run.status)),
      plan.terminalStatus,
      plan.terminalBadge,
      plan.terminalNote,
      plan.approvalExpired,
      plan.incomplete,
      plan.canRestart,
      plan.restartPrefill,
      plan.readOnly,
    ];
    built.push(
      take(id, inputs, () => ({
        id,
        role: "assistant",
        content: "",
        msgStatus: "finished",
        ...(plan.readOnly ? { history: true } : {}),
        cards: [{ code: "plan", id: planState.artifactId ?? "plan", data: plan }],
        meta: {
          source: "card",
          seq: null,
          kind: "plan",
          status: planState.status,
          terminalStatus: plan.terminalStatus,
          incomplete: false,
          incompleteLabel: null,
          streaming: false,
          readOnly: plan.readOnly,
          requestId: null,
          runId: planState.runId,
          attemptId: null,
        },
      })),
    );
  }

  // 旧计划快照（非当前计划）：按各自 run 的 durable 终态独立展示，默认只读；
  // 不以新 plan 事件覆盖旧卡，也不把旧 plan artifact 当普通产物卡。
  for (const entry of historicalPlanEntries) {
    const { artifact, state, card } = entry;
    if (!card.plan.items.length) continue;
    const id = `adapter:plan:${state.artifactId ?? state.plan.id ?? state.runId ?? "old"}`;
    const inputs: unknown[] = [
      artifact,
      readOnly,
      cardsReadOnly,
      projectId ?? null,
      session?.run?.id ?? null,
      Boolean(session?.run && isActiveRunStatus(session.run.status)),
      card.terminalStatus,
      card.terminalBadge,
      card.terminalNote,
      card.approvalExpired,
      card.incomplete,
      card.canRestart,
      card.restartPrefill,
      card.readOnly,
    ];
    built.push(
      take(id, inputs, () => ({
        id,
        role: "assistant",
        content: "",
        msgStatus: "finished",
        ...(card.readOnly ? { history: true } : {}),
        cards: [{ code: "plan", id: state.artifactId ?? "plan", data: card }],
        meta: {
          source: "card",
          seq: null,
          kind: "plan",
          status: state.status,
          terminalStatus: card.terminalStatus,
          incomplete: false,
          incompleteLabel: null,
          streaming: false,
          readOnly: card.readOnly,
          requestId: null,
          runId: state.runId,
          attemptId: null,
        },
      })),
    );
  }

  // 3.2：策略 gate 事件（升级/硬地板/策略拒绝）。有 approval 记录可投影的
  // approval_required 由 approvals 的 GateCard 承载，避免重复卡；没有审批行时
  // 仍用服务端拒绝/升级文案显示，绝不自行推断拒绝或过期。
  const policyGates = (session?.policyGates ?? []).filter((gate) => {
    if (gate.outcome === "allow") return false;
    if (
      gate.outcome === "approval_required" &&
      gate.approvalId &&
      approvalsRaw.some((approval) => approval.id === gate.approvalId)
    ) {
      return false;
    }
    return true;
  });
  for (const gate of policyGates) {
    const id = `adapter:policy-gate:${gate.id}`;
    const inputs: unknown[] = [gate, readOnly, projectId ?? null];
    built.push(
      take(id, inputs, () => ({
        id,
        role: "assistant",
        content: "",
        msgStatus: "finished",
        ...(readOnly ? { history: true } : {}),
        cards: [
          {
            code: "policy_gate",
            id: gate.id,
            data: {
              gateId: gate.id,
              outcome: gate.outcome,
              refusal: gate.refusal,
              tool: gate.tool,
              feature: gate.feature,
              missingFeatures: gate.missingFeatures,
              tierRequired: gate.tierRequired,
              effect: gate.effect,
              approval: gate.approval,
              approvalId: gate.approvalId,
              humanOnly: gate.humanOnly,
              policyReason: gate.policyReason,
              readOnly,
            } satisfies ChatPolicyGateCardData,
          },
        ],
        meta: {
          source: "card",
          seq: null,
          kind: "policy_gate",
          status: gate.outcome,
          terminalStatus: null,
          incomplete: false,
          incompleteLabel: null,
          streaming: false,
          readOnly,
          requestId: null,
          runId: null,
          attemptId: null,
        },
      })),
    );
  }

  for (const effect of standaloneEffects) {
    const id = `adapter:write-effect:${effect.id}`;
    const inputs: unknown[] = [effect, effectsReadOnly, projectId ?? null];
    built.push(
      take(id, inputs, () => ({
        id,
        role: "assistant",
        content: "",
        msgStatus: "finished",
        ...(readOnly ? { history: true } : {}),
        cards: [
          {
            code: "write_effect",
            id: `effect-${effect.id}`,
            data: effectCardData(effect),
          },
        ],
        meta: {
          source: "card",
          seq: null,
          kind: "write_effect",
          status: effect.undoneAt ? "undone" : "active",
          terminalStatus: null,
          incomplete: false,
          incompleteLabel: null,
          streaming: false,
          readOnly,
          requestId: null,
          runId: effect.runId,
          attemptId: null,
        },
      })),
    );
  }

  // run 在首个 attempt/assistant message 之前就 failed（如模型未绑定）时，没有
  // 任何可挂 terminal notice 的 assistant message；补一条独立终态卡，否则失败
  // 只留在 store 里，用户只看到队列一直空等/排队。
  const lastTerminalState = session?.lastTerminal ?? null;
  if (
    lastTerminalState &&
    lastTerminalState.status !== "completed" &&
    lastTerminalState.runId &&
    !(session?.messages ?? []).some(
      (message) => message.run_id === lastTerminalState.runId,
    )
  ) {
    const id = `adapter:terminal-status:${lastTerminalState.runId}`;
    const notice: ChatTerminalNoticeData = {
      status: lastTerminalState.status,
      label: incompleteLabelForStatus(lastTerminalState.status) ?? "未完成",
      statusReason: lastTerminalState.statusReason,
      approvalExpired: false,
    };
    built.push(
      take(
        id,
        [notice, readOnly],
        () =>
          ({
            id,
            role: "assistant",
            content: "",
            cards: [{ code: TERMINAL_NOTICE_CARD_CODE, id: "incomplete", data: notice }],
            meta: {
              source: "card",
              seq: null,
              kind: "terminal_notice",
              status: lastTerminalState.status,
              terminalStatus: lastTerminalState.status,
              incomplete: true,
              incompleteLabel: notice.label,
              streaming: false,
              readOnly,
              requestId: null,
              runId: lastTerminalState.runId,
              attemptId: null,
            },
          }) satisfies ChatMessage,
      ),
    );
  }

  const terminal: ChatTerminalView | null = session?.lastTerminal
    ? {
        runId: session.lastTerminal.runId,
        status: session.lastTerminal.status,
        label: terminalStatusLabel(session.lastTerminal.status),
        statusReason: session.lastTerminal.statusReason,
        endedAt: session.lastTerminal.endedAt,
        inboxId: session.lastTerminal.inboxId,
        budget: session.lastTerminal.budget,
      }
    : null;

  const view: ChatSessionView = {
    sessionId,
    remountKey: chatSessionRemountKey(sessionId),
    messages: built,
    hasSession: Boolean(session),
    readOnly,
    isCurrent,
    streaming: Boolean(run),
    run,
    terminal,
    plan,
    approvals: approvalsRaw,
    interactions: interactionsRaw,
    artifacts: session?.artifacts ?? [],
    contextCapacity: session?.contextCapacity ?? null,
    cursor: session?.cursor ?? null,
  };

  return {
    view,
    cache: {
      sessionId,
      session,
      transient: slot,
      approvals: approvalsRaw,
      interactions: interactionsRaw,
      questions: answeredQuestions,
      echoes,
      queueRequestIds,
      projectId,
      historyBeforeSeq,
      cardsReadOnly: options.cardsReadOnly === true,
      allowPlanRestart:
        options.allowPlanRestart ?? options.cardsReadOnly !== true,
      allowInteractionActions: options.allowInteractionActions === true,
      allowApprovalActions: options.allowApprovalActions === true,
      allowEffectActions: options.allowEffectActions === true,
      allowArtifactActions: options.allowArtifactActions === true,
      view,
      records,
    },
  };
}

const EMPTY_TRANSIENT: SessionTransientSlot = {};

/**
 * 无缓存的一次性构建：调用方每次会拿到新对象。需要跨 render 的稳定身份时用
 * createChatSessionViewSelector（hook 内部就是它）。
 */
export function buildChatSessionView(
  state: AssistantSyncState,
  sessionId: string | null,
  options: ChatViewOptions = {},
): ChatSessionView {
  return buildViewWithCache(state, sessionId, options, undefined).view;
}

export interface ChatSessionViewSelector {
  select(
    state: AssistantSyncState,
    sessionId: string | null,
    options?: ChatViewOptions,
  ): ChatSessionView;
}

/**
 * 带 memo 的 selector：无关 state（其他 session/scope、无关 approval 等）变化时
 * 返回同一个 view 引用；同会话变化时复用未受影响 message 对象（供 diff 判定）。
 */
export function createChatSessionViewSelector(): ChatSessionViewSelector {
  let cache: ViewCache | undefined;
  return {
    select(state, sessionId, options = {}) {
      const session = sessionId ? state.sessions[sessionId] : undefined;
      const slot = (sessionId && state.transient[sessionId]) || EMPTY_TRANSIENT;
      const approvals = session ? selectSessionApprovals(state, session.id) : [];
      const interactions = session ? selectSessionInteractions(state, session.id) : [];
      const questions = session
        ? sessionQuestions(state, session.id).filter(
            (question) =>
              question.status === "answered" || question.status === "skipped",
          )
        : [];
      const echoes = filterEchoes(options.localEchoes, sessionId);
      const queueRequestIds = queueRequestIdsFor(state, session);
      const same =
        cache &&
        cache.sessionId === sessionId &&
        cache.session === session &&
        cache.transient === slot &&
        sameRefList(cache.approvals, approvals) &&
        sameRefList(cache.interactions, interactions) &&
        sameRefList(cache.questions, questions) &&
        sameEchoList(cache.echoes, echoes) &&
        sameRefList(cache.queueRequestIds, queueRequestIds) &&
        cache.projectId === options.projectId &&
        cache.historyBeforeSeq === options.historyBeforeSeq &&
        cache.cardsReadOnly === (options.cardsReadOnly === true) &&
        cache.allowPlanRestart ===
          (options.allowPlanRestart ?? options.cardsReadOnly !== true) &&
        cache.allowInteractionActions === (options.allowInteractionActions === true) &&
        cache.allowApprovalActions === (options.allowApprovalActions === true) &&
        cache.allowArtifactActions === (options.allowArtifactActions === true) &&
        cache.allowEffectActions === (options.allowEffectActions === true);
      if (same && cache) return cache.view;
      const next = buildViewWithCache(
        state,
        sessionId,
        options,
        cache && cache.sessionId === sessionId ? cache : undefined,
      );
      cache = next.cache;
      return next.view;
    },
  };
}
