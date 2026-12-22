# 设定六页双通道能力矩阵（c-settings-unified-protocol）

> 人工链与 Agent 链共用同一服务端事实源（`project_settings` / `story.yaml` / `characters`）。
> Agent 写入一律经共享工具 + approval 确认 + WriteEffectAdapter，页面保留人工控件与正常 REST 保存链。

| 面板 | 人工直接操作（保留） | 人工保存链 | Agent 等价操作 | 共享事实源 / effect |
| --- | --- | --- | --- | --- |
| 题材 | 题材大类/子类选择、自定义禁区、口味标签、吃苦滑杆、战场勾选 | `PUT /novels/{id}/settings/genre`；确认状态 | `settings_genre_pick`、题材四问 `settings_genre_*`、`write_settings_field(stype=genre, field=core_promise/forbidden_list/cost_ratio/battlefield/catalog)` | `genre` ProjectSetting + `genre.*` write effect；配置写入走同一 `apply_setting_write` 核 |
| 简介 | 文本框直接编辑、恢复原文、保存/确认 | `PUT /novels/{id}/story` | `settings_intro(action=draft/introspect/fill/polish)` + `adopt_artifact`（`story.synopsis`，choice 索引） | `story` ProjectSetting + `story.synopsis` write effect；采纳后 `useAssistantFieldFill` 权威填入/高亮 |
| 世界 | 五格文本、现实向开关、历史/势力/铁律/细节行增删改 | `PUT /novels/{id}/settings/world` | `draft_worldbuilding`（七选项 `settings.world` DraftSpec）、`check_worldbuilding`、`write_settings_field(stype=world, field=stage/power/cost/history/factions/constraints/extra/no_power)`、`write_lore` 相关工具 | `world` ProjectSetting + `world.*` write effect；条目格按合并结果呈现 |
| 角色 | 添加角色、手动建主角/配角、逐格编辑、关系编辑、删除/合并/撤销、批量导入、挑原型 | `POST/PATCH/DELETE /novels/{id}/characters/*`；`PUT` 单格/改名/关系 | `draft_character`、`diverge_character_group`、`settings_character_bootstrap`、`write_character_fields`（字段/档案格/认知格） | `characters` 表（rev 乐观锁）+ `character` write effect（建卡 `__created__` / 逐格字段） |
| 主线 | 全景 textarea、结局三问、基调输入、保存/确认 | `PUT /novels/{id}/story/arc` | `draft_arc(action=draft/calibrate/check/tone)`、`write_story_arc` | `story.story_arc` + `story.arc` write effect；draft 覆盖全景+三问，calibrate 只三问，tone 只基调 |
| 文风 | 三区文本/列表编辑、硬约束/手法/禁用词/句式/示范段增删、按题材从知识库人工勾选 | `PUT /novels/{id}/settings/style`；人工知识库勾选走 `styleKbApi`/`adoptStyleKb` 既有链 | `draft_style`、`write_style_fields`、`kb_search_craft` 等知识库工具 | `style` ProjectSetting + `style` write effect（role/rules/craft/banned_words/tic_patterns/style_samples）；追加列表保留原条目 |

## 本次核对确认补齐的缺口

- 主线/文风/角色字段级 Agent 写：新增 `write_story_arc`、`write_style_fields`、`write_character_fields`，接入 approval policy、scope `set:`、tool contract 与 effect/回执。
- 角色建卡/补格：新增 `settings_character_bootstrap` 工具，与旧 HTTP 端点共用 `bootstrap_protagonist_core`，产物经 `adopt_artifact` 与 `CharacterEffectAdapter` 落卡/补格。
- 人工保存后读最新值：`write_*` 与 `apply_setting_write` 在每次写前读取当前 ProjectSetting/Character/Story 现值，重新校验版本与字段；人工保存推进 version/rev 后旧 artifact 的 target_version 自然 stale。
- 旧页面 AI 直调/弹窗：六个组件均已删除旧 `introAi/genreAi/worldDraftTopic/worldConsistencyCheck/api.runArcAi/bootstrap*/draftAll*/aiCheck` 调用与旧 `AiCardModal` 分支；人工 REST 保存链未删。

## 基线回归

- 人工表单/选择/保存/手动建卡/挑原型/批量导入：`GenreSettingForm.test.tsx`、`WorldSettingPanel.test.tsx`、`StoryArcForm.test.tsx`、`CharacterManager.*.test.tsx`、`introPanel.guide.test.tsx`、`introSynopsisAdopt.test.tsx`。
- 双通道分派与旧路径退出：`introSynopsisAdopt.test.tsx`、`StoryArcForm.test.tsx`、`WorldSettingPanel.test.tsx`、`GenreSettingForm.test.tsx`、`CharacterManager.adopt.test.tsx`、`CharacterManager.bootstrap.test.tsx`。

## 原型与动画判定（0.1）与共享内核关系（0.2）

- 核对 `docs/design-c/prototypes/character-settings.html`、`book.html`、`style-settings.html`、`settings-done-entry.html`：原型仍保留旧 AI 卡说明，但页面实现自 `c-agent-visible-page-fill` 起已统一使用共享 `useAssistantFieldFill` / `presentation registry` 的逐字填入、条目追加和选中高亮（`book.html` 文件头也注明章纲/卷纲填充过程态见 `ai-fill-process.html`，静态基线不重复动画实现）。
- 本次没有新增页面私有 CSS 动画或 `AiCardModal` 视觉；六个设定面板继续注册语义 `visibleTarget`，`NovelWorkspace.createPresentationRegistry` 只把服务端已采纳的 `target_key` 分派到这些既有 presenter；新增隐藏页 pending 队列只在目标页面重新可见时补播一次。因此不修改共享设计原型/`ADJUSTMENTS.md`，按共享表现层单端判定。
- 本 change 与 `c-agent-shared-draft-flow` / PR #1214 的关系：只复用并补齐共享 `DraftCoordinator`/零槽位 one-shot、`ArtifactAdoptDock`、`adopt_artifact`、`WriteEffectAdapter`、`presentation registry` 与工具协议；设定域新增 `settings.world/arc/style/character.bootstrap/genre.*` adapter、style/character effect 与页面旧 AI 清退；**不改卷/章共享内核任务与勾选状态**。PR #1214 描述已补充该范围说明。
