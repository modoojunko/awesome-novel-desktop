// 简介面板统一协议：AI 入口只分派共享助手；可见填入只呈现服务端已写权威值；
// 人工编辑与正常 REST 保存链保持可用。
// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createRef } from "react";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import {
  IntroPanel,
  type IntroHandle,
} from "@/components/novel/workbench/SettingsView";
import DraftCoveragePrompt from "@/components/novel/settings/DraftCoveragePrompt";
import { clearAllLocalDraftSnapshots } from "@/lib/localDraftSnapshots";
import {
  createVisibleFieldRegistry,
  visibleTarget,
} from "@/lib/visibleFieldRegistry";

const apiState = vi.hoisted(() => ({
  get: vi.fn(),
  request: vi.fn(),
  fetchStory: vi.fn(),
  updateStory: vi.fn(),
  put: vi.fn(),
}));
const aiState = vi.hoisted(() => ({
  adoptIntroSynopsis: vi.fn(),
  introAi: vi.fn(),
  genreAi: vi.fn(),
  aiBlockReason: vi.fn(() => null),
}));
const toastState = vi.hoisted(() => ({
  success: vi.fn(),
  error: vi.fn(),
  info: vi.fn(),
}));

vi.mock("@/lib/api", () => ({ api: apiState, request: apiState.request }));
vi.mock("@/lib/ai", () => aiState);
vi.mock("@/lib/toast", () => ({ toast: toastState }));

function stubReducedMotion() {
  vi.stubGlobal("matchMedia", (q: string) => ({
    matches: q.includes("prefers-reduced-motion"),
    media: q,
    onchange: null,
    addListener: () => {},
    removeListener: () => {},
    addEventListener: () => {},
    removeEventListener: () => {},
    dispatchEvent: () => false,
  }));
}

function renderIntro() {
  const ref = createRef<IntroHandle>();
  const registry = createVisibleFieldRegistry();
  const asks: string[] = [];
  render(
    <>
      <IntroPanel
        ref={ref}
        projectId="p1"
        novelName="测试小说"
        visibleRegistry={registry}
        onAskAssistant={(m) => asks.push(m)}
      />
      <DraftCoveragePrompt />
    </>,
  );
  return { ref, registry, asks };
}

async function loadedTextarea(): Promise<HTMLTextAreaElement> {
  const ta = (await screen.findByRole("textbox")) as HTMLTextAreaElement;
  await waitFor(() => expect(ta.value).toBe("旧简介"));
  return ta;
}

beforeEach(() => {
  vi.clearAllMocks();
  clearAllLocalDraftSnapshots();
  localStorage.clear();
  stubReducedMotion();
  apiState.get.mockResolvedValue({});
  apiState.fetchStory.mockResolvedValue({ synopsis: "旧简介" });
  apiState.updateStory.mockResolvedValue({ synopsis: "手改后保存的简介" });
});

afterEach(() => {
  cleanup();
  clearAllLocalDraftSnapshots();
  vi.unstubAllGlobals();
});

describe("简介面板统一协议", () => {
  it("AI 四动作统一转发 onAskAssistant，不直调旧 introAi/adopt helper", async () => {
    const { ref, asks } = renderIntro();
    await loadedTextarea();
    for (const action of ["introspect", "fill", "polish", "draft"] as const) {
      await act(async () => { await ref.current!.runAi(action); });
    }
    expect(asks).toHaveLength(4);
    expect(asks[0]).toContain("体检");
    expect(asks[1]).toContain("补齐");
    expect(asks[2]).toContain("润色");
    expect(asks[3]).toContain("起草");
    expect(aiState.introAi).not.toHaveBeenCalled();
    expect(aiState.adoptIntroSynopsis).not.toHaveBeenCalled();
    expect(apiState.updateStory).not.toHaveBeenCalled();
  });

  it("服务端已采纳后只呈现权威简介并保留未保存草稿恢复出口，不再写库", async () => {
    const { ref, registry } = renderIntro();
    const ta = await loadedTextarea();
    fireEvent.change(ta, { target: { value: "我的未保存草稿" } });
    expect(ta.value).toBe("我的未保存草稿");

    let receipt: string | null = null;
    await act(async () => {
      receipt = await registry.apply(
        visibleTarget("p1", "settings", "story", "synopsis"),
        "服务端新简介",
        { label: "候选一" },
      );
    });
    expect(receipt).toBe("已写进简介并保存。");
    await waitFor(() => expect(ta.value).toBe("服务端新简介"));
    expect(apiState.updateStory).not.toHaveBeenCalled();
    expect(aiState.adoptIntroSynopsis).not.toHaveBeenCalled();

    expect(await screen.findByTestId("draft-coverage-prompt")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "载入我的未保存草稿" }));
    await waitFor(() => expect(ta.value).toBe("我的未保存草稿"));
    expect(ref.current!.isEmpty()).toBe(false);
  });

  it("人工编辑与正常 REST 保存仍可用", async () => {
    const { ref } = renderIntro();
    const ta = await loadedTextarea();
    fireEvent.change(ta, { target: { value: "作者手改简介" } });
    let ok = false;
    await act(async () => { ok = await ref.current!.save(); });
    expect(ok).toBe(true);
    expect(apiState.updateStory).toHaveBeenCalledWith("p1", "作者手改简介");
    await waitFor(() => expect(ta.value).toBe("手改后保存的简介"));
  });
});
