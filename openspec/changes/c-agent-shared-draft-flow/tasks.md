# Tasks: c-agent-shared-draft-flow

## 0. 已落在 v2 分支的共享前置（本轮变更的基础，不重复实现）

- [x] 共享 `ask_user_question` + `agent_questions` + `question_answer`/`question.changed` + `QuestionComposer` dock + snapshot 恢复（已有）。
- [x] 共享 `ArtifactAdoptDock` 复用问答 dock 外壳展示产物内容；pending artifact 内联卡隐藏、先不采纳/采纳后收敛（已有）。
- [x] 队列改为紧贴输入框的共享 compact dock；会话事件、工具卡、问题 dock 共用输入区上方栈层（已有）。
- [x] 工具入参示例从 schema 递归派生为类型正确的 JSON；`update_plan.items` 等数组不再被示例教成字符串（`19f22e45`）。
- [x] `tool.step_finished` 之后才补 durable snapshot merge；工具运行中保留 live candidate 与 running 工具卡（`4a3573d9`、`db44a34e`）。

## 1. 共享 Draft 契约

- [x] 1.1 新增 `DraftSpec` / `DraftSlot` / `DraftOption` / `skip_policy` 共享数据模块与 `to_questions` 转换；由 `run_draft` 经 `agent_question_service.normalize_questions` 校验；`test_agent_draft_flow` 覆盖回答映射/跳过/取消/自定义。
- [ ] 1.2 新增 `DraftAdapter` / `DraftResult` 协议和 `DRAFT_ADAPTERS` 注册表；规定 Adapter 不得创建问题/渲染 UI/发采纳命令，新增启动校验（未注册/重复 id/非法 spec fail loud）。
- [x] 1.3 `DraftCoordinator` 复用 executor 注入的 `runtime_ask_user_question` 回调；`_ask_user_question` 返回 `meta.user_question` 结构化答案，取消/revision/hub 唤醒仍只有原一份实现。

## 2. 共享 DraftCoordinator 与工具面

- [x] 2.1 实现 `DraftCoordinator`（`draft_flow.run_draft`）：缺回答时经 `runtime_ask_user_question` 创建问题并阻塞；回答转 slot → text 后调 `adapter.generate`；已有 answers/跳过/取消按规格处理（revision 由问题命令既有实现保障）。
- [x] 2.2（方案修订）不新增 `draft_field` 泛化模型工具：保留各域既有工具名作为薄入口并在内部转发共享 Coordinator，避免重复工具面与模型选错；统一收口见 §6.1。
- [ ] 2.3 共享 `ToolResult`/artifact 归一：`DraftResult` → 既有 `tool.artifact` + artifact 状态机；摘要/Digest 由共享生成器决定，不再由各域重复实现卡面/摘要分流。
- [ ] 2.4 进度回调：`DraftCoordinator` 向共享工具生命周期发阶段（例如“正在生成简介候选”）与已用时；确认不引入假进度；前端 running 工具卡展示阶段，`tool.step_finished` 后补 snapshot、保留 live candidate。

## 3. 迁移：先简介试点，再其余域

- [x] 3.1 **简介试点**：`settings.intro` DraftSpec（protagonist/taste/musts，均可跳过）+ Adapter 调 `intro_ai_action`；`_settings_intro` 缺回答不再返回 `_INTRO_INTERVIEW`，同一工具调用内经 `run_draft` 走共享提问与生成；tool description 与设定域 prompt 已改为统一问题面板。
- [ ] 3.2 简介验收：全流程只有一个 run、无普通文本三问、问题 dock 被复用；回答提交后同一 run 产出 artifact；运行中工具卡持续可见并在步骤结束后 durable 文本不消失；跳过策略有测试（可跳过 → 用题材推导生成）。
- [x] 3.3a 题材选择：`settings.genre` DraftSpec（单槽 `story`，三方向可点/自写）注册 Adapter；`settings_genre_pick` 缺故事且 `basis=description` 时经共享 Coordinator 用统一问题面板提问，跳过按 `basis=author` 处理；删除 `_GENRE_INTERVIEW` / `_genre_interview_text` 与页面专属访谈文案，`read_genre_catalog`/tool/scopes 提示改为直接调用共享面板；回归测试通过。
- [ ] 3.3b 题材四问（`settings_genre_core_promise` / `forbidden_list` / `cost_ratio` / `battlefield`）：仍是页面专属直调生成核；补阶段进度与统一 DraftAdapter 契约。
- [x] 3.4a 创建角色：`settings.character` DraftSpec（name/gender_age/identity/relation/function/personality，后三项必填）+ Adapter；`draft_character` 缺必填时经统一问题面板同 run 收集，必填漏填最多补问一次后失败不产不完整卡；已传齐字段仍直接出确认卡；新增契约测试。
- [ ] 3.4b 世界观、主线、文风、伏笔等域的“先问/追问”分支迁入同一注册表；每域完成 Adapter 与 Spec 测试后才删旧分支；无页专属自由文本访谈。
- [x] 3.4c `DraftCoordinator` 支持必填槽位（`required`）：缺项按共享面板补问一次、仍缺则返回可读失败不生成半成品；有测试覆盖部分已传 + 第一次只答部分 + 跳过必填。
- [ ] 3.5 清理 `scopes.py` 中各页 prompt 的“直接问作家再调工具”段落，统一改为共享纪律（缺信息由共享 Coordinator 问，不在对话里直接追问）；回归 prompt 快照/边界测试。
- [ ] 3.6 启动校验与旧别名：保证旧工具名/旧 answers 入参在灰度期可回退；迁移完成后删除旧内置访谈函数和死代码，grep 旧访谈文案零残留。

## 4. 共享 UI 与行为回归

- [ ] 4.1 **P0 首反馈验收**：测量 `assistant 工具调用 → tool.step_started → 运行中工具卡可见` 的时延（目标 p95 ≤ 1s），并断言阶段文案/已用时可见；`tool.step_started` → `tool.step_finished` 期间卡片不消失；`tool.call` 不触发 snapshot；`tool.step_finished` 后 merge snapshot 保留 durable 工具前叙述（manager 回归已覆盖基础时序，补阶段/计时 UI 验收）；`time_to_artifact` 仅记录、不作为卡死判定。
- [ ] 4.2 artifact dock：可采纳 draft 的内容在 dock 内完整可见（`CardBody`/`ProsePlanBody`）；原内联卡隐藏；采纳后回历史已采纳卡；先不采纳后下一条或内联按钮恢复；多 adoptable draft 时按序处理不重复。
- [x] 4.2a 简介多候选接入采纳 dock：`isDockAdoptableArtifact` 不再排除简介；`ArtifactAdoptDock` 内嵌 `IntroCandidatesBody` 选条、提交 `choice_index`、按所选条播放简介写入动画；dock 展示期间所有 canAdopt 内联卡（含简介）退场，候选不再落到对话中间要回翻；`Aui2DockSyncV2.test.tsx` 回归通过。
- [ ] 4.3 问题 dock：简介问题字段 id/options/custom/skip 与共享 `QuestionComposer` 一致，刷新/重连恢复 pending；回答经 `question_answer` 回执，不出现普通用户消息气泡转场。
- [ ] 4.4 性能回归：不逐 token snapshot；问题/artifact dock 不因流式 token 重渲染；manager 300 条事件 snapshotCalls=0 保持；`tool.step_finished` 单次 merge。
- [ ] 4.5 清理/安全：新增共享问题继续进入 `agent_questions`，book/account/session cleanup 路径覆盖；取消/失败/超时的 pending 问题不残留。

## 5. 验收、文档与 PR

- [ ] 5.1 后端契约/适配器测试：`DraftSpec` 校验、`spec_to_user_question`、DraftCoordinator 单 run 阻塞/回答继续/跳过/取消/revision；新共享工具注册/策略/权限测试；domain alias 一致性测试。
- [ ] 5.2 前端/契约测试：`QuestionComposer`、`ArtifactAdoptDock`、tool 生命周期、live/durable 合并和 snapshot 时序回归；全量前端 `tsc` + `vitest` 通过。
- [ ] 5.3 端到端验收：设定页“帮我起草简介”只出现输入区上方问题 dock；答完后同一 run 继续生成；**首要验收：工具开始即出现 running 卡，10 秒等待期间阶段/已用时持续可见，不存在无信息空白**；生成后 artifact dock 内容可过目；采纳/先不采纳/刷新恢复均通过。
- [ ] 5.4 更新设计登记：`docs/design-c/prototypes/ADJUSTMENTS.md` 记录 running 工具卡阶段/耗时与 artifact dock 复用偏差（如有），截图证据；不新增未批准视觉部件。
- [ ] 5.5 提交并推送至 `c-agent-harness-v2`（PR #1214）：`c-agent-shared-draft-flow` change 文档随实现分批提交；无法一次完成的域列为后续检查项，不伪装为已完成；PR 说明引本 change。

## 6. MVP 后的统一收口（按四类共性做，不逐页造轮子）

- [x] 6.1 **W0 提问内核**：从 `draft_flow.run_draft` 抽出 `ask_slots`（建题/等待/归一化/必填补问/取消/跳过）并新增 `run_choice`；`run_draft` 保持现有行为，新增契约测试（UI 标签→选项 id、显式传入跳过提问、跳过/无效输入绝不默认选动作、自由输入规格拒绝）；不新增 `draft_field` 大工具，旧域工具名保留薄壳。
- [x] 6.2a **W1 正文范围决策**：`draft_prose_plan` 新增可选 `mode`（rewrite/continue）；已有正文时经共享 `run_choice` + `QuestionComposer` 问“整章重写 / 只续写 / 补结尾”，按选项分支；选续写/补结尾不出整章方案卡、提示正文区续写/补足字数；跳过/取消不默认重写；`scopes.py` 正文纪律与工具说明更新；新增回归测试。
- [x] 6.2b **W1 改章目标字数确认**：`draft_prose_plan` 检测提示词字数线低于下限时，经共享 `run_choice` 问“保留本章目标 / 改本章目标字数”；选改目标后再用共享面板收集 500–6000 的新目标，返回 `write_chapter_fields` 写回指引，不绕过写授权、不直接写库；保留服务端组装稿单源约束；新增测试覆盖保留目标、改目标有效数字、越界数字、本书偏好目标。
- [x] 6.3 **W1 卷纲决策 + W2 开放追问**：卷纲纪律的入口分人（固定两选项 `allow_custom=false`）、结局画面确认/最后一幕、逐卷冲突确认、章纲/卷纲补剧情缺口均改为调用 `ask_user_question`，同一 run + 输入区面板；卷纲流程无单工具入口，未强套 `run_choice`（固定选项由 `ask_user_question.options` 约束；`run_choice` 用于正文范围/字数等工具内决策）；删除页面专属文字访谈指令，保留不强推/不编造/假设前提等口径，`test_page_scopes` 通过。
- [x] 6.4 **W2 文案清零**：`scopes.py` 中章纲/卷纲的“一次只问一个/追问两三轮/直接问作家”旧文字访谈已改为 `ask_user_question` 调用纪律；grep 检查页面专属旧访谈文案清零（工具说明中“统一问题面板逐项问作家”属于共享面板描述）。
- [x] 6.5 **W3 共享阶段进度**：`ToolContext.runtime_report_progress` / `report_tool_progress` + executor transient `tool.progress` + 前端 reducer 更新运行中 live 工具节点 label（不建节点/不落库/不拉快照）；`TraceToolCard` 显示阶段 + 已等秒数；已接简介/角色/题材整理、题材四问生成、伏笔、文风、世界观/校验/传说、主线、卷纲/拆章/正文方案/命名等长工具；`test_agent_draft_flow` 与 `reducer.test` 增加回调/帧测试，`tsc` 通过。
- [x] 6.6 **W4 域迁移/提问迁移**：世界观 `draft_worldbuilding` 缺 topic 时以共享 `run_choice` 固定选项选要素再生成；卷纲 `draft_volume_expand` 缺 `line` 时以共享 `ask_slots` 自由输入面板收集一句再调用核心；主线/文风/伏笔/题材四问/世界观体检/传说等直调工具均已接共享进度阶段，无固定访谈分支可删（不硬造 Slots）；新增 `test_agent_draft_flow` 用例验证 world/volume 面板。
- [x] 6.7 **W5 产物 Dock 泛化**：抽出并接入 `resolveArtifactDockModel`（`direct_adopt` / `choice_adopt` / `confirm_action` / `read_only`）；简介多候选保持 `choice_adopt`，角色草案迁 `confirm_action`（“确认建卡”）并新增测试；简单产物保持 `direct_adopt`，stale/只读报告走 `read_only`、不伪造采纳。契约收口说明：命名/卷纲方向/拆章在当前服务端 `classify_adopt_target` 中没有 adopt 写目标，不强行塞进采纳 Dock（避免假按钮/假写入）；正文方案已走共享 `confirm_action` Dock：复用 `ProsePlanBody` 提示词卡、`ModelPicker` 生成模型选择、`onProsePlanStart` 宿主开流桥（复用既有 `beginProseWrite` 确认/开流），无 prompt 时服务端组装，不落 adopt 假回执。
- [x] 6.7b 正文生成双根修移植入 v2：合入既有 prose 修复（服务端按章组装 prompt、extra_requirements 短增补、按当前模型单步输出上限、非法长 args 可读报错、chip no_prime 等），解决 native 工具参数被 4096 截断导致写正文首步报「参数不符合格式」；v2 Dock 方案卡测试通过。
- [x] 6.7c 只读建议/报告统一结果区：`selectPendingReviewArtifact` 选最新 `read_only` 文本/报告/pick artifact 进输入区上方共享 Dock（`read_only` 模式，复用 `CardBody`，标题“本次结果/候选结果/检查结果等”，仅“收起”，无采纳/开始生成假按钮）；展示时隐藏原位置同卡，收起后恢复内联；`Aui2DockSyncV2` 新增测试通过（56 tests）。
- [x] 6.7d 提问面板快速显示：`activeQuestionForSession` 不再要求 `run.started` 先落 store（`active_run=null` 时也立即显示 pending 问题；已收口旧 run 的迟到 pending 仍过滤）；提交收据后 1.5s/3.5s/7s 短窗 merge snapshot 兜底（仅在当前线程、尚无 active question 时），避免 follow 帧晚到/漏帧导致问题面板久等。
- [x] 6.7e 静默等待可见性：run 首 token 前即使 attempt 暂无文本/thinking/过程项，也渲染真实 `trace_status` 等待行（运行中 · 思考中 · 第 1 步 · 已等 N 秒，不伪造进度）；工具暂态步一到，600ms 后若无活动问题就 merge snapshot 捞 pending 问题，提交后兜底补到 12s（覆盖慢首字模型）；`Aui2DockSyncV2` 新增首 token 前等待行测试。
- [x] 6.7f 世界观起草工具失败根因：提示词包公共前缀使 `##` 变更注释落到 system 段中段，`load_layers` 原只剥段首注释，残留 `{current}` 导致 `_s_wd.format(topic=...)` KeyError；通用修为剥除 system 内独立 `##` 注释行（同时清掉其余 34 份模板的注释泄漏）。`draft_worldbuilding.shape` 去严格 enum，未知/同义值按未传由 topic 推断；测试新增中段注释剥离与 shape=entries 回归，64 passed。
- [x] 6.7g 提示词源/包/运行时一起收口：C端 `load_layers` 只剥 system 变更注释块（`## vN/分层协议/纳管注释` 等，保留正文 `## 输出契约`、`## 篇风` 与 user 段 `## 检查任务` 等 Markdown 小节）；prompt 仓 `publish.py` 建包与 verify 前剥纳管注释块、重复头与 system 段首变更注释，并新增 `template_hygiene_scan` 清洁闸（残留内部注释拒绝打包）；prompt 仓测试 128 passed/1 skipped，C端 6 组 prompt 回归 90 passed/5 skipped，临时密钥真实 pack build 成功（92 模板）。
- [x] 6.7h 共享工具协议层（类 MCP 契约）：`tool_contracts.py` 扩展为单一 `ToolContract`（description/kind/feature/risk/schema/examples/output）并新增 `manifest_for_thread(dialect=openai|mcp|text)`；native `tool_manifest_for_thread` 与新增 `mcp_tool_manifest_for_thread`、text `tool_catalog_text` 全部由同一 contract 生成。新增 `normalize_args`/`prepare_tool_args`（别名/默认值/JSON 字符串/同义 enum 归一化 + 统一 schema 校验），已接 AgentLoop prime/text/native 与 executor approval 校验；迁移 `draft_worldbuilding`、`draft_character`、`settings_intro`、`draft_volume_plan`、`draft_prose_plan` 五个核心工具；并依据实跑失败统计补迁移 `update_plan`（items 字符串/字符串数组/别名 title/中文 status/mode 归一，覆盖历史唯一失败样本）。`run_tool` 对已通过校验仍抛的内部异常记录完整堆栈并返回“工具执行失败（内部错误，已记录，不是入参格式问题）”，不再诱导模型猜参数重试；新增 `test_tool_protocol.py`，相关后端回归 301 passed。
- [x] 6.7i 内部 Agent 工具缓加载：`ToolContract` 新增轻量 `lazy_tool_index_text/lazy_tool_catalog_text`（只含工具名、类别、≤46 字摘要与加载方法；不含完整 schema/示例）和内部 meta 工具 `load_tool_contract`（names 最多 4 个或 query 搜索候选，成功加载后的下一步才注入完整契约）。native `active_openai_specs` 首轮只下发基础工具（read_progress/read_settings/read_page_fields）＋loader，加载成功后动态追加 schema；text 初始 system 只带索引＋基础契约，加载后在后续 system 注入已加载契约（`lazy_loaded_tool_docs`）；executor 首轮 request_tools 同步收窄。保留按索引直接命中真实工具名的兼容（仍走隐藏契约校验并在成功后加入已加载集合）。实测文本目录字符数：ch:prose 5884→1763、ch:og 6530→2196、set:intro 9722→3081；native 首轮 schema 数 ch:prose 3/31、set:intro 4/51。新增 native/text 缓加载集成测试；相关回归 244 passed。
- [x] 6.7j 全量工具按协议格式收口：补齐 22 个缺失的参数 description（read_outline.scope、read_settings.area、write_volume_fields.fields 七子键、draft_prose_plan.picks 两项、profile_update.updates 两项、kb_update_entry.fields 六项、ask_user_question.options 三项）；`validate_tool_contracts` 升级为强门禁，逐工具校验 description/kind/risk_level 与注册表同源、根 schema object+properties、所有嵌套参数 description、required 落点、数组 items、示例与 hint JSON 合法且通过 validate_args、output_example 为合法 envelope（card 工具必须含 card 对象）；`normalize_args` 增加全工具通用 schema 驱动归一化（object/array JSON 字符串解包、integer/number/boolean 字符串转类型、enum 去空白和大小写规范化、递归字段），专项别名归一化之外所有 65 工具统一走该路径。新增 exhaustive 协议测试，相关回归 281 passed。
- [x] 6.7k 调用描述语义修正（契约门禁的边界）：模型可见 `input_hint` 改为真实合法的首选 `input_examples[0]`（不再把全部可选字段自动塞进提示；修掉 `settings_intro` 示例 skipped=true、`draft_prose_plan` 示例含 prompt/mode、`draft_arc` 示例含旧别名 input、`kb_create_entry.payload`/`write_chapter_fields.fields` 示例为空对象等误导）。补齐 `ask_user_question` 非空示例并让 `validate_args` 强制执行数组 `minItems/maxItems`；协议测试覆盖 hint 安全示例与长度约束。相关回归 309 passed。仍需后续做逐工具自然语言语义/真实调用评测（格式门禁无法证明 when-to-use 文案绝对准确）。
- [x] 6.7l 起草失败闪退修复：实跑记录显示 `先起草主要看什么`（set:genre）在 10:39:57 发出后，opencode.ai 模型请求 10005ms 连接超时；自定义多地址拨号器 `HappyAsyncBackend` 收集败者时把内建 `TimeoutError` 裸抛，未映射为 `httpcore.ConnectTimeout`，SDK 既不重试也未被 `_raise_normalized` 识别，落成 `模型调用失败：` 空文案。修复：dialer 败者异常按 `ExcMap` 映射、`ai_client._NETWORK_ERRORS` 纳入裸 `TimeoutError` 且空文案补“上游连接超时/失败”、loop 超时文案改为可读；executor 对无正文的 `upstream_error` 仍落 durable failed assistant message（payload incomplete/status_reason/error），前端快照重载后由 incomplete terminal_notice 持久显示，不再依赖会被 merge snapshot 清空的 `lastTerminal`；TerminalNoticeCard 对 upstream_error 显示“模型接口没有返回结果（网络超时或上游异常）…可直接重试”。新增拨号映射/裸超时归一/无首字超时 durable 失败消息回归；后端 131 passed, 4 skipped，前端 tsc 与 100 tests passed。
- [x] 6.7m 核心看点采纳卡修复：`settings_genre_core_promise` 生成正常但产物被 `classify_adopt_target` 复用 `SETTINGS_FIELD_AGENT_WRITE`（为禁止字段写工具写 core_promise 而排除）误判 `read_only/adoptable:false`，输入区只显示只读结果无采纳按钮。修复：采纳分类允许 `genre.core_promise` 且校验可用候选；效果白名单（`SETTING_EFFECT_FIELDS`/`_EXTRA_EFFECT_FIELDS`）允许采纳链写标签 `core_promise` + 主句 `promise_note` 双栏单 effect，`_read_state`/`_apply_setting_write`/`restore_field` 支持组合快照与完整撤销；其它 `write_settings_field` 仍禁直接写 core_promise；前端采纳 Dock 主题取候选标签（不再显示 genre）。新增分类、采纳写入、双栏 effect/undo 与历史误判修复回归；持久化迁移 `repair_core_promise_readonly_artifacts` 在启动时把已有 read_only core_promise 产物安全转 draft 并绑定当前版本；前端 tsc + 75 tests 通过，相关后端 47 passed。
- [x] 6.7n 简介评价思考重复/读简介参数修复：`read_settings` 新增 `synopsis/简介/introduction/story → intro` 等栏目别名归一（实测模型先猜 `area="synopsis"` 触发一次参数失败）；前端 `conversationAssembler` 的 `durableByAttempt` 只绑定 assistant 消息（不再被同一 attempt_id 的 tool_result 抢走导致思考重复挂到工具结果），且当 durable 过程卡已有 thinking 时不再叠加 `live-thinking`。新增 2 条前端回归测试与后端别名测试；相关回归后端 163 passed、前端 101 passed。
- [x] 6.7o 采纳后页面表现层语义化：新增 `assistantSync/presentation.ts`（artifact.target_key → `PresentationEffect` → 语义目标 registry → 页面 presenter；`chapter:/volume:/character:/style` 与 `genre./story./world.` 前缀注册，精确目标优先；表现失败返回 false、不回滚 Host 已成功写入）。`NovelWorkspace` 注册并暴露 `presentation.play`，`Aui2Dock` 删除按 payload 形状的流式动画分支，仅传语义目标；保留 `streamSettingsField` / `useAssistantFieldFill` 作为底层页面动画，无 Agent 工具/权限变更；旧 artifact 无 target_key 时保留形状回退。新增 presentation 单测 4 条、bridge 语义播放回归 1 条；tsc 通过，相关前端 106 passed。
- [x] 6.7p 流式思考卡与工具卡重复的全局根因修复：① `syncLiveToolSignature` 改为 `liveToolSignature` 只统计 `kind="tool"` 节点，纯 thinking 不再触发 600ms 后的问题面板 merge snapshot 轮询；effect 依赖改用稳定 `store.refreshThread`，不再依赖每次渲染新建的 syncRuntime 对象。② `applyLiveProcessFrame` 的 thinking 合并只认 last thinking + 同 nodeId/orderKey，不再依赖会被 snapshot 清空的 transient overlay（`previousOverlay.lastType`）。③ `conversationAssembler` 以 process（durable/live）为工具的单一展示代表：按 tool_call_id/stepId 覆盖后隐藏 tool_call/tool_result 派生卡；live 命中 durable 消息但 durable 尚无 process 时改用 transient candidate 的 process 卡，避免工具卡短暂消失；旧数据无 process 时保留原样兜底。新增 snapshot 后仍合并、live tool signature 不含 thinking、durable/live 工具单一代表 3 条回归测试；全 assistantSync 234 passed，相关 4 文件 152 passed，tsc 通过。
- [x] 6.7q 设定六页真机巡检修复：① 删除 `chatRegistry` 前置的 stale `settings.chars` 注册（角色页误显示主线「起草主线/一致性体检」），角色页回到 `settings.default` 按 `SETTINGS_PANEL_CHIPS.chars` 展示「捏个角色/来群角色/起名字/一致性体检」；更新 registry 测试。② 主线页真实问答复现「completed 但只重复工具前旁白」（第二次模型 336 output tokens 只产生 1 char `_attempt_text`，空 final reply 被当成功收口）：`actions._action_from_parsed` 将空 `final.reply` 归为 `protocol_error` 走一次重试，`loop._run_text` 再防御空 final 为 `EmptyModelOutput`；新增 parser/loop 两轮空回复回归。设定六页实机上下闻+动态问答全部有响应；每轮 live 卡数 delta 与 durable process 一致。后端 114 passed，chatRegistry 18 passed。
- [x] 6.7r 写作区卷/章巡检修复：在《我穿越到魔兽世界无限当术士》检查卷纲页 5 页签与章内 6 页签，chips 与页面内容均正确，逐页只读问答 run 均完成。① native harness 的 `tool_call_id=call_…` 与 durable process `stepId` 不同，沿用 text 协议去重会让工具卡重新 3 倍显示；`conversationAssembler` 现在用 tool_result 的 `payload.stepId` 建立两颗 id 的覆盖组，native 工具也只保留 process 单卡；新增 native 回归。② 章内「设定」页请求不存在的 `/characters/relations`，被 `/{character_id}` 吃掉返回 400，关系变化区恒空且角色名字解析也错用旧数组响应；改为 `/characters/graph` + 解析 `{data:{items/edges}}`，graph 边补 `note`/`origin_chapter_id` 供截至本章投影；补前端投影测试和后端 graph 断言。后台 22 passed，前端相关 10 passed + 48 passed。
- [x] 6.7s 章内「设定」关系区数据源纠正：`SettingsChangelogPane` 不再误用角色卡关系图/不存在的 `/characters/relations`，改用 `dossierApi.preview(projectId, chapterRef)` 的累计 `relations`（与 `story_state_upto` 同源，条目为 `owner/other/rel_type/change_note/ref`）；删除无用的角色名、章树和客户端按章过滤逻辑，effect 依赖补 `chapterRef` 防切章不刷新。更新两个 changelog fixture 并断言关系 note 与当事人显示；tsc 通过、10 passed。
- [x] 6.8 **统一回归与 PR**：后端 354 passed / 21 skipped（含 draft_flow、dialog_prose、page_scopes、registry、tool_contracts、loop/executor、assistant prompts、card_digest、genre/character）；前端 `tsc --noEmit` 通过，`reducer.test.ts` + `Aui2DockSyncV2.test.tsx` 共 96 passed；`npm run build` 成功并打包安装 dev app `5b1e472e`（PID 53801，dmg checksum VALID）；全部批次直接推送 `c-agent-harness-v2` / PR #1214，未另开 PR、未自动 merge。

## 7. 待办：写作区卷/章统一协议补齐（先聚焦设定，以下后置）

- [ ] 7.1 **卷/章 DraftAdapter 补齐**：当前 `DraftAdapter` 注册表只有 `settings.intro` / `settings.genre` / `settings.character`；为卷纲、章纲流程补声明式 `DraftSpec` / `DraftAdapter`（优先 `draft_volume_plan`、`draft_chapter_split`、`draft_chapter_plot`、`draft_arc`、`check_consistency`），把 `draft_volume_expand`、`draft_prose_plan` 内联的 `ask_slots` / `run_choice` 收编到同注册表；工具侧负责建题/等待/归一化，不再依赖模型按 `scopes.py` 文字自行调用 `ask_user_question`。卷纲入口分型、结局确认/最后一幕、逐卷冲突确认、章纲补剧情缺口迁入共享问题规格。
- [ ] 7.2 **卷/章共享进度补齐**：`draft_chapter_plot`、`check_consistency`、`settings_og_fill` 补 `report_tool_progress` 阶段上报，与其他长耗时起草工具一致；确认运行中工具卡阶段/已等秒数可持续显示，不伪造进度。
- [ ] 7.3 **卷/章采纳与写 effect 收口**：为 `draft_volume_plan`、`draft_chapter_split`、`draft_chapter_plot` 明确「只读报告/可采纳草案」的产物契约（有可写目标才提供采纳，不为无写回目标伪造按钮）；给 `add_volume`、`add_chapter`、`archive_chapter` 补 `WriteEffectAdapter` 与 runtime 同事务回执/撤销（当前仅 `write_volume_fields`、`write_chapter_fields`、`confirm/unconfirm/unarchive_chapter` 覆盖）；清理 `/chapters/{ref}/outline/fill-gaps/adopt` 绕过 effect 的旧采纳写链。
- [ ] 7.4 **旧卷/章 AI REST 接口与旧页面编排退役**：下线或收口 `/volumes/ai/options`、`/volumes/ai/expand`、`/volumes/{ref}/ai/check`、`/chapters/ai-directions`、`/chapters/ai-selfcheck`、`/outline/fill-gaps(+adopt)`、`/pacing/plan|tailor|polish` 等旧端点；清理 `NovelWorkspace` 仍挂载的 `useVolumePlan` / `useChapterPlan` / 旧规划弹窗与 `fillOutlineGaps` / `adoptOutlineGaps` / `runAiCheck` 直调链，仅保留统一 Agent 工具入口（人工编辑表单 REST 保留）。
- [ ] 7.5 **卷/章统一协议回归与真机验收**：新增卷/纲工具协议契约、工具侧问题流程、progress 帧、采纳/撤销与页面 API 单测；在真实卷纲/章纲页复测 chips、运行中工具卡、问题 Dock、采纳 Dock、撤销/刷新与无 3 倍工具卡回归；完成后回填本节并保留未勾选待办不伪装完成。
