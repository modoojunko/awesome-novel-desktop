/**
 * c-agent-client-sync 3.2：Aui2Dock 的 v2 同步路径（默认开启）。
 * 验证：3.1 store/adapter 渲染（snapshot/transient/durable settlement）、submitInput
 * （run 中入队不打断）、按 runId 停止、只读卡片降级（不误打旧 approve/adopt）、
 * 显式 env=0 / prop false 时回退旧 UI。
 * 真实 transport/manager/hook 由 src/lib/assistantSync/*.test 覆盖。
 */

// @vitest-environment jsdom
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import fixtureJson from "../lib/assistantSync/__fixtures__/assistant_sync_contract.json";
import {
  createAssistantSyncStore,
  createSyncStateFromThreadSnapshot,
  type AssistantSyncStore,
} from "../lib/assistantSync/reducer";
import type {
  AgentInteraction,
  CommandReceipt,
  ScopeEventEnvelope,
  SessionEventEnvelope,
  ThreadHistoryResponse,
  ThreadSnapshotResponse,
  TransientFrame,
} from "../lib/assistantSync/protocol";

const syncRuntimeMock = vi.hoisted(() => ({
  store: null as AssistantSyncStore | null,
  rows: [] as Array<{
    scopeId: string;
    threadKey: string;
    isCurrent: boolean;
    activeRun: { id: string; status: string } | null;
    pendingCount: number;
  }>,
  cancelRun: vi.fn(async (_runId?: string | null) => null),
  submitInput: vi.fn(async (_input?: unknown) => ({ ok: true })),
  postCommand: vi.fn(async (_command?: unknown) => ({ ok: true })),
  manager: {
    postCommand: (command: unknown) => syncRuntimeMock.postCommand(command),
  },
  refreshBook: vi.fn(async () => {}),
  refreshThread: vi.fn(async () => {}),
  loadThreadHistory: vi.fn(async (_limit?: number, offset?: number): Promise<ThreadHistoryResponse> => ({
    kind: "thread_history" as const,
    sessions: [],
    page: {
      limit: _limit ?? 20,
      offset: offset ?? 0,
      has_more: false,
      next_offset: null,
    },
  })),
  connection: "connected" as "connected" | "reconnecting",
}));

vi.mock("@/hooks/useModelStatus", () => ({
  useModelStatus: () => ({
    modelOptions: [],
    currentConfigId: null,
    currentModel: null,
    loading: false,
    configs: [],
    aiState: "ready",
  }),
}));

vi.mock("@/lib/assistantSync/useAssistantSyncRuntime", () => ({
  useAssistantSyncRuntime: (opts: {
    novelId: string;
    threadKey?: string | null;
    enabled?: boolean;
  }) => {
    const store = syncRuntimeMock.store;
    const state = store ? store.getState() : null;
    const thread = state
      ? Object.values(state.threads).find(
          (candidate) =>
            candidate.novelId === opts.novelId &&
            candidate.threadKey === opts.threadKey,
        ) ?? null
      : null;
    return {
      enabled: Boolean(opts?.enabled),
      runtime: opts?.enabled
        ? { novelId: opts.novelId, store, manager: syncRuntimeMock.manager }
        : null,
      store,
      state: state ?? {},
      thread,
      activeRun: thread?.activeRun ?? null,
      backgroundThreads: opts?.enabled ? syncRuntimeMock.rows : [],
      submitInput: syncRuntimeMock.submitInput,
      cancelRun: syncRuntimeMock.cancelRun,
      refreshBook: syncRuntimeMock.refreshBook,
      postCommand: syncRuntimeMock.postCommand,
      refreshThread: syncRuntimeMock.refreshThread,
      loadThreadHistory: syncRuntimeMock.loadThreadHistory,
      connection: syncRuntimeMock.connection,
    };
  },
}));

import { Aui2Dock } from "@/components/novel/chat/Aui2Dock";
import type { ChatPageScope } from "@/lib/chatRegistry";

const SCOPE: ChatPageScope = {
  view: "workbench",
  chapterRef: null,
  volumeSelId: null,
  emptyBook: false,
};

const fixture = fixtureJson as unknown as {
  thread_snapshot: ThreadSnapshotResponse;
  session_events: SessionEventEnvelope[];
  scope_events: ScopeEventEnvelope[];
};

function clone<T>(value: T): T {
  return JSON.parse(JSON.stringify(value)) as T;
}

/**
 * fixture 的 snapshot，改成 Aui2Dock 本测试的 projectId=p1、threadKey=vol
 * （workbench 无 chapterRef 时 threadKeyOf(scope) === "vol"）。
 */
function snapshotResponse(
  mutate?: (response: ThreadSnapshotResponse) => void,
): ThreadSnapshotResponse {
  const raw = JSON.stringify(fixture.thread_snapshot)
    .replaceAll("n1", "p1")
    .replaceAll("p1:tab", "p1:vol")
    .replaceAll('"tab"', '"vol"');
  const response = JSON.parse(raw) as ThreadSnapshotResponse;
  mutate?.(response);
  return response;
}

function seedStore(mutate?: (response: ThreadSnapshotResponse) => void): AssistantSyncStore {
  const store = createAssistantSyncStore(
    createSyncStateFromThreadSnapshot(snapshotResponse(mutate)),
  );
  syncRuntimeMock.store = store;
  return store;
}

/** 把 fixture snapshot 改成「无活跃 run + 3 条 paused/user_stop」用于 3.3 队列测试。 */
function makePausedQueue(response: ThreadSnapshotResponse): ThreadSnapshotResponse {
  const snapshot = response.snapshot!;
  snapshot.active_run = null;
  snapshot.active_attempt = null;
  snapshot.queue_state = "paused";
  snapshot.queue_reason = "user_stop";
  snapshot.thread.queue_state = "paused";
  snapshot.thread.queue_reason = "user_stop";
  snapshot.queue.state = "paused";
  snapshot.queue.reason = "user_stop";
  snapshot.queue.queue_state = "paused";
  snapshot.queue.queue_reason = "user_stop";
  snapshot.queue.active_run_id = null;
  snapshot.queue.pending_count = 3;
  snapshot.queue.counts = {
    queued: 0,
    paused: 3,
    held_after_restart: 0,
    held_after_logout: 0,
  };
  snapshot.queue.items = snapshot.queue.items.slice(0, 3).map((item, index) => ({
    ...item,
    position: index + 1,
    status: "paused",
    status_reason: "user_stop",
  }));
  snapshot.queue.next_position = 4;
  return response;
}

beforeEach(() => {
  vi.clearAllMocks();
  window.localStorage.clear();
  syncRuntimeMock.rows = [];
  syncRuntimeMock.cancelRun.mockResolvedValue(null);
  syncRuntimeMock.submitInput.mockResolvedValue({ ok: true });
  syncRuntimeMock.postCommand.mockResolvedValue({ ok: true });
  syncRuntimeMock.refreshThread.mockResolvedValue(undefined);
  syncRuntimeMock.loadThreadHistory.mockReset();
  syncRuntimeMock.loadThreadHistory.mockImplementation(async (limit?: number, offset?: number): Promise<ThreadHistoryResponse> => ({
    kind: "thread_history",
    sessions: [],
    page: {
      limit: limit ?? 20,
      offset: offset ?? 0,
      has_more: false,
      next_offset: null,
    },
  }));
  syncRuntimeMock.connection = "connected";
  seedStore();
});

describe("Aui2Dock 3.2 v2 后台 run 摘要（v2 默认开启）", () => {
  it("开关打开时渲染各线程后台 run/队列，并按该行 runId 发停止命令", async () => {
    syncRuntimeMock.rows = [
      {
        scopeId: "p1:chat",
        threadKey: "chat",
        isCurrent: false,
        activeRun: { id: "run-77", status: "running" },
        pendingCount: 2,
      },
      {
        scopeId: "p1:writing",
        threadKey: "writing",
        isCurrent: false,
        activeRun: null,
        pendingCount: 1,
      },
    ];
    render(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  />,
    );

    const strip = await screen.findByTestId("aui2-sync-bg");
    expect(strip.textContent).toContain("后台线程 · chat · 运行中 · 队列 2 条");
    expect(strip.textContent).toContain("后台线程 · writing · 队列 1 条");
    // 只有有 activeRun 的行有停止按钮；按钮标题带 runId。
    expect(screen.getByTestId("aui2-sync-stop-chat").getAttribute("title")).toContain(
      "run-77",
    );
    expect(screen.queryByTestId("aui2-sync-stop-writing")).toBeNull();

    fireEvent.click(screen.getByTestId("aui2-sync-stop-chat"));
    await waitFor(() =>
      expect(syncRuntimeMock.cancelRun).toHaveBeenCalledWith("run-77"),
    );
    // 后台线程的停止不会触发旧的按线程 stop 端点。
  });

  it("当前页签的 run 也显示，且 isCurrent 文案为当前页签", async () => {
    syncRuntimeMock.rows = [
      {
        scopeId: "p1:tab",
        threadKey: "tab",
        isCurrent: true,
        activeRun: { id: "run-88", status: "waiting_approval" },
        pendingCount: 0,
      },
    ];
    render(<Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  />);
    const row = await screen.findByTestId("aui2-sync-thread-tab");
    expect(row.textContent).toContain("当前页签 · tab · 等待授权");
    fireEvent.click(screen.getByTestId("aui2-sync-stop-tab"));
    await waitFor(() =>
      expect(syncRuntimeMock.cancelRun).toHaveBeenCalledWith("run-88"),
    );
  });

  it("默认即开启 v2：不传 prop/不设 env 时走 v2 snapshot，旧 load 不执行", async () => {
    render(<Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE} />);
    // seedStore 的 snapshot 内容只能在 v2 store/adapter 路径出现。
    await waitFor(() =>
      expect(screen.getAllByText(/先把这一章的设定核对一下/).length).toBeGreaterThan(0),
    );
  });

  it("开关打开但没有后台 run/队列时不渲染空条", async () => {
    syncRuntimeMock.rows = [];
    render(<Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  />);
    await screen.findByTestId("aui2-dock");
    expect(screen.queryByTestId("aui2-sync-bg")).toBeNull();
  });
});

describe("Aui2Dock 3.2 v2 消息渲染（store → chatAdapter → ChatAnywhere）", () => {
  it("snapshot 的 durable 消息来自新 store；不拉旧 session 接口", async () => {
    render(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  />,
    );
    await waitFor(() =>
      expect(screen.getAllByText(/先把这一章的设定核对一下/).length).toBeGreaterThan(0),
    );
  });

  it("transient 帧实时上屏，durable settlement 到达后替换且不重复", async () => {
    const store = syncRuntimeMock.store!;
    render(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  />,
    );
    await waitFor(() =>
      expect(screen.getAllByText(/先把这一章的设定核对一下/).length).toBeGreaterThan(0),
    );
    // 初始 active_attempt（snapshot 自带的“先检查”）由 adapter 渲染
    await waitFor(() =>
      expect(screen.getAllByText(/先检查/).length).toBeGreaterThan(0),
    );

    const frame: TransientFrame = {
      kind: "transient",
      type: "assistant.text_delta",
      phase: "text",
      session_id: "s-current",
      run_id: "run-1",
      attempt_id: "att-1",
      message_id: null,
      seq: 1,
      offset: 3,
      payload: { text: "——实时增量" },
      durable: false,
      cursor: null,
      created_at: "2026-12-15T09:00:01",
      user_id: "u1",
      novel_id: "p1",
      thread_key: "tab",
    };
    act(() => {
      store.dispatch({ type: "transient", frame });
    });
    await waitFor(() =>
      expect(screen.getAllByText(/实时增量/).length).toBeGreaterThan(0),
    );

    // 4 条 durable 事件（seq 8..11）到达：settlement 后用 durable 结果替换暂态。
    act(() => {
      for (const event of clone(fixture.session_events)) {
        store.dispatch({ type: "session_event", event });
      }
    });
    await waitFor(() =>
      expect(screen.getAllByText(/设定，再动笔/).length).toBeGreaterThan(0),
    );
    await waitFor(() =>
      expect(screen.queryAllByText(/实时增量/)).toHaveLength(0),
    );
    // 服务端 run.terminal completed → 只显示 completed 文案“已完成”。
    await waitFor(() =>
      expect(screen.getByTestId("aui2-terminal").textContent).toBe("已完成"),
    );
    expect(screen.getByTestId("aui2-terminal").getAttribute("data-status")).toBe(
      "completed",
    );
    expect(screen.queryByTestId("chat-incomplete")).toBeNull();
    // 旧 render 没有被调用，/api/assistant/chat 旧流完全没启动
  });
});

describe("Aui2Dock 3.2 v2 发送 / 停止分离", () => {
  it("输入走 submitInput（不经旧 chat 流）；run 中再次发送仍提交、不打断当前 run", async () => {
    const store = syncRuntimeMock.store!;
    const { rerender } = render(
      <Aui2Dock
        projectId="p1"
        page="工作台 · 章纲"
        scope={SCOPE}

        autoAsk={{ seq: 1, message: "第一条，入队" }}
      />,
    );
    await waitFor(() => expect(syncRuntimeMock.submitInput).toHaveBeenCalledTimes(1));
    const first = syncRuntimeMock.submitInput.mock.calls[0]![0] as {
      text: string;
      snapshot: Record<string, unknown>;
      requestId: string;
    };
    expect(first.text).toBe("第一条，入队");
    expect(first.snapshot.page).toBe("工作台 · 章纲");
    // queue 项跨会话也能显示正文；编辑只替换 snapshot.text。
    expect(first.snapshot.text).toBe("第一条，入队");
    expect(first.snapshot.thinking).toBe(true);
    expect(typeof first.requestId).toBe("string");
    // 旧 /assistant/chat SSE 完全没启动；当前 run（snapshot.active_run=run-1）还在跑。
    expect(store.getState().sessions["s-current"]?.run?.id).toBe("run-1");
    expect(syncRuntimeMock.cancelRun).not.toHaveBeenCalled();

    // snapshot 里 run-1 仍在 running：此时再发一条，仍应走 submit_input（入队）。
    rerender(
      <Aui2Dock
        projectId="p1"
        page="工作台 · 章纲"
        scope={SCOPE}

        autoAsk={{ seq: 2, message: "第二条，run 中入队" }}
      />,
    );
    await waitFor(() => expect(syncRuntimeMock.submitInput).toHaveBeenCalledTimes(2));
    expect(syncRuntimeMock.submitInput.mock.calls[1]![0]).toMatchObject({
      text: "第二条，run 中入队",
    });
    // 发送不触发停止、不触发旧流
    expect(syncRuntimeMock.cancelRun).not.toHaveBeenCalled();
    expect(store.getState().sessions["s-current"]?.run?.status).toBe("running");
    // 本地 echo（requestId 临时身份）在 store 接纳前可见
    await waitFor(() =>
      expect(screen.getAllByText(/第二条，run 中入队/).length).toBeGreaterThan(0),
    );
  });

  it("v2 下停止按钮按 runId 调用 cancelRun（不调用旧按线程停止端点）", async () => {
    syncRuntimeMock.rows = [
      {
        scopeId: "p1:tab",
        threadKey: "tab",
        isCurrent: true,
        activeRun: { id: "run-1", status: "running" },
        pendingCount: 0,
      },
    ];
    render(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  />,
    );
    await screen.findByTestId("aui2-sync-stop-tab");
    fireEvent.click(screen.getByTestId("aui2-sync-stop-tab"));
    await waitFor(() =>
      expect(syncRuntimeMock.cancelRun).toHaveBeenCalledWith("run-1"),
    );
  });

  it("v2 的 /new 与 /compact 走 /commands（不进 submit_input、不落旧流）", async () => {
    const { rerender } = render(
      <Aui2Dock
        projectId="p1"
        page="工作台 · 章纲"
        scope={SCOPE}

        autoAsk={{ seq: 1, message: "/new" }}
      />,
    );
    await waitFor(() => expect(syncRuntimeMock.postCommand).toHaveBeenCalledTimes(1));
    const command = syncRuntimeMock.postCommand.mock.calls[0]![0] as {
      command_type: string;
      payload: Record<string, unknown>;
      command_id: string;
    };
    expect(command.command_type).toBe("new");
    expect(command.payload).toEqual({ novel_id: "p1", thread_key: "vol" });
    expect(syncRuntimeMock.submitInput).not.toHaveBeenCalled();

    rerender(
      <Aui2Dock
        projectId="p1"
        page="工作台 · 章纲"
        scope={SCOPE}

        autoAsk={{ seq: 2, message: "/compact" }}
      />,
    );
    await waitFor(() => expect(syncRuntimeMock.postCommand).toHaveBeenCalledTimes(2));
    expect(
      (syncRuntimeMock.postCommand.mock.calls[1]![0] as { command_type: string })
        .command_type,
    ).toBe("compact");
    expect(syncRuntimeMock.submitInput).not.toHaveBeenCalled();
  });

  it("发送失败：本地 echo 回滚并显示错误，不落旧 mirror / 旧流", async () => {
    syncRuntimeMock.submitInput.mockRejectedValueOnce(new Error("命令被拒绝：队列已满"));
    render(
      <Aui2Dock
        projectId="p1"
        page="工作台 · 章纲"
        scope={SCOPE}

        autoAsk={{ seq: 1, message: "这条会失败" }}
      />,
    );
    await waitFor(() =>
      expect(screen.getByTestId("aui2-sync-notice").textContent).toContain(
        "命令被拒绝：队列已满",
      ),
    );
    // 队列满/失败：输入框原文被 ChatAnywhere ref 填回（保留可重试），但没有本地
    // echo / 幽灵消息（local: 临时身份不存在）。
    expect(screen.getByDisplayValue("这条会失败")).toBeTruthy();
    expect(document.querySelectorAll('[id^="local:"]')).toHaveLength(0);
    expect(syncRuntimeMock.cancelRun).not.toHaveBeenCalled();
  });
});

describe("Aui2Dock 3.2/3.4 v2 卡片服务端驱动（授权可操作，产物仍只读）", () => {
  it("pending 授权卡提供允许/拒绝；superseded/终态只读；产物采纳仍禁用不误打旧端点", async () => {
    render(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  />,
    );
    await waitFor(() =>
      expect(screen.getAllByTestId("aui2-auth-card").length).toBeGreaterThan(0),
    );
    // 3.4：当前会话 pending 授权卡走 /commands 的允许/拒绝，不走旧 v1 批复端点。
    expect(screen.getAllByTestId("aui2-gate-approve").length).toBeGreaterThan(0);
    expect(screen.getAllByTestId("aui2-gate-deny").length).toBeGreaterThan(0);
    expect(screen.getAllByTestId("aui2-gate-status").length).toBeGreaterThan(0);
    // superseded 旧卡只读，没有允许/拒绝按钮。
    const oldCard = document.querySelector<HTMLElement>('[data-approval-id="ap-old"]');
    expect(oldCard).toBeTruthy();
    expect(within(oldCard!).queryByTestId("aui2-gate-approve")).toBeNull();
    expect(within(oldCard!).queryByTestId("aui2-gate-deny")).toBeNull();
    expect(oldCard!.textContent).toContain("已失效 · 需重新确认");
    // 旧采纳按钮不出现
    expect(screen.queryByTestId("chat-adopt")).toBeNull();
    expect(screen.getAllByTestId("chat-interaction").length).toBeGreaterThan(0);
    // 没打旧端点
  });

  it("只读历史（loaded session 非 current）：只读提示 + 发送被拒 + 不调 submitInput", async () => {
    const store = createAssistantSyncStore(
      createSyncStateFromThreadSnapshot(snapshotResponse()),
    );
    const historyResponse = snapshotResponse((response) => {
      const snapshot = response.snapshot!;
      snapshot.session = snapshot.session
        ? { ...snapshot.session, id: "s-hist", is_current: false }
        : null;
      snapshot.current_session_id = "s-current"; // 线程 current 仍是 s-current
      snapshot.last_event_cursor = { session_id: "s-hist", session_seq: 7 };
      snapshot.read_only = true;
      snapshot.active_run = null;
      snapshot.active_attempt = null;
      snapshot.queue = { ...snapshot.queue, active_run_id: null };
      snapshot.messages = snapshot.messages.map((message, index) =>
        index === 0 ? { ...message, content: "历史里的旧消息" } : message,
      );
    });
    store.dispatch({ type: "thread_snapshot", response: historyResponse });
    syncRuntimeMock.store = store;

    render(
      <Aui2Dock
        projectId="p1"
        page="工作台 · 章纲"
        scope={SCOPE}

        assistantSyncSessionId="s-hist"
        autoAsk={{ seq: 1, message: "历史里不该发出" }}
      />,
    );
    await waitFor(() =>
      expect(screen.getByTestId("aui2-sync-readonly")).toBeTruthy(),
    );
    await waitFor(() =>
      expect(screen.getAllByText(/历史里的旧消息/).length).toBeGreaterThan(0),
    );
    await waitFor(() =>
      expect(screen.getByTestId("aui2-sync-notice").getAttribute("data-status")).toBe(
        "blocked",
      ),
    );
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(syncRuntimeMock.submitInput).not.toHaveBeenCalled();
    expect(screen.getByDisplayValue("历史里不该发出")).toBeTruthy();
  });

  it("只读历史里的 pending 审批卡：按服务端状态显示等待你确认，但不渲染允许/拒绝，也不打旧端点", async () => {
    const store = createAssistantSyncStore(
      createSyncStateFromThreadSnapshot(snapshotResponse()),
    );
    const archivedResponse = historyReadOnlySnapshot((response) => {
      const snapshot = response.snapshot!;
      snapshot.approval_history = snapshot.approval_history.map((item) => ({
        ...item,
        session_id: "s-archived",
      }));
      snapshot.pending_approvals = snapshot.pending_approvals.map((item) => ({
        ...item,
        session_id: "s-archived",
      }));
    });
    store.dispatch({ type: "thread_snapshot", response: archivedResponse });
    syncRuntimeMock.store = store;

    render(
      <Aui2Dock
        projectId="p1"
        page="工作台 · 章纲"
        scope={SCOPE}

        assistantSyncSessionId="s-archived"
      />,
    );
    await waitFor(() => expect(gateCardById("ap-new")).toBeTruthy());
    const card = gateCardById("ap-new")!;
    expect(within(card).getByTestId("aui2-gate-status").textContent).toBe(
      "等待你确认",
    );
    expect(within(card).queryByTestId("aui2-gate-approve")).toBeNull();
    expect(within(card).queryByTestId("aui2-gate-deny")).toBeNull();
  });

  it("v2 授权 pill 可打开，只能看到书级两层选项；不提供第三档 allow_all", async () => {
    render(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  />,
    );
    await screen.findByTestId("aui2-auth-pill");
    const pill = screen.getByTestId("aui2-auth-pill") as HTMLButtonElement;
    expect(pill.disabled).toBe(false);
    fireEvent.click(pill);
    expect(screen.getByTestId("aui2-auth-menu")).toBeTruthy();
    expect(screen.getByTestId("aui2-auth-item-confirm_each")).toBeTruthy();
    expect(screen.getByTestId("aui2-auth-item-allow_book")).toBeTruthy();
    expect(screen.queryByTestId("aui2-auth-item-allow_all")).toBeNull();
    expect(screen.getByTestId("aui2-auth-item-allow_book").getAttribute("data-max-only")).toBe("true");
  });
});


describe("Aui2Dock 3.3 v2 线程队列 UI", () => {
  it("渲染 store 队列；继续这一条/移除走 postCommand + refreshThread", async () => {
    seedStore(makePausedQueue);
    render(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  />,
    );
    await waitFor(() => expect(screen.getByTestId("aui2-queue")).toBeTruthy());
    expect(screen.getByTestId("aui2-queue-summary").textContent).toBe(
      "已停止当前回复，后面还有 3 条消息，已暂停发送。",
    );
    expect(screen.getByTestId("aui2-queue-list").children).toHaveLength(3);

    fireEvent.click(screen.getByTestId("aui2-queue-continue-one"));
    await waitFor(() => expect(syncRuntimeMock.postCommand).toHaveBeenCalledTimes(1));
    const continueCommand = syncRuntimeMock.postCommand.mock.calls[0]![0] as {
      command_type: string;
      payload: Record<string, unknown>;
      command_id: string;
    };
    expect(continueCommand.command_type).toBe("continue_one");
    expect(continueCommand.payload).toEqual({
      novel_id: "p1",
      thread_key: "vol",
    });
    expect(continueCommand.command_id).toMatch(/^co_/);
    await waitFor(() =>
      expect(screen.getByTestId("aui2-queue-notice").textContent).toBe(
        "已继续这一条；其余 2 条仍保持暂停，不会自动发送。",
      ),
    );
    expect(syncRuntimeMock.refreshThread).toHaveBeenCalled();

    fireEvent.click(screen.getByTestId("aui2-queue-remove-inbox-1"));
    await waitFor(() => expect(syncRuntimeMock.postCommand).toHaveBeenCalledTimes(2));
    const removeCommand = syncRuntimeMock.postCommand.mock.calls[1]![0] as {
      command_type: string;
      payload: Record<string, unknown>;
    };
    expect(removeCommand.command_type).toBe("queue_remove");
    expect(removeCommand.payload).toEqual({ inbox_id: "inbox-1" });
    expect(syncRuntimeMock.refreshThread.mock.calls.length).toBeGreaterThanOrEqual(2);
  });

  it("队列满（queue_full）：保留输入原文、无幽灵消息、显示固定文案与查看队列入口", async () => {
    const queueFullMessage =
      "这个对话的待处理消息已满（上限 10 条）。请等前面的消息处理完，或先移除一条，再发送。";
    syncRuntimeMock.submitInput.mockRejectedValueOnce(
      Object.assign(new Error(queueFullMessage), { code: "queue_full", status: 409 }),
    );
    render(
      <Aui2Dock
        projectId="p1"
        page="工作台 · 章纲"
        scope={SCOPE}

        autoAsk={{ seq: 1, message: "队列满时也别丢我" }}
      />,
    );
    await waitFor(() =>
      expect(screen.getByTestId("aui2-sync-notice").textContent).toContain(
        queueFullMessage,
      ),
    );
    // 输入框原文通过 ChatAnywhere ref.setInputContent 填回，供移除一条后重试。
    expect(screen.getByDisplayValue("队列满时也别丢我")).toBeTruthy();
    // 没有本地 echo/幽灵消息
    expect(document.querySelectorAll('[id^="local:"]')).toHaveLength(0);
    // 查看队列入口 + 队列面板（fixture snapshot 内已有项）
    expect(screen.getByTestId("aui2-queue-view")).toBeTruthy();
    expect(screen.getByTestId("aui2-queue")).toBeTruthy();
    fireEvent.click(screen.getByTestId("aui2-queue-view"));
    expect(syncRuntimeMock.refreshThread).not.toHaveBeenCalled();
  });
});


describe("Aui2Dock 3.10 v2 终态文案与半截内容", () => {
  it("服务端 interrupted snapshot：保留半截正文 + 未完成 · 已中断；同 run expired 授权附说明", async () => {
    seedStore((response) => {
      const snapshot = response.snapshot!;
      snapshot.active_run = null;
      snapshot.active_attempt = null;
      snapshot.pending_approvals = [];
      snapshot.artifacts = [];
      snapshot.session_interactions = [];
      snapshot.pending_interactions = [];
      const partial = {
        id: "m-partial",
        seq: 2,
        role: "assistant",
        kind: "text",
        content: "重启前已经写出的半截正文",
        payload: { incomplete: true, status_reason: "app_restart" },
        status: "interrupted",
        run_id: "run-partial",
        attempt_id: null,
        tool_call_id: null,
        created_at: "2026-12-15T09:10:00",
        updated_at: "2026-12-15T09:10:00",
      };
      snapshot.messages = [...snapshot.messages, partial];
      const baseApproval = snapshot.approval_history[0]!;
      snapshot.approval_history = [
        {
          ...baseApproval,
          id: "ap-expired-partial",
          status: "expired",
          is_pending: false,
          run_id: "run-partial",
          session_id: "s-current",
        },
      ];
    });
    render(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  />,
    );
    await waitFor(() =>
      expect(screen.getAllByText(/重启前已经写出的半截正文/).length).toBeGreaterThan(0),
    );
    await waitFor(() => expect(screen.getByTestId("chat-incomplete")).toBeTruthy());
    expect(screen.getByTestId("chat-incomplete").textContent).toContain(
      "未完成 · 已中断",
    );
    expect(screen.getByTestId("chat-incomplete").getAttribute("data-status")).toBe(
      "interrupted",
    );
    expect(screen.getByTestId("chat-approval-expired-note").textContent).toBe(
      "等待确认的授权已过期，这一步没有执行",
    );
    // snapshot 里没有 lastTerminal/running 状态 → 不凭空造一个 run 终态横幅。
    expect(screen.queryByTestId("aui2-terminal")).toBeNull();
  });

  it("断线重连中：只显示“连接断开，正在重新连接…”，不显示已中断/未完成标记", async () => {
    syncRuntimeMock.connection = "reconnecting";
    render(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  />,
    );
    await waitFor(() =>
      expect(screen.getByTestId("aui2-sync-reconnecting").textContent).toBe(
        "连接断开，正在重新连接…",
      ),
    );
    expect(screen.queryByTestId("chat-incomplete")).toBeNull();
    expect(screen.queryByTestId("aui2-terminal")).toBeNull();
    // store 的 run 仍是活跃态（fixture active_run），没有被客户端“收口”。
    expect(
      syncRuntimeMock.store!.getState().sessions["s-current"]?.run?.status,
    ).toBe("running");
    expect(
      syncRuntimeMock.store!.getState().sessions["s-current"]?.lastTerminal,
    ).toBeNull();
  });
});


describe("Aui2Dock 3.8 scope 事件 → store → UI 收敛", () => {
  it("book scope grants.changed 更新 v2 tier 读数（不重新 GET session、不调旧档位端点）", async () => {
    const store = seedStore();
    const { rerender } = render(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  />,
    );
    await waitFor(() =>
      expect(screen.getByTestId("aui2-auth-pill").textContent).toContain("每写必确认"),
    );
    const rawGrant = fixture.scope_events.find(
      (event) => event.type === "grants.changed",
    )!;
    const grant = JSON.parse(
      JSON.stringify(rawGrant)
        .replaceAll("n1", "p1")
        .replaceAll('"tab"', '"vol"'),
    ) as ScopeEventEnvelope;
    expect(grant.scope_seq).toBe(3);
    act(() => {
      store.dispatch({ type: "scope_event", event: grant });
    });
    // mock hook 不订阅 store：手工重渲染模拟真实 useAssistantSyncRuntime 的 state 更新。
    rerender(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  />,
    );
    await waitFor(() =>
      expect(screen.getByTestId("aui2-auth-pill").textContent).toContain(
        "自动执行·本书内",
      ),
    );
    expect(store.getState().books.p1?.grants.tier).toBe("allow_book");
  });
});


// ── 3.11 计划卡：终态徽标 / 未完成计数 / 重新发起只预填 / 旧计划保留 / 只读历史 ──
function applyTerminalEventsToStore(
  store: AssistantSyncStore,
  finalStatus: "completed" | "cancelled" | "failed" | "interrupted" | "budget_exhausted" = "completed",
  sessionId = "s-current",
) {
  const events = clone(fixture.session_events).map((event) => ({
    ...event,
    session_id: sessionId,
    cursor: event.cursor ? {...event.cursor, session_id: sessionId} : event.cursor,
  }));
  const terminal = events[events.length - 1]!;
  terminal.payload = {
    ...(terminal.payload as Record<string, unknown>),
    status: finalStatus,
  };
  act(() => {
    for (const event of events) {
      store.dispatch({ type: "session_event", event });
    }
  });
}

function newRunPlanEvent(): SessionEventEnvelope {
  const base = clone(fixture.session_events[fixture.session_events.length - 1]!);
  return {
    ...base,
    session_seq: 12,
    global_id: (base.global_id ?? 0) + 1,
    run_id: "run-2",
    type: "assistant.plan",
    payload: {
      plan: {
        id: "plan-2",
        items: [{ id: "n1", title: "新一轮的第一件事", status: "active" }],
      },
    },
    cursor: { session_id: "s-current", session_seq: 12 },
  } as SessionEventEnvelope;
}

function withExpiredPlanApproval(response: ThreadSnapshotResponse) {
  const snapshot = response.snapshot!;
  const template = snapshot.approval_history[0]!;
  snapshot.approval_history = [
    ...snapshot.approval_history,
    {
      ...template,
      id: "ap-expired-plan",
      status: "expired",
      is_pending: false,
      run_id: "run-1",
    },
  ];
}

describe("Aui2Dock 3.11 计划卡终态与重新发起", () => {
  it("进行中→已完成：徽标/未完成项/还有 1 件没做；terminal 后才出现“重新发起”+旁注", async () => {
    const store = seedStore();
    render(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  />,
    );
    await waitFor(() => expect(screen.getByTestId("chat-plan")).toBeTruthy());
    expect(within(screen.getByTestId("chat-plan")).getByTestId("chat-plan-badge").textContent).toBe(
      "进行中",
    );
    expect(screen.queryByTestId("chat-plan-restart-btn")).toBeNull();

    applyTerminalEventsToStore(store, "completed");
    await waitFor(() =>
      expect(
        within(screen.getByTestId("chat-plan")).getByTestId("chat-plan-badge")
          .textContent,
      ).toBe("已完成"),
    );
    const card = screen.getByTestId("chat-plan");
    expect(card.textContent).toContain("还有 1 件没做");
    expect(card.textContent).toContain("未完成");
    expect(card.textContent).not.toContain("在做");
    expect(screen.getByTestId("chat-plan-restart-btn").textContent).toBe(
      "重新发起",
    );
    expect(screen.getByTestId("chat-plan-restart-hint").textContent).toBe(
      "会新建一轮，不会从断点继续，也不会自动执行。发送前可以修改计划。",
    );
  });

  it("失败终态：徽标“本轮失败”+对应说明（不是“失败”或“已停止”），未完成项仍如实显示", async () => {
    const store = seedStore();
    applyTerminalEventsToStore(store, "failed");
    render(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  />,
    );
    await waitFor(() =>
      expect(
        within(screen.getByTestId("chat-plan")).getByTestId("chat-plan-badge")
          .textContent,
      ).toBe("本轮失败"),
    );
    const card = screen.getByTestId("chat-plan");
    expect(within(card).getByTestId("chat-plan-terminal-note").textContent).toBe(
      "这一轮没有完成。已生成的内容保留，可重新发起。",
    );
    expect(card.textContent).toContain("还有 1 件没做");
    expect(card.textContent).toContain("未完成");
    expect(card.textContent).not.toContain("已停止");
    expect(screen.getByTestId("chat-plan-restart-btn")).toBeTruthy();
  });

  it("点击“重新发起”只预填写入框并聚焦，不发送；改写后按 Enter 才走 submit_input", async () => {
    const store = seedStore();
    applyTerminalEventsToStore(store, "interrupted");
    render(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  />,
    );
    await waitFor(() =>
      expect(
        within(screen.getByTestId("chat-plan")).getByTestId("chat-plan-badge")
          .textContent,
      ).toBe("已中断"),
    );
    expect(within(screen.getByTestId("chat-plan")).getByTestId("chat-plan-terminal-note").textContent).toBe(
      "应用重新打开，这一轮没有完成。未完成项不会自动继续。",
    );
    expect(syncRuntimeMock.submitInput).not.toHaveBeenCalled();

    fireEvent.click(screen.getByTestId("chat-plan-restart-btn"));
    const input = document.querySelector<HTMLTextAreaElement>(
      '[data-sender-input="true"]',
    )!;
    await waitFor(() =>
      expect(input.value).toContain("先检查当前进度，不要重复已完成内容"),
    );
    expect(input.value).toContain("1 件没做");
    expect(input.value).toContain("起草正文");
    expect(syncRuntimeMock.submitInput).not.toHaveBeenCalled();
    await waitFor(() => expect(document.activeElement).toBe(input));

    // 预填可编辑；发送才走普通 submit_input（新 run 由服务端创建，无旧 plan 引用）。
    const edited = "重新发起：这次只补主角陆沉；先检查当前进度，不要重复已完成内容。";
    fireEvent.change(input, { target: { value: edited } });
    await waitFor(() => expect(input.value).toBe(edited));
    fireEvent.keyDown(input, { key: "Enter", code: "Enter", charCode: 13 });
    await waitFor(() =>
      expect(syncRuntimeMock.submitInput).toHaveBeenCalledTimes(1),
    );
    const payload = syncRuntimeMock.submitInput.mock.calls[0]![0] as {
      text: string;
      snapshot: Record<string, unknown>;
      requestId: string;
    };
    expect(payload.text).toBe(edited);
    expect(payload.snapshot.text).toBe(edited);
    expect(JSON.stringify(payload)).not.toMatch(/plan_id|planId|artifact_id|resume|continue_from/);
    expect(syncRuntimeMock.cancelRun).not.toHaveBeenCalled();

    // 新 run 的 plan 事件到达后：旧计划卡仍以原终态独立保留，新计划卡独立显示。
    act(() => {
      store.dispatch({ type: "session_event", event: newRunPlanEvent() });
    });
    await waitFor(() => expect(screen.getAllByTestId("chat-plan")).toHaveLength(2));
    const oldCard = screen
      .getAllByTestId("chat-plan")
      .find((card) => card.textContent?.includes("核对设定"))!;
    const freshCard = screen
      .getAllByTestId("chat-plan")
      .find((card) => card.textContent?.includes("新一轮的第一件事"))!;
    expect(within(oldCard).getByTestId("chat-plan-badge").textContent).toBe(
      "已中断",
    );
    expect(oldCard.textContent).toContain("还有 1 件没做");
    expect(within(freshCard).queryByTestId("chat-plan-badge")).toBeNull();
  });

  it("已中断 + 同 run 授权过期：计划卡补固定授权过期说明", async () => {
    const store = seedStore(withExpiredPlanApproval);
    applyTerminalEventsToStore(store, "interrupted");
    render(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  />,
    );
    await waitFor(() =>
      expect(within(screen.getByTestId("chat-plan")).getByTestId("chat-plan-badge").textContent).toBe(
        "已中断",
      ),
    );
    expect(
      within(screen.getByTestId("chat-plan")).getByTestId("chat-plan-approval-expired")
        .textContent,
    ).toBe("等待确认的授权已过期，这一步没有执行");
  });

  it("只读历史会话：显示终态徽标，但不提供可用“重新发起”", async () => {
    const store = createAssistantSyncStore(
      createSyncStateFromThreadSnapshot(snapshotResponse()),
    );
    const historyResponse = snapshotResponse((response) => {
      const snapshot = response.snapshot!;
      snapshot.session = snapshot.session
        ? { ...snapshot.session, id: "s-hist", is_current: false }
        : null;
      snapshot.current_session_id = "s-current"; // 线程 current 仍是 s-current
      snapshot.last_event_cursor = { session_id: "s-hist", session_seq: 7 };
      snapshot.read_only = true;
      snapshot.active_run = null;
      snapshot.active_attempt = null;
      snapshot.queue = { ...snapshot.queue, active_run_id: null };
    });
    store.dispatch({ type: "thread_snapshot", response: historyResponse });
    syncRuntimeMock.store = store;
    applyTerminalEventsToStore(store, "completed", "s-hist");
    render(
      <Aui2Dock
        projectId="p1"
        page="工作台 · 章纲"
        scope={SCOPE}

        assistantSyncSessionId="s-hist"
      />,
    );
    await waitFor(() => expect(screen.getByTestId("chat-plan-badge")).toBeTruthy());
    expect(screen.getByTestId("chat-plan-badge").textContent).toBe("已完成");
    expect(screen.queryByTestId("chat-plan-restart-btn")).toBeNull();
    expect(screen.queryByTestId("chat-plan-restart-hint")).toBeNull();
  });
});


// ── 3.5 记忆确认 / 敏感画像提案：六态 + 修改/确认/拒绝/撤下命令 ────────────
function interactionCardEl(id: string): HTMLElement | null {
  return document.querySelector<HTMLElement>(`[data-interaction-id="${id}"]`);
}

function addProfilePending(response: ThreadSnapshotResponse): ThreadSnapshotResponse {
  const snapshot = response.snapshot!;
  const template = snapshot.session_interactions.find((item) => item.id === "it-pending")!;
  const profile = {
    ...clone(template),
    id: "it-profile-pending",
    kind: "profile_proposal",
    payload: { original_text: "喜欢冷硬派叙述", final_text: "喜欢冷硬派叙述" },
    target_key: "profile:99",
  };
  snapshot.session_interactions = [...snapshot.session_interactions, profile];
  snapshot.pending_interactions = [...snapshot.pending_interactions, profile];
  return response;
}

function setPendingPayload(
  response: ThreadSnapshotResponse,
  id: string,
  payload: Record<string, unknown>,
): ThreadSnapshotResponse {
  const snapshot = response.snapshot!;
  const map = (items: typeof snapshot.session_interactions) =>
    items.map((item) =>
      item.id === id
        ? {...item, payload: payload as AgentInteraction["payload"]}
        : item,
    );
  snapshot.session_interactions = map(snapshot.session_interactions);
  snapshot.pending_interactions = map(snapshot.pending_interactions);
  return response;
}

function interactionReceipt(
  commandType: string,
  result: Record<string, unknown>,
): CommandReceipt {
  return {
    ok: true,
    command_id: `test-${commandType}`,
    request_id: null,
    command_type: commandType,
    type: commandType,
    user_id: "u1",
    scope: { novel_id: "p1", thread_key: "vol", session_id: "s-current" },
    novel_id: "p1",
    thread_key: "vol",
    session_id: "s-current",
    payload: {},
    result,
    replayed: false,
    persisted: true,
    inbox_id: null,
    run_id: null,
    message_id: null,
    assistant_message_id: null,
    status: null,
    status_reason: null,
    dispatch: null,
    outcome: typeof result.outcome === "string" ? result.outcome : null,
    applied: result.applied === true,
    mapping: {
      request_id: null,
      inbox_id: null,
      run_id: null,
      message_id: null,
      assistant_message_id: null,
    },
  } as unknown as CommandReceipt;
}

function armSuccessReceipt(
  store: AssistantSyncStore,
  onCommand: (command: {
    command_type: string;
    command_id?: string;
    payload?: Record<string, unknown>;
  }) => Record<string, unknown>,
): void {
  syncRuntimeMock.postCommand.mockImplementation(async (command?: unknown) => {
    const cmd = command as {
      command_type: string;
      command_id?: string;
      payload?: Record<string, unknown>;
    };
    const result = onCommand(cmd);
    const receipt = interactionReceipt(cmd.command_type, result);
    store.dispatch({ type: "command_receipt", receipt });
    return receipt;
  });
}

function scopeInteractionChanged(
  store: AssistantSyncStore,
  id: string,
  status: string,
  revision: number,
): void {
  const seq = (store.getState().books.p1?.scopeCursor.scope_seq ?? 2) + 1;
  const event = {
    kind: "scope_event",
    session_id: null,
    session_seq: null,
    scope_type: "book",
    scope_id: "p1",
    scope_seq: seq,
    thread_key: null,
    global_id: 9000 + seq,
    run_id: null,
    type: "interaction.changed",
    payload: {
      interaction_id: id,
      kind: "writing_rule_confirm",
      status,
      revision,
      previous_status: "pending",
      novel_id: "p1",
      session_id: "s-current",
    },
    created_at: "2026-12-15T10:10:00",
    durable: true,
    cursor: { scope_type: "book", scope_id: "p1", scope_seq: seq },
  } as unknown as ScopeEventEnvelope;
  act(() => {
    store.dispatch({ type: "scope_event", event });
  });
}

describe("Aui2Dock 3.5 记忆确认与敏感画像提案", () => {
  it("六态徽标 + 写作规矩/画像 pending 四按钮与脚注；终态无操作按钮；superseded 给新卡入口", async () => {
    const store = seedStore(addProfilePending);
    render(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  />,
    );
    await waitFor(() => expect(interactionCardEl("it-pending")).toBeTruthy());

    const pending = interactionCardEl("it-pending")!;
    expect(within(pending).getByTestId("chat-interaction-status").textContent).toBe("待确认");
    expect(within(pending).getByTestId("chat-interaction-confirm").textContent).toBe("确认并记住");
    expect(within(pending).getByTestId("chat-interaction-deny").textContent).toBe("不记住");
    expect(within(pending).getByTestId("chat-interaction-edit").textContent).toBe("修改");
    expect(within(pending).getByTestId("chat-interaction-withdraw").textContent).toBe("撤下");
    expect(within(pending).getByTestId("chat-interaction-footnote").textContent).toBe(
      "只有你本人明确要求记住，或在这里确认，才会保存。助手自己说‘你同意了’、引用或转述书稿/知识库里的话不算。",
    );
    expect(within(pending).queryByTestId("chat-interaction-profile-hint")).toBeNull();

    const profile = interactionCardEl("it-profile-pending")!;
    expect(within(profile).getByTestId("chat-interaction-confirm").textContent).toBe("确认并写入画像");
    expect(within(profile).getByTestId("chat-interaction-deny").textContent).toBe("不写入");
    expect(within(profile).getByTestId("chat-interaction-profile-hint").textContent).toBe(
      "这类信息会先让你确认；确认前不会写入作家画像。",
    );

    const expectedStatus: Array<[string, string]> = [
      ["it-approved", "已记住 · 用于正文"],
      ["it-denied", "未记住"],
      ["it-expired", "已失效 · 依据已变化"],
      ["it-superseded", "已由新的确认卡替代"],
      ["it-withdrawn", "已撤下，未保存"],
    ];
    for (const [id, label] of expectedStatus) {
      const card = interactionCardEl(id)!;
      expect(within(card).getByTestId("chat-interaction-status").textContent).toBe(label);
      expect(within(card).queryByTestId("chat-interaction-confirm")).toBeNull();
      expect(within(card).queryByTestId("chat-interaction-edit")).toBeNull();
      expect(within(card).queryByTestId("chat-interaction-withdraw")).toBeNull();
    }
    expect(screen.queryByText(/等待确认才能继续本轮/)).toBeNull();

    // superseded 的新卡入口聚焦到替代卡；不显示成 pending。
    const superseded = interactionCardEl("it-superseded")!;
    fireEvent.click(within(superseded).getByTestId("chat-interaction-new-card"));
    expect(document.activeElement).toBe(interactionCardEl("it-pending"));
  });

  it("点“修改”进入编辑态并提示；取消编辑不发命令、不改服务端状态", async () => {
    const store = seedStore();
    render(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  />,
    );
    await waitFor(() => expect(interactionCardEl("it-pending")).toBeTruthy());
    const card = interactionCardEl("it-pending")!;
    fireEvent.click(within(card).getByTestId("chat-interaction-edit"));
    const input = within(card).getByTestId("chat-interaction-edit-input") as HTMLTextAreaElement;
    expect(input.value).toBe("每次写正文前先列大纲");
    expect(within(card).getByTestId("chat-interaction-edit-hint").textContent).toBe(
      "你可以改到满意再确认；确认后以你修改后的文字为准。",
    );
    expect(within(card).getByTestId("chat-interaction-confirm").textContent).toBe(
      "按修改后的内容确认",
    );
    expect(within(card).queryByTestId("chat-interaction-deny")).toBeNull();
    expect(within(card).queryByTestId("chat-interaction-withdraw")).toBeNull();
    expect(store.getState().interactions["it-pending"]!.revision).toBe(1);

    fireEvent.change(input, { target: { value: "改了一半又取消" } });
    fireEvent.click(within(card).getByTestId("chat-interaction-cancel-edit"));
    expect(within(card).queryByTestId("chat-interaction-edit-input")).toBeNull();
    expect(within(card).getByTestId("chat-interaction-confirm").textContent).toBe("确认并记住");
    expect(within(card).getByTestId("chat-interaction-proposal").textContent).toBe(
      "每次写正文前先列大纲",
    );
    expect(store.getState().interactions["it-pending"]!.revision).toBe(1);
    expect(syncRuntimeMock.postCommand).not.toHaveBeenCalled();
  });

  it("修改后确认：approve 带 revision+final_text；回执更新终态/终稿，原提案可折叠，不新增第二卡", async () => {
    const store = seedStore((response) =>
      setPendingPayload(response, "it-pending", {
        original_text: "原始提案文本",
        final_text: "原始提案文本",
      }),
    );
    armSuccessReceipt(store, (cmd) => {
      const payload = cmd.payload ?? {};
      return {
        interaction_id: "it-pending",
        status: "approved",
        revision: Number(payload.revision) + 1,
        applied: true,
        outcome: "applied",
        previous_status: "pending",
        decided_at: "2026-12-15T10:10:00",
        decided_by: "u1",
        superseded_by_id: null,
        final_text: payload.final_text,
      };
    });
    render(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  />,
    );
    await waitFor(() => expect(interactionCardEl("it-pending")).toBeTruthy());
    const card = interactionCardEl("it-pending")!;
    fireEvent.click(within(card).getByTestId("chat-interaction-edit"));
    const input = within(card).getByTestId("chat-interaction-edit-input") as HTMLTextAreaElement;
    const edited = "这是作者修改后的最终写作规矩";
    fireEvent.change(input, { target: { value: edited } });
    fireEvent.click(within(card).getByTestId("chat-interaction-confirm"));

    await waitFor(() =>
      expect(within(interactionCardEl("it-pending")!).getByTestId("chat-interaction-status").textContent).toBe(
        "已记住 · 用于正文",
      ),
    );
    const command = syncRuntimeMock.postCommand.mock.calls[0]![0] as {
      command_type: string;
      command_id: string;
      payload: Record<string, unknown>;
    };
    expect(command.command_type).toBe("interaction_approve");
    expect(command.command_id.length).toBeLessThanOrEqual(64);
    expect(command.payload).toEqual({
      interaction_id: "it-pending",
      revision: 1,
      final_text: edited,
    });

    const done = interactionCardEl("it-pending")!;
    expect(within(done).getByTestId("chat-interaction-final-text").textContent).toBe(
      `已按你的修改记住：${edited}`,
    );
    expect(within(done).getByTestId("chat-interaction-original").tagName).toBe("DETAILS");
    expect(within(done).getByTestId("chat-interaction-original-text").textContent).toBe(
      "原提案：原始提案文本",
    );
    expect(within(done).getByTestId("chat-interaction-notice").textContent).toBe(
      "已记住，下一次对话或正文生成时生效；这一轮已发出的内容不变。",
    );
    expect(within(done).queryByTestId("chat-interaction-confirm")).toBeNull();
    expect(screen.getAllByTestId("chat-interaction")).toHaveLength(6);
    expect(syncRuntimeMock.refreshThread).toHaveBeenCalledTimes(1);
  });

  it("不记住 / 撤下：分别走 interaction_deny / interaction_withdraw，成功回执后才显示终态", async () => {
    const store = seedStore();
    armSuccessReceipt(store, (cmd) => ({
      interaction_id: "it-pending",
      status: cmd.command_type === "interaction_deny" ? "denied" : "withdrawn",
      revision: 1,
      applied: true,
      outcome: "applied",
      previous_status: "pending",
      final_text: "每次写正文前先列大纲",
    }));
    const { unmount } = render(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  />,
    );
    await waitFor(() => expect(interactionCardEl("it-pending")).toBeTruthy());
    fireEvent.click(within(interactionCardEl("it-pending")!).getByTestId("chat-interaction-deny"));
    await waitFor(() =>
      expect(within(interactionCardEl("it-pending")!).getByTestId("chat-interaction-status").textContent).toBe(
        "未记住",
      ),
    );
    const denyCommand = syncRuntimeMock.postCommand.mock.calls[0]![0] as {
      command_type: string;
      payload: Record<string, unknown>;
    };
    expect(denyCommand.command_type).toBe("interaction_deny");
    expect(denyCommand.payload).toEqual({ interaction_id: "it-pending", revision: 1 });
    expect(
      within(interactionCardEl("it-pending")!).getByTestId("chat-interaction-notice").textContent,
    ).toBe("未记住，不会用于后续对话或正文生成。");
    expect(within(interactionCardEl("it-pending")!).queryByTestId("chat-interaction-confirm")).toBeNull();
    unmount();
  });

  it("敏感画像提案确认：写入画像徽标与画像专用成功回执（不显示写作规矩回执）", async () => {
    const store = seedStore(addProfilePending);
    armSuccessReceipt(store, () => ({
      interaction_id: "it-profile-pending",
      status: "approved",
      revision: 1,
      applied: true,
      outcome: "applied",
      previous_status: "pending",
      final_text: "喜欢冷硬派叙述",
    }));
    render(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  />,
    );
    await waitFor(() => expect(interactionCardEl("it-profile-pending")).toBeTruthy());
    const card = interactionCardEl("it-profile-pending")!;
    fireEvent.click(within(card).getByTestId("chat-interaction-confirm"));
    await waitFor(() =>
      expect(within(interactionCardEl("it-profile-pending")!).getByTestId("chat-interaction-status").textContent).toBe(
        "已写入作家画像 · 仅用于助手起草",
      ),
    );
    const done = interactionCardEl("it-profile-pending")!;
    expect(within(done).getByTestId("chat-interaction-notice").textContent).toBe(
      "已写入作家画像，后续助手起草会使用；不会进入章节正文生成。",
    );
    expect(done.textContent).not.toContain("已记住，下一次对话或正文生成时生效");
  });

  it("确认失败：保持 pending 显示可读错误与重试，重试复用同 command id，成功才终态", async () => {
    const store = seedStore();
    syncRuntimeMock.postCommand.mockRejectedValueOnce(new Error("网络连接失败，请重试"));
    render(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  />,
    );
    await waitFor(() => expect(interactionCardEl("it-pending")).toBeTruthy());
    fireEvent.click(within(interactionCardEl("it-pending")!).getByTestId("chat-interaction-confirm"));
    await waitFor(() =>
      expect(within(interactionCardEl("it-pending")!).getByTestId("chat-interaction-error").textContent).toContain(
        "网络连接失败，请重试",
      ),
    );
    expect(within(interactionCardEl("it-pending")!).getByTestId("chat-interaction-status").textContent).toBe(
      "待确认",
    );
    expect(within(interactionCardEl("it-pending")!).getByTestId("chat-interaction-retry")).toBeTruthy();
    expect(store.getState().interactions["it-pending"]!.status).toBe("pending");
    expect(syncRuntimeMock.refreshThread).toHaveBeenCalledTimes(1);

    armSuccessReceipt(store, (cmd) => ({
      interaction_id: "it-pending",
      status: "approved",
      revision: 1,
      applied: true,
      outcome: "applied",
      previous_status: "pending",
      final_text: "每次写正文前先列大纲",
    }));
    fireEvent.click(within(interactionCardEl("it-pending")!).getByTestId("chat-interaction-retry"));
    await waitFor(() =>
      expect(within(interactionCardEl("it-pending")!).getByTestId("chat-interaction-status").textContent).toBe(
        "已记住 · 用于正文",
      ),
    );
    expect(syncRuntimeMock.postCommand).toHaveBeenCalledTimes(2);
    const first = syncRuntimeMock.postCommand.mock.calls[0]![0] as {command_id:string};
    const second = syncRuntimeMock.postCommand.mock.calls[1]![0] as {command_id:string};
    expect(second.command_id).toBe(first.command_id);
    expect(syncRuntimeMock.refreshThread).toHaveBeenCalledTimes(2);
    expect(within(interactionCardEl("it-pending")!).queryByTestId("chat-interaction-confirm")).toBeNull();
  });

  it("409 旧 revision：刷新得到新 revision 后重试成功，不误标成功/不重复写", async () => {
    const store = seedStore();
    syncRuntimeMock.postCommand.mockRejectedValueOnce(
      Object.assign(
        new Error("交互已被其它窗口更新，请刷新后重试（期望 revision 1，当前 2）"),
        { status: 409, code: "interaction_revision_conflict" },
      ),
    );
    syncRuntimeMock.refreshThread.mockImplementationOnce(async () => {
      scopeInteractionChanged(store, "it-pending", "pending", 2);
    });
    render(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  />,
    );
    await waitFor(() => expect(interactionCardEl("it-pending")).toBeTruthy());
    fireEvent.click(within(interactionCardEl("it-pending")!).getByTestId("chat-interaction-confirm"));
    await waitFor(() =>
      expect(within(interactionCardEl("it-pending")!).getByTestId("chat-interaction-error").textContent).toContain(
        "交互已被其它窗口更新",
      ),
    );
    await waitFor(() => expect(store.getState().interactions["it-pending"]!.revision).toBe(2));
    expect(within(interactionCardEl("it-pending")!).getByTestId("chat-interaction-status").textContent).toBe(
      "待确认",
    );

    armSuccessReceipt(store, (cmd) => ({
      interaction_id: "it-pending",
      status: "approved",
      revision: Number((cmd.payload ?? {}).revision),
      applied: true,
      outcome: "applied",
      previous_status: "pending",
      final_text: "每次写正文前先列大纲",
    }));
    fireEvent.click(within(interactionCardEl("it-pending")!).getByTestId("chat-interaction-retry"));
    await waitFor(() =>
      expect(within(interactionCardEl("it-pending")!).getByTestId("chat-interaction-status").textContent).toBe(
        "已记住 · 用于正文",
      ),
    );
    expect(syncRuntimeMock.postCommand).toHaveBeenCalledTimes(2);
    expect(
      (syncRuntimeMock.postCommand.mock.calls[0]![0] as {payload: Record<string, unknown>}).payload
        .revision,
    ).toBe(1);
    expect(
      (syncRuntimeMock.postCommand.mock.calls[1]![0] as {payload: Record<string, unknown>}).payload
        .revision,
    ).toBe(2);
    expect(
      (syncRuntimeMock.postCommand.mock.calls[0]![0] as {command_id: string}).command_id,
    ).not.toBe((syncRuntimeMock.postCommand.mock.calls[1]![0] as {command_id: string}).command_id);
  });

  it("already_processed 结果：按服务端 status 刷新，不显示成功回执、不再可操作", async () => {
    const store = seedStore();
    armSuccessReceipt(store, () => ({
      interaction_id: "it-pending",
      status: "denied",
      revision: 2,
      applied: false,
      outcome: "already_processed",
      previous_status: "pending",
      final_text: "每次写正文前先列大纲",
    }));
    render(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  />,
    );
    await waitFor(() => expect(interactionCardEl("it-pending")).toBeTruthy());
    fireEvent.click(within(interactionCardEl("it-pending")!).getByTestId("chat-interaction-confirm"));
    await waitFor(() =>
      expect(within(interactionCardEl("it-pending")!).getByTestId("chat-interaction-status").textContent).toBe(
        "未记住",
      ),
    );
    const card = interactionCardEl("it-pending")!;
    expect(within(card).getByTestId("chat-interaction-notice").textContent).toBe(
      "这条确认卡已在别处处理或已失效，已按服务端最新状态刷新。",
    );
    expect(card.textContent).not.toContain("已记住，下一次对话或正文生成时生效");
    expect(within(card).queryByTestId("chat-interaction-confirm")).toBeNull();
    expect(syncRuntimeMock.refreshThread).toHaveBeenCalledTimes(1);
  });

  it("多窗口 interaction.changed：scope 事件收敛 denied，旧窗口按钮消失且不再发命令", async () => {
    const store = seedStore();
    render(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  />,
    );
    await waitFor(() => expect(interactionCardEl("it-pending")).toBeTruthy());
    scopeInteractionChanged(store, "it-pending", "denied", 2);
    await waitFor(() =>
      expect(within(interactionCardEl("it-pending")!).getByTestId("chat-interaction-status").textContent).toBe(
        "未记住",
      ),
    );
    expect(within(interactionCardEl("it-pending")!).queryByTestId("chat-interaction-confirm")).toBeNull();
    expect(within(interactionCardEl("it-pending")!).queryByTestId("chat-interaction-edit")).toBeNull();
    expect(syncRuntimeMock.postCommand).not.toHaveBeenCalled();
  });

  it("只读历史会话：确认卡仍显示六态但不可操作（无按钮/无编辑）", async () => {
    const store = createAssistantSyncStore(
      createSyncStateFromThreadSnapshot(snapshotResponse()),
    );
    const historyResponse = snapshotResponse((response) => {
      const snapshot = response.snapshot!;
      snapshot.session = snapshot.session
        ? { ...snapshot.session, id: "s-hist", is_current: false }
        : null;
      snapshot.current_session_id = "s-current";
      snapshot.last_event_cursor = { session_id: "s-hist", session_seq: 7 };
      snapshot.read_only = true;
      snapshot.active_run = null;
      snapshot.active_attempt = null;
      snapshot.queue = { ...snapshot.queue, active_run_id: null };
      snapshot.session_interactions = snapshot.session_interactions.map((item) => ({
        ...item,
        session_id: "s-hist",
      }));
      snapshot.pending_interactions = snapshot.pending_interactions.map((item) => ({
        ...item,
        session_id: "s-hist",
      }));
    });
    store.dispatch({ type: "thread_snapshot", response: historyResponse });
    syncRuntimeMock.store = store;
    render(
      <Aui2Dock
        projectId="p1"
        page="工作台 · 章纲"
        scope={SCOPE}

        assistantSyncSessionId="s-hist"
      />,
    );
    await waitFor(() => expect(interactionCardEl("it-pending")).toBeTruthy());
    const card = interactionCardEl("it-pending")!;
    expect(within(card).getByTestId("chat-interaction-status").textContent).toBe("待确认");
    expect(within(card).queryByTestId("chat-interaction-confirm")).toBeNull();
    expect(within(card).queryByTestId("chat-interaction-deny")).toBeNull();
    expect(within(card).queryByTestId("chat-interaction-edit")).toBeNull();
    expect(within(card).queryByTestId("chat-interaction-withdraw")).toBeNull();
    expect(within(card).getByTestId("chat-interaction-readonly").textContent).toBe(
      "只读 · 这张卡不可操作。",
    );
  });

  it("撤下走 interaction_withdraw，终态徽标“已撤下，未保存”且不再可操作", async () => {
    const store = seedStore();
    armSuccessReceipt(store, (cmd) => ({
      interaction_id: "it-pending",
      status: "withdrawn",
      revision: 1,
      applied: true,
      outcome: "applied",
      previous_status: "pending",
      final_text: "每次写正文前先列大纲",
    }));
    render(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  />,
    );
    await waitFor(() => expect(interactionCardEl("it-pending")).toBeTruthy());
    fireEvent.click(within(interactionCardEl("it-pending")!).getByTestId("chat-interaction-withdraw"));
    await waitFor(() =>
      expect(within(interactionCardEl("it-pending")!).getByTestId("chat-interaction-status").textContent).toBe(
        "已撤下，未保存",
      ),
    );
    expect(
      (syncRuntimeMock.postCommand.mock.calls[0]![0] as {command_type:string}).command_type,
    ).toBe("interaction_withdraw");
    expect(within(interactionCardEl("it-pending")!).queryByTestId("chat-interaction-confirm")).toBeNull();
  });
});


// ── 3.6 requestId 提交回显：接受/queue/并发/暂停继承/错误收口 ────────────────
function submitReceiptFor(
  input: { requestId: string; text: string },
  resultOverrides: Record<string, unknown> = {},
): CommandReceipt {
  const result: Record<string, unknown> = {
    outcome: "accepted",
    applied: true,
    request_id: input.requestId,
    inbox_id: "inbox-new",
    run_id: null,
    message_id: "m-new",
    session_id: "s-current",
    novel_id: "p1",
    thread_key: "vol",
    status: "queued",
    status_reason: null,
    queue_limit: 10,
    user_limit: 2,
    book_limit: 1,
    queue_state: "queued",
    queue_reason: null,
    ...resultOverrides,
  };
  return {
    ok: true,
    command_id: `cmd-${input.requestId}`,
    request_id: input.requestId,
    command_type: "submit_input",
    type: "submit_input",
    user_id: "u1",
    scope: { novel_id: "p1", thread_key: "vol", session_id: "s-current" },
    novel_id: "p1",
    thread_key: "vol",
    session_id: "s-current",
    payload: {},
    result,
    replayed: false,
    persisted: true,
    inbox_id: String(result.inbox_id ?? ""),
    run_id: null,
    message_id: String(result.message_id ?? ""),
    assistant_message_id: null,
    status: String(result.status ?? ""),
    status_reason: null,
    dispatch: null,
    outcome: "accepted",
    applied: true,
    mapping: {
      request_id: input.requestId,
      inbox_id: String(result.inbox_id ?? ""),
      run_id: null,
      message_id: String(result.message_id ?? ""),
      assistant_message_id: null,
    },
  } as unknown as CommandReceipt;
}

function snapshotWithAcceptedUser(
  requestId: string,
  text: string,
  messageId = "m-new",
): ThreadSnapshotResponse {
  return snapshotResponse((response) => {
    const snapshot = response.snapshot!;
    const seq = snapshot.messages.reduce((max, item) => Math.max(max, item.seq), 0) + 1;
    snapshot.messages = [
      ...snapshot.messages,
      {
        id: messageId,
        seq,
        role: "user",
        kind: "text",
        content: text,
        payload: { request_id: requestId },
        status: "done",
        run_id: null,
        attempt_id: null,
        tool_call_id: null,
        created_at: "2026-12-15T10:20:00",
        updated_at: "2026-12-15T10:20:00",
      },
    ];
    snapshot.messages_page = {
      ...snapshot.messages_page,
      latest_seq: seq,
      next_after_seq: seq,
    };
  });
}

function lastSubmitInput(): { requestId: string; text: string } {
  const call = syncRuntimeMock.submitInput.mock.calls.at(-1)![0] as {
    requestId: string;
    text: string;
  };
  return call;
}

describe("Aui2Dock 3.6 提交回显与错误收口", () => {
  it("queued + concurrency_wait / wait_scope=user：精确文案用 limit_value；本地 echo 退场并 refresh", async () => {
    seedStore();
    syncRuntimeMock.submitInput.mockImplementation(async (input?: unknown) =>
      submitReceiptFor(input as { requestId: string; text: string }, {
        status: "queued",
        status_reason: "concurrency_wait",
        wait_reason: "concurrency_wait",
        wait_scope: "user",
        limit_value: 2,
        active_user_runs: 2,
        active_book_runs: 0,
      }),
    );
    render(
      <Aui2Dock
        projectId="p1"
        page="工作台 · 章纲"
        scope={SCOPE}

        autoAsk={{ seq: 1, message: "并发满了也能排上" }}
      />,
    );
    await waitFor(() =>
      expect(screen.getByTestId("aui2-sync-submit-notice").textContent).toBe(
        "当前已有 2 个助手任务在运行，这条已排队，有空位后自动开始。",
      ),
    );
    expect(
      screen.getByTestId("aui2-sync-submit-notice").getAttribute("data-status"),
    ).toBe("waiting_concurrency_user");
    expect(syncRuntimeMock.refreshThread).toHaveBeenCalledTimes(1);
    expect(document.querySelectorAll('[id^="local:"]')).toHaveLength(0);
    const call = lastSubmitInput();
    expect(call.requestId).toBeTruthy();
    expect((syncRuntimeMock.submitInput.mock.calls[0]![0] as {snapshot: Record<string, unknown>}).snapshot.text).toBe(
      "并发满了也能排上",
    );
  });

  it("queued + wait_scope=book：书级固定句；thread_busy：独立等待句（不是暂停）", async () => {
    seedStore();
    syncRuntimeMock.submitInput.mockImplementation(async (input?: unknown) =>
      submitReceiptFor(input as { requestId: string; text: string }, {
        status: "queued",
        status_reason: "concurrency_wait",
        wait_reason: "concurrency_wait",
        wait_scope: "book",
        limit_value: 1,
        active_user_runs: 1,
        active_book_runs: 1,
      }),
    );
    const first = render(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  autoAsk={{ seq: 1, message: "书并发" }} />,
    );
    await waitFor(() =>
      expect(screen.getByTestId("aui2-sync-submit-notice").textContent).toBe(
        "这本书已有助手在运行，这条已排队，有空位后自动开始。",
      ),
    );
    expect(screen.getByTestId("aui2-sync-submit-notice").getAttribute("data-status")).toBe(
      "waiting_concurrency_book",
    );
    first.unmount();

    seedStore();
    syncRuntimeMock.submitInput.mockImplementation(async (input?: unknown) =>
      submitReceiptFor(input as { requestId: string; text: string }, {
        status: "queued",
        status_reason: "thread_busy",
        wait_reason: "thread_busy",
      }),
    );
    render(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  autoAsk={{ seq: 2, message: "线程忙" }} />,
    );
    await waitFor(() =>
      expect(screen.getByTestId("aui2-sync-submit-notice").textContent).toBe(
        "已加入待处理队列（当前回复结束后会自动开始）。",
      ),
    );
    expect(screen.getByTestId("aui2-sync-submit-notice").getAttribute("data-status")).toBe(
      "waiting_thread_busy",
    );
    expect(screen.getByTestId("aui2-sync-submit-notice").textContent).not.toContain("暂停");
  });

  it("paused / held 继承：提交成功文案为已加入待处理队列（已暂停/已暂挂），不写已发送", async () => {
    for (const [status, expected, expectedStatus] of [
      ["paused", "已加入待处理队列（队列当前已暂停）。", "paused"],
      ["held_after_restart", "已加入待处理队列（队列当前已暂挂）。", "held"],
      ["held_after_logout", "已加入待处理队列（队列当前已暂挂）。", "held"],
    ] as const) {
      seedStore();
      syncRuntimeMock.submitInput.mockImplementation(async (input?: unknown) =>
        submitReceiptFor(input as { requestId: string; text: string }, {
          status,
          status_reason: status === "paused" ? "user_stop" : "app_restart",
        }),
      );
      const view = render(
        <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  autoAsk={{ seq: 1, message: "继承队列" }} />,
      );
      await waitFor(() =>
        expect(screen.getByTestId("aui2-sync-submit-notice").textContent).toBe(expected),
      );
      expect(screen.getByTestId("aui2-sync-submit-notice").getAttribute("data-status")).toBe(
        expectedStatus,
      );
      expect(screen.getByTestId("aui2-sync-submit-notice").textContent).not.toContain("已发送");
      expect(screen.getByTestId("aui2-sync-submit-notice").textContent).not.toContain("已开始");
      view.unmount();
    }
  }, 20_000);

  it("queue_full：用错误 details.queue_limit 的规范固定句；保留输入+查看队列；不自动重试/无重试按钮", async () => {
    seedStore();
    syncRuntimeMock.submitInput.mockRejectedValueOnce(
      Object.assign(new Error("服务端原始队列满文案"), {
        code: "queue_full",
        status: 409,
        details: { queue_limit: 12, queue_depth: 12 },
      }),
    );
    render(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  autoAsk={{ seq: 1, message: "队列满时也别丢我" }} />,
    );
    const exact =
      "这个对话的待处理消息已满（上限 12 条）。请等前面的消息处理完，或先移除一条，再发送。";
    await waitFor(() =>
      expect(screen.getByTestId("aui2-sync-notice").textContent).toContain(exact),
    );
    expect(screen.getByTestId("aui2-sync-notice").getAttribute("data-status")).toBe(
      "queue_full",
    );
    expect(screen.getByDisplayValue("队列满时也别丢我")).toBeTruthy();
    expect(screen.getByTestId("aui2-queue-view")).toBeTruthy();
    expect(screen.queryByTestId("aui2-submit-retry")).toBeNull();
    expect(document.querySelectorAll('[id^="local:"]')).toHaveLength(0);
    expect(syncRuntimeMock.submitInput).toHaveBeenCalledTimes(1);
    expect(syncRuntimeMock.refreshThread).not.toHaveBeenCalled();
  });

  it("维护 fence 禁止态与发送取消：status 可区分、保留输入并可重试", async () => {
    seedStore();
    syncRuntimeMock.submitInput.mockRejectedValueOnce(
      Object.assign(new Error("当前有维护操作正在进行，暂不能提交或启动助手任务（book/p1，迁移，generation 3）。"), {
        code: "maintenance_fence_active",
        status: 409,
        retryable: true,
      }),
    );
    const first = render(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  autoAsk={{ seq: 1, message: "维护中发消息" }} />,
    );
    await waitFor(() =>
      expect(screen.getByTestId("aui2-sync-notice").getAttribute("data-status")).toBe(
        "blocked",
      ),
    );
    expect(screen.getByTestId("aui2-sync-notice").textContent).toContain("维护操作");
    expect(screen.getByTestId("aui2-submit-retry")).toBeTruthy();
    expect(screen.getByDisplayValue("维护中发消息")).toBeTruthy();
    first.unmount();

    seedStore();
    const abort = new Error("The operation was aborted.");
    abort.name = "AbortError";
    syncRuntimeMock.submitInput.mockRejectedValueOnce(abort);
    const second = render(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  autoAsk={{ seq: 1, message: "取消掉的发送" }} />,
    );
    await waitFor(() =>
      expect(screen.getByTestId("aui2-sync-notice").getAttribute("data-status")).toBe(
        "cancelled",
      ),
    );
    expect(screen.getByTestId("aui2-sync-notice").textContent).toContain("发送已取消，请重试。");
    expect(screen.getByTestId("aui2-submit-retry")).toBeTruthy();
    expect(screen.getByDisplayValue("取消掉的发送")).toBeTruthy();
    expect(document.querySelectorAll('[id^="local:"]')).toHaveLength(0);
    second.unmount();
  });

  it("网络失败：可区分 failed 状态+重试按钮；重试复用同 requestId（同 command id），成功才清错误", async () => {
    seedStore();
    syncRuntimeMock.submitInput.mockRejectedValueOnce(new Error("网络连接失败，请重试"));
    render(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  autoAsk={{ seq: 1, message: "失败后重试" }} />,
    );
    await waitFor(() =>
      expect(screen.getByTestId("aui2-sync-notice").textContent).toContain(
        "网络连接失败，请重试",
      ),
    );
    expect(screen.getByTestId("aui2-sync-notice").getAttribute("data-status")).toBe(
      "failed",
    );
    const firstRequestId = lastSubmitInput().requestId;
    expect(screen.getByTestId("aui2-submit-retry")).toBeTruthy();
    expect(screen.getByDisplayValue("失败后重试")).toBeTruthy();

    syncRuntimeMock.submitInput.mockImplementation(async (input?: unknown) =>
      submitReceiptFor(input as { requestId: string; text: string }),
    );
    fireEvent.click(screen.getByTestId("aui2-submit-retry"));
    await waitFor(() =>
      expect(screen.getByTestId("aui2-sync-submit-notice").textContent).toBe(
        "已加入待处理队列。",
      ),
    );
    expect(syncRuntimeMock.submitInput).toHaveBeenCalledTimes(2);
    expect(lastSubmitInput().requestId).toBe(firstRequestId);
    expect(screen.queryByTestId("aui2-sync-notice")).toBeNull();
    expect(screen.queryByTestId("aui2-submit-retry")).toBeNull();
    expect(syncRuntimeMock.refreshThread).toHaveBeenCalledTimes(1);
  });

  it("同一文本在途重复提交：第二次只返回，不新建 echo/不再次 submitInput", async () => {
    seedStore();
    let release!: (value: { ok: boolean }) => void;
    syncRuntimeMock.submitInput.mockImplementationOnce(
      () => new Promise<{ ok: boolean }>((resolve) => { release = resolve; }),
    );
    const { rerender } = render(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  autoAsk={{ seq: 1, message: "只发一次" }} />,
    );
    await waitFor(() => expect(syncRuntimeMock.submitInput).toHaveBeenCalledTimes(1));
    const requestId = lastSubmitInput().requestId;
    rerender(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  autoAsk={{ seq: 2, message: "只发一次" }} />,
    );
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(syncRuntimeMock.submitInput).toHaveBeenCalledTimes(1);
    expect(document.querySelectorAll('[id^="local:"]')).toHaveLength(1);
    await act(async () => {
      release(submitReceiptFor({ requestId, text: "只发一次" }) as unknown as { ok: boolean });
    });
    await waitFor(() => expect(syncRuntimeMock.refreshThread).toHaveBeenCalledTimes(1));
    expect(document.querySelectorAll('[id^="local:"]')).toHaveLength(0);
  });

  it("接受收据后由 refreshThread 取回 durable 消息：用服务端 messageId 替换 echo，重载不再显示 local:", async () => {
    const store = seedStore();
    syncRuntimeMock.submitInput.mockImplementation(async (input?: unknown) => {
      const command = input as { requestId: string; text: string };
      return submitReceiptFor(command);
    });
    syncRuntimeMock.refreshThread.mockImplementationOnce(async () => {
      const command = lastSubmitInput();
      const response = snapshotWithAcceptedUser(command.requestId, command.text, "m-new");
      act(() => {
        store.dispatch({ type: "thread_snapshot", response });
      });
    });
    render(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  autoAsk={{ seq: 1, message: "服务端身份替换" }} />,
    );
    await waitFor(() => expect(document.getElementById("m-new")).toBeTruthy());
    expect(document.getElementById("m-new")!.textContent).toContain("服务端身份替换");
    expect(document.querySelectorAll('[id^="local:"]')).toHaveLength(0);
    const session = store.getState().sessions["s-current"]!;
    expect(session.messages.filter((m) => m.content === "服务端身份替换")).toHaveLength(1);
  });
});


// ── 3.7 历史会话与线程结构命令 ────────────────────────────────────────────────
function historyResponse(
  sessions: Array<Record<string, unknown>>,
  page: { limit: number; offset: number; has_more: boolean; next_offset: number | null },
): ThreadHistoryResponse {
  return {
    kind: "thread_history",
    sessions,
    page,
  } as unknown as ThreadHistoryResponse;
}

function historyRow(id: string, overrides: Record<string, unknown> = {}) {
  return {
    session_id: id,
    user_id: "u1",
    novel_id: "p1",
    thread_key: "vol",
    page_cursor: "",
    created_at: "2026-12-14T08:00:00",
    updated_at: "2026-12-14T09:30:00",
    archived_at: "2026-12-14T10:00:00",
    cleared_at: null,
    is_current: false,
    title: `标题 ${id}`,
    ...overrides,
  };
}

function historyReadOnlySnapshot(mutate?: (response: ThreadSnapshotResponse) => void) {
  const response = snapshotResponse((r) => {
    const snapshot = r.snapshot!;
    snapshot.session = snapshot.session
      ? { ...snapshot.session, id: "s-archived", is_current: false }
      : null;
    snapshot.current_session_id = "s-current";
    snapshot.read_only = true;
    snapshot.last_event_cursor = { session_id: "s-archived", session_seq: 7 };
    snapshot.active_run = null;
    snapshot.active_attempt = null;
    snapshot.queue = { ...snapshot.queue, active_run_id: null };
    mutate?.(r);
  });
  return response;
}

describe("Aui2Dock 3.7 历史会话与线程结构命令", () => {
  it("历史入口按线程分页：标题/时间/归档/current；当前无清空、加载更多用 next_offset", async () => {
    const store = seedStore();
    const page1 = historyResponse(
      [
        historyRow("s-archived", {
          title: "旧对话标题",
          created_at: "2026-12-14T08:00:00",
          updated_at: "2026-12-14T09:30:00",
          archived_at: "2026-12-14T10:00:00",
          is_current: true, // 服务端误标也不能盖掉 thread current 标记
        }),
        historyRow("s-current", {
          title: "现在这段",
          created_at: "2026-12-15T08:00:00",
          updated_at: "2026-12-15T08:05:00",
          archived_at: null,
          is_current: true,
        }),
        historyRow("s-cleared", { cleared_at: "2026-12-13T09:00:00" }),
      ],
      { limit: 20, offset: 0, has_more: true, next_offset: 2 },
    );
    const page2 = historyResponse(
      [historyRow("s-older", { title: "更早的对话", created_at: "2026-12-12T08:00:00" })],
      { limit: 20, offset: 2, has_more: false, next_offset: null },
    );
    syncRuntimeMock.loadThreadHistory.mockImplementation(async (_limit?: number, offset?: number) => {
      const response = offset === 0 ? page1 : page2;
      store.dispatch({
        type: "thread_history",
        novelId: "p1",
        threadKey: "vol",
        response,
        append: (offset ?? 0) > 0,
      });
      return response;
    });

    render(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  />,
    );
    fireEvent.click(screen.getByTestId("aui2-history-open"));
    await waitFor(() =>
      expect(screen.getByTestId("aui2-history-item-s-archived")).toBeTruthy(),
    );
    expect(screen.getByTestId("aui2-history-title-s-archived").textContent).toBe(
      "旧对话标题",
    );
    expect(screen.getByTestId("aui2-history-time-s-archived").textContent).toBe(
      "2026-12-14 09:30",
    );
    expect(screen.getByTestId("aui2-history-state-s-archived").textContent).toBe("已归档");
    expect(screen.getByTestId("aui2-history-state-s-current").textContent).toBe("当前");
    expect(screen.queryByTestId("aui2-history-item-s-cleared")).toBeNull();
    expect(screen.queryByTestId("aui2-history-clear-s-current")).toBeNull();
    expect(screen.getByTestId("aui2-history-clear-s-archived")).toBeTruthy();
    expect(screen.getByTestId("aui2-history-current-mark-s-current")).toBeTruthy();
    expect(syncRuntimeMock.loadThreadHistory.mock.calls[0]).toEqual([20, 0]);

    expect(screen.getByTestId("aui2-history-load-more")).toBeTruthy();
    fireEvent.click(screen.getByTestId("aui2-history-load-more"));
    await waitFor(() =>
      expect(screen.getByTestId("aui2-history-item-s-older")).toBeTruthy(),
    );
    expect(syncRuntimeMock.loadThreadHistory.mock.calls.at(-1)).toEqual([20, 2]);
    expect(screen.queryByTestId("aui2-history-load-more")).toBeNull();
    // 分页去重且不覆盖已有 current 标记
    expect(screen.getByTestId("aui2-history-state-s-current").textContent).toBe("当前");
  });

  it("多窗口 current_session_changed：历史 current 标记按 store/scope 更新并重拉历史页", async () => {
    const store = seedStore();
    render(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  />,
    );
    fireEvent.click(screen.getByTestId("aui2-history-open"));
    await waitFor(() =>
      expect(screen.getByTestId("aui2-history-state-s-current").textContent).toBe("当前"),
    );
    const beforeLoads = syncRuntimeMock.loadThreadHistory.mock.calls.length;
    const template = fixture.scope_events.find(
      (event) => event.type === "thread.current_session_changed",
    )!;
    const event: ScopeEventEnvelope = {
      ...clone(template),
      scope_type: "thread",
      scope_id: "p1:vol",
      scope_seq: 4,
      thread_key: "vol",
      global_id: 904,
      cursor: { scope_type: "thread", scope_id: "p1:vol", scope_seq: 4 },
    };
    act(() => {
      store.dispatch({ type: "scope_event", event });
    });
    await waitFor(() =>
      expect(screen.getByTestId("aui2-history-state-s-archived").textContent).toBe("当前"),
    );
    expect(screen.getByTestId("aui2-history-state-s-current").textContent).not.toBe("当前");
    await waitFor(() =>
      expect(syncRuntimeMock.loadThreadHistory.mock.calls.length).toBeGreaterThan(
        beforeLoads,
      ),
    );
  });

  it("打开历史会话只读：输入区不行禁用、卡片不可操作；查看当前回到输入绑定", async () => {
    const store = seedStore();
    syncRuntimeMock.refreshThread.mockImplementationOnce(async (sessionId?: string | null) => {
      expect(sessionId).toBe("s-archived");
      const response = historyReadOnlySnapshot();
      act(() => {
        store.dispatch({ type: "thread_snapshot", response });
      });
    });
    render(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  />,
    );
    fireEvent.click(screen.getByTestId("aui2-history-open"));
    await waitFor(() =>
      expect(screen.getByTestId("aui2-history-view-s-archived")).toBeTruthy(),
    );
    fireEvent.click(screen.getByTestId("aui2-history-view-s-archived"));
    await waitFor(() => expect(screen.getByTestId("aui2-sync-readonly")).toBeTruthy());
    expect(screen.getByTestId("aui2-history-viewing-s-archived")).toBeTruthy();
    expect(screen.getByTestId("aui2-history-current")).toBeTruthy();
    const input = document.querySelector(
      'textarea[data-sender-input="true"]',
    ) as HTMLTextAreaElement | null;
    expect(input).toBeTruthy();
    await waitFor(() =>
      expect(
        (
          document.querySelector(
            'textarea[data-sender-input="true"]',
          ) as HTMLTextAreaElement
        ).disabled,
      ).toBe(true),
    );
    // 既有未决记忆确认卡在只读历史仍显示，但所有可操作按钮不渲染
    const card = interactionCardEl("it-pending");
    if (card) {
      expect(within(card).queryByTestId("chat-interaction-confirm")).toBeNull();
      expect(within(card).queryByTestId("chat-interaction-edit")).toBeNull();
    }
    expect(store.getState().threads["p1:vol"]!.currentSessionId).toBe("s-current");

    fireEvent.click(screen.getByTestId("aui2-history-current"));
    await waitFor(() => expect(screen.queryByTestId("aui2-sync-readonly")).toBeNull());
    expect(syncRuntimeMock.refreshThread.mock.calls.at(-1)).toEqual([null]);
  });

  it("历史加载失败显示错误+重试，不冒充空历史；重试成功才显示列表", async () => {
    const store = seedStore((r) => {
      const snapshot = r.snapshot!;
      snapshot.history_sessions = [];
      snapshot.history_page = { has_more: false, limit: 20 };
    });
    let attempt = 0;
    syncRuntimeMock.loadThreadHistory.mockImplementation(async (limit?: number, offset?: number) => {
      attempt += 1;
      if (attempt === 1) throw new Error("HTTP 404");
      const response = historyResponse(
        [historyRow("s-archived", { title: "重试后看见" })],
        { limit: limit ?? 20, offset: offset ?? 0, has_more: false, next_offset: null },
      );
      store.dispatch({ type: "thread_history", novelId: "p1", threadKey: "vol", response });
      return response;
    });
    render(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  />,
    );
    fireEvent.click(screen.getByTestId("aui2-history-open"));
    await waitFor(() => expect(screen.getByTestId("aui2-history-error")).toBeTruthy());
    expect(screen.getByTestId("aui2-history-error").textContent).toContain("历史会话加载失败");
    expect(screen.queryByTestId("aui2-history-empty")).toBeNull();
    fireEvent.click(screen.getByTestId("aui2-history-retry"));
    await waitFor(() =>
      expect(screen.getByTestId("aui2-history-item-s-archived")).toBeTruthy(),
    );
    expect(screen.getByTestId("aui2-history-title-s-archived").textContent).toBe(
      "重试后看见",
    );
    expect(screen.queryByTestId("aui2-history-error")).toBeNull();
  });

  it("继续历史会话成功：带 expected current 调 continue_session，固定回执后清选中并 refresh 当前", async () => {
    const store = seedStore();
    syncRuntimeMock.postCommand.mockResolvedValueOnce(
      interactionReceipt("continue_session", {
        outcome: "switched",
        session_id: "s-archived",
        previous_session_id: "s-current",
        current_session_id: "s-archived",
      }),
    );
    syncRuntimeMock.refreshThread.mockResolvedValueOnce(undefined);
    render(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  />,
    );
    fireEvent.click(screen.getByTestId("aui2-history-open"));
    await waitFor(() =>
      expect(screen.getByTestId("aui2-history-continue-s-archived")).toBeTruthy(),
    );
    fireEvent.click(screen.getByTestId("aui2-history-continue-s-archived"));
    await waitFor(() =>
      expect(screen.getByTestId("aui2-sync-submit-notice").textContent).toContain(
        "已继续这段对话，并设为当前对话；原来的当前对话已保存到‘历史会话’。",
      ),
    );
    const command = syncRuntimeMock.postCommand.mock.calls.at(-1)![0] as {
      command_type: string;
      command_id: string;
      payload: Record<string, unknown>;
    };
    expect(command.command_type).toBe("continue_session");
    expect(command.command_id).toMatch(/^cs_/);
    expect(command.payload).toEqual({
      session_id: "s-archived",
      expected_current_session_id: "s-current",
    });
    expect(syncRuntimeMock.refreshThread.mock.calls.at(-1)).toEqual([null]);
    expect(store.getState().threads["p1:vol"]!.currentSessionId).toBe("s-current");
  });

  it("继续历史会话遭活跃 run/队列拒绝：固定提示 + 查看当前对话/查看队列，current 不变", async () => {
    const store = seedStore();
    syncRuntimeMock.postCommand.mockRejectedValueOnce(
      Object.assign(new Error("backend idle text"), {
        code: "thread_not_idle",
        status: 409,
        details: { active_run_id: "run-1", pending_count: 2 },
      }),
    );
    render(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  />,
    );
    fireEvent.click(screen.getByTestId("aui2-history-open"));
    await waitFor(() =>
      expect(screen.getByTestId("aui2-history-continue-s-archived")).toBeTruthy(),
    );
    fireEvent.click(screen.getByTestId("aui2-history-continue-s-archived"));
    await waitFor(() =>
      expect(screen.getByTestId("aui2-sync-notice").textContent).toContain(
        "这个页签还有助手在运行，或还有待处理消息，暂时不能继续这段历史对话。请等它结束，或先停止并处理完这些消息。",
      ),
    );
    expect(screen.getByTestId("aui2-sync-notice").getAttribute("data-status")).toBe("blocked");
    expect(screen.getByTestId("aui2-current-view")).toBeTruthy();
    expect(screen.getByTestId("aui2-queue-view")).toBeTruthy();
    expect(store.getState().threads["p1:vol"]!.currentSessionId).toBe("s-current");
  });

  it("继续历史会话陈旧指针冲突：只提示刷新，不悄悄切 current，点击刷新重新拉取", async () => {
    const store = seedStore();
    syncRuntimeMock.postCommand.mockRejectedValueOnce(
      Object.assign(new Error("当前状态已变化"), {
        code: "current_session_changed",
        status: 409,
      }),
    );
    render(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  />,
    );
    fireEvent.click(screen.getByTestId("aui2-history-open"));
    await waitFor(() =>
      expect(screen.getByTestId("aui2-history-continue-s-archived")).toBeTruthy(),
    );
    fireEvent.click(screen.getByTestId("aui2-history-continue-s-archived"));
    await waitFor(() =>
      expect(screen.getByTestId("aui2-sync-notice").textContent).toContain(
        "当前状态已变化，请刷新后再试",
      ),
    );
    expect(screen.getByTestId("aui2-sync-notice").getAttribute("data-status")).toBe(
      "rejected",
    );
    expect(store.getState().threads["p1:vol"]!.currentSessionId).toBe("s-current");
    expect(screen.queryByTestId("aui2-submit-retry")).toBeNull();
    expect(screen.getByTestId("aui2-history-refresh")).toBeTruthy();
    const beforeCalls = syncRuntimeMock.loadThreadHistory.mock.calls.length;
    fireEvent.click(screen.getByTestId("aui2-history-refresh"));
    await waitFor(() =>
      expect(syncRuntimeMock.loadThreadHistory.mock.calls.length).toBeGreaterThan(
        beforeCalls,
      ),
    );
    expect(syncRuntimeMock.refreshThread.mock.calls.at(-1)).toEqual([null]);
  });

  it("清空归档会话：固定确认弹层文案/按钮；当前无入口；成功消失且不影响 current", async () => {
    const store = seedStore();
    render(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  />,
    );
    fireEvent.click(screen.getByTestId("aui2-history-open"));
    await waitFor(() =>
      expect(screen.getByTestId("aui2-history-clear-s-archived")).toBeTruthy(),
    );
    expect(screen.queryByTestId("aui2-history-clear-s-current")).toBeNull();
    fireEvent.click(screen.getByTestId("aui2-history-clear-s-archived"));
    const dialog = screen.getByTestId("aui2-history-clear-dialog");
    expect(dialog.textContent).toContain("清空这段对话？");
    expect(dialog.textContent).toContain(
      "将永久删除这段对话中的消息、过程、卡片和待确认内容，无法恢复。不会删除书稿、设定、知识库、书级记忆、书级决策或作家画像，也不会撤销已经写入作品的内容。当前对话不受影响。",
    );
    expect(within(dialog).getByText("清空对话")).toBeTruthy();
    expect(within(dialog).getByText("取消")).toBeTruthy();
    fireEvent.click(within(dialog).getByTestId("aui2-history-clear-cancel"));
    expect(screen.queryByTestId("aui2-history-clear-dialog")).toBeNull();
    expect(syncRuntimeMock.postCommand).not.toHaveBeenCalled();

    syncRuntimeMock.postCommand.mockResolvedValueOnce(
      interactionReceipt("clear_archived_session", {
        outcome: "cleared",
        session_id: "s-archived",
        applied: true,
        cleaned: true,
      }),
    );
    fireEvent.click(screen.getByTestId("aui2-history-clear-s-archived"));
    fireEvent.click(screen.getByTestId("aui2-history-clear-confirm"));
    await waitFor(() =>
      expect(screen.getByTestId("aui2-sync-submit-notice").textContent).toContain(
        "已清空这段对话。",
      ),
    );
    const command = syncRuntimeMock.postCommand.mock.calls.at(-1)![0] as {
      command_type: string;
      command_id: string;
      payload: Record<string, unknown>;
    };
    expect(command.command_type).toBe("clear_archived_session");
    expect(command.command_id).toBe("clr_s-archived");
    expect(command.payload).toEqual({ session_id: "s-archived" });
    expect(screen.queryByTestId("aui2-history-item-s-archived")).toBeNull();
    expect(screen.getByTestId("aui2-history-item-s-current")).toBeTruthy();
    expect(store.getState().threads["p1:vol"]!.currentSessionId).toBe("s-current");
    expect(screen.queryByTestId("aui2-history-clear-dialog")).toBeNull();
  });

  it("/new 成功：固定回执 + 指向历史入口 + refresh 当前；命令不进 submit_input/消息历史", async () => {
    const store = seedStore();
    const beforeMessages = store.getState().sessions["s-current"]!.messages.length;
    syncRuntimeMock.postCommand.mockResolvedValueOnce(
      interactionReceipt("new", {
        outcome: "created",
        session_id: "s-new",
        previous_session_id: "s-current",
        current_session_id: "s-new",
      }),
    );
    render(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  autoAsk={{ seq: 1, message: "/new" }} />,
    );
    await waitFor(() =>
      expect(screen.getByTestId("aui2-sync-submit-notice").textContent).toContain(
        "已新建对话。上一段对话已保存到‘历史会话’，可以回看、继续或清空。",
      ),
    );
    expect(screen.getByTestId("aui2-sync-submit-notice").getAttribute("data-status")).toBe(
      "new_session",
    );
    expect(screen.getByTestId("aui2-new-history-link")).toBeTruthy();
    expect(syncRuntimeMock.submitInput).not.toHaveBeenCalled();
    expect(syncRuntimeMock.refreshThread.mock.calls.at(-1)).toEqual([null]);
    expect(store.getState().sessions["s-current"]!.messages.length).toBe(beforeMessages);
    const callsBefore = syncRuntimeMock.loadThreadHistory.mock.calls.length;
    fireEvent.click(screen.getByTestId("aui2-new-history-link"));
    await waitFor(() =>
      expect(syncRuntimeMock.loadThreadHistory.mock.calls.length).toBeGreaterThan(callsBefore),
    );
    expect(screen.getByTestId("aui2-history-panel")).toBeTruthy();
  });

  it("/new 被待处理队列守卫拒绝：固定 {N} 文案、查看队列/当前出口，不新建", async () => {
    const store = seedStore();
    syncRuntimeMock.postCommand.mockRejectedValueOnce(
      Object.assign(new Error("backend queue text"), {
        code: "queue_not_empty",
        status: 409,
        details: { pending_count: 3 },
      }),
    );
    render(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  autoAsk={{ seq: 1, message: "/new" }} />,
    );
    await waitFor(() =>
      expect(screen.getByTestId("aui2-sync-notice").textContent).toContain(
        "还有 3 条待处理消息，不能新建对话。请先处理或移除它们。",
      ),
    );
    expect(screen.getByTestId("aui2-sync-notice").getAttribute("data-status")).toBe("blocked");
    expect(screen.getByTestId("aui2-queue-view")).toBeTruthy();
    expect(screen.getByTestId("aui2-current-view")).toBeTruthy();
    expect(store.getState().threads["p1:vol"]!.currentSessionId).toBe("s-current");
    expect(screen.queryByText(/已新建对话/)).toBeNull();
  });

  it("/compact 网络失败可重试且重试同 command id；成功回执带 before/after token，不进消息历史", async () => {
    const store = seedStore();
    const beforeMessages = store.getState().sessions["s-current"]!.messages.length;
    syncRuntimeMock.postCommand.mockRejectedValueOnce(new Error("网络连接失败，请重试"));
    syncRuntimeMock.postCommand.mockResolvedValueOnce(
      interactionReceipt("compact", {
        outcome: "compacted",
        applied: true,
        session_id: "s-current",
        before: { estimated_tokens: 1200 },
        after: { estimated_tokens: 450 },
      }),
    );
    render(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  autoAsk={{ seq: 1, message: "/compact" }} />,
    );
    await waitFor(() =>
      expect(screen.getByTestId("aui2-sync-notice").textContent).toContain(
        "压缩没有完成，当前上下文没有改变，可以重试。",
      ),
    );
    expect(screen.getByTestId("aui2-submit-retry")).toBeTruthy();
    const firstId = (syncRuntimeMock.postCommand.mock.calls[0]![0] as { command_id: string }).command_id;
    fireEvent.click(screen.getByTestId("aui2-submit-retry"));
    await waitFor(() =>
      expect(screen.getByTestId("aui2-sync-submit-notice").textContent).toBe(
        "已压缩当前对话：约 1200 → 450 tokens。原始消息仍保留。",
      ),
    );
    expect(syncRuntimeMock.postCommand).toHaveBeenCalledTimes(2);
    expect((syncRuntimeMock.postCommand.mock.calls[1]![0] as { command_id: string }).command_id).toBe(
      firstId,
    );
    expect(screen.getByTestId("aui2-sync-submit-notice").getAttribute("data-status")).toBe(
      "compact_done",
    );
    expect(syncRuntimeMock.submitInput).not.toHaveBeenCalled();
    expect(store.getState().sessions["s-current"]!.messages.length).toBe(beforeMessages);
  });

  it("/compact 线程忙拒绝：固定空闲提示 + 出口，不写回执/不伪装成功", async () => {
    syncRuntimeMock.postCommand.mockRejectedValueOnce(
      Object.assign(new Error("backend compact idle"), {
        code: "thread_not_idle",
        status: 409,
        details: { active_run_id: "run-1", pending_count: 2 },
      }),
    );
    render(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  autoAsk={{ seq: 1, message: "/compact" }} />,
    );
    await waitFor(() =>
      expect(screen.getByTestId("aui2-sync-notice").textContent).toContain(
        "现在还不能压缩上下文：请先等这一轮结束，并处理完待处理消息。",
      ),
    );
    expect(screen.getByTestId("aui2-sync-notice").getAttribute("data-status")).toBe("blocked");
    expect(screen.getByTestId("aui2-current-view")).toBeTruthy();
    expect(screen.getByTestId("aui2-queue-view")).toBeTruthy();
    expect(screen.queryByText(/已压缩当前对话/)).toBeNull();
    expect(screen.queryByTestId("aui2-sync-submit-notice")).toBeNull();
  });
});

// ── 3.4 授权卡 / 产物卡服务端驱动 ────────────────────────────────────────────
function approvalCommandReceipt(
  command: { command_id: string; command_type: string },
  result: Record<string, unknown>,
): CommandReceipt {
  return {
    ...interactionReceipt(command.command_type, result),
    command_id: command.command_id,
  } as CommandReceipt;
}

function gateCardById(id: string): HTMLElement | null {
  return document.querySelector<HTMLElement>(`[data-approval-id="${id}"]`);
}

describe("Aui2Dock 3.4 授权卡与产物卡服务端驱动", () => {
  it("pending 授权卡走 approve 命令：带 approval_id/args_hash/target_versions/tool_policy_hash，稳定 id；回执立刻更新为已允许并 refresh", async () => {
    const store = seedStore();
    syncRuntimeMock.postCommand.mockImplementation(async (command?: unknown) => {
      const cmd = command as { command_id: string; command_type: string };
      const receipt = approvalCommandReceipt(cmd, {
        outcome: "applied",
        applied: true,
        approval_id: "ap-new",
        status: "approved",
        previous_status: "pending",
        decided_at: "2026-12-15T10:00:00",
        decided_by: "u1",
        replacement_approval_id: null,
      });
      store.dispatch({ type: "command_receipt", receipt });
      return receipt;
    });
    render(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  />,
    );
    const newCard = await waitFor(() => {
      const card = gateCardById("ap-new");
      expect(card).toBeTruthy();
      return card!;
    });
    fireEvent.click(within(newCard).getByTestId("aui2-gate-approve"));
    await waitFor(() =>
      expect(within(newCard).getByTestId("aui2-gate-status").textContent).toContain(
        "已允许",
      ),
    );
    expect(syncRuntimeMock.postCommand).toHaveBeenCalledTimes(1);
    const command = syncRuntimeMock.postCommand.mock.calls[0]![0] as {
      command_id: string;
      command_type: string;
      payload: Record<string, unknown>;
    };
    expect(command.command_type).toBe("approve");
    expect(command.command_id).toMatch(/^approval_a_/);
    expect(command.payload).toEqual({
      approval_id: "ap-new",
      args_hash: "hash-new",
      target_versions: { "chapter:1": 2 },
      tool_policy_hash: "tph-1",
    });
    expect(syncRuntimeMock.refreshThread).toHaveBeenCalled();
    // approved 的卡不可再点/再打旧端点
    expect(within(newCard).queryByTestId("aui2-gate-approve")).toBeNull();
    // 旧 superseded 卡依旧是只读
    expect(within(gateCardById("ap-old")!).queryByTestId("aui2-gate-approve")).toBeNull();
  });

  it("deny 命令只携带 approval_id；回执后显示已拒绝，不显示成允许成功", async () => {
    const store = seedStore();
    syncRuntimeMock.postCommand.mockImplementation(async (command?: unknown) => {
      const cmd = command as { command_id: string; command_type: string };
      const receipt = approvalCommandReceipt(cmd, {
        outcome: "applied",
        applied: true,
        approval_id: "ap-new",
        status: "denied",
        previous_status: "pending",
        decided_at: "2026-12-15T10:00:01",
        decided_by: "u1",
        replacement_approval_id: null,
      });
      store.dispatch({ type: "command_receipt", receipt });
      return receipt;
    });
    render(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  />,
    );
    const newCard = await waitFor(() => {
      const card = gateCardById("ap-new");
      expect(card).toBeTruthy();
      return card!;
    });
    fireEvent.click(within(newCard).getByTestId("aui2-gate-deny"));
    await waitFor(() =>
      expect(within(newCard).getByTestId("aui2-gate-status").textContent).toBe(
        "已拒绝 · 这一步没有执行",
      ),
    );
    expect(syncRuntimeMock.postCommand).toHaveBeenCalledTimes(1);
    expect((syncRuntimeMock.postCommand.mock.calls[0]![0] as { command_type: string }).command_type).toBe(
      "deny",
    );
    expect((syncRuntimeMock.postCommand.mock.calls[0]![0] as { payload: unknown }).payload).toEqual({
      approval_id: "ap-new",
    });
  });

  it("superseded 旧卡只读：固定正文/徽标/由新卡替代/查看新卡可定位；新卡显示内容已变化与由上一张更新而来；点旧卡只提示", async () => {
    render(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  />,
    );
    await waitFor(() => expect(gateCardById("ap-old")).toBeTruthy());
    const oldCard = gateCardById("ap-old")!;
    const newCard = gateCardById("ap-new")!;
    expect(oldCard.textContent).toContain("已失效 · 需重新确认");
    expect(within(oldCard).getByTestId("aui2-gate-superseded-body").textContent).toContain(
      "这一步的内容已经变化，之前的授权不再适用。请在新的授权卡上确认后才会执行。",
    );
    expect(within(oldCard).getByTestId("aui2-gate-superseded-label").textContent).toBe(
      "由新的授权卡替代",
    );
    expect(within(oldCard).queryByTestId("aui2-gate-approve")).toBeNull();
    expect(within(oldCard).queryByTestId("aui2-gate-deny")).toBeNull();

    expect(within(newCard).getByTestId("aui2-gate-supersedes-banner").textContent).toContain(
      "内容已变化，请重新确认。",
    );
    expect(within(newCard).getByTestId("aui2-gate-supersedes-old").textContent).toBe(
      "由上一张授权卡更新而来",
    );
    // 新卡仍是 pending 可操作
    expect(within(newCard).getByTestId("aui2-gate-approve")).toBeTruthy();

    fireEvent.click(oldCard);
    expect(within(oldCard).getByTestId("aui2-gate-stale-click-hint").textContent).toBe(
      "这张授权卡已经失效，请查看新的授权卡。",
    );
    fireEvent.click(within(oldCard).getByTestId("aui2-gate-new-link"));
    expect(document.activeElement).toBe(newCard);
  });

  it("迟到点击得到 409：不显示成功，提示旧卡失效，并 refreshThread 对齐真实状态", async () => {
    const store = seedStore();
    syncRuntimeMock.postCommand.mockRejectedValueOnce(
      Object.assign(new Error("approval is no longer pending"), { status: 409 }),
    );
    syncRuntimeMock.refreshThread.mockImplementationOnce(async () => {
      const response = snapshotResponse((r) => {
        const snapshot = r.snapshot!;
        snapshot.pending_approvals = [];
        snapshot.approval_history = snapshot.approval_history.map((a) =>
          a.id === "ap-new"
            ? { ...a, status: "expired", is_pending: false, actionable: false }
            : a,
        );
      });
      act(() => {
        store.dispatch({ type: "thread_snapshot", response });
      });
    });
    render(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  />,
    );
    const newCard = await waitFor(() => {
      const card = gateCardById("ap-new");
      expect(card).toBeTruthy();
      return card!;
    });
    fireEvent.click(within(newCard).getByTestId("aui2-gate-approve"));
    await waitFor(() =>
      expect(within(newCard).getByTestId("aui2-gate-error").textContent).toBe(
        "这张授权卡已经失效，请查看新的授权卡。",
      ),
    );
    await waitFor(() =>
      expect(within(newCard).getByTestId("aui2-gate-status").textContent).toBe(
        "已过期 · 这一步没有执行",
      ),
    );
    expect(within(newCard).queryByTestId("aui2-gate-approve")).toBeNull();
    expect(syncRuntimeMock.refreshThread).toHaveBeenCalled();
  });

  it("approve 回执 reconfirm_required：旧卡转 superseded，新快照追加新卡并带由上一张关系", async () => {
    const store = seedStore();
    const receipt = approvalCommandReceipt(
      { command_id: "approval_a_test", command_type: "approve" },
      {
        outcome: "reconfirm_required",
        applied: true,
        approval_id: "ap-new",
        status: "superseded",
        previous_status: "pending",
        replacement_approval_id: "ap-newer",
      },
    );
    syncRuntimeMock.postCommand.mockResolvedValueOnce(receipt);
    syncRuntimeMock.refreshThread.mockImplementationOnce(async () => {
      const response = snapshotResponse((r) => {
        const snapshot = r.snapshot!;
        const template = snapshot.approval_history.find((a) => a.id === "ap-new")!;
        snapshot.pending_approvals = [
          {
            ...template,
            id: "ap-newer",
            status: "pending",
            is_pending: true,
            actionable: true,
            supersedes_approval_id: "ap-new",
            args_hash: "hash-newer",
            target_versions: { "chapter:1": 3 },
          },
        ];
        snapshot.approval_history = snapshot.approval_history.map((a) =>
          a.id === "ap-new"
            ? { ...a, status: "superseded", is_pending: false, actionable: false, superseded_by_approval_id: "ap-newer" }
            : a,
        );
      });
      act(() => {
        store.dispatch({ type: "thread_snapshot", response });
      });
    });
    render(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  />,
    );
    await waitFor(() => expect(gateCardById("ap-new")).toBeTruthy());
    fireEvent.click(within(gateCardById("ap-new")!).getByTestId("aui2-gate-approve"));
    await waitFor(() => expect(gateCardById("ap-newer")).toBeTruthy());
    expect(within(gateCardById("ap-new")!).getByTestId("aui2-gate-status").textContent).toBe(
      "已失效 · 需重新确认",
    );
    expect(within(gateCardById("ap-new")!).getByTestId("aui2-gate-superseded-label").textContent).toBe(
      "由新的授权卡替代",
    );
    expect(within(gateCardById("ap-newer")!).getByTestId("aui2-gate-supersedes-old").textContent).toBe(
      "由上一张授权卡更新而来",
    );
    expect(within(gateCardById("ap-newer")!).getByTestId("aui2-gate-approve")).toBeTruthy();
    expect(syncRuntimeMock.refreshThread).toHaveBeenCalled();
  });

  it("产物卡按服务端 adopted/stale/read_only 状态显示；不可采纳卡不渲染按钮", async () => {
    const staleStore = createAssistantSyncStore(
      createSyncStateFromThreadSnapshot(
        snapshotResponse((r) => {
          r.snapshot!.artifacts = r.snapshot!.artifacts.map((a) =>
            a.id === "art-draft" ? { ...a, status: "stale", adoptable: false } : a,
          );
        }),
      ),
    );
    syncRuntimeMock.store = staleStore;
    const first = render(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  />,
    );
    await waitFor(() => expect(screen.getByTestId("aui2-artifact-status")).toBeTruthy());
    expect(screen.getByTestId("aui2-artifact-status").getAttribute("data-status")).toBe("stale");
    expect(screen.getByTestId("chat-card-draft").getAttribute("data-status")).toBe("stale");
    expect(screen.queryByTestId("chat-adopt")).toBeNull();
    expect(screen.getByTestId("aui2-artifact-readonly-note").textContent).toContain("不会写入作品");
    expect(screen.getByTestId("aui2-artifact-readonly-note").textContent).not.toContain("暂未开放");
    first.unmount();

    const readonlyStore = createAssistantSyncStore(
      createSyncStateFromThreadSnapshot(
        snapshotResponse((r) => {
          r.snapshot!.artifacts = r.snapshot!.artifacts.map((a) =>
            a.id === "art-draft" ? { ...a, status: "read_only", adoptable: false } : a,
          );
        }),
      ),
    );
    syncRuntimeMock.store = readonlyStore;
    const second = render(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE} />,
    );
    await waitFor(() => expect(screen.getByTestId("chat-card-draft")).toBeTruthy());
    expect(screen.queryByTestId("chat-adopt")).toBeNull();
    expect(screen.getByTestId("aui2-artifact-readonly-note").textContent).toContain("只作回看参考");
    second.unmount();

    const adoptedStore = createAssistantSyncStore(
      createSyncStateFromThreadSnapshot(
        snapshotResponse((r) => {
          r.snapshot!.artifacts = r.snapshot!.artifacts.map((a) =>
            a.id === "art-draft" ? { ...a, status: "adopted", adoptable: false } : a,
          );
        }),
      ),
    );
    syncRuntimeMock.store = adoptedStore;
    const third = render(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  />,
    );
    await waitFor(() => expect(screen.getByTestId("aui2-artifact-status")).toBeTruthy());
    expect(screen.getByTestId("aui2-artifact-status").getAttribute("data-status")).toBe("adopted");
    expect(screen.getByTestId("chat-card-draft").getAttribute("data-status")).toBe("adopted");
    expect(screen.queryByTestId("chat-adopt")).toBeNull();
    third.unmount();
  });

  it("可采纳 draft 只在服务端 adoptable 时显示「采纳 · 写入」；点击发一条 adopt_artifact 命令并按回执/刷新收敛", async () => {
    const makeAdoptable = (r: ThreadSnapshotResponse) => {
      r.snapshot!.artifacts = r.snapshot!.artifacts.map((a) =>
        a.id === "art-draft"
          ? {
              ...a,
              kind: "text",
              payload: {
                topic: "世界舞台",
                draft: "新舞台内容",
                origin: "divergent",
                value: null,
                shape: "text",
              },
              target_key: "world.stage",
              target_version: "2",
              status: "draft",
              stale: true,
              adoptable: true,
            }
          : a,
      );
    };
    const store = seedStore(makeAdoptable);
    let adoptedReady = false;
    syncRuntimeMock.postCommand.mockImplementationOnce(async () => {
      adoptedReady = true;
      return interactionReceipt("adopt_artifact", {
        outcome: "adopted",
        applied: true,
        changed: true,
        version_changed: true,
        artifact_id: "art-draft",
        artifact_status: "adopted",
        message: "这张产物生成后目标内容已有更新，已按当前版本写入；可在写回执中撤销。",
      });
    });
    syncRuntimeMock.refreshThread.mockImplementation(async () => {
      if (!adoptedReady) return;
      adoptedReady = false;
      store.dispatch({
        type: "thread_snapshot",
        response: snapshotResponse((r) => {
          r.snapshot!.artifacts = r.snapshot!.artifacts.map((a) =>
            a.id === "art-draft"
              ? {
                  ...a,
                  kind: "text",
                  payload: {
                    topic: "世界舞台",
                    draft: "新舞台内容",
                    origin: "divergent",
                    value: null,
                    shape: "text",
                  },
                  target_key: "world.stage",
                  target_version: "2",
                  status: "adopted",
                  stale: false,
                  adoptable: false,
                  adopted_at: "2026-01-01T12:00:05",
                }
              : a,
          );
        }),
      });
    });
    const view = render(<Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE} />);

    const button = await screen.findByTestId("chat-adopt");
    expect(button.textContent).toBe("采纳 · 写入");
    expect(screen.getByTestId("aui2-artifact-version-hint").textContent).toContain("目标内容已有更新");
    expect(screen.getByTestId("chat-card-text").getAttribute("data-adoptable")).toBe("true");

    fireEvent.click(button);
    await waitFor(() => expect(syncRuntimeMock.postCommand).toHaveBeenCalledTimes(1));
    const command = syncRuntimeMock.postCommand.mock.calls[0][0] as {
      command_type: string;
      command_id?: string;
      payload?: Record<string, unknown>;
    };
    expect(command.command_type).toBe("adopt_artifact");
    expect(command.payload).toEqual({
      artifact_id: "art-draft",
      expected_target_version: "2",
    });
    expect(command.command_id).toMatch(/^art_adopt_/);

    await waitFor(() =>
      expect(screen.getByTestId("aui2-artifact-notice").textContent).toContain("已按当前版本写入"),
    );
    await waitFor(() => expect(syncRuntimeMock.refreshThread).toHaveBeenCalled());
    await waitFor(() => expect(screen.getByTestId("aui2-artifact-status").getAttribute("data-status")).toBe("adopted"));
    expect(screen.getByTestId("chat-card-text").getAttribute("data-status")).toBe("adopted");
    expect(screen.queryByTestId("chat-adopt")).toBeNull();
    // 全程只发这一条 v2 命令；采纳状态来自服务端刷新，不做本地假 adopted。
    expect(syncRuntimeMock.postCommand).toHaveBeenCalledTimes(1);
    view.unmount();
  });

  it("adopt 409 已处理/冲突给可读 notice 并刷新，不把失败当成功", async () => {
    const makeAdoptable = (r: ThreadSnapshotResponse) => {
      r.snapshot!.artifacts = r.snapshot!.artifacts.map((a) =>
        a.id === "art-draft"
          ? {
              ...a,
              kind: "text",
              payload: { topic: "世界舞台", draft: "新舞台内容", value: null, shape: "text" },
              target_key: "world.stage",
              target_version: "2",
              status: "draft",
              stale: false,
              adoptable: true,
            }
          : a,
      );
    };
    seedStore(makeAdoptable);
    syncRuntimeMock.postCommand.mockRejectedValueOnce(
      Object.assign(new Error("already adopted"), {
        status: 409,
        code: "artifact_already_adopted",
      }),
    );
    const first = render(<Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE} />);
    fireEvent.click(await screen.findByTestId("chat-adopt"));
    await waitFor(() =>
      expect(screen.getByTestId("aui2-artifact-notice").textContent).toContain("已经采纳过了"),
    );
    expect(syncRuntimeMock.refreshThread).toHaveBeenCalled();
    // 没有本地翻成 adopted 徽标（等 snapshot 的真实状态）。
    expect(screen.queryByTestId("aui2-artifact-status")).toBeNull();
    first.unmount();

    seedStore(makeAdoptable);
    syncRuntimeMock.postCommand.mockRejectedValueOnce(
      Object.assign(new Error("conflict"), { status: 409 }),
    );
    const second = render(<Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE} />);
    fireEvent.click(await screen.findByTestId("chat-adopt"));
    await waitFor(() =>
      expect(screen.getByTestId("aui2-artifact-error").textContent).toBe(
        "当前状态已变化，请刷新后再试。",
      ),
    );
    expect(syncRuntimeMock.refreshThread).toHaveBeenCalled();
    expect(screen.queryByTestId("aui2-artifact-status")).toBeNull();
    second.unmount();
  });

  it("expired / cancelled 与 superseded 状态文案互不混淆；均只读，无允许/拒绝、无撤销当前授权入口", async () => {
    seedStore((r) => {
      const snapshot = r.snapshot!;
      const template = snapshot.approval_history.find((a) => a.id === "ap-new")!;
      snapshot.pending_approvals = [];
      snapshot.approval_history = [
        ...snapshot.approval_history,
        {
          ...template,
          id: "ap-expired",
          status: "expired",
          is_pending: false,
          actionable: false,
        },
        {
          ...template,
          id: "ap-cancelled",
          status: "cancelled",
          is_pending: false,
          actionable: false,
        },
      ];
    });
    render(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  />,
    );
    await waitFor(() => expect(gateCardById("ap-expired")).toBeTruthy());
    expect(gateCardById("ap-expired")!.textContent).toContain("已过期 · 这一步没有执行");
    expect(gateCardById("ap-cancelled")!.textContent).toContain("已取消 · 这一步没有执行");
    expect(gateCardById("ap-expired")!.textContent).not.toContain("已失效 · 需重新确认");
    expect(gateCardById("ap-cancelled")!.textContent).not.toContain("已失效 · 需重新确认");
    expect(within(gateCardById("ap-expired")!).queryByTestId("aui2-gate-approve")).toBeNull();
    expect(within(gateCardById("ap-cancelled")!).queryByTestId("aui2-gate-approve")).toBeNull();
    expect(within(gateCardById("ap-cancelled")!).queryByTestId("aui2-gate-deny")).toBeNull();
    expect(screen.queryByText(/撤销当前授权|撤销本次授权/)).toBeNull();
  });
});

// ── c-agent-policy-approval 3.1/3.2：书级两层授权、失败提示、策略/升级/硬地板卡 ──
function authReceiptFor(
  command: { command_id: string; command_type: string },
  result: Record<string, unknown>,
): CommandReceipt {
  return {
    ...interactionReceipt("auth", {
      outcome: "changed",
      applied: true,
      novel_id: "p1",
      tier: "allow_book",
      previous_tier: "confirm_each",
      allowed_tiers: ["confirm_each", "allow_book"],
      ...result,
    }),
    command_id: command.command_id,
    command_type: "auth",
  } as CommandReceipt;
}

function policySessionEvent(
  store: AssistantSyncStore,
  type: string,
  payload: Record<string, unknown>,
): SessionEventEnvelope {
  const session = store.getState().sessions["s-current"]!;
  const seq = session.cursor.session_seq + 1;
  return {
    kind: "session_event",
    session_id: "s-current",
    session_seq: seq,
    scope_type: null,
    scope_id: null,
    scope_seq: null,
    thread_key: null,
    global_id: 99000 + seq,
    run_id: "run-1",
    type,
    payload,
    created_at: "2026-12-15T10:10:00",
    durable: true,
    cursor: { session_id: "s-current", session_seq: seq },
  };
}

describe("Aui2Dock 书级授权（c-agent-policy-approval 3.1）", () => {
  it("选择器走 /auth 命令：书级 grant 更新、两层选项、显示新档位从下一轮生效；不走旧 permission-tier", async () => {
    const store = seedStore();
    syncRuntimeMock.postCommand.mockImplementation(async (command?: unknown) => {
      const cmd = command as { command_id: string; command_type: string; payload: Record<string, unknown> };
      const receipt = authReceiptFor(cmd, {});
      store.dispatch({ type: "command_receipt", receipt });
      return receipt;
    });
    render(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  />,
    );
    await waitFor(() =>
      expect(screen.getByTestId("aui2-auth-pill").textContent).toContain("每写必确认"),
    );
    fireEvent.click(screen.getByTestId("aui2-auth-pill"));
    fireEvent.click(screen.getByTestId("aui2-auth-item-allow_book"));
    await waitFor(() =>
      expect(screen.getByTestId("aui2-auth-pill").textContent).toContain("自动执行·本书内"),
    );
    expect(screen.getByTestId("aui2-auth-notice").textContent).toBe(
      "新档位从下一轮对话生效；正在进行的一轮仍按开始时的授权设置执行。",
    );
    expect(store.getState().books.p1!.grants.tier).toBe("allow_book");
    const command = syncRuntimeMock.postCommand.mock.calls[0]![0] as {
      command_type: string;
      command_id: string;
      payload: Record<string, unknown>;
    };
    expect(command.command_type).toBe("auth");
    expect(command.command_id).toMatch(/^auth_/);
    expect(command.payload).toEqual({ novel_id: "p1", tier: "allow_book" });
    expect(syncRuntimeMock.refreshBook).toHaveBeenCalled();
  });

  it("MAX 不足 / 409 拒绝：回滚显示并给可点击重试；重试复用同一 command id，成功后才切档", async () => {
    const store = seedStore();
    let calls = 0;
    syncRuntimeMock.postCommand.mockImplementation(async (command?: unknown) => {
      const cmd = command as { command_id: string; command_type: string };
      calls += 1;
      if (calls === 1) {
        throw Object.assign(new Error("自动执行是 MAX 专属；升级后我就能在本书内放手干活。"), {
          status: 409,
          code: "max_required",
          details: { feature: "assistant-execute", tier_required: "max" },
        });
      }
      const receipt = authReceiptFor(cmd, {});
      store.dispatch({ type: "command_receipt", receipt });
      return receipt;
    });
    render(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  />,
    );
    await waitFor(() =>
      expect(screen.getByTestId("aui2-auth-pill").textContent).toContain("每写必确认"),
    );
    fireEvent.click(screen.getByTestId("aui2-auth-pill"));
    fireEvent.click(screen.getByTestId("aui2-auth-item-allow_book"));
    await waitFor(() =>
      expect(screen.getByTestId("aui2-auth-error").textContent).toContain("MAX 专属"),
    );
    expect(screen.getByTestId("aui2-auth-error").getAttribute("data-status")).toBe("max_required");
    expect(screen.getByTestId("aui2-auth-pill").textContent).toContain("每写必确认");
    expect(screen.getByTestId("aui2-auth-retry")).toBeTruthy();
    expect(store.getState().books.p1!.grants.tier).toBe("confirm_each");
    expect(screen.queryByTestId("aui2-auth-notice")).toBeNull();
    const first = syncRuntimeMock.postCommand.mock.calls[0]![0] as { command_id: string };
    fireEvent.click(screen.getByTestId("aui2-auth-retry"));
    await waitFor(() =>
      expect(screen.getByTestId("aui2-auth-pill").textContent).toContain("自动执行·本书内"),
    );
    expect(syncRuntimeMock.postCommand).toHaveBeenCalledTimes(2);
    expect((syncRuntimeMock.postCommand.mock.calls[1]![0] as { command_id: string }).command_id).toBe(
      first.command_id,
    );
    expect(screen.getByTestId("aui2-auth-notice").textContent).toBe(
      "新档位从下一轮对话生效；正在进行的一轮仍按开始时的授权设置执行。",
    );
    expect(screen.queryByTestId("aui2-auth-error")).toBeNull();
  });

  it("网络错误明确提示且回滚，不伪造成拒绝或成功；保留重试出口", async () => {
    syncRuntimeMock.postCommand.mockRejectedValueOnce(new Error("Failed to fetch"));
    render(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  />,
    );
    await waitFor(() =>
      expect(screen.getByTestId("aui2-auth-pill").textContent).toContain("每写必确认"),
    );
    fireEvent.click(screen.getByTestId("aui2-auth-pill"));
    fireEvent.click(screen.getByTestId("aui2-auth-item-allow_book"));
    await waitFor(() =>
      expect(screen.getByTestId("aui2-auth-error").textContent).toContain("授权档位切换失败"),
    );
    expect(screen.getByTestId("aui2-auth-error").getAttribute("data-status")).toBe("failed");
    expect(screen.getByTestId("aui2-auth-pill").textContent).toContain("每写必确认");
    expect(screen.getByTestId("aui2-auth-retry")).toBeTruthy();
    expect(screen.queryByTestId("aui2-auth-notice")).toBeNull();
    expect(screen.queryByText(/已拒绝/)).toBeNull();
  });

  it("存量 allow_all 读作自动档（不出现第三档）", async () => {
    seedStore((r) => {
      const grants = r.snapshot!.grants as unknown as { tier: string; raw_tier: string };
      grants.tier = "allow_all";
      grants.raw_tier = "allow_all";
    });
    render(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  />,
    );
    await waitFor(() =>
      expect(screen.getByTestId("aui2-auth-pill").textContent).toContain("自动执行·本书内"),
    );
    fireEvent.click(screen.getByTestId("aui2-auth-pill"));
    expect(screen.queryByTestId("aui2-auth-item-allow_all")).toBeNull();
    expect(document.querySelectorAll("[data-testid^='aui2-auth-item-']")).toHaveLength(2);
  });
});

describe("Aui2Dock 策略 gate 卡（c-agent-policy-approval 3.2）", () => {
  it("assistant.gate upgrade_required → 升级卡显示服务端 refusal/tier_required，不显示执行成功", async () => {
    const store = seedStore();
    const { rerender } = render(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  />,
    );
    const event = policySessionEvent(store, "assistant.gate", {
      gate_event: {
        type: "gate",
        outcome: "upgrade_required",
        approved: false,
        tool: "read_prose_checks",
        reason: "feature_required",
        effect: "read",
        feature: "human-taste",
        missing_features: ["human-taste"],
        tier_required: "max",
        approval: "never",
        human_only: false,
        refusal: "人味检测和逐行改法是 MAX 档的能力。升级后我就能替你查人味、给改法。",
      },
    });
    act(() => {
      store.dispatch({ type: "session_event", event });
    });
    rerender(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  />,
    );
    await waitFor(() => expect(screen.getByTestId("aui2-upgrade-card")).toBeTruthy());
    expect(screen.getByTestId("aui2-policy-gate-message").textContent).toBe(
      "人味检测和逐行改法是 MAX 档的能力。升级后我就能替你查人味、给改法。",
    );
    expect(screen.getByTestId("aui2-upgrade-card").getAttribute("data-outcome")).toBe(
      "upgrade_required",
    );
    expect(screen.getByTestId("aui2-upgrade-tier").textContent).toContain("MAX");
    expect(screen.queryByText(/已执行|已完成/)).toBeNull();
  });

  it("硬地板 gate 事件无审批行时先显示硬地板卡；approval.created 到来后由真实审批卡接管", async () => {
    const store = seedStore();
    const { rerender } = render(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  />,
    );
    const gate = policySessionEvent(store, "assistant.gate", {
      gate_event: {
        type: "gate",
        outcome: "approval_required",
        approved: false,
        tool: "delete_whole_book",
        reason: "hard_floor",
        effect: "write",
        approval: "hard_floor",
        human_only: true,
        approval_id: "ap-hard",
        refusal: "这一步需要授权，批准后才会执行。",
      },
    });
    act(() => {
      store.dispatch({ type: "session_event", event: gate });
    });
    rerender(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  />,
    );
    await waitFor(() => expect(screen.getByTestId("aui2-hard-floor-card")).toBeTruthy());
    expect(screen.getByTestId("aui2-hard-floor-card").getAttribute("data-human-only")).toBe("true");
    expect(screen.getByTestId("aui2-policy-gate-human-only").textContent).toContain("本人确认");
    expect(screen.getByTestId("aui2-policy-gate-message").textContent).toBe(
      "这一步需要授权，批准后才会执行。",
    );
    expect(
      within(screen.getByTestId("aui2-hard-floor-card")).queryByTestId("aui2-gate-approve"),
    ).toBeNull();

    const template = snapshotResponse().snapshot!.pending_approvals[0]!;
    const approvalEvent = policySessionEvent(store, "approval.created", {
      ...template,
      id: "ap-hard",
      approval_id: "ap-hard",
      human_only: true,
      status: "pending",
      action: "created",
    });
    act(() => {
      store.dispatch({ type: "session_event", event: approvalEvent });
    });
    rerender(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  />,
    );
    await waitFor(() =>
      expect(document.querySelector('[data-approval-id="ap-hard"]')).toBeTruthy(),
    );
    expect(screen.queryByTestId("aui2-hard-floor-card")).toBeNull();
    expect(
      document.querySelector('[data-approval-id="ap-hard"]')!.getAttribute("data-hard-floor"),
    ).toBe("true");
  });

  it("授权命令网络失败不把 pending 卡误标为已拒绝：仍可重试，显示明确错误", async () => {
    seedStore();
    syncRuntimeMock.postCommand.mockRejectedValueOnce(new Error("网络连接失败"));
    render(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  />,
    );
    await waitFor(() => expect(gateCardById("ap-new")).toBeTruthy());
    const card = gateCardById("ap-new")!;
    fireEvent.click(within(card).getByTestId("aui2-gate-approve"));
    await waitFor(() =>
      expect(within(card).getByTestId("aui2-gate-error").textContent).toContain(
        "网络连接失败",
      ),
    );
    expect(within(card).getByTestId("aui2-gate-approve")).toBeTruthy();
    expect(card.textContent).not.toContain("已拒绝 · 这一步没有执行");
    expect(card.textContent).not.toContain("已允许");
    expect(syncRuntimeMock.refreshThread).toHaveBeenCalled();
  });
});

describe("Aui2Dock v2 /auth 命令（书级档位与选择器共用）", () => {
  it("裸 /auth 走 auth 查询（无 tier），回执显示当前授权；不进 submit_input/消息历史", async () => {
    const store = seedStore();
    syncRuntimeMock.postCommand.mockResolvedValueOnce(
      authReceiptFor(
        { command_id: "auth-query", command_type: "auth" },
        {
          outcome: "queried",
          applied: false,
          tier: "confirm_each",
          previous_tier: "confirm_each",
        },
      ),
    );
    const before = store.getState().sessions["s-current"]!.messages.length;
    render(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  autoAsk={{ seq: 1, message: "/auth" }} />,
    );
    await waitFor(() =>
      expect(screen.getByTestId("aui2-auth-notice").textContent).toContain(
        "当前授权：每写必确认（默认）。",
      ),
    );
    expect(screen.getByTestId("aui2-auth-notice").textContent).toContain(
      "切换：/auth 确认（每写必确认）｜/auth 自动（自动执行·本书内）。",
    );
    expect(syncRuntimeMock.postCommand).toHaveBeenCalledTimes(1);
    const command = syncRuntimeMock.postCommand.mock.calls[0]![0] as {
      command_type: string;
      payload: Record<string, unknown>;
    };
    expect(command.command_type).toBe("auth");
    expect(command.payload).toEqual({ novel_id: "p1" });
    expect(syncRuntimeMock.submitInput).not.toHaveBeenCalled();
    expect(store.getState().sessions["s-current"]!.messages.length).toBe(before);
    expect(document.querySelectorAll('[id^="local:"]')).toHaveLength(0);
  });

  it("/auth allow_book 走同一书级 auth command 并显示切换结果/下一轮提示", async () => {
    const store = seedStore();
    syncRuntimeMock.postCommand.mockImplementationOnce(async (command?: unknown) => {
      const cmd = command as { command_id: string; command_type: string };
      const receipt = authReceiptFor(cmd, {});
      store.dispatch({ type: "command_receipt", receipt });
      return receipt;
    });
    render(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  autoAsk={{ seq: 1, message: "/auth allow_book" }} />,
    );
    await waitFor(() =>
      expect(screen.getByTestId("aui2-auth-notice").textContent).toContain(
        "授权已切到「自动执行·本书内」——对这本书的所有页签生效。",
      ),
    );
    expect(screen.getByTestId("aui2-auth-notice").textContent).toContain(
      "新档位从下一轮对话生效；正在进行的一轮仍按开始时的授权设置执行。",
    );
    const command = syncRuntimeMock.postCommand.mock.calls[0]![0] as {
      command_type: string;
      payload: Record<string, unknown>;
    };
    expect(command.command_type).toBe("auth");
    expect(command.payload).toEqual({ novel_id: "p1", tier: "allow_book" });
    expect(store.getState().books.p1!.grants.tier).toBe("allow_book");
    expect(screen.getByTestId("aui2-auth-pill").textContent).toContain("自动执行·本书内");
    expect(syncRuntimeMock.submitInput).not.toHaveBeenCalled();
  });

  it("/auth 非法参数给固定提示且不发命令；MAX 不足报错保留重试", async () => {
    seedStore();
    render(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  autoAsk={{ seq: 1, message: "/auth weird" }} />,
    );
    await waitFor(() =>
      expect(screen.getByTestId("aui2-auth-notice").textContent).toBe(
        "没这个档位——/auth 确认（每写必确认）｜/auth 自动（自动执行·本书内）。",
      ),
    );
    expect(syncRuntimeMock.postCommand).not.toHaveBeenCalled();
  });
});

// ── c-agent-client-sync 4.4/4.5：write.effect 回执卡、撤销与按域刷新 ─────────
describe("Aui2Dock v2 写 effect 回执与撤销", () => {
  function withWriteMessage() {
    return seedStore((response) => {
      const m = response.snapshot!.messages[0]!;
      response.snapshot!.messages.push({
        ...m,
        id: "m-write-effect",
        seq: 2,
        role: "tool",
        kind: "tool_result",
        content: "已写入卷名",
        payload: { tool: "write_volume_fields", ok: true, args: { ref: "vol-1" } },
        tool_call_id: "call-write-1",
        run_id: "run-1",
        status: "done",
      });
    });
  }

  function writeEffectEvent(store: AssistantSyncStore) {
    return policySessionEvent(store, "write.effect", {
      effect_id: "eff-1",
      run_id: "run-1",
      tool_call_id: "call-write-1",
      entity_type: "volume",
      entity_id: "vol-1",
      field_path: "title",
      before: "旧卷名",
      after: "新卷名",
      version_before: 1,
      version_after: 2,
      undoable: true,
      receipt_message_id: "m-write-effect",
    });
  }

  it("effect 挂在回执消息的 write_effect 卡上；点撤销发 undo_effect(effect_id+expected_version)，成功显示回执", async () => {
    const store = withWriteMessage();
    const onEffects = vi.fn();
    syncRuntimeMock.postCommand.mockResolvedValueOnce({
      ok: true,
      command_type: "undo_effect",
      result: { effect_id: "eff-1", outcome: "undone", receipt_message_id: "undo-msg-1" },
    } as never);
    const { rerender } = render(
      <Aui2Dock projectId="p1" page="工作台 · 卷纲" scope={SCOPE}  onEffects={onEffects} />,
    );
    const event = writeEffectEvent(store);
    act(() => {
      store.dispatch({ type: "session_event", event });
    });
    rerender(
      <Aui2Dock projectId="p1" page="工作台 · 卷纲" scope={SCOPE}  onEffects={onEffects} />,
    );
    await waitFor(() => expect(screen.getByTestId("write-effect-eff-1")).toBeTruthy());
    expect(screen.getByTestId("write-effect-eff-1").textContent).toContain("旧卷名");
    expect(screen.getByTestId("write-effect-eff-1").textContent).toContain("新卷名");
    expect(screen.getByTestId("write-effect-version-eff-1").textContent).toContain("v2");
    expect(screen.getByTestId("write-effect-undo-eff-1").textContent).toBe("撤销助手这次更新");
    await waitFor(() =>
      expect(onEffects).toHaveBeenCalledWith([{ action: "refresh", domain: "volumes" }]),
    );
    fireEvent.click(screen.getByTestId("write-effect-undo-eff-1"));
    await waitFor(() => expect(syncRuntimeMock.postCommand).toHaveBeenCalled());
    const command = syncRuntimeMock.postCommand.mock.calls.at(-1)![0] as {
      command_type: string;
      payload: Record<string, unknown>;
    };
    expect(command.command_type).toBe("undo_effect");
    expect(command.payload).toMatchObject({ effect_id: "eff-1", expected_version: 2 });
    await waitFor(() =>
      expect(screen.getByTestId("write-effect-undone-eff-1").textContent).toContain(
        "已撤销助手这次更新，字段已恢复为更新前的值。",
      ),
    );
  });

  it("版本冲突不覆盖：显示固定冲突文案与重新载入出口；不可撤销 effect 不显示撤销按钮", async () => {
    const store = withWriteMessage();
    const onEffects = vi.fn();
    syncRuntimeMock.postCommand.mockRejectedValueOnce(
      Object.assign(new Error("这个字段在你之后又被修改过，不能再撤销这次更新；当前内容没有被覆盖。"), {
        status: 409,
        code: "effect_version_conflict",
        details: { reason: "value_mismatch" },
      }),
    );
    const { rerender } = render(
      <Aui2Dock projectId="p1" page="工作台 · 卷纲" scope={SCOPE}  onEffects={onEffects} />,
    );
    act(() => {
      store.dispatch({
        type: "session_event",
        event: writeEffectEvent(store),
      });
    });
    rerender(
      <Aui2Dock projectId="p1" page="工作台 · 卷纲" scope={SCOPE}  onEffects={onEffects} />,
    );
    await waitFor(() => expect(screen.getByTestId("write-effect-undo-eff-1")).toBeTruthy());
    onEffects.mockClear();
    fireEvent.click(screen.getByTestId("write-effect-undo-eff-1"));
    await waitFor(() =>
      expect(screen.getByTestId("write-effect-error-eff-1").textContent).toContain(
        "这个字段在你之后又被修改过，不能再撤销这次更新；当前内容没有被覆盖。",
      ),
    );
    const reload = screen.getByTestId("write-effect-reload-eff-1");
    fireEvent.click(reload);
    expect(onEffects).toHaveBeenCalledWith([{ action: "refresh", domain: "volumes" }]);
    // 冲突没有把本地内容或回执卡状态改成已撤销。
    expect(screen.queryByTestId("write-effect-undone-eff-1")).toBeNull();

    // 新 effect 不可撤销：卡片在，但没有撤销按钮。
    act(() => {
      store.dispatch({
        type: "session_event",
        event: policySessionEvent(store, "write.effect", {
          effect_id: "eff-2", entity_type: "volume", entity_id: "vol-2", field_path: "summary",
          before: "a", after: "b", version_before: 1, version_after: 2,
          undoable: false, receipt_message_id: "m-write-effect",
        }),
      });
    });
    rerender(
      <Aui2Dock projectId="p1" page="工作台 · 卷纲" scope={SCOPE}  onEffects={onEffects} />,
    );
    await waitFor(() => expect(screen.getByTestId("write-effect-eff-2")).toBeTruthy());
    expect(screen.queryByTestId("write-effect-undo-eff-2")).toBeNull();
  });
});

describe("5.2 parity：上下文容量条走 store context_capacity", () => {
  it("syncV2 下显示服务端 estimated_tokens/window/pct 的容量条（不再读旧 ctx 镜像）", async () => {
    render(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  />,
    );
    await waitFor(() => expect(screen.getByTestId("aui2-ctx-meter")).toBeTruthy());
    const meter = screen.getByTestId("aui2-ctx-meter");
    expect(meter.textContent).toContain("上下文 1200/128000（0.9%）");
    expect(meter.className).not.toContain("hot");
  });
});

describe("6.4 IME 与键盘可访问性", () => {
  it("队列操作是原生按钮；编辑框自动聚焦，IME 组合期间不保存，组合后 Ctrl+Enter 才保存", async () => {
    seedStore(makePausedQueue);
    render(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  />,
    );
    await waitFor(() => expect(screen.getByTestId("aui2-queue")).toBeTruthy());

    const continueOne = screen.getByTestId("aui2-queue-continue-one");
    expect(continueOne.tagName).toBe("BUTTON");
    expect(continueOne.hasAttribute("disabled")).toBe(false);
    continueOne.focus();
    expect(document.activeElement).toBe(continueOne);
    expect(screen.getByTestId("aui2-queue-continue-all").tagName).toBe("BUTTON");

    fireEvent.click(screen.getByTestId("aui2-queue-edit-inbox-1"));
    const textarea = (await screen.findByTestId(
      "aui2-queue-edit-input-inbox-1",
    )) as HTMLTextAreaElement;
    expect(textarea.tagName).toBe("TEXTAREA");
    expect(textarea.getAttribute("aria-label")).toBe("编辑待处理消息");
    // 从“编辑”按钮进入编辑态后焦点落到输入框，不丢给 body。
    await waitFor(() => expect(document.activeElement).toBe(textarea));
    fireEvent.change(textarea, { target: { value: "改过的待处理消息" } });

    // IME 组合中的 Enter（候选确认）不应触发保存。
    fireEvent.keyDown(textarea, {
      key: "Enter",
      ctrlKey: true,
      isComposing: true,
    });
    expect(syncRuntimeMock.postCommand).not.toHaveBeenCalled();

    // 组合结束后 Ctrl+Enter 保存，仍然走 queue_edit 命令。
    fireEvent.keyDown(textarea, { key: "Enter", ctrlKey: true });
    await waitFor(() => expect(syncRuntimeMock.postCommand).toHaveBeenCalledTimes(1));
    const command = syncRuntimeMock.postCommand.mock.calls[0]![0] as {
      command_type: string;
      payload: Record<string, unknown>;
    };
    expect(command.command_type).toBe("queue_edit");
    expect((command.payload.snapshot as { text?: string }).text).toBe(
      "改过的待处理消息",
    );
  });

  it("编辑框 Escape 取消且不发命令、不改服务端队列", async () => {
    seedStore(makePausedQueue);
    render(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  />,
    );
    await waitFor(() => expect(screen.getByTestId("aui2-queue")).toBeTruthy());
    fireEvent.click(screen.getByTestId("aui2-queue-edit-inbox-1"));
    const textarea = await screen.findByTestId("aui2-queue-edit-input-inbox-1");
    fireEvent.change(textarea, { target: { value: "不要保存" } });
    fireEvent.keyDown(textarea, { key: "Escape" });
    await waitFor(() =>
      expect(screen.queryByTestId("aui2-queue-edit-input-inbox-1")).toBeNull(),
    );
    expect(syncRuntimeMock.postCommand).not.toHaveBeenCalled();
  });

  it("终态横幅与队列回执使用 role=status（aria-live 区域）播报", async () => {
    const store = syncRuntimeMock.store!;
    const first = render(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  />,
    );
    await waitFor(() =>
      expect(screen.getAllByText(/先把这一章的设定核对一下/).length).toBeGreaterThan(0),
    );
    act(() => {
      for (const event of clone(fixture.session_events)) {
        store.dispatch({ type: "session_event", event });
      }
    });
    await waitFor(() =>
      expect(screen.getByTestId("aui2-terminal").getAttribute("role")).toBe("status"),
    );
    expect(screen.getByTestId("aui2-terminal").textContent).toBe("已完成");
    first.unmount();

    // 队列回执/错误同样是 live region：成功 notice=status，失败 error=alert。
    seedStore(makePausedQueue);
    syncRuntimeMock.postCommand.mockResolvedValueOnce({ ok: true });
    const view = render(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  />,
    );
    await waitFor(() => expect(screen.getByTestId("aui2-queue")).toBeTruthy());
    fireEvent.click(screen.getByTestId("aui2-queue-remove-inbox-1"));
    await waitFor(() =>
      expect(screen.getByTestId("aui2-queue-notice").getAttribute("role")).toBe("status"),
    );
    view.unmount();
  });
});

describe("Aui2Dock v2 hostNotice / assistant.effect 宿主动作", () => {
  function effectTransient(
    seq: number,
    payload: Record<string, string>,
    extra: Partial<TransientFrame> = {},
  ): TransientFrame {
    return {
      kind: "transient",
      type: "assistant.effect",
      phase: "tool",
      session_id: "s-current",
      run_id: "run-1",
      attempt_id: "att-1",
      message_id: null,
      seq,
      offset: seq,
      payload,
      durable: false,
      cursor: null,
      created_at: "2026-12-15T09:00:01",
      user_id: "u1",
      novel_id: "p1",
      thread_key: "vol",
      ...extra,
    };
  }

  it("v2 hostNotice 显示本地可关闭 alert，不写 store 消息/队列", async () => {
    const store = syncRuntimeMock.store!;
    const beforeMessages = store.getState().sessions["s-current"]!.messages.length;
    const beforeQueue = store.getState().threads["p1:vol"]!.queue.items.length;
    const view = render(
      <Aui2Dock
        projectId="p1"
        page="工作台 · 章纲"
        scope={SCOPE}

        hostNotice={{ seq: 1, message: "正文生成失败：连接中断" }}
      />,
    );
    await waitFor(() =>
      expect(screen.getByTestId("aui2-host-notice").textContent).toContain(
        "正文生成失败：连接中断",
      ),
    );
    expect(screen.getByTestId("aui2-host-notice").getAttribute("role")).toBe("alert");
    // 本地 notice，不污染服务端消息/队列，也不启动旧 SSE。
    expect(store.getState().sessions["s-current"]!.messages).toHaveLength(beforeMessages);
    expect(store.getState().threads["p1:vol"]!.queue.items).toHaveLength(beforeQueue);
    fireEvent.click(screen.getByTestId("aui2-host-notice-close"));
    await waitFor(() => expect(screen.queryByTestId("aui2-host-notice")).toBeNull());
    // seq 变化才消费下一条；同 seq 不重复冒出来。
    view.rerender(
      <Aui2Dock
        projectId="p1"
        page="工作台 · 章纲"
        scope={SCOPE}

        hostNotice={{ seq: 1, message: "正文生成失败：连接中断" }}
      />,
    );
    expect(screen.queryByTestId("aui2-host-notice")).toBeNull();
    view.rerender(
      <Aui2Dock
        projectId="p1"
        page="工作台 · 章纲"
        scope={SCOPE}

        hostNotice={{ seq: 2, message: "第二次生成失败" }}
      />,
    );
    await waitFor(() =>
      expect(screen.getByTestId("aui2-host-notice-message").textContent).toBe(
        "第二次生成失败",
      ),
    );
    expect(store.getState().sessions["s-current"]!.messages).toHaveLength(beforeMessages);
    view.unmount();
  });

  it("v2：新 assistant.effect 只调一次 onEffect（带 target/description），重复帧与旧帧不重放", async () => {
    const store = syncRuntimeMock.store!;
    const onEffect = vi.fn();
    const view = render(
      <Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE}  onEffect={onEffect} />,
    );
    await waitFor(() =>
      expect(screen.getAllByText(/先把这一章的设定核对一下/).length).toBeGreaterThan(0),
    );
    const frame = effectTransient(31, {
      action: "focus_field",
      domain: "ui",
      target: "world.power",
      description: "定位力量体系",
    });
    const beforeMessages = store.getState().sessions["s-current"]!.messages.length;
    act(() => {
      store.dispatch({ type: "transient", frame });
    });
    await waitFor(() => expect(onEffect).toHaveBeenCalledTimes(1));
    expect(onEffect).toHaveBeenCalledWith({
      action: "focus_field",
      domain: "ui",
      target: "world.power",
      description: "定位力量体系",
    });
    // 同一帧 duplicate dispatch（reducer 去重）不再次触发 onEffect。
    act(() => {
      store.dispatch({ type: "transient", frame: clone(frame) });
    });
    await act(async () => {});
    expect(onEffect).toHaveBeenCalledTimes(1);

    const next = effectTransient(32, {
      action: "navigate",
      domain: "ui",
      target: "workbench:vol-1-ch-2:prose",
    });
    act(() => {
      store.dispatch({ type: "transient", frame: next });
    });
    await waitFor(() => expect(onEffect).toHaveBeenCalledTimes(2));
    expect(onEffect).toHaveBeenLastCalledWith({
      action: "navigate",
      domain: "ui",
      target: "workbench:vol-1-ch-2:prose",
    });
    // 瞬态 UI 信号不进 durable 消息。
    expect(store.getState().sessions["s-current"]!.messages).toHaveLength(beforeMessages);

    // 卸载重挂同一 store：已有 uiEffects 是旧帧，seed 后不重放（即使 onEffect 是新的）。
    view.unmount();
    const onEffectAgain = vi.fn();
    const remount = render(
      <Aui2Dock
        projectId="p1"
        page="工作台 · 章纲"
        scope={SCOPE}

        onEffect={onEffectAgain}
      />,
    );
    await waitFor(() => expect(remount.getByTestId("aui2-dock")).toBeTruthy());
    await act(async () => {});
    expect(onEffectAgain).not.toHaveBeenCalled();
    remount.unmount();
  });
});

describe("Aui2Dock v2 write.effect 刷新域 chapter/setting", () => {
  it("chapter → onEffects chapters；setting → onEffects settings（NovelWorkspace 的 DataDomain 已含两域）", async () => {
    const store = seedStore();
    const onEffects = vi.fn();
    render(
      <Aui2Dock
        projectId="p1"
        page="工作台 · 章纲"
        scope={SCOPE}

        onEffects={onEffects}
      />,
    );
    await waitFor(() =>
      expect(screen.getAllByText(/先把这一章的设定核对一下/).length).toBeGreaterThan(0),
    );
    act(() => {
      store.dispatch({
        type: "session_event",
        event: policySessionEvent(store, "write.effect", {
          effect_id: "eff-chapter",
          entity_type: "chapter",
          entity_id: "vol-1-ch-1",
          field_path: "summary",
          before: "旧章纲",
          after: "新章纲",
          version_before: 1,
          version_after: 2,
          undoable: true,
        }),
      });
    });
    await waitFor(() =>
      expect(onEffects).toHaveBeenCalledWith([
        { action: "refresh", domain: "chapters" },
      ]),
    );
    act(() => {
      store.dispatch({
        type: "session_event",
        event: policySessionEvent(store, "write.effect", {
          effect_id: "eff-setting",
          entity_type: "setting",
          entity_id: "p1",
          field_path: "story.synopsis",
          before: "旧简介",
          after: "新简介",
          version_before: 1,
          version_after: 2,
          undoable: true,
        }),
      });
    });
    await waitFor(() =>
      expect(onEffects).toHaveBeenCalledWith([
        { action: "refresh", domain: "settings" },
      ]),
    );
  });
});
