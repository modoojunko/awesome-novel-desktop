import {
  forwardRef,
  useCallback,
  useEffect,
  useImperativeHandle,
  useRef,
  useState,
} from "react";
import { Ico, P } from "@/components/icons";
import { api } from "@/lib/api";
import {
  aiBlockReason,
  worldDraftTopic,
  worldConsistencyCheck,
  type WorldAiField,
  type WorldCheckItem,
  type WorldCheckResult,
  type WorldDraftShape,
  type WorldFaction,
} from "@/lib/ai";
import { toast } from "@/lib/toast";
import { useDirtyState } from "@/hooks/useDirtyState";
import { AutoWriteSkippedError, FieldNotVisibleError, useAssistantFieldFill } from "@/hooks/useAssistantFieldFill";
import { useSerialSave } from "@/hooks/useSerialSave";
import { SettingSaveHandle } from "../FormField";
import { useChangeReceipt, type ChangeReceiptState } from "../ChangeReceipt";
import AiCardModal from "../AiCardModal";
import KvListEditor, { type KvRow } from "./KvListEditor";

/** 契约 v2 形状（与后端 settings/world_model.py 逐字对应）。 */
export interface WorldData {
  no_power: boolean;
  stage: string;
  power: string;
  cost: string;
  history: KvRow[];
  factions: Array<{ name: string; note: string }>;
  constraints: KvRow[];
  extra: KvRow[];
}

const EMPTY: WorldData = {
  no_power: false,
  stage: "",
  power: "",
  cost: "",
  history: [],
  factions: [],
  constraints: [],
  extra: [],
};

const WORLD_ROW_CAPS: Record<string, number> = {
  history: 100,
  factions: 6,
  constraints: 10,
  extra: 50,
};

/** 现实向开关：与后端 _coerce_world_bool 同口径（中文「是/开」也是真）。 */
export function coerceWorldBool(value: unknown): boolean {
  if (typeof value === "boolean") return value;
  return ["true", "1", "yes", "是", "开"].includes(String(value ?? "").trim().toLowerCase());
}

/** 助手可见写回：条目按 name/factions、key/其余去重追加，保留既有上限。 */
export function mergeWorldRows(
  field: "history" | "factions" | "constraints" | "extra",
  current: Array<Record<string, unknown>>,
  incoming: unknown[],
): Array<Record<string, unknown>> {
  const cap = WORLD_ROW_CAPS[field] ?? 50;
  const keyOf = (row: unknown): string => {
    if (!row || typeof row !== "object") return String(row ?? "").trim();
    const o = row as Record<string, unknown>;
    return String(field === "factions" ? o.name ?? "" : o.key ?? o.name ?? "").trim();
  };
  const normalize = (row: unknown): Record<string, unknown> | null => {
    if (typeof row === "string") {
      const text = row.trim();
      if (!text) return null;
      return field === "factions" ? { name: text, note: "" } : { key: text, value: "" };
    }
    if (!row || typeof row !== "object") return null;
    const o = row as Record<string, unknown>;
    if (field === "factions") {
      const name = String(o.name ?? o.key ?? "").trim();
      if (!name) return null;
      return { name, note: String(o.note ?? o.value ?? "").trim() };
    }
    const key = String(o.key ?? o.name ?? "").trim();
    if (!key) return null;
    const out: Record<string, unknown> = { key, value: String(o.value ?? o.note ?? "") };
    if (o.origin) out.origin = String(o.origin);
    return out;
  };
  const out = current.slice(0, cap).map((r) => ({ ...r }));
  const seen = new Set(out.map(keyOf).filter(Boolean));
  for (const row of incoming) {
    const next = normalize(row);
    if (!next) continue;
    const k = keyOf(next);
    if (!k || seen.has(k)) continue;
    out.push(next);
    seen.add(k);
    if (out.length >= cap) break;
  }
  return out;
}

const LOCK_SUGGESTS = [
  "能力上限",
  "不可推翻的事",
  "世人不知道的事",
  "世界何时毁灭",
  "感情底线",
  "真相唯一",
];
const EXTRA_SUGGESTS = [
  "族群与物种",
  "物品与信物",
  "能力与功法",
  "资源与货币",
  "社会与信仰",
  "地理与风物",
  "当前时间与局势",
  "语言与文字",
  "律法与刑罚",
  "节庆与民俗",
];
const HIST_SUGGESTS = ["大战与灾变", "旧仇恨", "未还的契约", "上古诅咒", "兴起与覆灭"];

/** 世界页格子次序——编号唯一出处；现实向收起「力量的代价」后后续格顺延，不跳号。 */
const WORLD_MOD_ORDER = ["世界舞台", "力量体系", "力量的代价", "势力", "世界铁律", "更多世界细节"];

/**
 * 格名 → 两位编号。收起的格（现实向查「力量的代价」）返回 "00"——
 * 该组合后端体检不会下发（CHECK_ITEMS_REAL 白名单），真出现即是可见的错号信号。
 */
const worldModNo = (name: string, noPower: boolean): string => {
  const order = noPower ? WORLD_MOD_ORDER.filter((n) => n !== "力量的代价") : WORLD_MOD_ORDER;
  return String(order.indexOf(name) + 1).padStart(2, "0");
};

function normalizeWorld(data: unknown): WorldData {
  const d = (data ?? {}) as Record<string, unknown>;
  const entries = (v: unknown): KvRow[] =>
    Array.isArray(v)
      ? v.map((e) => {
          const row: KvRow = {
            key: String((e as KvRow)?.key ?? ""),
            value: String((e as KvRow)?.value ?? ""),
          };
          // origin 是 lore 幂等键（(key, origin)），载入必须保留，否则整包保存会抹掉
          const origin = (e as KvRow)?.origin;
          if (origin) row.origin = String(origin);
          return row;
        })
      : [];
  const factions = (v: unknown): Array<{ name: string; note: string }> =>
    Array.isArray(v)
      ? v.map((f) => ({
          name: String((f as WorldFaction)?.name ?? ""),
          note: String((f as WorldFaction)?.note ?? ""),
        }))
      : [];
  return {
    no_power: Boolean(d.no_power),
    stage: String(d.stage ?? ""),
    power: String(d.power ?? ""),
    cost: String(d.cost ?? ""),
    history: entries(d.history),
    factions: factions(d.factions),
    constraints: entries(d.constraints),
    extra: entries(d.extra),
  };
}

const AI_CELL: Record<"stage" | "power" | "cost", string> = {
  stage: "世界舞台",
  power: "力量体系",
  cost: "力量的代价",
};

type WorldSinkKey = "stage" | "power" | "cost" | "factions" | "constraints";

export interface WorldPanelProps {
  projectId: string;
  /** 面板「让助手办」分派（c-agent-panel-consolidate）：消息直发 dock */
  onAskAssistant?: (message: string) => void;
  onDirtyChange?: (dirty: boolean) => void;
  onReceiptChange?: (r: ChangeReceiptState | null) => void;
  /** 体检修复行跳转出口：简介/题材的缺口要去对应面板补 */
  onGotoPanel?: (panel: "intro" | "genre") => void;
  /** 现实向开关状态上报（右栏力量两行随之退场） */
  onNoPowerChange?: (noPower: boolean) => void;
}

export interface WorldPanelHandle extends SettingSaveHandle {
  runAi: (key: WorldAiField | "check") => Promise<void>;
  clearAi: () => void;
  /** 助手可见写回（c-agent-visible-page-fill）：只保存本次字段；未就绪/不可见返回 null。 */
  applyAssistantField: (
    field: string,
    value: unknown,
    meta?: { label?: string; auto?: boolean },
  ) => Promise<string | null>;
}

const WorldSettingPanel = forwardRef<WorldPanelHandle, WorldPanelProps>(function WorldSettingPanel(
  { projectId, onAskAssistant, onDirtyChange, onReceiptChange, onGotoPanel, onNoPowerChange },
  ref,
) {
  const [world, setWorld] = useState<WorldData>(EMPTY);
  const [loading, setLoading] = useState(true);
  const [theme, setTheme] = useState<{ theme: string; sub: string } | null>(null);
  const { snapshotLoaded, markSaved, markDirty, getSnapshot } = useDirtyState(world, onDirtyChange);
  const { record } = useChangeReceipt(onReceiptChange);

  // ── AI 出卡确认弹窗（c-settings-ai-confirm-modal）：每行缓存最近一版结果，
  //    重开同一行直接展示缓存不再发请求，「换一个」才重新生成（D9）；
  //    体检报告卡单独开合（AI 补采纳后自动回报告，D6）。────
  interface GenEntry {
    txt: string;
    value: string | Array<{ name: string; note: string }> | Array<{ key: string; value: string }>;
    kind: "text" | "struct";
    cached: boolean;
  }
  const [cards, setCards] = useState<Partial<Record<WorldSinkKey, GenEntry>>>({});
  const [versions, setVersions] = useState<Partial<Record<WorldSinkKey | "check", number>>>({});
  const [cardKey, setCardKey] = useState<WorldSinkKey | null>(null);
  const [cardOpen, setCardOpen] = useState(false);
  const [cardError, setCardError] = useState("");
  const [check, setCheck] = useState<WorldCheckResult | null>(null);
  const [checkOpen, setCheckOpen] = useState(false);
  const [checkCached, setCheckCached] = useState(false);
  /** 报告卡内已用「AI 补」处理过的检查项（点名字标注已处理） */
  const [checkProcessed, setCheckProcessed] = useState<string[]>([]);
  const [runningKey, setRunningKey] = useState<string | null>(null);
  const busyRef = useRef(false);
  const dataRef = useRef(world);
  dataRef.current = world;
  const checkRef = useRef(check);
  checkRef.current = check;

  useEffect(() => {
    setCards({});
    setVersions({});
    setCheck(null);
    setCheckProcessed([]);
  }, [projectId]);

  // 现实向状态上报：右栏力量两行随之退场
  useEffect(() => {
    onNoPowerChange?.(world.no_power);
  }, [world.no_power, onNoPowerChange]);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    api
      .get(`/novels/${projectId}/settings/world`)
      .then((d) => {
        if (!cancelled) {
          const v = normalizeWorld(d);
          setWorld(v);
          snapshotLoaded(v);
        }
      })
      .catch(() => setLoading(false))
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    api
      .get(`/novels/${projectId}/settings/genre`)
      .then((g) => {
        if (!cancelled) setTheme({ theme: String(g?.theme ?? ""), sub: String(g?.sub_genre ?? "") });
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId]);

  const patch = (p: Partial<WorldData>) => {
    setWorld((prev) => ({ ...prev, ...p }));
    markDirty();
  };

  /** 可见写回：同步写 state + ref。 */
  const writeFields = useCallback((next: Record<string, unknown>) => {
    const cast = next as Partial<WorldData>;
    dataRef.current = { ...dataRef.current, ...cast };
    setWorld((prev) => ({ ...prev, ...cast }));
  }, []);

  /** 字段级保存：GET 当前世界 → 合并本次字段 → PUT；快照只合并本次字段。 */
  const saveFieldPayload = useSerialSave(
    useCallback(
      async (fields: Record<string, unknown>) => {
        const cur = (await api.get(
          `/novels/${projectId}/settings/world`,
        )) as Record<string, unknown> | null;
        await api.put(`/novels/${projectId}/settings/world`, {
          ...(cur ?? {}),
          ...fields,
        });
        const snap = getSnapshot() as WorldData | null;
        snapshotLoaded({ ...(snap ?? EMPTY), ...(fields as Partial<WorldData>) });
      },
      [projectId, getSnapshot, snapshotLoaded],
    ),
  );

  const { applyPatchVisible } = useAssistantFieldFill({
    specs: {
      stage: { kind: "text", maxLen: 800 },
      power: { kind: "text", maxLen: 800 },
      cost: { kind: "text", maxLen: 800 },
      no_power: { kind: "enum" },
      history: { kind: "rows" },
      factions: { kind: "rows" },
      constraints: { kind: "rows" },
      extra: { kind: "rows" },
    },
    read: () => ({ ...dataRef.current }),
    write: writeFields,
    saveFields: saveFieldPayload,
    record: (text, revert) => record(text, () => {}, revert),
    resetKey: projectId,
    isFieldDirty: (field) => {
      const snap = getSnapshot() as WorldData | null;
      if (!snap) return false;
      const key = field as keyof WorldData;
      return JSON.stringify(snap[key]) !== JSON.stringify(dataRef.current[key]);
    },
    resolveElement: (field) => document.querySelector(`[data-ai-field="${field}"]`),
  });

  const WORLD_FIELD_LABEL: Record<string, string> = {
    stage: "世界舞台",
    power: "力量体系",
    cost: "力量的代价",
    no_power: "现实向",
    history: "历史与旧账",
    factions: "势力",
    constraints: "世界铁律",
    extra: "更多世界细节",
  };

  const applyAssistantField = useCallback(
    async (field: string, value: unknown, meta?: { label?: string; auto?: boolean }) => {
      let next: Partial<WorldData> | null = null;
      if (field === "stage" || field === "power" || field === "cost") {
        const text = String(value ?? "");
        if (!text.trim()) return null;
        next = { [field]: text };
      } else if (field === "no_power") {
        next = { no_power: coerceWorldBool(value) };
      } else if (field in WORLD_ROW_CAPS) {
        if (!Array.isArray(value) || value.length === 0) return null;
        const key = field as "history" | "factions" | "constraints" | "extra";
        const merged = mergeWorldRows(
          key,
          dataRef.current[key] as Array<Record<string, unknown>>,
          value,
        );
        next = { [key]: merged } as Partial<WorldData>;
      }
      if (!next) return null;
      const label = WORLD_FIELD_LABEL[field] ?? field;
      try {
        return await applyPatchVisible(next as Record<string, unknown>, {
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

  // ── 保存（gap3：确认前先落库；存草稿同一入口） ──────────────────────────
  const save = useCallback(async (): Promise<boolean> => {
    try {
      await api.put(`/novels/${projectId}/settings/world`, {
        ...dataRef.current,
        history: dataRef.current.history.filter((e) => e.key.trim() || e.value.trim()),
        factions: dataRef.current.factions.filter((f) => f.name.trim() || f.note.trim()),
        constraints: dataRef.current.constraints.filter((e) => e.key.trim() || e.value.trim()),
        extra: dataRef.current.extra.filter((e) => e.key.trim() || e.value.trim()),
      });
      markSaved();
      return true;
    } catch (e) {
      toast.error((e as Error).message || "保存失败");
      return false;
    }
  }, [projectId, markSaved]);

  // ── AI：生成/体检（右栏与格头快捷钮共用入口） ─────────────────────────
  /** 落格形状：铁律走 kv 条目、势力走 faction 行，其余一段话 */
  const SINK_SHAPE: Record<WorldSinkKey, WorldDraftShape> = {
    stage: "text", power: "text", cost: "text",
    factions: "faction", constraints: "kv",
  };
  /** topic 用中文要素名直传后端 prompt（英文 slug 会被模型理解成「阶段/成本」） */
  const SINK_TOPIC: Record<WorldSinkKey, string> = {
    stage: "世界舞台", power: "力量体系", cost: "力量的代价",
    factions: "势力", constraints: "世界铁律",
  };
  /** 检查项名 ← 生成行（AI 补采纳后回报告标注「已处理」，D6） */
  const CHECK_FIX_ITEM: Partial<Record<WorldSinkKey, string>> = {
    power: "力量与上限",
    cost: "代价与边界",
    constraints: "铁律 × 简介",
    factions: "势力立场",
  };
  /** 当前格作者底稿 → 起草 current 参数（c-world-draft-input）：页面文本直传，
   *  未保存的半稿也算；条目格拼「名：值」行，让 AI 在已有内容上补全不推翻。 */
  const currentTextOf = (key: WorldSinkKey, w: WorldData): string => {
    if (key === "factions") {
      return w.factions
        .filter((f) => f.name.trim() || f.note.trim())
        .map((f) => (f.note ? `${f.name}：${f.note}` : f.name))
        .join("\n");
    }
    if (key === "constraints") {
      return w.constraints
        .filter((c) => c.key.trim() || c.value.trim())
        .map((c) => (c.value ? `${c.key}：${c.value}` : c.key))
        .join("\n");
    }
    return w[key];
  };

  /** 采纳收尾：标注已处理；有体检报告在则自动回报告卡（D6 修补循环不断链） */
  const afterAdopt = useCallback((key: WorldSinkKey) => {
    const item = CHECK_FIX_ITEM[key];
    if (item) setCheckProcessed((prev) => (prev.includes(item) ? prev : [...prev, item]));
    if (checkRef.current) setCheckOpen(true);
  }, []);

  const adopt = (key: "stage" | "power" | "cost" | "factions" | "constraints") => {
    const entry = cards[key];
    if (!entry) return;
    const before = dataRef.current;
    // 形状守卫：结构化格收到错配 value（AI 抖动/契约漂移）时降级，不崩渲染
    const isFactionRows = (v: unknown): v is WorldFaction[] =>
      Array.isArray(v) && v.every((x) => x && typeof x === "object" && "name" in x);
    const isKvRows = (v: unknown): v is Array<{ key: string; value: string }> =>
      Array.isArray(v) && v.every((x) => x && typeof x === "object" && "key" in x);
    if (key === "factions") {
      if (!isFactionRows(entry.value)) {
        toast.error("结果形状不对，请重试");
        return;
      }
      // 合并（同铁律口径）：按名去重、只追加新行——整体替换会在 current 截断时
      // 丢掉作者尾部条目（c-world-draft-input 评审 P2）
      const existing = new Set(before.factions.map((f) => f.name));
      const add = entry.value.filter((f) => !existing.has(f.name));
      const next = [...before.factions, ...add].slice(0, 6);
      const added = next.length - before.factions.length;
      record(
        `已采纳「势力」${added} 行（势力 ${before.factions.length} 行 → ${next.length} 行）`,
        () => setWorld((w) => ({ ...w, factions: next })),
        () => setWorld((w) => ({ ...w, factions: before.factions })),
      );
    } else if (key === "constraints") {
      if (!isKvRows(entry.value)) {
        toast.error("结果形状不对，请重试");
        return;
      }
      const rows = entry.value;
      const existing = new Set(before.constraints.map((r) => r.key));
      const add = rows.filter((r) => !existing.has(r.key));
      const next = [...before.constraints, ...add].slice(0, 10);
      record(
        `已采纳「世界铁律」${add.length} 条（${before.constraints.length} 条 → ${next.length} 条）`,
        () => setWorld((w) => ({ ...w, constraints: next })),
        () => setWorld((w) => ({ ...w, constraints: before.constraints })),
      );
    } else {
      const next = entry.value as string;
      const beforeText = before[key];
      record(
        beforeText
          ? `已采纳「${AI_CELL[key]}」，覆盖原内容（${beforeText.length} 字 → ${next.length} 字）`
          : `已采纳「${AI_CELL[key]}」（写入 ${next.length} 字）`,
        () => setWorld((w) => ({ ...w, [key]: next })),
        () => setWorld((w) => ({ ...w, [key]: beforeText })),
      );
    }
    setCardOpen(false);
    afterAdopt(key);
    toast.success("已采纳，落回对应格，可撤销或继续改");
  };

  /** 缓存命中：只开弹窗展示既有结果，不发请求（D9）。 */
  const openCached = useCallback((key: WorldSinkKey | "check") => {
    if (key === "check") {
      if (!checkRef.current) return;
      setCheckCached(true);
      setCheckOpen(true);
    } else {
      setCards((prev) => (prev[key] ? { ...prev, [key]: { ...prev[key]!, cached: true } } : prev));
      setCardError("");
      setCardKey(key);
      setCardOpen(true);
    }
  }, []);

  const runRequest = async (key: WorldAiField | "check"): Promise<void> => {
    if (busyRef.current) return;
    busyRef.current = true;
    setRunningKey(key);
    setCardError("");
    // 首跑先开弹窗给 loading 占位（生成中 SHALL 有弹窗内占位）；重生成时卡已在
    if (key === "check") setCheckOpen(true);
    else {
      setCardKey(key as WorldSinkKey);
      setCardOpen(true);
    }
    try {
      if (key === "check") {
        const r = await worldConsistencyCheck(projectId);
        setCheckProcessed([]);
        setCheckCached(false);
        setCheck({
          items: Array.isArray(r?.items) ? r.items : [],
          degraded: Boolean(r?.degraded),
          verdict: String(r?.verdict ?? ""),
        });
        setCheckOpen(true);
      } else {
        const sink = key as WorldSinkKey;
        const shape = SINK_SHAPE[sink] ?? "text";
        // 作者底稿随请求直传（dataRef 取最新——含未保存的半稿）
        const res = await worldDraftTopic(
          SINK_TOPIC[sink] ?? key, projectId, shape, currentTextOf(sink, dataRef.current),
        );
        const raw = res.value;
        const rows = Array.isArray(raw) ? raw : null;
        const txt = rows
          ? rows
              .map((r) =>
                "name" in r
                  ? `${r.name}${r.note ? `：${r.note}` : ""}`
                  : `${r.key}：${r.value}`,
              )
              .join("\n")
          : String(raw);
        setCards((prev) => ({
          ...prev,
          [key]: { txt, value: rows ?? txt, kind: shape === "text" ? "text" : "struct", cached: false },
        }));
        setCardKey(key as WorldSinkKey);
        setCardOpen(true);
      }
      setVersions((prev) => ({ ...prev, [key]: (prev[key as WorldSinkKey | "check"] ?? 0) + 1 }));
    } catch (e) {
      const reason = aiBlockReason(e);
      const msg =
        reason === "member_required"
          ? (e as Error).message || "这是会员功能——开通后可用；标准（免费）写作能力完整"
          : reason === "no_key"
            ? (e as Error).message || "先去「模型配置」添加 API Key"
            : reason === "missing_model" || reason === "invalid"
              ? "先在本书选择模型"
              : (e as Error).message || "暂不可用，请重试";
      const hasCache = key === "check" ? !!checkRef.current : !!cards[key as WorldSinkKey];
      if (hasCache) setCardError(msg);
      else {
        // 无缓存首跑失败：关门走 toast（弹窗已因占位提前打开）
        if (key === "check") setCheckOpen(false);
        else setCardOpen(false);
        toast.info(msg);
      }
    } finally {
      busyRef.current = false;
      setRunningKey(null);
    }
  };

  const runAi = async (key: WorldAiField | "check"): Promise<void> => {
    // 收编前置（c-agent-panel-consolidate）：五格起草与体检全部走对话——格底稿
    // 80 字随行（c-world-draft-input 的 current 语义由消息承载）；旧弹窗机器休眠
    if (onAskAssistant) {
      const label = SINK_TOPIC[key as WorldSinkKey] ?? "";
      if (label) {
        const current = currentTextOf(key as WorldSinkKey, dataRef.current);
        const ctxText = current ? `（当前格底稿：${current.slice(0, 80)}）` : "";
        onAskAssistant(`帮我起草世界观的「${label}」要素候选。${ctxText}`);
        return;
      }
      if (key === "check") {
        onAskAssistant("给世界观做一次一致性体检——对照简介、题材和已有设定点名冲突。");
        return;
      }
    }
    if (busyRef.current) return;
    const hasCache = key === "check" ? !!checkRef.current : !!cards[key as WorldSinkKey];
    if (hasCache) {
      openCached(key as WorldSinkKey | "check"); // 重开＝展示缓存，不重复生成（D9）
      return;
    }
    await runRequest(key);
  };

  useImperativeHandle(
    ref,
    () => ({
      save,
      markDirty,
      applyAssistantField,
      clearAi: () => {
        setCards({});
        setVersions({});
        setCardKey(null);
        setCardOpen(false);
        setCheck(null);
        setCheckOpen(false);
        setCheckProcessed([]);
      },
      runAi: (key) => runAi(key),
    }),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [save, runAi, applyAssistantField],
  );

  const noPower = world.no_power;

  if (loading) return <p className="opt">加载中…</p>;

  /** 体检项 → 补充目标格（项名与后端 CHECK_ITEMS_* 逐字对应）：告诉用户去哪个格子补内容 */
  const checkFixTarget = (name: string): string => {
    const label = (mod: string): string => `${worldModNo(mod, noPower)} ${mod}`;
    const extraNo = worldModNo("更多世界细节", noPower); // 历史与旧账挂在「更多世界细节」组内，跟组号走
    const map: Record<string, string> = {
      "简介 × 世界": label("世界舞台"),
      "题材 × 世界": label("世界舞台"),
      "力量与上限": label("力量体系"),
      "代价与边界": label("力量的代价"),
      "铁律 × 简介": label("世界铁律"),
      "势力立场": label("势力"),
      "历史自洽": `${extraNo} 历史与旧账`,
      "现实规则完备": `${extraNo} 更多世界细节`,
    };
    return map[name] || name;
  };

  /** 缺口不在世界页的检查项 → 跳转出口（去简介/题材面板补） */
  const checkGoto: Record<string, "intro" | "genre"> = {
    "简介 × 世界": "intro",
    "题材 × 世界": "genre",
  };

  /** 体检项 → AI 补：关报告卡→开对应生成卡（结果落弹窗，采纳后自动回报告，D6）；账本类两项手动补 */
  const checkFixAi = (name: string) => {
    const map: Record<string, () => Promise<void>> = {
      "力量与上限": () => runRequest("power"),
      "代价与边界": () => runRequest("cost"),
      "铁律 × 简介": () => runRequest("constraints"),
      "势力立场": () => runRequest("factions"),
    };
    const fn = map[name];
    if (fn) {
      setCheckOpen(false); // 关报告卡再开生成卡（一次生成一个格，不并发）
      void fn();
    } else toast.info("该项需要你手动补充");
  };

  /** 现实向开关与在途生成互斥：power/cost 生成在途时不切换（防「出卡、采纳写入隐藏格」） */
  const toggleNoPower = () => {
    if (runningKey === "power" || runningKey === "cost") {
      toast.info("力量/代价正在生成——等这轮结束再切换现实向");
      return;
    }
    const next = !noPower;
    const apply = () => patch({ no_power: next });
    record(
      next ? "已切到现实向：力量两格收起" : "已恢复超自然力量两格",
      apply,
      // 撤销用纯回写：值回到快照后由 useDirtyState 重算脏标记（patch 会强制脏）
      () => setWorld((w) => ({ ...w, no_power: !next })),
    );
  };

  return (
    <div>
      {/* 01 世界舞台 */}
      <div className="mod" data-od-id="mod-base">
        <div className="mod-head">
          <span className="m-no">{worldModNo("世界舞台", noPower)}</span>
          <span className="m-name">世界舞台</span>
          <span className="m-why">这是什么世界：定时代、选形态、圈出主要地点</span>
        </div>
        <div className="inherit-line" data-od-id="theme-inherit">
          {theme && (theme.theme || theme.sub) ? (
            <>
              <span className="badge ok">题材已确认</span>
              <span>
                舞台底色＝<b>{theme.theme}{theme.sub ? ` · ${theme.sub}` : ""}</b>
                （跟题材走，这里不再重复问；要换去左树「题材」）
              </span>
            </>
          ) : (
            <>
              <span className="badge warn">题材未确认</span>
              <span>先去题材页选底色，也可以先写世界</span>
            </>
          )}
        </div>
        <div className="field">
          <label>
            你的世界长什么样？
            <span className="hint">名称、时代、形态、主要地点，一段话立住</span>
          </label>
          <textarea
            className="textarea"
            rows={3}
            data-ai-field="stage"
            data-od-id="stage-input"
            value={world.stage}
            maxLength={800}
            placeholder="例：云梁界，古典王朝的修仙世界——故事集中在南境：青梧宗、柳安坊市、闭生死关的落霞谷；北境只闻其名，暂不出场"
            onChange={(e) => patch({ stage: e.target.value })}
          />
        </div>
        {/* AI 建议在弹窗出卡过目（c-settings-ai-confirm-modal） */}
      </div>

      {/* 02 力量体系 */}
      <div className="mod" data-od-id="mod-power">
        <div className="mod-head">
          <span className="m-no">{worldModNo("力量体系", noPower)}</span>
          <span className="m-name">力量体系</span>
          <span className="m-why">力量叫什么、分几级、怎么获得——上限要写死</span>
        </div>
        <div className="pwr-switch" data-od-id="no-power-switch" data-ai-field="no_power">
          <button
            className="switch-btn"
            type="button"
            role="switch"
            aria-checked={noPower}
            data-od-id="no-power-btn"
            onClick={toggleNoPower}
          >
            <span className="sw-track"><span className="sw-knob" /></span>
            <span className="sw-label">本书没有超自然力量（现实向）</span>
          </button>
          <span className="opt">开了之后力量两格收起，物理与法律规则在「更多世界细节」里补</span>
        </div>
        {!noPower && (
          <div className="field">
            <label>
              力量从哪来、分几级、上限在哪？
              <span className="hint">每级写边界，最强者尤其要写</span>
            </label>
            <textarea
              className="textarea"
              rows={3}
              data-ai-field="power"
              data-od-id="power-text"
              value={world.power}
              maxLength={800}
              placeholder="例：灵力——修为靠功法传承，天生灵根者入门快；练气到元婴共九境，金丹可毁山、不可灭城，元婴全书不出三人"
              onChange={(e) => patch({ power: e.target.value })}
            />
          </div>
        )}
        {noPower && (
          <p className="opt">现实向 · 无超自然力量——物理与法律规则在「更多世界细节」里补即可。</p>
        )}
      </div>

      {/* 03 力量的代价 */}
      {!noPower && (
        <div className="mod" data-od-id="mod-cost">
          <div className="mod-head">
            <span className="m-no">{worldModNo("力量的代价", noPower)}</span>
            <span className="m-name">力量的代价</span>
            <span className="m-why">用它要付什么：消耗、副作用、冷却、弱点</span>
          </div>
          <div className="field">
            <label>
              用它要付什么？有什么绝对不能碰的？
              <span className="hint">反例：一念毁城无消耗，冲突没得写；正例：改写他人记忆，代价是丢一段自己的</span>
            </label>
            <textarea
              className="textarea"
              rows={3}
              data-ai-field="cost"
              data-od-id="cost-input"
              value={world.cost}
              maxLength={800}
              placeholder="例：那双看穿修为漏洞的眼，每用一次自瞎一日，连用三次永久丢一段记忆；强行冲境会走火入魔，灵力枯竭仍施法，燃的是寿数"
              onChange={(e) => patch({ cost: e.target.value })}
            />
          </div>
        </div>
      )}

      {/* 04 势力 */}
      <div className="mod" data-od-id="mod-faction">
        <div className="mod-head">
          <span className="m-no">{worldModNo("势力", noPower)}</span>
          <span className="m-name">势力</span>
          <span className="m-why">谁和谁在争：先立两三个，各自想要什么、是敌是友</span>
        </div>
        <div className="fac-list" data-ai-field="factions">
          {world.factions.map((f, i) => (
            <div className="fac-row" key={i}>
              <input
                className="input fac-name"
                value={f.name}
                maxLength={20}
                placeholder="例：丹阁"
                onChange={(e) => {
                  const next = [...world.factions];
                  next[i] = { ...next[i], name: e.target.value };
                  patch({ factions: next });
                }}
              />
              <input
                className="input fac-goal"
                value={f.note}
                maxLength={200}
                placeholder="例：要为残卷讨一个说法，与青梧宗敌对"
                onChange={(e) => {
                  const next = [...world.factions];
                  next[i] = { ...next[i], note: e.target.value };
                  patch({ factions: next });
                }}
              />
              <button
                className="icon-btn"
                type="button"
                title="删除本行"
                aria-label="删除本行"
                onClick={() => patch({ factions: world.factions.filter((_, j) => j !== i) })}
              >
                <Ico d={P.trash} sw={1.7} />
              </button>
            </div>
          ))}
          {world.factions.length < 6 && (
            <button
              className="text-btn"
              type="button"
              data-od-id="fac-add"
              onClick={() => patch({ factions: [...world.factions, { name: "", note: "" }] })}
            >
              <Ico d={P.plus} sw={2} size={13} /> 加一个势力
            </button>
          )}
          {world.factions.length >= 4 && (
            <p className="opt">势力越多，冲突越难聚焦，建议 2-3 个。</p>
          )}
        </div>
      </div>

      {/* 05 世界铁律 */}
      <div className="mod" data-od-id="mod-lock" data-ai-field="constraints">
        <div className="mod-head">
          <span className="m-no">{worldModNo("世界铁律", noPower)}</span>
          <span className="m-name">世界铁律</span>
          <span className="m-why">不许破的硬边界——想到哪条写哪条，也可以自己加</span>
        </div>
        <KvListEditor
          rows={world.constraints}
          onChange={(rows) => patch({ constraints: rows })}
          suggests={LOCK_SUGGESTS}
          keyPlaceholder="铁律名（≤10字）"
          valuePlaceholder="例：元婴老祖能移山填海，不能起死回生"
          addLabel="加一条铁律"
          maxItems={10}
        />
        <p className="lock-note">确认后，写章 prompt 会逐条带上这些锁；体检也逐条对照。</p>
      </div>

      {/* 06 更多世界细节（可后补，折叠组） */}
      <details className="cfg" data-od-id="mod-extra">
        <summary>
          {worldModNo("更多世界细节", noPower)} 更多世界细节
          <span className="tag">可后补</span>
          <span className="chint">常用名目点一下就加一条，也能自己起名目——随归档持续生长</span>
          <svg className="chev" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" width="13" height="13"><path d="m6 9 6 6 6-6" /></svg>
        </summary>
        <div className="inner">
          <div className="field" style={{ marginBottom: 12 }} data-ai-field="history">
            <label>
              历史与旧账
              <span className="hint">「世界至今」活账本——创建期可空；写作期归档后 AI 在「操作」页签给出世界要素建议，逐条采纳</span>
            </label>
            <KvListEditor
              rows={world.history}
              onChange={(rows) => patch({ history: rows })}
              suggests={HIST_SUGGESTS}
              keyPlaceholder="事件名（如：丹阁大火）"
              valuePlaceholder="时间 + 经过 + 留下的后果"
              addLabel="加一条大事"
              maxItems={100}
              rowOdId="hist-row"
            />
          </div>
          <div className="field" data-ai-field="extra">
            <label>
              更多名目<span className="hint">只挑剧情会用到的，其余不写</span>
            </label>
            <KvListEditor
              rows={world.extra}
              onChange={(rows) => patch({ extra: rows })}
              suggests={EXTRA_SUGGESTS}
              addLabel="加一条"
              maxItems={50}
              rowOdId="extra-row"
            />
          </div>
        </div>
      </details>

      {/* 生成出卡：五行共用（关闭即弃；缓存重开免请求） */}
      <AiCardModal
        open={cardOpen && cardKey !== null}
        card={
          cardKey && cards[cardKey]
            ? {
                label: `让助手办 · ${SINK_TOPIC[cardKey] ?? cardKey}`,
                kind: cards[cardKey]!.kind,
                adoptText: cardKey === "constraints" || cardKey === "factions" ? "采纳 · 合并" : "采纳 · 覆盖",
                cached: cards[cardKey]!.cached,
                node: <p style={{ margin: "4px 0", whiteSpace: "pre-wrap" }}>{cards[cardKey]!.txt}</p>,
                adopt: () => adopt(cardKey),
              }
            : null
        }
        running={cardKey !== null && runningKey === cardKey}
        error={cardKey !== null && runningKey !== cardKey ? cardError : undefined}
        version={cardKey ? versions[cardKey] : undefined}
        onClose={() => setCardOpen(false)}
        onRegenerate={cardKey ? () => void runRequest(cardKey) : undefined}
        data-testid="world-ai-card"
      />

      {/* 体检报告卡（无写回；「AI 补」→ 生成卡，采纳后自动回报告并标已处理，D6） */}
      <AiCardModal
        open={checkOpen || (runningKey === "check" && !checkOpen)}
        card={check ? {
          label: "AI 体检 · 简介 × 题材 × 世界",
          kind: "report",
          cached: checkCached && runningKey !== "check",
          node: (
            <>
              <div data-od-id="world-check-result">
                {check.items.map((item: WorldCheckItem) => (
                  <div className="chk-line" key={item.name}>
                    <span className="chk-name">{item.name}</span>
                    <span className={`chk-res ${item.status}`}>
                      {item.status === "ok" ? "达标" : item.status === "warn" ? "风险" : "缺失"}
                    </span>
                    <span className="chk-note">
                      {checkProcessed.includes(item.name) ? "（已处理）" : ""}
                      {item.note}
                    </span>
                  </div>
                ))}
              </div>
              {check.degraded && (
                <p className="opt">简介或题材还没写——相关行按缺失处理，补完再体检更准。</p>
              )}
              {/* 非达标项：补充定位 + 出口（跳转/AI 起草/手动） */}
              {check.items
                .filter((item: WorldCheckItem) => item.status !== "ok")
                .map((item: WorldCheckItem, idx: number) => {
                  const gotoPanel = checkGoto[item.name];
                  const canAi = ["力量与上限", "代价与边界", "铁律 × 简介", "势力立场"].includes(item.name);
                  return (
                    <div key={idx} className="chk-fix-row" data-od-id={`chk-fix-${idx}`}>
                      <span className="opt">{item.name}需要补充</span>
                      <span className="opt">→</span>
                      <span className="opt">{checkFixTarget(item.name)}</span>
                      {gotoPanel && (
                        <button
                          className="chk-fix-ai"
                          type="button"
                          data-od-id={`chk-goto-${gotoPanel}`}
                          onClick={() => {
                            setCheckOpen(false);
                            onGotoPanel?.(gotoPanel);
                          }}
                          title={gotoPanel === "intro" ? "去简介面板补简介" : "去题材面板确认题材"}
                        >
                          {gotoPanel === "intro" ? "去补简介" : "去确认题材"}
                        </button>
                      )}
                      {canAi && (
                        <button
                          className="chk-fix-ai"
                          type="button"
                          onClick={() => checkFixAi(item.name)}
                          title={`AI 起草「${item.name}」的补充内容`}
                        >
                          AI 起草
                        </button>
                      )}
                    </div>
                  );
                })}
              {check.verdict && <p className="opt">结论：{check.verdict}</p>}
            </>
          ),
        } : null}
        running={runningKey === "check"}
        error={runningKey !== "check" ? cardError : undefined}
        version={versions["check"]}
        onClose={() => setCheckOpen(false)}
        onRegenerate={() => void runRequest("check")}
        data-testid="world-check-card"
      />
    </div>
  );
});

export default WorldSettingPanel;
