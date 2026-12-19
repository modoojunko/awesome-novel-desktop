/**
 * c-agent-client-sync 3.3：线程队列 UI 的纯帮助函数（无 React/DOM）。
 *
 * - 四态固定文案单源（paused/held_after_restart/held_after_logout/queued）；
 * - 队列项文本/提交快照解析（snapshot.text 优先，其次 durable user message）；
 * - 稳定 command id 与命令信封（queue_edit / queue_remove / continue_one /
 *   continue_all）；inbox id / 快照哈希是幂等键的稳定输入，同内容重试同 id。
 */

import type { AssistantSyncCommandEnvelope } from "./assistantSyncTransport";
import type { JsonObject, QueueReason } from "./protocol";
import type {
  AssistantSyncState,
  StoredQueueItem,
  ThreadQueueState,
} from "./reducer";

export const QUEUE_PENDING_STATUSES = [
  "queued",
  "paused",
  "held_after_restart",
  "held_after_logout",
] as const;

export function isQueuePending(status: string | null | undefined): boolean {
  return (
    typeof status === "string" &&
    (QUEUE_PENDING_STATUSES as readonly string[]).includes(status)
  );
}

export function isQueuePausedLike(status: string | null | undefined): boolean {
  return (
    status === "paused" ||
    status === "held_after_restart" ||
    status === "held_after_logout"
  );
}

/** 待处理队列项（四态都算），按 position 稳定排序。 */
export function pendingQueueItems(queue: ThreadQueueState): StoredQueueItem[] {
  return [...(queue.items ?? [])]
    .filter((item) => isQueuePending(item.status))
    .sort(
      (a, b) =>
        (a.position ?? 0) - (b.position ?? 0) ||
        String(a.id).localeCompare(String(b.id)),
    );
}

/** 暂停/held 项（可被 continue_one/continue_all 释放）；按 position 排序。 */
export function pausedQueueItems(queue: ThreadQueueState): StoredQueueItem[] {
  return pendingQueueItems(queue).filter((item) =>
    isQueuePausedLike(item.status),
  );
}

/** 暂停/held 项数（items 未载入时退回摘要 counts，避免按钮闪烁）。 */
export function pausedQueueCount(queue: ThreadQueueState): number {
  if ((queue.items ?? []).length > 0) return pausedQueueItems(queue).length;
  const counts = queue.counts;
  return (
    (counts?.paused ?? 0) +
    (counts?.held_after_restart ?? 0) +
    (counts?.held_after_logout ?? 0)
  );
}

function firstPausedReason(queue: ThreadQueueState): QueueReason | null {
  const first = pausedQueueItems(queue)[0];
  return first?.status_reason ?? queue.reason ?? null;
}

/**
 * 线程摘要的固定文案（spec 「线程队列持久状态与继续命令」）。无待处理项返回 null。
 * N 取 queue.pending_count（维护摘要与 items 一致；缺失时用 items 数）。
 */
export function queueSummaryText(queue: ThreadQueueState): string | null {
  const count = queue.pendingCount > 0 ? queue.pendingCount : (queue.items ?? []).length;
  if (count <= 0) return null;
  switch (queue.state) {
    case "queued":
      return queue.reason === "concurrency_wait"
        ? "当前并发名额已满，已排队，有空位后自动开始。"
        : "排队中";
    case "paused": {
      const reason = queue.reason ?? firstPausedReason(queue);
      switch (reason) {
        case "user_stop":
          return `已停止当前回复，后面还有 ${count} 条消息，已暂停发送。`;
        case "run_failed":
          return `上一条没有完成，后面 ${count} 条消息已暂停。`;
        case "budget_exhausted":
          return `本轮已达到用量上限，后面 ${count} 条消息已暂停。`;
        default:
          return `已暂停发送（${count} 条待处理消息）。`;
      }
    }
    case "held_after_restart":
      return `应用重新打开后，${count} 条待处理消息已暂停，不会自动发送。`;
    case "held_after_logout":
      return `已退出账号，${count} 条待处理消息已暂停；重新登录后可选择继续或移除。`;
    default:
      return null;
  }
}

/** 队列项徽标文案：起点固定，按 status + status_reason 区分。 */
export function queueItemStatusLabel(item: StoredQueueItem): string {
  switch (item.status) {
    case "queued":
      return item.status_reason === "concurrency_wait"
        ? "排队中 · 等待并发名额"
        : "排队中";
    case "paused":
      switch (item.status_reason) {
        case "user_stop":
          return "已暂停 · 已停止当前回复";
        case "run_failed":
          return "已暂停 · 上一条未完成";
        case "budget_exhausted":
          return "已暂停 · 达到用量上限";
        default:
          return "已暂停";
      }
    case "held_after_restart":
      return "已暂挂 · 应用重启";
    case "held_after_logout":
      return "已暂挂 · 已退出账号";
    default:
      return String(item.status ?? "");
  }
}

/** 队列项正文：snapshot.text 优先；否则按 requestId 找 durable user message。 */
export function queueItemText(
  state: AssistantSyncState,
  item: StoredQueueItem,
): string {
  const payload =
    item.payload && typeof item.payload === "object" && !Array.isArray(item.payload)
      ? (item.payload as Record<string, unknown>)
      : {};
  if (typeof payload.text === "string" && payload.text.length > 0) {
    return payload.text;
  }
  const requestId = item.request_id ?? null;
  if (requestId) {
    const lookup = (session: AssistantSyncState["sessions"][string] | undefined) => {
      for (const message of session?.messages ?? []) {
        if (message.role !== "user") continue;
        const payloadObj =
          message.payload && typeof message.payload === "object"
            ? (message.payload as Record<string, unknown>)
            : {};
        if (
          payloadObj.request_id === requestId ||
          payloadObj.requestId === requestId
        ) {
          return message.content;
        }
      }
      return "";
    };
    const direct = lookup(state.sessions[item.session_id]);
    if (direct) return direct;
    for (const session of Object.values(state.sessions)) {
      const found = lookup(session);
      if (found) return found;
    }
  }
  return "";
}

/** 队列项当前提交快照（原样保留其它字段，仅把 text 换成本次编辑后的正文）。 */
export function queueEditSnapshot(
  item: StoredQueueItem,
  nextText: string,
): JsonObject {
  const payload =
    item.payload && typeof item.payload === "object" && !Array.isArray(item.payload)
      ? (item.payload as Record<string, unknown>)
      : {};
  return { ...payload, text: nextText } as JsonObject;
}

// ── 稳定 command id（FNV-1a 32，inbox id 最长 36 → 总长 ≤ 64） ──────────

function stableJson(value: unknown): string {
  if (Array.isArray(value)) return `[${value.map(stableJson).join(",")}]`;
  if (value && typeof value === "object") {
    const record = value as Record<string, unknown>;
    return `{${Object.keys(record)
      .sort()
      .map((key) => `${JSON.stringify(key)}:${stableJson(record[key])}`)
      .join(",")}}`;
  }
  return JSON.stringify(value) ?? "null";
}

export function queueSignatureHash(input: string): string {
  let hash = 0x811c9dc5;
  for (let index = 0; index < input.length; index += 1) {
    hash ^= input.charCodeAt(index);
    hash = Math.imul(hash, 0x01000193);
  }
  return (hash >>> 0).toString(36);
}

export function queueEditCommandId(
  inboxId: string,
  snapshot: JsonObject,
): string {
  return `qe_${inboxId}_${queueSignatureHash(stableJson(snapshot))}`;
}

export function queueRemoveCommandId(inboxId: string): string {
  return `qr_${inboxId}`;
}

/**
 * 同一队列状态下的重复点击/网络重试派生同一个 command id；状态变化（继续成功、
 * 多窗口推进、活跃 run 出现）后派生出新的 id，迟到点击由服务端按最新状态拒绝。
 */
export function queueContinueCommandId(
  kind: "continue_one" | "continue_all",
  novelId: string,
  threadKey: string,
  queue: ThreadQueueState,
): string {
  const signature = JSON.stringify({
    novelId,
    threadKey,
    state: queue.state,
    reason: queue.reason,
    active: queue.activeRunId,
    next: queue.nextPosition,
    items: pendingQueueItems(queue).map((item) => [
      item.id,
      item.position,
      item.status,
      item.status_reason ?? null,
    ]),
  });
  return `${kind === "continue_one" ? "co" : "ca"}_${queueSignatureHash(signature)}`;
}

// ── 命令信封 ──────────────────────────────────────────────────────────

export function buildQueueEditCommand(
  item: StoredQueueItem,
  nextText: string,
): AssistantSyncCommandEnvelope {
  const snapshot = queueEditSnapshot(item, nextText);
  return {
    command_type: "queue_edit",
    command_id: queueEditCommandId(item.id, snapshot),
    payload: { inbox_id: item.id, snapshot },
  };
}

export function buildQueueRemoveCommand(
  item: StoredQueueItem,
): AssistantSyncCommandEnvelope {
  return {
    command_type: "queue_remove",
    command_id: queueRemoveCommandId(item.id),
    payload: { inbox_id: item.id },
  };
}

export function buildQueueContinueCommand(
  kind: "continue_one" | "continue_all",
  novelId: string,
  threadKey: string,
  queue: ThreadQueueState,
): AssistantSyncCommandEnvelope {
  return {
    command_type: kind,
    command_id: queueContinueCommandId(kind, novelId, threadKey, queue),
    payload: { novel_id: novelId, thread_key: threadKey },
  };
}

/** continue 按钮可用性（无活跃 run 且存在 paused/held 项）。 */
export function queueContinueAvailability(
  queue: ThreadQueueState,
  activeRunId: string | null,
): { count: number; hasActiveRun: boolean; enabled: boolean } {
  const count = pausedQueueCount(queue);
  const hasActiveRun = Boolean(activeRunId);
  return { count, hasActiveRun, enabled: count > 0 && !hasActiveRun };
}
