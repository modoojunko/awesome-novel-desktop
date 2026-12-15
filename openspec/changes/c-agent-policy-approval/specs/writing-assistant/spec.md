## REMOVED Requirements

### Requirement: 写类工具受授权梯度管控且写后可撤销

**Reason**：旧 requirement 的三档授权、会话级未决授权与“写后撤销仅靠版本历史”的语义已被书级两层授权、草稿硬地板、runtime 的审批持久化与策略层复核取代；放行/审批/拒绝边界不能同时由两套 requirement 定义。

**Migration**：两层授权、硬地板、授权档位书级/运行快照、审批预览/复核见 `assistant-policy`；审批持久化/过期/事件见 `assistant-runtime`；写 effect、回执和撤销见 `assistant-visible-write`/`assistant-runtime`。

## MODIFIED Requirements

### Requirement: 档位门控与免费体验

助手对话本身 SHALL 对登录用户可用（吃用户自配模型 Key）；未配置 Key 时 SHALL 在对话内出配置引导卡，SHALL NOT 以报错打断对话流。工具 SHALL 按统一策略矩阵与档位门控：只读工具 SHALL NOT 因 kind=read 而一律免费；声明了 feature 的读类工具与只读检索（含知识库只读召回）SHALL 按对应 feature 判定（如 `read_prose_checks→human-taste`、`kb_search_craft/kb_read→kb-official`，无权益时出升级引导且不返回结果/不执行 handler）；未声明任何 feature 或付费键的读类工具与问答按矩阵放行；**执行类工具（书内实体写、知识库写、页面字段写）SHALL 要求 `assistant-execute`（标准起发放），未授权时 SHALL 在对话内出升级引导卡（说明标准起可让助理动手），MUST NOT 执行任何写入、MUST NOT 以 403/异常打断对话流**；生成/起草类按各自既有能力键（`ai-plan` 标准起、`ai-generate` PRO 起等）；发散类工具 MAX。免费体验 SHALL NOT 设轮数闸；长对话成本由 compact 与上下文预算控制。

#### Scenario: 免费用户点干活 chip
- **WHEN** 免费档作家点击「起草角色」等需要动手的 chip
- **THEN** 对话内出现升级引导卡（说明标准起后可让助理执行），对话流不中断，且无任何写入发生

#### Scenario: 免费用户要求改设定
- **WHEN** 免费档作家对助手说「把反派动机改成复仇」
- **THEN** 助手回升级引导卡（标准起可执行），不弹授权卡、不执行、不产生回执

#### Scenario: 标准用户执行走授权梯度
- **WHEN** 标准档作家（快照含 `assistant-execute`）要求改设定且授权档位为默认
- **THEN** 助手弹授权卡（列出实体/字段/预览），批准后执行并落回执与撤销入口，不出现升级卡

#### Scenario: 未配 Key 引导
- **WHEN** 未配置任何模型 Key 的作家向助手发消息
- **THEN** 助手在对话内回配置引导卡（去配模型），历史对话保留

#### Scenario: 读类工具按 feature 门控

- **WHEN** 免费档用户请求 `read_prose_checks`、`kb_search_craft` 或 `kb_read`
- **THEN** 对话内出现对应档位的升级引导卡，不返回检测问题行或官方知识内容、不执行工具 handler；不能因它们是只读工具而绕过；有对应权益的用户正常获得结果

