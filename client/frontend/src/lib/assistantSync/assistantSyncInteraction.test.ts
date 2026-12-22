/** c-agent-client-sync 3.5：确认卡命令/固定文案/结果解析纯函数测试。 */
import { describe, expect, it } from "vitest";
import type { CommandReceipt } from "./protocol";
import {
  INTERACTION_CONFIRM_RECEIPT,
  INTERACTION_DENY_RECEIPT,
  INTERACTION_EDIT_HINT,
  INTERACTION_EVIDENCE_FOOTNOTE,
  PROFILE_APPROVE_RECEIPT,
  PROFILE_PROPOSAL_FOOTNOTE,
  buildInteractionApproveCommand,
  buildInteractionDenyCommand,
  buildInteractionEditCommand,
  buildInteractionWithdrawCommand,
  interactionCommandId,
  interactionCommandResult,
  interactionConfirmLabel,
  interactionConfirmReceipt,
  interactionDenyLabel,
  interactionFootnote,
  interactionTexts,
  isAlreadyHandledOutcome,
} from "./assistantSyncInteraction";

const source = { interactionId: "it-pending", revision: 3 };

describe("3.5 interaction 固定文案/文本归一", () => {
  it("kind-specific 按钮/确认回执/脚注（写作规矩 vs 敏感画像）", () => {
    expect(interactionConfirmLabel("writing_rule_confirm", false)).toBe("确认并记住");
    expect(interactionConfirmLabel("writing_rule_confirm", true)).toBe("按修改后的内容确认");
    expect(interactionConfirmLabel("profile_proposal", false)).toBe("确认并写入画像");
    expect(interactionConfirmLabel("profile_proposal", true)).toBe("按修改后的内容写入画像");
    expect(interactionDenyLabel("writing_rule_confirm")).toBe("不记住");
    expect(interactionDenyLabel("profile_proposal")).toBe("不写入");
    expect(interactionFootnote("writing_rule_confirm")).toBe(INTERACTION_EVIDENCE_FOOTNOTE);
    expect(interactionFootnote("profile_proposal")).toBe(PROFILE_PROPOSAL_FOOTNOTE);
    expect(interactionConfirmReceipt("writing_rule_confirm", "approve")).toBe(
      INTERACTION_CONFIRM_RECEIPT,
    );
    expect(interactionConfirmReceipt("profile_proposal", "approve")).toBe(
      PROFILE_APPROVE_RECEIPT,
    );
    expect(interactionConfirmReceipt("writing_rule_confirm", "deny")).toBe(
      INTERACTION_DENY_RECEIPT,
    );
    expect(INTERACTION_EDIT_HINT).toBe("你可以改到满意再确认；确认后以你修改后的文字为准。");
  });

  it("interactionTexts 兼容 original_text/final_text、旧 proposal，并识别 edited", () => {
    expect(interactionTexts({ original_text: "原文", final_text: "终稿" })).toEqual({
      originalText: "原文",
      finalText: "终稿",
      edited: true,
    });
    expect(interactionTexts({ proposal: "旧提案" })).toEqual({
      originalText: "旧提案",
      finalText: "旧提案",
      edited: false,
    });
    expect(interactionTexts({ final_text: "只有终稿" })).toEqual({
      originalText: "只有终稿",
      finalText: "只有终稿",
      edited: false,
    });
    expect(interactionTexts(null)).toEqual({ originalText: "", finalText: "", edited: false });
  });
});

describe("3.5 interaction 命令信封（revision/稳定 command id）", () => {
  it("edit 必须带 final_text；approve 的 final_text 只按授权修改包含；deny/withdraw 只带 id+revision", () => {
    expect(buildInteractionEditCommand(source, "改后的规则")).toMatchObject({
      command_type: "interaction_edit",
      payload: { interaction_id: "it-pending", revision: 3, final_text: "改后的规则" },
    });
    expect(buildInteractionApproveCommand(source)).toMatchObject({
      command_type: "interaction_approve",
      payload: { interaction_id: "it-pending", revision: 3 },
    });
    expect(
      (buildInteractionApproveCommand(source).payload as Record<string, unknown>).final_text,
    ).toBeUndefined();
    expect(buildInteractionApproveCommand(source, "改后的规则")).toMatchObject({
      command_type: "interaction_approve",
      payload: { interaction_id: "it-pending", revision: 3, final_text: "改后的规则" },
    });
    expect(buildInteractionDenyCommand(source)).toMatchObject({
      command_type: "interaction_deny",
      payload: { interaction_id: "it-pending", revision: 3 },
    });
    expect(buildInteractionWithdrawCommand(source)).toMatchObject({
      command_type: "interaction_withdraw",
      payload: { interaction_id: "it-pending", revision: 3 },
    });
  });

  it("command id 稳定：同内容重试相同，revision 或 final_text 变化会变；长度 ≤64", () => {
    const a = buildInteractionApproveCommand(source, "改后的规则");
    const b = buildInteractionApproveCommand({ ...source }, "改后的规则");
    expect(a.command_id).toBe(b.command_id);
    expect(a.command_id?.length ?? 0).toBeLessThanOrEqual(64);
    expect(buildInteractionApproveCommand(source, "另一版").command_id).not.toBe(a.command_id);
    expect(
      buildInteractionApproveCommand({ interactionId: "it-pending", revision: 4 }, "改后的规则")
        .command_id,
    ).not.toBe(a.command_id);
    expect(
      interactionCommandId("interaction_deny", "it-pending", 3),
    ).not.toBe(interactionCommandId("interaction_withdraw", "it-pending", 3));
  });

  it("从 commands receipt.result 解析服务端结果（applied/outcome/final_text）", () => {
    const receipt = {
      command_id: "x",
      command_type: "interaction_approve",
      result: {
        interaction_id: "it-pending",
        status: "approved",
        revision: 4,
        applied: true,
        outcome: "applied",
        previous_status: "pending",
        decided_at: "2026-12-15T10:00:00",
        decided_by: "u1",
        superseded_by_id: null,
        final_text: "改后的规则",
      },
    } as unknown as CommandReceipt;
    expect(interactionCommandResult(receipt)).toEqual({
      interactionId: "it-pending",
      status: "approved",
      revision: 4,
      applied: true,
      outcome: "applied",
      previousStatus: "pending",
      decidedAt: "2026-12-15T10:00:00",
      decidedBy: "u1",
      supersededById: null,
      finalText: "改后的规则",
    });
    expect(
      interactionCommandResult({ ...receipt, result: null } as unknown as CommandReceipt),
    ).toBeNull();
    expect(interactionCommandResult(null)).toBeNull();
    expect(isAlreadyHandledOutcome("already_processed")).toBe(true);
    expect(isAlreadyHandledOutcome("already_invalidated")).toBe(true);
    expect(isAlreadyHandledOutcome("applied")).toBe(false);
  });
});
