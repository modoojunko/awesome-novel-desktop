# Design: c-agent-card-protocol-unify

## Context

推卡管线现状（见 proposal「Why」）：后端停车落两形状（[router.py:700](../../../client/backend/assistant/router.py) gate_fn 停车前 `pending_gate` 审计行 status=streaming；`_consume` 时 `authorization_card` 行 card_kind=gate）；前端 live 翻译（onEvent if/else 链，[Aui2Dock.tsx:2153](../../../client/frontend/src/components/novel/chat/Aui2Dock.tsx) 起）与 replay 翻译（[Aui2Dock.tsx:1890](../../../client/frontend/src/components/novel/chat/Aui2Dock.tsx) 起）互不相认，replay gate 分支匹配的 `assistant+pending_gate` 形状在真实落库里从未存在。既有 `GateCard.expired` 卡面（Aui2Dock.tsx:831）因回放分支永不命中而为死代码。`chatApi.ts` 流读取已有判死守卫（无终态→onError），但只覆盖「流终结」时刻，中途丢失事件无法补。

## Goals / Non-Goals

**Goals**

- 事件→卡面翻译只有一份代码，live 与 replay 共用。
- 授权卡落库只有一种渲染形状；审计信息不丢。
- 实况丢失的事件在流收口时刻必然补齐（到达性兜底）。
- 形状契约双侧机器钉（fixture round-trip），改形状必红。

**Non-Goals**（design 级边界，proposal 已列范围级排除）

- 不统一「过程聚合」翻译：live 的 procBuf 增量聚合（thinking/tool 泡泡实时追加）与 replay 的 flushTrace 批量折叠天然不同构（增量 vs 批量、活表单 vs 快照），强行同构是错误抽象。本变更只统一**卡面事件翻译**（gate/artifact/plan/error/sys_action——产出 `cards` 数组的那部分）。
- 不动 CARD_REGISTRY、GateCard/ArtifactCard 卡面组件、approve 端点、授权梯度判定。
- 不做 SSE 停滞检测/重连（后续变更，依赖本变更的拉平基础）。

## Decisions

### D1 落库形状单一化：删停车前审计行，留 `_consume` 行为规范形状（方案 A）

- **选定**：gate_fn 停车**不再写** `pending_gate` 行；`_consume` 的 `permission_required` 分支所写行（`role=event + card_kind=gate + payload.authorization_card{gateId,preview,humanOnly,reason}`）为唯一渲染形状。审计诉求（待决可审计）由该行承担——`gateId`/`tool`/`human_only` 均在载荷内。
- **替代方案 B（弃）**：保留双写、回放跳过审计行。弃因：形状继续两份正是本次根因；「跳过规则」又是另一段隐式契约。
- **依据**：approve 端点只走内存 `write_gate.PARKING`，不读落库行（实施时 grep `pending_gate` 全仓确认无其他消费方后再删）。方案 A 还消灭了真机实锤的一个副产物：审计行 status=streaming 悬挂与「加载自愈」的交互（真机 seq30 永远 streaming）。
- **存量兼容**：会话文件 append-only 不迁移。回放 mapper 认三种形状：①canonical `event+card_kind=gate+authorization_card`→已失效授权卡；②legacy `event+pending_gate`（无 card_kind）→已失效授权卡；③legacy `assistant+card_kind=gate+pending_gate`（前端口径曾假设的形状，存量或不存在）→同样渲染。三形状都出同一卡面（expired），差异归零。

### D2 mapper 模块：`chat/protocol.ts` 纯函数＋ctx 注入，dock 只做宿主

- 新建 `client/frontend/src/components/novel/chat/protocol.ts`（与 chat.css/CardBody 同层，不建目录）：
  - `mapLiveCardEvent(e, ctx): LiveCardResult | null`——现 onEvent 链中**产出 cards 的分支**（permission_required/gate/artifact/plan/run_end/error）平移至此，纯函数；随动作用（进度行 waiting/停表、effects 缓存）以 flag 返回、dock 侧执行。`clear` 留 dock（ref 变更非翻译，实施期从原清单划出）。
  - `mapReplayMessage(m, ctx): MirrorEntry[] | null`——现回放分支平移＋形状修齐（D1 三形状）。
  - 共享构造器 `gateCardData(payload, {expired}): CardData`——live 与 replay 共用，唯一差异 `expired` 标志（live 停车=false；replay 恒=true）。本次 bug 的直接修点。
- `Aui2Dock` 保留：mirror/procBuf ref、upsertProc 状态机（过程聚合，见 Non-Goals）、onSubmit/abort、域回调、宿主接线。onEvent 与回放循环改为调 mapper，组件内不再出现形状判断字面量。
- **验收判据**：`grep -c "authorization_card\|pending_gate" Aui2Dock.tsx` 归零（形状知识只活在 protocol.ts 与后端 router）。

### D3 收口拉平：复用回放路径做增量补齐

- 触发点：`chatApi` handlers 的 `onDone`/`onError`（dock 侧已有回调位）。
- 实现：收口后调既有 `loadAssistantSession(thread)`，对返回 messages 按 id 与 mirrorRef 现有条目 diff，**只补缺失条目**（走同一 `mapReplayMessage`），已存在 id 不覆盖（本地实时渲染的行保留原貌，避免闪烁/丢本地态）。
- 这就是「同一映射、两个数据源」的第三个消费者——流收口把会话档案当权威做对账，实况中途丢卡从「永久丢」降级为「收口时补」。真机场景：授权卡若实况被吞，模型超时收口（300s）后补卡仍会出现（已失效态）——作家至少看得到「发生过什么」。
- **风险**：loadAssistantSession 失败（网络/竞态）→ 静默跳过拉平（.catch 空），不阻塞收口。

### D4 契约钉：一份 fixture，双侧读同一文件

- fixture：`client/backend/tests/fixtures/assistant_gate_session.jsonl`——脱敏自真机样本（本变更附样本行：canonical 授权卡行＋legacy pending_gate 行＋tool/assistant 行），append-only 契约下它就是「历史会话长什么样」的永久快照。
- 后端钉（pytest）：构造 session 跑一轮 fake-loop 至停车，断言新落库行与 fixture 中 canonical 行**形状全等**（role/card_kind/payload 键集）——防再引入第二形状。
- 前端钉（vitest）：`mapReplayMessage` 逐行喂 fixture，断言产出的卡面（gate→expired=true、tool→trace 聚合、assistant→正文）——mapper 与 fixture 双向钉死；后端改形状不更新 fixture→后端测试红；改 fixture 不同步 mapper→前端测试红。无静默通过路径。
- 旧 e2e（Aui2Dock.test.tsx）同步：现有 gate 回放断言（如有）改指新形状。

## Risks / Trade-offs

- [删 pending_gate 行后，「断电于停车瞬间」零记录] → 窗口为同进程两跳（yield→_consume），且 PARKING 在内存、断电后本就不可批准、卡呈现已失效态才是如实行为；接受。
- [收口拉平与下轮发送竞态（拉平未完用户已发新消息）] → 拉平只补缺失 id，新消息产生新 id，无覆盖冲突；拉平 promise 不阻塞发送。
- [Aui2Dock 抽层是 2848 行文件的大手术，PR 评审面大] → 分两个 commit：①纯平移＋形状修齐（行为修复，最小 diff）；②拉平＋契约钉（新能力）。每步可独立验收。
- [fixture 是脱敏样本而非生成的] → 样本行直接取真机 jsonl 段（改书名/人名），保留字节级真实形状；生成式 fixture 反而会复刻「以为的形状」。

## Migration Plan

- 纯增量发布，无数据迁移（存量双形状只读兼容，D1 三形状映射）。
- 回滚 = revert PR；存量会话文件不受影响（本变更不写新形状以外的东西——canonical 形状 #1105 起已在生产落库）。
- 随下版发灰度后真机走查：重开真机那条 ch-prose 线程，确认《锁仓》授权卡以已失效态出现。

## Open Questions

- 真机实况吞流的根因（WKWebView fetch 流读取层嫌疑）不在本变更内；收口拉平是否足以让实况感知「停车中」仍待真机观察——若停车等待期体验仍盲，立项 SSE 自愈（proposal 已挂账）。
