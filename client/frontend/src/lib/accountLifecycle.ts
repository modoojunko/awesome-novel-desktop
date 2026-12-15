/**
 * c-agent-client-sync 3.9：本地后端账号生命周期（account/logout|switch、
 * deleted 清理、cleanup/cleanup-retry、ack）的请求封装。
 *
 * 边界：
 * - 只发请求，不自行清凭据/清助手数据；只把服务端响应如实返回给上层。
 * - 所有请求都走 quiet，不让 HTTP 401 触发全局 handleAuthExpiry（失败不得提前
 *   清凭据，尤其是 logout/switch 失败时；deleted 只认显式持久信号）。
 * - command_id 由调用方稳定派生（logout/switch 重试复用同一 id；cleanup/retry
 *   每次新尝试用新 id；后端以 state 幂等）。
 */

/**
 * 动态取 request：大量既有测试只 mock 了 api 对象（无 request 导出）；静态 named
 * import 会在模块加载期报 "No request export is defined on mock"。运行时才取，
 * mock 缺导出时由调用方 catch 当不可达处理（不推断 deleted、不清凭据）。
 */
async function apiRequest<T>(
  path: string,
  options?: {
    method?: string;
    body?: string;
    quiet?: boolean;
  },
): Promise<T> {
  const apiModule = await import("@/lib/api");
  const request = (apiModule as { request?: typeof import("@/lib/api").request })
    .request;
  if (typeof request !== "function") {
    throw new Error("账号服务暂不可用，请稍后重试。");
  }
  return request(path, options) as Promise<T>;
}

export type AccountCleanupStatus = "pending" | "failed" | "done";

/** `/auth/account/state`、`/states` 和 cleanup 响应里共用的最小状态视图。 */
export interface AccountCleanupStateView {
  user_id: string;
  deleted: boolean;
  deleted_at?: string | null;
  cleanup_status?: AccountCleanupStatus | null;
  cleanup_attempts?: number;
  last_error?: string | null;
  signal_version?: number;
  needs_cleanup?: boolean;
  cleanup_done?: boolean;
  updated_at?: string | null;
}

export interface AccountStateResponse {
  ok?: boolean;
  user_id?: string | null;
  account_state?: AccountCleanupStateView | null;
  accounts?: AccountCleanupStateView[];
  count?: number;
  deleted?: boolean;
  deleted_at?: string | null;
  cleanup_status?: AccountCleanupStatus | null;
  cleanup_attempts?: number;
  last_error?: string | null;
  signal_version?: number;
  needs_cleanup?: boolean;
  cleanup_done?: boolean;
}

export interface AccountExitResponse extends AccountStateResponse {
  ok: boolean;
  command_id?: string;
  outcome?: string;
  replayed?: boolean;
  applied?: boolean;
  result?: Record<string, unknown>;
}

export interface AccountCleanupResponse extends AccountStateResponse {
  ok: boolean;
  action?: string;
  failed?: boolean;
  error?: string | null;
  performed?: boolean;
  cleanup_done?: boolean;
  needs_cleanup?: boolean;
  account_state?: AccountCleanupStateView | null;
  deleted_counts?: Record<string, number>;
}

export interface AccountCleanupAck {
  user_id: string;
  deleted: boolean;
  cleanup_status: string;
  signal_version: number;
  deleted_at: string | null;
}

export interface AccountCleanupAckResponse {
  ok: boolean;
  user_id: string;
  ack: AccountCleanupAck | null;
  account_state?: AccountCleanupStateView | null;
  cleanup_status?: AccountCleanupStatus | null;
  cleanup_done?: boolean;
  needs_cleanup?: boolean;
}

export type AccountExitKind = "logout" | "switch";
export type AccountCleanupKind = "cleanup" | "cleanup_retry";

function randomSuffix(): string {
  const cryptoObj = (globalThis as { crypto?: { randomUUID?: () => string } }).crypto;
  if (cryptoObj?.randomUUID) return cryptoObj.randomUUID();
  return `${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 10)}`;
}

export function newAccountCommandId(kind: AccountCleanupKind): string {
  return `ac_${kind}_${randomSuffix()}`.slice(0, 64);
}

// logout/switch 的稳定 command id：失败/网络未知时保留，同一动作重试复用；
// 成功清理凭据后由调用方调用 clearStableAccountExitCommandId 释放。
let stableExit: { kind: AccountExitKind; commandId: string } | null = null;

export function stableAccountExitCommandId(kind: AccountExitKind): string {
  if (!stableExit || stableExit.kind !== kind) {
    stableExit = { kind, commandId: `ac_${kind}_${randomSuffix()}`.slice(0, 64) };
  }
  return stableExit.commandId;
}

export function clearStableAccountExitCommandId(): void {
  stableExit = null;
}

/** 仅测试隔离用。 */
export function resetAccountExitCommandIdForTests(): void {
  stableExit = null;
}

export async function requestAccountExit(
  kind: AccountExitKind,
  commandId: string,
): Promise<AccountExitResponse> {
  return apiRequest<AccountExitResponse>(`/auth/account/${kind}`, {
    method: "POST",
    body: JSON.stringify({ command_id: commandId }),
    quiet: true,
  });
}

/** GET /auth/account/state（无 user_id 时后端按当前身份或返回全部 deleted）。 */
export async function getAccountState(
  userId?: string | null,
): Promise<AccountStateResponse> {
  const query = userId ? `?user_id=${encodeURIComponent(userId)}` : "";
  return apiRequest<AccountStateResponse>(`/auth/account/state${query}`, {
    quiet: true,
  });
}

export async function listAccountStates(): Promise<{
  ok?: boolean;
  accounts?: AccountCleanupStateView[];
  count?: number;
}> {
  return apiRequest("/auth/account/states", { quiet: true });
}

export async function runAccountCleanup(
  userId: string,
  commandId: string,
): Promise<AccountCleanupResponse> {
  return apiRequest<AccountCleanupResponse>("/auth/account/cleanup", {
    method: "POST",
    body: JSON.stringify({ user_id: userId, command_id: commandId }),
    quiet: true,
  });
}

export async function retryAccountCleanup(
  userId: string,
  commandId: string,
): Promise<AccountCleanupResponse> {
  return apiRequest<AccountCleanupResponse>("/auth/account/cleanup/retry", {
    method: "POST",
    body: JSON.stringify({ user_id: userId, command_id: commandId }),
    quiet: true,
  });
}

export async function getAccountCleanupAck(
  userId: string,
): Promise<AccountCleanupAckResponse> {
  return apiRequest<AccountCleanupAckResponse>(
    `/auth/account/cleanup/ack?user_id=${encodeURIComponent(userId)}`,
    { quiet: true },
  );
}

function toStateView(
  value: AccountCleanupStateView | null | undefined,
): AccountCleanupStateView | null {
  if (!value || typeof value !== "object") return null;
  const userId = typeof value.user_id === "string" ? value.user_id : "";
  if (!userId) return null;
  return {
    ...value,
    user_id: userId,
    deleted: Boolean(value.deleted),
    cleanup_status: value.cleanup_status ?? null,
    cleanup_attempts: Number(value.cleanup_attempts ?? 0),
    last_error: value.last_error ?? null,
    signal_version: Number(value.signal_version ?? 0),
    deleted_at: value.deleted_at ?? null,
    needs_cleanup: value.needs_cleanup,
    cleanup_done: value.cleanup_done,
  };
}

/**
 * 从 state / states / cleanup 响应提取「显式 deleted」的状态视图（按 user_id 去重）。
 * 普通未删除响应返回空数组；不从 401/无凭据推断。
 */
export function deletedAccountStatesFromResponse(
  response: AccountStateResponse | AccountCleanupResponse | null | undefined,
): AccountCleanupStateView[] {
  if (!response || typeof response !== "object") return [];
  const byUser = new Map<string, AccountCleanupStateView>();
  const add = (value: AccountCleanupStateView | null | undefined) => {
    const view = toStateView(value);
    if (view && view.deleted) byUser.set(view.user_id, view);
  };
  if (Array.isArray(response.accounts)) {
    for (const account of response.accounts) add(account);
  }
  add(response.account_state);
  if (response.deleted && response.user_id) {
    add({
      user_id: response.user_id,
      deleted: true,
      deleted_at: response.deleted_at ?? null,
      cleanup_status: response.cleanup_status ?? null,
      cleanup_attempts: response.cleanup_attempts ?? 0,
      last_error: response.last_error ?? null,
      signal_version: response.signal_version ?? 0,
      needs_cleanup: response.needs_cleanup,
      cleanup_done: response.cleanup_done,
    });
  }
  return [...byUser.values()];
}

/** 清理响应可能不重复 account_state；把它与顶层字段归一为状态视图。 */
export function cleanupResponseState(
  response: AccountCleanupResponse,
  fallbackUserId: string,
): AccountCleanupStateView | null {
  const fromList = deletedAccountStatesFromResponse(response);
  if (fromList.length > 0) return fromList[0]!;
  if (!response.deleted && !response.user_id && response.cleanup_status == null) {
    return null;
  }
  const userId = response.user_id || fallbackUserId;
  if (!userId) return null;
  return {
    user_id: userId,
    deleted: true,
    deleted_at: response.deleted_at ?? null,
    cleanup_status: response.cleanup_status ?? null,
    cleanup_attempts: Number(response.cleanup_attempts ?? 0),
    last_error: response.last_error ?? response.error ?? null,
    signal_version: Number(response.signal_version ?? 0),
    needs_cleanup: response.needs_cleanup,
    cleanup_done: response.cleanup_done,
  };
}
