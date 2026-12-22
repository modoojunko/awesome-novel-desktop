/**
 * c-agent-client-sync 4.3 集中冲突矩阵（前端 store/adapter 契约）。
 *
 * 覆盖可执行的前端行：
 *  - 审批待批准被 policy/runtime 标 superseded：旧卡只读、新 pending 卡追加，
 *    旧→新关系只读服务端字段；superseded 不产生 effect。
 *  - 硬地板：human_only 的 pending 审批卡仍由作者人工确认（无自动执行/自动效果）。
 *  - 自动写 effect：仅 undoable/当前可达时给撤销；版本冲突显示不覆盖文案。
 * 显式产物卡采纳的 target-version 冲突：后端 adopt_artifact 仍是 deferred，
 * v2 产物卡只读（见 Aui2DockSyncV2 "产物采纳命令暂未开放" 测试），本文件不伪造
 * 该行通过；它是明确残余，需后端命令真实实现后再补。
 */
import { describe, expect, it } from "vitest";
import fixtureJson from "../lib/assistantSync/__fixtures__/assistant_sync_contract.json";
import type {
  CommandReceipt,
  SessionEventEnvelope,
  ThreadSnapshotResponse,
} from "../lib/assistantSync/protocol";
import {
  createSyncStateFromThreadSnapshot,
  syncReducer,
  type AssistantSyncState,
} from "../lib/assistantSync/reducer";
import { buildChatSessionView } from "../lib/assistantSync/chatAdapter";
import {
  classifyUndoEffectFailure,
  UNDO_EFFECT_CONFLICT_MESSAGE,
} from "../lib/assistantSync/assistantSyncEffect";

const fixture = fixtureJson as unknown as { thread_snapshot: ThreadSnapshotResponse };
const clone = <T,>(value: T): T => JSON.parse(JSON.stringify(value)) as T;

function baseState(): AssistantSyncState {
  return createSyncStateFromThreadSnapshot(clone(fixture.thread_snapshot));
}

function gateCards(state: AssistantSyncState) {
  return buildChatSessionView(state, "s-current", {
    projectId: "n1",
    allowApprovalActions: true,
  }).messages.flatMap((message) =>
    (message.cards ?? [])
      .filter((card) => card.code === "gate")
      .map((card) => card.data as Record<string, unknown>),
  );
}

function effectEvent(seq: number, payload: Record<string, unknown>): SessionEventEnvelope {
  return {
    kind: "session_event",
    session_id: "s-current",
    session_seq: seq,
    scope_type: null,
    scope_id: null,
    scope_seq: null,
    thread_key: null,
    global_id: 9000 + seq,
    run_id: "run-1",
    type: "write.effect",
    payload,
    created_at: "2026-12-16T00:00:00",
    durable: true,
    cursor: { session_id: "s-current", session_seq: seq },
  };
}

describe("4.3 冲突矩阵 · 审批 superseded 不按普通覆盖", () => {
  it("旧卡 superseded、只读且指向新卡；新卡 pending 并保留由上一张更新而来关系；不产生 effect", () => {
    const state = baseState();
    const beforeEffects = state.writeEffects;
    const cards = gateCards(state);
    const oldCard = cards.find((card) => card.approvalId === "ap-old")!;
    const newCard = cards.find(
      (card) => card.approvalId === "ap-new" && card.status === "pending",
    )!;
    expect(oldCard).toMatchObject({
      approvalId: "ap-old",
      status: "superseded",
      actionable: false,
      readOnly: true,
      supersededByApprovalId: "ap-new",
    });
    expect(newCard).toMatchObject({
      approvalId: "ap-new",
      status: "pending",
      actionable: true,
      readOnly: false,
      supersedesApprovalId: "ap-old",
    });
    expect(newCard.statusLabel).toBe("等待你确认");
    expect(cards.find((card) => card.approvalId === "ap-old")!.statusLabel).toBe(
      "已失效 · 需重新确认",
    );
    // approval superseded 事件/normalizer 只改 approvals，不会造一条写 effect。
    const after = syncReducer(state, {
      type: "session_event",
      event: {
        ...effectEvent(8, {}),
        type: "approval.superseded",
        payload: {
          approval_id: "ap-new",
          status: "superseded",
          action: "superseded",
          origin: "runtime",
          run_id: "run-1",
          superseded_by_approval_id: "ap-newer",
          superseded_at: "2026-12-15T10:01:00",
        },
      },
    }).state;
    expect(after.approvals["ap-new"]!.status).toBe("superseded");
    expect(after.writeEffects).toBe(beforeEffects);
    expect(after.writeEffects).toEqual({});
  });

  it("六态授权卡状态矩阵：仅 pending 可操作，approved/denied/expired/cancelled/superseded 均只读且文案互不混淆", () => {
    const base = baseState();
    const pendingCard = gateCards(base).find((card) => card.approvalId === "ap-new")!;
    expect(pendingCard).toMatchObject({
      status: "pending",
      statusLabel: "等待你确认",
      actionable: true,
      readOnly: false,
    });

    const cases = [
      ["approved", "approval.decided", "已允许"],
      ["denied", "approval.decided", "已拒绝 · 这一步没有执行"],
      ["expired", "approval.expired", "已过期 · 这一步没有执行"],
      ["cancelled", "approval.cancelled", "已取消 · 这一步没有执行"],
      ["superseded", "approval.superseded", "已失效 · 需重新确认"],
    ] as const;
    for (const [status, type, label] of cases) {
      const event: SessionEventEnvelope = {
        kind: "session_event",
        session_id: "s-current",
        session_seq: 8,
        scope_type: null,
        scope_id: null,
        scope_seq: null,
        thread_key: null,
        global_id: 9100,
        run_id: "run-1",
        type,
        payload: {
          approval_id: "ap-new",
          status,
          action: status,
          origin: "runtime",
          run_id: "run-1",
          ...(status === "superseded"
            ? { superseded_by_approval_id: "ap-newer", superseded_at: "2026-12-16T00:00:00" }
            : {}),
        },
        created_at: "2026-12-16T00:00:00",
        durable: true,
        cursor: { session_id: "s-current", session_seq: 8 },
      };
      const after = syncReducer(base, { type: "session_event", event }).state;
      expect(after.approvals["ap-new"]!.status).toBe(status);
      expect(after.approvals["ap-new"]!.actionable).toBe(false);
      const card = gateCards(after).find((item) => item.approvalId === "ap-new")!;
      expect(card).toMatchObject({
        status,
        statusLabel: label,
        actionable: false,
        readOnly: true,
      });
    }
  });

  it("硬地板（human_only）pending 授权仍保留人工允许/拒绝入口，不被 superseded 或自动执行折叠", () => {
    const base = baseState();
    const state: AssistantSyncState = {
      ...base,
      approvals: {
        ...base.approvals,
        "ap-new": { ...base.approvals["ap-new"]!, human_only: true },
      },
    };
    const cards = gateCards(state);
    const hard = cards.find((card) => card.approvalId === "ap-new")!;
    expect(hard).toMatchObject({
      status: "pending",
      humanOnly: true,
      actionable: true,
      readOnly: false,
    });
    expect(hard.statusLabel).toBe("等待你确认");
    // 硬地板 pending 只通过审批回执变化；绝不因“自动直写”自动产生旧卡。
    expect(cards.some((card) => card.approvalId === "ap-old" && card.status === "pending")).toBe(false);
  });
});

describe("4.3 冲突矩阵 · 自动直写 effect/undo", () => {
  it("write.effect 的 undoable 决定撤销入口；版本/值变化冲突不覆盖并给固定文案", () => {
    const before = baseState();
    const state = syncReducer(before, {
      type: "session_event",
      event: effectEvent(8, {
        effect_id: "matrix-eff-1", entity_type: "volume", entity_id: "vol-1",
        field_path: "title", before: "旧卷名", after: "新卷名",
        version_before: 2, version_after: 3, undoable: true,
        receipt_message_id: "matrix-receipt",
      }),
    }).state;
    const view = buildChatSessionView(state, "s-current", {
      cardsReadOnly: true,
      allowEffectActions: true,
    });
    const card = view.messages
      .flatMap((message) => message.cards ?? [])
      .find((item) => item.code === "write_effect");
    expect(card).toBeTruthy();
    expect((card!.data as Record<string, unknown>).canUndo).toBe(true);
    expect((card!.data as Record<string, unknown>).undoable).toBe(true);

    const nonUndoable = syncReducer(state, {
      type: "session_event",
      event: effectEvent(9, {
        effect_id: "matrix-eff-2", entity_type: "volume", entity_id: "vol-1",
        field_path: "summary", undoable: false,
      }),
    }).state;
    const nview = buildChatSessionView(nonUndoable, "s-current", {
      cardsReadOnly: true,
      allowEffectActions: true,
    });
    const ncard = nview.messages
      .flatMap((message) => message.cards ?? [])
      .find((item) => (item.data as { effectId?: string }).effectId === "matrix-eff-2");
    expect((ncard!.data as { canUndo?: boolean }).canUndo).toBe(false);

    const conflict = classifyUndoEffectFailure({
      code: "effect_version_conflict",
      status: 409,
      details: { reason: "value_mismatch" },
    });
    expect(conflict.kind).toBe("conflict");
    expect(conflict.conflict).toBe(true);
    expect(conflict.message).toBe(UNDO_EFFECT_CONFLICT_MESSAGE);
  });
});
