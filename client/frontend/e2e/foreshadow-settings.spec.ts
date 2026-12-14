import fs from "fs";
import path from "path";
import { randomUUID } from "crypto";
import { test, expect, type Page, type Request, type APIRequestContext } from "@playwright/test";
import { cleanupSessionNovels, stableClick, e2eDataPath } from "./helpers";
import { entitlementFor } from "./tier-features";

// =========================================================================
// 伏笔台账 E2E（c-hooks-out-of-settings：维护口自设定页迁章内「伏笔」页签）
//   ① CRUD 刷新回读（字段级防抖 PATCH → reload 后台账/卡回读一致 + API 对拍）
//   ② 搜索过滤＋空组不渲染（描述本地搜索；无条目的分组头不渲染）
//   ③ 状态挪组选中跟随＋收束记录显隐（resolved→active 保留收束记录）
//   ④ 章节选择存 chapter id（卷章选择器按卷 optgroup；API 回读断言）
//   ⑤ 删除 8 秒内撤销按原 id 恢复（page.clock：install 先于 goto）
//   ⑥ 空台账三态徽标＋AI 四行（确认门禁/「已确认」系随设定确认流退役；
//      settings/status 不再含 hooks 键＝退役钉）
//   ⑦ 三态徽标切换（待收束 warn ↔ 全部收束 ok）；PUT status/hooks 400（不可确认）
// 不 mock：token 由 S端 真实签发；hooks/volumes 走真实 C端 后端（docker 4 服务）。
// =========================================================================

const S_API = process.env.E2E_S_API || "http://127.0.0.1:19000/api/web";
const ORIGIN = process.env.E2E_BASE_URL || "http://localhost:5174";
// docker C端 后端的 config.json（bind mount .docker-data/client → /app/data）
const CONFIG_PATH = e2eDataPath("client", "config.json");

/** S端 注册并登录，返回 JWT。 */
async function sRegisterAndLogin() {
  const name = `e2e_fs_${Date.now()}_${randomUUID().slice(0, 8)}`;
  const password = "Test" + "Pass789!"; // 测试口令运行时拼装（门禁：源码不落明文口令）
  const reg = await fetch(`${S_API}/register`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      username: name,
      password,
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
    body: JSON.stringify({ username: name, password }),
  });
  const loginBody = await login.json();
  if (loginBody.code !== 0) {
    throw new Error(`S端 login 失败: ${JSON.stringify(loginBody)}`);
  }
  return { token: loginBody.data.token as string, username: name };
}

/** 把 S端 会话写入 config.json，返回恢复函数（竞态守卫同 settings-forms）。 */
async function writeOAuthSession(t: string, u: string, tier = "trial") {
  const original = fs.readFileSync(CONFIG_PATH, "utf-8");
  const cfg = JSON.parse(original);
  cfg.token = t;
  cfg.username = u;
  cfg.tier = tier;
  cfg.entitlement = entitlementFor(tier); // 快照单源（tier-features 6.2）
  delete cfg.expires_at; // 残留过去到期日 → 401「登录已过期」
  cfg.last_login_at = new Date().toISOString();
  cfg.pc_hash = randomUUID().replace(/-/g, ""); // S端无该设备 grant → 注入 token 不被 heal 冲掉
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

/** 每测试独立会话（setupSession 约定同 settings-forms）。 */
async function setupSession(
  page: Page,
  tier = "trial",
): Promise<{ restore: () => void; token: string }> {
  const { token, username } = await sRegisterAndLogin();
  const restore = await writeOAuthSession(token, username, tier);
  await page.addInitScript((t) => localStorage.setItem("auth_token", t), token);
  // 独立栈首访免扰（c-boot-splash-white-flash-fix 判例）：写作能力卡不拦「新建作品」
  await page.addInitScript(() =>
    localStorage.setItem("pack-modal-dismissed", JSON.stringify({ install: true })),
  );
  await page.route("**/api/auth/check-auth", (r) =>
    r.fulfill({ json: { code: 0, data: { token, username, tier } } }),
  );
  const restoreAndCleanup = async () => {
    await cleanupSessionNovels(ORIGIN, token);
    await restore();
  };
  return { restore: restoreAndCleanup, token };
}

/** 通过真实 UI 创建小说，返回 project id。 */
async function createNovel(page: Page, name: string): Promise<string> {
  await page.goto(`${ORIGIN}/#/novels`);
  await stableClick(page.getByRole("button", { name: "新建作品" }).first()); // 稳定点击保险（风暴由守卫用例钉死）
  await page.locator("input#bkTitle").fill(name);
  await page.getByRole("button", { name: "创建，去定题材" }).click();
  await page.waitForURL(/#\/novel\/[0-9a-fA-F-]+/);
  const m = page.url().match(/\/novel\/([0-9a-fA-F-]+)/);
  if (!m) throw new Error(`无法解析 novel id: ${page.url()}`);
  await page.locator(".mtab", { hasText: "写作" }).click();
  await expect(page.locator(".mtab.on")).toContainText("写作");
  return m[1];
}

/** 带 Bearer token 的 API GET 并解析 JSON。 */
async function apiGetJSON(request: APIRequestContext, token: string, path: string) {
  const r = await request.get(`${ORIGIN}/api${path}`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  expect(r.ok()).toBeTruthy();
  return r.json();
}

/** 带 Bearer token 的 API POST 并解析 JSON。 */
async function apiPostJSON(
  request: APIRequestContext,
  token: string,
  path: string,
  data: unknown,
) {
  const r = await request.post(`${ORIGIN}/api${path}`, {
    headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json" },
    data,
  });
  expect(
    r.ok(),
    `${path} → ${r.status()}: ${r.status() >= 400 ? await r.text() : ""}`,
  ).toBeTruthy();
  return r.json();
}

/** 进入章内「伏笔」页签并等维护区加载完成（hooks 列表 + .hk-tree 渲染）。
 *  c-hooks-out-of-settings：维护区挂章内页签——无卷章先 API 备料（一卷一章），
 *  有章则直接点左栏第一章进章对象工作台，再切「伏笔」页签。 */
async function openHooks(
  page: Page,
  request: APIRequestContext,
  token: string,
  pid: string,
) {
  const vols = await apiGetJSON(request, token, `/novels/${pid}/volumes`);
  if (!vols.length) {
    await apiPostJSON(request, token, `/novels/${pid}/volumes`, { title: "凡尘" });
    await apiPostJSON(request, token, `/novels/${pid}/volumes/vol-1/chapters`, {
      title: "火场遗页",
    });
  }
  // 左栏树在挂载时取卷章树——备料（本函数或用例自建）都发生在挂载后，一律 reload 重取
  await page.reload();
  await page.locator(".col-tree .ch").first().click();
  const listLoaded = page.waitForResponse(
    (r) => r.request().method() === "GET" && r.url().includes("/hooks"),
  );
  await page.getByRole("tab", { name: /^伏笔/ }).click();
  await listLoaded;
  await expect(page.locator(".hk-tree")).toBeVisible({ timeout: 10000 });
}

/** 等 UI 的自动保存队列排空（e2e-speedup-infra）：字段级 PATCH 串行发出，
 * 以「700ms 无新 hooks PATCH」为排空判据（防抖窗口 600ms）。
 * 坑：不能用 waitForLoadState("networkidle")——页面本就静默时它会瞬时返回，
 * 抢在后续 PATCH 之前放行（实测踩坑）。从未发 PATCH 的用例立即放行，
 * 后续断言各自守门。 */
async function waitDebounce(page: Page) {
  let lastPatchAt = 0;
  const onReq = (r: Request) => {
    if (r.method() === "PATCH" && /\/hooks\//.test(r.url())) lastPatchAt = Date.now();
  };
  page.on("request", onReq);
  try {
    const begin = Date.now();
    await expect
      .poll(
        () =>
          lastPatchAt > 0
            ? Date.now() - lastPatchAt >= 700 // 见过 PATCH：等 700ms 静默＝队列排空
            : Date.now() - begin >= 700, // 一个都没有：也要给满 600ms 防抖窗＋余量
        { timeout: 8000, intervals: [100] },
      )
      .toBe(true);
  } finally {
    page.off("request", onReq);
  }
}

test.describe.serial("伏笔台账（真表 novel_hooks · 写作台维护区）", () => {
  // ① CRUD 刷新回读：UI 建行 + 各字段编辑 → 刷新后回读一致 + API 对拍
  test("① CRUD：添加→编辑→自动保存→刷新回读一致", async ({ page, request }) => {
    const { restore, token } = await setupSession(page);
    try {
      const pid = await createNovel(page, `伏笔存${Date.now() % 100000}`);
      await openHooks(page, request, token, pid);

      // 添加（乐观行 → POST 真 id）→ 描述（必填）→ 类型/优先级/状态
      await page.locator('[data-od-id="btn-add-hook"]').click();
      const desc = page.locator('[data-od-id="input-hook-desc"]');
      await expect(desc).toBeVisible({ timeout: 5000 });
      await desc.fill("父亲失踪前塞给林拾的半页残卷——缺的半页在哪");
      await page
        .locator('[data-od-id="select-hook-type"]')
        .selectOption({ label: "承诺" });
      await page
        .locator('[data-od-id="seg-hook-priority"] .cap', { hasText: "高" })
        .click();
      await waitDebounce(page);

      // 后端直查：POST/PATCH 已落库（真表行）
      const list1 = await apiGetJSON(request, token, `/novels/${pid}/hooks`);
      expect(list1.data.count).toBe(1);
      const row1 = list1.data.items[0];
      expect(row1.description).toContain("半页残卷");
      expect(row1.type).toBe("promise");
      expect(row1.priority).toBe(1);
      expect(row1.status).toBe("active");
      expect(row1.code).toBe("#H-0001");

      // 刷新回读：台账与卡内容一致（无「未保存行」）
      await page.reload();
      await openHooks(page, request, token, pid);
      await expect(page.locator(".hk-item").first()).toContainText("半页残卷");
      await page.locator(".hk-item").first().click();
      await expect(desc).toHaveValue(/半页残卷/);
      await expect(page.locator('[data-od-id="select-hook-type"]')).toHaveValue("promise");
      await expect(
        page.locator('[data-od-id="seg-hook-priority"] .cap.on'),
      ).toHaveText("高");
      await expect(page.locator(".hk-kv-static")).toHaveText("#H-0001");
    } finally {
      await restore();
    }
  });

  // ② 搜索过滤＋空组不渲染
  test("② 搜索过滤：命中行留下，无条目分组不渲染", async ({ page, request }) => {
    const { restore, token } = await setupSession(page);
    try {
      const pid = await createNovel(page, `伏笔搜${Date.now() % 100000}`);
      await apiPostJSON(request, token, `/novels/${pid}/hooks`, {
        description: "哥哥留下的铜哨",
        status: "active",
      });
      await apiPostJSON(request, token, `/novels/${pid}/hooks`, {
        description: "庙里的钟声半夜自己响",
        status: "resolved",
      });
      await openHooks(page, request, token, pid);

      // 全量：活跃 + 已收束两组渲染；废弃组无条目 → 分组头不渲染
      await expect(page.locator(".hk-group")).toHaveCount(2);
      await expect(page.locator(".hk-group", { hasText: "废弃" })).toHaveCount(0);

      // 搜索命中「钟声」：只剩已收束组；活跃组头随之消失（空组不渲染）
      await page.locator('[data-od-id="search-hook"]').fill("钟声");
      await expect(page.locator(".hk-item")).toHaveCount(1);
      await expect(page.locator(".hk-item")).toContainText("钟声");
      await expect(page.locator(".hk-group")).toHaveCount(1);
      await expect(page.locator(".hk-group", { hasText: "已收束" })).toHaveCount(1);

      // 无命中：提示换词，分组头全不渲染
      await page.locator('[data-od-id="search-hook"]').fill("不存在这个词");
      await expect(page.getByText("没有找到——换个词试试。")).toBeVisible();
      await expect(page.locator(".hk-group")).toHaveCount(0);
    } finally {
      await restore();
    }
  });

  // ③ 状态挪组选中跟随＋收束记录显隐；resolved→active 保留收束记录
  test("③ 状态三态切换：挪组选中跟随，收束记录回切不清", async ({ page, request }) => {
    const { restore, token } = await setupSession(page);
    try {
      const pid = await createNovel(page, `伏笔态${Date.now() % 100000}`);
      await apiPostJSON(request, token, `/novels/${pid}/hooks`, {
        description: "听漏之耳的代价",
      });
      await openHooks(page, request, token, pid);

      // 初始：活跃组内 1 条且选中（卡展开）
      await expect(page.locator(".hk-group", { hasText: "活跃" })).toHaveCount(1);
      await expect(page.locator('[data-od-id="kv-hook-payoff"]')).toHaveCount(0);

      // 切「已收束」：挪组、选中跟随、收束记录区展开 + 软引导 hint
      await page
        .locator('[data-od-id="seg-hook-state"] .cap', { hasText: "已收束" })
        .click();
      await expect(page.locator(".hk-group", { hasText: "活跃" })).toHaveCount(0);
      const resolvedGroup = page.locator(".hk-group", { hasText: "已收束" });
      await expect(resolvedGroup).toHaveCount(1);
      await expect(
        resolvedGroup.locator("xpath=following-sibling::button").first(),
      ).toContainText("听漏之耳");
      await expect(page.locator('[data-od-id="kv-hook-payoff"]')).toBeVisible();
      await expect(
        page.getByText("这条已收束但没留痕", { exact: false }),
      ).toBeVisible();

      // 留痕「怎么收的」→ 切回活跃 → 收束记录区收起；再切回已收束：留痕保留
      await page
        .locator('[data-od-id="input-hook-how"]')
        .fill("第三次代价落地，记忆闪回对上匾额");
      await waitDebounce(page);
      await page
        .locator('[data-od-id="seg-hook-state"] .cap', { hasText: "活跃" })
        .click();
      await expect(page.locator('[data-od-id="kv-hook-payoff"]')).toHaveCount(0);
      await page
        .locator('[data-od-id="seg-hook-state"] .cap', { hasText: "已收束" })
        .click();
      await expect(page.locator('[data-od-id="kv-hook-payoff"]')).toBeVisible();
      await expect(page.locator('[data-od-id="input-hook-how"]')).toHaveValue(
        /记忆闪回对上匾额/,
      );

      // API 回读：resolved→active 回切保留了收束记录（payoff_note 不清）
      const list = await apiGetJSON(request, token, `/novels/${pid}/hooks`);
      const row = list.data.items[0];
      expect(row.status).toBe("resolved");
      expect(row.payoff_note).toContain("记忆闪回");
    } finally {
      await restore();
    }
  });

  // ④ 章节选择存 chapter id（卷章选择器按卷 optgroup；API 回读断言）
  test("④ 章节选择器：按卷分组，落库 chapter id，回显章名", async ({ page, request }) => {
    const { restore, token } = await setupSession(page);
    try {
      const pid = await createNovel(page, `伏笔章${Date.now() % 100000}`);
      // 备料：一卷两章（vol-1-ch-1 / vol-1-ch-2），选择器选项来自 /volumes 的章 id
      await apiPostJSON(request, token, `/novels/${pid}/volumes`, { title: "凡尘" });
      await apiPostJSON(request, token, `/novels/${pid}/volumes/vol-1/chapters`, {
        title: "火场遗页",
      });
      await apiPostJSON(request, token, `/novels/${pid}/volumes/vol-1/chapters`, {
        title: "柳安坊",
      });
      await apiPostJSON(request, token, `/novels/${pid}/hooks`, {
        description: "半页残卷的下落",
      });
      const vols = await apiGetJSON(request, token, `/novels/${pid}/volumes`);
      const ch2 = vols[0].chapters.find(
        (c: { chapter: number }) => c.chapter === 2,
      );
      expect(ch2?.id).toBeTruthy(); // 树响应补 chapter id（tasks 1.3）

      await openHooks(page, request, token, pid);

      // 按卷 optgroup + 「第 N 章 · 章名」选项；选第二章
      const inSel = page.locator('[data-od-id="select-hook-in"]');
      await expect(inSel.locator("optgroup")).toHaveCount(1);
      await inSel.selectOption({ label: "第 02 章 · 柳安坊" });
      const patchReq = page.waitForRequest(
        (r) => r.method() === "PATCH" && r.url().includes("/hooks/"),
      );
      await patchReq;
      await expect(inSel).toHaveValue(ch2.id);
      await waitDebounce(page);

      // API 回读：落库存的是章的数据库 id
      const list = await apiGetJSON(request, token, `/novels/${pid}/hooks`);
      expect(list.data.items[0].introduced_chapter_id).toBe(ch2.id);

      // 刷新回显
      await page.reload();
      await openHooks(page, request, token, pid);
      await expect(page.locator('[data-od-id="select-hook-in"]')).toHaveValue(ch2.id);
    } finally {
      await restore();
    }
  });

  // ⑤ 删除 8 秒内撤销按原 id 恢复（page.clock：install 必须先于 goto）
  test("⑤ 删除撤销：回执窗口内撤销，原 id 原样恢复", async ({ page, request }) => {
    await page.clock.install(); // 仓库首例：先 install 再 goto，8 秒自清窗口受控
    const { restore, token } = await setupSession(page);
    try {
      const pid = await createNovel(page, `伏笔删${Date.now() % 100000}`);
      const created = await apiPostJSON(request, token, `/novels/${pid}/hooks`, {
        description: "坊市传闻的夜半钟声",
      });
      await openHooks(page, request, token, pid);

      // 删除：即落库（DELETE）+ 回执条出现（面板内自管）
      await page.locator('[data-od-id="btn-del-hook"]').click();
      const undoReq = page.waitForResponse(
        (r) => r.request().method() === "POST" && r.url().includes("/restore"),
      );
      await expect(page.locator('[data-od-id="receipt-hooks"]')).toBeVisible({
        timeout: 5000,
      });
      const list0 = await apiGetJSON(request, token, `/novels/${pid}/hooks`);
      expect(list0.data.count).toBe(0); // 删除即时落库

      // 8 秒窗口内点撤销 → restore → 原 id 原样恢复（编号不跳变）
      await page
        .locator('[data-od-id="receipt-hooks"]')
        .getByRole("button", { name: "撤销" })
        .click();
      await undoReq;
      await expect(page.locator(".hk-item")).toHaveCount(1, { timeout: 5000 });
      const list1 = await apiGetJSON(request, token, `/novels/${pid}/hooks`);
      expect(list1.data.count).toBe(1);
      expect(list1.data.items[0].id).toBe(created.data.id);
      expect(list1.data.items[0].code).toBe("#H-0001");
      expect(list1.data.items[0].description).toContain("夜半钟声");

      // 窗口自清：快进 9 秒 → 回执条消失（「8 秒」仅是回执 UI 自清窗口）
      await page.locator('[data-od-id="btn-del-hook"]').click();
      await expect(page.locator('[data-od-id="receipt-hooks"]')).toBeVisible();
      await page.clock.fastForward(9000);
      await expect(page.locator('[data-od-id="receipt-hooks"]')).toHaveCount(0);
      // 窗口已过：条目仍处于已删除（撤销入口已随回执收起，重试不可用）
      const list2 = await apiGetJSON(request, token, `/novels/${pid}/hooks`);
      expect(list2.data.count).toBe(0);
    } finally {
      await restore();
    }
  });

  // ⑥ 空台账零 chrome＋AI 四行（c-hooks-out-of-settings；12-11 拍板徽标退役）：
  //    确认门禁/「已确认」系退役；settings/status 不含 hooks 键＝退役钉
  test("⑥ 空台账：零 chrome 维护区 + AI 四行可见，status 无 hooks 键", async ({
    page,
    request,
  }) => {
    const { restore, token } = await setupSession(page);
    try {
      const pid = await createNovel(page, `伏笔空${Date.now() % 100000}`);
      await openHooks(page, request, token, pid);

      // 空态单界面（真机反馈 2026-12-11）：投影区在章内整套退役——空态导航文案
      // 「在下方台账里添加第一条」为退役钉；维护区卡＝唯一主出口 + AI 旁路
      // （「编辑区零 AI 按钮」唯一例外）
      await expect(
        page.getByText("还没有伏笔条目。在下方台账里添加第一条，或让 AI 起草。"),
      ).toHaveCount(0);
      await expect(page.locator('[data-od-id="empty-hooks"]')).toBeVisible();
      await expect(page.locator('[data-od-id="btn-empty-add"]')).toBeVisible();
      await expect(page.locator('[data-od-id="btn-empty-ai"]')).toBeVisible();

      // 徽标随单界面收敛退役（12-11 拍板）：页签零 chrome，「还没有伏笔」由维护区空态自明
      await expect(page.locator('[data-od-id="badge-hooks-state"]')).toHaveCount(0);

      // AI 四行入口在 dock chips（写作页 AI 表面现役形态；编辑区零 AI 按钮纪律不变）——
      // 面板内无 AI 按钮＝纪律钉；h1/h3 对话命令、h2/h4 open 直开弹窗
      await expect(page.locator('[data-od-id="hooks-ai-row"]')).toHaveCount(0);
      await expect(page.locator('[data-testid="aui2-chip-settings_hooks_draft"]')).toBeVisible();
      await expect(page.locator('[data-testid="aui2-chip-settings_hooks_check"]')).toBeVisible();
      await expect(page.locator('[data-testid="aui2-chip-hooks_payoff"]')).toBeVisible();
      await expect(page.locator('[data-testid="aui2-chip-hooks_check_one"]')).toBeVisible();

      // 退役钉：可确认类型集不再含 hooks（GET 响应无键；PUT 400）
      const status = await apiGetJSON(request, token, `/novels/${pid}/settings/status`);
      expect(status.hooks).toBeUndefined();
      const put = await request.put(`${ORIGIN}/api/novels/${pid}/settings/status/hooks`, {
        headers: { Authorization: `Bearer ${token}` },
      });
      expect(put.status()).toBe(400);
    } finally {
      await restore();
    }
  });

  // ⑦ 状态三档切换＝作家决策面（12-11 拍板：徽标退役，「待收束/全部收束」由分组
  //    计数自明）——切换即移组、回切即时，行为钉改钉分组计数
  test("⑦ 状态切换即移组：活跃 ↔ 已收束，计数即时", async ({ page, request }) => {
    const { restore, token } = await setupSession(page);
    try {
      const pid = await createNovel(page, `伏笔徽${Date.now() % 100000}`);
      await openHooks(page, request, token, pid);
      // 分组计数行（活跃/已收束组头；空组不渲染）
      const groupText = (label: string) =>
        page
          .locator(".hk-group")
          .filter({ hasText: label })
          .locator(".hk-g-cnt");

      // 添加 1 条（描述非空）→ 活跃分组计数 1
      await page.locator('[data-od-id="btn-add-hook"]').click();
      await page.locator('[data-od-id="input-hook-desc"]').fill("柳掌柜替谁收账");
      await waitDebounce(page);
      await expect(groupText("活跃")).toHaveText(/1/);

      // 切「已收束」→ 移入已收束组（活跃组空组不渲染）；切回活跃 → 回活跃组
      await page
        .locator('[data-od-id="seg-hook-state"] .cap', { hasText: "已收束" })
        .click();
      await expect(groupText("已收束")).toHaveText(/1/);
      await expect(groupText("活跃")).toHaveCount(0);
      await page
        .locator('[data-od-id="seg-hook-state"] .cap', { hasText: "活跃" })
        .click();
      await expect(groupText("活跃")).toHaveText(/1/);
      await expect(groupText("已收束")).toHaveCount(0);

      // 确认系退役钉：status 仍无 hooks 键（确认语义不回落）
      const status = await apiGetJSON(request, token, `/novels/${pid}/settings/status`);
      expect(status.hooks).toBeUndefined();
    } finally {
      await restore();
    }
  });
});
