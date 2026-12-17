## Purpose

定义 Assistant 对话框的统一会话时间线：durable 与实时事件进入同一个投影层，产出带稳定身份、锚点和顺序的节点；所有过程卡、产物卡、写入效果、计划、授权、记忆交互与回显都从该时间线派生，实时结算、快照重取、页面呈现和扩展点各有唯一归属。

## ADDED Requirements

### Requirement: 统一会话事件入口与严格契约边界

对话框 SHALL 只通过统一的 `ConversationEventEntry` 摄入所有可见事实：durable `session_event` 与 client-only transient live frame 在外层区分来源，内层都提供 `type / id / seq 或 (runId, attemptId, seq) / time / data`；逐项经过运行时 schema 解码后才允许进入投影。transient SHALL NOT 推进 durable 游标、SHALL NOT 写入 snapshot 或 `events(after)` 回放，durable 与 transient 的同名事件按 `kind` 区分。任何必需字段、稳定 node id、锚点或节点 data 缺失/类型不符时，客户端 SHALL 明确失败并走一次 snapshot rebaseline，SHALL NOT 用 `asRecord` 后默认空值、裁剪字段、按内容猜身份或静默忽略来“兼容”。

#### Scenario: 实时过程帧与 durable 事件同入口

- **WHEN** 运行中收到思考增量或工具步骤 live 帧，随后收到同 step 的 durable 事件与最终 `assistant.message`
- **THEN** 两者都先经同一 decoder 进入同一 `ConversationAssembler`；live 帧只影响当前 attempt 的临时窗口，不推进 `session_seq`

#### Scenario: 坏契约触发恢复

- **WHEN** 一个过程项缺少稳定 node id、artifact/effect 缺少锚点，或事件类型/字段类型不合法
- **THEN** 客户端拒绝该输入、不生成猜测卡，触发一次 snapshot rebaseline 并显示现有可见的恢复/重试出口；恢复后状态来自权威 snapshot

#### Scenario: 旧事件形状不从前端投影里猜

- **WHEN** 读到旧版 `payload.process`、旧 transient 帧或无 `message_id` 的旧 artifact
- **THEN** 只有唯一 `legacyConversationNormalizer` 将其规范化为与当前契约同形状的节点；渲染适配层和装配器不包含旧字段猜测分支

### Requirement: 唯一 ConversationAssembler 与稳定 TimelineNode

前端 SHALL 由唯一纯投影 `ConversationAssembler` 从 snapshot baseline、有序 durable entries 与 active transient entries 生成不可变、按 render 顺序排列的 `ConversationTimeline`。每个节点 SHALL 有服务端签发并跨 live/durable 稳定的 `nodeId`、统一 `TimelineAnchor`（适用字段为 `runId/messageId/stepId/toolCallId/sessionSeq/orderKey`）、`kind`、语义 `state`、节点 `data` 与显式 `slot`。装配器 SHALL 拥有节点身份、turn/step 归属、顺序、活动态、去重、槽位和结算；ChatAnywhere 适配层与 React 组件 SHALL NOT 计算消息归属、卡顺序或独立卡片列表。

#### Scenario: 同一过程项只有一个稳定节点

- **WHEN** 思考/工具 live 帧到达，再收到同一过程的 durable tool 事件与最终 `payload.process`
- **THEN** 两次来源解析为同一 `nodeId`，节点按稳定 `orderKey` 排列，同一项只显示一次

#### Scenario: 各类卡片归入同一时间线

- **WHEN** 一轮中先后出现用户消息、思考、工具、产物、写入效果、计划、授权或记忆交互
- **THEN** 每张卡都是带服务端锚点的 `TimelineNode`，由装配器挂到对应 turn/step，不依赖 chatAdapter 按实体种类追加/回退

#### Scenario: 仅显式例外可离开时间线

- **WHEN** 本地提交尚未收到权威回执、线程队列项存在，或系统通知出现
- **THEN** 它们分别进入显式 `local-echo`/`tail`/`system` 槽位；节点定义明确规定其身份与替换时机，任何缺少锚点的普通业务卡不得被默认 append 到对话末尾

### Requirement: 实时过程卡、最终过程卡与进度行同一来源

思考与工具步骤 SHALL 共用规范化 `ProcessItem`：思考以带稳定 nodeId 与 offset 的增量合并（重复 offset 幂等、乱序按 offset 重组），工具生命周期帧携带该步骤完整当前状态（running/tool/label/args≤600字/note/ok/apiCalls 等），最终 durable `assistant.message.payload.process` 与 durable tool 事件使用同 schema、同 nodeId。对话框 SHALL 从同一过程节点集合派生每个思考卡、每个工具卡、过程进度行的真实工具步数与当前动作；SHALL NOT 维护第二套过程聚合、独立步数计数器或解析两套字段。

#### Scenario: 运行中逐步出现思考与工具卡

- **WHEN** 助手开始一轮，先流式思考、再开始一个工具、工具结束、再进入下一轮思考
- **THEN** 第一时间出现带 `live` 的思考卡并实时更新文本；`tool.step_started` 到达即出现运行中的工具卡；`tool.step_finished` 原地更新结果摘要、参数与状态；进度行按真实活动节点显示当前动作和已完成工具数

#### Scenario: 完成后原地结算

- **WHEN** 该 attempt 的 durable settlement 到达
- **THEN** 对应 live 过程节点由同 id 的 durable 节点原地替换，参数/结果/模型调用保留、不重复、不丢尾，进度行收口为服务端终态；无需手动刷新或重进

#### Scenario: 断线不制造终态或假进度

- **WHEN** 运行中订阅断开、SSE 报错或页面重开
- **THEN** 未收到 durable 终态前节点仍按可得事实显示活跃/重连态，不显示“已中断”，不渲染没有真实节点支撑的步数或计时

### Requirement: 原子 settlement、快照替换与缺口重取

durable 的 `assistant.attempt_settled` / `assistant.message` SHALL 作为一个原子 transition 只移除该 attempt 的 transient 节点并应用其 durable 节点；同 nodeId 原位替换，不得影响其它 attempt/run 或已结算节点。`run.terminal` 只按服务端终态收口仍在活跃的节点。snapshot 成功载入 SHALL 清空被覆盖的 transient/缓冲并重放游标后的未消费事件；`snapshot_required`、序号缺口或 scope 版本跳变 SHALL 只触发一次权威 rebaseline，不从中间片段猜状态。

#### Scenario: 任意切点与直接快照等价

- **WHEN** 对同一历史取任意切点（思考中、工具运行/完成、attempt 结算、assistant.message、run.terminal、artifact/effect 到达、补齐分页或重连后）
- **THEN** “初始 snapshot + 该切点前 durable events + 当时 transient”装配出的时间线与“该切点直接 snapshot 折叠”的时间线逐节点、逐字段相同；settled 后无对应 transient 残留

#### Scenario: settlement 只替换该 attempt

- **WHEN** 同一 run 的 attempt A 已结算、attempt B 正在流式，attempt A 的晚到/重复暂态帧再次到达
- **THEN** attempt B 的节点和其它已完成节点不受影响；attempt A 的旧暂态不重新生成或覆盖 durable 节点

#### Scenario: 重取有且仅有统一原因

- **WHEN** 正常 terminal、停止、采纳、写入效果或页面切换发生且没有游标缺口/显式 required
- **THEN** 渲染不依赖额外的 `refreshThread()`/`refreshDomain()`；运行中过程卡已经由事件流完整呈现，页面呈现由节点/写入效果驱动

### Requirement: 单一同步与呈现生命周期、可扩展节点注册

快照初载、follow 订阅、重连、重取、required 恢复和建新线程 SHALL 由唯一同步协调器拥有；UI 组件 SHALL NOT 为显示补偿自行发起话题快照/页面刷新。采纳/写入的页面可见填入 SHALL 由同一时间线节点的 `PresentationOp`（绑定 nodeId、domain、target、patch、阶段）经应用级 `PagePresentationRegistry` 送到页面字段 bridge，SHALL NOT 由 `Aui2Dock` 向面板逐级传字段注册表或由面板自行触发刷新。新增一个过程/卡片类型 SHALL 只需在服务端事实契约提供稳定身份与锚点，并前端注册节点定义/数据 decoder/presenter；SHALL NOT 需要修改其它实体的归属、`Aui2Dock` 的刷新时机、ChatAnywhere 适配器或各页面表单。

#### Scenario: 终态无刷新仍完整

- **WHEN** 一轮包含思考、多工具、过程卡与最终回复，测试 spy 记录 snapshot 请求
- **THEN** 收到 terminal 后不产生用于补显示的 snapshot 请求，但所有过程/正文节点已完整正确；只有随后人为制造游标缺口/`snapshot_required` 才触发一次重取

#### Scenario: 采纳与可见填入走同一节点/锚点

- **WHEN** 作家采纳一个 artifact，服务端产生 artifact 采用状态与写入效果
- **THEN** artifact、write effect 与页面 presentation op 共享服务端给出的稳定节点/锚点关系；页面字段注册的 bridge 按 target 播放既有可见填入，不依赖从 dock 逐层传 `visibleRegistry` 或额外刷新

#### Scenario: 新增节点只改定义处

- **WHEN** 开发者新增一种测试专用过程/卡片节点
- **THEN** 只新增该节点的事实 schema、节点定义与 presenter 注册即可在 live 与 snapshot 中正确出现/结算/呈现；其它卡片、刷新调用和页面组件无需修改

### Requirement: 旧数据兼容与退出路径

历史数据兼容 SHALL 只有一个 deterministic `legacyConversationNormalizer` 入口：旧 `payload.process`、无 `message_id` 的 artifact、旧 transient 帧等输出与当前 `TimelineNode` 同形状、可重复的 legacy 节点 id/锚点，保证既有历史会话照常回放。当前写入路径与渲染路径 SHALL NOT 含有按实体种类的旧字段猜测/standalone 兜底；兼容层的移除条件与回归样本 SHALL 随实现记录。

#### Scenario: 旧会话照常打开且不复活渲染 fallback

- **WHEN** 打开一个包含旧 `payload.process` 或无 `message_id` artifact/write effect 的会话
- **THEN** normalizer 生成同形状 legacy 节点，旧内容可见且顺序稳定；chatAdapter/装配器没有专门按 artifact/effect 类型扫描 `message_id`/时间/前缀的 fallback 分支

#### Scenario: 新数据不再需要 legacy 猜测

- **WHEN** 新产生一轮含 artifact 采纳、写入效果和多个工具过程
- **THEN** 所有相关实体在快照与 live 事件中都带稳定 id/锚点，normalizer 不参与，结果与规范化节点逐字段一致

### Requirement: main 全部 AI 助手界面能力的层级归属与覆盖

本 change 的实现 SHALL 保留 `main` 上 AI 助手界面能力的全部既有行为；每项能力 MUST 归属且仅归属以下一层，不得在切换统一时间线时被省略或另复制一份状态：**对话时间线**（ChatAnywhere 正文流式/全模型逐字交付、思考/工具过程与进度行、产物/计划/授权/记忆交互卡、命令回执、页签/历史分隔、断流/终态提示、本地 echo）；**composer/host**（模型/深度思考/授权档位控件、发送区运行态与停止、线程队列/暂停、斜杠命令、能力盘 chips/autoAsk、上下文容量与 `/compact` 入口、历史入口、ChatAnywhere 渲染错误边界）；**页面呈现/写回端口**（navigate/域可见性、采纳/可见填入与不可见回退、写入效果/冲突/撤销入口、字段呈现）；**输入上下文**（页面身份、`page_state` 未保存标记、`prose_text`、`read_page_fields`、书情 brief）。页面字段保存与版本保护、草稿保护、IME/可访问性、效果/撤销/导航的业务语义 SHALL 沿用现有 requirement，不因时间线收敛改变。`main` 中已被当前分支替代的旧契约（旧会话级授权、旧独立停止/打断、旧会话文件存储）以当前替代 requirement 为准，不复活旧接口但 MUST 保持其替代能力。

#### Scenario: main 界面能力覆盖矩阵无遗漏

- **WHEN** 实现评审对照 `main` 的 `assistant-chat-ui` 和 `assistant-nav/effects/visible-write/panel-consolidate/dialog-prose/memory/writing-assistant` 中每个界面 requirement 检查归属
- **THEN** 每项都标有明确归属层、节点 kind/PresentationOp/host 或输入契约，以及 live/replay、无刷新和界面回归证据；任一能力无归属、无测试或切换后仅刷新/重进可见，change SHALL NOT 视为完成

#### Scenario: 非时间线能力不因收敛丢失

- **WHEN** 时间线替换完成后作家使用模型/深度思考/授权档位控件、流式中停止或发送新消息、能力盘 chips、斜杠命令 `/compact`、页面导航、采纳写入、撤销/覆盖冲突或正文 IME 输入
- **THEN** 行为、文案、快捷键、状态与 `main`/本分支替代 requirement 一致；仅底层通过统一 host/runtime 与 PresentationOp 接线，未出现第二份状态、额外刷新或缺失入口

#### Scenario: 页面上下文输入保持独立契约

- **WHEN** 作家在章视图、设定页或其它页面发送消息
- **THEN** `page_state` 的页面身份/未保存标记、章视图 `prose_text` 的取值时机、`read_page_fields` 的读取边界与书情 brief 注入均保持既有契约；时间线 decoder 不解析、不覆盖这些输入字段

### Requirement: 设定页与写作页的 AssistantPageBridge 接入

设定页各 `set:<panel>` 面板、写作页 `ch:<tab>` 章节工作台及无章选中时的 `vol` 卷纲工作台 SHALL 继续共用同一个助手 dialogue host，并通过挂载生命周期的唯一 `AssistantPageBridge` 注册当前页面身份/scope、threadKey、未保存标记与页面专属能力（仅写作章视图可用的发送时 `prose_text` getter、面板/芯片/autoAsk 的 ask 入口、action 分派、字段呈现 targets 与 host notice）。`Aui2Dock` SHALL 只消费当前 active bridge，SHALL NOT 为每个页面接收/保存 `autoAsk`、`hostNotice`、`getPageProse`、`pageUnsaved`、`onEffect(s)`、`onOpenAction`、`stream*Fields` 等回调 props；`NovelWorkspace` 与各页面/面板 SHALL NOT 将 `visibleRegistry` 逐层 prop 穿透。bridge 卸载后 SHALL 立即撤销，晚到呈现/事件不得落到其它面板或章节。所有页面动作仍走既有命令/提交链路与页面守卫，不因 bridge 获得旁路；对话内容仍只经统一时间线，页面专属 ephemeral notice 不落库。

#### Scenario: 设定面板与文风入口

- **WHEN** 作家在题材/世界/角色/主线/文风/伏笔等 `set:<panel>` 面板点击“让助手办”、文风 AI 芯片或 autoAsk，助手完成写回/采纳或存在冲突/不可见目标
- **THEN** ask 走与原手输相同的 submit/域校验；线程仍按 `set:<panel>` 保持并与其他面板隔离；当前面板的字段呈现/不可见回退/撤销与脏页导航守卫照旧；切换面板并卸载旧 bridge 后，旧呈现 op 不会在新面板播放

#### Scenario: 写作章节页签与正文上下文

- **WHEN** 作家在 `ch:og`、`ch:prose` 等章内页签对助手说话，或在无章选中的卷纲工作台（`vol` 线程）对话，或切换章节、生成失败、触发正文/卷纲/设定可见填入、agent switch_tab/navigate
- **THEN** `ch:<tab>` 的跨章线程语义与 scope 中的 `chapterRef` 保持；仅章视图发送时取当前编辑器正文作为 `prose_text`（空则不携带），非章视图不带该键；生成失败以临时 host notice 出现在当前对话且不写入历史；字段呈现由当前 bridge 的 target 解析并在不可见时按既有回退；页面 action 仍经原权限/脏页守卫；在途 run 不被新注册的 bridge 改归属

#### Scenario: 页面桥不成为第二份状态

- **WHEN** 页面注册/切换 bridge、收到用户 ask 或服务端呈现结果
- **THEN** bridge 只提供上下文与动作转发，不保存消息/run/卡片镜像、不调用快照刷新；所有可见事实仍由统一时间线/写入效果事件驱动
