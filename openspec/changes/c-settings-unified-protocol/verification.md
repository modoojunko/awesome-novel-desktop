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
- 最终交付构建提交见仓库 `release.json` 与最新提交说明（初轮构建：`0b103576`；2026-12-20 收尾修复构建：`8eacd42b`）。

## 2026-12-20 真实使用收尾（自动化测试＋真实 dev app 点击）

### 过程时间线顺序

- 真实 dev app 中用世界页的输入框发送只读请求（run `111814e2-c982-498f-a2e7-b78ba24ea82f`），实际 DOM 顺序为：`思考过程 → 旁白 → read_page_fields → 思考过程 → 最终回答`；旁白不再集中排在全部过程卡前，也不重复。
- 服务端 `payload.process` 开始持久化按发生顺序的 `kind=text` 节点（中间轮次旁白），最终回答收口仍由 `message.content` 承载并剥掉 trailing text 节点；旧数据的中间 `tool_call` 旁白投影保留兼容。
- 自动化：`test_agent_loop_executor.py` **33 passed**（新增 `test_process_timeline_keeps_narration_between_thinking_and_tool`）；前端 `chatAdapter.test.ts` **50 passed**；`tsc --noEmit` 通过。

### 三个新设定写工具的 runtime 全链

- `test_agent_write_effect_runtime.py` 新增 `write_style_fields` / `write_story_arc` / `write_character_fields` 的「Agent 请求 → 等待授权 → 允许 → 写业务值＋effect＋回执 → 撤销恢复」真实 executor 用例；整文件 **12 passed**。
- 新增用例抓到真实缺陷：`write_story_arc` 的 tool_result 回执 payload 仍标成旧工具名 `write_settings_field`（且 args 形状是旧值）。已给 runtime receipt helper 增加 `tool_name/tool_args` 参数，主线调用传 `write_story_arc` 与 `{"arc": ...}`；新增测试断言。

### 逐域真实 UI 采纳动画（Playwright 点击真实安装的 dev app）

用独立测试作品《我在异界靠教书称霸宇宙》（dev DB 内已有），经真实输入框发送起草请求、真实点击 `chat-adopt` 采纳，并用 MutationObserver 捕获 `.ai-fill-flash`；结果：

- 题材（`set:genre` run `911f47b5-8f48-4383-83fb-b7ec332ba1bd`）：`promise_note` 实际更新并出现 `ai-fill-flash`，卡片显示「已采纳 ✓」
- 世界（`set:world` run `e21feb60-ddab-47f9-bba8-60b1fbc90472`）：`power` 实际更新并 flash
- 主线（`set:arc` run `4f3b60aa-4ed3-463e-9172-a4791aefc58e`）：`fullstory`、`ending.scene`、`ending.hero` flash，卡片「已采纳 ✓」
- 文风（`set:style` run `f14af6cf-714b-45d2-a02e-480c7e459b85`）：`role`、`rules`、`craft` 实际更新并 flash
- 角色（`set:chars` run `49b04e8c-e426-4e62-b051-361c163c3330`）：`persona`、`name` 实际更新并 flash，卡片「已建卡 ✓」
- 简介（`set:intro` run `ed307f8f-4148-454f-ade0-35b6e6c16ecf`）：`synopsis` 实际更新并 flash，卡片「已采纳 ✓」
- 所有真实采纳 run 在 dev DB 保留作证据；未删除测试运行记录。
- 隐藏页返回补播仍以 `presentation.test.ts` / `visibleFieldRegistry.test.ts` 的 pending 队列单测为自动化证据；本轮新增的是逐域真实可见页点击见证。

### 真实 UI 发现并修复的主线首次起草缺陷

- 真实选择主线页起草后，run `6f8642da-3e39-413e-aebd-fff897b0afc4` 的 artifact 只有 `value/stype/field/arc_action` 却落成 `read_only`、`target_key` 为空，页面只有只读卡、无采纳按钮。
- 根因：`story` 行只有 `synopsis`、没有 `story_arc` 时，`agent_setting_effect_adapter._read_state(story, arc)` 调用 `_arc_normalized(None)` 抛错；artifact 取当前版本失败（None），被 `upsert_tool_artifact` 记为 read_only。
- 修复：缺省 `story_arc` 按空主线读取（`{}`），并新增第一次主线起草可采纳的回归 `test_adopt_first_story_arc_draft_without_existing_arc`；`test_agent_adopt_artifact.py` **16 passed**。
- 修复后重新打包并真实点击主线候选采纳（run `4f3b60aa-4ed3-463e-9172-a4791aefc58e`），候选变为可采纳 draft，页面 flash 且「已采纳 ✓」。
- 收尾修复提交：`9a54f52a`（text nodes）、`86921be1`（runtime receipt 工具名）、`8eacd42b`（首次主线可采纳）；均已 push 到 PR #1214，未 merge。
- 当前安装的 `/Applications/AwesomeNovel-dev.app` 的 `release.json` 指向 `8eacd42b`；dmg 已 `hdiutil verify` 通过并签名校验。
- 仍未收回：旧 v1 后端设定 AI 路由与旧 `/settings/ai/intro/adopt` 的兼容窗口删除，需要单独的兼容下线决定，未在本轮追删。

### 全链路真实用户旅程与工作台自动刷新修复（同日追加）

- 新增 opt-in 真实旅程测试 `client/frontend/e2e/user-journey-first-chapter.spec.ts`：真实 dev app + 真实模型，从书架「新建作品」只填书名 → 选模型 → 写作台 dock 输入需求 → 逐张点击授权允许 → 助手真实调用 `add_volume / write_volume_fields / add_chapter / draft_prose_plan` → 正文页点「开始生成」→ 刷新确认第一章正文仍在。普通 CI 默认 skip，仅 `E2E_REAL_AGENT_JOURNEY=1` 时才跑。
- 首次真实运行发现工作台 UX 缺陷：助手 `add_chapter` 已落库且后端发出瞬态 `assistant.effect(action=refresh, domain=chapters)`，但 `NovelWorkspace` 的 `handleAssistantEffect` 只处理 `ui` 导航/聚焦，未把 refresh 域转发给统一数据总线，卷章树停留在旧快照（刷新页面才出现新章）。
- 修复：`assistantPageBridge.dataDomainForAssistantEffect` 把 refresh 的 `chapters/volumes/settings/kb` 映射成 `DataDomain`，`NovelWorkspace.handleAssistantEffect` 收到后 `notifyDataChanged([domain])`；新增 `assistantEffectDomain.test.ts` 和 `NovelWorkspace.test.tsx` 回归（**37 passed**，tsc 通过）。
- 修复后重新构建安装（`release.json` → `79d25f13`）并重跑完整真实旅程：**1 passed (2.2m)**；bookId=`f953c7cb-9a54-4d93-9d65-5228dd60e403`，卷《借来的钟》，第一章 `vol-1-ch-1 倒着走的怀表`，3 次授权点击、`add_volume/write_volume_fields/add_chapter` 真实落库、正文生成 1 次开始、`word_count=1626`，刷新后 renderedChars=1626；助手建章后**未刷新页面**即能选中第一章并进入正文页。测试创建的真实作品保留在 dev DB 作证据，未静默删除。

### C 端从 0 开书到第一章成文的完整真实旅程（追加）

- `user-journey-first-chapter.spec.ts` 进一步补齐 S2 六项设定：在真实 dev app 中从新建作品只填书名开始，作家手动逐页完成题材（悬疑/心理悬疑、主要看什么、禁区、吃苦指数 6、查真相）→简介→世界（舞台/力量体系/代价）→角色（新建主角林野及一句话人设）→主线（全书走向+结局三问）→文风（叙事身份）；每页真实点「确认完成」并用 `/settings/status` 逐项断言，最终页面显示 **设定 6/6**。题材确认后的「默认设定」弹窗走「我自己一项项设定」。
- 随后同一本书里选助手模型，发消息建档/写卷纲/写第一章章纲，真实逐张点 3 次授权允许；**不刷新页面**直接在新卷章树中选中 `vol-1-ch-1`，进入正文页发正文方案并点一次「开始生成」；刷新后 `renderedChars` 与后端 `word_count` 一致且 `settings=6/6`。
- 真机运行：`E2E_REAL_AGENT_JOURNEY=1 E2E_REAL_APP_URL=http://127.0.0.1:18617 npx playwright test e2e/user-journey-first-chapter.spec.ts --reporter=list` → **1 passed (1.2m)**；证据 bookId=`0fe56c6f-4437-4f69-bc68-92494416e0f8`，书名 `用户旅程·偷来的时间·mxvx2fdp`，卷《借来的钟》，第一章 `vol-1-ch-1 倒着走的怀表`，`word_count=1354`，`approvals=3`，`questions=0`，`proseStarts=1`。说明：该测试为稳定主流程，在用户发给模型的话术里明确不改已确认设定、只建到章纲并停在待审阅；这是真实用户约束，不是源码绕过。测试作品保留在 dev DB，其余调试书未动。
- 验收线随后收紧到 **2500+ 汉字**：测试先真实编辑章纲把「本章目标字数」设为 3000 并保存（`word_target=3000`），正文方案话术明确不少于 2500 汉字；若真实模型首版偏短，则走 C 端真实「补足字数」（最多两轮）。最终一轮真机运行 **1 passed (1.7m)**：首版 1646 字 → 点 1 次补足字数 → `word_count=4177`、`proseLen=4251`、刷新后 `renderedChars=4177`，六项设定全 true、`has_prose=true`、`approvals=3`、`proseStarts=1`；证据 bookId=`cff50cf7-b6eb-4f3b-9150-2a9448dc6b02`，书名 `用户旅程·偷来的时间·mxvybmie`。该成功作品保留，之前 1354/失败试跑书已清理，lead 的 f953 保留；无 active run。
- 验收线最终改为**章纲配置动态驱动**：测试只在章纲表单填 `3000` 并保存，随后从后端读取 `word_target`；正文验收下限取 C 端统一口径 `floor(word_target×0.9)`（3000→2700，与 backend `word_target_floor` / 前端 `chapterTarget.ts` 同源），不再写死 2500/3000 常量。并等待 `POST .../write` 与 `/write/refill` 全部安静后再读数，避免流式中间帧假通过。最终一轮真机运行 **1 passed (1.8m)**：bookId=`0d43b915-2eb4-4510-b95a-67a0f2e56859`，书名 `用户旅程·偷来的时间·mxwi4kc1`，word_target=3000，首版 2247 字 → 点 1 次补足字数 → `word_count=3770`、刷新后 `renderedChars=3770`、`settings=6/6`；该成功作品保留，证据 run 使用安装包 `f3016623` 的构建。
- 补足字数真机同时暴露并修复流式态缺陷：`ProsePane.startRefill` 未像 `startStream` 一样置 `streamingRef=true/setStreaming(true)/onAIStateChange`，导致 `.generating` 缺失且 `finishStream` 因 `!streamingRef` 早退。已补齐状态并在真实旅程中断言点击补足后编辑器出现 `.generating`、收口后消失；新增 `proseGenErrorFeedback.test.tsx` 用例（3 passed）。提交 `5ee35090`。
- 另发现并修复助手更新章纲后的本地草稿提示把写作三栏压扁：`DraftCoveragePrompt` 原为 `.wb-main`（flex）普通子项；现包入绝对定位 `.draft-coverage-layer` 浮层（`position:relative` 的 `.wb-main` 内），提示本体可滚动且不占 flex 宽度。真实 Chromium 注入提示前后列宽 `280/760/400` 不变；`NovelWorkspace` 布局回归与相关单测 55 passed（其中 Workspace 36），`design:lint` 通过。提交 `e9c7b19a`。当前安装包 `release.json` → `f3016623`，dmg 校验与签名校验通过。
- 新增卷级体检 `chapter`/`chapter_no` 形状回归：`test_get_volume_chapter_key_works_for_archived_and_pacing`（真实 `get_volume` 返回 `chapter` key + 归档摘要 + 节奏拍位，需 `PROMPT_PACK_DEV_DIR` 指向提示词仓）**1 passed**；提交 `f3016623`。
- 全量 frontend `vitest`：**218 files / 2560 passed / 1 skipped**；`tsc --noEmit` 通过。所有本轮改动已推送 PR #1214，未 merge。

### 全流程对话驱动：新书 → 六项设定 → 卷章纲 → 正文 → 归档（本地真机，2026-12-21）

- 新增独立 opt-in 真机 E2E：`client/frontend/e2e/agent-dialog-full-lifecycle.spec.ts`（`E2E_REAL_DIALOG_JOURNEY=1`，默认 skip，不等待 GitHub CI）。
- 覆盖的作家操作：仅在书架手填新书名；**六项设定全部由助手对话起草/候选，页面内 autopilot 只做选择选项、采纳产物、确认建卡、授权允许、确认完成**；随后对话建卷/章/卷纲/章纲（允许 3 张写回授权）、**对话确认章纲并设目标字数 3000**、对话要正文方案并点开始生成、动态验收线 `floor(word_target×0.9)=2700`、**正文页对话请求归档→允许→真实归档提取完成→在设定/角色关系页签点全部采纳/本域全采纳→刷新后归档只读且正文/设定/变化仍在**。
- 本地真实模型全流程从零运行：**1 passed (6.0m)**。证据 bookId=`6bc662b9-cfbd-49b9-b98c-fbea9e8795f1`，书名 `AI对话全流程验收·旧楼回声·mxwrm06x`，卷《旧楼回声》，第一章 `vol-1-ch-1 钥匙里的争吵`；六项对话工具链真实产出并确认 `settings=6/6`，`adopts=12`、`approvals=6`、`proseStarts=1`、`questions=0`，`word_target=3000`、`word_count=2980`、`status=archived`，归档变化 `rows=5 → accepted=5 → pending=0`，刷新后 `renderedChars=2980`、`settings=6/6`。
- 同一测试的归档段在已有部分完成书上单独复跑也通过（之前六项/正文已落库，`bookId=09ee14ad-c78a-4642-9bad-2090a7eee6b7`）：`word_count=2788`、`word_target=3000`、`status=archived`、`pending=10→0 accepted=10`，刷新通过。
- 本地夹具说明：真实 dev config 原为免费档（只能建 1 本，实际已有 4 本用户作品 + 旧测试书）；测试在开始前临时将 dev config 置为带未来 `expires_at` 的 `trial` 并随机化 `pc_hash`、桩 `/api/auth/check-auth`，`afterEach` 原样恢复。测试结束后实测 `tier=none`、原 `expires_at` 已恢复、`active_runs=0`；没有删除用户作品。
- 本轮为首次创建新空书曾删除**仅本次自建的 POC 合成书** `f3de531a-f72c-4085-bcff-7c53a2b1bf99`（`AI对话验收·修鞋匠·mxwqgkyy`）；删除前已备份整个 dev DB 到 `/tmp/novel-dev-before-dialog-e2e-*.db`。API 删除前已确认该 ID 不是任何用户作品。
- 2026-12-21 按用户指令清理测试用书：先备份 dev DB 到 `/tmp/novel-dev-before-delete-test-books-*.db`，再通过产品 `DELETE /api/novels/{id}` 删除全部 8 本 active 测试书（5 本旧 `用户旅程·偷来的时间…`：`f953c7cb…`、`c0e7a207…`、`9d3ab078…`、`42e8a6a2…`、`0d43b915…`；3 本本轮 `AI对话全流程验收·旧楼回声…`：`5d96bf98…`、`09ee14ad…`、`6bc662b9…`），全部返回 `200 {"ok":true}`。删除后 dev DB 仅剩 4 本用户作品 active，`active_runs=0`；证据保存在备份与本文记录中。
- 测试支持 `E2E_REAL_DIALOG_BOOK_ID` 仅作本地分段续跑调试，不设置时执行完整新书流程；本地验证：`tsc --noEmit` 通过、`git diff --check` 通过、`npx playwright test e2e/agent-dialog-full-lifecycle.spec.ts --list` 可发现 1 个用例。
