/** c-retire-settings-ai-routes：伏笔 AI 只走 onAskAssistant；人工 CRUD 不回归。 */
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import HooksLedgerPanel from "@/components/novel/workbench/HooksLedgerPanel";
import HooksSettingForm from "@/components/novel/settings/HooksSettingForm";
import { HOOKS_ASK_COMMANDS, type HooksSelection } from "@/lib/chatRegistry";

const apiState = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn(),
  patch: vi.fn(),
  delete: vi.fn(),
}));
vi.mock("@/lib/api", () => ({ api: apiState }));

const toastState = vi.hoisted(() => ({
  error: vi.fn(),
  success: vi.fn(),
  info: vi.fn(),
}));
vi.mock("@/lib/toast", () => ({ toast: toastState }));

const TREE = [
  {
    ref: "vol-1",
    title: "第一卷",
    summary: "",
    chapter_count: 2,
    chapters: [
      { id: "c1", chapter: 1, ref: "vol-1-ch-1", title: "第一章", status: "archived", volume: 1, word_count: 0 },
      { id: "c2", chapter: 2, ref: "vol-1-ch-2", title: "风起渡口", status: "outline", volume: 1, word_count: 0 },
    ],
  },
];

const HOOKS = [
  {
    id: "h1",
    novel_id: "p1",
    seq: 1,
    code: "#H-0001",
    description: "谁在暗中跟着她",
    type: "mystery",
    priority: 1,
    status: "active" as const,
    introduced_chapter_id: "c2",
    planned_chapter_id: "c2",
    resolved_chapter_id: null,
    mentioned_chapter_id: null,
    payoff_note: "",
    created_at: null,
    updated_at: null,
  },
  {
    id: "h2",
    novel_id: "p1",
    seq: 2,
    code: "#H-0002",
    description: "旧航图的缺口",
    type: "clue",
    priority: 2,
    status: "active" as const,
    introduced_chapter_id: "c1",
    planned_chapter_id: null,
    resolved_chapter_id: null,
    mentioned_chapter_id: null,
    payoff_note: "",
    created_at: null,
    updated_at: null,
  },
];

function mockList(items = HOOKS) {
  apiState.get.mockImplementation(async (path: string) => {
    if (path === "/novels/p1/hooks") {
      return { data: { count: items.length, items } };
    }
    if (path === "/novels/p1/volumes") return TREE;
    throw new Error("unexpected GET " + path);
  });
}

beforeEach(() => {
  apiState.get.mockReset();
  apiState.post.mockReset();
  apiState.patch.mockReset();
  apiState.delete.mockReset();
  toastState.error.mockReset();
  toastState.success.mockReset();
  toastState.info.mockReset();
});

describe("HooksLedgerPanel AI → 统一助手", () => {
  it("空态起草按钮只发 onAskAssistant 指令，零旧 hooks AI 请求、无旧弹窗", async () => {
    mockList([]);
    const asks: string[] = [];
    render(
      <HooksLedgerPanel
        projectId="p1"
        chapterRef="vol-1-ch-2"
        onAskAssistant={(m) => asks.push(m)}
      />,
    );
    await waitFor(() =>
      expect(document.querySelector('[data-od-id="btn-empty-ai"]')).toBeTruthy(),
    );
    const btn = document.querySelector('[data-od-id="btn-empty-ai"]') as HTMLButtonElement;
    fireEvent.click(btn);
    expect(asks).toEqual([HOOKS_ASK_COMMANDS.draft]);
    expect(apiState.post).not.toHaveBeenCalled();
    expect(apiState.patch).not.toHaveBeenCalled();
    const paths = [
      ...apiState.get.mock.calls,
      ...apiState.post.mock.calls,
      ...apiState.patch.mock.calls,
      ...apiState.delete.mock.calls,
    ].map(([path]) => String(path));
    expect(paths.some((p) => p.includes("/settings/" + "ai/"))).toBe(false);
    expect(screen.queryByTestId("hooks-ai-card")).toBeNull();
  });

  it("助手不可用（未传 onAskAssistant）：起草按钮禁用，不回退旧接口/弹窗", async () => {
    mockList([]);
    render(<HooksLedgerPanel projectId="p1" chapterRef="vol-1-ch-2" />);
    await waitFor(() =>
      expect(document.querySelector('[data-od-id="btn-empty-ai"]')).toBeTruthy(),
    );
    const btn = document.querySelector('[data-od-id="btn-empty-ai"]') as HTMLButtonElement;
    expect(btn).toBeDisabled();
    fireEvent.click(btn);
    expect(apiState.post).not.toHaveBeenCalled();
    expect(screen.queryByTestId("hooks-ai-card")).toBeNull();
  });

  it("选中伏笔变化上报宿主（dock chips 的选中伏笔参数来源）", async () => {
    mockList();
    const selections: Array<HooksSelection | null> = [];
    render(
      <HooksLedgerPanel
        projectId="p1"
        chapterRef="vol-1-ch-2"
        onSelectionChange={(h) => selections.push(h)}
      />,
    );
    await screen.findAllByText("谁在暗中跟着她");
    await waitFor(() => expect(selections.at(-1)).toMatchObject({ id: "h1", code: "#H-0001" }));
    fireEvent.click(screen.getByText("旧航图的缺口"));
    await waitFor(() => expect(selections.at(-1)).toMatchObject({ id: "h2", description: "旧航图的缺口" }));
    // 当前编辑值随选中项变化实时上报（Agent 工具不读库旧文）
    const desc = document.querySelector('[data-od-id="input-hook-desc"]') as HTMLTextAreaElement;
    fireEvent.change(desc, { target: { value: "旧航图的缺口 · 已改" } });
    await waitFor(() =>
      expect(selections.at(-1)).toMatchObject({ id: "h2", description: "旧航图的缺口 · 已改" }),
    );
  });
});

describe("HooksLedgerPanel 人工 CRUD 保留", () => {
  it("添加→编辑自动保存 PATCH→删除→撤销恢复全部仍走普通 hooks API", async () => {
    mockList();
    apiState.post.mockImplementation(async (path: string, body: unknown) => {
      if (path === "/novels/p1/hooks") {
        return {
          data: {
            ...HOOKS[0],
            id: "h-new",
            seq: 3,
            code: "#H-0003",
            description: "",
            ...(body as object),
          },
        };
      }
      if (path === "/novels/p1/hooks/h-new/restore") return { data: HOOKS[0] };
      throw new Error("unexpected POST " + path);
    });
    apiState.patch.mockImplementation(async (path: string, body: unknown) => ({
      data: { ...HOOKS[0], ...(body as object), id: path.split("/").pop() },
    }));
    apiState.delete.mockImplementation(async (path: string) => ({
      data: { receipt: "已删除", undo: { token: "tok-1", hook_id: path.split("/").pop() } },
    }));

    render(<HooksLedgerPanel projectId="p1" chapterRef="vol-1-ch-2" />);
    await screen.findAllByText("谁在暗中跟着她");

    fireEvent.click(document.querySelector('[data-od-id="btn-add-hook"]') as HTMLButtonElement);
    await waitFor(() =>
      expect(apiState.post).toHaveBeenCalledWith("/novels/p1/hooks", {}),
    );
    await waitFor(() =>
      expect(document.querySelector('[data-od-id="input-hook-desc"]')).toBeTruthy(),
    );
    const desc = document.querySelector('[data-od-id="input-hook-desc"]') as HTMLTextAreaElement;
    fireEvent.change(desc, { target: { value: "新伏笔" } });
    await waitFor(
      () =>
        expect(apiState.patch).toHaveBeenCalledWith("/novels/p1/hooks/h-new", {
          description: "新伏笔",
        }),
      { timeout: 2000 },
    );

    fireEvent.click(document.querySelector('[data-od-id="btn-del-hook"]') as HTMLButtonElement);
    await waitFor(() => expect(apiState.delete).toHaveBeenCalledWith("/novels/p1/hooks/h-new"));
    const undo = await screen.findByText("撤销");
    fireEvent.click(undo);
    await waitFor(() =>
      expect(apiState.post).toHaveBeenCalledWith("/novels/p1/hooks/h-new/restore", {
        token: "tok-1",
      }),
    );
  });
});

describe("HooksSettingForm AI → 统一助手", () => {
  it("空态起草按钮只发 onAskAssistant，不发旧 hooks AI POST", async () => {
    mockList([]);
    const asks: string[] = [];
    render(
      <HooksSettingForm
        projectId="p1"
        settingKey="hooks"
        onAskAssistant={(m) => asks.push(m)}
      />,
    );
    await waitFor(() =>
      expect(document.querySelector('[data-od-id="btn-empty-ai"]')).toBeTruthy(),
    );
    const btn = document.querySelector('[data-od-id="btn-empty-ai"]') as HTMLButtonElement;
    fireEvent.click(btn);
    expect(asks).toEqual([HOOKS_ASK_COMMANDS.draft]);
    expect(apiState.post).not.toHaveBeenCalled();
    expect(screen.queryByTestId("hooks-ai-card")).toBeNull();
  });
});
