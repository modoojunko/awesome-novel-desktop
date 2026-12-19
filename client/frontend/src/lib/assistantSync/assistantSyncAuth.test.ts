/** c-agent-policy-approval frontend 3.1：档位归一化/命令/失败分类。 */
import { describe, expect, it } from "vitest";
import {
  AUTH_MAX_REQUIRED_COPY,
  AUTH_NEXT_RUN_NOTICE,
  AUTH_TIER_OPTIONS,
  authCommandIdFromRequestId,
  authReceiptPatch,
  buildAuthCommand,
  classifyAuthFailure,
  normalizePolicyTier,
} from "./assistantSyncAuth";
import type { CommandReceipt } from "./protocol";

describe("3.1 书级授权档位（两层）", () => {
  it("唯一选项是 confirm_each / allow_book；allow_all 读取归一为 allow_book", () => {
    expect(AUTH_TIER_OPTIONS.map((item) => item.value)).toEqual([
      "confirm_each",
      "allow_book",
    ]);
    expect(AUTH_TIER_OPTIONS.some((item) => item.value === ("allow_all" as never))).toBe(false);
    expect(normalizePolicyTier("allow_all")).toBe("allow_book");
    expect(normalizePolicyTier("allow_book")).toBe("allow_book");
    expect(normalizePolicyTier("confirm_each")).toBe("confirm_each");
    expect(normalizePolicyTier("weird")).toBeNull();
    expect(AUTH_TIER_OPTIONS.find((item) => item.value === "allow_book")?.tooltip).toContain("MAX");
  });

  it("auth 命令走书级 novel_id+tier；command id 稳定转换且每次 request 独立", () => {
    const command = buildAuthCommand("p1", "allow_book", authCommandIdFromRequestId("req-abc"));
    expect(command.command_type).toBe("auth");
    expect(command.command_id).toBe("auth_abc");
    expect(command.payload).toEqual({ novel_id: "p1", tier: "allow_book" });
    expect(authCommandIdFromRequestId("req-def")).not.toBe(command.command_id);
    expect(AUTH_NEXT_RUN_NOTICE).toContain("下一轮");
  });

  it("auth 收据解析真实 tier/previous_tier/outcome；非 auth 不收", () => {
    const receipt = {
      command_type: "auth",
      result: {
        outcome: "changed",
        applied: true,
        novel_id: "p1",
        tier: "allow_book",
        previous_tier: "confirm_each",
        allowed_tiers: ["confirm_each", "allow_book"],
      },
    } as unknown as CommandReceipt;
    expect(authReceiptPatch(receipt)).toMatchObject({
      novelId: "p1",
      tier: "allow_book",
      previousTier: "confirm_each",
      outcome: "changed",
      applied: true,
    });
    expect(authReceiptPatch({ ...receipt, command_type: "new" })).toBeNull();
    expect(
      authReceiptPatch({
        command_type: "auth",
        result: { novel_id: "p1", tier: "allow_all" },
      } as unknown as CommandReceipt)?.tier,
    ).toBe("allow_book");
  });

  it("MAX 不足/403/409/网络失败分类有明确提示，不标成功", () => {
    const max = classifyAuthFailure({
      message: AUTH_MAX_REQUIRED_COPY,
      code: "max_required",
      status: 409,
      details: { feature: "assistant-execute", tier_required: "max" },
    });
    expect(max.kind).toBe("max_required");
    expect(max.message).toBe(AUTH_MAX_REQUIRED_COPY);
    expect(classifyAuthFailure({ status: 403, message: "nope" }).kind).toBe(
      "max_required",
    );
    expect(classifyAuthFailure({ status: 403, message: "nope" }).message).toContain(
      "MAX",
    );
    expect(
      classifyAuthFailure({
        status: 409,
        message: "当前状态已变化",
        code: "queue_busy",
      }).kind,
    ).toBe("conflict");
    expect(classifyAuthFailure(new Error("Failed to fetch"))).toMatchObject({
      kind: "failed",
      code: null,
      retryable: true,
    });
    expect(classifyAuthFailure(new Error("Failed to fetch")).message).toContain(
      "授权档位切换失败",
    );
  });
});

import fixtureJson from "./__fixtures__/assistant_sync_contract.json";
import type { ThreadSnapshotResponse } from "./protocol";
import {
  applyAuthCommandReceipt,
  createSyncStateFromThreadSnapshot,
  syncReducer,
} from "./reducer";

function authState() {
  const snapshot = JSON.parse(JSON.stringify(fixtureJson.thread_snapshot)) as ThreadSnapshotResponse;
  return createSyncStateFromThreadSnapshot(snapshot);
}

describe("3.1 书级授权 grant 与回执/store", () => {
  it("auth 回执立即更新 books[tier].grants（不等 scope 事件），tier 用服务端值", () => {
    const state = authState();
    expect(state.books.n1!.grants.tier).toBe("confirm_each");
    const next = applyAuthCommandReceipt(state.books, {
      command_type: "auth",
      result: {
        outcome: "changed",
        applied: true,
        novel_id: "n1",
        tier: "allow_book",
        previous_tier: "confirm_each",
        allowed_tiers: ["confirm_each", "allow_book"],
      },
    } as unknown as CommandReceipt);
    expect(next.n1!.grants.tier).toBe("allow_book");
    expect(next.n1!.grants.raw_tier).toBe("allow_book");
    expect(next.n1!.grants.configured).toBe(true);
    expect(next.n1!.grants.legacy_mapped).toBe(false);
    // 别的书不受影响
    expect(next.n1).not.toBe(state.books.n1);
  });

  it("旧 allow_all snapshot/event 归一为 allow_book（legacy_mapped 可读），不提供第三档", () => {
    const snapshot = JSON.parse(JSON.stringify(fixtureJson.thread_snapshot)) as ThreadSnapshotResponse;
    (snapshot.snapshot!.grants as unknown as { tier: string; raw_tier: string }).tier = "allow_all";
    (snapshot.snapshot!.grants as unknown as { raw_tier: string }).raw_tier = "allow_all";
    const state = createSyncStateFromThreadSnapshot(snapshot);
    expect(state.books.n1!.grants.tier).toBe("allow_book");
    expect(state.books.n1!.grants.raw_tier).toBe("allow_all");
    expect(state.books.n1!.grants.legacy_mapped).toBe(true);

    const event = fixtureJson.scope_events.find((event) => event.type === "grants.changed")!;
    const patched = {
      ...JSON.parse(JSON.stringify(event)),
      scope_type: "book",
      scope_id: "n1",
      scope_seq: 3,
      payload: { ...(event.payload as Record<string, unknown>), tier: "allow_all" },
      cursor: { scope_type: "book", scope_id: "n1", scope_seq: 3 },
    };
    const after = syncReducer(state, { type: "scope_event", event: patched }).state;
    expect(after.books.n1!.grants.tier).toBe("allow_book");
    expect(after.books.n1!.grants.raw_tier).toBe("allow_all");
    expect(after.books.n1!.grants.legacy_mapped).toBe(true);
  });
});
