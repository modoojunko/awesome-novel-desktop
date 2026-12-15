# novel-delete Specification

## Purpose

书架（/novels）删除小说的确认门禁：以「输入书名原文」作不可逆删除的防误删闸，并让输入在现实书写条件下可达成——空白差异不拦、原文可一键复制。

## Requirements

### Requirement: 删除确认输入门禁（空白容错比对）

- 书架删除小说 SHALL 呈现输入确认弹窗：不可撤销警示＋原文书名＋输入框＋「确认删除」按钮；「确认删除」SHALL 仅在输入与书名**剥除全部空白后逐字相等**时可用。
- 空白差异（空格／制表符／全角空格／不换行空格／首尾空白）SHALL NOT 阻止匹配——全角括号字形留白视觉似空格而实无，手敲带入空白 SHALL 仍可确认；书名内容（文字与标点）不符 SHALL 保持禁用。
- 输入可删除且「确认删除」可用时按 Enter SHALL 触发删除；不可用时 Enter SHALL 无效。

#### Scenario: 手敲带入空格仍可确认

- **WHEN** 书名为 `soushu2025.com@【恐怖】《13路末班车》【作者：老八零】[搜书吧]`（零空格），用户输入 `soushu2025.com@ 【恐怖】《13路末班车》【作者：老八零】 [搜书吧]`（视觉空隙处带空格）
- **THEN** 「确认删除」可用，点击后删除该书并以 toast 告知成功

#### Scenario: 内容不符恒禁用

- **WHEN** 用户输入缺字、错字或输错标点的书名（剥除空白后与原文不等）
- **THEN** 「确认删除」保持禁用，Enter 不触发删除

### Requirement: 确认原文一键复制

- 弹窗 SHALL 在确认文案旁提供「复制」按钮：点击 SHALL 将原文书名写入剪贴板并就地反馈「已复制」（短促自复，不新增形态）；写入失败 SHALL 弹 err 语气提示且带「重试」可点击出口。
- 复制 SHALL NOT 改动输入框内容，SHALL NOT 直接放行确认门禁（粘贴后仍须过比对）。

#### Scenario: 点复制后粘贴可过门禁

- **WHEN** 用户点「复制」后将剪贴板内容粘贴进输入框
- **THEN** 粘贴内容与原文逐字相等，「确认删除」可用

#### Scenario: 剪贴板失败带重试出口

- **WHEN** 剪贴板写入失败（权限拒绝／宿主不支持）
- **THEN** 弹出「复制失败」提示，附「重试」按钮可再次尝试

### Requirement: 确认执行与取消路径

- 「确认删除」点击 SHALL 调删除接口并在成功后移除书架卡片、以 toast 告知《书名》已删除；失败 SHALL 以 toast 告知失败且卡片保留。
- 「取消」与关闭 SHALL 关闭弹窗且不做任何改动。

#### Scenario: 删除成功移除卡片

- **WHEN** 用户在门禁通过后点「确认删除」且接口成功
- **THEN** 该书卡片从书架移除，toast「《书名》已删除」

#### Scenario: 取消零副作用

- **WHEN** 用户点「取消」或关闭弹窗
- **THEN** 弹窗关闭，书目与输入状态不发生任何改动

### Requirement: 软删后不可再打开

- `DELETE /novels/{id}` SHALL 为软删（`novels.status="deleted"`，行与数据保留），但软删书 SHALL 对所有业务入口不可达：详情、树、设定、卷章、角色、伏笔、文风影子、题材以及按书 id 的写作/规划读写端点 SHALL 一律 404；SHALL NOT 返回软删书内容。
- 书架列表与按 slug 查询 SHALL NOT 出现软删书；项目配额计数 SHALL NOT 计入软删书。
- 删除端点 SHALL 保持幂等：重复删除同一本已删书 SHALL 仍返回成功（双击/多窗口不报错）。
- 工作台打开软删书（历史链接／直接输入 URL）SHALL 收到 404 并回到书架，以信息提示说明「作品不存在或已删除」；SHALL NOT 渲染空工作台。

#### Scenario: 删后所有入口 404

- **WHEN** 用户删除作品后以原 id 请求详情、树、设定、卷章、角色、伏笔、文风影子或写入接口
- **THEN** 全部返回 404；软删行仍在库，但任何端点都不返回其内容

#### Scenario: 历史链接回书架

- **WHEN** 用户经历史链接或直接输入 URL 打开已删除作品
- **THEN** 工作台不渲染该书内容，回到书架并提示「作品不存在或已删除」

#### Scenario: 重复删除幂等

- **WHEN** 对同一本已删书再次调用删除
- **THEN** 接口仍返回成功，不产生错误提示或数据变化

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
