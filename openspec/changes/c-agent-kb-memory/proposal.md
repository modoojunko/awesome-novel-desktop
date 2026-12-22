# Proposal: c-agent-kb-memory

## Why

知识库与记忆目前各自是半截闭环：agent 的 `kb_search` 不返回条目 id、`kb_read` 读不到官方基线/实例、`kb_create_entry` 拿到 tuple 后在已提交后抛错；官方层门禁在读工具上被绕过，instance 路由没有归属校验；书级副本是一次性快照且不传播 overlay。记忆侧则存在“暂停不拦工具写入、敏感信息先存后问、清空不清理来源事件、画像总结无并发 claim”，并且书级写作规矩只进对话、不进正文。需要把知识检索与记忆写入治理都变成可验证的服务契约。

## What Changes

- 新增 `knowledge-retrieval`：统一 KnowledgeService 查询；FTS5 派生索引；merged/账号/书级/实例内容检索；稳定 entry_id；检索排序/分页/修订失效；索引可重建，不引入文件索引。FTS5 虚表/shadow/触发器在 db-generation 显式 derived/excluded，版本搬运/迁移后按源表重建，新 FTS 表内省自动排除。
- 修通 agent 知识读写闭环：搜索返回 id、读取支持 baseline/merged/instance；创建返回真实实体、写/更新有事务与版本约束；官方层门禁、账号归属和 instance 路由在服务端校验。
- 书级副本保留“复制即脱离”语义，但增加显式三方差异同步（持久 source_version/source_baseline_json/local_modified/source_state；分组“新增 / 有更新 / 来源不再提供（保留本地副本） / 隐藏 / 恢复 / 本地已修改 · 需选择”；预览与幂等应用）；本地改过的条目永不自动覆盖/删除，冲突逐条选择保留本地/采用新源/另存新源（仅当前书并命名去重）；实时官方查询/读取/新建副本按档位 feature 门禁（读工具不例外），已复制书内副本不受降级门禁并继续可用、不可见来源不进差异；唯一入口“设定 › 书级知识”，面板“书级知识同步”；修复书级文风筛选。
- 记忆重构：书级记忆分类为 `writing_rule / decision / note`，行有 `kind/cleared_at`；只有写作规矩进入正文生成；作家画像只用于助手起草并有 `cleared_at`/paused。影响正文的记忆写入与敏感画像写入需作者确认，统一持久化 `agent_interactions` 六态（pending/approved/denied/expired/superseded/withdrawn）；可免确认的授权只来自服务端记录的作者 message id/明确记忆指令、`memory_consent` 证据或 UI 确认/修改确认（interaction id），模型工具参数中的“用户同意”无效；pending 不阻塞 run、确认只影响后续 run；可修改后以最终文本确认并保留原提案/终稿；敏感项走 profile_proposal；“暂停画像学习”只控制画像的自动/agent 写入，书级写作规矩不自动学习、逐条可停用/删除；主入口“设定 › 写作记忆”，按组清空 `clear_writing_rules`/`clear_notes` 均不隐式清 `book_decisions`/项目决策/画像；清空为软清除水位（保留审计但不注入/不总结）、该范围 pending 转 withdrawn；后台总结原子 claim、去重、补采纳/拒绝事件；时间统一 UTC。
- 退役 `assistant-memory` 的旧书级记忆/注入链/免授权自维护 requirement 与 `writing-assistant` 的旧作家画像 requirement，替换为上述契约。
- 基线同步补版本单调性保护（不静默降级到旧版本）；官方层降级不删除书级已复制副本、不进入同步新增、恢复档位后重新可见。

## Capabilities

### New Capabilities
- `knowledge-retrieval`: 知识查询、派生索引、稳定标识、读写闭环与访问边界；书级/实例/官方的统一检索契约。

### Modified Capabilities
- `assistant-memory`: 记忆分类、写入确认、正文注入、画像/总结生命周期与存量兼容。
- `writing-assistant`: 移除旧作家画像 requirement（由新记忆契约承接）。
- `knowledge-base`: 增补书级副本显式差异同步。
- `knowledge-baseline`: 增补基线版本单调性与同步安全。
- `assistant-decision-archive`: 移除旧“分层写进系统提示词/800 字层”要求，改用上下文来源注入。

## Design Impact

- **受影响端**：C端。
- **受影响屏/弹层**：知识库页/书级副本显式同步入口与预览（含本地冲突/官方不可见提示）；书级记忆/写作规矩管理入口（按用于正文/只用于对话分组，来源/启停/删除/清空）；助手/设定面板的记忆确认与敏感提案；画像编辑/暂停/清空；写作助手对话中的记忆回执。
- **对象状态**：复用既有 notice/pill/授权卡语义；新增记忆确认采用既有卡面/notice 形态；不新增颜色/语气词/第四种胶囊。
- **是否触碰两端共享段**：否。
- **原型先行**：更新知识库与写作助手相关原型（书级同步预览、记忆确认、画像状态）；登记 ADJUSTMENTS；设计工件由实现侧自查，如出现新形态另走设计侧会话。

## Impact

- **后端**：`kb/*`（检索/索引/instance/router/service）、`assistant/tools_kb.py`、`assistant/memory.py`、`assistant/profile.py`、`assistant/router.py`（记忆/画像写入/画像注入）、`write/*`（写章上下文注入写作规矩）、`prompt*`（上下文装配登记来源）。
- **数据**：SQLite 额外知识索引表/修订（派生；迁移排除并重建）；`kb_book_entries.source_version/source_baseline_json/local_modified/source_state/resolved_source_version`；`book_agent_memory.kind/cleared_at`、`writer_profiles.cleared_at`；`agent_interactions`（统一确认/画像提案）；旧列搬运默认值（旧记忆 note）；无新增文件存储。
- **测试**：FTS 中文检索/重建/权限；知识读写闭环与实例归属；书级同步差异；记忆确认/暂停/清空/敏感提案；总结幂等/竞态；正文与对话注入边界；跨账号。
- **兼容性**：已有 KB/记忆/决策表与旧文件导入按 runtime 迁移处理；FTS 索引可重建；不引入 embedding/外部检索服务。
