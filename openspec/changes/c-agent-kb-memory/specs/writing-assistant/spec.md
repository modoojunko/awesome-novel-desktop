## REMOVED Requirements

### Requirement: 作家画像与定期总结

**Reason**：新记忆契约把画像定义、暂停范围、敏感提案、清空来源与后台总结幂等定义为 `assistant-memory` 的独立 requirement；旧 requirement 只描述画像存储/来源但未覆盖这些治理边界，且与“画像只用于起草、不注入正文”的新口径需要重新表述。

**Migration**：画像的当前/新增行为全部见 `assistant-memory` 的「作家画像与定期总结」requirement；旧画像数据保留并迁移。
