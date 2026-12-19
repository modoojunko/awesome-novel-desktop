# AI Agent Harness v2 — 四路评审记录与处理

> 日期：2026-12-15。范围：`docs/arc/06-agent-harness-v2-design.md` 与五个 OpenSpec change（`c-agent-runtime-sqlite`、`c-agent-client-sync`、`c-agent-context-compaction`、`c-agent-policy-approval`、`c-agent-kb-memory`）。评审只读，不改代码、不提交。
> 用户确认：2026-12-15，用户表示“按你推荐的进行”；并确认**保持现有升级逻辑**（仍由用户在本机旧版本数据入口触发一次迁移，不做无点击静默自动迁移）。下方推荐口径按已确认处理。
> 第二轮复评另见：`docs/arc/06-agent-harness-v2-review-2.md`（初评发现后已由角色修复，架构师复核 PASS）。

## 评审方式

由四个独立评审者分别按架构、产品、前端、后端视角检查总体方案与全部 proposal/design/spec/tasks；发现按 P0（阻塞）/P1（应修）/P2（可改进）归类。评审人还对照了当前代码（`client/backend`、`client/frontend`、迁移/备份/认证/知识库实现）和主规格 `openspec/specs/`。评审后已把可直接落规格的发现写回草案。

## 总体结论

- 方向成立：SQLite 唯一事实源、事件游标、持久 run/队列、服务端状态投影、seq 压缩、统一策略、知识/记忆闭环。
- 初稿不可直接实现的主要原因是 **数据模型缺表/重名**、**新旧 requirement 并存冲突**、**游标与暂存语义未闭环**、**备份格式与现有开放格式包冲突**、**产品边界未定**；这些均已在草案中处理或在下方列为决策。
- 修订后五个 change 均通过 `openspec validate`；没有生成或修改产品代码。

## 关键问题与处理

### 存储/迁移/运行（P0/P1）

| 发现 | 处理 |
|---|---|
| 新表复用旧 `assistant_sessions/assistant_messages`，通用 DB carry 会把旧语义搬入新表 | 新表统一 `agent_*`；旧表只做专用 importer 输入；外部 `db-generation` 测试要求旧表不被通用搬运 |
| 缺少 queue/idempotency/attempt/request/context-source/policy-snapshot 载体；queued 与活跃 run 唯一约束矛盾 | 新增 `agent_inbox`、`agent_commands`、`agent_attempts`、`agent_requests`、`agent_context_sources`、`agent_migration_pending`、`agent_maintenance_fences`；run 只在实际执行时创建；唯一索引仅覆盖 running/waiting_approval/cancelling |
| 会话事件游标用全局自增 id，过滤后必然跳号 | 事件加会话内稠密 `session_seq`；客户端游标 `(session_id, session_seq)`；快照与游标同一读事务；越界返回 `snapshot_required` |
| 暂态流“不持久化”与“中断保留已交付前缀”矛盾 | 暂态帧不推进游标；`agent_attempts` 持久化有界前缀检查点；取消/断线先 flush；硬重启只承诺最后检查点 |
| 重启只清理过期 lease 的 running，waiting_approval/cancelling 缺失终态 | 进程启动时所有上一实例 active run 立即收口为 interrupted；approval expired；队列转 held_after_restart |
| 审批“复核当前策略”与 run 策略快照冲突 | 复核参数 hash/实体版本/工具元数据；档位/feature/model 一律使用 run 快照；显式撤销是独立事件 |
| 写 effect 与业务写同事务、全实体撤销，但文件型 caps 与旧 undo 只有卷字段 | 明确 effect adapter/staged apply/outbox 方向与 undo 目标字段；未接 adapter 的写入不得自动覆盖；加入每实体矩阵任务 |
| 资源上限只有决策没有 requirement | 增加并发/队列/每 run token 成本预算与维护 fence requirement；默认值写入设计（初始建议：并发 2/用户、队列 10/线程、token 1,000,000/run，成本可选配置） |
| 维护操作、账号切换与删除可能和 worker 写并发产生幽灵写入 | 书/用户级维护 fence + generation；worker 写/effect/事件提交前复核；删书/迁移/恢复/账号删除走互斥 |
| 迁移待办无状态/无触发 | 持久化 pending manifest（fingerprint/原因）；迁移入口重开、书迁入、显式导入时重试；源文件校验通过前不删 |
| 备份要求用了原始 SQLite 快照，和现有开放格式包冲突 | 改为沿用开放格式包；升 `format_version: 10`；完整备份含用户会话/决策/画像/书级记忆；内部 run/queue/工具事件日志不导出；旧备份缺段按空并报告；单书交付默认不含私密助手会话；使用一致性读事务而非复制 WAL |
| 账号删除要求与“本地作品必须保留”冲突 | 普通 401/过期/配对失败不删助手数据也不删作品；只有明确 `deleted` 信号清理本地助手数据，作品保留；登出/换号取消 run、队列 held、不删历史。新增 `frontend-auth-heal` 规格 |
| 删书确认未告知助手数据 | 删书弹层加入助手对话/书级记忆/决策将删除且不可恢复的清单 |
| 迁移文案“随时装回旧版本”与无回滚冲突 | 迁移入口文案拆清：作品/模型配置可回旧版；助手对话/决策/记忆只在新版；迁移结果/失败出口以独立助手告知呈现，不改变既有候选清单契约 |

### 上下文/压缩（P1）

- 明确压缩只用 `covered_through_seq`，不再使用 outbound 下标/text anchor/首行 meta。
- 明确请求身份、`contextWindow`、工具清单/提示词/人格版本、provider usage 锚与容量快照的持久载体为 `agent_requests` / `agent_context_sources`。
- 明确跨轮工具历史沿用既有 user/assistant 文本投影，需要时由工具重读；同 run 内 native tool call/result 必须成对，并补齐与旧“原生工具历史完整性”关系的说明。
- 补齐压缩失败/中断、工具结果裁剪、溢出重试、容量显示与 `/compact` 拒绝条件的测试任务。

### 客户端同步/写入（P0/P1）

- 快照增加上下文容量、书级授权、待确认记忆提案、当前 attempt 前缀/offset；事件改用会话内 seq；补充 `snapshot_required`、同事务边界与多窗口场景。
- 接受收据建立 `requestId → inboxId → runId → assistantMessageId` 映射；客户端不得自造服务端消息 id；重复/乱序暂态帧和断流不污染游标。
- 队列项持久化提交快照（页面/焦点/prose/unsaved/tool_hint/模型/思考），支持 held_after_restart；停止暂停队列、常规完成自动下一条；`/new` 不能带旧队列进入新聊天。
- 独立停止控件与发送键分离；ChatAnywhere 保持唯一消息渲染组件但作为 store 的消费适配层（稳定服务端 id、增量 diff、只切会话全量重挂）。
- 书级 overview/订阅管理器让后台 run 在切页签、刷新、组件重挂后仍可见；历史会话入口支持只读回看、显式继续、确认清空。
- 写入冲突矩阵落地：页面 dirty 允许覆盖但应用服务端结果前快照本地 draft 并给非阻塞提示（只在页面挂载期间可恢复）；显式过期卡片采纳允许+提示+保留撤销；审批卡待批准阶段参数/版本变化必须重新确认；硬地板始终确认。明确这是既有 UX“覆盖必须 confirm”的特例，需登记 ADJUSTMENTS。
- effect 事件补齐 effectId/实体/字段/before/after/版本/undoable/回执；删除前端可见重放、字段级保存、采纳后二次重试。
- 旧契约退役补齐：`writing-assistant` 的“采纳与直接写的可见填入”、`assistant-visible-write` 剩余的表单同步/字段级保存/串行/生命周期 requirement、`assistant-chat-ui` 的旧 ChatAnywhere 事实源/旧卡回放/旧 `/new 清线程` requirement。

### 策略/授权（P1）

- 审批复核改为 run 快照，解决与运行中切换档位的冲突。
- 旧会话 grants 迁移为书级取**最严格值**，冲突/来源写入报告，不用单个旧会话扩大全书授权。
- 读类带 feature、空 thread、未知工具/表外工具 fail-closed；硬地板只列有真实 handler 的工具/命令，未来 destructive 必须登记。
- 工作流调整与 `assistant-tools` 元数据/启动矩阵补齐。

### 知识/记忆（P1）

- 书级副本同步改三方差异（来源快照/当前源/当前书副本）；记录来源版本与本地修改状态；本地修改不自动覆盖/删除，冲突逐条选择；源端删除先标记“不再提供”；官方层降级后已复制条目保留、不自动新增；同步入口展示更新数/预览。
- 记忆“记住”授权只认服务端可验证证据：用户 authored 消息的显式记忆指令（记录 message id/`memory_consent` 事件）或 UI 确认；模型工具参数中的“用户同意”无效；引文/转述/知识库/书稿/否定句一律确认。
- “暂停画像学习”保持画像作用域，拦画像的工具/后台/API 写入（作者手动编辑除外）；书级写作规矩不自动学习，逐条确认/停用/删除，不由该开关隐式控制。
- 清空采用软清除水位 `cleared_at`：保留审计、不再注入/总结、需重新确认才再记；旧 `book_agent_memory` 默认归 `note`，不自动进正文，作者逐条提升。
- 补书级记忆/写作规矩管理入口与记忆工具组规格；移除决策旧“分层写系统提示词/800 字层”要求，新增决策上下文源注入要求（按需召回保留）。
- 保留 `knowledge-baseline` 版本单调性保护。

## 本次评审中拍板的实现口径（用户已确认按推荐）

1. 资源初始默认：每用户并发 2、每线程队列 10、每 run token 预算 1,000,000；成本上限可选配置。触顶拒绝/排队/收口并暂停队列；步数/工具次数仍不设上限。
2. 显式停止当前 run 时暂停队列；普通完成才自动处理下一条；重启队列为 held，需逐条或批量继续。
3. 历史会话默认只读；点“继续此对话”才切为当前会话；`/new` 只归档，清空需确认。
4. 单书交付包默认不带私密助手会话/画像；完整备份才带助手用户数据。如产品要单书也带助手对话，需另开显式选项并按隐私/外发评审。
5. 清空用软清除水位；画像暂停只控制画像；规则不自动学习。
6. 旧迁移卡不改变既有“作品与模型配置”候选清单契约，以独立助手告知/结果区呈现助手迁移信息。

## 仍建议在实现前确认/保留的事项

- 资源默认值和单书交付范围已按推荐口径确认；后续若产品要求不同，只需改设计/相应 requirement，不影响数据模型。
- 旧 `docs/ux/design-language.html` 关于“AI 覆盖已有内容必须 confirm”的通用规则，用户已确认本方案采用非阻塞提示/撤销特例；实现前仍需在 design-language 或 ADJUSTMENTS 中登记。
- 现有 active change（含 tier 相关）可能也修改 `assistant-chat-ui`/`writing-assistant`；应用本批 change 前需重新对拍，避免同 requirement 双改冲突。
- 机械审核（P2）：主规格 Purpose 仍可能保留旧文（如 `assistant-decision-archive` 的文件 Purpose），归档时需同步更新；`assistant-session-files` 退役后文件可保留为历史。

## 验证记录

- 五个 `openspec validate <change>`：全部 `Change '<id>' is valid`。
- 评审过程未修改产品代码、未提交；`git status` 仅包含本任务新增的 worktree 文件。

评审原始发现已按上述处理回写；无需重新运行用户界面测试（本轮未实现）。
