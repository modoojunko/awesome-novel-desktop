# Design: c-wkwebview-sse-sink-probe

## Context

12-12 吞流现场（定诊链见 [[c-gate-card-invisible-live-replay]]，已修部分见 [[c-agent-card-protocol-unify-shipped]]）：服务端 `_drive` 队列持续 put、SSE 连接 315s 存活、`sawTerminal` 守卫不触发（流没断）、客户端渲染停在某条事件后。排除面：服务端（独立栈 curl 全量收到）、前端解析层（bundle live 分支完好、retry/catch 无静默吞路径——唯一静默点是「非 JSON 行跳过」）、SDK 渲染层（updateMessage 追加语义干净）。**未排除面**：fetch 读循环→TextDecoder→事件分派这条传输链本身、WKWebView 网络栈、pywebview 桥。既有可对照判例：clash fake-ip 代理环境劫持（`c-clash-tun-fakeip-ssrf-guard`）——系统代理是头号环境嫌疑之一。

约束：复现环境必须＝装机形态（pywebview + WKWebView + ad-hoc 签名包）；本地构建已验证（12-13 配方：干净 worktree → `release_json_generate.py` 烘真端点 → `build_mac.sh`）。调查不改任何运行时行为。

## Goals / Non-Goals

**Goals**
- 吞点定位到环节级（服务端 write 完成 ↔ 客户端 read 到账之间哪一跳丢的），证据链可复核。
- 间歇性复现：给出可控的触发条件或至少高概率复现配方（压测轮次×时长）。
- 产出阶段二（停滞自愈）的立项输入：检测阈值依据、重连语义、接 #1199 reconcile 底座的口。

**Non-Goals**
- 不实现自愈/重连（阶段二，另批）。
- 不改任何 spec 行为、不改流协议。
- 不查 Windows WebView2。
- 不做产品 UX（闸门强可见另立）。

## Decisions

### D1 双端事件账本＝对拍定位法（选定），不做中间人抓包

- **服务侧账**：`_sse()` 出口处（router.py 每个 `yield _sse(event)` 后）记一行 `event=assistant_sse_out seq指纹（runId+步序+type）+字节长+ts` 进 app.log（backend-logging 既有观测面同源，无新文件）。
- **客户端账**：chatApi.ts 读循环每解出一行 `data: ` 即 console.debug（DEV 开关 `VITE_SSE_LEDGER`）+ `window.__sseLedger` 内存数组（诊断页/console 可 dump）。真机无 DevTools——账本随 `window.__sseLedger` 存在，用 pywebview evaluate_js 定期落盘到 `~/Library/Logs/`（或故障复现后手动 evaluate_js 导出）。
- **对拍**：复现轮结束后（或吞流复现时），两账按 seq 指纹 diff——服务有客户端无＝传输链丢；两端同位完整＝渲染层（已排除，作为对照）；服务端没发＝后端（已排除）。
- **替代方案 B（弃）**：mitmproxy/Charles 中间人抓包。弃因：①TLS 解密改写环境，WKWebView 行为可能因代理存在而改变（观察者效应——clash 判例恰好证明代理环境会改变行为面）；②证书注入本身是新变量。账本法零介入。

### D2 复现驱动＝慢桩假上游×长轮次（选定），不依赖真模型

- 假上游（复用 12-12 复现栈的 fake_llm 配方，升级：可脚本化输出节奏——每 N 秒一条 narration_delta 心跳流，跑 30–60 分钟多轮）×本地装机包真 WKWebView。
- 触发面逐变量矩阵：①纯净网络（无代理）；②系统 HTTP 代理开着（用户日常 clash 形态）；③大 payload 事件（>64KB 单事件——背压假设探针）；④事件高频burst（背压假设探针）。每个形态≥10 轮。
- **间歇性对策**：真机案发是单次观察——若矩阵下不复现，产出「未能复现报告」（负结果也是产出：缩小嫌疑面到案发日特有环境），把账本留在包里（诊断开关默认关）等下次真机再咬人时两账自动留痕。

### D3 假设树与排证顺序（阶段一核心工作产品）

| # | 假设 | 排证手段 |
|---|---|---|
| H1 | 系统代理（clash fake-ip/TUN）劫持长连接读面 | D2 矩阵①②对照；案发日 12-12 用户环境有 clash（记忆判例在库） |
| H2 | WebKit 网络栈对 no-cache 流的缓冲策略（NSURLConnection 层聚合） | 大 payload/背压探针③④；WebKit 已知行为文献 |
| H3 | fetch ReadableStream + TextDecoder 在 WKWebView 的增量交付缺陷 | 客户端账在 read 循环逐 chunk 记录（chunk 级不是行级）——账本记 chunk 计数+字节数，行级对拍之外多一层粒度 |
| H4 | pywebview 与 WKWebView 进程间桥（IPC）在高频消息下丢/滞 | pywebview.debug 日志对照；降频复现（慢桩低频）若不复现而高频复现→强指向 |
| H5 | uvicorn/starlette 对该连接的写背压（服务端 write 未真正刷出） | 服务侧账记「write 返回时刻」而非「put 时刻」；连接层 tcpdump（本机 loopback 抓包不涉 TLS 解密——127.0.0.1 明文，观察者效应最小） |

排证顺序：H1（环境对照最便宜）→ H5/H3（账本粒度天然覆盖）→ H2（探针矩阵）→ H4（最贵，靠排除法收敛）。

### D4 心跳可行性验证（阶段二的前置探针，一并做）

自愈方案的前提是「停滞可检测」。D2 复现轮同时验证：后端每 15s 发一条 SSE 注释行/心跳事件，若客户端账本证明心跳在吞流发生时也停摆→停滞检测器可行（heartbeat-based）；若心跳仍到而业务事件丢→检测器需按事件流而非连接活性设计。此结论直接写进阶段二立项输入。

## Risks / Trade-offs

- [间歇性可能整轮不复现] → D2 末条：负结果报告+账本常驻（诊断开关）等再咬人——不是失败，是缩小嫌疑面。
- [账本日志量] → 服务侧一行/事件（llm.log 级别量级）；客户端仅内存+按需导出，不写盘常态化。
- [pywebview evaluate_js 导出在「app 已卡」时不可用] → 导出走后端 API 反向拉取（前端账本同步 POST 到后端 diagnostic 端点——诊断开关下，阶段一验证其可靠性本身也是任务）。
- [观察者效应] → 全部观测零行为改变（日志/内存数组）；loopback tcpdump 只读。

## Migration Plan

纯增量：账本行/诊断开关随下版灰度自然上线（开关默认关）；无数据迁移；回滚＝开关不发。

## Open Questions

- 真机案发日 12-12 的 clash 是否开着——**问 boss**（只影响 H1 的先验权重，不阻塞其他排证）。
- 若根因钉到 WebKit 层且应用侧不可根治：止损方案（心跳检测+断开重连+reconcile 拉平三件套）即阶段二主体——是否立项届时拍板。
