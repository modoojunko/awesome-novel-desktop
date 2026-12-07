/**
 * 文风 API 客户端（蒸馏退役后只剩知识库取数——c-style-quant-retire-draft-style）。
 *
 *  - GET /settings/style/kb-draft：按本书题材取知识库文风草稿（只读；采纳走表单保存）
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

export const styleKbApi = {
  /** 按本书题材取知识库文风草稿（只读；没定题材时返回 theme=""＋空数组）。 */
  async draft(projectId: string): Promise<StyleKbDraft> {
    return api.get(`/novels/${projectId}/settings/style/kb-draft`);
  },
};
