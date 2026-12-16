/** 右栏 AI 辅助「检测族」契约（后端 write/ai_check.py + chapters/ai_draft.py + write/router.py）。
 *
 * - runAiCheck：六类案头检查（卷纲/关系/伏笔冲突、文风一致性、标记偏离、建议补边），
 *   产出 findings 就地弹窗消费，不落库。
 * - fillOutlineGaps：按缺口清单补全章纲字段，产物由表单承接后走既有保存链。
 * - adoptOutlineGaps：把 canonical fills 交给服务端唯一写入口落库，返回页面权威字段。
 */
import { api } from "./api";

export type AiCheckKind =
  | "chapter_seam"
  | "volume_conflict"
  | "relations_conflict"
  | "hooks_conflict"
  | "style_consistency"
  | "style_deviations"
  | "relation_suggest";

export const CHECK_TITLE: Record<AiCheckKind, string> = {
  chapter_seam: "章际衔接检查",
  volume_conflict: "卷纲冲突检测",
  relations_conflict: "关系冲突检测",
  hooks_conflict: "伏笔冲突检测",
  style_consistency: "文风一致性检查",
  style_deviations: "标记偏离段落",
  relation_suggest: "建议补边",
};

export interface AiFinding {
  title: string;
  detail: string;
}

/** 六类案头检查：返回 finding 列表（空数组＝没有发现问题）。 */
export async function runAiCheck(
  projectId: string,
  chapterRef: string,
  kind: AiCheckKind,
): Promise<AiFinding[]> {
  const data = (await api.post(
    `/novels/${projectId}/chapters/${chapterRef}/ai-check`,
    { kind },
  )) as { findings?: AiFinding[] };
  return data.findings ?? [];
}

/** 章纲缺项补全：missing 为后端白名单键（前端由缺口标签映射）。 */
export async function fillOutlineGaps(
  projectId: string,
  chapterRef: string,
  missing: string[],
): Promise<Record<string, unknown>> {
  const data = (await api.post(
    `/novels/${projectId}/chapters/${chapterRef}/outline/fill-gaps`,
    { missing },
  )) as { fills?: Record<string, unknown> };
  return data.fills ?? {};
}

/** 章纲补缺采纳回执：fields 为页面字段键（summary/characters/required_changes/
 *  prohibitions/primary_mood），version 为服务端写入后的章版本。 */
export interface OutlineGapsAdoptResult {
  ok: boolean;
  fields: Record<string, unknown>;
  changed: boolean;
  version: number;
}

/** 章纲补缺采纳：服务端唯一写入口（不调模型、前端不得再保存同一字段）。 */
export async function adoptOutlineGaps(
  projectId: string,
  chapterRef: string,
  fills: Record<string, unknown>,
): Promise<OutlineGapsAdoptResult> {
  return (await api.post(
    `/novels/${projectId}/chapters/${chapterRef}/outline/fill-gaps/adopt`,
    { fills },
  )) as OutlineGapsAdoptResult;
}
