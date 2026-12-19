/**
 * c-agent-client-sync 6.1 浏览器 e2e（真实 v2 API + 隔离 DB seed）：
 * - 授权卡 superseded：旧卡只读/失效文案/点击提示/查看新卡聚焦；新卡带“上一张授权卡更新而来”
 * - 记忆确认 / 敏感画像提案：确认、拒绝、修改后确认、撤下，服务端状态 + 卡片终态
 *
 * DB seed 只在 E2E_CLIENT_CONTAINER（隔离 vcs-e2e-client-backend）内执行，
 * 用唯一 id、唯一 book/session，不触碰真实数据。
 */
import { test, expect, type Locator, type Page } from "@playwright/test";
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
const CAPTURE_DIR = path.resolve(process.cwd(), "../../docs/arc/captures/agent-harness-v2");

async function realShot(page: Page, name: string, scrollTo?: Locator) {
  // 评审截图用高视口：让右栏的完整状态卡入镜（默认 720 高时卡面在滚动区外），截完恢复。
  const previous = page.viewportSize();
  await page.setViewportSize({ width: 1280, height: 1400 });
  if (scrollTo) {
    await scrollTo.evaluate((el) =>
      el.scrollIntoView({ block: "start", behavior: "instant" as ScrollBehavior }),
    );
  }
  await page.waitForTimeout(350);
  fs.mkdirSync(CAPTURE_DIR, { recursive: true });
  await page.screenshot({ path: path.join(CAPTURE_DIR, `${name}.png`), fullPage: false });
  if (previous) await page.setViewportSize(previous);
}

let token = "";
let username = "";
let originalConfig = "";

const authHeaders = (t: string) => ({
  Authorization: `Bearer ${t}`,
  "Content-Type": "application/json",
});

async function registerAndLogin(): Promise<string> {
  username = `e2e_c_${Date.now()}_${randomUUID().slice(0, 4)}`;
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

async function v2Command(type: string, payload: Record<string, unknown>) {
  const rid = `c_${type}_${Date.now()}_${randomUUID().slice(0, 4)}`;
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
  return { status: r.status, body: (await r.json().catch(() => ({}))) as Record<string, unknown> };
}

async function getSnapshot(bookId: string) {
  const r = await fetch(`${ORIGIN}/api/assistant/v2/books/${bookId}/threads/${THREAD}/snapshot`, {
    headers: authHeaders(token),
  });
  if (!r.ok) throw new Error(`snapshot ${r.status}: ${await r.text()}`);
  return (await r.json()) as {
    snapshot: {
      current_session_id: string;
      approval_history: Array<Record<string, unknown>>;
      pending_approvals: Array<Record<string, unknown>>;
      session_interactions: Array<{
        id: string;
        status: string;
        revision: number;
        payload: Record<string, unknown>;
      }>;
      history_sessions: Array<{ id: string; is_current: boolean }>;
    };
  };
}

async function createBookWithSession(tag: string) {
  const r = await fetch(`${ORIGIN}/api/novels`, {
    method: "POST",
    headers: authHeaders(token),
    body: JSON.stringify({ name: `e2e-v2-${tag}-${Date.now()}`, source: "manual" }),
  });
  if (!r.ok) throw new Error(`建书失败 ${r.status}`);
  const body = (await r.json()) as { id?: string; data?: { id?: string } };
  const bookId = body.data?.id ?? body.id ?? "";
  const sub = await v2Command("submit_input", {
    novel_id: bookId,
    thread_key: THREAD,
    text: `卡片场景：${tag}`,
  });
  if (sub.status !== 200) throw new Error(`submit 失败 ${JSON.stringify(sub.body)}`);
  const snap = await getSnapshot(bookId);
  const queueSnap = (await (
    await fetch(`${ORIGIN}/api/assistant/v2/books/${bookId}/threads/${THREAD}/snapshot`, {
      headers: authHeaders(token),
    })
  ).json()) as { snapshot: { queue: { items: Array<{ id: string }> } } };
  for (const item of queueSnap.snapshot.queue.items) {
    await v2Command("queue_remove", { inbox_id: item.id });
  }
  return { bookId, sessionId: snap.snapshot.current_session_id };
}

function runPython(script: string) {
  execFileSync("docker", ["exec", "-i", CONTAINER, "python3", "-"], {
    input: script,
    stdio: ["pipe", "pipe", "inherit"],
  });
}

function b64Json(value: unknown): string {
  return Buffer.from(JSON.stringify(value)).toString("base64");
}

function seedRows(payload: { approvals?: Record<string, unknown>[]; interactions?: Record<string, unknown>[] }) {
  const py = [
    "import sqlite3, json, base64",
    `data = json.loads(base64.b64decode(${JSON.stringify(b64Json(payload))}).decode())`,
    "con = sqlite3.connect('/app/data/novel-dev.db')",
    "cur = con.cursor()",
    "for row in data.get('approvals', []):",
    "    cols = list(row.keys())",
    "    cur.execute('INSERT OR REPLACE INTO agent_approvals (' + ','.join(cols) + ') VALUES (' + ','.join('?' for _ in cols) + ')', [row[c] for c in cols])",
    "for row in data.get('interactions', []):",
    "    cols = list(row.keys())",
    "    cur.execute('INSERT OR REPLACE INTO agent_interactions (' + ','.join(cols) + ') VALUES (' + ','.join('?' for _ in cols) + ')', [row[c] for c in cols])",
    "con.commit(); con.close()",
  ].join("\n");
  runPython(py);
}

function seedRunningRun(bookId: string, sessionId: string) {
  const data = Buffer.from(
    JSON.stringify({ bookId, sessionId, username, runId: "run-1" }),
  ).toString("base64");
  const py = [
    "import sqlite3, json, base64",
    `data = json.loads(base64.b64decode(${JSON.stringify(data)}).decode())`,
    "con = sqlite3.connect('/app/data/novel-dev.db')",
    "con.execute('INSERT OR REPLACE INTO agent_runs (id,user_id,novel_id,thread_key,session_id,status) VALUES (?,?,?,?,?,?)', (data['runId'], data['username'], data['bookId'], 'vol', data['sessionId'], 'running'))",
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

test.describe("6.1 client-sync 授权/记忆卡片浏览器 e2e（真实 API + DB seed）", () => {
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

  test("审批 superseded：旧卡只读且点击提示、查看新卡聚焦；新卡带“由上一张授权卡更新而来”", async ({
    page,
  }, testInfo) => {
    const { bookId, sessionId } = await createBookWithSession("appr");
    const sfx = randomUUID().slice(0, 8);
    const oldId = `ap-old-${sfx}`;
    const newId = `ap-new-${sfx}`;
    const shared = {
      user_id: username,
      novel_id: bookId,
      thread_key: THREAD,
      session_id: sessionId,
      message_id: "m-a0",
      run_id: "run-1",
      tool_call_id: "call-1",
      tool_name: "update_setting",
      preview_json: JSON.stringify({ field: "x" }),
      human_only: 0,
      expires_at: "2099-01-01 00:00:00",
      created_at: "2026-12-16 00:00:01",
      decided_at: null,
      decided_by: null,
      tool_policy_hash: "tph-1",
      origin: "runtime",
      legacy_status: null,
    };
    seedRows({
      approvals: [
        {
          ...shared,
          id: oldId,
          args_hash: "hash-old",
          args_json: JSON.stringify({ field: "x", value: "old" }),
          preview_hash: "ph-old",
          status: "superseded",
          target_versions_json: JSON.stringify({ "chapter:1": 1 }),
          binding_hash: "bind-old",
          supersedes_approval_id: null,
          superseded_by_approval_id: newId,
          superseded_at: "2026-12-16 00:00:02",
        },
        {
          ...shared,
          id: newId,
          args_hash: "hash-new",
          args_json: JSON.stringify({ field: "x", value: "new" }),
          preview_hash: "ph-new",
          status: "pending",
          target_versions_json: JSON.stringify({ "chapter:1": 2 }),
          binding_hash: "bind-new",
          supersedes_approval_id: oldId,
          superseded_by_approval_id: null,
          superseded_at: null,
        },
      ],
    });
    await openWorkbench(page, bookId);

    const oldCard = page.locator(`[data-approval-id="${oldId}"]`);
    const newCard = page.locator(`[data-approval-id="${newId}"]`);
    await expect(oldCard).toBeVisible({ timeout: 20000 });
    await expect(newCard).toBeVisible();

    expect(await oldCard.innerText()).toContain("已失效 · 需重新确认");
    await expect(oldCard.getByTestId("aui2-gate-superseded-body")).toContainText(
      "这一步的内容已经变化，之前的授权不再适用。请在新的授权卡上确认后才会执行。",
    );
    expect(await oldCard.getByTestId("aui2-gate-superseded-label").innerText()).toBe(
      "由新的授权卡替代",
    );
    await expect(oldCard.getByTestId("aui2-gate-approve")).toHaveCount(0);
    await expect(oldCard.getByTestId("aui2-gate-deny")).toHaveCount(0);

    await expect(newCard.getByTestId("aui2-gate-supersedes-banner")).toContainText(
      "内容已变化，请重新确认。",
    );
    expect(await newCard.getByTestId("aui2-gate-supersedes-old").innerText()).toBe(
      "由上一张授权卡更新而来",
    );
    await expect(newCard.getByTestId("aui2-gate-approve")).toBeVisible();

    // 点旧卡的非按钮区域：只提示，不发任何命令。
    const commandsBefore: string[] = [];
    page.on("request", (req) => {
      if (req.url().includes("/api/assistant/v2/commands") && req.method() === "POST") {
        commandsBefore.push(req.url());
      }
    });
    await oldCard.locator(".cd-card-head").click();
    await expect(oldCard.getByTestId("aui2-gate-stale-click-hint")).toHaveText(
      "这张授权卡已经失效，请查看新的授权卡。",
    );
    await oldCard.getByTestId("aui2-gate-new-link").click();
    await expect(newCard).toBeFocused();
    expect(commandsBefore).toEqual([]);
    await realShot(page, "real-1.2-approval-superseded", newCard);
    await testInfo.attach("approval-superseded", {
      body: await page.screenshot({ fullPage: false }),
      contentType: "image/png",
    });
  });

  test("记忆确认四动作 + 敏感画像提案：真实命令后卡片终态与服务端快照一致", async ({
    page,
  }, testInfo) => {
    const { bookId, sessionId } = await createBookWithSession("ix");
    const sfx = randomUUID().slice(0, 8);
    const mk = (key: string, kind: string, text: string, target: string) => ({
      id: `ix-${key}-${sfx}`,
      user_id: username,
      novel_id: bookId,
      session_id: sessionId,
      kind,
      payload_json: JSON.stringify({
        original_text: text,
        final_text: text,
        target: null,
        validation: null,
        edited_by: null,
        edited_at: null,
      }),
      source_message_id: null,
      source_run_id: null,
      consent_kind: null,
      consent_message_id: null,
      target_key: target,
      status: "pending",
      created_at: "2026-12-16 00:00:03",
      updated_at: "2026-12-16 00:00:03",
      decided_at: null,
      decided_by: null,
      superseded_by_id: null,
      revision: 1,
    });
    const ids = {
      confirm: `ix-confirm-${sfx}`,
      deny: `ix-deny-${sfx}`,
      edit: `ix-edit-${sfx}`,
      withdraw: `ix-withdraw-${sfx}`,
      profile: `ix-profile-${sfx}`,
    };
    seedRows({
      interactions: [
        { ...mk("confirm", "writing_rule_confirm", "每次写正文前先列大纲", `rule:${sfx}:1`), id: ids.confirm },
        { ...mk("deny", "writing_rule_confirm", "每段都要超过 500 字", `rule:${sfx}:2`), id: ids.deny },
        { ...mk("edit", "writing_rule_confirm", "对话要短", `rule:${sfx}:3`), id: ids.edit },
        { ...mk("withdraw", "writing_rule_confirm", "主角总是先笑", `rule:${sfx}:4`), id: ids.withdraw },
        { ...mk("profile", "profile_proposal", "喜欢冷硬派叙述", `profile:${sfx}:1`), id: ids.profile },
      ],
    });
    await openWorkbench(page, bookId);

    const card = (id: string) => page.locator(`[data-interaction-id="${id}"]`);
    for (const id of Object.values(ids)) {
      await expect(card(id)).toBeVisible({ timeout: 20000 });
    }

    // 评审取证（c-agent-kb-memory 4.1）：pending 记忆确认卡 + 敏感画像提案四动作
    {
      const dir = path.resolve(process.cwd(), "../../docs/arc/captures/agent-harness-v2");
      fs.mkdirSync(dir, { recursive: true });
      // 拉高视口让右栏对话区露出整张卡（默认 720 高时消息区太矮，卡被输入区截断）
      await page.setViewportSize({ width: 1280, height: 1100 });
      // 先滚到第一张「写作规矩确认」卡顶（四按钮 pending 卡完整入镜）
      await card(ids.confirm).evaluate((el) => el.scrollIntoView({ block: "start" }));
      await page.waitForTimeout(300);
      const shot = await page.screenshot({ fullPage: false });
      fs.writeFileSync(path.join(dir, "4.1-memory-confirm-cards-pending.png"), shot);
      await testInfo.attach("memory-confirm-cards-pending", {
        body: shot,
        contentType: "image/png",
      });
      // 再滚到敏感画像提案卡（确认并写入画像 / 不写入 / 修改 / 撤下）
      await card(ids.profile).evaluate((el) => el.scrollIntoView({ block: "start" }));
      await page.waitForTimeout(300);
      const shot2 = await page.screenshot({ fullPage: false });
      fs.writeFileSync(path.join(dir, "4.1-memory-profile-proposal-card.png"), shot2);
      await testInfo.attach("memory-profile-proposal-card", {
        body: shot2,
        contentType: "image/png",
      });
      await page.setViewportSize({ width: 1280, height: 720 });
    }

    // 1) 确认写作规矩
    const c1 = card(ids.confirm);
    expect(await c1.getByTestId("chat-interaction-status").innerText()).toBe("待确认");
    // 键盘可达：确认按钮是原生 button，focus 后 Enter 触发同一 approve 命令。
    const confirmA = c1.getByTestId("chat-interaction-confirm");
    expect(await confirmA.evaluate((el) => el.tagName)).toBe("BUTTON");
    await confirmA.focus();
    await expect(confirmA).toBeFocused();
    const refreshAfterConfirm = page.waitForResponse(
      (resp) =>
        resp.url().includes(`/threads/${THREAD}/snapshot`) &&
        resp.request().method() === "GET",
      { timeout: 15000 },
    );
    await page.keyboard.press("Enter");
    await expect(c1.getByTestId("chat-interaction-status")).toHaveText("已记住 · 用于正文", {
      timeout: 20000,
    });
    await expect
      .poll(async () => {
        const s = await getSnapshot(bookId);
        return s.snapshot.session_interactions.find((i) => i.id === ids.confirm)?.status;
      })
      .toBe("approved");
    // 等这一轮的 refreshThread 快照真正返回并落到 store，再点下一张卡
    // （避免并发 snapshot 与下一张卡的 receipt 竞态导致测试页回到 pending）。
    await refreshAfterConfirm;
    await page.waitForTimeout(200);
    await realShot(page, "real-1.2-memory-approved", c1);

    // 2) 不记住
    const c2 = card(ids.deny);
    await c2.getByTestId("chat-interaction-deny").click();
    await expect(c2.getByTestId("chat-interaction-status")).toHaveText("未记住", {
      timeout: 20000,
    });
    await expect
      .poll(async () => {
        const s = await getSnapshot(bookId);
        return s.snapshot.session_interactions.find((i) => i.id === ids.deny)?.status;
      })
      .toBe("denied");
    await realShot(page, "real-1.2-memory-denied", c2);

    // 3) 修改后确认：把原文改掉再确认
    const c3 = card(ids.edit);
    await c3.getByTestId("chat-interaction-edit").click();
    const editInput = c3.getByTestId("chat-interaction-edit-input");
    await expect(editInput).toBeVisible();
    await expect(editInput).toBeFocused();
    await editInput.fill("作者改过的写作规矩：对话留白");
    await c3.getByTestId("chat-interaction-confirm").click();
    await expect(c3.getByTestId("chat-interaction-status")).toHaveText("已记住 · 用于正文", {
      timeout: 20000,
    });
    expect(await c3.innerText()).toContain("作者改过的写作规矩：对话留白");
    await expect
      .poll(async () => {
        const s = await getSnapshot(bookId);
        const row = s.snapshot.session_interactions.find((i) => i.id === ids.edit);
        return row?.status === "approved" && row?.payload?.final_text === "作者改过的写作规矩：对话留白";
      })
      .toBe(true);
    await realShot(page, "real-1.2-memory-approved-edited", c3);

    // 4) 撤下
    const c4 = card(ids.withdraw);
    await c4.getByTestId("chat-interaction-withdraw").click();
    await expect(c4.getByTestId("chat-interaction-status")).toHaveText("已撤下，未保存", {
      timeout: 20000,
    });
    await expect
      .poll(async () => {
        const s = await getSnapshot(bookId);
        return s.snapshot.session_interactions.find((i) => i.id === ids.withdraw)?.status;
      })
      .toBe("withdrawn");
    await realShot(page, "real-1.2-memory-withdrawn", c4);

    // 5) 敏感画像提案：画像专用按钮文案 + 画像终态
    const c5 = card(ids.profile);
    expect(await c5.getByTestId("chat-interaction-confirm").innerText()).toBe(
      "确认并写入画像",
    );
    expect(await c5.getByTestId("chat-interaction-deny").innerText()).toBe("不写入");
    await c5.getByTestId("chat-interaction-confirm").click();
    await expect(c5.getByTestId("chat-interaction-status")).toHaveText(
      "已写入作家画像 · 仅用于助手起草",
      { timeout: 20000 },
    );
    await expect
      .poll(async () => {
        const s = await getSnapshot(bookId);
        return s.snapshot.session_interactions.find((i) => i.id === ids.profile)?.status;
      })
      .toBe("approved");
    await realShot(page, "real-1.2-memory-profile-approved", c5);
  });

  test("记忆确认终态投影：expired「已失效」/ superseded「已由新的确认卡替代」只读（DB seed）", async ({
    page,
  }) => {
    const { bookId, sessionId } = await createBookWithSession("ix-terminal");
    const sfx = randomUUID().slice(0, 8);
    const mk = (key: string, status: string) => ({
      id: `ix-${key}-${sfx}`,
      user_id: username,
      novel_id: bookId,
      session_id: sessionId,
      kind: status === "superseded" ? "profile_proposal" : "writing_rule_confirm",
      payload_json: JSON.stringify({
        original_text: `终态卡片文案：${status}`,
        final_text: `终态卡片文案：${status}`,
        target: null,
        validation: null,
        edited_by: null,
        edited_at: null,
      }),
      source_message_id: null,
      source_run_id: null,
      consent_kind: null,
      consent_message_id: null,
      target_key: `rule:${sfx}:${key}`,
      status,
      created_at: "2026-12-16 00:00:03",
      updated_at: "2026-12-16 00:00:03",
      decided_at: "2026-12-16 00:00:04",
      decided_by: username,
      superseded_by_id: null,
      revision: 2,
    });
    const expiredId = `ix-expired-${sfx}`;
    const supersededId = `ix-superseded-${sfx}`;
    seedRows({
      interactions: [
        { ...mk("expired", "expired"), id: expiredId },
        { ...mk("superseded", "superseded"), id: supersededId },
      ],
    });
    await openWorkbench(page, bookId);
    const expired = page.locator(`[data-interaction-id="${expiredId}"]`);
    const superseded = page.locator(`[data-interaction-id="${supersededId}"]`);
    await expect(expired).toBeVisible({ timeout: 20000 });
    await expect(expired.getByTestId("chat-interaction-status")).toHaveText(
      "已失效 · 依据已变化",
    );
    await expect(expired.getByTestId("chat-interaction-confirm")).toHaveCount(0);
    await expect(expired.getByTestId("chat-interaction-deny")).toHaveCount(0);
    await expect(superseded.getByTestId("chat-interaction-status")).toHaveText(
      "已由新的确认卡替代",
    );
    await expect(superseded.getByTestId("chat-interaction-confirm")).toHaveCount(0);
    await expect(superseded.getByTestId("chat-interaction-deny")).toHaveCount(0);
    await realShot(page, "real-1.2-memory-expired-superseded", expired);
  });

  test("旧卡迟到点击 approve 收到 409：显示固定失效文案并触发 refreshThread snapshot 重取", async ({
    page,
  }) => {
    const { bookId, sessionId } = await createBookWithSession("stale409");
    const sfx = randomUUID().slice(0, 8);
    const id = `ap-stale-${sfx}`;
    seedRows({
      approvals: [
        {
          id,
          user_id: username,
          novel_id: bookId,
          thread_key: THREAD,
          session_id: sessionId,
          message_id: "m-a0",
          run_id: "run-1",
          tool_call_id: "call-1",
          tool_name: "update_setting",
          args_hash: "hash-stale",
          args_json: JSON.stringify({ field: "x", value: "stale" }),
          preview_json: JSON.stringify({ field: "x" }),
          preview_hash: "ph-stale",
          human_only: 0,
          status: "pending",
          expires_at: "2099-01-01 00:00:00",
          created_at: "2026-12-16 00:00:01",
          decided_at: null,
          decided_by: null,
          target_versions_json: JSON.stringify({ "chapter:1": 1 }),
          tool_policy_hash: "tph-1",
          binding_hash: "bind-stale",
          supersedes_approval_id: null,
          superseded_by_approval_id: null,
          superseded_at: null,
          origin: "runtime",
          legacy_status: null,
        },
      ],
    });
    await openWorkbench(page, bookId);
    const card = page.locator(`[data-approval-id="${id}"]`);
    await expect(card).toBeVisible({ timeout: 20000 });
    await expect(card.getByTestId("aui2-gate-approve")).toBeVisible();
    await expect(card.getByTestId("aui2-gate-deny")).toBeVisible();

    let snapCount = 0;
    page.on("request", (req) => {
      if (req.url().includes(`/threads/${THREAD}/snapshot`)) snapCount += 1;
    });
    const snapBefore = snapCount;
    let approveAttempts = 0;
    await page.route("**/api/assistant/v2/commands", async (route) => {
      const req = route.request();
      let type = "";
      try {
        type = (JSON.parse(req.postData() ?? "{}") as { command_type?: string })
          .command_type ?? "";
      } catch {
        /* ignore */
      }
      if (type === "approve") {
        approveAttempts += 1;
        return route.fulfill({
          status: 409,
          contentType: "application/json",
          body: JSON.stringify({
            ok: false,
            code: "approval_state_conflict",
            message: "这张授权卡已经失效，请查看新的授权卡。",
            details: {},
            retryable: false,
          }),
        });
      }
      return route.continue();
    });

    await card.getByTestId("aui2-gate-approve").click();
    await expect(card.getByTestId("aui2-gate-error")).toHaveText(
      "这张授权卡已经失效，请查看新的授权卡。",
      { timeout: 20000 },
    );
    expect(approveAttempts).toBe(1);
    // 409 之后仍按服务端快照对齐（refreshThread）。
    await expect.poll(() => snapCount, { timeout: 15000 }).toBeGreaterThan(snapBefore);
    // 没有把失败误当批准成功：服务端仍是 pending，卡面仍可重新点击。
    await expect(card.getByTestId("aui2-gate-approve")).toBeVisible();
  });

  test("迟到点击真实过期授权卡：后端先收口 expired，refresh snapshot 后卡面显示“已过期 · 这一步没有执行”", async ({
    page,
  }) => {
    const { bookId, sessionId } = await createBookWithSession("late-expire");
    const sfx = randomUUID().slice(0, 8);
    const id = `ap-exp-${sfx}`;
    // 有活跃 run 时才轮到 expires_at 收口；否则会先按 run 非活跃判 cancelled。
    seedRunningRun(bookId, sessionId);
    seedRows({
      approvals: [
        {
          id,
          user_id: username,
          novel_id: bookId,
          thread_key: THREAD,
          session_id: sessionId,
          message_id: "m-a0",
          run_id: "run-1",
          tool_call_id: "call-1",
          tool_name: "update_setting",
          args_hash: "hash-exp",
          args_json: JSON.stringify({ field: "x", value: "expired" }),
          preview_json: JSON.stringify({ field: "x" }),
          preview_hash: "ph-exp",
          human_only: 0,
          status: "pending",
          // 已经过期：作者迟到批准时，后端负责把它收口为 expired。
          expires_at: "2020-01-01 00:00:00",
          created_at: "2026-12-16 00:00:01",
          decided_at: null,
          decided_by: null,
          target_versions_json: JSON.stringify({ "chapter:1": 1 }),
          tool_policy_hash: "tph-1",
          binding_hash: "bind-exp",
          supersedes_approval_id: null,
          superseded_by_approval_id: null,
          superseded_at: null,
          origin: "runtime",
          legacy_status: null,
        },
      ],
    });
    await openWorkbench(page, bookId);
    const card = page.locator(`[data-approval-id="${id}"]`);
    await expect(card).toBeVisible({ timeout: 20000 });
    await expect(card.getByTestId("aui2-gate-approve")).toBeVisible();
    await card.getByTestId("aui2-gate-approve").click();

    await expect(card.getByTestId("aui2-gate-status")).toHaveText(
      "已过期 · 这一步没有执行",
      { timeout: 20000 },
    );
    await expect(card.getByTestId("aui2-gate-approve")).toHaveCount(0);
    await expect(card.getByTestId("aui2-gate-deny")).toHaveCount(0);

    const after = await getSnapshot(bookId);
    const row = after.snapshot.approval_history.find((a) => a.id === id);
    expect(row?.status).toBe("expired");
    expect(after.snapshot.pending_approvals.some((a) => a.id === id)).toBe(false);
  });

  test("记忆确认多窗口：窗口 A 点确认 → 窗口 B 经 follow/scope 就地变已记住，无需刷新", async ({
    page,
  }) => {
    const { bookId, sessionId } = await createBookWithSession("ix-multi");
    const sfx = randomUUID().slice(0, 8);
    const id = `ix-mw-${sfx}`;
    seedRows({
      interactions: [
        {
          id,
          user_id: username,
          novel_id: bookId,
          session_id: sessionId,
          kind: "writing_rule_confirm",
          payload_json: JSON.stringify({
            original_text: "多窗口记忆确认文案",
            final_text: "多窗口记忆确认文案",
            target: null,
            validation: null,
            edited_by: null,
            edited_at: null,
          }),
          source_message_id: null,
          source_run_id: null,
          consent_kind: null,
          consent_message_id: null,
          target_key: `rule:${sfx}:mw`,
          status: "pending",
          created_at: "2026-12-16 00:00:03",
          updated_at: "2026-12-16 00:00:03",
          decided_at: null,
          decided_by: null,
          superseded_by_id: null,
          revision: 1,
        },
      ],
    });
    const other = await page.context().newPage();
    const followA = page.waitForRequest(
      (req) => req.url().includes("/threads/vol/follow"),
      { timeout: 30000 },
    );
    const followB = other.waitForRequest(
      (req) => req.url().includes("/threads/vol/follow"),
      { timeout: 30000 },
    );
    try {
      await openWorkbench(page, bookId);
      await other.addInitScript((t) => localStorage.setItem("auth_token", t), token);
      await other.route("**/api/auth/check-auth", (route) =>
        route.fulfill({ json: { code: 0, data: {} } }),
      );
      await other.goto(`${ORIGIN}/#/novel/${bookId}`, { waitUntil: "domcontentloaded" });
      await other.keyboard.press("Escape");
      await other.locator(".mtab", { hasText: "写作" }).first().click();
      await expect(other.getByTestId("aui2-dock")).toBeVisible({ timeout: 20000 });
      await Promise.all([followA, followB]);

      const cardA = page.locator(`[data-interaction-id="${id}"]`);
      const cardB = other.locator(`[data-interaction-id="${id}"]`);
      await expect(cardA).toBeVisible({ timeout: 20000 });
      await expect(cardB).toBeVisible({ timeout: 20000 });
      await other.evaluate(() => {
        (window as unknown as { __vcsNoReload?: number }).__vcsNoReload = 42;
      });

      await cardA.getByTestId("chat-interaction-confirm").click();
      await expect(cardA.getByTestId("chat-interaction-status")).toHaveText(
        "已记住 · 用于正文",
        { timeout: 20000 },
      );
      // 窗口 B 不刷新就收敛（follow scope event）。
      await expect(cardB.getByTestId("chat-interaction-status")).toHaveText(
        "已记住 · 用于正文",
        { timeout: 20000 },
      );
      expect(
        await other.evaluate(
          () => (window as unknown as { __vcsNoReload?: number }).__vcsNoReload,
        ),
      ).toBe(42);
      await expect
        .poll(async () => {
          const s = await getSnapshot(bookId);
          return s.snapshot.session_interactions.find((i) => i.id === id)?.status;
        })
        .toBe("approved");
    } finally {
      await other.close();
    }
  });

  test("只读历史里的 pending 授权卡 / 记忆确认卡：仍显示状态但无任何可操作按钮，输入区禁用", async ({
    page,
  }, testInfo) => {
    const { bookId, sessionId: oldSession } = await createBookWithSession("rocard");
    const created = await v2Command("new", { novel_id: bookId, thread_key: THREAD });
    expect(created.status, JSON.stringify(created.body)).toBe(200);
    const snap = await getSnapshot(bookId);
    expect(snap.snapshot.current_session_id).not.toBe(oldSession);
    expect(snap.snapshot.current_session_id).toBeTruthy();

    const sfx = randomUUID().slice(0, 8);
    const approvalId = `ap-ro-${sfx}`;
    const interactionId = `ix-ro-${sfx}`;
    seedRows({
      approvals: [
        {
          id: approvalId,
          user_id: username,
          novel_id: bookId,
          thread_key: THREAD,
          session_id: oldSession,
          message_id: "m-ro-approval",
          run_id: "run-ro",
          tool_call_id: "call-ro",
          tool_name: "update_setting",
          preview_json: JSON.stringify({ field: "简介" }),
          human_only: 0,
          expires_at: "2099-01-01 00:00:00",
          created_at: "2026-12-16 00:00:01",
          decided_at: null,
          decided_by: null,
          tool_policy_hash: "tph-ro",
          origin: "runtime",
          legacy_status: null,
          args_hash: "hash-ro",
          args_json: JSON.stringify({ field: "简介", value: "只读历史里的待批内容" }),
          preview_hash: "ph-ro",
          status: "pending",
          target_versions_json: JSON.stringify({ "chapter:1": 1 }),
          binding_hash: "bind-ro",
          supersedes_approval_id: null,
          superseded_by_approval_id: null,
          superseded_at: null,
        },
      ],
      interactions: [
        {
          id: interactionId,
          user_id: username,
          novel_id: bookId,
          session_id: oldSession,
          kind: "writing_rule_confirm",
          payload_json: JSON.stringify({
            original_text: "只读历史里的写作规矩",
            final_text: "只读历史里的写作规矩",
            target: null,
            validation: null,
            edited_by: null,
            edited_at: null,
          }),
          source_message_id: null,
          source_run_id: null,
          consent_kind: null,
          consent_message_id: null,
          target_key: `rule:${sfx}:ro`,
          status: "pending",
          created_at: "2026-12-16 00:00:02",
          updated_at: "2026-12-16 00:00:02",
          decided_at: null,
          decided_by: null,
          superseded_by_id: null,
          revision: 1,
        },
      ],
    });

    await openWorkbench(page, bookId);
    await page.getByTestId("aui2-history-open").click();
    await expect(page.getByTestId(`aui2-history-item-${oldSession}`)).toBeVisible({
      timeout: 15000,
    });
    await page.getByTestId(`aui2-history-view-${oldSession}`).click();
    await expect(page.getByTestId("aui2-sync-readonly")).toHaveText(
      "当前会话是只读历史，不能发送消息。",
      { timeout: 15000 },
    );
    await expect(page.locator('textarea[data-sender-input="true"]').first()).toBeDisabled();

    const approvalCard = page.locator(`[data-approval-id="${approvalId}"]`);
    await expect(approvalCard).toBeVisible({ timeout: 20000 });
    await expect(approvalCard.getByTestId("aui2-gate-status")).toHaveText("等待你确认");
    await expect(approvalCard.getByTestId("aui2-gate-approve")).toHaveCount(0);
    await expect(approvalCard.getByTestId("aui2-gate-deny")).toHaveCount(0);

    const interactionCard = page.locator(`[data-interaction-id="${interactionId}"]`);
    await expect(interactionCard).toBeVisible({ timeout: 20000 });
    await expect(interactionCard.getByTestId("chat-interaction-status")).toHaveText(
      "待确认",
    );
    await expect(interactionCard.getByTestId("chat-interaction-readonly")).toHaveText(
      "只读 · 这张卡不可操作。",
    );
    for (const testId of [
      "chat-interaction-confirm",
      "chat-interaction-deny",
      "chat-interaction-edit",
      "chat-interaction-withdraw",
    ]) {
      await expect(interactionCard.getByTestId(testId)).toHaveCount(0);
    }
    await approvalCard.scrollIntoViewIfNeeded();
    await page.waitForTimeout(100);
    await realShot(page, "real-1.2-readonly-history-approval", approvalCard);
    await testInfo.attach("readonly-history-approval", {
      body: await page.screenshot({ fullPage: false }),
      contentType: "image/png",
    });
    await interactionCard.scrollIntoViewIfNeeded();
    await page.waitForTimeout(100);
    await realShot(page, "real-1.2-readonly-history-cards", interactionCard);
    await testInfo.attach("readonly-history-cards", {
      body: await page.screenshot({ fullPage: false }),
      contentType: "image/png",
    });
  });
});
