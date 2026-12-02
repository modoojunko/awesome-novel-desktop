// 文风设定 v2（style-settings-v2）：面板内两页签。
//   文字文风（免费，三区：叙事身份必填/硬约束/描写手法题材预填删改 ＋ 例句 1–3 折叠）
//   量化参数（MAX：蒸馏 3,000–10,000 字样本 → 作者画像确认 → 六行基线只读＋行级锁定）
//
// 契约要点（评审 P0 落纸）：
//   · 撤并键（possible_mistakes/narrator_role/tone）零写回——save() payload 白名单
//     只带 role/rules/craft/few_shot_examples；归一与迁移在后端 put_style 边界
//   · 量化基线只读：前端唯一写路径是行级锁定切换（styleQuantApi.putLocks）
//   · 蒸馏三步端点串联，每步产物落 style-quant.draft，中断续跑；「不像再学一次」＝
//     step3 带 force 重跑；commit 幂等并服务端并入禁用词——成功后回读 style 只把
//     禁用词/句式两键合入表单态与快照（banned-words-into-style D4：防旧快照保存覆盖丢词）
//   · 禁用词收编（banned-words-into-style）：原「禁用词句」面板退役，硬约束区下挂
//     禁用词（≤100）与句式规则（≤20）两个折叠组，提示词/体检单源取本卡
//   · 章节量化变化不做场景卡——写章 AI 按剧情在容差内自行调节（提示词已带指令）
//
// AI 四行在右栏（SettingsView 接 AiWriterAssistant），编辑区零 AI 按钮（伏笔纪律）；
// 润色/例句提炼经弹窗过目确认才写回（c-settings-ai-confirm-modal，原直写路径退役），蒸馏流不动。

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
import { minTierOf, tierLabel } from "@/lib/features";
import { useDirtyState } from "@/hooks/useDirtyState";
import { AutoWriteSkippedError, FieldNotVisibleError, useAssistantFieldFill } from "@/hooks/useAssistantFieldFill";
import { useSerialSave } from "@/hooks/useSerialSave";
import { Cfg, ListEditor, type SettingSaveHandle } from "./FormField";
import { Ico, P } from "@/components/icons";
import type { ChangeReceiptState } from "./ChangeReceipt";
import { styleAiApi, styleKbApi, styleQuantApi, BASELINE_ROWS, countSampleChars } from "@/lib/styleApi";
import type { StyleKbDraft, StyleQuant, StyleQuantDraft } from "@/lib/styleApi";
import StylePasteModal from "./StylePasteModal";
import AiCardModal from "./AiCardModal";
import { toast } from "@/lib/toast";

interface Props {
  projectId: string;
  /** 设定面板统一契约键（settings router key）；本面板读写 /settings/style 与 /settings/style-quant */
  settingKey: string;
  /** P2-1：脏状态回调（未保存修改时 true），父组件切换面板前据此确认 */
  onDirtyChange?: (dirty: boolean) => void;
  /** 面板脚回执（采纳/重置类一触即变；经 SettingsView 的 ChangeReceiptBar 渲染） */
  onReceiptChange?: (r: ChangeReceiptState | null) => void;
}

export interface StylePanelHandle extends SettingSaveHandle {
  /** 右栏四行分发：distill / polish / check / fewshot（SettingsView AiWriterAssistant） */
  runAi?: (key: string) => Promise<void>;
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

type Tab = "text" | "quant";
type DistillView = "closed" | "samples" | "steps" | "portrait";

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
  const [tab, setTab] = useState<Tab>("text");
  const [role, setRole] = useState("");
  const [rules, setRules] = useState<string[]>([""]);
  const [craft, setCraft] = useState<string[]>([""]);
  const [fewShots, setFewShots] = useState<string[]>([""]);
  // 示范段（c-deconstruct-style-transfer）：拆书导入的成段原文，只读＋可删，无添加入口
  const [styleSamples, setStyleSamples] = useState<string[]>([]);
  // 禁用词收编（banned-words-into-style）：词表 ≤100／句式规则 ≤20，无占位空行
  const [banned, setBanned] = useState<string[]>([]);
  const [tics, setTics] = useState<TicPattern[]>([]);
  const [error, setError] = useState("");
  // 加载快照（首次 GET 的归一三区）——页签徽标「未改动 / 已自定义 · N 处」的 diff 基准
  const presetRef = useRef<{ role: string; rules: string[]; craft: string[] } | null>(null);

  // 量化层
  const [quant, setQuant] = useState<StyleQuant | null>(null);
  const [samples, setSamples] = useState<import("@/lib/styleApi").StyleSamples | null>(null);
  const [selFiles, setSelFiles] = useState<Set<string>>(new Set());
  const [selChapters, setSelChapters] = useState<Set<string>>(new Set());
  const [distillView, setDistillView] = useState<DistillView>("closed");
  const [distillStep, setDistillStep] = useState<0 | 1 | 2 | 3 | 4>(0);
  const [distillBusy, setDistillBusy] = useState(false);
  // 粘贴样本（c-style-paste-distill）：弹窗开合 + 本次粘贴链的活动文本。
  // 存组件态是为重试——step1 失败后点重试必须继续携带同一粘贴文本，
  // 否则按空文件/章节路装配会报「样本合计 0 字」（粘贴直开路径 samples 为 null 无从补救）。
  const [pasteOpen, setPasteOpen] = useState(false);
  const [pasteText, setPasteText] = useState<string | null>(null);
  // 文字层草稿（c-style-distill-full）：step4 产物的可编辑副本＋两段采纳勾选。
  // 以确认卡打开/补跑完成时的 draft 为准（syncLearnFromDraft 重灌）。
  const [learn, setLearn] = useState<{ role: string; rules: string[]; craft: string[]; samples: string[] } | null>(null);
  const [adoptRules, setAdoptRules] = useState(true);
  const [adoptSamples, setAdoptSamples] = useState(true);
  // 本卡文字层是否已采纳：落卡守卫用（c-style-distill-full 复审 P2）——
  // commit 会连 draft.step4 一起清掉，未采纳就落卡＝草稿静默丢失（唯一恢复＝完整重蒸馏）
  const [learnAdopted, setLearnAdopted] = useState(false);
  const [checkSink, setCheckSink] = useState<{
    checks: Array<{ name: string; res: string; note: string }>;
    verdict: string;
  } | null>(null);
  // AI 出卡确认弹窗（c-settings-ai-confirm-modal）：润色/例句从无预览直写改为
  // 弹窗过目、确认才写回；每行缓存最近一版，重开免请求，「换一个」才重生成（D9）。
  const [polishOut, setPolishOut] = useState<{ role: string; rules: string[]; craft: string[] } | null>(null);
  const [fewshotOut, setFewshotOut] = useState<string[] | null>(null);
  const [cardAction, setCardAction] = useState<"polish" | "check" | "fewshot" | "kb" | null>(null);
  const [cardOpen, setCardOpen] = useState(false);
  const [cardCached, setCardCached] = useState(false);
  const [cardError, setCardError] = useState("");
  const [versions, setVersions] = useState<Partial<Record<"polish" | "check" | "fewshot", number>>>({});
  const [aiRunning, setAiRunning] = useState(false);
  const aiBusyRef = useRef(false);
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
    () => ({ role, rules, craft, fewShots, banned, tics, styleSamples }),
    [role, rules, craft, fewShots, banned, tics, styleSamples],
  );
  const { isDirty, snapshotLoaded, markSaved, getSnapshot } = useDirtyState(shape, onDirtyChange);

  useEffect(() => {
    let alive = true;
    setLoading(true);
    Promise.all([api.get(`/novels/${projectId}/settings/style`), styleQuantApi.get(projectId)])
      .then(([style, quant]) => {
        if (!alive) return;
        const roleN = String(style?.role ?? "");
        const rulesN: string[] = Array.isArray(style?.rules) ? style.rules.map(String) : [];
        const craftN: string[] = Array.isArray(style?.craft) ? style.craft.map(String) : [];
        const fewN: string[] = Array.isArray(style?.few_shot_examples)
          ? style.few_shot_examples.map(String)
          : [];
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
        setFewShots(fewN.slice(0, 3).length ? fewN.slice(0, 3) : [""]);
        setStyleSamples(samplesN.slice(0, 6));
        setBanned(bannedN);
        setTics(ticsN);
        presetRef.current = { role: roleN, rules: rulesN, craft: craftN };
        setQuant(quant);
        snapshotLoaded({ role: roleN, rules: rulesN, craft: craftN, fewShots: fewN, banned: bannedN, tics: ticsN });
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
        few_shot_examples: fewShots.map((s) => s.trim()).filter(Boolean).slice(0, 3),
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
        setCheckSink(null);
        setPolishOut(null);
        setFewshotOut(null);
        setCardAction(null);
        setCardOpen(false);
        setVersions({});
        setKbOut(null);
        setKbSel(null);
        publishReceipt(null);
      },
      runAi: async (key: string) => {
        if (key === "distill") {
          setTab("quant");
          await openDistill();
          return;
        }
        if (key === "kb") {
          try {
            await openKbImport();
          } catch (e: unknown) {
            setCardOpen(false);
            toast.error((e as Error).message || "知识库没读出来，稍后再试");
          }
          return;
        }
        try {
          await runAiCard(key as "polish" | "check" | "fewshot");
        } catch (e: unknown) {
          // 运行时失败（后端 400 前置缺失 / 502 超时解析）必须可见——沿 hooks runAi 兜底口径
          setCardOpen(false);
          toast.error((e as Error).message || "AI 处理失败，可重试");
        }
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
    if ("fewShots" in patch) {
      const arr = (patch.fewShots as unknown[]).map(String);
      setFewShots(arr.length ? arr : [""]);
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
      fewShots: fewShots.filter((x) => x.trim()),
      banned: [...banned],
      tics: tics.map((t) => ({ ...t })),
      styleSamples: [...styleSamples],
    }),
    [role, rules, craft, fewShots, banned, tics, styleSamples],
  );
  const saveStyleFields = useSerialSave(
    useCallback(
      async (fields: Record<string, unknown>) => {
        const base = (await api.get(`/novels/${projectId}/settings/style`)) as Record<string, unknown> | null;
        const payload: Record<string, unknown> = {
          role: String(base?.role ?? ""),
          rules: Array.isArray(base?.rules) ? base.rules : [],
          craft: Array.isArray(base?.craft) ? base.craft : [],
          few_shot_examples: Array.isArray(base?.few_shot_examples) ? base.few_shot_examples : [],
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
        if ("fewShots" in fields) {
          payload.few_shot_examples = (fields.fewShots as unknown[]).map(String).filter(Boolean).slice(0, 3);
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
      fewShots: { kind: "list" },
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
          toast.info("AI 已写进书里；这个字段你正在改，没有自动填——保存后切回来看。");
          return null;
        }
        toast.error((e as Error)?.message || "文风保存失败，重试一次");
        return null;
      }
    },
    [applyPatchVisible, writeStyleFlat, saveStyleFields],
  );

  /** 三行（polish/check/fewshot）的缓存命中与出卡调度；distill 不进弹窗体系。 */
  async function runAiCard(key: "polish" | "check" | "fewshot") {
    if (aiBusyRef.current) return; // 在途互斥
    const hasCache =
      (key === "polish" && !!polishOut) ||
      (key === "fewshot" && !!fewshotOut) ||
      (key === "check" && !!checkSink);
    if (hasCache) {
      setCardCached(true); // 重开＝展示缓存，不重复生成（D9）
      setCardError("");
      setCardAction(key);
      setCardOpen(true);
      return;
    }
    await runCardRequest(key);
  }

  async function runCardRequest(key: "polish" | "check" | "fewshot") {
    if (aiBusyRef.current) return;
    aiBusyRef.current = true;
    setAiRunning(true);
    setCardError("");
    setCardAction(key);
    setCardOpen(true);
    try {
      if (key === "polish") {
        const out = await styleAiApi.polish(projectId, {
          role: role.trim(),
          rules: rules.map((r) => r.trim()).filter(Boolean),
          craft: craft.map((c) => c.trim()).filter(Boolean),
        });
        setPolishOut(out);
      } else if (key === "check") {
        setCheckSink(
          await styleAiApi.check(projectId, {
            role: role.trim(),
            rules: rules.map((r) => r.trim()).filter(Boolean),
            craft: craft.map((c) => c.trim()).filter(Boolean),
          }),
        );
      } else {
        const out = await styleAiApi.fewshotMine(projectId);
        setFewshotOut(out.lines.length ? out.lines : [""]);
      }
      setCardCached(false);
      setVersions((prev) => ({ ...prev, [key]: (prev[key] ?? 0) + 1 }));
    } catch (e: unknown) {
      // regen 失败必经此路（右栏入口的 catch 不覆盖「换一个」）：有缓存留卡+错误条，
      // 无缓存关门+分流 toast（门控类文案映射不旁路）
      const msg = (e as Error).message || "AI 处理失败，可重试";
      const hasCache =
        (key === "polish" && !!polishOut) ||
        (key === "fewshot" && !!fewshotOut) ||
        (key === "check" && !!checkSink);
      if (hasCache) setCardError(msg);
      else {
        setCardOpen(false);
        toast.error(msg);
      }
    } finally {
      aiBusyRef.current = false;
      setAiRunning(false);
    }
  }

  // ── 按题材填文风（c-style-kb-fill）：知识库草稿 → 勾选弹窗 → 采纳进表单 ──
  /** 拉草稿并开卡；无题材/库空只给 toast，不弹空窗。 */
  async function openKbImport() {
    if (kbBusyRef.current) return;
    kbBusyRef.current = true;
    setAiRunning(true);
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
      setAiRunning(false);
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
    setTab("text");
    void applyStylePatch(patch, `按题材填了 ${count} 条并保存。`).then((r) => {
      if (r) toast.success("已写进文风并保存，可继续改");
    });
  }

  /** 润色确认：三区写回＋回执撤销（原无预览直写路径退役，D7） */
  function adoptPolish() {
    if (!polishOut) return;
    setCardOpen(false);
    void applyStylePatch(
      {
        role: polishOut.role,
        rules: polishOut.rules.length ? polishOut.rules : [""],
        craft: polishOut.craft.length ? polishOut.craft : [""],
      },
      "已写进文风三区并保存。",
    ).then((r) => {
      if (r) toast.success("已写进文风并保存，可继续改");
    });
  }

  /** 例句提炼确认：写回例句区＋回执撤销 */
  function adoptFewshot() {
    if (!fewshotOut) return;
    setCardOpen(false);
    void applyStylePatch(
      { fewShots: fewshotOut },
      `已提炼 ${fewshotOut.length} 条例句并保存。`,
    ).then((r) => {
      if (r) toast.success("已写进例句区并保存，可删改");
    });
  }

  // ── 量化页签 ──────────────────────────────────────────────────────
  const quantReady = !!quant && Number(quant.confidence) > 0;
  const draft = quant?.draft ?? null;
  const draftStep = Number(draft?.step ?? 0);

  async function refreshQuant() {
    setQuant(await styleQuantApi.get(projectId));
  }

  /** step4 草稿 → 可编辑副本重灌（确认卡打开/补跑完成时调用）。 */
  function syncLearnFromDraft(d: StyleQuantDraft | null | undefined) {
    const s4 = d?.step4;
    setLearn(
      s4
        ? {
            role: String(s4.role ?? ""),
            rules: (s4.rules ?? []).map(String),
            craft: (s4.craft ?? []).map(String),
            samples: (s4.samples ?? []).map(String),
          }
        : null,
    );
    setAdoptRules(!!s4);
    setAdoptSamples(!!s4);
    setLearnAdopted(false);
  }

  /** 粘贴路样本不保留原文——重开时无法重供，补跑/重提取只对文件/章节路开放。 */
  const pasteRouteDraft = (draft?.samples_used as string[] | undefined)?.[0] === "粘贴文本";

  async function openDistill() {
    try {
      const s = await styleQuantApi.samples(projectId);
      setSamples(s);
      setSelFiles(new Set(s.files.map((f) => f.name)));
      setSelChapters(new Set(s.chapters.map((c) => c.id)));
      // 续跑：draft 已到 step3 → 画像确认；其余从样本起
      if (draft?.step3?.portrait) {
        setDistillStep(draft?.step4 ? 4 : 3);
        setDistillView("portrait");
        syncLearnFromDraft(draft);
        // 存量 draft 补跑 step4（c-style-distill-full）：仅文件/章节路能确定性重装样本。
        // 样本上下文显式随 opts 传——此刻 setSelFiles 还没落到 state，闭包里是旧集合
        if (!draft.step4 && !pasteRouteDraft)
          void runSteps(1, false, {
            startStep: 3,
            files: s.files.map((f) => f.name),
            chapterIds: s.chapters.map((c) => c.id),
          });
      } else {
        setDistillStep(draftStep as 0 | 1 | 2 | 3 | 4);
        setDistillView("samples");
      }
    } catch (e: unknown) {
      setError((e as Error).message || "样本加载失败");
    }
  }

  async function toggleLock(row: string, locked: boolean) {
    const next = await styleQuantApi.putLocks(projectId, { [row]: locked });
    setQuant(next);
    toast.success(locked ? "已锁定——重蒸馏保持这行基线" : "已解锁——重蒸馏会更新这行");
  }

  /**
   * 蒸馏四步串联（c-style-distill-full：3 步量化＋step4 文字层）。opts.startStep 显式起跑
   * （粘贴重启必须传 0——state distillStep 的闭包旧值会跳过 step1 拿旧产物跑 step3）；
   * opts.text 为粘贴样本，step1/step4 持续携带直至成功或取消（step1 的 text 非空＝显式
   * 重启；step4 的 text 只作样本供给，同名参数语义相异——评审钉）。
   */
  async function runSteps(
    from: 1 | 3,
    force = false,
    opts?: { startStep?: 0 | 1 | 2 | 3; text?: string | null; files?: string[]; chapterIds?: string[] },
  ) {
    if (distillBusy) return;
    setDistillBusy(true);
    setError("");
    const activePaste = opts?.text ?? null;
    try {
      let step: 0 | 1 | 2 | 3 | 4 = opts?.startStep ?? distillStep;
      // 显式重启（粘贴链带 text 从 0 起跑）：进度 UI 同步归零（内测反馈#13）——
      // 上一轮/旧 draft 的步数不得冒充本轮进度（否则进度条恒「已完成」、按钮恒「继续蒸馏」）
      if (opts?.startStep === 0) setDistillStep(0);
      if (from === 1) {
        while (step < 4) {
          const next = (step + 1) as 1 | 2 | 3 | 4;
          // step1 与 step4 都吃样本上下文（draft 不存原文，step4 靠请求重供）
          const body =
            next === 1 || next === 4
              ? {
                  files: opts?.files ?? [...selFiles],
                  chapter_ids: opts?.chapterIds ?? [...selChapters],
                  ...(activePaste ? { text: activePaste } : {}),
                }
              : {};
          await styleQuantApi.distillStep(
            projectId,
            next,
            next === 4 && force ? { ...body, force: true } : body,
          );
          step = next;
          setDistillStep(step);
        }
      } else {
        // 只重跑 step3（「不像，再学一次」——step1/2 产物保留）
        await styleQuantApi.distillStep(projectId, 3, { force });
        setDistillStep(3);
      }
      const q = await styleQuantApi.get(projectId);
      setQuant(q);
      if (q.draft?.step3?.portrait) {
        syncLearnFromDraft(q.draft);
        setDistillView("portrait");
        if (activePaste) setPasteText(null); // 粘贴链成功：活动样本使命完成
      }
    } catch (e: unknown) {
      setError((e as Error).message || "蒸馏失败，可重试");
    } finally {
      setDistillBusy(false);
    }
  }

  /** 粘贴样本提交（c-style-paste-distill）：弹窗只管输入，重启跑三步，结果进画像确认卡。 */
  async function startPasteDistill(text: string) {
    setPasteOpen(false);
    setTab("quant");
    setPasteText(text);
    setDistillView("steps");
    await runSteps(1, false, { startStep: 0, text });
  }

  function closeDistill() {
    setPasteText(null); // 用户放弃本次蒸馏：粘贴链样本随之作废
    setDistillView("closed");
  }

  async function commitPortrait() {
    if (distillBusy) return;
    // 落卡守卫（c-style-distill-full 复审 P2）：commit 连 draft.step4 一起清——
    // 文字层未采纳就落卡＝草稿静默丢失（唯一恢复＝完整重蒸馏），显式确认才放行
    if (draft?.step4 && !learnAdopted) {
      const ok = window.confirm(
        "文风草稿还没写进设定，落卡后就没了，想再学只能重新蒸馏一遍。还要落卡吗？",
      );
      if (!ok) return;
    }
    setDistillBusy(true);
    setError("");
    try {
      const out = await styleQuantApi.commit(projectId);
      setQuant(out.quant);
      setDistillView("closed");
      setDistillStep(0);
      // D4 竞态缓解：服务端已 append 禁用词——回读 style 取服务端两键，
      // 与表单态做**并集**合并（评审 P1-1：整体替换会吞掉用户本会话未保存的
      // 禁用词/句式编辑），再基于旧快照局部替换两键（三区快照保持原值：
      // 用户未保存的编辑仍 dirty）
      if (out.banned_added > 0) {
        const fresh = await api.get(`/novels/${projectId}/settings/style`);
        const serverBanned: string[] = Array.isArray(fresh?.banned_words)
          ? fresh.banned_words.map(String).filter(Boolean)
          : [];
        const serverTics = toTics(fresh?.tic_patterns);
        const wordKey = (w: string) => w.normalize("NFKC").trim().toLowerCase();
        const mergedBanned = [...banned];
        for (const w of serverBanned) {
          if (!mergedBanned.some((x) => wordKey(x) === wordKey(w))) mergedBanned.push(w);
        }
        const mergedTics = [...tics];
        for (const t of serverTics) {
          if (!mergedTics.some((x) => x.pattern.trim() === t.pattern)) mergedTics.push(t);
        }
        setBanned(mergedBanned);
        setTics(mergedTics);
        const snap = getSnapshot() as Record<string, unknown> | null;
        // 快照未就绪（异常路径）时跳过——残缺快照会让后续渲染恒 dirty（评审 P2-2）
        if (snap) snapshotLoaded({ ...snap, banned: mergedBanned, tics: mergedTics });
      }
      toast.success("画像已确认——六行基线更新了，写章时生效");
      publishReceipt({
        text: `已落卡：六行基线更新 · 蒸馏禁用词并入 ${out.banned_added} 条`,
        undo: () => {
          toast.info(
            "蒸馏落卡不走撤销——历史快照在「重新蒸馏」旁保留；要回到上一版可重新蒸馏并锁定差异行",
          );
        },
      });
    } catch (e: unknown) {
      setError((e as Error).message || "落卡失败，可重试");
    } finally {
      setDistillBusy(false);
    }
  }

  /** 采纳文字层（c-style-distill-full）：三区草稿替换＋示范段替换，逐段勾选、未勾零写回。
   *  写前回读服务端文风 KV 做禁用词/句式并集合并（D4：不吞未保存编辑）；采纳即 PUT，
   *  回执撤销恢复采纳前三区/示范段并回写。 */
  async function adoptLearn() {
    if (distillBusy || !learn) return;
    if (!adoptRules && !adoptSamples) return;
    setDistillBusy(true);
    setError("");
    try {
      const fresh = await api.get(`/novels/${projectId}/settings/style`);
      const serverBanned: string[] = Array.isArray(fresh?.banned_words)
        ? fresh.banned_words.map(String).filter(Boolean)
        : [];
      const serverTics = toTics(fresh?.tic_patterns);
      const wordKey = (w: string) => w.normalize("NFKC").trim().toLowerCase();
      const mergedBanned = [...banned];
      for (const w of serverBanned) {
        if (!mergedBanned.some((x) => wordKey(x) === wordKey(w))) mergedBanned.push(w);
      }
      const mergedTics = [...tics];
      for (const t of serverTics) {
        if (!mergedTics.some((x) => x.pattern.trim() === t.pattern)) mergedTics.push(t);
      }
      const prev = {
        role: role,
        rules: rules.map((r) => r.trim()).filter(Boolean),
        craft: craft.map((c) => c.trim()).filter(Boolean),
        samples: [...styleSamples],
      };
      const nextRole = (adoptRules ? learn.role : prev.role).trim();
      const nextRules = (adoptRules ? learn.rules : prev.rules).map((r) => r.trim()).filter(Boolean);
      const nextCraft = (adoptRules ? learn.craft : prev.craft).map((c) => c.trim()).filter(Boolean).slice(0, 8);
      const nextSamples = (adoptSamples ? learn.samples : prev.samples).map((s) => s.trim()).filter(Boolean).slice(0, 6);
      await api.put(`/novels/${projectId}/settings/style`, {
        role: nextRole,
        rules: nextRules,
        craft: nextCraft,
        few_shot_examples: fewShots.map((s) => s.trim()).filter(Boolean).slice(0, 3),
        ...(nextSamples.length ? { style_samples: nextSamples } : {}),
        banned_words: mergedBanned.map((w) => w.trim()).filter(Boolean).slice(0, 100),
        tic_patterns: mergedTics
          .filter((t) => t.pattern.trim() !== "")
          .map((t) => ({ ...t, name: t.name.trim(), description: t.description.trim() }))
          .slice(0, 20),
      });
      // 表单态同步＋脏快照重基线：采纳值即新基线，后续保存不回踩、不误报脏
      if (adoptRules) {
        setRole(nextRole);
        setRules(nextRules.length ? nextRules : [""]);
        setCraft(nextCraft.length ? nextCraft : [""]);
      }
      if (adoptSamples) setStyleSamples(nextSamples);
      setBanned(mergedBanned);
      setTics(mergedTics);
      const snap = getSnapshot() as Record<string, unknown> | null;
      if (snap) snapshotLoaded({ ...snap, role: nextRole, rules: nextRules, craft: nextCraft, banned: mergedBanned, tics: mergedTics });
      setLearnAdopted(true); // 本卡文字层已落 KV：落卡守卫放行
      const parts = [
        adoptRules ? "身份和规矩" : null,
        adoptSamples ? `示范段 ${nextSamples.length} 条` : null,
      ].filter(Boolean);
      publishReceipt({
        text: `文风草稿已写进设定（${parts.join("＋")}）——写正文时 AI 照示范段的腔调写`,
        undo: () => {
          setRole(prev.role);
          setRules(prev.rules.length ? prev.rules : [""]);
          setCraft(prev.craft.length ? prev.craft : [""]);
          setStyleSamples(prev.samples);
          void (async () => {
            await api.put(`/novels/${projectId}/settings/style`, {
              role: prev.role,
              rules: prev.rules,
              craft: prev.craft,
              few_shot_examples: fewShots.map((s) => s.trim()).filter(Boolean).slice(0, 3),
              ...(prev.samples.length ? { style_samples: prev.samples } : {}),
              banned_words: mergedBanned.map((w) => w.trim()).filter(Boolean).slice(0, 100),
              tic_patterns: mergedTics
                .filter((t) => t.pattern.trim() !== "")
                .map((t) => ({ ...t, name: t.name.trim(), description: t.description.trim() }))
                .slice(0, 20),
            });
            if (snap)
              snapshotLoaded({ ...snap, role: prev.role, rules: prev.rules, craft: prev.craft, banned: mergedBanned, tics: mergedTics });
          })();
          toast.success("已撤销，恢复采纳前内容");
        },
      });
    } catch (e: unknown) {
      setError((e as Error).message || "采纳失败，可重试");
    } finally {
      setDistillBusy(false);
    }
  }

  // ── 渲染 ─────────────────────────────────────────────────────────
  if (loading) return <p className="opt">加载中…</p>;

  // 页签徽标三态（c-style-kb-fill）：三区全空＝未填；与加载快照一致＝未改动；否则已自定义。
  let changed = 0;
  const preset = presetRef.current;
  if (preset) {
    if (role.trim() !== preset.role.trim()) changed += 1;
    if (JSON.stringify(rules.map((r) => r.trim()).filter(Boolean)) !== JSON.stringify(preset.rules))
      changed += 1;
    if (JSON.stringify(craft.map((c) => c.trim()).filter(Boolean)) !== JSON.stringify(preset.craft))
      changed += 1;
  }
  const styleBlank =
    !role.trim() && !rules.some((r) => r.trim()) && !craft.some((c) => c.trim());

  const totalSel =
    (samples?.files ?? []).filter((f) => selFiles.has(f.name)).reduce((a, f) => a + f.chars, 0) +
    (samples?.chapters ?? []).filter((c) => selChapters.has(c.id)).reduce((a, c) => a + c.chars, 0);
  const inRange = !!samples && totalSel >= samples.min && totalSel <= samples.max;
  const showDistill = distillView !== "closed";

  const STEPS: Array<[number, string, string]> = [
    [1, "读样本，逐段标注写法", "哪段在叙述、哪段在对话、情绪藏在动作里还是说出口"],
    [2, "统计写法习惯", "句长、对话占比、爱用的词、情绪怎么外化——拿数字说话"],
    [3, "归纳成六行基线和画像", "数字归基线（写章按「约 X（±容差）」执行），人话归画像（等你确认）"],
    [4, "学出文风草稿", "这本书怎么叙事、守什么规矩、用什么手法，外加几段能照着写的原文——确认后写进文字文风"],
  ];

  return (
    <div>
      {error && (
        <p className="opt" style={{ color: "var(--err)" }} data-od-id="style-error">
          {error}
        </p>
      )}

      <div className="ptabs" data-od-id="style-tabs" role="tablist">
        <button
          className={`ptab${tab === "text" ? " on" : ""}`}
          type="button"
          role="tab"
          aria-selected={tab === "text"}
          data-tab="text"
          data-od-id="ptab-text"
          onClick={() => setTab("text")}
        >
          文字文风
          <span className={`badge ${styleBlank ? "empty" : changed > 0 ? "warn" : "ok"}`} data-od-id="style-tab-badge">
            {styleBlank ? "未填" : changed > 0 ? `已自定义 · ${changed} 处` : "未改动"}
          </span>
        </button>
        <button
          className={`ptab${tab === "quant" ? " on" : ""}`}
          type="button"
          role="tab"
          aria-selected={tab === "quant"}
          data-tab="quant"
          data-od-id="ptab-quant"
          onClick={() => setTab("quant")}
        >
          量化参数
          <span className="ptab-pro">{tierLabel(minTierOf("style-quant"))}</span>
          <span className={`badge ${quantReady ? "acc" : "empty"}`} data-od-id="quant-tab-badge">
            {quantReady ? "已蒸馏" : "未蒸馏"}
          </span>
        </button>
      </div>

      {tab === "text" ? (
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
            sum={`已填 ${banned.filter((w) => w.trim()).length} 条 · 出现在正文即拦；蒸馏学到的词自动并入去重`}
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

          <Cfg
            title="文风例句"
            tag="1–3 条"
            sum="最能代表目标文风的完整句子，AI 写章时照着这个手感写"
          >
            <div data-od-id="list-fewshots" data-ai-field="fewShots">
              <ListEditor
                items={fewShots}
                onChange={setFewShots}
                maxItems={3}
                placeholder="如：雨点砸在铁皮棚上，他没有抬头。"
              />
            </div>
            <p className="opt" style={{ marginTop: 6 }}>
              将作为案例段透传进整章写作提示词；没有也可以——蒸馏会替你从正文里挑。
            </p>
          </Cfg>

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
      ) : (
        <div data-od-id="style-quant-tab">
          {!quantReady && !showDistill && (
            <div className="sub-empty" data-od-id="quant-empty">
              <p className="se-t">还没有量化参数</p>
              <p className="se-s">
                只用「文字文风」就能写出合格的一章。
                <br />
                蒸馏是会员功能：交 3,000–10,000 字你认可的案例，AI 学出六行基线。
              </p>
              <div style={{ display: "flex", gap: 10, justifyContent: "center", flexWrap: "wrap" }}>
                <button
                  className="btn btn-primary"
                  type="button"
                  data-od-id="btn-open-paste"
                  onClick={() => setPasteOpen(true)}
                >
                  粘贴文本蒸馏
                </button>
                <button
                  className="btn btn-secondary"
                  type="button"
                  data-od-id="btn-open-distill"
                  onClick={() => void openDistill()}
                >
                  从文件/章节选样本
                </button>
              </div>
            </div>
          )}

          {quantReady && !showDistill && quant && (
            <div data-od-id="quant-panel">
              <div className="dims-meta">
                <span>主卡 general</span>
                <span className="num">v{quant.history.length || 1}</span>
                <span>{quant.updated_at || "—"}</span>
                <span className="num">{quant.sample_chars.toLocaleString()} 字样本</span>
                <span className="spacer" />
                <span>写章时按「约 X（±容差）」执行——章节的变化由写章 AI 按剧情自行调节</span>
                <span className="spacer" />
                <button
                  className="text-btn"
                  type="button"
                  data-od-id="btn-redistill"
                  onClick={() => void openDistill()}
                >
                  重新蒸馏
                </button>
              </div>
              <div className="dims" data-od-id="quant-baseline">
                {BASELINE_ROWS.map(([key, label]) => {
                  const row = quant.baseline[key];
                  if (!row) return null;
                  return (
                    <div className="bx-row" key={key}>
                      <div className="bx-head">
                        <span className="bx-name">{label}</span>
                        <button
                          className={`lock-btn${row.locked ? " on" : ""}`}
                          type="button"
                          data-od-id={`lock-${key}`}
                          aria-pressed={row.locked}
                          onClick={() => void toggleLock(key, !row.locked)}
                        >
                          {row.locked ? "已锁定 · 重蒸馏跳过" : "锁定"}
                        </button>
                      </div>
                      <div className="bx-vals">
                        约 {row.value}（±{row.tolerance}%）
                      </div>
                    </div>
                  );
                })}
              </div>
              {Object.keys(quant.details || {}).length > 0 && (
                <Cfg
                  title="统计明细"
                  tag="九维全量"
                  sum="蒸馏的原始账，只读——界面只常用上面 6 行，账本留给校准与争议"
                >
                  <div data-od-id="quant-details">
                    {Object.entries(quant.details).map(([k, v]) => (
                      <div className="det-row" key={k}>
                        <span className="dk">{k}</span>
                        <span className="dv2">{String(v)}</span>
                      </div>
                    ))}
                  </div>
                </Cfg>
              )}
              <p className="quant-note" data-od-id="quant-note">
                章节的量化变化不在这里设——写章的 AI 按本章剧情自行调节，容差就是它的法定空间；调节结果在章纲确认与写作现场可见。
              </p>
            </div>
          )}

          {showDistill && (
            <div data-od-id="distill-panel">
              {distillView !== "portrait" && (
                <>
                  {pasteText ? (
                    <div className="sample-box" data-od-id="distill-paste-source">
                      <div className="sample-row">
                        <span className="s-name">粘贴文本</span>
                        <span className="s-cnt num">{countSampleChars(pasteText).toLocaleString()} 字</span>
                      </div>
                      <div className="sample-total">
                        <span>本次蒸馏用你粘贴的文本；换文件/章节请先「取消」再重新选。</span>
                      </div>
                    </div>
                  ) : (
                    <div className="sample-box" data-od-id="distill-samples">
                      <div style={{ display: "flex", justifyContent: "flex-end" }}>
                        <button
                          className="text-btn"
                          type="button"
                          data-od-id="btn-open-paste"
                          onClick={() => setPasteOpen(true)}
                        >
                          直接粘贴文本
                        </button>
                      </div>
                    {(samples?.files ?? []).map((f) => (
                      <label className="sample-row" key={f.name}>
                        <input
                          type="checkbox"
                          checked={selFiles.has(f.name)}
                          onChange={(e) => {
                            const n = new Set(selFiles);
                            if (e.target.checked) n.add(f.name);
                            else n.delete(f.name);
                            setSelFiles(n);
                          }}
                        />
                        <span className="s-name">novel-samples/{f.name}</span>
                        <span className="s-cnt num">{f.chars.toLocaleString()} 字</span>
                      </label>
                    ))}
                    {(samples?.chapters ?? []).map((c) => (
                      <label className="sample-row" key={c.id}>
                        <input
                          type="checkbox"
                          checked={selChapters.has(c.id)}
                          onChange={(e) => {
                            const n = new Set(selChapters);
                            if (e.target.checked) n.add(c.id);
                            else n.delete(c.id);
                            setSelChapters(n);
                          }}
                        />
                        <span className="s-name">{c.label}</span>
                        <span className="s-cnt num">{c.chars.toLocaleString()} 字</span>
                      </label>
                    ))}
                    <div className="sample-total">
                      <span>
                        合计 <b className="num">{totalSel.toLocaleString()}</b> 字
                        {samples != null &&
                          `（区间 ${samples.min.toLocaleString()}–${samples.max.toLocaleString()}）`}
                      </span>
                      {samples != null && !samples.in_range && totalSel > 0 && (
                        <span className="opt">{samples.hint}</span>
                      )}
                    </div>
                    </div>
                  )}

                  {(distillStep > 0 || distillBusy) && (
                    <div className="sample-box" style={{ marginTop: 12 }} data-od-id="distill-steps">
                      {STEPS.map(([no, t, d]) => {
                        const done = distillStep >= no;
                        return (
                          <div className={`dist-step${done ? "" : " pending"}`} key={no}>
                            <span className="ds-no">{no}</span>
                            <span className="ds-b">
                              <b>{t}</b>
                              <i>{d}</i>
                            </span>
                            {done && (
                              <span className="ds-ok">
                                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" width="12" height="12">
                                  <path d={CHECK_PATH} />
                                </svg>
                                完成
                              </span>
                            )}
                          </div>
                        );
                      })}
                    </div>
                  )}

                  <div className="pz-act" style={{ marginTop: 12 }}>
                    <button
                      className="btn btn-primary"
                      type="button"
                      data-od-id="btn-run-distill"
                      // 样本不齐才拦「从样本起跑」——带活动粘贴样本（pasteText）时文本由
                      // 粘贴链供，重启/重试照放行（进度复位到 0 后不得把粘贴重试拦死）
                      disabled={
                        distillBusy ||
                        (distillStep === 0 && !pasteText && samples != null && !inRange)
                      }
                      onClick={() =>
                        // 粘贴链重试必须显式从 step1 起跑：state distillStep 可能还挂着
                        // 旧蒸馏的步数（甚至旧 draft 的步数），而带 text 的 step1 是重启语义
                        void runSteps(1, false, pasteText ? { text: pasteText, startStep: 0 } : undefined)
                      }
                    >
                      {distillBusy ? "蒸馏中…" : distillStep === 0 ? "开始蒸馏" : "继续蒸馏"}
                    </button>
                    <button className="btn btn-ghost" type="button" onClick={() => closeDistill()}>
                      取消
                    </button>
                    {samples != null && !samples.in_range && distillStep === 0 && !pasteText && (
                      <span className="opt">{samples.hint}</span>
                    )}
                  </div>
                </>
              )}

              {distillView === "portrait" && draft?.step3?.portrait && (
                <div className="portrait" data-od-id="author-portrait">
                  <div className="pz-head">作者画像</div>
                  <p className="pz-note">
                    以下是你文风在 AI 眼里的理解——不是文学评价，AI 会照着这个写。哪里不对直接说。
                  </p>
                  <p>{draft.step3.portrait}</p>
                  <p className="pz-ask">读起来像你的写法吗？不像 → 直接说「不像」，我会再学一次。</p>
                  {draft.step3.rows && (
                    <div style={{ marginTop: 12 }} data-od-id="portrait-baseline-preview">
                      <div className="pz-head">落卡基线预览</div>
                      <p className="pz-note" style={{ marginBottom: 8 }}>
                        确认后原样写入量化参数；带「保留上一版」的行是你的锁定行——这次不更新。
                      </p>
                      {BASELINE_ROWS.map(([key, label]) => {
                        const row = draft.step3?.rows?.[key];
                        if (!row) return null;
                        const prev = quant?.baseline?.[key];
                        return (
                          <div className="bx-row" key={key}>
                            <div className="bx-head">
                              <span className="bx-name">{label}</span>
                              {prev && prev.locked && <span className="badge empty">保留上一版</span>}
                            </div>
                            <div className="bx-vals">
                              {/* 锁定行落卡＝{**新行, value: 上一版}——value 保留旧值，容差取新构建行值（评审 P2：预览＝落卡逐字段一致） */}
                              {prev && prev.locked
                                ? `约 ${prev.value || "（上一版为空）"}（±${row.tolerance}%）`
                                : `约 ${row.value}（±${row.tolerance}%）`}
                            </div>
                          </div>
                        );
                      })}
                    </div>
                  )}
                  {draft?.step4 && learn ? (
                    <div style={{ marginTop: 12 }} data-od-id="learn-text-layer">
                      <div className="pz-head">文风草稿</div>
                      <p className="pz-note" style={{ marginBottom: 8 }}>
                        从样本里学来的文风，可以直接改；勾了哪块才写进哪块，没勾的不动。
                      </p>
                      <label className="opt" style={{ display: "flex", alignItems: "center", gap: 6 }}>
                        <input
                          type="checkbox"
                          checked={adoptRules}
                          onChange={(e) => setAdoptRules(e.target.checked)}
                          data-od-id="learn-adopt-rules"
                        />
                        把身份、硬约束和手法换成草稿里的
                      </label>
                      <div style={{ margin: "6px 0 0 24px" }}>
                        <input
                          className="input"
                          value={learn.role}
                          placeholder="叙事身份（一句话）"
                          onChange={(e) => setLearn({ ...learn, role: e.target.value })}
                          data-od-id="learn-role"
                        />
                        <div style={{ marginTop: 6 }} data-od-id="learn-rules">
                          <ListEditor
                            items={learn.rules}
                            onChange={(items) => setLearn({ ...learn, rules: items })}
                            maxItems={16}
                            placeholder="规矩写具体点，读了就能照着做"
                          />
                        </div>
                        <div style={{ marginTop: 6 }} data-od-id="learn-craft">
                          <ListEditor
                            items={learn.craft}
                            onChange={(items) => setLearn({ ...learn, craft: items })}
                            maxItems={8}
                            placeholder="手法写清楚怎么用"
                          />
                        </div>
                      </div>
                      <label className="opt" style={{ display: "flex", alignItems: "center", gap: 6, marginTop: 8 }}>
                        <input
                          type="checkbox"
                          checked={adoptSamples}
                          onChange={(e) => setAdoptSamples(e.target.checked)}
                          data-od-id="learn-adopt-samples"
                        />
                        带上示范段（替换现有的）——写正文时 AI 照着这个腔调写
                      </label>
                      <div className="ss-list" style={{ margin: "6px 0 0 24px" }} data-od-id="learn-samples">
                        {learn.samples.map((s, i) => (
                          <div className="ss-row" key={`${i}-${s.slice(0, 10)}`}>
                            <p className="ss-txt">{s}</p>
                            <button
                              type="button"
                              className="btn btn-ghost btn-sm"
                              aria-label={`删除示范段${i + 1}`}
                              onClick={() => setLearn({ ...learn, samples: learn.samples.filter((_, j) => j !== i) })}
                            >
                              删除
                            </button>
                          </div>
                        ))}
                      </div>
                      <div className="pz-act" style={{ marginTop: 10 }}>
                        <button
                          className="btn btn-primary"
                          type="button"
                          data-od-id="btn-learn-adopt"
                          disabled={distillBusy || (!adoptRules && !adoptSamples)}
                          onClick={() => void adoptLearn()}
                        >
                          写进文风设定
                        </button>
                        <button
                          className="btn btn-ghost"
                          type="button"
                          data-od-id="btn-learn-reextract"
                          disabled={distillBusy || pasteRouteDraft}
                          title={pasteRouteDraft ? "粘贴的样本不会保存，重新粘贴蒸馏一次后才能重学" : undefined}
                          onClick={() => void runSteps(1, true, { startStep: 3 })}
                        >
                          重新提取
                        </button>
                      </div>
                    </div>
                  ) : (
                    draft?.step3?.portrait && (
                      <div style={{ marginTop: 12 }} data-od-id="learn-unavailable">
                        <p className="opt">
                          {pasteRouteDraft
                            ? "粘贴的样本不会保存，这一步补不了——重新粘贴蒸馏一次就行。"
                            : "文风草稿还没学出来，点下面按钮再试一遍。"}
                        </p>
                        {!pasteRouteDraft && (
                          <button
                            className="btn btn-ghost"
                            type="button"
                            data-od-id="btn-learn-retry"
                            disabled={distillBusy}
                            onClick={() => void runSteps(1, false, { startStep: 3 })}
                          >
                            再试一次
                          </button>
                        )}
                      </div>
                    )
                  )}
                  <div className="pz-act">
                    <button
                      className="btn btn-primary"
                      type="button"
                      data-od-id="btn-portrait-keep"
                      disabled={distillBusy}
                      onClick={() => void commitPortrait()}
                    >
                      就是这样，落卡
                    </button>
                    <button
                      className="btn btn-ghost"
                      type="button"
                      data-od-id="btn-portrait-retry"
                      disabled={distillBusy}
                      onClick={() => {
                        setDistillView("steps");
                        void runSteps(3, true);
                      }}
                    >
                      不像，再学一次
                    </button>
                    <button
                      className="btn btn-ghost"
                      type="button"
                      data-od-id="btn-portrait-later"
                      disabled={distillBusy}
                      onClick={() => closeDistill()}
                    >
                      取消，稍后再说
                    </button>
                  </div>
                </div>
              )}
            </div>
          )}
        </div>
      )}

      <StylePasteModal
        open={pasteOpen}
        onClose={() => setPasteOpen(false)}
        onSubmit={(t) => void startPasteDistill(t)}
      />

      {/* AI 出卡确认弹窗：润色（三区对照）/ 锚定体检（报告）/ 例句提炼（列表）共用。
          与粘贴蒸馏弹窗互斥（一时刻一弹窗；蒸馏流打开粘贴时禁开本卡）。 */}
      <AiCardModal
        open={cardOpen && !pasteOpen}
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
            : cardAction === "polish" && polishOut
            ? {
                label: "AI 起草 · 文字文风三区（前后对照）",
                kind: "struct",
                adoptText: "采纳 · 覆盖三区",
                cached: cardCached,
                node: (
                  <div>
                    <p style={{ margin: "4px 0" }}>
                      <b>叙事身份</b>
                      <span style={{ color: "var(--muted)" }}>（原 {role.trim().length || "0"} 字）</span>
                      ：{polishOut.role}
                    </p>
                    <p style={{ margin: "4px 0" }}>
                      <b>硬约束</b>
                      <span style={{ color: "var(--muted)" }}>
                        （原 {rules.map((r) => r.trim()).filter(Boolean).length} 条）
                      </span>
                      ：{polishOut.rules.filter(Boolean).join("；")}
                    </p>
                    <p style={{ margin: "4px 0" }}>
                      <b>描写手法</b>
                      <span style={{ color: "var(--muted)" }}>
                        （原 {craft.map((c) => c.trim()).filter(Boolean).length} 条）
                      </span>
                      ：{polishOut.craft.filter(Boolean).join("；")}
                    </p>
                    <p style={{ margin: "8px 0 0", fontSize: 11.5, color: "var(--muted)" }}>
                      确认后三区整体覆盖（可一步撤销）；只改想改的，取消后手改即可。
                    </p>
                  </div>
                ),
                adopt: adoptPolish,
              }
            : cardAction === "check" && checkSink
              ? {
                  label: "AI 体检 · 文字文风三区锚定 × 禁用词（同源）",
                  kind: "report",
                  cached: cardCached,
                  node: (
                    <>
                      {checkSink.checks.map((c, i) => (
                        <div className="chk-line" key={i}>
                          <span className="chk-name">{c.name}</span>
                          <span className={`chk-res ${checkResClass(c.res)}`}>{c.res}</span>
                          <span className="chk-note">{c.note}</span>
                        </div>
                      ))}
                      {checkSink.verdict && (
                        <p className="opt" style={{ marginTop: 6 }}>
                          {checkSink.verdict}
                        </p>
                      )}
                    </>
                  ),
                }
              : cardAction === "fewshot" && fewshotOut
                ? {
                    label: "AI 提炼 · 例句（来自已归档正文）",
                    kind: "struct",
                    adoptText: "采纳 · 写入例句区",
                    cached: cardCached,
                    node: (
                      <div>
                        {fewshotOut.map((line, i) => (
                          <p key={i} style={{ margin: "6px 0" }}>
                            <span className="c-tag">例 {i + 1}</span>
                            {line}
                          </p>
                        ))}
                        <p style={{ margin: "8px 0 0", fontSize: 11.5, color: "var(--muted)" }}>
                          确认后替换例句区现有内容（可一步撤销）。
                        </p>
                      </div>
                    ),
                    adopt: adoptFewshot,
                  }
                : null
        }
        running={aiRunning}
        error={aiRunning ? undefined : cardError}
        version={cardAction && cardAction !== "kb" ? versions[cardAction] : undefined}
        onClose={() => setCardOpen(false)}
        onRegenerate={
          cardAction && cardAction !== "kb" ? () => void runCardRequest(cardAction) : undefined
        }
        data-testid="style-ai-card"
      />
    </div>
  );
});

export default StyleSettingForm;
