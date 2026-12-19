// 角色面板首进引导 + 「从简介立主角」（character-bootstrap-from-intro）行为测试。
// c-char-prompt-view 编辑流：点起草＝先出服务端渲染稿提示词（可编辑），点「生成」才出稿，
// 结果段换一个/采纳。手法照 WorldSettingPanel.test.tsx：mock @/lib/api，断言端点调用序与渲染分支。
import { beforeEach, describe, expect, it, vi } from "vitest";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { createRef } from "react";
import CharacterManager, {
  type CharacterSaveHandle,
} from "@/components/novel/settings/CharacterManager";

const apiGet = vi.fn();
const apiPost = vi.fn();
const apiPatch = vi.fn();

vi.mock("@/lib/api", () => ({
  api: {
    get: (...a: unknown[]) => apiGet(...a),
    post: (...a: unknown[]) => apiPost(...a),
    patch: (...a: unknown[]) => apiPatch(...a),
    delete: vi.fn(),
  },
}));

// kbApi 走 request 导出（本文件未 mock）；直接 mock kbApi 方法（c-kb-character）
const kb = vi.hoisted(() => ({ entries: vi.fn(), usePrototype: vi.fn() }));
vi.mock("@/lib/kbApi", async (orig) => {
  const actual = await orig<typeof import("@/lib/kbApi")>();
  return { ...actual, kbApi: { ...actual.kbApi, ...kb } };
});

function emptyList() {
  return {
    count: 0,
    protagonist_id: null,
    gate: { ok: false, no_protagonist: true },
    confirmed: false,
    items: [],
  };
}

function cardData(overrides: Record<string, unknown> = {}) {
  return {
    id: "c1",
    novel_id: "p1",
    seq: 1,
    code: "01",
    name: "\u0000abcdef123456",
    aliases: [] as string[],
    role: "主角",
    persona: "",
    dossier: {},
    cog: {},
    rev: 1,
    created_at: null,
    updated_at: null,
    relations: [],
    ...overrides,
  };
}

function listWith(items: Record<string, unknown>[]) {
  return {
    count: items.length,
    protagonist_id: items.some((i) => i.role === "主角") ? (items.find((i) => i.role === "主角") as { id: string }).id : null,
    gate: { ok: false, no_protagonist: !items.some((i) => i.role === "主角") },
    confirmed: false,
    items,
  };
}

beforeEach(() => {
  vi.clearAllMocks();
  apiGet.mockImplementation((url: string) => {
    if (String(url) === "/novels/p1/characters") return Promise.resolve({ data: emptyList() });
    return Promise.resolve({ data: cardData() });
  });
  apiPost.mockResolvedValue({ data: cardData() });
  apiPatch.mockImplementation((_url: string, _body: unknown) =>
    Promise.resolve({ data: { rev: 2 } }),
  );
});

describe("CharacterManager 首进引导", () => {
  it("空态 + 简介已填：引导卡给两个出口", async () => {
    render(<CharacterManager projectId="p1" introReady />);
    expect(await screen.findByText("简介里已经有主角的线索了")).toBeTruthy();
    expect(screen.getByRole("button", { name: "从简介立主角" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "手动建主角" })).toBeTruthy();
  });

  it("空态 + 简介未填：不给 AI 入口，指引先补简介，手动兜底", async () => {
    render(<CharacterManager projectId="p1" introReady={false} />);
    expect(await screen.findByText(/先去 02 简介写几句/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "从简介立主角" })).toBeNull();
    expect(screen.getByRole("button", { name: "手动建主角" })).toBeTruthy();
  });

  it("空态点「添加角色」首卡默认主角", async () => {
    apiPost.mockResolvedValue({ data: cardData() });
    render(<CharacterManager projectId="p1" introReady />);
    await screen.findByText("简介里已经有主角的线索了");
    fireEvent.click(screen.getByRole("button", { name: /添加角色/ }));
    await waitFor(() => expect(apiPost).toHaveBeenCalled());
    expect(apiPost).toHaveBeenCalledWith("/novels/p1/characters", { name: "", role: "主角" });
  });

  it("非空列表点「添加角色」默认配角", async () => {
    apiGet.mockImplementation((url: string) => {
      if (String(url) === "/novels/p1/characters") {
        return Promise.resolve({ data: listWith([cardData({ name: "张三" })]) });
      }
      return Promise.resolve({ data: cardData({ name: "张三" }) });
    });
    apiPost.mockResolvedValue({ data: cardData({ id: "c2", role: "配角" }) });
    render(<CharacterManager projectId="p1" introReady />);
    await screen.findByText("张三");
    fireEvent.click(screen.getByRole("button", { name: /添加角色/ }));
    await waitFor(() => expect(apiPost).toHaveBeenCalled());
    expect(apiPost).toHaveBeenCalledWith("/novels/p1/characters", { name: "", role: "配角" });
  });
});

describe("CharacterManager 挑原型建卡（c-kb-character）", () => {
  const KB_ENTRY = {
    id: "kb1", genre: "都市", concept: "角色设定", concept_id: "都市:角色设定",
    title: "落魄天才", instruction: "家道中落但心气极高。",
    payload: { archetype: "落魄天才", look: "青衫", w1: "不服" },
    example: "", negative_example: "", when: {}, evidence: "",
    src_kind: "manual", src_novel_name: "", created_at: "", updated_at: "",
  };

  it("挑原型：建卡带 persona/dossier/cog 预填＋计数回写；toast", async () => {
    kb.entries.mockResolvedValue({ entries: [KB_ENTRY], next_cursor: "" });
    kb.usePrototype.mockResolvedValue({ entry_id: "kb1", adopt_count: 1 });
    render(<CharacterManager projectId="p1" introReady />);
    await screen.findByText("简介里已经有主角的线索了");
    fireEvent.click(screen.getByTestId("char-from-prototype"));
    fireEvent.click(await screen.findByText("落魄天才"));
    await waitFor(() =>
      expect(apiPost).toHaveBeenCalledWith("/novels/p1/characters", {
        name: "",
        role: "主角",
        persona: "落魄天才",
        dossier: { look: "青衫" },
        cog: { w1: "不服" },
      }),
    );
    await waitFor(() => expect(kb.usePrototype).toHaveBeenCalledWith("kb1"));
    expect(await screen.findByText("原型已复制进新卡，名字自己起")).toBeTruthy();
  });

  it("建卡失败 toast（计数回写失败不惊动）", async () => {
    kb.entries.mockResolvedValue({ entries: [KB_ENTRY], next_cursor: "" });
    kb.usePrototype.mockRejectedValue(new Error("net"));
    apiPost.mockRejectedValue(new Error("name_taken"));
    render(<CharacterManager projectId="p1" introReady />);
    await screen.findByText("简介里已经有主角的线索了");
    fireEvent.click(screen.getByTestId("char-from-prototype"));
    fireEvent.click(await screen.findByText("落魄天才"));
    expect(await screen.findByText("name_taken")).toBeTruthy();
  });
});


describe("CharacterManager 从简介立主角 · 统一助手入口", () => {
  it("空态按钮发 onAskAssistant 指令，不直调 bootstrap preview/draft，也不出旧弹窗", async () => {
    const asks: string[] = [];
    render(
      <CharacterManager projectId="p1" introReady onAskAssistant={(m) => asks.push(m)} />,
    );
    fireEvent.click(await screen.findByTestId("char-bootstrap"));
    expect(asks[0]).toContain("从简介立主角");
    expect(apiPost).not.toHaveBeenCalled();
    expect(screen.queryByTestId("char-ai-card")).toBeNull();
  });
});
