# assistant-effects Specification

## Purpose
助手写操作的效果声明与呈现：写 effect 元数据、按域刷新，以及可见页面上的写入回执与撤销衔接。

## Requirements

### Requirement: 结构动作工具收编

agent SHALL 提供六个结构管理写工具（confirm_chapter/unconfirm_chapter/archive_chapter/unarchive_chapter/add_volume/add_chapter），kind=write SHALL 经统一 PolicyEngine 的两层授权与硬地板、能力核走 caps/ 直调（与面板同源），写授权卡携带人话预览。写成功后 SHALL 以写 effect/事件投影刷新树与卡片状态，前端 SHALL NOT 重放保存。

#### Scenario: 确认章纲

- **WHEN** 作家说「确认第七章章纲」
- **THEN** agent 调 confirm_chapter → 授权卡→允许 → 章纲确认落库 → 回执＋树刷新

#### Scenario: 新增一卷

- **WHEN** 作家说「开第二卷」
- **THEN** agent 调 add_volume → 授权卡→允许 → 卷创建落库 → 回执＋左侧树出现新卷

### Requirement: 世界观三件收编

agent SHALL 提供世界观三件读/产卡工具（draft_worldbuilding/check_worldbuilding/lore_suggest），与设定·世界观面板同源，产物过目采纳不自动写回。

#### Scenario: 起草世界观
- **WHEN** 作家说「帮我起草世界观」
- **THEN** agent 产世界观候选卡，过目后由作家采纳

### Requirement: 写效果声明与权威刷新

写类工具 SHALL 声明 effect 元数据（domain，可选 target），服务端成功写入后 SHALL 以事件/权威结果发布影响，事件至少含 effectId、实体/字段、before/after、实体版本、undoable、回执身份；前端 SHALL 按域刷新读模型，不再执行可见写入重放、延迟字段保存或采纳后的二次重试写入。页面可见性 SHALL 不决定写是否发生；不可见目标只刷新读模型。停止/断线/重连后，已成功写入的 effect 仍 SHALL 可从前述事件/读模型恢复，未成功写入不得宣称已生效。只有 undoable effect 提供撤销；服务端未接 effect/undo adapter 的写入不得自动覆盖。effect 事件 SHALL 足以让客户端区分“可撤销”与“不可撤销”、按版本保护调用 `undo_effect`，并在后续修改导致冲突时显示可读冲突（见 `assistant-visible-write`）。`superseded` 审批旧卡被拒绝执行时 SHALL NOT 产生写 effect 或成功事件。

#### Scenario: 确认章纲后刷新

- **WHEN** 助手成功执行确认章纲
- **THEN** 服务端发出 effect/事件，前端按章节域刷新，树状态更新

#### Scenario: 失败不刷新为成功

- **WHEN** 写工具失败或授权被拒/审批卡 `superseded`
- **THEN** 事件标明失败/拒绝，前端不把目标显示成已改，不触发假刷新

#### Scenario: 断线后重连

- **WHEN** 写成功后客户端断线又重连
- **THEN** 已写入内容与 effect 状态由快照/事件恢复，不丢刷新、不重复写

#### Scenario: effect 事件携带可撤销依据

- **WHEN** 服务端广播一次成功写入的 effect 事件
- **THEN** 事件含 effectId、实体/字段、before/after、实体版本、undoable 与回执身份；客户端只据此决定是否显示“撤销助手这次更新”并可在页面卸载后从回执访问
