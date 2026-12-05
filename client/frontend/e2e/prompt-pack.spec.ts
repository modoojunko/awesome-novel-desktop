import fs from "fs";
import path from "path";
import { randomUUID } from "crypto";
import { test, expect, type Page } from "@playwright/test";
import { cleanupSessionNovels, stableClick } from "./helpers";

/**
 * 写作能力（提示词包）四态 E2E——现行活链版（旧 PromptPackCard 卡随死组件退役）。
 *
 * 口径（PromptPackModal × NovelListPage 静默探测）：
 * - 探测未装（非 dev）→ 自动首装弹窗（modal 自行 POST /check 开跑＋1s 轮询 status）；
 *   status failed→失败态「写作能力没有就绪」＋「重新获取」（pack-retry）→ ready 后 done 收口；
 * - status tier_denied→「去升级」走 member-block 全局升级出口；
 * - 探测已装 ready＝全静默（不自动弹窗；账号菜单「写作能力」hint「已就绪 vX」）。
 *
 * 打桩口径与 expiry-notice 同源（verify 桩驱动；probe/check/status 本地桩避免真同步）。
 * 真链（假 CDN＋测试签名钥的 force 模式）见 backend 侧 test_prompt_pack_sync。
 */

const ORIGIN = process.env.E2E_BASE_URL || "http://localhost:5174";
const S_API = process.env.E2E_S_API || "http://127.0.0.1:19000/api/web";
const CONFIG_PATH = path.join(
  process.env.E2E_CLIENT_DATA || path.join(process.cwd(), "..", "..", ".docker-data", "client"),
  "config.json",
);
const TEST_PASSWORD = ["TestPass", "789!"].join("");

/** fail-fast 网络断言（评审后补：后端出错立刻点名，不再挂到用例超时无法定位） */
async function mustOk(r: Response, what: string): Promise<any> {
  const body = await r.json().catch(() => ({}));
  if (!r.ok || (body && typeof body === "object" && "code" in body && body.code !== 0)) {
    throw new Error(`${what} 失败: HTTP ${r.status} ${JSON.stringify(body).slice(0, 300)}`);
  }
  return body;
}

type PackStub = { phase: string; reason?: string; tier?: string; version?: string };

async function sRegisterAndLogin() {
  const name = `e2e_pack_${Date.now()}_${randomUUID().slice(0, 8)}`;
  const reg = await fetch(`${S_API}/register`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      username: name,
      password: TEST_PASSWORD,
      security_question: "最喜欢的颜色",
      security_answer: "蓝色",
    }),
  });
  const regBody = await mustOk(reg, "S端 register");
  const login = await fetch(`${S_API}/login`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ username: name, password: TEST_PASSWORD }),
  });
  const loginBody = await mustOk(login, "S端 login");
  return { token: loginBody.data.token as string, username: name };
}

async function writeOAuthSession(t: string, u: string) {
  // 独立数据目录首跑 config.json 可能不存在（后端懒创建）：从空配置起步，
  // 恢复时按 existed 还原或删除（与 prompt-pack-onboard.spec 同款）
  const existed = fs.existsSync(CONFIG_PATH);
  const original = existed ? fs.readFileSync(CONFIG_PATH, "utf-8") : "{}";
  const cfg = JSON.parse(original);
  cfg.token = t;
  cfg.username = u;
  cfg.tier = "pro";
  delete cfg.expires_at;
  cfg.last_login_at = new Date().toISOString();
  cfg.pc_hash = randomUUID().replace(/-/g, "");
  fs.writeFileSync(CONFIG_PATH, JSON.stringify(cfg, null, 2));
  return () => {
    if (existed) fs.writeFileSync(CONFIG_PATH, original);
    else fs.rmSync(CONFIG_PATH, { force: true });
  };
}

/** verify / check-auth / prompt-pack 本地端点全桩；packStub 可随轮次变化。 */
async function stubPack(
  page: Page,
  packStub: () => PackStub,
  statusStub?: () => PackStub,
  token?: string,
  probeStub?: () => Record<string, unknown>,
) {
  // AuthGuard 判据＝localStorage token（config-page.spec 同款种子）；缺种子会落登录页
  if (token) await page.addInitScript((t) => localStorage.setItem("auth_token", t), token);
  const verify = () => ({
    valid: true,
    tier: "pro",
    is_member: true,
    expired: false,
    trial_remaining_days: 0,
    prompt_pack: packStub(),
  });
  await page.route("**/api/auth/verify", (r) => r.fulfill({ json: verify() }));
  await page.route("**/api/auth/check-auth", (r) => r.fulfill({ json: { code: 0, data: {} } }));
  await page.route("**/api/prompt-pack/check", (r) => r.fulfill({ json: { started: true } }));
  await page.route("**/api/prompt-pack/status", (r) =>
    r.fulfill({ json: (statusStub ?? packStub)() }),
  );
  // 书架静默探测（NovelListPage）：默认「已装 ready」＝全静默；探测桩随用例覆写
  await page.route("**/api/prompt-pack/probe", (r) =>
    r.fulfill({
      json: probeStub?.() ?? {
        installed_version: "7",
        latest_version: "7",
        update_available: false,
        source: "pack",
      },
    }),
  );
}

async function seedBook(page: Page, token: string): Promise<string> {
  const auth = { Authorization: `Bearer ${token}` };
  await page.goto(`${ORIGIN}/#/novels`);
  await stableClick(page.getByRole("button", { name: "新建作品" }).first());
  await page.locator("input#bkTitle").fill(`e2e-pack-${Date.now()}`);
  await page.getByRole("button", { name: "创建，去定题材" }).click();
  await page.waitForURL(/#\/novel\/[0-9a-fA-F-]+/);
  const pid = page.url().match(/#\/novel\/([0-9a-fA-F-]+)/)![1];
  const base = `${ORIGIN}/api/novels/${pid}`;
  await mustOk(
    await fetch(`${base}/volumes`, {
      method: "POST",
      headers: { "Content-Type": "application/json", ...auth },
      body: JSON.stringify({ title: "第一卷" }),
    }),
    "建卷",
  );
  await mustOk(
    await fetch(`${base}/volumes/vol-1/chapters`, {
      method: "POST",
      headers: { "Content-Type": "application/json", ...auth },
      body: JSON.stringify({ title: "渡口" }),
    }),
    "建章",
  );
  return pid;
}

test.describe("写作能力（提示词包）四态", () => {
  test("failed：自动首装弹窗→重新获取→轮询到 ready 后 done 收口", async ({ page }) => {
    test.setTimeout(90_000);
    const { token, username } = await sRegisterAndLogin();
    const restore = await writeOAuthSession(token, username);
    try {
      let st: PackStub = { phase: "failed", reason: "cdn_unreachable", tier: "pro" };
      await stubPack(
        page,
        () => ({ ...st, tier: "pro", version: "7" }),
        () => ({ ...st, tier: "pro", version: "7" }),
        token,
        // 书架探测＝未装（非 dev）→ 自动首装弹窗（modal 自行 POST /check 开跑）
        () => ({ installed_version: "", latest_version: "", update_available: false, source: "pack" }),
      );
      await page.goto(`${ORIGIN}/#/novels`);

      // check 已触发＋轮询 status=failed → 失败态：未就绪文案＋「重新获取」
      await expect(page.getByTestId("pack-retry")).toBeVisible({ timeout: 20_000 });
      await expect(page.getByText("写作能力没有就绪")).toBeVisible();

      // 「重新获取」后 status 转 ready → 轮询命中 → done 收口，关闭即静默
      st = { phase: "ready", version: "7" };
      await page.getByTestId("pack-retry").click();
      await expect(page.getByTestId("pack-done-close")).toBeVisible({ timeout: 20_000 });
      await page.getByTestId("pack-done-close").click();
      await expect(page.locator(".modal")).toHaveCount(0);
    } finally {
      await cleanupSessionNovels(ORIGIN, token);
      restore();
    }
  });

  test("tier_denied：失败态「去升级」走 member-block 全局升级出口", async ({ page }) => {
    test.setTimeout(90_000);
    const { token, username } = await sRegisterAndLogin();
    const restore = await writeOAuthSession(token, username);
    try {
      await stubPack(
        page,
        () => ({ phase: "tier_denied", reason: "tier", tier: "pro", version: "7" }),
        () => ({ phase: "tier_denied", reason: "tier", tier: "pro", version: "7" }),
        token,
        () => ({ installed_version: "", latest_version: "", update_available: false, source: "pack" }),
      );
      await page.goto(`${ORIGIN}/#/novels`);

      // 轮询 status=tier_denied → 失败态转 denied 分支：「去升级」
      const upgrade = page.getByRole("button", { name: "去升级" });
      await expect(upgrade).toBeVisible({ timeout: 20_000 });
      await upgrade.click();
      // member-block 全局升级出口（pack＝MAX 语境，标题「升级套餐解锁」）
      await expect(
        page.getByRole("dialog").getByRole("heading", { name: "升级套餐解锁" }),
      ).toBeVisible({ timeout: 10_000 });
    } finally {
      await cleanupSessionNovels(ORIGIN, token);
      restore();
    }
  });

  test("ready：全静默（不自动弹窗；菜单 hint「已就绪」）", async ({ page }) => {
    test.setTimeout(90_000);
    const { token, username } = await sRegisterAndLogin();
    const restore = await writeOAuthSession(token, username);
    try {
      await stubPack(
        page,
        () => ({ phase: "ready", tier: "pro", version: "7" }),
        undefined,
        token,
        // 书架探测＝已装 ready → 无更新不弹窗
        () => ({ installed_version: "7", latest_version: "7", update_available: false, source: "pack" }),
      );
      await page.goto(`${ORIGIN}/#/novels`);

      // 探测 settled 后仍无任何弹窗（全静默）
      await page.waitForTimeout(2_500);
      await expect(page.locator(".modal")).toHaveCount(0);

      // 菜单 hint 读探测缓存与 verify：已就绪 v7
      await page.locator('[data-od-id="acct-trigger"]').click();
      await expect(page.getByTestId("acct-menu-pack-hint")).toHaveText("已就绪 v7", {
        timeout: 10_000,
      });
    } finally {
      await cleanupSessionNovels(ORIGIN, token);
      restore();
    }
  });
});
