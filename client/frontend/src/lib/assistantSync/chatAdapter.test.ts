/**
 * c-agent-client-sync 3.1：ChatAnywhere 消息渲染适配层契约测试。
 *
 * 覆盖：state→稳定消息视图、服务端 messageId 稳定、transient→durable 替换不重复、
 * 仅 session 切换重置、snapshot 载入、只读历史、未完成终态、计划卡只读/重新发起、
 * 本地 echo 临时身份、只读 diff/增量 sink。
 */

import { describe, expect, it, vi } from "vitest";
import type { ChatAnywhereRef, TMessage } from "@agentscope-ai/chat";
import type {
  AgentMessage,
  SessionEventEnvelope,
  ThreadSnapshotResponse,
  TransientFrame,
} from "./protocol";
import {
  createEmptySyncState,
  createSyncStateFromThreadSnapshot,
  syncReducer,
  type AssistantSyncState,
} from "./reducer";
import {
  applyChatMessageDiff,
  approvalStatusLabel,
  buildChatSessionView,
  chatSessionRemountKey,
  createChatSessionViewSelector,
  diffChatMessages,
  diffChatSessionViews,
  incompleteLabelForStatus,
  interactionStatusLabel,
  localEchoMessageId,
  mergeStreamAndDurable,
  type ChatMessage,
  type ChatPlanCardData,
  type ChatSessionView,
  type ChatMessageSink,
} from "./chatAdapter";
import { liveToolSignature } from "./conversationTimeline";
import fixtureJson from "./__fixtures__/assistant_sync_contract.json";

interface ContractFixture {
  thread_snapshot: ThreadSnapshotResponse;
  session_events: SessionEventEnvelope[];
}

const fixture = fixtureJson as unknown as ContractFixture;

function clone<T>(value: T): T {
  return JSON.parse(JSON.stringify(value)) as T;
}

function snapshotState(): AssistantSyncState {
  return createSyncStateFromThreadSnapshot(clone(fixture.thread_snapshot));
}

function applyEvent(
  state: AssistantSyncState,
  event: SessionEventEnvelope,
): AssistantSyncState {
  return syncReducer(state, { type: "session_event", event: clone(event) }).state;
}

function applyAllEvents(state: AssistantSyncState): AssistantSyncState {
  return fixture.session_events.reduce(applyEvent, state);
}

function allCards(view: ChatSessionView) {
  return view.messages.flatMap((message) =>
    (message.cards ?? []).map((card) => ({ message, card })),
  );
}

function findByCardCode(view: ChatSessionView, code: string) {
  return allCards(view).filter((entry) => entry.card.code === code);
}

/** 构造只带终态消息的 snapshot state，用来钉“半截内容 + 未完成标记”。 */
function stateWithMessages(messages: AgentMessage[]): AssistantSyncState {
  const response = clone(fixture.thread_snapshot);
  const snap = response.snapshot!;
  const lastSeq = messages.reduce((max, m) => Math.max(max, m.seq), 0);
  response.snapshot = {
    ...snap,
    read_only: false,
    messages,
    messages_page: {
      ...snap.messages_page,
      latest_seq: lastSeq,
      next_after_seq: lastSeq,
    },
    last_event_cursor: { session_id: "s-current", session_seq: lastSeq },
    artifacts: [],
    pending_approvals: [],
    approval_history: [],
    session_interactions: [],
    pending_interactions: [],
    plan: null,
    active_run: null,
    active_attempt: null,
  };
  return createSyncStateFromThreadSnapshot(response);
}

function assistantMessage(
  id: string,
  seq: number,
  content: string,
  status: string,
): AgentMessage {
  return {
    id,
    seq,
    role: "assistant",
    kind: "text",
    content,
    payload: {},
    status,
    run_id: "run-x",
    attempt_id: null,
    tool_call_id: null,
    created_at: "2026-12-15T09:10:00",
    updated_at: "2026-12-15T09:10:00",
  };
}

function transientFrame(
  type: string,
  seq: number,
  offset: number,
  text: string,
): TransientFrame {
  return {
    kind: "transient",
    type,
    phase: type === "assistant.thinking" ? "thinking" : "text",
    session_id: "s-current",
    run_id: "run-1",
    attempt_id: "att-1",
    message_id: null,
    seq,
    offset,
    payload: { text },
    durable: false,
    cursor: null,
    created_at: "2026-12-15T09:00:01",
    user_id: "u1",
    novel_id: "n1",
    thread_key: "tab",
  };
}

describe("state → ChatAnywhere 稳定消息视图（snapshot 载入）", () => {
  it("从 fixture snapshot 载入 durable 消息、transient attempt 与四类卡片", () => {
    const view = buildChatSessionView(snapshotState(), "s-current", {
      projectId: "p1",
    });

    expect(view.hasSession).toBe(true);
    expect(view.readOnly).toBe(false);
    expect(view.run?.id).toBe("run-1");
    expect(view.streaming).toBe(true);

    // durable 用户消息原样使用服务端 messageId。
    const user = view.messages.find((m) => m.id === "m-u1")!;
    expect(user.role).toBe("user");
    expect(user.content).toBe("先把这一章的设定核对一下。");
    expect(user.meta.source).toBe("durable");
    expect(user.meta.seq).toBe(1);

    // snapshot.active_attempt（无 message_id）是明确的临时身份 + durable 前缀。
    const transient = view.messages.filter((m) => m.meta.source === "transient");
    expect(transient).toHaveLength(1);
    expect(transient[0].id).toBe("transient:s-current:run-1:att-1");
    expect(transient[0].content).toBe("先检查");
    expect(transient[0].msgStatus).toBe("generating");
    expect(transient[0].meta.streaming).toBe(true);
    expect(transient[0].meta.terminalStatus).toBeNull();

    const cards = allCards(view);
    expect(cards.filter((c) => c.card.code === "gate")).toHaveLength(2);
    expect(cards.filter((c) => c.card.code === "interaction")).toHaveLength(6);
    expect(cards.filter((c) => c.card.code === "artifact")).toHaveLength(1);
    expect(cards.filter((c) => c.card.code === "plan")).toHaveLength(1);

    // 没有 binding message 的卡用 adapter: 前缀的确定性临时 message id。
    const gates = findByCardCode(view, "gate");
    const oldGate = gates.find((entry) => (entry.card.data as { approvalId: string }).approvalId === "ap-old")!;
    const newGate = gates.find((entry) => (entry.card.data as { approvalId: string }).approvalId === "ap-new")!;
    const oldData = oldGate.card.data as {
      status: string;
      statusLabel: string;
      actionable: boolean;
      resolved?: string;
      expired?: boolean;
    };
    const newData = newGate.card.data as {
      status: string;
      statusLabel: string;
      actionable: boolean;
      messageId: string;
    };
    expect(oldGate.message.id.startsWith("adapter:approval:")).toBe(true);
    expect(oldData.status).toBe("superseded");
    expect(oldData.statusLabel).toBe("已失效 · 需重新确认");
    expect(oldData.actionable).toBe(false);
    expect(newData.status).toBe("pending");
    expect(newData.actionable).toBe(true);
    expect(newData.messageId).toBe("m-a0");

    // 六态交互文案（approved 按 kind 区分）。
    const byInteraction = new Map(
      findByCardCode(view, "interaction").map((entry) => [
        (entry.card.data as { interactionId: string }).interactionId,
        entry.card.data as { statusLabel: string; actionable: boolean },
      ]),
    );
    expect(byInteraction.get("it-pending")?.statusLabel).toBe("待确认");
    expect(byInteraction.get("it-pending")?.actionable).toBe(true);
    expect(byInteraction.get("it-approved")?.statusLabel).toBe("已记住 · 用于正文");
    expect(byInteraction.get("it-denied")?.statusLabel).toBe("未记住");
    expect(byInteraction.get("it-expired")?.statusLabel).toBe("已失效 · 依据已变化");
    expect(byInteraction.get("it-superseded")?.statusLabel).toBe("已由新的确认卡替代");
    expect(byInteraction.get("it-withdrawn")?.statusLabel).toBe("已撤下，未保存");

    // 产物卡 status / stale 只来自服务端 artifact 字段（不客户端推断）。
    const artifactData = findByCardCode(view, "artifact")[0].card.data as {
      artifactId: string;
      status: string;
      adopted: boolean;
      stale: boolean;
    };
    expect(artifactData.artifactId).toBe("art-draft");
    expect(artifactData.status).toBe("draft");
    expect(artifactData.adopted).toBe(false);
    expect(artifactData.stale).toBe(false);

    // 计划卡来自 plan_snapshot artifact；运行中可更新，未完成 1 件。
    expect(view.plan?.incomplete).toBe(1);
    expect(view.plan?.readOnly).toBe(false);
    expect(view.plan?.canRestart).toBe(false);
    expect(view.plan?.plan.items.map((it) => it.status)).toEqual(["done", "active"]);
  });

  it("空 state 返回空 view；未知 session 不会伪造成有 session", () => {
    const empty = buildChatSessionView(createEmptySyncState(), "missing");
    expect(empty.hasSession).toBe(false);
    expect(empty.messages).toEqual([]);
    expect(empty.readOnly).toBe(true);
    expect(empty.plan).toBeNull();
    expect(empty.remountKey).toBe(chatSessionRemountKey("missing"));
  });

  it("消息结构兼容 ChatAnywhere TMessage / ChatAnywhereRef sink 类型", () => {
    const view = buildChatSessionView(snapshotState(), "s-current", {
      projectId: "p1",
    });
    const messages: TMessage[] = view.messages;
    expect(messages.length).toBeGreaterThan(0);
    for (const message of messages) {
      expect(["user", "assistant", "system"]).toContain(message.role);
    }
    const ref = {} as ChatAnywhereRef;
    const sink: ChatMessageSink = ref;
    expect(sink).toBe(ref);

    // 旧 GateCard 的兼容数据字段也仍在。
    const gate = findByCardCode(view, "gate")[0].card.data as {
      gateId: string;
      preview: unknown;
      humanOnly: boolean;
      projectId: string;
    };
    expect(gate.gateId).toBeTruthy();
    expect(gate.preview).toBeTruthy();
    expect(typeof gate.humanOnly).toBe("boolean");
    expect(gate.projectId).toBe("p1");
  });
});

describe("durable payload 的过程/工具卡（旧卡面形状）", () => {
  it("assistant payload.process → 思考/工具过程卡；assistant tool_call 正文保留，tool_result 进工具卡", () => {
    const processMessage: AgentMessage = {
      ...assistantMessage("m-proc", 1, "先读一下页面。", "done"),
      payload: {
        process: [
          { kind: "thinking", text: "想清楚再动手" },
          {
            kind: "tool",
            tool: "read_page_fields",
            stepId: "step-1",
            label: "读取页面字段",
            note: "读到了",
            args: "{}",
            ok: true,
          },
        ],
      },
    };
    const toolCall: AgentMessage = {
      ...assistantMessage("m-tool-call", 2, "现在去读。", "done"),
      kind: "tool_call",
      tool_call_id: "call-1",
      payload: {
        tool_calls: [
          {
            id: "call-1",
            type: "function",
            function: { name: "read_page_fields", arguments: "{}" },
          },
        ],
      },
    };
    const toolResult: AgentMessage = {
      ...assistantMessage("m-tool-result", 3, "字段已读", "done"),
      role: "tool",
      kind: "tool_result",
      tool_call_id: "call-1",
      payload: { tool: "read_page_fields", args: { x: 1 }, ok: true },
    };
    const view = buildChatSessionView(
      stateWithMessages([processMessage, toolCall, toolResult]),
      "s-current",
      { projectId: "p1" },
    );
    const procCards = view.messages.find((m) => m.id === "m-proc")?.cards ?? [];
    expect(procCards.map((c) => c.code)).toEqual(["trace_thinking", "trace_tool"]);
    expect((procCards[0].data as { text: string }).text).toBe("想清楚再动手");

    const call = view.messages.find((m) => m.id === "m-tool-call")!;
    expect(call.content).toBe("现在去读。");
    const callCard = call.cards?.find((c) => c.code === "trace_tool");
    expect((callCard?.data as { tool: string }).tool).toBe("read_page_fields");

    const result = view.messages.find((m) => m.id === "m-tool-result")!;
    expect(result.content).toBe("");
    expect(result.role).toBe("assistant");
    const resultCard = result.cards?.find((c) => c.code === "trace_tool");
    expect((resultCard?.data as { tool: string; note: string; ok: boolean })).toMatchObject({
      tool: "read_page_fields",
      note: "字段已读",
      ok: true,
    });
  });

  it("多轮工具 run 的旁白按 process 时序插回：思考→旁白→工具→最终回答，不再把旁白全堆在前面", () => {
    const toolCall: AgentMessage = {
      ...assistantMessage("m-tool-call", 1, "先看这页的设定。", "done"),
      kind: "tool_call",
      attempt_id: "att-1",
      payload: {
        tool_calls: [
          {
            id: "step-1",
            type: "function",
            function: { name: "read_settings", arguments: "{}" },
          },
        ],
      },
    };
    const finalMessage: AgentMessage = {
      ...assistantMessage("m-final", 2, "先看这页的设定。\n最终回答。", "done"),
      payload: {
        process: [
          { kind: "thinking", nodeId: "n-0", orderKey: "000000", text: "先读设定" },
          {
            kind: "tool",
            nodeId: "n-1",
            orderKey: "000001",
            stepId: "step-1",
            tool: "read_settings",
            running: false,
            note: "读到了",
            ok: true,
          },
        ],
      },
    };
    const view = buildChatSessionView(
      stateWithMessages([toolCall, finalMessage]),
      "s-current",
      { projectId: "p1" },
    );
    const final = view.messages.find((m) => m.id === "m-final")!;
    expect((final.cards ?? []).map((card) => card.code)).toEqual([
      "trace_thinking",
      "trace_tool",
    ].flatMap((code, i) => (i === 1 ? ["trace_text", code] : [code])));
    const textCard = (final.cards ?? []).find((card) => card.code === "trace_text")!;
    expect((textCard.data as { text: string }).text).toBe("先看这页的设定。");
    expect(final.content).toBe("最终回答。");
    // 中间旁白已并入最终时间线，不能再单独冒出一个旁白气泡排在过程卡前面。
    expect(view.messages.some((m) => m.id === "m-tool-call")).toBe(false);
  });

  it("新服务端 payload.process 自带 text 节点时直接按时序出卡，不再叠加旧投影", () => {
    const toolCall: AgentMessage = {
      ...assistantMessage("m-tool-call-2", 1, "先看这页的设定。", "done"),
      kind: "tool_call",
      attempt_id: "att-2",
      payload: {
        tool_calls: [
          {
            id: "step-2",
            type: "function",
            function: { name: "read_settings", arguments: "{}" },
          },
        ],
      },
    };
    const finalMessage: AgentMessage = {
      ...assistantMessage("m-final-2", 2, "先看这页的设定。\n最终回答。", "done"),
      payload: {
        process: [
          { kind: "thinking", nodeId: "n-20", orderKey: "000000", text: "先读设定" },
          { kind: "text", nodeId: "n-21", orderKey: "000001", text: "先看这页的设定。" },
          {
            kind: "tool",
            nodeId: "n-22",
            orderKey: "000002",
            stepId: "step-2",
            tool: "read_settings",
            running: false,
            note: "读到了",
            ok: true,
          },
        ],
      },
    };
    const view = buildChatSessionView(
      stateWithMessages([toolCall, finalMessage]),
      "s-current",
      { projectId: "p1" },
    );
    const final = view.messages.find((m) => m.id === "m-final-2")!;
    expect((final.cards ?? []).map((card) => card.code)).toEqual([
      "trace_thinking",
      "trace_text",
      "trace_tool",
    ]);
    expect(final.content).toBe("最终回答。");
    expect(view.messages.some((m) => m.id === "m-tool-call-2")).toBe(false);
  });
});

describe("messageId 稳定 / transient→durable 替换不重复", () => {
  it("同一 session 的文本增量只改 transient message；id 不变，内容合并而不双写", () => {
    let state = snapshotState();
    const selector = createChatSessionViewSelector();
    const v0 = selector.select(state, "s-current", { projectId: "p1" });
    const before = v0.messages.find((m) => m.meta.source === "transient")!;
    expect(before.content).toBe("先检查");
    expect(before.id).toBe("transient:s-current:run-1:att-1");

    state = applyEvent(state, fixture.session_events[0]); // assistant.text
    const v1 = selector.select(state, "s-current", { projectId: "p1" });
    const after = v1.messages.find((m) => m.meta.source === "transient")!;
    expect(after.id).toBe(before.id);
    expect(after.content).toBe("先检查设定，再动笔。");

    // 未受影响的用户消息 / 卡片消息对象复用（不是无关全量重建）。
    expect(v1.messages.find((m) => m.id === "m-u1")).toBe(
      v0.messages.find((m) => m.id === "m-u1"),
    );
    expect(v1.messages.find((m) => m.meta.kind === "plan")).toBe(
      v0.messages.find((m) => m.meta.kind === "plan"),
    );
    expect(v1.remountKey).toBe(v0.remountKey);

    const diff = diffChatSessionViews(v0, v1);
    expect(diff.reset).toBe(false);
    expect(diff.added).toEqual([]);
    expect(diff.removed).toEqual([]);
    expect(diff.orderChanged).toBe(false);
    expect(diff.updated.map((m) => m.id)).toEqual([before.id]);
  });

  it("attempt_settled 给出服务端 message_id 后采用该 id；assistant.message 到达时同 id 替换", () => {
    let state = snapshotState();
    state = applyEvent(state, fixture.session_events[0]);
    state = applyEvent(state, fixture.session_events[1]); // attempt_settled → m-a2

    const settledView = buildChatSessionView(state, "s-current");
    const settled = settledView.messages.find(
      (m) => m.meta.source === "transient",
    )!;
    expect(settled.id).toBe("m-a2");
    expect(settled.content).toBe("先检查设定，再动笔。");

    state = applyEvent(state, fixture.session_events[2]); // assistant.message m-a2
    const view = buildChatSessionView(state, "s-current");
    const assistant = view.messages.filter((m) => m.id === "m-a2");
    expect(assistant).toHaveLength(1);
    expect(assistant[0].meta.source).toBe("durable");
    expect(assistant[0].content).toBe("先检查设定，再动笔。");
    expect(assistant[0].msgStatus).toBe("finished");
    expect(assistant[0].meta.streaming).toBe(false);
    expect(view.messages.filter((m) => m.meta.source === "transient")).toHaveLength(0);
    // 正文只出现一次（不重复、不丢尾）。
    expect(assistant[0].content?.split("先检查设定，再动笔。")).toHaveLength(2);
    expect(
      view.messages.filter(
        (m) => m.role === "assistant" && (m.content ?? "").includes("先检查设定"),
      ),
    ).toHaveLength(1);

    state = applyEvent(state, fixture.session_events[3]); // run.terminal completed
    const ended = buildChatSessionView(state, "s-current");
    expect(ended.messages.filter((m) => m.id === "m-a2")).toHaveLength(1);
    expect(ended.messages.filter((m) => m.meta.source === "transient")).toHaveLength(0);
    expect(ended.messages.find((m) => m.id === "m-a2")?.meta.terminalStatus).toBe("completed");
    expect(ended.terminal?.status).toBe("completed");
    expect(ended.terminal?.label).toBe("已完成");
    expect(ended.streaming).toBe(false);
  });

  it("transient overlay（offset 乱序）只在 transient message 上合并，不污染 durable 历史", () => {
    let state = snapshotState();
    state = syncReducer(state, {
      type: "transient",
      frame: transientFrame("assistant.text_delta", 2, 5, "，再"),
    }).state;
    state = syncReducer(state, {
      type: "transient",
      frame: transientFrame("assistant.text_delta", 1, 3, "设定"),
    }).state;
    const view = buildChatSessionView(state, "s-current");
    const transient = view.messages.find((m) => m.meta.source === "transient")!;
    expect(transient.content).toBe("先检查设定，再");
    // durable 历史只有 snapshot 里的一条用户消息。
    expect(view.messages.filter((m) => m.meta.source === "durable")).toHaveLength(1);
    expect(view.messages.find((m) => m.id === "m-u1")?.content).toBe(
      "先把这一章的设定核对一下。",
    );
  });

  it("mergeStreamAndDurable 只补重叠前缀、不重复整段", () => {
    expect(mergeStreamAndDurable("abc", "abc")).toBe("abc");
    expect(mergeStreamAndDurable("abc", "abcde")).toBe("abcde");
    expect(mergeStreamAndDurable("abc", "de")).toBe("abcde");
    expect(mergeStreamAndDurable("abcdef", "cdefgh")).toBe("abcdefgh");
    expect(mergeStreamAndDurable("", "x")).toBe("x");
  });
});

describe("仅在 sessionId 切换时重置/重挂", () => {
  it("无关 state（其他 session/scope/receipt）更新返回同一个 view 引用", () => {
    const selector = createChatSessionViewSelector();
    const state = snapshotState();
    const view = selector.select(state, "s-current", { projectId: "p1" });
    const again = selector.select(state, "s-current", { projectId: "p1" });
    expect(again).toBe(view);

    const unrelatedUser = {
      ...state,
      users: {
        ...state.users,
        stranger: {
          ...state.users["u1"],
          id: "stranger",
        },
      },
    };
    expect(selector.select(unrelatedUser, "s-current", { projectId: "p1" })).toBe(view);

    const unrelatedTransient = {
      ...state,
      transient: {
        ...state.transient,
        "s-other": {
          "run-x:att-x": {
            runId: "run-x",
            attemptId: "att-x",
            messageId: null,
            textSegments: {},
            thinkingSegments: {},
            lastSeq: 0,
            lastType: null,
            updatedAt: "2026-12-15T09:00:01",
          },
        },
      },
    };
    expect(
      selector.select(unrelatedTransient, "s-current", { projectId: "p1" }),
    ).toBe(view);

    const unrelatedApproval = {
      ...state,
      approvals: {
        ...state.approvals,
        "ap-other": {
          ...state.approvals["ap-new"],
          id: "ap-other",
          session_id: "s-other",
        },
      },
    };
    expect(
      selector.select(unrelatedApproval, "s-current", { projectId: "p1" }),
    ).toBe(view);
  });

  it("sessionId 变化才换 remountKey 并 reset；同 session 的 snapshot/event 更新不 reset", () => {
    const state = snapshotState();
    const view = buildChatSessionView(state, "s-current", { projectId: "p1" });
    const state2 = applyEvent(state, fixture.session_events[0]);
    const view2 = buildChatSessionView(state2, "s-current", { projectId: "p1" });
    expect(view2.remountKey).toBe(view.remountKey);
    expect(view2.sessionId).toBe(view.sessionId);

    const sameSessionDiff = diffChatSessionViews(view, view2);
    expect(sameSessionDiff.reset).toBe(false);
    expect(sameSessionDiff.sessionChanged).toBe(false);

    const archived = {
      ...state,
      sessions: {
        ...state.sessions,
        "s-archived-copy": {
          ...state.sessions["s-current"],
          id: "s-archived-copy",
          isCurrent: false,
          readOnly: true,
        },
      },
    };
    const other = buildChatSessionView(archived, "s-archived-copy", {
      projectId: "p1",
    });
    expect(other.remountKey).toBe(chatSessionRemountKey("s-archived-copy"));
    expect(other.remountKey).not.toBe(view.remountKey);
    const switchDiff = diffChatSessionViews(view, other);
    expect(switchDiff.sessionChanged).toBe(true);
    expect(switchDiff.reset).toBe(true);
    expect(switchDiff.removed.length).toBe(view.messages.length);
    expect(switchDiff.added.length).toBe(other.messages.length);
  });
});

describe("只读历史 / 未完成终态 / 计划只读与重新发起", () => {
  it("未完成正文按服务端终态加固定标记，不伪装完成", () => {
    const state = stateWithMessages([
      assistantMessage("m-cancel", 1, "写到一半被停止", "cancelled"),
      assistantMessage("m-fail", 2, "上游失败半截", "failed"),
      assistantMessage("m-interrupt", 3, "重启前已交付", "interrupted"),
      assistantMessage("m-budget", 4, "预算耗尽半截", "budget_exhausted"),
      assistantMessage("m-done", 5, "正常完成", "done"),
    ]);
    const view = buildChatSessionView(state, "s-current");
    const byId = new Map(view.messages.map((m) => [m.id, m]));

    expect(byId.get("m-cancel")?.content).toBe("写到一半被停止");
    expect(byId.get("m-cancel")?.meta.terminalStatus).toBe("cancelled");
    expect(byId.get("m-cancel")?.meta.incomplete).toBe(true);
    expect(byId.get("m-cancel")?.meta.incompleteLabel).toBe("未完成 · 已停止");
    expect(byId.get("m-cancel")?.msgStatus).toBe("interrupted");

    expect(byId.get("m-fail")?.meta.incompleteLabel).toBe("未完成 · 失败");
    expect(byId.get("m-fail")?.msgStatus).toBe("error");
    expect(byId.get("m-interrupt")?.meta.incompleteLabel).toBe("未完成 · 已中断");
    expect(byId.get("m-budget")?.meta.incompleteLabel).toBe("未完成 · 达到用量上限");
    expect(byId.get("m-budget")?.msgStatus).toBe("interrupted");

    expect(byId.get("m-done")?.content).toBe("正常完成");
    expect(byId.get("m-done")?.meta.terminalStatus).toBe("completed");
    expect(byId.get("m-done")?.meta.incomplete).toBe(false);
    expect(byId.get("m-done")?.meta.incompleteLabel).toBeNull();
    expect(byId.get("m-done")?.msgStatus).toBe("finished");

    expect(incompleteLabelForStatus("completed")).toBeNull();
    expect(incompleteLabelForStatus("cancelled")).toBe("未完成 · 已停止");
    expect(approvalStatusLabel("expired")).toBe("已过期 · 这一步没有执行");
    expect(approvalStatusLabel("cancelled")).toBe("已取消 · 这一步没有执行");
    expect(interactionStatusLabel("profile_proposal", "approved")).toBe(
      "已写入作家画像 · 仅用于助手起草",
    );
  });

  it("终态计划只读但仍保留未完成项；可输入当前会话才有重新发起预填 hook", () => {
    const state = applyAllEvents(snapshotState());
    const view = buildChatSessionView(state, "s-current", { projectId: "p1" });
    expect(view.plan).not.toBeNull();
    expect(view.plan?.readOnly).toBe(true);
    expect(view.plan?.canRestart).toBe(true);
    expect(view.plan?.incomplete).toBe(1);
    expect(view.plan?.plan.items.map((it) => it.status)).toEqual(["done", "pending"]);
    expect(view.plan?.restartPrefill).toContain("1 件没做");
    expect(view.plan?.restartPrefill).toContain("起草正文");

    const planMessage = view.messages.find((m) => m.meta.kind === "plan")!;
    expect(planMessage.meta.readOnly).toBe(true);
    const planCard = planMessage.cards?.[0] as {
      code: string;
      data: { readOnly: boolean; canRestart: boolean };
    };
    expect(planCard.code).toBe("plan");
    expect(planCard.data.readOnly).toBe(true);
    expect(planCard.data.canRestart).toBe(true);

    // 活跃 run 还在时计划不是终态只读，也不给重新发起。
    const live = buildChatSessionView(snapshotState(), "s-current", {
      projectId: "p1",
    });
    expect(live.plan?.readOnly).toBe(false);
    expect(live.plan?.canRestart).toBe(false);
  });

  it("只读历史：全部消息 history，卡片 actionable=false（不改服务端状态），计划不可重新发起", () => {
    const state = applyAllEvents(snapshotState());
    const archived: AssistantSyncState = {
      ...state,
      sessions: {
        ...state.sessions,
        "s-current": {
          ...state.sessions["s-current"],
          isCurrent: false,
          readOnly: true,
        },
      },
    };
    const view = buildChatSessionView(archived, "s-current", { projectId: "p1" });
    expect(view.readOnly).toBe(true);
    expect(view.isCurrent).toBe(false);
    expect(view.plan?.canRestart).toBe(false);
    expect(view.plan?.readOnly).toBe(true);
    expect(view.messages.every((m) => m.history === true)).toBe(true);

    const gate = findByCardCode(view, "gate").find(
      (entry) => (entry.card.data as { approvalId: string }).approvalId === "ap-new",
    )!;
    const data = gate.card.data as { status: string; actionable: boolean; readOnly: boolean };
    expect(data.status).toBe("pending"); // 不把只读历史 pending 猜成 expired
    expect(data.actionable).toBe(false);
    expect(data.readOnly).toBe(true);
  });

  it("cardsReadOnly 只冻结卡片动作，不改消息/历史的 readOnly；selector 缓存区分该选项", () => {
    const state = applyAllEvents(snapshotState());
    const view = buildChatSessionView(state, "s-current", {
      projectId: "p1",
      cardsReadOnly: true,
    });
    // 当前会话仍不是只读历史：durable 消息不带 history，meta.readOnly=false。
    expect(view.readOnly).toBe(false);
    expect(
      view.messages
        .filter((m) => m.meta.source === "durable")
        .some((m) => m.history === true),
    ).toBe(false);
    expect(
      view.messages
        .filter((m) => m.meta.source === "durable")
        .every((m) => m.meta.readOnly === false),
    ).toBe(true);
    const gate = findByCardCode(view, "gate").find(
      (entry) => (entry.card.data as { approvalId: string }).approvalId === "ap-new",
    )!;
    const data = gate.card.data as {
      status: string;
      actionable: boolean;
      readOnly: boolean;
    };
    expect(data.status).toBe("pending");
    expect(data.actionable).toBe(false);
    expect(data.readOnly).toBe(true);
    expect(view.plan?.readOnly).toBe(true);
    expect(view.plan?.canRestart).toBe(false);

    // 未传 cardsReadOnly 时仍是旧的 pending 可操作卡（旧路径不受影响）。
    const normal = buildChatSessionView(state, "s-current", { projectId: "p1" });
    const normalGate = findByCardCode(normal, "gate").find(
      (entry) => (entry.card.data as { approvalId: string }).approvalId === "ap-new",
    )!;
    expect(
      (normalGate.card.data as { actionable: boolean; readOnly: boolean }).actionable,
    ).toBe(true);

    const selector = createChatSessionViewSelector();
    const first = selector.select(state, "s-current", { projectId: "p1" });
    const frozen = selector.select(state, "s-current", {
      projectId: "p1",
      cardsReadOnly: true,
    });
    expect(frozen).not.toBe(first);
    const frozenGate = findByCardCode(frozen, "gate").find(
      (entry) => (entry.card.data as { approvalId: string }).approvalId === "ap-new",
    )!;
    // 缓存重放也不能把旧的可操作卡还回来（cardsReadOnly 必须进 inputs）。
    expect(
      (frozenGate.card.data as { actionable: boolean; readOnly: boolean }).actionable,
    ).toBe(false);
    expect(
      (frozenGate.card.data as { actionable: boolean; readOnly: boolean }).readOnly,
    ).toBe(true);
    const frozenAgain = selector.select(state, "s-current", {
      projectId: "p1",
      cardsReadOnly: true,
    });
    expect(frozenAgain).toBe(frozen);
  });
});

describe("本地 echo 临时身份 / 去重 / 不冒充服务端", () => {
  it("thread 队列项接受同一 requestId 后，selector 的视图退掉本地 echo（queue deps）", () => {
    const state = snapshotState();
    const thread = state.threads["n1:tab"];
    const item = thread.queue.items[0];
    const withQueue: AssistantSyncState = {
      ...state,
      threads: {
        ...state.threads,
        "n1:tab": {
          ...thread,
          queue: {
            ...thread.queue,
            items: [{ ...item, id: "inbox-new", request_id: "req-new" }],
          },
        },
      },
    };
    const echoes = [
      { requestId: "req-new", content: "刚提交，还没被接受", sessionId: "s-current" },
    ];
    const selector = createChatSessionViewSelector();
    const before = selector.select(state, "s-current", { localEchoes: echoes });
    expect(before.messages.some((m) => m.id === "local:req-new")).toBe(true);
    const accepted = selector.select(withQueue, "s-current", {
      localEchoes: echoes,
    });
    expect(accepted.messages.some((m) => m.id === "local:req-new")).toBe(false);

    // 反过来：从带队列项 → 队列项消失，echo 恢复。
    const selector2 = createChatSessionViewSelector();
    const acceptedView = selector2.select(withQueue, "s-current", {
      localEchoes: echoes,
    });
    expect(acceptedView.messages.some((m) => m.id === "local:req-new")).toBe(false);
    const afterRemoval = selector2.select(state, "s-current", {
      localEchoes: echoes,
    });
    expect(afterRemoval.messages.some((m) => m.id === "local:req-new")).toBe(true);
    expect(afterRemoval).not.toBe(acceptedView);
  });

  it("本地 echo 用 local: 前缀；队首请求或 durable request_id 命中后被服务端状态替换", () => {
    const state = snapshotState();
    const echoes = [
      { requestId: "req-local", content: "还没被接受的消息", sessionId: "s-current" },
      { requestId: "req-1", content: "队列里已有，不显示幽灵", sessionId: "s-current" },
      { requestId: "req-other", content: "别 session", sessionId: "s-other" },
      { requestId: "req-unscoped", content: "无 session 绑定" },
    ];
    const view = buildChatSessionView(state, "s-current", { localEchoes: echoes });
    const locals = view.messages.filter((m) => m.meta.source === "local");
    expect(locals.map((m) => m.id)).toEqual([
      localEchoMessageId("req-local"),
      localEchoMessageId("req-unscoped"),
    ]);
    expect(locals[0].content).toBe("还没被接受的消息");
    expect(locals[0].meta.requestId).toBe("req-local");
    expect(locals[0].meta.status).toBe("local_echo");
    expect(locals[0].id.startsWith("local:")).toBe(true);
    expect(locals[0].id).not.toBe("m-u1");
    expect(view.messages.some((m) => m.id === "local:req-1")).toBe(false);

    // durable 消息 payload.request_id = req-local ⇒ echo 被服务端消息替换。
    const durable: AgentMessage = {
      id: "m-server-echo",
      seq: 2,
      role: "user",
      kind: "text",
      content: "还没被接受的消息",
      payload: { request_id: "req-local" },
      status: "done",
      run_id: null,
      attempt_id: null,
      tool_call_id: null,
      created_at: "2026-12-15T09:00:05",
      updated_at: "2026-12-15T09:00:05",
    };
    const withMessage: AssistantSyncState = {
      ...state,
      sessions: {
        ...state.sessions,
        "s-current": {
          ...state.sessions["s-current"],
          messages: [...state.sessions["s-current"].messages, durable],
        },
      },
    };
    const replaced = buildChatSessionView(withMessage, "s-current", {
      localEchoes: echoes,
    });
    expect(replaced.messages.some((m) => m.id === "local:req-local")).toBe(false);
    expect(replaced.messages.some((m) => m.id === "m-server-echo")).toBe(true);
  });
});

describe("diff → ChatAnywhere sink（旧 props/行为不变）", () => {
  function fakeSink() {
    return {
      setMessages: vi.fn(),
      updateMessage: vi.fn(),
      removeMessage: vi.fn(),
      removeAllMessages: vi.fn(),
    } satisfies ChatMessageSink;
  }

  it("相同消息对象不重发，只 update 变化消息；新消息 append 用 updateMessage", () => {
    const state = snapshotState();
    const selector = createChatSessionViewSelector();
    const v0 = selector.select(state, "s-current");
    const v1 = selector.select(
      applyEvent(state, fixture.session_events[0]),
      "s-current",
    );
    const sink = fakeSink();
    applyChatMessageDiff(sink, diffChatMessages(null, v0.messages), v0.messages);
    expect(sink.setMessages).toHaveBeenCalledTimes(1);

    const diff = diffChatSessionViews(v0, v1);
    applyChatMessageDiff(sink, diff, v1.messages);
    expect(sink.setMessages).toHaveBeenCalledTimes(1); // 同 session 不整体 reset
    expect(sink.updateMessage).toHaveBeenCalledTimes(1);
    expect(sink.updateMessage.mock.calls[0][0].id).toBe(
      "transient:s-current:run-1:att-1",
    );
    expect(sink.removeMessage).not.toHaveBeenCalled();

    // setMessages 是整体 diff 的备选：没有 setMessages 时 removeAll + update。
    const minimal: ChatMessageSink = {
      updateMessage: vi.fn(),
      removeMessage: vi.fn(),
      removeAllMessages: vi.fn(),
    };
    applyChatMessageDiff(minimal, diffChatMessages(null, v0.messages), v0.messages);
    expect(minimal.removeAllMessages).toHaveBeenCalledTimes(1);
    expect(minimal.updateMessage).toHaveBeenCalledTimes(v0.messages.length);
  });

  it("session 切换的 diff 是 reset；消息对象身份不变时 diff 判为 unchanged", () => {
    const state = snapshotState();
    const v0 = buildChatSessionView(state, "s-current");
    const v0again = createChatSessionViewSelector().select(state, "s-current");
    const diff = diffChatMessages(v0again.messages, v0.messages);
    // 两次独立构建对象不同，所以更新；用 selector 复用后才是 unchanged。
    expect(diff.updated.length).toBe(v0.messages.length);

    const selector = createChatSessionViewSelector();
    const a = selector.select(state, "s-current");
    const b = selector.select(state, "s-current");
    const stable = diffChatMessages(a.messages, b.messages);
    expect(stable.updated).toEqual([]);
    expect(stable.added).toEqual([]);
    expect(stable.unchanged).toBe(a.messages.length);
    expect(a).toBe(b);

    const other = buildChatSessionView(state, "s-other");
    const switchDiff = diffChatSessionViews(a, other);
    expect(switchDiff.reset).toBe(true);
    expect(switchDiff.added).toEqual(other.messages);
  });
});

describe("3.10 未完成终态 notice 卡（只来自服务端终态，不猜断线）", () => {
  it("四种未完成终态各出固定未完成标记；completed 不出标记", () => {
    const state = stateWithMessages([
      assistantMessage("m-cancel", 1, "停止半截", "cancelled"),
      assistantMessage("m-fail", 2, "失败半截", "failed"),
      assistantMessage("m-interrupted", 3, "中断半截", "interrupted"),
      assistantMessage("m-budget", 4, "预算半截", "budget_exhausted"),
      assistantMessage("m-done", 5, "完整正文", "done"),
    ]);
    const view = buildChatSessionView(state, "s-current");
    const noticeFor = (id: string) =>
      view.messages
        .find((message) => message.id === id)
        ?.cards?.find((card) => card.code === "terminal_notice")?.data as
        | { status: string; label: string; approvalExpired: boolean }
        | undefined;

    expect(noticeFor("m-cancel")).toMatchObject({
      status: "cancelled",
      label: "未完成 · 已停止",
      approvalExpired: false,
    });
    expect(noticeFor("m-fail")).toMatchObject({
      status: "failed",
      label: "未完成 · 失败",
    });
    expect(noticeFor("m-interrupted")).toMatchObject({
      status: "interrupted",
      label: "未完成 · 已中断",
    });
    expect(noticeFor("m-budget")).toMatchObject({
      status: "budget_exhausted",
      label: "未完成 · 达到用量上限",
    });
    expect(noticeFor("m-done")).toBeUndefined();
    // 半截正文本身仍保留（不删、不截断）
    expect(view.messages.find((message) => message.id === "m-interrupted")?.content).toBe(
      "中断半截",
    );
  });

  it("运行中（没有服务端终态）不出未完成标记；断线也不制造标记", () => {
    const view = buildChatSessionView(snapshotState(), "s-current");
    expect(
      view.messages.some((message) =>
        (message.cards ?? []).some((card) => card.code === "terminal_notice"),
      ),
    ).toBe(false);
    const transient = view.messages.find(
      (message) => message.meta.source === "transient",
    );
    expect(transient?.meta.incomplete).toBe(false);
    expect(transient?.meta.terminalStatus).toBeNull();
  });

  it("同 run 有服务端 expired 授权时 notice 带授权过期说明标记", () => {
    const base = stateWithMessages([
      assistantMessage("m-interrupted", 1, "等授权时中断的半截", "interrupted"),
    ]);
    const approval = clone(fixture.thread_snapshot.snapshot!.pending_approvals[0]!);
    const expired = {
      ...approval,
      id: "ap-expired-for-run-x",
      status: "expired" as const,
      is_pending: false,
      run_id: "run-x",
      session_id: "s-current",
    };
    const withExpired: AssistantSyncState = {
      ...base,
      approvals: { ...base.approvals, [expired.id]: expired },
    };
    const view = buildChatSessionView(withExpired, "s-current");
    const notice = view.messages
      .find((message) => message.id === "m-interrupted")
      ?.cards?.find((card) => card.code === "terminal_notice")?.data as
      | { approvalExpired: boolean; label: string }
      | undefined;
    expect(notice?.approvalExpired).toBe(true);
    expect(notice?.label).toBe("未完成 · 已中断");
    expect(approvalStatusLabel(expired.status)).toBe("已过期 · 这一步没有执行");

    // completed 的消息不出未完成/过期说明卡（无服务端未完成终态）。
    const completed = stateWithMessages([
      assistantMessage("m-done", 1, "完整", "done"),
    ]);
    const doneView = buildChatSessionView(
      { ...completed, approvals: { ...completed.approvals, [expired.id]: expired } },
      "s-current",
    );
    expect(
      doneView.messages.some((message) =>
        (message.cards ?? []).some((card) => card.code === "terminal_notice"),
      ),
    ).toBe(false);
  });
});


describe("3.11 计划终态徽标 / 未完成计数 / 重新发起 / 旧计划快照", () => {
  function withLastTerminal(
    state: AssistantSyncState,
    status: "completed" | "cancelled" | "failed" | "interrupted" | "budget_exhausted",
  ): AssistantSyncState {
    const session = state.sessions["s-current"]!;
    return {
      ...state,
      sessions: {
        ...state.sessions,
        "s-current": {
          ...session,
          lastTerminal: session.lastTerminal
            ? { ...session.lastTerminal, status }
            : {
                runId: "run-1",
                status,
                statusReason: null,
                endedAt: null,
                inboxId: null,
                budget: null,
              },
        },
      },
    };
  }

  function planCard(view: ChatSessionView): ChatPlanCardData {
    return view.plan!;
  }

  it("终态徽标/说明按服务端真实终态；未完成 1 件且有 terminal 才可重新发起（含已完成但残留）", () => {
    const expected: Array<[string, string, string | null]> = [
      ["completed", "已完成", null],
      ["cancelled", "已停止", "你停止了这一轮，已生成的内容保留。未完成项没有执行。"],
      ["failed", "本轮失败", "这一轮没有完成。已生成的内容保留，可重新发起。"],
      ["interrupted", "已中断", "应用重新打开，这一轮没有完成。未完成项不会自动继续。"],
      ["budget_exhausted", "达到用量上限", null],
    ];
    for (const [status, badge, note] of expected) {
      const state = withLastTerminal(
        applyAllEvents(snapshotState()),
        status as "completed" | "cancelled" | "failed" | "interrupted" | "budget_exhausted",
      );
      const view = buildChatSessionView(state, "s-current", { projectId: "p1" });
      const p = planCard(view);
      expect(p.terminalStatus).toBe(status);
      expect(p.terminalBadge).toBe(badge);
      expect(p.terminalNote).toBe(note);
      expect(p.incomplete).toBe(1);
      expect(p.canRestart).toBe(true);
      expect(p.plan.items.map((item) => item.status)).toEqual(["done", "pending"]);
    }
  });

  it("live/进行中：无终态徽标且不给重新发起；终态前不做假进度", () => {
    const live = buildChatSessionView(snapshotState(), "s-current", { projectId: "p1" });
    expect(planCard(live).terminalStatus).toBeNull();
    expect(planCard(live).terminalBadge).toBeNull();
    expect(planCard(live).canRestart).toBe(false);
    expect(planCard(live).restartPrefill).toBeNull();
    expect(planCard(live).plan.items.map((item) => item.status)).toEqual([
      "done",
      "active",
    ]);
  });

  it("snapshot 重载没有 lastTerminal：从同 run 的 durable 终态 assistant.message 恢复徽标", () => {
    const statuses = [
      ["completed", "已完成", null],
      ["cancelled", "已停止", "你停止了这一轮，已生成的内容保留。未完成项没有执行。"],
      ["failed", "本轮失败", "这一轮没有完成。已生成的内容保留，可重新发起。"],
      ["interrupted", "已中断", "应用重新打开，这一轮没有完成。未完成项不会自动继续。"],
      ["budget_exhausted", "达到用量上限", null],
    ] as const;
    for (const [status, badge, note] of statuses) {
      const state = applyAllEvents(snapshotState());
      const session = state.sessions["s-current"]!;
      const recovered: AssistantSyncState = {
        ...state,
        sessions: {
          ...state.sessions,
          "s-current": {
            ...session,
            // 模拟重启后的 snapshot：live-only lastTerminal 为空
            lastTerminal: null,
            messages: session.messages.map((message) =>
              message.id === "m-a2" ? { ...message, status } : message,
            ),
          },
        },
      };
      const view = buildChatSessionView(recovered, "s-current", { projectId: "p1" });
      expect(planCard(view).terminalStatus).toBe(status);
      expect(planCard(view).terminalBadge).toBe(badge);
      expect(planCard(view).terminalNote).toBe(note);
      expect(planCard(view).canRestart).toBe(true);
    }
  });

  it("只读历史仍显示终态徽标但不给“重新发起”；无未完成项的计划也不给", () => {
    const terminal = applyAllEvents(snapshotState());
    const session = terminal.sessions["s-current"]!;
    const archived: AssistantSyncState = {
      ...terminal,
      sessions: {
        ...terminal.sessions,
        "s-current": {...session, isCurrent: false, readOnly: true},
      },
    };
    const archivedView = buildChatSessionView(archived, "s-current", { projectId: "p1" });
    expect(planCard(archivedView).terminalStatus).toBe("completed");
    expect(planCard(archivedView).terminalBadge).toBe("已完成");
    expect(planCard(archivedView).canRestart).toBe(false);
    expect(planCard(archivedView).restartPrefill).toBeNull();

    const allDone: AssistantSyncState = {
      ...terminal,
      sessions: {
        ...terminal.sessions,
        "s-current": {
          ...session,
          plan: {
            ...session.plan!,
            plan: {
              ...session.plan!.plan,
              items: session.plan!.plan.items!.map((item) => ({
                ...item,
                status: "done",
              })),
            },
          },
        },
      },
    };
    const allDoneView = buildChatSessionView(allDone, "s-current", { projectId: "p1" });
    expect(planCard(allDoneView).terminalStatus).toBe("completed");
    expect(planCard(allDoneView).incomplete).toBe(0);
    expect(planCard(allDoneView).canRestart).toBe(false);
    expect(planCard(allDoneView).restartPrefill).toBeNull();
  });

  it("重新发起预填含未完成项与固定检查语，且不含自动续跑指令", () => {
    const state = applyAllEvents(snapshotState());
    const p = planCard(buildChatSessionView(state, "s-current", { projectId: "p1" }));
    expect(p.restartPrefill).toContain("先检查当前进度，不要重复已完成内容");
    expect(p.restartPrefill).toContain("1 件没做");
    expect(p.restartPrefill).toContain("起草正文");
    expect(p.restartPrefill).not.toContain("从断点继续");
  });

  it("cardsReadOnly 冻结其它卡时 allowPlanRestart 只放开计划手动入口；selector 区分该选项", () => {
    const state = applyAllEvents(snapshotState());
    const frozen = buildChatSessionView(state, "s-current", {
      projectId: "p1",
      cardsReadOnly: true,
    });
    expect(frozen.plan?.canRestart).toBe(false);
    const allowed = buildChatSessionView(state, "s-current", {
      projectId: "p1",
      cardsReadOnly: true,
      allowPlanRestart: true,
    });
    expect(allowed.plan?.canRestart).toBe(true);
    // 其它卡继续冻结（不会误打旧 approve/adopt 端点）。
    const gate = findByCardCode(allowed, "gate").find(
      (entry) => (entry.card.data as { approvalId: string }).approvalId === "ap-new",
    )!;
    expect(
      (gate.card.data as { actionable: boolean; readOnly: boolean }).actionable,
    ).toBe(false);
    const selector = createChatSessionViewSelector();
    expect(selector.select(state, "s-current", { projectId: "p1", cardsReadOnly: true }).plan?.canRestart).toBe(false);
    expect(selector.select(state, "s-current", { projectId: "p1", cardsReadOnly: true, allowPlanRestart: true }).plan?.canRestart).toBe(true);
    expect(selector.select(state, "s-current", { projectId: "p1", cardsReadOnly: true, allowPlanRestart: true }).plan?.canRestart).toBe(true);
  });

  it("同 run 有 expired 授权：计划数据标 approvalExpired；说明由 UI 固定句补", () => {
    const base = applyAllEvents(snapshotState());
    const template = Object.values(base.approvals)[0]!;
    const expired = {
      ...template,
      id: "ap-expired-plan",
      status: "expired",
      is_pending: false,
      run_id: "run-1",
    } as typeof template;
    const state: AssistantSyncState = {
      ...base,
      approvals: {...base.approvals, [expired.id]: expired},
    };
    const p = planCard(buildChatSessionView(state, "s-current", { projectId: "p1" }));
    expect(p.approvalExpired).toBe(true);
    const planMessage = buildChatSessionView(state, "s-current", {
      projectId: "p1",
    }).messages.find((message) => message.meta.kind === "plan")!;
    const data = planMessage.cards?.[0]?.data as { approvalExpired?: boolean };
    expect(data.approvalExpired).toBe(true);
  });

  it("新 run 新计划：旧计划快照仍独立保留原终态，新计划不继承旧终态", () => {
    let state = applyAllEvents(snapshotState());
    const baseEvent = clone(fixture.session_events[fixture.session_events.length - 1]!);
    const newPlanEvent = {
      ...baseEvent,
      session_seq: 12,
      global_id: (baseEvent.global_id ?? 0) + 1,
      run_id: "run-2",
      type: "assistant.plan",
      payload: {
        plan: {
          id: "plan-2",
          items: [{ id: "n1", title: "新一轮的第一件事", status: "active" }],
        },
      },
      cursor: {session_id: "s-current", session_seq: 12},
    } as SessionEventEnvelope;
    state = applyEvent(state, newPlanEvent);
    const view = buildChatSessionView(state, "s-current", { projectId: "p1" });
    const plans = findByCardCode(view, "plan").map((entry) => entry.card.data as ChatPlanCardData);
    expect(plans).toHaveLength(2);
    const oldPlan = plans.find((p) => p.runId === "run-1")!;
    const newPlan = plans.find((p) => p.runId === "run-2")!;
    expect(oldPlan.terminalStatus).toBe("completed");
    expect(oldPlan.terminalBadge).toBe("已完成");
    expect(oldPlan.readOnly).toBe(true);
    expect(oldPlan.canRestart).toBe(true);
    expect(oldPlan.plan.id).toBe("plan-1");
    expect(newPlan.terminalStatus).toBeNull();
    expect(newPlan.terminalBadge).toBeNull();
    expect(newPlan.plan.id).toBe("plan-2");
    expect(newPlan.plan.items.map((item) => item.title)).toEqual(["新一轮的第一件事"]);
    expect(newPlan.canRestart).toBe(false);
  });
});


describe("3.5 交互卡文本投影与 actions 放行", () => {
  it("原始提案/终稿来自 payload（兼容旧 proposal）；有差异时 edited=true", () => {
    const state = snapshotState();
    state.interactions = {
      ...state.interactions,
      "it-pending": {
        ...state.interactions["it-pending"]!,
        payload: { original_text: "原文", final_text: "作者改后的终稿" },
      },
    };
    const view = buildChatSessionView(state, "s-current", { projectId: "p1" });
    const card = findByCardCode(view, "interaction").find(
      (entry) => (entry.card.data as { interactionId: string }).interactionId === "it-pending",
    )!;
    const data = card.card.data as {
      originalText: string;
      finalText: string;
      edited: boolean;
      actionable: boolean;
      status: string;
    };
    expect(data.originalText).toBe("原文");
    expect(data.finalText).toBe("作者改后的终稿");
    expect(data.edited).toBe(true);
    expect(data.status).toBe("pending");
    expect(data.actionable).toBe(true);

    const legacy = buildChatSessionView(snapshotState(), "s-current", { projectId: "p1" });
    const legacyPending = findByCardCode(legacy, "interaction").find(
      (entry) => (entry.card.data as { interactionId: string }).interactionId === "it-pending",
    )!;
    expect(legacyPending.card.data).toMatchObject({
      originalText: "每次写正文前先列大纲",
      finalText: "每次写正文前先列大纲",
      edited: false,
    });
  });

  it("allowInteractionActions 只放行 interaction；终态/只读历史仍 actionable=false；selector 区分选项", () => {
    const state = snapshotState();
    const frozen = buildChatSessionView(state, "s-current", {
      projectId: "p1",
      cardsReadOnly: true,
    });
    const frozenPending = findByCardCode(frozen, "interaction").find(
      (entry) => (entry.card.data as { interactionId: string }).interactionId === "it-pending",
    )!;
    expect((frozenPending.card.data as { actionable: boolean }).actionable).toBe(false);

    const allowed = buildChatSessionView(state, "s-current", {
      projectId: "p1",
      cardsReadOnly: true,
      allowInteractionActions: true,
    });
    const pending = findByCardCode(allowed, "interaction").find(
      (entry) => (entry.card.data as { interactionId: string }).interactionId === "it-pending",
    )!;
    expect((pending.card.data as { actionable: boolean }).actionable).toBe(true);
    const approved = findByCardCode(allowed, "interaction").find(
      (entry) => (entry.card.data as { interactionId: string }).interactionId === "it-approved",
    )!;
    expect((approved.card.data as { actionable: boolean }).actionable).toBe(false);
    // gate 仍被 cardsReadOnly 冻结，不能因为 allowInteractionActions 误开旧 approve 端点。
    const gate = findByCardCode(allowed, "gate").find(
      (entry) => (entry.card.data as { approvalId: string }).approvalId === "ap-new",
    )!;
    expect((gate.card.data as { actionable: boolean }).actionable).toBe(false);

    const archived = {
      ...state,
      sessions: {
        ...state.sessions,
        "s-current": {...state.sessions["s-current"]!, isCurrent: false, readOnly: true},
      },
    };
    const archivedView = buildChatSessionView(archived, "s-current", {
      projectId: "p1",
      allowInteractionActions: true,
    });
    const archivedPending = findByCardCode(archivedView, "interaction").find(
      (entry) => (entry.card.data as { interactionId: string }).interactionId === "it-pending",
    )!;
    expect((archivedPending.card.data as { actionable: boolean; readOnly: boolean })).toMatchObject({
      actionable: false,
      readOnly: true,
    });

    const selector = createChatSessionViewSelector();
    const a = selector.select(state, "s-current", { projectId: "p1", cardsReadOnly: true });
    const b = selector.select(state, "s-current", {
      projectId: "p1",
      cardsReadOnly: true,
      allowInteractionActions: true,
    });
    expect(findByCardCode(a, "interaction").find(
      (entry) => (entry.card.data as { interactionId: string }).interactionId === "it-pending",
    )!.card.data).toMatchObject({ actionable: false });
    expect(findByCardCode(b, "interaction").find(
      (entry) => (entry.card.data as { interactionId: string }).interactionId === "it-pending",
    )!.card.data).toMatchObject({ actionable: true });
  });
});

describe("3.4 授权卡服务端驱动选项", () => {
  it("cardsReadOnly 默认仍冻结授权；allowApprovalActions 只放行 pending，superseded 永远不可操作", () => {
    const state = snapshotState();
    const frozen = buildChatSessionView(state, "s-current", {
      projectId: "p1",
      cardsReadOnly: true,
    });
    const frozenGates = findByCardCode(frozen, "gate").map((entry) => entry.card.data as {
      approvalId: string;
      actionable: boolean;
    });
    expect(frozenGates.find((item) => item.approvalId === "ap-new")?.actionable).toBe(false);

    const allowed = buildChatSessionView(state, "s-current", {
      projectId: "p1",
      cardsReadOnly: true,
      allowApprovalActions: true,
    });
    const gates = findByCardCode(allowed, "gate").map((entry) => entry.card.data as {
      approvalId: string;
      status: string;
      statusLabel: string;
      actionable: boolean;
      readOnly: boolean;
      argsHash: string | null;
      toolPolicyHash: string | null;
      previewHash: string | null;
      targetVersions: unknown;
      supersedesApprovalId: string | null;
      supersededByApprovalId: string | null;
    });
    const oldCard = gates.find((item) => item.approvalId === "ap-old")!;
    const newCard = gates.find((item) => item.approvalId === "ap-new")!;
    expect(newCard.status).toBe("pending");
    expect(newCard.actionable).toBe(true);
    expect(newCard.readOnly).toBe(false);
    expect(newCard.argsHash).toBe("hash-new");
    expect(newCard.previewHash).toBe("ph-new");
    expect(newCard.toolPolicyHash).toBe("tph-1");
    expect(newCard.targetVersions).toEqual({ "chapter:1": 2 });
    expect(newCard.supersedesApprovalId).toBe("ap-old");
    expect(oldCard.status).toBe("superseded");
    expect(oldCard.statusLabel).toBe("已失效 · 需重新确认");
    expect(oldCard.actionable).toBe(false);
    expect(oldCard.readOnly).toBe(true);
    expect(oldCard.supersededByApprovalId).toBe("ap-new");

    // artifacts still frozen under 3.4 (adopt_artifact is deferred; UI must not
    // imply a successful adoption or call old endpoints).
    const artifact = findByCardCode(allowed, "artifact")[0]!.card.data as {
      readOnly: boolean;
      status: string;
      adopted: boolean;
      stale: boolean;
    };
    expect(artifact.readOnly).toBe(true);
    expect(artifact.status).toBe("draft");
    expect(artifact.adopted).toBe(false);
    expect(artifact.stale).toBe(false);
  });

  it("旧 trace_snapshot 只留档，不把过程 JSON 当产物卡渲染给作家", () => {
    const state = snapshotState();
    const base = state.sessions["s-current"]!.artifacts[0]!;
    const tracePayload = {
      kind: "process",
      role: "assistant",
      content: "给作家的回答",
      process: [{ kind: "thinking", text: "后台过程不应原样展示" }],
      payload: {},
    };
    const traces = [
      {
        ...base,
        id: "art-trace-standalone",
        kind: "trace_snapshot",
        payload: tracePayload,
        status: "read_only",
        message_id: null,
        adopted_at: null,
        target_key: null,
        target_version: null,
      },
      {
        ...base,
        id: "art-trace-message",
        kind: "trace_snapshot",
        payload: tracePayload,
        status: "read_only",
        message_id: "m-a0",
        adopted_at: null,
        target_key: null,
        target_version: null,
      },
    ];
    const mutated: AssistantSyncState = {
      ...state,
      sessions: {
        ...state.sessions,
        "s-current": {
          ...state.sessions["s-current"]!,
          artifacts: [...state.sessions["s-current"]!.artifacts, ...traces],
        },
      },
    };
    const view = buildChatSessionView(mutated, "s-current", { projectId: "p1" });
    const visibleKinds = findByCardCode(view, "artifact").map(
      (entry) => (entry.card.data as { kind?: string }).kind,
    );
    expect(visibleKinds).not.toContain("trace_snapshot");
    // 其它正常产物卡仍显示，不能被一起过滤。
    expect(visibleKinds).toContain("draft");
  });

  it("服务端 adopted/stale 原样投影（不做客户端推算）", () => {
    const state = snapshotState();
    const artifacts = state.sessions["s-current"]!.artifacts.map((artifact) =>
      artifact.id === "art-draft"
        ? { ...artifact, status: "stale" }
        : artifact,
    );
    const mutated: AssistantSyncState = {
      ...state,
      sessions: {
        ...state.sessions,
        "s-current": { ...state.sessions["s-current"]!, artifacts },
      },
    };
    const view = buildChatSessionView(mutated, "s-current", { projectId: "p1" });
    const data = findByCardCode(view, "artifact")[0]!.card.data as {
      status: string;
      adopted: boolean;
      stale: boolean;
    };
    expect(data.status).toBe("stale");
    expect(data.adopted).toBe(false);
    expect(data.stale).toBe(true);
  });
});


  it("allowArtifactActions 只放行服务端 adoptable 产物卡；默认仍冻结其它卡片动作", () => {
    const state = snapshotState();
    const artifacts = state.sessions["s-current"]!.artifacts.map((artifact) =>
      artifact.id === "art-draft"
        ? { ...artifact, status: "draft", stale: true, adoptable: true }
        : artifact,
    );
    const mutated: AssistantSyncState = {
      ...state,
      sessions: {
        ...state.sessions,
        "s-current": { ...state.sessions["s-current"]!, artifacts },
      },
    };
    const locked = buildChatSessionView(mutated, "s-current", {
      projectId: "p1",
      cardsReadOnly: true,
    });
    const lockedArtifact = findByCardCode(locked, "artifact")[0]!.card.data as {
      readOnly: boolean;
      adoptable: boolean;
      stale: boolean;
    };
    expect(lockedArtifact.readOnly).toBe(true);
    expect(lockedArtifact.adoptable).toBe(true);
    expect(lockedArtifact.stale).toBe(true);

    const open = buildChatSessionView(mutated, "s-current", {
      projectId: "p1",
      cardsReadOnly: true,
      allowArtifactActions: true,
    });
    const openArtifact = findByCardCode(open, "artifact")[0]!.card.data as {
      readOnly: boolean;
      adoptable: boolean;
      stale: boolean;
    };
    expect(openArtifact.readOnly).toBe(false);
    expect(openArtifact.adoptable).toBe(true);
    expect(openArtifact.stale).toBe(true);
    // 其它卡片动作开关没有被连带放开（gate 仍只读）。
    for (const gate of findByCardCode(open, "gate")) {
      expect((gate.card.data as { readOnly?: boolean }).readOnly).toBe(true);
    }
  });

describe("4.4 写 effect 回执卡（receipt_message_id 绑定 + undoable 门）", () => {
  function withWriteReceipt(): AssistantSyncState {
    const response = clone(fixture.thread_snapshot);
    const snap = response.snapshot!;
    snap.messages.push({
      id: "m-write", seq: 2, role: "tool", kind: "tool_result",
      content: "已写入卷名", payload: { tool: "write_volume_fields", ok: true, args: { ref: "vol-1" } },
      status: "done", run_id: "run-1", attempt_id: null, tool_call_id: "call-1",
      created_at: "2026-12-15T08:01:00", updated_at: "2026-12-15T08:01:00",
    });
    const state = createSyncStateFromThreadSnapshot(response);
    return applyEvent(state, {
      kind: "session_event", session_id: "s-current", session_seq: 8,
      scope_type: null, scope_id: null, scope_seq: null, thread_key: null,
      global_id: 1008, run_id: "run-1", type: "write.effect",
      payload: {
        effect_id: "eff-1", run_id: "run-1", tool_call_id: "call-1",
        entity_type: "volume", entity_id: "vol-1", field_path: "title",
        before: "旧卷名", after: "新卷名", version_before: 1, version_after: 2,
        undoable: true, receipt_message_id: "m-write",
      },
      created_at: "2026-12-15T08:01:01", durable: true,
      cursor: { session_id: "s-current", session_seq: 8 },
    });
  }

  it("effect 卡挂在对应 tool_result 回执上；v2 allowEffectActions 才给 canUndo", () => {
    const state = withWriteReceipt();
    const blocked = buildChatSessionView(state, "s-current", { cardsReadOnly: true });
    const blockedCard = blocked.messages.find((m) => m.id === "m-write")?.cards?.find((c) => c.code === "write_effect") as { data: { canUndo: boolean; effectId: string } } | undefined;
    expect(blockedCard?.data.effectId).toBe("eff-1");
    expect(blockedCard?.data.canUndo).toBe(false);

    const open = buildChatSessionView(state, "s-current", { cardsReadOnly: true, allowEffectActions: true });
    const card = open.messages.find((m) => m.id === "m-write")?.cards?.find((c) => c.code === "write_effect") as { data: Record<string, unknown> } | undefined;
    expect(card?.data).toMatchObject({
      effectId: "eff-1", entityType: "volume", fieldPath: "title",
      before: "旧卷名", after: "新卷名", versionBefore: 1, versionAfter: 2,
      undoable: true, canUndo: true, receiptMessageId: "m-write",
    });
  });

  it("不可撤销 effect 不给 canUndo；撤销事件后原回执卡为已撤销", () => {
    let state = withWriteReceipt();
    state = { ...state, writeEffects: { "eff-1": { ...state.writeEffects["eff-1"]!, undoable: false } } };
    const view = buildChatSessionView(state, "s-current", { cardsReadOnly: true, allowEffectActions: true });
    const card = view.messages.find((m) => m.id === "m-write")?.cards?.find((c) => c.code === "write_effect") as { data: { canUndo: boolean } };
    expect(card.data.canUndo).toBe(false);

    const undone = applyEvent(withWriteReceipt(), {
      kind: "session_event", session_id: "s-current", session_seq: 9,
      scope_type: null, scope_id: null, scope_seq: null, thread_key: null,
      global_id: 1009, run_id: "run-1", type: "write.effect.undone",
      payload: { effect_id: "eff-1", undo_of_effect_id: "eff-1", undo_receipt_message_id: "undo-1" },
      created_at: "2026-12-15T08:02:00", durable: true,
      cursor: { session_id: "s-current", session_seq: 9 },
    });
    const undoneView = buildChatSessionView(undone, "s-current", { cardsReadOnly: true, allowEffectActions: true });
    const undoneCard = undoneView.messages.find((m) => m.id === "m-write")?.cards?.find((c) => c.code === "write_effect") as { data: { canUndo: boolean; undoneAt: string | null; undoReceiptMessageId: string | null } };
    expect(undoneCard.data.canUndo).toBe(false);
    expect(undoneCard.data.undoneAt).toBeTruthy();
    expect(undoneCard.data.undoReceiptMessageId).toBe("undo-1");
  });
});


describe("产物卡时序归属", () => {
  it("message_id 为空的旧 artifact 按 run_id + created_at 归位到产出它的 assistant 消息，不挂在末尾", () => {
    const response = clone(fixture.thread_snapshot);
    const snap = response.snapshot!;
    const callMsg: AgentMessage = {
      ...assistantMessage("m-art-call", 1, "我来出卡。", "done"),
      kind: "tool_call",
      run_id: "run-art",
      created_at: "2026-12-15T09:00:00",
      updated_at: "2026-12-15T09:00:00",
    };
    const finalMsg: AgentMessage = {
      ...assistantMessage("m-art-final", 2, "卡已经出了。", "done"),
      run_id: "run-art",
      created_at: "2026-12-15T09:00:05",
      updated_at: "2026-12-15T09:00:05",
    };
    snap.messages = [callMsg, finalMsg];
    snap.messages_page = {
      ...snap.messages_page,
      latest_seq: 2,
      next_after_seq: 2,
    };
    snap.last_event_cursor = { session_id: "s-current", session_seq: 2 };
    snap.active_run = null;
    snap.active_attempt = null;
    snap.plan = null;
    snap.artifacts = [
      {
        id: "art-old",
        session_id: "s-current",
        run_id: "run-art",
        message_id: null,
        kind: "text",
        payload: { stype: "genre", field: "catalog", value: { theme: "科幻", sub_genre: "星际" } },
        target_key: "genre.catalog",
        target_version: "1",
        status: "adopted",
        adopted_at: "2026-12-15T09:00:02",
        created_at: "2026-12-15T09:00:02",
        origin: "runtime",
        adoptable: false,
        stale: false,
      },
    ];
    const state = createSyncStateFromThreadSnapshot(response);
    const view = buildChatSessionView(state, "s-current", { projectId: "n1" });
    expect(view.messages.slice(0, 2).map((m) => m.id)).toEqual([
      "m-art-call",
      "m-art-final",
    ]);
    const call = view.messages.find((m) => m.id === "m-art-call")!;
    expect((call.cards ?? []).some((c) => c.code === "artifact" && c.id === "art-old")).toBe(true);
    const final = view.messages.find((m) => m.id === "m-art-final")!;
    expect((final.cards ?? []).some((c) => c.code === "artifact")).toBe(false);
    expect(view.messages.some((m) => m.id.startsWith("adapter:artifact:art-old"))).toBe(false);

    // 采纳命令产生的 write.effect 没有 receipt 消息：也必须归到同一消息，不能挂在末尾。
    const withEffect = applyEvent(createSyncStateFromThreadSnapshot(response), {
      kind: "session_event",
      session_id: "s-current",
      session_seq: 3,
      scope_type: null,
      scope_id: null,
      scope_seq: null,
      thread_key: null,
      global_id: 1010,
      run_id: "run-art",
      type: "write.effect",
      payload: {
        effect_id: "eff-art",
        run_id: "run-art",
        tool_call_id: "adopt:art-old",
        entity_type: "setting",
        entity_id: "n1",
        field_path: "genre.catalog",
        before: { theme: "", sub_genre: "" },
        after: { theme: "科幻", sub_genre: "星际" },
        version_before: 1,
        version_after: 2,
        undoable: true,
        receipt_message_id: null,
      },
      created_at: "2026-12-15T09:00:03",
      durable: true,
      cursor: { session_id: "s-current", session_seq: 3 },
    });
    const withEffectView = buildChatSessionView(withEffect, "s-current", {
      projectId: "n1",
      cardsReadOnly: true,
      allowEffectActions: true,
    });
    const callWithEffect = withEffectView.messages.find((m) => m.id === "m-art-call")!;
    expect(
      (callWithEffect.cards ?? []).some(
        (c) => c.code === "write_effect" && c.id === "effect-eff-art",
      ),
    ).toBe(true);
    expect(
      withEffectView.messages.some((m) =>
        m.id.startsWith("adapter:write-effect:eff-art"),
      ),
    ).toBe(false);
  });
});

describe("运行中实时过程卡", () => {
  it("暂态 thinking/tool.step 帧渲染为独立可更新卡片（不再只显示一个思考中）", () => {
    const thinking = transientFrame("assistant.thinking", 5, 0, "先看一眼题材");
    const start = {
      ...transientFrame("tool.step_started", 6, 0, ""),
      phase: "tool",
      payload: {
        stepId: "step-1",
        tool: "read_page_fields",
        label: "读题材",
        tool_call_id: "call-1",
      },
    } as TransientFrame;
    const finish = {
      ...transientFrame("tool.step_finished", 7, 0, ""),
      phase: "tool",
      payload: {
        stepId: "step-1",
        tool: "read_page_fields",
        resultNote: "读到了",
        ok: true,
        args: { area: "genre" },
        tool_call_id: "call-1",
      },
    } as TransientFrame;
    let state = snapshotState();
    for (const frame of [thinking, start]) {
      state = syncReducer(state, { type: "transient", frame }).state;
    }
    let view = buildChatSessionView(state, "s-current", { projectId: "n1" });
    const liveMessage = view.messages.find((m) => m.meta.source === "transient")!;
    expect((liveMessage.cards ?? []).map((c) => c.code)).toEqual([
      "trace_thinking",
      "trace_tool",
    ]);
    expect((liveMessage.cards ?? [])[0]!.data).toMatchObject({
      text: "先看一眼题材",
      live: false,
    });
    expect((liveMessage.cards ?? [])[1]!.data).toMatchObject({
      tool: "read_page_fields",
      label: "读题材",
      running: true,
    });

    state = syncReducer(state, { type: "transient", frame: finish }).state;
    view = buildChatSessionView(state, "s-current", { projectId: "n1" });
    const doneMessage = view.messages.find((m) => m.meta.source === "transient")!;
    expect((doneMessage.cards ?? [])[1]!.data).toMatchObject({
      tool: "read_page_fields",
      label: "读题材",
      note: "读到了",
      ok: true,
      running: false,
    });
    expect(JSON.stringify((doneMessage.cards ?? [])[1]!.data)).toContain("genre");
  });
});

describe("ConversationTimeline 稳定过程节点", () => {
  it("durable 与 live 共用 nodeId/orderKey，同一过程项只产生同一 card id", () => {
    const durable = assistantMessage("m-proc-node", 1, "完成。", "done");
    durable.run_id = "run-1";
    durable.payload = {
      process: [
        {
          nodeId: "run-1:process:0",
          orderKey: "000000",
          kind: "thinking",
          text: "同一份思考",
        },
        {
          nodeId: "run-1:process:1",
          orderKey: "000001",
          kind: "tool",
          tool: "read_page_fields",
          stepId: "step-1",
          label: "读题材",
          note: "已读取",
          ok: true,
        },
      ],
    };
    const durableView = buildChatSessionView(
      stateWithMessages([durable]),
      "s-current",
      { projectId: "p1" },
    );
    const durableCards = durableView.messages.find((m) => m.id === "m-proc-node")!.cards ?? [];
    expect(durableCards.map((c) => c.id)).toEqual([
      "process:run-1:process:0",
      "process:run-1:process:1",
    ]);

    let state = snapshotState();
    const thinkingFrame = {
      ...transientFrame("assistant.thinking", 1, 0, "同一份思考"),
      payload: {
        text: "同一份思考",
        nodeId: "run-1:process:0",
        orderKey: "000000",
      },
    } as TransientFrame;
    const startedFrame = {
      ...transientFrame("tool.step_started", 2, 0, ""),
      phase: "tool",
      payload: {
        nodeId: "run-1:process:1",
        orderKey: "000001",
        stepId: "step-1",
        tool: "read_page_fields",
        tool_call_id: "call-1",
        label: "读题材",
      },
    } as TransientFrame;
    for (const frame of [thinkingFrame, startedFrame]) {
      state = syncReducer(state, { type: "transient", frame }).state;
    }
    state = syncReducer(state, {
      type: "transient",
      frame: {
        ...transientFrame("tool.step_finished", 3, 0, ""),
        phase: "tool",
        payload: {
          nodeId: "run-1:process:1",
          orderKey: "000001",
          stepId: "step-1",
          tool: "read_page_fields",
          tool_call_id: "call-1",
          resultNote: "已读取",
          ok: true,
          args: { area: "genre" },
        },
      } as TransientFrame,
    }).state;
    const liveView = buildChatSessionView(state, "s-current", { projectId: "p1" });
    const liveCards = liveView.messages.find((m) => m.meta.source === "transient")!.cards ?? [];
    expect(liveCards.map((c) => c.id)).toEqual([
      "process:run-1:process:0",
      "process:run-1:process:1",
    ]);
    expect(liveCards[1]!.data).toMatchObject({
      tool: "read_page_fields",
      label: "读题材",
      note: "已读取",
      ok: true,
      running: false,
    });
  });

  it("旧 payload.process 缺 nodeId 只由 legacy normalizer 生成确定性 id", () => {
    const legacy = assistantMessage("m-proc-legacy", 2, "完成。", "done");
    legacy.payload = {
      process: [{ kind: "thinking", text: "旧思考" }],
    };
    const view = buildChatSessionView(
      stateWithMessages([legacy]),
      "s-current",
      { projectId: "p1" },
    );
    const cards = view.messages.find((m) => m.id === "m-proc-legacy")!.cards ?? [];
    expect(cards.map((c) => c.id)).toEqual([
      "process:legacy:m-proc-legacy:0000",
    ]);
    expect((cards[0]!.data as { text: string }).text).toBe("旧思考");
  });
});

describe("transient thinking 与 durable 过程卡不重复", () => {
  it("同一条最终消息已有 durable thinking 时不再叠加 live-thinking", () => {
    const final = assistantMessage("m-final-thinking", 900, "完成。", "done");
    final.run_id = "run-1";
    final.attempt_id = "att-1";
    final.payload = {
      process: [
        {
          nodeId: "run-1:process:0",
          orderKey: "000000",
          kind: "thinking",
          text: "同一份思考",
        },
      ],
    };
    let state = snapshotState();
    state = {
      ...state,
      sessions: {
        ...state.sessions,
        "s-current": {
          ...state.sessions["s-current"]!,
          messages: [...state.sessions["s-current"]!.messages, final],
        },
      },
    };
    const frame = {
      ...transientFrame("assistant.thinking", 50, 0, "同一份思考"),
      payload: {
        text: "同一份思考",
        nodeId: "run-1:process:0",
        orderKey: "000000",
      },
    } as TransientFrame;
    state = syncReducer(state, { type: "transient", frame }).state;
    const view = buildChatSessionView(state, "s-current", { projectId: "n1" });
    const message = view.messages.find((item) => item.id === "m-final-thinking")!;
    const thinkingCards = (message.cards ?? []).filter(
      (card) => card.code === "trace_thinking",
    );
    expect(thinkingCards).toHaveLength(1);
  });

  it("thinking 不挂到相同 attempt_id 的 tool_result，只挂回 assistant 消息", () => {
    const call = assistantMessage("m-tool-call", 901, "", "done");
    call.kind = "tool_call";
    call.run_id = "run-1";
    call.attempt_id = "att-1";
    call.payload = {
      tool_calls: [
        {
          id: "call-1",
          function: { name: "read_page_fields", arguments: "{}" },
        },
      ],
    };
    const result: AgentMessage = {
      ...assistantMessage("m-tool-result", 902, "读到了", "done"),
      role: "tool",
      kind: "tool_result",
      run_id: "run-1",
      attempt_id: "att-1",
      tool_call_id: "call-1",
      payload: { tool: "read_page_fields", ok: true, result: "读到了" },
    };
    let state = snapshotState();
    state = {
      ...state,
      sessions: {
        ...state.sessions,
        "s-current": {
          ...state.sessions["s-current"]!,
          messages: [
            ...state.sessions["s-current"]!.messages,
            call,
            result,
          ],
        },
      },
    };
    const frame = transientFrame(
      "assistant.thinking",
      51,
      0,
      "先读页面再回答",
    );
    state = syncReducer(state, { type: "transient", frame }).state;
    const view = buildChatSessionView(state, "s-current", { projectId: "n1" });
    const callMessage = view.messages.find((item) => item.id === "m-tool-call")!;
    const resultMessage = view.messages.find(
      (item) => item.id === "m-tool-result",
    )!;
    expect(
      (callMessage.cards ?? []).some((card) => card.code === "trace_thinking"),
    ).toBe(true);
    expect(
      (resultMessage.cards ?? []).some((card) => card.code === "trace_thinking"),
    ).toBe(false);
  });
});

describe("工具卡单一代表与 live 工具 signature", () => {
  it("durable process 已覆盖同一 tool_call_id 时，只保留 process 工具卡", () => {
    const processMessage: AgentMessage = {
      ...assistantMessage("m-process", 910, "先读一下。", "done"),
      payload: {
        process: [
          {
            kind: "tool",
            nodeId: "run-1:process:1",
            orderKey: "000001",
            tool: "read_page_fields",
            stepId: "call-1",
            label: "读取页面字段",
            note: "字段已读",
            ok: true,
          },
        ],
      },
    };
    const toolCall: AgentMessage = {
      ...assistantMessage("m-call", 911, "现在去读。", "done"),
      kind: "tool_call",
      payload: {
        tool_calls: [
          {
            id: "call-1",
            function: { name: "read_page_fields", arguments: "{}" },
          },
        ],
      },
    };
    const toolResult: AgentMessage = {
      ...assistantMessage("m-result", 912, "字段已读", "done"),
      role: "tool",
      kind: "tool_result",
      tool_call_id: "call-1",
      payload: { tool: "read_page_fields", ok: true },
    };
    const view = buildChatSessionView(
      stateWithMessages([processMessage, toolCall, toolResult]),
      "s-current",
      { projectId: "p1" },
    );
    const toolCards = view.messages.flatMap((message) =>
      (message.cards ?? []).filter((card) => card.code === "trace_tool"),
    );
    expect(toolCards).toHaveLength(1);
    expect(toolCards[0]!.id).toBe("process:run-1:process:1");
    expect(
      view.messages.find((message) => message.id === "m-call")!.content,
    ).toBe("现在去读。");
  });

  it("native 协议的 call_ id 与 process stepId 不同，仍按同一工具组只显示一张卡", () => {
    const processMessage: AgentMessage = {
      ...assistantMessage("m-native-process", 915, "读完。", "done"),
      payload: {
        process: [
          {
            kind: "tool",
            nodeId: "run-1:process:1",
            orderKey: "000001",
            tool: "read_outline",
            stepId: "step-native-1",
            note: "卷纲已读",
            ok: true,
          },
        ],
      },
    };
    const toolCall: AgentMessage = {
      ...assistantMessage("m-native-call", 916, "先读卷纲。", "done"),
      kind: "tool_call",
      payload: {
        tool_calls: [
          {
            id: "call_00_native",
            function: { name: "read_outline", arguments: "{}" },
          },
        ],
      },
    };
    const toolResult: AgentMessage = {
      ...assistantMessage("m-native-result", 917, "卷纲已读", "done"),
      role: "tool",
      kind: "tool_result",
      tool_call_id: "call_00_native",
      payload: { tool: "read_outline", stepId: "step-native-1", ok: true },
    };
    const view = buildChatSessionView(
      stateWithMessages([processMessage, toolCall, toolResult]),
      "s-current",
      { projectId: "p1" },
    );
    const toolCards = view.messages.flatMap((message) =>
      (message.cards ?? []).filter((card) => card.code === "trace_tool"),
    );
    expect(toolCards).toHaveLength(1);
    expect(toolCards[0]!.id).toBe("process:run-1:process:1");
  });

  it("live process 已覆盖工具时，消息派生卡隐藏但 live process 卡仍在", () => {
    const call = assistantMessage("m-live-call", 913, "现在去读。", "done");
    call.kind = "tool_call";
    call.run_id = "run-1";
    call.attempt_id = "att-1";
    call.payload = {
      tool_calls: [
        { id: "call-live", function: { name: "read_page_fields", arguments: "{}" } },
      ],
    };
    const result: AgentMessage = {
      ...assistantMessage("m-live-result", 914, "字段已读", "done"),
      role: "tool",
      kind: "tool_result",
      run_id: "run-1",
      attempt_id: "att-1",
      tool_call_id: "call-live",
      payload: { tool: "read_page_fields", ok: true },
    };
    let state = snapshotState();
    state = {
      ...state,
      sessions: {
        ...state.sessions,
        "s-current": {
          ...state.sessions["s-current"]!,
          messages: [...state.sessions["s-current"]!.messages, call, result],
        },
      },
    };
    const frame = {
      ...transientFrame("tool.step_started", 51, 0, ""),
      phase: "tool",
      payload: {
        stepId: "call-live",
        tool_call_id: "call-live",
        tool: "read_page_fields",
        nodeId: "run-1:process:1",
        orderKey: "000001",
        label: "读取页面字段",
      },
    } as TransientFrame;
    state = syncReducer(state, { type: "transient", frame }).state;
    const view = buildChatSessionView(state, "s-current", { projectId: "p1" });
    const toolCards = view.messages.flatMap((message) =>
      (message.cards ?? []).filter((card) => card.code === "trace_tool"),
    );
    expect(toolCards).toHaveLength(1);
    expect(toolCards[0]!.id).toBe("process:run-1:process:1");
  });

  it("live tool signature 只由 tool 节点组成，纯 thinking 不触发问题同步", () => {
    const thinking = {
      nodeId: "run-1:process:0",
      orderKey: "000000",
      kind: "thinking" as const,
      text: "这只是思考",
      running: true,
    };
    expect(liveToolSignature([thinking])).toBe("");
    const tool = {
      nodeId: "run-1:process:1",
      orderKey: "000001",
      kind: "tool" as const,
      tool: "read_page_fields",
      running: true,
    };
    expect(liveToolSignature([thinking, tool])).toBe(
      "run-1:process:1:tool:read_page_fields:1",
    );
  });
});

describe("write effect 服务端 timeline_anchor", () => {
  it("显式 anchor.message_id 直接归位；不靠 adopt 前缀在消息里猜", () => {
    const response = clone(fixture.thread_snapshot);
    const snap = response.snapshot!;
    snap.messages.push({
      id: "m-write-anchor",
      seq: 2,
      role: "tool",
      kind: "tool_result",
      content: "已写入",
      payload: { tool: "write_volume_fields", ok: true },
      status: "done",
      run_id: "run-1",
      attempt_id: null,
      tool_call_id: "call-x",
      created_at: "2026-12-17T09:00:00",
      updated_at: "2026-12-17T09:00:00",
    });
    const state = applyEvent(createSyncStateFromThreadSnapshot(response), {
      kind: "session_event",
      session_id: "s-current",
      session_seq: 8,
      scope_type: null,
      scope_id: null,
      scope_seq: null,
      thread_key: null,
      global_id: 1200,
      run_id: "run-1",
      type: "write.effect",
      payload: {
        effect_id: "eff-anchor",
        run_id: "run-1",
        tool_call_id: "adopt:not-in-artifacts",
        entity_type: "volume",
        entity_id: "vol-1",
        field_path: "title",
        before: "旧",
        after: "新",
        undoable: true,
        receipt_message_id: null,
        timeline_anchor: {
          run_id: "run-1",
          message_id: "m-write-anchor",
          tool_call_id: "adopt:not-in-artifacts",
          order_key: "write_effect:eff-anchor",
        },
      },
      created_at: "2026-12-17T09:00:01",
      durable: true,
      cursor: { session_id: "s-current", session_seq: 8 },
    } as SessionEventEnvelope);
    const view = buildChatSessionView(state, "s-current", {
      projectId: "n1",
      cardsReadOnly: true,
      allowEffectActions: true,
    });
    expect(
      (view.messages.find((m) => m.id === "m-write-anchor")?.cards ?? []).some(
        (c) => c.code === "write_effect" && c.id === "effect-eff-anchor",
      ),
    ).toBe(true);
    expect(
      view.messages.some((m) => m.id.startsWith("adapter:write-effect:eff-anchor")),
    ).toBe(false);
  });
});
