/**
 * 评审取证用浏览器截图（仅测试）：c-agent-runtime-sqlite 4.3 /
 * c-agent-kb-memory 4.1 的「迁移 / 删除 / 备份 / 记忆 / 画像 / 账号清理」界面。
 *
 * 隔离前提（不碰共享栈/真实数据）：
 *   E2E_BASE_URL   = 隔离 v2 vite（如 http://127.0.0.1:15174）
 *   E2E_S_API      = 隔离 S端（如 http://127.0.0.1:19001/api/web）
 *   E2E_CLIENT_DATA= 隔离 client 数据目录（含 config.json）
 * 栈不可用时整文件跳过。截图另存 docs/arc/captures/agent-harness-v2/。
 *
 * 说明：恢复备份预览 / 助手迁移记录 / 账号清理 / 记忆·画像·书级知识面板的
 * 数据用 page.route 固定为夹具（不改库，状态可重复），书页壳层与书架用隔离
 * 栈里的真实新账号 + 新建书（在 afterAll 清理，并恢复 config.json）。
 */
import { test, expect, type Page, type Route } from "@playwright/test";
import { randomUUID } from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import {
  cleanupSessionNovels,
  stubUpdateNotice,
  writeConfigAtomic,
} from "./helpers";
import { entitlementFor } from "./tier-features";

const ORIGIN = process.env.E2E_BASE_URL || "";
const S_API = process.env.E2E_S_API || "http://127.0.0.1:19001/api/web";
const CLIENT_DATA = process.env.E2E_CLIENT_DATA || "";
const CONFIG_PATH = CLIENT_DATA ? path.join(CLIENT_DATA, "config.json") : "";
const PASSWORD = "TestPass789!";
const CAPTURE_DIR = path.resolve(
  process.cwd(),
  "../../docs/arc/captures/agent-harness-v2",
);

const authHeaders = (token: string) => ({
  Authorization: `Bearer ${token}`,
  "Content-Type": "application/json",
});

let token = "";
let username = "";
let bookId = "";
let bookName = "";
let originalConfig = "";
let created = false;

async function registerAndLogin(): Promise<string> {
  username = `e2e_vdh_${Date.now()}_${randomUUID().slice(0, 6)}`;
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
  if (lb.code !== 0 || !lb.data?.token) {
    throw new Error(`S端 login 失败: ${JSON.stringify(lb)}`);
  }
  return lb.data.token;
}

async function waitForToken(tries = 30) {
  for (let i = 0; i < tries; i += 1) {
    const r = await fetch(`${ORIGIN}/api/novels`, {
      headers: authHeaders(token),
    }).catch(() => null);
    if (r?.ok) return;
    await new Promise((resolve) => setTimeout(resolve, 200));
  }
  throw new Error("隔离 client-backend 未读到新写入的 token");
}

async function capture(page: Page, testInfo: { attach: (n: string, o: object) => Promise<void> }, name: string) {
  fs.mkdirSync(CAPTURE_DIR, { recursive: true });
  const buffer = await page.screenshot({ fullPage: false });
  fs.writeFileSync(path.join(CAPTURE_DIR, `${name}.png`), buffer);
  await testInfo.attach(name, { body: buffer, contentType: "image/png" });
}

/** 打开页面前打上隔离栈的新账号 token；check-auth 固定为「有效」，避免
 *  陌生 pc_hash 把凭据清掉回登录页。 */
async function boot(page: Page) {
  await page.addInitScript((t) => localStorage.setItem("auth_token", t), token);
  await page.route("**/api/auth/check-auth", (route) =>
    route.fulfill({ json: { code: 0, data: {} } }),
  );
  await page.route("**/api/prompt-pack/probe", (route) =>
    route.fulfill({
      json: {
        installed_version: "2026.12.01-1",
        latest_version: "2026.12.01-1",
        update_available: false,
        source: "pack",
      },
    }),
  );
  await page.route("**/api/deconstruct/tasks", (route) =>
    route.fulfill({
      json: { tasks: [], heartbeat: { running: 0, queued: 0 }, badge: 0 },
    }),
  );
  await stubUpdateNotice(page, "none");
}

const EMPTY_CANDIDATES = {
  code: 0,
  data: { candidates: [], quarantined: [], current_version: "0.0" },
};

function legacyCandidate(filename: string, recommended = false) {
  return {
    filename,
    version: "0.2.0",
    kind: "legacy",
    legacy_generation: 2,
    size_bytes: 2048,
    mtime: 1768400000,
    book_count: 2,
    unreadable: false,
    recommended,
    stamp: "s",
    suppressed: false,
    manifest: {
      books: [
        { name: "旧版书一", words: 12000 },
        { name: "旧版书二", words: 8000 },
      ],
      books_total: 2,
      configs: [{ name: "旧配置" }],
      configs_total: 1,
      library_total: 2,
    },
  };
}

test.describe("写作助手 Harness v2 · UI 取证截图（隔离栈）", () => {
  test.skip(
    !ORIGIN || !CLIENT_DATA,
    "需要 E2E_BASE_URL / E2E_CLIENT_DATA 指向隔离 v2 栈",
  );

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

    bookName = `e2e-vdh-${Date.now()}`;
    const create = await fetch(`${ORIGIN}/api/novels`, {
      method: "POST",
      headers: authHeaders(token),
      body: JSON.stringify({ name: bookName, source: "manual" }),
    });
    if (!create.ok) {
      throw new Error(`建书失败: ${create.status} ${await create.text()}`);
    }
    const body = (await create.json()) as { id?: string; data?: { id?: string } };
    bookId = body.data?.id ?? body.id ?? "";
    if (!bookId) throw new Error(`建书响应没有 id: ${JSON.stringify(body)}`);
    created = true;
  });

  test.afterAll(async () => {
    if (created && token) {
      try {
        await cleanupSessionNovels(ORIGIN, token);
      } catch {
        /* 收尾失败不覆盖用例结论 */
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

  test("4.3 账号清理 failed → retry → done 固定文案", async ({
    page,
  }, testInfo) => {
    await boot(page);
    let phase: "failed" | "done" = "failed";
    await page.route("**/api/auth/account/**", async (route) => {
      const url = new URL(route.request().url()).pathname;
      if (url.endsWith("/auth/account/state")) {
        const doc = {
          user_id: "e2e-deleted-user",
          deleted: true,
          cleanup_status: phase,
          cleanup_attempts: 1,
          last_error: phase === "failed" ? "清理暂时失败" : null,
          signal_version: 1,
          needs_cleanup: phase !== "done",
          cleanup_done: phase === "done",
          updated_at: "2026-12-16T10:00:01",
        };
        return route.fulfill({
          json: {
            ok: true,
            account_state: doc,
            accounts: [doc],
            deleted: true,
            user_id: doc.user_id,
            cleanup_status: doc.cleanup_status,
            signal_version: doc.signal_version,
            cleanup_attempts: doc.cleanup_attempts,
          },
        });
      }
      if (url.endsWith("/auth/account/cleanup/retry")) {
        phase = "done";
        return route.fulfill({
          json: {
            ok: true,
            action: "cleanup_retry",
            performed: true,
            user_id: "e2e-deleted-user",
            deleted: true,
            cleanup_status: "done",
            cleanup_attempts: 2,
            signal_version: 1,
            deleted_counts: {},
          },
        });
      }
      if (url.endsWith("/auth/account/cleanup/ack")) {
        return route.fulfill({
          json: {
            ok: true,
            user_id: "e2e-deleted-user",
            ack: {
              user_id: "e2e-deleted-user",
              deleted: true,
              cleanup_status: "done",
              signal_version: 1,
            },
          },
        });
      }
      return route.fulfill({ status: 404, json: { detail: "unexpected" } });
    });

    await page.goto(`${ORIGIN}/#/novels`, { waitUntil: "domcontentloaded" });
    const failed = page.getByTestId("account-cleanup-failed");
    await expect(failed).toBeVisible({ timeout: 10000 });
    expect(await failed.innerText()).toBe(
      "清理还没有完成，助手数据可能仍有残留。请重试清理。",
    );
    // 等启动画面（index.html 内联 #boot-splash）淡出后再截图，避免遮住清理页
    await expect(page.locator("#boot-splash")).toHaveCount(0, { timeout: 10000 });
    await page.waitForTimeout(300);
    await capture(page, testInfo, "4.3-account-cleanup-failed");

    await page.getByTestId("account-cleanup-retry").click();
    await expect(page.getByTestId("account-cleanup-done")).toBeVisible({
      timeout: 10000,
    });
    await capture(page, testInfo, "4.3-account-cleanup-done");
  });

  test("4.3 删书确认：助手对话/书级记忆/决策清单文案", async ({
    page,
  }, testInfo) => {
    await boot(page);
    await page.route("**/api/backup/db-migration/candidates", (route) =>
      route.fulfill({ json: EMPTY_CANDIDATES }),
    );
    await page.goto(`${ORIGIN}/#/novels`, { waitUntil: "domcontentloaded" });
    const card = page.locator(`[data-od-id="book-card-${bookId}"]`);
    await expect(card).toBeVisible({ timeout: 20000 });
    await card.locator('button[aria-label="更多操作"]').click();
    await page.locator(".card-menu button", { hasText: "删除" }).click();
    const desc = page.getByText(/此操作不可撤销/);
    await expect(desc).toBeVisible({ timeout: 10000 });
    expect(await desc.innerText()).toContain(
      "该书的助手对话、书级记忆与决策也会一并删除，无法恢复。",
    );
    await capture(page, testInfo, "4.3-book-delete-confirm");
  });

  test("4.3 恢复备份预览：含助手记录 + 覆盖画像勾选 / 旧备份缺段两文案", async ({
    page,
  }, testInfo) => {
    await boot(page);
    await page.route("**/api/backup/db-migration/candidates", (route) =>
      route.fulfill({ json: EMPTY_CANDIDATES }),
    );
    let variant: "with-assistant" | "old-missing" = "with-assistant";
    await page.route("**/api/backup/import/parse", (route: Route) => {
      if (variant === "with-assistant") {
        return route.fulfill({
          json: {
            code: 0,
            data: {
              books: [{ name: "备份书", path: "b1", source_zip: "a.zip" }],
              config: null,
              warnings: [],
              schema_version: 10,
              assistant: {
                assistant_present: true,
                local_assistant_present: false,
                writer_profile_option_available: true,
                writer_profile_option_label: "用备份画像覆盖本机画像",
              },
            },
          },
        });
      }
      return route.fulfill({
        json: {
          code: 0,
          data: {
            books: [{ name: "旧备份书", path: "b2", source_zip: "b.zip" }],
            config: null,
            warnings: [],
            schema_version: 1,
            assistant: {
              assistant_present: false,
              local_assistant_present: true,
            },
          },
        },
      });
    });

    async function openRestorePreview() {
      await page.goto(`${ORIGIN}/#/novels`, { waitUntil: "domcontentloaded" });
      await page.keyboard.press("Escape");
      await page.locator('[data-od-id="acct-trigger"]').click();
      await page.locator('[data-od-id="acct-menu-restore"]').click();
      await page.locator('input[placeholder="或输入文件完整路径（浏览器模式）"]').fill(
        "C:\\backup\\demo.zip",
      );
      await page.getByRole("button", { name: "填入作品包" }).click();
      await page.getByRole("button", { name: "下一步" }).click();
      await expect(page.getByTestId("restore-assistant-preview")).toBeVisible({
        timeout: 10000,
      });
    }

    await openRestorePreview();
    await page.waitForTimeout(500);
    expect(await page.getByTestId("restore-assistant-message").innerText()).toBe(
      "此备份包含助手记录，将补充到本机；不会删除本机现有助手记录。",
    );
    await expect(page.getByTestId("restore-overwrite-profile")).toBeVisible();
    await capture(page, testInfo, "4.3-restore-preview-has-assistant");

    // 同一弹窗回「上一步」→「下一步」切到「旧备份不含助手段 + 本机已有助手记录」
    // 的文案（关闭重开不会重置 step，弹窗保留在预览步）。
    variant = "old-missing";
    await page.getByRole("button", { name: "上一步" }).click();
    await page.getByRole("button", { name: "下一步" }).click();
    await expect(page.getByTestId("restore-assistant-message")).toHaveText(
      "此备份不含助手记录；本机现有助手对话、决策、记忆与画像未改动。",
    );
    await page.waitForTimeout(500);
    await capture(page, testInfo, "4.3-restore-preview-old-backup-missing");
  });

  test("4.3 助手数据迁移：部分失败计数/未完成项/重试出口 + 无旧版回滚说明", async ({
    page,
  }, testInfo) => {
    await boot(page);
    await page.route("**/api/backup/db-migration/candidates", (route) =>
      route.fulfill({
        json: {
          code: 0,
          data: {
            candidates: [
              legacyCandidate("novel-v0.20.db", true),
              legacyCandidate("novel-v0.19.db"),
            ],
            quarantined: [],
            current_version: "0.2.0",
          },
        },
      }),
    );
    await page.route("**/api/backup/db-migration/status", (route) =>
      route.fulfill({ json: { code: 0, data: null } }),
    );
    const record = {
      id: "mig-1",
      attempt_seq: 1,
      started_at: "2026-12-16T09:00:00",
      finished_at: "2026-12-16T09:00:02",
      status: "partial_failed",
      conversation_count: 2,
      memory_count: 5,
      decision_count: 1,
      profile_count: 1,
      unfinished_count: 1,
      pending_count: 0,
      unfinished: [
        {
          kind: "conversation",
          source_id: "conv-9",
          reason: "旧会话文件缺少消息体",
          category: "unfinished",
        },
      ],
      error_message: "旧会话文件缺少消息体",
      retry_of_record_id: null,
      legacy_version: "0.2.0",
      target_version: "1.0",
      source_retained: true,
      retryable: true,
    };
    await page.route("**/api/backup/db-migration/assistant", (route) =>
      route.fulfill({
        json: {
          code: 0,
          data: {
            state: "partial_failed",
            has_records: true,
            total: 1,
            latest: record,
            records: [record],
            has_legacy_data: true,
            retryable: true,
            unfinished_count: 1,
            unfinished: record.unfinished,
            error_message: "旧会话文件缺少消息体",
          },
        },
      }),
    );

    await page.goto(`${ORIGIN}/#/novels`, { waitUntil: "domcontentloaded" });
    // 有旧版候选时书架会自动弹「迁移上一版」向导（CarryDialog）；没有弹时才
    // 走账户菜单的「本机旧版本数据」入口。两条入口共用同一 AssistantMigrationPanel。
    await page.waitForTimeout(900);
    const autoDialog = page.getByText("迁移上一版的作品与模型配置", { exact: true });
    if (!(await autoDialog.isVisible().catch(() => false))) {
      await page.locator('[data-od-id="acct-trigger"]').click();
      await page.locator('[data-od-id="acct-menu-migrate"]').click();
    }
    await expect(page.getByTestId("assistant-migration-headline")).toContainText(
      "助手数据有 1 项未完成",
      { timeout: 10000 },
    );
    expect(await page.getByTestId("assistant-migration-boundary").innerText()).toContain(
      "旧版本无法查看或带回",
    );
    await expect(
      page.getByTestId("assistant-migration-unfinished-toggle"),
    ).toBeVisible();
    await page.getByTestId("assistant-migration-unfinished-toggle").click();
    await expect(
      page.getByTestId("assistant-migration-unfinished-item-0"),
    ).toBeVisible();
    await expect(page.getByTestId("assistant-migration-retry")).toBeVisible();
    await expect(
      page.getByTestId("assistant-migration-records"),
    ).toContainText("对话 2 · 书级记忆 5 · 书级决策 1 · 画像 1");

    // 先取弹窗顶部：三块候选（作品/模型配置/角色卡含头像）的既有计数。
    // 上面点击「查看未完成项 / 重试」等会把弹窗滚下去，先回到 .mcard 顶部。
    const modalCard = page.locator(".modal .mcard");
    await modalCard.evaluate((el) => {
      el.scrollTop = 0;
    });
    await page.waitForTimeout(300);
    await capture(page, testInfo, "4.3-carry-dialog-manifest-avatar");
    // 弹窗体滚到底，让「助手数据迁移」固定区入镜
    await modalCard.evaluate((el) => {
      el.scrollTop = el.scrollHeight;
    });
    await page.waitForTimeout(300);
    await capture(page, testInfo, "4.3-assistant-migration-partial-failed");
  });

  test("4.1 设定 › 写作记忆 + 书级知识同步（真实书页，面板数据夹具）", async ({
    page,
  }, testInfo) => {
    await boot(page);
    const memoryFixture = {
      novel_id: bookId,
      entry: { key: "settings.writing_memory", label: "设定 › 写作记忆", always_visible: true },
      main_entry: { key: "settings.writing_memory", label: "设定 › 写作记忆", always_visible: true },
      groups: [
        {
          key: "for_body",
          label: "用于正文",
          description: "已确认、当前有效且未清除/停用的写作规矩",
          kind: "writing_rule",
          count: 1,
          items: [
            {
              id: "w1",
              kind: "writing_rule",
              content: "正文只用短句，禁止心理独白。",
              effective: true,
              status: "active",
              status_label: "有效",
              cleared: false,
              disabled: false,
              cleared_at: null,
              disabled_at: null,
              created_at: "2026-12-01T00:00:00",
              updated_at: "2026-12-02T00:00:00",
              revision: "rev-w1",
              version: "ver-w1",
              updated_version: "2026-12-02T00:00:00",
              source: {
                kind: "user_message",
                message_id: "msg-w1",
                interaction_id: null,
                consent_kind: "explicit",
              },
              actions: ["disable", "delete"],
              locator: "settings.writing-memory:w1",
              anchor: "writing-memory-w1",
            },
          ],
        },
        {
          key: "for_chat",
          label: "只用于对话",
          description: "笔记与项目决定（不进正文）",
          count: 2,
          items: [],
          subgroups: [
            {
              key: "notes",
              label: "笔记",
              kind: "note",
              count: 1,
              items: [
                {
                  id: "n1",
                  kind: "note",
                  content: "对话里的背景笔记，不进正文。",
                  effective: true,
                  status: "active",
                  status_label: "有效",
                  cleared: false,
                  disabled: false,
                  cleared_at: null,
                  disabled_at: null,
                  created_at: "2026-12-01T00:00:00",
                  updated_at: "2026-12-02T00:00:00",
                  revision: "rev-n1",
                  version: "ver-n1",
                  updated_version: "2026-12-02T00:00:00",
                  source: { kind: "user_message", message_id: "msg-n1" },
                  actions: ["disable", "delete"],
                  locator: "settings.writing-memory:n1",
                  anchor: "writing-memory-n1",
                },
              ],
            },
            {
              key: "decisions",
              label: "项目决定",
              kind: "decision",
              count: 1,
              items: [
                {
                  id: "d1",
                  kind: "decision",
                  content: "沿用第一人称。",
                  reason: "让叙事一致",
                  effective: true,
                  status: "active",
                  status_label: "有效",
                  cleared: false,
                  disabled: false,
                  cleared_at: null,
                  disabled_at: null,
                  created_at: "2026-12-01T00:00:00",
                  updated_at: "2026-12-02T00:00:00",
                  revision: "rev-d1",
                  version: "ver-d1",
                  updated_version: "2026-12-02T00:00:00",
                  source: { kind: "book_decisions", message_id: null, interaction_id: null },
                  actions: ["disable", "delete"],
                  locator: "settings.writing-memory:d1",
                  anchor: "writing-memory-d1",
                },
              ],
            },
          ],
        },
      ],
      inactive: {
        key: "inactive",
        label: "已停用/已清除（不再注入）",
        count: 1,
        items: [
          {
            id: "w0",
            kind: "writing_rule",
            content: "已停用的旧规矩。",
            effective: false,
            status: "disabled",
            status_label: "停用",
            cleared: false,
            disabled: true,
            cleared_at: null,
            disabled_at: "2026-12-03T00:00:00",
            created_at: "2026-12-01T00:00:00",
            updated_at: "2026-12-02T00:00:00",
            revision: "rev-w0",
            version: "ver-w0",
            updated_version: "2026-12-02T00:00:00",
            source: { kind: "user_message", message_id: "msg-w0" },
            actions: ["enable", "delete"],
            locator: "settings.writing-memory:w0",
            anchor: "writing-memory-w0",
          },
        ],
      },
      counts: { for_body: 1, notes: 1, decisions: 1, inactive: 1 },
      clear_groups: [
        { key: "clear_writing_rules", label: "清空用于正文的规矩", kind: "writing_rule", enabled: true },
        { key: "clear_notes", label: "清空对话笔记", kind: "note", enabled: true },
      ],
      profile_entry: { key: "control_center.writer_profile", label: "控制中心 › 作家画像" },
      profile: {
        status: "active",
        paused: false,
        cleared: false,
        cleared_at: null,
        has_content: true,
        pending_proposal_count: 1,
      },
    };
    // 可交互的写作记忆夹具：ACTION 请求会就地改夹具并返回，随后面板重拉 GET 读到新状态。
    const mf: any = memoryFixture;
    const forBodyGroup: any = mf.groups[0];
    const chatGroup: any = mf.groups[1];
    const notesSub: any = chatGroup.subgroups[0];
    const decisionsSub: any = chatGroup.subgroups[1];
    const inactiveGroup: any = mf.inactive;
    forBodyGroup.items = forBodyGroup.items as any[];
    inactiveGroup.items = inactiveGroup.items as any[];
    const recountMemory = () => {
      forBodyGroup.count = forBodyGroup.items.length;
      chatGroup.count = notesSub.items.length + decisionsSub.items.length;
      notesSub.count = notesSub.items.length;
      decisionsSub.count = decisionsSub.items.length;
      inactiveGroup.count = inactiveGroup.items.length;
      mf.counts = {
        for_body: forBodyGroup.items.length,
        notes: notesSub.items.length,
        decisions: decisionsSub.items.length,
        inactive: inactiveGroup.items.length,
      };
    };
    const findMemoryItem = (id: string) => {
      const lists: any[][] = [
        forBodyGroup.items,
        notesSub.items,
        decisionsSub.items,
        inactiveGroup.items,
      ];
      for (const list of lists) {
        const idx = list.findIndex((it: any) => it.id === id);
        if (idx >= 0) return { list, idx, item: list[idx] };
      }
      return null;
    };
    await page.route(/\/api\/novels\/[^/]+\/assistant\/memory(?:\/.*)?(?:\?.*)?$/, async (route) => {
      const req = route.request();
      const method = req.method();
      const tail = new URL(req.url()).pathname.split("/assistant/memory")[1] ?? "";
      if (method === "GET") return route.fulfill({ json: memoryFixture });
      if (method === "POST" && tail.endsWith("/disable")) {
        const id = decodeURIComponent(tail.split("/")[1] ?? "");
        const found = findMemoryItem(id);
        if (found) {
          const [item] = found.list.splice(found.idx, 1);
          Object.assign(item, {
            status: "disabled",
            status_label: "停用",
            effective: false,
            disabled: true,
            cleared: false,
            disabled_at: "2026-12-16T00:00:00",
            actions: ["enable", "delete"],
          });
          inactiveGroup.items.push(item);
          recountMemory();
        }
        return route.fulfill({ json: { ok: true, id, disabled: true } });
      }
      if (method === "POST" && tail.endsWith("/enable")) {
        const id = decodeURIComponent(tail.split("/")[1] ?? "");
        const found = findMemoryItem(id);
        if (found) {
          const [item] = found.list.splice(found.idx, 1);
          Object.assign(item, {
            status: "active",
            status_label: "有效",
            effective: true,
            disabled: false,
            cleared: false,
            disabled_at: null,
            actions: ["disable", "delete"],
          });
          (item.kind === "writing_rule" ? forBodyGroup.items : notesSub.items).push(item);
          recountMemory();
        }
        return route.fulfill({ json: { ok: true, id, disabled: false } });
      }
      if (method === "DELETE" && tail.length > 1) {
        const id = decodeURIComponent(tail.split("/")[1] ?? "");
        const found = findMemoryItem(id);
        if (found) {
          found.list.splice(found.idx, 1);
          recountMemory();
        }
        return route.fulfill({ json: { ok: true, id, deleted: true } });
      }
      if (method === "POST" && tail === "/clear") {
        const group = String(JSON.parse(req.postData() ?? "{}").group ?? "");
        const target = group === "clear_notes" ? notesSub : forBodyGroup;
        for (;;) {
          const item = target.items.shift();
          if (!item) break;
          Object.assign(item, {
            status: "cleared",
            status_label: "已清除",
            effective: false,
            disabled: false,
            cleared: true,
            disabled_at: null,
            cleared_at: "2026-12-16T00:00:00",
            actions: ["delete"],
          });
          inactiveGroup.items.push(item);
        }
        recountMemory();
        return route.fulfill({ json: { ok: true, group } });
      }
      return route.fulfill({ status: 404, json: { detail: "unexpected memory mock path" } });
    });
    const syncPreview = {
      novel_id: bookId,
      include_baseline: false,
      groups: [
        {
          key: "added",
          label: "新增",
          count: 1,
          items: [
            {
              id: "a1",
              group: "added",
              group_label: "新增",
              copy_id: "",
              source_key: "src-a1",
              source_layer: "account",
              title: "新条目：视角一致",
              source_version: 3,
              baseline_version: 0,
              local_modified: false,
              source_state: "available",
              before: null,
              after: { title: "新条目：视角一致", instruction: "不要随意切换视角。" },
              local: null,
              actions: ["add"],
              default_selected: false,
            },
          ],
        },
        {
          key: "updated",
          label: "有更新",
          count: 1,
          items: [
            {
              id: "u1",
              group: "updated",
              group_label: "有更新",
              copy_id: "copy-u1",
              source_key: "src-u1",
              source_layer: "account",
              title: "条目：节奏",
              source_version: 3,
              baseline_version: 1,
              local_modified: false,
              source_state: "available",
              before: { title: "条目：节奏", instruction: "旧值" },
              after: { title: "条目：节奏", instruction: "新值：每章一个转折。" },
              local: null,
              actions: ["update"],
              default_selected: false,
            },
          ],
        },
        {
          key: "hidden",
          label: "隐藏",
          count: 1,
          items: [
            {
              id: "h1",
              group: "hidden",
              group_label: "隐藏",
              copy_id: "copy-h1",
              source_key: "src-h1",
              source_layer: "baseline",
              title: "官方条目：不可见",
              source_version: 2,
              baseline_version: 1,
              local_modified: false,
              source_state: "source_hidden",
              before: { title: "官方条目：不可见", instruction: "旧值" },
              after: null,
              local: { title: "官方条目：不可见", instruction: "本地副本仍可用" },
              actions: ["hide"],
              default_selected: false,
            },
          ],
        },
        {
          key: "conflict",
          label: "本地已修改 · 需选择",
          count: 1,
          items: [
            {
              id: "c1",
              group: "conflict",
              group_label: "本地已修改 · 需选择",
              copy_id: "copy-c1",
              source_key: "src-c1",
              source_layer: "account",
              title: "条目：本地已改",
              source_version: 3,
              baseline_version: 1,
              local_modified: true,
              source_state: "available",
              before: { title: "条目：本地已改", instruction: "旧值" },
              after: { title: "条目：本地已改", instruction: "来源新值" },
              local: { title: "条目：本地已改", instruction: "本地已改值" },
              actions: ["keep_local", "adopt_source", "save_as_new"],
              default_selected: false,
            },
          ],
        },
        { key: "source_removed", label: "来源不再提供（保留本地副本）", count: 0, items: [] },
        { key: "restored", label: "恢复", count: 0, items: [] },
      ],
      pending_count: 4,
      has_changes: true,
      summary: "有 4 条来源变化待确认",
    };
    await page.route("**/api/kb/book-scope/sync-preview*", (route) =>
      route.fulfill({ json: { data: syncPreview } }),
    );
    // 书级同步「应用所选」回执：按真实 decisions 计数返回一条固定回执（不改库）。
    await page.route("**/api/kb/book-scope/sync-apply*", async (route) => {
      const body = JSON.parse(route.request().postData() ?? "{}") as {
        decisions?: Array<{ action?: string }>;
      };
      const decisions = body.decisions ?? [];
      const kept = decisions.filter((d) => d.action === "keep_local").length;
      const saved = decisions.filter((d) => d.action === "save_as_new").length;
      const synced = decisions.filter(
        (d) => d.action !== "keep_local" && d.action !== "save_as_new",
      ).length;
      return route.fulfill({
        json: {
          data: {
            novel_id: bookId,
            synced,
            kept_local: kept,
            saved_as_new: saved,
            skipped: 0,
            message: `已同步 ${synced} 条；保留本地 ${kept} 条；另存 ${saved} 条`,
            saved_as_new_names: saved ? ["条目：本地已改（另存）"] : [],
            results: [],
          },
        },
      });
    });

    await page.goto(`${ORIGIN}/#/novel/${bookId}`, { waitUntil: "domcontentloaded" });
    await page.keyboard.press("Escape");
    await page.locator(".mtab", { hasText: "设定" }).first().click();
    await expect(
      page.getByTestId("settings-nav-writing-memory"),
    ).toBeVisible({ timeout: 20000 });

    await page.getByTestId("settings-nav-writing-memory").click();
    await expect(page.getByTestId("writing-memory-panel")).toBeVisible({
      timeout: 10000,
    });
    await page.waitForTimeout(500);
    await capture(page, testInfo, "4.1-writing-memory-panel");

    // ── 写作记忆管理：停用 → 恢复 → 按组清空（内联确认 → 终态） ──
    await page.setViewportSize({ width: 1280, height: 1100 });
    await page.getByTestId("writing-memory-disable-w1").click();
    await expect(page.getByTestId("writing-memory-notice")).toHaveText(
      "已停用这条记忆；后续生成不再使用。",
      { timeout: 10000 },
    );
    await expect(page.getByTestId("writing-memory-item-status-w1")).toHaveText("当前：停用");
    await capture(page, testInfo, "real-kb-memory-disabled");

    await page.getByTestId("writing-memory-enable-w1").click();
    await expect(page.getByTestId("writing-memory-notice")).toHaveText(
      "已恢复这条记忆。",
      { timeout: 10000 },
    );
    await expect(page.getByTestId("writing-memory-item-status-w1")).toHaveText("当前：有效");
    await capture(page, testInfo, "real-kb-memory-restored");

    await page.getByTestId("writing-memory-clear-clear_writing_rules").click();
    await expect(page.getByTestId("writing-memory-confirm-clear-clear_writing_rules")).toBeVisible();
    await expect(
      page.getByTestId("writing-memory-confirm-clear-clear_writing_rules"),
    ).toContainText("只清空「用于正文」的写作规矩");
    await capture(page, testInfo, "real-kb-memory-clear-confirm");

    await page
      .getByTestId("writing-memory-confirm-clear-yes-clear_writing_rules")
      .click();
    await expect(page.getByTestId("writing-memory-notice")).toHaveText(
      "已清空用于正文的写作规矩。",
      { timeout: 10000 },
    );
    await expect(page.getByTestId("writing-memory-item-status-w1")).toHaveText("当前：已清除");
    await capture(page, testInfo, "real-kb-memory-cleared");
    await page.setViewportSize({ width: 1280, height: 720 });

    await page.getByTestId("settings-nav-book-scope").click();
    await expect(page.getByTestId("book-scope-sync-panel")).toBeVisible({
      timeout: 10000,
    });
    await expect(page.getByTestId("book-scope-sync-summary")).toHaveText(
      "有 4 条来源变化待确认",
    );
    await page.waitForTimeout(500);
    await capture(page, testInfo, "4.1-book-scope-sync-panel");

    // ── 书级知识：展开冲突组/隐藏组 → 逐条选择冲突处理 + 非冲突勾选 → 应用所选回执 ──
    await page.setViewportSize({ width: 1280, height: 1100 });
    await page.getByTestId("book-sync-group-conflict").click();
    await page.getByTestId("book-sync-group-hidden").click();
    await page.getByTestId("book-sync-group-updated").click();
    await expect(page.getByTestId("book-sync-group-body-conflict")).toBeVisible();
    await expect(page.getByTestId("book-sync-group-body-hidden")).toBeVisible();
    await page.getByTestId("book-sync-conflict-c1-keep_local").check();
    await page.getByTestId("book-sync-select-u1").check();
    await page.getByTestId("book-sync-select-h1").check();
    await expect(page.getByTestId("book-scope-selected-count")).toContainText("已选 3 条");
    await capture(page, testInfo, "real-kb-sync-conflict-select");
    await page.getByTestId("book-sync-group-body-conflict").scrollIntoViewIfNeeded();
    await page.waitForTimeout(250);
    await capture(page, testInfo, "real-kb-sync-conflict-choice");

    await page.getByTestId("book-scope-sync-apply").click();
    await expect(page.getByTestId("book-scope-sync-result")).toContainText(
      "已同步 2 条；保留本地 1 条；另存 0 条",
      { timeout: 10000 },
    );
    await page.getByTestId("book-scope-sync-result").scrollIntoViewIfNeeded();
    await page.waitForTimeout(400);
    await capture(page, testInfo, "real-kb-sync-apply-receipt");
    await page.setViewportSize({ width: 1280, height: 720 });
  });

  test("4.1 作家画像弹窗：状态/暂停/清空/pending 敏感提案", async ({
    page,
  }, testInfo) => {
    await boot(page);
    const management = {
      status: "active",
      has_content: true,
      paused: false,
      cleared: false,
      cleared_at: "2026-12-03T01:02:03",
      updated_at: "2026-12-03T01:02:03",
      sections: { naming: ["旧名"], freeform: "自由记录" },
      pending_proposals: [
        {
          id: "pp1",
          kind: "profile_proposal",
          status: "pending",
          revision: 2,
          original_text: "我喜欢克制一点的身份信息",
          final_text: "我喜欢克制一点的身份信息",
          source_message_id: "msg-9",
          source_run_id: "run-1",
          consent_kind: null,
          consent_message_id: null,
          created_at: "2026-12-03T01:00:00",
          decided_at: null,
          decided_by: null,
          superseded_by_id: null,
        },
      ],
      actions: {},
    };
    await page.route("**/api/novels/*/assistant/profile/management", (route) =>
      route.fulfill({ json: management }),
    );
    await page.route("**/api/novels/*/assistant/profile", (route) => {
      if (route.request().method() === "GET") {
        return route.fulfill({ json: { sections: management.sections, paused: false } });
      }
      return route.fulfill({ json: { ok: true } });
    });
    // 画像暂停/清空：就地改夹具并让随后重拉的 management 读到新状态（不改库）。
    await page.route("**/api/novels/*/assistant/profile/pause", (route) => {
      const body = JSON.parse(route.request().postData() ?? "{}") as { paused?: boolean };
      management.paused = Boolean(body.paused);
      if (!management.cleared) management.status = management.paused ? "paused" : "active";
      return route.fulfill({ json: { ok: true } });
    });
    await page.route("**/api/novels/*/assistant/profile/clear", (route) => {
      management.sections = {};
      management.cleared = true;
      management.has_content = false;
      management.paused = false;
      management.status = "cleared";
      management.cleared_at = "2026-12-16 18:00:00";
      return route.fulfill({ json: { ok: true } });
    });

    await page.goto(`${ORIGIN}/#/novel/${bookId}`, { waitUntil: "domcontentloaded" });
    await page.keyboard.press("Escape");
    await page.locator('[data-od-id="acct-trigger"]').click();
    await page.locator('[data-od-id="acct-menu-writer-profile"]').click();
    await expect(page.getByTestId("profile-status")).toBeVisible({
      timeout: 10000,
    });
    expect(await page.getByTestId("profile-status").innerText()).toBe("画像状态：有效");
    await page.waitForTimeout(400);
    await capture(page, testInfo, "4.1-writer-profile-modal");

    // 滚到弹窗体底：pending 敏感画像提案卡（确认并写入画像 / 不写入 / 修改 / 撤下）
    // 普通弹窗的滚动容器是 .mcard 自身（base.css: max-height + overflow-y:auto）。
    await page.locator(".modal .mcard").evaluate((el) => {
      el.scrollTop = el.scrollHeight;
    });
    await page.waitForTimeout(250);
    await capture(page, testInfo, "4.1-writer-profile-proposal");

    // ── 真实画像交互：暂停学习 → 恢复 → 一键清空（状态/水位/提示） ──
    await page.getByRole("button", { name: "暂停画像学习" }).click();
    await expect(page.getByTestId("profile-paused-state")).toHaveText("学习已暂停", {
      timeout: 10000,
    });
    await expect(page.getByTestId("profile-notice")).toHaveText(
      "画像学习已暂停（已有内容保留）。",
    );
    await page.locator(".modal .mcard").evaluate((el) => { el.scrollTop = 0; });
    await page.waitForTimeout(200);
    await capture(page, testInfo, "real-kb-profile-paused");

    await page.getByRole("button", { name: "恢复画像学习" }).click();
    await expect(page.getByTestId("profile-paused-state")).toHaveText("学习开启", {
      timeout: 10000,
    });
    await expect(page.getByTestId("profile-notice")).toHaveText("画像学习已恢复。");
    await page.locator(".modal .mcard").evaluate((el) => { el.scrollTop = 0; });
    await page.waitForTimeout(200);
    await capture(page, testInfo, "real-kb-profile-resumed");

    await page.getByRole("button", { name: "一键清空" }).click();
    await expect(page.getByTestId("profile-status")).toHaveText("画像状态：已清空", {
      timeout: 10000,
    });
    await expect(page.getByTestId("profile-cleared-at")).toContainText(
      "清除水位：2026-12-16 18:00:00",
    );
    await expect(page.getByTestId("profile-notice")).toHaveText("画像已清空。");
    await page.locator(".modal .mcard").evaluate((el) => { el.scrollTop = 0; });
    await page.waitForTimeout(200);
    await capture(page, testInfo, "real-kb-profile-cleared");
  });
});
