/** c-agent-client-sync 3.7：历史会话与线程结构命令固定文案帮助函数。 */
import { describe, expect, it } from "vitest";
import {
  buildClearArchivedSessionCommand,
  buildContinueSessionCommand,
  classifyStructureCommandFailure,
  clearArchivedSessionCommandId,
  clearArchivedSuccessNotice,
  compactSuccessNotice,
  continueSessionCommandId,
  continueSessionSuccessNotice,
  newSessionQueueCopy,
  newSessionSuccessNotice,
  normalizeHistorySummary,
  historySessionTitle,
  historySessionTimeLabel,
  historySessionStatusLabel,
  COMPACT_EMPTY_COPY,
  COMPACT_FAILED_COPY,
  COMPACT_IDLE_COPY,
  CONTINUE_SESSION_CHANGED_COPY,
  CONTINUE_SESSION_IDLE_COPY,
  CONTINUE_SESSION_SUCCESS_COPY,
  NEW_SESSION_ACTIVE_COPY,
  NEW_SESSION_SUCCESS_COPY,
  CLEAR_ARCHIVED_SUCCESS_COPY,
} from "./assistantSyncHistory";

describe("3.7 结构命令成功回执固定文案", () => {
  it("new / continue / clear 成功；/new 回执指向历史会话", () => {
    expect(
      newSessionSuccessNotice({ result: { outcome: "created", session_id: "s-new" } }),
    ).toEqual({ status: "new_session", text: NEW_SESSION_SUCCESS_COPY });
    expect(NEW_SESSION_SUCCESS_COPY).toContain("历史会话");
    expect(
      continueSessionSuccessNotice({ result: { outcome: "switched", current_session_id: "s-old" } })!
        .text,
    ).toBe(CONTINUE_SESSION_SUCCESS_COPY);
    expect(
      continueSessionSuccessNotice({ result: { outcome: "already_current" } })!.text,
    ).toBe(CONTINUE_SESSION_SUCCESS_COPY);
    expect(
      clearArchivedSuccessNotice({ result: { outcome: "cleared", session_id: "s-old" } })!.text,
    ).toBe(CLEAR_ARCHIVED_SUCCESS_COPY);
    expect(newSessionSuccessNotice({ result: { outcome: "conflict" } })).toBeNull();
  });

  it("compact 成功用 before/after 真实 token 文案；no_content 固定句", () => {
    expect(
      compactSuccessNotice({
        result: {
          outcome: "compacted",
          before: { estimated_tokens: 1200 },
          after: { estimated_tokens: 450 },
        },
      })!.text,
    ).toBe("已压缩当前对话：约 1200 → 450 tokens。原始消息仍保留。");
    expect(compactSuccessNotice({ result: { outcome: "no_content" } })!.text).toBe(
      COMPACT_EMPTY_COPY,
    );
    expect(compactSuccessNotice({ result: { outcome: "compacted" } })!.text).toContain(
      "原始消息仍保留。",
    );
  });
});

describe("3.7 结构命令失败文案与出口状态", () => {
  it("new 活跃/队列拒绝固定文案；队列数取 details.pending_count", () => {
    const active = classifyStructureCommandFailure("new", {
      code: "active_run",
      status: 409,
      message: "backend says something else",
    });
    expect(active.code).toBe("active_run");
    expect(active.message).toBe(NEW_SESSION_ACTIVE_COPY);
    const queue = classifyStructureCommandFailure("new", {
      code: "queue_not_empty",
      details: { pending_count: 3 },
      status: 409,
    });
    expect(queue.code).toBe("queue_not_empty");
    expect(queue.message).toBe(
      "还有 3 条待处理消息，不能新建对话。请先处理或移除它们。",
    );
    expect(queue.message).toBe(newSessionQueueCopy(3));
  });

  it("compact 空闲拒绝与失败/继续空闲与陈旧指针文案可区分", () => {
    expect(
      classifyStructureCommandFailure("compact", {
        code: "thread_not_idle",
        message: "server",
      }).message,
    ).toBe(COMPACT_IDLE_COPY);
    const failed = classifyStructureCommandFailure("compact", new Error("boom"));
    expect(failed.message).toBe(COMPACT_FAILED_COPY);
    expect(failed.retryable).toBe(true);
    expect(
      classifyStructureCommandFailure("continue_session", {
        code: "thread_not_idle",
        details: { active_run_id: "r1", pending_count: 2 },
      }).message,
    ).toBe(CONTINUE_SESSION_IDLE_COPY);
    const stale = classifyStructureCommandFailure("continue_session", {
      code: "current_session_changed",
    });
    expect(stale.code).toBe("current_session_changed");
    expect(stale.message).toBe(CONTINUE_SESSION_CHANGED_COPY);
    expect(stale.retryable).toBe(false);
  });
});

describe("3.7 history 摘要与稳定 command id", () => {
  it("缺 title 用日期；时间用 updated_at 优先；当前标记由 thread current 归一化", () => {
    const summary = normalizeHistorySummary(
      {
        session_id: "s-old",
        title: "旧对话",
        created_at: "2026-12-14T08:00:00",
        updated_at: "2026-12-14T09:30:00",
        archived_at: "2026-12-14T10:00:00",
        is_current: true,
      },
      "s-current",
    );
    expect(summary.id).toBe("s-old");
    expect(summary.is_current).toBe(false);
    expect(historySessionTitle(summary)).toBe("旧对话");
    expect(historySessionTimeLabel(summary)).toBe("2026-12-14 09:30");
    expect(historySessionStatusLabel(summary)).toBe("已归档");
    const noTitle = normalizeHistorySummary({ id: "s2", created_at: "2026-12-13T08:00:00" }, "s2");
    expect(historySessionTitle(noTitle)).toBe("2026-12-13");
    expect(historySessionStatusLabel(noTitle)).toBe("当前");
  });

  it("continue command 陈旧指针变则换 id；clear command 幂等稳定；payload 契约", () => {
    const a = buildContinueSessionCommand("p1", "vol", "s-old", "s-current");
    const same = buildContinueSessionCommand("p1", "vol", "s-old", "s-current");
    const moved = buildContinueSessionCommand("p1", "vol", "s-old", "s-new");
    expect(a.command_id).toBe(same.command_id);
    expect(a.command_id).not.toBe(moved.command_id);
    expect(a.command_type).toBe("continue_session");
    expect(a.payload).toEqual({
      session_id: "s-old",
      expected_current_session_id: "s-current",
    });
    const clear = buildClearArchivedSessionCommand("s-old");
    expect(clear.command_type).toBe("clear_archived_session");
    expect(clear.payload).toEqual({ session_id: "s-old" });
    expect(clear.command_id).toBe(clearArchivedSessionCommandId("s-old"));
    expect(continueSessionCommandId("p1", "vol", "s-old", "s-current")).toMatch(/^cs_/);
  });
});
