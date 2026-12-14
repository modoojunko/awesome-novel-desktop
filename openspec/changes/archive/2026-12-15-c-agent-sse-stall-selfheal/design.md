# Design: c-agent-sse-stall-selfheal

## Context

见 proposal.md - Why。现状关键事实：

- 对话流是**一次性 POST**（`/assistant/chat`）的 SSE 响应；前端 `streamAssistantChat` 读循环只靠 `sawTerminal`（`run_end`/`error` 出现）判定干净收口，连接真正 FIN 时才会走「连接中断」错误分支。半开连接/尾部丢字节时无任何检测。
- #1199 已落**收口拉平底座**：`Aui2Dock.reconcileFromServer()` 经 `GET /assistant/session` 拉最新消息、按协议映射（protocol.ts）补齐卡片与收口，去重三键（entry id + gateId + cardId）已就绪——自愈拉平可直接复用。
- 授权停车期（confirm_each 档）服务端在 `write_gate` 上等待，300s 超时前**线路上零字节**（12-12 案发即此形态）；若客户端检测窗 < 300s 会必然误判——停车期必须有心跳，否则检测器与停车语义冲突。
- #1205 矩阵事实（findings §7）：15s 间隔心跳流 29 分钟在真机 WKWebView 稳定送达（118/118 逐条全等）；clean 网络下无吞流复现。
- 诊断账本（`VITE_SSE_LEDGER`/`SSE_OUT_LEDGER`/`SSE_DIAG_LEDGER`）默认关、可开启，案发重现时双端对拍即用。

## Goals / Non-Goals

**Goals:**

- 停滞在 30–45s 内可判、判定后界面自动拉平到落库终态，不再静默卡「生成中」。
- 停车等待（合法静默）与传输停滞可区分：服务端停车期心跳 15s。
- 复用 #1199 reconcile 底座，自愈路径与收口路径共用同一协议映射（不造第二套补齐逻辑）。

**Non-Goals:**

- 不修传输层吞点本身（不可复现，见 findings）。
- 不做流层 reconnect/续传（对话流一次性语义）。
- 不改 SSE 业务事件类型、不加新的业务事件。
- 服务端不做 run 级超时收紧（停车 300s 语义不变）。

## Decisions

### D1 心跳用 SSE 注释行（`: ping`），不造业务事件

- 注释行是 SSE 规范内的一等公民（`:` 开头），WKWebView/TextDecoder 原样透传但不产生 `data:` 事件——客户端解析循环天然忽略（只处理 `data: ` 前缀），需要的话单独识别 `:` 行刷新活动时刻。
- 替代方案：`data: {"type":"ping"}` 业务事件——会在会话落库/协议映射/回放链路引入新类型（详审成本高，且「心跳是传输层概念不是业务事件」）。弃。
- 服务端实现点：授权停车等待循环（`write_gate` 等待段）每 15s `yield ": ping\n\n"`；同一心跳也可供生成长静默段（未来需要时复用，本期只停车段）。

### D2 检测器按「任意传输活动」刷新，而非只认业务事件

- 读循环每次 `reader.read()` 返回非空 `value`（或解析出任意行）即刷新 `lastActivityAt`；检测在独立 timer（或读循环超时包装）判 `now-lastActivityAt > window`。
- 阈值 30–45s（≈2–3 心跳间隔）：源自 findings §7 健康基线；实现取 40s 默认＋常量可调。
- 替代方案：只按业务 `data:` 事件刷新——停车期只有心跳无业务事件，会误判。弃。
- 替代方案：用 `reader.read()` 的 Promise race 超时——`reader.read()` 挂起本身就等价「无数据」，用 race(40s) 更省 timer 管理；两种等价，实现取 race 简化生命周期。

### D3 自愈 = 会话层拉平（GET session），不重发 POST

- 停滞判定后：abort 当前 fetch（保留已渲染内容）→ 调既有 `reconcileFromServer()` → 若终态未到（服务端 run 未收口）进入有界轮询（5s 间隔、120s 上限）→ 超限走 err 提示＋重试按钮（重试=再拉平，不重发消息）。
- 复用 #1199 三键去重，拉平幂等：重复拉平不产生重复卡片。
- 替代方案：重发同一 chat POST——会产生重复 user 消息与二次工具执行（写工具！），在授权卡场景甚至重复弹卡。弃。
- 替代方案：SSE `Last-Event-ID` 续传——对话流无事件 id 体系，且服务端生成器是一次性函数不可重入。放弃。

### D4 停车期与生成期共用「活跃」口径，不区分等待语义

- 检测器不需要知道「当前在停车」：停车期有心跳即活跃；生成期有事件即活跃。唯一要保证的是**任何合法静默段都有心跳**。若未来新增其他长静默（如长工具执行），同一心跳机制兜底。
- 服务端心跳只在等待段发送（每 15s，与 global 一轮生成事件流的自然间隔兼容）——不需要常驻全局心跳。

### D5 与诊断账本联动

- 客户端账本（开时）：`:` 心跳行记 `kind:"event", detail:"ping"`（或独立 kind），停滞判定时刻记 `detail:"stall"`；与服务侧 `assistant_sse_out` 对拍即可区分「服务器没发」与「客户端没收到」。
- 开关语义不变：默认关＝零行为。

## Risks / Trade-offs

- [检测窗过短误判] → 40s 默认（2–3 心跳间隔）；常量集中可调；停车期有心跳兜底。
- [心跳反而干扰停车计时] → 心跳是注释行不进业务流，不触发任何事件处理；服务端停车超时计时逻辑不受影响（心跳 yield 在等待循环外侧，不动 gate 的 300s 计时）。
- [拉平轮询与服务端 run 并发] → 只读 session GET，无写冲突；终态读到即停。
- [STOP 与停滞的边界] → 用户主动停止走既有 stop 端点路径，不进入停滞检测（abort 由用户触发，区别信号源）；实现需在 abort 处区分来源。
- [WKWebView 对 `:` 行的透传] → SSE 注释行按规范透传；实现用真机 smoke（临时栈+curl 已可验服务端；前端 jsdom 单测验解析，真机走查随版）。

## Migration Plan

- 纯增量：默认开启检测（行为增强，非破坏）；阈值常量可随配置调。回滚＝代码回退，无数据迁移。
- 心跳随版本上线：旧客户端收到 `: ping` 会按其既有「非 JSON 跳过」路径忽略——向后兼容。

## Open Questions

- 拉平轮询与 `onDone` 提示语的最终措辞（实现时按 design-language §13 定稿）。
- 账本心跳条目的 kind 命名（`event`＋`detail:"ping"` 或新 kind `ping`），不影响契约，实现时定。
