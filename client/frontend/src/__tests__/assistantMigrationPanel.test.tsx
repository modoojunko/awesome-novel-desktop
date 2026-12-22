/** c-agent-client-sync 1.5：独立助手数据迁移告知/结果/永久记录区。 */
// @vitest-environment jsdom
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import AssistantMigrationPanel from "@/components/AssistantMigrationPanel";
import { ASSISTANT_MIGRATION_BOUNDARY, ASSISTANT_MIGRATION_PREFACE } from "@/lib/assistantMigration";

const apiState = vi.hoisted(() => ({ get: vi.fn() }));
vi.mock("@/lib/api", () => ({ api: apiState }));

function record(over: Record<string, unknown> = {}) {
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
    source_retained: true,
    retryable: false,
    ...over,
  };
}

function summary(
  state: string,
  latestOver: Record<string, unknown> = {},
  topOver: Record<string, unknown> = {},
) {
  const latest = state === "not_migrated" ? null : record({ status: state, ...latestOver });
  return {
    state,
    status: state,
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
    ...topOver,
  };
}

function respondWith(data: unknown) {
  apiState.get.mockResolvedValue({ code: 0, data });
}

function renderPanel(props: Partial<React.ComponentProps<typeof AssistantMigrationPanel>> = {}) {
  return render(<AssistantMigrationPanel open {...props} />);
}

beforeEach(() => {
  apiState.get.mockReset();
  apiState.get.mockResolvedValue({ code: 0, data: {} });
});

describe("AssistantMigrationPanel 固定告知/状态", () => {
  it("固定告知二段常驻，不出现 checkbox/第四块/另一个迁移入口", async () => {
    respondWith(summary("not_migrated"));
    renderPanel();
    await waitFor(() =>
      expect(screen.getByTestId("assistant-migration-headline").textContent).toBe(
        "助手数据尚未迁移。",
      ),
    );
    expect(screen.getByTestId("assistant-migration-region").textContent).toContain(
      ASSISTANT_MIGRATION_PREFACE,
    );
    expect(screen.getByTestId("assistant-migration-region").textContent).toContain(
      ASSISTANT_MIGRATION_BOUNDARY,
    );
    expect(screen.getByTestId("assistant-migration-title").textContent).toBe("助手数据迁移");
    const region = screen.getByTestId("assistant-migration-region");
    expect(within(region).queryByRole("checkbox")).toBeNull();
    expect(within(region).queryByRole("button", { name: "立即迁移" })).toBeNull();
    expect(within(region).queryByRole("button", { name: "稍后迁移" })).toBeNull();
    expect(screen.queryByTestId("assistant-migration-retry")).toBeNull();
    expect(apiState.get.mock.calls.every(([url]) => url === "/backup/db-migration/assistant")).toBe(
      true,
    );
  });

  it("没有旧助手源：空态固定句而不是未迁移/失败；has_legacy_data=false", async () => {
    respondWith(summary("not_migrated", {}, { has_legacy_data: false }));
    renderPanel();
    await waitFor(() =>
      expect(screen.getByTestId("assistant-migration-headline").textContent).toBe(
        "旧版本没有助手记录，本次未导入助手数据。",
      ),
    );
    expect(screen.getByTestId("assistant-migration-state").getAttribute("data-status")).toBe(
      "not_migrated",
    );
    expect(screen.queryByTestId("assistant-migration-retry")).toBeNull();
  });

  it("迁移中/成功/无旧数据/部分失败/失败/待补迁/重试成功：真实计数与固定句，互不误报", async () => {
    const cases: Array<[string, Record<string, unknown>, Record<string, unknown>, string, string]> = [
      ["in_progress", {}, {}, "正在迁移助手数据……", "in_progress"],
      [
        "succeeded",
        {},
        {},
        "助手数据迁移完成：3 段对话、4 条书级记忆、5 条书级决策、2 份画像。",
        "succeeded",
      ],
      ["no_legacy_data", {}, {}, "旧版本没有助手记录，本次未导入助手数据。", "no_legacy_data"],
      [
        "partial_failed",
        { unfinished_count: 2 },
        { retryable: true },
        "作品、模型配置、角色库已完成迁移；助手数据有 2 项未完成。已完成的内容可以使用；旧文件仍保留，重试不会重复导入。",
        "partial_failed",
      ],
      [
        "failed",
        { error_message: "磁盘空间不足。", unfinished_count: 1 },
        { retryable: true },
        "助手数据迁移失败：磁盘空间不足。作品、模型配置、角色库已可使用；旧文件没有删除。",
        "failed",
      ],
      [
        "pending_books",
        { pending_count: 2, unfinished_count: 3 },
        { retryable: true },
        "有 2 项暂时无法迁移（原因：对应书尚未迁入/源暂不可用）；旧文件保留。下次从本入口点击迁移时补迁。",
        "pending_books",
      ],
      [
        "succeeded",
        { retry_of_record_id: "r-prev", conversation_count: 1, memory_count: 2 },
        {},
        "助手数据已补齐。",
        "succeeded",
      ],
    ];
    for (const [state, latestOver, topOver, expected, expectedStatus] of cases) {
      apiState.get.mockReset();
      respondWith(summary(state, latestOver, topOver));
      const view = renderPanel();
      await waitFor(() =>
        expect(screen.getByTestId("assistant-migration-headline").textContent).toBe(expected),
      );
      expect(screen.getByTestId("assistant-migration-state").getAttribute("data-status")).toBe(
        expectedStatus,
      );
      // 成功/部分失败/失败结果同样能看到边界说明（在固定区，不随状态消失）。
      expect(screen.getByTestId("assistant-migration-boundary").textContent).toBe(
        ASSISTANT_MIGRATION_BOUNDARY,
      );
      if (state === "succeeded") {
        expect(screen.getByTestId("assistant-migration-region").textContent).toMatch(/段对话/);
      }
      expect(screen.queryByText("已发送")).toBeNull();
      view.unmount();
    }
  });
});

describe("AssistantMigrationPanel 未完成项/重试/记录/失败重读", () => {
  it("部分失败：查看未完成项展开明细；重试只调父级既有 start 回调（同结果块）", async () => {
    const items = [
      {
        kind: "conversation",
        source_id: "s1",
        reason: "缺少消息体",
        category: "unfinished",
      },
      {
        kind: "memory",
        source_id: "m1",
        reason: "对应书尚未迁入",
        category: "pending",
      },
    ];
    respondWith(
      summary(
        "partial_failed",
        { unfinished_count: 2, pending_count: 1, unfinished: items },
        { retryable: true },
      ),
    );
    const onRetry = vi.fn();
    renderPanel({ onRetry });
    await waitFor(() =>
      expect(screen.getByTestId("assistant-migration-unfinished-toggle").textContent).toContain(
        "查看未完成项",
      ),
    );
    expect(screen.queryByTestId("assistant-migration-unfinished-list")).toBeNull();
    fireEvent.click(screen.getByTestId("assistant-migration-unfinished-toggle"));
    // React 19 并发调度下展开状态可能在下一次提交才落 DOM；用 findBy 避免
    // 全套并行跑时被其它测试的调度节奏放大成偶发失败。
    expect((await screen.findByTestId("assistant-migration-unfinished-list")).textContent).toContain(
      "未完成 · conversation（s1）：缺少消息体",
    );
    expect(screen.getByTestId("assistant-migration-unfinished-list").textContent).toContain(
      "待补迁 · memory（m1）：对应书尚未迁入",
    );
    fireEvent.click(screen.getByTestId("assistant-migration-retry"));
    expect(onRetry).toHaveBeenCalledTimes(1);
  });

  it("永久迁移记录：每次尝试的时间/结果/真实计数/未完成项/失败原因", async () => {
    const old = record({
      id: "r-old",
      attempt_seq: 1,
      started_at: "2026-12-14T08:00:00",
      finished_at: "2026-12-14T08:00:05",
      status: "failed",
      conversation_count: 0,
      memory_count: 0,
      decision_count: 0,
      profile_count: 0,
      error_message: "源暂不可用",
      unfinished_count: 1,
      unfinished: [
        { kind: "source", source_id: "novel-v1.db", reason: "源暂不可用", category: "unfinished" },
      ],
      retryable: true,
    });
    const latest = record({
      id: "r-new",
      attempt_seq: 2,
      status: "succeeded",
      retry_of_record_id: "r-old",
      conversation_count: 8,
      memory_count: 6,
      decision_count: 7,
      profile_count: 9,
    });
    respondWith({
      ...summary("succeeded", {}, {}),
      total: 2,
      latest,
      records: [latest, old],
    });
    renderPanel();
    await waitFor(() =>
      expect(screen.getByTestId("assistant-migration-records").textContent).toContain("迁移记录"),
    );
    const records = screen.getByTestId("assistant-migration-records").textContent ?? "";
    expect(records).toContain("2026-12-15 10:20:00");
    expect(records).toContain("失败");
    expect(records).toContain("对话 8 · 书级记忆 6 · 书级决策 7 · 画像 9");
    expect(records).toContain("未完成 1 项");
    expect(records).toContain("原因：源暂不可用");
    expect(records).toContain("未完成 · source（novel-v1.db）：源暂不可用");
    expect(screen.getByTestId("assistant-migration-record-1").getAttribute("data-status")).toBe(
      "failed",
    );
    // 最新是重试后成功：只报“已补齐”，不谎报普通完成回执，但计数仍可核对。
    expect(screen.getByTestId("assistant-migration-headline").textContent).toBe("助手数据已补齐。");
    expect(screen.getByTestId("assistant-migration-counts").textContent).toContain(
      "8 段对话、6 条书级记忆、7 条书级决策、9 份画像",
    );
  });

  it("读取失败显示错误与重新读取，不当成无旧数据；重试成功后显示真实状态", async () => {
    apiState.get.mockRejectedValueOnce(new Error("网络挂了"));
    apiState.get.mockResolvedValueOnce({ code: 0, data: summary("not_migrated") });
    renderPanel();
    await waitFor(() =>
      expect(screen.getByTestId("assistant-migration-load-error").textContent).toContain(
        "助手迁移记录读取失败：网络挂了",
      ),
    );
    expect(screen.queryByTestId("assistant-migration-headline")).toBeNull();
    expect(screen.queryByText("旧版本没有助手记录，本次未导入助手数据。")).toBeNull();
    const callsBefore = apiState.get.mock.calls.length;
    fireEvent.click(screen.getByTestId("assistant-migration-reload"));
    await waitFor(() =>
      expect(screen.getByTestId("assistant-migration-headline").textContent).toBe(
        "助手数据尚未迁移。",
      ),
    );
    expect(apiState.get.mock.calls.length).toBeGreaterThan(callsBefore);
  });

  it("关闭后重新打开（刷新/重启/重新登录）重新读取最新记录，不依赖提醒抑制/已阅", async () => {
    let data = summary("partial_failed", { unfinished_count: 1 }, { retryable: true });
    apiState.get.mockImplementation(async () => ({ code: 0, data }));
    const view = renderPanel();
    await waitFor(() =>
      expect(screen.getByTestId("assistant-migration-state").getAttribute("data-status")).toBe(
        "partial_failed",
      ),
    );
    const callsFirst = apiState.get.mock.calls.length;
    view.rerender(<AssistantMigrationPanel open={false} />);
    data = summary("succeeded", { conversation_count: 1, memory_count: 1, decision_count: 1, profile_count: 1 });
    view.rerender(<AssistantMigrationPanel open />);
    await waitFor(() =>
      expect(screen.getByTestId("assistant-migration-headline").textContent).toBe(
        "助手数据迁移完成：1 段对话、1 条书级记忆、1 条书级决策、1 份画像。",
      ),
    );
    expect(apiState.get.mock.calls.length).toBeGreaterThan(callsFirst);
  });
});
