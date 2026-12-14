/** 卡面事件翻译单一映射（c-agent-card-protocol-unify）。
 *
 * 推卡管线三段中的协议段：后端事件/落库行 → 镜像条目（cards 数组）。live SSE 与
 * 回放（session GET）共用本模块——同一映射、同一注册表，杜绝两段互不相认的
 * 翻译代码（2026-12-12 真机实锤：回放分支匹配从未存在的形状，停车授权卡
 * 回放必丢）。过程聚合（procBuf 增量/trace 批量折叠）刻意不并入——增量与批量
 * 天然不同构（design.md Non-Goals），留在 Aui2Dock。
 *
 * 契约钉：tests（前端 round-trip）与后端 pytest 读同一份 fixture
 * assistant_gate_session.jsonl——改形状必先改 fixture，双侧变红。
 */

import { uuid } from "@agentscope-ai/chat";

// ── 共享类型（从 Aui2Dock 迁出——形状知识只活在本模块与后端 router）──────────

export type MirrorEntry = {
  id: string;
  role: "user" | "assistant";
  content: string;
  cards?: { code: string; data: unknown }[];
  msgStatus?: "generating" | "finished" | "error";
  history?: boolean;
};

export type GateCardData = {
  gateId: string;
  preview: unknown;
  humanOnly: boolean;
  projectId: string;
  resolved?: "approved" | "denied";
  failNote?: string;
  /** 历史回放的待决授权＝已失效（重启不跨——重发指令即可） */
  expired?: boolean;
};

export type ArtifactCardData = {
  kind: string;
  payload: unknown;
  /** 采纳回执落库锚（assistant_messages id）＋写回目标（vol_no/draft） */
  cardId?: string;
  projectId?: string;
  /** draft | adopted | stale（过目采纳才写回——writing-assistant spec 硬契约） */
  status?: "draft" | "adopted" | "stale";
};

export type PlanItem = {
  id?: string;
  title: string;
  status: "pending" | "active" | "done" | "failed";
};

export type PlanCardData = {
  plan: { id?: string; items?: PlanItem[]; note?: string };
  incomplete?: number;
};

/** 产物卡目标键（同目标才判 stale——ChatDock 同款） */
export function cardTargetKey(kind: string, payload: unknown): string {
  const d = (payload ?? {}) as Record<string, unknown>;
  if (d.vol_no != null) return `vol-${d.vol_no}`;
  if (typeof d.ref === "string" && d.ref) return d.ref;
  if (typeof d.entry_id === "string" && d.entry_id) return d.entry_id;
  if (typeof d.chapter_ref === "string" && d.chapter_ref) return d.chapter_ref;
  // 设定字段卡按字段判 stale（简介三候选/题材目录/世界格）；原先一律按 kind="text"
  // 会把不同字段的卡互相标旧（c-agent-intro-card-adopt）。
  if (typeof d.stype === "string" && d.stype && typeof d.field === "string" && d.field) {
    return `${d.stype}.${d.field}`;
  }
  return kind;
}

// ── 授权卡共享构造器：live 与 replay 唯一差异只有 expired 标志 ────────────────

export function gateCardData(
  src: { gateId: string; preview: unknown; humanOnly: boolean },
  projectId: string,
  opts: { expired?: boolean } = {},
): GateCardData {
  return {
    gateId: src.gateId,
    preview: src.preview ?? {},
    humanOnly: Boolean(src.humanOnly),
    projectId,
    ...(opts.expired ? { expired: true } : {}),
  };
}

/** 错误卡构造器（live 事件/本地终态通知共用——卡面构造单源，msg 由调用方给） */
export function errorCard(message: string): { code: string; data: { message: string } } {
  return { code: "error", data: { message } };
}

// ── live：SSE 事件 → 卡面条目 ────────────────────────────────────────────────

/** dock 侧随动作用（进程态/ref 写入不进 mapper——保持纯函数） */
export type LiveCardResult = {
  entries: MirrorEntry[];
  /** 授权停车：进度行翻「等待批准」（permission_required/gate 带 gateId） */
  gateWaiting?: boolean;
  /** run 错误收尾：进度行停表标失败（error 事件） */
  errorEnd?: boolean;
  /** run_end 携带本轮写操作 effects：dock 缓存待 onDone 上抛宿主 */
  effects?: { action: string; domain: string; target?: string; description?: string }[];
};

/** live 卡面事件翻译。返回 null＝非卡面事件（narration/thinking/step 等留 dock）。
 * ctx.bookkeeping：产物卡 stale 判定的采纳账（dock refs 注入，mapper 不持状态）。 */
export function mapLiveCardEvent(
  e: Record<string, unknown>,
  ctx: {
    projectId: string;
    assistantId: string;
    /** 同目标是否已有 adopted 卡（stale 判定） */
    hasAdoptedTarget: (targetKey: string) => boolean;
    /** 登记「卡 id → 目标键」账本 */
    registerTarget: (cardId: string, targetKey: string) => void;
  },
): LiveCardResult | null {
  const type = String(e.type ?? "");
  const projectId = ctx.projectId;

  if (type === "permission_required") {
    // 写授权卡（write_gate 停车）：gateId/preview/humanOnly 全在事件顶层
    const gateId = String(e.gateId ?? "");
    return {
      entries: [
        {
          id: String(e.gateId ?? uuid()),
          role: "assistant",
          content: "",
          msgStatus: "finished",
          cards: [
            {
              code: "gate",
              data: gateCardData(
                { gateId, preview: e.preview ?? {}, humanOnly: Boolean(e.humanOnly) },
                projectId,
              ),
            },
          ],
        },
      ],
      gateWaiting: Boolean(e.gateId),
    };
  }

  if (type === "gate") {
    // 系统提示类 gate（no_key/client_error——无 gateId 带 message）：
    // 引导语按助手话术呈现，SHALL NOT 兜进授权卡渲染成空预览卡
    if (!e.gateId && !e.refusal && (e.message || e.reason)) {
      const action = String(e.action ?? "");
      return {
        entries: [
          {
            id: `sys-${ctx.assistantId}`,
            role: "assistant",
            content: String(e.message ?? e.reason ?? ""),
            ...(action
              ? {
                  cards: [
                    {
                      code: "sys_action",
                      data: { action, label: "去配模型" },
                    },
                  ],
                }
              : {}),
          },
        ],
      };
    }
    // 权益引导（无 gateId 的 gate 事件）：引导语按助手话术呈现
    if (e.refusal && !e.gateId) {
      return {
        entries: [
          {
            id: `up-${ctx.assistantId}`,
            role: "assistant",
            content: String(e.refusal ?? ""),
          },
        ],
      };
    }
    // 授权卡＝独立卡消息（允许/拒绝流内批复）
    return {
      entries: [
        {
          id: String(e.gateId ?? uuid()),
          role: "assistant",
          content: "",
          msgStatus: "finished",
          cards: [
            {
              code: "gate",
              data: gateCardData(
                {
                  gateId: String(e.gateId ?? ""),
                  preview: e.preview ?? {},
                  humanOnly: Boolean(e.humanOnly),
                },
                projectId,
              ),
            },
          ],
        },
      ],
      gateWaiting: Boolean(e.gateId),
    };
  }

  if (type === "artifact") {
    // 产物卡＝独立卡消息（cardConfig 按 code 渲染 CardBody 原卡面）；
    // 同目标旧卡标 stale（过目采纳链：一目标一版有效）
    const payload = (e.payload ?? {}) as Record<string, unknown>;
    const cardData: ArtifactCardData = {
      kind: String(e.kind ?? payload.kind ?? "text"), // kind 在事件层（后端契约；payload.kind 兼容旧桩）
      payload,
      cardId: e.cardId ? String(e.cardId) : undefined,
      projectId,
      status: "draft",
    };
    const cardId = String(e.cardId ?? uuid());
    const targetKey = cardTargetKey(cardData.kind, payload);
    // 同目标已有 adopted 卡 → 新卡到货即标 stale「旧版」（旧卡保持已采纳；
    // stale 卡仍可再采纳＝替换写回——ChatDock 语义）
    if (ctx.hasAdoptedTarget(targetKey)) cardData.status = "stale";
    ctx.registerTarget(cardId, targetKey);
    return {
      entries: [
        {
          id: cardId,
          role: "assistant",
          content: "",
          msgStatus: "finished",
          cards: [{ code: "artifact", data: cardData }],
        },
      ],
    };
  }

  if (type === "plan" && e.plan) {
    // 计划快照实时更新（c-agent-action-contract）：同一计划原地翻态
    const plan = e.plan as PlanCardData["plan"];
    return {
      entries: [
        {
          id: `plan-${plan.id ?? "current"}`,
          role: "assistant",
          content: "",
          msgStatus: "finished",
          cards: [{ code: "plan", data: { plan } }],
        },
      ],
    };
  }

  if (type === "run_end") {
    const out: LiveCardResult = { entries: [] };
    if (Array.isArray(e.effects)) {
      out.effects = e.effects as LiveCardResult["effects"];
    }
    // 收口安全网后的最终计划快照（active 已降级）＋未完成计数
    if (e.plan) {
      const plan = e.plan as PlanCardData["plan"];
      out.entries.push({
        id: `plan-${plan.id ?? "current"}`,
        role: "assistant",
        content: "",
        msgStatus: "finished",
        cards: [
          {
            code: "plan",
            data: {
              plan,
              incomplete: Number(e.planIncomplete ?? 0),
            },
          },
        ],
      });
    }
    if (out.effects || out.entries.length) return out;
    return null;
  }

  if (type === "error") {
    // 错误卡收尾（保留已产出内容——错误独立成卡不覆写正文）
    return {
      entries: [
        {
          id: `err-${ctx.assistantId}`,
          role: "assistant",
          content: "",
          msgStatus: "finished",
          cards: [errorCard(String(e.message ?? ""))],
        },
      ],
      errorEnd: true,
    };
  }

  return null;
}

// ── replay：session GET 行 → 卡面条目 ───────────────────────────────────────

/** 会话行（GET /assistant/session 的 camelCase 形状；fixture 同构）。 */
export type ReplayMsg = {
  id?: string;
  role: string;
  content?: string;
  payload?: Record<string, unknown>;
  cardKind?: string;
  status?: string;
};

/** replay 行翻译。返回 null＝非卡面行（正文/过程行留 dock 的回放循环）。
 *
 * 授权卡三形状全认（c-agent-card-protocol-unify design D1）：
 *   ① canonical：role=event + cardKind=gate + payload.authorization_card
 *   ② legacy 审计行：payload.pending_gate（gate_fn 停车前旧落库，无 cardKind）
 *   ③ legacy 前端口径：role=assistant + cardKind=gate + payload.pending_gate
 *      （旧回放分支假设的形状——真实落库从未存在，留作兼容零成本）
 * 三形状统一渲染已失效授权卡（expired=true——重启/超时不跨，重发指令即可）。 */
export function mapReplayMessage(
  m: ReplayMsg,
  ctx: {
    projectId: string;
    /** 同目标是否已有 adopted 卡（stale 判定） */
    hasAdoptedTarget: (targetKey: string) => boolean;
    /** 登记「卡 id → 目标键」账本 */
    registerTarget: (cardId: string, targetKey: string) => void;
    /** 采纳回执登记（历史 adopted 行回显徽标） */
    markAdopted: (cardId: string) => void;
  },
): MirrorEntry[] | null {
  const payload = (m.payload ?? {}) as Record<string, unknown>;
  const projectId = ctx.projectId;
  const mid = String(m.id ?? uuid());

  // ── 授权卡三形状 ──
  const auth = payload.authorization_card as Record<string, unknown> | undefined;
  const pending = payload.pending_gate as Record<string, unknown> | undefined;
  const isGateRow = (m.cardKind ?? "") === "gate" || Boolean(pending);
  if (isGateRow && (auth || pending)) {
    const legacy = pending ?? {};
    const src = auth
      ? {
          // canonical（snake_case 历史行也可能混 camelCase——键名双认）
          gateId: String(auth.gateId ?? auth.gate_id ?? ""),
          preview: auth.preview ?? {},
          humanOnly: Boolean(auth.humanOnly ?? auth.human_only),
        }
      : {
          // legacy 审计行（snake_case）
          gateId: String(legacy.gate_id ?? ""),
          preview: legacy.preview ?? {},
          humanOnly: Boolean(legacy.human_only),
        };
    return [
      {
        id: mid,
        role: "assistant",
        content: "",
        msgStatus: "finished",
        cards: [
          {
            code: "gate",
            data: gateCardData(src, projectId, { expired: true }),
          },
        ],
      },
    ];
  }

  // ── 计划快照行 ──
  if (m.role === "event" && m.cardKind === "plan") {
    const plan = (payload as { plan?: PlanCardData["plan"] })?.plan;
    if (plan) {
      return [
        {
          id: `plan-${plan.id ?? "current"}`,
          role: "assistant",
          content: "",
          msgStatus: "finished",
          cards: [{ code: "plan", data: { plan } }],
        },
      ];
    }
    return null;
  }

  // ── 历史产物卡：回执落库的 adopted 态回显（重开书徽标不丢） ──
  if (m.cardKind && m.role === "assistant") {
    const card = (payload.card ?? payload) as Record<string, unknown>;
    const isAdopted = m.status === "adopted";
    const cardData: ArtifactCardData = {
      kind: m.cardKind,
      payload: card,
      cardId: String((payload as { cardId?: string }).cardId ?? mid),
      projectId,
      status: isAdopted ? "adopted" : "draft",
    };
    if (isAdopted) ctx.markAdopted(mid);
    const targetKey = cardTargetKey(cardData.kind, card);
    ctx.registerTarget(mid, targetKey);
    return [
      {
        id: mid,
        role: "assistant",
        content: "",
        msgStatus: "finished",
        cards: [{ code: "artifact", data: cardData }],
      },
    ];
  }

  return null;
}
