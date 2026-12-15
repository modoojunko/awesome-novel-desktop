## REMOVED Requirements

### Requirement: 会话存储与 compact

**Reason**：存储已由 `assistant-storage` 的 SQLite 线程/session 模型承载；上下文分层、compact 与缓存前缀规则由 `assistant-context` 用 seq 投影重写；线程结构命令由 `assistant-runtime`/客户端同步承载。旧 requirement 同时绑定文件/下标/不落库注入语义，与当前设计冲突。

**Migration**：/new 的归档与指针语义见 `assistant-storage`；/compact、上下文分层、容量与压缩失败降级见 `assistant-context`；授权书级与运行命令语义见 `assistant-policy`、`assistant-runtime`。既有过程/卡片/重启续聊 UX 由 `assistant-client-sync` 的事件快照承接，不丢失功能承诺。
