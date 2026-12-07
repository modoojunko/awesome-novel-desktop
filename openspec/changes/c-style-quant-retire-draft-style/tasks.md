# Tasks: 砍蒸馏量化参数＋agent 起草全书文风

## 1. 原型先行（用户可见改动）

- [x] 1.1 `prototypes/style-settings.html`：去页签条→单表单平铺；删例句组/量化列/蒸馏向导画布；右栏示意「起草文风＋按题材填文风」两颗 chip
- [x] 1.2 `ADJUSTMENTS.md`：登记页签退役、例句组移除、基线/蒸馏 CSS 词表移除映射

## 2. 后端拆除

- [x] 2.1 删 `settings/style_quant_router.py`、`settings/style_quant_model.py`、`write/style_shadow.py`＋`main.py` 注册行
- [x] 2.2 `ai_router.py`：删蒸馏 ops 段（@ai_feature("style-quant")）与 `/ai/style/{polish,check,fewshot-mine}`（@ai_feature("style-suggest")）；`FIELD_GENERATABLE` 注释更新
- [x] 2.3 `render.py`：删 `quant_section/_shadow_line/_tolerance_for`；`style_section` 保留（三区口径不变）
- [x] 2.4 `chapter_writer.py`：删 style_quant 加载/两处注入/影子覆盖块（:633/:820/:994-1000）/例句行（:637/:824）；ctx.style_shadow 装配留、消费删
- [x] 2.5 `write_block.py`：删 `_split_quantitative/_apply_quant_shadow`（量化条目恒走写法块）；相关调用点简化
- [x] 2.6 `kb/book_scope.py`：删合成基线（:345 段）——导入不再落 style-quant
- [x] 2.7 `auth_local/service.py` tier map 去 style-quant/style-suggest
- [x] 2.8 `style_model.py`：读写白名单去 `few_shot_examples`（传值忽略不报错）

## 3. 后端新增（draft_style）

- [x] 3.1 `assistant/tools_settings.py`：`draft_style` 卡工具（六组候选、有值不覆盖、settings_style 模板＋KB 文风桶取材、kind=card、settings-ai-fields 门）
- [x] 3.2 registry 契约钉＋护栏扫过闸（注册表零缺口/无 eval-exec）；`switch_tab`/`navigate` 页签枚举去 style

## 4. 前端拆除

- [x] 4.1 `StyleSettingForm.tsx`：页签条/蒸馏状态机/向导 JSX/quant-empty/quant-panel 整删；例句组删；runAi 收窄 kb；单表单文案；`applyAssistantField` 暴露
- [x] 4.2 删 `StylePasteModal.tsx`、`StyleShadowPane.tsx`；`ChapterWorkspace` 文风页签分支＋styleSuggestSignal 信号链删
- [x] 4.3 `chatRegistry.ts`：style 组=起草文风＋按题材填文风；CHIP_KEYS 增 draft_style 删 style_distill；CHAPTER_TAB_SWEEP 去 style
- [x] 4.4 `NovelWorkspace` onOpenAction 删 style_distill 分支；`Aui2Dock` featureEnabled 删 style-quant case；`features.ts` 去 style-quant/style-suggest
- [x] 4.5 `styleApi.ts`：styleQuantApi/styleAiApi/SAMPLE_*/BASELINE_ROWS/StyleQuant 系类型删；styleKbApi 保留
- [x] 4.6 禁用词折叠组 sum 文案改（去「蒸馏学到的词自动并入」）

## 5. 前端新增

- [x] 5.1 `SettingsView`：style visible 注册（panel==="style" 时，applier→styleFormRef.applyAssistantField）
- [x] 5.2 `Aui2Dock` 采纳链：style 后台写回（GET 现值—合并单字段—PUT；dirty 守卫提示不覆盖）

## 6. 测试

- [x] 6.1 后端：style_quant/render/write_block/kb_book_scope 系测试删改；draft_style 契约＋取材＋免例句＋有值不覆盖测试
- [x] 6.2 前端：删 distillReset/learn/fewShots/StylePasteModal 测试；改 rulesCap/kbFill/volumePlan×2/chatRegistry/stylePanel.dockChips；新增 visible 注册＋后台写回测试
- [x] 6.3 e2e：`style-quant.spec.ts` 删；`settings-forms.spec.ts` 徽标/页签断言改
- [x] 6.4 门禁：vitest 全量＋tsc＋ruff 全绿

## 7. prompts 仓（另仓）

- [x] 7.1 `publish.py` tier 目录：max 去 style-quant、pro 去 style-suggest（如在）；ops 表删 style_learn_extract/style_fewshot_mine；`settings_style` 模板保留

## 8. 收尾

- [x] 8.1 `openspec validate --specs` 过闸；归档流程随 PR
