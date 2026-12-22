## MODIFIED Requirements

### Requirement: 双包格式契约 v1

双包契约新增/明确以下字段归属（其余不变）：

- `chapters/{ref}.yaml` 的出场引用行 SHALL 携带 `state_change`（可空）；导入 SHALL 原样落库。
- `relations.yaml` 的关系记录 SHALL 携带 `origin_chapter`（章 ref 形式，可空）；导入 SHALL 按 ref→id 重绑为 `origin_chapter_id`，目标章不存在时 SHALL 留空并计入导入告警（不阻断）。
- `hooks/hooks.yaml` 的伏笔行 SHALL 携带 `planned_volume_no`（可空，计划收束卷号）；导入 SHALL 原样落库，键缺失按空处理（加键兼容，格式版本号不变）。
- `chapter_reconcile`（归档收尾提案/进度）SHALL 属**运行态待办，不随包**——包边界原则：丢了不心疼的内容不进包；登记归属即界外。
- 导出 SHALL 在包内 `manifest` 或相应段登记上述字段的存在（格式版本号不变，加键兼容）。
- 既有约束 SHALL 原样保留：包为数据库无关 yaml/md、章引用一律 ref 形态、versions/archives 冻结原文不重排；`token_log`、模型切换历史、埋点 events、助手内部 run/queue/工具事件日志不随包。自 `format_version: 10` 起，完整备份额外按「助手数据随完整备份」requirement 携带助手会话/卡片/计划/审批回执、书级决策、画像与书级记忆；这不等于把内部运行事件日志导出。活动 run、队列/提交快照（含 `prose_text`）、待确认记忆交互/未决审批也不随任何包。

#### Scenario: v3 包含伏笔段且不含旧 KV 键

- **WHEN** 对含伏笔的书执行导出
- **THEN** 包内存在 `hooks/hooks.yaml`（章引用为 ref 形态），不存在 `settings/hooks.yaml`

#### Scenario: 备份导出双包

- **WHEN** 已登录用户在设置发起备份并选择保存目录
- **THEN** 所选目录内生成资产包与配置包两个 zip，包含全部活跃书的 8 类资产对象与全部 api_configs（密钥明文，本机解密导出）
- **AND** 用量台账（token_log）、模型切换历史、埋点（events）、助手内部 run/queue/工具事件日志不出现在任何包内；完整备份 v10 的助手用户会话/决策/画像/书级记忆按助手段出现

#### Scenario: 冻结原文不重排

- **WHEN** 导出含版本快照与归档的书
- **THEN** versions/*.json 与 archives/*.md 的内容为库内原文字节级直写，不做任何格式转换

#### Scenario: format_version 演进规则

- **WHEN** 导入端遇到包内 format_version
- **THEN** 缺失（v0 旧包）按兼容模式全量回吃；v1–v4 按既有版本门槛（1=v1 契约、2=角色 v2、3=伏笔段、4=本 change 卷纲段换代；**≤3 包的卷纲段不承诺恢复**——旧键不承载、静默忽略，属本版豁免登记，见卷纲段契约）；v5–v9 按各自既有段契约读取；v10 读取助手数据段（缺失/空按旧备份缺段规则，不触碰现有助手数据）；大于当前支持版本 v10 拒绝并提示「请先升级应用」
- **AND** 未来演进：加键=兼容不升版；删键/改布局=升版，读窗策略按当次 change 另行裁定（本版按无用户口径豁免 N-1）

#### Scenario: 出场引用带状态变化跨机恢复

- **WHEN** 导出含「第 3 章出场沉舟 state_change=从犹豫到决意」的包并在新机导入
- **THEN** 该字段原样恢复，且「截至本章」视图可显示

#### Scenario: 关系来源章跨机重绑

- **WHEN** 导出关系记录 origin_chapter=vol-1-ch-5 并在新机导入
- **THEN** 来源章重绑为对应章 id；若该章缺失则来源留空并出现导入告警

#### Scenario: 计划收束卷跨机恢复

- **WHEN** 导出含「伏笔 #H-0007 planned_volume_no=3」的包并在新机导入
- **THEN** 该字段原样恢复；旧包（无此键）导入按空处理且不报错

#### Scenario: 收尾提案不随包

- **WHEN** 作者有 3 条待确认提案未处理即导出全书
- **THEN** 包内不含提案数据，新机导入后提案区为空（不视为数据丢失）

## ADDED Requirements

### Requirement: 助手数据随完整备份

完整备份（资产包 + 配置包）SHALL 升到 `format_version: 10`，并在 manifest 中记录稳定的 `backup_origin_id` 与“是否含助手记录”标志；助手段 SHALL 携带的切面为：资产包逐书 `agent_threads`（thread_key 与当前会话来源 id）、`agent_sessions`（不含已清空墓碑）、`agent_messages`、`agent_artifacts`（含已采纳状态与 `adopted_at`）、`agent_compactions` 的摘要历史、**终态** `agent_approvals`（审批回执，含归属与 legacy 标记）、**终态** `agent_interactions`（已决确认卡/回执），以及 `book_agent_memory`、`book_decisions`；配置包含账号级作家画像内容与画像配置（含暂停/清空状态）。导出字段至少含：threads(thread_key,current_session_source_id,model_override,thinking_override)、sessions(id,thread_key,created_at,archived_at)、messages(id,session_id,seq,role,kind,content,payload_json,status,created_at)、artifacts(id,session_id,message_id,kind,payload_json,target_key,target_version,status,adopted_at,created_at)、approvals(终态：id,user_id,novel_id,thread_key,session_id,message_id,run_id,origin,legacy_status,tool_name,args_hash,args_json,preview_json,preview_hash,human_only,status,decided_at)、interactions(终态：id,kind,payload_json,status,decided_at,decided_by)、compactions 摘要历史、book_agent_memory(id,content,kind,cleared_at,created_at,updated_at)、book_decisions(id,decision,reason,created_at)、writer_profiles(sections_json,paused,cleared_at,updated_at)；各 id 以稳定来源 id 导出。每类记录 SHALL 携带原始来源 id 与可映射的引用（session/message/artifact/thread 来源 id），审批行还必须携带 user/novel/thread/session/message 来源归属，供恢复重绑。导出/恢复 SHALL 使用单一一致性读事务读取已提交数据，不改用原始 SQLite 文件复制，也不导出半事务数据。备份 SHALL NOT 导出：活动 run、`agent_runs`、队列与提交快照（含 `prose_text`）、`agent_events`/`agent_scope_events`/`agent_attempts`/`agent_requests`/`agent_context_sources`/`agent_commands`/`agent_write_effects`/维护 fence/迁移待办/`agent_migration_records` 等内部运行与工具事件日志、未决审批、pending 记忆交互。旧版本备份缺少助手段（或 v10 但助手段为空）SHALL 允许恢复且不触动本机助手数据（见旧备份条款）。

#### Scenario: 完整备份带回助手历史

- **WHEN** 用户导出 format v10 完整备份并在新安装恢复
- **THEN** 助手会话/消息/卡片（含已采纳状态与时间）、终态审批回执/确认卡、书级决策、画像与书级记忆可读回，归属到恢复后的账号/书且引用完整；活动 run、队列、未决交互、内部事件日志不恢复

#### Scenario: 完整备份导出不包含活动/瞬态数据

- **WHEN** 导出时存在活动 run、queued/held 队列（含 `prose_text`）、pending 审批或 pending 记忆交互
- **THEN** 包内没有这些记录或其快照；只有已形成历史的会话/终态回执/决策/记忆/画像；不导出任何 `prose_text`

#### Scenario: 单书交付不泄露助手私有数据

- **WHEN** 作家从书卡菜单导出单书作品包
- **THEN** 包内包含作品与书级知识副本，但不包含助手会话/消息/卡片/计划/审批回执、书级决策、书级记忆与作家画像；没有把这些助手私有数据并入单书的选项；作品内容不因来源是助手而排除或回滚

#### Scenario: 活跃库一致性

- **WHEN** 导出时有活跃写入或 run
- **THEN** 使用一致性读事务读取已提交的助手会话/决策/记忆，不导出半事务数据，也不直接复制活跃 WAL 主文件

#### Scenario: 单书包含书级知识副本与作品

- **WHEN** 单书交付包的书内有书级知识副本（含官方复制副本、来源信息与本地修改）
- **THEN** 这些副本作为作品数据随包导出，来源状态与本地内容原样保留；导出不访问实时官方层、不受档位门禁影响

### Requirement: 完整备份恢复只补充不清理

恢复带助手数据的 v10 完整备份 SHALL 只补充缺失项，SHALL NOT 清空本机现有助手数据、SHALL NOT 删除本机已有而备份中不存在的助手会话/决策/记忆/画像，SHALL NOT 以备份整体替换现有助手数据；本机已有同身份项时默认跳过并保留本机内容。同身份 SHALL 以 `backup_origin_id + 类别 + 来源行 id` 建立幂等映射并保存于 `agent_backup_bindings`：同一目标书范围内的重复恢复、失败重试复用已绑定目标并跳过已完成项，不重复新增助手记录；不同备份产生的记录各自独立。恢复的归属 SHALL 重绑：`user_id` 取当前恢复账号，`novel_id` 取恢复后目标书的 id（若因同名新建《书名（备份）》则助手数据跟新书，不得挂到本机旧书），thread_key 保留；session/message/artifact/approval/interaction id 重映射，跨表引用随之重绑；被恢复记录引用的 run 不恢复（历史回执的 run 引用标记为历史不可执行）。审批行（含 `origin='legacy_import'` 的旧 gate 历史）SHALL 按上述规则重绑 `user_id`/`novel_id`，并按 session/message id 映射重绑 `session_id`/`message_id`；`origin`/`legacy_status` 保留，旧 gate 行 SHALL NOT 恢复为 pending 或可批准/执行，`run_id` SHALL NOT 恢复为可执行 run 引用（置空或仅作历史不可执行引用）；归属无法映射的审批项 SHALL 计入未完成/失败计数而不写孤儿，重试幂等。

线程指针映射 SHALL 为：目标 `(user_id, novel_id, thread_key)` 已存在时 SHALL NOT 覆盖其 `current_session_id`、`queue_state` 或队列，恢复的会话作为归档会话（不改变本机当前会话）；线程不存在时创建之，`current_session_id` 映射到备份中当前会话（该会话未恢复/被跳过时取最近恢复会话，否则空），`queue_state=queued`、不恢复任何队列。已清空墓碑不导出。终态审批回执/确认卡按原终态恢复为只读历史（不得恢复为 pending/可操作），未决审批与 pending 交互不导出、不恢复；恢复不得产生运行、排队、自动继续或旧计划续跑。

作家画像是唯一可显式覆盖的助手数据：本机已有画像时默认“保留本机画像，不覆盖”；只有作者在恢复预览中显式选择“用备份画像覆盖本机画像”并再次确认后，才替换当前作家画像（写回备份内容与其暂停/清空配置），覆盖确认只在预览发生、不在成功摘要补问；备份没有画像时本机画像不改动。恢复结果 SHALL 返回成功/跳过/失败的真实计数（按会话/消息/卡片/交互/决策/记忆/画像等）与 `assistant_present`、`local_assistant_present`、画像处理结果字段，支持“本机原本没有助手记录/本机已有助手记录”两种文案与“已跳过 N 条本机已有记录”等摘要；部分失败按项计数、保留已成功项、可重试且不重复。恢复是维护操作：遵循维护 fence 规则（必要时收口目标范围活动 run、暂挂相关队列），但不得因此改写/删除现有助手历史/决策/记忆/画像内容。

#### Scenario: 恢复到已有助手数据的设备只补充

- **WHEN** 本机已有会话、记忆、决策与画像，再恢复另一份 v10 完整备份
- **THEN** 备份中有而本机没有的助手项补充进来；本机已有同身份项被跳过、本机内容不被覆盖；本机已有而备份没有的助手数据仍保留；摘要计数准确，不出现“已清空/替换”

#### Scenario: 同名书新建时助手数据跟随恢复书

- **WHEN** 恢复一份书名与本机现有书同名的备份而新建《书名（备份）》书
- **THEN** 恢复的助手线程/会话/决策/记忆挂在恢复后新书 id 上，不挂到本机旧书；user_id 为当前恢复账号，跨表 id/引用重映射正确

#### Scenario: 重复恢复与失败重试幂等

- **WHEN** 同一备份对同一目标书重复恢复，或部分失败后重试
- **THEN** 已绑定完成的会话/消息/卡片/交互/决策/记忆不再新增或覆盖；仅补齐其余缺失项；重复恢复总计计数不增长

#### Scenario: thread 指针与活动 run 不恢复

- **WHEN** 恢复到已存在相同 thread_key 的书，且备份中含有当前会话指针与历史 run
- **THEN** 本机线程的 current_session_id/queue_state 不被覆盖；恢复的会话进入归档；活动 run、队列、pending 交互与待尝试授权不恢复、不自动执行

#### Scenario: 旧备份缺助手画像不改动现有画像

- **WHEN** 恢复 v10 备份但备份中没有作家画像，而本机已有画像
- **THEN** 本机画像原样保留，摘要说明此备份不含作家画像、本机画像未改动

#### Scenario: 画像默认跳过与显式覆盖

- **WHEN** 本机已有画像而备份也有画像
- **THEN** 默认保留本机画像、不覆盖；仅当作者在恢复预览显式选择“用备份画像覆盖本机画像”并二次确认后，才用备份画像替换本机画像；不删除其它助手数据，不在成功摘要里补问

#### Scenario: 恢复终态交互为只读历史

- **WHEN** 恢复 v10 中已 approved/denied/withdrawn 的记忆确认卡与终态审批回执
- **THEN** 历史回放显示原终态与内容，按钮不可操作；不会恢复为 pending 或可确认卡；pending 交互本来就不在包内

#### Scenario: v10 重绑旧 gate 历史审批归属

- **WHEN** 导出含 `origin='legacy_import'` 且 `run_id` 为空的旧 gate 终态审批的 v10 备份，并在另一账号/同名新建《书名（备份）》的书恢复
- **THEN** 恢复行的 `user_id` 为当前恢复账号、`novel_id` 为恢复后的目标书、`session_id`/`message_id` 按 id 映射重绑；`origin='legacy_import'` 与 `legacy_status` 保留，`run_id` 不恢复为可执行引用；该审批仍只读不可批准、可回放；无法映射归属的项计入未完成且不写孤儿，重复恢复不重复

### Requirement: 旧备份缺助手记录时不触碰本机助手数据

恢复不含助手记录（旧格式包或 v10 但助手段为空）的备份 SHALL 不写入、不覆盖、不清空、不置空、不把本机当前账号已有的助手历史、决策、记忆、画像与待确认内容改为空；SHALL NOT 将“按空恢复”实现为清空已有助手数据；SHALL NOT 在摘要宣称“助手记录已恢复”。恢复预览与摘要 SHALL 能区分本机原本无助手记录与本机已有助手记录两种结果，分别说明“此备份不含助手记录，本机助手数据仍为空”/“此备份不含助手记录；本机现有助手对话、决策、记忆与画像未改动”，且不得出现“已清空助手数据”。旧备份缺助手数据 SHALL NOT 阻塞书籍/模型配置恢复。备份恢复仍是维护操作，可按维护规则收口恢复目标范围的活动 run、暂挂相关队列，但这不是删除或改写现有助手历史/决策/记忆/画像内容。

#### Scenario: 已有助手数据设备恢复旧备份

- **WHEN** 本机已有助手会话/决策/记忆/画像，恢复一份不含助手段的旧备份（或 v10 空助手段）
- **THEN** 书籍/模型配置按旧格式恢复成功；恢复前后所有助手表内容与归属逐行不变，摘要明确说明本机现有助手数据未改动；不出现“按空恢复”“已清空助手数据”

#### Scenario: 全新设备恢复旧备份

- **WHEN** 全新设备恢复不含助手段的备份
- **THEN** 书籍/配置恢复成功；助手区自然为空；摘要说明此备份不含助手记录，不宣称恢复了助手对话

#### Scenario: 旧备份预览提示

- **WHEN** 恢复前预览一份不含助手记录的备份
- **THEN** 预览显示该备份不含助手记录（不会清空本机助手数据），无论本机当前是否已有助手数据

### Requirement: 单书交付助手私有数据边界

单书交付包 SHALL 排除全部助手私有数据：助手会话与消息、卡片/计划/审批回执、书级决策（含 `book_decisions`）、书级记忆（writing_rule/note/项目决策类记忆）与作家画像；单书交付包 SHALL 包含作品数据本身以及书级知识副本。助手已经写入书稿/设定/知识/角色/大纲的内容属于作品数据，随单书交付走，不因来源是助手而排除，也不回滚。单书交付不提供把助手私有数据并入的选项；完整备份 v10 是唯一携带助手私有数据的备份。书级知识副本（含官方复制副本、来源信息与本地修改）作为作品数据随包；导出不访问实时官方层、不受档位门禁影响。

#### Scenario: 单书包断言

- **WHEN** 导出并解包单书交付包
- **THEN** 包内无助手会话/消息/卡片/计划/审批回执、书级决策、书级记忆与作家画像；有书稿/设定/角色/大纲/知识库副本与作品；没有包含助手私有数据的选项

#### Scenario: 完整备份与单书边界对照

- **WHEN** 同一本书分别导出完整备份 v10 与单书交付包
- **THEN** 完整备份含助手会话/终态回执/决策/书级记忆/画像，不含队列/活动 run/内部事件；单书包不含任何助手私有数据；书级知识副本两边都随书
