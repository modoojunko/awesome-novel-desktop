/**
 * C 端验收对话驱动全流程：书架手动新建空书 → 六项设定全部由助手对话生成/采纳 →
 * 对话建卷章/卷纲章纲/确认章纲 → 对话要正文方案并生成/补足 → 对话归档本章 →
 * C 端页签处理归档提取变化 → 刷新后仍归档只读且数据持久化
 * （真实模型 + 真实 dev app；不绑定任何既有作品）。
 *
 * 这是**显式 opt-in** 的活服测试（会调用真实模型、写入 dev DB、耗时数分钟），普通
 * CI / 本地无模型环境默认整条 skip。运行前先启动装有可用写作模型配置的 dev app，
 * 再在 client/frontend 下执行：
 *
 *   E2E_REAL_DIALOG_JOURNEY=1 \
 *   E2E_REAL_APP_URL=http://127.0.0.1:18659 \
 *   npx playwright test e2e/agent-dialog-full-lifecycle.spec.ts --reporter=list
 *
 * 可选覆盖：E2E_REAL_CONFIG（dev 数据 config.json 路径）、E2E_REAL_WRITING_MODEL
 * （默认 deepseek-flash）、E2E_REAL_ASSISTANT_MODEL（默认 deepseek-v4.1-flash）。
 *
 * 作家动作全程走真实 UI（不 route mock、不直调写入/生成 API；除开书书名外不手填业务字段）：
 *   1. 书架点「新建作品」→ 只填书名 → 创建；
 *   2. 设定 →「模型设定」给新书选写作模型并「设为本书模型」（不选模型新书无法生成）；
 *   3. 设定 → 题材 / 简介 / 世界 / 角色 / 主线 / 文风 逐页在 dock 用自然语言让助手起草，
 *      页面内 autopilot 只做「回答/选择候选、点采纳·写入/确认建卡、允许授权」，
 *      采纳后点「确认完成」；六项全部确认（6/6）后才能进入写作台；
 *   4. 写作台 dock 选助手模型，像作者一样发需求（卷纲 + 第一章章纲）；页面内 autopilot
 *      代替用户逐张点「允许」授权写入（等页面出现允许按钮才点，不用 Node 定时器）；
 *   5. 等助手 `add_chapter` 的瞬态 assistant.effect 驱动工作台目录自动出现新章，
 *      选中第一章 →「章纲」页签，再对助手说确认章纲并设目标字数，授权允许；
 *      「正文」页签发一条对话要第一章正文方案；
 *   6. 审阅方案后点「开始生成」，等正文流式落库；若首版不足，像作家一样点
 *      C 端「补足字数」（最多两轮）。正文验收线不写死：取章纲保存后的 word_target
 *      及 C 端统一达标下限 floor(word_target × 0.9)；
 *   7. 在正文页对助手说归档第一章，授权允许；等真实归档提取完成，在「设定 / 角色关系」页签
 *      点全部采纳/本域全采纳（若出现待确认提案）；刷新后确认已归档只读、正文不变、变化已确认；
 *   8. 直查后端确认六项设定、卷/章、正文、章纲 confirmed + 归档状态。
 */
import fs from "node:fs";
import { randomUUID } from "node:crypto";
import os from "node:os";
import path from "node:path";
import { test, expect } from "@playwright/test";
import { entitlementFor } from "./tier-features";

const ENABLED = process.env.E2E_REAL_DIALOG_JOURNEY === "1";
const ORIGIN = (process.env.E2E_REAL_APP_URL || "http://127.0.0.1:18659").replace(/\/$/, "");
const CONFIG_PATH =
  process.env.E2E_REAL_CONFIG ||
  path.join(os.homedir(), "Library", "Application Support", "AwesomeNovel", "data", "config.json");
const WRITING_MODEL = process.env.E2E_REAL_WRITING_MODEL || "deepseek-flash";
const ASSISTANT_MODEL = process.env.E2E_REAL_ASSISTANT_MODEL || "deepseek-v4.1-flash";
/** 本地分段调试用：从已确认六项设定、已有第一章的书继续跑（不用于正式全流程验收）。 */
const RESUME_BOOK = process.env.E2E_REAL_DIALOG_BOOK_ID || "";
/** 模拟作家在对话里让助手写回的目标字数；验收阈值不直接引用它，取保存后的 word_target。 */
const OUTLINE_TARGET_WORDS = "3000";

/** 本轮真实全流程需要建一本新书；只在本地 dev config 临时启用 trial，结束后原样恢复。 */
let restoreDevConfig: (() => void) | null = null;
test.afterEach(() => {
  restoreDevConfig?.();
  restoreDevConfig = null;
});

const OUTLINE_PROMPT =
  "【C端对话驱动验收】六项设定已经在设定页和我逐项对话确认完了，现在写作台还是空的。" +
  "请按已经确认的题材、简介、世界、角色、主线和文风，直接帮我建第一卷《旧楼回声》并写好卷纲，再建第一章《钥匙里的争吵》并写好章纲，不要拿写作建议代替落库。" +
  "不用再读取已确认设定、进度或结构，不要改设定，也不要问我方向，按已确认的故事推进：" +
  "陈默是城西修鞋巷的听物修鞋匠，能从旧物里听见三年内残留的声音；他从一把旧钥匙里听见三年前纺织厂家属楼失踪案的争吵，而拆楼队后天就要进场。" +
  "第一章先写钥匙在修鞋摊上渗出争吵声，再写陈默去旧楼下听物求证，最后收在拆楼队的人来堵他摊子。" +
  "只建到《钥匙里的争吵》的章纲就停下等我审阅：不要调用确认章纲、归档或生成正文，也不要再建别的章。需要写回的地方弹授权卡给我点允许。";

const buildProsePrompt = (targetWords: number) =>
  `第一章章纲已经确认，本章目标字数 ${targetWords} 字。请按《钥匙里的争吵》的章纲直接给我正文方案卡，我要看方案后点开始生成。` +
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

type DossierRow = {
  id: string;
  domain: string;
  status: string;
};

type DossierDetail = {
  rows?: DossierRow[];
  progress?: { pending: number; accepted: number; rejected: number };
  extraction?: { state?: string } | null;
  archived?: boolean;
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

test.describe("C 端对话驱动验收：开书 → 对话设定 → 卷章纲 → 正文 → 对话归档", () => {
  test.skip(
    !ENABLED,
    "真实模型对话全流程 opt-in；需启动 dev app 并设 E2E_REAL_DIALOG_JOURNEY=1（默认跳过，防 CI 调真实模型）",
  );
  test.setTimeout(22 * 60_000);

  test("作家只建空书，六项设定/卷章纲/正文/归档全部通过助手对话完成并刷新持久化", async ({
    page,
  }, testInfo) => {
    const originalConfig = fs.readFileSync(CONFIG_PATH, "utf8");
    const config = JSON.parse(originalConfig) as Record<string, unknown>;
    config.tier = "trial";
    config.entitlement = entitlementFor("trial");
    // check_permission 对「trial 但无 expires_at」按 trial_no_expiry 收回；
    // 给临时 trial 一个未来到期日，结束 afterEach 原样恢复原 config。
    config.expires_at = "2099-12-31T00:00:00+00:00";
    // 与既有真机 E2E 夹具一致：随机 pc_hash + 桩 check-auth，避免 S 端 check-auth
    // 回写 config.json 把本轮临时 trial / token 冲掉。
    config.pc_hash = randomUUID().replace(/-/g, "");
    config.last_login_at = new Date().toISOString();
    fs.writeFileSync(CONFIG_PATH, JSON.stringify(config, null, 2));
    restoreDevConfig = () => fs.writeFileSync(CONFIG_PATH, originalConfig);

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

    let bookTitle = `AI对话全流程验收·旧楼回声·${Date.now().toString(36)}`;
    const counts = { approvals: 0, questions: 0, adopts: 0, starts: 0 };

    type AutoStats = { gates: number; adopts: number; starts: number; questions: number };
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
        const state: AutoStats = { gates: 0, adopts: 0, starts: 0, questions: 0 };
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
          if (dock) {
            const adopt = pick(dock, '[data-testid="chat-adopt"]');
            if (adopt && press(adopt)) {
              state.adopts += 1;
              return;
            }
          }
          const inlineStart =
            state.starts === 0 ? pick(document, '[data-testid="prose-plan-start"]') : undefined;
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
        return {
          gates: a?.gates ?? 0,
          adopts: a?.adopts ?? 0,
          starts: a?.starts ?? 0,
          questions: a?.questions ?? 0,
        };
      });

    const chooseAssistantModel = async () => {
      const name = page.getByTestId("ai-model-name").first();
      await expect(name).toBeVisible({ timeout: 20000 });
      if ((await name.innerText()).trim() !== ASSISTANT_MODEL) {
        const search = page.getByTestId("ai-model-search");
        const trigger = page.getByTestId("ai-model-select").first();
        // dock 从设定页切到写作台时可能正处在新线程挂载/重渲染窗口：点一次没展开就再点，
        // 不能立刻断言搜索框失败（真实用户也会等面板展开再选）。
        await expect
          .poll(
            async () => {
              if ((await trigger.getAttribute("aria-expanded")) === "true") return "open";
              await trigger.click();
              await page.waitForTimeout(350);
              return (await search.isVisible().catch(() => false)) ? "open" : "closed";
            },
            { timeout: 15000, message: "助手模型下拉应展开并出现搜索框" },
          )
          .toBe("open");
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
      await page.route("**/api/auth/check-auth", (r) =>
        r.fulfill({ json: { code: 0, data: {} } }),
      );
      await page.context().addInitScript((t) => localStorage.setItem("auth_token", t), token);
      await page.setViewportSize({ width: 1440, height: 1100 });
      await page.goto(`${ORIGIN}/#/novels`, { waitUntil: "domcontentloaded" });
      await expect(page.getByRole("button", { name: "新建作品" }).first()).toBeVisible({
        timeout: 30000,
      });
      console.log(`[真实 dev app] ${ORIGIN} · user=${username ?? "?"}`);
    });

    let bookId = RESUME_BOOK;
    if (RESUME_BOOK) {
      await page.goto(`${ORIGIN}/#/novel/${bookId}`, { waitUntil: "domcontentloaded" });
      await expect(page.getByTestId("aui2-dock")).toBeVisible({ timeout: 30000 });
      const info = await apiGet<{ name?: string }>(`/novels/${bookId}`);
      bookTitle = info.name ?? bookTitle;
      await installAutopilot();
      console.log(`[本地分段续跑] bookId=${bookId} title=${bookTitle}`);
    } else {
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

    await test.step("作家在设定页逐页与助手对话，让六项设定全部由助手起草并采纳确认", async () => {
      const status = await getSettingsStatus(bookId);
      expect(Object.values(status).every((v) => v === false)).toBe(true);
      await installAutopilot();

      const openSetting = async (label: string) => {
        await page.locator(".settings-v .col-tree").getByText(label, { exact: true }).click();
        await expect(page.locator(".settings-v main h2")).toContainText(label, { timeout: 10000 });
      };
      const dismissDefaultDialog = async () => {
        const dialog = page.getByRole("dialog");
        if (!(await dialog.count())) return;
        const txt = await dialog.innerText();
        if (!txt.includes("默认设定")) return;
        await dialog.getByRole("button", { name: /我自己一项项设定/ }).click();
        await expect(dialog).toHaveCount(0, { timeout: 5000 });
        console.log("[默认设定弹窗] 作家选择我自己一项项设定");
      };
      const confirmCurrentSetting = async (key: string, label: string) => {
        await dismissDefaultDialog();
        await page.locator(".panel-foot").getByRole("button", { name: "确认完成" }).click();
        await expect
          .poll(async () => (await getSettingsStatus(bookId))[key], {
            timeout: 30000,
            message: `「${label}」确认状态应落库`,
          })
          .toBe(true);
        if (key === "genre") await dismissDefaultDialog();
        console.log(`[验收：${label} 已确认]`);
      };
      const assistantCount = async (threadKey: string) => {
        try {
          const snap = await getSnapshot(bookId, threadKey);
          return snap.messages.filter((m) => m.role === "assistant").length;
        } catch {
          return 0;
        }
      };
      const waitDialogTurn = async (threadKey: string, beforeAssistant: number) => {
        await page.evaluate(
          async ({ bookId, threadKey, beforeAssistant }) => {
            const token = localStorage.getItem("auth_token") ?? "";
            const headers = { Authorization: `Bearer ${token}` };
            let stable = 0;
            const deadline = Date.now() + 300000;
            while (Date.now() < deadline) {
              try {
                const [snapRes, overviewRes] = await Promise.all([
                  fetch(
                    `/api/assistant/v2/books/${bookId}/threads/${encodeURIComponent(threadKey)}/snapshot`,
                    { headers },
                  ),
                  fetch(`/api/assistant/v2/books/${bookId}/overview`, { headers }),
                ]);
                if (snapRes.ok && overviewRes.ok) {
                  const snap = (await snapRes.json()) as {
                    snapshot?: { messages?: Array<{ role: string }> };
                  };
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
                  const th = overview.overview?.threads?.find((t) => t.thread_key === threadKey);
                  const assistantMsgs = (snap.snapshot?.messages ?? []).filter(
                    (m) => m.role === "assistant",
                  ).length;
                  const isShown = (el: Element) => {
                    if (!(el instanceof HTMLElement)) return false;
                    const cs = getComputedStyle(el);
                    const r = el.getBoundingClientRect();
                    return (
                      cs.display !== "none" &&
                      cs.visibility !== "hidden" &&
                      r.width > 0 &&
                      r.height > 0
                    );
                  };
                  const hasAdopt = [...document.querySelectorAll('[data-testid="chat-adopt"]')].some(
                    isShown,
                  );
                  const hasQuestion = [
                    ...document.querySelectorAll('[data-testid="question-composer"]'),
                  ].some(isShown);
                  const idle =
                    !!th &&
                    assistantMsgs > beforeAssistant &&
                    !th.active_run &&
                    (th.pending_approval_count ?? 0) === 0 &&
                    (th.pending_interaction_count ?? 0) === 0 &&
                    !hasAdopt &&
                    !hasQuestion;
                  stable = idle ? stable + 1 : 0;
                  if (stable >= 3) return;
                }
              } catch {
                /* transient while backend / UI in-flight */
              }
              await new Promise((resolve) => setTimeout(resolve, 700));
            }
            throw new Error(`等待对话线程 ${threadKey} 完成、采纳与授权收口超时`);
          },
          { bookId, threadKey, beforeAssistant },
        );
      };
      const converse = async (label: string, threadKey: string, prompt: string) => {
        await openSetting(label);
        await chooseAssistantModel();
        const before = await assistantCount(threadKey);
        await sendDockMessage(prompt);
        await waitDialogTurn(threadKey, before);
        const snap = await getSnapshot(bookId, threadKey);
        const tools = snap.messages.flatMap((m) =>
          Array.isArray(m.payload?.tool_calls)
            ? m.payload.tool_calls.map((tc) => tc.function?.name ?? "")
            : m.payload?.tool
              ? [m.payload.tool]
              : [],
        );
        expect(tools.length, `${label} 必须由助手真实工具/生成链产出，不是作家手填`).toBeGreaterThan(0);
        console.log(`[对话完成：${label}] thread=${threadKey} tools=${tools.join(",")}`);
      };

      await test.step("01 题材：助手对话起草都市奇幻题材，采纳产物后确认", async () => {
        await converse(
          "题材",
          "set:genre",
          "我想写一个都市奇幻故事：一个能听见旧物记忆的修鞋匠，被卷入邻居失踪案。请帮我把题材定下来；先给我题材候选和主要看点，我采纳后再写入。",
        );
        await confirmCurrentSetting("genre", "题材");
      });

      await test.step("02 简介：助手给三版候选，作家采纳一版并确认", async () => {
        await converse(
          "简介",
          "set:intro",
          "根据已确认的题材，给这本书出三版简介候选。故事是：老城区修鞋匠陈默能听见旧物残留的记忆，某天他从邻居落下的旧钥匙里听见了失踪前夜的争吵，于是被卷进一桩旧楼失踪案。先出候选给我选，不要直接写进书里。",
        );
        await confirmCurrentSetting("synopsis", "简介");
      });

      await test.step("03 世界：助手起草世界舞台/力量体系/代价/势力/铁律并采纳", async () => {
        await converse(
          "世界",
          "set:world",
          "根据已经确认的题材和简介，帮我起草世界设定：世界舞台、力量体系、力量的代价，以及你觉得必要的势力和世界铁律。先出草案给我看，我采纳后再写入。",
        );
        await confirmCurrentSetting("world", "世界");
      });

      await test.step("04 角色：助手设计主角陈默与关键配角并建卡，作家采纳", async () => {
        await converse(
          "角色",
          "set:chars",
          "根据已确认的题材、简介和世界设定，帮我设计一个主角：姓名、定位和一句话人设，再给一个关键配角候选。先出角色草案卡给我看，我采纳后再建卡。",
        );
        await confirmCurrentSetting("characters", "角色");
      });

      await test.step("05 主线：助手起草全书走向、结局三问与基调并采纳", async () => {
        await converse(
          "主线",
          "set:arc",
          "根据已确认的题材、简介、世界和角色，帮我起草全书主线：全书走向、结局画面、主角终态、结局基调。先出草案给我看，我采纳后再写入。",
        );
        await confirmCurrentSetting("story-arc", "主线");
      });

      await test.step("06 文风：助手起草叙事身份/句式约束/描写手法并采纳，六项 6/6", async () => {
        await converse(
          "文风",
          "set:style",
          "按现在这个故事的气质，帮我起草文风：叙事身份、句式硬约束、禁用词方向、描写手法。先出草案给我看，我采纳后再写入。",
        );
        await confirmCurrentSetting("style", "文风");
        const finalStatus = await getSettingsStatus(bookId);
        for (const key of ["genre", "synopsis", "world", "characters", "story-arc", "style"]) {
          expect(finalStatus[key], `设定项 ${key} 应已确认`).toBe(true);
        }
        await expect(page.locator("body")).toContainText("设定 6/6");
        console.log("[验收：六项设定全部对话产出并确认 6/6]");
      });
    });

    }

    let chapterRef = "";
    let requiredWords = 0;
    let requiredFloor = 0;
    if (!RESUME_BOOK) {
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
      expect(volSnap.messages.some((m) => m.role === "user" && (m.content ?? "").includes("C端对话驱动验收"))).toBe(true);
      expect(volTools).toContain("add_volume");
      expect(volTools).toContain("add_chapter");
      console.log(
        `[助手已落库卷/章] vol="${vols[0].title}" chapter="${chapters[0].ref} ${chapters[0].title}" approvals=${counts.approvals} tools=${volTools.filter((n) => /add_|write_|draft_/.test(n)).join(",")}`,
      );
    });

    } else {
      await page.locator(".mtab", { hasText: "写作" }).click();
      await expect(page.locator(".col-tree .ch").first()).toBeVisible({ timeout: 20000 });
      const vols = await getVolumes(bookId);
      chapterRef = vols.flatMap((v) => v.chapters ?? [])[0]?.ref ?? "";
      expect(chapterRef).not.toBe("");
      await installAutopilot();
      console.log(`[本地分段续跑：跳过建卷/建章] chapterRef=${chapterRef}`);
    }

    await test.step("作家对助手说确认第一章章纲并设目标字数，验收线取保存后的 word_target", async () => {
      counts.starts = 0;
      await page.evaluate(() => {
        const a = (window as unknown as { __journeyAuto?: AutoStats }).__journeyAuto;
        if (a) a.starts = 0;
      });
      await page.locator(".col-tree .ch").first().click();
      await page.getByRole("tab", { name: /^章纲/ }).click();
      await expect(page.locator(".ch-tabs")).toBeVisible({ timeout: 15000 });
      await expect(page.getByTestId("aui2-dock")).toBeVisible({ timeout: 15000 });
      await chooseAssistantModel();
      let beforeAssistant = 0;
      try {
        const snapBefore = await getSnapshot(bookId, "ch:og");
        beforeAssistant = snapBefore.messages.filter((m) => m.role === "assistant").length;
      } catch {
        // 该章纲线程尚无任何对话时快照返回 404，等同于 0 条助手消息
      }
      await sendDockMessage(
        `第一章《钥匙里的争吵》的章纲内容可以。请确认第一章章纲，并把本章目标字数设为 ${OUTLINE_TARGET_WORDS} 字；需要确认或写回时给我授权卡。`,
      );
      await page.evaluate(
        async ({ bookId, chapterRef, beforeAssistant, target }) => {
          const token = localStorage.getItem("auth_token") ?? "";
          const headers = { Authorization: `Bearer ${token}` };
          let stable = 0;
          const deadline = Date.now() + 300000;
          while (Date.now() < deadline) {
            try {
              const [ovRes, chRes, snapRes] = await Promise.all([
                fetch(`/api/assistant/v2/books/${bookId}/overview`, { headers }),
                fetch(`/api/novels/${bookId}/chapters/${chapterRef}`, { headers }),
                fetch(
                  `/api/assistant/v2/books/${bookId}/threads/${encodeURIComponent("ch:og")}/snapshot`,
                  { headers },
                ),
              ]);
              if (ovRes.ok && chRes.ok && snapRes.ok) {
                const overview = (await ovRes.json()) as {
                  overview?: {
                    threads?: Array<{
                      thread_key: string;
                      active_run?: unknown;
                      pending_approval_count?: number;
                      pending_interaction_count?: number;
                    }>;
                  };
                };
                const detail = (await chRes.json()) as {
                  status?: string;
                  outline_status?: string;
                  word_target?: number | null;
                };
                const snap = (await snapRes.json()) as {
                  snapshot?: { messages?: Array<{ role: string }> };
                };
                const th = overview.overview?.threads?.find((t) => t.thread_key === "ch:og");
                const assistantMsgs = (snap.snapshot?.messages ?? []).filter(
                  (m) => m.role === "assistant",
                ).length;
                const isShown = (el: Element) => {
                  if (!(el instanceof HTMLElement)) return false;
                  const cs = getComputedStyle(el);
                  const r = el.getBoundingClientRect();
                  return cs.display !== "none" && cs.visibility !== "hidden" && r.width > 0 && r.height > 0;
                };
                const hasAdopt = [...document.querySelectorAll('[data-testid="chat-adopt"]')].some(isShown);
                const idle =
                  !!th &&
                  assistantMsgs > beforeAssistant &&
                  !th.active_run &&
                  (th.pending_approval_count ?? 0) === 0 &&
                  (th.pending_interaction_count ?? 0) === 0 &&
                  !hasAdopt &&
                  (detail.status === "confirmed" || detail.outline_status === "confirmed") &&
                  Number(detail.word_target) === target;
                stable = idle ? stable + 1 : 0;
                if (stable >= 3) return;
              }
            } catch {
              /* wait for model/write completion */
            }
            await new Promise((resolve) => setTimeout(resolve, 700));
          }
          throw new Error("等待助手确认章纲并写回 word_target 超时");
        },
        { bookId, chapterRef, beforeAssistant, target: Number(OUTLINE_TARGET_WORDS) },
      );
      const savedOutline = await getChapter(bookId, chapterRef);
      expect(savedOutline.status === "confirmed" || savedOutline.outline_status === "confirmed").toBe(true);
      requiredWords = savedOutline.word_target ?? 0;
      expect(requiredWords, "验收线必须从已保存的章纲配置动态读取").toBe(Number(OUTLINE_TARGET_WORDS));
      requiredFloor = Math.floor(requiredWords * 0.9);
      console.log(
        `[对话确认章纲/目标字数] status=${savedOutline.status ?? savedOutline.outline_status} word_target=${requiredWords} floor=${requiredFloor}`,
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
      counts.adopts = auto2.adopts;
      expect(counts.starts).toBeGreaterThanOrEqual(1);
      expect(detail.has_prose).toBe(true);
      expect(detail.word_target, "章纲目标字数应持久化为验收线").toBe(requiredWords);
      expect(detail.word_count ?? 0).toBeGreaterThanOrEqual(requiredFloor);
      expect((detail.prose ?? "").length).toBeGreaterThanOrEqual(requiredFloor);
      expect(detail.prose ?? "").toContain("陈默");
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

    await test.step("作家在正文页对话请求归档第一章，允许授权并等真实归档完成", async () => {
      const beforeSnap = await getSnapshot(bookId, "ch:prose");
      const beforeAssistant = beforeSnap.messages.filter((m) => m.role === "assistant").length;
      await chooseAssistantModel();
      await sendDockMessage(
        "第一章《钥匙里的争吵》的正文已经写完并保存。请帮我归档这一章；需要归档授权时给我授权卡。归档受理后请如实告诉我是否已归档、变化是否还在提取。",
      );
      await page.evaluate(
        async ({ bookId, chapterRef, beforeAssistant }) => {
          const token = localStorage.getItem("auth_token") ?? "";
          const headers = { Authorization: `Bearer ${token}` };
          let stable = 0;
          const deadline = Date.now() + 300000;
          while (Date.now() < deadline) {
            try {
              const [ovRes, chRes, snapRes] = await Promise.all([
                fetch(`/api/assistant/v2/books/${bookId}/overview`, { headers }),
                fetch(`/api/novels/${bookId}/chapters/${chapterRef}`, { headers }),
                fetch(
                  `/api/assistant/v2/books/${bookId}/threads/${encodeURIComponent("ch:prose")}/snapshot`,
                  { headers },
                ),
              ]);
              if (ovRes.ok && chRes.ok && snapRes.ok) {
                const overview = (await ovRes.json()) as {
                  overview?: {
                    threads?: Array<{
                      thread_key: string;
                      active_run?: unknown;
                      pending_approval_count?: number;
                      pending_interaction_count?: number;
                    }>;
                  };
                };
                const detail = (await chRes.json()) as { status?: string };
                const snap = (await snapRes.json()) as {
                  snapshot?: { messages?: Array<{ role: string }> };
                };
                const th = overview.overview?.threads?.find((t) => t.thread_key === "ch:prose");
                const assistantMsgs = (snap.snapshot?.messages ?? []).filter(
                  (m) => m.role === "assistant",
                ).length;
                const isShown = (el: Element) => {
                  if (!(el instanceof HTMLElement)) return false;
                  const cs = getComputedStyle(el);
                  const r = el.getBoundingClientRect();
                  return cs.display !== "none" && cs.visibility !== "hidden" && r.width > 0 && r.height > 0;
                };
                const hasAdopt = [...document.querySelectorAll('[data-testid="chat-adopt"]')].some(isShown);
                const hasQuestion = [...document.querySelectorAll('[data-testid="question-composer"]')].some(isShown);
                const idle =
                  !!th &&
                  assistantMsgs > beforeAssistant &&
                  !th.active_run &&
                  (th.pending_approval_count ?? 0) === 0 &&
                  (th.pending_interaction_count ?? 0) === 0 &&
                  !hasAdopt &&
                  !hasQuestion &&
                  detail.status === "archived";
                stable = idle ? stable + 1 : 0;
                if (stable >= 3) return;
              }
            } catch {
              /* wait for approval + background extraction */
            }
            await new Promise((resolve) => setTimeout(resolve, 800));
          }
          throw new Error("等待助手发起归档授权、授权允许并真正进入 archived 状态超时");
        },
        { bookId, chapterRef, beforeAssistant },
      );
      const archived = await getChapter(bookId, chapterRef);
      expect(archived.status).toBe("archived");
      expect(archived.has_prose).toBe(true);
      expect(archived.word_count ?? 0).toBeGreaterThanOrEqual(requiredFloor);
      expect(archived.prose ?? "").toContain("陈默");
      await expect(page.locator("body")).toContainText("已归档", { timeout: 30000 });
      const dossier = await apiGet<DossierDetail>(
        `/novels/${bookId}/chapters/${chapterRef}/dossier`,
      );
      console.log(
        `[对话归档真实完成] status=archived word_count=${archived.word_count} extraction=${dossier.extraction?.state ?? "none"} pending=${dossier.progress?.pending ?? 0} rows=${dossier.rows?.length ?? 0}`,
      );
    });

    await test.step("归档变化在设定/角色关系页签采纳并刷新验证归档持久化", async () => {
      const before = await apiGet<DossierDetail>(
        `/novels/${bookId}/chapters/${chapterRef}/dossier`,
      );
      const rows = before.rows ?? [];
      const pendingSettings = rows.filter(
        (r) =>
          ["settings", "items", "knowledge"].includes(r.domain) && r.status === "pending",
      ).length;
      if (pendingSettings > 0) {
        await page.getByRole("tab", { name: /^设定/ }).click();
        const acceptAll = page.getByTestId("changes-accept-all");
        await expect(acceptAll).toBeEnabled({ timeout: 30000 });
        await acceptAll.click();
        await expect
          .poll(
            async () =>
              (await apiGet<DossierDetail>(
                `/novels/${bookId}/chapters/${chapterRef}/dossier`,
              )).rows?.filter(
                (r) =>
                  ["settings", "items", "knowledge"].includes(r.domain) &&
                  r.status === "pending",
              ).length ?? 0,
            { timeout: 30000, message: "设定/物品/角色认知待确认条目应被全部采纳" },
          )
          .toBe(0);
      }
      const pendingRelations =
        rows.filter((r) => r.domain === "relations" && r.status === "pending").length;
      if (pendingRelations > 0) {
        await page.getByRole("tab", { name: /^角色关系/ }).click();
        const acceptRelations = page.getByRole("button", { name: /本域全采纳/ });
        await expect(acceptRelations).toBeEnabled({ timeout: 30000 });
        await acceptRelations.click();
        await expect
          .poll(
            async () =>
              (await apiGet<DossierDetail>(
                `/novels/${bookId}/chapters/${chapterRef}/dossier`,
              )).rows?.filter((r) => r.domain === "relations" && r.status === "pending")
                .length ?? 0,
            { timeout: 30000, message: "角色关系待确认条目应被本域全采纳" },
          )
          .toBe(0);
      }
      const after = await apiGet<DossierDetail>(
        `/novels/${bookId}/chapters/${chapterRef}/dossier`,
      );
      expect(after.archived).toBe(true);
      expect(after.rows ?? []).not.toContainEqual(
        expect.objectContaining({ status: "pending" }),
      );
      const auto3 = await readAutoStats();
      counts.adopts = auto3.adopts;
      counts.approvals = auto3.gates;
      counts.questions = auto3.questions;
      console.log(
        `[归档变化已确认] beforePending=${before.progress?.pending ?? 0} afterPending=${after.progress?.pending ?? 0} accepted=${after.progress?.accepted ?? 0} rejected=${after.progress?.rejected ?? 0} extraction=${after.extraction?.state ?? "none"}`,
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
      await expect(page.locator("body")).toContainText("已归档", { timeout: 20000 });
      const reloadedOutline = await getChapter(bookId, chapterRef);
      expect(reloadedOutline.status, "刷新后章节应仍为已归档").toBe("archived");
      expect(reloadedOutline.word_target, "刷新后章纲目标字数应保持不变").toBe(requiredWords);
      expect(reloadedOutline.word_count ?? 0).toBeGreaterThanOrEqual(requiredFloor);
      await expect
        .poll(async () => (await editor.innerText()).replace(/\s+/g, "").length, {
          timeout: 20000,
          message: "刷新后第一章正文应仍显示在正文编辑器且达到章纲达标下限",
        })
        .toBeGreaterThanOrEqual(requiredFloor);
      const rendered = await editor.innerText();
      expect(rendered).toContain("陈默");
      // 设定也必须是后端持久化而非仅本页内存：刷新后仍显示 6/6。
      await expect(page.locator("body")).toContainText("设定 6/6");
      const reloadedStatus = await getSettingsStatus(bookId);
      for (const key of ["genre", "synopsis", "world", "characters", "story-arc", "style"]) {
        expect(reloadedStatus[key], `刷新后设定项 ${key} 应仍为已确认`).toBe(true);
      }
      console.log(`[刷新后可见正文] renderedChars=${rendered.replace(/\s+/g, "").length} outlineTarget=${requiredWords} settings=6/6`);
    });

    await testInfo.attach("dialog-full-lifecycle-archived", {
      body: await page.screenshot({ fullPage: false }),
      contentType: "image/png",
    });
    console.log(
      [
        "[C端对话驱动全流程 PASS]",
        `bookId=${bookId}`,
        `title=${bookTitle}`,
        `chapterRef=${chapterRef}`,
        `outlineTarget=${requiredWords}`,
        `approvals=${counts.approvals}`,
        `questions=${counts.questions}`,
        `proseStarts=${counts.starts}`,
        `adopts=${counts.adopts}`,
      ].join(" "),
    );
  });
});
