## ADDED Requirements

### Requirement: 工具调用按 harness 分流

助手 SHALL 按 provider 声明的工具能力（`native_tools` 等）选择工具调用 harness，SHALL NOT 在循环内按 vendor 名分支：native function calling 路径 SHALL 以结构化 `tools`/`tool_calls` 调用工具，系统提示词 SHALL NOT 包含 `===ACT===`、JSON 动作示例或文本工具目录；文本协议降级路径 SHALL 保留 `===ACT===` 与工具目录，仅用于 `native_tools=false` 的 provider。

harness 判定 SHALL 单一来源（显式 env 优先，否则按 provider 能力描述），提示词装配与执行分支 SHALL 使用同一判定，SHALL NOT 出现“提示词说 native、循环走 text”或反向的错配。

新增 native 提示词模板；旧提示词包缺少该模板时，native 路径 SHALL 使用代码侧内置 native 指令兜底，SHALL NOT 回落旧文本协议模板。文本降级路径缺新模板时沿用现有 `===ACT===` 模板。

#### Scenario: native 不注入文本协议

- **WHEN** provider 声明 `native_tools=true`，助手以 native harness 处理一轮对话
- **THEN** 系统提示词不含 `===ACT===`、JSON 动作示例或文本工具目录；工具 schema 随请求下发，模型返回结构化调用

#### Scenario: 文本兜底仍可用

- **WHEN** provider 声明 `native_tools=false`，助手走文本协议降级
- **THEN** 系统提示词含 `===ACT===` 与工具目录，模型按文本协议调用；现有授权与工具执行路径不变

#### Scenario: harness 判定一致

- **WHEN** 显式 env 或 provider 能力位判定为 native/text
- **THEN** 提示词装配与 `AgentLoop` 执行分支使用同一判定，不出现错配

#### Scenario: 新增 provider 不改 harness

- **WHEN** 新增一个声明 `native_tools=true` 的 provider
- **THEN** 只需提供能力描述与格式适配，助手循环与提示词选择逻辑不变

### Requirement: 文本协议兜底的工具调用泄漏收口

文本协议降级路径 SHALL 把供应商原生工具调用标记（DSML、`<tool_call>`、`<function=`、`<parameter=`、`<invoke` 等）识别为协议形状，SHALL NOT 当作普通叙述交付。流式阶段 SHALL 在已知标记起点冻结，SHALL NOT 逐字上屏。

标记完整且能抢救为工具动作时 SHALL 执行工具；抽不出完整调用时 SHALL 判协议错误并触发既有纠错重试。重试后文本仍像工具调用时，本轮 SHALL 以可辨识的可重试错误收口，SHALL NOT 以正常完成或 final 叙述交付；半截标记 SHALL NOT 写入会话历史。代码围栏内的“讲解型”工具语法 SHALL 排除在泄漏检测之外。

#### Scenario: 完整原生标记被抢救

- **WHEN** 模型输出叙述后跟一段可解析的 DSML `invoke/parameter` 标记
- **THEN** 解析为对应工具动作，叙述前缀照常交付，标记不上屏、不入历史

#### Scenario: 只剩闭合残片

- **WHEN** 模型输出只有 `</…invoke>` / `</…parameter>` 这类无法重建调用的残片，重试后仍未恢复
- **THEN** 本轮以可重试错误收口；不把标记当正文、不落历史，界面提供重试

#### Scenario: 代码围栏内讲解不算泄漏

- **WHEN** 模型在代码围栏里举例说明某种工具调用语法（正文并非真实调用）
- **THEN** 不判为泄漏、不报错，按普通回答正常收口

### Requirement: 工具参数校验与有限重试

native 与文本兜底两条路径在执行任何工具前 SHALL 按该工具的输入契约校验模型给的参数。参数不符合 required/type/enum/未知键约束时，SHALL NOT 执行工具、SHALL NOT 弹写类授权卡；SHALL 把具体违规与该工具的合法输入示例作为 tool 结果回喂给模型，允许其修正后重试。

同一工具连续参数错误的容忍次数 SHALL 有上限（默认 2 次，成功执行即清零），并 SHALL 另设单 run 参数错误总预算（默认 6 次），防止模型换工具继续试；任一上限触发 SHALL 以可辨识的可重试错误（如 `InvalidToolArgs`）收口，SHALL NOT 无限循环或假完成。工具执行后 SHALL 校验 `ToolResult` envelope（ok/summary/card/meta）；坏形状 SHALL 收口为工具错误并留日志，SHALL NOT 把坏结果喂给模型。

参数示例 SHALL 只在校验失败时回喂，SHALL NOT 进入系统前缀。自由散文的最终回答没有 JSON Schema，本要求 SHALL NOT 假装校验其语义格式；泄漏检测仍按既有“无协议/无 DSML/无工具 JSON”口径执行。

#### Scenario: 坏参数不执行

- **WHEN** 模型调用 `read_settings` 但缺少必填 `area`
- **THEN** 工具不执行、不弹授权卡；本步返回失败工具步与「缺少必填字段：area＋合法示例」，模型可修正重试

#### Scenario: 修正后执行

- **WHEN** 模型按回喂示例补齐 `area` 后重发
- **THEN** 校验通过、工具正常执行；该工具的错误计数清零

#### Scenario: 连续坏参数收口

- **WHEN** 同一工具连续 3 次给出不符合 schema 的参数
- **THEN** 本轮以 `InvalidToolArgs` 可重试错误收口，不继续执行、不无限循环

#### Scenario: 坏工具结果被收口

- **WHEN** 某工具返回的 `ToolResult` envelope 不合法（如 ok 非布尔）
- **THEN** harness 把它收口为工具错误并留日志，不把坏形状写入模型观察
