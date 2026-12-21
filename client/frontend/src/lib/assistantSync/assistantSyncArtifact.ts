/**
 * c-agent-client-sync 2.3/4.3：产物卡采纳命令与固定文案。
 *
 * - 采纳是服务端唯一写入口：客户端只发一条 ``adopt_artifact`` 命令，不再调用
 *   旧端点或二次保存字段；业务值/effect/adopted 状态由服务端同事务完成。
 * - command_id 由 artifact id + 期望目标版本稳定派生：相同卡/版本重复点击或
 *   重试复用同一幂等键。
 * - 不本地推算 adopted/stale；不把 409 当成功。
 */

import type { AssistantSyncCommandEnvelope } from "./assistantSyncTransport";
import type { CommandReceipt, JsonObject, JsonValue } from "./protocol";

export const ARTIFACT_ADOPT_SUCCESS_COPY = "已写入设定并保存。";
export const ARTIFACT_ADOPT_VERSION_CHANGED_COPY =
  "这张产物生成后目标内容已有更新，已按当前版本写入；可在写回执中撤销。";
export const ARTIFACT_ADOPT_VERSION_HINT =
  "目标内容已有更新，仍可采纳；将按当前版本写入，并保留可撤销的写回执。";
export const ARTIFACT_ADOPT_ALREADY_COPY =
  "这张产物已经采纳过了，已刷新卡片状态。";
export const ARTIFACT_ADOPT_NOT_ADOPTABLE_COPY =
  "这张产物不能采纳，已刷新卡片状态。";
export const ARTIFACT_ADOPT_NOT_FOUND_COPY =
  "产物卡不存在或已不可见，已刷新卡片状态。";
export const ARTIFACT_ADOPT_CONFLICT_COPY =
  "当前状态已变化，请刷新后再试。";
export const ARTIFACT_ADOPT_TARGET_CHANGED_COPY =
  "这张产物生成后目标内容已更新，请重新生成后再采纳；当前内容没有被覆盖。";
export const ARTIFACT_ADOPT_INVALID_CHOICE_COPY =
  "选中的伏笔候选无效或尚未勾选，请重新选择后再采纳。";

function fnvHash(input: string): string {
  let hash = 0x811c9dc5;
  for (let index = 0; index < input.length; index += 1) {
    hash ^= input.charCodeAt(index);
    hash = Math.imul(hash, 0x01000193);
  }
  return (hash >>> 0).toString(36);
}

export interface ArtifactAdoptSource {
  artifactId: string;
  targetVersion?: number | string | null;
  /** 简介候选等多选一卡：把作家选中的候选下标随采纳命令送服务端。 */
  choiceIndex?: number;
  /** 伏笔候选等多选卡：一次采纳多个候选下标。 */
  choiceIndices?: number[];
}

function expectedVersion(source: ArtifactAdoptSource): string | null {
  if (source.targetVersion === null || source.targetVersion === undefined) {
    return null;
  }
  const value = String(source.targetVersion).trim();
  return value ? value : null;
}

/** 稳定 command id：同一产物/期望版本重复点击复用同一幂等键。 */
export function artifactAdoptCommandId(
  artifactId: string,
  targetVersion?: number | string | null,
  choiceIndex?: number,
  choiceIndices?: number[],
): string {
  const choice = Number.isInteger(choiceIndex) ? `\u0000${choiceIndex}` : "";
  const choices =
    Array.isArray(choiceIndices) && choiceIndices.length
      ? `\u0000${choiceIndices.join(",")}`
      : "";
  const digest = fnvHash(
    `adopt_artifact\u0000${artifactId}\u0000${targetVersion ?? ""}${choice}${choices}`,
  );
  return `art_adopt_${digest}`;
}

export function buildAdoptArtifactCommand(
  source: ArtifactAdoptSource,
): AssistantSyncCommandEnvelope {
  const payload: JsonObject = {
    artifact_id: source.artifactId,
  };
  const expected = expectedVersion(source);
  if (expected !== null) payload.expected_target_version = expected;
  if (Number.isInteger(source.choiceIndex)) {
    payload.choice_index = source.choiceIndex as number;
  }
  if (Array.isArray(source.choiceIndices) && source.choiceIndices.length) {
    payload.choice_indices = source.choiceIndices as JsonValue;
  }
  return {
    command_type: "adopt_artifact",
    command_id: artifactAdoptCommandId(
      source.artifactId,
      source.targetVersion,
      source.choiceIndex,
      source.choiceIndices,
    ),
    payload,
  };
}

export function artifactAdoptResult(
  receipt: CommandReceipt | null | undefined,
): Record<string, unknown> {
  const result = (receipt as { result?: unknown } | null | undefined)?.result;
  return result && typeof result === "object" && !Array.isArray(result)
    ? (result as Record<string, unknown>)
    : {};
}

export function artifactAdoptNotice(result: Record<string, unknown>): string {
  return result.version_changed === true
    ? ARTIFACT_ADOPT_VERSION_CHANGED_COPY
    : ARTIFACT_ADOPT_SUCCESS_COPY;
}

export type ArtifactAdoptFailure =
  | "already_adopted"
  | "not_adoptable"
  | "not_found"
  | "conflict"
  | "target_changed"
  | "invalid_choice"
  | "other";

export function classifyArtifactAdoptFailure(
  error: unknown,
): ArtifactAdoptFailure {
  const code =
    error && typeof error === "object"
      ? (error as { code?: unknown }).code
      : null;
  if (code === "artifact_already_adopted") return "already_adopted";
  if (
    code === "artifact_not_adoptable" ||
    code === "artifact_run_unavailable"
  ) {
    return "not_adoptable";
  }
  if (code === "artifact_not_found") return "not_found";
  if (
    code === "artifact_target_changed" ||
    code === "artifact_hook_missing"
  ) {
    return "target_changed";
  }
  if (code === "artifact_invalid_choice") return "invalid_choice";
  const status =
    error && typeof error === "object"
      ? (error as { status?: unknown }).status
      : null;
  if (status === 409) return "conflict";
  return "other";
}
