## ADDED Requirements

### Requirement: 字段写入核的形状与合并

字段写入工具 SHALL 按字段族正确合并与写入，SHALL NOT 因浅合并或字符串化造成数据丢失/类型损坏：

- `write_chapter_fields` 一次写同一族多个字段（`summary+characters` 同属 outline，`required_changes+prohibitions` 同属 memo）时，SHALL 逐族深合并，两个字段都落库；preview 与 `write_log.changes` 与实际落库一致；
- `write_settings_field` 写世界条目（history/factions/constraints/extra）SHALL 按结构化行写入（合并/去重/上限），SHALL NOT 以 `str(value)` 的 Python repr 落库；
- `write_settings_field` 写 `no_power` SHALL 落布尔，SHALL NOT 落字符串 `"False"`（读取侧仍为真）；
- 参数形状不合法时 SHALL 返回可读错误并零写入，SHALL NOT 以字符串兜底落库。

#### Scenario: 章纲同族双字段
- **WHEN** 助手一次写 summary 与 characters
- **THEN** 两个字段都在库中且 preview/write_log 都记录二者

#### Scenario: 世界条目结构化
- **WHEN** 助手写世界势力/铁律条目
- **THEN** 库中为结构化行数组，世界面板 GET 能显示全部条目，不出现空列表或 repr 字符串

#### Scenario: 关闭现实向
- **WHEN** 助手把 no_power 从 true 改为 false
- **THEN** 读取侧得到布尔 false，现实向开关确实关闭

#### Scenario: 非法形状零写入
- **WHEN** world 条目收到非数组/非对象形状
- **THEN** 返回可读错误，库与版本历史零变化
