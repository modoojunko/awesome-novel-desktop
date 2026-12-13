# assistant-effects Specification

## Purpose
TBD - created by archiving change c-agent-effects. Update Purpose after archive.

## Requirements

### Requirement: 写操作 Effect 系统

agent 的每个写类工具 SHALL 声明 effect 元数据（domain；target 可选，字段类工具可只给 domain）。router 在 run_end 事件中注入 effects 数组。前端 Aui2Dock SHALL 在收到 run_end 时提取 effects 并调 onEffects 回调。NovelWorkspace SHALL 实现按域刷新（复用已有加载函数），SHALL NOT 全量重拉。

写类工具命中当前可见页面字段时，Aui2Dock SHALL 先把该写步的可见填入/字段级保存排入 per-run 队列；到 run_end/onDone 时先等待本 run 的可见写入完成，再消费本 run 的 effects 做按域刷新。effects 无 target/step 身份，前端 SHALL NOT 按域跳过刷新；页面 dirty 守卫照常决定是否重载（可见写入只更新本次字段的快照，其它未保存编辑仍会挡住重载）。dirty 状态 SHALL NOT 阻止作家已显式采纳或已授权的可见填入；自动授权（非明确采纳）不得抢占聚焦/脏字段（见 assistant-visible-write）。

volume 写工具 SHALL 声明 `effect_domain="volumes"`，宿主 SHALL 有对应的卷列表/卷详情刷新；其余结构动作的 effects 语义不变。

#### Scenario: 确认章纲后树刷新

- **WHEN** agent 执行 confirm_chapter 成功
- **THEN** run_end 事件携带 effects（domain=chapters），Aui2Dock 调 onEffects，NovelWorkspace 刷新章节列表，左侧树第七章变绿

#### Scenario: dirty 保护

- **WHEN** 作家正在编辑某字段未保存，agent 执行写操作且目标不在当前可见页面
- **THEN** 刷新跳过（NovelWorkspace 检查 dirty），对话内提示「有未保存的编辑」

#### Scenario: 可见写先填入后刷新

- **WHEN** agent 执行 write_settings_field 写简介，简介面板正开着
- **THEN** 本 run 的可见填入与字段级保存先完成，Aui2Dock 再消费 effects；刷新按 dirty 守卫决定，不打断已完成填入

#### Scenario: 可见与不可见混写

- **WHEN** 同一 run 先后写当前页字段和别的页字段
- **THEN** 当前页可见填入完成、别的页走后台写；onDone 等本 run 可见写完成后统一刷新，不丢另一页的刷新

#### Scenario: 卷字段写刷新

- **WHEN** agent 写卷纲字段成功
- **THEN** run_end 携带 domain=volumes 的 effect，宿主刷新卷列表/当前卷详情

#### Scenario: 停止/断网
- **WHEN** 可见写未完成时 run 被停止或断网
- **THEN** 可见写队列结算并清空，UI 不锁定；本 run 的 effects 不再延迟触发

### Requirement: 结构动作工具收编

agent SHALL 提供六个结构管理写工具（confirm_chapter/unconfirm_chapter/archive_chapter/unarchive_chapter/add_volume/add_chapter），kind=write 走授权梯度，能力核走 caps/ 直调（与面板同源），写授权卡携带人话预览。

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
