# Tasks: c-agent-sse-stall-selfheal

## 1. 服务端：停车期心跳

- [x] 1.1 `assistant/router.py` SSE 出口心跳泵：队列消费循环静默超 15s 下发 `: ping` 注释行（抽 `_heartbeat_sse` 生成器；覆盖停车/长思考全静默段，不进业务事件流不落库）。验证：`_heartbeat_sse` 单测时序钉（停车静默期 ping 夹在 permission_required 与 gate_result 之间）；真机 `curl -N` 观察留走查。
- [x] 1.2 pytest：心跳时序 3 用例（空闲即 ping／事件透传后静默仍 ping／停车静默期 ping 位置正确）。验证：`pytest tests/test_assistant_sse_heartbeat.py` 3/3 绿。

## 2. 前端：停滞检测

- [x] 2.1 `chatApi.ts` 读循环活动追踪：每次 `reader.read()` 返回即刷新 `lastActivity`；`:` 开头行（心跳）记账本 `detail:"ping"` 且不进业务事件。验证：vitest 心跳保活用例——每 20s `: ping` 的流 100s 不判停滞且 onEvent 零调用。
- [x] 2.2 停滞判定：watchdog（5s 节拍）检查 40s 无活动窗（`STALL_WINDOW_MS` 常量）→ abort 读流 → `onStall` 回调；`stallFired` 提升函数作用域供 .catch 区分。验证：vitest 3 用例（40s 判停滞恰好一次／心跳保活不误判／主动停止不触发）＋变异验证（窗改 60s 首例必红）。
- [x] 2.3 用户主动停止不误判：abort 来源以 `stallFired` 区分（用户 stop 静默，停滞触发 onStall）。验证：vitest「用户主动停止不触发 onStall」用例绿。

## 3. 前端：自愈拉平（复用 #1199 底座）

- [x] 3.1 `Aui2Dock.tsx` 接 onStall：过程卡进度行翻「同步中」（ProcBuf.syncing，info 语气零新组件）＋会话层拉平（reconcileFromServer 每拍补齐）＋有界轮询（5s×24=120s）。验证：Aui2Dock 集成用例——停滞瞬间「同步中」可见、拉平读到终态后收口消失。
- [x] 3.2 有界轮询超限出口：超限落 errorCard「同步超时——重新打开本线程即可看到最新内容」（可操作出口＝重开线程，零新卡型；不重发消息）。验证：代码路径实现＋真机走查（5.2 断网场景覆盖超时分支）。
- [x] 3.3 拉平幂等：复用 #1199 三键去重（entry id＋gateId＋cardId 锚），重复 reconcile 不产生重复卡片。验证：由既有协议去重用例覆盖＋走查复核。

## 4. 账本联动与观测

- [x] 4.1 客户端账本记 ping 与 stall 事件（`VITE_SSE_LEDGER` 开时；detail=ping/stall 与服务侧对拍可读）。验证：实现入读循环（ledgerRecord），既有 sseLedger 6 用例全绿（开关关零记录口径不变）。

## 5. 门禁与走查

- [x] 5.1 门禁三连：`tsc --noEmit` exit 0；vitest 全量 **2332 passed/1 skipped/0 failed**（新增 chatApiStall 3＋Aui2Dock stall 1）；pytest 心跳 3/3＋账本/闸契约 7/7；ruff CI 口径（--extend-select F811,F821,F841）过。验证：命令输出记录。
- [x] 5.2 真机走查（v0.49.28 装机 12-14）：**①停车期无误提示 ✔ 实锤**——授权卡停车等待期间整轮流 129s 全程不断（app.log：`POST /assistant/chat 200 129343ms`，若 40s 检测误判客户端会在 40s abort 提前断流），批复后正常收口；心跳 15s 保活生效。**②断网自愈真机未验**（boss 拍板「不用验真断网」）——该分支由 chatApi 单测（假钟 40s 判停滞）＋Aui2Dock 集成用例（停滞→同步中→拉平收口＋挂起拉取 5s 超时＋120s 上限落卡）覆盖。
