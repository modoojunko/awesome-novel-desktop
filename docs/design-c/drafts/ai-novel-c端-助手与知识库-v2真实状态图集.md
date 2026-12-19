# 写作助手对话 × 知识库 / 记忆同步 · v2 真实状态图集

> 2026-12-16。**以真实实现为准**：本图集所有截图都是实际运行 `client/frontend` 的真实页面
> （`client/frontend/src` 组件 + `src/design/*.css` / `src/components/novel/chat/chat.css`），
> 不用独立 HTML 重画设计稿。旧版自包含 HTML「原型」及 proto-* 截图已撤回，见
> `docs/design-c/prototypes/ADJUSTMENTS.md` 末尾撤回条目。
>
> 真实截图目录：`docs/arc/captures/agent-harness-v2/`。下文文件名均指该目录下的 PNG；
> 既有 13 张 `4.1-*` / `4.3-*` 保持原样未覆盖，本轮新增 `real-1.2-*`（36 张）与
> `real-kb-*`（10 张）。数据来源标记：
>
> - **【API】**：真实隔离 v2 API + 隔离 SQLite DB seed（容器 `vcs-e2e-client-backend`），
>   绝大多数据于 `e2e/assistant-sync-v2-*.spec.ts`。
> - **【route 夹具】**：真实 vite 页面 + 真实产品组件，接口响应用 Playwright `page.route`
>   固定夹具/就地改夹具（用于设置页面板与 route 桩场景，不给生产代码加测试入口）。
> - **【未采集】**：该状态未被此次截图采集，列在 §4 并说明原因（不是用原型代替）。

## 0. 环境与重放

```bash
# 1) 隔离栈（含首启后 restart；脚本会打印 env）
client/frontend/e2e/assistant-sync-v2-env.sh up

# 2) 环境变量（脚本实际输出）
export E2E_BASE_URL=http://127.0.0.1:15174
export E2E_S_API=http://127.0.0.1:19001/api/web
export E2E_CLIENT_DATA=<repo>/.docker-data-verify-client-sync/client
export E2E_CLIENT_CONTAINER=vcs-e2e-client-backend

# 3) 本轮截图相关 spec（全绿 55 passed；本轮改动了其中 8 个 + 新增 1 个）
cd client/frontend
npx playwright test e2e/assistant-sync-*.spec.ts \
  e2e/assistant-sync-account-cleanup.spec.ts \
  e2e/agent-harness-v2-ui-evidence.spec.ts \
  e2e/login-expiry-notice.spec.ts --reporter=line
```

- 截图均用真实浏览器 `page.screenshot` 写入上目录；部分卡面状态为把卡片/面板滚动入镜，
  临时用 1280×1100 或 1280×1400 视口截图后恢复 1280×720；页面布局与组件均为真实实现。
- 已有 `4.1-*` 截图在跑 `agent-harness-v2-ui-evidence.spec.ts` 时会被测试原逻辑重写，本轮结束后
  已用 `git checkout` 恢复为 HEAD 版本；新增截图只用 `real-*` 名，不覆盖既有证据。
- 本文不修改 openspec tasks、`docs/arc/*.md` 正文或产品源码。

## 1. c-agent-client-sync 1.2（助手对话）

| 要求状态 | 真实截图文件 | 源码 / 组件 / 样式 | e2e 用例（文件 · 标题） |
|---|---|---|---|
| 队列四态 · `paused`（暂停态摘要 + 条目 + 继续按钮） | `real-1.2-queue-paused.png`【API】 | `src/components/novel/chat/Aui2Dock.tsx`（`aui2-queue` 面板）；`src/lib/assistantSync/assistantSyncQueue.ts`（`queueSummaryText` / `queueItemStatusLabel`）；`src/components/novel/chat/chat.css`（`.chatdock-queue*`） | `assistant-sync-v2-queue.spec.ts` · 继续这一条：只释放队首，队尾保持 paused；有活跃 run 后继续按钮禁用 |
| 队列四态 · `queued`（并发满 `concurrency_wait`） | `real-1.2-queue-queued-concurrency.png`【API】 | 同上（`queue_state=queued` + `queue_reason=concurrency_wait`） | `assistant-sync-v2-queue.spec.ts` · 并发满排队后自动开始：book 名额被占→提交 queued/concurrency_wait；完成占用 run 后自动启动下一个 run |
| 队列四态 · `held_after_restart` | `real-1.2-queue-held-after-restart.png`【API】 | 同上；`Aui2Dock.tsx` 队列 head/summary | `assistant-sync-v2-queue.spec.ts` · held_after_restart / held_after_logout：刷新后仍在、固定文案、不自动继续 |
| 队列四态 · `held_after_logout` | `real-1.2-queue-held-after-logout.png`【API】 | 同上 | 同上 |
| 暂停 · 「继续这一条」只释放队首 / 全部继续 · `continue_all` | `real-1.2-queue-paused.png`（点击前）；`real-1.2-queue-continue-one.png`（逐条继续后有活跃 run，两按钮禁用）；`real-1.2-queue-continue-all.png`（全部继续后队列项 queued）【API】 | `Aui2Dock.tsx`（`aui2-queue-continue-one` / `aui2-queue-continue-all`）；`assistantSyncQueue.ts`；`e2e` 校验服务端快照 | `assistant-sync-v2-queue.spec.ts` · 继续这一条：只释放队首，队尾保持 paused；有活跃 run 后继续按钮禁用 · 全部继续：paused 全部释放为 queued 并开启排空，不再有 paused/held 项 |
| 暂停期间新提交继承 paused / 发送提示 | `real-1.2-queue-paused-new-submit.png`【API】 | `Aui2Dock.tsx` + `assistantSyncSubmit.ts`（"已加入待处理队列（队列当前已暂停）。"） | `assistant-sync-v2-queue.spec.ts` · 暂停期间新提交继承 paused：UI 固定文案、不写已发送，队列项仍 paused/user_stop |
| 队列满 10 条发送失败（固定文案 + 保留原文） | `real-1.2-queue-full.png`【API】 | `assistantSyncQueue.ts` / `assistantSyncSubmit.ts` 上限文案；`Aui2Dock.tsx` 主输入区 | `assistant-sync-v2-queue.spec.ts` · 队列满 10 条：主输入框发送失败固定文案、保留原文、无幽灵消息 |
| 队列编辑（自动聚焦、IME / Ctrl+Enter、Escape 取消、保存） | `real-1.2-queue-edit.png`（编辑态 textarea + 保存/取消）；`real-1.2-queue-edited.png`（已保存回执）【API】 | `Aui2Dock.tsx`（`aui2-queue-edit-*`）；`assistantSyncQueue.ts`；`chat.css` `.chatdock-queue-edit` `.chatdock-queue-textarea` | `assistant-sync-v2-smoke.spec.ts` · 6.4 队列编辑：自动聚焦、IME 组合中的 Enter 不保存、Ctrl+Enter 真保存、Escape 取消 |
| 队列移除（真实 `queue_remove`，最后一项后队列退场） | `real-1.2-queue-removed.png`【API】 | `Aui2Dock.tsx`（`aui2-queue-remove-*`）；`assistantSyncQueue.ts` | 同上 |
| 审批 `superseded`：旧卡只读 + 新卡追加、旧卡点击提示、查看新卡聚焦、新卡允许/拒绝 | `real-1.2-approval-superseded.png`【API】（旧卡 `已失效 · 需重新确认` / `由新的授权卡替代`，新卡 `内容已变化，请重新确认。` / `由上一张授权卡更新而来`） | `Aui2Dock.tsx` GateCard（`aui2-gate-superseded-*` / `aui2-gate-approve` / `aui2-gate-new-link`）；`src/lib/assistantSync/assistantSyncApproval.ts`；`chat.css` gate 样式 | `assistant-sync-v2-cards.spec.ts` · 审批 superseded：旧卡只读且点击提示、查看新卡聚焦；新卡带“由上一张授权卡更新而来” |
| 记忆确认 / 敏感画像提案 · `pending`（写作规矩 + 敏感画像两种 kind、四按钮） | `4.1-memory-confirm-cards-pending.png`（已有真实截图，写作规矩确认）；`4.1-memory-profile-proposal-card.png`（已有真实截图，敏感画像提案）；建议配合 `real-1.2-memory-approved.png` 同测试看终态【API】 | `Aui2Dock.tsx` InteractionCard（`cd-interaction` / `chat-interaction-*`）；`src/lib/assistantSync/assistantSyncInteraction.ts`；`chatAdapter.ts`（`INTERACTION_*` 状态标签）；`chat.css` `.cd-interaction*` | `assistant-sync-v2-cards.spec.ts` · 记忆确认四动作 + 敏感画像提案：真实命令后卡片终态与服务端快照一致 |
| 记忆确认 / 敏感画像提案 · `approved`（写作规矩） | `real-1.2-memory-approved.png`【API】 | 同上（`已记住 · 用于正文` + 固定回执） | 同上 |
| 记忆确认 / 敏感画像提案 · `denied` | `real-1.2-memory-denied.png`【API】 | 同上（`未记住`） | 同上 |
| 记忆确认 / 敏感画像提案 · `approved + edited`（修改后确认、原提案折叠） | `real-1.2-memory-approved-edited.png`【API】 | 同上（`已按你的修改记住：…` + 原提案 `<details>`） | 同上 |
| 记忆确认 / 敏感画像提案 · `withdrawn` | `real-1.2-memory-withdrawn.png`【API】 | 同上（`已撤下，未保存`） | 同上 |
| 记忆确认 / 敏感画像提案 · `profile_proposal approved` | `real-1.2-memory-profile-approved.png`【API】 | 同上（`已写入作家画像 · 仅用于助手起草`） | 同上 |
| 记忆确认 / 敏感画像提案 · `expired` / `superseded` | `real-1.2-memory-expired-superseded.png`【API】（`已失效 · 依据已变化`；`已由新的确认卡替代`） | `chatAdapter.ts` `STATUS_LABEL` / `Aui2Dock.tsx` InteractionCard 终态只读分支 | `assistant-sync-v2-cards.spec.ts` · 记忆确认终态投影：expired「已失效」/ superseded「已由新的确认卡替代」只读（DB seed） |
| 只读历史里的 pending 授权卡 / 记忆确认卡（保留状态、无任何操作按钮） | `real-1.2-readonly-history-approval.png`；`real-1.2-readonly-history-cards.png`【API】 | GateCard / InteractionCard 的 `readOnly` 分支（`chat-interaction-readonly` 文案）；`chat.css` | `assistant-sync-v2-cards.spec.ts` · 只读历史里的 pending 授权卡 / 记忆确认卡：仍显示状态但无任何可操作按钮，输入区禁用 |
| 计划卡终态（已中断）+「重新发起」只预填并聚焦、不自动发送 | `real-1.2-plan-terminal.png`（已中断 / 未完成 2 件 / 终态说明）；`real-1.2-plan-restart-prefill.png`（预填文字 + 可继续编辑）【API snapshot 改造】 | `Aui2Dock.tsx` PlanCard（`chat-plan` / `chat-plan-badge` / `chat-plan-restart-btn`）；`src/lib/assistantSync/chatAdapter.ts`（`PLAN_TERMINAL_COPY` / `buildPlanRestartPrefill` / `planTerminalStatus`）；`chat.css` `.cd-plan*` | `assistant-sync-v2-parity.spec.ts` · 计划卡终态「已中断」+ 重新发起只预填并聚焦输入框、不自动发送 |
| 历史会话 · 当前/已归档列表与「当前」标记 | `real-1.2-history-list-current.png`【API】 | `Aui2Dock.tsx` 历史会话面板（`aui2-history-*`）；`assistantSyncHistory.ts`；`chat.css` `.chatdock-history-*` | `assistant-sync-v2-history.spec.ts` · 历史只读拒绝输入；查看当前恢复可输入；continue_session 成功后 current 切换 |
| 历史会话 · 只读历史（输入区禁用 + 固定文案） | `real-1.2-history-readonly.png`【API】 | 同上（`aui2-sync-readonly` = "当前会话是只读历史，不能发送消息。"，textarea disabled） | 同上 |
| 历史会话 · 线程忙时继续被拒（固定文案 + 查看当前/队列出口） | `real-1.2-history-busy-blocked.png`【API】 | `assistantSyncHistory.ts`（`CONTINUE_SESSION_BLOCKED`）；`Aui2Dock.tsx` `aui2-sync-notice[data-status=blocked]` | `assistant-sync-v2-history.spec.ts` · 线程忙（有待处理队列）时 continue_session 守卫：thread_not_idle 固定文案、current 不变 |
| 历史会话 · 清空确认弹层 / 清空成功 | `real-1.2-history-clear-dialog.png`；`real-1.2-history-cleared.png`【API】 | `Aui2Dock.tsx` history confirm（`aui2-history-clear-dialog`）；`assistantSyncHistory.ts`（`CLEAR_ARCHIVED_*` 文案） | `assistant-sync-v2-history.spec.ts` · 归档清空：固定确认弹层、取消不发命令、确认后条目消失；迟到 continue_session 被拒 |
| 历史会话 · 分页（首屏 20 条 + 加载更多） | `real-1.2-history-pagination.png`【API】 | `Aui2Dock.tsx`（`aui2-history-load-more` / `aui2-history-item-*`）；`assistantSyncHistory.ts` | `assistant-sync-v2-parity.spec.ts` · 历史分页：首屏 20 条 + 加载更多 → 追加到全部会话、按钮随之消失 |
| 非阻塞覆盖提示 · 表单内「载入我的未保存草稿」 | `real-1.2-draft-coverage.png`【API】 | `src/components/novel/settings/DraftCoveragePrompt.tsx`（`draft-coverage-prompt` / `draft-load-*`）；`src/lib/localDraftSnapshots.ts`；渲染于 `NovelWorkspace.tsx` / `ChangeReceipt.tsx` | `assistant-sync-v2-write-effect.spec.ts` · 本地草稿与回执两动作：dirty 设置字段刷新前快照、载入草稿只回表单不发保存；整页刷新后草稿消失但回执撤销仍可用 |
| 非阻塞覆盖提示 · 右栏写入回执里的独立「撤销助手这次更新」 | `real-1.2-draft-receipt.png`（回执卡：卷纲 summary / v3（写入前 v2）/ 撤销按钮）；`real-1.2-draft-preserved-before-undo.png`（撤销前保留本地草稿提示）；`real-1.2-receipt-after-reload.png`（刷新后回执仍可撤销）【API】 | `src/components/novel/settings/ChangeReceipt.tsx`；`src/lib/assistantSync/assistantSyncEffect.ts`；`Aui2Dock.tsx` write-effect 卡（`write-effect-*`）；`chat.css` | 同上 |
| 撤销成功（真实 `undo_effect`，恢复旧摘要） | `real-1.2-write-effect-undone.png`【API】 | 同上（`write-effect-undone-*`）；`assistantSyncEffect.ts` undo 回执 | `assistant-sync-v2-write-effect.spec.ts` · 刷新后本机缓存 hydrate 回执卡仍可撤销；真实 undo_effect 恢复旧摘要并显示已撤销 |
| 撤销冲突（写入后又有本地修改 → 固定冲突文案 + 重新载入出口，不覆盖当前内容） | `real-1.2-write-effect-conflict.png`【API】 | `assistantSyncEffect.ts` 409 冲突文案；`ChangeReceipt.tsx`（`write-effect-error-*` / `write-effect-reload-*`） | `assistant-sync-v2-write-effect.spec.ts` · 写入后又发生后续编辑：撤销返回 409 冲突，不覆盖当前内容，显示固定文案与重新载入出口 |
| 账号清理页 · `pending` | `real-1.2-account-cleanup-pending.png`【route 夹具】 | `src/components/AccountCleanupPage.tsx` + `AccountCleanupPage.css`；状态机 `useAccountCleanup`（client 侧） | `assistant-sync-account-cleanup.spec.ts` · pending 自动清理期间显示固定 pending 文案、未显示已清理；服务端 done 后才显示成功页 |
| 账号清理页 · `failed` / `done` | **已有** `4.3-account-cleanup-failed.png`、`4.3-account-cleanup-done.png`（不重复采集）【route 夹具】 | 同上（`account-cleanup-failed` / `account-cleanup-done`） | `assistant-sync-account-cleanup.spec.ts` · failed 显示固定失败文案 + 重试；重试 done 后两个已打开窗口都收敛到成功页；及 evidence 4.3 用例 |
| 普通登录过期（非删除清理）· 登录页固定提示、清凭据、无清理页 | `real-1.2-login-expired.png`【route 401】 | `src/lib/api.ts` `handleAuthExpiry()`；`src/pages/LoginPage.tsx`（`authNotice` → `role=status`）；`src/hooks/useAuthHeal.ts`（区分 session_invalid 与普通过期） | **新增** `login-expiry-notice.spec.ts` · 普通登录过期：401 只清登录凭据、回登录页并显示固定过期提示（不出现清理页） |

补充：`assistant-sync-v2-policy-grants.spec.ts`（政策档位）、`assistant-sync-v2-a11y.spec.ts`（IME/动效/对比度）、
`assistant-sync-v2-protocol.spec.ts`（snapshot 重取、follow 乱序）本轮也一并跑过全绿；它们不改截图，是本表的旁证。

## 2. c-agent-kb-memory 4.1（知识库 / 记忆同步）

| 要求状态 | 真实截图文件 | 源码 / 组件 / 样式 | e2e 用例（文件 · 标题） |
|---|---|---|---|
| 书级知识同步入口 + 面板概览（六组固定标签、差异计数、只读预览、官方来源不可见提示） | `4.1-book-scope-sync-panel.png`（已有真实截图，不重采）【route 夹具】 | `src/components/novel/settings/BookScopeSyncPanel.tsx`（`book-scope-sync-panel` / `book-scope-hidden-notice` / `book-sync-group-*`）；`src/components/novel/workbench/SettingsView.tsx`；`src/lib/kbApi.ts`（`bookScopeSyncPreview`）；`book.css` | `agent-harness-v2-ui-evidence.spec.ts` · 4.1 设定 › 写作记忆 + 书级知识同步（真实书页，面板数据夹具） |
| 书级知识 · 展开差异 / 非冲突逐条选择 / 分组选择计数 | `real-kb-sync-conflict-select.png`【route 夹具】（有更新选中、隐藏组官方不可见 + 本地副本、已选 3 条） | `BookScopeSyncPanel.tsx`（`book-sync-group-*` / `book-sync-select-*` / `book-scope-selected-count`）；`kbApi.ts` | 同上（原用例追加真实交互） |
| 书级知识 · 本地已修改冲突三选一（保留本地 / 采用新源 / 另存新源，不参与全选） | `real-kb-sync-conflict-choice.png`【route 夹具】（本地已修改 1 条：选保留本地；前后/本地三份快照） | 同上（`book-sync-conflict-choices-*` / `book-sync-conflict-c1-*`；`CONFLICT_ACTION_LABELS`） | 同上 |
| 书级知识 · 应用所选回执（只对已选/已决策项） | `real-kb-sync-apply-receipt.png`【route 夹具】（`已同步 2 条；保留本地 1 条；另存 0 条`） | `BookScopeSyncPanel.tsx` `book-scope-sync-apply` / `book-scope-sync-result`；`kbApi.bookScopeSyncApply` | 同上 |
| 写作记忆 · 管理面板（用于正文 / 只用于对话：笔记 + 项目决定 / 已停用已清除） | `4.1-writing-memory-panel.png`（已有真实截图，不重采）【route 夹具】 | `src/components/novel/settings/WritingMemoryPanel.tsx`（`writing-memory-*`）；`src/lib/chatApi.ts`（`loadBookMemoryManagement`） | 同上 |
| 写作记忆 · 停用 | `real-kb-memory-disabled.png`【route 夹具】（notice "已停用这条记忆；后续生成不再使用。"；w1 移入已停用，`当前：停用`，摘要 `用于正文 0 条 · 停用/已清 2 条`） | `WritingMemoryPanel.tsx`（`writing-memory-disable-*` / `writing-memory-notice`）；`chatApi.ts` `setBookMemoryDisabled` | 同上 |
| 写作记忆 · 恢复 | `real-kb-memory-restored.png`【route 夹具】（notice "已恢复这条记忆。"；w1 回到用于正文 `当前：有效`） | 同上（`writing-memory-enable-*`） | 同上 |
| 写作记忆 · 按组清空（内联确认） | `real-kb-memory-clear-confirm.png`【route 夹具】（copy "只清空「用于正文」的写作规矩；笔记、项目决定、作家画像、知识、书稿都不受影响。已确认卡片的历史回执保留。"，确认清空/取消） | `WritingMemoryPanel.tsx`（`writing-memory-confirm-clear-clear_writing_rules` / `writing-memory-clear-*`）；`chatApi.ts` `clearBookMemoryGroup` | 同上 |
| 写作记忆 · 清空后的终态 | `real-kb-memory-cleared.png`【route 夹具】（notice "已清空用于正文的写作规矩。"；条目 `当前：已清除`、不再有效；用于正文 0 条） | 同上（`writing-memory-item-status-*`；`writing-memory-summary`） | 同上 |
| 记忆确认 / 敏感画像提案（pending 卡：写作规矩确认 / 敏感画像提案四按钮） | `4.1-memory-confirm-cards-pending.png`、`4.1-memory-profile-proposal-card.png`（已有真实截图，不重采）【API】；`4.1-writer-profile-proposal.png`（画像弹窗里的 pending 敏感提案卡，不重采）【route 夹具】 | `Aui2Dock.tsx` InteractionCard；`assistantSyncInteraction.ts`；`src/components/novel/chat/ProfileModal.tsx`（`ProfileProposalCard` / `profile-proposal-*`）；`chat.css` | `assistant-sync-v2-cards.spec.ts`（前段真实命令四动作）；`agent-harness-v2-ui-evidence.spec.ts` · 4.1 作家画像弹窗：状态/暂停/清空/pending 敏感提案 |
| 记忆确认六态（含 expired/superseded、修改后确认、画像 approved） | 同 §1：`real-1.2-memory-approved.png`、`real-1.2-memory-denied.png`、`real-1.2-memory-approved-edited.png`、`real-1.2-memory-withdrawn.png`、`real-1.2-memory-profile-approved.png`、`real-1.2-memory-expired-superseded.png`【API】 | `Aui2Dock.tsx`/`assistantSyncInteraction.ts`/`chatAdapter.ts`（同一 interaction 投影在画像弹窗/对话流复用） | `assistant-sync-v2-cards.spec.ts`（记忆确认四动作…；记忆确认终态投影…） |
| 作家画像弹窗 · 初始状态/水位/5 分区/保存/清空/暂停按钮 | `4.1-writer-profile-modal.png`（已有真实截图，不重采）【route 夹具】 | `src/components/novel/chat/ProfileModal.tsx`（`profile-modal` / `profile-status-row` / `profile-*` / `profile-cleared-at`）；`chatApi.ts`（`loadProfileManagement` / `updateWriterProfile` / `pauseWriterProfile` / `clearWriterProfile`）；`chat.css` 画像弹窗样式（全局弹层 `Modal`） | `agent-harness-v2-ui-evidence.spec.ts` · 4.1 作家画像弹窗：状态/暂停/清空/pending 敏感提案 |
| 作家画像 · 暂停画像学习 | `real-kb-profile-paused.png`【route 夹具】（`画像状态：已暂停学习` / `学习已暂停`；按原文「暂停画像学习（已有内容保留）」；按钮切「恢复画像学习」） | `ProfileModal.tsx` `togglePause` / `profile-paused-state` / `profile-notice`；`chatApi.ts` `pauseWriterProfile` | 同上（追加真实交互；route 桩由测试夹具接住） |
| 作家画像 · 恢复画像学习 | `real-kb-profile-resumed.png`【route 夹具】（`学习开启`；notice "画像学习已恢复。"） | 同上 | 同上 |
| 作家画像 · 一键清空 + 清除水位 + 状态 | `real-kb-profile-cleared.png`【route 夹具】（`画像状态：已清空`；`清除水位：2026-12-16 18:00:00`；notice "画像已清空。"；5 分区清空） | `ProfileModal.tsx` `clearAll` / `profile-status` / `profile-cleared-at` / `profile-notice`；`chatApi.ts` `clearWriterProfile` | 同上 |

## 3. 已有 4.3 真实截图（保留，不重采）

以下既有真实证据继续有效（`agent-harness-v2-ui-evidence.spec.ts` 的 4.3 用例）：

- `4.3-account-cleanup-failed.png`、`4.3-account-cleanup-done.png`（账号清理）
- `4.3-assistant-migration-partial-failed.png`、`4.3-carry-dialog-manifest-avatar.png`（迁移）
- `4.3-book-delete-confirm.png`、`4.3-restore-preview-has-assistant.png`、`4.3-restore-preview-old-backup-missing.png`

## 4. 未采集 / 仅单测覆盖（不造假原型）

| 状态 | 原因 / 现有覆盖 |
|---|---|
| 计划卡其它终态（已停止 / 本轮失败 / 达到用量上限 / 已完成） | 布局与「已中断」相同，仅 `PLAN_TERMINAL_COPY` 的徽标/note 文案不同；`Aui2DockSyncV2.test.tsx` 覆盖各分支。本轮 E2E 采「已中断」代表终态 + 重新发起，其余未逐一截图。 |
| 审批 `expired` / `cancelled` 终态 | 不属本轮点名的 1.2 必采状态；队列/卡片 E2E 有迟到 409/过期交互单测与 `assistantSyncApproval.ts` 单测，未单独采图。 |
| 书级同步 `source_removed` 有实际条目 | 本次 evidence 夹具该组 `count=0`（页面显示 `0 条 · 查看`），未采到具体条目；`BookScopeSyncPanel.test.tsx` 覆盖「来源不再提供（保留本地副本）」文案与本地副本快照。`hidden`（官方不可见）组已真实展开在 `real-kb-sync-conflict-select.png`。 |
| 画像弹窗内敏感提案确认/拒绝/修改后写入 的页面级终态 | pending 四按钮已在 `4.1-writer-profile-proposal.png`；提交走真实 `getAssistantSyncRuntime(projectId).manager.postCommand`（`profile-proposal-*`），其 service 层与 InteractionCard 同一状态机由 `assistant-sync-v2-cards.spec.ts` 的真实命令 e2e 和单测覆盖。画像弹窗中的提交未单采终态图。 |
| 写作记忆「删除」内联确认、项目决定清空（无批量清空）、画像「保存画像」成功态 | 这些交互不在本轮点名必采状态内或只做 DOM/单测覆盖（`WritingMemoryPanel.test.tsx` / `ProfileModal.management.test.tsx`）；本轮采了停用/恢复/清空（含确认）。 |
| 团队/代理多窗口自动收敛、SSE 重连（reconnecting）、限流等瞬态 | 以 E2E 行为断言覆盖（cards 多窗口用例、parity 断线用例），无稳定单帧可截；与本轮「状态图集」要求无关。 |

## 5. 本轮验证结果

- `client/frontend/e2e/assistant-sync-*.spec.ts` + `assistant-sync-account-cleanup.spec.ts` +
  `agent-harness-v2-ui-evidence.spec.ts` + `login-expiry-notice.spec.ts`（隔离栈）：
  **55 passed**（2.4m，`--reporter=line`，exit 0）。
- 本轮改动的 e2e 文件（均只加截图调用 / 夹具响应 / 断言，不改变原业务路径；新增 3 个用例）：
  - `assistant-sync-v2-queue.spec.ts`（截图 helper + 队列/held/并发状态截图）
  - `assistant-sync-v2-smoke.spec.ts`（编辑/保存/移除截图）
  - `assistant-sync-v2-cards.spec.ts`（superseded、记忆六态、只读历史、新增终态投影用例）
  - `assistant-sync-v2-history.spec.ts`（列表/只读/阻塞/清空）
  - `assistant-sync-v2-write-effect.spec.ts`（覆盖提示/回执/撤销/冲突）
  - `assistant-sync-v2-parity.spec.ts`（新增计划终态+重新发起用例；历史分页截图）
  - `agent-harness-v2-ui-evidence.spec.ts`（4.1 记忆/同步/画像交互截图 + 夹具动作响应）
  - `assistant-sync-account-cleanup.spec.ts`（pending 截图）
  - **新增** `login-expiry-notice.spec.ts`（401 → 登录过期提示）
- `cd client/frontend && node scripts/design-lint.mjs`：严格扫描（strictGlobs 已回退两原型项）exit 0。
- `git status` 仅含：docs/design-c 的撤回/图集/ADJUSTMENTS，docs/arc/captures 的 `real-*` 新图与旧 proto 删除，
  e2e 上述 spec 改动 + `login-expiry-notice.spec.ts`，以及 `design-vocab.mjs` 回退；无产品源码/openspec 改动。
