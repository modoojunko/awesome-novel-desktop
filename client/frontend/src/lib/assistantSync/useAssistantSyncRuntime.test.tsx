/**
 * c-agent-client-sync 3.2：useAssistantSyncRuntime hook 单测。
 * 覆盖：订阅 overview+follow、backgroundThreads 派生、默认 runId 停止、submitInput、
 * 卸载只断订阅不发取消、disabled 不发请求。
 */

// @vitest-environment jsdom
import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import fixtureJson from "./__fixtures__/assistant_sync_contract.json";
import {
  AssistantSyncManager,
  resetAssistantSyncRuntimes,
  type AssistantSyncRuntime,
} from "./assistantSyncManager";
import type {
  AssistantSyncFollowFrame,
  AssistantSyncTransport,
  BookScopeDatasetQuery,
  BookOverviewQuery,
  EventsQuery,
  ThreadFollowQuery,
  ThreadSnapshotQuery,
} from "./assistantSyncTransport";
import type {
  BookOverviewResponse,
  BookScopeDataset,
  CommandReceipt,
  RequestMappingDocument,
  ThreadHistoryResponse,
  ThreadSnapshotResponse,
} from "./protocol";
import { useAssistantSyncRuntime } from "./useAssistantSyncRuntime";

const fixture = fixtureJson as unknown as {
  thread_snapshot: ThreadSnapshotResponse;
  book_overview: BookOverviewResponse;
};

const clone = <T,>(value: T): T => JSON.parse(JSON.stringify(value)) as T;

class HookStream {
  private done = false;
  private error: unknown = null;
  private notifiers = new Set<() => void>();

  end(): void {
    this.done = true;
    this.notify();
  }

  fail(error: unknown): void {
    this.error = error;
    this.done = true;
    this.notify();
  }

  private notify(): void {
    const callbacks = [...this.notifiers];
    this.notifiers.clear();
    for (const callback of callbacks) callback();
  }

  async *iterate(signal?: AbortSignal): AsyncGenerator<AssistantSyncFollowFrame> {
    for (;;) {
      if (signal?.aborted) {
        const error = new Error("aborted");
        error.name = "AbortError";
        throw error;
      }
      if (this.error) throw this.error;
      if (this.done) return;
      await new Promise<void>((resolve, reject) => {
        const onChange = () => {
          signal?.removeEventListener("abort", onAbort);
          resolve();
        };
        const onAbort = () => {
          this.notifiers.delete(onChange);
          reject(Object.assign(new Error("aborted"), { name: "AbortError" }));
        };
        this.notifiers.add(onChange);
        signal?.addEventListener("abort", onAbort, { once: true });
      });
    }
  }
}

class HookTransport implements AssistantSyncTransport {
  historyCalls: {
    novelId: string;
    threadKey: string;
    query?: { limit?: number; offset?: number };
  }[] = [];

  overviewCalls: { query?: BookOverviewQuery; signal?: AbortSignal }[] = [];
  snapshotCalls: { threadKey: string; query?: ThreadSnapshotQuery; signal?: AbortSignal }[] = [];
  datasetCalls: { query?: BookScopeDatasetQuery }[] = [];
  followCalls: {
    threadKey: string;
    query?: ThreadFollowQuery;
    signal?: AbortSignal;
    stream: HookStream;
  }[] = [];
  commandCalls: import("./assistantSyncTransport").AssistantSyncCommandEnvelope[] = [];

  async getThreadHistory(
    novelId: string,
    threadKey: string,
    query?: { limit?: number; offset?: number },
    _signal?: AbortSignal,
  ): Promise<ThreadHistoryResponse> {
    this.historyCalls.push({ novelId, threadKey, query });
    return {
      kind: "thread_history",
      sessions: [],
      page: {
        limit: query?.limit ?? 20,
        offset: query?.offset ?? 0,
        has_more: false,
        next_offset: null,
      },
    };
  }

  async getThreadSnapshot(
    _novelId: string,
    threadKey: string,
    query?: ThreadSnapshotQuery,
    signal?: AbortSignal,
  ): Promise<ThreadSnapshotResponse> {
    this.snapshotCalls.push({ threadKey, query, signal });
    return clone(fixture.thread_snapshot);
  }

  async getBookOverview(
    _novelId: string,
    query?: BookOverviewQuery,
    signal?: AbortSignal,
  ): Promise<BookOverviewResponse> {
    this.overviewCalls.push({ query, signal });
    return clone(fixture.book_overview);
  }

  async getSessionEvents(): Promise<never> {
    throw new Error("not used");
  }

  async getUserScopeEvents(_query?: EventsQuery): Promise<never> {
    throw new Error("not used");
  }

  async getBookScopeEvents(): Promise<never> {
    throw new Error("not used");
  }

  async getThreadScopeEvents(): Promise<never> {
    throw new Error("not used");
  }

  async getBookScopeDataset(
    _novelId: string,
    query?: BookScopeDatasetQuery,
  ): Promise<BookScopeDataset> {
    this.datasetCalls.push({ query });
    return {
      kind: "book_scope_dataset",
      user_id: "u1",
      novel_id: "n1",
      generated_at: "2026-12-15T09:00:00",
      limit: 100,
      scope_versions: { user: 2, book: 2, threads: { tab: 3, chat: 1 } },
      scopes: [],
      has_more: false,
      snapshot_required: false,
      reason: null,
    };
  }

  followThread(
    _novelId: string,
    threadKey: string,
    query?: ThreadFollowQuery,
    signal?: AbortSignal,
  ): AsyncGenerator<AssistantSyncFollowFrame> {
    const stream = new HookStream();
    this.followCalls.push({ threadKey, query, signal, stream });
    return stream.iterate(signal);
  }

  async postCommand(
    envelope: import("./assistantSyncTransport").AssistantSyncCommandEnvelope,
  ): Promise<CommandReceipt> {
    this.commandCalls.push(clone(envelope));
    return {
      ok: true,
      command_id: envelope.command_id ?? "cmd",
      request_id: envelope.request_id ?? null,
      command_type: envelope.command_type,
      type: envelope.command_type,
      user_id: "u1",
      scope: { novel_id: "n1", thread_key: "tab", session_id: "s-current" },
      novel_id: "n1",
      thread_key: "tab",
      session_id: "s-current",
      payload: envelope.payload ?? {},
      result: {},
      replayed: false,
      persisted: true,
      inbox_id: envelope.request_id ? `inbox-${envelope.request_id}` : null,
      run_id: null,
      message_id: null,
      assistant_message_id: null,
      status: "queued",
      status_reason: null,
      dispatch: null,
      outcome: "accepted",
      applied: true,
      mapping: {
        request_id: envelope.request_id ?? null,
        inbox_id: envelope.request_id ? `inbox-${envelope.request_id}` : null,
        run_id: null,
        message_id: null,
        assistant_message_id: null,
      },
    } as unknown as CommandReceipt;
  }

  async getCommand(): Promise<CommandReceipt> {
    throw new Error("not used");
  }

  async getRequestMapping(): Promise<RequestMappingDocument> {
    throw new Error("not used");
  }
}

function setup(): { transport: HookTransport; manager: AssistantSyncManager; runtime: AssistantSyncRuntime } {
  const transport = new HookTransport();
  const manager = new AssistantSyncManager({
    transport,
    bookRefreshIntervalMs: 60_000,
    retry: { baseDelayMs: 2, maxDelayMs: 4, jitterRatio: 0 },
  });
  return {
    transport,
    manager,
    runtime: { novelId: "n1", store: manager.store, manager },
  };
}

afterEach(() => {
  vi.restoreAllMocks();
  resetAssistantSyncRuntimes();
});

describe("useAssistantSyncRuntime", () => {
  it("订阅 book overview + thread follow，派生后台线程；默认 runId 停止与 submitInput", async () => {
    const { transport, manager, runtime } = setup();
    const { result, unmount } = renderHook(() =>
      useAssistantSyncRuntime({
        novelId: "n1",
        threadKey: "tab",
        enabled: true,
        runtime,
      }),
    );

    await waitFor(() => expect(result.current.backgroundThreads.length).toBe(2));
    await waitFor(() => expect(transport.followCalls.length).toBe(1));
    expect(transport.followCalls[0]!.threadKey).toBe("tab");
    expect(transport.followCalls[0]!.query?.after_seq).toBe(7);
    expect(result.current.activeRun?.id).toBe("run-1");
    const tabRow = result.current.backgroundThreads.find((row) => row.threadKey === "tab");
    expect(tabRow?.isCurrent).toBe(true);
    const chatRow = result.current.backgroundThreads.find((row) => row.threadKey === "chat");
    expect(chatRow?.pendingCount).toBe(1);
    expect(chatRow?.activeRun).toBeNull();

    await act(async () => {
      const receipt = await result.current.cancelRun();
      expect(receipt?.command_type).toBe("cancel_run");
    });
    expect(transport.commandCalls[0]!.command_type).toBe("cancel_run");
    expect(transport.commandCalls[0]!.payload).toEqual({ run_id: "run-1" });
    expect(transport.commandCalls[0]!.command_id).toBe("cancel_run-1");

    await act(async () => {
      const receipt = await result.current.submitInput({
        text: "排队一条",
        requestId: "req-hook",
        snapshot: { page: "chapter" },
      });
      expect(receipt.request_id).toBe("req-hook");
    });
    const submitted = transport.commandCalls[1]!;
    expect(submitted.command_type).toBe("submit_input");
    expect(submitted.payload).toMatchObject({
      novel_id: "n1",
      thread_key: "tab",
      session_id: "s-current",
      text: "排队一条",
      request_id: "req-hook",
      snapshot: { page: "chapter" },
    });
    expect(result.current.state.receipts["req-hook"]?.command_id).toBe(
      submitted.command_id,
    );

    const callsBeforeUnmount = transport.commandCalls.length;
    unmount();
    await waitFor(() => expect(transport.followCalls[0]!.signal?.aborted).toBe(true));
    // 卸载只断只读订阅，不追加 cancel_run，也不自动 dispose。
    await new Promise((resolve) => setTimeout(resolve, 15));
    expect(transport.commandCalls).toHaveLength(callsBeforeUnmount);
    expect(manager.getState().sessions["s-current"]?.run?.status).toBe("running");
    manager.dispose();
  });

  it("disabled 时不发任何网络请求，返回空 store/空后台线程", async () => {
    const { transport, manager, runtime } = setup();
    const { result, unmount } = renderHook(() =>
      useAssistantSyncRuntime({
        novelId: "n1",
        threadKey: "tab",
        enabled: false,
        runtime,
      }),
    );
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(result.current.enabled).toBe(false);
    expect(result.current.backgroundThreads).toEqual([]);
    expect(transport.overviewCalls).toHaveLength(0);
    expect(transport.snapshotCalls).toHaveLength(0);
    expect(transport.followCalls).toHaveLength(0);
    unmount();
    manager.dispose();
  });

  it("断线时 connection=reconnecting，store 的 run 不落终态；重连态不伪造 interrupted", async () => {
    const transport = new HookTransport();
    const manager = new AssistantSyncManager({
      transport,
      bookRefreshIntervalMs: 60_000,
      retry: { baseDelayMs: 60_000, maxDelayMs: 60_000, jitterRatio: 0 },
    });
    const runtime: AssistantSyncRuntime = {
      novelId: "n1",
      store: manager.store,
      manager,
    };
    const { result, unmount } = renderHook(() =>
      useAssistantSyncRuntime({
        novelId: "n1",
        threadKey: "tab",
        enabled: true,
        runtime,
      }),
    );
    await waitFor(() => expect(transport.followCalls.length).toBe(1));
    expect(result.current.connection).toBe("connected");
    expect(result.current.activeRun?.status).toBe("running");

    transport.followCalls[0]!.stream.fail(new Error("network gone"));
    await waitFor(() => expect(result.current.connection).toBe("reconnecting"));
    expect(result.current.activeRun?.status).toBe("running");
    expect(result.current.state.sessions["s-current"]?.lastTerminal).toBeNull();
    expect(
      (result.current.state.sessions["s-current"]?.messages ?? []).some(
        (message) =>
          message.role === "assistant" &&
          ["interrupted", "cancelled", "failed", "budget_exhausted"].includes(
            message.status,
          ),
      ),
    ).toBe(false);
    unmount();
    manager.dispose();
  });

  it("没有 threadKey 时只订阅书级 overview，不创建 follow", async () => {
    const { transport, manager, runtime } = setup();
    const { result, unmount } = renderHook(() =>
      useAssistantSyncRuntime({ novelId: "n1", enabled: true, runtime }),
    );
    await waitFor(() => expect(result.current.backgroundThreads.length).toBe(2));
    expect(transport.followCalls).toHaveLength(0);
    expect(transport.overviewCalls.length).toBeGreaterThanOrEqual(1);
    unmount();
    manager.dispose();
  });
});
