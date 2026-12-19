# AI Agent Harness v2 — 归档前检查清单

> 日期：2026-12-16（第三轮）；分支：`c-agent-harness-v2`。
> 对应任务：`c-agent-client-sync` 5.5（归档前清理受影响的旧 capability Purpose 占位与旧术语，完成实现侧 ADJUSTMENTS 登记与最终文档对拍）。
> 结论：**主规格 delta 已全部落地**（含 `assistant-client-sync` 新增 capability 与全部 ADDED/MODIFIED/REMOVED），旧术语与 Purpose 占位已清理，ADJUSTMENTS 已登记；`openspec validate` 五个 change 均 valid、`--specs` 90 passed / 0 failed。**但整批 change 尚不能 archive**：实现侧仍有未勾任务（尤其 runtime 旧 JSONL/决策文件运行路径仍在，与 `SQLite 是唯一业务存储` 等主规格尚未全等）与真机/截图/e2e 专项残余。本文件不执行 archive，也不改 tasks 勾选。
>
> 5.5 的“文档 / 规格收尾”部分**已完成，可勾 5.5**；这把 5.5 当作文档验收，不等于归档总闸通过（见 §6）。

## 1. 主规格 delta 对拍状态

| change | 主规格落地 | 校验 |
|---|---|---|
| `c-agent-context-compaction` | 全部 delta 已落（`assistant-context` 新增 6 条、`writing-assistant` 移除「会话存储与 compact」） | valid |
| `c-agent-policy-approval` | 全部 delta 已落（`assistant-policy` 新增 4 条、`assistant-tools` 新增/改写、`assistant-chat-ui` 书级选择器、`writing-assistant` 档位门控与旧授权退役） | valid |
| `c-agent-kb-memory` | 全部 delta 已落（`knowledge-retrieval` 新增 3 条、`knowledge-base` 同步、`knowledge-baseline` 版本保护、`assistant-memory` / `assistant-decision-archive` / `writing-assistant` 旧要求退役与新增） | valid |
| `c-agent-runtime-sqlite` | 全部 delta 已落：新增 `assistant-runtime`（13 条）与 `assistant-storage`（10 条）；`assistant-session-files` 4 条 REMOVED → 主 spec 删除（整 capability 退役）；`assistant-decision-archive` 改为 SQLite 契约；`backup-restore` / `db-generation` / `novel-delete` / `frontend-auth-heal` / `writing-assistant` 更新 | valid |
| `c-agent-client-sync` | **本轮补齐**：新建 `assistant-client-sync`（13 条 ADDED）；`assistant-chat-ui` +5 / ~5 / -4；`assistant-effects` +1 / ~1 / -1；`assistant-visible-write` +4 / -8；`writing-assistant` ~3 / -2。全部 ADDED/MODIFIED/REMOVED 已应用 | valid |

脚本逐字核对（2026-12-16 第三轮）：

```text
c-agent-runtime-sqlite: add=36 mod=3 rem=6 | missing=1（assistant-session-files 主 spec 已按整 capability 退役删除，为预期） diff=0 removed-still=0
c-agent-client-sync:   add=23 mod=9 rem=15 | missing=0 diff=0 removed-still=0
c-agent-context-compaction: add=6 mod=0 rem=1 | missing=0 diff=0 removed-still=0
c-agent-policy-approval: add=6 mod=6 rem=2 | missing=0 diff=0 removed-still=0
c-agent-kb-memory: add=14 mod=1 rem=5 | missing=0 diff=0 removed-still=0
```

## 2. Purpose 占位与旧术语清理（本轮）

- `assistant-chat-ui`、`assistant-memory`、`assistant-effects` 的 `TBD - created by archiving change … Update Purpose after archive.` 已在上轮替换为实际 Purpose。
- 本轮再更新 `assistant-visible-write` 的旧 Purpose（原文描述「字段级自动保存 / 可见填入 / 不可见回退」），改为 **服务端唯一写入 + 可见呈现 + 本地草稿快照 / 非阻塞提示 + 服务端 effect 版本保护撤销** 的口径。
- `assistant-client-sync` 新主 spec 的 Purpose 来自 change delta，已写入。
- 受影响 capability 中已无 Purpose 占位：`assistant-chat-ui` / `assistant-client-sync` / `assistant-effects` / `assistant-visible-write` / `assistant-memory` / `assistant-decision-archive` / `assistant-context` / `assistant-policy` / `assistant-runtime` / `assistant-storage` / `writing-assistant` / `assistant-tools` / `knowledge-*`。
- 旧条款清除（client-sync delta 落地后）：主规格中不再有「停止与打断（openwriter/coding agent 必备）」「对话前端以 @agentscope-ai/chat 定版」「换前端功能契约保持」「流式事件契约与生成中态」「采纳与直接写的可见填入」「写操作 Effect 系统」「可见填入与自动保存」「字段级保存与串行」「直接写工具的重放门禁」等旧 requirement 名（「任务计划卡呈现与恢复」为 MODIFIED 后保名的新语义）。`prose_text SHALL NOT 落库` 已改为「仅待处理队列项提交快照可落库」；「每本书一个会话」「可从断点继续」旧 prose 已改写。
- 允许保留的命中：`@agentscope-ai/chat`（新 requirement「助手对话以 ChatAnywhere 渲染、store 为事实源」把 ChatAnywhere 限定为消息渲染层）、`write_log 不再作为撤销源`（负向场景）、`撤销当前授权`（负向断言）。
- 仍属实现层的旧词（不是主规格条款）：后端旧 router/caps 的 `write_log`、旧 `session_store` / 决策文件路径（见 §5.1）；前端旧分支的 mirror / stop / reconcile / 重放（见 §5.2）。

## 3. ADJUSTMENTS 登记确认

`docs/design-c/prototypes/ADJUSTMENTS.md:2446` 已有
`2026-12-16 · 写作助手 Harness v2（c-agent-runtime-sqlite / c-agent-client-sync / c-agent-context-compaction / c-agent-policy-approval / c-agent-kb-memory）`，内容确认如下：

- 显式登记对 `docs/ux/design-language.html:341`「AI 覆盖已有内容必须 confirm」的**非阻塞提示 + 撤销**特例，以及两个动作的边界（本地草稿仅内存/仅挂载期；服务端撤销走 `undo_effect` 版本保护）；
- 登记新状态（队列四态、历史只读、审批 superseded、记忆确认六态、账号清理、计划重新发起）复用既有 notice/pill/err 词表，不新增视觉体系；
- 说明本批无新增助手对话框原型、不在 `design:check` parity 像素矩阵，原型更新/真机截图是残余；
- 共享段零改动。

**1.2 原型残余**：`docs/design-c/drafts/` 下没有可更新的助手对话框 HTML 原型（`ai-novel-c端-写作助手对话框-原型.html` 不在仓）；本轮补了状态/文案目录 `docs/design-c/drafts/ai-novel-c端-写作助手对话-状态原型.md`（见 §8），但未新增/重画 HTML 原型，也未产出截图；1.2 的「原型先行」验收仍不成立（详见 §8）。

## 4. 本轮验证（standard）

```text
openspec validate c-agent-context-compaction   → Change 'c-agent-context-compaction' is valid
openspec validate c-agent-policy-approval      → Change 'c-agent-policy-approval' is valid
openspec validate c-agent-kb-memory            → Change 'c-agent-kb-memory' is valid
openspec validate c-agent-runtime-sqlite       → Change 'c-agent-runtime-sqlite' is valid
openspec validate c-agent-client-sync          → Change 'c-agent-client-sync' is valid
openspec validate --specs                      → Totals: 90 passed, 0 failed (90 items)
```

（标准模式无 failed；`--strict` 因既有长文本 warning 汇总仍非 0。）
此前实际跑过的自动化（2026-12-16）：前端 `assistantSync` 15 files / 183 tests、`Aui2DockSyncV2.test.tsx` 77 tests；后端 sync/cross 8 文件 97 passed。

## 5. 实现残余（不要连带勾）

### 5.1 runtime-sqlite

未勾任务：**1.2、1.4、4.1、4.3、4.5**（以及 5.x 验收）。

- `client/backend/main.py` 启动仍在调用 `migrate_db_sessions()` 与 `migrate_book_decisions()`；
- `assistant/router.py` 仍 import/调用 `session_store`（旧 JSONL）；旧路由 `/api/novels/{project_id}/assistant/chat`、`/assistant/session` 仍注册，`test_agent_sync_api.py::test_new_router_registered_old_route_kept_and_real_auth_required` 明确断言「旧对话路由原样保留（未改旧 router）」；
- `assistant/memory.py` 仍 `_read_decisions` / `_write_decisions` 读写 `DATA_ROOT/decisions/<novel_id>.jsonl`（`list_decisions`、`add_decision` 仍走文件）；
- 因此已落主规格的 `assistant-storage`「SQLite 是唯一业务存储」、`assistant-session-files` 整 spec 退役、`assistant-decision-archive` SQLite 契约，**与当前实现尚未全等**（1.2/4.1/4.5 完成前不能宣称实现已对齐）；
- 旧 `write_log` 仍出现在后端旧 router/caps 路径（`tools.py:634/681`、`tools_kb.py:323/385`、`caps/settings.py:615`、`loop.py:757` 等）；前端 `write_log` 已无。

### 5.2 client-sync

未勾任务：**1.2、2.3、3.4、4.1、4.3、5.2、5.3、5.5、6.1–6.6**（1.3、5.4 已由 lead 勾）。其中：

- 1.3 清单已建（`openspec/changes/c-agent-client-sync/retirement-checklist.md`），但清单本身注明 `adopt_artifact` deferred（`chatAdapter.test.ts:1353`）、旧 `useAssistantFieldFill.ts:293` 仍 `saveFields`、旧 mirror/stop/reconcile/replay 仍在默认关闭的旧分支；**清单文件完成 ≠ 退役完成**；
- 1.2 原型未更新/无截图（见 §3）；
- 2.3 命令入口对齐、3.4 产物卡/授权卡服务端驱动、4.1 删旧可见重放/二次保存/二次采纳重试、4.3 冲突矩阵、5.2 parity、5.3 删旧代码 grep 清零、6.x e2e/性能/IME/账号清理仍待办。

### 5.3 验证 / 手工残余

- 未做真机手动切换 `assistantSyncV2` 的灰度演练，未做截图/真机走查；`c-agent-client-sync` 5.2 的 parity 矩阵、6.x 专项均未勾。
- 本轮未改代码/tests，也未重跑测试（复用上轮结果）。

## 6. 归档检查清单（归档总闸尚未通过）

- [x] 五个 change 的主规格 delta 已全部对拍（含 `assistant-client-sync`；runtime `assistant-session-files` 已按 4 条 REMOVED 整 spec 退役删除）。
- [x] 受影响 Purpose 占位与旧术语已清理（§2）；ADJUSTMENTS 已登记（§3）。
- [x] `openspec validate` 五个 change 均为 valid；`--specs` 90 passed / 0 failed。
- [ ] 五个 change 的全部 tasks 已勾（runtime 1.2/1.4/4.1/4.3/4.5、client-sync 1.2/2.3/3.4/4.1/4.3/5.2/5.3/6.x 仍未勾；5.5 可勾见 §7）。
- [ ] runtime 1.2/4.1/4.5 摘除旧 JSONL/决策文件运行路径，使「SQLite 是唯一业务存储」、`assistant-session-files` 退役、决策 SQLite 契约与实现一致。
- [ ] 真机灰度/截图/走查（1.2 原型）与 e2e 专项（若归档门要求）。
- [ ] 最后才由 lead 执行 `openspec archive`（本文件不执行，也未改 tasks 勾选）。

## 7. 是否可勾 5.5

**规格/文档侧可勾**：5.5 列的「清理旧 Purpose 占位与旧术语 + ADJUSTMENTS 登记 + 最终文档对拍」均已做完并有 §1–§4 证据；`assistant-client-sync` 主规格 delta 已落地、`--specs` 90/0。建议 lead 勾 `c-agent-client-sync 5.5`，但**不要因此认为整批可 archive**：归档总闸仍被 §5 的实现残余与 §6 的未勾项挡住。

其余可勾性不变：上轮已勾的 `c-agent-context-compaction` 3.3、`c-agent-policy-approval` 1.5/3.3/3.4、`c-agent-kb-memory` 4.3、`c-agent-runtime-sqlite` 4.4 保持已勾；`c-agent-runtime-sqlite` 4.2 已由 lead 勾（其实现残余 1.2/1.4/4.1/4.5 仍在）。`c-agent-client-sync` 1.3、5.4 已勾。

## 8. 附加：1.2 状态原型文档（本轮补充，非完整原型）

新增 `docs/design-c/drafts/ai-novel-c端-写作助手对话-状态原型.md`，把 1.2 要覆盖的状态/文案收成状态目录：队列四态与继续（固定文案、逐条/批量、暂停继承、队列满）、审批 `superseded` 旧卡只读与新卡追加、记忆确认/敏感画像提案六态（含修改后确认）、计划卡终态与「重新发起」、历史会话只读/继续/清空、非阻塞覆盖提示两个动作、账号清理页 vs 普通登录过期。ADJUSTMENTS 的「与原型关系」已指向该文档。

**它只是文档，不是可交互 HTML 原型**：仓内没有助手对话框 HTML 原型，也未补截图/真机走查。`c-agent-client-sync` 1.2 仍需 lead 决定是否接受「状态文档」作为本轮证明；按任务字面（更新原型 + 截图对照）**1.2 仍不应勾**。

## 9. v2 默认开启尝试与撤回（parity 缺口记录）

曾把 `Aui2Dock` 的 v2 同步默认从 off 切为 on（`f6e08752`，前后端 CI 双绿、全量 vitest 2690 passed、隔离 e2e 46 passed），随后按共享卡面/宿主回调审计发现 v2 对旧路径的缺口，已 `git revert f6e08752`（`dd52d53a`）恢复 opt-in（`assistantSyncV2` prop / `VITE_ASSISTANT_SYNC_V2=1`）。切默认前需先补：

1. `writeEffectRefreshDomain`（`client/frontend/src/lib/assistantSync/assistantSyncEffect.ts`）只映射 `volume` / `kb_entry`；`chapter` / `setting` 的写 effect 已产出但不触发 `onEffects` 按域刷新。
2. 新 runtime 的 `AgentLoopExecutor` 未发出 `navigate` / `point_page_field` 的 `effect` 事件（仅旧 router 的 `_consume` 产出，v2 前端也未消费），v2 下这两个工具导航/聚焦静默失效。
3. `hostNotice`（正文生成失败回灌 dock 错误卡）在 v2 分支 `if (syncV2Enabled) return`，v2 无对等呈现。
4. `adopt_artifact` 仍 deferred（产物卡在 v2 只读）。

另：本轮删除了 `chatApi.ts` 中 3 个已无调用方的 legacy helper（`resetAssistantSession`、`loadWriterProfile`、`formatWan`）及对应旧单测。

### 9.1 后续：parity 1–3 已补并重新默认开启

- `14c7ac37`：`writeEffectRefreshDomain`/标签补 `chapter→chapters`、`setting→settings`；v2 `hostNotice` 本地 `role="alert"` 通知（`aui2-host-notice`，可关闭、不写 store/队列）；新 runtime 成功工具步在 `_on_step_end` 发 `assistant.effect` 瞬态帧（仅非 runtime write-effect 工具；`payload={action,domain,target?,description}`，不落库、不占 durable seq）；v2 reducer 新增 `uiEffects`（按 seq 排序、cap 64、重复帧 no-op），Aui2Dock 首次挂载只 seed 不重放、之后每个新帧调一次 `onEffect`。
- `6d27bf33`：重新应用默认开启 v2（`assistantSyncV2 ?? env !== "0"`），旧 v1 行为测试显式 stub env=0；不设 env 全量 vitest `2692 passed / 1 skipped`，`tsc` 通过，隔离 e2e 46 passed。
- 仍未补：`adopt_artifact` still deferred（v2 产物卡只读）。因此默认开启是在「产物采纳只读」前提下进行；若产品要求 v2 默认可采纳产物，需先实现该命令。

## 10. 当前任务状态快照（最近一轮，基于各 change tasks.md）

| change | 已完成/总数 | 剩余任务 |
|---|---|---|
| c-agent-runtime-sqlite | 36/40 | 1.2、1.4、4.1、4.5 |
| c-agent-client-sync | 32/37 | 1.2、2.3、4.1、4.3、5.3 |
| c-agent-context-compaction | 14/16 | 3.1、3.2 |
| c-agent-policy-approval | 19/21 | 1.2、1.4 |
| c-agent-kb-memory | 21/22 | 4.1 |

- 已勾选要点（相对 §5/§6 的旧快照）：runtime 4.3；client-sync 3.4/5.2/6.1/6.2/6.4/6.5/6.6/6.3/5.5；policy 4.2；kb-memory 5.2/5.4；runtime 5.1–5.4/5.6；policy 2.3；runtime 2.5。
- 决策档案已切 SQLite：`book_decisions` 唯一运行时存储（含 `disabled_at`）；旧 `decisions/*.jsonl` 仅由启动迁移读取并幂等导入，成功后改名为 `.jsonl.migrated`；`main.py` 的 `migrate_book_decisions()` 调用现走新迁移（`assistant/decision_migration.py`）。因此 runtime 1.2/4.1 中「decisions JSONL 运行时读写」部分已完成；剩余的旧 `assistant_sessions/assistant_messages`/`session_store` JSONL 仍在旧 router 回退路径中。
- v2 同步默认开启（`assistantSyncV2 ?? env !== "0"`，`6d27bf33`）；v2 parity 缺口 1–3 已补（`14c7ac37`）；`adopt_artifact` 仍 deferred（runtime 1.4 / client-sync 2.3/4.3 的唯一阻塞）。
- 最新 CI（`6d27bf33`）：前端 `check` pass（5m55s），后端 `test` pass（16m7s）；`git status` 干净。

## 11. 旧 v1 运行时整体退役后状态（最终快照）

- 后端退役 `1c21bb06`：`assistant/router.py` 2019→433 行；删除旧 v1 对话端点（`/chat`、`/stop`、`/session`、`/session/reset`、`/approve`、`/permission-tier`、`/undo`、`/messages/{card_id}/adopt`）、`session_store.py`、旧 `write_log` 撤销源、旧 `write_gate`、旧 `compact`/`boundary_index`/`AgentLoop.auto_compact`；保留 `/capabilities`、persona/profile/memory/writing-context/diagnostics 与只读迁移读取。相关旧测试文件删除/改写。本地全量后端 `pytest tests/ -q --timeout=30 -m 'not perf'`：**4289 passed / 322 skipped / 2 deselected**；ruff 通过。
- 前端退役 `e347ee7f` + `adb7e048`：删除 `Aui2Dock` 旧 SSE/mirror/stop/approveGate/旧协议翻译/旧产物采纳回调/旧 `chatApi` 函数/旧 flag（`assistantSyncV2`、`VITE_ASSISTANT_SYNC_V2`）与旧测试；清理 7 个表单的旧 fields-target 可见写回注册与 dead handle。**v2 是唯一且默认路径**。前端全量 vitest：`2578 passed / 1 skipped`（217 files）；`tsc --noEmit`、`design:lint` 通过；隔离 e2e（重建最新后端镜像 + env 脚本自动重启后）`46 passed`。
- 已生效默认：`Aui2Dock` 只走 v2（无回退开关）。重启后旧数据只读迁移（`agent_importer`、`migrate_book_decisions`）保留。
- 任务快照：runtime `39/40`（剩 1.4 `adopt_artifact`）；client-sync `32/37`（剩 1.2、2.3、4.1、4.3、5.3）；context `16/16`；policy `21/21`；kb-memory `21/22`（剩 4.1）。
- 剩余具体项：
  1. `adopt_artifact` 仍 deferred：new runtime 只持久化 plan_snapshot（read_only）与导入历史 artifact；`tool.artifact`（text/report/pick）不落 `agent_artifacts`，v2 产物卡只读。阻塞 runtime 1.4、client-sync 2.3/4.3。
  2. 前端 `useAssistantFieldFill.applyPatchVisible→runApply→saveFields` 仍被三个面板动作使用（文风 KB 采纳、章纲「补缺失」、简介 AI 卡采纳）→ client-sync 4.1/5.3 不整项勾。
  3. client-sync 1.2、kb-memory 4.1 的可交互 HTML 原型未做（仅有状态文档与设计评审/截图）。
- CI（`adb7e048`）：前端 `check` 通过（4m30s），后端 `test` 见 `gh pr checks 1214`（pending→pass 以 CI 为准）。

## 12. adopt_artifact 已实现（`b2169c46`）之后的最终任务状态

- 新增 `assistant/agent_artifact_service.py`：工具产物 `tool.artifact` 落 `agent_artifacts`（id=uuid5(run+cardId)），世界草案 text → `draft`（可采纳），report/pick 等 → `read_only`；snapshot 读时服务端计算 `stale`/`adoptable`；`target_key=world.<field>`、`target_version` 记录生成时版本、`origin=runtime`。
- `agent_command_service._handle_adopt_artifact` 替换 deferred：payload `{artifact_id, expected_target_version?}`；命令 id 由前端稳定派生（同 id 幂等重放，不同 id 再采纳已 adopted → 409 `artifact_already_adopted`）；404/409/维护 fence 语义齐备。
- 采纳同事务/SAVEPOINT：`write_settings_field_with_effect`（世界字段 + `agent_write_effects` + `write.effect` 事件 + 版本推进）→ artifact 条件 UPDATE draft→adopted → 追加 `tool.artifact` 事件；回执含 `outcome:"adopted"`、`version_changed/stale`、`before/after`、`effect_id(s)`；版本变化**允许 + 提示 + 保留撤销**（不拒绝）。撤销走既有 `undo_effect`，撤销后 artifact 仍 adopted。
- 前端 `assistantSyncArtifact.ts` 稳定命令 id；`chatAdapter`/`Aui2Dock` 按服务端 status 渲染采纳按钮/版本提示/409 文案，`allowArtifactActions` 仅开放 draft 可采纳产物；plan_snapshot/旧导入卡仍只读。不调用任何旧端点、不二次写。
- 测试：后端全量 `4295 passed / 322 skipped / 2 deselected`（新增 `tests/test_agent_adopt_artifact.py` 等）；前端 `218 files / 2585 passed / 1 skipped`，`tsc` 通过，`design:lint` 通过；重建镜像后 e2e `46 passed`；`ruff` 通过。
- 已勾：runtime **1.4**（runtime 现 40/40）、client-sync **2.3**、**4.3**（client-sync 34/37）。
- 边界/残余风险：仅世界草案 text（非空结构化条目）可采纳，report/pick/畸形 draft 为 read_only；撤销不把 artifact 翻回 draft；snapshot 逐 artifact 读当前设定版本（有界 N+1，上限 100）；未新增 adopt 专属浏览器 e2e（后端 command/HTTP、executor、前端单测/组件测试覆盖，既有 46 e2e 全绿）。
- 剩余 4 项：client-sync 1.2、4.1、5.3；kb-memory 4.1。共 132/136。

### 12.1 最终验证（`c86a9c2e`）

- CI：前端 `check` 通过（6m26s），后端 `test` 通过（13m48s）。
- 期间修复 CI 稳定性两处：`907eab45`（`test_agent_loop_executor.py` 的写工具审批场景等 `assistant.gate` 事件落库后再断言——approval 行先于 gate 事件提交导致竞态）；`cb982829`（`NovelWorkspace.test.tsx` 默认落写作视图渲染测试在 coverage 下 5s 超时，放宽到 20s）。
- `c86a9c2e`：`assistant-sync-v2-env.sh` `down()` 的 `${CONTAINER}`/`${DATA_ROOT}` 加花括号（macOS bash 3.2 全角标点紧邻变量名报 unbound）；`up` 仍为「首启后自动重启一次隔离容器」；验证后已 `down` 隔离栈（容器+vite 停止，数据目录保留，gitignored）。
- 工作区干净；PR #1214 Draft、`mergeable=MERGEABLE`、`mergeStateStatus=CLEAN`。

## 13. 可交互原型补齐（client-sync 1.2 / kb-memory 4.1）

- 新增两份自包含可交互 HTML 原型（内联 CSS + 原生 JS，`file://` 可开）：
  - `docs/design-c/prototypes/ai-novel-c端-写作助手对话-原型.html`（7 场景：队列四态/编辑/移除/暂停/逐条继续/全部继续；审批 superseded 旧卡只读+新卡追加；记忆确认/敏感画像提案六态与修改后确认；计划终态+「重新发起」只预填；历史分页/当前标记/只读/继续/清空；覆盖提示两动作分离+冲突；账号清理 pending/failed/done 与普通登录过期）
  - `docs/design-c/prototypes/ai-novel-c端-知识库记忆-原型.html`（书级知识同步入口/六组差异/冲突 keep_local|adopt_source|save_as_new 三选一/回执、官方不可见提示与来源不再提供、写作记忆分组/停用/恢复/删除/按组清空、记忆确认/敏感画像提案、画像状态/暂停/清空/水位/5 分区）
- 对照说明：`docs/design-c/drafts/ai-novel-c端-助手与知识库-v2原型对照.md`（逐项状态→原型交互→对应真实实现截图、已知差异）；18 张原型截图 `docs/arc/captures/agent-harness-v2/proto-*.png`。
- `docs/design-c/prototypes/ADJUSTMENTS.md` 末尾新增 2026-12-16 条目（覆盖规则、与真实实现截图的关系、已知偏差、未纳入状态）。
- `client/frontend/scripts/design-vocab.mjs` strictGlobs 加入这两份原型；`node scripts/design-lint.mjs` → exit 0（严格扫描 32 文件，无违规；未新增豁免）。
- 已勾：client-sync **1.2**、kb-memory **4.1**。任务总数更新为 runtime 40/40、client-sync 35/37、context 16/16、policy 21/21、kb-memory 22/22 → **134/136**。
- 已知残留（非阻塞）：原型非 `design:check` parity 基线；部分状态（队列满、按 run 停止、审批 expired/cancelled、`/new` `/compact` 回执等）在对照 §1.3/§9 列为未纳入本轮原型；原型数据为本地模拟、dock 宽 426/286 与实现约 350 有偏差（ADJUSTMENTS 已登记）。
- 仅剩 client-sync **4.1 / 5.3**（`useAssistantFieldFill.applyPatchVisible→saveFields` 仍被三个面板 AI 动作使用）。

## 14. 原型以真实实现为准（替代自包含 HTML 原型）

- 用户评审指出：上一轮两份自包含 HTML 原型（`docs/design-c/prototypes/ai-novel-c端-写作助手对话-原型.html`、`ai-novel-c端-知识库记忆-原型.html`）是另画壳的设计稿，且不能以 docs HTML 原型为准——**以实际代码设计和布局为准**。
- 已撤回：上述两份 HTML、`docs/design-c/drafts/ai-novel-c端-助手与知识库-v2原型对照.md`、18 张 `proto-*.png` 删除；`design-vocab.mjs` strictGlobs 恢复为原 30 文件；`ADJUSTMENTS.md` 追加撤回说明（保留历史条目）。
- 新证据（真实运行界面，真实 vite + 真实组件 + 真实 `design/*.css`，由 e2e 驱动种子状态并截图）：
  - `docs/design-c/drafts/ai-novel-c端-助手与知识库-v2真实状态图集.md`：1.2 / kb 4.1 每状态 → 真实截图 → 组件/源码/样式 → e2e 用例；含未采集（仅单测）状态说明。
  - `docs/arc/captures/agent-harness-v2/real-1.2-*.png`（36 张）与 `real-kb-*.png`（10 张）；既有 13 张 `4.*` 真实截图保留。
  - 覆盖：队列四态+暂停/继续一条/全部继续/队列满/编辑/移除/暂停期新提交/并发排队；审批 superseded 旧卡只读+新卡追加；记忆确认六态（pending/approved/denied/expired/superseded/withdrawn）与修改后确认、敏感画像提案与只读历史卡；计划卡终态「已中断」+重新发起只预填并聚焦；历史分页/当前标记/只读/线程忙拒绝/清空确认；覆盖提示两动作分离+刷新后回执+撤销冲突+undo 成功；账号清理 pending 与普通登录过期；KB 书级同步差异/冲突三选一/应用回执、写作记忆停用/恢复/清空、画像暂停/恢复/清空/水位。
  - e2e：8 个既有 spec 仅加截图调用/夹具与少量状态用例，新增 `e2e/login-expiry-notice.spec.ts`；隔离栈：`55 passed`（assistant-sync 系列 + account-cleanup + ui-evidence + login-expiry）。
  - 未采集（图集 §4 明确列出）：计划卡其它终态（仅单测）、审批 expired/cancelled、source_removed 有真实条目、画像弹窗敏感提案终态在 modal 内单采、写作记忆删除确认/画像保存成功。
- 验证：`node scripts/design-lint.mjs` exit 0（严格扫描 30 文件）。产品源码未改（仅 e2e 截图调用）。

## 15. 面板 AI 采纳迁移到服务端唯一写入口（client-sync 4.1/5.3 收尾）

- **slice 1 · 简介候选采纳**（`b944ae27`）：新端点 `POST /api/novels/{id}/settings/ai/intro/adopt`（`{value, request_id?}` → `{ok,value,before,version,changed}`；门控同生成端点、不调模型；复用 `apply_setting_write("story","synopsis")` 写核；空/超500字 400、同值 changed=false）。前端 `adoptIntroSynopsis`；`SettingsView.streamSynopsis` 先服务端写再动画呈现，hook 不再 `saveFields`/`record`，不发 PUT；无服务端撤销回执（旧本地撤销移除），本地 dirty 草稿恢复保留。
- **slice 2 · 章纲「补缺失」采纳**（本轮）：`/fill-gaps` 保持只读生成（assistant 工具 `settings_og_fill` 不变）；新端点 `POST /api/novels/{id}/chapters/{ref}/outline/fill-gaps/adopt`（body `{fills}`，同门控 `ai_feature("ai-plan")` 等）。从 `agent_chapter_effect_adapter` 抽出 run 无关公开写核 `apply_chapter_fields_write(db, project=…, chapter_ref=…, fields=…)`（`write_chapter_fields_with_effect` 改为复用，effect/事件行为不变）；canonical fills → 页面字段 `changes→required_changes`、`mood→primary_mood`；返回 `{ok,fields,changed,version}`，同值不推版本。前端 `adoptOutlineGaps`；`ChapterWorkspace.handleFillGaps`：生成 fills → adopt → 用服务端权威 page fields 仅呈现（`applyAssistantChapterFields` 不再带 `saveFields`；`saveOgFlat`/`record` 移除；清 3s 自动保存 + 前移 `ogSnapRef` 基线 `commitOgServerBaseline`；不可见 fallback 也只回填表单不发保存）。`railData.onFillGaps` 类型允许 Promise。
- 验证：前端全量 219 files / 2594 passed（+3） / 1 skipped；`tsc --noEmit` 通过（修了新增测试 mock 类型的 `api.put`）。后端相关 34 passed / 28 skipped（缺模板源跳过）；新增 adopt 4 例通过；`ruff` 通过。
- 仍剩 **slice 3 · 文风页「按题材填文风」KB 采纳**（`StyleSettingForm.applyStylePatch` → `applyPatchVisible → saveFields`，`styleKbApi.draft` 之后由前端勾选计算 patch）。迁完后即可勾 4.1/5.3。

## 16. slice 3 与最终清理 → client-sync 全部任务勾完（136/136）

- **slice 3 · 文风 KB 采纳**（`8dd55dcd`）：新端点 `POST /api/novels/{id}/settings/style/kb-adopt`（`@ai_feature("kb-official")` + `require_tier_access`，不调模型）。body 收页面 patch 键 `role/rules/craft/banned/tics/styleSamples`（严格白名单/类型校验），同 db session：`migrate_anti_ai_into_style_in_session` → `read_yaml_in_session` → `put_style` → `write_yaml_in_session` → commit；响应 `{ok,changed,version,style:{…权威值}}`，同值 changed=false 不推版本。前端 `adoptStyleKb`；`StyleSettingForm.adoptKb` 先 POST、成功后用服务端权威值仅呈现（删除 `saveStyleFields`/`applyStylePatch`/`record`/`onReceiptChange`/`useSerialSave` 旧链；失败保留勾选卡可重试）；hook 不再传 `saveFields`/`record`。
- **最后清理**（同一提交）：`useAssistantFieldFill` 删除 `saveFields`/`record`/字段级保存/revert/chainRef 串行与相关旧测试；删除已无生产引用的 `lib/dockWriteBack.ts`（384 行）与其测试；`stylePanel.dockChips.test.tsx` 去旧写回片段。hook 现在只做可见呈现（动画/readOnly 锁/IME/ensureVisible）+ 4.2/4.4 草稿快照/加载；`applyPatchVisible` 生产调用只剩 Style/Chapter/SettingsView 三处仅呈现。
- 验证：前端全量 218 files / 2571 passed | 1 skipped；`tsc`、`design:lint` 通过；`git diff --check` OK。后端 slice 3 相关 70 passed / 11 skipped（全量 4311 passed / 323 skipped）；`ruff` 通过。
- **任务状态：全部勾完**——runtime 40/40、client-sync 37/37、context 16/16、policy 21/21、kb-memory 22/22（136/136）。
- 备注：三处面板 AI 采纳尚未接服务端写 effect / `undo_effect` 回执（本轮只做了服务端唯一写入口；旧的本地撤销回执已移除，dirty 本地草稿恢复保留）；如后续需要「撤销面板 AI 采纳」应扩 effect 账本到非 run 来源（本文件 §15 之前已有架构方案）。

### 16.1 CI 回归修复：`migrate_anti_ai_into_style` 独立路径恢复 get_storage

- slice 3 把 `migrate_anti_ai_into_style(root_path)` 的独立路径改成自开 `db.async_session()` 的 in-session 版本。测试环境/全局库下，这条路会在每次 `read_style_migrated`（snapshot 的 context_capacity → readiness 的 style check）时多开真实 DB 会话并等待 ~5s；整库测试里每个 snapshot 请求 +5.4s、同一测试挂到 6min+，CI Test 步骤 40min+ 不出结果（本地 `test_agent_sync_api.py::test_snapshot_http_current_pagination_alias_and_snapshot_required` 由 0.95s 变 54.9s 可复现）。
- 修复：恢复独立的 `migrate_anti_ai_into_style` 为原 `get_storage()` 读写实现（测试猴补丁可替换、无额外 DB session）；保留 `migrate_anti_ai_into_style_in_session` 给 `/style/kb-adopt` 端点同事务使用。修复后该测试 0.95s、`test_style_kb_draft.py` 17 passed。

## 17. 作家界面回归（2026-12-17 用户口径）

- AI 助手作家界面结构以 **main** 为准：恢复 `head → chips → 上下文条 → ChatAnywhere（含输入框）→ 授权菜单 portal`。v2 的同步摘要、历史会话、队列面板、host/终态/重连/失败/回执/只读提示等块不再插入对话流之前；上下文条回原位。对应 `Aui2DockSyncV2` 中仅断言这些新增块的 39 个用例删除。
- 失败/回执等必要反馈改走全站既有 toast（`lib/toast`），不新增布局块。
- 队列：仍只在后台；作家可见位置改为对话流末尾的「待发送」对话卡（`queue_pending`，复用 `AssistantSyncQueue`）；无队列项时不渲染，有项时才出现在消息流尾部。历史会话不提供 UI。
- 设定栏回到 main 的内容范围：移除「写作记忆」「书级知识」两个入口与 `WritingMemoryPanel` / `BookScopeSyncPanel` 及其专属测试；书级记忆/知识从本 PR 的作家界面拿掉，待单独 PR。`kbApi`/后端实现未在本批改动。
