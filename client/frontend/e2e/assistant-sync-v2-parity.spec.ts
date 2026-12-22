/**
 * c-agent-client-sync 5.2 parity 浏览器 e2e 空白项（隔离栈）：
 * - snapshot 回放：思考/工具泡泡、计划卡
 * - chip → submit_input 的一次性 tool_hint
 * - context_capacity → 容量条（含 hot 阈值）
 * - /new、/compact 的真实 UI 回执与守卫
 * - 硬地板 assistant.gate 卡（无审批行时的只读提示）
 * - 切页签 / 刷新仍能恢复后台 run
 * - 历史会话分页（加载更多）
 * - 首次 follow 断线 → reconnecting → 恢复后收到 run.terminal
 *
 * 只通过真实 API + 浏览器 route/SSE 注入 + 隔离容器的测试数据 seed。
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

const CAPTURE_DIR = path.resolve(process.cwd(), "../../docs/arc/captures/agent-harness-v2");

let token = "";
let username = "";
let originalConfig = "";

const authHeaders = (t: string) => ({
  Authorization: `Bearer ${t}`,
  "Content-Type": "application/json",
});

async function registerAndLogin(): Promise<string> {
  username = `e2e_par_${Date.now()}_${randomUUID().slice(0, 4)}`;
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
  const rid = `par_${type}_${Date.now()}_${randomUUID().slice(0, 4)}`;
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
  return {
    status: r.status,
    body: (await r.json().catch(() => ({}))) as Record<string, unknown>,
  };
}

async function getSnapshot(bookId: string, threadKey = THREAD) {
  const r = await fetch(
    `${ORIGIN}/api/assistant/v2/books/${bookId}/threads/${encodeURIComponent(threadKey)}/snapshot`,
    { headers: authHeaders(token) },
  );
  if (!r.ok) throw new Error(`snapshot ${r.status}: ${await r.text()}`);
  return (await r.json()) as {
    snapshot: {
      current_session_id: string;
      last_event_cursor: { session_seq: number } | null;
      messages: Array<Record<string, unknown>>;
      artifacts: Array<Record<string, unknown>>;
      context_capacity: Record<string, unknown> | null;
      queue: { items: Array<{ id: string }> };
      history_sessions: Array<Record<string, unknown>>;
    };
  };
}

async function makeBookWithMessage(tag: string, message: string) {
  const r = await fetch(`${ORIGIN}/api/novels`, {
    method: "POST",
    headers: authHeaders(token),
    body: JSON.stringify({ name: `e2e-v2-${tag}-${Date.now()}`, source: "manual" }),
  });
  if (!r.ok) throw new Error(`建书失败 ${r.status}: ${await r.text()}`);
  const body = (await r.json()) as { id?: string; data?: { id?: string } };
  const bookId = body.data?.id ?? body.id ?? "";
  const sub = await v2Command("submit_input", {
    novel_id: bookId,
    thread_key: THREAD,
    text: message,
  });
  if (sub.status !== 200) throw new Error(`submit 失败 ${JSON.stringify(sub.body)}`);
  const snap = await getSnapshot(bookId);
  for (const item of snap.snapshot.queue.items) {
    await v2Command("queue_remove", { inbox_id: item.id });
  }
  return { bookId, snapshot: await getSnapshot(bookId) };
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

/** 用真实 snapshot 作为底，只改要验证的字段；此后该书的 snapshot 都返回同一份。 */
async function serveMutatedSnapshot(
  page: Page,
  bookId: string,
  mutate: (snapshot: Record<string, any>) => void,
) {
  const response = await getSnapshot(bookId);
  mutate(response.snapshot as Record<string, any>);
  await page.route(
    `**/api/assistant/v2/books/${bookId}/threads/${THREAD}/snapshot*`,
    (route) => route.fulfill({ json: response }),
  );
}

function runPython(script: string) {
  execFileSync("docker", ["exec", "-i", CONTAINER, "python3", "-"], {
    input: script,
    stdio: ["pipe", "pipe", "inherit"],
  });
}

const b64Json = (value: unknown) => Buffer.from(JSON.stringify(value)).toString("base64");

function seedActiveRunForThread(opts: {
  bookId: string;
  threadKey: string;
  sessionId: string;
  runId: string;
}) {
  const data = b64Json({ ...opts, userId: username });
  const py = [
    "import sqlite3, json, base64",
    `data = json.loads(base64.b64decode(${JSON.stringify(data)}).decode())`,
    "con = sqlite3.connect('/app/data/novel-dev.db')",
    "con.execute('INSERT OR REPLACE INTO agent_runs (id,user_id,novel_id,thread_key,session_id,status) VALUES (?,?,?,?,?,?)', (data['runId'], data['userId'], data['bookId'], data['threadKey'], data['sessionId'], 'running'))",
    "con.commit(); con.close()",
  ].join("\n");
  runPython(py);
}

function insertRunTerminal(opts: { sessionId: string; runId: string }) {
  const data = b64Json({
    ...opts,
    type: "run.terminal",
    payload_json: JSON.stringify({
      run_id: opts.runId,
      status: "completed",
      status_reason: null,
      ended_at: "2026-12-16T00:45:00",
    }),
  });
  const py = [
    "import sqlite3, json, base64",
    `data = json.loads(base64.b64decode(${JSON.stringify(data)}).decode())`,
    "con = sqlite3.connect('/app/data/novel-dev.db')",
    "cur = con.cursor()",
    "row = cur.execute('select coalesce(max(session_seq),0)+1 from agent_events where session_id=?', (data['sessionId'],)).fetchone()",
    "cur.execute('INSERT INTO agent_events (session_id,session_seq,run_id,type,payload_json) VALUES (?,?,?,?,?)', (data['sessionId'], row[0], data['runId'], data['type'], data['payload_json']))",
    "con.commit(); con.close()",
  ].join("\n");
  runPython(py);
}

function followSseBody(frames: unknown[]) {
  return frames
    .map((frame) => `event: session_event\ndata: ${JSON.stringify(frame)}\n\n`)
    .join("");
}

function sessionFrame(sessionId: string, seq: number, type: string, payload: unknown) {
  return {
    kind: "session_event",
    session_id: sessionId,
    session_seq: seq,
    scope_type: null,
    scope_id: null,
    scope_seq: null,
    thread_key: null,
    global_id: 7000 + seq,
    run_id: "run-parity",
    type,
    payload,
    created_at: "2026-12-16T01:00:00",
    durable: true,
    cursor: { session_id: sessionId, session_seq: seq },
  };
}

test.describe("5.2 parity 补缺（隔离栈浏览器 e2e）", () => {
  test.skip(!ORIGIN || !CLIENT_DATA, "需要 E2E_BASE_URL / E2E_CLIENT_DATA 指向隔离 v2 栈");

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

  test("snapshot 回放：payload.process 的思考/工具泡泡与 plan_snapshot 计划卡", async ({ page }) => {
    const { bookId } = await makeBookWithMessage("trace", "回放底线消息");
    await serveMutatedSnapshot(page, bookId, (snapshot) => {
      const template = snapshot.messages[0] ?? {
        created_at: "2026-12-16T00:00:00",
        updated_at: "2026-12-16T00:00:00",
      };
      const base = {
        ...template,
        run_id: "run-trace",
        attempt_id: "att-trace",
        status: "done",
        tool_call_id: null,
        created_at: "2026-12-16T01:00:00",
        updated_at: "2026-12-16T01:00:00",
      };
      snapshot.messages = [
        ...snapshot.messages,
        {
          ...base,
          id: "m-proc",
          seq: 10,
          role: "assistant",
          kind: "text",
          content: "先读一下页面。",
          payload: {
            process: [
              { kind: "thinking", text: "想清楚再动手" },
              {
                kind: "tool",
                tool: "read_page_fields",
                stepId: "step-1",
                label: "读取页面字段",
                note: "读到了",
                args: "{}",
                ok: true,
              },
            ],
          },
        },
        {
          ...base,
          id: "m-tool-call",
          seq: 11,
          role: "assistant",
          kind: "tool_call",
          content: "现在去读。",
          tool_call_id: "call-trace",
          payload: {
            tool_calls: [
              {
                id: "call-trace",
                type: "function",
                function: { name: "read_page_fields", arguments: "{}" },
              },
            ],
          },
        },
        {
          ...base,
          id: "m-tool-result",
          seq: 12,
          role: "tool",
          kind: "tool_result",
          content: "字段已读",
          tool_call_id: "call-trace",
          payload: { tool: "read_page_fields", args: { x: 1 }, ok: true },
        },
      ];
      snapshot.artifacts = [
        ...snapshot.artifacts,
        {
          id: "plan-parity",
          session_id: snapshot.current_session_id,
          run_id: "run-trace",
          message_id: null,
          kind: "plan_snapshot",
          payload: {
            plan: {
              id: "plan-parity",
              note: "按顺序做",
              items: [
                { id: "p1", title: "核对设定", status: "done" },
                { id: "p2", title: "起草正文", status: "active" },
              ],
            },
          },
          target_key: "plan-parity",
          target_version: null,
          status: "read_only",
          adopted_at: null,
          created_at: "2026-12-16T01:00:00",
          origin: "runtime",
        },
      ];
    });
    await openWorkbench(page, bookId);

    const thinking = page.getByTestId("chat-proc-thinking").first();
    const tools = page.getByTestId("chat-proc-tool");
    await expect(thinking).toBeVisible({ timeout: 25000 });
    await expect(tools.first()).toBeVisible();
    await expect(thinking).toContainText("思考过程");
    await expect(tools.first()).toContainText("read_page_fields");
    await expect(page.getByTestId("chat-plan")).toBeVisible();
    await expect(page.getByTestId("chat-plan")).toContainText("核对设定");
    await expect(page.getByTestId("chat-plan")).toContainText("起草正文");
  });

  test("计划卡终态「已中断」+ 重新发起只预填并聚焦输入框、不自动发送", async ({ page }) => {
    const { bookId } = await makeBookWithMessage("plan-terminal", "计划终态前置消息");
    await serveMutatedSnapshot(page, bookId, (snapshot) => {
      const template = snapshot.messages[0] ?? {
        created_at: "2026-12-16T00:00:00",
        updated_at: "2026-12-16T00:00:00",
      };
      const base = {
        ...template,
        run_id: "run-plan-term",
        attempt_id: "att-plan-term",
        tool_call_id: null,
        created_at: "2026-12-16T02:00:00",
        updated_at: "2026-12-16T02:00:00",
      };
      snapshot.messages = [
        ...snapshot.messages,
        {
          ...base,
          id: "m-plan-terminal",
          seq: 10,
          role: "assistant",
          kind: "text",
          content: "这一轮没有完成。",
          status: "interrupted",
          payload: {},
        },
      ];
      snapshot.artifacts = [
        ...(snapshot.artifacts ?? []),
        {
          id: "plan-terminal-1",
          session_id: snapshot.current_session_id,
          run_id: "run-plan-term",
          message_id: null,
          kind: "plan_snapshot",
          payload: {
            plan: {
              id: "plan-terminal-1",
              note: "按顺序做",
              items: [
                { id: "p1", title: "核对设定", status: "done" },
                { id: "p2", title: "起草正文", status: "active" },
                { id: "p3", title: "复核口吻", status: "pending" },
              ],
            },
          },
          target_key: "plan-terminal-1",
          target_version: null,
          status: "read_only",
          adopted_at: null,
          created_at: "2026-12-16T02:00:00",
          origin: "runtime",
        },
      ];
    });
    await openWorkbench(page, bookId);
    const plan = page.getByTestId("chat-plan");
    await expect(plan).toBeVisible({ timeout: 25000 });
    await expect(plan.getByTestId("chat-plan-badge")).toHaveText("已中断");
    await expect(plan).toContainText("还有 2 件没做");
    await expect(plan.getByTestId("chat-plan-terminal-note")).toHaveText(
      "应用重新打开，这一轮没有完成。未完成项不会自动继续。",
    );
    await expect(plan.getByTestId("chat-plan-restart-btn")).toHaveText("重新发起");
    await expect(plan.getByTestId("chat-plan-restart-hint")).toHaveText(
      "会新建一轮，不会从断点继续，也不会自动执行。发送前可以修改计划。",
    );
    const composer = page.locator('textarea[data-sender-input="true"]').first();
    await expect(composer).toHaveValue("");
    const commandsBefore: string[] = [];
    page.on("request", (req) => {
      if (req.method() !== "GET" && req.url().includes("/api/assistant/v2/commands")) {
        commandsBefore.push(req.url());
      }
    });
    fs.mkdirSync(CAPTURE_DIR, { recursive: true });
    await page.setViewportSize({ width: 1280, height: 1100 });
    await plan.evaluate((el) =>
      el.scrollIntoView({ block: "center", behavior: "instant" as ScrollBehavior }),
    );
    await page.waitForTimeout(300);
    await page.screenshot({
      path: path.join(CAPTURE_DIR, "real-1.2-plan-terminal.png"),
      fullPage: false,
    });

    await plan.getByTestId("chat-plan-restart-btn").click();
    const expectedPrefill =
      "请重新发起这个计划。\n先检查当前进度，不要重复已完成内容。\n还有 2 件没做：起草正文、复核口吻";
    await expect(composer).toHaveValue(expectedPrefill);
    await expect(composer).toBeFocused();
    await expect(composer).toBeEditable();
    // 只是可编辑预填：没有发任何命令，仍可改写。
    expect(commandsBefore).toEqual([]);
    await composer.fill(`${expectedPrefill}\n先只写前两章。`);
    await expect(composer).toHaveValue(/先只写前两章。/);
    await page.waitForTimeout(250);
    await page.screenshot({
      path: path.join(CAPTURE_DIR, "real-1.2-plan-restart-prefill.png"),
      fullPage: false,
    });
  });

  test("chip 一次性 tool_hint：点设定页 chip 的 submit_input 带 tool/args，下一条普通提交不带", async ({
    page,
  }) => {
    const { bookId } = await makeBookWithMessage("chip", "chip 前置消息");
    const commands: Array<Record<string, any>> = [];
    page.on("request", (req) => {
      if (req.url().endsWith("/api/assistant/v2/commands") && req.method() === "POST") {
        commands.push(req.postDataJSON() as Record<string, any>);
      }
    });
    await page.addInitScript((t) => localStorage.setItem("auth_token", t), token);
    await page.route("**/api/auth/check-auth", (route) =>
      route.fulfill({ json: { code: 0, data: {} } }),
    );
    await page.goto(`${ORIGIN}/#/novel/${bookId}`, { waitUntil: "domcontentloaded" });
    await page.keyboard.press("Escape");
    const chip = page.getByTestId("aui2-chip-settings_genre_core_promise");
    await expect(chip).toBeVisible({ timeout: 20000 });
    const countBefore = commands.length;
    await chip.click();
    await expect.poll(() => commands.length, { timeout: 20000 }).toBeGreaterThan(countBefore);
    const fromChip = commands.find((cmd) => cmd.command_type === "submit_input");
    // v2 submit 契约把页面快照放在 payload.snapshot；后端 loop 从 snapshot.tool_hint 读。
    expect(fromChip?.payload.snapshot?.tool_hint).toEqual({
      tool: "settings_genre_core_promise",
      args: {},
    });
    expect(fromChip?.payload.tool_hint).toBeUndefined();
    expect(fromChip?.payload.text).toBe("给我几个「主要看什么」的核心看点候选。");

    // 同一输入框再发普通文本：tool_hint 是一次性的，不能粘在下一条上。
    const box = page.getByTestId("aui2-dock").getByRole("textbox").first();
    await expect(box).toBeVisible();
    await box.fill("普通提交不该带 tool_hint");
    await box.press("Enter");
    await expect
      .poll(() => commands.filter((cmd) => cmd.command_type === "submit_input").length, {
        timeout: 20000,
      })
      .toBeGreaterThanOrEqual(2);
    const plain = commands.filter((cmd) => cmd.command_type === "submit_input").at(-1);
    expect(plain?.payload.text).toContain("普通提交不该带 tool_hint");
    expect(plain?.payload.snapshot?.tool_hint).toBeUndefined();
  });

  test("容量条按服务端 context_capacity 渲染；85% 进入 hot 并提示 /compact", async ({
    page,
  }) => {
    const { bookId } = await makeBookWithMessage("ctx", "容量条前置消息");
    await serveMutatedSnapshot(page, bookId, (snapshot) => {
      const cap = snapshot.context_capacity ?? {
        estimated_tokens: 0,
        window: 128000,
        pct: 0,
        ratio: 0,
        should_compact: false,
        threshold_tokens: 102400,
        threshold_pct: 80,
        remaining_tokens: 128000,
        window_source: "default",
        window_matched: null,
        model: "model-x",
        provider: "",
        vendor: "",
        estimator: "chars/4",
        breakdown: { messages: 0, system: 0, tools: 0, dynamic_context: 0, total: 0 },
        max_output: null,
        cap_tokens: 250000,
      };
      snapshot.context_capacity = {
        ...cap,
        estimated_tokens: 12000,
        window: 64000,
        pct: 85,
        ratio: 0.1875,
        should_compact: true,
        threshold_tokens: 51200,
        threshold_pct: 80,
        remaining_tokens: 52000,
      };
    });
    await openWorkbench(page, bookId);
    const meter = page.getByTestId("aui2-ctx-meter");
    await expect(meter).toBeVisible({ timeout: 20000 });
    await expect(meter).toContainText("上下文 12000/64000（85%）");
    await expect(meter).toContainText("建议输入 /compact 压缩");
    expect(await meter.evaluate((el) => el.classList.contains("hot"))).toBe(true);
    const width = await meter.locator(".cd-ctx-fill").evaluate((el) => (el as HTMLElement).style.width);
    expect(width).toBe("85%");
  });

  test("/new 与 /compact UI：真实回执、空会话 no_content、队列忙守卫", async ({ page }) => {
    const { bookId } = await makeBookWithMessage("slash", "斜杠命令前置消息");
    const before = await getSnapshot(bookId);
    const beforeCurrent = before.snapshot.current_session_id;
    await openWorkbench(page, bookId);
    const box = page.getByTestId("aui2-dock").getByRole("textbox").first();
    await expect(box).toBeVisible();

    // /new：成功回执 + 历史入口；current 真的切换。
    await box.fill("/new");
    await box.press("Enter");
    await expect(page.getByTestId("aui2-sync-submit-notice")).toContainText(
      "已新建对话。上一段对话已保存到‘历史会话’",
      { timeout: 20000 },
    );
    await expect(page.getByTestId("aui2-new-history-link")).toBeVisible();
    await expect
      .poll(async () => (await getSnapshot(bookId)).snapshot.current_session_id, {
        timeout: 15000,
      })
      .not.toBe(beforeCurrent);

    // /compact：空会话走真实 no_content 回执（不是伪装压缩成功）。
    await box.fill("/compact");
    await box.press("Enter");
    await expect(page.getByTestId("aui2-sync-submit-notice")).toHaveText(
      "当前对话还没有可压缩的内容。",
      { timeout: 20000 },
    );

    // 队列有 pending：/new 与 /compact 的守卫固定文案，不改变 current。
    const currentBeforeGuard = (await getSnapshot(bookId)).snapshot.current_session_id;
    const queued = await v2Command("submit_input", {
      novel_id: bookId,
      thread_key: THREAD,
      text: "让队列忙起来",
    });
    expect(queued.status, JSON.stringify(queued.body)).toBe(200);
    await box.fill("/new");
    await box.press("Enter");
    const notice = page.getByTestId("aui2-sync-notice");
    await expect(notice).toContainText(
      "还有 1 条待处理消息，不能新建对话。请先处理或移除它们。",
      { timeout: 20000 },
    );
    await expect(notice).toHaveAttribute("data-status", "blocked");
    expect((await getSnapshot(bookId)).snapshot.current_session_id).toBe(
      currentBeforeGuard,
    );

    await box.fill("/compact");
    await box.press("Enter");
    await expect(notice).toContainText(
      "现在还不能压缩上下文：请先等这一轮结束，并处理完待处理消息。",
      { timeout: 20000 },
    );
  });

  test("硬地板 assistant.gate 卡：显示本人确认与拒绝文案，不冒充可批准卡（无 approval 行时）", async ({
    page,
  }) => {
    const { bookId, snapshot } = await makeBookWithMessage("hardfloor", "硬地板前置消息");
    const sessionId = snapshot.snapshot.current_session_id;
    const seq = (snapshot.snapshot.last_event_cursor?.session_seq ?? 0) + 1;
    const frame = sessionFrame(sessionId, seq, "assistant.gate", {
      gate_event: {
        type: "gate",
        outcome: "approval_required",
        approved: false,
        tool: "delete_whole_book",
        reason: "hard_floor",
        effect: "write",
        approval: "hard_floor",
        human_only: true,
        approval_id: "ap-hard-floor-parity",
        refusal: "这一步需要授权，批准后才会执行。",
      },
    });
    await page.route(
      `**/api/assistant/v2/books/${bookId}/threads/${THREAD}/follow*`,
      (route) =>
        route.fulfill({
          status: 200,
          contentType: "text/event-stream",
          body: followSseBody([frame]),
        }),
    );
    await openWorkbench(page, bookId);

    const card = page.getByTestId("aui2-hard-floor-card");
    await expect(card).toBeVisible({ timeout: 25000 });
    await expect(card).toHaveAttribute("data-human-only", "true");
    await expect(page.getByTestId("aui2-policy-gate-human-only")).toContainText(
      "本人确认",
    );
    await expect(page.getByTestId("aui2-policy-gate-message")).toHaveText(
      "这一步需要授权，批准后才会执行。",
    );
    // 硬地板没有真实审批行时不能点“允许”（gate 卡只是只读说明）。
    await expect(card.getByTestId("aui2-gate-approve")).toHaveCount(0);
  });

  test("切页签 / 刷新后台 run：另一线程 active run 经 overview 显示，切设定再回写作、reload 后仍在", async ({
    page,
  }) => {
    const { bookId } = await makeBookWithMessage("bg", "vol 前置消息");
    const sub = await v2Command("submit_input", {
      novel_id: bookId,
      thread_key: "chat",
      text: "后台线程的会话",
    });
    expect(sub.status, JSON.stringify(sub.body)).toBe(200);
    const chatSnap = await getSnapshot(bookId, "chat");
    for (const item of chatSnap.snapshot.queue.items) {
      await v2Command("queue_remove", { inbox_id: item.id });
    }
    const chatSession = chatSnap.snapshot.current_session_id;
    seedActiveRunForThread({
      bookId,
      threadKey: "chat",
      sessionId: chatSession,
      runId: `run-bg-${randomUUID().slice(0, 8)}`,
    });
    await openWorkbench(page, bookId);
    const row = page.getByTestId("aui2-sync-thread-chat");
    await expect(row).toBeVisible({ timeout: 20000 });
    await expect(row).toContainText("后台线程 · chat · 运行中");

    // 切页签：当前线程从 vol 变 set:genre，chat 的后台 run 摘要不能丢。
    await page.locator(".mtab", { hasText: "设定" }).first().click();
    await expect(row).toBeVisible({ timeout: 20000 });
    await page.locator(".mtab", { hasText: "写作" }).first().click();
    await expect(row).toBeVisible({ timeout: 20000 });

    // 整页刷新：overview 重新取回后台 run。
    await page.reload({ waitUntil: "domcontentloaded" });
    await page.keyboard.press("Escape");
    await page.locator(".mtab", { hasText: "写作" }).first().click();
    await expect(page.getByTestId("aui2-dock")).toBeVisible({ timeout: 20000 });
    await expect(page.getByTestId("aui2-sync-thread-chat")).toBeVisible({
      timeout: 20000,
    });
    await expect(page.getByTestId("aui2-sync-thread-chat")).toContainText(
      "后台线程 · chat · 运行中",
    );
  });

  test("历史分页：首屏 20 条 + 加载更多 → 追加到全部会话、按钮随之消失", async ({
    page,
  }) => {
    const { bookId } = await makeBookWithMessage("paging", "分页前置消息");
    for (let i = 0; i < 22; i += 1) {
      const r = await v2Command("new", { novel_id: bookId, thread_key: THREAD });
      expect(r.status, JSON.stringify(r.body)).toBe(200);
    }
    const history = (await (
      await fetch(
        `${ORIGIN}/api/assistant/v2/books/${bookId}/threads/${THREAD}/history?limit=100&offset=0`,
        { headers: authHeaders(token) },
      )
    ).json()) as { sessions: Array<{ id: string }> };
    expect(history.sessions.length).toBeGreaterThan(20);

    await openWorkbench(page, bookId);
    await page.getByTestId("aui2-history-open").click();
    const items = page.locator('[data-testid^="aui2-history-item-"]');
    const more = page.getByTestId("aui2-history-load-more");
    await expect(more).toBeVisible({ timeout: 15000 });
    await expect.poll(() => items.count(), { timeout: 15000 }).toBe(20);
    await page.setViewportSize({ width: 1280, height: 1100 });
    await more.scrollIntoViewIfNeeded();
    await page.waitForTimeout(250);
    fs.mkdirSync(CAPTURE_DIR, { recursive: true });
    await page.screenshot({
      path: path.join(CAPTURE_DIR, "real-1.2-history-pagination.png"),
      fullPage: false,
    });
    await page.setViewportSize({ width: 1280, height: 720 });
    await more.click();
    await expect.poll(() => items.count(), { timeout: 15000 }).toBe(
      history.sessions.length,
    );
    await expect(more).toHaveCount(0);
  });

  test("首次 follow 断线：显示 reconnecting（不冒充终态），随后恢复并收到 run.terminal 已完成", async ({
    page,
  }) => {
    const { bookId, snapshot } = await makeBookWithMessage("reconnect", "断线重连前置消息");
    const sessionId = snapshot.snapshot.current_session_id;
    let failAgain = true;
    let followCalls = 0;
    await page.route(
      `**/api/assistant/v2/books/${bookId}/threads/${THREAD}/follow*`,
      (route) => {
        followCalls += 1;
        if (failAgain) {
          return route.fulfill({ status: 503, contentType: "text/plain", body: "temporarily down" });
        }
        return route.continue();
      },
    );
    await openWorkbench(page, bookId);
    const reconnecting = page.getByTestId("aui2-sync-reconnecting");
    await expect(reconnecting).toBeVisible({ timeout: 15000 });
    await expect(reconnecting).toHaveText("连接断开，正在重新连接…");
    await expect(page.getByTestId("aui2-terminal")).toHaveCount(0);

    failAgain = false;
    await expect.poll(() => followCalls, { timeout: 30000 }).toBeGreaterThan(1);
    await expect(reconnecting).toHaveCount(0, { timeout: 30000 });

    const runId = `run-reconnect-${randomUUID().slice(0, 8)}`;
    insertRunTerminal({ sessionId, runId });
    const terminal = page.getByTestId("aui2-terminal");
    await expect(terminal).toBeVisible({ timeout: 20000 });
    await expect(terminal).toHaveText("已完成");
    await expect(terminal).toHaveAttribute("data-status", "completed");
  });

  test("live transient：assistant.thinking 帧实时渲染思考泡泡（非 durable 回放）", async ({
    page,
  }) => {
    const { bookId, snapshot } = await makeBookWithMessage("livethink", "实时思考前置消息");
    const sessionId = snapshot.snapshot.current_session_id;
    const frame = {
      kind: "transient",
      type: "assistant.thinking",
      phase: "thinking",
      session_id: sessionId,
      run_id: "run-live-think",
      attempt_id: "att-live-think",
      message_id: null,
      seq: 1,
      offset: 0,
      payload: { text: "实时思考泡泡：先看设定再下笔" },
      durable: false,
      cursor: null,
      created_at: "2026-12-16T01:10:00",
      user_id: username,
      novel_id: bookId,
      thread_key: THREAD,
    };
    await page.route(
      `**/api/assistant/v2/books/${bookId}/threads/${THREAD}/follow*`,
      (route) =>
        route.fulfill({
          status: 200,
          contentType: "text/event-stream",
          body: followSseBody([frame]),
        }),
    );
    await openWorkbench(page, bookId);
    const thinking = page.getByTestId("chat-proc-thinking").first();
    await expect(thinking).toBeVisible({ timeout: 25000 });
    // 点开泡泡（OperateCard 默认折叠）读正文。
    await thinking.getByText("思考过程").click();
    await expect(page.getByTestId("chat-proc-thinking-body")).toContainText(
      "实时思考泡泡：先看设定再下笔",
    );
  });
});
