# c-agent-client-sync 1.3 — 旧前端契约退役 / 改写清单

> 日期：2026-12-16（工作树 `c-agent-harness-v2`）。
> 范围：`client/frontend/src` 的助手对话前端契约，及其在 `assistant-chat-ui` / `assistant-visible-write` / `assistant-effects` / `writing-assistant` 主规格中的对应条款；后端与规格只在判断契约归属时引用。
> 结论先行（2026-12-16 晚更新）：**旧 v1 对话运行时已整体删除**——后端 `1c21bb06` 删除旧 `/chat`、`/stop`、`/session`、`/approve`、`/permission-tier`、`/undo`、`/messages/{id}/adopt`、`session_store` JSONL、旧 `write_gate`/旧 compact，前端 `e347ee7f` 删除 `Aui2Dock` 旧 SSE/mirror/旧协议/旧 chatApi/旧 flag（v2 现为**唯一且默认**路径），`adb7e048` 清理旧 fields-target 可见写回注册。以下「清单」是退役前快照，其「旧路径保留」描述已过期，保留作历史对照。
> **后续（2026-12-16 深夜更新）**：三项均已关闭——`adopt_artifact` 已实现（`b2169c46`）；三个面板 AI 采纳已迁服务端唯一写（简介 `b944ae27`、章纲补缺失 `a7587cc1`、文风 KB `8dd55dcd`）；`useAssistantFieldFill` 已只做可见呈现+草稿快照（移除 saveFields/record/串行与 `dockWriteBack`）；`client-sync 1.2` 以真实实现状态图集替代自造 HTML 原型（`c393d843`）。client-sync tasks 全部勾完。

## 状态记号

| 记号 | 含义 |
|---|---|
| v2 已改写 | 开关打开时只走新契约，且已有对应自动化测试 |
| 旧路径保留 | 旧实现仍在 `Aui2Dock` 旧分支 / `chatApi` / 旁路 hook 内（开关关闭时生效），尚待 4.1 / 5.3 删除 |
| 未实现 | 新契约的对应 UI 或命令还没落地（不能当作已迁移） |

## 清单

### 1. mirror refs（组件内业务镜像）

- 旧：`Aui2Dock` 内的 `mirrorRef`（`Aui2Dock.tsx:2778`）、`threadKeyRef`（`Aui2Dock.tsx:2469`，事件按可变 ref 落点），以及依赖它们的装载/回放路径。
- v2：`client/frontend/src/lib/assistantSync/` 的 store/reducer 是唯一业务状态；`syncV2Enabled` 分支在 `Aui2Dock.tsx:2997` 明确「旧镜像/旧装载不跑」，`4324` 不再落旧 mirror。消息渲染经 `useChatMessageBridge`（`Aui2Dock.tsx:2511`）。
- 测试：`assistantSync/reducer.test.ts`（36）、`assistantSyncEquivalence.test.ts`（live/replay/gap/lost 收敛到全等 store）、`Aui2DockSyncV2.test.tsx`（77，含默认开关关闭时旧路径不受影响）。
- 结论：v2 已改写；**旧路径保留**（4.1 / 5.3 待删）。

### 2. stop / thread 语义

- 旧：`stopAssistantRun(projectId, threadKey)` → `POST /novels/{id}/assistant/stop`（`chatApi.ts:202`）；`Aui2Dock.tsx:2667` 旧分支按线程停止。
- v2：`Aui2Dock.tsx:2660-2664` 走 `syncRuntime.cancelRun(runId)`；`assistantSyncManager.ts:902` 的 `cancelRun(runId)`；SSE 断开只 abort 订阅、不发 cancel（`assistantSyncTransport.ts:12`、`assistantSyncManager.ts:10`）；`Aui2Dock.tsx:4465` 后台 run 停止也传 runId。
- 测试：`assistantSyncManager.test.ts`（runId 命令、断线不发命令）、`assistantSyncTransport.test.ts`、`Aui2DockSyncV2.test.tsx`（「后台线程的停止不会触发旧的按线程 stop 端点」）。
- 结论：v2 已改写；**旧路径保留**。

### 3. 可见重放（前端再写一次）

- 旧：`Aui2Dock.tsx:4091-4119`「直接写工具成功后，命中可见页面则重放（服务端已写，前端再保存一次是幂等）」，并等待 `pendingVisibleWritesRef`。
- v2：写事件来自服务端 `writeEffects`（`Aui2Dock.tsx:2529-2553`），撤销走 `undo_effect`（`assistantSyncEffect.ts`，注释「不会调用撤销当前授权」）；前端不再以可见写入队列作为写路径。
- 测试：`assistantSyncEffect.test.ts`（按 effect_id + expected_version 幂等命令、冲突文案、撤销恢复）、`Aui2DockSyncV2.test.tsx` 的 effect 用例。
- 结论：v2 已改写；**旧路径保留**。注意：`useAssistantFieldFill.ts:293` 仍会 `saveFields`，与「服务端唯一写入、前端 SHALL NOT 再次字段保存」的新契约共存，属于 4.1 未完成项。

### 4. reconcile 卡补（到达性兜底补卡）

- 旧：`reconcileFromServer`（`Aui2Dock.tsx:2815`；`4188`、`4237`、`4273` 在 SSE 回调里补卡）。
- v2：snapshot + `(session_id, session_seq)` / `(scope_type, scope_id, scope_seq)` 游标；缺条/丢条触发 `snapshot_required` 重取而不是补卡（`assistantSyncEquivalence.test.ts` 的 gap / lost / snapshot_required 用例）。
- 测试：`assistantSyncEquivalence.test.ts`、`assistantSyncManager.test.ts`、`Aui2DockSyncV2.test.tsx`。
- 结论：v2 已改写；**旧路径保留**。

### 5. 旧 replay 映射（本地镜像重放 / 乐观消息身份）

- 旧：`Aui2Dock.tsx:2994-3035` 的本地镜像重放（`replay`、`threadUp`）。
- v2：`requestId → inboxId → runId → assistantMessageId` 由服务端收据映射（`Aui2Dock.tsx:2482-2485`、`2693-2709`；`assistantSyncSubmit.test.ts`、`assistantSyncManager.test.ts`）；重复提交复用同一 `requestId`/command id。
- 结论：v2 已改写；**旧路径保留**（旧本地重放仍在开关关闭时生效）。

### 6. 旧自动保存 / 字段级保存 / 串行

- 旧：`useAssistantFieldFill` 的 `saveFields`（`useAssistantFieldFill.ts:293`）、`chainRef` 串行；`Aui2Dock` 的 `streamSettingsField` / `streamChapterFields` / `streamVolumeFields`（`Aui2Dock.tsx:233-252`、`558-648`）。
- v2/4.2+ 已落的部分：覆盖前本地 dirty 快照（`localDraftSnapshots.ts`，仅内存/挂载期）+ 两个动作分离的 `DraftCoveragePrompt.tsx`；回执侧撤销走 `undo_effect`。测试：`draftCoveragePrompt.test.tsx`、`useAssistantFieldFill.test.tsx`、`assistantSyncEffect.test.ts`。
- 结论：**部分完成**。旧「可见填入后前端字段级保存」仍在新路径外存在；4.1「移除可见重放写、隐式二次保存、二次采纳重试」未完成。

### 7. 二次采纳重试

- 旧：`Aui2Dock.tsx:667`、`720` 对 `adoptAssistantMessage` 做 3 次退避重试；`chatApi.ts:164` 是旧采纳端点。
- v2：协议已定义 `adopt_artifact` 命令（`assistantSync/protocol.ts:1031`），但 `chatAdapter.test.ts:1353` 注明 3.4 下 artifacts 仍冻结、`adopt_artifact` deferred，UI 不暗示已采纳、不调用旧端点。
- 结论：**未实现**（3.4 未勾）；旧二次重试在旧路径仍在。不能勾 4.1。

### 8. 旧 `/new` 清线程文案与清屏语义

- 旧：`Aui2Dock.tsx:4146` 在旧 SSE `clear` 事件里「`/new`：服务端已清，前端同步清屏（命令与旧对话都不留）」。
- v2：`/new`、`/compact` 走 `/commands` 显式命令，回执只进 notice 不进消息历史（`Aui2Dock.tsx:3484-3507`、`3687-3689`）；`assistantSyncHistory.test.ts` 覆盖「`/new` 回执指向历史会话」「活跃/队列拒绝」「compact 前后规模」。
- 结论：v2 已改写；**旧路径保留**。

### 9. 旧 `prose_text` SHALL NOT 落库

- 旧：主规格曾写「`prose_text` … SHALL NOT 落库」；前端旧路径仍按请求 `page_state.prose_text` 发送（`Aui2Dock.tsx:3717`、`3870`）。
- 新契约（后端口径已在 `assistant-runtime` 主规格）：`prose_text` 只作为**待处理队列项**的提交快照存于 `agent_inbox.payload_json`，出队/移除/清空/删书/删号清除；不进提示词/消息/事件/摘要/日志/备份。协议已有 `has_prose_text` 影子字段（`assistantSync/protocol.ts:530-532`），队列测试 `assistantSyncQueue.test.ts` 覆盖快照编辑保留其它字段。
- 结论：**主规格已对拍**（2026-12-16 第三轮：`assistant-chat-ui`「页面态可携带屏上正文文本」等已按 client-sync delta MODIFIED）；旧 v1 路径仍发送 `page_state.prose_text`（见 4.1 残余）。

### 10. 旧计划断点续跑

- 旧：`openspec/specs/writing-assistant/spec.md:435` 仍有「计划卡恢复最近快照，未完成项仍可见，可从断点继续」；v2 约束见 `assistantSync/chatAdapter.ts:648`（「重新发起只是可编辑预填说明…绝不带自动续跑语义」）与 `chatAdapter.test.ts:1108-1114`（断言预填不含「从断点继续」）。
- 前端 v2：`Aui2Dock.tsx:1948` 的说明已改为「会新建一轮，不会从断点继续，也不会自动执行」。
- 结论：v2 已改写；**主规格已对拍**（2026-12-16 第三轮已落 client-sync 的 writing-assistant delta，旧「可从断点继续」已改为只读快照 + 手动重新发起）；旧路径是否仍可续跑未在本轮确认（打开开关才走 v2）。

### 11. 旧 `write_log` 撤销源

- 旧/后端：旧 router 工具路径与 `caps` 仍产出 `write_log`（`tools.py:634`、`681`、`tools_kb.py:323`、`385`、`caps/settings.py:615`）；`loop.py:757` 仍读它。注释多处声明「旧 router 路径仍走原 write_log」，与 v2 的 `agent_write_effects`（before/after/version、`undo_effect`）并存。
- 前端：`grep -rn write_log client/frontend/src` 无命中；前端撤销改走 `assistantSyncEffect.ts` 的 `undo_effect`。
- 结论：**前端已去旧源**；后端旧路径仍在（4.1 / 4.5 未完成）。不能把 `write_log` 当已彻底退役。

### 12. 「撤销当前授权」残留

- 全仓无该命令/入口：前端只出现在负向断言（`Aui2DockSyncV2.test.tsx:2805` `queryByText(/撤销当前授权…/)` 为 null）和说明注释（`assistantSyncEffect.ts:6`）；后端 `test_agent_approval_service.py:1109` 断言 `not hasattr(svc, "revoke_approval")`，`agent_approval_service.py` 注释声明不提供独立撤销当前授权的命令/事件。
- 结论：**已退役**（无正向实现残留；无须迁移旧入口）。

## 迁移测试清单（1.3）

### 本轮已跑（2026-12-16，工作树）

```text
cd client/frontend && npx vitest run src/lib/assistantSync
  → Test Files 15 passed (15) / Tests 183 passed (183)
cd client/frontend && npx vitest run src/__tests__/Aui2DockSyncV2.test.tsx
  → Test Files 1 passed (1) / Tests 77 passed (77)
cd client/backend && python -m pytest -q \
  tests/test_agent_sync_api.py tests/test_agent_sync_commands.py \
  tests/test_agent_sync_events.py tests/test_agent_sync_transient.py \
  tests/test_agent_policy_cross_change_contract.py \
  tests/test_agent_context_source_service.py \
  tests/test_kb_book_sync.py tests/test_kb_baseline_sync.py
  → 97 passed
```

### 逐项对应

| 项 | 主要迁移测试（文件） |
|---|---|
| mirror refs / replay 映射 | `assistantSync/reducer.test.ts`、`assistantSyncEquivalence.test.ts`、`Aui2DockSyncV2.test.tsx`、`assistantSyncManager.test.ts` |
| stop / thread 语义、后台 run | `assistantSyncManager.test.ts`、`assistantSyncTransport.test.ts`、`Aui2DockSyncV2.test.tsx` |
| 可见重放 / effect 撤销 | `assistantSyncEffect.test.ts`、`Aui2DockSyncV2.test.tsx`；后端 `test_agent_write_effect_runtime.py`、`test_agent_write_effect_service.py` |
| reconcile / 卡补 | `assistantSyncEquivalence.test.ts`（gap/lost/snapshot_required）、`assistantSyncManager.test.ts` |
| 旧自动保存 / 串行 / 覆盖两动作 | `assistantSyncEffect.test.ts`、`useAssistantFieldFill.test.tsx`、`draftCoveragePrompt.test.tsx` |
| 二次采纳重试 | 待办：3.4 产物卡接入；旧网 `chatApi.test.ts` 尚不覆盖新 `adopt_artifact` UI |
| `/new` / `/compact` / 历史 | `assistantSyncHistory.test.ts`、`Aui2DockSyncV2.test.tsx` |
| `prose_text` 队列快照 | `assistantSyncQueue.test.ts`；后端需补对应队列快照生命周期测试（见 runtime 4.2/5.1 残余） |
| 计划卡断点续跑 | `assistantSync/chatAdapter.test.ts`（重新发起预填不含自动续跑）、`Aui2DockSyncV2.test.tsx` |
| `write_log` / 撤销授权 | `assistantSyncEffect.test.ts`（不借撤销授权）、`test_agent_approval_service.py`（无 revoke） |

### 尚未覆盖 / 待办（不得勾）

- e2e 6.1、6.2、6.3、6.4、6.5、6.6 均未勾（`tasks.md` 5.2 回归 parity 矩阵、6.x 专项仍是未完成）。
- 4.1（删旧可见重放/二次保存/二次采纳重试）、5.3（删旧停止/旧流式/旧自动保存/旧镜像并 grep 零残留）未完成。
- `c-agent-client-sync` 主规格 delta 已落（2026-12-16 第三轮）；v2 的 UI 仍尚未接 `adopt_artifact`。
- 本轮没有真机/截图/手动 flag 演练；仅有上述自动化测试与默认关闭用例。

## grep 复现（2026-12-16）

```bash
grep -nE 'mirrorRef|threadKeyRef' client/frontend/src/components/novel/chat/Aui2Dock.tsx
grep -nE 'stopAssistantRun|assistant/stop|cancelRun' client/frontend/src/components/novel/chat/Aui2Dock.tsx client/frontend/src/lib/chatApi.ts
grep -nE 'write_log' client/frontend/src client/backend --include='*.ts' --include='*.tsx' --include='*.py'
grep -nE '从断点继续|继续未完成|撤销当前授权' client/frontend/src client/backend --include='*.ts' --include='*.tsx' --include='*.py'
grep -n 'prose_text' client/frontend/src/lib/assistantSync/protocol.ts client/frontend/src/components/novel/chat/Aui2Dock.tsx
```

结果摘要：`write_log` 仅在后端旧路径 + 注释命中；`撤销当前授权` 仅负向断言/注释；`从断点继续` 仅出现在禁用语/否定文案（`Aui2Dock.tsx:1948`、测试）；`mirrorRef` / `reconcileFromServer` / `stopAssistantRun` 等旧实现在 `Aui2Dock.tsx` 旧分支或 `chatApi.ts` 中仍在。
