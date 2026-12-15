# assistant-decision-archive Specification

## Purpose

书级项目决策作为带来源、版本与时间戳的上下文源进入助手对话：预算内注入当前 user 消息尾部，超预算按「最近全文→更早索引→尾注计数」降级并保留 recall_decisions 按需召回；决策不自动进入正文生成，只有作者显式提升并确认的写作规矩才作用于正文。

## Requirements

### Requirement: 决策档案文件契约

本书项目决策 SHALL 以 JSONL append-only 持久化于 `DATA_ROOT/decisions/<novel_id>.jsonl`，每行一条（id/decision/reason/created_at），全量留档永不截断。追加 SHALL 为单行 append；删除（删书级联）SHALL 移除整个档案文件。决策写入与读取 SHALL 走文件，DB book_decisions 表 SHALL 停止读写（存量迁移后归档）。

#### Scenario: 决定落盘可直读
- **WHEN** 作家拍板「主角不能飞」，agent 调 remember_decision 留痕
- **THEN** `decisions/<novel_id>.jsonl` 追加一行含 decision/reason/日期，文本编辑器可直接读

#### Scenario: 删书级联
- **WHEN** 作家删除一本书
- **THEN** 该书决策档案文件一并移除（零孤儿）

### Requirement: 按需召回工具

agent SHALL 提供 recall_decisions 工具（read 类免授权）：按关键词子串过滤（decision/reason 不区分大小写）与条数上限返回档案中的历史决策（含日期与理由）。工具 SHALL 在所有页签域可见（共享读集合）。输出 SHALL 对单条超长决策裁剪。

#### Scenario: 作家提起半年前的决定
- **WHEN** 作家说「之前不是说主角不能飞吗」且该决定只存在于索引层
- **THEN** agent 调 recall_decisions("飞") 拉到全文（含日期与理由），如实按档案回答

#### Scenario: 空档案
- **WHEN** 本书还没有任何决策时调用
- **THEN** 返回如实的空提示（不编造）

### Requirement: 存量迁移

启动迁移 SHALL 把 DB book_decisions 表存量按同契约追加写入决策档案（幂等：同 id 已在档即跳过）；DB 行 SHALL 保留归档（代码不再读写）；迁移失败 SHALL NOT 阻塞启动。

#### Scenario: 老决定进档案
- **WHEN** 带存量决策的旧库启动新版
- **THEN** 决策档案包含全部存量决策，注入与召回可见；重复启动不重复写入

### Requirement: 决策上下文源注入

书级决策 SHALL 作为带来源、版本、时间戳的上下文源进入助手对话，由统一上下文装配器按预算注入当前 user 消息尾部或对应作用域；超预算 SHALL 按“最近全文→更早索引→尾注计数”降级，并保留按需召回入口。决策 SHALL NOT 自动进入正文生成；只有作者明确提升为 `writing_rule` 并确认后才可作用于正文。旧“决策写进系统提示词/写作规矩 800 字层维持现状”不再作为契约。

#### Scenario: 决策注入与召回

- **WHEN** 作家在对话中需要想起半年前的决定
- **THEN** 当前上下文含可回看的注入来源/版本；超预算部分可用召回工具读取，不静默丢失

#### Scenario: 决策不自动进正文

- **WHEN** 书里有一条项目决策但未被提升为写作规矩
- **THEN** 助手对话可见，章节正文生成不自动携带；作者显式提升并确认后才生效
