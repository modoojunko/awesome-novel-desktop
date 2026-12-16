/**
 * c-agent-client-sync 6.4 浏览器 e2e（真实 API）：
 * - 主输入框 IME 组合期间 Enter 不提交；compositionend 后 Enter 才提交 submit_input
 * - prefers-reduced-motion: reduce 下 chatdock 动画/过渡时长被压到约 0ms
 * - 历史会话按钮 aria-expanded 切换（键盘/辅助技术可读）
 */
import { test, expect, type Page } from "@playwright/test";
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
const THREAD = "vol";

let token = "";
let username = "";
let originalConfig = "";

const authHeaders = (t: string) => ({
  Authorization: `Bearer ${t}`,
  "Content-Type": "application/json",
});

async function registerAndLogin(): Promise<string> {
  username = `e2e_a_${Date.now()}_${randomUUID().slice(0, 4)}`;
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
  const rb = (await reg.json()) as { code: number };
  if (rb.code !== 0) throw new Error(`S端 register 失败: ${JSON.stringify(rb)}`);
  const login = await fetch(`${S_API}/login`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ username, password: PASSWORD }),
  });
  const lb = (await login.json()) as { code: number; data?: { token?: string } };
  if (lb.code !== 0 || !lb.data?.token) throw new Error(`S端 login 失败: ${JSON.stringify(lb)}`);
  return lb.data.token;
}

async function waitForToken() {
  for (let i = 0; i < 30; i += 1) {
    const r = await fetch(`${ORIGIN}/api/novels`, { headers: authHeaders(token) }).catch(
      () => null,
    );
    if (r?.ok) return;
    await new Promise((resolve) => setTimeout(resolve, 200));
  }
  throw new Error("隔离 client-backend 未读到新写入的 token");
}

async function setupBookWithSession(tag: string): Promise<string> {
  const r = await fetch(`${ORIGIN}/api/novels`, {
    method: "POST",
    headers: authHeaders(token),
    body: JSON.stringify({ name: `e2e-v2-${tag}-${Date.now()}`, source: "manual" }),
  });
  if (!r.ok) throw new Error(`建书失败 ${r.status}`);
  const body = (await r.json()) as { id?: string; data?: { id?: string } };
  const bookId = body.data?.id ?? body.id ?? "";
  const rid = `a11y_submit_${Date.now()}`;
  const sub = await fetch(`${ORIGIN}/api/assistant/v2/commands`, {
    method: "POST",
    headers: authHeaders(token),
    body: JSON.stringify({
      command_id: rid,
      request_id: rid,
      command_type: "submit_input",
      payload: {
        novel_id: bookId,
        thread_key: THREAD,
        text: "初始会话消息",
        request_id: rid,
      },
    }),
  });
  if (!sub.ok) throw new Error(`submit 失败 ${sub.status}`);
  // 清掉 inbox，避免线程繁忙干扰输入框可用性。
  const snap = await (
    await fetch(`${ORIGIN}/api/assistant/v2/books/${bookId}/threads/${THREAD}/snapshot`, {
      headers: authHeaders(token),
    })
  ).json();
  for (const item of (snap as { snapshot?: { queue?: { items?: Array<{ id: string }> } } })
    .snapshot?.queue?.items ?? []) {
    const cid = `a11y_rm_${Date.now()}_${randomUUID().slice(0, 4)}`;
    await fetch(`${ORIGIN}/api/assistant/v2/commands`, {
      method: "POST",
      headers: authHeaders(token),
      body: JSON.stringify({
        command_id: cid,
        request_id: cid,
        command_type: "queue_remove",
        payload: { inbox_id: item.id },
      }),
    });
  }
  return bookId;
}

async function openWorkbench(page: Page, bookId: string) {
  await page.addInitScript((t) => localStorage.setItem("auth_token", t), token);
  await page.route("**/api/auth/check-auth", (route) =>
    route.fulfill({ json: { code: 0, data: {} } }),
  );
  await page.goto(`${ORIGIN}/#/novel/${bookId}`, { waitUntil: "domcontentloaded" });
  await page.keyboard.press("Escape");
  await page.locator(".mtab", { hasText: "写作" }).first().click();
  await expect(page.getByTestId("aui2-dock")).toBeVisible({ timeout: 20000 });
}

function isSubmitRequest(url: string, method: string, postData: string | null): boolean {
  if (method !== "POST" || !url.endsWith("/api/assistant/v2/commands")) return false;
  try {
    const body = JSON.parse(postData ?? "{}") as { command_type?: string };
    return body.command_type === "submit_input";
  } catch {
    return false;
  }
}

test.describe("6.4 主输入框 IME / reduced-motion / ARIA 浏览器 e2e", () => {
  test.skip(!ORIGIN || !CLIENT_DATA, "需要 E2E_BASE_URL 与 E2E_CLIENT_DATA 指向隔离 v2 栈");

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
  });

  test.afterAll(async () => {
    if (token) {
      try {
        await cleanupSessionNovels(ORIGIN, token);
      } catch {
        /* ignore */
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

  test("主输入框 IME 组合期间 Enter 不提交；compositionend 后 Enter 才提交", async ({
    page,
  }) => {
    const bookId = await setupBookWithSession("ime");
    const submitRequests: string[] = [];
    page.on("request", (req) => {
      if (isSubmitRequest(req.url(), req.method(), req.postData())) {
        submitRequests.push(req.url());
      }
    });
    await openWorkbench(page, bookId);
    const box = page.getByTestId("aui2-dock").getByRole("textbox").first();
    await expect(box).toBeVisible();
    await expect(box).toBeEnabled();
    await box.click();

    // 真实 IME 组合状态：发送 compositionstart 让 Sender 的 isCompositionRef=true，
    // 输入文字后用 Enter 触发候选确认；本次不应提交。
    await box.evaluate((el) => {
      el.dispatchEvent(new CompositionEvent("compositionstart", { bubbles: true }));
    });
    await page.keyboard.type("输入法组合中的文字");
    await page.keyboard.press("Enter");
    await page.waitForTimeout(800);
    expect(submitRequests).toEqual([]);

    // 结束组合后按 Enter 才是真正发送（走 submit_input）。
    await box.evaluate((el) => {
      el.dispatchEvent(
        new CompositionEvent("compositionend", { bubbles: true, data: "输入法组合中的文字" }),
      );
    });
    await page.keyboard.press("Enter");
    await expect
      .poll(() => submitRequests.length, { timeout: 15000 })
      .toBeGreaterThanOrEqual(1);
  });

  test("prefers-reduced-motion: reduce 下 chatdock 的动画/过渡时长被压到约 0ms；history aria-expanded 切换", async ({
    page,
  }) => {
    const bookId = await setupBookWithSession("motion");
    await page.emulateMedia({ reducedMotion: "reduce" });
    await openWorkbench(page, bookId);

    expect(
      await page.evaluate(() => matchMedia("(prefers-reduced-motion: reduce)").matches),
    ).toBe(true);
    const durations = await page.evaluate(() => {
      const els = [
        document.querySelector(".chatdock"),
        document.querySelector(".chatdock .chatdock-head"),
      ];
      return els.map((el) => {
        if (!el) return null;
        const cs = getComputedStyle(el);
        return {
          anim: cs.animationDuration,
          transition: cs.transitionDuration,
        };
      });
    });
    for (const item of durations) {
      expect(item).toBeTruthy();
      for (const raw of [item!.anim, item!.transition]) {
        const normalized = raw.trim();
        const ms = normalized.endsWith("ms")
          ? parseFloat(normalized)
          : parseFloat(normalized) * 1000;
        // 约定是 0.01ms；允许浏览器序列化为 1e-05s。
        expect(ms).toBeLessThanOrEqual(0.02);
      }
    }

    const historyOpen = page.getByTestId("aui2-history-open");
    await expect(historyOpen).toHaveAttribute("aria-expanded", "false");
    await historyOpen.click();
    await expect(historyOpen).toHaveAttribute("aria-expanded", "true");
    await historyOpen.click();
    await expect(historyOpen).toHaveAttribute("aria-expanded", "false");
  });
});
