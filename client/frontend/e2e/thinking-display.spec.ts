// c-thinking-display 全链 e2e（任务 3.5）：标准 compose 隔离栈＋**in-spec 假
// Anthropic 上游**（node http，SDK 可解析的 Messages SSE：thinking_delta→
// text_delta）驱动真实生成链路（方案卡「开始生成」→ /write），断言三态：
//   ① 思考面板让位占位行 ② 首字转收起条＋回看抽屉 ③ 完成账目行＋正文零思考
// 旧专用拓扑（vite 5174→uvicorn 8399→fake 8398，config 外部预种）退役：现随标准
// compose 栈跑——fake 监听 E2E_FAKE_PORT（默认 8398），模型 base_url 走
// host.docker.internal（后端容器→宿主，reconcile 桩同款）；会话 token 由本 spec
// 直接落 config.json（backend 挂载 worktree `.docker-data/client`）。config 带
// `thinking_enabled: true`（c-thinking-config 两字段）→ 客户端对 anthropic 开思考
// → 思考块归一化成 SSE `thinking` 事件 → 前端思考面板。
import fs from "fs";
import http from "http";
import path from "path";
import { test, expect, type Page } from "@playwright/test";
import { mockProsePlan } from "./helpers";
import { entitlementFor } from "./tier-features";

const ORIGIN = process.env.E2E_BASE_URL || "http://localhost:5174";
const TOKEN = "e2e-think-token";
const THINK_TEXT = "这一章的落点：沈砚第一次起意探禁阁";
const PROSE_HEAD = "夜雨落在抄书坊的青瓦上";
const FAKE_PORT = Number(process.env.E2E_FAKE_PORT || 8398);
// 后端容器→宿主 fake；宿主 uvicorn 直跑拓扑可用 E2E_FAKE_BASE=http://127.0.0.1:8398 覆写
const FAKE_BASE = process.env.E2E_FAKE_BASE || `http://host.docker.internal:${FAKE_PORT}`;
const CONFIG_PATH =
  process.env.E2E_CLIENT_CONFIG_PATH ||
  path.join(
    process.env.E2E_CLIENT_DATA || path.join(process.cwd(), "..", "..", ".docker-data", "client"),
    "config.json",
  );

const PROSE_BODY =
  PROSE_HEAD +
  "，更漏一声一声，把夜削得很薄。沈砚把残页贴着心口藏好，吹灯，装睡；窗外的巡夜" +
  "灯笼停在坊门外，半晌才挪走。他数着自己的心跳，第一次把「禁阁」两个字，和那半页" +
  "来历不明的纸，串成了同一个念头。";

async function api(page: Page, m: string, p: string, b?: unknown) {
  const r = await page.request.fetch(`${ORIGIN}${p}`, {
    method: m,
    headers: { Authorization: `Bearer ${TOKEN}`, "Content-Type": "application/json" },
    data: b === undefined ? undefined : JSON.stringify(b),
  });
  expect(r.status(), `${m} ${p} → ${await r.text()}`).toBeLessThan(300);
  return r.json();
}

function sse(event: string, data: unknown) {
  return `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`;
}

/** 假 Anthropic Messages 上游：POST /v1/messages → SDK 可解析的「思考→正文」SSE。
 *  stream:false（保存门探测）回最小 JSON 消息——c-api-config-save-gate 按
 *  Content-Type 判定 API 数据，恒 SSE 会被判 endpoint_mismatch 拒存。 */
function startFakeAnthropic(): Promise<http.Server> {
  return new Promise((resolve) => {
    const server = http.createServer((req, res) => {
      if (req.method === "POST" && req.url?.includes("/v1/messages")) {
        let raw = "";
        req.on("data", (c: Buffer) => (raw += c));
        req.on("end", () => {
          let stream = true;
          try {
            stream = !!JSON.parse(raw || "{}").stream;
          } catch {
            /* 非 JSON 体按流式处理 */
          }
          if (!stream) {
            res.writeHead(200, { "Content-Type": "application/json" });
            res.end(
              JSON.stringify({
                id: "msg_e2e_probe",
                type: "message",
                role: "assistant",
                model: "MiniMax-M3.1-Flash",
                content: [{ type: "text", text: "ok" }],
                stop_reason: "end_turn",
                usage: { input_tokens: 8, output_tokens: 2 },
              }),
            );
            return;
          }
          streamSse(res);
        });
        return;
      }
      res.statusCode = 404;
      res.end("{}");
    });
    // 不绑 127.0.0.1：host.docker.internal 的转发在绑全接口时才稳（reconcile 桩同款）
    server.listen(FAKE_PORT, () => resolve(server));
  });
}

function streamSse(res: http.ServerResponse) {
  res.writeHead(200, { "Content-Type": "text/event-stream", "Cache-Control": "no-cache" });
  res.write(
    sse("message_start", {
      type: "message_start",
      message: {
        id: "msg_e2e_think",
        type: "message",
        role: "assistant",
        model: "MiniMax-M3.1-Flash",
        content: [],
        stop_reason: null,
        usage: { input_tokens: 64, output_tokens: 0 },
      },
    }),
  );
  // 思考块先行，停 2.5s 再放正文——对齐真模型思考节奏，给「面板在场」断言留窗口
  // （假流全即时会 132ms 放完：面板一闪而过，断言必竞态失败）
  res.write(sse("content_block_start", { type: "content_block_start", index: 0, content_block: { type: "thinking", thinking: "" } }));
  res.write(sse("content_block_delta", { type: "content_block_delta", index: 0, delta: { type: "thinking_delta", thinking: THINK_TEXT } }));
  res.write(sse("content_block_stop", { type: "content_block_stop", index: 0 }));
  setTimeout(() => {
    res.write(sse("content_block_start", { type: "content_block_start", index: 1, content_block: { type: "text", text: "" } }));
    res.write(sse("content_block_delta", { type: "content_block_delta", index: 1, delta: { type: "text_delta", text: PROSE_BODY } }));
    res.write(sse("content_block_stop", { type: "content_block_stop", index: 1 }));
    res.write(
      sse("message_delta", {
        type: "message_delta",
        delta: { stop_reason: "end_turn", stop_sequence: null },
        usage: { output_tokens: 220 },
      }),
    );
    res.write(sse("message_stop", { type: "message_stop" }));
    res.end();
  }, 2_500);
}

/** 会话落盘：backend 挂载 worktree `.docker-data/client`，token 同值即身份。
 *  entitlement 快照必须带上（tier-features 6.2）——缺快照＝featureEnabled 全 false，
 *  chip 点击静默走升级闸（发送被吞，方案卡永不出）。稳定写循环顶住后端内存回写。 */
function seedConfigToken() {
  const cfg = {
    token: TOKEN,
    username: "e2e-thinker",
    tier: "max",
    entitlement: entitlementFor("max"),
    last_login_at: new Date().toISOString(),
    pc_hash: "e2ethink0000000000000000000000",
  };
  fs.mkdirSync(path.dirname(CONFIG_PATH), { recursive: true });
  const existed = fs.existsSync(CONFIG_PATH);
  const original = existed ? fs.readFileSync(CONFIG_PATH, "utf-8") : null;
  const mine = JSON.stringify(cfg, null, 2);
  const writeMine = () => fs.writeFileSync(CONFIG_PATH, mine);
  writeMine();
  const wait = (ms: number) => new Promise((r) => setTimeout(r, ms));
  return (async () => {
    for (let stable = 0, tries = 0; stable < 2 && tries < 10; tries++) {
      await wait(300);
      if (fs.readFileSync(CONFIG_PATH, "utf-8") === mine) stable += 1;
      else {
        writeMine();
        stable = 0;
      }
    }
  })();
}

/** 还原种子前的 config（原文件原样回写；原本不存在则删——姊妹 spec 同款口径） */
function restoreConfigToken() {
  if (originalConfig !== null) fs.writeFileSync(CONFIG_PATH, originalConfig);
  else fs.rmSync(CONFIG_PATH, { force: true });
}

let originalConfig: string | null = null;
let fakeServer: http.Server | null = null;

test.beforeAll(async () => {
  originalConfig = fs.existsSync(CONFIG_PATH)
    ? fs.readFileSync(CONFIG_PATH, "utf-8")
    : null;
  await seedConfigToken();
  fakeServer = await startFakeAnthropic();
});

test.afterAll(async () => {
  await new Promise<void>((r) => (fakeServer ? fakeServer.close(() => r()) : r()));
  restoreConfigToken();
});

test("思考呈现全链：面板让位→收起条回看→正文零思考", async ({ page }) => {
  test.setTimeout(180_000);
  await page.addInitScript((t) => localStorage.setItem("auth_token", t), TOKEN);
  await page.route("**/api/auth/check-auth", (r) => r.fulfill({ json: { code: 0, data: {} } }));

  // 种子：配置（anthropic 格式＋开思考）→书→章→绑定模型（全 API，同前端同链路）
  const cfg = await api(page, "POST", "/api/v1/api-configs", {
    name: `e2e-mm-${Date.now() % 100000}`,
    vendor_id: "openai-compat",
    vendor_display_name: "OpenAI 兼容",
    api_format: "anthropic",
    api_key: "sk-fake-minimax",
    base_url: FAKE_BASE,
    models: ["MiniMax-M3.1-Flash"],
    thinking_enabled: true,
  });
  const cfgId = cfg.id as string;

  await page.goto(`${ORIGIN}/#/novels`);
  await page.getByRole("button", { name: "新建作品" }).first().click();
  await page.locator("input#bkTitle").fill("思考呈现e2e");
  await page.getByRole("button", { name: "创建，去定题材" }).click();
  await page.waitForURL(/#\/novel\/[0-9a-fA-F-]+/);
  const pid = page.url().match(/#\/novel\/([0-9a-fA-F-]+)/)![1];
  await page.locator(".mtab", { hasText: "写作" }).click();
  await page.locator('[data-od-id="tree-create"] [data-od-id="add-chapter"]').click();
  const chRow = page.locator(".col-tree .ch", { hasText: "第一章" });
  await chRow.waitFor({ timeout: 20000 });
  await chRow.click();
  await page.getByRole("tab", { name: /^正文/ }).click();

  await api(page, "PUT", `/api/v1/novels/${pid}/ai-model`, {
    api_config_id: cfgId,
    model: "MiniMax-M3.1-Flash",
  });

  await mockProsePlan(page);
  // 真实入口：对话框方案卡「开始生成」。dock 会话历史装载窗口内点 chip 可能吞发送
  // （首条 session GET 未落地）——toPass 重试：卡不出就再点一次，装载完毕必中
  await expect(async () => {
    await page.getByTestId("aui2-chip-ai_write").click();
    await expect(page.getByTestId("prose-plan-body")).toBeVisible({ timeout: 4000 });
  }).toPass({ timeout: 30_000 });
  await page.getByTestId("prose-plan-start").click();
  const regen = page.getByTestId("regen-confirm");
  try {
    await regen.waitFor({ state: "visible", timeout: 1500 });
    await regen.click();
  } catch {
    /* 空章无确认门禁 */
  }

  // ① 面板让位：思考面板在场、占位行退场、模型名与思考内容呈现
  const panel = page.getByTestId("think-panel");
  await expect(panel).toBeVisible({ timeout: 30000 });
  await expect(page.getByTestId("gen-line")).toHaveCount(0);
  await expect(panel).toContainText("思考过程");
  await expect(panel).toContainText("MiniMax-M3.1-Flash");
  await expect(panel).toContainText(THINK_TEXT.slice(0, 3));

  // ② 首字到达：面板收起为收起条，抽屉可展开回看全量思考
  const bar = page.getByTestId("think-bar");
  await expect(bar).toBeVisible({ timeout: 60000 });
  await expect(page.getByTestId("think-panel")).toHaveCount(0);
  await bar.click();
  const drawer = page.getByTestId("think-drawer");
  await expect(drawer).toContainText(THINK_TEXT);

  // ③ 完成：账目行补齐；编辑器正文零思考混入
  await expect(bar).toContainText("本章生成完毕", { timeout: 60000 });
  await expect(drawer).toContainText(/正文 \d+ 字/);
  const prose = await page.locator(".editor").textContent();
  expect(prose).toContain(PROSE_HEAD);
  expect(prose).not.toContain(THINK_TEXT);
  // 字数不含思考（编辑器字数＝正文本身）
  const status = await page.locator(".editor-status").textContent();
  expect(status).not.toContain(String(THINK_TEXT.length));
});
