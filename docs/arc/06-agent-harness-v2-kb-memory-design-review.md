# c-agent-kb-memory 4.1 · 原型 / 设计评审记录

> 日期：2026-12-16。工作树 `ai-novel-wt-agent-harness`，分支 `c-agent-harness-v2`。
> 只做评审与验证取证：**未改生产代码、未勾 openspec、未提交、未 push**。
> 本轮只用隔离 e2e 栈（vite 15174 / client-backend 18081）取证，未碰共享栈。

## 0. 结论

**4.1 不建议现在勾。** 本轮把「设计评审 + design:lint + 页面截图」这三项验证补齐了，
实现与文案逐项对得上规格；但 4.1 自己的交付物是**「原型」**，而仓内：

- 没有可交互 HTML 原型（知识库书级同步预览 / 写作记忆管理 / 画像状态均无）；
- `docs/design-c/drafts/ai-novel-c端-写作助手对话-状态原型.md` 只是**状态/文案
  目录**（文档），且只覆盖记忆确认卡/敏感提案等对话卡状态，**不覆盖**书级知识同步
  的差异/冲突/官方不可见、写作记忆管理、画像状态；
- `ADJUSTMENTS.md` 只有一条 2026-12-16 的「写作助手 Harness v2」总条目
  （:2446），其中「与原型关系」明确说没有可复刻原型、没有截图对照；没有为 4.1
  各屏单列 ADJUSTMENTS。

所以：**实现侧的设计评审证据充分；「原型先行 + 登记 ADJUSTMENTS」的交付物缺件。**
若 lead/设计侧接受「状态文档 + 实现页面截图」作为本轮原型的替代，则 4.1 的验证项
已齐；否则应保持未勾并把 4.1 记为残余。本文件不替 lead 做例外裁决。

## 1. 评审材料（本轮实际读过/跑过）

| 材料 | 位置 | 结论 |
|---|---|---|
| change 规格 | `openspec/changes/c-agent-kb-memory/{proposal,design,tasks}.md` | 4.1 在 tasks:27；设计 §5–§6 规定记忆分类/确认/画像/书级同步口径 |
| ADJUSTMENTS | `docs/design-c/prototypes/ADJUSTMENTS.md:2446` 起的 2026-12-16 条 | 只有一条 Harness v2 总登记；`与原型关系` 自认无 HTML 原型/无截图 |
| 状态原型文档 | `docs/design-c/drafts/ai-novel-c端-写作助手对话-状态原型.md` | 第 3 节覆盖记忆确认/敏感画像提案六态与固定文案；**无**书级同步、写作记忆管理、画像管理状态 |
| 设计语言 | `docs/ux/design-language.html` 与本批 ADJUSTMENTS「既有设计语言口径的显式特例」 | 覆盖提示改两动作已在 ADJUSTMENTS 登记（不属 4.1 主项） |
| 前端实现 | `BookScopeSyncPanel.tsx`、`WritingMemoryPanel.tsx`、`ProfileModal.tsx`、`Aui2Dock.tsx`（InteractionCard，:2001 起） | 与规格对得上（详见 §2） |
| 单测 | `BookScopeSyncPanel.test.tsx`、`settingsBookScopeEntry.test.tsx`、`WritingMemoryPanel.test.tsx`、`settingsWritingMemoryEntry.test.tsx`、`ProfileModal.management.test.tsx`、`Aui2DockSyncV2.test.tsx` 等 | 本轮 18-file run 276 tests 全过 |
| e2e/截图 | `e2e/agent-harness-v2-ui-evidence.spec.ts`（本轮新增）；`assistant-sync-v2-cards.spec.ts`（只加截图） | 6 passed；cards 1 passed |
| design:lint | `client/frontend && node scripts/design-lint.mjs` | exit 0（严格扫描 30 文件） |

## 2. 4.1 子项逐项对照

### 2.1 书级知识同步入口（唯一入口「设定 › 书级知识」）

- 位置：`SettingsView.tsx:783`（`data-testid="settings-nav-book-scope"`）的常驻侧栏
  入口；徽标 `book-scope-nav-badge` 用 preview 的 `summary`；面板标题固定
  `书级知识同步`（`BookScopeSyncPanel.tsx:328`）。
- 规格口径：不新增第二同步入口；旧「知识库有 N 条新增/导入」行不再属于本面板。
- 证据：`settingsBookScopeEntry.test.tsx` 断言唯一入口、预览徽标文字、
  无 `book-scope-strip` / `book-scope-import`；`BookScopeSyncPanel.test.tsx` 断言标题
  与六组。本轮 vitest 通过。
- 截图：`captures/agent-harness-v2/4.1-book-scope-sync-panel.png` 左侧可见
  「书级知识」入口与徽标「有 4 条来源变化待确认」，中间面板标题「书级知识同步」。

### 2.2 差异预览（固定六组 + 真实计数）

- 位置：`BookScopeSyncPanel.tsx` 的 `BOOK_SYNC_GROUP_ORDER` / `LABELS`（:31 附近）：
  新增 / 有更新 / 来源不再提供（保留本地副本）/ 隐藏 / 恢复 / 本地已修改 · 需选择。
  只读 preview，不自动应用；只应用所选。
- 证据：`BookScopeSyncPanel.test.tsx` 断言六组标签和计数、summary、默认不选、
  逐条选择；本轮通过。
- 截图：`4.1-book-scope-sync-panel.png` 中六组分组与计数（新增 1 / 有更新 1 /
  来源不再提供 0 / 隐藏 1 / 恢复 0 / 本地已修改 1）可见；组默认折叠。

### 2.3 本地冲突预览 + 官方不可见提示

- 位置：`BookScopeSyncPanel.tsx:351` 官方不可见提示
  「官方来源当前不可见：已复制到本书的副本仍可读、可检索、可用于写作与助手，
  不会自动删除，也不会进入待同步的“新增/有更新”。」；冲突组文案
  `本地已修改 · 需选择`，三种动作 `keep_local / adopt_source / save_as_new`
  （`actions` 由服务端投影）。
- 证据：`BookScopeSyncPanel.test.tsx` 覆盖 `hidden` 官方不可见提示与冲突
  三动作/默认不勾选/`save_as_new` 命名；本轮通过。后端
  `tests/test_kb_knowledge_service.py` + `tests/test_agent_kb_effect_runtime.py`
  也单独复跑：**11 passed in 2.42s**（服务层同步差异/门禁/写入 effect 契约）。
- 截图：`4.1-book-scope-sync-panel.png` 顶部可见官方不可见提示、
  「本地已修改 · 需选择 1」；冲突明细项在折叠组里未展开（展开态见单测）。

### 2.4 写作记忆管理（设定 › 写作记忆 常驻）

- 位置：`SettingsView.tsx:800` 侧栏常驻入口（不占 01–06 进度）；
  `WritingMemoryPanel.tsx:465` `writing-memory-panel`。服务端投影分组：
  「用于正文 / 只用于对话（笔记、项目决定）/ 已停用/已清除（不再注入）」；
  每条显示「当前：有效/停用/已清除」、版本、来源；按组清空只有
  `clear_writing_rules` 与 `clear_notes`（项目决定无批量清空）。
- 证据：`WritingMemoryPanel.test.tsx`（分组、计数、来源/版本、停用/删除/清空、
  无「清空项目决定」）、`settingsWritingMemoryEntry.test.tsx`（入口与面板可导航，
  页脚无确认按钮）；本轮通过。后端管理 API 见 `test_memory_management_api.py`
  （本轮 137 passed 内）。
- 截图：`4.1-writing-memory-panel.png` 可见完整面板：用于正文 1、只用于对话 2
  （笔记 1 / 项目决定 1）、清空组入口、条目「当前：有效 版本 ver-w1 来源：
  用户消息 (msg-w1)」。

### 2.5 记忆确认 / 敏感画像提案（卡片）

- 位置：`Aui2Dock.tsx:2001` 起的「记忆确认 / 敏感画像提案卡：六态服务端投影 +
  确认/拒绝/修改/撤下命令」；状态徽标 `chat-interaction-status`；文案区分
  `写作规矩确认` 与 `敏感画像提案`；审批/授权卡与记忆卡语义分开。
- 证据：`Aui2DockSyncV2.test.tsx` 77/78 tests 覆盖六态、四按钮、终态只读、
  修改后确认、失败重试、409 旧 revision、多窗口 `interaction.changed` 收敛、
  只读历史会话不可操作；`assistant-sync-v2-cards.spec.ts` 真实 API 用例验证
  确认/拒绝/修改后确认/撤下/敏感画像提案终态（本轮 1 passed）。
- 截图：`4.1-memory-confirm-cards-pending.png`（写作规矩确认 pending 四按钮 +
  脚注）；`4.1-memory-profile-proposal-card.png`（敏感画像提案：确认并写入画像 /
  不写入 / 修改 / 撤下 + 专用脚注）。

### 2.6 画像状态

- 位置：`ProfileModal.tsx:186` 「画像状态：…」、水位、`暂停画像学习/恢复画像学习`、
  `一键清空`、敏感画像提案区（`ProfileModal.tsx:235` 起）；入口为
  「控制中心 › 作家画像」（书页账户菜单 `acct-menu-writer-profile` /
  `WritingMemoryPanel` 的 profile 入口）。
- 证据：`ProfileModal.management.test.tsx`（状态/水位/paused/cleared、
  pending 敏感提案、确认写画像、暂停失败保持服务端状态）；本轮通过。
- 截图：`4.1-writer-profile-modal.png`（状态：有效；学习开启；清除水位；
  暂停画像学习/一键清空）；`4.1-writer-profile-proposal.png`（敏感画像提案卡，
  「确认并写入画像 / 修改 / 不写入 / 撤下」）。

## 3. 原型交付物核对（4.1 未过项）

**没有可交互原型。** 具体缺：

1. 书级知识同步：无「入口 / 六组差异 / 冲突逐条选择 / 官方不可见」的 HTML 或
   状态原型（现行只有代码 + 单测 + 本轮截图）。
2. 写作记忆管理：无对应原型/状态图（六态卡的原型文档里没有管理面板、清空组、
   停用/清除状态）。
3. 画像状态：无「暂停 / 清空 / 水位 / 敏感提案」的原型状态图。
4. 记忆确认卡虽有 `ai-novel-c端-写作助手对话-状态原型.md` §3 的状态/文案表，
   但该文件自己写明「**这不是可交互 HTML 原型**…不能替代 1.2 的完整原型验收」，
   且属于 `c-agent-client-sync` 的补充，不是 `c-agent-kb-memory` 4.1 新增的
   交付。
5. ADJUSTMENTS 仅 2026-12-16 的 Harness v2 总条目（:2446）：受影响屏/弹层与
   「与原型关系」覆盖了本批的大面，但**没有**分别登记 4.1 各屏；且该条明说
   「本批没有可复刻的新助手对话框 HTML 原型…没有截图对照」。4.1 要求的
   「登记 ADJUSTMENTS」只能算部分满足。

## 4. 本轮验证命令与结果

```bash
# design lint（exit 0）
cd client/frontend && node scripts/design-lint.mjs

# 相关 vitest（包含 4.1 面板/入口/画像/卡片）
node_modules/.bin/vitest run \
  src/__tests__/BookScopeSyncPanel.test.tsx src/__tests__/settingsBookScopeEntry.test.tsx \
  src/__tests__/WritingMemoryPanel.test.tsx src/__tests__/settingsWritingMemoryEntry.test.tsx \
  src/__tests__/ProfileModal.management.test.tsx src/__tests__/Aui2DockSyncV2.test.tsx
# 本轮总表：18 files / 276 tests passed

# 页面截图（隔离栈，6 passed）
E2E_BASE_URL=http://127.0.0.1:15174 ... npx playwright test \
  e2e/agent-harness-v2-ui-evidence.spec.ts

# 记忆确认卡真实命令（隔离栈 + DB seed，1 passed）
... npx playwright test e2e/assistant-sync-v2-cards.spec.ts -g "记忆确认四动作"

# 后端知识库同步/写入契约（11 passed in 2.42s）
cd client/backend && .../python -m pytest tests/test_kb_knowledge_service.py tests/test_agent_kb_effect_runtime.py -q
```

截图目录：`docs/arc/captures/agent-harness-v2/`（4.1 页面 4 张 + 卡片 2 张）。
其中 `agent-harness-v2-ui-evidence.spec.ts` 的 4.1 面板数据来自 `page.route` 固定
夹具；页面壳层/书页是隔离栈里的新建测试账号+书。真实状态转换由单测/真实 API
e2e 证明，不是「截图即证明」。

## 5. 残余与建议

- **建议：4.1 暂不勾**，除非 lead 明确接受「状态文案目录 + 本轮实现截图」作为本轮
  原型的替代。若接受，验证侧（设计评审 + design:lint + 截图）已齐。
- 若要真正闭环 4.1：补一份可交互/可点选的 4.1 原型（至少覆盖书级同步六组差异/
  冲突三动作/官方不可见、写作记忆管理、画像暂停/清空/敏感提案），再登一条对应
  ADJUSTMENTS。
- 截图非像素 parity；本批这些屏不在 `design:check` 的 parity 矩阵。
- 未改生产代码；未发现 4.1 相关的明确生产 bug。
