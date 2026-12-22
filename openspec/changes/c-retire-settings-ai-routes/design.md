# Design: c-retire-settings-ai-routes

## Context

- 现有 `settings/ai_router.py`、`settings/characters_ai.py` 是「路由 + 能力函数」混层模块；新 Agent 工具通过 `from settings.ai_router import ...` 复用了函数，导致公开路由与内部调用无法分别退役。
- `hooks` 是最后一个仍从前端直接调用 `/settings/ai/hooks/*` 的活跃功能域；其中 draft/check 已有 Agent 薄工具，audit/payoff 尚无等价 Agent 工具。
- 目标是**能力保留、协议唯一**，不是删除生成能力，更不是删除人工操作。

## Target Architecture

```
人工 UI ──普通 CRUD/保存 REST──> settings/router.py、hooks 普通 CRUD（保留）
助手 UI ──v2 commands/events──> assistant tools/caps ──> kernel（无 FastAPI 依赖）
客户端旧 `/settings/ai/*` ──> 404（无公开路由；不重定向）
已删除：settings/ai_router.py、settings/characters_ai.py 的 APIRouter 路由与 main include
```

内核建议：

- `settings/ai_kernel.py`（或同职责命名）：承接 `intro_ai`、`generate_field`、`run_arc_ai`、`run_hooks_ai`、world 三件、`draft_style_core` 的生成/校验/上下文逻辑；
- `settings/characters_ai_kernel.py`（或同职责命名）：承接 `bootstrap_protagonist_core`、character draft/check/draft-all 能力；
- kernel 以显式参数（`db`/project/user/上下文）调用，不 import `APIRouter`，不依赖 FastAPI 路由装饰器；旧 HTTP 层删除而不是保留薄转发。
- `assistant/caps/settings.py`、`caps/world.py`、`tools_settings.py` 改从 kernel import；工具名、参数、结果 artifact 与现有协议保持兼容。

## 旧端点处置表

| 旧端点 | 处置 | 新入口/保留项 |
|---|---|---|
| `/settings/ai/intro/adopt` | **删除**（直接写简介，绕 approval/effect） | 可采纳简介草案走 `adopt_artifact`；人工简介表单保存保持 |
| `/settings/ai/intro/{action}` | 删除 | `settings_intro` Agent 工具；内核对 `intro_ai` |
| `/settings/ai/world/draft|check|lore-suggest` | 删除 | `draft_worldbuilding` / `check_worldbuilding` / `lore_suggest` Agent 工具 |
| `/settings/ai/arc/{action}` | 删除 | `draft_arc` 等 Agent 工具；内核 `run_arc_ai` |
| `/settings/ai/hooks/{action}` | 先迁移前端，再删除 | hooks draft/check 现有 Agent 工具；补 audit/payoff 薄工具；hooks 人工 CRUD 保持 |
| `/settings/ai/{stype}/{field}` | 删除 | 题材四问等既有 Agent 薄工具经 kernel `generate_field` |
| `/settings/ai/characters/{id}/draft|check`、`bootstrap`、`draft-all` | 删除 | `draft_character`、`settings_character_bootstrap` 等 Agent 工具；人工角色 CRUD 保持 |

## Hooks 迁移细节

1. 新增 `settings_hooks_audit`、`settings_hooks_payoff` 薄 Agent 工具（必要时统一命名为 `settings_hooks_*` 并纳入 scopes/tool contracts），复用 kernel 的 `run_hooks_ai`；结果按既有 artifact 语义（可采纳的收束方案走 adoption，纯报告只读）。
2. `HooksSettingForm`、`HooksLedgerPanel` 的 AI 按钮改为 `onAskAssistant` / 既有 chips 触发 Agent，结果由共享 Dock 展示；删除 `hooksApi.draftAi/payoffAi/auditAi/checkAi`。
3. `hooksApi.list/volumes/patch/create/remove/restore` 等人工台账 API 与 undo 不动；人工勾选、添加、修改、回收、撤销保持原行为。
4. 若 `audit/payoff` 的旧 UI 输出没有可直接采纳的落库目标，保持只读结果即可，不伪造采纳；关键是页面不再直连旧 AI 路由。

## 前端清理清单

- `lib/hooksApi.ts`：拆出或删除全部 `/settings/ai/hooks/*` helper；保留 CRUD。
- `HooksSettingForm.tsx`、`HooksLedgerPanel.tsx`：移除 `draftAi/payoffAi/auditAi/checkAi` 调用点并走 Agent；其余 `runAi`/旧 fallback 按实际可达性逐项核对，仅删除旧 AI 分发，不删人工控件。
- `StoryArcForm`、`GenreSettingForm`、`CharacterManager`、`SettingsView`、`WorldSettingPanel`：确认从可见入口不可再触发旧 AI helper；已有旧测试改为断言无旧网络请求。
- 旧 `AiCardModal` 仅保留仍被非 AI 确认流程使用的部分；AI 出卡分支全部删除。

## 兼容策略与发布顺序

- **默认策略：同包直接下线，无转发别名。** C 端前端与本地后端同应用打包发布；旧请求不应存在。重定向到 Agent 会产生假 run/approval 语义，禁止。
- 实施顺序必须保证任何提交都可独立通过：
  1. 内核抽取 + caps/tools 改 import（旧路由仍可暂时存在，测试全绿）；
  2. 补 hooks audit/payoff 工具 + 迁移 hooks UI（旧 hooks 路由可暂时存在，页面无调用）；
  3. 移除所有旧公开路由/前端 helper/AiCardModal 旧分支；
  4. 加 404/依赖/静态字符串守卫与全量测试。
- 如需兼容窗口（仅当发现外部调用者），用显式 `410 Gone` 返回错误码/env gate，记录调用遥测并设截止版本；不新增代理端点，不无限期保留。

## Test Strategy

- 后端：
  - kernel 单测直接调用函数，覆盖旧的 intro/world/arc/genre/characters/hooks 能力，不依赖 HTTP route；
  - v2 Agent tools/caps 回归复用 kernel 后行为不变；
  - 路由列表/TestClient 对每个旧 `/settings/ai/*` 路径断言 404（或兼容期明确 410）；
  - 源码守卫：`settings/ai_kernel.py`、`characters_ai_kernel.py` 不 import `APIRouter`/FastAPI；`main.py` 不再 include 旧 router；
  - hooks 普通 CRUD、人工保存、approve/adopt/effect/undo 回归；
  - `ruff check .`、全量相关 pytest。
- 前端：
  - 组件测试：点击 six-page/hooks AI 入口只触发 Agent/onAskAssistant，不产生 `/settings/ai/*` 请求，不渲染旧 AI 弹窗；
  - hooks 人工新增/编辑/回收/删除/撤销继续通过；
  - `tsc --noEmit`、定向 vitest、design:lint；真实 dev app 六页 + hooks 冒烟（无旧接口请求）。
- 验收：上一轮已绿的全量前后端测试继续通过；新 change 只做路由收编，不改变 v2 协议行为。

