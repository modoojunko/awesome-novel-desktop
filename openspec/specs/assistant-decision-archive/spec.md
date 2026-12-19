# assistant-decision-archive Specification

## Purpose

书级项目决策作为带来源、版本与时间戳的上下文源进入助手对话：预算内注入当前 user 消息尾部，超预算按「最近全文→更早索引→尾注计数」降级并保留 recall_decisions 按需召回；决策不自动进入正文生成，只有作者显式提升并确认的写作规矩才作用于正文。

## Requirements

### Requirement: 按需召回工具

agent SHALL 提供 recall_decisions 工具（read 类免授权）：按关键词子串过滤（decision/reason 不区分大小写）与条数上限返回档案中的历史决策（含日期与理由）。工具 SHALL 在所有页签域可见（共享读集合）。输出 SHALL 对单条超长决策裁剪。

#### Scenario: 作家提起半年前的决定
- **WHEN** 作家说「之前不是说主角不能飞吗」且该决定只存在于索引层
- **THEN** agent 调 recall_decisions("飞") 拉到全文（含日期与理由），如实按档案回答

#### Scenario: 空档案
- **WHEN** 本书还没有任何决策时调用
- **THEN** 返回如实的空提示（不编造）

### Requirement: 决策上下文源注入

书级决策 SHALL 作为带来源、版本、时间戳的上下文源进入助手对话，由统一上下文装配器按预算注入当前 user 消息尾部或对应作用域；超预算 SHALL 按“最近全文→更早索引→尾注计数”降级，并保留按需召回入口。决策 SHALL NOT 自动进入正文生成；只有作者明确提升为 `writing_rule` 并确认后才可作用于正文。旧“决策写进系统提示词/写作规矩 800 字层维持现状”不再作为契约。

#### Scenario: 决策注入与召回

- **WHEN** 作家在对话中需要想起半年前的决定
- **THEN** 当前上下文含可回看的注入来源/版本；超预算部分可用召回工具读取，不静默丢失

#### Scenario: 决策不自动进正文

- **WHEN** 书里有一条项目决策但未被提升为写作规矩
- **THEN** 助手对话可见，章节正文生成不自动携带；作者显式提升并确认后才生效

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
