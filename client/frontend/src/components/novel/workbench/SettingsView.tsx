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
import { AutoWriteSkippedError, useAssistantFieldFill } from "@/hooks/useAssistantFieldFill";
import { useSerialSave } from "@/hooks/useSerialSave";
import {
  visibleTarget,
  type VisibleFieldRegistry,
} from "@/lib/visibleFieldRegistry";
import { revealAndFlashField } from "@/lib/fieldFocus";
import { type SettingSaveHandle } from "@/components/novel/settings/FormField";
import WorldSettingPanel from "@/components/novel/settings/world/WorldSettingPanel";
import type { WorldPanelHandle } from "@/components/novel/settings/world/WorldSettingPanel";
import StyleSettingForm, { type StylePanelHandle } from "@/components/novel/settings/StyleSettingForm";
import ImportChoiceModal from "@/components/novel/settings/ImportChoiceModal";
import BookScopeSyncPanel, { type BookScopeSummary } from "@/components/novel/settings/BookScopeSyncPanel";
import WritingMemoryPanel from "@/components/novel/settings/WritingMemoryPanel";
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
import { INTRO_SEGMENTS, INTRO_FORMULA, DONT_DO, INTRO_MAX_LEN, TABOO_RULES } from "@/lib/introTemplate";
import { GENRE_DEFINITION } from "@/lib/genreVocab";
import { useModelStatus } from "@/hooks/useModelStatus";
import { upgradeHintOf } from "@/lib/features";
import type { AiState } from "@/types/api-config";
import AiCardModal, { type AiCardState } from "@/components/novel/settings/AiCardModal";
import {
  ChangeReceiptBar,
  RestoreHint,
  useChangeReceipt,
  type ChangeReceiptState,
} from "@/components/novel/settings/ChangeReceipt";
import { introAi, aiBlockReason, type IntroAiAction, type DraftAnswers } from "@/lib/ai";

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
    "bookScope": "bookScope", "book-scope": "bookScope",
    "book-scope-sync": "bookScope", "book-knowledge": "bookScope",
    writingMemory: "writingMemory", "writing-memory": "writingMemory",
    memory: "writingMemory", "writing-memory-panel": "writingMemory",
  };
  return (v && map[v]) || "genre";
}

export default function SettingsView({
  projectId, initialPanel, homeSeq, settingsStatus, confirmedStatus, charStale, confirmSetting,
  onRefreshConfirmState, onDirtyChange, onGoWrite, novelName, onPanelChange,
  onAskAssistant, refreshSeq = 0, refreshNote = false, onRefreshNoteSeen, visibleRegistry, styleAi,
  onOpenWriterProfile,
}: SettingsViewProps) {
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
  // 1.5：唯一书级知识同步入口的徽标（预览接口的 summary，不在别处另算一套）。
  const [bookScopeSummary, setBookScopeSummary] = useState<BookScopeSummary | null>(null);
  useEffect(() => {
    let alive = true;
    (async () => {
      try {
        const d = await kbApi.bookScopeSyncPreview(projectId);
        if (alive) {
          setBookScopeSummary({
            summary:
              d.summary ||
              (d.pending_count > 0
                ? `有 ${d.pending_count} 条来源变化待确认`
                : "暂无更新"),
            hasChanges:
              d.has_changes === undefined
                ? d.pending_count > 0
                : Boolean(d.has_changes),
          });
        }
      } catch {
        if (alive) setBookScopeSummary(null);
      }
    })();
    return () => {
      alive = false;
    };
  }, [projectId]);
  const handleBookScopeSummary = useCallback((s: BookScopeSummary | null) => {
    setBookScopeSummary(s);
  }, []);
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
  // 可见写回注册（c-agent-visible-page-fill）：只在简介面板注册 story:synopsis；
  // applier 再查 isReady（加载完成且无加载错误），未就绪返回 null 让 dock 回落后台写。
  useEffect(() => {
    if (!visibleRegistry || panel !== "intro") return;
    return visibleRegistry.register(
      visibleTarget(projectId, "settings", "story", "synopsis"),
      async (value, meta) => {
        const h = introRef.current;
        if (!h || !h.isReady()) return null;
        return await h.streamSynopsis(String(value ?? ""), meta?.label, undefined, meta?.auto);
      },
    );
  }, [panel, projectId, visibleRegistry]);

  // 题材面板：七个字段分别注册；applier 内再查面板可达（不可见返回 null 回落后台写）。
  useEffect(() => {
    if (!visibleRegistry || panel !== "genre") return;
    const fields = [
      "theme",
      "sub_genre",
      "core_promise",
      "promise_note",
      "forbidden_list",
      "cost_ratio",
      "battlefield",
    ];
    const offs = fields.map((field) =>
      visibleRegistry.register(
        visibleTarget(projectId, "settings", "genre", field),
        async (value, meta) => {
          const h = genreRef.current;
          if (!h) return null;
          return await h.applyAssistantField(field, value, meta);
        },
      ),
    );
    return () => offs.forEach((off) => off());
  }, [panel, projectId, visibleRegistry]);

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

  // 角色面板：草案卡（draft_character）注册 target，面板可见时建卡/选中/逐字人设。
  useEffect(() => {
    if (!visibleRegistry || panel !== "chars") return;
    return visibleRegistry.register(
      visibleTarget(projectId, "settings", "chars", "draft"),
      async (value, meta) => {
        const h = formRef.current as unknown as {
          applyCharacterDraft?: (
            draft: Record<string, unknown>,
            meta?: { label?: string; auto?: boolean },
          ) => Promise<string | null>;
        } | null;
        if (!h?.applyCharacterDraft) return null;
        return await h.applyCharacterDraft((value as Record<string, unknown>) ?? {}, meta);
      },
    );
  }, [panel, projectId, visibleRegistry]);

  // 世界面板：八个字段分别注册；条目合并/上限由面板 applier 负责。
  useEffect(() => {
    if (!visibleRegistry || panel !== "world") return;
    const fields = [
      "stage",
      "power",
      "cost",
      "no_power",
      "history",
      "factions",
      "constraints",
      "extra",
    ];
    const offs = fields.map((field) =>
      visibleRegistry.register(
        visibleTarget(projectId, "settings", "world", field),
        async (value, meta) => {
          const h = worldRef.current;
          if (!h) return null;
          return await h.applyAssistantField(field, value, meta);
        },
      ),
    );
    return () => offs.forEach((off) => off());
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

  // 主线面板：arc 卡（起草/校准共用）注册 story:arc；applier 只应用卡里出现的字段。
  useEffect(() => {
    if (!visibleRegistry || panel !== "arc") return;
    return visibleRegistry.register(
      visibleTarget(projectId, "settings", "story", "arc"),
      async (value, meta) => {
        const h = arcFormRef.current;
        if (!h) return null;
        return await h.applyAssistantField("arc", value, meta);
      },
    );
  }, [panel, projectId, visibleRegistry]);
  // 文风可见写回注册（c-style-quant-retire-draft-style）：只在文风面板注册
  // settings:style:fields 聚合目标（draft_style 卡采纳链）——applyAssistantFields
  // 内做「有值不覆盖」裁决与护栏合并，面板不可见不注册（dock 回落后台写回）。
  useEffect(() => {
    if (!visibleRegistry || panel !== "style") return;
    return visibleRegistry.register(
      visibleTarget(projectId, "settings", "style", "fields"),
      async (value) => {
        const h = styleFormRef.current;
        if (!h?.applyAssistantFields) return null;
        return await h.applyAssistantFields(value as Record<string, unknown>);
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
  const isBookScope = panel === "bookScope";
  const isWritingMemory = panel === "writingMemory";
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

  const panelTitle = isBookScope
    ? "书级知识"
    : isWritingMemory
      ? "写作记忆"
      : isModel
        ? "模型设定"
        : (item?.name ?? "");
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
  const badgeCls = isBookScope
    ? bookScopeSummary?.hasChanges
      ? "warn"
      : BADGE_EMPTY
    : isWritingMemory
      ? BADGE_EMPTY
      : isModel
      ? modelBadge.cls
      : charsStaleBadge
        ? "warn"
        : confirmed
          ? BADGE_DONE
          : filled
            ? "warn"
            : BADGE_EMPTY;
  const badgeLabel = isBookScope
    ? (bookScopeSummary?.summary ?? "书级知识")
    : isWritingMemory
      ? "书内记忆"
      : isModel
      ? modelBadge.label
      : charsStaleBadge
        ? "内容有变 · 待重新确认"
        : confirmed
          ? "已确认"
          : filled
            ? "已填"
            : "未填";
  const badgeOk = isBookScope
    ? bookScopeSummary?.hasChanges === false
    : isWritingMemory
      ? false
      : isModel
      ? modelBadge.ok
      : badgeCls === BADGE_DONE;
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
  const panelDesc = isBookScope
    ? "这本书自己的知识副本：来自账号知识库/官方基线的来源变化，要你确认后才同步进来。"
    : isWritingMemory
      ? "本书的写作规矩、笔记与项目决定。用于正文的规矩才影响正文；只用于对话的笔记和项目决定不会进入正文。"
      : isModel
        ? "本书写作所用的模型、变更历史与用量。"
        : (DESCS[panel] ?? "");
  const panelNote = isBookScope
    ? "工具项 · 不参与设定进度 · 只在本书内生效"
    : isWritingMemory
      ? "工具项 · 不参与设定进度 · 只影响后续生成"
      : isModel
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
          {/* 书级知识唯一入口（c-agent-kb-memory 1.5）：只此一处给更新徽标/入口 */}
          <div
            className={`s-item${panel === "bookScope" ? " on" : ""}`}
            onClick={() => handleSelect("bookScope")}
            data-testid="settings-nav-book-scope"
          >
            <span className="nm">书级知识</span>
            <span className="defer-tag">工具</span>
            <span className="spacer" />
            <span
              className={`badge ${bookScopeSummary?.hasChanges ? "warn" : "empty"}`}
              data-testid="book-scope-nav-badge"
              title={bookScopeSummary?.summary ?? "查看书级知识同步"}
            >
              {bookScopeSummary?.summary ?? "查看"}
            </span>
          </div>
          {/* 写作记忆常驻子入口（c-agent-kb-memory 3.5）：不占 01–06 完成度，不藏弹窗 */}
          <div
            className={`s-item${panel === "writingMemory" ? " on" : ""}`}
            onClick={() => handleSelect("writingMemory")}
            data-testid="settings-nav-writing-memory"
          >
            <span className="nm">写作记忆</span>
            <span className="defer-tag">工具</span>
            <span className="spacer" />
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
                onDirtyChange={handleDirtyChange}
                onReceiptChange={handleReceiptChange}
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
                  onReceiptChange={handleReceiptChange}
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
            {isBookScope && (
              <BookScopeSyncPanel
                projectId={projectId}
                onSummaryChange={handleBookScopeSummary}
              />
            )}
            {isWritingMemory && (
              <WritingMemoryPanel
                projectId={projectId}
                onOpenWriterProfile={onOpenWriterProfile}
              />
            )}
          </DataEnter>

          {!isBookScope && !isWritingMemory && (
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
          )}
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

// ── 简介面板（SynopsisCard 收编为第 2 项：x/500 计数为 spec#3 顺手修）──────
/** 起草三问的答案（全部可跳过）——关弹窗不丢，换一批沿用。 */
type DraftAnswerState = Required<DraftAnswers>;

const DRAFT_QUESTION_FIELDS: Array<{
  key: keyof DraftAnswerState;
  label: string;
  placeholder: string;
}> = [
  {
    key: "protagonist",
    label: "主角是谁、什么处境",
    placeholder: "例：外门杂役，被赶出宗门，只剩一身旧伤",
  },
  {
    key: "taste",
    label: "想写什么样的味道 / 困境",
    placeholder: "例：每一步都在还债，越挣扎欠得越多",
  },
  {
    key: "musts",
    label: "必须保留 / 必须避开（可空）",
    placeholder: "例：必须保留宗门考试；不要系统金手指",
  },
];

/** 起草第一步：先问三个小问题（都可跳过），答案由父层 ref 持久化。 */
function DraftInterviewForm({
  initial,
  onChange,
  onSubmit,
}: {
  initial: DraftAnswerState;
  onChange: (v: DraftAnswerState) => void;
  onSubmit: () => void;
}) {
  const [v, setV] = useState<DraftAnswerState>(initial);
  const set = (key: keyof DraftAnswerState) => (e: React.ChangeEvent<HTMLTextAreaElement>) => {
    const next = { ...v, [key]: e.target.value };
    setV(next);
    onChange(next);
  };
  return (
    <form
      onSubmit={(e) => {
        e.preventDefault();
        onSubmit();
      }}
    >
      <p style={{ margin: "0 0 10px", fontSize: 12.5, color: "var(--muted)" }}>
        三个问题都可以跳过；答得越具体，候选越接近你心里那本书。
      </p>
      {DRAFT_QUESTION_FIELDS.map((f) => (
        <label key={f.key} style={{ display: "block", margin: "0 0 10px" }}>
          <span style={{ display: "block", fontSize: 12.5, marginBottom: 4 }}>{f.label}</span>
          <textarea
            value={v[f.key]}
            onChange={set(f.key)}
            placeholder={f.placeholder}
            rows={2}
            maxLength={200}
            data-testid={`draft-q-${f.key}`}
            style={{
              width: "100%",
              resize: "vertical",
              border: "1px solid var(--border)",
              borderRadius: 8,
              padding: "6px 8px",
              font: "inherit",
              background: "var(--surface)",
              color: "var(--fg)",
            }}
          />
        </label>
      ))}
      <button type="submit" className="btn btn-primary btn-sm" data-testid="draft-form-submit">
        生成 3 个候选
      </button>
    </form>
  );
}

/** 起草第二步：三条候选并列，选一条后由 footer「填入所选简介」落框。
 *  选中态在本组件内（视觉），同时经 onPick 同步到面板 ref（写回源）；
 *  重开/重出由调用方重建本组件并换 key 强制重挂，initialPick 让高亮与写回同源。 */
function DraftCandidatePicker({
  candidates,
  initialPick,
  onPick,
  onEditQuestions,
}: {
  candidates: Array<{ label: string; synopsis: string }>;
  initialPick: number;
  onPick: (i: number) => void;
  onEditQuestions: () => void;
}) {
  const [picked, setPicked] = useState(initialPick);
  return (
    <div>
      {candidates.map((c, i) => (
        <button
          key={i}
          type="button"
          data-testid={`draft-card-${i}`}
          aria-pressed={picked === i}
          onClick={() => {
            setPicked(i);
            onPick(i);
          }}
          style={{
            display: "block",
            width: "100%",
            textAlign: "left",
            margin: "0 0 8px",
            padding: "8px 10px",
            borderRadius: 8,
            border: picked === i ? "1.5px solid var(--accent)" : "1px solid var(--border)",
            background: picked === i ? "var(--accent-soft)" : "transparent",
            cursor: "pointer",
            color: "inherit",
            font: "inherit",
          }}
        >
          <span
            style={{
              display: "block",
              fontSize: 12,
              fontWeight: 600,
              color: picked === i ? "var(--accent)" : "var(--muted)",
              marginBottom: 4,
            }}
          >
            {i + 1} · {c.label}
          </span>
          <span style={{ display: "block", fontSize: 13, lineHeight: 1.7 }}>{c.synopsis}</span>
        </button>
      ))}
      <p style={{ margin: "2px 0 0", fontSize: 11.5, color: "var(--muted)" }}>
        选中后点「填入所选简介」；不满意「换一个」重出 3 条，或
        <a
          href="#"
          onClick={(e) => {
            e.preventDefault();
            onEditQuestions();
          }}
        >
          改一下问题
        </a>
      </p>
    </div>
  );
}

export interface IntroHandle extends SettingSaveHandle {
  isEmpty: () => boolean;
  focus: () => void;
  /** 运行 AI 能力（体检/补缺失/润色）——结果进弹窗出卡（c-settings-ai-confirm-modal）。 */
  runAi: (action: IntroAiAction) => Promise<void>;
  /** 是否已体检（补缺失的前置守卫，D14/O-3）。 */
  hasIntrospected: () => boolean;
  /** 采纳卡流式写回（c-intro-stream-adopt）：正文逐字填进输入框，填完调保存接口；
   *  resolve＝落库回执（不可见/自动写跳过返回 null），reject＝保存失败（内容已填在框里）。 */
  streamSynopsis: (
    text: string,
    label?: string,
    recordText?: string,
    auto?: boolean,
  ) => Promise<string | null>;
  /** 面板数据已加载且无加载错误（可见写回注册门禁）。 */
  isReady: () => boolean;
}

/** 标题对照三态的展示文案（只提示，不代改书名）。 */
const TITLE_FIT_LABEL: Record<"ok" | "mismatch" | "generic", string> = {
  ok: "标题对照：一致",
  mismatch: "标题对照：与简介不符",
  generic: "标题对照：标题无信息",
};

const IntroPanel = forwardRef<
  IntroHandle,
  {
    projectId: string;
    novelName?: string;
    onDirtyChange?: (dirty: boolean) => void;
    onReceiptChange?: (r: ChangeReceiptState | null) => void;
  }
>(function IntroPanel({ projectId, novelName, onDirtyChange, onReceiptChange }, ref) {
    const [synopsis, setSynopsis] = useState("");
    const [saving, setSaving] = useState(false);
    const taRef = useRef<HTMLTextAreaElement>(null);
    // P3-4：用户已手动输入时，晚到的挂载 fetch 不得覆盖输入
    const editedRef = useRef(false);
    const { snapshotLoaded, markSaved, markDirty, getSnapshot } = useDirtyState(synopsis, onDirtyChange);
    // 改动回执（用户 2026-09-10）：AI 采纳＝一键覆盖整段 → 脚部回执 + 一步撤销
    const { record: recordChange } = useChangeReceipt(onReceiptChange);
    /** 简介的「打开时原值」：自己敲的字 → 失焦后给「恢复到打开时的原文」。 */
    const baseTextRef = useRef("");
    const [textHint, setTextHint] = useState(false);
    /** 采纳时刻的真实「改前值」（sink 是结果到达时创建的，闭包里的 synopsis 会过期）。 */
    const synopsisRef = useRef("");
    useLayoutEffect(() => {
      synopsisRef.current = synopsis;
    });
    // 简介采纳流式写回（c-agent-visible-page-fill）：共享 hook 负责逐字/保存/回执撤销；
    // 这里只补「加载完成门禁」与「填入中只读」。
    const [filling, setFilling] = useState(false);
    const loadedRef = useRef(false);
    const loadErrorRef = useRef(false);
    // 前置守卫（O-3）：补缺失必须先体检拿到缺失段
    const introspectedRef = useRef(false);

    /** 字段级保存：只提交 synopsis；快照用保存的 payload（不用 await 后的 state）。
     *  串行队列：与手点「存草稿/确认完成」共用，避免旧请求覆盖新值。 */
    const saveSynopsis = useSerialSave(
      useCallback(
        async (fields: Record<string, unknown>) => {
          const text = String(fields.synopsis ?? "").slice(0, INTRO_MAX_LEN);
          await api.updateStory(projectId, text);
          baseTextRef.current = text;
          setSynopsis(text);
          snapshotLoaded(text);
        },
        [projectId, snapshotLoaded],
      ),
    );

    const streamSynopsisRef = useRef<
      | ((
          text: string,
          label?: string,
          recordText?: string,
          auto?: boolean,
        ) => Promise<string | null>)
      | null
    >(null);

    const { applyPatchVisible } = useAssistantFieldFill({
      specs: { synopsis: { kind: "text", maxLen: INTRO_MAX_LEN } },
      read: () => ({ synopsis: synopsisRef.current }),
      write: (patch) => {
        if (!("synopsis" in patch)) return;
        editedRef.current = true;
        setSynopsis(String(patch.synopsis ?? ""));
        setTextHint(false);
      },
      saveFields: saveSynopsis,
      record: (text, revert) => recordChange(text, () => {}, revert),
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
            baseRef.current = r.synopsis ?? "";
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
    // AI 出卡确认弹窗（c-settings-ai-confirm-modal）：每个能力缓存最近一版结果，
    // 重开同一行直接展示缓存不再发请求，「换一个」才重新生成（D9）；采纳＝确认后整段替换输入框。
    const [cards, setCards] = useState<Partial<Record<IntroAiAction, AiCardState>>>({});
    const [versions, setVersions] = useState<Partial<Record<IntroAiAction, number>>>({});
    const [cardAction, setCardAction] = useState<IntroAiAction | null>(null);
    const [cardOpen, setCardOpen] = useState(false);
    const [cardError, setCardError] = useState("");
    /** 运行态：点完立刻开弹窗给「生成中」占位，避免用户以为没反应（D14）。 */
    const [aiRunning, setAiRunning] = useState<IntroAiAction | null>(null);
    /** 面板级在途锁（ref 同步判定）：无论调用方点几次，同时在飞的只有一个请求。 */
    const aiBusyRef = useRef(false);

    /** 手写内容＝合成基准：手动编辑时更新；采纳结果不回写基准（防多次采纳叠加）。 */
    const baseRef = useRef("");

    /** 采纳成功后收尾：关弹窗（确认写回＝弹窗自动关）。 */
    const closeCard = useCallback(() => setCardOpen(false), []);

    /** 缓存命中：只开弹窗展示既有结果，不发请求（D9）。 */
    const openCached = useCallback((action: IntroAiAction) => {
      setCards((prev) => (prev[action] ? { ...prev, [action]: { ...prev[action]!, cached: true } } : prev));
      setCardError("");
      setCardAction(action);
      setCardOpen(true);
    }, []);

    /** 起草三问答案（关弹窗不丢）与三卡选中下标（每批复位到第一条、重开保持上次选中）。
     *  选中下标只存 ref（adopt 闭包读最新），视觉由候选卡内的本地 state 跟随 initialPick；
     *  候选数据/批次号/当前卡形态也存 ref——「重开走缓存」要按最新状态重建卡，不能复用旧
     *  元素快照（否则高亮与写回失配的 P2 会从另一条路径回来）。 */
    const draftAnswersRef = useRef<DraftAnswerState>({ protagonist: "", taste: "", musts: "" });
    const draftPickRef = useRef(0);
    const draftCandsRef = useRef<Array<{ label: string; synopsis: string }>>([]);
    const draftBatchRef = useRef(0);
    const draftCardIsFormRef = useRef(false);
    /** runDraft 晚于 openDraftForm 定义（互相引用），经 ref 取最新实现。 */
    const runDraftRef = useRef<() => void>(() => {});

    /** 起草第一步：开弹窗出三问表单（不发请求；2026-10-29 拍板：只凭题材信息量不足）。 */
    const openDraftForm = useCallback(() => {
      draftCardIsFormRef.current = true;
      setCardError("");
      setCardAction("draft");
      setCardOpen(true);
      setCards((prev) => ({
        ...prev,
        draft: {
          label: "AI 起草 · 先回答三个小问题",
          kind: "text",
          cached: false,
          uiOnly: true,
          node: (
            <DraftInterviewForm
              initial={draftAnswersRef.current}
              onChange={(v) => {
                draftAnswersRef.current = v;
              }}
              onSubmit={() => runDraftRef.current()}
            />
          ),
        },
      }));
    }, []);

    /** 三候选卡（按 ref 最新数据重建；initialPick 让高亮与写回同源，批次 key 强制重挂）。 */
    const showDraftResults = useCallback((cached: boolean, initialPick: number) => {
      draftCardIsFormRef.current = false;
      const cands = draftCandsRef.current;
      setCardError("");
      setCardAction("draft");
      setCardOpen(true);
      setCards((prev) => ({
        ...prev,
        draft: {
          label: "AI 起草 · 挑一条填入",
          kind: "text",
          adoptText: "填入所选简介",
          cached,
          node: (
            <DraftCandidatePicker
              key={`draft-batch-${draftBatchRef.current}`}
              candidates={cands}
              initialPick={initialPick}
              onPick={(i) => {
                draftPickRef.current = i;
              }}
              onEditQuestions={openDraftForm}
            />
          ),
          adopt: cands.length
            ? () => {
                const picked = cands[Math.min(draftPickRef.current, cands.length - 1)] ?? cands[0];
                const next = picked.synopsis.slice(0, INTRO_MAX_LEN);
                closeCard();
                void streamSynopsisRef.current?.(next, picked.label).catch((e) => {
                  toast.error((e as Error)?.message || "简介没保存上——内容还在，重试一次");
                });
              }
            : undefined,
        },
      }));
    }, [openDraftForm, closeCard]);

    const runRequest = useCallback(
      async (action: IntroAiAction, content: string, answers?: DraftAnswers) => {
        aiBusyRef.current = true;
        setAiRunning(action);
        setCardError("");
        setCardAction(action);
        setCardOpen(true);
        try {
          const r = await introAi(action, { title: novelName ?? "", content, answers }, projectId);
          if (action === "introspect") {
            introspectedRef.current = true;
            const segs = r.six_segments ?? [];
            const hits = r.taboo?.hits ?? [];
            setCards((prev) => ({
              ...prev,
              [action]: {
                label: "AI 体检 · 六段逐项",
                kind: "report",
                cached: false,
                node: (
                  <>
                    {/* 行名按模板单源顺序渲染（后端只提供 status/note），保证与六段模板逐字一致 */}
                    <div className="chk-grid">
                    {INTRO_SEGMENTS.map((seg) => {
                      const s = segs.find((x) => x.name === seg.name);
                      return (
                        <div className="chk-line" key={seg.name}>
                          <span className="chk-name">{seg.name}</span>
                          <span className={`chk-res ${s?.status === "ok" ? "ok" : "miss"}`}>
                            {s?.status === "ok" ? "达标" : "缺失"}
                          </span>
                          <span className="chk-note">{s?.note ?? s?.excerpt ?? ""}</span>
                        </div>
                      );
                    })}
                    </div>
                    <p style={{ margin: "8px 0 0", fontSize: 11.5, color: "var(--muted)" }}>
                      禁忌扫描：
                      {hits.length
                        ? hits.map((h) => h.rule).join(" / ")
                        : `无 ${TABOO_RULES.join(" / ")}`}
                      {r.verdict ? ` · 结论：${r.verdict}` : ""}
                    </p>
                    {/* 标题对照（D21）：只提示、不提供改书名入口——改不改由作者自己决定 */}
                    {r.title_check && (
                      <div className="title-check" data-od-id="intro-title-check">
                        <span className={`tc-res ${r.title_check.fit === "ok" ? "ok" : "warn"}`}>
                          {TITLE_FIT_LABEL[r.title_check.fit]}
                        </span>
                        {r.title_check.note && <span className="tc-note">{r.title_check.note}</span>}
                        {r.title_check.suggestions.length > 0 && (
                          <span className="tc-sug">
                            可考虑：
                            {r.title_check.suggestions.map((s) => (
                              <span className="tc-chip" key={s}>
                                {s}
                              </span>
                            ))}
                            <span className="tc-tip">（仅供参考，改不改由你定）</span>
                          </span>
                        )}
                      </div>
                    )}
                  </>
                ),
              },
            }));
          } else if (action === "fill") {
            const miss = r.missing ?? [];
            setCards((prev) => ({
              ...prev,
              [action]: {
                label: "补全缺失 · 候选如下，采纳才插入",
                kind: "text",
                adoptText: "采纳 · 替换为补全后的简介",
                cached: false,
                node: (
                  <div>
                    {miss.length ? (
                      miss.map((m) => (
                        <p key={m.name} style={{ margin: "4px 0" }}>
                          <b>{m.name}</b>：{m.candidate}
                        </p>
                      ))
                    ) : (
                      <p style={{ margin: 0 }}>无需补，六段都齐了。</p>
                    )}
                  </div>
                ),
                adopt: miss.length
                  ? () => {
                      // 采纳＝**清空原输入、用「手写基准 + 本次候选」整段重写**：
                      // 基准只在手动编辑时更新，故连续采纳不同候选不会层层叠加
                      const base = baseRef.current.trim();
                      const add = miss
                        .map((m) => m.candidate)
                        .join("")
                        .trim();
                      const next = (base ? `${base}。${add}` : add).slice(0, INTRO_MAX_LEN);
                      closeCard();
                      void streamSynopsisRef
                        .current?.(
                          next,
                          "补缺失",
                          `已采纳「补全缺失」，简介 ${synopsisRef.current.length} 字 → ${next.length} 字`,
                        )
                        .then(() => {
                          toast.success(
                            next.length >= INTRO_MAX_LEN
                              ? "已写进简介并保存（到 500 字上限，尾部截断）"
                              : "已写进简介并保存，可继续改",
                          );
                        })
                        .catch((e) => {
                          toast.error(
                            (e as Error)?.message || "简介没保存上——内容还在，重试一次",
                          );
                        });
                    }
                  : undefined,
              },
            }));
          } else if (action === "draft") {
            const cands = r.candidates ?? [];
            // 每批复位：选中第一条；数据与批次号更新后按最新状态重建卡
            draftCandsRef.current = cands;
            draftBatchRef.current += 1;
            draftPickRef.current = 0;
            showDraftResults(false, 0);
          } else {
            const polished = r.polished ?? "";
            setCards((prev) => ({
              ...prev,
              [action]: {
                label: "润色 · 前后对照，采纳才替换",
                kind: "text",
                adoptText: "采纳 · 替换简介",
                cached: false,
                node: (
                  <div>
                    <p style={{ margin: "4px 0", color: "var(--muted)" }}>原句：{r.original ?? ""}</p>
                    <p style={{ margin: "4px 0" }}>
                      <b>润后</b>：{polished}
                    </p>
                  </div>
                ),
                adopt: polished
                  ? () => {
                      const next = polished.slice(0, INTRO_MAX_LEN);
                      closeCard();
                      void streamSynopsisRef
                        .current?.(
                          next,
                          "润色",
                          `已采纳「润色」，简介 ${synopsisRef.current.length} 字 → ${next.length} 字`,
                        )
                        .then(() => toast.success("已写进简介并保存，可随时改"))
                        .catch((e) => {
                          toast.error(
                            (e as Error)?.message || "简介没保存上——内容还在，重试一次",
                          );
                        });
                    }
                  : undefined,
              },
            }));
          }
          setVersions((prev) => ({ ...prev, [action]: (prev[action] ?? 0) + 1 }));
        } catch (e: unknown) {
          const reason = aiBlockReason(e);
          const msg =
            reason === "member_required"
              ? "AI 是会员功能，开通套餐后解锁"
              : reason === "no_key"
                ? (e as Error).message || "先去「模型配置」添加 API Key"
                : reason === "missing_model" || reason === "invalid"
                  ? "先在本书选择模型"
                  : (e as Error).message || "暂不可用，请重试";
          if (cards[action]) {
            setCardError(msg); // 有缓存：错误体进弹窗，旧版仍在
          } else if (reason === "member_required" || reason === "no_key" || reason === "missing_model" || reason === "invalid") {
            setCardOpen(false); // 无缓存＋门控类：关弹窗走 toast 分流
            toast.info(msg);
          } else {
            setCardError(msg); // 其余失败：弹窗滞留展示错误体（可换一个重试）
          }
        } finally {
          aiBusyRef.current = false;
          setAiRunning(null);
        }
      },
      [novelName, projectId, closeCard, cards, showDraftResults],
    );

    /** 起草请求：三问答案随请求走（runRequest 的 draft 分支渲染三候选卡）。 */
    const runDraft = useCallback(() => {
      void runRequest("draft", synopsisRef.current, draftAnswersRef.current);
    }, [runRequest]);
    useEffect(() => {
      runDraftRef.current = runDraft;
    }, [runDraft]);

    const runAi = useCallback(
      async (action: IntroAiAction) => {
        if (aiBusyRef.current) return; // 已有在途请求：忽略重复触发
        const content = synopsis;
        if (action === "introspect" && !content.trim()) {
          toast.info("先写两句简介，体检才有东西可查");
          return;
        }
        if (action === "fill" && !introspectedRef.current) {
          toast.info("先点「体检」，AI 才知道缺哪段");
          return;
        }
        if (action === "draft") {
          // 起草两段式：表单卡重开＝回表单；结果卡重开＝按最新选中态重建候选卡（D9）
          if (cards.draft) {
            if (draftCardIsFormRef.current) openDraftForm();
            else showDraftResults(true, draftPickRef.current);
          } else {
            openDraftForm();
          }
          return;
        }
        if (cards[action]) {
          openCached(action); // 重开＝展示缓存，不重复生成（D9）
          return;
        }
        await runRequest(action, content);
      },
      [synopsis, cards, openCached, runRequest, openDraftForm, showDraftResults],
    );

    /** 采纳卡写回：共享 hook 逐字填空 → 字段级保存 → 回执撤销。 */
    const streamSynopsis = useCallback(
      async (text: string, label?: string, recordText?: string, auto?: boolean) => {
        const full = String(text ?? "").slice(0, INTRO_MAX_LEN);
        if (!full.trim()) throw new Error("这条候选是空的，没法写进简介");
        const prev = synopsisRef.current;
        setFilling(true);
        try {
          return await applyPatchVisible(
            { synopsis: full },
            {
              label,
              receipt: "已写进简介并保存。",
              recordText:
                recordText ??
                `已采纳「AI 起草${label ? ` · ${label}` : ""}」，简介 ${prev.length} 字 → ${full.length} 字`,
              announce: "已写进简介。",
              source: auto ? "auto" : "adopt",
            },
          );
        } catch (e) {
          if (e instanceof AutoWriteSkippedError) {
            toast.info("AI 已写进书里；你正在改的地方没有覆盖，按你的版本保留。");
            return null;
          }
          throw e;
        } finally {
          setFilling(false);
        }
      },
      [applyPatchVisible],
    );
    useEffect(() => {
      streamSynopsisRef.current = streamSynopsis;
    }, [streamSynopsis]);

    useImperativeHandle(
      ref,
      () => ({
        save,
        isEmpty: () => !synopsis.trim(),
        focus: () => taRef.current?.focus(),
        runAi,
        markDirty,
        streamSynopsis,
        isReady: () => loadedRef.current && !loadErrorRef.current,
        clearAi: () => {
          setCards({});
          setVersions({});
          setCardAction(null);
          setCardOpen(false);
          setCardError("");
        },
        hasIntrospected: () => introspectedRef.current,
      }),
      [save, synopsis, runAi, markDirty, streamSynopsis],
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
              baseRef.current = e.target.value; // 手动编辑＝新的合成基准
              setSynopsis(e.target.value);
            }}
            onBlur={() => setTextHint(synopsis !== baseTextRef.current)}
          />
          <RestoreHint
            show={textHint}
            onRestore={() => {
              editedRef.current = true;
              baseRef.current = baseTextRef.current;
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

        {/* AI 出卡确认弹窗：四能力共用（关闭即弃；缓存重开免请求） */}
        <AiCardModal
          open={cardOpen && cardAction !== null}
          card={cardAction ? cards[cardAction] ?? null : null}
          running={cardAction !== null && aiRunning === cardAction}
          error={cardAction !== null && aiRunning !== cardAction ? cardError : undefined}
          version={cardAction ? versions[cardAction] : undefined}
          onClose={() => setCardOpen(false)}
          onRegenerate={
            cardAction
              ? () => {
                  const content = synopsis;
                  if (cardAction === "introspect" && !content.trim()) {
                    toast.info("先写两句简介，体检才有东西可查");
                    return;
                  }
                  void runRequest(
                    cardAction,
                    content,
                    cardAction === "draft" ? draftAnswersRef.current : undefined,
                  );
                }
              : undefined
          }
          data-testid="intro-ai-card"
        />

        <p className="opt" style={{ fontSize: 12, margin: "-6px 0 16px" }}>
          简介会作为后续设定和写作的依据。
        </p>
      </>
    );
  },
);
