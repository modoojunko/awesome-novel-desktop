import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import BookKnowledgeView from "@/components/novel/knowledge/BookKnowledgeView";

const mocks = vi.hoisted(() => ({
  listCharacters: vi.fn(),
  getCharacter: vi.fn(),
  getWorld: vi.fn(),
  listHooks: vi.fn(),
  loadMemory: vi.fn(),
  entries: vi.fn(),
  bookItems: vi.fn(),
  timeline: vi.fn(),
  syncPreview: vi.fn(),
  syncApply: vi.fn(),
  disable: vi.fn(),
  remove: vi.fn(),
  clear: vi.fn(),
  toast: vi.fn(),
}));

vi.mock("@/lib/api", () => ({ api: { get: (...a: unknown[]) => mocks.getWorld(...a) }, errMessage: (_e: unknown, fallback: string) => fallback }));
vi.mock("@/lib/charactersApi", () => ({ charactersApi: { list: (...a: unknown[]) => mocks.listCharacters(...a), get: (...a: unknown[]) => mocks.getCharacter(...a) } }));
vi.mock("@/lib/hooksApi", () => ({ hooksApi: { list: (...a: unknown[]) => mocks.listHooks(...a) } }));
vi.mock("@/lib/chatApi", () => ({
  loadBookMemoryManagement: (...a: unknown[]) => mocks.loadMemory(...a),
  setBookMemoryDisabled: (...a: unknown[]) => mocks.disable(...a),
  deleteBookMemory: (...a: unknown[]) => mocks.remove(...a),
  clearBookMemoryGroup: (...a: unknown[]) => mocks.clear(...a),
}));
vi.mock("@/lib/kbApi", () => ({ kbApi: { bookScopeEntries: (...a: unknown[]) => mocks.entries(...a), bookScopeSyncPreview: (...a: unknown[]) => mocks.syncPreview(...a), bookScopeSyncApply: (...a: unknown[]) => mocks.syncApply(...a) } }));
vi.mock("@/lib/bookKnowledgeApi", () => ({ bookKnowledgeApi: { items: (...a: unknown[]) => mocks.bookItems(...a), timeline: (...a: unknown[]) => mocks.timeline(...a) } }));
vi.mock("@/lib/toast", () => ({ toast: { success: (...a: unknown[]) => mocks.toast(...a), error: (...a: unknown[]) => mocks.toast(...a), info: (...a: unknown[]) => mocks.toast(...a) } }));

const charBase = { novel_id: "p1", seq: 1, code: "#C-1", aliases: [], dossier: {}, cog: {}, rev: 1, created_at: null, updated_at: null, first_chapter: 1 };
const entryBase = { novel_id: "p1", concept_id: "", genre: "科幻", instruction: "", example: "", negative_example: "", payload: {}, when: {}, evidence: "", source_kind: "book_copy", source_key: "s", source_ref: "sr", source_novel_name: "", origin: "manual", source_layer: "account", source_version: 1, local_modified: false, source_state: "available", resolved_source_version: null, version: 1, rev: 1, updated_at: null };

beforeEach(() => {
  mocks.listCharacters.mockResolvedValue({ items: [{ ...charBase, id: "lin", name: "林野", role: "主角", persona: "先做再说" }, { ...charBase, id: "aj", name: "阿蓟", role: "配角", persona: "先怀疑再靠近" }] });
  mocks.getCharacter.mockImplementation(async (_p: string, id: string) => id === "lin" ? { ...charBase, id: "lin", name: "林野", role: "主角", persona: "先做再说", relations: [{ id: "r1", owner_id: "lin", other_id: "aj", other_name: "阿蓟", rel_type: "搭档", stance: "尚未完全信任", note: "互相试探", ch_ref: "第3章", rev: 1 }] } : { ...charBase, id: "aj", name: "阿蓟", role: "配角", persona: "先怀疑再靠近", relations: [{ id: "r2", owner_id: "aj", other_id: "lin", other_name: "林野", rel_type: "搭档", stance: "仍在试探", note: "互不摊牌", ch_ref: "第3章", rev: 1 }] });
  mocks.getWorld.mockResolvedValue({ stage: "旧星区与主星", power: "跃迁必须沿旧航标", extra: [{ key: "地理与风物", value: "旧星区没有稳定通信" }] });
  mocks.listHooks.mockResolvedValue({ items: [] });
  mocks.loadMemory.mockResolvedValue({ novel_id: "p1", entry: {}, main_entry: {}, groups: [{ key: "for_body", label: "用于正文", count: 1, items: [{ id: "m1", kind: "writing_rule", content: "对白不放三连碎片", status: "active", status_label: "有效", disabled: false, cleared: false, actions: ["disable", "delete"], source: { kind: "interaction" } }] }, { key: "for_chat", label: "只用于对话", count: 0, items: [], subgroups: [{ key: "notes", label: "笔记", count: 0, items: [] }, { key: "decisions", label: "项目决定", count: 0, items: [] }] }], inactive: { key: "inactive", label: "已停用/已清除", count: 1, items: [{ id: "m2", kind: "writing_rule", content: "已清除的旧规矩", status: "cleared", status_label: "已清除", disabled: false, cleared: true, actions: ["delete"], source: { kind: "interaction" } }] }, counts: { for_body: 1, notes: 0, decisions: 0, inactive: 1 }, clear_groups: [] });
  mocks.entries.mockResolvedValue({ count: 2, items: [{ ...entryBase, id: "k1", title: "冷峻底色", concept: "文风", definition: "少形容词" }, { ...entryBase, id: "k2", title: "星海铁律", concept: "世界设定", definition: "旧星区没有稳定通信" }] });
  mocks.syncPreview.mockResolvedValue({ novel_id: "p1", include_baseline: false, groups: [], pending_count: 0, has_changes: false, summary: "" });
  mocks.bookItems.mockResolvedValue({ count: 1, items: [{ name: "半块玉佩", summary: "一块旧航标玉佩", holder: "林野", status: "active", first_chapter: { chapter_id: "c1", chapter_ref: "vol-1-ch-1", chapter_no: 1, chapter_title: "灰港" }, changes: [{ id: "ch1", chapter_id: "c1", chapter_ref: "vol-1-ch-1", chapter_no: 1, chapter_title: "灰港", volume_id: "v1", volume_no: 1, volume_title: "第一卷", change_type: "obtain", change_type_label: "获得", holder_name: "阿蓟", detail: "灰港得到半块玉佩", evidence: "她拾起半块玉佩", sort_order: 1, is_current: false }, { id: "ch2", chapter_id: "c2", chapter_ref: "vol-1-ch-2", chapter_no: 2, chapter_title: "旧星区", volume_id: "v1", volume_no: 1, volume_title: "第一卷", change_type: "transfer", change_type_label: "易手", holder_name: "林野", detail: "旧星区入口交给林野", evidence: "阿蓟把玉佩递了过去", sort_order: 2, is_current: true }] }], manual_entries: [] });
  mocks.timeline.mockResolvedValue({ count: 2, events: [{ id: "item:ch2", chapter_id: "c2", chapter_ref: "vol-1-ch-2", chapter_no: 2, chapter_title: "旧星区", volume_id: "v1", volume_no: 1, volume_title: "第一卷", kind: "item", kind_label: "物品", title: "半块玉佩 · 易手", detail: "旧星区入口交给林野", source: "章档 · 物品变化", evidence: "阿蓟把玉佩递了过去", sort_order: 2, kind_order: 2 }, { id: "hook:1", chapter_id: "c1", chapter_ref: "vol-1-ch-1", chapter_no: 1, chapter_title: "灰港", volume_id: "v1", volume_no: 1, volume_title: "第一卷", kind: "hook", kind_label: "伏笔", title: "伏笔 #0001 · 悬念 · 引入：旧航标熄灭", detail: "旧航标熄灭", source: "伏笔台账 · 引入", evidence: "", sort_order: 1, kind_order: 4 }] });
  mocks.syncApply.mockResolvedValue({ message: "已同步" });
  Object.values(mocks).forEach((m) => { if (typeof m.mockClear === "function") m.mockClear(); });
});

describe("BookKnowledgeView", () => {
  it("搜索跨树生效，写作知识可按概念筛选", async () => {
    render(<BookKnowledgeView projectId="p1" />);
    await screen.findByRole("heading", { name: "本书知识" });
    const search = screen.getByLabelText("搜索本书知识");
    fireEvent.change(search, { target: { value: "旧星区" } });
    expect(screen.getByRole("heading", { name: "搜索：旧星区" })).toBeDefined();
    expect(screen.getAllByText("旧星区没有稳定通信").length).toBeGreaterThan(0);
    fireEvent.change(search, { target: { value: "" } });
    const tree = screen.getByLabelText("本书知识目录");
    fireEvent.click(within(tree).getByRole("button", { name: /^写作知识/ }));
    fireEvent.click(within(tree).getByRole("button", { name: /^文风/ }));
    expect(screen.getByRole("heading", { name: "写作知识 · 文风" })).toBeDefined();
    expect(screen.getByText("冷峻底色")).toBeDefined();
    expect(screen.queryByText("星海铁律")).toBeNull();
  });

  it("角色关系双向边不重叠，可在图/列表间切换", async () => {
    const { container } = render(<BookKnowledgeView projectId="p1" />);
    await screen.findByRole("heading", { name: "本书知识" });
    fireEvent.click(within(screen.getByLabelText("本书知识目录")).getByRole("button", { name: /角色关系/ }));
    await waitFor(() => expect(container.querySelectorAll(".bkk-edge").length).toBe(2));
    const lines = Array.from(container.querySelectorAll(".bkk-edge")).map((line) => [line.getAttribute("x1"), line.getAttribute("y1"), line.getAttribute("x2"), line.getAttribute("y2")]);
    expect(lines[0]).not.toEqual(lines[1]);
    fireEvent.click(screen.getByRole("button", { name: "列表" }));
    expect(screen.getAllByText(/林野 → 阿蓟/).length).toBeGreaterThan(0);
    expect(screen.getAllByText(/阿蓟 → 林野/).length).toBeGreaterThan(0);
  });

  it("物品变化与时间线使用聚合接口数据", async () => {
    render(<BookKnowledgeView projectId="p1" />);
    await screen.findByRole("heading", { name: "本书知识" });
    const tree = screen.getByLabelText("本书知识目录");
    fireEvent.click(within(tree).getByRole("button", { name: /^物品变化/ }));
    expect(screen.getByText("半块玉佩 · 易手")).toBeDefined();
    expect(screen.getByText("旧星区入口交给林野")).toBeDefined();
    fireEvent.click(within(tree).getByRole("button", { name: /^时间线/ }));
    expect(screen.getByRole("heading", { name: "时间线" })).toBeDefined();
    expect(screen.getByText("半块玉佩 · 易手")).toBeDefined();
    expect(screen.getByText(/第1卷 · 第2章 旧星区 · 章档/)).toBeDefined();
  });

  it("已清除记忆默认折叠且只显示删除，不显示停用", async () => {
    render(<BookKnowledgeView projectId="p1" />);
    await screen.findByRole("heading", { name: "本书知识" });
    fireEvent.click(within(screen.getByLabelText("本书知识目录")).getByRole("button", { name: /写作记忆/ }));
    expect(screen.queryByText("已清除的旧规矩")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "展开" }));
    expect(screen.getByText("已清除的旧规矩")).toBeDefined();
    const inactive = screen.getByText("已清除的旧规矩").closest(".bkk-memory-item") as HTMLElement;
    expect(within(inactive).queryByRole("button", { name: "停用" })).toBeNull();
    expect(within(inactive).getByRole("button", { name: "删除" })).toBeDefined();
  });
});
