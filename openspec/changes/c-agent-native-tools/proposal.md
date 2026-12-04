## Why

助手当前让模型模仿一套自定义的 `===ACT===` 文本动作协议，而 DeepSeek 这类模型的原生语言是结构化 function calling；真机已出现模型不服从该 DSL、回退到自家 DSML 标记，把半截调用当正文交付给作家的情况。

OpenWorker（`/Users/modoojunko/Desktop/coding/openworker`）的通用做法已经验证过这条路：工具用原生 function calling（schema 随请求下发，模型返回 `tool_calls`）；文本化工具调用做多格式 salvage；抢救失败以可重试错误收口，不把半截调用当回答；懒加载只用于长指令型 skills，工具本身不懒加载 schema，也不提供输出案例。

本 change 就用这套通用原生能力替换项目里的自定义文本 DSL，而不是再定义一层 `tool_spec`／工具案例库。

## What Changes

- **原生工具调用进 harness 层**：harness 只按 provider 声明的能力选择「native tools / 文本兜底」，不在循环里写 vendor 分支；已登记的 OpenAI 兼容 vendor（glm/openai/deepseek）默认走 native，工具 schema 随请求下发，模型返回结构化 `tool_calls`；未知 openai-compat 仍走文本兜底（fail-safe）。
- **不做一次性 spike 门槛**：supports_native_tools 是 provider 能力位（可按 vendor/model 配置）；端点拒绝 tools 或长期不返回结构化调用时，客户端在运行时自动降级到文本协议并记住该能力，不需要发版前人工验证某个 vendor。
- **native 提示词去 DSL**：native 系统提示词不再包含 `===ACT===`、JSON 动作示例或文本工具目录；只保留身份、书情与「工具随请求下发，按描述调用」的简短说明。新增 native 模板；文本兜底模板保留。
- **文本协议只做兜底**：不支持原生 tools 的端点继续走 `===ACT===`，但在其出口补通用文本工具调用 salvage：DSML、`<tool_call>` JSON、Qwen/Hermes `<function=…>` XML、截断 XML、嵌入 `{name,arguments}`、裸 `toolname {args}`；只认本次允许的工具名。
- **泄漏失败必须可重试收口**：文本里仍有工具调用标记、salvage 也救不回时，本轮以可辨识的可重试错误结束（对齐 OpenWorker `UnparsedToolCall` 语义），SHALL NOT 按正常完成或 final 叙述交付；代码围栏里的“讲解型”语法不判泄漏；半截标记不落历史。
- **工具契约层（随执行校验，不占系统前缀）**：每个工具配 `ToolContract`——输入 schema（复用 `Tool.parameters`）＋由 schema 派生的形状示例＋输出形状/示例；native/文本执行前校验模型给的 args，不合声明不执行、不弹授权卡，回喂具体错误＋该工具合法示例，同一工具最多 2 次，另有单 run 参数错误总预算 6 次；工具返回后校验 `ToolResult` envelope。示例只在失败时回喂，不把 61 个工具的案例塞进提示词。
- **不做工具 schema 懒加载／`tool_spec` 元工具**：工具 schema 随 native 请求下发；契约层只做校验与错误回喂，不引入“先查规格”门禁。若未来出现长指令型 skill，再按 OpenWorker 的目录＋`load_skill` 模式单独做。
- **思考卡显示净化**：思考过程展示前去掉 DSML/`<tool_call>`/Qwen XML 标记（仅显示层）；模型原始思考、工具步卡参数与会话存档不改。
- **提示词包**：新增 native 助手模板；文本兜底模板保留并沿用现有示例/禁标记 hygiene；C 端缺包兜底同源。

## Capabilities

### New Capabilities

（无新增 capability。）

### Modified Capabilities

- `ai-client`: 新增原生工具调用能力描述（provider adapter 声明 native_tools / reasoning_echo / deferred_tools 等）与运行时 tools 拒绝降级；文本工具调用 salvage/可重试错误出口。
- `assistant-tools`: 每个工具配输入/输出契约（schema＋形状示例＋输出形状）与启动双向校验。
- `writing-assistant`: 工具调用按 harness 分流（native 不再使用文本动作协议；文本兜底保留）；执行前 args 校验＋坏参数有限重试＋ToolResult envelope 校验；文本泄漏失败以可重试错误收口；native 提示词不再注入文本工具目录。

## Impact

- 代码：`client/backend/ai_client.py`（门面＋共享件）、`ai_providers/`（能力描述、OpenAI/Anthropic transport、StreamEvent/错误/内联 think/超时原语）、`assistant/loop.py`（native 分支去文本协议、文本兜底 salvage/错误收口、执行前 args 校验/重试/结果 envelope）、`assistant/tool_contracts.py`（工具契约库＋校验）、`assistant/prompts.py`（native/text 模板选择）、`assistant/router.py`（harness 判定与提示词装配）、新增通用 salvage 模块。
- 提示词：`awesome-novel-prompts` 仓新增 native 助手模板、更新文本兜底模板；发新提示词包后对已装客户端生效。
- 事件/UI：native 路径不再产生 `===ACT===` 或工具 JSON 正文；参数校验失败显示失败工具步（不弹授权卡）；文本兜底泄漏失败使用现有错误卡收尾（不新增组件）。
- 测试：provider 能力契约测试（假 provider 覆盖 native/text/拒绝 tools 三态）、GLM/OpenAI/DeepSeek native 回归、文本 salvage 各格式、fenced-code 豁免、泄漏可重试错误、工具契约覆盖/示例合法/args 校验/坏结果 envelope/有限重试、native 提示词不含文本协议、全量后端与提示词仓测试。
- 兼容：OpenAI 兼容供应商默认 native；不支持 tools 的端点由运行时 tools 拒绝降级到文本协议；DeepSeek 不再需要单独 spike，能力由 provider 声明与运行时兜底共同保证。

## Design Impact

- 受影响端：C端（桌面客户端）。
- 受影响屏/弹层：无新屏、无新组件；native 下助手正文不再出现文本动作协议；文本兜底泄漏时复用现有错误卡；思考卡仅在显示层净化工具标记（布局/交互不变）。
- 对象状态：沿用助手消息的生成中/完成/错误三态与错误卡；无新增状态语言、无新语气词。
- 两端共享段：不触碰 `base.css`、基础组件类或语气词表；不涉及 S端。
- 原型先行：无新视觉形态，不需要改 `docs/design-c/prototypes/*.html`；实现侧自查即可。
