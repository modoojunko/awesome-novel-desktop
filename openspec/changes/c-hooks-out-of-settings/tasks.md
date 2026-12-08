## 1. 原型先行（硬性流程）

- [x] 1.1 `prototypes/storyline.html` 伏笔页签补「全书台账」维护区形态（原 foreshadow-settings 卡结构内嵌：三分组台账＋伏笔卡＋右栏 AI 四行），并在 `prototypes/foreshadow-settings.html` 头部登记「卡迁出设定域、由 storyline 页签承载」；ADJUSTMENTS.md 逐处记因。验证：两原型打开无布局破版，ADJUSTMENTS 有对应条目
- [x] 1.2 设定页原型（若含 07 伏笔节点）同步摘除该节点。验证：原型设定树六节点、无 hooks 残留 class/testid

## 2. 后端摘除（readiness／确认集）

- [x] 2.1 `workflow/readiness.py`：READINESS_CHECKERS 摘 `("hooks", "伏笔管理", "hooks", _check_hooks)` 行＋删 `_check_hooks`（先 `grep -rn "_check_hooks"` 确认零第二调用方）；`compute_readiness` docstring「7-item」改 6-item。验证：`python -c` 导入 READINESS_CHECKERS 长度＝6 且无 hooks 键；pytest `tests/` 全量绿
- [x] 2.2 验证确认集自动收窄：`GET /settings/status` 响应不含 hooks 键、`PUT /settings/status/hooks` 返回 400；存量书带 `hooks: true` 的 settings-status.yaml 读取不报错（保留不读）。验证：pytest 新增/改造断言＋手工 curl 冒烟
- [x] 2.3 readiness 相关存量测试改准（「All filled」夹具不再造伏笔、缺失列表断言无 hooks）。验证：pytest readiness/workflow 相关文件绿

## 3. 助手口径

- [x] 3.1 `assistant/page_schema.py` 摘 `"set:foreshadow"` 映射（`"ch:hooks"` 保留）；`assistant/page_context.py` 摘 `"foreshadow": _hooks_fields` 字段源＋删 `format_hook_fields`/`_hooks_fields`（先 grep 确认无他引用）。验证：pytest assistant 相关全绿；`read_page_fields` 冒烟无伏笔字段
- [x] 3.2 `assistant/scopes.py` 设定纪律摘「→伏笔」步；`tools_settings.py:750`「角色/伏笔」文案改「角色」。验证：grep 全仓「文风→伏笔」零残留；pytest assistant 绿
- [x] 3.3 验证 `assistant/context.py` 真值行随单一来源自动变「已填 N/6」（不改代码）。验证：临时 DATA_ROOT 单测或冒烟输出含「/6」；`settings_hooks_draft/check` 两工具契约测试仍在（不动）

## 4. 前端搬迁

- [x] 4.1 `HooksSettingForm.tsx` → `workbench/HooksLedgerPanel.tsx` 平移改名：退役 `settingKey/confirmed/markConfirmed/onSaveStateChange/onPanelState` props 与指纹/localStorage 快照、五态徽标收敛三态（empty/warn/ok）；保留 CRUD/自动保存/ops 撤销/AI 四行/回执自管/`onDirtyChange`/`aiState/onBlocked`。验证：vitest 组件测试改造后绿＋tsc --noEmit 零错
- [x] 4.2 `HooksPane.tsx` 章内挂载维护区（projectId 全书域，投影段保留）；卷视图 `VolumeWorkspace` 不挂维护区；空态文案改指本页签（「到设定·伏笔里登记」类全清）。验证：grep「设定 · 伏笔」前端零残留；vitest HooksPane/ogPaneHooks 绿
- [x] 4.3 `SettingsView.tsx` 摘 hooks 注册表项＋HooksSettingForm 挂载＋确认门禁预检＋徽标映射＋空表 warnline＋canDefer 特判＋挂载上报 effect＋`hooks: "foreshadow"` 跳转映射；顺序注释 07 行同步。验证：tsc 零错＋vitest NovelWorkspace/storylineHooksAndLore/workbenchExtras 绿
- [x] 4.4 ChapterWorkspace 接 `useModelStatus`（或既有 aiState 源）喂维护区 AI 门控。验证：未配模型态四行置灰指路、免费态锁定路径单测绿

## 5. e2e 与单测

- [x] 5.1 `foreshadow-settings.spec.ts` 挂载路径改章内伏笔页签（沿用原卡 testid 命名＋新维护区锚点）；确认门禁/徽标用例改三态断言。验证：该 spec 全绿
- [x] 5.2 `creation-flow.spec.ts` 摘伏笔确认步与 8 项计数断言（改 6/6 完成卡）；`settings-forms`/`walkthrough-full`/`chat-dock`/`reconcile`/`workbench-features`/`works-finish-flow` 按 N/6 与新挂载路径修 selector。验证：上述 spec 全绿
- [ ] 5.3 全量回归：`npm run design:lint`＋`design:check`（storyline 屏新基线）＋`tsc --noEmit`＋前端 vitest 全量＋后端 pytest 全量。验证：四类门禁全绿（共享段未触碰，免 design-cross）

## 6. 收尾

- [x] 6.1 提示词包侧：检查 `awesome-novel-prompts` 仓 `assistant_discipline.prompt` 是否含设定页伏笔走查步；有则独立小 PR 同批摘除（不发版闸）。验证：grep prompts 仓「设定·伏笔/07 伏笔」零残留或 PR 已开
- [ ] 6.2 真机走查清单：空台账新书开书（不催填、无伏笔设定项）→ 章内伏笔页签添加首条 → AI 起草采纳 → 写一章归档看识别登记 → 「该收」泡泡同源。验证：走查记录回填本 change
