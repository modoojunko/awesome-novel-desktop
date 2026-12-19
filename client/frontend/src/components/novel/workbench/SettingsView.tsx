// 设定视图（book.html #viewSettings 复刻，PR4）：
//   two-col = 左栏（tree-head 设定·6 项 + settings-progress n/6 进度条
//   + 8 导航项 done/empty 两态徽标 + 可后补 tag + tree-foot 口径注）
//   + 右面板（panel-head/badge/desc/panelBody + panel-foot 确认完成）。
// 六项计数与后端 READINESS_KEYS 同源（c-hooks-out-of-settings 起伏笔出列）；
// 模型设定为**第 00 项工具项**（用户 2026-09-10 指定排在最前）：恒 done、无确认按钮、
// 不参与进度（ADJUSTMENTS #4）。
// 产品扩展（ADJUSTMENTS #9）：已确认面板的按钮转「保存修改」——设计稿 done 态
// 无落库入口，保留产品「改完随时存」能力；确认流程沿 gap3（先 save 再 confirm）。
// 例外（c-chars-confirm-scope）：自动保存制面板（角色/伏笔）的改动即时落库，已确认态
// 按钮与回执走「重新确认 / 已重新确认」；角色页脚提示＝整项口径的缺口摘要（按档位），
// 数据由 CharacterManager 经 onGateHintChange 上抛（列表载入前报 null → 回落通用 note）。
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, forwardRef, useImperativeHandle } from "react";
import { api } from "@/lib/api";
import ImportNotice from "./ImportNotice";
import { DataEnter } from "./DataEnter";
import { toast } from "@/lib/toast";
import { useDirtyState } from "@/hooks/useDirtyState";
import { FieldNotVisibleError, useAssistantFieldFill } from "@/hooks/useAssistantFieldFill";
import { FillAbortedError } from "@/lib/assistantFill";
import {
  visibleTarget,
  type VisibleFieldRegistry,
} from "@/lib/visibleFieldRegistry";
import { useAssistantPageBridge } from "@/lib/assistantSync/assistantPageBridge";
import { revealAndFlashField } from "@/lib/fieldFocus";
import { type SettingSaveHandle } from "@/components/novel/settings/FormField";
import WorldSettingPanel from "@/components/novel/settings/world/WorldSettingPanel";
import type { WorldPanelHandle } from "@/components/novel/settings/world/WorldSettingPanel";
import StyleSettingForm, { type StylePanelHandle } from "@/components/novel/settings/StyleSettingForm";
import ImportChoiceModal from "@/components/novel/settings/ImportChoiceModal";
import { kbApi } from "@/lib/kbApi";
import { clearAllLocalDraftSnapshots } from "@/lib/localDraftSnapshots";
import KbSourceStrip from "@/components/novel/settings/KbSourceStrip";
import { type CharAiCtx } from "@/lib/characterModel";
import CharacterManager, { type CharGateHint } from "@/components/novel/settings/CharacterManager";
import { charactersApi } from "@/lib/charactersApi";
import ModelSettingForm from "@/components/novel/settings/ModelSettingForm";
import StoryArcForm, { type ArcFormHandle, type ArcAiAction } from "@/components/novel/settings/StoryArcForm";
import { useStoryArc } from "@/components/novel/settings/useStoryArc";
import GenreSettingForm, {
  type GenreHandle,
  type GenreAiField,
} from "@/components/novel/settings/GenreSettingForm";
import { INTRO_SEGMENTS, INTRO_FORMULA, DONT_DO, INTRO_MAX_LEN } from "@/lib/introTemplate";
import { GENRE_DEFINITION } from "@/lib/genreVocab";
import { useModelStatus } from "@/hooks/useModelStatus";
import { upgradeHintOf } from "@/lib/features";
import type { AiState } from "@/types/api-config";
import {
  ChangeReceiptBar,
  RestoreHint,
  type ChangeReceiptState,
} from "@/components/novel/settings/ChangeReceipt";
type IntroAiAction = "introspect" | "fill" | "polish" | "draft";

// ── 面板注册表（顺序/命名与原型 navItems 一致；settingsKey 对后端口径）──
// 顺序＝用户 2026-10-26 拍板「作家写小说，先定题材，才想如何写简介」：00 模型设定
// （工具项，见下方树内单列）→ 01 题材 → 02 简介 → 03 世界 → 04 角色 → 05 主线 →
// 06 文风（翻转 2026-09-10 的简介在前；c-genre-first-order）。
// 这一序同时决定「确认即前进」的推进顺序（nextPanel 按本数组取下一项）；
// banned-words-into-style：08 禁用词句退役——禁用词/句式规则并入文风硬约束区。
// c-hooks-out-of-settings：07 伏笔退役——卡整体迁写作台章内「伏笔」页签
// （HooksLedgerPanel），开书不再催填；readiness/确认集随单一来源收窄 6 项。
const SETTINGS_ITEMS = [
  { k: "genre", name: "题材", settingsKey: "genre", canDefer: false },
  { k: "intro", name: "简介", settingsKey: "synopsis", canDefer: false },
  { k: "world", name: "世界", settingsKey: "world", canDefer: true },
  { k: "chars", name: "角色", settingsKey: "characters", canDefer: true },
  { k: "arc", name: "主线", settingsKey: "story-arc", canDefer: true },
  { k: "style", name: "文风", settingsKey: "style", canDefer: false },
] as const;

const DESCS: Record<string, string> = {
  genre: GENRE_DEFINITION,
  intro: "让读者（和 AI）知道这是一个怎样的故事。",
  arc: "比简介更全地说清这本书从头到尾讲什么、结局是什么——不填也不拦写作，直接开写都行。",
  world: "世界是 AI 写章时的物理法则——能做什么、不能做什么、付什么代价，都从这里读。",
  style: "文字文风管身份与红线（免费，继承题材），量化参数管数字手感（会员·蒸馏）。",
  chars:
    "AI 写每一章，都要靠这里知道「谁在场、谁想干什么」。主角必立——从称呼和一句话人设写起；配角、反派把认知内核填全，路人只留基础档案。人物关系只记「他怎么看别人」：一段一句，同一对方一条。",
};

const BADGE_DONE = "ok";
const BADGE_EMPTY = "empty";
const CHECK_PATH = "M5 13l4 4L19 7";
/** 自动保存制面板（c-chars-confirm-scope）：字段改动即时落库，「保存」对它名不副实——
 *  已确认态的主按钮做的是重新跑门禁，故文案走「重新确认」；表单制面板不变。
 *  （foreshadow 退役：维护区随卡迁出设定域，见 HooksLedgerPanel。） */
const AUTO_SAVE_PANELS = new Set(["chars"]);

function BadgeIcon({ ok }: { ok?: boolean }) {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2">
      {ok ? <path d={CHECK_PATH} /> : <circle cx="12" cy="12" r="5" />}
    </svg>
  );
}

export interface SettingsViewProps {
  projectId: string;
  initialPanel?: string;
  /** 当前面板上抛（c-writing-agent：右栏 dock 的每页注册制 scope） */
  onPanelChange?: (panel: string) => void;
  /** 页签回默认主页：值变化＝把面板拨回默认项（第一项「题材」）；脏表单由外壳先确认 */
  homeSeq?: number;
  settingsStatus: Record<string, boolean> | null;
  /** 角色项"内容有变"（character-settings-v2）：确认存档与当前内容指纹不一致 */
  charStale?: boolean;
  /** 重取确认存档状态（c-chars-stale-reconfirm）：角色面板数据刷新后与重新确认成功后调用，
   *  让徽标/页脚当场说真话（不再要求刷新页面） */
  onRefreshConfirmState?: () => void;
  confirmedStatus?: Record<string, boolean> | null;
  confirmSetting: (type: string) => Promise<boolean>;
  onDirtyChange?: (dirty: boolean) => void;
  /** 设定全部完成后「去写作」出口（切工作台写作视图）。 */
  onGoWrite?: () => void;
  /** 本书书名——简介 AI 入参 title 的来源（tasks 3.5 钉死）。 */
  novelName?: string;
  /** 面板「让助手办」分派（c-agent-panel-consolidate）：消息直发 dock */
  onAskAssistant: (message: string) => void;
  /** 采纳写回后的面板刷新信号（dirty 守卫在宿主侧——干净才递增）；note＝有未保存修改未刷新 */
  refreshSeq?: number;
  refreshNote?: boolean;
  onRefreshNoteSeen?: () => void;
  /** 简介采纳流式写回（c-agent-visible-page-fill）：当前是简介面板且已加载时注册
   *  story:synopsis 目标；其余面板/未加载不注册——dock 采纳卡回落后台写回。 */
  visibleRegistry?: VisibleFieldRegistry;
  /** 文风面板 AI 分发（c-style-dock-chips）：dock open 芯片 → 面板句柄 runAi。
   *  seq 变更即派发一次（homeSeq 同款信号协议）；面板不在文风时空操作。 */
  styleAi?: { seq: number; key: string };
  /** 写作记忆面板里打开控制中心 › 作家画像（画像管理弹窗）。 */
  onOpenWriterProfile?: () => void;
}

/** 旧面板键 → 新面板键（外部 jump 载荷兼容）；默认＝设定首项「题材」（c-genre-first-order） */
function normalizePanel(v: string | undefined): string {
  const map: Record<string, string> = {
    genre: "genre", synopsis: "intro", intro: "intro", "story-arc": "arc", arc: "arc",
    world: "world", style: "style", "anti-ai": "style",
    characters: "chars", "ai-model": "aiModel",
  };
  return (v && map[v]) || "genre";
}

export default function SettingsView({
  projectId, initialPanel, homeSeq, settingsStatus, confirmedStatus, charStale, confirmSetting,
  onRefreshConfirmState, onDirtyChange, onGoWrite, novelName, onPanelChange,
  onAskAssistant, refreshSeq = 0, refreshNote = false, onRefreshNoteSeen, visibleRegistry: visibleRegistryProp, styleAi,
  onOpenWriterProfile,
}: SettingsViewProps) {
  const visibleRegistry =
    useAssistantPageBridge()?.visibleRegistry ?? visibleRegistryProp;
  const [panel, setPanel] = useState(() => normalizePanel(initialPanel));
  useEffect(() => {
    onPanelChange?.(panel);
  }, [panel, onPanelChange]);

  // 4.2：settings 卸载（切视图/关闭）时，挂载期草稿动作与快速刷新 detached
  // snapshot 一并丢弃；不写任何持久存储、不在刷新后假恢复。
  useEffect(() => () => clearAllLocalDraftSnapshots(), []);
  /** 改动回执（用户 2026-09-10）：三面板里"一键改变内容"的动作在脚部留一条 + 一步撤销。 */
  const [receipt, setReceipt] = useState<ChangeReceiptState | null>(null);
  const handleReceiptChange = useCallback((r: ChangeReceiptState | null) => setReceipt(r), []);
  // 回执只属于「当前面板的那一次改动」：撤销闭包握的是该面板表单的 setData，
  // 切走后留着就是点了没反应的死撤销（值已确认落库的更糟）。切面板有四条路径
  // （点左栏 / 确认即前进 / 缺模型跳转 / 外部 initialPanel），统一由这条兜住，
  // 不在各调用点各自清。
  useEffect(() => setReceipt(null), [panel]);
  const [dirty, setDirty] = useState(false);
  const [busy, setBusy] = useState(false);
  // 采纳写回提示（c-agent-panel-consolidate）：面板有未保存修改时宿主不重载——
  // 这里把「没帮你刷新」如实说一句（一次性，看过即清）
  useEffect(() => {
    if (refreshNote) {
      toast.info(
        "采纳已写进书里——这页有没保存的修改，没有自动刷新。想看到采纳内容，就切走再切回来（未保存的修改会丢）。",
      );
      onRefreshNoteSeen?.();
    }
  }, [refreshNote, onRefreshNoteSeen]);

  // ── 题材知识导入征询（c-kb-book-scope 弹窗二选一）──────────────────────
  // 题材定稿后（或进入已有题材的书）差异 >0 且作家没选过「我自己设定」→ 自动弹。
  // 取不到差异＝安静（增强件，不能挡设定页）。
  const [kbImportOpen, setKbImportOpen] = useState(false);
  const [kbNewCount, setKbNewCount] = useState(0);
  const [kbGenre, setKbGenre] = useState("");
  const kbPromptedRef = useRef(false);
  const checkKbImport = useCallback(
    async (genreLabel?: string) => {
      try {
        const d = await kbApi.bookScopeDiff(projectId);
        setKbNewCount(d.new_count);
        if (genreLabel !== undefined) {
          setKbGenre(genreLabel);
        } else if (d.new_count > 0) {
          // 进设定页自动征询：题材名现读（story KV 的 01 格），失败就按「本题材」兜底
          try {
            const g = (await api.get(`/novels/${projectId}/settings/genre`)) as { theme?: string };
            setKbGenre(g?.theme || "");
          } catch {
            /* 静默：弹窗文案兜底「本题材」 */
          }
        }
        if (d.new_count > 0 && !d.declined) setKbImportOpen(true);
      } catch {
        /* 增强件：差异取不到就不打扰 */
      }
    },
    [projectId],
  );
  // 进入设定页时只在「已有题材」的书上自动征询一次（未选题材不弹）
  useEffect(() => {
    if (!settingsStatus?.genre || kbPromptedRef.current) return;
    kbPromptedRef.current = true;
    void checkKbImport();
  }, [settingsStatus?.genre, checkKbImport]);

  const formRef = useRef<SettingSaveHandle>(null);
  /** 主线面板句柄（save 走 formRef 同一 ref；runAi 为 arc 面板专属能力） */
  const arcFormRef = useRef<ArcFormHandle>(null);
  /** 文风面板句柄（save 走 formRef 同一 ref；runAi 为 style 面板专属能力——
   *  dock open 芯片 kb/distill 经 styleAi 信号派发到这，c-style-dock-chips） */
  const styleFormRef = useRef<StylePanelHandle>(null);
  const genreRef = useRef<GenreHandle>(null);
  const introRef = useRef<IntroHandle>(null);
  const worldRef = useRef<WorldPanelHandle>(null);
  // 圈字段（c-agent-field-point）：作家问「哪个没填/在哪」时 agent 调
  // point_page_field，focus_field effect 按面板落到这里——滚动红框闪动。
  // 面板没开（未注册）不闪，agent 话术兜底位置。sub_genre 与大类共用级联
  // 选择器（与可见写回同映射）；core_promise 无直写格（采纳卡），不闪只回话。
  useEffect(() => {
    if (!visibleRegistry || panel !== "genre") return;
    return visibleRegistry.register(
      visibleTarget(projectId, "settings", "genre", "focus"),
      async (value) => {
        const key = String(value ?? "");
        const el = document.querySelector(
          `[data-ai-field="${key === "sub_genre" ? "theme" : key}"]`,
        );
        return revealAndFlashField(el) ? "ok" : null;
      },
    );
  }, [panel, projectId, visibleRegistry]);

  // 圈字段：世界面板八格都有 data-ai-field，直接查询（与可见写回同解析）。
  useEffect(() => {
    if (!visibleRegistry || panel !== "world") return;
    return visibleRegistry.register(
      visibleTarget(projectId, "settings", "world", "focus"),
      async (value) => {
        const el = document.querySelector(`[data-ai-field="${String(value ?? "")}"]`);
        return revealAndFlashField(el) ? "ok" : null;
      },
    );
  }, [panel, projectId, visibleRegistry]);

  // 圈字段：简介面板就一格 synopsis（textarea 自带 data-ai-field）。
  useEffect(() => {
    if (!visibleRegistry || panel !== "intro") return;
    return visibleRegistry.register(
      visibleTarget(projectId, "settings", "story", "focus"),
      async (value) => {
        if (String(value ?? "") !== "synopsis") return null;
        const h = introRef.current;
        if (!h || !h.isReady()) return null;
        const el = document.querySelector('[data-ai-field="synopsis"]');
        return revealAndFlashField(el) ? "ok" : null;
      },
    );
  }, [panel, projectId, visibleRegistry]);

  /** 世界面板句柄：save 落库；runAi 由右栏 AI 卡/格头快捷钮调用（world-setting-v2）。 */
// D13：AI 行的门控只读后端 ai_state 一次分派（不再 useFeature + 本地推导两处判）
  const { aiState, aiMessage, refresh: refreshAiState } = useModelStatus(projectId);
  /** 按题材填文风（c-style-kb-fill）：进文风面板取一次草稿摘要，只用于右栏行的描述与置灰。 */
  const [charCtx, setCharCtx] = useState<CharAiCtx | null>(null);
  const [worldNoPower, setWorldNoPower] = useState(false);
  const [charEmpty, setCharEmpty] = useState(false);
  /** 角色列表已载入且至少有一张卡（右栏「起草角色」新建分支判据） */
  const [charHasCards, setCharHasCards] = useState(false);
  // 换面板即清：上一轮的空态/有卡判据不能借给新挂载的角色面板首帧
  useEffect(() => {
    setCharEmpty(false);
    setCharHasCards(false);
  }, [panel]);
  /** 角色整项确认缺口（c-chars-confirm-scope）：CharacterManager 上抛，页脚提示按档位取用 */
  const [charGateHint, setCharGateHint] = useState<CharGateHint | null>(null);
  const handleAiBlocked = useCallback((reason: AiState) => {
    if (reason === "no_key") {
      window.location.hash = "/config";
      return;
    }
    if (reason === "missing_model" || reason === "invalid") {
      setPanel("aiModel");
      return;
    }
    toast.info("这是会员功能——开通后可用；标准（免费）写作能力完整");
  }, []);

  // 页签回默认主页（c-write-home-rail-anchor）：重复点「设定」→ 面板拨回默认项。
  // 只认值变化（首帧的 0 不算），回执由既有 [panel] effect 一并清。
  const firstHomeSeq = useRef(homeSeq ?? 0);
  useEffect(() => {
    if (homeSeq === undefined || homeSeq === firstHomeSeq.current) return;
    firstHomeSeq.current = homeSeq;
    setPanel(normalizePanel(undefined));
  }, [homeSeq]);

  // dock open 芯片派发（c-style-dock-chips）：seq 变更即对文风句柄 runAi 一次
  // （kb=按题材填文风勾选卡 / distill=量化参数向导）；面板已切走则丢弃——
  // chips 只在文风面板可见，正常点不到这种组合。
  const firstStyleAiSeq = useRef(styleAi?.seq ?? 0);
  useEffect(() => {
    if (!styleAi || styleAi.seq === firstStyleAiSeq.current) return;
    firstStyleAiSeq.current = styleAi.seq;
    if (panel !== "style") return;
    void styleFormRef.current?.runAi?.(styleAi.key);
  }, [styleAi, panel]);

  const handleDirtyChange = useCallback(
    (v: boolean) => {
      setDirty(v);
      onDirtyChange?.(v);
    },
    [onDirtyChange],
  );

  const handleSelect = useCallback(
    (k: string) => {
      if (k === panel) return;
      if (dirty) {
        const ok = window.confirm(
          "当前设定面板有未保存的修改，切换面板将丢失这些修改。确定继续吗？",
        );
        if (!ok) return;
      }
      handleDirtyChange(false);
      setPanel(k); // 回执由 [panel] 的 effect 统一清（见 receipt 声明处）
    },
    [panel, dirty, handleDirtyChange],
  );

  // 主线卡共享状态（settings-three-col）：表单与右栏 AI 向导同源，向导落卡不覆盖表单编辑
  const arcCtl = useStoryArc(projectId, panel === "arc", handleDirtyChange);

  const item = SETTINGS_ITEMS.find((i) => i.k === panel);
  const isModel = panel === "aiModel";
  // §5.1 三态：已确认（/settings/status 的确认标记）> 已填（/readiness 内容判定）> 未填。
  // 已确认 ONLY 来自确认标记存档——存草稿/内容就绪（readiness）不得误标「已确认」。
  const confirmed = item ? !!confirmedStatus?.[item.settingsKey] : false;
  const filled = item ? !!settingsStatus?.[item.settingsKey] : false;

  // ── 进度（两态口径：done/empty；readiness 拉取失败按 0 计，与 modnav 一致）──
  const total = SETTINGS_ITEMS.length;
  // 设定完成入口（settings-done-entry 用户拍板）：N/N 数的是「已确认」——
  // 内容齐了但没点确认不算完成；已填与否仍看 settingsStatus（每项徽标）
  const done = confirmedStatus
    ? SETTINGS_ITEMS.filter((i) => confirmedStatus[i.settingsKey]).length
    : 0;
  const progNote =
    done === total
      ? "设定项全部确认"
      : `${total - done} 项未填 · 均可后补`;

  // ── 确认完成 / 保存修改（gap3：先 save 后 confirm；已确认态只 save）────
  /** 当前面板的保存句柄（简介/题材各自挂 ref，其余走 formRef）。 */
  const currentHandle = useCallback(
    (): SettingSaveHandle | null =>
      panel === "genre"
        ? genreRef.current
        : panel === "intro"
          ? introRef.current
          : panel === "world"
            ? worldRef.current
            : formRef.current,
    [panel],
  );

  /** 存草稿：只落库、不确认、不前进（§5.1 草稿＝进行中）。 */
  const handleSaveDraft = useCallback(async () => {
    if (!item || busy) return;
    setBusy(true);
    try {
      const saved = await currentHandle()?.save();
      if (saved === true) {
        setReceipt(null); // 同上：落库后回执的撤销不再成立
        toast.success(`「${item.name}」已存草稿`);
      }
    } finally {
      setBusy(false);
    }
  }, [item, busy, currentHandle]);

  const handleFootAction = useCallback(async () => {
    if (!item || busy) return;
    // tasks 2.4：移除前端「空内容阻断」gate——全页无必填、确认永远可点；
    // 内容为空时由后端 400 提示（confirmSetting 的 catch 已承接「还未填写内容」），
    // 「跳过」＝直接切到下一个 tab（顺序是引导不是锁）。
    setBusy(true);
    try {
      // 简介（IntroPanel）挂的是 introRef —— 漏分发会拿到 undefined 并带空数据
      // 去 confirm（后端 400）；改为严格 true 才继续，false/undefined 一律中止。
      const handle = currentHandle();
      const saved = await handle?.save();
      if (saved !== true) return;
      if (panel === "style" && handle?.canConfirm?.() === false) {
        toast.info("先写叙事身份：一句话说清镜头多近、什么态度——这是每一章的地基");
        return;
      }
      // 保存成功＝这次改动已落库，回执里的撤销只能改回内存（与库不一致）→ 清掉
      setReceipt(null);
      // 角色确认走两档门禁端点（review P1：此前只 PUT status，门禁从未生效，
      // 新书更是永远 400）：首次档只查主角卡，此后档全量六项
      if (panel === "chars") {
        try {
          await charactersApi.confirm(projectId, !confirmed);
        } catch (e) {
          toast.error((e as Error).message || "确认未通过");
          handle?.markDirty?.();
          return;
        }
      }
      if (confirmed) {
        handle?.clearAi?.();
        // 已确认态再点＝重新确认：内容指纹基线随之前移
        handle?.markConfirmed?.();
        // 角色：存档被重盖过 → 立刻重取确认存档状态，徽标与页脚当场从「内容有变」恢复
        if (panel === "chars") onRefreshConfirmState?.();
        toast.success(
          AUTO_SAVE_PANELS.has(panel) ? `「${item.name}」已重新确认` : `「${item.name}」已保存`,
        );
      } else {
        const ok = await confirmSetting(item.settingsKey);
        if (ok) {
          handle?.clearAi?.();
          handle?.markConfirmed?.();
          toast.success(`「${item.name}」已确认`);
          // 确认即前进：切到 SETTINGS_ITEMS 的数组顺序下一项（末项不动；
          // 模型窗（aiModel）不在 SETTINGS_ITEMS，天然被跳过）
          const idx = SETTINGS_ITEMS.findIndex((i) => i.k === panel);
          const next = idx >= 0 ? SETTINGS_ITEMS[idx + 1] : undefined;
          if (next) setPanel(next.k);
          else if (done + 1 >= total) toast.success("设定全部完成，可以开写了");
        } else {
          // O-4：save 成功但 confirm 400（服务端读到的不一致）→ 保留 dirty，不假装已确认
          handle?.markDirty?.();
        }
      }
    } finally {
      setBusy(false);
    }
  }, [item, panel, confirmed, busy, confirmSetting, done, total, currentHandle, projectId, onRefreshConfirmState]);

  const panelTitle = isModel ? "模型设定" : (item?.name ?? "");
  // 模型窗不是设定完成度项 → 徽标改为**真实就绪态**（与面板内「当前状态」同源，D13）
  const MODEL_BADGE: Record<string, { cls: string; label: string; ok: boolean }> = {
    ready: { cls: BADGE_DONE, label: "可用", ok: true },
    missing_model: { cls: BADGE_EMPTY, label: "未选择", ok: false },
    no_key: { cls: BADGE_EMPTY, label: "未配置", ok: false },
    member_required: { cls: BADGE_EMPTY, label: "需会员", ok: false },
    invalid: { cls: "err", label: "配置失效", ok: false },
  };
  const modelBadge = MODEL_BADGE[aiState] ?? MODEL_BADGE.no_key;
  const isChars = panel === "chars";
  // 角色第三态（character-settings-v2）：确认过但内容指纹变了 → 「内容有变 · 待重新确认」
  // （文案刻意不含「已确认」，守 §5「已确认→ok 绿」硬规则）
  const charsStaleBadge = isChars && confirmed && charStale;
  const badgeCls = isModel
    ? modelBadge.cls
    : charsStaleBadge
      ? "warn"
      : confirmed
        ? BADGE_DONE
        : filled
          ? "warn"
          : BADGE_EMPTY;
  const badgeLabel = isModel
    ? modelBadge.label
    : charsStaleBadge
      ? "内容有变 · 待重新确认"
      : confirmed
        ? "已确认"
        : filled
          ? "已填"
          : "未填";
  const badgeOk = isModel ? modelBadge.ok : badgeCls === BADGE_DONE;
  // 内容有变（c-chars-stale-reconfirm）：角色＝服务端确认存档过期。
  // 让位口径——stale 期间页脚不以「已确认」表述、不渲染绿色已确认标注（warn 只由徽标给一次）。
  const panelStale = isChars && !!charStale;
  // 角色面板页脚提示（c-chars-confirm-scope）：讲的是**整项**（书内所有角色卡）而不是当前选中卡，
  // 且按这次点击将要适用的档位出摘要——未确认＝第一次确认档只查主角，已确认＝此后档点名首卡。
  // 缺口来自列表响应（CharacterManager 上抛），此处只负责措辞与语气。
  const charsGateNote = useMemo((): { text: string; warn: boolean } | null => {
    if (!isChars || !charGateHint) return null; // 列表未就绪：退回通用 note，不喊不存在的缺口
    const h = charGateHint;
    if (h.noProtagonist) {
      return { text: "确认「角色」要先有一位主角——在人物卡上把谁点成主角", warn: true };
    }
    if (!confirmed) {
      if (h.protagonistMissing.length) {
        return {
          text: `还差：主角《${h.protagonistName || "未命名"}》缺 ${h.protagonistMissing.join("、")}（第一次确认只看主角）`,
          warn: true,
        };
      }
      return {
        text: "主角写全了——第一次确认只看主角；配角、反派后补也行，改动会自动保存",
        warn: false,
      };
    }
    if (h.gapCards.length) {
      const first = h.gapCards[0];
      const fields =
        first.fields.slice(0, 3).join("、") + (first.fields.length > 3 ? " 等" : "");
      const more = h.gapCards.length > 1 ? `（共 ${h.gapCards.length} 张卡）` : "";
      return {
        text: `还差：${first.role}《${first.name || "未命名"}》缺 ${fields}${more}`,
        warn: true,
      };
    }
    // 缺口优先（上面那条）；无缺口但内容有变 → 让位文案，不出现「已确认」
    if (panelStale) {
      return { text: "内容改过了——点「重新确认」即可，改动已自动保存", warn: false };
    }
    return { text: "已确认 · 改动自动保存，可随时重新确认", warn: false };
  }, [isChars, charGateHint, confirmed, panelStale]);
  const panelDesc = isModel
    ? "本书写作所用的模型、变更历史与用量。"
    : (DESCS[panel] ?? "");
  const panelNote = isModel
    ? "工具项 · 不参与设定进度"
    : confirmed
      ? "已确认 · 可随时回来修改并重新确认"
      : item?.canDefer
        ? "高级项可后补 · 确认即计入进度"
        : "确认后计入设定进度";

  return (
    <div className="view three-col on settings-v">
      <aside className="col-tree">
        <div className="tree-head">
          <span className="t">
            设定 · <b>{SETTINGS_ITEMS.length}</b> 项 + 3 工具
          </span>
        </div>
        <div className="settings-progress">
          <span className={`pl num${done === total ? " done" : ""}`}>
            设定 <b>{done}</b>/{total}
          </span>
          <div className={`pbar${done === total ? " done" : ""}`}>
                <i style={{ width: `${(done / total) * 100}%` }} />
          </div>
        </div>
        {done === total && onGoWrite && (
          // 设定完成入口（settings-done-entry）：进度行本体升级为完成卡——
          // 对勾＋「设定完成 N/N」＋「全部就绪」＋满格绿条＋「去写作」CTA。
          // 旧全宽普通主按钮退役（评审：完成态不该长得和「保存」一样）。
          <div className="settings-progress done" data-od-id="settings-done-card">
            <span className="pb-check" aria-hidden="true">
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" width="15" height="15">
                <circle cx="12" cy="12" r="9" strokeWidth="1.8" />
                <path d={CHECK_PATH} strokeLinecap="round" strokeLinejoin="round" />
              </svg>
            </span>
            <span className="pl num">
              设定完成 <b>{total}/{total}</b>
            </span>
            <span className="pb-badge">全部就绪</span>
            <div className="pbar">
              <i style={{ width: "100%" }} />
            </div>
            <button
              className="btn btn-primary done-btn"
              type="button"
              data-od-id="btn-go-write"
              onClick={onGoWrite}
            >
              去写作
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" width="14" height="14" aria-hidden="true">
                <path d="M5 12h14m-6-6 6 6-6 6" />
              </svg>
            </button>
            <p className="done-foot">写作时也能回来改设定，不冲突</p>
          </div>
        )}
        <div className="settings-nav-wrap">
          {/* 00 模型设定：工具项，排在最前（用户 2026-09-10 指定） */}
          <div
            className={`s-item${panel === "aiModel" ? " on" : ""}`}
            onClick={() => handleSelect("aiModel")}
            data-od-id="nav-model"
          >
            <span className="nm">模型设定</span>
            <span className="defer-tag">工具</span>
            <span className="spacer" />
            {/* 工具项无「确认」语义（D15/O-18 已移除 ai-model 可确认）→ 不挂确认徽标 */}
            <span className="badge empty">不参与进度</span>
          </div>
          {SETTINGS_ITEMS.map((i) => {
            const done_ = !!settingsStatus?.[i.settingsKey];
            // 5.4 三级阶梯：确认 > 已填 > 未填——已填不再冒充已确认（中间徽标同源）
            const confirmed = !!confirmedStatus?.[i.settingsKey];
            const badgeCls = confirmed ? BADGE_DONE : done_ ? "warn" : BADGE_EMPTY;
            const badgeLabel = confirmed ? "已确认" : done_ ? "已填" : "未填";
            return (
              <div
                key={i.k}
                className={`s-item${panel === i.k ? " on" : ""}`}
                onClick={() => handleSelect(i.k)}
              >
                <span className="nm">{i.name}</span>
                {i.canDefer && !done_ && <span className="defer-tag">可后补</span>}
                <span className="spacer" />
                <span className={`badge ${badgeCls}`}>
                  <BadgeIcon ok={confirmed} />
                  {badgeLabel}
                </span>
              </div>
            );
          })}
        </div>
        <div className="tree-foot">
          <span style={{ fontSize: 12, color: "var(--muted)", lineHeight: 1.7 }}>
            {progNote}
          </span>
        </div>
      </aside>

      <main className="col-middle">
        <div className="col-panel">
          {/* 建书提示条（c-deconstruct-import-async 8.1）：建书时的降级集中在页顶说一次 */}
          <ImportNotice projectId={projectId} />
        <div
          className={`panel${panel === "chars" ? " sub-fill" : ""}`}
        >
          <div className="panel-head">
            <h2>{panelTitle}</h2>
            <span className={`badge ${badgeCls}`}>
              <BadgeIcon ok={badgeOk} />
              {badgeLabel}
            </span>
          </div>
          <p className="desc">{panelDesc}</p>

          {/* 采纳写回刷新（c-agent-panel-consolidate）：key 重挂＝面板重载取新数据
              （dirty 守卫在宿主侧——只递增说明面板干净）＋未刷新提示条
              DataEnter（workbench/DataEnter.tsx）：面板重挂即轻淡入——切换面板/
              采纳写回刷新照常过渡；进书 boot 窗口内的首次挂载并进 page-enter 单波 */}
          <DataEnter
            key={`panel-${panel}-${refreshSeq}`}
            className={panel === "chars" ? "sub-wrap" : undefined}
          >
            {panel === "genre" && (
              <>
                <GenreSettingForm
                ref={genreRef}
                projectId={projectId}
                settingKey="genre"
                onAskAssistant={onAskAssistant}
                onDirtyChange={handleDirtyChange}
                onReceiptChange={handleReceiptChange}
                novelName={novelName}
                onSaved={(theme) => {
                  // 题材定稿＝重新征询二选一（改题材后端已清 declined）
                  kbPromptedRef.current = true;
                  void checkKbImport(theme);
                }}
              />
              </>
            )}
            {panel === "intro" && (
              <IntroPanel
                ref={introRef}
                novelName={novelName}
                projectId={projectId}
                onAskAssistant={onAskAssistant}
                onDirtyChange={handleDirtyChange}
              />
            )}
            {panel === "arc" && (
              <StoryArcForm
                ref={(h) => {
                  // 双 ref：formRef 供 panel-foot save/confirm；arcFormRef 供右栏 runAi 分发
                  (formRef as React.MutableRefObject<SettingSaveHandle | null>).current = h;
                  arcFormRef.current = h;
                }}
                projectId={projectId}
                ctl={arcCtl}
                onAskAssistant={onAskAssistant}
                onReceiptChange={handleReceiptChange}
              />
            )}
            {panel === "world" && (
              <>
                {/* 知识库来源行（c-kb-snapshot）：启用/同步/解绑，世界设定 */}
                <KbSourceStrip projectId={projectId} scope="world" />
                <WorldSettingPanel
                  ref={worldRef}
                  projectId={projectId}
                  onAskAssistant={onAskAssistant}
                  onDirtyChange={handleDirtyChange}
                  onReceiptChange={handleReceiptChange}
                  onGotoPanel={(k) => handleSelect(k)}
                  onNoPowerChange={setWorldNoPower}
                />
              </>
            )}
            {panel === "style" && (
              <>
                {/* 知识库来源行（c-kb-snapshot）：文风/文笔共用文风面板 */}
                <KbSourceStrip projectId={projectId} scope="style" />
                <StyleSettingForm
                  ref={(h) => {
                    (formRef as React.MutableRefObject<SettingSaveHandle | null>).current = h;
                    // 双 ref（arcFormRef 同款）：styleFormRef 供 dock 芯片 runAi 分发
                    styleFormRef.current = h;
                  }}
                  projectId={projectId}
                  settingKey="style"
                  onDirtyChange={handleDirtyChange}
                />
              </>
            )}
            {panel === "chars" && (
              <CharacterManager
                ref={formRef}
                projectId={projectId}
                onAskAssistant={onAskAssistant}
                onDirtyChange={handleDirtyChange}
                onCtxChange={setCharCtx}
                onEmptyChange={setCharEmpty}
                onHasCardsChange={setCharHasCards}
                onGateHintChange={setCharGateHint}
                onRefreshConfirmState={onRefreshConfirmState}
                introReady={!!settingsStatus?.synopsis}
                aiState={aiState}
                onBlocked={handleAiBlocked}
              />
            )}
            {panel === "aiModel" && (
              <ModelSettingForm
                projectId={projectId}
                settingKey="ai-model"
                onDirtyChange={handleDirtyChange}
                onModelChanged={refreshAiState}
                onReceiptChange={handleReceiptChange}
              />
            )}
          </DataEnter>

          <div className="panel-foot">
            {charsGateNote?.warn && (
              <span className="warnline" data-od-id="chars-gate-hint" style={{ marginRight: "auto" }}>
                {charsGateNote.text}
              </span>
            )}
            {!charsGateNote?.warn && (
              <span className="note" style={{ marginRight: "auto" }}>
                {charsGateNote ? charsGateNote.text : panelNote}
              </span>
            )}
            {/* 改动回执（在模型设定/简介/题材/世界四面板发声；其余面板恒 null） */}
            <ChangeReceiptBar receipt={receipt} />
            {confirmed && !isModel && !panelStale && (
              <span className="done-note">
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2">
                  <path d={CHECK_PATH} />
                </svg>
                已确认
              </span>
            )}
            {!isModel && !confirmed && panel !== "chars" && (
              <button
                className="btn btn-secondary"
                onClick={() => void handleSaveDraft()}
                disabled={busy}
                data-od-id="btn-save-draft"
              >
                存草稿
              </button>
            )}
            {!isModel && (
              <button
                className="btn btn-primary"
                onClick={() => void handleFootAction()}
                disabled={busy}
              >
                {/* 自动保存制面板的已确认态＝重新确认（改动早已落库，按钮不再叫「保存修改」） */}
                {confirmed ? (AUTO_SAVE_PANELS.has(panel) ? "重新确认" : "保存修改") : "确认完成"}
              </button>
            )}
          </div>
        </div>
        </div>
      </main>


      {/* 题材知识导入二选一（c-kb-book-scope）：从知识库导入默认设定 / 我自己设定 */}
      <ImportChoiceModal
        projectId={projectId}
        open={kbImportOpen}
        newCount={kbNewCount}
        genreLabel={kbGenre}
        onClose={() => setKbImportOpen(false)}
        onImported={() => void checkKbImport()}
        onDeclined={() => {
          setKbNewCount(0);
          setKbImportOpen(false);
        }}
      />
    </div>
  );
}

export interface IntroHandle extends SettingSaveHandle {
  isEmpty: () => boolean;
  focus: () => void;
  /** 旧 AI 入口统一转发到共享助手；页面只做手动编辑与共享采纳后的填入表现。 */
  runAi: (action: IntroAiAction) => Promise<void>;
  /** 面板数据已加载且无加载错误（可见写回注册门禁）。 */
  isReady: () => boolean;
}

export const IntroPanel = forwardRef<
  IntroHandle,
  {
    projectId: string;
    novelName?: string;
    onDirtyChange?: (dirty: boolean) => void;
    onAskAssistant?: (message: string) => void;
    /** 服务端写成功后，按当前可见面板播放填入动画（不再写库）。 */
    visibleRegistry?: VisibleFieldRegistry;
  }
>(function IntroPanel({ projectId, novelName: _novelName, onDirtyChange, onAskAssistant, visibleRegistry: visibleRegistryProp }, ref) {
    const visibleRegistry =
      useAssistantPageBridge()?.visibleRegistry ?? visibleRegistryProp;
    const [synopsis, setSynopsis] = useState("");
    const [saving, setSaving] = useState(false);
    const taRef = useRef<HTMLTextAreaElement>(null);
    // P3-4：用户已手动输入时，晚到的挂载 fetch 不得覆盖输入
    const editedRef = useRef(false);
    const { snapshotLoaded, markSaved, markDirty, getSnapshot } = useDirtyState(synopsis, onDirtyChange);
    /** 简介的「打开时原值」：自己敲的字 → 失焦后给「恢复到打开时的原文」。 */
    const baseTextRef = useRef("");
    const [textHint, setTextHint] = useState(false);
    /** 采纳时刻的真实「改前值」（sink 是结果到达时创建的，闭包里的 synopsis 会过期）。 */
    const synopsisRef = useRef("");
    useLayoutEffect(() => {
      synopsisRef.current = synopsis;
    });
    // 简介采纳可见呈现（c-agent-visible-page-fill）：服务端已写，共享 hook 只负责
    // 逐字动画/4.2·4.4 草稿快照；不再经 saveFields 二次保存、不登记会写回的撤销回执。
    const [filling, setFilling] = useState(false);
    const loadedRef = useRef(false);
    const loadErrorRef = useRef(false);
    const { applyPatchVisible } = useAssistantFieldFill({
      specs: { synopsis: { kind: "text", maxLen: INTRO_MAX_LEN } },
      read: () => ({ synopsis: synopsisRef.current }),
      write: (patch) => {
        if (!("synopsis" in patch)) return;
        editedRef.current = true;
        setSynopsis(String(patch.synopsis ?? ""));
        setTextHint(false);
      },
      resolveElement: () => taRef.current,
      resetKey: projectId,
      isFieldDirty: () => {
        const snap = getSnapshot() as { synopsis?: string } | null;
        return snap ? String(snap.synopsis ?? "") !== synopsisRef.current : false;
      },
    });

    useEffect(() => {
      let cancelled = false;
      api
        .fetchStory(projectId)
        .then((r) => {
          loadedRef.current = true;
          if (!cancelled && !editedRef.current) {
            setSynopsis(r.synopsis ?? "");
            baseTextRef.current = r.synopsis ?? "";
            snapshotLoaded(r.synopsis ?? "");
          }
        })
        .catch(() => {
          loadErrorRef.current = true;
        });
      return () => {
        cancelled = true;
      };
      // snapshotLoaded 引用稳定（useDirtyState useCallback）；仅项目切换重拉
      // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [projectId]);

    const save = useCallback(async (): Promise<boolean> => {
      if (saving) return false;
      setSaving(true);
      try {
        const r = await api.updateStory(projectId, synopsis);
        setSynopsis(r.synopsis);
        markSaved();
        // 保存＝新的「原文」：基线前移 + 撤下提示（否则一键恢复会把刚保存的内容改回旧版）
        baseTextRef.current = r.synopsis ?? "";
        setTextHint(false);
        return true;
      } catch {
        toast.error("简介保存失败");
        return false;
      } finally {
        setSaving(false);
      }
    }, [projectId, synopsis, saving, markSaved]);


    const [guideOpen, setGuideOpen] = useState(false);
    const adoptGenRef = useRef(0);
    useEffect(
      () => () => {
        adoptGenRef.current += 1;
      },
      [projectId],
    );

    const runAi = useCallback(
      async (action: IntroAiAction) => {
        const messages: Record<IntroAiAction, string> = {
          introspect: "给简介做一次体检——按六段模板指出缺哪段、哪里不清。",
          fill: "先体检简介，再把缺的段落补齐成候选。",
          polish: "润色简介，保留已有事实和作者语气。",
          draft: "按当前题材、世界观和主线，帮我起草几条简介候选。",
        };
        onAskAssistant?.(messages[action] ?? messages.draft);
      },
      [onAskAssistant],
    );

    /** v2 adopt 服务端已写：只把权威正文逐字呈现进简介输入框（不重复写库）。 */
    const presentSynopsis = useCallback(
      async (text: string, label?: string) => {
        const full = String(text ?? "").slice(0, INTRO_MAX_LEN);
        if (!full.trim()) return null;
        const gen = adoptGenRef.current;
        setFilling(true);
        try {
          let receipt: string;
          try {
            receipt = await applyPatchVisible(
              { synopsis: full },
              {
                label,
                receipt: "已写进简介并保存。",
                announce: "已写进简介。",
              },
            );
          } catch (e) {
            if (e instanceof FieldNotVisibleError || e instanceof FillAbortedError) {
              if (gen === adoptGenRef.current) {
                editedRef.current = true;
                setSynopsis(full);
                setTextHint(false);
                baseTextRef.current = full;
                snapshotLoaded(full);
              }
              return "已写进简介并保存。";
            }
            throw e;
          }
          if (gen === adoptGenRef.current) {
            baseTextRef.current = full;
            setTextHint(false);
            snapshotLoaded(full);
          }
          return receipt;
        } finally {
          setFilling(false);
        }
      },
      [applyPatchVisible, snapshotLoaded],
    );

    useEffect(() => {
      if (!visibleRegistry) return;
      return visibleRegistry.register(
        visibleTarget(projectId, "settings", "story", "synopsis"),
        (value, meta) => presentSynopsis(String(value ?? ""), meta?.label),
      );
    }, [visibleRegistry, projectId, presentSynopsis]);

    useImperativeHandle(
      ref,
      () => ({
        save,
        isEmpty: () => !synopsis.trim(),
        focus: () => taRef.current?.focus(),
        runAi,
        markDirty,
        isReady: () => loadedRef.current && !loadErrorRef.current,
        clearAi: () => undefined,
      }),
      [save, synopsis, runAi, markDirty],
    );

    return (
      <>
        <div className="field">
          <label>
            故事简介 <span className="opt">≤{INTRO_MAX_LEN} 字</span>
            {/* 计数紧邻上限说明（原 margin-left:auto 在宽面板下被推到最右，与文案脱节） */}
            <span className="cnt">
              {synopsis.length}/{INTRO_MAX_LEN}
            </span>
          </label>
          <textarea
            ref={taRef}
            className="textarea intro-ta"
            data-ai-field="synopsis"
            rows={4}
            maxLength={INTRO_MAX_LEN}
            placeholder="用几句话讲讲这个故事是关于什么的（主角、世界、核心冲突）"
            value={synopsis}
            disabled={saving}
            readOnly={filling}
            onChange={(e) => {
              editedRef.current = true;
              setSynopsis(e.target.value);
            }}
            onBlur={() => setTextHint(synopsis !== baseTextRef.current)}
          />
          <RestoreHint
            show={textHint}
            onRestore={() => {
              editedRef.current = true;
              setSynopsis(baseTextRef.current);
              setTextHint(false);
            }}
          />
        </div>
        {/* 「怎么写」六段模板——默认收起，点开才展开（tasks 3.1 / D2） */}
        <div className="guide" data-od-id="intro-guide">
          <button
            className="guide-toggle"
            type="button"
            aria-expanded={guideOpen}
            onClick={() => setGuideOpen((v) => !v)}
          >
            <span className="gt-b">「怎么写」六段模板</span>
            <span className="gt-s">
              {INTRO_SEGMENTS.map((s) => s.name).join(" → ")} · 点开看每段怎么写
            </span>
            <span className="gt-c" aria-hidden="true">
              {guideOpen ? "收起" : "展开"}
            </span>
          </button>
          {guideOpen && (
            <div className="guide-body">
              {INTRO_SEGMENTS.map((s) => (
                <div className="g-row" key={s.name}>
                  <span className="g-name">{s.name}</span>
                  <span className="g-body">
                    <em>例：{s.example}</em>
                    {s.why}
                  </span>
                </div>
              ))}
              <span className="g-formula">
                六段公式：<b>{INTRO_FORMULA}</b>
              </span>
              <p className="g-dont">别踩：{DONT_DO.join("；")}。</p>
            </div>
          )}
        </div>

        <p className="opt" style={{ fontSize: 12, margin: "-6px 0 16px" }}>
          简介会作为后续设定和写作的依据。
        </p>
      </>
    );
  },
);
