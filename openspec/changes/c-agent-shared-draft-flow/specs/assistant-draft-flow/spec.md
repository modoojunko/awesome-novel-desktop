## Purpose

定义助手在任意页面“缺信息先问、拿到回答再起草、候选经作家过目采纳”的共享流程。域只提供声明式访谈规格与生成适配器；问题、等待、进度、artifact 与采纳交互均由共享层提供。

## ADDED Requirements

### Requirement: 声明式 DraftSpec 是访谈的唯一来源

每个可起草的域 SHALL 通过 `DraftSpec` 声明需要收集的槽位、问题/选项/多选/自定义、必填与跳过策略；SHALL NOT 由页面工具返回一段自由文本让模型转问作家。`DraftSpec` SHALL 转成 `UserQuestion` 并经现有 `agent_question_service.normalize_questions` 校验，问题文案、选项、推荐项和跳过策略 SHALL 同源。

#### Scenario: 简介缺回答时生成标准问题

- **WHEN** 作家要求起草简介且 `DraftSpec("settings.intro")` 的槽位尚未回答
- **THEN** 共享 Coordinator 创建包含 `protagonist/taste/musts` 槽位的 `UserQuestion`（均允许自定义与跳过），通过输入区上方 `QuestionComposer` dock 展示；助手 SHALL NOT 在普通回复中另行列出访谈文字

#### Scenario: 脚本迁移后无双重提问

- **WHEN** 域的 DraftAdapter 已注册且 `settings_intro` 兼容 alias 被调用
- **THEN** alias 与 `draft_field` 走同一个 Coordinator 和同一份 `DraftSpec`；不存在另一份 `_INTRO_INTERVIEW` 文案、另一个问题 ID 或另一个问题表

### Requirement: DraftCoordinator 在同一个 run 内等待回答并生成

共享 `DraftCoordinator` SHALL 在缺少必填回答时创建问题并阻塞当前工具调用，等待同一 run 的 `question_answer`；回答经 revision 校验后转成结构化 `inputs` 继续调用领域 `DraftAdapter.generate`。回答 SHALL NOT 通过 `submit_input` 另起用户消息或新 run；取消/停止/超时清理 SHALL 走现有 `question_service.cancel_pending_for_run` 与同一 run 的终态语义。

#### Scenario: 回答后同一工具调用继续

- **WHEN** 作家在 `QuestionComposer` 提交简介三问的回答
- **THEN** `question_answer` 命令写入答案并唤醒当前 run 的同一工具调用；`DraftAdapter.generate` 使用这些答案产出候选，不创建第二个用户消息或第二个 run

#### Scenario: 已有回答与跳过

- **WHEN** 模型在调用 `draft_field`/alias 时已带齐 answers，或作家点了跳过并符合 `skip_policy`
- **THEN** Coordinator 不创建问题，直接进入生成；`require_answers` 且被跳过时返回人话失败说明，不产出空候选

#### Scenario: 取消或 revision 冲突

- **WHEN** 用户在等待期间停止 run，或另一个窗口已先回答导致 revision 过期
- **THEN** 被取消的问题进入 `cancelled`，工具调用收口为停止而非继续生成；过期回答返回固定冲突错误并刷新最新问题状态，不重复提交

### Requirement: 领域只提供生成适配器，不拥有问答或采纳 UI

每个域 SHALL 注册一个 `DraftAdapter`，只包含领域 prompt/生成能力、结构化答案到 inputs 的映射、阶段文案与结果到标准 artifact 的转换。Adapter SHALL NOT 创建/等待 `agent_questions`、渲染问题组件、生成提问文本、写入 `chat-adopt` 按钮或直接调用采纳命令。共享 `ArtifactAdoptDock` SHALL 展示候选内容，并在采纳/先不采纳后沿用现有 artifact 状态机。

#### Scenario: 新域接入只注册契约

- **WHEN** 一个设定域接入共享起草流程
- **THEN** 只新增 `DraftSpec`、`DraftAdapter` 与注册项及测试；问题 UI、等待逻辑、artifact dock、采纳命令和事件协议均无需新增实现

#### Scenario: 候选采纳

- **WHEN** 生成的候选成为 `draft + adoptable` artifact
- **THEN** 它通过共享采纳 dock 展示完整内容；dock 展示期间不出现重复内联采纳卡；采纳后走向原 `adopt_artifact` 写入与 effect 刷新

### Requirement: 共享工具生命周期与进度连续可见（首反馈 P0）

共享工具层 SHALL 在 `tool.step_started` 时即显示运行中工具卡，目标是在下一次绘制（本地 p95 ≤ 1 秒）内让作家看到旋转指示与“正在执行…”/阶段文案，并保持至 `tool.step_finished`；工具执行期间的 durable 补取 SHALL 仅在 `tool.step_finished` 后进行，不得在 `tool.call` 提前 merge 导致 live candidate 或运行中工具卡被替换丢失。运行中阶段 SHALL 可显示真实阶段文案与已用时，不得显示没有节点支撑的假步数。`time_to_artifact` SHALL 仅作观测指标，SHALL NOT 作为判断首反馈是否卡死的条件。

#### Scenario: 10 秒生成期间不是空白

- **WHEN** `settings_intro` 的内层模型调用持续 10 秒
- **THEN** 工具调用一开始即在同一绘制周期出现运行中工具卡（旋转指示 + 阶段如“正在生成简介候选” + 已用时），持续显示到工具返回才原地更新为完成并产生 artifact；`time_to_artifact` 仍约 10 秒，但 `time_to_first_feedback` ≤ 1 秒，不存在无信息空窗

#### Scenario: 流式能力可用时展示中间内容

- **WHEN** 某个生成能力支持流式返回候选/阶段内容
- **THEN** 中间内容 SHALL 在同一共享运行中工具卡/artifact 展示，不能等到完整结果才出现第一份反馈；不支持流式的域至少展示运行中卡与阶段，不伪造内容或假进度

#### Scenario: 工具步骤完成后补 durable 叙述

- **WHEN** 一个工具步骤结束，前端收到 `tool.step_finished`
- **THEN** 协调器执行一次线程 snapshot merge，将工具调用前的 assistant tool_call 消息补为 durable；此前已显示的说明文字不消失，下一次 attempt 开始前保留为同一消息

#### Scenario: 不逐 token 重取

- **WHEN** 同一 run 的 follow 收到大量 `assistant.text`/`assistant.text_delta` 暂态帧
- **THEN** 不按每条帧重取 snapshot/overview；只在 `tool.step_finished` 等 durable 边界按需补一次线程 snapshot

### Requirement: 工具参数示例保持 JSON 类型

从 JSON Schema 派生的 `args_hint` SHALL 递归保持类型：数组为数组、对象为对象、整数/布尔为相应 JSON 值；SHALL NOT 将 schema 描述作为字符串写进数组/数字/布尔字段示例。native tools schema 与文本 args hint SHALL 对同一字段表达一致的形状。

#### Scenario: update_plan 不再首次先失败

- **WHEN** 模型读取 `update_plan` 的入参示例并首次调用
- **THEN** 示例中的 `items` 是对象数组（含 `title/status/id`）而不是字符串描述；模型首次调用即通过格式校验，不依赖错误返回后重试

#### Scenario: 其他数组字段

- **WHEN** 工具 schema 含 `questions`、`picks`、`candidates`、`fields` 数组/对象等属性
- **THEN** args hint 与 schema 类型一致；共享参数提示生成器的回归测试覆盖所有注册工具的数组/对象顶层与嵌套类型
