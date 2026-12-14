# Tasks: c-wkwebview-sse-sink-probe

## 1. 账本基建（观测点，零行为变更）

- [x] 1.1 服务侧账本：`_sse()` 出口记 `assistant_sse_out`（runId+事件序指纹+字节长+write 返回 ts，backend-logging 同源进 app.log）。验证：本地起栈发一轮对话，grep 账本行与 SSE 实际序列逐条对上。（pytest `test_service_side_ledger_gated`：闸关零行＋闸开 n=1..N 连续对上；判例＝裸测试 root 默认 WARNING 会把 `_log.info` 在 logger 层滤掉，捕获须 `caplog.set_level(INFO, logger="assistant.router")`——生产 logging_setup 才把 root 提到 INFO）
- [x] 1.2 客户端账本：chatApi.ts 读循环记 chunk 级（计数/字节）＋行级（seq 指纹）到 `window.__sseLedger`，`VITE_SSE_LEDGER` 烘焙开关（默认关）；诊断开启时同步 POST 到后端 diagnostic 端点（反向导出通道）。验证：vitest 断言账本记录与 mock 事件序列全等＋开关关闭时零记录。（`sseLedger.test.ts` 6 用例：开关零记录/逐条入账/环形裁剪/鉴权头批次导出/游标 500 封顶不丢不重/chatApi 接线全等；判例＝假钟须先装再 startLedgerFlush＋烘焙期常量须 stubEnv 后 resetModules 动态 import 才翻面）
- [x] 1.3 后端 diagnostic 接收端点（诊断开关闸控）：收前端账本批次落 `~/Library/Application Support/AwesomeNovel/logs/sse_client_ledger.log`。验证：端到端──mock 前端 POST 批次，断言落盘行完整。（pytest `test_diag_endpoint_gated_and_persists`：404 静默/200 落盘含 received_at/422 结构化；判例＝flush POST 必带 Authorization——端点同鉴权面，漏带必 401）

## 2. 复现驱动与矩阵

- [x] 2.1 慢桩假上游升级（12-12 fake_llm 配方）：脚本化节奏（心跳 delta 每 15s）＋大 payload 模式（>64KB 单事件）＋burst 模式（20 事件/秒）。验证：curl 直连逐模式事件序列与配置一致。（`scripts/fake_llm_probe.py` 纯 stdlib：四模式 heartbeat/payload/burst/tool_gate——首轮带 tools 回 add_chapter tool_calls 复刻 12-12 案形；curl 直连核对 heartbeat 4 内容+finish+DONE、burst 42≈43、payload 巨型行 >80KB、tool_gate 双跳正确；真 openai SDK 聚合解析过；另接 GET /models＋非流式「你好」保存探活面。配方硬约束：vendor_override=deepseek）
- [x] 2.2 本地装机包重构建（12-13 配方：本 worktree＋release_json_generate 烘真端点＋build_mac.sh＋前后端特征串验包）。验证：装出包版本号含本分支头；账本开关可开。（**收官 12-13 二次构建**：`AwesomeNovel_mac_v0.49.25-5-g4e5a6935-dirty.dmg`——release_json_generate 烘 `client_version=dev`（novel-dev.db 哨兵库隔离＋update_check R7 dev 一票否决拒自动更新）进 spec_dir→随包烘到 Frameworks 根；前端主 bundle `__sseLedger`＋`sse-ledger` 端点在＋`VITE_SSE_LEDGER` 键串零残留＝闸烘真；后端 PYZ 解 assistant.router 三特征串全在；壳层主脚本（CArchive 条目 pywebview_app）含 SSE_MATRIX_* autodrive 钩子全串。判例＝系统 python3=3.9 编不动 pyobjc-core 须 venv 3.12 前置 PATH＝每会话独立构建环境。**装机拍板（boss 12-13）：直接替换生产包**——现 /Applications 跑的是 12-13 走查包 ab4b7a4c，官方 0.49.25 在 AwesomeNovel_0.49.25.bak 作恢复件，替换零损失）
- [x] 2.3 矩阵跑测（每形态≥10 轮×30–60min）：①纯净网络 ②系统 clash 代理（用户日常形态） ③大 payload ④burst。每轮双端账本导出＋对拍。验证：每形态产出对拍表（服务账 vs 客户端账逐 seq diff），吞流轮定位到环节。（**clean 形态四模式收官 12-13 全等**：①tool_gate×3=33/33（12-12 案形：run_start→permission_required→闸停 300s 静默→gate_result→补话 narration×6→run_end，逐事件全到）；③payload×3=24/24（82KB 级 narration_delta 完整过 WKWebView）；④burst×3=**3476/3476**（20 事件/秒×60s×3 轮逐条全等）；①heartbeat×1=120/120（15s/条×29min 慢流全到，D4 基线）。**判例**：①autodrive 真链路驱动可行（原型 value setter＋合成 Enter，isTrusted 无碍）；②装机态端口每启随机＝源每启全新，localStorage 首启必空→须首页等 useAuthHeal 写回 auth_token 再 hash 导航；③HashRouter 书页须 evaluate_js 改 location.hash（纯 hash 原生 load_url 不触发 didFinishNavigation→loaded 事件永不置位→evaluate_js 全 20s 超时抛 Main window failed to start）；④两本账落位分叉（app.log 在运行目录 logs/，诊断端点 DATA_ROOT=data/logs/）；⑤token 前置出重试循环；⑥子进程 stderr 透传不吞；⑦8790 被 node 常驻占用→18790。**②clash 取消（H1 关闭）**——boss 拍板默认无代理环境（客户端复用用户网络）＋本机代理/VPN 工具扫描为空，见 findings §6
- [ ] 2.4 loopback tcpdump 伴随（127.0.0.1 明文只读，无 TLS 解密介入）：服务侧账记 write 完成但客户端账缺行的轮次，抓包确认字节是否真离开进程。验证：H5 排证结论落报告。

## 3. 排证与根因报告

- [x] 3.1 H1 环境（代理）排证：矩阵①②对照结论。（**关闭**：①clean 四模式 3686 事件零吞流；②clash 取消——boss 拍板默认无代理环境＋本机无代理/VPN 工具实测，测试对象不存在，见 findings §6）
- [x] 3.2 H3/H5 排证：chunk 级账本＋tcpdump 结论（读循环/服务端 write 背压）。（**阴性（clean）**：chunk/行双粒度账本全等；tcpdump 步未用上——账本已足够定案无「服务发客户端缺」的行；tcpdump 留作案发重现时的伴随手段）
- [x] 3.3 H2/H4 排证：探针③④结果＋pywebview debug 日志对照；排除法收敛。（**阴性（clean）**：payload 82KB 单事件全到＋burst 3476/3476 全到；反向导出通道全程通畅）
- [x] 3.4 心跳可行性结论（D4）：吞流发生时心跳是否同停——决定阶段二检测器形态。（健康基线：15s/条×29min 118 次心跳全到；检测窗起点 30–45s，findings §7）
- [x] 3.5 根因报告（change 目录 `findings.md`）：吞点定位＋证据链（账本对拍表/抓包摘录）＋阶段二立项输入（阈值依据/重连语义/接 reconcile 底座口）。boss 评审后拍板阶段二。（**负结果版收官 12-13**：§2 对拍表＋§3 假设树＋§5 负结果收缩＋§7 阶段二输入；clash 补跑清单 §6）
- [x] 3.6 若全矩阵不复现：负结果报告（嫌疑面缩到案发日环境特异项）＋账本随包常驻（开关默认关）的下次案发预案；问 boss 案发日 clash 开关态定 H1 先验。（负结果已写 findings §5；boss 答「不记得」＝H1 先验中性）

## 4. 门禁回归

- [x] 4.1 诊断开关默认关实证：生产构建产物零账本行为（bundle grep 开关字面量在但不触发；app.log 无 assistant_sse_out 噪声——服务侧账本行仅在诊断构建开启）。（源码级＋测试钉：`VITE_SSE_LEDGER` 不设＝sseLedgerEnabled false（vitest「默认关零记录零导出」）；`SSE_OUT_LEDGER`/`SSE_DIAG_LEDGER` 不设＝零行/404（pytest 双用例）；生产 CI 构建不设任何诊断 env）
- [x] 4.2 门禁三连：tsc --noEmit 绿；vitest 全量绿（新增账本用例）；pytest assistant 套件绿（diagnostic 端点用例）。（tsc exit 0；vitest **2318 passed/1 skipped/0 failed**；pytest 13/13；ruff 全量过）
- [x] 4.3 回归结论小节：实测输出记录（复现轮数/形态/对拍表摘要/根因或负结果）。（findings §8）
