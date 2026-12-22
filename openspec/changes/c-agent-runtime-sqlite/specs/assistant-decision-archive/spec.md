## REMOVED Requirements

### Requirement: 决策档案文件契约

**Reason**：决策档案改为 SQLite 表；每书写 JSONL 文件、首行文件契约与运行时文件读写退役。

**Migration**：旧 `decisions/*.jsonl` 由一次性 importer 按 id 迁入 `book_decisions`；校验后下线文件；分层注入与召回语义保留。

### Requirement: 存量迁移

**Reason**：该 requirement 描述 DB→文件的迁移方向，与当前 SQLite 唯一事实源相反。

**Migration**：旧 DB `book_decisions` 行与旧决策文件合并导入同一 SQLite 表，按 id 去重；不再有“启动写决策文件”的迁移。

## ADDED Requirements

### Requirement: 决策档案 SQLite 契约

本书项目决策 SHALL 以 SQLite 表持久化（`book_decisions`），每行至少含 id、novel_id、decision、reason、created_at；追加语义、不静默截断，删除书籍时级联清理。读取/注入/召回 SHALL 只读写数据库，SHALL NOT 读写 `DATA_ROOT/decisions` 文件。决策写入 SHALL 经服务层与幂等/归属校验。

#### Scenario: 决策入库可召回

- **WHEN** 作家拍板「主角不能飞」，助手调用决策写入
- **THEN** 决策在 SQLite 中追加一条；后续对话注入与 recall 工具按同一数据源读取，不依赖文件

#### Scenario: 删书级联

- **WHEN** 作家删除一本书
- **THEN** 该书全部决策行随助手数据清理，零孤儿

### Requirement: 决策档案存量导入

旧 `decisions/*.jsonl` 与 DB 存量决策 SHALL 在迁移时合并导入 SQLite，按 id 幂等去重；旧 files 校验通过后下线。迁移失败 SHALL NOT 阻塞应用主流程，但源数据 SHALL 保留重试。

#### Scenario: 旧决策迁入

- **WHEN** 旧目录存在多本书的决策 JSONL
- **THEN** 迁移后 SQLite 中存在对应决策行，id/时间/理由不丢；旧文件可按迁移结果清理
