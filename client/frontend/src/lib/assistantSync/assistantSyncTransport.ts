/**
 * c-agent-client-sync 3.2：`/api/assistant/v2` 的 HTTP/SSE transport。
 *
 * 纯网络层，不含任何业务状态/重试循环（订阅管理器在 assistantSyncManager）：
 * - snapshot / overview / session events / scope events / book scope dataset 的 GET；
 * - follow 线程事件流的 fetch + SSE 解析（session_event / scope_event / transient /
 *   heartbeat / snapshot_required）；
 * - 统一命令 POST / 收据读取 / requestId 映射读取；
 * - 401 走既有 handleAuthExpiry，错误统一成 AssistantSyncHttpError（带
 *   status / code / retryable / details）。
 *
 * 关键边界：SSE 断开 = 只取消本次只读 fetch，**绝不**发送 cancel_run/stop；
 * 游标只由 durable 事件推进（transient 帧 cursor=null）；`event:` 与 JSON `kind`
 * 以 JSON 为准（后端两者同值，缺失时用 event 名兜底）。
 */

import { getToken } from "../auth";
import { getApiBaseUrl } from "../env";
import type {
  BookOverviewResponse,
  BookScopeDataset,
  CommandReceipt,
  CommandType,
  HeartbeatFrame,
  JsonObject,
  RequestMappingDocument,
  ScopeCursor,
  ScopeEventEnvelope,
  ScopeEventsPage,
  ScopeType,
  SessionCursor,
  SessionEventEnvelope,
  SessionEventsPage,
  SnapshotRequiredFrame,
  ThreadHistoryResponse,
  ThreadSnapshotResponse,
  TransientFrame,
} from "./protocol";

/** follow SSE 可以产生的一帧：durable 事件 / 暂态 / 心跳 / 快照过期。 */
export type AssistantSyncFollowFrame =
  | SessionEventEnvelope
  | ScopeEventEnvelope
  | TransientFrame
  | HeartbeatFrame
  | SnapshotRequiredFrame;

// ── 错误 ──────────────────────────────────────────────────────────────

export interface AssistantSyncHttpErrorInit {
  status: number;
  code?: string | null;
  details?: unknown;
  retryable?: boolean;
  cause?: unknown;
}

/** 传输层统一错误。`status=0` 表示网络/读流失败（不可判定 HTTP 状态）。 */
export class AssistantSyncHttpError extends Error {
  readonly status: number;
  readonly code: string | null;
  readonly details: unknown;
  readonly retryable: boolean;

  constructor(message: string, init: AssistantSyncHttpErrorInit) {
    super(message);
    this.name = "AssistantSyncHttpError";
    this.status = init.status;
    this.code = init.code ?? null;
    this.details = init.details ?? null;
    this.retryable =
      init.retryable ??
      (init.status === 0 ||
        init.status === 408 ||
        init.status === 425 ||
        init.status === 429 ||
        init.status >= 500);
    if (init.cause !== undefined) {
      (this as { cause?: unknown }).cause = init.cause;
    }
  }
}

export function isAssistantSyncAbortError(error: unknown): boolean {
  if (!error || typeof error !== "object") return false;
  return (error as { name?: unknown }).name === "AbortError";
}

/** 网络错误 / 可重试 HTTP 错误（不是 Abort、不是 4xx 业务拒绝）。 */
export function isRetryableAssistantSyncError(error: unknown): boolean {
  if (isAssistantSyncAbortError(error)) return false;
  if (error instanceof AssistantSyncHttpError) return error.retryable;
  // fetch 抛出的 TypeError、读流中断等没有 HTTP 状态的一律视作可重试。
  return true;
}

// ── SSE 解析 ──────────────────────────────────────────────────────────

export interface AssistantSyncSseMessage {
  event: string;
  data: string;
  id: string | null;
  retry: number | null;
}

/**
 * 增量 SSE 解析器：接受任意切分的文本 chunk，跨 chunk 拼行/拼帧；支持
 * CRLF/CR/LF、注释行（`: ping`）、多行 `data:`、`event:` / `id:` / `retry:`。
 * 空行派发一帧（`flush()` 处理结尾没有空行的最后一帧）。
 */
export class AssistantSyncSseParser {
  private buffer = "";
  private eventName = "";
  private dataLines: string[] = [];
  private id: string | null = null;
  private retry: number | null = null;

  push(chunk: string): AssistantSyncSseMessage[] {
    if (!chunk) return [];
    this.buffer += chunk;
    const out: AssistantSyncSseMessage[] = [];
    this.drain(out, false);
    return out;
  }

  flush(): AssistantSyncSseMessage[] {
    const out: AssistantSyncSseMessage[] = [];
    this.drain(out, true);
    if (this.buffer.length > 0) {
      const rest = this.buffer;
      this.buffer = "";
      this.consumeLine(rest, out);
    }
    this.dispatch(out);
    return out;
  }

  private drain(out: AssistantSyncSseMessage[], atEnd: boolean): void {
    for (;;) {
      const lf = this.buffer.indexOf("\n");
      const cr = this.buffer.indexOf("\r");
      if (lf === -1 && cr === -1) break;
      let line: string;
      let advance: number;
      if (cr !== -1 && (lf === -1 || cr < lf)) {
        // `\r` 在 buffer 末尾时可能是被切开的 `\r\n`：等下一个 chunk 再判。
        if (cr === this.buffer.length - 1 && !atEnd) break;
        const crlf = this.buffer[cr + 1] === "\n";
        line = this.buffer.slice(0, cr);
        advance = crlf ? cr + 2 : cr + 1;
      } else {
        line = this.buffer.slice(0, lf);
        advance = lf + 1;
      }
      this.buffer = this.buffer.slice(advance);
      this.consumeLine(line, out);
    }
  }

  private consumeLine(line: string, out: AssistantSyncSseMessage[]): void {
    if (line === "") {
      this.dispatch(out);
      return;
    }
    if (line.startsWith(":")) return; // comment / heartbeat
    const colon = line.indexOf(":");
    const field = colon === -1 ? line : line.slice(0, colon);
    let value = colon === -1 ? "" : line.slice(colon + 1);
    if (value.startsWith(" ")) value = value.slice(1);
    switch (field) {
      case "event":
        this.eventName = value;
        break;
      case "data":
        this.dataLines.push(value);
        break;
      case "id":
        this.id = value;
        break;
      case "retry": {
        const parsed = Number(value);
        if (Number.isFinite(parsed)) this.retry = parsed;
        break;
      }
      default:
        break;
    }
  }

  private dispatch(out: AssistantSyncSseMessage[]): void {
    if (this.dataLines.length > 0) {
      out.push({
        event: this.eventName || "message",
        data: this.dataLines.join("\n"),
        id: this.id,
        retry: this.retry,
      });
    }
    this.eventName = "";
    this.dataLines = [];
    this.id = null;
    this.retry = null;
  }
}

/**
 * 把一条 SSE message 的 data 解成帧：优先用 JSON 自带的 `kind`，缺失时用
 * `event:` 名兜底；`[DONE]` 与坏 JSON 返回 null（坏 JSON 通过 onError 上报）。
 */
export function parseAssistantSyncSseMessage(
  message: AssistantSyncSseMessage,
  onError?: (error: unknown, data: string) => void,
): AssistantSyncFollowFrame | null {
  const data = message.data.trim();
  if (data === "" || data === "[DONE]") return null;
  let parsed: unknown;
  try {
    parsed = JSON.parse(data);
  } catch (error) {
    onError?.(error, message.data);
    return null;
  }
  if (parsed === null || typeof parsed !== "object" || Array.isArray(parsed)) {
    onError?.(new Error("SSE data 不是 JSON 对象"), message.data);
    return null;
  }
  const record = parsed as Record<string, unknown>;
  if (record.kind === undefined && message.event && message.event !== "message") {
    record.kind = message.event;
  }
  return record as unknown as AssistantSyncFollowFrame;
}

// ── 查询参数类型 ──────────────────────────────────────────────────────

export interface ThreadSnapshotQuery {
  session_id?: string | null;
  limit?: number;
  message_limit?: number;
  messages_before_seq?: number;
  messages_after_seq?: number;
  artifact_limit?: number;
  approval_limit?: number;
  interaction_limit?: number;
  history_limit?: number;
  known_session_cursor?: SessionCursor | null;
  known_scope_versions?: Partial<Record<ScopeType, number>> | null;
}

export interface BookOverviewQuery {
  thread_limit?: number;
  known_scope_versions?: Partial<Record<ScopeType, number>> | null;
  known_thread_versions?: Record<string, number> | null;
}

export interface EventsQuery {
  after_seq?: number;
  limit?: number;
  include_transient?: boolean;
}

export interface BookScopeCursors {
  user?: number;
  book?: number;
  threads?: Record<string, number>;
}

export interface BookScopeDatasetQuery {
  cursors?: BookScopeCursors | null;
  limit?: number;
}

export interface ThreadFollowQuery {
  session_id?: string | null;
  after_seq?: number;
  scope_cursors?: Partial<Record<ScopeType, number>> | null;
  limit?: number;
  include_transient?: boolean;
}

export interface AssistantSyncCommandEnvelope {
  command_type: CommandType;
  payload?: JsonObject;
  command_id?: string;
  request_id?: string;
}

// ── transport 契约 ────────────────────────────────────────────────────

export interface ThreadHistoryQuery {
  limit?: number;
  offset?: number;
}

export interface AssistantSyncTransport {
  getThreadSnapshot(
    novelId: string,
    threadKey: string,
    query?: ThreadSnapshotQuery,
    signal?: AbortSignal,
  ): Promise<ThreadSnapshotResponse>;
  getThreadHistory(
    novelId: string,
    threadKey: string,
    query?: ThreadHistoryQuery,
    signal?: AbortSignal,
  ): Promise<ThreadHistoryResponse>;
  getBookOverview(
    novelId: string,
    query?: BookOverviewQuery,
    signal?: AbortSignal,
  ): Promise<BookOverviewResponse>;
  getSessionEvents(
    sessionId: string,
    query?: EventsQuery,
    signal?: AbortSignal,
  ): Promise<SessionEventsPage>;
  getUserScopeEvents(
    query?: EventsQuery,
    signal?: AbortSignal,
  ): Promise<ScopeEventsPage>;
  getBookScopeEvents(
    novelId: string,
    query?: EventsQuery,
    signal?: AbortSignal,
  ): Promise<ScopeEventsPage>;
  getThreadScopeEvents(
    novelId: string,
    threadKey: string,
    query?: EventsQuery,
    signal?: AbortSignal,
  ): Promise<ScopeEventsPage>;
  getBookScopeDataset(
    novelId: string,
    query?: BookScopeDatasetQuery,
    signal?: AbortSignal,
  ): Promise<BookScopeDataset>;
  /** SSE：异步迭代帧。abort 只结束这次只读订阅，不产生任何服务端写。 */
  followThread(
    novelId: string,
    threadKey: string,
    query?: ThreadFollowQuery,
    signal?: AbortSignal,
  ): AsyncGenerator<AssistantSyncFollowFrame, void, void>;
  postCommand(
    envelope: AssistantSyncCommandEnvelope,
    signal?: AbortSignal,
  ): Promise<CommandReceipt>;
  getCommand(commandId: string, signal?: AbortSignal): Promise<CommandReceipt>;
  getRequestMapping(
    requestId: string,
    signal?: AbortSignal,
  ): Promise<RequestMappingDocument>;
}

export interface AssistantSyncTransportOptions {
  /** API 源（不含 /api），默认 getApiBaseUrl()；测试可传 "http://test"。 */
  baseUrl?: string;
  fetchImpl?: typeof fetch;
  getToken?: () => string | null;
  onAuthExpiry?: () => void;
  onSseParseError?: (error: unknown, data: string) => void;
}

/**
 * 401 的默认出口复用既有 handleAuthExpiry，但用动态 import：部分组件测试会
 * mock `@/lib/api` 且不带这个导出，静态 import 会在模块加载期直接炸测试。
 */
async function defaultAuthExpiry(): Promise<void> {
  try {
    const api = await import("../api");
    const handler = (api as { handleAuthExpiry?: () => void }).handleAuthExpiry;
    handler?.();
  } catch {
    /* 认证出口缺失（测试 mock / 首屏异常）不覆盖 401 错误本身 */
  }
}

function buildQuery(query?: Record<string, unknown>): string {
  if (!query) return "";
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(query)) {
    if (value === undefined || value === null) continue;
    params.set(key, typeof value === "object" ? JSON.stringify(value) : String(value));
  }
  const text = params.toString();
  return text ? `?${text}` : "";
}

function errorMessageOf(body: unknown, fallback: string): string {
  if (body && typeof body === "object") {
    const record = body as Record<string, unknown>;
    const candidates = [record.message, record.detail, record.error];
    for (const candidate of candidates) {
      if (typeof candidate === "string" && candidate.trim()) return candidate;
      if (candidate && typeof candidate === "object") {
        const nested = (candidate as Record<string, unknown>).message;
        if (typeof nested === "string" && nested.trim()) return nested;
      }
    }
  }
  return fallback;
}

function buildHttpError(
  status: number,
  statusText: string,
  body: unknown,
): AssistantSyncHttpError {
  const record =
    body && typeof body === "object" ? (body as Record<string, unknown>) : {};
  const code = typeof record.code === "string" ? record.code : null;
  const message =
    status === 401
      ? "登录状态已失效，请重新登录"
      : errorMessageOf(body, statusText || `助手同步请求失败（HTTP ${status}）`);
  const retryable =
    typeof record.retryable === "boolean"
      ? record.retryable
      : status === 408 || status === 425 || status === 429 || status >= 500;
  return new AssistantSyncHttpError(message, {
    status,
    code,
    details: record.details,
    retryable,
  });
}

/**
 * fetch 版 transport 工厂。每次请求实时取 token（登录态刷新后无需重建）。
 */
export function createAssistantSyncTransport(
  options: AssistantSyncTransportOptions = {},
): AssistantSyncTransport {
  const fetchImpl: typeof fetch =
    options.fetchImpl ?? ((...args) => globalThis.fetch(...args));
  const tokenGetter = options.getToken ?? getToken;
  const onAuthExpiry =
    options.onAuthExpiry ?? (() => void defaultAuthExpiry());
  const onSseParseError = options.onSseParseError;

  function apiUrl(path: string, query?: Record<string, unknown>): string {
    const base = (options.baseUrl ?? getApiBaseUrl()).replace(/\/+$/, "");
    return `${base}/api/assistant/v2${path}${buildQuery(query)}`;
  }

  function headers(hasBody: boolean, accept?: string): Record<string, string> {
    const token = tokenGetter();
    return {
      ...(hasBody ? { "Content-Type": "application/json" } : {}),
      ...(accept ? { Accept: accept } : {}),
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    };
  }

  async function toError(response: Response): Promise<AssistantSyncHttpError> {
    if (response.status === 401) onAuthExpiry();
    let body: unknown = null;
    try {
      body = await response.json();
    } catch {
      /* 无 JSON body（网关 HTML 等）——按状态码给出兜底文案 */
    }
    return buildHttpError(response.status, response.statusText ?? "", body);
  }

  async function requestJson<T>(
    path: string,
    query?: Record<string, unknown>,
    init?: { method?: string; body?: unknown; signal?: AbortSignal; accept?: string },
  ): Promise<T> {
    const hasBody = init?.body !== undefined;
    const response = await fetchImpl(apiUrl(path, query), {
      method: init?.method ?? "GET",
      headers: headers(hasBody, init?.accept),
      body: hasBody ? JSON.stringify(init?.body) : undefined,
      signal: init?.signal,
    });
    if (!response.ok) throw await toError(response);
    if (response.status === 204) return undefined as T;
    return (await response.json()) as T;
  }

  const transport: AssistantSyncTransport = {
    getThreadSnapshot(novelId, threadKey, query, signal) {
      return requestJson<ThreadSnapshotResponse>(
        `/books/${encodeURIComponent(novelId)}/threads/${encodeURIComponent(threadKey)}/snapshot`,
        query as Record<string, unknown> | undefined,
        { signal },
      );
    },
    getThreadHistory(novelId, threadKey, query, signal) {
      return requestJson<ThreadHistoryResponse>(
        `/books/${encodeURIComponent(novelId)}/threads/${encodeURIComponent(threadKey)}/history`,
        query as Record<string, unknown> | undefined,
        { signal },
      );
    },
    getBookOverview(novelId, query, signal) {
      return requestJson<BookOverviewResponse>(
        `/books/${encodeURIComponent(novelId)}/overview`,
        query as Record<string, unknown> | undefined,
        { signal },
      );
    },
    getSessionEvents(sessionId, query, signal) {
      return requestJson<SessionEventsPage>(
        `/sessions/${encodeURIComponent(sessionId)}/events`,
        query as Record<string, unknown> | undefined,
        { signal },
      );
    },
    getUserScopeEvents(query, signal) {
      return requestJson<ScopeEventsPage>(
        "/scopes/user/events",
        query as Record<string, unknown> | undefined,
        { signal },
      );
    },
    getBookScopeEvents(novelId, query, signal) {
      return requestJson<ScopeEventsPage>(
        `/books/${encodeURIComponent(novelId)}/scopes/book/events`,
        query as Record<string, unknown> | undefined,
        { signal },
      );
    },
    getThreadScopeEvents(novelId, threadKey, query, signal) {
      return requestJson<ScopeEventsPage>(
        `/books/${encodeURIComponent(novelId)}/scopes/thread/${encodeURIComponent(threadKey)}/events`,
        query as Record<string, unknown> | undefined,
        { signal },
      );
    },
    getBookScopeDataset(novelId, query, signal) {
      return requestJson<BookScopeDataset>(
        `/books/${encodeURIComponent(novelId)}/scopes/events`,
        query as Record<string, unknown> | undefined,
        { signal },
      );
    },
    async *followThread(novelId, threadKey, query, signal) {
      const response = await fetchImpl(
        apiUrl(
          `/books/${encodeURIComponent(novelId)}/threads/${encodeURIComponent(threadKey)}/follow`,
          query as Record<string, unknown> | undefined,
        ),
        {
          method: "GET",
          headers: headers(false, "text/event-stream"),
          signal,
        },
      );
      if (!response.ok) throw await toError(response);
      const reader = response.body?.getReader();
      if (!reader) {
        throw new AssistantSyncHttpError("无法读取事件流", { status: 0, retryable: true });
      }
      const decoder = new TextDecoder();
      const parser = new AssistantSyncSseParser();
      let finished = false;
      try {
        for (;;) {
          const { done, value } = await reader.read();
          if (value) {
            for (const message of parser.push(decoder.decode(value, { stream: true }))) {
              const frame = parseAssistantSyncSseMessage(message, onSseParseError);
              if (frame) yield frame;
            }
          }
          if (done) {
            for (const message of parser.push(decoder.decode())) {
              const frame = parseAssistantSyncSseMessage(message, onSseParseError);
              if (frame) yield frame;
            }
            for (const message of parser.flush()) {
              const frame = parseAssistantSyncSseMessage(message, onSseParseError);
              if (frame) yield frame;
            }
            finished = true;
            break;
          }
        }
      } finally {
        if (!finished) {
          // 消费方 break / abort：只取消这次只读读流，绝无写请求。
          try {
            await reader.cancel();
          } catch {
            /* ignore */
          }
        }
        try {
          reader.releaseLock();
        } catch {
          /* ignore */
        }
      }
    },
    postCommand(envelope, signal) {
      return requestJson<CommandReceipt>("/commands", undefined, {
        method: "POST",
        body: envelope,
        signal,
      });
    },
    getCommand(commandId, signal) {
      return requestJson<CommandReceipt>(
        `/commands/${encodeURIComponent(commandId)}`,
        undefined,
        { signal },
      );
    },
    getRequestMapping(requestId, signal) {
      return requestJson<RequestMappingDocument>(
        `/requests/${encodeURIComponent(requestId)}`,
        undefined,
        { signal },
      );
    },
  };

  return transport;
}

/** 默认单例（未显式注入 transport 时使用；token 每次请求实时读取）。 */
export const assistantSyncTransport: AssistantSyncTransport =
  createAssistantSyncTransport();
