// 卡面事件翻译契约 round-trip（c-agent-card-protocol-unify）。
// fixture 与后端 pytest 读同一份真实会话样本（client/backend/tests/fixtures/
// assistant_gate_session.jsonl，真机 2026-12-12 脱敏）——后端改落库形状不同步
// fixture → 后端测试红；改 fixture 不同步本映射 → 此处红。双侧无静默路径。
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import {
  gateCardData,
  mapLiveCardEvent,
  mapReplayMessage,
  type ReplayMsg,
} from "@/components/novel/chat/protocol";

const FIXTURE = join(
  __dirname,
  "..",
  "..",
  "..",
  "backend",
  "tests",
  "fixtures",
  "assistant_gate_session.jsonl",
);

/** fixture 是会话文件的存储形状（snake_case card_kind）；mapper 吃 GET
 * /assistant/session 的 API 形状（camelCase cardKind——router.py 序列化器逐键
 * 同构）。此处按该序列化器如实转一道，钉「存储 ↔ API」这跳也不许漂移。 */
type StorageRow = Record<string, unknown>;
type Row = Record<string, unknown> & ReplayMsg;

const rows: Row[] = (readFileSync(FIXTURE, "utf-8")
  .split("\n")
  .filter((l) => l.trim())
  .map((l) => JSON.parse(l) as StorageRow) as (StorageRow & { type?: string })[])
  .filter((m) => m.type === "msg")
  .map((m) => ({
    id: String(m.id ?? ""),
    seq: m.seq,
    role: String(m.role ?? ""),
    page: String(m.page ?? ""),
    content: String(m.content ?? ""),
    cardKind: String(m.card_kind ?? ""),
    status: String(m.status ?? ""),
    payload: (m.payload ?? {}) as Record<string, unknown>,
    createdAt: String(m.created_at ?? ""),
  })) as Row[];

const projectId = "p-test";

/** 回放 ctx：内存账本（hasAdoptedTarget/registerTarget/markAdopted） */
function replayCtx() {
  const targets = new Map<string, string>();
  const adopted = new Set<string>();
  return {
    projectId,
    hasAdoptedTarget: (key: string) =>
      [...targets.entries()].some(([mid, k]) => k === key && adopted.has(mid)),
    registerTarget: (id: string, key: string) => targets.set(id, key),
    markAdopted: (id: string) => adopted.add(id),
    /** 测试钩子：看账本 */
    targets,
    adopted,
  };
}

/** live ctx 同构（targets/adopted 双账本——与 dock 双 ref 结构一致） */
function liveCtx() {
  const targets = new Map<string, string>();
  const adopted = new Set<string>();
  return {
    projectId,
    assistantId: "asst-1",
    hasAdoptedTarget: (key: string) =>
      [...targets.entries()].some(([mid, k]) => k === key && adopted.has(mid)),
    registerTarget: (id: string, key: string) => targets.set(id, key),
    /** 采纳回执登记（approve/adopt 链不在 mapper 范围——测试直接登记） */
    markAdopted: (id: string) => adopted.add(id),
  };
}

describe("fixture 回放 round-trip（三形状 gate＋产物卡＋计划行）", () => {
  it("canonical 授权卡行（event+cardKind=gate+authorization_card）渲染已失效授权卡", () => {
    const row = rows.find(
      (m) =>
        m.role === "event" &&
        m.cardKind === "gate" &&
        (m.payload as Record<string, unknown>).authorization_card,
    );
    expect(row).toBeTruthy();
    const entries = mapReplayMessage(row!, replayCtx());
    expect(entries).not.toBeNull();
    expect(entries).toHaveLength(1);
    const card = entries![0].cards![0];
    expect(card.code).toBe("gate");
    const data = card.data as ReturnType<typeof gateCardData> & { expired?: boolean };
    expect(data.expired).toBe(true);
    expect(data.gateId).toBe(
      String(
        ((row!.payload as Record<string, unknown>).authorization_card as Record<string, unknown>).gateId,
      ),
    );
    expect(data.projectId).toBe(projectId);
    expect(data.humanOnly).toBe(false); // fixture 样本 add_chapter 非 human_only
  });

  it("legacy 审计行（event+pending_gate 无 cardKind）同样渲染已失效授权卡", () => {
    const row = rows.find(
      (m) => m.role === "event" && (m.payload as Record<string, unknown>).pending_gate,
    );
    expect(row).toBeTruthy();
    const entries = mapReplayMessage(row!, replayCtx());
    expect(entries).toHaveLength(1);
    const data = entries![0].cards![0].data as { expired?: boolean; gateId?: string };
    expect(data.expired).toBe(true);
    expect(data.gateId).toBe(
      String(
        ((row!.payload as Record<string, unknown>).pending_gate as Record<string, unknown>).gate_id,
      ),
    );
  });

  it("tool 行与 assistant 正文行归 null（过程/正文翻译留在 dock 回放循环）", () => {
    const toolRow = rows.find((m) => m.role === "tool");
    expect(toolRow).toBeTruthy();
    expect(mapReplayMessage(toolRow!, replayCtx())).toBeNull();
    const contentRow = rows.find(
      (m) => m.role === "assistant" && m.content && !m.cardKind,
    );
    expect(contentRow).toBeTruthy();
    expect(mapReplayMessage(contentRow!, replayCtx())).toBeNull();
  });

  it("live 与 replay 的授权卡经同一构造器：除 expired 外形状全等（对账去重锚）", () => {
    const canonical = rows.find(
      (m) => m.role === "event" && m.cardKind === "gate",
    )!;
    const auth = (canonical.payload as Record<string, unknown>).authorization_card as Record<
      string,
      unknown
    >;
    const live = mapLiveCardEvent(
      {
        type: "permission_required",
        gateId: String(auth.gateId),
        preview: auth.preview,
        humanOnly: false,
      },
      liveCtx(),
    );
    expect(live).not.toBeNull();
    expect(live!.gateWaiting).toBe(true);
    const liveData = live!.entries[0].cards![0].data as Record<string, unknown>;
    const replayData = mapReplayMessage(canonical, replayCtx())![0].cards![0].data as Record<
      string,
      unknown
    >;
    expect(liveData.gateId).toBe(replayData.gateId);
    expect(liveData.preview).toEqual(replayData.preview);
    expect(liveData.humanOnly).toBe(replayData.humanOnly);
    expect(liveData.expired).toBeUndefined();
    expect(replayData.expired).toBe(true);
  });
});

describe("live 卡面事件（mapLiveCardEvent）", () => {
  it("permission_required：条目 id=gateId＋gateWaiting=true", () => {
    const r = mapLiveCardEvent(
      { type: "permission_required", gateId: "g-1", preview: { tool: "add_chapter" }, humanOnly: false },
      liveCtx(),
    );
    expect(r!.entries[0].id).toBe("g-1");
    expect(r!.entries[0].cards![0].code).toBe("gate");
    expect(r!.gateWaiting).toBe(true);
  });

  it("系统 gate（无 gateId 带 message）出 sys_action 卡，不兜授权卡", () => {
    const r = mapLiveCardEvent(
      { type: "gate", message: "钥匙还没配。", action: "config_model" },
      liveCtx(),
    )!;
    expect(r.entries[0].content).toBe("钥匙还没配。");
    expect(r.entries[0].cards![0].code).toBe("sys_action");
    expect(r.gateWaiting).toBeUndefined();
  });

  it("产物卡：同目标已有 adopted → 新卡标 stale；无采纳记录则仍 draft", () => {
    const ctx = liveCtx();
    // 先到货一张同目标卡（mapper 已登记 card-1→vol-1），未采纳时第二张仍 draft
    mapLiveCardEvent(
      { type: "artifact", kind: "vol", payload: { ref: "vol-1" }, cardId: "card-1" },
      ctx,
    );
    const fresh = mapLiveCardEvent(
      { type: "artifact", kind: "vol", payload: { ref: "vol-1" }, cardId: "card-2" },
      ctx,
    )!;
    expect((fresh.entries[0].cards![0].data as { status?: string }).status).toBe("draft");
    // 采纳链（approve/adopt 回执，不在 mapper 范围）登记 adopted 后——
    // 新到货同目标卡即标 stale「旧版」（旧卡保持已采纳；可再采纳＝替换写回）
    ctx.markAdopted("card-1");
    const stale = mapLiveCardEvent(
      { type: "artifact", kind: "vol", payload: { ref: "vol-1" }, cardId: "card-3" },
      ctx,
    )!;
    expect((stale.entries[0].cards![0].data as { status?: string }).status).toBe("stale");
  });

  it("run_end 无 effects 无 plan → null（收口静默）", () => {
    expect(mapLiveCardEvent({ type: "run_end" }, liveCtx())).toBeNull();
  });

  it("error 事件：错误卡条目＋errorEnd=true", () => {
    const r = mapLiveCardEvent({ type: "error", message: "出错了" }, liveCtx())!;
    expect(r.entries[0].cards![0].code).toBe("error");
    expect(r.entries[0].id).toBe("err-asst-1");
    expect(r.errorEnd).toBe(true);
  });

  it("narration_delta 等过程事件归 null（留在 dock 链）", () => {
    expect(mapLiveCardEvent({ type: "narration_delta", text: "x" }, liveCtx())).toBeNull();
    expect(mapLiveCardEvent({ type: "thinking", text: "x" }, liveCtx())).toBeNull();
    expect(mapLiveCardEvent({ type: "clear" }, liveCtx())).toBeNull();
  });
});
