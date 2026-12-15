/** c-agent-kb-memory 3.5：设定 › 写作记忆 常驻子入口（不占 01–06 进度、不是弹窗）。 */
import { beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";

const memoryApi = vi.hoisted(() => ({
  load: vi.fn(),
  disable: vi.fn(),
  delete: vi.fn(),
  clear: vi.fn(),
}));
vi.mock("@/lib/chatApi", () => ({
  loadBookMemoryManagement: memoryApi.load,
  setBookMemoryDisabled: memoryApi.disable,
  deleteBookMemory: memoryApi.delete,
  clearBookMemoryGroup: memoryApi.clear,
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

const emptyMemory = {
  novel_id: "p1",
  entry: { key: "settings.writing_memory", label: "设定 › 写作记忆", always_visible: true },
  main_entry: { key: "settings.writing_memory", label: "设定 › 写作记忆", always_visible: true },
  groups: [
    { key: "for_body", label: "用于正文", count: 0, items: [] },
    { key: "for_chat", label: "只用于对话", count: 0, items: [], subgroups: [] },
  ],
  inactive: { key: "inactive", label: "已停用/已清除（不再注入）", count: 0, items: [] },
  counts: { for_body: 0, notes: 0, decisions: 0, inactive: 0 },
  clear_groups: [
    { key: "clear_writing_rules", label: "清空用于正文的规矩", kind: "writing_rule", enabled: true },
    { key: "clear_notes", label: "清空对话笔记", kind: "note", enabled: true },
  ],
  profile_entry: { key: "control_center.writer_profile", label: "控制中心 › 作家画像" },
  profile: { status: "empty", paused: false, cleared: false, cleared_at: null, has_content: false, pending_proposal_count: 0 },
};

beforeEach(() => {
  vi.clearAllMocks();
  apiState.get.mockResolvedValue({});
  memoryApi.load.mockResolvedValue(emptyMemory);
});

function view() {
  return (
    <SettingsView
      projectId="p1"
      initialPanel="writingMemory"
      settingsStatus={{}}
      confirmedStatus={{}}
      confirmSetting={vi.fn().mockResolvedValue(true)}
      novelName="测试小说"
      onAskAssistant={vi.fn()}
      onOpenWriterProfile={vi.fn()}
    />
  );
}

describe("设定 › 写作记忆 · 常驻入口", () => {
  it("侧栏常驻写作记忆入口 + 面板与导航可达；不是 01–06 进度项，页脚不出保存/确认", async () => {
    render(view());
    expect(screen.getByTestId("settings-nav-writing-memory").textContent).toContain("写作记忆");
    expect(screen.getByTestId("settings-nav-writing-memory").textContent).toContain("不参与进度");
    await waitFor(() => expect(screen.getByTestId("writing-memory-panel")).toBeTruthy());
    expect(memoryApi.load).toHaveBeenCalledWith("p1");
    expect(screen.getByTestId("writing-memory-group-for_body")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "确认完成" })).toBeNull();
    expect(screen.getByTestId("writing-memory-profile-open")).toBeTruthy();
  });
});
