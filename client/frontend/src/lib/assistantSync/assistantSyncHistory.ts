/**
 * c-agent-client-sync 3.7：线程历史会话与线程结构命令的纯帮助函数。
 *
 * - 历史列表的稳定 command id：同一状态重试仍幂等；状态/指针变化后换新 id，
 *   迟到点击由服务端最新状态拒绝。
 * - /new、/compact、continue_session、clear_archived_session 的成功收据与
 *   拒绝/失败固定文案（来自 spec）。
 */

import type {
  AgentSessionSummary,
  CommandReceipt,
  JsonObject,
  ThreadHistorySession,
} from "./protocol";
import type { SubmitFailureView } from "./assistantSyncSubmit";
import { queueSignatureHash } from "./assistantSyncQueue";

export const NEW_SESSION_SUCCESS_COPY =
  "已新建对话。上一段对话已保存到‘历史会话’，可以回看、继续或清空。";
export const NEW_SESSION_ACTIVE_COPY =
  "这一轮还在运行，暂时不能新建对话。请等它结束，或先停止当前回复。";
export const NEW_SESSION_QUEUE_EMPTY_PREFIX = "还有 ";
export const NEW_SESSION_QUEUE_EMPTY_SUFFIX =
  " 条待处理消息，不能新建对话。请先处理或移除它们。";
export const COMPACT_SUCCESS_SUFFIX = "原始消息仍保留。";
export const COMPACT_IDLE_COPY =
  "现在还不能压缩上下文：请先等这一轮结束，并处理完待处理消息。";
export const COMPACT_FAILED_COPY =
  "压缩没有完成，当前上下文没有改变，可以重试。";
export const COMPACT_EMPTY_COPY = "当前对话还没有可压缩的内容。";
export const CONTINUE_SESSION_IDLE_COPY =
  "这个页签还有助手在运行，或还有待处理消息，暂时不能继续这段历史对话。请等它结束，或先停止并处理完这些消息。";
export const CONTINUE_SESSION_SUCCESS_COPY =
  "已继续这段对话，并设为当前对话；原来的当前对话已保存到‘历史会话’。";
export const CONTINUE_SESSION_CHANGED_COPY = "当前状态已变化，请刷新后再试";
export const CLEAR_ARCHIVED_SUCCESS_COPY = "已清空这段对话。";
export const CLEAR_ARCHIVED_CONFIRM_TITLE = "清空这段对话？";
export const CLEAR_ARCHIVED_CONFIRM_BODY =
  "将永久删除这段对话中的消息、过程、卡片和待确认内容，无法恢复。不会删除书稿、设定、知识库、书级记忆、书级决策或作家画像，也不会撤销已经写入作品的内容。当前对话不受影响。";
export const CLEAR_ARCHIVED_CONFIRM_BUTTON = "清空对话";
export const CLEAR_ARCHIVED_CANCEL_BUTTON = "取消";

function asRecord(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {};
}

function pickString(...values: unknown[]): string | null {
  for (const value of values) {
    if (typeof value === "string" && value) return value;
  }
  return null;
}

function pickNumber(...values: unknown[]): number | null {
  for (const value of values) {
    if (typeof value === "number" && Number.isFinite(value)) return value;
  }
  return null;
}

/** 结构命令收据里 result 优先；兼容部分测试形状把字段放在 top-level。 */
export function commandResultRecord(receipt: unknown): Record<string, unknown> {
  return asRecord(asRecord(receipt).result);
}

export function commandOutcome(receipt: unknown): string | null {
  const rec = asRecord(receipt);
  return pickString(commandResultRecord(receipt).outcome, rec.outcome);
}

export function newSessionQueueCopy(pendingCount: number): string {
  return `${NEW_SESSION_QUEUE_EMPTY_PREFIX}${pendingCount}${NEW_SESSION_QUEUE_EMPTY_SUFFIX}`;
}

function tokenValue(value: unknown): number | null {
  if (typeof value === "number" && Number.isFinite(value)) return value;
  const record = asRecord(value);
  return pickNumber(
    record.estimated_tokens,
    record.tokens,
    record.total_tokens,
    record.context_tokens,
  );
}

export interface StructureCommandNotice {
  status: string;
  text: string;
}

/** /new 成功（outcome=created）：回执指向历史会话，不宣称旧会话被删除。 */
export function newSessionSuccessNotice(receipt: unknown): StructureCommandNotice | null {
  if (commandOutcome(receipt) !== "created") return null;
  return { status: "new_session", text: NEW_SESSION_SUCCESS_COPY };
}

/** /compact 成功（outcome=compacted/no_content）：回执不进消息历史。 */
export function compactSuccessNotice(receipt: unknown): StructureCommandNotice | null {
  const outcome = commandOutcome(receipt);
  const result = commandResultRecord(receipt);
  if (outcome === "no_content") {
    return { status: "compact_empty", text: COMPACT_EMPTY_COPY };
  }
  if (outcome !== "compacted") return null;
  const before = tokenValue(result.before) ?? pickNumber(result.before_tokens);
  const after = tokenValue(result.after) ?? pickNumber(result.after_tokens);
  const text =
    before !== null && after !== null
      ? `已压缩当前对话：约 ${before} → ${after} tokens。${COMPACT_SUCCESS_SUFFIX}`
      : "已压缩当前对话。" + COMPACT_SUCCESS_SUFFIX;
  return { status: "compact_done", text };
}

export function continueSessionSuccessNotice(
  receipt: unknown,
): StructureCommandNotice | null {
  const outcome = commandOutcome(receipt);
  if (outcome !== "switched" && outcome !== "already_current") return null;
  return { status: "continue_session", text: CONTINUE_SESSION_SUCCESS_COPY };
}

export function clearArchivedSuccessNotice(
  receipt: unknown,
): StructureCommandNotice | null {
  const outcome = commandOutcome(receipt);
  if (outcome !== "cleared" && outcome !== "already_cleared") return null;
  return { status: "clear_archived", text: CLEAR_ARCHIVED_SUCCESS_COPY };
}

function isRetryableLike(record: Record<string, unknown>, fallback: boolean): boolean {
  return typeof record.retryable === "boolean" ? record.retryable : fallback;
}

/** 结构命令失败：固定拒绝文案 + 保留可操作的出口（查看当前对话/查看队列/刷新）。 */
export function classifyStructureCommandFailure(
  commandType: "new" | "compact" | "continue_session" | "clear_archived_session",
  error: unknown,
): SubmitFailureView & { reason?: string | null } {
  const record = asRecord(error);
  const details = asRecord(record.details);
  const code = pickString(record.code, details.code);
  const status = pickNumber(record.status);
  const rawMessage = pickString(record.message) ?? "";
  if (commandType === "new") {
    if (code === "active_run") {
      return {
        kind: "blocked",
        code: "active_run",
        status,
        message: NEW_SESSION_ACTIVE_COPY,
        queueLimit: null,
        retryable: true,
      };
    }
    if (code === "queue_not_empty") {
      const count = pickNumber(details.pending_count, details.queue_depth);
      return {
        kind: "blocked",
        code: "queue_not_empty",
        status,
        message:
          count !== null
            ? newSessionQueueCopy(count)
            : rawMessage || "还有待处理消息，不能新建对话。请先处理或移除它们。",
        queueLimit: null,
        retryable: true,
      };
    }
    return {
      kind: isRetryableLike(record, true) ? "failed" : "blocked",
      code,
      status,
      message: rawMessage || "新建对话没有完成，请稍后重试。",
      queueLimit: null,
      retryable: isRetryableLike(record, true),
    };
  }
  if (commandType === "compact") {
    if (code === "thread_not_idle") {
      return {
        kind: "blocked",
        code: "thread_not_idle",
        status,
        message: COMPACT_IDLE_COPY,
        queueLimit: null,
        retryable: true,
      };
    }
    return {
      kind: isRetryableLike(record, true) ? "failed" : "rejected",
      code: code ?? "compact_failed",
      status,
      message: COMPACT_FAILED_COPY,
      queueLimit: null,
      retryable: isRetryableLike(record, true),
    };
  }
  if (commandType === "continue_session") {
    if (code === "thread_not_idle") {
      return {
        kind: "blocked",
        code: "thread_not_idle",
        status,
        message: CONTINUE_SESSION_IDLE_COPY,
        queueLimit: null,
        retryable: true,
      };
    }
    if (code === "current_session_changed" || code === "current_session_conflict") {
      return {
        kind: "rejected",
        code: "current_session_changed",
        status,
        message: CONTINUE_SESSION_CHANGED_COPY,
        queueLimit: null,
        retryable: false,
      };
    }
    if (code === "session_unavailable" || code === "not_found") {
      return {
        kind: "blocked",
        code: "session_unavailable",
        status,
        message: "会话已清空或不存在，请刷新历史会话。",
        queueLimit: null,
        retryable: false,
      };
    }
    return {
      kind: isRetryableLike(record, true) ? "failed" : "rejected",
      code,
      status,
      message: rawMessage || "继续这段对话没有完成，请稍后重试。",
      queueLimit: null,
      retryable: isRetryableLike(record, true),
    };
  }
  if (code === "session_clear_not_allowed" || code === "session_unavailable" || code === "not_found") {
    return {
      kind: "blocked",
      code: code ?? "session_unavailable",
      status,
      message: rawMessage || "会话不存在或不可清空，请刷新历史会话。",
      queueLimit: null,
      retryable: false,
      reason: pickString(details.reason),
    };
  }
  return {
    kind: isRetryableLike(record, true) ? "failed" : "rejected",
    code,
    status,
    message: rawMessage || "清空这段对话没有完成，请稍后重试。",
    queueLimit: null,
    retryable: isRetryableLike(record, true),
  };
}

export function historySessionId(
  session: AgentSessionSummary | ThreadHistorySession,
): string {
  return (
    pickString((session as { id?: unknown }).id) ??
    pickString((session as { session_id?: unknown }).session_id) ??
    ""
  );
}

export function normalizeHistorySummary(
  session: ThreadHistorySession | AgentSessionSummary,
  currentSessionId: string | null,
): AgentSessionSummary {
  const raw = asRecord(session);
  const id = historySessionId(session);
  return {
    id,
    user_id: pickString(raw.user_id) ?? "",
    novel_id: pickString(raw.novel_id) ?? "",
    thread_key: pickString(raw.thread_key) ?? "",
    page_cursor: pickString(raw.page_cursor) ?? "",
    created_at: pickString(raw.created_at),
    archived_at: pickString(raw.archived_at),
    cleared_at: pickString(raw.cleared_at),
    is_current: id === currentSessionId,
    ...(pickString(raw.title) ? { title: pickString(raw.title) } : {}),
    ...(pickString(raw.updated_at) ? { updated_at: pickString(raw.updated_at) } : {}),
  };
}

/** 列表标题：后端 title 优先，其次日期（spec 的“首条用户消息或日期”兜底）。 */
export function historySessionTitle(session: AgentSessionSummary): string {
  if (typeof session.title === "string" && session.title.trim()) return session.title.trim();
  const timestamp = session.created_at ?? session.updated_at ?? null;
  if (timestamp) {
    const date = timestamp.slice(0, 10);
    if (date) return date;
  }
  return "历史会话";
}

/** 列表时间（只展示日期时间到分钟；缺失返回空串，由 UI 隐藏）。 */
export function historySessionTimeLabel(session: AgentSessionSummary): string {
  const timestamp =
    (typeof session.updated_at === "string" && session.updated_at) ||
    (typeof session.created_at === "string" && session.created_at) ||
    "";
  if (!timestamp) return "";
  return timestamp.replace("T", " ").replace(/\.\d+/, "").slice(0, 16);
}

export function historySessionStatusLabel(session: AgentSessionSummary): string {
  if (session.is_current) return "当前";
  if (session.archived_at) return "已归档";
  return "历史会话";
}

/** continue 用陈旧指针做 CAS：request 重试同 id，但当前指针变了就派生新 id。 */
export function continueSessionCommandId(
  novelId: string,
  threadKey: string,
  sessionId: string,
  expectedCurrentSessionId: string | null,
): string {
  const signature = JSON.stringify({
    novelId,
    threadKey,
    sessionId,
    expectedCurrentSessionId,
  });
  return `cs_${queueSignatureHash(signature)}`;
}

export function buildContinueSessionCommand(
  novelId: string,
  threadKey: string,
  sessionId: string,
  expectedCurrentSessionId: string | null,
): { command_id: string; command_type: "continue_session"; payload: JsonObject } {
  return {
    command_id: continueSessionCommandId(
      novelId,
      threadKey,
      sessionId,
      expectedCurrentSessionId,
    ),
    command_type: "continue_session",
    payload: {
      session_id: sessionId,
      expected_current_session_id: expectedCurrentSessionId,
    } as JsonObject,
  };
}

export function clearArchivedSessionCommandId(sessionId: string): string {
  return `clr_${sessionId}`;
}

export function buildClearArchivedSessionCommand(
  sessionId: string,
): { command_id: string; command_type: "clear_archived_session"; payload: JsonObject } {
  return {
    command_id: clearArchivedSessionCommandId(sessionId),
    command_type: "clear_archived_session",
    payload: { session_id: sessionId },
  };
}

/** 空标题/时间/标记的列表投影（单测与 UI 共用）。 */
export function historyListRow(
  session: AgentSessionSummary,
): { id: string; title: string; time: string; status: string; isCurrent: boolean } {
  return {
    id: session.id,
    title: historySessionTitle(session),
    time: historySessionTimeLabel(session),
    status: historySessionStatusLabel(session),
    isCurrent: session.is_current,
  };
}
