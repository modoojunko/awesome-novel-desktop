// 章纲表单模型（OgPane / ChapterWorkspace 共用）：
// 扁平 OgForm ↔ 后端 ChapterData 的纯映射 + 必填缺口计算。
// 必填口径 = 后端 gate_chapter_ready 两项（必须完成的变化、主情绪）。
// c-og-slim-v2：字段收敛到 13 格——关键事件/地点/时间/叙事视角/视角指导/预期策略/
// 预期细节/可部分推进/段落规划/本章行动/场景卡整组退役（控件、映射、校验同批摘除）。
import type { ChapterData } from "@/hooks/useOutline";
import {
  CHAPTER_WORD_TARGET_DEFAULT,
  CHAPTER_WORD_TARGET_MAX,
  CHAPTER_WORD_TARGET_MIN,
} from "@/lib/chapterTarget";

export interface OgPayoff {
  k: string; // kind 类型枚举（PAYOFF_KINDS 的 key）
  d: string; // description 一句话描述
}

export const PAYOFF_KINDS = [
  { value: "clue", label: "线索" },
  { value: "reveal", label: "真相揭示" },
  { value: "twist", label: "反转" },
  { value: "emotion", label: "情绪共鸣" },
  { value: "power", label: "实力成长" },
  { value: "relation", label: "关系进展" },
  { value: "relief", label: "压力释放" },
] as const;

// ── 章内剧情（c-plot-split：条目=场景描述非正文）──
export const PLOT_MAX_LEN = 200;
export const PLOT_MAX_ITEMS = 12;

export interface OgForm {
  title: string;
  summary: string;
  chars: string; // 一行一个 → outline.characters[]
  mres: string; // 一行一个 → memo.payoff_plan.must_resolve[]
  mhold: string; // 一行一个 → memo.payoff_plan.must_hold[]
  changes: string; // * 一行一个 → memo.required_changes[]
  ban: string; // 一行一个 → memo.prohibitions[]
  mood: string; // * → emotional_design.primary_mood
  payoffs: OgPayoff[]; // → micro_payoffs[]
  ladder: string; // → ladder_exit 章末落点
  wt: string; // → word_target 本章目标字数（500-6000）
  // ── 章内剧情（c-plot-split；**必须整表回传**——缺键保持原样，显式 [] 清空）──
  plots: string[]; // → plot_items[]（一条=一段场景描述，≤200 字、≤12 条）
  // ── 拆章两格（c-chapter-plan-ai；非必填，但**必须整表回传**——缺键即清空）──
  challenge: string; // → challenge 碰到的挑战
  stage: string; // → plot_stage 阶段（六档闭集）
}

export const REQ_FIELDS: { key: keyof OgForm; label: string }[] = [
  { key: "changes", label: "必须完成的变化" },
  { key: "mood", label: "主情绪" },
];

export const EMPTY_OG_FORM: OgForm = {
  challenge: "",
  stage: "开局铺垫",
  title: "",
  summary: "",
  chars: "",
  mres: "",
  mhold: "",
  changes: "",
  ban: "",
  mood: "",
  payoffs: [],
  ladder: "",
  wt: "",
  plots: [],
};

/** 章纲缺口标签键 → fill-gaps 白名单键（与后端 chapters/ai_draft.py _FILLABLE_KEYS 同口径）。 */
export const GAP_TO_FILL_KEY: Record<string, string> = {
  changes: "changes",
  mood: "mood",
};

/** 后端 fills（白名单键）→ OgForm 补丁：未识别的键丢弃；行列表按行拼接。
 *  产物只回填表单，落库仍走既有保存链（自动保存/手动保存）。 */
export function ogPatchFromFills(fills: Record<string, unknown>): Partial<OgForm> {
  const patch: Partial<OgForm> = {};
  for (const [k, v] of Object.entries(fills)) {
    if (typeof v === "string") {
      const text = v.trim();
      if (!text) continue;
      switch (k) {
        case "summary": patch.summary = text; break;
        case "mood": patch.mood = text; break;
        default: break;
      }
      continue;
    }
    if (Array.isArray(v)) {
      const joined = v
        .map((x) => String(x).trim())
        .filter(Boolean)
        .join("\n");
      if (!joined) continue;
      switch (k) {
        case "characters": patch.chars = joined; break;
        case "changes": patch.changes = joined; break;
        case "prohibitions": patch.ban = joined; break;
        default: break;
      }
    }
  }
  return patch;
}

const lines = (s: string): string[] =>
  s.split("\n").map((x) => x.trim()).filter(Boolean);

const PAYOFF_KIND_SET = new Set<string>(PAYOFF_KINDS.map((x) => x.value));

export function ogGaps(form: OgForm): { key: string; label: string }[] {
  const gaps: { key: string; label: string }[] = [];
  for (const { key, label } of REQ_FIELDS) {
    if (String(form[key] ?? "").trim() === "") gaps.push({ key: String(key), label });
  }
  return gaps;
}

export function ogToForm(d: ChapterData | null | undefined): OgForm {
  const o = d?.outline ?? {};
  const m = d?.memo ?? {};
  const pp = m.payoff_plan ?? {};
  return {
    title: d?.title ?? "",
    summary: o.summary ?? "",
    chars: (o.characters ?? []).join("\n"),
    mres: (pp.must_resolve ?? []).join("\n"),
    mhold: (pp.must_hold ?? []).join("\n"),
    changes: (m.required_changes ?? []).join("\n"),
    ban: (m.prohibitions ?? []).join("\n"),
    mood: d?.emotional_design?.primary_mood ?? "",
    payoffs: (d?.micro_payoffs ?? []).map((mp) => ({
      k: PAYOFF_KIND_SET.has(mp.kind ?? "") ? (mp.kind as string) : "clue",
      d: mp.description ?? "",
    })),
    ladder: d?.ladder_exit ?? "",
    challenge: d?.challenge ?? "",
    stage: d?.plot_stage ?? "",
    wt: d?.word_target != null ? String(d.word_target) : "",
    plots: (d?.plot_items ?? []).map((s) => String(s)),
  };
}

/** 字数区间校验：返回用户可读问题列表，非空则保存被拦截。
 *  defaultTarget＝作品偏好「章节默认字数」（c-chapter-default-words）：留空时生成侧
 *  按它取目标，提示文案须与之一致；缺省 2500（存量调用点/存量行为不变）。 */
export function ogFormIssues(
  form: OgForm,
  defaultTarget: number = CHAPTER_WORD_TARGET_DEFAULT,
): string[] {
  const issues: string[] = [];
  if (form.wt.trim() !== "") {
    const wt = parseInt(form.wt, 10);
    if (!Number.isFinite(wt) || wt < CHAPTER_WORD_TARGET_MIN || wt > CHAPTER_WORD_TARGET_MAX) {
      issues.push(
        `本章目标字数需在 ${CHAPTER_WORD_TARGET_MIN}-${CHAPTER_WORD_TARGET_MAX} 之间（留空默认 ${defaultTarget}）`,
      );
    }
  }
  return issues;
}

/** 助手可见写回：后端 12 字段 → OgForm 局部（只含本次字段）。 */
export function chapterAssistantFieldsToOgForm(
  fields: Record<string, unknown>,
): Partial<OgForm> {
  const out: Partial<OgForm> = {};
  const str = (v: unknown) => String(v ?? "");
  const list = (v: unknown) => (Array.isArray(v) ? v.map(String) : []);
  if ("summary" in fields) out.summary = str(fields.summary);
  if ("characters" in fields) out.chars = list(fields.characters).join("\n");
  if ("challenge" in fields) out.challenge = str(fields.challenge);
  if ("plot_stage" in fields) out.stage = str(fields.plot_stage);
  if ("ladder_exit" in fields) out.ladder = str(fields.ladder_exit);
  if ("must_resolve" in fields) out.mres = list(fields.must_resolve).join("\n");
  if ("must_hold" in fields) out.mhold = list(fields.must_hold).join("\n");
  if ("plot_items" in fields) {
    out.plots = list(fields.plot_items)
      .map((x) => x.slice(0, PLOT_MAX_LEN))
      .slice(0, PLOT_MAX_ITEMS);
  }
  if ("required_changes" in fields) out.changes = list(fields.required_changes).join("\n");
  if ("prohibitions" in fields) out.ban = list(fields.prohibitions).join("\n");
  if ("primary_mood" in fields) out.mood = str(fields.primary_mood);
  if ("word_target" in fields) out.wt = fields.word_target == null ? "" : String(fields.word_target);
  return out;
}

/** 助手可见写回：后端 12 字段 → PUT /chapters/{ref} 的 partial（只含本次字段）。

    currentPayoff＝当前表单的兑现与约束两列表：payoff_items 子表按
    memo.payoff_plan 键 presence-gate **整表替换**，单键写也必须两键齐发
    （兄弟列表取现值），否则另一列被清空——与 ogToPartial 整表回传同合同。 */
export function chapterAssistantFieldsToPartial(
  fields: Record<string, unknown>,
  currentPayoff?: { must_resolve?: unknown; must_hold?: unknown },
): Partial<ChapterData> {
  const outline: Record<string, unknown> = {};
  const memo: Record<string, unknown> = {};
  const out: Record<string, unknown> = {};
  const list = (v: unknown) => (Array.isArray(v) ? v.map(String) : []);
  if ("summary" in fields) outline.summary = String(fields.summary ?? "");
  if ("characters" in fields) outline.characters = list(fields.characters);
  if (Object.keys(outline).length) out.outline = outline;
  if ("challenge" in fields) out.challenge = String(fields.challenge ?? "");
  if ("plot_stage" in fields) out.plot_stage = String(fields.plot_stage ?? "");
  if ("ladder_exit" in fields) out.ladder_exit = String(fields.ladder_exit ?? "");
  if ("plot_items" in fields) {
    out.plot_items = list(fields.plot_items)
      .map((x) => x.slice(0, PLOT_MAX_LEN))
      .filter((x) => x.trim() !== "")
      .slice(0, PLOT_MAX_ITEMS);
  }
  if ("must_resolve" in fields || "must_hold" in fields) {
    memo.payoff_plan = {
      must_resolve: "must_resolve" in fields
        ? list(fields.must_resolve)
        : list(currentPayoff?.must_resolve),
      must_hold: "must_hold" in fields
        ? list(fields.must_hold)
        : list(currentPayoff?.must_hold),
    };
  }
  if ("required_changes" in fields) memo.required_changes = list(fields.required_changes);
  if ("prohibitions" in fields) memo.prohibitions = list(fields.prohibitions);
  if (Object.keys(memo).length) out.memo = memo;
  if ("primary_mood" in fields) {
    out.emotional_design = { primary_mood: String(fields.primary_mood ?? "") };
  }
  if ("word_target" in fields) {
    const n = Number(fields.word_target);
    out.word_target = Number.isFinite(n) ? n : null;
  }
  return out as Partial<ChapterData>;
}

/** 助手字段扁平化（OgForm → 后端字段键）：供 dirty 判定与只读对比。 */
export function ogFormToAssistantFlat(form: OgForm): Record<string, unknown> {
  return {
    summary: form.summary,
    characters: lines(form.chars),
    challenge: form.challenge,
    plot_stage: form.stage,
    ladder_exit: form.ladder,
    plot_items: form.plots,
    must_resolve: lines(form.mres),
    must_hold: lines(form.mhold),
    required_changes: lines(form.changes),
    prohibitions: lines(form.ban),
    primary_mood: form.mood,
    word_target: Number(form.wt) || 0,
  };
}

/**
 * 可见助手写回只覆盖上面 12 个后端字段；标题和「读者获得」（micro_payoffs）
 * 是作家可编辑但不属于助手快照 specs 的表单字段。它们 dirty 时必须连带拦下
 * 整次章纲刷新，不能只快照助手可捕获字段后 reload 覆盖掉这两项。
 */
export function ogUncapturedDirtyFields(form: OgForm, snapshot: OgForm): string[] {
  const dirty: string[] = [];
  if (form.title !== snapshot.title) dirty.push("title");
  if (JSON.stringify(form.payoffs) !== JSON.stringify(snapshot.payoffs)) {
    dirty.push("payoffs");
  }
  return dirty;
}

/** 保留 existing 中未知扩展键（后端 forward-compat），只覆写表单覆盖的字段 */
export function ogToPartial(
  form: OgForm,
  existing?: ChapterData | null,
): Partial<ChapterData> {
  const wt = parseInt(form.wt, 10);
  return {
    title: form.title,
    outline: {
      ...(existing?.outline ?? {}),
      summary: form.summary,
      characters: lines(form.chars),
    },
    memo: {
      ...(existing?.memo ?? {}),
      payoff_plan: {
        ...(existing?.memo?.payoff_plan ?? {}),
        must_resolve: lines(form.mres),
        must_hold: lines(form.mhold),
      },
      required_changes: lines(form.changes),
      prohibitions: lines(form.ban),
    },
    emotional_design: {
      ...(existing?.emotional_design ?? {}),
      primary_mood: form.mood,
    },
    // 读者获得：类型（中文标签由渲染侧映射）+ 一句话描述；位置档已退役
    micro_payoffs: form.payoffs
      .filter((mp) => mp.d.trim())
      .map((mp) => ({
        kind: mp.k,
        description: mp.d.trim(),
      })),
    ladder_exit: form.ladder.trim(),
    // 章内剧情：**恒带键**（presence-gate：缺键保持原样、显式 [] 清空——见 chapter-data 场景）。
    // 输入侧已 maxLength/条数卡，此处防绕过再夹一次；空白条目不算一条。
    plot_items: form.plots
      .map((s) => s.slice(0, PLOT_MAX_LEN))
      .filter((s) => s.trim() !== "")
      .slice(0, PLOT_MAX_ITEMS),
    // 拆章两格：整表回传（缺键会被装配端写空——见 chapter-data 场景）
    challenge: form.challenge.trim(),
    plot_stage: form.stage.trim(),
    // 兜底 clamp（正常路径已被 ogFormIssues 拦截，此处防绕过）
    word_target: Number.isFinite(wt) && wt > 0
      ? Math.min(CHAPTER_WORD_TARGET_MAX, Math.max(CHAPTER_WORD_TARGET_MIN, wt))
      : null,
  };
}
