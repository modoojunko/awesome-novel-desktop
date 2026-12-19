# assistant-runtime Specification

## Purpose
为书内写作助手提供与连接无关的持久化运行层：用户输入成为可排队、可停止、可审计的 run；模型与工具在持久检查点之间推进；崩溃后闭合未完成 turn，不恢复半截执行、不自动重放未知写副作用。

## Requirements

### Requirement: Run 是持久化执行单元

一条用户输入 SHALL 先成为持久化 inbox 项，并在出队开始执行时形成一个 run（未执行就被移除的项不产生 run）；run SHALL 有持久化 id、所属线程、提交会话、状态与开始/结束记录。run 的执行 SHALL NOT 绑定在客户端连接或单个 HTTP 请求生命周期上；客户端订阅断开只结束订阅，服务端 run 继续执行并落事件。每个 `(user_id, novel_id, thread_key)` 线程同时 SHALL 最多有一个活跃 run（`running`、`waiting_approval`、`cancelling`），与线程当前是哪一个会话无关，由 `agent_runs` 在线程级活跃状态上的部分唯一索引与命令事务保证。线程的待处理队列与队列深度 SHALL 按线程计、不按会话分别计；每个 inbox 项保留提交时的 `session_id` 归属，但占用、排队、暂停、继续、清空与调度都以线程为边界。`/new` 或切换当前历史会话 SHALL NOT 重置或复制线程队列、SHALL NOT 制造第二个并行 run。不同线程的运行并行受每用户/每书并发上限约束（见资源上限 requirement）。

#### Scenario: 客户端断开不终止 run

- **WHEN** 作家发送消息后关闭页面或客户端订阅断开，服务端 run 仍在执行
- **THEN** run 继续推进并把事件/消息落库；客户端订阅断开本身不产生终态；作家重新连接后通过快照与事件游标补齐进度，不重复执行模型或工具

#### Scenario: 同线程新消息排队

- **WHEN** 同一线程已有 run 在执行，作家再次发送消息
- **THEN** 新消息进入该线程的持久化队列，不并发启动第二个 run；当前 run 结束后按提交顺序处理（队列处于暂停/held 时按队列规则不自动启动）

#### Scenario: 切换历史会话不产生第二个运行

- **WHEN** 同一线程有活跃 run 时，另一个窗口切到该线程的历史会话并提交
- **THEN** 提交进入同一线程队列并被线程活跃 run 挡住；数据库唯一约束与命令事务保证该线程最多一个活跃 run，不因当前会话变化复制队列或并行执行

#### Scenario: 不同书可按并发上限并行

- **WHEN** 同一用户在两本不同书各有一个线程提交消息，且每用户/每书并发名额允许
- **THEN** 两个线程的 run 可并行推进但互不串写；名额不足时按资源上限规则排队，不绕过每书或每用户上限

#### Scenario: 排队项保留提交快照

- **WHEN** 作家在排队项中提交页面/焦点/未保存标记/prose/tool_hint/模型/思考
- **THEN** 这些字段随线程 inbox 项持久化，出队时使用该快照，不因等待期间页面切换而丢失

#### Scenario: 活跃 run 唯一

- **WHEN** 两个客户端同时为同一线程的不同会话或同一会话发起 run
- **THEN** 数据库线程级约束与命令事务保证最多一个 run 活跃，另一个被拒绝或排队，不出现两套模型/工具并发写同一线程

### Requirement: Run 状态机与终态

run SHALL 在 `running`、`waiting_approval`、`cancelling`、`completed`、`cancelled`、`failed`、`interrupted`、`budget_exhausted` 之间经合法转换；`queued` 是 inbox 项状态而非 run 状态。每个 run SHALL 恰好产生一个终态事件并持久化终态原因：用户停止为 `cancelled`（原因 `user_stop`），模型或工具错误为 `failed`，进程重启收口为 `interrupted`（原因 `app_restart`），达到 token/成本预算为非成功终态 `budget_exhausted`，正常收口为 `completed`。失败、取消、进程中断、预算耗尽与正常收口 SHALL 走同一终态语义，已产出的内容/卡 SHALL 保留。终态之后 SHALL NOT 再接受该 run 的推进、审批或继续命令。进程启动时上一实例仍处于 `running/waiting_approval/cancelling` 的 run SHALL 立即收口为 `interrupted`，不等待 lease 过期。客户端订阅断开、关闭页面、SSE 错误 SHALL NOT 产生任何 run 终态，SHALL NOT 把 run 标为 `interrupted`；只有上游模型流/工具的错误才产生 `failed`，且 `interrupted` 只用于服务端确认的进程重启收口。

#### Scenario: 任意出口都有终态

- **WHEN** run 因模型连接失败、工具异常、作家停止或正常回复结束
- **THEN** 服务端写入对应终态事件、状态与原因，客户端能判定本轮结束，不依赖连接关闭推断

#### Scenario: 重启后所有活跃状态收口

- **WHEN** 应用重启时数据库里存在 running、waiting_approval、cancelling 的 run
- **THEN** 它们都被写为 interrupted 并发出终态事件；不会留下永久等待审批/取消态的幽灵 run

#### Scenario: 客户端断线不产生中断终态

- **WHEN** run 执行期间客户端网络断开或订阅被关闭
- **THEN** 数据库中的 run 仍为活跃状态并继续推进；恢复订阅后按游标补齐；SHALL NOT 出现 `interrupted`

#### Scenario: 预算耗尽是可区分的非成功终态

- **WHEN** 一个 run 在下一步调用前达到 token 或已启用的成本上限
- **THEN** 它不再发起后续模型/工具调用，以 `budget_exhausted` 落终态并保留已交付前缀，队列按 `budget_exhausted` 暂停；不标为 completed，也不标为用户停止

#### Scenario: 终态幂等

- **WHEN** 重试取消/完成命令或重复收到同一 run 的收口请求
- **THEN** 不产生第二个终态，不改变已落库的最终消息/产物

### Requirement: 队列持久状态与继续命令

线程队列项与线程队列摘要 SHALL 持久使用以下状态名与原因，刷新、重启、重开页面、多窗口均不丢失：

- `queued`：已接受、等待启动；等待原因可为线程先有活跃 run（`thread_busy`）或等待每用户/每书并发名额（`concurrency_wait`）。
- `paused`：暂停，原因 `user_stop`（用户停止当前 run）、`run_failed`（上一条 run 失败收口）、`budget_exhausted`（本轮 token/成本上限收口）。
- `held_after_restart`：应用进程重启后暂挂，原因 `app_restart`。
- `held_after_logout`：用户显式登出或切换账号后暂挂，原因 `logout` / `account_switch`。

`queued`、`paused`、`held_after_restart`、`held_after_logout` 是“待处理”状态，全部计入线程队列深度，不占活跃 run 名额；另有内部终态 `consumed`（已出队成为 run）与 `removed`（用户移除），不计入待处理。线程队列摘要 SHALL 持久保存 `queue_state` 与 `queue_reason`，与上述状态/原因同名。状态迁移 SHALL 为：用户停止 → 当前 run 收口为 `cancelled`，全部待处理项转 `paused/user_stop`；正常完成 → 仅当线程队列处于 `queued` 调度态才按顺序自动开始下一条，`paused`/`held_*` 不自动；run 失败 → 全部待处理项转 `paused/run_failed`；预算耗尽 → 转 `paused/budget_exhausted`；进程重启 → 上一实例所有活跃 run 收口 `interrupted`、未决授权 `expired`，全部待处理项（含原 `paused`）统一转 `held_after_restart/app_restart`；显式登出/换号 → 取消活动 run，全部待处理项转 `held_after_logout`（原因 `logout`/`account_switch`），旧账号数据保留且新账号不可见/不可执行；账号删除 → 清除全部待处理项；普通 401/会话过期/配对失败 SHALL NOT 改变队列或 run。暂停/held 期间的新提交在队列未满时被接受为该线程队列项并继承当前暂停/held 状态与原因，不自动开始；队列已满时 SHALL 按资源上限拒绝。

“继续这一条”与“全部继续”SHALL 是显式幂等命令，有活跃 run 时均拒绝且不改队列。“继续这一条”（`continue_one`）只在没有活跃 run 时释放最前面尚未开始的待处理项，启动一个新的 run；其它待处理项保持原 `paused`/`held_*` 状态与原因、不自动开始；若这是最后一条，线程队列的暂停/held 状态清除为 `queued`。“全部继续”（`continue_all`）把全部待处理项恢复为可调度 `queued` 并清除暂停/held 状态，按 position 顺序执行，之后每条正常完成自动开始下一条；中途停止、失败或预算耗尽按上列新原因重新暂停剩余项。逐条/批量都不得恢复旧 run、旧审批或旧检查点，每次继续都创建新 run；重复点击/同一 command id 重放不得重复开始同一项。队列项的编辑替换其提交快照且不改变项数/顺序；移除立即释放一个名额。等待并发名额的 `queued` 项在名额出现后自动开始；若线程处于暂停/held，即使有名额也不启动。调度器出队 SHALL 在同一事务内校验：该线程无活跃 run（线程级唯一约束）、该项是线程内最早的可调度 `queued` 项、每用户/每书并发名额可用、该 scope 无 active maintenance fence 且项/run 的 generation 等于当前 generation、书/会话归属仍有效；任一不满足 SHALL NOT 创建 run（并发名额不足保持 queued，其他失效/暂停按规则拒绝或清除）。队列状态变更 SHALL 写线程 scope 事件。

#### Scenario: 停止暂停队列且不自动下一条

- **WHEN** 作家停止当前 run，队列中还有后续消息
- **THEN** 当前 run 收口为 cancelled，全部待处理项转 paused/user_stop；作家显式继续前不会自动发送，不被静默丢弃

#### Scenario: 失败与预算各自暂停

- **WHEN** 当前 run 因模型/工具错误失败，或达到 token/成本上限
- **THEN** 剩余待处理项分别转 paused/run_failed 或 paused/budget_exhausted；不自动开始下一条

#### Scenario: 重启后不自动执行旧指令

- **WHEN** 应用重启时线程里仍有 queued 或 paused 消息
- **THEN** 全部转 held_after_restart/app_restart，run 不自动开始；界面显示已暂挂 N 条并给出逐条/批量继续或移除入口

#### Scenario: 登出/换号暂挂

- **WHEN** 用户显式登出或切换账号
- **THEN** 旧账号活动 run 被取消、待处理项转 held_after_logout；历史/记忆不删除；新账号看不到也不能执行旧队列，旧账号重新登录后可显式继续或移除

#### Scenario: 暂停期间新提交继承暂停

- **WHEN** 线程队列为 paused 或 held，未满时作者再提交一条
- **THEN** 新项进入同一线程并继承 paused/held 状态与原因，不自动开始；若队列已满则拒绝且不建队列项/消息/run

#### Scenario: 继续这一条只放一条

- **WHEN** 队列有 3 条 paused 项且当前无活跃 run，作者执行继续这一条
- **THEN** 只释放最前面一条启动新 run；其余两条仍为 paused 且成功后也不会自动开始；最后一条被释放后线程暂停状态清除

#### Scenario: 全部继续按顺序自动排空

- **WHEN** 队列有 3 条 paused/held 项且当前无活跃 run，作者执行全部继续
- **THEN** 三条转 queued 并按顺序自动执行；中途停止/失败/预算耗尽按对应原因重新暂停剩余项

#### Scenario: 并发满排队的自动启动

- **WHEN** 线程无活跃 run 且队列未满，但每用户/每书并发名额已满
- **THEN** 新提交被接受为 queued 并记录等待原因，不暂停；名额释放后自动开始；若线程已暂停/held 则仍不自动

#### Scenario: 继续命令幂等

- **WHEN** 同一继续命令被重复提交或两个窗口同时点击
- **THEN** 同一项只启动一次，另一个请求返回原结果或在活跃 run 存在时被拒绝

### Requirement: 队列提交快照与 prose_text 保留边界

inbox 项 SHALL 持久化提交快照（页面/焦点/未保存标记/tool_hint/模型/思考），其中 `prose_text` 仅允许作为待处理队列项的快照字段持久化，用于出队后此类工具读取当时屏上正文；SHALL NOT 把它拼进 system/user prompt，SHALL NOT 作为模型历史或回放文本，SHALL NOT 写入消息、摘要、压缩、知识库、日志或事件 payload。快照仅归属提交它的账号用户、仅该用户可读；其他账号无权读取/执行。队列项被消费出队时，队列副本 SHALL 在同一事务中清除，不在 run/消息/事件/上下文回放中持久化正文；若工具随后需要正文，只可用该已提交的瞬时快照，不得从别处补齐。队列项被编辑时替换原快照；被移除、所属归档会话被清空、删书、账号删除时立即清除；登出/切换只 held 保留但其他账号不可见；重启不恢复 run，也不保留已消费快照。完整备份 v10 与单书交付包 SHALL NOT 导出任何队列快照（`prose_text` 在内）；恢复不重建队列。本地未保存字段值（dirty 草稿）SHALL NOT 被服务端接收或持久化，也不得写进队列项或备份；队列只记录未保存标记，不记录未保存的字段值。

#### Scenario: 出队后清除 prose 快照

- **WHEN** 一个带 `prose_text` 的待处理队列项出队启动 run
- **THEN** inbox 行的提交快照（含 prose_text）在同一事务被清除；消息、事件、摘要、压缩与日志中无该正文；活跃 run 内存中可用的快照不落库

#### Scenario: 移除/清空/删号即清除

- **WHEN** 作者移除一条带快照的队列项、清空其归档会话、删书或触发账号删除
- **THEN** 对应队列项与其快照立即删除，不留可读取副本

#### Scenario: 快照不进备份

- **WHEN** 导出完整备份 v10 或单书交付包
- **THEN** 包内不含任何队列项或 `prose_text` 快照；恢复后不重建队列

#### Scenario: 跨账号不可读

- **WHEN** 另一账号请求带 `prose_text` 的队列快照
- **THEN** 返回不可见/无权限，不返回正文也不允许执行

#### Scenario: 本地未保存草稿不入库

- **WHEN** 页面有未保存的字段草稿并提交队列消息
- **THEN** 请求只携带未保存标记而非草稿字段值；服务端不存储本地 dirty 草稿，也不将其写入队列、备份或事件

### Requirement: 历史会话切换、/new、/compact 与归档清空

历史会话默认只读；打开历史查看 SHALL NOT 改变当前会话指针、SHALL NOT 需要线程空闲。只有显式“继续此对话”命令（`continue_session`）才把它设为当前会话：该命令只在同一线程没有活跃 run、且没有任何待处理队列项（四种待处理状态均算）时成功；否则 SHALL 以可读原因拒绝且不改任何状态。成功只更新 `agent_threads.current_session_id`，SHALL NOT 新建会话、恢复旧 run/旧审批、迁移或复制队列；从未进入当前会话的历史会话不能确认其待处理交互。重复/并发切换以服务端状态为准：已是当前会话时幂等返回，状态已变化时拒绝并提示刷新，不得悄悄改为当前。

`/new` 与 `/compact` SHALL 是显式命令，不写入对话消息、不进入队列等待执行；两者都只在当前线程没有活跃 run 且没有任何待处理队列项时执行，否则 SHALL 拒绝（含 `paused`/`held_after_restart`/`held_after_logout`），不得提供“确认后清空队列并跳过”的路径，也不得因队列已暂停就跳过检查。`/new` 成功时在同一线程新建空会话并设为当前，旧会话归档保留、不删除、队列不迁移；`/compact` 成功时只压缩当前会话，保留原始消息，不新建会话、不改变当前指针/归档，不修改其他会话，不把摘要或回执插入为对话消息，返回前后估算规模；无内容可压缩、失败或拒绝时上下文不变且不留残缺摘要。命令幂等重试不重复新建会话/压缩/写回执。

清空归档会话（`clear_archived_session`）只允许非当前且未清空的会话；当前会话不可清空（要清空先 `/new` 归档）。清空不要求线程空闲，不取消当前 run，不影响当前队列/其他会话。清空在逻辑上删除该会话范围内的：消息（用户/助手文本）、思考与过程记录、工具步记录、产物卡与计划卡、授权卡与审批回执、可撤销回执入口、待确认记忆交互/画像提案、压缩摘要与上下文来源回放、该会话运行/事件记录，以及归属该会话的待处理队列项（历史遗留也一律清除）。清空 SHALL NOT 删除书稿、设定、角色、大纲、知识库与书级知识副本、书级记忆/写作规矩、书级决策（含 `book_decisions`）、作家画像与画像事件、其他会话/当前会话或已写入作品的内容；清空不是撤销助手写入。`agent_sessions.cleared_at` 作为墓碑保留，从历史列表隐藏；迟到继续/授权/清空操作 SHALL 返回会话已清空/不存在，不得复活，重复清空幂等。

#### Scenario: 历史只读与继续守卫

- **WHEN** 线程有活跃 run 或任一待处理队列项时作者点“继续此对话”
- **THEN** 命令被拒绝并返回可读原因；当前会话指针不变，不新建会话、不恢复旧 run、不搬动队列

#### Scenario: 继续历史只改指针

- **WHEN** 线程无活跃 run 且队列为空，作者继续一段归档历史会话
- **THEN** 仅 `current_session_id` 更新为目标会话；原当前会话保留在历史；目标会话原有已结束/中断 run 与旧审批不恢复

#### Scenario: /new 仅在线程空闲成功

- **WHEN** 线程有活跃 run 或有任一待处理队列项（含 paused/held）时执行 `/new`
- **THEN** 命令被拒绝且不创建会话、不改当前指针、不归档、不清/不带旧队列；无活跃 run 且队列为空时成功新建空会话并更新当前指针，旧会话归档

#### Scenario: /compact 守卫与不进入历史

- **WHEN** 线程有活跃 run 或任一待处理队列项时执行 `/compact`
- **THEN** 拒绝且不写压缩记录；空闲时只压缩当前会话，返回前后规模，原始消息保留，不新建会话、不改当前指针，命令与回执不进入消息历史；失败不留残缺摘要

#### Scenario: 清空归档会话只删会话数据

- **WHEN** 作者清空一段归档会话
- **THEN** 该会话消息/过程/卡片/计划/审批回执/待确认交互/压缩/来源回放/运行事件与归属该会话的待处理项删除；书级记忆、书级决策、画像、知识、当前会话与其他历史会话不变；历史列表不再显示该会话

#### Scenario: 已清空会话不被迟到操作复活

- **WHEN** 旧窗口对已清空会话提交继续、授权或再次清空
- **THEN** 服务端返回会话已清空/不存在，不写入、不恢复、不改变当前会话；重复清空幂等

### Requirement: 持久检查点与副作用边界

系统 SHALL 在模型请求前、顶层工具可能产生外部副作用前、下一个 step 前完成 durability checkpoint；checkpoint 失败时模型与顶层工具 SHALL NOT 继续执行。模型输出 attempt SHALL 在有界间隔/工具步边界/结束 settlement 持久化前缀；用户停止、上游模型流失败、进程重启收口 SHALL 先 flush 已交付前缀。客户端订阅断开、页面关闭 SHALL NOT 触发终态、取消或结算，不得被当作中断写回会话。进程硬中断恢复到最后一次 durable 检查点，不承诺恢复未落盘尾段。写入类工具的 effect 日志 SHALL 与业务写入同事务或经可靠 outbox 提交；文件型写 SHALL 经 staged apply/幂等 adapter；无法保证幂等/可撤销的写入 SHALL NOT 自动覆盖。恢复时未记录结果的调用 SHALL 作为 unknown outcome 收口，SHALL NOT 自动重试。进程崩溃后 SHALL 关闭未完成 turn，不恢复半截 turn 的模型流。

#### Scenario: 工具意图先于副作用落库

- **WHEN** 一个写工具在调用前记录意图后进程崩溃
- **THEN** 恢复时该调用按 unknown outcome 呈现，模型看到明确的未知结果提示，不自动重放

#### Scenario: 检查点失败不调用模型

- **WHEN** 模型请求前的 checkpoint 写入失败
- **THEN** 模型请求不构造/不发送，run 以错误收口并保留已完成的步骤

#### Scenario: 崩溃后闭合 turn

- **WHEN** 进程在运行中硬中断后重新启动
- **THEN** 未完成 turn 被写入收口事件/合成结果；不会出现永久 streaming 的会话

#### Scenario: 取消或重启保留已交付前缀

- **WHEN** 模型流已经产出可见文本后作家停止、上游模型流失败或进程重启收口
- **THEN** 已交付前缀先落 attempt 检查点再按真实终态收口；刷新后看到未完成标记与对应终态，不把前缀伪装为完整回复

#### Scenario: 客户端断线不结算前缀

- **WHEN** 模型流输出过程中客户端订阅断开
- **THEN** 服务端 run 继续；attempt 不因断线被标记终态或 interruption；重连后按事件游标补齐

### Requirement: 审批绑定、失效状态与执行前复核

写操作授权请求 SHALL 在停留期间持久化：一张审批卡只绑定一个 run 内一个具体工具调用的一步，记录工具名、参数、`args_hash`、人话预览与 `preview_hash`、目标实体及各目标版本（`target_versions_json`）、工具策略元数据 hash（`tool_policy_hash`）、绑定 hash（`binding_hash`）、run 启动时的策略/模型/档位快照及 `expires_at`；它只授权这一步，不授权其他实体/字段/工具调用，不授权后续自动重发，也不跨 run 生效。每张审批 SHALL 记录 `user_id`/`novel_id`/`thread_key`/`session_id`/`message_id` 归属；运行期审批（`origin='runtime'`）SHALL 绑定非空 `run_id`，且归属与其 run 一致；`origin='legacy_import'` 的历史回执 `run_id` 可为空，但 SHALL 由 importer 补齐上述归属字段且只读、不参与 pending 状态机/执行，按归属清理与备份重绑。批准/拒绝命令 SHALL 幂等，重复点击不产生第二次写入。状态 SHALL 含 `pending`、`approved`、`denied`、`expired`、`cancelled`、`superseded`，每个状态变化事件化。

待批准期间若参数 hash、目标实体版本或工具自身策略定义（工具定义、风险、硬地板属性等）发生变化，旧卡 SHALL 从 `pending` 改为 `superseded`（旧批准不得执行），旧卡保留完整旧预览只读、不可再批准/拒绝，并在时间线追加一张绑定新预览的新 `pending` 审批卡，记录旧卡→新卡关联（`superseded_by_approval_id`/`supersedes_approval_id`）；旧卡不得改写成新预览，也不得被新卡原位替换。批准后、执行前复核失败也走同一语义：旧卡 `superseded`、本次不写、追加新卡。旧卡被 `superseded` 后即使新卡被拒绝或过期也不能恢复有效。时间到期或进程重启后的未决卡为 `expired`（已过期 · 这一步没有执行）；run 被停止则为 `cancelled`（已取消 · 这一步没有执行）；三者不得混用。`superseded` 是可见状态事件/回执。执行前 SHALL 复核上述绑定；档位/feature/model 使用 run 启动快照（运行中改档只影响后续 run），工具策略元数据变化必须重新确认。`hard_floor` 始终人工确认，不被 `allow_book` 或已有批准跳过。作者拒绝时给模型的文本 SHALL 是不含内部诊断/实体细节的“这一步没有执行”，完整理由只对作者可见并可审计。

本版本 SHALL NOT 提供独立的“撤销当前授权”命令、入口或事件：待批准卡只能拒绝，已批准/已开始的步骤只能通过停止 run 终止；改低书级授权档位只影响后续 run，不撤销当前 run。只有 `allow_book`/`confirm_each` 档位、`hard_floor` 与上述状态机构成控制路径。

#### Scenario: 批准后续跑

- **WHEN** 作家批准一张尚未过期的授权卡
- **THEN** 系统复核参数/目标版本/策略元数据后继续 run，授权结果与后续工具事件落库；重复批准返回原结果且不二次写入

#### Scenario: 重启后过期

- **WHEN** 进程重启时存在未决授权
- **THEN** 该授权标为 expired 并产生回执；工具不执行，旧卡不可批准；模型可重新发起新审批

#### Scenario: 参数或实体版本变化产生旧卡失效与新卡

- **WHEN** 授权卡生成后工具参数 hash、目标实体版本或工具策略元数据变化
- **THEN** 旧卡转 superseded 并保留旧预览只读，不执行；系统追加一张带新预览的 pending 新卡并关联旧卡；模型/客户端收到可见状态事件

#### Scenario: 已批准后执行前复核失败

- **WHEN** 批准后执行前发现目标实体版本已变化
- **THEN** 旧卡转 superseded、本次不写入，追加新 pending 卡；旧批准不得重试执行

#### Scenario: 停止与过期可区分

- **WHEN** 待批准期间用户停止 run 或进程重启
- **THEN** 分别标为 cancelled 与 expired，文案与事件区分，均不可执行且不会被标为“需重新确认”

#### Scenario: 运行中切档不改变本次授权基线

- **WHEN** run 启动时为 confirm_each，运行中作者切换为 allow_book，然后批准/重新请求
- **THEN** 当前 run 仍使用启动快照的授权基线；新档位只影响后续 run；运行中工具策略元数据变化走 superseded 重新确认

#### Scenario: 档位切换不撤销当前 run

- **WHEN** 作者在 run 执行中把书级授权档位调低
- **THEN** 当前已批准步骤不被隐式撤销，当前 run 按启动快照继续/由作者停止；不出现独立撤销授权命令或事件

#### Scenario: 硬地板不被已有批准跳过

- **WHEN** 在 allow_book 下为下一步请求硬地板操作
- **THEN** 仍产生新的待人工确认审批卡，不自动执行

#### Scenario: 审批归属完整且旧历史只读

- **WHEN** 创建一张运行期审批，并读取一张 `origin='legacy_import'` 的旧 gate 历史行
- **THEN** 运行期审批有非空 `run_id`，其 user/novel/thread/session/message 归属与 run 一致且可进入绑定/复核；旧历史行的 user/novel/thread/session/message 归属完整，`run_id` 可为空但状态只读、不具备批准/拒绝/执行能力，按 user/novel/session 归属清理与重绑

### Requirement: 所有控制命令幂等且串行

创建/提交 run（`submit_input`）、取消（`cancel_run`）、审批批准/拒绝、采纳产物、撤销 effect、队列编辑/移除/继续（`continue_one`/`continue_all`）、线程结构命令（`/new`、`/compact`、`continue_session`、`clear_archived_session`）、书级授权（`/auth`）、记忆交互命令与账号生命周期命令 SHALL 具备稳定命令 id/幂等语义，并通过 `agent_commands` 保存结果；同一 command id 重放返回原结果，不新增第二条 run/审批/产物/会话/压缩；同 id 不同参数 SHALL 拒绝。模型选择、授权档位、策略等运行快照 SHALL 在 run 启动时捕获，运行中变更只影响后续 run。线程结构命令 SHALL NOT 与活动 run 并发修改同一线程；状态变更与命令要求冲突时 SHALL 明确拒绝（可读原因）或按队列规则排队，不得静默改状态。服务端生成 run/message/artifact 身份并在接受收据返回 `requestId→inboxId→runId→messageId` 映射，客户端不得自造消息身份。

#### Scenario: 重复命令不重复副作用

- **WHEN** 客户端因重试两次提交同一创建/批准/采纳/继续命令
- **THEN** 第二次返回同一结果，不新增第二条运行/授权/产物/队列启动/会话

#### Scenario: 活动 run 或非空队列时 /new 被拒绝

- **WHEN** 线程有活动 run，或队列中存在任一待处理项（含 paused/held）时作家请求 `/new`
- **THEN** 命令被拒绝且返回可操作原因，不切换当前会话或写入新会话，不把旧队列带入新会话

#### Scenario: 运行中改授权不影响当前 run

- **WHEN** 作家在 run 执行中切换授权档位或模型
- **THEN** 当前 run 沿用启动时快照；新设置只对后续 run 生效，并留下变更事件

#### Scenario: 命令 id 冲突

- **WHEN** 同一 command id 被用来提交不同命令类型或参数
- **THEN** 服务端拒绝并返回可读冲突，不执行第二个请求

### Requirement: 资源上限默认值、计量与触顶行为

资源默认值 SHALL 作为产品配置缺省值写入并可从服务端配置/产品下发覆盖：每用户并发活跃 run **2**、每书并发活跃 run **1**、每线程待处理队列深度 **10**、每 run token 预算 **1,000,000**；成本上限为产品配置的可选字段、**默认关闭**（未设金额上限）。这些上限属于产品配置，不是作者设置；本版本 SHALL NOT 提供作者修改/调高这些上限的入口，界面不得出现可编辑的上限项；如展示当前上限，只读显示产品实际配置值。单书并发默认 1 只约束同一本书，不降低每用户 2 的跨书并行。成本上限启用后是每 run 的成本上限，与 token 预算同时配置时先到者触发。活跃 run 状态（`running`、`waiting_approval`、`cancelling`）占用用户/书并发名额；待处理队列深度包含全部尚未开始的项（含 `paused`/`held_*`），不含活跃 run。每 run 的 token/成本预算计入该 run 发起的全部模型调用（包括工具内部模型调用、压缩/摘要调用），按服务端可得用量记账；SHALL NOT 设步数或工具调用次数上限。

触顶行为 SHALL 各自唯一：线程待处理队列达到上限（默认 10）时，新提交 SHALL 被拒绝：不创建队列项、消息或 run，原有队列不变，返回可区分的队列满错误并携带当前 `queue_limit`，不得自动顶掉旧项、不得接受第 N+1 项后静默丢弃；作者移除/处理一条后可再提交。队列满判断 SHALL 先于“并发满则排队”的判断。线程无活跃 run、队列未满但每用户或每书并发名额已满时，新提交 SHALL 被接受为 `queued` 项、不拒绝不丢弃，记录等待原因并在名额释放后按等待先后自动开始；并发满不是 `paused`/`held_*`，不要求用户继续；若线程队列已暂停/held 则继承暂停状态、不因空位自动开始。run 达到 token 或启用后的成本上限时，SHALL 在下一步模型/工具调用前起停止继续调用，以 `budget_exhausted` 非成功终态收口并保留已交付内容，不自动重试同一 run；全部待处理项转 `paused` 原因 `budget_exhausted`，作者可显式“继续这一条/全部继续”另起有新预算的新 run。成本上限默认关闭时不发生成本触顶；开启时触顶文案使用当前配置金额上限而不是只写 token 上限；预算触顶不显示档位/账户升级措辞。服务端错误/事件 SHALL 携带限制值供前端渲染的固定文案：队列满“这个对话的待处理消息已满（上限 {queue_limit} 条）。请等前面的消息处理完，或先移除一条，再发送。”；每用户并发满“当前已有 {user_limit} 个助手任务在运行，这条已排队，有空位后自动开始。”；每书并发满“这本书已有助手在运行，这条已排队，有空位后自动开始。”；预算耗尽“这一轮已达到单次用量上限（{limit_tokens} tokens），已停止继续生成。已生成的内容保留。后面 {N} 条消息已暂停，点‘继续’会另起新一轮。”，成本触发时以“这一轮已达到单次费用上限（{limit_cost}）”替代前半句。

#### Scenario: 默认值与产品配置覆盖

- **WHEN** 未配置产品覆盖或作者查询上限
- **THEN** 生效默认值为每用户 2 活跃 run、每书 1 活跃 run、每线程待处理 10、每 run token 1,000,000，成本上限关闭；作者界面无修改入口，显示值为实际产品配置

#### Scenario: 队列已满拒绝且不丢草稿

- **WHEN** 线程已有 10 条待处理项（含 paused/held）且作者提交第 11 条
- **THEN** 提交被拒绝，不创建 inbox/消息/run，原队列不变，返回带 queue_limit 的可读原因；移除一条后可重试成功

#### Scenario: 并发满接受为排队

- **WHEN** 线程无活跃 run、队列未满，但每用户或每书并发名额已满
- **THEN** 提交被接受为 queued 项并给出等待原因；名额释放后自动开始；不显示 paused/held，不需用户继续

#### Scenario: 预算耗尽收口并暂停队列

- **WHEN** run 在下一步调用前达到 token 预算，或已启用的成本上限先触发
- **THEN** 不再发起后续模型/工具调用；run 以 budget_exhausted 收口并保留已交付前缀；待处理队列转 paused/budget_exhausted 不自动开始；继续后产生全新 run 与新预算

#### Scenario: 成本关闭不触发成本判断

- **WHEN** 成本上限未启用，run 超过任意金额假设值但未达 token 预算
- **THEN** 不因成本触发收口，token 预算仍生效

#### Scenario: 每用户并发上限不超卖

- **WHEN** 同一用户在两本书各有线程同时请求，且每用户名额为 2、每书名额为 1
- **THEN** 两线程至多各一个活跃 run、合计不超过 2；更多线程排队，waiting_approval/cancelling 也占名额

### Requirement: 维护 fence 与 generation

系统 SHALL 用持久化 fence 保护删书、旧数据迁移、备份恢复、账号删除、登出/换号等维护操作：`agent_maintenance_fences` 记录 scope（user 或 book）、kind、单调递增 generation、`active`/`released` 状态、开始/结束时间；同一 scope 同时 SHALL 至多有一个 active fence（事务内约束），新 fence 的 generation 严格大于该 scope 已释放/已存在的最大值。取得 fence 后 SHALL 在服务端阻止该 scope 的新 run/队列提交（可读拒绝，不建 inbox/run），并关闭/取消相关活跃 run（按操作语义）；维护期间 worker SHALL 在每次提交写、effect 或事件前复核“无阻塞 active fence 且 run 的 generation 等于该 scope 当前 generation”，不满足即不得写入，必须收口且不留下幽灵产物。每个 `agent_runs` 与 `agent_inbox` 行 SHALL 保存其接受/启动时捕获的 `maintenance_generation`。

维护操作释放 fence 时，对目标仍存在且证据完整的既有待处理项 SHALL 在同一事务中重新校验并把 `maintenance_generation` 重绑为当前 generation，队列状态/原因保持不变（`queued` 可在维护结束后自动调度，`paused`/`held_*` 仍需显式继续）；校验失败（目标书/会话已删除等）的项 SHALL 清除并写事件，不得留给旧 generation 永远卡住或复活。删书/账号删除按其清理规则直接清除对应队列。fence 获取、释放与 generation 变化 SHALL 写 scope 事件。

#### Scenario: 删书与运行并发

- **WHEN** 删书时仍有活动 run/排队输入
- **THEN** 书级 fence 先取得 generation 并取消/闭合相关 run，worker 无法在清理后写入该书；删除完成无孤儿

#### Scenario: 旧 worker 不能越过 fence

- **WHEN** 一个持有旧 maintenance_generation 的 worker 在维护 fence 活跃或 generation 前进后尝试写 effect/事件
- **THEN** 复核失败并拒绝写入，run 被收口，不产生半写或幽灵数据

#### Scenario: 维护期间新提交被拒绝

- **WHEN** 用户 scope 或 book scope 的维护 fence 处于 active 时提交助手输入
- **THEN** 服务端以维护原因拒绝，不创建队列项/消息/run；fence 释放等待待处理项重绑后可再调度

#### Scenario: 同时发起维护只有一个成功

- **WHEN** 两个删书/迁移/恢复/删除账号操作同时尝试取得同一 scope 的 fence
- **THEN** 事务约束保证只有一个 active fence，另一个得到可读冲突或等待，不并发出两个 generation

#### Scenario: 恢复后待处理项重绑

- **WHEN** 备份恢复取得 fence、完成且原待处理项目标仍有效
- **THEN** 释放时将项 generation 重绑为当前 generation，原队列状态不变；目标已删除的项清除并写事件

### Requirement: 账号登出、换号、删除与 deleted 信号

本地后端 SHALL 提供受控的登出、换号与账号删除入口/命令，而不是由前端仅清 localStorage 或从 401 推断。显式登出/换号（`account.logout` / `account.switch`，带幂等 command id）SHALL 先取得用户级 fence，取消该账号活动 run（`cancelled`，保留已产内容），把全部待处理队列项转 `held_after_logout`（原因 `logout`/`account_switch`），保留历史/记忆/决策/画像/作品，并在完成后释放 fence；返回被暂挂数量。其他账号 SHALL 看不到也不能执行旧账号的历史/队列；旧账号重新登录后按 held 规则显式继续或移除。

账号删除 SHALL 只由本地后端持久化的显式 `deleted` 状态触发（由启动检查、登录/会话检查等产生，不是前端从 HTTP 401/配对失败/本地 token 过期推断）。持久状态 SHALL 记录账号标识、`deleted` 标记、删除时间、清理状态（`pending`/`failed`/`done`）、尝试次数/错误与信号版本，客户端可查询并重放读取；进程重启后仍可回到该状态直到清理成功。`deleted` 清理 SHALL 先取用户级 fence，取消/闭合活动 run 并清空全部待处理队列（含所有暂停/held 与 `prose_text` 快照），再按 `assistant-storage` 的账号清理矩阵删除该账号助手数据并保留作品；清理成功前不得标记成功，失败可重试、重启后继续待清理；重试幂等，成功后重关/再试仍成功。清理后旧账号队列/历史不复活，重新进入也不显示。普通 401/会话过期/配对失败 SHALL 只清本地登录凭据并回登录页：不得创建 `deleted` 状态、不得清理或改写助手数据/队列/作品、不得取消 run、不得把队列转 held；重新登录原账号仍看到原状态。本地后端账号状态查询 SHALL 返回 `deleted` 与清理状态，即使普通登录已失效也能被客户端读取以走删除清理流程。

#### Scenario: 显式登出保留历史并暂挂队列

- **WHEN** 用户主动登出或切换账号
- **THEN** 活动 run 被取消（内容保留），全部待处理项转 held_after_logout 且不自动执行；历史/记忆/决策/画像不删除；新账号看不到旧数据；旧账号重登可显式继续或移除

#### Scenario: deleted 清理成功才成功

- **WHEN** 本地后端持久状态为 deleted 且执行清理
- **THEN** fence、取消 run、清空队列（含快照）后按账号范围清理助手数据并保留作品；全部成功后才将清理状态置 done；失败保持 failed 可重试，重启仍回到该状态

#### Scenario: 普通 401 不产生删除信号

- **WHEN** 客户端因会话过期、配对失败或普通 401 收到认证失效（无显式 deleted）
- **THEN** 只清登录凭据并回登录页；不创建 deleted 状态，不清助手数据/队列/作品，不取消 run、不改队列；重新登录原账号状态仍在

#### Scenario: 删除后旧队列不复活

- **WHEN** 账号删除清理完成后再启动或重新进入
- **THEN** 旧的暂停/held 队列、快照、历史、记忆与待确认交互均不出现，旧命令/迟到操作被拒绝

### Requirement: 写 effect 与版本保护撤销

每次通过助手产生的业务写 SHALL 在同一事务或可靠 outbox 中写入 `agent_write_effects`（实体类型/id、字段路径、`before_json`/`after_json`、`version_before`/`version_after`、`undoable`、回执 message id）；撤销 SHALL 是服务端版本保护命令：仅当该 effect `undoable` 且当前服务端值仍等于本次写入的 after 且实体版本未被后续修改时，才恢复 before 并写新回执/事件；否则拒绝覆盖并返回冲突可读结果。撤销命令幂等，重复撤销不重复写；已撤销的 effect 不得再次撤销。回执中的撤销入口不依赖页面仍挂载，可继续从回执访问；它 SHALL NOT 与“载入我的未保存草稿”混同，后者只在页面挂载期存在且不是服务端 effect 撤销。服务端 SHALL NOT 接收或持久化本地未保存字段草稿。

#### Scenario: 版本仍匹配时撤销成功

- **WHEN** 作者对一条可撤销写入点“撤销助手这次更新”，且字段当前值仍是该次写入值、没有后续修改
- **THEN** 服务端恢复写入前的值，写回执与事件，返回成功；重试幂等

#### Scenario: 后续修改导致撤销冲突

- **WHEN** 字段在助手写入后又被作者或后续写入修改，作者再点撤销
- **THEN** 服务端按版本冲突拒绝，不覆盖新值，返回可读提示

#### Scenario: 不可撤销写入不提供撤销

- **WHEN** effect 被标记为不可撤销（如硬地板写入）
- **THEN** 不提供可用的服务端撤销命令，写入仍按硬地板人工确认

### Requirement: 计划快照不驱动旧 run

计划卡/任务计划的内容 SHALL 只作为已发生历史的只读快照持久化（artifact 或消息 payload）；进程重启或 run 终态后恢复计划快照只是展示，未完成项可见但不自动续跑。服务端 SHALL NOT 提供从旧计划直接创建续跑 run 的命令、自动触达或检查点重放路径；任何新 run 只能由作者通过普通新消息提交产生，并拥有新的策略快照、审批与计划。旧计划中的完成/未完成状态不得作为跳过已完成项自动执行的检查点，旧审批/旧工具结果也不得因此重放。

#### Scenario: 重启只恢复快照

- **WHEN** 应用在带未完成计划项的多步执行中途重启
- **THEN** 重启后计划快照可读、未完成项显示为未完成；不自动执行、不恢复原 run；作者只能通过新消息重新发起形成新 run

#### Scenario: 无旧计划续跑命令

- **WHEN** 客户端尝试用旧 plan/artifact id 请求直接继续或恢复执行
- **THEN** 服务端没有该命令/路径并拒绝；只能创建全新 run，不能继承旧授权或工具结果
