## 1. 契约与原型

- [x] 1.1 定义并静态类型化事件 envelope（session id、session_seq、global id、run/type/payload），快照（历史分页/current_session、活跃 run/attempt 前缀、线程队列四态与 `queue_state`/`queue_reason`、审批含 `superseded`/新卡关联、产物、计划、上下文容量、书级授权、六态 `agent_interactions`、账号状态、session/scope 游标与 user/book/thread scope 版本）、requestId/接受收据、队列项、授权/交互/产物/历史状态；生成跨端 fixture（验证：前后端解析同一 fixture 的契约测试）
- [ ] 1.2 更新助手对话原型：队列编辑/移除、`queued/paused/held_after_restart/held_after_logout` 四态与暂停/逐条继续/全部继续、审批 `superseded` 旧卡只读+新卡追加、记忆确认/敏感画像提案六态（含修改后确认）、计划卡终态与“重新发起”只预填、历史会话分页/当前标记/只读、非阻塞覆盖提示的两个动作分离（“载入我的未保存草稿”/“撤销助手这次更新”）、账号已删除清理页与普通登录过期提示；登记覆盖规则 ADJUSTMENTS（验证：design:lint + 截图对照）
- [x] 1.3 列出旧前端契约退役/改写项（mirror refs、stop/thread 语义、可见重放、reconcile 卡补、旧 replay 映射、旧自动保存/字段级保存/串行、二次采纳重试、旧 `/new` 清线程文案、旧 prose_text SHALL NOT 落库、旧计划断点续跑、旧 `write_log` 撤销源、“撤销当前授权”残留）并建立迁移测试清单（验证：清单与代码 grep/测试覆盖一致）
- [x] 1.4 定义 scope 事件 fixture：`grants.changed`、`thread.current_session_changed`、`thread.queue_state_changed`/`thread.queue_changed`、`user.profile_paused_changed`/`user.profile_cleared`、`book.memory_changed`、`interaction.changed`、`fence.changed`、`account.state_changed`；含 seq 稠密、重复事件幂等与 `snapshot_required`（验证：reducer 夹具测试）
- [x] 1.5 迁移卡前端交叉任务（依赖 `c-agent-runtime-sqlite` 3.2b）：在既有“账户 › 本机旧版本数据”三块迁移卡旁实现独立“助手数据迁移”告知/结果/永久迁移记录区，按 runtime 的固定文案与真实计数渲染，重试仍在同一结果块内；不新增第四块/助手复选框/第二迁移入口，不受“本版不再提醒”与完成已阅抑制（验证：组件/契约测试、刷新/重启/重新登录重读、文案与抑制状态快照）

## 2. 后端同步 API 的客户端对齐

- [x] 2.1 对齐会话 snapshot（历史分页、活跃 run、线程队列/四态与摘要、审批、六态交互、产物/计划、上下文容量、grants、`current_session_id`、session/scope 游标）与 events(after) 增量读取；单事务快照；保留/`snapshot_required`（验证：分页/游标/并发写/截断测试）
- [x] 2.2 对齐 follow SSE：带 session_seq、scope_seq、心跳含 run 状态/游标；客户端断开只断订阅不产生终态；书级 overview 含各线程活跃 run/队列摘要/当前会话/scope 版本；多客户端订阅（验证：断线重连/双客户端/后台 run 可见/断线无终态测试）
- [ ] 2.3 对齐命令入口与 requestId/command id 幂等：`submit_input`、`cancel_run`、`approve`/`deny`、`adopt_artifact`、`undo_effect`、`queue_edit`/`queue_remove`、`continue_one`/`continue_all`、`/new`、`/compact`、`continue_session`、`clear_archived_session`、`interaction_edit`/`interaction_approve`/`interaction_deny`/`interaction_withdraw`、`account.logout`/`account.switch`；返回接受收据及 `requestId→inboxId→runId→messageId` 映射；冲突状态 409 与刷新语义（验证：重复命令不重复；旧卡/旧队列迟到操作刷新）
- [x] 2.4 对齐暂态 assistant/thinking/tool 帧（不入游标）、attempt 检查点与 durable settlement；仅用户停止/上游失败/服务端重启收口触发 cancelled/failed/interrupted，客户端断线不落终态；预算耗尽 budget_exhausted；重连 snapshot 含当前 attempt 状态（验证：断流/杀进程/提交失败/重试/客户端断线测试）
- [x] 2.5 实现书级 overview + 活动会话事件多路复用/订阅管理器数据；Aui2Dock 重挂后其它线程后台 run 仍可见；scope 事件按 user/book/thread 游标补齐（验证：刷新/重挂/后台 run/多窗口 scope 收敛测试）

## 3. 前端 store 与交互

- [x] 3.1 新增按会话归一化的 store + 单一 reducer，同时含 thread 队列/current、book grants、user 画像/账号状态与多 scope 游标；messages/run/queue/approval/artifact/plan/context/interactions 可由 snapshot 初始化；ChatAnywhere 作为消息渲染适配层（稳定 messageId、增量 diff、仅切会话重挂）（验证：reducer/snapshot==replay/长会话/重挂/线程级队列不复制测试）
- [x] 3.2 重写 Aui2Dock 的订阅/提交/停止：事件按 sessionId/runId 归属，不再读当前 thread ref；发送与停止分离、run 中发送仍入队；后台 run 显示；切页签不串线程；停止传 runId（验证：切页签/多窗口/后台停止/发送入队 e2e）
- [x] 3.3 实现线程队列 UI 与四态：列出、编辑、移除、`queued`（thread_busy/concurrency_wait）、`paused`（user_stop/run_failed/budget_exhausted）、`held_after_restart`、`held_after_logout` 的固定文案；“继续这一条”/“全部继续（{N} 条）”仅在无活跃 run 且存在暂停/held 项时可用；逐条只放队首不排空、批量自动排空；暂停/held 期间新提交继承；队列满保留输入不幽灵消息；重启/登出 held 刷新后仍在（验证：重连/重复提交/队列编辑/暂停继承/继续幂等/队列满/重启登出测试）
- [ ] 3.4 授权卡、产物卡服务端驱动：按事件更新状态（含 `superseded`、旧卡只读、点旧卡 409 刷新、新卡“由上一张授权卡更新而来”、expired/cancelled 文案区分）；回放按服务端真实状态；不渲染“撤销当前授权”入口；产物 adopted/stale 服务端计算（验证：卡面/状态矩阵 + 旧卡迟到点击 + 新卡关联 + e2e）
- [x] 3.5 记忆确认与敏感画像提案：统一 `agent_interactions` 六态投影、按钮命令、修改后确认、取消编辑、证据脚注/字号文案、失败重试、pending 刷新/重启保持、多窗口 `interaction.changed` 收敛、只读历史不可操作；与授权卡语义区分且不阻塞 run（验证：带 seeded 旧 pending 数据的六态矩阵/修改确认/refresh/多窗口/不阻塞 run e2e）
- [x] 3.6 实现 requestId 提交回显与错误收口：只创建一次 durable user message/队列项；接受/排队/暂停继承/失败/队列满/禁止状态有可区分文案；消息身份按接受收据映射服务端 id；reload 从 durable 重建（验证：重复点击/断网/刷新/队列满测试）
- [x] 3.7 历史会话与线程结构命令：按线程列出标题/时间/归档状态/当前标记并分页；默认只读，未决卡不可操作；`continue_session` 无活跃 run 且无任何待处理队列项守卫、陈旧指针提示刷新；`/new` 与 `/compact` 空闲守卫/固定拒绝与回执/回执不进历史；归档会话清空确认、范围、墓碑后迟到操作失效；`/new` 回执指向历史（验证：归档/继续/清空/分页/多窗口并发 `/new`/`/compact` e2e）
- [x] 3.8 scope 事件与多窗口收敛：授权档位、当前会话、队列状态/项、画像暂停/清空、书级记忆/交互、fence、账号状态按 user/book/thread 版本更新全部窗口；scope 游标落后重取 snapshot/overview；不得停在旧 current/旧队列（验证：多窗口/跨线程/切账号 scope 隔离测试）
- [x] 3.9 账号生命周期：主动登出/换号先调用后端 `account.logout`/`account.switch` 再清凭据；`deleted` + `cleanup_status` 清理页（跨启动保留、pending/failed/done 文案、重试、成功才显示已清理、作品保留）；普通 401/过期/配对失败只回登录页不清助手数据不转 held；清理 done 后清对应 store/缓存并回读，多窗口 `account.state_changed` 收敛（验证：401 与 deleted 数据差异/e2e/重启续清/多窗口）
- [x] 3.10 终态文案与半截内容：只按服务端终态显示 completed/cancelled/failed/interrupted/budget_exhausted；断线显示“连接断开，正在重新连接…”不显示已中断；未完成标记（未完成 · 已中断/已停止/失败/达到用量上限）与授权过期说明（验证：四终态/半截内容/回放一致/断线对照测试）
- [x] 3.11 计划卡重新发起：终态只读快照、在做项改未完成、“还有 {N} 件没做”、终态徽标；仅有未完成项的终止计划在可输入当前会话显示“重新发起”，点击只预填可编辑说明不分发送、发送才新建 run；只读历史不可用；无“从断点继续”入口（验证：预填/不发送/新 run/旧计划保留/只读历史测试）

## 4. 写入呈现与撤销

- [ ] 4.1 移除前端“可见重放写”、隐式二次保存、采纳后二次重试与旧 `write_log` 撤销源；直接写/卡片采纳统一从服务端 effect/结果呈现与刷新（验证：写后无二次网络请求；页面与服务端一致）
- [x] 4.2 覆盖提示拆成两个动作：刷新前快照所有被替换的 dirty 字段（仅内存/仅页面挂载期，不写服务端/队列/备份/持久存储），非阻塞提示；点“载入我的未保存草稿”只回表单且仍 dirty、不写服务端；“刷新/关闭后动作消失”与“撤销助手这次更新”回执入口仍在（验证：e2e 两动作分离/刷新丢弃/其它字段 dirty 场景）
- [ ] 4.3 冲突矩阵：显式卡片采纳目标版本变化允许+提示+保留撤销；自动直写按允许覆盖+提示+撤销（硬地板除外）；审批卡待批准参数/版本/工具策略变化转 `superseded`+追加新卡，不按普通覆盖；硬地板始终人工确认（验证：矩阵测试 + policy/runtime 交叉）
- [x] 4.4 服务端撤销 `undo_effect`：按 effect/undoable/实体版本恢复前值；当前值已变返回冲突不覆盖并提示“重新载入”；不可撤销不显示按钮；撤销前若表单有 dirty（含已载入草稿）先快照；回执在页面卸载后仍可撤销；撤销不是“撤销当前授权”（验证：每个可写实体撤销测试 + 冲突/回执/本地草稿保留测试）
- [x] 4.5 回执/事件/刷新：写后由 effect 事件驱动按域刷新，停止/断网/重连不留下悬空可见写入队列；不出现双回执；effect 事件含 effectId/before/after/version/undoable/回执身份；`superseded` 审批被拒时不产生 effect（验证：停止/断网/多写/effect 字段契约测试）

## 5. 测试与退役

- [x] 5.1 事件协议/存储 fixture 钉：live、replay、gap repair、乱序/重复/丢失、`snapshot_required` 都产出相同最终 store（验证：前后端测试同一 fixture）
- [ ] 5.2 回归 parity 矩阵：思考/工具泡泡与回放、计划卡、chip/tool_hint、`/new`/`/compact` 回执与守卫、授权档位/硬地板、切页签/刷新、队列四态/暂停/逐条与批量继续、后台 run、多窗口、历史会话分页、容量条、记忆确认六态、覆盖/撤销、账号清理、断线/终态；前端 vitest/tsc/e2e 与 `openspec validate`（验证：记录命令与输出）
- [ ] 5.3 删除旧停止/打断、旧流式事件契约、旧自动保存/字段级保存/串行、旧前端重放/采纳重试与镜像状态代码/测试，更新对应 capability delta；归档前 grep 旧词零残留（验证：grep 清单 + 相关测试全绿）
- [x] 5.4 与 `c-agent-runtime-sqlite`、`c-agent-context-compaction`、`c-agent-policy-approval`、`c-agent-kb-memory` 交叉评审：事件/队列/授权/交互/上下文/账号字段名无冲突，灰度/回退开关可用（验证：评审记录 + 功能开关演练）
- [x] 5.5 归档前清理受影响的旧 capability Purpose 占位与旧术语，完成实现侧 ADJUSTMENTS 登记与最终文档对拍（本轮不改主规格与 docs/arc；验证：归档检查清单）

## 6. 第二轮 P2 关闭（实现阶段必须完成，不得丢失）

- [ ] 6.1 e2e parity：历史只读拒绝输入；历史继续守卫/竞态；归档清空确认与迟到操作；审批 `superseded` 旧卡点击→新卡；记忆提案确认/拒绝/修改/撤下后 refresh 与多窗口；`continue_one` 只放队首/`continue_all` 排空/重复点击幂等；暂停/held 期间新提交继承；重启/登出 held；队列满保留输入；并发满排队自动开始（验证：记录 e2e 名称与结果）
- [ ] 6.2 协议注入/状态机：`snapshot_required`、scope 游标落后、重复/乱序事件、跨窗口 grants/current/queue/interaction/account 收敛；陈旧 command id/旧卡/旧会话迟到操作（验证：fixture 测试 + 多窗口 e2e）
- [ ] 6.3 长会话/分页/性能：历史分页稳定游标、长消息与多轮渲染增量、不每事件全量重拉、队列列表与当前会话切换延迟/内存预算；长会话 replay 与 live 等价（验证：性能指标/长会话基准记录）
- [ ] 6.4 IME/可访问性：中文输入法组合期间提交/编辑队列项不吞字、不提前发送；键盘可达队列/确认卡/历史/继续按钮；焦点保持；aria-live 播报终态与回执；prefers-reduced-motion；对比度/占位（验证：IME/键盘/ARIA 专项 e2e）
- [ ] 6.5 账号清理专项：普通 401/过期/配对失败 与 `deleted` 两条路径数据差异；cleanup_status pending/failed/done 重启续清与重试；清理成功后才清缓存并读回作品保留；多窗口 account.state_changed 收敛（验证：数据快照对照 + e2e）
- [ ] 6.6 覆盖/撤销专项：两个动作分离；刷新丢弃本地草稿但回执撤销仍可用；撤销遇后续编辑冲突；撤销前保留本地草稿；页面卸载后的回执撤销；只读历史/只读审批卡不可操作（验证：e2e + 截图）
