/**
 * c-agent-policy-approval frontend 3.1：书级授权档位（两层）的纯帮助函数。
 *
 * - 唯一合法值：confirm_each / allow_book；存量 allow_all 读取等价 allow_book。
 * - 档位切换走既有 /commands 的 auth 命令（书级 grant），不新增接口。
 */

import type { AssistantSyncCommandEnvelope } from "./assistantSyncTransport";
import type { CommandReceipt, JsonObject, JsonValue } from "./protocol";

export type PolicyTier = "confirm_each" | "allow_book";

export const POLICY_TIER_CONFIRM_EACH: PolicyTier = "confirm_each";
export const POLICY_TIER_ALLOW_BOOK: PolicyTier = "allow_book";
export const POLICY_TIERS: readonly PolicyTier[] = [
  POLICY_TIER_CONFIRM_EACH,
  POLICY_TIER_ALLOW_BOOK,
];

export const AUTH_NEXT_RUN_NOTICE =
  "新档位从下一轮对话生效；正在进行的一轮仍按开始时的授权设置执行。";

export const AUTH_MAX_REQUIRED_COPY =
  "自动执行是 MAX 专属；升级后我就能在本书内放手干活。";
export const AUTH_SWITCH_FAILED_COPY =
  "授权档位切换失败，已保持原档位，请重试。";
export const AUTH_SWITCH_CONFLICT_COPY =
  "授权档位切换未成功（状态已变化），已保持原档位，请重试。";

export function normalizePolicyTier(value: unknown): PolicyTier | null {
  if (value === "confirm_each") return "confirm_each";
  if (value === "allow_book" || value === "allow_all") return "allow_book";
  return null;
}

export function isLegacyAllowAllTier(value: unknown): boolean {
  return value === "allow_all";
}

/** command_id 必须每次用户切换唯一；网络重试由调用方复用同一个 id。 */
export function authCommandIdFromRequestId(requestId: string): string {
  return requestId.replace(/^req[_-]/, "auth_").slice(0, 64);
}

export function buildAuthCommand(
  novelId: string,
  tier: PolicyTier | null,
  commandId: string,
): AssistantSyncCommandEnvelope {
  const payload: JsonObject = tier ? { novel_id: novelId, tier } : { novel_id: novelId };
  return { command_type: "auth", command_id: commandId, payload };
}

export interface AuthReceiptPatch {
  novelId: string | null;
  tier: PolicyTier | null;
  previousTier: string | null;
  outcome: string | null;
  applied: boolean;
  allowedTiers: string[];
}

export function authReceiptPatch(receipt: unknown): AuthReceiptPatch | null {
  const rec =
    receipt && typeof receipt === "object" && !Array.isArray(receipt)
      ? (receipt as Record<string, unknown>)
      : {};
  const commandType =
    typeof rec.command_type === "string"
      ? rec.command_type
      : typeof rec.type === "string"
        ? rec.type
        : "";
  if (commandType !== "auth") return null;
  const resultRec =
    rec.result && typeof rec.result === "object" && !Array.isArray(rec.result)
      ? (rec.result as Record<string, unknown>)
      : {};
  const tier = normalizePolicyTier(resultRec.tier ?? rec.tier);
  const novelId =
    typeof resultRec.novel_id === "string"
      ? resultRec.novel_id
      : typeof rec.novel_id === "string"
        ? rec.novel_id
        : null;
  if (!tier || !novelId) return null;
  return {
    novelId,
    tier,
    previousTier:
      typeof resultRec.previous_tier === "string"
        ? resultRec.previous_tier
        : null,
    outcome:
      typeof resultRec.outcome === "string" ? resultRec.outcome : null,
    applied: resultRec.applied === true,
    allowedTiers: Array.isArray(resultRec.allowed_tiers)
      ? resultRec.allowed_tiers.filter(
          (item): item is string => typeof item === "string",
        )
      : [],
  };
}

export interface AuthFailureView {
  code: string | null;
  status: number | null;
  kind: "max_required" | "conflict" | "failed";
  message: string;
  retryable: boolean;
  feature: string | null;
  tierRequired: string | null;
}

export function classifyAuthFailure(error: unknown): AuthFailureView {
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
  const feature =
    typeof details.feature === "string"
      ? details.feature
      : typeof rec.feature === "string"
        ? rec.feature
        : null;
  const tierRequired =
    typeof details.tier_required === "string"
      ? details.tier_required
      : typeof rec.tier_required === "string"
        ? rec.tier_required
        : null;
  const maxRequired =
    code === "max_required" ||
    code === "feature_required" ||
    status === 403 ||
    tierRequired === "max";
  if (maxRequired) {
    return {
      code,
      status,
      kind: "max_required",
      message:
        rawMessage && rawMessage.includes("MAX")
          ? rawMessage
          : rawMessage
            ? `${AUTH_MAX_REQUIRED_COPY}（${rawMessage}）`
            : AUTH_MAX_REQUIRED_COPY,
      retryable: true,
      feature,
      tierRequired: tierRequired ?? "max",
    };
  }
  if (status === 409 || code === "conflict" || (code && code.includes("conflict"))) {
    return {
      code,
      status,
      kind: "conflict",
      message: rawMessage || AUTH_SWITCH_CONFLICT_COPY,
      retryable: true,
      feature,
      tierRequired,
    };
  }
  return {
    code,
    status,
    kind: "failed",
    message: rawMessage
      ? `${AUTH_SWITCH_FAILED_COPY}（${rawMessage}）`
      : AUTH_SWITCH_FAILED_COPY,
    retryable: true,
    feature,
    tierRequired,
  };
}

/** 选择器显示的唯一档位；旧值 allow_all → 自动档（不再提供 allow_all 选项）。 */
export const AUTH_TIER_OPTIONS: Array<{
  value: PolicyTier;
  label: string;
  tooltip: string;
  maxOnly?: boolean;
}> = [
  {
    value: "confirm_each",
    label: "每写必确认",
    tooltip: "每次写入前弹授权卡，你允许了才执行",
  },
  {
    value: "allow_book",
    label: "自动执行·本书内",
    tooltip: "MAX 专属：本书内写入不再逐次询问；危险操作仍会弹卡确认",
    maxOnly: true,
  },
];
