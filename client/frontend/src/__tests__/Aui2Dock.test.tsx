// Aui2Dock 共享行为测试（旧 v1 SSE 运行时已退役；v1 专有用例已随实现删除）。
// 保留：AuiErrorBoundary 崩溃兜底、复制空会话守卫、底栏空模型兜底、Live 计时、
// chips 切页 key 唯一性、空 hostNotice 守卫。
// @vitest-environment jsdom
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

const modelState = vi.hoisted(() => ({
  options: [
    { api_config_id: "cfg1", config_name: "写作", model: "deepseek-flash", vendor: "deepseek" },
    { api_config_id: "cfg2", config_name: "qwen", model: "qwen-max", vendor: "qwen" },
  ],
  currentConfigId: "cfg1" as string | null,
  currentModel: "deepseek-flash" as string | null,
}));

vi.mock("@/hooks/useModelStatus", () => ({
  useModelStatus: () => ({
    modelOptions: modelState.options,
    currentConfigId: modelState.currentConfigId,
    currentModel: modelState.currentModel,
    loading: false,
  }),
}));

import { Aui2Dock, TraceStatusCard } from "@/components/novel/chat/Aui2Dock";
import type { ChatPageScope } from "@/lib/chatRegistry";

const SCOPE: ChatPageScope = {
  view: "workbench",
  chapterRef: null,
  volumeSelId: null,
  emptyBook: false,
};

beforeEach(() => {
  vi.clearAllMocks();
  window.localStorage.clear();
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







describe("Aui2Dock 复制对话（c-chat-copy）", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText: vi.fn().mockResolvedValue(undefined) },
      configurable: true,
    });
  });



  it("空会话不写剪贴板（无可用行），按钮文案不动", async () => {
    render(<Aui2Dock projectId="p1" page="工作台 · 卷纲" scope={SCOPE} />);
    await screen.findByTestId("aui2-dock");
    fireEvent.click(screen.getByTestId("chat-copy-all"));
    await waitFor(() => expect(screen.getByTestId("chat-copy-all").textContent).toContain("复制对话"));
    expect(navigator.clipboard.writeText).not.toHaveBeenCalled();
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



describe("Aui2Dock 过程进度行与工具参数（c-agent-process-progress）", () => {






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


// 显式 shape=text 的势力/铁律卡是描述稿：写回层没目标，卡面不能出采纳按钮。


// 宿主回灌通知（c-dock-gen-error-feedback）：正文生成失败等宿主侧问题以错误卡
// 进当前线程（toast 一闪而过退役）；seq 记账防 effect 重跑重复落卡。
describe("Aui2Dock 宿主回灌通知（c-dock-gen-error-feedback）", () => {
  const HOST_ERR = "正文生成失败：模型返回为空";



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
