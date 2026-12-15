# knowledge-retrieval Specification

## Purpose
定义知识库的统一检索与 agent 读写闭环：源表是事实源，FTS 索引可重建；查询返回稳定 id；实例/官方/账号/书级检索域可组合且按权限收窄；书级副本的差异同步显式且可预览。

## Requirements

### Requirement: 统一知识查询与派生索引

知识检索 SHALL 通过统一 KnowledgeService 查询合并域（官方基线、用户 overlay、账号库、书级副本、实例）；结果 SHALL 带稳定 entry_id、标题/摘要、来源层、适用条件与可比较的排序信息。全文本索引 SHALL 是 SQLite 内可重建的派生数据，源表 SHALL NOT 从索引反推；写入/更新、基线同步、overlay/隐藏、书级同步后 SHALL 使相关索引/修订失效或更新。检索 SHALL 支持分页与游标失效，SHALL NOT 依赖文件全文扫描。FTS5 虚表及其 shadow/触发器在版本库搬运中 SHALL 按 `db-generation` 的 derived/excluded 登记处理，不进入 plan/`tables_skipped`/完整性损失，也不从源库复制；目标库迁移完成后 SHALL 从源表全量重建，重建完成/修订更新后检索可用。索引重建失败或未完成时 SHALL 返回可读“索引需重建”错误，不得使用旧索引或返回空结果冒充正常；重建不修改源数据。

#### Scenario: 中文自然语言查询命中

- **WHEN** 作者/agent 用中文描述查询一条知识
- **THEN** 检索通过派生索引召回并按来源/条件返回条目 id 与摘要；结果可继续读取

#### Scenario: 索引损坏重建

- **WHEN** FTS 索引缺失或损坏
- **THEN** 系统从源表全量重建索引；重建期间源数据不被修改，重建完成后查询恢复；重建前不可用旧索引返回结果

#### Scenario: 写入后检索可见

- **WHEN** 作者或 agent 新增/修改/隐藏一条知识
- **THEN** 后续查询在修订更新后反映变化；不可见的官方条目/跨账号条目不返回

#### Scenario: 跨版本迁移后重建 FTS

- **WHEN** 旧库含 FTS5 虚表及 `_data/_idx/_content/_docsize/_config` shadow 与同步触发器，迁移到新版本后启动
- **THEN** 这些派生结构被排除出通用搬运与 `tables_skipped`；目标按源表重建索引，重建完成后中文查询命中与源语义一致；旧 shadow/触发器不污染目标

#### Scenario: 新增 FTS 表自动排除

- **WHEN** 后续版本新增一个 FTS5 索引表及其 shadow/触发器
- **THEN** `sqlite_master` 内省自动将其归为 derived/excluded 并在 carry 后重建，不因未手工登记而破坏完整性或清理门禁

### Requirement: Agent 知识读写闭环

agent 的知识工具 SHALL 形成“搜索→读取→创建/更新→回执/撤销”闭环：搜索结果 SHALL 包含可用的 entry_id；读取 SHALL 支持官方基线（按档位）、用户条目、overlay 与实例内容；创建 SHALL 返回真实条目/可读错误，校验失败或写入失败 SHALL NOT 先提交后报错；更新 SHALL 带版本/rev 校验，冲突时返回可操作错误。所有写入 SHALL 通过既有写链/授权/effect 记录，不绕开策略。

#### Scenario: 搜索后读全文

- **WHEN** agent 搜索结果含风格/写法条目
- **THEN** 结果含 entry_id，agent 能读到条目全文或实例内容，而不是再次用可能命不中的子串搜索

#### Scenario: 创建失败不残留

- **WHEN** agent 创建知识条目的参数不合法
- **THEN** 系统回可操作的参数错误，数据库没有提交半条记录，模型重试不会产生重复

#### Scenario: 更新冲突

- **WHEN** 条目在 agent 读取后被作者修改
- **THEN** 写入提示版本冲突并要求重新读取，不静默覆盖作者编辑

### Requirement: 知识访问边界

知识查询/读取/实例列表/写入 SHALL 按 `user_id`、书级 scope 和条目归属校验；任意按 id 的入口 SHALL 不能读取或修改其它账号/其它书的数据。实时官方基线/overlay 的查询、搜索、读取，以及从实时官方层新建/同步书级副本，SHALL 按当前用户档位的 feature（如 `kb-official`）在服务端判定门禁，读工具、API、检索结果都遵循同一门禁，不得因只读绕过；`kb_search_craft` 与 `kb_read` 命中实时官方内容时同样经 PolicyEngine。已复制进书的书级知识副本 SHALL 是复制即脱离的书内内容：不按实时官方 feature 门禁，官方层降级后仍可在该书阅读、检索、用于写作与助手，不被隐藏/删除；来源当前不可见（`source_hidden`，降级）与来源不再提供（`source_removed`，已删除）SHALL 分开标记且都不自动删除副本。官方降级期间不可见来源 SHALL NOT 进入书级同步差异的“新增/有更新”，档位恢复后可重新看到来源并作为新的变化同步。注意书级知识副本是书内内容、不是助手私有记忆：它不受知识档位降级影响，也不受单书交付的助手私有数据排除影响。条目的隐藏/overlay 状态 SHALL 在 merged 视图中一致生效；实例路由/服务 join 所属 entry 做归属与权限校验。

#### Scenario: 跨账号 id

- **WHEN** 账号 B 用账号 A 的 entry/instance id 访问
- **THEN** 返回不可见/404，不返回内容也不允许写入

#### Scenario: 官方层门禁

- **WHEN** 免费用户请求只对 `kb-official` 开放的基线条目
- **THEN** 服务端按档位拒绝并返回升级引导，不通过工具/搜索泄露内容；`kb_search_craft`/`kb_read` 同样被门禁

#### Scenario: 官方降级后书内副本可用

- **WHEN** 用户档位不再允许官方层，但书中已复制了官方条目
- **THEN** 该书级副本仍可读、可检索、可用于写作与助手；显示“来源当前不可见（保留本地副本）”，不自动删除；同步不新增不可见官方来源；档位恢复后来源重新可见并可按新变化同步

#### Scenario: 隐藏传播

- **WHEN** 作者隐藏一条基线/官方条目
- **THEN** 该用户 merged 查询与可选书级副本的同步差异中不再包含它

#### Scenario: 书级副本不属于助手私有数据

- **WHEN** 账号降级、删号或导出单书交付包
- **THEN** 书级知识副本按作品数据保留/导出，不因助手私有数据清理而删除，也不因实时官方档位门禁而禁用
