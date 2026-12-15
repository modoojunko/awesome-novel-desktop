# assistant-client-sync Specification

## Purpose
定义助手线程/会话在客户端与服务端之间的持久事实与实时投影契约：快照 + 会话/scope 双游标事件、暂态流与 durable settlement、提交幂等、线程级队列与运行、审批/记忆交互/产物状态投影、历史会话与账号生命周期的客户端收敛。

## Requirements

### Requirement: 会话快照与事件游标

服务端 SHALL 提供按会话的快照与按 `(session_id, session_seq)` 游标读取的增量事件流。快照 SHALL 在同一读事务内包含：历史消息/产物/计划当前状态、活跃 run（以及当前 attempt 的已交付前缀/offset，若仍在运行）、线程队列项与线程队列摘要 `queue_state`/`queue_reason`、待处理/已处理授权（含 `superseded` 与新旧卡关联）、当前作用域的待确认记忆交互及其服务端状态（历史终态经事件/回放读取）、线程 `current_session_id` 与归档会话分页、上下文容量、书级授权、模型/思考设置、最后事件游标，以及 user/book/thread 各 scope 的版本号；事件 SHALL 带会话内稠密 `session_seq`、类型与载荷，并标注所属会话/run（物理 global id 只作主键）。快照与游标 SHALL 在同一读事务生成。客户端 SHALL 以“snapshot + events(after session_seq)”重建任意会话状态；同一会话内事件读取 SHALL 连续、不重复、不跳号（global id 允许有空洞）；重连/刷新/多窗口 SHALL 使用同一游标补齐；游标超出保留范围时服务端返回 `snapshot_required`，客户端重取快照与 overview，不得静默跳段。

#### Scenario: 刷新后从游标补齐

- **WHEN** 作家刷新页面时服务端 run 仍在执行
- **THEN** 客户端先取 snapshot，再取该快照后的事件；最终看到与未刷新客户端一致的 run/消息/队列/授权状态

#### Scenario: 多窗口收敛

- **WHEN** 两个窗口打开同一会话且一个窗口提交了消息
- **THEN** 两个窗口都收到相同事件并收敛到同一队列/run 状态，不出现仅在本地存在的幽灵消息

#### Scenario: 事件截断后的补页

- **WHEN** 客户端游标落后到服务端已不保留最旧事件
- **THEN** 服务端返回 `snapshot_required`；客户端重取 snapshot/overview 后继续跟随，不静默丢段

#### Scenario: snapshot 与游标同一读事务

- **WHEN** 客户端刷新时服务端同时产生新事件
- **THEN** 收到的 snapshot 与 last cursor 对应同一事务边界；之后按游标补齐不丢不重

#### Scenario: 快照带容量与授权

- **WHEN** 客户端重新连接或打开新窗口
- **THEN** 容量估算、书级授权、待确认记忆交互、线程 queue_state/current_session 一并从服务端恢复，不依赖本地上次渲染

#### Scenario: 快照含 scope 版本

- **WHEN** 客户端打开快照时书级授权、线程队列摘要或画像暂停刚被另一窗口改变
- **THEN** 快照返回的是最新状态与对应 scope 版本号；客户端从该版本继续拉取 scope 事件，不先应用旧本地值

### Requirement: 跨线程 scope 事件与多窗口收敛

用户级、书级、线程级跨会话状态 SHALL 经 `agent_scope_events` 收敛：至少含 `scope_type`（`user`/`book`/`thread`）、`scope_id`、scope 内连续 `scope_seq`、`type`、`payload_json`。客户端 SHALL 分别为每个 scope 保存已消费游标与当前状态，并通过 scope 事件增量更新本地 store，不得只依赖 session 事件游标或一次性 snapshot。至少覆盖 `grants.changed`、`thread.current_session_changed`、`thread.queue_state_changed`、`thread.queue_changed`、`user.profile_paused_changed`、`user.profile_cleared`、`book.memory_changed`、`interaction.changed`、`fence.changed`、`account.state_changed`。scope 内 seq 稠密单调、物理 id 不跨 scope 解释；重复/幂等重放 SHALL NOT 重复产生本地状态变化；scope 游标落后已清理范围时服务端返回 `snapshot_required`，客户端重取 snapshot/overview。客户端 SHALL 按 book 多路复用订阅，并把 user scope（画像暂停/清空、账号状态）与 book scope（授权档位、记忆/交互）应用到所有受影响的会话视图；多窗口必须收敛到同一引用状态。

#### Scenario: 一个窗口改档另一个窗口收敛

- **WHEN** 一个窗口把书级授权档位从 confirm_each 切到 allow_book
- **THEN** 另一窗口按 book scope 的 `grants.changed` 更新选择器，不依赖重开对话或重新取会话快照

#### Scenario: 线程队列暂停与当前会话跨线程可见

- **WHEN** 一个窗口停止 run 使线程队列转 paused，或在历史面板继续另一会话
- **THEN** thread scope 的 `thread.queue_state_changed`/`thread.current_session_changed` 让同书 overview 与所有窗口显示新队列状态/当前标记，不残留旧 queued 或旧 current 值

#### Scenario: 画像暂停跨书收敛

- **WHEN** 作者在控制中心暂停画像学习
- **THEN** user scope 的 `user.profile_paused_changed` 更新其它书/窗口的画像状态显示，不靠会话游标猜

#### Scenario: scope 游标落后

- **WHEN** 客户端携带的 scope 版本早于该 scope 已清理的事件
- **THEN** 服务端返回 `snapshot_required`；客户端重取 snapshot/overview，不从中间片段拼状态

#### Scenario: 账号 scope 变更只作用于该账号

- **WHEN** 账号 A 的用户 scope 收到账号状态或画像变更事件
- **THEN** 只更新账号 A 的本地 store；切换账号后不把账号 A 的 scope 状态带给账号 B

### Requirement: 实时流与 durable settlement

模型 token、思考与工具过程 SHALL 以带 runId/messageId/attemptId 和序号/offset 的暂态帧实时呈现；暂态帧 SHALL NOT 推进 durable 游标、SHALL NOT 进入 `events(after)` 回放。长期历史 SHALL 只以 durable 的 assistant message/attempt 检查点、卡、工具事件为准；attempt 前缀 SHALL 在运行时检查点持久化。一个 attempt SHALL 最终有一个 settlement；run 终态只能是服务端确认的 `completed`、`cancelled`、`failed`、`interrupted`、`budget_exhausted`，settlement 到达后客户端 SHALL 用持久结果替换对应暂态内容，SHALL NOT 重复显示；用户停止的已交付前缀先 flush 后作为 `cancelled` 落库，上游模型流失败落 `failed`，进程重启收口落 `interrupted`（原因 `app_restart`）；**客户端订阅断开、关闭页面或 SSE 错误 SHALL NOT 产生任何终态，也不得触发“已中断”**。接受收据/事件 SHALL 提供 `requestId→inboxId→runId→assistantMessageId` 的稳定映射，客户端 SHALL NOT 自行生成服务端 assistant 身份。

#### Scenario: 暂态流结束

- **WHEN** 模型输出完成并写入 durable assistant message
- **THEN** 客户端以该消息替换暂态内容，正文不重复、不丢尾，刷新后只看到 durable 结果

#### Scenario: 上游流失败保留已交付前缀

- **WHEN** 上游模型流在已有一部分文本交付后发生错误
- **THEN** 服务端先 flush 已交付前缀，再以 `failed` 终态落库；客户端显示失败与未完成标记，不把半截当完整回复

#### Scenario: 客户端断开不产生终态

- **WHEN** run 执行期间客户端网络断开、关闭订阅或关闭页面
- **THEN** 本地只显示“连接断开，正在重新连接…”并进入补齐流程；服务端 run 仍为活跃，客户端恢复后按 cursors 补齐，SHALL NOT 出现 `interrupted` 或终态

#### Scenario: 重复/乱序暂态帧

- **WHEN** 客户端收到重复或乱序（按 attempt/offset 识别）的暂态帧
- **THEN** 仍能收敛到正确的最终消息，不产生重复段落或负进度

#### Scenario: 暂态帧不污染游标

- **WHEN** 客户端在 run 中收到大量暂态帧后断开并重新连接
- **THEN** 游标只由持久事件推进；重新连接不会因暂态帧号造成 gap 或重复回放

#### Scenario: 消息身份映射

- **WHEN** 本地提交后收到接受收据和 run/assistant message 事件
- **THEN** 客户端以服务端 messageId（及其 session seq）替换本地占位，不保留自造的唯一 assistant id

### Requirement: 终态文案与半截内容呈现

客户端 SHALL 只按服务端终态事件决定 run 结束文案，并区分：用户停止 → `cancelled`（“已停止”）、模型/工具错误 → `failed`（“失败”）、服务端确认的进程重启收口 → `interrupted`（“已中断”）；达到每 run token 或已启用成本上限 → `budget_exhausted`（“达到用量上限”，不得显示为成功或用户停止）；正常结束 → `completed`。`waiting_approval`/`cancelling` 仍算活跃 run，不得提前显示“已停止/失败”。终态后，半截助手正文 SHALL 保留已交付前缀并加未完成标记与原因，不删除、不截断成看似完整，不以“已完成”徽标呈现；标记分别使用“未完成 · 已中断”“未完成 · 已停止”“未完成 · 失败”“未完成 · 达到用量上限”，且只在服务端确认终态后出现。授权过期只把授权卡置 `expired`（“已过期 · 这一步没有执行”）；若本轮因此未完成，按真实 run 终态显示并在计划/结果处注明“等待确认的授权已过期，这一步没有执行”。`interrupted` 与 `failed`、`cancelled`、`expired`、`superseded` SHALL NOT 混用。

#### Scenario: 进程重启后显示已中断

- **WHEN** 服务端启动时把上一实例的活跃 run 收口为 `interrupted`
- **THEN** 客户端收到终态事件后显示“已中断”与未完成标记；未完成计划项显示未完成，不自动续跑

#### Scenario: 用户停止显示已停止

- **WHEN** 作者停止当前 run
- **THEN** 终态为 `cancelled`，显示“已停止”而不是“失败”；已生成内容保留并带未完成标记

#### Scenario: 失败与中断不混用

- **WHEN** 模型或工具报错，或服务端确认进程重启
- **THEN** 前者显示“失败”，后者显示“已中断”；两者的重试/重新发起入口与文案不同

#### Scenario: 预算耗尽不是成功

- **WHEN** run 达到每 run token 或已启用成本上限收口
- **THEN** 显示“已达到单次用量上限（{limit_tokens} tokens）”或费用上限文案与未完成标记；不显示成功或用户停止，队列按 `budget_exhausted` 暂停

#### Scenario: 授权过期只影响授权卡

- **WHEN** 一轮因等待确认的授权已过期而未完成
- **THEN** 授权卡显示“已过期 · 这一步没有执行”；run 按真实终态显示，并在计划/结果处补“等待确认的授权已过期，这一步没有执行”

#### Scenario: 半截内容保留

- **WHEN** 一个已交付部分正文的 run 进入任一非成功终态
- **THEN** 正文前缀仍可见并有对应未完成标记，刷新/回放后状态一致，不补成完整回复

### Requirement: 提交幂等与入队回显

客户端提交消息/命令 SHALL 携带 `requestId`；服务端 SHALL 对该 id 幂等，接受后返回收据与队列项/run 身份；run 启动/assistant message 创建时提供稳定映射。队列项 SHALL 持久化提交上下文（页面/焦点/未保存标记/`prose_text`/tool_hint/模型/思考），出队执行时使用该快照。客户端 SHALL 在提交到接受收据之间显示本地提交 echo；收到接受收据后按 `requestId` 映射为持久队列项/run，不得留下服务端不存在的用户消息；队列项出队产生 durable user message 后用服务端 messageId/seq 替换；reload 后 SHALL 完全从 durable 记录重建。失败/拒绝/取消 SHALL 有可区分状态与重试出口，SHALL NOT 留下幽灵消息。队列已满时 SHALL 拒绝并保留输入框原文，显示“这个对话的待处理消息已满（上限 {queue_limit} 条）。请等前面的消息处理完，或先移除一条，再发送。”和“查看队列”入口；不得自动顶掉旧项，也不得自动重试。并发名额满且队列未满时 SHALL 接受为 `queued` 并显示“当前已有 {user_limit} 个助手任务在运行，这条已排队，有空位后自动开始。”或“这本书已有助手在运行，这条已排队，有空位后自动开始。”；线程队列处于暂停/held 时新提交 SHALL 继承暂停/held，成功文案为“已加入待处理队列（队列当前已暂停/已暂挂）。”，不得写“已发送/已开始”。

#### Scenario: 重复点击不重复插入

- **WHEN** 作家因网络抖动重试同一提交 requestId
- **THEN** 服务端只接受一条消息/队列项；客户端只显示一个最终消息/队列项

#### Scenario: 被拒绝的提交

- **WHEN** 服务端因队列上限/权限/维护 fence 拒绝提交
- **THEN** 客户端显示明确拒绝原因与可操作出口，原 echo 标记未接受而不是继续显示为已发送；队列满时输入框原文保留

#### Scenario: 接受收据映射到队列项而非幽灵消息

- **WHEN** 线程有活跃 run，作家发送一条被接受的新消息
- **THEN** 客户端按 requestId 显示该持久队列项（不显示为已发送的用户消息）；出队后替换为服务端 durable 用户消息

#### Scenario: 提交收据继承暂停状态

- **WHEN** 线程队列为 paused/held 且未满时作者再提交
- **THEN** 提交被接受并继承当前暂停/held 状态与原因，显示“已加入待处理队列（队列当前已暂停/已暂挂）”，不自动开始

#### Scenario: 队列满不丢草稿

- **WHEN** 线程待处理队列达到上限时作者发送
- **THEN** 不创建队列项/消息/run；输入框保留原文，显示队列已满原因与“查看队列”入口，可先移除一条再发送

### Requirement: 线程队列持久状态与继续命令

客户端 SHALL 直接消费服务端线程队列状态并渲染：队列项使用 `status` 与 `status_reason`，线程摘要使用 `queue_state`/`queue_reason`（与所有待处理项一致）；状态为 `queued`（含等待原因 `thread_busy`/`concurrency_wait`）、`paused`（原因 `user_stop`/`run_failed`/`budget_exhausted`）、`held_after_restart`（`app_restart`）、`held_after_logout`（`logout`/`account_switch`）。四态全部计入线程队列深度、不占活跃 run 名额；队列按线程计，切换当前会话不重置、不复制、不分别计数。客户端 SHALL NOT 自造本地“held”或自动继续。文案固定：`paused`+`user_stop`“已停止当前回复，后面还有 {N} 条消息，已暂停发送。”；`run_failed`“上一条没有完成，后面 {N} 条消息已暂停。”；`budget_exhausted`“本轮已达到用量上限，后面 {N} 条消息已暂停。”；`held_after_restart`“应用重新打开后，{N} 条待处理消息已暂停，不会自动发送。”；`held_after_logout`“已退出账号，{N} 条待处理消息已暂停；重新登录后可选择继续或移除。”；`queued` 显示“排队中”，并发等待时“当前并发名额已满，已排队，有空位后自动开始。”。暂停/held 时客户端只提供“继续这一条”（`continue_one`）和“全部继续（{N} 条）”（`continue_all`）两个显式命令，且仅在线程没有活跃 run 且存在暂停/held 项时可用；有活跃 run 时提示“当前回复还未结束，等它结束后再继续。”。`continue_one` 只释放最前面尚未开始的待处理项并新建一个 run，其余项保持原 `paused`/`held_*` 状态与原因不自动开始（最后一条被释放后暂停状态清除），回执“已继续这一条；其余 {N} 条仍保持暂停，不会自动发送。”；`continue_all` 把全部待处理项恢复为可调度 `queued` 并按顺序自动执行，回执“已恢复队列，将按顺序自动发送。”；中途停止/失败/预算按新原因重新暂停。两个命令均幂等；重复点击/多窗口并发只启动一次，迟到点击按服务端状态刷新；继续只创建新 run，SHALL NOT 恢复旧 run、旧审批、旧检查点或旧工具结果。停止 SHALL 绑定具体 `runId`（不是 session），经服务端 `cancel_run` 取消当前 run 并把全部待处理项转 `paused/user_stop`；正常成功且队列处于 `queued` 调度态才自动下一条；客户端 SHALL NOT 因切换页签/断线/关闭 SSE 隐式停止。队列项 SHALL 支持编辑（替换提交快照、不改变项数/顺序）与移除（立即释放名额），并保留提交时的 session 归属；编辑/移除也走幂等命令。

#### Scenario: 停止正在执行的 run

- **WHEN** 作家在当前线程点击停止
- **THEN** 客户端对所属 runId 发取消命令并显示队列已暂停；每项转 `paused/user_stop`，收到终态事件后消息/队列/按钮收敛，已产出内容保留

#### Scenario: 重启后 held 需确认

- **WHEN** 有排队输入时应用重启
- **THEN** 队列显示“应用重新打开后，{N} 条待处理消息已暂停，不会自动发送。”；仅有“继续这一条”“全部继续（{N} 条）”与移除入口，未点击前不发送

#### Scenario: 登出/换号 held

- **WHEN** 作者显式登出或切换账号
- **THEN** 旧账号队列转 `held_after_logout` 并显示对应文案；新账号看不到/不能执行旧队列，旧账号重新登录后仍可继续或移除

#### Scenario: 暂停期间新提交继承暂停

- **WHEN** 线程队列为 paused 或 held 且未满时作者再提交
- **THEN** 新项进入同一线程并继承 paused/held 状态与原因，不自动开始；若已满则按队列满拒绝

#### Scenario: 继续这一条只放一条

- **WHEN** 队列有 3 条 paused 项且当前无活跃 run，作者点“继续这一条”
- **THEN** 只释放最前面一条启动新 run；其余两条仍显示原暂停/held 状态，成功后也不会自动开始；最后一条被释放后线程暂停状态清除

#### Scenario: 全部继续按顺序自动排空

- **WHEN** 队列有 3 条 paused/held 项且当前无活跃 run，作者点“全部继续（3 条）”
- **THEN** 三条转 queued 并按顺序自动执行；中途停止/失败/预算耗尽按对应原因重新暂停剩余项

#### Scenario: 继续命令幂等

- **WHEN** 同一继续命令被重复提交或两个窗口同时点击
- **THEN** 同一项只启动一次，另一个请求返回原结果或在活跃 run 存在时被拒绝；客户端按服务端状态刷新

#### Scenario: 并发满排队的自动启动

- **WHEN** 线程无活跃 run 且队列未满，但每用户/每书并发名额已满
- **THEN** 新提交被接受为 queued 并显示等待并发原因，不显示暂停；名额释放后自动开始，客户端无需点继续

#### Scenario: 队列编辑与移除

- **WHEN** 作者编辑或移除一条待处理队列项
- **THEN** 编辑替换该提交快照且项数/顺序不变；移除立即释放名额并刷新队列；已移除项不会被执行

#### Scenario: 切换当前会话不复制队列

- **WHEN** 同线程从当前会话切到另一归档会话
- **THEN** 队列项、队列深度与暂停状态仍是同一线程的同一组，不新建第二套队列，也不产生第二个活跃 run

### Requirement: 线程结构命令、历史会话与清空归档

每书/线程助手 dock SHALL 有固定“历史会话”入口；客户端 SHALL 由服务端读模型渲染列表：每项含 `session_id`、标题（首条用户消息或日期）、`created_at`、`updated_at`、归档状态与当前标记（`current_session_id`），按最近活动倒序并用稳定分页游标（opaque cursor + limit）加载，不拉取已清空（`cleared_at`）会话。当前标记 SHALL 来自服务端快照/`thread.current_session_changed`，不得由客户端本地状态推断。历史会话默认只读：不显示可输入框，其待确认/授权卡不可操作，打开不改当前会话、不要求线程空闲。只有作者显式“继续此对话”（`continue_session`）才把它设为当前会话；该命令仅在同一线程没有活跃 run 且没有任何待处理队列项（四种状态均算）时成功；有活跃 run/队列时拒绝并提示“这个页签还有助手在运行，或还有待处理消息，暂时不能继续这段历史对话。请等它结束，或先停止并处理完这些消息。”并提供“查看当前对话/查看队列”出口。成功回执“已继续这段对话，并设为当前对话；原来的当前对话已保存到‘历史会话’。”，仅更新当前指针，不新建会话、不恢复旧 run/审批、不搬旧队列；成功或失败后客户端立即刷新当前/归档列表与输入绑定。若服务端因多窗口并发返回当前指针已变，客户端显示“当前状态已变化，请刷新后再试”，不得悄悄切为当前。

`/new` 与 `/compact` SHALL 是显式命令，不进消息历史也不进队列；仅在没有活跃 run 且没有待处理队列项时执行，否则拒绝并给出口。`/new` 拒绝有活跃 run 文案“这一轮还在运行，暂时不能新建对话。请等它结束，或先停止当前回复。”，有队列文案“还有 {N} 条待处理消息，不能新建对话。请先处理或移除它们。”，成功“已新建对话。上一段对话已保存到‘历史会话’，可以回看、继续或清空。”并在同一线程新建空会话、更新当前指针；`/compact` 拒绝文案“现在还不能压缩上下文：请先等这一轮结束，并处理完待处理消息。”，成功“已压缩当前对话：约 {before} → {after} tokens。原始消息仍保留。”，失败“压缩没有完成，当前上下文没有改变，可以重试。”，无可压缩内容“当前对话还没有可压缩的内容。”；回执不进入消息历史、`/compact` 不改当前指针/归档、不新建会话、失败不留残缺摘要；命令幂等重试不重复新建或压缩。

清空归档会话（`clear_archived_session`）只允许非当前且未清空的会话；当前会话不提供清空入口。清空不要求线程空闲，不取消当前 run、不影响当前队列或其它会话。确认弹层标题“清空这段对话？”，正文“将永久删除这段对话中的消息、过程、卡片和待确认内容，无法恢复。不会删除书稿、设定、知识库、书级记忆、书级决策或作家画像，也不会撤销已经写入作品的内容。当前对话不受影响。”，按钮“清空对话”“取消”。成功后显示“已清空这段对话。”并从历史列表消失；迟到继续/授权/清空按“会话已清空/不存在”拒绝并刷新，不得复活。`/new` 回执 SHALL 指向“历史会话”入口。

#### Scenario: /new 后旧对话可找回

- **WHEN** 作家执行 `/new` 并收到开新对话回执
- **THEN** 历史入口可看到旧会话并可只读回看；旧会话未被删除，当前标记在新会话上

#### Scenario: 继续历史会话

- **WHEN** 线程无活跃 run 且队列为空，作家在历史入口显式“继续此对话”
- **THEN** 该会话成为当前会话，消息/事件游标/输入绑定切换；原当前会话保留在历史；不恢复旧 run/旧审批

#### Scenario: 历史会话只读

- **WHEN** 作家只打开某条归档会话查看
- **THEN** 输入区不可用，未决授权/交互卡只读，当前指针不变；线程有活跃 run 也不阻止打开查看

#### Scenario: 历史继续被活跃 run 拒绝

- **WHEN** 线程有活跃 run 或任一待处理队列项时作者点“继续此对话”
- **THEN** 命令被拒绝并显示固定提示与“查看当前对话/查看队列”出口；当前会话指针不变，客户端刷新真实状态

#### Scenario: 历史继续冲突刷新

- **WHEN** 另一窗口先改了当前会话，本窗口的继续命令携带陈旧指针
- **THEN** 服务端拒绝；客户端显示“当前状态已变化，请刷新后再试”并重新拉取线程状态，不悄悄改本地 current

#### Scenario: 历史分页与当前标记

- **WHEN** 线程有超过一页的归档会话
- **THEN** 客户端用稳定分页游标逐页加载，列表按最近活动排序；当前会话标记来自服务端快照，清空的会话不出现

#### Scenario: /new 仅在空闲时成功

- **WHEN** 线程有活跃 run、有待处理队列（含 paused/held）或为空闲
- **THEN** 前两者按固定文案拒绝且不创建会话/不改指针/不归档/不清队列；空闲时新建空会话、更新当前并归档旧会话、队列不迁移

#### Scenario: /compact 守卫与不进入历史

- **WHEN** 线程有活跃 run 或有待处理队列，或空闲时执行 `/compact`
- **THEN** 前两者拒绝且不写压缩记录；空闲时只压缩当前会话、返回前后规模、原始消息保留；命令与回执不进入消息历史，失败不留残缺摘要

#### Scenario: 清空归档会话需确认且范围受限

- **WHEN** 作家确认清空某条归档会话
- **THEN** 确认弹层按固定文案展示；只删除该会话消息/过程/卡片/计划/审批回执/待确认交互/压缩/来源回放/运行事件及归属它的队列项；书级记忆/决策/画像/知识/当前会话/其它历史保留，且不撤销已写入作品的改动

#### Scenario: 当前会话不可清空

- **WHEN** 历史面板看到当前会话
- **THEN** 不显示清空入口；当前会话只能先 `/new` 归档后再清空

### Requirement: 授权卡与产物卡以服务端状态为准

授权卡 SHALL 由服务端 approval 记录投影，状态为 `pending`/`approved`/`denied`/`expired`/`cancelled`/`superseded`；客户端 SHALL 以事件/快照更新状态，SHALL NOT 把网络失败当作用户拒绝或自行推断过期。一张审批卡只绑定一个 run 内一个具体工具调用的一步；服务端绑定 `args_hash`、`preview_hash`、`target_versions_json`、`tool_policy_hash` 等（以 run 启动快照为准）；参数 hash、目标实体版本或工具策略元数据任一变化时，旧卡 SHALL 为 `superseded`、只读、不得批准/拒绝/执行，系统在同会话追加新的 `pending` 卡并记录 `superseded_by_approval_id`/`supersedes_approval_id`。客户端 SHALL 区分四类不可执行态：`superseded` 徽标“已失效 · 需重新确认”、正文“这一步的内容已经变化，之前的授权不再适用。请在新的授权卡上确认后才会执行。”，点旧卡只提示“这张授权卡已经失效，请查看新的授权卡。”；`expired`“已过期 · 这一步没有执行”；`cancelled`“已取消 · 这一步没有执行”；`denied` 按服务端真实状态显示“已拒绝 · 这一步没有执行”。新卡顶部 SHALL 标注“内容已变化，请重新确认。”与“由上一张授权卡更新而来”。迟到点击/重复批准 SHALL 收到 409/幂等结果并按服务端状态刷新，不得显示成批准成功。本版本 SHALL NOT 有独立的“撤销当前授权”按钮、入口或事件；待批准卡只有“允许”“拒绝”，活动 run 只有“停止”，改低档位只影响后续 run。

产物卡 SHALL 使用服务端计算的 adopted/stale 状态与目标版本；采纳 SHALL 通过单条命令完成后，客户端只按结果/事件更新，不再执行二次写入；客户端不自行推算 adopted/stale。审批卡与产物卡 SHALL 使用真实卡面并可在回放中按真实终态显示。

#### Scenario: 授权结果事件

- **WHEN** 授权卡被批准/拒绝/超时/取消或 run 停止
- **THEN** 卡面按服务端事件更新为对应终态；迟到的点击被拒绝并刷新状态

#### Scenario: 历史授权卡回放

- **WHEN** 重新打开会话看到历史授权卡
- **THEN** 仅当前会话中仍 pending 的卡可按规则操作（等待授权的 run 可以是 `waiting_approval`），只读历史中的卡不可操作；其余按服务端真实终态显示，不一律显示“已失效”

#### Scenario: 产物卡采纳

- **WHEN** 作家点击产物卡采纳
- **THEN** 服务端在同一命令中写业务、记 effect、更新卡状态并发出事件；客户端按事件显示 adopted，刷新不是另一条写路径

#### Scenario: 审批 superseded 旧卡只读

- **WHEN** 待批准期间参数 hash、目标实体版本或工具策略元数据发生变化
- **THEN** 旧卡显示“已失效 · 需重新确认”并移除可点的允许/拒绝；旧预览仍可展开复盘；点击旧卡只提示查看新卡

#### Scenario: 新卡追加并关联旧卡

- **WHEN** 服务端为变化后的预览追加新审批卡
- **THEN** 新卡停在同一会话时间线并显示“内容已变化，请重新确认。”“由上一张授权卡更新而来”；旧卡保留在原位、只读、不被替换或改写

#### Scenario: 迟到点击旧卡得到真实状态

- **WHEN** 作家点开已 `superseded` 的旧卡或提交旧卡的批准命令
- **THEN** 服务端拒绝并返回当前真实状态；客户端刷新为只读终态，不把旧卡显示成可批准或批准成功

#### Scenario: expired 与 cancelled 和 superseded 区分

- **WHEN** 授权卡到期/进程重启，或 run 被停止
- **THEN** 分别显示“已过期 · 这一步没有执行”“已取消 · 这一步没有执行”，与“已失效 · 需重新确认”文案、状态、按钮完全不同

#### Scenario: 没有撤销当前授权入口

- **WHEN** 作家查看授权卡、运行中 run 或档位选择器
- **THEN** 不出现“撤销当前授权/撤销本次授权”按钮或入口；只有待批准卡“允许/拒绝”、活动 run“停止”与档位（仅后续 run 生效），且 stop 不改写书级授权

### Requirement: 记忆确认与敏感画像提案交互

客户端 SHALL 以服务端 `agent_interactions` 记录（`id`、`kind`=`writing_rule_confirm`/`profile_proposal`、`payload_json`、`source_message_id`/`source_run_id`、`consent_kind`/`consent_message_id`、`status`、`decided_at`/`decided_by`、`superseded_by_id`、`revision`）投影写作规矩确认卡与敏感画像提案，不得以本地状态作为回放/多窗口事实源。客户端 SHALL 渲染六态及固定徽标：`pending` 可操作；`approved` 写作规矩“已记住 · 用于正文”、画像“已写入作家画像 · 仅用于助手起草”；`denied`“未记住”；`expired`“已失效 · 依据已变化”；`superseded`“已由新的确认卡替代”并提供新卡入口；`withdrawn`“已撤下，未保存”。`pending` 按钮：写作规矩“确认并记住”/“不记住”/“修改”/“撤下”，画像“确认并写入画像”/“不写入”/“修改”/“撤下”；点“修改”进入可编辑态，确认按钮“按修改后的内容确认”/“按修改后的内容写入画像”，提示“你可以改到满意再确认；确认后以你修改后的文字为准。”；取消编辑不改服务端状态。作者修改后确认以最终文本写入并保留原提案，已确认卡显示“已按你的修改记住：{最终文本}”并可折叠查看“原提案：{原文}”。终态卡只读、无操作按钮、不得再次编辑。确认/拒绝/撤下/修改 SHALL 调用 `interaction_edit`/`interaction_approve`/`interaction_deny`/`interaction_withdraw` 幂等命令并带 `revision`；迟到/重复/多窗口冲突按服务端“已处理/已失效”结果刷新，失败显示可重试不伪装成功。`pending` 不因时间、刷新或进程重启自动过期，也不绑定 run、不进入 `waiting_approval`、不阻塞 run 或输入框；确认成功提示“已记住，下一次对话或正文生成时生效；这一轮已发出的内容不变。”，画像“已写入作家画像，后续助手起草会使用；不会进入章节正文生成。”，拒绝“未记住，不会用于后续对话或正文生成。”。卡片脚注 SHALL 显示“只有你本人明确要求记住，或在这里确认，才会保存。助手自己说‘你同意了’、引用或转述书稿/知识库里的话不算。”，敏感画像提案固定提示“这类信息会先让你确认；确认前不会写入作家画像。”，可验证的作者指令保存回执显示“已按你这条消息里的明确要求记住：{摘要}。用于：正文与对话 / 仅用于对话。可查看、修改或停用。”；不向用户展示 `memory_consent`、message id 等内部名。只读历史会话中的卡片 SHALL 不可操作，需先按“继续此对话”守卫成为当前会话。记忆确认卡 SHALL 使用真实卡片/notice，与授权卡在视觉与语义上区分：它不授权工具执行、不等待本轮授权、不出现“等待确认才能继续本轮”。旧版记忆迁移后的“笔记（只用于对话）”告知与逐条“设为写作规矩”确认入口由 `assistant-memory` 承载，客户端不得自动提升。从迁移/备份种子导入的已决确认卡只作为只读历史回执显示；完整备份不导出 pending 交互、恢复后不恢复为可操作卡，旧数据不自动生成可操作 pending。

#### Scenario: 迁移种子中的确认卡只读

- **WHEN** 历史数据/备份恢复种子带有一条已决确认卡或旧 pending 交互
- **THEN** 已决卡按真实终态只读回放；备份中的 pending 不恢复为可操作卡，客户端也不把旧数据自动提升为 pending
#### Scenario: pending 在刷新与重启后仍可操作

- **WHEN** 一条写作规矩确认卡或画像提案处于 pending 时刷新页面、重开应用或在新窗口打开
- **THEN** 卡片仍为 pending 且按钮可用；snapshot/事件投影与服务器一致，不套用审批卡的 expired

#### Scenario: 六态徽标与终态只读

- **WHEN** 交互分别处于 approved/denied/expired/superseded/withdrawn
- **THEN** 客户端按各自固定徽标显示且无确认/拒绝/修改/撤下按钮；superseded 可跳到新卡

#### Scenario: 修改后确认保留原提案

- **WHEN** 作者点“修改”，改写文本后点“按修改后的内容确认”
- **THEN** 服务端以最终文本保存并置 approved；卡片显示“已按你的修改记住”并可查看原提案；不产生第二张卡

#### Scenario: 取消编辑保持原 pending

- **WHEN** 作者进入“修改”后取消编辑
- **THEN** 卡片仍显示原提案与 pending 按钮，未调用确认，也未修改服务端内容

#### Scenario: 多窗口终态收敛

- **WHEN** 一个窗口拒绝/确认一条 pending 交互，另一个窗口旧界面仍显示按钮
- **THEN** 后者经 `interaction.changed`/scope 事件收敛到终态；再点击按幂等返回已处理并刷新，不重复写

#### Scenario: 交互失败可重试

- **WHEN** 确认/拒绝命令因网络或服务端暂时失败
- **THEN** 卡片保持 pending 并显示可读错误与重试；不伪标 approved/denied

#### Scenario: 确认不阻塞 run

- **WHEN** 一轮对话产生 pending 写作规矩确认卡
- **THEN** run 不进入 waiting_approval、不暂停、输入可继续；确认前不写入也不注入当前 run，确认后只影响后续 run/生成

#### Scenario: 确认与拒绝回执文案

- **WHEN** 作者确认或拒绝一条 pending 交互
- **THEN** 显示确认/画像/拒绝的固定“下一次生效”文案；不显示“等待确认才能继续本轮”

#### Scenario: 证据脚注与敏感提案提示

- **WHEN** 卡片显示 pending 写作规矩或敏感画像提案
- **THEN** 分别显示对应脚注/固定敏感提示；成功保存的作者明确指令回执显示摘要与用途，不暴露内部字段名

#### Scenario: 只读历史中的确认卡不可操作

- **WHEN** 作者打开归档历史会话看到其中的未决确认卡
- **THEN** 卡片只读且不显示可点按钮；先按“继续此对话”成功后才可按服务端状态操作

#### Scenario: approved 后管理清空不改写历史

- **WHEN** 一条已 approved 的写作规矩之后在“设定 › 写作记忆”被停用或清空
- **THEN** 确认卡仍显示 approved 历史事实，管理页显示当前不再有效；不把卡片改回 pending 或 denied

### Requirement: 单一客户端状态与 live/replay 等价

前端 SHALL 使用按会话归一化的状态模型和单一事件 reducer；实时事件、回放事件、缺口修复事件 SHALL 走同一映射/卡面注册表。store SHALL 同时包含按 session 的 messages/run/approval/artifact/plan/context、按 thread 的 queue 与 `current_session_id`、按 book 的 grants、按 user 的画像暂停/账号状态，以及每个 session/scope 的游标；线程级状态不得按会话复制。ChatAnywhere SHALL 作为消息渲染适配层消费 store（稳定服务端 messageId、增量 diff、仅切会话全量重挂），组件 SHALL NOT 持有另一份业务镜像/线程 ref 来写事件；切换线程/组件重挂不得改变已归属 run 的事件落点。事件乱序、重复、丢失后补齐 SHALL 收敛到与完整回放相同状态。

#### Scenario: live 与 replay 等价

- **WHEN** 同一轮对话分别通过实时流和重新打开会话的方式加载
- **THEN** 消息、过程卡、产物卡、授权卡、确认卡状态逐字段一致

#### Scenario: 组件重挂不串线程

- **WHEN** 作家在一次运行中切走页签再切回（或切换视图导致 dock 重挂）
- **THEN** 事件仍按发起会话归属；不会写入错误线程，切回后状态完整

#### Scenario: 线程级队列不在会话间重复

- **WHEN** 同线程切换当前会话后读取 store
- **THEN** 只存在一份线程队列与 queue_state，不在每个 session 下复制队列

### Requirement: 多会话订阅与后台运行可见

客户端 SHALL 在 Aui2Dock 组件生命周期外维护订阅管理器；服务端 SHALL 提供书级 overview（各线程活跃 run/待处理队列摘要 `queue_state`/`queue_reason`/当前会话/scope 版本）与按会话/scope 的事件流，使切换页签、刷新或组件重挂后仍能看到其它线程的活跃 run/队列摘要。事件仍按 sessionId/runId/scope 归属；客户端 SHALL NOT 因切换页签取消后台 run，停止须按 runId 明确提交。背景线程进入终态或队列状态改变时，overview 与 scope 事件 SHALL 及时更新所有窗口；断线重连先用快照/overview 对齐，之后按游标补齐。

#### Scenario: 刷新后看到后台 run

- **WHEN** 作家在 A 线程运行中刷新页面
- **THEN** 订阅管理器从书级 overview/snapshot 恢复 A 线程的活跃 run/队列摘要；用户可回到 A 线程查看结果或按 runId 停止

#### Scenario: 后台运行标记不随组件卸载丢失

- **WHEN** 作家切换视图导致 dock 卸载
- **THEN** 订阅管理器保持活跃会话/scope 事件；重新挂载后不丢失后台 run 标记或队列

#### Scenario: 后台 run 在切页后仍可见

- **WHEN** 作家切到另一个页签，原线程 run 继续执行
- **THEN** 原线程保留运行状态/队列；后续事件不会写入新页签的消息流，overview 仍显示该线程运行摘要

### Requirement: 账号登出、切换与 deleted 清理客户端契约

客户端 SHALL 通过本地后端受控命令 `account.logout`/`account.switch` 完成显式登出/换号（不能只清 localStorage）：命令成功后服务端已取消该账号活动 run、全部待处理项转 `held_after_logout`（原因 `logout`/`account_switch`）并保留历史/记忆/决策/画像；客户端随后清登录凭据与本地 store，显示“已退出账号；助手历史仍保留，待处理消息已暂挂。”。新账号 SHALL 只看到自己的历史/队列，不得显示或执行旧账号数据。唯一允许清理助手数据的信号是本地后端持久账号状态 `deleted=true`（含 `cleanup_status`：`pending`/`failed`/`done`、错误与版本，可跨启动查询/重放），客户端不得从 401/本地 token 过期/配对失败/主动登出推断删除。普通 401/会话过期/配对失败 SHALL 只清登录凭据并回登录页，显示“登录已过期，请重新登录。”；不得清助手会话/历史/队列/记忆/决策/画像，不取消 run、不把队列转 held、不显示账号删除文案。`deleted=true` 时客户端 SHALL 进入固定的“账号已删除”清理状态并跨启动保留：`cleanup_status` 非 done 显示“正在清理本机助手数据……”或失败文案“清理还没有完成，助手数据可能仍有残留。请重试清理。”+“重试清理”；只有 `cleanup_status=done` 才显示成功“账号已删除。助手对话、记忆、决策与画像已清理；作品仍保留在本机。”并提供“知道了/继续查看作品”。成功前不得显示“已清理”。客户端在 done 后清本地 store/缓存并回读服务端状态确认作品仍保留；重试幂等，清理后旧账号队列/历史不复活。

#### Scenario: 普通认证失效不删助手历史

- **WHEN** 客户端因会话过期、配对失败或普通 401 收到认证失效且没有显式 deleted
- **THEN** 只清本地登录凭据并回登录页，显示“登录已过期，请重新登录。”；助手会话/历史/队列/记忆/决策/画像原样保留，run 不取消，队列不转 held，不出现账号删除文案

#### Scenario: 明确账号删除进入固定清理页

- **WHEN** 本地后端持久状态返回 deleted=true 且 cleanup_status 为 pending 或 failed
- **THEN** 客户端进入固定清理状态并显示对应“正在清理/清理还没有完成”文案与重试入口；不显示“已清理”，重开应用仍回到该状态

#### Scenario: 清理成功才显示成功

- **WHEN** cleanup_status 变为 done
- **THEN** 显示“账号已删除。助手对话、记忆、决策与画像已清理；作品仍保留在本机。”；清本地 store 后回读服务端，作品仍在，旧队列/历史不再出现

#### Scenario: 登出与换号走受控出口

- **WHEN** 作者主动登出或切换账号
- **THEN** 先调用本地后端 account.logout/account.switch；成功后清凭据与本地 store，显示“已退出账号；助手历史仍保留，待处理消息已暂挂。”；新账号看不到旧数据，旧账号重登后 held 队列仍可继续或移除

#### Scenario: 清理失败不谎报成功

- **WHEN** 账号删除清理返回 failed 或中断
- **THEN** 保持待清理状态并显示失败文案与重试；重试幂等、继续未完成部分；不退回普通登录失效流程，不显示已删除

#### Scenario: 删除后旧队列不复活

- **WHEN** 账号删除清理完成后再启动或重新进入
- **THEN** 旧账号的 paused/held 队列、快照、历史、记忆与待确认交互均不出现，旧命令/迟到操作被拒绝

### Requirement: 账号状态与清理结果驱动本地数据失效

客户端 SHALL 在账号切换、登出、账号删除后对内存 store 与缓存按账号维度隔离/失效：登出与切换只清登录凭据和当前视图绑定，不删除服务端历史/队列；只有 `deleted` 清理 `cleanup_status=done` 后才清除对应账号的本地 store/缓存（会话、队列、记忆、决策、画像等）并回读服务端，不得用清 localStorage 代替后端清理。`account.state_changed` scope 事件（含 deleted/cleanup 状态变化）SHALL 让已打开的其它窗口收敛到清理页/成功页；多窗口在清理成功后不得再显示旧会话或旧队列。清理失败保持待清理状态并只读展示，不把旧数据重新预览为可操作。

#### Scenario: 清理完成后多窗口生效

- **WHEN** 一个窗口完成 deleted 清理后另一个窗口仍打开着旧会话
- **THEN** 后者经 user scope 的 account.state_changed 收敛到清理结果/成功页，旧会话与队列不再可读可操作

#### Scenario: 未完成清理不全量清缓存

- **WHEN** cleanup_status 仍为 pending/failed
- **THEN** 客户端不清空本地可见数据并将其伪装为已删除；只展示清理状态与重试，作品仍可读取
