## 1. Provider 能力描述与 harness 通用选择

- [ ] 1.1 新增 `ProviderCapabilities` 描述（`native_tools`／`reasoning_echo`／`tool_call_stream`／`deferred_tools`，可扩展）；provider adapter 提供该描述，默认：OpenAI 兼容 `native_tools=true`（含 DeepSeek），Anthropic native tool_use 适配前 `native_tools=false`；验证：能力描述单测与 provider 工厂映射。
- [ ] 1.2 `AgentLoop` 只按能力位选择 native/text 策略，循环内不出现 vendor 名分支；验证：代码检索无 vendor 判断，假 provider 覆盖两种能力。
- [ ] 1.3 router 按能力位装配 native 与文本两套 system prompt（native 时不注入 `===ACT===`/工具目录；文本时保留），并把两套都交给 loop 以支持运行时降级；验证：两套 prompt 的内容断言，切换后提示词一致。
- [ ] 1.4 通用能力契约测试：假 provider 覆盖 native 结构化调用、文本协议、tools 被拒降级、native 文本泄漏 salvage/错误四态；验证：四种场景全绿，且新增 provider 不需要改 harness。

- [x] 1.5 transport 类与流式原语文件级拆分：`ai_providers/chat.py`＋`types/errors/streaming/timeouts`；AIClient 只做门面；验证：全量 3713 passed（拆分后复跑）。

## 2. 运行时 tools 拒绝降级

- [ ] 2.1 客户端识别端点拒绝 `tools`（400/405/明确 unsupported），按 base_url/config 记住 `native_tools=false`，抛可辨识的 `ToolsUnsupported` 信号；验证：模拟拒绝的假客户端触发信号与缓存。
- [ ] 2.2 harness 捕获信号后切到文本兜底提示词重试本轮一次，不重复用户消息、不产生半截 assistant 行；验证：事件流、转写、步数断言。
- [ ] 2.3 能力缓存生命周期：同 base_url 后续请求直接走文本；模型配置变更/进程重启可重置；验证：缓存读写与重置单测。
- [ ] 2.4 可选：模型配置探测扩展 tools 探测（保存配置时极小请求），失败写 `native_tools=false`；验证：探针成功/失败两条路径。

## 3. Native 提示词分叉

- [ ] 3.1 native 系统提示词去 DSL：不含 `===ACT===`、JSON 动作示例、文本工具目录；只保留身份/书情＋「工具随请求下发，按描述调用，不要用文本协议/DSML/XML/JSON 文本调工具」；验证：native system 断言。
- [ ] 3.2 文本兜底系统提示词保持：含工具目录＋`===ACT===`＋现有示例/禁标记 hygiene；验证：text system 断言。
- [ ] 3.3 旧包兜底：native 缺新模板时用代码侧内置 native 指令（不得回落旧文本协议）；文本缺新模板时沿用旧 `assistant_act`；验证：缺包两条路径断言。
- [ ] 3.4 提示词仓：新增 native 助手模板，文本模板保留；`sync.py lint`＋`pytest tests/`＋manifest/README 重新生成；C 端兜底同源；验证：提示词仓闸门全绿。

## 4. 通用 salvage 模块

- [ ] 4.1 新增 `assistant/tool_call_salvage.py`：`strip_fenced(text)`、`salvage_tool_calls(text, known_names)`、`looks_like_unparsed_tool_call(text)`；验证：模块可导入，纯函数单测。
- [ ] 4.2 支持格式：DSML（把 actions.py 现有解析迁到本模块单一实现）、`<tool_call>` JSON（数组/字符串化 arguments）、Qwen/Hermes `<function=…>` XML、截断 XML（只保留已闭合 parameter）、嵌入 `{"name","arguments"}`、裸 `toolname {args}`／`toolname [args]`；验证：每格式一个 salvage 用例。
- [ ] 4.3 安全约束：只认 `known_names`；未知工具名不抢救；截断参数丢弃；代码围栏内不检测；验证：未知工具、半截参数、围栏讲解三用例。
- [ ] 4.4 `actions.py` 的 DSML 解析改为引用本模块，文本协议行为不变；验证：现有 DSML/协议测试全绿。

## 5. Native 分支集成

- [ ] 5.1 native 流结束后无 `native_calls` 时调用 salvage（known_names＝当前 schemas 的 name 集合）；成功则转成 native 调用并只保留标记前叙述；验证：假客户端返回文本工具调用，工具被执行、正文无标记。
- [ ] 5.2 salvage 失败且 `looks_like_unparsed_tool_call` 为真 → 发 `error` 事件（可辨识错误类型，如 `UnparsedToolCall`），不产出 final、不把原文写入 assistant 历史；验证：连续两次泄漏的回合断言错误事件、无 final、历史无标记。
- [ ] 5.3 正常回答（无工具标记）仍按 native final 收口；代码围栏讲解不报错；验证：两种文本用例。
- [ ] 5.4 native 提示词/工具 schema 下不再依赖任何 `===ACT===` 解析路径；验证：native 回合的 events 不含文本协议解析产物。

## 6. 文本协议兜底集成

- [ ] 6.1 文本协议保留 `===ACT===` 与目录；不新增 `tool_spec`/规格门禁/案例库；验证：text 路径行为与改动前一致（除泄漏收口）。
- [ ] 6.2 文本泄漏路径：`parse_action` 协议错误重试一次；重试后仍 `looks_like_unparsed_tool_call` → 可重试错误收口，不交付 final/degraded 原文；验证：连续两次泄漏的无哨兵/DSML 回合。
- [ ] 6.3 完整文本工具调用 salvage：`<tool_call>`/Qwen XML/嵌入对象等能转成 `Action(tool)` 并执行；未知工具不抢救；验证：各格式一个用例。
- [ ] 6.4 代码围栏豁免：围栏里的工具语法按普通回答收口；验证：讲解型文本不报错。
- [ ] 6.5 半截标记不入历史；`_REPLY_FALLBACK` 不再拼原文片段；验证：坏协议用例的历史/界面断言。

## 6.5 工具契约层

- [x] 6.5.1 新增 `ToolContract`：输入 schema（复用 `Tool.parameters`）＋schema 派生合法形状示例＋输出形状/envelope 示例；验证：每个注册工具契约覆盖，`tests/test_tool_contracts.py::test_generated_examples_are_schema_valid` 通过。
- [x] 6.5.2 启动双向校验：缺契约/孤儿 fail loud；验证：`validate_tool_contracts()==[]`、覆盖测试通过。
- [x] 6.5.3 native/文本执行前 args 校验：不合声明不执行、不弹授权卡，回喂具体错误＋合法示例；同一工具 2 次上限＋单 run 总预算 6 次，成功即清账，超限 `InvalidToolArgs`；验证：native/文本坏参数重试与超限测试通过。
- [x] 6.5.4 工具结果 envelope 校验：坏 `ToolResult` 收口为工具错误并留日志；验证：`test_bad_tool_result_envelope_coerced_to_tool_error` 通过。
- [x] 6.5.5 黄金集 stub 改用契约示例，避免用坏 args 测路由；验证：`tests/test_assistant_golden.py` 26 passed。

## 6.6 思考卡显示净化

- [x] 6.6.1 前端 `stripToolMarkup`：渲染前移除 `<tool_call>`/DSML/Qwen XML 块与残留标签；工具步卡不改；验证：`stripToolMarkup.test.ts` 6 passed、`Aui2Dock.test.tsx` 57 passed、`tsc --noEmit` 通过。

## 7. 测试与回归

- [ ] 7.1 更新既有助手测试夹具与 golden：native 提示词断言、文本协议行为、错误收口；验证：`pytest client/backend/tests/test_assistant_*.py tests/test_page_scopes.py -q` 全绿。
- [ ] 7.2 新增专项测试：salvage 各格式、fenced-code 豁免、native salvage/错误、文本兜底错误、未知工具不抢救、能力切换；验证：专项文件全绿。
- [ ] 7.3 前端回归：错误卡显示可重试错误；工具步卡/正文无 `===ACT===`/DSML/工具 JSON；验证：`Aui2Dock` vitest 全绿，新增错误收口用例。
- [ ] 7.4 全量后端测试：`pytest tests/ -q -m "not perf"`；验证：全绿（记录 passed/skipped）。
- [ ] 7.5 `ruff check`（含 F811/F821/F841）与提示词仓测试；验证：两条命令均通过。

## 8. 灰度、发包与真机

- [ ] 8.1 开关：`ASSISTANT_HARNESS=native|text` 可强制回退；`native_tools` 能力位可按 provider/base_url 覆盖；文本 salvage/错误收口可 env 关闭；验证：两态核心用例。
- [ ] 8.2 提示词包发布（独立仓）：新版本号＋`min_client_version`；发布后本机同步验证 native/文本模板生效；验证：已装包读取内容与源仓一致，冒烟通过。
- [ ] 8.3 真机走查：native（GLM/OpenAI/DeepSeek，若端点支持）与文本兜底各跑读类、写类授权、产卡、停止/打断、代码围栏讲解；验证：每场景记录正文无技术文本、错误卡时机、工具步。
- [ ] 8.4 指标对比：协议错误率、tools 拒绝降级次数、错误卡重试率、平均步数、native tools 大小、前缀 token/缓存命中；验证：与旧基线对比报告写入 change 目录。
- [ ] 8.5 翻默认并做回滚演练：`ASSISTANT_HARNESS=text` 即时恢复文本兜底；验证：回滚后同一场景行为恢复旧态。

## 9. 收尾

- [ ] 9.1 更新 `openspec/specs/ai-client` 与 `writing-assistant`（归档时由 delta 合并）；验证：`openspec validate c-agent-native-tools --type change --strict` 通过。
- [ ] 9.2 记录 provider 能力扩展流程（新增字段、契约测试、运行时降级、回滚）与 salvage 格式扩展指南；验证：指南含 1 个新增 provider 示例与 1 个新增格式示例。
