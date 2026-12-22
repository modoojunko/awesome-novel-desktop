// chatRegistry——每页注册制单一事实源（c-writing-agent 批E）。
// 每页注册三要素：状态感知开场白（会话内首见该页投递一次）＋默认能力 chips＋
// 上下文注入。启动时校验：注册引用的能力 id 必须在 CHIPS 白名单内（fail loud——
// spec §每页注册制能力盘）。actions 映射由宿主（NovelWorkspace）注入既有写回链，
// 禁止新增写回路径（spec §生成类工具只产卡）。

import type { FeatureKey } from "@/lib/features";

export interface ChatChip {
  key: string;
  label: string;
  /** 点 chip 发进对话的指令（带上下文的指令进对话，不是直接执行） */
  command: string;
  /** 结构化触发参数（c-tool-flow 批2 tool_hint）：点击时随指令 prime 首步——
   *  flash 弱模型从话术猜参数不可靠（实锤 draft_worldbuilding 空参被校验打回） */
  args?: Record<string, unknown>;
  /** true＝不发 tool_hint：必填参数得靠模型按书情现想的工具（铺卷的 line、
   *  起名的 kind 等）——空参 prime 必被参数校验打回，白吃一步还产「参数不符
   *  合格式，未执行」错误卡（12-07 boss 实锤 draft_arc 缺 action）。 */
  no_prime?: boolean;
  /** 富交互入口（AiModal/抽卡/推演等既有弹窗）：点 chip 由宿主开弹窗，不发指令 */
  open?: string;
  /** 行级门控（features.ts key；无＝免费可用/读类） */
  feature?: FeatureKey;
  /** 前置条件不满足置灰＋hint（由宿主按页面状态计算） */
  disabled?: boolean;
  hint?: string;
}

export interface ChatPageScope {
  /** 与 novelStage.LandingView 同构（从宿主直接传） */
  view: import("@/lib/novelStage").LandingView;
  chapterRef: string | null;
  volumeSelId: string | null;
  /** 空书（零卷零章）判定——开场白据此换口吻 */
  emptyBook: boolean;
  /** 设定面板名（SettingsView 当前面板；advanced-settings 时有值） */
  settingPanel?: string;
  /** 章内页签键（ChapterWorkspace chTab：og|prose|settings|relations|hooks|actions|style；
   *  railData.tab 上抛——章级 chips 据此换装，原型 PAGES 每页一套的口径） */
  chapterTab?: string;
  /** 伏笔页签当前选中的条目（HooksLedgerPanel 上报）——hooks 页签的
   *  拟收束方案/查一致性 chips 据此带上 Agent 工具需要的选中伏笔参数。 */
  hooksSelection?: HooksSelection | null;
}

/** 当前选中的伏笔（与 HooksLedgerPanel selected 同形；只供 Agent 指令参数）。 */
export interface HooksSelection {
  id: string;
  code: string;
  description: string;
  type: string;
  priority: number;
  planned_chapter_id: string | null;
}

/** 伏笔 AI 固定指令（HooksLedgerPanel 空态按钮与 dock chips 共用一份文案）。 */
export const HOOKS_ASK_COMMANDS = {
  draft: "按我的简介＋题材＋世界，起草几条伏笔候选，配收束章。",
  audit: "扫一遍活跃伏笔和已写章纲，埋了没还的点名。",
} as const;

/** 选中伏笔 → hooks_payoff / hooks_check_one 的 tool_hint 参数（字段与后端工具一致）。 */
export function hooksSelectionArgs(
  hook: HooksSelection | null | undefined,
  action: "payoff" | "check",
): Record<string, unknown> | null {
  if (!hook) return null;
  const args: Record<string, unknown> = {
    hook_id: hook.id,
    description: hook.description,
    type: hook.type,
    priority: hook.priority,
    code: hook.code,
  };
  if (action === "payoff") {
    // 显式传 null 表示“清空计划收束章”，与“未提供该可选参数”区分开。
    args.planned_chapter_id = hook.planned_chapter_id;
  }
  return args;
}

export interface ChatPageRegistration {
  id: string;
  label: string;
  match(s: ChatPageScope): boolean;
  /** 开场白（状态感知）；null＝不开口 */
  greeting(s: ChatPageScope): string | null;
  chips(s: ChatPageScope): ChatChip[];
}

/** 一期 chips 白名单（与后端 TOOL_REGISTRY 对齐的对话入口子集；发散 MAX）。 */
// open 型 chip（宿主开既有弹窗/入口）与 command 型（agent 工具）同单源
const CHIP_KEYS = [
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
  "fill_gaps",
  "conflict_check",
  "renwei",
  "seam",
  "zhuque",
  "settings_og_fill",
  "simulate_plot",
  "draw_plot_cards",
  "review_cast",
  // 设定面板收编 chips（c-agent-panel-consolidate）：既有 16 行 keys 补登记＋新缺
  "settings_genre_core_promise",
  "settings_genre_forbidden_list",
  "settings_genre_cost_ratio",
  "settings_genre_battlefield",
  "settings_intro",
  "settings_hooks_draft",
  "settings_hooks_check",
  "hooks_payoff",
  "hooks_check_one",
  "draft_worldbuilding",
  "draft_character",
  // 文风面板（c-style-quant-retire-draft-style）：draft_style＝助手起草卡
  // （command 型）；style_kb_fill＝open 型知识库勾选卡
  "draft_style",
  "style_kb_fill",
] as const;

/** 正文生成编排形态（c-agent-dialog-prose）：true＝「生成正文」chip 发指令进
 *  对话框（agent 取材→方案卡）；false＝env 熔断（ASSISTANT_PROSE_FLOW=off）
 *  回退直开（确认弹窗→直接流式，规则选块旧路）。dock 挂载时按能力端点翻转。 */
let DIALOG_PROSE_ENABLED = true;
export function setDialogProseEnabled(v: boolean): void {
  DIALOG_PROSE_ENABLED = v;
}

const REGISTRATIONS: ChatPageRegistration[] = [
  {
    id: "workbench.volume",
    label: "工作台 · 卷纲",
    match: (s) => s.view === "workbench" && !s.chapterRef,
    greeting: (s) =>
      // 空书三段式（awesome-novel 引导口径：报状态→唯一下一步→触发方式）；
      // 非空卷维持单句开放式
      s.emptyBook
        ? "这本书正文还是空的：0 卷 0 章。第一步只有一件事——铺第一卷卷纲：点上面「铺这一卷」，或者直接说一句这一卷想讲什么；卷纲出来你过目，哪里不对直接说，没问题就接着拆章开写。"
        : "这一卷想从哪里开始、到哪里收住？给我一句话，我来铺结构。",
    chips: (s) => {
      // 铺这一卷不发 hint：draft_volume_expand 必填 line（这一卷的目标句），
      // chip 点下去没有这句话——得模型按设定现想（no_prime 口径，见 ChatChip）
      const all = [
        { key: "draft_volume_expand", label: "铺这一卷", command: "帮我铺这一卷的卷纲。", no_prime: true },
        { key: "draft_chapter_split", label: "拆下一章", command: "照卷纲拆下一章。" },
        { key: "check_consistency", label: "卷纲体检", command: "给这一卷做个体检。" },
      ];
      // 0 卷死路收窄（c-agent-plan-discipline）：拆下一章/卷纲体检在 0 卷下调用
      // 必报「还没有任何卷」——emptyBook 只留「铺这一卷」，铺出卷后恢复齐全
      return s.emptyBook ? all.slice(0, 1) : all;
    },
  },
  {
    id: "workbench.chapter",
    label: "工作台 · 章节",
    match: (s) => s.view === "workbench" && !!s.chapterRef,
    greeting: () => null, // 章级页签深 chips 批F-2b；此处保持安静不打断写作
    // 随章内页签换装（原型 PAGES 口径：每页一套；boss 指正 2026-11-15——曾 11 颗全堆一起）
    // og=章纲（规划/盘点类）｜prose=正文（写/检测类）｜其余页签按语义各取
    chips: (s) => {
      const byTab: Record<string, ChatChip[]> = {
        og: [
          { key: "draft_chapter_split", label: "拆下一章", command: "照卷纲拆下一章。" },
          // 章级注册只在 chapterRef 非空时命中——ref 直接随 hint 走（必填参数）
          { key: "draft_chapter_plot", label: "本章剧情", command: "给本章出三版剧情清单。", args: { chapter_ref: s.chapterRef ?? "" } },
          { key: "check_consistency", label: "体检", command: "给本章做一次体检。" },
          { key: "simulate_plot", label: "剧情推演", command: "给我这一章做剧情推演。" },
          { key: "draw_plot_cards", label: "剧情抽卡", command: "给我抽三张剧情提案卡。" },
          { key: "review_cast", label: "人物盘点", command: "给本章做一次人物盘点。" },
          { key: "settings_og_fill", label: "补全缺失", command: "帮我补全这一章章纲缺失的字段。" },
        ],
        prose: [
          // 生成正文（c-agent-dialog-prose）：对话框编排为主（agent 按剧情取材出
          // 方案卡）；env 熔断回退直开（宿主确认弹窗→直接流式）
          DIALOG_PROSE_ENABLED
            ? {
                key: "ai_write",
                label: "生成正文",
                command: "生成本章正文。",
                feature: "ai-generate",
                // no_prime 必须开：key 是旧直开入口名（保留 data-testid/白名单），
                // 后端没有 ai_write 工具。prime 会把 key 当 tool_hint 发出去 →
                // 首步域校验打回「不在本页签的流程里」，模型跟着复读（12-14 真机
                // 实锤：点「生成正文」得到一句拒绝，取材一步没走）。三段式首步
                // 读什么、怎么写查询词都由模型按本章素材现想，不发 hint。
                no_prime: true,
                hint: "我先按本章剧情取材、匹配文风条目，出方案卡给你过目后再生成",
              }
            : { key: "ai_write", label: "生成正文", command: "", open: "ai_write", feature: "ai-generate" },
          { key: "renwei", label: "人味检测", command: "", open: "renwei" },
          { key: "seam", label: "接上一章", command: "", open: "seam" },
          {
            key: "zhuque",
            label: "朱雀检测",
            command: "",
            open: "zhuque",
            feature: "ai-detect",
            hint: "整章送腾讯朱雀测 AI 味；Key 在「模型配置 → 朱雀」配置",
          },
        ],
        settings: [
          { key: "check_consistency", label: "体检", command: "给本章做一次体检。" },
          { key: "cast_review", label: "人物盘点", command: "", open: "cast_review" },
        ],
        relations: [{ key: "cast_review", label: "人物盘点", command: "", open: "cast_review" }],
        /* c-hooks-out-of-settings + c-retire-settings-ai-routes：伏笔 AI 四行全部落
           dock chips 进 Agent 对话（settings_hooks_draft / settings_hooks_check /
           hooks_payoff / hooks_check_one）。h2/h4 不自开旧 AiCardModal——选中条目
           由 HooksLedgerPanel 经 scope.hooksSelection 上报，chip 指令与 tool_hint
           带上当前选中伏笔（未选中置灰指路）。 */
        hooks: [
          { key: "check_consistency", label: "体检", command: "给本章做一次体检。" },
          { key: "settings_hooks_draft", label: "起草伏笔", command: HOOKS_ASK_COMMANDS.draft },
          { key: "settings_hooks_check", label: "埋坑体检", command: HOOKS_ASK_COMMANDS.audit },
          (() => {
            const hook = s.hooksSelection ?? null;
            return {
              key: "hooks_payoff",
              label: "拟收束方案",
              command: hook
                ? `对当前选中的伏笔 ${hook.code}「${hook.description}」拟一个收束方案。`
                : "对伏笔台账里选中的那条伏笔拟一个收束方案。",
              args: hooksSelectionArgs(hook, "payoff") ?? undefined,
              disabled: !hook,
              hint: hook ? undefined : "先在伏笔台账里选一条伏笔",
            };
          })(),
          (() => {
            const hook = s.hooksSelection ?? null;
            return {
              key: "hooks_check_one",
              label: "查一致性",
              command: hook
                ? `检查当前选中的伏笔 ${hook.code}「${hook.description}」与简介、题材、世界是否一致。`
                : "检查伏笔台账里选中的那条伏笔是否一致。",
              args: hooksSelectionArgs(hook, "check") ?? undefined,
              disabled: !hook,
              hint: hook ? undefined : "先在伏笔台账里选一条伏笔",
            };
          })(),
        ],
        actions: [],
      };
      return byTab[s.chapterTab ?? "og"] ?? byTab.og;
    },
  },
  {
    id: "archives.preview",
    label: "预览",
    match: (s) => s.view === "archives",
    greeting: () => null,
    chips: () => [
      { key: "kb_search", label: "查知识库", command: "在知识库里查一下相关的条目。" },
    ],
  },
  {
    id: "settings.default",
    label: "初始设定",
    match: (s) => s.view === "advanced-settings",
    greeting: () => null,
    // 设定卡收编（boss 拍板 2026-11-15）：16 行 AI 能力走 agent——chips 发
    // 自然语言，agent 识别调对应工具，产物卡回对话过目（写回走前端采纳）
    // c-agent-panel-consolidate：byPanel 上提为模块级 SETTINGS_PANEL_CHIPS 单一
    // 文案源——面板「让助手办」按钮从 settingsPanelCommand 读同一份，禁抄第二份
    chips: (s) =>
      SETTINGS_PANEL_CHIPS[s.settingPanel ?? ""] ?? SETTINGS_PANEL_CHIPS.default,
  },
];

/** 世界五格三字动宾标签（搭/立/标/列/钉——boss 拍板口径） */
const WORLD_CHIP_LABELS: Record<string, string> = {
  stage: "搭舞台", power: "立体系", cost: "标代价", factions: "列势力", constraints: "钉铁律",
};

/** 设定面板 chips 单一文案源（c-agent-panel-consolidate）：面板「让助手办」按钮
 *  与 dock chips 读同一份——按钮文案===chips 文案有钉子守着。 */
export const SETTINGS_PANEL_CHIPS: Record<string, ChatChip[]> = {
  genre: [
    { key: "settings_genre_core_promise", label: "出爽点", command: "给我几个「主要看什么」的核心看点候选。" },
    { key: "settings_genre_forbidden_list", label: "划红线", command: "这本书绝不出现什么？给我红线清单候选。" },
    { key: "settings_genre_cost_ratio", label: "掂掂代价", command: "主角得到好处要付多大代价？给吃苦指数建议。" },
    { key: "settings_genre_battlefield", label: "定对手", command: "全书主要斗的是什么？给对抗物候选。" },
  ],
  intro: [
    { key: "settings_intro", label: "起草简介", command: "按三问帮我起草简介，出三条候选。", args: { action: "draft" } },
  ],
  /* foreshadow 面板退役（c-hooks-out-of-settings）：起草伏笔/埋坑体检两 chip 迁章内
     hooks 页签组（见 workbench.chapter byTab.hooks）——维护口在写作台伏笔页签。 */
  arc: [
    { key: "draft_arc", label: "起草主线", command: "帮我起草主线。", args: { action: "draft" } },
    { key: "check_consistency", label: "主线自检", command: "做一次主线自检。" },
  ],
  world: (
    Object.entries({
      stage: "世界舞台", power: "力量体系", cost: "力量的代价",
      factions: "势力", constraints: "世界铁律",
    }) as Array<[string, string]>
  ).map(([key, label]) => ({
    key: "draft_worldbuilding",
    label: WORLD_CHIP_LABELS[key as string] ?? `起草${label}`,
    command: `帮我起草世界观的「${label}」要素候选。`,
    args: { topic: label },
  })),
  chars: [
    // 三颗都不发 hint：fields/premise/kind 要模型按现有角色和主线现想（no_prime）
    { key: "draft_character", label: "捏个角色", command: "按现有角色和主线，出一个新角色草案。", no_prime: true },
    { key: "diverge_character_group", label: "来群角色", command: "发散一群角色草案给我挑。", no_prime: true },
    { key: "draft_names", label: "起名字", command: "给我出几个角色名候选。", no_prime: true },
    { key: "check_consistency", label: "一致性体检", command: "做一次一致性体检。" },
  ],
  // 文风面板（c-style-quant-retire-draft-style）：蒸馏退役，两颗 chip＝文风仅有的
  // 两个 AI 来源——「起草文风」发指令进对话（draft_style 产物卡过目采纳），
  // 「按题材填文风」open 型开面板内知识库勾选卡（免费，不发指令）。
  style: [
    {
      key: "draft_style",
      label: "起草文风",
      command: "帮我起草全书文风。",
      feature: "settings-ai-fields",
    },
    { key: "style_kb_fill", label: "按题材填文风", command: "", open: "style_kb_fill" },
  ],
  default: [
    { key: "draft_arc", label: "起草主线", command: "帮我起草主线。", args: { action: "draft" } },
    { key: "check_consistency", label: "主线自检", command: "做一次主线自检。" },
  ],
};

/** 面板「让助手办」按钮的单一声源：从设定面板 chips 表读指令文案。 */
export function settingsPanelCommand(panel: string, key: string): string {
  const chips = SETTINGS_PANEL_CHIPS[panel] ?? [];
  return chips.find((c) => c.key === key)?.command ?? "";
}

/** 取当前页注册（按序首个 match；无匹配返回 null——宿主回落旧面板）。 */
export function matchRegistration(scope: ChatPageScope): ChatPageRegistration | null {
  for (const r of REGISTRATIONS) {
    if (r.match(scope)) return r;
  }
  return null;
}

/** 启动校验（fail loud）：chips 的 key 必须在白名单内——注册了工具清单外的能力即报错。
 *  章级注册按页签全组扫（chips 随章内页签换装，漏扫一签即漏检一签）；
 *  设定级注册按面板全组扫（c-agent-panel-consolidate：收编面板 chips 全量过闸——
 *  此前只扫 fallback，面板组 chips 逃在校验外）。 */
const CHAPTER_TAB_SWEEP = ["og", "prose", "settings", "relations", "hooks", "actions"]; // style 页签随章级文风影子退役
const SETTINGS_PANEL_SWEEP = ["genre", "intro", "arc", "world", "chars", "style", "default"];

export function validateRegistrations(regs: readonly ChatPageRegistration[] = REGISTRATIONS): void {
  for (const r of regs) {
    const scopes = (
      r.id === "workbench.chapter"
        ? CHAPTER_TAB_SWEEP
        : r.id === "settings.default"
          ? SETTINGS_PANEL_SWEEP
          : [undefined]
    ).map((v) => ({
      view: "workbench" as const,
      chapterRef: "vol-1-ch-1",
      volumeSelId: null,
      emptyBook: false,
      chapterTab: r.id === "workbench.chapter" ? v : undefined,
      settingPanel: r.id === "settings.default" ? v : undefined,
    }));
    for (const scope of scopes) {
    for (const chip of r.chips(scope)) {
      if (!(CHIP_KEYS as readonly string[]).includes(chip.key)) {
        throw new Error(`[chatRegistry] 页面 ${r.id} 注册了未登记的能力：${chip.key}`);
      }
      }
    }
  }
}

export function registrationsForTest(): readonly ChatPageRegistration[] {
  return REGISTRATIONS;
}

/** 会话线程键（每页签一个对话——boss 拍板 2026-11-15）：章内页签各一线程、
 *  设定面板各一线程、卷纲/预览各一线程；服务端按 (user, book, thread) 存。 */
export function threadKeyOf(s: ChatPageScope): string {
  if (s.view === "workbench") {
    return s.chapterRef ? `ch:${s.chapterTab ?? "og"}` : "vol";
  }
  if (s.view === "advanced-settings") {
    return `set:${s.settingPanel ?? "default"}`;
  }
  if (s.view === "archives") return "preview";
  return `v:${s.view}`;
}
