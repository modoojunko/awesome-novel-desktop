# Tasks: c-retire-settings-ai-routes

> 范围：设定域旧 AI 公开路由的收编、hooks 残余迁移与退役。不做新 UI/新协议；不删除人工表单、人工 hooks CRUD、v2 Agent 能力。

## 0. 基线与清单

- [ ] 0.1 登记当前全部旧 `/settings/ai/*` 端点、`main.py` include、前端调用点与依赖这些路由函数文件的 agent 工具清单；作为删除前基线测试。
- [ ] 0.2 确认桌面端与本地后端同包发布假设；记录兼容窗口决策（默认无兼容别名直接 404；如保留则只能显式 410 + 截止条件）。

## 1. 抽出无路由依赖的内核

- [ ] 1.1 新建 `settings/ai_kernel.py`（或命名确认后的等价模块），迁入 `intro_ai`、`generate_field`、`run_arc_ai`、`run_hooks_ai`、world 三件、`draft_style_core` 及其最小上下文辅助；kernel 不挂 `APIRouter`、不依赖 FastAPI 路由装饰器；显式传 `db/project/user`。
- [ ] 1.2 新建角色内核（`settings/characters_ai_kernel.py` 或现有 caps 可复用层），迁入 `bootstrap_protagonist_core`、character draft/check/draft-all 核；保持与人工角色 CRUD 同一校验/事实源。
- [ ] 1.3 更新 `assistant/caps/settings.py`、`assistant/caps/world.py`、`assistant/tools_settings.py` 等 import 改为 kernel；补 kernel 纯函数/行为回归，确认工具名/入参/产物形状不变。
- [ ] 1.4 过渡期旧 route 文件若暂留，只做薄 HTTP adapter 调 kernel，禁止继续内嵌能力实现；跑后端相关测试 + ruff。

## 2. Hooks Agent 等价能力与前端迁移

- [ ] 2.1 为 hooks `audit` / `payoff` 增加薄 Agent 工具（复用 kernel `run_hooks_ai`，纳入 scopes/tool contracts/policy 与阶段进度约定）；draft/check 既有工具继续可用。
- [ ] 2.2 迁移 `HooksSettingForm.tsx`、`HooksLedgerPanel.tsx` 的 AI 触发到 `onAskAssistant` / v2 Agent 工具与共享 Dock；可采纳项走 artifact adopt，纯报告保持只读（不伪造采纳）。
- [ ] 2.3 删除 `hooksApi.ts` 中 `draftAi/payoffAi/auditAi/checkAi` 及 `/settings/ai/hooks/*` URL；保留 `list/volumes/patch/create/remove/restore` 等人工 CRUD。
- [ ] 2.4 核对 `SettingsView`/`GenreSettingForm`/`StoryArcForm`/`WorldSettingPanel`/`CharacterManager` 不再从可见入口调用任何 `/settings/ai/*` 或旧 `AiCardModal` AI 分支；只删除旧 AI 分发，不删人工控件/保存/确认。
- [ ] 2.5 补组件测试：hooks AI 按钮只触发 Agent，无旧接口请求/旧弹窗；hooks 人工 CRUD 与校验保持；Agent 不可用/拒绝/失败有正确失败态。

## 3. 删除公开旧路由与 include

- [ ] 3.1 从 `main.py` 移除 `settings_ai_router`、`characters_ai_router` 的 import/include；删除 `settings/ai_router.py`、`settings/characters_ai.py` 的 APIRouter 路由定义与不再需要的文件（保留的只有 kernel）。
- [ ] 3.2 确认删除以下公开路径全部：`/settings/ai/intro/{action}`、`/settings/ai/intro/adopt`、`/settings/ai/world/{draft,check,lore-suggest}`、`/settings/ai/arc/{action}`、`/settings/ai/hooks/{action}`、`/settings/ai/{stype}/{field}`、`/settings/ai/characters/{id}/{draft,check}`、`/settings/ai/characters/bootstrap`、`/settings/ai/characters/draft-all`；不保留转发别名。
- [ ] 3.3 保留并回归人工保存端点（settings 正常 PUT/POST、hooks CRUD、角色 CRUD）与 v2 assistant 工具/command/effect 端点。
- [ ] 3.4 更新旧后端测试：能力测试直调 kernel；路由测试断言旧路径 404（兼容期若用 410 则断言显式状态码/截止条件）；新增 kernel 无 FastAPI/APIRouter 静态守卫、main 不 include 旧 router 断言。

## 4. 收尾验收

- [ ] 4.1 本地全量后端：`ruff check .`、相关 kernel/caps/hooks/人工 CRUD/assistant 回归，以及 `pytest tests/ -q -m 'not perf'` 通过。
- [ ] 4.2 本地前端：移除旧 helper 后 `tsc --noEmit`、定向 vitest（hooks/AI入口/无旧请求）、`design:lint` 通过；确认无 `/settings/ai/` 业务调用字符串。
- [ ] 4.3 真实 dev app 冒烟：六项设定页与 hooks 台账可见入口均能走 v2 Agent/Dock（或人工 CRUD）成功，无旧 `AiCardModal`、无旧 `/settings/ai/*` 请求；记录 bookId、runId、截图，不修改用户作品。
- [ ] 4.4 记录本 change verification、与 `c-settings-unified-protocol` tasks 4.4 的替代关系；提交并 push 到 `c-agent-harness-v2` / PR #1214，不 merge。

