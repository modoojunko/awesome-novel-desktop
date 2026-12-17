/**
 * assistant-conversation-timeline：ChatAnywhere view diff / ref sink 适配层。
 *
 * 生产视图由 conversationAssembler.ts 从 sync state 装配；本模块只负责把稳定
 * 的 ChatMessage 列表差分后写入 ChatAnywhere ref，不读取 ChatAnywhere 内部状态
 * 作为业务事实，也不计算消息/卡片归属。
 */
import type { TMessage } from "@agentscope-ai/chat";
import type { ChatMessage, ChatSessionView } from "./conversationAssembler";

export * from "./conversationAssembler";

// ── 增量 diff（供 useChatMessageBridge / ChatAnywhere ref 消费） ─────────

export interface ChatMessageDiff {
  /** 无上一视图或 sessionId 切换：整体替换（同时允许 React key 重挂）。 */
  reset: boolean;
  sessionChanged: boolean;
  added: ChatMessage[];
  updated: ChatMessage[];
  removed: string[];
  /** 顺序/头部插入无法用 append-only updateMessage 表达：调用方整体 setMessages。 */
  orderChanged: boolean;
  unchanged: number;
}

export function diffChatMessages(
  previous: readonly ChatMessage[] | null,
  next: readonly ChatMessage[],
): ChatMessageDiff {
  if (previous === null) {
    return {
      reset: true,
      sessionChanged: false,
      added: [...next],
      updated: [],
      removed: [],
      orderChanged: false,
      unchanged: 0,
    };
  }
  const prevMap = new Map(previous.map((m) => [m.id, m]));
  const nextMap = new Map(next.map((m) => [m.id, m]));
  const added: ChatMessage[] = [];
  const updated: ChatMessage[] = [];
  const removed: string[] = [];
  let unchanged = 0;

  for (const id of prevMap.keys()) {
    if (!nextMap.has(id)) removed.push(id);
  }
  for (const message of next) {
    const before = prevMap.get(message.id);
    if (!before) added.push(message);
    else if (before === message) unchanged += 1;
    else updated.push(message);
  }

  const addedIds = new Set(added.map((m) => m.id));
  const expectedOrder = [
    ...previous.filter((m) => nextMap.has(m.id)).map((m) => m.id),
    ...next.filter((m) => addedIds.has(m.id)).map((m) => m.id),
  ];
  const orderChanged =
    expectedOrder.length !== next.length ||
    expectedOrder.some((id, index) => id !== next[index].id);

  return {
    reset: false,
    sessionChanged: false,
    added,
    updated,
    removed,
    orderChanged,
    unchanged,
  };
}

export function diffChatSessionViews(
  previous: ChatSessionView | null,
  next: ChatSessionView,
): ChatMessageDiff {
  const sessionChanged = Boolean(
    previous && previous.sessionId !== next.sessionId,
  );
  if (!previous || sessionChanged) {
    return {
      reset: true,
      sessionChanged,
      added: [...next.messages],
      updated: [],
      removed: previous ? previous.messages.map((m) => m.id) : [],
      orderChanged: false,
      unchanged: 0,
    };
  }
  return diffChatMessages(previous.messages, next.messages);
}

/** ChatAnywhere ref 的消息方法最小子集（结构性兼容 ChatAnywhereRef）。 */
export interface ChatMessageSink {
  setMessages?: (messages: TMessage[]) => void;
  updateMessage(message: Partial<TMessage> & { id: string }): void;
  removeMessage(message: Partial<TMessage> & { id?: string }): void;
  removeAllMessages?: () => void;
}

/**
 * 把 diff 应用到 ChatAnywhere ref：
 * - reset / orderChanged：整体 setMessages（优先）或 removeAllMessages + 逐条 append
 * - 普通增量：仅 remove/update 变更消息，未变化的 message 对象原样复用。
 * 从不读取 ChatAnywhere 的内部 messages 作为业务事实。
 */
export function applyChatMessageDiff(
  sink: ChatMessageSink,
  diff: ChatMessageDiff,
  nextMessages: ChatMessage[],
): void {
  if (diff.reset || diff.orderChanged) {
    // 只读消费；引用透传以避免 reset 时不必要的数组复制。
    const messages: TMessage[] = nextMessages;
    if (sink.setMessages) {
      sink.setMessages(messages);
    } else {
      sink.removeAllMessages?.();
      for (const message of messages) sink.updateMessage(message);
    }
    return;
  }
  for (const id of diff.removed) sink.removeMessage({ id });
  for (const message of diff.updated) sink.updateMessage(message);
  for (const message of diff.added) sink.updateMessage(message);
}
