/**
 * assistant-conversation-timeline：对话框唯一时间线契约的纯类型/规范化/投影。
 *
 * 本模块不依赖 reducer/React/ChatAnywhere。服务端签发的 nodeId/orderKey 是
 * 稳定身份；只有明确标记为 legacy 的旧记录由本文件唯一做兼容归一，显示适配
 * 层不再按卡种猜归属。
 */


import type { AgentArtifact, AgentMessage } from "./protocol";

type EffectAnchorSource = {
  runId: string | null;
  receiptMessageId: string | null;
  anchorMessageId?: string | null;
  toolCallId: string | null;
  createdAt: string | null;
};

export type ProcessItemKind = "thinking" | "tool" | "text";

/** durable payload.process 与 live tool/thinking overlay 共用的过程项。 */
export interface ProcessItem {
  /** 服务端签发、live 与最终 durable 同值。 */
  nodeId: string;
  /** 服务端顺序；同一节点在 live/durable 不变。 */
  orderKey: string;
  kind: ProcessItemKind;
  text?: string;
  tool?: string;
  stepId?: string;
  toolCallId?: string | null;
  label?: string;
  note?: string;
  args?: string;
  ok?: boolean;
  interrupted?: boolean;
  running?: boolean;
  apiCalls?: unknown[];
  /** 兼容旧数据：区分旧归一节点（只在 legacy normalizer 内部使用）。 */
  legacy?: boolean;
}

export interface ProcessNormalizeContext {
  source: "durable" | "live";
  scopeId: string;
}

export interface ProcessLiveState {
  live?: boolean;
  streaming?: boolean;
}

export interface TimelineAnchor {
  runId: string | null;
  messageId: string | null;
  stepId: string | null;
  toolCallId: string | null;
  sessionSeq: number | null;
  orderKey: string;
}

export interface ProcessTimelineNode {
  id: string;
  kind: "process-thinking" | "process-tool" | "process-text";
  anchor: TimelineAnchor;
  data: ProcessItem;
}

/** 卡片 data 形状（chatAdapter 复用并 re-export，避免两份定义）。 */
export interface ChatTraceThinkingCardData {
  text: string;
  live?: boolean;
}

export interface ChatTraceToolCardData {
  tool: string;
  label?: string;
  note?: string;
  args?: string;
  ok?: boolean;
  running?: boolean;
  interrupted?: boolean;
  apiCalls?: unknown;
}

export interface ChatTraceTextCardData {
  text: string;
}

export interface ProcessCard {
  code: "trace_thinking" | "trace_tool" | "trace_text";
  id: string;
  data: ChatTraceThinkingCardData | ChatTraceToolCardData | ChatTraceTextCardData;
}

function asRecord(value: unknown): Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {};
}

function nonEmpty(value: unknown): string | undefined {
  return typeof value === "string" && value.trim() ? value : undefined;
}

function clip(value: string, limit: number): string {
  return value.length > limit ? value.slice(0, limit) : value;
}

function normalizeArgs(raw: unknown): string | undefined {
  if (typeof raw === "string") {
    return raw ? clip(raw, 600) : undefined;
  }
  if (raw && typeof raw === "object") {
    try {
      return clip(JSON.stringify(raw), 600);
    } catch {
      return undefined;
    }
  }
  return undefined;
}

/**
 * 把 raw process 数组归一成同一 ProcessItem 形状。
 *
 * - 新数据：nodeId/orderKey 必须由服务端给出；
 * - 旧数据：仅这里按 array index 生成确定性 legacy id/orderKey。生产路径
 *   不应再在 chatAdapter/Aui2Dock 里兜底缺失锚点。
 */
export function normalizeProcessItems(
  raw: unknown,
  context: ProcessNormalizeContext,
): ProcessItem[] {
  if (!Array.isArray(raw)) return [];
  const out: ProcessItem[] = [];
  raw.forEach((entry, index) => {
    const item = asRecord(entry);
    const kind = item.kind;
    if (kind !== "thinking" && kind !== "tool" && kind !== "text") return;
    const existingNodeId = nonEmpty(item.nodeId);
    const existingOrderKey = nonEmpty(item.orderKey);
    const legacy = !existingNodeId || !existingOrderKey;
    const nodeId =
      existingNodeId ??
      `legacy:${context.scopeId}:${String(index).padStart(4, "0")}`;
    const orderKey =
      existingOrderKey ?? `legacy:${String(index).padStart(8, "0")}`;
    const common = {
      nodeId,
      orderKey,
      kind,
      ...(legacy ? { legacy: true } : {}),
    } as Pick<ProcessItem, "nodeId" | "orderKey" | "kind" | "legacy">;
    if (kind === "thinking") {
      const text = typeof item.text === "string" ? item.text : "";
      if (!text.trim()) return;
      out.push({ ...common, kind: "thinking", text });
      return;
    }
    if (kind === "text") {
      const text = typeof item.text === "string" ? item.text : "";
      if (!text.trim()) return;
      out.push({ ...common, kind: "text", text });
      return;
    }
    const tool = nonEmpty(item.tool);
    if (!tool) return;
    const stepId = nonEmpty(item.stepId);
    const toolCallId = nonEmpty(item.tool_call_id) ?? nonEmpty(item.toolCallId) ?? null;
    const rawNote = item.resultNote ?? item.note;
    const note = typeof rawNote === "string" ? clip(rawNote, 2000) : undefined;
    const runningRaw = item.running === true;
    const interrupted =
      item.interrupted === true ||
      (context.source === "durable" && runningRaw);
    const apiCalls = Array.isArray(item.apiCalls)
      ? item.apiCalls
      : Array.isArray(item.api_calls)
        ? item.api_calls
        : undefined;
    out.push({
      ...common,
      kind: "tool",
      tool,
      ...(stepId ? { stepId } : {}),
      ...(toolCallId ? { toolCallId } : {}),
      ...(nonEmpty(item.label) ? { label: nonEmpty(item.label) } : {}),
      ...(note ? { note } : {}),
      ...(normalizeArgs(item.args) ? { args: normalizeArgs(item.args) } : {}),
      ...(typeof item.ok === "boolean" ? { ok: item.ok } : {}),
      ...(interrupted ? { interrupted: true } : {}),
      running: context.source === "live" ? runningRaw : false,
      ...(apiCalls && apiCalls.length ? { apiCalls } : {}),
    });
  });
  return out;
}

/** durable assistant.message / snapshot message 的 process 归一入口。 */
export function processItemsFromMessage(
  message: { id: string; role?: string; payload?: unknown },
): ProcessItem[] {
  if (message.role !== "assistant") return [];
  const payload = asRecord(message.payload);
  return normalizeProcessItems(payload.process, {
    source: "durable",
    scopeId: String(message.id),
  });
}

/** durable message -> 稳定过程节点（同一 nodeId 只出现一次）。 */
export function processTimelineNodesFromMessage(
  message: { id: string; role?: string; run_id?: string | null; seq?: number; payload?: unknown },
): ProcessTimelineNode[] {
  const items = processItemsFromMessage(message);
  const seen = new Set<string>();
  const nodes: ProcessTimelineNode[] = [];
  for (const item of items) {
    if (seen.has(item.nodeId)) continue;
    seen.add(item.nodeId);
    nodes.push(processNodeForItem(item, {
      runId: message.run_id ?? null,
      messageId: message.id,
      sessionSeq: message.seq ?? null,
    }));
  }
  return nodes;
}

export function processNodeForItem(
  item: ProcessItem,
  anchor: {
    runId: string | null;
    messageId: string | null;
    sessionSeq?: number | null;
  },
): ProcessTimelineNode {
  return {
    id: item.nodeId,
    kind:
      item.kind === "thinking"
        ? "process-thinking"
        : item.kind === "text"
          ? "process-text"
          : "process-tool",
    anchor: {
      runId: anchor.runId,
      messageId: anchor.messageId,
      stepId: item.stepId ?? null,
      toolCallId: item.toolCallId ?? null,
      sessionSeq: anchor.sessionSeq ?? null,
      orderKey: item.orderKey,
    },
    data: item,
  };
}

/** 唯一的 process card 构造器：live 与 durable 共用同一 nodeId/卡片形状。 */
export function buildProcessCards(
  nodes: readonly ProcessTimelineNode[],
  live: ProcessLiveState = {},
): ProcessCard[] {
  const cards: ProcessCard[] = [];
  for (const node of nodes) {
    const item = node.data;
    const cardId = `process:${node.id}`;
    if (item.kind === "text") {
      if (!item.text?.trim()) continue;
      cards.push({
        code: "trace_text",
        id: cardId,
        data: { text: item.text } satisfies ChatTraceTextCardData,
      });
      continue;
    }
    if (item.kind === "thinking") {
      if (!item.text?.trim()) continue;
      cards.push({
        code: "trace_thinking",
        id: cardId,
        data: {
          text: item.text,
          live: live.streaming === true && item.running === true,
        } satisfies ChatTraceThinkingCardData,
      });
      continue;
    }
    if (!item.tool) continue;
    cards.push({
      code: "trace_tool",
      id: cardId,
      data: {
        tool: item.tool,
        ...(item.label ? { label: item.label } : {}),
        ...(item.note ? { note: item.note } : {}),
        ...(item.args ? { args: item.args } : {}),
        ...(item.ok !== undefined ? { ok: item.ok } : {}),
        ...(item.interrupted ? { interrupted: true } : {}),
        ...(item.apiCalls ? { apiCalls: item.apiCalls } : {}),
        running: live.streaming === true && item.running === true,
      } satisfies ChatTraceToolCardData,
    });
  }
  return cards;
}

/** 单一过程节点集合去重：同 nodeId 只保留一个，按 orderKey 稳定排序。 */
export function sortProcessItems(items: readonly ProcessItem[]): ProcessItem[] {
  return [...items].sort(
    (a, b) =>
      a.orderKey.localeCompare(b.orderKey) ||
      a.nodeId.localeCompare(b.nodeId),
  );
}

/** 只有真正进入 live 过程的 tool 节点才应触发“工具步后补问题面板”的同步。 */
export function liveToolSignature(items: readonly ProcessItem[] | null | undefined): string {
  return (items ?? [])
    .filter((item) => item.kind === "tool")
    .map(
      (item) =>
        `${item.nodeId}:${item.kind}:${item.tool ?? ""}:${item.running ? 1 : 0}`,
    )
    .join("|");
}


// ── 卡片锚点单一解析：新数据只认服务端字段；旧数据仅在下方 legacy helpers ──

function loadedMessageId(messages: readonly AgentMessage[], id: string | null | undefined): string | null {
  return id && messages.some((message) => message.id === id) ? id : null;
}

/** 旧 runtime 缺 message_id 的 artifact/effect：按同 run 产出前最近的 assistant 消息归位。 */
export function legacyMessageForRunMoment(
  messages: readonly AgentMessage[],
  runId: string | null | undefined,
  createdAt: string | null | undefined,
): string | null {
  if (!runId) return null;
  const ts = createdAt ?? "";
  let best: AgentMessage | undefined;
  for (const message of messages) {
    if (message.role !== "assistant" || message.run_id !== runId) continue;
    const messageTs = message.created_at ?? message.updated_at ?? "";
    if (ts && messageTs && messageTs > ts) continue;
    if (
      !best ||
      messageTs > (best.created_at ?? best.updated_at ?? "") ||
      (messageTs === (best.created_at ?? best.updated_at ?? "") &&
        message.seq > best.seq)
    ) {
      best = message;
    }
  }
  return best?.id ?? null;
}

/** 旧 runtime 缺回执的 write effect：按 tool_call_id 找意图消息。 */
export function legacyMessageForToolCall(
  messages: readonly AgentMessage[],
  toolCallId: string,
): string | null {
  for (const message of messages) {
    if (message.kind !== "tool_call") continue;
    const raw = asRecord(message.payload).tool_calls;
    if (
      Array.isArray(raw) &&
      raw.some(
        (call) =>
          typeof call === "object" &&
          call !== null &&
          String((call as Record<string, unknown>).id ?? "") === toolCallId,
      )
    ) {
      return message.id;
    }
  }
  return null;
}

/** artifact 卡归属：显式 message_id 优先；缺失才走 legacy normalizer。 */
export function artifactAnchorMessageId(
  artifact: AgentArtifact,
  messages: readonly AgentMessage[],
): string | null {
  const explicit = artifact.timeline_anchor?.message_id ?? artifact.message_id;
  if (explicit) return loadedMessageId(messages, explicit);
  return legacyMessageForRunMoment(messages, artifact.run_id, artifact.created_at);
}

/** effect 卡归属：服务端 timeline_anchor/receipt 优先；legacy 猜测只在这里。 */
export function effectAnchorMessageId(
  effect: EffectAnchorSource,
  messages: readonly AgentMessage[],
  artifacts: readonly AgentArtifact[],
): string | null {
  if (effect.anchorMessageId) {
    return loadedMessageId(messages, effect.anchorMessageId);
  }
  if (effect.receiptMessageId) {
    return loadedMessageId(messages, effect.receiptMessageId);
  }
  if (effect.toolCallId) {
    if (effect.toolCallId.startsWith("adopt:")) {
      const artifact = artifacts.find(
        (item) => item.id === effect.toolCallId!.slice("adopt:".length),
      );
      if (artifact) return artifactAnchorMessageId(artifact, messages);
    } else {
      return legacyMessageForToolCall(messages, effect.toolCallId);
    }
  }
  return legacyMessageForRunMoment(messages, effect.runId, effect.createdAt);
}
