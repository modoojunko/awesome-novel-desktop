## Context

现状见 `docs/arc/06-agent-harness-v2-design.md` §1；本 change 负责该方案的存储与运行底座。

现有版本治理是 `novel-v{app_version}.db`：每版首启新库、旧库只读，用户通过迁移页触发“列交集搬运 + 完整性核对 + 相邻转换器”把旧内容带回。助手 JSONL 不在 DB 迁移链内，legacy DB 的两张助手表也没有对应的新语义目标。设计必须沿用这套版本治理，不能假设对当前库做 `ALTER TABLE`。第二轮评审指出旧助手表与 FTS5 派生结构会污染完整性、线程/队列边界不清、审批/维护/交互/账号删除缺少持久字段，本设计一并修正。

## Goals / Non-Goals

**Goals:**

- 建立助手域 SQLite 事件溯源事实源；线程→当前会话显式化；线程级 run/队列约束。
- 用数据库事务保证 run/队列/审批/事件/交互/作用域状态的一致性，消除进程内状态与绑定 SSE 的生命周期。
- 让旧 JSONL/legacy DB 助手数据可一次性、幂等、可校验地迁入，并接入现有旧库迁移与备份链。
- 明确删除清理矩阵、维护 fence/generation、账号登出/换号/deleted 信号、资源默认值与触顶行为、审批绑定/superseded、备份 v10 切面与恢复映射。
- 支持后续 change 在此底座上实现客户端同步、上下文/压缩、策略和知识库/记忆。

**Non-Goals:**

- 不改正文生成/拆书/检查等其他 AI 流。
- 不改新表之外的既有书稿表结构；不改 S 端协议。
- 不在本 change 中完成上下文压缩、客户端协议或新 PolicyEngine 的行为细节（分别由后续 change 定义）。

## Decisions

### 1. SQLite 事件表 + 消息表分层

新表统一 `agent_*` 前缀，**不复用旧 `assistant_sessions/assistant_messages`**。核心表与关键列：

- `agent_threads(user_id, novel_id, thread_key, current_session_id, model_override, thinking_override, queue_state, queue_reason, queue_updated_at, updated_at)`，PK `(user_id,novel_id,thread_key)`；一个线程可有多个会话（当前+N 归档）。
- `agent_sessions(id, user_id, novel_id, thread_key, page_cursor, created_at, archived_at, cleared_at)`；清空后以 `cleared_at` 墓碑保留、内容删除。
- `agent_messages(id, session_id, seq, role, kind, content, payload_json, status, run_id, attempt_id, tool_call_id, ...)`；`agent_attempts(id, session_id, run_id, message_id, status, content, tokens_in, tokens_out, ...)`。
- `agent_events(id, session_id, session_seq, run_id, type, payload_json, created_at, UNIQUE(session_id,session_seq))` 只承载会话内事件；跨线程状态另走 `agent_scope_events`。
- `agent_scope_events(id, scope_type in (user,book,thread), scope_id, scope_seq, type, payload_json, created_at, UNIQUE(scope_type,scope_id,scope_seq))`：用户/书/线程级授权、当前会话、队列状态、画像暂停、交互、fence、账号状态等事件与版本通道。
- `agent_inbox(id, user_id, novel_id, thread_key, session_id, request_id UNIQUE, payload_json, status, status_reason, position, run_id, maintenance_generation, created_at, updated_at, consumed_at)`；`status` 为 `queued/paused/held_after_restart/held_after_logout` 或内部终态 `consumed/removed`；`payload_json` 是提交快照（页面/焦点/未保存标记/prose_text/tool_hint/模型/思考），出队时清除快照。`prose_text` 仅允许存在待处理 inbox 行的快照中，不进 prompt/消息/事件/摘要/日志/备份。`position` 为线程内单调序。
- `agent_commands(id, command_id UNIQUE, user_id, novel_id, thread_key, session_id, type, payload_json, result_json, created_at)`：幂等命令结果；同 id 不同载荷拒绝。
- `agent_runs(id, user_id, novel_id, thread_key, session_id, inbox_id, status, status_reason, lease_owner, lease_until, policy_snapshot_json, model_snapshot_json, maintenance_generation, cancel_requested, started_at, ended_at, error)`；活跃状态 `running/waiting_approval/cancelling` 在线程级部分唯一索引上唯一；终态 `completed/cancelled/failed/interrupted/budget_exhausted`。
- `agent_requests(id, session_id, run_id, attempt_id, provider, model, context_window, max_output, thinking_json, tool_manifest_hash, system_prompt_hash, prompt_pack_version, persona_hash, usage_json, ...)`。
- `agent_context_sources(id, request_id, session_id, source, revision, text_hash, content_ref_json, rendered_text_encrypted, rendered_text_bytes, created_at)`：动态注入来源可用 `content_ref`（实体类型/id/版本/字段）重建；无法重建的瞬时注入（页面/未保存标记/时间锚等）保存受限长度、可加密的渲染快照；见 `assistant-context`。
- `agent_approvals(id, user_id, novel_id, thread_key, session_id, message_id, run_id, tool_call_id, tool_name, args_hash, args_json, preview_json, preview_hash, human_only, status, expires_at, created_at, decided_at, decided_by, target_versions_json, tool_policy_hash, binding_hash, supersedes_approval_id, superseded_by_approval_id, superseded_at, origin, legacy_status)`；状态 `pending/approved/denied/expired/cancelled/superseded`。活动审批（`origin='runtime'`）SHALL 绑定 run（`run_id` 非空，且 user/novel/thread/session 与 run 一致；约束 `CHECK (origin='legacy_import' OR run_id IS NOT NULL)`）；旧 gate 历史行（`origin='legacy_import'`）`run_id` 可为空，但 importer SHALL 填 `user_id`/`novel_id`/`thread_key`/`session_id`/`message_id`，不得只留可空 `run_id` 或写无主行（源归属缺失时记未完成项/待补迁）。归属字段供回放、按书/账号清理与 v10 备份重绑使用；绑定字段与 superseded 规则见 §6.8。
- `agent_artifacts(id, session_id, run_id, message_id, kind, payload_json, target_key, target_version, status, adopted_at, created_at, origin)`；旧卡迁移的只读历史也落此处。
- `agent_write_effects`（`before_json/after_json/version_before/version_after/undoable/receipt_message_id/undone_at`）与版本保护撤销命令。
- `agent_compactions(id, session_id, covered_through_seq, summary_text, working_state, model, created_at)`。
- `agent_book_grants(user_id, novel_id, tier, updated_at)`。
- `agent_maintenance_fences(id, scope_type, scope_id, kind, generation, status, started_at, finished_at, owner, note)`；同 scope 至多一个 active fence，generation 单调。
- `agent_migration_pending(id, user_id, novel_id, source_type, source_path, source_fingerprint, state, reason, attempts, ...)`。
- `agent_migration_records(id, user_id, attempt_seq, started_at, finished_at, status, conversation_count, memory_count, decision_count, profile_count, unfinished_count, unfinished_json, error_message, retry_of_record_id, legacy_version, target_version, source_retained)`：每次迁移尝试一行、不覆盖旧记录；`status` 为 `in_progress/succeeded/no_legacy_data/partial_failed/failed/pending_books`；供“账户 › 本机旧版本数据”的助手迁移告知/结果/迁移记录永久重读，不受“本版不再提醒”/“完成已阅”抑制；不是迁移触发入口，不因删书清除，账号删除时按清理矩阵清除，不随备份/单书交付导出。
- `agent_interactions(id, user_id, novel_id, session_id, kind, payload_json, source_message_id, source_run_id, consent_kind, consent_message_id, target_key, status, created_at, updated_at, decided_at, decided_by, superseded_by_id, revision)`：统一记忆确认/敏感画像提案，状态 `pending/approved/denied/expired/superseded/withdrawn`。
- `agent_account_states(user_id, deleted, deleted_at, cleanup_status, cleanup_attempts, last_error, signal_version, updated_at)`：本地后端持久 deleted 信号与清理状态。
- `agent_backup_bindings(backup_origin_id, user_id, novel_id, kind, source_id, target_id, created_at, UNIQUE(...))`：备份恢复的幂等/ID 映射。

既有 `book_agent_memory`、`book_decisions`、`writer_profiles`、`writer_profile_events`、`assistant_personas`、`kb_*` 继续在 SQLite；不再有 `agent_profile_proposals`（由 `agent_interactions` 统一）。新增 `kb_book_entries.source_version/source_baseline_json/local_modified`、`book_agent_memory.kind/cleared_at`、`writer_profiles.cleared_at` 等列默认值见 §6.9。所有助手表带 `user_id` 或经 session/thread/run 关联，查询必须按用户隔离。

队列输入单列 `agent_inbox`，不占用 run 唯一约束；run 只在出队时创建。所有读取按 `(user_id, ...)` 归属校验。物理 id 仅作主键，客户端游标是会话内 `(session_id, session_seq)` 与 scope 内 `(scope_type, scope_id, scope_seq)`。

### 2. 运行与事件写入使用短事务

模型调用和工具执行期间不持有 DB 事务。run 领取用 `BEGIN IMMEDIATE`/事务内 CAS；worker 以 lease 心跳标记；事件与对应状态变更、approval/effect 写入同事务。SQLite 使用 WAL、busy_timeout 和 foreign_keys。单实例内由 worker/单写者队列串行化同一线程；线程级活跃 run 唯一 + 队列在事务内更新，避免并发切换会话绕过。

### 3. 线程级调度、不恢复半截 run、队列状态机

- **线程级约束**：同线程最多一个活跃 run（`running/waiting_approval/cancelling`），与当前会话无关；待处理队列深度按线程计；同一线程跨会话提交不能制造第二并行 run。跨线程并行受每用户 2 / 每书 1 并发配置约束：同一本书的跨页签线程 SHALL 按书级并发上限排队，不得因页签不同而立即并行；只有跨书且每用户并发名额允许时才可并行。
- **队列持久状态**：`queued`（`thread_busy`/`concurrency_wait`）、`paused`（`user_stop`/`run_failed`/`budget_exhausted`）、`held_after_restart`（`app_restart`）、`held_after_logout`（`logout`/`account_switch`）；线程摘要 `queue_state/queue_reason` 持久。全部待处理状态计入队列深度（默认 10），活跃 run 不计。暂停/held 期间新提交继承状态；`queued` 等待并发名额不算暂停。停止/成功/失败/预算/重启/登出/删除的状态迁移见 `assistant-runtime`。
- **显式继续**：`continue_one` 只释放队首一条且其余保持暂停（逐条不自动排空），`continue_all` 全部转 queued 按序自动执行；两命令幂等、有活跃 run 时拒绝。无活跃 run 时释放的项每次创建新 run，不恢复旧 run/审批/检查点。
- **进程启动**：上一实例所有 `running/waiting_approval/cancelling` run 立即转 `interrupted`（不等 lease），未决 approval 转 `expired`，未闭合 turn 补 synthetic 结果；全部待处理 inbox 项（含原 `paused`）转 `held_after_restart/app_restart`，不自动运行。
- **连接语义**：客户端订阅断开/页面关闭只断订阅，不产生终态、不取消 run、不把队列转 held；只有上游模型流/工具错误（`failed`）、用户停止（`cancelled`）、进程重启（`interrupted`）和预算（`budget_exhausted`）是服务端终态。模型输出以 `agent_attempts` 检查点持久化；停止/失败/重启先 flush 已交付前缀。客户端断线不是 interruption。
- **计划不续跑**：旧计划快照只读，不提供从断点继续的命令或自动路径；新 run 只能由普通用户新消息创建（见 `assistant-runtime`）。

### 4. 新表用新名字，旧表/FTS 派生结构由 db-generation 显式排除

新表统一 `agent_*`，避免 `db-generation` 的列交集搬运把旧语义行直接搬进新结构。`db-generation` 的排除登记 SHALL 让旧 `assistant_sessions/assistant_messages` 与 FTS5 虚表/shadow（`_data/_idx/_content/_docsize/_config` 以及同类）/相关触发器既不进入目标 metadata 交集、plan，也不进入 `tables_skipped` 与完整性损失统计；旧助手表只由只读 importer 读取，FTS 结构在目标按源表重建（按 `sqlite_master` 内省识别，后续新 FTS 表自动归为 derived）。完整性判定与清理门禁复用同一单源判定：排除项不是跳过，旧库只含这两类时仍可完整并可清理。旧助手表由一次性 importer 读取（与 JSONL 按 id 去重，JSONL 优先）；importer 校验通过前不删除源数据。运行期不得再有 DB→JSONL 导出路径。

旧卡/gate/adopted/plan/trace 按 `assistant-storage` 的迁移映射 requirement 处理：旧 gate → 只读历史 approval（旧 pending → expired，不可批准；映射行补齐 user/novel/thread/session/message 归属，`run_id` 可空但不得只有 run 关联），旧 adopted card → artifact `adopted` + `adopted_at`，旧 plan → 只读计划快照（不续跑），旧 trace → 只读过程记录（不重建可执行 tool call），旧压缩摘要只作只读记录、旧边界丢弃。每类有 fixture 与回放断言。

迁移入口的文案必须使用固定旧版边界说明“作品、模型配置、角色库可在旧版本继续使用；助手对话、决策、记忆与画像只保存在新版本，旧版本无法查看或带回。”。迁移卡的三块既有契约（“作品”“模型配置”“角色库”的候选清单、选择、顺序、计数与“立即迁移 / 稍后迁移”）不变；助手信息放在三块候选区之外的独立固定“助手数据迁移”告知区，仅告知/报告，不是第四块、不加助手复选框/选择/取消、不新增助手专用迁移按钮或向导。用户点击一次既有迁移即同流程处理三块与助手数据；助手失败不阻塞三块结果/新书使用；重试在该次迁移结果块内由用户点击，仍走既有“本机旧版本数据”入口。告知/结果区分未迁移、迁移中、成功、没有旧助手数据、部分失败、失败、待补迁，使用 `db-generation` 的固定文案与真实计数；每次尝试持久化到 `agent_migration_records`（时间/状态/助手计数/未完成项/失败原因/重试关联/版本标识），刷新/重启/重新登录仍可从该页读取，且不受“本版不再提醒”“完成已阅”抑制。本地书/旧文件缺失时写持久化待办 manifest（含 fingerprint/原因）。保持现有升级逻辑：只在用户从既有“本机旧版本数据”入口再次点击迁移时补迁，不因重开入口/书迁入完成自动触发，不新增独立助手迁移入口。

### 5. 线程身份显式化与结构命令

`agent_threads(user_id, novel_id, thread_key)` 保存 `current_session_id` 与 thread 级模型/思考设置、队列摘要，是唯一解析入口。`/new` 在同一线程插入新 session、更新指针；只在无线程活跃 run 且无任何待处理队列项时成功，否则拒绝（含 paused/held），不提供清队列捷径。`/compact` 同样要求线程空闲，只压当前会话、不改指针、不入消息历史、失败不变上下文。历史会话默认只读；打开不改当前会话；`continue_session` 只在无活跃 run/无待处理项时成功，只改当前会话指针，不新建/不恢复/不搬队列；并发陈旧版本拒绝并提示刷新。`clear_archived_session` 只允许非当前归档会话，删除该会话范围的对话内容、回执、交互、压缩、来源回放、运行/事件与归属队列项，保留书级记忆/决策/画像/知识/当前会话/其它会话；以 `cleared_at` 墓碑标记，迟到操作返回已清空/不存在。旧 JSONL 迁移按 `created_at`/最新消息时间选择当前会话，不按 mtime；全部历史会话保留为归档。每书每页签一个线程，章内页签跨章共享。

### 6. 数据生命周期、账号与版本链

#### 6.1 资源上限与触顶

产品配置缺省值（非作者设置，作者界面无修改入口）：每用户并发活跃 run 2、每书 1、每线程待处理队列 10、每 run token 预算 1,000,000；成本上限产品配置可选、默认关闭；启用后与 token 同时配置先到者触发。活跃态 `running/waiting_approval/cancelling` 占并发名额；待处理四态占队列深度、不占并发；每 run 预算计入该 run 的全部模型调用（含工具内部、压缩/摘要）；不设步数/工具次数上限。触顶唯一行为：队列满 → 拒绝提交（不建 inbox/消息/run，原队列不变，错误带 queue_limit；先于并发满判断）；并发满但队列未满 → 接受为 queued 等待、空位自动开始（若线程 paused/held 则继承）；预算耗尽 → 下一步前停止继续调用，run 以 `budget_exhausted` 非成功终态收口，保留已交付前缀，待处理项转 `paused/budget_exhausted`，继续另起新 run/新预算。文案使用实际配置值（默认值见 `assistant-runtime`）。

#### 6.2 维护 fence 与 generation

`agent_maintenance_fences` 按 user/book scope 记录 kind、单调 generation、active/released 与起止；同 scope 同时至多一个 active fence。取得 fence 阻止新提交/新 run，并关闭/取消相关活跃 run；`agent_runs`/`agent_inbox` 保存接受/启动时捕获的 `maintenance_generation`；worker 每次写、effect、事件前复核 active fence 与 generation，必须等于当前 generation 否则拒绝并收口（无幽灵写入）。维护释放时对目标仍有效的待处理项原子重绑 generation（状态不变：queued 可自动调度、paused/held 仍需显式继续），目标已删除的清除并写事件。删书/账号删除按清理规则清除队列。fence 变化写 scope 事件。

#### 6.3 清理矩阵与 tombstone

删书先取书级 fence、取消活动 run、闭合 worker，再清理该书范围全部 `agent_*` 及关联表：threads、sessions、messages、attempts、events、inbox（含 prose_text 快照）、commands、runs、requests、context_sources、approvals、artifacts、write_effects、compactions、book_grants、interactions、migration_pending、maintenance_fences 书级、book/thread scope events、backup_bindings、书级 `book_agent_memory`/`book_decisions`/`writer_profile_events`；保留 user 级 `writer_profiles`/`assistant_personas` 与其它书、作品/知识。`agent_approvals` 的清理（含旧 gate 历史行）SHALL 依据 `user_id`/`novel_id`/`session_id`/`message_id` 归属，SHALL NOT 仅按 `run_id`；`run_id` 为空的 legacy 历史行也必须随书/账号清理。账号删除只在显式 `deleted` 下按 user 范围清理该账号全部助手表与关联表（含 writer_profiles/writer_profile_events/assistant_personas、全部会话/消息/事件/回放、队列与快照、交互/提案、书级记忆/决策、授权/fence、作用域事件、备份绑定、账号级 `agent_migration_records`），保留作品表（书稿、设定、角色、大纲、知识库与书级知识副本、模型配置）及已写入作品的内容；`agent_account_states` 保留无对话内容的 deleted/done 生命周期状态。清空归档会话只清会话范围、保留书级资产与当前会话，用 `cleared_at` 墓碑防复活；删书/账号删除幂等、可重试、无残留（除明确墓碑/账号状态信号），迟到操作不复活。旧 archive clear 不撤销已写入作品。

#### 6.4 账号登出/换号/删除与 deleted 信号

本地后端提供受控 `account.logout`/`account.switch`：先用户级 fence、取消活动 run、待处理项转 `held_after_logout`（原因 logout/account_switch）、保留历史/记忆/决策/画像，再允许客户端清登录凭据；新账号不可见/不可执行旧队列，旧账号重登可显式继续。账号删除只由本地后端持久 `agent_account_states.deleted` 触发（启动/登录/会话检查产生），持久 `cleanup_status` pending/failed/done 与错误可查询/重放，即使普通登录失效。`deleted` 清理先 fence、取消 run、清空全部队列/快照，再按 6.3 账号矩阵清理并保留作品；成功前不报成功，失败可重试、重启续清、幂等；成功后旧队列/历史不复活。普通 401/过期/配对失败只清本地凭据回登录，不创建 deleted、不清助手数据/队列、不取消 run、不改队列；客户端不得从 401 推断删除。

#### 6.5 记忆确认交互

`agent_interactions` 统一 `writing_rule_confirm` 与敏感 `profile_proposal`：字段与六态（pending→approved/denied/expired/superseded/withdrawn）见 `assistant-storage`/`assistant-memory`。pending 不绑定 run、不阻塞、不自动过期；刷新/重启仍 pending；作者可修改后以最终文本确认（原提案/终稿/决定者/时间保留）；命令幂等，终态不可逆、迟到返回已处理；事件/快照/回放/删除/备份按 `assistant-storage`（完整备份只含终态回执，pending 不导出；单书不含；清空会话删该会话交互；清空记忆组将 pending 置 withdrawn；删书/删号按范围清理）。`approved` 后管理清空/停用不改写卡片 approved 历史。

#### 6.6 作用域状态事件与快照

`agent_scope_events` 覆盖 grants、当前会话、线程队列状态/项、画像暂停/清空、书级记忆/交互、fence、账号状态；状态变更与 scope 事件同事务追加，seq 稠密、幂等重放不重复。snapshot/overview 在同一读事务返回当前状态与各 scope 版本号（含线程 queue_state、current_session、pending interactions、活跃 run、待授权、待确认卡、最后 session 游标、容量、授权）；客户端按 scope 版本/游标增量拉取，落后已清理范围返回 `snapshot_required`，不得静默跳段；多窗口经事件收敛，历史回放按服务端终态只读显示，只读历史会话的待确认卡不可操作。

#### 6.7 备份 v10 与恢复映射

完整备份升 `format_version: 10`，manifest 记录 `backup_origin_id` 与是否含助手记录。资产包逐书包含线程（thread_key/current 来源 id）、会话、消息、产物（含 adopted 状态/时间）、压缩摘要、终态审批回执（含 `user_id`/`novel_id`/`thread_key`/`session_id`/`message_id` 来源引用、`origin`、`legacy_status`，legacy 的 `run_id` 可为空）、终态确认交互、`book_agent_memory`、`book_decisions`；配置包含作家画像内容与暂停/清空配置；不导出活动 run、队列/快照（含 prose_text）、内部事件/请求/来源日志、未决审批/pending 交互、维护/迁移状态（含 `agent_migration_records`）。恢复只补充缺失项、不清理/不删除本机已有助手数据：同身份（`backup_origin_id+kind+source_id`）经 `agent_backup_bindings` 跳过、重试幂等；`user_id` 重绑当前恢复账号，`novel_id` 重绑恢复后的目标书（同名新建《书名（备份）》时跟随新书，不挂旧书），session/message/artifact/引用 id 重映射；审批行的 `user_id`/`novel_id` 重绑当前账号/目标书，`session_id`/`message_id` 按映射重绑，legacy 审批不恢复为可执行/待批准（`run_id` 置空或仅作不可执行历史引用，`origin`/`legacy_status` 保留），无法映射归属的项记未完成不写孤儿。线程存在时不覆盖 current_session_id/queue_state，恢复会话作为归档；新线程的 current 映射到备份当前会话（缺失取最近），queue_state=queued、不恢复队列。终态回执/交互按原终态恢复为只读历史，pending/活动 run/队列/自动继续不恢复。作家画像是唯一可显式覆盖项：默认保留本机，只有预览显式勾选“用备份画像覆盖本机画像”并二次确认才替换；备份无画像不动本机。恢复结果返回成功/跳过/失败分类计数与 `assistant_present`/`local_assistant_present`/画像结果，部分失败可重试不重复。旧备份缺助手段（含 v10 空段）不写/不删/不清空现有助手数据，不显示“按空恢复/已清空”，预览与摘要区分本机有无助手数据；维护 fence 可收口活动 run/暂挂队列但不改写/删除现有助手历史。单书交付排除全部助手私有数据（会话/消息/卡片/计划/审批回执/书级决策/书级记忆/画像），包含作品与书级知识副本；不提供并入选项。导出/恢复用一致性读事务，不复制活跃 WAL。详见 `backup-restore`。

#### 6.8 审批绑定与 superseded

`agent_approvals` 保存归属（user/novel/thread/session/message）；活动审批同时保存 `run_id` 并绑定 run 的归属与策略快照，legacy 历史回执 `run_id` 可空但归属字段必填。它还保存工具名/args hash/预览/hash/目标实体版本集合/工具策略 hash/绑定 hash/run 启动策略模型档位快照/过期时间/决定者与时间；只授权一步，不授权其它/后续/跨 run。pending 期间或批准后执行前，参数 hash、目标版本或工具策略元数据变化 → 旧卡 `superseded`（保留旧预览只读，不可再批准/拒绝），旧批准不得执行，追加新 `pending` 卡与新预览并记录旧→新关联；旧卡不改写/原位替换，旧卡即使新卡被拒/过期也不恢复。到期/重启未决 → `expired`，run 停止 → `cancelled`；三者区分；`superseded` 写可见状态事件/回执。档位/feature/model 用 run 启动快照（运行中改档只影响后续 run）；工具策略元数据变化必须重新确认。硬地板始终人工确认。拒绝给模型非诊断语，完整理由仅在作者可见审计。本版本没有独立“撤销当前授权”命令/入口/事件：只能拒绝 pending、停止 run、改低档位（只影响后续 run）。执行前复核失败按 superseded 处理；批准幂等不二次写。状态事件类型至少 `approval.created`、`approval.decided`、`approval.expired`、`approval.cancelled`、`approval.superseded`（带旧/新 approval id 关联）。详见 `assistant-policy`。

#### 6.9 新增列搬运默认值与旧库迁移

新版本库用 ORM 建表，旧库按列交集搬运；新增列用语义默认值并写 `server_default`，不能以中性空串/0 冒充语义。默认：`book_agent_memory.kind='note'`、`cleared_at=NULL`；`writer_profiles.cleared_at=NULL`；`kb_book_entries.source_version=0`、`source_baseline_json=''`、`local_modified=false`，基线未知时首次同步对差异保守判为本地已修改冲突，不得自动覆盖；旧记忆默认 note 不进入正文，作者逐条确认才提升；需要语义转换时加相邻版本转换器。迁移测试覆盖缺列旧库、旧值、重复搬运幂等和 `rows_missing=0`。旧库旧向量标记的旧记忆/画像默认规则与迁移报告计数见 `assistant-storage`。

### 7. 保留既有工具/loop 逻辑

不重写 AgentLoop 和工具注册表；在其外增加 run worker、事件落盘和存储 repository。这样保留原生/文本双 harness 与现有工具测试，降低改造面。策略元数据/审批绑定由 `assistant-policy` 接入；上下文来源由 `assistant-context` 写入 `agent_context_sources`；记忆交互与书级知识语义由 `assistant-kb-memory` 落地。写 effect 与版本保护撤销统一走 runtime 命令，不再有旧 `write_log` 作为唯一撤销数据源。

## Risks / Trade-offs

- [SQLite 单写者与长 model 调用] → 所有长任务不持有事务；worker lease 与短事务；测试并发领取/取消。
- [旧会话格式与卡片/gate 语义复杂] → importer 分阶段 mapping + 逐类 fixture；导入报告列每类计数；失败保留源文件；旧 pending gate→expired、旧 adopted 保留、旧 plan/trace 只读。
- [旧 DB 迁移入口属跨版本通用机制] → 新表使用新名字 + 显式排除登记 + FTS 内省；专用 importer 在迁移流程内执行并单独报告完整性；排除项不污染完整性与清理门禁。
- [线程级队列与暂停状态复杂] → 线程唯一活跃 run 部分索引 + 事务内队列 CAS；状态机/继续命令幂等测试；暂停/held 新提交继承状态。
- [维护与并发] → fence/generation + worker 复核 + 重绑；并发取得 fence 唯一 active 约束；旧 worker 不能越过 fence。
- [删除即彻底] → 书/用户 fence + 枚举清理矩阵事务删除 + tombstone；清理后迟到命令拒绝；保留作品表与明确账号状态信号。
- [文件型写无法做到强事务] → effect adapter/staged apply/outbox；未覆盖的实体不得自动覆盖，按硬地板/人工确认。
- [不提供旧版回滚] → 通过数据库备份灾备；升级说明明确旧客户端不会看到新助手数据。
- [旧版迁移/备份文案风险] → 迁移卡、删书确认、备份/恢复弹层按 §6 与 `backup-restore` 文案固定；旧版无法读回新助手数据；旧备份缺段不触碰现有助手数据。

## Migration Plan

1. 新版本创建自己的 DB 时由 ORM 建新助手表与新增列（含 server_default）；旧库仍走 `db-generation` 搬运，排除登记先于列交集计划；旧助手表与 FTS 派生结构不进入 plan/`tables_skipped`，目标按源表重建 FTS。
2. 用户触发旧数据迁移时，原引擎搬运既有表；专用 assistant importer 读取旧 JSONL/旧 DB 助手表，按 id 去重，校验后写新表并标记来源；旧 gate/adopted/plan/trace 逐类映射为只读历史；校验通过后才删除旧文件；书未迁入/跳过迁移写入待办 manifest，后续从既有入口重试。
3. 迁移卡/报告补助手数据计数和结果、失败出口与无回滚声明；源文件在失败/中断时可重试，重复执行幂等。
4. 备份 v10 按切面导出并记录 backup_origin_id；恢复按账号/目标书重映射，只补充不清理、同身份幂等、画像默认跳过/显式覆盖、待确认交互/队列不恢复；旧备份缺段不触碰现有助手数据。
5. 上线前执行版本链演练（只有 JSONL、只有 legacy DB、两者并存、用户稍后迁移、书未迁入时先挂起、旧库含 FTS5/shadow/触发器与新列缺失）与备份恢复演练（旧包缺段、v10 叠加、重试幂等、画像覆盖）。
6. 回滚策略：新版数据库可由备份恢复；旧客户端只读自己的旧库，不承诺展示新助手数据。

## Open Questions

无阻塞性问题。产品已定稿并写入 requirement：资源默认值（每用户 2、每书 1、每线程队列 10、每 run token 1,000,000；成本上限可选默认关闭）、队列状态名/原因/逐条与批量继续、资源触顶唯一行为与文案、审批 superseded/重新确认、记忆交互六态/管理/清空范围、备份 v10 只补充/画像默认跳过、账号删除 deleted 信号与清理范围。实现侧不得重新打开这些口径。
