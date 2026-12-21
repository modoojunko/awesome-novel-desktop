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
  type CSSProperties,
  type ReactNode,
} from "react";
import { useNavigate } from "react-router-dom";
import { createPortal } from "react-dom";
import { ConfigProvider } from "@agentscope-ai/design";
import { ChatAnywhere, OperateCard } from "@agentscope-ai/chat";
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
import { getAssistantCapabilities } from "@/lib/chatApi";
import { CardBody, _clip } from "./CardBody";
import { QuestionComposer } from "./QuestionComposer";
// 卡面事件翻译单一映射（c-agent-card-protocol-unify）：live/replay 共用 protocol，
// 形状知识只活在该模块——组件内不再出现事件/落库形状判断
import type { ArtifactCardData, GateCardData, PlanCardData } from "./protocol";
import { conversationToMarkdown } from "@/lib/chatCopy";
import { stripToolMarkup } from "@/lib/stripToolMarkup";
import { useAssistantSyncRuntime } from "@/lib/assistantSync/useAssistantSyncRuntime";
import { useAssistantPageBridge } from "@/lib/assistantSync/assistantPageBridge";
import { pendingQueueItems } from "@/lib/assistantSync/assistantSyncQueue";
import { selectActiveQuestion } from "@/lib/assistantSync/userQuestions";
import { toast } from "@/lib/toast";
import {
  useAssistantSyncControlView,
  useAssistantSyncSelector,
  useAssistantSyncSession,
  useChatMessageBridge,
} from "@/lib/assistantSync/useAssistantSync";
import type {
  AssistantSyncStore,
  ThreadQueueState,
} from "@/lib/assistantSync/reducer";
import type {
  AssistantLocalEcho,
  ChatMessage,
  ChatInteractionCardData,
  ChatPlanCardData,
  ChatPolicyGateCardData,
  ChatQuestionAnswerCardData,
  ChatTerminalNoticeData,
  ChatTraceTextCardData,
  ChatWriteEffectCardData,
} from "@/lib/assistantSync/conversationAssembler";
import { liveToolSignature } from "@/lib/assistantSync/conversationTimeline";
import { renderMarkdown } from "@/lib/markdown";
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
  ARTIFACT_ADOPT_ALREADY_COPY,
  ARTIFACT_ADOPT_CONFLICT_COPY,
  ARTIFACT_ADOPT_INVALID_CHOICE_COPY,
  ARTIFACT_ADOPT_NOT_ADOPTABLE_COPY,
  ARTIFACT_ADOPT_NOT_FOUND_COPY,
  ARTIFACT_ADOPT_TARGET_CHANGED_COPY,
  ARTIFACT_ADOPT_VERSION_HINT,
  artifactAdoptNotice,
  artifactAdoptResult,
  buildAdoptArtifactCommand,
  classifyArtifactAdoptFailure,
} from "@/lib/assistantSync/assistantSyncArtifact";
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
import type { AgentArtifact, CommandReceipt, JsonObject, JsonValue } from "@/lib/assistantSync/protocol";
import type { AssistantSyncCommandEnvelope } from "@/lib/assistantSync/assistantSyncTransport";
import {
  createPresentationRegistry,
  presentationDomainForArtifact,
  presentationEffectForAdoptedArtifact,
  type PresentationEffect,
} from "@/lib/assistantSync/presentation";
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


/** dock 写入上下文：卡面组件（在 ChatAnywhere 树内渲染）用它翻卡面态/发回执/
 *  写回后按域请宿主刷新（c-agent-panel-consolidate） */
const DockCtx = createContext<{
  /** 当前作品 id：hook write effect 撤销/冲突重载时广播台账刷新。 */
  projectId?: string;
  /** 写 effect 重新载入 / 卡面域刷新上抛（宿主按域刷新读模型） */
  refreshDomain?: (domain: "settings" | "chapters" | "volumes" | "kb") => void;
  /** 3.11 计划卡“重新发起”：只预填可编辑说明并聚焦；调用方不得自动发送。 */
  prefillPlanRestart?: (text: string) => void;
  /** 3.5 记忆确认/画像提案命令：稳定 command id 卡面生成，结果由命令回执校准。 */
  postCommand?: (
    command: AssistantSyncCommandEnvelope,
  ) => Promise<CommandReceipt | null>;
  /** 3.5 命令结束（成功/409/失败）统一重取 snapshot，让状态/终稿以服务端为准。 */
  refreshThread?: () => Promise<void>;
  /** 当前由输入区上方采纳 dock 接手的产物：卡面不再重复渲染内联采纳按钮。 */
  promptArtifactId?: string | null;
  /** 服务端 adoption 已写入后的可见页面字段动画（不写库；未注册/不可见返回 null）。 */
  streamSettingsField?: (
    stype: string,
    field: string,
    value: unknown,
    label?: string,
    auto?: boolean,
  ) => Promise<string | null>;
  streamChapterFields?: (
    ref: string,
    fields: Record<string, unknown>,
    auto?: boolean,
  ) => Promise<string | null>;
  streamVolumeFields?: (
    ref: string,
    fields: Record<string, unknown>,
    auto?: boolean,
  ) => Promise<string | null>;
  /** semantic target presentation layer play entry (user-only, never Agent tools). */
  playPresentation?: (effect: PresentationEffect) => Promise<boolean>;
  streamStyleFields?: (
    fields: Record<string, unknown>,
  ) => Promise<string | null>;
  /** 正文方案卡「开始生成」宿主桥：确认/规则/开流都在宿主，onStarted 只在真开流后回调。 */
  proseStart?: (
    payload: Record<string, unknown>,
    onStarted?: () => void,
    modelSelection?: ModelSelection,
  ) => void;
  /** 方案卡按次生成模型候选（与助手底栏同一份 useModelStatus 状态）。 */
  proseModel?: {
    options: FlatModelOption[];
    bookKey: string;
    ready: boolean;
  };
} | null>(null);

/** 正文方案卡模型选择（默认本书模型；失效选择回退本书模型，只本次生成生效）。 */
function useProseModelSelection(ctx: React.ContextType<typeof DockCtx>) {
  const [pickedKey, setPickedKey] = useState("");
  const options = ctx?.proseModel?.options ?? [];
  const bookKey = ctx?.proseModel?.bookKey ?? "";
  const value =
    pickedKey && options.some((o) => `${o.api_config_id}::${o.model}` === pickedKey)
      ? pickedKey
      : bookKey;
  let selection: ModelSelection | undefined;
  if (value && value !== bookKey) {
    const cut = value.indexOf("::");
    if (cut > 0) {
      selection = {
        api_config_id: value.slice(0, cut),
        model: value.slice(cut + 2),
      };
    }
  }
  return {
    show:
      ctx?.proseModel?.ready === true &&
      options.length >= 2,
    model: {
      options,
      bookKey,
      value,
      onPick: setPickedKey,
    },
    selection,
  };
}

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
  multi = false,
}: {
  candidates: IntroCandidate[];
  picked: number[];
  onPick: (i: number) => void;
  /** 已采纳卡：按钮文案是「换成这条」，提示跟着改，别点名页面上不存在的按钮。 */
  adopted?: boolean;
  multi?: boolean;
}) {
  return (
    <div className="cd-intro-candidates" data-testid="intro-candidates">
      {candidates.map((c, i) => {
        const active = picked.includes(i);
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
        {multi
          ? adopted
            ? "勾选候选后点下面「采纳所选 · 加入台账」。"
            : "可勾选多条候选，点下面「采纳所选 · 加入台账」。"
          : adopted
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
  adoptable?: boolean;
};

function artifactPayloadRecord(data: ArtifactCardViewData): Record<string, unknown> {
  return (data.payload ?? {}) as Record<string, unknown>;
}

function artifactIsIntroDraft(data: ArtifactCardViewData): boolean {
  const payload = artifactPayloadRecord(data);
  if (
    data.kind !== "text" ||
    !Array.isArray(payload.candidates) ||
    !payload.candidates.length
  ) {
    return false;
  }
  return (
    (payload.stype === "story" && payload.field === "synopsis") ||
    payload.hooks_action === "draft"
  );
}

/** 可复用问答 dock 展示的采纳候选：简单产物直采，简介多候选在 dock 内选一条。 */
function isDockAdoptableArtifact(artifact: AgentArtifact): boolean {
  if (
    artifact.status !== "draft" ||
    artifact.adoptable !== true ||
    artifact.stale === true ||
    artifact.kind === "plan_snapshot" ||
    artifact.kind === "trace_snapshot"
  ) {
    return false;
  }
  return true;
}

/** 正文方案是 confirm_action（开始生成走宿主桥，不走 adopt_artifact 写入命令）。 */
function isDockProsePlanArtifact(artifact: AgentArtifact): boolean {
  return artifact.kind === "prose_plan" && artifact.stale !== true;
}

function artifactViewDataFromRaw(artifact: AgentArtifact): ArtifactCardViewData {
  const status = artifact.status || "draft";
  const adoptable = artifact.adoptable === true;
  return {
    artifactId: artifact.id,
    cardId: artifact.id,
    kind: artifact.kind,
    payload: artifact.payload,
    status: status as ArtifactCardViewData["status"],
    serverStatus: status,
    adopted: status === "adopted",
    stale: artifact.stale === true || status === "stale",
    adoptable,
    readOnly: !adoptable,
    targetKey: artifact.target_key,
    targetVersion: artifact.target_version,
    adoptedAt: artifact.adopted_at,
    origin: artifact.origin,
  };
}

/** 选择当前会话最新一条可由采纳 dock 接手的 draft 产物（含简介多候选；返回 store 内稳定对象）。 */
function selectPendingAdoptArtifact(
  state: { sessions: Record<string, { artifacts?: AgentArtifact[] }> },
  sessionId: string | null,
): AgentArtifact | null {
  if (!sessionId) return null;
  const artifacts = state.sessions[sessionId]?.artifacts ?? [];
  for (let index = artifacts.length - 1; index >= 0; index -= 1) {
    const artifact = artifacts[index]!;
    if (isDockAdoptableArtifact(artifact) || isDockProsePlanArtifact(artifact)) {
      return artifact;
    }
  }
  return null;
}

/** 最新一条只读结果（建议/报告）：不伪造采纳，但统一停靠输入区上方。 */
function selectPendingReviewArtifact(
  state: { sessions: Record<string, { artifacts?: AgentArtifact[] }> },
  sessionId: string | null,
): AgentArtifact | null {
  if (!sessionId) return null;
  const artifacts = state.sessions[sessionId]?.artifacts ?? [];
  for (let index = artifacts.length - 1; index >= 0; index -= 1) {
    const artifact = artifacts[index]!;
    if (isReviewableResultArtifact(artifact)) {
      return artifact;
    }
  }
  return null;
}

function isReviewableResultArtifact(artifact: AgentArtifact): boolean {
  return (
    artifact.status === "read_only" &&
    artifact.stale !== true &&
    (artifact.kind === "text" || artifact.kind === "report" || artifact.kind === "pick")
  );
}

function artifactPresentationSource(data: ArtifactCardViewData) {
  return { kind: data.kind, payload: data.payload, targetKey: data.targetKey };
}

function artifactAdoptDomain(
  data: ArtifactCardViewData,
): "settings" | "chapters" | "volumes" {
  return presentationDomainForArtifact(artifactPresentationSource(data));
}

/** Hooks artifacts refresh the ledger via its own event, not chapters/settings. */
function notifyHooksArtifactAdopted(data: ArtifactCardViewData): boolean {
  const payload = artifactPayloadRecord(data);
  if (typeof payload.hooks_action !== "string") return false;
  if (typeof payload.project_id !== "string" || !payload.project_id) return false;
  window.dispatchEvent(
    new CustomEvent("hooks-changed", {
      detail: { projectId: payload.project_id, source: "assistant-adopt" },
    }),
  );
  return true;
}

/** 采纳成功后的可见页面表现（不写库；目标由页面 presentation registry 注册）。 */
async function animateArtifactAdoptedToPage(
  ctx: React.ContextType<typeof DockCtx>,
  data: ArtifactCardViewData,
  introPick = 0,
): Promise<void> {
  const effect = presentationEffectForAdoptedArtifact(
    artifactPresentationSource(data),
    introPick,
  );
  if (effect && ctx?.playPresentation) await ctx.playPresentation(effect);
}

type ArtifactDockMode =
  | "direct_adopt"
  | "choice_adopt"
  | "confirm_action"
  | "read_only";

type ArtifactDockChoice = { label: string; description: string };

type ArtifactDockModel = {
  mode: ArtifactDockMode;
  topic: string;
  prompt: string;
  detail: string;
  confirmLabel: string;
  pickedPrefix: string;
  choices: ArtifactDockChoice[];
  multiSelect?: boolean;
};

/** 产物 → 共享 Dock 展示契约的唯一判定点（不按页面组件分支）。 */
function resolveArtifactDockModel(data: ArtifactCardViewData): ArtifactDockModel {
  const payload = artifactPayloadRecord(data);
  const status = data.status ?? "draft";
  const canAdopt =
    data.readOnly !== true && data.adoptable === true && status === "draft";
  if (data.kind === "prose_plan" && status !== "stale" && data.stale !== true) {
    return {
      mode: "confirm_action",
      topic: "正文方案",
      prompt: "要按这份方案开始生成吗？",
      detail: "先过目提示词与写法条目，选好生成模型再开始；取消不会开始生成，也不会清空已有正文。",
      confirmLabel: "开始生成",
      pickedPrefix: "按所选模型开始生成正文",
      choices: [],
    };
  }
  if (!canAdopt) {
    let topic = "本次结果";
    if (Array.isArray(payload.candidates)) topic = "候选结果";
    else if (Array.isArray(payload.directions)) topic = "剧情方向";
    else if (Array.isArray(payload.plans)) topic = "本卷走法";
    else if (Array.isArray(payload.checks) || Array.isArray(payload.items)) topic = "检查结果";
    else if (Array.isArray(payload.versions)) topic = "剧情清单";
    else if (Array.isArray(payload.branches)) topic = "支线候选";
    return {
      mode: "read_only",
      topic,
      prompt: "请过目本次结果",
      detail: "只读结果，不需要采纳；收起后仍可在对话记录里查看。",
      confirmLabel: "",
      pickedPrefix: "只读结果",
      choices: [],
    };
  }
  if (artifactIsIntroDraft(data)) {
    const choices = ((payload.candidates as Array<Record<string, unknown>>) ?? []).map(
      (candidate) => ({
        label: String(candidate.label ?? ""),
        description: String(candidate.synopsis ?? ""),
      }),
    );
    const hooksDraft = payload.hooks_action === "draft";
    return {
      mode: "choice_adopt",
      topic: hooksDraft ? "伏笔候选" : "简介候选",
      prompt: hooksDraft ? "要采纳哪些伏笔？" : "要采纳哪一条？",
      detail: hooksDraft
        ? "勾选要采纳的候选，采纳后加入伏笔台账；先不采纳只保留候选，稍后仍可回来决定。"
        : "选一条采纳后写入当前作品的简介；先不采纳只保留候选，稍后仍可回来决定。",
      confirmLabel: hooksDraft ? "采纳所选 · 加入台账" : "采纳 · 写入",
      pickedPrefix: hooksDraft ? "确认后写入伏笔台账" : "确认后写入简介",
      choices,
      multiSelect: hooksDraft,
    };
  }
  if (payload.character_draft != null) {
    return {
      mode: "confirm_action",
      topic: "角色草案",
      prompt: "确认创建这个角色吗？",
      detail: "确认后才会写入当前作品的角色卡；先不采纳只保留草案，稍后仍可回来确认。",
      confirmLabel: "确认建卡",
      pickedPrefix: "确认后创建角色卡",
      choices: [],
    };
  }
  let topic = "";
  const raw = payload.value as Record<string, unknown> | undefined;
  if (data.kind === "text" && payload.stype === "genre" && raw && typeof raw === "object") {
    if (payload.field === "core_promise") {
      topic =
        String(raw.value ?? raw.core_promise ?? "").trim() ||
        String(raw.note ?? raw.promise_note ?? "").trim().slice(0, 18) ||
        "主要看什么";
    } else {
      topic = [raw.theme, raw.sub_genre]
        .filter((value) => typeof value === "string" && value)
        .join(" · ");
    }
  }
  if (!topic) {
    const candidate = payload.label ?? payload.title ?? payload.name ?? payload.topic ?? payload.stype;
    if (typeof candidate === "string" && candidate.trim()) topic = candidate.trim();
  }
  // 服务端 stype 是内部键，不得直接作为 Dock 标题给作者看。
  const INTERNAL_STYPE_TITLES: Record<string, string> = {
    style: "文风草案",
    story: "主线草案",
    genre: "题材草案",
    world: "世界草案",
    chars: "角色草案",
  };
  if (data.kind === "style_draft") topic = "文风草案";
  else if (INTERNAL_STYPE_TITLES[topic]) topic = INTERNAL_STYPE_TITLES[topic];
  if (!topic) topic = data.kind === "prose_plan" ? "正文方案" : "产物";
  return {
    mode: "direct_adopt",
    topic,
    prompt: data.kind === "prose_plan" ? "要采纳这个正文方案吗？" : "要采纳这个产物吗？",
    detail: "采纳后会写入当前作品；先不采纳只保留卡片，稍后仍可回来决定。",
    confirmLabel: "采纳 · 写入",
    pickedPrefix: "确认后写入当前作品",
    choices: [],
  };
}

function ArtifactCard(props: { data: ArtifactCardViewData; id?: string }) {
  const { data } = props;
  const ctx = useContext(DockCtx);
  const [adoptBusy, setAdoptBusy] = useState(false);
  const [adoptNotice, setAdoptNotice] = useState<string | null>(null);
  const [adoptError, setAdoptError] = useState<string | null>(null);
  const [proseBusy, setProseBusy] = useState(false);
  const readOnly = data.readOnly === true;
  const payload = (data.payload ?? {}) as Record<string, unknown>;
  const status = data.status ?? "draft";
  const isProsePlan = data.kind === "prose_plan";
  const prosePicker = useProseModelSelection(ctx);
  // 只认服务端计算的 adoptable（draft + 可写世界草案形状）且当前会话可操作；
  // 本地不根据 payload/版本推算能否采纳或已采纳。
  const canAdopt =
    !readOnly && data.adoptable === true && status === "draft";
  // 只要有采纳 dock 在场，所有能进 dock 的待采纳产物都先退场（不只当前那张，
  // 简介多候选也一样）；否则页面多字段一次起草多张时，仍是“几张卡 + 一个问题”
  // 的混杂状态，且作家要回翻历史才能看到待采纳内容。
  const artifactId = data.artifactId ?? data.cardId ?? "";
  const isReviewOnly =
    data.serverStatus === "read_only" &&
    data.stale !== true &&
    !isProsePlan &&
    (data.kind === "text" || data.kind === "report" || data.kind === "pick");
  const promptInDock = Boolean(
    ctx?.promptArtifactId &&
      (canAdopt ||
        isProsePlan ||
        (isReviewOnly && ctx.promptArtifactId === artifactId)),
  );
  const isCharacterDraft = payload.character_draft != null;
  const introCandidates = Array.isArray(payload.candidates)
    ? (payload.candidates as IntroCandidate[]).filter((c) => c && typeof c === "object")
    : [];
  const isIntroDraft = artifactIsIntroDraft(data);
  const isHooksDraft = isIntroDraft && payload.hooks_action === "draft";
  const [introPick, setIntroPick] = useState(0);
  const [hookPicks, setHookPicks] = useState<number[]>(() =>
    introCandidates.map((_, i) => i),
  );
  const pickIntro = (i: number) => {
    if (!isHooksDraft) {
      setIntroPick(i);
      return;
    }
    setHookPicks((prev) =>
      prev.includes(i)
        ? prev.filter((n) => n !== i)
        : [...prev, i].sort((a, b) => a - b),
    );
  };
  // 待采纳内容已经完整搬进输入区上方的采纳 dock：原内联卡先退场，避免
  // “卡还在输出/已有采纳按钮，同时上面又问是否采纳”的重复与混乱。决定完
  // （采纳成 adopted / 点先不采纳）后卡再以终态/可内联采纳形态回到历史。
  if ((canAdopt || isProsePlan || isReviewOnly) && promptInDock) return null;
  const isVolumeDraft =
    data.kind === "text" &&
    typeof (payload.draft as Record<string, unknown> | undefined) === "object" &&
    payload.vol_no != null;
  const isSettingsField =
    payload.stype != null && payload.field != null && payload.value != null;
  const isWorldCard =
    data.kind === "text" &&
    payload.topic != null &&
    payload.draft != null &&
    payload.vol_no == null;
  const isStyleDraft = data.kind === "style_draft";
  const isOgFill =
    data.kind === "text" && payload.chapter_ref != null && payload.fills != null;

  const animateAdoptedToPage = async (): Promise<void> => {
    await animateArtifactAdoptedToPage(ctx, data, isHooksDraft ? 0 : introPick);
  };

  const adoptDomain = (): "settings" | "chapters" | "volumes" =>
    artifactAdoptDomain(data);

  const adopt = async () => {
    if (!canAdopt || adoptBusy) return;
    if (isHooksDraft && hookPicks.length === 0) {
      setAdoptError("请先勾选至少一条伏笔候选。");
      return;
    }
    setAdoptBusy(true);
    setAdoptError(null);
    setAdoptNotice(null);
    try {
      if (!ctx?.postCommand) {
        throw new Error("命令入口尚未就绪，请稍后重试。");
      }
      const artifactId = data.artifactId ?? data.cardId;
      if (!artifactId) {
        throw new Error("这张产物缺少卡片编号，无法采纳。");
      }
      const receipt = await ctx.postCommand(
        buildAdoptArtifactCommand({
          artifactId,
          targetVersion: data.targetVersion,
          choiceIndex: isIntroDraft && !isHooksDraft ? introPick : undefined,
          choiceIndices: isHooksDraft ? hookPicks : undefined,
        }),
      );
      if (!receipt) throw new Error("命令入口尚未就绪，请稍后重试。");
      // 不在本地翻 adopted/写业务：按服务端回执提示，最终状态由 refreshThread
      // snapshot 与 write.effect / tool.artifact 事件共同收敛。
      setAdoptNotice(artifactAdoptNotice(artifactAdoptResult(receipt)));
      // 服务端已唯一写入；先只播放页面字段填入动画，再刷新该域读模型。
      await animateAdoptedToPage();
      if (!notifyHooksArtifactAdopted(data)) ctx.refreshDomain?.(adoptDomain());
    } catch (e) {
      const failure = classifyArtifactAdoptFailure(e);
      if (failure === "already_adopted") {
        setAdoptNotice(ARTIFACT_ADOPT_ALREADY_COPY);
      } else if (failure === "not_adoptable") {
        setAdoptNotice(ARTIFACT_ADOPT_NOT_ADOPTABLE_COPY);
      } else if (failure === "not_found") {
        setAdoptNotice(ARTIFACT_ADOPT_NOT_FOUND_COPY);
      } else if (failure === "conflict") {
        setAdoptError(ARTIFACT_ADOPT_CONFLICT_COPY);
      } else if (failure === "target_changed") {
        setAdoptError(ARTIFACT_ADOPT_TARGET_CHANGED_COPY);
      } else if (failure === "invalid_choice") {
        setAdoptError(ARTIFACT_ADOPT_INVALID_CHOICE_COPY);
      } else {
        setAdoptError(
          (e as Error)?.message || "采纳没有完成，请稍后重试。",
        );
      }
    } finally {
      try {
        await ctx?.refreshThread?.();
      } catch {
        /* 刷新失败不覆盖已显示的服务端结果；follow/重连继续收敛 */
      }
      setAdoptBusy(false);
    }
  };
  const startProse = () => {
    if (proseBusy || !ctx?.proseStart) return;
    setProseBusy(true);
    setAdoptError(null);
    setAdoptNotice(null);
    try {
      ctx.proseStart(
        payload,
        () => setAdoptNotice("已开始生成正文。"),
        prosePicker.selection,
      );
    } catch (e) {
      setAdoptError((e as Error)?.message || "正文生成没有启动，请稍后重试。");
    } finally {
      setProseBusy(false);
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
      data-adoptable={data.adoptable === true ? "true" : undefined}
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
        {status === "draft" && data.stale === true && (
          <span className="cd-badge" data-testid="aui2-artifact-status" data-status="stale">
            旧版 · 目标已更新
          </span>
        )}
      </div>
      {isProsePlan ? (
        <ProsePlanBody
          payload={payload}
          model={prosePicker.show ? prosePicker.model : undefined}
        />
      ) : isIntroDraft ? (
        <IntroCandidatesBody
          candidates={introCandidates}
          picked={isHooksDraft ? hookPicks : [introPick]}
          onPick={pickIntro}
          adopted={status === "adopted"}
          multi={isHooksDraft}
        />
      ) : (
        <CardBody kind={data.kind} payload={payload} />
      )}
      {data.stale === true && (
        <div
          data-testid="aui2-artifact-version-hint"
          style={{ fontSize: 12, color: "var(--muted)", padding: "0 10px 6px" }}
        >
          {canAdopt ? ARTIFACT_ADOPT_VERSION_HINT : "旧版（服务端状态）。这张产物只作历史参考。"}
        </div>
      )}
      {canAdopt && !promptInDock && (
        <div style={{ padding: "0 10px 8px" }}>
          <button
            type="button"
            className="cd-expand-btn"
            data-testid="chat-adopt"
            disabled={adoptBusy || (isHooksDraft && hookPicks.length === 0)}
            onClick={() => void adopt()}
          >
            {adoptBusy ? "采纳中…" : isHooksDraft ? "采纳所选 · 加入台账" : "采纳 · 写入"}
          </button>
        </div>
      )}
      {isProsePlan && !promptInDock && (
        <div style={{ padding: "0 10px 8px" }}>
          <button
            type="button"
            className="cd-expand-btn"
            data-testid="prose-plan-start"
            disabled={proseBusy || !ctx?.proseStart}
            onClick={startProse}
          >
            {proseBusy ? "准备生成…" : "开始生成"}
          </button>
        </div>
      )}
      {adoptNotice && (
        <div
          data-testid="aui2-artifact-notice"
          style={{ fontSize: 12, color: "var(--muted)", padding: "0 10px 8px" }}
        >
          {adoptNotice}
        </div>
      )}
      {adoptError && (
        <div
          role="alert"
          data-testid="aui2-artifact-error"
          style={{ fontSize: 12, color: "var(--danger, #c0392b)", padding: "0 10px 8px" }}
        >
          {adoptError}
        </div>
      )}
      {readOnly && !isProsePlan && typeof data.serverStatus === "string" && (
        <div
          data-testid="aui2-artifact-readonly-note"
          style={{ fontSize: 12, color: "var(--muted)", padding: "0 10px 8px" }}
        >
          {status === "adopted"
            ? "已采纳（服务端状态）。"
            : status === "stale"
              ? "旧版（服务端状态）。这张产物只作历史参考，不会写入作品。"
              : "这张产物只作回看参考，不会写入作品。"}
        </div>
      )}
    </div>
  );
}

/** 产物采纳复用 ask_user_question 的 composer dock 外壳：贴输入框、同折叠/视觉/
 *  单步确认；采纳自己的命令/动画/刷新状态机保持独立，不硬套问答分页。 */
function ArtifactAdoptDock({
  artifact,
  ctx,
  onDismiss,
}: {
  artifact: AgentArtifact;
  ctx: React.ContextType<typeof DockCtx>;
  onDismiss: () => void;
}) {
  const data = useMemo(() => artifactViewDataFromRaw(artifact), [artifact]);
  const dockModel = useMemo(() => resolveArtifactDockModel(data), [data]);
  const isProsePlan = data.kind === "prose_plan";
  const isReadOnlyDock = dockModel.mode === "read_only";
  const isIntroDraft = artifactIsIntroDraft(data);
  const isHooksDraft = isIntroDraft && artifactPayloadRecord(data).hooks_action === "draft";
  const prosePicker = useProseModelSelection(ctx);
  const introCandidates = useMemo(
    () =>
      dockModel.mode === "choice_adopt"
        ? dockModel.choices.map((choice) => ({
            label: choice.label,
            synopsis: choice.description,
          }))
        : [],
    [dockModel],
  );
  const [introPick, setIntroPick] = useState(0);
  const [hookPicks, setHookPicks] = useState<number[]>(() =>
    introCandidates.map((_, i) => i),
  );
  const pickIntro = (i: number) => {
    if (!isHooksDraft) {
      setIntroPick(i);
      return;
    }
    setHookPicks((prev) =>
      prev.includes(i)
        ? prev.filter((n) => n !== i)
        : [...prev, i].sort((a, b) => a - b),
    );
  };
  const [collapsed, setCollapsed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    setCollapsed(false);
    setIntroPick(0);
    setHookPicks(introCandidates.map((_, i) => i));
    setBusy(false);
    setNotice(null);
    setError(null);
  }, [artifact.id]);

  const adopt = async () => {
    if (busy || isReadOnlyDock) return;
    if (isHooksDraft && hookPicks.length === 0) {
      setError("请先勾选至少一条伏笔候选。");
      return;
    }
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      if (isProsePlan) {
        if (!ctx?.proseStart) {
          throw new Error("正文生成入口尚未就绪，请稍后重试。");
        }
        ctx.proseStart(
          artifactPayloadRecord(data),
          () => {
            setNotice("已开始生成正文。");
            onDismiss();
          },
          prosePicker.selection,
        );
        return;
      }
      if (!ctx?.postCommand) {
        throw new Error("命令入口尚未就绪，请稍后重试。");
      }
      const receipt = await ctx.postCommand(
        buildAdoptArtifactCommand({
          artifactId: artifact.id,
          targetVersion: artifact.target_version,
          choiceIndex: isIntroDraft && !isHooksDraft ? introPick : undefined,
          choiceIndices: isHooksDraft ? hookPicks : undefined,
        }),
      );
      if (!receipt) throw new Error("命令入口尚未就绪，请稍后重试。");
      setNotice(artifactAdoptNotice(artifactAdoptResult(receipt)));
      await animateArtifactAdoptedToPage(
        ctx,
        data,
        isIntroDraft && !isHooksDraft ? introPick : 0,
      );
      if (!notifyHooksArtifactAdopted(data)) {
        ctx.refreshDomain?.(artifactAdoptDomain(data));
      }
    } catch (caught) {
      const failure = classifyArtifactAdoptFailure(caught);
      if (failure === "already_adopted") setNotice(ARTIFACT_ADOPT_ALREADY_COPY);
      else if (failure === "not_adoptable") setNotice(ARTIFACT_ADOPT_NOT_ADOPTABLE_COPY);
      else if (failure === "not_found") setNotice(ARTIFACT_ADOPT_NOT_FOUND_COPY);
      else if (failure === "conflict") setError(ARTIFACT_ADOPT_CONFLICT_COPY);
      else if (failure === "target_changed") setError(ARTIFACT_ADOPT_TARGET_CHANGED_COPY);
      else if (failure === "invalid_choice") setError(ARTIFACT_ADOPT_INVALID_CHOICE_COPY);
      else {
        setError((caught as Error)?.message || "采纳没有完成，请稍后重试。");
      }
    } finally {
      try {
        await ctx?.refreshThread?.();
      } catch {
        /* 刷新失败不覆盖已显示的服务端结果；follow/重连继续收敛 */
      }
      setBusy(false);
    }
  };

  return (
    <section
      className={`cd-question-panel cd-artifact-adopt${collapsed ? " collapsed" : ""}`}
      data-testid="artifact-adopt-dock"
      aria-label={isReadOnlyDock ? "查看结果" : "采纳产物"}
    >
      <div className="cd-question-head">
        <span className="cd-question-kicker">
          <span className="cd-question-mark" aria-hidden="true">✓</span>
          {isReadOnlyDock ? "本次结果" : isProsePlan ? "正文方案" : "产物采纳"}
        </span>
        <span className="cd-question-tools">
          <span className="cd-question-progress">
            {isReadOnlyDock ? "只读" : "待确认"}
          </span>
          <button
            type="button"
            className="cd-question-icon-btn"
            aria-label={collapsed ? "展开采纳面板" : "收起采纳面板"}
            aria-expanded={!collapsed}
            title={collapsed ? "展开采纳确认" : "收起采纳确认"}
            onClick={() => setCollapsed((value) => !value)}
          >
            {collapsed ? "⌄" : "⌃"}
          </button>
        </span>
      </div>
      {!collapsed && (
        <>
          <div className="cd-question-scroll">
            <h3 className="cd-question-title">
              <span className="cd-question-topic">{dockModel.topic}</span>
              {dockModel.prompt}
            </h3>
            <div className="cd-artifact-adopt-body" data-testid="artifact-adopt-content">
              {dockModel.mode === "choice_adopt" ? (
                <IntroCandidatesBody
                  candidates={introCandidates}
                  picked={isHooksDraft ? hookPicks : [introPick]}
                  onPick={pickIntro}
                  multi={isHooksDraft}
                />
              ) : isProsePlan ? (
                <ProsePlanBody
                  payload={artifactPayloadRecord(data)}
                  model={prosePicker.show ? prosePicker.model : undefined}
                />
              ) : (
                <CardBody kind={data.kind} payload={data.payload} />
              )}
            </div>
            <p className="cd-question-detail">{dockModel.detail}</p>
            {notice && (
              <div
                className="cd-question-detail"
                data-testid="artifact-adopt-notice"
                role="status"
              >
                {notice}
              </div>
            )}
            {error && (
              <div
                className="cd-question-error"
                data-testid="artifact-adopt-error"
                role="alert"
              >
                {error}
              </div>
            )}
          </div>
          {isReadOnlyDock ? (
            <div className="cd-question-foot">
              <span className="cd-question-picked">{dockModel.pickedPrefix}</span>
              <span className="cd-question-foot-right">
                <button
                  type="button"
                  className="cd-question-primary"
                  data-testid="artifact-adopt-dismiss"
                  onClick={onDismiss}
                >
                  收起
                </button>
              </span>
            </div>
          ) : (
            <div className="cd-question-foot">
              <button
                type="button"
                className="cd-question-skip"
                data-testid="artifact-adopt-dismiss"
                disabled={busy}
                onClick={onDismiss}
              >
                {isProsePlan ? "先不生成" : "先不采纳"}
              </button>
              <span className="cd-question-foot-right">
                <span className="cd-question-picked">
                  {busy
                    ? isProsePlan
                      ? "准备生成…"
                      : "正在写入…"
                    : dockModel.mode === "choice_adopt"
                      ? dockModel.multiSelect
                        ? `已选 ${hookPicks.length} 条 · ${dockModel.pickedPrefix}`
                        : `已选第 ${introPick + 1} 条 · ${dockModel.pickedPrefix}`
                      : dockModel.pickedPrefix}
                </span>
                <button
                  type="button"
                  className="cd-question-primary"
                  data-testid="chat-adopt"
                  disabled={busy || (isHooksDraft && hookPicks.length === 0)}
                  onClick={() => void adopt()}
                >
                  {busy
                    ? isProsePlan
                      ? "准备生成…"
                      : "采纳中…"
                    : dockModel.confirmLabel || "采纳 · 写入"}
                </button>
              </span>
            </div>
          )}
        </>
      )}
    </section>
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
  const { data } = props;
  const ctx = useContext(DockCtx);
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const [actionNotice, setActionNotice] = useState<string | null>(null);
  const [staleClickHint, setStaleClickHint] = useState(false);
  // v2 卡：只有 pending 且 actionable 才允许操作；只读/终态一律展示服务端状态。
  const actionable =
    data.status === "pending" &&
    data.actionable !== false &&
    data.readOnly !== true;

  const decide = async (decision: "approved" | "denied") => {
    if (!actionable) return;
    setBusy(true);
    setActionError(null);
    setActionNotice(null);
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
  };

  const statusText = data.statusLabel ?? data.status ?? null;
  const superseded = data.status === "superseded";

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
      {actionNotice && (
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
          data-testid="aui2-gate-status"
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
            允许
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
      if (data.entityType === "hook" && ctx?.projectId) {
        window.dispatchEvent(
          new CustomEvent("hooks-changed", {
            detail: { projectId: ctx.projectId, source: "assistant-undo" },
          }),
        );
      }
    } catch (caught) {
      const failure = classifyUndoEffectFailure(caught);
      if (failure.kind === "already_undone") setDone(true);
      setError(failure);
    } finally {
      setBusy(false);
    }
  };
  const reload = () => {
    if (data.entityType === "hook" && ctx?.projectId) {
      window.dispatchEvent(
        new CustomEvent("hooks-changed", {
          detail: { projectId: ctx.projectId, source: "assistant-undo" },
        }),
      );
      return;
    }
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

function fmtElapsed(sec: number): string {
  return sec < 60 ? `${sec} 秒` : `${Math.floor(sec / 60)} 分 ${sec % 60} 秒`;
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

/** 运行中按真实顺序插回的中间旁白（不是最终回答；与过程卡同刻同列）。 */
function TraceTextCard({ data }: { data: ChatTraceTextCardData }) {
  return (
    <div
      className="ant-bubble-content ant-bubble-content-wrapper-card ant-bubble-content-borderless cd-trace-text"
      data-testid="chat-proc-text"
    >
      <div
        className="x-markdown ant-markdown"
        dangerouslySetInnerHTML={{ __html: renderMarkdown(data.text) }}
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
  // 所有长耗时工具共用：运行中卡从挂载起走真实已等秒数，不伪造步数/进度。
  const [startedAt] = useState<number | null>(() => (running ? Date.now() : null));
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!running || startedAt == null) return;
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [running, startedAt]);
  const elapsed =
    running && startedAt != null
      ? Math.max(0, Math.floor((now - startedAt) / 1000))
      : null;
  const runningSummary = `${label || "正在执行…"}${
    elapsed != null ? ` · 已等 ${fmtElapsed(elapsed)}` : ""
  }`;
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
    ? runningSummary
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
function terminalFailureNote(statusReason: string | null | undefined): string | null {
  if (!statusReason) return null;
  if (statusReason === "model_client_unavailable") {
    return "没有可用的模型。请先在模型选择里为这本书指定一个模型，或到「模型配置」检查 Key 后再重试。";
  }
  if (statusReason === "missing_user_message") {
    return "找不到这条提交对应的用户消息，请重新发送。";
  }
  if (statusReason === "upstream_error") {
    return "模型接口没有返回结果（网络超时或上游异常）。这一轮没有完成，已生成的内容会保留，可直接重试。";
  }
  return null;
}

function TerminalNoticeCard(props: { data: ChatTerminalNoticeData; id?: string }) {
  const { data } = props;
  const note = terminalFailureNote(data.statusReason);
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
      {note && (
        <div className="cd-dim" data-testid="chat-terminal-reason">
          {note}
        </div>
      )}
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

function QuestionAnswerCard({ data }: { data: ChatQuestionAnswerCardData }) {
  const question = data.question;
  const answerById = new Map(
    (question.answers ?? []).map((answer) => [answer.question_id, answer]),
  );
  const rows = (question.questions ?? []).flatMap((item) => {
    const answer = answerById.get(item.id);
    if (!answer) return [];
    const selected = answer.selected ?? [];
    const custom = (answer.custom ?? "").trim();
    if (!selected.length && !custom) return [];
    const value = [
      selected.length ? selected.join("、") : "",
      custom ? (selected.length ? `其他：${custom}` : custom) : "",
    ]
      .filter(Boolean)
      .join("；");
    return [{ key: item.id, label: item.header || item.question, value }];
  });
  return (
    <div
      className="cd-question-answer"
      data-testid={`question-answer-${question.id}`}
    >
      <div className="cd-question-answer-kicker">你的选择</div>
      {rows.length ? (
        rows.map((row) => (
          <div className="cd-question-answer-row" key={row.key}>
            <span className="cd-question-answer-q">{row.label}</span>
            <span className="cd-question-answer-a">{row.value}</span>
          </div>
        ))
      ) : (
        <div className="cd-question-answer-a">已跳过这组问题</div>
      )}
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
  trace_text: TraceTextCard,
  error: ErrorCard,
  sys_action: SysActionCard,
  plan: PlanCard,
  question_answer: QuestionAnswerCard,
};

/** 产物卡数据形状见 protocol.ts（ArtifactCardData/cardTargetKey 已迁出） */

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

const EMPTY_UI_EFFECTS: NonNullable<
  import("@/lib/assistantSync/reducer").AssistantSyncState["uiEffects"]
> = [];
const EMPTY_WRITE_EFFECTS: NonNullable<
  import("@/lib/assistantSync/reducer").AssistantSyncState["writeEffects"]
> = {};
const EMPTY_SESSION_MESSAGES: NonNullable<
  import("@/lib/assistantSync/reducer").AssistantSyncState["sessions"][string]
>["messages"] = [];

/**
 * 会话消息桥独立订阅完整 view：高频思考/工具/正文 transient 只重渲染这个
 * 无 DOM 的桥组件并更新 ChatAnywhere ref；Aui2Dock 宿主只订阅控制态（是否
 * 有会话/只读/streaming/run/容量），不再每个流式帧整组件重跑。
 */
function AssistantSessionMessageBridge({
  store,
  sessionId,
  enabled,
  apiRef,
  projectId,
  threadKey,
  localEchoes,
}: {
  store: AssistantSyncStore;
  sessionId: string | null;
  enabled: boolean;
  apiRef: React.RefObject<ChatAnywhereRef | null>;
  projectId: string;
  threadKey: string;
  localEchoes: readonly AssistantLocalEcho[];
}) {
  const viewOptions = useMemo(
    () => ({
      projectId,
      localEchoes,
      cardsReadOnly: true,
      allowPlanRestart: true,
      allowInteractionActions: true,
      allowApprovalActions: true,
      allowEffectActions: true,
      allowArtifactActions: true,
    }),
    [projectId, localEchoes],
  );
  const syncView = useAssistantSyncSession(store, sessionId, viewOptions).view;

  useChatMessageBridge(apiRef, syncView, enabled);
  return null;
}

export function Aui2Dock({
  projectId,
  page: pageProp,
  scope: scopeProp,
  onUpgrade,
  onCloseDrawer,
  onOpenAction: onOpenActionProp,
  onStreamingChange,
  onEffects: onEffectsProp,
  onEffect: onEffectProp,
  pageUnsaved: pageUnsavedProp,
  getPageProse: getPageProseProp,
  autoAsk: autoAskProp,
  hostNotice: hostNoticeProp,
  assistantSyncSessionId,
  streamSettingsField: streamSettingsFieldProp,
  streamStyleFields: streamStyleFieldsProp,
  streamChapterFields: streamChapterFieldsProp,
  streamVolumeFields: streamVolumeFieldsProp,
  onProsePlanStart,
}: {
  projectId: string;
  /** 缺省由 AssistantPageBridge 提供；直接单测可传 props。 */
  page?: string;
  scope?: ChatPageScope;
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
  /**
   * v2 默认路径显式查看某个会话（例如历史只读会话）；省略=跟随线程 current。
   * 历史 UI / 继续此对话仍在 3.7，这里只提供渲染与发送守卫的接点。
   */
  assistantSyncSessionId?: string | null;
  /** 服务端写入成功后，按当前可见页面播放字段填入动画（不写库）。 */
  streamSettingsField?: (
    stype: string,
    field: string,
    value: unknown,
    label?: string,
    auto?: boolean,
  ) => Promise<string | null>;
  streamChapterFields?: (
    ref: string,
    fields: Record<string, unknown>,
    auto?: boolean,
  ) => Promise<string | null>;
  streamVolumeFields?: (
    ref: string,
    fields: Record<string, unknown>,
    auto?: boolean,
  ) => Promise<string | null>;
  streamStyleFields?: (fields: Record<string, unknown>) => Promise<string | null>;
  /** 正文方案卡「开始生成」宿主桥：确认/拦截/开流在宿主，onStarted 真开流后才回调。 */
  onProsePlanStart?: (
    payload: Record<string, unknown>,
    onStarted?: () => void,
    modelSelection?: ModelSelection,
  ) => void;
}) {
  const pageBridge = useAssistantPageBridge();
  const page = pageBridge?.page ?? pageProp ?? "";
  const scope = (pageBridge?.scope ?? scopeProp) as ChatPageScope;
  const pageUnsaved = pageBridge
    ? pageBridge.readInputContext().pageUnsaved
    : pageUnsavedProp;
  const getPageProse = pageBridge
    ? () => pageBridge.readInputContext().proseText ?? ""
    : getPageProseProp;
  const autoAsk = pageBridge ? pageBridge.autoAsk : autoAskProp;
  const hostNotice = pageBridge ? pageBridge.hostNotice : hostNoticeProp;
  const onOpenAction = pageBridge ? pageBridge.openAction : onOpenActionProp;
  const onEffects = pageBridge ? pageBridge.onEffects : onEffectsProp;
  const onEffect = pageBridge ? pageBridge.onEffect : onEffectProp;
  const streamSettingsField =
    pageBridge?.presentation.streamSettingsField ?? streamSettingsFieldProp;
  const streamStyleFields =
    pageBridge?.presentation.streamStyleFields ?? streamStyleFieldsProp;
  const streamChapterFields =
    pageBridge?.presentation.streamChapterFields ?? streamChapterFieldsProp;
  const streamVolumeFields =
    pageBridge?.presentation.streamVolumeFields ?? streamVolumeFieldsProp;
  const fallbackPresentation = useMemo(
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
  const playPresentation =
    pageBridge?.presentation.play ?? fallbackPresentation.play;
  const threadKey = threadKeyOf(scope);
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
    enabled: Boolean(projectId),
    subscribeState: false,
  });
  const apiRef = useRef<ChatAnywhereRef | null>(null);
  const dockRef = useRef<HTMLDivElement | null>(null);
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
  /** 提交后问题面板的短窗兜底对齐定时器（SSE 若晚到/漏帧，不让面板等下一次重连）。 */
  const postSubmitQuestionTimersRef = useRef<number[]>([]);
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
  const syncView = useAssistantSyncControlView(
    syncRuntime.store,
    syncSessionId,
  );
  const activeQuestion = useAssistantSyncSelector(
    syncRuntime.store,
    (current) => selectActiveQuestion(current, syncSessionId),
  );
  const syncLiveToolSignature = useAssistantSyncSelector(
    syncRuntime.store,
    (current) => {
      const session = syncSessionId ? current.sessions[syncSessionId] : null;
      const live =
        syncSessionId && session?.run
          ? current.liveProcesses?.[syncSessionId]?.[session.run.id]
          : null;
      return liveToolSignature(live?.items);
    },
  );
  const syncQueue = syncRuntime.thread?.queue ?? null;
  const pendingSyncQueueCount = syncQueue ? pendingQueueItems(syncQueue).length : 0;
  const hasQueueDock = pendingSyncQueueCount > 0;
  const queueItemsKey = syncQueue
    ? (syncQueue.items ?? []).map((item) => item.id).join("|")
    : "";
  const queueActiveRunId =
    syncView.run?.id ??
    syncRuntime.thread?.activeRun?.id ??
    syncQueue?.activeRunId ??
    null;
  const lastTerminal = useAssistantSyncSelector(
    syncRuntime.store,
    (current) =>
      syncSessionId
        ? current.sessions[syncSessionId]?.lastTerminal ?? null
        : null,
  );
  const pendingAdoptArtifact = useAssistantSyncSelector(
    syncRuntime.store,
    (current) => selectPendingAdoptArtifact(current, syncSessionId),
  );
  const pendingReviewArtifact = useAssistantSyncSelector(
    syncRuntime.store,
    (current) => selectPendingReviewArtifact(current, syncSessionId),
  );
  const [dismissedAdoptIds, setDismissedAdoptIds] = useState<string[]>([]);
  const pendingDockArtifact = pendingAdoptArtifact ?? pendingReviewArtifact;
  const adoptDockArtifact =
    pendingDockArtifact &&
    !syncView.readOnly &&
    syncView.isCurrent &&
    !dismissedAdoptIds.includes(pendingDockArtifact.id)
      ? pendingDockArtifact
      : null;
  const activeQuestionRef = useRef(activeQuestion);
  activeQuestionRef.current = activeQuestion;
  useEffect(
    () => () => {
      for (const timer of postSubmitQuestionTimersRef.current) {
        window.clearTimeout(timer);
      }
      postSubmitQuestionTimersRef.current = [];
    },
    [threadKey],
  );
  // 工具步刚启动时，模型通常紧接着就会出 ask_user_question。若 follow 帧
  // 漏了/晚了 question.changed，趁工具步事件到达 600ms 后主动 merge 一次
  // snapshot 把 pending 问题捞回；已有问题或换了会话自动取消。
  const syncStore = syncRuntime.store;
  const syncRefreshThread = syncRuntime.refreshThread;
  useEffect(() => {
    if (!syncLiveToolSignature || activeQuestion || !syncSessionId) return;
    const timer = window.setTimeout(() => {
      if (activeQuestionRef.current) return;
      const state = syncStore.getState();
      if (!state.sessions[syncSessionId]) return;
      void syncRefreshThread(undefined, { messageMode: "merge" }).catch(() => {
        /* 兜底失败由 follow/重连继续收敛 */
      });
    }, 600);
    return () => window.clearTimeout(timer);
  }, [
    syncLiveToolSignature,
    activeQuestion,
    syncSessionId,
    syncStore,
    syncRefreshThread,
  ]);
  const [questionLayerBottom, setQuestionLayerBottom] = useState(146);
  const [questionReserveHeight, setQuestionReserveHeight] = useState(0);
  const syncUiEffects = useAssistantSyncSelector(
    syncRuntime.store,
    (current) => current.uiEffects ?? EMPTY_UI_EFFECTS,
  );
  const syncWriteEffects = useAssistantSyncSelector(
    syncRuntime.store,
    (current) => current.writeEffects ?? EMPTY_WRITE_EFFECTS,
  );
  const syncBookTier = useAssistantSyncSelector(
    syncRuntime.store,
    (current) => current.books[projectId]?.grants.tier ?? null,
  );
  const syncSessionMessages = useAssistantSyncSelector(
    syncRuntime.store,
    (current) =>
      (syncSessionId
        ? current.sessions[syncSessionId]?.messages
        : undefined) ?? EMPTY_SESSION_MESSAGES,
  );
  // 问题面板贴在 ChatAnywhere 输入区正上方：测 sender wrapper 的顶边相对
  // dock 底部的位置（输入区会随内容/文件变高）。找不到 wrapper 的测试环境用
  // 默认 146px，仅影响视觉位置。
  useLayoutEffect(() => {
    if (!activeQuestion && !adoptDockArtifact && !hasQueueDock) {
      setQuestionReserveHeight(0);
      return;
    }
    const root = dockRef.current;
    if (!root) return;
    let raf = 0;
    const sender = root.querySelector<HTMLElement>(
      '[class*="chat-anywhere-sender-wrapper"]',
    );
    const measure = () => {
      cancelAnimationFrame(raf);
      raf = requestAnimationFrame(() => {
        const currentSender = root.querySelector<HTMLElement>(
          '[class*="chat-anywhere-sender-wrapper"]',
        );
        if (!currentSender) return;
        const rootRect = root.getBoundingClientRect();
        const senderRect = currentSender.getBoundingClientRect();
        if (!rootRect.height || !senderRect.height) return;
        const bottom = Math.max(
          8,
          Math.round(rootRect.bottom - senderRect.top + 8),
        );
        setQuestionLayerBottom((previous) =>
          previous === bottom ? previous : bottom,
        );
        const layer = root.querySelector<HTMLElement>(".cd-composer-dock-stack");
        const layerHeight = layer?.getBoundingClientRect().height ?? 0;
        const reserve = Math.max(0, Math.round(layerHeight + 10));
        // 给 ChatAnywhere 消息列表保留底部空间：面板伸缩时最后一条消息和
        // 过程卡不被盖住（是 overlay，但滚动容器底垫跟着面板高度走）。
        root.style.setProperty("--cd-question-reserve", `${reserve}px`);
        setQuestionReserveHeight((previous) =>
          previous === reserve ? previous : reserve,
        );
      });
    };
    if (typeof ResizeObserver !== "undefined" && sender) {
      const observer = new ResizeObserver(measure);
      observer.observe(sender);
      observer.observe(root);
      const layer = root.querySelector<HTMLElement>(".cd-composer-dock-stack");
      if (layer) observer.observe(layer);
      measure();
      window.addEventListener("resize", measure);
      return () => {
        cancelAnimationFrame(raf);
        observer.disconnect();
        window.removeEventListener("resize", measure);
      };
    }
    measure();
    window.addEventListener("resize", measure);
    return () => {
      cancelAnimationFrame(raf);
      window.removeEventListener("resize", measure);
    };
  }, [
    activeQuestion?.id,
    activeQuestion?.revision,
    adoptDockArtifact?.id,
    hasQueueDock,
    queueItemsKey,
  ]);

  useEffect(() => {
    if (activeQuestion || adoptDockArtifact || hasQueueDock) return;
    dockRef.current?.style.setProperty("--cd-question-reserve", "0px");
  }, [activeQuestion, adoptDockArtifact, hasQueueDock]);

  // run 在首个 attempt 前就 failed（典型：本书未绑模型）时没有 assistant message
  // 可挂终态卡；由 assembler 的独立终态卡显示失败原因。另补一次 merge snapshot，
  // 把可能没被 consumed scope 事件清掉的队列项收回（只在无消息终态做一次，正常
  // 结束不刷新，保留 terminal 性能优化）。
  const terminalResyncRef = useRef<string | null>(null);
  useEffect(() => {
    if (
      !lastTerminal ||
      !lastTerminal.runId ||
      lastTerminal.status === "completed" ||
      terminalResyncRef.current === lastTerminal.runId
    ) {
      return;
    }
    if (
      syncSessionMessages.some(
        (message) => message.run_id === lastTerminal.runId,
      )
    ) {
      return;
    }
    terminalResyncRef.current = lastTerminal.runId;
    void syncRuntime.refreshThread(undefined, { messageMode: "merge" }).catch(() => {
      /* 终态卡仍显示；follow/重连负责快照补齐 */
    });
  }, [lastTerminal, syncSessionMessages, syncRuntime]);

  // 4.4：页面卸载/刷新后仍可从回执撤销——本机缓存只保存 undoable effect 的
  // 身份/版本/before/after/receipt；服务端仍校验归属与当前版本，不授予授权。
  useEffect(() => {
    if (!syncRuntime.store) return;
    const persisted = loadPersistedWriteEffects(projectId);
    if (persisted.length > 0) {
      syncRuntime.store.dispatch({
        type: "hydrate_write_effects",
        effects: persisted,
      });
    }
  }, [projectId, syncRuntime.store]);

  // assistant.effect 瞬态 UI 信号：只触发本组件挂载后新到的条目（旧帧/重挂/重连
  // 留下的条目只做 seed 标记，不重放）；同一条目按 session/run/attempt/seq 去重。
  const uiEffectSeenRef = useRef<{ store: object; ids: Set<string> } | null>(null);
  useEffect(() => {
    const store = syncRuntime.store;
    if (!store) return;
    const effects = syncUiEffects;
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
    syncRuntime.store,
    syncUiEffects,
    onEffect,
  ]);

  // 4.5：write.effect 事件按域刷新读模型；同一 effect 的写入→撤销各只触发一次。
  const refreshedWriteEffectRef = useRef<Set<string>>(new Set());
  useEffect(() => {
    const effects = Object.values(syncWriteEffects);
    const domains = new Set<string>();
    for (const effect of effects) {
      const sig = `${effect.id}:${effect.undoneAt ? "undone" : "written"}`;
      if (refreshedWriteEffectRef.current.has(sig)) continue;
      refreshedWriteEffectRef.current.add(sig);
      // 产物采纳的 effect 由 ArtifactCard 在播放完页面填入动画后再 refreshDomain，
      // 这里不抢先刷新（否则服务端新值先落表，动画还没开始就被重载覆盖）。
      if (effect.toolCallId?.startsWith("adopt:") && !effect.undoneAt) continue;
      if (effect.entityType === "hook" && projectId) {
        window.dispatchEvent(
          new CustomEvent("hooks-changed", {
            detail: { projectId, source: "assistant-undo" },
          }),
        );
      }
      const domain = writeEffectRefreshDomain(effect.entityType);
      if (domain) domains.add(domain);
    }
    if (domains.size > 0 && onEffects) {
      onEffects(
        [...domains].map((domain) => ({ action: "refresh", domain })),
      );
    }
  }, [syncWriteEffects, onEffects, projectId]);

  // 页面卸载/刷新前的本机 effect 身份缓存（仅当前书，仅 undoable 未撤销项）。
  useEffect(() => {
    if (!syncRuntime.store) return;
    const latest = syncRuntime.store.getState();
    savePersistedWriteEffects(
      projectId,
      Object.values(latest.writeEffects ?? {}),
    );
  }, [projectId, syncRuntime.store, syncWriteEffects]);
  const syncQueueRef = useRef<HTMLDivElement | null>(null);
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
  const modelReadyForSubmit = !(
    modelStatus.modelOptions.length > 0 &&
    !modelStatus.loading &&
    !effectiveModelKey
  );
  const modelReadyRef = useRef(modelReadyForSubmit);
  modelReadyRef.current = modelReadyForSubmit;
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
  /** 停止当前 run（按 runId 的 cancel_run；由发送键翻转出的方框触发）。 */
  const stopRun = useCallback(() => {
    const runId = syncView.run?.id ?? syncRuntime.thread?.activeRun?.id ?? null;
    if (!runId) return;
    // 取消回执一到就用服务端真相重取线程（已终态/取消收口中都立刻翻回发送
    // 箭头，不靠等下一次事件轮询）；失败也刷新一次，避免本地旧 streaming。
    // 停止显示由 run.terminal / run 状态事件收口；不再额外 refreshThread 补偿。
    void syncRuntime.cancelRun(runId).catch(() => {});
  }, [syncRuntime, syncView.run?.id]);
  // 停止钮回 main：就在发送键里，run 中发送箭头翻成方框（ChatAnywhere 的
  // loading 语义），点击方框走 onStop -> cancel_run 取消当前 run；收口翻回箭头。
  // ref 未就绪（挂载竞速）按帧重试有上限。
  useEffect(() => {
    let raf = 0;
    let tries = 120;
    const apply = (api: ChatAnywhereRef) => api.setLoading(syncView.streaming);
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
  }, [syncView.streaming]);

  // v2：服务端 durable/queue 已接受这条 requestId 后清掉本地 echo（3.6 之前只做
  // 最小回显；身份仍以服务端 messageId/queue id 为准，ChatAnywhere 里同 id 替换）。
  useEffect(() => {
    if (syncEchoes.length === 0) return;
    const settled = new Set<string>();
    for (const message of syncSessionMessages) {
      const payload = message.payload;
      if (!payload || typeof payload !== "object") continue;
      const record = payload as Record<string, unknown>;
      const requestId =
        typeof record.request_id === "string"
          ? record.request_id
          : typeof record.requestId === "string"
            ? record.requestId
            : null;
      if (requestId) settled.add(requestId);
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
    syncEchoes,
    syncSessionMessages,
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
    onStreamingChange?.(syncView.streaming);
  }, [syncView.streaming, onStreamingChange]);

  // v2：授权档位只读展示来自新 store（切换命令属后续；UI 在 v2 下禁用旧端点）。
  useEffect(() => {
    const raw = syncBookTier;
    const next = normalizePolicyTier(raw) as Tier | null;
    if (next && tierRef.current !== next) {
      tierRef.current = next;
      setTierState(next);
    }
  }, [syncBookTier, projectId]);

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
  const refreshDomain = useCallback(
    (domain: "settings" | "chapters" | "volumes" | "kb") => {
      onEffects?.([{ action: "refresh", domain }]);
    },
    [onEffects],
  );
  /** 3.11 计划卡“重新发起”：只写输入框并聚焦，绝不提交（发送仍是普通 submit 链）。 */
  const prefillPlanRestart = useCallback(
    (text: string) => {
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
    [syncView.hasSession, syncView.readOnly],
  );
  const dockCtx = useMemo(
    () => ({
      projectId,
      refreshDomain,
      prefillPlanRestart,
      postCommand: syncRuntime.postCommand,
      refreshThread: syncRuntime.refreshThread,
      promptArtifactId: adoptDockArtifact?.id ?? null,
      streamSettingsField,
      streamStyleFields,
      streamChapterFields,
      streamVolumeFields,
      playPresentation,
      proseStart: onProsePlanStart,
      proseModel: {
        options: modelStatus.modelOptions,
        bookKey: bookModelKey,
        ready: modelStatus.aiState === "ready",
      },
    }),
    [
      projectId,
      refreshDomain,
      prefillPlanRestart,
      syncRuntime.postCommand,
      syncRuntime.refreshThread,
      adoptDockArtifact?.id,
      streamSettingsField,
      streamStyleFields,
      streamChapterFields,
      streamVolumeFields,
      playPresentation,
      onProsePlanStart,
      modelStatus.modelOptions,
      modelStatus.aiState,
      bookModelKey,
    ],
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
      // 3.1：书级档位由服务端 /auth 确认；不使用旧的 per-session permission-tier。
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
    },
    [projectId, syncRuntime],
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
          if (syncPendingSubmitRef.current?.requestId === requestId) {
            syncPendingSubmitRef.current = null;
          }
          // 收据被接受后本地 echo 保留到权威快照/队列项出现；refresh 用 merge 模式，
          // 不重建未变化的 durable message（仅补入新的 user message），避免发送瞬间
          // 整份历史重渲染。快照失败时 echo 仍在，由 follow/重连补齐。
          try {
            await syncRuntime.refreshThread(undefined, { messageMode: "merge" });
            setSyncEchoes((prev) => prev.filter((echo) => echo.requestId !== requestId));
          } catch {
            /* 收据已接受；snapshot 失败由 follow/重连继续补齐，echo 不消失 */
          }
          // 首轮工具调用通常在 1–2 秒内落下 ask_user_question。若 follow 帧
          // 晚到/漏帧，下一次心跳/重连前问题面板会迟显；提交后短窗内补几次
          // merge snapshot（只对齐当前会话，已有活动问题后不再拉），保证面板
          // 在模型刚出问题时就能出现。到期未出现/已离开线程则自动放弃。
          for (const timer of postSubmitQuestionTimersRef.current) {
            window.clearTimeout(timer);
          }
          postSubmitQuestionTimersRef.current = [];
          const submittedThread = threadKeyRef.current;
          for (const delay of [1500, 3500, 7000, 12000]) {
            const timer = window.setTimeout(() => {
              postSubmitQuestionTimersRef.current =
                postSubmitQuestionTimersRef.current.filter((id) => id !== timer);
              if (
                threadKeyRef.current !== submittedThread ||
                activeQuestionRef.current
              ) {
                return;
              }
              const state = syncRuntime.store.getState();
              const currentThread = Object.values(state.threads).find(
                (candidate) =>
                  candidate.novelId === projectId &&
                  candidate.threadKey === submittedThread,
              );
              const sid = currentThread?.currentSessionId ?? null;
              if (!sid || !state.sessions[sid]) return;
              void syncRuntime
                .refreshThread(undefined, { messageMode: "merge" })
                .catch(() => {
                  /* 兜底刷新失败由 follow/重连继续收敛 */
                });
            }, delay);
            postSubmitQuestionTimersRef.current.push(timer);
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
      if (activeQuestionRef.current) {
        toast.info("请先回答上面的问题，或点「跳过本题」");
        // ChatAnywhere 在 onSubmit 返回后会清空输入框；把用户刚才输入的字
        // 放回去，避免“问题还没答完，我写的话没了”。
        requestAnimationFrame(() => {
          apiRef.current?.setInputContent?.(query);
        });
        return;
      }
      if (!modelReadyRef.current) {
        // 模型选项已经加载，但好书未绑定模型且没有本次选择：后端 run 会在
        // 首个 attempt 前 model_client_unavailable。先在本地拦住，不要把
        // 用户消息送进队列后只看到“排队中”。
        toast.info("先选一个模型再发送：点输入框底部的模型选择（选模型）");
        requestAnimationFrame(() => {
          apiRef.current?.setInputContent?.(query);
        });
        return;
      }
      await onSubmitSyncV2(query);
    },
    [onSubmitSyncV2],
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

  // 宿主回灌通知（c-dock-gen-error-feedback）：seq 变更即消费一次，只显示本地
  // notice 条（不写服务端消息/队列；瞬态宿主侧问题不落库）。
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
    setSyncHostNotice({ seq, message });
  }, [hostNotice]);

  // v2：容量读数来自 store 的 context_capacity（旧路径仍用本地 ctx state）。
  const capacity = syncView.contextCapacity;
  const shownCtx =
    capacity && capacity.window > 0
      ? {
          estTokens: capacity.estimated_tokens,
          window: capacity.window,
          pct: capacity.pct,
        }
      : null;
  const ctxPct = shownCtx ? Math.min(100, shownCtx.pct) : 0;
  const ctxHot = ctxPct >= 80;
  // 3.2 后台 run 摘要：来自新 sync store（overview/snapshot 恢复），与旧镜像无关。
  const syncRows = syncRuntime.backgroundThreads.filter(
    (row) => row.activeRun !== null || row.pendingCount > 0,
  );
  const syncActiveRunId =
    syncView.run?.id ??
    syncRuntime.thread?.activeRun?.id ??
    syncRuntime.thread?.queue.activeRunId ??
    null;
  const syncHistory = syncRuntime.thread?.history;
  const syncHistorySessions = (syncHistory?.sessions ?? []).filter(
    (session) => !syncHistoryClearedIds.includes(session.id),
  );
  const syncViewingHistory =
    syncPinnedSessionId !== null &&
    syncPinnedSessionId !== (syncRuntime.thread?.currentSessionId ?? null);

  // 作家界面结构以 main 为准：v2 历史/队列不暴露入口；原本放在对话区上方的
  // 常驻提示迁移到全站既有 toast，保留反馈但不新增/移动布局。
  useEffect(() => {
    if (syncSubmitError) toast.error(syncSubmitError);
  }, [syncSubmitError]);
  useEffect(() => {
    if (syncSubmitNotice) toast.success(syncSubmitNotice);
  }, [syncSubmitNotice]);
  useEffect(() => {
    if (syncHostNotice) toast.error(syncHostNotice.message);
  }, [syncHostNotice]);
  useEffect(() => {
    if (syncAuthError) toast.error(syncAuthError.message);
    else if (syncAuthNotice) toast.success(syncAuthNotice);
  }, [syncAuthError, syncAuthNotice]);

  return (
    <div
      ref={dockRef}
      className="chatdock aui2"
      data-testid="aui2-dock"
      style={{ "--cd-question-reserve": `${questionReserveHeight}px` } as CSSProperties}
      data-dialog-prose={dialogProseOn ? "on" : "off"}
      data-question-active={activeQuestion ? "true" : undefined}
    >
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
          <AssistantSessionMessageBridge
            store={syncRuntime.store}
            sessionId={syncSessionId}
            enabled={syncRuntime.enabled}
            apiRef={apiRef}
            projectId={projectId}
            threadKey={threadKey}
            localEchoes={syncEchoes}
          />
          <ChatAnywhere
            key={syncView.remountKey}
            ref={apiRef}
            onInput={{
              onSubmit,
              // 3.7：历史只读会话的输入区不可用（服务端 read_only 或本窗口已选非
              // 当前历史会话的即时态都禁用，不等 snapshot 到达才生效）。
              // 但新书/新页面还没有 agent_threads 行，snapshot 404；adapter 把
              // “无 session”也归为 readOnly（用于消息卡），这里不能据此禁输入，
              // 否则新书每一页的助手都打不了字。无 session 的提交会由后端建线程。
              disabled:
                (syncView.hasSession && syncView.readOnly) || syncViewingHistory,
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
                    title="书级授权档位，本书内跨线程生效"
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
      {(activeQuestion || adoptDockArtifact || hasQueueDock) && (
        <div
          className="cd-composer-dock-stack"
          data-testid="composer-dock-stack"
          style={{ bottom: questionLayerBottom }}
        >
          {activeQuestion && (
            <div className="cd-question-layer" data-testid="question-layer">
              <QuestionComposer
                key={activeQuestion.id}
                question={activeQuestion}
                postCommand={syncRuntime.postCommand}
                onRefresh={() =>
                  syncRuntime.refreshThread(undefined, { messageMode: "merge" })
                }
              />
            </div>
          )}
          {adoptDockArtifact && (
            <div className="cd-adopt-layer" data-testid="adopt-layer">
              <ArtifactAdoptDock
                key={adoptDockArtifact.id}
                artifact={adoptDockArtifact}
                ctx={dockCtx}
                onDismiss={() =>
                  setDismissedAdoptIds((previous) =>
                    previous.includes(adoptDockArtifact.id)
                      ? previous
                      : [...previous, adoptDockArtifact.id],
                  )
                }
              />
            </div>
          )}
          {hasQueueDock && syncQueue && (
            <div className="cd-queue-layer" data-testid="queue-layer">
              <AssistantSyncQueue
                state={syncRuntime.store.getState()}
                queue={syncQueue}
                activeRunId={queueActiveRunId}
                novelId={projectId}
                threadKey={threadKey}
                postCommand={syncRuntime.postCommand}
                refresh={() =>
                  syncRuntime.refreshThread(undefined, { messageMode: "merge" })
                }
              />
            </div>
          )}
        </div>
      )}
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
