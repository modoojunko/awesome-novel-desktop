## ADDED Requirements

### Requirement: 删书级联清理助手数据

删除书籍 SHALL 先取得书级维护 fence（generation），取消该书的活动 run、闭合相关 worker，再清理该书范围的助手数据；既有书籍软删/资产留存语义保持不变。清理范围 SHALL 覆盖该书全部助手表与关联表：线程、会话（含清空墓碑）、消息、attempt、事件、inbox 队列项与提交快照（含 `prose_text`）、commands（书/线程/session 范围）、run、requests、context_sources、approvals、artifacts、write_effects、compactions、book_grants、interactions、migration_pending、maintenance_fences 的书级记录、book/thread scope 事件、backup_bindings 的目标书映射，以及书级 `book_agent_memory`、`book_decisions` 与该书 `writer_profile_events`；SHALL NOT 删除该用户其它书的助手数据、user 级 `writer_profiles`/`assistant_personas`、账号级 `agent_migration_records`、书稿/设定/角色/大纲/知识库与书级知识副本/模型配置等作品数据。清理 `agent_approvals`（含 `origin='legacy_import'` 且 `run_id` 可空的旧 gate 历史行）SHALL 按 `user_id`/`novel_id`/`session_id`/`message_id` 归属匹配，SHALL NOT 仅按 `run_id`。删除确认弹层 SHALL 明确列出会同时删除该书的助手对话、书级记忆与决策（不可恢复）；删除 SHALL 幂等、可重试，重复删除不产生孤儿或额外副作用；删除后旧窗口/迟到的继续、授权、队列提交不得复活旧数据。

#### Scenario: 活动 run、held 队列与队列快照一并清理

- **WHEN** 作家删除一本助手仍在运行、还有 held 队列与 `prose_text` 快照的书
- **THEN** 该书 run 被取消/收口，书级 fence 阻止 worker 写入；删除后该书全部助手表与关联表（含队列快照、held 项、交互、事件）按书查询为零，该书其它作品按既有软删语义处理

#### Scenario: 重复删除幂等

- **WHEN** 对同一已删书再次调用删除
- **THEN** 删除仍成功，不产生错误或残留助手行，也不影响其它书的助手数据

#### Scenario: 删除确认告知助手数据

- **WHEN** 作家点开删书确认
- **THEN** 弹层显示原生作品数据之外还会删除的助手对话/书级记忆/决策清单与不可恢复提示；取消则不删除

#### Scenario: 删书后迟到操作不复活

- **WHEN** 已删书的旧窗口提交继续队列、批准授权或清空归档会话
- **THEN** 服务端因目标书/会话不存在而拒绝，不创建队列项/run/行

#### Scenario: 旧 gate 历史审批按归属随书清除

- **WHEN** 作者删除含 `origin='legacy_import'` 旧 gate 历史审批（`run_id` 为空）的书
- **THEN** 该书旧审批按 user/novel/session/message 归属被清除，不因 run_id 为空而残留孤儿；其它书的历史审批与账号级迁移记录不受影响
