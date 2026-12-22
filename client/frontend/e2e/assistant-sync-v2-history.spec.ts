/**
 * c-agent-client-sync 6.1 浏览器 e2e（真实 v2 API，隔离栈）：
 * - 历史会话只读拒绝输入（textarea 禁用）
 * - continue_session 成功 → 当前切换
 * - 线程忙时 continue_session 守卫（真实 409 thread_not_idle）
 * - 归档会话清空确认/取消 + 清空后迟到 continue_session 被拒
 *
 * 需要 E2E_BASE_URL / E2E_CLIENT_DATA 指向隔离 v2 栈（见 assistant-sync-v2-env.sh）。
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
const CAPTURE_DIR = path.resolve(process.cwd(), "../../docs/arc/captures/agent-harness-v2");

async function realShot(page: Page, name: string) {
  fs.mkdirSync(CAPTURE_DIR, { recursive: true });
  await page.screenshot({ path: path.join(CAPTURE_DIR, `${name}.png`), fullPage: false });
}

let token = "";
let username = "";
let originalConfig = "";

const authHeaders = (t: string) => ({
  Authorization: `Bearer ${t}`,
  "Content-Type": "application/json",
});

async function registerAndLogin(): Promise<string> {
  username = `e2e_h_${Date.now()}_${randomUUID().slice(0, 4)}`;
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

async function apiCreateBook(name: string): Promise<string> {
  const r = await fetch(`${ORIGIN}/api/novels`, {
    method: "POST",
    headers: authHeaders(token),
    body: JSON.stringify({ name, source: "manual" }),
  });
  if (!r.ok) throw new Error(`建书失败 ${r.status}: ${await r.text()}`);
  const body = (await r.json()) as { id?: string; data?: { id?: string } };
  const id = body.data?.id ?? body.id ?? "";
  if (!id) throw new Error("建书响应没有 id");
  return id;
}

async function v2Command(
  type: string,
  payload: Record<string, unknown>,
): Promise<{ status: number; body: Record<string, unknown> }> {
  const rid = `h_${type}_${Date.now()}_${randomUUID().slice(0, 4)}`;
  const r = await fetch(`${ORIGIN}/api/assistant/v2/commands`, {
    method: "POST",
    headers: authHeaders(token),
    body: JSON.stringify({
      command_id: rid,
      request_id: rid,
      command_type: type,
      payload: type === "submit_input" ? { ...payload, request_id: rid } : payload,
    }),
  });
  const text = await r.text();
  let body: Record<string, unknown> = {};
  try {
    body = JSON.parse(text) as Record<string, unknown>;
  } catch {
    body = { raw: text };
  }
  return { status: r.status, body };
}

async function getSnapshot(bookId: string, sessionId?: string) {
  const q = sessionId ? `?session_id=${encodeURIComponent(sessionId)}` : "";
  const r = await fetch(
    `${ORIGIN}/api/assistant/v2/books/${bookId}/threads/${THREAD}/snapshot${q}`,
    { headers: authHeaders(token) },
  );
  if (!r.ok) throw new Error(`snapshot ${r.status}: ${await r.text()}`);
  return (await r.json()) as {
    snapshot: {
      current_session_id: string;
      read_only: boolean;
      history_sessions: Array<{
        id: string;
        archived_at: string | null;
        cleared_at: string | null;
        is_current: boolean;
        read_only: boolean;
      }>;
      queue: { items: Array<{ id: string; status: string }> };
    };
  };
}

/** 建书 → submit_input 落一个会话 → 移除 inbox 使线程空闲 → /new 建新当前会话（旧会话归档只读）。 */
async function makeHistoryScenario(tag: string) {
  const bookId = await apiCreateBook(`e2e-v2-${tag}-${Date.now()}`);
  const sub = await v2Command("submit_input", {
    novel_id: bookId,
    thread_key: THREAD,
    text: `历史消息：${tag}`,
  });
  expect(sub.status, JSON.stringify(sub.body)).toBe(200);
  const afterSubmit = await getSnapshot(bookId);
  for (const item of afterSubmit.snapshot.queue.items) {
    await v2Command("queue_remove", { inbox_id: item.id });
  }
  const created = await v2Command("new", { novel_id: bookId, thread_key: THREAD });
  expect(created.status, JSON.stringify(created.body)).toBe(200);
  const snap = await getSnapshot(bookId);
  const oldSession = snap.snapshot.history_sessions.find((h) => !h.is_current)?.id;
  if (!oldSession) throw new Error("没有归档历史会话");
  return { bookId, oldSession, newSession: snap.snapshot.current_session_id };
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
  await expect(page.getByTestId("aui2-history-open")).toBeVisible({ timeout: 15000 });
}

async function openHistory(page: Page, archivedId: string) {
  const item = page.getByTestId(`aui2-history-item-${archivedId}`);
  // 打开历史后条目会保留；不要重复点 toggle 把面板关掉。
  if (!(await item.isVisible().catch(() => false))) {
    await page.getByTestId("aui2-history-open").click();
  }
  await expect(item).toBeVisible({ timeout: 15000 });
}

test.describe("6.1 client-sync 历史会话浏览器 e2e（真实 API）", () => {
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

  test("历史只读拒绝输入；查看当前恢复可输入；continue_session 成功后 current 切换", async ({
    page,
  }, testInfo) => {
    const { bookId, oldSession, newSession } = await makeHistoryScenario("ro");
    await openWorkbench(page, bookId);
    await openHistory(page, oldSession);
    await realShot(page, "real-1.2-history-list-current");

    await expect(page.getByTestId(`aui2-history-state-${oldSession}`)).toHaveText(
      "已归档",
    );
    await page.getByTestId(`aui2-history-view-${oldSession}`).click();
    await expect(page.getByTestId("aui2-sync-readonly")).toBeVisible({ timeout: 15000 });
    expect(await page.getByTestId("aui2-sync-readonly").innerText()).toBe(
      "当前会话是只读历史，不能发送消息。",
    );
    const input = page.locator('textarea[data-sender-input="true"]').first();
    await expect(input).toBeVisible();
    await expect(input).toBeDisabled();
    await realShot(page, "real-1.2-history-readonly");
    await testInfo.attach("history-readonly", {
      body: await page.screenshot({ fullPage: false }),
      contentType: "image/png",
    });
    // 只读历史里请求 service 的 snapshot 也标只读。
    const roSnap = await getSnapshot(bookId, oldSession);
    expect(roSnap.snapshot.read_only).toBe(true);
    expect(roSnap.snapshot.current_session_id).toBe(newSession);

    await page.getByTestId("aui2-history-current").click();
    await expect(page.getByTestId("aui2-sync-readonly")).toHaveCount(0, {
      timeout: 15000,
    });
    await expect(page.locator('textarea[data-sender-input="true"]').first()).toBeEnabled();

    // continue_session：真实命令 + 回执 + refresh 后 current 切到旧会话。
    await openHistory(page, oldSession);
    await page.getByTestId(`aui2-history-continue-${oldSession}`).click();
    await expect(page.getByTestId("aui2-sync-submit-notice")).toContainText(
      "已继续这段对话，并设为当前对话",
      { timeout: 20000 },
    );
    await expect
      .poll(async () => (await getSnapshot(bookId)).snapshot.current_session_id, {
        timeout: 15000,
      })
      .toBe(oldSession);
  });

  test("线程忙（有待处理队列）时 continue_session 守卫：thread_not_idle 固定文案、current 不变", async ({
    page,
  }) => {
    const { bookId, oldSession, newSession } = await makeHistoryScenario("busy");
    await openWorkbench(page, bookId);
    await openHistory(page, oldSession);

    // 用真实 API 制造线程不空闲（有队列项）。
    const sub = await v2Command("submit_input", {
      novel_id: bookId,
      thread_key: THREAD,
      text: "忙时别切历史",
    });
    expect(sub.status).toBe(200);
    await page.getByTestId(`aui2-history-continue-${oldSession}`).click();
    await expect(page.getByTestId("aui2-sync-notice")).toContainText(
      "这个页签还有助手在运行，或还有待处理消息，暂时不能继续这段历史对话。请等它结束，或先停止并处理完这些消息。",
      { timeout: 20000 },
    );
    expect(await page.getByTestId("aui2-sync-notice").getAttribute("data-status")).toBe(
      "blocked",
    );
    await page.getByTestId("aui2-sync-notice").scrollIntoViewIfNeeded();
    await realShot(page, "real-1.2-history-busy-blocked");
    await expect(page.getByTestId("aui2-current-view")).toBeVisible();
    await expect(page.getByTestId("aui2-queue-view")).toBeVisible();
    expect((await getSnapshot(bookId)).snapshot.current_session_id).toBe(newSession);
  });

  test("归档清空：固定确认弹层、取消不发命令、确认后条目消失；迟到 continue_session 被拒", async ({
    page,
  }) => {
    const { bookId, oldSession, newSession } = await makeHistoryScenario("clear");
    await openWorkbench(page, bookId);
    await openHistory(page, oldSession);
    await expect(page.getByTestId(`aui2-history-clear-${newSession}`)).toHaveCount(0);

    await page.getByTestId(`aui2-history-clear-${oldSession}`).click();
    const dialog = page.getByTestId("aui2-history-clear-dialog");
    await expect(dialog).toBeVisible();
    expect(await dialog.innerText()).toContain("清空这段对话？");
    expect(await dialog.innerText()).toContain(
      "将永久删除这段对话中的消息、过程、卡片和待确认内容，无法恢复。",
    );
    await realShot(page, "real-1.2-history-clear-dialog");
    await page.getByTestId("aui2-history-clear-cancel").click();
    await expect(dialog).toHaveCount(0);
    await expect(page.getByTestId(`aui2-history-item-${oldSession}`)).toBeVisible();

    await page.getByTestId(`aui2-history-clear-${oldSession}`).click();
    await page.getByTestId("aui2-history-clear-confirm").click();
    await expect(page.getByTestId("aui2-sync-submit-notice")).toContainText(
      "已清空这段对话。",
      { timeout: 20000 },
    );
    await expect(page.getByTestId(`aui2-history-item-${oldSession}`)).toHaveCount(0, {
      timeout: 15000,
    });
    await page.getByTestId("aui2-sync-submit-notice").scrollIntoViewIfNeeded();
    await realShot(page, "real-1.2-history-cleared");
    expect((await getSnapshot(bookId)).snapshot.current_session_id).toBe(newSession);

    // 迟到操作：旧会话已清空后 continue_session 被后端拒绝。
    const late = await v2Command("continue_session", {
      session_id: oldSession,
      expected_current_session_id: newSession,
    });
    expect(late.status).toBe(409);
    expect((late.body as { code?: string }).code).toBe("session_unavailable");
  });

  test("陈旧 current_session 指针竞态：另一窗口 /new 后旧列表点继续 → 409 current_session_changed + 刷新出口", async ({
    page,
  }) => {
    const { bookId, oldSession, newSession } = await makeHistoryScenario("race");
    // 屏住 follow，让当前窗口的 store 停留在旧 current（newSession）；随后外部窗口改 current。
    await page.route(
      `**/api/assistant/v2/books/${bookId}/threads/${THREAD}/follow*`,
      () => {
        /* 故意不响应：保持旧 store，不把外部 /new 的 scope 事件送进来 */
      },
    );
    await page.addInitScript((t) => localStorage.setItem("auth_token", t), token);
    await page.route("**/api/auth/check-auth", (route) =>
      route.fulfill({ json: { code: 0, data: {} } }),
    );
    await page.goto(`${ORIGIN}/#/novel/${bookId}`, { waitUntil: "domcontentloaded" });
    await page.keyboard.press("Escape");
    await page.locator(".mtab", { hasText: "写作" }).first().click();
    await expect(page.getByTestId("aui2-dock")).toBeVisible({ timeout: 20000 });
    await expect(page.getByTestId("aui2-history-open")).toBeVisible({ timeout: 15000 });
    // 等首轮 snapshot/overview/scope dataset 全部完成后，再让外部窗口改 current；
    // 否则仍在飞的 overview/scope 会在 /new 之后回来把 store 悄悄更新成新 current。
    await expect(page.getByTestId("aui2-ctx-meter")).toBeVisible({ timeout: 15000 });
    await page.waitForTimeout(800);

    // 另一窗口（Node API）把 current 从 newSession 再切到新会话 C。
    const switched = await v2Command("new", { novel_id: bookId, thread_key: THREAD });
    expect(switched.status, JSON.stringify(switched.body)).toBe(200);
    const afterNew = await getSnapshot(bookId);
    const newest = afterNew.snapshot.current_session_id;
    expect(newest).not.toBe(newSession);

    await page.getByTestId("aui2-history-open").click();
    await expect(page.getByTestId(`aui2-history-item-${oldSession}`)).toBeVisible({
      timeout: 15000,
    });
    // UI 仍以为 current=newSession，点击历史继续 → 400/409 current_session_changed。
    await page.getByTestId(`aui2-history-continue-${oldSession}`).click();
    await expect(page.getByTestId("aui2-sync-notice")).toContainText(
      "当前状态已变化，请刷新后再试",
      { timeout: 20000 },
    );
    expect(await page.getByTestId("aui2-sync-notice").getAttribute("data-status")).toBe(
      "rejected",
    );
    await expect(page.getByTestId("aui2-history-refresh")).toBeVisible();
    // 没悄悄把 current 切到 oldSession；服务端 current 仍是 C。
    expect((await getSnapshot(bookId)).snapshot.current_session_id).toBe(newest);

    await page.getByTestId("aui2-history-refresh").click();
    await expect
      .poll(async () => {
        const mark = page.getByTestId(`aui2-history-current-mark-${newest}`);
        return (await mark.count()) > 0;
      }, { timeout: 20000 })
      .toBe(true);
  });

  test("跨窗口 current 收敛：窗口 A continue_session 成功后，窗口 B 经 thread.current_session_changed 就地换 current 标记，无需刷新", async ({
    page,
  }) => {
    const { bookId, oldSession, newSession } = await makeHistoryScenario("mwcur");
    const followA = page.waitForRequest(
      (req) => decodeURIComponent(req.url()).includes(`/threads/${THREAD}/follow`),
      { timeout: 30000 },
    );
    await openWorkbench(page, bookId);
    await followA;
    const other = await page.context().newPage();
    try {
      const followB = other.waitForRequest(
        (req) => decodeURIComponent(req.url()).includes(`/threads/${THREAD}/follow`),
        { timeout: 30000 },
      );
      await openWorkbench(other, bookId);
      await followB;
      await openHistory(page, oldSession);
      await openHistory(other, oldSession);
      await expect(page.getByTestId(`aui2-history-current-mark-${newSession}`)).toBeVisible({
        timeout: 15000,
      });
      await expect(
        other.getByTestId(`aui2-history-current-mark-${newSession}`),
      ).toBeVisible({ timeout: 15000 });
      await other.evaluate(() => {
        (window as unknown as { __vcsNoReload?: number }).__vcsNoReload = 42;
      });

      await page.getByTestId(`aui2-history-continue-${oldSession}`).click();
      await expect(page.getByTestId("aui2-sync-submit-notice")).toContainText(
        "已继续这段对话，并设为当前对话",
        { timeout: 20000 },
      );
      await expect
        .poll(async () => (await getSnapshot(bookId)).snapshot.current_session_id, {
          timeout: 15000,
        })
        .toBe(oldSession);

      // 窗口 B 没刷新：旧 current 标记消失、改标到 oldSession（scope 事件驱动）。
      await expect(other.getByTestId(`aui2-history-current-mark-${oldSession}`)).toBeVisible({
        timeout: 20000,
      });
      await expect(other.getByTestId(`aui2-history-current-mark-${newSession}`)).toHaveCount(0);
      expect(
        await other.evaluate(
          () => (window as unknown as { __vcsNoReload?: number }).__vcsNoReload,
        ),
      ).toBe(42);
      await expect(other.getByTestId(`aui2-history-state-${oldSession}`)).toHaveText(
        "当前",
      );
    } finally {
      await other.close();
    }
  });
});
