// ── GenreSettingForm ──────────────────────────────────────────────────────
// 题材设定面板（genre-signup-redesign tasks 4.1 / D18·D19 新契约）：
//   六格 = 01 题材目录（大类必选 + 子类可选，落 story KV）+ 02 主要看什么
//   + 03 绝对禁止 + 04 吃苦指数 + 05 本小说斗什么（2026-09-10 起五格：06 剧情轨道
//     已退役——它与「主线规划」是同一个概念，一处两存违反本体纪律，主线归 story-arc）。
//   每格 = 编号 + 怎么填（m-why）+ 成书视角去处（m-use）。
//
// 存储契约（对外七字段 JSON；01 落 story KV，其余关系化落 4 张表）：
//   01 → theme + sub_genre（题材目录，见 lib/themeCatalog.ts；后端按目录校验，未知 400）
//   02 → promise_note(≤200，**主输入＝一句话**，AI 给完整草稿、作家可改)
//        + core_promise(≤60，短标签：起点胶囊/AI 写入，不单独设输入框)
//   03 → forbidden_list[{tagId|text}]   04 → cost_ratio(1-10)
//   05 → battlefield[]（tagId 或自定义文本）
// 空值统一："" / 空白 / [] / null 等价未填（后端 Pydantic + CHECK 同口径）。
// AI 建议进弹窗出卡确认（c-settings-ai-confirm-modal），确认才写回控件。

import { forwardRef, useCallback, useEffect, useImperativeHandle, useLayoutEffect, useMemo, useRef, useState } from "react";
import { api } from "@/lib/api";
import { toast } from "@/lib/toast";
import { Ico, P } from "@/components/icons";
import { useDirtyState } from "@/hooks/useDirtyState";
import { AutoWriteSkippedError, FieldNotVisibleError, useAssistantFieldFill } from "@/hooks/useAssistantFieldFill";
import { useSerialSave } from "@/hooks/useSerialSave";
import { genreAi, aiBlockReason, type GenreAiField } from "@/lib/ai";
import { settingsPanelCommand } from "@/lib/chatRegistry";
import AiCardModal, { type AiCardState } from "./AiCardModal"; // 休眠：收编后仅「换一个」等旧路径残留，清理挂 c-agent-panel-consolidate 收尾
import { RestoreHint, useChangeReceipt } from "./ChangeReceipt";
import { type SettingSaveHandle } from "./FormField";
import {
  GENRE_FLAVORS,
  GENRE_LIMITS,
  GENRE_VOCAB,
  costSentence,
  vocabLabel,
  type VocabKind,
} from "@/lib/genreVocab";
import { THEMES, subThemeEntry, themeEntry, type SubTheme } from "@/lib/themeCatalog";
import { volumePacingApi, type PacingPresetsResult } from "@/lib/volumePacingApi";
import { PACING_PRESET_DEFAULT_KEY } from "@/lib/volumePacingMeta";

// ── Props / Handle ───────────────────────────────────────────────────────

interface GenreSettingFormProps {
  projectId: string;
  settingKey: string;
  onDirtyChange?: (dirty: boolean) => void;
  /** 面板「让助手办」分派（c-agent-panel-consolidate）：消息直发 dock */
  onAskAssistant?: (message: string) => void;
  /** 改动回执（一键改变内容类动作在脚部留一条 + 一步撤销；用户 2026-09-10 拍板）。 */
  onReceiptChange?: (r: import("./ChangeReceipt").ChangeReceiptState | null) => void;
  /** 本书书名——题材 AI 入参 title 的来源。 */
  novelName?: string;
  /** 保存成功（题材落库后）：父层据此重新征询「从知识库导入 / 我自己设定」。 */
  onSaved?: (theme: string) => void;
}

/** 题材面板句柄：save 落库；runAi 由右栏 AI 卡片调用（tasks 4.2）。 */
export type GenreHandle = SettingSaveHandle & {
  /** 运行某格 AI，结果进弹窗出卡（缓存重开免请求，D9）。
   *  opts.multi：02 专用「多给几个看点」（后端 multi_point=true，返回 1-3 条数组）。 */
  runAi: (field: GenreAiField, opts?: { multi?: boolean }) => Promise<void>;
  /** 助手可见写回（c-agent-visible-page-fill）：只保存本次字段，未就绪/不可见返回 null。 */
  applyAssistantField: (
    field: string,
    value: unknown,
    meta?: { label?: string; auto?: boolean },
  ) => Promise<string | null>;
};

export type { GenreAiField };

export const GENRE_AI_FIELDS: GenreAiField[] = [
  "core_promise",
  "forbidden_list",
  "cost_ratio",
  "battlefield",
];

/** 五行 AI 的字段 → 结果区标题（原型 ZONE_LABEL 同文案）。 */
const AI_LABEL: Record<GenreAiField, string> = {
  core_promise: "出爽点",
  forbidden_list: "划红线",
  cost_ratio: "掂掂代价",
  battlefield: "定对手",
};

// ── 契约数据形态 ─────────────────────────────────────────────────────────

interface ForbiddenItem {
  tagId?: string;
  text?: string;
}

/** tagId → 中文标签：先查接口下发的候选源（含库内自定义词汇），再退回本地镜像。
 *
 * **绝不要把 tagId（英文 slug，如 forbidden:no-free-powerup）直接显示给作者**——
 * 03「绝对禁止」的结果区曾漏了这一步，AI 建议原样打出英文 id（05 有映射，03 没有）。
 */
function labelFor(id: string, pools: Array<{ id: string; label: string }>): string {
  return pools.find((p) => p.id === id)?.label ?? vocabLabel(id);
}

/** 词汇引用形态（kind:slug）：05 手填框拒收——后端保存按前缀把这类值落成 vocab 引用，
 *  手造 id 不在 genre_vocab 里 → FK 违例＝保存 500（同 spec「像机器标识的值 SHALL NOT
 *  落成自定义文本」的口径，AI 采纳路径有归一化拦，手填路径在这里拦）。 */
const VOCAB_REF_RE = /^(?:promise|forbidden|battlefield):/;

/** 01 选择器的一行：大类（＝只归大类）或「大类 + 子类」。 */
type ThemeRow =
  | { kind: "theme"; theme: string; sub?: undefined }
  | { kind: "sub"; theme: string; sub: SubTheme };

interface GenrePayload {
  /** 01 题材目录（大类/子类）——落 story KV，与简介同族。 */
  theme: string;
  sub_genre: string;
  core_promise: string;
  promise_note: string;
  forbidden_list: ForbiddenItem[];
  cost_ratio: number | null;
  battlefield: string[];
}

const EMPTY: GenrePayload = {
  theme: "",
  sub_genre: "",
  core_promise: "",
  promise_note: "",
  forbidden_list: [],
  cost_ratio: null,
  battlefield: [],
};

const GENRE_FIELD_LABEL: Record<string, string> = {
  theme: "题材",
  sub_genre: "子类",
  core_promise: "主要看什么",
  promise_note: "主要看什么",
  forbidden_list: "绝对禁止",
  cost_ratio: "吃苦指数",
  battlefield: "本小说斗什么",
};

/** 可见写回：把助手/工具给的字段值归一成面板的形状（core_promise 对象/数组拆成
 *  标签+句子；battlefield 的 tagId/text 归一成字符串；空值拒写返回 null）。 */
export function normalizeGenreAssistantValue(
  field: string,
  value: unknown,
): Partial<GenrePayload> | null {
  if (field === "core_promise") {
    if (Array.isArray(value)) {
      const notes = value
        .map((item) =>
          item && typeof item === "object"
            ? String((item as Record<string, unknown>).note ?? (item as Record<string, unknown>).value ?? "").trim()
            : String(item ?? "").trim(),
        )
        .filter(Boolean);
      return notes.length
        ? { core_promise: "", promise_note: notes.join("\n").slice(0, GENRE_LIMITS.promiseNote) }
        : null;
    }
    if (value && typeof value === "object") {
      const o = value as Record<string, unknown>;
      const out: Partial<GenrePayload> = {
        core_promise: String(o.value ?? "").trim().slice(0, GENRE_LIMITS.corePromise),
      };
      const note = String(o.note ?? "").trim();
      if (note) out.promise_note = note.slice(0, GENRE_LIMITS.promiseNote);
      return out.core_promise || out.promise_note ? out : null;
    }
    const tag = String(value ?? "").trim().slice(0, GENRE_LIMITS.corePromise);
    return tag ? { core_promise: tag } : null;
  }
  if (field === "promise_note") {
    const note = String(value ?? "").trim().slice(0, GENRE_LIMITS.promiseNote);
    return note ? { promise_note: note } : null;
  }
  if (field === "forbidden_list") {
    const list = Array.isArray(value)
      ? value
          .map((item) =>
            item && typeof item === "object"
              ? (item as ForbiddenItem)
              : { text: String(item ?? "").trim() },
          )
          .filter((item) => item.tagId || item.text)
      : [];
    return list.length ? { forbidden_list: list } : null;
  }
  if (field === "battlefield") {
    const list = Array.isArray(value)
      ? value
          .map((item) =>
            item && typeof item === "object"
              ? String((item as Record<string, unknown>).tagId ?? (item as Record<string, unknown>).text ?? "").trim()
              : String(item ?? "").trim(),
          )
          .filter(Boolean)
      : [];
    return list.length ? { battlefield: list } : null;
  }
  if (field === "cost_ratio") {
    const n = Number(value);
    return Number.isFinite(n) && n >= 1 && n <= 10 ? { cost_ratio: Math.round(n) } : null;
  }
  if (field === "theme") {
    const theme = String(value ?? "").trim();
    return theme ? { theme } : null;
  }
  if (field === "sub_genre") {
    const sub = String(value ?? "").trim();
    return sub ? { sub_genre: sub } : null;
  }
  return null;
}

function normalize(raw: unknown): GenrePayload {
  const d = (raw ?? {}) as Partial<GenrePayload>;
  const cost = d.cost_ratio;
  return {
    theme: (d.theme ?? "").toString(),
    sub_genre: (d.sub_genre ?? "").toString(),
    core_promise: (d.core_promise ?? "").toString(),
    promise_note: (d.promise_note ?? "").toString(),
    forbidden_list: Array.isArray(d.forbidden_list)
      ? d.forbidden_list.filter((x): x is ForbiddenItem => !!x && typeof x === "object")
      : [],
    cost_ratio: typeof cost === "number" && cost >= 1 && cost <= 10 ? cost : null,
    battlefield: Array.isArray(d.battlefield) ? d.battlefield.filter(Boolean).map(String) : [],
  };
}

/** 候选源（接口失败时回退本地镜像，保证胶囊可用）。 */
function useCandidates() {
  const [promise, setPromise] = useState(() =>
    GENRE_VOCAB.filter((e) => e.kind === "promise"),
  );
  const [forbidden, setForbidden] = useState(() =>
    GENRE_VOCAB.filter((e) => e.kind === "forbidden"),
  );
  const [battlefield, setBattlefield] = useState(() =>
    GENRE_VOCAB.filter((e) => e.kind === "battlefield"),
  );
  useEffect(() => {
    let cancelled = false;
    api
      .get("/genres/candidates")
      .then((d: Record<string, Array<{ id: string; label: string }>> | null) => {
        if (cancelled || !d) return;
        const pick = (kind: VocabKind) =>
          (d[kind] ?? []).map((e, i) => ({ id: e.id, kind, label: e.label, sort: i * 10 }));
        if (d.promise?.length) setPromise(pick("promise"));
        if (d.forbidden?.length) setForbidden(pick("forbidden"));
        if (d.battlefield?.length) setBattlefield(pick("battlefield"));
      })
      .catch(() => {
        /* 回退本地镜像，不阻断填写 */
      });
    return () => {
      cancelled = true;
    };
  }, []);
  return { promise, forbidden, battlefield };
}

// ── 一格的外壳（编号 + 名称 + 怎么填 + 成书去处 + 内容）───────────────────

function Mod({
  no,
  name,
  why,
  use,
  children,
}: {
  no: string;
  name: string;
  why: string;
  use: React.ReactNode;
  children: React.ReactNode;
}) {
  return (
    <div className="mod">
      <div className="mod-head">
        <span className="m-no">{no}</span>
        <span className="m-name">{name}</span>
        <span className="m-why">{why}</span>
        <span className="m-use">{use}</span>
      </div>
      {children}
    </div>
  );
}

/** 02 多看点勾选器（局部 state：结果节点缓存在 sinks 里，勾选态必须活在组件内）。 */
function PointChooser({
  points,
  onAdopt,
}: {
  points: Array<{ value: string; note: string }>;
  onAdopt: (p: { core_promise: string; promise_note: string }) => void;
}) {
  const [picked, setPicked] = useState<number[]>([]);
  const join = (idx: number[]) =>
    idx
      .map((i) => points[i].note)
      .filter(Boolean)
      .join("；")
      .slice(0, GENRE_LIMITS.promiseNote);
  return (
    <div data-od-id="multi-points">
      {points.map((pt, i) => (
        <label className="mpt-row" key={`${pt.value}-${i}`}>
          <input
            type="checkbox"
            data-od-id={`multi-pick-${i}`}
            checked={picked.includes(i)}
            onChange={(e) =>
              setPicked((prev) =>
                e.target.checked
                  ? [...prev, i].sort((a, b) => a - b)
                  : prev.filter((x) => x !== i),
              )
            }
          />
          <span>
            <b>{pt.value}</b>
            {pt.note && <span className="mpt-note">：{pt.note}</span>}
          </span>
        </label>
      ))}
      <p className="mpt-act">
        <button
          type="button"
          className="btn btn-secondary"
          data-od-id="multi-adopt"
          disabled={picked.length === 0}
          onClick={() =>
            onAdopt(
              // 单选＝标签 + 那句话；多选＝只拼那句话（单一标签表达不了多个看点）
              picked.length === 1
                ? { core_promise: points[picked[0]].value, promise_note: join(picked) }
                : { core_promise: "", promise_note: join(picked) },
            )
          }
        >
          {picked.length > 1 ? `采纳勾选的 ${picked.length} 条` : "采纳勾选的这条"}
        </button>
        <span className="mpt-hint">也可以一条都不勾，直接在左边自己写</span>
      </p>
    </div>
  );
}

// ── Main ─────────────────────────────────────────────────────────────────

const GenreSettingForm = forwardRef<GenreHandle, GenreSettingFormProps>(function GenreSettingForm(
  { projectId, settingKey, onDirtyChange, onReceiptChange, novelName, onSaved, onAskAssistant },
  ref,
) {
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [data, setData] = useState<GenrePayload>(EMPTY);
  /** 02 起点胶囊的高亮＝纯 UI 标记（起点来自哪颗），不落库、不计入判据；再点取消。 */
  const [flavorKey, setFlavorKey] = useState<string | null>(null);
  const [customForbidden, setCustomForbidden] = useState("");
  const [customBattlefield, setCustomBattlefield] = useState("");
  const loadedRef = useRef(false);
  const { snapshotLoaded, markSaved, markDirty, getSnapshot } = useDirtyState(data, onDirtyChange);
  const cand = useCandidates();
  const { record: recordChange, clear: clearReceipt } = useChangeReceipt(onReceiptChange);
  /** 采纳瞬间的 data：AI 结果节点缓存在 sinks state 里，其 onAdopt 闭包停在
      「点右栏那一行」那次渲染 —— 撤销若用它做基准，会抹掉结果到达后作家自己敲的字。 */
  const dataRef = useRef(data);
  useLayoutEffect(() => {
    dataRef.current = data;
  });
  /** 滑块：拖动前的值（松手才出回执；拖回原值则清回执）。未设用 `armed` 记「从未设拖到 N」。 */
  const costBaseRef = useRef<number | null>(null);
  const costArmedRef = useRef(false);
  const commitCost = useCallback(() => {
    if (!costArmedRef.current) return; // 没经历「拖/聚焦」的变更（如 AI 写入）不记回执
    costArmedRef.current = false;
    const from = costBaseRef.current;
    const to = data.cost_ratio;
    if (to === null) return;
    if (from === to) {
      clearReceipt(); // 拖了一圈回到原值：这次不算改动，清掉上一条回执
      return;
    }
    recordChange(
      from === null ? `已把吃苦指数从未设调到 ${to}` : `已把吃苦指数从 ${from} 调到 ${to}`,
      () => {
        /* 值已在拖动中落地 */
      },
      () => setData((cur) => ({ ...cur, cost_ratio: from })),
    );
  }, [data.cost_ratio, recordChange, clearReceipt]);
  /** 02 句子的"打开时原值"（自己敲的字 → 失焦后给「恢复到打开时的原文」）。 */
  const noteBaseRef = useRef("");
  const [noteHint, setNoteHint] = useState(false);

  // ── 加载 ──────────────────────────────────────────────────────────
  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    api
      .get(`/novels/${projectId}/settings/${settingKey}`)
      .then((d: unknown) => {
        if (cancelled) return;
        const norm = normalize(d);
        setData(norm);
        noteBaseRef.current = norm.promise_note;
        setNoteHint(false);
        snapshotLoaded(norm);
      })
      .catch(() => {
        if (!cancelled) setError("加载失败");
      })
      .finally(() => {
        if (!cancelled) {
          setLoading(false);
          loadedRef.current = true;
        }
      });
    return () => {
      cancelled = true;
    };
    // snapshotLoaded 引用稳定；仅项目/键切换重拉
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId, settingKey]);

  const patch = useCallback((p: Partial<GenrePayload>) => {
    setData((prev) => ({ ...prev, ...p }));
  }, []);

  /** 可见写回：同步写 state + ref（动画帧需要即时值）。 */
  const writeFields = useCallback((next: Record<string, unknown>) => {
    const cast = next as Partial<GenrePayload>;
    dataRef.current = { ...dataRef.current, ...cast };
    setData((prev) => ({ ...prev, ...cast }));
  }, []);

  /** 字段级保存：以服务端当前卡为基线合并本次字段，不带走其它未保存编辑；
   *  快照只合并本次字段。串行队列防手动保存与自动保存互相覆盖。 */
  const saveFieldPayload = useSerialSave(
    useCallback(
      async (fields: Record<string, unknown>) => {
        const cur = (await api.get(
          `/novels/${projectId}/settings/${settingKey}`,
        )) as Record<string, unknown> | null;
        await api.put(`/novels/${projectId}/settings/${settingKey}`, {
          ...(cur ?? {}),
          ...fields,
        });
        if ("promise_note" in fields) {
          noteBaseRef.current = String(fields.promise_note ?? "");
          setNoteHint(false);
        }
        const snap = getSnapshot() as GenrePayload | null;
        snapshotLoaded({ ...(snap ?? EMPTY), ...fields });
      },
      [projectId, settingKey, getSnapshot, snapshotLoaded],
    ),
  );

  const { applyPatchVisible } = useAssistantFieldFill({
    specs: {
      promise_note: { kind: "text", maxLen: GENRE_LIMITS.promiseNote },
      core_promise: { kind: "enum" },
      forbidden_list: { kind: "list" },
      battlefield: { kind: "list" },
      cost_ratio: { kind: "number" },
      theme: { kind: "enum" },
      sub_genre: { kind: "enum" },
    },
    read: () => ({ ...dataRef.current }),
    write: writeFields,
    saveFields: saveFieldPayload,
    record: (text, revert) => recordChange(text, () => {}, revert),
    resetKey: projectId,
    isFieldDirty: (field) => {
      const snap = getSnapshot() as GenrePayload | null;
      if (!snap) return false;
      const key = field as keyof GenrePayload;
      return JSON.stringify(snap[key]) !== JSON.stringify(dataRef.current[key]);
    },
    resolveElement: (field) => {
      const key = field === "sub_genre" || field === "core_promise" ? "theme" : field;
      if (field === "core_promise") {
        return document.querySelector('[data-ai-field="promise_note"]');
      }
      return document.querySelector(`[data-ai-field="${key}"]`);
    },
  });

  const applyAssistantField = useCallback(
    async (field: string, value: unknown, meta?: { label?: string; auto?: boolean }) => {
      const next = normalizeGenreAssistantValue(field, value);
      if (!next) return null;
      const label = GENRE_FIELD_LABEL[field] ?? field;
      try {
        return await applyPatchVisible(next, {
          label: meta?.label,
          receipt: `已写进「${label}」并保存。`,
          recordText: `已写进「${label}」并保存。`,
          announce: `已写进${label}。`,
          source: meta?.auto ? "auto" : "adopt",
        });
      } catch (e) {
        if (e instanceof FieldNotVisibleError) return null;
        if (e instanceof AutoWriteSkippedError) {
          toast.info("AI 已写进书里；这个字段你正在改，没有自动填——保存后切回来看。");
          return null;
        }
        throw e;
      }
    },
    [applyPatchVisible],
  );

  // ── 01 题材选择器（Cascader 式）：展开态 / 搜索词 / 正在浏览的大类 / 键盘游标 ──
  const [themeOpen, setThemeOpen] = useState(false);
  const [themeQuery, setThemeQuery] = useState("");
  const [activeTheme, setActiveTheme] = useState("");
  const [cursor, setCursor] = useState(0);
  const themeBoxRef = useRef<HTMLDivElement | null>(null);
  const themeSearchRef = useRef<HTMLInputElement | null>(null);

  const closeThemePanel = useCallback(() => {
    setThemeOpen(false);
    setThemeQuery("");
  }, []);

  const toggleThemePanel = useCallback(() => {
    setThemeOpen((open) => {
      if (open) {
        setThemeQuery("");
        return false;
      }
      // 展开时把浏览列定位到已选大类（未选则给第一个），游标归零
      setThemeQuery("");
      setActiveTheme((cur) => (cur || THEMES[0].name));
      setCursor(0);
      return true;
    });
  }, []);

  useEffect(() => {
    if (themeOpen) themeSearchRef.current?.focus();
  }, [themeOpen]);

  // 点面板外收起（TDesign popup 同语义；本页是就地展开，故监听整个文档）。
  // Esc 也挂文档级：点过大类后焦点在按钮上，只挂搜索框会收不起来。
  useEffect(() => {
    if (!themeOpen) return;
    const onDown = (e: MouseEvent) => {
      if (themeBoxRef.current && !themeBoxRef.current.contains(e.target as Node)) {
        closeThemePanel();
      }
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") closeThemePanel();
    };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [themeOpen, closeThemePanel]);

  // 展开时若已选题材，浏览列跟随；首次展开定位到已选/首个
  useEffect(() => {
    if (themeOpen) setActiveTheme((cur) => cur || data.theme || THEMES[0].name);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [themeOpen]);

  /** 当前可选项列表：搜索态＝全目录命中（拍平成「大类 / 子类」路径）；否则＝浏览列的
   *  「只归到大类」+ 该大类子类。键盘 ↑↓/Enter 与渲染共用这一份，避免两套取舍。 */
  const searching = themeQuery.trim().length > 0;
  const themeRows = useMemo<ThemeRow[]>(() => {
    if (!searching) {
      const t = themeEntry(activeTheme);
      return [
        { kind: "theme", theme: activeTheme },
        ...(t?.subTypes ?? []).map((sub) => ({
          kind: "sub" as const,
          theme: activeTheme,
          sub,
        })),
      ];
    }
    const q = themeQuery.trim().toLowerCase();
    const hit = (s: string) => s.toLowerCase().includes(q);
    const out: ThemeRow[] = [];
    for (const t of THEMES) {
      if (hit(t.name) || hit(t.desc)) out.push({ kind: "theme", theme: t.name });
      for (const sub of t.subTypes) {
        if (hit(sub.name) || hit(sub.desc) || hit(sub.example)) {
          out.push({ kind: "sub", theme: t.name, sub });
        }
      }
    }
    return out;
  }, [searching, themeQuery, activeTheme]);

  /** 点左列大类＝**只浏览**（右列换成它的子类），**不改选中值**。
   *
   * 用户 2026-09-10 报障「配置过的题材老是自动变成玄幻」：原实现把「浏览」与「选中」合并
   * （点一下即选中），作者只是想看看某个大类下有什么子类，题材就被改掉了——离开面板时
   * 脏数据被保存，于是"自动变了"。选中走**显式**动作：
   *   · 点右列「只归到大类（X）」＝只选大类
   *   · 点右列某个子类＝选「大类 + 子类」
   *   · 清空＝字段右侧 ×（clearable）
   */
  const browseTheme = useCallback((name: string) => {
    setActiveTheme(name);
    setCursor(0);
  }, []);

  /** 只归到大类（显式选中当前浏览的大类；清掉子类）。 */
  const pickThemeOnly = useCallback(
    (name: string) => {
      const before = { theme: data.theme, sub_genre: data.sub_genre };
      if (before.theme === name && !before.sub_genre) return; // 值没变，不记回执
      setData((prev) => ({ ...prev, theme: name, sub_genre: "" }));
      recordChange(
        `已把题材改为「${name}」`,
        () => {
          /* 值已落地 */
        },
        () => setData((cur) => ({ ...cur, ...before })),
      );
    },
    [data.theme, data.sub_genre, recordChange],
  );

  const pickRow = useCallback(
    (row: ThemeRow, close: boolean) => {
      if (row.kind === "theme") {
        pickThemeOnly(row.theme);
      } else {
        const label = `${row.theme} / ${row.sub!.name}`;
        const before = { theme: data.theme, sub_genre: data.sub_genre };
        if (before.theme === row.theme && before.sub_genre === row.sub!.name) {
          if (close) closeThemePanel();
          return;
        }
        setData((prev) => ({ ...prev, theme: row.theme, sub_genre: row.sub!.name }));
        recordChange(
          `已把题材改为「${label}」`,
          () => {
            /* 值已落地 */
          },
          () => setData((cur) => ({ ...cur, ...before })),
        );
      }
      if (close) closeThemePanel();
    },
    [pickThemeOnly, closeThemePanel, data.theme, data.sub_genre, recordChange],
  );

  const clearTheme = useCallback(() => {
    if (!data.theme) return; // 本来就空，不记回执
    const before = { theme: data.theme, sub_genre: data.sub_genre };
    setData((prev) => ({ ...prev, theme: "", sub_genre: "" }));
    recordChange(
      "已清空题材",
      () => {
        /* 值已落地 */
      },
      () => setData((cur) => ({ ...cur, ...before })),
    );
  }, [data.theme, data.sub_genre, recordChange]);

  const onThemeKeyDown = useCallback(
    (e: React.KeyboardEvent<HTMLInputElement>) => {
      if (e.key === "Escape") {
        e.preventDefault();
        closeThemePanel();
        return;
      }
      if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        e.preventDefault();
        setCursor((c) => {
          const n = themeRows.length;
          if (n === 0) return 0;
          return e.key === "ArrowDown" ? (c + 1) % n : (c - 1 + n) % n;
        });
        return;
      }
      if (e.key === "Enter") {
        e.preventDefault();
        const row = themeRows[cursor];
        // 未搜索时 Enter 作用在浏览列：子类＝选完收起；「只归到大类」＝选中并收起
        if (row) pickRow(row, true);
      }
    },
    [themeRows, cursor, pickRow, closeThemePanel],
  );

  // ── 02 常见口味起点胶囊：只写 02（示例句 + 短标签），再点一次取消（用户 2026-10-08
  //    拍板收窄——内测反馈「选题材和下面一堆要选要填的联动了，这里不需要」「选中的框无法
  //    取消」；此前一次预填 02/03/04/05 退役）。作者已写的句子胶囊不覆盖（同日二轮拍板）。
  //    高亮只是「起点来自哪颗」的 UI 标记。───
  /** 点选起点瞬间 02 的值：取消（起点句未被作者动过）时还原用。 */
  const flavorBeforeRef = useRef<{ core_promise: string; promise_note: string } | null>(null);
  const applyFlavor = useCallback(
    (key: string) => {
      const f = GENRE_FLAVORS.find((x) => x.key === key);
      if (!f) return;
      const start = { core_promise: f.corePromise, promise_note: f.promiseNote };
      if (flavorKey === key) {
        // 取消：起点句没被作者动过才还原点前值；改过就只清高亮、一个字不动
        //（不抹作者手敲的字，与撤销差量回滚同哲学）。只清高亮＝纯 UI 变更，不出回执。
        setFlavorKey(null);
        const restore = flavorBeforeRef.current;
        const untouched =
          data.core_promise === start.core_promise && data.promise_note === start.promise_note;
        if (untouched && restore) {
          setData((prev) => ({ ...prev, ...restore }));
          recordChange(
            `已取消「${f.label}」起点，还原原句`,
            () => {
              /* 值已落地 */
            },
            () => {
              setData((cur) => ({ ...cur, ...start }));
              setFlavorKey(key);
              // ref 随撤销恢复：否则「取消→撤销→再取消」时 restore 为空，
              // 第二次取消退化成只清高亮（起点句留在框里），与首次取消不一致。
              flavorBeforeRef.current = restore;
            },
          );
          setNoteHint(false);
        }
        flavorBeforeRef.current = null;
        return;
      }
      // 用户 10-08 二轮拍板：作者已写的内容，胶囊不覆盖。判定按「当前句是否为任一颗
      // 的起点原句」而非高亮（保存后重进面板高亮已丢，但起点句仍可被另一颗替换）。
      const noteIsStart = GENRE_FLAVORS.some((x) => x.promiseNote === data.promise_note);
      if (data.promise_note && !noteIsStart) {
        toast.info("「主要看什么」已有你写的句子，起点没有动它；想用起点先清空那句");
        return;
      }
      // 点选/切换：以新起点覆盖 02（回执 + 一步撤销；快照含高亮，撤销后高亮跟着回）。
      // 注意：recordChange 会触发父组件 setState，**不得**写在 setData 的 updater 里
      //（React 可能重复调用 updater → 渲染中反复 setState）。
      const before = {
        core_promise: data.core_promise,
        promise_note: data.promise_note,
        flavor: flavorKey,
      };
      flavorBeforeRef.current = { core_promise: before.core_promise, promise_note: before.promise_note };
      setFlavorKey(key);
      setData((prev) => ({ ...prev, ...start }));
      recordChange(
        `已按「${f.label}」给出「主要看什么」一句起点：「${f.promiseNote}」，可撤销`,
        () => {
          /* 值已落地 */
        },
        () => {
          setData((cur) => ({
            ...cur,
            core_promise: before.core_promise,
            promise_note: before.promise_note,
          }));
          setFlavorKey(before.flavor);
        },
      );
      setNoteHint(false);
      toast.success(`已按「${f.label}」给出一句起点，改到像你写的再确认；再点一次可取消`);
    },
    [data.core_promise, data.promise_note, flavorKey, recordChange],
  );

  // ── 03 绝对禁止：勾选 / 自定义 ─────────────────────────────────────
  const forbidSelected = useMemo(
    () => new Set(data.forbidden_list.map((f) => f.tagId).filter(Boolean) as string[]),
    [data.forbidden_list],
  );
  const toggleForbidden = useCallback(
    (tagId: string) => {
      const label = vocabLabel(tagId);
      const on = data.forbidden_list.some((f) => f.tagId === tagId);
      const at = data.forbidden_list.findIndex((f) => f.tagId === tagId);
      setData((prev) => ({
        ...prev,
        forbidden_list: on
          ? prev.forbidden_list.filter((f) => f.tagId !== tagId)
          : [...prev.forbidden_list, { tagId }],
      }));
      // 一键勾选/取消 → 回执 + 一步撤销（recordChange 触发父组件 setState，
      // 不得写在 setData 的 updater 里：updater 可能被 React 重复调用）。
      // 撤销按**差量**回（只动这一项）：整数组快照会把「勾选之后作家自己敲进去的
      // 自定义禁区」一起抹掉，而那不是这次改动的一部分。
      recordChange(
        `${on ? "已取消" : "已勾选"}「${label}」`,
        () => {
          /* 值已落地 */
        },
        () => {
          setData((cur) => ({
            ...cur,
            forbidden_list: on
              ? [...cur.forbidden_list.slice(0, at), { tagId }, ...cur.forbidden_list.slice(at)]
              : cur.forbidden_list.filter((f) => f.tagId !== tagId),
          }));
        },
      );
    },
    [data.forbidden_list, recordChange],
  );
  const addCustomForbidden = useCallback(() => {
    const text = customForbidden.trim();
    if (!text) return;
    if (data.forbidden_list.length >= GENRE_LIMITS.forbiddenMax) {
      toast.info(`最多 ${GENRE_LIMITS.forbiddenMax} 条禁区`);
      return;
    }
    setData((prev) => ({ ...prev, forbidden_list: [...prev.forbidden_list, { text }] }));
    setCustomForbidden("");
  }, [customForbidden, data.forbidden_list.length]);

  // ── 05 本小说斗什么：勾选 / 移除 / 回车自定义（AI 采纳与手填同通道，均可 × 移除）────
  const toggleBattlefield = useCallback(
    (val: string) => {
      const has = data.battlefield.includes(val);
      if (!has && data.battlefield.length >= GENRE_LIMITS.battlefieldMax) {
        toast.info(`最多 ${GENRE_LIMITS.battlefieldMax} 个战场`);
        return;
      }
      const label = val.includes(":") ? vocabLabel(val) : val;
      const at = data.battlefield.indexOf(val);
      setData((prev) => ({
        ...prev,
        battlefield: has ? prev.battlefield.filter((x) => x !== val) : [...prev.battlefield, val],
      }));
      // 同 03：撤销按差量（只动这一项），不整数组回滚
      recordChange(
        `${has ? "已取消" : "已勾选"}「${label}」`,
        () => {
          /* 值已落地 */
        },
        () =>
          setData((cur) => ({
            ...cur,
            battlefield: has
              ? [...cur.battlefield.slice(0, at), val, ...cur.battlefield.slice(at)]
              : cur.battlefield.filter((x) => x !== val),
          })),
      );
    },
    [data.battlefield, recordChange],
  );

  // 手填自定义战场：与候选同名的落预设勾选（不造重复胶囊）；上限与勾选共用 battlefieldMax。
  // 不走 recordChange（同 03 的自定义禁区：添加动作本身不出回执）。
  const addCustomBattlefield = useCallback(() => {
    const text = customBattlefield.trim();
    if (!text) return;
    if (VOCAB_REF_RE.test(text)) {
      toast.info("这是系统内部的词汇编号——请直接写中文战场词");
      return;
    }
    const hit = cand.battlefield.find((c) => c.label === text || c.id === text);
    const val = hit ? hit.id : text;
    if (data.battlefield.includes(val)) {
      toast.info(hit ? `「${text}」已勾选` : "已有同名战场");
      return;
    }
    if (data.battlefield.length >= GENRE_LIMITS.battlefieldMax) {
      toast.info(`最多 ${GENRE_LIMITS.battlefieldMax} 个战场`);
      return;
    }
    setData((prev) => ({ ...prev, battlefield: [...prev.battlefield, val] }));
    setCustomBattlefield("");
  }, [customBattlefield, data.battlefield, cand.battlefield]);

  // ── AI 出卡确认弹窗（c-settings-ai-confirm-modal）：每格缓存最近一版结果，
  //    重开同一行直接展示缓存不再发请求，「换一个」才重新生成（D9）；采纳＝确认后覆盖该格。────
  const [cards, setCards] = useState<Partial<Record<GenreAiField, AiCardState>>>({});
  const [versions, setVersions] = useState<Partial<Record<GenreAiField, number>>>({});
  const [cardField, setCardField] = useState<GenreAiField | null>(null);
  const [cardOpen, setCardOpen] = useState(false);
  const [cardError, setCardError] = useState("");
  /** 在途能力（弹窗 loading/换一个在途的判定源）。 */
  const [running, setRunning] = useState<GenreAiField | null>(null);
  /** 各格最近一次请求的 opts（「换一个」须按原模式重生成，multi 不丢）。 */
  const [lastOpts, setLastOpts] = useState<Partial<Record<GenreAiField, { multi?: boolean }>>>({});
  /** 面板级在途锁（ref 同步判定）：同时在飞的只有一个题材 AI 请求。 */
  const aiBusyRef = useRef(false);
  const closeCard = useCallback(() => setCardOpen(false), []);

  /** 缓存命中：只开弹窗展示既有结果，不发请求（D9）。 */
  const openCached = useCallback((field: GenreAiField) => {
    setCards((prev) => (prev[field] ? { ...prev, [field]: { ...prev[field]!, cached: true } } : prev));
    setCardError("");
    setCardField(field);
    setCardOpen(true);
  }, []);

  const runRequest = useCallback(
    async (field: GenreAiField, opts?: { multi?: boolean }) => {
      aiBusyRef.current = true;
      setRunning(field);
      setCardError("");
      setCardField(field);
      setCardOpen(true);
      if (opts?.multi) setLastOpts((prev) => ({ ...prev, [field]: opts }));
      const context: Record<string, unknown> = {
        current:
          field === "core_promise"
            ? data.core_promise
            : field === "forbidden_list"
              ? data.forbidden_list
              : field === "cost_ratio"
                ? data.cost_ratio
                : data.battlefield,
        core_promise: data.core_promise,
        forbidden_list: data.forbidden_list,
        cost_ratio: data.cost_ratio,
        battlefield: data.battlefield,
      };
      try {
        const r = await genreAi(field, { title: novelName ?? "", context, multiPoint: opts?.multi }, projectId);
        const v = r.value;
        let node: React.ReactNode;
        /** 确认键回调；多看点走勾选器内置采纳（footer 不出确认键）。 */
        let adopt: (() => void) | undefined;
        let kind: AiCardState["kind"] = "struct";
        if (field === "core_promise") {
          // 多看点（「多给几个看点」）：后端返回 1-3 条，作家勾选采纳（可多选/单选；不勾就自己写）。
          const isMulti = Array.isArray(v);
          const points = isMulti
            ? (v as Array<{ value: string; note: string }>)
            : [v as { value: string; note: string }];
          if (isMulti && points.length > 0) {
            // 勾选态由 PointChooser 自己持有（放外面会渲染成「点了没反应」）；
            // 采纳走勾选器内置键——基准取采纳瞬间（dataRef，闭包 data 会过期）。
            kind = "pick";
            node = (
              <PointChooser
                points={points}
                onAdopt={(p) => {
                  const before = {
                    core_promise: dataRef.current.core_promise,
                    promise_note: dataRef.current.promise_note,
                  };
                  patch(p);
                  setNoteHint(false);
                  recordChange(
                    `已采纳 ${p.core_promise ? "1 条看点" : "勾选的看点"}，覆盖「主要看什么」（${
                      before.promise_note.length
                    } 字 → ${p.promise_note.length} 字）`,
                    () => {
                      /* 值已落地 */
                    },
                    () => setData((cur) => ({ ...cur, ...before })),
                  );
                  closeCard();
                  toast.success("已采纳，可继续改或再勾几条");
                }}
              />
            );
          } else {
            const { value, note } = points[0];
            kind = "text";
            node = (
              <>
                <p style={{ margin: "4px 0" }}>
                  <b>{value}</b>
                </p>
                {note && <p style={{ margin: "4px 0", color: "var(--muted)" }}>{note}</p>}
              </>
            );
            adopt = () => {
              // 一键覆盖这段文本 → 回执 + 一步撤销（撤销＝写回采纳前的两个字）
              const before = {
                core_promise: dataRef.current.core_promise,
                promise_note: dataRef.current.promise_note,
              };
              patch({ core_promise: value, promise_note: note });
              recordChange(
                `已采纳 AI 建议，覆盖「主要看什么」（${before.promise_note.length} 字 → ${note.length} 字）`,
                () => {
                  /* 值由上面 patch 落地 */
                },
                () => {
                  setData((cur) => ({ ...cur, ...before }));
                  setNoteHint(false);
                },
              );
              closeCard();
              toast.success("已采纳，落回对应格，随时可改");
            };
          }
        } else if (field === "forbidden_list") {
          const list = (v as Array<{ tagId?: string; text?: string }>) ?? [];
          const labels = list
            .map((x) => (x.tagId ? labelFor(x.tagId, cand.forbidden) : (x.text ?? "")))
            .filter(Boolean);
          node = <p style={{ margin: 0 }}>{labels.join(" · ") || "（没有建议）"}</p>;
          adopt = () => {
            // 整表覆盖 → 记回执可一步撤销（撤销＝写回采纳时刻的该格）
            const before = dataRef.current.forbidden_list;
            patch({ forbidden_list: list });
            recordChange(
              `已采纳「绝对禁止」AI 建议（${before.length} 条 → ${list.length} 条），可撤销`,
              () => { /* 值已落地 */ },
              () => setData((cur) => ({ ...cur, forbidden_list: before })),
            );
            closeCard();
            toast.success("已采纳，落回对应格，随时可改");
          };
        } else if (field === "cost_ratio") {
          const n = v as number;
          node = <p style={{ margin: 0 }}>建议 {n} 分 —— {costSentence(n).split("→ ")[1]}</p>;
          adopt = () => {
            const before = dataRef.current.cost_ratio;
            patch({ cost_ratio: n });
            recordChange(
              before === null ? `已把吃苦指数从未设调到 ${n}` : `已把吃苦指数从 ${before} 调到 ${n}`,
              () => { /* 值已落地 */ },
              () => setData((cur) => ({ ...cur, cost_ratio: before })),
            );
            closeCard();
            toast.success("已采纳，落回对应格，随时可改");
          };
        } else if (field === "battlefield") {
          const list = (v as Array<{ tagId?: string; text?: string }>) ?? [];
          const vals = list.map((x) => x.tagId ?? x.text ?? "").filter(Boolean);
          node = (
            <p style={{ margin: 0 }}>
              {vals.map((x) => labelFor(x, cand.battlefield)).join(" · ") || "（没有建议）"}
            </p>
          );
          adopt = () => {
            const before = dataRef.current.battlefield;
            patch({ battlefield: vals });
            recordChange(
              `已采纳「本小说斗什么」AI 建议（${before.length} 个 → ${vals.length} 个），可撤销`,
              () => { /* 值已落地 */ },
              () => setData((cur) => ({ ...cur, battlefield: before })),
            );
            closeCard();
            toast.success("已采纳，落回对应格，随时可改");
          };
        }
        setCards((prev) => ({
          ...prev,
          [field]: {
            label: AI_LABEL[field],
            kind,
            node,
            adopt,
            adoptText: "采纳 · 覆盖",
            cached: false,
          },
        }));
        setVersions((prev) => ({ ...prev, [field]: (prev[field] ?? 0) + 1 }));
      } catch (e: unknown) {
        const reason = aiBlockReason(e);
        const msg =
          reason === "member_required"
            ? (e as Error).message || "这是会员功能——开通后可用；标准（免费）写作能力完整"
            : reason === "no_key"
              ? (e as Error).message || "先去「模型配置」添加 API Key"
              : reason === "missing_model" || reason === "invalid"
                ? "先在本书选择模型"
                : (e as Error).message || "AI 暂不可用，请重试";
        if (cards[field]) setCardError(msg);
        else {
          setCardOpen(false);
          toast.info(msg);
        }
      } finally {
        aiBusyRef.current = false;
        setRunning(null);
      }
    },
    [data, novelName, projectId, patch, recordChange, closeCard, cards, cand.forbidden, cand.battlefield],
  );

  // 收编（c-agent-panel-consolidate）：「AI 填」改「让助手办」——面板只组指令，
  // 生成与过目采纳全在对话卡（adopt 写回 settings，本面板刷新走宿主 refreshSeq）
  const runAi = useCallback(
    async (field: GenreAiField, _opts?: { multi?: boolean }) => {
      const command = settingsPanelCommand("genre", `settings_genre_${field}`);
      if (!command) return;
      onAskAssistant?.(command);
    },
    [onAskAssistant],
  );

  // 题材保存后重取节奏建议：后端 suggested_key 按已保存 story.yaml 题材算，
  // 换题材前 mount 的那次建议已过期（c-volume-pacing 复审 P3）
  const reloadPacing = useCallback(async () => {
    try {
      const r = await volumePacingApi.presets(projectId);
      if (!r || !Array.isArray(r.presets) || !r.presets.length) return;
      setPacingPresets(r);
      const suggested =
        (r.book_default?.preset ?? "") ||
        r.suggested_key ||
        PACING_PRESET_DEFAULT_KEY;
      setPacingDefault(
        r.book_default ?? {
          preset: suggested,
          steps_len: r.presets.find((x) => x.key === suggested)?.steps_len ?? 3,
        },
      );
    } catch {
      /* 静默：块保持旧值可继续用 */
    }
  }, [projectId]);

  // ── 保存 ──────────────────────────────────────────────────────────
  const save = useCallback(async (): Promise<boolean> => {
    if (saving) return false;
    setSaving(true);
    setError("");
    try {
      await api.put(`/novels/${projectId}/settings/${settingKey}`, data);
      markSaved();
      // 保存＝新的「原文」：基线前移并撤下提示，否则「恢复到打开时的原文」会把
      // 刚存进去的内容改回打开时那一版（用户以为只是撤销打字）
      noteBaseRef.current = data.promise_note;
      setNoteHint(false);
      // 题材落库后端会按映射补书默认（未设时）——同步刷新本块的显示
      if (settingKey === "genre") {
        void reloadPacing();
        // 题材定稿＝征询「从知识库导入 / 我自己设定」（c-kb-book-scope 弹窗二选一）
        onSaved?.(data.theme);
      }
      return true;
    } catch (e) {
      setError((e as Error).message || "保存失败");
      return false;
    } finally {
      setSaving(false);
    }
  }, [projectId, settingKey, data, saving, markSaved, reloadPacing, onSaved]);

  useImperativeHandle(
    ref,
    () => ({
      save,
      runAi,
      markDirty,
      applyAssistantField,
      clearAi: () => {
        setCards({});
        setVersions({});
        setCardField(null);
        setCardOpen(false);
        setCardError("");
      },
    }),
    [save, runAi, markDirty, applyAssistantField],
  );

  // 全书默认节奏（c-volume-pacing）：题材选中后出现；套路六选一＋每段几章，存书级偏好
  const [pacingPresets, setPacingPresets] = useState<PacingPresetsResult | null>(null);
  const [pacingDefault, setPacingDefault] = useState<{ preset: string; steps_len: number } | null>(null);
  const [pacingSaving, setPacingSaving] = useState(false);
  useEffect(() => {
    let alive = true;
    volumePacingApi
      .presets(projectId)
      .then((r) => {
        if (!alive || !r || !Array.isArray(r.presets) || !r.presets.length) return;
        setPacingPresets(r);
        const suggested =
          (r.book_default?.preset ?? "") ||
          r.suggested_key ||
          PACING_PRESET_DEFAULT_KEY;
        setPacingDefault(
          r.book_default ?? {
            preset: suggested,
            // 段长取该套路的真实默认（升级 3／破案 12…），不是恒 3
            steps_len:
              r.presets.find((x) => x.key === suggested)?.steps_len ?? 3,
          },
        );
      })
      .catch(() => {});
    return () => {
      alive = false;
    };
  }, [projectId]);

  const savePacingDefault = useCallback(async (next: { preset: string; steps_len: number }) => {
    setPacingSaving(true);
    try {
      await volumePacingApi.saveBookDefault(projectId, next);
      setPacingDefault(next);
    } finally {
      setPacingSaving(false);
    }
  }, [projectId]);

  if (loading) return <p className="opt">加载中…</p>;

  const forbidCustom = data.forbidden_list.filter((f) => f.text);
  const unknownBattlefield = data.battlefield.filter(
    (b) => !cand.battlefield.some((c) => c.id === b),
  );
  // 01 解读区：选了子类说子类（更具体），只选大类说大类；都没选则不占位
  const subEntry = subThemeEntry(data.theme, data.sub_genre);
  const themeNote = subEntry
    ? { name: data.sub_genre, desc: subEntry.desc, example: subEntry.example }
    : themeEntry(data.theme) && {
        name: data.theme,
        desc: themeEntry(data.theme)!.desc,
        example: "",
      };

  return (
    <div data-od-id="genre-panel">
      {/* 01 题材目录 —— 字段 + 就地展开的两级选择（2026-09-10 用户要求「参考 tdesign、页面简洁」）。
          形态对标 TDesign Cascader：`checkStrictly`（父级＝大类可单独选）、`filterable`（搜索，
          命中项拍平成「大类 / 子类」路径）、`clearable`（字段右 × 清空）。**就地展开而非浮层**：
          设定面板列自身 overflow-y:auto，浮层会被裁切/随滚动漂移；浮层方案需 portal + 滚动跟随，
          与本页「简洁」相悖（用户 2026-09-10 反馈）。 */}
      <Mod
        no="01"
        name="题材"
        why="这本书写的是什么题材"
        use={
          <>
            "填好后："
            <b>全书按这个题材的类型规则走</b>
            "，随时可换"
          </>
        }
      >
        <div className="sel" ref={themeBoxRef} data-od-id="theme-select" data-ai-field="theme">
          <button
            type="button"
            className={`sel-field${themeOpen ? " on" : ""}`}
            data-od-id="theme-trigger"
            aria-haspopup="listbox"
            aria-expanded={themeOpen}
            onClick={toggleThemePanel}
          >
            <span className={data.theme ? "v" : "ph"}>
              {data.theme
                ? data.sub_genre
                  ? `${data.theme} / ${data.sub_genre}`
                  : data.theme
                : "选择题材"}
            </span>
            {data.theme && (
              <span
                className="sel-clear"
                role="button"
                aria-label="清除题材"
                data-od-id="theme-clear"
                onClick={(e) => {
                  e.stopPropagation();
                  clearTheme();
                }}
              >
                ×
              </span>
            )}
            {/* 展开态靠字段边框变 accent 表达，箭头保持向下（图标集无 chevronUp） */}
            <Ico d={P.chevronDown} className={themeOpen ? "open" : undefined} />
          </button>

          {themeOpen && (
            <div className="sel-panel" data-od-id="theme-panel">
              <input
                ref={themeSearchRef}
                className="sel-search"
                data-od-id="theme-search"
                placeholder="搜索题材（名 / 解读 / 案例）"
                value={themeQuery}
                spellCheck={false}
                onChange={(e) => {
                  setThemeQuery(e.target.value);
                  setCursor(0);
                }}
                onKeyDown={onThemeKeyDown}
              />
              {searching ? (
                <ul className="sel-list" role="listbox" data-od-id="theme-results">
                  {themeRows.map((r, i) => (
                    <li key={`${r.theme}/${r.sub?.name ?? ""}`}>
                      <button
                        type="button"
                        role="option"
                        aria-selected={i === cursor}
                        className={`sel-item${i === cursor ? " cur" : ""}`}
                        data-g={r.sub ? `sub:${r.sub.name}` : `theme:${r.theme}`}
                        onMouseEnter={() => setCursor(i)}
                        onClick={() => pickRow(r, true)}
                      >
                        <span className="si-name">
                          {r.sub ? (
                            <>
                              <em>{r.theme} / </em>
                              {r.sub.name}
                            </>
                          ) : (
                            <>
                              {r.theme}
                              <em>　只归到大类</em>
                            </>
                          )}
                        </span>
                        <span className="si-desc">
                          {r.sub ? r.sub.desc : themeEntry(r.theme)?.desc}
                        </span>
                      </button>
                    </li>
                  ))}
                  {themeRows.length === 0 && (
                    <li className="sel-empty">没有匹配的题材，换个词试试</li>
                  )}
                </ul>
              ) : (
                <div className="sel-cols">
                  <ul
                    className="sel-col themes"
                    role="listbox"
                    aria-label="题材大类"
                    data-od-id="theme-row"
                  >
                    {THEMES.map((t) => (
                      <li key={t.name}>
                        <button
                          type="button"
                          role="option"
                          aria-selected={data.theme === t.name}
                          className={`sel-item${activeTheme === t.name ? " cur" : ""}${
                            data.theme === t.name ? " on" : ""
                          }`}
                          data-g={`theme:${t.name}`}
                          title={t.desc}
                          onClick={() => browseTheme(t.name)}
                        >
                          <span className="si-name">{t.name}</span>
                        </button>
                      </li>
                    ))}
                  </ul>
                  <ul
                    className="sel-col subs"
                    role="listbox"
                    aria-label="题材子类"
                    data-od-id="sub-genre-row"
                  >
                    {themeRows.map((r, i) => (
                      <li key={r.sub?.name ?? "only"}>
                        <button
                          type="button"
                          role="option"
                          aria-selected={
                            r.sub ? data.sub_genre === r.sub.name : !data.sub_genre
                          }
                          className={`sel-item${i === cursor ? " cur" : ""}${
                            (r.sub ? data.sub_genre === r.sub.name : data.sub_genre === "")
                              ? " on"
                              : ""
                          }${r.sub ? "" : " only"}`}
                          data-g={r.sub ? `sub:${r.sub.name}` : `theme:${r.theme}`}
                          title={
                            r.sub
                              ? `${r.sub.desc}　案例：${r.sub.example}`
                              : `只标大类「${r.theme}」，不分子类`
                          }
                          onMouseEnter={() => setCursor(i)}
                          onClick={() => pickRow(r, true)}
                        >
                          <span className="si-name">
                            {r.sub ? r.sub.name : `只归到大类（${r.theme}）`}
                          </span>
                          <span className="si-desc">
                            {r.sub ? r.sub.desc : "不分小类也行，随时能回来补"}
                          </span>
                        </button>
                      </li>
                    ))}
                  </ul>
                </div>
              )}
            </div>
          )}
        </div>
        {/* 解读 + 案例：选中什么就说什么（只选大类则说大类），光有标签作者不知道指什么 */}
        {themeNote && (
          <p className="cap-note" data-od-id="theme-note">
            <b>{themeNote.name}</b>
            {"："}
            {themeNote.desc}
            {themeNote.example && (
              <span className="eg">
                案例：{themeNote.example}
              </span>
            )}
          </p>
        )}

        {/* 全书默认节奏（c-volume-pacing）：定题材即定节奏的作家心智——在题材处给
            全书默认（套路＋每段几章，存书级偏好）；各卷可单独调整，以卷为准。 */}
        {data.theme && pacingPresets?.presets?.length && pacingDefault && (
          <div className="cap-note" data-od-id="pacing-default">
            <b>全书默认节奏</b>
            {"："}
            <select
              className="input"
              aria-label="剧情套路"
              value={pacingDefault.preset}
              onChange={(e) => {
                const key = e.target.value;
                const preset = pacingPresets.presets.find((x) => x.key === key);
                const next = {
                  preset: key,
                  steps_len: preset?.steps_len ?? pacingDefault.steps_len,
                };
                setPacingDefault(next);
                void savePacingDefault(next);
              }}
            >
              {pacingPresets.presets.map((x) => (
                <option key={x.key} value={x.key}>
                  {x.label}
                </option>
              ))}
            </select>
            {"　一段剧情讲几章　"}
            <input
              className="input"
              type="number"
              min={1}
              max={30}
              style={{ width: 64 }}
              aria-label="一段剧情讲几章"
              value={pacingDefault.steps_len}
              onChange={(e) => {
                const n = Math.min(30, Math.max(1, parseInt(e.target.value, 10) || 1));
                const next = { preset: pacingDefault.preset, steps_len: n };
                setPacingDefault(next);
              }}
              onBlur={() => void savePacingDefault(pacingDefault)}
            />
            {pacingSaving ? <span className="eg">保存中…</span> : null}
            {"　"}
            <span className="eg">
              {pacingPresets.presets.find((x) => x.key === pacingDefault.preset)?.sub}；各卷可单独调整，以卷为准
            </span>
          </div>
        )}
      </Mod>

      {/* 02 主要看什么 → promise_note（主句）+ core_promise（标签） */}
      <Mod
        no="02"
        name="主要看什么"
        why="读者翻开这本书，主要看的是什么"
        use={
          <>
            "填好后："
            <b>全书都围绕它写</b>
            "，章节不跑题"
          </>
        }
      >
        {/* 常见口味起点胶囊：只给 02 一句起点（收窄自一次预填 02-05，c-genre-flavor-promise-only） */}
        <div className="cap-row flavors">
          <span className="cap-label inline">常见口味</span>
          {GENRE_FLAVORS.map((f) => (
            <button
              key={f.key}
              className={`cap${flavorKey === f.key ? " on" : ""}`}
              type="button"
              data-g={f.key}
              title="给「主要看什么」一句起点，可改；再点一次取消"
              onClick={() => applyFlavor(f.key)}
            >
              {f.label}
            </button>
          ))}
        </div>
        {/* 主输入＝一句话（用户 2026-09-10：选项只是几个词，让作家写一句更好；
            AI 给的就是完整的这一句，作家改改再确认）。短标签由上面的胶囊/AI 写入，
            不单独占一个输入框——避免「两处都要填」。 */}
        <textarea
          className="textarea"
          rows={3}
          maxLength={GENRE_LIMITS.promiseNote}
          data-ai-field="promise_note"
          data-od-id="m1-input"
          placeholder="例：读者要看到夜班巡护者被逼入绝境后，用凡人之躯和街头智慧硬撼血族，每场猎杀都是弱者反杀强者的痛快，同时悬着「他会不会变成怪物」的钩子"
          value={data.promise_note}
          onChange={(e) => patch({ promise_note: e.target.value })}
          onBlur={() => setNoteHint(data.promise_note !== noteBaseRef.current)}
        />
        <RestoreHint
          show={noteHint}
          onRestore={() => {
            patch({ promise_note: noteBaseRef.current });
            setNoteHint(false);
          }}
        />
        <p className="opt" style={{ margin: "6px 0 0", fontSize: 11.5 }}>
          {data.promise_note.length}/{GENRE_LIMITS.promiseNote}
          {data.core_promise ? ` · 标签：${data.core_promise}` : " · 也可以先点上面的起点，再改成你自己的说法"}
        </p>
        {/* AI 建议在弹窗出卡过目（c-settings-ai-confirm-modal） */}
      </Mod>

      {/* 03 绝对禁止 → forbidden_list */}
      <Mod
        no="03"
        name="绝对禁止"
        why="勾了就不写；取消勾选＝明知风险偏要写"
        use={
          <>
            "填好后："
            <b>这些雷全书不会出现</b>
            "，AI 也不写"
          </>
        }
      >
        <div className="cap-row" style={{ marginBottom: 8 }} data-ai-field="forbidden_list">
          {cand.forbidden.map((c) => (
            <button
              key={c.id}
              className={`cap${forbidSelected.has(c.id) ? " on" : ""}`}
              type="button"
              data-forbid={c.id}
              onClick={() => toggleForbidden(c.id)}
            >
              {c.label}
            </button>
          ))}
          {forbidCustom.map((f) => (
            <button
              key={f.text}
              className="cap on"
              type="button"
              title="点击移除"
              onClick={() =>
                setData((prev) => ({
                  ...prev,
                  forbidden_list: prev.forbidden_list.filter((x) => x !== f),
                }))
              }
            >
              {f.text} ×
            </button>
          ))}
        </div>
        <div className="cap-add">
          <input
            data-od-id="forbid-input"
            placeholder="写你自己的禁区，回车添加"
            value={customForbidden}
            maxLength={100}
            onChange={(e) => setCustomForbidden(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter") {
                e.preventDefault();
                addCustomForbidden();
              }
            }}
          />
        </div>
        {/* AI 建议在弹窗出卡过目（c-settings-ai-confirm-modal） */}
      </Mod>

      {/* 04 吃苦指数 → cost_ratio */}
      <Mod
        no="04"
        name="吃苦指数"
        why="主角得到好处要付多大代价：1 最轻（流汗破财）～ 10 最重（折寿献祭）"
        use={
          <>
            "填好后："
            <b>变强有代价，不白拿</b>
            "，爽感才立得住"
          </>
        }
      >
        <div className="cost-row">
          <input
            type="range"
            min={1}
            max={10}
            step={1}
            data-od-id="cost-slider"
            value={data.cost_ratio ?? 5}
            data-ai-field="cost_ratio"
            onPointerDown={() => { costBaseRef.current = data.cost_ratio; costArmedRef.current = true; }}
            onFocus={() => { costBaseRef.current = data.cost_ratio; costArmedRef.current = true; }}
            onChange={(e) => patch({ cost_ratio: Number(e.target.value) })}
            onPointerUp={commitCost}
            onBlur={commitCost}
          />
          <span className="cost-val num">{data.cost_ratio ?? "—"}</span>
        </div>
        {data.cost_ratio !== null && (
          <span className="cost-sent" data-od-id="cost-sentence">
            {costSentence(data.cost_ratio)}
          </span>
        )}
        <div className="cost-scale">
          <span>1 流汗破财</span>
          <span>5 断骨毁名</span>
          <span>10 命抵江山</span>
        </div>
        {/* AI 建议在弹窗出卡过目（c-settings-ai-confirm-modal） */}
      </Mod>

      {/* 05 本小说斗什么 → battlefield */}
      <Mod
        no="05"
        name="本小说斗什么"
        why="全书主要斗的是什么（建议 1-2 个）"
        use={
          <>
            "填好后："
            <b>每卷冲突围绕战场</b>
            "，不打野架"
          </>
        }
      >
        <div className="cap-row" style={{ marginBottom: 6 }} data-ai-field="battlefield">
          {cand.battlefield.map((c) => (
            <button
              key={c.id}
              className={`cap${data.battlefield.includes(c.id) ? " on" : ""}`}
              type="button"
              data-bf={c.id}
              onClick={() => toggleBattlefield(c.id)}
            >
              {c.label}
            </button>
          ))}
          {unknownBattlefield.map((b) => (
            <button
              key={b}
              className="cap on"
              type="button"
              title="点击移除"
              onClick={() => toggleBattlefield(b)}
            >
              {labelFor(b, cand.battlefield)} ×
            </button>
          ))}
        </div>
        <div className="cap-add">
          <input
            data-od-id="bf-input"
            placeholder="写你自己的战场，回车添加"
            value={customBattlefield}
            maxLength={GENRE_LIMITS.battlefieldTextMax}
            onChange={(e) => setCustomBattlefield(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter") {
                e.preventDefault();
                addCustomBattlefield();
              }
            }}
          />
        </div>
        {data.battlefield.length >= 3 && (
          <p className="soft-note" data-od-id="bf-note">
            战场越多，主线越难聚焦，建议 1-2 个。
          </p>
        )}
        {/* AI 建议在弹窗出卡过目（c-settings-ai-confirm-modal） */}
      </Mod>


      {error && (
        <p className="opt" style={{ color: "var(--err)" }}>
          {error}
        </p>
      )}

      {/* AI 出卡确认弹窗：四行共用（关闭即弃；缓存重开免请求；多看点的采纳在勾选器内） */}
      <AiCardModal
        open={cardOpen && cardField !== null}
        card={cardField ? cards[cardField] ?? null : null}
        running={cardField !== null && running === cardField}
        error={cardField !== null && running !== cardField ? cardError : undefined}
        version={cardField ? versions[cardField] : undefined}
        onClose={() => setCardOpen(false)}
        onRegenerate={cardField ? () => void runRequest(cardField, lastOpts[cardField]) : undefined}
        data-testid="genre-ai-card"
      />
    </div>
  );
});

export default GenreSettingForm;
