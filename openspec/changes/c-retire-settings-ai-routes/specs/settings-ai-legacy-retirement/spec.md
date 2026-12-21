## Purpose

定义设定域旧 AI HTTP 路由的收编边界：能力内核保留、公开旧路由退役、钩子 AI 迁移到统一助手协议；人工表单与 hooks 人工 CRUD 不因退役而改变。

## ADDED Requirements

### Requirement: 旧设定 AI 公开路由 SHALL 不再暴露

后端 SHALL NOT 注册或挂载旧 `/api/novels/{project_id}/settings/ai/*` 路由，包括简介、世界、主线、题材通用字段、hooks AI 与角色 AI 的 draft/check/bootstrap/draft-all/adopt 接口。旧路径请求 SHALL 返回不可用（直接 404；如设兼容窗口只能显式 410 且有截止条件），SHALL NOT 静默转发到 v2 Agent 或保留无限期别名。

#### Scenario: 旧写入口不可调用

- **WHEN** 客户端直接请求 `POST /api/novels/{id}/settings/ai/intro/adopt`
- **THEN** 服务端 SHALL NOT 写入简介或创建 Agent run；旧路径返回 404（或显式兼容期 410），并使用返回可读错误

#### Scenario: 所有旧设定 AI 子路径统一下线

- **WHEN** 路由枚举或请求覆盖 `/settings/ai/intro/*`、`/world/*`、`/arc/*`、`/hooks/*`、`/characters/*`、`/settings/ai/{stype}/{field}`
- **THEN** 它们 SHALL 全部不在公开路由表；`main.py` SHALL NOT include 旧 `settings_ai_router` / `characters_ai_router`

### Requirement: 生成能力迁入无路由依赖内核且 Agent 行为不变

旧路由模块承载的能力 SHALL 抽到不含 APIRouter/FastAPI 路由装饰器的内核；新 assistant caps/tools SHALL 只从内核 import，并保持既有工具名、入参、artifact/adoption、问题卡、阶段进度与错误语义。

#### Scenario: caps 不依赖旧路由模块

- **WHEN** 静态检查 assistant caps/tools 与 kernels 的导入
- **THEN** caps/tools SHALL NOT import `settings.ai_router` / `settings.characters_ai`；kernel SHALL NOT 定义 `APIRouter` 或路由装饰器

#### Scenario: 设定生成与采纳保持 v2 行为

- **WHEN** 作家通过对话请求简介/世界/主线/文风/题材/角色生成并采纳
- **THEN** 相关 Agent 工具仍产出同形状 artifact，采纳仍经 approval/effect/回执/撤销链，不因旧路由下线改变

### Requirement: Hooks AI 迁移到统一助手且人工 CRUD 保留

hooks 台账的 AI 起草/体检/审计/收束方案 SHALL 通过 Agent 薄工具与统一 Dock/事件链提供（补齐 audit/payoff 等价工具）；页面 SHALL NOT 调用 `/settings/ai/hooks/*`。hooks 人工列表、新增、编辑、回收、删除、恢复及普通保存 API SHALL 保持可用。

#### Scenario: hooks AI 按钮走 Agent

- **WHEN** 作家点击 hooks 台账/表单的 AI 起草、体检、审计或收束按钮
- **THEN** 页面 SHALL 发起统一助手指令/工具调用，不请求 `/settings/ai/hooks/*` 或旧 AI 弹窗；结果按 artifact/read_only 语义呈现

#### Scenario: hooks 人工台账操作不回归

- **WHEN** 作家在不调用 AI 的情况下新增、编辑、回收、删除或恢复 hooks
- **THEN** 原 hooks 人工 API、校验、列表刷新与撤销行为 SHALL 与收编前一致

### Requirement: 前端与测试 SHALL 移除旧协议依赖

前端 SHALL 删除 `hooksApi` 旧 AI helper 及尚未迁移的 `/settings/ai/*` 调用；普通表单保存、人工控件与 v2 assistant 客户端保持。测试 SHALL 以 404/无旧请求/静态导入守卫验证退役，并保留人工 CRUD 与 v2 回归。

#### Scenario: 前端无旧 AI URL

- **WHEN** 扫描当前 `client/frontend/src` 业务代码或运行 hooks/设定组件测试
- **THEN** SHALL NOT 存在 `/settings/ai/` 请求或旧 AI helper 调用；点击 AI 入口只产生 Agent/onAskAssistant 路径

#### Scenario: 人工操作回归

- **WHEN** 退役后直接手工编辑任一设定页并保存/确认，或操作 hooks 人工 CRUD
- **THEN** 对应原有 REST 保存/CRUD 请求与页面状态保持正常，不依赖已删除路由

