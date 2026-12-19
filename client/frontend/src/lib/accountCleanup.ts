/**
 * c-agent-client-sync 3.9：deleted 账号清理状态机（跨启动由后端持久状态驱动）。
 *
 * - 发现：GET /auth/account/state 里的显式 `deleted` 状态（不从 401/无凭据推断）。
 * - pending → 自动调用 cleanup（仅本模块会话首次；失败不自动循环）。
 * - failed → 页面显示固定失败文案 + “重试清理”按钮（显式 retry 命令）。
 * - done → 先读 ack 凭据，再清本地账号缓存（assistantSync runtime 等）并显示成功；
 *   用户点“知道了/继续查看作品”后记录 ack 水位（仅本地），跨启动不再重复打扰。
 * - 多窗口：状态变化写 localStorage 广播 + 监听 storage（其它窗口重新查 state）；
 *   `account.state_changed` scope 事件（manager）广播刷新事件。
 */

import {
  cleanupResponseState,
  deletedAccountStatesFromResponse,
  getAccountCleanupAck,
  getAccountState,
  newAccountCommandId,
  retryAccountCleanup,
  runAccountCleanup,
  type AccountCleanupStateView,
} from "./accountLifecycle";
import { resetLicenseCache } from "./licenseCache";
import { resetPackProbeState } from "./packProbe";
import { clearDialogQueue } from "./dialogQueue";
import { resetRegisteredModelCatalog } from "./modelCatalogReset";
import { queryClient } from "./queryClient";

export type AccountCleanupPhase = "idle" | "pending" | "failed" | "done";

export interface AccountCleanupSnapshot {
  phase: AccountCleanupPhase;
  user_id: string | null;
  cleanup_status: "pending" | "failed" | "done" | null;
  cleanup_attempts: number;
  last_error: string | null;
  signal_version: number;
  deleted_at: string | null;
  busy: boolean;
}

export const EMPTY_ACCOUNT_CLEANUP_SNAPSHOT: AccountCleanupSnapshot = {
  phase: "idle",
  user_id: null,
  cleanup_status: null,
  cleanup_attempts: 0,
  last_error: null,
  signal_version: 0,
  deleted_at: null,
  busy: false,
};

export const ACCOUNT_CLEANUP_REFRESH_EVENT = "account-cleanup-refresh";
export const ACCOUNT_CLEANUP_SYNC_KEY = "account_cleanup_sync_v1";
export const ACCOUNT_CLEANUP_ACK_KEY = "account_cleanup_ack_v1";

let snapshot: AccountCleanupSnapshot = EMPTY_ACCOUNT_CLEANUP_SNAPSHOT;
const listeners = new Set<() => void>();
let discoverPromise: Promise<void> | null = null;
let cleanupPromise: Promise<void> | null = null;
const autoAttempted = new Set<string>();
const clearedSignals = new Set<string>();

function snapshotEqual(a: AccountCleanupSnapshot, b: AccountCleanupSnapshot): boolean {
  return (
    a.phase === b.phase &&
    a.user_id === b.user_id &&
    a.cleanup_status === b.cleanup_status &&
    a.cleanup_attempts === b.cleanup_attempts &&
    a.last_error === b.last_error &&
    a.signal_version === b.signal_version &&
    a.deleted_at === b.deleted_at &&
    a.busy === b.busy
  );
}

function broadcastOtherWindows(): void {
  try {
    if (typeof localStorage !== "undefined") {
      localStorage.setItem(ACCOUNT_CLEANUP_SYNC_KEY, String(Date.now()));
    }
  } catch {
    /* localStorage 不可用：同窗口仍靠订阅通知 */
  }
}

function setSnapshot(next: AccountCleanupSnapshot): void {
  if (snapshotEqual(snapshot, next)) return;
  snapshot = next;
  for (const listener of [...listeners]) {
    try {
      listener();
    } catch {
      /* ignore subscriber errors */
    }
  }
  broadcastOtherWindows();
}

export function getAccountCleanupSnapshot(): AccountCleanupSnapshot {
  return snapshot;
}

export function subscribeAccountCleanup(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

function signalKey(view: AccountCleanupStateView): string {
  return `${view.user_id}:${view.signal_version ?? 0}`;
}

function readAckMap(): Record<string, number> {
  try {
    const raw = localStorage.getItem(ACCOUNT_CLEANUP_ACK_KEY);
    if (!raw) return {};
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === "object" ? parsed : {};
  } catch {
    return {};
  }
}

function isAcknowledged(userId: string, signalVersion: number): boolean {
  return readAckMap()[userId] === signalVersion;
}

function markAcknowledged(userId: string, signalVersion: number): void {
  try {
    const map = readAckMap();
    map[userId] = signalVersion;
    localStorage.setItem(ACCOUNT_CLEANUP_ACK_KEY, JSON.stringify(map));
  } catch {
    /* ignore storage failure */
  }
}

function viewToSnapshot(
  view: AccountCleanupStateView,
  phase: AccountCleanupPhase,
  busy = false,
): AccountCleanupSnapshot {
  return {
    phase,
    user_id: view.user_id,
    cleanup_status: view.cleanup_status ?? (phase === "done" ? "done" : "pending"),
    cleanup_attempts: Number(view.cleanup_attempts ?? 0),
    last_error: view.last_error ?? null,
    signal_version: Number(view.signal_version ?? 0),
    deleted_at: view.deleted_at ?? null,
    busy,
  };
}

function clearLocalCredentials(): void {
  try {
    localStorage.removeItem("auth_token");
    localStorage.removeItem("auth_username");
    sessionStorage.removeItem("auth_notice");
  } catch {
    /* ignore */
  }
}

function errorText(error: unknown, fallback: string): string {
  const message = (error as Error | null)?.message;
  return typeof message === "string" && message.trim() ? message : fallback;
}

async function clearAccountCaches(view: AccountCleanupStateView): Promise<void> {
  const key = signalKey(view);
  if (clearedSignals.has(key)) return;
  clearedSignals.add(key);
  try {
    resetLicenseCache();
    resetPackProbeState();
    clearDialogQueue();
    resetRegisteredModelCatalog();
  } catch {
    /* 缓存复位失败不阻塞“清理完成”的服务端事实 */
  }
  try {
    queryClient.clear();
  } catch {
    /* ignore */
  }
  try {
    // 动态 import：只在真正清理完成时加载 assistantSync runtime，避免无 v2
    // 订阅的壳层路径/测试提前实例化网络模块。
    const managerModule = await import("./assistantSync/assistantSyncManager");
    managerModule.resetAssistantSyncRuntimes();
  } catch {
    /* runtime 可能尚未加载/未启用：无残留可清 */
  }
}

/**
 * 完成 done：调用 ack 凭据、回读 state（确认仍 done），清账号缓存，进入成功页。
 * 只有服务端 cleanup_status=done 才会走到这里。
 */
async function finishDone(
  view: AccountCleanupStateView,
  options: { rethrow?: boolean } = {},
): Promise<void> {
  let ack: unknown = null;
  try {
    const ackResponse = await getAccountCleanupAck(view.user_id);
    ack = ackResponse?.ack ?? null;
  } catch {
    /* ack 读取失败不把已 done 的服务端状态伪造成失败；下一次发现/重试会再读 */
  }
  try {
    const readback = await getAccountState(view.user_id);
    const state =
      readback.account_state ?? deletedAccountStatesFromResponse(readback)[0] ?? null;
    if (state && state.cleanup_status && state.cleanup_status !== "done") {
      setSnapshot({
        ...viewToSnapshot(view, state.cleanup_status === "failed" ? "failed" : "pending"),
        cleanup_status: state.cleanup_status,
        last_error: state.last_error ?? null,
        busy: false,
      });
      if (options.rethrow) {
        throw new Error(state.last_error ?? "清理尚未完成，请重试清理。");
      }
      return;
    }
  } catch (error) {
    if (options.rethrow) throw error;
    /* state 回读失败不否定本次 done 响应 */
  }
  clearLocalCredentials();
  await clearAccountCaches(view);
  setSnapshot({
    ...viewToSnapshot(view, "done"),
    cleanup_status: "done",
    last_error: null,
    busy: false,
    // ack 只作凭据重放；展示前已由服务端 cleanup_status 判定成功
    ...(ack ? {} : {}),
  });
}

async function executeCleanup(
  kind: "cleanup" | "cleanup_retry",
  userId: string,
): Promise<void> {
  if (cleanupPromise) return cleanupPromise;
  setSnapshot({
    ...snapshot,
    phase: "pending",
    user_id: userId,
    cleanup_status: "pending",
    busy: true,
    last_error: null,
  });
  const run = (async () => {
    try {
      const commandId = newAccountCommandId(kind);
      const response =
        kind === "cleanup_retry"
          ? await retryAccountCleanup(userId, commandId)
          : await runAccountCleanup(userId, commandId);
      const state = cleanupResponseState(response, userId);
      const status = state?.cleanup_status ?? response.cleanup_status ?? null;
      if (status === "done") {
        await finishDone(state ?? {
          user_id: userId,
          deleted: true,
          cleanup_status: "done",
          cleanup_attempts: Number(response.cleanup_attempts ?? snapshot.cleanup_attempts),
          last_error: null,
          signal_version: Number(response.signal_version ?? snapshot.signal_version),
          deleted_at: response.deleted_at ?? snapshot.deleted_at,
        });
        return;
      }
      if (status === "failed" || response.failed) {
        setSnapshot({
          ...snapshot,
          phase: "failed",
          cleanup_status: "failed",
          cleanup_attempts: Number(
            state?.cleanup_attempts ?? response.cleanup_attempts ?? snapshot.cleanup_attempts,
          ),
          last_error:
            state?.last_error ??
            response.last_error ??
            response.error ??
            "清理还没有完成，请重试清理。",
          busy: false,
        });
        return;
      }
      // 仍 pending（或服务端返回空状态）：不重复自动调用，等下一次发现/显式重试。
      setSnapshot({
        ...snapshot,
        phase: "pending",
        cleanup_status: "pending",
        cleanup_attempts: Number(state?.cleanup_attempts ?? response.cleanup_attempts ?? snapshot.cleanup_attempts),
        last_error: state?.last_error ?? response.last_error ?? null,
        busy: false,
      });
    } catch (error) {
      setSnapshot({
        ...snapshot,
        phase: "failed",
        cleanup_status: "failed",
        last_error: errorText(error, "清理还没有完成，请重试清理。"),
        busy: false,
      });
    }
  })();
  cleanupPromise = run.finally(() => {
    cleanupPromise = null;
    broadcastOtherWindows();
  });
  return cleanupPromise;
}

/**
 * 读取后端持久状态并驱动清理页。可由 hook 挂载/窗口事件/storage/multi-window
 * `account.state_changed` 刷新调用；并发调用合并。
 */
export async function discoverAccountCleanup(): Promise<void> {
  if (discoverPromise) return discoverPromise;
  if (cleanupPromise) return cleanupPromise;
  discoverPromise = (async () => {
    let response;
    try {
      response = await getAccountState();
    } catch {
      return; // 网络/后端不可达：保持现状（不清凭据、不推断 deleted）
    }
    const states = deletedAccountStatesFromResponse(response).filter(
      (state) => state.deleted,
    );
    if (states.length === 0) {
      if (snapshot.phase !== "idle") setSnapshot(EMPTY_ACCOUNT_CLEANUP_SNAPSHOT);
      return;
    }
    // 优先待清理的账号；都 done 时选尚未被作者确认过 ack 水位的成功页。
    const pendingOrFailed = states.find(
      (state) => state.cleanup_status !== "done",
    );
    const unacknowledgedDone = states.find(
      (state) =>
        state.cleanup_status === "done" &&
        !isAcknowledged(state.user_id, Number(state.signal_version ?? 0)),
    );
    const view = pendingOrFailed ?? unacknowledgedDone;
    if (!view) {
      if (snapshot.phase !== "idle") setSnapshot(EMPTY_ACCOUNT_CLEANUP_SNAPSHOT);
      return;
    }
    const status = view.cleanup_status ?? "pending";
    if (status === "done") {
      await finishDone(view);
      return;
    }
    // 清理流程期间清本地登录凭据（backend 已清其 config），保留所有作品。
    clearLocalCredentials();
    const key = signalKey(view);
    if (status === "failed") {
      setSnapshot({
        ...viewToSnapshot(view, "failed"),
        cleanup_status: "failed",
        last_error: view.last_error ?? null,
      });
      return;
    }
    // pending：本应用会话内第一次发现时自动调 cleanup（失败后不自动循环）。
    const alreadyFailedHere =
      snapshot.phase === "failed" && snapshot.user_id === view.user_id;
    if (!alreadyFailedHere && !(snapshot.phase === "pending" && snapshot.busy)) {
      setSnapshot(viewToSnapshot(view, "pending"));
    }
    if (!autoAttempted.has(key)) {
      autoAttempted.add(key);
      void executeCleanup("cleanup", view.user_id);
    }
  })().finally(() => {
    discoverPromise = null;
  });
  return discoverPromise;
}

/** 失败页的“重试清理”：显式走 cleanup/retry，新 command id（新一次尝试）。 */
export async function retryAccountCleanupAction(): Promise<void> {
  if (cleanupPromise) return cleanupPromise;
  const userId = snapshot.user_id;
  if (!userId) return;
  await executeCleanup("cleanup_retry", userId);
}

/**
 * done 页按钮：只记录本地 ack 水位并收页；服务端持久状态仍在（幂等可重放），
 * 同一 signal_version 不再重复打扰，新 signal_version 会重新显示清理页。
 */
export function acknowledgeAccountCleanup(): void {
  const current = snapshot;
  if (!current.user_id) {
    setSnapshot(EMPTY_ACCOUNT_CLEANUP_SNAPSHOT);
    return;
  }
  markAcknowledged(current.user_id, current.signal_version);
  setSnapshot(EMPTY_ACCOUNT_CLEANUP_SNAPSHOT);
}

/** 供其它窗口/账号 scope 事件广播刷新（不直接改状态）。 */
export function notifyAccountCleanupRefresh(): void {
  try {
    if (typeof window !== "undefined") {
      window.dispatchEvent(new Event(ACCOUNT_CLEANUP_REFRESH_EVENT));
    }
  } catch {
    /* ignore */
  }
}

/** 测试隔离：清空模块状态（不删除后端的 deleted 状态）。 */
export function resetAccountCleanupForTests(): void {
  snapshot = EMPTY_ACCOUNT_CLEANUP_SNAPSHOT;
  listeners.clear();
  discoverPromise = null;
  cleanupPromise = null;
  autoAttempted.clear();
  clearedSignals.clear();
}
