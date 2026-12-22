/** 「全书台账」维护区（c-hooks-out-of-settings）：原设定页伏笔卡整体迁入章内「伏笔」页签。
 *  能力原样承接：台账三分组＋描述搜索＋添加置顶＋伏笔卡＋删除撤销（ops token）＋自动保存
 *  （字段级防抖 PATCH＋串行队列）。AI 四能力（起草/埋坑体检/拟收束/查一致性）统一走
 *  onAskAssistant → v2 Agent / 共享 Dock；本面板不再直连旧 hooks AI HTTP 路由、
 *  也不再出旧 AiCardModal（c-retire-settings-ai-routes）。
 *  随宿主退役：设定确认门禁（≥1 条非空）/「已确认」徽标系/内容指纹基线/存草稿语义；
 *  三态徽标也随单界面收敛退役（真机反馈 2026-12-11 拍板：状态三档让作家自决策，
 *  「N 条待收束」由活跃分组计数自明），保存态面板脚自渲染。
 *  归档提案并入维护区（真机反馈 2026-12-11 拍板「提案与账合并」）：归档章的伏笔登记
 *  提案＝左列表「归档提案」分组（选中 → 右侧提案卡内采纳/驳回/重试），采纳即广播
 *  HOOKS_CHANGED_EVENT＋本地重载（新伏笔即时入列）；未归档章零提案 UI（零 chrome）。
 *  卷视图不挂本组件（单活编辑器）；ChapterWorkspace hooks 页签挂载。 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  hooksApi,
  type HookEntry,
  type HookPatchBody,
  type HookUndo,
  type VolumeTreeEntry,
  HOOKS_CHANGED_EVENT,
} from "@/lib/hooksApi";
import {
  acceptReconcile,
  fetchReconcile,
  KIND_LABEL,
  rejectReconcile,
  retryReconcile,
  type ReconcileRow,
} from "@/lib/reconcileApi";
import {
  DESCRIPTION_MAX,
  HOOK_STATUSES,
  HOOK_TYPES,
  PAYOFF_NOTE_MAX,
  priorityLabel,
  typeLabel,
} from "@/lib/hooksModel";
import { toast } from "@/lib/toast";
import { nodeLabel } from "@/lib/nodeTitle";
import { Ico, P } from "@/components/icons";
import { HOOKS_ASK_COMMANDS, type HooksSelection } from "@/lib/chatRegistry";

interface Props {
  projectId: string;
  /** 章内页签的当前章 ref：归档提案拉取（fetchReconcile）用 */
  chapterRef?: string;
  /** 本章已归档：归档后提案区随维护区挂载（5s 轮询，ReconcilePane 同款节奏） */
  archived?: boolean;
  /** 伏笔 AI → 统一助手（NovelWorkspace.askAssistant 沿章工作区传下） */
  onAskAssistant?: (message: string) => void;
  /** 当前选中伏笔上报（dock chips 的 hooks_payoff / hooks_check_one 参数来源） */
  onSelectionChange?: (hook: HooksSelection | null) => void;
}

export type HookSaveState = "saved" | "saving" | "dirty" | "failed";

type HookStatusValue = (typeof HOOK_STATUSES)[number];

const GROUP_LABEL: Record<HookStatusValue, string> = {
  active: "活跃",
  resolved: "已收束",
  abandoned: "废弃",
};

/** 提案状态文案（并入维护区的归档提案；ReconcilePane 同款词汇） */
const PROP_STATUS_TEXT: Record<ReconcileRow["status"], string> = {
  pending: "待确认",
  accepted: "已采纳",
  rejected: "已驳回",
  failed: "失败",
};

/** 提案明细逐条（卡内一行一条；ReconcilePane rowSummary 的分条版） */
function rowSummaryParts(row: ReconcileRow): string[] {
  const p = row.payload ?? {};
  const parts: string[] = [];
  for (const it of p.items ?? []) {
    if (it.key) parts.push(`${it.key}：${it.value ?? ""}`);
    else if (it.name) parts.push(`${it.name}：${it.state_change ?? ""}`);
    else if (it.owner)
      parts.push(`${it.owner}↔${it.other}（${it.rel_type ?? ""}·${it.stance ?? ""}）`);
  }
  for (const it of p.planted ?? []) parts.push(`埋下：${it.description ?? ""}`);
  for (const it of p.resolved ?? []) parts.push(`收束：${it.description ?? ""}`);
  return parts;
}

/** 新增行默认值（与原型一致：活跃/悬念/中优先级/各章位留空）。 */
function emptyHook(projectId: string, tempId: string): HookEntry {
  return {
    id: tempId,
    novel_id: projectId,
    seq: 0,
    code: "#H-????",
    description: "",
    type: "mystery",
    priority: 2,
    status: "active",
    introduced_chapter_id: null,
    planned_chapter_id: null,
    resolved_chapter_id: null,
    mentioned_chapter_id: null,
    payoff_note: "",
    created_at: null,
    updated_at: null,
  };
}

const HooksLedgerPanel = ({
  projectId,
  chapterRef,
  archived = false,
  onAskAssistant,
  onSelectionChange,
}: Props) => {
  const [loading, setLoading] = useState(true);
  const [items, setItems] = useState<HookEntry[]>([]);
  const [vols, setVols] = useState<VolumeTreeEntry[]>([]);
  const [selectedId, setSelectedId] = useState("");
  const [query, setQuery] = useState("");
  /** 废弃组默认不渲染（用户拍板 09-29）：列表尾开关控制，点开后可选中废弃条目改回活跃 */
  const [showAbandoned, setShowAbandoned] = useState(false);
  const [saveState, setSaveState] = useState<HookSaveState>("saved");
  /** 删除回执（面板内自管）：最近一条 + 撤销凭证；8 秒自清窗口 */
  const [receipt, setReceipt] = useState<{ text: string; undo: HookUndo } | null>(null);
  const [dirty, setDirty] = useState(false);

  const itemsRef = useRef<HookEntry[]>([]);
  itemsRef.current = items;
  const selectedIdRef = useRef("");
  selectedIdRef.current = selectedId;
  const saveStateRef = useRef<HookSaveState>("saved");
  saveStateRef.current = saveState;
  const queueRef = useRef<{ hookId: string; field: string; value: unknown }[]>([]);
  const runningRef = useRef(false);
  const timerRef = useRef<number | null>(null);
  /** 在途建行（乐观 temp 行 → POST 真 id 替换）；PATCH 队列在 flush 时先等它 */
  const creatingRef = useRef<Promise<unknown> | null>(null);
  /** 本地编辑代数：assistant 刷新 GET 在途时若发生新编辑，丢弃旧响应重试。 */
  const itemsEpochRef = useRef(0);
  const receiptTimerRef = useRef<number | null>(null);
  const descInputRef = useRef<HTMLTextAreaElement>(null);
  const outSelectRef = useRef<HTMLSelectElement>(null);
  /** AI 行跳转落点：引入章节（采纳后聚焦）/ 计划收束（未定期·超期）/ 怎么收的（无留痕） */
  const inSelectRef = useRef<HTMLSelectElement>(null);
  const planSelectRef = useRef<HTMLSelectElement>(null);
  const howInputRef = useRef<HTMLTextAreaElement>(null);

  const applySaveState = useCallback((s: HookSaveState) => {
    setSaveState(s);
  }, []);

  const markDirty = useCallback(() => setDirty(true), []);
  const clearDirty = useCallback(() => setDirty(false), []);

  const reloadList = useCallback(async (): Promise<HookEntry[]> => {
    const data = await hooksApi.list(projectId);
    setItems(data.items);
    return data.items;
  }, [projectId]);

  // ── 初始加载：台账 + 卷章树（选择器数据源） ──────────────────────────
  useEffect(() => {
    let alive = true;
    (async () => {
      try {
        const [data, volsRes] = await Promise.all([
          hooksApi.list(projectId),
          hooksApi.volumes(projectId).catch(() => [] as VolumeTreeEntry[]),
        ]);
        if (!alive) return;
        setItems(data.items);
        setVols(volsRes);
        if (data.items.length) {
          selectedIdRef.current = data.items[0].id;
          setSelectedId(data.items[0].id);
        }
      } catch {
        if (alive) toast.error("伏笔加载失败，请刷新重试");
      } finally {
        if (alive) setLoading(false);
      }
    })();
    return () => {
      alive = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId]);

  // ── 自动保存：串行队列 flush（字段级 PATCH；无 rev——失败即丢弃该项，不热循环） ──
  const flushQueue = useCallback(async () => {
    if (runningRef.current || queueRef.current.length === 0) return;
    runningRef.current = true;
    applySaveState("saving");
    try {
      while (queueRef.current.length > 0) {
        if (creatingRef.current) await creatingRef.current.catch(() => {});
        const next = queueRef.current.shift()!;
        try {
          await hooksApi.patch(projectId, next.hookId, { [next.field]: next.value });
        } catch {
          applySaveState("failed");
          toast.error("自动保存失败——请检查网络后重试");
        }
      }
      if (saveStateRef.current !== "failed") {
        applySaveState("saved");
        clearDirty();
      }
    } finally {
      runningRef.current = false;
      if (queueRef.current.length > 0) void flushQueue();
    }
  }, [projectId, applySaveState, clearDirty]);

  // 统一助手采纳/撤销伏笔写入后，先让在途自动保存与建行收口，再刷新本地列表；
  // 不能直接 reload 覆盖 600ms 防抖队列里的本地编辑或 temp 行。
  useEffect(() => {
    let alive = true;
    const onChanged = (event: Event) => {
      const detail = (event as CustomEvent<{ projectId?: string; source?: string }>).detail;
      if (
        detail?.projectId !== projectId ||
        (detail?.source !== "assistant-adopt" && detail?.source !== "assistant-undo")
      ) {
        return;
      }
      void (async () => {
        try {
          if (timerRef.current) window.clearTimeout(timerRef.current);
          const deadline = Date.now() + 8000;
          while (Date.now() < deadline && alive) {
            if (runningRef.current || queueRef.current.length > 0) {
              if (!runningRef.current) await flushQueue();
              else await new Promise((resolve) => setTimeout(resolve, 20));
              continue;
            }
            if (creatingRef.current) {
              await creatingRef.current.catch(() => {});
              continue;
            }
            const epoch = itemsEpochRef.current;
            const data = await hooksApi.list(projectId);
            if (!alive) return;
            // GET 在途期间若发生新编辑/temp 建行，丢弃这份旧响应并重试，
            // 不用旧服务端数据覆盖本地乐观更新。
            if (
              itemsEpochRef.current !== epoch ||
              runningRef.current ||
              queueRef.current.length > 0 ||
              creatingRef.current
            ) {
              continue;
            }
            setItems(data.items);
            return;
          }
        } catch {
          /* 刷新失败不覆盖当前本地状态；后续事件/重挂会再取 */
        }
      })();
    };
    window.addEventListener(HOOKS_CHANGED_EVENT, onChanged);
    return () => {
      alive = false;
      window.removeEventListener(HOOKS_CHANGED_EVENT, onChanged);
    };
  }, [projectId, flushQueue, reloadList]);

  const enqueue = useCallback(
    (hookId: string, field: string, value: unknown) => {
      queueRef.current = queueRef.current.filter(
        (op) => !(op.hookId === hookId && op.field === field),
      );
      queueRef.current.push({ hookId, field, value });
      markDirty();
      applySaveState("dirty");
      if (timerRef.current) window.clearTimeout(timerRef.current);
      timerRef.current = window.setTimeout(() => void flushQueue(), 600);
    },
    [flushQueue, markDirty, applySaveState],
  );

  const setField = useCallback(
    (field: keyof HookEntry, value: unknown) => {
      const hookId = selectedIdRef.current;
      if (!hookId) return;
      itemsEpochRef.current += 1;
      setItems((prev) => prev.map((h) => (h.id === hookId ? { ...h, [field]: value } : h)));
      enqueue(hookId, field, value);
    },
    [enqueue],
  );

  // ── 建行（乐观 temp 行 → 串行 POST 真 id 替换）────────────────────────
  // 「添加伏笔」与 AI 采纳共用：批1 的「POST 回踩清本地输入」竞态修复语义原样保留——
  // temp 行上用户已抢编辑的值用队列现值合并，不被 POST 响应整行回踩。
  const createRows = useCallback(
    (bodies: HookPatchBody[]): Promise<string[]> => {
      const temps = bodies.map(
        (body) =>
          ({ tempId: `temp-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`, body }),
      );
      itemsEpochRef.current += 1;
      setItems((prev) => [
        ...prev,
        ...temps.map(
          (t) => ({ ...emptyHook(projectId, t.tempId), ...t.body }) as HookEntry,
        ),
      ]);
      selectedIdRef.current = temps[0].tempId;
      setSelectedId(temps[0].tempId);
      setQuery("");
      markDirty();
      applySaveState("dirty");
      const run = (async () => {
        try {
          await creatingRef.current?.catch(() => {});
          const ids: string[] = [];
          for (const t of temps) {
            const created = await hooksApi.create(projectId, t.body);
            ids.push(created.id);
            const merged: HookEntry = { ...created };
            for (const op of queueRef.current) {
              if (op.hookId === t.tempId)
                (merged as unknown as Record<string, unknown>)[op.field] = op.value;
            }
            setItems((prev) => prev.map((h) => (h.id === t.tempId ? merged : h)));
            queueRef.current.forEach((op) => {
              if (op.hookId === t.tempId) op.hookId = created.id;
            });
          }
          if (selectedIdRef.current === temps[0].tempId) {
            selectedIdRef.current = ids[0];
            setSelectedId(ids[0]);
          }
          if (queueRef.current.length === 0) {
            applySaveState("saved");
            clearDirty();
          }
          return ids;
        } catch (e) {
          // 失败：回滚 temp 行、选中回正、保存态置失败（调用方决定 toast 文案）
          setItems((prev) => prev.filter((h) => !temps.some((t) => t.tempId === h.id)));
          if (temps.some((t) => t.tempId === selectedIdRef.current)) {
            const rest = itemsRef.current.filter(
              (h) => !temps.some((t) => t.tempId === h.id),
            );
            selectedIdRef.current = rest[0]?.id ?? "";
            setSelectedId(rest[0]?.id ?? "");
          }
          applySaveState("failed");
          throw e;
        }
      })();
      creatingRef.current = run;
      void run.then(
        () => {
          if (creatingRef.current === run) creatingRef.current = null;
        },
        () => {
          if (creatingRef.current === run) creatingRef.current = null;
        },
      );
      return run;
    },
    [projectId, markDirty, applySaveState, clearDirty],
  );

  const addHook = useCallback(() => {
    createRows([{}]).catch(() => {
      toast.error("添加失败，请重试");
    });
    window.setTimeout(() => descInputRef.current?.focus(), 0);
  }, [createRows]);

  // ── 删除：即落库 DELETE＋ops token；回执 8 秒自清；撤销按原 id 原样恢复 ──
  const doDelete = useCallback(async () => {
    itemsEpochRef.current += 1;
    if (timerRef.current) window.clearTimeout(timerRef.current);
    await flushQueue();
    if (creatingRef.current) await creatingRef.current.catch(() => {});
    const target = itemsRef.current.find((h) => h.id === selectedIdRef.current);
    if (!target || target.id.startsWith("temp-")) return;
    try {
      const res = await hooksApi.remove(projectId, target.id);
      queueRef.current = queueRef.current.filter((op) => op.hookId !== target.id);
      const data = await hooksApi.list(projectId);
      setItems(data.items);
      const rest = data.items;
      selectedIdRef.current = rest[0]?.id ?? "";
      setSelectedId(rest[0]?.id ?? "");
      setReceipt({ text: `${res.receipt} · 8 秒内可点撤销`, undo: res.undo });
      if (receiptTimerRef.current) window.clearTimeout(receiptTimerRef.current);
      receiptTimerRef.current = window.setTimeout(() => setReceipt(null), 8000);
    } catch (e) {
      toast.error((e as Error).message || "删除失败");
    }
  }, [projectId, flushQueue]);

  const doUndo = useCallback(async () => {
    itemsEpochRef.current += 1;
    const rec = receipt;
    if (!rec) return;
    try {
      const restored = await hooksApi.restore(projectId, rec.undo);
      setReceipt(null);
      if (receiptTimerRef.current) window.clearTimeout(receiptTimerRef.current);
      await reloadList();
      selectedIdRef.current = restored.id;
      setSelectedId(restored.id);
      toast.success("已撤销，按原编号原样找回");
    } catch (e) {
      // token 过期/被顶掉（409）：窗口已关，重试不可用——收起回执并明示
      setReceipt(null);
      toast.error((e as Error).message || "撤销窗口已过，无法恢复");
    }
  }, [receipt, projectId, reloadList]);

  // ── 归档提案（并入维护区，真机拍板 12-11）：归档章拉取＋5s 轮询＋卡内决策 ──
  // 选中提案 → 右侧提案卡（采纳/驳回/重试）；采纳＝提案写回真表 novel_hooks：
  // 广播 HOOKS_CHANGED_EVENT（页签泡泡等外部投影重取）＋本地 reloadList（新伏笔即时入列）。
  const [propRows, setPropRows] = useState<ReconcileRow[]>([]);
  const [propsBusy, setPropsBusy] = useState<string | null>(null);
  const [propsError, setPropsError] = useState<string | null>(null);
  const [propSelId, setPropSelId] = useState("");

  const refreshProps = useCallback(async () => {
    if (!archived || !chapterRef) return;
    try {
      const data = await fetchReconcile(projectId, chapterRef);
      setPropRows(data.rows.filter((r) => r.kind === "hooks"));
      setPropsError(null);
    } catch {
      setPropsError("收尾进度获取失败，稍后自动重试");
    }
  }, [archived, chapterRef, projectId]);

  useEffect(() => {
    if (!archived) {
      setPropRows([]);
      setPropSelId("");
      return;
    }
    void refreshProps();
    const t = setInterval(() => void refreshProps(), 5000);
    return () => clearInterval(t);
  }, [archived, refreshProps]);

  const propAct = useCallback(
    async (row: ReconcileRow, fn: () => Promise<unknown>, hooksChanged: boolean) => {
      setPropsBusy(row.id);
      try {
        await fn();
        if (hooksChanged) {
          window.dispatchEvent(
            new CustomEvent(HOOKS_CHANGED_EVENT, { detail: { projectId } }),
          );
          // 重载失败不打断采纳回执：提案已写回真表，台账随下次动作/重挂自愈
          await reloadList().catch(() => {});
        }
      } finally {
        setPropsBusy(null);
        void refreshProps();
      }
    },
    [projectId, refreshProps, reloadList],
  );

  // ── 状态三态切换：切换即挪组、选中跟随；resolved→active 保留收束记录（PATCH 只动 status） ──
  const switchStatus = useCallback(
    (to: HookStatusValue) => {
      const cur = itemsRef.current.find((h) => h.id === selectedIdRef.current);
      if (!cur || cur.status === to) return;
      setField("status", to);
      if (to === "resolved") {
        toast.info("已移入「已收束」——选收束章节、补一句怎么收的");
        window.setTimeout(() => outSelectRef.current?.focus(), 0);
      } else if (to === "abandoned") {
        toast.info("已移入「废弃」——不再收束，移回活跃可重新埋");
      } else {
        toast.info("已移回「活跃」——记得补计划收束章");
      }
    },
    [setField],
  );

  // ── 章节引用显示：树内查 label；悬挂 id 显示「章节已删」；空显示占位 ──────
  const chLabel = useCallback(
    (id: string | null): string => {
      if (!id) return "";
      for (const v of vols) {
        const ch = v.chapters.find((c) => c.id === id);
        if (ch)
          return `第 ${String(ch.chapter).padStart(2, "0")} 章${ch.title ? ` · ${ch.title}` : ""}`;
      }
      return "章节已删";
    },
    [vols],
  );

  /** 章 id → 章号（该收了判定用；已删章 → null） */
  const plannedChNo = useCallback(
    (id: string | null): number | null => {
      if (!id) return null;
      for (const v of vols) {
        const ch = v.chapters.find((c) => c.id === id);
        if (ch) return ch.chapter;
      }
      return null;
    },
    [vols],
  );

  /** 主线最新章号（该收了分母；空树 null → 不标） */
  const latestChNo = useMemo(() => {
    let m: number | null = null;
    for (const v of vols)
      for (const c of v.chapters) if (m == null || c.chapter > m) m = c.chapter;
    return m;
  }, [vols]);

  const selected = items.find((h) => h.id === selectedId) ?? null;
  // 选中伏笔上报宿主 → assistantScope.hooksSelection：dock 的拟收束/查一致性
  // chips 据此带 hook_id/description/... 工具参数（临时行未落库前不上报）。
  useEffect(() => {
    if (!selected || selected.id.startsWith("temp-")) {
      onSelectionChange?.(null);
      return;
    }
    onSelectionChange?.({
      id: selected.id,
      code: selected.code,
      description: selected.description,
      type: selected.type,
      priority: selected.priority,
      planned_chapter_id: selected.planned_chapter_id,
    });
  }, [
    selected?.id,
    selected?.code,
    selected?.description,
    selected?.type,
    selected?.priority,
    selected?.planned_chapter_id,
    onSelectionChange,
  ]);
  useEffect(() => () => onSelectionChange?.(null), [onSelectionChange]);

  /** 选中提案（非空时右侧出提案卡，接管伏笔卡位；行被后台刷新掉即回落） */
  const propSel = propRows.find((r) => r.id === propSelId) ?? null;

  const saveStateLabel =
    saveState === "saving"
      ? "保存中…"
      : saveState === "dirty"
        ? "有未落库修改"
        : saveState === "failed"
          ? "保存失败 · 请重试"
          : "已自动保存";

  // ── 台账渲染数据：三分组＋搜索过滤（空组不渲染；废弃组默认隐藏，开关后可见） ──
  const q = query.trim();
  const abandonedCount = items.filter((h) => h.status === "abandoned").length;
  const groups = HOOK_STATUSES.filter(
    (status) => status !== "abandoned" || showAbandoned,
  ).map((status) => ({
    status: status as HookStatusValue,
    label: GROUP_LABEL[status as HookStatusValue],
    rows: items.filter(
      (h) => h.status === status && (!q || h.description.includes(q)),
    ),
  }));
  const visibleCount = groups.reduce((n, g) => n + g.rows.length, 0);

  /** 章节选择器公共片：按卷 optgroup；悬挂 id 补「章节已删」占位选项（保留值不丢） */
  const chapterOptions = (value: string | null) => {
    const dangling = value && !vols.some((v) => v.chapters.some((c) => c.id === value));
    return (
      <>
        {dangling && <option value={value}>章节已删</option>}
        {vols.map((v, vi) => (
          <optgroup key={v.ref} label={nodeLabel("卷", vi + 1, v.title)}>
            {v.chapters.map((c) => (
              <option key={c.id} value={c.id}>
                第 {String(c.chapter).padStart(2, "0")} 章{c.title ? ` · ${c.title}` : ""}
              </option>
            ))}
          </optgroup>
        ))}
      </>
    );
  };

  if (loading) return <p className="opt">加载中…</p>;

  const stateTagCls =
    selected?.status === "resolved"
      ? "st-resolved"
      : selected?.status === "abandoned"
        ? "st-abandoned"
        : "st-active";

  return (
    <div className="hk-root">
      <div className="hk-sub">
        {/* ═══ 子栏左 · 伏笔台账 ═══ */}
        <nav className="hk-tree" data-od-id="tree-hooks" aria-label="伏笔台账">
          <div className="hk-tree-top">
            伏笔<span className="hk-cnt num">{visibleCount}</span>
          </div>
          <button type="button" className="hk-add" data-od-id="btn-add-hook" onClick={addHook}>
            <Ico d={P.plus} size={13} /> 添加伏笔
          </button>
          <input
            className="hk-search"
            type="search"
            placeholder="搜描述…"
            aria-label="搜索伏笔描述"
            data-od-id="search-hook"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
          <div className="hk-list" data-ai-field="hooks">
            {/* ═══ 归档提案分组（并入维护区，真机拍板 12-11；未归档章零提案 UI）═══ */}
            {archived && (
              <div data-od-id="hooks-proposals">
                {propsError && (
                  <p className="opt" style={{ padding: "4px 8px" }}>
                    {propsError}
                  </p>
                )}
                {(() => {
                  const pendingRows = propRows.filter((r) => r.status === "pending");
                  const failedRows = propRows.filter((r) => r.status === "failed");
                  const decidedRows = propRows.filter(
                    (r) => r.status === "accepted" || r.status === "rejected",
                  );
                  const activeRows = [...pendingRows, ...failedRows];
                  const propRowView = (row: ReconcileRow) => (
                    <button
                      key={row.id}
                      type="button"
                      className={`hk-item${propSelId === row.id ? " on" : ""}`}
                      data-od-id={`reconcile-${row.id}`}
                      onClick={() => setPropSelId(row.id)}
                    >
                      <span className={`hk-dot prop ${row.status}`} />
                      <span className="hk-b">
                        <span className="hk-name">
                          {rowSummaryParts(row).join("；") || "（无明细）"}
                        </span>
                        <span className="hk-meta">
                          <span className={`rc-status rc-${row.status}`}>
                            {PROP_STATUS_TEXT[row.status]}
                          </span>
                          <span>{KIND_LABEL[row.kind] ?? row.kind}</span>
                        </span>
                      </span>
                    </button>
                  );
                  return (
                    <>
                      {activeRows.length > 0 ? (
                        <div>
                          <div className="hk-group">
                            <span className="hk-g-dot prop" />
                            归档提案
                            <span className="hk-g-cnt num">{activeRows.length}</span>
                          </div>
                          {activeRows.map(propRowView)}
                        </div>
                      ) : (
                        decidedRows.length === 0 &&
                        !propsError && (
                          <p className="opt" style={{ padding: "4px 8px" }}>
                            收尾进行中，产出的建议会出现在这里……
                          </p>
                        )
                      )}
                      {decidedRows.length > 0 && (
                        <details className="rc-decided" style={{ padding: "2px 8px" }}>
                          <summary>已处理 {decidedRows.length} 条（点开留痕）</summary>
                          {decidedRows.map(propRowView)}
                        </details>
                      )}
                    </>
                  );
                })()}
              </div>
            )}
            {groups.map((g) =>
              g.rows.length === 0 ? null : (
                <div key={g.status}>
                  <div className="hk-group">
                    <span className={`hk-g-dot ${g.status}`} />
                    {g.label}
                    <span className="hk-g-cnt num">{g.rows.length}</span>
                  </div>
                  {g.rows.map((h) => (
                    <button
                      key={h.id}
                      type="button"
                      className={`hk-item${selectedId === h.id ? " on" : ""}`}
                      onClick={() => {
                        setPropSelId(""); // 点回伏笔行＝卡区交还伏笔卡
                        if (h.id === selectedIdRef.current) return;
                        if (timerRef.current) window.clearTimeout(timerRef.current);
                        void flushQueue().then(() => {
                          selectedIdRef.current = h.id;
                          setSelectedId(h.id);
                        });
                      }}
                    >
                      <span className={`hk-dot ${h.status}`} />
                      <span className="hk-b">
                        <span className="hk-name">{h.description || "未填写"}</span>
                        <span className="hk-meta">
                          <span className="hk-type">{typeLabel(h.type)}</span>
                          <span>{priorityLabel(h.priority)}</span>
                          <span className="hk-ch">
                            {h.status === "resolved"
                              ? `收于 ${chLabel(h.resolved_chapter_id) || "未记"}`
                              : chLabel(h.introduced_chapter_id) || "未记章"}
                          </span>
                          {/* 推进与兑现可见（c-hooks-advance-ledger）：
                              最近推进（mentioned，晚于埋点才有意义）、计划收、该收了 */}
                          {h.status === "active" &&
                            h.mentioned_chapter_id &&
                            h.mentioned_chapter_id !== h.introduced_chapter_id && (
                              <span className="hk-ch">
                                最近推进 ·{" "}
                                {(chLabel(h.mentioned_chapter_id) || "").split(" · ")[0] || "—"}
                              </span>
                            )}
                          {h.status === "active" && h.planned_chapter_id && (
                            <span className="hk-ch">
                              计划收 · {(chLabel(h.planned_chapter_id) || "").split(" · ")[0]}
                            </span>
                          )}
                          {h.status === "active" &&
                            h.planned_chapter_id &&
                            plannedChNo(h.planned_chapter_id) != null &&
                            latestChNo != null &&
                            plannedChNo(h.planned_chapter_id)! <= latestChNo && (
                              <span className="hk-due" data-testid="hook-due">
                                该收了
                              </span>
                            )}
                        </span>
                      </span>
                    </button>
                  ))}
                </div>
              ),
            )}
            {q && visibleCount === 0 && (
              <p className="opt" style={{ padding: "4px 8px" }}>
                没有找到——换个词试试。
              </p>
            )}
            {abandonedCount > 0 && (
              <div style={{ padding: "4px 8px" }}>
                <button
                  type="button"
                  className="btn btn-ghost btn-sm"
                  data-testid="toggle-abandoned"
                  onClick={() => setShowAbandoned((v) => !v)}
                >
                  {showAbandoned
                    ? "隐藏已废弃"
                    : `显示已废弃（${abandonedCount}）`}
                </button>
              </div>
            )}
          </div>
        </nav>

        {/* ═══ 子栏右 · 提案卡（选中提案时接管卡位）／伏笔卡 ═══ */}
        <div className="hk-main">
          {propSel ? (
            <div data-od-id="hook-proposal-card">
              <div className="hk-sec-label" style={{ marginTop: 0 }}>
                归档提案
                <span className={`hk-sl-tag st-prop-${propSel.status}`}>
                  {PROP_STATUS_TEXT[propSel.status]}
                </span>
                <span className="hk-kv-static">{KIND_LABEL[propSel.kind] ?? propSel.kind}</span>
              </div>
              <div className="hk-kv">
                {(() => {
                  const parts = rowSummaryParts(propSel);
                  if (parts.length === 0)
                    return (
                      <div className="hk-kv-row hk-span2">
                        <span className="hk-kv-k">提案明细</span>
                        <span style={{ flex: 1, minWidth: 0, fontSize: 12.5 }}>（无明细）</span>
                      </div>
                    );
                  return parts.map((line, i) => (
                    <div className="hk-kv-row hk-span2" key={i}>
                      <span className="hk-kv-k">{i === 0 ? "提案明细" : " "}</span>
                      <span style={{ flex: 1, minWidth: 0, fontSize: 12.5 }}>{line}</span>
                    </div>
                  ));
                })()}
                {propSel.error && (
                  <div className="hk-kv-row hk-span2">
                    <span className="hk-kv-k">失败原因</span>
                    <span className="rc-error" style={{ display: "block" }}>
                      {propSel.error}
                    </span>
                  </div>
                )}
              </div>
              <div className="hk-del-row">
                {propSel.status === "pending" && (
                  <>
                    <button
                      type="button"
                      className="btn btn-primary btn-sm"
                      disabled={propsBusy === propSel.id}
                      onClick={() =>
                        void propAct(
                          propSel,
                          () => acceptReconcile(projectId, chapterRef ?? "", propSel.id),
                          true,
                        )
                      }
                    >
                      采纳
                    </button>
                    <button
                      type="button"
                      className="btn btn-ghost btn-sm"
                      disabled={propsBusy === propSel.id}
                      onClick={() =>
                        void propAct(
                          propSel,
                          () => rejectReconcile(projectId, chapterRef ?? "", propSel.id),
                          false,
                        )
                      }
                    >
                      驳回
                    </button>
                    <span className="hk-del-hint">
                      采纳后登记为正式伏笔（可随时改状态或删除）；驳回则留痕不写回。
                    </span>
                  </>
                )}
                {propSel.status === "failed" && (
                  <>
                    <button
                      type="button"
                      className="btn btn-secondary btn-sm"
                      disabled={propsBusy === propSel.id}
                      onClick={() =>
                        void propAct(
                          propSel,
                          () => retryReconcile(projectId, chapterRef ?? "", propSel.id),
                          false,
                        )
                      }
                    >
                      重试
                    </button>
                    <span className="hk-del-hint">这条提案产出失败——重试会重新生成。</span>
                  </>
                )}
                {(propSel.status === "accepted" || propSel.status === "rejected") && (
                  <span className="hk-del-hint">
                    {propSel.status === "accepted"
                      ? "已采纳——登记进左侧台账，可随时改状态或删除。"
                      : "已驳回——仅留痕，不写回台账。"}
                  </span>
                )}
              </div>
              {propSel.status === "pending" && (
                <p className="opt" style={{ marginTop: 10 }}>
                  未确认的提案不参与后续章节的写作参考；不处理也不影响继续写作。
                </p>
              )}
            </div>
          ) : selected ? (
            <div data-od-id="hook-card">
              <div className="hk-sec-label" style={{ marginTop: 0 }}>
                伏笔卡
                <span className="hk-kv-static num">{selected.code}</span>
                <span className={`hk-sl-tag ${stateTagCls}`}>{GROUP_LABEL[selected.status]}</span>
              </div>
              <div className="hk-kv" data-od-id="kv-hook">
                <div className="hk-kv-row hk-span2">
                  <span className="hk-kv-k">
                    伏笔描述<i className="req">必填</i>
                  </span>
                  <textarea
                    ref={descInputRef}
                    className="textarea"
                    rows={2}
                    maxLength={DESCRIPTION_MAX}
                    data-od-id="input-hook-desc"
                    placeholder="埋了什么钩子、读者会记挂什么。例：父亲失踪前塞给林拾的半页残卷——缺的半页在哪？"
                    value={selected.description}
                    onChange={(e) => setField("description", e.target.value)}
                  />
                </div>
                <div className="hk-kv-row">
                  <span className="hk-kv-k">引入章节</span>
                  <select
                    ref={inSelectRef}
                    className="input"
                    data-od-id="select-hook-in"
                    aria-label="引入章节"
                    value={selected.introduced_chapter_id ?? ""}
                    onChange={(e) => setField("introduced_chapter_id", e.target.value || null)}
                  >
                    {chapterOptions(selected.introduced_chapter_id)}
                  </select>
                </div>
                {/* 最近推进（c-hooks-advance-ledger）：收尾 AI 对账留痕，只读展示 */}
                {selected.mentioned_chapter_id &&
                  selected.mentioned_chapter_id !== selected.introduced_chapter_id && (
                    <div className="hk-kv-row">
                      <span className="hk-kv-k">最近推进</span>
                      <span className="hk-kv-v">{chLabel(selected.mentioned_chapter_id) || "—"}</span>
                    </div>
                  )}
                {selected.status !== "resolved" && (
                  <div className="hk-kv-row">
                    <span className="hk-kv-k">
                      计划收束<span className="hk-kv-hint">章未建可先留空</span>
                    </span>
                    <select
                      ref={planSelectRef}
                      className="input"
                      data-od-id="select-hook-plan"
                      aria-label="计划收束章节"
                      value={selected.planned_chapter_id ?? ""}
                      onChange={(e) => setField("planned_chapter_id", e.target.value || null)}
                    >
                      <option value="">选章节（章未建可先留空）</option>
                      {chapterOptions(selected.planned_chapter_id)}
                    </select>
                  </div>
                )}
                <div className="hk-kv-row">
                  <span className="hk-kv-k">类型</span>
                  <select
                    className="input"
                    data-od-id="select-hook-type"
                    aria-label="伏笔类型"
                    value={selected.type}
                    onChange={(e) => setField("type", e.target.value)}
                  >
                    {HOOK_TYPES.map((t) => (
                      <option key={t.k} value={t.k}>
                        {t.label}
                      </option>
                    ))}
                  </select>
                </div>
                <div className="hk-kv-row">
                  <span className="hk-kv-k">优先级</span>
                  <div className="hk-cap-row" data-od-id="seg-hook-priority" role="group" aria-label="优先级">
                    {[1, 2, 3].map((pri) => (
                      <button
                        key={pri}
                        type="button"
                        className={`cap cap-sm${selected.priority === pri ? " on" : ""}`}
                        onClick={() => setField("priority", pri)}
                      >
                        {priorityLabel(pri)}
                      </button>
                    ))}
                  </div>
                </div>
                <div className="hk-kv-row">
                  <span className="hk-kv-k">状态</span>
                  <div style={{ flex: 1, minWidth: 0 }}>
                    <div className="hk-cap-row" data-od-id="seg-hook-state" role="group" aria-label="状态">
                      {HOOK_STATUSES.map((s) => (
                        <button
                          key={s}
                          type="button"
                          className={`cap cap-sm${selected.status === s ? " on" : ""}`}
                          onClick={() => switchStatus(s as HookStatusValue)}
                        >
                          {GROUP_LABEL[s as HookStatusValue]}
                        </button>
                      ))}
                    </div>
                    <p className="hk-seg-note">
                      {selected.status === "resolved"
                        ? "已收束的还留着收束记录——改错章随时改回来。"
                        : selected.status === "abandoned"
                          ? "废弃＝不再收束；移回「活跃」可重新埋。"
                          : "切换后这条伏笔会移到对应分组；移错随时切回来（收束记录保留不清）。"}
                    </p>
                  </div>
                </div>
              </div>

              {/* 收束记录：已收束态展开；h2 有结果时对活跃条目也展开（结果落收束记录区）。
                  软引导留痕，不硬拦保存与确认 */}
              {selected.status === "resolved" && (
                <div data-od-id="kv-hook-payoff">
                  <div className="hk-sec-label" style={{ marginTop: 16 }}>
                    收束记录
                    <span className="hk-sl-tag">
                      {selected.status === "resolved" ? "建议留痕" : "拟收束方案待采纳"}
                    </span>
                  </div>
                  <div className="hk-kv">
                    <div className="hk-kv-row">
                      <span className="hk-kv-k">收束章节</span>
                      <select
                        ref={outSelectRef}
                        className="input"
                        data-od-id="select-hook-out"
                        aria-label="收束章节"
                        value={selected.resolved_chapter_id ?? ""}
                        onChange={(e) => setField("resolved_chapter_id", e.target.value || null)}
                      >
                        <option value="">选收束章节（可后补）</option>
                        {chapterOptions(selected.resolved_chapter_id)}
                      </select>
                    </div>
                    <div className="hk-kv-row hk-span2">
                      <span className="hk-kv-k">怎么收的</span>
                      <textarea
                        ref={howInputRef}
                        className="textarea"
                        rows={2}
                        maxLength={PAYOFF_NOTE_MAX}
                        data-od-id="input-hook-how"
                        placeholder="一句留痕：读者在哪一刻对上了。例：通缉令笔迹与赵执事批过的名录对上——林拾当场没声张。"
                        value={selected.payoff_note}
                        onChange={(e) => setField("payoff_note", e.target.value)}
                      />
                    </div>
                  </div>
                  {/* h2 拟收束方案改走弹窗出卡（c-settings-ai-confirm-modal）：
                      已有收束记录 → 卡内确认键转「覆盖并收束」（警示级，不加二次弹窗） */}
                  {!selected.payoff_note.trim() && (
                    <p className="opt" style={{ marginTop: 8 }}>
                      这条已收束但没留痕——补一句「怎么收的」，埋坑体检会一直点名提醒。
                    </p>
                  )}
                </div>
              )}

              {selected.status === "abandoned" && (
                <p className="opt" style={{ marginTop: 12 }}>
                  废弃＝不再收束。移回「活跃」可重新埋。
                </p>
              )}

              <div className="hk-del-row">
                <button
                  type="button"
                  className="btn btn-secondary btn-sm"
                  data-od-id="btn-del-hook"
                  onClick={() => void doDelete()}
                >
                  <Ico d={P.trash} sw={1.7} size={13} /> 删除这条伏笔
                </button>
                <span className="hk-del-hint">删除后 8 秒内可点撤销——按原编号原样找回。</span>
              </div>
            </div>
          ) : items.length > 0 ? (
            /* 有伏笔但未选中：轻空态 */
            <div className="hk-empty slim" data-od-id="empty-hook-selection">
              <p className="se-t">在左侧选一条伏笔</p>
              <p className="se-s">或点「添加伏笔」新埋一条。</p>
            </div>
          ) : (
            /* 空态：主动作＋旁路（旁路＝「编辑区零 AI 按钮」唯一例外，随门控矩阵走） */
            <div className="hk-empty" data-od-id="empty-hooks">
              <Ico d={P.info} size={34} className="se-ico" />
              <p className="se-t">还没有伏笔</p>
              <p className="se-s">
                想到就记一条：埋了什么、打算哪章还。
                <br />
                写正文时回来埋一样算数；归档时 AI 也会帮你登记新埋的钩子。
              </p>
              <button type="button" className="btn btn-secondary" data-od-id="btn-empty-add" onClick={addHook}>
                <Ico d={P.plus} size={13} /> 添加伏笔
              </button>
              <p className="opt" style={{ marginTop: 10 }}>
                或者{" "}
                <button
                  type="button"
                  className="text-btn"
                  data-od-id="btn-empty-ai"
                  disabled={!onAskAssistant}
                  onClick={() => onAskAssistant?.(HOOKS_ASK_COMMANDS.draft)}
                >
                  让 AI 从简介＋主线起草几条候选
                </button>
                。
              </p>
            </div>
          )}
        </div>
      </div>

      {/* 回执：面板内自管（不经 SettingsView 回执通道），最近一条，8 秒自清 */}
      {receipt && (
        <div className="hk-receipt" data-od-id="receipt-hooks" role="status" aria-live="polite">
          <span>{receipt.text}</span>
          <button type="button" className="hk-receipt-undo" onClick={() => void doUndo()}>
            撤销
          </button>
        </div>
      )}

      {/* 面板脚（沿现役 panel-foot 词汇）：保存态一行；确认按钮不随迁（确认流随设定域退役）。
          AI 入口在右侧助手 dock chips（起草/埋坑体检/拟收束/查一致性） */}
      <div className="hk-foot">
        <span className="note">改动自动保存 · AI 入口在右侧助手（起草/拟收束/体检/查一致性）</span>
        <span className={`save-state ${saveState}`} data-testid="hooks-save-state">
          {saveStateLabel}
        </span>
      </div>

    </div>
  );
};

export default HooksLedgerPanel;
