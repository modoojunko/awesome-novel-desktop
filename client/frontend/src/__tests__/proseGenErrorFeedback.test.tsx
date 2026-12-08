/** 生成失败反馈进对话窗口·集成钉（c-dock-gen-error-feedback）：真 ChapterWorkspace＋
 *  ProsePane 挂载（harness 口径同 renweiChapterReset——jsdom 里 TipTap 可跑，不 mock
 *  ProsePane）。钉两根接线，防未来重构拆线测试不红：
 *  1) 宿主 onProseError → ProsePane 生成流 onError 上抛「正文生成失败：…」；
 *  2) 失败路径 toast 退役（原 toast 3 秒即焚，方案卡还停在「已开始生成」无从对账）。
 *  驱动方式：ProseHandle.startWriting 开流；@/lib/ai 打桩捕 handlers 手动 onError。
 *  thinking_timeout 另有超时卡（c-thinking-display ④），不走本链路，不在钉内。
 */
import { createRef, type RefObject } from "react";
import { act, render, waitFor } from "@testing-library/react";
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

  it("整章生成流 onError：onProseError 收到带前缀消息；toast 退役不再弹", async () => {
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
    // 开流（waitFor 重试兼作编辑器就绪等待）；捕 handlers 后手动打错误事件
    await waitFor(() => {
      act(() => {
        proseRef.current?.startWriting();
      });
      expect(aiState.streamChapterWrite).toHaveBeenCalled();
    });
    const handlers = aiState.streamChapterWrite.mock.calls[0][2] as {
      onError: (e: string, kind?: string) => void;
    };
    act(() => handlers.onError("模型返回为空"));
    await waitFor(() =>
      expect(onProseError).toHaveBeenCalledWith("正文生成失败：模型返回为空"),
    );
    expect(vi.mocked(toast.error)).not.toHaveBeenCalled();
  });
});
