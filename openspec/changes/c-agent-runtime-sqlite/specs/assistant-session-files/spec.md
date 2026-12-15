## REMOVED Requirements

### Requirement: 会话文件目录契约

**Reason**：助手会话改由 SQLite 存储；JSONL 目录/文件首行 meta/append-only 写文件不再是事实源。保留文件契约会与新存储产生双事实源。

**Migration**：存量 JSONL 由一次性 importer 导入 SQLite；迁移校验后下线旧文件。运行时不再读写 sessions 目录。

### Requirement: 线程解析与会话新建

**Reason**：线程当前会话改由 SQLite 显式指针决定，不再扫描目录/读 meta；`/new` 改为数据库事务。

**Migration**：旧文件中的会话全部导入为归档会话，当前会话按 created_at/最新消息确定；`/new` 新语义见 `assistant-storage`。

### Requirement: 存量迁移

**Reason**：DB→JSONL 的启动迁移路径退役；新版本整体改为 SQLite 唯一事实源，旧 DB 助手表与 JSONL 一起由专用 importer 迁入新表。

**Migration**：旧 DB 行保留在原库作只读来源，不再写回；迁移报告与校验见 `assistant-storage`。

### Requirement: 加载自愈

**Reason**：文件尾部半行与 meta 重写的问题不再存在；run turn 的恢复语义改由持久化 run/事件与 interrupted-turn 收口承担。

**Migration**：SQLite 中的 streaming 行在重启时按 interrupted 收口；旧文件 streaming 行在导入时收口，不保留“运行中”假象。
