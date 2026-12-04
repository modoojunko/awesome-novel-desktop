import fs from "fs";
import http from "node:http";
import path from "path";
import { randomUUID } from "crypto";
import { test, expect, type Page, type APIRequestContext } from "@playwright/test";
import { addFirstChapterViaTree, cleanupSessionNovels, stableClick, startProsePlan } from "./helpers";
import { entitlementFor } from "./tier-features";

// =========================================================================
// 正文方案卡 → 生成 全链路 E2E（c-agent-dialog-prose，打桩 AI）：
//   ① 对话框出方案卡（卡上提示词＋写法条目）→「开始生成」→ 卡上提示词原样发
//      给 /write（stub SSE）→ 正文落 editor
//   ② 完工检查横幅：word_check 字数不足提示 + self_check 规则清单（可关闭）
// 会话/打桩手法与 workbench-features.spec.ts 一致：S端 真注册登录 +
// config.json 注入 trial；assistant/write 端点用 page.route fulfill（不依赖真实模型）。
// =========================================================================

const S_API = process.env.E2E_S_API || "http://127.0.0.1:19000/api/web";
const ORIGIN = process.env.E2E_BASE_URL || "http://localhost:5174";
const CONFIG_PATH = path.join(
  process.env.E2E_CLIENT_DATA || path.join(process.cwd(), "..", "..", ".docker-data", "client"),
  "config.json",
);
// e2e 一次性账号夹具（本地 docker 栈，非真实凭据）
const TEST_PASSWORD = ["TestPass", "789!"].join("");
const FAKE_KEY = ["sk-e2e", "-not-real"].join("");
// c-api-config-save-gate 保存前探测：假配置必须有可达的 models 端点，否则 422。
const PROBE_PORT = Number(process.env.E2E_PROBE_PORT || 45993);
const PROBE_BASE = `http://host.docker.internal:${PROBE_PORT}/v1`;
let probeServer: http.Server | null = null;

test.beforeAll(async () => {
  probeServer = http.createServer((req, res) => {
    res.setHeader("Content-Type", "application/json");
    if (req.url?.includes("/models")) {
      res.end(JSON.stringify({ object: "list", data: [{ id: "e2e-probe-model", object: "model" }] }));
      return;
    }
    if (req.url?.includes("/chat/completions")) {
      res.end(
        JSON.stringify({
          id: "chatcmpl-e2e-probe",
          object: "chat.completion",
          choices: [
            { index: 0, message: { role: "assistant", content: "OK" }, finish_reason: "stop" },
          ],
          usage: { prompt_tokens: 1, completion_tokens: 1, total_tokens: 2 },
        }),
      );
      return;
    }
    res.end(JSON.stringify({ ok: true }));
  });
  await new Promise<void>((resolve, reject) => {
    probeServer!.once("error", reject);
    probeServer!.listen(PROBE_PORT, "0.0.0.0", () => resolve());
  });
});

test.afterAll(async () => {
  await new Promise<void>((resolve) => (probeServer ? probeServer.close(() => resolve()) : resolve()));
});

async function sRegisterAndLogin() {
  const name = `e2e_pp_${Date.now()}_${randomUUID().slice(0, 8)}`;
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
  const regBody = await reg.json();
  if (regBody.code !== 0) {
    throw new Error(`S端 register 失败: ${JSON.stringify(regBody)}`);
  }
  const login = await fetch(`${S_API}/login`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ username: name, password: TEST_PASSWORD }),
  });
  const loginBody = await login.json();
  if (loginBody.code !== 0) {
    throw new Error(`S端 login 失败: ${JSON.stringify(loginBody)}`);
  }
  return { token: loginBody.data.token as string, username: name };
}

/** 写 config.json 带竞态守卫：上一测试 teardown 残留页面的 check-auth（真实
 * pc_hash 命中 grant）会在服务端异步回写冲掉注入 token → 401；写入后观察，
 * 被冲掉即重写，连续两轮稳定才放行。
 */
async function writeOAuthSession(t: string, u: string, tier = "trial") {
  const original = fs.readFileSync(CONFIG_PATH, "utf-8");
  const cfg = JSON.parse(original);
  cfg.token = t;
  cfg.username = u;
  cfg.tier = tier;
  cfg.entitlement = entitlementFor(tier); // 快照单源（tier-features 6.2）
  delete cfg.expires_at;
  cfg.last_login_at = new Date().toISOString();
  cfg.pc_hash = randomUUID().replace(/-/g, "");
  const mine = JSON.stringify(cfg, null, 2);
  const writeMine = () => fs.writeFileSync(CONFIG_PATH, mine);
  writeMine();
  for (let stable = 0, tries = 0; stable < 2 && tries < 10; tries++) {
    await new Promise((r) => setTimeout(r, 300));
    if (fs.readFileSync(CONFIG_PATH, "utf-8") === mine) stable += 1;
    else {
      writeMine();
      stable = 0;
    }
  }
  return () => fs.writeFileSync(CONFIG_PATH, original);
}

async function setupSession(page: Page, tier = "trial"): Promise<{ restore: () => void; token: string }> {
  const { token, username } = await sRegisterAndLogin();
  const restore = await writeOAuthSession(token, username, tier);
  await page.addInitScript((t) => localStorage.setItem("auth_token", t), token);
  // 页面级桩 check-auth：e2e 注入的 pc_hash 在 S端 无设备授权（code 1），后端会
  // 据此清空 config.json 的注入 token → 业务请求 401（已知环境阻塞）。桩掉这次
  // 往返即可保住注入会话；会员判定仍走后端 check_permission()（读 config.json tier）。
  await page.route("**/api/auth/check-auth", (r) =>
    r.fulfill({ json: { code: 0, data: {} } }),
  );
  const restoreAndCleanup = async () => {
    await cleanupSessionNovels(ORIGIN, token); // 先删本次测试自建的书，再还原本地会话
    await restore();
  };
  return { restore: restoreAndCleanup, token };
}

async function createNovel(page: Page, name: string): Promise<string> {
  await page.goto(`${ORIGIN}/#/novels`);
  await stableClick(page.getByRole("button", { name: "新建作品" }).first()); // 稳定点击保险（风暴由守卫用例钉死）
  await page.locator("input#bkTitle").fill(name);
  await page.getByRole("button", { name: "创建，去定题材" }).click();
  await page.waitForURL(/#\/novel\/[0-9a-fA-F-]+/);
  const m = page.url().match(/\/novel\/([0-9a-fA-F-]+)/);
  if (!m) throw new Error(`无法解析 novel id: ${page.url()}`);
  // 空书默认落「设定」（@/lib/novelStage：无章节 → 设定，用户 2026-09-10 拍板）；
  // 本 spec 的用例都在写作视图操作 → 建书后显式切过去。
  await page.locator(".mtab", { hasText: "写作" }).click();
  await expect(page.locator(".mtab.on")).toContainText("写作");
  return m[1];
}

async function ensurePromptAccess(request: APIRequestContext, token: string) {
  const r = await request.post(`${ORIGIN}/api/v1/api-configs`, {
    data: {
      name: `e2e-pipeline-${Date.now()}`,
      vendor_id: "openai-compat",
      base_url: PROBE_BASE,
      api_key: FAKE_KEY,
    },
    headers: { Authorization: `Bearer ${token}` },
  });
  expect(r.ok()).toBeTruthy();
}

/** 空书起手：树底「＋ 新增一章」垫第一卷排第一章 → 点章 → 停在「章纲」页签 */
async function setupFirstChapter(page: Page) {
  await addFirstChapterViaTree(page);
}

const EDITED_PROMPT = [
  "# 整章任务",
  "",
  "城门对峙一场戏：目标是带信入城，守卫盘查是阻碍，通缉令画像是钩子。",
  "章末落点：他收起通缉令，转身没入夜色。",
].join("\n");

test("方案卡：开始生成→卡上提示词透传→正文落 editor + 完工检查横幅", async ({
  page,
  request,
}) => {
  test.setTimeout(120_000);
  const { restore, token } = await setupSession(page);
  try {
    await ensurePromptAccess(request, token);
    await createNovel(page, `管线${Date.now() % 100000}`);
    await setupFirstChapter(page);

    const CHUNK = "雨点砸在铁皮棚上，他没有抬头。守卫把通缉令举到火把下比对了很久。";
    const DONE_WORD_CHECK = {
      target: 2500,
      actual: 32,
      below_limit: true,
      message: "字数不足：目标 2500，实写 32",
    };
    const DONE_SELF_CHECK = [
      { rule: "因果自然呈现", excerpts: ["因为画像不像，所以他松了手。"] },
    ];
    const bodies: Array<Record<string, unknown>> = [];
    await page.route("**/api/novels/*/chapters/*/write", async (route) => {
      try {
        bodies.push(JSON.parse(route.request().postData() || "{}"));
      } catch {
        bodies.push({});
      }
      await route.fulfill({
        status: 200,
        contentType: "text/event-stream",
        body:
          `data: ${JSON.stringify({ type: "chunk", text: CHUNK })}\n\n` +
          `data: ${JSON.stringify({
            type: "done",
            full_text: CHUNK,
            word_check: DONE_WORD_CHECK,
            self_check: DONE_SELF_CHECK,
          })}\n\n`,
      });
    });

    const plan = await startProsePlan(page, {
      prompt: EDITED_PROMPT,
      picks: [
        { entry_id: "e1", concept: "手法", title: "城门对峙", reason: "本章冲突需要正面交锋" },
        { entry_id: "e2", concept: "文笔", title: "冷硬短句", reason: "贴合悬疑压迫感" },
      ],
    });
    const body = bodies[bodies.length - 1];
    expect(body.prompt).toBe(plan.prompt);
    expect(body.kb_picks).toEqual([
      { entry_id: "e1", reason: "本章冲突需要正面交锋" },
      { entry_id: "e2", reason: "贴合悬疑压迫感" },
    ]);
    const editor = page.locator(".editor");
    await expect(editor).toContainText("雨点砸在铁皮棚上", { timeout: 10000 });

    const pill = page.getByTestId("qc-banner");
    await expect(pill).toBeVisible({ timeout: 10000 });
    await expect(pill).toContainText("字数未达标");
    await pill.click();
    await expect(page.getByTestId("qc-word")).toContainText("字数未达标");
    await expect(page.getByTestId("qc-word")).toContainText("2500");
    await expect(page.getByTestId("qc-self")).toContainText("因果自然呈现");
    await expect(page.getByTestId("qc-self")).toContainText("1 处");
    await pill.click();
    await expect(page.getByTestId("qc-word")).toHaveCount(0);
  } finally {
    await restore();
  }
});

// ═══ 编辑器内核（c-prose-editor-tiptap）═══════════════════════════════════════
//   spec 场景「AI 生成可整体撤销」＋「采纳替换走范围事务」的回归护栏。

test("重新生成＝替换写：旧正文清空、一次撤销回空稿，落库同步（c-prose-regen-replace）", async ({ page, request }) => {
  test.setTimeout(120_000);
  const { restore, token } = await setupSession(page);
  try {
    await ensurePromptAccess(request, token);
    const pid = await createNovel(page, `撤销流式${Date.now() % 100000}`);
    await setupFirstChapter(page);
    const CHUNK = "雨点砸在铁皮棚上，他没有抬头。";
    // c-prose-gen-phases：阶段事件先行；延迟一拍 fulfill——首字前停留窗内等待呈现可断言
    await page.route("**/api/novels/*/chapters/*/write", async (route) => {
      await new Promise((r) => setTimeout(r, 600));
      await route.fulfill({
        status: 200,
        contentType: "text/event-stream",
        body:
          `data: ${JSON.stringify({ type: "phase", phase: "assemble" })}\n\n` +
          `data: ${JSON.stringify({ type: "phase", phase: "model" })}\n\n` +
          `data: ${JSON.stringify({ type: "chunk", text: CHUNK })}\n\n` +
          `data: ${JSON.stringify({ type: "done", full_text: CHUNK })}\n\n`,
      });
    });
    await page.getByRole("tab", { name: /^正文/ }).click();
    // 先手写一段（被替换的旧正文）
    await page.getByTestId("prose-edit").click();
    const editor = page.locator(".editor");
    await editor.click();
    await page.keyboard.type("原有的一段话。");
    await page.waitForTimeout(700); // 等正文入 store（门禁判定读实时字数）
    // 有正文章再生成：方案卡开始 → 重新生成确认 → 直接开流
    await startProsePlan(page, { has_existing_prose: true });
    // 首字前（c-prose-gen-phases）：无框行内等待呈现可见、呼吸框未出现、旧正文已清空
    await expect(page.getByTestId("gen-line")).toBeVisible({ timeout: 10000 });
    await expect(page.locator(".prose-body.awaiting")).toHaveCount(1);
    await expect(page.locator(".prose-body.generating")).toHaveCount(0);
    await expect(editor).not.toContainText("原有的一段话。");
    await expect(editor).toContainText(CHUNK, { timeout: 10000 });
    // 首字到达：等待呈现退场（「呼吸灯环已挂到编辑体」由单测断——e2e 的静态
    // fulfill 把 chunk 与 done 同批送达，流中间态在浏览器侧抓不稳）
    await expect(page.getByTestId("gen-line")).toHaveCount(0);
    // 替换语义：旧正文清空，终稿＝本次生成物（不再追加）
    await expect(editor).not.toContainText("原有的一段话。");
    // 一次撤销 → 回空稿（旧正文找回路径＝版本历史）
    await editor.click();
    await page.keyboard.press("ControlOrMeta+z");
    await expect(editor).not.toContainText(CHUNK, { timeout: 5000 });
    await expect(editor).not.toContainText("原有的一段话。");
    // 落库同步确认
    const H = { Authorization: `Bearer ${token}` };
    await expect
      .poll(
        async () =>
          (await (await request.get(`${ORIGIN}/api/novels/${pid}/chapters/vol-1-ch-1`, { headers: H })).json())?.prose ?? "",
        { timeout: 12000 },
      )
      .not.toContain(CHUNK);
  } finally {
    await restore();
  }
});

test("替换写被截断＝自动失败收尾（半截保留），旧正文经版本历史恢复（c-prose-regen-replace / c-prose-gen-phases）", async ({
  page,
  request,
}) => {
  test.setTimeout(120_000);
  const { restore, token } = await setupSession(page);
  try {
    await ensurePromptAccess(request, token);
    const pid = await createNovel(page, `中断找回${Date.now() % 100000}`);
    await setupFirstChapter(page);
    const editor = page.locator(".editor");
    const H = { Authorization: `Bearer ${token}` };

    // 旧正文：手写一段并等真落盘（版本快照的前提）
    await page.getByRole("tab", { name: /^正文/ }).click();
    await page.getByTestId("prose-edit").click();
    await editor.click();
    await page.keyboard.type("旧正文独占标记找回甲，这一段是被清空前的旧稿。");
    await expect
      .poll(
        async () =>
          (await (await request.get(`${ORIGIN}/api/novels/${pid}/chapters/vol-1-ch-1`, { headers: H })).json())?.prose ?? "",
        { timeout: 12000 },
      )
      .toContain("找回甲");
    await page.waitForTimeout(300); // 版本快照随保存落库

    // 生成流：两个 chunk 后流被切断（无 done）→ 前端流式标记停留 → 走「停止」按钮
    await page.route("**/api/novels/*/chapters/*/write", (route) =>
      route.fulfill({
        status: 200,
        contentType: "text/event-stream",
        body:
          `data: ${JSON.stringify({ type: "chunk", text: "新稿第一段。" })}\n\n` +
          `data: ${JSON.stringify({ type: "chunk", text: "新稿第二段半截。" })}\n\n`,
      }),
    );
    await startProsePlan(page, { has_existing_prose: true });

    // 半截已写入、旧正文已清空；流被切断（无 done/error）＝新口径按失败收尾，不再永挂生成态
    await expect(editor).toContainText("新稿第二段半截。", { timeout: 10000 });
    await expect(editor).not.toContainText("找回甲");
    await expect(page.getByText(/未收到完成信号/)).toBeVisible({ timeout: 10000 });
    await expect(page.getByTestId("ai-streaming-badge")).toHaveCount(0, { timeout: 10000 });

    // 半截即为该章正文并走自动保存（与「停止」语义一致）
    await expect
      .poll(
        async () =>
          (await (await request.get(`${ORIGIN}/api/novels/${pid}/chapters/vol-1-ch-1`, { headers: H })).json())?.prose ?? "",
        { timeout: 12000 },
      )
      .toContain("新稿第二段半截");

    // 找回：版本历史恢复旧正文
    await page.getByRole("button", { name: "版本历史" }).click();
    const dlg = page.getByRole("dialog");
    await expect(dlg.locator(".ver-row").nth(1)).toBeVisible({ timeout: 10000 });
    await dlg.locator(".ver-row").nth(1).getByRole("button", { name: "恢复" }).click();
    await expect(page.getByText("已恢复至该版本")).toBeVisible({ timeout: 10000 });
    await expect(editor).toContainText("找回甲", { timeout: 10000 });
    await expect(editor).not.toContainText("新稿第二段半截");
  } finally {
    await restore();
  }
});

test("编辑工具箱：开章不入历史（⌘Z 不清空正文）＋撤销/重做按钮生效", async ({
  page,
  request,
}) => {
  test.setTimeout(120_000);
  const { restore, token } = await setupSession(page);
  try {
    await ensurePromptAccess(request, token);
    const pid = await createNovel(page, `撤销钮${Date.now() % 100000}`);
    await setupFirstChapter(page);
    // 铺一段既有正文（模拟已写好的章）——载入 SHALL NOT 进撤销史，
    // 故开章后按 ⌘Z/点撤销不得改动正文（旧 setContent 入史会把内容写空并自动保存）
    const ORIG = "原有的正文，载入不应进撤销史。";
    const put = await request.put(`${ORIGIN}/api/novels/${pid}/chapters/vol-1-ch-1/prose`, {
      data: { prose: ORIG },
      headers: { Authorization: `Bearer ${token}` },
    });
    expect(put.ok()).toBeTruthy();
    await page.reload();
    await page.getByRole("tab", { name: /^正文/ }).click();
    await page.getByTestId("prose-edit").click();
    const editor = page.locator(".editor");
    await expect(editor).toContainText("原有的正文", { timeout: 10000 });
    // 载入后无历史步 → 撤销/重做皆置灰
    await expect(page.getByTestId("prose-undo")).toBeDisabled();
    await expect(page.getByTestId("prose-redo")).toBeDisabled();
    // 快捷键 ⌘Z 也不得改动正文（同一保护）
    await editor.click();
    await page.keyboard.press("ControlOrMeta+z");
    await page.waitForTimeout(600);
    await expect(editor).toContainText("原有的正文");
    // 输入一段 → 撤销可用；撤销 → 回退到输入前（原有正文仍在）；重做 → 恢复
    await page.keyboard.type("工具栏撤销验证的一段话。");
    await page.waitForTimeout(700); // 拉开历史分组窗口
    await expect(page.getByTestId("prose-undo")).toBeEnabled();
    await page.getByTestId("prose-undo").click();
    await expect(editor).not.toContainText("工具栏撤销验证的一段话。", { timeout: 5000 });
    await expect(editor).toContainText("原有的正文");
    await expect(page.getByTestId("prose-redo")).toBeEnabled();
    await page.getByTestId("prose-redo").click();
    await expect(editor).toContainText("工具栏撤销验证的一段话。", { timeout: 5000 });
  } finally {
    await restore();
  }
});


