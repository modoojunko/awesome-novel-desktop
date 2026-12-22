/** c-agent-client-sync 3.9：账号生命周期 API 契约单测。 */
// @vitest-environment jsdom
import { beforeEach, describe, expect, it, vi } from "vitest";

const requestMock = vi.hoisted(() => vi.fn());
vi.mock("@/lib/api", () => ({
  request: (...args: unknown[]) => requestMock(...args),
}));

import {
  cleanupResponseState,
  clearStableAccountExitCommandId,
  deletedAccountStatesFromResponse,
  getAccountCleanupAck,
  getAccountState,
  newAccountCommandId,
  requestAccountExit,
  retryAccountCleanup,
  runAccountCleanup,
  stableAccountExitCommandId,
} from "./accountLifecycle";

beforeEach(() => {
  requestMock.mockReset();
  requestMock.mockResolvedValue({ ok: true });
  clearStableAccountExitCommandId();
});

describe("账号生命周期 API 封装", () => {
  it("logout/switch 走 /auth/account/* POST + command_id，quiet 不触发全局 401 清凭据", async () => {
    await requestAccountExit("logout", "cmd-1");
    await requestAccountExit("switch", "cmd-2");
    expect(requestMock).toHaveBeenNthCalledWith(1, "/auth/account/logout", {
      method: "POST",
      body: JSON.stringify({ command_id: "cmd-1" }),
      quiet: true,
    });
    expect(requestMock).toHaveBeenNthCalledWith(2, "/auth/account/switch", {
      method: "POST",
      body: JSON.stringify({ command_id: "cmd-2" }),
      quiet: true,
    });
  });

  it("state / cleanup / cleanup-retry / ack 路径与 query 正确", async () => {
    await getAccountState();
    await getAccountState("u 1");
    await runAccountCleanup("u1", "c1");
    await retryAccountCleanup("u1", "c2");
    await getAccountCleanupAck("u1");
    expect(requestMock.mock.calls.map((call) => call[0])).toEqual([
      "/auth/account/state",
      "/auth/account/state?user_id=u%201",
      "/auth/account/cleanup",
      "/auth/account/cleanup/retry",
      "/auth/account/cleanup/ack?user_id=u1",
    ]);
    expect(requestMock).toHaveBeenNthCalledWith(3, "/auth/account/cleanup", {
      method: "POST",
      body: JSON.stringify({ user_id: "u1", command_id: "c1" }),
      quiet: true,
    });
    expect(requestMock).toHaveBeenNthCalledWith(4, "/auth/account/cleanup/retry", {
      method: "POST",
      body: JSON.stringify({ user_id: "u1", command_id: "c2" }),
      quiet: true,
    });
    expect(requestMock.mock.calls.every((call) => call[1]?.quiet === true)).toBe(true);
  });

  it("logout/switch 的稳定 command id：同 kind 重试复用，switch 另起；成功 clear 后重新生成", () => {
    const first = stableAccountExitCommandId("logout");
    expect(stableAccountExitCommandId("logout")).toBe(first);
    expect(stableAccountExitCommandId("switch")).not.toBe(first);
    const switchId = stableAccountExitCommandId("switch");
    expect(stableAccountExitCommandId("switch")).toBe(switchId);
    clearStableAccountExitCommandId();
    expect(stableAccountExitCommandId("switch")).not.toBe(switchId);
    expect(first.length).toBeLessThanOrEqual(64);
    expect(newAccountCommandId("cleanup").startsWith("ac_cleanup_")).toBe(true);
    expect(newAccountCommandId("cleanup")).not.toBe(newAccountCommandId("cleanup"));
  });
});

describe("deleted 状态归一（只认显式 deleted）", () => {
  it("accounts / account_state / 顶层 deleted 三种形态可取；未 deleted 一律空数组", () => {
    const account = {
      user_id: "u1",
      deleted: true,
      cleanup_status: "failed" as const,
      cleanup_attempts: 2,
      last_error: "boom",
      signal_version: 3,
      deleted_at: "2026-12-15T10:00:00",
    };
    expect(deletedAccountStatesFromResponse({ accounts: [account] })).toHaveLength(1);
    expect(deletedAccountStatesFromResponse({ account_state: account })).toHaveLength(1);
    expect(
      deletedAccountStatesFromResponse({
        deleted: true,
        user_id: "u1",
        cleanup_status: "pending",
      })[0]!.cleanup_status,
    ).toBe("pending");
    expect(deletedAccountStatesFromResponse({ account_state: null, accounts: [] })).toEqual([]);
    expect(
      deletedAccountStatesFromResponse({ account_state: { ...account, deleted: false } }),
    ).toEqual([]);
    expect(
      deletedAccountStatesFromResponse({ accounts: [account, { ...account }] }),
    ).toHaveLength(1);
  });

  it("cleanup 响应未带 account_state 时从顶层字段归一；cleanup_responseState 兜底 userId", () => {
    const state = cleanupResponseState(
      {
        ok: true,
        deleted: true,
        user_id: "u1",
        cleanup_status: "done",
        cleanup_attempts: 1,
        signal_version: 2,
      },
      "u1",
    );
    expect(state).toMatchObject({
      user_id: "u1",
      deleted: true,
      cleanup_status: "done",
      cleanup_attempts: 1,
      signal_version: 2,
    });
    expect(cleanupResponseState({ ok: true }, "u1")).toBeNull();
  });
});
