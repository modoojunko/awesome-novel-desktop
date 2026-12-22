/**
 * c-agent-client-sync 3.9：账号 deleted 清理页的 React 入口（ClientShell 挂载）。
 * 状态单例在 lib/accountCleanup；本 hook 只做 mount 发现与跨窗口通知桥。
 */

import { useEffect, useSyncExternalStore } from "react";
import {
  ACCOUNT_CLEANUP_ACK_KEY,
  ACCOUNT_CLEANUP_REFRESH_EVENT,
  ACCOUNT_CLEANUP_SYNC_KEY,
  acknowledgeAccountCleanup,
  discoverAccountCleanup,
  getAccountCleanupSnapshot,
  retryAccountCleanupAction,
  subscribeAccountCleanup,
  type AccountCleanupSnapshot,
} from "@/lib/accountCleanup";

export interface UseAccountCleanupResult extends AccountCleanupSnapshot {
  active: boolean;
  /** 失败页“重试清理”：显式 cleanup/retry。 */
  retry: () => Promise<void>;
  /** 成功页“知道了/继续查看作品”：记录本地 ack 水位并收页。 */
  acknowledge: () => void;
  /** 手动重查（测试/事件）。 */
  refresh: () => Promise<void>;
}

export function useAccountCleanup(): UseAccountCleanupResult {
  const snapshot = useSyncExternalStore(
    subscribeAccountCleanup,
    getAccountCleanupSnapshot,
    getAccountCleanupSnapshot,
  );

  useEffect(() => {
    void discoverAccountCleanup();
    const refresh = () => {
      void discoverAccountCleanup();
    };
    const onStorage = (event: StorageEvent) => {
      if (!event.key || event.key === ACCOUNT_CLEANUP_SYNC_KEY || event.key === ACCOUNT_CLEANUP_ACK_KEY) {
        refresh();
      }
    };
    const onVisibility = () => {
      if (document.visibilityState === "visible") refresh();
    };
    window.addEventListener(ACCOUNT_CLEANUP_REFRESH_EVENT, refresh);
    window.addEventListener("storage", onStorage);
    window.addEventListener("focus", refresh);
    document.addEventListener("visibilitychange", onVisibility);
    // 清理页展示期间兜底轮询（其它窗口/账号事件之外的收敛）；空闲时不发请求。
    const timer = window.setInterval(() => {
      if (getAccountCleanupSnapshot().phase !== "idle") refresh();
    }, 4000);
    return () => {
      window.removeEventListener(ACCOUNT_CLEANUP_REFRESH_EVENT, refresh);
      window.removeEventListener("storage", onStorage);
      window.removeEventListener("focus", refresh);
      document.removeEventListener("visibilitychange", onVisibility);
      window.clearInterval(timer);
    };
  }, []);

  return {
    ...snapshot,
    active: snapshot.phase !== "idle",
    retry: retryAccountCleanupAction,
    acknowledge: acknowledgeAccountCleanup,
    refresh: discoverAccountCleanup,
  };
}
