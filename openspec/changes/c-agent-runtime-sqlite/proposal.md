# Proposal: c-agent-runtime-sqlite

## Why

助手会话与决策目前落在 JSONL 文件，运行状态、授权停车与活跃 run 落在进程内字典，前端事件又绑定在一条 SSE 连接上。压缩后首行超过 2KB 会让线程解析失联、`/auth` 重写全部文件会让线程回到旧会话、半行崩溃尾会吞掉下一条消息、同线程并发检查存在 await 窗口；这些都不是单点 bug，而是“文件 + 连接持有状态”的结构性结果。助手状态必须进入与书稿/知识库同一套 SQLite 事务边界。

## What Changes

- **BREAKING**：助手会话、消息、事件、产物卡、工具轨迹、授权、写效果、压缩状态全部改用 SQLite；不再读写 `DATA_ROOT/sessions/**/*.jsonl` 与 `DATA_ROOT/decisions/*.jsonl`。
- 新增持久化 run 生命周期：一条用户输入一个 run；每线程最多一个活跃 run（与当前会话无关）、每线程待处理队列深度按线程计；run 不寄居在 SSE 连接上，客户端断线只断订阅、不产生终态；进程重启时闭合未完成 turn、授权失效，队列统一转 `held_after_restart` 待用户显式继续或移除。
- 新增持久化 inbox/队列与线程队列摘要：持久状态 `queued`/`paused`/`held_after_restart`/`held_after_logout` 与原因；停止/失败/预算暂停队列、重启 held、登出/换号 held；`continue_one`/`continue_all` 幂等，逐条不自动排空、批量按序执行；队列满拒绝、并发满排队、预算耗尽 `budget_exhausted` 收口；命令带幂等键；队列 `prose_text` 只存待处理项快照并在出队/移除/清空/删号清除，不进提示词/事件/日志/备份。
- 线程内可有当前会话与多个归档会话；`/new`、`/compact`、历史“继续此对话”、清空归档会话都有线程空闲/当前会话守卫与不可复活墓碑。
- 授权停车、产物卡状态、写 effect、压缩记录全部成为 SQLite 行；审批绑定 args hash/目标版本/策略元数据/run 快照，参数或版本变化旧卡 `superseded` 并追加新 pending 卡，执行前复核；无独立撤销当前授权入口；写 effect 与业务写同事务并提供版本保护撤销。`agent_approvals` 记录 user/novel/thread/session/message 归属：活动审批绑定非空 `run_id`，旧 gate 历史行 `run_id` 可空但 importer 必须补齐归属字段，供回放、按书/账号清理与 v10 备份重绑。
- 新增统一 `agent_interactions`（记忆确认/敏感提案六态）、`agent_scope_events`（书/线程/用户级状态与版本通道）、`agent_account_states`（持久 deleted 信号）、`agent_backup_bindings`（恢复映射）、`agent_migration_records`（迁移每次尝试的状态/真实计数/未完成项/原因/版本标识，永久可重读）；维护 fence 保存 generation，run/inbox 捕获 generation，worker 提交前复核。
- 退役 `assistant-session-files` 的 JSONL 契约与 legacy `assistant_sessions/assistant_messages` 表的运行时用途；旧数据通过一次性 importer 导入新表，接入现有 `novel-v{version}.db` 迁移链，不做旧版回滚。
- 线程当前会话改用显式指针；`/new` 归档旧会话且历史入口可见可清空；删书按清理矩阵清该书全部 `agent_*` 与关联表（删除确认列出助手数据清单）；账号删除只在本地后端持久 `deleted` 信号下清理助手数据，本地作品保留；账号切换/登出由本地后端受控入口先 fence、取消活动 run、队列转 held，不删除历史；普通 401/配对失败只清登录凭据。
- 新完整备份升 `format_version: 10` 沿用现有开放格式包：完整备份含助手会话/终态回执/书级决策/画像/书级记忆，不含活动 run/队列/内部事件/pending 交互；恢复只补充不清理，同身份幂等跳过，按恢复账号/目标书重映射 id 与 thread 指针，画像默认跳过、显式确认才覆盖；旧备份缺助手段不触碰现有助手数据；单书交付含作品与书级知识副本、排除全部助手私有数据。备份/恢复弹层明确本份备份是否含助手记录。
- 按产品配置写死默认 每用户 2 / 每书 1 / 每线程队列 10 / 每 run token 1,000,000、成本上限可选默认关闭；作者无修改入口；队列满拒绝、并发满排队、预算耗尽非成功终态并暂停队列；不设步数/工具次数上限。维护 fence/generation 保护删书、迁移、恢复、账号删除并阻止旧 worker 越界。
- 旧 DB 迁移显式排除旧助手表与 FTS5 虚表/shadow/触发器（不进 plan/`tables_skipped`/完整性损失），目标重建索引；旧 gate→只读历史审批（旧 pending→expired；补齐 user/novel/thread/session/message 归属，不能只剩可空 `run_id`）、旧已采纳卡→adopted+时间、旧 plan/trace 只读不续跑，逐类 fixture 测试；新增列走语义 server_default 搬运（旧记忆默认 note 等）。
- 迁移卡保留既有“作品”“模型配置”“角色库”三块候选契约与“立即迁移 / 稍后迁移”流程；助手信息放三块之外的独立固定“助手数据迁移”告知区（非第四块/复选框/单独触发入口），一次点击同流程处理三块与助手数据，失败不阻塞三块；结果/重试/永久迁移记录使用固定文案（成功/无旧数据/部分失败/失败/待补迁/重试成功）与固定旧版边界说明，刷新/重启/重新登录仍可读且不受“本版不再提醒”“完成已阅”抑制；仍只在既有“本机旧版本数据”入口由用户点击触发，无自动补迁、无第二条助手迁移入口。

## Capabilities

### New Capabilities
- `assistant-runtime`: 持久化 run、队列、命令、检查点、中断恢复与授权停车语义。
- `assistant-storage`: 助手域 SQLite 唯一事实源、线程/会话身份、存量导入、删除/留存与多账号隔离。

### Modified Capabilities
- `assistant-session-files`: 退役 JSONL 会话文件契约（全部 requirement 移除）。
- `assistant-decision-archive`: 决策档案由 JSONL 文件改为 SQLite 表；按需召回语义保留，分层注入由后续 `assistant-context`/记忆上下文源 change 接管。
- `db-generation`: 新助手表进入版本库搬运；旧 JSONL/legacy 助手数据由迁移链中的专用 importer 导入；旧助手表与 FTS5 派生结构显式排除并在目标重建；新增列默认值与转换器登记。
- `backup-restore`: 新完整备份 v10 纳入助手数据；恢复只补充/同身份跳过/ID 与 thread 重映射/画像显式覆盖；旧备份缺段不触碰现有助手数据；单书交付排除全部助手私有数据。
- `novel-delete`: 删书时取消该书助手 run 并清理该书助手数据。
- `frontend-auth-heal`: 明确账号删除与普通会话失效的边界：作品保留；只有 `deleted` 信号清理本地助手数据。
- `writing-assistant`: 以 MODIFIED 改写线程/会话、流式并发与连接断线相关的旧条款：线程级活跃 run 唯一与队列深度、同一本书跨页签线程按书级并发上限排队（默认每书 1）且只有跨书且用户并发名额允许才并行、同一线程新输入排队、客户端断线不等于中断、审批卡回放按服务端真实状态。

## Design Impact

- **受影响端**：C端（后端存储/迁移 + 账户·本机旧版本数据的迁移提示内容）。
- **受影响屏/弹层**：账户 › 本机旧版本数据（保留作品/模型配置/角色库三块既有候选契约，在候选区之外提供独立固定“助手数据迁移”告知/结果/迁移记录永久区，含固定文案、失败出口与旧版边界说明，不受“本版不再提醒”“完成已阅”抑制）；删书确认弹层（列出将删除的助手对话/记忆/决策）；备份/恢复弹层（列出是否含助手记录）；登录页/账号失效提示（明确作品保留、仅明确账号删除时清理助手数据）。无新屏、无新视觉语言。
- **对象状态**：无新组件形态；迁移卡沿用既有 notice/pill 语气词，不新增颜色/语气。
- **是否触碰两端共享段**：否。
- **原型先行**：若迁移卡新增内容块，先按既有迁移卡原型更新并登记 ADJUSTMENTS；否则以现有原型截图作为零视觉差异证据。设计工件由实现侧自查。

## Impact

- **后端**：`assistant/session_store.py` 退役/替换为 repository；`assistant/router.py`（run/SSE 改为命令+订阅）；`assistant/write_gate.py`、`assistant/memory.py`（决策文件）、`main.py`（迁移/启动钩子）；`models/assistant.py` 改新 `agent_*` 表；`db_lifecycle.py`/`migration/engine.py`（assistant 数据接入、维护 fence、备份导出）。
- **数据/迁移**：`DATA_ROOT/sessions`、`DATA_ROOT/decisions`、旧 DB 的 `assistant_sessions/assistant_messages` 只作为迁移输入；旧文件校验后下线。
- **测试**：新增 SQLite schema、run 并发/重入、进程崩溃模拟、JSONL/legacy DB 导入、备份恢复、删除级联、db-generation 跨版本演练。
- **兼容性**：不承诺旧版客户端回滚后可读新助手数据；旧库仍可由旧客户端使用；旧助手 JSONL/旧表不进入通用 carry。其它 AI 流不在本轮改造范围。
