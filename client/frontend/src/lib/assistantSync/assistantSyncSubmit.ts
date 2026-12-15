/**
 * c-agent-client-sync 3.6：submit_input 接受收据 / 排队等待 / 提交失败分类的纯帮助函数。
 *
 * - 接受收据的精确并发文案只取服务端 result 的 wait_scope / limit_value /
 *   user_limit 等真实字段，不在客户端猜「用户满还是书满」。
 * - 失败分类只用于选择可读文案与是否给重试入口；不改变客户端重试幂等键
 *   （requestId → command id 由 Aui2Dock 保持同一值）。
 */

import type { CommandReceipt } from "./protocol";
import { isRetryableAssistantSyncError } from "./assistantSyncTransport";

export type SubmitWaitScope = "user" | "book";

export interface SubmitReceiptView {
  requestId: string | null;
  inboxId: string | null;
  messageId: string | null;
  runId: string | null;
  status: string | null;
  statusReason: string | null;
  outcome: string | null;
  applied: boolean;
  queueState: string | null;
  queueReason: string | null;
  waitReason: string | null;
  waitScope: SubmitWaitScope | null;
  queueLimit: number | null;
  userLimit: number | null;
  bookLimit: number | null;
  limitValue: number | null;
  activeUserRuns: number | null;
  activeBookRuns: number | null;
}

export const SUBMIT_QUEUED_COPY = "已加入待处理队列。";
export const SUBMIT_THREAD_BUSY_COPY =
  "已加入待处理队列（当前回复结束后会自动开始）。";
export const SUBMIT_PAUSED_COPY = "已加入待处理队列（队列当前已暂停）。";
export const SUBMIT_HELD_COPY = "已加入待处理队列（队列当前已暂挂）。";
export const SUBMIT_CONCURRENCY_GENERIC_COPY =
  "当前并发名额已满，已排队，有空位后自动开始。";
export const SUBMIT_CONCURRENCY_BOOK_COPY =
  "这本书已有助手在运行，这条已排队，有空位后自动开始。";

export function submitConcurrencyUserCopy(userLimit: number): string {
  return `当前已有 ${userLimit} 个助手任务在运行，这条已排队，有空位后自动开始。`;
}

export function submitQueueFullCopy(queueLimit: number): string {
  return `这个对话的待处理消息已满（上限 ${queueLimit} 条）。请等前面的消息处理完，或先移除一条，再发送。`;
}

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

/** 统一普通 HTTP 收据（top-level + result 同名字段）与测试中的简化 result。 */
export function submitReceiptView(receipt: unknown): SubmitReceiptView {
  const record = asRecord(receipt);
  const result = asRecord(record.result);
  const pick = (primary: unknown, fallback: unknown) =>
    primary !== undefined ? primary : fallback;
  const rawScope = pick(result.wait_scope, record.wait_scope);
  const waitScope: SubmitWaitScope | null =
    rawScope === "user" || rawScope === "book" ? rawScope : null;
  return {
    requestId: pickString(
      result.request_id,
      record.request_id,
    ),
    inboxId: pickString(result.inbox_id, record.inbox_id),
    messageId: pickString(result.message_id, record.message_id),
    runId: pickString(result.run_id, record.run_id),
    status: pickString(result.status, record.status),
    statusReason: pickString(result.status_reason, record.status_reason),
    outcome: pickString(result.outcome, record.outcome),
    applied: pick(result.applied, record.applied) === true,
    queueState: pickString(result.queue_state, record.queue_state),
    queueReason: pickString(result.queue_reason, record.queue_reason),
    waitReason: pickString(result.wait_reason, record.wait_reason),
    waitScope,
    queueLimit: pickNumber(result.queue_limit, record.queue_limit),
    userLimit: pickNumber(result.user_limit, record.user_limit),
    bookLimit: pickNumber(result.book_limit, record.book_limit),
    limitValue: pickNumber(result.limit_value, record.limit_value),
    activeUserRuns: pickNumber(result.active_user_runs, record.active_user_runs),
    activeBookRuns: pickNumber(result.active_book_runs, record.active_book_runs),
  };
}

/** 该 submit 收据是否明确属于一条已接受（含幂等重放）的提交。 */
export function isAcceptedSubmitReceipt(
  view: SubmitReceiptView,
  expectedRequestId?: string,
): boolean {
  if (expectedRequestId && view.requestId && view.requestId !== expectedRequestId) {
    return false;
  }
  if (
    view.outcome === "accepted" ||
    view.outcome === "request_already_accepted"
  ) {
    return true;
  }
  return Boolean(view.inboxId || view.messageId || view.status);
}

export type SubmitNoticeStatus =
  | "accepted"
  | "queued"
  | "waiting_thread_busy"
  | "waiting_concurrency"
  | "waiting_concurrency_user"
  | "waiting_concurrency_book"
  | "paused"
  | "held"
  | "accepted_consumed";

export interface SubmitNoticeView {
  status: SubmitNoticeStatus;
  text: string;
  waitScope: SubmitWaitScope | null;
  limitValue: number | null;
  activeUserRuns: number | null;
  activeBookRuns: number | null;
}

/**
 * 提交收据 → 提示文案。只在收到成功收据时调用；不确定的状态返回 null（不猜）。
 * 账号级/书级并发用服务端 wait_scope；同时满时后端固定给 user。
 */
export function submitNoticeFromReceipt(
  view: SubmitReceiptView,
): SubmitNoticeView | null {
  const status = view.status ?? view.queueState;
  if (!status) return null;
  if (view.outcome && !["accepted", "request_already_accepted"].includes(view.outcome)) {
    return null;
  }
  const base = {
    waitScope: view.waitScope,
    limitValue: view.limitValue,
    activeUserRuns: view.activeUserRuns,
    activeBookRuns: view.activeBookRuns,
  };
  if (status === "queued") {
    const concurrency =
      view.waitReason === "concurrency_wait" || view.waitScope !== null;
    if (concurrency) {
      if (view.waitScope === "book") {
        return {
          ...base,
          status: "waiting_concurrency_book",
          text: SUBMIT_CONCURRENCY_BOOK_COPY,
        };
      }
      if (view.waitScope === "user") {
        const limit = view.limitValue ?? view.userLimit;
        if (limit !== null) {
          return {
            ...base,
            status: "waiting_concurrency_user",
            text: submitConcurrencyUserCopy(limit),
          };
        }
      }
      return {
        ...base,
        status: "waiting_concurrency",
        text: SUBMIT_CONCURRENCY_GENERIC_COPY,
      };
    }
    if (view.waitReason === "thread_busy") {
      return { ...base, status: "waiting_thread_busy", text: SUBMIT_THREAD_BUSY_COPY };
    }
    return { ...base, status: "queued", text: SUBMIT_QUEUED_COPY };
  }
  if (status === "paused") {
    return { ...base, status: "paused", text: SUBMIT_PAUSED_COPY };
  }
  if (status === "held_after_restart" || status === "held_after_logout") {
    return { ...base, status: "held", text: SUBMIT_HELD_COPY };
  }
  if (status === "consumed") {
    // 幂等重放时原项可能已被消费：不虚报排队中，也不报错。
    return { ...base, status: "accepted_consumed", text: "已提交。" };
  }
  return { ...base, status: "accepted", text: SUBMIT_QUEUED_COPY };
}

export type SubmitFailureKind =
  | "queue_full"
  | "blocked"
  | "rejected"
  | "failed"
  | "cancelled";

export interface SubmitFailureView {
  kind: SubmitFailureKind;
  code: string | null;
  status: number | null;
  message: string;
  queueLimit: number | null;
  retryable: boolean;
}

const BLOCKED_CODES = new Set([
  "maintenance_fence_active",
  "queue_busy",
  "command_in_progress",
  "session_unavailable",
  "current_session_conflict",
  "read_only_session",
  "runtime_unavailable",
]);

function isAbortLike(error: unknown): boolean {
  if (!error || typeof error !== "object") return false;
  const record = error as Record<string, unknown>;
  return (
    record.name === "AbortError" ||
    record.code === "aborted" ||
    record.code === "cancelled" ||
    record.code === "request_cancelled"
  );
}

/**
 * 提交失败分级：queue_full 走固定强文案+查看队列；blocked=维护/忙/只读等
 * 禁止态；rejected=服务端 4xx 业务拒绝；failed=网络/5xx；cancelled=中止。
 * 统一保留服务端可读 message（queue_full 有真实 queue_limit 时用固定模板）。
 */
export function classifySubmitFailure(error: unknown): SubmitFailureView {
  const record = asRecord(error);
  const details = asRecord(record.details);
  const code = pickString(record.code, details.code);
  const status = pickNumber(record.status);
  const queueLimit = pickNumber(details.queue_limit, record.queue_limit);
  const rawMessage =
    typeof record.message === "string" && record.message.trim()
      ? record.message
      : "";
  if (code === "queue_full") {
    const message =
      queueLimit !== null
        ? submitQueueFullCopy(queueLimit)
        : rawMessage ||
          "这个对话的待处理消息已满。请等前面的消息处理完，或先移除一条，再发送。";
    return {
      kind: "queue_full",
      code,
      status,
      message,
      queueLimit,
      retryable: false,
    };
  }
  if (isAbortLike(error)) {
    return {
      kind: "cancelled",
      code,
      status,
      message: "发送已取消，请重试。",
      queueLimit,
      retryable: true,
    };
  }
  const retryable =
    typeof record.retryable === "boolean"
      ? record.retryable
      : isRetryableAssistantSyncError(error);
  if (code && BLOCKED_CODES.has(code)) {
    return {
      kind: "blocked",
      code,
      status,
      message: rawMessage || "当前暂时不能发送消息，请稍后重试。",
      queueLimit,
      retryable,
    };
  }
  if (status !== null && status >= 400 && status < 500) {
    return {
      kind: "rejected",
      code,
      status,
      message: rawMessage || "这条消息没有被接受，请修改后重试。",
      queueLimit,
      retryable,
    };
  }
  return {
    kind: "failed",
    code,
    status,
    message: rawMessage || "发送没有完成，请重试。",
    queueLimit,
    retryable,
  };
}

/** 客户端在调用 submit_input 之前就明确的禁止态（只读/未就绪等）。 */
export function blockedSubmitFailure(
  code: "read_only_session" | "runtime_unavailable",
  message: string,
  retryable = false,
): SubmitFailureView {
  return {
    kind: "blocked",
    code,
    status: null,
    message,
    queueLimit: null,
    retryable,
  };
}

export type { CommandReceipt };
