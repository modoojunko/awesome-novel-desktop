/**
 * c-agent-client-sync 6.2 浏览器验证（真实 API + 一次性 route 注入）：
 * - 首个 thread snapshot 返回 snapshot_required → manager 重取 snapshot 后恢复，
 *   真实消息出现在 Aui2Dock（验证浏览器运行时不是静默卡死/丢会话）。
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
  username = `e2e_pr_${Date.now()}_${randomUUID().slice(0, 4)}`;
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

async function makeBookWithMessage(tag: string, message: string): Promise<string> {
  const r = await fetch(`${ORIGIN}/api/novels`, {
    method: "POST",
    headers: authHeaders(token),
    body: JSON.stringify({ name: `e2e-v2-${tag}-${Date.now()}`, source: "manual" }),
  });
  if (!r.ok) throw new Error(`建书失败 ${r.status}`);
  const body = (await r.json()) as { id?: string; data?: { id?: string } };
  const bookId = body.data?.id ?? body.id ?? "";
  const rid = `proto_submit_${Date.now()}`;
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
        text: message,
        request_id: rid,
      },
    }),
  });
  if (!sub.ok) throw new Error(`submit 失败 ${sub.status}`);
  // 清 inbox，保持线程空闲（消息仍留在 session 里）。
  const snap = await (
    await fetch(`${ORIGIN}/api/assistant/v2/books/${bookId}/threads/${THREAD}/snapshot`, {
      headers: authHeaders(token),
    })
  ).json();
  for (const item of (snap as { snapshot?: { queue?: { items?: Array<{ id: string }> } } })
    .snapshot?.queue?.items ?? []) {
    const cid = `proto_rm_${Date.now()}_${randomUUID().slice(0, 4)}`;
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

test.describe("6.2 协议注入浏览器 e2e（隔离栈）", () => {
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

  test("首个 thread snapshot 注入 snapshot_required（session_cursor_stale）→ 自动重取并恢复消息", async ({
    page,
  }) => {
    const message = "snapshot_required 重取之后仍要看到这条消息";
    const bookId = await makeBookWithMessage("snapreq", message);
    let snapshotCalls = 0;
    await page.route(
      `**/api/assistant/v2/books/${bookId}/threads/${THREAD}/snapshot*`,
      async (route) => {
        snapshotCalls += 1;
        if (snapshotCalls === 1) {
          return route.fulfill({
            json: {
              kind: "thread_snapshot",
              snapshot_required: true,
              reason: "session_cursor_stale",
              snapshot: null,
              cursor: null,
              scope_cursors: null,
            },
          });
        }
        return route.continue();
      },
    );
    await openWorkbench(page, bookId);

    // 首次 snapshot 被明确拒绝；运行时必须重取真实 snapshot 并把消息渲染出来。
    await expect(page.getByTestId("aui2-dock")).toContainText(message, {
      timeout: 25000,
    });
    expect(snapshotCalls).toBeGreaterThanOrEqual(2);
  });

  test("scope dataset 首次注入 snapshot_required（scope_cursor_stale）→ 重取后消息仍可见", async ({
    page,
  }) => {
    const message = "scope_cursor_stale 恢复后仍要看到这条消息";
    const bookId = await makeBookWithMessage("scopestale", message);
    let scopeCalls = 0;
    await page.route(
      `**/api/assistant/v2/books/${bookId}/scopes/events*`,
      async (route) => {
        scopeCalls += 1;
        if (scopeCalls === 1) {
          const response = await route.fetch();
          const body = (await response.json()) as Record<string, unknown>;
          return route.fulfill({
            response,
            json: {
              ...body,
              snapshot_required: true,
              reason: "scope_cursor_stale",
              scopes: [],
              has_more: false,
            },
          });
        }
        return route.continue();
      },
    );
    await openWorkbench(page, bookId);
    await expect(page.getByTestId("aui2-dock")).toContainText(message, {
      timeout: 25000,
    });
    // 重取可能晚于首条真实消息渲染（退避/轮询时序），轮到第二次才算恢复。
    await expect.poll(() => scopeCalls, { timeout: 25000 }).toBeGreaterThanOrEqual(2);
  });

  test("follow SSE 乱序 + 重复事件：先到 seq+2 缓冲，seq+1 到达后按序排空，最终只出现一张已撤销 effect 卡", async ({
    page,
  }) => {
    const bookId = await makeBookWithMessage("dupe", "乱序重复事件前置消息");
    const snap = (await (
      await fetch(`${ORIGIN}/api/assistant/v2/books/${bookId}/threads/vol/snapshot`, {
        headers: authHeaders(token),
      })
    ).json()) as {
      snapshot: { current_session_id: string; last_event_cursor: { session_seq: number } };
    };
    const sessionId = snap.snapshot.current_session_id;
    const base = snap.snapshot.last_event_cursor?.session_seq ?? 0;
    const effectId = `eff-dupe-${Date.now()}`;
    const mk = (seq: number, type: string, payload: Record<string, unknown>) => ({
      kind: "session_event",
      session_id: sessionId,
      session_seq: seq,
      scope_type: null,
      scope_id: null,
      scope_seq: null,
      thread_key: null,
      global_id: 7000 + seq,
      run_id: "run-dupe",
      type,
      payload,
      created_at: "2026-12-16T00:50:00",
      durable: true,
      cursor: { session_id: sessionId, session_seq: seq },
    });
    const effect = mk(base + 1, "write.effect", {
      effect_id: effectId,
      run_id: "run-dupe",
      tool_call_id: "call-dupe",
      entity_type: "volume",
      entity_id: "vol-dupe",
      field_path: "summary",
      before: "乱序旧值",
      after: "乱序新值",
      version_before: 1,
      version_after: 2,
      undoable: true,
      receipt_message_id: null,
    });
    const undone = mk(base + 2, "write.effect.undone", {
      effect_id: effectId,
      undo_of_effect_id: effectId,
      undo_receipt_message_id: null,
      restored: "乱序旧值",
      replaced: "乱序新值",
      version_before: 2,
      version_after: 3,
    });
    const wire = (frames: unknown[]) =>
      frames.map((frame) => `event: session_event\ndata: ${JSON.stringify(frame)}\n\n`).join("");
    // 先 seq+2（缺 seq+1 → 必须缓冲），并重复投一次；再 seq+1，并重复投一次。
    const body = wire([undone, undone, effect, effect]);
    await page.route(
      `**/api/assistant/v2/books/${bookId}/threads/vol/follow*`,
      (route) =>
        route.fulfill({
          status: 200,
          contentType: "text/event-stream",
          body,
        }),
    );
    await openWorkbench(page, bookId);

    const card = page.getByTestId(`write-effect-${effectId}`);
    await expect(card).toBeVisible({ timeout: 25000 });
    await expect(card).toHaveCount(1);
    // seq+2 曾被缓冲；seq+1 到达并排空后 undo 生效 → 卡片显示已撤销。
    await expect(page.getByTestId(`write-effect-undone-${effectId}`)).toContainText(
      "已撤销",
      { timeout: 25000 },
    );
    await expect(page.getByTestId(`write-effect-undo-${effectId}`)).toHaveCount(0);
  });
});
