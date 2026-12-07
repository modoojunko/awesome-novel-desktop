// 文风设定（单表单，c-style-quant-retire-draft-style）：全书文风基础——
//   三区（叙事身份必填/硬约束/描写手法题材预填删改）＋禁用词/句式＋示范段一页平铺。
//   量化参数（蒸馏）与例句组退役：六行基线无回验闭环（提示词里已随蒸馏下线），
//   few-shot 杠杆由示范段独占；文风起草改走助手 draft_style 产物卡（过目采纳）。
//
// 契约要点：
//   · 撤并键（possible_mistakes/narrator_role/tone/few_shot_examples）零写回——
//     save() payload 白名单只带 role/rules/craft；归一与迁移在后端 put_style 边界
//   · 禁用词收编（banned-words-into-style）：禁用词（≤100）与句式规则（≤20）两个
//     折叠组，提示词/体检单源取本卡（蒸馏并入来源已随蒸馏退役）
//   · 按题材填文风（c-style-kb-fill）：知识库草稿 → 勾选卡 → 采纳（applyStylePatch
//     可见写回＋落表保存）；draft_style 卡走同一采纳链（visibleRegistry 注册见 SettingsView）

import {
  forwardRef,
  useCallback,
  useEffect,
  useImperativeHandle,
  useMemo,
  useRef,
  useState,
} from "react";
import { api } from "@/lib/api";
import { useDirtyState } from "@/hooks/useDirtyState";
import { AutoWriteSkippedError, FieldNotVisibleError, useAssistantFieldFill } from "@/hooks/useAssistantFieldFill";
import { useSerialSave } from "@/hooks/useSerialSave";
import { Cfg, ListEditor, type SettingSaveHandle } from "./FormField";
import { Ico, P } from "@/components/icons";
import type { ChangeReceiptState } from "./ChangeReceipt";
import { styleKbApi } from "@/lib/styleApi";
import type { StyleKbDraft } from "@/lib/styleApi";
import AiCardModal from "./AiCardModal";
import { toast } from "@/lib/toast";

interface Props {
  projectId: string;
  /** 设定面板统一契约键（settings router key）；本面板读写 /settings/style（量化 KV 已随蒸馏退役） */
  settingKey: string;
  /** P2-1：脏状态回调（未保存修改时 true），父组件切换面板前据此确认 */
  onDirtyChange?: (dirty: boolean) => void;
  /** 面板脚回执（采纳/重置类一触即变；经 SettingsView 的 ChangeReceiptBar 渲染） */
  onReceiptChange?: (r: ChangeReceiptState | null) => void;
}

export interface StylePanelHandle extends SettingSaveHandle {
  /** dock open 芯片分发（c-style-dock-chips）：kb＝按题材填文风勾选卡 */
  runAi?: (key: string) => Promise<void>;
  /** 助手产物卡批量写回（c-style-quant-retire-draft-style）：SettingsView style
   *  聚合目标注册用。三区做「有值不覆盖」裁决（keep 组跳过），护栏组合并去重；
   *  返回回执文案（与后台写回文案同款口径）。 */
  applyAssistantFields?: (fields: Record<string, unknown>) => Promise<string>;
}

const CHECK_PATH = "M5 13l4 4L19 7";

/** 句式规则（banned-words-into-style：自原 AntiAiSettingForm 整体搬入，接 maxItems） */
interface TicPattern {
  pattern: string;
  name: string;
  threshold: number;
  severity: string;
  description: string;
}

const EMPTY_TIC: TicPattern = { pattern: "", name: "", threshold: 3, severity: "medium", description: "" };

function toTics(v: unknown): TicPattern[] {
  if (!Array.isArray(v)) return [];
  return v
    .map((p): TicPattern => {
      const o = (p ?? {}) as Record<string, unknown>;
      return {
        pattern: String(o.pattern ?? ""),
        name: String(o.name ?? ""),
        threshold: typeof o.threshold === "number" && o.threshold >= 1 ? o.threshold : 3,
        severity: o.severity === "high" || o.severity === "low" ? o.severity : "medium",
        description: String(o.description ?? ""),
      };
    })
    .filter((p) => p.pattern.trim() !== "");
}

/** 保序去重（按原文，去首尾空白）——知识库导入合并护栏用 */
function _dedupeText(items: string[]): string[] {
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
}

/** 句式规则合并：按 pattern 去重，保留书内已有条目的阈值/说明 */
function _mergeTics(cur: TicPattern[], picked: StyleKbDraft["tic_patterns"]): TicPattern[] {
  const seen = new Set(cur.map((t) => t.pattern.trim()).filter(Boolean));
  const out = [...cur];
  for (const t of picked) {
    const pattern = String(t.pattern ?? "").trim();
    if (!pattern || seen.has(pattern)) continue;
    seen.add(pattern);
    out.push({
      pattern,
      name: String(t.name ?? "").trim(),
      threshold: t.threshold >= 1 ? t.threshold : 3,
      severity: t.severity === "high" || t.severity === "low" ? t.severity : "medium",
      description: String(t.description ?? "").trim(),
    });
  }
  return out.slice(0, 20);
}

/** 按题材填文风（c-style-kb-fill）：弹窗里的一组候选（勾选 + 组头全选/全不选）。
 *  max：表单落表上限（如描写手法 8 条）——到顶后未勾项禁用；全选只勾前 max 条。 */
function KbPickGroup({
  title,
  items,
  selected,
  max,
  onToggle,
  onToggleAll,
}: {
  title: string;
  items: string[];
  selected: number[];
  max?: number;
  onToggle: (i: number) => void;
  onToggleAll: () => void;
}) {
  const capped = max !== undefined && selected.length >= max;
  return (
    <section style={{ margin: "0 0 14px" }}>
      <div style={{ display: "flex", alignItems: "baseline", gap: 8, margin: "0 0 4px" }}>
        <b style={{ fontSize: 13 }}>{title}</b>
        <span style={{ fontSize: 11.5, color: "var(--muted)" }}>
          已勾 {selected.length}/{items.length}
          {max !== undefined ? `（最多 ${max} 条）` : ""}
        </span>
        <button
          type="button"
          className="text-btn gray"
          style={{ marginLeft: "auto", fontSize: 11.5 }}
          onClick={onToggleAll}
        >
          {selected.length === items.length ? "全不选" : "全选"}
        </button>
      </div>
      {items.map((text, i) => (
        <label
          key={i}
          style={{
            display: "flex",
            gap: 8,
            alignItems: "flex-start",
            padding: "3px 0",
            fontSize: 12.5,
            lineHeight: 1.65,
            cursor: "pointer",
          }}
        >
          <input
            type="checkbox"
            checked={selected.includes(i)}
            disabled={capped && !selected.includes(i)}
            onChange={() => onToggle(i)}
            style={{ marginTop: 3, flex: "none" }}
          />
          <span>{text}</span>
        </label>
      ))}
    </section>
  );
}

/** 句式规则编辑器：首行 句式名/严重度/阈值/删除 ＋ 正则 pattern（mono）＋ 修复说明 */
function TicPatternEditor({ items, onChange }: { items: TicPattern[]; onChange: (v: TicPattern[]) => void }) {
  const update = (i: number, patch: Partial<TicPattern>) => {
    const n = [...items];
    n[i] = { ...(n[i] || EMPTY_TIC), ...patch };
    onChange(n);
  };
  return (
    <div data-od-id="list-tic-patterns">
      {items.length === 0 && <p className="sub-empty">暂无句式规则 · 点下方添加</p>}
      {items.map((item, i) => (
        <div className="sub-block" key={i}>
          <div className="sub-row tics">
            <input
              className="input"
              value={item.name}
              onChange={(e) => update(i, { name: e.target.value })}
              placeholder="句式名，如：不是而是句式"
            />
            <select
              className="input"
              value={item.severity}
              onChange={(e) => update(i, { severity: e.target.value })}
            >
              <option value="high">高</option>
              <option value="medium">中</option>
              <option value="low">低</option>
            </select>
            <input
              className="input num"
              type="number"
              min={1}
              value={item.threshold}
              onChange={(e) => update(i, { threshold: Math.max(1, Number(e.target.value) || 1) })}
              title="单章出现次数阈值"
            />
            <button
              className="icon-btn"
              type="button"
              title="删除本条"
              onClick={() => onChange(items.filter((_, j) => j !== i))}
            >
              <Ico d={P.trash} sw={1.7} />
            </button>
          </div>
          <input
            className="input mono"
            value={item.pattern}
            onChange={(e) => update(i, { pattern: e.target.value })}
            placeholder="正则 pattern，如：不是[^，。]{1,20}(而是|是)"
          />
          <input
            className="input"
            value={item.description}
            onChange={(e) => update(i, { description: e.target.value })}
            placeholder="修复说明（可选）：命中后如何改写"
          />
        </div>
      ))}
      {items.length < 20 && (
        <button
          className="text-btn"
          type="button"
          data-od-id="btn-add-tic"
          onClick={() => onChange([...items, { ...EMPTY_TIC }])}
        >
          <Ico d={P.plus} sw={2} size={13} />
          添加句式规则
        </button>
      )}
      {items.length > 0 && <span className="opt li-cnt num">{items.length}/20 条</span>}
    </div>
  );
}

function checkResClass(res: string): string {
  if (res.includes("达标") || res.includes("同源")) return "ok";
  if (res.includes("风险") || res.includes("重复")) return "warn";
  return "miss";
}

const StyleSettingForm = forwardRef<StylePanelHandle, Props>(function StyleSettingForm(
  { projectId, settingKey: _settingKey, onDirtyChange, onReceiptChange },
  ref,
) {
  const [loading, setLoading] = useState(true);
  const [role, setRole] = useState("");
  const [rules, setRules] = useState<string[]>([""]);
  const [craft, setCraft] = useState<string[]>([""]);
  // 示范段（c-deconstruct-style-transfer）：拆书导入的成段原文，只读＋可删，无添加入口
  const [styleSamples, setStyleSamples] = useState<string[]>([]);
  // 禁用词收编（banned-words-into-style）：词表 ≤100／句式规则 ≤20，无占位空行
  const [banned, setBanned] = useState<string[]>([]);
  const [tics, setTics] = useState<TicPattern[]>([]);
  const [error, setError] = useState("");
  // 加载快照（首次 GET 的归一三区）——差异提示的 diff 基准
  const presetRef = useRef<{ role: string; rules: string[]; craft: string[] } | null>(null);

  // AI 出卡确认弹窗（c-settings-ai-confirm-modal）：按题材填文风勾选卡载体
  const [cardAction, setCardAction] = useState<"kb" | null>(null);
  const [cardOpen, setCardOpen] = useState(false);
  const [cardError, setCardError] = useState("");
  // 按题材填文风（c-style-kb-fill）：知识库草稿＋弹窗里的勾选。不调模型，独立在途互斥。
  const [kbOut, setKbOut] = useState<StyleKbDraft | null>(null);
  const [kbRoleText, setKbRoleText] = useState("");
  const [kbSel, setKbSel] = useState<{
    role: boolean;
    rules: number[];
    craft: number[];
    banned: number[];
    tics: number[];
    samples: number[];
  } | null>(null);
  const kbBusyRef = useRef(false);

  // styleSamples 也进脏判定：示范段可经「按题材填文风」单独改动，漏了会让切面板
  // 无提示丢改动（顺带修掉原本删示范段不变脏的旧缺口）
  const shape = useMemo(
    () => ({ role, rules, craft, banned, tics, styleSamples }),
    [role, rules, craft, banned, tics, styleSamples],
  );
  const { isDirty, snapshotLoaded, markSaved, getSnapshot } = useDirtyState(shape, onDirtyChange);

  useEffect(() => {
    let alive = true;
    setLoading(true);
    api.get(`/novels/${projectId}/settings/style`)
      .then((style) => {
        if (!alive) return;
        const roleN = String(style?.role ?? "");
        const rulesN: string[] = Array.isArray(style?.rules) ? style.rules.map(String) : [];
        const craftN: string[] = Array.isArray(style?.craft) ? style.craft.map(String) : [];
        const samplesN: string[] = Array.isArray(style?.style_samples)
          ? style.style_samples.map(String).filter(Boolean)
          : [];
        const bannedN: string[] = Array.isArray(style?.banned_words)
          ? style.banned_words.map(String).filter(Boolean)
          : [];
        const ticsN = toTics(style?.tic_patterns);
        setRole(roleN);
        setRules(rulesN.length ? rulesN : [""]);
        setCraft(craftN.length ? craftN : [""]);
        setStyleSamples(samplesN.slice(0, 6));
        setBanned(bannedN);
        setTics(ticsN);
        presetRef.current = { role: roleN, rules: rulesN, craft: craftN };
        snapshotLoaded({ role: roleN, rules: rulesN, craft: craftN, banned: bannedN, tics: ticsN });
      })
      .catch((e: Error) => {
        if (alive) setError(e.message || "加载失败");
      })
      .finally(() => {
        if (alive) setLoading(false);
      });
    return () => {
      alive = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId]);

  const publishReceipt = (r: ChangeReceiptState | null) => onReceiptChange?.(r);

  /** 采纳类动作：apply 后挂回执，撤销恢复快照（ChangeReceipt 语义）。 */
  const record = (text: string, apply: () => void, revert: () => void) => {
    apply();
    publishReceipt({
      text,
      undo: () => {
        revert();
        toast.success("已撤销，恢复采纳前内容");
      },
    });
  };

  async function handleSave(): Promise<boolean> {
    setError("");
    try {
      // 白名单 payload（撤并键零写回）：键外不带；禁用词/句式随卡保存；
      // 示范段仅非空携带（存量保存流程 payload 键集不变，c-deconstruct-style-transfer）
      await api.put(`/novels/${projectId}/settings/style`, {
        role: role.trim(),
        rules: rules.map((r) => r.trim()).filter(Boolean),
        craft: craft.map((c) => c.trim()).filter(Boolean).slice(0, 8),
        ...(styleSamples.length
          ? { style_samples: styleSamples.map((s) => s.trim()).filter(Boolean).slice(0, 6) }
          : {}),
        banned_words: banned.map((w) => w.trim()).filter(Boolean).slice(0, 100),
        tic_patterns: tics
          .filter((t) => t.pattern.trim() !== "")
          .map((t) => ({ ...t, name: t.name.trim(), description: t.description.trim() }))
          .slice(0, 20),
      });
      markSaved();
      publishReceipt(null);
      return true;
    } catch (e: unknown) {
      setError((e as Error).message || "保存失败");
      return false;
    }
  }

  const canConfirm = () => role.trim().length > 0;

  useImperativeHandle(
    ref,
    () => ({
      save: handleSave,
      canConfirm,
      markDirty: () => onDirtyChange?.(true),
      clearAi: () => {
        setCardAction(null);
        setCardOpen(false);
        setKbOut(null);
        setKbSel(null);
        publishReceipt(null);
      },
      runAi: async (key: string) => {
        if (key !== "kb") return;
        try {
          await openKbImport();
        } catch (e: unknown) {
          setCardOpen(false);
          toast.error((e as Error).message || "知识库没读出来，稍后再试");
        }
      },
      applyAssistantFields: async (fields: Record<string, unknown>) => {
        // 有值不覆盖裁决（spec style-draft）：三区带值的组跳过（卡侧 keep 已滤一道，
        // 这里再按表单现值兜一道——面板未保存的半稿也算「已写」）；护栏组合并去重。
        const patch: Record<string, unknown> = {};
        const skipped: string[] = [];
        const roleV = typeof fields.role === "string" ? fields.role.trim() : "";
        if (roleV) {
          if (role.trim()) skipped.push("叙事身份");
          else patch.role = roleV;
        }
        const rulesV = Array.isArray(fields.rules) ? fields.rules.map(String).filter(Boolean) : [];
        if (rulesV.length) {
          if (rules.map((r) => r.trim()).filter(Boolean).length) skipped.push("硬约束");
          else patch.rules = rulesV;
        }
        const craftV = Array.isArray(fields.craft) ? fields.craft.map(String).filter(Boolean) : [];
        if (craftV.length) {
          if (craft.map((c) => c.trim()).filter(Boolean).length) skipped.push("描写手法");
          else patch.craft = craftV;
        }
        if (Array.isArray(fields.banned) && fields.banned.length) {
          patch.banned = _dedupeText([...banned, ...(fields.banned as unknown[]).map(String)]).slice(0, 100);
        }
        if (Array.isArray(fields.tics) && fields.tics.length) {
          patch.tics = _mergeTics(tics, fields.tics as StyleKbDraft["tic_patterns"]);
        }
        if (Array.isArray(fields.styleSamples) && fields.styleSamples.length) {
          patch.styleSamples = _dedupeText([...styleSamples, ...(fields.styleSamples as unknown[]).map(String)]).slice(0, 6);
        }
        const total =
          (patch.role ? 1 : 0) +
          (Array.isArray(patch.rules) ? patch.rules.length : 0) +
          (Array.isArray(patch.craft) ? patch.craft.length : 0) +
          (Array.isArray(patch.banned) ? patch.banned.length : 0) +
          (Array.isArray(patch.tics) ? patch.tics.length : 0) +
          (Array.isArray(patch.styleSamples) ? patch.styleSamples.length : 0);
        if (!total) {
          return "三区都有值了——没有要补的；想换内容直接在文风页改。";
        }
        const suffix = skipped.length ? `；${skipped.join("、")}你已写，保留你的版本` : "";
        await applyStylePatch(patch, `助手已写进文风 ${total} 条并保存${suffix}。`);
        return `已写进文风 ${total} 条并保存${suffix}——可继续改。`;
      },
    }),
  );

  // ── 助手可见写回（c-agent-visible-page-fill）：三区/禁用词/句式/例句/示范段 ──
  const writeStyleFlat = useCallback((patch: Record<string, unknown>) => {
    if ("role" in patch) setRole(String(patch.role ?? ""));
    if ("rules" in patch) {
      const arr = (patch.rules as unknown[]).map(String);
      setRules(arr.length ? arr : [""]);
    }
    if ("craft" in patch) {
      const arr = (patch.craft as unknown[]).map(String);
      setCraft(arr.length ? arr : [""]);
    }
    if ("banned" in patch) setBanned((patch.banned as unknown[]).map(String));
    if ("tics" in patch) setTics(patch.tics as typeof tics);
    if ("styleSamples" in patch) setStyleSamples((patch.styleSamples as unknown[]).map(String));
  }, [tics]);
  const readStyleFlat = useCallback(
    () => ({
      role,
      rules: rules.filter((x) => x.trim()),
      craft: craft.filter((x) => x.trim()),
      banned: [...banned],
      tics: tics.map((t) => ({ ...t })),
      styleSamples: [...styleSamples],
    }),
    [role, rules, craft, banned, tics, styleSamples],
  );
  const saveStyleFields = useSerialSave(
    useCallback(
      async (fields: Record<string, unknown>) => {
        const base = (await api.get(`/novels/${projectId}/settings/style`)) as Record<string, unknown> | null;
        const payload: Record<string, unknown> = {
          role: String(base?.role ?? ""),
          rules: Array.isArray(base?.rules) ? base.rules : [],
          craft: Array.isArray(base?.craft) ? base.craft : [],
          banned_words: Array.isArray(base?.banned_words) ? base.banned_words : [],
          tic_patterns: Array.isArray(base?.tic_patterns) ? base.tic_patterns : [],
        };
        if (Array.isArray(base?.style_samples) && base.style_samples.length > 0) {
          payload.style_samples = base.style_samples;
        }
        if ("role" in fields) payload.role = String(fields.role ?? "");
        if ("rules" in fields) payload.rules = (fields.rules as unknown[]).map(String).filter(Boolean);
        if ("craft" in fields) {
          payload.craft = (fields.craft as unknown[]).map(String).filter(Boolean).slice(0, 8);
        }
        if ("banned" in fields) {
          payload.banned_words = (fields.banned as unknown[]).map(String).filter(Boolean).slice(0, 100);
        }
        if ("tics" in fields) payload.tic_patterns = fields.tics;
        if ("styleSamples" in fields) {
          payload.style_samples = (fields.styleSamples as unknown[]).map(String).filter(Boolean).slice(0, 6);
        }
        await api.put(`/novels/${projectId}/settings/style`, payload);
        const snap = getSnapshot() as Record<string, unknown> | null;
        snapshotLoaded({ ...(snap ?? {}), ...fields });
      },
      [projectId, getSnapshot, snapshotLoaded],
    ),
  );
  const { applyPatchVisible } = useAssistantFieldFill({
    specs: {
      role: { kind: "text" },
      rules: { kind: "list" },
      craft: { kind: "list" },
      banned: { kind: "list" },
      tics: { kind: "rows" },
      styleSamples: { kind: "list" },
    },
    read: readStyleFlat,
    write: writeStyleFlat,
    saveFields: saveStyleFields,
    record: (text, revert) => record(text, () => {}, revert),
    resetKey: projectId,
    isFieldDirty: (field) => {
      const snap = getSnapshot() as Record<string, unknown> | null;
      if (!snap) return false;
      return JSON.stringify(snap[field]) !== JSON.stringify(readStyleFlat()[field as never]);
    },
    resolveElement: (field) => document.querySelector(`[data-ai-field="${field}"]`),
  });
  const applyStylePatch = useCallback(
    async (fields: Record<string, unknown>, receipt: string) => {
      try {
        return await applyPatchVisible(fields, {
          receipt,
          recordText: receipt,
          announce: receipt,
          source: "adopt",
        });
      } catch (e) {
        if (e instanceof FieldNotVisibleError) {
          // 目标控件尚未渲染（如示范段空态不显示该折叠组）：直接落表 + 更新表单，
          // 让控件随状态出现；观感上没有逐字动画，但不阻断采纳。
          writeStyleFlat(fields);
          await saveStyleFields(fields);
          return receipt;
        }
        if (e instanceof AutoWriteSkippedError) {
          toast.info("AI 已写进书里；你正在改的地方没有覆盖，按你的版本保留。");
          return null;
        }
        toast.error((e as Error)?.message || "文风保存失败，重试一次");
        return null;
      }
    },
    [applyPatchVisible, writeStyleFlat, saveStyleFields],
  );

  // ── 按题材填文风（c-style-kb-fill）：知识库草稿 → 勾选弹窗 → 采纳进表单 ──
  /** 拉草稿并开卡；无题材/库空只给 toast，不弹空窗。 */
  async function openKbImport() {
    if (kbBusyRef.current) return;
    kbBusyRef.current = true;
    try {
      const draft = await styleKbApi.draft(projectId);
      if (!draft.theme) {
        toast.info("先去定题材，再来按题材填文风。");
        return;
      }
      if (!draft.counts.total) {
        toast.info(`知识库里还没有${draft.theme}的写法——先拆一本同题材的书，或者去知识库记几条。`);
        return;
      }
      setKbOut(draft);
      setKbRoleText(draft.role);
      // 默认只勾推荐量：身份、前 5 条硬约束、前 3 条手法；护栏全勾，示范段不勾
      setKbSel({
        role: !!draft.role,
        rules: draft.rules.map((_, i) => i).slice(0, 5),
        craft: draft.craft.map((_, i) => i).slice(0, 3),
        banned: draft.banned_words.map((_, i) => i),
        tics: draft.tic_patterns.map((_, i) => i),
        samples: [],
      });
      setCardError("");
      setCardAction("kb");
      setCardOpen(true);
    } finally {
      kbBusyRef.current = false;
    }
  }

  function kbToggle(group: "rules" | "craft" | "banned" | "tics" | "samples", i: number) {
    const cur = kbSel?.[group] ?? [];
    // 描写手法在表单里最多 8 条：到顶后不许再加（勾选卡复选框同步禁用），
    // 避免"勾了 12 条、只落 8 条"的静默截断与条数虚报。
    if (group === "craft" && !cur.includes(i) && cur.length >= 8) {
      toast.info("描写手法最多挑 8 条，先取消一条再挑。");
      return;
    }
    setKbSel((prev) =>
      prev
        ? {
            ...prev,
            [group]: prev[group].includes(i)
              ? prev[group].filter((x) => x !== i)
              : [...prev[group], i].sort((a, b) => a - b),
          }
        : prev,
    );
  }

  function kbToggleAll(group: "rules" | "craft" | "banned" | "tics" | "samples", total: number) {
    const limit = group === "craft" ? Math.min(total, 8) : total;
    setKbSel((prev) =>
      prev
        ? {
            ...prev,
            [group]:
              prev[group].length >= limit ? [] : Array.from({ length: limit }, (_, i) => i),
          }
        : prev,
    );
  }

  const kbSelCount = kbSel
    ? (kbSel.role ? 1 : 0) +
      kbSel.rules.length +
      kbSel.craft.length +
      kbSel.banned.length +
      kbSel.tics.length +
      kbSel.samples.length
    : 0;

  /** 采纳：勾中的三区替换现有、护栏合并去重；整页填好但不保存，可一步撤销。 */
  function adoptKb() {
    if (!kbOut || !kbSel) return;
    const picked = {
      role: kbSel.role ? kbRoleText.trim() : "",
      rules: kbSel.rules.map((i) => kbOut.rules[i]).filter(Boolean),
      craft: kbSel.craft.map((i) => kbOut.craft[i]).filter(Boolean),
      banned: kbSel.banned.map((i) => kbOut.banned_words[i]).filter(Boolean),
      tics: kbSel.tics.map((i) => kbOut.tic_patterns[i]).filter(Boolean),
      samples: kbSel.samples.map((i) => kbOut.style_samples[i]).filter(Boolean),
    };
    // 先算「实际会落表」的结果：回执条数与页面所见一致（去重/上限之后），
    // 不在截断前后各算一套。
    const nextBanned = _dedupeText([...banned, ...picked.banned]).slice(0, 100);
    const nextTics = _mergeTics(tics, picked.tics);
    const nextSamples = _dedupeText([...styleSamples, ...picked.samples]).slice(0, 6);
    const count =
      (picked.role ? 1 : 0) +
      picked.rules.length +
      picked.craft.length +
      picked.banned.length +
      picked.tics.length +
      picked.samples.length;
    const patch: Record<string, unknown> = {};
    if (picked.role) patch.role = picked.role;
    if (picked.rules.length) patch.rules = picked.rules;
    if (picked.craft.length) patch.craft = picked.craft.slice(0, 8);
    if (picked.banned.length) patch.banned = nextBanned;
    if (picked.tics.length) patch.tics = nextTics;
    if (picked.samples.length) patch.styleSamples = nextSamples;
    setCardOpen(false);
    void applyStylePatch(patch, `按题材填了 ${count} 条并保存。`).then((r) => {
      if (r) toast.success("已写进文风并保存，可继续改");
    });
  }


  return (
    <div>
      {error && (
        <p className="opt" style={{ color: "var(--err)" }} data-od-id="style-error">
          {error}
        </p>
      )}

      <div data-od-id="style-text-tab">
          <p className="opt" style={{ margin: "-2px 0 12px" }}>
            文风由你定：先写一句叙事身份，再给 3–5 条能检查的硬约束和几条描写手法。三区空着时，可从右侧「按题材填文风」取一份同题材的起点。
          </p>
          <div className="anchor-chain" data-od-id="chain-anchor">
            <button className="ac-node" type="button" onClick={() => document.getElementById("fRole")?.focus()}>
              叙事身份
            </button>
            <span className="ac-arrow" aria-hidden="true">→</span>
            <button className="ac-node" type="button" onClick={() => document.getElementById("fRules")?.focus()}>
              硬约束
            </button>
            <span className="ac-arrow" aria-hidden="true">→</span>
            <button className="ac-node" type="button" onClick={() => document.getElementById("fCraft")?.focus()}>
              描写层次和手法
            </button>
            <span className="ac-note">
              定镜头 → 立红线 → 给做法——先定身份，才知道不能做什么、用什么手法最自然。
            </span>
          </div>

          <div className="fblock" data-od-id="field-role">
            <div className="fb-head">
              <span className="fb-no">①</span>
              <b>叙事身份</b>
              <span className="hint">
                一句话说清两件事：<em>镜头离人多近</em>（贴主角／俯瞰全局）＋
                <em>叙述者什么态度</em>（冷静／共情／讽刺）。读了知道「我以什么身份在写」才算够。
              </span>
            </div>
            <textarea
              id="fRole"
              className="textarea"
              data-ai-field="role"
              data-od-id="input-style-role"
              rows={2}
              value={role}
              onChange={(e) => setRole(e.target.value)}
            />
          </div>

          <div className="fblock" data-od-id="field-rules">
            <div className="fb-head">
              <span className="fb-no">②</span>
              <b>硬约束</b>
              <span className="hint">
                这个身份<em>绝对不能做什么</em>。每条都要能检查——最好带数量，超没超一眼看得出来（3–5 条）。
                风格特有的禁令写这里；通用 AI 腔词与高频句式归下方「禁用词」「句式规则」两组拦（同一处管体检）。
              </span>
            </div>
            <div data-od-id="list-rules" data-ai-field="rules">
              <ListEditor
                items={rules}
                onChange={setRules}
                onMoveUp={(i) => {
                  const n = [...rules];
                  [n[i - 1], n[i]] = [n[i], n[i - 1]];
                  setRules(n);
                }}
                showCount
                // 上限与后端 style_model._MAX_RULES 对齐（c-style-rules-cap-align）：
                // 模板/迁移预填 ≈58 条，旧上限 5 会让「添加一项」恒隐藏——作者加不了新硬约束
                maxItems={100}
                placeholder="可执行的硬规则。例：「突然」每章不超过 4 次"
              />
            </div>
          </div>

          {/* 折叠组：禁用词（banned-words-into-style 收编，原「禁用词句」面板退役） */}
          <Cfg
            title="禁用词"
            tag="≤100 条"
            sum={`已填 ${banned.filter((w) => w.trim()).length} 条 · 出现在正文即拦；「按题材填文风」勾中的词合并去重`}
          >
            <div data-od-id="list-banned-words" data-ai-field="banned">
              <ListEditor
                items={banned.length ? banned : [""]}
                onChange={setBanned}
                maxLength={50}
                maxItems={100}
                placeholder="添加禁用词。如：本章讲述了、与此同时、他感到"
              />
            </div>
            <p className="opt" style={{ marginTop: 6 }}>
              通用 AI 腔词写这里（模板已按七类预填：总结叙事／抽象情绪／学术腔……）；
              <b>带量的风格禁令</b>（如「突然 ≤4 次/章」）写在上面②硬约束，两边不重复。
            </p>
          </Cfg>

          {/* 折叠组：句式规则 */}
          <Cfg
            title="句式规则"
            tag="≤20 条"
            sum={`已填 ${tics.filter((t) => t.pattern.trim()).length} 条 · 正则拦「不是…而是」类高频癖好，写完的章按条体检`}
          >
            <div data-ai-field="tics">
              <TicPatternEditor items={tics} onChange={setTics} />
            </div>
            <p className="opt" style={{ marginTop: 6 }}>
              每条＝正则＋单章允许次数＋修复说明；写章提示词与程序化体检同源取这里（提示词注入前 5 条，体检全量）。
            </p>
          </Cfg>

          <div className="fblock" data-od-id="field-craft">
            <div className="fb-head">
              <span className="fb-no">③</span>
              <b>描写层次和手法</b>
              <span className="hint">
                已预填一套可用起点——<em>删改成你自己的即可</em>。每条给做法＋例子，读了能照着改一段（至多 8 条）。
              </span>
            </div>
            <div data-od-id="list-craft" data-ai-field="craft">
              <ListEditor
                items={craft}
                onChange={setCraft}
                onMoveUp={(i) => {
                  const n = [...craft];
                  [n[i - 1], n[i]] = [n[i], n[i - 1]];
                  setCraft(n);
                }}
                showCount
                maxItems={8}
                placeholder="可操作的手法＋例子。例：紧张时抠指甲，不写「他很紧张」"
              />
            </div>
          </div>

          {styleSamples.length > 0 && (
            <Cfg
              title="文风示范段"
              tag={`拆书导入 · ${styleSamples.length} 条`}
              sum="拆书带出来的原书段落，AI 写正文时照着这个腔调写"
            >
              <div data-od-id="list-style-samples" className="ss-list" data-ai-field="styleSamples">
                {styleSamples.map((s, i) => (
                  <div key={`${i}-${s.slice(0, 12)}`} className="ss-row">
                    <p className="ss-txt">{s}</p>
                    <button
                      type="button"
                      className="btn btn-ghost btn-sm"
                      data-od-id={`sample-del-${i}`}
                      aria-label={`删除示范段${i + 1}`}
                      onClick={() => setStyleSamples((prev) => prev.filter((_, j) => j !== i))}
                    >
                      删除
                    </button>
                  </div>
                ))}
              </div>
              <p className="opt" style={{ marginTop: 6 }}>
                来自拆书原文摘录，只可删除不可改写；写正文时句式、节奏、对话密度以它为准。
              </p>
            </Cfg>
          )}

          {/* 锚定体检改走弹窗报告卡（c-settings-ai-confirm-modal） */}
        </div>
      {/* AI 出卡确认弹窗：按题材填文风勾选卡载体（c-style-kb-fill）。 */}
      <AiCardModal
        open={cardOpen}
        card={
          cardAction === "kb" && kbOut && kbSel
            ? {
                label: `按题材填文风 · ${kbOut.theme}`,
                kind: "pick",
                uiOnly: true,
                adoptText: "采纳，填进文风",
                canAdopt: kbSelCount > 0,
                node: (
                  <div data-testid="kb-pick-card" data-od-id="kb-pick-card">
                    <p style={{ margin: "0 0 12px", fontSize: 12, color: "var(--muted)", lineHeight: 1.7 }}>
                      这些是从知识库找出来的「{kbOut.theme}」写法。勾上你要的，采纳后填进文风页，还能接着改。
                    </p>

                    <section style={{ margin: "0 0 14px" }}>
                      <div style={{ display: "flex", alignItems: "baseline", gap: 8, margin: "0 0 4px" }}>
                        <b style={{ fontSize: 13 }}>叙事身份</b>
                        <span style={{ fontSize: 11.5, color: "var(--muted)" }}>
                          已勾 {kbSel.role ? 1 : 0}/1
                        </span>
                      </div>
                      {kbOut.role ? (
                        <label style={{ display: "flex", gap: 8, alignItems: "flex-start" }}>
                          <input
                            type="checkbox"
                            checked={kbSel.role}
                            onChange={() =>
                              setKbSel((prev) => (prev ? { ...prev, role: !prev.role } : prev))
                            }
                            style={{ marginTop: 7, flex: "none" }}
                          />
                          <textarea
                            className="textarea"
                            rows={2}
                            value={kbRoleText}
                            disabled={!kbSel.role}
                            onChange={(e) => setKbRoleText(e.target.value)}
                            style={{ flex: 1, fontSize: 12.5 }}
                            aria-label="叙事身份"
                          />
                        </label>
                      ) : (
                        <p style={{ margin: 0, fontSize: 12, color: "var(--muted)" }}>
                          知识库里没有叙事身份，这一项留空，你自己写一句。
                        </p>
                      )}
                    </section>

                    {kbOut.rules.length > 0 && (
                      <KbPickGroup
                        title="硬约束"
                        items={kbOut.rules}
                        selected={kbSel.rules}
                        onToggle={(i) => kbToggle("rules", i)}
                        onToggleAll={() => kbToggleAll("rules", kbOut.rules.length)}
                      />
                    )}
                    {kbOut.craft.length > 0 && (
                      <KbPickGroup
                        title="描写手法"
                        items={kbOut.craft}
                        selected={kbSel.craft}
                        max={8}
                        onToggle={(i) => kbToggle("craft", i)}
                        onToggleAll={() => kbToggleAll("craft", kbOut.craft.length)}
                      />
                    )}
                    {kbOut.banned_words.length > 0 && (
                      <KbPickGroup
                        title="禁用词"
                        items={kbOut.banned_words}
                        selected={kbSel.banned}
                        onToggle={(i) => kbToggle("banned", i)}
                        onToggleAll={() => kbToggleAll("banned", kbOut.banned_words.length)}
                      />
                    )}
                    {kbOut.tic_patterns.length > 0 && (
                      <KbPickGroup
                        title="句式规则"
                        items={kbOut.tic_patterns.map((t) =>
                          t.name ? `${t.name}：${t.pattern}` : t.pattern,
                        )}
                        selected={kbSel.tics}
                        onToggle={(i) => kbToggle("tics", i)}
                        onToggleAll={() => kbToggleAll("tics", kbOut.tic_patterns.length)}
                      />
                    )}
                    {kbOut.style_samples.length > 0 && (
                      <KbPickGroup
                        title="示范段"
                        items={kbOut.style_samples}
                        selected={kbSel.samples}
                        onToggle={(i) => kbToggle("samples", i)}
                        onToggleAll={() => kbToggleAll("samples", kbOut.style_samples.length)}
                      />
                    )}

                    <p style={{ margin: "10px 0 0", fontSize: 11.5, color: "var(--muted)", lineHeight: 1.7 }}>
                      勾上的会换掉你现在写的身份、硬约束和手法；禁用词、句式规则、示范段只往里加，不删你写的。
                    </p>
                  </div>
                ),
                adopt: adoptKb,
              }
            : null
        }
        running={kbBusyRef.current}
        error={cardError}
        onClose={() => setCardOpen(false)}
        data-testid="style-ai-card"
      />
    </div>
  );
});

export default StyleSettingForm;
