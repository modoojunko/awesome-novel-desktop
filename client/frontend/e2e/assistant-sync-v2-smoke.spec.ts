/**
 * c-agent-client-sync 5.1/6.2 浏览器 smoke：v2-only 隔离栈。
 *
 * 隔离前提（不碰共享栈/真实数据）：
 *   E2E_BASE_URL      = http://127.0.0.1:15174   （vite dev，v2-only）
 *   E2E_S_API         = http://127.0.0.1:19001/api/web
 *   E2E_CLIENT_DATA   = <隔离数据目录>/client   （含 config.json；必须显式给出）
 *
 * 证明三件事：
 *   1) 新注册的测试账号能写进隔离栈 config 并以浏览器会话打开书架/写作台；
 *   2) 打开写作台时浏览器真的请求 /api/assistant/v2（snapshot、follow），不是旧路径；
 *   3) 真实后端的 v2 队列项在 Aui2Dock 可见，输入区存在。
 */
import { test, expect, type Locator, type Page } from "@playwright/test";
import { randomUUID } from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { cleanupSessionNovels, writeConfigAtomic } from "./helpers";
import { entitlementFor } from "./tier-features";

const ORIGIN = process.env.E2E_BASE_URL || "";
const S_API = process.env.E2E_S_API || "http://127.0.0.1:19001/api/web";
const CLIENT_DATA = process.env.E2E_CLIENT_DATA || "";
const CONFIG_PATH = CLIENT_DATA ? path.join(CLIENT_DATA, "config.json") : "";
const PASSWORD = "TestPass789!";
const SMOKE_TEXT = "v2 smoke: 队列里应该能看到这条消息";
const CAPTURE_DIR = path.resolve(process.cwd(), "../../docs/arc/captures/agent-harness-v2");

async function realShot(page: Page, name: string, scrollTo?: Locator) {
  // 评审截图用高视口：让右栏队列编辑态/回执完整入镜，截完恢复，不影响后续交互。
  const previous = page.viewportSize();
  await page.setViewportSize({ width: 1280, height: 1100 });
  if (scrollTo) await scrollTo.evaluate((el) => el.scrollIntoView({ block: "center" }));
  await page.waitForTimeout(200);
  fs.mkdirSync(CAPTURE_DIR, { recursive: true });
  await page.screenshot({ path: path.join(CAPTURE_DIR, `${name}.png`), fullPage: false });
  if (previous) await page.setViewportSize(previous);
}

const authHeaders = (token: string) => ({
  Authorization: `Bearer ${token}`,
  "Content-Type": "application/json",
});

let token = "";
let username = "";
let bookId = "";
let originalConfig = "";
let created = false;
let inboxId = "";

async function registerAndLogin(): Promise<string> {
  username = `e2e_vcs_${Date.now()}_${randomUUID().slice(0, 8)}`;
  const reg = await fetch(`${S_API}/register`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      username,
      password: PASSWORD,
      security_question: "最喜欢的颜色",
      security_answer: "蓝色",
    }),
  });
  const rb = (await reg.json()) as { code: number; data?: unknown };
  if (rb.code !== 0) throw new Error(`S端 register 失败: ${JSON.stringify(rb)}`);
  const login = await fetch(`${S_API}/login`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ username, password: PASSWORD }),
  });
  const lb = (await login.json()) as { code: number; data?: { token?: string } };
  if (lb.code !== 0 || !lb.data?.token) {
    throw new Error(`S端 login 失败: ${JSON.stringify(lb)}`);
  }
  return lb.data.token;
}

async function waitForToken(tries = 30) {
  for (let i = 0; i < tries; i += 1) {
    const r = await fetch(`${ORIGIN}/api/novels`, { headers: authHeaders(token) }).catch(
      () => null,
    );
    if (r?.ok) return;
    await new Promise((resolve) => setTimeout(resolve, 200));
  }
  throw new Error("隔离 client-backend 未读到新写入的 token");
}

test.describe("assistant sync v2 浏览器 smoke（隔离栈）", () => {
  test.skip(
    !ORIGIN || !CLIENT_DATA,
    "需要 E2E_BASE_URL 与 E2E_CLIENT_DATA 指向隔离的 v2 vite + client-backend 栈",
  );

  test.beforeAll(async () => {
    originalConfig = fs.readFileSync(CONFIG_PATH, "utf-8");
    token = await registerAndLogin();
    const cfg = JSON.parse(originalConfig) as Record<string, unknown>;
    cfg.token = token;
    cfg.username = username;
    cfg.tier = "trial";
    cfg.entitlement = entitlementFor("trial");
    cfg.expires_at = "2099-12-31";
    cfg.last_login_at = new Date().toISOString();
    cfg.pc_hash = randomUUID().replace(/-/g, "");
    writeConfigAtomic(CONFIG_PATH, JSON.stringify(cfg, null, 2));
    await waitForToken();

    const create = await fetch(`${ORIGIN}/api/novels`, {
      method: "POST",
      headers: authHeaders(token),
      body: JSON.stringify({ name: `e2e-vcs-v2-${Date.now()}`, source: "manual" }),
    });
    if (!create.ok) throw new Error(`建书失败: ${create.status} ${await create.text()}`);
    const body = (await create.json()) as {
      id?: string;
      data?: { id?: string };
    };
    bookId = body.data?.id ?? body.id ?? "";
    if (!bookId) throw new Error(`建书响应没有 id: ${JSON.stringify(body)}`);
    created = true;

    // 先经真实 v2 命令入口落一条 queue/inbox，页面随后应显示 v2 队列面板。
    const requestId = `vcs_smoke_${Date.now()}`;
    const submit = await fetch(`${ORIGIN}/api/assistant/v2/commands`, {
      method: "POST",
      headers: authHeaders(token),
      body: JSON.stringify({
        command_id: requestId,
        request_id: requestId,
        command_type: "submit_input",
        payload: {
          novel_id: bookId,
          thread_key: "vol",
          text: SMOKE_TEXT,
          request_id: requestId,
        },
      }),
    });
    if (!submit.ok) throw new Error(`submit_input 失败: ${submit.status} ${await submit.text()}`);
    const submitted = (await submit.json()) as {
      inbox_id?: string;
      result?: { inbox_id?: string };
    };
    inboxId = submitted.result?.inbox_id ?? submitted.inbox_id ?? "";
    if (!inboxId) throw new Error(`submit_input 回执没有 inbox_id: ${JSON.stringify(submitted)}`);
  });

  test.afterAll(async () => {
    if (created && token) {
      try {
        await cleanupSessionNovels(ORIGIN, token);
      } catch {
        /* 收尾失败不覆盖用例结论 */
      }
    }
    if (originalConfig) {
      try {
        writeConfigAtomic(CONFIG_PATH, originalConfig);
      } catch {
        /* ignore */
      }
    }
  });

  test("写作台以 v2 请求打开、队列可见、输入区在", async ({ page }, testInfo) => {
    const v2Requests: string[] = [];
    page.on("request", (request) => {
      const url = request.url();
      if (url.includes("/api/assistant/v2/")) v2Requests.push(url);
    });
    await page.addInitScript((t) => localStorage.setItem("auth_token", t), token);
    // 陌生 pc_hash 的 check-auth 会清凭据（e2e 既定口径）：本用例只测 v2 同步 UI。
    await page.route("**/api/auth/check-auth", (route) =>
      route.fulfill({ json: { code: 0, data: {} } }),
    );

    await page.goto(`${ORIGIN}/#/novel/${bookId}`, { waitUntil: "domcontentloaded" });
    await page.keyboard.press("Escape");
    // 写作页签才用 thread_key=vol（设定页是 set:default）；写作 tab 点完 dock 才订阅 vol。
    const writeTab = page.locator(".mtab", { hasText: "写作" }).first();
    await expect(writeTab).toBeVisible({ timeout: 20000 });
    await writeTab.click();
    const dock = page.getByTestId("aui2-dock");
    await expect(dock).toBeVisible({ timeout: 20000 });

    // 真实 store 的 v2 队列（不是 page.route 桩）。
    await expect(page.getByTestId("aui2-queue")).toBeVisible({ timeout: 20000 });
    await expect(page.getByTestId("aui2-queue")).toContainText(SMOKE_TEXT);

    // 浏览器确实走 v2 snapshot + follow（flag 生效的运行时证据）。
    await expect
      .poll(() => v2Requests.some((u) => u.includes(`/threads/vol/snapshot`)), {
        timeout: 15000,
      })
      .toBe(true);
    await expect
      .poll(() => v2Requests.some((u) => u.includes(`/threads/vol/follow`)), {
        timeout: 15000,
      })
      .toBe(true);
    expect(v2Requests.every((u) => u.startsWith(`${ORIGIN}/api/assistant/v2/`))).toBe(
      true,
    );

    // 输入区存在（ChatAnywhere Sender 的 textbox）。
    await expect(dock.getByRole("textbox").first()).toBeVisible();
    await testInfo.attach("v2-smoke", {
      body: await page.screenshot({ fullPage: false }),
      contentType: "image/png",
    });
  });

  test("6.4 队列编辑：自动聚焦、IME 组合中的 Enter 不保存、Ctrl+Enter 真保存、Escape 取消", async ({
    page,
  }) => {
    await page.addInitScript((t) => localStorage.setItem("auth_token", t), token);
    await page.route("**/api/auth/check-auth", (route) =>
      route.fulfill({ json: { code: 0, data: {} } }),
    );
    await page.goto(`${ORIGIN}/#/novel/${bookId}`, { waitUntil: "domcontentloaded" });
    await page.keyboard.press("Escape");
    await page.locator(".mtab", { hasText: "写作" }).first().click();
    const queue = page.getByTestId("aui2-queue");
    await expect(queue).toContainText(SMOKE_TEXT, { timeout: 20000 });

    // 进入编辑态：焦点必须落在编辑框，而不是落回 body。
    await page.getByTestId(`aui2-queue-edit-${inboxId}`).click();
    const textarea = page.getByTestId(`aui2-queue-edit-input-${inboxId}`);
    await expect(textarea).toBeVisible();
    await expect(textarea).toBeFocused();
    await textarea.fill("v2 smoke: 键盘保存后的队列文本");
    await realShot(page, "real-1.2-queue-edit", textarea);

    // 组合输入中的 Ctrl+Enter 是候选确认键，不应触发保存。
    await textarea.evaluate((el) => {
      el.dispatchEvent(
        new KeyboardEvent("keydown", {
          key: "Enter",
          ctrlKey: true,
          isComposing: true,
          bubbles: true,
          cancelable: true,
        }),
      );
    });
    await expect(page.getByTestId("aui2-queue-notice")).toHaveCount(0);
    await expect(textarea).toBeVisible();

    // 组合结束后的 Ctrl+Enter 才真正发 queue_edit。
    await textarea.press("ControlOrMeta+Enter");
    await expect(page.getByTestId("aui2-queue-notice")).toHaveText(
      "已保存这条待处理消息。",
      { timeout: 15000 },
    );
    // 回执在 aria-live 区域（role=status）里播报。
    expect(await page.getByTestId("aui2-queue-notice").getAttribute("role")).toBe(
      "status",
    );
    await expect(queue).toContainText("v2 smoke: 键盘保存后的队列文本");
    await realShot(page, "real-1.2-queue-edited", page.getByTestId("aui2-queue-notice"));

    // 服务端 durable 快照同样已经是编辑后的文本。
    const snap = await (
      await fetch(`${ORIGIN}/api/assistant/v2/books/${bookId}/threads/vol/snapshot`, {
        headers: authHeaders(token),
      })
    ).json();
    const persisted = (snap as { snapshot?: { queue?: { items?: Array<{ id: string; payload?: { text?: string } }> } } })
      .snapshot?.queue?.items?.find((item) => item.id === inboxId);
    expect(persisted?.payload?.text).toBe("v2 smoke: 键盘保存后的队列文本");

    // Escape 取消编辑：不发命令，文本保持编辑前/保存后的值。
    await page.getByTestId(`aui2-queue-edit-${inboxId}`).click();
    const again = page.getByTestId(`aui2-queue-edit-input-${inboxId}`);
    await expect(again).toBeVisible();
    await again.fill("v2 smoke: 这段不应被保存");
    await again.press("Escape");
    await expect(again).toHaveCount(0);
    await expect(queue).toContainText("v2 smoke: 键盘保存后的队列文本");

    // 移除走真实 queue_remove，队列项消失（最后一项移除后队列面板整体退场）。
    await page.getByTestId(`aui2-queue-remove-${inboxId}`).click();
    await expect(page.getByTestId(`aui2-queue-item-${inboxId}`)).toHaveCount(0, {
      timeout: 15000,
    });
    await expect
      .poll(async () => {
        const after = await (
          await fetch(`${ORIGIN}/api/assistant/v2/books/${bookId}/threads/vol/snapshot`, {
            headers: authHeaders(token),
          })
        ).json();
        const items =
          (after as { snapshot?: { queue?: { items?: Array<{ id: string }> } } }).snapshot
            ?.queue?.items ?? [];
        return items.some((item) => item.id === inboxId);
      })
      .toBe(false);
    await realShot(page, "real-1.2-queue-removed");
  });

  test("6.2 多窗口：另一窗口提交的新队列项经 v2 follow/scope 自动出现在两个已打开的写作台", async ({
    page,
  }) => {
    const followUrls = new Map<typeof page, string[]>();
    const prepare = async (p: typeof page) => {
      const urls: string[] = [];
      followUrls.set(p, urls);
      p.on("request", (request) => {
        if (request.url().includes("/api/assistant/v2/")) urls.push(request.url());
      });
      await p.addInitScript((t) => localStorage.setItem("auth_token", t), token);
      await p.route("**/api/auth/check-auth", (route) =>
        route.fulfill({ json: { code: 0, data: {} } }),
      );
      await p.goto(`${ORIGIN}/#/novel/${bookId}`, { waitUntil: "domcontentloaded" });
      await p.keyboard.press("Escape");
      await p.locator(".mtab", { hasText: "写作" }).first().click();
      await expect(p.getByTestId("aui2-dock")).toBeVisible({ timeout: 20000 });
      await p.evaluate(() => {
        (window as unknown as { __vcsNoReload?: number }).__vcsNoReload = 42;
      });
    };
    const other = await page.context().newPage();
    try {
      await prepare(page);
      await prepare(other);
      // 先等两个窗口的 follow 订阅都建立，再注入新队列项；避免 snapshot→follow
      // 之间极短窗口的单调游标竞态造成偶发漏事件（已验证 follow 是 GET 流）。
      for (const p of [page, other]) {
        await expect
          .poll(() => (followUrls.get(p) ?? []).some((u) => u.includes("/follow")), {
            timeout: 15000,
          })
          .toBe(true);
      }
      const text = `v2 multi-window ${Date.now()}`;
      const requestId = `vcs_mw_${Date.now()}`;
      const submit = await fetch(`${ORIGIN}/api/assistant/v2/commands`, {
        method: "POST",
        headers: authHeaders(token),
        body: JSON.stringify({
          command_id: requestId,
          request_id: requestId,
          command_type: "submit_input",
          payload: {
            novel_id: bookId,
            thread_key: "vol",
            text,
            request_id: requestId,
          },
        }),
      });
      expect(submit.status).toBe(200);
      const submitted = (await submit.json()) as {
        inbox_id?: string;
        result?: { inbox_id?: string };
      };
      const inboxId = submitted.result?.inbox_id ?? submitted.inbox_id ?? "";
      expect(inboxId).toBeTruthy();

      // 两个窗口都不刷新（marker 仍在），但都从 v2 事件流收敛到新队列项。
      // 注：scope 事件只带 inbox 元数据；若页面未重取 snapshot，新项文案可能是
      // “内容尚未载入”占位（payloadLoaded=false 的设计语义）。这里断言的是
      // 队列状态跨窗口收敛，不把占位文案当成正文已加载。
      for (const p of [page, other]) {
        await expect(p.getByTestId(`aui2-queue-item-${inboxId}`)).toBeVisible({
          timeout: 20000,
        });
        await expect(p.getByTestId("aui2-queue")).toHaveAttribute(
          "data-queue-state",
          "queued",
        );
        expect(
          await p.evaluate(
            () => (window as unknown as { __vcsNoReload?: number }).__vcsNoReload,
          ),
        ).toBe(42);
      }
    } finally {
      await other.close();
    }
  });
});
