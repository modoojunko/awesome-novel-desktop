// CardBody——产物卡体（按 kind 渲染 payload；c-agent-chat-memory 批1 自 ChatDock
// 原样抽出：ChatDock 退役后卡面由 Aui2Dock 的 cardConfig 继续消费，视觉零变化）。
import type React from "react";

import { COST_SENTENCES, costAnchor, vocabLabel } from "@/lib/genreVocab";

/** 已知键的中文标签（通用兜底渲染用；未收录键回退原键名）。 */
const GENERIC_LABELS: Record<string, string> = {
  directions: "剧情方向", versions: "剧情清单", plans: "本卷走法", branches: "支线候选",
  candidates: "候选", items: "清单", entry: "进场", exit: "退场", beat: "拍点",
  who: "谁", place: "地点", moves: "走向", spine: "主轴", conflict: "冲突",
  ending: "结局", focus: "侧重", focus_axis: "侧重轴", antagonist_type: "反派类型",
  axis: "轴", stage: "阶段", grade: "评级", note: "备注", summary: "概要",
  characters: "角色", name: "名", synopsis: "梗概", label: "标签", hints: "提示",
  rows: "逐段盘点", verdict: "判定", echo: "段落原文", role: "角色",
  persona: "人设", duty: "差事", entrance: "进场", exit_note: "退场",
  checks: "自检", warnings: "提醒", diff: "差异", one_liner: "一句话",
  constraints_used: "写法约束", value: "内容", theme: "题材", sub_genre: "子类",
  reason: "理由", fullstory: "全书走向", scene: "结局画面", hero: "主角终态", tone: "基调",
};

/** 设定字段 → 人话标签（设定卡主键是 stype/field，不能再露 value 裸键）。 */
const SETTINGS_FIELD_LABELS: Record<string, string> = {
  core_promise: "主要看什么 · 标签",
  promise_note: "主要看什么",
  forbidden_list: "绝对禁止",
  cost_ratio: "吃苦指数",
  battlefield: "本小说斗什么",
  theme: "题材",
  sub_genre: "子类",
  synopsis: "简介",
  no_power: "现实向开关",
  stage: "世界舞台",
  power: "力量体系",
  cost: "力量的代价",
  history: "历史与旧账",
  factions: "势力",
  constraints: "世界铁律",
  extra: "更多世界细节",
  arc: "主线",
};

function genericLabel(k: string): string {
  return GENERIC_LABELS[k] ?? k;
}

/** 行内 markdown 渲染（12-08 boss：卡内文字无样式，按 markdown 渲染）。
 *  只认 **粗体** 与 `行内码`，其余逐字保留——LLM 文风草稿正文里的轻量
 *  强调语法照样式上屏。React 文本节点天然转义，不经 dangerouslySetInnerHTML，
 *  卡面无 XSS 面。 */
export function mdInline(text: string): React.ReactNode[] {
  const parts = text.split(/(\*\*[^*]+\*\*|`[^`]+`)/g);
  const out: React.ReactNode[] = [];
  parts.forEach((part, i) => {
    if (!part) return;
    if (i % 2 === 1) {
      if (part.startsWith("**")) out.push(<strong key={i}>{part.slice(2, -2)}</strong>);
      else out.push(<code key={i}>{part.slice(1, -1)}</code>);
    } else {
      out.push(part);
    }
  });
  return out;
}

/** 块级 markdown 渲染（12-08 P2：cd-settings/cd-pre 两分支的 LLM 长文本同款
 *  「无样式」病）。空行分段；连续 `1.`／`1、` 开头行收进有序列表、`-`/`*`/`•`
 *  开头行收进无序列表（标记要求后随空白，避免吃掉「1.1」这类小数）；其余整段
 *  走 mdInline，段内换行靠容器 pre-wrap 保留。React 文本节点天然转义。 */
export function mdBlocks(text: string): React.ReactNode[] {
  const lines = text.replace(/\r\n?/g, "\n").split("\n");
  const out: React.ReactNode[] = [];
  let para: string[] = [];
  let list: { ordered: boolean; items: string[]; start?: number } | null = null;
  const flushPara = () => {
    if (para.length) {
      out.push(<p key={`b${out.length}`}>{mdInline(para.join("\n"))}</p>);
      para = [];
    }
  };
  const flushList = () => {
    if (!list) return;
    const Tag = list.ordered ? "ol" : "ul";
    // 保留原始起始编号（CommonMark 同款 start 属性）——「1998、冬天的事」
    // 这类行不吃掉年份，连续 3/4/5 也照原序号渲染
    const extra = list.ordered && list.start != null && list.start !== 1 ? { start: list.start } : {};
    out.push(
      <Tag key={`b${out.length}`} className="cd-md-list" {...extra}>
        {list.items.map((item, i) => (
          <li key={i}>{mdInline(item)}</li>
        ))}
      </Tag>,
    );
    list = null;
  };
  for (const raw of lines) {
    const line = raw.trim();
    if (!line) {
      flushPara();
      flushList();
      continue;
    }
    // 「1. 」要求标记后显式空白（不吃 "1.1" 小数）；「1、」顿号无需空格
    const ord = line.match(/^(\d+)\.\s+(.+)$/) ?? line.match(/^(\d+)、\s*(.+)$/);
    const unord = line.match(/^[-*•]\s+(.+)$/);
    if (ord) {
      flushPara();
      if (list && !list.ordered) flushList();
      if (!list) list = { ordered: true, items: [], start: Number(ord[1]) };
      list.items.push(ord[2]);
      continue;
    }
    if (unord) {
      flushPara();
      if (list && list.ordered) flushList();
      if (!list) list = { ordered: false, items: [] };
      list.items.push(unord[1]);
      continue;
    }
    flushList();
    para.push(line);
  }
  flushPara();
  flushList();
  return out;
}

function genericValue(v: unknown): string {
  if (v == null) return "";
  if (typeof v === "string") return v.trim();
  if (typeof v === "number" || typeof v === "boolean") return String(v);
  try {
    return JSON.stringify(v).slice(0, 120);
  } catch {
    return String(v);
  }
}

/** 未知 payload 的结构化人话渲染：字符串字段逐行、对象字段展开一层、
 *  列表逐条编号。全部为空/噪音时返回 null（不渲染空卡）。 */
function renderGenericPayload(data: Record<string, unknown>): React.ReactNode | null {
  const NOISE = new Set(["ok", "act", "source", "pacing_fingerprint", "is_final", "why_not_old"]);
  const entries = Object.entries(data).filter(
    ([k, v]) => !NOISE.has(k) && !(k in GENERIC_LABELS && k === "diff") && v != null &&
      !(Array.isArray(v) && v.length === 0) &&
      (typeof v !== "object" || JSON.stringify(v) !== "{}"),
  );
  const out: React.ReactNode[] = [];
  let n = 0;
  for (const [k, v] of entries) {
    const label = genericLabel(k);
    if (typeof v === "string" || typeof v === "number" || typeof v === "boolean") {
      const t = genericValue(v);
      if (t) {
        n += 1;
        out.push(
          <div key={k} className="cd-draft-row">
            <b>{label}</b>
            <span>{_clip(t, 300)}</span>
          </div>,
        );
      }
    } else if (Array.isArray(v)) {
      const objs = v.filter((x) => x && typeof x === "object");
      if (objs.length) {
        n += 1;
        out.push(
          <div key={k} className="cd-generic-list">
            <b>{label}</b>
            {objs.map((item, i) => {
              const fields = Object.entries(item as Record<string, unknown>).filter(
                ([ik, iv]) => !NOISE.has(ik) && genericValue(iv),
              );
              return (
                <div key={i} className="cd-generic-item">
                  <b>
                    {label}
                    {String(i + 1)}
                  </b>
                  {fields.map(([ik, iv]) => (
                    <div key={ik} className="cd-draft-row">
                      <b>{genericLabel(ik)}</b>
                      <span>{_clip(genericValue(iv), 160)}</span>
                    </div>
                  ))}
                </div>
              );
            })}
          </div>,
        );
      } else {
        const strs = v.map((x) => genericValue(x)).filter(Boolean);
        if (strs.length) {
          n += 1;
          out.push(
            <div key={k} className="cd-generic-list">
              <b>{label}</b>
              {strs.map((t, i) => (
                <div key={i}>
                  {_clip(t, 160)}
                </div>
              ))}
            </div>,
          );
        }
      }
    } else if (typeof v === "object") {
      const fields = Object.entries(v as Record<string, unknown>).filter(
        ([ik, iv]) => !NOISE.has(ik) && genericValue(iv),
      );
      if (fields.length) {
        n += 1;
        out.push(
          <div key={k} className="cd-generic-list">
            <b>{label}</b>
            {fields.map(([ik, iv]) => (
              <div key={ik} className="cd-draft-row">
                <b>{genericLabel(ik)}</b>
                <span>{_clip(genericValue(iv), 160)}</span>
              </div>
            ))}
          </div>,
        );
      }
    }
  }
  return n > 0 ? out : null;
}

export function _clip(text: string, budget: number): string {
  if (text.length <= budget) return text;
  return `${text.slice(0, budget - 1)}…`;
}

/** 产物卡体：按 cardKind 渲染 payload 摘要（struct/text/report/pick/gate）。 */
export function CardBody({ kind, payload }: { kind: string; payload: unknown }) {
  const data = (payload ?? {}) as Record<string, unknown>;
  if (kind === "report") {
    const groups = (data.report as { name: string; items: { status: string; text: string }[] }[] | undefined) ?? [];
    return (
      <div className="cd-report">
        {groups.map((g) => (
          <div key={g.name} className="cd-report-g">
            <b>{g.name}</b>
            <ul>
              {g.items.map((it, i) => (
                <li key={i} className={`cd-st-${it.status}`}>
                  {it.text}
                </li>
              ))}
            </ul>
          </div>
        ))}
        {groups.length === 0 && <p className="cd-dim">（报告为空）</p>}
      </div>
    );
  }
  if (kind === "pick") {
    const candidates = (data.candidates as { name: string; rationale: string }[] | undefined) ?? [];
    return (
      <ul className="cd-pick">
        {candidates.map((c) => (
          <li key={c.name}>
            <b>{c.name}</b>
            <span className="cd-dim"> — {c.rationale}</span>
          </li>
        ))}
      </ul>
    );
  }
  if (kind === "struct" && Array.isArray(data.characters)) {
    const characters = data.characters as { name: string; role: string; persona: string; origin_note?: string; origin?: string }[];
    return (
      <div>
        {characters.map((c) => (
          <div key={c.name} className="cd-char">
            <b>
              {c.name}
              {c.origin === "divergent" && <span className="cd-badge">草案·发散</span>}
            </b>
            <span className="cd-dim">（{c.role}）</span>
            <p>{c.persona}</p>
            {c.origin_note && <p className="cd-anchor">锚点：{c.origin_note}</p>}
          </div>
        ))}
      </div>
    );
  }
  // 文风起草卡（draft_style，c-style-quant-retire-draft-style）：六组候选逐组渲染；
  // keep 标记组＝作者已写，卡面标注「保留现值」——采纳只补空区，不覆盖已有内容。
  // 12-08 boss：条目正文按 markdown 渲染——rules/craft/tics/samples 逐条成行
  // （真 ol/ul 列表，不再 join 成字墙），行内 **粗体**/`code` 走 mdInline。
  if (kind === "style_draft") {
    const keep = (data.keep ?? {}) as Record<string, unknown>;
    const rules = Array.isArray(data.rules) ? (data.rules as unknown[]).map(String).filter((x) => x.trim()) : [];
    const craft = Array.isArray(data.craft) ? (data.craft as unknown[]).map(String).filter((x) => x.trim()) : [];
    const banned = Array.isArray(data.banned) ? (data.banned as unknown[]).map(String).filter((x) => x.trim()) : [];
    const tics = Array.isArray(data.tics) ? (data.tics as Array<Record<string, unknown>>) : [];
    const samples = Array.isArray(data.samples) ? (data.samples as unknown[]).map(String).filter((x) => x.trim()) : [];
    const role = String(data.role ?? "").trim();
    return (
      <div className="cd-draft" data-testid="style-draft-card">
        {role && (
          <div className="cd-draft-row">
            <b>叙事身份{keep.role ? "（保留现值）" : ""}</b>
            <span>{mdInline(role)}</span>
          </div>
        )}
        {rules.length > 0 && (
          <div className="cd-draft-row">
            <b>硬约束{keep.rules ? "（保留现值）" : ""}</b>
            <ol className="cd-md-list">
              {rules.map((r, i) => (
                <li key={i}>{mdInline(r.trim())}</li>
              ))}
            </ol>
          </div>
        )}
        {craft.length > 0 && (
          <div className="cd-draft-row">
            <b>描写手法{keep.craft ? "（保留现值）" : ""}</b>
            <ol className="cd-md-list">
              {craft.map((r, i) => (
                <li key={i}>{mdInline(r.trim())}</li>
              ))}
            </ol>
          </div>
        )}
        {banned.length > 0 && (
          <div className="cd-draft-row">
            <b>禁用词</b>
            <span>{banned.join("、")}</span>
          </div>
        )}
        {tics.length > 0 && (
          <div className="cd-draft-row">
            <b>句式规则</b>
            <ul className="cd-md-list">
              {tics.map((t, i) => {
                const o = t ?? {};
                const name = String(o.name ?? "").trim();
                const pattern = String(o.pattern ?? "").trim();
                const text = name ? `${name}：${pattern}` : pattern;
                return text ? <li key={i}>{mdInline(text)}</li> : null;
              })}
            </ul>
          </div>
        )}
        {samples.length > 0 && (
          <div className="cd-draft-row">
            <b>示范段（只学笔法，专名禁入）</b>
            <ol className="cd-md-list cd-md-samples">
              {samples.map((t, i) => (
                <li key={i}>{mdInline(_clip(t.trim(), 80))}</li>
              ))}
            </ol>
          </div>
        )}
        <p className="cd-dim">采纳只补空区——你已写的内容不覆盖；觉得哪条不对，在对话里说我重出。</p>
      </div>
    );
  }
  // 角色草案确认卡（draft_character）：字段化＋确认·建卡（作家点确认才调建卡）
  if (data.character_draft) {
    const d = data.character_draft as Record<string, string>;
    const rows: [string, string][] = [
      ["名字", d.name ?? ""],
      ["性别年龄", d.gender_age ?? ""],
      ["身份背景", d.identity ?? ""],
      ["与现有角色关系", d.relation ?? ""],
      ["剧情功能", d.function ?? ""],
      ["性格特质", d.personality ?? ""],
    ];
    return (
      <div className="cd-draft" data-testid="char-draft-card">
        {rows
          .filter(([, v]) => v)
          .map(([k, v]) => (
            <div key={k} className="cd-draft-row">
              <b>{k}</b>
              <span>{v}</span>
            </div>
          ))}

      </div>
    );
  }
  // 章纲补全卡（settings_og_fill）：fills 逐项字段化。
  // 12-08 P1（审计实锤）：后端 _sanitize_fills 把 characters/changes/prohibitions
  // 收成列表——旧渲染 JSON.stringify 整串上卡＝裸 JSON（2026-11-16 红线同款漏网），
  // 改逐条成行；标量键走 mdInline。
  if (data.fills && typeof data.fills === "object") {
    const fills = data.fills as Record<string, unknown>;
    const LABELS: Record<string, string> = {
      // 逐字对齐章纲页格名（与后端 _GAP_LABELS 同步）：prohibitions=禁止事项、
      // mood=主情绪（「必须维持悬念/阶段」是两代前的页面叫法）。
      summary: "一句话概要", characters: "出场角色", changes: "必须完成的变化",
      prohibitions: "禁止事项", mood: "主情绪",
    };
    return (
      <div className="cd-draft">
        {Object.entries(fills).map(([k, v]) => {
          const label = LABELS[k] ?? k;
          if (Array.isArray(v)) {
            const items = v.map((x) => String(x ?? "").trim()).filter(Boolean);
            if (!items.length) return null;
            return (
              <div key={k} className="cd-draft-row">
                <b>{label}</b>
                <ol className="cd-md-list">
                  {items.map((item, i) => (
                    <li key={i}>{mdInline(item)}</li>
                  ))}
                </ol>
              </div>
            );
          }
          const text = typeof v === "string" ? v.trim() : "";
          if (!text) return null;
          return (
            <div key={k} className="cd-draft-row">
              <b>{label}</b>
              <span>{mdInline(text)}</span>
            </div>
          );
        })}
        <p className="cd-dim">采纳后写进章纲并保存；到章纲页核对。</p>
      </div>
    );
  }
  // 设定字段卡（settings_genre_* / write_settings_field 产物）：按字段中文名渲染。
  // c-agent-genre-pick：01 题材目录卡单独走「题材/子类/理由」，其余字段也不再露裸 value。
  if (data.stype != null && data.field != null) {
    const field = String(data.field);
    if (field === "catalog") {
      const v = (data.value ?? {}) as Record<string, unknown>;
      const theme = String(v.theme ?? "").trim();
      const sub = String(v.sub_genre ?? "").trim();
      const note = String(v.note ?? "").trim();
      return (
        <div className="cd-draft" data-testid="genre-pick-card">
          <div className="cd-draft-row">
            <b>题材</b>
            <span>{theme || "（未定）"}</span>
          </div>
          {sub ? (
            <div className="cd-draft-row">
              <b>子类</b>
              <span>{sub}</span>
            </div>
          ) : null}
          {note ? (
            <div className="cd-draft-row">
              <b>理由</b>
              <span>{_clip(note, 300)}</span>
            </div>
          ) : null}
        </div>
      );
    }
    // 主线卡（draft/calibrate）单独成行：draft＝全景+结局，calibrate＝结局三问+说明。
    // 不能走下面的 value/note 通用口——校准卡没有 value/text 正文键，只有 note，
    // 三问会被「备注」挡住看不见（review P2：作家等于盲采纳）。
    if (field === "arc") {
      const v = (data.value ?? {}) as Record<string, unknown>;
      const ending = (
        v.ending && typeof v.ending === "object" ? v.ending : v
      ) as Record<string, unknown>;
      const arcRows: [string, string][] = [];
      const fullstory = String(v.fullstory ?? "").trim();
      if (fullstory) arcRows.push(["全书走向", fullstory]);
      for (const [key, label] of [
        ["scene", "结局画面"],
        ["hero", "主角终态"],
        ["tone", "基调"],
      ] as const) {
        const text = String(ending[key] ?? "").trim();
        if (text) arcRows.push([label, text]);
      }
      const note = String(v.note ?? "").trim();
      if (note) arcRows.push(["备注", note]);
      const used = Array.isArray(v.constraints_used)
        ? (v.constraints_used as unknown[]).map(String).filter(Boolean)
        : [];
      if (used.length) arcRows.push(["写法约束", used.join("；")]);
      const warnings = Array.isArray(v.name_warnings)
        ? (v.name_warnings as unknown[]).map(String).filter(Boolean)
        : [];
      if (warnings.length) arcRows.push(["名册外专名", warnings.join("、")]);
      if (arcRows.length) {
        return (
          <div className="cd-draft">
            {arcRows.map(([k, val]) => (
              <div key={k} className="cd-draft-row">
                <b>{k}</b>
                <span>{_clip(val, 300)}</span>
              </div>
            ))}
          </div>
        );
      }
    }
    const label = SETTINGS_FIELD_LABELS[field] ?? field;
    const value = data.value;
    const rows: [string, string][] = [];
    // 04 吃苦指数：数值配标尺例句（costAnchor→锚点句）——光一个「7」没有尺度感
    // （2026-12-06 真机实锤）。
    if (field === "cost_ratio") {
      const n = Number(value);
      if (Number.isFinite(n) && n > 0) {
        return (
          <div className="cd-draft">
            <div className="cd-draft-row">
              <b>{SETTINGS_FIELD_LABELS.cost_ratio}</b>
              <span>{`${n} 分（1 最轻、10 最重）→ ${COST_SENTENCES[costAnchor(n)]}`}</span>
            </div>
          </div>
        );
      }
    }
    if (value && typeof value === "object" && !Array.isArray(value)) {
      const v = value as Record<string, unknown>;
      const main = v.value ?? v.text ?? v.draft ?? "";
      const note = v.note ?? v.remark ?? "";
      if (main !== "") rows.push([label, String(main)]);
      if (note !== "") rows.push(["备注", String(note)]);
    } else if (Array.isArray(value)) {
      // 候选逐条成行：词表 tagId 先翻中文（vocabLabel——模型产出常是裸 id，
      // 连排成一坨「forbidden:xxx、forbidden:yyy」＝裸英文墙，2026-12-06 真机实锤）；
      // 自定义 text/value 优先于词表翻译；未知 id 原样保留（不静默吞）。
      const items = value
        .map((x): string => {
          if (x && typeof x === "object") {
            const o = x as Record<string, unknown>;
            const custom = String(o.text ?? o.value ?? "").trim();
            const tag = String(o.tagId ?? "").trim();
            const head = custom || (tag ? vocabLabel(tag) : "");
            const note = String(o.note ?? "").trim();
            if (head && note) return `${head}（${note}）`;
            return head || note;
          }
          return vocabLabel(String(x ?? "").trim());
        })
        .filter(Boolean);
      items.forEach((text, i) => rows.push([`候选 ${i + 1}`, text]));
    } else if (value != null) {
      rows.push([label, String(value)]);
    }
    if (rows.length) {
      return (
        <div className="cd-draft">
          {rows.map(([k, v]) => (
            <div key={k} className="cd-draft-row">
              <b>{k}</b>
              <span>{_clip(v, 300)}</span>
            </div>
          ))}
        </div>
      );
    }
  }
  // 世界观条目卡（draft_worldbuilding 的 kv/faction 产物）：逐条「名目＋内容」。
  // 不走通用数组兜底——那会把条目显示成「0/1」编号，kv 行的 key 还会露成英文键
  // （review P2：条目形状是面板 chips 在本版首次产出的卡）。
  if (data.topic != null && Array.isArray(data.value) && data.value.length > 0) {
    const entryRows = data.value.filter(
      (x): x is Record<string, unknown> => !!x && typeof x === "object",
    );
    if (entryRows.length) {
      return (
        <div className="cd-draft">
          {entryRows.map((row, i) => {
            const name = String(row.name ?? row.key ?? "").trim();
            const detail = String(row.note ?? row.value ?? "").trim();
            return (
              <div key={i} className="cd-draft-row">
                <b>{name || `第 ${i + 1} 条`}</b>
                {detail ? <span>{_clip(detail, 300)}</span> : null}
              </div>
            );
          })}
        </div>
      );
    }
  }
  // 设定字段 AI 卡（settings_* 工具）：字符串值走块级 markdown 渲染（12-08 P2，
  // 类名 cd-md 渲染曾是纯文本——**粗体**/编号列表不上样式）；对象值走通用人话渲染
  // （禁 JSON.stringify 上对话框——boss 红线 2026-11-16，简介卡 result 曾整段裸 JSON）
  if (data.value != null || data.result != null) {
    const body = data.value != null ? data.value : data.result;
    if (typeof body === "string") {
      const blocks = mdBlocks(body);
      return blocks.length ? <div className="cd-md cd-settings">{blocks}</div> : null;
    }
    const generic = renderGenericPayload(body as Record<string, unknown>);
    if (generic) {
      return <div className="cd-md cd-settings">{generic}</div>;
    }
    return null;
  }
  // 卷纲草稿（draft_volume_expand 卡）：字段化渲染，禁裸 JSON
  if (data.draft && typeof data.draft === "object") {
    const d = data.draft as Record<string, unknown>;
    const rows: [string, unknown][] = [
      ["卷名", d.name],
      ["主旨", d.summary],
      ["核心冲突", d.conflict],
      ["卷末", d.ending],
      ["对手线", d.antagonist_line],
      ["章节目标", d.chapter_target],
    ];
    return (
      <div className="cd-draft">
        {rows
          .filter(([, v]) => v != null && String(v).trim())
          .map(([k, v]) => (
            <div key={k} className="cd-draft-row">
              <b>{k}</b>
              <span>{String(v)}</span>
            </div>
          ))}
        {Array.isArray(d.plants) && d.plants.length > 0 && (
          <p className="cd-dim">埋设 {d.plants.length} 条 · 揭示 {Array.isArray(d.reveals) ? d.reveals.length : 0} 条</p>
        )}
      </div>
    );
  }
  // text/其余：分段正文
  const diff = data.diff as { one_liner?: string[] } | undefined;
  if (Array.isArray(diff?.one_liner)) {
    return (
      <ol className="cd-lines">
        {(diff?.one_liner ?? []).map((l, i) => (
          <li key={i}>{l}</li>
        ))}
      </ol>
    );
  }
  // 人话 draft（收编工具产卡：推演/抽卡/盘点/伏笔）——禁裸 JSON 上对话（boss 红线）。
  // 12-08 P2：走块级 markdown 渲染（推演/复盘是 "\n".join 行文本，列表/分段上样式）
  if (typeof data.draft === "string" && data.draft.trim()) {
    return <div className="cd-pre">{mdBlocks(_clip(data.draft, 1200))}</div>;
  }
  // 通用兜底：未知 payload 走结构化人话渲染（中文标签＋列表/条目展开），
  // 禁 JSON.stringify——程序文案不上对话框（boss 红线 2026-11-16）
  const generic = renderGenericPayload(data);
  if (generic) {
    return <div className="cd-generic">{generic}</div>;
  }
  const text = typeof payload === "string" ? payload : "";
  return text ? <p className="cd-pre">{_clip(text, 900)}</p> : null;
}
