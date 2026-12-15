/** c-agent-client-sync 3.9：deleted 清理状态机（pending/failed/retry/done/ack）。 */
// @vitest-environment jsdom
import { beforeEach, describe, expect, it, vi } from "vitest";

const api = vi.hoisted(() => ({
  getAccountState: vi.fn(),
  getAccountCleanupAck: vi.fn(),
  runAccountCleanup: vi.fn(),
  retryAccountCleanup: vi.fn(),
}));
const cacheReset = vi.hoisted(() => ({
  license: vi.fn(),
  pack: vi.fn(),
  dialog: vi.fn(),
  model: vi.fn(),
  sync: vi.fn(),
}));

vi.mock("./accountLifecycle", async (importOriginal) => {
  const actual = await importOriginal<typeof import("./accountLifecycle")>();
  return {
    ...actual,
    getAccountState: api.getAccountState,
    getAccountCleanupAck: api.getAccountCleanupAck,
    runAccountCleanup: api.runAccountCleanup,
    retryAccountCleanup: api.retryAccountCleanup,
    newAccountCommandId: () => "cmd-test",
  };
});
vi.mock("@/lib/licenseCache", () => ({ resetLicenseCache: cacheReset.license }));
vi.mock("@/lib/packProbe", () => ({ resetPackProbeState: cacheReset.pack }));
vi.mock("@/lib/dialogQueue", () => ({ clearDialogQueue: cacheReset.dialog }));
vi.mock("@/lib/modelCatalogReset", () => ({ resetRegisteredModelCatalog: cacheReset.model }));
vi.mock("@/lib/assistantSync/assistantSyncManager", () => ({
  resetAssistantSyncRuntimes: cacheReset.sync,
}));

import {
  ACCOUNT_CLEANUP_ACK_KEY,
  EMPTY_ACCOUNT_CLEANUP_SNAPSHOT,
  acknowledgeAccountCleanup,
  discoverAccountCleanup,
  getAccountCleanupSnapshot,
  resetAccountCleanupForTests,
  retryAccountCleanupAction,
} from "./accountCleanup";
import type { AccountCleanupStateView } from "./accountLifecycle";

function state(over: Partial<AccountCleanupStateView> = {}): AccountCleanupStateView {
  return {
    user_id: "u1",
    deleted: true,
    deleted_at: "2026-12-15T10:00:00",
    cleanup_status: "pending",
    cleanup_attempts: 0,
    last_error: null,
    signal_version: 1,
    needs_cleanup: true,
    cleanup_done: false,
    ...over,
  };
}

function stateResponse(current: AccountCleanupStateView) {
  return {
    ok: true,
    user_id: null,
    account_state: null,
    accounts: [current],
    deleted: false,
    cleanup_status: null,
    cleanup_attempts: 0,
    last_error: null,
    signal_version: 0,
    needs_cleanup: false,
    cleanup_done: false,
  };
}

function doneAck() {
  return {
    ok: true,
    user_id: "u1",
    ack: {
      user_id: "u1",
      deleted: true,
      cleanup_status: "done",
      signal_version: 1,
      deleted_at: "2026-12-15T10:00:00",
    },
    cleanup_done: true,
    cleanup_status: "done",
  };
}

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  for (const mock of Object.values(api)) mock.mockReset();
  for (const mock of Object.values(cacheReset)) mock.mockReset();
  resetAccountCleanupForTests();
  localStorage.setItem("auth_token", "stale-token");
  localStorage.setItem("auth_username", "u1");
});

describe("deleted 清理状态机（3.9）", () => {
  it("pending → 自动 cleanup → done：清凭据/缓存，仅 done 后显示成功", async () => {
    let current = state({ cleanup_status: "pending" });
    api.getAccountState.mockImplementation(async (userId?: string) =>
      userId
        ? { ok: true, user_id: userId, account_state: current }
        : stateResponse(current),
    );
    api.runAccountCleanup.mockImplementation(async () => {
      current = state({ cleanup_status: "done", cleanup_attempts: 1, needs_cleanup: false, cleanup_done: true });
      return {
        ok: true,
        user_id: "u1",
        deleted: true,
        cleanup_status: "done",
        cleanup_attempts: 1,
        signal_version: 1,
        deleted_at: current.deleted_at,
        account_state: current,
      };
    });
    api.getAccountCleanupAck.mockResolvedValue(doneAck());

    expect(getAccountCleanupSnapshot()).toEqual(EMPTY_ACCOUNT_CLEANUP_SNAPSHOT);
    await discoverAccountCleanup();
    await vi.waitFor(() =>
      expect(getAccountCleanupSnapshot().phase).toBe("done"),
    );
    expect(api.runAccountCleanup).toHaveBeenCalledWith("u1", "cmd-test");
    expect(api.getAccountCleanupAck).toHaveBeenCalledWith("u1");
    expect(cacheReset.sync).toHaveBeenCalledTimes(1);
    expect(cacheReset.license).toHaveBeenCalledTimes(1);
    expect(cacheReset.pack).toHaveBeenCalledTimes(1);
    expect(cacheReset.dialog).toHaveBeenCalledTimes(1);
    expect(cacheReset.model).toHaveBeenCalledTimes(1);
    expect(localStorage.getItem("auth_token")).toBeNull();
    expect(localStorage.getItem("auth_username")).toBeNull();
    expect(getAccountCleanupSnapshot().cleanup_status).toBe("done");
  });

  it("failed 不自动重试：显示失败并可显式 cleanup/retry；成功才 done", async () => {
    let current = state({
      cleanup_status: "failed",
      cleanup_attempts: 1,
      last_error: "磁盘忙",
    });
    api.getAccountState.mockImplementation(async (userId?: string) =>
      userId
        ? { ok: true, user_id: userId, account_state: current }
        : stateResponse(current),
    );
    api.runAccountCleanup.mockResolvedValue({
      ok: true,
      deleted: true,
      user_id: "u1",
      cleanup_status: "done",
      cleanup_attempts: 2,
      signal_version: 1,
    });
    api.getAccountCleanupAck.mockResolvedValue(doneAck());

    await discoverAccountCleanup();
    expect(getAccountCleanupSnapshot()).toMatchObject({
      phase: "failed",
      cleanup_status: "failed",
      last_error: "磁盘忙",
      busy: false,
    });
    expect(api.runAccountCleanup).not.toHaveBeenCalled();
    expect(api.retryAccountCleanup).not.toHaveBeenCalled();

    api.retryAccountCleanup.mockImplementation(async () => {
      current = state({
        cleanup_status: "done",
        cleanup_attempts: 2,
        last_error: null,
        needs_cleanup: false,
        cleanup_done: true,
      });
      return {
        ok: true,
        deleted: true,
        user_id: "u1",
        cleanup_status: "done",
        cleanup_attempts: 2,
        signal_version: 1,
        account_state: current,
      };
    });
    await retryAccountCleanupAction();
    await vi.waitFor(() =>
      expect(getAccountCleanupSnapshot().phase).toBe("done"),
    );
    expect(api.retryAccountCleanup).toHaveBeenCalledWith("u1", "cmd-test");
    expect(api.getAccountCleanupAck).toHaveBeenCalledTimes(1);
  });

  it("cleanup 请求异常 → failed，不谎报成功；再次发现同一 pending 不自动循环重试", async () => {
    const current = state({ cleanup_status: "pending" });
    api.getAccountState.mockResolvedValue(stateResponse(current));
    api.runAccountCleanup.mockRejectedValue(new Error("网络连接失败，请重试"));

    await discoverAccountCleanup();
    await vi.waitFor(() =>
      expect(getAccountCleanupSnapshot().phase).toBe("failed"),
    );
    expect(getAccountCleanupSnapshot().last_error).toBe("网络连接失败，请重试");
    expect(cacheReset.sync).not.toHaveBeenCalled();
    expect(api.getAccountCleanupAck).not.toHaveBeenCalled();

    await discoverAccountCleanup();
    await Promise.resolve();
    expect(api.runAccountCleanup).toHaveBeenCalledTimes(1);
    expect(getAccountCleanupSnapshot().phase).toBe("failed");
  });

  it("done：ack + 清缓存 + 成功；点了“知道了”后记本地 ack 水位，重启发现同状态不重复弹页", async () => {
    let current = state({
      cleanup_status: "done",
      cleanup_attempts: 2,
      needs_cleanup: false,
      cleanup_done: true,
    });
    api.getAccountState.mockImplementation(async (userId?: string) =>
      userId
        ? { ok: true, user_id: userId, account_state: current }
        : stateResponse(current),
    );
    api.getAccountCleanupAck.mockResolvedValue(doneAck());

    await discoverAccountCleanup();
    expect(getAccountCleanupSnapshot().phase).toBe("done");
    expect(getAccountCleanupSnapshot().cleanup_status).toBe("done");
    expect(cacheReset.sync).toHaveBeenCalledTimes(1);
    acknowledgeAccountCleanup();
    expect(JSON.parse(localStorage.getItem(ACCOUNT_CLEANUP_ACK_KEY) ?? "{}")).toEqual({
      u1: 1,
    });
    expect(getAccountCleanupSnapshot().phase).toBe("idle");

    // 模拟重启：模块状态回到空，但后端 done + 本地 ack 水位仍在 → 不再重复弹页
    resetAccountCleanupForTests();
    await discoverAccountCleanup();
    expect(getAccountCleanupSnapshot().phase).toBe("idle");
    expect(api.getAccountCleanupAck).toHaveBeenCalledTimes(1); // 之前只确认过一次
  });

  it("普通 state（非 deleted）/发现失败：保持 idle，不清凭据、不调用 cleanup", async () => {
    api.getAccountState.mockResolvedValue({
      ok: true,
      user_id: "u1",
      account_state: { ...state(), deleted: false, cleanup_status: null },
      accounts: [],
    });
    await discoverAccountCleanup();
    expect(getAccountCleanupSnapshot().phase).toBe("idle");
    expect(localStorage.getItem("auth_token")).toBe("stale-token");
    expect(api.runAccountCleanup).not.toHaveBeenCalled();

    api.getAccountState.mockRejectedValue(new Error("backend down"));
    await discoverAccountCleanup();
    expect(getAccountCleanupSnapshot().phase).toBe("idle");
    expect(localStorage.getItem("auth_token")).toBe("stale-token");
    expect(cacheReset.sync).not.toHaveBeenCalled();
  });

  it("done 响应但回读显示仍 pending：显示 pending，不显示已清理", async () => {
    let current = state({ cleanup_status: "pending" });
    api.getAccountState.mockImplementation(async (userId?: string) =>
      userId
        ? { ok: true, user_id: userId, account_state: current }
        : stateResponse(current),
    );
    api.runAccountCleanup.mockImplementation(async () => {
      // 响应说 done，但回读 state 仍是 pending（服务端状态被其它操作回退）
      return {
        ok: true,
        deleted: true,
        user_id: "u1",
        cleanup_status: "done",
        cleanup_attempts: 1,
        signal_version: 1,
      };
    });
    api.getAccountCleanupAck.mockResolvedValue({ ok: true, user_id: "u1", ack: null });

    await discoverAccountCleanup();
    await vi.waitFor(() =>
      expect(getAccountCleanupSnapshot().phase).toBe("pending"),
    );
    expect(getAccountCleanupSnapshot().phase).not.toBe("done");
    expect(cacheReset.sync).not.toHaveBeenCalled();
  });
});
