# Findings: c-wkwebview-sse-sink-probe（根因调查报告）

> 状态：**负结果收官（12-13）**。clean 网络四模式全等（3686 事件零吞流）；**boss 拍板（12-13）：默认不要有代理的情况，客户端复用用户的网络即可**——本机代理/VPN 工具扫描为空，H1（系统代理劫持）关闭，clash 对照取消（见 §6）。结论按负结果分支写，嫌疑面收缩见 §5。

## 1. 观测方法（双端账本对拍）

- **服务侧账**：`_sse()` 出口逐事件记 `assistant_sse_out`（`SSE_OUT_LEDGER` 闸，app.log）。
- **客户端账**：chatApi 读循环 chunk/行双粒度记 `window.__sseLedger`（`VITE_SSE_LEDGER` 烘焙闸），10s 批次＋流末补投 POST 后端 `/assistant/diagnostics/sse-ledger`（`SSE_DIAG_LEDGER` 闸），落 `DATA_ROOT/logs/sse_client_ledger.log`。
- **对拍口径**：按 (runId, 事件序) 逐条 diff——服务有客户端无＝传输链吞点；整批缺失＝反向导出通道死（H4 线索）；两端全等＝该轮干净。
- **驱动**：假上游（OpenAI 兼容，四模式）× 装机包真 WKWebView × 壳层 autodrive（evaluate_js 合成输入事件驱动真 dock→真 chatApi 整链）。零人工干预逐轮驱动。

## 2. 已跑形态结果（12-13，全部服务/客户端逐条对拍）

| 形态 | 模式 | 轮数 | 服务侧事件 | 客户端事件 | 对拍 |
|---|---|---|---|---|---|
| ①纯净 | tool_gate（12-12 案形：闸停 300s→超时→补话收口） | 3 | 33 | 33 | **全等** |
| ③clean | payload（>64KB 单事件×3 轮） | 3 | 24 | 24 | **全等**（82KB 级 narration_delta 完整过 WKWebView） |
| ④clean | burst（20 事件/秒×60s×3 轮） | 3 | 3476 | 3476 | **全等** |
| ①纯净 | heartbeat（15s/条慢流 29min） | 1 | 120 | 120 | **全等**（118 次心跳逐条到账） |
| ②clash | tool_gate＋heartbeat | — | — | — | **取消（H1 关闭）**（boss 拍板默认无代理＋本机无代理/VPN 工具实测，见 §6） |

每轮完整事件链（tool_gate）：`run_start → permission_required →（闸停 300s 静默）→ gate_result → 补话 narration×6 → run_end`——12-12 案发时「尾部补话＋run_end 全丢」的形态在本机上**逐事件全到**。

## 3. 假设树进展（design D3）

| # | 假设 | 当前证据 | 判定 |
|---|---|---|---|
| H1 | 系统代理（clash）劫持长连接 | boss 拍板默认无代理环境（客户端复用用户网络）；本机代理/VPN 工具扫描为空（/Applications、PATH、系统 VPN 列表全空） | **关闭**（测试对象不存在；且 clean 形态零吞流） |
| H2 | WebKit 对大 payload/高频事件的缓冲 | payload 82KB 单事件全到；burst 3476 事件全到 | **阴性（clean 网络下）** |
| H3 | fetch ReadableStream+TextDecoder 增量交付缺陷 | 上述四形态 chunk/行双粒度账本全等；无任何中间丢包 | **阴性（clean 网络下）** |
| H4 | pywebview/WKWebView IPC 高频丢滞 | burst 3476/3476 全到；反向导出通道全程通畅 | **阴性（clean 网络下）** |
| H5 | uvicorn 写背压（write 未真正刷出） | 服务 write 后客户端全收到；无「服务记了客户端缺」的行 | **阴性（clean 网络下）** |

## 4. 已确认的工程判例（随本变更沉淀）

1. **装机态端口每启随机＝WKWebView 源每启全新**，localStorage 首启必空——路线守卫会把直跳书页弹回登录页；autodrive 须首页等 `useAuthHeal` 写回 `auth_token` 再导航。
2. **HashRouter 书页只能同文档改 hash**——纯 hash 变化的原生 `load_url` 不触发 `didFinishNavigation`，pywebview 的 `loaded` 事件永不再置位，evaluate_js 全部 20s 超时抛「Main window failed to start」。
3. **合成输入事件可驱动真产品链路**：原型 value setter＋input 事件＋合成 Enter 被 ChatAnywhere Sender 接受（isTrusted 不设防）。
4. **两本账落位分叉**：app.log 走壳层 `AINOVEL_LOG_DIR`（运行目录 logs/）；诊断端点落 `DATA_ROOT/logs`（装包态 data/logs）。
5. 假上游配方硬约束：`vendor_override=deepseek`（`_NATIVE_TOOLS_VENDORS` 才走原生 FC）；保存门禁探针（GET /models＋非流式「你好」）须同接。

## 5. 负结果分支结论（tasks 3.6）

- **全矩阵（clean 四模式）零吞流**：3686 事件双端逐条全等，含 12-12 案形的完整闸停-补话-收口链。传输链（H2/H3/H4/H5）在纯净环境下均无可复现缺陷。
- **嫌疑面收缩**：案发日环境特异项——
  （原 H1「系统代理状态」已按 boss 拍板关闭：默认无代理环境，客户端复用用户网络，不做代理适配；本机扫描无任何代理/VPN 工具。）
  2. 网络栈版本/系统版本差异（案发日 12-12 与今日同机同系统——此项弱化）；
  3. 电量/休眠压缩态、内存压力（WKWebView 进程被系统减压）；
  4. 长时间挂机后的累积态（今日心跳走 29min 未见异常，60min+ 未测）。
- **下次案发预案**：账本随包常驻（诊断开关默认关：`SSE_OUT_LEDGER`/`SSE_DIAG_LEDGER`/`VITE_SSE_LEDGER` 全不设＝生产零行为）；案发后两账自动留痕，重放对拍即刻定位环节。

## 6. 代理维度结案（H1 关闭）

- **boss 拍板（12-13）：默认不要有代理的情况，客户端就复用用户的网络即可**——不做代理适配/检测，后续阶段与网络层不引入代理变量。
- 本机实测（12-13）：/Applications 无 ClashX/Clash Verge/Surge/V2Ray 等代理客户端，PATH 无 clash/mihomo，无配置目录，系统 VPN 列表为空（仅 Wi-Fi/Thunderbolt）——12-12 案发日的同一台机器上不存在代理劫持变量。
- 结论：原计划的两批 clash 对照（tool_gate×3＋heartbeat×1）**取消**；findings 至此 H1–H5 全部关闭/阴性。


## 7. 阶段二立项输入（D4 心跳可行性）

- 健康基线：15s 间隔心跳流 29 分钟存活，118 次心跳双端逐条全等——**长静默间隔的流在 WKWebView 传输链上可稳定送达**。
- 推论：若真机案发重现且「吞流发生时心跳同步停摆」→ heartbeat-based 停滞检测器可行（客户端 N 秒无任何事件即判停滞→断开重连＋reconcile 拉平）；若「心跳到而业务事件丢」→ 检测器须按业务事件流设计。clean 矩阵未复现吞流，该分支判定留待案发重现时由账本自动留痕裁决。
- 阈值建议起点：检测窗 30–45s（≈2–3 个心跳间隔），重连语义复用 #1199 的 reconcile 拉平底座。

## 8. 回归结论（tasks 4.3 实测记录）

- tsc --noEmit：exit 0。
- vitest 全量：**2318 passed / 1 skipped / 0 failed**（含新增 sseLedger 6 用例、api-auth-guard 守卫通过）。
- pytest：`test_assistant_sse_ledger.py` 2/2＋`test_assistant_gate_fixture_contract.py`＋`test_ai_client_logging.py` 合计 13/13。
- ruff：backend 全量 `ruff check .` 通过；两诊断脚本 `ruff check`＋`format --check` 通过。
- 诊断开关默认关实证：`VITE_SSE_LEDGER` 不设时 sseLedgerEnabled=false（vitest「默认关＝零记录零导出」用例钉死）；`SSE_OUT_LEDGER`/`SSE_DIAG_LEDGER` 不设时零日志行/404 静默（pytest 双用例钉死）；生产 CI 构建不设任何诊断 env。
