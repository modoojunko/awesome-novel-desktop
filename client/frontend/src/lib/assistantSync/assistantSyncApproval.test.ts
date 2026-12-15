/** c-agent-client-sync 3.4：授权命令 / receipt 纯函数。 */
import { describe, expect, it } from "vitest";
import {
  APPROVAL_SUPERSEDED_BODY,
  APPROVAL_SUPERSEDED_CLICK_HINT,
  APPROVAL_SUPERSEDES_BANNER,
  APPROVAL_SUPERSEDES_OLD_LABEL,
  approvalReceiptPatch,
  buildApprovalCommand,
} from "./assistantSyncApproval";
import type { CommandReceipt } from "./protocol";

const source = {
  approvalId: "ap-new",
  argsHash: "hash-new",
  previewHash: "ph-new",
  toolPolicyHash: "tph-1",
  targetVersions: { "chapter:1": 2 },
};

describe("3.4 授权命令", () => {
  it("approve 携带正确 approval_id / args_hash / target_versions / tool_policy_hash", () => {
    const command = buildApprovalCommand(source, "approved");
    expect(command.command_type).toBe("approve");
    expect(command.payload).toEqual({
      approval_id: "ap-new",
      args_hash: "hash-new",
      target_versions: { "chapter:1": 2 },
      tool_policy_hash: "tph-1",
    });
    expect(command.command_id).toMatch(/^approval_a_/);
    expect(JSON.stringify(command)).not.toContain("preview_hash");
  });

  it("deny 只发 approval_id（不塞 hash/target 字段）", () => {
    const command = buildApprovalCommand(source, "denied");
    expect(command.command_type).toBe("deny");
    expect(command.payload).toEqual({ approval_id: "ap-new" });
    expect(command.command_id).toMatch(/^approval_d_/);
  });

  it("同审批同绑定 command id 稳定；绑定 hash/target/version 变化即新 id", () => {
    const a = buildApprovalCommand(source, "approved");
    const same = buildApprovalCommand({ ...source }, "approved");
    expect(a.command_id).toBe(same.command_id);
    expect(buildApprovalCommand({ ...source, argsHash: "hash-other" }, "approved").command_id)
      .not.toBe(a.command_id);
    expect(buildApprovalCommand({ ...source, toolPolicyHash: "tph-2" }, "approved").command_id)
      .not.toBe(a.command_id);
    expect(buildApprovalCommand({ ...source, targetVersions: { "chapter:1": 3 } }, "approved").command_id)
      .not.toBe(a.command_id);
    expect(buildApprovalCommand(source, "denied").command_id).not.toBe(a.command_id);
  });

  it("receipt patch 只读服务端 status/replacement；不伪造成功", () => {
    const receipt = {
      command_type: "approve",
      result: {
        approval_id: "ap-new",
        status: "superseded",
        outcome: "reconfirm_required",
        applied: true,
        decided_at: null,
        decided_by: null,
        replacement_approval_id: "ap-newer",
      },
    } as unknown as CommandReceipt;
    const patch = approvalReceiptPatch(receipt)!;
    expect(patch.status).toBe("superseded");
    expect(patch.outcome).toBe("reconfirm_required");
    expect(patch.replacementApprovalId).toBe("ap-newer");
    expect(approvalReceiptPatch({ ...receipt, command_type: "submit_input" })).toBeNull();
    expect(
      approvalReceiptPatch({
        command_type: "approve",
        result: { approval_id: "ap-new" },
      } as unknown as CommandReceipt),
    ).toBeNull();
  });

  it("固定 superseded 文案存在且互不混淆", () => {
    expect(APPROVAL_SUPERSEDED_BODY).toBe(
      "这一步的内容已经变化，之前的授权不再适用。请在新的授权卡上确认后才会执行。",
    );
    expect(APPROVAL_SUPERSEDED_CLICK_HINT).toBe(
      "这张授权卡已经失效，请查看新的授权卡。",
    );
    expect(APPROVAL_SUPERSEDES_BANNER).toBe("内容已变化，请重新确认。");
    expect(APPROVAL_SUPERSEDES_OLD_LABEL).toBe("由上一张授权卡更新而来");
  });
});

import fixtureJson from "./__fixtures__/assistant_sync_contract.json";
import type {
  AgentApproval,
  ThreadSnapshotResponse,
} from "./protocol";
import {
  applyApprovalCommandReceipt,
  createSyncStateFromThreadSnapshot,
} from "./reducer";

function approvalState() {
  const snapshot = JSON.parse(JSON.stringify(fixtureJson.thread_snapshot)) as ThreadSnapshotResponse;
  const state = createSyncStateFromThreadSnapshot(snapshot);
  return state.approvals["ap-new"] as AgentApproval;
}

describe("3.4 授权回执立即补丁（等 snapshot 前也不误报）", () => {
  it("approve applied → 卡面状态立刻 approved 且不再 actionable", () => {
    const existing = approvalState();
    expect(existing.status).toBe("pending");
    const next = applyApprovalCommandReceipt(
      { "ap-new": existing },
      {
        command_type: "approve",
        result: {
          approval_id: "ap-new",
          status: "approved",
          outcome: "applied",
          applied: true,
          decided_at: "2026-12-15T10:00:00",
          decided_by: "u1",
          replacement_approval_id: null,
        },
      } as unknown as CommandReceipt,
    );
    expect(next["ap-new"]!.status).toBe("approved");
    expect(next["ap-new"]!.is_pending).toBe(false);
    expect(next["ap-new"]!.actionable).toBe(false);
    expect(next["ap-new"]!.decided_at).toBe("2026-12-15T10:00:00");
  });

  it("reconfirm_required → 旧卡 superseded + replacement id；非 approve/deny 回执不动审批", () => {
    const existing = approvalState();
    const next = applyApprovalCommandReceipt(
      { "ap-new": existing },
      {
        command_type: "approve",
        result: {
          approval_id: "ap-new",
          status: "superseded",
          outcome: "reconfirm_required",
          applied: true,
          replacement_approval_id: "ap-newer",
        },
      } as unknown as CommandReceipt,
    );
    expect(next["ap-new"]!.status).toBe("superseded");
    expect(next["ap-new"]!.is_pending).toBe(false);
    expect(next["ap-new"]!.superseded_by_approval_id).toBe("ap-newer");
    expect(
      applyApprovalCommandReceipt(
        { "ap-new": existing },
        { command_type: "submit_input", result: { approval_id: "ap-new", status: "approved" } } as unknown as CommandReceipt,
      )["ap-new"]!.status,
    ).toBe("pending");
  });
});
