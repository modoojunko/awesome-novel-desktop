// 面板 AI 简介采纳（slice 1）：服务端唯一写入口；前端只呈现服务端返回的权威值，
// 不再次 PUT/保存，不提供会写 PUT 的旧本地撤销；失败不覆盖表单。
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
  render(
    <>
      <IntroPanel ref={ref} projectId="p1" novelName="测试小说" />
      <DraftCoveragePrompt />
    </>,
  );
  return ref;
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
});

afterEach(() => {
  cleanup();
  clearAllLocalDraftSnapshots();
  vi.unstubAllGlobals();
});

describe("简介面板 AI 采纳：服务端唯一写入口", () => {
  it("只发一次 adopt；用服务端返回的 value 更新表单，不再 PUT/保存、不登记旧撤销", async () => {
    const ref = renderIntro();
    const ta = await loadedTextarea();
    aiState.adoptIntroSynopsis.mockResolvedValue({
      ok: true,
      value: "服务端规范化后的简介",
      before: "旧简介",
      version: 2,
      changed: true,
    });

    let receipt = "";
    await act(async () => {
      receipt = await ref.current!.streamSynopsis("AI 候选原文", "候选一");
    });

    expect(aiState.adoptIntroSynopsis).toHaveBeenCalledTimes(1);
    expect(aiState.adoptIntroSynopsis).toHaveBeenCalledWith("p1", "AI 候选原文");
    expect(receipt).toBe("已写进简介并保存。");
    await waitFor(() => expect(ta.value).toBe("服务端规范化后的简介"));
    expect(aiState.introAi).not.toHaveBeenCalled();
    expect(apiState.updateStory).not.toHaveBeenCalled();
    expect(apiState.put).not.toHaveBeenCalled();
    expect(apiState.request).not.toHaveBeenCalled();
    expect(screen.queryByRole("button", { name: /撤销/ })).toBeNull();
    expect(screen.queryByTestId("panel-receipt")).toBeNull();
    expect(toastState.success).not.toHaveBeenCalled();
    expect(toastState.error).not.toHaveBeenCalled();
  });

  it("服务端采纳失败：reject、原表单内容不被覆盖、不发任何保存请求", async () => {
    const ref = renderIntro();
    const ta = await loadedTextarea();
    aiState.adoptIntroSynopsis.mockRejectedValue(
      new Error("简介最多 500 字，这次给了 501 字，写不进去。"),
    );

    await act(async () => {
      await expect(ref.current!.streamSynopsis("AI 候选原文", "候选一")).rejects.toThrow(
        "简介最多 500 字",
      );
    });

    expect(aiState.adoptIntroSynopsis).toHaveBeenCalledTimes(1);
    expect(ta.value).toBe("旧简介");
    expect(apiState.updateStory).not.toHaveBeenCalled();
    expect(apiState.put).not.toHaveBeenCalled();
    expect(screen.queryByTestId("panel-receipt")).toBeNull();
    expect(screen.queryByTestId("draft-coverage-prompt")).toBeNull();
  });

  it("有未保存草稿：先保留内存快照并提示；载入草稿只回表单、不再写服务端", async () => {
    const ref = renderIntro();
    const ta = await loadedTextarea();
    fireEvent.change(ta, { target: { value: "我的未保存草稿" } });
    expect(ta.value).toBe("我的未保存草稿");
    aiState.adoptIntroSynopsis.mockResolvedValue({
      ok: true,
      value: "服务端新简介",
      before: "旧简介",
      version: 2,
      changed: true,
    });

    await act(async () => {
      await ref.current!.streamSynopsis("AI 候选原文", "候选一");
    });

    await waitFor(() => expect(ta.value).toBe("服务端新简介"));
    expect(await screen.findByTestId("draft-coverage-prompt")).toBeTruthy();
    expect(
      screen.getByText("助手已更新「候选一」。你没保存的草稿已在本页保留。"),
    ).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "载入我的未保存草稿" }));
    await waitFor(() => expect(ta.value).toBe("我的未保存草稿"));
    expect(aiState.adoptIntroSynopsis).toHaveBeenCalledTimes(1);
    expect(apiState.updateStory).not.toHaveBeenCalled();
    expect(apiState.put).not.toHaveBeenCalled();
    expect(localStorage.length).toBe(0);
  });
});
