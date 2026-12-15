# AI Agent Harness v2 — 归档前检查清单

> 日期：2026-12-16；分支：`c-agent-harness-v2`。
> 对应任务：`c-agent-client-sync` 5.5（归档前清理受影响的旧 capability Purpose 占位与旧术语，完成实现侧 ADJUSTMENTS 登记与最终文档对拍）。
> 结论：**尚不满足归档前条件**。本轮完成了 runtime-sqlite 4.2 的其余主规格 delta、3 个 Purpose 占位清理与 ADJUSTMENTS 登记；`c-agent-client-sync` 的主规格 delta 仍未落到主规格，旧术语与未勾任务仍在。**本文件不执行 archive，也不改 tasks 勾选。**

## 1. 主规格 delta 对拍状态

| change | 主规格落地 | 校验 |
|---|---|---|
| `c-agent-context-compaction` | 全部 delta 已落（`assistant-context` 新增 6 条、`writing-assistant` 移除「会话存储与 compact」） | valid |
| `c-agent-policy-approval` | 全部 delta 已落（`assistant-policy` 新增 4 条、`assistant-tools` 新增/改写、`assistant-chat-ui` 书级选择器、`writing-assistant` 档位门控与旧授权退役） | valid |
| `c-agent-kb-memory` | 全部 delta 已落（`knowledge-retrieval` 新增 3 条、`knowledge-base` 同步、`knowledge-baseline` 版本保护、`assistant-memory` / `assistant-decision-archive` / `writing-assistant` 旧要求退役与新增） | valid |
| `c-agent-runtime-sqlite` | **本轮补齐 4.2 其余**：新增 `assistant-runtime`（13 条）与 `assistant-storage`（10 条）；`assistant-session-files` 4 条全部 REMOVED → 主规格文件删除（按 archive 惯例整 capability 退役）；`assistant-decision-archive` 移除文件契约/旧迁移、新增 SQLite 契约/存量导入；`backup-restore` 新增 4 条 + MODIFIED「双包格式契约 v1」；`db-generation` 新增 5 条 + MODIFIED「清理候选必须通过完整性校验」；`novel-delete` 新增 1 条；`frontend-auth-heal` 新增 1 条；`writing-assistant` 每页签条款 | valid |
| `c-agent-client-sync` | **未落主规格**：`assistant-client-sync` 主 spec 缺失；24 条 ADDED/MODIFIED 要求缺失；9 条 MODIFIED 文本不同；15 条已 REMOVED 的旧 requirement 仍在主规格（`assistant-chat-ui`、`writing-assistant` 等）；`assistant-effects` / `assistant-visible-write` 的改写也未应用 | 见 §2 |

补充：`c-agent-runtime-sqlite` 的 `REMOVED` 检查现在只剩 `assistant-session-files` 主 spec 已按退役删除这一项（正常）；其余 ADDED / MODIFIED 文本与 delta 逐字一致（82 条 delta requirement 对拍无 mismatch，另行脚本核对）。

## 2. `c-agent-client-sync` 主规格残余（5.5 不能勾的直接原因）

当前主规格仍保留 client-sync delta 要退役/改写的旧条款，例如：

- `openspec/specs/assistant-chat-ui/spec.md:8`「对话前端以 @agentscope-ai/chat 定版」
- `openspec/specs/assistant-chat-ui/spec.md:67`「停止与打断（openwriter/coding agent 必备）」
- `openspec/specs/assistant-chat-ui/spec.md:184`「`prose_text` … SHALL NOT 落库」
- `openspec/specs/assistant-chat-ui/spec.md:91`「任务计划卡呈现与恢复」
- `openspec/specs/assistant-effects/spec.md:8`「写操作 Effect 系统」
- `openspec/specs/assistant-visible-write/spec.md:8`「可见填入与自动保存」、`:118`「字段级保存与串行」
- `openspec/specs/writing-assistant/spec.md:145`「流式事件契约与生成中态」、`:464`「采纳与直接写的可见填入」
- `openspec/specs/writing-assistant/spec.md:10`「每本书一个会话」、`:435`「计划卡…可从断点继续」

以上需要在归档前按 `openspec/changes/c-agent-client-sync/specs/**/spec.md` 对主规格执行 ADDED/MODIFIED/REMOVED（含新建 `assistant-client-sync`）。本轮未做，因为任务 5.5 的括号说明「本轮不改主规格与 docs/arc」且该 change 的 1.2/2.3/3.4/4.1/4.3 等实现任务仍未勾；是否提前落主规格由 lead 决定。**在它们落地前，旧术语清零与“最终文档对拍”不成立。**

## 3. 本轮已完成：Purpose 占位清理

以下 3 个受影响 capability 的 `TBD - created by archiving change … Update Purpose after archive.` 已替换为实际 Purpose（其余受影响的 capability Purpose 本就有内容或上一轮已更新）：

| capability | 新 Purpose（摘要） |
|---|---|
| `assistant-chat-ui` | 右栏写作助手对话的界面契约：对话流与思考/过程、能力盘、输入区（模型/思考/书级授权档位）、页面上下文、授权/产物/计划/记忆确认卡、线程队列/历史/同步状态呈现 |
| `assistant-memory` | 写作助手记忆的分层与治理：四层 scope、记忆分类与作用域、授权与确认交互、软清除水位与分组清空、画像与总结、管理入口与记忆工具组 |
| `assistant-effects` | 助手写操作的效果声明与呈现：写 effect 元数据、按域刷新、可见页面上的写入回执与撤销衔接 |

`assistant-visible-write` 的 Purpose 仍描述旧的「字段级自动保存」口径（与 §2 旧条款同批待 client-sync 主规格落地时更新）；`assistant-decision-archive` / `writing-assistant` 的 Purpose 已在上一轮更新。

## 4. 本轮已完成：实现侧 ADJUSTMENTS 登记

在 `docs/design-c/prototypes/ADJUSTMENTS.md` 追加了
`2026-12-16 · 写作助手 Harness v2（c-agent-runtime-sqlite / c-agent-client-sync / c-agent-context-compaction / c-agent-policy-approval / c-agent-kb-memory）`：

- 显式登记对 `docs/ux/design-language.html:341`「AI 覆盖已有内容必须 confirm」的**非阻塞提示 + 撤销**特例，以及两个动作的边界（本地草稿仅内存/仅挂载期；服务端撤销走 `undo_effect` 版本保护）；
- 登记新状态（队列四态、历史只读、审批 superseded、记忆确认六态、账号清理、计划重新发起）复用既有 notice/pill/err 词表，不新增视觉体系；
- 说明本批无新增助手对话框原型、不在 `design:check` parity 像素矩阵，原型更新/真机截图是残余；
- 共享段零改动。

## 5. 实现残余（不要连带勾）

### 5.1 runtime-sqlite

未勾任务：**1.2、1.4、4.1、4.2、4.3、4.5**（以及 5.x 验收）。

具体到本轮 4.2 的“按实现对齐”：

- `client/backend/main.py` 启动仍在调用 `migrate_db_sessions()` 与 `migrate_book_decisions()`；
- `assistant/router.py` 仍 import/调用 `session_store`（旧 JSONL）；旧路由 `/api/novels/{project_id}/assistant/chat`、`/assistant/session` 仍注册，`test_agent_sync_api.py::test_new_router_registered_old_route_kept_and_real_auth_required` 明确断言「旧对话路由原样保留（未改旧 router）」；
- `assistant/memory.py` 仍 `_read_decisions` / `_write_decisions` 读写 `DATA_ROOT/decisions/<novel_id>.jsonl`（`list_decisions`、`add_decision` 仍走文件）；因此本轮已落的 `assistant-storage`「SQLite 是唯一业务存储」、`assistant-session-files` 整 spec 退役、`assistant-decision-archive` SQLite 契约主规格，**与当前实现尚未全等**（1.2/4.1/4.5 完成前不能宣称）。
- 旧 `write_log` 仍出现在后端旧 router/caps 路径（`tools.py:634/681`、`tools_kb.py:323/385`、`caps/settings.py:615`、`loop.py:757` 等）；前端 `write_log` 已无。

### 5.2 client-sync

未勾任务：**1.2、1.3、2.3、3.4、4.1、4.3、5.2、5.3、5.4、5.5、6.1–6.6**。其中 1.3 的清单已在本轮新增（`openspec/changes/c-agent-client-sync/retirement-checklist.md`），但清单本身也注明 `adopt_artifact` deferred、旧 `useAssistantFieldFill` 仍 `saveFields`、旧 mirror/stop/reconcile/replay 仍在默认关闭的旧分支。**清单文件完成 ≠ 退役完成。**

### 5.3 验证 / 手工残余

- 本轮只跑自动化：前端 `assistantSync` 15 files / 183 tests，`Aui2DockSyncV2.test.tsx` 77 tests；后端 8 个 sync/cross 文件 97 passed；`openspec validate` 见 §6。
- 未做真机手动切换 `assistantSyncV2` 的灰度演练，未做截图/真机走查；`c-agent-client-sync` 5.2 的 parity 矩阵、6.x e2e/性能/IME/账号清理/覆盖撤销专项均未勾。

## 6. 本轮校验（standard）

```text
openspec validate c-agent-context-compaction   → Change 'c-agent-context-compaction' is valid
openspec validate c-agent-policy-approval      → Change 'c-agent-policy-approval' is valid
openspec validate c-agent-kb-memory            → Change 'c-agent-kb-memory' is valid
openspec validate c-agent-runtime-sqlite       → Change 'c-agent-runtime-sqlite' is valid
openspec validate c-agent-client-sync          → Change 'c-agent-client-sync' is valid
openspec validate --specs                      → Totals: 89 passed, 0 failed (89 items)
```

（标准模式无 failed；`--strict` 因既有长文本 warning 汇总仍非 0，见上一轮报告与各 change 的 warning 列表。）

## 7. 归档检查清单（尚未通过）

- [ ] 五个 change 的全部 tasks 已勾（当前未勾项见 §5，另 `c-agent-runtime-sqlite` 5.x、`c-agent-client-sync` 5.4 由 lead 判定）。
- [ ] `c-agent-client-sync` 主规格 delta 落地（含 `assistant-client-sync`），再跑 `openspec validate --specs`。
- [ ] 旧术语 grep 清零（`@agentscope`、旧停止/打断、旧 prose_text 不落库、旧计划断点续跑、旧 write_log 撤销源、旧可见重放/二次采纳重试等）。
- [ ] runtime 1.2/4.1/4.5 摘除旧 JSONL/决策文件运行路径后，`assistant-session-files` 退役与「SQLite 是唯一业务存储」才与实现一致。
- [ ] 真机灰度/截图/走查与 e2e 专项（若归档门要求）。
- [ ] 最后才由 lead 执行 `openspec archive`（本文件不执行，也未改 tasks 勾选）。

## 8. 可勾性

- `c-agent-client-sync` **5.5 不可勾**（主规格旧术语未清零，见 §2；ADJUSTMENTS 登记与 Purpose 占位清理已做，但这是部分）。
- `c-agent-client-sync` **1.3 可勾**（清单 `openspec/changes/c-agent-client-sync/retirement-checklist.md` 已建，且有代码 grep 与测试清单；残余已如实标注）。
- `c-agent-runtime-sqlite` **4.2 的“规格”部分已完成**：主规格 delta 已全部落地（含新增 `assistant-runtime` / `assistant-storage` 与删除 `assistant-session-files`）；但任务文字要求「规格与实现」，而 1.2/1.4/4.1/4.5 仍未勾且旧 JSONL 路径仍在，**建议 lead 决定是否拆开勾或等实现完成后一起勾**。
- 上轮已建议的 `c-agent-context-compaction` 3.3、`c-agent-policy-approval` 1.5/3.3/3.4、`c-agent-kb-memory` 4.3、`c-agent-runtime-sqlite` 4.4 保持已勾。
