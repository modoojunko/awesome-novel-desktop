/**
 * c-agent-client-sync 3.1：React 入口（store hook / session hook / ChatAnywhere 桥）测试。
 * 不 mock 网络、不启动订阅管理器：snapshot 与 events 都由测试显式 dispatch。
 */

// @vitest-environment jsdom
import { act, renderHook } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type {
  SessionEventEnvelope,
  ThreadSnapshotResponse,
  TransientFrame,
} from "./protocol";
import {
  createAssistantSyncStore,
  createSyncStateFromThreadSnapshot,
  syncReducer,
  type AssistantSyncState,
} from "./reducer";
import {
  createChatSessionViewSelector,
  type ChatMessageSink,
  type ChatSessionView,
} from "./chatAdapter";
import {
  useAssistantSyncControlView,
  useAssistantSyncSelector,
  useAssistantSyncSession,
  useAssistantSyncStore,
  useChatMessageBridge,
} from "./useAssistantSync";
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

function transientFrame(offset: number, text: string): TransientFrame {
  return {
    kind: "transient",
    type: "assistant.text_delta",
    phase: "text",
    session_id: "s-current",
    run_id: "run-1",
    attempt_id: "att-1",
    message_id: null,
    seq: 1,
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

describe("useAssistantSyncStore（纯 store 接入）", () => {
  it("内部 lazy 创建 store，applyThreadSnapshot 初始化后订阅到 state", () => {
    const { result } = renderHook(() => useAssistantSyncStore());
    expect(result.current.state.sessions["s-current"]).toBeUndefined();

    act(() => {
      result.current.actions.applyThreadSnapshot(clone(fixture.thread_snapshot));
    });
    expect(result.current.state.sessions["s-current"]).toBeTruthy();
    expect(
      result.current.state.sessions["s-current"].messages.map((m) => m.id),
    ).toEqual(["m-u1"]);
    expect(result.current.store).toBe(result.current.store);
  });

  it("可以用 initialState 直接从 snapshot 初始化；actions 走同一个 reducer", () => {
    const initial = snapshotState();
    const { result } = renderHook(() =>
      useAssistantSyncStore({ initialState: initial }),
    );
    expect(result.current.state).toBe(initial);
    expect(result.current.state.sessions["s-current"].cursor.session_seq).toBe(7);

    act(() => {
      result.current.actions.applySessionEvent(clone(fixture.session_events[0]));
    });
    expect(result.current.state.sessions["s-current"].cursor.session_seq).toBe(8);
    expect(
      result.current.state.sessions["s-current"].attempt?.content,
    ).toBe("先检查设定，再动笔。");
  });

  it("外部 store 仍由 hook 订阅；动作只 dispatch，不发网络请求", () => {
    const store = createAssistantSyncStore();
    const { result } = renderHook(() => useAssistantSyncStore(store));
    expect(result.current.store).toBe(store);

    act(() => {
      result.current.actions.applyThreadSnapshot(clone(fixture.thread_snapshot));
    });
    expect(store.getState().sessions["s-current"]).toBeDefined();
    expect(result.current.state.sessions["s-current"].cursor.session_seq).toBe(7);

    act(() => {
      result.current.dispatch({ type: "clear_required" });
    });
    // clear_required 在没有 required 时是 no-op（返回原 state），不制造新动作状态。
    expect(result.current.state.required).toBeNull();
  });
});

describe("useAssistantSyncSession（按会话订阅 + 稳定 view）", () => {
  it("读 snapshot；transient overlay 与 event 通过 actions 注入后 view 更新", () => {
    const store = createAssistantSyncStore(snapshotState());
    const { result } = renderHook(() => ({
      sync: useAssistantSyncStore(store),
      session: useAssistantSyncSession(store, "s-current"),
    }));

    expect(result.current.session.view.hasSession).toBe(true);
    expect(
      result.current.session.view.messages.find((m) => m.id === "m-u1")?.content,
    ).toBe("先把这一章的设定核对一下。");

    act(() => {
      result.current.sync.actions.applyTransientFrame(transientFrame(3, "设定"));
    });
    expect(
      result.current.session.view.messages.find(
        (m) => m.meta.source === "transient",
      )?.content,
    ).toBe("先检查设定");

    // 事件应用用一份新的 snapshot state（上面的 overlay 会让同一 attempt 的
    // 后续 durable 前缀与旧 overlay 叠加，这是 reducer 既定的 offset 语义）。
    const eventStore = createAssistantSyncStore(snapshotState());
    const eventHook = renderHook(() => ({
      sync: useAssistantSyncStore(eventStore),
      session: useAssistantSyncSession(eventStore, "s-current"),
    }));
    act(() => {
      eventHook.result.current.sync.actions.applySessionEvent(
        clone(fixture.session_events[0]),
      );
    });
    expect(
      eventHook.result.current.session.view.messages.find(
        (m) => m.meta.source === "transient",
      )?.content,
    ).toBe("先检查设定，再动笔。");
    expect(
      eventHook.result.current.session.view.messages.find((m) => m.id === "m-u1"),
    ).toBeTruthy();
  });

  it("同一 session 的 update 保持 remountKey；sessionId 改变才请求新 view", () => {
    const store = createAssistantSyncStore(snapshotState());
    const { result, rerender } = renderHook(
      ({ sessionId }: { sessionId: string | null }) =>
        useAssistantSyncSession(store, sessionId),
      { initialProps: { sessionId: "s-current" } },
    );
    const key = result.current.remountKey;
    expect(key).toContain("s-current");

    act(() => {
      store.dispatch({
        type: "session_event",
        event: clone(fixture.session_events[0]),
      });
    });
    expect(result.current.remountKey).toBe(key);

    rerender({ sessionId: "s-archived" });
    expect(result.current.remountKey).not.toBe(key);
    expect(result.current.remountKey).toContain("s-archived");
    expect(result.current.view.hasSession).toBe(false);
  });

  it("selector 闭包依赖改变但 store 未更新时立即重算，不返回旧缓存值", () => {
    const store = createAssistantSyncStore(snapshotState());
    const { result, rerender } = renderHook(
      ({ sessionId }: { sessionId: string }) =>
        useAssistantSyncSelector(
          store,
          (state) => state.sessions[sessionId]?.id ?? null,
        ),
      { initialProps: { sessionId: "s-current" } },
    );
    expect(result.current).toBe("s-current");
    rerender({ sessionId: "s-archived" });
    expect(result.current).toBeNull();
  });

  it("无关 state（其他 session 的 transient）不换 view 引用", () => {
    const store = createAssistantSyncStore(snapshotState());
    const { result } = renderHook(() =>
      useAssistantSyncSession(store, "s-current"),
    );
    const viewBefore = result.current.view;
    act(() => {
      store.dispatch({
        type: "transient",
        frame: {
          ...transientFrame(0, "别的会话"),
          session_id: "s-other",
        },
      });
    });
    // 其他 session 的暂态帧不进当前 session 的 view（selector 的 deps 不变）。
    expect(result.current.view).toBe(viewBefore);
    expect(
      result.current.view.messages.filter((m) => m.meta.source === "transient"),
    ).toHaveLength(1);
    expect(
      result.current.view.messages.find((m) => m.meta.source === "transient")
        ?.content,
    ).toBe("先检查");
  });
});

describe("useChatMessageBridge（ChatAnywhere ref 消息桥）", () => {
  function fakeSink() {
    return {
      setMessages: vi.fn(),
      updateMessage: vi.fn(),
      removeMessage: vi.fn(),
      removeAllMessages: vi.fn(),
    };
  }

  it("首帧重置，同 session 文本增量只 update，切 session 再重置", () => {
    const selector = createChatSessionViewSelector();
    const state0 = snapshotState();
    const v0 = selector.select(state0, "s-current");
    // 用 reducer 应用一个事件（不改 v0 对应的 state 对象）。
    const state2 = syncReducer(state0, {
      type: "session_event",
      event: clone(fixture.session_events[0]),
    }).state;
    const v1 = selector.select(state2, "s-current");

    const sink = fakeSink();
    const sinkRef = { current: sink as unknown as ChatMessageSink };
    const { rerender } = renderHook(
      ({ view }: { view: ChatSessionView }) =>
        useChatMessageBridge(sinkRef, view),
      { initialProps: { view: v0 } },
    );
    expect(sink.setMessages).toHaveBeenCalledTimes(1);
    expect(sink.setMessages.mock.calls[0][0]).toBe(v0.messages);

    sink.setMessages.mockClear();
    sink.updateMessage.mockClear();
    sink.removeMessage.mockClear();

    rerender({ view: v1 });
    expect(sink.setMessages).not.toHaveBeenCalled();
    expect(sink.removeMessage).not.toHaveBeenCalled();
    expect(sink.updateMessage).toHaveBeenCalledTimes(1);
    expect(sink.updateMessage.mock.calls[0][0].id).toBe(
      "transient:s-current:run-1:att-1",
    );
    expect(sink.updateMessage.mock.calls[0][0].content).toBe(
      "先检查设定，再动笔。",
    );

    // sessionId 切换 ⇒ diff.reset → 整表 setMessages。
    const otherState: AssistantSyncState = {
      ...state2,
      sessions: {
        ...state2.sessions,
        "s-other": {
          ...state2.sessions["s-current"],
          id: "s-other",
          isCurrent: false,
          readOnly: true,
        },
      },
    };
    const vOther = selector.select(otherState, "s-other");
    rerender({ view: vOther });
    expect(sink.setMessages).toHaveBeenCalledTimes(1);
    expect(sink.setMessages.mock.calls[0][0]).toBe(vOther.messages);
  });

  it("sink 在首帧 ref 尚未就绪时等待并接管（有上限的重试）", () => {
    vi.useFakeTimers();
    try {
      const view = createChatSessionViewSelector().select(
        snapshotState(),
        "s-current",
      );
      const sink = fakeSink();
      const sinkRef: { current: ChatMessageSink | null } = { current: null };
      renderHook(() => useChatMessageBridge(sinkRef, view));
      expect(sink.setMessages).not.toHaveBeenCalled();
      sinkRef.current = sink as unknown as ChatMessageSink;
      act(() => {
        vi.advanceTimersByTime(20);
      });
      expect(sink.setMessages).toHaveBeenCalledTimes(1);
      expect(sink.setMessages.mock.calls[0][0]).toBe(view.messages);
    } finally {
      vi.useRealTimers();
    }
  });

  it("enabled=false 不触碰 sink；重新启用后从当前 view 整表重放", () => {
    const view = createChatSessionViewSelector().select(
      snapshotState(),
      "s-current",
    );
    const sink = fakeSink();
    const sinkRef = { current: sink as unknown as ChatMessageSink };
    const { rerender } = renderHook(
      ({ enabled }: { enabled: boolean }) =>
        useChatMessageBridge(sinkRef, view, enabled),
      { initialProps: { enabled: false } },
    );
    expect(sink.setMessages).not.toHaveBeenCalled();
    expect(sink.updateMessage).not.toHaveBeenCalled();

    rerender({ enabled: true });
    expect(sink.setMessages).toHaveBeenCalledTimes(1);
    expect(sink.setMessages.mock.calls[0][0]).toBe(view.messages);

    sink.setMessages.mockClear();
    rerender({ enabled: false });
    // 交还 sink 后不再对旧 ChatAnywhere 写入
    rerender({ enabled: true });
    expect(sink.setMessages).toHaveBeenCalledTimes(1);
    expect(sink.setMessages.mock.calls[0][0]).toBe(view.messages);
  });
});


describe("控制态细粒度订阅（隔离流式消息更新）", () => {
  it("thinking/tool transient 帧不改变 control view 引用，宿主无需跟随每帧重渲染", () => {
    const store = createAssistantSyncStore(snapshotState());
    const { result } = renderHook(() =>
      useAssistantSyncControlView(store, "s-current"),
    );
    const initial = result.current;
    act(() => {
      store.dispatch({
        type: "transient",
        frame: {
          kind: "transient",
          type: "assistant.thinking",
          phase: "thinking",
          session_id: "s-current",
          run_id: "run-1",
          attempt_id: "att-1",
          message_id: null,
          seq: 1,
          offset: 0,
          payload: {
            text: "想",
            nodeId: "run-1:process:0",
            orderKey: "000000",
          },
          durable: false,
          cursor: null,
          created_at: "2026-12-15T09:00:02",
          user_id: "u1",
          novel_id: "n1",
          thread_key: "tab",
        },
      });
    });
    expect(result.current).toBe(initial);
    expect(result.current.streaming).toBe(true);
    expect(result.current.contextCapacity).toBe(initial.contextCapacity);
  });
});
