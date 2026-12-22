/**
 * c-agent-policy-approval 4.2 浏览器 e2e（真实 API + 隔离 DB seed）：
 * - 书级授权：UI 切到 allow_book 后跨线程、新会话继承；其它书不受影响
 * - 跨账号：B 账号看不到 A 的书，且 B 的书档位默认 confirm_each；切回 A 后 A 仍 allow_book
 * - 运行中切档：已存在的 run.policy_snapshot(confirm_each) 冻结不变，书级 grants 变 allow_book；
 *   UI 明确提示“新档位从下一轮对话生效”。
 *
 * 测试账号用隔离 config 的 tier=max/entitlement=max（allow_book 仅 MAX 可设）。
 */
import { test, expect, type Page } from "@playwright/test";
import { randomUUID } from "node:crypto";
import { execFileSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { cleanupSessionNovels, writeConfigAtomic } from "./helpers";
import { entitlementFor } from "./tier-features";

const ORIGIN = process.env.E2E_BASE_URL || "";
const S_API = process.env.E2E_S_API || "http://127.0.0.1:19001/api/web";
const CLIENT_DATA = process.env.E2E_CLIENT_DATA || "";
const CONFIG_PATH = CLIENT_DATA ? path.join(CLIENT_DATA, "config.json") : "";
const CONTAINER = process.env.E2E_CLIENT_CONTAINER || "vcs-e2e-client-backend";
const PASSWORD = "TestPass789!";
const THREAD = "vol";

let token = "";
let username = "";
let originalConfig = "";

const authHeaders = (t: string) => ({
  Authorization: `Bearer ${t}`,
  "Content-Type": "application/json",
});

async function registerAndLogin(prefix: string): Promise<{ token: string; username: string }> {
  const u = `${prefix}_${Date.now()}_${randomUUID().slice(0, 4)}`;
  const reg = await fetch(`${S_API}/register`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      username: u,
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
    body: JSON.stringify({ username: u, password: PASSWORD }),
  });
  const lb = (await login.json()) as { code: number; data?: { token?: string } };
  if (lb.code !== 0 || !lb.data?.token) throw new Error(`S端 login 失败: ${JSON.stringify(lb)}`);
  return { token: lb.data.token, username: u };
}

function configFor(t: string, u: string, tier = "max"): string {
  const cfg = JSON.parse(originalConfig) as Record<string, unknown>;
  cfg.token = t;
  cfg.username = u;
  cfg.tier = tier;
  cfg.entitlement = entitlementFor(tier);
  cfg.expires_at = "2099-12-31";
  cfg.last_login_at = new Date().toISOString();
  cfg.pc_hash = randomUUID().replace(/-/g, "");
  return JSON.stringify(cfg, null, 2);
}

function writeConfigFor(t: string, u: string, tier = "max") {
  writeConfigAtomic(CONFIG_PATH, configFor(t, u, tier));
}

async function waitForToken(t = token) {
  for (let i = 0; i < 30; i += 1) {
    const r = await fetch(`${ORIGIN}/api/novels`, { headers: authHeaders(t) }).catch(
      () => null,
    );
    if (r?.ok) return;
    await new Promise((resolve) => setTimeout(resolve, 200));
  }
  throw new Error("隔离 client-backend 未读到新写入的 token");
}

async function v2Command(
  t: string,
  type: string,
  payload: Record<string, unknown>,
) {
  const rid = `p_${type}_${Date.now()}_${randomUUID().slice(0, 4)}`;
  const r = await fetch(`${ORIGIN}/api/assistant/v2/commands`, {
    method: "POST",
    headers: authHeaders(t),
    body: JSON.stringify({
      command_id: rid,
      request_id: rid,
      command_type: type,
      payload: type === "submit_input" ? { ...payload, request_id: rid } : payload,
    }),
  });
  return { status: r.status, body: (await r.json().catch(() => ({}))) as Record<string, unknown> };
}

async function createBook(t: string, name: string): Promise<string> {
  const r = await fetch(`${ORIGIN}/api/novels`, {
    method: "POST",
    headers: authHeaders(t),
    body: JSON.stringify({ name, source: "manual" }),
  });
  if (!r.ok) throw new Error(`建书失败 ${r.status}: ${await r.text()}`);
  const body = (await r.json()) as { id?: string; data?: { id?: string } };
  const id = body.data?.id ?? body.id ?? "";
  if (!id) throw new Error("建书响应没有 id");
  return id;
}

async function submitInput(t: string, bookId: string, threadKey: string, text: string) {
  const res = await v2Command(t, "submit_input", {
    novel_id: bookId,
    thread_key: threadKey,
    text,
  });
  if (res.status !== 200) throw new Error(`submit 失败 ${JSON.stringify(res.body)}`);
  return res;
}

type Snap = {
  snapshot?: {
    grants?: { tier?: string };
    active_run?: { id: string; policy_snapshot?: Record<string, unknown> } | null;
    queue?: { items?: Array<{ id: string }> };
    current_session_id?: string;
    history_sessions?: Array<{ id: string; is_current: boolean }>;
  };
};

async function getSnapshot(t: string, bookId: string, threadKey = THREAD) {
  const r = await fetch(
    `${ORIGIN}/api/assistant/v2/books/${bookId}/threads/${encodeURIComponent(threadKey)}/snapshot`,
    { headers: authHeaders(t) },
  );
  const body = (await r.json().catch(() => ({}))) as Snap;
  return { status: r.status, body };
}

async function clearQueue(t: string, bookId: string) {
  const s = (await getSnapshot(t, bookId)).body;
  for (const item of s.snapshot?.queue?.items ?? []) {
    await v2Command(t, "queue_remove", { inbox_id: item.id });
  }
}

function runPython(script: string) {
  execFileSync("docker", ["exec", "-i", CONTAINER, "python3", "-"], {
    input: script,
    stdio: ["pipe", "pipe", "inherit"],
  });
}

function seedActiveRun(opts: {
  bookId: string;
  sessionId: string;
  runId: string;
  policySnapshot: Record<string, unknown>;
}) {
  const data = Buffer.from(
    JSON.stringify({
      runId: opts.runId,
      userId: username,
      bookId: opts.bookId,
      sessionId: opts.sessionId,
      policy: JSON.stringify(opts.policySnapshot),
    }),
  ).toString("base64");
  const py = [
    "import sqlite3, json, base64",
    `data = json.loads(base64.b64decode(${JSON.stringify(data)}).decode())`,
    "con = sqlite3.connect('/app/data/novel-dev.db')",
    "con.execute('INSERT OR REPLACE INTO agent_runs (id,user_id,novel_id,thread_key,session_id,status,policy_snapshot_json,model_snapshot_json) VALUES (?,?,?,?,?,?,?,?)', (data['runId'], data['userId'], data['bookId'], 'vol', data['sessionId'], 'running', data['policy'], '{}'))",
    "con.commit(); con.close()",
  ].join("\n");
  runPython(py);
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

async function switchAllowBookViaUi(page: Page) {
  await expect(page.getByTestId("aui2-auth-pill")).toContainText("每写必确认", {
    timeout: 20000,
  });
  await page.getByTestId("aui2-auth-pill").click();
  await page.getByTestId("aui2-auth-item-allow_book").click();
  await expect(page.getByTestId("aui2-auth-notice")).toHaveText(
    "新档位从下一轮对话生效；正在进行的一轮仍按开始时的授权设置执行。",
    { timeout: 20000 },
  );
}

test.describe("policy 4.2 浏览器 e2e（隔离栈）", () => {
  test.skip(!ORIGIN || !CLIENT_DATA, "需要 E2E_BASE_URL 与 E2E_CLIENT_DATA 指向隔离 v2 栈");

  test.beforeAll(async () => {
    originalConfig = fs.readFileSync(CONFIG_PATH, "utf-8");
    const account = await registerAndLogin("e2e_pol");
    token = account.token;
    username = account.username;
    writeConfigFor(token, username, "max");
    await waitForToken();
  });

  test.afterAll(async () => {
    const current = fs.readFileSync(CONFIG_PATH, "utf-8");
    if (originalConfig) {
      try {
        writeConfigAtomic(CONFIG_PATH, originalConfig);
      } catch {
        /* ignore */
      }
    }
    if (current) {
      try {
        await cleanupSessionNovels(ORIGIN, token);
      } catch {
        /* ignore */
      }
    }
  });

  test("UI 切 allow_book 后跨线程/新会话继承；跨书隔离；跨账号看不到且默认档位独立", async ({
    page,
  }) => {
    const bookA1 = await createBook(token, `e2e-v2-pol-a1-${Date.now()}`);
    await submitInput(token, bookA1, THREAD, "policy 前端态");
    await clearQueue(token, bookA1);

    await openWorkbench(page, bookA1);
    await switchAllowBookViaUi(page);
    let snap = (await getSnapshot(token, bookA1)).body;
    expect(snap.snapshot?.grants?.tier).toBe("allow_book");
    await expect(page.getByTestId("aui2-auth-pill")).toContainText("自动执行·本书内");

    // 新会话继承（/new）
    const n = await v2Command(token, "new", { novel_id: bookA1, thread_key: THREAD });
    expect(n.status, JSON.stringify(n.body)).toBe(200);
    snap = (await getSnapshot(token, bookA1)).body;
    expect(snap.snapshot?.grants?.tier).toBe("allow_book");

    // 另一线程继承（chat 线程新会话）
    await submitInput(token, bookA1, "chat", "policy 跨线程");
    const chatSnap = (await getSnapshot(token, bookA1, "chat")).body;
    expect(chatSnap.snapshot?.grants?.tier).toBe("allow_book");

    // 跨书：新书 B 不继承 A 的 allow_book，仍 confirm_each
    const bookA2 = await createBook(token, `e2e-v2-pol-a2-${Date.now()}`);
    await submitInput(token, bookA2, THREAD, "policy 跨书");
    let other = (await getSnapshot(token, bookA2)).body;
    expect(other.snapshot?.grants?.tier).toBe("confirm_each");
    // 反过来也不互相污染
    expect((await getSnapshot(token, bookA1)).body.snapshot?.grants?.tier).toBe(
      "allow_book",
    );

    // 跨账号：B 账号看不到 A 的书；B 自己的书档位不受 A 的 allow_book 影响。
    const b = await registerAndLogin("e2e_polb");
    const savedAConfig = fs.readFileSync(CONFIG_PATH, "utf-8");
    try {
      writeConfigFor(b.token, b.username, "max");
      await waitForToken(b.token);
      const denied = await getSnapshot(b.token, bookA1);
      expect([403, 404]).toContain(denied.status);
      const bookB = await createBook(b.token, `e2e-v2-pol-b-${Date.now()}`);
      await submitInput(b.token, bookB, THREAD, "policy 跨账号");
      const bSnap = (await getSnapshot(b.token, bookB)).body;
      expect(bSnap.snapshot?.grants?.tier).toBe("confirm_each");
    } finally {
      writeConfigAtomic(CONFIG_PATH, savedAConfig);
      await waitForToken(token);
    }
    expect((await getSnapshot(token, bookA1)).body.snapshot?.grants?.tier).toBe(
      "allow_book",
    );
  });

  test("运行中切档：已存在 run 的 policy_snapshot（confirm_each）冻结，书级 grants 更新并提示下一轮生效", async ({
    page,
  }) => {
    const bookId = await createBook(token, `e2e-v2-pol-run-${Date.now()}`);
    await submitInput(token, bookId, THREAD, "policy 运行中切档");
    await clearQueue(token, bookId);
    const beforeSnap = (await getSnapshot(token, bookId)).body;
    const sessionId = beforeSnap.snapshot?.current_session_id ?? "";
    if (!sessionId) throw new Error("没有当前会话");
    const runId = `run-pol-${randomUUID().slice(0, 8)}`;
    const policySnapshot = {
      version: 1,
      tier: "max",
      is_member: true,
      features: ["assistant-execute"],
      grants: { tier: "confirm_each" },
      captured_at: "2026-12-16T00:30:00+00:00",
    };
    seedActiveRun({ bookId, sessionId, runId, policySnapshot });

    const before = (await getSnapshot(token, bookId)).body;
    expect(before.snapshot?.active_run?.id).toBe(runId);
    expect(before.snapshot?.active_run?.policy_snapshot).toEqual(policySnapshot);
    expect(before.snapshot?.grants?.tier).toBe("confirm_each");

    await openWorkbench(page, bookId);
    await switchAllowBookViaUi(page);

    const after = (await getSnapshot(token, bookId)).body;
    expect(after.snapshot?.grants?.tier).toBe("allow_book");
    // 关键：运行中的 run 快照没被切档改写。
    expect(after.snapshot?.active_run?.id).toBe(runId);
    expect(after.snapshot?.active_run?.policy_snapshot).toEqual(policySnapshot);
    expect(
      (after.snapshot?.active_run?.policy_snapshot as { grants?: { tier?: string } })
        ?.grants?.tier,
    ).toBe("confirm_each");
    await expect(page.getByTestId("aui2-auth-pill")).toContainText("自动执行·本书内");
  });

  test("跨窗口 grants 收敛：窗口 A 经 UI 切 allow_book → 窗口 B 接受 grants.changed 就地更新，无需刷新", async ({
    page,
  }) => {
    const bookId = await createBook(token, `e2e-v2-pol-mw-${Date.now()}`);
    await submitInput(token, bookId, THREAD, "policy 跨窗口授权");
    await clearQueue(token, bookId);
    const followA = page.waitForRequest(
      (req) => req.url().includes(`/threads/${THREAD}/follow`),
      { timeout: 30000 },
    );
    await openWorkbench(page, bookId);
    await followA;
    const other = await page.context().newPage();
    try {
      const followB = other.waitForRequest(
        (req) => req.url().includes(`/threads/${THREAD}/follow`),
        { timeout: 30000 },
      );
      await openWorkbench(other, bookId);
      await followB;
      await expect(page.getByTestId("aui2-auth-pill")).toContainText("每写必确认", {
        timeout: 20000,
      });
      await expect(other.getByTestId("aui2-auth-pill")).toContainText("每写必确认", {
        timeout: 20000,
      });
      await other.evaluate(() => {
        (window as unknown as { __vcsNoReload?: number }).__vcsNoReload = 42;
      });

      await switchAllowBookViaUi(page);
      await expect(page.getByTestId("aui2-auth-pill")).toContainText(
        "自动执行·本书内",
      );
      // 窗口 B 不点任何刷新/入口，纯靠 grants.changed scope 事件收敛。
      await expect(other.getByTestId("aui2-auth-pill")).toContainText(
        "自动执行·本书内",
        { timeout: 20000 },
      );
      expect(
        await other.evaluate(
          () => (window as unknown as { __vcsNoReload?: number }).__vcsNoReload,
        ),
      ).toBe(42);
      expect((await getSnapshot(token, bookId)).body.snapshot?.grants?.tier).toBe(
        "allow_book",
      );
    } finally {
      await other.close();
    }
  });
});
