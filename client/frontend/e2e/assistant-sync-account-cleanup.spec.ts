/**
 * c-agent-client-sync 6.5 浏览器 e2e（route 桩）：deleted 清理页的
 * pending 自动清理 → done、failed 重试 → done、跨窗口收敛。
 *
 * 不改共享数据：所有 /api/auth/account/** 请求都在 page.route 内打桩，
 * 不用真实账号状态，不写任何真实 client 数据目录。
 */
import { test, expect, type Page, type Route } from "@playwright/test";
import fs from "node:fs";
import path from "node:path";

const ORIGIN = process.env.E2E_BASE_URL || "";
const USER_ID = "e2e-deleted-user";
const FIXED_PENDING = "正在清理本机助手数据……";
const FIXED_FAILED = "清理还没有完成，助手数据可能仍有残留。请重试清理。";
const FIXED_DONE = "账号已删除。助手对话、记忆、决策与画像已清理；作品仍保留在本机。";
const CAPTURE_DIR = path.resolve(process.cwd(), "../../docs/arc/captures/agent-harness-v2");

async function realShot(page: Page, name: string) {
  fs.mkdirSync(CAPTURE_DIR, { recursive: true });
  await page.screenshot({ path: path.join(CAPTURE_DIR, `${name}.png`), fullPage: false });
}

type Phase = "pending" | "failed" | "done";

function stateDoc(phase: Phase) {
  return {
    user_id: USER_ID,
    deleted: true,
    deleted_at: "2026-12-10T10:00:00",
    cleanup_status: phase,
    cleanup_attempts: 1,
    last_error: phase === "failed" ? "清理暂时失败" : null,
    signal_version: 1,
    needs_cleanup: phase !== "done",
    cleanup_done: phase === "done",
    updated_at: "2026-12-10T10:00:01",
  };
}

function installAccountMock(page: Page, phaseRef: { phase: Phase }, delayCleanup = 0) {
  const calls: string[] = [];
  const handler = async (route: Route) => {
    const req = route.request();
    const url = new URL(req.url());
    const path = url.pathname;
    calls.push(`${req.method()} ${path.replace("/api", "")}`);
    if (path.endsWith("/auth/account/state")) {
      const doc = stateDoc(phaseRef.phase);
      return route.fulfill({
        json: {
          ok: true,
          account_state: doc,
          accounts: [doc],
          deleted: true,
          user_id: doc.user_id,
          cleanup_status: doc.cleanup_status,
          signal_version: doc.signal_version,
          cleanup_attempts: doc.cleanup_attempts,
        },
      });
    }
    if (path.endsWith("/auth/account/cleanup") || path.endsWith("/auth/account/cleanup/retry")) {
      if (delayCleanup) await new Promise((r) => setTimeout(r, delayCleanup));
      phaseRef.phase = "done";
      return route.fulfill({
        json: {
          ok: true,
          action: path.endsWith("/retry") ? "cleanup_retry" : "cleanup",
          performed: true,
          user_id: USER_ID,
          deleted: true,
          cleanup_status: "done",
          cleanup_attempts: 2,
          signal_version: 1,
          deleted_at: "2026-12-10T10:00:00",
          deleted_counts: {},
        },
      });
    }
    if (path.endsWith("/auth/account/cleanup/ack")) {
      return route.fulfill({
        json: {
          ok: true,
          user_id: USER_ID,
          ack: {
            user_id: USER_ID,
            deleted: true,
            cleanup_status: "done",
            signal_version: 1,
            deleted_at: "2026-12-10T10:00:00",
          },
        },
      });
    }
    return route.fulfill({ status: 404, json: { detail: "unexpected account mock path" } });
  };
  return page.route("**/api/auth/account/**", handler).then(() => calls);
}

test.describe("6.5 账号清理浏览器 e2e（隔离 route 桩）", () => {
  test.skip(!ORIGIN, "需要 E2E_BASE_URL 指向 v2 前端栈");

  test("pending 自动清理期间显示固定 pending 文案、未显示已清理；服务端 done 后才显示成功页", async ({
    page,
  }, testInfo) => {
    const phaseRef: { phase: Phase } = { phase: "pending" };
    const calls: string[] = [];
    // 慢 600ms 的 cleanup，让浏览器能真实观察 pending 阶段。
    const routePromise = installAccountMock(page, phaseRef, 600);
    page.on("request", (r) => {
      if (r.url().includes("/api/auth/account/")) calls.push(`${r.method()} ${new URL(r.url()).pathname}`);
    });

    await page.goto(`${ORIGIN}/#/novels`, { waitUntil: "domcontentloaded" });
    await expect(page.getByTestId("account-cleanup-pending")).toBeVisible({ timeout: 10000 });
    await realShot(page, "real-1.2-account-cleanup-pending");
    await testInfo.attach("real-account-cleanup-pending", {
      body: fs.readFileSync(path.join(CAPTURE_DIR, "real-1.2-account-cleanup-pending.png")),
      contentType: "image/png",
    });
    expect(await page.getByTestId("account-cleanup-pending").innerText()).toBe(FIXED_PENDING);
    expect(await page.getByTestId("account-cleanup-page").innerText()).not.toContain("已清理");

    await expect(page.getByTestId("account-cleanup-done")).toBeVisible({ timeout: 15000 });
    expect(await page.getByTestId("account-cleanup-done").innerText()).toBe(FIXED_DONE);
    expect(await page.getByTestId("account-cleanup-page").getByTestId("account-cleanup-failed").count()).toBe(0);
    // 自动 cleanup 只发一次；随后 ack + 回读 state 走完 done 判定。
    expect(calls.filter((c) => c.endsWith("/api/auth/account/cleanup")).length).toBe(1);
    expect(calls.some((c) => c.endsWith("/api/auth/account/cleanup/ack"))).toBe(true);
    expect(calls.some((c) => c.includes("/api/auth/account/state"))).toBe(true);
    await routePromise;
  });

  test("failed 显示固定失败文案 + 重试；重试 done 后两个已打开窗口都收敛到成功页", async ({
    browser,
  }) => {
    const context = await browser.newContext({ viewport: { width: 1100, height: 800 } });
    const phaseRef: { phase: Phase } = { phase: "failed" };
    const pageA = await context.newPage();
    const pageB = await context.newPage();
    await installAccountMock(pageA, phaseRef);
    await installAccountMock(pageB, phaseRef);

    await pageA.goto(`${ORIGIN}/#/novels`, { waitUntil: "domcontentloaded" });
    await pageB.goto(`${ORIGIN}/#/novels`, { waitUntil: "domcontentloaded" });
    await expect(pageA.getByTestId("account-cleanup-failed")).toBeVisible({ timeout: 10000 });
    await expect(pageB.getByTestId("account-cleanup-failed")).toBeVisible({ timeout: 10000 });
    expect(await pageA.getByTestId("account-cleanup-failed").innerText()).toBe(FIXED_FAILED);
    // failed 不自动调 cleanup：等一会也不应出现 done。
    await pageA.waitForTimeout(700);
    expect(await pageA.getByTestId("account-cleanup-done").count()).toBe(0);
    expect(await pageA.getByTestId("account-cleanup-page").innerText()).not.toContain("已清理");

    // pageA 点重试 → cleanup/retry → done；pageB 通过 storage 广播（或 4s 轮询）收敛。
    await pageA.getByTestId("account-cleanup-retry").click();
    await expect(pageA.getByTestId("account-cleanup-done")).toBeVisible({ timeout: 15000 });
    expect(await pageA.getByTestId("account-cleanup-done").innerText()).toBe(FIXED_DONE);
    await expect(pageB.getByTestId("account-cleanup-done")).toBeVisible({ timeout: 10000 });
    expect(await pageB.getByTestId("account-cleanup-done").innerText()).toBe(FIXED_DONE);
    await context.close();
  });
});
