/** c-agent-kb-memory 1.5：书级知识同步唯一面板（六组、真实计数、逐条/全选、冲突、另存新源、官方不可见）。 */
import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";

const kbApiState = vi.hoisted(() => ({
  preview: vi.fn(),
  apply: vi.fn(),
}));
vi.mock("@/lib/kbApi", () => ({
  kbApi: {
    bookScopeSyncPreview: kbApiState.preview,
    bookScopeSyncApply: kbApiState.apply,
  },
}));

import BookScopeSyncPanel, {
  BOOK_SYNC_GROUP_LABELS,
  BOOK_SYNC_GROUP_ORDER,
} from "@/components/novel/settings/BookScopeSyncPanel";
import type {
  BookScopeSyncPreview,
  BookSyncApplyResult,
  BookSyncItem,
} from "@/lib/kbApi";

function item(partial: Partial<BookSyncItem> & { id: string; group: BookSyncItem["group"] }): BookSyncItem {
  return {
    group_label: BOOK_SYNC_GROUP_LABELS[partial.group],
    copy_id: partial.group === "added" ? "" : `copy-${partial.id}`,
    source_key: `src-${partial.id}`,
    source_layer: "account",
    title: `条目 ${partial.id}`,
    source_version: 3,
    baseline_version: 1,
    local_modified: partial.group === "conflict",
    source_state: partial.group === "source_removed"
      ? "source_removed"
      : partial.group === "hidden"
        ? "source_hidden"
        : "available",
    before: partial.group === "added"
      ? null
      : { title: `旧标题 ${partial.id}`, instruction: `旧值 ${partial.id}` },
    after: partial.group === "source_removed" || partial.group === "hidden"
      ? null
      : { title: `新标题 ${partial.id}`, instruction: `新值 ${partial.id}` },
    local: partial.group === "conflict" || partial.group === "hidden"
      ? { title: `本地标题 ${partial.id}`, instruction: `本地值 ${partial.id}` }
      : null,
    actions: partial.group === "conflict"
      ? ["keep_local", "adopt_source", "save_as_new"]
      : partial.group === "added"
        ? ["add"]
        : partial.group === "updated"
          ? ["update"]
          : partial.group === "hidden"
            ? ["hide"]
            : partial.group === "restored"
              ? ["restore"]
              : ["mark_removed"],
    default_selected: false,
    ...partial,
  };
}

function makePreview(opts?: {
  groups?: Partial<Record<BookSyncItem["group"], BookSyncItem[]>>;
  include_baseline?: boolean;
}): BookScopeSyncPreview {
  const groups = BOOK_SYNC_GROUP_ORDER.map((key) => ({
    key,
    label: BOOK_SYNC_GROUP_LABELS[key],
    count: opts?.groups?.[key]?.length ?? 0,
    items: opts?.groups?.[key] ?? [],
  }));
  const pending = groups.reduce((sum, group) => sum + group.count, 0);
  return {
    novel_id: "p1",
    include_baseline: opts?.include_baseline ?? true,
    groups,
    pending_count: pending,
    has_changes: pending > 0,
    summary: pending > 0 ? `有 ${pending} 条来源变化待确认` : "暂无更新",
  };
}

function result(overrides: Partial<BookSyncApplyResult> = {}): BookSyncApplyResult {
  return {
    novel_id: "p1",
    synced: 1,
    kept_local: 0,
    saved_as_new: 0,
    skipped: 0,
    message: "已同步 1 条；保留本地 0 条；另存 0 条",
    saved_as_new_names: [],
    results: [],
    ...overrides,
  };
}

beforeEach(() => {
  kbApiState.preview.mockReset();
  kbApiState.apply.mockReset();
  kbApiState.apply.mockResolvedValue(result());
});

describe("书级知识同步面板 · 固定六组与只读预览", () => {
  it("固定六组标签/真实计数、summary 与官方不可见提示；挂载只读预览，不自动应用", async () => {
    kbApiState.preview.mockResolvedValue(
      makePreview({
        include_baseline: false,
        groups: {
          added: [item({ id: "a1", group: "added" })],
          updated: [item({ id: "u1", group: "updated" }), item({ id: "u2", group: "updated" })],
          hidden: [item({ id: "h1", group: "hidden" })],
          conflict: [item({ id: "c1", group: "conflict" })],
        },
      }),
    );
    render(<BookScopeSyncPanel projectId="p1" />);
    await waitFor(() =>
      expect(screen.getByTestId("book-scope-sync-summary").textContent).toBe(
        "有 5 条来源变化待确认",
      ),
    );
    const expected: Record<string, [string, string]> = {
      added: ["新增", "1"],
      updated: ["有更新", "2"],
      source_removed: ["来源不再提供（保留本地副本）", "0"],
      hidden: ["隐藏", "1"],
      restored: ["恢复", "0"],
      conflict: ["本地已修改 · 需选择", "1"],
    };
    for (const [key, [label, count]] of Object.entries(expected)) {
      expect(screen.getByTestId(`book-sync-group-label-${key}`).textContent).toBe(label);
      expect(screen.getByTestId(`book-sync-group-count-${key}`).textContent).toBe(count);
    }
    expect(screen.getByTestId("book-scope-hidden-notice").textContent).toContain(
      "官方来源当前不可见",
    );
    expect(kbApiState.apply).not.toHaveBeenCalled();
    expect(kbApiState.preview).toHaveBeenCalledWith("p1");
    // 默认折叠；点进分组才显示来源层/版本/前后值。
    expect(screen.queryByTestId("book-sync-item-title-a1")).toBeNull();
    fireEvent.click(screen.getByTestId("book-sync-group-added"));
    expect(screen.getByTestId("book-sync-item-after-a1").textContent).toContain("新标题 a1");
    expect(screen.getByTestId("book-sync-item-meta-a1").textContent).toContain("来源层：账号知识库");
    expect(screen.getByTestId("book-sync-item-meta-a1").textContent).toContain("来源版本：v3");
  });

  it("隐藏组注明来源当前不可见（保留本地副本），来源删除组不混淆；无更新仍可进入", async () => {
    kbApiState.preview.mockResolvedValue(
      makePreview({
        groups: {
          hidden: [item({ id: "h1", group: "hidden" })],
          source_removed: [item({ id: "r1", group: "source_removed" })],
        },
      }),
    );
    const { unmount } = render(<BookScopeSyncPanel projectId="p1" />);
    await waitFor(() => expect(screen.getByTestId("book-scope-sync-summary").textContent).toContain("有 2 条"));
    fireEvent.click(screen.getByTestId("book-sync-group-hidden"));
    expect(screen.getByTestId("book-sync-hidden-badge-h1").textContent).toBe(
      "来源当前不可见（保留本地副本）",
    );
    expect(screen.getByTestId("book-sync-group-section-hidden").textContent).toContain("不会自动删除");
    fireEvent.click(screen.getByTestId("book-sync-group-source_removed"));
    expect(screen.getByTestId("book-sync-removed-badge-r1").textContent).toBe(
      "来源不再提供（保留本地副本）",
    );
    // 删除组没有“采用新源/另存新源”
    expect(screen.queryByTestId("book-sync-conflict-r1-adopt_source")).toBeNull();
    unmount();

    kbApiState.preview.mockResolvedValue(makePreview());
    render(<BookScopeSyncPanel projectId="p1" />);
    await waitFor(() => expect(screen.getByTestId("book-scope-sync-summary").textContent).toBe("暂无更新"));
    expect(screen.getByTestId("book-scope-sync-panel")).toBeTruthy();
    expect(screen.getByTestId("book-sync-group-added")).toBeTruthy();
    expect(screen.getByTestId("book-scope-sync-apply").hasAttribute("disabled")).toBe(true);
  });
});

describe("书级知识同步面板 · 作者选择才应用", () => {
  it("逐条勾选/全选只选非冲突项；应用只发送选中项，不默认选冲突", async () => {
    const preview = makePreview({
      groups: {
        added: [item({ id: "a1", group: "added" })],
        updated: [item({ id: "u1", group: "updated" })],
        conflict: [item({ id: "c1", group: "conflict" })],
      },
    });
    kbApiState.preview
      .mockResolvedValueOnce(preview)
      .mockResolvedValue(makePreview());
    render(<BookScopeSyncPanel projectId="p1" />);
    await waitFor(() => expect(screen.getByTestId("book-scope-sync-summary").textContent).toContain("有 3 条"));
    const apply = screen.getByTestId("book-scope-sync-apply") as HTMLButtonElement;
    expect(apply.disabled).toBe(true);
    fireEvent.click(screen.getByTestId("book-scope-select-all"));
    expect(screen.getByTestId("book-scope-selected-count").textContent).toContain("已选 2 条");
    fireEvent.click(apply);
    await waitFor(() => expect(kbApiState.apply).toHaveBeenCalledTimes(1));
    expect(kbApiState.apply).toHaveBeenCalledWith("p1", [
      { source_key: "src-a1", action: "add" },
      { copy_id: "copy-u1", action: "update" },
    ]);
    await waitFor(() =>
      expect(screen.getByTestId("book-scope-sync-result").textContent).toContain("已同步 1 条"),
    );
  });

  it("冲突行不默认选中且不在全选里；逐条选择「保留本地」「另存新源」后才发正确 action", async () => {
    const preview = makePreview({
      groups: {
        conflict: [item({ id: "c1", group: "conflict" })],
      },
    });
    kbApiState.preview
      .mockResolvedValueOnce(preview)
      .mockResolvedValue(makePreview());
    kbApiState.apply.mockResolvedValueOnce(
      result({
        synced: 0,
        kept_local: 1,
        saved_as_new: 1,
        message: "已同步 0 条；保留本地 1 条；另存 1 条",
        saved_as_new_names: ["条目 c1（来源更新）"],
      }),
    );
    render(<BookScopeSyncPanel projectId="p1" />);
    await waitFor(() => expect(screen.getByTestId("book-scope-sync-summary").textContent).toContain("有 1 条"));
    fireEvent.click(screen.getByTestId("book-sync-group-conflict"));
    expect(screen.getByTestId("book-sync-conflict-badge-c1")).toBeTruthy();
    expect(screen.queryByTestId("book-sync-select-c1")).toBeNull();
    expect(screen.getByTestId("book-sync-conflict-c1-keep_local")).not.toBeChecked?.();
    const keep = screen.getByTestId("book-sync-conflict-c1-keep_local") as HTMLInputElement;
    expect(keep.checked).toBe(false);
    fireEvent.click(screen.getByTestId("book-scope-select-all"));
    expect(screen.getByTestId("book-scope-selected-count").textContent).toContain("已选 0 条");
    expect((screen.getByTestId("book-scope-sync-apply") as HTMLButtonElement).disabled).toBe(true);

    fireEvent.click(screen.getByTestId("book-sync-conflict-c1-keep_local"));
    fireEvent.click(screen.getByTestId("book-sync-conflict-c1-save_as_new"));
    expect((screen.getByTestId("book-sync-conflict-c1-keep_local") as HTMLInputElement).checked).toBe(false);
    expect((screen.getByTestId("book-sync-conflict-c1-save_as_new") as HTMLInputElement).checked).toBe(true);
    fireEvent.click(screen.getByTestId("book-scope-sync-apply"));
    await waitFor(() => expect(kbApiState.apply).toHaveBeenCalledWith("p1", [
      { copy_id: "copy-c1", action: "save_as_new" },
    ]));
    await waitFor(() =>
      expect(screen.getByTestId("book-scope-sync-result").textContent).toContain(
        "已同步 0 条；保留本地 1 条；另存 1 条",
      ),
    );
    expect(screen.getByTestId("book-scope-sync-saved-names").textContent).toContain(
      "条目 c1（来源更新）",
    );
  });

  it("应用失败保留旧副本/当前选择，显示错误不显示成功；可再次应用", async () => {
    const preview = makePreview({ groups: { added: [item({ id: "a1", group: "added" })] } });
    kbApiState.preview.mockResolvedValueOnce(preview).mockResolvedValue(makePreview());
    kbApiState.apply
      .mockRejectedValueOnce(new Error("索引重建失败，事务已回滚"))
      .mockResolvedValueOnce(result());
    render(<BookScopeSyncPanel projectId="p1" />);
    await waitFor(() => expect(screen.getByTestId("book-scope-sync-summary").textContent).toContain("有 1 条"));
    fireEvent.click(screen.getByTestId("book-scope-select-all"));
    fireEvent.click(screen.getByTestId("book-scope-sync-apply"));
    await waitFor(() =>
      expect(screen.getByTestId("book-scope-sync-error").textContent).toContain(
        "索引重建失败，事务已回滚",
      ),
    );
    expect(screen.queryByTestId("book-scope-sync-result")).toBeNull();
    expect(screen.getByTestId("book-scope-sync-error").textContent).toContain("旧副本保持不变");
    expect((screen.getByTestId("book-scope-sync-apply") as HTMLButtonElement).disabled).toBe(false);
    fireEvent.click(screen.getByTestId("book-scope-sync-apply"));
    await waitFor(() => expect(kbApiState.apply).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(screen.getByTestId("book-scope-sync-result")).toBeTruthy());
    expect(screen.queryByTestId("book-scope-sync-error")).toBeNull();
  });

  it("预览读取失败可重试，不把失败当暂无更新，也不显示应用成功", async () => {
    kbApiState.preview
      .mockRejectedValueOnce(new Error("网络断开"))
      .mockResolvedValueOnce(makePreview());
    render(<BookScopeSyncPanel projectId="p1" />);
    await waitFor(() =>
      expect(screen.getByTestId("book-scope-sync-load-error").textContent).toContain("网络断开"),
    );
    expect(screen.queryByTestId("book-scope-sync-apply")).toBeNull();
    expect(screen.queryByTestId("book-scope-sync-result")).toBeNull();
    fireEvent.click(screen.getByTestId("book-scope-sync-load-retry"));
    await waitFor(() => expect(screen.getByTestId("book-scope-sync-summary").textContent).toBe("暂无更新"));
    expect(screen.queryByTestId("book-scope-sync-load-error")).toBeNull();
  });
});
