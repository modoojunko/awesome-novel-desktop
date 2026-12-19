/**
 * 文风 API 客户端（蒸馏退役后只剩知识库取数——c-style-quant-retire-draft-style）。
 *
 *  - GET /settings/style/kb-draft：按本书题材取知识库文风草稿（只读）
 *  - POST /settings/style/kb-adopt：按题材填文风采纳（服务端唯一写入口）
 *  - 原 style-quant 蒸馏/锁定/样本与 /ai/style 三区 AI 端点已随蒸馏退役
 */

import { api } from "./api";

/** 一条句式规则的草稿形状（与后端 style_kb 返回同构；form 的 TicPattern 少 name 以外都可缺省）。 */
export interface StyleKbTic {
  pattern: string;
  name: string;
  threshold: number;
  severity: "high" | "medium" | "low";
  description: string;
}

/** 按题材从知识库取到的文风草稿（c-style-kb-fill）——只读，采纳后由表单自己保存。 */
export interface StyleKbDraft {
  theme: string;
  sub_genre: string;
  role: string;
  rules: string[];
  craft: string[];
  banned_words: string[];
  tic_patterns: StyleKbTic[];
  style_samples: string[];
  counts: {
    role: number;
    rules: number;
    craft: number;
    banned_words: number;
    tic_patterns: number;
    style_samples: number;
    total: number;
  };
}

/** 按题材填文风采纳 patch：页面键，只带本次勾选/合并后的字段。 */
export type StyleKbAdoptTic = Omit<StyleKbTic, "severity"> & { severity: string };

export interface StyleKbAdoptPatch {
  role?: string;
  rules?: string[];
  craft?: string[];
  banned?: string[];
  tics?: StyleKbAdoptTic[];
  styleSamples?: string[];
}

/** 服务端返回的文风页面字段权威值（put_style 归一/去重/截断之后）。 */
export interface StyleKbStyle {
  role: string;
  rules: string[];
  craft: string[];
  banned: string[];
  tics: StyleKbTic[];
  styleSamples: string[];
}

export interface StyleKbAdoptResult {
  ok: boolean;
  changed: boolean;
  version: number;
  style: StyleKbStyle;
}

export const styleKbApi = {
  /** 按本书题材取知识库文风草稿（只读；没定题材时返回 theme=""＋空数组）。 */
  async draft(projectId: string): Promise<StyleKbDraft> {
    return api.get(`/novels/${projectId}/settings/style/kb-draft`);
  },
};

/**
 * 按题材填文风采纳：POST /novels/{id}/settings/style/kb-adopt
 * - 服务端写入并推进文风 KV 版本；前端只用返回的 style 权威值做可见呈现/回填，
 *   不再 PUT /settings/style 二次保存。
 * - 失败（非法字段/越权/网络）reject，调用方不得改动当前表单内容。
 */
export async function adoptStyleKb(
  projectId: string,
  patch: StyleKbAdoptPatch,
): Promise<StyleKbAdoptResult> {
  return api.post(`/novels/${projectId}/settings/style/kb-adopt`, patch);
}
