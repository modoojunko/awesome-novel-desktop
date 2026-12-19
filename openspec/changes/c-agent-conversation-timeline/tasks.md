## 1. 时间线契约与严格边界

- [ ] 1.1 在 `client/frontend/src/lib/assistantSync/` 定义 `ConversationEventEntry`、`ConversationLiveFrame`、`TimelineNode`、`TimelineAnchor`、`TimelineNodeId`、`ProcessItem` 的 TS 类型与运行时 decoder；durable/transient 外层区分、内层都有 type/id/seq/time/data；禁止在 timeline 入口把未知字段/缺字段静默归一为默认值（验证：`protocol.test` 的坏 payload/缺锚点/未知字段/旧形状测试）
- [ ] 1.2 对齐后端 `agent_sync_contract.py` 的 snapshot/event/transient envelope 与前端 decoder，共用 fixture 对拍；新增 timeline node/process fixture；验证 live 帧与 durable `payload.process` 使用同一 ProcessItem schema（验证：后端 pytest contract + 前端 protocol/适配 fixture）
- [ ] 1.3 明确 durable/transient 边界并落测试：transient 不推进 `session_seq`、不出现在 snapshot/events 回放；durable 事件仍走既有游标与 required/rebaseline；旧 `assistant.thinking`/`assistant.text_delta` 历史行保持忽略（验证：client-sync cursor/invalid legacy 回归）
- [ ] 1.4 输出按节点 kind 的 schema、presenter 注册接口与扩展测试：新增一个测试专用节点只需新增定义+presenter 即可在 live/snapshot 两路出现，不改 `Aui2Dock`/`chatAdapter`/sync reducer（验证：新节点扩展性测试）

## 2. ConversationAssembler 与统一过程投影

- [ ] 2.1 实现纯 `ConversationAssembler`（按 session 记忆化）：输入 snapshot baseline + ordered durable entries + active transient entries，按稳定 id 建立/更新/结算节点，拥有 turn/step、anchor、orderKey、slot、活动态、去重和稳定排序；输出不可变 `ConversationTimeline`（验证：装配器单测覆盖 thinking/tool/text/各类卡/顺序/同 id 合并）
- [ ] 2.2 服务端给 processItem 稳定 nodeId 与 orderKey：live thinking 增量帧、tool.step_started/finished、最终 `assistant.message.payload.process`、durable tool.call/tool.result 同项必须同 id；工具 live 帧携带完整当前状态（tool/label/args/note/ok/running/apiCalls），final 覆盖同一节点（验证：后端 executor/event contract 单测 + live→durable 单测）
- [ ] 2.3 过程卡与进度行改为同一 process 投影：live 思考按 offset 合并、工具卡实时 running→结束结果、进度行由真实节点派生；删除 `SessionSyncState.liveProcess`、`candidatesForSession` 的过程旁路和 `processCardsForMessage`/live 两套拼法（验证：运行中逐帧 DOM/单测、完成后同 id 原地替换、不重复/不丢尾、进度步数真实）
- [ ] 2.4 settlement 原子化：`assistant.attempt_settled`/`assistant.message` 只移除该 attempt 的 transient 节点并应用 durable 节点；同 id 节点原地替换，不匹配时走契约错误+snapshot rebaseline；`run.terminal` 只按服务端终态收口仍在 live 的节点（验证：attempt 多轮、retry、取消/失败/中断、晚到/重复/乱序帧测试）

## 3. 卡片归属、尾部规则与旧数据兼容

- [ ] 3.1 后端为 artifact、write_effect、plan、approval、interaction 输出统一显式 `TimelineAnchor`（runId/messageId/stepId/toolCallId/orderKey 中适用字段），采纳/写入效果的锚点由服务端解析，不接受前端按 `adopt:` 前缀或时间兜底（验证：各实体 snapshot/follow 锚点字段单测与 fixture）
- [ ] 3.2 将产物、写入效果、计划、授权、记忆交互接入节点定义：按锚点归入对应 turn/step，同一实体只出现一次；删除 `chatAdapter` 的 `messageForRunMoment`/`messageForToolCall`/`artifactById`/`standaloneEffects`/`standaloneArtifacts` 等按类型分叉 fallback（验证：artifact/effect 时序回归、各类卡顺序/去重测试）
- [ ] 3.3 仅保留显式尾部/系统槽位：未回执本地 echo 用稳定 `local:<requestId>` 且收据/权威消息到达后原子替换；线程队列不进对话历史；系统通知显式登记；不得以“无锚点”为由追加到对话尾部（验证：echo/收据/队列/多窗口测试）
- [ ] 3.4 增加唯一 `legacyConversationNormalizer`：旧 `payload.process`、无锚点 artifact、旧 transient 帧生成可重复的 legacy 节点 id/锚点；旧数据可读，渲染层不再含 legacy 猜测逻辑；保留旧样本回归并写明兼容移除条件（验证：旧 snapshot fixture 与无 message_id artifact/effect 回放）

## 4. ChatAnywhere 适配与页面呈现边界

- [ ] 4.1 `chatAdapter` 收敛为纯 ChatAnywhere 视图适配：只消费 `ConversationTimeline` 的 `TimelineNode` 转为消息/cards 并按 nodeId 做稳定 diff/remount key；不再读取业务实体表计算归属，不再自行拼过程卡、不回退 standalone（验证：chatAdapter 测试及 useAssistantSync 桥接测试）
- [ ] 4.2 `Aui2Dock`/`useAssistantSyncRuntime` 只做 timeline host 与命令入口：删除 terminal、停止、采纳、write.effect 后为了显示而触发的 `refreshThread()`/`refreshDomain()`；初载/重连/`snapshot_required`/gap 只由唯一同步协调器重取（验证：spy fetch/refresh 的无刷新回归；终态后无 snapshot 请求但过程卡完整；fresh thread 建会话仍正常）
- [ ] 4.3 新增单向页面呈现边界：采纳/写入节点生成 `PresentationOp`（nodeId/domain/target/patch/阶段），应用级 `PagePresentationRegistry` 接收，各页面字段注册 bridge；移除从 `Aui2Dock` 向各面板/`NovelWorkspace` 逐级传递 `visibleRegistry` 的实现并保持现有采纳可见填入动画（验证：采纳动画 DOM/时序测试，异步刷新后不抢/不重复；prop 穿透删除检查）
- [ ] 4.4 统一负路径：schema 失败、settlement id 不匹配、未知节点 kind 不生成假卡/空卡；触发一次 rebaseline 并保留可见恢复/重试出口，恢复后如实显示或报同步失败（验证：坏帧/缺字段/服务端不一致测试）
- [ ] 4.5 composer/host 接线回归：模型/深度思考/授权档位控件、发送区运行态与停止、线程队列/暂停、斜杠命令、能力盘 chips/autoAsk、上下文容量与 `/compact` 入口、历史入口和 ChatAnywhere 错误边界仍按现有 main 行为工作；host 只读 sync runtime/timeline，不保存第二份 message/running 镜像、不为补显示刷新（验证：host 交互单测/e2e + 代码检查）
- [ ] 4.6 页面呈现端口覆盖 main 的页面动作与写回：`PresentationOp` sealed union 覆盖 navigate/域可见性、可见填入与不可见回退通知、冲突/撤销入口、写入效果呈现；既有 `assistant-nav/effects/visible-write/panel-consolidate` 业务语义、草稿/版本保护、串行保存、IME/可访问性回归保持（验证：相关既有前端测试/e2e + 新增 dispatch 顺序/去重测试）
- [ ] 4.7 页面上下文输入不变：页面身份、`page_state` 未保存标记、`prose_text` 发送时取值、`read_page_fields` 读取边界、书情 brief 题材行没有因 timeline/decoder 改动而改变字段或时机（验证：请求 payload/snapshot 契约测试、相关后端测试）
- [ ] 4.8 新增 `AssistantPageBridge` 生命周期与注册：`set:<panel>` 设定面板、`ch:<tab>` 章节工作台和 `vol` 卷纲工作台在挂载时注册当前 page/scope、threadKey、pageUnsaved/prose getter、ask/openAction 与字段 presentation targets，卸载时注销；`Aui2Dock` 删除 `autoAsk`/`hostNotice`/`getPageProse`/`pageUnsaved`/`onEffect(s)`/`onOpenAction`/`stream*Fields` 等逐页回调 props，`SettingsView`/各面板/`ChapterWorkspace`/`ProsePane`/`VolumeWorkspace` 删除 `visibleRegistry` prop 穿透（验证：桥注册生命周期单测 + prop 删除/src 检查）
- [ ] 4.9 设定页与写作页端到端回归：设定 panel 的“让助手办”、文风 AI chips、autoAsk、共享 submit 校验/域守卫、字段呈现/不可见回退、切面板脏页守卫；写作页 `ch:<tab>` 跨章线程语义、章视图 `prose_text` 取值时机、`pageUnsaved`、生成失败 `hostNotice`（ephemeral、不落库）、正文/卷纲/设定字段流式填入、switch_tab/navigate 与页面 action 权限守卫、卸载后晚到 op 不串面板章节、在途 run 不被新 bridge 改归属（验证：既有 Settings/Prose/Chapter/Agent 测试 + 新增 e2e/DOM 场景）

## 5. 等价性、回归与清理

- [ ] 5.1 建立逐切点 parity 测试：同一历史从完整 snapshot 直接折叠，与从初始 snapshot 加 durable events 加当时 active transient 逐步装配，每一关键切点（thinking、tool_started、tool_finished、attempt_settled、assistant.message、run.terminal、artifact/effect 到达、分页补齐、reconnect）输出逐节点逐字段相同，settled 后无 transient 残留（验证：automated parity matrix）
- [ ] 5.2 覆盖乱序/重复/丢弃/晚到事件、scope 版本跳变、snapshot_required、多窗口；验证游标不污染、live 不被重复、最终与重开页面一致（验证：reducer/manager/assembler 回归）
- [ ] 5.3 真机/集成回归：发送一轮含思考+多工具+计划+产物采纳+写入效果的任务，运行中逐帧出现思考/工具过程卡；完成后原地记录完整且顺序正确；采纳后页面可见填入动画仍工作；不手动刷新/重进即可看到全部内容（验证：前端全量 + 后端相关 pytest + e2e/真机记录）
- [ ] 5.4 清理旧实现与文档：移除旧 `liveProcess`、重复过程拼装、standalone fallback、逐处刷新调用及无用的 `visibleRegistry` prop 链；更新 `assistantSync/README.md` 与相关 spec 说明（若需改既有 requirement 则在归档前同步）；记录 legacy normalizer 的保留窗口（验证：rg 无残留旧 helper、类型/测试绿）
- [ ] 5.5 门禁：受影响的 C 端 `npm run design:lint`/`design:check`（若视觉无改动说明沿用基线）、`tsc --noEmit`、前端全量 vitest、后端相关 pytest、`openspec` 校验（可用时）；记录实际命令输出结论。
- [ ] 5.6 main 全界面能力覆盖矩阵：逐条列出 `main` 的 `assistant-chat-ui` 15 条与 `assistant-nav/effects/visible-write/panel-consolidate/dialog-prose/memory/writing-assistant` 的界面相关 requirement，标出归属层（timeline node/presenter、composer host、AssistantPageBridge、PresentationOp/page bridge、page_state input）及对应自动化/真机证据；全模型逐字流式、斜杠命令/回执、页签分隔、错误边界、上下文容量/compact、chips、导航、可见写入/撤销/冲突/IME、设定页/写作页 bridge 场景均需有非空证据。任何 main 界面能力缺归属或缺测试，阻断 change 完成；不能以“不属于时间线”排除（验证：覆盖矩阵评审 + 测试清单无空项）
