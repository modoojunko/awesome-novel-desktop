## 1. 契约与数据模型

- [x] 1.1 新增/更新 `agent_*` ORM 模型与表：threads（current_session、queue_state/queue_reason）、sessions（cleared_at 墓碑）、messages、attempts、events、inbox（thread/session 归属、status/status_reason、position、maintenance_generation）、commands（含 novel/thread/session scope）、runs（thread 级活跃唯一部分索引、status_reason、maintenance_generation、策略/模型快照）、requests、context_sources（content_ref_json/rendered_text 加密快照）、approvals（user_id/novel_id/thread_key/session_id/message_id、run_id 对 legacy 可空且 runtime 非空、origin/legacy_status、target_versions_json/tool_policy_hash/binding_hash/supersedes/superseded_by）、artifacts、write_effects、compactions、book_grants、maintenance_fences（id/kind/generation/status/active 部分唯一）、migration_pending（user_id）、migration_records（user_id/attempt_seq/status/计数/unfinished_json/error_message/retry_of_record_id/legacy_version/target_version/source_retained）、interactions、scope_events、account_states、backup_bindings；确认迁移链为新版本库建表并生成唯一/索引与 `CHECK (origin='legacy_import' OR run_id IS NOT NULL)` 等约束（验证：迁移 schema 测试 + `Base.metadata` 清单检查 + 审批归属约束测试）
- [ ] 1.2 将旧 `assistant_sessions/assistant_messages` 与 JSONL 存储从运行路径摘除；旧模型仅作为迁移读取源，禁止生产代码再读写文件（验证：grep 路径 + 单测断言无 sessions/decisions 运行时访问）
- [x] 1.3 实现 repository：线程 `current_session_id` 解析、会话/消息 seq、稠密事件 seq、**thread 级** run 唯一/队列摘要、分页查询、事务内 CAS、thread 级 state/effort、attempt/request 记录、scope 事件追加（验证：repository 单测 + 同线程不同 session 并发唯一断言）
- [ ] 1.4 实现命令分发与幂等键：`submit_input`、`cancel_run`、`approve/deny`、`adopt_artifact`、`undo_effect`、`queue_edit/remove`、`continue_one/continue_all`、`/new`、`/compact`、`continue_session`、`clear_archived_session`、`/auth`、interaction 编辑/确认/拒绝/撤下、account.logout/switch/deleted cleanup；`agent_commands` 保存结果，同 id 不同载荷拒绝（验证：同 id 重放不重复；冲突 id 拒绝；线程有活跃 run/非空队列时 `/new`、`/compact`、`continue_session` 被拒）
- [x] 1.5 实现队列持久状态与线程摘要：四态+原因、合法迁移（停止/成功失败/预算/重启/登出换号/删除/401/断线），暂停/held 新提交继承、队列深度含四态不含活跃 run；`prose_text` 仅存待处理 inbox 快照，消费/移除/清空会话/删书/删号清除，不进 prompt/消息/事件/摘要/日志/完整备份/单书交付；仅 owner 可读（验证：状态机矩阵 + prose 生命周期/权限/备份断言）
- [x] 1.6 增加维护 fence：书/用户级 generation/active 唯一；删书/迁移/恢复/账号删除/注销先取得 fence，阻止新提交/新 run，取消相关 run；run/inbox 捕获 generation；worker 每次写/effect/事件前复核；释放时重绑有效待处理项（验证：维护 × 活跃 run 并发、旧 generation 写拒绝、并发 fence 仅一成功、无幽灵写入）
- [x] 1.7 实现 `agent_interactions` 持久化：归属/kind/payload/来源消息/证据/状态/决定时间/决定者/原提案+终稿/revision/superseded 关联；六态合法转换、命令幂等、terminal 不可逆；事件与快照；清空会话/记忆组/删书/删号/完整备份的边界（验证：六态转换、重启保持 pending、修改后确认、备份排除 pending、清理/回放）
- [x] 1.8 实现 `agent_scope_events` 与 snapshot/overview 版本通道：grants/current_session/queue 状态/画像暂停/交互/fence/账号状态等变更与事件同事务；snapshot 同事务给出状态+各 scope 版本；落后返回 snapshot_required（验证：多窗口收敛、线程队列跨线程可见、游标不丢段）
- [x] 1.9 实现 `agent_account_states` 与受控账号入口：logout/switch 先 fence→取消 run→held_after_logout，保留历史；`deleted` 只由本地后端持久状态产生，cleanup_status pending/failed/done，失败重试/重启续清/幂等/ack；普通 401/过期/配对失败不创建 deleted、不改助手数据/队列/run（验证：登出/换号/删除/401 对照、清理失败重试、重启续清、账号间不可见）
- [x] 1.10 实现 `agent_backup_bindings` 幂等映射与 thread/ID 重映射 repository（验证：同备份重复恢复/失败重试不重复，新书重绑定）

## 2. Run 运行时与 durable 语义

- [x] 2.1 实现 run 状态机/worker lease/线程级队列：inbox 出队才建 run；同线程唯一活跃 run（`running/waiting_approval/cancelling`）与当前会话无关；`budget_exhausted` 非成功终态；状态变化同步写事件；客户端断线不产终态（验证：并发 chat 入队/拒绝、session 切换不并行、run 状态机单测）
- [x] 2.2 在模型请求前、顶层工具副作用前、下一步前接入 durability checkpoint；失败 fail-closed（验证：故障注入 checkpoint 失败时模型/工具未执行）
- [x] 2.2a 模型输出 attempt 检查点（有界间隔/工具步边界/settlement）；停止/上游失败/进程重启收口先 flush 已交付前缀；客户端断线不结算；硬重启按最后检查点收口 interrupted（验证：断流/杀进程/前缀恢复、客户端断线不中断对照测试）
- [x] 2.3 进程启动清理：上一实例所有 active run（running/waiting_approval/cancelling）→ interrupted、未闭合 turn 补 synthetic 结果、未决 approval → expired、全部待处理 inbox（含原 paused）→ held_after_restart/app_restart 且不自动运行（验证：各状态 + 未过期 lease 的启动测试）
- [x] 2.4 持久化 approval 绑定、归属与 superseded：活动审批有非空 run_id 且 user/novel/thread/session/message 归属与 run 一致；旧 gate 历史行归属必填、run_id 可空且只读，不参与 pending 状态机/执行；args_hash/preview_hash/target_versions_json/tool_policy_hash/binding_hash/run 快照/expires；参数/实体版本/策略元数据变化 → 旧卡 superseded（不可操作/保留旧预览）并追加新 pending 关联；批准后执行前复核失败同语义；到期 expired、停止 cancelled 区分；不实现“撤销当前授权”命令/事件；批准幂等（验证：参数变化/版本冲突/策略元数据变化/旧卡不可批准/新卡/停止/过期/运行中切档/硬地板/重复批准 + 归属约束）
- [x] 2.5 写 effect 与业务写同事务或 outbox；文件型 caps（章纲/设定 YAML 等）补 effect adapter/staged apply；无法幂等/撤销的动作标为 hard-floor/人工确认；重复 tool call 不重放未知写；版本保护 `undo_effect` 在当前值仍等于 after 时成功，后续修改冲突拒绝，旧撤销不得二次执行（验证：每实体撤销矩阵、版本冲突、事务失败无半写、崩溃模拟不自动重试）
- [x] 2.6 计划快照只读，不实现旧计划续跑/自动触达；重启只收口 run 并保留计划快照；新 run 只由普通新消息创建（验证：旧 plan id 无续跑命令、重启不自动启动、终态计划项变未完成）
- [x] 2.7 资源上限：按产品配置实现每用户 2/每书 1 并发、每线程队列 10、每 run token 1,000,000、成本上限可选默认关闭；作者无修改入口；计量含所有模型调用（工具内部/压缩/摘要）、不设步数/工具次数；队列满拒绝（不建项/消息/run，带 limit，移除后可重试）、并发满 queued 自动、预算耗尽下一步前收口 `budget_exhausted` 并暂停队列（验证：默认值/覆盖、计数含 waiting_approval/cancelling、触顶唯一行为与文案、成本关/开）
- [x] 2.8 队列继续语义：`continue_one` 只释放队首一条且不自动下一条，`continue_all` 全转 queued 自动排空，遇到停止/失败/预算重新暂停；有活跃 run 拒绝；幂等/竞态（验证：暂停队列逐条/批量/重复点击/并发/队列满组合测试）
- [x] 2.9 同书跨页签并发上限：同一本书不同页签线程的 run 按书级并发上限（默认 1）排队并以 `concurrency_wait` 显示等待原因，SHALL NOT 立即并行；只有跨书且每用户并发名额（默认 2）允许时并行；并发名额按用户/书分别计数且包含 `waiting_approval`/`cancelling`，名额释放后自动调度但受线程 paused/held 门禁；产品配置覆盖后上限生效（验证：同书两线程提交只有一活跃 run、跨书两线程可并行到用户上限、超限排队、配置覆盖、释放后自动开始与暂停/held 组合测试）

## 3. 存量迁移、删除与备份

- [x] 3.1 实现旧 JSONL/legacy DB 助手数据 importer：完整首行解析、全部历史会话、幂等 id、compaction 边界丢弃、streaming 行收口、决策导入、书缺失/跳过迁移写待办 manifest、计数/哈希校验；旧 gate→历史 approval（pending→expired，补齐 user/novel/thread/session/message 归属，run_id 可空但不写无主行；归属不完整→未完成/待补迁并保留源）、旧 adopted→artifact adopted+adopted_at、旧 plan→只读 plan_snapshot、旧 trace→只读轨迹（验证：每类源 + 交织源 + 残缺尾 + 稍后补迁 + 旧卡逐类 fixture/回放/幂等 + 旧 gate 归属字段断言）
- [x] 3.2 接入现有旧库迁移入口与报告：保留“作品/模型配置/角色库”三块既有候选契约（清单/选择/顺序/计数/“立即迁移 / 稍后迁移”不变）；在三块候选区外增加独立固定“助手数据迁移”告知区（非第四块/复选框/单独按钮），一次点击同流程处理三块与助手，助手失败不阻塞三块；展示固定迁移前说明、待迁文案与旧版边界说明；告知/结果/记录在“账户 › 本机旧版本数据”永久可达，不被“本版不再提醒”/“完成已阅”抑制；重试仅在同一次迁移结果块内由用户点击并仍走既有入口；旧源校验通过后才删除（验证：迁移接口集成测试 + 演练 seed + 固定文案/截图 + 三块计数与助手报告分离 + 提醒抑制/刷新重启测试）
- [x] 3.2a 实现 `agent_migration_records` 与永久迁移记录读取：每次迁移尝试一行不覆盖旧记录，持久化 status（in_progress/succeeded/no_legacy_data/partial_failed/failed/pending_books）、真实助手计数（对话/书级记忆/书级决策/画像）、unfinished_count/unfinished_json（kind/来源 id/原因）、error_message、retry_of_record_id、legacy_version/target_version、source_retained；重试幂等不重复导入已成功项；未迁移由无记录推导不伪造成功；按账号可查询，刷新/重启/重新登录可重读且不受提醒抑制/已阅清除；账号删除按清理矩阵清除，不随备份/单书导出（验证：状态/计数/失败原因读写与重启重读、重试×2 记录、抑制标志不影响、删书不删记录/删号清除、备份不含）
- [x] 3.2b 前端（由后续 `c-agent-client-sync` 实现，本 change 仅登记任务）：“账户 › 本机旧版本数据”内三块迁移卡 UI/流程不变，新增独立的“助手数据迁移”固定告知/结果/迁移记录区；渲染未迁移/迁移中/成功/无旧数据/部分失败/失败/待补迁/重试成功固定文案、真实计数、未完成项与“查看未完成项”、同一结果块内“重试”、历次迁移记录（时间/结果/计数/未完成项/原因）；永久可达不被“本版不再提醒”或“完成已阅”隐藏；不提供第四块、助手复选框、单独迁移按钮或第二入口；测试覆盖提醒抑制、完成已阅、刷新/重启/重新登录与无自动补迁（验证：前端组件/契约测试 + 截图/文案快照）
- [x] 3.3 接入 `db-generation`：新表由后续版本自动搬运；旧助手表与 FTS5 虚表/shadow/触发器显式排除出 target metadata/plan/`tables_skipped`/完整性/清理门禁；新 FTS 表内省自动归 derived，迁移后重建索引（失败不可返回旧结果）；旧库完整性/清理门禁测试（验证：跨版本 carry 演练 + FTS shadow/触发器 fixture + 索引重建/检索）
- [x] 3.4 新列搬运：`kb_book_entries.source_version/source_baseline_json/local_modified`、`book_agent_memory.kind/cleared_at`、`writer_profiles.cleared_at` 的 server_default/转换器/旧库缺列 fixture；旧记忆默认 note 不提升，知识旧副本基线未知保守冲突，重复搬运默认值稳定（验证：旧库缺列/值矩阵 + `rows_missing=0`）
- [x] 3.5 删除/归档/账号清理矩阵：删书 fence→cancel→按书清全部 `agent_*`+关联表（含 inbox/快照/interactions/scope_events/backup_bindings/book memory/decisions/profile events）；`agent_approvals`（含 origin='legacy_import'、run_id 为空的旧 gate）按 user/novel/session/message 归属清理而非仅 run_id；账号删除按 user 清理并保留作品/知识、清除账号级 `agent_migration_records`、保留 minimal deleted 状态；删书不清账号级迁移记录；清空归档会话 tombstone 与迟到拒绝；普通 401 不清理；账号登出/换号 held；删书/删号确认与迟到操作不复活（验证：逐表零残留、legacy 无 run_id 审批删除、作品保留、队列/held/幽灵写入、跨账号）
- [x] 3.6 备份恢复：升 `format_version` 到 10 并更新 release.json/兼容测试；manifest `backup_origin_id`+是否含助手记录；资产/配置助手段（线程指针/会话/消息/artifact/压缩摘要/终态 approval 含 user/novel/thread/session/message 来源归属与 origin/legacy_status/终态 interaction/书级记忆/决策/画像/画像配置；排除活动 run/队列/快照/内部事件/pending/迁移记录）；恢复只补充不清理、同身份幂等跳过/重试不重复、user/book 归属重绑（同名《书名（备份）》）、id/session/message/artifact/thread 指针映射、审批行按归属字段重绑 user/novel/session/message 且 legacy run 引用不恢复为可执行、既有 thread 不覆盖 current/queue、新 thread current 映射、画像默认跳过/显式确认覆盖、旧备份缺段不触碰现有助手数据（本机有/无两文案）、单书交付排除助手私有数据并含书级知识副本、恢复计数成功/跳过/失败（验证：导出/导入回归 + 旧包兼容 + 单书/完整包内容断言 + 叠加恢复/幂等/部分失败/画像覆盖 + 旧 gate v10 重绑）
- [x] 3.7 本地后端登出/换号/账号删除入口与 `deleted` 持久信号：命令/接口返回清理状态，客户端可查询重放；fence→cancel→queue clear→SQLite 清理→作品保留；清理成功前不 done；失败重试/重启续清（验证：接口/状态机/幂等/重启 + frontend-auth-heal 契约测试）

## 4. 退役与迁移配套

- [ ] 4.1 移除旧 session-files/decisions 文件读写与自动迁移代码；保留只读迁移测试夹具（验证：旧测试按新契约改写后全绿）
- [ ] 4.2 更新 `assistant-session-files`、`assistant-decision-archive`、`db-generation`、`backup-restore`、`novel-delete`、`frontend-auth-heal`、`assistant-runtime`、`assistant-storage` 规格与实现（验证：`openspec validate` + 相关测试）
- [ ] 4.3 迁移/删除/备份 UI/文案：对话记录计数、失败出口、无旧版回滚声明、删书助手数据清单、备份是否含助手记录、旧备份缺段两种文案、头像/记忆/账号清理状态；前端同步 scope 事件字段与队列状态名（验证：design:lint + 截图对照 + 契约测试）
- [x] 4.4 `writing-assistant` 旧“每页签独立对话/同会话并发拒绝/线程并行”条款按线程模型与并发上限修订：替换「跨线程并行互不阻塞」中“立即开始执行”，明确同书跨页签按书级上限排队、仅跨书且用户并发名额允许才并行，并保留原 scenario 名称（若由 policy change 处理则在此记录交叉引用）（验证：validate + 对拍）
- [ ] 4.5 后端工具契约/代码中旧 `write_log` 撤销数据源引用改到 `agent_write_effects`（before/after/version）与版本保护撤销，并 grep 旧保存路径补回归（验证：grep 无旧引用 + 写 effect/撤销测试）

## 5. 测试与验收

- [ ] 5.1 运行后端相关 pytest：schemas/repository/run/approval/interactions/scope-events/db-generation/backup/delete/account（验证：记录命令与实际输出）
- [ ] 5.2 并发与崩溃矩阵：同线程不同 session 双 chat、同书跨页签不同线程不得并行而排队、跨书在用户并发名额内可并行、队列暂停/继续逐条批量、队列满、并发满、取消、approval 并发与 superseded、进程重启各状态（含 paused→held）、attempt 前缀、维护 fence、写入前后崩溃、资源触顶、客户端断线 vs 失败（验证：自动化测试全绿）
- [ ] 5.3 迁移演练：一次迁移动作同时带作品/模型配置/角色库与助手数据；三块既有候选契约与计数不变、独立“助手数据迁移”告知区不成为第四块/复选框/第二入口；仅 JSONL、仅 legacy DB、两者并存、跨版本库、用户稍后迁移、对应书未迁入、迁移中有活动 run、旧库含 FTS5/shadow/触发器、缺新列旧库、旧 gate/adopted/plan/trace fixture（含 legacy gate user/novel/session/message 归属）、助手部分失败可重试；各状态固定文案、永久迁移记录跨刷新/重启、不被“本版不再提醒”/“完成已阅”抑制、无自动补迁；旧版客户端看不到新助手历史（验证：演练报告/测试夹具/文案快照）
- [ ] 5.4 备份与账号演练：v10 完整/单书边界、旧备份缺段在已有助手设备/新设备、同备份重复恢复/部分失败重试、画像默认跳过/显式覆盖、旧 gate 审批 v10 归属重绑（user/novel/session/message 映射、run 引用不致执行）、迁移记录不随备份/删书清除而随删号清除、删除清理失败重试/重启、普通 401 对照（验证：演练输出）
- [x] 5.5 审核产物：`openspec validate` 通过；本 change 的 proposal/design/specs/tasks 与本仓既有规格无未记录的冲突（验证：validate 输出 + 评审记录）
- [ ] 5.6 legacy gate 归属专项：用旧 JSONL/legacy DB 含旧 gate 的 fixture 断言映射行填 user/novel/thread/session/message 且 run_id 可空但只读；按书删除、按账号删除命中 run_id 为空的旧审批且零残留；v10 导出字段含归属/来源，恢复按新账号/新书/session/message 重绑且不恢复为可执行；源归属缺失不写孤儿而是未完成/待补迁；回放状态与时间保持（验证：schema/仓储/删除/导入/恢复自动化测试）
