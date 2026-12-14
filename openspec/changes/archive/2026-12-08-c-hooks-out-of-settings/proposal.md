# Change: 伏笔整卡迁出设定域——开书不再填伏笔，维护口落写作台伏笔页签

## Why

伏笔是正文里长出来的东西，不是开书前能填出来的。现状设定完成度 7 项里第 07 项「伏笔管理」要求台账 ≥1 条非空描述（`workflow/readiness.py` `_check_hooks`），新书一个字没写就被催填一条凭空想出来的伏笔；而设定页伏笔卡又是唯一的手工维护口＋AI 四能力挂载点。归档侧的伏笔识别/对账/登记（c-hooks-advance-ledger，`archive/reconcile.py`）已上线，写作期注入源是台账真表本身、与条目是谁登记的无关——设定域入口对「识别→登记→注入→兑现→对账」闭环没有贡献，只对新书用户构成空转负担。

用户拍板（2026-12-08）：开书不填伏笔；伏笔卡整卡迁出设定页，维护能力搬进写作台伏笔页签。

## What Changes

- **BREAKING（对设定页）**：设定页「07 伏笔」整卡退役——readiness 判定集 7→6（题材/简介/世界/角色/主线/文风），`_check_hooks` checker 与「≥1 条非空」确认门禁退役，设定树节点/徽标/确认流/右栏 AI 栏/前进流中的伏笔全部摘除。
- 伏笔台账维护口整体迁入写作台：章内「伏笔」页签（HooksPane）在章内投影之上挂载「全书台账」维护区，承接原伏笔卡全部能力——条目级 CRUD、自动保存（字段级防抖＋串行队列）、ops token 撤销、右栏 AI 四行（起草/拟收束方案/埋坑体检/查一致性，AiCardModal 出卡）。
- 归档识别与登记、写作期活跃伏笔注入（≤8 条）、「该收了」判定、支线 ghost 回切、`#H-####` 编号不复用——全部不动。
- 助手口径同步：readiness 真值行「已填 N/7」随单一来源（READINESS_CHECKERS）自动变 N/6；`set:foreshadow` 页面字段写入口与设定页伏笔字段退役；`settings_hooks_draft/check` 两工具与 `read_settings(hooks)` 分区保留；设定纪律文案摘除伏笔步。
- 数据零迁移：`novel_hooks` 表与存量条目（含设定期登记的）原样保留，KV→真表迁移逻辑不变。

## Capabilities

### New Capabilities

（无——本 change 不引入新能力域。）

### Modified Capabilities

- `readiness`: hooks 从判定集与确认流退役，7→6；判定表单一来源收窄。
- `foreshadow-settings`: 面板挂载域从设定页迁至写作台伏笔页签；「确认门禁与内容有变降级」随设定确认流退役；CRUD/自动保存/撤销/AI 四行契约保持并新增维护区挂载要求。
- `creation-flow`: 设定页确认前进流与右栏 AI 栏清单摘除伏笔；「仅 7 项确认」计数改 6 项。

## Impact

- 后端（C端）：`workflow/readiness.py`（判定表摘 hooks）、`assistant/context.py`（N/7 自动 7→6，单一来源不改）、`assistant/page_schema.py`（`set:foreshadow` 退役）、`assistant/page_context.py`（foreshadow 设定字段源退役）、`assistant/scopes.py`（纪律文案）；`settings/hooks_*`、`archive/reconcile.py`、`write/chapter_writer.py`、`prompt/context`、`chapters/frontier.py` 不动。
- 前端：`SettingsView.tsx`（伏笔页签注册表与全部管线摘除）、`HooksSettingForm.tsx`（迁工作台，设定确认基线/徽标上报随确认流退役）、`HooksPane.tsx`（挂载维护区＋空态文案改指本页签）、`ChapterWorkspace.tsx`/`VolumeWorkspace.tsx`（挂载点）。
- 提示词包（awesome-novel-prompts 仓）：hooks_draft/audit/check/payoff 四提示词不动（能力核与端点保留）；`assistant_discipline.prompt` 如含设定页伏笔走查步需随批同步（单独 PR，不发版闸）。
- e2e/单测：`foreshadow-settings.spec.ts` 重挂载改写；`creation-flow`/`settings-forms`/`walkthrough-full`/`reconcile`/`chat-dock`/`workbench-features` 等口径更新；相关 vitest（storylineHooksAndLore、ogPaneHooks、workbenchExtras 等）。
- 设计（见 Design Impact）：C端用户可见改动，原型先行。

## Design Impact

- 受影响端：**C端**（S端不涉及，无共享段触碰）。
- 受影响屏/弹层清单：
  - 设定页：摘「07 伏笔」页签节点（左栏树、面板、脚部保存态槽位、空表 warnline、确认门禁预检）。
  - 工作台·章内·「伏笔」页签（HooksPane）：章内投影保留，其上挂载「全书台账」维护区＝原伏笔卡形态（内嵌子双栏：台账三分组＋伏笔卡），右栏 AI 四行随迁。
  - 右栏 AI 弹窗（AiCardModal）：随迁不改形。
  - 卷视图伏笔页签：保持只读投影（维护口只在章内页签，避免双活编辑器）。
- 对象状态（对照状态语言总表）：台账行三态点（活跃=warn／已收束=ok／废弃=muted）不变；「已确认／内容有变 · 待重新确认」系徽标随设定确认流退役，页签徽标收敛为「还没有伏笔（empty）／N 条待收束（warn）／全部收束（ok）」三态；「显示已废弃（N）」轻开关照旧。
- 共享段：不触碰（伏笔 UI 属业务层 L3；base.css 令牌与 pill/notice/sk/panel/f-err 家族零改动，免 design-cross）。
- 原型先行：**需要**——`prototypes/storyline.html`（伏笔页签长出维护区）＋`prototypes/foreshadow-settings.html`（登记退役/迁移说明）＋`ADJUSTMENTS.md` 逐处登记偏差；由实现侧自查产出（形态＝已上线卡的原样搬迁，无新组件词汇、无新档位）。
- 文案：遵循 design-language §13——「收束」维持唯一系统词；空态指引由「到设定·伏笔里登记第一条」改为本页签内指引；新增按钮词动词化（如「添加伏笔」「管理台账」口径沿用原卡）。
