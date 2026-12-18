# Tasks: c-agent-shared-draft-flow

## 0. 已落在 v2 分支的共享前置（本轮变更的基础，不重复实现）

- [x] 共享 `ask_user_question` + `agent_questions` + `question_answer`/`question.changed` + `QuestionComposer` dock + snapshot 恢复（已有）。
- [x] 共享 `ArtifactAdoptDock` 复用问答 dock 外壳展示产物内容；pending artifact 内联卡隐藏、先不采纳/采纳后收敛（已有）。
- [x] 队列改为紧贴输入框的共享 compact dock；会话事件、工具卡、问题 dock 共用输入区上方栈层（已有）。
- [x] 工具入参示例从 schema 递归派生为类型正确的 JSON；`update_plan.items` 等数组不再被示例教成字符串（`19f22e45`）。
- [x] `tool.step_finished` 之后才补 durable snapshot merge；工具运行中保留 live candidate 与 running 工具卡（`4a3573d9`、`db44a34e`）。

## 1. 共享 Draft 契约

- [ ] 1.1 新增 `DraftSpec` / `DraftSlot` / `DraftOption` / `skip_policy` 的共享数据模块与纯函数 `spec_to_user_question(spec, ...)`；通过 `agent_question_service.normalize_questions` 校验，并有字段/选项/多选/自定义/1..8 题契约测试。
- [ ] 1.2 新增 `DraftAdapter` / `DraftResult` 协议和 `DRAFT_ADAPTERS` 注册表；规定 Adapter 不得创建问题/渲染 UI/发采纳命令，新增启动校验（未注册/重复 id/非法 spec fail loud）。
- [ ] 1.3 抽取 `agent_question_service.wait_for_answer(...)`（或共享 `QuestionRuntime`）供 `_ask_user_question` 与 `DraftCoordinator` 复用；保证取消、revision、hub 唤醒与 100ms poll 兜底只有一份实现，删除 executor 中重复等待循环。

## 2. 共享 DraftCoordinator 与工具面

- [ ] 2.1 实现 `DraftCoordinator`：缺失 required slots 时创建问题并阻塞在当前 run 的工具调用；回答转 `inputs` 后调用 `adapter.generate`；已有 answers/跳过/取消/revision 冲突按规格处理；生成失败回喂模型且不落 artifact。
- [ ] 2.2 新增共享模型工具入口 `draft_field(field, answers?, skipped?)`（schema 从注册表生成；包含 action 域需要的格式描述）；挂入 `assistant/scopes.py`、`assistant/agent_policy.py` 与 `tools.py` 的 boundary/catalog；旧 `settings_*`/`draft_*` alias 内部转发同一 Coordinator。
- [ ] 2.3 共享 `ToolResult`/artifact 归一：`DraftResult` → 既有 `tool.artifact` + artifact 状态机；摘要/Digest 由共享生成器决定，不再由各域重复实现卡面/摘要分流。
- [ ] 2.4 进度回调：`DraftCoordinator` 向共享工具生命周期发阶段（例如“正在生成简介候选”）与已用时；确认不引入假进度；前端 running 工具卡展示阶段，`tool.step_finished` 后补 snapshot、保留 live candidate。

## 3. 迁移：先简介试点，再其余域

- [ ] 3.1 **简介试点**：`settings.intro` DraftSpec（protagonist/taste/musts，均可跳过）+ Adapter 调 `intro_ai_action`；`_settings_intro` 缺回答不再返回 `_INTRO_INTERVIEW`，同一工具调用内走共享提问与生成；`settings_intro(no answers)` 兼容 alias 转发 Coordinator。
- [ ] 3.2 简介验收：全流程只有一个 run、无普通文本三问、问题 dock 被复用；回答提交后同一 run 产出 artifact；运行中工具卡持续可见并在步骤结束后 durable 文本不消失；跳过策略有测试（可跳过 → 用题材推导生成）。
- [ ] 3.3 题材：`settings.genre`（`settings_genre_pick` 与 `genre_*` 四问）迁入 Adapter/Spec；删除 `tools_settings.py` 中“先别调工具、直接问作家”分支；保留 `basis` 跳过语义。
- [ ] 3.4 世界观、角色、主线、文风、伏笔域的“先问/追问”分支迁入同一注册表；每域完成 Adapter 与 Spec 测试后才删旧分支；无页专属自由文本访谈。
- [ ] 3.5 清理 `scopes.py` 中各页 prompt 的“直接问作家再调工具”段落，统一改为共享纪律（缺信息由共享 Coordinator 问，不在对话里直接追问）；回归 prompt 快照/边界测试。
- [ ] 3.6 启动校验与旧别名：保证旧工具名/旧 answers 入参在灰度期可回退；迁移完成后删除旧内置访谈函数和死代码，grep 旧访谈文案零残留。

## 4. 共享 UI 与行为回归

- [ ] 4.1 **P0 首反馈验收**：测量 `assistant 工具调用 → tool.step_started → 运行中工具卡可见` 的时延（目标 p95 ≤ 1s），并断言阶段文案/已用时可见；`tool.step_started` → `tool.step_finished` 期间卡片不消失；`tool.call` 不触发 snapshot；`tool.step_finished` 后 merge snapshot 保留 durable 工具前叙述（manager 回归已覆盖基础时序，补阶段/计时 UI 验收）；`time_to_artifact` 仅记录、不作为卡死判定。
- [ ] 4.2 artifact dock：可采纳 draft 的内容在 dock 内完整可见（`CardBody`/`ProsePlanBody`）；原内联卡隐藏；采纳后回历史已采纳卡；先不采纳后下一条或内联按钮恢复；多 adoptable draft 时按序处理不重复。
- [ ] 4.3 问题 dock：简介问题字段 id/options/custom/skip 与共享 `QuestionComposer` 一致，刷新/重连恢复 pending；回答经 `question_answer` 回执，不出现普通用户消息气泡转场。
- [ ] 4.4 性能回归：不逐 token snapshot；问题/artifact dock 不因流式 token 重渲染；manager 300 条事件 snapshotCalls=0 保持；`tool.step_finished` 单次 merge。
- [ ] 4.5 清理/安全：新增共享问题继续进入 `agent_questions`，book/account/session cleanup 路径覆盖；取消/失败/超时的 pending 问题不残留。

## 5. 验收、文档与 PR

- [ ] 5.1 后端契约/适配器测试：`DraftSpec` 校验、`spec_to_user_question`、DraftCoordinator 单 run 阻塞/回答继续/跳过/取消/revision；新共享工具注册/策略/权限测试；domain alias 一致性测试。
- [ ] 5.2 前端/契约测试：`QuestionComposer`、`ArtifactAdoptDock`、tool 生命周期、live/durable 合并和 snapshot 时序回归；全量前端 `tsc` + `vitest` 通过。
- [ ] 5.3 端到端验收：设定页“帮我起草简介”只出现输入区上方问题 dock；答完后同一 run 继续生成；**首要验收：工具开始即出现 running 卡，10 秒等待期间阶段/已用时持续可见，不存在无信息空白**；生成后 artifact dock 内容可过目；采纳/先不采纳/刷新恢复均通过。
- [ ] 5.4 更新设计登记：`docs/design-c/prototypes/ADJUSTMENTS.md` 记录 running 工具卡阶段/耗时与 artifact dock 复用偏差（如有），截图证据；不新增未批准视觉部件。
- [ ] 5.5 提交并推送至 `c-agent-harness-v2`（PR #1214）：`c-agent-shared-draft-flow` change 文档随实现分批提交；无法一次完成的域列为后续检查项，不伪装为已完成；PR 说明引本 change。
