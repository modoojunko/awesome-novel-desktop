/**
 * c-agent-client-sync 3.2：transport 单测。
 * 覆盖：SSE 解析（切块/多行/CRLF/注释/尾帧）、follow 帧类型、URL/鉴权/查询编码、
 * 错误映射、abort 只断只读流不产生写请求。
 */

// @vitest-environment jsdom
import { describe, expect, it, vi } from "vitest";
import fixtureJson from "./__fixtures__/assistant_sync_contract.json";
import {
  AssistantSyncHttpError,
  AssistantSyncSseParser,
  createAssistantSyncTransport,
  isRetryableAssistantSyncError,
  parseAssistantSyncSseMessage,
  type AssistantSyncTransport,
} from "./assistantSyncTransport";
import type {
  CommandReceipt,
  HeartbeatFrame,
  SessionEventEnvelope,
  SnapshotRequiredFrame,
  TransientFrame,
} from "./protocol";

const fixture = fixtureJson as unknown as {
  thread_snapshot: unknown;
  book_overview: unknown;
  session_events: SessionEventEnvelope[];
  scope_events: unknown[];
};

function fakeResponse(body: unknown, status = 200, statusText = ""): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    statusText,
    json: async () => body,
  } as unknown as Response;
}

function recordingFetch(
  handler: (url: string, init?: RequestInit) => Response | Promise<Response>,
): { fetchImpl: typeof fetch; calls: { url: string; init?: RequestInit }[] } {
  const calls: { url: string; init?: RequestInit }[] = [];
  const fetchImpl = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const url =
      typeof input === "string"
        ? input
        : input instanceof URL
          ? input.toString()
          : input.url;
    calls.push({ url, init });
    return handler(url, init);
  }) as unknown as typeof fetch;
  return { fetchImpl, calls };
}

function streamResponse(chunks: string[], signal?: AbortSignal): Response {
  const encoder = new TextEncoder();
  let index = 0;
  return {
    ok: true,
    status: 200,
    statusText: "OK",
    body: {
      getReader() {
        return {
          async read() {
            if (signal?.aborted) {
              const error = new Error("aborted");
              error.name = "AbortError";
              throw error;
            }
            if (index >= chunks.length) return { done: true, value: undefined };
            const value = encoder.encode(chunks[index] ?? "");
            index += 1;
            return { done: false, value };
          },
          async cancel() {
            /* noop */
          },
          releaseLock() {
            /* noop */
          },
        };
      },
    },
  } as unknown as Response;
}

function headerOf(init: RequestInit | undefined, name: string): string | undefined {
  const headers = (init?.headers ?? {}) as Record<string, string>;
  return headers[name];
}

describe("AssistantSyncSseParser", () => {
  it("跨 chunk 拼帧、支持 CRLF/多行 data/注释、flush 尾帧", () => {
    const parser = new AssistantSyncSseParser();
    const out = [];
    out.push(...parser.push(": ping\n\nevent: heartbeat\r\ndata: {\"kind\":\"heartbeat\",\r\n"));
    out.push(
      ...parser.push(
        "data: \"latest_seq\":1}\r\n\r\nevent: session_event\ndata: {\"session_seq\":1}\n\n",
      ),
    );
    out.push(...parser.push("event: transient\ndata: {\"kind\":\"transient\","));
    out.push(...parser.push("\"seq\":1}"));
    expect(out).toHaveLength(2);
    expect(out[0]!.event).toBe("heartbeat");
    expect(JSON.parse(out[0]!.data)).toEqual({ kind: "heartbeat", latest_seq: 1 });
    expect(out[1]!.event).toBe("session_event");
    // 最后一行不完整（没换行）→ flush 时作为一行再派发
    const rest = parser.flush();
    expect(rest).toHaveLength(1);
    expect(rest[0]!.event).toBe("transient");
    expect(JSON.parse(rest[0]!.data)).toEqual({ kind: "transient", seq: 1 });
  });

  it("空行才派发；无空行的结尾帧在 flush 前不产出", () => {
    const parser = new AssistantSyncSseParser();
    expect(
      parser.push("event: snapshot_required\ndata: {\"kind\":\"snapshot_required\"}\n"),
    ).toEqual([]);
    const flushed = parser.flush();
    expect(flushed).toHaveLength(1);
    expect(flushed[0]!.event).toBe("snapshot_required");
  });

  it("\\r\\n 被 chunk 切开时不误派发空帧", () => {
    const parser = new AssistantSyncSseParser();
    const out = [];
    out.push(...parser.push("event: heartbeat\r"));
    out.push(...parser.push("\ndata: {\"kind\":\"heartbeat\"}\r\n\r\n"));
    expect(out).toHaveLength(1);
    expect(out[0]!.event).toBe("heartbeat");
  });
});

describe("parseAssistantSyncSseMessage", () => {
  it("JSON kind 优先；缺失时用 event 名兜底；[DONE]/坏 JSON 返回 null", () => {
    const noKind = parseAssistantSyncSseMessage({
      event: "heartbeat",
      data: "{\"latest_seq\":2}",
      id: null,
      retry: null,
    });
    expect(noKind?.kind).toBe("heartbeat");

    const explicit = parseAssistantSyncSseMessage({
      event: "wrong_name",
      data: "{\"kind\":\"transient\",\"seq\":3}",
      id: null,
      retry: null,
    });
    expect(explicit?.kind).toBe("transient");

    expect(
      parseAssistantSyncSseMessage({ event: "message", data: "[DONE]", id: null, retry: null }),
    ).toBeNull();

    const onError = vi.fn();
    expect(
      parseAssistantSyncSseMessage(
        { event: "message", data: "{not json", id: null, retry: null },
        onError,
      ),
    ).toBeNull();
    expect(onError).toHaveBeenCalledTimes(1);
    expect(
      parseAssistantSyncSseMessage(
        { event: "message", data: "[1,2]", id: null, retry: null },
        onError,
      ),
    ).toBeNull();
  });
});

describe("createAssistantSyncTransport —— 读接口", () => {
  const base = { baseUrl: "http://test", getToken: () => "tok", onAuthExpiry: () => {} };

  it("snapshot 查询参数/鉴权/JSON 解析", async () => {
    const rec = recordingFetch(() => fakeResponse(fixture.thread_snapshot));
    const transport: AssistantSyncTransport = createAssistantSyncTransport({
      ...base,
      fetchImpl: rec.fetchImpl,
    });
    const result = await transport.getThreadSnapshot("n 1", "th read", {
      session_id: "s1",
      limit: 5,
      known_scope_versions: { user: 2, book: 3, thread: 4 },
    });
    expect(result).toEqual(fixture.thread_snapshot);
    expect(rec.calls).toHaveLength(1);
    const url = new URL(rec.calls[0]!.url);
    expect(url.pathname).toBe("/api/assistant/v2/books/n%201/threads/th%20read/snapshot");
    expect(url.searchParams.get("session_id")).toBe("s1");
    expect(url.searchParams.get("limit")).toBe("5");
    expect(url.searchParams.get("known_scope_versions")).toBe(
      JSON.stringify({ user: 2, book: 3, thread: 4 }),
    );
    expect(headerOf(rec.calls[0]!.init, "Authorization")).toBe("Bearer tok");
    expect(rec.calls[0]!.init?.method).toBe("GET");
  });

  it("thread history GET：按 limit/offset 分页并原样返回 thread_history 读模型", async () => {
    const body = {
      kind: "thread_history",
      sessions: [
        {
          session_id: "s-old",
          title: "旧对话",
          created_at: "2026-12-14T08:00:00",
          updated_at: "2026-12-14T09:30:00",
          archived_at: "2026-12-14T10:00:00",
          is_current: false,
        },
      ],
      page: { limit: 10, offset: 10, has_more: true, next_offset: 20 },
    };
    const rec = recordingFetch(() => fakeResponse(body));
    const transport = createAssistantSyncTransport({ ...base, fetchImpl: rec.fetchImpl });
    const result = await transport.getThreadHistory("n 1", "th read", {
      limit: 10,
      offset: 10,
    });
    expect(result).toEqual(body);
    expect(rec.calls).toHaveLength(1);
    const url = new URL(rec.calls[0]!.url);
    expect(url.pathname).toBe(
      "/api/assistant/v2/books/n%201/threads/th%20read/history",
    );
    expect(url.searchParams.get("limit")).toBe("10");
    expect(url.searchParams.get("offset")).toBe("10");
    expect(rec.calls[0]!.init?.method).toBe("GET");
    expect(headerOf(rec.calls[0]!.init, "Authorization")).toBe("Bearer tok");
  });

  it("overview / session events / scopes / dataset 路径与 JSON 游标编码", async () => {
    const rec = recordingFetch((url) => {
      if (url.includes("/overview")) return fakeResponse(fixture.book_overview);
      return fakeResponse({ kind: "scope_events", events: [] });
    });
    const transport = createAssistantSyncTransport({ ...base, fetchImpl: rec.fetchImpl });

    await transport.getBookOverview("n1", { thread_limit: 20 });
    await transport.getSessionEvents("s1", { after_seq: 7, limit: 100 });
    await transport.getUserScopeEvents({ after_seq: 2 });
    await transport.getBookScopeEvents("n1", { after_seq: 3 });
    await transport.getThreadScopeEvents("n1", "tab", { after_seq: 4 });
    await transport.getBookScopeDataset("n1", {
      cursors: { user: 1, book: 2, threads: { tab: 3 } },
      limit: 10,
    });

    const paths = rec.calls.map((call) => new URL(call.url).pathname);
    expect(paths).toEqual([
      "/api/assistant/v2/books/n1/overview",
      "/api/assistant/v2/sessions/s1/events",
      "/api/assistant/v2/scopes/user/events",
      "/api/assistant/v2/books/n1/scopes/book/events",
      "/api/assistant/v2/books/n1/scopes/thread/tab/events",
      "/api/assistant/v2/books/n1/scopes/events",
    ]);
    const datasetUrl = new URL(rec.calls[5]!.url);
    expect(datasetUrl.searchParams.get("cursors")).toBe(
      JSON.stringify({ user: 1, book: 2, threads: { tab: 3 } }),
    );
    expect(datasetUrl.searchParams.get("limit")).toBe("10");
  });

  it("命令 POST 带 command_id/request_id/command_type/payload；request 映射 GET", async () => {
    const receipt = {
      ok: true,
      command_id: "c1",
      request_id: "r1",
      command_type: "submit_input",
      type: "submit_input",
    } as unknown as CommandReceipt;
    const rec = recordingFetch((url) =>
      url.includes("/requests/") ? fakeResponse({ ok: true, request_id: "r1" }) : fakeResponse(receipt),
    );
    const transport = createAssistantSyncTransport({ ...base, fetchImpl: rec.fetchImpl });

    await transport.postCommand({
      command_type: "submit_input",
      command_id: "c1",
      request_id: "r1",
      payload: { novel_id: "n1", thread_key: "tab", text: "hi", request_id: "r1" },
    });
    expect(rec.calls[0]!.url).toBe("http://test/api/assistant/v2/commands");
    expect(rec.calls[0]!.init?.method).toBe("POST");
    expect(headerOf(rec.calls[0]!.init, "Content-Type")).toBe("application/json");
    expect(JSON.parse(String(rec.calls[0]!.init?.body))).toEqual({
      command_type: "submit_input",
      command_id: "c1",
      request_id: "r1",
      payload: { novel_id: "n1", thread_key: "tab", text: "hi", request_id: "r1" },
    });
    await transport.getRequestMapping("r 1");
    expect(new URL(rec.calls[1]!.url).pathname).toBe("/api/assistant/v2/requests/r%201");
  });
});

describe("createAssistantSyncTransport —— 错误映射", () => {
  const base = { baseUrl: "http://test", getToken: () => "tok" };

  it("409/503 映射为带 code/retryable/details 的 AssistantSyncHttpError", async () => {
    const rec = recordingFetch(() => fakeResponse(
      {
        ok: false,
        code: "command_conflict",
        message: "命令 id 已用于不同命令",
        details: { command_id: "c1" },
        retryable: false,
      },
      409,
      "Conflict",
    ));
    const transport = createAssistantSyncTransport({ ...base, fetchImpl: rec.fetchImpl, onAuthExpiry: () => {} });
    await expect(transport.postCommand({ command_type: "cancel_run", payload: { run_id: "r" } }))
      .rejects.toMatchObject({
        status: 409,
        code: "command_conflict",
        retryable: false,
        details: { command_id: "c1" },
      });

    const rec503 = recordingFetch(() => fakeResponse(
      { message: "later", retryable: true },
      503,
      "Service Unavailable",
    ));
    const transport503 = createAssistantSyncTransport({ ...base, fetchImpl: rec503.fetchImpl, onAuthExpiry: () => {} });
    let error: unknown;
    try {
      await transport503.getBookOverview("n1");
    } catch (caught) {
      error = caught;
    }
    expect(error).toBeInstanceOf(AssistantSyncHttpError);
    expect(isRetryableAssistantSyncError(error)).toBe(true);
    expect(isRetryableAssistantSyncError({ name: "AbortError" })).toBe(false);
    expect(isRetryableAssistantSyncError(new TypeError("network"))).toBe(true);
  });

  it("401 调 onAuthExpiry 且错误文案统一；无 body 的 404 用 statusText 兜底", async () => {
    const onAuthExpiry = vi.fn();
    const rec401 = recordingFetch(() => fakeResponse(null, 401, "Unauthorized"));
    const t401 = createAssistantSyncTransport({ ...base, fetchImpl: rec401.fetchImpl, onAuthExpiry });
    await expect(t401.getBookOverview("n1")).rejects.toMatchObject({
      status: 401,
      message: "登录状态已失效，请重新登录",
    });
    expect(onAuthExpiry).toHaveBeenCalledTimes(1);

    const rec404 = recordingFetch(() => fakeResponse(null, 404, "Not Found"));
    const t404 = createAssistantSyncTransport({ ...base, fetchImpl: rec404.fetchImpl, onAuthExpiry: () => {} });
    await expect(t404.getThreadSnapshot("n1", "tab")).rejects.toMatchObject({
      status: 404,
      message: "Not Found",
    });
  });
});

describe("createAssistantSyncTransport —— follow SSE", () => {
  const base = {
    baseUrl: "http://test",
    getToken: () => "tok",
    onAuthExpiry: () => {},
  };

  function framesForTest(): {
    session: SessionEventEnvelope;
    transient: TransientFrame;
    heartbeat: HeartbeatFrame;
    required: SnapshotRequiredFrame;
  } {
    const session = fixture.session_events[0]!;
    const transient: TransientFrame = {
      kind: "transient",
      type: "assistant.text_delta",
      phase: "text",
      session_id: session.session_id,
      run_id: "run-1",
      attempt_id: "att-1",
      message_id: null,
      seq: 1,
      offset: 0,
      payload: { text: "he" },
      durable: false,
      cursor: null,
      created_at: "2026-12-15T09:00:01",
      user_id: "u1",
      novel_id: "n1",
      thread_key: "tab",
    };
    const heartbeat: HeartbeatFrame = {
      kind: "heartbeat",
      channel: "thread_follow",
      user_id: "u1",
      novel_id: "n1",
      thread_key: "tab",
      session_id: session.session_id,
      session_seq: session.session_seq,
      cursor: null,
      latest_seq: session.session_seq,
      run_id: "run-1",
      run_status: "running",
      run: null,
      queue_state: "queued",
      queue_reason: null,
      scope_cursors: {},
      heartbeat_interval_seconds: 15,
      generated_at: "2026-12-15T09:00:02",
    };
    const required: SnapshotRequiredFrame = {
      kind: "snapshot_required",
      reason: "session_cursor_stale",
      generated_at: "2026-12-15T09:00:03",
      session_id: session.session_id,
      after_seq: 7,
      latest_seq: 100,
      cursor: { session_id: session.session_id, session_seq: 7 },
    };
    return { session, transient, heartbeat, required };
  }

  it("按 URL 游标/鉴权请求并逐帧产出 session/transient/heartbeat/snapshot_required（含尾帧）", async () => {
    const f = framesForTest();
    const encode = (frame: { kind: string }) =>
      `event: ${frame.kind}\ndata: ${JSON.stringify(frame)}\n\n`;
    let wire = encode(f.session) + encode(f.transient) + encode(f.heartbeat);
    wire += `event: snapshot_required\ndata: ${JSON.stringify(f.required)}\n`; // 无结尾空行 → flush
    // 任意切块（包括把 JSON 与 event 行切断）
    const chunks: string[] = [];
    for (let i = 0; i < wire.length; i += 17) chunks.push(wire.slice(i, i + 17));
    const rec = recordingFetch((_url, init) => streamResponse(chunks, init?.signal as AbortSignal | undefined));
    const transport = createAssistantSyncTransport({ ...base, fetchImpl: rec.fetchImpl });

    const got: string[] = [];
    for await (const frame of transport.followThread(
      "n1",
      "tab",
      {
        session_id: "s-current",
        after_seq: 7,
        scope_cursors: { user: 2, book: 2, thread: 3 },
        include_transient: true,
      },
    )) {
      got.push(frame.kind);
      if (frame.kind === "snapshot_required") expect(frame.reason).toBe("session_cursor_stale");
    }
    expect(got).toEqual(["session_event", "transient", "heartbeat", "snapshot_required"]);

    const url = new URL(rec.calls[0]!.url);
    expect(url.pathname).toBe("/api/assistant/v2/books/n1/threads/tab/follow");
    expect(url.searchParams.get("session_id")).toBe("s-current");
    expect(url.searchParams.get("after_seq")).toBe("7");
    expect(url.searchParams.get("scope_cursors")).toBe(
      JSON.stringify({ user: 2, book: 2, thread: 3 }),
    );
    expect(url.searchParams.get("include_transient")).toBe("true");
    expect(headerOf(rec.calls[0]!.init, "Accept")).toBe("text/event-stream");
    expect(rec.calls).toHaveLength(1);
  });

  it("坏 JSON 帧上报 onSseParseError 并被跳过，不影响后续帧", async () => {
    const f = framesForTest();
    const onSseParseError = vi.fn();
    const wire =
      `event: session_event\ndata: {broken\n\n` +
      `event: heartbeat\ndata: ${JSON.stringify(f.heartbeat)}\n\n`;
    const rec = recordingFetch(() => streamResponse([wire]));
    const transport = createAssistantSyncTransport({
      ...base,
      fetchImpl: rec.fetchImpl,
      onSseParseError,
    });
    const kinds: string[] = [];
    for await (const frame of transport.followThread("n1", "tab")) kinds.push(frame.kind);
    expect(kinds).toEqual(["heartbeat"]);
    expect(onSseParseError).toHaveBeenCalledTimes(1);
  });

  it("abort 中断 follow 只结束这次只读请求：不产生任何写请求（无 commands POST）", async () => {
    const f = framesForTest();
    const controller = new AbortController();
    let readCalls = 0;
    const chunk = `event: session_event\ndata: ${JSON.stringify(f.session)}\n\n`;
    const rec = recordingFetch(() => {
      return {
        ok: true,
        status: 200,
        statusText: "OK",
        body: {
          getReader() {
            return {
              async read() {
                readCalls += 1;
                if (readCalls === 1) {
                  return { done: false, value: new TextEncoder().encode(chunk) };
                }
                const abortError = () => {
                  const error = new Error("aborted");
                  error.name = "AbortError";
                  return error;
                };
                if (controller.signal.aborted) throw abortError();
                return new Promise((_resolve, reject) => {
                  controller.signal.addEventListener(
                    "abort",
                    () => reject(abortError()),
                    { once: true },
                  );
                });
              },
              async cancel() {
                /* noop */
              },
              releaseLock() {
                /* noop */
              },
            };
          },
        },
      } as unknown as Response;
    });
    const transport = createAssistantSyncTransport({ ...base, fetchImpl: rec.fetchImpl });
    const iterator = transport.followThread(
      "n1",
      "tab",
      { session_id: f.session.session_id, after_seq: 7 },
      controller.signal,
    );
    const first = await iterator.next();
    expect(first.value?.kind).toBe("session_event");
    controller.abort();
    await expect(iterator.next()).rejects.toMatchObject({ name: "AbortError" });
    expect(rec.calls).toHaveLength(1);
    expect(rec.calls.every((call) => !call.url.endsWith("/commands"))).toBe(true);
  });
});
