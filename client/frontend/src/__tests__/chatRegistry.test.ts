import { describe, expect, it } from "vitest";

import { SETTINGS_PANEL_CHIPS, matchRegistration, registrationsForTest, threadKeyOf, validateRegistrations, type ChatChip, type ChatPageRegistration, type ChatPageScope } from "@/lib/chatRegistry";

describe("chatRegistry 每页注册制", () => {
  it("工作台卷页命中 workbench.volume（卷页与书主页共用）", () => {
    expect(matchRegistration({ view: "workbench", chapterRef: null, volumeSelId: null, emptyBook: true })?.id).toBe(
      "workbench.volume",
    );
    expect(matchRegistration({ view: "workbench", chapterRef: null, volumeSelId: "v1", emptyBook: false })?.id).toBe(
      "workbench.volume",
    );
  });

  // c-agent-plan-discipline：0 卷死路收窄——拆下一章/卷纲体检在 0 卷下调用必报
  // 「还没有任何卷」，emptyBook 只留「铺这一卷」；铺出卷后恢复齐全
  it("0 卷空书卷页 chips 收窄为单一下一步（铺这一卷）", () => {
    const reg = matchRegistration({ view: "workbench", chapterRef: null, volumeSelId: null, emptyBook: true });
    const keys = (reg?.chips({ view: "workbench", chapterRef: null, volumeSelId: null, emptyBook: true }) ?? []).map(
      (c) => c.key,
    );
    expect(keys).toEqual(["draft_volume_expand"]);
    const full = matchRegistration({ view: "workbench", chapterRef: null, volumeSelId: null, emptyBook: false });
    const fullKeys = (full?.chips({ view: "workbench", chapterRef: null, volumeSelId: null, emptyBook: false }) ?? []).map(
      (c) => c.key,
    );
    expect(fullKeys).toEqual(["draft_volume_expand", "draft_chapter_split", "check_consistency"]);
  });

  it("空书开场白三段式（报状态→唯一下一步→触发方式）", () => {
    const reg = matchRegistration({ view: "workbench", chapterRef: null, volumeSelId: null, emptyBook: true });
    const greeting = reg?.greeting({ view: "workbench", chapterRef: null, volumeSelId: null, emptyBook: true }) ?? "";
    expect(greeting).toContain("0 卷 0 章");
    expect(greeting).toContain("铺第一卷卷纲");
    expect(greeting).toContain("铺这一卷");
    // 非空卷维持单句开放式
    const nonEmpty =
      matchRegistration({ view: "workbench", chapterRef: null, volumeSelId: null, emptyBook: false })?.greeting({
        view: "workbench",
        chapterRef: null,
        volumeSelId: null,
        emptyBook: false,
      }) ?? "";
    expect(nonEmpty).not.toContain("0 卷 0 章");
  });

  it("章级模式命中章级注册（批F-2 收编落地）", () => {
    expect(
      matchRegistration({ view: "workbench", chapterRef: "vol-1-ch-1", volumeSelId: null, emptyBook: false })?.id,
    ).toBe("workbench.chapter");
  });

  it("设定·角色面板走统一设定注册，使用角色专属 chips", () => {
    const scope: ChatPageScope = {
      view: "advanced-settings",
      chapterRef: null,
      volumeSelId: null,
      emptyBook: false,
      settingPanel: "chars",
    };
    const reg = matchRegistration(scope);
    expect(
      reg?.id,
    ).toBe("settings.default");
    expect(reg?.chips(scope).map((c) => c.key)).toEqual([
      "draft_character",
      "diverge_character_group",
      "draft_names",
      "check_consistency",
    ]);
    expect(
      matchRegistration({ view: "advanced-settings", chapterRef: null, volumeSelId: null, emptyBook: false, settingPanel: "genre" })
        ?.id,
    ).toBe("settings.default");
  });

  it("fail loud：注册了白名单外的能力即抛错", () => {
    // 现有注册全在白名单内——校验通过即绿；白名单外 key 会在 validate 抛错
    expect(() => validateRegistrations()).not.toThrow();
    // 跨页复用同一 chip 是设计内（draft_arc 多页共通）——只校验白名单覆盖
    const whitelist = [
      "draft_volume_expand",
      "draft_chapter_split",
      "draft_chapter_plot",
      "draft_arc",
      "check_consistency",
      "draft_names",
      "diverge_character_group",
      "diverge_plot_branches",
      "ai_write",
      "kb_search",
      "plot_draw",
      "cast_review",
      "simulate",
      "simulate_plot",
      "draw_plot_cards",
      "review_cast",
      "fill_gaps",
      "conflict_check",
      "renwei",
      "seam",
      "zhuque",
      "settings_og_fill",
      // c-hooks-out-of-settings：伏笔页签承接原设定面板两 chip（h1/h3 对话＋h2/h4 open）
      "settings_hooks_draft",
      "settings_hooks_check",
      "hooks_payoff",
      "hooks_check_one",
    ];
    const TABS = ["og", "prose", "settings", "relations", "hooks", "actions", "style"];
    for (const key of registrationsForTest().flatMap((r) =>
      TABS.flatMap((chapterTab) =>
        r.chips({
          view: "workbench",
          chapterRef: "vol-1-ch-1",
          volumeSelId: null,
          emptyBook: false,
          chapterTab,
        }).map((c) => c.key),
      ),
    )) {
      expect(whitelist).toContain(key);
    }
  });

  it("开场白状态感知：空书与有书不同口吻", () => {
    const reg = matchRegistration({ view: "workbench", chapterRef: null, volumeSelId: null, emptyBook: true })!;
    const emptyGreeting = reg.greeting({ view: "workbench", chapterRef: null, volumeSelId: null, emptyBook: true });
    const fullGreeting = reg.greeting({ view: "workbench", chapterRef: null, volumeSelId: "v1", emptyBook: false });
    expect(emptyGreeting).toContain("第一卷");
    expect(fullGreeting).not.toBe(emptyGreeting);
  });
});


describe("chatRegistry 补面（c-agent-decision-archive 覆盖债）", () => {
  const base = { chapterRef: null, volumeSelId: null, emptyBook: false };

  it("settings.chars：角色面板不再误用主线注册，使用 SETTINGS_PANEL_CHIPS.chars", () => {
    const scope = { view: "advanced-settings" as const, ...base, settingPanel: "chars" };
    const reg = matchRegistration(scope)!;
    expect(reg.id).toBe("settings.default");
    expect(reg.greeting(scope)).toBeNull();
    const keys = reg.chips(scope).map((c) => c.key);
    expect(keys).toEqual([
      "draft_character",
      "diverge_character_group",
      "draft_names",
      "check_consistency",
    ]);
    expect(keys).not.toContain("draft_arc");
  });

  it("archives.preview：预览页查知识库 chips；threadKeyOf=preview", () => {
    const scope = { view: "archives" as const, ...base };
    const reg = matchRegistration(scope)!;
    expect(reg.id).toBe("archives.preview");
    expect(reg.greeting(scope)).toBeNull();
    expect(reg.chips(scope).map((c) => c.key)).toContain("kb_search");
    expect(threadKeyOf(scope)).toBe("preview");
  });

  it("settings.default：按面板换装 chips（genre/其他面板）", () => {
    const scope = { view: "advanced-settings" as const, ...base, settingPanel: "genre" };
    const reg = matchRegistration(scope)!;
    const genreKeys = reg.chips(scope).map((c) => c.key);
    expect(genreKeys.length).toBeGreaterThan(0);
    const other = { view: "advanced-settings" as const, ...base, settingPanel: undefined };
    expect(reg.chips(other).length).toBeGreaterThan(0);
  });

  it("settings style 面板：文风自有 chips，不再回落主线默认组", () => {
    // 蒸馏退役后终态两颗（c-style-quant-retire-draft-style）：起草文风发指令进对话
    // （draft_style 产物卡），按题材填文风 open 型开面板内知识库勾选卡
    const scope = { view: "advanced-settings" as const, ...base, settingPanel: "style" };
    const reg = matchRegistration(scope)!;
    const chips = reg.chips(scope);
    expect(chips.map((c) => c.key)).toEqual(["draft_style", "style_kb_fill"]);
    expect(chips.find((c) => c.key === "draft_style")?.feature).toBe("settings-ai-fields");
    expect(chips.find((c) => c.key === "style_kb_fill")?.open).toBe("style_kb_fill");
    expect(chips.some((c) => c.key === "draft_arc")).toBe(false);
  });

  it("threadKeyOf 全视图映射（页签一线程口径）", () => {
    expect(threadKeyOf({ view: "workbench", chapterRef: "vol-1-ch-7", volumeSelId: null, emptyBook: false, chapterTab: "prose" })).toBe("ch:prose");
    expect(threadKeyOf({ view: "workbench", chapterRef: "vol-1-ch-7", volumeSelId: null, emptyBook: false })).toBe("ch:og");
    expect(threadKeyOf({ view: "workbench", chapterRef: null, volumeSelId: "v1", emptyBook: false })).toBe("vol");
    expect(threadKeyOf({ view: "advanced-settings", ...base, settingPanel: "chars" })).toBe("set:chars");
    expect(threadKeyOf({ view: "advanced-settings", ...base })).toBe("set:default");
    expect(threadKeyOf({ view: "archives", ...base })).toBe("preview");
    expect(threadKeyOf({ view: "unknown-view" as never, ...base })).toBe("v:unknown-view");
  });
});


describe("chatRegistry 兜底分支（同上补面）", () => {
  it("workbench.chapter 与 settings.default 的 greeting＝安静（null）", () => {
    const ch = { view: "workbench" as const, chapterRef: "vol-1-ch-1", volumeSelId: null, emptyBook: false, chapterTab: "og" };
    expect(matchRegistration(ch)!.greeting(ch)).toBeNull();
    const st = { view: "advanced-settings" as const, chapterRef: null, volumeSelId: null, emptyBook: false };
    expect(matchRegistration(st)!.greeting(st)).toBeNull();
  });

  it("无匹配视图 → matchRegistration 返回 null（宿主回落旧面板）", () => {
    expect(matchRegistration({ view: "unknown-view" as never, chapterRef: null, volumeSelId: null, emptyBook: false })).toBeNull();
  });

  it("validateRegistrations 负例：白名单外能力 fail loud（可注入注册表）", () => {
    const bad = [
      {
        id: "bad.page",
        label: "坏页面",
        match: () => true,
        greeting: () => null,
        chips: () => [{ key: "not_in_whitelist", label: "x", command: "" }],
      } as unknown as ChatPageRegistration,
    ];
    expect(() => validateRegistrations(bad)).toThrow(/未登记的能力/);
  });
});


// =========================================================================
// chips×工具必填参数护栏（12-07 boss 实锤：点「起草主线」chips 空参 prime，
// draft_arc 必填 action 被参数校验打回——白吃一步还产「参数不符合格式，未
// 执行」错误卡，随后模型才自救重调）。全量 command chips 对着必填表盘一遍：
// 要么 args 带齐必填参数，要么 no_prime（参数要模型按书情现想，不 prime）。
// ⚠ REQUIRED 表是后端 assistant/tools_*.py parameters.required 的镜像——
// 后端给工具加/改必填参数时必须同步这里，否则本护栏拦不住新漂移。
// =========================================================================
describe("chatRegistry chips×工具必填参数护栏", () => {
  const REQUIRED: Record<string, readonly string[]> = {
    draft_arc: ["action"],
    settings_intro: ["action"],
    draft_chapter_plot: ["chapter_ref"],
    draft_volume_expand: ["line"],
    diverge_character_group: ["premise"],
    draft_names: ["kind"],
    draft_character: ["fields"],
    draft_worldbuilding: ["topic"],
    draft_style: [], // 零参数——书情与知识库参考由核自取（免发提示词包）
    // 零必填工具——显式列出，防新 chip key 漏登记悄悄溜过
    check_consistency: [],
    draft_chapter_split: [],
    settings_og_fill: [],
    simulate_plot: [],
    draw_plot_cards: [],
    review_cast: [],
    kb_search: [],
    // ai_write 不是后端工具：dialog 编排形态下 key 只是旧直开入口名（保
    // data-testid），点 chip 不能 prime（no_prime 恒真，见下方专测）。
    ai_write: [],
    settings_genre_core_promise: [],
    settings_genre_forbidden_list: [],
    settings_genre_cost_ratio: [],
    settings_genre_battlefield: [],
    settings_hooks_draft: [],
    settings_hooks_check: [],
    // 选中的伏笔经 scope.hooksSelection 带齐（无选中→chip 置灰，不会 prime）
    hooks_payoff: ["hook_id", "description"],
    hooks_check_one: ["hook_id", "description"],
  };

  /** 全量收集 command 型 chip（open 型由宿主开弹窗，不走工具，跳过） */
  function allCommandChips(): Array<{ chip: ChatChip; from: string }> {
    const base = { chapterRef: null, volumeSelId: null, emptyBook: false };
    const scopes: Array<[string, ChatPageScope]> = [
      ["workbench.volume", { view: "workbench", ...base }],
      ["archives.preview", { view: "archives", ...base }],
      ["workbench.chapter/og", { view: "workbench", chapterRef: "vol-1-ch-1", volumeSelId: null, emptyBook: false, chapterTab: "og" }],
      ...(["prose", "settings", "style", "relations", "hooks", "actions"] as const).map(
        (t): [string, ChatPageScope] => [
          `workbench.chapter/${t}`,
          { view: "workbench", chapterRef: "vol-1-ch-1", volumeSelId: null, emptyBook: false, chapterTab: t },
        ],
      ),
      ...(["genre", "intro", "foreshadow", "arc", "world", "chars", "style", "unknown-panel"] as const).map(
        (p): [string, ChatPageScope] => [
          `advanced-settings/${p}`,
          { view: "advanced-settings", ...base, settingPanel: p },
        ],
      ),
    ];
    const out: Array<{ chip: ChatChip; from: string }> = [];
    for (const [from, scope] of scopes) {
      const reg = matchRegistration(scope);
      for (const chip of reg?.chips(scope) ?? []) {
        // disabled（如伏笔页未选条目）点击不会提交，不计入待 prime 的 command chip
        if (!chip.open && chip.command && !chip.disabled) out.push({ chip, from });
      }
    }
    // 面板按钮单一文案源（autoAsk 纯文本不发 hint）也盘一遍：同一份对象若被
    // 挪去当 dock chips，必填契约不能丢
    for (const [panel, chips] of Object.entries(SETTINGS_PANEL_CHIPS)) {
      for (const chip of chips) {
        if (!chip.open && chip.command) out.push({ chip, from: `panel:${panel}` });
      }
    }
    return out;
  }

  it("每颗 command chip：key 必须已登记；必填参数要么带齐要么 no_prime", () => {
    const chips = allCommandChips();
    expect(chips.length).toBeGreaterThan(10);
    for (const { chip, from } of chips) {
      const required = REQUIRED[chip.key];
      expect(required, `chip ${chip.key}（${from}）未登记进必填表——后端加了新工具/新 chip 要同步这张表`).toBeDefined();
      if (chip.no_prime) continue;
      for (const key of required) {
        expect(
          chip.args != null && key in chip.args,
          `chip ${chip.key}（${from}）缺必填参数 ${key}——空参 prime 会被校验打回产「参数不符合格式」错误卡`,
        ).toBe(true);
      }
    }
  });

  it("起草主线 chips 全带 action=draft；五颗现想型 chips 声明 no_prime", () => {
    const arcs = allCommandChips().filter(({ chip }) => chip.key === "draft_arc");
    expect(arcs.length).toBeGreaterThanOrEqual(2); // arc 面板＋default 面板
    for (const { chip, from } of arcs) {
      expect(chip.args, `draft_arc（${from}）`).toEqual({ action: "draft" });
    }
    const noPrime = allCommandChips().filter(({ chip }) => chip.no_prime).map(({ chip }) => chip.key);
    expect([...new Set(noPrime)].sort()).toEqual([
      "ai_write", // 生成正文（key 非后端工具，prime 必被域校验打回）
      "diverge_character_group", // d-i < d-r：字典序 diverge 在 draft 前
      "draft_character",
      "draft_names",
      "draft_volume_expand",
    ]);
  });

  it("生成正文 chip（dialog 形态）必须 no_prime：ai_write 不是后端工具", () => {
    // 12-14 真机实锤：点「生成正文」→ tool_hint 发 ai_write → 首步域校验
    // 打回「不在本页签的流程里」，模型复读拒绝话术、取材一步没走。
    const scope: ChatPageScope = {
      view: "workbench",
      chapterRef: "vol-1-ch-1",
      volumeSelId: null,
      emptyBook: false,
      chapterTab: "prose",
    };
    const chip = matchRegistration(scope)!.chips(scope).find((c) => c.key === "ai_write")!;
    expect(chip.command).toBe("生成本章正文。");
    expect(chip.no_prime).toBe(true);
    expect(chip.args).toBeUndefined();
  });
});

describe("chatRegistry 伏笔 AI 全走 Agent 指令（c-retire-settings-ai-routes）", () => {
  const hook = {
    id: "h1",
    code: "#H-0001",
    description: "谁在暗中跟着她",
    type: "mystery",
    priority: 1,
    planned_chapter_id: "c2",
  };
  const scope: ChatPageScope = {
    view: "workbench",
    chapterRef: "vol-1-ch-2",
    volumeSelId: null,
    emptyBook: false,
    chapterTab: "hooks",
    hooksSelection: hook,
  };

  it("起草/埋坑体检 chips 发 Agent 自然语言命令，不带旧 open 弹窗", () => {
    const chips = matchRegistration(scope)!.chips(scope);
    for (const key of ["settings_hooks_draft", "settings_hooks_check"]) {
      const chip = chips.find((c) => c.key === key)!;
      expect(chip.open).toBeUndefined();
      expect(chip.command.length).toBeGreaterThan(0);
      expect(chip.disabled).toBeFalsy();
    }
  });

  it("选中伏笔时：payoff 带齐六参（含 planned_chapter_id），check 带五参；发自然语言命令", () => {
    const chips = matchRegistration(scope)!.chips(scope);
    const payoff = chips.find((c) => c.key === "hooks_payoff")!;
    const check = chips.find((c) => c.key === "hooks_check_one")!;
    expect(payoff.open).toBeUndefined();
    expect(check.open).toBeUndefined();
    expect(payoff.disabled).toBeFalsy();
    expect(check.disabled).toBeFalsy();
    expect(payoff.command).toContain("谁在暗中跟着她");
    expect(check.command).toContain("谁在暗中跟着她");
    expect(payoff.args).toEqual({
      hook_id: "h1",
      description: "谁在暗中跟着她",
      type: "mystery",
      priority: 1,
      code: "#H-0001",
      planned_chapter_id: "c2",
    });
    expect(check.args).toEqual({
      hook_id: "h1",
      description: "谁在暗中跟着她",
      type: "mystery",
      priority: 1,
      code: "#H-0001",
    });
  });

  it("未选中伏笔：payoff/check 置灰指路，不发空参 prime", () => {
    const noSel: ChatPageScope = { ...scope, hooksSelection: null };
    const chips = matchRegistration(noSel)!.chips(noSel);
    for (const key of ["hooks_payoff", "hooks_check_one"]) {
      const chip = chips.find((c) => c.key === key)!;
      expect(chip.disabled).toBe(true);
      expect(chip.hint).toContain("先");
      expect(chip.args).toBeUndefined();
    }
  });

  it("未指定计划收束章：payoff 省略 nullable 字段，五参仍通过 prime", () => {
    const noPlanned: ChatPageScope = {
      ...scope,
      hooksSelection: { ...hook, planned_chapter_id: null },
    };
    const payoff = matchRegistration(noPlanned)!
      .chips(noPlanned)
      .find((c) => c.key === "hooks_payoff")!;
    expect(payoff.disabled).toBeFalsy();
    expect(payoff.args).toEqual({
      hook_id: "h1",
      description: "谁在暗中跟着她",
      type: "mystery",
      priority: 1,
      code: "#H-0001",
    });
    expect("planned_chapter_id" in (payoff.args ?? {})).toBe(false);
  });
});
