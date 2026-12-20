/**
 * C 端验收用户旅程回归：从书架「新建作品」→ 手工确认六项设定 → 第一卷/第一章 → 正文落库
 * （真实模型 + 真实 dev app）。
 *
 * 这是**显式 opt-in** 的活服测试（会调用真实模型、写入 dev DB、耗时数分钟），普通
 * CI / 本地无模型环境默认整条 skip。运行前先启动装有可用写作模型配置的 dev app，
 * 再在 client/frontend 下执行：
 *
 *   E2E_REAL_AGENT_JOURNEY=1 \
 *   E2E_REAL_APP_URL=http://127.0.0.1:18659 \
 *   npx playwright test e2e/user-journey-first-chapter.spec.ts --reporter=list
 *
 * 可选覆盖：E2E_REAL_CONFIG（dev 数据 config.json 路径）、E2E_REAL_WRITING_MODEL
 * （默认 deepseek-flash）、E2E_REAL_ASSISTANT_MODEL（默认 deepseek-v4.1-flash）。
 *
 * 作家动作全程走真实 UI（不 route mock、不直调写入/生成 API）：
 *   1. 书架点「新建作品」→ 只填书名 → 创建；
 *   2. 设定 →「模型设定」给新书选写作模型并「设为本书模型」（不选模型新书无法生成）；
 *   3. 设定 → 题材 / 简介 / 世界 / 角色 / 主线 / 文风 逐页手工填写并点「确认完成」，
 *      题材确认后出现「这本书的默认设定」弹窗时选「我自己一项项设定」；
 *      六项全部确认后才能进入写作台；
 *   4. 写作台 dock 选助手模型，像作者一样发需求（卷纲 + 第一章章纲）；页面内 autopilot
 *      代替用户逐张点「允许」授权写入（等页面出现允许按钮才点，不用 Node 定时器）；
 *   5. 等助手 `add_chapter` 的瞬态 assistant.effect 驱动工作台目录自动出现新章，
 *      选中第一章 → 章纲里设置「本章目标字数」并保存 →「正文」页签，再发一条对话要第一章正文方案；
 *   6. 审阅方案后点「开始生成」，等正文流式落库；若首版不足，像作家一样点
 *      C 端「补足字数」（最多两轮）。正文验收线不写死：取章纲保存后的 word_target
 *      及 C 端统一达标下限 floor(word_target × 0.9)；
 *   7. 刷新页面确认设定、第一章正文仍在，并直查后端确认六项设定、卷/章/正文持久化及真实工具调用。
 */
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { test, expect } from "@playwright/test";

const ENABLED = process.env.E2E_REAL_AGENT_JOURNEY === "1";
const ORIGIN = (process.env.E2E_REAL_APP_URL || "http://127.0.0.1:18659").replace(/\/$/, "");
const CONFIG_PATH =
  process.env.E2E_REAL_CONFIG ||
  path.join(os.homedir(), "Library", "Application Support", "AwesomeNovel", "data", "config.json");
const WRITING_MODEL = process.env.E2E_REAL_WRITING_MODEL || "deepseek-flash";
const ASSISTANT_MODEL = process.env.E2E_REAL_ASSISTANT_MODEL || "deepseek-v4.1-flash";
/** 测试作家在章纲表单里填的目标字数（只是 UI 输入；验收阈值不引用它，取保存后的 word_target）。 */
const OUTLINE_TARGET_INPUT = "3000";

const OUTLINE_PROMPT =
  "【C端验收用户旅程】我刚用「新建作品」开了这本书，并在设定页逐项填好确认了六项设定。现在写作台还是空的。" +
  "请当我的写作助手，直接按下面的故事方向建第一卷《借来的钟》并写好卷纲，再建第一章《倒着走的怀表》并写好章纲，不要拿写作建议代替落库。" +
  "不用再读取已经确认的设定，也不用查进度或结构，更不要改设定。" +
  "不要问我方向，按下面定好的来：主角林野是欠房东老周房租的落魄修表匠，午夜修一块旧怀表时发现表盘倒着走，还看见老周从租客身上抽走时间续命。" +
  "第一章先写台灯下修表发现怀表异常，再看见老周抽时间，最后收在老周敲门催租。" +
  "只建到《倒着走的怀表》的章纲就停下等我审阅：不要调用确认章纲、归档或生成正文，也不要再建别的章。需要写回的地方弹授权卡给我点允许。";

const buildProsePrompt = (targetWords: number) =>
  `章纲已经建好了，本章目标字数 ${targetWords} 字。请按第一章《倒着走的怀表》的五拍直接给我正文方案卡，我要看方案后点开始生成。` +
  `正文按章纲配置写满 ${targetWords} 个汉字：把三拍剧情逐场景展开，动作、场面、人物反应写足，不要写梗概，不要提前收尾。` +
  "调子照冷硬派短句：动作多、形容词少、不解释设定。";

type VolumeRow = {
  ref: string;
  title: string;
  chapter_target?: number;
  chapters?: Array<{
    ref: string;
    title: string;
    status?: string;
    word_count?: number;
    has_prose?: boolean;
  }>;
};

type ChapterDetail = {
  title: string;
  prose?: string;
  word_count?: number;
  word_target?: number | null;
  has_prose?: boolean;
  status?: string;
  outline?: unknown;
};

type AssistantSnapshot = {
  messages: Array<{
    role: string;
    kind: string;
    content?: string;
    payload?: { tool?: string; tool_calls?: Array<{ function?: { name?: string } }> };
  }>;
  active_run?: unknown;
};

function readConfigToken(): { token: string; username?: string } {
  const cfg = JSON.parse(fs.readFileSync(CONFIG_PATH, "utf8")) as {
    token?: string;
    username?: string;
  };
  if (!cfg.token) throw new Error(`真实 dev config 没有 token：${CONFIG_PATH}`);
  return { token: cfg.token, username: cfg.username };
}

function escapeRegExp(text: string): string {
  return text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

test.describe("C 端验收用户旅程：0 开书 → 六项设定确认 → 第一卷/第一章 → 正文", () => {
  test.skip(
    !ENABLED,
    "真实模型活服测试；需启动 dev app 并设 E2E_REAL_AGENT_JOURNEY=1（默认跳过，防 CI 调真实模型）",
  );
  test.setTimeout(10 * 60_000);

  test("作家从书架新建作品，手工确认六项设定，再与助手建卷建章并生成持久化第一章正文", async ({
    page,
  }, testInfo) => {
    const { token, username } = readConfigToken();
    // 真实流式生成可能紧接着补足/整章写入；验收读数前等所有章节写请求真正安静下来，
    // 防止在某一帧流式结果上越过门槛、随后又被在飞的生成写回覆盖。
    const isChapterWrite = (url: string) =>
      /\/api\/novels\/[^/]+\/chapters\/[^/]+\/write(?:\/refill)?$/.test(url);
    const writeRequestsInFlight = new Set<unknown>();
    page.on("request", (req) => {
      if (req.method() === "POST" && isChapterWrite(req.url())) writeRequestsInFlight.add(req);
    });
    const markWriteDone = (req: { url(): string }) => {
      if (isChapterWrite(req.url())) writeRequestsInFlight.delete(req);
    };
    page.on("requestfinished", markWriteDone);
    page.on("requestfailed", markWriteDone);
    const waitForWriteQuiet = async (quietMs = 3000) => {
      let quietSince = 0;
      await expect
        .poll(
          () => {
            if (writeRequestsInFlight.size > 0) {
              quietSince = 0;
              return "busy";
            }
            const now = Date.now();
            if (!quietSince) quietSince = now;
            return now - quietSince >= quietMs ? "quiet" : "settling";
          },
          {
            timeout: 180000,
            intervals: [250, 500, 1000],
            message: "章节 /write 或 /write/refill 请求安静后，才读取最终验收正文",
          },
        )
        .toBe("quiet");
    };
    const authHeaders = { Authorization: `Bearer ${token}` };
    const apiGet = async <T,>(urlPath: string): Promise<T> => {
      let lastError: unknown = null;
      for (let attempt = 0; attempt < 2; attempt += 1) {
        try {
          // 真实模型等待授权期间后端可能短暂阻塞其它请求；给轮询请求设上限，
          // 不能让一次悬挂的 fetch 吃掉整张授权卡的有效期。
          const res = await fetch(`${ORIGIN}/api${urlPath}`, {
            headers: authHeaders,
            signal: AbortSignal.timeout(5000),
          });
          if (!res.ok) throw new Error(`GET ${urlPath} → ${res.status} ${await res.text()}`);
          return (await res.json()) as T;
        } catch (err) {
          lastError = err;
          await new Promise((resolve) => setTimeout(resolve, 300));
        }
      }
      throw lastError;
    };
    const getVolumes = (bookId: string) => apiGet<VolumeRow[]>(`/novels/${bookId}/volumes`);
    const getChapter = (bookId: string, ref: string) =>
      apiGet<ChapterDetail>(`/novels/${bookId}/chapters/${ref}`);
    const getSnapshot = (bookId: string, threadKey: string) =>
      apiGet<{ snapshot: AssistantSnapshot }>(
        `/assistant/v2/books/${bookId}/threads/${encodeURIComponent(threadKey)}/snapshot`,
      ).then((r) => r.snapshot);
    const getSettingsStatus = (bookId: string) =>
      apiGet<Record<string, boolean>>(`/novels/${bookId}/settings/status`);

    const bookTitle = `用户旅程·偷来的时间·${Date.now().toString(36)}`;
    const counts = { approvals: 0, questions: 0, starts: 0 };

    type AutoStats = { gates: number; starts: number; questions: number };
    /**
     * 在页面内装一个「用户手指」：按钮出现即点（授权卡允许 / 产物确认与开始生成 /
     * 问题卡推荐项）。**不用 Node 定时器等待**——实测 Playwright Test 里页面还在
     * 跑模型时 Node 的 sleep 会被整段拖住，授权卡直接过期；页面内 setInterval 与
     * 真实 UI 同一事件循环，看到可用按钮立即点下。
     */
    const installAutopilot = async () => {
      await page.evaluate(() => {
        const w = window as unknown as {
          __journeyAuto?: AutoStats & { installed?: boolean };
          __journeyAutoTimer?: number;
        };
        if (w.__journeyAuto) return;
        const state: AutoStats = { gates: 0, starts: 0, questions: 0 };
        w.__journeyAuto = state;
        const clicked = new WeakSet<Element>();
        const isShown = (el: Element): el is HTMLElement => {
          if (!(el instanceof HTMLElement)) return false;
          const cs = window.getComputedStyle(el);
          if (cs.display === "none" || cs.visibility === "hidden") return false;
          return el.getClientRects().length > 0;
        };
        const pick = (root: ParentNode, selector: string): HTMLElement | undefined =>
          Array.from(root.querySelectorAll(selector)).find(isShown);
        const press = (el: HTMLElement): boolean => {
          if (clicked.has(el) || (el as HTMLButtonElement).disabled) return false;
          clicked.add(el);
          el.click();
          return true;
        };
        w.__journeyAutoTimer = window.setInterval(() => {
          // 每 tick 只做一件「用户动作」，模拟人一次只点眼前一张卡。
          const gate = pick(document, '[data-testid="aui2-gate-approve"]');
          if (gate && press(gate)) {
            state.gates += 1;
            return;
          }
          const dock = pick(document, '[data-testid="artifact-adopt-dock"]');
          if (dock && state.starts === 0) {
            const adopt = pick(dock, '[data-testid="chat-adopt"]');
            if (adopt && press(adopt)) {
              state.starts += 1;
              return;
            }
          }
          const inlineStart = state.starts === 0
            ? pick(document, '[data-testid="prose-plan-start"]')
            : undefined;
          if (inlineStart && press(inlineStart)) {
            state.starts += 1;
            return;
          }
          const question = pick(document, '[data-testid="question-composer"]');
          if (question) {
            const options = Array.from(
              question.querySelectorAll('button[data-testid^="question-option-"]'),
            ).filter(isShown) as HTMLButtonElement[];
            const selected = options.find(
              (o) => o.getAttribute("aria-pressed") === "true" || o.className.includes("selected"),
            );
            if (!selected && options.length) {
              const preferred =
                options.find((o) => o.innerText.includes("推荐")) ??
                options.find((o) => o.innerText.includes("已经想清楚")) ??
                options[0];
              if (press(preferred)) {
                state.questions += 1;
                return;
              }
            }
            const next = pick(question, '[data-testid="question-next"]') as
              | HTMLButtonElement
              | undefined;
            if (next && press(next)) {
              state.questions += 1;
              return;
            }
            const custom = pick(question, 'input[data-testid^="question-custom-"]') as
              | HTMLInputElement
              | undefined;
            if (custom && !custom.value) {
              const setter = Object.getOwnPropertyDescriptor(
                HTMLInputElement.prototype,
                "value",
              )?.set;
              setter?.call(custom, "方向已经想清楚了，就按你给的最紧凑方案直接推进，不用再问我。");
              custom.dispatchEvent(new Event("input", { bubbles: true }));
            }
          }
        }, 350);
      });
    };
    const readAutoStats = (): Promise<AutoStats> =>
      page.evaluate(() => {
        const a = (window as unknown as { __journeyAuto?: AutoStats }).__journeyAuto;
        return { gates: a?.gates ?? 0, starts: a?.starts ?? 0, questions: a?.questions ?? 0 };
      });

    const chooseAssistantModel = async () => {
      const name = page.getByTestId("ai-model-name").first();
      await expect(name).toBeVisible({ timeout: 20000 });
      if ((await name.innerText()).trim() !== ASSISTANT_MODEL) {
        await page.getByTestId("ai-model-select").first().click();
        const search = page.getByTestId("ai-model-search");
        await expect(search).toBeVisible({ timeout: 5000 });
        await search.fill(ASSISTANT_MODEL);
        const exact = page
          .getByRole("option")
          .filter({ hasText: new RegExp(`^${escapeRegExp(ASSISTANT_MODEL)}$`) })
          .first();
        const option = (await exact.count()) ? exact : page.getByRole("option").first();
        await option.scrollIntoViewIfNeeded().catch(() => {});
        await option.click();
        await expect(name).toContainText(ASSISTANT_MODEL, { timeout: 5000 });
      }
      console.log(`[用户选助手模型] ${(await name.innerText()).trim()}`);
    };

    const sendDockMessage = async (text: string) => {
      const box = page.getByTestId("aui2-dock").getByRole("textbox").first();
      await expect(box).toBeVisible({ timeout: 15000 });
      await box.click();
      await box.fill(text);
      await box.press("Enter");
      await expect(page.getByTestId("aui2-dock")).toContainText(text.slice(0, 22), {
        timeout: 12000,
      });
      if (/先选一个模型再发送/.test(await page.locator("body").innerText())) {
        throw new Error("消息没有发出去：助手模型尚未选中");
      }
    };

    await test.step("认证并打开真实 dev app 书架", async () => {
      await page.context().addInitScript((t) => localStorage.setItem("auth_token", t), token);
      await page.setViewportSize({ width: 1440, height: 1100 });
      await page.goto(`${ORIGIN}/#/novels`, { waitUntil: "domcontentloaded" });
      await expect(page.getByRole("button", { name: "新建作品" }).first()).toBeVisible({
        timeout: 30000,
      });
      console.log(`[真实 dev app] ${ORIGIN} · user=${username ?? "?"}`);
    });

    let bookId = "";
    await test.step("用户从书架新建作品（只填书名）", async () => {
      await page.getByRole("button", { name: "新建作品" }).first().click();
      const titleInput = page.locator("input#bkTitle");
      await expect(titleInput).toBeVisible({ timeout: 8000 });
      await titleInput.fill(bookTitle);
      await page.getByRole("button", { name: "创建，去定题材" }).click();
      await page.waitForURL(/#\/novel\/[0-9a-fA-F-]+/, { timeout: 15000 });
      bookId = page.url().match(/\/novel\/([0-9a-fA-F-]+)/)?.[1] ?? "";
      expect(bookId).not.toBe("");
      await expect(page.locator("body")).toContainText(bookTitle);
      console.log(`[用户新建作品] bookId=${bookId} title=${bookTitle}`);
    });

    await test.step("用户在模型设定给新书选写作模型并保存", async () => {
      await page.locator(".mtab", { hasText: "设定" }).click();
      await page
        .locator(".settings-v .col-tree")
        .getByText("模型设定", { exact: true })
        .click();
      const row = page.getByRole("radio", { name: WRITING_MODEL, exact: true }).first();
      await expect(row).toBeVisible({ timeout: 30000 });
      await row.scrollIntoViewIfNeeded();
      await row.click();
      const apply = page.getByRole("button", { name: "设为本书模型" });
      await expect(apply).toBeEnabled({ timeout: 5000 });
      await apply.click();
      await expect
        .poll(
          async () => {
            const m = await apiGet<{ model?: string }>(`/v1/novels/${bookId}/ai-model`).catch(
              () => null,
            );
            return m?.model ?? "";
          },
          { timeout: 20000, message: "本书写作模型应保存到后端" },
        )
        .toBe(WRITING_MODEL);
      console.log(`[用户设置本书模型] ${WRITING_MODEL}`);
    });

    await test.step("作家在设定页逐页手工完成题材→简介→世界→角色→主线→文风，并逐项确认", async () => {
      const status = await getSettingsStatus(bookId);
      expect(Object.values(status).every((v) => v === false)).toBe(true);

      /** 点左栏进入某页，等该页标题出现（辅助函数只操作用户能点的导航）。 */
      const openSetting = async (label: string) => {
        await page
          .locator(".settings-v .col-tree")
          .getByText(label, { exact: true })
          .click();
        await expect(page.locator(".settings-v main h2")).toContainText(label, { timeout: 10000 });
      };
      /** 用户点「确认完成」，等后端确认成功，并处理题材确认后的默认设定弹窗。 */
      const confirmCurrentSetting = async (key: string, label: string) => {
        await page.locator(".panel-foot").getByRole("button", { name: "确认完成" }).click();
        await expect
          .poll(async () => (await getSettingsStatus(bookId))[key], {
            timeout: 30000,
            message: `「${label}」确认状态应落库`,
          })
          .toBe(true);
        console.log(`[验收：${label} 已确认]`);
      };

      await test.step("01 题材：选目录、写主要看什么、禁区、吃苦指数、战场", async () => {
        await openSetting("题材");
        await page.locator('[data-od-id="theme-trigger"]').click();
        await page.locator('[data-od-id="theme-search"]').fill("悬疑");
        await page.locator('[data-od-id="theme-results"] [data-g="sub:心理悬疑"]').click();
        await page
          .locator('[data-od-id="m1-input"]')
          .fill("读者要看落魄修表匠用一块倒走的怀表，把房东偷走的时间一笔笔算回来。");
        await page.getByRole("button", { name: "禁反派降智", exact: true }).click();
        await page.locator('[data-od-id="cost-slider"]').fill("6");
        await page.getByRole("button", { name: "查真相", exact: true }).click();
        await confirmCurrentSetting("genre", "题材");

        // 选完题材，知识库有默认设定时会弹「这本书的默认设定」。本验收走空白手工路线。
        const dialog = page.getByRole("dialog");
        if (await dialog.count()) {
          await expect(dialog).toContainText("默认设定");
          await dialog.getByRole("button", { name: /我自己一项项设定/ }).click();
          await expect(dialog).toHaveCount(0, { timeout: 5000 });
        }
      });

      await test.step("02 简介：填写故事简介并确认", async () => {
        await openSetting("简介");
        await page
          .getByPlaceholder(/用几句话讲讲这个故事/)
          .fill(
            "午夜，修表匠林野修好一块倒着走的怀表，竟能看见房东老周从租客身上抽走时间续命。第二天，老周笑着来收租。",
          );
        await confirmCurrentSetting("synopsis", "简介");
      });

      await test.step("03 世界：世界舞台、力量体系、力量的代价，并确认", async () => {
        await openSetting("世界");
        await page
          .locator('[data-od-id="stage-input"]')
          .fill("当代城市老街区：林野的修表铺在巷口，楼上住着欠租的租客。");
        await page
          .locator('[data-od-id="power-text"]')
          .fill("旧钟表能看见并拨动别人的时间，只有林野的怀表能当眼睛。");
        await page
          .locator('[data-od-id="cost-input"]')
          .fill("每拨一次时间，林野要付出一段自己的时间，用多了会提前衰老。");
        await confirmCurrentSetting("world", "世界");
      });

      await test.step("04 角色：新建主角林野、一句话人设，并确认", async () => {
        await openSetting("角色");
        await page.getByRole("button", { name: "添加角色" }).click();
        await page.getByRole("textbox", { name: "角色名称" }).fill("林野");
        await page.getByRole("button", { name: "主角", exact: true }).click();
        await page
          .getByRole("textbox", { name: "一句话人设" })
          .fill("三十岁出头，嘴硬手稳，怕的不是死，是别人拿走他剩下的时间。");
        await expect
          .poll(async () => JSON.stringify(await apiGet<unknown>(`/novels/${bookId}/characters`)), {
            timeout: 15000,
            message: "角色自动保存后应包含主角林野",
          })
          .toContain("林野");
        await confirmCurrentSetting("characters", "角色");
      });

      await test.step("05 主线：全书走向 + 结局三问，并确认", async () => {
        await openSetting("主线");
        await page
          .locator('[data-od-id="arc-fullstory"]')
          .fill(
            "林野靠一块倒着走的怀表发现房东老周偷租客的时间续命；他追查下去，最后把自己的时间也压上，把整条街的时间拿回来。",
          );
        await page
          .locator('[data-od-id="arc-ending-scene"]')
          .fill("老周在修表铺门口把手表拨回十二点，丢下的时间还给了所有租客。");
        await page
          .locator('[data-od-id="arc-ending-hero"]')
          .fill("他从只顾自己的欠租修表匠，变成肯替整条街出头的人。");
        await page
          .locator('[data-od-id="arc-ending-tone"]')
          .fill("冷硬里带一点暖意，合上书觉得时间的账终于算清了。");
        await confirmCurrentSetting("story-arc", "主线");
      });

      await test.step("06 文风：写叙事身份并确认，六项设定 6/6", async () => {
        await openSetting("文风");
        await page
          .locator('[data-od-id="input-style-role"]')
          .fill("贴着林野的有限第三人称，冷硬克制，短句为主，用动作写情绪。");
        await confirmCurrentSetting("style", "文风");

        const finalStatus = await getSettingsStatus(bookId);
        for (const key of ["genre", "synopsis", "world", "characters", "story-arc", "style"]) {
          expect(finalStatus[key], `设定项 ${key} 应已确认`).toBe(true);
        }
        await expect(page.locator("body")).toContainText("设定 6/6");
        console.log("[验收：六项设定全部确认 6/6]");
      });
    });

    let chapterRef = "";
    let requiredWords = 0;
    let requiredFloor = 0;
    await test.step("用户在写作台与助手对话，逐张允许建卷/写卷纲/建第一章章纲", async () => {
      await page.locator(".mtab", { hasText: "写作" }).click();
      await expect(page.getByTestId("aui2-dock")).toBeVisible({ timeout: 20000 });
      await chooseAssistantModel();
      await installAutopilot();
      await sendDockMessage(OUTLINE_PROMPT);
      // 在页面内等后端事务真落地：授权全由上面的页面 setInterval 自动点了。
      // （Node 的 sleep 在这条真实模型链路里曾整段不触发，不能拿来等授权卡。）
      await page.evaluate(async ({ bookId }) => {
        const token = localStorage.getItem("auth_token") ?? "";
        const deadline = Date.now() + 300_000;
        let stable = 0;
        while (Date.now() < deadline) {
          const headers = { Authorization: `Bearer ${token}` };
          const overviewRes = await fetch(
            `/api/assistant/v2/books/${bookId}/overview`,
            { headers },
          );
          const detailRes = await fetch(`/api/novels/${bookId}/volumes`, { headers });
          if (overviewRes.ok && detailRes.ok) {
            const overview = (await overviewRes.json()) as {
              overview?: {
                threads?: Array<{
                  thread_key: string;
                  active_run?: unknown;
                  pending_approval_count?: number;
                  pending_interaction_count?: number;
                }>;
              };
            };
            const vols = (await detailRes.json()) as Array<{ chapters?: unknown[] }>;
            const thread = overview.overview?.threads?.find((t) => t.thread_key === "vol");
            const idle =
              !!thread &&
              !thread.active_run &&
              (thread.pending_approval_count ?? 0) === 0 &&
              (thread.pending_interaction_count ?? 0) === 0;
            const hasChapter = vols.some((v) => (v.chapters?.length ?? 0) > 0);
            stable = idle && hasChapter ? stable + 1 : 0;
            if (stable >= 3) return;
          }
          await new Promise((resolve) => setTimeout(resolve, 700));
        }
        throw new Error("等待助手完成建卷/建章并落库超时");
      }, { bookId });
      const auto1 = await readAutoStats();
      counts.approvals = auto1.gates;
      counts.questions = auto1.questions;

      const vols = await getVolumes(bookId);
      expect(vols.length).toBeGreaterThanOrEqual(1);
      const chapters = vols.flatMap((v) => v.chapters ?? []);
      expect(chapters.length).toBeGreaterThanOrEqual(1);
      chapterRef = chapters[0].ref;
      expect(chapterRef).toBe("vol-1-ch-1");
      expect(chapters[0].title.trim().length).toBeGreaterThan(0);
      expect(counts.approvals).toBeGreaterThanOrEqual(2);
      // 不刷新页面：助手 add_chapter 成功后的瞬态 assistant.effect(refresh chapters)
      // 必须已驱动卷章树自刷，用户眼前直接出现新章。
      await expect(page.locator(".col-tree .ch").first()).toBeVisible({ timeout: 20000 });
      await installAutopilot();
      const volSnap = await getSnapshot(bookId, "vol");
      const volTools = volSnap.messages.flatMap((m) =>
        Array.isArray(m.payload?.tool_calls)
          ? m.payload.tool_calls.map((tc) => tc.function?.name ?? "")
          : m.payload?.tool
            ? [m.payload.tool]
            : [],
      );
      expect(volSnap.messages.some((m) => m.role === "user" && (m.content ?? "").includes("我刚用"))).toBe(true);
      expect(volTools).toContain("add_volume");
      expect(volTools).toContain("add_chapter");
      console.log(
        `[助手已落库卷/章] vol="${vols[0].title}" chapter="${chapters[0].ref} ${chapters[0].title}" approvals=${counts.approvals} tools=${volTools.filter((n) => /add_|write_|draft_/.test(n)).join(",")}`,
      );
    });

    await test.step("用户在章纲配置本章目标字数，验收线取保存后的 word_target", async () => {
      await page.locator(".col-tree .ch").first().click();
      await page.getByRole("tab", { name: /^章纲/ }).click();
      await page.getByRole("button", { name: "编辑章纲" }).click();
      // 「本章目标字数」在编辑态的「读者获得与章末落点」折叠区里，先点开再填。
      await page.locator("#wf-payoffs summary").click();
      const targetInput = page.locator("#wf-wt");
      await expect(targetInput).toBeVisible({ timeout: 10000 });
      await targetInput.fill(OUTLINE_TARGET_INPUT);
      await page.getByRole("button", { name: "保存草稿" }).click();
      await expect
        .poll(async () => (await getChapter(bookId, chapterRef)).word_target ?? 0, {
          timeout: 15000,
          message: `本章目标字数应保存为章纲表单输入的 ${OUTLINE_TARGET_INPUT}`,
        })
        .toBe(Number(OUTLINE_TARGET_INPUT));
      const savedOutline = await getChapter(bookId, chapterRef);
      requiredWords = savedOutline.word_target ?? 0;
      expect(requiredWords, "验收线必须从已保存的章纲配置动态读取").toBeGreaterThan(0);
      requiredFloor = Math.floor(requiredWords * 0.9);
      console.log(
        `[章纲配置动态生效] word_target=${requiredWords}（C 端达标下限=${requiredFloor}）`,
      );
    });

    await test.step("用户选中第一章进正文页，再次对话拿到正文方案并点开始生成", async () => {
      counts.starts = 0;
      await page.evaluate(() => {
        const a = (window as unknown as { __journeyAuto?: AutoStats }).__journeyAuto;
        if (a) a.starts = 0;
      });
      await page.locator(".col-tree .ch").first().click();
      await page.getByRole("tab", { name: /^正文/ }).click();
      await expect(page.getByTestId("aui2-dock")).toBeVisible({ timeout: 15000 });
      await chooseAssistantModel();
      await sendDockMessage(buildProsePrompt(requiredWords));
      // 等这一轮流式收口（.generating 消失）且正文稳定 3s。先不设验收字数下限：
      // 真实模型第一版可能偏短（C 端会出现「字数未达标 · 补足字数」），
      // 作家随后点「补足字数」续写到验收线。这里模拟这条真实 C 端路径。
      const waitProseSettled = async (minChars: number) => {
        await page.waitForFunction(
          (min) => {
            const w = window as unknown as { __journeyProse?: { n: number; at: number } };
            const editor = document.querySelector('[data-testid="prose-editor"]') as
              | HTMLElement
              | null;
            if (!editor || editor.classList.contains("generating")) {
              delete w.__journeyProse;
              return false;
            }
            const n = (editor.innerText || "").replace(/\s+/g, "").length;
            if (n < min) {
              delete w.__journeyProse;
              return false;
            }
            if (!w.__journeyProse || w.__journeyProse.n !== n) {
              w.__journeyProse = { n, at: Date.now() };
              return false;
            }
            return Date.now() - w.__journeyProse.at > 3000;
          },
          minChars,
          { timeout: 300000, polling: 800 },
        );
      };
      const readEditorChars = async () =>
        (await page.getByTestId("prose-editor").innerText()).replace(/\s+/g, "").length;

      await waitProseSettled(1);
      await waitForWriteQuiet();
      let detail = await getChapter(bookId, chapterRef);
      // C 端「字数达标／未达标」和补足入口统一认目标字数九成下限
      //（backend word_target_floor / 前端 chapterTarget.ts 同口径）。
      for (let round = 1; (detail.word_count ?? 0) < requiredFloor && round <= 2; round += 1) {
        const refill = page.getByTestId("prose-refill");
        if (!(await refill.isVisible().catch(() => false))) break;
        const beforeWords = detail.word_count ?? 0;
        const beforeChars = await readEditorChars();
        console.log(
          `[用户点补足字数] 第${round}次 before=${beforeWords} words，章纲达标下限=${requiredFloor}`,
        );
        await page.evaluate(() => {
          delete (window as unknown as { __journeyProse?: unknown }).__journeyProse;
        });
        await refill.click();
        // 补足不是后台静默尾巴：编辑器必须进入与整章生成相同的流式态。
        await expect(page.getByTestId("prose-editor")).toHaveClass(/generating/, {
          timeout: 5000,
        });
        await waitProseSettled(beforeChars + 1);
        await waitForWriteQuiet();
        detail = await getChapter(bookId, chapterRef);
      }
      // 再等一次静默后复核，确保没有后续写入把读数改小。
      await waitForWriteQuiet();
      detail = await getChapter(bookId, chapterRef);
      const auto2 = await readAutoStats();
      counts.starts = auto2.starts;
      expect(counts.starts).toBeGreaterThanOrEqual(1);
      expect(detail.has_prose).toBe(true);
      expect(detail.word_target, "章纲目标字数应持久化为验收线").toBe(requiredWords);
      expect(detail.word_count ?? 0).toBeGreaterThanOrEqual(requiredFloor);
      expect((detail.prose ?? "").length).toBeGreaterThanOrEqual(requiredFloor);
      expect(detail.prose ?? "").toContain("林野");
      const proseSnap = await getSnapshot(bookId, "ch:prose");
      const proseTools = proseSnap.messages.flatMap((m) =>
        Array.isArray(m.payload?.tool_calls)
          ? m.payload.tool_calls.map((tc) => tc.function?.name ?? "")
          : m.payload?.tool
            ? [m.payload.tool]
            : [],
      );
      expect(proseTools).toContain("draft_prose_plan");
      expect(
        proseSnap.messages.some(
          (m) => m.role === "assistant" && m.kind === "text" && (m.content ?? "").trim().length > 0,
        ),
      ).toBe(true);
      console.log(
        `[用户点开始生成后落库] chapter="${detail.title}" words=${detail.word_count} (章纲目标=${requiredWords} 达标下限=${requiredFloor}) proseChars=${(detail.prose ?? "").length}`,
      );
    });

    await test.step("刷新页面验证第一章正文和用户可见标题仍在", async () => {
      await page.reload({ waitUntil: "domcontentloaded" });
      await expect(page.locator("body")).toContainText(bookTitle, { timeout: 25000 });
      const row = page.locator(".col-tree .ch").first();
      await expect(row).toBeVisible({ timeout: 20000 });
      await row.click();
      await page.getByRole("tab", { name: /^正文/ }).click();
      const editor = page.getByTestId("prose-editor");
      await expect(editor).toBeVisible({ timeout: 20000 });
      // 刷新后重新读章纲配置，而不是引用测试常量：目标字数 + 实际正文一起校验。
      const reloadedOutline = await getChapter(bookId, chapterRef);
      expect(reloadedOutline.word_target, "刷新后章纲目标字数应保持不变").toBe(requiredWords);
      expect(reloadedOutline.word_count ?? 0).toBeGreaterThanOrEqual(requiredFloor);
      await expect
        .poll(async () => (await editor.innerText()).replace(/\s+/g, "").length, {
          timeout: 20000,
          message: "刷新后第一章正文应仍显示在正文编辑器且达到章纲达标下限",
        })
        .toBeGreaterThanOrEqual(requiredFloor);
      const rendered = await editor.innerText();
      expect(rendered).toContain("林野");
      // 设定也必须是后端持久化而非仅本页内存：刷新后仍显示 6/6。
      await expect(page.locator("body")).toContainText("设定 6/6");
      const reloadedStatus = await getSettingsStatus(bookId);
      for (const key of ["genre", "synopsis", "world", "characters", "story-arc", "style"]) {
        expect(reloadedStatus[key], `刷新后设定项 ${key} 应仍为已确认`).toBe(true);
      }
      console.log(`[刷新后可见正文] renderedChars=${rendered.replace(/\s+/g, "").length} outlineTarget=${requiredWords} settings=6/6`);
    });

    await testInfo.attach("first-chapter-generated", {
      body: await page.screenshot({ fullPage: false }),
      contentType: "image/png",
    });
    console.log(
      [
        "[C端验收用户旅程 PASS]",
        `bookId=${bookId}`,
        `title=${bookTitle}`,
        `chapterRef=${chapterRef}`,
        `outlineTarget=${requiredWords}`,
        `approvals=${counts.approvals}`,
        `questions=${counts.questions}`,
        `proseStarts=${counts.starts}`,
      ].join(" "),
    );
  });
});
