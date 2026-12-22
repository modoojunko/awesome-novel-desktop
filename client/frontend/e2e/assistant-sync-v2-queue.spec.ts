/**
 * c-agent-client-sync 6.1 浏览器 e2e（真实 v2 API + 隔离 DB seed）：
 * - 暂停队列：继续这一条只释放队首，其它保持 paused；随后 active run 占用线程
 * - 全部继续：所有 paused 项转 queued 并自动开始排空（不再有 paused/held 项）
 * - 按钮可用性来自服务端快照（有活跃 run 时禁用）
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
  // 评审截图用高视口：让右栏队列/回执的完整卡面入镜，截完恢复，不影响后续交互。
  const previous = page.viewportSize();
  await page.setViewportSize({ width: 1280, height: 1100 });
  if (scrollTo) {
    await scrollTo.evaluate((el) => el.scrollIntoView({ block: "center" }));
  }
  await page.waitForTimeout(200);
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
  username = `e2e_q_${Date.now()}_${randomUUID().slice(0, 4)}`;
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
  const rid = `q_${type}_${Date.now()}_${randomUUID().slice(0, 4)}`;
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

type QueueSnapshot = {
  snapshot: {
    current_session_id: string;
    active_run: { id: string; status: string } | null;
    queue: {
      queue_state: string;
      queue_reason: string | null;
      pending_count: number;
      counts: { paused: number; queued: number };
      items: Array<{ id: string; status: string; status_reason: string | null }>;
    };
  };
};

async function getSnapshot(bookId: string, threadKey = THREAD): Promise<QueueSnapshot> {
  const r = await fetch(
    `${ORIGIN}/api/assistant/v2/books/${bookId}/threads/${encodeURIComponent(threadKey)}/snapshot`,
    { headers: authHeaders(token) },
  );
  if (!r.ok) throw new Error(`snapshot ${r.status}: ${await r.text()}`);
  return (await r.json()) as QueueSnapshot;
}

/** 建书 → 两次 submit_input 落两条 queued inbox → DB 把线程/条目改成 paused/user_stop。 */
async function makePausedQueue(
  tag: string,
  queueState = "paused",
  queueReason = "user_stop",
) {
  const r = await fetch(`${ORIGIN}/api/novels`, {
    method: "POST",
    headers: authHeaders(token),
    body: JSON.stringify({ name: `e2e-v2-${tag}-${Date.now()}`, source: "manual" }),
  });
  if (!r.ok) throw new Error(`建书失败 ${r.status}`);
  const body = (await r.json()) as { id?: string; data?: { id?: string } };
  const bookId = body.data?.id ?? body.id ?? "";
  for (const text of ["暂停队列一", "暂停队列二"]) {
    const sub = await v2Command("submit_input", {
      novel_id: bookId,
      thread_key: THREAD,
      text,
    });
    if (sub.status !== 200) throw new Error(`submit 失败 ${JSON.stringify(sub.body)}`);
  }
  const payload = Buffer.from(
    JSON.stringify({ bookId, username, queueState, queueReason }),
  ).toString("base64");
  const py = [
    "import sqlite3, json, base64",
    `data = json.loads(base64.b64decode(${JSON.stringify(payload)}).decode())`,
    "con = sqlite3.connect('/app/data/novel-dev.db')",
    "con.execute(\"update agent_threads set queue_state=?, queue_reason=? where user_id=? and novel_id=? and thread_key='vol'\", (data['queueState'], data['queueReason'], data['username'], data['bookId']))",
    "con.execute(\"update agent_inbox set status=?, status_reason=? where user_id=? and novel_id=? and thread_key='vol' and status='queued'\", (data['queueState'], data['queueReason'], data['username'], data['bookId']))",
    "con.commit(); con.close()",
  ].join("\n");
  execFileSync("docker", ["exec", "-i", CONTAINER, "python3", "-"], {
    input: py,
    stdio: ["pipe", "pipe", "inherit"],
  });
  return { bookId };
}

function seedRunningRun(bookId: string, sessionId: string, runId: string, threadKey = "vol") {
  const data = Buffer.from(
    JSON.stringify({ bookId, sessionId, username, runId, threadKey }),
  ).toString("base64");
  const py = [
    "import sqlite3, json, base64",
    `data = json.loads(base64.b64decode(${JSON.stringify(data)}).decode())`,
    "con = sqlite3.connect('/app/data/novel-dev.db')",
    "con.execute('INSERT OR REPLACE INTO agent_runs (id,user_id,novel_id,thread_key,session_id,status) VALUES (?,?,?,?,?,?)', (data['runId'], data['username'], data['bookId'], data['threadKey'], data['sessionId'], 'running'))",
    "con.commit(); con.close()",
  ].join("\n");
  execFileSync("docker", ["exec", "-i", CONTAINER, "python3", "-"], {
    input: py,
    stdio: ["pipe", "pipe", "inherit"],
  });
}

/** 以 worker 的同一收口入口结束一个 run（completed → 自动调度队首）。 */
function completeRunViaQueueService(runId: string) {
  const py = [
    "import asyncio",
    "from db import async_session",
    "from assistant import agent_queue_service as queue_service",
    "async def main():",
    "    async with async_session() as db:",
    "        res = await queue_service.apply_run_outcome(db, run_id=" + JSON.stringify(runId) + ", status='completed')",
    "        await db.commit()",
    "        print('dispatched', [getattr(run, 'id', None) for run in res.dispatched_runs])",
    "asyncio.run(main())",
  ].join("\n");
  const out = execFileSync("docker", ["exec", "-i", CONTAINER, "python3", "-"], {
    input: py,
    stdio: ["pipe", "pipe", "inherit"],
  }).toString();
  return out.trim();
}

function freeUserConcurrency() {
  // 同一文件的早先用例会留下活跃 run（continue_one/continue_all），占满每用户
  // 并发名额。并发满用例要验证“完成占用 run 后自动调度”，先以测试数据方式
  // 把这些遗留 run 收口释放名额（只动隔离 DB 的当前测试账号）。
  const py = [
    "import sqlite3",
    "con = sqlite3.connect('/app/data/novel-dev.db')",
    "con.execute(\"UPDATE agent_runs SET status='completed' WHERE user_id=? AND status IN ('running','waiting_approval','cancelling')\", (" + JSON.stringify(username) + ",))",
    "con.execute(\"UPDATE agent_inbox SET status='paused', status_reason='user_stop' WHERE user_id=? AND status='queued'\", (" + JSON.stringify(username) + ",))",
    "con.commit(); con.close()",
  ].join("\n");
  execFileSync("docker", ["exec", "-i", CONTAINER, "python3", "-"], {
    input: py,
    stdio: ["pipe", "pipe", "inherit"],
  });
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

test.describe("6.1 client-sync 队列暂停/继续浏览器 e2e（真实 API + DB seed）", () => {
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

  test("继续这一条：只释放队首，队尾保持 paused；有活跃 run 后继续按钮禁用", async ({ page }) => {
    const { bookId } = await makePausedQueue("one");
    const before = await getSnapshot(bookId);
    expect(before.snapshot.queue.pending_count).toBe(2);
    const ids = before.snapshot.queue.items.map((item) => item.id);
    expect(ids).toHaveLength(2);
    expect(before.snapshot.queue.items.every((i) => i.status === "paused")).toBe(true);

    await openWorkbench(page, bookId);
    const queue = page.getByTestId("aui2-queue");
    await expect(queue).toHaveAttribute("data-queue-state", "paused", { timeout: 20000 });
    await expect(page.getByTestId("aui2-queue-continue-one")).toHaveText("继续这一条");
    await expect(page.getByTestId("aui2-queue-continue-all")).toHaveText("全部继续（2 条）");
    await realShot(page, "real-1.2-queue-paused", page.getByTestId("aui2-queue"));
    // 键盘可达：focus 继续按钮，Enter 激活（native button）。
    const continueOne = page.getByTestId("aui2-queue-continue-one");
    expect(await continueOne.evaluate((el) => el.tagName)).toBe("BUTTON");
    await continueOne.focus();
    await expect(continueOne).toBeFocused();
    await page.keyboard.press("Enter");

    await expect
      .poll(async () => {
        const s = await getSnapshot(bookId);
        return {
          pending: s.snapshot.queue.pending_count,
          active: Boolean(s.snapshot.active_run),
        };
      }, { timeout: 20000 })
      .toEqual({ pending: 1, active: true });

    const after = await getSnapshot(bookId);
    // 队首被消费/成为 run；只剩原来的队列第 2 条，仍是 paused/user_stop。
    expect(after.snapshot.queue.items.map((item) => item.id)).toEqual([ids[1]]);
    expect(after.snapshot.queue.items[0]!.status).toBe("paused");
    expect(after.snapshot.queue.items[0]!.status_reason).toBe("user_stop");
    expect(after.snapshot.active_run?.id).toBeTruthy();
    // 有活跃 run：两个继续按钮都禁用（只看服务端快照）。
    await expect(page.getByTestId("aui2-queue-continue-one")).toBeDisabled({ timeout: 20000 });
    await expect(page.getByTestId("aui2-queue-continue-all")).toBeDisabled();
    await realShot(page, "real-1.2-queue-continue-one", page.getByTestId("aui2-queue"));
  });

  test("全部继续：paused 全部释放为 queued 并开启排空，不再有 paused/held 项", async ({
    page,
  }) => {
    const { bookId } = await makePausedQueue("all");
    const before = await getSnapshot(bookId);
    expect(before.snapshot.queue.counts.paused).toBe(2);

    await openWorkbench(page, bookId);
    await expect(page.getByTestId("aui2-queue")).toHaveAttribute(
      "data-queue-state",
      "paused",
      { timeout: 20000 },
    );
    await page.getByTestId("aui2-queue-continue-all").click();

    await expect
      .poll(async () => {
        const s = await getSnapshot(bookId);
        return {
          active: Boolean(s.snapshot.active_run),
          paused: s.snapshot.queue.counts.paused,
          anyPausedItem: s.snapshot.queue.items.some((i) => i.status !== "queued"),
        };
      }, { timeout: 20000 })
      .toEqual({ active: true, paused: 0, anyPausedItem: false });

    const after = await getSnapshot(bookId);
    expect(after.snapshot.queue.items.every((item) => item.status === "queued")).toBe(
      true,
    );
    // 已没有 paused/held 项：按设计整组“继续”操作入口不再渲染。
    await expect(page.getByTestId("aui2-queue-continue-all")).toHaveCount(0, {
      timeout: 20000,
    });
    await realShot(page, "real-1.2-queue-continue-all", page.getByTestId("aui2-queue"));
  });

  test("held_after_restart / held_after_logout：刷新后仍在、固定文案、不自动继续", async ({
    page,
  }) => {
    const cases = [
      {
        state: "held_after_restart",
        reason: "app_restart",
        summary: "应用重新打开后，2 条待处理消息已暂停，不会自动发送。",
      },
      {
        state: "held_after_logout",
        reason: "logout",
        summary: "已退出账号，2 条待处理消息已暂停；重新登录后可选择继续或移除。",
      },
    ] as const;
    for (const item of cases) {
      const { bookId } = await makePausedQueue(
        `held-${item.state}`,
        item.state,
        item.reason,
      );
      await openWorkbench(page, bookId);
      const queue = page.getByTestId("aui2-queue");
      await expect(queue).toHaveAttribute("data-queue-state", item.state, {
        timeout: 20000,
      });
      await expect(page.getByTestId("aui2-queue-summary")).toHaveText(item.summary);
      await expect(page.getByTestId("aui2-queue-continue-all")).toHaveText(
        "全部继续（2 条）",
      );

      // 刷新页面重新从服务端 snapshot 读：held 项仍存在，不自动继续。
      await page.reload({ waitUntil: "domcontentloaded" });
      await page.keyboard.press("Escape");
      await page.locator(".mtab", { hasText: "写作" }).first().click();
      await expect(page.getByTestId("aui2-dock")).toBeVisible({ timeout: 20000 });
      await expect(page.getByTestId("aui2-queue-summary")).toHaveText(item.summary, {
        timeout: 20000,
      });
      const snap = await getSnapshot(bookId);
      expect(snap.snapshot.queue.pending_count).toBe(2);
      expect(snap.snapshot.active_run).toBeNull();
      await page.getByTestId("aui2-queue").scrollIntoViewIfNeeded();
      await realShot(page, `real-1.2-queue-${item.state.replace(/_/g, "-")}`);
    }
  });

  test("暂停期间新提交继承 paused：UI 固定文案、不写已发送，队列项仍 paused/user_stop", async ({
    page,
  }) => {
    const { bookId } = await makePausedQueue("inherit");
    await openWorkbench(page, bookId);
    await expect(page.getByTestId("aui2-queue")).toHaveAttribute(
      "data-queue-state",
      "paused",
      { timeout: 20000 },
    );

    const box = page.getByTestId("aui2-dock").getByRole("textbox").first();
    await expect(box).toBeVisible();
    await box.fill("暂停期间新提交");
    await box.press("Enter");

    const notice = page.getByTestId("aui2-sync-submit-notice");
    await expect(notice).toHaveText("已加入待处理队列（队列当前已暂停）。", {
      timeout: 20000,
    });
    expect(await notice.getAttribute("data-status")).toBe("paused");
    expect(await notice.innerText()).not.toContain("已发送");
    expect(await notice.innerText()).not.toContain("已开始");

    const after = await getSnapshot(bookId);
    expect(after.snapshot.queue.pending_count).toBe(3);
    const added = after.snapshot.queue.items.find(
      (item) => item.id !== after.snapshot.queue.items[0]?.id,
    );
    // 全部队列项仍是 paused/user_stop（新提交继承暂停态，不会自动开始）。
    expect(after.snapshot.queue.items.every((i) => i.status === "paused")).toBe(true);
    expect(after.snapshot.queue.items.every((i) => i.status_reason === "user_stop")).toBe(
      true,
    );
    expect(after.snapshot.active_run).toBeNull();
    expect(added).toBeTruthy();
    await realShot(page, "real-1.2-queue-paused-new-submit", page.getByTestId("aui2-queue"));
  });

  test("队列满 10 条：主输入框发送失败固定文案、保留原文、无幽灵消息", async ({ page }) => {
    const create = await fetch(`${ORIGIN}/api/novels`, {
      method: "POST",
      headers: authHeaders(token),
      body: JSON.stringify({ name: `e2e-v2-full-${Date.now()}`, source: "manual" }),
    });
    if (!create.ok) throw new Error(`建书失败 ${create.status}`);
    const created = (await create.json()) as { id?: string; data?: { id?: string } };
    const bookId = created.data?.id ?? created.id ?? "";
    for (let i = 0; i < 10; i += 1) {
      const sub = await v2Command("submit_input", {
        novel_id: bookId,
        thread_key: THREAD,
        text: `队列满占位 ${i + 1}`,
      });
      if (sub.status !== 200) throw new Error(`第 ${i + 1} 条入队失败 ${JSON.stringify(sub.body)}`);
    }
    const before = await getSnapshot(bookId);
    expect(before.snapshot.queue.pending_count).toBe(10);

    await openWorkbench(page, bookId);
    const box = page.getByTestId("aui2-dock").getByRole("textbox").first();
    await expect(box).toBeVisible();
    await expect(box).toBeEnabled();
    await box.fill("队列满时保留我这条输入");
    await box.press("Enter");

    const notice = page.getByTestId("aui2-sync-notice");
    await expect(notice).toContainText(
      "这个对话的待处理消息已满（上限 10 条）。请等前面的消息处理完，或先移除一条，再发送。",
      { timeout: 20000 },
    );
    // 输入没有被清空，也没有新建本地幽灵消息。
    expect(await box.inputValue()).toBe("队列满时保留我这条输入");
    expect(await page.getByTestId("aui2-queue-view").count()).toBeGreaterThan(0);
    const after = await getSnapshot(bookId);
    expect(after.snapshot.queue.pending_count).toBe(10);
    expect(after.snapshot.queue.items.some((item) => item.id)).toBe(true);
    await realShot(page, "real-1.2-queue-full", page.getByTestId("aui2-queue"));
  });

  test("同一 continue_one command id 重复提交：第二次是幂等重放，不会重复放行/重复起 run", async ({
    page,
  }) => {
    const { bookId } = await makePausedQueue("dup-id");
    const commandId = `dup_continue_${Date.now()}`;
    const makeBody = () =>
      JSON.stringify({
        command_id: commandId,
        request_id: commandId,
        command_type: "continue_one",
        payload: { novel_id: bookId, thread_key: THREAD },
      });
    const first = await fetch(`${ORIGIN}/api/assistant/v2/commands`, {
      method: "POST",
      headers: authHeaders(token),
      body: makeBody(),
    });
    expect(first.status, await first.clone().text()).toBe(200);
    const firstBody = (await first.json()) as Record<string, unknown>;
    const mid = await getSnapshot(bookId);
    // 第一次确实有副作用：队首被释放为 queued，或直接起了活跃 run。
    expect(
      mid.snapshot.active_run !== null ||
        mid.snapshot.queue.items.some((item) => item.status === "queued"),
    ).toBe(true);
    const second = await fetch(`${ORIGIN}/api/assistant/v2/commands`, {
      method: "POST",
      headers: authHeaders(token),
      body: makeBody(),
    });
    expect(second.status, await second.clone().text()).toBe(200);
    const secondBody = (await second.json()) as Record<string, unknown>;
    // 同一 command id 重放返回同一收据；不产生第二次副作用。
    const summarize = (body: Record<string, unknown>) => ({
      command_type: body.command_type,
      outcome: body.outcome,
      result: body.result,
    });
    expect(summarize(secondBody)).toEqual(summarize(firstBody));
    const after = await getSnapshot(bookId);
    // 第二次同 id 重放不再改状态：快照与第一次完成后完全一致。
    const shape = (snap: typeof mid) => ({
      pending: snap.snapshot.queue.pending_count,
      activeRunId: snap.snapshot.active_run?.id ?? null,
      items: snap.snapshot.queue.items.map((item) => ({
        id: item.id,
        status: item.status,
        reason: item.status_reason,
      })),
    });
    expect(shape(after)).toEqual(shape(mid));
  });

  test("held_after_restart / held_after_logout 期间新提交继承 held（不自动开始）", async ({
    page,
  }) => {
    for (const [state, reason] of [
      ["held_after_restart", "app_restart"],
      ["held_after_logout", "logout"],
    ] as const) {
      const { bookId } = await makePausedQueue(`inherit-${state}`, state, reason);
      await openWorkbench(page, bookId);
      const box = page.getByTestId("aui2-dock").getByRole("textbox").first();
      await expect(box).toBeVisible();
      await box.fill(`held 期间新提交 ${state}`);
      await box.press("Enter");
      const notice = page.getByTestId("aui2-sync-submit-notice");
      await expect(notice).toHaveText("已加入待处理队列（队列当前已暂挂）。", {
        timeout: 20000,
      });
      expect(await notice.getAttribute("data-status")).toBe("held");
      const after = await getSnapshot(bookId);
      expect(after.snapshot.queue.pending_count).toBe(3);
      expect(after.snapshot.queue.items.every((i) => i.status === state)).toBe(true);
      expect(after.snapshot.queue.items.every((i) => i.status_reason === reason)).toBe(
        true,
      );
      expect(after.snapshot.active_run).toBeNull();
    }
  });

  test("并发满排队后自动开始：book 名额被占→提交 queued/concurrency_wait；完成占用 run 后自动启动下一个 run", async ({
    page,
  }) => {
    freeUserConcurrency();
    // 书 A：vol 线程建会话（待用），chat 线程建另一个会话并占用本书并发名额。
    const create = await fetch(`${ORIGIN}/api/novels`, {
      method: "POST",
      headers: authHeaders(token),
      body: JSON.stringify({ name: `e2e-v2-conc-${Date.now()}`, source: "manual" }),
    });
    if (!create.ok) throw new Error(`建书失败 ${create.status}`);
    const created = (await create.json()) as { id?: string; data?: { id?: string } };
    const bookId = created.data?.id ?? created.id ?? "";
    const otherThread = "chat";
    const volSub = await v2Command("submit_input", {
      novel_id: bookId,
      thread_key: THREAD,
      text: "vol 待处理",
    });
    expect(volSub.status).toBe(200);
    const volSnap = await getSnapshot(bookId);
    // 清掉 vol 的首条，让这个测试的队列状态从干净开始。
    for (const item of volSnap.snapshot.queue.items) {
      await v2Command("queue_remove", { inbox_id: item.id });
    }
    const volSession = volSnap.snapshot.current_session_id;

    const chatSub = await v2Command("submit_input", {
      novel_id: bookId,
      thread_key: otherThread,
      text: "chat 占并发",
    });
    expect(chatSub.status).toBe(200);
    const chatSnap = await getSnapshot(bookId, otherThread);
    const chatSession = chatSnap.snapshot.current_session_id;
    for (const item of chatSnap.snapshot.queue.items) {
      await v2Command("queue_remove", { inbox_id: item.id });
    }
    const occupyingRunId = `run-conc-${randomUUID().slice(0, 8)}`;
    seedRunningRun(bookId, chatSession, occupyingRunId, otherThread);

    // vol 提交：书并发名额被 chat 的活跃 run 占满 → queued + concurrency_wait。
    const queuedSub = await v2Command("submit_input", {
      novel_id: bookId,
      thread_key: THREAD,
      text: "并发满排队的这条",
    });
    expect(queuedSub.status).toBe(200);
    const queuedSnap = await getSnapshot(bookId);
    const queuedItem = queuedSnap.snapshot.queue.items.find(
      (item) => item.status_reason === "concurrency_wait",
    );
    expect(queuedItem, JSON.stringify(queuedSnap.snapshot.queue)).toBeTruthy();
    expect(queuedSnap.snapshot.active_run).toBeNull();

    const follow = page.waitForRequest(
      (req) => req.url().includes("/threads/vol/follow"),
      { timeout: 30000 },
    );
    await openWorkbench(page, bookId);
    await follow;
    await expect(page.getByTestId("aui2-queue")).toBeVisible({ timeout: 20000 });
    await expect(page.getByTestId("aui2-queue-summary")).toHaveText(
      "当前并发名额已满，已排队，有空位后自动开始。",
      { timeout: 20000 },
    );
    await realShot(page, "real-1.2-queue-queued-concurrency", page.getByTestId("aui2-queue"));

    // 以 worker 的收口入口完成占用 run：completed 应自动调度 vol 的排队项。
    completeRunViaQueueService(occupyingRunId);

    await expect
      .poll(async () => {
        const s = await getSnapshot(bookId);
        return {
          pending: s.snapshot.queue.pending_count,
          activeId: s.snapshot.active_run?.id ?? null,
        };
      }, { timeout: 20000 })
      .toMatchObject({ pending: 0 });

    const after = await getSnapshot(bookId);
    expect(after.snapshot.active_run?.id).toBeTruthy();
    expect(after.snapshot.active_run?.id).not.toBe(occupyingRunId);
    // 浏览器也收到 follow/scope，排队面板退场（说明自动开始的 run 已占线程）。
    await expect(page.getByTestId("aui2-queue")).toHaveCount(0, { timeout: 20000 });
    expect(volSession).toBeTruthy();
  });
});
