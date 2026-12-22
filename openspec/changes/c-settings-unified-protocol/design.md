# Design: c-settings-unified-protocol

## Context

`c-agent-shared-draft-flow` 已提供：

- 共享 `DraftSpec` / `DraftAdapter` / `run_draft` / `ask_slots` / `run_choice`；
- `QuestionComposer` + `agent_questions` + 同一 run 等待；
- `report_tool_progress` + `tool.progress` + 运行中工具卡阶段/已等秒数；
- `ArtifactAdoptDock` 四模式 + `adopt_artifact`；
- `WriteEffectAdapter`、回执、版本保护撤销；
- 语义 `presentation` registry（`genre.` / `story.` / `world.` / `style` / `character:`）。

设定六页现状是「内核已有，域和页面未完全接上」。本设计只做设定域收口，不改共享内核的既有语义，也不将卷/章纳入本次施工。

## Target Flow

```
设定页可见入口 / chips
  → onAskAssistant（或 chip tool hint）
  → Agent 运行内调用领域薄工具
  → run_draft(registered DraftAdapter) ──缺回答──→ 共享 QuestionComposer（同 run）
  → 领域能力核（caps）生成
  → ToolResult card → 共享 artifact 状态机
  → 可采纳产物：ArtifactAdoptDock → adopt_artifact
  → WriteEffectAdapter / runtime 事务 / before-after / version / receipt
  → presentation registry → 页面可见填入
```

禁止出现：

- 页面组件直接调 `/settings/ai/*` 或 `charactersApi.bootstrap*` 等 AI 端点；
- 页面 `AiCardModal`/本地 `runRequest` 代替共享问题/采纳 Dock；
- 工具函数内以 `run_choice` / `run_draft` 临时拼出未注册的 `DraftSpec`；
- 采纳链绕过 `WriteEffectAdapter` 直接写 YAML/实体；
- 为了没有写回目标的只读/发散结果伪造「采纳」按钮。

## 双通道：人工直接操作 + Agent 操作

设定页同时支持两条一等通道，**任何收口都不能删掉人工操作，也不能只提供人工而缺少 Agent 操作**：

| 域 | 作家直接界面操作（必须保留） | Agent 操作（必须可替代同能力） |
|---|---|---|
| 题材 | 手选大类/子类、填主句/标签、勾选或新增禁忌/战场项、调吃苦指数、保存确认 | `read_page_fields`/`read_page_schema`、`settings_genre_pick`、`settings_genre_*`、`write_settings_field`、共享采纳 artifact |
| 简介 | 直接编辑文本框、保存、确认 | `settings_intro`（draft/check）、`write_settings_field(story.synopsis)`、shared choice adopt |
| 世界观 | 手改八格、现实向开关、增删改历史/势力/铁律/细节条目、保存确认 | `draft_worldbuilding`、`check_worldbuilding`、`lore_suggest`、`write_settings_field(world.*)`、shared world artifact |
| 角色 | 手动建主角/添加角色、选卡、编辑名字/人设/格位、删改、确认 | `draft_character`、新增 bootstrap 薄工具、角色写 effect 的等价建卡/补格工具、`read_settings(cast)`、shared confirm_action artifact |
| 主线 | 手填全景与结局三问、保存确认 | `draft_arc`（draft/calibrate/check/tone）、等价的字段/整卡写工具走 effect、shared adopt |
| 文风 | 直接编辑三区与禁用词/句式/示范段列表、保存确认、按题材知识库勾选人工采纳 | `draft_style`、等价的 style 字段写工具走 effect、shared style adopt；知识库勾选保持人工可用 |

双通道约束：

1. **同一能力、同一事实源**：人工 UI 与 Agent 调用映射同一服务端能力核/校验与持久化数据；任一通道保存后另一通道刷新读取最新已保存值，禁止页面私有副本状态成为第二事实源。
2. **人工入口不因 Agent 到场而消失**：助手运行中、采纳 Dock 打开时、Agent 采纳完成后，原表单字段、选择控件、列表编辑器、手动建卡/删除/确认按钮仍可用，不禁用、不替换成对话代理。
3. **Agent 操作不等于旧 AI 弹窗**：Agent 通过统一工具/命令与 effect/回执工作；旧页面 AI 弹窗/直调 `lib/ai.ts`、`charactersApi` bootstrap 等只保留为 retire 对象，人工表单的普通 REST 保存链保留。
4. **冲突/未保存保护双向生效**：作者手改处于 dirty 时，Agent 采纳写入先快照本地草稿并给「载入未保存草稿/撤销本次更新」，不静默覆盖；作者手改保存后，Agent 下一次读取/操作以最新服务端值为准；Agent 生成草案被页面手改后不能拿旧草稿静默覆盖（authoritative after / rev 校验）。
5. **表现一致**：人工操作走既有页面即时反馈；Agent 采纳走同一字段/控件视觉目标（填入/选择动画），不能用 Agent-only 的模态弹窗或纯文字回执代替页面选择态。

## DraftAdapter Coverage

注册表是唯一可发现入口。目标覆盖：

| Adapter id | 域 | Spec 形态 | 生成前澄清 |
|---|---|---|---|
| `settings.intro` | 简介 | 既有 `protagonist/taste/musts` 可跳过槽位 | 共享三问 Dock |
| `settings.genre` | 题材目录 | 既有 `story` 可跳过槽位 | 共享故事描述 Dock；跳过走 author |
| `settings.character` | 角色草案 | 既有 `name/gender_age/identity/relation/function/personality`，三项必填 | 必填补问一次；漏填可读失败 |
| `settings.world` | 世界观 | `topic` 固定七选项（必须，`allow_custom=false`） | 缺 topic 时共享单选 Dock；`shape/current` 作为调用上下文交给 generate，不进入问答槽位 |
| `settings.genre.core_promise` | 题材四问·爽点 | 零槽位 one-shot | 直接生成，不打开空问题 Dock |
| `settings.genre.forbidden_list` | 题材四问·红线 | 零槽位 one-shot | 同上 |
| `settings.genre.cost_ratio` | 题材四问·代价 | 零槽位 one-shot | 同上 |
| `settings.genre.battlefield` | 题材四问·斗什么 | 零槽位 one-shot | 同上 |
| `settings.arc` | 主线 | 零槽位 one-shot（`action=draft/calibrate/check/tone` 由工具调用上下文选择） | 直接生成/体检 |
| `settings.style` | 文风 | 零槽位 one-shot | 直接生成 |

落地约定：

- `DraftAdapter.generate` 保持「只拿结构化上下文、调用能力核/返回标准结果」；需要调用上下文（`shape/current/action`）时由薄工具封装请求上下文传入，禁止在工具函数内另定义 `DraftSpec`。
- `run_draft` 对零槽位 adapter 直接进入阶段上报与 generate，绝不调用 `ask_user_question([])`；`ask_slots` 继续只处理有槽位 Spec。
- 旧工具名保持兼容；旧 `settings_genre_*` / `draft_style` / `draft_arc` / `draft_worldbuilding` 仍是模型可见薄入口，只负责转发已注册 adapter。
- `scopes.py` 的设置纪律只保留「如何选择工具/如何跟作家说话」，不再承载可被 Spec 表达的槽位文案、选项或跳过策略。

## Stage Progress

所有会发模型请求的设定工具在调用能力核前调用 `report_tool_progress(ctx, "<真实阶段>…")`：

- 简介：draft 由 adapter.stage 上报「正在生成简介候选…」；check 新增「正在体检简介…」；
- 题材：目录匹配前的整理阶段沿用 adapter.stage；四问在生成前逐个上报当前字段阶段；
- 世界观：draft/check/lore-suggest 已上报；
- 角色：draft 由 adapter.stage；`diverge_character_group`/`draft_names` 补齐真实阶段；
- 主线：draft/calibrate/check/tone 统一「正在起草/校准/检查主线…」；
- 文风：已上报；
- 只做本地校验、纯读取、无模型调用的快速路径不上报假阶段。

阶段只消费既有 `tool.progress` transient 帧，不新增快照轮询或进度百分比。

## Adoption / Write Effect

### Setting adapter（已有）

简介 `story.synopsis`、题材目录 `genre.catalog` 与四问字段、世界八格、主线 `story.arc` 已走 `SettingEffectAdapter` + `write_settings_field_with_effect`。本 change 只补它们缺失的前端/页面路径与测试，不重写其写核。

### Style adapter（新增）

- 新增 `StyleEffectAdapter`（实体类型 `style`）或等价统一 effect 适配器；字段集合对齐现有 style 写核：`role`、`rules`、`craft`、`banned_words`、`tic_patterns`、`style_samples`。
- 采纳路径把 writer 放到与 `agent_write_effects`/回执同一事务：读取 `ProjectSetting("/style")` 当前版本与 before 快照，调用现有 `put_style`/`write_yaml_in_session` 语义但包裹为 effect-aware 写链；成功后记录 before/after、版本、run/tool_call、receipt message id；失败回滚业务写与 effect。
- 撤销校验当前 `style` 版本与字段值仍等于 after 后恢复 before，推进版本；版本/值冲突返回可读拒绝，不覆盖作者后来手改。保留现有 `style_draft` payload 归一（banned/tics/samples 与三区 keep 标记），不改变前端提交 shape。
- `_adopt_style` 不再直接写 YAML 或单独返回无 effect 的结果。

### Character adapter（新增）

- 角色草案 `draft_character`、bootstrap「从简介立主角」、角色补格/建卡采纳统一进入角色写 effect 链：
  - 新建角色：效果记录 `entity_type="character"`、新建标识/卡片快照；可撤销语义为版本保护地移除本次新建的卡（若已手工改动/被引用则拒绝并保留现场），或遵循 `character_service` 的真实删除/软删约束；
  - 更新既有角色字段：记录每个变更格 before/after 与版本；撤销校验版本和值仍等于 after 后按写核恢复 before，冲突拒绝。
- 采纳服务 `_adopt_character` 不再直接 `create_character` 后返回 `effects: []`；bootstrap 产物也经标准 artifact + 同一角色 effect adapter 写回，不能由页面直接 create+patch。
- 不改变角色确认门禁、revision、名称冲突校验；这些校验在 effect-aware 写事务内仍原样生效。

### Artifact 类型与只读边界

- 简介候选：`choice_adopt`，选择条 `choice_index` 后走 `adopt_artifact`；
- 题材目录/四问、世界观、主线、文风、角色草案、bootstrap 草案：`direct_adopt` 或 `confirm_action`（确认建卡/确认写入），由共享 Dock 展示；
- 命名/发散候选等没有可写目标的产物：只读结果（`read_only`），不伪造采纳按钮；若后续加分叉采纳目标，必须走同一 `adopt_artifact` + effect 协议；
- `artifact.target_key`（`genre.*` / `story.*` / `world.*` / `style` / `character:*` 等）与 `presentation` domain 统一；Dock 标题使用人话，禁止将内部 `stype`（如 `style`/`story`）直接显示为标题。

## Page Presentation After Adoption（填入/选择动画）

采纳命令成功（服务端写 + effect 落库）后，页面表现层 SHALL 依据服务端返回的语义目标/权威值与 effect after 值播放可见反馈，且**每个域都至少有一个填入或选择动画**：

| 域 | 语义 target / 入口 | 采纳成功后的页面动画 |
|---|---|---|
| 简介 | `story.synopsis`（`choice_adopt` 选中候选） | 选中的简介文本填入文本框并播放填入高亮/逐段显现；不是只更新 Dock |
| 题材目录 | `genre.catalog` | 大类/子类字段填入，并在题材面板对应选择控件上播放选中态高亮 |
| 题材四问 | `genre.core_promise` / `genre.forbidden_list` / `genre.cost_ratio` / `genre.battlefield` | 核心看点标签/主句填入高亮；红线/战场条目按服务端归一结果填入或追加并高亮选中行；吃苦指数填入数值/滑杆并闪烁目标控件 |
| 世界观 | `world.<topic>` | 文本格（世界舞台/力量体系/代价）填入高亮；条目格（历史/势力/铁律/细节）按合并后的权威值追加/更新条目行并高亮新增/选中行；`no_power` 若可采纳则切换开关并反馈 |
| 角色 | `character:draft` / bootstrap `character:<id>` / 补格 | 采纳建卡后把新卡/受影响卡在左侧角色列表选中，右侧详情填入名字、别名、人设与 cells，并高亮变化字段/卡行 |
| 主线 | `story.arc`（draft 全景/结局；calibrate 三问；tone 基调） | 全景与结局三问（画面/主角终态/读后感觉）按动作合并后填入并高亮；校准不洗掉未涉及的全景，tone 仅填基调 |
| 文风 | `style` | 三区（叙事身份/硬约束/描写手法）填入高亮；禁用词、句式规则、示范段追加到原列表并高亮新增项；保留既有条目不覆盖 |

落地约束：

- **只能采纳成功后播放**：`adopt_artifact` 命令成功且 artifact 状态转为 adopted 后才触发 presentation；授权拒绝、版本/值冲突、网络失败、stale artifact、先不采纳都不播放填入/选择动画，也不得把页面改成假成功值。
- **服务端权威值**：动画使用服务端返回/effect after 的权威值（同写链校验结果），不得用 Dock 的原始 payload 重新推算值导致页面与库不一致；presentation 映射由 `target_key` 决定，不在各页面组件里按 payload 形状分类。
- **采纳即呈现**：当前目标面板/字段在视图中时立即播放（渲染帧内目标可见即可）；页面组件通过既有 `visibleRegistry`/`useAssistantFieldFill` 记录本地 dirty 快照，采纳呈现不能静默覆盖作者未保存的手工修改，仍给“载入我的未保存草稿 / 撤销助手这次更新”出口。
- **隐藏面板不丢失**：采纳发生在目标面板未挂载/不可见时，不伪造动画；保留采纳回执/权威结果，重新进入目标面板后页面显示服务端权威值，并基于最近一次未消费的采纳结果补播一次填入/选择动画（可重复进入不重复播放，除非再次采纳）。
- **可观察验收钩子**：presentation 播放应能从 DOM/测试桩观察到目标字段值变化与选中/高亮状态（例如既有 `assistant-fill`/选中类、动画事件或 `presentation.play` 桩调用）；每个域至少覆盖一个正向采纳用例、一个失败/冲突不播放用例、一个先不采纳/刷新恢复保持状态用例。

对应实现边界：`presentation.ts` 增加/补齐这些语义目标的 presenter 与 value 归一；`NovelWorkspace` 注册的 stream ports 覆盖 `settings:*`、`world.*`、`story.*`、`genre.*`、`style`、`character:*`；`Aui2Dock` 只传语义目标与权威值，不内嵌逐页动画分支；页面表单只消费呈现，不自行写库。

## Page & Legacy Migration

### 角色页 bootstrap

现状：`CharacterManager` 的「从简介立主角」直接调 `charactersApi.bootstrapPreview/bootstrapDraft`，在本地 `AiCardModal` 里展示 draft，采纳后由前端 `charactersApi.create` + 单格 `patch`。

目标：

1. 将现有 `settings/characters_ai.py` 的 bootstrap 逻辑抽为可复用能力核（纯入参/结构化出参，模型调用与解析在核内），HTTP 端点与 Agent 工具同核。
2. 新增薄 Agent 工具（暂名 `settings_character_bootstrap`，最终名随工具注册表约定）返回标准 artifact（draft shape 包含 name/aliases/persona/cells/skipped；不带页面 UI 状态）。
3. `CharacterManager` 按钮改为 `onAskAssistant("从简介立主角……")` 或等价指令，经 Agent 工具生产 artifact；可采纳草案进入共享 `ArtifactAdoptDock` 的 `confirm_action`（确认建卡），采纳调用 `adopt_artifact` 走角色 effect adapter。
4. 删除/停用页面直连 `bootstrapPreview/bootstrapDraft` 路径与 `charactersApi` 里相应 AI helper；旧端点不再被当前设定页调用。

### 其他设定页旧直连清理

- `SettingsView.tsx`：移除 `introRef.current.runAi` 的旧 `introAi`/`adoptIntroSynopsis` 路径、旧 `AiCardModal` 和 `runRequest` fallback；所有简介 AI 通过 chips/ `onAskAssistant` 调用 Agent 工具。
- `StoryArcForm.tsx`：删除 `runRequest`/`runAi` 旧 `/settings/ai/arc/*` fallback 与旧 `AiCardModal`；`onAskAssistant` 为唯一入口。
- `WorldSettingPanel.tsx`：删除 `runRequest`/`checkFixAi` 等旧 `/settings/ai/world/*` 直调与旧报告弹窗 fallback；保留正常表单保存端点。
- `GenreSettingForm.tsx`：移除旧 `genreAi` fallback 与旧弹窗状态；保留 `onAskAssistant` 路径。
- `StyleSettingForm.tsx`：AI 起草入口继续通过 assistant tools（`draft_style`）与共享 Dock；知识库按题材填文风（非模型 AI 能力的既有勾选卡）可保留其面板交互，但若其采纳写入没有 effect/回执，按同一写回协议补 effect 或明确标为普通人工编辑并走人工保存。

### 后端旧接口与旧 helper

- `/api/novels/{id}/settings/ai/intro/{action}`、`/ai/intro/adopt`、`/ai/world/*`、`/ai/arc/{action}`、`/ai/{stype}/{field}`、`/ai/characters/*`、`/ai/hooks/*` 等旧路由在页面上不再有消费者后退出：
  - 首选直接删除/下线；若为兼容保留一版，必须复用同一能力核与同一 effect 写链，页面测试断言零请求，且不得恢复无 effect 的 adopt 行为；
  - `lib/ai.ts` 中 `introAi`/`adoptIntroSynopsis`/`genreAi`/`worldDraftTopic`/`worldConsistencyCheck`/`runArcAi` 等旧 helper 删除；
  - 兼容性说明写入 tasks/PR；旧历史消息/artifact 继续可读，不做数据破坏性迁移。

## Migration & Safety

- 旧 artifacts 的已有 `adopted` 状态不回滚；新采纳只走新 effect 链。
- `adopt_artifact` 的旧 artifact kind/payload 兼容只保留只读与既有历史展示，不再产生新无 effect 写回。
- 所有 effect 写事务与当前 `project.commit`/rpc 约束一致；写失败不保留半截业务写、不错误标记 artifact 已采纳。
- 版本/值冲突（包括风格 YAML 的 `ProjectSetting.version`、角色 `rev`/删除冲突）必须返回中文可读错误，保留作者新改动。
- 不触碰卷/章工具、卷/章页面和其既有待办；不改动 `assistant-draft-flow` 内核语义，不使现有通用测试回退。

## Verification Plan

1. 静态/契约：
   - `draft_adapter_ids()` 断言包含 `settings.intro`、`settings.genre`、`settings.character`、`settings.world`、`settings.style`、`settings.arc`、四个 `settings.genre.*`（或等价具名 id）；重复注册/未知 id fail loud。
   - 零槽位 adapter 不创建问题；有槽位 adapter 调用 `normalize_questions`，缺必填时仅补问一次后失败；跳过/取消仍走共享语义。
   - 六页所有可见 AI 控件/chips 的组件测试断言调用 `onAskAssistant`/assistant 入口，不调用 `lib/ai.ts` 旧 helper 或 `/settings/ai/*`。
2. 进度：
   - 每个模型调用型设定工具 fake ctx 断言阶段回调恰好在真实调用前上报；`reducer` transient 帧更新同一 live 工具节点，不触发 snapshot；
   - 简介 check、`diverge_character_group` 等补齐阶段。
3. 采纳/effect：
   - 新增 style/character effect adapter 的 before/after、版本推进、撤销成功、值/版本冲突拒绝、失败回滚测试；
   - 六种设定 artifact 的 classifier/dock mode、采纳走 `adopt_artifact`、无重复写回、刷新态与 stale 测试。
4. 真机：
   - 真实 dev app 打开六个设定面板：chips 正常、每个 AI 入口都能产生工具卡和 artifact Dock；不再出现旧 `AiCardModal` 或被拦截的 `/settings/ai/*` 请求；
   - 采纳、先不采纳、刷新/切页恢复、撤销/冲突（至少 style/character + 一个既有 setting effect）逐项验证；无工具卡三倍/思考卡重复、无空完成回复。
5. 收尾：
   - 构建前端、PyInstaller + dmg/sign/替换 dev app 前检查无活跃 run；安装后 `release.json` 指向本次提交；
   - 全相关测试与 `tsc --noEmit` 通过，提交并 push 到 `c-agent-harness-v2`（PR #1214），不 merge PR；
   - 完成后回填本 change 的 tasks 勾选与证据；未完成项保持未勾选。
