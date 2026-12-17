# Proposal: c-agent-conversation-timeline

## Why

助手对话框目前没有单一的“事件 → 投影 → 视图”链路，同一件事分散在多个层次里各自实现：

- 思考与工具过程有三套表示：最终 `assistant.message.payload.process`、实时 `assistant.thinking` / `tool.step_*` 暂态帧、snapshot 里的 durable `tool_call` / `tool_result` 消息；live 与历史各拼一次，运行中过程卡、完成后过程卡分别修。
- 产物、写入效果、计划、授权、记忆交互各自维护 `message_id` / `receipt_message_id` / `tool_call_id` 等归属规则和 `standalone` 兜底；artifact 归位、write effect 归位分别修。
- `Aui2Dock`、`NovelWorkspace`、`chatAdapter`、`reducer` 分别决定何时刷新、如何把卡塞进哪条消息。terminal 后补一次 `refreshThread()` 才能看到过程卡，采纳后的可见填入又靠多个面板传递 `visibleRegistry`。
- 同步协议里有大量 `Record<string, unknown>`，漏字段不报错，只能在真机上靠“少了什么再补什么”发现。

症状看似不同，根因是同一个：**同步存储、时间线投影、卡片归属、页面呈现和刷新生命周期混在了一起**。每来一类卡或一种时机就要在每个位置补一次。本 change 把对话框改成单一、纯、可测试的时间线投影：所有来源先过同一事件入口，所有可见项都是带稳定身份与锚点的 `TimelineNode`，实时与历史走同一节点更新，结算和重取是边界操作，渲染器只负责把节点画出来。

## What Changes

- 新增 `assistant-conversation-timeline`：durable `session_event` 与 client transient live frame 统一为 `ConversationEventEntry`，由唯一 `ConversationAssembler` 投影为有序 `ConversationTimeline`；事件入口做严格运行时校验，字段缺失/锚点缺失不做逐卡兜底。
- 定义稳定的 `TimelineNode` / `TimelineAnchor` / `ProcessItem` 契约：思考、工具步骤、正文、产物、写入效果、计划、授权、记忆交互都有服务端签发的稳定 `nodeId` 与 `anchor`；进程内实时帧和最终 durable 数据使用同一套 id/顺序，运行时只更新同一个节点。
- durable settlement 原子替换对应 attempt 的临时节点：`assistant.attempt_settled` / `assistant.message` 只移除该 attempt 的暂态，应用 durable 节点，不重算/不刷新无关节点；同类内容不重复、不丢尾。过程进度行、当前动作、工具卡参数/结果/模型调用全部从同一批过程节点派生。
- 对话框所有卡片统一成节点：删除 chatAdapter 里按卡种各自推断归属/顺序的 `messageForRunMoment`、`messageForToolCall`、`artifactById`、`standaloneEffects/Artifacts` 等分叉逻辑，以及 `liveProcess` 旁路缓存。只有本地 echo、线程队列、系统通知允许显式的尾部/系统槽位。
- 刷新退出渲染链路：初载、重连、`snapshot_required`、缺口/版本跳变为唯一重取原因，由同步协调器负责；terminal/停止/采纳/写入后不再靠 `refreshThread()` 或页面刷新“把卡捞出来”。
- 采纳与可见填入使用同一条呈现边界：节点/写入效果产出带 nodeId/锚点的 `PresentationOp`，页面通过全局注册的字段 bridge 按 target 消费；不再从 `Aui2Dock` 逐层把 `visibleRegistry` prop 穿到各个表单。
- 旧数据（无锚点 artifact、旧 `payload.process`、旧 transient 帧）只由一个 `legacyConversationNormalizer` 归一成同形状节点；该兼容层有期限、有测试，不再散落在显示适配层。

## Capabilities

### New Capabilities

- `assistant-conversation-timeline`: 助手对话框的统一事件入口、稳定节点身份与锚点、唯一时间线装配/过程投影、原子结算、严格契约校验、单一同步/刷新生命周期与页面呈现边界。

### Modified Capabilities

- 无。既有 `assistant-client-sync` 的游标/快照/scope/队列/终态语义与 `assistant-chat-ui` 的 ChatAnywhere 呈现和现有文案保持不变；本 capability 提供两者之间缺失的时间线投影层，旧 requirement 继续成立。

## Design Impact

- **受影响端**：C端。
- **受影响屏/弹层**：AI 助手对话框（消息流内的思考/工具/正文顺序、过程进度行、产物卡、写入效果卡、计划卡、授权卡、记忆交互卡、本地回显与队列入口）；采纳/写入后的页面上可见填入行为沿用既有页面，不新增屏或弹层。
- **对象状态**：不新增视觉状态或文案；思考中/执行中/完成/失败/已停止/已中断等仍使用现有状态语言，只是改由统一时间线节点提供。过程进度行继续取真实节点数，不渲染假进度。
- **是否触碰两端共享段**：否；不改 `base.css` 令牌/共享组件类、不触 S 端。
- **原型先行**：不改视觉、布局、语气词或组件形态，沿用现有 `docs/design-c/drafts/ai-novel-c端-写作助手对话-状态原型.md` 与 `docs/design-c/drafts/ai-novel-c端-写作助手对话框-真机走查清单.md` 作为验收基线，无需新增原型/调整登记。聊天渲染仍只消费 `@agentscope-ai/chat`（ChatAnywhere）。

## Impact

- **协议/后端**：`client/backend/assistant/agent_sync_contract.py`（timeline envelope、节点/锚点/过程项契约与校验）、`agent_loop_executor.py`（稳定 processItem id、暂态帧完整状态、终态过程与暂态同 id）、`agent_artifact_service.py`、`agent_artifact_adopt_service.py`、`agent_write_effect_service.py`、`agent_snapshot_service.py`、`agent_sync_service.py`、交互/授权投影与工具结果锚点。优先复用既有 payload/关联列；如需补列走可回填迁移，不新增独立业务表。
- **前端**：`client/frontend/src/lib/assistantSync/`（同步 store 保留游标/事实，不再承担卡片归属与过程拼接；新增 timeline contract/assembler/process projection/legacy normalizer）、`chatAdapter.ts` 收敛为纯 ChatAnywhere 视图适配与差量、`Aui2Dock.tsx` 只作为 host、`useAssistantSyncRuntime.ts`/`assistantSyncManager.ts` 收敛为唯一同步生命周期、`presentation` 注册与表单桥接移除逐面板 prop 穿透。
- **数据**：不改既有 durable 事件/消息主表语义；新节点 id/anchor 写入现有 payload 或可回填列，旧记录由单一 normalizer 读兼容。
- **测试**：前后端契约/fixtures 共用；逐切点 live/replay parity；settlement/重连/缺口/重复乱序；实时思考与工具卡、过程卡归位、产物/写入效果时序、采纳动画、无刷新终态；非法 payload 失败路径；新增节点类型的扩展性测试。
- **不触**：S 端、支付/权益、正文流式，以及 ChatAnywhere 组件本体。
