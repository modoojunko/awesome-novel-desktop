/** c-agent-kb-memory 3.5/4.2：设定 › 写作记忆管理页（服务端投影、分组、逐条操作、按组清空）。 */
import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";

const api = vi.hoisted(() => ({
  load: vi.fn(),
  disable: vi.fn(),
  delete: vi.fn(),
  clear: vi.fn(),
}));
vi.mock("@/lib/chatApi", () => ({
  loadBookMemoryManagement: api.load,
  setBookMemoryDisabled: api.disable,
  deleteBookMemory: api.delete,
  clearBookMemoryGroup: api.clear,
}));

import WritingMemoryPanel from "@/components/novel/settings/WritingMemoryPanel";
import type { BookMemoryItem, BookMemoryManagement } from "@/lib/chatApi";

function item(partial: Partial<BookMemoryItem> & { id: string; kind: string }): BookMemoryItem {
  const status = partial.status ?? "active";
  return {
    content: `内容 ${partial.id}`,
    effective: status === "active",
    status_label: status === "active" ? "有效" : status === "disabled" ? "停用" : "已清除",
    cleared: status === "cleared",
    disabled: status === "disabled",
    cleared_at: null,
    disabled_at: null,
    created_at: "2026-12-01T00:00:00",
    updated_at: "2026-12-02T00:00:00",
    revision: `rev-${partial.id}`,
    version: `ver-${partial.id}`,
    updated_version: "2026-12-02T00:00:00",
    source: { kind: "user_message", message_id: `msg-${partial.id}`, interaction_id: null, consent_kind: "explicit" },
    actions: status === "disabled" ? ["enable", "delete"] : status === "cleared" ? ["delete"] : ["disable", "delete"],
    locator: `settings.writing-memory:${partial.id}`,
    anchor: `writing-memory-${partial.id}`,
    ...partial,
  } as BookMemoryItem;
}

function memory(overrides: Partial<BookMemoryManagement> = {}): BookMemoryManagement {
  const body = [item({ id: "w1", kind: "writing_rule" })];
  const notes = [item({ id: "n1", kind: "note", source: { kind: "user_message", message_id: "msg-n1" } })];
  const decisions = [
    item({
      id: "d1", kind: "decision", content: "沿用第一人称", reason: "让叙事一致",
      source: { kind: "book_decisions", message_id: null, interaction_id: null },
    }),
  ];
  const inactive = [
    item({ id: "w0", kind: "writing_rule", status: "disabled" }),
    item({ id: "n0", kind: "note", status: "cleared", cleared_at: "2026-12-03T00:00:00" }),
  ];
  return {
    novel_id: "p1",
    entry: { key: "settings.writing_memory", label: "设定 › 写作记忆", always_visible: true },
    main_entry: { key: "settings.writing_memory", label: "设定 › 写作记忆", always_visible: true },
    groups: [
      {
        key: "for_body", label: "用于正文", description: "已确认、当前有效且未清除/停用的写作规矩",
        kind: "writing_rule", count: body.length, items: body,
      },
      {
        key: "for_chat", label: "只用于对话", description: "笔记与项目决定（不进正文）", count: notes.length + decisions.length,
        items: [],
        subgroups: [
          { key: "notes", label: "笔记", kind: "note", count: notes.length, items: notes },
          { key: "decisions", label: "项目决定", kind: "decision", count: decisions.length, items: decisions },
        ],
      },
    ],
    inactive: { key: "inactive", label: "已停用/已清除（不再注入）", count: inactive.length, items: inactive },
    counts: { for_body: 1, notes: 1, decisions: 1, inactive: 2 },
    clear_groups: [
      { key: "clear_writing_rules", label: "清空用于正文的规矩", kind: "writing_rule", enabled: true },
      { key: "clear_notes", label: "清空对话笔记", kind: "note", enabled: true },
    ],
    profile_entry: { key: "control_center.writer_profile", label: "控制中心 › 作家画像" },
    profile: {
      status: "active", paused: false, cleared: false, cleared_at: "2026-12-03T00:00:00",
      has_content: true, pending_proposal_count: 2,
    },
    ...overrides,
  };
}

beforeEach(() => {
  api.load.mockReset().mockResolvedValue(memory());
  api.disable.mockReset().mockResolvedValue({ ok: true, disabled: true });
  api.delete.mockReset().mockResolvedValue({ ok: true, id: "w1", deleted: true });
  api.clear.mockReset().mockResolvedValue({ ok: true });
});

describe("WritingMemoryPanel · 服务端投影", () => {
  it("渲染用于正文 / 只用于对话（笔记/项目决定）/ 停用或已清、真实计数、来源版本与状态", async () => {
    const onOpen = vi.fn();
    render(<WritingMemoryPanel projectId="p1" onOpenWriterProfile={onOpen} />);
    await waitFor(() => expect(screen.getByTestId("writing-memory-panel")).toBeTruthy());
    expect(api.load).toHaveBeenCalledWith("p1");
    expect(screen.getByTestId("writing-memory-group-label-for_body").textContent).toBe("用于正文");
    expect(screen.getByTestId("writing-memory-group-count-for_body").textContent).toBe("1");
    expect(screen.getByTestId("writing-memory-group-label-for_chat").textContent).toBe("只用于对话");
    expect(screen.getByTestId("writing-memory-subgroup-label-notes").textContent).toBe("笔记");
    expect(screen.getByTestId("writing-memory-subgroup-label-decisions").textContent).toBe("项目决定");
    expect(screen.getByTestId("writing-memory-group-label-inactive").textContent).toContain("已停用/已清除");
    expect(screen.getByTestId("writing-memory-item-version-w1").textContent).toContain("ver-w1");
    expect(screen.getByTestId("writing-memory-item-source-w1").textContent).toContain("msg-w1");
    expect(screen.getByTestId("writing-memory-item-status-w1").textContent).toBe("当前：有效");
    expect(screen.getByTestId("writing-memory-item-d1").getAttribute("data-kind")).toBe("decision");
    expect(screen.getByTestId("writing-memory-item-w0").getAttribute("data-effective")).toBe("false");
    expect(screen.getByTestId("writing-memory-item-w0").getAttribute("data-locator")).toContain("w0");
    // 两个 clear 入口只在正文组/笔记组；项目决定没有批量清空
    expect(screen.getByTestId("writing-memory-clear-clear_writing_rules")).toBeTruthy();
    expect(screen.getByTestId("writing-memory-clear-clear_notes")).toBeTruthy();
    expect(screen.queryByTestId("writing-memory-clear-clear_decisions")).toBeNull();
    expect(screen.getByTestId("writing-memory-subgroup-decisions").textContent).toContain("无批量清空");
    // 画像状态/水位/pending 数 + 打开画像入口
    expect(screen.getByTestId("writing-memory-profile-status").textContent).toBe("画像有效");
    expect(screen.getByTestId("writing-memory-profile-cleared-at").textContent).toContain("清除水位");
    expect(screen.getByTestId("writing-memory-profile-pending-count").textContent).toContain("2 条");
    fireEvent.click(screen.getByTestId("writing-memory-profile-open"));
    expect(onOpen).toHaveBeenCalledTimes(1);
  });

  it("逐条停用/恢复调用对应端点并重拉服务端投影；状态按新投影更新", async () => {
    const base = memory();
    const after = memory({
      groups: [
        { key: "for_body", label: "用于正文", count: 0, items: [] },
        base.groups[1]!,
      ],
      counts: { for_body: 0, notes: 1, decisions: 1, inactive: 3 },
      inactive: { ...base.inactive, count: 3 },
    });
    api.load.mockResolvedValueOnce(memory()).mockResolvedValue(after);
    render(<WritingMemoryPanel projectId="p1" />);
    await waitFor(() => expect(screen.getByTestId("writing-memory-disable-w1")).toBeTruthy());
    fireEvent.click(screen.getByTestId("writing-memory-disable-w1"));
    await waitFor(() => expect(api.disable).toHaveBeenCalledWith("p1", "w1", true));
    await waitFor(() => expect(screen.getByTestId("writing-memory-notice").textContent).toContain("已停用"));
    await waitFor(() => expect(screen.getByTestId("writing-memory-group-count-for_body").textContent).toBe("0"));
    expect(screen.getByTestId("writing-memory-group-count-inactive").textContent).toBe("3");
    expect(api.load).toHaveBeenCalledTimes(2);
  });

  it("恢复（停用项）调用 enable 分支；逐条删除必须确认后才发请求", async () => {
    render(<WritingMemoryPanel projectId="p1" />);
    await waitFor(() => expect(screen.getByTestId("writing-memory-enable-w0")).toBeTruthy());
    fireEvent.click(screen.getByTestId("writing-memory-enable-w0"));
    await waitFor(() => expect(api.disable).toHaveBeenCalledWith("p1", "w0", false));

    fireEvent.click(screen.getByTestId("writing-memory-delete-d1"));
    expect(api.delete).not.toHaveBeenCalled();
    expect(screen.getByTestId("writing-memory-confirm-delete-d1")).toBeTruthy();
    fireEvent.click(screen.getByTestId("writing-memory-confirm-delete-yes-d1"));
    await waitFor(() => expect(api.delete).toHaveBeenCalledWith("p1", "d1"));
    await waitFor(() => expect(screen.getByTestId("writing-memory-notice").textContent).toContain("已删除"));
  });

  it("按组清空只有确认后才调用 clear_writing_rules / clear_notes；不涉及决策、画像或知识", async () => {
    api.load.mockResolvedValueOnce(memory()).mockResolvedValue(memory({ profile: { ...memory().profile!, status: "active" } }));
    render(<WritingMemoryPanel projectId="p1" />);
    await waitFor(() => expect(screen.getByTestId("writing-memory-clear-clear_writing_rules")).toBeTruthy());
    fireEvent.click(screen.getByTestId("writing-memory-clear-clear_writing_rules"));
    expect(api.clear).not.toHaveBeenCalled();
    expect(screen.getByTestId("writing-memory-confirm-clear-clear_writing_rules").textContent).toContain("笔记、项目决定、作家画像、知识、书稿都不受影响");
    fireEvent.click(screen.getByTestId("writing-memory-confirm-clear-yes-clear_writing_rules"));
    await waitFor(() => expect(api.clear).toHaveBeenCalledWith("p1", "clear_writing_rules"));
    await waitFor(() => expect(screen.getByTestId("writing-memory-notice").textContent).toContain("已清空"));

    fireEvent.click(screen.getByTestId("writing-memory-clear-clear_notes"));
    fireEvent.click(screen.getByTestId("writing-memory-confirm-clear-yes-clear_notes"));
    await waitFor(() => expect(api.clear).toHaveBeenCalledWith("p1", "clear_notes"));
    expect(api.clear).toHaveBeenCalledTimes(2);
    expect(api.delete).not.toHaveBeenCalled();
  });

  it("操作失败显示错误、保留旧投影、不显示成功；读取失败可重试", async () => {
    api.load
      .mockRejectedValueOnce(new Error("网络断开"))
      .mockResolvedValueOnce(memory());
    render(<WritingMemoryPanel projectId="p1" />);
    await waitFor(() => expect(screen.getByTestId("writing-memory-load-error").textContent).toContain("网络断开"));
    expect(screen.queryByTestId("writing-memory-notice")).toBeNull();
    fireEvent.click(screen.getByTestId("writing-memory-load-retry"));
    await waitFor(() => expect(screen.getByTestId("writing-memory-disable-w1")).toBeTruthy());
    api.delete.mockRejectedValueOnce(new Error("后端拒绝删除"));
    fireEvent.click(screen.getByTestId("writing-memory-delete-w1"));
    fireEvent.click(screen.getByTestId("writing-memory-confirm-delete-yes-w1"));
    await waitFor(() => expect(screen.getByTestId("writing-memory-error").textContent).toContain("后端拒绝删除"));
    expect(screen.queryByTestId("writing-memory-notice")).toBeNull();
    expect(screen.getByTestId("writing-memory-item-w1")).toBeTruthy();
  });
});
