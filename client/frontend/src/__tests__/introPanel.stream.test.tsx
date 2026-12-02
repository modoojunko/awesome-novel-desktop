// c-intro-stream-adopt：AI 采纳的简介写回要「看得见」——正文流式填进输入框，
// 填完再调保存接口；不是后台写完等面板刷新。
import { beforeEach, describe, expect, it, vi } from "vitest";
import { act, render, screen, waitFor } from "@testing-library/react";
import SettingsView from "@/components/novel/workbench/SettingsView";

const apiState = vi.hoisted(() => ({
  get: vi.fn(),
  fetchStory: vi.fn(),
  updateStory: vi.fn(),
}));

vi.mock("@/lib/api", () => ({ api: apiState, request: vi.fn() }));
vi.mock("@/lib/ai", () => ({
  introAi: vi.fn(),
  genreAi: vi.fn(),
  aiBlockReason: () => null,
}));
vi.mock("@/hooks/useTier", () => ({
  useFeature: () => true,
  useTier: () => ({ isPro: true, isFree: false, tier: "pro" }),
  usePlanBadge: () => ({ text: "PRO 会员", tone: "accent" }),
}));
vi.mock("@/hooks/useModelStatus", () => ({
  useModelStatus: () => ({ aiState: "ready", status: "configured", hasKeys: true, loading: false }),
}));

type StreamFn = ((text: string, label?: string) => Promise<string>) | null;

function renderIntro(streamRef: { current: StreamFn }) {
  return render(
    <SettingsView
      onAskAssistant={vi.fn()}
      projectId="p1"
      initialPanel="intro"
      settingsStatus={{}}
      confirmedStatus={{}}
      confirmSetting={vi.fn().mockResolvedValue(true)}
      novelName="测试小说"
      streamRef={streamRef as React.MutableRefObject<StreamFn>}
    />,
  );
}

function motionStub(reduced: boolean) {
  vi.stubGlobal("matchMedia", (q: string) => ({
    matches: reduced && q.includes("prefers-reduced-motion"),
    media: q,
    onchange: null,
    addListener: () => {},
    removeListener: () => {},
    addEventListener: () => {},
    removeEventListener: () => {},
    dispatchEvent: () => false,
  }));
}

beforeEach(() => {
  apiState.get.mockReset().mockResolvedValue({});
  apiState.fetchStory.mockReset().mockResolvedValue({ synopsis: "" });
  apiState.updateStory.mockReset().mockImplementation((_id: string, synopsis: string) =>
    Promise.resolve({ ok: true, synopsis }),
  );
  vi.unstubAllGlobals();
});

describe("简介采纳流式写回（c-intro-stream-adopt）", () => {
  it("填完才保存：系统减弱动态时直接填全文，保存成功返回回执并挂撤销", async () => {
    motionStub(true);
    const streamRef: { current: StreamFn } = { current: null };
    const { container } = renderIntro(streamRef);
    await waitFor(() => expect(streamRef.current).toBeTruthy());
    const ta = container.querySelector("textarea") as HTMLTextAreaElement;
    expect(ta.value).toBe("");

    const text = "术士的召唤阵还没画完，恶魔先递来一张欠条。他穿进魔兽无限这个版本，知道全部机制。";
    let receipt = "";
    await act(async () => {
      receipt = await streamRef.current!(text, "甲");
    });

    expect(receipt).toBe("已写进简介并保存。");
    expect(apiState.updateStory).toHaveBeenCalledTimes(1);
    expect(apiState.updateStory).toHaveBeenCalledWith("p1", text);
    expect(ta.value).toBe(text);
    // 面板脚部回执可一步撤销（与面板自己的 AI 采纳同语义）
    expect(screen.getByText(/已采纳「AI 起草 · 甲」/)).toBeTruthy();
    expect(screen.getByRole("button", { name: /撤销/ })).toBeTruthy();
  });

  it("正常动效：先逐字填，跑完才发保存请求", async () => {
    motionStub(false);
    const rafCbs: FrameRequestCallback[] = [];
    vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback) => {
      rafCbs.push(cb);
      return rafCbs.length;
    });
    vi.stubGlobal("cancelAnimationFrame", vi.fn());

    const streamRef: { current: StreamFn } = { current: null };
    const { container } = renderIntro(streamRef);
    await waitFor(() => expect(streamRef.current).toBeTruthy());
    const ta = container.querySelector("textarea") as HTMLTextAreaElement;
    const text = "abcdefghijklmnopqrstuvwxyz0123456789";

    let pending: Promise<string> | null = null;
    act(() => {
      pending = streamRef.current!(text, "乙");
    });
    // 起帧：进度 0 → 只出现第一个字，还没有保存
    act(() => {
      rafCbs[0](0);
    });
    expect(ta.value.length).toBeGreaterThan(0);
    expect(ta.value.length).toBeLessThan(text.length);
    expect(apiState.updateStory).not.toHaveBeenCalled();

    // 收尾帧：全文落地后才 PUT
    await act(async () => {
      rafCbs[rafCbs.length - 1](performance.now() + 5000);
      await pending;
    });
    expect(ta.value).toBe(text);
    expect(apiState.updateStory).toHaveBeenCalledTimes(1);
    expect(apiState.updateStory).toHaveBeenCalledWith("p1", text);
  });
});
