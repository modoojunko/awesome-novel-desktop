## Context

助手当前用自定义 `===ACT===`＋JSON 的文本动作协议驱动工具；native function calling 只对 `glm`/`openai` 开启（`ai_client.supports_native_tools`），DeepSeek 等走文本协议。DeepSeek 真机已出现模型不服从该 DSL、回退到自家 DSML 标记、把半截调用当正文交付的情况。

OpenWorker 的通用做法（`/Users/modoojunko/Desktop/coding/openworker`）：`TurnEngine` 是通用工具循环，`openai_provider`/`anthropic_provider`/`gemini_provider`/`bedrock_provider` 只做能力声明与格式适配；工具调用走原生 function calling，文本化调用做多格式 salvage，抢救失败以可重试错误收口；懒加载只用于 skills，不用于工具 schema。

**DeepSeek API 事实（官方 Tool Calls 文档，2026-12 核对）**：

- Chat Completion API 支持 tool calls（非思考模式直接支持；V3.2 起 thinking 模式也支持），示例模型即 `deepseek-flash`。
- **deferred tool loading / tool_search 只在 Anthropic API 与 Responses API 支持，Chat Completion API 不支持**；因此“先查规格再激活 schema”的懒加载在现路径上不可行，工具 schema 直接随请求下发。
- 带 `tools` 时历史 assistant 的 `reasoning_content` 必须完整回传，漏回传会 400；本项目已有 `requires_reasoning_echo()` 能力位。

结论：工具调用是 **harness 层的通用能力**；vendor 差异只应该体现为 provider adapter 的能力声明与消息格式适配，不应出现“某个 vendor 单独一套循环/单独一次人工验证”。

## Goals / Non-Goals

**Goals:**

- harness 层只认 provider 能力位：`native_tools` 为真走结构化 tools/tool_calls；为假走文本兜底；循环里不出现 vendor 分支。
- OpenAI 兼容供应商默认 native（含 DeepSeek）；端点拒绝 tools 或长期不返回结构化调用时，运行时自动降级文本协议并记住该能力，不需要发版前人工 spike。
- native 系统提示词不再包含 `===ACT===`、JSON 动作示例或文本工具目录；工具 schema 随请求下发。
- 文本兜底保留 `===ACT===`，补通用 salvage、代码围栏豁免、泄漏失败可重试错误。
- 工具输入契约＝描述＋JSON Schema；输出契约＝真实 tool result；不做工具案例库/懒加载 schema。

**Non-Goals:**

- 不做自定义 `tool_spec`、工具案例库、输出示例或“先查规格”门禁。
- 不做工具 schema 懒加载（Chat Completion 不支持 deferred tools；Anthropic/Responses 的 deferred 能力另立项）。
- 不把全部 Anthropic/Gemini 等非 OpenAI 格式的 native tool_use 一次性接完；harness 留能力位，适配按需扩展。
- 不改工具业务语义、授权梯度、写链、产物卡结构。

## Decisions

### D1：分层——harness 通用，provider 只声明能力

**选择**：定义 `ProviderCapabilities`（provider adapter 提供的数据，不是 vendor 分支）：

- `native_tools: bool`：该 provider/model 是否用结构化 tools/tool_calls。
- `reasoning_echo: bool`：带 tools 的历史是否需要回传 `reasoning_content`（DeepSeek 为 true）。
- `tool_call_stream: "index_deltas" | ...`：流式 tool_calls 的聚合方式。
- `deferred_tools: bool`：是否支持 deferred/tool_search（Chat Completion 为 false）。
- 可选：`parallel_tool_calls`、`strict_schema`。

transport 差异收在 `ai_providers/chat.py`（OpenAI/Anthropic），`StreamEvent`/错误/内联 think/超时原语各自独立在 `ai_providers/{types,errors,streaming,timeouts}.py`；`AIClient` 只做门面与共享件，`AgentLoop` 只读能力位选择策略：

- `native_tools=true` → 通用 native 循环：下发 tools schema，解析结构化 tool_calls，执行并回喂；
- `native_tools=false` → 通用文本兜底：`===ACT===`＋工具目录＋salvage/错误收口。

**理由**：这正是 OpenWorker 的分层；DeepSeek 只是能力矩阵里的一行，不是 harness 里的分支。去掉“某个 vendor 的专用验证/专用代码”。

**备选**：继续在 `AgentLoop` 里按 vendor 判断——不可维护，否。

### D2：默认 native + 运行时降级，不做 spike

**选择**：

- 已登记的 OpenAI 兼容 vendor（glm/openai/deepseek）`native_tools` 默认 true；未知 openai-compat 仍 false（2026-11-16 桩模型判例，fail-safe），按需一行加入；Anthropic 格式的 native tool_use 尚未实现，能力位暂时 false，继续文本兜底。
- 端点拒绝 `tools`（400/405/明确 unsupported）时，客户端把该 base_url＋model 的 `native_tools` 记为 false（进程内/配置级缓存，键为 base+model，同网关不同模型不连坐；类似现有思考参数被拒的 `_THINKING_UNSUPPORTED_BASES`），并抛一个可辨识的 `ToolsUnsupported` 信号；harness 捕获后切换到文本兜底提示词重试本轮一次（因此 native 运行时需要同时拿到 native 与文本两套 system prompt；两套都由 router 按能力位预先装配，切换不重建会话）。
- 可选：扩展模型配置探测（现有 probe）在保存配置时做一次极小 tools 请求，把能力写进配置；这是通用产品能力，不是某个 vendor 的 spike。
- OpenAI 兼容 provider 返回无结构化 tool_calls、文本又像工具调用时，走 salvage；仍失败走可重试错误；连续失败可在该 run 内切文本兜底。

**理由**：能力声明由 provider adapter 给出，真伪由运行时兜底；不需要发版前人工验证 DeepSeek。第一次可能多一次失败请求，但可恢复、可记住。

**备选**：给每个 vendor 写 spike 脚本——与“harness 通用”矛盾，且无法覆盖所有模型/网关，否。

### D3：native 提示词去 DSL

**选择**：`build_system_prompt` 增加 harness 维度：

- native：身份＋书情＋一句「可用工具随请求下发，按工具描述调用；不要用文本协议、DSML、XML 或 JSON 文本调工具」。不含 `assistant_act`、`===ACT===`、JSON 动作示例、文本工具目录。
- 文本兜底：保留 `assistant_act`（工具目录、`===ACT===`、现有示例与禁标记 hygiene）。
- harness 判定单一来源：`ProviderCapabilities` 交给 router 与 `AgentLoop`，提示词与执行分支不得错配。
- 旧包缺 native 模板时用代码侧内置 native 指令兜底，不回落旧文本协议。

### D4：通用文本工具调用 salvage

**选择**：新增独立 salvage 模块（如 `assistant/tool_call_salvage.py`）：

- `strip_fenced(text)`：去 ```/~~~ 与行内代码，用于泄漏检测。
- `salvage_tool_calls(text, known_names)`：DSML、`<tool_call>` JSON、Qwen/Hermes `<function=NAME><parameter=KEY>VAL</parameter></function>`、截断 XML（只保留完整 parameter）、嵌入 `{"name","arguments"}`、裸 `toolname {args}`／`[args]`。
- `looks_like_unparsed_tool_call(text)`：strip_fenced 后仍含 `DSML`、`<tool_call>`、`<function=`、`<parameter=`、`<invoke` 等标记。
- 只认本次允许的工具名；未知工具名不抢救；截断参数丢弃；围栏内文本不判泄漏。

**理由**：这是 OpenWorker 的通用能力，provider/vendor 无关；放在 harness 与 provider 的边界，所有文本兜底共用。

### D5：泄漏失败＝可重试错误

**选择**：native 或文本兜底在 salvage 后仍 `looks_like_unparsed_tool_call` 为真 → 发可辨识的可重试错误（`UnparsedToolCall`），不产出 final、不把原文写入 assistant 历史；代码围栏讲解不报错。UI 复用现有错误卡，文案说人话。

### D6：文本兜底保留，不再叠自定义层

**选择**：不支持 native 的 provider 继续 `===ACT===`；保留目录与协议；本 change 只补 salvage/围栏/错误收口，不新增 `tool_spec`/规格门禁；工具契约的示例只在参数校验失败时回喂（见 D6.5）。

### D6.5：工具契约层（执行前校验＋有限重试）

**选择**：新增 `ToolContract`（每个注册工具一份）：

- `input_schema`：复用 `Tool.parameters`（单一源）。
- `input_examples`：按 schema 生成的**合法具体形状**（枚举取首值、数字取 minimum、对象递归；无 schema 时 `{}`）。
- `output_shape`：按 kind——read=文本摘要、card=候选摘要＋产物卡、write=写入回执。
- `output_example`：`ToolResult` envelope 的形状示例（明确是形状，不是真实内容）。

启动校验：注册表与契约双向对拍，每个工具必须有契约；缺契约/孤儿直接 fail loud。

执行前 gate（native 与文本同构）：模型给的 args 不符合 schema → **不执行、不弹授权卡**；把「缺什么/类型错/未知参数」＋该工具合法示例作为 tool result 回喂；同一工具最多 2 次（`ARG_RETRY_LIMIT`），另设单 run 参数错误总预算 6 次（`ARG_ERROR_BUDGET`，env 可覆盖），成功执行即清账；任一上限触发即发 `InvalidToolArgs` 可重试错误，不进入无限循环。高频工具（read_page_fields/read_settings/read_progress/draft_arc/write_settings_field）用语义化示例 override，schema 派生是底线。执行后校验 `ToolResult` envelope（ok/summary/card/meta），坏形状收口为工具错误并记日志。

**为什么示例不进提示词**：61 个工具的示例全量注入会撑前缀、诱导模型背示例；契约存在代码里，只在**校验失败时**回喂当前工具那一份，既满足“每个工具有输入输出形状”，又不占常驻 token。

**限制**：schema 派生示例是形状，不是语义最佳值；工具实现若需要更贴业务的示例，可在契约里覆盖。自由散文的最终回答没有 JSON Schema，仍只做“无协议/无 DSML/无工具 JSON”交付校验，不假装能校验其语义格式。

### D6.6：思考卡显示层净化

**选择**：前端 `stripToolMarkup` 在渲染思考正文前移除整段 `<tool_call>`/DSML/`<function=...>` 块与残留标签；只作用于思考卡与旧轨迹 `<pre>`，不改模型思考、工具步卡参数、会话存档。

**理由**：思考卡是给作家看的“思考过程”，原生调用标记属于机器语法；工具步卡保留参数是透明设计，两者分开处理。

### D7：能力契约测试（替代 spike）

**选择**：

- harness 单测用假 provider 覆盖能力组合：native=true（结构化 tool_calls）、native=false（文本协议）、tools 被拒（降级）、native 但文本泄漏（salvage/错误）。
- provider adapter 集成测试用真实端点（GLM/OpenAI/DeepSeek 各自配置）验证 capabilities 声明；这是常规 provider 测试，不是发版前人工 spike。
- 模型配置 probe 可选扩展 tools 探测，失败时保存 `native_tools=false`。

### D8：灰度与回滚

**选择**：

- `ASSISTANT_HARNESS=native|text` 可强制回退；`native_tools` 能力位可按 provider/base_url 覆盖。
- 文本 salvage/错误收口可 env 关闭（默认开）。
- 运行时降级记忆可按 base_url 清除（配置变更时重置）。

## Risks / Trade-offs

- **[provider 声明 native 但实际不支持]** → 运行时 tools 拒绝降级＋能力记忆；第一次多一次失败请求，后续走文本兜底；配置 probe 可提前发现。
- **[DeepSeek reasoning 回传要求]** → `reasoning_echo` 能力位（已实现）；provider 集成测试覆盖多步历史。
- **[native prompt 变化回归]** → GLM/OpenAI native 测试矩阵＋真机走查；`ASSISTANT_HARNESS=text` 回滚。
- **[salvage 误判正常正文]** → 只认已知工具名、围栏豁免、截断参数丢弃；未知工具不抢救。
- **[可重试错误 UX]** → 复用错误卡，文案说人话，不放 raw 标记。
- **[native schemas token 体积]** → 已按线程域收窄（`tools_for_thread`），只发当前页签工具；观测 tools 大小/缓存；过大先精简描述，不做自定义懒加载。
- **[Anthropic/Gemini native tools 未接]** → 能力位 false，继续文本兜底；后续按 provider adapter 扩展。

## Migration Plan

1. 抽 `ProviderCapabilities` 与 harness 能力选择（假 provider 测试）；不改变现有行为。
2. native 提示词分叉＋harness helper；GLM/OpenAI 回归。
3. salvage 模块＋native/文本集成；可重试错误。
4. OpenAI 兼容 provider 默认 native（含 DeepSeek）；运行时 tools 拒绝降级；能力缓存。
5. 提示词包：新增 native 模板；文本模板保留；C 端缺包兜底。
6. e2e/真机：native/text 两路径、读类、写授权、产卡、停止/打断、代码围栏讲解。
7. 翻默认；观测错误率、降级次数、步数、tools 大小/token；回滚开关演练。

## Open Questions

- 是否在本 change 同时接 Anthropic native tool_use（能力位已留）；建议另立项，避免 scope 过大。
- 是否把模型配置 probe 扩展成 tools 探测（通用产品能力）；可作为后续小改动。
- 文本 salvage 是否需要在流式阶段也冻结 `<tool_call>`/`<function=`；先按“交付前收口”实现，观测后再决定。
