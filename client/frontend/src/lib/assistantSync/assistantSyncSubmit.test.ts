/** c-agent-client-sync 3.6：submit 收据精确并发文案 / 失败分类纯函数测试。 */
import { describe, expect, it } from "vitest";
import {
  SUBMIT_CONCURRENCY_BOOK_COPY,
  SUBMIT_CONCURRENCY_GENERIC_COPY,
  SUBMIT_HELD_COPY,
  SUBMIT_PAUSED_COPY,
  SUBMIT_QUEUED_COPY,
  SUBMIT_THREAD_BUSY_COPY,
  blockedSubmitFailure,
  classifySubmitFailure,
  isAcceptedSubmitReceipt,
  submitNoticeFromReceipt,
  submitQueueFullCopy,
  submitReceiptView,
} from "./assistantSyncSubmit";

describe("3.6 submit 收据接受/排队/暂停继承文案", () => {
  it("queued + wait_scope=user：用真实 limit_value 渲染 spec 固定句", () => {
    const view = submitReceiptView({
      ok: true,
      command_type: "submit_input",
      request_id: "req-1",
      inbox_id: "inbox-1",
      status: "queued",
      status_reason: "concurrency_wait",
      outcome: "accepted",
      applied: true,
      result: {
        request_id: "req-1",
        inbox_id: "inbox-1",
        status: "queued",
        wait_reason: "concurrency_wait",
        wait_scope: "user",
        limit_value: 3,
        user_limit: 3,
        active_user_runs: 3,
        book_limit: 1,
        active_book_runs: 0,
        queue_limit: 10,
      },
    });
    expect(view.waitScope).toBe("user");
    expect(view.limitValue).toBe(3);
    expect(view.userLimit).toBe(3);
    expect(view.queueLimit).toBe(10);
    expect(isAcceptedSubmitReceipt(view, "req-1")).toBe(true);
    const notice = submitNoticeFromReceipt(view)!;
    expect(notice.status).toBe("waiting_concurrency_user");
    expect(notice.text).toBe(
      "当前已有 3 个助手任务在运行，这条已排队，有空位后自动开始。",
    );
    expect(notice.limitValue).toBe(3);
    expect(notice.activeUserRuns).toBe(3);
  });

  it("queued + wait_scope=book：固定书并发句（无数字）；两者同时满按后端 user 优先", () => {
    const bookView = submitReceiptView({
      result: {
        request_id: "req-2",
        status: "queued",
        wait_reason: "concurrency_wait",
        wait_scope: "book",
        limit_value: 1,
        active_book_runs: 1,
      },
      outcome: "accepted",
    });
    expect(submitNoticeFromReceipt(bookView)!.text).toBe(SUBMIT_CONCURRENCY_BOOK_COPY);
    const userView = submitReceiptView({
      result: {
        request_id: "req-3",
        status: "queued",
        wait_reason: "concurrency_wait",
        wait_scope: "user",
        limit_value: 2,
        user_limit: 2,
        active_user_runs: 2,
        book_active_runs: 1,
      },
      outcome: "accepted",
    });
    expect(submitNoticeFromReceipt(userView)!.text).toContain("当前已有 2 个助手任务在运行");
    // wait_scope 缺失时只用不含猜测的通用固定句，不猜 user/book。
    const generic = submitReceiptView({
      result: {
        status: "queued",
        wait_reason: "concurrency_wait",
        active_user_runs: 2,
        active_book_runs: 1,
      },
      outcome: "accepted",
    });
    expect(submitNoticeFromReceipt(generic)!.text).toBe(SUBMIT_CONCURRENCY_GENERIC_COPY);
  });

  it("thread_busy / 普通 queued / paused / held 各自继承固定文案；paused/held 不伪造 scope", () => {
    const make = (result: Record<string, unknown>) =>
      submitReceiptView({ result: { request_id: "r", status: "queued", ...result }, outcome: "accepted" });
    expect(submitNoticeFromReceipt(make({ wait_reason: "thread_busy" }))!.text).toBe(
      SUBMIT_THREAD_BUSY_COPY,
    );
    expect(submitNoticeFromReceipt(make({}))!.text).toBe(SUBMIT_QUEUED_COPY);
    const paused = make({ status: "paused", status_reason: "user_stop" });
    expect(paused.waitScope).toBeNull();
    expect(submitNoticeFromReceipt(paused)!.text).toBe(SUBMIT_PAUSED_COPY);
    const held = make({ status: "held_after_restart", status_reason: "app_restart" });
    expect(held.waitScope).toBeNull();
    expect(submitNoticeFromReceipt(held)!.text).toBe(SUBMIT_HELD_COPY);
    const heldLogout = make({ status: "held_after_logout" });
    expect(submitNoticeFromReceipt(heldLogout)!.text).toBe(SUBMIT_HELD_COPY);
  });

  it("接受收据识别：requestId 不匹配/纯 {ok:true} 不误认；request_already_accepted 仍算接受", () => {
    expect(
      isAcceptedSubmitReceipt(submitReceiptView({ ok: true }), "req-x"),
    ).toBe(false);
    expect(
      isAcceptedSubmitReceipt(
        submitReceiptView({ result: { request_id: "other", outcome: "accepted", status: "queued" } }),
        "req-x",
      ),
    ).toBe(false);
    expect(
      isAcceptedSubmitReceipt(
        submitReceiptView({
          request_id: "req-x",
          result: { request_id: "req-x", outcome: "request_already_accepted", status: "queued", inbox_id: "i1" },
        }),
        "req-x",
      ),
    ).toBe(true);
    expect(submitNoticeFromReceipt(submitReceiptView({ ok: true }))).toBeNull();
  });

  it("接受收据映射字段：result 优先于顶层，requestId/inboxId/runId/messageId 原样保留", () => {
    const view = submitReceiptView({
      ok: true,
      request_id: "req-top",
      inbox_id: "inbox-top",
      run_id: "run-top",
      message_id: "msg-top",
      result: {
        request_id: "req-1",
        inbox_id: "inbox-1",
        run_id: "run-1",
        message_id: "msg-1",
      },
    });
    expect(view).toMatchObject({
      requestId: "req-1",
      inboxId: "inbox-1",
      runId: "run-1",
      messageId: "msg-1",
    });
    // 尚未起 run / 尚无消息的早期接受收据：不把缺字段猜成别的 id。
    const early = submitReceiptView({
      ok: true,
      request_id: "req-2",
      inbox_id: "inbox-2",
      result: { request_id: "req-2", inbox_id: "inbox-2" },
    });
    expect(early.runId).toBeNull();
    expect(early.messageId).toBeNull();
    expect(early.inboxId).toBe("inbox-2");
  });
});

describe("3.6 submit 错误分类（保留可读 copy + 重试语义）", () => {
  it("queue_full：用 details.queue_limit 生成规范固定句；无字段时保留服务端真实 message，不伪造上限", () => {
    const withLimit = classifySubmitFailure({
      message: "任意服务端文本",
      code: "queue_full",
      status: 409,
      details: { queue_limit: 10, queue_depth: 10 },
    });
    expect(withLimit.kind).toBe("queue_full");
    expect(withLimit.code).toBe("queue_full");
    expect(withLimit.queueLimit).toBe(10);
    expect(withLimit.retryable).toBe(false);
    expect(withLimit.message).toBe(
      "这个对话的待处理消息已满（上限 10 条）。请等前面的消息处理完，或先移除一条，再发送。",
    );
    expect(submitQueueFullCopy(3)).toContain("上限 3 条");
    const fallback = classifySubmitFailure(
      Object.assign(new Error("这个对话的待处理消息已满（上限 10 条）。请等前面的消息处理完，或先移除一条，再发送。"), {
        code: "queue_full",
        status: 409,
      }),
    );
    expect(fallback.message).toContain("上限 10 条");
    expect(fallback.queueLimit).toBeNull();
  });

  it("blocked / rejected / failed / cancelled 可区分；client 只读/未就绪有专门 kind", () => {
    const fence = classifySubmitFailure(
      Object.assign(new Error("当前有维护操作正在进行，暂不能提交或启动助手任务。"), {
        code: "maintenance_fence_active",
        status: 409,
        retryable: true,
      }),
    );
    expect(fence.kind).toBe("blocked");
    expect(fence.retryable).toBe(true);
    expect(fence.message).toContain("维护操作");

    const rejected = classifySubmitFailure(
      Object.assign(new Error("命令 payload 缺少字段"), {
        code: "invalid_command_payload",
        status: 422,
        retryable: false,
      }),
    );
    expect(rejected.kind).toBe("rejected");
    expect(rejected.retryable).toBe(false);

    const failed = classifySubmitFailure(new Error("网络连接失败，请重试"));
    expect(failed.kind).toBe("failed");
    expect(failed.retryable).toBe(true);
    expect(failed.message).toBe("网络连接失败，请重试");

    const aborted = new Error("aborted");
    aborted.name = "AbortError";
    const cancelled = classifySubmitFailure(aborted);
    expect(cancelled.kind).toBe("cancelled");
    expect(cancelled.retryable).toBe(true);

    const ro = blockedSubmitFailure("read_only_session", "当前会话为只读历史，不能发送消息。");
    expect(ro).toMatchObject({ kind: "blocked", code: "read_only_session", retryable: false });
  });
});
