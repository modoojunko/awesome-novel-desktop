// dockWriteBack——产物卡「采纳 · 写入」按卡种写回器（c-agent-panel-consolidate）。
// 从 Aui2Dock 抽出为纯函数（lib 层可单测）；写回走各面既有 PUT/建卡链，
// 写完由调用方（ArtifactCard）上抛 refreshDomain 走宿主 dirty 守卫刷新面板。

// 世界观卡 topic 是中文要素名；写回字段是 v2 短键（面板 SINK_TOPIC 同口径）。
// 简写别名对齐后端 _WORLD_TOPIC_ALIASES（assistant/tools.py）——工具描述给模型的
// 是「力量体系/代价/历史/势力/铁律」，别名不认就会把结构化条目卡误判成描述稿。
// 英文键保留兼容旧卡/测试。
export const WORLD_TOPIC_TO_KEY: Record<string, string> = {
  世界舞台: "stage",
  力量体系: "power",
  力量的代价: "cost",
  历史与旧账: "history",
  势力: "factions",
  世界铁律: "constraints",
  更多世界细节: "extra",
  舞台: "stage",
  力量: "power",
  代价: "cost",
  历史: "history",
  铁律: "constraints",
  细节: "extra",
  stage: "stage",
  power: "power",
  cost: "cost",
  history: "history",
  factions: "factions",
  constraints: "constraints",
  extra: "extra",
};
const WORLD_TEXT_SINKS = new Set(["stage", "power", "cost"]);
export const WORLD_ENTRY_KEYS = new Set(["history", "factions", "constraints", "extra"]);

export function worldTopicWritable(topic: string): boolean {
  return WORLD_TEXT_SINKS.has(WORLD_TOPIC_TO_KEY[topic] ?? topic);
}

/** 这张世界卡现在能不能被采纳：文本格看 sink；条目格必须有结构化 rows。
 *  显式 shape=text 的势力/铁律卡是描述稿，写回层没目标——卡面不出采纳按钮。 */
export function worldCardAdoptable(topic: string, value: unknown): boolean {
  const key = WORLD_TOPIC_TO_KEY[topic] ?? topic;
  if (WORLD_ENTRY_KEYS.has(key)) return Array.isArray(value) && value.length > 0;
  return WORLD_TEXT_SINKS.has(key);
}

export async function writeBackVolume(
  projectId: string,
  payload: Record<string, unknown>,
): Promise<string> {
  const draft = payload.draft as Record<string, unknown>;
  const volNo = payload.vol_no as number;
  const { api } = await import("@/lib/api");
  await api.put(`/novels/${projectId}/volumes/vol-${volNo}`, {
    title: draft.name,
    summary: draft.summary,
    core_conflict: draft.conflict,
    ending: draft.ending,
    chapter_target: draft.chapter_target,
    antagonist_type: draft.antagonist_type,
    antagonist_line: draft.antagonist_line,
  });
  return `已写入第 ${volNo} 卷的卷纲要点，可继续改。`;
}

export async function writeBackSettingsField(
  projectId: string,
  payload: Record<string, unknown>,
): Promise<string> {
  const stype = String(payload.stype ?? "");
  const field = String(payload.field ?? "");
  if (!stype || !field || payload.value == null) {
    throw new Error("这张卡没带写入位置（stype/field 缺失）——回面板手动贴一下。");
  }
  const { api } = await import("@/lib/api");
  // story 不走 /settings/{stype}：SINGLE_FILE_TYPES 明确排除 story（settings/router.py），
  // 专端点是 /novels/{id}/story 与 /story/arc（novels/router.py）。
  if (stype === "story") {
    if (field === "synopsis") {
      const synopsis = String(payload.value ?? "").trim();
      await api.put(`/novels/${projectId}/story`, { synopsis });
      return "已写进简介并保存——切回简介面板就能看到。";
    }
    if (field === "arc") {
      // 主线卡两种动作：draft=全景+结局一起覆盖；calibrate=只合并结局三问，
      // 绝不能把全景洗掉（面板 StoryArcForm 同语义）。空卡不写——面板端也是
      // 只有 fullstory/三问有内容才给采纳，否则会把作者现有主线洗空。
      const value = (payload.value ?? {}) as Record<string, unknown>;
      const ending =
        value.ending && typeof value.ending === "object"
          ? (value.ending as Record<string, unknown>)
          : value;
      const action = String(payload.arc_action ?? "");
      const draftMode = action === "draft" || (!action && value.fullstory != null);
      if (draftMode) {
        if (!String(value.fullstory ?? "").trim()) {
          throw new Error("这张主线草稿没有全景内容，不能采纳——回主线面板重出。");
        }
      } else if (!["scene", "hero", "tone"].some((k) => String(ending[k] ?? "").trim())) {
        throw new Error("这张结局校准卡三问都是空的，不能采纳——回主线面板重出。");
      }
      const cur = (await api.get(`/novels/${projectId}/story/arc`)) as Record<string, unknown> | null;
      const next = { ...(cur ?? {}) };
      const curEnding =
        next.ending && typeof next.ending === "object"
          ? (next.ending as Record<string, unknown>)
          : {};
      if (draftMode) {
        next.fullstory = value.fullstory;
        next.ending = {
          scene: String(ending.scene ?? ""),
          hero: String(ending.hero ?? ""),
          tone: String(ending.tone ?? ""),
        };
      } else {
        next.ending = {
          scene: String(ending.scene ?? curEnding.scene ?? ""),
          hero: String(ending.hero ?? curEnding.hero ?? ""),
          tone: String(ending.tone ?? curEnding.tone ?? ""),
        };
      }
      await api.put(`/novels/${projectId}/story/arc`, next);
      return payload.arc_action === "calibrate"
        ? "已写进结局三问并保存——切回主线面板就能看到。"
        : "已写进主线并保存——切回主线面板就能看到。";
    }
    throw new Error("story 只支持 synopsis/arc 写回。");
  }
  const cur = (await api.get(`/novels/${projectId}/settings/${stype}`)) as Record<string, unknown> | null;
  const data = { ...(cur ?? {}) };
  // 01 题材目录卡（c-agent-genre-pick）：theme/sub_genre 成对写，其余字段保持。
  if (field === "catalog") {
    const one = (payload.value ?? {}) as Record<string, unknown>;
    const theme = String(one.theme ?? "").trim();
    const sub = String(one.sub_genre ?? "").trim();
    if (!theme) throw new Error("这张卡没带题材——回题材面板手动选一下。");
    data.theme = theme;
    data.sub_genre = sub;
    await api.put(`/novels/${projectId}/settings/${stype}`, data);
    return `已写进 01 题材：${theme}${sub ? ` / ${sub}` : ""}。`;
  }
  // core_promise 特例（review P2）：生成核出 {value, note}——value→短标签字段、
  // note→promise_note（面板同款映射，GenreSettingForm 250 行同构）；其余字段原样直写
  // （forbidden_list/battlefield 为归一化数组、cost_ratio 为数值——形状即契约）。
  // 多看点数组（复测 P2 补刀）：镜像面板多选语义——core_promise 置空、note 拼接各条，
  // 不把数组塞进字符串字段（toString＝[object Object] 污染）。
  let fieldValue = payload.value;
  // battlefield 契约是 list[str]；生成核给 [{tagId}|{text}]——写回前归一，
  // 否则 /settings/genre 的 NovelGenreIn 校验不过（定对手卡采纳 400）。
  if (stype === "genre" && field === "battlefield" && Array.isArray(fieldValue)) {
    fieldValue = fieldValue
      .map((item) => {
        if (item && typeof item === "object") {
          const o = item as Record<string, unknown>;
          return String(o.tagId ?? o.text ?? o.value ?? "").trim();
        }
        return String(item ?? "").trim();
      })
      .filter(Boolean);
  }
  // 空候选不写：生成核返回空数组/空值时卡面仍可能出采纳按钮，直接 PUT 会把
  // 作者已有禁区/战场/看点洗掉（面板 AI 卡无候选时不给有效采纳）。
  if (stype === "genre") {
    if (field === "forbidden_list" || field === "battlefield") {
      if (!Array.isArray(fieldValue) || fieldValue.length === 0) {
        throw new Error("卡上没有候选，不能清空已有设定——回题材面板重出。");
      }
    } else if (field === "core_promise") {
      const usable = Array.isArray(fieldValue)
        ? fieldValue.some((item) => {
            if (!item || typeof item !== "object") return false;
            const o = item as Record<string, unknown>;
            return !!(String(o.value ?? "").trim() || String(o.note ?? "").trim());
          })
        : typeof fieldValue === "string"
          ? fieldValue.trim().length > 0
          : !!fieldValue && typeof fieldValue === "object"
            ? !!(
                String((fieldValue as Record<string, unknown>).value ?? "").trim() ||
                String((fieldValue as Record<string, unknown>).note ?? "").trim()
              )
            : false;
      if (!usable) {
        throw new Error("卡上没有可用看点，不能清空已有设定——回题材面板重出。");
      }
    }
  }
  let merged: Record<string, unknown> = { [field]: fieldValue };
  if (field === "core_promise" && payload.value != null) {
    const v = payload.value;
    if (Array.isArray(v)) {
      const notes = v
        .map((item) => {
          const it = item as Record<string, unknown>;
          return String(it.note || it.value || "").trim();
        })
        .filter(Boolean);
      merged = { core_promise: "", promise_note: notes.join("\n") };
    } else if (typeof v === "object") {
      const one = v as Record<string, unknown>;
      const note = String(one.note ?? "").trim();
      merged = { core_promise: String(one.value ?? "") };
      if (note) merged.promise_note = note; // 空 note 不洗掉既有 promise_note
    }
  }
  for (const [k, v] of Object.entries(merged)) {
    data[k] = v;
  }
  await api.put(`/novels/${projectId}/settings/${stype}`, data);
  return "已写进设定并保存——切回面板就能看到（面板有未保存修改时保持你的版本）。";
}

export async function writeBackWorld(
  projectId: string,
  payload: Record<string, unknown>,
): Promise<string> {
  const topic = String(payload.topic ?? "");
  const key = WORLD_TOPIC_TO_KEY[topic] ?? topic;
  const draft = String(payload.draft ?? "").trim();
  if (!topic || !draft) {
    throw new Error("这张卡没带写入位置（topic/draft 缺失）——回面板手动贴一下。");
  }
  const { api } = await import("@/lib/api");
  if (WORLD_ENTRY_KEYS.has(key)) {
    const rows = payload.value;
    if (!Array.isArray(rows) || rows.length === 0) {
      throw new Error(`「${topic}」是条目格，这张卡没带结构化条目——回世界面板贴一下。`);
    }
    const cur = (await api.get(`/novels/${projectId}/settings/world`)) as Record<string, unknown> | null;
    const caps: Record<string, number> = { factions: 6, constraints: 10, history: 100, extra: 50 };
    const keyOf = (row: unknown): string => {
      if (!row || typeof row !== "object") return "";
      const o = row as Record<string, unknown>;
      return String(key === "factions" ? o.name ?? "" : o.key ?? "").trim();
    };
    const existing = Array.isArray(cur?.[key]) ? (cur[key] as unknown[]) : [];
    // 与面板 WorldSettingPanel.adopt 同语义：按名/键去重、只追加新行——整格替换
    // 会在 AI 只回增量/截断时丢掉作者已有条目（c-world-draft-input P2）。
    const seen = new Set(existing.map(keyOf).filter(Boolean));
    const add = rows.filter((row) => {
      const k = keyOf(row);
      if (!k || seen.has(k)) return false;
      seen.add(k);
      return true;
    });
    const next = [...existing, ...add].slice(0, caps[key] ?? rows.length);
    const data = { ...(cur ?? {}), [key]: next };
    await api.put(`/novels/${projectId}/settings/world`, data);
    const added = next.length - existing.length;
    return `已加入世界·${topic} ${added} 条（原 ${existing.length} → ${next.length}）——切回面板就能看到。`;
  }
  if (!WORLD_TEXT_SINKS.has(key)) {
    throw new Error(`「${topic}」不是可写回的世界要素——回世界面板贴一下。`);
  }
  const cur = (await api.get(`/novels/${projectId}/settings/world`)) as Record<string, unknown> | null;
  const data = { ...(cur ?? {}) };
  // 生成端偶发双层 JSON 串（后端已剥一层，这里再兜一次）——存纯文本
  let text = draft;
  try {
    const inner = JSON.parse(draft);
    if (inner && typeof inner === "object" && typeof (inner as { value?: unknown }).value === "string") {
      text = String((inner as { value: unknown }).value);
    }
  } catch {
    /* 非 JSON 串原样写 */
  }
  data[key] = text;
  await api.put(`/novels/${projectId}/settings/world`, data);
  return "已写进世界设定并保存——切回面板就能看到。";
}

/** 章纲补全卡（settings_og_fill）的后台兜底：只提交卡上的字段。 */
export async function writeBackChapterFields(
  projectId: string,
  ref: string,
  fields: Record<string, unknown>,
): Promise<string> {
  const { chapterAssistantFieldsToPartial } = await import(
    "@/components/novel/workbench/chapterForm"
  );
  const { api } = await import("@/lib/api");
  await api.put(`/novels/${projectId}/chapters/${ref}`, chapterAssistantFieldsToPartial(fields));
  return "已写进章纲并保存。";
}

export async function writeBackCharacter(
  projectId: string,
  payload: Record<string, unknown>,
): Promise<string> {
  const d = payload.character_draft as Record<string, unknown> | undefined;
  if (!d || typeof d !== "object") {
    throw new Error("这张卡没带角色草案。");
  }
  const { charactersApi } = await import("@/lib/charactersApi");
  const name = String(d.name ?? "");
  // 空书第一张卡＝主角（与 CharacterManager 手动建卡同判据；review P3 对齐）
  const list = await charactersApi.list(projectId);
  const role = list.items.length === 0 ? "主角" : "配角";
  const created = await charactersApi.create(projectId, name, { role });
  const personality = String(d.personality ?? "").trim();
  if (personality) {
    await charactersApi.patch(projectId, created.id, "persona", personality, 0);
  }
  const rest = [d.gender_age, d.identity, d.relation, d.function].filter((x) => String(x ?? "").trim());
  return rest.length
    ? `新角色「${name || created.id}」已建卡（${role}）：名字和人设写进去了；性别年龄/身份/关系/功能这几格在卡上照着补。`
    : `新角色「${name || created.id}」已建卡（${role}）。`;
}

// ── 文风起草卡（c-style-quant-retire-draft-style）────────────────────
/** style_draft 卡 → 可写字段集（有值不覆盖）：三区带 keep 标记的组跳过——
 *  作家已写的内容不被卡面候选覆盖；护栏组（禁用词/句式/示范段）恒为增量，
 *  合并去重语义在写回端（可见链 handle / 后台 writeBackStyleFields）各自落地。 */
export function collectStyleDraftFields(payload: Record<string, unknown>): Record<string, unknown> {
  const keep = (payload.keep ?? {}) as Record<string, unknown>;
  const out: Record<string, unknown> = {};
  const role = String(payload.role ?? "").trim();
  if (!keep.role && role) out.role = role;
  const rules = Array.isArray(payload.rules) ? payload.rules.map(String).filter((x) => x.trim()) : [];
  if (!keep.rules && rules.length) out.rules = rules;
  const craft = Array.isArray(payload.craft) ? payload.craft.map(String).filter((x) => x.trim()) : [];
  if (!keep.craft && craft.length) out.craft = craft.slice(0, 8);
  const banned = Array.isArray(payload.banned) ? payload.banned.map(String).filter((x) => x.trim()) : [];
  if (banned.length) out.banned = banned;
  const tics = Array.isArray(payload.tics) ? payload.tics : [];
  if (tics.length) out.tics = tics;
  const samples = Array.isArray(payload.samples) ? payload.samples.map(String).filter((x) => x.trim()) : [];
  if (samples.length) out.styleSamples = samples;
  return out;
}

/** 文风起草卡后台写回兜底（文风面板未开）：GET 现值合并后 PUT 整卡——
 *  文风 KV 是整文件覆盖语义，盲写会把作者其他键洗掉。护栏组合并去重
 *  （面板 adoptKb 同口径），三区整组替换（collect 已滤掉有值组）。 */
export async function writeBackStyleFields(
  projectId: string,
  fields: Record<string, unknown>,
): Promise<string> {
  const { api } = await import("@/lib/api");
  const cur = (await api.get(`/novels/${projectId}/settings/style`)) as Record<string, unknown> | null;
  const data: Record<string, unknown> = { ...(cur ?? {}) };
  const dedupe = (items: string[]): string[] => {
    const seen = new Set<string>();
    const out: string[] = [];
    for (const raw of items) {
      const v = String(raw ?? "").trim();
      if (v && !seen.has(v)) {
        seen.add(v);
        out.push(v);
      }
    }
    return out;
  };
  if (typeof fields.role === "string" && fields.role.trim()) data.role = fields.role.trim();
  if (Array.isArray(fields.rules) && fields.rules.length) data.rules = fields.rules;
  if (Array.isArray(fields.craft) && fields.craft.length) data.craft = fields.craft.slice(0, 8);
  if (Array.isArray(fields.banned) && fields.banned.length) {
    const existing = Array.isArray(cur?.banned_words) ? (cur?.banned_words as unknown[]).map(String) : [];
    data.banned_words = dedupe([...existing, ...(fields.banned as string[])]).slice(0, 100);
  }
  if (Array.isArray(fields.tics) && fields.tics.length) {
    const existing = Array.isArray(cur?.tic_patterns) ? (cur?.tic_patterns as Array<Record<string, unknown>>) : [];
    const seen = new Set(existing.map((t) => String(t?.pattern ?? "").trim()).filter(Boolean));
    const add = (fields.tics as Array<Record<string, unknown>>).filter((t) => {
      const k = String(t?.pattern ?? "").trim();
      if (!k || seen.has(k)) return false;
      seen.add(k);
      return true;
    });
    data.tic_patterns = [...existing, ...add].slice(0, 20);
  }
  if (Array.isArray(fields.styleSamples) && fields.styleSamples.length) {
    const existing = Array.isArray(cur?.style_samples) ? (cur?.style_samples as unknown[]).map(String) : [];
    data.style_samples = dedupe([...existing, ...(fields.styleSamples as string[])]).slice(0, 6);
  }
  await api.put(`/novels/${projectId}/settings/style`, data);
  const n =
    (fields.role ? 1 : 0) +
    (Array.isArray(fields.rules) ? fields.rules.length : 0) +
    (Array.isArray(fields.craft) ? fields.craft.length : 0) +
    (Array.isArray(fields.banned) ? fields.banned.length : 0) +
    (Array.isArray(fields.tics) ? fields.tics.length : 0) +
    (Array.isArray(fields.styleSamples) ? fields.styleSamples.length : 0);
  return `已写进文风 ${n} 条并保存——切回文风面板就能看到（你已写的内容没动）。`;
}
