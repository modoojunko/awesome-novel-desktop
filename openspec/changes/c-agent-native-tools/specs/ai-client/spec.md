## ADDED Requirements

### Requirement: Provider 工具能力描述与策略选择

AI 客户端 SHALL 以 provider 能力描述（而非 vendor 分支）驱动工具调用策略，至少声明：`native_tools`（是否使用结构化 tools/tool_calls）、`reasoning_echo`（带 tools 的历史是否回传 `reasoning_content`）、`tool_call_stream`（流式 tool_calls 聚合方式）、`deferred_tools`（是否支持 deferred/tool_search）。

harness SHALL 只按能力位选择：`native_tools=true` 走结构化 tools/tool_calls 循环；`false` 走文本协议兜底。工具循环、salvage、错误收口 SHALL NOT 在 harness 内按 vendor 名分支。

已登记的 OpenAI 兼容 vendor（glm/openai/deepseek）SHALL 默认 `native_tools=true`；未知 openai-compat SHALL 保持 false（fail-safe，按需登记）；端点拒绝 `tools`（400/405/明确 unsupported）时，客户端 SHALL 记住该 base_url＋model 的 `native_tools=false`（同网关不同模型不得连坐），并由 harness 切换到文本兜底提示词重试本轮一次；后续请求直接走文本兜底。Anthropic 等非 OpenAI tool 格式的 provider 在适配完成前 SHALL 声明 `native_tools=false`，继续文本兜底。

#### Scenario: native 能力位驱动循环

- **WHEN** provider 声明 `native_tools=true`
- **THEN** harness 下发 tools schema、解析结构化 `tool_calls` 并执行；系统提示词不要求 `===ACT===`

#### Scenario: 文本能力位驱动兜底

- **WHEN** provider 声明 `native_tools=false`
- **THEN** harness 走文本协议；工具目录与 `===ACT===` 由文本兜底路径提供

#### Scenario: tools 被端点拒绝自动降级

- **WHEN** provider 声明 native，但端点对带 `tools` 的请求返回 400/405/明确 unsupported
- **THEN** 客户端记住该 base_url/config 的 `native_tools=false`；harness 切换到文本兜底提示词重试本轮一次并完成；后续请求不再先发 tools

#### Scenario: 不在 harness 写 vendor 分支

- **WHEN** 新增一个声明 `native_tools=true` 的 provider
- **THEN** 只需提供能力描述与格式适配，harness 循环代码不变

### Requirement: 文本工具调用标记的抢救与可重试错误

当请求已向供应商下发 `tools`、模型却把工具调用写成文本时，客户端 SHALL 在交付前尝试 salvage：至少覆盖 DSML、`<tool_call>` JSON、Qwen/Hermes `<function=NAME><parameter=KEY>VAL</parameter></function>`、截断 XML（只保留已闭合参数）、正文中嵌入的 `{"name","arguments"}` 对象，以及裸 `toolname {args}`／`toolname [args]`。salvage SHALL 只认本次实际提供的工具名；未知工具名 SHALL NOT 被抢救。

代码围栏（```/~~~ 或行内代码）内的工具语法 SHALL 视为讲解型文本，不参与泄漏判定。salvage 失败且剥除围栏后的文本仍含工具调用标记时，客户端 SHALL 以可辨识的可重试错误收口，SHALL NOT 把该文本作为正常回答或 final 交付。

#### Scenario: 文本化工具调用被抢救

- **WHEN** 供应商返回 `<tool_call>{"name":"read_settings","arguments":{"area":"premise"}}</tool_call>` 这类文本
- **THEN** 客户端抢救为结构化调用交给调用方，文本不进入正常回答

#### Scenario: 截断 XML 只保留完整参数

- **WHEN** 供应商返回的 Qwen/Hermes XML 在末尾截断，最后一个 parameter 未闭合
- **THEN** 只保留已闭合参数；未闭合参数被丢弃，不猜半截值

#### Scenario: 代码围栏讲解不误判

- **WHEN** 模型在代码围栏里举例说明某种工具调用语法，正文并非真实调用
- **THEN** 不判为泄漏、不报错，按普通回答正常收口

#### Scenario: 抢救失败以可重试错误收口

- **WHEN** 文本仍含工具调用标记且无法 salvage 成任何已知工具调用
- **THEN** 客户端返回可辨识的可重试错误，不产出正常完成文本；调用方可据此展示错误并允许重试
