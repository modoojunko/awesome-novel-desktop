import { migratableCandidates, recommendedCandidate, useLegacyDb } from '@/hooks/useLegacyDb';
import CarryDialog from '@/components/CarryDialog';
import { enqueueDialog, finishDialog } from '@/lib/dialogQueue';
import { ackCarryReceipt, snoozeCarry, useCarryStore } from '@/lib/carryStore';
import {
  claimPackProbe,
  openPackModal,
  readPackDismissal,
  releasePackProbe,
  setLastProbe,
} from "@/lib/packProbe";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { queryKeys } from "@/lib/queryKeys";
import { Link, useNavigate } from "react-router-dom";
import { api } from "@/lib/api";
import ImageThumb from "@/components/image/ImageThumb";
import ImageWorkshopModal, { type ImageUndoState } from "@/components/image/ImageWorkshopModal";
import type { ImageRef } from "@/lib/imageApi";
import { toast } from "@/lib/toast";
import AuthGuard from "@/components/auth/AuthGuard";
import DeleteConfirmModal from "@/components/novel/DeleteConfirmModal";
import CreateProjectModal from "@/components/novel/CreateProjectModal";
import ImportNovelModal from "@/components/novel/ImportNovelModal";
import RenameModal from "@/components/novel/RenameModal";
import FinishModal, { type FinishTarget } from "@/components/novel/FinishModal";
import { Ico, P, genreIconPath } from "@/components/icons";
import { IMAGE_STYLES } from "@/components/image/ImageWorkshopModal";
import { PORTAL_URL } from "@/lib/portal";
import { supportUrl } from "@/lib/support";
import { useTier } from "@/hooks/useTier";
import { STAGE_LABEL, stageFromChapters, type NovelStage } from "@/lib/novelStage";
import { GENRE_PENDING_LABEL } from "@/lib/genreVocab";
import { parseServerTime } from "@/lib/serverTime";
import {
  SHELF_PAGE_SIZE,
  defaultFilters,
  slicePage,
  visibleBooks,
  type ShelfFilters,
  type ShelfSortKey,
} from "@/lib/shelfSort";

interface Novel {
  id: string;
  name: string;
  slug: string;
  current_phase: string;
  total_volumes: number;
  total_chapters: number;
  /** 已归档章节数（list 接口以章表聚合覆盖下发，见 novels/router.py）——卡片阶段判据 */
  total_archives?: number;
  /** 作者章总数/已归档数（导入章不进完本分母；老接口缺省回落 total_*） */
  authored_total?: number;
  authored_archived?: number;
  updated_at: string;
  /** 创建时间（排序键「创建时间」；老接口缺省时排序容错归 0，见 lib/shelfSort） */
  created_at?: string;
  /** 完结时间戳（works-finish-flow）：非空＝已完结；null/缺省＝按章派生 */
  finished_at?: string | null;
  /** 卡片富化字段（list 接口附加；缺失时优雅降级） */
  word_count?: number;
  synopsis?: string;
  genre?: string | null;
  /** 当前封面（GET /novels 内联下发；null/缺省＝无封面） */
  cover?: ImageRef | null;
}

// 阶段标签 + 派生规则单源在 @/lib/novelStage（与「打开书的默认落点」同一模型）：
// 无章=设定、全归档未完结=待完本、完结=已完结、其余=写作（c-works-finish-flow 四态）。
// ready 徽标用旗形（原型 STAGE_ICON.ready）：待完本＝就差完本这个动作的可行动召唤。
const STAGE_DOT = {
  writing: '<circle cx="12" cy="12" r="4" fill="currentColor" stroke="none"/>',
  setting: '<circle cx="12" cy="12" r="4" fill="currentColor" stroke="none"/>',
  ready: '<path d="M6 4v16M6 5h11l-2 3 2 3H6"/>',
  done: '<path d="M5 13l4 4L19 7"/>',
} as const;

/** 相对时间（与原型文案口径：刚刚/N 分钟前/N 小时前/昨天/N 天前/超过一周落日期）。
    时间解析走 parseServerTime：后端下发无时区 ISO 串，按本地解析会偏 8 小时（存量 bug）。 */
function relTime(iso: string): string {
  const t = parseServerTime(iso);
  const ms = Date.now() - t.getTime();
  const min = Math.floor(ms / 60000);
  if (min < 1) return "刚刚";
  if (min < 60) return `${min} 分钟前`;
  const h = Math.floor(min / 60);
  if (h < 24) return `${h} 小时前`;
  if (h < 48) return "昨天";
  const d = Math.floor(h / 24);
  if (d < 8) return `${d} 天前`;
  return t.toLocaleDateString("zh-CN");
}

const fmt = (n: number) => n.toLocaleString("zh-CN");

/** 卡片阶段派生（四态单源）：列表聚合章数 + finished_at（works-finish-flow）。 */
function stageOf(p: Novel) {
  return stageFromChapters(
    p.total_chapters || 0,
    p.authored_total ?? (p.total_chapters || 0),
    p.authored_archived ?? (p.total_archives || 0),
    p.finished_at ?? null,
  );
}

const FILTER_CHIPS: { key: "all" | NovelStage; label: string }[] = [
  { key: "all", label: "全部" },
  { key: "setting", label: STAGE_LABEL.setting },
  { key: "writing", label: STAGE_LABEL.writing },
  { key: "ready", label: STAGE_LABEL.ready },
  { key: "done", label: STAGE_LABEL.done },
];

const SORT_OPTIONS: { key: ShelfSortKey; label: string }[] = [
  { key: "recency", label: "最近更新" },
  { key: "created", label: "创建时间" },
  { key: "words", label: "字数" },
  { key: "title", label: "书名" },
];

export function novelDeleteDescription(hasCover: boolean): string {
  return `此操作不可撤销。所有卷、章节和设定将被永久删除${hasCover ? "；当前封面也会一并删除" : ""}；该书的助手对话、书级记忆与决策也会一并删除，无法恢复。`;
}

export default function NovelListPage() {
  return (
    <AuthGuard>
      <NovelList />
    </AuthGuard>
  );
}

function NovelList() {
  // 书架列表迁查询缓存（c-query-cache-layer 试点）：写操作经 setQueryData/invalidate，
  // 事件广播保留双轨（试点期）
  const queryClient = useQueryClient();
  const {
    data: novelsData,
    isFetching: loading,
    error: queryError,
    refetch: fetchNovels,
  } = useQuery<Novel[]>({
    queryKey: queryKeys.novels,
    queryFn: async () => api.get("/novels"),
  });
  const novels = novelsData ?? [];
  const loadError = queryError != null;
  const setNovels = (updater: (prev: Novel[]) => Novel[]) =>
    queryClient.setQueryData<Novel[]>(
      queryKeys.novels,
      /* v8 ignore start -- 防御分支：setNovels 只被卡片/弹窗处理器触达，
         而它们都要求书架数据已加载（查询缓存条目必在），prev 不会为 undefined */
      (prev) => updater(prev ?? []),
      /* v8 ignore stop */
    );
  // 认证/配置快照（c-carry-confirm-settle）：升查询缓存——迁移确认后失效重查，
  // Key 随迁到位则「还没配置 API Key」提示当场消失，不再沿用迁移前的一次性检查
  const { data: authCfg } = useQuery<{ has_api_key?: boolean; portal_url?: string }>({
    queryKey: queryKeys.authConfig,
    queryFn: async () => api.get("/auth/config"),
  });
  const showKeyHint = !!authCfg && !authCfg.has_api_key;
  const portalUrl = authCfg?.portal_url ?? '';
  const [showCreate, setShowCreate] = useState(false);
  const [showImport, setShowImport] = useState(false);
  const [deleteTarget, setDeleteTarget] = useState<Novel | null>(null);
  const [renameTarget, setRenameTarget] = useState<Novel | null>(null);
  const [menuFor, setMenuFor] = useState<string | null>(null);
  const [finishTarget, setFinishTarget] = useState<Novel | null>(null);
  const [coverTarget, setCoverTarget] = useState<Novel | null>(null);
  /** 封面采用后的 8s 撤销状态：跨「关弹窗→重开」存续（书架层保存） */
  const [coverUndo, setCoverUndo] = useState<ImageUndoState | null>(null);
  /** 检索与组织状态（c-works-toolbar）：单对象，任何变更原子重置分页（原型口径） */
  const [filters, setFilters] = useState<ShelfFilters>(defaultFilters);
  const [entDegraded, setEntDegraded] = useState(false);
  const [entDetail, setEntDetail] = useState('');
  const [supportLink, setSupportLink] = useState('');
  const navigate = useNavigate();
  // db-generation：旧库检测（免登端点；空书架开口行→AcctMenu 弹窗）
  // c-carry-candidates-perf：书架挂载走 auto——快照无待办时会话内不再重复拉
  const legacyDb = useLegacyDb({ refresh: 'auto' });
  // c-lossless-upgrade：带回四步卡 + 常驻行（数据层＝carryStore 单例，useLegacyDb 是薄壳）
  const { job } = useCarryStore();
  // 推荐位单源（后端 recommended）；更早候选＝其余未带回的可搬运份
  const carryRec = recommendedCandidate(legacyDb.status);
  const carryOthers = migratableCandidates(legacyDb.status)
    .filter((c) => c !== carryRec && !c.carried).length;
  const priorCandidates = migratableCandidates(legacyDb.status);
  const priorBooks = priorCandidates.reduce((n, c) => n + (c.book_count ?? 0), 0);
  const legacyAutoShown = useRef(false);
  const [carryOpen, setCarryOpen] = useState(false);
  const [carryConfirmed, setCarryConfirmed] = useState(false); // 本页访问周期内已确认（队列放行后不再弹卡）
  const [carryLater, setCarryLater] = useState(false); // 本会话内点过「稍后带」——常驻行接管提醒（评审修复：否则 SPA 内再无提醒路径）
  const [stripClosed, setStripClosed] = useState(false); // 完成回执行的 ×（乐观收起；已阅态由后端持久化）

  // 找回完成后书架自动刷新：AcctMenu 已改 queryClient 失效 novels key
  // （c-query-cache-layer 5.1：事件广播退役，失效语义由查询缓存承载）
  const menuRef = useRef<HTMLDivElement>(null);
  const loadMoreRef = useRef<HTMLDivElement>(null);
  // 套餐状态走 LicenseProvider 上下文（Provider 挂在认证路由根壳，两跳刷新后自动更新）
  const { tier, isMember, expired, trialRemainingDays: trialDays, projectLimit } = useTier();

  async function handleDelete() {
    /* v8 ignore start -- 防御分支：删除确认弹窗只在 deleteTarget 非空时渲染 */
    if (!deleteTarget) return;
    /* v8 ignore stop */
    const { id, name } = deleteTarget;
    try {
      await api.delete(`/novels/${id}`);
      setNovels((prev: Novel[]) => prev.filter((p) => p.id !== id));
      toast.success(`《${name}》已删除`);
      setDeleteTarget(null);
    } catch {
      toast.error("删除失败");
    }
  }

  async function handleRename(next: string) {
    /* v8 ignore start -- 防御分支：改名弹窗只在 renameTarget 非空时渲染 */
    if (!renameTarget) return;
    /* v8 ignore stop */
    try {
      const updated = await api.renameNovel(renameTarget.id, next);
      setNovels((prev: Novel[]) =>
        prev.map((p) => (p.id === updated.id ? { ...p, name: updated.name } : p)),
      );
      toast.success(`已更名为《${updated.name}》`);
      setRenameTarget(null);
    } catch {
      toast.error("改名失败");
    }
  }

  useEffect(() => {
    // 权益快照异常（c-s-entitlement-sync）：后端已按档位标准兜底，提示用户可求助
    api.post("/auth/verify").then((r: any) => {
      if (r.entitlement_degraded !== undefined) setEntDegraded(r.entitlement_degraded);
      if (r.entitlement_degraded) {
        setEntDetail(JSON.stringify({
          reason: "entitlement_incomplete_snapshot",
          tier: r.tier ?? "",
          fetched_at: r.entitlement_fetched_at ?? "",
        }));
      }
    }).catch(() => {});
    // S端 门户地址走 authConfig 查询缓存（升级/续费引导用）；support 链接仍独立取
    supportUrl().then(setSupportLink).catch(() => {});
  }, [fetchNovels]);

  // 写作能力探测（c-prompt-pack-onboard-modal）：每次进入作品页静默探测一次
  // （单请求——书架请求预算守卫零扰动）；有新版→更新确认弹窗；未装（非 dev）→
  // 首装弹窗（弹窗自行 POST /check 开跑）；其余（无更新/dev 态/跳过/探测失败）全静默。
  useEffect(() => {
    if (!claimPackProbe()) return;
    void (async () => {
      try {
        const out = await api.get("/prompt-pack/probe", { quiet: true });
        setLastProbe(out);
        if (out?.update_available) {
          // c-pack-modal-dismiss：同版本「暂不更新」不再重弹——版本锚变化
          // （含 CDN 指针回滚）自动重臂；手动入口（账号菜单）不受影响。
          if (readPackDismissal().updateVersion !== out.latest_version) {
            openPackModal({ mode: "update", from: out.installed_version, to: out.latest_version });
          }
        } else if (
          out &&
          !out.installed_version &&
          out.source !== "dev" &&
          // min_client 闸跳过＝全静默（评审 P1-2：旧客户端未装包不弹首装窗）
          out.reason !== "min_client_version" &&
          // c-pack-modal-dismiss：关过首装引导不再自动弹（手动入口兜底，装上自愈）
          !readPackDismissal().install
        ) {
          openPackModal({ mode: "install" });
        }
      } catch {
        /* 探测失败＝无更新静默（spec：探测失败不打扰） */
      } finally {
        releasePackProbe();
      }
    })();
  }, []);

  /* c-lossless-upgrade：首启仲裁——存在 recommended 且未带回/未抑制的候选时，
     告知卡经壳层弹窗队列入场（数据类优先；一次点击≠一次同意，能力包弹窗等
     队列放行）。多候选只带最接近的一份，其余在卡上留一行提示。
     c-carry-degrade-remigrate：部分迁移态（曾带回但不完整）不自动重弹整卡
     ——像「从没迁过」一样重弹会误导，提醒由持续行承接；点「迁移」仍可达。 */
  useEffect(() => {
    if (!carryRec || carryRec.carried || carryRec.suppressed
      || carryRec.carried_partial || carryConfirmed) return;
    if ((carryRec.book_count ?? 0) <= 0) return;
    /* v8 ignore next -- dispatch 闭包经队列同步执行（运行时必达，46 次调用全命中）；
       v8 provider 对「调用实参里的箭头体」存在双映射幻影（调用语句命中、闭包体记 0） */
    enqueueDialog('carry', 1, () => setCarryOpen(true));
  }, [carryRec, carryConfirmed]);

  // 卡片 ⋯ 菜单：点外部收起
  useEffect(() => {
    if (!menuFor) return;
    const close = (e: MouseEvent) => {
      if (menuRef.current && !menuRef.current.contains(e.target as Node)) setMenuFor(null);
    };
    window.addEventListener("mousedown", close);
    return () => window.removeEventListener("mousedown", close);
  }, [menuFor]);

  function handleCreated(novelId: string) {
    setShowCreate(false);
    navigate(`/novel/${novelId}`);
  }

  // 完本/撤完本后本地更新（响应带服务端时钟的 finished_at/updated_at），不整表重拉
  const handleFinished = useCallback(
    (u: { id: string; finished_at: string | null; updated_at: string }) => {
      setNovels((prev: Novel[]) =>
        prev.map((p) =>
          p.id === u.id ? { ...p, finished_at: u.finished_at, updated_at: u.updated_at } : p,
        ),
      );
    },
    [],
  );

  const handleReopened = useCallback(
    (u: { id: string; finished_at: string | null; updated_at: string }) => {
      setNovels((prev: Novel[]) =>
        prev.map((p) =>
          p.id === u.id ? { ...p, finished_at: u.finished_at, updated_at: u.updated_at } : p,
        ),
      );
    },
    [],
  );

  // 建书上限单源（tier-plan-four-tiers 5.7）：快照 limits.max_projects（null=不限）；
  // 快照缺失回落旧口径 1（免费）。standard=3、PRO/MAX 不限。
  const bookLimit = projectLimit !== undefined ? projectLimit : isMember ? null : 1;
  const freeLimitReached = bookLimit !== null && novels.length >= bookLimit;

  // 检索与组织：过滤（状态+书名）→ 状态 rank 恒优先排序 → 分页切片（纯函数单源 lib/shelfSort）
  const visible = useMemo(() => visibleBooks(novels, filters), [novels, filters]);
  const shownList = useMemo(() => slicePage(visible, filters.shown), [visible, filters.shown]);
  const filtered = filters.kind !== "all" || filters.q.trim() !== "";

  // 任何筛选/搜索/排序变更都原子重置分页（含重复点同一 chip——原型口径）
  const patchFilters = useCallback((p: Partial<ShelfFilters>) => {
    setFilters((f) => ({ ...f, shown: SHELF_PAGE_SIZE, ...p }));
  }, []);

  // 分页：加载更多按钮进入视口即自动加载（rootMargin 160px）；jsdom 无 IO 时按钮仍可用
  const visibleCountRef = useRef(0);
  visibleCountRef.current = visible.length;
  useEffect(() => {
    const node = loadMoreRef.current;
    if (!node || typeof IntersectionObserver === "undefined") return;
    const io = new IntersectionObserver(
      (entries) => {
        if (entries.some((x) => x.isIntersecting)) {
          setFilters((f) =>
            f.shown >= visibleCountRef.current
              ? f
              : { ...f, shown: Math.min(f.shown + SHELF_PAGE_SIZE, visibleCountRef.current) },
          );
        }
      },
      { rootMargin: "160px" },
    );
    io.observe(node);
    return () => io.disconnect();
  }, [filters.shown, visible.length]);

  const guideUpgrade = () =>
    window.open(portalUrl || PORTAL_URL, "_blank", "noopener,noreferrer");

  const createAction = () => (freeLimitReached ? guideUpgrade() : setShowCreate(true));

  const upgradeBtn = (label: string) =>
    portalUrl ? (
      <a href={portalUrl} target="_blank" rel="noreferrer" className="btn btn-secondary btn-sm">
        {label}
      </a>
    ) : (
      /* 定价区块已随静态首页改版删除：兜底直连 S端 门户常量 */
      <a href={PORTAL_URL} target="_blank" rel="noreferrer" className="btn btn-secondary btn-sm">
        {label}
      </a>
    );

  /** 回看：一次性落点覆盖（useWorkbench 认领后即清，刷新不重放） */
  const openPreview = (e: React.MouseEvent, id: string) => {
    e.stopPropagation();
    navigate(`/novel/${id}`, { state: { landingView: "archives" } });
  };

  /** 打开封面工坊（占位块/悬浮换封面/菜单「封面…」三入口共用） */
  const openCoverWorkshop = (e: React.MouseEvent, p: Novel) => {
    e.stopPropagation();
    setCoverTarget(p);
  };

  const renderCard = (p: Novel) => {
    const stage = stageOf(p);
    const words = p.word_count ?? 0;
    const chapters = p.total_chapters ?? 0;
    /* 封面列（拍板 C）：有封面＝竖版图＋悬浮「换封面」；
       无封面有章节＝占位块即按钮「生成封面」；0 章＝不可点弱化态，文案提示 ⋯ 菜单入口（c-shelf-settings-nudge） */
    const coverCol = p.cover ? (
      <>
        <ImageThumb asset={p.cover} className="book-cover-img" alt="" />
        <button
          type="button"
          className="cover-act"
          data-od-id={`cover-open-${p.id}`}
          aria-label="更换封面"
          onClick={(e) => openCoverWorkshop(e, p)}
        >
          换封面
        </button>
      </>
    ) : chapters === 0 ? (
      <div className="cover-empty is-later">
        <span className="mono ce-seal">{(p.name || "书")[0]}</span>
        <span>还没有封面</span>
        <span className="ce-cta">可在 ⋯ 菜单添加</span>
      </div>
    ) : (
      <button
        type="button"
        className="cover-empty"
        data-od-id={`cover-open-${p.id}`}
        aria-label={`为《${p.name}》生成封面`}
        onClick={(e) => openCoverWorkshop(e, p)}
      >
        <span className="mono ce-seal">{(p.name || "书")[0]}</span>
        <span>还没有封面</span>
        <span className="ce-cta">生成封面</span>
      </button>
    );
    /* 来源说明行：生成封面「AI 封面 · 画风」/ 本地上传 / 无封面「封面位留给作者」 */
    const coverMeta = p.cover ? (
      p.cover.source === "upload" ? (
        <>
          <Ico d={P.image} />
          本地上传
        </>
      ) : (
        <>
          <Ico d={P.spark} />
          {`AI 封面 · ${IMAGE_STYLES.find((s) => s.key === p.cover?.style_key)?.label ?? "未指定画风"}`}
        </>
      )
    ) : (
      <>
        <Ico d={P.image} />
        封面位留给作者
      </>
    );
    return (
      <div
        key={p.id}
        className="book-card"
        role="link"
        tabIndex={0}
        aria-label={`打开《${p.name}》`}
        data-od-id={`book-card-${p.id}`}
        onClick={() => navigate(`/novel/${p.id}`)}
        onKeyDown={(e) => {
          /* 只在卡片自身响应 Enter——内部按钮（封面/回看/完本/⋯菜单）的 Enter
             各走各的 click 语义，不冒泡触发开书（否则导航卸载书架、目标动作被吞） */
          if (e.key === "Enter" && e.target === e.currentTarget) navigate(`/novel/${p.id}`);
        }}
      >
        <div className="book-cover">{coverCol}</div>
        <div className="book-main">
          <div className="top">
            {/* 题材胶囊：取值来自题材（后端单源下发 `genre`：大类 · 子类）；
                未完成题材设定时用「待定题材」占位——胶囊位恒在，不因题材缺失而空缺。
                title 供挤压时补齐被省略的全称 */}
            <span
              className={`genre${p.genre ? "" : " pending"}`}
              title={p.genre || GENRE_PENDING_LABEL}
            >
              <Ico d={genreIconPath(p.genre)} />
              {p.genre || GENRE_PENDING_LABEL}
            </span>
            <span className={`b ${stage}`}>
              <Ico d={STAGE_DOT[stage]} sw={2.4} />
              {STAGE_LABEL[stage]}
            </span>
            <button
              className="icon-btn card-menu-btn"
              aria-label="更多操作"
              onClick={(e) => {
                e.stopPropagation();
                setMenuFor(menuFor === p.id ? null : p.id);
              }}
            >
              <Ico d={P.dots} />
            </button>
          </div>
          <h3>《{p.name}》</h3>
          <p className="summary">{p.synopsis}</p>
          <div className="stats">
            <span>
              <b className="num">{p.total_volumes || 0} 卷</b>结构
            </span>
            <span>
              <b className="num">{p.total_chapters || 0} 章</b>章节
            </span>
            <span>
              <b className="num">{fmt(words)}</b>总字数
            </span>
          </div>
          {/* 分状态页脚（works.html v2）：待完本＝回看＋完本；已完结＝完结于＋回看＋查看 */}
          <div className="foot">
            {stage === "ready" ? (
              <>
                <span className="updated">
                  作者章 {p.authored_archived ?? p.total_archives} / {p.authored_total ?? p.total_chapters} 已归档
                </span>
                <span className="foot-acts">
                  <button className="btn btn-secondary btn-sm" onClick={(e) => openPreview(e, p.id)}>
                    回看
                  </button>
                  <button
                    className="btn btn-primary btn-sm"
                    data-od-id={`finish-open-${p.id}`}
                    title="作者章都已归档 · 完结这本书"
                    onClick={(e) => {
                      e.stopPropagation();
                      setFinishTarget(p);
                    }}
                  >
                    完本
                  </button>
                </span>
              </>
            ) : stage === "done" ? (
              <>
                <span className="updated">
                  完结于
                  {/* v8 ignore start -- 已完结态由 finished_at 非空派生（stageFromChapters），
                      走到这里的卡片恒有非空 finished_at，`|| updated_at` 右臂不可达 */}
                  {relTime(p.finished_at || p.updated_at)}
                  {/* v8 ignore stop */}
                </span>
                <span className="foot-acts">
                  <button className="btn btn-secondary btn-sm" onClick={(e) => openPreview(e, p.id)}>
                    回看
                  </button>
                  <span className="go">
                    查看
                    <Ico d={P.arrowRight} />
                  </span>
                </span>
              </>
            ) : (
              <>
                <span className="updated">更新于 {relTime(p.updated_at)}</span>
                <span className="foot-acts">
                  <span className="go">
                    {/* 设定态文案召唤（c-shelf-settings-nudge）：0 章书默认落点本就是设定页，
                        文案与落点对齐；写作中恒「继续创作」 */}
                    {stage === "setting" ? "去补设定" : "继续创作"}
                    <Ico d={P.arrowRight} />
                  </span>
                </span>
              </>
            )}
          </div>
          <span className="cover-meta">{coverMeta}</span>
        </div>
        {menuFor === p.id && (
          <div ref={menuRef} className="card-menu" onClick={(e) => e.stopPropagation()}>
            <button
              data-od-id={`cover-menu-${p.id}`}
              onClick={() => {
                setMenuFor(null);
                setCoverTarget(p);
              }}
            >
              <Ico d={P.image} />
              封面…
            </button>
            <button
              onClick={() => {
                setMenuFor(null);
                setRenameTarget(p);
              }}
            >
              <Ico d={P.pencil} />
              重命名
            </button>
            {stage === "done" && (
              <button
                onClick={() => {
                  setMenuFor(null);
                  setFinishTarget(p);
                }}
              >
                <Ico d={P.check} />
                完本信息 · 撤完本
              </button>
            )}
            <button
              className="danger"
              onClick={() => {
                setMenuFor(null);
                setDeleteTarget(p);
              }}
            >
              <Ico d={P.trash} />
              删除
            </button>
          </div>
        )}
      </div>
    );
  };

  const renderGrid = (items: { book: Novel }[], odId: string) => (
    <div className="cards" data-od-id={odId}>
      {items.map((it) => renderCard(it.book))}
      {freeLimitReached && (
        <div
          className="lock-tile"
          role="button"
          tabIndex={0}
          data-od-id="lock-tile"
          onClick={guideUpgrade}
          onKeyDown={(e) => {
            if (e.key === "Enter") guideUpgrade();
          }}
        >
          <span className="lt-ic">
            <Ico d={P.lock} />
          </span>
          <b>书架已满</b>
          <span>升级后不限作品数 · 现有作品不受影响</span>
          <span className="btn btn-secondary btn-sm">
            <Ico d={P.spark} />
            升级
          </span>
        </div>
      )}
    </div>
  );

  return (
    // pg-works：书架屏垂直节奏（works.html 口径，list.css 屏级作用域；ADJUSTMENTS 换代节 #12）
    <main className="main pg-works">
      {/* c-lossless-upgrade：带回常驻行（完成 ok / 稍后带 warn＋本版不再提醒）。
          同屏提示上限＝模态 1＋常驻行 1＋notice ≤2；完成行的 ×（c-carry-receipt-ack）
          收起即持久化已阅态——刷新/重开不复现，数据件变化（新一次迁移）自动重开。 */}
      {carryRec?.carried && !carryRec.receipt_acked && !stripClosed && (
        <div className="notice ok" data-testid="carry-strip-done">
          <span className="nt">
            <b>已迁移上一版的作品和模型配置</b>
            <span>旧文件仍在原位置（账户 › 本机旧版本数据）</span>
          </span>
          <button
            className="btn btn-ghost btn-sm"
            aria-label="关闭"
            onClick={() => {
              setStripClosed(true);
              void ackCarryReceipt(carryRec.filename);
            }}
          >
            ×
          </button>
        </div>
      )}
      {/* c-carry-degrade-remigrate：候选未被本版静音时，这里是缺口提醒面
          （自动弹卡已让位；点「本版不再提醒」后不再渲染——抑制优先于部分迁移态，
          spec「部分迁移被显式静音后可达」。抑制只绑当前版本候选指纹，
          缺口与重迁入口仍经「账户 › 本机旧版本数据」可达） */}
      {carryRec && !carryRec.suppressed && (carryLater || carryRec.carried_partial)
        && !carryRec.carried && !carryConfirmed && (
        <div className="notice" data-testid="carry-strip-later">
          <span className="nt">
            {/* partial 态不报总书数（部分迁移下会夸大缺口，review 整改）：
                真实缺口只有结果卡/gaps 清单知道 */}
            <b>{carryRec.carried_partial
              ? "上一版迁移有缺口，可继续迁移"
              /* 非 partial 行只在「稍后带」后出现——卡要求 book_count>0 才弹，
                 这里恒为真数（候选在途替换属理论边角，不设 '?' 兜底） */
              : `上一版还有 ${carryRec.book_count} 本作品未迁移`}</b>
            <span>旧文件原样保留，下次打开还会提醒</span>
          </span>
          <span className="flex items-center gap-2">
            <button
              className="btn btn-ghost btn-sm"
              data-testid="carry-strip-mute"
              onClick={() => {
                void snoozeCarry(carryRec.filename).then(() => finishDialog('carry'));
              }}
            >
              本版不再提醒
            </button>
            <button
              className="btn btn-primary btn-sm"
              data-testid="carry-strip-open"
              onClick={() => setCarryOpen(true)}
            >
              迁移
            </button>
          </span>
        </div>
      )}
      {/* 权益快照异常（c-s-entitlement-sync）：后端已按档位标准兜底，可复制详情找客服 */}
      {entDegraded && (
        <div className="notice">
          <span className="nt">
            <b>权益信息同步异常，已按套餐标准处理</b>
            <span>若功能与套餐不符，可复制问题信息联系客服核对</span>
          </span>
          <span className="flex items-center gap-2">
            <button
              className="btn btn-ghost btn-sm"
              onClick={() => navigator.clipboard?.writeText(entDetail).catch(() => {})}
            >
              复制问题信息
            </button>
            {supportLink && (
              <a className="btn btn-secondary btn-sm" href={supportLink} target="_blank" rel="noreferrer">
                联系客服
              </a>
            )}
          </span>
        </div>
      )}
      {/* 过期降级 Banner（2026-08-18 口径：过期降为免费待遇） */}
      {expired && tier !== 'none' && (
        <div className="notice">
          <span className="nt">
            <b>套餐已过期，已降为免费待遇</b>
            <span>AI 功能与多项目已暂停 · 免费待遇下可手工创作 1 本小说</span>
          </span>
          {upgradeBtn("续费恢复")}
        </div>
      )}
      {/* 试用中 Banner：提示剩余天数 + 到期影响，引导续费 */}
      {tier === 'trial' && !expired && (
        <div className="notice info">
          <span className="nt">
            <b>{trialDays > 0 ? `试用还剩 ${trialDays} 天` : '试用期进行中'}</b>
            <span>
              {trialDays > 0
                ? '试用内可免费用全部 AI 功能，到期后降为免费待遇（可手工创作 1 本小说）'
                : '可免费用全部 AI 功能，到期后降为免费待遇'}
            </span>
          </span>
          {upgradeBtn("开通 PRO")}
        </div>
      )}
      {/* 免费层 Banner：从未开通过套餐，引导试用 */}
      {tier === 'none' && (
        <div className="notice info">
          <span className="nt">
            <b>开通 7 天免费试用</b>
            <span>试用期内免费使用全部 AI 功能，到期自动降为免费待遇（可手工创作 1 本小说）</span>
          </span>
          {upgradeBtn("免费试用")}
        </div>
      )}
      {showKeyHint && (
        <div className="notice info">
          <span className="nt">
            还没配置 API Key，AI 功能不可用。
          </span>
          <Link to="/config" className="btn btn-secondary btn-sm">去配置</Link>
        </div>
      )}

      {/* 满额态：一句话说明 + 升级出口（正解口径：锁定可见，不隐藏入口） */}
      {!loading && !loadError && freeLimitReached && (
        <div className="notice info">
          <span className="nt">
            <b>
              书架已满（<span className="num">{novels.length}/{bookLimit}</span>）
            </b>
            <span>升级后不限作品数，现有作品不受影响</span>
          </span>
          {upgradeBtn("升级")}
        </div>
      )}

      <div className="page-head">
        <div>
          <h1>我的作品</h1>
          <p className="sub">建书即写 · 设定与大纲是高级配置，随时可补</p>
        </div>
        <div style={{ display: "flex", gap: 8 }}>
          <button
            className="btn btn-secondary"
            onClick={() => setShowImport(true)}
            title="导入我的书（仅支持 .txt）"
          >
            <Ico d={P.upload} />
            导入
          </button>
          {/* 锁定可见：满额时主按钮带锁仍可点，点击引导升级 */}
          <button className="btn btn-primary" onClick={createAction}>
            {freeLimitReached ? <Ico d={P.lock} /> : <Ico d={P.plus} />}
            新建作品
          </button>
        </div>
      </div>

      {/* 页头工具栏（c-works-toolbar）：有书态渲染；零书/加载/失败不渲染（登记偏差） */}
      {!loading && !loadError && novels.length > 0 && (
        <div className="bk-toolbar" data-od-id="works-toolbar">
          <label className="bk-search" data-od-id="works-search">
            <Ico d={P.search} />
            <input
              type="search"
              placeholder="搜索书名"
              autoComplete="off"
              spellCheck={false}
              aria-label="搜索书名"
              value={filters.q}
              onChange={(e) => patchFilters({ q: e.target.value })}
            />
          </label>
          <div className="bk-chips" role="group" aria-label="按状态筛选">
            {FILTER_CHIPS.map((c) => (
              <button
                key={c.key}
                className={`chip${filters.kind === c.key ? " on" : ""}`}
                aria-pressed={filters.kind === c.key}
                data-od-id={`filter-${c.key}`}
                onClick={() => patchFilters({ kind: c.key })}
              >
                {c.label}
              </button>
            ))}
          </div>
          <select
            className="bk-sort"
            data-od-id="works-sort"
            aria-label="排序方式"
            value={filters.sort}
            onChange={(e) => patchFilters({ sort: e.target.value as ShelfSortKey })}
          >
            {SORT_OPTIONS.map((s) => (
              <option key={s.key} value={s.key}>
                {s.label}
              </option>
            ))}
          </select>
        </div>
      )}

      {loadError ? (
        <div className="empty">
          <div className="serif">作品加载失败</div>
          <p>请检查网络后重试</p>
          <div style={{ marginTop: 16 }}>
            <button className="btn btn-secondary" onClick={() => void fetchNovels()}>
              重新加载
            </button>
          </div>
        </div>
      ) : loading ? (
        <div className="cards">
          {[1, 2, 3].map((i) => (
            <div key={i} className="card-skeleton">
              <div className="sk bar w40" />
              <div className="sk bar w90" />
              <div className="sk bar w70" />
            </div>
          ))}
        </div>
      ) : novels.length === 0 ? (
        /* 首启态：三步引导空态（.empty 家族内长出；原型 list.html 同源）
           ——零书不采用 v2 简空态（用户裁定 2026-09-20，ADJUSTMENTS 换代 v2 章 #2） */
        <div className="first-run">
          <div className="empty" style={{ padding: "56px 44px 48px" }}>
            <span className="fr-title serif">开始你的第一本书</span>
            <p>本地优先的 AI 长篇小说工作台——大纲、设定、正文，都保存在你这台电脑上。</p>
            <div className="fr-steps">
              <div className="step">
                <span className="fr-n">STEP 01</span>
                <span className="fr-ic">
                  <Ico d={P.plus} />
                </span>
                <b>新建作品</b>
                <p>起书名、选题材，30 秒建好全书骨架。</p>
              </div>
              <div className="step">
                <span className="fr-n">STEP 02</span>
                <span className="fr-ic">
                  <Ico d={P.doc} />
                </span>
                <b>配置模型</b>
                <p>填入你自己的 API Key，只存本机，不经过第三方。</p>
              </div>
              <div className="step">
                <span className="fr-n">STEP 03</span>
                <span className="fr-ic">
                  <Ico d={P.pencil} />
                </span>
                <b>开写第一章</b>
                <p>第一句想到什么就写什么，正文永远是最短路径。</p>
              </div>
            </div>
            <div className="fr-cta">
              <button className="btn btn-primary" onClick={() => setShowCreate(true)}>
                <Ico d={P.plus} />
                新建作品
              </button>
              <button className="btn btn-secondary" onClick={() => setShowImport(true)}>
                <Ico d={P.upload} />
                导入已有文稿
              </button>
            </div>
            {/* c-db-per-version：出口行**常驻**并并列两条出路——「迁移上一版的作品
                与模型配置」（有可搬运候选时）与「从备份包恢复」（恒在：换安装目录/换机的
                用户候选扫描看不到，必须第二条出口可达）。
                位置＝原型 list.html 首启 `fr-note`（CTA 之后一行，出口与「免费版可创建
                1 部作品 · 无需绑卡」同句）——实现侧曾把它另起一行放在 .fr-steps 之前、
                并在 CTA 下重复了一次免费版文案，与原型基线不一致（design:check 书架屏
                empty 1.44% 像素差）；本批按原型收拢为一行。 */}
            <p className="fr-note">
              {/* c-lossless-upgrade：告知卡是主入口；此处出口行只在「卡不在途」时
                  保留（如无 recommended 但有其他候选——进完整向导选来源） */}
              {priorBooks > 0 && !(carryRec && !carryRec.carried && !carryRec.suppressed) ? (
                <>
                  这台电脑上有旧版作品（<span className="num">{priorBooks}</span> 本）·{' '}
                  <button
                    className="text-btn"
                    data-od-id="first-run-bring-back"
                    onClick={() => window.dispatchEvent(new CustomEvent('legacy-migrate:open'))}
                  >
                    迁移上一版的作品与模型配置
                  </button>
                  {' · '}
                </>
              ) : null}
              <button
                className="text-btn"
                data-od-id="first-run-restore"
                onClick={() => window.dispatchEvent(new CustomEvent('restore:open'))}
              >
                从备份包恢复
              </button>
              {' · '}免费版可创建 <span className="num">1</span> 部作品 · 无需绑卡
            </p>
          </div>
        </div>
      ) : (
        /* 检索无果：bk-empty（不放进 .cards 网格避免 1/3 列宽）；其余走列表/分组 */
        <div className="bk-list">
          {visible.length === 0 ? (
            <div className="bk-empty" data-od-id="empty-state">
              <span className="em">没有找到符合条件的作品</span>
              <p className="es">换个关键词或状态再试试。</p>
              <div className="acts">
                <button
                  className="btn btn-secondary"
                  data-od-id="empty-clear"
                  onClick={() => setFilters(defaultFilters())}
                >
                  清除筛选
                </button>
                <button className="btn btn-primary" data-od-id="empty-create" onClick={createAction}>
                  新建作品
                </button>
              </div>
            </div>
          ) : filters.kind === "all" ? (
            renderGrid(shownList, "cards-all")
          ) : (
            <div className="bk-group" data-od-id={`group-${filters.kind}`}>
              <div className="bk-group-head">
                <span className="gh-label">
                  <span className={`dot ${filters.kind}`} />
                  {STAGE_LABEL[filters.kind]}
                </span>
                <span className="gh-count">
                  {visible.length} 本{filters.kind === "ready" ? " · 主线已收齐" : ""}
                </span>
                {filters.kind === "ready" && (
                  <div className="gh-acts">
                    <button
                      className="btn btn-primary btn-sm"
                      data-od-id="group-finish"
                      onClick={() => setFinishTarget(visible[0].book)}
                    >
                      去完本
                    </button>
                  </div>
                )}
              </div>
              {renderGrid(shownList, `group-cards-${filters.kind}`)}
            </div>
          )}
          {visible.length > filters.shown && (
            <div className="load-more" ref={loadMoreRef}>
              <button
                className="btn btn-secondary"
                data-od-id="load-more"
                onClick={() =>
                  setFilters((f) => ({
                    ...f,
                    shown: Math.min(f.shown + SHELF_PAGE_SIZE, visible.length),
                  }))
                }
              >
                显示更多 · <b className="num">{filters.shown} / {visible.length}</b>
              </button>
            </div>
          )}
        </div>
      )}

      {/* Create Project Modal */}
      <CreateProjectModal
        open={showCreate}
        onClose={() => { setShowCreate(false); }}
        onCreated={handleCreated}
        isMember={isMember}
        novelCount={novels.length}
        projectLimit={projectLimit}
      />

      {/* Import Novel Modal */}
      <ImportNovelModal
        open={showImport}
        onClose={() => setShowImport(false)}
        onImported={handleCreated}
        quotaFull={freeLimitReached}
      />

      {/* Delete confirmation modal */}
      {deleteTarget && (
        <DeleteConfirmModal
          title="小说"
          confirmText={deleteTarget.name}
          description={novelDeleteDescription(Boolean(deleteTarget.cover))}
          onConfirm={handleDelete}
          onCancel={() => setDeleteTarget(null)}
        />
      )}

      {/* Rename modal */}
      {renameTarget && (
        <RenameModal
          name={renameTarget.name}
          onConfirm={handleRename}
          onCancel={() => setRenameTarget(null)}
        />
      )}

      {/* 完本清单弹窗（works-finish-flow）：待完本态三行检查；已完结态撤完本 */}
      {finishTarget && (
        <FinishModal
          target={finishTarget}
          onClose={() => setFinishTarget(null)}
          onFinished={handleFinished}
          onReopened={handleReopened}
        />
      )}
      {coverTarget && (
        <ImageWorkshopModal
          open
          novelId={coverTarget.id}
          kind="cover"
          characterName={coverTarget.name}
          onClose={() => setCoverTarget(null)}
          initialUndo={coverUndo}
          onChanged={(undo) => {
            setCoverUndo(undo ?? null);
            void fetchNovels();
          }}
        />
      )}
          {/* c-lossless-upgrade：带回四步卡（壳层队列条目；稍后带＝收卡不出队——
          队列继续被 carry 占住，能力包弹窗本页访问周期不入场，下次进入重新评估） */}
      {carryRec && (
        <CarryDialog
          candidate={carryRec}
          others={carryOthers}
          open={carryOpen}
          onLater={() => {
            setCarryOpen(false);
            setCarryLater(true); // 常驻行接管（评审修复：稍后带≠静默——SPA 会话内保持提醒）
          }}
          onConfirmed={() => {
            setCarryOpen(false);
            // c-carry-degrade-remigrate（review 整改）：部分迁移确认后提醒行须
            // 立即接管（spec「确认后保留持续提醒行」）——不置 carryConfirmed；
            // 自动弹卡的仲裁已由 carried_partial 承担，这里置位只会藏掉提醒行
            if (!carryRec.carried_partial) {
              setCarryConfirmed(true);
              // c-carry-confirm-settle：确认即已阅——乐观收条免闪（已阅态由
              // CarryDialog 的 ackCarryReceipt 持久化），确认即已阅不再留回执行
              setStripClosed(true);
            }
          }}
        />
      )}
</main>
  );
}
