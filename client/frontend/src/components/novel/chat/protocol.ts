/** 共享卡面数据类型（旧 v1 live/replay 翻译器已随 SSE 运行时删除）。 */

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
