# Design: 砍蒸馏量化参数＋agent 起草全书文风

## 拆除策略

**整拔、不留 deprecated 开关**：端点/页签/向导/影子一次删净（仓内先例：拆书合规闸、官方基线撤回都是硬删）。数据三处留存不读，无迁移脚本：

| 数据 | 口径 |
|---|---|
| `style-quant` KV（含 history/draft） | 留存不读；导出备份自然带走 |
| 章 `style_shadow` 列 | chapter-data spec 不动（数据面），功能面（渲染/拆影子）拔除 |
| 文风 KV `few_shot_examples` 存量值 | 读写边界白名单去键（传值忽略不报错），注入处删 |

## 后端

1. **删**：`settings/style_quant_router.py`、`settings/style_quant_model.py`、`write/style_shadow.py`；`main.py` 注册行；`ai_router.py` 蒸馏 ops（`@ai_feature("style-quant")` 段）与 `/ai/style/{polish,check,fewshot-mine}`（`@ai_feature("style-suggest")` 路由）。
2. **注入面**：`render.py` 删 `quant_section/_shadow_line/_tolerance_for`；`chapter_writer.py` 删 style_quant 加载、两处 quant 注入（:633/:820）、影子覆盖块（:994-1000）、`_few_shot_examples` 与例句行（:637/:824）；`chapter_writer:1201-1204` ctx.style_shadow 装配留（列数据面）但渲染消费删。
3. **写法块**：`write_block.py` 删 `_split_quantitative/_apply_quant_shadow`（量化 KB 条目恒留写法块——既有回退路径变常态）；`build_block_from_picks/prepare_write_block` 相应简化。
4. **kb 导入**：`kb/book_scope.py:345` 合成基线函数删（导入不再落 style-quant）。
5. **tier**：`auth_local/service.py` 能力 map 去 style-quant/style-suggest；`features.ts`（前端）两 key 删。
6. **增**：`draft_style` 卡工具落 `assistant/tools_settings.py`（`settings_intro` 同款壳）：取材=ctx 书情＋`tools_kb` 文风桶＋`style_gap`；模板 `load_prompt("settings_style")`；产六组（role/rules/craft/banned/tics/samples——**免例句**）；`kind="card"`、`feature_key="settings-ai-fields"`、授权梯度照 draft_worldbuilding；registry 元数据＋契约钉＋护栏扫（skill-closure 三钉：注册表零缺口/无 eval-exec/卡采纳走既有 visible 链）。

## 前端

1. **`StyleSettingForm.tsx`**（最大单体）：页签条与 quant 分支整删（含蒸馏状态机 826-1010、向导 JSX 1427-1730、quant-empty/quant-panel）；例句组删（`fewShots` state/ListEditor/payload/注册组）；`runAi` 收窄为 `kb` 一键（供 chip 派发）；表头文案改单表单口径；`useAssistantFieldFill` specs 去 fewShots；暴露 `applyAssistantField(field, value, meta)`（包装 `applyStylePatch`）供 visible 链。
2. **删文件**：`StylePasteModal.tsx`、`StyleShadowPane.tsx` 及各自测试。
3. **`ChapterWorkspace.tsx`**：chTab `style` 分支删（`StyleShadowPane` 挂载＋`styleSuggestSignal` 信号链），页签枚举/常量同步。
4. **chips 终态**（`chatRegistry.ts`）：`SETTINGS_PANEL_CHIPS.style = [起草文风(draft_style, settings-ai-fields), 按题材填文风(style_kb_fill)]`；CHIP_KEYS 增 `draft_style` 删 `style_kb_fill` 不动、`style_distill` 删；`CHAPTER_TAB_SWEEP` 去 `style`；`NovelWorkspace` onOpenAction 删 `style_distill` 分支（style_kb_fill 保留）；`Aui2Dock` featureEnabled 删 style-quant case。
5. **visible 注册**：`SettingsView` 照 intro/arc 先例注册 `visibleTarget(projectId,"settings","style",field)`（panel==="style" 时，applier 走 `styleFormRef.applyAssistantField`）；`Aui2Dock` 采纳链增 style 后台写回（读现值—合并单字段—PUT 整卡，GET-merge 防 1.x 整文件覆盖踩键；dirty 守卫沿用 settings 域口径）。
6. **tier 文案**：`UpgradeModal` 等升级面无 style-quant 引用（已核），只清 features key。

## draft_style 采纳链的取材细节

- 产物卡结构：六组候选（与 KB 勾选卡同构的过目形态，无逐条勾选——卡面整体采纳/关闭即弃，组内候选文本可先在卡上改再采纳）。
- 三区有值语义：卡上现值组标「保留现值」；采纳时空区填、有值区不覆盖（`applyStylePatch` 只带空区键）。
- 提示词：复用 `settings_style` 模板（premise/context 两参），context 注入 KB 文风桶条目与已填三区现值。

## 原型（原型先行）

- `prototypes/style-settings.html`：去页签条→单表单平铺；删例句组与量化列；右栏（AI 栏）示意两颗 chip；`ADJUSTMENTS.md` 登记移除映射。
- 章工作台「文风」页签删除在 workbench 原型如有对应画布同步；无画布则 ADJUSTMENTS 登记。

## 测试策略

- 后端：style_quant 系测试删；kb 导入合成基线断言改；写法块「量化条目不拆影子」断言改；render/chapter_writer 无 quant/例句断言；draft_style 新工具契约＋取材＋免例句测试。
- 前端：删 distillReset/learn/fewShots/StylePasteModal 测试；改 rulesCap/kbFill mock 行、volumePlan×2 features 枚举、chatRegistry/stylePanel.dockChips（改两颗 chip 断言＋draft_style 白名单）；新增 SettingsView styleAi→draft 卡派发与后台写回测试。
- e2e：`style-quant.spec.ts` 删；`settings-forms.spec` 徽标断言改；全量 vitest＋tsc＋ruff 门禁。

## prompts 仓（另仓小改）

- `publish.py`：tier 目录 max 行去 `style-quant`、pro 行去 `style-suggest`（如有）；ops 表删 `style_learn_extract/style_fewshot_mine`；`settings_style` 模板保留（draft_style 复用）。随下个提示词包发布走 tier-catalog 流程。
