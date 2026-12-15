/** c-agent-kb-memory 1.5：书级同步唯一入口「设定 › 书级知识」+ 服务端 preview 徽标。 */
import { beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";

const kb = vi.hoisted(() => ({ preview: vi.fn(), apply: vi.fn() }));
vi.mock("@/lib/kbApi", () => ({
  kbApi: { bookScopeSyncPreview: kb.preview, bookScopeSyncApply: kb.apply },
}));
const apiState = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn(), put: vi.fn(), patch: vi.fn(), delete: vi.fn() }));
vi.mock("@/lib/api", () => ({ api: apiState, request: vi.fn() }));
vi.mock("@/lib/toast", () => ({ toast: { success: vi.fn(), error: vi.fn(), info: vi.fn() } }));
vi.mock("@/hooks/useTier", () => ({
  useFeature: () => true,
  useTier: () => ({ isPro: true, isFree: false, tier: "pro" }),
  usePlanBadge: () => ({ text: "PRO 会员", tone: "accent" }),
}));
vi.mock("@/hooks/useModelStatus", () => ({
  useModelStatus: () => ({ aiState: "ready", status: "configured", hasKeys: true, loading: false }),
}));

import SettingsView from "@/components/novel/workbench/SettingsView";

const GROUPS = [
  ["added", "新增", 2],
  ["updated", "有更新", 0],
  ["source_removed", "来源不再提供（保留本地副本）", 0],
  ["hidden", "隐藏", 0],
  ["restored", "恢复", 0],
  ["conflict", "本地已修改 · 需选择", 0],
] as const;

function preview() {
  return {
    novel_id: "p1",
    include_baseline: true,
    groups: GROUPS.map(([key, label, count]) => ({ key, label, count, items: [] })),
    pending_count: 2,
    has_changes: true,
    summary: "有 2 条来源变化待确认",
  };
}

beforeEach(() => {
  vi.clearAllMocks();
  apiState.get.mockResolvedValue({});
  kb.apply.mockResolvedValue({
    novel_id: "p1", synced: 0, kept_local: 0, saved_as_new: 0, skipped: 0,
    message: "已同步 0 条；保留本地 0 条；另存 0 条", saved_as_new_names: [], results: [],
  });
  kb.preview.mockResolvedValue(preview());
});

function view() {
  return (
    <SettingsView
      projectId="p1"
      initialPanel="bookScope"
      settingsStatus={{}}
      confirmedStatus={{}}
      confirmSetting={vi.fn().mockResolvedValue(true)}
      novelName="测试小说"
      onAskAssistant={vi.fn()}
    />
  );
}

describe("设定 › 书级知识 · 唯一入口与真实预览徽标", () => {
  it("侧栏只有书级知识这一个同步入口；徽标来自 preview.summary，面板标题固定「书级知识同步」", async () => {
    render(view());
    expect(screen.getByTestId("settings-nav-book-scope").textContent).toContain("书级知识");
    await waitFor(() =>
      expect(screen.getByTestId("book-scope-nav-badge").textContent).toBe("有 2 条来源变化待确认"),
    );
    expect(screen.getByTestId("book-scope-sync-panel")).toBeTruthy();
    expect(screen.getByText("书级知识同步")).toBeTruthy();
    expect(screen.queryByTestId("book-scope-strip")).toBeNull();
    expect(screen.queryByTestId("book-scope-import")).toBeNull();
    // 旧“知识库有 N 条新增 / 导入”行不再属于本面板
    expect(screen.queryByText(/知识库有 \d+ 条新增/)).toBeNull();
    expect(kb.preview).toHaveBeenCalledWith("p1");
    expect(screen.getByTestId("book-scope-sync-summary").textContent).toBe(
      "有 2 条来源变化待确认",
    );
  });
});
