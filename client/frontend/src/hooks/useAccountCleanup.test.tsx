/** c-agent-client-sync 3.9：useAccountCleanup 的挂载发现 + 多窗口/事件刷新桥。 */
// @vitest-environment jsdom
import { act, renderHook } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

const bridge = vi.hoisted(() => ({
  discover: vi.fn(async () => {}),
  retry: vi.fn(async () => {}),
  acknowledge: vi.fn(),
  snapshot: {
    phase: "idle" as "idle" | "pending" | "failed" | "done",
    user_id: null as string | null,
    cleanup_status: null as "pending" | "failed" | "done" | null,
    cleanup_attempts: 0,
    last_error: null as string | null,
    signal_version: 0,
    deleted_at: null as string | null,
    busy: false,
  },
  listeners: new Set<() => void>(),
}));

vi.mock("@/lib/accountCleanup", () => ({
  ACCOUNT_CLEANUP_ACK_KEY: "account_cleanup_ack_v1",
  ACCOUNT_CLEANUP_REFRESH_EVENT: "account-cleanup-refresh",
  ACCOUNT_CLEANUP_SYNC_KEY: "account_cleanup_sync_v1",
  acknowledgeAccountCleanup: bridge.acknowledge,
  discoverAccountCleanup: bridge.discover,
  getAccountCleanupSnapshot: () => bridge.snapshot,
  retryAccountCleanupAction: bridge.retry,
  subscribeAccountCleanup: (listener: () => void) => {
    bridge.listeners.add(listener);
    return () => bridge.listeners.delete(listener);
  },
}));

import { useAccountCleanup } from "./useAccountCleanup";

beforeEach(() => {
  bridge.discover.mockClear();
  bridge.retry.mockClear();
  bridge.acknowledge.mockClear();
  bridge.listeners.clear();
  bridge.snapshot = {
    phase: "idle",
    user_id: null,
    cleanup_status: null,
    cleanup_attempts: 0,
    last_error: null,
    signal_version: 0,
    deleted_at: null,
    busy: false,
  };
});

describe("useAccountCleanup", () => {
  it("挂载即查 /account/state；account-cleanup-refresh 与 storage 同步键都触发重查", async () => {
    const { result, unmount } = renderHook(() => useAccountCleanup());
    expect(bridge.discover).toHaveBeenCalledTimes(1);
    expect(result.current.active).toBe(false);
    expect(result.current.retry).toBe(bridge.retry);
    expect(result.current.acknowledge).toBe(bridge.acknowledge);

    window.dispatchEvent(new Event("account-cleanup-refresh"));
    expect(bridge.discover).toHaveBeenCalledTimes(2);

    window.dispatchEvent(
      new StorageEvent("storage", { key: "account_cleanup_sync_v1", newValue: "1" }),
    );
    expect(bridge.discover).toHaveBeenCalledTimes(3);

    // 无关 storage key 不触发
    window.dispatchEvent(new StorageEvent("storage", { key: "other_key", newValue: "1" }));
    expect(bridge.discover).toHaveBeenCalledTimes(3);
    unmount();
  });

  it("snapshot.phase 非 idle 时 active=true（清理页闸门依据）", () => {
    bridge.snapshot = { ...bridge.snapshot, phase: "failed", user_id: "u1", cleanup_status: "failed" };
    const { result } = renderHook(() => useAccountCleanup());
    expect(result.current.active).toBe(true);
    expect(result.current.phase).toBe("failed");
  });

  it("重试/ack 转发给状态机；刷新函数走 discover", async () => {
    const { result } = renderHook(() => useAccountCleanup());
    await result.current.retry();
    await result.current.refresh();
    act(() => result.current.acknowledge());
    expect(bridge.retry).toHaveBeenCalledTimes(1);
    expect(bridge.discover).toHaveBeenCalledTimes(2); // mount + refresh
    expect(bridge.acknowledge).toHaveBeenCalledTimes(1);
  });
});
