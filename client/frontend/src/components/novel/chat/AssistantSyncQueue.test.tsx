/**
 * c-agent-client-sync 3.3：AssistantSyncQueue 组件测试。
 * 覆盖：四态渲染固定文案、continue 按钮守卫/提示/幂等 command id、编辑快照、
 * 移除、回执/错误、命令后刷新（迟到/并发以 store 最新 props 校准）。
 */

// @vitest-environment jsdom
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import fixtureJson from "@/lib/assistantSync/__fixtures__/assistant_sync_contract.json";
import type { AssistantSyncCommandEnvelope } from "@/lib/assistantSync/assistantSyncTransport";
import type {
  CommandReceipt,
  ThreadSnapshotResponse,
} from "@/lib/assistantSync/protocol";
import {
  createSyncStateFromThreadSnapshot,
  type AssistantSyncState,
  type StoredQueueItem,
  type ThreadQueueState,
} from "@/lib/assistantSync/reducer";
import { AssistantSyncQueue } from "./AssistantSyncQueue";

const fixture = fixtureJson as unknown as {
  thread_snapshot: ThreadSnapshotResponse;
};

function clone<T>(value: T): T {
  return JSON.parse(JSON.stringify(value)) as T;
}

function baseState(): AssistantSyncState {
  return createSyncStateFromThreadSnapshot(clone(fixture.thread_snapshot));
}

function baseQueue(q = baseState()): ThreadQueueState {
  return q.threads["n1:tab"]!.queue;
}

function pausedItems(
  source: StoredQueueItem[],
  count: number,
  status: "paused" | "held_after_restart" | "held_after_logout" = "paused",
): StoredQueueItem[] {
  return source.slice(0, count).map((item, index) => ({
    ...item,
    position: index + 1,
    status,
    status_reason:
      status === "paused" ? "user_stop" : status === "held_after_restart" ? "app_restart" : "logout",
    payloadLoaded: true,
  }));
}

function pausedQueue(count = 3): ThreadQueueState {
  const q = baseQueue();
  return {
    ...q,
    state: "paused",
    reason: "user_stop",
    pendingCount: count,
    counts: { queued: 0, paused: count, held_after_restart: 0, held_after_logout: 0 },
    items: pausedItems(q.items, count),
    activeRunId: null,
    nextPosition: count + 1,
  };
}

function setup(postCommand?: (command: AssistantSyncCommandEnvelope) => Promise<CommandReceipt | null>): {
  postCommand: ReturnType<typeof vi.fn>;
  refresh: ReturnType<typeof vi.fn>;
  props: (overrides?: Partial<{
    state: AssistantSyncState;
    queue: ThreadQueueState;
    activeRunId: string | null;
  }>) => {
    state: AssistantSyncState;
    queue: ThreadQueueState;
    activeRunId: string | null;
    novelId: string;
    threadKey: string;
    postCommand: (command: AssistantSyncCommandEnvelope) => Promise<CommandReceipt | null>;
    refresh: () => Promise<void>;
  };
} {
  const postCommandMock = vi.fn(
    postCommand ??
      (async () => ({ ok: true } as unknown as CommandReceipt)),
  );
  const refresh = vi.fn(async () => undefined);
  return {
    postCommand: postCommandMock,
    refresh,
    props: (overrides = {}) => ({
      state: overrides.state ?? baseState(),
      queue: overrides.queue ?? baseQueue(),
      activeRunId: overrides.activeRunId === undefined ? null : overrides.activeRunId,
      novelId: "n1",
      threadKey: "tab",
      postCommand: postCommandMock,
      refresh,
    }),
  };
}

describe("AssistantSyncQueue 四态列表", () => {
  it("渲染摘要固定文案、每项 status/status_reason/position、正文与有活跃 run 的禁用提示", () => {
    const { props, postCommand } = setup();
    render(
      <AssistantSyncQueue {...props({ activeRunId: "run-1" })} />,
    );
    expect(screen.getByTestId("aui2-queue-title").textContent).toContain("4 条排队消息");
    expect(screen.getByTestId("aui2-queue-summary").textContent).toBe(
      "已停止当前回复，后面还有 4 条消息，已暂停发送。",
    );
    expect(screen.getByTestId("aui2-queue-item-status-inbox-1").textContent).toBe("排队中");
    expect(screen.getByTestId("aui2-queue-item-status-inbox-2").textContent).toBe(
      "已暂停 · 已停止当前回复",
    );
    expect(screen.getByTestId("aui2-queue-item-status-inbox-3").textContent).toBe(
      "已暂挂 · 应用重启",
    );
    expect(screen.getByTestId("aui2-queue-item-status-inbox-4").textContent).toBe(
      "已暂挂 · 已退出账号",
    );
    expect(screen.getByTestId("aui2-queue-text-inbox-1").textContent).toBe("排队消息一");
    expect(screen.getByTestId("aui2-queue-text-inbox-4").textContent).toBe("登出暂挂消息四");
    const inbox2 = screen.getByTestId("aui2-queue-item-inbox-2");
    expect(inbox2.getAttribute("data-status")).toBe("paused");
    expect(inbox2.getAttribute("data-reason")).toBe("user_stop");
    expect(inbox2.getAttribute("data-session-id")).toBe("s-current");
    expect(inbox2.textContent).toContain("#2");

    // 有活跃 run：继续按钮 disabled + 固定提示
    const one = screen.getByTestId("aui2-queue-continue-one") as HTMLButtonElement;
    const all = screen.getByTestId("aui2-queue-continue-all") as HTMLButtonElement;
    expect(one.disabled).toBe(true);
    expect(all.disabled).toBe(true);
    expect(screen.getByTestId("aui2-queue-continue-hint").textContent).toBe(
      "当前回复还未结束，等它结束后再继续。",
    );
    fireEvent.click(one);
    expect(postCommand).not.toHaveBeenCalled();
  });

  it("held_after_restart / held_after_logout：刷新后从 store 渲染固定文案，不自动继续，仍可继续/移除", () => {
    const base = pausedQueue(3);
    const restart: ThreadQueueState = {
      ...base,
      state: "held_after_restart",
      reason: "app_restart",
      counts: { queued: 0, paused: 0, held_after_restart: 3, held_after_logout: 0 },
      items: base.items.map((item) => ({
        ...item,
        status: "held_after_restart" as const,
        status_reason: "app_restart" as const,
      })),
    };
    const { props, postCommand } = setup();
    const { rerender } = render(<AssistantSyncQueue {...props({ queue: restart })} />);
    expect(screen.getByTestId("aui2-queue-summary").textContent).toBe(
      "应用重新打开后，3 条待处理消息已暂停，不会自动发送。",
    );
    expect(screen.getByTestId("aui2-queue-item-status-inbox-1").textContent).toBe(
      "已暂挂 · 应用重启",
    );
    expect((screen.getByTestId("aui2-queue-continue-one") as HTMLButtonElement).disabled).toBe(
      false,
    );
    expect(postCommand).not.toHaveBeenCalled(); // 不自动继续，等作者显式点

    const logout: ThreadQueueState = {
      ...restart,
      state: "held_after_logout",
      reason: "account_switch",
      counts: { queued: 0, paused: 0, held_after_restart: 0, held_after_logout: 3 },
      items: restart.items.map((item) => ({
        ...item,
        status: "held_after_logout" as const,
        status_reason: "account_switch" as const,
      })),
    };
    rerender(<AssistantSyncQueue {...props({ queue: logout })} />);
    expect(screen.getByTestId("aui2-queue-summary").textContent).toBe(
      "已退出账号，3 条待处理消息已暂停；重新登录后可选择继续或移除。",
    );
    expect(screen.getByTestId("aui2-queue-item-status-inbox-1").textContent).toBe(
      "已暂挂 · 已退出账号",
    );
    expect(screen.getByTestId("aui2-queue-remove-inbox-1")).toBeTruthy();
    expect(postCommand).not.toHaveBeenCalled();
  });

  it("没有 paused/held 项（仅 queued）不显示继续按钮", () => {
    const q = baseQueue();
    const queued = {
      ...q,
      state: "queued" as const,
      reason: "thread_busy" as const,
      items: q.items.map((item) => ({
        ...item,
        status: "queued" as const,
        status_reason: "thread_busy" as const,
      })),
    };
    const { props } = setup();
    render(<AssistantSyncQueue {...props({ queue: queued })} />);
    expect(screen.queryByTestId("aui2-queue-continue-one")).toBeNull();
    expect(screen.queryByTestId("aui2-queue-continue-all")).toBeNull();
    expect(screen.getByTestId("aui2-queue-summary").textContent).toBe("排队中");
  });
});

describe("AssistantSyncQueue 继续命令", () => {
  it("无活跃 run 且 3 条 paused：继续这一条只发 continue_one，回执 N-1，重复点击同 command id", async () => {
    const { props, postCommand, refresh } = setup();
    render(<AssistantSyncQueue {...props({ queue: pausedQueue(3) })} />);
    const one = screen.getByTestId("aui2-queue-continue-one") as HTMLButtonElement;
    const all = screen.getByTestId("aui2-queue-continue-all") as HTMLButtonElement;
    expect(one.disabled).toBe(false);
    expect(all.disabled).toBe(false);
    expect(all.textContent).toBe("全部继续（3 条）");

    fireEvent.click(one);
    await waitFor(() => expect(postCommand).toHaveBeenCalledTimes(1));
    const command = postCommand.mock.calls[0]![0] as AssistantSyncCommandEnvelope;
    expect(command.command_type).toBe("continue_one");
    expect(command.payload).toEqual({ novel_id: "n1", thread_key: "tab" });
    expect(command.command_id).toMatch(/^co_/);
    await waitFor(() =>
      expect(screen.getByTestId("aui2-queue-notice").textContent).toBe(
        "已继续这一条；其余 2 条仍保持暂停，不会自动发送。",
      ),
    );
    expect(refresh).toHaveBeenCalledTimes(1);

    // props 仍是旧 store（尚未收到新 run）：重复点击同状态 → 同 command id（服务端幂等）。
    await waitFor(() => expect(one.disabled).toBe(false));
    fireEvent.click(one);
    await waitFor(() => expect(postCommand).toHaveBeenCalledTimes(2));
    expect((postCommand.mock.calls[1]![0] as AssistantSyncCommandEnvelope).command_id).toBe(
      command.command_id,
    );
    expect(refresh).toHaveBeenCalledTimes(2);
  });

  it("全部继续：固定按钮名与回执，命令 continue_all", async () => {
    const { props, postCommand } = setup();
    render(<AssistantSyncQueue {...props({ queue: pausedQueue(3) })} />);
    const all = screen.getByTestId("aui2-queue-continue-all");
    expect(all.textContent).toBe("全部继续（3 条）");
    fireEvent.click(all);
    await waitFor(() => expect(postCommand).toHaveBeenCalledTimes(1));
    const command = postCommand.mock.calls[0]![0] as AssistantSyncCommandEnvelope;
    expect(command.command_type).toBe("continue_all");
    expect(command.payload).toEqual({ novel_id: "n1", thread_key: "tab" });
    expect(command.command_id).toMatch(/^ca_/);
    await waitFor(() =>
      expect(screen.getByTestId("aui2-queue-notice").textContent).toBe(
        "已恢复队列，将按顺序自动发送。",
      ),
    );
  });

  it("命令失败/迟到冲突：显示错误并 refresh；以新 props（活跃 run）校准为禁用", async () => {
    const { props, postCommand, refresh } = setup(async () => {
      throw Object.assign(new Error("队列项状态已变化，请刷新后重试"), {
        code: "queue_state_conflict",
        status: 409,
      });
    });
    const { rerender } = render(
      <AssistantSyncQueue {...props({ queue: pausedQueue(3) })} />,
    );
    fireEvent.click(screen.getByTestId("aui2-queue-continue-one"));
    await waitFor(() =>
      expect(screen.getByTestId("aui2-queue-error").textContent).toContain(
        "队列项状态已变化，请刷新后重试",
      ),
    );
    expect(postCommand).toHaveBeenCalledTimes(1);
    expect(refresh).toHaveBeenCalledTimes(1);
    await waitFor(() =>
      expect((screen.getByTestId("aui2-queue-continue-one") as HTMLButtonElement).disabled).toBe(
        false,
      ),
    );

    // 刷新后的 store：run 已出现 → 继续按钮禁用 + 提示（迟到的本地 state 不能越过它）。
    rerender(<AssistantSyncQueue {...props({ queue: pausedQueue(3), activeRunId: "run-9" })} />);
    expect((screen.getByTestId("aui2-queue-continue-one") as HTMLButtonElement).disabled).toBe(
      true,
    );
    expect(screen.getByTestId("aui2-queue-continue-hint").textContent).toBe(
      "当前回复还未结束，等它结束后再继续。",
    );
    fireEvent.click(screen.getByTestId("aui2-queue-continue-all"));
    expect(postCommand).toHaveBeenCalledTimes(1);
  });
});

describe("AssistantSyncQueue 编辑 / 移除", () => {
  it("编辑：基于当前完整 snapshot 只换 text，queue_edit 顶层只有 inbox_id+snapshot，保存后刷新", async () => {
    const queue = pausedQueue(3);
    const items = queue.items.map((item) =>
      item.id === "inbox-2"
        ? {
            ...item,
            payload: { text: "旧正文", page: "chapter", thinking: true, nested: { a: 1 } },
            has_prose_text: true,
          }
        : item,
    );
    const editedQueue: ThreadQueueState = { ...queue, items };
    const { props, postCommand, refresh } = setup();
    render(<AssistantSyncQueue {...props({ queue: editedQueue })} />);
    fireEvent.click(screen.getByTestId("aui2-queue-edit-inbox-2"));
    const input = screen.getByTestId("aui2-queue-edit-input-inbox-2") as HTMLTextAreaElement;
    expect(input.value).toBe("旧正文");
    fireEvent.change(input, { target: { value: "新正文" } });
    fireEvent.click(screen.getByTestId("aui2-queue-edit-save-inbox-2"));

    await waitFor(() => expect(postCommand).toHaveBeenCalledTimes(1));
    const command = postCommand.mock.calls[0]![0] as AssistantSyncCommandEnvelope;
    expect(command.command_type).toBe("queue_edit");
    expect(command.payload).toEqual({
      inbox_id: "inbox-2",
      snapshot: { text: "新正文", page: "chapter", thinking: true, nested: { a: 1 } },
    });
    expect(Object.keys(command.payload ?? {}).sort()).toEqual(["inbox_id", "snapshot"]);
    expect(command.command_id).toMatch(/^qe_/);
    await waitFor(() =>
      expect(screen.getByTestId("aui2-queue-notice").textContent).toBe(
        "已保存这条待处理消息。",
      ),
    );
    expect(screen.queryByTestId("aui2-queue-edit-input-inbox-2")).toBeNull();
    expect(refresh).toHaveBeenCalledTimes(1);
  });

  it("编辑取消不调命令；空正文不能保存", async () => {
    const { props, postCommand } = setup();
    render(<AssistantSyncQueue {...props({ queue: pausedQueue(3) })} />);
    fireEvent.click(screen.getByTestId("aui2-queue-edit-inbox-1"));
    const input = screen.getByTestId("aui2-queue-edit-input-inbox-1") as HTMLTextAreaElement;
    fireEvent.change(input, { target: { value: "   " } });
    expect((screen.getByTestId("aui2-queue-edit-save-inbox-1") as HTMLButtonElement).disabled).toBe(
      true,
    );
    fireEvent.click(screen.getByTestId("aui2-queue-edit-cancel-inbox-1"));
    expect(screen.queryByTestId("aui2-queue-edit-input-inbox-1")).toBeNull();
    expect(postCommand).not.toHaveBeenCalled();
  });

  it("移除：只带 inbox_id 的 queue_remove，成功回执并 refresh", async () => {
    const { props, postCommand, refresh } = setup();
    render(<AssistantSyncQueue {...props({ queue: pausedQueue(3) })} />);
    fireEvent.click(screen.getByTestId("aui2-queue-remove-inbox-1"));
    await waitFor(() => expect(postCommand).toHaveBeenCalledTimes(1));
    const command = postCommand.mock.calls[0]![0] as AssistantSyncCommandEnvelope;
    expect(command.command_type).toBe("queue_remove");
    expect(command.command_id).toBe("qr_inbox-1");
    expect(command.payload).toEqual({ inbox_id: "inbox-1" });
    await waitFor(() =>
      expect(screen.getByTestId("aui2-queue-notice").textContent).toBe(
        "已移除这条待处理消息。",
      ),
    );
    expect(refresh).toHaveBeenCalledTimes(1);
  });

  it("被编辑项从新 store 消失（已移除/消费）→ 自动收起编辑框，不再对幽灵项发命令", () => {
    const { props, postCommand } = setup();
    const queue = pausedQueue(3);
    const { rerender } = render(<AssistantSyncQueue {...props({ queue })} />);
    fireEvent.click(screen.getByTestId("aui2-queue-edit-inbox-1"));
    expect(screen.getByTestId("aui2-queue-edit-input-inbox-1")).toBeTruthy();
    rerender(
      <AssistantSyncQueue
        {...props({
          queue: {
            ...queue,
            items: queue.items.filter((item) => item.id !== "inbox-1"),
            pendingCount: 2,
          },
        })}
      />,
    );
    expect(screen.queryByTestId("aui2-queue-edit-input-inbox-1")).toBeNull();
    expect(postCommand).not.toHaveBeenCalled();
  });
});

describe("AssistantSyncQueue DSH 式紧贴 dock", () => {
  it("多条 queued 默认折叠为 count 栏，点开后才有行；不是空队列气泡", () => {
    const base = baseQueue();
    const queued: ThreadQueueState = {
      ...base,
      state: "queued",
      reason: "thread_busy",
      pendingCount: 3,
      counts: { queued: 3, paused: 0, held_after_restart: 0, held_after_logout: 0 },
      items: base.items.slice(0, 3).map((item, index) => ({
        ...item,
        position: index + 1,
        status: "queued" as const,
        status_reason: "thread_busy" as const,
      })),
      activeRunId: "run-1",
    };
    const { props } = setup();
    render(<AssistantSyncQueue {...props({ queue: queued })} />);
    const toggle = screen.getByTestId("aui2-queue-toggle");
    expect(toggle.getAttribute("aria-expanded")).toBe("false");
    expect(screen.getByTestId("aui2-queue-title").textContent).toBe("3 条排队消息");
    expect(screen.queryByTestId("aui2-queue-list")).toBeNull();
    expect(screen.queryByTestId("aui2-queue-item-inbox-1")).toBeNull();

    fireEvent.click(toggle);
    expect(toggle.getAttribute("aria-expanded")).toBe("true");
    expect(screen.getByTestId("aui2-queue-list").children).toHaveLength(3);
    expect(screen.getByTestId("aui2-queue-text-inbox-1").textContent).toBe("排队消息一");
  });

  it("单条队列直接露出紧凑行（无 count header）；暂停状态默认展开供继续", () => {
    const queued = baseQueue();
    const one: ThreadQueueState = {
      ...queued,
      pendingCount: 1,
      items: [queued.items[0]!],
    };
    const { props } = setup();
    const { rerender } = render(<AssistantSyncQueue {...props({ queue: one })} />);
    expect(screen.queryByTestId("aui2-queue-toggle")).toBeNull();
    expect(screen.getByTestId("aui2-queue-item-inbox-1")).toBeTruthy();

    const pausedOne: ThreadQueueState = {
      ...one,
      state: "paused",
      reason: "user_stop",
      counts: { queued: 0, paused: 1, held_after_restart: 0, held_after_logout: 0 },
      items: [{ ...one.items[0]!, status: "paused", status_reason: "user_stop" }],
      activeRunId: null,
    };
    rerender(<AssistantSyncQueue {...props({ queue: pausedOne })} />);
    expect(screen.getByTestId("aui2-queue-item-inbox-1")).toBeTruthy();
    expect(screen.getByTestId("aui2-queue-continue-one")).toBeTruthy();
  });
});
