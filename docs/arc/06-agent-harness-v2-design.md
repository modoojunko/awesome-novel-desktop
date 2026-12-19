# AI Agent Harness v2 — SQLite 事件运行时与上下文重构

> 状态：方案定稿（2026-12-15），第二轮评审问题已由产品/前端/后端修复，架构师复核 PASS；实现进行中（runtime schema/repository 已落地，其余按 change 顺序推进）。
> 范围：C 端助手 harness（对话、工具执行、授权、上下文、压缩、知识库/记忆接线）。
> 关联：`openspec/changes/` 下 `c-agent-runtime-sqlite`、`c-agent-client-sync`、
> `c-agent-context-compaction`、`c-agent-policy-approval`、`c-agent-kb-memory`。
> 评审记录与处理：`docs/arc/06-agent-harness-v2-review.md`。
> 第二轮复评与关闭：`docs/arc/06-agent-harness-v2-review-2.md`（职责与复核见 round2-triage）。

## 1. 背景

当前 assistant harness 的业务状态分散在四处：

- `DATA_ROOT/sessions/**/*.jsonl`：会话/消息/卡片/工具轨迹；
- `DATA_ROOT/decisions/**/*.jsonl`：书级决策；
- SQLite 中的其他业务表（书稿、设定、知识库、模型配置等）；
- 进程内 `_ACTIVE_RUNS`、`PARKING` 和前端 `Aui2Dock` 的镜像/ref 状态。

运行生命周期绑定在一次 SSE 请求上。已实锤的问题包括：压缩后的 meta 行超过
2KB 导致线程解析失联、按 mtime 选当前会话被 `/auth` 改写、二次压缩索引空间错位、
流式正文在异常/取消时未落盘、同线程并发检查存在 await 窗口、前端事件写回当前
页签而非发起 run 的页签、回放与实况两套状态机、知识检索依赖 LIKE 且 agent 拿不到
条目 id、记忆写入绕过暂停/确认等。

## 2. 目标与非目标

### 目标

1. **SQLite 是唯一业务存储**：会话、消息、运行、事件、授权、产物卡、写效果、
   压缩、记忆、决策、画像全部入库；运行时不读写会话/决策文件。
2. **事件溯源**：每个模型可见事实与每次状态变更都有持久事件；模型上下文、
   UI 回放、检索、统计、迁移均从事件/投影派生。
3. **运行与连接解耦**：客户端断线只断订阅；run 由服务端执行；进程重启闭合
   未完成 turn，不恢复半截 run、不重放未知写操作。
4. **稳定上下文坐标**：压缩、投影、重试、恢复都用消息 ID/seq，不再用自由
   文本锚或压缩视图下标。
5. **统一策略**：工具权限、档位、域围栏、授权、硬地板、确认全部经一个
   PolicyEngine；所有状态变更经幂等命令。
6. **数据可迁移**：旧 JSONL 会话/决策、legacy DB 表一次性导入，接入现有
   `novel-v{version}.db` 迁移链；备份/删除/多账号隔离一致。
7. **知识/记忆真正接入产出链**：书级写作规矩进入正文生成；知识检索有派生
   索引和稳定 ID；画像/记忆写入可治理、可追溯。

### 非目标（本轮）

- 不改造正文生成、拆书、AI 检查、朱雀检测等其它 AI 流（后续复用同一基础设施，
  本轮协议/模型留出可复用边界）。
- 不改模型供应商适配器、提示词包分发、S 端支付/权益/登录协议。
- 不重写工具注册表、双 harness、卡片内容组件；只改变它们的宿主、存储与策略边界。
- 不再保留 JSONL 文件作为主存储或“双写备份”。

## 3. 已拍板的产品决策

| 主题 | 决策 |
|---|---|
| 存储介质 | SQLite 唯一业务存储；文件只用于迁移输入、日志、用户显式导出 |
| 恢复语义 | 断线只断订阅；进程重启闭合中断 turn、授权失效；不恢复半截 run |
| 并发送入 | 同线程新消息持久化排队、顺序执行；停止是显式命令 |
| 重启队列 | 保留为待处理，用户确认后才启动 |
| 记忆作用域 | 书级写作规矩进入助手对话与正文生成；作家画像只用于助手起草 |
| 记忆写入 | 影响正文的记忆写入需作者确认（作者明确说“记住”可视为确认，但授权须来自用户消息/操作，模型不能自报） |
| 删除留存 | 删书级联清理该书助手会话/运行/记忆/事件；`/new` 旧会话保留、可显式清空 |
| 存量迁移 | 一次性导入 SQLite，校验后下线旧文件；不做旧版本回滚 |
| 账号隔离 | 会话/记忆/画像/知识库按 `user_id` 隔离；切换/登出取消活动 run |
| 授权档位 | 两层（每写必确认 / 自动·本书）+ 硬地板；历史 `allow_all` 兼容映射 |
| 页面/卡片冲突 | 允许覆盖，非阻塞提示并提供撤销；未保存页面内容快照仅在页面挂载期；审批卡待批准参数/版本变化仍重新确认；硬地板仍需确认 |
| 运行范围 | 本轮只覆盖助手；其它 AI 流后续复用 |
| 资源边界 | 不设步数上限；每用户并发 2、每书并发 1、每线程队列 10、每 run token 预算 1,000,000；成本上限可选配置；产品配置、作者无设置入口 |
| 备份 | 完整备份 v10 含助手会话/决策/画像/书级记忆；旧备份缺助手段不触碰现有助手数据；单书交付排除全部助手私有数据；账号删除只在明确 `deleted` 信号下清理本地助手数据（作品保留） |
| Prompt 快照 | 记录请求头（模型/窗口/工具清单/方式/人格与提示词包版本与哈希）；完整 system prompt 仅调试时加密保存 |
| 会话粒度 | 每书 × 每页签一个线程（线程内当前会话 + 归档会话），章内页签共享；活跃 run 与队列按线程约束 |
| 迁移入口 | 挂在现有“迁移上一版数据”流程；作品/模型配置/角色库三块与独立助手告知区；用户一次点击；不迁移时旧文件原样保留 |

## 4. 目标架构

```
React UI
  │ commands: start / cancel / approve / adopt / queue-edit / undo
  │ read: conversation snapshot + events(after cursor)
  ▼
SessionController / ConversationService ── PolicyEngine
  │                                         │
  ├─ SQLite: threads / sessions / messages / events / runs / approvals / ...
  │
  ├─ run queue ──► AgentWorker（进程内；lease）
  │                  ├─ AgentLoop（保留现有原生/文本双 harness）
  │                  ├─ Tool pipeline + WriteGate/Policy
  │                  ├─ ContextAssembler + TokenMeter + Compaction
  │                  └─ Domain services（书稿/知识库/记忆）
  │
  ├─ KnowledgeService（FTS5 派生索引）
  └─ MemoryService / ProfileService / Background jobs（自持久化、可重放）
```

SSE/follow 只是 `events` 的投影；任何时刻都可由 `snapshot + events(after)` 恢复。

## 5. 数据模型（概念）

新表统一使用 `agent_*` 前缀，**不复用旧 `assistant_sessions/assistant_messages` 表名**。
旧两张助手表只作为 importer 读取源，不进入通用 `db-generation` 列交集搬运：

```sql
agent_threads(
  user_id, novel_id, thread_key,
  current_session_id, model_override, thinking_override,
  queue_state, queue_reason, queue_updated_at, updated_at,
  PRIMARY KEY(user_id, novel_id, thread_key)
)

agent_sessions(
  id PK, user_id, novel_id, thread_key,
  page_cursor, created_at, archived_at, cleared_at
)

agent_messages(
  id PK, session_id FK, seq,
  role, kind, content, payload_json, status,
  run_id, attempt_id, tool_call_id, created_at, updated_at,
  UNIQUE(session_id, seq)
)

agent_attempts(
  id PK, session_id, run_id, message_id,
  status, content, tokens_in, tokens_out, started_at, updated_at
)

agent_events(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  session_id, session_seq, run_id, type, payload_json, created_at,
  UNIQUE(session_id, session_seq)
)

agent_scope_events(
  id PK, scope_type user|book|thread, scope_id, scope_seq,
  type, payload_json, created_at,
  UNIQUE(scope_type, scope_id, scope_seq)
)

agent_inbox(
  id PK, user_id, novel_id, thread_key, session_id, request_id UNIQUE,
  payload_json, status, status_reason, position, run_id,
  maintenance_generation, created_at, updated_at, consumed_at
)

agent_commands(
  id PK, command_id UNIQUE, user_id, session_id,
  type, payload_json, result_json, created_at
)

agent_runs(
  id PK, user_id, novel_id, thread_key, session_id FK, inbox_id, status,
  status_reason, maintenance_generation,
  lease_owner, lease_until,
  policy_snapshot_json, model_snapshot_json,
  cancel_requested, started_at, ended_at, error
)
-- 活跃 run 唯一：线程级 running / waiting_approval / cancelling
-- 队列输入存 agent_inbox，不占用活跃 run 约束

agent_requests(
  id PK, session_id, run_id, attempt_id,
  provider, model, context_window, max_output,
  thinking_json, tool_manifest_hash,
  system_prompt_hash, prompt_pack_version, persona_hash,
  usage_json, created_at
)

agent_context_sources(
  id PK, request_id, session_id, source, revision, text_hash,
  content_ref_json, rendered_text_encrypted, rendered_text_bytes, created_at
)

agent_approvals(
  id PK, user_id, novel_id, thread_key, session_id, message_id, run_id,
  tool_call_id, tool_name, args_hash, args_json, preview_json, preview_hash,
  human_only, status, expires_at, created_at, decided_at, decided_by,
  target_versions_json, tool_policy_hash, binding_hash,
  supersedes_approval_id, superseded_by_approval_id, superseded_at,
  origin, legacy_status
)

agent_artifacts(
  id PK, session_id, run_id, message_id,
  kind, payload_json, target_key, target_version,
  status, adopted_at, created_at
)

agent_write_effects(
  id PK, run_id, tool_call_id, entity_type, entity_id, field_path,
  before_json, after_json, version_before, version_after,
  undoable, receipt_message_id, undone_at, created_at
)

agent_compactions(
  id PK, session_id, covered_through_seq,
  summary_text, working_state, model, created_at
)

agent_book_grants(
  user_id, novel_id, tier, updated_at,
  PRIMARY KEY(user_id, novel_id)
)

agent_maintenance_fences(
  id PK, scope_type, scope_id, kind, generation, status,
  started_at, finished_at, owner, note
)

agent_migration_pending(
  id PK, user_id, novel_id, source_type, source_path, source_fingerprint,
  state, reason, attempts, created_at, updated_at
)

agent_migration_records(
  id PK, user_id, attempt_seq, started_at, finished_at, status,
  conversation_count, memory_count, decision_count, profile_count,
  unfinished_count, unfinished_json, error_message, retry_of_record_id,
  legacy_version, target_version, source_retained
)

agent_interactions(
  id PK, user_id, novel_id, session_id, kind, payload_json,
  source_message_id, source_run_id, consent_kind, consent_message_id,
  target_key, status, created_at, updated_at, decided_at, decided_by,
  superseded_by_id, revision
)

agent_account_states(
  user_id, deleted, deleted_at, cleanup_status, cleanup_attempts,
  last_error, signal_version, updated_at
)

agent_backup_bindings(
  backup_origin_id, user_id, novel_id, kind, source_id, target_id, created_at
)
```

会话事件游标为 `(session_id, session_seq)`；跨线程状态走 `agent_scope_events`
 的 `(scope_type, scope_id, scope_seq)`，`agent_events.id` 只是物理主键，不跨
会话解释。`agent_attempts` 保存模型输出前缀的检查点（非逐 token 事件）；
`agent_requests/agent_context_sources` 保存请求身份与动态上下文来源（来源引用或
受限可加密渲染文本，保证可回看）；`agent_interactions` 统一记忆确认/敏感画像
提案；`agent_inbox` 保存排队提交快照（`prose_text` 只允许在待处理项），
`agent_commands` 保存幂等命令结果。`agent_approvals` 保存归属、版本/工具策略
绑定与 superseded 关联；活动审批绑定 run，legacy gate 历史行可通过归属字段回放，
`run_id` 可为空。`agent_migration_records` 永久记录每次迁移尝试；`agent_account_states`
持久 `deleted`/清理状态；`agent_backup_bindings` 支持恢复幂等。

既有 `book_agent_memory`、`book_decisions`、`writer_profiles`、
`writer_profile_events`、`assistant_personas`、`knowledge` 相关表继续在 SQLite；
决策 JSONL 退役后由 `book_decisions` 承载。不再有 `agent_profile_proposals`（由
`agent_interactions` 统一）；书级记忆新增 `kind/cleared_at`，画像新增 `cleared_at`，
`kb_book_entries` 新增来源版本/基线/`local_modified` 等列（默认值与旧库搬运规则见
change 规格）。所有助手表带 `user_id` 或经 session/thread/run 关联，查询必须按用户隔离。

## 6. 运行时

### 6.1 队列、Run 状态机与停止

```
accepted input -> agent_inbox(queued)
                    │ dequeue when no active run
                    ▼
                  running -> waiting_approval -> running -> completed
                     │            │
                     │            └-> interrupted（进程重启收口）
                     ├-> cancelling -> cancelled
                     ├-> failed
                     └-> interrupted（进程重启收口）
```

- 一条用户输入先成为持久化 inbox 项，内含页面/焦点/未保存标记/prose/tool_hint/
  模型/思考等提交快照；无活跃 run 时出队创建 run，run 内含多步工具调用。
  **排队输入不占用“活跃 run 唯一”约束**。
- 每个线程同时最多一个活跃 run；由 `agent_runs` 在线程作用域的
  `running/waiting_approval/cancelling` 部分唯一索引 + 事务保证（线程内当前与
  归档会话共享这一约束）。
- `POST` 接受输入只写 inbox + 命令收据（短事务）；HTTP 不持有 run 生命周期。
  接受收据含 requestId/inboxId；run 创建时以事件/收据返回 runId 与 assistant
  messageId，客户端不能自行生成唯一消息身份。
- 客户端断线只停止订阅；SSE/follow 可重连并按 `(session_id, session_seq)` 补齐。
- 队列待处理状态为 `queued/paused/held_after_restart/held_after_logout`，线程
  摘要另有 `queue_state/queue_reason`；全部计入队列深度、不占活跃 run 名额。
  `/stop` 取消当前 run 并把队列转 `paused/user_stop`；“继续这一条”（`continue_one`）
  只放队首、不自动排空，“全部继续”（`continue_all`）才自动排空；常规完成只在
  `queued` 调度态自动下一条。暂停/held 期间新提交继承暂停；队列满拒绝，并发满
  接受为 queued 等待。
- 进程启动时所有上一实例的 `running/waiting_approval/cancelling` run 立即闭合为
  `interrupted`、未决 approval 转 `expired`；全部待处理队列项转
  `held_after_restart/app_restart`，用户显式继续前不自动执行。
- 每个 run 恰好一个终态事件；错误/取消/中断/完成都走同一收口。
- 账号切换/登出由本地后端受控入口执行：写用户级 fence、取消活动 run、队列转
  `held_after_logout`，保留历史/记忆/决策/画像；账号删除只由持久 `deleted` 信号
  触发，后端先 fence/清队列再清理助手数据，作品保留；普通 401/过期/配对失败不触发。
- 资源：产品配置缺省每用户并发 2、每书并发 1、每线程队列 10、每 run token
  1,000,000；成本上限可选且默认关闭；作者无设置入口。队列满拒绝且保留草稿、
  并发满 queued 自动等待、预算耗尽 `budget_exhausted` 收口并暂停队列；不设步数上限。
- 维护互斥：删书、DB 迁移、备份恢复、账号删除通过书/用户级 fence + generation
  阻止新 run，并取消/闭合相关活动 run；run/inbox 保存捕获的 generation，worker
  每次提交写/effect/事件前复核；generation 变化后旧 worker 的提交拒绝。
- 书/线程/用户级状态经 `agent_scope_events` 事件流（scope + scope_seq）收敛；
  snapshot/overview 返回各 scope 版本，落后返回 `snapshot_required`，多窗口不靠
  一次性快照。

### 6.2 持久性检查点

与 DSH 相同的三个屏障，落地为 SQLite 短事务：

1. 模型请求前 flush 已入队输入/请求头/step 开始；
2. 顶层工具副作用前写入工具调用意图（call id/args）与授权状态；
3. 下一个 step 前 flush 上一步响应与工具结果。

checkpoint 失败 fail-closed：模型/工具不继续执行。工具执行记录
`tool_call_id + args_hash`；恢复时未记录结果的调用由 `TOOL_OUTCOME_UNKNOWN`
语义收口，不自动重试。模型输出尝试写入 `agent_attempts` 的检查点（有界间隔/
工具步边界与结束 settlement）。取消/连接中断时先 flush 已交付前缀再收口；
进程硬中断恢复到最后一次 durable 检查点，之后的未落盘尾段不承诺恢复。
业务写、`agent_write_effects` 与事件必须同一事务或由可重试 outbox 保证；
文件型写（章纲/设定 YAML）需要按实体实现 staged apply + 幂等 adapter，
无法保证 idempotent/undoable 的写入 SHALL NOT 自动覆盖（走硬地板/人工确认）。

### 6.3 控制面命令

`start_run`、`cancel_run`、`continue_one`、`continue_all`、`continue_session`、
`clear_archived_session`、`approve_approval`、`deny_approval`、`adopt_artifact`、
`undo_effect`、`interaction_edit/approve/deny/withdraw`、`/new`、`/compact`、
`/auth`、队列编辑/移除、`account.logout/account.switch` 均走同一命令分发器；带
幂等键（`requestId`/`commandId`，`agent_commands` 保存原结果；同 id 不同载荷拒绝）。
`/new`、`/compact`、历史“继续此对话”均要求线程无活跃 run 且无任何待处理队列，
否则拒绝并给可操作出口；不能把旧队列带进新/归档会话。清空归档会话只对归档
会话开放，清该会话内容、卡片、待确认项和归属队列，当前会话与书级资产不动。
授权/模型/策略等按 run 启动时快照生效；维护操作使用 fence（§6.1）。产品不提供
独立“撤销当前授权”命令；只能拒绝 pending、停止 run、改低档位（只影响后续 run）。

## 7. 上下文与压缩

- 消息有稳定 `seq`；模型历史从 canonical messages + artifacts 投影派生。
- 压缩是一等记录：`covered_through_seq` 指定已被摘要覆盖的最大 `seq`；外发
  上下文永远为 `[summary] + messages(seq > covered)`。不再保存压缩视图下标，
  不再用用户文本做 remap。
- 压缩有日志生命周期（start/summary/end）；中途崩溃留下可检测的未完成记录，
  不伪报完成。
- 压缩边界必须保持 native tool call/result 配对；工具结果可先由 pruner 裁剪，
  再重测。
- 每次模型请求记录请求头：provider/model、`contextWindow`、输出上限、thinking、
  system prompt 的版本/哈希（及工具清单版本/哈希）。完整 system prompt 只在
  调试捕获时加密保存。
- 每回合动态上下文（页面/进度/记忆/画像/未保存标记）带来源与版本落库；不得
  出现“模型看过但日后不可重建”的隐藏注入。
- TokenMeter 使用 provider 返回 usage 作为锚；预算包含 system prompt 与
  tools schema；溢出触发强制压缩/重试，重试仍失败才报错。
- Artifact 可被模型通过 id/摘要读取；卡片 payload 与工具结果都按明确投影策略
  进入/不进入后续轮次。

## 8. 存储与迁移

- 新表沿用项目现有 `novel-v{version}.db` 版本治理：新版本建新库，旧库按列交集
  搬迁；形状变化不写转换器，语义变化才加相邻转换器；不做原地 `ALTER`。
- 新助手表统一 `agent_*` 前缀，避免旧 `assistant_sessions/assistant_messages`
  被通用搬运错搬；旧 JSONL、旧 DB 助手表由专用一次性 importer 读取，不登记为
  通用 carry 目标。
- 迁移前提：旧应用关闭、源文件/源库快照不变、对应书已迁入；按 session 批次
  事务、幂等标记、计数/哈希核对；校验通过后才删除旧文件。无旧版回滚承诺：
  作品/模型配置/角色库仍可回到旧版，但助手对话/决策/记忆/画像只存在新版，旧版不可见也
  无法由旧版读回；迁移入口、失败结果与迁移卡文案必须明确此边界。
- 书尚未迁入、用户先跳过迁移等情况写入持久化待办 manifest；保持既有升级
  逻辑：只有用户之后在“本机旧版本数据”入口再次点击“立即迁移/重新迁移”时
  才补迁，不因重新打开入口或书迁入完成自动触发；不新增独立的助手迁移入口；
  旧文件校验通过前不删除。
- 线程当前会话由 `current_session_id` 显式指向；旧数据按 `created_at`/最新消息
  选当前，所有历史会话保留；所有归档会话在前端可见、可清空。
- 旧 compaction 边界不迁入，按全部消息重建；旧摘要只作只读迁移记录。
- 删除：书籍删除先 fence/取消该书活动/排队 run，再清理该书助手数据；删书确认
  弹窗须列出“会同时删除该书助手对话/书级记忆/决策，无法恢复”。`/new` 只归档，
  不删除。账号删除仅在明确的 `deleted` 信号下清理本地助手数据；本地作品数据
  按既有 `frontend-auth-heal` 承诺保留，普通 401/会话过期/配对失败不得清理。
  账号切换/登出取消活动 run、队列转 held，不删除 history/queue。
- 备份：沿用现有开放格式包（yaml/md 等导出包），不改成原始 SQLite 文件拷贝；
  新格式版本增加助手段。完整备份包含助手会话（消息/卡片/计划/授权回执）、
  决策、画像、书级记忆；内部运行/队列/工具事件日志不导出，活动 run 不恢复。
  单书交付包排除全部助手私有数据（会话/消息/卡片/计划/审批回执/书级决策/书级
  记忆/画像），只带作品与书级知识副本；不提供并入选项。旧备份缺助手段不写/
  不删/不清空本机现有助手数据，新装设备自然为空；提示“此备份不含助手记录，
  现有助手对话与记忆保持不变”，不得显示“按空恢复/已清空”。恢复以
  `backup_origin_id` 幂等、user/novel/session/message/artifact 重绑定、线程
  指针按规则映射；不恢复活动 run/队列/内部事件。导出/恢复以一致性读事务读取，
  不直接复制活跃 WAL 主文件。
- 迁移 UI 与备份/删除弹层均需更新文案，避免任何“旧版随时完整带回助手记录”的
  暗示。

### 8.1 老版本升级路径与“平滑”验收

- **升级动作仍是一次迁移**：新版本首启建自己的库，继续通过既有“本机旧版本数据”
  入口迁移；不新增第二个助手专用迁移向导。一次用户触发的迁移 SHALL 同时带作品/
  模型配置/角色库（通用搬运）与助手数据（专用 importer，按书导入 JSONL 与 legacy
  DB 表）。
- **迁移卡与记录**：既有“作品/模型配置/角色库”三块候选契约与“立即迁移/稍后迁移”
  不变；助手信息放卡外独立固定“助手数据迁移”告知/结果区，不是第四块、不是复选
  框、不是单独触发入口。告知/结果/迁移记录在“账户 › 本机旧版本数据”内永久可达，
  不被“本版不再提醒”或完成已阅抑制；失败重试仍在同一次迁移结果块内由用户点击，
  不新增迁移入口。旧版边界统一说明“作品、模型配置、角色库可在旧版本继续使用；
  助手对话、决策、记忆与画像只保存在新版本，旧版本无法查看或带回”。
- **用户感知**：迁移完成后，旧作品/配置照常进入新库；助手历史会话在对应书/页签
  线程中可见，当前会话/历史归档/用户归属保留。用户不需要手工导出/导入助手数据，
  也不需要把旧会话重新发一遍。迁移入口以独立助手段告知会导入什么、失败会怎样。
- **不能做到“逐字节无感”的部分**：旧 compaction 边界不迁移，按完整消息重建；
  旧摘要只作只读留档；旧 streaming/未完成消息在导入时收口为 interrupted/error；
  未决授权按进程重启语义失效；不恢复半截 run。这些是运行状态收口，不是已产生的
  会话消息/卡片被丢弃。
- **失败不伪装成功**：作品/配置已迁入后，助手 importer 失败或部分失败不阻塞新书
  使用，但迁移结果必须标出“助手部分未完成/失败”与重试入口；旧文件/旧库在助手
  校验通过前不删除，不能把整体显示成全部成功。用户先跳过迁移的，留在待办 manifest，
  之后从迁移入口补迁。
- **平滑不是静默自动迁移**：按现有 `db-generation` 治理，本版本不做无用户确认的
  静默库迁移（用户已确认：**保持现在的升级逻辑**）；旧应用/旧库仍可读旧作品、
  模型配置与角色库，但读不到新版助手数据，无降级回滚承诺。
- **验收基线**：用 “仅 JSONL / 仅 legacy DB 表 / 两者并存 / 迁移中途崩溃 / 对应书
  未迁入 / 迁移时有活动 run” 六组 seed 演练；迁移后验证历史会话/决策/记忆可见、
  归属正确、重跑不重复、失败可重试、旧文件在验证前保留，并确认旧版客户端看不到
  新助手历史。

## 9. 客户端同步

- 新协议：`snapshot`（消息/最近计划/产物/待授权/队列/活跃 run/最后事件游标/
  上下文容量/书级授权/线程队列状态/待确认记忆交互/各 scope 版本）加
  `events(after=(session_id,session_seq))` 与 `scope events(after=scope_seq)`；
  snapshot/overview 与游标在同一读事务生成。SSE 只是 follow，事件带会话内或
  scope 内稠密 seq；global id 仅物理主键，不解释为跨会话游标。游标落后已清事件时
  返回 `snapshot_required`，不得静默跳段。
- 实时 assistant 文本只以带 runId/messageId/attemptId/offset 的暂态帧呈现，帧不
  推进 durable 游标、不入 `events(after)`；attempt 在前缀检查点/结束 settlement
  持久化。只有上游模型流中断/显式停止/进程重启等才收口；客户端 SSE 断开只断订阅，
  不改变 run。取消/上游中断先 flush 已交付前缀，进程硬重启恢复到最后一个检查点。
  接受收据映射 requestId→inboxId→runId→assistantMessageId，客户端不得自造服务端
  消息身份。重连先取 snapshot。
- 入主观测用 `requestId`：本地提交 echo 与 durable 消息同源，接受/拒绝/失败
  可区分；队列项持久化提交快照（页面/焦点/prose/unsaved/tool_hint/模型/思考），
  内容随运行启动转成 durable 消息；reload 完全从 durable events 重建。
- 前端使用按会话归一化 store + 单一 reducer，live/replay/gap repair 共用一套
  映射；事件按发生时的 conversation/run 归属，不读当前 tab。ChatAnywhere 仍是
  消息渲染层，store→ChatAnywhere 走稳定服务端 messageId 的增量 diff，仅在切换
  会话时全量重挂；发送键在 run 中仍可提交入队，停止是独立控件，不把发送键变成
  停止键。队列与停止控件渲染在消息区外或自定义 sender 区。
- 队列项为持久化输入：可见、可编辑/移除；待处理四态与原因显示为
  `queued/paused/held_after_restart/held_after_logout`，`continue_one` 只放队首、
  `continue_all` 自动排空；停止/失败/预算/重启/登出的状态迁移见 §6.1；暂停/held
  期间新提交继承暂停。后台 run 由独立于 Aui2Dock 生命周期的订阅管理器按书级
  overview + 会话/scope 事件多路复用维持；刷新后仍能看到其它线程摘要。
- 历史会话：每书线程有明确历史入口，列标题（首条用户消息/日期）、时间与归档
  状态；打开默认只读；`continue_session` 仅在无活跃 run 且无任何待处理队列时
  切为当前会话；清空归档会话只清该会话内容、卡片、待确认项与归属队列，当前
  会话和书级资产不动。`/new` 回执需指向历史入口。
- 授权卡以服务端 approval 状态为准（pending/approved/denied/expired/cancelled/
  superseded）；superseded 旧卡只读并追加新卡；回放按真实终态，网络错误不伪装
  用户拒绝；不再有独立“撤销当前授权”入口。记忆确认/敏感提案以 `agent_interactions`
  六态投影，pending 不阻塞 run，过期/替代/撤回均可见。
- 产物卡 stale/adopted 由服务端计算；卡片采纳是后端命令，单事务完成
  “写业务 + 写 effect + 标记 adopted + 写事件”；不再有采纳后的前端重试二次写。
- 写路径唯一：去掉前端“可见重放写”；前端只按服务端结果呈现/刷新。页面有
  未保存内容时允许覆盖，但在应用服务端结果/刷新前把将被替换的所有 dirty 字段
  快照到客户端撤销栈，并给非阻塞提示；两个动作分开：“载入我的未保存草稿”只
  作用于本地，“撤销助手这次更新”走服务端 effect/版本校验。页面已卸载或关闭后
  不存在可恢复的未保存草稿，不承诺跨刷新保存。显式卡片采纳过期目标允许并提示；
  审批卡 pending 期间参数/目标版本/策略元数据变化则旧卡 superseded 并追加新卡；
  硬地板写始终要求确认。`prose_text` 只允许存在于待处理队列项快照，不进提示词/
  历史/日志/备份/单书交付，消费/移除/清空/删书/删号即清。
- 账号切换/登出/删除由本地后端 `account.logout/switch` 与持久 `deleted`/
  `cleanup_status` 驱动；客户端只在明确删除清理页显示清理中/失败重试/成功，普通
  401/过期/配对失败只提示登录过期，不清助手数据/队列、不取消 run。
- 写 effect 事件包含 effectId、entity/field、before/after、version、undoable 与
  回执；只有 undoable effect 提供撤销，且撤销遇新编辑按版本冲突处理。服务端
  为每个可覆盖写实体提供 effect/undo adapter；文件型写走 staged apply+幂等
  outbox；未接 adapter 的写不得自动覆盖。

## 10. 策略与授权

- 单个 PolicyEngine 输入：run 上下文、用户档位/权益、书级 grants、thread 域、
  ToolSpec（effect/feature/domain/risk/approval）与 args；输出 allow / deny /
  upgrade / approval_required / out_of_scope。
- Policy 不按 `kind == read` 提前放行：带 feature 的读工具也必须检查。
- 空/非法 thread fail-closed；工具域由 thread 派生；启动时校验“工具 × 域 × 策略”
  全覆盖。
- 授权两层：`confirm_each`、`allow_book`（仅 MAX）；硬地板操作永不可自动。
  授权档位是书级状态，不复制进每个会话。
- 旧会话 grants 迁移为书级时取最严格值（只要任一相关会话是 confirm_each 就
  不升级；全为允许才落 allow_book），冲突与来源写迁移报告，不因单个旧会话
  allow_all 把授权扩大到全书。
- 审批卡状态机写 DB：`pending/approved/denied/expired/cancelled/superseded`；
  参数 hash、预览/预览 hash、target versions、工具策略 hash、绑定 hash、
  humanOnly、expires_at、决定者/时间。执行前复核审批绑定；**档位/feature/model
  使用 run 启动快照**。参数、目标版本或工具策略变化时旧卡 superseded（只读，
  不可批准/执行）、追加新 pending 卡并记录旧/新关联。本版本不提供独立“撤销
  当前授权”入口；只能拒绝 pending、停止 run、改低档位（只影响后续 run）。
- 运行中使用 run 启动时的策略快照；中途改档位/模型只影响后续 run。
- 多账号：工具/run/approval/artifact 查询都带 user scope；不能通过 id 跨账号读取。
- 书级授权/当前会话/线程队列/画像暂停等跨线程状态写 `agent_scope_events`
  （scope_seq 稠密）；状态与 scope 事件同事务，snapshot/overview 返回 scope
  版本，多窗口通过 scope 事件收敛。账号删除/清理状态也走 scope 事件。
- 资源边界不属策略层，但审批/拒绝与成本上限触发都通过事件暴露；并发/队列/
  预算触顶行为由 runtime 统一定义（见 §6.1）。

## 11. 知识库与记忆

### 知识库

- `KnowledgeService` 为统一门面；搜索返回稳定 `entry_id`；
  `kb_read` 支持 merged 视图与 instance。
- FTS5 索引是派生的、可重建的；源数据修改、基线同步、overlay 修改触发索引
  更新/修订号失效；检索按题材/概念/条件/规则重排，后续可接 embedding。
- 官方层门禁、账号归属在服务端强制；instance 路由 join 所属 entry 校验。
- 书级副本保留“复制即脱离”语义，但提供显式三方差异同步（源快照基线/当前
  源/本地副本）：本地改过的条目永不自动覆盖/删除，冲突列出让作者逐条选择；
  源端删除先标“来源不再提供”，官方降级后已复制副本保留但不自动新增；同步
  入口展示新增/修改/删除/隐藏与本地冲突，默认不自动应用。
- `kb_create_entry` 返回真实实体、事务边界正确；update 带版本戳。

### 记忆

- 书级记忆分类：`writing_rule`（进入对话与正文生成）、`decision`、`note`。
- 影响正文的写入需作者确认。服务端记录作者消息 id 与显式记忆指令证据（或
  UI 确认记录）才可免额外确认；模型工具参数中的“用户同意”一律不作为授权。
  无法可靠判断的自然语言或含引文/转述的指令一律生成待确认卡；UI 显式动作
  可直接确认。敏感类走 proposal；书级写作规矩确认与敏感画像提案统一
  `agent_interactions` 六态（pending/approved/denied/expired/superseded/withdrawn），
  pending 不绑定/不阻塞 run，只影响后续 run 与生成；作者可修改 final 文本后确认，
  原提案/终稿/决定者/时间保留。
- “暂停画像学习”控制画像的自动总结与 agent 画像写入（作者手动编辑画像不受
  该开关阻止）；书级写作规矩不自动学习，每条需确认并可在记忆管理中逐条
  停用/删除，不由画像暂停开关隐式控制。暂停状态对所有画像写入入口（工具/
  后台/API）生效，不允许绕过。
- 清空采用软清除水位（cleared_at）且分组执行：`clear_writing_rules` 清用于正文
  的写作规矩、`clear_notes` 清只用于对话的笔记；不隐式清 `book_decisions`/项目
  决策或画像。pending 对应组转 withdrawn；approved 后清空/停用不改写卡片历史；
  界面清空后不再注入/总结，审计仍留，重新明确确认才可再记。旧 `book_agent_memory`
  迁移默认 `note`，作者逐条提升为 `writing_rule` 才进正文；迁移入口给告知。
- 主管理入口为“设定 › 写作记忆”，按“用于正文”（有效 writing_rule）与“只用于
  对话（笔记/项目决策）”分组，显示来源/版本/启停/删除/清空；助手回执可跳转，
  项目决策只逐条处理，不能被组清空误删；画像管理入口保持独立且不藏在弹窗里。
- 作家画像只用于助手起草；不自动进正文；后台总结做持久化 job、原子 claim、
  去重、失败静默。
- 记忆/画像/决策是上下文源，不是旁路写入；注入记录来源/版本。
- 决策仍支持召回；旧“决策分层写进系统提示词、写作规矩 800 字层维持现状”
  退役，改为上下文装配器按来源/版本/预算注入当前 user 消息尾部（或对应
  作用域），并保留可回看记录。
- 书级写作规矩作为正文生成上下文输入；记忆/知识库与正文 prompt 之间保持单一
  装配入口。

## 12. 安全、隐私与可观测性

- 所有用户数据按 `user_id`；所有 ID 查询先校验归属。
- Prompt/书稿/知识库/工具结果视为不可信数据，不能直接触发记忆写入或授权变更；
  记忆/写入确认是服务端/UI 语义，不是模型自报。
- 完整 system prompt 默认不落明文；调试捕获加密；日志不含密钥。
- 运行、事件、工具调用、模型用量、压缩、授权、写 effect 有可追踪 id；诊断
  数据不依赖会话文件。

## 13. 测试策略（不变量）

1. 每个 run 恰有一个终态；重连/重启后状态一致；inbox 出队才建 run，重启不留幽灵 run。
2. 同一线程最多一个活跃 run；并发提交按线程队列/配置上限处理；同书不同线程及跨书并行分别受每书 1/每用户 2 限制，显式停止暂停队列。
3. 压缩不丢未被覆盖的消息；两次以上压缩、长用户消息、tool 配对都正确。
4. 业务写 + effect + 事件同事务或可靠 outbox；文件型写 adapter 幂等；未知结果不自动重试。
5. live 事件重放与 snapshot 得到的 UI 状态逐字段一致；暂态帧不推进游标；attempt 检查点可恢复。
6. 旧 JSONL/legacy DB 导入幂等；源文件在校验通过前不被删除；对应书缺失时
   不静默丢弃。
7. 所有工具通过 Policy 矩阵；带 feature 的读工具/空 thread fail-closed；跨账号访问 404；旧 grants 迁移取最严格值。
8. 备份 v10/旧备份缺段/单书交付不含助手私聊、账号删除只清助手不清作品、登出/换号队列 held、`/new` 归档/历史、删书级联与 fence 无孤儿。
9. 会话检索/知识检索返回稳定 ID、可翻页、权限正确、索引可重建；书级副本本地冲突/官方降级不丢数据。
10. 迁移演练：从仅 JSONL、仅 legacy DB、两者并存、跨版本库、用户稍后迁移、对应书未迁入、迁入时有活动 run 等路径均通过。
11. 资源上限/维护 fence/写 effect 全实体撤销矩阵/记忆服务端证据/软清除水位均有测试。

## 14. 五个 openspec change 映射

| Change | 核心能力 | 依赖 |
|---|---|---|
| `c-agent-runtime-sqlite` | `assistant-runtime`、`assistant-storage`；退役会话文件契约；接入 db-generation/备份 | 无 |
| `c-agent-client-sync` | `assistant-client-sync`；事件 follow/cursor；前端 store；队列/停止/审批状态；写路径单一 | runtime |
| `c-agent-context-compaction` | `assistant-context`；请求快照、上下文投影、压缩、token meter、模型窗口 | runtime |
| `c-agent-policy-approval` | `assistant-policy`；统一策略、两层授权/硬地板、审批状态、功能门 | runtime |
| `c-agent-kb-memory` | `knowledge-retrieval`、`assistant-memory` 重构；知识检索/归属；记忆写入治理 | runtime/client/context |

## 15. 风险与后续

- 数据迁移是最易出错面：必须按既有 db-generation 的“新版本库 + 搬运”模型做，
  并补 assistant 专用 importer；上线前用 seed 库跨版本演练。
- 存量历史会话/卡片语义映射不是简单搬行；旧授权卡、已采纳状态、plan/trace
  需要转换测试。
- SQLite 单写者与长 model 调用：所有事务必须短；worker lease 与 busy timeout
  要观测。
- 撤销覆盖到所有可覆盖写入是显著改造；当前只支持卷字段，必须逐实体补齐；
  无法撤销的写入不能自动覆盖（硬地板）。
- 其它 AI 流（正文生成/拆书/检查）仍有原问题；本方案为其留可复用基础设施，
  但后续 change 才迁移。
- 知识库书级副本的“快照/引用”以及检索质量仍需在 `c-agent-kb-memory` 里
  用实际数据验证；索引生成/更新成本、embedding 暂不引入。
- 资源默认值、备份格式版本与单书交付范围是产品已确认口径；
  若同批 active change 也修改 `assistant-chat-ui`/`writing-assistant`/备份版本，
  合入前需重新对拍规格与版本号。

## 16. DSH 参考

设计不变量取自 DSH 的 session 事件溯源、flush/checkpoint、interrupted turn 收口、
compaction 的 seq/surface 替换与 tokenMeter 的 provider usage 锚点思路；ai-novel
按本仓的 SQLite 唯一事实源、多账号、书籍领域模型和 UI 约束重写，不引入 JSONL
默认存储或 Cordis 插件树。
