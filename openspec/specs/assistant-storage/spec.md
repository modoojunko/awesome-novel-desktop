# assistant-storage Specification

## Purpose
定义助手域的唯一持久化事实源：所有会话、消息、事件、卡片、授权、写效果与压缩状态存 SQLite；线程身份显式；旧文件/旧表一次性迁入；多账号、删除、留存与版本库迁移可验证。

## Requirements

### Requirement: SQLite 是唯一业务存储

助手会话、消息、事件、运行、授权、产物、写效果、压缩、决策、书级记忆、画像及画像事件、记忆确认交互、跨线程状态事件、账号删除状态、迁移记录与备份恢复映射 SHALL 存于 SQLite。系统 SHALL NOT 在运行时读写会话/决策 JSONL 或每会话文件；文件只允许用于迁移输入、日志、安装产物与用户显式导出。旧 DB 助手表 SHALL 只作为迁移源，不再作为运行期读写表。新领域表包括 `agent_interactions`（确认/提案交互）、`agent_scope_events`（跨线程状态事件）、`agent_account_states`（账号生命周期与 deleted 信号）、`agent_backup_bindings`（恢复幂等映射）、`agent_migration_records`（每次迁移尝试的状态/真实计数/未完成项/失败原因/版本标识，永久可重读）。

#### Scenario: 运行时无会话文件访问

- **WHEN** 助手完成一轮对话并重开应用
- **THEN** 会话数据全部由 SQLite 读回；`DATA_ROOT/sessions` 或 `decisions` 不存在也不影响运行

#### Scenario: 历史文件只作迁移输入

- **WHEN** 旧版本目录仍存在 JSONL 会话
- **THEN** 只有迁移流程读取它；普通对话、回看与检索不依赖这些文件

### Requirement: 线程与会话身份

每个 `(user_id, novel_id, thread_key)` SHALL 是长期线程容器，有显式当前会话指针、当前会话与若干归档会话；当前会话 SHALL NOT 由目录扫描、文件 mtime 或 meta 首行长度推导。线程 SHALL 持久保存 `queue_state`/`queue_reason`（取值见 `assistant-runtime` 队列规则）；`/new` SHALL 在同一事务创建新会话并更新指针，旧会话 SHALL 归档保留、可被访问并按用户指令清空；归档会话被清空后以 `agent_sessions.cleared_at` 墓碑保留并从列表隐藏，内容删除。每书 × 每页签为一个线程；章内页签跨章共享该线程。会话与消息读取 SHALL 按用户与归属校验。

#### Scenario: /new 后继续绑定新会话

- **WHEN** 作家在线程空闲时执行 `/new`
- **THEN** 下一次消息进入新会话；旧会话留在归档入口可查看/清空，不被新消息覆盖

#### Scenario: 授权/切换账号不改线程指针

- **WHEN** 作家执行 `/auth`、切换账号或刷新页面
- **THEN** 当前会话指针不因授权/账号视图变化而漂移

#### Scenario: 跨用户隔离

- **WHEN** 账号 B 请求账号 A 的会话/消息/运行/产物 id
- **THEN** 返回不可见或 404，不泄漏数据也不允许写入

### Requirement: 消息、事件与状态的一致性

消息 SHALL 以会话内连续 `seq` 持久化；事件 SHALL 为单调可追加事实，并有会话内连续 `session_seq`（`UNIQUE(session_id, session_seq)`）；物理 id 仅作主键。run 状态、审批结果、产物采纳状态、写 effect 与必要消息 SHALL 在同一数据库事务中与对应事件一起提交。无法归属到某个会话的状态（书级授权、线程队列、当前会话指针、画像暂停、账号状态等）SHALL 归属到 user/book/thread scope 并走 `agent_scope_events`（见“跨线程状态事件与版本通道”）。读取 SHALL 提供按 session/seq 分页与按 `(session_id, session_seq)` 游标增量同步的稳定接口；snapshot 与最后游标 SHALL 在同一读事务生成；游标落后已清理范围时 SHALL 返回需要重新取 snapshot 的信号，不得静默跳段。事件随会话保留至会话被显式清空/删除（不做局部截断）。

#### Scenario: 事件与状态同事务

- **WHEN** 一次写入被批准并执行
- **THEN** 业务写入、写 effect、消息/产物状态与事件要么全部可见，要么全部不可见

#### Scenario: 按游标补齐

- **WHEN** 客户端携带上次 `(session_id, session_seq)` 请求增量
- **THEN** 服务端返回该后的连续事件（允许物理 id 有空洞）；不存在遗漏/重复/乱序的事务提交；超出保留范围时返回 `snapshot_required`

### Requirement: 跨线程状态事件与版本通道

用户级、书级、线程级跨会话状态 SHALL 通过持久化 scope 事件流收敛，不能只靠 session 事件游标或 snapshot 一次性读取。`agent_scope_events` SHALL 至少含 `scope_type`（`user`/`book`/`thread`）、稳定 `scope_id`、scope 内连续 `scope_seq`、`type`、`payload_json`、`created_at` 与 `UNIQUE(scope_type, scope_id, scope_seq)`；scope 内 seq 稠密单调，物理 id 不跨 scope 解释。发生状态变更的命令 SHALL 在同一事务写状态与 scope 事件，至少覆盖：书级授权档位变更（`grants.changed`）、线程当前会话指针（`thread.current_session_changed`）、线程队列状态/原因与项变化（`thread.queue_state_changed`/`thread.queue_changed`）、作家画像暂停/清空（`user.profile_paused_changed`/`user.profile_cleared`）、书级记忆/交互状态（`book.memory_changed`/`interaction.changed`）、维护 fence 与 generation（`fence.changed`）、账号删除/清理状态（`account.state_changed`）。snapshot/overview SHALL 在同一读事务返回当前状态与每个 scope 的已消费/最新版本号；客户端按 scope 版本或 `(scope_type, scope_id, scope_seq)` 拉取增量，落后已清理范围时返回 `snapshot_required`，不得静默跳段。重复命令/幂等重放 SHALL NOT 重复追加语义相同的事件。书/线程/用户 scope 的清理规则与所属内容一致。

#### Scenario: 多窗口授权档位收敛

- **WHEN** 一个窗口把书级授权档位从 confirm_each 切到 allow_book
- **THEN** 该变更与 `grants.changed` scope 事件同事务写入；其它窗口按 book scope 版本收到事件并显示新档位，不依赖重新打开会话

#### Scenario: 队列暂停与当前会话跨线程可见

- **WHEN** 一个窗口停止 run 使线程队列转 paused，或在历史面板继续另一会话
- **THEN** thread scope 写出对应状态/指针变更与版本；同书其它线程的 overview 与多窗口按 scope 事件收敛，不显示旧的 queued/current 值

#### Scenario: 画像暂停跨书生效

- **WHEN** 作者在控制中心暂停画像学习
- **THEN** user scope 写 `user.profile_paused_changed` 与版本；其它书/窗口读取到暂停状态，不通过 session 游标猜

#### Scenario: scope 游标落后

- **WHEN** 客户端携带的 scope 版本早于该 scope 已清理的事件范围
- **THEN** 服务端返回需要重新取 snapshot/overview 的信号，不返回不连续的片段

### Requirement: 会话快照、历史回放与多窗口收敛

服务端 snapshot SHALL 在同一读事务返回：会话消息/最近计划/产物、待授权、线程队列项与 `queue_state`/`queue_reason`、当前活跃 run、最后 session 游标、上下文容量、书级授权、线程 `current_session_id`、当前作用域的待确认记忆交互及其服务端状态，以及 user/book/thread 的 scope 版本号。所有待确认交互/待授权卡状态 SHALL 来自服务端持久状态；历史回放按真实终态显示，不把 pending 历史卡变为可操作。只读历史会话期间，该会话的待确认交互/授权卡不可操作（先按 runtime 规则继续此对话）；多窗口通过 scope/session 事件与服务端状态收敛，失败显示可重试而不伪装成功。同一会话的 snapshot 与事件游标必须来自同一事务快照，不能出现游标已过但状态缺失。

#### Scenario: 快照含待确认交互与线程状态

- **WHEN** 线程有一段带 pending 记忆确认卡的会话和 paused 队列
- **THEN** snapshot 返回卡的服务端 pending 状态、线程队列 paused 及原因、scope 版本；刷新后仍可操作该 pending 卡

#### Scenario: 历史回放显示终态

- **WHEN** 回看已拒绝/已撤下/已失效/已被替代的确认卡
- **THEN** 回放按服务端终态显示且按钮不可用；不会把旧卡变回 pending

#### Scenario: 多窗口终态一致

- **WHEN** 一个窗口拒绝一条 pending 记忆确认，另一个窗口仍显示旧卡
- **THEN** 后一个窗口经事件/snapshot 收敛到 denied；重试点击按幂等返回“已处理/已失效”而不重复写

### Requirement: 记忆确认与敏感提案交互持久化

书级 `writing_rule` 确认卡与敏感作家画像提案 SHALL 使用统一服务端持久交互表 `agent_interactions`，按用户/书归属并存在 SQLite；行 SHALL 至少含：`id`、`user_id`、`novel_id`（账号级画像提案可空）、`session_id`（管理入口发起可空）、`kind`（`writing_rule_confirm` / `profile_proposal`）、`payload_json`（至少原提案文本、作者修改后的最终文本、目标引用与校验内容）、`source_message_id`/`source_run_id`、证据字段（`consent_kind`、`consent_message_id`、确认作者 id）、目标/去重键（用于同一范围/目标 supersede）、`status`、`created_at`、`updated_at`、`decided_at`、`decided_by`、`superseded_by_id`、`revision`。状态 SHALL 只有 `pending`、`approved`、`denied`、`expired`、`superseded`、`withdrawn`；只允许 `pending →` 五个终态之一，终态不可逆。pending 不因时间、刷新、进程重启自动过期；`expired` 仅用于绑定目标/依据已失效，`superseded` 仅用于同范围/目标被新提案替代，`withdrawn` 仅用于显式撤下或对应记忆范围被清空。pending 交互 SHALL NOT 绑定 run 授权/`waiting_approval`，不阻塞 run；确认只在后续 run/生成生效。作者可修改 pending 文本并以最终文本确认：原提案、最终文本、修改/确认者与时间 SHALL 保留。确认/拒绝/撤下/修改 SHALL 经幂等命令（`interaction_edit`、`interaction_approve`、`interaction_deny`、`interaction_withdraw`）落 `agent_commands`，迟到或终态重试 SHALL 返回“已处理/已失效”并刷新，不重复写；产生 `interaction.changed` 事件与会话/scope 事件投影。完整备份 v10 SHALL 仅导出已决确认卡/回执（随会话内容），pending 交互不导出、恢复后不恢复为可操作卡；单书交付不含；清空归档会话删除该会话交互；清空记忆范围使该范围 pending 转 `withdrawn`；删书/账号删除按归属清理。

#### Scenario: 刷新与重启保持 pending

- **WHEN** 一条写作规矩确认卡处于 pending 时刷新页面或重启进程
- **THEN** 交互仍为 pending 且可操作，不套用审批卡的 expired；snapshot/历史回放按服务端状态显示

#### Scenario: 六态转换与终态幂等

- **WHEN** 作者确认/拒绝/撤下 pending 卡，或服务端因依据失效/新提案替代将其置为 expired/superseded
- **THEN** 只发生合法的一次 `pending → 终态` 转换并写事件；重复/迟到操作返回已处理结果，不再次写记忆/画像，也不把终态改回 pending

#### Scenario: 修改后确认保留原提案

- **WHEN** 作者编辑 pending 文本并点按修改后的内容确认
- **THEN** 最终文本写入记忆并置 approved；原提案文本、最终文本、修改者/确认者、时间保留可审计；不产生第二张卡

#### Scenario: 不阻塞当前 run

- **WHEN** 一轮对话产生 pending 写作规矩确认卡后 run 继续
- **THEN** run 不进入 waiting_approval、不被阻塞，正常完成；确认前不写入也不注入当前上下文，确认后只影响后续 run/生成

#### Scenario: 清空范围或删书清理交互

- **WHEN** 作者清空某组记忆或删除一本书/账号
- **THEN** 该范围 pending 卡转 withdrawn 或随范围删除；已保存书级记忆/决策/画像按各自规则处理；迟到确认不复活

#### Scenario: 备份与删除边界

- **WHEN** 导出完整备份 v10 后恢复，或导出单书交付包
- **THEN** 完整备份只含会话内已决确认卡/回执，pending 不导出且恢复后不可操作；单书交付不含任何交互；清空归档会话/删书/删号后对应交互查不到

### Requirement: 旧数据一次性迁入

旧 JSONL 会话/决策与旧 DB 助手表 SHALL 通过专用 importer 迁入新表；importer SHALL 读取完整 JSONL 首行（不得只读前 2KB）、保留全部历史会话、按 id/来源去重（JSONL 优先）、把旧 streaming 行收口为 interrupted/error、丢弃旧压缩边界后按消息重建、将决策迁入 SQLite 表，并按 `created_at`/最新消息时间选当前会话（不按文件 mtime）。旧会话 grants 迁移到书级 SHALL 按 `assistant-policy` 的最严格值规则，冲突/来源写入迁移报告。迁移 SHALL 幂等、在源快照变化时重试/中止、源数据在校验通过前不删除；对应书尚未迁入或用户暂时跳过时 SHALL 把待迁源与原因记入持久化 manifest。每次迁移尝试 SHALL 写入 `agent_migration_records`（状态/真实计数/未完成项/失败原因/重试关联/版本标识），供迁移入口在刷新/重启/重新登录后永久重读；固定状态与文案见 `db-generation`。保持现有升级逻辑：只有用户之后从既有“本机旧版本数据”入口再次点击迁移时才补迁，SHALL NOT 因重开入口/书迁入完成自动触发，SHALL NOT 新增独立助手迁移入口；SHALL NOT 静默丢弃待迁源。迁移完成后 SHALL NOT 承诺旧客户端可读新助手数据：固定说明“作品、模型配置、角色库可在旧版本继续使用；助手对话、决策、记忆与画像只保存在新版本，旧版本无法查看或带回。”。

#### Scenario: 压缩状态不阻断迁移

- **WHEN** 旧会话的 meta 包含超过 2KB 的压缩状态
- **THEN** importer 仍能读取该会话全部消息；旧边界不被复用，新上下文按消息重建

#### Scenario: 两源并存去重

- **WHEN** 同一会话同时存在于 JSONL 和旧 DB 助手表
- **THEN** 以 JSONL 为准合并，不重复消息/卡片/授权行；差异在迁移报告中可查

#### Scenario: 书尚未迁入

- **WHEN** 旧会话指向的书尚未迁入新版本库
- **THEN** 该会话不写入错误归属、源文件不删除，并留下待迁 manifest；之后用户在既有迁移入口再次点击迁移时补迁可导入

#### Scenario: 一次迁移后历史会话可见

- **WHEN** 用户从旧版本升级并在迁移入口点击一次迁移
- **THEN** 旧 JSONL 与旧 DB 助手表中的历史会话都出现在对应书的助手历史/归档；无需手工导出导入或重新发消息

#### Scenario: 中断重跑

- **WHEN** importer 在某个会话导入后、校验前被中断
- **THEN** 重跑不产生重复行；未校验的源文件仍存在，校验通过后才删除

#### Scenario: 迁移尝试记录刷新后仍可读

- **WHEN** 迁移成功、部分失败或失败后刷新页面、重启应用或重新登录
- **THEN** 从“账户 › 本机旧版本数据”可读取最新迁移结果与历次 `agent_migration_records`（每次尝试的时间、状态、真实计数、未完成项与失败原因）；记录不被“本版不再提醒”或“完成已阅”抑制、不因删书清除，也不是新的迁移触发入口

### Requirement: 旧 gate、已采纳卡、计划与轨迹的迁移映射

旧会话中的卡片 SHALL 按类映射为新结构的只读历史，并保留可回放状态，不得丢失或默认变成可执行/待确认：

- 旧产物卡（struct/text/report/pick）：消息与 payload 原样保留，并生成对应 `agent_artifacts` 历史行；旧卡已采纳的 SHALL 映射为 `agent_artifacts.status='adopted'` 且 `adopted_at` 取旧采纳时间（旧数据无时间时取该消息时间并在报告注明）；未采纳旧卡映射为只读历史状态（不可再采纳到旧目标），不得重新触发写入。
- 旧授权卡 gate：映射为 `agent_approvals` 历史行（标记 `origin='legacy_import'` 并保留原状态值）；旧 `pending` 按进程重启语义映射为 `expired`，旧 approved/denied/expired/cancelled 按同义映射；旧卡预览与参数快照保留供回看。映射行 SHALL 从源会话/消息/书补齐 `user_id`、`novel_id`、`thread_key`、`session_id`、`message_id`；旧历史行 `run_id` 可以为空，但 SHALL NOT 只靠可空 `run_id` 关联或写无主行；源归属无法解析时 SHALL NOT 插入孤儿行，应记入未完成项/待补迁 manifest 并保留旧源。活动审批（`origin='runtime'`）SHALL 绑定非空 `run_id` 且其 `user_id`/`novel_id`/`thread_key`/`session_id` 与 run 一致。旧授权行 SHALL NOT 成为 `pending`、SHALL NOT 可批准/拒绝、SHALL NOT 绑定或恢复任何 run/工具执行。
- 旧计划卡：映射为 `agent_artifacts` 的只读计划快照（kind `plan_snapshot`），保留各项完成/未完成状态；不产生自动续跑、不提供旧计划续跑命令；旧“从断点继续”承诺退役。
- 旧 trace/工具步/过程记录：映射为只读过程记录（消息过程 payload 或 `agent_artifacts` kind `trace_snapshot`），保留当时展示内容；不重建可执行 tool call，不作为检查点，不自动重放。
- 旧压缩摘要：只作只读迁移记录/历史摘要，不迁旧边界，不参与新投影边界。

映射 SHALL 幂等、逐类计数写入迁移报告，并提供每种卡状态的真实 fixture。回放测试 SHALL 断言旧卡状态、时间与只读性一致，无新建 pending 授权/可操作确认，重复导入不重复。

#### Scenario: 旧 gate 变历史授权

- **WHEN** 导入含旧 pending gate 卡与旧 approved gate 卡的会话
- **THEN** 前者成为 expired、后者成为 approved 的历史 `agent_approvals` 行；两者均只读不可批准，保留原预览；不生成可执行审批；两行的 user/novel/thread/session/message 归属与源会话/消息一致，`run_id` 可为空但仍可回放

#### Scenario: 旧 gate 归属缺失不写孤儿

- **WHEN** 旧 gate 卡所在的源会话/消息/书归属不完整或无法解析
- **THEN** importer 不写入无主的 `agent_approvals` 历史行，将其记入未完成项/待补迁 manifest，原因可读，旧源保留；补齐归属后从既有入口重试可导入

#### Scenario: 旧已采纳卡保留采纳状态与时间

- **WHEN** 导入一张旧数据中已采纳、带采纳时间的产物卡
- **THEN** 对应 `agent_artifacts` 为 adopted 且 `adopted_at` 保留；回放显示已采纳；不触发二次写入

#### Scenario: 旧计划/轨迹只读且不续跑

- **WHEN** 导入含未完成计划卡与工具轨迹的会话后重启
- **THEN** 计划快照与轨迹可回看、未完成项可见；不自动启动 run、不恢复工具调用、没有断点继续入口；旧计划不能作为检查点执行

#### Scenario: 映射 fixtures 幂等

- **WHEN** 同一旧会话重复导入或中断重跑
- **THEN** 每类卡映射不重复、计数正确，回放状态与首次一致

### Requirement: 删除、归档与账号清理

删除书籍 SHALL 先取得书级维护 fence，取消该书活动 run 并闭合 worker，再在同一生命周期内清理该书范围的全部助手数据：`agent_threads`、`agent_sessions`（含清空墓碑）、`agent_messages`、`agent_attempts`、`agent_events`、`agent_inbox`（含 `prose_text` 快照）、`agent_commands`（书/线程/session 范围）、`agent_runs`、`agent_requests`、`agent_context_sources`、`agent_approvals`、`agent_artifacts`、`agent_write_effects`、`agent_compactions`、`agent_book_grants`、`agent_interactions`、`agent_migration_pending`、`agent_maintenance_fences` 的该书记录、book/thread scope 的 `agent_scope_events`、`agent_backup_bindings` 中目标书绑定；并清理书级 `book_agent_memory`、`book_decisions` 与该书 `writer_profile_events`。书级清理不删除作者 user 级 `writer_profiles`、`assistant_personas` 或其它书数据。`/new` 的旧会话 SHALL 保留为归档并提供显式清空；账号切换/登出只取消活动 run、队列转 held，不删除历史。只有服务端明确账号删除信号（`deleted`）才清理本地该账号的助手数据：按 user 范围清理该账号全部助手表与关联表——`agent_threads`、`agent_sessions`、`agent_messages`、`agent_attempts`、`agent_events`、`agent_inbox`（含快照）、`agent_commands`、`agent_runs`、`agent_requests`、`agent_context_sources`、`agent_approvals`、`agent_artifacts`、`agent_write_effects`、`agent_compactions`、`agent_book_grants`、`agent_maintenance_fences`、`agent_migration_pending`、`agent_migration_records`、`agent_interactions`、`agent_scope_events`、`agent_backup_bindings`，以及 `book_agent_memory`、`book_decisions`、`writer_profiles`、`writer_profile_events`、`assistant_personas`——并保留书稿、设定、角色、大纲、知识库与书级知识副本、模型配置、作品数据及已写入作品的改动；`agent_account_states` 只保留无对话内容的 `deleted/done` 生命周期状态用于信号/重放（清理成功后）。`agent_approvals` 的清理（含 `origin='legacy_import'` 且 `run_id` 为空的行）SHALL 按 `user_id`/`novel_id`/`session_id`/`message_id` 归属匹配，SHALL NOT 仅按 `run_id`；旧 gate 历史行必须能被按书/账号清理且回放不丢；账号级 `agent_migration_records` 不随删书清除，仅在账号删除时清除。删书/账号删除 SHALL 幂等、可重试、无零残留（除明确的清空墓碑与账号状态信号），清理后的旧命令/旧窗口操作 SHALL NOT 复活队列或写入。执行中的 maintenance fence SHALL 持续到整个维护操作结束才释放，不得在清理中途删除 active fence 行；清理矩阵中的 `agent_maintenance_fences` 指已释放的历史记录或操作完成后的正常释放。作品/模型配置/角色库恢复规则由 backup-restore 承接，普通 401/会话过期/配对失败不得触发助手数据清理。

#### Scenario: 删书无孤儿

- **WHEN** 作家删除一本有会话、记忆、待处理运行、held 队列与交互提案的书
- **THEN** 该书活动 run 被取消，全部书范围助手行（队列/快照、跨线程事件、交互）被清理，按书/用户查询不到孤儿；账号级画像与其它书不变

#### Scenario: 旧 gate 历史审批随书与账号清理

- **WHEN** 该书含 `origin='legacy_import'` 且 `run_id` 为空的旧 gate 历史审批，作家删除该书；或账号删除清理该账号的旧审批
- **THEN** 清理按 user_id/novel_id/session_id/message_id 归属命中并删除旧审批历史行，不只是按 run_id；书删除后该书按书查询零残留，账号删除后该账号零残留

#### Scenario: 清空归档会话

- **WHEN** 作家在历史会话入口清空某归档会话
- **THEN** 该会话的消息/事件/卡片/计划/审批回执/交互/压缩/来源回放与归属该会话队列项清除，会话墓碑保留且隐藏；书级记忆/决策/画像、当前会话与其它会话不受影响；已写入作品不撤销

#### Scenario: 账号删除只清助手数据

- **WHEN** 服务端明确给出账号删除信号 `deleted` 并完成清理
- **THEN** 该账号全部助手表与关联表（含队列/快照、交互、书级记忆/决策、画像与画像事件、人格覆盖）清理；书稿、设定、角色、大纲、知识库/书级知识副本、模型配置保留；除 minimal deleted 状态外查不到残留

#### Scenario: 普通失效不删助手数据

- **WHEN** 用户仅因普通会话过期或配对失败收到 401（无 deleted 信号）
- **THEN** 不清理助手会话/历史/队列/记忆，不取消 run、不改变队列；只清登录凭据并回登录页

#### Scenario: 清理后的迟到操作不复活

- **WHEN** 账号删除或删书完成后，旧窗口提交继续/批准/清空/提交命令
- **THEN** 因目标不存在或权限拒绝，不创建队列项/run/行，不复活旧账号数据

### Requirement: 新增列的存量库搬运与回填默认值

助手域及关联表在本版本新增的列 SHALL 以“新版本库 + 旧库列交集搬运”方式兼容旧库，不依赖原地 `ALTER`，也不丢旧行：`kb_book_entries.source_version` SHALL 默认 `0`（未知/未同步来源版本）、`kb_book_entries.source_baseline_json` SHALL 默认 `''`（未知基线，首次同步按保守冲突规则处理）、`kb_book_entries.local_modified` SHALL 默认 `0`（布尔 false）；`book_agent_memory.kind` SHALL 默认 `'note'`、`book_agent_memory.cleared_at` 默认 NULL；`writer_profiles.cleared_at` 默认 NULL。以上默认值 SHALL 以 ORM/DDL `server_default` 表达，使通用列交集搬运对缺失目标列可自动填充而不整表跳过；旧库搬运后的 `book_agent_memory` 行一律 `note`（不得自动成为 `writing_rule`），旧 `kb_book_entries` 行 `source_version=0`、基线未知、`local_modified=false`，第一次同步遇到内容差异时按未知基线保守判为本地已修改并列入冲突（不得自动覆盖）；`writer_profiles.cleared_at` 为 NULL 表示未清空。若某列不能由 server_default 表达语义默认，可新增相邻版本转换器并登记，但不得以中性空串冒充语义。迁移测试 SHALL 覆盖旧库缺列/旧值/重复搬运幂等与默认值断言。

#### Scenario: 旧库书级记忆默认 note

- **WHEN** 旧库 `book_agent_memory` 行搬到新库后读取
- **THEN** 每行 `kind='note'`、`cleared_at IS NULL`，不会进入“用于正文”或正文生成；迁移报告列出默认归为笔记的数量

#### Scenario: 旧库画像清空水位为空

- **WHEN** 旧库 `writer_profiles` 行搬到新库
- **THEN** `cleared_at IS NULL`，旧画像仍可读、未清空

#### Scenario: 旧书级知识基线未知的保守同步

- **WHEN** 旧库 `kb_book_entries` 行 `source_version=0`、基线未知，来源有新内容且本地副本与来源不同
- **THEN** 同步列为本地已修改冲突，不自动覆盖/删除；作者显式选择后才更新基线

#### Scenario: 缺列不整表跳过

- **WHEN** 旧库缺少上述新增列而执行列交集搬运
- **THEN** 新库按 server_default 补齐并保留全部源行（rows_missing=0），不因 NOT NULL 无默认整表跳过

#### Scenario: 重复搬运默认值稳定

- **WHEN** 同一旧库重复搬运
- **THEN** 默认值与首次一致，无重复行、无把 note 行提升为 writing_rule 的副作用
