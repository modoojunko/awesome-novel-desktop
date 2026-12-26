import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, errMessage } from "@/lib/api";
import {
  charactersApi,
  type CharacterCard,
  type CharacterRelation,
} from "@/lib/charactersApi";
import {
  clearBookMemoryGroup,
  deleteBookMemory,
  loadBookMemoryManagement,
  setBookMemoryDisabled,
  type BookMemoryItem,
  type BookMemoryManagement,
} from "@/lib/chatApi";
import { hooksApi, type HookEntry } from "@/lib/hooksApi";
import {
  kbApi,
  type BookScopeEntry,
  type BookScopeSyncPreview,
  type BookSyncDecision,
} from "@/lib/kbApi";
import { toast } from "@/lib/toast";
import {
  bookKnowledgeApi,
  type BookKnowledgeItem,
  type BookKnowledgeItemsData,
  type BookKnowledgeTimelineEvent,
} from "@/lib/bookKnowledgeApi";
import "./BookKnowledgeView.css";

type WorldRow = { key?: string; value?: string; origin?: string };
type WorldData = {
  no_power?: boolean;
  stage?: string;
  power?: string;
  cost?: string;
  history?: WorldRow[];
  factions?: Array<{ name?: string; note?: string }>;
  constraints?: WorldRow[];
  extra?: WorldRow[];
};
type Sel =
  | { kind: "overview" }
  | { kind: "characters"; role?: string }
  | { kind: "relations" }
  | { kind: "category"; key: string }
  | { kind: "knowledge"; concept?: string }
  | { kind: "memory" };
type Detail = { title: string; badge?: string; content: string; source?: string };
type RelationView = CharacterRelation & { owner_name: string; other_name: string };

const ROLE_ORDER = ["主角", "配角", "反派", "路人"];
const HOOK_TYPE_LABEL: Record<string, string> = { mystery: "悬念", threat: "威胁", promise: "承诺", clue: "线索", relationship: "关系", power: "力量", emotion: "情感", choice: "选择", desire: "欲望" };
const PRIORITY_LABEL: Record<number, string> = { 1: "高", 2: "中", 3: "低" };
const WORLD_CATS = ["世界舞台", "力量体系", "力量的代价", "势力", "世界铁律", "历史", "地理与风物", "世界细节"];
const REL_GROUPS = ["亲缘", "师承", "立场", "恩怨", "其它"];
const groupOfRel = (t: string) => {
  if (/亲|父|母|兄|弟|姐|妹|家/.test(t)) return "亲缘";
  if (/师|徒|门|学/.test(t)) return "师承";
  if (/立场|同僚|阵营|盟|敌|对/.test(t)) return "立场";
  if (/恩|怨|仇|债|人情/.test(t)) return "恩怨";
  return "其它";
};
const polarityOf = (r: CharacterRelation): "ally" | "enemy" | "neutral" => {
  if (/敌|仇|反|对/.test(r.rel_type + r.stance)) return "enemy";
  if (/盟|友|搭档|亲|师|照应|恩/.test(r.rel_type + r.stance)) return "ally";
  return "neutral";
};
const lines = (v?: string) => String(v ?? "").split(/\n+/).map((s) => s.trim()).filter(Boolean);
const chapterLabel = (c: { volume_no?: number; chapter_no?: number; chapter_title?: string }) => `${c.volume_no ? `第${c.volume_no}卷 · ` : ""}第${c.chapter_no ?? "?"}章${c.chapter_title ? ` ${c.chapter_title}` : ""}`;

export default function BookKnowledgeView({
  projectId,
  onOpenSettings,
}: {
  projectId: string;
  onOpenSettings?: (panel: string) => void;
}) {
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [characters, setCharacters] = useState<CharacterCard[]>([]);
  const [relations, setRelations] = useState<RelationView[]>([]);
  const [world, setWorld] = useState<WorldData>({});
  const [hooks, setHooks] = useState<HookEntry[]>([]);
  const [memory, setMemory] = useState<BookMemoryManagement | null>(null);
  const [entries, setEntries] = useState<BookScopeEntry[]>([]);
  const [bookItems, setBookItems] = useState<BookKnowledgeItemsData | null>(null);
  const [timeline, setTimeline] = useState<BookKnowledgeTimelineEvent[]>([]);
  const [syncPreview, setSyncPreview] = useState<BookScopeSyncPreview | null>(null);
  const [syncOpen, setSyncOpen] = useState(false);
  const [syncSels, setSyncSels] = useState<Record<string, string>>({});
  const [syncBusy, setSyncBusy] = useState(false);
  const [sel, setSel] = useState<Sel>({ kind: "overview" });
  const [detail, setDetail] = useState<Detail | null>(null);
  const [relView, setRelView] = useState<"graph" | "list">("graph");
  const [relType, setRelType] = useState("all");
  const [relPerson, setRelPerson] = useState("all");
  const [search, setSearch] = useState("");
  const [treeOpen, setTreeOpen] = useState(false);
  const [inactiveOpen, setInactiveOpen] = useState(false);
  const detailDrawerRef = useRef<HTMLElement | null>(null);
  const syncModalRef = useRef<HTMLElement | null>(null);
  const detailCloseRef = useRef<HTMLButtonElement | null>(null);
  const syncCloseRef = useRef<HTMLButtonElement | null>(null);

  const openSyncPreview = async () => {
    setSyncBusy(true);
    try {
      const preview = await kbApi.bookScopeSyncPreview(projectId);
      setSyncPreview(preview);
      setSyncSels({});
      setSyncOpen(true);
    } catch (e) {
      toast.error(errMessage(e, "来源变化读取失败"));
    } finally {
      setSyncBusy(false);
    }
  };

  const applySyncSelection = async () => {
    if (!syncPreview) return;
    const decisions: BookSyncDecision[] = [];
    for (const group of syncPreview.groups) {
      for (const item of group.items) {
        const action = syncSels[item.id];
        if (!action) continue;
        decisions.push({
          copy_id: item.copy_id || undefined,
          source_key: item.source_key || undefined,
          action,
          group: item.group,
        });
      }
    }
    if (!decisions.length) return;
    setSyncBusy(true);
    try {
      const result = await kbApi.bookScopeSyncApply(projectId, decisions);
      toast.success(result.message || "已应用所选来源变化");
      setSyncOpen(false);
      setSyncPreview(null);
      await load();
    } catch (e) {
      toast.error(errMessage(e, "同步未完成，旧副本保持不变"));
    } finally {
      setSyncBusy(false);
    }
  };

  const load = useCallback(async () => {
    if (!projectId) {
      setLoading(false);
      return;
    }
    setLoading(true);
    setError("");
    const errs: string[] = [];
    const [charRes, worldRes, hookRes, memRes, kbRes, itemsRes, timelineRes] = await Promise.allSettled([
      charactersApi.list(projectId),
      api.get(`/novels/${projectId}/settings/world`) as Promise<WorldData>,
      hooksApi.list(projectId),
      loadBookMemoryManagement(projectId),
      kbApi.bookScopeEntries(projectId),
      bookKnowledgeApi.items(projectId),
      bookKnowledgeApi.timeline(projectId),
    ]);
    let cards: CharacterCard[] = [];
    if (charRes.status === "fulfilled") {
      const list = charRes.value.items ?? [];
      const detailResults = await Promise.allSettled(
        list.map((c) => charactersApi.get(projectId, c.id)),
      );
      let failedDetails = 0;
      cards = detailResults.map((r, i) => {
        if (r.status === "fulfilled") return r.value;
        failedDetails += 1;
        return list[i] as CharacterCard;
      });
      if (failedDetails) errs.push(`${failedDetails} 个角色的关系读取失败，关系图可能不完整`);
      const byId = new Map(cards.map((c) => [c.id, c.name]));
      setCharacters(cards);
      setRelations(
        cards.flatMap((c) =>
          (c.relations ?? []).map((r) => ({
            ...r,
            owner_id: r.owner_id || c.id,
            owner_name: byId.get(r.owner_id || c.id) ?? c.name,
            other_name: r.other_name || byId.get(r.other_id) || "未知角色",
          })),
        ),
      );
    } else {
      errs.push(`角色读取失败：${errMessage(charRes.reason, "请稍后重试")}`);
    }
    if (worldRes.status === "fulfilled") setWorld(worldRes.value ?? {});
    else errs.push(`世界设定读取失败：${errMessage(worldRes.reason, "请稍后重试")}`);
    if (hookRes.status === "fulfilled") setHooks(hookRes.value.items ?? []);
    else errs.push(`伏笔读取失败：${errMessage(hookRes.reason, "请稍后重试")}`);
    if (memRes.status === "fulfilled") setMemory(memRes.value);
    else errs.push(`写作记忆读取失败：${errMessage(memRes.reason, "请稍后重试")}`);
    if (kbRes.status === "fulfilled") setEntries(kbRes.value.items ?? []);
    else errs.push(`写作知识读取失败：${errMessage(kbRes.reason, "请稍后重试")}`);
    if (itemsRes.status === "fulfilled") setBookItems(itemsRes.value);
    else errs.push(`物品读取失败：${errMessage(itemsRes.reason, "请稍后重试")}`);
    if (timelineRes.status === "fulfilled") setTimeline(timelineRes.value.events ?? []);
    else errs.push(`时间线读取失败：${errMessage(timelineRes.reason, "请稍后重试")}`);
    setError(errs.join("；"));
    setLoading(false);
  }, [projectId]);

  useEffect(() => {
    void load();
  }, [load]);
  useEffect(() => {
    const dialog = detail ? detailDrawerRef.current : syncOpen ? syncModalRef.current : null;
    if (!dialog) return;
    const previous = document.activeElement as HTMLElement | null;
    const getFocusable = () => Array.from(
      dialog.querySelectorAll<HTMLElement>('button:not([disabled]), input:not([disabled]), select:not([disabled]), [tabindex]:not([tabindex="-1"])'),
    );
    getFocusable()[0]?.focus();
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        if (detail) setDetail(null);
        else if (syncOpen && !syncBusy) setSyncOpen(false);
        return;
      }
      if (e.key !== "Tab") return;
      const items = getFocusable();
      if (!items.length) return;
      const first = items[0];
      const last = items[items.length - 1];
      if (e.shiftKey && document.activeElement === first) {
        e.preventDefault();
        last.focus();
      } else if (!e.shiftKey && document.activeElement === last) {
        e.preventDefault();
        first.focus();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("keydown", onKey);
      if (previous && previous.isConnected) previous.focus();
    };
  }, [detail, syncOpen, syncBusy]);

  const roleCounts = useMemo(() => {
    const out: Record<string, number> = {};
    for (const c of characters) out[c.role || "其它"] = (out[c.role || "其它"] ?? 0) + 1;
    return out;
  }, [characters]);

  const worldData = useMemo(() => {
    const extra = world.extra ?? [];
    const geo = extra.filter((e) => /地理|风物|地域|地点/.test(e.key ?? ""));
    const other = extra.filter((e) => !/地理|风物|地域|地点|物品|信物/.test(e.key ?? ""));
    const rows: Record<string, Array<{ title: string; summary: string; meta: string[] }>> = {
      世界舞台: lines(world.stage).map((v) => ({ title: "世界舞台", summary: v, meta: ["来源：世界设定"] })),
      力量体系: lines(world.power).map((v) => ({ title: "力量体系", summary: v, meta: ["来源：世界设定"] })),
      力量的代价: lines(world.cost).map((v) => ({ title: "力量的代价", summary: v, meta: ["来源：世界设定"] })),
      势力: (world.factions ?? []).map((f) => ({ title: f.name || "未命名势力", summary: f.note || "", meta: ["来源：世界设定 · 势力"] })),
      世界铁律: (world.constraints ?? []).map((r) => ({ title: r.key || "世界铁律", summary: r.value || "", meta: ["来源：世界设定 · 世界铁律"] })),
      历史: (world.history ?? []).map((r) => ({ title: r.key || "历史", summary: r.value || "", meta: ["来源：世界设定 · 历史"] })),
      地理与风物: geo.map((r) => ({ title: r.key || "地理与风物", summary: r.value || "", meta: ["来源：世界设定 · 地理与风物"] })),
      世界细节: other.map((r) => ({ title: r.key || "世界细节", summary: r.value || "", meta: ["来源：世界设定 · 世界细节"] })),
    };
    return { rows, extra, geo, other };
  }, [world]);

  const itemsData = useMemo(() => {
    type Row = { title: string; summary: string; meta: string[] };
    const fallbackManual = (world.extra ?? []).filter((e) => /物品|信物/.test(e.key ?? "")).flatMap((r) => lines(r.value).map((v, i) => ({ title: `${r.key || "物品"}${lines(r.value).length > 1 ? ` ${i + 1}` : ""}`, summary: v, meta: ["来源：世界设定"] })));
    if (!bookItems) return { 物品与信物: fallbackManual, 物品变化: [] as Row[] };
    const itemRows: Row[] = bookItems.items.map((item: BookKnowledgeItem) => ({
      title: item.name,
      summary: item.summary,
      meta: [
        `当前持有人：${item.status === "destroyed" ? "已损毁" : item.holder || "未记录"}`,
        `首次出现：${chapterLabel(item.first_chapter)}`,
        `变化 ${item.changes.length} 条`,
      ],
    }));
    const manualRows: Row[] = bookItems.manual_entries.map((e) => ({ title: e.key, summary: e.value, meta: ["来源：世界设定 · 物品与信物"] }));
    const changeRows: Row[] = bookItems.items.flatMap((item) => item.changes.map((change) => ({
      title: `${item.name} · ${change.change_type_label}`,
      summary: change.detail,
      meta: [`${chapterLabel(change)}${change.holder_name ? ` · 持有人：${change.holder_name}` : ""}`],
    })));
    return { 物品与信物: [...itemRows, ...manualRows], 物品变化: changeRows };
  }, [world, bookItems]);

  const hookRows = useMemo(
    () => hooks.map((h) => ({
      title: h.description || "未描述伏笔",
      summary: `状态：${h.status === "active" ? "活跃" : h.status === "resolved" ? "已收束" : "已废弃"} · 类型：${HOOK_TYPE_LABEL[h.type] || h.type} · 优先级：${PRIORITY_LABEL[h.priority] || h.priority}`,
      meta: ["来源：伏笔台账"],
    })),
    [hooks],
  );
  const card = (d: Detail) => (
    <button type="button" className="bkk-row" onClick={() => setDetail(d)}>
      <div className="bkk-row-main">
        <div className="bkk-row-title">{d.title}{d.badge ? <span className="bkk-badge">{d.badge}</span> : null}</div>
        <p className="bkk-summary">{d.content}</p>
        {d.source ? <div className="bkk-meta"><span>{d.source}</span></div> : null}
      </div>
    </button>
  );

  const treeBtn = (label: string, active: boolean, onClick: () => void, count?: number, child = false) => (
    <button key={label} type="button" className={`${child ? "bkk-tree-node" : "bkk-tree-parent"}${active ? " on" : ""}`} onClick={() => { onClick(); setTreeOpen(false); }}>
      {label}{typeof count === "number" ? <span className="count">{count}</span> : null}
    </button>
  );

  if (loading) return <div className="bkk-page"><div className="bkk-loading">正在读取本书知识…</div></div>;

  const knowledgeGroups = Array.from(new Set(entries.map((e) => e.concept || "其它")));
  const filteredRelations = relations.filter((r) => {
    const t = relType === "all" || groupOfRel(r.rel_type) === relType;
    const p = relPerson === "all" || r.owner_id === relPerson || r.other_id === relPerson;
    return t && p;
  });
  const graphPositions = (id: string) => {
    const idx = characters.findIndex((c) => c.id === id);
    if (idx < 0) return { x: 400, y: 405 };
    const angle = (Math.PI * 2 * Math.max(idx, 0)) / Math.max(characters.length, 1) - Math.PI / 2;
    return { x: 400 + Math.cos(angle) * 290, y: 220 + Math.sin(angle) * 150 };
  };

  const renderCategory = (key: string) => {
    const isItems = key === "物品与信物" || key === "物品变化";
    const rows = isItems ? itemsData[key as keyof typeof itemsData] : worldData.rows[key];
    const title = key;
    const crumb = isItems ? `本书知识 / 物品 / ${key}` : `本书知识 / 世界 / ${key}`;
    const sub = isItems
      ? key === "物品变化" ? "来自章档已采纳的物品变化，按卷章与排序展示；待确认变化不进入总览。" : "来自章档 accepted 变化的物品聚合，并附带世界设定里的手写「物品与信物」。"
      : "来自本书世界设定。";
    return (
      <>
        <div className="bkk-view-head">
          <div><p className="bkk-crumb">{crumb}</p><h2>{title}</h2><p className="bkk-view-sub">{sub}</p></div>
          <button className="bkk-btn" onClick={() => onOpenSettings?.("world")}>去世界设定编辑</button>
        </div>
        <div className="bkk-list">
          {rows?.length ? rows.map((r, i) => <div key={`${key}-${i}`}>{card({ title: r.title, badge: key, content: r.summary, source: r.meta?.join(" · ") })}</div>) : <div className="bkk-empty">这一分类还没有内容，可去世界设定补充。</div>}
        </div>
      </>
    );
  };

  const renderRelations = () => (
    <>
      <div className="bkk-view-head">
        <div><p className="bkk-crumb">本书知识 / 角色 / 角色关系</p><h2>角色关系</h2><p className="bkk-view-sub">有向关系：箭头从一方指向另一方，同一对角色可以有不同的双向视角。</p></div>
        <button className="bkk-btn" onClick={() => onOpenSettings?.("chars")}>去角色关系编辑</button>
      </div>
      <div className="bkk-toolbar">
        <div className="bkk-toggle">
          <button className={relView === "graph" ? "on" : ""} onClick={() => setRelView("graph")}>关系图</button>
          <button className={relView === "list" ? "on" : ""} onClick={() => setRelView("list")}>列表</button>
        </div>
        <select value={relType} onChange={(e) => setRelType(e.target.value)} aria-label="关系类型">
          <option value="all">全部类型</option>{REL_GROUPS.map((g) => <option key={g}>{g}</option>)}
        </select>
        <select value={relPerson} onChange={(e) => setRelPerson(e.target.value)} aria-label="角色">
          <option value="all">全部角色</option>{characters.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
        </select>
      </div>
      {relView === "graph" ? (
        <>
          <div className="bkk-legend"><span><i className="ally" />友好 / 支持</span><span><i className="enemy" />对立 / 紧张</span><span><i />中性 / 未定</span><span>点击角色或箭头查看详情</span></div>
          <div className="bkk-graph-wrap"><div className="bkk-graph">
            <svg viewBox="0 0 800 440" aria-label="角色关系图">
              <defs>
                <marker id="bkk-arrow-neutral" markerWidth="8" markerHeight="8" refX="6.5" refY="4" orient="auto"><path d="M0,0 L8,4 L0,8 z" fill="var(--muted)" /></marker>
                <marker id="bkk-arrow-ally" markerWidth="8" markerHeight="8" refX="6.5" refY="4" orient="auto"><path d="M0,0 L8,4 L0,8 z" fill="var(--ok)" /></marker>
                <marker id="bkk-arrow-enemy" markerWidth="8" markerHeight="8" refX="6.5" refY="4" orient="auto"><path d="M0,0 L8,4 L0,8 z" fill="var(--err)" /></marker>
              </defs>
              {filteredRelations.map((r) => {
                const a = graphPositions(r.owner_id); const b = graphPositions(r.other_id);
                const dx = b.x - a.x, dy = b.y - a.y; const len = Math.hypot(dx, dy) || 1;
                const ux = dx / len, uy = dy / len; const hasRev = filteredRelations.some((x) => x.owner_id === r.other_id && x.other_id === r.owner_id);
                const off = hasRev ? 11 : 0; const px = -uy, py = ux;
                const sx = a.x + ux * 58 + px * off, sy = a.y + uy * 28 + py * off;
                const ex = b.x - ux * 62 + px * off, ey = b.y - uy * 30 + py * off;
                const cls = `bkk-edge ${polarityOf(r)}`;
                const open = () => setDetail({ title: `${r.owner_name} → ${r.other_name}`, badge: r.rel_type, content: `关系类型：${groupOfRel(r.rel_type)} · ${r.rel_type}\n立场：${r.stance}\n说明：${r.note}`, source: `来源：${r.ch_ref || "角色关系"}` });
                return <g key={r.id} role="button" tabIndex={0} aria-label={`${r.owner_name} → ${r.other_name}，${r.rel_type}`} onClick={open} onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); open(); } }}>
                  <line className={cls} x1={sx} y1={sy} x2={ex} y2={ey} markerEnd={`url(#bkk-arrow-${polarityOf(r)})`} />
                  <text className="bkk-edge-label" x={(sx + ex) / 2} y={(sy + ey) / 2 - 7} textAnchor="middle">{r.rel_type}</text>
                </g>;
              })}
            </svg>
            {characters.map((c) => { const p = graphPositions(c.id); const dim = filteredRelations.length > 0 && !filteredRelations.some((r) => r.owner_id === c.id || r.other_id === c.id); return <button key={c.id} className="bkk-node" style={{ left: `${(p.x / 800) * 100}%`, top: `${(p.y / 440) * 100}%`, opacity: dim ? .35 : 1 }} onClick={() => setDetail({ title: c.name, badge: c.role, content: c.persona || "暂无角色人设", source: `角色卡 · 首次出现：${c.first_chapter ? `第 ${c.first_chapter} 章` : "未知"}` })}><b>{c.name}</b><span>{c.role}</span></button>; })}
          </div></div>
        </>
      ) : (
        <>
          {REL_GROUPS.map((g) => {
            const rows = filteredRelations.filter((r) => groupOfRel(r.rel_type) === g);
            if (!rows.length) return null;
            return <section key={g} className="bkk-rel-group"><div className="bkk-rel-group-head">{g}<span>{rows.length} 条</span></div>{rows.map((r) => <button key={r.id} className="bkk-rel-item" onClick={() => setDetail({ title: `${r.owner_name} → ${r.other_name}`, badge: r.rel_type, content: `立场：${r.stance}\n说明：${r.note}`, source: `来源：${r.ch_ref || "角色关系"} · ${groupOfRel(r.rel_type)}` })}><div className="bkk-rel-arrow">{r.owner_name} → {r.other_name}<span>{r.rel_type} · {polarityOf(r) === "ally" ? "友好/支持" : polarityOf(r) === "enemy" ? "对立/紧张" : "中性/未定"}</span></div><div className="bkk-rel-info"><p className="bkk-summary">{r.stance} · {r.note}</p><div className="bkk-meta"><span>来源：{r.ch_ref || "角色关系"}</span></div></div></button>)}</section>;
          })}
          {!filteredRelations.length ? <div className="bkk-empty">没有符合筛选条件的关系。</div> : null}
        </>
      )}
    </>
  );

  const renderMemory = () => {
    const groups = memory?.groups ?? [];
    const forBody = groups.find((g) => g.key === "for_body");
    const forChat = groups.find((g) => g.key === "for_chat");
    const notes = forChat?.subgroups?.find((s) => s.key === "notes");
    const decisions = forChat?.subgroups?.find((s) => s.key === "decisions");
    const act = async (fn: () => Promise<unknown>, ok: string) => { try { await fn(); toast.success(ok); await load(); } catch (e) { toast.error(errMessage(e, "操作失败")); } };
    const list = (items: BookMemoryItem[] | undefined, onDelete: (it: BookMemoryItem) => void) => (
      <div>{items?.length ? items.map((it) => {
        const canEnable = it.actions.includes("enable");
        const canDisable = it.actions.includes("disable");
        return <div key={it.id} className="bkk-memory-item"><div className="body"><p>{it.content}</p><div className="source">{it.kind === "decision" ? "项目决定" : it.kind === "writing_rule" ? "写作规矩" : "笔记"} · {it.status_label} · {it.source?.kind === "interaction" ? "确认交互" : it.source?.kind === "user_message" ? "作者消息" : "来源记录"}</div></div><div className="actions">{canEnable || canDisable ? <button className="bkk-btn small" onClick={() => void act(() => setBookMemoryDisabled(projectId, it.id, canDisable), canEnable ? "已恢复" : "已停用")}>{canEnable ? "启用" : "停用"}</button> : null}<button className="bkk-btn small danger" onClick={() => { if (window.confirm("删除这条记忆？")) onDelete(it); }}>删除</button></div></div>;
      }) : <div className="bkk-empty">暂无条目</div>}</div>
    );
    return (
      <>
        <div className="bkk-view-head"><div><p className="bkk-crumb">本书知识 / 写作记忆</p><h2>写作记忆</h2><p className="bkk-view-sub">只影响后续生成；停用或清空不会改写书稿、知识副本或历史确认卡。</p></div></div>
        <div className="bkk-notice">作家画像在「控制中心 · 作家画像」管理，不在本书知识里重复管理。</div>
        <section className="bkk-memory-section"><div className="bkk-memory-head"><h3>用于正文</h3><span className="hint">{forBody?.count ?? 0} 条</span><div className="right"><button className="bkk-btn small danger" onClick={() => { if (window.confirm("清空本书用于正文的写作规矩？")) void act(() => clearBookMemoryGroup(projectId, "clear_writing_rules"), "已清空写作规矩"); }}>清空写作规矩</button></div></div>{list(forBody?.items, (it) => void act(() => deleteBookMemory(projectId, it.id), "已删除"))}</section>
        <section className="bkk-memory-section"><div className="bkk-memory-head"><h3>只用于对话</h3><span className="hint">笔记与项目决定 · {forChat?.count ?? 0} 条</span></div><div className="bkk-memory-head"><h3 style={{ fontSize: 14 }}>笔记</h3><span className="hint">{notes?.count ?? 0} 条</span><div className="right"><button className="bkk-btn small danger" onClick={() => { if (window.confirm("清空本书对话笔记？")) void act(() => clearBookMemoryGroup(projectId, "clear_notes"), "已清空笔记"); }}>清空笔记</button></div></div>{list(notes?.items, (it) => void act(() => deleteBookMemory(projectId, it.id), "已删除"))}<div className="bkk-memory-head"><h3 style={{ fontSize: 14 }}>项目决定</h3><span className="hint">{decisions?.count ?? 0} 条 · 只逐条停用/删除</span></div>{list(decisions?.items, (it) => void act(() => deleteBookMemory(projectId, it.id), "已删除"))}</section>
        <section className="bkk-memory-section"><div className="bkk-memory-head"><button className="bkk-btn small" aria-expanded={inactiveOpen} onClick={() => setInactiveOpen((v) => !v)}>{inactiveOpen ? "收起" : "展开"}</button><h3>已停用 / 已清除</h3><span className="hint">{memory?.inactive?.count ?? 0} 条（不再注入）</span></div>{inactiveOpen ? list(memory?.inactive?.items, (it) => void act(() => deleteBookMemory(projectId, it.id), "已删除")) : null}</section>
      </>
    );
  };

  const handleTreeCharacters = (role?: string) => { setSel({ kind: "characters", role }); };
  const active = (kind: string, key?: string, role?: string) => sel.kind === kind && (key === undefined || (sel as any).key === key) && (role === undefined || (sel as any).role === role);
  const characterView = (role?: string) => {
    const rows = characters.filter((c) => !role || c.role === role);
    return (<><div className="bkk-view-head"><div><p className="bkk-crumb">{role ? `本书知识 / 角色 / ${role}` : "本书知识 / 角色"}</p><h2>{role || "角色"}</h2><p className="bkk-view-sub">来自角色卡；关系另见「角色关系」。</p></div><button className="bkk-btn" onClick={() => onOpenSettings?.("chars")}>去角色设定编辑</button></div><div className="bkk-list">{rows.length ? rows.map((c) => <div key={c.id}>{card({ title: c.name, badge: c.role, content: c.persona || "暂无一句话人设", source: `角色卡 · 首次出现：${c.first_chapter ? `第 ${c.first_chapter} 章` : "未知"}` })}</div>) : <div className="bkk-empty">这个角色分类还没有角色卡。</div>}</div></>) };

  const q = search.trim().toLowerCase();
  const searchRows: Detail[] = [];
  if (q) {
    const hit = (s: string) => s.toLowerCase().includes(q);
    for (const c of characters) if (hit(c.name) || hit(c.persona) || hit(c.role)) searchRows.push({ title: c.name, badge: c.role, content: c.persona || "暂无角色人设", source: "本书知识 / 角色" });
    for (const r of relations) if (hit(r.owner_name) || hit(r.other_name) || hit(r.rel_type) || hit(r.stance) || hit(r.note)) searchRows.push({ title: `${r.owner_name} → ${r.other_name}`, badge: r.rel_type, content: `${r.stance} · ${r.note}`, source: `本书知识 / 角色 / 角色关系 · ${groupOfRel(r.rel_type)}` });
    for (const [k, rows] of Object.entries(worldData.rows)) for (const r of rows) if (hit(k) || hit(r.title) || hit(r.summary)) searchRows.push({ title: r.title, badge: k, content: r.summary, source: `本书知识 / 世界 / ${k}` });
    for (const [k, rows] of Object.entries(itemsData)) for (const r of rows) if (hit(k) || hit(r.title) || hit(r.summary)) searchRows.push({ title: r.title, badge: k, content: r.summary, source: `本书知识 / 物品 / ${k}` });
    for (const h of hookRows) if (hit(h.title) || hit(h.summary)) searchRows.push({ title: h.title, badge: "伏笔", content: h.summary, source: "本书知识 / 剧情 / 伏笔" });
    for (const e of entries) if (hit(e.title) || hit(e.definition) || hit(e.instruction) || hit(e.concept)) searchRows.push({ title: e.title || "未命名知识", badge: e.concept || "知识", content: e.definition || e.instruction || "暂无摘要", source: `本书知识 / 写作知识 / ${e.concept || "其它"}` });
    for (const e of timeline) if (hit(e.title) || hit(e.detail) || hit(e.kind_label)) searchRows.push({ title: e.title, badge: e.kind_label, content: e.detail, source: `本书知识 / 剧情 / 时间线 · ${chapterLabel(e)}` });
    for (const it of [...(memory?.groups ?? []).flatMap((g) => [...(g.items ?? []), ...(g.subgroups ?? []).flatMap((s) => s.items ?? [])]), ...(memory?.inactive?.items ?? [])]) if (hit(it.content)) searchRows.push({ title: it.content, badge: it.kind === "writing_rule" ? "写作规矩" : it.kind === "decision" ? "项目决定" : "笔记", content: it.content, source: "本书知识 / 写作记忆" });
  }
  return (
    <div className="bkk-page">
      <div className="bkk-head"><div><p className="bkk-eyebrow">书工作台 / 本书知识</p><h1>本书知识</h1><p className="sub">把这本书里已有的角色、世界、物品、剧情和写作资料放在一棵树里查看。</p></div><div className="bkk-head-actions"><button className="bkk-btn bkk-tree-toggle" aria-expanded={treeOpen} onClick={() => setTreeOpen((v) => !v)}>{treeOpen ? "收起目录" : "目录"}</button><button className="bkk-btn" onClick={() => window.open(`${window.location.origin}${window.location.pathname}#/tools/kb`, "_blank", "noopener,noreferrer")}>打开账号知识库</button> <button className="bkk-btn" onClick={() => void load()}>刷新</button></div></div>
      {error ? <div className="bkk-error" role="alert">{error} <button className="bkk-btn small" onClick={() => void load()}>重试</button></div> : null}
      <div className="bkk-layout">
        <aside className={`bkk-tree${treeOpen ? " open" : ""}`} aria-label="本书知识目录"><div className="bkk-tree-head"><b>目录</b><span>{characters.length + relations.length + entries.length + hooks.length + Object.values(worldData.rows).reduce((n, a) => n + a.length, 0) + (memory?.counts ? Object.values(memory.counts).reduce((a, b) => a + b, 0) : 0)}</span></div>
          <label className="bkk-tree-search"><input value={search} onChange={(e) => setSearch(e.target.value)} placeholder="搜索本书知识" aria-label="搜索本书知识" /></label>
          {treeBtn("总览", sel.kind === "overview", () => setSel({ kind: "overview" }))}
          <div className="bkk-tree-group">{treeBtn("角色", sel.kind === "characters" || sel.kind === "relations", () => handleTreeCharacters(), characters.length)}
            <div className="bkk-tree-children">{ROLE_ORDER.map((r) => treeBtn(r, active("characters", undefined, r), () => handleTreeCharacters(r), roleCounts[r] ?? 0, true))}{treeBtn("角色关系", sel.kind === "relations", () => setSel({ kind: "relations" }), relations.length, true)}</div></div>
          <div className="bkk-tree-group">{treeBtn("世界", sel.kind === "category" && WORLD_CATS.includes((sel as any).key), () => setSel({ kind: "category", key: "世界舞台" }))}
            <div className="bkk-tree-children">{WORLD_CATS.map((k) => treeBtn(k, active("category", k), () => setSel({ kind: "category", key: k }), worldData.rows[k]?.length ?? 0, true))}</div></div>
          <div className="bkk-tree-group">{treeBtn("物品", sel.kind === "category" && ["物品与信物", "物品变化"].includes((sel as any).key), () => setSel({ kind: "category", key: "物品与信物" }), itemsData.物品与信物.length + itemsData.物品变化.length)}
            <div className="bkk-tree-children">{["物品与信物", "物品变化"].map((k) => treeBtn(k, active("category", k), () => setSel({ kind: "category", key: k }), (itemsData as any)[k]?.length ?? 0, true))}</div></div>
          <div className="bkk-tree-group">{treeBtn("剧情", sel.kind === "category" && ["伏笔", "时间线"].includes((sel as any).key), () => setSel({ kind: "category", key: "伏笔" }), hooks.length + timeline.length)}
            <div className="bkk-tree-children">{treeBtn("伏笔", active("category", "伏笔"), () => setSel({ kind: "category", key: "伏笔" }), hooks.length, true)}{treeBtn("时间线", active("category", "时间线"), () => setSel({ kind: "category", key: "时间线" }), timeline.length, true)}</div></div>
          <div className="bkk-tree-group">{treeBtn("写作知识", sel.kind === "knowledge" && !sel.concept, () => setSel({ kind: "knowledge" }), entries.length)}
            <div className="bkk-tree-children">{knowledgeGroups.map((g) => treeBtn(g, sel.kind === "knowledge" && sel.concept === g, () => setSel({ kind: "knowledge", concept: g }), entries.filter((e) => (e.concept || "其它") === g).length, true))}</div></div>
          <div className="bkk-tree-group">{treeBtn("写作记忆", sel.kind === "memory", () => setSel({ kind: "memory" }), (memory?.inactive?.count ?? 0) + (memory?.counts?.for_body ?? 0) + (memory?.counts?.notes ?? 0) + (memory?.counts?.decisions ?? 0))}</div>
        </aside>
        <section className="bkk-content">
          {search.trim() ? (<><div className="bkk-view-head"><div><p className="bkk-crumb">本书知识</p><h2>搜索：{search.trim()}</h2><p className="bkk-view-sub">共 {searchRows.length} 条结果</p></div></div><div className="bkk-list">{searchRows.length ? searchRows.map((r, i) => <div key={i}>{card(r)}</div>) : <div className="bkk-empty">没有找到相关内容。</div>}</div></>) : (<>
          {sel.kind === "overview" ? <><div className="bkk-view-head"><div><p className="bkk-crumb">本书知识</p><h2>总览</h2><p className="bkk-view-sub">只读总览；编辑仍去原页面完成。</p></div></div><div className="bkk-overview-grid">{[{ l: "角色", n: characters.length, d: `主角 ${roleCounts["主角"] ?? 0} · 关系 ${relations.length}`, f: () => setSel({ kind: "characters" }) }, { l: "世界", n: Object.values(worldData.rows).reduce((n, a) => n + a.length, 0), d: "世界舞台 · 势力 · 地理与风物", f: () => setSel({ kind: "category", key: "世界舞台" }) }, { l: "物品", n: itemsData.物品与信物.length, d: "物品与信物 · 物品变化", f: () => setSel({ kind: "category", key: "物品与信物" }) }, { l: "剧情", n: hooks.length + timeline.length, d: "伏笔 · 时间线", f: () => setSel({ kind: "category", key: "伏笔" }) }, { l: "写作知识", n: entries.length, d: "本书知识副本", f: () => setSel({ kind: "knowledge" }) }, { l: "写作记忆", n: (memory?.counts?.for_body ?? 0) + (memory?.counts?.notes ?? 0) + (memory?.counts?.decisions ?? 0) + (memory?.inactive?.count ?? 0), d: `用于正文 ${memory?.counts?.for_body ?? 0} · 只用于对话 ${(memory?.counts?.notes ?? 0) + (memory?.counts?.decisions ?? 0)}`, f: () => setSel({ kind: "memory" }) }].map((c) => <button key={c.l} className="bkk-overview-card" onClick={c.f}><span className="bkk-ov-label">{c.l}</span><b className="bkk-ov-num">{c.n}</b><span className="bkk-ov-note">{c.d}</span></button>)}</div><div className="bkk-notice" style={{ marginTop: 14 }}>怎么查看：左侧选择分类，右侧看条目；点击条目打开详情。</div></> : null}
          {sel.kind === "characters" ? characterView(sel.role) : null}
          {sel.kind === "relations" ? renderRelations() : null}
          {sel.kind === "category" ? (["伏笔", "时间线"].includes(sel.key) ? <><div className="bkk-view-head"><div><p className="bkk-crumb">本书知识 / 剧情 / {sel.key}</p><h2>{sel.key}</h2><p className="bkk-view-sub">{sel.key === "伏笔" ? "来自伏笔台账。" : "来自章档已采纳变化与伏笔引入/收束，按卷章顺序排列；待确认变化不进入时间线。"}</p></div></div><div className="bkk-list">{sel.key === "伏笔" ? (hookRows.length ? hookRows.map((r, i) => <div key={i}>{card({ title: r.title, badge: "伏笔", content: r.summary, source: r.meta.join(" · ") })}</div>) : <div className="bkk-empty">暂无可展示的伏笔条目。</div>) : (timeline.length ? timeline.map((e) => <div key={e.id}>{card({ title: e.title, badge: e.kind_label, content: `${e.detail}${e.evidence ? `\n证据：${e.evidence}` : ""}`, source: `${chapterLabel(e)} · ${e.source}` })}</div>) : <div className="bkk-empty">暂无可展示的时间线事件。</div>)}</div></> : renderCategory(sel.key)) : null}
          {sel.kind === "knowledge" ? (() => { const shown = entries.filter((e) => !sel.concept || (e.concept || "其它") === sel.concept); return <><div className="bkk-view-head"><div><p className="bkk-crumb">本书知识 / 写作知识{sel.concept ? ` / ${sel.concept}` : ""}</p><h2>{sel.concept ? `写作知识 · ${sel.concept}` : "写作知识"}</h2><p className="bkk-view-sub">共 {entries.length} 条 · 本地修改 {entries.filter((e) => e.local_modified).length} 条 · 书级知识副本，账号知识库与官方基线不会自动改写本书。</p></div><button className="bkk-btn" disabled={syncBusy} onClick={() => void openSyncPreview()}>查看来源变化</button></div><div className="bkk-notice"><b>这里只管理这本书的知识副本。</b> 账号知识库在「写作工具 · 知识库」；两边不会自动互相覆盖。</div><div className="bkk-list">{shown.length ? shown.map((e) => <div key={e.id}>{card({ title: e.title || "未命名知识", badge: e.concept || "知识", content: e.definition || e.instruction || "暂无摘要", source: `来源：${e.source_layer === "baseline" ? "官方基线" : "账号知识库"} · 版本 v${e.source_version || 0}${e.local_modified ? " · 本地修改" : ""}${e.source_state !== "available" ? " · 来源当前不可见" : ""}` })}</div>) : <div className="bkk-empty">这一分类还没有知识副本。</div>}</div></>; })() : null}
          {sel.kind === "memory" ? renderMemory() : null}
          </>)}
        </section>
      </div>
      {detail ? <><div className="bkk-drawer-scrim" onClick={() => setDetail(null)} /><aside ref={detailDrawerRef} className="bkk-drawer" role="dialog" aria-modal="true" aria-label={detail.title}><div className="bkk-drawer-head"><div><h3>{detail.title}</h3>{detail.badge ? <span className="bkk-badge">{detail.badge}</span> : null}</div><button ref={detailCloseRef} className="close" onClick={() => setDetail(null)}>✕</button></div><div className="bkk-drawer-body"><h4>内容</h4><p>{detail.content}</p>{detail.source ? <><h4>来源</h4><p>{detail.source}</p></> : null}<h4>查看与编辑</h4><p>本书知识只做总览；需要修改时请使用对应的原页面。</p></div></aside></> : null}
      {syncOpen && syncPreview ? <><div className="bkk-drawer-scrim" onClick={() => !syncBusy && setSyncOpen(false)} /><section ref={syncModalRef} className="bkk-modal" role="dialog" aria-modal="true" aria-label="来源变化"><div className="bkk-drawer-head"><div><h3>来源变化</h3><p className="bkk-view-sub">只影响《{projectId ? "当前书" : "本书"}》的知识副本。默认不勾选；确认「应用所选」前，书内副本保持不变。</p></div><button ref={syncCloseRef} className="close" onClick={() => !syncBusy && setSyncOpen(false)}>✕</button></div><div className="bkk-modal-body">{syncPreview.groups.map((group) => <div key={group.key} className="bkk-rel-group"><div className="bkk-rel-group-head">{group.label}<span>{group.count} 条</span></div>{group.items.map((item) => { const conflict = item.group === "conflict"; const actionLabels: Record<string, string> = { add: "加入本书", update: "更新副本", hide: "隐藏", restore: "恢复", mark_removed: "标记来源不再提供", keep_local: "保留本地", adopt_source: "采用来源", save_as_new: "另存新来源" }; return <div key={item.id} className="bkk-sync-item">{conflict ? <div><b>{item.title || "未命名条目"}</b><div className="bkk-meta"><span>本地已修改 · {item.source_version ? `来源 v${item.source_version}` : "来源变化需选择"}</span></div><div className="bkk-meta">{item.actions.map((a) => <label key={a}><input type="radio" name={`sync-${item.id}`} checked={syncSels[item.id] === a} onChange={() => setSyncSels((s) => ({ ...s, [item.id]: a }))} /> {actionLabels[a] || a}</label>)}</div></div> : <label className="bkk-sync-check"><input type="checkbox" checked={syncSels[item.id] === item.actions[0]} onChange={(e) => setSyncSels((s) => { const next = { ...s }; if (e.target.checked && item.actions[0]) next[item.id] = item.actions[0]; else delete next[item.id]; return next; })} /><span><b>{item.title || "未命名条目"}</b><small>{item.group === "source_removed" ? "来源不再提供（保留本地副本）" : item.group === "hidden" ? "来源当前不可见" : item.group === "added" ? "来源中新增、尚未复制进本书" : "来源有新版本"}</small></span></label>}</div>; })}</div>)}</div><div className="bkk-modal-foot"><span>已选 {Object.keys(syncSels).length} 条</span><button className="bkk-btn" disabled={syncBusy} onClick={() => setSyncOpen(false)}>取消</button><button className="bkk-btn primary" disabled={syncBusy || !Object.keys(syncSels).length} onClick={() => void applySyncSelection()}>应用所选</button></div></section></> : null}
    </div>
  );
}
