# Proposal: c-agent-client-sync

## Why

当前对话前端把业务状态放在 `Aui2Dock` 的镜像/ref、ChatAnywhere 内部状态和后端 session 快照三处；事件回调用可变 `threadKeyRef` 决定落点，乐观消息不在服务端，回放与实况各有一套映射。结果已实锤：流式中切页签会把事件写进新线程、刷新后丢正文、丢卡只能补卡、stale 授权卡回放一律失效、同线程并发靠 4 秒等待兜底。运行与同步需要一个客户端与服务端共享的状态契约：线程级持久队列与唯一活跃 run、scope 版本通道、审批/记忆交互/产物真实状态、可信的历史会话与账号清理路径。

## What Changes

- `assistant-client-sync`：会话快照 + `(session_id, session_seq)` 事件游标 + `agent_scope_events`（user/book/thread）版本通道；`snapshot_required` 重取；唯一 reducer 的 live/replay/gap repair；按会话归属事件；书级 overview 与多会话订阅。
- 线程级队列与运行：四态 `queued`/`paused`/`held_after_restart`/`held_after_logout` 与原因、队列摘要 `queue_state`/`queue_reason`；`continue_one` 只放队首、`continue_all` 批量排空；暂停/held 期间新提交继承状态；队列满拒绝保留草稿、并发满排队自动开始；停止绑定 runId 并暂停队列。
- 线程结构命令与历史：`continue_session` 受线程空闲守卫；`/new`、`/compact` 空闲才执行、不排队；`clear_archived_session` 仅归档会话、固定确认与清理范围；历史列表分页、当前标记、只读查看与 `/new` 回执指向历史入口。
- 状态投影：审批六态（含 `superseded`）与 `superseded_by_approval_id` 关联、旧卡只读、新卡追加；记忆确认与敏感画像提案统一 `agent_interactions` 六态（含证据、修改后确认、不阻塞 run）；产物 adopted/stale 服务端计算。
- 写路径与覆盖：服务端唯一写入与 effect 权威刷新；非阻塞覆盖提示拆成“载入我的未保存草稿”（仅本地、仅挂载期）与“撤销助手这次更新”（服务端 effect、版本保护、回执可达）；不提供独立“撤销当前授权”。
- 页面态与计划卡：`prose_text` 仅作为待处理队列项提交快照落库（仅所有者、生命周期内清除、不进提示词/历史/日志/备份/单书交付）；旧计划卡“断点续跑”退役，终态只恢复只读快照，手动“重新发起”只预填可编辑输入框，发送才创建新 run；半截内容按真实终态标记。
- 账号生命周期：受控 `account.logout`/`account.switch` 先 held 队列；只有本地后端 `deleted` + `cleanup_status` 才清理助手数据，普通 401 只回登录页不清助手数据；清理成功/失败/重试固定文案。
- 退役旧契约：`assistant-chat-ui`「停止与打断」「产物卡与授权卡以真卡面呈现」「换前端功能契约保持」「对话前端以 @agentscope-ai/chat 定版」；`writing-assistant`「流式事件契约与生成中态」「采纳与直接写的可见填入」；`assistant-visible-write` 旧自动保存/重放/串行契约；`assistant-effects` 旧前端写队列契约。改写 `assistant-chat-ui` 页面态/计划卡/页面身份要求、`writing-assistant` 页面操作与计划要求；旧 `会话存储与 compact` 已由 `c-agent-context-compaction` REMOVE，不重复引入。可访问性/IME 约束保留。

## Capabilities

### New Capabilities
- `assistant-client-sync`: 前后端事件/快照/scope 版本/命令/游标契约与客户端归一化状态同步。

### Modified Capabilities
- `assistant-chat-ui`: 页面态 `prose_text` 队列快照边界；计划卡去断点续跑；停止/打断改为线程级队列与 run 级停止；新增排队/后台运行/历史/确认卡呈现。
- `writing-assistant`: 移除旧流式事件契约与旧可见填入；页面操作改为服务端 effect/撤销与新覆盖策略；计划卡改为只读快照+手动重新发起。
- `assistant-visible-write`: 服务端唯一写入；覆盖提示拆成本地草稿与服务端撤销两个动作；本地草稿仅挂载期。
- `assistant-effects`: 写效果事件/权威刷新；不再由前端重放写入。

## Design Impact

- **受影响端**：C端。
- **受影响屏/弹层**：写作助手 dock（队列四态与暂停/继续、运行中/后台状态、独立停止、历史会话入口、授权 `superseded`/确认卡六态、计划卡“重新发起”与终态标记）；正文/设定/卷纲等页的非阻塞覆盖提示（“载入我的未保存草稿”与“撤销助手这次更新”分离）；账号已删除清理页与普通登录过期提示；旧版本迁移后的历史入口。
- **对象状态**：排队（info/中性）；覆盖提示/冲突（warn）；硬地板确认沿用授权卡；撤销入口用既有 notice/回执形态；不新增语气词/胶囊形态。
- **是否触碰两端共享段**：否。
- **原型先行**：更新 `docs/design-c/drafts/ai-novel-c端-写作助手对话框-原型.html`（队列编辑/移除、暂停/继续/held 四态、审批 `superseded` 重新确认、记忆确认/敏感提案六态、计划卡重新发起与终态、历史会话分页/只读、非阻塞覆盖提示/两个动作分离）并登记 ADJUSTMENTS；复用现有卡面/notice 的地方以截图证明零新形态。设计工件由实现侧自查。覆盖规则的既有“必须 confirm”UX 特例须在 ADJUSTMENTS 中显式登记。

## Impact

- **后端**：会话快照/事件/scope 事件/命令/订阅端点；线程队列与 run 状态；审批 superseded；`agent_interactions`；账号状态 `deleted`/`cleanup_status`。
- **前端**：`src/lib/chatApi.ts`、`src/components/novel/chat/Aui2Dock.tsx`、`protocol.ts`、`CardBody.tsx`、`chatRegistry.ts`，新增归一化 conversation store/reducer 与 scope 订阅管理器；页面字段可见写入/撤销组件接线；历史会话面板、队列与确认卡；账号删除清理页。
- **契约/测试**：事件/快照/fixture；live vs replay 一致性；断线/刷新/切页签/多窗口；线程队列四态与继续幂等；授权 superseded；记忆六态；写入覆盖/草稿/撤销分离；长会话/分页/IME/可访问性。
- **不触**：S 端接口与支付/权益；正文流式前端（后续复用同一基础设施）。
