/**
 * c-agent-client-sync 1.5 / c-agent-runtime-sqlite 3.2b:
 * 账户 › 本机旧版本数据 的独立「助手数据迁移」告知/结果/永久记录读模型与固定文案。
 *
 * 数据只来自既有 GET /api/backup/db-migration/assistant（以及 candidates/status
 * 返回的 assistant_migration 副本）。这里不触发迁移，也不受提醒抑制/已阅影响。
 */

export const ASSISTANT_MIGRATION_PREFACE =
  "这次迁移也会一并处理旧版助手对话、决策、记忆与画像。它们只保存在新版本；旧版只能继续使用作品、模型配置和角色库，不能查看或带回助手数据。";
export const ASSISTANT_MIGRATION_BOUNDARY =
  "作品、模型配置、角色库可在旧版本继续使用；助手对话、决策、记忆与画像只保存在新版本，旧版本无法查看或带回。";

export const ASSISTANT_MIGRATION_NOT_MIGRATED_COPY = "助手数据尚未迁移。";
export const ASSISTANT_MIGRATION_IN_PROGRESS_COPY = "正在迁移助手数据……";
export const ASSISTANT_MIGRATION_NO_LEGACY_COPY =
  "旧版本没有助手记录，本次未导入助手数据。";
export const ASSISTANT_MIGRATION_RETRY_SUCCESS_COPY = "助手数据已补齐。";

export const ASSISTANT_MIGRATION_RETRYABLE_STATUSES = [
  "partial_failed",
  "failed",
  "pending_books",
] as const;

export interface AssistantMigrationUnfinishedItem {
  kind: string;
  source_id: string;
  reason: string;
  category: "unfinished" | "pending";
  source_type?: string;
  source_path?: string;
  novel_id?: string | null;
  detail?: Record<string, unknown>;
}

export interface AssistantMigrationRecord {
  id: string;
  attempt_seq: number | null;
  started_at: string | null;
  finished_at: string | null;
  status: string;
  conversation_count: number;
  memory_count: number;
  decision_count: number;
  profile_count: number;
  unfinished_count: number;
  pending_count: number;
  unfinished: AssistantMigrationUnfinishedItem[];
  error_message: string | null;
  retry_of_record_id: string | null;
  legacy_version: string | null;
  target_version: string | null;
  source_retained: boolean | null;
  retryable: boolean;
}

export interface AssistantMigrationSummary {
  state: string;
  has_records: boolean;
  total: number;
  latest: AssistantMigrationRecord | null;
  records: AssistantMigrationRecord[];
  has_legacy_data: boolean;
  retryable: boolean;
  legacy_version: string | null;
  target_version: string | null;
  source_retained: boolean | null;
  unfinished_count: number;
  unfinished: AssistantMigrationUnfinishedItem[];
  error_message: string | null;
  read_error: string | null;
}

function asRecord(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {};
}

function str(...values: unknown[]): string | null {
  for (const value of values) {
    if (typeof value === "string" && value.trim()) return value;
  }
  return null;
}

function num(value: unknown, fallback = 0): number {
  return typeof value === "number" && Number.isFinite(value) ? value : fallback;
}

function bool(value: unknown): boolean {
  return value === true;
}

export function normalizeAssistantMigrationUnfinished(
  value: unknown,
): AssistantMigrationUnfinishedItem[] {
  if (!Array.isArray(value)) return [];
  return value.map((raw) => {
    const item = asRecord(raw);
    const category = item.category === "pending" ? "pending" : "unfinished";
    return {
      kind: str(item.kind) ?? "",
      source_id: str(item.source_id) ?? "",
      reason: str(item.reason) ?? "",
      category,
      ...(typeof item.source_type === "string" ? { source_type: item.source_type } : {}),
      ...(typeof item.source_path === "string" ? { source_path: item.source_path } : {}),
      ...(typeof item.novel_id === "string" ? { novel_id: item.novel_id } : {}),
      ...(item.detail && typeof item.detail === "object" && !Array.isArray(item.detail)
        ? { detail: item.detail as Record<string, unknown> }
        : {}),
    };
  });
}

function normalizeRecord(raw: unknown): AssistantMigrationRecord {
  const item = asRecord(raw);
  const status = str(item.status) ?? "not_migrated";
  const unfinished = normalizeAssistantMigrationUnfinished(item.unfinished);
  const pendingCountFromItems = unfinished.filter(
    (entry) => entry.category === "pending",
  ).length;
  return {
    id: str(item.id) ?? "",
    attempt_seq: typeof item.attempt_seq === "number" ? item.attempt_seq : null,
    started_at: str(item.started_at),
    finished_at: str(item.finished_at),
    status,
    conversation_count: num(item.conversation_count),
    memory_count: num(item.memory_count),
    decision_count: num(item.decision_count),
    profile_count: num(item.profile_count),
    unfinished_count: num(
      item.unfinished_count,
      unfinished.length > 0 ? unfinished.length : 0,
    ),
    pending_count:
      typeof item.pending_count === "number"
        ? item.pending_count
        : pendingCountFromItems,
    unfinished,
    error_message: str(item.error_message),
    retry_of_record_id: str(item.retry_of_record_id),
    legacy_version: str(item.legacy_version),
    target_version: str(item.target_version),
    source_retained:
      typeof item.source_retained === "boolean" ? item.source_retained : null,
    retryable:
      typeof item.retryable === "boolean"
        ? item.retryable
        : (ASSISTANT_MIGRATION_RETRYABLE_STATUSES as readonly string[]).includes(
            status,
          ),
  };
}

/** 归一化 GET /assistant 或 candidates.data.assistant_migration 的 data 部分。 */
export function normalizeAssistantMigration(input: unknown): AssistantMigrationSummary {
  const raw = asRecord(input);
  const latest = raw.latest ? normalizeRecord(raw.latest) : null;
  const records = Array.isArray(raw.records)
    ? raw.records.map(normalizeRecord)
    : [];
  const state =
    str(raw.state, raw.status, latest?.status) ??
    "not_migrated";
  const unfinished = normalizeAssistantMigrationUnfinished(raw.unfinished);
  return {
    state,
    has_records: raw.has_records === undefined ? Boolean(latest || records.length) : bool(raw.has_records),
    total: num(raw.total, records.length),
    latest,
    records,
    has_legacy_data: bool(raw.has_legacy_data),
    retryable:
      typeof raw.retryable === "boolean"
        ? raw.retryable
        : Boolean(latest?.retryable),
    legacy_version: str(raw.legacy_version, latest?.legacy_version),
    target_version: str(raw.target_version, latest?.target_version),
    source_retained:
      typeof raw.source_retained === "boolean"
        ? raw.source_retained
        : latest?.source_retained ?? null,
    unfinished_count: num(
      raw.unfinished_count,
      latest?.unfinished_count ?? unfinished.length,
    ),
    unfinished:
      unfinished.length > 0 ? unfinished : latest?.unfinished ?? [],
    error_message: str(raw.error_message, latest?.error_message),
    read_error: str(raw.read_error),
  };
}

export function assistantMigrationCountsSentence(record: AssistantMigrationRecord): string {
  return `${record.conversation_count} 段对话、${record.memory_count} 条书级记忆、${record.decision_count} 条书级决策、${record.profile_count} 份画像`;
}

function trimSentenceEnd(text: string): string {
  return text.replace(/[。.\s]+$/u, "");
}

/**
 * 最新状态的固定主文案。未迁移且 has_legacy_data=false 按“没有旧助手数据”承载。
 * 部分失败/失败/待补迁的额外出口由组件负责（查看未完成项/重试）。
 */
export function assistantMigrationHeadline(
  summary: AssistantMigrationSummary,
): string {
  const record = summary.latest;
  const state = summary.state;
  if (state === "in_progress") return ASSISTANT_MIGRATION_IN_PROGRESS_COPY;
  if (state === "no_legacy_data") return ASSISTANT_MIGRATION_NO_LEGACY_COPY;
  if (state === "succeeded" && record) {
    if (record.retry_of_record_id) return ASSISTANT_MIGRATION_RETRY_SUCCESS_COPY;
    return `助手数据迁移完成：${assistantMigrationCountsSentence(record)}。`;
  }
  if (state === "partial_failed" && record) {
    return `作品、模型配置、角色库已完成迁移；助手数据有 ${record.unfinished_count} 项未完成。已完成的内容可以使用；旧文件仍保留，重试不会重复导入。`;
  }
  if (state === "pending_books" && record) {
    const pending = record.pending_count > 0 ? record.pending_count : record.unfinished_count;
    return `有 ${pending} 项暂时无法迁移（原因：对应书尚未迁入/源暂不可用）；旧文件保留。下次从本入口点击迁移时补迁。`;
  }
  if (state === "failed" && record) {
    const reason = trimSentenceEnd(record.error_message ?? "") || "原因未知";
    return `助手数据迁移失败：${reason}。作品、模型配置、角色库已可使用；旧文件没有删除。`;
  }
  if (state === "not_migrated") {
    return summary.has_legacy_data
      ? ASSISTANT_MIGRATION_NOT_MIGRATED_COPY
      : ASSISTANT_MIGRATION_NO_LEGACY_COPY;
  }
  return ASSISTANT_MIGRATION_NOT_MIGRATED_COPY;
}

export function assistantMigrationRecordStatusLabel(status: string): string {
  switch (status) {
    case "in_progress":
      return "迁移中";
    case "succeeded":
      return "成功";
    case "no_legacy_data":
      return "无旧数据";
    case "partial_failed":
      return "部分失败";
    case "failed":
      return "失败";
    case "pending_books":
      return "待补迁";
    default:
      return status || "未迁移";
  }
}

export function assistantMigrationRecordRetryable(record: AssistantMigrationRecord): boolean {
  return (
    record.retryable ||
    (ASSISTANT_MIGRATION_RETRYABLE_STATUSES as readonly string[]).includes(record.status)
  );
}

export function assistantMigrationRecordHeadline(record: AssistantMigrationRecord): string {
  if (record.status === "succeeded") {
    return record.retry_of_record_id
      ? ASSISTANT_MIGRATION_RETRY_SUCCESS_COPY
      : `助手数据迁移完成：${assistantMigrationCountsSentence(record)}。`;
  }
  if (record.status === "partial_failed") {
    return `作品、模型配置、角色库已完成迁移；助手数据有 ${record.unfinished_count} 项未完成。`;
  }
  if (record.status === "pending_books") {
    return `有 ${record.pending_count > 0 ? record.pending_count : record.unfinished_count} 项暂时无法迁移；旧文件保留。`;
  }
  if (record.status === "failed") {
    return `助手数据迁移失败：${trimSentenceEnd(record.error_message ?? "") || "原因未知"}`;
  }
  if (record.status === "no_legacy_data") return ASSISTANT_MIGRATION_NO_LEGACY_COPY;
  if (record.status === "in_progress") return ASSISTANT_MIGRATION_IN_PROGRESS_COPY;
  return ASSISTANT_MIGRATION_NOT_MIGRATED_COPY;
}

export function assistantMigrationTimeLabel(iso: string | null): string {
  if (!iso) return "时间未知";
  return iso.replace("T", " ").replace(/\.\d+/u, "").slice(0, 19);
}

export function assistantMigrationUnfinishedLabel(
  item: AssistantMigrationUnfinishedItem,
): string {
  const category = item.category === "pending" ? "待补迁" : "未完成";
  const id = item.source_id ? `（${item.source_id}）` : "";
  const kind = item.kind ? `${item.kind}${id}` : id || "项目";
  return `${category} · ${kind}：${item.reason || "原因未知"}`;
}
