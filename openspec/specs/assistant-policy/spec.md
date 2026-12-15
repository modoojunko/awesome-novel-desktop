# assistant-policy Specification

## Purpose
定义助手域唯一的策略判定与授权语义：工具/命令的 effect、feature、域、授权、硬地板与审批复核在同一入口判定；书级授权、运行快照与拒绝语义可测试、可审计。

## Requirements

### Requirement: 统一策略评估

工具与命令的执行 SHALL 在单一 PolicyEngine 中评估：调用上下文（user/novel/thread/run）、用户档位与权益、书级授权、目标域和参数；策略结果 SHALL 为 allow、deny、upgrade_required、approval_required 或 out_of_scope。评估 SHALL NOT 以工具 kind 为提前放行条件；声明了 feature 的读类工具 SHALL 同样检查档位。读类工具 `read_prose_checks` SHALL 经策略矩阵检查 `human-taste`；`kb_search_craft` 与 `kb_read` SHALL 经矩阵检查 `kb-official`；没有声明 feature 的读类工具按其声明走矩阵（不因 kind=read 进入“免费”旁路）。空/非法 thread、未知工具、表外工具或未被策略表覆盖的工具 SHALL fail-closed；启动时 SHALL 对“注册表 × 域 × 策略”做双向校验并 fail loud。

#### Scenario: 读工具带档位

- **WHEN** 免费用户请求只能由 `kb-official` 覆盖的读能力
- **THEN** 升级引导卡出现，工具不执行；不能因 kind=read 绕过

#### Scenario: read_prose_checks 按 human-taste 门禁

- **WHEN** 用户无 `human-taste` 权益而调用 `read_prose_checks`
- **THEN** PolicyEngine 返回 upgrade_required（读结果不返回、不执行 handler）；有权益时按矩阵放行

#### Scenario: kb_search_craft 与 kb_read 按 kb-official 门禁

- **WHEN** 用户无 `kb-official` 权益而调用 `kb_search_craft` 或 `kb_read` 读取官方基线/overlay
- **THEN** 两个工具都在产品策略层返回 upgrade_required，不泄漏官方内容；已复制进书内的书级副本按 knowledge 规则独立判断，不借实时官方门禁绕行

#### Scenario: 空 thread 不开放全量工具

- **WHEN** 请求缺少或破坏 thread 域
- **THEN** 策略拒绝或落到明确默认域（仅共享只读），不开放全部域工具

#### Scenario: 启动矩阵缺项

- **WHEN** 新注册的工具未声明策略元数据
- **THEN** 应用启动校验失败并指出该工具，不带着缺口上线

#### Scenario: 读类工具不得被声明成免档位

- **WHEN** 启动校验或矩阵测试枚举工具与 feature 声明
- **THEN** 任何带 feature 的读工具都必须出现在矩阵中并按档位评估；`read_prose_checks→human-taste`、`kb_search_craft/kb_read→kb-official` 有明确断言，旧“读类工具免档位/免付费”文字不得保留

### Requirement: 两层授权与硬地板

写类操作 SHALL 使用两层授权：`confirm_each`（每写必确认）与 `allow_book`（本书内自动执行，仅 MAX 可用）；请求档位值 SHALL 是书级状态并在同一用户/书内跨线程生效。授权档位的修改入口 SHALL 只在作者可用的设置/命令面，agent 工具注册表 SHALL NOT 包含修改档位的能力。硬地板操作 SHALL 由策略对象显式标记并始终要求人工确认，无自动路径；即使 `allow_book` 或已有批准 SHALL NOT 跳过新的硬地板确认。当前不可达的 destructive 操作保持不可达，未来引入必须登记 hard_floor 并提供真实处理器。存量 `allow_all` SHALL 映射为 `allow_book` 读取语义；旧会话 grants 迁移为书级时 SHALL 取最严格值（任一相关会话为 confirm_each 即落 confirm_each，仅全部允许才落 allow_book），冲突与来源写入迁移报告/审计，不得因单个旧会话扩大全书授权。

#### Scenario: 自动放行仅限本书

- **WHEN** MAX 作者选择 allow_book 后让助手修改本书卷纲字段
- **THEN** 自动执行并写回执/审计；不能自动修改其它书或硬地板对象

#### Scenario: agent 不能自授权

- **WHEN** 作者要求助手“给自己开自动放行”
- **THEN** 助手没有可调用的档位修改工具，档位不变并说明需要作者自行切换

#### Scenario: 硬地板始终确认

- **WHEN** 在 allow_book、已有批准或任何档位下请求硬地板操作
- **THEN** 仍弹出新的人工授权要求，不自动执行

#### Scenario: 存量 allow_all 读取

- **WHEN** 旧数据或旧客户端写入 allow_all
- **THEN** 读取语义等同 allow_book，并在界面/事件中留下兼容映射；不扩大授权范围

#### Scenario: 旧会话 grants 冲突迁移

- **WHEN** 同一本书的旧会话中有的为 confirm_each、有的为 allow_all
- **THEN** 迁移后书级档位为 confirm_each；报告列出冲突/来源；不把自动范围扩大到全书

### Requirement: 授权档位为书级并随运行快照

授权档位 SHALL 按 `(user_id, novel_id)` 持久化；新会话继承当前书级值；切换会话、刷新或重启不重置。run 启动时 SHALL 捕获策略快照；运行中变更档位 SHALL 只影响后续 run，当前 run 的每次 gate 按启动快照判定（即使中途收到切换事件）。档位变化 SHALL 留事件与审计。

#### Scenario: 切线程不重置

- **WHEN** 作者在卷纲线程切到 allow_book，再切到正文线程
- **THEN** 正文线程同样读取书级 allow_book；运行中的旧 run 仍使用其启动快照

#### Scenario: 运行中切档

- **WHEN** run 执行中作者把档位从 confirm_each 切到 allow_book
- **THEN** 当前 run 仍按 confirm_each 请求授权；下一次 run 才使用 allow_book

### Requirement: 授权卡预览与执行前复核

写类操作进入审批前 SHALL 按真实写链校验参数/字段/值并构造人话预览；注定不合法的请求 SHALL NOT 生成可批准卡，而向模型回喂可操作的拒绝语。每张审批卡 SHALL 绑定一个 run 内一个具体工具调用的一步，记录工具名、`args_hash`、预览与 `preview_hash`、目标实体及目标版本（`target_versions_json`）、工具策略元数据 hash（`tool_policy_hash`）、绑定 hash（`binding_hash`）、run 启动时的档位/feature/模型快照与 `expires_at`；它只授权这一步，不授权其它实体/字段/工具调用、不授权后续自动重发、不跨 run 生效，重复批准命令幂等且不二次写。批准后执行前 SHALL 复核上述参数 hash、目标实体当前版本与工具策略元数据；档位/feature/model 以 run 启动快照为准。任一绑定条件（参数 hash、目标实体版本、工具自身策略定义/风险/硬地板属性）发生变化时，旧卡 SHALL 转 `superseded`（保留旧预览只读，不得执行/再批准），系统追加一张绑定新预览的 `pending` 新卡并记录旧→新关联，旧卡不改写为新卡；即使新卡被拒绝或过期，旧卡也不恢复有效。到期/进程重启的未决卡为 `expired`，run 被停止为 `cancelled`，与 `superseded` 区分且文案/事件可区分。拒绝结果给模型的文本 SHALL 不含内部诊断/实体细节；完整理由只对作者可见并可审计。本版本 SHALL NOT 存在“撤销当前授权”命令、接口或事件；待批准卡只能拒绝或等其过期，已批准/已执行步骤只能由停止 run 终止；改低书级授权档位只影响后续 run，不撤销当前 run。

#### Scenario: 参数不合法不弹卡

- **WHEN** 模型请求写入一个 schema 校验不通过的字段/值
- **THEN** 不出授权卡；模型收到人话拒绝与正确字段说明，可修正后重试

#### Scenario: 批准后目标变了

- **WHEN** 授权卡批准前目标实体已被其它操作更新
- **THEN** 执行前复核失败，旧卡转 superseded、本次不写、追加新 pending 卡并关联旧卡；不会静默覆盖新版本

#### Scenario: 工具策略元数据变化需重新确认

- **WHEN** 待批准期间工具定义、风险或硬地板属性发生变化
- **THEN** 旧卡 superseded，旧批准不得执行；模型/作者看到新卡与新预览，旧卡只读保留

#### Scenario: 批准后执行前复核失败

- **WHEN** 卡已 approved 但在实际写入前发现目标实体版本/参数已变
- **THEN** 旧卡 superseded、不执行、追加新 pending 卡；旧批准不被重试执行

#### Scenario: superseded 与 expired/cancelled 区分

- **WHEN** 待批准卡因内容变化失效、进程重启过期或 run 被停止
- **THEN** 分别落 superseded/expired/cancelled 状态与事件，互不混用；只有 superseded 显示需重新确认，三者都不可执行

#### Scenario: 拒绝文本

- **WHEN** 作者拒绝授权
- **THEN** 模型收到“这一步没有执行”的非诊断语；完整原因留在作者可见的授权记录

#### Scenario: 运行中切档后的批准

- **WHEN** run 启动时为 confirm_each，执行中作者切到 allow_book
- **THEN** 当前 run 的审批复核仍按 confirm_each 快照；不把当前设置混入本次授权绑定

#### Scenario: 无独立撤销当前授权

- **WHEN** 客户端查找或提交“撤销当前授权”的命令/事件
- **THEN** 不提供服务端命令/事件（也不存在对应端点）；作者可用控制只有拒绝 pending 卡、停止 run（暂停队列）与调低后续 run 的档位

#### Scenario: 批准命令幂等

- **WHEN** 作者或两个窗口重复点击同一待批准卡的允许
- **THEN** 第二次返回同一结果，不产生第二次写入或第二张执行记录
