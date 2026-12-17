## Context

现状的 `assistantSync` 已经有 snapshot + durable 事件游标、scope 版本、线程队列、审批/交互/产物状态和单一 reducer；这些事实契约继续保留。问题出在从“同步状态”到“ChatAnywhere 消息/卡片”的层次没有定义：`reducer` 里临时维护 `liveProcess`，`chatAdapter` 为 process、artifact、write effect、plan、approval 等各自计算挂在哪条 message 上，`Aui2Dock`/`NovelWorkspace` 各自触发刷新和页面填入。`tool.call`/`tool.step_*` 的 durable/transient 同类型事件也存在两套形状，导致运行中的过程卡、完成后过程卡、产物归位、effect 归位分别打补丁。

DSH 的做法可借鉴其结构而不照搬插件框架：durable 与实时事件混在同一个有序输入窗口，节点定义用同一 `match/start/update` 消费两者；`assistant/message` / `assistant/attempt` 原子 settlement 只替换对应 attempt 的暂态；ConversationAssembler 统一拥有节点身份、锚点、位置和视图；投影状态有 schema 与 `asOf` 边界；客户端边界严格校验。

## Goals / Non-Goals

**Goals:**

- 对话框只有一个输入流、一个时间线装配器、一组节点定义和一套渲染路径；实时与历史不可能各写一套。
- 所有可见卡/过程有稳定服务端身份与显式锚点；顺序由投影决定，不由渲染器或消息 payload 拼装决定。
- 运行中实时显示每个思考和工具步骤，终态/结算原地替换同一节点，不依赖 terminal 后刷新。
- 加一个新卡种/节点只改 schema、节点定义与 presenter，不修改刷新时机、`Aui2Dock`、各页面表单和消息拼装逻辑。
- 客户端边界（以及边界处契约测试）能发现漏字段、错锚点、重复节点，不再静默兜底。

**Non-Goals:**

- 不改 ChatAnywhere 组件本体、视觉令牌、文案语气和布局；不重做 S 端。
- 不重写 SQLite 事件存储或引入第二套数据库；`agent_events`/`agent_messages`/既有 snapshot API 保持权威事实来源。
- 不在本 change 迁移历史正文流式、上下文压缩/检索或重新设计队列/审批状态机。
- 不为了对齐 DSH 引入完整插件依赖注入框架；只借鉴事件入口、装配器、节点定义、投影边界和严格校验。

## Decisions

### 1. 双源单流的事件入口

定义对话框层唯一输入 `ConversationEventEntry`：

```ts
type ConversationEventEntry =
  | { channel: "durable"; event: SessionEventEnvelope }
  | { channel: "transient"; event: ConversationLiveFrame };
```

- durable 事件继续按 `session_seq` 进入 `assistant-client-sync` 游标；transient 帧只在该 session 当前 run/attempt 的临时窗口生效，**永不推进 durable 游标、永不出现在 snapshot / events 回放 / 历史**。
- 两者都有统一的内层 `type / id / seq / time / data`。durable 的 `seq` 是 `session_seq`；transient 的身份是 `(runId, attemptId, seq)`，由装配器沿锚点和 offset 归入节点，绝不直接和 `session_seq` 比大小。
- 入口先过运行时 schema 解码器，再配对/缓冲并投影（见决策 7）。旧 `transient` 帧由唯一兼容层归一为相同 live frame，不能在 reducer/chatAdapter 中各自猜测。
- `sync store` 保留快照/事件/scope/队列/审批等 canonical 事实与游标；它不再维护 `liveProcess`、卡片列表或消息归属推断。

### 2. ConversationAssembler 与稳定 TimelineNode

新增纯函数/记忆化投影 `ConversationAssembler`：输入 `(snapshot baseline, ordered durable entries, active transient entries)`，输出不可变 `ConversationTimeline`。逻辑上是纯函数；为性能保留的增量 Context 只是缓存，不是第二份业务事实。

```ts
interface TimelineAnchor {
  runId: string | null;
  messageId: string | null;
  stepId: string | null;
  toolCallId: string | null;
  sessionSeq: number | null;
  orderKey: string;
}

interface TimelineNode {
  id: string;                    // 服务端签发，跨 live/durable 稳定
  kind:
    | "user-message" | "assistant-text" | "process-thinking" | "process-tool"
    | "artifact" | "write-effect" | "plan" | "approval" | "interaction"
    | "command-receipt" | "session-divider" | "terminal-notice"
    | "system-notice" | "local-echo";
  anchor: TimelineAnchor;
  slot: { surface: "timeline"; turn: number; step: number | null }
       | { surface: "tail" | "system" }; // 仅显式例外
  state: "live" | "settled" | "waiting" | "failed" | "cancelled" | "interrupted";
  data: NodeKindData;            // 由节点定义/校验器约束
}
```

- 节点定义注册表按 `kind` 声明 `match(entry)`、`start/update`、输出 `data` 和排序所需的 `anchor/orderKey`。装配器拥有轮/步骤归属、排序、去重、活动态与 slot；ChatAnywhere 适配层不拥有这些知识。
- `nodeId` 由服务端决定：用户/助手消息用既有 message id；工具节点用服务端 `tool_call_id`/`stepId` 对应节点 id；思考/过程项在首次暂态帧就带稳定 id；服务端 settlement 的 `payload.process`、durable tool 事件与 live 帧必须写同一 id。客户端不从 offset/时间戳/内容猜身份。
- `orderKey` 使用服务端给出的 `(turn, step, itemIndex/firstSeenSeq)` 或等价单调键。客户端排序仅按该键和 nodeId 稳定 tie-break；`created_at`、run 开始时间只作为显示字段，排序不再用“时间最近”。
- 同一 `nodeId` 在整个 timeline 只能出现一次。过程总览、工具消息、artifact、effect 如果指向同一实体，必须在节点定义里明确归属/合并，不能以多张卡重复显示。

### 3. 原子结算、快照替换与重连

- `assistant.attempt_settled` / `assistant.message` 对该 attempt 执行原子结算：移除该 attempt 的全部 transient 节点（不误删其它 attempt/run），应用该 durable 事件产生的节点；同 id 的已存在 live 节点被 durable 节点**原地替换**，先按 `nodeId` 匹配，缺失再按服务端给出的锚点解析。结算后 `ConversationTimeline` 必须与“直接读取该切点的 snapshot”完全相同（逐节点、逐字段）。
- 工具步骤在跑动中先由 `tool.step_started` 建立节点、`tool.step_finished` 用完整状态更新；最终 `payload.process` 和 durable `tool_call/tool_result` 只结算已有节点。若服务端/客户端发现 id 对不上，按契约错误处理并走 snapshot rebaseline，不通过内容匹配补节点。
- `run.terminal` 只用服务端终态收口仍在等待/运行的节点（停止、失败、中断、预算耗尽等按既有状态语义）；不把断线/SSE error 当终态。
- snapshot 是 cold load 与 gap repair 的基线：成功载入时清空旧 transient 窗口和缓冲中已被覆盖的事件，保留比游标更新的未消费事件并立即重放；`snapshot_required`、序号缺口、scope 版本跳变只触发一次 rebaseline。重复/乱序/旧 attempt 帧幂等丢弃，绝不猜测补齐。

### 4. 过程卡与进度行共用一个过程投影

`payload.process` 与 live frames 共用规范化 `ProcessItem`：

```ts
interface ProcessItem {
  nodeId: string;              // 与服务端 final process 中同项一致
  kind: "thinking" | "tool";
  orderKey: string;
  attemptId?: string; stepId?: string; toolCallId?: string;
  // thinking: text（按 offset 增量合并）
  // tool: tool, label, args<=600字, note, ok, running, apiCalls[]
}
```

- 思考文本增量帧带稳定 `nodeId + offset + text`，按 offset 合并（重复 offset 幂等，乱序按偏移重组）；工具生命周期帧带该步骤的**完整当前状态**（running/tool/label/args/note/ok/apiCalls 等），不是半截 delta；最终 durable 过程项同 schema、同 nodeId。
- 实时过程卡、历史过程卡、过程进度行全部从同一批过程节点派生：进度行只数真实完成工具节点，当前动作取活动节点；工具卡参数/结果/API 来自节点 `data`，不另建计数器或解析 `payload.process` 的第二条路径。
- 删除 `liveProcess` 旁路缓存、`processCardsForMessage`/live candidate 两套渲染、旧暂态 thinking overlay 的独立卡投影。文本 streaming 仍单独处理，但不能生成另一份过程节点。

### 5. 卡片锚点统一，尾部例外显式

- 服务端对 artifact、write-effect、plan、approval、interaction 输出同形状 `TimelineAnchor`；产物采纳/写入效果/页面填入由同一条命令/事件携带 `runId + stepId/toolCallId + orderKey`，`write.effect` 的归属由服务端解析，不再让前端按 `adopt:` 前缀、回执 message id、artifact id 或运行时间兜底。
- 节点定义直接消费这些实体并挂到对应 turn/step 的 timeline；`chatAdapter` 不允许再将没有 message 的实体追加到对话末尾。删除 `messageForRunMoment`、`messageForToolCall`、`artifactById`、`standaloneEffects/Artifacts` 等按实体种类分叉的归属 helper。
- 只有未收到权威回执的本地 echo（用显式 `local:<requestId>` 独立 surface）、线程队列（thread 级，不属于对话历史）和显式系统通知可以进入 `tail/system`。它们同样经节点定义/校验，不能作为“找不到锚点”的默认兜底。
- 旧数据中 `message_id=null` 的 artifact、没有 `processItem.nodeId` 的 `payload.process`、旧 transient 形状统一由一个 `legacyConversationNormalizer` 生成确定性 legacy id/anchor；兼容逻辑只存在于该模块，显示适配层只消费规范化节点。

### 6. 同步与页面呈现各只有一条生命周期

- `AssistantSyncManager`/`useAssistantSyncRuntime` 是唯一订阅与重取协调器：初载、断线重连、`snapshot_required`、分页缺口、fresh-thread 建会话和命令回执由它处理。UI 组件不得为“让卡片出现/归位/更新”调用 `refreshThread()` 或 `refreshDomain()`。
- 命令/采纳/写入只产生命令回执、durable 事件与时间线节点/呈现操作；显示结果全部由事件驱动。terminal 后不请求 snapshot 来补过程卡；若某条路径仍需要刷新才能正确显示，视为实现 bug 并由无刷新回归测试捕获。
- 页面可见填入使用 timeline 的 outbound `PresentationOp`（携带 `nodeId`、`domain`、`target`、`patch`、阶段/顺序）；应用级 `PagePresentationRegistry` 由各页面/表单注册字段 bridge，`Aui2Dock` 不再把 `visibleRegistry` 逐层 prop 穿透到 6 个面板。页面消费者只接收已经由服务端权威 artifact/effect 生成的呈现操作，不产生第二份写入/刷新。
- 这一边界保持单向：sync/transport → timeline → presentation ops → 页面 bridge；页面不反向修改 timeline 业务事实。

### 7. 边界契约严格且可扩展

- durable envelope、live frame、snapshot 与 timeline node data 均有明确 TS 类型 + 运行时解码器；解析失败直接报错并触发一次 snapshot rebaseline，不 `asRecord` 后默认空值/空数组，不做字段裁剪。前后端共用同一 JSON fixture，服务端 `agent_sync_contract.py` 和前端 `protocol.ts` 的字段必须有契约测试对拍。
- 节点扩展配方固定：新增/修改节点只需在服务端事实/事件里给出稳定身份和锚点（同 schema），前端新增 `NodeDefinition` + data decoder + presenter 注册；不改 `syncReducer` 的其它实体、不改 `Aui2Dock` 的刷新/排序、不给各面板加 prop、不写新的 standalone 判断。扩展性测试用一个测试专用节点证明只加定义和 presenter 就能在 live 与 snapshot 两条路径渲染。
- 运行时异常（schema 失败、settlement id 不匹配、未知节点 kind）不得静默产生空卡；保留用户可见的通用错误/重试出口，同时触发恢复。恢复后若仍不一致则显式显示契约/同步失败而不是伪造状态。

### 8. 兼容与迁移顺序

1. 先加新 timeline 契约、assembler 和 legacy normalizer，并以现有 snapshot/events 构造 parity 测试（新旧投影对同一数据给出相同可见内容）；旧 `chatAdapter` 路径保留到测试绿。
2. 服务端补稳定 processItem nodeId、完整 live frame、artifact/write effect/plan/approval/interaction 锚点；先保证 snapshot/events 与 transient 双端字段契约。
3. 将 `Aui2Dock` 切到新 timeline 节点 presenter；删除 `liveProcess`、`chatAdapter` 归属 fallback 和 `Aui2Dock` 的 terminal/采纳刷新调用；`novel` 页面切换到 `PagePresentationRegistry`。
4. 跑 live/replay parity、无刷新、采纳动画与旧数据回归后，再删除不再使用的旧 helper 和过时 README 章节。legacy normalizer 至少保留一个数据兼容窗口，带删除条件和测试。

### 9. main 所有 AI 助手界面能力的归属层

本 change 不是只画过程卡；它把 `main` 已有界面能力分到四个互不越界的消费层，并保证每一层只改自己的入口：

1. **Conversation projection（本 change 拥有）**：正文增量/终态、思考、工具、计划、产物、授权、记忆交互、写入效果、命令回执、页签/历史分隔、断流/运行提示和本地 echo 都是 `TimelineNode`。现有模型协议流式解析、卡面组件、语气/状态语言不动；它们的输出（文本增量、节点 data、动作可用态）进节点定义。
2. **Composer / conversation host（不重写行为，只改接线）**：模型选择、深度思考、授权档位、停止/发送态、线程队列/暂停、斜杠命令、能力盘 chips、autoAsk、上下文容量与 `/compact` 入口、历史输入入口和 ChatAnywhere 错误边界仍属于 composer/host。它们只能读取 `syncStore`（grants、run、queue、context capacity、session 指针）与 timeline 的活动节点，把动作变成既有 command/submit/cancel 路径；不得抄一份 message/running 状态，不得在回调里刷新快照来补卡。main 旧独立停止/打断协议已有本分支替代 requirement，按替代契约实现。
3. **Page presentation / write effects（归呈现端口）**：`PresentationOp` 不只有字段 patch，也支持既有 `navigate`、可见填入/不可见回退、冲突/撤销入口通知等 domain 操作。操作绑定稳定 nodeId/写入效果 id，由应用级 registry 分发；可见写入、版本保护、草稿保护、IME、串行保存和权限守卫仍由既有 `assistant-visible-write`/`assistant-effects`/`assistant-nav`/`assistant-panel-consolidate` 语义拥有。此 change 只去掉逐面板 prop 穿透与由组件决定刷新/顺序的职责，不改变业务规则。
4. **Input context（不改）**：页面身份、`page_state`、`prose_text`、`read_page_fields`、书情 brief 仍是提交/后端上下文路径，不属于 timeline node；共享 decoder/同步协调器改动不得改变这些输入的字段与取值时机，回归测试必须覆盖。

非界面服务（决策档案、会话文件导出、上下文压缩/检索、正文生成编排）保持原契约。这样“覆盖 main 全部界面能力”= 四个层级各自保留并把所有可见内容接到统一节点/端口，不存在哪个 main 入口漏接或另起一套状态。

### 10. main 能力覆盖矩阵作为交付门

实现前先建一份逐项矩阵：行是 `main` 的 `assistant-chat-ui` requirement 以及上述相关 capability 中每个界面 requirement，列是“归属层、TimelineNode kind/PresentationOp/host、live/replay 测试、无刷新测试、截图/DOM 证据”。任一 main 界面能力无归属、无对应测试，或切换后仅在刷新/重进后可见，均阻断本 change 完成；若发现当前分支已有遗漏，登记为本 change 的缺陷而不是排除在覆盖外。

### 11. 设定页与写作页的 `AssistantPageBridge`

设定与写作不是另一套助手；它们当前都渲染 `NovelWorkspace` 中同一个 `Aui2Dock`，区别在 active page 的 scope 与页面专属能力。当前 `Aui2Dock` 同时接了 `page` / `scope` / `pageUnsaved` / `getPageProse` / `autoAsk` / `hostNotice` / `onOpenAction` / `onEffect` / `onEffects` / `streamSettingsField` / `streamStyleFields` / `streamChapterFields` / `streamVolumeFields`，`SettingsView` 又持有 `visibleRegistry`/`styleAi`，这正是改一个页面就要改 host 和多个表单的原因。

引入唯一页面桥 `AssistantPageBridge`，约定一个 active page/panel 挂载时注册、卸载时注销（用结构化 effect 拥有生命周期，不允许卸载后残留）：

```ts
interface AssistantPageBridge {
  page: { view: "advanced-settings" | "workbench"; scope: ChatPageScope };
  threadKey: string;                   // 既有口径：set:<panel> / ch:<tab> / 无章选中 vol
  readInputContext(): { pageUnsaved: string[]; proseText?: string };
  // proseText getter 只在章视图注册，发送时取；不进入提示词
  ask(message: string): void;           // 面板“让助手办”/autoAsk -> 同一 submit 链
  openAction(action: string): void;     // 既有权限/脏页守卫仍由页面拥有
  subscribeTargets(registry: PagePresentationRegistry): () => void;
}
```

- **设定页**：每个 `set:<panel>` 只注册自己的 bridge（`settingPanel` 是哪一面板，页面身份/未保存标记/字段目标就是哪一面板）。面板按钮“让助手办”、文风 AI chips、`styleAi` 都走 `ask()`，与手输同一个 submit/校验/域守卫；成功/撤销的字段呈现由 `PresentationOp` 在该 panel 的字段目标播放。切面板卸载旧 bridge，旧 panel 的晚到呈现 op 找不到 target 就按既有“不可见回退”处理，不能写到另一个面板。离开设定页的 dirty 守卫仍由页面 navigation 逻辑处理，agent navigate 和手点同一出口。
- **写作页/工作台**：`ch:<tab>`（默认 `og`，含 `prose` 等章内页签）与章节工作台共享既有线程语义；bridge 的 scope 带当前 `chapterRef`，跨章切页签仍用既有线程和章节定位。工作台无选中章时为 `vol` 线程、由卷纲工作台注册 bridge，不提供章正文 getter。只有章视图且 editor 存在时注册 `proseText` getter，发送时从当前编辑器取全文，非章视图不提供该键。生成失败等 `hostNotice` 以带 nodeId 的 ephemeral system notice 节点出现（不落库、不留第二份 message 镜像）；页面 action（`ai_write`、`zhuque`、`plot_draw`、`cast_review`、`simulate`、`fill_gaps`、`conflict_check`、hooks、renwei/seam/style_kb 等）仍经原页面 handler 与权限守卫，只由 bridge 转发 action 字符串。正文/卷纲/设定字段流式填入、导航 switch_tab/navigate、dirty 守卫与卸载后不抢焦点由 present op 目标与页面守卫决定。
- **host 规则**：`Aui2Dock` 只向 `AssistantPageBridge` 读取当前页面身份/scope/input context 和处理动作；不得持有 `SettingsView`/`ProsePane` 的 state setter 或复制“哪个面板有可见 registry”。页面也不得直接修改 timeline：ask/autoAsk 走既有 submit 命令，页面字段回执走服务端 artifact/effect 的 `PresentationOp`。每次提交/呈现按 `snapshot.submitScope` 归到当前 bridge 的 thread/page；页面切走时在途 run 仍归发起会话，不因另一个 bridge 活跃而写错线程。

新增页面/面板只需注册自己的 `AssistantPageBridge` 与 target-resolver，不再给 `Aui2Dock` 加回调 props，也不再把 `visibleRegistry` 从 `NovelWorkspace` 穿到 `SettingsView` 和字段表单。`main` 的设定页/写作页既有能力通过 bridge 继续存在，回归场景单独覆盖。

## Risks / Trade-offs

- [一次性替换投影层范围较大，可能引入实时流边界回归] → 先保留旧路径并跑逐切点 parity；以 feature 分支/阶段切分，前端完成后端字段仍未齐时由 decoder 显式报错而不是静默 fallback。
- [服务端现有 `payload.process` 是最终聚合，历史行没有 nodeId] → legacy normalizer 用确定性 id（仅旧数据）并保留测试；新写入数据必须带稳定 id；不为旧数据在渲染层写临时猜测。
- [工具/产品未来增加新卡种] → 节点定义/注册表强制 owner 给 schema、anchor、presenter；测试验证新节点只动定义处。
- [严格解码可能把已有兼容数据挡在门外] → 统一 normalizer 先把历史形状规范化；边界测试覆盖当前所有 snapshot fixture 与已存旧样本；新增 runtime error 有重试/重取出口。
- [页面呈现 op 与 ChatAnywhere 更新异步不一致] → op 绑定同一 nodeId 与顺序，ui host 按 timeline 事件批处理；采纳/写入后页面只消费 op，不再依赖 `refreshDomain` 完成显示。
- [纯投影大列表性能] → durable snapshot/增量事件与少量 active live 帧分层记忆化，按 session/node 引用复用；沿用现有 selector diff，不引入 React 重算循环。
- [只覆盖对话流，遗漏 main 的输入区/导航/写回/上下文能力] → 按设计 §9/§10 建 main 界面能力覆盖矩阵并逐项回归；全模型逐字流式、斜杠命令、chips、模型/思考/授权控件、崩溃兜底、导航/可见写入/撤销/冲突/IME、page_state/prose_text 都列为验收项，不允许以“不属于时间线”排除。
- [页面桥被当作新全局状态或卸载后仍派发] → bridge 只由当前挂载页面注册，生命周期随组件 effect；actions 仍走既有 command/submit 与页面守卫，呈现 op 解析不到 target 按既有无可见写入规则回退，不落到别的 panel/chapter，不触发 refresh。测试覆盖切面板/切章/卸载时的晚到帧和 op。

## Migration Plan

1. 定义协议类型/解码器与 `ConversationTimeline` 夹具，补齐现有 snapshot、events、transient 样本。
2. 实现 assembler + process 投影 + legacy normalizer；用双向测试覆盖“snapshot 直接折叠”与“snapshot + events + transient 到同一刻”。
3. 服务端给过程项/锚点补稳定 id，先发 snapshot 与 durable，再发 live frames（可先读兼容旧 payload）。
4. 前端切到 timeline presenter，删除旧 `liveProcess`/归属 helper/逐触发 refresh；切换页面呈现 bridge。
5. 回归通过后归档本 change；保留 legacy normalizer 和契约 fixture，记录移除旧契约条件。

## Open Questions

无阻塞性问题。节点 `orderKey` 的具体编码以现有 turn/step/itemIndex 字段为准，但必须是服务端签发、live/durable 一致；本 change 不在 proposal 阶段锁定协议字符串格式。
