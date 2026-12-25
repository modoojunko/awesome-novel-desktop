import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { api } from "@/lib/api";
import { onDataChanged, notifyDataChanged, type DataDomain } from "@/lib/dataBus";
import ProContainer from "@/components/novel/ProContainer";
import OnboardingCard from "@/components/novel/OnboardingCard";
import OutlineTree from "@/components/novel/workbench/OutlineTree";
import VolumeWorkspace, { type VolumeRailData } from "@/components/novel/workbench/VolumeWorkspace";
import ChapterWorkspace from "@/components/novel/workbench/ChapterWorkspace";
import SettingsView from "@/components/novel/workbench/SettingsView";
import DraftCoveragePrompt from "@/components/novel/settings/DraftCoveragePrompt";
import {
  captureLocalDraftSnapshotsForRefresh,
  clearAllLocalDraftSnapshots,
} from "@/lib/localDraftSnapshots";
import PreviewView from "@/components/novel/workbench/PreviewView";
import ManuscriptDownloadModal from "@/components/novel/workbench/ManuscriptDownloadModal";
import type { RailChapterData } from "@/components/novel/workbench/railData";
import { Aui2Dock } from "@/components/novel/chat/Aui2Dock";
import type { ChatPageScope, HooksSelection } from "@/lib/chatRegistry";
import {
  AssistantPageBridgeProvider,
  dataDomainForAssistantEffect,
  type AssistantPageBridge,
  type AssistantPageEffect,
} from "@/lib/assistantSync/assistantPageBridge";
import {
  createPendingPresentationQueue,
  createPresentationRegistry,
  type PresentationEffect,
} from "@/lib/assistantSync/presentation";
import { WorkbenchBootProvider } from "@/components/novel/workbench/DataEnter";
import { AuiErrorBoundary } from "@/components/novel/chat/AuiErrorBoundary";
import { Component, type ReactNode, type PropsWithChildren } from "react";

import PersonaModal from "@/components/novel/chat/PersonaModal";
import ProfileModal from "@/components/novel/chat/ProfileModal";
import { VolumePlanModal } from "@/components/novel/workbench/VolumePlanModal";
import { PickCardsModal } from "@/components/novel/workbench/PickCardsModal";
import type { VolumePlanCard } from "@/lib/volumePlanApi";
import { ChapterPlanModal } from "@/components/novel/workbench/ChapterPlanModal";
import { useChapterPlan } from "@/hooks/useChapterPlan";
import { useVolumePlan } from "@/hooks/useVolumePlan";
import type { VolumeExpandDraft } from "@/lib/volumePlanApi";
import { RegenConfirmModal } from "@/components/novel/workbench/modals";
import type { ProseWriteExtras } from "@/lib/ai";
import type { ModelSelection } from "@/types/api-config";
import { isForeignProsePlan, needsProseReplaceConfirm } from "@/lib/prosePlan";
import UpgradeModal from "@/components/novel/UpgradeModal";
import { runZhuqueCheck } from "@/hooks/useZhuqueCheck";
import AcctMenu from "@/components/AcctMenu";
import UpdateNotice from "@/components/UpdateNotice";
import ExpiryNoticeBar from "@/components/ExpiryNoticeBar";
import BookPrefsModal from "@/components/novel/BookPrefsModal";
import {
  INITIAL_PROSE_AI_STATE,
  type ProseAIState,
  type ProseHandle,
} from "@/components/novel/workbench/ProsePane";
import { useWorkbench } from "@/hooks/useWorkbench";
import BookKnowledgeView from "@/components/novel/knowledge/BookKnowledgeView";
import { useOutline } from "@/hooks/useOutline";
import { useProject } from "@/hooks/useProject";
import { useNovelState } from "@/hooks/useNovelState";
import { useOnboarding, SETTINGS_TOTAL } from "@/hooks/useOnboarding";
import { GENRE_PENDING_LABEL } from "@/lib/genreVocab";
import { useTier, useFeature } from "@/hooks/useTier";
import type { FeatureKey } from "@/lib/features";
import { toast } from "@/lib/toast";
import { BRAND } from "@/lib/brand";
import { isLoggedIn } from "@/lib/auth";
import { cnNum, isDefaultTitle } from "@/lib/nodeTitle";
import {
  createVisibleFieldRegistry,
  visibleTarget,
  type VisibleFieldRegistry,
} from "@/lib/visibleFieldRegistry";
import { track } from "@/lib/metrics";
import { getLastWriteSession, type LastWriteSession } from "@/lib/prefs";
import { revertToChapter } from "@/lib/reconcileApi";
import { chapterNoOf, nextVolNo as nextVolumeNo, parseChapterRef, volNoOf } from "@/lib/chapterRef";

// ---------------------------------------------------------------------------
// NovelWorkspace — book.html 复刻（PR 3：壳 + 大纲树 + 章对象工作台）
//   appbar（行头归一：logo 即返回 · 书名双击改名 · 题材 · 当前主线定位 · 账户胶囊）
//   modnav（设定 N/6 · 写作 N/N 章纲 · 预览，默认写作视图）
//   写作 = three-col（树 / 中栏 / 右栏）常驻挂载（.view.on 切换保正文脏状态）
//   设定 = two-col（SettingsView，PR 4 复刻 #viewSettings）
//   预览 = 只读树 + 只读排版（PR 4 复刻 #viewPreview）
// ---------------------------------------------------------------------------

export default function NovelWorkspace() {
  const { id } = useParams<{ id: string }>();
  const wb = useWorkbench();
  const {
    view,
    setView,
    project,
    volumes,
    selectedId,
    selectedRef,
    viewPayload,
    focusNode,
    clearSelection,
    selectVolume,
    refresh,
    createVolume,
    createChapter,
  } = wb;
  const { updateProject } = useProject();
  const { isPro } = useTier();
  // 卷规划抽卡判据＝ai-plan（标准起，tasks 5.3）——trial/pro/max 均含，与档位序解耦
  const hasAiPlan = useFeature("ai-plan");
  const projectId = project?.id ?? "";

  const outline = useOutline(projectId);
  const {
    settingsDone, settingsStatus, confirmedStatus, charStale, confirmSetting, refreshCharStale,
  } = useOnboarding(projectId, []);

  const navigate = useNavigate();
  // agent 写后的章树/章数据刷新信号（c-agent-page-ops：chapters 域 effect 消费）
  const [chatRefreshSeq, setChatRefreshSeq] = useState(0);
  // 卷页/卷纲详情刷新信号（4.2：卷写入后重载详情，不是只刷树）
  const [volumeWriteRefreshSeq, setVolumeWriteRefreshSeq] = useState(0);
  const settingsDirtyRef = useRef(false);
  // dirty 镜像 state（ref 供守卫读，state 供页面态上行 pageUnsaved）
  const [settingsDirty, setSettingsDirty] = useState(false);

  // 数据刷新总线订阅（c-volume-tree-refresh）：写侧 notifyDataChanged 只喊
  // 「哪类数据变了」，各数据源在这里归位——两套卷章树（useWorkbench 树＝顶栏
  // 「空书/卷章计数」；useOutline＝左树/章纲计数）、章数据 seq、设定面板
  // （dirty 守卫：有未保存修改只出提示条不覆盖）、角色 stale。
  // 0.49.21 真机实锤：0 卷采纳卷纲草案卷行落库成功，但 volumes 域此前只刷
  // 角色 stale，两套树都没重载＝左树/顶栏/中栏空态全是旧快照。
  const dataChangedRef = useRef<(domains: DataDomain[]) => void>(() => {});
  dataChangedRef.current = (domains) => {
    for (const d of domains) {
      if (d === "chapters" || d === "volumes") {
        refreshCharStale();
        void outline.refetchTree();
      }
      if (d === "volumes") {
        void refresh();
        setVolumeWriteRefreshSeq((n) => n + 1);
      }
      if (d === "chapters") {
        setChatRefreshSeq((n) => n + 1);
        setVolumeWriteRefreshSeq((n) => n + 1);
      }
      if (d === "settings" && view === "advanced-settings") {
        if (settingsDirtyRef.current) {
          // 4.2：effect 驱动的刷新不再一刀切地挡 dirty 表单。刷新前按字段
          // 深拷贝全部会被替换的本地 dirty 值到仅内存快照栈，并让 DataEnter
          // 重挂；新 form hook 会接管 snapshot 的 restore（见 adopt...）。
          const captured = captureLocalDraftSnapshotsForRefresh(
            "设定",
            projectId,
          );
          if (captured > 0) {
            settingsDirtyRef.current = false;
            setSettingsDirty(false);
            setSettingsRefreshNote(false);
            setSettingsRefreshSeq((n) => n + 1);
          } else {
            // 没有可快照的字段（非 useAssistantFieldFill 表单/强制脏等）：
            // 沿用旧保护，不静默丢未覆盖数据。
            setSettingsRefreshNote(true);
          }
        } else {
          setSettingsRefreshSeq((n) => n + 1);
        }
      }
    }
  };
  useEffect(() => onDataChanged((domains) => dataChangedRef.current(domains)), []);
  const handleSettingsDirty = useCallback((v: boolean) => {
    settingsDirtyRef.current = v;
    setSettingsDirty(v);
  }, []);

  // 设定确认后刷新 PRO phase-status（ProPhaseSurface 常驻于 ProContainer）
  const phaseRefetchRef = useRef<() => void>(() => {});
  const registerPhaseRefetch = useCallback((fn: () => void) => {
    phaseRefetchRef.current = fn;
  }, []);
  const handleConfirmSetting = useCallback(
    async (type: string) => {
      const ok = await confirmSetting(type);
      if (ok) phaseRefetchRef.current();
      return ok;
    },
    [confirmSetting],
  );

  // ── 卷编辑态脏守卫（VolumePanel 上抛 ref；切节点/跳章前拦截） ────────
  const volumeDirtyRef = useRef(false);
  const guardedLeave = useCallback(() => {
    if (!volumeDirtyRef.current) return true;
    if (!window.confirm("卷信息有未保存的修改，确定离开吗？")) return false;
    volumeDirtyRef.current = false;
    return true;
  }, []);
  const [volumeDirty, setVolumeDirty] = useState(false);
  const handleVolumeDirty = useCallback((dirty: boolean) => {
    volumeDirtyRef.current = dirty;
    setVolumeDirty(dirty);
  }, []);
  const handleChapterJump = useCallback(
    (ref: string) => {
      if (!guardedLeave()) return;
      focusNode(ref);
    },
    [focusNode, guardedLeave],
  );

  // ── 卷视图（四页签整页）＋右栏卷语境数据通路（onRailData 同构；卸载即清空） ──
  const [volumeRailData, setVolumeRailData] = useState<VolumeRailData | null>(null);
  const handleVolumeRail = useCallback((d: VolumeRailData | null) => {
    setVolumeRailData(d);
  }, []);

  // ── 选中节点解析：章 → 章对象工作台；卷 → 卷视图（四页签） ──────────────
  // ref 语法单源（chapterRef）：主线与旧稿 `-r{8hex}` 双形制都算「章对象」
  const chapterRef =
    selectedRef && parseChapterRef(selectedRef) ? selectedRef : null;
  const volumeSelId =
    !chapterRef && selectedId && /^vol-\d+$/.test(selectedId) ? selectedId : null;

  // 未选中卷（空书/章选中态）时清残留，防右栏出现已卸载卷的统计
  useEffect(() => {
    if (!volumeSelId) setVolumeRailData(null);
  }, [volumeSelId]);

  // 右栏「去补卷纲」→ 中栏切回卷纲页签（c-split-to-chapters-tab；autoCheckSeq 同款信号）
  const [goOutlineSeq, setGoOutlineSeq] = useState(0);

  // 右栏节奏动作采纳 → 卷视图重取拍位（c-volume-pacing；goOutlineSeq 同款信号）
  const [pacingRefreshSeq, setPacingRefreshSeq] = useState(0);
  const handlePacingChanged = useCallback(() => setPacingRefreshSeq((n) => n + 1), []);

  // ── novelbar：书名双击改名（#164 口径：名称即标题且必填） ─────────────
  const [nameDraft, setNameDraft] = useState<string | null>(null);
  const commitRename = useCallback(async () => {
    const next = (nameDraft ?? "").trim();
    setNameDraft(null);
    if (!project?.id || !next || next === project.name) return;
    try {
      const updated = await api.renameNovel(project.id, next);
      updateProject({ name: updated.name });
    } catch {
      toast.error("重命名失败，请重试");
    }
  }, [nameDraft, project, updateProject]);
  // 题材标签与书架卡片胶囊同源（后端 `genre_label`：新契约核心承诺 → 老书历史来源）；
  // 空值＝题材未设定 → 「待定题材」占位（用户 2026-09-10 拍板），标签位恒在。
  const genreLabel = (project?.genre_label || GENRE_PENDING_LABEL) as string;

  // ── AI ref 链：正文编辑器实例 + 状态（右栏 AI 工具与中栏共用） ─────────
  const proseRef = useRef<ProseHandle | null>(null);
  // 屏上正文全文 getter（c-agent-prose-checks）：聊天发送时读取随 page_state 上行，
  // 只进后端工具上下文（read_prose_checks），不进提示词；稳定引用防 onSubmit 频繁重建
  const getPageProse = useCallback(
    () => proseRef.current?.getProse() ?? "",
    [],
  );
  const [aiState, setAIState] = useState<ProseAIState>(INITIAL_PROSE_AI_STATE);
  // c-writing-agent：助手流式存活（并入树锁定/切页守卫；与正文流式互斥语义一致）
  const [chatStreaming, setChatStreaming] = useState(false);
  const chatStreamingRef = useRef(false);
  const [settingsPanel, setSettingsPanel] = useState<string | undefined>(undefined);
  // 4.2：本地 dirty 草稿只属于当前页面挂载期——切页/切书/离开工作台即丢，
  // 不跨视图保留旧“载入我的未保存草稿”动作。各 hook 卸载时也会清自己的 owner。
  useEffect(() => {
    clearAllLocalDraftSnapshots();
  }, [view, projectId, chapterRef, volumeSelId, settingsPanel]);
  useEffect(() => () => clearAllLocalDraftSnapshots(), []);
  // 窄屏抽屉开关（步⑤：≤840px 时右栏变抽屉，FAB 唤出；桌面恒开）
  const [assistantOpen, setAssistantOpen] = useState(true); // 桌面恒开；窄屏由 sync 纠正
  const [assistantNarrow, setAssistantNarrow] = useState(false);
  useEffect(() => {
    // 视口同步（挂载即跑一次——setViewportSize 在挂载前的场景不会补发 resize 事件）
    const sync = () => {
      const w = window.innerWidth;
      setAssistantNarrow(w <= 840);
      // 桌面恒开；进窄屏收起抽屉（FAB 唤出），回桌面恢复常开
      setAssistantOpen(w > 840);
    };
    sync();
    window.addEventListener("resize", sync);
    return () => window.removeEventListener("resize", sync);
  }, []);
  const dockPage =
    view === "advanced-settings"
      ? "初始设定"
      : view === "archives"
        ? "预览"
        : chapterRef
          ? "工作台 · 章节"
          : "工作台 · 卷纲";
  // 预览页退役助手（boss 12-12 拍板）：archives 视图右栏整体隐藏。保活不卸载——
  // 写作页发起的在途流切到预览不打断（chatStreaming 锁树口径不变），只不再露面；
  // 窄屏 FAB/抽屉入口一并隐藏（chat.css .as-off）。
  const assistantOff = view === "archives" || view === "knowledge";

  // ── 页签回默认主页（c-write-home-rail-anchor）：三个 modnav 页签都是「回该页默认落点」──
  //   写作＝书主页（清选中）；设定＝默认面板（第一项「题材」）；预览＝全书首章。
  //   重复点当前页签也回默认（不是无操作）；任一路径先过守卫，取消则留在原位。
  const [settingsHomeSeq, setSettingsHomeSeq] = useState(0);
  const [previewHomeSeq, setPreviewHomeSeq] = useState(0);
  // 文风面板 AI 分发信号（c-style-dock-chips）：dock open 芯片 → SettingsView
  // 按 seq 派发到面板句柄 runAi（kb=按题材填文风勾选卡 / distill=量化向导）
  const [styleAi, setStyleAi] = useState({ seq: 0, key: "" });
  const goTab = useCallback(
    (next: "workbench" | "advanced-settings" | "archives" | "knowledge", payload?: Record<string, any>) => {
      const leavingSettings = view === "advanced-settings" && next !== "advanced-settings";
      if (leavingSettings && settingsDirtyRef.current) {
        const ok = window.confirm(
          "当前设定有未保存的修改，离开将丢失这些修改。确定继续吗？",
        );
        if (!ok) return;
      }

      if (next === "advanced-settings") {
        if (view === "advanced-settings") {
          // 已在设定 → 拨回默认面板（脏表单先确认，与离开设定同一套守卫）
          if (
            settingsDirtyRef.current &&
            !window.confirm("当前设定有未保存的修改，回到默认面板将丢失这些修改。确定继续吗？")
          )
            return;
          settingsDirtyRef.current = false;
          setSettingsHomeSeq((n) => n + 1);
          return;
        }
        settingsDirtyRef.current = false;
        setView(next, payload);
        return;
      }

      if (next === "archives") {
        // 进预览：定档一律首章（PreviewView 不再继承写作页当前章）
        if (view === "archives") setPreviewHomeSeq((n) => n + 1);
        setView(next, payload);
        return;
      }

      if (next === "knowledge") {
        setView(next, payload);
        return;
      }

      // 写作 → 书主页：卷纲脏 / 正文 AI 流式中先确认
      if (!guardedLeave()) return;
      if (
        (aiState.streaming || chatStreamingRef.current) &&
        !window.confirm("AI 正在生成——回书主页会中断这次生成。确定继续吗？")
      )
        return;
      clearSelection();
      setView("workbench");
    },
    [view, setView, guardedLeave, clearSelection, aiState.streaming, chatStreamingRef.current],
  );

  // ── 右栏本章进度数据（ChapterWorkspace 实时上抛；含 target 编辑器） ────
  const [railData, setRailData] = useState<RailChapterData | null>(null);
  const bookWords = useMemo(
    () =>
      volumes.reduce(
        (sum, v) =>
          sum + v.chapters.reduce((s, c) => s + (c.word_count ?? 0), 0),
        0,
      ),
    [volumes],
  );
  /** 全书已归档章数（书主页卡进度眉标） */
  const archivedTotal = useMemo(
    () => volumes.reduce((a, v) => a + v.chapters.filter((c) => c.archived).length, 0),
    [volumes],
  );

  // chapter-rewrite：当前章之后的主线「基于旧设定」章计数（右栏操作页签统计）
  const staleDownstream = useMemo(() => {
    if (!chapterRef) return undefined;
    const vol = volNoOf(chapterRef);
    const ch = chapterNoOf(chapterRef);
    if (!ch) return undefined;
    let n = 0;
    for (const v of volumes) {
      for (const c of v.chapters) {
        const cv = volNoOf(`${v.name}-ch-${c.chapter}`);
        const after = cv > vol || (cv === vol && c.chapter > ch);
        if (after && c.stale) n += 1;
      }
    }
    return n;
  }, [volumes, chapterRef]);

  const sideText =
    view === "advanced-settings"
      ? "设定 · 若干项，确认即作为 AI 上下文（可选）"
      : view === "archives"
        ? "预览 · 只读正文，通读全篇"
        : view === "knowledge"
          ? "本书知识 · 角色、世界、物品、剧情与写作资料"
          : "写作 · 卷有卷纲；点章即可配章纲、提示词并写正文";

  // ── 升级弹窗（本书偏好 / 右栏行级出口共用；目标档＝被点那行所需档，无 key 回退下一档） ──
  const [showUpgrade, setShowUpgrade] = useState(false);
  // 下载成稿弹层（manuscript-download）：挂壳层——预览视图条件挂载，挂预览内切视图会丢轮询/会话记忆
  const [showDownload, setShowDownload] = useState(false);
  // 升级弹窗（tier_required）：出口把被点那行的 feature key 带上，弹窗按该档出文案
  const [upgradeRequired, setUpgradeRequired] = useState<FeatureKey | undefined>();
  const onUpgrade = useCallback((required?: FeatureKey) => {
    setUpgradeRequired(required);
    setShowUpgrade(true);
  }, []);

  // ── 正文生成入口（c-agent-dialog-prose）：对话框编排为主、直开为熔断回退 ────
  // 归档章全面只读（c-archived-readonly）：requestAi 兜底 toast，原「解除只读」
  // 解锁链保持退役。
  type AiAction =
    | { kind: "write" }
    ;

  // 重新生成确认（c-prose-regen-replace）：已有正文章再生成＝清空重写，开流前
  // 先确认；确认后按待启动参数开流。取消＝零副作用。
  const [showRegenConfirm, setShowRegenConfirm] = useState(false);
  // 待启动参数（直开 chip 与方案卡「开始生成」共用）：确认弹窗批准后按它开流；
  // onStarted＝方案卡回调（真开流后才翻「已开始」——取消则卡面留草稿态）；
  // chapterRef＝点击时刻的章——确认期间切章则作废（方案卡/确认框不得跨章开流）
  const pendingStartRef = useRef<{
    prompt?: string;
    extras?: ProseWriteExtras;
    /** 按次模型对（c-prose-plan-model-select）：方案卡上选了非本书模型才带 */
    modelSelection?: ModelSelection;
    onStarted?: () => void;
    chapterRef?: string | null;
  } | null>(null);
  // 生成已启动的信号（计数器）：ChapterWorkspace 收到即切正文页签 + 聚焦（真 bug #2）
  const [aiWriteSignal, setAiWriteSignal] = useState(0);
  // 助手导航信号（c-agent-nav）：agent switch_tab → 中途真实切章节页签。
  // aiWriteSignal 同款计数器模式；tab 目标与 seq 分开存（seq 触发、tab 定目标）。
  const [chatNav, setChatNav] = useState<{ seq: number; tab: string }>({ seq: 0, tab: "" });
  // 面板「让助手办」分派（c-agent-panel-consolidate）：面板按钮 → dock 自动发指令
  // （autoAsk 计数器信号；seq 消费一次即提交，与手输同链零闸绕过）
  const [autoAsk, setAutoAsk] = useState<{ seq: number; message: string }>({ seq: 0, message: "" });
  const askAssistant = useCallback((message: string) => {
    setAssistantOpen(true); // 窄屏抽屉态拉起
    setAutoAsk((n) => ({ seq: n.seq + 1, message }));
  }, []);
  // 正文生成失败回灌对话窗口（c-dock-gen-error-feedback）：ProsePane 生成流
  // onError 上抛 → dock hostNotice 落错误卡（toast 一闪而过退役）；窄屏抽屉
  // 关着时顺手拉起（桌面 dock 恒开不受影响）
  const [genNotice, setGenNotice] = useState<{ seq: number; message: string }>({
    seq: 0,
    message: "",
  });
  const pushProseError = useCallback((message: string) => {
    setAssistantOpen(true);
    setGenNotice((n) => ({ seq: n.seq + 1, message }));
  }, []);
  // 采纳写回后的面板刷新（dirty 守卫在 onEffects 分派侧）；提示条状态给 SettingsView
  const [settingsRefreshSeq, setSettingsRefreshSeq] = useState(0);
  const [settingsRefreshNote, setSettingsRefreshNote] = useState(false);
  // 可见写回注册表（c-agent-visible-page-fill）：目标键含 projectId；页面加载完成
  // 才注册，离开即注销。未注册＝目标不可见/未加载——返回 null，由 dock 回落后台写回。
  const visibleRegistryRef = useRef<VisibleFieldRegistry>(createVisibleFieldRegistry());
  const streamChapterFields = useCallback(
    async (ref: string, fields: Record<string, unknown>) => {
      const registry = visibleRegistryRef.current;
      const target = visibleTarget(projectId, "chapter", ref, "fields");
      if (!registry.has(target)) return null;
      return await registry.apply(target, fields);
    },
    [projectId],
  );
  const streamVolumeFields = useCallback(
    async (ref: string, fields: Record<string, unknown>) => {
      const registry = visibleRegistryRef.current;
      const target = visibleTarget(projectId, "volume", ref, "fields");
      if (!registry.has(target)) return null;
      return await registry.apply(target, fields);
    },
    [projectId],
  );
  const streamSettingsField = useCallback(
    async (stype: string, field: string, value: unknown, label?: string) => {
      const registry = visibleRegistryRef.current;
      // 01 题材目录卡＝theme+sub_genre 成对写；两格都可见才整卡播放动画。
      if (stype === "genre" && field === "catalog") {
        const one = (value ?? {}) as { theme?: string; sub_genre?: string };
        const theme = String(one.theme ?? "").trim();
        const sub = String(one.sub_genre ?? "").trim();
        const themeTarget = visibleTarget(projectId, "settings", "genre", "theme");
        if (!theme || !registry.has(themeTarget)) return null;
        await registry.apply(themeTarget, theme, { label });
        if (sub) {
          const subTarget = visibleTarget(projectId, "settings", "genre", "sub_genre");
          if (registry.has(subTarget)) await registry.apply(subTarget, sub, { label });
        }
        return `已写进 01 题材：${theme}${sub ? ` / ${sub}` : ""}。`;
      }
      const target = visibleTarget(projectId, "settings", stype, field);
      if (!registry.has(target)) return null;
      return await registry.apply(target, value, { label });
    },
    [projectId],
  );

  /** 文风批量可见呈现（draft_style 卡采纳后）：面板开着＝目标已注册。 */
  const streamStyleFields = useCallback(
    async (fields: Record<string, unknown>) => {
      const registry = visibleRegistryRef.current;
      const target = visibleTarget(projectId, "settings", "style", "fields");
      if (!registry.has(target)) return null;
      return await registry.apply(target, fields);
    },
    [projectId],
  );
  const presentationRegistry = useMemo(
    () =>
      createPresentationRegistry({
        streamSettingsField,
        streamStyleFields,
        streamChapterFields,
        streamVolumeFields,
      }),
    [
      streamSettingsField,
      streamStyleFields,
      streamChapterFields,
      streamVolumeFields,
    ],
  );
  // 采纳成功时目标页可能不在前台：不伪造成功也不丢；等该目标注册回来补播一次。
  const isPresentationTargetVisible = useCallback(
    (target: string) => {
      const registry = visibleRegistryRef.current;
      if (target === "style") {
        return registry.has(visibleTarget(projectId, "settings", "style", "fields"));
      }
      if (target === "genre.catalog") {
        return registry.has(visibleTarget(projectId, "settings", "genre", "theme"));
      }
      if (target.startsWith("character:")) {
        return registry.has(visibleTarget(projectId, "settings", "chars", "draft"));
      }
      if (target.startsWith("chapter:")) {
        return registry.has(
          visibleTarget(projectId, "chapter", target.slice("chapter:".length), "fields"),
        );
      }
      if (target.startsWith("volume:")) {
        return registry.has(
          visibleTarget(projectId, "volume", target.slice("volume:".length), "fields"),
        );
      }
      const dot = target.indexOf(".");
      if (dot > 0) {
        return registry.has(
          visibleTarget(
            projectId,
            "settings",
            target.slice(0, dot),
            target.slice(dot + 1),
          ),
        );
      }
      return false;
    },
    [projectId],
  );
  const pendingPresentationQueue = useMemo(
    () =>
      createPendingPresentationQueue(
        (effect) => presentationRegistry.play(effect),
        isPresentationTargetVisible,
      ),
    [presentationRegistry, isPresentationTargetVisible],
  );
  const playPresentation = useCallback(
    (effect: PresentationEffect) => pendingPresentationQueue.play(effect),
    [pendingPresentationQueue],
  );
  useEffect(() => {
    const registry = visibleRegistryRef.current;
    if (!registry.onChange) return;
    const off = registry.onChange(() => {
      void pendingPresentationQueue.replay();
    });
    return () => {
      off();
    };
  }, [pendingPresentationQueue]);

  const doProseStart = useCallback(() => {
    const pending = pendingStartRef.current;
    pendingStartRef.current = null;
    if (!pending) return;
    // 确认期间切了章：作废（否则旧章提示词/条目会清空重写新章——review P1）
    if (isForeignProsePlan({ chapter_ref: pending.chapterRef }, chapterRef)) {
      toast.info("章已经切走了——切回那一章再生成。");
      return;
    }
    setAiWriteSignal((n) => n + 1);
    proseRef.current?.startWriting(
      pending.prompt || undefined,
      pending.modelSelection,
      pending.extras,
    );
    pending.onStarted?.();
  }, [chapterRef]);

  /** 启动闸：已有正文先进确认弹窗（取消＝零副作用），确认后按待启动参数开流。
   *  forceConfirm＝方案卡服务端真值 has_existing_prose——右栏字数未就绪时也不能漏确认。 */
  const beginProseWrite = useCallback(
    (
      prompt?: string,
      extras?: ProseWriteExtras,
      modelSelection?: ModelSelection,
      onStarted?: () => void,
      forceConfirm = false,
    ) => {
      pendingStartRef.current = { prompt, extras, modelSelection, onStarted, chapterRef };
      if (needsProseReplaceConfirm(forceConfirm, railData?.wordCount)) {
        setShowRegenConfirm(true);
        return;
      }
      doProseStart();
    },
    [railData?.wordCount, chapterRef, doProseStart],
  );

  // 正文方案卡「开始生成」宿主桥：提示词与选中写法来自方案 payload；
  // 确认（已有正文时）与开流复用既有 beginProseWrite/doProseStart 链。
  const handleProsePlanStart = useCallback(
    (
      payload: Record<string, unknown>,
      onStarted?: () => void,
      modelSelection?: ModelSelection,
    ) => {
      if (railData?.archived) {
        toast.info("本章已归档 · 恢复编辑后可用");
        return;
      }
      if (isForeignProsePlan(payload, chapterRef)) {
        toast.info("这张方案卡是另一章的——先切回那一章再生成。");
        return;
      }
      const prompt = typeof payload.prompt === "string" ? payload.prompt : "";
      const picksRaw = Array.isArray(payload.picks) ? payload.picks : [];
      const kbPicks = picksRaw
        .filter(
          (p): p is Record<string, unknown> => p != null && typeof p === "object",
        )
        .filter((p) => typeof p.entry_id === "string" && p.entry_id)
        .map((p) => ({
          entry_id: p.entry_id as string,
          ...(typeof p.reason === "string" && p.reason ? { reason: p.reason } : {}),
        }));
      const modelSel =
        modelSelection &&
        typeof modelSelection.api_config_id === "string" &&
        modelSelection.api_config_id &&
        typeof modelSelection.model === "string" &&
        modelSelection.model
          ? modelSelection
          : undefined;
      beginProseWrite(
        prompt || undefined,
        { kbPicks },
        modelSel,
        onStarted,
        payload.has_existing_prose === true,
      );
    },
    [railData?.archived, chapterRef, beginProseWrite],
  );

  const runAiAction = useCallback(
    (action: AiAction) => {
      if (action.kind === "write") {
        // env 熔断直开路径（ASSISTANT_PROSE_FLOW=off）：无提示词覆盖，规则选块旧路
        beginProseWrite();
        return;
      }
    },
    [beginProseWrite],
  );

  const requestAi = useCallback(
    (action: AiAction) => {
      if (railData?.archived) {
        toast.info("本章已归档 · 恢复编辑后可用");
        return;
      }
      runAiAction(action);
    },
    [railData?.archived, runAiAction],
  );

  // PreviewView 挂载即调 onRefresh 且以它为 effect 依赖——内联箭头每次渲染都是
  // 新引用，会与 refresh→setVolumes→重渲染结成死循环（预览态每 ~9ms 打一次
  // GET /volumes）。必须 memo 住引用，只在 refresh 本身变化时才换新。
  const handleArchivesRefresh = useCallback(() => void refresh(), [refresh]);

  // ── 顶栏「本书偏好」：账户面板入口项（原全局 Navbar 挂点随行头归一迁入） ──
  const [showBookPrefs, setShowBookPrefs] = useState(false);
  // 助手人格/作家画像（c-writing-agent，boss 拍板 2026-11-15：入口收控制中心）
  const [showPersona, setShowPersona] = useState(false);
  const [showProfile, setShowProfile] = useState(false);

  // ── 顶栏主线定位（行头归一，book.html updateBarHere 同口径）：
  //    续写口径（用户拍板 09-16）＝「上次写到的章」优先（本机 last_write 会话），
  //    无记录回落「主线端点＝首个未归档章」（#383 frontier），再回落全归档的
  //    「待写」占位；卷面进度 = 该卷已归档/总章数。
  //    数据源 wb.volumes（数据总线 chapters/volumes 域即刷新）。
  const [lastWrite, setLastWrite] = useState<LastWriteSession | null>(() =>
    getLastWriteSession(id ?? ""),
  );
  const [resumeSignal, setResumeSignal] = useState<{
    ref: string;
    scroll: number;
    n: number;
  } | null>(null);

  interface HereTarget {
    ref: string;
    no: number;
    title: string;
    state: "draft" | "planned" | "pending";
    historical: boolean;
    writable: boolean;
    scroll: number;
    volNo: number;
    archivedN: number;
    total: number;
  }
  // 主线统计（下载成稿摘要用）：下载口径 = 有正文的章（后端装配只收 has_prose，
  // spec「空章跳过：下载摘要的章数等于有正文的章数」——与预览概览的全量口径不同源）
  const msStats = useMemo(
    () => ({
      chapters: volumes.reduce(
        (a, v) => a + v.chapters.filter((c) => c.has_prose ?? c.word_count > 0).length,
        0,
      ),
      words: volumes.reduce(
        (a, v) =>
          a +
          v.chapters
            .filter((c) => c.has_prose ?? c.word_count > 0)
            .reduce((b, c) => b + (c.word_count || 0), 0),
        0,
      ),
    }),
    [volumes],
  );

  const hereTarget = useMemo<HereTarget | null>(() => {
    type Ch = (typeof volumes)[number]["chapters"][number];
    type Hit = { v: (typeof volumes)[number]; c: Ch };
    type Pick = Hit & { pending: boolean };
    const findByRef = (ref: string): Hit | null => {
      const volName = `vol-${volNoOf(ref)}`;
      const chNo = chapterNoOf(ref);
      if (!volName || !chNo) return null;
      const v = volumes.find((x) => x.name === volName);
      const c = v?.chapters.find((x) => x.chapter === chNo);
      return v && c ? { v, c } : null;
    };
    let pick: Pick | null = null;
    let fromLastWrite = false;
    // 选中章的实时字数（railData）：树上 has_prose 只在归档/增删时刷新，
    // 正在写的章用它补判「草稿」
    const liveWords =
      selectedRef && railData && railData.wordCount > 0 ? selectedRef : null;
    // ① 上次写作会话的章仍「活着」（存在且未归档）→ 端点优先回到那里（#370）
    if (lastWrite) {
      const hit = findByRef(lastWrite.ref);
      if (hit && !hit.c.archived) {
        pick = { ...hit, pending: false };
        fromLastWrite = true;
      }
    }
    // ② 回落：主线上第一个未归档、非历史章（草稿/拟定）
    if (!pick) {
      for (const v of volumes) {
        for (const c of v.chapters) {
          if (!c.archived && !c.historical) {
            pick = { v, c, pending: false };
            break;
          }
        }
        if (pick) break;
      }
    }
    // ③ 全归档/全历史章：主线末端「待写」占位（不落库，续写时创建）
    if (!pick && volumes.length) {
      // 末卷可以是刚建的空卷：待写位仍落在这卷，不能因为有卷无章就整块隐藏 CTA。
      const last = volumes[volumes.length - 1];
      const no = (last.chapters[last.chapters.length - 1]?.chapter ?? 0) + 1;
      const globalNo = volumes.reduce((n, v) => n + v.chapters.length, 0) + 1;
      pick = {
        v: last,
        c: { chapter: no, global_no: globalNo, title: "待写", word_count: 0, status: "outline" },
        pending: true,
      };
    }
    if (!pick) return null;
    const volNo = Number((pick.v.name.match(/^vol-(\d+)$/) ?? [])[1] ?? 1);
    const no = pick.pending
      ? (pick.c.global_no ?? pick.c.chapter ?? 0)
      : (pick.c.global_no ?? pick.c.chapter ?? 0);
    const refNow = `${pick.v.name}-ch-${pick.pending ? "" : (pick.c.chapter ?? 0)}`;
    const draft =
      (!pick.pending && !!pick.c.has_prose) ||
      (!pick.pending && liveWords !== null && refNow === liveWords);
    return {
      ref: refNow,
      no,
      title: pick.pending ? "待写" : pick.c.title,
      state: pick.pending ? "pending" : draft ? "draft" : "planned",
      historical: !pick.pending && !!pick.c.historical,
      writable: true, // 端点章恒可写
      // 草稿端点＝上次写作章：续写仍回到上次退出前的滚动位置（#370 口径在端点内保留）
      scroll:
        fromLastWrite && lastWrite?.ref === refNow ? (lastWrite?.scroll ?? 0) : 0,
      volNo,
      archivedN: pick.v.chapters.filter((c) => c.archived).length,
      total: pick.v.chapters.length,
    };
  }, [volumes, lastWrite, selectedRef, railData]);

  const hasHistorical = volumes.some((v) =>
    v.chapters.some((c) => (c.origin ?? "authored") === "import"),
  );

  /** 主 CTA 的默认落点：不管 last_write 指向哪，永远取主线（跳过历史章）或 N+1。 */
  const frontierTarget = useMemo<HereTarget | null>(() => {
    for (const v of volumes) {
      for (const c of v.chapters) {
        if (!c.archived && (c.origin ?? "authored") !== "import") {
          const volNo = Number((v.name.match(/^vol-(\d+)$/) ?? [])[1] ?? 1);
          return {
            ref: `${v.name}-ch-${c.chapter}`,
            no: c.global_no ?? c.chapter,
            title: c.title,
            state: c.has_prose ? "draft" : "planned",
            historical: false,
            writable: true,
            scroll: 0,
            volNo,
            archivedN: v.chapters.filter((x) => x.archived).length,
            total: v.chapters.length,
          };
        }
      }
    }
    if (!volumes.length) return null;
    // 空末卷同样给待写位：章号 = 全书已有章数 + 1，卷号 = 末卷。
    const last = volumes[volumes.length - 1];
    const volNo = Number((last.name.match(/^vol-(\d+)$/) ?? [])[1] ?? 1);
    return {
      ref: `${last.name}-ch-`,
      no: volumes.reduce((n, v) => n + v.chapters.length, 0) + 1,
      title: "待写",
      state: "pending",
      historical: false,
      writable: true,
      scroll: 0,
      volNo,
      archivedN: last.chapters.filter((x) => x.archived).length,
      total: last.chapters.length,
    };
  }, [volumes]);
  // 顶栏「续写」可回上次编辑的历史章；主页主 CTA 始终回到主线/N+1。
  const homeTarget = hereTarget?.historical ? frontierTarget : hereTarget;

  const handleRevert = useCallback(
    async (ref: string) => {
      await revertToChapter(projectId, ref);
      await refresh();
      toast.success("已回退：之后的章节转入旧稿支线");
    },
    [projectId, refresh],
  );
  const handleRevertRef = useRef(handleRevert);
  handleRevertRef.current = handleRevert;
  const onRevert = useCallback(
    (ref: string) => void handleRevertRef.current(ref),
    [],  // 稳定引用：内部经 ref 取最新
  );

  const onResume = useCallback(async (target: HereTarget | null = hereTarget) => {
    if (!target) return;
    if (!guardedLeave()) return;
    // 「待写」占位章：先创建（prototype：新增一章＝拟定，先进章纲），再打开
    if (target.state === "pending") {
      const created = await createChapter(
        `第${cnNum(target.no)}章`,
        `vol-${target.volNo}`,
      );
      if (created) {
        focusNode(created);
        toast.info(`第 ${target.no} 章已创建，先进章纲`);
      }
      return;
    }
    // 已在该章时不再重设选中（省一次整链重渲染），只走恢复信号
    if (selectedRef !== target.ref) focusNode(target.ref);
    setResumeSignal((s) => ({
      ref: target.ref,
      scroll: target.scroll,
      n: (s?.n ?? 0) + 1,
    }));
  }, [hereTarget, guardedLeave, focusNode, selectedRef, createChapter]);

  const pct = hereTarget
    ? hereTarget.total > 0
      ? Math.round(Math.min(1, hereTarget.archivedN / hereTarget.total) * 100)
      : 0
    : 0;
  /** 「续写」按钮文案说明：顶栏与书主页卡同源（同判据、同 title） */
  const resumeTitle = hereTarget
    ? hereTarget.historical
      ? "打开这一章"
      : hereTarget.state === "draft"
        ? "回到上次退出前的位置"
        : hereTarget.state === "pending"
          ? "创建本章并开始写作"
          : "打开这一章的章纲"
    : "";
  const homeResumeTitle = homeTarget
    ? homeTarget.state === "draft"
      ? "回到上次退出前的位置"
      : homeTarget.state === "pending"
        ? "创建本章并开始写作"
        : "打开这一章的章纲"
    : "";

  // ── 空书起手（c-0vol0ch-empty-state）：零卷零章时给明确起点 ──────────────
  // 建卷两条入口（用户 2026-09-22 拍板）：
  //   ① 手动入口（各处「＋ 新增一卷」＋树头「＋」）→ 四问手写页，让作家填空，不分档位；
  //   ② AI 入口（右栏「规划第N卷（AI）」）→ 按档分流：付费＝三选一抽卡，免费＝四问页。
  /** 右栏「未选中」态数据（volume-plan-ai：卷的验证行单源；四格全书统计已退役） */
  const railIdle = useMemo(
    () => ({
      volumes,
      chapters: volumes.reduce((a, v) => a + v.chapters.length, 0),
    }),
    [volumes],
  );

  // ── 卷下拆章（c-chapter-plan-ai）：双路状态机挂壳层（中栏＝手写；右栏＝AI 三方向）──
  // 目标卷＝此刻的写作位上下文：选中卷用它；选中章用章所属卷；都没选（书主页）用末卷。
  // 打开时**钉住**（planVolRef）：否则左树点章会把 volumeSelId 置空，落点卡「继续拆下一章」
  // 会静默排进第 1 卷（拆章流程必须落回作者正在拆的那一卷）。
  const activeVolRef =
    volumeSelId ??
    (chapterRef ? `vol-${volNoOf(chapterRef)}` : null) ??
    wb.volumes[wb.volumes.length - 1]?.name ??
    "vol-1";
  const [planVolRef, setPlanVolRef] = useState<string | null>(null);
  const planTargetVolRef = planVolRef ?? activeVolRef;
  // 自检归 chapter-review（PRO 起，c-tier-gating-completion）：免费点「AI 看一眼」
  // 不发请求，走全局升级引导（member-block → UpgradeModal）
  const hasChapterReview = useFeature("chapter-review");
  const chapterPlan = useChapterPlan(
    projectId,
    Number(planTargetVolRef.replace("vol-", "")) || 1,
    planTargetVolRef,
    {
      hasChapterReview,
      onUpgrade: () =>
        window.dispatchEvent(
          new CustomEvent("member-block", { detail: { message: "章纲自检需开通 PRO——开通后 AI 帮你看这一章" } }),
        ),
    },
  );
  /** 拆章入口统一走这里：先把目标卷钉住，再开对应卡面 */
  const openChapterPlan = useCallback(
    (src: "manual" | "ai") => {
      setPlanVolRef(activeVolRef);
      if (src === "manual") chapterPlan.openManual();
      else chapterPlan.openAi();
    },
    [activeVolRef, chapterPlan],
  );
  /** 回改入口（spec 5.6）：左树 hover／派生视图行／落点卡三处共用同一张本章卡 */
  const openChapterEdit = useCallback(
    (ref: string) => {
      setPlanVolRef(`vol-${volNoOf(ref)}`);
      void chapterPlan.openEdit(ref);
    },
    [chapterPlan],
  );
  const closeChapterPlan = useCallback(() => {
    setPlanVolRef(null);
    chapterPlan.close();
  }, [chapterPlan]);
  /** 拆章弹窗「去节奏页签」：关窗→选中正在拆的那一卷→切「节奏」（c-pacing-effectiveness） */
  const [goPacingSeq, setGoPacingSeq] = useState(0);
  const goPacingFromPlan = useCallback(() => {
    const target = planTargetVolRef;
    closeChapterPlan();
    focusNode(target);
    setGoPacingSeq((n) => n + 1);
  }, [planTargetVolRef, closeChapterPlan, focusNode]);

  // ── 分卷规划（c-volume-antagonist 终版）：双路状态机挂壳层 ──
  const plan = useVolumePlan(projectId);
  const openPlanVolume = useCallback(
    (volNo: number) => {
      backfillFiredRef.current = false;
      track("plan_entry_open", { tier: isPro ? "pro" : "free" });
      plan.open(volNo, hasAiPlan);
    },
    [plan, isPro, hasAiPlan],
  );
  /** 手动建卷入口：加号一律进四问手写页（作家填空），AI 抽卡只在右栏 */
  const openPlanVolumeManual = useCallback(
    (volNo: number) => {
      backfillFiredRef.current = false;
      track("plan_entry_open", { tier: isPro ? "pro" : "free" });
      plan.open(volNo, isPro, "manual");
    },
    [plan, isPro],
  );
  const handleChapterUnsplit = useCallback(async () => {
    const l = chapterPlan.state.landed;
    if (!l) return;
    try {
      await api.delete(`/novels/${projectId}/chapters/${l.ref}`);
      toast.success("已撤销排上（章号可复用）");
      chapterPlan.consumeLanded();
      void refresh();
    } catch (e) {
      toast.error((e as { message?: string })?.message || "撤销失败");
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [chapterPlan, projectId]);

  const handleChapterAdopt = useCallback(async () => {
    const r = await chapterPlan.adopt();
    if (r.ok) {
      // 回执与实际动作一致：回改＝保存（没有新章），排上＝新章落列表（c-chapter-plan-guards）
      toast.success(
        r.mode === "edit" ? "已保存——这一章已更新" : "已排上（拟定）——先补章纲再写正文",
      );
      void refresh();
    } else if (r.error) {
      toast.error(r.error);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [chapterPlan]);
  const [autoCheck, setAutoCheck] = useState<{ ref: string; seq: number }>({ ref: "", seq: 0 });
  /** 自查条「展开全部」（P1-9：checks 逐条可读，不静默丢弃） */
  const [showChecks, setShowChecks] = useState(false);
  const handleSelectVolume = useCallback(
    (ref: string) => {
      if (!guardedLeave()) return;
      selectVolume(ref);
      setAutoCheck((s) => ({ ref, seq: s.seq + 1 }));
    },
    [selectVolume, guardedLeave],
  );

  const [backfill, setBackfill] = useState<{
    seq: number;
    draft: VolumeExpandDraft;
  } | null>(null);
  const backfillSeqRef = useRef(0);
  const landAfterSaveRef = useRef(false);
  const backfillFiredRef = useRef(false);

  /** 落库三件套：建/更卷（四问＋antagonist＋章数一次写入）＋伏笔入台账（查重） */
  const persistVolume = useCallback(
    async (volNo: number, draft: VolumeExpandDraft) => {
      const target = `vol-${volNo}`;
      const isNew = !volumes.some((v) => v.name === target);
      const title = draft.name?.trim() || `第${cnNum(volNo)}卷`;
      try {
        if (isNew) {
          await api.post(`/novels/${projectId}/volumes`, {
            title, summary: draft.summary, core_conflict: draft.conflict,
            ending: draft.ending, antagonist_type: draft.antagonist_type || null,
            antagonist_line: draft.antagonist_line, chapter_target: draft.chapter_target || null,
          });
        } else {
          await api.put(`/novels/${projectId}/volumes/${target}`, {
            summary: draft.summary, core_conflict: draft.conflict,
            ending: draft.ending, antagonist_type: draft.antagonist_type || null,
            antagonist_line: draft.antagonist_line, chapter_target: draft.chapter_target || null,
          });
        }
      } catch (e: unknown) {
        toast.error((e as { message?: string })?.message || "落卷失败，可重试");
        return false;
      }
      // 伏笔建议入台账（best-effort：失败不回滚卷，提示可补登记）
      const items = [...(draft.plants ?? []).map((d) => ({ description: d, planned_volume_no: volNo })),
                     ...(draft.reveals ?? []).map((d) => ({ description: "揭：" + d, planned_volume_no: volNo }))];
      if (items.length) {
        try {
          const r = (await api.post(`/novels/${projectId}/hooks/batch`, { items })) as {
            data?: { created?: Array<{ code: string }>; skipped?: Array<{ existing_code?: string }> };
          };
          const made = r?.data?.created?.length ?? 0;
          const dup = r?.data?.skipped?.filter((x) => x.existing_code).length ?? 0;
          if (made || dup) {
            toast.success(`第${cnNum(volNo)}卷「${title}」已生成 · ${made} 条伏笔入台账${dup ? ` · ${dup} 条与台账重复已对齐` : ""}`);
          } else {
            toast.success(`第${cnNum(volNo)}卷「${title}」已生成`);
          }
        } catch {
          toast.info(`第${cnNum(volNo)}卷已生成 · 伏笔建议登记失败——卷纲页可补登记`);
        }
      } else {
        toast.success(`第${cnNum(volNo)}卷「${title}」已生成`);
      }
      track("volume_saved", { vol_no: volNo, source: "ai" });
      void outline.refetchTree();
      void refresh();
      return true;
    },
    [projectId, volumes, outline, refresh],
  );

  /** 抽卡确认（付费路）：落库→清选中→落点卡＋自查条可关闭提示。
   *  落库失败（persistVolume 返 false）由 confirmCard 承接：不关弹窗、保留选中可重试
   *  （PRD §6），故此处只在成功时清选中。 */
  const handlePickConfirm = useCallback(
    async (card: VolumePlanCard) => {
      const volNo = plan.state.volNo;
      // 不置 landAfterSaveRef：本路径自己 clearSelection（卷页不挂载 → 该标志无人消费，
      // 留成 true 会让用户下一次在卷页点「保存」时被 handleVolumeSaved 弹出去）
      const ok = await plan.confirmCard(card, (draft) => persistVolume(volNo, draft));
      if (ok) clearSelection();
    },
    [plan, persistVolume, clearSelection],
  );

  /** 免费直建（四问手写页）：答多少建多少。in-flight 闸防双击双发（c-silent-data-guards） */
  const directCreatingRef = useRef(false);
  const [directCreating, setDirectCreating] = useState(false);
  const handleDirectCreate = useCallback(async () => {
    if (directCreatingRef.current) return;
    const a = plan.state.answers;
    const volNo = plan.state.volNo;
    // 同上：本路径自己 clearSelection，不置 landAfterSaveRef
    directCreatingRef.current = true;
    setDirectCreating(true);
    try {
      await api.post(`/novels/${projectId}/volumes`, {
        title: `第${cnNum(volNo)}卷`,
        summary: a.q1.trim(), core_conflict: a.conflict.trim(),
        ending: a.q4.trim(),
        antagonist_type: a.antagonist_type || null,
        antagonist_line: a.antagonist_line.trim(),
      });
      track("desk_manual_create", { vol_no: volNo });
      track("volume_saved", { vol_no: volNo, source: "manual" });
      plan.closeDesk(); // 成功后才关：失败时四问留在弹窗里可直接重试（P2-3）
      toast.success(`第${cnNum(volNo)}卷已建好——进卷纲可改，排第一章就能开写`);
      void outline.refetchTree();
      void refresh();
    } catch (e: unknown) {
      toast.error((e as { message?: string })?.message || "建卷失败，请重试");
      return;
    } finally {
      directCreatingRef.current = false;
      setDirectCreating(false);
    }
    clearSelection();
  }, [plan, projectId, outline, refresh, clearSelection]);

  /** 手写路回填 */
  const startBackfill = useCallback(
    (draft: VolumeExpandDraft) => {
      if (backfillFiredRef.current) return;
      backfillFiredRef.current = true;
      const volNo = plan.state.volNo;
      const target = `vol-${volNo}`;
      if (!volumes.some((v) => v.name === target)) {
        landAfterSaveRef.current = true;
        void (async () => {
          const ref = await createVolume(draft.name?.trim() || `第${cnNum(volNo)}卷`);
          if (!ref) {
            toast.error("建卷失败，请重试——卷纲草稿还留在规划台里");
            return;
          }
          void outline.refetchTree();
        })();
      } else if (selectedId !== target) {
        selectVolume(target);
      }
      backfillSeqRef.current += 1;
      setBackfill({ seq: backfillSeqRef.current, draft });
    },
    [plan.state.volNo, volumes, selectedId, focusNode, createVolume, outline],
  );
  const handlePlanBackfill = useCallback(() => {
    const payload = plan.takeAutoBackfill();
    plan.closeDesk();
    if (payload) startBackfill(payload.draft);
  }, [plan, startBackfill]);
  useEffect(() => {
    if (plan.state.deskOpen || plan.state.deskPhase !== "done") return;
    const payload = plan.takeAutoBackfill();
    if (payload) startBackfill(payload.draft);
  }, [plan.state.deskOpen, plan.state.deskPhase, plan, startBackfill]);
  const handleVolumeSaved = useCallback(() => {
    if (landAfterSaveRef.current) {
      landAfterSaveRef.current = false;
      clearSelection();
    }
  }, [clearSelection]);
  const nextVolNo = nextVolumeNo(volumes); // 最大卷号+1（勿用 length+1：删过中间卷会撞号）
  /** 「＋ 新增一章」：空书先垫第一卷（原型 firstVol 口径），再在主线末端排第一章 */
  const addFirstChapter = useCallback(async () => {
    const last = volumes[volumes.length - 1]?.name;
    if (!last) {
      const volRef = await createVolume(`第${cnNum(1)}卷`);
      if (!volRef) return;
      if (await createChapter(`第${cnNum(1)}章`, volRef)) {
        track("first_chapter_in_vol", { vol_no: 1 });
        toast.success("已垫好第一卷并排上第一章，先写章纲");
      }
      return;
    }
    await createChapter(`第${cnNum(1)}章`, last);
  }, [volumes, createVolume, createChapter]);
  /** 书主页卡「＋ 新增一章」：排到主线末端（末卷的下一章号；零卷回落到先垫第一卷） */
  const addChapterAtEnd = useCallback(async () => {
    const last = volumes[volumes.length - 1];
    if (!last) {
      await addFirstChapter();
      return;
    }
    const no = volumes.reduce((n, v) => n + v.chapters.length, 0) + 1;
    await createChapter(`第${cnNum(no)}章`, last.name);
  }, [volumes, createChapter, addFirstChapter]);

  const globalFirstIn = useCallback(
    (volName: string) => {
      const idx = volumes.findIndex((v) => v.name === volName);
      const before = idx < 0 ? volumes : volumes.slice(0, idx);
      return before.reduce((n, v) => n + v.chapters.length, 0) + 1;
    },
    [volumes],
  );

  // 落点卡（volume-plan-ai）：最后一卷就绪态——仅「从未排过章」；曾排过章的书
  // 删空后仍回选章引导（规格判据：localStorage 排章标记，e2e 钉死该口径）
  const totalChapters = railIdle.chapters;
  const everPlanned =
    totalChapters > 0 ||
    localStorage.getItem(`pref.book.${id}.ever_planned`) === "1";
  const lastVol = volumes[volumes.length - 1];
  const lastVolName = lastVol?.name ?? "vol-1";
  const lastVolNo = Number((lastVolName.match(/^vol-(\d+)$/) ?? [])[1] ?? 1);
  const lastVolTitle = lastVol?.title || `第${cnNum(lastVolNo)}卷`;
  /** 在指定卷排第一章（落点卡主入口） */
  const addFirstChapterIn = useCallback(
    async (volName: string) => {
      if (await createChapter(`第${cnNum(globalFirstIn(volName))}章`, volName)) {
        track("first_chapter_in_vol", { vol_no: lastVolNo });
        toast.success("第一章已排上，先写章纲");
      }
    },
    [createChapter, lastVolNo, globalFirstIn],
  );

  const hereBar = hereTarget ? (
    <>
      <p className="bh-k">当前主线</p>
      <span className="bh-rule" aria-hidden="true" />
      <p className="bh-t">
        <span className="n">第 {hereTarget.no} 章</span>
        {/* 默认名（序号形态）与端点占位「待写」不拼名称——占位已有 bh-tag 徽，避免「第 3 章待写 待写」 */}
        {hereTarget.state === "pending" ||
        isDefaultTitle("章", hereTarget.no, hereTarget.title)
          ? null
          : hereTarget.title}
      </p>
      {hereTarget.historical && <span className="bh-tag">原文</span>}
      {!hereTarget.historical && hereTarget.state === "draft" && (
        <span className="bh-tag bh-tag-live">草稿</span>
      )}
      {!hereTarget.historical && hereTarget.state === "planned" && <span className="bh-tag">拟定</span>}
      {hereTarget.state === "pending" && <span className="bh-tag">待写</span>}
      <div className="bh-prog">
        <span className="bh-vol">
          第{cnNum(hereTarget.volNo)}卷 · {hereTarget.archivedN}/{hereTarget.total}
        </span>
        <span className="prog-bar">
          <span style={{ width: `${pct}%` }} />
        </span>
      </div>
      <button
        className="btn btn-primary btn-sm"
        data-od-id="resume-cta"
        title={resumeTitle}
        onClick={() => void onResume()}
      >
        续写
      </button>
    </>
  ) : volumes.length === 0 ? (
    /* 状态零：空书（原型 hereBarHTML 空书分支）——还没有卷与章节，起手只有建第一卷 */
    <>
      <p className="bh-k">空书</p>
      <span className="bh-rule" aria-hidden="true" />
      <p className="bh-t">
        <span className="n">第 1 章</span>待写
      </p>
      <span className="bh-tag">未开始</span>
      <div className="bh-prog">
        <span className="bh-vol">还没有卷与章节</span>
      </div>
      <button
        className="btn btn-primary btn-sm"
        data-od-id="empty-add-vol"
        title="从一卷卷纲开始这本书"
        onClick={() => openPlanVolumeManual(nextVolNo)}
      >
        ＋ 新增一卷
      </button>
    </>
  ) : null;

  // assistant-conversation-timeline：当前页面 -> 助手 host 的唯一页面桥。
  // 设定 set:<panel>、写作 ch:<tab>、卷纲 vol 共用；页面回调/输入上下文/
  // 呈现端口只在这里汇合，Aui2Dock 不再接收逐页 props。
  const [hooksSelection, setHooksSelection] = useState<HooksSelection | null>(null);
  const assistantScope: ChatPageScope = {
    view,
    chapterRef,
    volumeSelId,
    emptyBook: volumes.length === 0,
    settingPanel: settingsPanel,
    chapterTab: railData?.tab,
    hooksSelection: railData?.tab === "hooks" ? hooksSelection : null,
  };
  const handleAssistantOpenAction = (action: string) => {
    // 富交互入口走既有链（spec：对话不吞弹窗）——与 ChatDock 同款分派
    if (action === "ai_write") requestAi({ kind: "write" });
    if (action === "zhuque" && chapterRef) void runZhuqueCheck(projectId, chapterRef);
    const rd = railData;
    if (action === "plot_draw") rd?.onPlotDraw?.();
    if (action === "cast_review") rd?.onCastReview?.();
    if (action === "simulate") rd?.onSimulate?.();
    if (action === "fill_gaps") rd?.onFillGaps?.();
    if (action === "conflict_check") rd?.onAiCheck?.("volume_conflict");
    if (action === "renwei") proseRef.current?.openRenweiCheck?.();
    if (action === "seam") proseRef.current?.openSeamWizard?.();
    if (action === "style_kb_fill") {
      // 文风面板富交互入口（c-style-dock-chips）：知识库勾选卡是面板内
      // 既有 UI——seq 信号下发 SettingsView，句柄 runAi 分发
      setStyleAi((n) => ({ seq: n.seq + 1, key: "kb" }));
    }
  };
  const handleAssistantEffects = (effects: AssistantPageEffect[]) => {
    // agent 写操作后的前端刷新（c-volume-tree-refresh 统一总线）：写侧
    // 只声明「哪类数据变了」，两套卷章树/章数据/设定面板/角色 stale
    // 各自订阅自刷（见下方 onDataChanged 订阅）。
    notifyDataChanged(effects.map((e) => e.domain as DataDomain));
  };
  const handleAssistantEffect = (ef: AssistantPageEffect) => {
    // 未接 write-effect adapter 的工具（如 add_chapter/add_volume）成功后后端
    // 发瞬态 assistant.effect(action=refresh, domain=chapters/volumes)；这里
    // 必须驱回统一数据总线，否则服务端已建章而工作台树保持旧快照。
    const refreshDomain = dataDomainForAssistantEffect(ef);
    if (refreshDomain) {
      notifyDataChanged([refreshDomain]);
      return;
    }
    // 圈字段（c-agent-field-point）：只有当前可见页面注册的 target 才闪。
    if (ef.action === "focus_field" && ef.domain === "ui" && ef.target) {
      const registry = visibleRegistryRef.current;
      const field = String(ef.target);
      const candidates = [
        chapterRef ? visibleTarget(projectId, "chapter", chapterRef, "focus") : "",
        volumeSelId ? visibleTarget(projectId, "volume", volumeSelId, "focus") : "",
        visibleTarget(projectId, "settings", "genre", "focus"),
        visibleTarget(projectId, "settings", "story", "focus"),
        visibleTarget(projectId, "settings", "world", "focus"),
      ];
      const hit = candidates.find((t) => t && registry.has(t));
      if (hit) void registry.apply(hit, field, { action: "focus" });
      return;
    }
    if (ef.action !== "navigate" || ef.domain !== "ui" || !ef.target) return;
    const target = String(ef.target);
    const TAB_KEYS = new Set(["og", "prose", "settings", "relations", "hooks", "actions"]);
    if (TAB_KEYS.has(target)) {
      if (view !== "workbench" || !chapterRef) return;
      setChatNav((n) => ({ seq: n.seq + 1, tab: target }));
      return;
    }
    const parts = target.split(":").filter(Boolean);
    const v = parts[0];
    if (v === "novels") {
      if (!guardedLeave()) return;
      if (settingsDirtyRef.current) {
        const ok = window.confirm(
          "当前设定有未保存的修改，离开将丢失这些修改。确定继续吗？",
        );
        if (!ok) return;
        settingsDirtyRef.current = false;
        setSettingsDirty(false);
      }
      navigate("/novels");
      return;
    }
    if (v === "settings") {
      goTab("advanced-settings");
      return;
    }
    if (v === "preview") {
      goTab("archives");
      return;
    }
    if (v === "workbench") {
      const ref = parts[1];
      const tab = parts[2];
      if (ref) {
        if (!guardedLeave()) return;
        focusNode(ref);
      } else if (view !== "workbench") {
        goTab("workbench");
      }
      if (tab) setChatNav((n) => ({ seq: n.seq + 1, tab }));
    }
  };
  const assistantPageBridge: AssistantPageBridge = {
    page: dockPage,
    scope: assistantScope,
    readInputContext: () => ({
      pageUnsaved: [
        ...(settingsDirty && view === "advanced-settings" ? ["设定面板"] : []),
        ...(volumeDirty ? ["卷纲"] : []),
        ...(railData?.dirty ?? []),
      ],
      ...(view === "workbench" && chapterRef ? { proseText: getPageProse() } : {}),
    }),
    ask: askAssistant,
    openAction: handleAssistantOpenAction,
    autoAsk,
    hostNotice: genNotice,
    onEffects: handleAssistantEffects,
    onEffect: handleAssistantEffect,
    presentation: {
      play: playPresentation,
      streamSettingsField,
      streamStyleFields,
      streamChapterFields,
      streamVolumeFields,
    },
    visibleRegistry: visibleRegistryRef.current,
  };
  return (
    <AssistantPageBridgeProvider value={assistantPageBridge}>
    <div className="wb">
      <WorkbenchBootProvider>
      {/* 应用栏（行头归一，storyline.html 口径）：logo 即返回 · 书名 · 题材 · 当前主线 · 账户 */}
      <header className="appbar appbar-wb">
        <Link className="logo" to="/novels" title="返回我的小说" data-od-id="appbar-logo">
          <span className="logo-mark">{BRAND.mark}</span>
          {BRAND.name}
        </Link>
        <span className="sep" />
        {nameDraft === null ? (
          <span
            className="novel-title serif"
            title="双击重命名"
            onDoubleClick={() => setNameDraft(project?.name ?? "")}
          >
            {project?.name ?? "…"}
          </span>
        ) : (
          <input
            className="input"
            style={{ width: 200, fontWeight: 600 }}
            value={nameDraft}
            autoFocus
            onChange={(e) => setNameDraft(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter") void commitRename();
              else if (e.key === "Escape") setNameDraft(null);
            }}
            onBlur={() => void commitRename()}
          />
        )}
        <span
          className={`genre-tag${project?.genre_label ? "" : " pending"}`}
          title={genreLabel}
        >
          {genreLabel}
        </span>
        <span className="sep" />
        <div className="bar-here" data-od-id="current-position">
          {hereBar}
        </div>
        {isLoggedIn() && (
          <AcctMenu
            onBookPrefs={() => setShowBookPrefs(true)}
            onAssistantPersona={() => setShowPersona(true)}
            onWriterProfile={() => setShowProfile(true)}
          />
        )}
        <PersonaModal
          open={showPersona && !!projectId}
          projectId={projectId ?? ""}
          onClose={() => setShowPersona(false)}
        />
        <ProfileModal
          open={showProfile && !!projectId}
          projectId={projectId ?? ""}
          onClose={() => setShowProfile(false)}
        />
        <BookPrefsModal
          open={showBookPrefs && !!projectId}
          onClose={() => setShowBookPrefs(false)}
          projectId={projectId}
        />
      </header>

      {/* 更新/到期提示条（c-update-strip-below-appbar）：壳层实例在 /novel/* 让位，
          书内改挂应用栏之下——顶栏恒在窗口顶端，不被提示条推走 */}
      <UpdateNotice />
      <ExpiryNoticeBar />

      {/* PRO 阶段催促子树：免费态整棵不渲染、零 phase-status 请求 */}
      <ProContainer>
        <ProPhaseSurface
          projectId={projectId}
          source={project?.source}
          onGoSettings={() => goTab("advanced-settings")}
          registerRefetch={registerPhaseRefetch}
          inSettings={view === "advanced-settings"}
        />
      </ProContainer>

      {/* 书内模块导航：设定 / 写作 / 预览（默认写作） */}
      <nav className="modnav">
        <button
          className={`mtab${view === "advanced-settings" ? " on" : ""}`}
          onClick={() => goTab("advanced-settings")}
        >
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" width="15" height="15">
            <path d="M12 20h9M16.5 3.5a2.1 2.1 0 013 3L7 19l-4 1 1-4L16.5 3.5z" />
          </svg>
          设定 <span className="cnt">{settingsDone}/{SETTINGS_TOTAL}</span>
        </button>
        <button
          className={`mtab${view === "workbench" ? " on" : ""}`}
          onClick={() => goTab("workbench")}
        >
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" width="15" height="15">
            <path d="M4 6h16M4 12h16M4 18h10" />
          </svg>
          写作{" "}
          <span className="cnt">
            {outline.confirmedCount}/{outline.totalChapters} 章纲
          </span>
        </button>
        <button
          className={`mtab${view === "archives" ? " on" : ""}`}
          onClick={() => goTab("archives")}
        >
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" width="15" height="15">
            <path d="M2 12s3.5-6 10-6 10 6 10 6-3.5 6-10 6S2 12 2 12z" />
            <circle cx="12" cy="12" r="2.5" />
          </svg>
          预览
        </button>
        <button
          className={`mtab${view === "knowledge" ? " on" : ""}`}
          onClick={() => goTab("knowledge")}
        >
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" width="15" height="15">
            <path d="M4 19.5A2.5 2.5 0 016.5 17H20M4 19.5A2.5 2.5 0 006.5 22H20V2H6.5A2.5 2.5 0 004 4.5z" />
          </svg>
          本书知识
        </button>
        <span className="spacer" />
        <span className="side">{sideText}</span>
      </nav>
      <div className="wb-split">
        <div className="wb-main">

      {/* 写作：three-col 常驻挂载（.view.on 切换，正文脏状态/流式现场不丢） */}
      <div className={`view three-col${view === "workbench" ? " on" : ""}`}>
        {/* 生成中树锁定（c-prose-stream-guard）：捕获层拦一切树内点击（切章/切卷/
            行内新建改名删除都会摧毁流式现场），置灰＋title 指路「停止」；出口＝页签行徽章上的「停止」 */}
        <aside
          className={`col-tree${volumes.length === 0 ? " empty-book" : ""}${aiState.streaming || chatStreaming ? " ai-lock" : ""}`}
          title={aiState.streaming || chatStreaming ? "生成中 · 点「停止」后再切换" : undefined}
          onClickCapture={(e) => {
            if (!aiState.streaming && !chatStreaming) return;
            const t = e.target as HTMLElement;
            if (!t.closest("button, .vol-head, .ch")) return;
            e.preventDefault();
            e.stopPropagation();
            toast.info("生成中 · 点「停止」后再切换");
          }}
        >
          <OutlineTree
            wb={wb}
            outline={outline}
            projectId={projectId}
            guardedLeave={guardedLeave}
            // 选中章的实时字数（store 上抛）：删除盘点取 live 数——树的 word_count
            // 只在归档/建删节点时刷新，刚写完就删会用旧值漏报「正文 N 字」
            liveWords={
              chapterRef && railData
                ? { ref: chapterRef, words: railData.wordCount }
                : null
            }
            onAddVolume={() => openPlanVolumeManual(nextVolNo)}
            onAddChapter={() => void addFirstChapter()}
            onEditChapter={openChapterEdit}
          />
        </aside>

        <main className="col-middle">
          {chapterPlan.state.landed ? (
            <div className="e-empty" data-testid="chapter-landing-card">
              <p className="be-k">
                「{chapterPlan.state.landed.title}」已排上（拟定）
              </p>
              <p className="be-desc">
                已带入 {chapterPlan.state.landed.brought} 项
                {chapterPlan.state.landed.items.length > 0 &&
                  `：${chapterPlan.state.landed.items.join("、")}`}
                ；下一章的进场会自动接本章结尾。
                还差 2 项才能开写：必须完成的变化、主情绪。
              </p>
              <p className="be-acts">
                <button
                  className="btn btn-primary"
                  data-testid="chapter-landing-outline"
                  onClick={() => {
                    const l = chapterPlan.consumeLanded();
                    if (l) handleChapterJump(l.ref);
                  }}
                >
                  补这 2 项，开始写
                </button>
                <button
                  className="btn btn-secondary"
                  data-testid="chapter-landing-next"
                  onClick={() => {
                    chapterPlan.consumeLanded();
                    openChapterPlan("manual");
                  }}
                >
                  继续拆下一章
                </button>
                <button
                  className="btn btn-ghost"
                  data-testid="chapter-landing-edit"
                  onClick={() => {
                    const l = chapterPlan.consumeLanded();
                    if (l) openChapterEdit(l.ref);
                  }}
                >
                  改这一章
                </button>
                <button
                  className="btn btn-ghost"
                  data-testid="chapter-landing-unsplit"
                  onClick={() => void handleChapterUnsplit()}
                >
                  撤销排上
                </button>
              </p>
            </div>
          ) : chapterRef ? (
            <ChapterWorkspace
              projectId={projectId}
              chapterRef={chapterRef}
              outline={outline}
              wb={wb}
              isPro={isPro}
              proseRef={proseRef}
              aiState={aiState}
              onAIStateChange={setAIState}
              bookWords={bookWords}
              onRailData={setRailData}
              onAskAssistant={askAssistant}
              onHooksSelectionChange={setHooksSelection}
              onWriteProgress={setLastWrite}
              resumeSignal={resumeSignal ?? undefined}
              chatRefreshSeq={chatRefreshSeq}
              onRevert={onRevert}
              onTreeRefresh={refresh}
              aiWriteSignal={aiWriteSignal}
              chatNavSeq={chatNav.seq}
              chatNavTab={chatNav.tab}
              onProseError={pushProseError}
            />
          ) : volumeSelId ? (
            <VolumeWorkspace
              projectId={projectId}
              volumeRef={volumeSelId}
              wb={wb}
              onGoChapter={handleChapterJump}
              onVolumeMutated={() => void refresh()}
              onDirtyChange={handleVolumeDirty}
              onRailData={handleVolumeRail}
              onSplitManual={() => openChapterPlan("manual")}
              onEditChapter={openChapterEdit}
              outlineSeq={goOutlineSeq}
              pacingJumpSeq={goPacingSeq}
              backfill={backfill}
              onSaved={handleVolumeSaved}
              writeRefreshSeq={volumeWriteRefreshSeq}
            />
          ) : (
            <div className="col-panel">
              {volumes.length === 0 ? (
                /* 空书起手卡（作家口径）：自己动手双入口；AI 入口只在右栏 */
                <div className="e-empty" data-od-id="book-empty">
                  <p className="be-mark">设定 {settingsDone}/{SETTINGS_TOTAL} 已确认</p>
                  <p className="be-k">这本书怎么开始？</p>
                  <p className="be-t">
                    自己动手：先建一卷、排上第一章就能开写；想让 AI
                    按主线拆分卷，用右侧的 AI 助手。
                  </p>
                  <p className="be-acts">
                    <button
                      className="btn btn-primary"
                      data-od-id="empty-cta-vol"
                      onClick={() => openPlanVolumeManual(nextVolNo)}
                    >
                      ＋ 新增一卷
                    </button>
                    <button
                      className="btn btn-secondary"
                      data-od-id="empty-cta-ch"
                      disabled={wb.creating}
                      onClick={() => void addFirstChapter()}
                    >
                      ＋ 新增一章
                    </button>
                  </p>
                </div>
              ) : totalChapters === 0 && !everPlanned ? (
                /* 落点卡（volume-plan-ai）：有卷从未排章——规划完卷落这里 */
                <div className="e-empty" data-testid="landing-card">
                  <p className="be-mark">
                    第{lastVolNo}卷 · {lastVolTitle} 已就绪
                  </p>
                  <p className="be-k">开始写第一章？</p>
                  <p className="be-t">点左栏的卷排第一章；卷纲随时能回来改。</p>
                  <p className="be-acts">
                    <button
                      className="btn btn-primary"
                      data-testid="landing-add-chapter"
                      disabled={wb.creating}
                      onClick={() => void addFirstChapterIn(lastVolName)}
                    >
                      ＋ 在本卷排第一章
                    </button>
                    <button
                      className="btn btn-secondary"
                      data-testid="landing-open-outline"
                      onClick={() => selectVolume(lastVolName)}
                    >
                      看第{lastVolNo}卷的卷纲
                    </button>
                    <button
                      className="btn btn-secondary"
                      data-testid="landing-add-volume"
                      onClick={() => openPlanVolumeManual(nextVolNo)}
                    >
                      ＋ 新增一卷
                    </button>
                  </p>
                </div>
              ) : (
                /* 书主页卡（页签回默认主页）：有章时的默认落点——进度眉标＋续写＋建书双入口
                   四档角色与同容器另两态一致：be-mark 眉标 / be-k 主句 / be-t 说明 / be-acts 动作 */
                <div className="e-empty" data-testid="write-home">
                  <p className="be-mark" data-testid="home-progress">
                    {volumes.length} 卷 · {totalChapters} 章 · 已归档 {archivedTotal} 章 · 共{" "}
                    {bookWords.toLocaleString("zh-CN")} 字
                  </p>
                  {homeTarget ? (
                    <p className="be-k">
                      {homeTarget.state === "pending" && hasHistorical
                        ? `开始写第 ${homeTarget.no} 章`
                        : `接着写第 ${homeTarget.no} 章？`}
                      {/* 「待写」是端点占位不是章名，不拼进问句（顶栏同款口径） */}
                      {homeTarget.state === "pending" ||
                      isDefaultTitle("章", homeTarget.no, homeTarget.title)
                        ? null
                        : homeTarget.title}
                    </p>
                  ) : (
                    <p className="be-k">这本书怎么继续？</p>
                  )}
                  {homeTarget?.state === "pending" && hasHistorical && (
                    <p className="be-t" data-testid="import-next-checklist">
                      写第 {homeTarget.no} 章前，先补主线与当前卷卷纲；不补也能先写正文。
                    </p>
                  )}
                  <p className="be-t">
                    在左侧目录里选一章，上面一行页签会展开它的章纲、正文、提示词、设定与关系伏笔，重写与回退收在「操作」页签里。
                  </p>
                  <p className="be-acts">
                    {homeTarget && (
                      <button
                        className="btn btn-primary"
                        data-testid="home-resume"
                        title={homeResumeTitle}
                        onClick={() => void onResume(homeTarget)}
                      >
                        {homeTarget.state === "pending" && hasHistorical
                          ? `开始写第 ${homeTarget.no} 章`
                          : "续写"}
                      </button>
                    )}
                    <button
                      className="btn btn-secondary"
                      data-testid="home-settings"
                      onClick={() => goTab("advanced-settings")}
                    >
                      去核对设定
                    </button>
                    <button
                      className="btn btn-secondary"
                      data-testid="home-add-volume"
                      onClick={() => openPlanVolumeManual(nextVolNo)}
                    >
                      ＋ 新增一卷
                    </button>
                    <button
                      className="btn btn-secondary"
                      data-testid="home-add-chapter"
                      disabled={wb.creating}
                      onClick={() => void addChapterAtEnd()}
                    >
                      ＋ 新增一章
                    </button>
                  </p>
                </div>
              )}
            </div>
          )}
        </main>

      </div>

      {/* 设定：two-col（SettingsView 复刻 #viewSettings） */}
      {view === "advanced-settings" && (
        <SettingsView
          projectId={projectId}
          initialPanel={wb.viewPayload?.panel as string | undefined}
          onPanelChange={setSettingsPanel}
          /** 重复点「设定」回默认面板的信号（页签回默认主页） */
          homeSeq={settingsHomeSeq}
          settingsStatus={settingsStatus}
          confirmedStatus={confirmedStatus}
          charStale={charStale}
          onRefreshConfirmState={refreshCharStale}
          confirmSetting={handleConfirmSetting}
          onDirtyChange={handleSettingsDirty}
          onGoWrite={() => goTab("workbench")}
          novelName={project?.name ?? ""}
          onAskAssistant={askAssistant}
          refreshSeq={settingsRefreshSeq}
          refreshNote={settingsRefreshNote}
          onRefreshNoteSeen={() => setSettingsRefreshNote(false)}
          styleAi={styleAi}
          onOpenWriterProfile={() => setShowProfile(true)}
        />
      )}
      {view !== "advanced-settings" && (
        // 草稿覆盖提示是浮层，绝不能作为 .wb-main（flex）的普通子项：否则会挤占
        // 写作视图宽度，把章纲/正文列压成一条。设定页的提示仍在面板脚部内联显示。
        <div className="draft-coverage-layer">
          <DraftCoveragePrompt />
        </div>
      )}
      {/* 预览：三栏阅读器（preview-reader，c-preview-reader） */}
      {view === "archives" && (
        <PreviewView
          projectId={projectId}
          volumes={volumes}
          /** 定档一律首章：不继承写作页当前章（页签回默认主页）；重复点「预览」回首章 */
          homeSeq={previewHomeSeq}
          onRefresh={handleArchivesRefresh}
          onGoWrite={() => goTab("workbench")}
          onDownload={() => setShowDownload(true)}
        />
      )}
      {view === "knowledge" && (
        <BookKnowledgeView
          projectId={projectId}
          onOpenSettings={(panel) => goTab("advanced-settings", { panel })}
        />
      )}
      </div>

        <aside
          className={`col-ai${assistantOpen ? " as-open" : ""}${assistantNarrow ? " as-drawer" : ""}${assistantOff ? " as-off" : ""}`}
        >
          <AuiErrorBoundary>
          <Aui2Dock
            projectId={projectId}
            onUpgrade={onUpgrade}
            onCloseDrawer={assistantNarrow ? () => setAssistantOpen(false) : undefined}
            onProsePlanStart={handleProsePlanStart}
            onStreamingChange={(v) => {
              // 流式存活上抛（树锁定守卫；Aui2 契约与 ChatDock 同款）
              chatStreamingRef.current = v;
              setChatStreaming(v);
            }}
          />
          </AuiErrorBoundary>
        </aside>
      </div>
        {assistantNarrow && !assistantOpen && !assistantOff && (
          <button
            type="button"
            className="assistant-fab"
            data-testid="assistant-fab"
            aria-label="打开写作助手"
            onClick={() => setAssistantOpen(true)}
          >
            助
          </button>
        )}
        {assistantNarrow && assistantOpen && !assistantOff && (
          <button
            type="button"
            className="as-backdrop"
            data-testid="assistant-backdrop"
            aria-label="关闭写作助手"
            onClick={() => setAssistantOpen(false)}
          />
        )}

      {/* 下载成稿（manuscript-download）：弹层在壳层，跨视图轮询保活 */}
      <ManuscriptDownloadModal
        open={showDownload}
        onClose={() => setShowDownload(false)}
        projectId={projectId}
        bookName={project?.name ?? ""}
        stats={msStats}
      />

      {/* 分卷规划双路（c-volume-antagonist）：抽卡（付费默认）＋四问手写页——状态在壳层 */}
      <PickCardsModal
        projectId={projectId}
        plan={plan}
        onConfirm={(card) => void handlePickConfirm(card)}
        onToDesk={plan.toDesk}
        onClose={plan.closePick}
      />
      <VolumePlanModal
        projectId={projectId}
        plan={plan}
        hasAiPlan={hasAiPlan}
        onUpgrade={onUpgrade}
        onDirectCreate={() => void handleDirectCreate()}
        creating={directCreating}
        onBackfill={handlePlanBackfill}
        onClose={plan.closeDesk}
        onGoSettings={() => goTab("advanced-settings")}
      />

      {/* 卷下拆章（c-chapter-plan-ai）：弹窗＋落点卡（关窗后中栏呈现） */}
      <ChapterPlanModal
        plan={chapterPlan}
        onAdopt={() => void handleChapterAdopt()}
        onClose={closeChapterPlan}
        onGoPacing={goPacingFromPlan}
      />
      {/* 抽卡确认结果：自查条可关闭提示（落点卡已由 clearSelection 承接）。
          checks **逐条可读**（P1-9：只给第一条前 30 字＝静默丢弃其余）——「展开全部」就地看。 */}
      {(() => {
        const r = plan.state.confirmResult;
        if (!r) return null;
        const checks = r.draft.checks;
        return (
          <div className="selfcheck-toast" data-testid="confirm-checks">
            <span>
              AI 自查 {checks.length} 条 ·{" "}
              {checks[0]?.slice(0, 30) ?? "无"}
              {checks.length > 1 ? "…" : ""}
            </span>
            {checks.length > 1 && (
              <button
                className="btn btn-ghost btn-sm"
                data-testid="confirm-checks-all"
                onClick={() => setShowChecks((v) => !v)}
              >
                {showChecks ? "收起" : "展开全部"}
              </button>
            )}
            <button
              className="btn btn-ghost btn-sm"
              onClick={() => {
                setShowChecks(false); // 复位：下一次确认不该自动展开（P3）
                plan.consumeConfirm();
              }}
            >
              知道了
            </button>
          </div>
        );
      })()}
      {showChecks && plan.state.confirmResult && (
        <div className="selfcheck-list" data-testid="confirm-checks-list">
          <ol>
            {plan.state.confirmResult.draft.checks.map((c, i) => (
              <li key={i}>{c}</li>
            ))}
          </ol>
        </div>
      )}


      {/* 弹窗群：升级引导 / 重新生成确认（c-prose-regen-replace）——AI 提示词弹窗
          随 c-agent-dialog-prose 退役：方案卡在对话框里承担预览确认 */}
      <UpgradeModal open={showUpgrade} required={upgradeRequired} onClose={() => { setShowUpgrade(false); setUpgradeRequired(undefined); }} />
      <RegenConfirmModal
        open={showRegenConfirm}
        onClose={() => setShowRegenConfirm(false)}
        onConfirm={() => doProseStart()}
        words={railData?.wordCount ?? 0}
      />
      </WorkbenchBootProvider>
    </div>
    </AssistantPageBridgeProvider>
  );
}

// ---------------------------------------------------------------------------
// ProPhaseSurface — PRO 阶段催促子树（免费态不挂载 → useNovelState 零请求）
// ---------------------------------------------------------------------------

function ProPhaseSurface({
  projectId,
  source,
  onGoSettings,
  registerRefetch,
  inSettings,
}: {
  projectId: string;
  source: string | undefined;
  onGoSettings: () => void;
  registerRefetch: (fn: () => void) => void;
  /** 当前是否已在设定页（空书默认落设定 → 不再叠「开始设定」引导卡）。 */
  inSettings: boolean;
}) {
  const { phaseStatus, refetch } = useNovelState(projectId || undefined);

  useEffect(() => {
    registerRefetch(refetch);
    return () => registerRefetch(() => {});
  }, [refetch, registerRefetch]);

  const [onboardingDismissed, setOnboardingDismissed] = useState(() => {
    if (!projectId) return true;
    return localStorage.getItem(`onboarding-dismissed-${projectId}`) === "true";
  });
  const handleDismissOnboarding = useCallback(() => {
    if (!projectId) return;
    setOnboardingDismissed(true);
    localStorage.setItem(`onboarding-dismissed-${projectId}`, "true");
  }, [projectId]);

  const allPhasesPending =
    phaseStatus !== null && Object.values(phaseStatus).every((s) => s === "pending");
  // 已在设定页时不叠引导卡（卡片唯一作用是把人送到设定；空书已默认落设定）
  const showOnboarding = allPhasesPending && !onboardingDismissed && !inSettings;

  return (
    <>
      {showOnboarding && (
        <OnboardingCard
          novelId={projectId}
          source={(source as "ai" | "manual" | "import") ?? "manual"}
          variant={source === "import" ? "imported-novel" : "empty-novel"}
          onDismiss={handleDismissOnboarding}
          onStart={() => {
            handleDismissOnboarding();
            onGoSettings();
          }}
        />
      )}
    </>
  );
}
