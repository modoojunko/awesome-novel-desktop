# Proposal: c-agent-card-protocol-unify

## Why

2026-12-12 真机实锤（v0.49.25，正文页签 add_chapter 停车）：写授权闸停车后**授权卡实况从未到达作家眼前**，run 空等 300s 静默超时收口；事后重开线程回放也**必然丢卡**——服务端已把卡落库（seq 30/31 双记录），前端回放分支却对一个从未存在过的形状（`assistant+pending_gate`）做匹配。根因是推卡管线（后端事件 → 协议翻译 → 卡面渲染）的**协议翻译层有三份手写拷贝各活各的**：后端落库双形状（gate_fn 停车前 `pending_gate` 行＋`_consume` 时 `authorization_card` 行）、前端 live 翻译与 replay 翻译是互不相认的两段代码，且零契约钉——#1105 改落库形状时没有任何测试变红。这是架构问题：所有 agent 界面本应复用同一套推卡能力，现在能力长在唯一的 2848 行壳组件里，live/replay 必然漂移。

## What Changes

- **授权卡落库形状单一化**：`permission_required` 事件落库定为唯一规范渲染形状（`role=event + card_kind=gate + payload.authorization_card`）；gate_fn 停车前的 `pending_gate` 审计行不再承担渲染职责（并入规范形状或显式降级为非渲染审计行——design 决定）。
- **协议翻译层抽出**：事件→镜像条目的翻译从 `Aui2Dock.tsx` 抽成独立纯函数模块，live SSE 与回放（session GET）共用同一张「事件形状 ↔ 卡面」映射；`Aui2Dock` 瘦身为壳（宿主接线/域回调/输入区），不再持有翻译逻辑。
- **回放修齐**（止损）：回放 mapper 认规范形状＋存量两种 legacy 形状（`event+card_kind=gate+authorization_card` 渲染为已失效授权卡；`event+pending_gate` 历史审计行按已失效渲染），既有「这张授权单已过期」卡面（当前死代码）随之复活。
- **到达性兜底**：流收口（onDone/onError）时前端与会话档案拉平一次（既有回放路径按 seq 增量补入）——实况中途丢失的事件（含授权卡、收尾叙述）在本轮结束时刻必然补上，实况吞流从「永久丢」降级为「收口时补」。
- **契约钉**：后端事件集合以真实会话文件样本做 fixture，前端 mapper 对 fixture 做 round-trip 断言（vitest），后端对落库形状做 pytest 断言；此后任何人改事件形状或落库形状，两侧测试必红。

**显式不并入本变更**（范围边界，后续另立）：

- SSE 流中途停滞检测与断流自愈重连（停车等待期的实况补显）——依赖本变更的 mapper/回放基础，属传输层，另立变更。
- 闸门停车强可见 UX（横幅/置顶/免滚动盲区）——需原型先行，走设计流程。
- WKWebView fetch 流吞尾根因专项复现——webview 层独立调查。
- 「中断恢复＝批准后继续执行」的真正可恢复停车（跨重启续批）——现状在内存 PARKING，跨重启不可批准，本变更只保证**如实呈现已失效**，不实现续批。

## Capabilities

### New Capabilities

（无）

### Modified Capabilities

- `writing-assistant`：MODIFIED「流式事件契约与生成中态」——补落库唯一规范形状、回放与实况共用同一事件契约映射、流收口对账拉平、fixture 契约钉四项 SHALL；MODIFIED「写类工具受授权梯度管控且写后可撤销」——中断恢复场景改写为如实口径：未决授权卡在重开/回放时 SHALL 以已失效态呈现（不丢失、不谎报可批准）。
- `assistant-chat-ui`：MODIFIED「产物卡与授权卡以真卡面呈现」——授权卡渲染约束扩展到回放路径：历史授权卡 SHALL 以既有 gate 卡面（已失效态）呈现，SHALL NOT 在回放中静默消失。

## Impact

- 后端：`client/backend/assistant/router.py`（gate_fn 停车落库＋`_consume` permission_required 分支）、`client/backend/assistant/session_store`（append_message 形状）、新增落库形状 pytest。
- 前端：`client/frontend/src/components/novel/chat/Aui2Dock.tsx`（抽出 live/replay 双翻译路径，瘦身）、新增 `chat/protocol`（mapper 模块，名字 design 定）、`client/frontend/src/lib/chatApi.ts`（收口对账触发点）、CARD_REGISTRY 不动。
- 测试：前端 vitest（mapper round-trip + 回放渲染 + 收口拉平）、既有 e2e（Aui2Dock.test.tsx 同步）。
- 数据兼容：存量会话文件双形状只读兼容，不迁移不重写（append-only 契约）。
- 不触碰：S端、共享段（base.css/pill/notice 家族）、后端授权梯度判定与 approve 端点语义。

## Design Impact

- **受影响端**：仅 C端。受影响界面：工作台右栏 AI 对话框（设定/写作/预览共用同一 dock 实例）。
- **受影响状态**：授权卡「已失效」态（`GateCard.expired`，[Aui2Dock.tsx:831](client/frontend/src/components/novel/chat/Aui2Dock.tsx#L831) 既有卡面）——当前因回放分支永不匹配而为死代码，本变更是**既有状态复活**，不新增状态、不新增卡面形态。
- **共享段**：不触碰（chat.css 语义类原样沿用）。
- **原型先行**：不需要——无视觉变更（零像素 delta），对话 dock 无原型基线文件；若 design 阶段决定给已失效态加视觉标记再补原型登记。
- **设计工件产出**：实现侧自查。
