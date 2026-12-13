# Proposal: c-wkwebview-sse-sink-probe

## Why

12-12 真机实锤（魔兽书 add_chapter 停车案）：助手 SSE 流被客户端**中途静默停吞**——服务端 315s 全程活着、事件已入队下发、装机 bundle live 分支完好、连接未断，但客户端从某条事件起再未渲染任何东西（授权卡/收口补话/run_end 全没到），直到闸门超时收口。#1199 的收口拉平只保证「收口时补齐」（内容不丢）；**停车等待 300s 空窗内实况仍盲**，且该吞流是间歇性的（12-13 走查五条全过未复现）。不定根因：①挂账的「SSE 停滞自愈」无阈值依据（拍脑袋会造频繁假重连）；②随时可能再咬用户一次。

## What Changes

**调查型变更（阶段一＝可观测性＋复现＋定诊；阶段二方案依据阶段一产出另批）**：

- **复现环境**：本地构建已验证可行（12-13 走查版配方：干净 worktree＋release.json 烘焙＋build_mac.sh）；复用并加一个「慢桩假上游」驱动长流多轮，压出间歇吞点。
- **端到端事件账本（本次核心交付）**：服务端每事件下发即记「服务侧账」（llm.log 已有半边——补 SSE write 完成时刻）；客户端每事件到账记「客户端账」。两账对拍＝吞点直接定位到「服务端写完 vs 客户端读到」之间的哪一环。客户端账须走真 WKWebView（pywebview 装机形态），浏览器 DevTools 不算——bug 只在 WKWebView 形态下间歇出现。
- **假设树**（design.md 展开，逐项产证/排证）：fetch 流读取循环 / TextDecoder 增量解码 / pywebview→WKWebView 进程间桥 / WebKit 网络栈背压 / 系统代理（clash fake-ip 判例在库——`c-clash-tun-fakeip-ssrf-guard`）。
- **产出**：根因报告（吞点定位＋证据链）＋「SSE 停滞自愈」变更的立项输入（检测阈值/重连语义/与 #1199 reconcile 底座的接法）。**不在本变更内实现自愈**——无根因依据的止血=赌博。
- 若阶段一确认吞点在 WebKit 层且无法从应用侧根治：产出止损方案（如短周期事件心跳使停滞可检测——心跳本身是否可行也属阶段一验证项）。

**范围外**：闸门强可见 UX（独立设计流程项）；自愈重连实现（阶段二另批）；跨平台（Windows WebView2）——先钉死 macOS WKWebView 这一形态。

## Capabilities

### New Capabilities

（无）

### Modified Capabilities

（无——调查型变更不改 spec 级行为：账本只在日志层（backend-logging 既有观测面）加观测点，不改对外契约；阶段二方案落地时再立对应变更的 delta。）

## Impact

- 后端：`client/backend/assistant/router.py`（SSE 出口处事件账本——与 backend-logging spec 的观测面同源）；不改任何业务语义。
- 前端：`client/frontend/src/lib/chatApi.ts`（客户端事件账本，DEV/诊断开关下启用）；不改流语义。
- 工具：复现驱动脚本（worktree 内，不进包）。
- 依赖：#1199 已合 main 的 reconcile 底座（阶段二接法）；12-13 本地构建配方（release.json 烘焙判例）。
- 无用户可见界面变化（Design Impact 免）。

## Design Impact

仅诊断观测＋本地复现环境，零用户可见界面改动、不触共享段、无原型需求（实现侧自查）。
