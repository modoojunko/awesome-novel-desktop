/**
 * c-agent-client-sync 3.5：记忆确认 / 敏感画像提案卡的命令与固定文案。
 *
 * - 事实源是服务端 `agent_interactions`；本模块只生成幂等命令信封与展示文本，
 *   不在本地转换状态/过期/阻塞 run。
 * - 所有命令带当前 revision；command_id 由 command_type + interaction_id +
 *   revision + final_text 稳定派生，同内容重试/重复点击复用同一 id。
 */

import type { AssistantSyncCommandEnvelope } from "./assistantSyncTransport";
import type { CommandReceipt, JsonValue } from "./protocol";

export const INTERACTION_KIND_WRITING_RULE = "writing_rule_confirm";
export const INTERACTION_KIND_PROFILE_PROPOSAL = "profile_proposal";

export const INTERACTION_EVIDENCE_FOOTNOTE =
  "只有你本人明确要求记住，或在这里确认，才会保存。助手自己说‘你同意了’、引用或转述书稿/知识库里的话不算。";
export const PROFILE_PROPOSAL_FOOTNOTE =
  "这类信息会先让你确认；确认前不会写入作家画像。";
export const INTERACTION_EDIT_HINT =
  "你可以改到满意再确认；确认后以你修改后的文字为准。";

export const INTERACTION_CONFIRM_RECEIPT =
  "已记住，下一次对话或正文生成时生效；这一轮已发出的内容不变。";
export const PROFILE_APPROVE_RECEIPT =
  "已写入作家画像，后续助手起草会使用；不会进入章节正文生成。";
export const INTERACTION_DENY_RECEIPT =
  "未记住，不会用于后续对话或正文生成。";
export const INTERACTION_WITHDRAW_RECEIPT = "已撤下，未保存。";

export type InteractionCommandAction = "edit" | "approve" | "deny" | "withdraw";
export type InteractionCommandKind =
  | "interaction_edit"
  | "interaction_approve"
  | "interaction_deny"
  | "interaction_withdraw";

const COMMAND_BY_ACTION: Record<InteractionCommandAction, InteractionCommandKind> = {
  edit: "interaction_edit",
  approve: "interaction_approve",
  deny: "interaction_deny",
  withdraw: "interaction_withdraw",
};

const COMMAND_PREFIX: Record<InteractionCommandKind, string> = {
  interaction_edit: "ie",
  interaction_approve: "ia",
  interaction_deny: "id",
  interaction_withdraw: "iw",
};

function fnvHash(input: string): string {
  let hash = 0x811c9dc5;
  for (let index = 0; index < input.length; index += 1) {
    hash ^= input.charCodeAt(index);
    hash = Math.imul(hash, 0x01000193);
  }
  return (hash >>> 0).toString(36);
}

/** 稳定 command id：相同交互/修订/最终文本 → 同 id，可安全重试/重复点击。 */
export function interactionCommandId(
  commandType: InteractionCommandKind,
  interactionId: string,
  revision: number,
  finalText?: string | null,
): string {
  const digest = fnvHash(
    `${commandType}\u0000${interactionId}\u0000${revision}\u0000${finalText ?? ""}`,
  );
  // 不把长 id 拼进 command_id（上限 64）；hash 已包含全部稳定输入。
  return `int_${COMMAND_PREFIX[commandType]}_${digest}`;
}

export interface InteractionCommandSource {
  interactionId: string;
  revision: number;
}

export function buildInteractionEditCommand(
  source: InteractionCommandSource,
  finalText: string,
): AssistantSyncCommandEnvelope {
  return {
    command_type: COMMAND_BY_ACTION.edit,
    command_id: interactionCommandId(
      COMMAND_BY_ACTION.edit,
      source.interactionId,
      source.revision,
      finalText,
    ),
    payload: {
      interaction_id: source.interactionId,
      revision: source.revision,
      final_text: finalText,
    },
  };
}

export function buildInteractionApproveCommand(
  source: InteractionCommandSource,
  finalText?: string | null,
): AssistantSyncCommandEnvelope {
  const effectiveFinal = typeof finalText === "string" ? finalText : null;
  return {
    command_type: COMMAND_BY_ACTION.approve,
    command_id: interactionCommandId(
      COMMAND_BY_ACTION.approve,
      source.interactionId,
      source.revision,
      effectiveFinal,
    ),
    payload: {
      interaction_id: source.interactionId,
      revision: source.revision,
      ...(effectiveFinal !== null ? { final_text: effectiveFinal } : {}),
    },
  };
}

export function buildInteractionDenyCommand(
  source: InteractionCommandSource,
): AssistantSyncCommandEnvelope {
  return {
    command_type: COMMAND_BY_ACTION.deny,
    command_id: interactionCommandId(
      COMMAND_BY_ACTION.deny,
      source.interactionId,
      source.revision,
    ),
    payload: { interaction_id: source.interactionId, revision: source.revision },
  };
}

export function buildInteractionWithdrawCommand(
  source: InteractionCommandSource,
): AssistantSyncCommandEnvelope {
  return {
    command_type: COMMAND_BY_ACTION.withdraw,
    command_id: interactionCommandId(
      COMMAND_BY_ACTION.withdraw,
      source.interactionId,
      source.revision,
    ),
    payload: { interaction_id: source.interactionId, revision: source.revision },
  };
}

/** 按 kind 选择确认按钮/脚注/成功回执的固定文案（不向用户泄露内部字段名）。 */
export function interactionConfirmLabel(kind: string | null, editing: boolean): string {
  if (kind === INTERACTION_KIND_PROFILE_PROPOSAL) {
    return editing ? "按修改后的内容写入画像" : "确认并写入画像";
  }
  return editing ? "按修改后的内容确认" : "确认并记住";
}

export function interactionDenyLabel(kind: string | null): string {
  return kind === INTERACTION_KIND_PROFILE_PROPOSAL ? "不写入" : "不记住";
}

export function interactionFootnote(kind: string | null): string {
  return kind === INTERACTION_KIND_PROFILE_PROPOSAL
    ? PROFILE_PROPOSAL_FOOTNOTE
    : INTERACTION_EVIDENCE_FOOTNOTE;
}

export function interactionConfirmReceipt(kind: string | null, action: InteractionCommandAction): string | null {
  switch (action) {
    case "approve":
      return kind === INTERACTION_KIND_PROFILE_PROPOSAL
        ? PROFILE_APPROVE_RECEIPT
        : INTERACTION_CONFIRM_RECEIPT;
    case "deny":
      return INTERACTION_DENY_RECEIPT;
    case "withdraw":
      return INTERACTION_WITHDRAW_RECEIPT;
    default:
      return null;
  }
}

/** `interaction.changed` 事件只带元数据；从既有 payload + 文本字段取展示文本。 */
export function interactionTexts(payload: unknown): {
  originalText: string;
  finalText: string;
  edited: boolean;
} {
  const record =
    payload && typeof payload === "object" && !Array.isArray(payload)
      ? (payload as Record<string, unknown>)
      : {};
  const original =
    typeof record.original_text === "string"
      ? record.original_text
      : typeof record.proposal === "string"
        ? record.proposal
        : typeof record.final_text === "string"
          ? record.final_text
          : "";
  const final =
    typeof record.final_text === "string" && record.final_text.length > 0
      ? record.final_text
      : original;
  return { originalText: original, finalText: final, edited: final !== original };
}

export interface InteractionCommandResultDoc {
  interactionId: string;
  status: string | null;
  revision: number | null;
  applied: boolean;
  outcome: string | null;
  previousStatus: string | null;
  decidedAt: string | null;
  decidedBy: string | null;
  supersededById: string | null;
  finalText: string | null;
}

/** 从 commands 回执 result 里取 interaction 结果（兼容直接 result 或 receipt.result）。 */
export function interactionCommandResult(
  receipt: CommandReceipt | null | undefined,
): InteractionCommandResultDoc | null {
  if (!receipt) return null;
  const raw = (receipt.result ?? receipt) as unknown;
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  const record = raw as Record<string, unknown>;
  const id = record.interaction_id;
  if (typeof id !== "string" || !id) return null;
  const num = (value: unknown): number | null =>
    typeof value === "number" && Number.isFinite(value) ? value : null;
  const str = (value: unknown): string | null =>
    typeof value === "string" && value ? value : null;
  return {
    interactionId: id,
    status: str(record.status),
    revision: num(record.revision),
    applied: record.applied === true,
    outcome: str(record.outcome),
    previousStatus: str(record.previous_status),
    decidedAt: str(record.decided_at),
    decidedBy: str(record.decided_by),
    supersededById: str(record.superseded_by_id),
    finalText:
      typeof record.final_text === "string" ? record.final_text : null,
  };
}

/** 结果是否是服务端接受的“已处理/已失效”（用于刷新，不重复写）。 */
export function isAlreadyHandledOutcome(outcome: string | null): boolean {
  return (
    outcome === "already_processed" ||
    outcome === "already_invalidated" ||
    outcome === "unchanged"
  );
}

export type { JsonValue };
