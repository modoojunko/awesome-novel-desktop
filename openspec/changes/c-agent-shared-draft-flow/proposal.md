# Proposal: c-agent-shared-draft-flow

## Why

设定页实机走查发现“先问再起草”仍按页面各写一套，没有复用 v2 已经拥有的共享问答/产物基础设施：

- `settings_intro` 没拿到回答时返回 `_INTRO_INTERVIEW` 文案，助手再用普通聊天文字问三问；作答变成一条新的用户消息并另起一轮 run，随后才调用 `settings_intro(answers=...)`。
- `settings_intro` 内部再同步调用 `intro_ai_action` 生成候选；一次实测该内层调用耗时 10.1 秒。当前共享工具生命周期没有及时展示可识别“正在生成”的阶段，内层调用期间用户只能等结果卡。
- 题材、世界观、角色、主线等域同样分别维护“先问作家”“缺项追问”的脚本；共享的 `ask_user_question`、`QuestionComposer`、持久问题表、产物采纳 dock 只覆盖了部分路径，页面专属工具仍可绕过它们。
- 具体到本轮工具卡：早期在 `tool.call` 补 durable snapshot 会把 tool_call 消息提前对上，丢掉 live 过程卡；改成 `tool.step_finished` 后才保留运行中工具卡。但这仍是局部时序修复，不能解决“页面各写一套提问/生成流程”的结构问题。

结果就是：同一个“缺少信息 → 问作家 → 生成候选 → 作家过目采纳”流程，在不同页面走不同的 run 数、不同的提问 UI、不同的进度可见性，体感卡顿且无法统一验收。

## 首要目标：先消灭“空白等待”，不是压缩模型生成时间

这次 change 的 P0 目标只有一个：**用户发出/回答后，界面立刻有可信的状态反馈，不能在没有信息的空窗里等 10 秒**。内层模型生成候选的 10 秒仍可能发生，它是模型推理时间，不作为本 change 的硬性压缩目标；目标是这 10 秒里始终能看到“正在生成/正在执行”的共享工具卡、阶段文案和已用时，并在能力支持时展示流式中间结果。

验收以首反馈时延为准：

- 助手发出工具调用后，`tool.step_started` 到达即出现运行中工具卡（同一帧/下一次绘制，目标 p95 ≤ 1 秒），卡片有运行中旋转指示和“正在执行…”/领域阶段文案；
- 生成期间卡片不消失；`tool.step_finished` 后原地转为结果状态；
- 结果卡出现的时间（`time_to_artifact`）单独记录，不作为“是否卡死”的判断依据；
- 如果某个生成能力接入流式输出，中间内容必须在同一张运行中卡/artifact 里实时展示，不能只等完整结果。

## What Changes

- 新增 `assistant-draft-flow` 共享能力：以 `DraftSpec` 声明一个域的访谈槽位、问题选项、跳过策略和回答映射；页面只注册 `DraftAdapter`（领域 prompt/生成器/artifact 形状），不再自行写访谈文案或另起一条问答流程。
- 新增共享 `DraftCoordinator`：缺信息时通过 `agent_questions` + `ask_user_question` 同一套问题服务创建问题，阻塞等待同一个 run 的 `question_answer`；回答直接变成结构化 `inputs`，再调用领域生成器，不再用一条新用户消息和额外 run 来中转。
- 共享问答 UI 仍是 `QuestionComposer`/`question.changed`/snapshot 恢复；共享产物交互仍是 `ArtifactAdoptDock`（采纳面板承载完整内容、隐藏重复内联卡，采纳或先不采纳后收敛）。领域适配器不直接操作问题 dock 或采纳按钮。
- 共享工具生命周期保留 live 运行中工具卡：`tool.step_started` 到 `tool.step_finished` 期间不提前用 durable snapshot 替换 live candidate；步骤结束后才 merge，避免“工具 10 秒但界面空白”。共享进度 SHALL 立刻显示运行中状态、阶段和已用时；可选流式能力在同一卡片展示中间内容；不能让每个域自造进度协议。
- 统一工具入参示例从 JSON Schema 派生为类型正确的 JSON（数组即数组、对象即对象）；模型不再因示例把 `items` 写成字符串而首次调用必败再重试。
- 迁移旧域：简介、题材、世界观、角色、主线、文风等域注册到同一 DraftAdapter 表；旧工具名/入参作为兼容 alias，随后删除 `_INTRO_INTERVIEW`、`_settings_genre_pick` 的“先别调工具、直接问作家”等页面专属访谈分支。历史 pending 问题与事件/快照继续兼容。

## MVP 后的统一收口（本 change 继续承接）

简介试点（共享问题面板 + 同 run 生成）、题材选择、创建角色、运行中工具已等计时、简介多候选输入区 Dock 已作为 MVP 落地。剩余页面问题不再拆成一批互不相关的小 change，而由本 change 按四类共性统一收口：

1. **问/等内核**：把 `run_draft` 中的建题、等待、答案归一化、必填补问、跳过/取消策抽取为 `ask_slots`，向上提供 `run_draft`（收集后生成）与 `run_choice`（固定选择后继续）；域工具保留自己的名字，只做薄壳，不再新增平行的 `draft_field` 大工具。
2. **两类提问来源**：固定业务决策（正文重写/续写/补结尾、改字数、卷纲入口分叉、结局确认等）由工具侧声明选项后走共享内核，不靠模型自由发挥；根据材料临场判断的开放追问（章纲补剧情、逐卷冲突等）改为调用已有 `ask_user_question`，统一由 `QuestionComposer` 展示并阻塞同一 run，不再在普通回复里写字问。
3. **长耗时进度**：在共享工具生命周期增加阶段进度通道（如“正在生成简介候选…”），运行中工具卡显示真实阶段 + 已等秒数；不伪造百分比，不逐 token 拉快照，阶段由领域生成器通过共享回调上报。
4. **产物停靠契约**：把当前按简介特判的采纳 Dock 收敛为通用产物 Dock 模型（直接采纳 / 候选选择 / 确认动作 / 只读报告），待作家决定的产物一律停靠输入框上方，展示期间对话中间不重复出卡；简介多候选是其第一个 `choose_adopt` 实例。

实现仍落当前 `c-agent-harness-v2` 分支，随 PR #1214 分批提交；不另开重复 change、不另起分叉 PR，不自动 merge PR。

## Capabilities

### New Capabilities

- `assistant-draft-flow`: 共享的“澄清 → 起草 → 过目采纳”流程：声明式访谈规格、单 run 持久问题、共享进度与 artifact 契约、领域适配器注册和旧域迁移规则。

### Modified Capabilities

- 无。复用 `assistant-client-sync` 的线程队列/命令/快照语义、`assistant-conversation-timeline` 的过程节点契约和既有 `assistant-chat-ui` 卡面；不重定义 ChatAnywhere 或鉴权/写入语义。

## Design Impact

- **受影响端**：C 端。
- **受影响屏/弹层**：AI 助手输入区上方的 `QuestionComposer` 问答 dock、`ArtifactAdoptDock` 采纳 dock、工具过程卡（运行中/完成/失败及阶段耗时）；设定页各字段与写作/卷纲工作台的“让助手起草”入口共用同一流程。不新增独立屏。
- **对象状态**：沿用现有 `pending/answered/skipped/cancelled`、`running/done/failed` 与产物 `draft/adopted/stale` 状态；仅增加共享进度展示（阶段文案 + 已用时），不新增语气词或胶囊形态。
- **是否触碰两端共享段**：否；不改 `base.css` 令牌或共享组件类，不触 S 端。
- **原型先行**：沿用已批准的 `docs/design-c/prototypes/ask-user-question/` 问答面板与现有工具卡/采纳 dock 视觉，不新增视觉族；实现前只需补充“运行中工具卡阶段/耗时”走查截图和 `ADJUSTMENTS.md` 登记（如产生偏差）。设计工件由实现侧自查。

## Impact

- **后端**：`assistant/tools_settings.py`、`tools_cards.py`、`tools.py`、`agent_loop_executor.py`、`agent_question_service.py`、`agent_sync_command_router.py`、`agent_command_service.py`、`agent_snapshot_service.py`；新增共享 DraftAdapter 注册表与 `DraftCoordinator`；旧页面工具的 interview 分支和 prompt 文本在迁移完成后删除。
- **前端**：`assistantSync/assistantSyncManager.ts`（共享 tool 生命周期/快照时序）、`conversationAssembler.ts`（live/durable 工具节点与消息合并）、`QuestionComposer.tsx`、`Aui2Dock.tsx`、`userQuestions.ts`；当前 `ArtifactAdoptDock`/`QuestionComposer` 继续复用，不新增第二套 widget。
- **数据**：继续复用 `agent_questions`、`agent_events.question.changed`、`question_answer`、artifact 与 `tool.artifact`；不新增问答表。领域适配器不写入独立问题状态。
- **测试**：新增契约测试（`DraftSpec` → `UserQuestion` → answers、跳过、取消、revision 冲突）、共享 coordinator 单测（单 run 阻塞与恢复）、工具卡 live→durable 时序回归、领域 adapter 迁移对照、无旧访谈文案的 prompt 回归；现有问答/采纳/队列/快照全量测试保持通过。
- **不触**：S 端、支付/权益、模型 provider 实现、正文流式生成解析算法；图片/长文模型流式本身不在本 change 范围。
