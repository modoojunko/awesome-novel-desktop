# assistantSync（c-agent-client-sync 1.1 / 3.1 / 3.2 / 3.3 / 3.8 / 3.10）

纯类型 + 纯 reducer + 纯 ChatAnywhere 适配函数 + React 使用入口。
3.2 新增 `assistantSyncTransport`（/api/assistant/v2 fetch/SSE）、
`assistantSyncManager`（书级多路复用 + 线程 follow + 命令）、
`useAssistantSyncRuntime`（外部 lifecycle 的 runtime hook）与模块级 runtime registry。
`Aui2Dock` 现只走 v2 同步：submit_input 发送（run 中入队）、按 runId 的
cancel_run、store/adapter 消息渲染。旧 v1 对话运行时及其灰度回退开关已随后端退役一起删除。

## 文件

- `protocol.ts`：同步协议静态契约（snake_case，对齐后端 JSON）。
  - `SessionEventEnvelope` / `ScopeEventEnvelope` / `TransientFrame`
  - `SessionEventsPage` / `ScopeEventsPage` / `BookScopeDataset`
  - `ThreadSnapshotResponse` / `ThreadSnapshot`、`BookOverviewResponse` / `BookOverview`
  - queue 四态、approval 六态、interaction 六态、account/cleanup、grants、plan、
    context_capacity、maintenance fence、`CommandReceipt` / `RequestMapping`
- `reducer.ts`：`syncReducer`、state 形状、selectors、`mergeSyncCursors`、
  可选的无框架 `createAssistantSyncStore`（getState/dispatch/subscribe）。
- `reducer.test.ts` / `protocol.test.ts`：vitest 契约测试。
- `conversationTimeline.ts`：assistant-conversation-timeline 的统一过程节点/纯投影。
  `ProcessItem` 的稳定 `nodeId/orderKey` 由服务端签发，live 与 durable
  `payload.process` 共用 `buildProcessCards`/`normalizeProcessItems`；旧数据缺锚点
  只在这里由 legacy normalizer 生成确定性 id。`chatAdapter` 不再维护第二套
  live/durable 过程卡形状或 `live-process` 旁路类型。
- `chatAdapter.ts`：3.1 ChatAnywhere 消息渲染适配层（纯函数，无 React）：
  `buildChatSessionView` / `createChatSessionViewSelector`（按会话 memo）、
  `diffChatSessionViews` / `diffChatMessages` / `applyChatMessageDiff`、
  `approvalStatusLabel` / `interactionStatusLabel` / `incompleteLabelForStatus`。
- `useAssistantSync.ts`：3.1 React 入口：`useAssistantSyncStore`（创建/订阅 store +
  具名 action）、`useAssistantSyncSession`（按 session 订阅稳定 view）、
  `useChatMessageBridge`（把 diff 写进 ChatAnywhere ref）。
- `chatAdapter.test.ts` / `useAssistantSync.test.tsx`：adapter / hook 契约测试。
- `assistantSyncTransport.ts`：`/api/assistant/v2` 的 snapshot/overview/events/
  scopes/dataset/follow SSE/commands POST；增量 SSE parser；`AssistantSyncHttpError`。
- `assistantSyncManager.ts`：`AssistantSyncManager`（subscribeBook / subscribeThread /
  refreshBook / submitInput / cancelRun / postCommand / dispose）、指数退避、
  `snapshot_required` 重取、runtime registry（`get/reset/peekAssistantSyncRuntime`）。
- `assistantSyncTransport.test.ts` / `assistantSyncManager.test.ts` /
  `useAssistantSyncRuntime.test.tsx`：3.2 测试。
- `__fixtures__/assistant_sync_contract.json`：与 `test_agent_sync_api.py` /
  `agent_sync_contract.py` 字段名一致的 fixture（thread_snapshot、session_events、
  scope_events、book_overview）。后端后续可直接读同一文件做跨端契约测试。

## 使用

```ts
import {
  createEmptySyncState,
  syncReducer,
  selectSession,
  selectThread,
} from "@/lib/assistantSync";

let state = createEmptySyncState();
const t = syncReducer(state, { type: "thread_snapshot", response: snapshotRes });
// 或者交给无框架容器（后续 hook/订阅管理器持有它作为唯一 source）：
// const store = createAssistantSyncStore();
// const transition = store.dispatch({ type: "thread_snapshot", response: snapshotRes });
state = t.state;
if (t.required) {
  // target=snapshot → 重新 GET snapshot；target=overview → 重新 GET overview
}

state = syncReducer(state, { type: "session_event", event }).state;
state = syncReducer(state, { type: "scope_event", event }).state;
state = syncReducer(state, { type: "transient", frame }).state;
state = syncReducer(state, { type: "session_events_page", page }).state;
state = syncReducer(state, { type: "scope_events_page", page }).state;
state = syncReducer(state, { type: "book_overview", response: overviewRes }).state;
state = syncReducer(state, { type: "book_scope_dataset", dataset }).state;
state = syncReducer(state, { type: "heartbeat", frame }).state;
state = syncReducer(state, { type: "snapshot_required", frame }).state;
state = syncReducer(state, { type: "command_receipt", receipt }).state;
```

## 归一化形状

```ts
type AssistantSyncState = {
  users: Record<userId, UserSyncState>;        // profile paused/cleared、account state、user scope 游标
  books: Record<novelId, BookSyncState>;       // grants、memory 变更标记、fence、book scope 游标
  threads: Record<scopeId, ThreadSyncState>;   // `${novelId}:${threadKey}`；唯一一份队列 + current_session_id
  sessions: Record<sessionId, SessionSyncState>; // messages/run/attempt/artifacts/plan/context/session 游标
  approvals: Record<approvalId, AgentApproval>; // session snapshot 与 overview 共用（按 id 归一化）
  interactions: Record<interactionId, AgentInteraction>;
  required: RequiredSyncAction | null;
  transient: Record<sessionId, Record<`${runId}:${attemptId}`, TransientAttemptOverlay>>;
  receipts: Record<requestId | commandId, CommandReceipt>;
};
```

- 线程队列不按 session 复制；`thread.currentSessionId` 是唯一当前指针。
- 审批/交互按 id 归一化；`selectSessionApprovals` / `selectSessionInteractions`
  按 `session_id` 过滤。`current_session_changed` 会使旧会话的 pending 卡
  `actionable=false`，切回当前会话后恢复。
- 计划从 `artifacts` 中 `kind === "plan_snapshot"` 的最新一条投影到
  `session.plan`；`assistant.plan` 事件和 `run.terminal` 的 active→pending
  收口语义与后端一致。若后端未来直接在 snapshot 顶层给 `plan`，类型也已留
  可选槽位并优先采用。

## 游标/缺口/暂态语义

- durable session 事件：`seq <= cursor` 忽略；`seq == cursor + 1` 应用并排空
  已缓冲的连续后续事件；`seq > cursor + 1` 先进入 `pendingEvents`（不应用、
  不推进游标）。scope 事件同样按 `scopeCursor` 处理（`pendingScopeEvents`）。
- 以下情况置 `state.required`（并返回在 `SyncTransition.required`）：
  - 后端 `snapshot_required` / 页 `snapshot_required=true`
  - `page.next_after_seq` 追不上本地 cursor、`page.after_seq` 越过本地 cursor
  - `page.latest_seq < cursor`（游标超出服务端保留）
  - 页结束（`has_more=false`）后仍留有跳号缓冲
  - heartbeat 水位证明缓冲缺口是真实缺失
  - scope 版本落后/跳段（thread → 重取 snapshot；user/book → 重取 overview）
- `required` 非空期间不应用后续事件/暂态/分页，直到成功载入 snapshot（清全部）
  或 overview（清 overview 类要求）/ `{type:"clear_required"}`。
- snapshot/overview 是事务边界：成功载入后 cursor 取服务端版本；更旧的
  snapshot/overview 不会回退已有游标/状态（cursor merge 语义），快照之后仍
  留在缓冲里、序号更新的乱序事件会立即继续排空。
- 暂态 thinking/tool 帧按服务端 `payload.nodeId/orderKey` 累积到 `session.liveProcess`（与 durable process 同 shape）；终态前的 live 过程卡与 `assistant.message.payload.process` 共用同一 `nodeId`，settlement 后 UI 原地换 durability，不靠 terminal 后 `refreshThread()`。
- 暂态帧只写 `transient` 槽位（按 attempt + offset 分段），`session.cursor` 与
  `messages` 不动；重复 offset 幂等、乱序 offset 由 selector 按偏移重组：
  `selectTransientText(state, sessionId, runId, attemptId)` 返回带 overlay
  的文本（无 overlay 时为 `""`）；`selectAttemptText(state, sessionId)` 始终
  返回 durable attempt 前缀 + overlay 的展示文本。`assistant.attempt_settled` / `assistant.message` /
  `run.terminal` 后清对应 overlay；durable message 来自
  `assistant.text` 累积 + settlement/message 事件。
- legacy `assistant.thinking` / `assistant.text_delta` 类型即使以 durable
  session_event 形式出现也被忽略（不推进游标、不进历史）。

## ChatAnywhere 适配 / React 入口（3.1，可选接入）

```ts
// 外部持有 store（后续 3.2 订阅管理器可注入同一个 store）
const store = createAssistantSyncStore(
  createSyncStateFromThreadSnapshot(snapshotResponse),
);

function Chat() {
  const { state, actions } = useAssistantSyncStore(store);
  const { view, remountKey } = useAssistantSyncSession(store, sessionId, {
    projectId,
    localEchoes, // 可选：提交到接受收据之间的本地 echo
  });
  useChatMessageBridge(apiRef, view);

  // actions.applyThreadSnapshot(response) / applyBookOverview() /
  // applySessionEvent(event) / applyScopeEvent(event) /
  // applySessionEventsPage(page) / applyScopeEventsPage(page) /
  // applyBookScopeDataset(dataset) / applyTransientFrame(frame) /
  // applyHeartbeatFrame(frame) / applySnapshotRequiredFrame(frame) /
  // applyCommandReceipt(receipt) / clearRequired()
  // 全部只是 store.dispatch 的同步包装，不发 fetch。
  return <ChatAnywhere key={remountKey} ref={apiRef} ... />;
}
```

映射规则：

- durable message id 原样为 ChatAnywhere id；`attempt.message_id`（settlement 已给出）
  同样使用服务端 id；还没拿到服务端 id 的尝试用 `transient:<session>:<run>:<attempt>`
  临时 id；本地 echo 用 `local:<requestId>`。attempt 的 durable 前缀 + 暂态 overlay
  与 durable message 按 id/attempt_id 合并，durable 到达后同一 id 原地替换，
  不重复正文。
- 没有绑定 message 的 approval / interaction / artifact / plan 投影为独立卡消息，
  临时 id 用 `adapter:approval:<id>` / `adapter:interaction:<id>` /
  `adapter:artifact:<id>` / `adapter:plan:<artifactId|planId|runId>`；有 binding
  message 的卡挂在对应 message 的 cards 上（顺序：过程 → 授权 → 交互 → 产物 → 计划）。
- `view.readOnly = 只读历史`：消息 `history:true`，授权/交互 `actionable:false`
  （**不改**服务端 status：pending 仍是 pending，不猜 expired）。未完成正文
  保留原 content，`meta.terminalStatus` / `meta.incompleteLabel` 给出
  “未完成 · 已停止/失败/已中断/达到用量上限”。
- 计划卡 `view.plan`（以及 plan card data）含 `readOnly`、`incomplete`、
  `canRestart`、`restartPrefill`：`canRestart` 仅在**可输入当前会话 + 无活跃 run +
  计划已终态 + 有未完成项**时为真；`restartPrefill` 只是建议文本（点击不得自动发送）。
- 旧卡面兼容字段仍在：gate 有 `gateId/preview/humanOnly/projectId/resolved/expired`，
  artifact 有 `kind/payload/cardId/projectId/status`，plan 有 `plan/incomplete`；
  新字段 `status/statusLabel/actionable/readOnly` 是 3.4/3.5 的权威。注意
  `interaction` 卡面还需 3.5 在 `cardConfig` 注册（现有 CARD_REGISTRY 没有）。
- `useChatMessageBridge`：同一 session 只对 changed message 调 `updateMessage`
  （未变化消息对象复用）；新消息/插入/顺序变化用 `setMessages` 保持 ChatAnywhere
  的 id key 身份；只有 `view.sessionId` 变化时 diff.reset / `remountKey` 变化
  （消费方可 `<ChatAnywhere key={view.remountKey}>` 真重挂）。未变化的 message
  对象在 snapshot/event 更新间复用，不会被无关 state 重建。

## 尚未接线（后续切片）

- 3.2 以后：订阅管理器、Aui2Dock 的完整订阅/提交/停止、ChatAnywhere 卡面注册
  （含 3.5 的 interaction 卡）均未做；本模块不主动 fetch，也不使用 React ref
  存业务状态。
- 队列项 `thread.queue_changed` 事件只带元数据（无 payload/request_id）：
  reducer 以 `payloadLoaded=false` 标记需要 snapshot 补齐提交快照；
  requestId 完整回显/错误收口（3.6）未做。
- 命令收据只保存在 `state.receipts`（辅助 reducer），不做 3.6 的 echo UI 语义。
- 消息事后分页：`thread_snapshot` 的 `messageMode:"merge"` 可按 seq 合并更早
  `messages_before_seq` 页；历史会话列表分页目前只保存 snapshot 的
  `history_sessions` / `history_page`（后端当前无独立 history cursor 接口）。
- `lastTerminal` 是 live 事件辅助槽位，重新载入 snapshot 会清空；终态主要仍
  以服务端 durable message 状态 / `run.terminal` 为准。
