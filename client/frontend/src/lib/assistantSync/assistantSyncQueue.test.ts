/**
 * c-agent-client-sync 3.3：线程队列纯帮助函数契约测试。
 * 覆盖：四态固定文案、项徽标、队列正文解析、编辑快照保留其它字段、
 * 稳定 command id 与命令信封、continue 可用性。
 */

import { describe, expect, it } from "vitest";
import fixtureJson from "./__fixtures__/assistant_sync_contract.json";
import {
  buildQueueContinueCommand,
  buildQueueEditCommand,
  buildQueueRemoveCommand,
  pausedQueueCount,
  queueContinueAvailability,
  queueContinueCommandId,
  queueEditCommandId,
  queueEditSnapshot,
  queueItemStatusLabel,
  queueItemText,
  queueRemoveCommandId,
  queueSummaryText,
} from "./assistantSyncQueue";
import type {
  QueueReason,
  QueueState,
  ThreadSnapshotResponse,
} from "./protocol";
import {
  createSyncStateFromThreadSnapshot,
  type AssistantSyncState,
  type StoredQueueItem,
  type ThreadQueueState,
} from "./reducer";

const fixture = fixtureJson as unknown as { thread_snapshot: ThreadSnapshotResponse };

function clone<T>(value: T): T {
  return JSON.parse(JSON.stringify(value)) as T;
}

function state(): AssistantSyncState {
  return createSyncStateFromThreadSnapshot(clone(fixture.thread_snapshot));
}

function baseQueue(): ThreadQueueState {
  return state().threads["n1:tab"]!.queue;
}

function summaryQueue(
  queueState: QueueState,
  reason: QueueReason | null,
  count: number,
): ThreadQueueState {
  return {
    ...baseQueue(),
    state: queueState,
    reason,
    pendingCount: count,
    counts: {
      queued: queueState === "queued" ? count : 0,
      paused: queueState === "paused" ? count : 0,
      held_after_restart: queueState === "held_after_restart" ? count : 0,
      held_after_logout: queueState === "held_after_logout" ? count : 0,
    },
  };
}

function pausedItems(count: number, reason: QueueReason = "user_stop"): StoredQueueItem[] {
  return baseQueue()
    .items.slice(0, count)
    .map((item, index) => ({
      ...item,
      position: index + 1,
      status: "paused" as const,
      status_reason: reason,
      payloadLoaded: true,
    }));
}

function pausedQueue(count = 3): ThreadQueueState {
  return {
    ...baseQueue(),
    state: "paused",
    reason: "user_stop",
    pendingCount: count,
    counts: {
      queued: 0,
      paused: count,
      held_after_restart: 0,
      held_after_logout: 0,
    },
    items: pausedItems(count),
    activeRunId: null,
    nextPosition: count + 1,
  };
}

describe("queueSummaryText 四态固定文案", () => {
  it("paused + user_stop / run_failed / budget_exhausted", () => {
    expect(
      queueSummaryText(summaryQueue("paused", "user_stop", 4)),
    ).toBe("已停止当前回复，后面还有 4 条消息，已暂停发送。");
    expect(queueSummaryText(summaryQueue("paused", "run_failed", 3))).toBe(
      "上一条没有完成，后面 3 条消息已暂停。",
    );
    expect(
      queueSummaryText(summaryQueue("paused", "budget_exhausted", 2)),
    ).toBe("本轮已达到用量上限，后面 2 条消息已暂停。");
  });

  it("held_after_restart / held_after_logout", () => {
    expect(
      queueSummaryText(summaryQueue("held_after_restart", "app_restart", 5)),
    ).toBe("应用重新打开后，5 条待处理消息已暂停，不会自动发送。");
    expect(
      queueSummaryText(summaryQueue("held_after_logout", "logout", 6)),
    ).toBe(
      "已退出账号，6 条待处理消息已暂停；重新登录后可选择继续或移除。",
    );
    expect(
      queueSummaryText(summaryQueue("held_after_logout", "account_switch", 1)),
    ).toBe(
      "已退出账号，1 条待处理消息已暂停；重新登录后可选择继续或移除。",
    );
  });

  it("queued（thread_busy 排队中 / concurrency_wait 固定文案）；空队列返回 null", () => {
    expect(queueSummaryText(summaryQueue("queued", "thread_busy", 2))).toBe("排队中");
    expect(queueSummaryText(summaryQueue("queued", "concurrency_wait", 2))).toBe(
      "当前并发名额已满，已排队，有空位后自动开始。",
    );
    expect(
      queueSummaryText({ ...summaryQueue("queued", null, 0), items: [] }),
    ).toBeNull();
    expect(queueSummaryText({ ...baseQueue(), pendingCount: 0, items: [] })).toBeNull();
  });

  it("queueItemStatusLabel 按 status + status_reason 区分", () => {
    const base = baseQueue().items[0]!;
    expect(queueItemStatusLabel({ ...base, status: "queued", status_reason: "thread_busy" })).toBe(
      "排队中",
    );
    expect(
      queueItemStatusLabel({ ...base, status: "queued", status_reason: "concurrency_wait" }),
    ).toBe("排队中 · 等待并发名额");
    expect(queueItemStatusLabel({ ...base, status: "paused", status_reason: "user_stop" })).toBe(
      "已暂停 · 已停止当前回复",
    );
    expect(queueItemStatusLabel({ ...base, status: "paused", status_reason: "run_failed" })).toBe(
      "已暂停 · 上一条未完成",
    );
    expect(
      queueItemStatusLabel({ ...base, status: "paused", status_reason: "budget_exhausted" }),
    ).toBe("已暂停 · 达到用量上限");
    expect(
      queueItemStatusLabel({
        ...base,
        status: "held_after_restart",
        status_reason: "app_restart",
      }),
    ).toBe("已暂挂 · 应用重启");
    expect(
      queueItemStatusLabel({
        ...base,
        status: "held_after_logout",
        status_reason: "logout",
      }),
    ).toBe("已暂挂 · 已退出账号");
  });
});

describe("queueItemText / queueEditSnapshot", () => {
  it("snapshot.text 优先；否则按 request_id 找 durable user message", () => {
    const snapshotState = state();
    const base = baseQueue().items[0]!;
    const withText: StoredQueueItem = {
      ...base,
      payload: { text: "快照里的正文", page: "chapter" },
    };
    expect(queueItemText(snapshotState, withText)).toBe("快照里的正文");

    const requestId = baseQueue().items[0]!.request_id!;
    const withoutText: StoredQueueItem = { ...base, request_id: requestId, payload: {} };
    expect(queueItemText(snapshotState, withoutText)).toBe(
      "先把这一章的设定核对一下。",
    );
    expect(
      queueItemText(snapshotState, { ...withoutText, request_id: "req-missing", payload: {} }),
    ).toBe("");
  });

  it("编辑快照保留原 payload 的其它字段，只替换 text；不修改原对象", () => {
    const item: StoredQueueItem = {
      ...baseQueue().items[1]!,
      payload: {
        text: "旧正文",
        page: "chapter",
        thinking: true,
        prose_text_marker: "keep",
        nested: { a: 1 },
      },
      has_prose_text: true,
    };
    const snapshot = queueEditSnapshot(item, "新正文");
    expect(snapshot).toEqual({
      text: "新正文",
      page: "chapter",
      thinking: true,
      prose_text_marker: "keep",
      nested: { a: 1 },
    });
    expect((item.payload as Record<string, unknown>).text).toBe("旧正文");
    expect(queueEditSnapshot({ ...item, payload: undefined }, "只有正文")).toEqual({
      text: "只有正文",
    });
  });

  it("queue_edit 命令顶层只有 inbox_id + snapshot（无顶层 text），同内容同 id、改文本换 id", () => {
    const item: StoredQueueItem = {
      ...baseQueue().items[0]!,
      payload: { text: "旧", page: "chapter" },
    };
    const first = buildQueueEditCommand(item, "新正文");
    const again = buildQueueEditCommand(item, "新正文");
    const changed = buildQueueEditCommand(item, "另一个正文");
    expect(first.command_type).toBe("queue_edit");
    expect(first.payload).toEqual({
      inbox_id: item.id,
      snapshot: { text: "新正文", page: "chapter" },
    });
    expect(Object.keys(first.payload ?? {}).sort()).toEqual(["inbox_id", "snapshot"]);
    expect(first.command_id).toBe(again.command_id);
    expect(first.command_id).not.toBe(changed.command_id);
    expect(first.command_id).toBe(
      queueEditCommandId(item.id, { text: "新正文", page: "chapter" }),
    );
    expect(first.command_id!.length).toBeLessThanOrEqual(64);
  });

  it("queue_remove 只带 inbox_id；continue 命令带 novel_id/thread_key 且同状态同 id", () => {
    const item = baseQueue().items[0]!;
    const remove = buildQueueRemoveCommand(item);
    expect(remove.command_type).toBe("queue_remove");
    expect(remove.payload).toEqual({ inbox_id: item.id });
    expect(remove.command_id).toBe(queueRemoveCommandId(item.id));

    const queue = pausedQueue(3);
    const one = buildQueueContinueCommand("continue_one", "n1", "tab", queue);
    const all = buildQueueContinueCommand("continue_all", "n1", "tab", queue);
    expect(one.command_type).toBe("continue_one");
    expect(all.command_type).toBe("continue_all");
    expect(one.payload).toEqual({ novel_id: "n1", thread_key: "tab" });
    expect(all.payload).toEqual({ novel_id: "n1", thread_key: "tab" });
    expect(one.command_id).toBe(
      queueContinueCommandId("continue_one", "n1", "tab", queue),
    );
    expect(one.command_id).toBe(
      queueContinueCommandId("continue_one", "n1", "tab", pausedQueue(3)),
    );
    expect(one.command_id).not.toBe(
      queueContinueCommandId("continue_all", "n1", "tab", queue),
    );
    // 状态变化（例如另一项被移除 / active run 出现）→ 新 id，迟到点击由服务端按最新状态拒绝。
    const other = { ...queue, items: queue.items.slice(0, 2), pendingCount: 2 };
    expect(one.command_id).not.toBe(
      queueContinueCommandId("continue_one", "n1", "tab", other),
    );
    const withRun = { ...queue, activeRunId: "run-9" };
    expect(one.command_id).not.toBe(
      queueContinueCommandId("continue_one", "n1", "tab", withRun),
    );
  });
});

describe("queueContinueAvailability", () => {
  it("只有无活跃 run 且存在 paused/held 项时可用；有活跃 run 时禁用并计数", () => {
    const queue = pausedQueue(3);
    expect(queueContinueAvailability(queue, null)).toEqual({
      count: 3,
      hasActiveRun: false,
      enabled: true,
    });
    expect(queueContinueAvailability(queue, "run-1")).toEqual({
      count: 3,
      hasActiveRun: true,
      enabled: false,
    });
    const queuedOnly = {
      ...queue,
      state: "queued" as const,
      reason: "thread_busy" as const,
      items: queue.items.map((item) => ({
        ...item,
        status: "queued" as const,
        status_reason: "thread_busy" as const,
      })),
    };
    expect(queueContinueAvailability(queuedOnly, null).enabled).toBe(false);
    expect(queueContinueAvailability(queuedOnly, null).count).toBe(0);
    expect(pausedQueueCount(queue)).toBe(3);
  });

  it("摘要只有 counts 没有 items 时仍能给出暂停数量（快照前不误判为 0）", () => {
    const queue = { ...pausedQueue(0), items: [], counts: {
      queued: 0,
      paused: 2,
      held_after_restart: 1,
      held_after_logout: 0,
    } };
    expect(pausedQueueCount(queue)).toBe(3);
    expect(queueContinueAvailability(queue, null).enabled).toBe(true);
  });
});
