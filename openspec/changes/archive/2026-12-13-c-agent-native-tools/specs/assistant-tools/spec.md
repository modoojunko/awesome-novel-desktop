## ADDED Requirements

### Requirement: 工具输入输出契约与启动校验

工具注册表 SHALL 为每个工具配套一份契约：输入 JSON Schema（与 `Tool.parameters` 同源，不得手写第二份）、由 schema 派生的合法输入形状示例、按 kind 声明的输出形状、以及 `ToolResult` envelope 的输出形状示例。

契约示例 SHALL 只用于**参数校验失败时**回喂给模型；SHALL NOT 全量注入系统前缀，SHALL NOT 作为常驻工具目录内容。示例 SHALL 标注为形状示例，SHALL NOT 包含真实书稿或作家数据。

启动校验 SHALL 双向对拍：每个注册工具都有契约、契约没有孤儿；缺契约/孤儿 SHALL 让启动失败，不得静默跳过。

#### Scenario: 注册表全量有契约

- **WHEN** 应用启动装配工具注册表
- **THEN** 每个工具都能取到输入 schema、输入形状示例、输出形状与输出示例，启动校验通过

#### Scenario: 示例是合法形状

- **WHEN** 某工具的输入形状示例按该工具 schema 校验
- **THEN** 示例通过 required/type/enum 校验，不把必然被拒的示例交给模型

#### Scenario: 缺契约拒绝启动

- **WHEN** 注册表存在一个没有契约的工具
- **THEN** 启动校验失败并指出工具名，应用不以缺契约状态提供服务
