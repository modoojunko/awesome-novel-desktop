// Aui2Dock 契约测试（c-agent-chat-memory 批6）。
// 覆盖：授权芯片三档切换＋失败回滚／授权卡流内批复翻态／历史工具行折叠 trace 卡／
// 页面切换标记／clear 事件清屏／思考增量 trace 卡／产物卡渲染／崩溃兜底由宿主承担
// （AuiErrorBoundary 独立测：NovelWorkspace.test 覆盖挂载）。
// @vitest-environment jsdom
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterAll, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

const chatApiState = vi.hoisted(() => ({
  loadAssistantSession: vi.fn(),
  streamAssistantChat: vi.fn(),
  approveGate: vi.fn(),
  setPermissionTier: vi.fn(),
  stopAssistantRun: vi.fn(),
}));

const modelState = vi.hoisted(() => ({
  options: [
    { api_config_id: "cfg1", config_name: "写作", model: "deepseek-flash", vendor: "deepseek" },
    { api_config_id: "cfg2", config_name: "qwen", model: "qwen-max", vendor: "qwen" },
  ],
  currentConfigId: "cfg1" as string | null,
  currentModel: "deepseek-flash" as string | null,
}));

const writeBackState = vi.hoisted(() => ({
  settings: vi.fn(),
  volume: vi.fn(),
}));

vi.mock("@/lib/dockWriteBack", async (importOriginal) => {
  const actual = await importOriginal<Record<string, unknown>>();
  return {
    ...actual,
    writeBackSettingsField: writeBackState.settings,
    writeBackVolume: writeBackState.volume,
  };
});

vi.mock("@/hooks/useModelStatus", () => ({
  useModelStatus: () => ({
    modelOptions: modelState.options,
    currentConfigId: modelState.currentConfigId,
    currentModel: modelState.currentModel,
    loading: false,
  }),
}));

vi.mock("@/lib/chatApi", async (importOriginal) => {
  const actual = await importOriginal<Record<string, unknown>>();
  return {
    ...actual,
    loadAssistantSession: chatApiState.loadAssistantSession,
    streamAssistantChat: chatApiState.streamAssistantChat,
    approveGate: chatApiState.approveGate,
    setPermissionTier: chatApiState.setPermissionTier,
    stopAssistantRun: chatApiState.stopAssistantRun,
  };
});

import { Aui2Dock, TraceStatusCard } from "@/components/novel/chat/Aui2Dock";
import type { ChatPageScope } from "@/lib/chatRegistry";

const SCOPE: ChatPageScope = {
  view: "workbench",
  chapterRef: null,
  volumeSelId: null,
  emptyBook: false,
};

function sess(messages: unknown[] = [], grants: Record<string, unknown> = { tier: "confirm_each" }) {
  return {
    sessionId: "s1",
    pageCursor: "",
    grants,
    messages: messages as never[],
  };
}

/** 输入框方框停止键（12-12 真机反馈拍板：顶栏「停止」退役——发送键流式中翻 ■）。
 *  类名来自 agentscope Sender 内建 LoadingButton（前缀随主题，取尾段模糊匹配）。 */
const stopBtnInSender = () =>
  document.querySelector<HTMLButtonElement>('button[class*="loading-button"]');

/** 捕获 SSE 回调的 stream mock：返回 abort 并暴露 drives */
function captureStream() {
  let handlers: {
    onEvent: (e: unknown) => void;
    onError: (m: string) => void;
    onDone: () => void;
    onStall?: () => void;
  } | null = null;
  chatApiState.streamAssistantChat.mockImplementation(
    (_pid: string, _body: unknown, h: never) => {
      handlers = h as never;
      return () => {};
    },
  );
  return {
    drive: (e: unknown) => handlers?.onEvent(e),
    fail: (m: string) => handlers?.onError(m),
    done: () => handlers?.onDone(),
    stall: () => handlers?.onStall?.(),
  };
}

beforeEach(() => {
  vi.clearAllMocks();
  // 本文件钉旧 v1 路径；v2 默认开启后显式设 env=0 走已保留的回退分支。
  vi.stubEnv("VITE_ASSISTANT_SYNC_V2", "0");
  window.localStorage.clear();
  chatApiState.loadAssistantSession.mockResolvedValue(sess());
  chatApiState.setPermissionTier.mockResolvedValue(undefined);
  chatApiState.approveGate.mockResolvedValue({ ok: true });
  writeBackState.settings.mockReset();
  writeBackState.volume.mockReset();
  writeBackState.settings.mockResolvedValue("已写进设定并保存");
});

describe("Aui2Dock 授权模式选择器（两层；输入框底栏 pill）", () => {
  /** 弹层条目（authOpen 时渲染）——按 testid 定位 */
  function menuItem(text: string): HTMLElement {
    const els = Array.from(
      document.querySelectorAll("[data-testid^='aui2-auth-item-']"),
    ) as HTMLElement[];
    const hit = els.find((el) => el.textContent?.includes(text));
    if (!hit) throw new Error(`授权选项不存在：${text}`);
    return hit;
  }
  function pill(): HTMLElement {
    return screen.getByTestId("aui2-auth-pill");
  }

  it("pill 常显当前档位（allow_all 存量映射为自动档）；点开弹层选确认档", async () => {
    chatApiState.loadAssistantSession.mockResolvedValue(sess([], { tier: "allow_all" }));
    render(<Aui2Dock projectId="p1" page="工作台 · 卷纲" scope={SCOPE} />);
    await screen.findByTestId("aui2-authbar");
    // 存量 allow_all 映射为自动档显示
    await waitFor(() => expect(pill().textContent).toContain("自动执行·本书内"), { timeout: 3000 });
    // 点开弹层 → 选确认档
    fireEvent.click(pill());
    fireEvent.click(menuItem("每写必确认"));
    await waitFor(
      () => expect(chatApiState.setPermissionTier).toHaveBeenCalledWith("p1", "confirm_each"),
      { timeout: 3000 },
    );
    await waitFor(() => expect(pill().textContent).toContain("每写必确认"), { timeout: 3000 });
  });

  it("切档失败回滚到上一档（pill 还原）", async () => {
    chatApiState.setPermissionTier.mockRejectedValue(new Error("网络挂了"));
    render(<Aui2Dock projectId="p1" page="工作台 · 卷纲" scope={SCOPE} />);
    await screen.findByTestId("aui2-authbar");
    await waitFor(() => expect(pill().textContent).toContain("每写必确认"), { timeout: 3000 });
    fireEvent.click(pill());
    fireEvent.click(menuItem("自动执行·本书内"));
    await waitFor(() => expect(chatApiState.setPermissionTier).toHaveBeenCalled(), { timeout: 3000 });
    // 失败回滚：pill 还原确认档
    await waitFor(() => expect(pill().textContent).toContain("每写必确认"), { timeout: 3000 });
  });
});
describe("Aui2Dock 历史装载与折叠", () => {
  it("user/assistant 行渲染；连续工具行折叠为一条 trace 卡；页面变化插切换标记", async () => {
    chatApiState.loadAssistantSession.mockResolvedValue(
      sess([
        { id: "m1", role: "user", content: "帮我铺卷", page: "volume" },
        { id: "m2", role: "assistant", content: "铺好了。", page: "volume" },
        { id: "m3", role: "tool", content: "draft_volume_expand ✓ — 出卡", page: "volume" },
        { id: "m4", role: "tool", content: "read_outline ✓", page: "volume" },
        { id: "m5", role: "user", content: "继续", page: "chapter" },
        { id: "m6", role: "assistant", content: "好的。", page: "chapter" },
      ]),
    );
    render(<Aui2Dock projectId="p1" page="工作台 · 卷纲" scope={SCOPE} />);
    await waitFor(() => expect(screen.getByText("铺好了。")).toBeTruthy());
    // 页面切换标记（volume → chapter）
    expect(screen.getByText("—— 切换到章节 ——")).toBeTruthy();
    // 工具行折叠：trace 卡存在且两步合并
    const trace = screen.getAllByTestId("chat-trace");
    expect(trace.length).toBe(1);
    expect(trace[0].textContent).toContain("draft_volume_expand");
    expect(trace[0].textContent).toContain("read_outline");
    expect(trace[0].textContent).toContain("运行轨迹（2 步：draft_volume_expand、read_outline）");
  });

  it("回放去重：同签名轨迹合并为一张「同样步骤 ×N」卡（不再成排 1 步卡）", async () => {
    const readNote = "《短刃震颤引血族》（vol-1-ch-7）";
    chatApiState.loadAssistantSession.mockResolvedValue(
      sess([
        { id: "t1", role: "user", content: "第 7 章怎么样", page: "chapter" },
        { id: "t2", role: "tool", content: readNote, page: "chapter" },
        { id: "t3", role: "assistant", content: "节奏不错。", page: "chapter" },
        { id: "t4", role: "user", content: "继续", page: "chapter" },
        { id: "t5", role: "tool", content: readNote, page: "chapter" },
        { id: "t6", role: "assistant", content: "接着写。", page: "chapter" },
        { id: "t7", role: "user", content: "再看看", page: "chapter" },
        { id: "t8", role: "tool", content: readNote, page: "chapter" },
        { id: "t9", role: "assistant", content: "还是那章。", page: "chapter" },
      ]),
    );
    render(<Aui2Dock projectId="p1" page="工作台 · 章节" scope={SCOPE} />);
    await waitFor(() => expect(screen.getByText("还是那章。")).toBeTruthy());
    const traces = screen.getAllByTestId("chat-trace");
    expect(traces.length).toBe(1);
    expect(traces[0].textContent).toContain("同样步骤 ×3");
    expect(traces[0].textContent).toContain("vol-1-ch-7");
  });

  it("空线程给状态感知开场白（workbench 卷纲＋非空书）", async () => {
    render(<Aui2Dock projectId="p1" page="工作台 · 卷纲" scope={SCOPE} />);
    await waitFor(() =>
      expect(screen.getByText("这一卷想从哪里开始、到哪里收住？给我一句话，我来铺结构。")).toBeTruthy(),
    );
  });
});

describe("Aui2Dock 流式契约", () => {
  it("思考增量进独立思考泡泡（默认单行折叠，点开全文）；收口转「思考过程」；clear 清屏", async () => {
    render(<Aui2Dock projectId="p1" page="工作台 · 卷纲" scope={SCOPE} />);
    await screen.findByTestId("aui2-dock");
    const sse = captureStream();
    // 经 conversational chip 触发一次发送（铺这一卷）
    fireEvent.click(screen.getByTestId("aui2-chip-draft_volume_expand"));
    await waitFor(() => expect(chatApiState.streamAssistantChat).toHaveBeenCalled());
    sse.drive({ type: "thinking", text: "我先想想主线…" });
    const card = await screen.findByTestId("chat-proc-thinking");
    expect(card.textContent).toContain("思考中");
    // 默认单行：全文不在 DOM，点开才出现
    expect(screen.queryByText("我先想想主线…")).toBeNull();
    fireEvent.click(screen.getByText("思考中"));
    await waitFor(() => expect(screen.getByText("我先想想主线…")).toBeTruthy());
    // 收口：标题转「思考过程」，展开态保留
    sse.done();
    await waitFor(() =>
      expect(screen.getByTestId("chat-proc-thinking").textContent).toContain("思考过程"),
    );
    // clear 事件清屏（/new 链）——消息区（过程卡与思考文本）清空；芯片行不属消息区
    sse.drive({ type: "clear" });
    await waitFor(() => expect(screen.queryByTestId("chat-proc-thinking")).toBeNull());
    expect(screen.queryByText("我先想想主线…")).toBeNull();
  });

  it("流停滞 → 进度行「同步中」→ 会话拉平补齐终态（自愈，不再卡生成中）", async () => {
    render(<Aui2Dock projectId="p1" page="工作台 · 卷纲" scope={SCOPE} />);
    await screen.findByTestId("aui2-dock");
    const sse = captureStream();
    fireEvent.click(screen.getByTestId("aui2-chip-draft_volume_expand"));
    await waitFor(() => expect(chatApiState.streamAssistantChat).toHaveBeenCalled());
    sse.drive({ type: "thinking", text: "我先想想…" });
    await screen.findByTestId("chat-proc-thinking");
    // 服务端已收口：拉平读到 assistant 终态（status=done）
    chatApiState.loadAssistantSession.mockResolvedValue(
      sess([
        { id: "m9", seq: 9, role: "assistant", page: "", content: "收口正文", cardKind: "", status: "done", payload: {}, createdAt: "" },
      ]),
    );
    act(() => {
      sse.stall();
    });
    // 停滞瞬间（拉平首拍未回）进度行即翻「同步中」
    expect(screen.getByTestId("chat-trace-status").textContent).toContain("同步中");
    // 拉平读到终态后自愈收口：「同步中」消失
    await waitFor(
      () => expect(screen.getByTestId("chat-trace-status").textContent).not.toContain("同步中"),
      { timeout: 5000 },
    );
  });

  it("会话拉取挂起不死锁：单拍 5s 超时照常轮询，120s 上限落超时卡（review P1）", async () => {
    render(<Aui2Dock projectId="p1" page="工作台 · 卷纲" scope={SCOPE} />);
    await screen.findByTestId("aui2-dock");
    const sse = captureStream();
    fireEvent.click(screen.getByTestId("aui2-chip-draft_volume_expand"));
    await waitFor(() => expect(chatApiState.streamAssistantChat).toHaveBeenCalled());
    sse.drive({ type: "thinking", text: "想想" });
    await screen.findByTestId("chat-proc-thinking");
    const callsBefore = chatApiState.loadAssistantSession.mock.calls.length;
    // 会话拉取永挂（网络挂起形态）——无单拍超时则 await 永不返回、上限失效
    chatApiState.loadAssistantSession.mockImplementation(() => new Promise(() => {}));
    vi.useFakeTimers();
    try {
      act(() => {
        sse.stall();
      });
      // 先推 100ms 让 stall 引发的组件 effect（React 调度器）落定再取基线——
      // 否则断言被噪声调用喂饱，咬不住「单拍超时后进入下一拍」
      await act(async () => {
        await vi.advanceTimersByTimeAsync(100);
      });
      const callsMid = chatApiState.loadAssistantSession.mock.calls.length;
      expect(callsMid).toBeGreaterThan(callsBefore); // 第一拍已发起
      // 5s 单拍超时 + 5s 间隔 → 12s 内必须发起第二拍（不卡死在第一拍）
      await act(async () => {
        await vi.advanceTimersByTimeAsync(12_000);
      });
      expect(chatApiState.loadAssistantSession.mock.calls.length).toBeGreaterThan(callsMid);
      // 120s 上限到达 → 超时卡落屏（有界失败出口）
      await act(async () => {
        await vi.advanceTimersByTimeAsync(125_000);
      });
      expect(screen.getByTestId("chat-error").textContent).toContain("同步超时");
    } finally {
      vi.useRealTimers();
    }
  });

  it("授权卡流内批复：点允许调 approveGate 并翻卡面态", async () => {
    render(<Aui2Dock projectId="p1" page="工作台 · 卷纲" scope={SCOPE} />);
    await screen.findByTestId("aui2-dock");
    const sse = captureStream();
    fireEvent.click(screen.getByTestId("aui2-chip-draft_volume_expand"));
    await waitFor(() => expect(chatApiState.streamAssistantChat).toHaveBeenCalled());
    sse.drive({
      type: "gate",
      gateId: "g1",
      preview: { entity: "volume:vol-1", fields: { summary: "新概要" } },
      humanOnly: false,
    });
    // 授权卡停车：进度行明确「等待授权」，不装成还在思考
    await waitFor(() =>
      expect(screen.getByTestId("chat-trace-status").textContent).toContain("等待授权"),
    );
    // coverage 负载下点击时序会抖（按钮就位≠当前帧可点）——点击进 waitFor 重试
    await waitFor(() => {
      fireEvent.click(screen.getByTestId("aui2-gate-approve"));
      expect(chatApiState.approveGate).toHaveBeenCalledWith("p1", "g1", "approved");
    });
    await waitFor(() => expect(screen.getByText(/已授权/)).toBeTruthy());
  });

  it("历史授权卡回放（canonical 形状）：event+gate+authorization_card 渲染已失效卡——真机 12-12 丢卡回归钉", async () => {
    chatApiState.loadAssistantSession.mockResolvedValue(
      sess([
        { id: "u1", role: "user", content: "可以", page: "ch:prose" },
        {
          id: "m30",
          role: "event",
          content: "",
          page: "ch:prose",
          cardKind: "gate",
          status: "done",
          payload: {
            authorization_card: {
              gateId: "7b47",
              preview: { tool: "add_chapter", args: { volume_ref: "vol-1", title: "落定" } },
              humanOnly: false,
              reason: "默认档每写必确认",
            },
          },
        },
      ]),
    );
    render(<Aui2Dock projectId="p1" page="工作台 · 章节" scope={SCOPE} />);
    // 旧回放分支只认「assistant+pending_gate」——真实落库从未有过该形状，
    // 停车授权卡回放必静默消失（真机 12-12 实锤）。今起 canonical 行必须出卡。
    await waitFor(() =>
      expect(screen.getByText(/这张授权单已过期/)).toBeTruthy(),
    );
  });

  it("历史授权卡回放（legacy 审计行）：event+pending_gate 无 cardKind 同样渲染已失效卡", async () => {
    chatApiState.loadAssistantSession.mockResolvedValue(
      sess([
        {
          id: "m29",
          role: "event",
          content: "",
          page: "ch:prose",
          cardKind: "",
          status: "streaming",
          payload: {
            pending_gate: {
              gate_id: "g9",
              tool: "add_chapter",
              preview: { tool: "add_chapter", args: { volume_ref: "vol-1" } },
              human_only: false,
            },
          },
        },
      ]),
    );
    render(<Aui2Dock projectId="p1" page="工作台 · 章节" scope={SCOPE} />);
    await waitFor(() =>
      expect(screen.getByText(/这张授权单已过期/)).toBeTruthy(),
    );
  });

  it("收口拉平：实况丢 permission_required 事件，onDone 后按会话档案补出已失效授权卡（tasks.md 5.1 钉）", async () => {
    // 初始回放为空线程；实况流被吞卡后，会话档案才出现 canonical 授权卡行
    chatApiState.loadAssistantSession.mockResolvedValue(sess([]));
    render(<Aui2Dock projectId="p1" page="工作台 · 章节" scope={SCOPE} />);
    await screen.findByTestId("aui2-dock");
    const sse = captureStream();
    fireEvent.click(screen.getByTestId("aui2-chip-draft_volume_expand"));
    await waitFor(() => expect(chatApiState.streamAssistantChat).toHaveBeenCalled());
    // 实况流丢卡：只有 run_start/run_end，permission_required 从未到达
    sse.drive({ type: "run_start", runId: "r-rc" });
    // 档案里服务端已落库该卡（_consume 正常落库、实况却被吞——真机场景同构）
    chatApiState.loadAssistantSession.mockResolvedValue(
      sess([
        { id: "u1", role: "user", content: "可以", page: "ch:prose" },
        {
          id: "m30",
          role: "event",
          content: "",
          page: "ch:prose",
          cardKind: "gate",
          status: "done",
          payload: {
            authorization_card: {
              gateId: "g-rc1",
              preview: { tool: "add_chapter", args: { volume_ref: "vol-1", title: "落定" } },
              humanOnly: false,
              reason: "默认档每写必确认",
            },
          },
        },
      ]),
    );
    sse.done();
    // 收口对账拉平后：档案里的授权卡以已失效态补进对话流
    await waitFor(() =>
      expect(screen.getByText(/这张授权单已过期/)).toBeTruthy(),
    );
  });

  it("收口拉平去重：live 已渲染同 gateId 授权卡时收口不重复补卡", async () => {
    // 初始回放为空线程；live 停车渲染活卡后，会话档案才出现同 gateId 行
    // （服务端 _consume 落库在事件下发之后——真实时序同构）
    chatApiState.loadAssistantSession.mockResolvedValue(sess([]));
    render(<Aui2Dock projectId="p1" page="工作台 · 章节" scope={SCOPE} />);
    await screen.findByTestId("aui2-dock");
    const sse = captureStream();
    fireEvent.click(screen.getByTestId("aui2-chip-draft_volume_expand"));
    await waitFor(() => expect(chatApiState.streamAssistantChat).toHaveBeenCalled());
    // 实况正常到达：live 渲染活卡面（无 expired 文案）
    sse.drive({
      type: "permission_required",
      gateId: "g-dup",
      preview: { tool: "add_chapter", args: { volume_ref: "vol-1" } },
      humanOnly: false,
    });
    await waitFor(() =>
      expect(screen.getByTestId("aui2-auth-card")).toBeTruthy(),
    );
    // 初始装载已完成（活卡就位＋容量条更新过一轮）——此后换档案 mock 才不影响装载
    await new Promise((r) => setTimeout(r, 50));
    // 档案出现同 gateId 行（收口拉平将读到的服务端状态）
    chatApiState.loadAssistantSession.mockResolvedValue(
      sess([
        {
          id: "m30",
          role: "event",
          content: "",
          page: "ch:prose",
          cardKind: "gate",
          status: "done",
          payload: {
            authorization_card: {
              gateId: "g-dup",
              preview: { tool: "add_chapter", args: { volume_ref: "vol-1" } },
              humanOnly: false,
              reason: "默认档每写必确认",
            },
          },
        },
      ]),
    );
    sse.done();
    // 收口拉平按 gateId 去重——档案同卡不补：不出现「已过期」翻面，
    // auth 卡仍恰一张且带活按钮
    await waitFor(() =>
      expect(chatApiState.loadAssistantSession.mock.calls.length).toBeGreaterThanOrEqual(2),
    );
    await new Promise((r) => setTimeout(r, 100));
    const authCards = screen.queryAllByTestId("aui2-auth-card");
    expect(authCards).toHaveLength(1);
    expect(screen.queryByText(/这张授权单已过期/)).toBeNull();
    expect(screen.getByTestId("aui2-gate-approve")).toBeTruthy();
  });

  it("错误收尾上抛流式结束（保留已产出由 e2e 真浏览器钉——jsdom 不渲染 live 文本气泡）", async () => {    const onStreamingChange = vi.fn();
    render(
      <Aui2Dock projectId="p1" page="工作台 · 卷纲" scope={SCOPE} onStreamingChange={onStreamingChange} />,
    );
    await screen.findByTestId("aui2-dock");
    const sse = captureStream();
    fireEvent.click(screen.getByTestId("aui2-chip-draft_volume_expand"));
    await waitFor(() => expect(chatApiState.streamAssistantChat).toHaveBeenCalled());
    sse.drive({ type: "narration", text: "已产出的一段。" });
    sse.fail("模型连接失败");
    // 契约：开始 true → 终态 false（树锁定守卫依据）；过程不崩
    await waitFor(() => expect(onStreamingChange).toHaveBeenLastCalledWith(false));
    expect(onStreamingChange).toHaveBeenCalledWith(true);
  });
});

describe("思考泡泡点开贴最新一行（c-agent-thinking-scroll-latest）", () => {
  // jsdom 无布局：给思考正文补 scrollHeight/clientHeight/scrollTop，让贴底行为可断言
  const proto = window.HTMLElement.prototype;
  const saved = {
    scrollHeight: Object.getOwnPropertyDescriptor(proto, "scrollHeight"),
    clientHeight: Object.getOwnPropertyDescriptor(proto, "clientHeight"),
    scrollTop: Object.getOwnPropertyDescriptor(proto, "scrollTop"),
  };
  const tops = new WeakMap<Element, number>();
  const isThinkBody = (el: Element) =>
    (el as HTMLElement).dataset.testid === "chat-proc-thinking-body";

  beforeAll(() => {
    Object.defineProperty(proto, "scrollHeight", {
      configurable: true,
      get(this: HTMLElement) {
        return isThinkBody(this) ? 400 + (this.textContent?.length ?? 0) : 0;
      },
    });
    Object.defineProperty(proto, "clientHeight", {
      configurable: true,
      get(this: HTMLElement) {
        return isThinkBody(this) ? 260 : 0;
      },
    });
    Object.defineProperty(proto, "scrollTop", {
      configurable: true,
      get(this: HTMLElement) {
        return tops.get(this) ?? 0;
      },
      set(this: HTMLElement, v: number) {
        tops.set(this, v);
      },
    });
  });

  afterAll(() => {
    for (const k of ["scrollHeight", "clientHeight", "scrollTop"] as const) {
      const d = saved[k];
      if (d) Object.defineProperty(proto, k, d);
      else delete (proto as unknown as Record<string, unknown>)[k];
    }
  });

  it("点开历史思考即滚到最新一行（不停在开头）", async () => {
    chatApiState.loadAssistantSession.mockResolvedValue(
      sess([
        { id: "u1", role: "user", content: "想想", page: "ch:og" },
        {
          id: "a1",
          role: "assistant",
          content: "好了。",
          page: "ch:og",
          payload: { process: [{ kind: "thinking", text: "第一段\n第二段\n第三段" }] },
        },
      ]),
    );
    render(<Aui2Dock projectId="p1" page="工作台 · 卷纲" scope={SCOPE} />);
    await waitFor(() => expect(screen.getByText("好了。")).toBeTruthy());
    fireEvent.click(screen.getByText("思考过程"));
    const body = await screen.findByTestId("chat-proc-thinking-body");
    await waitFor(() => expect(body.scrollTop).toBe(body.scrollHeight));
  });

  it("流式中跟最新；作家往上翻读旧内容后不再抢滚动", async () => {
    render(<Aui2Dock projectId="p1" page="工作台 · 卷纲" scope={SCOPE} />);
    await screen.findByTestId("aui2-dock");
    const sse = captureStream();
    fireEvent.click(screen.getByTestId("aui2-chip-draft_volume_expand"));
    await waitFor(() => expect(chatApiState.streamAssistantChat).toHaveBeenCalled());
    sse.drive({ type: "thinking", text: "第一段" });
    await screen.findByTestId("chat-proc-thinking");
    fireEvent.click(screen.getByText("思考中"));
    const body = await screen.findByTestId("chat-proc-thinking-body");
    await waitFor(() => expect(body.scrollTop).toBe(body.scrollHeight));

    // 新输出继续贴底
    sse.drive({ type: "thinking", text: "第一段\n第二段" });
    await waitFor(() => expect(body.scrollTop).toBe(body.scrollHeight));

    // 作家往上翻：贴底关掉，后续增量不再拽回
    tops.set(body, 10);
    fireEvent.scroll(body);
    sse.drive({ type: "thinking", text: "第一段\n第二段\n第三段" });
    await waitFor(() => expect(body.textContent).toContain("第三段"));
    expect(body.scrollTop).toBe(10);
  });
});

describe("AuiErrorBoundary 崩溃兜底", () => {
  // 屏蔽 React 的 error boundary 控制台报错噪音（测试自己断言 UI 态）
  beforeEach(() => {
    vi.spyOn(console, "error").mockImplementation(() => {});
  });

  it("渲染异常降级为错误提示＋重试入口，重试后 children 重新挂载", async () => {
    const { AuiErrorBoundary } = await import("@/components/novel/chat/AuiErrorBoundary");
    let boom = true;
    function Child() {
      if (boom) throw new Error("渲染炸了");
      return <div data-testid="child-ok">恢复正常</div>;
    }
    render(
      <AuiErrorBoundary>
        <Child />
      </AuiErrorBoundary>,
    );
    expect(screen.getByTestId("aui2-error-boundary")).toBeTruthy();
    expect(screen.getByText(/渲染炸了/)).toBeTruthy();
    // 重试＝重置边界态（children 重新挂载→dock 历史重装载）
    boom = false;
    fireEvent.click(screen.getByTestId("aui2-error-retry"));
    await waitFor(() => expect(screen.getByTestId("child-ok")).toBeTruthy());
    expect(screen.queryByTestId("aui2-error-boundary")).toBeNull();
  });
});

describe("系统提示类 gate（no_key 引导）", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    chatApiState.loadAssistantSession.mockResolvedValue(sess());
    chatApiState.stopAssistantRun.mockResolvedValue(undefined);
  });

  it("no_key gate 渲染引导语话术，SHALL NOT 渲染成空授权卡", async () => {
    render(<Aui2Dock projectId="p1" page="工作台 · 卷纲" scope={SCOPE} />);
    await screen.findByTestId("aui2-dock");
    const sse = captureStream();
    fireEvent.click(screen.getByTestId("aui2-chip-draft_volume_expand"));
    await waitFor(() => expect(chatApiState.streamAssistantChat).toHaveBeenCalled());
    sse.drive({
      type: "gate",
      reason: "no_key",
      message: "这本书还没绑定 AI 模型——到设定 · AI 模型配置绑一次就能开跑。",
    });
    await waitFor(() =>
      expect(screen.getByText(/这本书还没绑定 AI 模型/)).toBeTruthy(),
    );
    // 无 gateId 无 preview：不渲染授权卡（空 {} 卡是 2026-11-17 实锤回归）
    expect(screen.queryByTestId("aui2-auth-card")).toBeNull();
  });
});

describe("写授权卡（permission_required 事件）", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    chatApiState.loadAssistantSession.mockResolvedValue(sess());
    chatApiState.approveGate.mockResolvedValue({ ok: true });
  });

  it("permission_required 事件渲染授权卡（人话摘要，不摊裸 JSON）", async () => {
    render(<Aui2Dock projectId="p1" page="工作台 · 卷纲" scope={SCOPE} />);
    await screen.findByTestId("aui2-dock");
    const sse = captureStream();
    fireEvent.click(screen.getByTestId("aui2-chip-draft_volume_expand"));
    await waitFor(() => expect(chatApiState.streamAssistantChat).toHaveBeenCalled());
    sse.drive({
      type: "permission_required",
      gateId: "g9",
      preview: {
        tool: "confirm_chapter",
        args: { chapter_ref: "vol-1-ch-7" },
        summary: "确认章纲：第 1 卷 · 第 7 章",
      },
      humanOnly: false,
    });
    await screen.findByTestId("aui2-gate-approve");
    // 卡面给作家看人话（2026-11-21 实锤：裸 JSON 作家看不懂）；内部工具名不上卡面
    const card = screen.getByTestId("aui2-auth-card");
    expect(screen.getByTestId("gate-preview-summary").textContent).toContain(
      "确认章纲：第 1 卷 · 第 7 章",
    );
    expect(card.textContent).not.toContain("confirm_chapter");
    expect(card.querySelector("details.cd-raw")).toBeNull();
  });

  it("旧形状 preview（无 changes/summary）收进折叠，默认不展开", async () => {
    render(<Aui2Dock projectId="p1" page="工作台 · 卷纲" scope={SCOPE} />);
    await screen.findByTestId("aui2-dock");
    const sse = captureStream();
    fireEvent.click(screen.getByTestId("aui2-chip-draft_volume_expand"));
    await waitFor(() => expect(chatApiState.streamAssistantChat).toHaveBeenCalled());
    sse.drive({
      type: "permission_required",
      gateId: "g10",
      preview: { tool: "legacy_write", args: { foo: "bar" } },
      humanOnly: false,
    });
    await screen.findByTestId("aui2-gate-approve");
    const raw = screen.getByTestId("aui2-auth-card").querySelector("details.cd-raw");
    expect(raw).not.toBeNull();
    expect((raw as HTMLDetailsElement).open).toBe(false);
    expect(raw!.textContent).toContain("看看这一步要改什么");
  });
});

describe("停止/打断（openworker 语义）", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    chatApiState.loadAssistantSession.mockResolvedValue(sess());
    chatApiState.setPermissionTier.mockResolvedValue(undefined);
    chatApiState.approveGate.mockResolvedValue({ ok: true });
  });

  it("停止钮点击走 stop 端点（协同取消主路径，不本地断流）", async () => {
    chatApiState.stopAssistantRun.mockResolvedValue(undefined);
    render(<Aui2Dock projectId="p1" page="工作台 · 卷纲" scope={SCOPE} />);
    await screen.findByTestId("aui2-dock");
    const sse = captureStream();
    fireEvent.click(screen.getByTestId("aui2-chip-draft_volume_expand"));
    await waitFor(() => expect(chatApiState.streamAssistantChat).toHaveBeenCalled());
    // 发送键翻方框停止键（输入框内，原顶栏「停止」退役）
    await waitFor(() => expect(stopBtnInSender()).toBeTruthy());
    fireEvent.click(stopBtnInSender()!);
    await waitFor(() =>
      expect(chatApiState.stopAssistantRun).toHaveBeenCalledWith("p1", expect.any(String)),
    );
    // 服务端协同取消 → 流收口 → 停止键翻回发送键（本地 abort 不触发）
    sse.done();
    await waitFor(() => expect(stopBtnInSender()).toBeNull());
  });
});

describe("Aui2Dock 复制对话（c-chat-copy）", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    chatApiState.loadAssistantSession.mockResolvedValue(sess());
    chatApiState.setPermissionTier.mockResolvedValue(undefined);
    chatApiState.approveGate.mockResolvedValue({ ok: true });
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText: vi.fn().mockResolvedValue(undefined) },
      configurable: true,
    });
  });

  it("点击复制：当前会话全量消息拼 Markdown 进剪贴板，按钮翻「已复制 ✓」", async () => {
    chatApiState.loadAssistantSession.mockResolvedValue(
      sess([
        { id: "m1", role: "user", content: "帮我铺卷", page: "volume" },
        { id: "m2", role: "assistant", content: "铺好了。", page: "volume" },
      ]),
    );
    render(<Aui2Dock projectId="p1" page="工作台 · 卷纲" scope={SCOPE} />);
    await waitFor(() => expect(screen.getByText("铺好了。")).toBeTruthy());
    fireEvent.click(screen.getByTestId("chat-copy-all"));
    await waitFor(() =>
      expect(navigator.clipboard.writeText).toHaveBeenCalledWith("**我**\n\n帮我铺卷\n\n**助手**\n\n铺好了。"),
    );
    await waitFor(() => expect(screen.getByTestId("chat-copy-all").textContent).toContain("已复制"));
    // 连点：上一轮倒计时被清掉重排（copyResetRef 分支），文案保持已复制
    fireEvent.click(screen.getByTestId("chat-copy-all"));
    await waitFor(() => expect(navigator.clipboard.writeText).toHaveBeenCalledTimes(2));
    expect(screen.getByTestId("chat-copy-all").textContent).toContain("已复制");
  });

  it("空会话不写剪贴板（无可用行），按钮文案不动", async () => {
    render(<Aui2Dock projectId="p1" page="工作台 · 卷纲" scope={SCOPE} />);
    await screen.findByTestId("aui2-dock");
    fireEvent.click(screen.getByTestId("chat-copy-all"));
    await waitFor(() => expect(screen.getByTestId("chat-copy-all").textContent).toContain("复制对话"));
    expect(navigator.clipboard.writeText).not.toHaveBeenCalled();
  });

  it("剪贴板不可写静默还原（不弹错不打断），文案还原", async () => {
    chatApiState.loadAssistantSession.mockResolvedValue(
      sess([{ id: "m1", role: "user", content: "帮我铺卷", page: "volume" }]),
    );
    render(<Aui2Dock projectId="p1" page="工作台 · 卷纲" scope={SCOPE} />);
    await waitFor(() => expect(screen.getByText("帮我铺卷")).toBeTruthy());
    (navigator.clipboard.writeText as ReturnType<typeof vi.fn>).mockRejectedValueOnce(
      new Error("blocked"),
    );
    fireEvent.click(screen.getByTestId("chat-copy-all"));
    await waitFor(() => expect(navigator.clipboard.writeText).toHaveBeenCalled());
    expect(screen.getByTestId("chat-copy-all").textContent).toContain("复制对话");
    expect(screen.getByTestId("chat-copy-all").textContent).not.toContain("已复制");
  });
});

describe("Aui2Dock tool_hint 一次性（c-agent-writing-flow-context）", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    chatApiState.loadAssistantSession.mockResolvedValue(sess());
    chatApiState.setPermissionTier.mockResolvedValue(undefined);
    chatApiState.approveGate.mockResolvedValue({ ok: true });
  });

  it("chip 触发只对紧随那条消息携带 hint；后续自由文本不重放旧工具", async () => {
    const { rerender } = render(
      <Aui2Dock projectId="p1" page="工作台 · 卷纲" scope={SCOPE} />,
    );
    await screen.findByTestId("aui2-dock");
    const sse = captureStream();
    // 第一次：chip 触发（卷纲体检——零必填工具照旧 prime；铺这一卷已改 no_prime
    // 不发 hint，见「chips tool_hint 契约」组）→ tool_hint 随本次发送携带
    fireEvent.click(screen.getByTestId("aui2-chip-check_consistency"));
    await waitFor(() => expect(chatApiState.streamAssistantChat).toHaveBeenCalledTimes(1));
    expect(chatApiState.streamAssistantChat.mock.calls[0][1]).toMatchObject({
      tool_hint: { tool: "check_consistency" },
    });
    sse.done();
    await waitFor(() => expect(stopBtnInSender()).toBeNull());
    // 第二次：自由文本（autoAsk 同条 onSubmit 链）→ 读走即清，旧 hint 不得重放
    rerender(
      <Aui2Dock
        projectId="p1"
        page="工作台 · 卷纲"
        scope={SCOPE}
        autoAsk={{ seq: 1, message: "规划下一章" }}
      />,
    );
    await waitFor(() => expect(chatApiState.streamAssistantChat).toHaveBeenCalledTimes(2));
    const second = chatApiState.streamAssistantChat.mock.calls[1][1] as {
      message?: string;
      tool_hint?: unknown;
    };
    expect(second.message).toContain("规划下一章");
    expect(second.tool_hint).toBeUndefined();
  });
});

describe("Aui2Dock 流式缺尾复现（c-agent-narration-tail-loss）", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    chatApiState.loadAssistantSession.mockResolvedValue(sess());
    chatApiState.setPermissionTier.mockResolvedValue(undefined);
    chatApiState.approveGate.mockResolvedValue({ ok: true });
  });

  it("delta 欠覆盖时收口整段 narration 不得丢尾（生产实锤：显示缺 8 字尾）", async () => {
    const REPLY = "就一个卡点：第 7 章到底算完了没。正文 4,199 字、未归档。你说走哪条，我跟着动。";
    render(<Aui2Dock projectId="p1" page="工作台 · 卷纲" scope={SCOPE} />);
    await screen.findByTestId("aui2-dock");
    const sse = captureStream();
    fireEvent.click(screen.getByTestId("aui2-chip-draft_volume_expand"));
    await waitFor(() => expect(chatApiState.streamAssistantChat).toHaveBeenCalled());
    // 生产几何：delta 只流到「你说走」（欠覆盖），随后整段 narration 携带完整文本
    sse.drive({ type: "narration_delta", text: REPLY.slice(0, REPLY.length - 8) });
    sse.drive({ type: "narration", text: REPLY });
    sse.drive({ type: "run_end", runId: "r1", steps: 1, toolCalls: 0, degraded: false, error: "" });
    sse.done();
    await waitFor(() =>
      expect(chatApiState.streamAssistantChat.mock.calls.length > 0).toBeTruthy(),
    );
    // 渲染面（ChatAnywhere 消息 store）应含完整叙述
    const api = (chatApiState as unknown as {
      __lastUpdate?: { content: string };
    });
    void api;
    await waitFor(() => {
      const store = (
        screen.getByTestId("aui2-dock").ownerDocument
          ? document.body.textContent
          : ""
      ) as string;
      expect(store).toContain("你说走哪条，我跟着动。");
    });
  });
});

describe("Aui2Dock 流式过覆盖对账（c-agent-narration-tail-loss）", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    chatApiState.loadAssistantSession.mockResolvedValue(sess());
    chatApiState.setPermissionTier.mockResolvedValue(undefined);
    chatApiState.approveGate.mockResolvedValue({ ok: true });
  });

  it("delta 过覆盖（哨兵前换行）时整段 narration 不重挂——文本不翻倍", async () => {
    const REPLY = "就一个卡点：第 7 章到底算完了没。你说走哪条，我跟着动。";
    render(<Aui2Dock projectId="p1" page="工作台 · 卷纲" scope={SCOPE} />);
    await screen.findByTestId("aui2-dock");
    const sse = captureStream();
    fireEvent.click(screen.getByTestId("aui2-chip-draft_volume_expand"));
    await waitFor(() => expect(chatApiState.streamAssistantChat).toHaveBeenCalled());
    // 生产几何：delta 覆盖到哨兵前（含换行——过覆盖），整段 narration＝纯叙述
    sse.drive({ type: "narration_delta", text: REPLY + "\n" });
    sse.drive({ type: "narration", text: REPLY });
    sse.drive({ type: "run_end", runId: "r2", steps: 1, toolCalls: 0, degraded: false, error: "" });
    sse.done();
    await waitFor(() => expect(stopBtnInSender()).toBeNull());
    const body = document.body.textContent || "";
    const hits = body.split("你说走哪条").length - 1;
    expect(hits).toBe(1);
  });
});

describe("Aui2Dock 工具步叙述入账（c-agent-narration-persist）", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    chatApiState.loadAssistantSession.mockResolvedValue(sess());
    chatApiState.approveGate.mockResolvedValue({ ok: true });
  });

  it("工具步整段 narration 不重复上屏（delta 段按步重置）", async () => {
    render(<Aui2Dock projectId="p1" page="工作台 · 卷纲" scope={SCOPE} />);
    await screen.findByTestId("aui2-dock");
    const sse = captureStream();
    fireEvent.click(screen.getByTestId("aui2-chip-draft_volume_expand"));
    await waitFor(() => expect(chatApiState.streamAssistantChat).toHaveBeenCalled());
    // 生产几何：工具步叙述 delta 后跟整段 narration（落库口径），随后 step_end、
    // 下一模型步再流 delta＋收口整段——收口段不得被上一步的 delta 尾巴带偏翻倍。
    sse.drive({ type: "narration_delta", text: "第一段叙述。" });
    sse.drive({ type: "narration", text: "第一段叙述。" });
    sse.drive({
      type: "step_end",
      tool: "read_settings",
      stepId: "s-1",
      runId: "r3",
      resultNote: "（主线还没有内容）",
    });
    sse.drive({ type: "narration_delta", text: "第二段收口。" });
    sse.drive({ type: "narration", text: "第二段收口。" });
    sse.drive({ type: "run_end", runId: "r3", steps: 2, toolCalls: 1, degraded: false, error: "" });
    sse.done();
    await waitFor(() => expect(stopBtnInSender()).toBeNull());
    const body = document.body.textContent || "";
    expect(body.split("第一段叙述").length - 1).toBe(1);
    expect(body.split("第二段收口").length - 1).toBe(1);
  });

});

describe("Aui2Dock GateCard 字段级前后对比（c-agent-page-ops）", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    chatApiState.loadAssistantSession.mockResolvedValue(sess());
    chatApiState.setPermissionTier.mockResolvedValue(undefined);
    chatApiState.approveGate.mockResolvedValue({ ok: true });
  });

  it("preview 带 changes 时渲染字段前后人话行（默认缩减、长值可展开看全文）", async () => {
    render(<Aui2Dock projectId="p1" page="工作台 · 卷纲" scope={SCOPE} />);
    await screen.findByTestId("aui2-dock");
    const sse = captureStream();
    fireEvent.click(screen.getByTestId("aui2-chip-draft_volume_expand"));
    await waitFor(() => expect(chatApiState.streamAssistantChat).toHaveBeenCalled());
    sse.drive({
      type: "permission_required",
      gateId: "g9",
      preview: {
        tool: "write_chapter_fields",
        entity: "chapter:vol-1-ch-7",
        changes: [
          { field: "challenge", label: "碰到的挑战", before: "旧挑战", after: "新挑战" },
          { field: "summary", label: "概要", before: "", after: "长".repeat(100) },
          { field: "characters", label: "出场角色", before: null, after: ["林七", "白鹤"] },
        ],
      },
      humanOnly: false,
      reason: "",
    });
    await waitFor(() => expect(screen.getByTestId("gate-preview-fields")).toBeTruthy());
    const fields = screen.getByTestId("gate-preview-fields");
    expect(fields.textContent).toContain("碰到的挑战");
    expect(fields.textContent).toContain("旧挑战");
    expect(fields.textContent).toContain("新挑战");
    // 默认缩减：空值/超长截断/非字符串值都不出 [object Object]
    expect(fields.textContent).toContain("（空）");
    expect(fields.textContent).toContain("…");
    expect(fields.textContent).toContain('["林七","白鹤"]');
    expect(fields.textContent).not.toContain("[object Object]");
    // 推送缩减、点开看全文（boss 2026-11-21）：只有长值字段有展开钮，
    // 展开见全文、收起回缩减
    expect(screen.getAllByTestId("gate-preview-expand")).toHaveLength(1);
    expect(fields.textContent).not.toContain("长".repeat(100));
    fireEvent.click(screen.getByTestId("gate-preview-expand"));
    await waitFor(() => expect(fields.textContent).toContain("长".repeat(100)));
    expect(screen.getByTestId("gate-preview-expand").textContent).toBe("收起");
    fireEvent.click(screen.getByTestId("gate-preview-expand"));
    await waitFor(() =>
      expect(screen.getByTestId("gate-preview-expand").textContent).toBe("展开全部"),
    );
    expect(fields.textContent).not.toContain("长".repeat(100));
  });
});

describe("Aui2Dock pageUnsaved 上行时效（c-agent-page-ops review P1）", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    chatApiState.loadAssistantSession.mockResolvedValue(sess());
    chatApiState.setPermissionTier.mockResolvedValue(undefined);
    chatApiState.approveGate.mockResolvedValue({ ok: true });
  });

  it("pageUnsaved 变更后随下一条消息上行（旧闭包会把 dirty 快照留在装载时刻）", async () => {
    const { rerender } = render(
      <Aui2Dock projectId="p1" page="工作台 · 卷纲" scope={SCOPE} pageUnsaved={[]} />,
    );
    await screen.findByTestId("aui2-dock");
    const sse = captureStream();
    rerender(
      <Aui2Dock
        projectId="p1"
        page="工作台 · 卷纲"
        scope={SCOPE}
        pageUnsaved={["设定面板"]}
      />,
    );
    fireEvent.click(screen.getByTestId("aui2-chip-draft_volume_expand"));
    await waitFor(() => expect(chatApiState.streamAssistantChat).toHaveBeenCalled());
    const body = chatApiState.streamAssistantChat.mock.calls[0][1] as {
      page_state?: { unsaved: string[] };
    };
    expect(body.page_state?.unsaved).toEqual(["设定面板"]);
    void sse;
  });
});

describe("Aui2Dock page_state.prose_text 上行（c-agent-prose-checks）", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    chatApiState.loadAssistantSession.mockResolvedValue(sess());
    chatApiState.setPermissionTier.mockResolvedValue(undefined);
    chatApiState.approveGate.mockResolvedValue({ ok: true });
  });

  it("getPageProse 变更后随下一条消息上行（发送时刻取值，不用装载时旧闭包）", async () => {
    const { rerender } = render(
      <Aui2Dock projectId="p1" page="工作台 · 卷纲" scope={SCOPE} getPageProse={() => ""} />,
    );
    await screen.findByTestId("aui2-dock");
    const sse = captureStream();
    rerender(
      <Aui2Dock
        projectId="p1"
        page="工作台 · 卷纲"
        scope={SCOPE}
        getPageProse={() => "第一段。\n第二段。"}
      />,
    );
    fireEvent.click(screen.getByTestId("aui2-chip-draft_volume_expand"));
    await waitFor(() => expect(chatApiState.streamAssistantChat).toHaveBeenCalled());
    const body = chatApiState.streamAssistantChat.mock.calls[0][1] as {
      page_state?: { unsaved?: string[]; prose_text?: string };
    };
    expect(body.page_state?.prose_text).toBe("第一段。\n第二段。");
    void sse;
  });

  it("getPageProse 缺省/空串→page_state 不带 prose_text", async () => {
    render(<Aui2Dock projectId="p1" page="工作台 · 卷纲" scope={SCOPE} />);
    await screen.findByTestId("aui2-dock");
    const sse = captureStream();
    fireEvent.click(screen.getByTestId("aui2-chip-draft_volume_expand"));
    await waitFor(() => expect(chatApiState.streamAssistantChat).toHaveBeenCalled());
    const body = chatApiState.streamAssistantChat.mock.calls[0][1] as {
      page_state?: { unsaved?: string[]; prose_text?: string };
    };
    expect(body.page_state?.prose_text).toBeUndefined();
    void sse;
  });
});

describe("Aui2Dock 底栏控制条（c-agent-thinking-bubbles）", () => {
  it("默认本书模型＋思考默认开；换模型/关思考后请求带覆盖对与 thinking:false", async () => {
    render(<Aui2Dock projectId="p1" page="工作台 · 卷纲" scope={SCOPE} />);
    await screen.findByTestId("aui2-dock");
    // 模型 pill 默认显示本书模型；思考 pill 默认开
    expect(screen.getByTestId("ai-model-select").textContent).toContain("deepseek-flash");
    const think = screen.getByTestId("aui2-think-pill");
    expect(think.getAttribute("aria-pressed")).toBe("true");

    // 换到 qwen-max + 关思考
    fireEvent.click(screen.getByTestId("ai-model-select"));
    fireEvent.click(await screen.findByText("qwen-max"));
    fireEvent.click(think);
    expect(think.getAttribute("aria-pressed")).toBe("false");

    const sse = captureStream();
    fireEvent.click(screen.getByTestId("aui2-chip-draft_volume_expand"));
    await waitFor(() => expect(chatApiState.streamAssistantChat).toHaveBeenCalled());
    const body = chatApiState.streamAssistantChat.mock.calls[0][1] as Record<string, unknown>;
    expect(body.api_config_id).toBe("cfg2");
    expect(body.model).toBe("qwen-max");
    expect(body.thinking).toBe(false);
    void sse;
  });

  it("选回本书模型不带覆盖对；思考开关按线程记住（切回仍关）", async () => {
    const first = render(<Aui2Dock projectId="p1" page="工作台 · 卷纲" scope={SCOPE} />);
    await screen.findByTestId("aui2-dock");
    // 先换出去再选回本书模型
    fireEvent.click(screen.getByTestId("ai-model-select"));
    fireEvent.click(await screen.findByText("qwen-max"));
    fireEvent.click(screen.getByTestId("ai-model-select"));
    fireEvent.click(await screen.findByText("deepseek-flash"));
    // 关思考（记住）
    fireEvent.click(screen.getByTestId("aui2-think-pill"));
    const sse = captureStream();
    fireEvent.click(screen.getByTestId("aui2-chip-draft_volume_expand"));
    await waitFor(() => expect(chatApiState.streamAssistantChat).toHaveBeenCalled());
    const body = chatApiState.streamAssistantChat.mock.calls[0][1] as Record<string, unknown>;
    expect(body.api_config_id).toBeUndefined();
    expect(body.model).toBeUndefined();
    expect(body.thinking).toBe(false);
    void sse;

    // 重新挂载（模拟切页回来）：按线程记忆恢复关
    first.unmount();
    render(<Aui2Dock projectId="p1" page="工作台 · 卷纲" scope={SCOPE} />);
    await screen.findByTestId("aui2-dock");
    await waitFor(() =>
      expect(screen.getByTestId("aui2-think-pill").getAttribute("aria-pressed")).toBe("false"),
    );
  });
});

describe("Aui2Dock 过程泡泡（思考/工具各自独立）", () => {
  it("工具调用一张单行卡；step_end 原位更新；正文不混 ● tool 行", async () => {
    render(<Aui2Dock projectId="p1" page="工作台 · 卷纲" scope={SCOPE} />);
    await screen.findByTestId("aui2-dock");
    const sse = captureStream();
    fireEvent.click(screen.getByTestId("aui2-chip-draft_volume_expand"));
    await waitFor(() => expect(chatApiState.streamAssistantChat).toHaveBeenCalled());

    sse.drive({ type: "step_start", stepId: "s1", tool: "read_settings", label: "先读主线" });
    const card = await screen.findByTestId("chat-proc-tool");
    expect(card.textContent).toContain("read_settings");
    expect(card.textContent).toContain("先读主线");

    sse.drive({
      type: "step_end",
      stepId: "s1",
      tool: "read_settings",
      resultNote: "主线还没写",
      ok: true,
      apiCalls: [
        { op: "assistant_step", model: "m", ms: 12, tokens_in: 1, tokens_out: 2, ok: true },
      ],
    });
    await waitFor(() =>
      expect(screen.getByTestId("chat-proc-tool").textContent).toContain("主线还没写"),
    );
    // 原位更新，不新起第二张卡
    expect(screen.getAllByTestId("chat-proc-tool").length).toBe(1);
    // 默认单行：body 的「结果」不在 DOM，点开才出现
    expect(screen.queryByText("结果")).toBeNull();
    fireEvent.click(screen.getByText("read_settings"));
    await waitFor(() => expect(screen.getByText("结果")).toBeTruthy());
    expect(screen.getByText(/1 次 · assistant_step · m/)).toBeTruthy();

    sse.drive({ type: "narration", text: "看完了。" });
    await waitFor(() => expect(screen.getByText("看完了。")).toBeTruthy());
    expect(document.body.textContent).not.toContain("● read_settings");
  });

  it("历史回放：payload.process 生成同序思考/工具卡；旧 tool 行不再叠轨迹卡", async () => {
    chatApiState.loadAssistantSession.mockResolvedValue(
      sess([
        { id: "u1", role: "user", content: "看看主线", page: "ch:og" },
        {
          id: "a1",
          role: "assistant",
          content: "看完了。",
          page: "ch:og",
          payload: {
            process: [
              { kind: "thinking", text: "先看看" },
              {
                kind: "tool",
                stepId: "s1",
                tool: "read_settings",
                running: false,
                note: "主线还没写",
                ok: true,
              },
            ],
          },
        },
        { id: "t1", role: "tool", content: "read_settings ✓ — 主线还没写", page: "ch:og" },
      ]),
    );
    render(<Aui2Dock projectId="p1" page="工作台 · 卷纲" scope={SCOPE} />);
    await waitFor(() => expect(screen.getByText("看完了。")).toBeTruthy());

    expect(screen.getByTestId("chat-proc-thinking").textContent).toContain("思考过程");
    expect(screen.getByTestId("chat-proc-tool").textContent).toContain("read_settings");
    // 新回合的过程卡替代旧轨迹卡，不重复
    expect(screen.queryByTestId("chat-trace")).toBeNull();
    // 默认折叠，点开看全文
    expect(screen.queryByText("先看看")).toBeNull();
    fireEvent.click(screen.getByText("思考过程"));
    await waitFor(() => expect(screen.getByText("先看看")).toBeTruthy());
  });
});

describe("Aui2Dock 模型选择失效回退（c-agent-thinking-bubbles）", () => {
  it("localStorage 里的历史模型已不在清单 → 显示本书模型且请求不带覆盖对", async () => {
    window.localStorage.setItem("assistant:model:p1:vol", "cfgX::gone");
    render(<Aui2Dock projectId="p1" page="工作台 · 卷纲" scope={SCOPE} />);
    await screen.findByTestId("aui2-dock");
    await waitFor(() =>
      expect(screen.getByTestId("ai-model-select").textContent).toContain("deepseek-flash"),
    );
    const sse = captureStream();
    fireEvent.click(screen.getByTestId("aui2-chip-draft_volume_expand"));
    await waitFor(() => expect(chatApiState.streamAssistantChat).toHaveBeenCalled());
    const body = chatApiState.streamAssistantChat.mock.calls[0][1] as Record<string, unknown>;
    expect(body.api_config_id).toBeUndefined();
    expect(body.model).toBeUndefined();
    void sse;
  });
});

describe("Aui2Dock 过程泡泡边界（失败/打断/缺省）", () => {
  it("失败步显示「没成功」；无打算/结果时不可展开", async () => {
    render(<Aui2Dock projectId="p1" page="工作台 · 卷纲" scope={SCOPE} />);
    await screen.findByTestId("aui2-dock");
    const sse = captureStream();
    fireEvent.click(screen.getByTestId("aui2-chip-draft_volume_expand"));
    await waitFor(() => expect(chatApiState.streamAssistantChat).toHaveBeenCalled());

    // 未先 step_start 的 step_end：补一条已完成卡；ok=false + 空 note
    sse.drive({ type: "step_end", stepId: "s1", tool: "read_settings", resultNote: "", ok: false });
    const card = await screen.findByTestId("chat-proc-tool");
    expect(card.textContent).toContain("read_settings");
    await waitFor(() => expect(card.textContent).toContain("没成功"));
    // 无详情 → 没有 body（点了也不出现「结果」）
    fireEvent.click(screen.getByText("read_settings"));
    expect(screen.queryByText("结果")).toBeNull();
  });

  it("运行中无 label 显示「正在执行…」；收口未完成标「被打断」", async () => {
    render(<Aui2Dock projectId="p1" page="工作台 · 卷纲" scope={SCOPE} />);
    await screen.findByTestId("aui2-dock");
    const sse = captureStream();
    fireEvent.click(screen.getByTestId("aui2-chip-draft_volume_expand"));
    await waitFor(() => expect(chatApiState.streamAssistantChat).toHaveBeenCalled());

    sse.drive({ type: "step_start", stepId: "s2", tool: "draft_volume_expand" });
    const card = await screen.findByTestId("chat-proc-tool");
    expect(card.textContent).toContain("正在执行…");
    sse.done();
    await waitFor(() => expect(screen.getByTestId("chat-proc-tool").textContent).toContain("被打断"));
  });

  it("流中断（onError）收口未完成步 → 「被打断」＋错误卡", async () => {
    render(<Aui2Dock projectId="p1" page="工作台 · 卷纲" scope={SCOPE} />);
    await screen.findByTestId("aui2-dock");
    const sse = captureStream();
    fireEvent.click(screen.getByTestId("aui2-chip-draft_volume_expand"));
    await waitFor(() => expect(chatApiState.streamAssistantChat).toHaveBeenCalled());
    sse.drive({ type: "step_start", stepId: "s3", tool: "read_settings" });
    await screen.findByTestId("chat-proc-tool");
    sse.fail("连接中断");
    await waitFor(() => expect(screen.getByTestId("chat-proc-tool").textContent).toContain("被打断"));
    expect(screen.getByTestId("chat-error")).toBeTruthy();
  });

  it("读类结果返回 JSON：单行头说人话，点开看原文", async () => {
    render(<Aui2Dock projectId="p1" page="工作台 · 卷纲" scope={SCOPE} />);
    await screen.findByTestId("aui2-dock");
    const sse = captureStream();
    fireEvent.click(screen.getByTestId("aui2-chip-draft_volume_expand"));
    await waitFor(() => expect(chatApiState.streamAssistantChat).toHaveBeenCalled());
    sse.drive({ type: "step_start", stepId: "sj", tool: "read_settings", label: "先读主线" });
    sse.drive({
      type: "step_end",
      stepId: "sj",
      tool: "read_settings",
      resultNote: '{"fullstory": "林野是夜班巡护员"}',
      ok: true,
    });
    const card = await screen.findByTestId("chat-proc-tool");
    await waitFor(() => expect(card.textContent).toContain("已读取"));
    expect(card.textContent).not.toContain("fullstory");
    fireEvent.click(screen.getByText("read_settings"));
    await waitFor(() => expect(screen.getByText(/"fullstory"/)).toBeTruthy());
  });

  it("历史 process 有 running 项 → 回放标「被打断」", async () => {
    chatApiState.loadAssistantSession.mockResolvedValue(
      sess([
        { id: "u1", role: "user", content: "铺一下", page: "ch:og" },
        {
          id: "a1",
          role: "assistant",
          content: "好。",
          page: "ch:og",
          payload: {
            process: [
              { kind: "tool", stepId: "s1", tool: "draft_volume_expand", running: true },
            ],
          },
        },
      ]),
    );
    render(<Aui2Dock projectId="p1" page="工作台 · 卷纲" scope={SCOPE} />);
    await waitFor(() => expect(screen.getByText("好。")).toBeTruthy());
    expect(screen.getByTestId("chat-proc-tool").textContent).toContain("被打断");
    // 进度行不得把被打断的回合谎报成「完成」
    const status = screen.getByTestId("chat-trace-status");
    expect(status.textContent).toContain("已停止");
    expect(status.textContent).toContain("1 步");
  });

  it("历史 process 为空/形状不对 → 不生成过程卡", async () => {
    chatApiState.loadAssistantSession.mockResolvedValue(
      sess([
        { id: "u1", role: "user", content: "看看", page: "ch:og" },
        {
          id: "a1",
          role: "assistant",
          content: "看完了。",
          page: "ch:og",
          payload: { process: [null, { kind: "thinking", text: " " }, { kind: "tool" }, { kind: "x" }] },
        },
        { id: "a2", role: "assistant", content: "还是空的。", page: "ch:og", payload: { process: [] } },
      ]),
    );
    render(<Aui2Dock projectId="p1" page="工作台 · 卷纲" scope={SCOPE} />);
    await waitFor(() => expect(screen.getByText("还是空的。")).toBeTruthy());
    expect(screen.queryByTestId("chat-proc-thinking")).toBeNull();
    expect(screen.queryByTestId("chat-proc-tool")).toBeNull();
  });
});

describe("Aui2Dock 底栏空模型兜底", () => {
  it("没有可用模型配置 → 「未配模型」禁用 pill；本书模型不在清单 → 显示「选模型」", async () => {
    const originalOptions = modelState.options;
    try {
      modelState.options = [];
      const first = render(<Aui2Dock projectId="p1" page="工作台 · 卷纲" scope={SCOPE} />);
      await screen.findByTestId("aui2-dock");
      expect(screen.getByText("未配模型")).toBeTruthy();
      first.unmount();

      modelState.options = originalOptions;
      modelState.currentConfigId = "cfgX";
      modelState.currentModel = "gone";
      render(<Aui2Dock projectId="p1" page="工作台 · 卷纲" scope={SCOPE} />);
      await screen.findByTestId("aui2-dock");
      await waitFor(() =>
        expect(screen.getByTestId("ai-model-select").textContent).toContain("选模型"),
      );
    } finally {
      modelState.options = originalOptions;
      modelState.currentConfigId = "cfg1";
      modelState.currentModel = "deepseek-flash";
    }
  });
});

describe("Aui2Dock 任务计划卡（c-agent-action-contract）", () => {
  it("历史 plan 快照按最近一条恢复：四态、未完成数、计划卡唯一", async () => {
    const p1 = {
      id: "pl1",
      items: [{ id: "a", title: "主线前提", status: "done" }],
    };
    const p2 = {
      id: "pl1",
      items: [
        { id: "a", title: "主线前提", status: "done" },
        { id: "b", title: "主角陆沉", status: "active" },
        { id: "c", title: "卷一开头", status: "pending" },
        { id: "d", title: "旧版主线对照", status: "failed" },
      ],
      note: "卷一开头是正文——对话不代笔，去正文页走写作流。",
    };
    chatApiState.loadAssistantSession.mockResolvedValue(
      sess([
        { id: "u1", role: "user", content: "三件事", page: "chapter" },
        { id: "e1", role: "event", content: "", cardKind: "plan", payload: { plan: p1 }, page: "chapter" },
        { id: "e2", role: "event", content: "", cardKind: "plan", payload: { plan: p2 }, page: "chapter" },
      ]),
    );
    render(<Aui2Dock projectId="p1" page="工作台 · 章节" scope={SCOPE} />);
    await waitFor(() => expect(screen.getByTestId("chat-plan")).toBeTruthy());
    const cards = screen.getAllByTestId("chat-plan");
    expect(cards.length).toBe(1);
    const card = cards[0];
    expect(card.textContent).toContain("主角陆沉");
    expect(card.textContent).toContain("在做");
    expect(card.textContent).toContain("没做成");
    expect(card.textContent).toContain("还有 3 件没做");
    expect(card.querySelectorAll('[data-state="done"]').length).toBe(1);
    expect(card.querySelectorAll('[data-state="failed"]').length).toBe(1);
    expect(card.textContent).toContain("卷一开头是正文");
  });

  it("SSE plan 事件实时翻态；run_end 用最终快照与未完成计数", async () => {
    render(<Aui2Dock projectId="p1" page="工作台 · 卷纲" scope={SCOPE} />);
    await screen.findByTestId("aui2-dock");
    const sse = captureStream();
    fireEvent.click(screen.getByTestId("aui2-chip-draft_volume_expand"));
    await waitFor(() => expect(chatApiState.streamAssistantChat).toHaveBeenCalled());
    sse.drive({
      type: "plan",
      plan: {
        id: "pl2",
        items: [
          { id: "a", title: "主线前提", status: "done" },
          { id: "b", title: "主角陆沉", status: "active" },
        ],
      },
    });
    await waitFor(() => {
      const card = screen.getByTestId("chat-plan");
      expect(card.textContent).toContain("在做");
      expect(card.textContent).toContain("还有 1 件没做");
    });
    sse.drive({
      type: "run_end",
      plan: {
        id: "pl2",
        items: [
          { id: "a", title: "主线前提", status: "done" },
          { id: "b", title: "主角陆沉", status: "pending" },
        ],
      },
      planIncomplete: 1,
    });
    await waitFor(() => {
      const card = screen.getByTestId("chat-plan");
      expect(card.querySelectorAll('[data-state="active"]').length).toBe(0);
      expect(card.textContent).toContain("还有 1 件没做");
    });
  });
});

describe("Aui2Dock 过程进度行与工具参数（c-agent-process-progress）", () => {
  it("提交即运行中；工具执行/完成更新步数；收口停表；参数可展开", async () => {
    render(<Aui2Dock projectId="p1" page="工作台 · 卷纲" scope={SCOPE} />);
    await screen.findByTestId("aui2-dock");
    const sse = captureStream();
    fireEvent.click(screen.getByTestId("aui2-chip-draft_volume_expand"));
    await waitFor(() => expect(chatApiState.streamAssistantChat).toHaveBeenCalled());
    const status = await screen.findByTestId("chat-trace-status");
    expect(status.textContent).toContain("运行中");
    expect(status.textContent).toContain("第 1 步");
    expect(status.textContent).toContain("已等");

    sse.drive({ type: "step_start", stepId: "s1", tool: "read_settings", label: "先读主线" });
    await waitFor(() =>
      expect(screen.getByTestId("chat-trace-status").textContent).toContain(
        "正在执行 read_settings",
      ),
    );
    sse.drive({
      type: "step_end",
      stepId: "s1",
      tool: "read_settings",
      resultNote: "主线还没写",
      ok: true,
      args: { area: "premise" },
    });
    await waitFor(() =>
      expect(screen.getByTestId("chat-trace-status").textContent).toContain("第 2 步"),
    );
    // 工具参数：展开可见
    fireEvent.click(screen.getByText("read_settings"));
    await waitFor(() => expect(screen.getByText("参数")).toBeTruthy());
    expect(screen.getByText(/area/)).toBeTruthy();

    sse.done();
    await waitFor(() => {
      const t = screen.getByTestId("chat-trace-status").textContent || "";
      expect(t).toContain("完成");
      expect(t).toContain("1 步");
      expect(t).toContain("用时");
    });
  });

  it("纯正文回合：状态从「等待模型」切到「整理回答」", async () => {
    render(<Aui2Dock projectId="p1" page="工作台 · 卷纲" scope={SCOPE} />);
    await screen.findByTestId("aui2-dock");
    const sse = captureStream();
    fireEvent.click(screen.getByTestId("aui2-chip-draft_volume_expand"));
    await waitFor(() => expect(chatApiState.streamAssistantChat).toHaveBeenCalled());
    await waitFor(() =>
      expect(screen.getByTestId("chat-trace-status").textContent).toContain("等待模型"),
    );
    sse.drive({ type: "narration_delta", text: "我先把这一卷" });
    await waitFor(() =>
      expect(screen.getByTestId("chat-trace-status").textContent).toContain("整理回答"),
    );
  });

  it("回放：状态行只给完成步数（不伪造时长），参数照常可展开", async () => {
    chatApiState.loadAssistantSession.mockResolvedValue(
      sess([
        { id: "u1", role: "user", content: "看看主线", page: "ch:og" },
        {
          id: "a1",
          role: "assistant",
          content: "看完了。",
          page: "ch:og",
          payload: {
            process: [
              { kind: "thinking", text: "先看看" },
              {
                kind: "tool",
                stepId: "s1",
                tool: "read_settings",
                running: false,
                note: "主线还没写",
                ok: true,
                args: '{"area": "premise"}',
              },
            ],
          },
        },
      ]),
    );
    render(<Aui2Dock projectId="p1" page="工作台 · 卷纲" scope={SCOPE} />);
    await waitFor(() => expect(screen.getByText("看完了。")).toBeTruthy());
    const status = screen.getByTestId("chat-trace-status");
    expect(status.textContent).toContain("完成");
    expect(status.textContent).toContain("1 步");
    expect(status.textContent).not.toContain("用时");
    fireEvent.click(screen.getByText("read_settings"));
    await waitFor(() => expect(screen.getByText("参数")).toBeTruthy());
    expect(screen.getByText(/area/)).toBeTruthy();
  });

  it("live 计时每秒走表（组件单测）", async () => {
    vi.useFakeTimers();
    try {
      render(
        <TraceStatusCard
          data={{
            live: true,
            startedAt: Date.now(),
            stepCount: 0,
            stepNo: 1,
            current: "思考中",
          }}
        />,
      );
      expect(screen.getByText(/已等 0 秒/)).toBeTruthy();
      act(() => {
        vi.advanceTimersByTime(2000);
      });
      expect(screen.getByText(/已等 2 秒/)).toBeTruthy();
    } finally {
      vi.useRealTimers();
    }
  });
});

// chips tool_hint 契约（12-07 boss 实锤：起草主线空参 prime，draft_arc 必填
// action 被校验打回产「参数不符合格式」错误卡）：必填参数随 hint 走；no_prime
// 的 chips 不发 hint（参数要模型按书情现想），指令照发。
describe("Aui2Dock chips tool_hint 契约", () => {
  const ARC_SCOPE: ChatPageScope = {
    view: "advanced-settings",
    chapterRef: null,
    volumeSelId: null,
    emptyBook: false,
    settingPanel: "arc",
  };

  it("起草主线 chip：hint 带 tool=draft_arc＋args.action=draft", async () => {
    chatApiState.loadAssistantSession.mockResolvedValue(sess([], { tier: "allow_all" }));
    const sse = captureStream();
    render(<Aui2Dock projectId="p1" page="设定 · 主线" scope={ARC_SCOPE} />);
    await screen.findByTestId("aui2-dock");
    fireEvent.click(screen.getByTestId("aui2-chip-draft_arc"));
    await waitFor(() => expect(chatApiState.streamAssistantChat).toHaveBeenCalled());
    const body = chatApiState.streamAssistantChat.mock.calls[0][1] as Record<string, unknown>;
    expect(body.tool_hint).toEqual({ tool: "draft_arc", args: { action: "draft" } });
    expect(body.message).toBe("帮我起草主线。");
    sse.done();
  });

  it("铺这一卷 chip（no_prime）：不发 hint，指令照发", async () => {
    chatApiState.loadAssistantSession.mockResolvedValue(sess([], { tier: "allow_all" }));
    const sse = captureStream();
    render(<Aui2Dock projectId="p1" page="工作台 · 卷纲" scope={SCOPE} />);
    await screen.findByTestId("aui2-dock");
    fireEvent.click(screen.getByTestId("aui2-chip-draft_volume_expand"));
    await waitFor(() => expect(chatApiState.streamAssistantChat).toHaveBeenCalled());
    const body = chatApiState.streamAssistantChat.mock.calls[0][1] as Record<string, unknown>;
    expect(body.tool_hint).toBeUndefined();
    expect(body.message).toBe("帮我铺这一卷的卷纲。");
    sse.done();
  });
});

// 快捷 chips 切页不残留（11-27 用户截图：写作助手 chips 堆成一面墙）。
// 世界五格 chips 共用工具 key draft_worldbuilding（点击要拿它做 tool_hint），
// 曾直接拿 c.key 当 React key——重复 key 让协调器在切页时卸不干净旧 chips：
// 世界页每切出一次就残留 4 枚（末枚钉铁律被吃掉），越切越多，直到撑满右栏。
describe("Aui2Dock 快捷 chips 切页（React key 唯一性）", () => {
  it("世界页 5 枚唯一渲染；切到卷纲后旧 chips 全卸、只剩卷纲 3 枚", async () => {
    const world: ChatPageScope = {
      view: "advanced-settings",
      chapterRef: null,
      volumeSelId: null,
      emptyBook: false,
      settingPanel: "world",
    };
    const volume: ChatPageScope = {
      view: "workbench",
      chapterRef: null,
      volumeSelId: null,
      emptyBook: false,
    };
    const { container, rerender } = render(
      <Aui2Dock projectId="p1" page="设定 · 世界" scope={world} />,
    );
    await waitFor(() =>
      expect(container.querySelectorAll(".chatchip").length).toBe(5),
    );
    rerender(<Aui2Dock projectId="p1" page="工作台 · 卷纲" scope={volume} />);
    await waitFor(() => {
      const labels = Array.from(container.querySelectorAll(".chatchip")).map(
        (el) => el.textContent,
      );
      expect(labels).toEqual(["铺这一卷", "拆下一章", "卷纲体检"]);
    });
  });
});

// 简介三候选卡（c-agent-intro-card-adopt）：卡上要有选择 + 采纳按钮，
// 点采纳按选中的那条写回 story.synopsis——不能只把候选当只读文本展示。
describe("Aui2Dock 简介候选卡采纳", () => {
  it("选中第 2 条后点采纳，按选中的梗概写回 synopsis", async () => {
    chatApiState.loadAssistantSession.mockResolvedValue(sess([], { tier: "allow_all" }));
    render(<Aui2Dock projectId="p1" page="工作台 · 卷纲" scope={SCOPE} />);
    await screen.findByTestId("aui2-dock");
    const sse = captureStream();
    fireEvent.click(screen.getByTestId("aui2-chip-draft_volume_expand"));
    await waitFor(() => expect(chatApiState.streamAssistantChat).toHaveBeenCalled());
    sse.drive({
      type: "artifact",
      cardId: "c-intro",
      kind: "text",
      payload: {
        stype: "story",
        field: "synopsis",
        candidates: [
          { label: "甲", synopsis: "第一版简介" },
          { label: "乙", synopsis: "第二版简介" },
        ],
      },
    });

    const candidates = await screen.findAllByTestId(/^intro-candidate-/);
    expect(candidates).toHaveLength(2);
    expect(screen.getByTestId("chat-adopt")).toBeTruthy();

    fireEvent.click(screen.getByTestId("intro-candidate-1"));
    fireEvent.click(screen.getByTestId("chat-adopt"));
    await waitFor(() =>
      expect(writeBackState.settings).toHaveBeenCalledWith("p1", {
        stype: "story",
        field: "synopsis",
        value: "第二版简介",
      }),
    );
  });

  it("回放已采纳的简介候选卡：候选仍可选，按钮在（换成这条）并能再采纳", async () => {
    chatApiState.loadAssistantSession.mockResolvedValue(
      sess(
        [
          {
            id: "m-intro-adopted",
            seq: 1,
            role: "assistant",
            content: "",
            cardKind: "text",
            status: "adopted",
            payload: {
              card: {
                stype: "story",
                field: "synopsis",
                candidates: [
                  { label: "甲", synopsis: "第一版简介" },
                  { label: "乙", synopsis: "第二版简介" },
                ],
              },
              cardId: "c-intro-adopted",
            },
          },
        ],
        { tier: "allow_all" },
      ),
    );
    render(<Aui2Dock projectId="p1" page="工作台 · 卷纲" scope={SCOPE} />);
    await screen.findByTestId("aui2-dock");
    const btn = await screen.findByTestId("chat-adopt");
    expect(btn.textContent).toContain("换成这条");
    // 卡内提示跟着按钮文案走，不再点名页面上不存在的「采纳 · 写入」。
    expect(screen.getByTestId("intro-candidates").textContent).toContain("采纳 · 换成这条");

    fireEvent.click(screen.getByTestId("intro-candidate-1"));
    fireEvent.click(btn);
    await waitFor(() =>
      expect(writeBackState.settings).toHaveBeenCalledWith("p1", {
        stype: "story",
        field: "synopsis",
        value: "第二版简介",
      }),
    );
  });

  it("直接写工具成功后先可见重放，onDone 等填入完成再派发 effects", async () => {
    chatApiState.loadAssistantSession.mockResolvedValue(sess([], { tier: "allow_all" }));
    const deferred: { resolve: ((v: string) => void) | null } = { resolve: null };
    const stream = vi.fn().mockImplementation(
      () =>
        new Promise<string>((resolve) => {
          deferred.resolve = resolve;
        }),
    );
    const onEffects = vi.fn();
    render(
      <Aui2Dock
        projectId="p1"
        page="工作台 · 卷纲"
        scope={SCOPE}
        streamSettingsField={stream}
        onEffects={onEffects}
      />,
    );
    await screen.findByTestId("aui2-dock");
    const sse = captureStream();
    fireEvent.click(screen.getByTestId("aui2-chip-draft_volume_expand"));
    await waitFor(() => expect(chatApiState.streamAssistantChat).toHaveBeenCalled());
    sse.drive({
      type: "step_end",
      stepId: "s1",
      tool: "write_settings_field",
      ok: true,
      args: { stype: "story", field: "synopsis", value: "新简介" },
      writeLog: { entity: "settings:story:synopsis" },
    });
    sse.drive({
      type: "run_end",
      effects: [{ action: "refresh", domain: "settings" }],
    });
    sse.done();
    await waitFor(() =>
      expect(stream).toHaveBeenCalledWith("story", "synopsis", "新简介", "", true),
    );
    await new Promise((r) => setTimeout(r, 10));
    expect(onEffects).not.toHaveBeenCalled();
    deferred.resolve?.("已写进简介并保存。");
    await waitFor(() => expect(onEffects).toHaveBeenCalledTimes(1));
  });

  // c-volume-tree-refresh（0.49.21 真机实锤）：0 卷采纳卷纲草案＝卷结构变化，
  // 写回后 MUST 发 volumes 域（宿主 refetchTree 重载左树/顶栏/空态）——
  // 旧实现发 chapters 只刷章数据，卷行落库了 UI 仍是「卷 0·章 0／空书」旧快照。
  it("0 卷采纳卷纲草案：写回后发 volumes 域刷新", async () => {
    chatApiState.loadAssistantSession.mockResolvedValue(sess([], { tier: "allow_all" }));
    chatApiState.streamAssistantChat.mockResolvedValue("铺好了，卡在下面。");
    writeBackState.volume.mockResolvedValue("已写入第 1 卷的卷纲要点，可继续改。");
    const onEffects = vi.fn();
    render(
      <Aui2Dock
        projectId="p1"
        page="工作台 · 卷纲"
        scope={SCOPE}
        onEffects={onEffects}
      />,
    );
    await screen.findByTestId("aui2-dock");
    const sse = captureStream();
    // 先点「铺这一卷」chip 发送指令（captureStream 的 handlers 在发送后才挂载）
    fireEvent.click(screen.getByTestId("aui2-chip-draft_volume_expand"));
    await waitFor(() => expect(chatApiState.streamAssistantChat).toHaveBeenCalled());
    sse.drive({
      type: "artifact",
      cardId: "c-voldraft",
      kind: "text",
      payload: {
        vol_no: 1,
        draft: {
          name: "死号开局",
          summary: "接手被全服通缉的术士号",
          conflict: "训练师堵在术士区",
          ending: " 邮箱里骂帖还在，通缉状态没撤",
          chapter_target: 40,
        },
      },
    });
    const btn = await screen.findByTestId("chat-adopt");
    fireEvent.click(btn);
    await waitFor(() =>
      expect(writeBackState.volume).toHaveBeenCalledWith(
        "p1",
        expect.objectContaining({ vol_no: 1 }),
      ),
    );
    await waitFor(() =>
      expect(onEffects).toHaveBeenCalledWith([{ action: "refresh", domain: "volumes" }]),
    );
    // 回执上屏（真回执，不是模型话术）
    await waitFor(() => expect(screen.getByText(/已写入第 1 卷的卷纲要点/)).toBeTruthy());
  });

  it("卷纲工具裸数字 ref 归一后重放（entity/入参都是 vol-N）", async () => {
    chatApiState.loadAssistantSession.mockResolvedValue(sess([], { tier: "allow_all" }));
    const stream = vi.fn().mockResolvedValue("已写进卷纲并保存。");
    render(
      <Aui2Dock
        projectId="p1"
        page="工作台 · 卷纲"
        scope={SCOPE}
        streamVolumeFields={stream}
      />,
    );
    await screen.findByTestId("aui2-dock");
    const sse = captureStream();
    fireEvent.click(screen.getByTestId("aui2-chip-draft_volume_expand"));
    await waitFor(() => expect(chatApiState.streamAssistantChat).toHaveBeenCalled());
    sse.drive({
      type: "step_end",
      stepId: "s1",
      tool: "write_volume_fields",
      ok: true,
      args: { ref: "1", fields: { summary: "新卷纲" } },
      writeLog: { entity: "volume:vol-1" },
    });
    sse.drive({ type: "run_end" });
    sse.done();
    await waitFor(() => expect(stream).toHaveBeenCalledWith("vol-1", { summary: "新卷纲" }, true));
  });

  it("直接写工具 ok=false 不重放", async () => {
    chatApiState.loadAssistantSession.mockResolvedValue(sess([], { tier: "allow_all" }));
    const stream = vi.fn().mockResolvedValue("不该调用");
    render(
      <Aui2Dock projectId="p1" page="工作台 · 卷纲" scope={SCOPE} streamSettingsField={stream} />,
    );
    await screen.findByTestId("aui2-dock");
    const sse = captureStream();
    fireEvent.click(screen.getByTestId("aui2-chip-draft_volume_expand"));
    await waitFor(() => expect(chatApiState.streamAssistantChat).toHaveBeenCalled());
    sse.drive({
      type: "step_end",
      stepId: "s1",
      tool: "write_settings_field",
      ok: false,
      args: { stype: "story", field: "synopsis", value: "新简介" },
      writeLog: { entity: "settings:story:synopsis" },
    });
    sse.drive({ type: "run_end" });
    sse.done();
    await new Promise((r) => setTimeout(r, 20));
    expect(stream).not.toHaveBeenCalled();
  });

  it("角色草案卡命中可见写回时不再后台建卡", async () => {
    chatApiState.loadAssistantSession.mockResolvedValue(sess([], { tier: "allow_all" }));
    const stream = vi.fn().mockResolvedValue("已建卡「林拾」并写入人设。");
    render(
      <Aui2Dock projectId="p1" page="工作台 · 卷纲" scope={SCOPE} streamSettingsField={stream} />,
    );
    await screen.findByTestId("aui2-dock");
    const sse = captureStream();
    fireEvent.click(screen.getByTestId("aui2-chip-draft_volume_expand"));
    await waitFor(() => expect(chatApiState.streamAssistantChat).toHaveBeenCalled());
    const draft = { name: "林拾", personality: "冷、算账、不救世" };
    sse.drive({
      type: "artifact",
      cardId: "c-char-visible",
      kind: "text",
      payload: { character_draft: draft },
    });
    await screen.findByTestId("chat-adopt");
    fireEvent.click(screen.getByTestId("chat-adopt"));
    await waitFor(() => expect(stream).toHaveBeenCalledWith("chars", "draft", draft, ""));
    await screen.findByText("已建卡「林拾」并写入人设。");
  });

  it("卷纲草案卡命中可见写回时不再后台直写", async () => {
    chatApiState.loadAssistantSession.mockResolvedValue(sess([], { tier: "allow_all" }));
    const stream = vi.fn().mockResolvedValue("已写进卷纲并保存。");
    render(
      <Aui2Dock projectId="p1" page="工作台 · 卷纲" scope={SCOPE} streamVolumeFields={stream} />,
    );
    await screen.findByTestId("aui2-dock");
    const sse = captureStream();
    fireEvent.click(screen.getByTestId("aui2-chip-draft_volume_expand"));
    await waitFor(() => expect(chatApiState.streamAssistantChat).toHaveBeenCalled());
    sse.drive({
      type: "artifact",
      cardId: "c-volume-visible",
      kind: "text",
      payload: {
        vol_no: 1,
        draft: {
          name: "卷一",
          summary: "新概要",
          conflict: "新冲突",
          ending: "新结局",
          chapter_target: 20,
          antagonist_type: "人物",
          antagonist_line: "执法官",
        },
      },
    });
    await screen.findByTestId("chat-adopt");
    fireEvent.click(screen.getByTestId("chat-adopt"));
    await waitFor(() =>
      expect(stream).toHaveBeenCalledWith("vol-1", {
        title: "卷一",
        summary: "新概要",
        core_conflict: "新冲突",
        ending: "新结局",
        chapter_target: 20,
        antagonist_type: "人物",
        antagonist_line: "执法官",
      }),
    );
    await screen.findByText("已写进卷纲并保存。");
  });

  it("章纲补全卡命中可见写回：changes/mood 归一后批量填入", async () => {
    chatApiState.loadAssistantSession.mockResolvedValue(sess([], { tier: "allow_all" }));
    const stream = vi.fn().mockResolvedValue("已写进章纲并保存。");
    render(
      <Aui2Dock projectId="p1" page="工作台 · 卷纲" scope={SCOPE} streamChapterFields={stream} />,
    );
    await screen.findByTestId("aui2-dock");
    const sse = captureStream();
    fireEvent.click(screen.getByTestId("aui2-chip-draft_volume_expand"));
    await waitFor(() => expect(chatApiState.streamAssistantChat).toHaveBeenCalled());
    sse.drive({
      type: "artifact",
      cardId: "c-og-fill",
      kind: "text",
      payload: {
        chapter_ref: "vol-1-ch-2",
        fills: { summary: "新概要", changes: "新变化", mood: "压抑" },
      },
    });
    await screen.findByTestId("chat-adopt");
    fireEvent.click(screen.getByTestId("chat-adopt"));
    await waitFor(() =>
      expect(stream).toHaveBeenCalledWith("vol-1-ch-2", {
        summary: "新概要",
        required_changes: "新变化",
        primary_mood: "压抑",
      }),
    );
    await screen.findByText("已写进章纲并保存。");
  });

  it("世界文本卡命中可见写回时不再后台直写", async () => {
    chatApiState.loadAssistantSession.mockResolvedValue(sess([], { tier: "allow_all" }));
    const stream = vi.fn().mockResolvedValue("已写进「力量体系」并保存。");
    render(
      <Aui2Dock projectId="p1" page="工作台 · 卷纲" scope={SCOPE} streamSettingsField={stream} />,
    );
    await screen.findByTestId("aui2-dock");
    const sse = captureStream();
    fireEvent.click(screen.getByTestId("aui2-chip-draft_volume_expand"));
    await waitFor(() => expect(chatApiState.streamAssistantChat).toHaveBeenCalled());
    sse.drive({
      type: "artifact",
      cardId: "c-world-visible",
      kind: "text",
      payload: { topic: "力量体系", draft: "新力量体系" },
    });
    await screen.findByTestId("chat-adopt");
    fireEvent.click(screen.getByTestId("chat-adopt"));
    await waitFor(() =>
      expect(stream).toHaveBeenCalledWith("world", "power", "新力量体系", "力量体系"),
    );
    await screen.findByText("已写进「力量体系」并保存。");
  });

  it("题材设定卡命中可见写回时不再后台直写", async () => {
    chatApiState.loadAssistantSession.mockResolvedValue(sess([], { tier: "allow_all" }));
    const stream = vi.fn().mockResolvedValue("已写进「绝对禁止」并保存。");
    render(
      <Aui2Dock projectId="p1" page="工作台 · 卷纲" scope={SCOPE} streamSettingsField={stream} />,
    );
    await screen.findByTestId("aui2-dock");
    const sse = captureStream();
    fireEvent.click(screen.getByTestId("aui2-chip-draft_volume_expand"));
    await waitFor(() => expect(chatApiState.streamAssistantChat).toHaveBeenCalled());
    sse.drive({
      type: "artifact",
      cardId: "c-genre-field",
      kind: "text",
      payload: {
        stype: "genre",
        field: "forbidden_list",
        value: [{ text: "禁止圣母" }],
      },
    });
    await screen.findByTestId("chat-adopt");
    fireEvent.click(screen.getByTestId("chat-adopt"));
    await waitFor(() =>
      expect(stream).toHaveBeenCalledWith(
        "genre",
        "forbidden_list",
        [{ text: "禁止圣母" }],
        "",
      ),
    );
    expect(writeBackState.settings).not.toHaveBeenCalled();
    await screen.findByText("已写进「绝对禁止」并保存。");
  });

  it("简介面板开着时走流式写回（不后台直写），回执用面板返回值", async () => {
    chatApiState.loadAssistantSession.mockResolvedValue(sess([], { tier: "allow_all" }));
    const stream = vi.fn().mockResolvedValue("已写进简介并保存。");
    // 宿主在简介面板挂载时才会注入 streamSettingsField；这里直接给上，
    // 验证卡片分派走「面板流式填＋保存」而不是后台直写。
    render(
      <Aui2Dock
        projectId="p1"
        page="工作台 · 卷纲"
        scope={SCOPE}
        streamSettingsField={stream}
      />,
    );
    await screen.findByTestId("aui2-dock");
    const sse = captureStream();
    fireEvent.click(screen.getByTestId("aui2-chip-draft_volume_expand"));
    await waitFor(() => expect(chatApiState.streamAssistantChat).toHaveBeenCalled());
    sse.drive({
      type: "artifact",
      cardId: "c-intro-stream",
      kind: "text",
      payload: {
        stype: "story",
        field: "synopsis",
        candidates: [
          { label: "甲", synopsis: "第一版简介" },
          { label: "乙", synopsis: "第二版简介" },
        ],
      },
    });

    await screen.findByTestId("intro-candidate-0");
    fireEvent.click(screen.getByTestId("intro-candidate-1"));
    fireEvent.click(screen.getByTestId("chat-adopt"));
    await waitFor(() =>
      expect(stream).toHaveBeenCalledWith("story", "synopsis", "第二版简介", "乙"),
    );
    // 面板自己填＋保存：不能再走后台直写（否则重复写 / 结尾重挂闪一下）
    expect(writeBackState.settings).not.toHaveBeenCalled();
    await screen.findByText("已写进简介并保存。");
  });
});

// 显式 shape=text 的势力/铁律卡是描述稿：写回层没目标，卡面不能出采纳按钮。
describe("Aui2Dock 世界描述稿卡", () => {
  it("势力 text 卡不出采纳，提示去世界面板贴条目", async () => {
    chatApiState.loadAssistantSession.mockResolvedValue(sess([], { tier: "allow_all" }));
    render(<Aui2Dock projectId="p1" page="工作台 · 卷纲" scope={SCOPE} />);
    await screen.findByTestId("aui2-dock");
    const sse = captureStream();
    fireEvent.click(screen.getByTestId("aui2-chip-draft_volume_expand"));
    await waitFor(() => expect(chatApiState.streamAssistantChat).toHaveBeenCalled());
    sse.drive({
      type: "artifact",
      cardId: "c-world-text",
      kind: "text",
      payload: { topic: "势力", draft: "教会负责掌圣徽与审判", shape: "text", value: "一段描述" },
    });
    await screen.findByText("这张是描述稿——去世界面板手动贴成条目。");
    expect(screen.queryByTestId("chat-adopt")).toBeNull();
  });
});

// 宿主回灌通知（c-dock-gen-error-feedback）：正文生成失败等宿主侧问题以错误卡
// 进当前线程（toast 一闪而过退役）；seq 记账防 effect 重跑重复落卡。
describe("Aui2Dock 宿主回灌通知（c-dock-gen-error-feedback）", () => {
  const HOST_ERR = "正文生成失败：模型返回为空";

  it("seq 变更即落 ⚠ 错误卡；同 seq 重渲染不重复落", async () => {
    const { rerender } = render(<Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE} />);
    await screen.findByTestId("aui2-dock");
    expect(screen.queryByTestId("chat-error")).toBeNull();

    rerender(
      <Aui2Dock
        projectId="p1"
        page="工作台 · 章纲"
        scope={SCOPE}
        hostNotice={{ seq: 1, message: HOST_ERR }}
      />,
    );
    // ErrorCard 气泡＝「⚠ 」＋消息两个文本节点，按 testid＋textContent 断言
    await screen.findByTestId("chat-error");
    expect(screen.getByTestId("chat-error").textContent).toContain(HOST_ERR);
    expect(screen.getAllByTestId("chat-error")).toHaveLength(1);

    // 宿主其它 state 翻转带来同 seq 重渲染：消费过即记账，不重复落卡
    rerender(
      <Aui2Dock
        projectId="p1"
        page="工作台 · 章纲"
        scope={SCOPE}
        hostNotice={{ seq: 1, message: HOST_ERR }}
      />,
    );
    expect(screen.getAllByTestId("chat-error")).toHaveLength(1);

    // 新 seq＝新事件，落新卡
    rerender(
      <Aui2Dock
        projectId="p1"
        page="工作台 · 章纲"
        scope={SCOPE}
        hostNotice={{ seq: 2, message: "正文生成失败：连接中断" }}
      />,
    );
    await screen.findByText(/正文生成失败：连接中断/);
    expect(screen.getAllByTestId("chat-error")).toHaveLength(2);
  });

  it("空消息不落卡（守卫同 autoAsk）", async () => {
    const { rerender } = render(<Aui2Dock projectId="p1" page="工作台 · 章纲" scope={SCOPE} />);
    await screen.findByTestId("aui2-dock");
    rerender(
      <Aui2Dock
        projectId="p1"
        page="工作台 · 章纲"
        scope={SCOPE}
        hostNotice={{ seq: 1, message: "   " }}
      />,
    );
    await waitFor(() => {
      expect(screen.queryByTestId("chat-error")).toBeNull();
    });
  });
});
