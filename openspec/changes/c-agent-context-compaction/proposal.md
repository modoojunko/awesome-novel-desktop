# Proposal: c-agent-context-compaction

## Why

当前上下文/压缩存在三个结构问题：压缩边界是轮内转写下标并用用户文本 remap、压缩状态存进会话 meta 首行、预算按固定 128k 与字符估算且不计 system prompt/tools。这会同时导致首次压缩后线程失联、二次压缩失效或切错 span、长用户消息锚错位、模型窗口溢出无恢复，以及每次请求实际发给模型的 system prompt/tool 清单不可重建。需要把上下文与压缩变成事件日志上的确定性投影。

## What Changes

- 新增 `assistant-context`：从 canonical 消息/事件派生模型上下文；消息以稳定 seq/ID 定位；压缩记录 `covered_through_seq`；不再使用压缩视图下标或文本锚 remap。
- 在消息序列上记录 compaction 生命周期（start/summary/end），安全切割保持 native tool call/result 配对；工具结果可先裁剪；支持 `/compact` 与自动压力/context-overflow 两路；溢出后强制压缩并重试。
- 每次模型请求记录请求头：provider/model、contextWindow、输出上限、thinking、system prompt/persona/prompt-pack 版本与哈希、工具清单版本/哈希；完整 system prompt 仅调试时加密捕获。
- 每回合动态上下文（页面/进度/记忆/画像/未保存标记）带来源与版本记录，并保存 `content_ref`（实体类型/id/版本/字段）或受限长度、可加密的渲染快照，不再出现“模型看过但不可重建”的注入；快照随会话清空/删书/删号清除、不进备份；系统前缀保持稳定以维持缓存。
- Token 计量以 provider usage 为锚，预算包含 system prompt 与 tools schema；模型窗口来自模型配置/默认表，不再写死。容量显示给前端。
- 退役 `writing-assistant` 的旧「会话存储与 compact」requirement（由本 change 与新 runtime/client-sync 分担）。

## Capabilities

### New Capabilities
- `assistant-context`: 上下文投影、请求快照、压缩、token 计量与模型窗口。

### Modified Capabilities
- `writing-assistant`: 移除旧的「会话存储与 compact」requirement（存储归 `assistant-storage`，压缩/上下文归 `assistant-context`，线程命令归 runtime/client-sync）。

## Design Impact

- **受影响端**：C端。
- **受影响屏/弹层**：写作助手 dock 的上下文容量条与 `/compact` 回执；不新增屏/弹层。
- **对象状态**：容量条沿用既有警示/中性语气；压缩/溢出提示遵循既有 notice 形态；不新增组件词汇。
- **是否触碰两端共享段**：否。
- **原型先行**：容量条与压缩回执沿用现有原型，不新增视觉形态；若文案/状态行为有变，按既有原型截图与 UX 标准自查登记。

## Impact

- **后端**：`assistant/context.py`、`assistant/compact.py`、`assistant/loop.py`、`assistant/router.py`（`/compact`/请求头/容量）、`ai_client.py`/providers（capacity/usage）、模型配置（context window 属性）。
- **数据**：`agent_compactions`、`agent_requests`（每次请求身份/窗口/工具清单/system 版本/usage）、`agent_context_sources`（动态注入来源/版本）与 `agent_attempts`（输出前缀检查点）；不新增文件。
- **测试**：两次以上压缩、长用户消息、native tool 配对、tokens/usage 锚点、contextWindow 切换、溢出重试、system 前缀稳定与动态上下文可重建。
- **兼容性**：旧会话导入时旧 compaction 边界丢弃，全部消息保留后按新规则重建；旧会话无请求头记录，不承诺精确重建旧 system prompt。
