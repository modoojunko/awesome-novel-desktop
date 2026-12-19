/**
 * c-agent-client-sync 6.6 浏览器 e2e（真实 v2 API + 隔离 DB seed）：
 * - write.effect 事件 → 回执卡（带 before/after/version）
 * - 刷新后本机 effect 缓存仍能 hydrate，点撤销走真实 undo_effect 并恢复卷摘要
 * - 写入后又被后续编辑（版本变化）时，撤销给出固定冲突文案、不覆盖当前内容
 * - 已撤销 effect 不可再撤销（卡片终态）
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
  // 评审截图用高视口：让中间提示区与右栏回执同时入镜，截完恢复。
  const previous = page.viewportSize();
  await page.setViewportSize({ width: 1280, height: 1100 });
  if (scrollTo) {
    await scrollTo.evaluate((el) =>
      el.scrollIntoView({ block: "center", behavior: "instant" as ScrollBehavior }),
    );
  }
  await page.waitForTimeout(300);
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
  username = `e2e_w_${Date.now()}_${randomUUID().slice(0, 4)}`;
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
  const rid = `w_${type}_${Date.now()}_${randomUUID().slice(0, 4)}`;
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

async function getSnapshot(bookId: string, threadKey = THREAD) {
  const r = await fetch(
    `${ORIGIN}/api/assistant/v2/books/${bookId}/threads/${encodeURIComponent(threadKey)}/snapshot`,
    { headers: authHeaders(token) },
  );
  if (!r.ok) throw new Error(`snapshot ${r.status}: ${await r.text()}`);
  return (await r.json()) as {
    snapshot: { current_session_id: string; queue: { items: Array<{ id: string }> } };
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
    text: `写 effect 场景：${tag}`,
  });
  if (sub.status !== 200) throw new Error(`submit 失败 ${JSON.stringify(sub.body)}`);
  const snap = await getSnapshot(bookId);
  for (const item of snap.snapshot.queue.items) {
    await v2Command("queue_remove", { inbox_id: item.id });
  }
  return { bookId, sessionId: snap.snapshot.current_session_id };
}

function runPython(script: string): string {
  return execFileSync("docker", ["exec", "-i", CONTAINER, "python3", "-"], {
    input: script,
    stdio: ["pipe", "pipe", "inherit"],
  }).toString();
}

function b64Json(value: unknown): string {
  return Buffer.from(JSON.stringify(value)).toString("base64");
}

/** 新建一卷，并把它从旧摘要改成新摘要（版本自增），返回 DB 里的卷 id/version。 */
async function createVolumeAndUpdate(bookId: string) {
  const create = await fetch(`${ORIGIN}/api/novels/${bookId}/volumes`, {
    method: "POST",
    headers: authHeaders(token),
    body: JSON.stringify({ title: "第一卷", summary: "旧摘要" }),
  });
  if (!create.ok) throw new Error(`建卷失败 ${create.status}: ${await create.text()}`);
  const created = (await create.json()) as { ref?: string };
  const ref = created.ref ?? "vol-1";
  const update = await fetch(`${ORIGIN}/api/novels/${bookId}/volumes/${ref}`, {
    method: "PUT",
    headers: authHeaders(token),
    body: JSON.stringify({ summary: "新摘要" }),
  });
  if (!update.ok) throw new Error(`改卷纲失败 ${update.status}: ${await update.text()}`);
  const query = [
    "import sqlite3, json",
    "con = sqlite3.connect('/app/data/novel-dev.db')",
    `row = con.execute("select id, version, summary from volumes where novel_id=? order by volume_no desc limit 1", (${JSON.stringify(bookId)},)).fetchone()`,
    "print(json.dumps({'id': row[0], 'version': row[1], 'summary': row[2]}))",
  ].join("\n");
  const out = JSON.parse(runPython(query)) as { id: string; version: number; summary: string };
  if (out.summary !== "新摘要") throw new Error(`卷未被更新: ${out.summary}`);
  return out;
}

/** 插入一个 run（undo_effect 需要能读到它）+ write effect 行 + 一条 write.effect 会话事件。 */
function effectPayload(opts: {
  volumeId: string;
  versionAfter: number;
  effectId: string;
  runId: string;
}) {
  return {
    effect_id: opts.effectId,
    run_id: opts.runId,
    tool_call_id: "call-write-1",
    entity_type: "volume",
    entity_id: opts.volumeId,
    field_path: "summary",
    before: "旧摘要",
    after: "新摘要",
    version_before: opts.versionAfter - 1,
    version_after: opts.versionAfter,
    undoable: true,
    receipt_message_id: null,
  };
}

/** 只落 run + effect 行（写 effect 不来自 snapshot，必须由随后的 live 事件唤醒）。 */
function seedEffectRows(opts: {
  bookId: string;
  sessionId: string;
  volumeId: string;
  versionAfter: number;
  effectId: string;
  runId: string;
}) {
  const data = {
    run: {
      id: opts.runId,
      user_id: username,
      novel_id: opts.bookId,
      thread_key: THREAD,
      session_id: opts.sessionId,
      status: "completed",
    },
    effect: {
      id: opts.effectId,
      run_id: opts.runId,
      tool_call_id: "call-write-1",
      entity_type: "volume",
      entity_id: opts.volumeId,
      field_path: "summary",
      before_json: JSON.stringify("旧摘要"),
      after_json: JSON.stringify("新摘要"),
      version_before: opts.versionAfter - 1,
      version_after: opts.versionAfter,
      undoable: 1,
      receipt_message_id: null,
    },
  };
  const py = [
    "import sqlite3, json, base64",
    `data = json.loads(base64.b64decode(${JSON.stringify(b64Json(data))}).decode())`,
    "con = sqlite3.connect('/app/data/novel-dev.db')",
    "cur = con.cursor()",
    "run = data['run']",
    "cur.execute('INSERT OR REPLACE INTO agent_runs (' + ','.join(run) + ') VALUES (' + ','.join('?' for _ in run) + ')', list(run.values()))",
    "eff = data['effect']",
    "cur.execute('INSERT OR REPLACE INTO agent_write_effects (' + ','.join(eff) + ') VALUES (' + ','.join('?' for _ in eff) + ')', list(eff.values()))",
    "con.commit(); con.close()",
  ].join("\n");
  runPython(py);
}

/** 页面已打开（follow 游标已定）后再插入会话事件，模拟 live write.effect 到达。 */
function insertWriteEvent(opts: {
  sessionId: string;
  volumeId: string;
  versionAfter: number;
  effectId: string;
  runId: string;
}) {
  const data = {
    event: {
      session_id: opts.sessionId,
      run_id: opts.runId,
      type: "write.effect",
      payload_json: JSON.stringify(effectPayload(opts)),
    },
  };
  const py = [
    "import sqlite3, json, base64",
    `data = json.loads(base64.b64decode(${JSON.stringify(b64Json(data))}).decode())`,
    "con = sqlite3.connect('/app/data/novel-dev.db')",
    "cur = con.cursor()",
    "ev = data['event']",
    "row = cur.execute('select coalesce(max(session_seq),0)+1 from agent_events where session_id=?', (ev['session_id'],)).fetchone()",
    "ev['session_seq'] = row[0]",
    "cur.execute('INSERT INTO agent_events (' + ','.join(ev) + ') VALUES (' + ','.join('?' for _ in ev) + ')', list(ev.values()))",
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

test.describe("6.6 client-sync 写 effect 撤销浏览器 e2e（真实 API + DB seed）", () => {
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

  test("刷新后本机缓存 hydrate 回执卡仍可撤销；真实 undo_effect 恢复旧摘要并显示已撤销", async ({
    page,
  }, testInfo) => {
    const { bookId, sessionId } = await createBookWithSession("undo-ok");
    const volume = await createVolumeAndUpdate(bookId);
    const sfx = randomUUID().slice(0, 8);
    const effectId = `eff-ok-${sfx}`;
    const runId = `run-ok-${sfx}`;
    seedEffectRows({
      bookId,
      sessionId,
      volumeId: volume.id,
      versionAfter: volume.version,
      effectId,
      runId,
    });
    // follow 请求发生在 snapshot 应用之后（manager: resync snapshot → follow）。
    // 必须等订阅建立再插事件，否则 snapshot 可能把游标带过该事件但不含 writeEffects。
    const follow = page.waitForRequest(
      (req) => req.url().includes("/threads/vol/follow"),
      { timeout: 30000 },
    );
    await openWorkbench(page, bookId);
    await follow;
    insertWriteEvent({
      sessionId,
      volumeId: volume.id,
      versionAfter: volume.version,
      effectId,
      runId,
    });

    const card = page.getByTestId(`write-effect-${effectId}`);
    await expect(card).toBeVisible({ timeout: 20000 });
    // before/after 在关闭的 <details> 里：textContent 才能读到（innerText 不渲染隐藏）。
    expect(await card.textContent()).toContain("旧摘要");
    expect(await card.textContent()).toContain("新摘要");
    expect(await page.getByTestId(`write-effect-version-${effectId}`).innerText()).toContain(
      `v${volume.version}`,
    );
    await expect(page.getByTestId(`write-effect-undo-${effectId}`)).toHaveText(
      "撤销助手这次更新",
    );

    // 等 effect 写入本机缓存后刷新整页（context 不关）。
    const storageKey = `ai-novel:write-effects:${bookId}`;
    await expect
      .poll(async () =>
        page.evaluate(
          ([key, id]) => {
            try {
              return (JSON.parse(localStorage.getItem(key) ?? "[]") as Array<{ id: string }>).some(
                (item) => item.id === id,
              );
            } catch {
              return false;
            }
          },
          [storageKey, effectId],
        ),
      )
      .toBe(true);

    await page.reload({ waitUntil: "domcontentloaded" });
    await page.keyboard.press("Escape");
    await page.locator(".mtab", { hasText: "写作" }).first().click();
    await expect(page.getByTestId("aui2-dock")).toBeVisible({ timeout: 20000 });
    // 服务端 snapshot 不含 write effects；刷新后卡片来自 localStorage hydrate。
    await expect(page.getByTestId(`write-effect-${effectId}`)).toBeVisible({
      timeout: 20000,
    });
    await page.getByTestId(`write-effect-undo-${effectId}`).click();

    await expect(page.getByTestId(`write-effect-undone-${effectId}`)).toContainText(
      "已撤销助手这次更新",
      { timeout: 20000 },
    );
    await expect(page.getByTestId(`write-effect-undo-${effectId}`)).toHaveCount(0);
    await realShot(
      page,
      "real-1.2-write-effect-undone",
      page.getByTestId(`write-effect-undone-${effectId}`),
    );

    const after = (await (
      await fetch(`${ORIGIN}/api/novels/${bookId}/volumes`, { headers: authHeaders(token) })
    ).json()) as Array<{ summary?: string }>;
    expect(after[0]?.summary).toBe("旧摘要");
    await testInfo.attach("write-effect-undone", {
      body: await page.screenshot({ fullPage: false }),
      contentType: "image/png",
    });
  });

  test("写入后又发生后续编辑：撤销返回 409 冲突，不覆盖当前内容，显示固定文案与重新载入出口", async ({
    page,
  }) => {
    const { bookId, sessionId } = await createBookWithSession("undo-conflict");
    const volume = await createVolumeAndUpdate(bookId);
    const sfx = randomUUID().slice(0, 8);
    const effectId = `eff-cf-${sfx}`;
    const runId = `run-cf-${sfx}`;
    seedEffectRows({
      bookId,
      sessionId,
      volumeId: volume.id,
      versionAfter: volume.version,
      effectId,
      runId,
    });

    // 后续编辑：让卷摘要再次变化（version 前进），制造版本冲突。
    const conflictEdit = await fetch(`${ORIGIN}/api/novels/${bookId}/volumes/vol-1`, {
      method: "PUT",
      headers: authHeaders(token),
      body: JSON.stringify({ summary: "作者后来改的新摘要" }),
    });
    expect(conflictEdit.status).toBe(200);

    const follow = page.waitForRequest(
      (req) => req.url().includes("/threads/vol/follow"),
      { timeout: 30000 },
    );
    await openWorkbench(page, bookId);
    await follow;
    insertWriteEvent({
      sessionId,
      volumeId: volume.id,
      versionAfter: volume.version,
      effectId,
      runId,
    });
    await expect(page.getByTestId(`write-effect-${effectId}`)).toBeVisible({
      timeout: 20000,
    });
    await page.getByTestId(`write-effect-undo-${effectId}`).click();

    await expect(page.getByTestId(`write-effect-error-${effectId}`)).toContainText(
      "这个字段在你之后又被修改过，不能再撤销这次更新；当前内容没有被覆盖。",
      { timeout: 20000 },
    );
    await expect(page.getByTestId(`write-effect-reload-${effectId}`)).toBeVisible();
    await expect(page.getByTestId(`write-effect-undone-${effectId}`)).toHaveCount(0);
    await realShot(
      page,
      "real-1.2-write-effect-conflict",
      page.getByTestId(`write-effect-error-${effectId}`),
    );

    const after = (await (
      await fetch(`${ORIGIN}/api/novels/${bookId}/volumes`, { headers: authHeaders(token) })
    ).json()) as Array<{ summary?: string }>;
    expect(after[0]?.summary).toBe("作者后来改的新摘要");
  });

  test("本地草稿与回执两动作：dirty 设置字段刷新前快照、载入草稿只回表单不发保存；整页刷新后草稿消失但回执撤销仍可用", async ({
    page,
  }, testInfo) => {
    // 建书 + 在设定页签线程（set:default）建会话，回执卡就显示在这个线程上。
    const cr = await fetch(`${ORIGIN}/api/novels`, {
      method: "POST",
      headers: authHeaders(token),
      body: JSON.stringify({ name: `e2e-v2-draft-${Date.now()}`, source: "manual" }),
    });
    if (!cr.ok) throw new Error(`建书失败 ${cr.status}`);
    const crBody = (await cr.json()) as { id?: string; data?: { id?: string } };
    const bookId = crBody.data?.id ?? crBody.id ?? "";
    const settingsThread = "set:genre";
    const sub = await v2Command("submit_input", {
      novel_id: bookId,
      thread_key: settingsThread,
      text: "设定页 tab 的会话",
    });
    if (sub.status !== 200) throw new Error(`submit 失败 ${JSON.stringify(sub.body)}`);
    const settingsSnap = await getSnapshot(bookId, settingsThread);
    for (const item of settingsSnap.snapshot.queue.items) {
      await v2Command("queue_remove", { inbox_id: item.id });
    }
    const settingsSession = settingsSnap.snapshot.current_session_id;
    if (!settingsSession) throw new Error("设定线程没有当前会话");

    // seed 一个真实可撤销的卷纲 effect + run。
    const volume = await createVolumeAndUpdate(bookId);
    const sfx = randomUUID().slice(0, 8);
    const effectId = `eff-draft-${sfx}`;
    const runId = `run-draft-${sfx}`;
    seedEffectRows({
      bookId,
      sessionId: settingsSession,
      volumeId: volume.id,
      versionAfter: volume.version,
      effectId,
      runId,
    });

    await page.addInitScript((t) => localStorage.setItem("auth_token", t), token);
    await page.route("**/api/auth/check-auth", (route) =>
      route.fulfill({ json: { code: 0, data: {} } }),
    );
    // 首屏默认是设定页签；follow 请求必须在插入 write.effect 事件之前建立。
    const follow = page.waitForRequest(
      (req) => decodeURIComponent(req.url()).includes("/threads/set:genre/follow"),
      { timeout: 30000 },
    );
    const settingsLoaded = page.waitForResponse(
      (resp) =>
        resp.url().includes(`/api/novels/${bookId}/settings/genre`) &&
        resp.request().method() === "GET",
      { timeout: 30000 },
    );
    await page.goto(`${ORIGIN}/#/novel/${bookId}`, { waitUntil: "domcontentloaded" });
    await page.keyboard.press("Escape");
    if (!(await page.locator('[data-ai-field="promise_note"]').isVisible().catch(() => false))) {
      await page.locator(".mtab", { hasText: "设定" }).first().click();
    }
    const field = page.locator('[data-ai-field="promise_note"]');
    await expect(field).toBeVisible({ timeout: 20000 });
    await follow;
    await settingsLoaded;
    await page.waitForTimeout(200);
    const originalValue = await field.inputValue();

    insertWriteEvent({
      sessionId: settingsSession,
      volumeId: volume.id,
      versionAfter: volume.version,
      effectId,
      runId,
    });
    const effectCard = page.getByTestId(`write-effect-${effectId}`);
    await expect(effectCard).toBeVisible({ timeout: 20000 });
    await expect(page.getByTestId(`write-effect-undo-${effectId}`)).toBeVisible();

    // 写一个未保存草稿，触发 4.2 的 settings effect-refresh 快照路径。
    await field.fill("本地未保存草稿：不要丢");
    // 失焦后出现“已修改”提示，证明 React 渲染 + useDirtyState 已把 dirty 回调发上去。
    await field.blur();
    await expect(page.locator('[data-od-id="field-restore"]')).toBeVisible({
      timeout: 10000,
    });
    await page.waitForTimeout(150);
    await page.evaluate(() => {
      window.dispatchEvent(
        new CustomEvent("app:data-changed", { detail: { domains: ["settings"] } }),
      );
    });
    const prompt = page.getByTestId("draft-coverage-prompt");
    await expect(prompt).toBeVisible({ timeout: 20000 });
    await expect(prompt).toContainText("你没保存的草稿已在本页保留");
    const loadButton = page.locator('[data-testid^="draft-load-"]').first();
    await expect(loadButton).toContainText("载入我的未保存草稿");
    // 两个动作分离：提示文案只解释“撤销是另一个独立动作”，提示内没有该按钮；
    // 回执撤销是独立的另一张卡按钮（真实存在且可点）。
    await expect(prompt).toContainText("是另一个独立动作");
    await expect(
      prompt.getByRole("button", { name: "撤销助手这次更新" }),
    ).toHaveCount(0);
    await expect(effectCard.getByTestId(`write-effect-undo-${effectId}`)).toBeVisible();
    // 两动作分离取证：先截当前 720 视口下中间表单的覆盖提示（含载入草稿入口），
    // 再拉高视口把右栏滚动到写入回执卡，截独立入口「撤销助手这次更新」。
    await page.screenshot({
      path: path.join(CAPTURE_DIR, "real-1.2-draft-coverage.png"),
      fullPage: false,
    });
    await realShot(page, "real-1.2-draft-receipt", effectCard);
    await testInfo.attach("draft-coverage-two-actions", {
      body: await page.screenshot({ fullPage: false }),
      contentType: "image/png",
    });

    // 点“载入我的未保存草稿”：只回表单（仍 dirty），绝不能发保存/写入请求。
    const nonGet: string[] = [];
    const listener = (req: import("@playwright/test").Request) => {
      if (req.method() !== "GET" && req.url().includes(`/api/novels/${bookId}`)) {
        nonGet.push(`${req.method()} ${req.url()}`);
      }
    };
    page.on("request", listener);
    await loadButton.click();
    await expect(field).toHaveValue("本地未保存草稿：不要丢");
    await page.waitForTimeout(300);
    expect(nonGet.filter((u) => u.includes("/settings") || u.includes("/volumes"))).toEqual(
      [],
    );
    page.off("request", listener);
    // 载入草稿没有顺手把 effect 撤销掉。
    await expect(effectCard.getByTestId(`write-effect-undone-${effectId}`)).toHaveCount(0);

    // 等 effect 本机缓存落盘，再整页刷新：本地草稿快照只在本页挂载期，刷新即丢。
    const storageKey = `ai-novel:write-effects:${bookId}`;
    await expect
      .poll(async () =>
        page.evaluate(
          ([key, id]) => {
            try {
              return (
                JSON.parse(localStorage.getItem(key) ?? "[]") as Array<{ id: string }>
              ).some((item) => item.id === id);
            } catch {
              return false;
            }
          },
          [storageKey, effectId],
        ),
      )
      .toBe(true);

    const settingsReloaded = page.waitForResponse(
      (resp) =>
        resp.url().includes(`/api/novels/${bookId}/settings/genre`) &&
        resp.request().method() === "GET",
      { timeout: 30000 },
    );
    await page.reload({ waitUntil: "domcontentloaded" });
    await page.keyboard.press("Escape");
    if (!(await page.locator('[data-ai-field="promise_note"]').isVisible().catch(() => false))) {
      await page.locator(".mtab", { hasText: "设定" }).first().click();
    }
    await expect(page.locator('[data-ai-field="promise_note"]')).toBeVisible({
      timeout: 20000,
    });
    await settingsReloaded;
    await page.waitForTimeout(200);
    expect(await page.locator('[data-ai-field="promise_note"]').inputValue()).toBe(
      originalValue,
    );
    await expect(page.getByTestId("draft-coverage-prompt")).toHaveCount(0);

    // 草稿没了，但回执撤销仍可用（localStorage hydrate），点击后真实 undo_effect 成功。
    await expect(page.getByTestId(`write-effect-${effectId}`)).toBeVisible({
      timeout: 20000,
    });
    await realShot(
      page,
      "real-1.2-receipt-after-reload",
      page.getByTestId(`write-effect-undo-${effectId}`),
    );
    await testInfo.attach("after-reload-draft-lost-receipt-still-undoable", {
      body: await page.screenshot({ fullPage: false }),
      contentType: "image/png",
    });

    // 6.6 撤销前保留本地草稿：reload 后再把设定字段改脏；点 undo 应先快照当前
    // dirty 字段（label=卷纲 · summary），undo 成功后再出现“载入我的未保存草稿”。
    const fieldAfterReload = page.locator('[data-ai-field="promise_note"]');
    await fieldAfterReload.fill("撤销前的本地未保存草稿：仍要留着");
    await fieldAfterReload.blur();
    await expect(page.locator('[data-od-id="field-restore"]')).toBeVisible({
      timeout: 10000,
    });
    await page.waitForTimeout(150);
    await page.getByTestId(`write-effect-undo-${effectId}`).click();

    const undoDraft = page.getByTestId("draft-coverage-prompt");
    await expect(undoDraft).toBeVisible({ timeout: 20000 });
    await expect(undoDraft).toContainText(
      "助手已更新「卷纲 · summary」。你没保存的草稿已在本页保留。",
    );
    await realShot(page, "real-1.2-draft-preserved-before-undo", undoDraft);
    await testInfo.attach("draft-preserved-before-undo", {
      body: await page.screenshot({ fullPage: false }),
      contentType: "image/png",
    });
    await page.locator('[data-testid^="draft-load-"]').first().click();
    await expect(fieldAfterReload).toHaveValue("撤销前的本地未保存草稿：仍要留着");

    // 回执事件带 undoReceiptMessageId 时短文案为“已撤销”，否则是长文案
    // “已撤销助手这次更新”；两者都是已撤销终态，定时序不同不钉死长文案。
    await expect(page.getByTestId(`write-effect-undone-${effectId}`)).toContainText(
      "已撤销",
      { timeout: 20000 },
    );
    const after = (await (
      await fetch(`${ORIGIN}/api/novels/${bookId}/volumes`, { headers: authHeaders(token) })
    ).json()) as Array<{ summary?: string }>;
    expect(after[0]?.summary).toBe("旧摘要");
  });
});
