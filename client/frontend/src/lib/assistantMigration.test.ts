/** c-agent-client-sync 1.5：助手迁移固定文案与真实计数归一化。 */
import { describe, expect, it } from "vitest";
import {
  ASSISTANT_MIGRATION_BOUNDARY,
  ASSISTANT_MIGRATION_IN_PROGRESS_COPY,
  ASSISTANT_MIGRATION_NO_LEGACY_COPY,
  ASSISTANT_MIGRATION_NOT_MIGRATED_COPY,
  ASSISTANT_MIGRATION_PREFACE,
  ASSISTANT_MIGRATION_RETRY_SUCCESS_COPY,
  assistantMigrationHeadline,
  assistantMigrationRecordRetryable,
  assistantMigrationRecordStatusLabel,
  assistantMigrationUnfinishedLabel,
  normalizeAssistantMigration,
  type AssistantMigrationRecord,
  type AssistantMigrationSummary,
} from "./assistantMigration";

function record(over: Partial<AssistantMigrationRecord> = {}): AssistantMigrationRecord {
  return {
    id: "r1",
    attempt_seq: 1,
    started_at: "2026-12-15T10:20:00",
    finished_at: "2026-12-15T10:20:08",
    status: "succeeded",
    conversation_count: 3,
    memory_count: 4,
    decision_count: 5,
    profile_count: 2,
    unfinished_count: 0,
    pending_count: 0,
    unfinished: [],
    error_message: null,
    retry_of_record_id: null,
    legacy_version: "0.30.0",
    target_version: "0.31.0",
    source_retained: true,
    retryable: false,
    ...over,
  };
}

function summary(
  state: string,
  latestOver: Partial<AssistantMigrationRecord> = {},
  top: Partial<AssistantMigrationSummary> = {},
): AssistantMigrationSummary {
  const latest =
    state === "not_migrated" ? null : record({ status: state, ...latestOver });
  return {
    state,
    has_records: latest !== null,
    total: latest ? 1 : 0,
    latest,
    records: latest ? [latest] : [],
    has_legacy_data: true,
    retryable: false,
    legacy_version: "0.30.0",
    target_version: "0.31.0",
    source_retained: true,
    unfinished_count: latest?.unfinished_count ?? 0,
    unfinished: latest?.unfinished ?? [],
    error_message: latest?.error_message ?? null,
    read_error: null,
    ...top,
  };
}

describe("1.5 助手数据迁移固定告知与状态文案", () => {
  it("迁移前告知/旧版边界固定文案与未迁移/无旧数据/迁移中", () => {
    expect(ASSISTANT_MIGRATION_PREFACE).toBe(
      "这次迁移也会一并处理旧版助手对话、决策、记忆与画像。它们只保存在新版本；旧版只能继续使用作品、模型配置和角色库，不能查看或带回助手数据。",
    );
    expect(ASSISTANT_MIGRATION_BOUNDARY).toBe(
      "作品、模型配置、角色库可在旧版本继续使用；助手对话、决策、记忆与画像只保存在新版本，旧版本无法查看或带回。",
    );
    expect(assistantMigrationHeadline(summary("not_migrated"))).toBe(
      ASSISTANT_MIGRATION_NOT_MIGRATED_COPY,
    );
    expect(
      assistantMigrationHeadline(
        summary("not_migrated", {}, { has_legacy_data: false }),
      ),
    ).toBe(ASSISTANT_MIGRATION_NO_LEGACY_COPY);
    expect(assistantMigrationHeadline(summary("in_progress"))).toBe(
      ASSISTANT_MIGRATION_IN_PROGRESS_COPY,
    );
  });

  it("成功用真实计数；无旧数据不是失败；重试成功单独固定句", () => {
    expect(assistantMigrationHeadline(summary("succeeded"))).toBe(
      "助手数据迁移完成：3 段对话、4 条书级记忆、5 条书级决策、2 份画像。",
    );
    expect(assistantMigrationHeadline(summary("no_legacy_data"))).toBe(
      "旧版本没有助手记录，本次未导入助手数据。",
    );
    expect(
      assistantMigrationHeadline(
        summary("succeeded", { retry_of_record_id: "r0", conversation_count: 1 }),
      ),
    ).toBe(ASSISTANT_MIGRATION_RETRY_SUCCESS_COPY);
  });

  it("部分失败/失败/待补迁固定文案与真实计数", () => {
    expect(
      assistantMigrationHeadline(summary("partial_failed", { unfinished_count: 2 })),
    ).toBe(
      "作品、模型配置、角色库已完成迁移；助手数据有 2 项未完成。已完成的内容可以使用；旧文件仍保留，重试不会重复导入。",
    );
    expect(
      assistantMigrationHeadline(
        summary("failed", { error_message: "磁盘空间不足。", unfinished_count: 1 }),
      ),
    ).toBe(
      "助手数据迁移失败：磁盘空间不足。作品、模型配置、角色库已可使用；旧文件没有删除。",
    );
    expect(
      assistantMigrationHeadline(
        summary("pending_books", { pending_count: 2, unfinished_count: 3 }),
      ),
    ).toBe(
      "有 2 项暂时无法迁移（原因：对应书尚未迁入/源暂不可用）；旧文件保留。下次从本入口点击迁移时补迁。",
    );
  });
});

describe("1.5 迁移记录/未完成项与 state flags", () => {
  it("归一化 records/unfinished/source flags，真实计数不伪造", () => {
    const normalized = normalizeAssistantMigration({
      state: "partial_failed",
      has_legacy_data: true,
      retryable: true,
      latest: {
        id: "r2",
        status: "partial_failed",
        conversation_count: 7,
        memory_count: 1,
        decision_count: 2,
        profile_count: 3,
        unfinished_count: 2,
        unfinished: [
          { kind: "conversation", source_id: "s1", reason: "缺少消息体", category: "unfinished" },
          { kind: "memory", source_id: "m1", reason: "对应书尚未迁入", category: "pending" },
        ],
        error_message: "部分内容没写入",
        retry_of_record_id: "r1",
        source_retained: true,
      },
      records: [
        { id: "r2", status: "partial_failed", conversation_count: 7 },
        { id: "r1", status: "failed", conversation_count: 0, error_message: "源暂不可用" },
      ],
    });
    expect(normalized.latest?.conversation_count).toBe(7);
    expect(normalized.latest?.memory_count).toBe(1);
    expect(normalized.latest?.decision_count).toBe(2);
    expect(normalized.latest?.profile_count).toBe(3);
    expect(normalized.latest?.pending_count).toBe(1);
    expect(normalized.has_legacy_data).toBe(true);
    expect(normalized.retryable).toBe(true);
    expect(normalized.records.map((r) => r.id)).toEqual(["r2", "r1"]);
    expect(assistantMigrationRecordStatusLabel("partial_failed")).toBe("部分失败");
    expect(assistantMigrationRecordStatusLabel("no_legacy_data")).toBe("无旧数据");
    expect(assistantMigrationRecordStatusLabel("pending_books")).toBe("待补迁");
    expect(assistantMigrationRecordRetryable(normalized.records[0]!)).toBe(true);
    expect(
      assistantMigrationUnfinishedLabel(normalized.latest!.unfinished[0]!),
    ).toContain("未完成 · conversation（s1）：缺少消息体");
    expect(
      assistantMigrationUnfinishedLabel(normalized.latest!.unfinished[1]!),
    ).toContain("待补迁 · memory（m1）：对应书尚未迁入");
  });
});
