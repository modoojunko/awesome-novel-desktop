import fs from "fs";
import path from "path";

import { expect, type APIRequestContext, type Locator, type Page } from "@playwright/test";

// 隔离栈错峰端口：E2E_CLIENT_API_URL 覆盖（默认仍是主栈 8000）
export const BASE_URL = process.env.E2E_CLIENT_API_URL || "http://localhost:8000";

/** 解析 E2E 数据目录；相对路径按旧约定挂在工作树根，绝对路径原样使用。 */
export function e2eDataPath(...segments: string[]) {
  const root = (process.env.E2E_DATA_ROOT || ".docker-data").trim();
  return path.isAbsolute(root)
    ? path.join(root, ...segments)
    : path.resolve(process.cwd(), "..", "..", root, ...segments);
}

export function url(hashPath: string) {
  return `${BASE_URL}/#${hashPath}`;
}

/**
 * 页面收敛（e2e-speedup-infra）：网络空闲 + 有限动画播完，替代赌动画时长的固定 sleep。
 * infinite 动画（跑马灯等）不等待；networkidle 超时视为已收敛（长轮询页面照常往下走）。
 */
export async function pageSettled(page: Page, timeout = 8000) {
  await page.waitForLoadState("networkidle", { timeout }).catch(() => {});
  await page.evaluate(async () => {
    await Promise.all(
      document
        .getAnimations()
        .filter((a) => a.playState !== "infinite")
        .map((a) => a.finished.catch(() => {})),
    );
  });
}

/**
 * 后端直查轮询（e2e-speedup-infra）：等防抖 PATCH 真落库再断言，替代「赌 1.2s」。
 * until 返回真即返回查询结果；超时抛错（防抖丢失时快速红，而非静默假绿）。
 */
export async function pollBackend<T>(
  query: () => Promise<T>,
  until: (v: T) => boolean,
  timeout = 8000,
): Promise<T> {
  await expect.poll(async () => {
    try {
      return until(await query());
    } catch {
      return false; // 网络抖动继续轮询
    }
  }, { timeout }).toBe(true);
  return query();
}

/**
 * 稳定点击（e2e-speedup-infra 保险）：元素被重挂打断时自动重试，上限内点中为止。
 * 常规场景一次命中零额外等待；重挂风暴若复发，此处兜底而非 30s 超时假死
 * （风暴本身由书架请求预算守卫用例钉死）。
 */
export async function stableClick(loc: Locator, timeout = 10000) {
  await expect(async () => {
    await loc.click({ timeout: 2000 });
  }).toPass({ timeout });
}


/**
 * 更新提示条打桩（client-update-notify）。
 * "update" 载荷与原型 list.html / book.html 字面量一致（ADJUSTMENTS #15 parity 口径）；
 * "none" = 检测成功无更新；"fail" = 端点异常（应用侧必须静默不渲染）。
 * current 覆盖默认版本号（c-version-account-visibility：状态条/版本行断言用）。
 * build 覆盖构建信息（c-version-build-info：dev＋build 呈 {分支}@{commit前5位}；缺省不带键）。
 */
export function stubUpdateNotice(
  page: Page,
  mode: "update" | "none" | "fail",
  current?: string,
  build?: { branch: string; commit: string },
) {
  return page.route("**/api/update-check", (r) => {
    if (mode === "fail") {
      return r.fulfill({ status: 500, json: { detail: "boom" } });
    }
    if (mode === "none") {
      return r.fulfill({
        json: {
          current: current ?? "0.13",
          latest: "0.13",
          has_update: false,
          notes: "",
          notes_url: "",
          download_url: "",
          ...(build ? { build } : {}),
        },
      });
    }
    return r.fulfill({
      json: {
        current: current ?? "0.11",
        latest: "0.13",
        has_update: true,
        notes: "提升章纲 AI 起草的稳定性，修复若干问题",
        notes_url: "https://www.awesomenovel.com/download/v0.13/notes.html",
        download_url: "https://www.awesomenovel.com",
        ...(build ? { build } : {}),
      },
    });
  });
}

/** 原子写本地会话 config.json（e2e 注入用）。
 *
 * 直接 writeFileSync 会让宿主与容器内的读方撞车：半截 JSON → 后端 500
 * （`json.decoder.JSONDecodeError`），共享挂载下还可能触发 `disk I/O error`。
 * 先写临时文件再 rename，读方永远只看到完整内容。
 */
export function writeConfigAtomic(configPath: string, content: string) {
  const tmp = `${configPath}.tmp`;
  fs.writeFileSync(tmp, content);
  fs.renameSync(tmp, configPath);
}

// ── 空书起手（各 spec 共用的「先垫一卷一章再写」准备步）────────────────────
/** 空书 → 树底「＋ 新增一章」垫第一卷并排上第一章 → 点章 → 停在「章纲」页签。
 *
 * c-volume-antagonist 后：建卷入口统一走规划台（付费抽卡／免费四问页），
 * 但本助手只是准备步——走 `addFirstChapter()` 那条免弹窗路径（「＋ 新增一章」
 * 先垫卷再排章，原型 firstVol 口径），不依赖模型、不弹窗、免费付费同路径。
 * 卷名「第一卷」为默认序号形态（树上只显示序号），章标题=程序默认「第一章」。
 */
export async function addFirstChapterViaTree(page: Page) {
  // 章详情 GET 与点击并发等待：空书垫卷后第一章恒为 vol-1-ch-1（**载入完成**才交出
  // 控制权——载入那一下 setOgForm 会复位表单，调用方紧跟的 fill 会被冲掉）
  const loaded = page
    .waitForResponse(
      (r) => r.request().method() === "GET" && /\/chapters\/vol-1-ch-1$/.test(r.url()),
      { timeout: 15000 },
    )
    .catch(() => null); // 已在选中态/无请求时不当失败，下面还有表单就绪闸门兜底
  await page.locator('[data-od-id="tree-create"] [data-od-id="add-chapter"]').click();
  const chRow = page.locator(".col-tree .ch", { hasText: "第一章" });
  await expect(chRow).toBeVisible({ timeout: 15000 });
  await chRow.click();
  await loaded;
  await expect(page.getByRole("tab", { name: /^章纲/ })).toBeVisible({
    timeout: 10000,
  });
  // 表单就绪闸门（c-ch-og-readonly 查看态）：「编辑章纲」只在章纲载入完成的查看态出现
  // （载入中＝「章纲载入中…」占位，无按钮）——与 setOgForm 同帧，直接信号而非猜测。
  // 查看态默认只读；要动表单的用例自行点「编辑章纲」进编辑态。
  await expect(page.getByTestId("og-edit")).toBeVisible({ timeout: 10000 });
}

/** 同上 + 切「正文」→「编辑正文」→ 编辑器就绪（写正文的用例共用）。
 *  c-prose-edit-gate：正文默认只读阅读态，写/改前先进编辑态。 */
export async function writeFirstChapter(page: Page) {
  await addFirstChapterViaTree(page);
  await page.getByRole("tab", { name: /^正文/ }).click();
  await page.getByTestId("prose-edit").click();
  // 编辑框（c-prose-edit-affordance / c-prose-edit-toolbar）：编辑顶条＋工具箱在场＝已进编辑态
  await expect(page.getByTestId("prose-done")).toBeVisible({ timeout: 10000 });
  await expect(page.getByTestId("prose-undo")).toBeVisible({ timeout: 10000 });
  const editor = page.locator(".editor");
  await expect(editor).toBeVisible({ timeout: 10000 });
  await expect(editor).toHaveAttribute("contenteditable", "true", { timeout: 10000 });
  return editor;
}

// ── 测试自建书的 teardown（2026-09-10 用户拍板「要加」）────────────────────
// 背景：e2e 每个用例都建一本新书、从不删除 → 跑一次全量往书架塞 80+ 本，
// 本地库曾累积到 858 本（清理脚本扫掉 856 本）。
//
// 口径：**会话名下全清**。每个用例的会话都是当场新注册的 S端 用户（见各 spec 的
// sRegisterAndLogin），它名下的书**全部**是本次测试产物 → 用例结束逐本走产品删除路径：
//   · 只删自己名下的书（DELETE 校验归属，碰不到用户的书）
//   · 产品删除是**软删除**（status='deleted'），书架列表按 status 过滤 → 立刻看不见
//   · 不依赖「建书处逐个登记」——用例内联建书（没走辅助）也一并能清
//   · 失败静默：清理不该让用例变红（清不掉顶多留一本，不影响可见书架）

/** 测试书命名（e2e 一贯约定）：「短词 + 1~8 位数字」或 e2e-/probe- 前缀。
 *
 * 白名单式守卫——即使某次会话意外解析到用户自己的本地账号，也**不会**删掉
 * 《我在夜晚打吸血鬼》这类真书名（本地库 858 本测试书全部满足该模式）。
 */
export function isTestBookName(name: string | null | undefined): boolean {
  const n = name || "";
  return /[0-9]{1,8}$/.test(n) || /^(e2e|probe)[-_]/.test(n);
}

/** teardown：删除本会话名下、**名字符合测试书约定**的书（产品软删除路径）。
 *
 * 返回删除成功本数（便于断言/排查）。只删自己名下（DELETE 校验归属）+ 只删测试名，
 * 双保险确保碰不到用户的书。
 */
export async function cleanupSessionNovels(origin: string, token: string): Promise<number> {
  const auth = { Authorization: `Bearer ${token}` };
  let ok = 0;
  try {
    const r = await fetch(`${origin}/api/novels`, { headers: auth });
    if (!r.ok) return 0;
    const list = (await r.json()) as Array<{ id: string; name?: string }>;
    for (const n of list) {
      if (!isTestBookName(n.name)) continue; // 真书名一律不碰
      try {
        const d = await fetch(`${origin}/api/novels/${n.id}`, { method: "DELETE", headers: auth });
        if (d.ok) ok += 1;
      } catch {
        /* 单本失败不影响其余 */
      }
    }
  } catch {
    /* 网络异常不阻断用例收尾 */
  }
  return ok;
}

// ── 正文方案卡（c-agent-dialog-prose）：e2e 统一走对话框编排 ───────────────

export type ProsePlanOptions = {
  chapter_ref?: string;
  chapter_title?: string;
  word_target?: number;
  prompt?: string;
  picks?: Array<Record<string, unknown>>;
  has_existing_prose?: boolean;
};

/** 桩 assistant SSE：点「生成正文」chip 后直接出一张方案卡（不跑真 agent）。 */
export async function mockProsePlan(page: Page, opts: ProsePlanOptions = {}) {
  const payload = {
    chapter_ref: opts.chapter_ref ?? "vol-1-ch-1",
    chapter_title: opts.chapter_title ?? "第一章",
    word_target: opts.word_target ?? 2500,
    prompt:
      opts.prompt ??
      "# 整章任务\n\n城门对峙一场戏：目标是带信入城，守卫盘查是阻碍，通缉令画像是钩子。\n章末落点：他收起通缉令，转身没入夜色。",
    picks: opts.picks ?? [],
    has_existing_prose: opts.has_existing_prose ?? false,
  };
  const event = (obj: unknown) => `data: ${JSON.stringify(obj)}\n\n`;
  await page.route("**/api/novels/*/assistant/capabilities", (route) =>
    route.fulfill({ json: { dialog_prose: true } }),
  );
  await page.route("**/api/novels/*/assistant/session*", (route) =>
    route.fulfill({
      json: { sessionId: "s-e2e-plan", pageCursor: "", grants: {}, messages: [] },
    }),
  );
  await page.route("**/api/novels/*/assistant/chat", (route) =>
    route.fulfill({
      status: 200,
      contentType: "text/event-stream",
      body:
        event({ type: "run_start", runId: "r-plan" }) +
        event({
          type: "artifact",
          runId: "r-plan",
          cardId: "plan-e2e",
          kind: "prose_plan",
          payload,
        }) +
        event({ type: "run_end", runId: "r-plan" }),
    }),
  );
  return payload;
}

/** agent 对话桩（通用版）：chat SSE 按序交付任意产物卡（run_start→artifact×N→run_end）。
 *  mockProsePlan＝本桩的 prose_plan 特化；卡渲染/采纳走 ArtifactCard（`chat-adopt`），
 *  可写回卡种见 dockWriteBack（卷纲草案/设定字段/世界观/角色草案）。 */
export async function mockAgentArtifacts(
  page: Page,
  artifacts: Array<{ cardId: string; kind: string; payload: Record<string, unknown> }>,
) {
  const event = (obj: unknown) => `data: ${JSON.stringify(obj)}\n\n`;
  await page.route("**/api/novels/*/assistant/capabilities", (route) =>
    route.fulfill({ json: { dialog_prose: true } }),
  );
  await page.route("**/api/novels/*/assistant/session*", (route) =>
    route.fulfill({
      json: { sessionId: "s-e2e-agent", pageCursor: "", grants: {}, messages: [] },
    }),
  );
  const body =
    event({ type: "run_start", runId: "r-agent" }) +
    artifacts
      .map((a) =>
        event({
          type: "artifact",
          runId: "r-agent",
          cardId: a.cardId,
          kind: a.kind,
          payload: a.payload,
        }),
      )
      .join("") +
    event({ type: "run_end", runId: "r-agent" });
  await page.route("**/api/novels/*/assistant/chat", (route) =>
    route.fulfill({ status: 200, contentType: "text/event-stream", body }),
  );
}

/** 打开方案卡并点「开始生成」；已有正文时顺手过重新生成确认。 */
export async function startProsePlan(page: Page, opts: ProsePlanOptions = {}) {
  const payload = await mockProsePlan(page, opts);
  await page.getByRole("tab", { name: /^正文/ }).click();
  const chip = page.getByTestId("aui2-chip-ai_write");
  await expect(chip).toBeVisible({ timeout: 10000 });
  await chip.click();
  await expect(page.getByTestId("prose-plan-body")).toBeVisible({ timeout: 10000 });
  await page.getByTestId("prose-plan-start").click();
  const regen = page.getByTestId("regen-confirm");
  try {
    await regen.waitFor({ state: "visible", timeout: 1500 });
    await regen.click();
  } catch {
    /* 空章无确认门禁 */
  }
  return payload;
}
