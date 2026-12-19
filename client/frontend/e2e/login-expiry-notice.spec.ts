/**
 * 评审取证：普通登录过期（非账号已删除清理）。
 * 401 统一出口 handleAuthExpiry 只清登录凭据，回登录页显示固定过期提示；
 * 不出现账号已删除清理页/清理文案。截图保存到 docs/arc/captures/agent-harness-v2/。
 */
import { test, expect } from "@playwright/test";
import fs from "node:fs";
import path from "node:path";

const CAPTURE_DIR = path.resolve(process.cwd(), "../../docs/arc/captures/agent-harness-v2");

test("普通登录过期：401 只清登录凭据、回登录页并显示固定过期提示（不出现清理页）", async ({
  page,
}) => {
  await page.addInitScript(() => {
    localStorage.setItem("auth_token", "expired-token");
    localStorage.setItem("auth_username", "expired-user");
    // 评审截图环境：避免首访「写作能力准备中」锁屏弹窗盖住登录页（非被测对象）。
    localStorage.setItem(
      "pack-modal-dismissed",
      JSON.stringify({ install: true, updateVersion: "2026.12.01-1" }),
    );
  });
  await page.route("**/api/prompt-pack/probe", (route) =>
    route.fulfill({
      json: {
        installed_version: "2026.12.01-1",
        latest_version: "2026.12.01-1",
        update_available: false,
        source: "pack",
      },
    }),
  );
  await page.route("**/api/auth/check-auth", (route) =>
    route.fulfill({ json: { code: 0, data: {} } }),
  );
  await page.route("**/api/novels", (route) =>
    route.fulfill({ status: 401, json: { detail: "登录已过期" } }),
  );
  await page.goto("/#/novels");
  await expect(page.getByRole("button", { name: "打开浏览器登录" })).toBeVisible({
    timeout: 15000,
  });
  const notice = page.getByRole("status").filter({ hasText: "登录已过期，请重新登录。" });
  await expect(notice).toBeVisible({ timeout: 5000 });
  await expect(page.getByTestId("account-cleanup-page")).toHaveCount(0);
  await expect(page.getByRole("button", { name: "不登录也能备份作品" })).toBeVisible();
  expect(await page.evaluate(() => localStorage.getItem("auth_token"))).toBeNull();
  expect(page.url()).toContain("/#/login");
  await page.waitForTimeout(1000);
  fs.mkdirSync(CAPTURE_DIR, { recursive: true });
  await page.screenshot({
    path: path.join(CAPTURE_DIR, "real-1.2-login-expired.png"),
    fullPage: false,
  });
});
