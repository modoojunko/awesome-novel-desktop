// Aui2Dock——@agentscope-ai/chat（阿里 Spark Chat）正式版 dock（c-agent-chat-memory
// 批1/批6 定版）。ChatAnywhere 容器＋ref.updateMessage 流式直控＋内置 Markdown。
// 契约保持（writing-assistant spec 全项）：产物卡/授权卡/错误卡真卡面
// （cardConfig）；产物卡「采纳 · 写入」过目写回＋同目标 stale＋已采纳徽标；
// 思考与工具过程＝回合气泡内独立过程泡泡（思考/每次工具各一张，默认单行折叠、
// 点开看全文/详情）；底栏模型/深度思考/授权三控件同排；斜杠命令 /new、
// /compact（命令不进对话历史——后端收口，clear 事件清屏）；线程本地镜像
// （每页签装载一次，切页不丢 live 内容——ChatDock 每线程桶同款语义）；页面切换
// 分隔标记；容量条（≥80% 警示＋/compact 提示）；停止钮断流保底；
// 崩溃兜底由宿主 AuiErrorBoundary 承担。
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { useNavigate } from "react-router-dom";
import { createPortal } from "react-dom";
import {
  WORLD_ENTRY_KEYS,
  WORLD_TOPIC_TO_KEY,
  worldCardAdoptable,
  writeBackChapterFields,
  writeBackCharacter,
  writeBackSettingsField,
  collectStyleDraftFields,
  writeBackStyleFields,
  writeBackVolume,
  writeBackWorld,
} from "@/lib/dockWriteBack";
import { ConfigProvider } from "@agentscope-ai/design";
import { ChatAnywhere, OperateCard, uuid } from "@agentscope-ai/chat";
import type { ChatAnywhereRef } from "@agentscope-ai/chat";
import {
  SparkErrorCircleFill,
  SparkLoadingLine,
  SparkMemoryLine,
  SparkStopCircleLine,
  SparkTrueLine,
} from "@agentscope-ai/icons";
import {
  threadKeyOf,
  matchRegistration,
  setDialogProseEnabled,
  type ChatPageScope,
} from "@/lib/chatRegistry";
import type { FeatureKey } from "@/lib/features";
import { useFeature } from "@/hooks/useTier";
import { useModelStatus } from "@/hooks/useModelStatus";
import { useEnsureModelsFresh } from "@/lib/modelCatalog";
import { ModelPicker } from "@/components/novel/workbench/modals";
import type { FlatModelOption, ModelSelection } from "@/types/api-config";
import {
  streamAssistantChat,
  loadAssistantSession,
  approveGate,
  setPermissionTier,
  adoptAssistantMessage,
  stopAssistantRun,
  getAssistantCapabilities,
} from "@/lib/chatApi";
import { CardBody, _clip } from "./CardBody";
// 卡面事件翻译单一映射（c-agent-card-protocol-unify）：live/replay 共用 protocol，
// 形状知识只活在该模块——组件内不再出现事件/落库形状判断
import {
  cardTargetKey,
  errorCard,
  mapLiveCardEvent,
  mapReplayMessage,
  type ArtifactCardData,
  type GateCardData,
  type MirrorEntry,
  type PlanCardData,
  type PlanItem,
  type ReplayMsg,
} from "./protocol";
import { conversationToMarkdown } from "@/lib/chatCopy";
import { stripToolMarkup } from "@/lib/stripToolMarkup";
import { useAssistantSyncRuntime } from "@/lib/assistantSync/useAssistantSyncRuntime";
import {
  useAssistantSyncSession,
  useChatMessageBridge,
} from "@/lib/assistantSync/useAssistantSync";
import type {
  AssistantLocalEcho,
  ChatInteractionCardData,
  ChatPlanCardData,
  ChatPolicyGateCardData,
  ChatTerminalNoticeData,
  ChatWriteEffectCardData,
} from "@/lib/assistantSync/chatAdapter";
import {
  APPROVAL_RESOLVED_ALREADY_COPY,
  APPROVAL_SUPERSEDED_BODY,
  APPROVAL_SUPERSEDED_CLICK_HINT,
  APPROVAL_SUPERSEDED_LABEL,
  APPROVAL_SUPERSEDES_BANNER,
  APPROVAL_SUPERSEDES_OLD_LABEL,
  buildApprovalCommand,
  type ApprovalDecision,
} from "@/lib/assistantSync/assistantSyncApproval";
import {
  buildUndoEffectCommand,
  classifyUndoEffectFailure,
  UNDO_EFFECT_SUCCESS_MESSAGE,
  writeEffectEntityLabel,
  writeEffectRefreshDomain,
  type UndoEffectFailure,
} from "@/lib/assistantSync/assistantSyncEffect";
import {
  loadPersistedWriteEffects,
  savePersistedWriteEffects,
} from "@/lib/assistantSync/assistantSyncEffectStorage";
import { captureLocalDraftSnapshotBeforeUndo } from "@/lib/localDraftSnapshots";
import {
  AUTH_NEXT_RUN_NOTICE,
  AUTH_TIER_OPTIONS,
  authCommandIdFromRequestId,
  authReceiptPatch,
  buildAuthCommand,
  classifyAuthFailure,
  normalizePolicyTier,
  type AuthFailureView,
  type PolicyTier,
} from "@/lib/assistantSync/assistantSyncAuth";
import { createSyncRequestId } from "@/lib/assistantSync/assistantSyncManager";
import type { CommandReceipt, JsonObject, JsonValue } from "@/lib/assistantSync/protocol";
import type { AssistantSyncCommandEnvelope } from "@/lib/assistantSync/assistantSyncTransport";
import {
  INTERACTION_EDIT_HINT,
  INTERACTION_EVIDENCE_FOOTNOTE,
  PROFILE_PROPOSAL_FOOTNOTE,
  buildInteractionApproveCommand,
  buildInteractionDenyCommand,
  buildInteractionWithdrawCommand,
  interactionCommandResult,
  interactionConfirmLabel,
  interactionConfirmReceipt,
  interactionDenyLabel,
  isAlreadyHandledOutcome,
} from "@/lib/assistantSync/assistantSyncInteraction";
import {
  blockedSubmitFailure,
  classifySubmitFailure,
  isAcceptedSubmitReceipt,
  submitNoticeFromReceipt,
  submitReceiptView,
  type SubmitFailureKind,
  type SubmitFailureView,
  type SubmitNoticeStatus,
} from "@/lib/assistantSync/assistantSyncSubmit";
import {
  buildClearArchivedSessionCommand,
  buildContinueSessionCommand,
  classifyStructureCommandFailure,
  clearArchivedSuccessNotice,
  compactSuccessNotice,
  continueSessionSuccessNotice,
  newSessionSuccessNotice,
  CLEAR_ARCHIVED_CANCEL_BUTTON,
  CLEAR_ARCHIVED_CONFIRM_BODY,
  CLEAR_ARCHIVED_CONFIRM_BUTTON,
  CLEAR_ARCHIVED_CONFIRM_TITLE,
  historySessionStatusLabel,
  historySessionTimeLabel,
  historySessionTitle,
} from "@/lib/assistantSync/assistantSyncHistory";
import { AssistantSyncQueue } from "./AssistantSyncQueue";
// chat.css 的唯一入口曾随 ChatDock 退役被带走（dock 全程裸奔＝抽屉/芯片/卡面全无样式）
import "./chat.css";

/** 授权档位（write_gate 三档；硬地板不受档位影响由后端保证） */
// 授权两层（c-agent-page-ops）：确认/自动；allow_all 存量值行为本等价，前端映射为自动档
const TIER_LABEL: Record<string, string> = {
  confirm_each: "每写必确认",
  allow_book: "自动执行·本书内",
};
// 输入框区授权选择器（OpenWorker Composer 权限选择器形态，阿里件＝Sender/ModeSelect）
const AUTH_OPTIONS: {
  value: string;
  icon: ReactNode;
  label: string;
  selectedLabel: string;
  tooltip: string;
  maxOnly?: boolean;
}[] = AUTH_TIER_OPTIONS.map((option) => ({
  value: option.value,
  icon: <span aria-hidden>{option.value === "allow_book" ? "⚡" : "🛡️"}</span>,
  label: option.label,
  selectedLabel: option.label,
  tooltip: option.tooltip,
  maxOnly: option.maxOnly,
}));
type Tier = keyof typeof TIER_LABEL;

const AUTH_SLASH_TIER: Record<string, Tier> = {
  confirm: "confirm_each",
  each: "confirm_each",
  confirm_each: "confirm_each",
  "确认": "confirm_each",
  "每写必确认": "confirm_each",
  auto: "allow_book",
  book: "allow_book",
  allow_book: "allow_book",
  allow_all: "allow_book",
  "自动": "allow_book",
  "自动执行": "allow_book",
};
const AUTH_SLASH_NAMES: Record<Tier, string> = {
  confirm_each: "每写必确认（默认）",
  allow_book: "自动执行·本书内",
};

type CardMsg = { code: string; data: unknown };

/** dock 写入上下文：卡面组件（在 ChatAnywhere 树内渲染）用它翻卡面态/发回执/
 *  写回后按域请宿主刷新（c-agent-panel-consolidate） */
const DockCtx = createContext<{
  apiRef: { current: ChatAnywhereRef | null };
  up: (entry: MirrorEntry) => void;
  /** 采纳账登记（同目标新卡到货判 stale 的依据） */
  markAdopted: (cardId: string) => void;
  /** 采纳写回后的域刷新上抛（宿主走 dirty 守卫再重载面板） */
  refreshDomain?: (domain: "settings" | "chapters" | "volumes" | "kb") => void;
  /** 简介采纳的流式写回（c-intro-stream-adopt）：宿主把候选正文交给当前简介面板，
   *  面板流式填入输入框、填完再保存；返回落库回执。不在简介面板时返回 null
   *  （卡面回落后台写回+刷新，不阻塞采纳）。 */
  streamSettingsField?: (
    stype: string,
    field: string,
    value: unknown,
    label?: string,
    auto?: boolean,
  ) => Promise<string | null>;
  /** 章纲批量可见写回（c-agent-visible-page-fill）：写步成功后重放；不可见返回 null。 */
  streamChapterFields?: (
    ref: string,
    fields: Record<string, unknown>,
    auto?: boolean,
  ) => Promise<string | null>;
  /** 卷纲批量可见写回：写步成功后重放；不可见返回 null。 */
  /** 文风批量可见写回（c-style-quant-retire-draft-style）：draft_style 卡采纳链；
   *  文风面板未开（无注册）返回 null——回落后台写回（GET 合并 PUT）。 */
  streamStyleFields?: (
    fields: Record<string, unknown>,
  ) => Promise<string | null>;
  streamVolumeFields?: (
    ref: string,
    fields: Record<string, unknown>,
    auto?: boolean,
  ) => Promise<string | null>;
  /** 正文方案卡「开始生成」宿主桥（c-agent-dialog-prose）：确认弹窗与开流在宿主；
   *  onStarted 只在真正开流后回调（弹窗取消则永不回调——卡面不得提前翻「已开始」）；
   *  modelSelection＝按次模型对（c-prose-plan-model-select：选了非本书模型才随行） */
  proseStart?: (
    payload: Record<string, unknown>,
    onStarted?: () => void,
    modelSelection?: ModelSelection,
  ) => void;
  /** 正文方案卡「生成模型」候选（c-prose-plan-model-select）：dock 已取的模型状态
   *  ——默认本书模型、仅本次生效；单模型/未就绪由卡面隐藏选择位 */
  proseModel?: {
    options: FlatModelOption[];
    bookKey: string;
    ready: boolean;
  };
  /** 3.11 计划卡“重新发起”：只预填可编辑说明并聚焦；调用方不得自动发送。 */
  prefillPlanRestart?: (text: string) => void;
  /** 3.5 记忆确认/画像提案命令：稳定 command id 卡面生成，结果由命令回执校准。 */
  postCommand?: (
    command: AssistantSyncCommandEnvelope,
  ) => Promise<CommandReceipt | null>;
  /** 3.5 命令结束（成功/409/失败）统一重取 snapshot，让状态/终稿以服务端为准。 */
  refreshThread?: () => Promise<void>;
} | null>(null);

/** 产物卡（cardConfig 注册：code="artifact"）——复用既有 CardBody，视觉零变化；
 *  「采纳 · 写入」按卡种写回（c-agent-panel-consolidate）：卷纲草案 PUT volumes／
 *  settings 字段卡 GET+merge+PUT settings/<stype>／世界观卡（文本格）merge world／
 *  角色草案卡建卡＋写 name/persona（其余字段在卡上照着补）。
 *  adopted 翻已建卡徽标、同目标新卡把旧卡标 stale。 */

/** 正文方案卡体（c-agent-dialog-prose）：选中写法条目（含理由）＋用户提示词全文
 *  （折叠展示、可展开——作家过目的就是要发给正文模型的东西）＋按次生成模型
 *  （c-prose-plan-model-select：单模型/未就绪不渲染，默认本书模型）。 */
function ProsePlanBody({
  payload,
  model,
}: {
  payload: Record<string, unknown>;
  /** 生成模型选择位（可选：宿主模型未就绪或卡已非草稿态时不传） */
  model?: {
    options: FlatModelOption[];
    bookKey: string;
    value: string;
    onPick: (key: string) => void;
  };
}) {
  const [expanded, setExpanded] = useState(false);
  const picks = Array.isArray(payload.picks)
    ? (payload.picks as Array<Record<string, unknown>>)
    : [];
  const promptText = typeof payload.prompt === "string" ? payload.prompt : "";
  const hasProse = payload.has_existing_prose === true;
  const title = typeof payload.chapter_title === "string" ? payload.chapter_title : "";
  const target = typeof payload.word_target === "number" ? payload.word_target : 2500;
  const PREVIEW_CHARS = 400;
  const preview = expanded ? promptText : promptText.slice(0, PREVIEW_CHARS);
  return (
    <div className="cd-plan" data-testid="prose-plan-body">
      <div className="cd-plan-title">
        《{title}》· 目标 {target} 字
      </div>
      {picks.length ? (
        <ul className="cd-plan-picks" data-testid="prose-plan-picks">
          {picks.map((p, i) => (
            <li key={i}>
              <span
                className={`cd-plan-concept${p.concept === "手法" ? " tech" : ""}`}
              >
                {String(p.concept ?? "")}
              </span>
              <b>{String(p.title ?? "")}</b>
              {p.reason ? <span className="cd-plan-reason">{String(p.reason)}</span> : null}
            </li>
          ))}
        </ul>
      ) : (
        <div className="cd-dim" data-testid="prose-plan-nomatch">
          写法条目未命中——将按本书文风设定生成。
        </div>
      )}
      {hasProse && (
        <div className="cd-plan-warn">本章已有正文——点「开始生成」会清空重写（旧稿先进版本历史）。</div>
      )}
      <div className="cd-plan-prompt">
        <div className="cd-plan-prompt-head">
          <b>用户提示词</b>
          <span className="cd-dim">{promptText.length} 字</span>
          {promptText.length > PREVIEW_CHARS && (
            <button
              type="button"
              className="cd-expand-btn"
              aria-expanded={expanded}
              data-testid="prose-plan-toggle"
              onClick={() => setExpanded((v) => !v)}
            >
              {expanded ? "收起" : "展开全部"}
            </button>
          )}
        </div>
        <pre className={`cd-plan-prompt-text${expanded ? " full" : ""}`}>{preview}</pre>
      </div>
      {model && model.options.length >= 2 && (
        <div className="cd-plan-model" data-testid="prose-plan-model">
          <b>生成模型</b>
          <ModelPicker
            options={model.options}
            value={model.value}
            bookValue={model.bookKey}
            onPick={model.onPick}
            label="生成模型"
            triggerClass="cd-auth-pill cd-model-pill cd-plan-model-pill"
            panelWidth={300}
            triggerTitle="生成模型：仅本次生成生效，不改本书模型"
          />
          <span className="cd-dim">仅本次生成生效，不改本书模型</span>
        </div>
      )}
    </div>
  );
}

type IntroCandidate = { label?: string; synopsis?: string };

/** 简介候选选择卡体（c-agent-intro-card-adopt）：选一条，footer「采纳 · 写入」落简介。 */
function IntroCandidatesBody({
  candidates,
  picked,
  onPick,
  adopted = false,
}: {
  candidates: IntroCandidate[];
  picked: number;
  onPick: (i: number) => void;
  /** 已采纳卡：按钮文案是「换成这条」，提示跟着改，别点名页面上不存在的按钮。 */
  adopted?: boolean;
}) {
  return (
    <div className="cd-intro-candidates" data-testid="intro-candidates">
      {candidates.map((c, i) => {
        const active = picked === i;
        return (
          <button
            key={i}
            type="button"
            className={`cd-intro-candidate${active ? " picked" : ""}`}
            aria-pressed={active}
            data-testid={`intro-candidate-${i}`}
            onClick={() => onPick(i)}
            style={{
              display: "block",
              width: "100%",
              textAlign: "left",
              margin: "0 0 8px",
              padding: "8px 10px",
              borderRadius: 8,
              border: active ? "1.5px solid var(--accent)" : "1px solid var(--border)",
              background: active ? "var(--accent-soft)" : "transparent",
              cursor: "pointer",
              color: "inherit",
              font: "inherit",
            }}
          >
            <b
              style={{
                display: "block",
                fontSize: 12,
                color: active ? "var(--accent)" : "var(--muted)",
                marginBottom: 4,
              }}
            >
              {i + 1} · {c.label || `候选 ${i + 1}`}
            </b>
            <span style={{ display: "block", fontSize: 13, lineHeight: 1.7, whiteSpace: "pre-wrap" }}>
              {c.synopsis || ""}
            </span>
          </button>
        );
      })}
      <p style={{ margin: "2px 0 0", fontSize: 11.5, color: "var(--muted)" }}>
        {adopted
          ? "选一条，点下面「采纳 · 换成这条」；也可以直接说「采纳第 2 条」。"
          : "选一条，点下面「采纳 · 写入」；也可以直接说「采纳第 2 条」。"}
      </p>
    </div>
  );
}

type ArtifactCardViewData = ArtifactCardData & {
  readOnly?: boolean;
  artifactId?: string;
  serverStatus?: string;
  adopted?: boolean;
  stale?: boolean;
  targetKey?: string | null;
  targetVersion?: number | string | null;
  adoptedAt?: string | null;
  origin?: string | null;
};

function ArtifactCard(props: { data: ArtifactCardViewData; id?: string }) {
  const { data, id } = props;
  const ctx = useContext(DockCtx);
  const [busy, setBusy] = useState(false);
  const readOnly = data.readOnly === true;
  const payload = (data.payload ?? {}) as Record<string, unknown>;
  const status = data.status ?? "draft";
  const isVolumeDraft =
    data.kind === "text" &&
    typeof (payload.draft as Record<string, unknown> | undefined) === "object" &&
    payload.vol_no != null;
  // 可写回卡种判定（c-agent-panel-consolidate）：settings 字段卡／世界观文本格卡／角色草案卡
  const isSettingsField = payload.stype != null && payload.field != null && payload.value != null;
  const isWorldCard =
    data.kind === "text" && payload.topic != null && payload.draft != null && payload.vol_no == null;
  const worldAdoptable =
    !isWorldCard || worldCardAdoptable(String(payload.topic ?? ""), payload.value);
  const isCharacterDraft = payload.character_draft != null;
  const isStyleDraft = data.kind === "style_draft";
  // 简介三候选卡（c-agent-intro-card-adopt）：候选在 payload 顶层、带 story.synopsis
  // 写回位置；选一条后 footer 采纳。value 不在 payload（不能默认写第一条）。
  const introCandidates = Array.isArray(payload.candidates)
    ? (payload.candidates as IntroCandidate[]).filter((c) => c && typeof c === "object")
    : [];
  const isIntroDraft =
    data.kind === "text" &&
    payload.stype === "story" &&
    payload.field === "synopsis" &&
    introCandidates.length > 0;
  const [introPick, setIntroPick] = useState(0);
  // 章纲补全卡（settings_og_fill）：只显示填充项；采纳后写进章纲。
  const isOgFill =
    data.kind === "text" && payload.chapter_ref != null && payload.fills != null;
  // 正文方案卡（c-agent-dialog-prose）：不写书——「开始生成」宿主桥开流
  const isProsePlan = data.kind === "prose_plan";
  const adoptable =
    isVolumeDraft ||
    isSettingsField ||
    (isWorldCard && worldAdoptable) ||
    isCharacterDraft ||
    isIntroDraft ||
    isOgFill ||
    isStyleDraft;
  // 简介候选卡是多选一：已采纳后仍保留「换成这条」，否则回放旧会话时只剩
  // 候选与「点下面采纳」的提示、按钮却不见了（2026-12-02 真机实锤）。
  const canAdopt =
    !readOnly &&
    (status === "draft" || status === "stale" || (status === "adopted" && isIntroDraft));
  // 生成模型选择位（c-prose-plan-model-select）：默认本书模型；失效选择（配置被删
  // /模型不在清单）回退本书模型——请求也不得发旧按次对
  const [proseModelKey, setProseModelKey] = useState("");
  const proseModelOptions = ctx?.proseModel?.options ?? [];
  const proseBookKey = ctx?.proseModel?.bookKey ?? "";
  const proseModelValue =
    proseModelKey &&
    proseModelOptions.some((o) => `${o.api_config_id}::${o.model}` === proseModelKey)
      ? proseModelKey
      : proseBookKey;
  /** 按次模型对：仅当所选与本书模型不同才携带（与本书相同＝走本书模型路径） */
  const proseModelSelection = (): ModelSelection | undefined => {
    if (!proseModelValue || proseModelValue === proseBookKey) return undefined;
    const cut = proseModelValue.indexOf("::");
    if (cut <= 0) return undefined;
    return {
      api_config_id: proseModelValue.slice(0, cut),
      model: proseModelValue.slice(cut + 2),
    };
  };

  const adopt = async () => {
    if (readOnly || !id || !data.projectId || !ctx) return;
    setBusy(true);
    // 简介落进当前简介面板（流式填入＋保存）时，面板自己收口——不再走后台
    // 写回后的域刷新（否则结尾重挂输入框，刚看见的填写过程被闪一下）。
    let streamedToPanel = false;
    try {
      let receipt: string;
      if (isVolumeDraft) {
        const draft = (payload.draft ?? {}) as Record<string, unknown>;
        const volNo = payload.vol_no;
        const ref = `vol-${volNo}`;
        const fields: Record<string, unknown> = {
          ...draft,
          title: draft.title ?? draft.name,
          core_conflict: draft.core_conflict ?? draft.conflict,
        };
        delete fields.name;
        delete fields.conflict;
        const visible = ctx.streamVolumeFields
          ? await ctx.streamVolumeFields(ref, fields)
          : null;
        if (visible != null) {
          receipt = visible;
          streamedToPanel = true;
        } else {
          receipt = await writeBackVolume(data.projectId, payload);
        }
      } else if (isSettingsField) {
        const stype = String(payload.stype ?? "");
        const field = String(payload.field ?? "");
        // 可见目标优先：settings 卡（题材五格/简介/主线等）命中注册表时先填入并保存
        const visible = ctx.streamSettingsField
          ? await ctx.streamSettingsField(stype, field, payload.value, String(payload.label ?? ""))
          : null;
        if (visible != null) {
          receipt = visible;
          streamedToPanel = true;
        } else {
          receipt = await writeBackSettingsField(data.projectId, payload);
        }
      } else if (isWorldCard) {
        const topic = String(payload.topic ?? "");
        const key = WORLD_TOPIC_TO_KEY[topic] ?? topic;
        const value = WORLD_ENTRY_KEYS.has(key) ? payload.value : payload.draft;
        // 世界面板可见时先逐字/逐行填入并保存；不可见回落后台写回+刷新。
        const visible = ctx.streamSettingsField
          ? await ctx.streamSettingsField("world", key, value, topic)
          : null;
        if (visible != null) {
          receipt = visible;
          streamedToPanel = true;
        } else {
          receipt = await writeBackWorld(data.projectId, payload);
        }
      } else if (isCharacterDraft) {
        const draft = (payload.character_draft ?? {}) as Record<string, unknown>;
        const visible = ctx.streamSettingsField
          ? await ctx.streamSettingsField("chars", "draft", draft, "")
          : null;
        if (visible != null) {
          receipt = visible;
          streamedToPanel = true;
        } else {
          receipt = await writeBackCharacter(data.projectId, payload);
        }
      } else if (isIntroDraft) {
        const picked = introCandidates[introPick] ?? introCandidates[0];
        const synopsis = String(picked?.synopsis ?? "").trim();
        if (!synopsis) throw new Error("这张卡没有可写入的简介候选。");
        // c-intro-stream-adopt：简介面板开着时，流式填进输入框、填完再保存；
        // 面板没开（别的设定页/别的视图）返回 null，回落后台写回+刷新。
        const streamed = ctx.streamSettingsField
          ? await ctx.streamSettingsField(
              "story",
              "synopsis",
              synopsis,
              String(picked?.label ?? ""),
            )
          : null;
        if (streamed != null) {
          receipt = streamed;
          streamedToPanel = true;
        } else {
          receipt = await writeBackSettingsField(data.projectId, {
            stype: "story",
            field: "synopsis",
            value: synopsis,
          });
        }
      } else if (isStyleDraft) {
        // 文风起草卡（c-style-quant-retire-draft-style）：有值不覆盖——collect 已按
        // keep 标记滤掉有值组；面板开着逐组可见填入，未开回落后台 GET 合并 PUT。
        const fields = collectStyleDraftFields(payload);
        if (!Object.keys(fields).length) {
          throw new Error("三区都有值了——这张卡没有要补的，想换内容直接在文风页改。");
        }
        const visible = ctx.streamStyleFields
          ? await ctx.streamStyleFields(fields)
          : null;
        if (visible != null) {
          receipt = visible;
          streamedToPanel = true;
        } else {
          receipt = await writeBackStyleFields(data.projectId, fields);
        }
      } else if (isOgFill) {
        const ref = String(payload.chapter_ref ?? "");
        const raw = (payload.fills ?? {}) as Record<string, unknown>;
        const fields: Record<string, unknown> = { ...raw };
        if ("changes" in fields) {
          fields.required_changes = fields.changes;
          delete fields.changes;
        }
        if ("mood" in fields) {
          fields.primary_mood = fields.mood;
          delete fields.mood;
        }
        if (!ref || Object.keys(fields).length === 0) {
          throw new Error("这张卡没有可写入的章纲字段。");
        }
        const visible = ctx.streamChapterFields
          ? await ctx.streamChapterFields(ref, fields)
          : null;
        if (visible != null) {
          receipt = visible;
          streamedToPanel = true;
        } else {
          receipt = await writeBackChapterFields(data.projectId, ref, fields);
        }
      } else {
        throw new Error("这张卡没有对应的写入动作——按卡面提示回面板操作。");
      }
      ctx.markAdopted(id);
      if (data.cardId) {
        // 采纳回执落库（best-effort×3 退避）：事件到前端可能早于服务端 append 落卡
        // （404 竞态）——重开书后「已采纳」徽标与 stale 防护不丢
        void (async () => {
          for (let i = 0; i < 3; i += 1) {
            await new Promise((r) => setTimeout(r, 400 * (i + 1)));
            try {
              await adoptAssistantMessage(data.projectId!, data.cardId!);
              return;
            } catch {
              /* 404 竞态重试；三连败放弃（徽标本地已翻，仅回执落库缺失） */
            }
          }
        })();
      }
      ctx.up({ id, role: "assistant", content: "", msgStatus: "finished", cards: [{ code: "artifact", data: { ...data, status: "adopted" } }] });
      // 写回后按域刷新（c-agent-panel-consolidate）：settings 域走宿主 dirty 守卫；
      // 简介流式写回已由面板自己更新输入框并落库，不再重挂面板。
      // 卷纲草案写回＝卷结构变化（c-volume-tree-refresh）→ 发 volumes 域（宿主
      // 据此 refetchTree——0.49.21 真机实锤：0 卷采纳后发 chapters 只刷章数据，
      // 左树/顶栏/空态全是旧快照）。
      if (!streamedToPanel) {
        ctx.refreshDomain?.(
          isSettingsField || isWorldCard || isIntroDraft || isStyleDraft
            ? "settings"
            : isVolumeDraft
              ? "volumes"
              : "chapters",
        );
      }
      ctx.up({ id: `rcpt-${id}`, role: "assistant", content: receipt });
    } catch (e) {
      ctx.up({
        id: `err-${id}`,
        role: "assistant",
        content: "",
        msgStatus: "finished",
        cards: [errorCard((e as Error)?.message || "写入失败")],
      });
    } finally {
      setBusy(false);
    }
  };

  /** 方案卡「开始生成」（c-agent-dialog-prose）：桥接宿主（归档拦截/确认弹窗/
   *  开流都在宿主）。**翻卡与回执只在 onStarted 回调里做**——宿主弹确认框被取消
   *  时生成没发生，卡面必须停在草稿态（review P1：曾同步翻「已开始」）。 */
  const startProse = () => {
    if (readOnly || !id || !ctx?.proseStart) return;
    setBusy(true);
    try {
      ctx.proseStart(payload, () => {
        ctx.markAdopted(id);
        if (data.cardId && data.projectId) {
          const cardId = data.cardId;
          const projectId = data.projectId;
          void (async () => {
            for (let i = 0; i < 3; i += 1) {
              await new Promise((r) => setTimeout(r, 400 * (i + 1)));
              try {
                await adoptAssistantMessage(projectId, cardId);
                return;
              } catch {
                /* 404 竞态重试；三连败放弃（徽标本地已翻，仅回执落库缺失） */
              }
            }
          })();
        }
        ctx.up({ id, role: "assistant", content: "", msgStatus: "finished", cards: [{ code: "artifact", data: { ...data, status: "adopted" } }] });
      }, proseModelSelection());
    } finally {
      setBusy(false);
    }
  };

  return (
    <div
      className="cd-card"
      data-testid={`chat-card-${data.kind}`}
      data-artifact-id={data.artifactId ?? data.cardId}
      data-status={data.serverStatus ?? status}
      data-adopted={data.adopted === true ? "true" : undefined}
      data-stale={data.stale === true ? "true" : undefined}
    >
      <div className="cd-card-head">
        <b>{isProsePlan ? "正文方案" : "产物"}</b>
        {status === "adopted" && (
          <span className="cd-badge ok" data-testid="aui2-artifact-status" data-status="adopted">
            {isProsePlan ? "已开始生成 ✓" : isCharacterDraft ? "已建卡 ✓" : "已采纳 ✓"}
          </span>
        )}
        {status === "stale" && (
          <span className="cd-badge" data-testid="aui2-artifact-status" data-status="stale">
            旧版
          </span>
        )}
      </div>
      {isProsePlan ? (
        <ProsePlanBody
          payload={payload}
          model={
            (status === "draft" || status === "stale") && ctx?.proseModel?.ready
              ? {
                  options: proseModelOptions,
                  bookKey: proseBookKey,
                  value: proseModelValue,
                  onPick: setProseModelKey,
                }
              : undefined
          }
        />
      ) : isIntroDraft ? (
        <IntroCandidatesBody
          candidates={introCandidates}
          picked={introPick}
          onPick={setIntroPick}
          adopted={status === "adopted"}
        />
      ) : (
        <CardBody kind={data.kind} payload={payload} />
      )}
      {canAdopt && (
        <div className="cd-card-foot">
          {isProsePlan && (
            <button
              type="button"
              className="cd-btn primary"
              disabled={busy}
              data-testid="prose-plan-start"
              onClick={startProse}
            >
              开始生成
            </button>
          )}
          {adoptable && (
            <button
              type="button"
              className="cd-btn primary"
              disabled={busy}
              data-testid="chat-adopt"
              onClick={() => void adopt()}
            >
              {busy
                ? "写入中…"
                : status === "adopted"
                  ? "采纳 · 换成这条"
                  : "采纳 · 写入"}
            </button>
          )}
          {isWorldCard && !worldAdoptable ? (
            <span className="cd-dim">
              这张是描述稿——去世界面板手动贴成条目。
            </span>
          ) : status === "stale" ? (
            <span className="cd-dim">
              {isProsePlan ? "已有新方案开生成过——点「开始生成」换成这一版。" : "已有一版采纳过——点采纳就换成这一版。"}
            </span>
          ) : status === "adopted" ? (
            <span className="cd-dim">
              已采纳——想换一条，就在上面另选一个再点。
            </span>
          ) : (
            <span className="cd-dim">
              {isProsePlan ? "过目提示词与写法条目——要改就在对话里说，我重出一张。" : "初稿——觉得哪里要改，直接说。"}
            </span>
          )}
        </div>
      )}
      {readOnly && typeof data.serverStatus === "string" && (
        <div
          data-testid="aui2-artifact-readonly-note"
          style={{ fontSize: 12, color: "var(--muted)", padding: "0 10px 8px" }}
        >
          {status === "adopted"
            ? "已采纳（服务端状态）。"
            : status === "stale"
              ? "旧版（服务端状态）。产物采纳命令暂未开放；不会写入作品。"
              : "产物采纳命令暂未开放；不会写入作品。"}
        </div>
      )}
    </div>
  );
}

type GatePreviewChange = {
  field?: string;
  label?: string;
  before?: unknown;
  after?: unknown;
};

/** 单字段前后对比：默认缩到 80 字，长值给「展开全部」——推送缩减、点开看全文
 *  （boss 2026-11-21：数据要展示全，作家不只看得懂还要看得全）。全文限高滚动，
 *  超大值不撑爆 dock；短值没有展开钮。 */
function GatePreviewField({ change }: { change: GatePreviewChange }) {
  const [expanded, setExpanded] = useState(false);
  const rawOf = (v: unknown) =>
    v == null ? "" : typeof v === "string" ? v.trim() : JSON.stringify(v);
  const before = rawOf(change.before);
  const after = rawOf(change.after);
  const clip = (t: string) => (t === "" ? "（空）" : t.length > 80 ? `${t.slice(0, 80)}…` : t);
  const beforeFull = expanded && before.length > 80;
  const afterFull = expanded && after.length > 80;
  return (
    <div className="cd-preview-field">
      <b className="cd-field-name">{change.label || change.field}</b>
      <div className="cd-diff-line">
        <span className="cd-diff-tag">现在</span>
        <span className={`cd-before${beforeFull ? " cd-field-full" : ""}`}>
          {beforeFull ? before || "（空）" : clip(before)}
        </span>
      </div>
      <div className="cd-diff-line">
        <span className="cd-diff-tag">改成</span>
        <span className={`cd-after${afterFull ? " cd-field-full" : ""}`}>
          {afterFull ? after || "（空）" : clip(after)}
        </span>
      </div>
      {(before.length > 80 || after.length > 80) && (
        <button
          type="button"
          className="cd-expand-btn"
          aria-expanded={expanded}
          data-testid="gate-preview-expand"
          onClick={() => setExpanded((v) => !v)}
        >
          {expanded ? "收起" : "展开全部"}
        </button>
      )}
    </div>
  );
}

/** 3.1 chatAdapter 产出的 Gate 卡兼容字段（v2 带服务端 approval 状态）。 */
type GateCardViewData = GateCardData & {
  status?: string;
  statusLabel?: string;
  actionable?: boolean;
  readOnly?: boolean;
  approvalId?: string;
  supersedesApprovalId?: string | null;
  supersededByApprovalId?: string | null;
  argsHash?: string | null;
  previewHash?: string | null;
  toolPolicyHash?: string | null;
  targetVersions?: JsonValue;
};

/** 会话内按 approval id 定位新卡（含独立适配消息里的 v2 卡）。 */
function focusApprovalCardById(approvalId: string): boolean {
  for (const el of Array.from(
    document.querySelectorAll<HTMLElement>("[data-approval-id]"),
  )) {
    if (el.getAttribute("data-approval-id") === approvalId) {
      el.scrollIntoView?.({ block: "nearest" });
      el.focus?.({ preventScroll: true });
      return true;
    }
  }
  return false;
}

/** 授权卡（cardConfig 注册：code="gate"）——流内批复，批完原地翻卡面态 */
function GateCard(props: { data: GateCardViewData; id?: string }) {
  const { data, id } = props;
  const ctx = useContext(DockCtx);
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const [actionNotice, setActionNotice] = useState<string | null>(null);
  const [staleClickHint, setStaleClickHint] = useState(false);
  const isSyncCard = data.status !== undefined;
  // v2 卡（带 status）：只有 pending 且 actionable 才渲染旧批复按钮；只读/终态
  // 一律展示 statusLabel，绝不误打旧 /assistant/approve 端点。
  const actionable = isSyncCard
    ? data.status === "pending" && data.actionable !== false && data.readOnly !== true
    : !data.expired && !data.resolved;

  const decide = async (decision: "approved" | "denied") => {
    if (!actionable) return; // 只读/终态卡即使被程序化点击也不打任何 approve 端点
    setBusy(true);
    setActionError(null);
    setActionNotice(null);
    if (isSyncCard) {
      // 3.4：v2 只走 /commands 的 approve/deny；旧 approveGate 是 v1 路径。
      try {
        if (!ctx?.postCommand) {
          throw new Error("命令入口尚未就绪，请稍后重试。");
        }
        const receipt = await ctx.postCommand(
          buildApprovalCommand(
            {
              approvalId: data.approvalId ?? data.gateId,
              argsHash: data.argsHash ?? null,
              previewHash: data.previewHash ?? null,
              targetVersions: data.targetVersions,
              toolPolicyHash: data.toolPolicyHash ?? null,
            },
            decision as ApprovalDecision,
          ),
        );
        if (!receipt) throw new Error("命令入口尚未就绪，请稍后重试。");
        const result = ((receipt as unknown as { result?: Record<string, unknown> })
          .result ?? {}) as Record<string, unknown>;
        const outcome =
          typeof result.outcome === "string"
            ? result.outcome
            : typeof receipt.outcome === "string"
              ? receipt.outcome
              : null;
        // 不把“迟到/重复/旧卡”当批准成功；服务端权威状态随后由 reducer 回执补丁和
        // refreshThread snapshot 刷新。reconfirm_required 的旧卡已经是 superseded。
        if (outcome === "already_processed" || outcome === "already_invalidated") {
          setActionNotice(APPROVAL_RESOLVED_ALREADY_COPY);
        }
      } catch (e) {
        const status = (e as { status?: number })?.status;
        if (status === 409) {
          setActionError(APPROVAL_SUPERSEDED_CLICK_HINT);
        } else {
          setActionError(
            (e as Error)?.message || "授权操作没有完成，请稍后重试。",
          );
        }
      } finally {
        try {
          await ctx?.refreshThread?.();
        } catch {
          /* 刷新失败不覆盖已显示的真实状态；follow/重连继续收敛 */
        }
        setBusy(false);
      }
      return;
    }
    try {
      await approveGate(data.projectId, data.gateId, decision);
      if (id && ctx) {
        ctx.up({
          id,
          role: "assistant",
          content: "",
          msgStatus: "finished",
          cards: [{ code: "gate", data: { ...data, resolved: decision } }],
        });
      }
    } catch (e) {
      // 网络/409 失败不等于作者拒绝：保持卡面为真实 pending 状态，只显示可读错误。
      setActionError((e as Error)?.message || "授权操作没有完成，请稍后重试。");
    } finally {
      setBusy(false);
    }
  };

  let statusText: string | null = null;
  if (isSyncCard) {
    statusText = data.statusLabel ?? data.status ?? null;
  } else if (data.expired) {
    statusText = "这张授权单已过期——重新说一声要做的事，我再请你确认。";
  } else if (data.resolved === "approved") {
    statusText = data.humanOnly
      ? "已确认。"
      : "已授权，这一步写进书里了，想反悔随时撤销。";
  } else if (data.resolved === "denied") {
    statusText = "已拒绝，这一步没有执行。";
  }

  const superseded = isSyncCard && data.status === "superseded";

  return (
    <div
      className="cd-card gate"
      data-testid="aui2-auth-card"
      data-approval-id={data.approvalId ?? data.gateId}
      data-status={data.status}
      data-hard-floor={data.humanOnly ? "true" : undefined}
      tabIndex={-1}
      onClick={(event) => {
        if (!superseded) return;
        const target = event.target as HTMLElement | null;
        if (target?.closest("button, a, summary, details, input, textarea, select")) {
          return;
        }
        // 旧卡只提示，不能批准/拒绝；新卡仍通过“查看新的授权卡”定位。
        setStaleClickHint(true);
      }}
    >
      <div className="cd-card-head">
        <b>{data.humanOnly ? "需要你确认" : "授权写入"}</b>
      </div>
      {data.supersedesApprovalId && (
        <div
          data-testid="aui2-gate-supersedes-banner"
          style={{ fontSize: 12.5, color: "var(--warn)", marginBottom: 8 }}
        >
          <div>{APPROVAL_SUPERSEDES_BANNER}</div>
          <div data-testid="aui2-gate-supersedes-old">
            {APPROVAL_SUPERSEDES_OLD_LABEL}
          </div>
        </div>
      )}
      {superseded && (
        <div
          data-testid="aui2-gate-superseded-body"
          style={{ fontSize: 12.5, color: "var(--muted)", marginBottom: 8 }}
        >
          <p style={{ margin: "0 0 4px" }}>{APPROVAL_SUPERSEDED_BODY}</p>
          <div data-testid="aui2-gate-superseded-label">
            {APPROVAL_SUPERSEDED_LABEL}
          </div>
          {data.supersededByApprovalId && (
            <button
              type="button"
              className="cd-btn"
              data-testid="aui2-gate-new-link"
              onClick={() => {
                if (!focusApprovalCardById(data.supersededByApprovalId!)) {
                  setStaleClickHint(true);
                }
              }}
            >
              查看新的授权卡
            </button>
          )}
        </div>
      )}
      {/* 授权卡正文（c-agent-page-ops）：优先字段级前后对比（label＝中文名，
          默认缩减、长值可展开看全文），其次人话摘要（write_gate 兜底给所有写
          工具），都没有才把原始参数收进「看看这一步要改什么」折叠——作家面前
          不摊裸 JSON（2026-11-21 实锤）。 */}
      {(() => {
        const pv = data.preview as
          | {
              changes?: GatePreviewChange[];
              summary?: string;
            }
          | undefined;
        if (pv && Array.isArray(pv.changes) && pv.changes.length > 0) {
          return (
            <div className="cd-preview-fields" data-testid="gate-preview-fields">
              {pv.changes.map((c, i) => (
                <GatePreviewField key={`${c.field ?? c.label ?? i}`} change={c} />
              ))}
            </div>
          );
        }
        if (pv?.summary) {
          return (
            <div className="cd-gate-summary" data-testid="gate-preview-summary">
              {pv.summary}
            </div>
          );
        }
        return (
          <details className="cd-raw">
            <summary>看看这一步要改什么</summary>
            <pre className="cd-preview">{JSON.stringify(data.preview ?? {}, null, 1)}</pre>
          </details>
        );
      })()}
      {actionError && (
        <div
          role="alert"
          data-testid="aui2-gate-error"
          style={{ fontSize: 12, color: "var(--err)", padding: "4px 10px" }}
        >
          {actionError}
        </div>
      )}
      {isSyncCard && actionNotice && (
        <div
          role="status"
          data-testid="aui2-gate-notice"
          style={{ fontSize: 12, color: "var(--muted)", padding: "4px 10px" }}
        >
          {actionNotice}
        </div>
      )}
      {superseded && staleClickHint && (
        <div
          role="status"
          data-testid="aui2-gate-stale-click-hint"
          style={{ fontSize: 12, color: "var(--muted)", padding: "4px 10px" }}
        >
          {APPROVAL_SUPERSEDED_CLICK_HINT}
        </div>
      )}
      {!actionable ? (
        <div
          className="cd-dim"
          data-testid={isSyncCard ? "aui2-gate-status" : undefined}
          style={{ padding: "6px 10px" }}
        >
          {statusText ?? ""}
          {data.failNote ? `（${data.failNote}）` : ""}
        </div>
      ) : (
        <div className="cd-card-foot">
          <button
            type="button"
            className="cd-btn primary"
            disabled={busy}
            data-testid="aui2-gate-approve"
            onClick={() => void decide("approved")}
          >
            {isSyncCard ? "允许" : data.humanOnly ? "确认" : "允许"}
          </button>
          <button
            type="button"
            className="cd-btn"
            disabled={busy}
            data-testid="aui2-gate-deny"
            onClick={() => void decide("denied")}
          >
            拒绝
          </button>
        </div>
      )}
    </div>
  );
}

/** 4.4 服务端 write.effect 回执卡：只对 undoable/未撤销 effect 给“撤销助手这次更新”。 */
function WriteEffectCard({ data }: { data: ChatWriteEffectCardData; id?: string }) {
  const ctx = useContext(DockCtx);
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState(false);
  const [error, setError] = useState<UndoEffectFailure | null>(null);

  useEffect(() => {
    setDone(false);
    setError(null);
    setBusy(false);
  }, [data.effectId]);

  const undone = Boolean(data.undoneAt) || done;
  const showUndo = data.canUndo && !undone;
  const effectValue = (value: unknown): string => {
    if (typeof value === "string") return value;
    if (value === null || value === undefined) return "（空）";
    try {
      return JSON.stringify(value, null, 2);
    } catch {
      return String(value);
    }
  };
  const handleUndo = async () => {
    if (!showUndo || busy) return;
    if (!ctx?.postCommand) {
      setError({
        kind: "failed", code: null, status: null, conflict: false,
        message: "撤销入口尚未就绪，请稍后重试。",
      });
      return;
    }
    setBusy(true);
    setError(null);
    // 4.4：撤销前若表单还有 dirty（含已载入草稿），先按同一规则抓一次
    // 本地内存快照；实际恢复服务端 before 仍由 undo_effect 版本保护决定。
    try {
      captureLocalDraftSnapshotBeforeUndo(
        `${writeEffectEntityLabel(data.entityType)} · ${data.fieldPath}`,
      );
      const receipt = await ctx.postCommand(
        buildUndoEffectCommand(data.effectId, data.versionAfter),
      );
      if (!receipt || receipt.ok === false) {
        throw receipt ?? new Error("撤销没有完成，请稍后重试。");
      }
      const result = receipt.result && typeof receipt.result === "object"
        ? (receipt.result as Record<string, unknown>)
        : {};
      const outcome =
        typeof result.outcome === "string"
          ? result.outcome
          : typeof receipt.outcome === "string"
            ? receipt.outcome
            : null;
      if (outcome && outcome !== "undone") {
        throw Object.assign(new Error("撤销没有完成，请稍后重试。"), {
          code: outcome,
        });
      }
      setDone(true);
    } catch (caught) {
      const failure = classifyUndoEffectFailure(caught);
      if (failure.kind === "already_undone") setDone(true);
      setError(failure);
    } finally {
      setBusy(false);
    }
  };
  const reload = () => {
    if (data.domain) {
      ctx?.refreshDomain?.(data.domain as "settings" | "chapters" | "volumes" | "kb");
    }
  };
  return (
    <div
      className="cd-card"
      data-testid={`write-effect-${data.effectId}`}
      data-effect-id={data.effectId}
      data-entity-type={data.entityType}
      data-field-path={data.fieldPath}
      data-undoable={data.undoable ? "true" : "false"}
      data-undo-version={data.versionAfter ?? ""}
      data-receipt-message-id={data.receiptMessageId ?? ""}
    >
      <div className="cd-card-head">
        <b>助手写入了{writeEffectEntityLabel(data.entityType)}</b>
        <span>{data.fieldPath}</span>
      </div>
      <div data-testid={`write-effect-version-${data.effectId}`} className="cd-dim">
        版本 v{data.versionAfter ?? "?"}（写入前 v{data.versionBefore ?? "?"}）
      </div>
      <details data-testid={`write-effect-details-${data.effectId}`}>
        <summary>查看写入前后</summary>
        <div data-testid={`write-effect-before-${data.effectId}`}>
          写入前：{effectValue(data.before)}
        </div>
        <div data-testid={`write-effect-after-${data.effectId}`}>
          写入后：{effectValue(data.after)}
        </div>
      </details>
      {undone ? (
        <div data-testid={`write-effect-undone-${data.effectId}`}>
          {done && !data.undoReceiptMessageId ? UNDO_EFFECT_SUCCESS_MESSAGE : "已撤销"}
        </div>
      ) : showUndo ? (
        <button
          type="button"
          className="cd-btn"
          data-testid={`write-effect-undo-${data.effectId}`}
          disabled={busy}
          onClick={() => void handleUndo()}
        >
          {busy ? "正在撤销…" : "撤销助手这次更新"}
        </button>
      ) : null}
      {data.undoable && !showUndo && !undone && data.readOnly && (
        <span className="cd-dim">只读 · 这次写入不可操作。</span>
      )}
      {!data.undoable && (
        <span data-testid={`write-effect-not-undoable-${data.effectId}`} className="cd-dim">
          这次写入不可撤销
        </span>
      )}
      {error && (
        <div role="alert" data-testid={`write-effect-error-${data.effectId}`} className="cd-interaction-error">
          <span>{error.message}</span>
          {error.conflict && (
            <button
              type="button"
              className="cd-btn"
              data-testid={`write-effect-reload-${data.effectId}`}
              onClick={reload}
            >
              重新载入
            </button>
          )}
        </div>
      )}
    </div>
  );
}

/** 3.2 策略 gate 事件卡：升级/硬地板/策略拒绝都直接显示服务端 refusal 与结果，
 * 不在前端猜测拒绝或过期。有 approval 记录的审批/硬地板仍由 GateCard 呈现。 */
function PolicyGateCard({ data }: { data: ChatPolicyGateCardData; id?: string }) {
  const upgraded = data.outcome === "upgrade_required";
  const approvalRequired = data.outcome === "approval_required";
  const title = upgraded
    ? "升级后可用"
    : approvalRequired
      ? "需要你确认"
      : "这一步没有执行";
  const fallback = upgraded
    ? data.tierRequired === "max"
      ? "这个要 MAX 档才能让我接。"
      : "这个要 PRO 档才能让我接。"
    : approvalRequired
      ? "这一步需要授权，批准后才会执行。"
      : "这一步没有执行。";
  return (
    <div
      className="cd-card gate"
      data-testid={
        upgraded
          ? "aui2-upgrade-card"
          : approvalRequired && data.humanOnly
            ? "aui2-hard-floor-card"
            : "aui2-policy-gate-card"
      }
      data-outcome={data.outcome}
      data-feature={data.feature ?? undefined}
      data-tier-required={data.tierRequired ?? undefined}
      data-human-only={data.humanOnly ? "true" : undefined}
    >
      <div className="cd-card-head">
        <b>{title}</b>
      </div>
      <div
        data-testid="aui2-policy-gate-message"
        style={{ fontSize: 13, lineHeight: 1.65 }}
      >
        {data.refusal || fallback}
      </div>
      {upgraded && data.tierRequired && (
        <div
          data-testid="aui2-upgrade-tier"
          className="cd-dim"
          style={{ fontSize: 12 }}
        >
          需要 {String(data.tierRequired).toUpperCase()} 档
        </div>
      )}
      {data.humanOnly && (
        <div
          data-testid="aui2-policy-gate-human-only"
          className="cd-dim"
          style={{ fontSize: 12 }}
        >
          始终需要你本人确认
        </div>
      )}
    </div>
  );
}

export type TraceCardData = {
  /** 思考增量累计（回看全文） */
  thinking: string;
  /** 工具步摘要（`tool ✓ — note`；summary 取首段工具名） */
  steps: string[];
  /** 生成中＝展开；收口后折叠（回看不丢） */
  live: boolean;
  /** 回放去重计数（boss 拍板 2026-11-19）：同签名历史轨迹合并为一张「同样步骤 ×N」，
   *  每轮问答读一遍当前章会攒出成排 1 步卡，回看一张就够。实时运行不计数。 */
  count?: number;
};

/** 思考与轨迹卡（cardConfig 注册：code="trace"）——生成中实时展开，收口折叠回看 */
function TraceCard({ data }: { data: TraceCardData }) {
  const { thinking, steps, live, count } = data;
  const hasBody = Boolean(thinking.trim() || steps.length);
  if (!hasBody) return null;
  const names = [...new Set(steps.map((x) => x.split(" ")[0]))].join("、");
  return (
    <details className="cd-trace" data-testid="chat-trace" open={live && Boolean(thinking.trim())}>
      <summary>
        {live
          ? "思考与轨迹（进行中）"
          : count && count > 1
            ? `运行轨迹（同样步骤 ×${count}：${names}）`
            : `运行轨迹（${steps.length} 步${names ? `：${names}` : ""}）`}
      </summary>
      {thinking.trim() && <pre>{stripToolMarkup(_clip(thinking, 2000))}</pre>}
      {steps.length > 0 && (
        <ul>
          {steps.map((st, i) => {
            const [tool, ...rest] = st.split(" ");
            return (
              <li key={i}>
                <b>{tool}</b>
                {rest.length > 0 && <span> {rest.join(" ")}</span>}
              </li>
            );
          })}
        </ul>
      )}
    </details>
  );
}

/** 过程泡泡（c-agent-thinking-bubbles）：思考与每次工具调用各自一张 OperateCard——
 *  默认单行折叠、点开看全文/详情，和正文区分。挂在本回合 assistant 消息的 cards 上，
 *  库先渲染卡片再渲染正文（过程在上、回答在下，coding agent 同款顺序）。 */
export type ProcApiCall = {
  op: string;
  model: string;
  ms: number;
  tokens_in: number;
  tokens_out: number;
  ok: boolean;
};

export type TraceThinkingData = {
  text: string;
  /** 仍在流式思考→头「思考中」+ 转圈 */
  live?: boolean;
};

export type TraceToolData = {
  tool: string;
  /** 模型这一步的打算（step_start.label） */
  label?: string;
  /** 结果摘要（step_end.resultNote） */
  note?: string;
  /** 本步参数 JSON 预览（截断 ≤600 字） */
  args?: string;
  ok?: boolean;
  running?: boolean;
  interrupted?: boolean;
  apiCalls?: ProcApiCall[];
};

/** 过程进度行（列表首）：真实事件/计时派生，不渲染假进度 */
export type TraceStatusData = {
  live: boolean;
  startedAt?: number;
  endedAt?: number;
  failed?: boolean;
  /** 已完成的工具步数 */
  stepCount: number;
  /** 当前步序（运行中从 1 起；收口不用） */
  stepNo?: number;
  /** 当前动作：思考中/正在执行 X/整理回答/等待授权 */
  current?: string;
};

type ProcThinkingItem = { kind: "thinking"; id: string; text: string; live?: boolean };
type ProcToolItem = {
  kind: "tool";
  id: string;
  stepId?: string;
  tool: string;
  label?: string;
  note?: string;
  args?: string;
  ok?: boolean;
  running?: boolean;
  interrupted?: boolean;
  apiCalls?: ProcApiCall[];
};
type ProcItem = ProcThinkingItem | ProcToolItem;

/** 停滞自愈拉平上限：120s（服务端 run 若仍在跑，最多等这么久再报超时） */
const STALL_SYNC_TIMEOUT_MS = 120_000;
/** 停滞自愈轮询间隔 */
const STALL_SYNC_POLL_MS = 5_000;
/** 单拍会话拉取超时（review P1：fetch 无超时——网络挂起时 await 永不返回会
 *  绕过 120s 上限，「同步中」永久卡死；每拍超时进 catch 走下一拍，deadline 照常生效） */
const STALL_SYNC_FETCH_TIMEOUT_MS = 5_000;

/** 带超时的 promise 包装（loser 侧 timer 清理，避免 unhandled rejection；
 *  onTimeout 供调用方 abort 底层请求释放连接） */
function withTimeout<T>(p: Promise<T>, ms: number, onTimeout?: () => void): Promise<T> {
  return new Promise<T>((resolve, reject) => {
    const timer = setTimeout(() => {
      onTimeout?.();
      reject(new Error("sync fetch timeout"));
    }, ms);
    p.then(
      (v) => {
        clearTimeout(timer);
        resolve(v);
      },
      (e) => {
        clearTimeout(timer);
        reject(e);
      },
    );
  });
}

type ProcBuf = {
  items: ProcItem[];
  live: boolean;
  startedAt: number;
  endedAt?: number;
  failed?: boolean;
  /** 授权卡停车等待作家批复（状态行显示「等待授权」） */
  waiting?: boolean;
  /** 正文已开流（状态行「整理回答」，不再是「等待模型」） */
  replying?: boolean;
  /** 流停滞自愈中（c-agent-sse-stall-selfheal）：状态行「同步中」——会话层
   *  拉平补齐终态期间 */
  syncing?: boolean;
};

type ProcCard = { code: string; id: string; data: unknown };

function fmtElapsed(sec: number): string {
  return sec < 60 ? `${sec} 秒` : `${Math.floor(sec / 60)} 分 ${sec % 60} 秒`;
}

/** 过程缓冲 → 卡片：列首进度行 + 思考/工具卡（顺序＝发生顺序） */
function toProcCards(buf: ProcBuf): ProcCard[] {
  const items = buf.items;
  if (!items.length && !buf.live) return [];
  const toolCount = items.filter((it) => it.kind === "tool").length;
  const running = items.find(
    (it): it is ProcToolItem => it.kind === "tool" && Boolean(it.running),
  );
  const last = items[items.length - 1];
  const thinkingLive = last?.kind === "thinking" && Boolean(last.live);
  const hasInterrupted = items.some(
    (it) => it.kind === "tool" && Boolean(it.interrupted),
  );
  const current = buf.syncing
    ? "同步中"
    : buf.waiting
      ? "等待授权"
      : running
        ? `正在执行 ${running.tool}`
        : thinkingLive
          ? "思考中"
          : buf.live
            ? buf.replying || items.length
              ? "整理回答"
              : "等待模型"
            : undefined;
  const cards: ProcCard[] = [
    {
      code: "trace_status",
      id: "status",
      data: {
        live: buf.live,
        startedAt: buf.startedAt,
        endedAt: buf.endedAt,
        failed: Boolean(buf.failed || (!buf.live && hasInterrupted)),
        stepCount: toolCount,
        stepNo: toolCount + (running ? 0 : 1),
        current,
      } satisfies TraceStatusData,
    },
  ];
  for (const item of items) {
    cards.push(
      item.kind === "thinking"
        ? {
            code: "trace_thinking",
            id: item.id,
            data: { text: item.text, live: item.live } satisfies TraceThinkingData,
          }
        : {
            code: "trace_tool",
            id: item.id,
            data: {
              tool: item.tool,
              label: item.label,
              note: item.note,
              args: item.args,
              ok: item.ok,
              running: item.running,
              interrupted: item.interrupted,
              apiCalls: item.apiCalls,
            } satisfies TraceToolData,
          },
    );
  }
  return cards;
}

/** 历史回放：assistant 行 payload.process → 同序过程卡；无该键＝旧会话走旧轨迹卡 */
function processCardsFromPayload(payload: Record<string, unknown>): ProcCard[] | null {
  const raw = payload?.process;
  if (!Array.isArray(raw) || raw.length === 0) return null;
  const cards: ProcCard[] = [];
  let toolCount = 0;
  let interruptedCount = 0;
  raw.forEach((it, i) => {
    if (!it || typeof it !== "object") return;
    const item = it as Record<string, unknown>;
    if (item.kind === "thinking" && typeof item.text === "string" && item.text.trim()) {
      cards.push({
        code: "trace_thinking",
        id: `think-${i}`,
        data: { text: item.text, live: false } satisfies TraceThinkingData,
      });
    } else if (item.kind === "tool" && typeof item.tool === "string" && item.tool) {
      toolCount += 1;
      if (item.interrupted || item.running) interruptedCount += 1;
      cards.push({
        code: "trace_tool",
        id: `tool-${String(item.stepId || i)}`,
        data: {
          tool: item.tool,
          label: typeof item.label === "string" ? item.label : undefined,
          note: typeof item.note === "string" ? item.note : undefined,
          args: typeof item.args === "string" ? item.args : undefined,
          ok: typeof item.ok === "boolean" ? item.ok : undefined,
          running: false,
          interrupted: Boolean(item.interrupted || item.running),
          apiCalls: Array.isArray(item.apiCalls) ? (item.apiCalls as ProcApiCall[]) : undefined,
        } satisfies TraceToolData,
      });
    }
  });
  if (!cards.length) return null;
  return [
    {
      code: "trace_status",
      id: "status",
      data: {
        live: false,
        failed: interruptedCount > 0,
        stepCount: toolCount,
      } satisfies TraceStatusData,
    },
    ...cards,
  ];
}

/** 进度行（非折叠）：运行中实时走秒；收口/回放只给步数/用时 */
export function TraceStatusCard({ data }: { data: TraceStatusData }) {
  const { live, startedAt, endedAt, failed, stepCount, stepNo, current } = data;
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!live || !startedAt) return;
    const t = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(t);
  }, [live, startedAt]);
  const secs =
    startedAt != null
      ? Math.max(0, Math.round(((endedAt ?? now) - startedAt) / 1000))
      : null;
  const time = secs != null ? fmtElapsed(secs) : "";
  const text = live
    ? `运行中${current ? ` · ${current}` : ""} · 第 ${stepNo ?? 1} 步${time ? ` · 已等 ${time}` : ""}`
    : `${failed ? "已停止" : "完成"} · ${stepCount} 步${time ? ` · 用时 ${time}` : ""}`;
  const icon = live ? (
    <SparkLoadingLine spin />
  ) : failed ? (
    <SparkStopCircleLine />
  ) : (
    <SparkTrueLine />
  );
  return (
    <div className="cd-trace-status" data-testid="chat-trace-status">
      {icon}
      <span>{text}</span>
    </div>
  );
}

/** 思考正文（展开才挂载）：点开即贴最新一行；流式中作家没往上翻就继续跟到底 */
function ThinkingScrollBody({ text }: { text: string }) {
  const clean = stripToolMarkup(text);
  const ref = useRef<HTMLDivElement | null>(null);
  const stickRef = useRef(true);
  useLayoutEffect(() => {
    const el = ref.current;
    if (el && stickRef.current) el.scrollTop = el.scrollHeight;
  }, [text]);
  return (
    <div
      className="cd-proc-think"
      data-testid="chat-proc-thinking-body"
      ref={ref}
      onScroll={(e) => {
        const el = e.currentTarget;
        // 离底 ≤24px 视为仍在跟读；往上翻读旧内容时不抢滚动位置
        stickRef.current = el.scrollHeight - el.scrollTop - el.clientHeight <= 24;
      }}
    >
      {clean}
    </div>
  );
}

function TraceThinkingCard({ data }: { data: TraceThinkingData }) {
  const { text, live } = data;
  return (
    <div className="cd-proc-card" data-testid="chat-proc-thinking">
      <OperateCard
        header={{
          icon: live ? <SparkLoadingLine spin /> : <SparkMemoryLine />,
          title: live ? "思考中" : "思考过程",
        }}
        body={{
          defaultOpen: false,
          children: (
            <OperateCard.LineBody>
              <ThinkingScrollBody text={text} />
            </OperateCard.LineBody>
          ),
        }}
      />
    </div>
  );
}

/** 工具结果摘要里的人话头：读类返回结构化 JSON 时不把裸 JSON 顶在单行头上 */
function toolNoteHead(tool: string, note: string): string {
  const t = note.trim();
  if (!t) return "";
  if (t.startsWith("{") || t.startsWith("[")) {
    return tool.startsWith("read_") ? "已读取" : "已返回";
  }
  return note;
}

function isJsonNote(note: string): boolean {
  const t = note.trim();
  return t.startsWith("{") || t.startsWith("[");
}

function TraceToolCard({ data }: { data: TraceToolData }) {
  const { tool, label, note, args, ok, running, interrupted, apiCalls } = data;
  const failed = ok === false;
  const noteHead = toolNoteHead(tool, note ?? "");
  const icon = running ? (
    <SparkLoadingLine spin />
  ) : interrupted ? (
    <SparkStopCircleLine />
  ) : failed ? (
    <SparkErrorCircleFill />
  ) : (
    <SparkTrueLine />
  );
  const summary = running
    ? label || "正在执行…"
    : interrupted
      ? "被打断"
      : noteHead || (failed ? "没成功" : "已完成");
  const hasDetail = Boolean(label || note || args || apiCalls?.length);
  const apiOps = apiCalls?.length
    ? [...new Set(apiCalls.map((c) => c.op))].join("、")
    : "";
  const apiModels = apiCalls?.length
    ? [...new Set(apiCalls.map((c) => c.model))].join("、")
    : "";
  return (
    <div className="cd-proc-card" data-testid="chat-proc-tool">
      <OperateCard
        header={{ icon, title: tool, description: summary }}
        body={
          hasDetail
            ? {
                defaultOpen: false,
                children: (
                  <OperateCard.LineBody>
                    <div className="cd-proc-detail">
                      {label ? (
                        <div className="cd-proc-line">
                          <b>打算</b>
                          <span>{label}</span>
                        </div>
                      ) : null}
                      {args ? (
                        <div className="cd-proc-line">
                          <b>参数</b>
                          <span className="cd-proc-json">{args}</span>
                        </div>
                      ) : null}
                      {note ? (
                        <div className="cd-proc-line">
                          <b>结果</b>
                          <span className={isJsonNote(note) ? "cd-proc-json" : undefined}>
                            {note}
                          </span>
                        </div>
                      ) : null}
                      {apiCalls?.length ? (
                        <div className="cd-proc-line">
                          <b>模型调用</b>
                          <span>
                            {apiCalls.length} 次 · {apiOps}
                            {apiModels ? ` · ${apiModels}` : ""}
                          </span>
                        </div>
                      ) : null}
                    </div>
                  </OperateCard.LineBody>
                ),
              }
            : undefined
        }
      />
    </div>
  );
}

/** 错误卡（cardConfig 注册：code="error"）——错误以卡收尾并保留已产出内容 */
function ErrorCard({ data }: { data: { message: string } }) {
  return (
    <div className="cd-msg error" data-testid="chat-error">
      <div className="cd-bubble">⚠ {data.message}</div>
    </div>
  );
}

/** 任务计划卡（cardConfig 注册：code="plan"）——多件交付物的逐项进度；
 *  四态映射 §5 状态语言：还没动/在做/做完了/没做成。数据形状见 protocol.ts。
 *  3.11（v2）：终态只读快照 + 终态徽标/说明 + 唯一的“重新发起”手动入口；
 *  旧 UI 的 Protocol PlanCardData 没有 terminalStatus 字段，展示完全不变。 */
const PLAN_LABEL: Record<string, string> = {
  pending: "还没动",
  active: "在做",
  done: "做完了",
  failed: "没做成",
};

type PlanCardViewData = PlanCardData & Partial<ChatPlanCardData>;

const PLAN_TERMINAL_TONE: Record<string, string> = {
  completed: "ok",
  cancelled: "warn",
  failed: "err",
  interrupted: "warn",
  budget_exhausted: "warn",
};

function PlanCard({ data }: { data: PlanCardViewData }) {
  const ctx = useContext(DockCtx);
  const items = data.plan?.items ?? [];
  if (!items.length) return null;
  const done = items.filter((it) => it.status === "done").length;
  const undone = data.incomplete ?? items.length - done;
  const syncPlan = "terminalStatus" in data;
  const terminalStatus = data.terminalStatus ?? null;
  const terminalBadge = data.terminalBadge ?? null;
  // live 且属于当前 run：给出非终态的进行中读数；没有终态证据时不伪造徽标。
  const liveBadge = syncPlan && !terminalStatus && data.live === true ? "进行中" : null;
  const badge = terminalBadge ?? liveBadge;
  const tone = terminalStatus
    ? PLAN_TERMINAL_TONE[terminalStatus] ?? "warn"
    : "warn";
  const showRestart =
    syncPlan && data.canRestart === true && Boolean(data.restartPrefill);
  return (
    <div
      className="cd-card cd-plan"
      data-testid="chat-plan"
      data-terminal={terminalStatus ?? undefined}
      data-readonly={syncPlan ? String(data.readOnly === true) : undefined}
    >
      <div className="cd-card-head">
        <b>这次要做的事</b>
        <span className="cd-plan-head-right">
          {badge && (
            <span
              className={`cd-badge ${tone}`}
              data-testid="chat-plan-badge"
              data-status={terminalStatus ?? "running"}
            >
              {badge}
            </span>
          )}
          <span className="cd-dim">
            {undone > 0 ? `做完 ${done} 件 · 还有 ${undone} 件没做` : "都做完了"}
          </span>
        </span>
      </div>
      <div className="cd-plan-list">
        {items.map((it, i) => {
          const raw = PLAN_LABEL[it.status] ? it.status : "pending";
          // 终态后“在做/生成中”一律结算为未完成（可执行状态不再展示）。
          const st = syncPlan && terminalStatus && raw === "active" ? "pending" : raw;
          const label =
            syncPlan && terminalStatus && st === "pending" ? "未完成" : PLAN_LABEL[st];
          return (
            <div className="cd-plan-item" data-state={st} key={it.id ?? i}>
              <span className="cd-plan-dot">
                {st === "done" ? "✓" : st === "failed" ? "!" : st === "active" ? "·" : ""}
              </span>
              <span className="cd-plan-name">{it.title}</span>
              <span className="cd-plan-st">{label}</span>
            </div>
          );
        })}
      </div>
      {data.plan.note && <p className="cd-plan-note">{data.plan.note}</p>}
      {syncPlan && data.terminalNote && (
        <p className="cd-plan-note" data-testid="chat-plan-terminal-note">
          {data.terminalNote}
        </p>
      )}
      {syncPlan && data.approvalExpired && (
        <p className="cd-plan-note" data-testid="chat-plan-approval-expired">
          等待确认的授权已过期，这一步没有执行
        </p>
      )}
      {showRestart && data.restartPrefill && (
        <div className="cd-plan-restart" data-testid="chat-plan-restart">
          <button
            type="button"
            className="cd-btn"
            data-testid="chat-plan-restart-btn"
            onClick={() => {
              ctx?.prefillPlanRestart?.(data.restartPrefill!);
            }}
          >
            重新发起
          </button>
          <span
            className="cd-plan-restart-hint"
            data-testid="chat-plan-restart-hint"
          >
            会新建一轮，不会从断点继续，也不会自动执行。发送前可以修改计划。
          </span>
        </div>
      )}
    </div>
  );
}

/** 系统引导动作卡（code="sys_action"）——no_key 等系统 gate 的可点击出口
 *  （action: config_model → 模型配置页；2026-11-18 boss 走查口径：引导要给出口） */
function SysActionCard({ data }: { data: { action?: string; label?: string } }) {
  const navigate = useNavigate();
  const target = data.action === "config_model" || !data.action ? "/config" : null;
  if (!target) return null;
  return (
    <div className="cd-msg" data-testid="chat-sys-action">
      <button
        type="button"
        className="cd-btn primary"
        onClick={() => navigate(target)}
      >
        {data.label || "去处理"}
      </button>
    </div>
  );
}

/** 未完成正文的固定标记卡（3.10）：只在服务端终态落库后由 chatAdapter 产出。
 *  断线/重连不产生此卡；completed 也不出卡（页面用 run.terminal 显示“已完成”）。 */
function TerminalNoticeCard(props: { data: ChatTerminalNoticeData; id?: string }) {
  const { data } = props;
  return (
    <div
      className="cd-card chatdock-terminal-notice"
      data-testid="chat-incomplete"
      data-status={data.status ?? ""}
      role="status"
    >
      <div className="cd-card-head">
        <b>{data.label}</b>
      </div>
      {data.approvalExpired && (
        <div className="cd-dim" data-testid="chat-approval-expired-note">
          等待确认的授权已过期，这一步没有执行
        </div>
      )}
    </div>
  );
}

/** 记忆确认/敏感画像提案卡：3.2 只读降级（完整六态按钮属 3.5，未接入）。 */
type InteractionUiAction = "approve" | "deny" | "withdraw";

/** 3.5 记忆确认 / 敏感画像提案卡：六态服务端投影 + 确认/拒绝/修改/撤下命令。
 *  与授权卡区分：这是记忆确认卡，不授权工具、不等待本轮、不锁定输入；
 *  command_id 由卡面按 interaction+revision+final_text 稳定派生。 */
function InteractionCard(props: { data: ChatInteractionCardData; id?: string }) {
  const { data } = props;
  const ctx = useContext(DockCtx);
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(data.finalText);
  const [busy, setBusy] = useState<InteractionUiAction | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const lastActionRef = useRef<{
    action: InteractionUiAction;
    finalText?: string;
  } | null>(null);
  const mountedRef = useRef(true);

  useEffect(
    () => () => {
      mountedRef.current = false;
    },
    [],
  );
  useEffect(() => {
    setEditing(false);
    setDraft(data.finalText);
    setBusy(null);
    setError(null);
    setNotice(null);
    lastActionRef.current = null;
  }, [data.interactionId]);
  useEffect(() => {
    if (data.status !== "pending" || !data.actionable) setEditing(false);
  }, [data.status, data.actionable]);

  const canAct =
    data.status === "pending" &&
    data.actionable === true &&
    !data.readOnly &&
    typeof ctx?.postCommand === "function";
  const source = {
    interactionId: data.interactionId,
    revision: data.revision,
  };

  const run = async (action: InteractionUiAction, finalText?: string): Promise<void> => {
    if (busy) return;
    lastActionRef.current = { action, finalText };
    setBusy(action);
    setError(null);
    setNotice(null);
    let receipt: CommandReceipt | null = null;
    try {
      const command =
        action === "approve"
          ? buildInteractionApproveCommand(source, finalText)
          : action === "deny"
            ? buildInteractionDenyCommand(source)
            : buildInteractionWithdrawCommand(source);
      receipt = (await ctx?.postCommand?.(command)) ?? null;
      if (!receipt) throw new Error("确认卡操作尚未就绪，请稍后重试。");
      const result = interactionCommandResult(receipt);
      const outcome = result?.outcome ?? receipt.outcome ?? null;
      const applied = result ? result.applied : receipt.applied === true;
      if (applied || outcome === "applied") {
        setEditing(false);
        const receiptText = interactionConfirmReceipt(data.kind, action);
        if (receiptText) setNotice(receiptText);
      } else if (isAlreadyHandledOutcome(outcome)) {
        setEditing(false);
        setNotice("这条确认卡已在别处处理或已失效，已按服务端最新状态刷新。");
      } else {
        setError("操作没有生效，请稍后重试。");
      }
    } catch (caught) {
      setError((caught as Error)?.message || "确认卡操作没有成功，请重试。");
    } finally {
      try {
        await ctx?.refreshThread?.();
      } catch {
        /* 刷新失败不覆盖命令回执；后续 follow/重连仍会收敛 */
      }
      if (mountedRef.current) setBusy(null);
    }
  };

  const retryLast = (): void => {
    const last = lastActionRef.current;
    if (!last || busy) return;
    if (last.action === "approve") void run("approve", last.finalText);
    else if (last.action === "deny") void run("deny");
    else void run("withdraw");
  };

  const onConfirm = (): void => {
    if (editing) {
      if (!draft.trim()) {
        setError("修改后的内容不能为空。");
        return;
      }
      const changed = draft !== data.finalText;
      void run("approve", changed ? draft : undefined);
      return;
    }
    void run("approve");
  };

  const onBeginEdit = (): void => {
    setDraft(data.finalText);
    setEditing(true);
    setError(null);
    setNotice(null);
    lastActionRef.current = null;
  };

  const onCancelEdit = (): void => {
    // 取消编辑不发命令、不改服务端状态。
    setEditing(false);
    setDraft(data.finalText);
    setError(null);
    lastActionRef.current = null;
  };

  const focusNewCard = (): void => {
    const targetId = data.supersededById;
    if (!targetId || typeof document === "undefined") return;
    const target = Array.from(
      document.querySelectorAll<HTMLElement>("[data-interaction-id]"),
    ).find((el) => el.dataset.interactionId === targetId);
    target?.scrollIntoView?.({ block: "center" });
    target?.focus?.();
  };

  const hasText = data.finalText.length > 0 || data.originalText.length > 0;
  const approvedEdited = data.status === "approved" && data.edited;
  const disabled = busy !== null;
  return (
    <div
      className="cd-card cd-interaction"
      data-testid="chat-interaction"
      data-interaction-id={data.interactionId}
      data-status={data.status}
      data-readonly={data.readOnly ? "true" : "false"}
      tabIndex={-1}
    >
      <div className="cd-card-head">
        <b>{data.kindLabel}</b>
        <span className="cd-badge" data-testid="chat-interaction-status">
          {data.statusLabel}
        </span>
      </div>
      {approvedEdited ? (
        <div className="cd-interaction-approved">
          <p className="cd-interaction-final" data-testid="chat-interaction-final-text">
            已按你的修改记住：{data.finalText}
          </p>
          <details className="cd-interaction-original" data-testid="chat-interaction-original">
            <summary data-testid="chat-interaction-original-toggle">原提案</summary>
            <p
              className="cd-interaction-original-text"
              data-testid="chat-interaction-original-text"
            >
              原提案：{data.originalText}
            </p>
          </details>
        </div>
      ) : editing && canAct ? (
        <div className="cd-interaction-edit">
          <textarea
            className="cd-interaction-textarea"
            data-testid="chat-interaction-edit-input"
            aria-label="修改确认卡内容"
            value={draft}
            rows={3}
            autoFocus
            onChange={(event) => setDraft(event.target.value)}
            disabled={disabled}
          />
          <p className="cd-interaction-hint" data-testid="chat-interaction-edit-hint">
            {INTERACTION_EDIT_HINT}
          </p>
        </div>
      ) : hasText ? (
        <div className="cd-preview cd-interaction-proposal" data-testid="chat-interaction-proposal">
          {data.finalText}
        </div>
      ) : (
        <pre className="cd-preview">{JSON.stringify(data.payload ?? {}, null, 1)}</pre>
      )}
      {canAct && (
        <div className="cd-interaction-actions">
          {editing ? (
            <>
              <button
                type="button"
                className="cd-btn primary"
                data-testid="chat-interaction-confirm"
                disabled={disabled}
                onClick={onConfirm}
              >
                {interactionConfirmLabel(data.kind, true)}
              </button>
              <button
                type="button"
                className="cd-btn"
                data-testid="chat-interaction-cancel-edit"
                disabled={disabled}
                onClick={onCancelEdit}
              >
                取消编辑
              </button>
            </>
          ) : (
            <>
              <button
                type="button"
                className="cd-btn primary"
                data-testid="chat-interaction-confirm"
                disabled={disabled}
                onClick={onConfirm}
              >
                {interactionConfirmLabel(data.kind, false)}
              </button>
              <button
                type="button"
                className="cd-btn"
                data-testid="chat-interaction-deny"
                disabled={disabled}
                onClick={() => void run("deny")}
              >
                {interactionDenyLabel(data.kind)}
              </button>
              <button
                type="button"
                className="cd-btn"
                data-testid="chat-interaction-edit"
                disabled={disabled}
                onClick={onBeginEdit}
              >
                修改
              </button>
              <button
                type="button"
                className="cd-btn"
                data-testid="chat-interaction-withdraw"
                disabled={disabled}
                onClick={() => void run("withdraw")}
              >
                撤下
              </button>
            </>
          )}
        </div>
      )}
      {error && (
        <div className="cd-interaction-error" role="alert" data-testid="chat-interaction-error">
          <span>{error}</span>
          {canAct && lastActionRef.current && (
            <button
              type="button"
              className="cd-btn"
              data-testid="chat-interaction-retry"
              disabled={disabled}
              onClick={retryLast}
            >
              重试
            </button>
          )}
        </div>
      )}
      {notice && (
        <div className="cd-interaction-notice" role="status" data-testid="chat-interaction-notice">
          {notice}
        </div>
      )}
      {data.status === "superseded" && data.supersededById && (
        <div className="cd-interaction-superseded">
          <button
            type="button"
            className="cd-btn"
            data-testid="chat-interaction-new-card"
            onClick={focusNewCard}
          >
            查看新的确认卡
          </button>
        </div>
      )}
      <div className="cd-card-foot cd-interaction-foot">
        {data.readOnly && (
          <span className="cd-dim" data-testid="chat-interaction-readonly">
            只读 · 这张卡不可操作。
          </span>
        )}
        <p className="cd-interaction-footnote" data-testid="chat-interaction-footnote">
          {INTERACTION_EVIDENCE_FOOTNOTE}
        </p>
        {data.kind === "profile_proposal" && (
          <p
            className="cd-interaction-footnote"
            data-testid="chat-interaction-profile-hint"
          >
            {PROFILE_PROPOSAL_FOOTNOTE}
          </p>
        )}
      </div>
    </div>
  );
}

const CARD_REGISTRY = {
  artifact: ArtifactCard,
  gate: GateCard,
  policy_gate: PolicyGateCard,
  write_effect: WriteEffectCard,
  interaction: InteractionCard,
  terminal_notice: TerminalNoticeCard,
  trace: TraceCard,
  trace_status: TraceStatusCard,
  trace_thinking: TraceThinkingCard,
  trace_tool: TraceToolCard,
  error: ErrorCard,
  sys_action: SysActionCard,
  plan: PlanCard,
};

/** 产物卡数据形状见 protocol.ts（ArtifactCardData/cardTargetKey 已迁出） */

const PAGE_LABELS: Record<string, string> = {
  volume: "卷纲",
  chapter: "章节",
  chars: "设定 · 角色",
  genre: "设定 · 题材",
  premise: "设定 · 主线",
  preview: "预览",
};

/** 3.2 后台 run 摘要里的状态文案（只读展示；终态由服务端事件决定）。 */
function syncRunStatusLabel(status: string): string {
  switch (status) {
    case "running":
      return "运行中";
    case "waiting_approval":
      return "等待授权";
    case "cancelling":
      return "正在停止";
    default:
      return status;
  }
}

function pageLabel(page: string): string {
  if (!page) return "新页面";
  return PAGE_LABELS[page] ?? page;
}

export function Aui2Dock({
  projectId,
  page,
  scope,
  onUpgrade,
  onCloseDrawer,
  onOpenAction,
  onStreamingChange,
  onEffects,
  onEffect,
  pageUnsaved,
  getPageProse,
  autoAsk,
  hostNotice,
  onProsePlanStart,
  streamSettingsField,
  streamChapterFields,
  streamStyleFields,
  streamVolumeFields,
  assistantSyncV2,
  assistantSyncSessionId,
}: {
  projectId: string;
  page: string;
  scope: ChatPageScope;
  /** 权益不足引导（feature 门禁失败时上浮——ChatDock 同款） */
  onUpgrade?: (feature?: FeatureKey) => void;
  /** 窄屏抽屉态关闭（ChatDock 同款） */
  onCloseDrawer?: () => void;
  /** 富交互入口（open 芯片→既有弹窗/检测流——对话不吞弹窗） */
  onOpenAction?: (action: string) => void;
  /** 流式存活上抛（宿主并入树锁定守卫——ChatDock 同款契约） */
  onStreamingChange?: (v: boolean) => void;
  /** agent 写操作后的前端效果回调（NovelWorkspace 按域刷新数据） */
  onEffects?: (effects: { action: string; domain: string; target?: string }[]) => void;
  /** 单条即时 effect（c-agent-nav：navigate 中途翻页——活体事件，不入镜像不落库） */
  onEffect?: (effect: { action: string; domain: string; target?: string; description?: string }) => void;
  /** 页面未保存标记（c-agent-page-ops）：随消息上行进提示词（界面零渲染） */
  pageUnsaved?: string[];
  /** 屏上正文全文 getter（c-agent-prose-checks）：发送时取，随 page_state 上行，
   *  只进后端工具上下文（read_prose_checks），不进提示词 */
  getPageProse?: () => string;
  /** 面板「让助手办」命令式触发（c-agent-panel-consolidate）：seq 变更即自动
   *  提交 message——与手输同一条 submit 链，键校验/域校验/授权梯度零绕过 */
  autoAsk?: { seq: number; message: string };
  /** 宿主回灌通知（c-dock-gen-error-feedback）：seq 变更即往当前线程落一条
   *  错误卡——正文生成失败等宿主侧问题反馈进对话窗口（替代一闪而过的 toast）；
   *  镜像条目与 agent SSE 错误卡同语义（不落库，会话重载后消失） */
  hostNotice?: { seq: number; message: string };
  /** 简介采纳流式写回（c-intro-stream-adopt）：宿主绑定当前简介面板；
   *  返回 null＝没开简介面板，卡面回落后台写回。 */
  streamSettingsField?: (
    stype: string,
    field: string,
    value: unknown,
    label?: string,
    auto?: boolean,
  ) => Promise<string | null>;
  /** 章纲批量可见写回（c-agent-visible-page-fill）：写步成功后重放；不可见返回 null。 */
  streamChapterFields?: (
    ref: string,
    fields: Record<string, unknown>,
    auto?: boolean,
  ) => Promise<string | null>;
  /** 卷纲批量可见写回：写步成功后重放；不可见返回 null。 */
  /** 文风批量可见写回（c-style-quant-retire-draft-style）：draft_style 卡采纳链 */
  streamStyleFields?: (fields: Record<string, unknown>) => Promise<string | null>;
  streamVolumeFields?: (
    ref: string,
    fields: Record<string, unknown>,
    auto?: boolean,
  ) => Promise<string | null>;
  /** 正文方案卡「开始生成」宿主桥（c-agent-dialog-prose）：payload.prompt=卡上
   *  提示词全文、payload.picks=选中写法条目——宿主走归档拦截/确认弹窗/开流；
   *  onStarted 真开流后才回调（取消/拦截不回调，卡面停留草稿态）；
   *  modelSelection＝按次模型对（c-prose-plan-model-select：选了非本书模型才传） */
  onProsePlanStart?: (
    payload: Record<string, unknown>,
    onStarted?: () => void,
    modelSelection?: ModelSelection,
  ) => void;
  /**
   * c-agent-client-sync 3.2：v2 同步默认开启。只有显式传 `assistantSyncV2={false}`
   * 或设 `VITE_ASSISTANT_SYNC_V2=0` 才回退旧 v1 ChatAnywhere 路径。
   * v2 下：书级 overview/scope + 线程 follow 订阅、后台 run 摘要、按 runId 的
   * 独立停止、submit_input 发送（run 中入队不打断）、store/adapter 消息渲染
   * （snapshot / transient / durable settlement），审批/交互/effect 卡按服务端命令
   * 操作；产物采纳仍是 deferred 只读（见 chatAdapter.test.ts）。
   */
  assistantSyncV2?: boolean;
  /**
   * v2 默认路径显式查看某个会话（例如历史只读会话）；省略=跟随线程 current。
   * 历史 UI / 继续此对话仍在 3.7，这里只提供渲染与发送守卫的接点。
   */
  assistantSyncSessionId?: string | null;
}) {
  const threadKey = threadKeyOf(scope);
  const syncV2Enabled =
    assistantSyncV2 ?? import.meta.env.VITE_ASSISTANT_SYNC_V2 !== "0";
  // undefined = 沿用外部 assistantSyncSessionId；null = 显式回线程 current。
  const [syncHistoryViewSessionId, setSyncHistoryViewSessionId] = useState<
    string | null | undefined
  >(undefined);
  const syncPinnedSessionId =
    syncHistoryViewSessionId !== undefined
      ? syncHistoryViewSessionId
      : assistantSyncSessionId ?? null;
  const syncRuntime = useAssistantSyncRuntime({
    novelId: projectId,
    threadKey,
    sessionId: syncPinnedSessionId,
    enabled: syncV2Enabled && Boolean(projectId),
  });
  const apiRef = useRef<ChatAnywhereRef | null>(null);
  const threadKeyRef = useRef(threadKey);
  threadKeyRef.current = threadKey;
  // c-agent-client-sync 3.2 v2 渲染桥：v2 默认开启时用 3.1 store/adapter 的
  // view 写 ChatAnywhere（enabled=false 时不触碰旧 mirror/旧 SSE 装载的画面）。
  const syncSessionId =
    syncPinnedSessionId ?? syncRuntime.thread?.currentSessionId ?? null;
  const [syncEchoes, setSyncEchoes] = useState<AssistantLocalEcho[]>([]);
  const [syncSubmitError, setSyncSubmitError] = useState<string | null>(null);
  const [syncSubmitErrorCode, setSyncSubmitErrorCode] = useState<string | null>(null);
  const [syncSubmitErrorKind, setSyncSubmitErrorKind] = useState<SubmitFailureKind | null>(null);
  const [syncSubmitErrorRetryable, setSyncSubmitErrorRetryable] = useState(false);
  const [syncSubmitNotice, setSyncSubmitNotice] = useState<string | null>(null);
  const [syncSubmitNoticeStatus, setSyncSubmitNoticeStatus] = useState<string | null>(null);
  /** 失败后同一个 text 的重试复用同一 requestId → 同一 command id（服务端幂等）。 */
  const syncPendingSubmitRef = useRef<{ requestId: string; text: string; scopeKey: string } | null>(null);
  /** 同一文本在途重复点击只发一次（ChatAnywhere 在 onSubmit 后会清输入）。 */
  const syncInFlightSubmitRef = useRef<{ requestId: string; text: string; scopeKey: string } | null>(null);
  // 3.7 历史会话面板
  const [syncHistoryOpen, setSyncHistoryOpen] = useState(false);
  const [syncHistoryLoading, setSyncHistoryLoading] = useState(false);
  const [syncHistoryError, setSyncHistoryError] = useState<string | null>(null);
  const [syncHistoryLoadingMore, setSyncHistoryLoadingMore] = useState(false);
  const [syncHistoryClearedIds, setSyncHistoryClearedIds] = useState<string[]>([]);
  const [syncHistoryBusySessionId, setSyncHistoryBusySessionId] = useState<string | null>(null);
  const [syncHistoryClearTarget, setSyncHistoryClearTarget] = useState<{
    id: string;
    title: string;
  } | null>(null);
  const syncSessionView = useAssistantSyncSession(
    syncRuntime.store,
    syncV2Enabled ? syncSessionId : null,
    {
      projectId,
      localEchoes: syncEchoes,
      cardsReadOnly: true,
      allowPlanRestart: true,
      allowInteractionActions: true,
      allowApprovalActions: true,
      allowEffectActions: true,
    },
  );
  const syncView = syncSessionView.view;
  useChatMessageBridge(apiRef, syncView, syncV2Enabled && syncRuntime.enabled);
  // 4.4：页面卸载/刷新后仍可从回执撤销——本机缓存只保存 undoable effect 的
  // 身份/版本/before/after/receipt；服务端仍校验归属与当前版本，不授予授权。
  useEffect(() => {
    if (!syncV2Enabled || !syncRuntime.store) return;
    const persisted = loadPersistedWriteEffects(projectId);
    if (persisted.length > 0) {
      syncRuntime.store.dispatch({
        type: "hydrate_write_effects",
        effects: persisted,
      });
    }
  }, [syncV2Enabled, projectId, syncRuntime.store]);

  // assistant.effect 瞬态 UI 信号：只触发本组件挂载后新到的条目（旧帧/重挂/重连
  // 留下的条目只做 seed 标记，不重放）；同一条目按 session/run/attempt/seq 去重。
  const uiEffectSeenRef = useRef<{ store: object; ids: Set<string> } | null>(null);
  useEffect(() => {
    if (!syncV2Enabled) return;
    const store = syncRuntime.store;
    if (!store) return;
    const effects = syncRuntime.state.uiEffects ?? [];
    const seen = uiEffectSeenRef.current;
    if (!seen || seen.store !== store) {
      // 首次挂载 / 换 store：已有条目视为旧帧，只标记不调用 onEffect。
      uiEffectSeenRef.current = {
        store,
        ids: new Set(effects.map((effect) => effect.id)),
      };
      return;
    }
    const fresh = effects
      .filter((effect) => !seen.ids.has(effect.id))
      .sort((a, b) => a.seq - b.seq);
    for (const effect of fresh) {
      seen.ids.add(effect.id);
      onEffect?.({
        action: effect.action,
        domain: effect.domain,
        ...(effect.target !== null ? { target: effect.target } : {}),
        ...(effect.description !== null
          ? { description: effect.description }
          : {}),
      });
    }
  }, [
    syncV2Enabled,
    syncRuntime.store,
    syncRuntime.state.uiEffects,
    onEffect,
  ]);

  // 4.5：write.effect 事件按域刷新读模型；同一 effect 的写入→撤销各只触发一次。
  const refreshedWriteEffectRef = useRef<Set<string>>(new Set());
  useEffect(() => {
    if (!syncV2Enabled) return;
    const effects = Object.values(syncRuntime.state.writeEffects ?? {});
    const domains = new Set<string>();
    for (const effect of effects) {
      const sig = `${effect.id}:${effect.undoneAt ? "undone" : "written"}`;
      if (refreshedWriteEffectRef.current.has(sig)) continue;
      refreshedWriteEffectRef.current.add(sig);
      const domain = writeEffectRefreshDomain(effect.entityType);
      if (domain) domains.add(domain);
    }
    if (domains.size > 0 && onEffects) {
      onEffects(
        [...domains].map((domain) => ({ action: "refresh", domain })),
      );
    }
  }, [syncV2Enabled, syncRuntime.state.writeEffects, onEffects]);

  // 页面卸载/刷新前的本机 effect 身份缓存（仅当前书，仅 undoable 未撤销项）。
  useEffect(() => {
    if (!syncV2Enabled || !syncRuntime.store) return;
    const latest = syncRuntime.store.getState();
    savePersistedWriteEffects(
      projectId,
      Object.values(latest.writeEffects ?? {}),
    );
  }, [syncV2Enabled, projectId, syncRuntime.store, syncRuntime.state.writeEffects]);
  const syncQueueRef = useRef<HTMLDivElement | null>(null);
  /** scope 镜像（开场白取 greeting 用；scope 是内联对象——进 deps 会循环重装载） */
  const scopeRef = useRef(scope);
  scopeRef.current = scope;
  /** 助手模型候选（底栏模型 pill；默认回落本书模型，不改本书绑定） */
  const modelStatus = useModelStatus(projectId);
  // 进工作台（dock 常驻）即后台保鲜：底栏模型 pill 与弹层清单都跟着 store 更新
  useEnsureModelsFresh();
  const bookModelKey =
    modelStatus.currentConfigId && modelStatus.currentModel
      ? `${modelStatus.currentConfigId}::${modelStatus.currentModel}`
      : "";
  const bookModelKeyRef = useRef(bookModelKey);
  bookModelKeyRef.current = bookModelKey;
  /** 深度思考开关（默认开；按线程记 localStorage——coding agent 底栏语义） */
  const prefsKey = `${projectId}:${threadKey}`;
  const [thinkingOn, setThinkingOn] = useState(true);
  const thinkingOnRef = useRef(true);
  /** 助手模型按会话覆盖（`${api_config_id}::${model}`；空/等于本书模型＝不覆盖） */
  const [modelKey, setModelKey] = useState("");
  useEffect(() => {
    let think = true;
    let savedModel = "";
    try {
      const t = window.localStorage.getItem(`assistant:think:${prefsKey}`);
      think = t !== "0";
      savedModel = window.localStorage.getItem(`assistant:model:${prefsKey}`) ?? "";
    } catch {
      /* localStorage 不可用（隐私模式等）：用默认值，不打断对话 */
    }
    thinkingOnRef.current = think;
    setThinkingOn(think);
    setModelKey(savedModel);
  }, [prefsKey]);
  // 编排形态探测（c-agent-dialog-prose）：env 熔断（ASSISTANT_PROSE_FLOW=off）
  // → 「生成正文」chip 回退直开。探测失败保持缺省开启（fail-open）。
  // 本地 state 镜像仅为了触发重渲染（chips 在渲染期读注册表模块旗标）。
  const [dialogProseOn, setDialogProseOn] = useState(true);
  useEffect(() => {
    void getAssistantCapabilities(projectId)
      .then((c) => {
        setDialogProseEnabled(c.dialog_prose);
        setDialogProseOn(c.dialog_prose);
      })
      .catch(() => {
        setDialogProseEnabled(true);
        setDialogProseOn(true);
      });
  }, [projectId]);
  const optionKeys = new Set(
    modelStatus.modelOptions.map((o) => `${o.api_config_id}::${o.model}`),
  );
  // 失效选择（配置被删/模型不在清单）回退本书模型——请求也不得发旧覆盖对
  const validModelKey = modelKey && optionKeys.has(modelKey) ? modelKey : "";
  const modelKeyRef = useRef(validModelKey);
  modelKeyRef.current = validModelKey;
  const effectiveModelKey = validModelKey || bookModelKey;
  const modelLabel =
    modelStatus.modelOptions.find(
      (o) => `${o.api_config_id}::${o.model}` === effectiveModelKey,
    )?.model || "选模型";
  const toggleThinking = useCallback(() => {
    const next = !thinkingOnRef.current;
    thinkingOnRef.current = next;
    setThinkingOn(next);
    try {
      window.localStorage.setItem(`assistant:think:${prefsKey}`, next ? "1" : "0");
    } catch {
      /* 记不住也不打断：本次生效 */
    }
  }, [prefsKey]);
  const chooseModel = useCallback(
    (key: string) => {
      setModelKey(key);
      try {
        window.localStorage.setItem(`assistant:model:${prefsKey}`, key);
      } catch {
        /* 记不住也不打断：本次生效 */
      }
    },
    [prefsKey],
  );
  /** chips 结构化触发（c-tool-flow 批2）：下一次 submit 携带的 tool_hint */
  const pendingHintRef = useRef<{ tool: string; args: Record<string, unknown> } | null>(null);
  /** 授权档位芯片（会话级 grants；切换即时生效＋持久化，失败回滚上一档） */
  const [tier, setTierState] = useState<Tier>("confirm_each");
  const tierRef = useRef<Tier>("confirm_each");
  // 3.1：书级档位切换走 /auth 命令；失败回滚并给同一 command id 的重试出口。
  const [syncAuthError, setSyncAuthError] = useState<AuthFailureView | null>(null);
  const [syncAuthNotice, setSyncAuthNotice] = useState<string | null>(null);
  const [syncAuthBusy, setSyncAuthBusy] = useState(false);
  const syncAuthRetryRef = useRef<{ target: Tier; commandId: string } | null>(null);
  const syncAuthInFlightRef = useRef<string | null>(null);
  const [authOpen, setAuthOpen] = useState(false); // 授权菜单展开态（输入框底栏 pill）
  const authWrapRef = useRef<HTMLDivElement | null>(null);
  const authMenuRef = useRef<HTMLDivElement | null>(null);
  // 弹层落点（portal 到 body：sender-content 有 overflow:hidden，内联绝对定位会被裁切）
  const [authMenuPos, setAuthMenuPos] = useState<{ left: number; bottom: number } | null>(null);
  /** 流式中止（本地兜底 abort——主路径是 stop 端点协同取消，保收口回执落库） */
  const abortRef = useRef<(() => void) | null>(null);
  /** agent 写操作 effects 缓存（run_end 携带，onDone 时回调宿主） */
  const pendingEffectsRef = useRef<{ action: string; domain: string; target?: string }[]>([]);
  /** 本 run 的可见写入 Promise：onDone 先等其完成再派发 effects，避免刷新打断动画。 */
  const pendingVisibleWritesRef = useRef<Promise<string | null>[]>([]);
  /** 停止当前 run（服务端协同取消优先；端点失败回落本地断流） */
  const stopRun = useCallback(() => {
    if (syncV2Enabled) {
      // v2：停止绑定当前会话/线程的 runId（不用旧按 thread 的 /assistant/stop）。
      const runId = syncView.run?.id ?? syncRuntime.thread?.activeRun?.id ?? null;
      if (runId) void syncRuntime.cancelRun(runId).catch(() => {});
      return;
    }
    const localAbort = abortRef.current;
    stopAssistantRun(projectId, threadKeyRef.current).catch(() => localAbort?.());
  }, [projectId, syncV2Enabled, syncRuntime, syncView.run?.id]);
  /** 流式中（与 onStreamingChange 同源；驱动输入框发送键→方框停止键，见下） */
  const [streaming, setStreaming] = useState(false);
  // 停止钮进输入框（12-12 真机反馈：顶栏「停止」够不着、反手型惯例——发送键
  // 在流式中翻成方框停止键才对）。streaming → ChatAnywhere Sender 内建 loading
  // 语义（loading=true 渲染 ■ 停止键，点击走 onStop 协同取消）单向同步；ref
  // 未就绪（挂载竞速）按帧重试有上限。收口/打断翻回发送键同走此 effect。
  useEffect(() => {
    let raf = 0;
    let tries = 120;
    // v2：发送键始终可用（run 中仍可入队）；停止是下方独立控件，不再由
    // Sender loading 把发送键翻成停止键（发送/停止分离）。
    const apply = (api: ChatAnywhereRef) => api.setLoading(syncV2Enabled ? false : streaming);
    const kick = () => {
      const api = apiRef.current;
      if (api) apply(api);
      else if (tries > 0) {
        tries -= 1;
        raf = requestAnimationFrame(kick);
      }
    };
    kick();
    return () => cancelAnimationFrame(raf);
  }, [streaming, syncV2Enabled]);

  // v2：服务端 durable/queue 已接受这条 requestId 后清掉本地 echo（3.6 之前只做
  // 最小回显；身份仍以服务端 messageId/queue id 为准，ChatAnywhere 里同 id 替换）。
  useEffect(() => {
    if (!syncV2Enabled || syncEchoes.length === 0) return;
    const settled = new Set<string>();
    for (const message of syncView.messages) {
      // local echo 自身的 meta.requestId 也是该 id，不能用它判「已 durable」。
      if (message.meta.source === "durable" && message.meta.requestId) {
        settled.add(message.meta.requestId);
      }
    }
    for (const item of syncRuntime.thread?.queue.items ?? []) {
      if (item.request_id) settled.add(item.request_id);
    }
    if (settled.size === 0) return;
    setSyncEchoes((prev) => {
      const next = prev.filter((echo) => !settled.has(echo.requestId));
      return next.length === prev.length ? prev : next;
    });
  }, [
    syncV2Enabled,
    syncEchoes,
    syncView.messages,
    syncRuntime.thread?.queue.items,
  ]);

  // 换页签/线程时历史面板与只读会话选择必须复位（不把旧线程历史带过去）。
  useEffect(() => {
    setSyncHistoryOpen(false);
    setSyncHistoryViewSessionId(undefined);
    setSyncHistoryError(null);
    setSyncHistoryClearedIds([]);
    setSyncHistoryBusySessionId(null);
    setSyncHistoryClearTarget(null);
  }, [projectId, threadKey]);

  // v2：run 状态上抛宿主（旧路径的 onStreamingChange 只在旧服务事件里调）。
  useEffect(() => {
    if (!syncV2Enabled) return;
    onStreamingChange?.(syncView.streaming);
  }, [syncV2Enabled, syncView.streaming, onStreamingChange]);

  // v2：授权档位只读展示来自新 store（切换命令属后续；UI 在 v2 下禁用旧端点）。
  useEffect(() => {
    if (!syncV2Enabled) return;
    const raw = syncRuntime.state.books[projectId]?.grants.tier;
    const next = normalizePolicyTier(raw) as Tier | null;
    if (next && tierRef.current !== next) {
      tierRef.current = next;
      setTierState(next);
    }
  }, [syncV2Enabled, syncRuntime.state.books, projectId]);

  /** 复制对话反馈（c-chat-copy）：「已复制 ✓」驻留 1.6s 后还原；写不进剪贴板
   *  静默还原（AiCardModal 提示词复制同款口径）。倒计时挂 handler 内——卸载后
   *  setState 为 React 18 安全 no-op，无需 effect 清理。 */
  const [copiedAll, setCopiedAll] = useState(false);
  const copyResetRef = useRef<number | null>(null);
  /** 复制整段对话（c-chat-copy）：ChatAnywhere ref 拿当前会话全量消息 →
   *  纯函数拼 Markdown → 剪贴板。trace 卡/空回执不进（chatCopy 口径）。 */
  const copyConversation = async () => {
    const md = conversationToMarkdown(apiRef.current!.getMessages());
    if (!md) return;
    try {
      await navigator.clipboard.writeText(md);
      if (copyResetRef.current != null) window.clearTimeout(copyResetRef.current);
      // v8 行归因怪癖：执行由「已复制 ✓」文案断言实锤（454 行在 453 行之后），计量恒 0
      /* v8 ignore next */
      copyResetRef.current = window.setTimeout(() => setCopiedAll(false), 1600);
      setCopiedAll(true);
    } catch {
      /* 剪贴板不可写静默还原：不弹错不打断 */
    }
  };
  /** 容量估算（chars/4 同后端口径；装载时以服务端 estTokens 播种） */
  const estCharsRef = useRef(0);
  const [ctx, setCtx] = useState<{ estTokens: number; window: number; pct: number } | null>(null);
  /** 产物卡目标账（同目标 stale 判定）＋已采纳账（不翻 stale） */
  const cardTargetsRef = useRef<Map<string, string>>(new Map());
  const adoptedTargetsRef = useRef<Set<string>>(new Set());
  /**
   * 线程本地镜像（切页接续的关键）：每线程一份消息镜像，装载一次（服务端回放
   * 灌镜像）后切回不再拉服务器——直接重放镜像（live 内容不丢，ChatDock 时代
   * useChatSession 每线程桶的同款语义；跨重启持久仍靠服务端装载）。
   */
  const mirrorRef = useRef<Map<string, MirrorEntry[]>>(new Map());
  const loadedThreadsRef = useRef<Set<string>>(new Set());
  /** 过程泡泡本地账（按 assistant 消息 id：卡片随正文更新不丢步） */
  const procBufRef = useRef<Map<string, ProcBuf>>(new Map());
  /** 当前 delta 段已流文本（narration 收口按内容前缀对账补尾——缺尾修复） */
  const deltaTailRef = useRef<string>("");

  /** 线程镜像 upsert＝唯一写路径（镜像与画面同源不漂移） */
  const threadUp = useCallback((entry: MirrorEntry) => {
    const thread = threadKeyRef.current;
    const bucket = mirrorRef.current.get(thread) ?? [];
    const i = bucket.findIndex((e) => e.id === entry.id);
    if (i >= 0) bucket[i] = { ...bucket[i], ...entry };
    else bucket.push(entry);
    mirrorRef.current.set(thread, bucket);
    apiRef.current?.updateMessage({
      id: entry.id,
      role: entry.role,
      content: entry.content,
      ...(entry.history ? { history: true } : {}),
      ...(entry.msgStatus ? { msgStatus: entry.msgStatus } : {}),
      ...(entry.cards ? { cards: entry.cards } : {}),
    });
  }, []);

  /** dock 上下文（卡面组件翻态/发回执走同一 upsert；采纳账同步登记；写回后域刷新） */
  const markAdopted = useCallback((cardId: string) => {
    adoptedTargetsRef.current.add(cardId);
  }, []);

  /** 收口对账拉平（c-agent-card-protocol-unify 到达性兜底）：实况流中途丢失的
   * 卡面事件（授权卡/产物卡/计划）在流收口时刻按会话档案补齐——吞流从「永久丢」
   * 降级为「收口时补」。只补缺失：条目 id＋卡锚（gateId/cardId——live 与回放
   * id 命名空间不同，须双键去重）任一命中即跳过，已存在条目不覆盖（本地实时
   * 渲染保留原貌）。正文行不参与（server id ≠ 本地气泡 id，回填必重复）。
   * 切页签竞态：threadUp 落 threadKeyRef.current，发起时线程已换即放弃（切回
   * 时的回放路径本就会补）。失败静默——拉平不阻塞收口。 */
  const reconcileFromServer = useCallback(
    (threadKey: string) => {
      void (async () => {
        try {
          const sess = await loadAssistantSession(projectId, threadKey);
          if (threadKeyRef.current !== threadKey) return;
          const bucket = mirrorRef.current.get(threadKey) ?? [];
          const seenIds = new Set(bucket.map((e) => e.id));
          const seenGateIds = new Set<string>();
          const seenCardIds = new Set<string>();
          for (const e of bucket) {
            for (const c of e.cards ?? []) {
              const d = c.data as { gateId?: string; cardId?: string };
              if (c.code === "gate" && d.gateId) seenGateIds.add(d.gateId);
              if (c.code === "artifact" && d.cardId) seenCardIds.add(d.cardId);
            }
          }
          for (const m of sess.messages ?? []) {
            const entries = mapReplayMessage(m as ReplayMsg, {
              projectId,
              hasAdoptedTarget: (key) =>
                [...cardTargetsRef.current.entries()].some(
                  ([mid, k]) => k === key && adoptedTargetsRef.current.has(mid),
                ),
              registerTarget: (id, key) => cardTargetsRef.current.set(id, key),
              markAdopted,
            });
            for (const entry of entries ?? []) {
              if (seenIds.has(entry.id)) continue;
              const cards = entry.cards ?? [];
              const gateId = (cards[0]?.data as { gateId?: string } | undefined)?.gateId;
              const cardId = (cards[0]?.data as { cardId?: string } | undefined)?.cardId;
              if (gateId && seenGateIds.has(gateId)) continue;
              if (cardId && seenCardIds.has(cardId)) continue;
              threadUp(entry);
              seenIds.add(entry.id);
              if (gateId) seenGateIds.add(gateId);
              if (cardId) seenCardIds.add(cardId);
            }
          }
        } catch {
          /* 静默——拉平失败不阻塞收口 */
        }
      })();
    },
    [projectId, threadUp, markAdopted],
  );
  const refreshDomain = useCallback(
    (domain: "settings" | "chapters" | "volumes" | "kb") => {
      onEffects?.([{ action: "refresh", domain }]);
    },
    [onEffects],
  );
  // DockCtx 里的模型候选要稳定引用：useModelStatus 每次渲染都新建 modelOptions
  // 数组，直接进 context 会让每个流式 delta 重渲染全部卡面消费者（长会话卡多时
  // 白掉帧）；候选由 configs 派生，按 configs 身份记忆
  const proseModelOptions = useMemo(
    () => modelStatus.modelOptions,
    [modelStatus.configs],
  );
  /** 3.11 计划卡“重新发起”：只写输入框并聚焦，绝不提交（发送仍是普通 submit 链）。 */
  const prefillPlanRestart = useCallback(
    (text: string) => {
      if (!syncV2Enabled) return;
      if (!syncView.hasSession || syncView.readOnly) return;
      if (!text.trim()) return;
      try {
        apiRef.current?.setInputContent(text);
      } catch {
        /* ref 未就绪：仍尝试聚焦 */
      }
      const focusInput = () => {
        if (typeof document === "undefined") return;
        const root = document.querySelector('[data-testid="aui2-dock"]');
        const input = root?.querySelector<HTMLTextAreaElement>(
          '[data-sender-input="true"]',
        );
        if (!input) return;
        input.focus();
        try {
          const end = input.value.length;
          input.setSelectionRange(end, end);
        } catch {
          /* 某些 jsdom/输入实现不支持 selection：focus 已达成 */
        }
      };
      focusInput();
      // ChatAnywhere 的 setInputContent 是 React 状态更新；等一次渲染再聚焦/收尾光标。
      window.setTimeout(focusInput, 0);
    },
    [syncV2Enabled, syncView.hasSession, syncView.readOnly],
  );
  const dockCtx = useMemo(
    () => ({
      apiRef,
      up: threadUp,
      markAdopted,
      refreshDomain,
      streamSettingsField,
      streamStyleFields,
      streamChapterFields,
      streamVolumeFields,
      proseStart: onProsePlanStart,
      // 方案卡生成模型候选（c-prose-plan-model-select）：与底栏助手模型同一份状态
      proseModel: {
        options: proseModelOptions,
        bookKey: bookModelKey,
        ready: modelStatus.aiState === "ready",
      },
      prefillPlanRestart,
      postCommand: syncRuntime.postCommand,
      refreshThread: syncRuntime.refreshThread,
    }),
    [
      threadUp,
      markAdopted,
      refreshDomain,
      streamSettingsField,
      streamStyleFields,
      streamChapterFields,
      streamVolumeFields,
      onProsePlanStart,
      proseModelOptions,
      modelStatus.aiState,
      bookModelKey,
      prefillPlanRestart,
      syncRuntime.postCommand,
      syncRuntime.refreshThread,
    ],
  );

  /** 过程泡泡：思考/工具卡挂本轮 assistant 消息（正文之上，coding agent 顺序） */
  const upsertProc = useCallback(
    (assistantId: string, mutate: (s: ProcBuf) => ProcBuf) => {
      const prev = procBufRef.current.get(assistantId) ?? {
        items: [],
        live: true,
        startedAt: Date.now(),
      };
      const next = mutate({ ...prev, items: prev.items.map((it) => ({ ...it })) });
      procBufRef.current.set(assistantId, next);
      const cur = mirrorRef.current
        .get(threadKeyRef.current)
        ?.find((x) => x.id === assistantId);
      threadUp({
        id: assistantId,
        role: "assistant",
        content: cur?.content ?? "",
        msgStatus: cur?.msgStatus ?? "generating",
        cards: toProcCards(next),
      });
    },
    [threadUp],
  );

  // 权益门（ChatDock 同款五 feature——芯片点击分流用）
  const fPlan = useFeature("ai-plan");
  const fGen = useFeature("ai-generate");
  const fPlot = useFeature("ai-plot");
  const fDiv = useFeature("assistant-diverge");
  const fFields = useFeature("settings-ai-fields");
  const featureEnabled = (key?: FeatureKey): boolean | undefined => {
    if (!key) return undefined;
    switch (key) {
      case "ai-plan":
        return fPlan;
      case "ai-generate":
        return fGen;
      case "ai-plot":
        return fPlot;
      case "assistant-diverge":
        return fDiv;
      case "settings-ai-fields":
        return fFields;
      default:
        return undefined;
    }
  };

  // 历史接续：切线程时——已装载线程重放本地镜像（live 内容不丢）；首见线程服务端
  // 装载灌镜像（工具/事件行折叠 trace 卡；页面变化插切换标记；授权卡过期回显）
  useEffect(() => {
    if (syncV2Enabled) return; // v2：历史由 store snapshot 渲染，旧镜像/旧装载不跑
    if (!projectId) return; // 无书态（书架/过渡帧）：不发 session 请求（404 噪音）
    estCharsRef.current = 0;
    setCtx(null);
    let cancelled = false;

    /** 等待 ref 就绪（ChatAnywhere ref 在子树首次 commit 后才有值）＋双帧缓冲 */
    const whenReady = (fn: (api: ChatAnywhereRef) => void, tries = 120) => {
      const api = apiRef.current;
      if (cancelled) return;
      if (!api) {
        if (tries > 0) requestAnimationFrame(() => whenReady(fn, tries - 1));
        return;
      }
      let frames = 2;
      const kick = () => {
        if (cancelled) return;
        if (frames > 0) {
          frames -= 1;
          requestAnimationFrame(kick);
        } else {
          fn(api);
        }
      };
      requestAnimationFrame(kick);
    };

    const replay = (api: ChatAnywhereRef) => {
      /** 开场白：空线程给状态感知开场白（仅本地呈现，不落库——挂载即发，首帧可见；
       *  历史非空时随装载被覆盖） */
      const greet = () => {
        const sc = scopeRef.current;
        const greeting = matchRegistration(sc)?.greeting(sc);
        if (greeting)
          threadUp({ id: `greet-${threadKeyRef.current}`, role: "assistant", content: greeting });
      };

      if (loadedThreadsRef.current.has(threadKey)) {
        // 已装载线程：重放本地镜像（服务端不重拉——live 内容保留）
        api.removeAllMessages();
        for (const e of mirrorRef.current.get(threadKey) ?? []) {
          api.updateMessage({
            id: e.id,
            role: e.role,
            content: e.content,
            ...(e.history ? { history: true } : {}),
            ...(e.msgStatus ? { msgStatus: e.msgStatus } : {}),
            ...(e.cards ? { cards: e.cards } : {}),
          });
        }
        return;
      }

      greet();
      void (async () => {
        try {
          const sess = await loadAssistantSession(projectId, threadKey);
          if (cancelled) return;
          const bucket = mirrorRef.current.get(threadKey) ?? [];
          // 装载期间新提交的活体消息（ref 就绪前点了发送／chip）：服务端装载会
          // removeAllMessages，不补放就被吞掉（c-agent-thinking-bubbles 竞态实锤）
          const liveEntries = bucket.filter((e) => !e.id.startsWith("greet-"));
          api.removeAllMessages();
          let serverCount = 0;
          let lastPage = "";
          let pendingTrace: { id: string; data: TraceCardData } | null = null;
          // 新会话回合带 payload.process（思考/工具过程卡）——该回合后续旧 tool
          // 行不再折叠成旧轨迹卡，避免同一段过程回放两次
          let suppressLegacyTrace = false;
          // 回放去重账（签名→首张卡）：同签名轨迹合并计数，不另起新卡
          const traceSigs = new Map<string, { id: string; data: TraceCardData }>();
          const pushEntry = (e: MirrorEntry) => {
            const i = bucket.findIndex((x) => x.id === e.id);
            if (i >= 0) bucket[i] = { ...bucket[i], ...e };
            else bucket.push(e);
            api.updateMessage({
              id: e.id,
              role: e.role,
              content: e.content,
              ...(e.history ? { history: true } : {}),
              ...(e.msgStatus ? { msgStatus: e.msgStatus } : {}),
              ...(e.cards ? { cards: e.cards } : {}),
            });
          };
          const flushTrace = () => {
            if (!pendingTrace) return;
            const data: TraceCardData = { ...pendingTrace.data, live: false };
            const sig = data.steps.join("\n");
            const seen = traceSigs.get(sig);
            if (seen) {
              // 计数必须回写签名账：不回写则每次 bump 都从首卡 count=1 起算，永远 ×2
              const nextData: TraceCardData = {
                ...seen.data,
                count: (seen.data.count ?? 1) + 1,
                live: false,
              };
              traceSigs.set(sig, { id: seen.id, data: nextData });
              pushEntry({
                id: seen.id,
                role: "assistant",
                content: "",
                msgStatus: "finished",
                cards: [{ code: "trace", data: nextData }],
              });
            } else {
              traceSigs.set(sig, { id: pendingTrace.id, data });
              pushEntry({
                id: pendingTrace.id,
                role: "assistant",
                content: "",
                msgStatus: "finished",
                cards: [{ code: "trace", data }],
              });
            }
            pendingTrace = null;
          };
          for (const m of sess.messages ?? []) {
            // 页面切换标记：相邻消息 page 变化即插一行（spec：流内落切换标记）
            const p = m.page ?? "";
            if (p && lastPage && p !== lastPage) {
              flushTrace();
              pushEntry({
                id: `div-${m.id}`,
                role: "assistant",
                content: `—— 切换到${pageLabel(p)} ——`,
              });
            }
            if (p) lastPage = p;
            if ((m.role === "user" || m.role === "assistant") && m.content) {
              flushTrace();
              if (m.role === "user") suppressLegacyTrace = false;
              const procCards =
                m.role === "assistant"
                  ? processCardsFromPayload((m.payload ?? {}) as Record<string, unknown>)
                  : null;
              pushEntry({
                id: String(m.id ?? uuid()),
                role: m.role,
                content: m.content,
                history: true,
                ...(procCards ? { cards: procCards } : {}),
              });
              if (m.role === "assistant") suppressLegacyTrace = Boolean(procCards);
              serverCount += 1;
              estCharsRef.current += m.content.length;
            } else {
              // 卡面行翻译走单一映射（c-agent-card-protocol-unify）：授权卡三
              // 形状（canonical/legacy 审计/legacy 前端口径）、历史产物卡、计划
              // 快照——与 live 共用 protocol.ts；gate 行此前匹配从未存在的形状
              // ＝回放必丢卡（真机实锤），今起三形状全渲染已失效授权卡
              const cardEntries = mapReplayMessage(m as ReplayMsg, {
                projectId,
                hasAdoptedTarget: (key) =>
                  [...cardTargetsRef.current.entries()].some(
                    ([mid, k]) => k === key && adoptedTargetsRef.current.has(mid),
                  ),
                registerTarget: (id, key) => cardTargetsRef.current.set(id, key),
                markAdopted: (id) => adoptedTargetsRef.current.add(id),
              });
              if (cardEntries) {
                flushTrace();
                for (const entry of cardEntries) pushEntry(entry);
                serverCount += cardEntries.length;
              } else if ((m.role === "tool" || m.role === "event") && m.content?.trim()) {
                if (!suppressLegacyTrace) {
                  if (!pendingTrace)
                    pendingTrace = { id: `trace-${m.id}`, data: { thinking: "", steps: [], live: true } };
                  pendingTrace.data.steps.push(m.content.trim());
                }
              }
              // 空 event 行（授权挂起载荷等）不进流
            }
          }
          flushTrace();
          // 装载期间产生的活体消息补放（服务端历史之后；夹具/真机都不丢）
          for (const e of liveEntries) {
            api.updateMessage({
              id: e.id,
              role: e.role,
              content: e.content,
              ...(e.history ? { history: true } : {}),
              ...(e.msgStatus ? { msgStatus: e.msgStatus } : {}),
              ...(e.cards ? { cards: e.cards } : {}),
            });
          }
          if (serverCount === 0 && bucket.every((e) => e.id.startsWith("greet-"))) greet();
          mirrorRef.current.set(threadKey, bucket);
          loadedThreadsRef.current.add(threadKey);
          const raw = String((sess.grants as { tier?: string } | undefined)?.tier ?? "confirm_each");
          const t = raw === "allow_all" ? "allow_book" : raw; // 存量「全部放行」≡自动档
          if (t in TIER_LABEL) {
            setTierState(t as Tier);
            tierRef.current = t as Tier;
          }
          if (sess.context?.window) {
            const seeded = sess.context.estTokens ?? 0;
            estCharsRef.current = Math.max(estCharsRef.current, seeded * 4);
            setCtx({ estTokens: seeded, window: sess.context.window, pct: sess.context.pct ?? 0 });
          }
        } catch {
          /* 历史失败静默——开场白已在就绪时给出 */
        }
      })();
    };

    whenReady(replay);
    return () => {
      cancelled = true;
    };
  }, [projectId, threadKey, threadUp, syncV2Enabled]);

  // 选项行外点/Esc 收起（ChatDock 同款守卫；authbar 容器内点击不收）
  useEffect(() => {
    if (!authOpen) return;
    const onDown = (e: MouseEvent) => {
      const t = e.target as Node;
      if (authWrapRef.current?.contains(t)) return;
      if (authMenuRef.current?.contains(t)) return; // portal 菜单在 body 下，须单独守护
      setAuthOpen(false);
    };
    const onResize = () => setAuthOpen(false); // 落点按打开时坐标算——窗口变化即收
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setAuthOpen(false);
    };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    window.addEventListener("resize", onResize);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
      window.removeEventListener("resize", onResize);
    };
  }, [authOpen]);

  const switchTier = useCallback(
    (next: Tier) => {
      if (syncV2Enabled) {
        // 3.1：书级档位由服务端 /auth 确认；不使用旧的 per-session permission-tier。
        const target = normalizePolicyTier(next) as Tier | null;
        if (!target) return;
        if (syncAuthInFlightRef.current) return;
        const previous = tierRef.current;
        const retrying = syncAuthRetryRef.current?.target === target;
        if (target === previous && !retrying) {
          setAuthOpen(false);
          return;
        }
        setAuthOpen(false);
        const pending = syncAuthRetryRef.current;
        const commandId =
          pending && pending.target === target
            ? pending.commandId
            : authCommandIdFromRequestId(createSyncRequestId());
        syncAuthInFlightRef.current = commandId;
        syncAuthRetryRef.current = { target, commandId };
        setSyncAuthBusy(true);
        setSyncAuthError(null);
        setSyncAuthNotice(null);
        // 乐观显示目标档，失败回滚到服务端确认的旧档；真正结果以回执/快照为准。
        setTierState(target);
        tierRef.current = target;
        void (async () => {
          try {
            const receipt = await syncRuntime.postCommand(
              buildAuthCommand(projectId, target as PolicyTier, commandId),
            );
            if (!receipt) throw new Error("命令入口尚未就绪，请稍后重试。");
            if ((receipt as { ok?: boolean }).ok === false) throw receipt;
            const patch = authReceiptPatch(receipt);
            const confirmed =
              (normalizePolicyTier(patch?.tier) as Tier | null) ?? target;
            tierRef.current = confirmed;
            setTierState(confirmed);
            syncAuthRetryRef.current = null;
            setSyncAuthNotice(AUTH_NEXT_RUN_NOTICE);
            try {
              await syncRuntime.refreshBook();
            } catch {
              /* 回执已确认；书级快照失败由 scope/重连补齐 */
            }
          } catch (error) {
            tierRef.current = previous;
            setTierState(previous);
            setSyncAuthError(classifyAuthFailure(error));
            setSyncAuthNotice(null);
          } finally {
            if (syncAuthInFlightRef.current === commandId) {
              syncAuthInFlightRef.current = null;
            }
            setSyncAuthBusy(false);
          }
        })();
        return;
      }
      const prev = tierRef.current;
      setAuthOpen(false);
      setTierState(next);
      tierRef.current = next;
      setPermissionTier(
        projectId,
        next as "confirm_each" | "allow_book" | "allow_all",
      ).catch(() => {
        // 失败回滚到切换前档位（不打断对话；下次打开下拉可见真实档位）
        setTierState(prev);
        tierRef.current = prev;
      });
    },
    [projectId, syncV2Enabled, syncRuntime],
  );

  const retrySyncAuth = useCallback(() => {
    const pending = syncAuthRetryRef.current;
    if (!pending) return;
    switchTier(pending.target);
  }, [switchTier]);

  /** `/auth` 命令在 v2 也走同一个书级 auth command（查询或切换，不进消息历史）。 */
  const runAuthSlashCommand = useCallback(
    async (query: string) => {
      if (syncAuthInFlightRef.current) return;
      const arg = query.slice(5).trim().toLowerCase();
      const target: Tier | null = arg ? AUTH_SLASH_TIER[arg] ?? null : null;
      setSyncAuthError(null);
      setSyncAuthNotice(null);
      if (arg && !target) {
        setSyncAuthNotice(
          "没这个档位——/auth 确认（每写必确认）｜/auth 自动（自动执行·本书内）。",
        );
        return;
      }
      const commandId = authCommandIdFromRequestId(createSyncRequestId());
      syncAuthRetryRef.current = null;
      syncAuthInFlightRef.current = commandId;
      setSyncAuthBusy(true);
      try {
        const receipt = await syncRuntime.postCommand(
          buildAuthCommand(projectId, target as PolicyTier | null, commandId),
        );
        if (!receipt) throw new Error("命令入口尚未就绪，请稍后重试。");
        if ((receipt as { ok?: boolean }).ok === false) throw receipt;
        const patch = authReceiptPatch(receipt);
        const confirmed = normalizePolicyTier(patch?.tier) as Tier | null;
        if (confirmed) {
          tierRef.current = confirmed;
          setTierState(confirmed);
        }
        if (target) {
          const label = AUTH_SLASH_NAMES[confirmed ?? target];
          setSyncAuthNotice(
            `授权已切到「${label}」——对这本书的所有页签生效。${AUTH_NEXT_RUN_NOTICE}`,
          );
        } else {
          const current = confirmed ?? tierRef.current;
          setSyncAuthNotice(
            `当前授权：${AUTH_SLASH_NAMES[current]}。切换：/auth 确认（每写必确认）｜/auth 自动（自动执行·本书内）。`,
          );
        }
        try {
          await syncRuntime.refreshBook();
        } catch {
          /* 回执已确认；快照失败由 scope/重连补齐 */
        }
      } catch (error) {
        if (target) {
          syncAuthRetryRef.current = { target, commandId };
        }
        setSyncAuthError(classifyAuthFailure(error));
      } finally {
        if (syncAuthInFlightRef.current === commandId) {
          syncAuthInFlightRef.current = null;
        }
        setSyncAuthBusy(false);
      }
    },
    [projectId, syncRuntime],
  );

  const showSyncSubmitFailure = useCallback((failure: SubmitFailureView) => {
    setSyncSubmitError(failure.message);
    setSyncSubmitErrorCode(failure.code);
    setSyncSubmitErrorKind(failure.kind);
    setSyncSubmitErrorRetryable(failure.retryable);
    setSyncSubmitNotice(null);
    setSyncSubmitNoticeStatus(null);
  }, []);

  const restoreSyncInput = useCallback((text: string) => {
    const restore = () => {
      try {
        apiRef.current?.setInputContent(text);
      } catch {
        /* ref 未就绪不阻塞错误提示 */
      }
    };
    restore();
    // ChatAnywhere 在 onSubmit 返回后会同步清空输入；只读/未就绪等同步拒绝
    // 分支必须等这一拍之后再把原文放回，才不会被随后 setContent('') 抹掉。
    window.setTimeout(restore, 0);
  }, []);

  const clearSyncCommandNotice = useCallback(() => {
    setSyncSubmitError(null);
    setSyncSubmitErrorCode(null);
    setSyncSubmitErrorKind(null);
    setSyncSubmitErrorRetryable(false);
    setSyncSubmitNotice(null);
    setSyncSubmitNoticeStatus(null);
  }, []);

  /** 3.7：历史会话第一页/下一页。失败保留已有列表并给出错误+重试，不伪装空历史。 */
  const loadSyncHistoryPage = useCallback(
    async (offset = 0, append = false) => {
      if (!syncRuntime.enabled) return;
      if (append) setSyncHistoryLoadingMore(true);
      else setSyncHistoryLoading(true);
      setSyncHistoryError(null);
      try {
        await syncRuntime.loadThreadHistory(20, offset);
      } catch (error) {
        const detail = (error as Error)?.message;
        setSyncHistoryError(
          detail ? `历史会话加载失败：${detail}` : "历史会话加载失败，请重试。",
        );
      } finally {
        if (append) setSyncHistoryLoadingMore(false);
        else setSyncHistoryLoading(false);
      }
    },
    [syncRuntime],
  );

  const toggleSyncHistory = useCallback(() => {
    if (syncHistoryOpen) {
      setSyncHistoryOpen(false);
      setSyncHistoryClearTarget(null);
      return;
    }
    setSyncHistoryOpen(true);
    void loadSyncHistoryPage(0, false);
  }, [syncHistoryOpen, loadSyncHistoryPage]);

  // 多窗口 /new、continue 成功后 current 指针变化：若历史面板正开着，按服务端
  // 状态重拉历史页，让新 current 标记/新会话及时出现（不本地拼会话）。
  const syncHistoryLastCurrentRef = useRef<string | null>(null);
  const syncHistoryCurrentSessionId =
    syncRuntime.thread?.currentSessionId ?? null;
  useEffect(() => {
    const previous = syncHistoryLastCurrentRef.current;
    syncHistoryLastCurrentRef.current = syncHistoryCurrentSessionId;
    if (previous !== null && previous !== syncHistoryCurrentSessionId && syncHistoryOpen) {
      void loadSyncHistoryPage(0, false);
    }
  }, [syncHistoryCurrentSessionId, syncHistoryOpen, loadSyncHistoryPage]);

  const refreshSyncHistoryState = useCallback(() => {
    clearSyncCommandNotice();
    void loadSyncHistoryPage(0, false);
    // 当前指针以服务端为准，不用本地 selected/旧 current 推断。
    void syncRuntime.refreshThread(null).catch(() => {
      /* 保留可见错误；重连/后续 scope 会再对齐 */
    });
  }, [clearSyncCommandNotice, loadSyncHistoryPage, syncRuntime]);

  const returnToCurrentSyncSession = useCallback(() => {
    setSyncHistoryViewSessionId(null);
    void syncRuntime.refreshThread(null).catch(() => {});
  }, [syncRuntime]);

  const viewSyncHistorySession = useCallback(
    (sessionId: string) => {
      const currentId = syncRuntime.thread?.currentSessionId ?? null;
      if (sessionId === currentId) {
        returnToCurrentSyncSession();
        return;
      }
      setSyncHistoryViewSessionId(sessionId);
      void syncRuntime.refreshThread(sessionId).catch((error) => {
        setSyncHistoryError(
          (error as Error)?.message
            ? `历史会话加载失败：${(error as Error).message}`
            : "历史会话加载失败，请重试。",
        );
      });
    },
    [returnToCurrentSyncSession, syncRuntime],
  );

  /** /new、/compact：显式结构命令，不进 submit_input、不回执落消息历史。 */
  const runStructureSlashCommand = useCallback(
    async (query: "/new" | "/compact", requestId: string, scopeKey: string) => {
      const commandType = query === "/new" ? "new" : "compact";
      syncPendingSubmitRef.current = { requestId, text: query, scopeKey };
      syncInFlightSubmitRef.current = { requestId, text: query, scopeKey };
      clearSyncCommandNotice();
      try {
        const receipt = await syncRuntime.postCommand({
          command_id: requestId.replace(/^req_/, "cmd_"),
          command_type: commandType,
          payload: { novel_id: projectId, thread_key: threadKeyRef.current },
        });
        if (!receipt) throw new Error("命令入口尚未就绪，请稍后重试。");
        if ((receipt as { ok?: boolean }).ok === false) throw receipt;
        const notice =
          commandType === "new"
            ? newSessionSuccessNotice(receipt)
            : compactSuccessNotice(receipt);
        if (notice) {
          setSyncSubmitNotice(notice.text);
          setSyncSubmitNoticeStatus(notice.status);
        }
        if (syncPendingSubmitRef.current?.requestId === requestId) {
          syncPendingSubmitRef.current = null;
        }
        if (commandType === "new") setSyncHistoryViewSessionId(null);
        try {
          await syncRuntime.refreshThread(commandType === "new" ? null : undefined);
        } catch {
          /* 回执已成功；snapshot 失败由 follow/重连补齐 */
        }
        void loadSyncHistoryPage(0, false);
      } catch (error) {
        const failure = classifyStructureCommandFailure(commandType, error);
        showSyncSubmitFailure(failure);
        void loadSyncHistoryPage(0, false);
      } finally {
        if (syncInFlightSubmitRef.current?.requestId === requestId) {
          syncInFlightSubmitRef.current = null;
        }
      }
    },
    [
      clearSyncCommandNotice,
      loadSyncHistoryPage,
      projectId,
      showSyncSubmitFailure,
      syncRuntime,
    ],
  );

  const continueSyncHistorySession = useCallback(
    async (sessionId: string) => {
      if (syncHistoryBusySessionId) return;
      setSyncHistoryBusySessionId(sessionId);
      syncPendingSubmitRef.current = null;
      clearSyncCommandNotice();
      try {
        const receipt = await syncRuntime.postCommand(
          buildContinueSessionCommand(
            projectId,
            threadKeyRef.current,
            sessionId,
            syncRuntime.thread?.currentSessionId ?? null,
          ),
        );
        if (!receipt) throw new Error("命令入口尚未就绪，请稍后重试。");
        if ((receipt as { ok?: boolean }).ok === false) throw receipt;
        const notice = continueSessionSuccessNotice(receipt);
        if (notice) {
          setSyncSubmitNotice(notice.text);
          setSyncSubmitNoticeStatus(notice.status);
        }
        setSyncHistoryViewSessionId(null);
        try {
          await syncRuntime.refreshThread(null);
        } catch {
          /* 回执已成功；snapshot 失败由 follow/重连补齐 */
        }
        void loadSyncHistoryPage(0, false);
      } catch (error) {
        const failure = classifyStructureCommandFailure("continue_session", error);
        showSyncSubmitFailure(failure);
        void loadSyncHistoryPage(0, false);
        if (failure.code === "current_session_changed") {
          void syncRuntime.refreshThread(null).catch(() => {});
        } else if (failure.code !== "session_unavailable") {
          void syncRuntime.refreshThread().catch(() => {});
        }
      } finally {
        setSyncHistoryBusySessionId(null);
      }
    },
    [
      clearSyncCommandNotice,
      loadSyncHistoryPage,
      projectId,
      showSyncSubmitFailure,
      syncHistoryBusySessionId,
      syncRuntime,
    ],
  );

  const requestClearSyncHistorySession = useCallback(
    (session: { id: string; title: string }) => {
      const currentId = syncRuntime.thread?.currentSessionId ?? null;
      if (session.id === currentId) return;
      setSyncHistoryClearTarget(session);
    },
    [syncRuntime.thread?.currentSessionId],
  );

  const cancelClearSyncHistorySession = useCallback(() => {
    setSyncHistoryClearTarget(null);
  }, []);

  const confirmClearSyncHistorySession = useCallback(async () => {
    const target = syncHistoryClearTarget;
    if (!target || syncHistoryBusySessionId) return;
    setSyncHistoryBusySessionId(target.id);
    syncPendingSubmitRef.current = null;
    clearSyncCommandNotice();
    try {
      const receipt = await syncRuntime.postCommand(
        buildClearArchivedSessionCommand(target.id),
      );
      if (!receipt) throw new Error("命令入口尚未就绪，请稍后重试。");
      if ((receipt as { ok?: boolean }).ok === false) throw receipt;
      const notice = clearArchivedSuccessNotice(receipt);
      if (notice) {
        setSyncSubmitNotice(notice.text);
        setSyncSubmitNoticeStatus(notice.status);
      }
      setSyncHistoryClearedIds((prev) =>
        prev.includes(target.id) ? prev : [...prev, target.id],
      );
      setSyncHistoryClearTarget(null);
      if (syncHistoryViewSessionId === target.id) {
        setSyncHistoryViewSessionId(null);
        try {
          await syncRuntime.refreshThread(null);
        } catch {
          /* 已清空的只读会话不再作为当前视图；follow 会继续校准 */
        }
      }
      void loadSyncHistoryPage(0, false);
    } catch (error) {
      const failure = classifyStructureCommandFailure("clear_archived_session", error);
      showSyncSubmitFailure(failure);
      setSyncHistoryClearTarget(null);
      // 迟到清空/会话已清空：刷新列表与线程，不复活墓碑。
      void loadSyncHistoryPage(0, false);
      if (failure.code === "session_clear_not_allowed") {
        void syncRuntime.refreshThread(null).catch(() => {});
      }
    } finally {
      setSyncHistoryBusySessionId(null);
    }
  }, [
    clearSyncCommandNotice,
    loadSyncHistoryPage,
    projectId,
    showSyncSubmitFailure,
    syncHistoryBusySessionId,
    syncHistoryClearTarget,
    syncHistoryViewSessionId,
    syncRuntime,
  ]);

  /** c-agent-client-sync 3.2：v2 输入的提交分支（默认开；仅显式回退时旧 onSubmit 生效）。 */
  const onSubmitSyncV2 = useCallback(
    async (query: string) => {
      // 同一文本在途重复点击：只发一次（先在途锁内直接返回，不重复本地 echo/命令）。
      const submitScopeKey = `${projectId}:${threadKeyRef.current}:${syncView.sessionId ?? ""}`;
      const inFlight = syncInFlightSubmitRef.current;
      if (inFlight && inFlight.text === query && inFlight.scopeKey === submitScopeKey) return;
      const previousAttempt = syncPendingSubmitRef.current;
      const requestId =
        previousAttempt &&
        previousAttempt.text === query &&
        previousAttempt.scopeKey === submitScopeKey
          ? previousAttempt.requestId
          : createSyncRequestId();
      if (syncView.hasSession && syncView.readOnly) {
        showSyncSubmitFailure(
          blockedSubmitFailure("read_only_session", "当前会话为只读历史，不能发送消息。"),
        );
        restoreSyncInput(query);
        return;
      }
      if (!syncRuntime.enabled) {
        syncPendingSubmitRef.current = { requestId, text: query, scopeKey: submitScopeKey };
        showSyncSubmitFailure(
          blockedSubmitFailure(
            "runtime_unavailable",
            "助手同步运行时尚未就绪，请稍后重试。",
            true,
          ),
        );
        restoreSyncInput(query);
        return;
      }
      // 斜杠命令不进 submit_input：/new、/compact 走 /commands；回执只进 notice，
      // 不进消息历史。失败保留同一个 requestId→command id 供"重试"。
      if (query === "/new" || query === "/compact") {
        await runStructureSlashCommand(query, requestId, submitScopeKey);
        return;
      }
      if (query === "/auth" || query.startsWith("/auth ")) {
        await runAuthSlashCommand(query);
        return;
      }
      // hint 一次性（同旧口径）；模型按会话覆盖、页面未保存/屏上正文随行。
      const pendingHint = pendingHintRef.current;
      pendingHintRef.current = null;
      const picked = modelKeyRef.current;
      let modelSel: { api_config_id: string; model: string } | undefined;
      if (picked && picked !== bookModelKeyRef.current) {
        const cut = picked.indexOf("::");
        if (cut > 0) {
          modelSel = { api_config_id: picked.slice(0, cut), model: picked.slice(cut + 2) };
        }
      }
      const pageProseText = getPageProse?.() ?? "";
      const snapshot: JsonObject = {
        page,
        // queue 项跨会话也要能显示正文；编辑时只在 snapshot 里替换 text（后端按此
        // 同步 durable user message 内容）。
        text: query,
        thinking: thinkingOnRef.current,
        ...(scope.chapterRef ? { focus: { ref: scope.chapterRef } } : {}),
        ...(pageUnsaved?.length ? { unsaved: pageUnsaved } : {}),
        ...(pageProseText ? { prose_text: pageProseText } : {}),
        ...(pendingHint ? { tool_hint: pendingHint as unknown as JsonObject } : {}),
        ...(modelSel
          ? { api_config_id: modelSel.api_config_id, model: modelSel.model }
          : {}),
      };
      syncPendingSubmitRef.current = { requestId, text: query, scopeKey: submitScopeKey };
      syncInFlightSubmitRef.current = { requestId, text: query, scopeKey: submitScopeKey };
      setSyncEchoes((prev) => [
        ...prev,
        {
          requestId,
          content: query,
          sessionId: syncView.sessionId ?? null,
          role: "user",
        },
      ]);
      setSyncSubmitError(null);
      setSyncSubmitErrorCode(null);
      setSyncSubmitErrorKind(null);
      setSyncSubmitErrorRetryable(false);
      setSyncSubmitNotice(null);
      setSyncSubmitNoticeStatus(null);
      try {
        const receipt = await syncRuntime.submitInput({ text: query, snapshot, requestId });
        if ((receipt as { ok?: boolean })?.ok === false) {
          const receiptRecord = receipt as unknown as {
            message?: unknown;
            code?: unknown;
            details?: unknown;
          };
          throw Object.assign(
            new Error(
              typeof receiptRecord.message === "string" && receiptRecord.message
                ? receiptRecord.message
                : "发送没有完成，请重试。",
            ),
            { code: receiptRecord.code, details: receiptRecord.details },
          );
        }
        const view = submitReceiptView(receipt);
        if (isAcceptedSubmitReceipt(view, requestId)) {
          // 接受收据：本地 echo 退场，持久队列项/durable 消息用随后 snapshot 按
          // requestId + 服务端 inboxId/messageId 重建。绝不把 local: 当成持久 id。
          const notice = submitNoticeFromReceipt(view);
          setSyncSubmitNotice(notice?.text ?? null);
          setSyncSubmitNoticeStatus(notice?.status ?? null);
          setSyncEchoes((prev) => prev.filter((echo) => echo.requestId !== requestId));
          if (syncPendingSubmitRef.current?.requestId === requestId) {
            syncPendingSubmitRef.current = null;
          }
          try {
            await syncRuntime.refreshThread();
          } catch {
            /* 收据已接受；snapshot 失败由 follow/重连继续补齐 */
          }
        } else if ((receipt as { ok?: boolean })?.ok === true) {
          // 兼容仅返回 {ok:true} 的旧 mock / 无映射收据：保留本地 echo，
          // 等真实 durable message/queue item 到达后再按 requestId 替换。
          if (syncPendingSubmitRef.current?.requestId === requestId) {
            syncPendingSubmitRef.current = null;
          }
        } else {
          throw new Error("发送没有完成，请重试。");
        }
      } catch (error) {
        setSyncEchoes((prev) => prev.filter((echo) => echo.requestId !== requestId));
        // 队列满/拒绝/失败/禁止状态：保留输入原文与同一 requestId，供显式重试。
        // 注意：不创建本地 echo/消息，避免“幽灵消息”。
        const failure = classifySubmitFailure(error);
        showSyncSubmitFailure(failure);
        restoreSyncInput(query);
      }
      if (syncInFlightSubmitRef.current?.requestId === requestId) {
        syncInFlightSubmitRef.current = null;
      }
    },
    [
      syncView.hasSession,
      syncView.readOnly,
      syncView.sessionId,
      syncRuntime,
      runStructureSlashCommand,
      runAuthSlashCommand,
      showSyncSubmitFailure,
      restoreSyncInput,
      projectId,
      page,
      scope.chapterRef,
      pageUnsaved,
      getPageProse,
    ],
  );

  /** 失败后显式重试：复用 syncPendingSubmitRef 的同 requestId（同 command id）。 */
  const retryLastFailedSubmit = useCallback(() => {
    const pending = syncPendingSubmitRef.current;
    if (!pending) return;
    void onSubmitSyncV2(pending.text);
  }, [onSubmitSyncV2]);

  const onSubmit = useCallback(
    async (data: { query: string }) => {
      const query = (data?.query ?? "").trim();
      if (!query) return;
      if (syncV2Enabled) {
        await onSubmitSyncV2(query);
        return;
      }
      const isCommand = query.startsWith("/");
      // 斜杠命令不进对话历史（spec：命令本身 SHALL NOT 进入对话历史）
      if (!isCommand) {
        threadUp({ id: uuid(), role: "user", content: query });
        estCharsRef.current += query.length;
      }
      const assistantId = uuid();
      threadUp({ id: assistantId, role: "assistant", content: "", msgStatus: "generating" });
      // 过程进度行立即出现（不等第一个 thinking/step）；起始时刻=本轮提交
      procBufRef.current.set(assistantId, {
        items: [],
        live: true,
        startedAt: Date.now(),
      });
      upsertProc(assistantId, (s) => s);

      // delta 段对账账本按轮清零（c-agent-narration-persist）：上一轮的尾巴不能
      // 参与本轮前缀对账，否则本轮收口整段会被误判「非覆盖」而重复上屏。
      deltaTailRef.current = "";
      setStreaming(true);
      onStreamingChange?.(true);
      // 停止点击已把 Sender loading 翻回 false 而 streaming 还没收口时再发——
      // 上面 effect 不重跑（deps 恒真），这里显式翻回方框停止键
      apiRef.current?.setLoading(true);
      // hint 一次性（c-agent-writing-flow-context）：spec 语义＝「tool_hint 随下一次
      // 发送携带」（assistant-chat-ui）——读走即清，不得随后续消息重放强制执行旧工具。
      const pendingHint = pendingHintRef.current;
      pendingHintRef.current = null;
      // 模型按会话覆盖：只有选了非本书模型才随请求发（等于本书模型＝不覆盖）
      const picked = modelKeyRef.current;
      let modelSel: { api_config_id: string; model: string } | undefined;
      if (picked && picked !== bookModelKeyRef.current) {
        const cut = picked.indexOf("::");
        if (cut > 0) {
          modelSel = { api_config_id: picked.slice(0, cut), model: picked.slice(cut + 2) };
        }
      }
      // 屏上正文随行（c-agent-prose-checks）：只进后端工具上下文（read_prose_checks
      // 现算用），不进提示词；发送时刻取值＝与屏上标注同口径
      const pageProseText = getPageProse?.() ?? "";
      const pageState =
        pageUnsaved?.length || pageProseText
          ? {
              ...(pageUnsaved?.length ? { unsaved: pageUnsaved } : {}),
              ...(pageProseText ? { prose_text: pageProseText } : {}),
            }
          : undefined;
      abortRef.current = streamAssistantChat(
        projectId,
        {
          message: query,
          page,
          thread: threadKeyRef.current,
          focus: scope.chapterRef ? { ref: scope.chapterRef } : undefined,
          page_state: pageState,
          tool_hint: pendingHint ?? undefined,
          ...(modelSel
            ? { api_config_id: modelSel.api_config_id, model: modelSel.model }
            : {}),
          thinking: thinkingOnRef.current,
        },
        {
          onEvent: (e) => {
            const cur = mirrorRef.current
              .get(threadKeyRef.current)
              ?.find((x) => x.id === assistantId);
            const base = cur?.content ?? "";
            // 正文开流：撤销「等待授权」、从「等待模型」切到「整理回答」
            const markReplying = () => {
              const buf = procBufRef.current.get(assistantId);
              if (buf && (buf.waiting || !buf.replying)) {
                upsertProc(assistantId, (s) => ({
                  ...s,
                  waiting: false,
                  replying: true,
                }));
              }
            };
            // 卡面事件先走单一映射（c-agent-card-protocol-unify）：permission_
            // required/gate/artifact/plan/run_end/error 的卡面构造全在 protocol.ts
            // （live/replay 共用）；null＝过程事件（narration/thinking/step 等）
            // 落回本链。随动 flag（等待批准/停表/effects 缓存）保持 dock 侧执行。
            const mapped = mapLiveCardEvent(e as Record<string, unknown>, {
              projectId,
              assistantId,
              hasAdoptedTarget: (key) =>
                [...cardTargetsRef.current.entries()].some(
                  ([mid, k]) => k === key && adoptedTargetsRef.current.has(mid),
                ),
              registerTarget: (id, key) => cardTargetsRef.current.set(id, key),
            });
            if (mapped) {
              for (const entry of mapped.entries) threadUp(entry);
              if (mapped.gateWaiting) {
                upsertProc(assistantId, (s) => ({ ...s, waiting: true }));
              }
              if (mapped.errorEnd) {
                // 错误收尾：进度行停表标失败（卡面已由 mapper 产出）
                upsertProc(assistantId, (s) => ({
                  ...s,
                  live: false,
                  endedAt: Date.now(),
                  failed: true,
                  items: s.items.map((it) =>
                    it.kind === "thinking"
                      ? { ...it, live: false }
                      : it.running
                        ? { ...it, running: false, interrupted: true }
                        : it,
                  ),
                }));
              }
              if (mapped.effects) {
                pendingEffectsRef.current = mapped.effects;
              }
              return;
            }
            if (e.type === "narration_delta") {
              markReplying();
              const chunk = String(e.text ?? "");
              deltaTailRef.current += chunk;
              estCharsRef.current += chunk.length;
              threadUp({
                id: assistantId,
                role: "assistant",
                content: base + chunk,
                msgStatus: "generating",
              });
            } else if (e.type === "narration") {
              markReplying();
              // 整段 narration 与 delta 段按内容前缀对账（缺尾修复
              // c-agent-narration-tail-loss）：整段覆盖已流 delta 时只补未流
              // 尾巴（旧口径 seenDelta 整段跳过会把扣尾/冻结窗尾巴吞掉——生产
              // 实锤显示缺「你说走哪条，我跟着动。」尾 8 字）；非覆盖＝新段
              // （工具步叙述/降级兜底）按 \n\n 追加；零流式批次交付同此径。
              const chunk = String(e.text ?? "");
              const tail = deltaTailRef.current;
              const tailTrim = tail.replace(/\s+$/, "");
              let suffix = "";
              let covered = false;
              if (tail && chunk.startsWith(tail)) {
                // 欠覆盖：整段比已流 delta 长——补未流尾巴
                suffix = chunk.slice(tail.length);
                covered = true;
              } else if (tail && (chunk === tailTrim || (tailTrim && chunk.startsWith(tailTrim)))) {
                // 过覆盖（哨兵前换行进过 delta）：已流内容已含整段——只收敛不追加
                suffix = chunk.startsWith(tailTrim) ? chunk.slice(tailTrim.length) : "";
                covered = true;
              }
              if (covered) {
                deltaTailRef.current = chunk;
                if (suffix) {
                  estCharsRef.current += suffix.length;
                  threadUp({
                    id: assistantId,
                    role: "assistant",
                    content: base + suffix,
                    msgStatus: "generating",
                  });
                }
              } else {
                deltaTailRef.current = "";
                estCharsRef.current += chunk.length;
                const sep = base ? "\n\n" : "";
                threadUp({
                  id: assistantId,
                  role: "assistant",
                  content: base + sep + chunk,
                  msgStatus: "generating",
                });
              }
            } else if (e.type === "thinking") {
              // 思考增量 → 独立思考泡泡（默认单行；点开看全文）——不占正文、
              // 不计入上下文容量（思考不进外发窗口）
              const chunk = String(e.text ?? "");
              if (chunk) {
                upsertProc(assistantId, (s) => {
                  const items = s.items;
                  const last = items[items.length - 1];
                  if (last?.kind === "thinking") {
                    return {
                      ...s,
                      waiting: false,
                      items: [
                        ...items.slice(0, -1),
                        { ...last, text: last.text + chunk, live: true },
                      ],
                    };
                  }
                  return {
                    ...s,
                    waiting: false,
                    items: [
                      ...items,
                      { kind: "thinking", id: `think-${items.length}`, text: chunk, live: true },
                    ],
                  };
                });
              }
            } else if (e.type === "step_start") {
              // 工具调用 → 独立工具泡泡（运行中：转圈 + 这一步的打算）
              const tool = String(e.tool ?? "tool");
              const stepId = String(e.stepId ?? "");
              upsertProc(assistantId, (s) => ({
                ...s,
                waiting: false,
                items: [
                  ...s.items.map((it) =>
                    it.kind === "thinking" ? { ...it, live: false } : it,
                  ),
                  {
                    kind: "tool",
                    id: `tool-${stepId || s.items.length}`,
                    stepId,
                    tool,
                    label: e.label ? String(e.label) : undefined,
                    running: true,
                  },
                ],
              }));
            } else if (e.type === "step_end") {
              // 原位补该步结果/模型调用（不新起卡；不在正文追加 ● tool ✓）
              const tool = String(e.tool ?? "tool");
              const stepId = String(e.stepId ?? "");
              const note = String(e.resultNote ?? "");
              const argsRaw =
                e.args &&
                typeof e.args === "object" &&
                Object.keys(e.args).length > 0
                  ? JSON.stringify(e.args)
                  : "";
              const args =
                argsRaw.length > 600 ? `${argsRaw.slice(0, 600)}…` : argsRaw;
              upsertProc(assistantId, (s) => {
                const items = s.items;
                const idx = items.findIndex(
                  (it) => it.kind === "tool" && it.stepId === stepId,
                );
                const patch: Partial<ProcToolItem> = {
                  running: false,
                  note,
                  ...(args ? { args } : {}),
                  ...(typeof e.ok === "boolean" ? { ok: e.ok } : {}),
                  ...(Array.isArray(e.apiCalls) ? { apiCalls: e.apiCalls } : {}),
                };
                if (idx >= 0) {
                  const next = [...items];
                  next[idx] = { ...(next[idx] as ProcToolItem), ...patch };
                  return { ...s, waiting: false, items: next };
                }
                return {
                  ...s,
                  waiting: false,
                  items: [
                    ...items,
                    {
                      kind: "tool",
                      id: `tool-${stepId || items.length}`,
                      stepId,
                      tool,
                      ...patch,
                    },
                  ],
                };
              });
              // c-agent-visible-page-fill：直接写工具成功后，命中可见页面则重放
              // （服务端已写，前端再保存一次是幂等）；ok=false 绝不重放。
              if (e.ok === true) {
                const args = (e.args && typeof e.args === "object"
                  ? e.args
                  : {}) as Record<string, unknown>;
                const writeLog = (e as Record<string, unknown>).writeLog as
                  | Record<string, unknown>
                  | undefined;
                const entity = String(writeLog?.entity ?? "");
                let visible: Promise<string | null> | null = null;
                if (tool === "write_settings_field" && streamSettingsField) {
                  const stype = String(args.stype ?? "");
                  const field = String(args.field ?? "");
                  if (stype && field && (!entity || entity === `settings:${stype}:${field}`)) {
                    visible = streamSettingsField(stype, field, args.value, "", true);
                  }
                } else if (tool === "write_chapter_fields" && streamChapterFields) {
                  const ref = String(args.chapter_ref ?? "");
                  if (ref && (!entity || entity === `chapter:${ref}`)) {
                    visible = streamChapterFields(
                      ref,
                      (args.fields as Record<string, unknown>) ?? {},
                      true,
                    );
                  }
                } else if (tool === "write_volume_fields" && streamVolumeFields) {
                  // 后端把裸数字 ref 归一成 vol-N（writeLog.entity 同口径）——这里同法，
                  // 否则 entity 对不上、注册表键也找不到，可见重放会静默跳过。
                  const raw = String(args.ref ?? "").trim();
                  const ref = raw && !raw.startsWith("vol-") ? `vol-${raw}` : raw;
                  if (ref && (!entity || entity === `volume:${ref}`)) {
                    visible = streamVolumeFields(
                      ref,
                      (args.fields as Record<string, unknown>) ?? {},
                      true,
                    );
                  }
                }
                if (visible) pendingVisibleWritesRef.current.push(visible);
              }
              // delta 段按步分段（c-agent-narration-persist）：上一模型的叙述尾巴
              // 不得带进下一步的前缀对账——否则下一步收口整段被误判「非覆盖」，
              // 已流 delta 与整段 narration 双份上屏（回归钉实锤）。
              deltaTailRef.current = "";
            } else if (e.type === "effect") {
              // 即时 effect（c-agent-nav：navigate 中途翻页）——直接回调宿主；
              // 不进镜像不落库（活体事件，历史回放不 teleport）
              onEffect?.({
                action: String(e.action ?? ""),
                domain: String(e.domain ?? ""),
                target: e.target == null ? undefined : String(e.target),
                description: e.description == null ? undefined : String(e.description),
              });
            } else if (e.type === "clear") {
              // /new：服务端已清，前端同步清屏（命令与旧对话都不留）
              mirrorRef.current.set(threadKeyRef.current, []);
              procBufRef.current.clear();
              apiRef.current?.removeAllMessages();
              estCharsRef.current = 0;
              setCtx(null);
            }
            // 其余卡面事件（artifact/permission_required/gate/error/plan/run_end）
            // 已在链首由 mapLiveCardEvent 处理——此处不再有形状判断
          },
          onError: (msg) => {
            // 错误卡收尾（已产出内容保留在原气泡——错误独立成卡）
            upsertProc(assistantId, (s) => ({
              ...s,
              live: false,
              waiting: false,
              endedAt: Date.now(),
              failed: true,
              items: s.items.map((it) =>
                it.kind === "thinking"
                  ? { ...it, live: false }
                  : it.running
                    ? { ...it, running: false, interrupted: true }
                    : it,
              ),
            }));
            threadUp({
              id: `err-${assistantId}`,
              role: "assistant",
              content: "",
              msgStatus: "finished",
              cards: [errorCard(msg)],
            });
            // 断网/停止：结算本 run 的可见写入，清空 effects，避免悬挂/误刷新。
            const failedWrites = pendingVisibleWritesRef.current;
            pendingVisibleWritesRef.current = [];
            pendingEffectsRef.current = [];
            void Promise.allSettled(failedWrites);
            setStreaming(false);
            onStreamingChange?.(false);
            abortRef.current = null;
            // 到达性兜底：实况丢失的卡面事件（如授权卡）按会话档案补齐
            reconcileFromServer(threadKeyRef.current);
          },
          onDone: () => {
            const cur = mirrorRef.current
              .get(threadKeyRef.current)
              ?.find((x) => x.id === assistantId);
            // 过程收口：思考停转、未完成的工具步标打断（回看如实）；进度行停表
            upsertProc(assistantId, (s) => ({
              ...s,
              live: false,
              waiting: false,
              endedAt: Date.now(),
              items: s.items.map((it) =>
                it.kind === "thinking"
                  ? { ...it, live: false }
                  : it.running
                    ? { ...it, running: false, interrupted: true }
                    : it,
              ),
            }));
            threadUp({
              id: assistantId,
              role: "assistant",
              content: cur?.content ?? "",
              msgStatus: "finished",
            });
            // 容量条即时续算（服务端口径 chars/4；下一轮装载以服务端回读校准）
            setCtx((c) => {
              if (!c) return c;
              const est = Math.max(0, Math.round(estCharsRef.current / 4));
              return {
                ...c,
                estTokens: est,
                pct: Math.min(100, Math.round((est / c.window) * 1000) / 10),
              };
            });
            setStreaming(false);
            onStreamingChange?.(false);
            abortRef.current = null;
            // agent 写操作 effects 回调宿主：先等本 run 的可见写入结算，再刷新；
            // 避免重挂/重拉把刚完成的可见填入打断。
            const writes = pendingVisibleWritesRef.current;
            const effects = pendingEffectsRef.current;
            pendingVisibleWritesRef.current = [];
            pendingEffectsRef.current = [];
            void Promise.allSettled(writes).then(() => {
              if (effects.length > 0 && onEffects) onEffects(effects);
            });
            // 到达性兜底：实况丢失的卡面事件（如授权卡）按会话档案补齐
            reconcileFromServer(threadKeyRef.current);
          },
          onStall: () => {
            // 停滞自愈（c-agent-sse-stall-selfheal）：读流 40s 无任何活动已被
            // 判定停滞并中止——过程卡翻「同步中」，会话层拉平补齐终态；服务端
            // run 仍在跑则有界轮询（5s×24=120s 上限），超限给可操作出口。
            upsertProc(assistantId, (s) => ({
              ...s,
              waiting: false,
              syncing: true,
              items: s.items.map((it) =>
                it.kind === "thinking"
                  ? { ...it, live: false }
                  : it.running
                    ? { ...it, running: false, interrupted: true }
                    : it,
              ),
            }));
            setStreaming(false);
            onStreamingChange?.(false);
            abortRef.current = null;
            const stallThread = threadKeyRef.current;
            void (async () => {
              const deadline = Date.now() + STALL_SYNC_TIMEOUT_MS;
              let settled = false;
              while (Date.now() < deadline) {
                try {
                  // 单拍拉取带超时（review P1）：fetch 挂起不得绕过 120s 上限；
                  // 超时即 abort（review P2）——后端 hang 时挂起请求不累积占连接
                  const fetchCtl = new AbortController();
                  const sess = await withTimeout(
                    loadAssistantSession(projectId, stallThread, fetchCtl.signal),
                    STALL_SYNC_FETCH_TIMEOUT_MS,
                    () => fetchCtl.abort(),
                  );
                  if (threadKeyRef.current !== stallThread) return; // 已切线程
                  reconcileFromServer(stallThread); // 先补已落库的卡面/收口
                  const lastAssistant = [...(sess.messages ?? [])]
                    .reverse()
                    .find((m) => m.role === "assistant");
                  if (lastAssistant && lastAssistant.status !== "streaming") {
                    settled = true;
                    break;
                  }
                } catch {
                  /* 拉平失败下一拍再试 */
                }
                await new Promise((r) => setTimeout(r, STALL_SYNC_POLL_MS));
              }
              upsertProc(assistantId, (s) => ({
                ...s,
                syncing: false,
                live: false,
                endedAt: Date.now(),
              }));
              if (!settled) {
                threadUp({
                  id: `stall-${assistantId}`,
                  role: "assistant",
                  content: "",
                  msgStatus: "finished",
                  cards: [errorCard("同步超时——重新打开本线程即可看到最新内容。")],
                });
              }
            })();
          },
        },
      );
    },
    [projectId, page, scope.chapterRef, pageUnsaved, getPageProse, upsertProc, onStreamingChange, onEffects, onEffect, streamSettingsField, streamChapterFields, streamVolumeFields, reconcileFromServer, syncV2Enabled, onSubmitSyncV2],
  );

  // 面板「让助手办」自动提交（c-agent-panel-consolidate）：seq 消费一次即记账
  // （防 effect 重跑重发）；与手输同一条 onSubmit 链——键校验/域校验/授权梯度零绕过
  const autoAskSeqRef = useRef(0);
  useEffect(() => {
    const seq = autoAsk?.seq ?? 0;
    const message = (autoAsk?.message ?? "").trim();
    if (!seq || seq === autoAskSeqRef.current || !message) return;
    autoAskSeqRef.current = seq;
    void onSubmit({ query: message });
  }, [autoAsk, onSubmit]);

  // 宿主回灌通知（c-dock-gen-error-feedback）：seq 变更即消费一次。
  // v1：沿用旧 mirror error 卡（不变）；v2：只显示本地 notice 条，不写消息/队列。
  const hostNoticeSeqRef = useRef(0);
  const [syncHostNotice, setSyncHostNotice] = useState<{
    seq: number;
    message: string;
  } | null>(null);
  useEffect(() => {
    const seq = hostNotice?.seq ?? 0;
    const message = (hostNotice?.message ?? "").trim();
    if (!seq || seq === hostNoticeSeqRef.current || !message) return;
    hostNoticeSeqRef.current = seq;
    if (syncV2Enabled) {
      setSyncHostNotice({ seq, message });
      return;
    }
    threadUp({
      id: `hosterr-${seq}`,
      role: "assistant",
      content: "",
      msgStatus: "finished",
      cards: [errorCard(message)],
    });
  }, [hostNotice, threadUp, syncV2Enabled]);

  // v2：容量读数来自 store 的 context_capacity（旧路径仍用本地 ctx state）。
  const capacity = syncView.contextCapacity;
  const shownCtx = syncV2Enabled
    ? capacity && capacity.window > 0
      ? {
          estTokens: capacity.estimated_tokens,
          window: capacity.window,
          pct: capacity.pct,
        }
      : null
    : ctx;
  const ctxPct = shownCtx ? Math.min(100, shownCtx.pct) : 0;
  const ctxHot = ctxPct >= 80;
  // 3.2 后台 run 摘要：来自新 sync store（overview/snapshot 恢复），与旧镜像无关。
  const syncRows = syncV2Enabled
    ? syncRuntime.backgroundThreads.filter(
        (row) => row.activeRun !== null || row.pendingCount > 0,
      )
    : [];
  const syncActiveRunId = syncV2Enabled
    ? syncView.run?.id ??
      syncRuntime.thread?.activeRun?.id ??
      syncRuntime.thread?.queue.activeRunId ??
      null
    : null;
  const syncHistory = syncRuntime.thread?.history;
  const syncHistorySessions = (syncHistory?.sessions ?? []).filter(
    (session) => !syncHistoryClearedIds.includes(session.id),
  );
  const syncViewingHistory =
    syncV2Enabled &&
    syncPinnedSessionId !== null &&
    syncPinnedSessionId !== (syncRuntime.thread?.currentSessionId ?? null);

  return (
    <div className="chatdock aui2" data-testid="aui2-dock" data-dialog-prose={dialogProseOn ? "on" : "off"}>
      <div className="chatdock-head">
        <span className="chatdock-avatar">助</span>
        <b>写作助手</b>
        <div className="cd-mode-head">
          <button
            type="button"
            className="cd-btn"
            data-testid="chat-copy-all"
            title="把整段对话复制成 Markdown（也可拖选后右键/Cmd+C 复制片段）"
            onClick={() => void copyConversation()}
          >
            {copiedAll ? "已复制 ✓" : "复制对话"}
          </button>
          {/* 停止键已收进输入框（发送键流式中翻 ■，12-12 真机反馈拍板） */}
          {onCloseDrawer && (
            <button
              type="button"
              className="cd-btn"
              data-testid="chat-drawer-close"
              aria-label="收起助手"
              onClick={onCloseDrawer}
            >
              收起
            </button>
          )}
        </div>
      </div>
      <ConfigProvider>
        <DockCtx.Provider value={dockCtx}>
          <div className="chatdock-chips" data-testid="aui2-chips">
            {(matchRegistration(scope)?.chips(scope) ?? []).map((c) => (
              <button
                /* React key 必须列表内唯一：世界五格 chips 共用工具 key
                   draft_worldbuilding（点击要拿它做 tool_hint），拿 c.key 当
                   key 会撞——切页时旧 chips 残留、越切越多（实锤：世界页切
                   3 次即堆成 4 枚一循环的 chip 墙，末枚钉铁律被吃掉）。 */
                key={`${c.key}:${c.label}`}
                type="button"
                className="chatchip"
                disabled={c.disabled}
                title={c.hint}
                data-testid={`aui2-chip-${c.key}`}
                onClick={() => {
                  const enabled = featureEnabled(c.feature ?? undefined);
                  if (enabled === false) {
                    onUpgrade?.(c.feature);
                    return;
                  }
                  if (c.open) onOpenAction?.(c.open);
                  else {
                    // no_prime＝必填参数要模型现想的工具，不发 hint（空参 prime
                    // 必被校验打回，产「参数不符合格式」错误卡——12-07 实锤）
                    if (!c.no_prime) pendingHintRef.current = { tool: c.key, args: c.args ?? {} };
                    void onSubmit({ query: c.command });
                  }
                }}
              >
                {c.label}
              </button>
            ))}
            <span className="chatdock-tierhint">发散类需 MAX · 起草类需 PRO</span>
          </div>
          {syncV2Enabled && syncRows.length > 0 && (
            <div
              className="chatdock-sync"
              data-testid="aui2-sync-bg"
              aria-live="polite"
            >
              {syncRows.map((row) => {
                const run = row.activeRun;
                return (
                  <div
                    key={row.scopeId}
                    className="chatdock-sync-row"
                    data-testid={`aui2-sync-thread-${row.threadKey}`}
                  >
                    <span className="chatdock-sync-label">
                      {row.isCurrent ? "当前页签" : "后台线程"} · {row.threadKey}
                      {run ? ` · ${syncRunStatusLabel(run.status)}` : ""}
                      {row.pendingCount > 0 ? ` · 队列 ${row.pendingCount} 条` : ""}
                    </span>
                    {run && (
                      <button
                        type="button"
                        className="cd-btn"
                        data-testid={`aui2-sync-stop-${row.threadKey}`}
                        aria-label={`停止线程 ${row.threadKey} 的这一轮回复`}
                        title={`停止本轮（runId: ${run.id}）`}
                        onClick={() => {
                          // 按 runId 提交 cancel_run；失败不改旧 streaming 状态（等 scope
                          // 事件/overview 刷新真实状态），避免未处理 rejection 冒泡。
                          void syncRuntime.cancelRun(run.id).catch(() => {});
                        }}
                      >
                        停止
                      </button>
                    )}
                  </div>
                );
              })}
            </div>
          )}
          {syncV2Enabled && syncRuntime.enabled && (
            <div className="chatdock-sync chatdock-history" data-testid="aui2-history">
              <div className="chatdock-history-head">
                <button
                  type="button"
                  className="cd-btn"
                  data-testid="aui2-history-open"
                  aria-expanded={syncHistoryOpen}
                  onClick={toggleSyncHistory}
                >
                  历史会话
                </button>
                {syncViewingHistory && (
                  <button
                    type="button"
                    className="cd-btn"
                    data-testid="aui2-history-current"
                    onClick={returnToCurrentSyncSession}
                  >
                    查看当前对话
                  </button>
                )}
              </div>
              {syncHistoryOpen && (
                <div
                  className="chatdock-history-panel"
                  data-testid="aui2-history-panel"
                  role="region"
                  aria-label="历史会话"
                >
                  {syncHistoryLoading && (
                    <div className="chatdock-history-loading" data-testid="aui2-history-loading">
                      正在加载历史会话…
                    </div>
                  )}
                  {syncHistoryError && (
                    <div className="chatdock-history-error" data-testid="aui2-history-error">
                      {syncHistoryError}
                      <button
                        type="button"
                        className="cd-btn"
                        data-testid="aui2-history-retry"
                        onClick={() => void loadSyncHistoryPage(0, false)}
                      >
                        重试
                      </button>
                    </div>
                  )}
                  {!syncHistoryLoading &&
                    !syncHistoryError &&
                    syncHistorySessions.length === 0 && (
                      <div className="chatdock-history-empty" data-testid="aui2-history-empty">
                        还没有历史会话。
                      </div>
                    )}
                  {syncHistorySessions.length > 0 && (
                    <ul className="chatdock-history-list" data-testid="aui2-history-list">
                      {syncHistorySessions.map((session) => {
                        const id = session.id;
                        const current =
                          id === (syncRuntime.thread?.currentSessionId ?? null);
                        const viewing = syncPinnedSessionId === id;
                        return (
                          <li
                            key={id}
                            className="chatdock-history-item"
                            data-testid={`aui2-history-item-${id}`}
                            data-session-id={id}
                            data-current={current ? "true" : "false"}
                          >
                            <div className="chatdock-history-itemHead">
                              <span
                                className="chatdock-history-name"
                                data-testid={`aui2-history-title-${id}`}
                              >
                                {historySessionTitle(session)}
                              </span>
                              <span
                                className="chatdock-history-state"
                                data-testid={`aui2-history-state-${id}`}
                              >
                                {historySessionStatusLabel({
                                  ...session,
                                  is_current: current,
                                })}
                              </span>
                              {viewing && (
                                <span
                                  className="chatdock-history-viewing"
                                  data-testid={`aui2-history-viewing-${id}`}
                                >
                                  {" "}· 查看中
                                </span>
                              )}
                            </div>
                            <div
                              className="chatdock-history-time"
                              data-testid={`aui2-history-time-${id}`}
                            >
                              {historySessionTimeLabel(session)}
                            </div>
                            <div className="chatdock-history-actions">
                              {!current && (
                                <>
                                  <button
                                    type="button"
                                    className="cd-btn"
                                    data-testid={`aui2-history-view-${id}`}
                                    onClick={() => viewSyncHistorySession(id)}
                                  >
                                    查看
                                  </button>
                                  <button
                                    type="button"
                                    className="cd-btn"
                                    data-testid={`aui2-history-continue-${id}`}
                                    disabled={syncHistoryBusySessionId === id}
                                    onClick={() => void continueSyncHistorySession(id)}
                                  >
                                    继续此对话
                                  </button>
                                  <button
                                    type="button"
                                    className="cd-btn"
                                    data-testid={`aui2-history-clear-${id}`}
                                    onClick={() =>
                                      requestClearSyncHistorySession({
                                        id,
                                        title: historySessionTitle(session),
                                      })
                                    }
                                  >
                                    清空这段对话
                                  </button>
                                </>
                              )}
                              {current && (
                                <span
                                  className="chatdock-history-current-mark"
                                  data-testid={`aui2-history-current-mark-${id}`}
                                >
                                  当前会话
                                </span>
                              )}
                            </div>
                          </li>
                        );
                      })}
                    </ul>
                  )}
                  {syncHistory?.page?.has_more && !syncHistoryError && (
                    <button
                      type="button"
                      className="cd-btn"
                      data-testid="aui2-history-load-more"
                      disabled={syncHistoryLoadingMore}
                      onClick={() => {
                        const next =
                          syncHistory.page.next_offset ??
                          (syncHistory.page.offset ?? 0) +
                            syncHistory.sessions.length;
                        void loadSyncHistoryPage(next, true);
                      }}
                    >
                      {syncHistoryLoadingMore ? "正在加载…" : "加载更多"}
                    </button>
                  )}
                </div>
              )}
              {syncHistoryClearTarget && (
                <div
                  className="chatdock-history-confirm"
                  data-testid="aui2-history-clear-dialog"
                  role="dialog"
                  aria-modal="true"
                  aria-label={CLEAR_ARCHIVED_CONFIRM_TITLE}
                >
                  <h4>{CLEAR_ARCHIVED_CONFIRM_TITLE}</h4>
                  <p>{CLEAR_ARCHIVED_CONFIRM_BODY}</p>
                  <div>
                    <button
                      type="button"
                      className="cd-btn"
                      data-testid="aui2-history-clear-confirm"
                      disabled={syncHistoryBusySessionId === syncHistoryClearTarget.id}
                      onClick={() => void confirmClearSyncHistorySession()}
                    >
                      {CLEAR_ARCHIVED_CONFIRM_BUTTON}
                    </button>
                    <button
                      type="button"
                      className="cd-btn"
                      data-testid="aui2-history-clear-cancel"
                      onClick={cancelClearSyncHistorySession}
                    >
                      {CLEAR_ARCHIVED_CANCEL_BUTTON}
                    </button>
                  </div>
                </div>
              )}
            </div>
          )}
          {syncV2Enabled && syncHostNotice && (
            <div
              className="chatdock-sync chatdock-sync-notice"
              data-testid="aui2-host-notice"
              role="alert"
            >
              <span data-testid="aui2-host-notice-message">
                {syncHostNotice.message}
              </span>
              <button
                type="button"
                className="cd-btn"
                data-testid="aui2-host-notice-close"
                aria-label="关闭提示"
                onClick={() => setSyncHostNotice(null)}
              >
                关闭
              </button>
            </div>
          )}
          {syncV2Enabled && syncView.terminal && (
            <div
              className="chatdock-sync chatdock-sync-notice"
              data-testid="aui2-terminal"
              data-status={syncView.terminal.status}
              role="status"
            >
              {syncView.terminal.label}
              {syncView.terminal.status !== "completed" &&
                syncView.terminal.runId &&
                syncView.approvals.some(
                  (approval) =>
                    approval.status === "expired" &&
                    approval.run_id === syncView.terminal?.runId,
                ) && (
                  <span data-testid="aui2-approval-expired-note">
                    {" "}
                    等待确认的授权已过期，这一步没有执行
                  </span>
                )}
            </div>
          )}
          {syncV2Enabled &&
            syncRuntime.enabled &&
            syncRuntime.connection === "reconnecting" && (
              <div
                className="chatdock-sync chatdock-sync-notice"
                data-testid="aui2-sync-reconnecting"
                role="status"
              >
                连接断开，正在重新连接…
              </div>
            )}
          {syncV2Enabled && syncSubmitError && (
            <div
              className="chatdock-sync chatdock-sync-notice"
              data-testid="aui2-sync-notice"
              data-status={syncSubmitErrorKind ?? "failed"}
              data-code={syncSubmitErrorCode ?? ""}
              role="status"
            >
              {syncSubmitError}
              {(syncSubmitErrorCode === "queue_full" ||
                syncSubmitErrorCode === "thread_not_idle" ||
                syncSubmitErrorCode === "queue_not_empty") && (
                <button
                  type="button"
                  className="cd-btn"
                  data-testid="aui2-queue-view"
                  onClick={() => {
                    const el = syncQueueRef.current;
                    el?.scrollIntoView?.({ block: "nearest" });
                    el?.focus?.({ preventScroll: true });
                  }}
                >
                  查看队列
                </button>
              )}
              {(syncSubmitErrorCode === "thread_not_idle" ||
                syncSubmitErrorCode === "active_run" ||
                syncSubmitErrorCode === "queue_not_empty" ||
                syncSubmitErrorCode === "current_session_changed" ||
                syncSubmitErrorCode === "session_unavailable") && (
                <button
                  type="button"
                  className="cd-btn"
                  data-testid="aui2-current-view"
                  onClick={returnToCurrentSyncSession}
                >
                  查看当前对话
                </button>
              )}
              {(syncSubmitErrorCode === "current_session_changed" ||
                syncSubmitErrorCode === "session_unavailable") && (
                <button
                  type="button"
                  className="cd-btn"
                  data-testid="aui2-history-refresh"
                  onClick={refreshSyncHistoryState}
                >
                  刷新
                </button>
              )}
              {syncSubmitErrorRetryable && syncPendingSubmitRef.current && (
                <button
                  type="button"
                  className="cd-btn"
                  data-testid="aui2-submit-retry"
                  onClick={retryLastFailedSubmit}
                >
                  重试
                </button>
              )}
            </div>
          )}
          {syncV2Enabled && syncSubmitNotice && (
            <div
              className="chatdock-sync chatdock-sync-notice"
              data-testid="aui2-sync-submit-notice"
              data-status={syncSubmitNoticeStatus ?? "accepted"}
              role="status"
            >
              {syncSubmitNotice}
              {syncSubmitNoticeStatus === "new_session" && (
                <button
                  type="button"
                  className="cd-btn"
                  data-testid="aui2-new-history-link"
                  onClick={() => {
                    setSyncHistoryOpen(true);
                    void loadSyncHistoryPage(0, false);
                  }}
                >
                  查看历史会话
                </button>
              )}
            </div>
          )}
          {syncV2Enabled && syncView.hasSession && syncView.readOnly && (
            <div
              className="chatdock-sync chatdock-sync-notice"
              data-testid="aui2-sync-readonly"
              role="status"
            >
              当前会话是只读历史，不能发送消息。
            </div>
          )}
          {syncV2Enabled && syncRuntime.enabled && syncRuntime.thread && (
            <AssistantSyncQueue
              state={syncRuntime.state}
              queue={syncRuntime.thread.queue}
              activeRunId={syncActiveRunId}
              novelId={projectId}
              threadKey={threadKey}
              postCommand={syncRuntime.postCommand}
              refresh={syncRuntime.refreshThread}
              containerRef={syncQueueRef}
            />
          )}
          {shownCtx && shownCtx.estTokens > 0 && (
            <div className={`cd-ctx${ctxHot ? " hot" : ""}`} data-testid="aui2-ctx-meter">
              <div className="cd-ctx-bar">
                <div className="cd-ctx-fill" style={{ width: `${ctxPct}%` }} />
              </div>
              <span className="cd-ctx-label">
                上下文 {shownCtx.estTokens}/{shownCtx.window}（{ctxPct}%）
                {ctxHot ? " · 建议输入 /compact 压缩" : ""}
              </span>
            </div>
          )}
          <ChatAnywhere
            key={syncV2Enabled ? syncView.remountKey : undefined}
            ref={apiRef}
            onInput={{
              onSubmit,
              // 3.7：历史只读会话的输入区不可用（服务端 read_only 或本窗口已选非
              // 当前历史会话的即时态都禁用，不等 snapshot 到达才生效）。
              disabled:
                syncV2Enabled &&
                (syncView.readOnly || syncViewingHistory),
              // 授权模式选择器进输入框底栏左端（c-agent-page-ops review 整改：ZCode
              // 位置——pill 与发送按钮同一行；footer 插槽会渲染在 actions 行之下另起
              // 一行（实测 pill y=907 vs 发送 y=875），morePrefixActions 才是底栏左端）
              morePrefixActions: (
                <div className="cd-footbar" data-testid="aui2-footbar">
                  {modelStatus.modelOptions.length > 0 ? (
                    <ModelPicker
                      options={modelStatus.modelOptions}
                      value={effectiveModelKey}
                      bookValue={bookModelKey}
                      onPick={chooseModel}
                      label="助手模型"
                      triggerLabel={modelLabel}
                      triggerTitle={`助手模型：${modelLabel}（只影响助手对话，不改本书写作模型）`}
                      triggerClass="cd-auth-pill cd-model-pill"
                      panelWidth={300}
                    />
                  ) : (
                    <button
                      type="button"
                      className="cd-auth-pill cd-model-pill"
                      disabled
                      title={
                        modelStatus.loading
                          ? "正在读模型配置"
                          : "还没有可用的模型配置"
                      }
                    >
                      {modelStatus.loading ? "模型加载中…" : "未配模型"}
                    </button>
                  )}
                  <button
                    type="button"
                    className={`cd-auth-pill cd-think-pill${thinkingOn ? " on" : ""}`}
                    data-testid="aui2-think-pill"
                    aria-pressed={thinkingOn}
                    title={
                      thinkingOn
                        ? "深度思考已开——助手先想再动手，慢一点但更稳；点一下关掉"
                        : "深度思考已关——直接答更快；点一下打开"
                    }
                    onClick={toggleThinking}
                  >
                    <span className="cd-think-dot" aria-hidden />
                    深度思考
                  </button>
                  <div
                    className="cd-authwrap"
                    ref={authWrapRef}
                    data-testid="aui2-authbar"
                  >
                  <button
                    type="button"
                    className="cd-auth-pill"
                    data-testid="aui2-auth-pill"
                    aria-haspopup="menu"
                    aria-expanded={authOpen}
                    aria-label="授权模式（书级）"
                    disabled={syncAuthBusy}
                    aria-busy={syncAuthBusy || undefined}
                    title={
                      syncV2Enabled
                        ? "书级授权档位，本书内跨线程生效"
                        : undefined
                    }
                    onClick={() => {
                      if (authOpen) {
                        setAuthOpen(false);
                        return;
                      }
                      const r = authWrapRef.current?.getBoundingClientRect();
                      if (!r) return;
                      setAuthMenuPos({
                        left: r.left,
                        bottom: window.innerHeight - r.top + 8,
                      });
                      setAuthOpen(true);
                    }}
                  >
                    <span className="cd-auth-ico" aria-hidden>
                      {tier === "allow_book" ? "⚡" : "🛡️"}
                    </span>
                    {TIER_LABEL[tier] ?? tier}
                    <span className="cd-auth-caret" aria-hidden>
                      ▾
                    </span>
                  </button>
                  </div>
                  {syncV2Enabled && (syncAuthError || syncAuthNotice) && (
                    <div
                      className="cd-auth-feedback"
                      style={{ fontSize: 12 }}
                      data-testid="aui2-auth-feedback"
                    >
                      {syncAuthError && (
                        <div
                          role="alert"
                          data-testid="aui2-auth-error"
                          data-code={syncAuthError.code ?? ""}
                          data-status={syncAuthError.kind}
                          style={{ color: "var(--err)" }}
                        >
                          {syncAuthError.message}
                          <button
                            type="button"
                            className="text-btn"
                            data-testid="aui2-auth-retry"
                            onClick={retrySyncAuth}
                          >
                            重试
                          </button>
                        </div>
                      )}
                      {syncAuthNotice && (
                        <div
                          role="status"
                          data-testid="aui2-auth-notice"
                        >
                          {syncAuthNotice}
                        </div>
                      )}
                    </div>
                  )}
                </div>
              ),
            }}
            onUpload={[]}
            uiConfig={{ quickInput: [] }}
            cardConfig={CARD_REGISTRY}
            onStop={() => stopRun()}
          />
        </DockCtx.Provider>
      </ConfigProvider>
      {authOpen &&
        authMenuPos &&
        createPortal(
          <div
            className="cd-auth-menu"
            role="menu"
            data-testid="aui2-auth-menu"
            ref={authMenuRef}
            style={{ left: authMenuPos.left, bottom: authMenuPos.bottom }}
          >
            {AUTH_OPTIONS.map((o) => (
              <button
                key={o.value}
                type="button"
                role="menuitemradio"
                aria-checked={tier === o.value}
                className={`cd-auth-item${tier === o.value ? " on" : ""}`}
                data-testid={`aui2-auth-item-${o.value}`}
                data-max-only={o.maxOnly === true ? "true" : undefined}
                onClick={() => {
                  switchTier(o.value as Tier);
                  setAuthOpen(false);
                }}
              >
                <span className="cd-auth-ico" aria-hidden>
                  {o.icon}
                </span>
                <span className="cd-auth-main">
                  <span className="cd-auth-label">
                    {o.label}
                    {tier === o.value ? " ✓" : ""}
                  </span>
                  <span className="cd-auth-desc">{o.tooltip}</span>
                </span>
              </button>
            ))}
          </div>,
          document.body,
        )}
    </div>
  );
}
