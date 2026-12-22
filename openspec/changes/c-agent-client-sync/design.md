## Context

本 change 位于 `c-agent-runtime-sqlite` 之上，复用其 SQLite 会话/线程/事件/run/approval/inbox/interaction/scope 事件表。现状的后端事件只存在于 SSE 流与持久会话的两条路径，前端又在组件 refs 里维护镜像；`assistant-chat-ui` 的“新消息打断”、`assistant-visible-write` 的“直接写工具的重放门禁”等旧契约与本方案的持久队列/单写入路径冲突，必须在本 change 显式退役并改写（页面态 prose_text、计划卡断点续跑、页面操作 write_log 等）。

## Goals / Non-Goals

**Goals:**

- 让“服务端事实 + 会话/scope 双游标”成为唯一同步源；任何客户端都可从 snapshot/overview + events 恢复。
- 让 run、线程队列、授权、记忆交互、产物、消息的 live 与 replay 走同一状态机，消除组件状态漂移。
- 落定前台交互：线程级排队与四态暂停/held、继续命令、历史只读与清空、superseded 审批重确认、记忆确认六态、两种覆盖动作、手动重新发起。

**Non-Goals:**

- 不改正文生成/拆书等其它 AI 流的前端；不新增对话库；不重做卡片视觉体系。
- 不在此 change 定义策略/模型权限语义（`c-agent-policy-approval`）或上下文压缩算法（`c-agent-context-compaction`）；只消费其读模型与事件。

## Decisions

### 1. 快照 + 会话/scope 双游标事件流

服务端提供会话快照（当前会话/历史分页、当前 run、线程队列与 `queue_state`/`queue_reason`、待授权/待确认 memory interaction、产物/计划、上下文容量、书级授权、模型/思考设置、`lastEventCursor=(session_id, session_seq)`、user/book/thread scope 版本）与 `events(after)` 增量接口；快照和游标在同一读事务生成。SSE follow 只转发事件（会话内稠密 `session_seq`；global id 不跨会话解释）。跨线程状态走 `agent_scope_events`（`scope_type`=`user`/`book`/`thread`，`scope_id`，`scope_seq`，`type`，`payload_json`），覆盖 `grants.changed`、`thread.current_session_changed`、`thread.queue_state_changed`、`thread.queue_changed`、`user.profile_paused_changed`、`user.profile_cleared`、`book.memory_changed`、`interaction.changed`、`fence.changed`、`account.state_changed`。客户端为每个 scope 保存版本/游标并按增量拉取；任一游标落后保留范围时服务端返回 `snapshot_required`，客户端重取快照/overview，不得静默跳段。

替代方案：恢复“每次全量 GET /session + 对账”。长会话成本 O(n)、卡片仍可能漏；拒绝。

### 2. 暂态 assistant 流与 durable settlement

模型 token/思考/工具过程在运行中是客户端可见暂态帧（runId、messageId、attemptId、offset/序号），帧不推进 durable 游标、不入 `events(after)`。attempt 不逐 token 入历史，但按有界间隔/工具步边界/结束 settlement 持久化前缀；用户停止的已交付前缀先 flush 后作为 `cancelled` 落库；上游模型流失败为 `failed`；进程硬重启只恢复到最后一个检查点，并由服务端启动收口为 `interrupted`（`app_restart`）；预算耗尽为 `budget_exhausted`。**客户端订阅断开/关闭页面/SSE 错误只断订阅，不产生任何终态，也不渲染“已中断”**；重连先取 snapshot 再补事件。接受收据提供 `requestId→inboxId→runId→assistantMessageId` 映射，客户端不得自造服务端消息身份。

### 3. 单一归一化 store 与 reducer

前端按会话维护 store：messages、run、approvals、artifacts、plans、context、interactions；按线程维护 queue、`queue_state`/`queue_reason`、`current_session_id`；按书维护 grants；按用户维护画像暂停/清空、账号状态；每个 session/scope 各自保存游标。事件 reducer 只输入事件与当前 store，live/replay/gap repair 共用。组件只做渲染/提交动作；`Aui2Dock` 不再持有业务镜像 ref。事件带 `sessionId`（或由游标所属会话确定）和 `runId`，不读当前 tab。ChatAnywhere 仍是消息渲染层：store→ChatAnywhere 以稳定服务端 messageId 做增量 diff，只在切换会话时全量重挂；不把 ChatAnywhere 的内部状态当作第二份业务 store。历史分页由 store 管理。

### 4. 订阅归属与后台运行

run 属于发起线程/会话；切页签只切视图。前端在 Aui2Dock 生命周期外维护订阅管理器：书级 overview 提供各线程活跃 run、队列 `queue_state`/`queue_reason`、当前会话与 scope 版本，事件流按书多路复用并按 session/scope 游标补齐；刷新/组件重挂后仍能显示其它线程的后台 run。多窗口通过 scope 事件与 snapshot 收敛；不允许某窗口停在旧授权/旧队列/旧 current。发送键在 run 中仍可提交入队，停止是绑定 runId 的独立控件。

### 5. 线程队列、四态与继续命令

一个 `(user_id, novel_id, thread_key)` 线程同一时刻最多一个活跃 run（`running`/`waiting_approval`/`cancelling`），与当前会话无关；队列与深度按线程计。待处理状态为 `queued`（`thread_busy`/`concurrency_wait`）、`paused`（`user_stop`/`run_failed`/`budget_exhausted`）、`held_after_restart`（`app_restart`）、`held_after_logout`（`logout`/`account_switch`），全部计入默认 10 的线程队列深度；线程摘要持久保存 `queue_state`/`queue_reason`。停止当前 run → cancelled 并把全部待处理项转 paused/user_stop；成功完成仅在 `queued` 调度态自动下一条；失败/预算耗尽各自暂停；进程重启全部（含原 paused）转 held_after_restart；显式登出/换号转 held_after_logout，历史不删、新账号不可见；普通 401 不改队列/run。暂停/held 期间新提交未满时继承状态，不自动开始；队列满拒绝并保留输入；并发名额满则接受为 `queued` 等待空位自动开始。显式命令 `continue_one` 只释放队首一条启动新 run（其余保持暂停、最后一条释放后清除暂停），`continue_all` 全部恢复 queued 按序自动排空；两者幂等、有活跃 run 拒绝、每次创建新 run、不恢复旧审批/检查点。UI 按钮固定为“继续这一条”“全部继续（{N} 条）”，只在无活跃 run 且存在暂停/held 项时显示。

### 6. 历史会话、/new、/compact 与清空归档

每线程固定“历史会话”入口，读模型：session id、标题（首条用户消息或日期）、时间、归档状态、当前标记（来自 `current_session_id`），稳定分页游标，排除 `cleared_at` 墓碑。打开历史默认只读（无可用输入、卡不可操作），不改 current、不要求线程空闲。只有显式 `continue_session` 才设当前：仅当线程无活跃 run 且无任何待处理队列项（含 paused/held）时成功；否则固定文案拒绝并给“查看当前对话/查看队列”出口；成功仅改指针，不新建/不恢复 run/不搬队列；多窗口陈旧版本拒绝并提示“当前状态已变化，请刷新后再试”。`/new`、`/compact` 不写消息、不排队，且只在无活跃 run 且无待处理项时执行；成功/拒绝文案固定；`/new` 新建会话并归档旧的，回执指向历史入口；`/compact` 只压当前会话、保留原始消息、返回前后规模、回执不进历史。`clear_archived_session` 仅用于非当前未清空会话，确认弹层固定；删除该会话消息/过程/卡/计划/审批回执/待确认交互/压缩/来源/运行事件/归属队列项，以 `cleared_at` 墓碑隐藏；不删书级记忆/决策/画像/知识/当前会话/其他会话，不撤销作品写入；迟到操作返回已清空/不存在。

### 7. 审批、记忆交互与产物状态由服务端投影

审批卡以服务端 `agent_approvals` 投影：`pending/approved/denied/expired/cancelled/superseded`，绑定 `args_hash`、`preview_hash`、`target_versions_json`、`tool_policy_hash` 等；参数/实体版本/工具策略元数据变化时旧卡 `superseded`（文案“已失效 · 需重新确认”），保持只读预览，系统追加新 `pending` 卡并记录 `superseded_by_approval_id`/`supersedes_approval_id`；`expired`/`cancelled` 各用自己文案，不混用。不提供独立“撤销当前授权”入口；待批准只有允许/拒绝，活动 run 只有停止，改档只影响后续 run（切换确认提示“新档位从下一轮对话生效……”）。客户端不在 catch 里猜 denied，迟到/重复点击按服务端 409/幂等结果刷新。

记忆确认/敏感画像提案统一以 `agent_interactions`（kind `writing_rule_confirm`/`profile_proposal`）投影，六态 `pending/approved/denied/expired/superseded/withdrawn`；命令 `interaction_edit/approve/deny/withdraw` 带 revision 幂等；`pending` 不阻塞 run、不自动过期、刷新/重启仍可操作；可修改后以最终文本确认并保留原提案/终稿；六态徽标、按钮、脚注与回执文案固定；与授权卡严格区分。回放按真实终态，只读历史中的卡不可操作。

产物卡的 adopted/stale 由服务端计算；采纳是单条命令，事务内完成业务写、effect、卡状态和事件；前端不再做二次重试写。

### 8. 写入呈现、覆盖与撤销

- 服务端是唯一写入口。写工具/卡片采纳成功后由事件/结果驱动前端，可播放可见填入/高亮，但 SHALL NOT 再次调用字段保存。
- 页面有未保存编辑时，在应用服务端结果/刷新表单前，把将被替换的本地 dirty 字段快照到客户端内存撤销栈，给**非阻塞**提示（不等待确认、不暂停 run）。提示中两个动作语义分离：
  - “载入我的未保存草稿”：只把本地快照放回表单，不写服务端、不撤销服务端内容；只存在于页面挂载期，刷新/关闭/切书即丢；不写持久存储/队列/备份。
  - “撤销助手这次更新”：服务端 `undo_effect` 按 effect 恢复 before（若可撤销），版本保护；后续被修改则冲突提示不覆盖；可从服务端回执访问，不依赖页面挂载。点击撤销前若表单还有 dirty（含已载入草稿），先按同规则保留本地快照。
- 冲突矩阵：显式卡片采纳遇目标版本变化——允许 + 提示 + 保留撤销；自动授权直写遇本地编辑——允许覆盖 + 提示 + 撤销（硬地板除外）；**审批卡待批准阶段**参数/实体版本变化——`superseded` + 追加新卡，不按普通覆盖处理。硬地板始终先确认；不可撤销写入不得自动覆盖。
- 本地未保存草稿绝不进入服务端、队列或备份；队列项只记录未保存标记。`prose_text` 是待处理队列项提交快照（仅所有者、消费/移除/清空/删除即清），不是提示词/历史/日志/备份内容；旧“`prose_text` SHALL NOT 落库”表述改写，读取只在章视图发送时取编辑器值。

### 9. 计划卡与半截内容

计划卡数据来自服务端 plan 快照。应用重启或 run 终态后只恢复最近只读快照：未完成项可见（“还有 {N} 件没做”，“在做”项改“未完成”），不自动续跑、不恢复原 run/审批/检查点。终态徽标/说明区分已中断/已停止/本轮失败/达到用量上限；授权过期只在授权卡置 expired 并在计划/结果注明。已结束且仍有未完成项的计划卡，只在可输入当前会话提供“重新发起”：点击只预填可编辑说明并聚焦，不自动发送；发送才创建全新 run（新计划、新快照、新审批），旧计划保留为历史快照。退役一切“从断点继续/继续未完成/接着上次进度”的按钮、文案与命令；只读历史不提供该入口。半截助手正文保留已交付前缀并加未完成标记（未完成 · 已中断/已停止/失败/达到用量上限），只在服务端终态后出现。

### 10. 账号生命周期与认证失效

本地后端提供 `account.logout`/`account.switch`：先 fence、取消活动 run（cancelled，保留内容）、全部待处理项转 held_after_logout、保留历史/记忆/决策/画像，完成后客户端才清登录凭据与视图绑定；新账号看不到/不能执行旧账号数据；旧账号重登可继续/移除。

只有本地后端持久状态 `deleted=true` 才触发账号删除清理；客户端可查询含 `cleanup_status`（pending/failed/done）、错误与版本的账号状态并跨启动重放。普通 401/会话过期/配对失败只清凭据并回登录页（“登录已过期，请重新登录。”），不清助手数据/队列/run，不转 held，不显示删除文案。清理页固定：进行中“正在清理本机助手数据……”；失败“清理还没有完成，助手数据可能仍有残留。请重试清理。”+重试；只有 `cleanup_status=done` 才显示成功“账号已删除。助手对话、记忆、决策与画像已清理；作品仍保留在本机。”。成功前不得显示已清理；成功/失败都可重入，重试幂等；清理失败不退回 401 流程。成功时客户端清对应账号 store/缓存并回读作品保留；`account.state_changed` 让其它窗口收敛，旧队列/历史不再复活。

### 11. 事件与效果

写工具保留 `effect_domain` 等声明，效果事件由服务端写入/广播，包含 effectId、实体/字段、before/after、版本、undoable、回执身份；前端收到事件后按域刷新读模型，不再依赖 `run_end` 兜底或前端重放写。页面可见性不决定“是否写”，只决定“如何呈现”；不可见/未加载字段回退为刷新读模型。只有 undoable effect 提供撤销；服务端写链对每个可覆盖实体提供 adapter（文件型写走 staged apply/幂等 outbox），未接 adapter 的写不得自动覆盖。

## Risks / Trade-offs

- [前端状态重构面大] → 先以单一 store + reducer 包住现有 ChatAnywhere 视图；保留卡面组件；灰度 feature flag 切换事件协议。
- [事件游标/暂态 settlement 复杂] → 固定事件 fixture、live/replay 一致性测试、断线/乱序/重复事件故障注入；每 session/scope 游标持久化。
- [未保存页面覆盖策略与用户预期] → 提示非阻塞且两个动作明确分离；本地草稿只承诺页面挂载期；服务端撤销有版本冲突。
- [ChatAnywhere 内部状态与单一 store 冲突] → store 是唯一业务源，ChatAnywhere 作为消息渲染适配层；增量 diff + 稳定服务端 messageId；只在切换会话时全量重挂；queue/stop 使用独立渲染区/控件。
- [线程队列与 held 语义] → 四态持久化；暂停期间新提交继承；`continue_one` 逐条不排空；client 不自造 held/自动继续。
- [历史会话与清空] → `/new` 归档 + 历史入口只读/继续/清空；确认与墓碑防复活；当前会话无清空入口。
- [账号清理误伤] → 只有 `deleted` + `cleanup_status` 才能清理；普通 401 不清任何助手数据；成功/失败/重试有固定文案。
- [旧前端契约退役与回归] → 明确迁移清单，按 capability 删除/改写旧 requirements；更新 e2e/单测，保持功能 parity。
- [多窗口一致性] → 服务端状态唯一，客户端按 session/scope 游标收敛；关闭窗口不终止 run。

## Migration Plan

1. 后端先提供 snapshot/events/scope events/commands 端点，旧 `/chat` SSE 暂留兼容，事件形状以新 fixture 为准。
2. 前端新建 store/reducer 与订阅管理器（含 scope 游标），ChatAnywhere 视图接入；通过 feature flag 切换，保留旧路径回退。
3. 逐项替换可见写入/撤销/重放逻辑；更新 cards、queue、gate 状态与 e2e；删除旧 mirror/ref 与重复映射。
4. 旧事件 fixture/测试随新契约更新；`assistant-session` 旧重放字段、采纳后二次重试、旧镜像/refs 与旧自动保存路径在兼容期后删除；旧 `write_log` 撤销源、旧计划断点续跑、旧 prose_text 不落库、旧“撤销授权”残留清理。
5. 事件协议重放/故障注入、ChatAnywhere adapter 重挂、历史/分页/队列/后台 run/多窗口/账号清理测试齐全。
6. 设计原型先行，按 UX 标准核对文案/状态；灰度观察事件丢失率/重连成功/队列长度。

## Open Questions

无阻塞性问题。队列项是否支持排序拖拽属于 UI 细节，按原型确认；不改变数据协议。页面未保存草稿不跨刷新持久化；本地快照与通知仅承诺组件挂载期间。
