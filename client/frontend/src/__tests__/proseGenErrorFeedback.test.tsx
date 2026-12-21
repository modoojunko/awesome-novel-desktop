/** 生成失败反馈进对话窗口·集成钉（c-dock-gen-error-feedback）：真 ChapterWorkspace＋
 *  ProsePane 挂载（harness 口径同 renweiChapterReset——jsdom 里 TipTap 可跑，不 mock
 *  ProsePane）。钉两根接线，防未来重构拆线测试不红：
 *  1) 宿主 onProseError → ProsePane 生成流 onError 上抛「正文生成失败：…」；
 *  2) 失败路径 toast 退役（原 toast 3 秒即焚，方案卡还停在「已开始生成」无从对账）。
 *  驱动方式：ProseHandle.startWriting 开流；@/lib/ai 打桩捕 handlers 手动 onError。
 *  thinking_timeout 另有超时卡（c-thinking-display ④），不走本链路，不在钉内。
 */
import { createRef, type RefObject } from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

const apiState = vi.hoisted(() => ({
  get: vi.fn(),
  put: vi.fn(),
  post: vi.fn(),
  patch: vi.fn(),
  delete: vi.fn(),
}));
vi.mock("@/lib/api", () => ({
  api: apiState,
  request: vi.fn(async () => ({ polished: false })),
}));

vi.mock("@/lib/toast", () => ({
  toast: {
    success: vi.fn(() => 101),
    error: vi.fn(() => 102),
    info: vi.fn(() => 103),
    dismiss: vi.fn(),
  },
  useToasts: () => [],
  Toaster: () => null,
}));

const aiState = vi.hoisted(() => ({
  // 返回 abort 句柄（真流是带 .abort() 的对象；卸载清理会调）
  streamChapterWrite: vi.fn((_pid: unknown, _ref: unknown, _h: unknown) => ({ abort: () => {} })),
  streamChapterRefill: vi.fn((_pid: unknown, _ref: unknown, _h: unknown) => ({ abort: () => {} })),
}));
vi.mock("@/lib/ai", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/ai")>();
  return {
    ...actual,
    streamChapterWrite: aiState.streamChapterWrite,
    streamChapterRefill: aiState.streamChapterRefill,
    fetchEffectiveModel: vi.fn(async () => "deepseek-flash"),
  };
});

import { toast } from "@/lib/toast";
import ChapterWorkspace from "@/components/novel/workbench/ChapterWorkspace";
import { INITIAL_PROSE_AI_STATE, type ProseHandle } from "@/components/novel/workbench/ProsePane";
import { resetChapterStoresForTest } from "@/hooks/useChapterData";

const REF = "vol-1-ch-2";
const PROSE = "晨光从百叶缝里切进来。\n他把杯子往桌上一放。";

function chapter() {
  return {
    volume: 1,
    chapter: 2,
    title: "锚点",
    status: "draft",
    outline: { summary: "陆沉查舱段结构" },
    prose: PROSE,
  };
}

/** 章纲/卷树最小桩（同 renweiChapterReset 口径） */
function makeOutline() {
  const map = new Map<string, unknown>([[REF, chapter()]]);
  return {
    volumes: [
      {
        ref: "vol-1",
        title: "第一卷",
        chapters: [
          { chapter: 2, title: "锚点", archived: false, has_prose: true, word_count: 20 },
        ],
      },
    ],
    chaptersMap: map,
    loadChapterData: vi.fn(async () => map.get(REF)),
    saveChapter: vi.fn(async () => ({})),
    confirmChapter: vi.fn(async () => {}),
    unconfirmChapter: vi.fn(async () => {}),
    refetchTree: vi.fn(async () => {}),
  };
}

const wb = {
  volumes: [
    { name: "vol-1", chapters: [{ chapter: 2, title: "锚点", archived: false }] },
  ],
  refresh: vi.fn(async () => {}),
};

describe("生成失败回灌对话窗口（c-dock-gen-error-feedback）", () => {
  let proseRef: RefObject<ProseHandle | null>;
  let onProseError: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    resetChapterStoresForTest();
    proseRef = createRef();
    onProseError = vi.fn();
    apiState.get.mockImplementation(async () => chapter());
    apiState.put.mockResolvedValue({});
  });

  function renderWorkspace() {
    render(
      <MemoryRouter>
        <ChapterWorkspace
          projectId="p1"
          chapterRef={REF}
          outline={makeOutline() as never}
          wb={wb as never}
          isPro
          proseRef={proseRef}
          aiState={INITIAL_PROSE_AI_STATE}
          onAIStateChange={() => {}}
          bookWords={20}
          onRailData={() => {}}
          aiWriteSignal={0}
          onProseError={onProseError as never}
          onRevert={() => {}}
          onTreeRefresh={async () => {}}
        />
      </MemoryRouter>,
    );
  }

  async function startAndCapture() {
    // 先等章数据灌进编辑器：编辑器未就绪时 startWriting 清的是空文档，随后
    // load 又把旧稿灌回来（替换写的「开始即清空」前提不成立）。
    await waitFor(() => expect(proseRef.current?.getProse()).toBe(PROSE));
    act(() => {
      proseRef.current?.startWriting();
    });
    await waitFor(() => expect(aiState.streamChapterWrite).toHaveBeenCalled());
    return aiState.streamChapterWrite.mock.calls[0][2] as {
      onChunk: (t: string) => void;
      onError: (e: string, kind?: string) => void;
    };
  }

  it("整章生成流 onError：onProseError 收到带前缀消息；toast 退役不再弹", async () => {
    renderWorkspace();
    const handlers = await startAndCapture();
    act(() => handlers.onError("模型返回为空"));
    await waitFor(() =>
      expect(onProseError).toHaveBeenCalledWith("正文生成失败：模型返回为空"),
    );
    expect(vi.mocked(toast.error)).not.toHaveBeenCalled();
  });

  it("空白 chunk + empty_prose：旧稿回填，不把空稿自动保存（c-prose-empty-guard）", async () => {
    renderWorkspace();
    const handlers = await startAndCapture();
    // 上游只发过空白 text_delta（归一后无正文）→ 服务端 empty_prose 失败
    expect(proseRef.current?.getProse()).toBe("");
    act(() => handlers.onChunk("\n"));
    expect(proseRef.current?.getProse()).toBe("");
    act(() =>
      handlers.onError("模型把输出预算全用在思考上，没有产出正文", "empty_prose"),
    );
    await waitFor(() => expect(proseRef.current?.getProse()).toBe(PROSE));
    const emptySaves = apiState.put.mock.calls.filter(([url, body]) => {
      const u = String(url);
      return u.includes("/prose") && (body as { prose?: string } | undefined)?.prose === "";
    });
    expect(emptySaves).toHaveLength(0);
  });

  it("补足字数进入真实流式态：generating 出现并在 onDone 后收口合并整章", async () => {
    renderWorkspace();
    await waitFor(() => expect(proseRef.current?.getProse()).toBe(PROSE));
    fireEvent.click(screen.getByRole("tab", { name: /^正文/ }));
    fireEvent.click(await screen.findByTestId("prose-edit"));
    const editor = document.querySelector(".editor") as HTMLElement;
    await waitFor(() => expect(editor).toHaveAttribute("contenteditable", "true"));
    const refill = await screen.findByTestId("prose-refill");
    fireEvent.click(refill);
    await waitFor(() => expect(aiState.streamChapterRefill).toHaveBeenCalled());
    await waitFor(() => expect(editor.classList.contains("generating")).toBe(true));
    const handlers = aiState.streamChapterRefill.mock.calls[0][2] as {
      onChunk: (t: string) => void;
      onDone: (full: string, meta?: unknown) => void;
    };
    act(() => handlers.onChunk("他把门反锁，坐下来等。"));
    expect(editor.classList.contains("generating")).toBe(true);
    act(() => handlers.onDone(`${PROSE}\n他把门反锁，坐下来等。`, {}));
    await waitFor(() => expect(editor.classList.contains("generating")).toBe(false));
    expect(proseRef.current?.getProse()).toContain("他把门反锁，坐下来等。");
  });
});
