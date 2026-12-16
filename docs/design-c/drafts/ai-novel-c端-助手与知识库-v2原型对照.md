# 写作助手对话 × 知识库 / 记忆同步 · v2 原型对照

> 2026-12-16。对应 `c-agent-client-sync` 1.2 与 `c-agent-kb-memory` 4.1 的「原型」交付。
> 本文是**对照说明**（不是产品实现变更）。两份原型均为**可交互 HTML**：
>
> - `docs/design-c/prototypes/ai-novel-c端-写作助手对话-原型.html`
> - `docs/design-c/prototypes/ai-novel-c端-知识库记忆-原型.html`
>
> 两者自包含（内联 CSS + 原生 JS，无外部依赖、无构建），直接双击 `file://` 打开即可；
> 已列入 `client/frontend/scripts/design-vocab.mjs` 的 `strictGlobs`，`npm run design:lint`
> 严格扫描通过。截图在 `docs/arc/captures/agent-harness-v2/proto-*.png`（18 张）。
> ADJUSTMENTS 登记见本文 §6 指向的 2026-12-16 新条目。

## 0. 怎么用（快速）

**助手对话原型**（左栏 7 个场景，右侧模拟 1280 宽应用壳层；下方演示条切换状态）：

1. `队列四态与暂停继续` — 下方 `queued / paused / held_after_restart / held_after_logout` 切换；`状态原因` 下拉切换
   `user_stop / run_failed / budget_exhausted / thread_busy / concurrency_wait`；勾「当前有活跃回复（阻断继续）」
   看禁用 + 提示；每条可「编辑 → 保存/取消」（空文本报错）与「移除」；按钮「继续这一条」「全部继续」看回执。
2. `审批 superseded` — 旧卡只读、新卡追加。点旧卡空白 → 失效提示；「查看新的授权卡」→ 新卡聚焦；
   新卡「允许 / 拒绝」→ 徽标变终态；「重置本场景」。
3. `记忆确认 / 敏感画像提案 六态` — 下方切换卡片类型与 `pending / approved / denied / expired / superseded / withdrawn`；
   pending 卡上「确认并记住」「不记住」「修改 → textarea → 按修改后的内容确认」「撤下」；
   画像类型下按钮换成「确认并写入画像 / 不写入 / 按修改后的内容写入画像」。改后再确认会出现
   「已按你的修改记住：…」与可折叠「原提案」。
4. `计划卡终态与「重新发起」` — 执行中 / 已中断 / 已停止 / 本轮失败 / 达到用量上限；点「重新发起」只把
   含固定检查语的说明填入底部输入框并聚焦（不发送）；点「发送」只是演示，不会真的创建 run。
5. `历史会话：分页 / 当前标记 / 只读` — 列表 3 条 + 「加载更多」；当前徽标；「查看」进入只读历史（输入区禁用）；
   「继续此对话」设为当前；勾「模拟当前有运行 / 待处理队列」后继续 → 固定拒绝文案 + 查看出口；
   「清空这段对话」→ 固定确认弹层（正文/按钮照实现）。
6. `非阻塞覆盖提示 · 两个动作分离` — 中间表单顶部为覆盖提示与「载入我的未保存草稿」；右栏「写入回执」卡片里
   是独立的「撤销助手这次更新」；勾「模拟版本冲突」后撤销提示冲突并给「重新载入」。两个动作可轮换点按。
7. `账号已删除清理页 · 普通登录过期` — `pending / failed / done / login` 四态切换；failed「重试清理」→ done；
   登录过期独立卡片（不出现账号已删除/清理文案）。

**知识库 / 记忆同步原型**（左栏 4 个场景；设置页左栏「书级知识 / 写作记忆」也可点）：

1. `书级知识同步` — 六组固定标签 + 真实计数（5 条来源变化）；点分组头展开/收起；非冲突项勾选、
   「全选可同步项」（不含冲突）；冲突组三选一（保留本地 / 采用新源 / 另存新源）；「应用所选」→ 回执
   `已同步 N 条；保留本地 M 条；另存 K 条`；固定「官方来源当前不可见…」提示。
2. `写作记忆` — 三组投影与计数；条目「停用 / 恢复 / 删除（内联确认）/ 定位」；「清空用于正文的规矩」与
   「清空对话笔记」各有内联确认；「项目决定」明确「只逐条停用/删除，无批量清空」；底部画像摘要 + 打开入口。
3. `记忆确认 / 敏感画像提案` — 与助手原型同一状态机副本；卡片类型/状态切换器 + pending 四动作 +
   修改后确认 + 终态只读。
4. `作家画像` — 5 个分区 textarea；「保存画像」「一键清空」「暂停画像学习 / 恢复画像学习」；画像状态行与清除水位；
   「敏感画像提案（1）」卡可「确认并写入画像 / 不写入 / 修改后确认 / 撤下」；弹窗可滚动。

## 1. client-sync 1.2 → 原型位置 → 真实证据

| 要求状态 | 原型 section / 交互 | 真实实现证据 | 一致性 / 已知差异 |
|---|---|---|---|
| 队列四态 `queued / paused / held_after_restart / held_after_logout` | 助手原型 §01；演示条四个状态按钮 + 原因下拉 + 活跃回复阻断开关 | **无独立实现截图（缺素材）**。文案逐字对齐 `src/lib/assistantSync/assistantSyncQueue.ts`（`queueSummaryText` / `queueItemStatusLabel`）与状态目录 `ai-novel-c端-写作助手对话-状态原型.md` §1；dock 壳层见 `4.1-memory-confirm-cards-pending.png` | 一致（文案、四态名、原因）。差异：原型状态在本页内存；真实由服务端快照/事件推进，多窗口收敛未演示 |
| 队列编辑 / 移除 | §01 每条 `编辑 → textarea（保存/取消）`、`移除` | 无截图；`AssistantSyncQueue.tsx`（`已保存这条待处理消息。` / `已移除这条待处理消息。` / `待处理消息不能为空。`）+ `AssistantSyncQueue.test.tsx` | 一致；差异：原型不回显服务端 command id / 失败重试 |
| 逐条继续 / 全部继续 | §01 `继续这一条`、`全部继续（N 条）`；有活跃 run 时禁用 + `当前回复还未结束，等它结束后再继续。` | 无截图；`AssistantSyncQueue.tsx` 固定回执：`已继续这一条；其余 N 条仍保持暂停，不会自动发送。` / `已恢复队列，将按顺序自动发送。` | 一致；差异：原型继续后只改本地队列（逐条继续会从队列移除被继续项，全部继续置 queued） |
| 审批 `superseded`：旧卡只读 + 新卡追加 | 助手原型 §02；旧卡虚线 +「已失效 · 需重新确认」+ 正文/「由新的授权卡替代」+「查看新的授权卡」；点旧卡 →「这张授权卡已经失效，请查看新的授权卡。」；新卡带「内容已变化，请重新确认。」「由上一张授权卡更新而来」+ 允许/拒绝 | **无实现截图（缺素材）**。文案逐字对齐 `src/lib/assistantSync/assistantSyncApproval.ts`、`Aui2Dock.tsx` 的 GateCard 与状态目录 §2 | 一致；差异：未模拟允许/拒绝后的工具执行与回执，也未画 expired/cancelled 对照卡 |
| 记忆确认 / 敏感画像提案六态（含修改后确认） | 助手原型 §03（类型 + 状态切换）；知识库原型 §03 同状态机 | 真实截图：`4.1-memory-confirm-cards-pending.png`（写作规矩确认 pending 四按钮）、`4.1-memory-profile-proposal-card.png`（敏感画像提案四按钮）；文案对齐 `assistantSyncInteraction.ts` / `chatAdapter.ts` 的 `INTERACTION_*` 与状态目录 §3；`Aui2DockSyncV2.test.tsx`、cards e2e 已绿（前一轮验证） | 一致：六态徽标、四按钮、kind 专用文案、脚注、修改 hint、终态只读、原提案折叠。差异：原型状态切换不经过服务端命令；approved-edited 截图由原型本页点击产生 |
| 计划卡终态 +「重新发起」只预填 | 助手原型 §04；五种状态；终态未完成项「未完成」；「重新发起」→ 底部 textarea 预填（`请重新发起这个计划。\n先检查当前进度，不要重复已完成内容。\n还有 2 件没做：…`）并聚焦 | **无实现截图（缺素材）**。文案对齐 `chatAdapter.ts` 的 `PLAN_TERMINAL_COPY` / `buildPlanRestartPrefill` 与状态目录 §4 | 一致：未自动发送、不续跑、卡片保留终态。差异：原型「发送」按钮仅演示回执；只读历史下不提供重新发起未画 |
| 历史会话分页 / 当前标记 / 只读 | 助手原型 §05；列表 3 条 +「加载更多」→ 5 条；当前徽标；「查看」只读详情（输入区禁用 +「当前会话是只读历史，不能发送消息。」）；继续/清空确认 | **无实现截图（缺素材）**；文案对齐 `assistantSyncHistory.ts`（`CONTINUE_SESSION_*`、`CLEAR_ARCHIVED_*`）与状态目录 §5；历史只读 e2e 存在（`assistant-sync-v2-history.spec.ts`，本轮未跑） | 一致；差异：分页用本地数组模拟（实现为稳定游标 + 加载更多）；继续后的服务端快照刷新未接；线程忙拒绝有演示开关 |
| 非阻塞覆盖提示 · 两动作分离 | 助手原型 §06；中间表单上方提示 +「载入我的未保存草稿」；右栏「写入回执」里「撤销助手这次更新」；helper 文案照实现；版本冲突开关 | **无实现截图（缺素材）**；文案对齐 `localDraftSnapshots.ts`（`DRAFT_LOADED_NOTICE` / `DRAFT_LOAD_HELPER`）、`DraftCoveragePrompt.tsx`、`assistantSyncEffect.ts`（撤销回执/冲突）与状态目录 §6 | 一致：不等待确认/不暂停 run、两动作互不替代、冲突不覆盖 + 重新载入。差异：不写服务端 undo_effect、不模拟仅内存快照的生命周期 |
| 账号已删除清理页（pending/failed/done）与普通登录过期 | 助手原型 §07；`清理中 / 清理失败 / 完成 / 普通登录过期` 切换；failed「重试清理」→ done | 真实截图：`4.3-account-cleanup-failed.png`、`4.3-account-cleanup-done.png`（pending 截图本轮原型 `proto-1.2-account-cleanup-pending.png` 为原型）；文案对齐 `AccountCleanupPage.tsx` 与状态目录 §7。普通登录过期**无实现截图（缺素材）** | 清理三态与文案一致；登录过期提示「登录已过期，请重新登录。」取自实现/auth 到期文案。差异：原型不会自动轮询清理进度，登录只是演示页 |

### 1.2 覆盖到的其它状态（同屏，非单独截图）

- 队列四态的完整固定摘要句（含 `concurrency_wait` 并发等待句、`run_failed`、`budget_exhausted`、重启/退出句）都可切换显示。
- 计划终态说明：已中断 / 已停止 / 本轮失败 的固定终态 note；达到用量上限的简化 note。
- 历史清空确认弹层、线程忙固定的「继续此对话」拒绝文案与查看出口（点按后可见）。

### 1.3 未纳入本次原型的 1.2 状态（残余）

状态目录里还有、但本次 1.2 任务点名的必需项之外的内容未逐一画：
队列满（`queue_full`）与「查看队列」出口、后台 run 摘要与按 run 停止、审批 `expired` / `cancelled`、
run 终态横幅、`interaction` 关联的 409/重复点击重试态、`/new` / `/compact` 回执、档位 `grants.changed`、
线程切换/断线重连提示等。它们仍在状态目录与既有组件/契约测试中，可作为下一轮原型补充。

## 2. kb-memory 4.1 → 原型位置 → 真实证据

| 要求状态 | 原型 section / 交互 | 真实实现证据 | 一致性 / 已知差异 |
|---|---|---|---|
| 书级同步入口（唯一入口「设定 › 书级知识」） | 知识库原型 §01：设置左栏 active「书级知识」，徽标「有 5 条来源变化待确认」；场景条/左栏都可直达 | `4.1-book-scope-sync-panel.png`（真实左栏入口 + 徽标 + 面板标题） | 一致；原型把「来源变化」条数从真实截图的 4 条改为 5 条（为了覆盖来源不再提供组）；这是演示数据差异 |
| 差异预览（六组 + 真实计数） | §01 六组固定标签/计数；点击组头展开/收起；只读预览、默认不勾选 | `4.1-book-scope-sync-panel.png`（折叠态六组）；明细文案与动作对齐 `BookScopeSyncPanel.tsx` 的 `BOOK_SYNC_GROUP_LABELS` / `GROUP_DESC` / `SYNC_ITEM` 渲染与 `BookScopeSyncPanel.test.tsx` | 一致；差异：原型是本地数据，不请求 preview/apply 接口；「应用所选」后不重新拉取 preview |
| 本地冲突预览（逐条三选一） | §01 打开「本地已修改 · 需选择」→ radio「保留本地 / 采用新源 / 另存新源」；冲突项不参与全选；选中计入「已选」；应用回执保留本地/另存计数 | 真实截图里冲突组为折叠态（`4.1-book-scope-sync-panel.png` 只显示组名 + 1 条）；明细取自 `BookScopeSyncPanel.tsx` 的 `CONFLICT_ACTION_LABELS` 与测试 | 一致：不默认选中、逐条选择、`keep_local / adopt_source / save_as_new`。差异：原型「另存新源」只给回执；不生成实际新条目拷贝 |
| 官方不可见提示 | §01 顶部 notice 固定句；`hidden` 组里条目徽标「来源当前不可见（保留本地副本）」，after 为空只显示「当前来源：…」与本地副本 | `4.1-book-scope-sync-panel.png`（顶部 notice 逐字） + `BookScopeSyncPanel.tsx` 的 `source_hidden` / `source_removed` 文案 | 一致；差异：无 |
| 书级记忆管理（分组 / 停用 / 清除） | §02 三组（用于正文 / 只用于对话的笔记与项目决定 / 已停用已清除）；逐条停用/恢复/删除；按组清空带内联确认；条目显示 kind、当前状态、版本、来源、更新时间、原因；底部画像摘要 | `4.1-writing-memory-panel.png`（真实面板分组与计数、清空入口、条目状态与版本） + `WritingMemoryPanel.tsx` 的固定文案 + `WritingMemoryPanel.test.tsx` | 一致；差异：原型删除/清空后仅在本地数组移除/改状态，真实实现每次成功重拉服务端投影；原型「定位」只做高亮 |
| 记忆确认 / 敏感画像提案 | §03 与助手原型同状态机；画像类型下按钮「确认并写入画像 / 不写入 / 按修改后的内容写入画像」 | `4.1-memory-confirm-cards-pending.png`、`4.1-memory-profile-proposal-card.png`；文案见 `assistantSyncInteraction.ts` | 一致；差异：不触发真实 interaction 命令；卡片放在设置页的对话卡预览里 |
| 画像状态（暂停 / 清空 / 敏感提案） | §04 弹窗：画像状态（有效 / 已暂停学习 / 已清空 / 暂无内容）、学习开启/已暂停、清除水位、5 分区、保存/清空/暂停、敏感画像提案卡（四动作 + 修改后确认） | `4.1-writer-profile-modal.png`（状态与分区、三个按钮）、`4.1-writer-profile-proposal.png`（敏感提案四按钮）；`ProfileModal.tsx` 文案与 `ProfileModal.management.test.tsx` | 一致；差异：原型弹窗 560 宽（真实 480，为同屏展示字段），清除水位用示意时间，保存/清空/暂停只改本地状态 |

## 3. 真实截图缺素材的清单与处理

本轮开始时 `docs/arc/captures/agent-harness-v2/` 只覆盖了部分实现状态。以下状态**没有现成实现截图**，
原型按状态目录（`ai-novel-c端-写作助手对话-状态原型.md`）与实现源码的固定文案/类名做，并在原型下方的
「真实截图」备注里逐场景注明：

- 队列四态 / 队列项 / 继续回执（`assistantSyncQueue.ts`）
- 审批 superseded 旧卡+新卡（`assistantSyncApproval.ts`、`AuiDock.tsx`）
- 计划卡终态 + 重新发起（`chatAdapter.ts` 的 `PLAN_TERMINAL_COPY` / `buildPlanRestartPrefill`）
- 历史会话列表 / 只读详情 / 清空确认（`assistantSyncHistory.ts`）
- 覆盖提示两动作 + 版本冲突（`localDraftSnapshots.ts`、`DraftCoveragePrompt.tsx`、`assistantSyncEffect.ts`）
- 普通登录过期提示（状态目录 §7 与 `auth` 到期文案）
- 书级同步的冲突明细/展开态（真实截图为折叠态；`BookScopeSyncPanel.tsx`）

有真实截图可直接对照的状态（用于视觉/文案校准）：

- `4.1-writing-memory-panel.png`、`4.1-book-scope-sync-panel.png`
- `4.1-memory-confirm-cards-pending.png`、`4.1-memory-profile-proposal-card.png`
- `4.1-writer-profile-modal.png`、`4.1-writer-profile-proposal.png`
- `4.3-account-cleanup-failed.png`、`4.3-account-cleanup-done.png`

## 4. 关键视觉 / 文案对齐口径

- 色彩只用 `docs/design-c/prototypes/CLAUDE.md` §2 的 oklch token 与 `color-mix` 派生；无裸 hex / rgb / 外部资源 / emoji。
- 字体：标题宋体栈 `--font-display`、正文系统栈 `--font-body`、数字等宽 `--font-mono`。
- 按钮词汇复用 `.btn / .cd-btn` 与 `.pill / .cd-badge` 的角色语义：主操作=墨绿实底，危险/失败=err，提示=warn，成功=ok。
- 原型外侧的「文档头 / 场景导航 / 演示条 / 备注」是设计工件脚手架，不属于产品页面（与 docs/design-c 其它 draft 原型一致）。

## 5. 与实现的有意偏差（全部见 ADJUSTMENTS）

1. **数据是本地状态**：两份原型不调用后端、不写存储；所有回执/状态只在本页内存，刷新回到初始。真实实现的
   队列、审批、interaction、计划终态、历史、同步预览/应用、记忆管理、画像都由服务端快照/命令驱动。
2. **壳层尺寸**：原型应用窗 720 高、右 dock 426 宽（助手）/ 286 宽（知识库）；真实截图 dock 约 350 宽。
   目的是在 1440 视口内同时呈现状态面板与演示条。
3. **助手场景的中间正文区是示意**（「这本书怎么开始？」空书态 / 覆盖提示时的卷纲表单），不实现完整写作台。
4. **知识库原型的右 dock** 只做设置页的静态助手占位（不是本任务范围），不加 `v2` 实时连接。
5. **画像弹窗宽 560**（真实 480）：为了在同一屏展示 5 个分区、三个按钮与敏感提案标题；真实弹窗内部滚动。
6. **首次出现/消失的动效从简**：原型用即时 `render()`；真实有 180–200ms 进度动画、清理轮询节流等。
7. **真实缺素材状态按源码文案绘制**（见 §3），没有冒称有实现截图为证。

## 6. ADJUSTMENTS

已在 `docs/design-c/prototypes/ADJUSTMENTS.md` 末尾新增
**2026-12-16 · 写作助手对话与知识库记忆可交互原型（补齐 client-sync 1.2 / kb-memory 4.1 原型残余）**，
覆盖：两份原型的受影响屏/状态、与实现及上一轮「无原型」条目的关系、上述偏差、共享段零改动、
以及「非 design:check parity 基线，不进像素矩阵」的边界。

## 7. 本轮验证记录

- `design:lint`（proceed from `client/frontend`）：`node scripts/design-lint.mjs`
  → `design:lint — 严格扫描 32 个文件，存量统计 487 个文件`，无违规，exit 0。
  （新增两份原型列入 `strictGlobs`，未添加任何任意值登记/豁免。）
- HTML 内联 JS 语法：抽取 `<script>` 后 `node --check` → 两个文件均 `JS syntax OK`。
- Playwright 点按自测（Chromium，`file://` 打开）：
  - 助手原型：队列编辑空值报错/保存取消/移除/继续一/继续全部/四态切换/活跃 run 禁用；审批旧卡点击提示、查看新卡、
    允许；记忆修改后确认与原提案折叠、kind/profile 切换、六态切换；计划重新发起预填与聚焦、无自动发送；
    历史加载更多、只读、线程忙拒绝、继续、清空；草稿载入/撤销/冲突/重新载入；清理三态、登录过期。
    结果：全部断言通过，无 pageerror / console error。
  - 知识库原型：同步分组展开、全选（不含冲突）、冲突三选一、应用回执、另存新源回执；记忆停用/恢复/删除确认/
    按组清空确认与计数变化；确认卡六态与修改后确认；画像保存/暂停/清空/提案修改确认/拒绝/空值报错；
    结果：全部断言通过，无 pageerror / console error。
- 截图：`docs/arc/captures/agent-harness-v2/proto-*.png` 共 18 张（清单见 §8）；本轮用 `read_image` 检查了
  `proto-kb-sync.png`、`proto-kb-sync-conflict.png`、`proto-kb-profile-proposal.png`、`proto-kb-confirm-profile-proposal.png`、
  `proto-1.2-queue-states.png`、`proto-1.2-approval-superseded.png`、`proto-1.2-plan-restart.png`、
  `proto-1.2-history.png`、`proto-1.2-draft-coverage.png` 等关键张，文案可见、无布局截断（滚动区/弹窗内的
  其余内容可在原型中滚动查看）。
- 临时 Playwright 采集/自测脚本放在 `/tmp`，未入库；截图与原型文件已入库（未提交）。

## 8. 截图清单（18 张，`docs/arc/captures/agent-harness-v2/`）

| 文件 | 内容 |
|---|---|
| `proto-1.2-queue-states.png` | 队列 paused 默认态（摘要、继续按钮、3 条队列项与编辑/移除、状态切换条） |
| `proto-1.2-approval-superseded.png` | 审批旧卡（失效只读）与新卡（内容已变化，重新确认） |
| `proto-1.2-memory-six-states.png` | 记忆确认卡 pending + 六态切换器（写作规矩） |
| `proto-1.2-memory-approved-edited.png` | 修改后确认的 approved-edited（原提案折叠） |
| `proto-1.2-plan-restart.png` | 计划已中断 + 重新发起后预填输入框（聚焦、未发送） |
| `proto-1.2-history.png` | 历史会话列表、当前标记、加载更多 |
| `proto-1.2-history-readonly.png` | 归档会话只读详情 + 输入区禁用 |
| `proto-1.2-draft-coverage.png` | 覆盖提示 + 载入草稿 / 写入回执里的撤销动作 |
| `proto-1.2-account-cleanup.png` | 账号已删除清理失败页 + 重试清理 |
| `proto-1.2-account-cleanup-pending.png` | 清理中 pending |
| `proto-1.2-login-expired.png` | 普通登录过期页 |
| `proto-kb-sync.png` | 书级知识同步总览（入口徽标、六组计数、官方不可见提示） |
| `proto-kb-sync-conflict.png` | 冲突组展开 + 三选一 + 全选（不含冲突）+ 已选 5 条 |
| `proto-kb-memory.png` | 写作记忆分组管理（用于正文 / 只用于对话 / 停用已清除） |
| `proto-kb-memory-clear-confirm.png` | 清空用于正文的写作规矩内联确认 |
| `proto-kb-confirm-profile-proposal.png` | 知识库原型中的敏感画像提案 pending 卡 |
| `proto-kb-profile.png` | 作家画像弹窗（状态、分区、保存/清空/暂停） |
| `proto-kb-profile-proposal.png` | 画像弹窗滚动到敏感提案卡（四动作） |

## 9. 残余（如实）

- 两份原型是**状态演示**，不是 `design:check` 的像素对照基线；没有与真实实现做 pixelmatch（也不在
  `design:check` 的 parity 矩阵里）。真实截图对照是「文案/结构/视觉语言」级，不是逐像素。
- 真实截图仍缺的状态见 §3；本轮没有回去补拍真实实现截图（只产出原型截图）。
- §1.3 列出的 1.2 其它状态未纳入（队列满、按 run 停止、审批 terminal 其它两态、`/new`/`/compact` 等）。
- 原型中的 `aria` / 键盘可达只做了按钮原生语义与基础 focus outline，未做完整焦点圈与屏幕阅读器自测。
- 未改任何生产代码，未改 openspec 勾选，未提交。
