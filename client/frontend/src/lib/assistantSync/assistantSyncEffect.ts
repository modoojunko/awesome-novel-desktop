/**
 * c-agent-client-sync 4.4/4.5：服务端写 effect 的纯帮助函数。
 *
 * effect 事件是唯一权威依据：effect_id / entity_type / field_path / before /
 * after / version_before|after / undoable / receipt_message_id。
 * 撤销走既有 commands 的 undo_effect（不会调用“撤销当前授权”）。
 */
import type { AssistantSyncCommandEnvelope } from "./assistantSyncTransport";
import type { JsonValue } from "./protocol";

export type WriteEffectRefreshDomain = "volumes" | "kb" | "chapters" | "settings";

export const UNDO_EFFECT_CONFLICT_MESSAGE =
  "这个字段在你之后又被修改过，不能再撤销这次更新；当前内容没有被覆盖。";
export const UNDO_EFFECT_SUCCESS_MESSAGE =
  "已撤销助手这次更新，字段已恢复为更新前的值。";
export const UNDO_EFFECT_ALREADY_DONE_MESSAGE =
  "这条写入已经撤销过了，不会再次执行。";

export interface WriteEffectViewLike {
  id: string;
  entityType: string;
  entityId: string;
  fieldPath: string;
  before: JsonValue;
  after: JsonValue;
  versionBefore: number | null;
  versionAfter: number | null;
  undoable: boolean;
  receiptMessageId: string | null;
  createdAt: string | null;
  undoneAt: string | null;
  undoReceiptMessageId: string | null;
}

/** 实体类型 → 读模型刷新域（覆盖 volume/chapter/setting/kb_entry 四个写 effect adapter）。 */
export function writeEffectRefreshDomain(entityType: string): WriteEffectRefreshDomain | null {
  if (entityType === "volume") return "volumes";
  if (entityType === "chapter") return "chapters";
  if (entityType === "setting") return "settings";
  if (entityType === "kb_entry") return "kb";
  return null;
}

export function writeEffectRefreshDomains(effects: Array<{ entityType: string }>): WriteEffectRefreshDomain[] {
  const out = new Set<WriteEffectRefreshDomain>();
  for (const effect of effects) {
    const domain = writeEffectRefreshDomain(effect.entityType);
    if (domain) out.add(domain);
  }
  return [...out];
}

export function writeEffectEntityLabel(entityType: string): string {
  if (entityType === "volume") return "卷纲";
  if (entityType === "chapter") return "章纲";
  if (entityType === "setting") return "设定";
  if (entityType === "kb_entry") return "知识条目";
  if (entityType === "hook") return "伏笔";
  return entityType || "内容";
}

function fnvHash(input: string): string {
  let hash = 0x811c9dc5;
  for (let i = 0; i < input.length; i += 1) {
    hash ^= input.charCodeAt(i);
    hash = Math.imul(hash, 0x01000193);
  }
  return (hash >>> 0).toString(36);
}

/** 同一 effect + 预期版本的重试/双点共用 command id（服务端幂等）。 */
export function undoEffectCommandId(effectId: string, expectedVersion: number | null): string {
  return `undo_${fnvHash(`${effectId}\u0000${expectedVersion ?? ""}`)}`;
}

export function buildUndoEffectCommand(
  effectId: string,
  expectedVersion: number | null,
): AssistantSyncCommandEnvelope {
  return {
    command_type: "undo_effect",
    command_id: undoEffectCommandId(effectId, expectedVersion),
    payload: {
      effect_id: effectId,
      ...(expectedVersion !== null && expectedVersion !== undefined
        ? { expected_version: expectedVersion }
        : {}),
    },
  };
}

export interface UndoEffectFailure {
  kind: "conflict" | "already_undone" | "not_undoable" | "not_found" | "failed";
  code: string | null;
  status: number | null;
  message: string;
  conflict: boolean;
}

/** 版本/值冲突与其它失败分开：冲突绝不静默覆盖，并给“重新载入”出口。 */
export function classifyUndoEffectFailure(error: unknown): UndoEffectFailure {
  const rec =
    error && typeof error === "object" && !Array.isArray(error)
      ? (error as Record<string, unknown>)
      : {};
  const details =
    rec.details && typeof rec.details === "object" && !Array.isArray(rec.details)
      ? (rec.details as Record<string, unknown>)
      : {};
  const code =
    typeof rec.code === "string"
      ? rec.code
      : typeof details.reason === "string"
        ? details.reason
        : null;
  const status = typeof rec.status === "number" ? rec.status : null;
  const rawMessage =
    typeof rec.message === "string" && rec.message.trim() ? rec.message : "";
  if (
    code === "effect_version_conflict" ||
    details.reason === "version_mismatch" ||
    details.reason === "value_mismatch" ||
    details.reason === "expected_version_mismatch"
  ) {
    return {
      kind: "conflict",
      code,
      status,
      message:
        rawMessage.includes("不能再撤销")
          ? rawMessage
          : UNDO_EFFECT_CONFLICT_MESSAGE,
      conflict: true,
    };
  }
  if (code === "effect_already_undone") {
    return {
      kind: "already_undone",
      code,
      status,
      message: rawMessage || UNDO_EFFECT_ALREADY_DONE_MESSAGE,
      conflict: false,
    };
  }
  if (code === "effect_not_undoable") {
    return {
      kind: "not_undoable",
      code,
      status,
      message: rawMessage || "这次写入不支持撤销，当前内容没有被覆盖。",
      conflict: false,
    };
  }
  if (code === "effect_not_found") {
    return {
      kind: "not_found",
      code,
      status,
      message: rawMessage || "这条写入记录已不存在，请重新载入。",
      conflict: false,
    };
  }
  return {
    kind: "failed",
    code,
    status,
    message: rawMessage || "撤销没有完成，请稍后重试。",
    conflict: false,
  };
}
