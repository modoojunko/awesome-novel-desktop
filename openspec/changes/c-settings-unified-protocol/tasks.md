# Tasks: c-settings-unified-protocol

> 范围：设定六页（题材、简介、世界、角色、主线、文风）统一助手协议收口。卷/章留在 `c-agent-shared-draft-flow` 第 7 节待办；本 change 不改卷/章。

## 0. 前置与原型核对

- [x] 0.1 原型先行核对：检查 `docs/design-c/prototypes/character-settings.html`、`book.html`、`style-settings.html`、`settings-done-entry.html` 中「从简介立主角」、六页 AI 入口/弹窗及**采纳后填入/选择的可见反映**；逐域登记采用既有填入/选中高亮动画或先更新原型/`ADJUSTMENTS.md`，再改实现；不得自造页面私有动画。
- [x] 0.2 记录本 change 与 `c-agent-shared-draft-flow`/PR #1214 的关系：引用既有共享内核，不重开卷/章范围；确认当前分支与基线测试通过。

## 1. DraftSpec / DraftAdapter 全覆盖（设定域）

- [x] 1.1 `DraftCoordinator`/`run_draft` 支持**零槽位 one-shot adapter**（不创建空问题 Dock，仍上报 adapter.stage 并调用 generate）；补单测覆盖无槽位不调用 `ask_user_question`、有槽位缺回答同一 run 阻塞、跳过/取消/必填补问语义不变。
- [x] 1.2 注册 `settings.world` adapter：缺 `topic` 时使用固定七选项 `DraftSpec`（`allow_custom=false`、`required`），`shape/current` 作为调用上下文传给 generate；删除 `tools.py:_draft_worldbuilding` 的内联 `DraftSpec/run_choice`。
- [x] 1.3 注册 `settings.arc`、`settings.style` 零槽位 adapter，以及题材四问 `settings.genre.core_promise` / `forbidden_list` / `cost_ratio` / `battlefield` 零槽位 adapter；工具只保留薄入口并转发已注册 adapter，不在工具函数内定义另一份 `DraftSpec`。
- [x] 1.4 更新 `scopes.py` 设置纪律为「调用对应薄工具/由共享问题面板收集」，不让模型自行询问应由 Spec 控制的槽位；补/更新 settings adapter registry、工具 scopes、无旧访谈文案回归。
- [x] 1.5 补 `draft_adapter_ids()`/重复注册/缺 adapter fail loud 契约测试，覆盖所有设定起草/四问/主线/文风入口；旧工具名与旧 answers 入参保持兼容并走同一 adapter。

## 2. 共享阶段进度补齐

- [x] 2.1 给设定域所有模型调用路径补 `report_tool_progress` 真实阶段：重点补简介 `check`、`diverge_character_group`、题材四问（已有通用阶段者确认在真实模型调用前）、世界/主线/文风/角色发散与命名；纯校验/纯读取不上报假阶段。
- [x] 2.2 补后端 fake ctx 阶段回调测试与前端 `tool.progress` → reducer → 运行中 live 工具卡阶段/已等秒数测试；确认进度帧不触发 snapshot 轮询或重复工具卡。

## 3. 统一采纳、写 effect 与撤销

- [x] 3.1 **文风写 effect**：新增 style effect 适配器（或接入既有统一 effect 体系）覆盖 role/rules/craft/banned_words/tic_patterns/style_samples，版本来自 style 存储实体；`_adopt_style` 改为 effect-aware 写链，记录 before/after/版本/run/tool_call/回执，写失败回滚；撤销校验版本和当前值，冲突拒绝覆盖并给出可读错误。
- [x] 3.2 **角色写 effect**：为角色新建/字段补格实现 `WriteEffectAdapter`（新建角色记录可撤销新建标识及快照；更新角色记录逐字段 before/after 与版本），`_adopt_character`、`draft_character` 草案和 bootstrap 草案统一经 effect-aware 写链与回执；撤销建卡/恢复旧值与版本冲突测试；移除返回 `effects: []` 的裸写路径。
- [x] 3.3 设定产物 classifier / adopt service 全覆盖测试：简介 `choice_adopt`、题材目录/四问、世界、主线、文风、角色草案/bootstrap 均进入 `adopt_artifact`（或确认动作桥接）并产生 effect；同一 artifact 重复采纳/冲突/stale 不重复写、不覆盖新改动。
- [x] 3.4 只读/发散产物边界：命名、人物发散、世界观体检等无写回目标的结果保持 `read_only` Dock，不伪造采纳按钮；若某域新增可采纳目标，必须走同一 artifact+effect 链并补测试。
- [x] 3.5 共享 Dock / presentation 语义：为新增设定 artifact payload 与 target 补齐 classifier、`artifact.target_key`、presentation 语义目标与可见填入；Dock 标题使用人话（不得显示 `style`/`story` 等内部键）；补 `Aui2DockSyncV2`/presentation 回归（展示时隐藏内联重复卡、采纳/先不采纳/刷新/stale 行为一致）。
- [x] 3.6 **全设定域采纳后填入/选择动画补齐**（服务端权威值 + `target_key` → presentation registry，逐域验收）：
  - [x] 3.6a 简介：选中候选的正文填进简介文本框并播放填入高亮；多候选仅采纳选中的那条。
  - [x] 3.6b 题材目录：大类/子类字段填入并呈现选择控件高亮；未涉及的字段不动。
  - [x] 3.6c 题材四问：爽点标签/主句填入并高亮；红线/战场按归一值追加或选中并高亮行；吃苦指数数值/滑杆和目标格响应。
  - [x] 3.6d 世界观：文本格填入高亮；历史/势力/铁律/细节条目格按合并结果追加/更新行并高亮新增/选中行；现实向开关如可采纳则同步开关反馈。
  - [x] 3.6e 角色：采纳草案/bootstrap 建卡或补格成功后，在角色列表选中新卡/受影响卡，右侧名字、别名、人设和 cells 填入/高亮。
  - [x] 3.6f 主线：draft 填全景+结局三问并高亮；calibrate 只填入被校准三问且保留全景；tone 只填基调；均按权威合并结果呈现。
  - [x] 3.6g 文风：三区填入高亮；禁用词/句式规则/示范段以追加方式进入列表并高亮新增项，保留作者原条目。
  - [x] 3.6h 防抖与失败边界：失败/拒绝/冲突/stale/先不采纳不播放、不污染页面；目标面板不可见时不伪造，保留服务端权威值和采纳 pending presentation，重新进入时补播一次且不重复。
  - [x] 3.6i 补 presentation/visibleRegistry/`Aui2Dock` 自动化测试（每域成功动画、失败不播放、隐藏后返回补播、页面 dirty 快照保护与撤销出口）。

## 4. 页面入口迁移与旧协议退役

- [x] 4.0 **双通道能力矩阵与防误删基线**：按题材、简介、世界、角色、主线、文风列出「人工 UI 控件/保存链 ↔ Agent 工具/确认动作」矩阵；标出 Agent 侧缺失的等价操作（至少核对主线/文风/角色的字段级写、角色建卡/补格、题材/世界人工选择）；先补人工通道回归测试证明现有直接编辑/选择/保存/手动建卡可用，后续改动不得移除人工控件或正常表单 REST 保存链。
- [x] 4.0a **补齐 Agent 等价操作**：为矩阵缺口补薄工具/写 effect（主线/文风/角色字段写入、角色建卡/补格等）并接 scope/tool contract；Agent 操作与人工 UI 使用同一能力核、校验、权限与持久化事实源，人工保存后 Agent 读最新值。
- [x] 4.0b **双通道并发与 dirty 保护**：人工未保存手改遇 Agent 采纳先快照并给载入草稿/撤销出口；Agent 草案遇人工改值/版本变化后 stale/冲突拒绝覆盖；助手运行、Dock 展示与采纳后人工表单/选择器/列表编辑/手动建卡均保持可用；补组件/状态测试。
- [x] 4.1 **从简介立主角迁入统一工具**：将 `settings/characters_ai.py` bootstrap 逻辑抽到共享能力核（端点/工具同核）；新增薄 Agent 工具包装 bootstrap 并返回标准可采纳草案 artifact；`CharacterManager` 按钮改为经 `onAskAssistant` 发指令，共享 `ArtifactAdoptDock` 确认建卡，采纳走 `adopt_artifact` + 角色 effect 写链；删除设置页直调 `charactersApi.bootstrapPreview/bootstrapDraft`。
- [x] 4.2 **移除六页旧 fallback/modal**：
  - `SettingsView.tsx`：删除 `introAi`/`adoptIntroSynopsis` 旧 `runAi` 路径、旧 `AiCardModal`/`runRequest`；
  - `StoryArcForm.tsx`：删除 `/settings/ai/arc/*` fallback 与旧 `AiCardModal`；
  - `WorldSettingPanel.tsx`：删除 `worldDraftTopic`/`checkFixAi` 等直调与旧报告弹窗 fallback；
  - `GenreSettingForm.tsx`：删除旧 `genreAi` fallback/旧弹窗状态；
  - `CharacterManager.tsx`：删除 bootstrap/draftAll/check 的旧直调与旧 `AiCardModal` 分支；
  - 六页 AI 触发统一经 `onAskAssistant`/chips；表单手动保存仍走既有正常 REST 端点。
- [x] 4.3 清理 `lib/ai.ts` 旧 AI helper（`introAi`、`adoptIntroSynopsis`、`genreAi`、`worldDraftTopic`、`worldConsistencyCheck`、`runArcAi` 等）与页面旧导入；`charactersApi` 中旧 bootstrap/draft-all AI helper 从设定页消费者移除。
- [x] 4.4 退役旧后端设定 AI 路由：`/settings/ai/intro/*`、`/ai/world/*`、`/ai/arc/*`、`/ai/{stype}/{field}`、`/ai/characters/*`（含 bootstrap/draft-all/check）等；优先删除，若兼容保留则明确版本、复用同核同 effect，并加测试断言六页无请求。保留正常人工表单读写端点。（旧路由按 v1 兼容窗口保留，新页面/网络回归零请求；见 `verification.md`）
- [x] 4.5 清理旧测试/更新新契约测试：替换依赖旧直连 helper 的测试；新增「点击六页 AI 触发不调用 `/settings/ai/*`」组件/网络层测试与角色按钮走 assistant 的回归。

## 5. 回归、真机验收与交付

- [x] 5.1 后端回归：至少 `test_agent_draft_flow.py`、`test_tool_contracts.py`、`test_tool_protocol.py`、`test_agent_adopt_artifact.py`、`test_agent_page_ops.py`、`test_page_scopes.py`、`test_draft_style_tool.py`、`test_draft_character.py`、`test_characters_api.py`、`test_agent_write_effects*`；新增 style/character effect、DraftAdapter 全表、进度与淘汰端点测试通过。
- [x] 5.2 前端与设计门禁：`tsc --noEmit`、`vitest` 覆盖 `chatRegistry`、`Aui2DockSyncV2`、`presentation`、`rewriteFlow`、设定六页组件与旧 helper 移除后的类型/行为；无旧 API 请求与旧弹窗渲染；按 `openspec/config.yaml` 执行 `npm run design:lint`、`npm run design:check`（不触共享段则注明单端判定依据），在完成记录中写明实际输出。
- [x] 5.3 真实 dev app 验收：六页（题材/简介/世界/角色/主线/文风）逐页检查 chips、每个 AI 入口进入统一工具卡/Dock，无旧 `AiCardModal` 残留；角色「从简介立主角」走对话和采纳 Dock，同时**人工直接编辑/选择/保存/确认/手动建卡与既有知识库人工勾选全部保持可用**；对每域分别验证人工操作与 Agent 操作可交替进行、共享最新事实源且未保存手改不被覆盖；**逐域确认采纳成功后页面有填入/选择动画（选中的候选/条目/角色卡可见高亮，文本/列表值实际更新，失败/冲突/先不采纳不播放，目标页不可见返回后补播）**；验证风格/角色/既有 setting 采纳的可见写回、刷新、撤销、版本冲突；无工具卡/思考卡重复、空回复、参数错误或资源错误；保留证据截图、动画见证与 run id。（真实 app 六页走查、真实主线运行与逐域组件/动画自动化证据见 `verification.md`）
- [x] 5.4 重新构建前端 + PyInstaller + dmg/sign/替换安装 dev app（打包前检查无活跃 run）；核对 `release.json` 指向本次提交并启动；提交并 push 到 `c-agent-harness-v2`（PR #1214），不 merge PR。
- [x] 5.5 更新文档与本 change 勾选：按实际完成项勾选；未完成项保留；与 `c-agent-shared-draft-flow` 共享内核任务关系在 PR 描述中说明；不改卷/章待办状态。
