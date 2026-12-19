/**
 * c-agent-client-sync 3.4：授权卡 v2 的 approve/deny 命令与 receipt 解释。
 *
 * - 以服务端 approval 记录为唯一事实源；命令只携带该快照里的 approval_id 与
 *   绑定复核所需 hash/target_versions，不携带/推断其他字段。
 * - command_id 对同一审批 + 同一绑定稳定，重复点击/网络重试复用同 id；
 *   绑定变化会产生新 approval id，旧卡按钮已经不满足 pending。
 */

import type { AssistantSyncCommandEnvelope } from "./assistantSyncTransport";
import type { CommandReceipt, JsonObject, JsonValue } from "./protocol";

export type ApprovalDecision = "approved" | "denied";

export interface ApprovalCommandSource {
  approvalId: string;
  argsHash?: string | null;
  targetVersions?: JsonValue;
  toolPolicyHash?: string | null;
  previewHash?: string | null;
}

export const APPROVAL_SUPERSEDED_BODY =
  "这一步的内容已经变化，之前的授权不再适用。请在新的授权卡上确认后才会执行。";
export const APPROVAL_SUPERSEDED_CLICK_HINT =
  "这张授权卡已经失效，请查看新的授权卡。";
export const APPROVAL_SUPERSEDED_LABEL = "由新的授权卡替代";
export const APPROVAL_SUPERSEDES_BANNER = "内容已变化，请重新确认。";
export const APPROVAL_SUPERSEDES_OLD_LABEL = "由上一张授权卡更新而来";
export const APPROVAL_RESOLVED_ALREADY_COPY =
  "这张授权卡已经处理过，已按服务端最新状态刷新。";

function stableString(value: unknown): string {
  if (value === undefined) return "undefined";
  return JSON.stringify(value) ?? "null";
}

function fnvHash(input: string): string {
  let hash = 0x811c9dc5;
  for (let index = 0; index < input.length; index += 1) {
    hash ^= input.charCodeAt(index);
    hash = Math.imul(hash, 0x01000193);
  }
  return (hash >>> 0).toString(36);
}

export function approvalCommandId(
  decision: ApprovalDecision,
  source: ApprovalCommandSource,
): string {
  const digest = fnvHash(
    [
      decision,
      source.approvalId,
      source.argsHash ?? "",
      source.previewHash ?? "",
      source.toolPolicyHash ?? "",
      stableString(source.targetVersions ?? null),
    ].join("\u0000"),
  );
  return `approval_${decision === "approved" ? "a" : "d"}_${digest}`;
}

export function buildApprovalCommand(
  source: ApprovalCommandSource,
  decision: ApprovalDecision,
): AssistantSyncCommandEnvelope {
  const payload: JsonObject = {
    approval_id: source.approvalId,
  };
  if (decision === "approved") {
    if (typeof source.argsHash === "string" && source.argsHash) {
      payload.args_hash = source.argsHash;
    }
    if (typeof source.toolPolicyHash === "string" && source.toolPolicyHash) {
      payload.tool_policy_hash = source.toolPolicyHash;
    }
    if (source.targetVersions !== undefined && source.targetVersions !== null) {
      payload.target_versions = source.targetVersions;
    }
  }
  return {
    command_type: decision === "approved" ? "approve" : "deny",
    command_id: approvalCommandId(decision, source),
    payload,
  };
}

export interface ApprovalReceiptPatch {
  approvalId: string;
  status: string;
  outcome: string | null;
  decidedAt: string | null | undefined;
  decidedBy: string | null | undefined;
  replacementApprovalId: string | null;
  applied: boolean;
}

/**
 * 读取 approve/deny 回执里的服务端权威终态。不构成成功回执：调用方仍需按
 * `status` 渲染（pending 之外才会翻卡）；reconfirm_required 的旧卡已是
 * superseded 并带 replacement_approval_id，需刷新快照追加新卡。
 */
export function approvalReceiptPatch(receipt: CommandReceipt | null | undefined): ApprovalReceiptPatch | null {
  if (!receipt) return null;
  const rec = receipt as unknown as Record<string, unknown>;
  const commandType =
    typeof rec.command_type === "string"
      ? rec.command_type
      : typeof rec.type === "string"
        ? rec.type
        : "";
  if (commandType !== "approve" && commandType !== "deny") return null;
  const raw = rec.result;
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  const result = raw as Record<string, unknown>;
  const approvalId =
    typeof result.approval_id === "string" ? result.approval_id : null;
  const status = typeof result.status === "string" ? result.status : null;
  if (!approvalId || !status) return null;
  return {
    approvalId,
    status,
    outcome: typeof result.outcome === "string" ? result.outcome : null,
    decidedAt:
      typeof result.decided_at === "string"
        ? result.decided_at
        : result.decided_at === null
          ? null
          : undefined,
    decidedBy:
      typeof result.decided_by === "string"
        ? result.decided_by
        : result.decided_by === null
          ? null
          : undefined,
    replacementApprovalId:
      typeof result.replacement_approval_id === "string"
        ? result.replacement_approval_id
        : null,
    applied: result.applied === true,
  };
}
