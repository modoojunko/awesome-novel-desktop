# Proposal: c-retire-settings-ai-routes（设定域旧 AI 路由收编与退役）

## Why

`c-settings-unified-protocol` 已把设定六页的可见 AI 入口迁到统一助手协议，但遗留服务端实现与少量前端调用仍在，形成两套并行入口：

- `settings/ai_router.py`、`settings/characters_ai.py` 仍把旧生成/写入接口注册为公开 HTTP 路由，并在 `main.py` 挂载；其中 `/settings/ai/intro/adopt` 等写入口绕过 v2 Agent 的授权、write effect 与撤销链。
- 新 assistant 的 `caps/settings.py`、`caps/world.py`、`tools_settings.py` 反向依赖这些路由模块里的函数（`intro_ai`、`generate_field`、`run_arc_ai`、`run_hooks_ai`、`draft_style_core`、bootstrap 核等），所以这些文件不能直接删除。
- `hooksApi.ts` 与 `HooksSettingForm` / `HooksLedgerPanel` 仍直接请求 `/settings/ai/hooks/draft|audit|payoff|check`；新 Agent 目前只有 `settings_hooks_draft` / `settings_hooks_check` 两个薄工具，`audit` / `payoff` 还没有等价 Agent 工具路径。
- `c-settings-unified-protocol` 的 tasks 4.4 以「旧路由按 v1 兼容窗口保留」关闭；该兼容窗口没有截止条件、调用遥测或下线守卫，实际成为永久双轨，PR #1214 评论「为什么不把遗留的一起解决」仍未关闭。

## What Changes

1. **拆内核与 HTTP 适配层**：把 `settings/ai_router.py` 与 `settings/characters_ai.py` 内的纯生成/校验/上下文能力抽到无 FastAPI 路由依赖的内核模块；assistant caps/tools 只 import 内核。
2. **补齐 hooks Agent 等价能力**：复用同一内核为 `hooks audit/payoff` 提供薄 Agent 工具，使钩子台账 AI 操作全部能走统一 artifact/授权/事件链；保留 hooks 人工 CRUD 与普通保存 API。
3. **前端剩余直调迁移**：移除 `hooksApi.ts` 的 `/settings/ai/*` AI helper 及 `HooksSettingForm` / `HooksLedgerPanel` 的旧直调触发，改由 `onAskAssistant`/统一助手承担；保留 hooks 人工增删改、保存、撤销等 C 端操作。
4. **删除旧公开路由**：删除 `/settings/ai/intro/*`、`/settings/ai/world/*`、`/settings/ai/arc/*`、`/settings/ai/hooks/*`、`/settings/ai/{stype}/{field}`、`/settings/ai/characters/*` 的 APIRouter 端点与 `main.py` include；不保留永久别名或静默重定向。
5. **守卫与证据**：新增路由不存在（404）、内核无 FastAPI 依赖、前端无 `/settings/ai/` 旧调用、人工 CRUD 与 v2 Agent 工具不受影响的回归；本地跑相关前后端测试与真实 dev app 六页 + hooks 冒烟。

## Capabilities

### New Capabilities

- `settings-ai-legacy-retirement`: 设定域旧 AI 公开路由的收编、内核化、前端残余迁移与退役守卫。

### Modified Capabilities

- 无。人工表单保存链、hooks CRUD、`writing-assistant` v2 协议不变。

## Impact

- 后端：`settings/ai_router.py`、`settings/characters_ai.py`、`main.py`、新增内核模块；`assistant/caps/*`、`assistant/tools_settings.py` 改 import；hooks 薄工具补齐；对应测试迁移。
- 前端：`lib/hooksApi.ts`（拆 AI helper 与 CRUD）、`HooksSettingForm.tsx`、`HooksLedgerPanel.tsx` 及对应测试；其它仅剩的历史 `runAi` 回调核对清理。
- 数据：无 schema/数据迁移；v2 会话、artifact、effect、hooks 数据不变。
- 兼容：桌面端 C 端与本地后端同包发布，无外部公开 API 消费者证据；推荐直接下线。如上线时发现外部调用，只允许显式短期 `410 Gone` 兼容，禁止把旧端点转发到 Agent 新链（旧请求没有 approval/run 语义）。

