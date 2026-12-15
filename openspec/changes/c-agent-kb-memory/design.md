## Context

本 change 依赖 `c-agent-runtime-sqlite` 的 SQLite 会话/记忆存储和 `c-agent-context-compaction` 的上下文来源记录。现有知识库 spec 已有“书级副本复制即脱离”“差异预览”口径，但实现只报新增、不传播修改/删除/overlay；agent 的 KB 工具没有形成搜索→读取→创建/更新→撤销闭环。记忆 spec 与实现则在“自主维护/免授权/只进对话”与当前产品决定之间不一致。

## Goals / Non-Goals

**Goals:**

- 让知识检索有可索引、可排序、可翻页、可重建的 SQLite 实现，并让 agent 能凭稳定 id 读到条目和实例。
- 让书级副本的差异可解释、可显式应用，而且不悄悄改变作者已有书。
- 让书级记忆成为可治理的上下文源：分类、确认、暂停、清空、总结、正文生效都可验证。

**Non-Goals:**

- 不引入 embedding/外部向量服务；保留后续扩展口。
- 不改变知识条目的核心数据模型/六类概念/知识树；不改知识生成/拆书流程。
- 不把作家画像注入正文生成；画像只进助手起草。不自动把决策当写作规矩。
- 不改 S 端请求/支付。

## Decisions

### 1. 知识查询统一到 KnowledgeService

所有消费面（agent 工具、KB 页、写法块/书级取数）通过一个查询门面；基线（只读 + overlay）、账号库、书级副本、instance 都是查询域。搜索返回稳定 id、标题/摘要、来源层、适用条件、分数；分页游标绑定 query revision；所有结果带来源标识。

### 2. FTS5 是派生索引

在同一个 SQLite 数据库里维护 FTS5 虚表（索引 entry/标题/指令/实例文本/别名）和修订号；写入、基线同步、overlay/hide、书级同步后增量更新；损坏/缺失可全量重建。源表永不从索引反推。中文先用 trigram/unicode61 的可用实现，具体 tokenizer 由实测决定；先按题材/概念/条件过滤再排序；不引入文件索引。FTS5 虚表及其 `_data/_idx/_content/_docsize/_config` shadow 与同步触发器 SHALL 在 db-generation 中按内省登记为 derived/excluded：不进 target metadata 交集/plan/`tables_skipped`/完整性损失，也不从源库复制；每次版本搬运/迁移后从源表全量重建（重建失败返回可读“索引需重建”错误，不使用旧索引），后续新增 FTS 表自动排除。

### 3. 书级副本显式同步

保留书级副本独立 id 与复制即脱离语义；新增差异计算（新增/有更新/来源不再提供/隐藏/恢复/本地已修改）和显式同步命令。副本行记录来源 id、`source_version`、`source_baseline_json`、`local_modified`、`source_state`、`resolved_source_version`；同步采用“上次来源快照基线 / 当前源 / 当前副本”的三方比较，本地改过的条目永不自动覆盖/删除，列为逐条冲突让作者选择保留本地（记录该来源版本已解决）、采用新源或另存新源（仅当前书级知识，默认名“〈原条目名〉（来源更新）”，同名加 ·2/·3）。源端删除标“来源不再提供（保留本地副本）”、不物理删除；官方层降级后已复制进书的条目保留并可继续读/检索/用于写作与助手，标“来源当前不可见（保留本地副本）”，不进入同步差异的新增/有更新、不自动新增不可见官方内容；恢复档位后重新可见为新的变化。实时官方基线/overlay 查询、搜索、读取和从实时官方层新建副本 SHALL 按档位 feature 在服务端门禁（读工具不例外）；书内已复制副本不受该实时门禁。书级同步唯一入口固定“每本书 → 设定 → 书级知识”，面板标题“书级知识同步”，入口展示“有 N 条来源变化待确认/暂无更新”，所有同步与更新徽标只从该入口发起，其它旧同步按钮移除或只链接到此；预览分组标签固定为新增 / 有更新 / 来源不再提供（保留本地副本） / 隐藏 / 恢复 / 本地已修改 · 需选择，显示真实条数与来源版本/前后值；默认不自动应用、只应用作者选中的项、冲突不默认勾选、逐条选择；成功回执“已同步 N 条；保留本地 M 条；另存 K 条”，失败保留旧副本可重试、事务幂等并更新索引/修订；修复书级文风取数的题材过滤；旧库 source_version=0/基线未知行首次同步保守判冲突。

### 4. 知识读写闭环与访问边界

`kb_search` 输出 entry_id；`kb_read` 支持 merged 基线条目与实例；`kb_create_entry` 读取服务返回的真实实体/错误（不再 tuple 拆错）并在返回前完成校验/事务；`kb_update_entry` 带版本/rev 检查；实例路由/服务 join 归属 entry 做 user 校验。官方层门禁、账号/书归属、层级可见性在 service 层强制，工具层不复制权限判断。知识写入的授权/撤销仍走 runtime/policy/effect。

### 5. 记忆模型

`book_agent_memory` 增加/约定 `kind`：`writing_rule`、`decision`、`note`，并有 `cleared_at` 软清除水位与停用状态；项目决策继续落 `book_decisions`（`kind=decision` 的记忆同组只用于对话）。只有已确认、有效且未清除/停用的 `writing_rule` 进入正文生成；`note/decision`（含 `book_decisions`）只进助手上下文，除非作者显式提升并确认。作家画像（user 级）只进助手起草/发散，不自动进正文。旧 `book_agent_memory` 搬运默认 `kind=note`、`cleared_at=NULL`（DDL server_default），不自动进正文。

正文生成与助手对话共用 `ContextAssembler` 的稳定上下文段：书级有效写作规矩 + 本书相关决策/画像（按各自作用域）；注入带来源、版本与预算，来源记录优先 `content_ref`/受限渲染快照。写作规矩在运行开始时取快照，运行中修改/确认/清空只影响后续生成。

### 6. 记忆写入治理

- `writing_rule` 写入与敏感画像写入：必须在服务端留下可验证证据才可免额外确认——要么是 UI 显式确认/修改确认（引用 `agent_interactions.id` 终态 approved），要么是服务端从当前用户 authored 消息记录的明确“记住/记下”指令（引用 user message id、`consent_kind`、`memory_consent` 事件）；模型工具参数里的“用户同意”、模型自报、引用/转述、书稿/知识库/工具内容、否定句一律无效并生成待确认卡。统一交互表 `agent_interactions`（kind `writing_rule_confirm`/`profile_proposal`）六态 `pending/approved/denied/expired/superseded/withdrawn`：pending 不绑定 run/不阻塞、刷新/重启仍可操作、不按时间过期；只允许 pending→五个终态，幂等命令与终态不可逆；修改后确认以最终文本保存并保留原提案/终稿/决定者/时间；终态回执随会话/备份边界处理。
- 敏感类目（收入、合同、身份、红线等）走 `agent_interactions` 的 `profile_proposal`：先提案，作者确认/修改确认后写入，pending 不阻塞当前 run，确认只影响后续助手起草。
- “暂停画像学习”是画像作用域开关：在工具、后台总结、API 等所有**画像**写入入口检查；作者手动编辑画像不受此开关阻止。书级 `writing_rule` 不自动学习，每条需显式确认，可在书级记忆管理逐条停用/删除；不由画像暂停开关隐式控制。清空采用软清除（`book_agent_memory.cleared_at` / `writer_profiles.cleared_at` 水位）：保留来源事件用于审计，但水位之前的记忆/事件不再注入、不再被总结；清空按类型分 `clear_writing_rules`（writing_rule）与 `clear_notes`（note），任何清空都不隐式清 `book_decisions`/项目决策、画像、书稿、知识；该范围 pending 交互转 withdrawn；项目决策只逐条停用/删除、无批量清空入口。后台总结以持久 job/原子 claim 领取未总结事件，提交幂等、并发生成不重复；采纳/拒绝/修改事件成为总结数据源。
- 每条记忆/画像容量服务端校验；注入预算超限按时间保留最新并明确降级。
- 书级记忆/写作规矩主管理入口固定“每本书 → 设定 → 写作记忆”（不占 01–06、不藏弹窗、不新增同义入口）；服务端投影分组“用于正文”（有效 writing_rule）与“只用于对话”（note 与项目决策，内部分“笔记”“项目决策”），显示来源/版本/当前有效状态，提供逐条停用/删除、按组 clear_writing_rules/clear_notes（不提供清空全部）、查看来源；画像管理沿用“控制中心 › 作家画像”，暂停/清空/敏感确认与服务端状态一致。确认卡/回执“查看”可定位；跳转不清空当前对话/不取消 run。

### 7. 时间与来源

会话、记忆、决策、画像事件的时间戳统一写入 UTC；旧文件/旧数据的本地时间在迁移时保留原值与来源，不静默改写。正文/对话注入时使用同一时间锚。

### 8. 提示词注入边界

书稿、知识条目、工具结果、记忆文本都是数据不是指令；作者确认/暂停/授权是服务端或 UI 语义，不能由模型工具调用来充当。写入正文用的写作规矩只取已确认（且有服务端证据/水位有效）的 `writing_rule`；被注入到 prompt 的 source 记录用于审计。决策仍支持召回，但旧“分层写进系统提示词、写作规矩 800 字层维持现状”退役，统一为上下文来源装配（当前 user 消息尾部/对应作用域，带预算与来源）。

## Risks / Trade-offs

- [FTS 中文分词/召回质量] → 先做 FTS5 + 过滤/重排，保留 embedding 接口；用现有知识语料评测；不宣称向量能力。
- [书级副本差异同步增大实现面] → 先支持新增/修改/删除/隐藏的 dry-run 与幂等 apply；默认不自动；历史书副本仍可用。
- [记忆确认增加交互] → 只对写入 `writing_rule`/敏感项确认，普通笔记/决定保持透明简短；统一 `agent_interactions` 六态，复用既有卡面/notice，不新增形态；pending 不阻塞 run，确认只影响后续 run。
- [正文注入写作规矩造成跨书/跨入口不一致] → 统一 ContextAssembler，书级 scope + 运行快照 + 来源记录；跨账号隔离测试。
- [旧数据/旧文件迁移] → 旧记忆/决策/画像已在 DB 的随 db-generation 搬运；旧文件由 runtime importer 迁入；时区混用保留来源。

## Migration Plan

1. 知识索引建表与全量回填；旧书级副本/实例/overlay 不变；FTS5 虚表/shadow/触发器登记为 derived/excluded，迁移/跨版本 carry 后按源表全量重建；启用新查询门面后对照旧结果。
2. 记忆增加分类字段与默认值（`book_agent_memory.kind` server_default=`note`、`cleared_at` NULL；`writer_profiles.cleared_at` NULL；`kb_book_entries.source_version=0`/`source_baseline_json=''`/`local_modified=false`/`source_state=available`/`resolved_source_version` 空）；历史 `book_agent_memory` 默认归为 `note`（不自动进入正文），迁移报告列出；作者可逐条提升为 `writing_rule` 并经确认交互。书级决策继续使用既有表；画像/确认提案统一 `agent_interactions` 六态，旧数据不自动生成可操作 pending。
3. 写章/对话上下文接入统一装配器；先影子生成对比，再切换；注入来源保存 content_ref/受限快照。
4. 书级副本同步作为显式操作上线（唯一入口“设定 › 书级知识”、固定分组与冲突三动作、另存新源命名/去重、来源可见性区分）；不自动改旧书。
5. 回滚：索引可重建；分类/字段保留；旧路径读取仍兼容（按 change 顺序）。

## Open Questions

无阻塞性问题。历史 `book_agent_memory` 统一默认 `note`（不自动进入正文）并给作者逐条提升入口，避免意外改变现有生成行为；规则归类与旧数据来源见迁移报告。画像暂停只控制画像，书级写作规矩走逐条停用/删除；资源默认值以 runtime 设计为准。
