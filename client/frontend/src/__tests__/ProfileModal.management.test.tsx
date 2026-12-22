/** c-agent-kb-memory 3.5：作家画像管理投影（状态/水位/pending 敏感提案），操作走 interaction 命令。 */
import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";

const api = vi.hoisted(() => ({
  load: vi.fn(),
  update: vi.fn(),
  clear: vi.fn(),
  pause: vi.fn(),
}));
vi.mock("@/lib/chatApi", () => ({
  loadProfileManagement: api.load,
  updateWriterProfile: api.update,
  clearWriterProfile: api.clear,
  pauseWriterProfile: api.pause,
}));
const postCommand = vi.hoisted(() => vi.fn());
vi.mock("@/lib/assistantSync/assistantSyncManager", () => ({
  getAssistantSyncRuntime: () => ({ manager: { postCommand } }),
}));

import ProfileModal from "@/components/novel/chat/ProfileModal";
import type { WriterProfileManagement } from "@/lib/chatApi";

function management(overrides: Partial<WriterProfileManagement> = {}): WriterProfileManagement {
  return {
    status: "active",
    has_content: true,
    paused: false,
    cleared: false,
    cleared_at: "2026-12-03T01:02:03",
    updated_at: "2026-12-03T01:02:03",
    sections: { naming: ["旧名"], freeform: "自由记录" },
    pending_proposals: [
      {
        id: "pp1", kind: "profile_proposal", status: "pending", revision: 2,
        original_text: "我喜欢克制一点的身份信息", final_text: "我喜欢克制一点的身份信息",
        source_message_id: "msg-9", source_run_id: "run-1", consent_kind: null,
        consent_message_id: null, created_at: "2026-12-03T01:00:00", decided_at: null,
        decided_by: null, superseded_by_id: null,
      },
    ],
    actions: {},
    ...overrides,
  };
}

beforeEach(() => {
  api.load.mockReset().mockResolvedValue(management());
  api.update.mockReset().mockResolvedValue(undefined);
  api.clear.mockReset().mockResolvedValue(undefined);
  api.pause.mockReset().mockResolvedValue(undefined);
  postCommand.mockReset().mockResolvedValue({
    command_type: "interaction_approve",
    result: { interaction_id: "pp1", status: "approved", revision: 3, applied: true, outcome: "applied" },
  });
});

describe("ProfileModal · 画像管理投影", () => {
  it("显示 paused/清除水位/status 和 pending 敏感提案；打开走 management 接口", async () => {
    render(<ProfileModal projectId="p1" open onClose={vi.fn()} />);
    await waitFor(() => expect(screen.getByTestId("profile-status")).toBeTruthy());
    expect(api.load).toHaveBeenCalledWith("p1");
    expect(screen.getByTestId("profile-status").textContent).toBe("画像状态：有效");
    expect(screen.getByTestId("profile-cleared-at").textContent).toContain("2026-12-03T01:02:03");
    expect(screen.getByTestId("profile-paused-state").textContent).toBe("学习开启");
    expect(screen.getByTestId("profile-proposal-pp1").textContent).toContain("敏感画像提案");
    expect(screen.getByTestId("profile-proposal-source-pp1").textContent).toContain("msg-9");
    expect(screen.getByTestId("profile-proposal-status-pp1").textContent).toBe("待确认");
    expect(screen.getByTestId("profile-proposal-confirm-pp1").textContent).toBe("确认并写入画像");
  });

  it("确认 profile_proposal：发 interaction_approve（原修订）并重拉；显示画像专用成功回执", async () => {
    api.load.mockResolvedValueOnce(management()).mockResolvedValue(management({ pending_proposals: [] }));
    render(<ProfileModal projectId="p1" open onClose={vi.fn()} />);
    await waitFor(() => expect(screen.getByTestId("profile-proposal-pp1")).toBeTruthy());
    fireEvent.click(screen.getByTestId("profile-proposal-confirm-pp1"));
    await waitFor(() => expect(postCommand).toHaveBeenCalledTimes(1));
    const command = postCommand.mock.calls[0]![0] as {
      command_type: string; payload: Record<string, unknown>;
    };
    expect(command.command_type).toBe("interaction_approve");
    expect(command.payload).toMatchObject({ interaction_id: "pp1", revision: 2 });
    expect(command.payload.final_text).toBeUndefined();
    await waitFor(() =>
      expect(screen.getByTestId("profile-notice").textContent).toContain("已写入作家画像"),
    );
    await waitFor(() => expect(screen.getByTestId("profile-proposal-empty")).toBeTruthy());
    expect(api.load).toHaveBeenCalledTimes(2);
  });

  it("修改后确认携带 final_text；拒绝/撤下走对应 interaction 命令", async () => {
    render(<ProfileModal projectId="p1" open onClose={vi.fn()} />);
    await waitFor(() => expect(screen.getByTestId("profile-proposal-edit-pp1")).toBeTruthy());
    fireEvent.click(screen.getByTestId("profile-proposal-edit-pp1"));
    const input = screen.getByTestId("profile-proposal-input-pp1") as HTMLTextAreaElement;
    fireEvent.change(input, { target: { value: "改后的敏感画像信息" } });
    fireEvent.click(screen.getByTestId("profile-proposal-confirm-pp1"));
    await waitFor(() => expect(postCommand).toHaveBeenCalledTimes(1));
    expect((postCommand.mock.calls[0]![0] as { payload: Record<string, unknown> }).payload.final_text).toBe(
      "改后的敏感画像信息",
    );

    postCommand.mockClear();
    fireEvent.click(screen.getByTestId("profile-proposal-deny-pp1"));
    await waitFor(() => expect(postCommand).toHaveBeenCalledTimes(1));
    expect((postCommand.mock.calls[0]![0] as { command_type: string }).command_type).toBe("interaction_deny");

    postCommand.mockClear();
    fireEvent.click(screen.getByTestId("profile-proposal-withdraw-pp1"));
    await waitFor(() => expect(postCommand).toHaveBeenCalledTimes(1));
    expect((postCommand.mock.calls[0]![0] as { command_type: string }).command_type).toBe("interaction_withdraw");
  });

  it("暂停画像学习 / 清空画像调服务端并重拉；paused 与 cleared 状态更新", async () => {
    api.load
      .mockResolvedValueOnce(management())
      .mockResolvedValueOnce(management({ paused: true, status: "paused" }))
      .mockResolvedValueOnce(management({ paused: false, cleared: true, status: "cleared", cleared_at: "2026-12-04T00:00:00" }));
    render(<ProfileModal projectId="p1" open onClose={vi.fn()} />);
    await waitFor(() => expect(screen.getByTestId("profile-paused-state")).toBeTruthy());
    fireEvent.click(screen.getByText("暂停画像学习"));
    await waitFor(() => expect(api.pause).toHaveBeenCalledWith("p1", true));
    await waitFor(() => expect(screen.getByTestId("profile-paused-state").textContent).toBe("学习已暂停"));
    fireEvent.click(screen.getByText("一键清空"));
    await waitFor(() => expect(api.clear).toHaveBeenCalledWith("p1"));
    await waitFor(() => expect(screen.getByTestId("profile-status").textContent).toBe("画像状态：已清空"));
    expect(screen.getByTestId("profile-cleared-at").textContent).toContain("2026-12-04T00:00:00");
  });

  it("命令失败显示可重试错误、不显示成功；paused 切换失败保持服务端状态", async () => {
    postCommand.mockRejectedValueOnce(new Error("服务端拒绝"));
    api.pause.mockRejectedValueOnce(new Error("暂停失败"));
    render(<ProfileModal projectId="p1" open onClose={vi.fn()} />);
    await waitFor(() => expect(screen.getByTestId("profile-proposal-pp1")).toBeTruthy());
    fireEvent.click(screen.getByTestId("profile-proposal-confirm-pp1"));
    await waitFor(() =>
      expect(screen.getByTestId("profile-proposal-error-pp1").textContent).toContain("服务端拒绝"),
    );
    expect(screen.queryByTestId("profile-notice")).toBeNull();
    fireEvent.click(screen.getByText("暂停画像学习"));
    await waitFor(() => expect(screen.getByTestId("profile-notice").textContent).toContain("操作失败"));
    expect(screen.getByTestId("profile-paused-state").textContent).toBe("学习开启");
  });
});
