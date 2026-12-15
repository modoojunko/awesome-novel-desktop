# AI Agent Harness v2 — 第二轮评审记录（2026-12-15）

> 范围：`docs/arc/06-agent-harness-v2-design.md` 与五个 OpenSpec change（`c-agent-runtime-sqlite`、`c-agent-client-sync`、`c-agent-context-compaction`、`c-agent-policy-approval`、`c-agent-kb-memory`）。
> 方式：架构、产品、前端、后端四路独立只读复评；逐条复核第一轮结论并检查修订引入的新冲突。五个 change 复评时均 `openspec validate` 通过。
> 初评结论：第二轮仍有未闭合阻塞项，不建议以当前版本进入实现。
> 关闭状态（2026-12-15）：产品经理/后端/前端已按 `06-agent-harness-v2-round2-triage.md` 修复；架构师复核 **Gate PASS**，五个 change `validate --strict` 通过。以下保留初评发现历史；最新关闭证据见各 change 规格与 triage。

## 复评期间已修

已删去与用户“保持现在的升级逻辑”直接冲突的描述：

- 不再写“书迁入完成/重新打开入口/显式导入旧对话”会自动或手动补迁；
- 待迁 manifest 只保留，补迁只在用户从既有“本机旧版本数据”入口**再次点击迁移**时发生；
- 不新增第二条助手专用迁移入口。
- 涉及：总体设计 §8、`c-agent-runtime-sqlite/design.md`、`assistant-storage` 迁移 requirement、`db-generation` 迁移场景。

## 未闭合的阻塞项（第二轮）

### 1. 旧读类工具“免费/免档位”requirement 与 PolicyEngine 冲突（架构 P0）

- 现有 `assistant-tools`「正文检测问题行按需查询」称 `read_prose_checks` 为免付费档位；`writing-assistant`「档位门控与免费体验」称读类工具/只读检索对免费可用。
- 新策略要求声明 feature 的读工具也检查档位（`read_prose_checks→human-taste`、`kb_search_craft/kb_read→kb-official`）。
- policy change 未 MODIFY/REMOVE 上述两条旧 requirement，合入后两条 SHALL 直接互斥。
- 需要补 MODIFIED requirement 与矩阵/升级卡测试。

### 2. `db-generation` 完整性判定会因退役的旧助手表和 FTS shadow 表失效（后端 P0）

- 新库不再有旧 `assistant_sessions/assistant_messages` 表时，现引擎会把旧库这些表记为 `table_retired` / `tables_skipped`，并因存在 skipped 判定迁移不完整，阻止旧库清理。
- 旧助手表应同时从 target metadata、列交集 plan 与 `tables_skipped` 中排除，由只读旧库的专用 importer 读取；需要显式排除机制，不能仅靠“新表用新名”。
- FTS5 虚表及 `_data/_idx/_content/_docsize/_config` 等 shadow 表/触发器也是源库有、target metadata 无的派生结构，会在下一版本升级时污染完整性和 carry；应在 db-generation 中登记为 derived/excluded，并在迁入后重建索引。

### 3. 记忆确认/敏感提案缺少持久化模型与交互契约（前端 P0 / 后端 P1）

- 快照要求“待确认记忆提案”、客户端要求“服务端 interaction 记录”，但新表清单没有 `agent_profile_proposals`/interaction 表，只在一句设计里提到表名。
- `writing_rule` 确认卡没有状态机（pending/approved/denied/expired/superseded/withdrawn）、存储、run 是否等待、重载/重启恢复、去重与按钮命令/事件；`memory_consent` 证据也只停留在 requirement 里。
- 需要统一 interaction/记忆提案表（含 user/book、kind、payload、source/consent、状态、决定时间）、确认/拒绝命令、事件、snapshot/历史回放/删除/备份范围。

### 4. 队列 `prose` 快照与旧 `prose_text`“不落库”契约冲突（前端 P0 / 架构 P1）

- 新 inbox/队列项要求持久化页面/焦点/未保存标记/prose；现行 `assistant-chat-ui`「页面态可携带屏上正文文本」明确 `prose_text` SHALL NOT 落库。
- 需要修订旧 requirement（仍不拼进提示词，但允许作为队列项提交快照落库），并定义保留范围、队列消费/移除/清空/账号删除即清理、完整备份不导出队列快照。
- 或改为出队时向仍挂载页面取上下文；两条路径不能并存。

### 5. 旧备份缺助手段与当前助手数据的恢复语义未定（产品 P0）

- 要求写“旧备份缺助手段按空恢复”，但未说明在已有助手历史的设备上是否清空现有数据；场景的“恢复后为空”只在全新设备成立。
- 完整备份 v10 把账号级画像放入配置包，但画像恢复与现有账号画像的合并/跳过/覆盖规则未定义；单书交付是否排除书级决策/业务记忆，也未完全澄清。
- 当前推荐：旧备份缺段**不触碰现有助手数据**（新装设备自然为空），提示“此备份不含助手记录，现有助手对话与记忆保持不变”；画像默认跳过已有项、覆盖需显式确认；单书交付排除全部助手私有数据（会话/画像/决策/书级记忆），完整备份才含。

## 需要一并处理的第二轮 P1（非穷尽）

- **连接中断术语**：客户端 SSE 断开不得产生 interrupted；“连接中断 flush/interrupted”只指模型上游流或明确停止/进程重启。
- **线程 vs session 边界**：历史会话“继续此对话”切 current 后，同线程可用多个 session；run 唯一约束和队列现按 session，可能绕开“同线程排队”与线程队列深度。需明确 thread 级 run/queue 约束与切换守卫。
- **停止/重启/登出 held**：需要持久队列暂停态（至少 queued/paused/held_after_restart/held_after_logout）、resume/continue 命令及新提交在暂停期的行为；重启后的逐条/批量继续与“完成自动下一条”关系要定义。
- **审批版本绑定**：审批行没有目标实体 `version_before`/预览绑定字段，执行前无法可靠复核；需 `target_versions/binding`，并新增 `superseded/需重新确认` 状态与事件，定义旧卡与新卡的关系。
- **维护 fence**：run 没保存启动时的 maintenance generation，维护完成后旧 worker 无法判旧；需 run 捕获 generation、dequeue/submit 校验、fence 活动约束。
- **完整清理矩阵**：删书/账号删除没列全新增表（inbox/commands/requests/attempts/context_sources/maintenance_fence/migration_pending/grants 等）；需按 user/book/thread/session scope 枚举并清理，避免 held 队列或旧 thread 指针在删除后复活。
- **书/线程/用户级事件**：session_seq 游标承载不了 grants、current_session、线程队列态、画像暂停等跨线程状态；snapshot 不是推送通道，多窗口会留旧值；需 scope 事件流或等价版本通道。
- **备份 v10 映射**：恢复时没有 assistant 的 user_id/novel_id/session/message/artifact/thread 指针映射规则；需要按当前恢复账号/新书 id 重绑定，重复恢复幂等，活动 run/事件不恢复；单书包含/排除边界需逐项列清。
- **账号登出/删除触发**：当前后端没有 logout 路由，前端 logout 只清 localStorage；删除信号 `deleted` 也可能在业务 401 路径丢失。需要本地后端受控的登出/换号/删除入口：先 fence、取消 run、held queue，账号删除时在后端 SQLite 清理助手数据并保留作品；信号需持久化到客户端可消费。
- **上下文来源可重建**：`agent_context_sources` 只有 source/revision/hash，页面/进度/未保存标记/时间锚这类瞬时注入无法还原；需 content_ref 或受限的渲染文本快照（可加密）。
- **FTS5 派生表**：需在 `knowledge-retrieval`/db-generation 明确排除并重建，不能仅写“索引可重建”。
- **旧卡片迁移**：旧 gate 卡、已采纳产物、plan/trace 未定义映射到 `agent_approvals/agent_artifacts`；会导致历史回放状态丢失或默认失效。
- **旧页面操作 requirement**：`writing-assistant`「agent 页面操作——跨视图导航与字段级写」仍写旧 `write_log` 与未保存守卫，应与新 effect/undo 与覆盖策略改写/退役。
- **计划卡断点续跑**：现规格承诺重启后从断点继续，与新“不恢复半截 run”冲突；应改成手动重新发起新 run 的语义。
- **旧代码仍引用旧表/旧保存路径**：这些需要实现阶段补映射与回归任务，不能只靠规格声明。

## 仍需产品拍板的口径

1. 旧备份缺助手段是否保持现有助手数据（推荐：保持；新设备为空），画像恢复默认跳过还是覆盖，单书交付是否排除书级决策/书级记忆。
2. “继续此对话”、`/new`、清空归档会话在活动 run/队列存在时的守卫与清空范围（内容/条目/队列）。
3. 停止/重启/登出的 held 原因、逐条继续与批量继续的自动排空规则。
4. 审批卡过期重确认的新状态与文案；覆盖提示中“恢复本地草稿”和“撤销服务端更新”的文案/入口分离。
5. 记忆确认卡状态、run 是否等待、主管理入口、清空分组范围（是否含 decision）。
6. 官方层降级后已复制副本是否明确作为书级内容继续可用（推荐：可用，仅显示来源不可见），以及书级同步入口唯一位置/“另存”落点。
7. 资源上限的配置归属（产品配置还是作者设置）、触顶唯一行为、预算耗尽收口文案；2/10/1,000,000 是否写入 requirement，单书并发默认值。
8. 队列快照是否允许保存 `prose_text`（推荐：允许，仅限队列项生命周期，备份/删除清理）及本地草稿保留范围。
9. 迁移卡助手告知/失败重试文案（保留角色库等三块既有卡面，助手告知不得因“本版不再提醒”而消失）。

## 建议下一轮

先修不涉及产品口径的 P0/P1（旧读类规则、db-generation 排除/完整性、清理矩阵、审批/队列/fence 数据模型、账号后端触发、FTS/备份映射、上下文来源），再对上述产品项做一次决策，随后重新评审。当前未进入实现。
