/** c-agent-client-sync 4.4：undo_effect 命令、域映射与冲突分类。 */
import { describe, expect, it } from "vitest";
import {
  buildUndoEffectCommand,
  classifyUndoEffectFailure,
  undoEffectCommandId,
  UNDO_EFFECT_CONFLICT_MESSAGE,
  UNDO_EFFECT_SUCCESS_MESSAGE,
  writeEffectEntityLabel,
  writeEffectRefreshDomain,
  writeEffectRefreshDomains,
} from "./assistantSyncEffect";

describe("4.4 undo_effect effect helpers", () => {
  it("按 effect_id + expected_version 构造幂等命令；不借撤销授权", () => {
    const cmd = buildUndoEffectCommand("eff-1", 7);
    expect(cmd.command_type).toBe("undo_effect");
    expect(cmd.command_id).toBe(undoEffectCommandId("eff-1", 7));
    expect(cmd.payload).toEqual({ effect_id: "eff-1", expected_version: 7 });
    expect(JSON.stringify(cmd)).not.toContain("grant");
    expect(buildUndoEffectCommand("eff-1", 7).command_id).toBe(cmd.command_id);
    expect(buildUndoEffectCommand("eff-1", 8).command_id).not.toBe(cmd.command_id);
    expect(buildUndoEffectCommand("eff-1", null).payload).toEqual({ effect_id: "eff-1" });
  });

  it("卷纲/章纲/设定/知识 effect 映射到读模型刷新域与中文标签", () => {
    expect(writeEffectRefreshDomain("volume")).toBe("volumes");
    expect(writeEffectRefreshDomain("chapter")).toBe("chapters");
    expect(writeEffectRefreshDomain("setting")).toBe("settings");
    expect(writeEffectRefreshDomain("kb_entry")).toBe("kb");
    expect(writeEffectRefreshDomain("unknown")).toBeNull();
    expect(writeEffectRefreshDomains([
      { entityType: "chapter" },
      { entityType: "setting" },
      { entityType: "setting" },
      { entityType: "unknown" },
    ])).toEqual(["chapters", "settings"]);
    expect(writeEffectEntityLabel("volume")).toBe("卷纲");
    expect(writeEffectEntityLabel("chapter")).toBe("章纲");
    expect(writeEffectEntityLabel("setting")).toBe("设定");
    expect(writeEffectEntityLabel("kb_entry")).toBe("知识条目");
    expect(writeEffectEntityLabel("unknown")).toBe("unknown");
    expect(UNDO_EFFECT_SUCCESS_MESSAGE).toContain("字段已恢复为更新前的值");
  });

  it("版本/值冲突给出固定不覆盖文案；已撤销/不可撤销/404/网络另有分类", () => {
    const conflict = classifyUndoEffectFailure({
      code: "effect_version_conflict",
      status: 409,
      details: { reason: "value_mismatch" },
    });
    expect(conflict).toMatchObject({ kind: "conflict", conflict: true });
    expect(conflict.message).toBe(UNDO_EFFECT_CONFLICT_MESSAGE);
    expect(classifyUndoEffectFailure({ code: "effect_already_undone" }).kind).toBe("already_undone");
    expect(classifyUndoEffectFailure({ code: "effect_not_undoable" }).kind).toBe("not_undoable");
    expect(classifyUndoEffectFailure({ code: "effect_not_found" }).kind).toBe("not_found");
    expect(classifyUndoEffectFailure(new Error("断网")).kind).toBe("failed");
  });
});

import { beforeEach } from "vitest";
import {
  loadPersistedWriteEffects,
  savePersistedWriteEffects,
  writeEffectsStorageKey,
} from "./assistantSyncEffectStorage";
import type { WriteEffectState } from "./reducer";

function effect(partial: Partial<WriteEffectState> = {}): WriteEffectState {
  return {
    id: "eff-persist", novelId: "p1", sessionId: "s1", runId: "r1", toolCallId: "c1",
    entityType: "volume", entityId: "vol-1", fieldPath: "title",
    before: "a", after: "b", versionBefore: 1, versionAfter: 2,
    undoable: true, receiptMessageId: "m1", createdAt: "2026-12-16T00:00:00",
    undoneAt: null, undoReceiptMessageId: null,
    ...partial,
  };
}

describe("4.4 effect identity browser cache（页面卸载后可恢复撤销入口）", () => {
  beforeEach(() => window.localStorage.clear());

  it("仅持久化当前书 undoable 且未撤销的 effect，重新加载可取回 identity/version/receipt", () => {
    const states = [
      effect(),
      effect({ id: "eff-no-undo", undoable: false }),
      effect({ id: "eff-undone", undoneAt: "2026-12-16T01:00:00" }),
      effect({ id: "eff-other-book", novelId: "p2" }),
    ];
    savePersistedWriteEffects("p1", states);
    const raw = JSON.parse(window.localStorage.getItem(writeEffectsStorageKey("p1"))!);
    expect(raw.map((item: WriteEffectState) => item.id)).toEqual(["eff-persist"]);
    expect(loadPersistedWriteEffects("p1")[0]).toMatchObject({
      id: "eff-persist", versionAfter: 2,
      receiptMessageId: "m1", entityType: "volume",
    });
    expect(loadPersistedWriteEffects("p2")).toEqual([]);
  });
});
