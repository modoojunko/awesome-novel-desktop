// 对话框编排生成正文（c-agent-dialog-prose）前端契约测试（旧 v1 SSE 渲染/宿主桥用例已随实现删除）。
// 覆盖：streamChapterWrite 的 kb_picks body 契约（键存在即发/空数组也发/未传不带）／
// chatRegistry chip 编排形态与能力端点熔断（open 直开）／方案卡确认门禁与跨章防护。
// @vitest-environment jsdom
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

const chatApiState = vi.hoisted(() => ({
  getAssistantCapabilities: vi.fn(),
}));

const modelState = vi.hoisted(() => ({
  options: [] as Array<Record<string, unknown>>,
  currentConfigId: null as string | null,
  currentModel: null as string | null,
  aiState: "ready" as string,
}));

vi.mock("@/hooks/useTier", () => ({
  // 权益门在裸 jsdom 无 LicenseProvider：mock 成 undefined＝「未知，放行」（chip 点击可进）
  useFeature: () => undefined,
}));

vi.mock("@/hooks/useModelStatus", () => ({
  useModelStatus: () => ({
    modelOptions: modelState.options,
    currentConfigId: modelState.currentConfigId,
    currentModel: modelState.currentModel,
    aiState: modelState.aiState,
    loading: false,
  }),
}));

vi.mock("@/lib/chatApi", async (importOriginal) => {
  const actual = await importOriginal<Record<string, unknown>>();
  return { ...actual, getAssistantCapabilities: chatApiState.getAssistantCapabilities };
});

import { Aui2Dock } from "@/components/novel/chat/Aui2Dock";
import { matchRegistration, setDialogProseEnabled, type ChatPageScope } from "@/lib/chatRegistry";
import { streamChapterWrite } from "@/lib/ai";
import { isForeignProsePlan, needsProseReplaceConfirm } from "@/lib/prosePlan";

const PROSE_SCOPE: ChatPageScope = {
  view: "workbench",
  chapterRef: "vol-1-ch-1",
  volumeSelId: null,
  emptyBook: false,
  chapterTab: "prose",
};

function sseResponse(lines: string[]) {
  const stream = new ReadableStream({
    start(controller) {
      const enc = new TextEncoder();
      for (const line of lines) controller.enqueue(enc.encode(`data: ${line}\n\n`));
      controller.close();
    },
  });
  return new Response(stream, { status: 200 });
}

beforeEach(() => {
  vi.clearAllMocks();
  window.localStorage.clear();
  setDialogProseEnabled(true);
  // 模型状态归零（各用例按需注入；默认就绪、无候选＝不渲染生成模型选择位）
  modelState.options = [];
  modelState.currentConfigId = null;
  modelState.currentModel = null;
  modelState.aiState = "ready";
  chatApiState.getAssistantCapabilities.mockResolvedValue({ dialog_prose: true });
});

describe("streamChapterWrite kb_picks body 契约", () => {
  it("extras.kbPicks 键存在（空数组也算）→ body.kb_picks 下发", async () => {
    let sentBody: string | undefined;
    const fetchMock = vi.fn(async (_url: unknown, init?: { body?: string }) => {
      sentBody = init?.body;
      return sseResponse([JSON.stringify({ type: "done", full_text: "正文" })]);
    });
    vi.stubGlobal("fetch", fetchMock);
    localStorage.setItem("auth_token", "tok");
    streamChapterWrite(
      "p1",
      "vol-1-ch-1",
      { onChunk: vi.fn(), onDone: vi.fn(), onError: vi.fn() },
      "提示词覆盖",
      undefined,
      { kbPicks: [] },
    );
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalled());
    const body = JSON.parse(sentBody!);
    expect(body.prompt).toBe("提示词覆盖");
    expect(body.kb_picks).toEqual([]); // 键存在即 agent 模式（空数组＝零命中无块）
  });

  it("picks 带理由 → 逐条透传；未传 extras → 不带 kb_picks 键（旧路）", async () => {
    let sentBody: string | undefined;
    const fetchMock = vi.fn(async (_url: unknown, init?: { body?: string }) => {
      sentBody = init?.body;
      return sseResponse([JSON.stringify({ type: "done", full_text: "正文" })]);
    });
    vi.stubGlobal("fetch", fetchMock);
    localStorage.setItem("auth_token", "tok");
    streamChapterWrite("p1", "vol-1-ch-1", { onChunk: vi.fn(), onDone: vi.fn(), onError: vi.fn() }, undefined, undefined, {
      kbPicks: [{ entry_id: "e1", reason: "物件桥段" }, { entry_id: "e2" }],
    });
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalled());
const withPicks = JSON.parse(sentBody!);
    expect(withPicks.kb_picks).toEqual([{ entry_id: "e1", reason: "物件桥段" }, { entry_id: "e2" }]);

    fetchMock.mockClear();
    streamChapterWrite("p1", "vol-1-ch-1", { onChunk: vi.fn(), onDone: vi.fn(), onError: vi.fn() }, "只改提示词");
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalled());
const legacy = JSON.parse(sentBody!);
    expect("kb_picks" in legacy).toBe(false); // 不含键＝规则选块旧路
  });
});

describe("chatRegistry 编排形态旗标（setDialogProseEnabled）", () => {
  it("true→command 型；false→open 型直开", () => {
    setDialogProseEnabled(true);
    let chip = matchRegistration(PROSE_SCOPE)!.chips(PROSE_SCOPE).find((c) => c.key === "ai_write")!;
    expect(chip.command).toBe("生成本章正文。");
    expect(chip.open).toBeUndefined();
    setDialogProseEnabled(false);
    chip = matchRegistration(PROSE_SCOPE)!.chips(PROSE_SCOPE).find((c) => c.key === "ai_write")!;
    expect(chip.command).toBe("");
    expect(chip.open).toBe("ai_write");
    setDialogProseEnabled(true); // 还原缺省
  });
});

describe("生成正文 chip 编排形态（能力端点驱动）", () => {


  it("dialog_prose=false（env 熔断）→ open 型（点 chip 宿主直开，不发指令）", async () => {
    chatApiState.getAssistantCapabilities.mockResolvedValue({ dialog_prose: false });
    const onOpenAction = vi.fn();
    render(
      <Aui2Dock
        projectId="p1"
        page="工作台 · 章节"
        scope={PROSE_SCOPE}
        onOpenAction={onOpenAction}
      />,
    );
    await waitFor(() =>
      expect(screen.getByTestId("aui2-dock").getAttribute("data-dialog-prose")).toBe("off"),
    );
    fireEvent.click(screen.getByTestId("aui2-chip-ai_write"));
    await waitFor(() => expect(onOpenAction).toHaveBeenCalledWith("ai_write"));
  });
});

describe("方案卡清空重写确认门禁（c-prose-plan-confirm）", () => {
  it("卡上 has_existing_prose 为真 → 即使右栏字数未就绪也必须确认", () => {
    expect(needsProseReplaceConfirm(true, 0)).toBe(true);
    expect(needsProseReplaceConfirm(true, null)).toBe(true);
    expect(needsProseReplaceConfirm(true, undefined)).toBe(true);
  });

  it("卡上无正文、右栏有字数 → 仍按右栏兜底确认", () => {
    expect(needsProseReplaceConfirm(false, 3503)).toBe(true);
    expect(needsProseReplaceConfirm(undefined, 1)).toBe(true);
  });

  it("两边都无正文 → 空章直开，不弹确认", () => {
    expect(needsProseReplaceConfirm(false, 0)).toBe(false);
    expect(needsProseReplaceConfirm(undefined, undefined)).toBe(false);
  });
});

describe("方案卡跨章防护（review P1）", () => {
  it("卡上 chapter_ref 与当前章不一致 → 视为别章卡（禁止开流）；空值不误伤", () => {
    expect(isForeignProsePlan({ chapter_ref: "vol-1-ch-5" }, "vol-1-ch-6")).toBe(true);
    expect(isForeignProsePlan({ chapter_ref: "vol-1-ch-6" }, "vol-1-ch-6")).toBe(false);
    expect(isForeignProsePlan({ chapter_ref: "" }, "vol-1-ch-6")).toBe(false);
    expect(isForeignProsePlan({}, "vol-1-ch-6")).toBe(false);
    expect(isForeignProsePlan({ chapter_ref: "vol-1-ch-5" }, null)).toBe(false);
  });
});
