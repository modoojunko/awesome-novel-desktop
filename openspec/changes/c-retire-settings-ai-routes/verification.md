# c-retire-settings-ai-routes 验证与证据

## 交付摘要

- 能力内核：`settings/ai_kernel.py`、`settings/characters_ai_kernel.py` 承接生成/校验实现；无 `APIRouter`、无 `@router.*`。
- 统一工具：`assistant/caps/settings.py`、`assistant/caps/world.py`、`assistant/tools_settings.py` 改为 import kernel；新增 hooks audit/payoff/check-one Agent 薄工具并补 scopes/policy/contracts。
- 公开端点：`main.py` 不再 include 旧 `settings_ai_router` / `characters_ai_router`，并对所有旧 `/api/novels/{id}/settings/ai/*` 返回明确 404（`code=settings_ai_route_retired`）；不保留别名/重定向。旧 HTTP 契约测试迁到 `tests/legacy_ai_test_app.py` 的隔离测试应用，不再挂生产 app。
- 前端：`hooksApi.ts` 删除 `draftAi/payoffAi/auditAi/checkAi` 及 `/settings/ai/hooks/*`；`HooksLedgerPanel.tsx`/`HooksSettingForm.tsx` 的旧 AI 状态、旧卡片弹窗与直接调用清理，AI 动作走 `onAskAssistant` → v2 Agent；人工 CRUD/自动保存/撤销/提案处理保留。`chatRegistry` 伏笔四行 chips 全是 Agent 指令，payoff/check 携带当前选中伏笔参数。
- 人工通道与普通保存：settings PUT、hooks CRUD、角色 CRUD 未删除；相关回归通过。

## 本地自动化

- 后端 `ruff check .`：通过。
- 后端全量（含 404 tombstone、hooks Agent 工具与采纳回归）：**4406 passed, 324 skipped, 2 deselected**（`pytest tests/ -q -m 'not perf'`）。
- 浏览器契约测试组（旧路由隔离测试 app）：**304 passed, 103 skipped**；另有新增 hooks Agent 工具/守卫/registry/contract 专项通过。
- 前端 `npx tsc --noEmit`：通过。
- 前端全量 `npx vitest run`：**219 files / 2576 passed / 1 skipped**。
- 前端 `npm run design:lint`：通过。
- 源码 static scan：`client/frontend/src` 中 `/settings/ai/`、`draftAi`、`payoffAi`、`auditAi`、`checkAi` 均 0 匹配；旧 `settings.ai_router`/`settings.characters_ai` import 不在生产代码中。

## 模拟客户场景：真实模型全链路

环境：隔离拷贝 dev DB/config/prompt-pack 到 `/tmp/retire-e2e-data`（不触碰用户原书 DB）；当前工作区源码后端 uvicorn `127.0.0.1:18617` + 当前 Vite 前端 `127.0.0.1:5174`。

命令：

```bash
cd client/frontend
E2E_REAL_DIALOG_JOURNEY=1 \
E2E_REAL_APP_URL=http://127.0.0.1:5174 \
E2E_REAL_CONFIG=/tmp/retire-e2e-data/config.json \
npx playwright test e2e/agent-dialog-full-lifecycle.spec.ts --reporter=list
```

结果：**1 passed (7.1m)**。

- 测试书：`bookId=138b9e61-5c2d-4263-889c-94f6bb607d87`，书名 `AI对话全流程验收·旧楼回声·mxx4cb8f`
- 流程：仅手填书名新建 → 六项设定全部由助手对话起草/采纳并确认 → 对话建卷、卷纲、第一章、章纲 → 确认章纲并设 `word_target=3000` → 正文方案卡开始生成 → 真实归档 → 归档变化页签采纳 → 刷新验证
- 最终证据：`settings=6/6`，`outlineTarget=3000`，`chapterRef=vol-1-ch-1`，`chapter.status=archived`，`word_count=5215`，`renderedChars=5215`，`adopts=12`，`approvals=6`，`questions=1`，`proseStarts=1`
- 该测试书 11 个 `agent_runs` 全部 `completed`：genre → intro → world → chars → arc → style → vol → ch:og → ch:prose → ch:prose → ch:hooks
- 完整 Playwright 调试日志：`/tmp/retire-e2e-debug2.log`（含 `[C端对话驱动全流程 PASS]`）
- 截图：`evidence/archived-prose.png`（归档后正文/只读态页面）

## 伏笔页签真实 UI 冒烟

在同一个隔离测试书 / 当前 Vite 页面执行临时 Playwright 脚本（未提交脚本）：

- 打开第一章 →「伏笔」页签 → 点击「添加伏笔」→ 填写描述 → 人工修改自动保存成功（`manualOk=true`）。
- 可见 chips 含「起草伏笔」；点击触发真实 `/api/assistant/v2` Agent 链路（`chipVisible=true`、`agentOk=true`），对应 `agent_run=0324c40b-a384-4f46-8e25-99d404c8b8cb`（`ch:hooks`, completed）。
- 全程旧 `/settings/ai/*` 请求数 **0**（`legacy=0`），无旧 `AiCardModal`。
- 截图：`evidence/hooks-agent-manual.png`

## 趋势/遗留说明

- `c-settings-unified-protocol` 中“旧设定 AI 兼容窗口保留”的尾项由本 change 关闭：没有旧调用消费者继续依赖，C端与本地后端同包发布，采用显式 404 而非无限兼容别名。
- 旧 S端平台 E2E 模拟脚本中仍可能残留历史 `/settings/ai/*` route mock；它们是已退役旧 UI flow 的测试夹具，不在本轮 `src` 业务代码/本地全量 vitest 与真实当前 UI 验证范围，后续清理旧 spec 时一并移除。

## Review 修复补验（2026-12-21 晚）

- **null planned_chapter_id**：`chatRegistry.hooksSelectionArgs` 在无计划章时省略 `planned_chapter_id`；新增 `chatRegistry.test.ts` 空计划章案例，避免 `string|null` 触发 schema prime 拒绝。
- **hooks 采纳写回链恢复**：
  - `settings_hooks_draft` 返回结构化 `candidates`（保留 description/type/priority，增加显示 label/synopsis），复用共享 Dock 的候选选择；
  - `hooks_payoff` 返回 `hook_id` / `resolved_chapter_ref` / `payoff_note`，卡面显示建议收束章；
  - `classify_adopt_target` 支持 `hooks:draft` 与 `hooks:payoff:<hook_id>`；`agent_artifact_adopt_service._adopt_hooks` 经 hooks_service 同事务写回；
  - 新增 `agent_hook_effect_adapter`（entity_type=`hook`）：draft 采纳创建条目可撤销删除，payoff 采纳可撤销恢复 status/resolved_chapter_id/payoff_note；经统一 write effect / undo 链。
  - `test_agent_adopt_artifact.py` 新增 2 个端到端测试：候选选择采纳 + 撤销删除、收束方案采纳 + 撤销恢复；后端全量通过。
  - Dock 采纳后广播 `hooks-changed`（source=assistant-adopt），HooksLedgerPanel 与 useHooksLedger 刷新台账，不误刷 chapters。
- **hooks_check_one 摘要**：renderer 改 `code or name`，真实 check 行（name/status/note）摘要显示 `题材 × 伏笔`，测试假数据改为真实 shape。
- **CI 竞态**：`proseGenErrorFeedback.test.tsx` 改为 `waitFor` 等待 `.generating` class（README 式 DOM 异步断言）；本地全量复跑通过。
- **测试盲点**：`test_page_scopes` 的 `ch:hooks` / `set:foreshadow` 更新列出四个 hooks 工具；`Aui2DockSyncV2` 新增 hook 候选选择 + `choice_index` + hooks-changed 刷新测试。

## Re-review 修复补验（第二次评审后）

- **多候选采纳**：`adopt_artifact` 支持 `choice_indices`（兼容原 `choice_index`），前端 hooks draft 默认全选候选、可多选；`_adopt_hooks` 按选中下标逐条创建 hook，每条记录独立 undoable effect；共享 Dock 使用「伏笔候选 / 采纳所选 · 加入台账」专属文案，不再显示简介文案。
- **stale payoff 保护**：`hooks_payoff` 产物携带生成时 `base_hook_snapshot`；采纳时与当前 hook 快照比较，不一致返回 `artifact_target_changed`，不覆盖作者后来的手改。新增 stale 拒绝测试。
- **hook undo 版本保护**：hook 快照纳入 `planned_volume_no`；`hooks_service` 创建/更新单调推进 `updated_at`（微秒），`agent_hook_effect_adapter` 以该时间戳为版本并校验 after 快照；新增「采纳后手改 planned_volume_no → 撤销冲突」测试。
- **刷新竞态**：HooksLedgerPanel 收到 assistant-adopt/undo 事件后，先清防抖定时器、flush 自动保存队列并等待在途建行，再重读列表，避免覆盖 pending 编辑/temp 行；Dock 采纳后广播 `hooks-changed{source:"assistant-adopt"}`，undo 成功/事件刷新广播 `assistant-undo`；hook effect 标签为「伏笔」，冲突重载可刷新 hooks 台账。
- **测试**：后端新增多候选采纳+全部撤销、stale payoff 拒绝、planned_volume_no undo 冲突；后端全量 **4406 passed**；前端全量 **2576 passed / 1 skipped**。

## 第三轮 re-review 修复（cebfd206 之后）

- hooks payoff 的 `current_target_version` 改为真实 hook `updated_at` 版本；stale 快照的卡面 `adoptable=false`，不再永久可采纳但每次失败；前端把 `artifact_target_changed` / `artifact_hook_missing` 映射为明确的“重新生成”文案。
- `hooks_payoff` 生成时 base 快照用当前工具入参覆盖 DB 行中的 description/type/priority/planned_chapter_id，避免 600ms autosave 后误报 stale；base 快照仍用于采纳时防覆盖。
- `choice_indices` 仅允许 hooks draft 目标；简介等其它 target 使用会明确拒绝；hooks draft 缺少选择字段不再默认采纳第 0 条；前端 adopt 空选也有 early-return 防御。
- hook 版本使用 UTC-aware 时间戳；`restore_hook`、`mark_hooks_mentioned` 也推进 `updated_at`；`restore_hook` 恢复 `planned_volume_no`。
- HooksLedgerPanel 刷新增加本地编辑代数：GET 在途若发生新编辑/建行则丢弃旧响应重试，超时不再无条件覆盖 pending；`Aui2Dock` hook effect 刷新依赖补 `projectId`。
- Dock 候选内提示改为多选/伏笔文案；`assistantSyncArtifact` 增加多选 payload/幂等键与 target_changed 分类测试；后端 stale 测试补 stale/adoptable 视图断言。
- 验证：后端全量 **4406 passed**，前端全量 **2577 passed / 1 skipped**，ruff、tsc、design lint 通过。

## 第四轮 re-review 修复（ca08f084 之后）

- hooks payoff 的 artifact 视图 stale 判定改为与采纳写链同一判据：比较 payload 的 `base_hook_snapshot` 与当前 hook 快照（含 hook 不存在/归属不符）；stale hooks payoff 不再 `adoptable=true`，关闭“删除 hook 后仍可采纳但必败”的死路。
- `hooks_payoff` base 快照 overlay 与生成核实际取值同口径：description 去首尾空白并截断、type/priority 归一；`planned_chapter_id` 缺省/清空时显式置 None，避免清空计划章后 autosave 误报 stale。
- 前端新增 `artifact_invalid_choice` 分类与专门错误文案。
- 剩余直接写 hook 的归档/frontier 路径也推进 `updated_at`；hook 版本仍为 UTC-aware 微秒时间戳。
- 验证：后端全量 **4406 passed**，前端全量 **2577 passed / 1 skipped**；ruff/tsc 通过。

## 第五轮 re-review 修复（4080b2b3 之后）

- hooks_payoff 区分“可选参数省略”与“显式清空”：schema 允许 planned_chapter_id 为 string|null；省略时从当前 hook DB 值补齐 type/priority/planned_chapter_id，显式 null 才清空。tool_contracts 的 type 校验支持 nullable type 数组；chatRegistry payoff chip 始终显式传 planned_chapter_id（null 也传）。
- 避免模型只传 required 参数时 base 快照被默认值污染而立即 stale；清空计划收束章 chip 流程仍能正确生成并采纳。
- artifact_invalid_choice 文案改为与卡种无关的“选中的候选无效或尚未勾选…”。
- 验证：后端全量 **4406 passed**，前端全量 **2577 passed / 1 skipped**，ruff/tsc 通过。

## 第六轮 re-review 修复（20bdb4fb 之后）

- `planned_chapter_id` 不再参与 payoff artifact 的 stale 判定（采纳只写 status/resolved/payoff_note，计划章本身不被覆盖）；`hook_artifact_matches` 比较时忽略该 planning-only 字段。nullable planned/显式 null 用于本次生成按未定期处理，不宣称清空台账；空串同样视为未定期。
- payoff 成功采纳不再因 updated_at 版本差异显示虚假的“目标内容已有更新”；内容漂移由 base snapshot 在写前拒绝。
- 新增 nullable planned 参数与 hook_artifact_matches 回归测试；后端全量 **4407 passed**（前一轮曾出现一次 database is locked 的隔离测试偶发，隔离重跑通过，随后全量通过），前端全量 **2577 passed / 1 skipped**。
