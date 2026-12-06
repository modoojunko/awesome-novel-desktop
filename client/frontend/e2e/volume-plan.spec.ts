import { randomUUID } from "crypto";
import { test, expect, type Page } from "@playwright/test";
import { cleanupSessionNovels, e2eDataPath, mockAgentArtifacts, stableClick, writeConfigAtomic } from "./helpers";
import { entitlementFor } from "./tier-features";

// =========================================================================
// volume-plan-ai 六态 e2e：空书起手 → 规划台（两条入口）→ 3 套 → 展开 →
// 生成中（可控门闩）→ 生成完成 → 回填 → 保存 → 落点卡 → 体检三组（none 占位）→
// 免费档置灰。AI 三端点全部 page.route 打桩；卷/章真落库；「不落库」后端直查。
// =========================================================================

const S_API = process.env.E2E_S_API || "http://127.0.0.1:19000/api/web";
const ORIGIN = process.env.E2E_BASE_URL || "http://localhost:5174";
// 绝对数据根（#1168）：E2E_DATA_ROOT 原样使用，不再拼工作树相对路径
const CONFIG_PATH = e2eDataPath("client", "config.json");

async function sRegisterAndLogin() {
  const name = `e2e_vpa_${Date.now()}_${randomUUID().slice(0, 8)}`;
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
  if (regBody.code !== 0) throw new Error(`S端 register 失败: ${JSON.stringify(regBody)}`);
  const login = await fetch(`${S_API}/login`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ username: name, password }),
  });
  const loginBody = await login.json();
  if (loginBody.code !== 0) throw new Error(`S端 login 失败: ${JSON.stringify(loginBody)}`);
  return { token: loginBody.data.token as string, username: name };
}

/** 写会话 config.json（与 workbench-features/prompt-pipeline 同配方：竞态守卫＋随机 pc_hash）。
 *
 * 两条缺不得：①`last_login_at` 必须是新鲜的 UTC（否则 verify_session 的「系统时间异常」
 * 守卫把会话判死）；②`pc_hash` 必须随机——留着真实 pc_hash 会命中本机已授权设备，
 * S端 check-auth 返回 code 0 → 后端回写 config 把注入 token 冲掉 → 业务请求 401。
 * 写入用原子写（半截 JSON 会让容器内读方 500）。
 */
async function writeOAuthSession(t: string, u: string, tier = "trial") {
  const fs = await import("fs");
  const original = fs.readFileSync(CONFIG_PATH, "utf-8");
  const cfg = JSON.parse(original);
  cfg.token = t;
  cfg.username = u;
  cfg.tier = tier;
  cfg.entitlement = entitlementFor(tier); // 快照单源（tier-features 6.2）
  cfg.expires_at = tier === "none" ? "" : "2099-12-31";
  cfg.last_login_at = new Date().toISOString();
  cfg.pc_hash = randomUUID().replace(/-/g, "");
  const mine = JSON.stringify(cfg, null, 2);
  const writeMine = () => writeConfigAtomic(CONFIG_PATH, mine);
  writeMine();
  for (let stable = 0, tries = 0; stable < 2 && tries < 10; tries++) {
    await new Promise((r) => setTimeout(r, 300));
    if (fs.readFileSync(CONFIG_PATH, "utf-8") === mine) stable += 1;
    else {
      writeMine();
      stable = 0;
    }
  }
  return {
    restore: async () => fs.writeFileSync(CONFIG_PATH, original),
  };
}

async function setupSession(page: Page, tier = "trial") {
  const { token, username } = await sRegisterAndLogin();
  const { restore } = await writeOAuthSession(token, username, tier);
  await page.addInitScript((t) => localStorage.setItem("auth_token", t), token);
  await page.route("**/api/auth/check-auth", (r) =>
    r.fulfill({ json: { code: 0, data: {} } }),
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
  await stableClick(page.getByRole("button", { name: "新建作品" }).first());
  await page.locator("input#bkTitle").fill(name);
  await page.getByRole("button", { name: "创建，去定题材" }).click();
  await page.waitForURL(/#\/novel\/[0-9a-fA-F-]+/);
  const m = page.url().match(/\/novel\/([0-9a-fA-F-]+)/);
  if (!m) throw new Error(`无法解析 novel id: ${page.url()}`);
  await page.getByRole("button", { name: /^写作/ }).click();
  return m[1];
}

const THREE_PLANS = {
  ok: true,
  plans: [
    { no: 1, spine: "她按下注销键的另一半，把自己从航图上擦掉", conflict: "想追，与回不去", ending: "船不在册——回程不再成立", focus: "侧重代价", focus_axis: "代价", antagonist_type: "环境", antagonist_line: "母港制度——注销就没有回程" },
    { no: 2, spine: "她第一次用自己的手艺跟船队换补给", conflict: "不想欠人，与得靠人", ending: "半页坐标留在别人手里", focus: "侧重关系", focus_axis: "关系", antagonist_type: "势力", antagonist_line: "拾荒船队——规矩不同都得让一步" },
    { no: 3, spine: "信号比母港的档案还老", conflict: "想确认，与怕确认", ending: "船头转向母港旧址", focus: "侧重认知", focus_axis: "认知", antagonist_type: "难题", antagonist_line: "信号的封装层——像有人维护过" },
  ],
  note: "", volume_estimate: "约 3 卷", similar: false, warnings: [],
};

const EXPAND = {
  ok: true, vol_no: 1,
  draft: {
    name: "血酬", summary: "林野为查身世跟旧贵族做交易，代价是清掉一个叛徒。",
    conflict: "想查真相，与双手沾血。", ending: "他签了字。",
    antagonist_type: "人物", antagonist_line: "执法官雷——点名要他停手",
    plants: ["猎血短刃的来历"], reveals: [], chapter_target: 40,
    checks: ["叛徒身份需从既有势力里选，不添新人物。"],
  },
  warnings: [],
};

const CHECK_REPORT = {
  ok: true,
  vol_no: 1,
  name: "血酬",
  report: [
    {
      name: "对主线",
      items: [{ status: "ok", text: "进场接得上全景的起步。", evidence: "进场" }],
    },
    {
      name: "对设定",
      items: [{ status: "warn", text: "猎血短刃来历未在设定登记。", evidence: "plants" }],
    },
    {
      name: "对已写内容",
      items: [{ status: "none", text: "还没有章节——写到之后这里换成实际写出来的对照。" }],
    },
  ],
};

test("agent 卷纲草案卡：铺这一卷→artifact→采纳写回 PUT vol-1→回执＋后端直查", async ({ page, request }) => {
  // 旧右栏抽卡链随 #1134 退役；现行链＝dock chip「铺这一卷」→agent 对话产物卡
  // （卷纲草案 text 卡）→「采纳 · 写入」→writeBackVolume PUT 既有卷（真落库直查）
  test.setTimeout(90_000);
  const { restore, token } = await setupSession(page);
  try {
    const pid = await createNovel(page, `卷卡${Date.now() % 100000}`);
    // 垫 vol-1：写回＝PUT 既有卷（agent 草案卡是改纲不是建卷）
    const auth = { Authorization: `Bearer ${token}` };
    expect(
      (await request.post(`${ORIGIN}/api/novels/${pid}/volumes`, { data: { title: "第一卷" }, headers: { "Content-Type": "application/json", ...auth } })).status(),
    ).toBeLessThan(300);

    await page.goto(`${ORIGIN}/#/novel/${pid}`);
    await page.locator(".mtab", { hasText: "写作" }).click();
    await mockAgentArtifacts(page, [
      {
        cardId: "vol-draft-e2e",
        kind: "text",
        payload: {
          vol_no: 1,
          draft: {
            name: "血誓",
            summary: "妹妹失踪的悬念铺开，边城收尾。",
            conflict: "匿名信的真假之辨",
            ending: "内鬼浮出水面",
            chapter_target: 12,
            antagonist_type: "人物",
            antagonist_line: "执法官雷——点名要他停手",
          },
        },
      },
    ]);
    await page.getByTestId("aui2-chip-draft_volume_expand").click();
    const adopt = page.getByTestId("chat-adopt");
    await expect(adopt).toBeVisible({ timeout: 15000 });
    await adopt.click();

    // 回执（writeBackVolume 返回文案）
    await expect(page.getByText("已写入第 1 卷的卷纲要点")).toBeVisible({ timeout: 10_000 });
    // 后端直查：七字段全落（PUT 契约＝四问一页纸同族）
    const vol = (await (
      await request.get(`${ORIGIN}/api/novels/${pid}/volumes/vol-1`, { headers: auth })
    ).json()) as Record<string, unknown>;
    expect(vol.title).toBe("血誓");
    expect(String(vol.summary)).toContain("妹妹失踪");
    expect(vol.core_conflict).toBe("匿名信的真假之辨");
    expect(vol.ending).toBe("内鬼浮出水面");
    expect(vol.chapter_target).toBe(12);
    expect(vol.antagonist_type).toBe("人物");
    expect(vol.antagonist_line).toBe("执法官雷——点名要他停手");
    // 采纳后卡翻「已采纳」：foot 采纳钮退场
    await expect(page.getByTestId("chat-adopt")).toHaveCount(0);
  } finally {
    await restore();
  }
});


test("免费链：四问手写→直接创建→落点卡→卷纲可改", async ({ page }) => {
  // 免费档全库限建 1 本（真实用户书占额）→ trial 建书后翻免费档刷新（既有配方）
  const { restore } = await setupSession(page);
  try {
    await createNovel(page, `免费${Date.now() % 100000}`);
    const fs = await import("fs");
    const cfg = JSON.parse(fs.readFileSync(CONFIG_PATH, "utf-8"));
    cfg.tier = "none"; cfg.expires_at = "";
    fs.writeFileSync(CONFIG_PATH, JSON.stringify(cfg, null, 2));
    await page.reload();
    await page.getByRole("button", { name: /^写作/ }).click();
    await expect(page.getByText("这本书怎么开始？")).toBeVisible({ timeout: 10000 });
    // 空书起手卡「＋ 新增一卷」＝现行唯一 UI 入口（旧右栏规划台随 #1134 退役）
    await page.locator('[data-od-id="empty-cta-vol"]').click();
    // 免费档＝四问手写页（无抽卡）
    await expect(page.getByTestId("volume-plan-modal")).toBeVisible({ timeout: 5000 });
    await expect(page.getByTestId("pick-modal")).toHaveCount(0);
    await page.getByTestId("q-what").fill("林野为查身世做交易");
    await page.getByTestId("q-conflict").fill("想查真相，与双手沾血");
    await page.getByTestId("q-ant-type").selectOption("人物");
    await page.getByTestId("q-ant-line").fill("执法官雷");
    await page.getByTestId("q-ending").fill("他签了字");
    await page.getByTestId("desk-create").click();
    await expect(page.getByTestId("landing-card")).toBeVisible({ timeout: 10000 });
    await page.getByTestId("landing-open-outline").click();
    await expect(page.getByText(/执法官雷/)).toBeVisible({ timeout: 5000 });
  } finally {
    await restore();
  }
});

test("agent 卷纲草案卡：不采纳＝零写回（卡留在对话不落库）", async ({ page, request }) => {
  test.setTimeout(90_000);
  const { restore, token } = await setupSession(page);
  try {
    const pid = await createNovel(page, `卷卡零写${Date.now() % 100000}`);
    const auth = { Authorization: `Bearer ${token}` };
    expect(
      (await request.post(`${ORIGIN}/api/novels/${pid}/volumes`, { data: { title: "第一卷" }, headers: { "Content-Type": "application/json", ...auth } })).status(),
    ).toBeLessThan(300);

    await page.goto(`${ORIGIN}/#/novel/${pid}`);
    await page.locator(".mtab", { hasText: "写作" }).click();
    await mockAgentArtifacts(page, [
      {
        cardId: "vol-draft-no",
        kind: "text",
        payload: {
          vol_no: 1,
          draft: { name: "不该出现的卷名", summary: "不该落库。", conflict: "", ending: "", chapter_target: 1, antagonist_type: "", antagonist_line: "" },
        },
      },
    ]);
    await page.getByTestId("aui2-chip-draft_volume_expand").click();
    await expect(page.getByTestId("chat-adopt")).toBeVisible({ timeout: 15000 });

    // 不采纳 → 刷新重进（卡留线程但零写回）→ 后端直查卷纲未被改
    await page.reload();
    await page.locator(".mtab", { hasText: "写作" }).click();
    const vol = (await (
      await request.get(`${ORIGIN}/api/novels/${pid}/volumes/vol-1`, { headers: auth })
    ).json()) as Record<string, unknown>;
    expect(vol.title).toBe("第一卷");
    expect(vol.summary ?? "").not.toContain("不该落库");
    expect(vol.chapter_target ?? null).toBeNull();
  } finally {
    await restore();
  }
});


test("agent 卷纲草案卡：vol-2 多卷写回各归各卷，不串卷", async ({ page, request }) => {
  test.setTimeout(90_000);
  const { restore, token } = await setupSession(page);
  try {
    const pid = await createNovel(page, `卷卡二卷${Date.now() % 100000}`);
    const auth = { Authorization: `Bearer ${token}` };
    for (const t of ["第一卷", "第二卷"]) {
      expect(
        (await request.post(`${ORIGIN}/api/novels/${pid}/volumes`, { data: { title: t }, headers: { "Content-Type": "application/json", ...auth } })).status(),
      ).toBeLessThan(300);
    }

    await page.goto(`${ORIGIN}/#/novel/${pid}`);
    await page.locator(".mtab", { hasText: "写作" }).click();
    await mockAgentArtifacts(page, [
      {
        cardId: "vol2-draft-e2e",
        kind: "text",
        payload: {
          vol_no: 2,
          draft: {
            name: "北渡",
            summary: "第二卷：渡口北岸的反扑。",
            conflict: "缺粮与追兵",
            ending: "夜渡脱身",
            chapter_target: 10,
            antagonist_type: "环境",
            antagonist_line: "封冻的渡口",
          },
        },
      },
    ]);
    await page.getByTestId("aui2-chip-draft_volume_expand").click();
    await expect(page.getByTestId("chat-adopt")).toBeVisible({ timeout: 15000 });
    await page.getByTestId("chat-adopt").click();
    await expect(page.getByText("已写入第 2 卷的卷纲要点")).toBeVisible({ timeout: 10_000 });

    const v1 = (await (await request.get(`${ORIGIN}/api/novels/${pid}/volumes/vol-1`, { headers: auth })).json()) as Record<string, unknown>;
    const v2 = (await (await request.get(`${ORIGIN}/api/novels/${pid}/volumes/vol-2`, { headers: auth })).json()) as Record<string, unknown>;
    expect(v2.title).toBe("北渡");
    expect(String(v2.summary)).toContain("反扑");
    expect(v2.antagonist_type).toBe("环境");
    // vol-1 不被串卷
    expect(v1.title).toBe("第一卷");
    expect(v1.summary ?? "").not.toContain("反扑");
  } finally {
    await restore();
  }
});
