# Change: 砍蒸馏量化参数＋agent 起草全书文风

## Why

量化基线（蒸馏）注入正文提示词后**没有任何回验闭环**——六行数字（对话占比/句长等）生成后从未被测过，LLM 对 token 级统计的控制也做不到，实际被忽略（≈装饰）。而拆书知识库的文风/文笔条目（定性手法＋示范段）才是 LLM 真正吃的杠杆。文风定位收窄为：**设定·文风＝全书文风基础（system 恒定层）；知识库场景文笔/笔法＝user 层章级取材**。同时新增 agent 起草能力补上「从书情起草文风」的入口（蒸馏 step4 文字层的转世，走产物卡而非向导）。

## What Changes

- **BREAKING** 移除文风蒸馏/量化参数全链：设定面板「量化参数」页签、蒸馏四步端点（step1-3/commit/samples/locks）、写章提示词量化基线注入、章级文风影子（`StyleShadowPane`＋章工作台「文风」页签）、知识库导入合成保守基线。已蒸馏存量书的基线**静默停止注入**，`style-quant` KV 与 `style_shadow` 列数据留存不迁移。
- **BREAKING** 例句字段（`few_shot_examples`）退役：唯一产线「例句提炼」本就是无入口死端点；few-shot 杠杆由示范段独占。存量值停止注入。
- 移除无入口死端点 `/ai/style/{polish,check,fewshot-mine}` 及其 `style-suggest` 权益 key；`style-quant` 权益 key 同步退役（features/tier 门禁/升级面全链）。
- 设定·文风页**去页签条**变单表单（文字文风全量平铺），页签徽标（未填/未改动/已自定义、未蒸馏/已蒸馏）退役。
- 新增 `draft_style` 卡工具（feature=settings-ai-fields）＋「起草文风」chip：AI 综合本书设定（题材/简介/世界/主线）＋知识库同题材文风文笔条目起草三区＋禁用词/句式/示范段候选，产物卡过目、采纳走既有 visible 写回链；原生 FC 免发提示词包（模板复用提示词仓 `settings_style`）。
- 文风面板 chips 终态＝**起草文风**（command，PRO）＋**按题材填文风**（open，免费）。
- 分层 SHALL 钉进 spec：设定文风注入 system 恒定层（逐章一致）；知识库场景文笔/笔法经写法块注入 user 层（逐章可变）。
- prompts 仓 tier 目录同步（max 行去 style-quant、pro 行去 style-suggest、ops 表清理）——另仓小改随本 change 列任务。

## Capabilities

### New Capabilities
- `style-draft`: AI agent 起草全书文风——draft_style 卡工具、「起草文风」chip、产物卡采纳链（visible 注册＋后台写回）。

### Modified Capabilities
- `style-quant`: 整 spec 退役（7 个 Requirement 全部 REMOVED）。
- `prose-writing`: system 恒定层清单去量化基线/文风例句；章级文风影子要求退役；钉分层 SHALL。
- `style-banned-words`: 「蒸馏并入文风词表」Requirement REMOVED。
- `style-samples`: 去例句并存口径（few_shot 退役）。
- `creation-flow`: 文风面板两页签→单表单；右栏 AI 能力行终态（起草文风/按题材填文风）。
- `prompt-crafting`: 素材包组装去量化基线段。
- `tier-access`: 端点门禁对拍守卫的 key 清单去 style-quant/style-suggest。
- `tier-gating`: Feature registry 去两 key 定义。
- `design-system`: 「设定页内页签与文风量化词表」收缩（基线/蒸馏 CSS 词表退役）。
- `knowledge-base`: 定题材导入不再合成量化基线。

## Impact

- 前端：`StyleSettingForm`（页签/向导/例句组）、`StylePasteModal`（删）、`StyleShadowPane`（删）、`ChapterWorkspace`（文风页签）、`chatRegistry`/`Aui2Dock`/`NovelWorkspace`（chips 与 open 接线）、`features.ts`（两 key）、`styleApi.ts`（quant/例句 API）。
- 后端：`style_quant_router`（删）、`ai_router`（蒸馏 ops＋style 三区 AI 路由删）、`render.quant_section`、`chapter_writer`（基线加载/注入/影子覆盖块）、`write/style_shadow`（删）、`write_block`（量化拆影子逻辑删，量化条目恒走写法块）、`style_quant_model`（删）、`kb/book_scope`（合成基线删）、`auth_local/service`（tier map）、assistant 注册表（＋draft_style）。
- e2e/单测：`style-quant.spec.ts` 删；`settings-forms.spec` 徽标断言改；单测删 4 改 6。
- prompts 仓：`publish.py` tier 目录与 ops 表。
- 数据：`style-quant` KV、章 `style_shadow` 列、`few_shot_examples` 存量值——留存不读、无迁移。

## Design Impact

- 受影响端：**C端 only**（S端 无文风功能）。
- 受影响屏/弹层：设定·文风页（去页签条/例句组、chips 终态）、写作工作台章内页签（「文风」页签删除）、dock chips 区、粘贴蒸馏弹窗（删）、蒸馏向导（删）。
- 对象状态：三态文字徽标与未蒸馏/已蒸馏徽标退役；无新增组件形态；语气词沿用 info/ok/warn/err。
- 两端共享段：不触碰（文风词表是 book.css 本地段，随 design-system delta 整段退役）。
- 原型先行：`prototypes/style-settings.html` 同步（去页签条/例句组/量化列）＋ `ADJUSTMENTS.md` 登记；由实现侧自查产出。
- 文案口径：按钮动词开头、无内部术语；「蒸馏学到的词自动并入」等失真文案随改。
