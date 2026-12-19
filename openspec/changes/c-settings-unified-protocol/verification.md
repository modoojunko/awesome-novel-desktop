# c-settings-unified-protocol 完成与验收记录

## 范围

设定六页（题材 / 简介 / 世界 / 角色 / 主线 / 文风）统一接入共享 DraftAdapter、阶段进度、WriteEffectAdapter、统一 `adopt_artifact` 与 presentation registry；人工 UI 与 Agent 操作双通道并存；旧页面 AI 弹窗/直调/helper 退役。

## 自动化验证

- 后端回归：`test_agent_draft_flow.py`、`test_tool_contracts.py`、`test_tool_protocol.py`、`test_agent_adopt_artifact.py`、`test_agent_page_ops.py`、`test_page_scopes.py`、`test_draft_style_tool.py`、`test_draft_character.py`、`test_characters_api.py`、`test_agent_write_effect_runtime.py`、`test_agent_write_effect_service.py`、`test_agent_policy_engine.py`：**181 passed**。
- 收尾协议/策略/只读分类回归：`test_agent_adopt_artifact.py`、`test_page_scopes.py`、`test_agent_policy_engine.py`、`test_tool_contracts.py`：**66 passed**。
- 前端完整 `vitest`：**215 files / 2542 passed / 1 skipped**；其中 2 个从仓库根启动时 cwd 敏感用例在 `client/frontend` 正确目录重跑 **25 passed**（`check-inline-colors.test.mjs`、`renweiCheck.test.tsx`）。
- `tsc --noEmit`：通过。
- `npm run design:lint`：通过（0 阻断；本地 5174 dev server 启动后 `npm run design:check`：**8 passed**）。
- Dock：`Aui2DockSyncV2.test.tsx` **59 passed**，含文风产物标题人话回归。
- 动画/可见写回：
  - 简介：`introSynopsisAdopt.test.tsx`（3 passed）
  - 题材：`GenreSettingForm.test.tsx`（29 passed，含 theme/cost_ratio 可见填入）
  - 世界：`WorldSettingPanel.test.tsx`（10 passed，含 world.stage 可见填入）
  - 角色：`CharacterManager.adopt.test.tsx`（4 passed，含 chars.draft 可见选中/人设填入）
  - 主线：`StoryArcForm.test.tsx`（12 passed，含 story.arc 全景+三问填入）
  - 文风：`StyleSettingForm.rulesCap.test.tsx`（3 passed，含 role/rules/banned 可见填入）
  - 共享：`presentation.test.ts`（9 passed）、`visibleFieldRegistry.test.ts`（3 passed），覆盖六域语义 target、角色 bootstrap、隐藏目标注册通知与 pending 队列补播一次/失败不缓存/去重。

## 真实 dev app 验收

构建安装：`/Applications/AwesomeNovel-dev.app`，`Contents/Resources/release.json` 指向 `0b103576`（最终文档提交前最近代码提交）。

真实 dev app 通过 WebKit LocalStorage 认证打开：
- 打开真实作品《我穿越到魔兽世界无限当术士》并进入设定视图。
- 逐页切换六页，记录页内助手 chips：
  - 题材：出爽点 / 划红线 / 掂掂代价 / 定对手
  - 简介：起草简介
  - 世界：搭舞台 / 立体系 / 标代价 / 列势力 / 钉铁律
  - 角色：捏个角色 / 来群角色 / 起名字 / 一致性体检
  - 主线：起草主线 / 主线自检
  - 文风：起草文风 / 按题材填文风
- 六页旧 `[data-testid$="-ai-card"]` 数量均为 **0**；真实网络记录无 `/settings/ai/*` 请求。
- 真实点击主线「主线自检」chip：走 `aui2-chip-check_consistency` → 共享 assistant 运行，未调用旧 AI 端点、无旧弹窗。
- 真实 run `eee9a43c-8506-4662-8379-9b2422862e25` 暴露 `volumes/ai_plan.py` 读取 `chapter_no` 的真实数据 KeyError，已修复为兼容 `chapter` / `chapter_no` 两形状。
- 修复后真实 run `17508cf5-37c5-4553-bb89-09c50229ad44` 成功完成：返回只读体检产物卡，含「本次结果」只读 Dock，无内部键标题、无错误/空回复/重复工具卡。
- 真实 UI 测试产生的两条 assistant 运行记录保留在 dev DB，未删除。

## 双通道与旧协议边界

- 人工直接编辑/选择/保存/确认/手动建卡/批量导入/挑原型与文风知识库人工勾选全部保留；人工保存链仍走 `PUT /novels/{id}/settings/*`、`PUT /novels/{id}/story`、`PUT /novels/{id}/story/arc`、`POST/PATCH/DELETE /novels/{id}/characters/*`。
- 页面旧 `AiCardModal`/旧直调 helper 已清除；`lib/ai.ts`、`lib/api.ts`、`lib/charactersApi.ts` 中旧设定 AI helper 已删除（保留其它页面仍在用的通用 `aiBlockReason` 等）。
- 旧后端设定 AI HTTP 路由（`/settings/ai/*`、`/ai/characters/*`）**按 v1 兼容保留**：为旧版本客户端/历史迁移保留，不再被新页面调用；生成族复用既有共享生成核，所有页面/网络回归断言新设定 UI 不请求这些路由，人工表单读写端点不受影响。后续版本可在兼容窗口结束后整体删除。
- 已知：旧 `/settings/ai/intro/adopt` 为旧客户端无 run 上下文的直写兼容端点，新协议不调用；新采纳统一经 `adopt_artifact` + WriteEffectAdapter。此兼容接口随旧 AI 路由窗口在后续版本删除。

## 交付

- 分支 `c-agent-harness-v2`，PR #1214；**未 merge**。
- dmg：`client/packaging/build/dist/AwesomeNovel_mac_dev.dmg`；打包前 `agent_runs` 活跃数 **0**。
- 最终交付构建提交见仓库 `release.json` 与最新提交说明（本轮构建：`0b103576`）。
