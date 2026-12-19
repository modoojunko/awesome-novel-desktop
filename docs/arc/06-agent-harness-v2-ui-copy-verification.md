# c-agent-runtime-sqlite 4.3 · 迁移 / 删除 / 备份 UI 文案与同步契约验证

> 日期：2026-12-16。工作树 `ai-novel-wt-agent-harness`，分支 `c-agent-harness-v2`。
> 只做验证：**未改生产代码**。新增/改动仅为测试与取证截图：
> `client/frontend/e2e/agent-harness-v2-ui-evidence.spec.ts`（新）、
> `client/frontend/e2e/assistant-sync-v2-cards.spec.ts`（只加截图附件）、
> `docs/arc/captures/agent-harness-v2/*.png`、本文件。**未勾 openspec、未提交、未 push**。

## 0. 结论（给 lead 的可勾判断）

**4.3 可勾。** 任务列出的 9 项 UI/文案/同步契约都能对上实现位置，并有本轮实际绿测 +
隔离栈页面截图；`design:lint` exit 0；契约测试（前端 vitest + 后端 pytest）全绿。

残余（不阻塞 4.3，但需如实登记）：

1. 本批**没有可交互 HTML 原型 / 像素对照**（`ADJUSTMENTS.md` 2026-12-16 条已登记）；
   本轮截图是隔离栈里真页面的**功能取证截图**，不是与设计原型的像素 diff。
2. 截图中的「恢复预览 / 助手迁移记录 / 账号清理 / 记忆与画像面板」数据是
   `page.route` 固定夹具（状态可重复、不改库）；页面壳层、书架/书页、书名为真实
   隔离栈里的新建测试账号与书。各状态的转换由本文件 §1/§2 的自动化测试证明。
3. 「头像」一项在任务原文/规格里没有独立条款，本轮按迁移告知弹窗的
   **「角色卡 N 张 · 含头像」** 既有计数文案取证（截图见 §2.7）；如 lead 指的是
   别的头像状态，请另点名。
4. 未跑整仓 e2e；只跑了本项相关的 3 个 spec 与新增取证 spec。

## 1. 实际运行的验证（命令 / 结果）

均在对应工作树目录下执行，2026-12-16。

### 1.1 前端单测（vitest）

```bash
cd client/frontend
node_modules/.bin/vitest run \
  src/lib/assistantMigration.test.ts src/__tests__/assistantMigrationPanel.test.tsx \
  src/__tests__/AccountCleanupPage.test.tsx src/hooks/useAccountCleanup.test.tsx \
  src/lib/accountCleanup.test.ts src/lib/assistantSync/protocol.test.ts \
  src/components/novel/chat/AssistantSyncQueue.test.tsx \
  src/__tests__/WritingMemoryPanel.test.tsx src/__tests__/ProfileModal.management.test.tsx \
  src/__tests__/CharacterManager.cogHints.test.tsx src/__tests__/novelListPage.test.tsx \
  src/__tests__/restoreModal.test.tsx src/__tests__/carryDialog.test.tsx \
  src/__tests__/legacyMigrateModal.test.tsx src/__tests__/Aui2DockSyncV2.test.tsx \
  src/__tests__/BookScopeSyncPanel.test.tsx src/__tests__/settingsBookScopeEntry.test.tsx \
  src/__tests__/settingsWritingMemoryEntry.test.tsx
```

结果：**18 files / 276 tests passed**，exit 0。

同步/队列契约另跑整目录：

```bash
node_modules/.bin/vitest run src/lib/assistantSync
```

结果：**16 files / 192 tests passed**，exit 0（`protocol.test.ts`、
`assistantSyncManager.test.ts`（含 scope 事件字段/游标）、`assistantSyncAuth.test.ts`、
`assistantSyncQueue.test.tsx` 等全在）。

### 1.2 design:lint

```bash
cd client/frontend && node scripts/design-lint.mjs
```

结果：**exit 0**，输出首行 `design:lint — 严格扫描 30 个文件，存量统计 490 个文件`，
之后是冻结存量观察（无阻断项）。

### 1.3 后端契约测试

```bash
cd client/backend
/Users/modoojunko/Desktop/coding/ai-novel/client/backend/.venv/bin/python -m pytest \
  tests/test_agent_policy_cross_change_contract.py tests/test_backup_agent_v10.py \
  tests/test_agent_book_cleanup_service.py tests/test_agent_migration_entry.py \
  tests/test_agent_migration_record_service.py tests/test_agent_backup_binding_service.py \
  tests/test_agent_account_service.py tests/test_assistant_memory_kind.py \
  tests/test_assistant_memory.py tests/test_assistant_memory_clear.py \
  tests/test_memory_management_api.py tests/test_chapter_writer_context.py \
  tests/test_writing_rules_generation_e2e.py -q
```

结果：**137 passed, 5 skipped in 17.28s**，exit 0。
5 个 skip 全部是 `test_chapter_writer_context.py` 里**原本就存在**的
「无模板源（PROMPT_PACK_DEV_DIR/sibling 提示词仓）」跳过项（`conftest.py` 的既
有条带口径），与本项无关；新增的写作规矩隔离测试与生成 e2e（后两项）**未跳过、
实际通过**。

### 1.4 隔离栈 e2e / 截图

隔离栈状态（`client/frontend/e2e/assistant-sync-v2-env.sh status`）：
vcs-e2e-client-backend Up（18081）、vite 15174 → 200。只连隔离栈，未碰共享栈。

```bash
cd client/frontend
E2E_BASE_URL=http://127.0.0.1:15174 \
E2E_S_API=http://127.0.0.1:19001/api/web \
E2E_CLIENT_DATA=.../.docker-data-verify-client-sync/client \
E2E_CLIENT_CONTAINER=vcs-e2e-client-backend \
npx playwright test e2e/agent-harness-v2-ui-evidence.spec.ts --reporter=list
```

结果：**6 passed (12.5s)**。用例（每例都出截图到 `docs/arc/captures/agent-harness-v2/`）：

| 用例 | 截图 |
|---|---|
| 4.3 账号清理 failed → retry → done | `4.3-account-cleanup-failed.png` / `4.3-account-cleanup-done.png` |
| 4.3 删书确认 | `4.3-book-delete-confirm.png` |
| 4.3 恢复备份预览（含助手 / 旧备份缺段） | `4.3-restore-preview-has-assistant.png` / `4.3-restore-preview-old-backup-missing.png` |
| 4.3 助手数据迁移（计数/未完成/重试/无回滚说明） | `4.3-carry-dialog-manifest-avatar.png` / `4.3-assistant-migration-partial-failed.png` |
| 4.1 写作记忆 + 书级知识同步 | `4.1-writing-memory-panel.png` / `4.1-book-scope-sync-panel.png` |
| 4.1 作家画像（状态/敏感提案） | `4.1-writer-profile-modal.png` / `4.1-writer-profile-proposal.png` |

另：

```bash
# 既有账号清理 e2e（纯 route 桩）——2 passed (4.3s)
npx playwright test e2e/assistant-sync-account-cleanup.spec.ts
# 记忆确认四动作 + 敏感画像提案（真实 v2 API + 隔离 DB seed）——1 passed (5.3s)
npx playwright test e2e/assistant-sync-v2-cards.spec.ts -g "记忆确认四动作"
```

本轮在该既有 cards 用例中只**追加了截图附件**（`4.1-memory-confirm-cards-pending.png`、
`4.1-memory-profile-proposal-card.png`），未改它任何断言/数据 seed。
取证 spec 会在隔离栈新建临时账号/书，收尾恢复 config 并清理测试书（既有 smoke 同款
`cleanupSessionNovels` + `writeConfigAtomic`）。

## 2. 逐项证据（4.3 原文）

### 2.1 对话记录计数

- 实现：`client/frontend/src/lib/assistantMigration.ts:198`
  `assistantMigrationCountsSentence()` 固定输出
  `…段对话、…条书级记忆、…条书级决策、…份画像`；
  `AssistantMigrationPanel` 的迁移记录行用
  `对话 {n} · 书级记忆 {n} · 书级决策 {n} · 画像 {n}`。
- 测试：`src/lib/assistantMigration.test.ts`、`src/__tests__/assistantMigrationPanel.test.tsx`
  （本轮 18-file run 内通过）；后端真实计数落库见
  `tests/test_agent_migration_record_service.py` / `test_agent_migration_entry.py`。
- 截图：`4.3-assistant-migration-partial-failed.png` 底部记录行可见
  `对话 2 · 书级记忆 5 · 书级决策 1 · 画像 1`；顶部 `4.3-carry-dialog-manifest-avatar.png`
  可见三块既有候选计数（作品 2 本 / 模型配置 1 条 / 角色卡 2 张）。

### 2.2 失败出口

- 实现：`assistantMigrationHeadline()`（`assistantMigration.ts:210`）按
  `partial_failed / failed / pending_books` 出固定文案；`AssistantMigrationPanel`
  在同一结果块里给「查看未完成项」与「重试」（`data-testid="assistant-migration-retry"`），
  没有第二个迁移入口/第四块。
- 测试：`src/lib/assistantMigration.test.ts` 的固定文案用例；
  `src/__tests__/assistantMigrationPanel.test.tsx` 的重试/未完成项用例；
  `tests/test_agent_migration_entry.py`、`test_agent_migration_record_service.py`。
- 截图：`4.3-assistant-migration-partial-failed.png` 可见
  「作品、模型配置、角色库已完成迁移；助手数据有 1 项未完成…」、原因、展开后的
  未完成项和「重试」按钮。

### 2.3 无旧版回滚声明

- 实现：`assistantMigration.ts:9/11` 两个固定常量；
  `ASSISTANT_MIGRATION_PREFACE`「…旧版只能继续使用作品、模型配置和角色库，
  不能查看或带回助手数据。」；`ASSISTANT_MIGRATION_BOUNDARY`
  「作品、模型配置、角色库可在旧版本继续使用；…旧版本无法查看或带回。」
  没有「可回退/可回滚到旧版助手数据」的承诺。
- 测试：`src/lib/assistantMigration.test.ts` 72–75 行断言两条文案逐字；
  `src/__tests__/legacyMigrateModal.test.tsx` / `carryDialog.test.tsx` 亦跑过。
- 截图：`4.3-carry-dialog-manifest-avatar.png` 可见
  「旧文件一个字不动 — 上一版的数据文件原位保留；…旧版无法查看或带回。」及
  `4.3-assistant-migration-partial-failed.png` 的固定 preface/boundary。

### 2.4 删书助手数据清单

- 实现：`client/frontend/src/pages/NovelListPage.tsx:122` `novelDeleteDescription()`：
  「…该书的助手对话、书级记忆与决策也会一并删除，无法恢复。」
  （有封面时另带「当前封面也会一并删除」）。
- 测试：`src/__tests__/novelListPage.test.tsx` 对 `novelDeleteDescription(true/false)` 与
  弹窗文案断言（本轮通过）；后端删书清理矩阵 `tests/test_agent_book_cleanup_service.py`
  （本轮通过）。
- 截图：`4.3-book-delete-confirm.png` 可见删书弹层正文的助手数据清单。

### 2.5 备份是否含助手记录

- 实现：`RestoreModal.tsx:52` `restoreAssistantMessage()`，优先用服务端
  `assistant.message`，否则按 `assistant_present` 出两条固定句。
- 测试：`src/__tests__/restoreModal.test.tsx` 的「助手数据预览/旧备份缺段」段
  （421 行起）；后端 `test_backup_agent_v10.py`（含 manifest 记录是否含助手）。
- 截图：`4.3-restore-preview-has-assistant.png` 显示「助手数据」及
  「此备份包含助手记录，将补充到本机；不会删除本机现有助手记录。」

### 2.6 旧备份缺段两种文案

- 实现：`restoreAssistantMessage()` 对 `assistant_present === false` 分
  `local_assistant_present` true/false 两文案。
- 测试：`restoreModal.test.tsx:422–467` 逐字覆盖
  「此备份不含助手记录；本机现有助手对话、决策、记忆与画像未改动。」与
  「此备份不含助手记录，本机助手数据仍为空。」（均通过）。
- 截图：`4.3-restore-preview-old-backup-missing.png` 为「本机已有助手记录」变体；
  「本机为空」变体仅有单测，未截图。
- 备份缺段不触碰本机助手数据：`test_backup_agent_v10.py` 通过。

### 2.7 头像

- 实现对位：迁移告知弹窗（CarryDialog）的候选 manifest 渲染
  「角色卡 N 张 · 含头像」（`CarryDialog.tsx:229`，`library_total` 来自候选
  manifest；截图顶部亦为 `角色卡 2 张角色卡 · 含头像`）。未发现本批另一个
  「头像状态」条款——**本项按此既有文案取证**。
- 截图：`4.3-carry-dialog-manifest-avatar.png`。
- 另：`CharacterManager.tsx:1206` 有删卡撤销文案
  「当前头像会一并删除；撤销只恢复角色卡，不恢复头像。」；**本轮没找到直接断言
  这句的测试**（`CharacterManager.cogHints.test.tsx` 只在 18-file run 内通过，
  不应视为该句的覆盖）。头像字节的备份/恢复路径见后端 `backup/*` 与
  `test_backup_agent_v10.py`（本轮通过）。

### 2.8 记忆 / 账号清理状态

记忆（设定 › 写作记忆）：

- 实现：`src/components/novel/settings/WritingMemoryPanel.tsx` 的服务端投影分组
  「用于正文 / 只用于对话（笔记、项目决定）/ 已停用/已清除」、逐条停用/删除、按组
  `clear_writing_rules` / `clear_notes`（无清空项目决定）；状态徽标
  `当前：有效/停用/已清除`。
- 测试：`src/__tests__/WritingMemoryPanel.test.tsx`（本轮通过）；
  `tests/test_memory_management_api.py`（逐条停用/恢复/删除、跨书/跨账号 404、清空分组、
  画像暂停/清空）本轮通过。
- 截图：`4.1-writing-memory-panel.png`（用于正文 1、只用于对话 2、清空入口、
  「当前：有效 版本 ver-w1 来源：用户消息 (msg-w1)」）；`4.1-writer-profile-proposal.png`
  （敏感提案）。

账号清理：

- 实现：`client/frontend/src/components/AccountCleanupPage.tsx:20–66` 固定
  pending/failed/done 文案，失败给「重试清理」。`src/hooks/useAccountCleanup.ts` +
  `src/lib/accountCleanup.ts` 轮询/重试/前沿处理。
- 测试：`src/__tests__/AccountCleanupPage.test.tsx`、
  `src/hooks/useAccountCleanup.test.tsx`、`src/lib/accountCleanup.test.ts`（通过）；
  既有 e2e `assistant-sync-account-cleanup.spec.ts` 2 passed（pending→done /
  failed→retry→done + 跨窗口收敛）。
- 截图：`4.3-account-cleanup-failed.png` / `4.3-account-cleanup-done.png`。
  pending 态无截图，但既有 e2e 与组件测试断言其固定文案。

### 2.9 前端同步 scope 事件字段与队列状态名

- 实现：`client/frontend/src/lib/assistantSync/protocol.ts`
  - scope 事件 `kind: "scope_event"`（:98）带 `scope_type / scope_id / scope_seq`；
  - `scope_cursors: Partial<Record<ScopeType, ScopeCursor>>`（:154/:251/:259）；
  - `QUEUE_STATES = ["queued","paused","held_after_restart","held_after_logout"]`
    （:268）；`QUEUE_REASONS` 8 个（:276，含 thread_busy / concurrency_wait /
    user_stop / run_failed / budget_exhausted / app_restart / logout / account_switch）。
- 测试：`src/lib/assistantSync/protocol.test.ts`（状态名/理由/事件字段解析）、
  `assistantSyncManager.test.ts`（scope 游标、`scope_event` 合并、`grants.changed`
  触发重取）、`assistantSyncAuth.test.ts`（scope 事件字段）、
  `assistantSyncQueue.test.tsx`、`AssistantSyncQueue.test.tsx`、
  `src/__tests__/Aui2DockSyncV2.test.tsx`（78 tests，队列四态文案/held/继续/编辑）。
  整目录 16 files / 192 tests passed。
- 截图：本轮不在截图里逐字段展示 scope 事件（协议层无法靠截图证明）；以
  protocol/manager/auth 测试与 `Aui2DockSyncV2.test.tsx` 为证。
  队列态截图可参考既有 e2e 附件（`assistant-sync-v2-smoke.spec.ts` attach 的
  `v2-smoke` 及 `assistant-sync-v2-cards.spec.ts` 的审批/记忆卡截图）。

## 3. 本轮新增测试/截图清单

- `client/frontend/e2e/agent-harness-v2-ui-evidence.spec.ts`：6 个取证用例（上文）。
  仅当 `E2E_BASE_URL` + `E2E_CLIENT_DATA` 指向隔离栈时执行，否则整文件 skip。
- `client/frontend/e2e/assistant-sync-v2-cards.spec.ts`：在既有「记忆确认四动作 +
  敏感画像提案」用例中追加两张截图（pending 写作规矩确认卡、敏感画像提案卡），
  断言未改。
- `docs/arc/captures/agent-harness-v2/`：13 张截图（含 4.1 的 6 张）。

## 4. 没有声称的事

- 未运行整仓 vitest / 整仓 e2e / 真机走查；未做 `design:check` 的像素 parity（本批
  这些屏不在 parity 矩阵，且无可复刻 HTML 原型）。
- 未见「可协商/已接受」以外的 few-shot 或设计例外；未发现需要小修的生产 bug。
- 未改 openspec 勾选、未 commit、未 push。
