# Proposal: c-agent-policy-approval

## Why

当前权限判断分散在 `kind`、`feature_key`、`requires_feature`、`write_gate` 和页面/工具各自的条件里：读类工具在 gate 入口直接放行，导致带 `human-taste`/`kb-official` 的读能力可能绕过档位；空 thread 会打开全部工具；授权档位存进每个会话文件，硬地板名单里存在未注册的工具，审批只存在进程内存。需要把“谁能做什么、何时必须问人”收进一个可测试的策略层。

## What Changes

- 新增 `assistant-policy`：单一 PolicyEngine 统一评估 run 上下文、用户档位/权益、书级授权、thread 域与 ToolSpec；读类工具带 feature 也检查；空/非法 thread fail-closed；启动矩阵校验。
- 授权档位保持两层（每写必确认 / 自动·本书，后者仅 MAX）+ 硬地板；档位为书级状态，不复制进每个会话；旧会话 grants 迁移取最严格值不扩大授权；硬地板操作有真实可执行映射，agent 不可自改档位。
- 审批卡与执行复核：每张卡绑定一个 run 内一步（工具名/args hash/预览 hash/目标实体版本/工具策略 hash/run 启动档位与模型快照/过期时间），执行前复核参数、实体版本与策略元数据；任一绑定变化旧卡 `superseded`、旧批准不得执行、追加新 pending 卡并关联旧卡；到期 `expired`、停止 `cancelled` 区分；批准命令幂等；档位/feature/model 使用 run 启动快照（运行中改档不改变当前 run，只影响后续 run）；不提供独立“撤销当前授权”入口；拒绝只向模型回传非诊断语。
- 退役 `writing-assistant` 的旧三档授权 requirement 与 `assistant-chat-ui` 的会话级授权选择器 requirement，替换为书级、两层的策略契约。
- 工具注册表补充策略元数据声明与启动校验；以 MODIFIED requirement 改写旧读类工具“免付费/免档位”表述（`read_prose_checks→human-taste`、`kb_search_craft/kb_read→kb-official`，读工具一律走矩阵）。

## Capabilities

### New Capabilities
- `assistant-policy`: 统一工具/授权/审批策略与执行前复核。

### Modified Capabilities
- `writing-assistant`: 退役三档授权 requirement，剩余由策略层承接。
- `assistant-chat-ui`: 授权选择器改为书级、两层、服务端策略投影。
- `assistant-tools`: 工具声明执行/feature/域/审批元数据，启动矩阵校验。

## Design Impact

- **受影响端**：C端。
- **受影响屏/弹层**：助手输入框授权档位选择器、授权卡、免费档/档位不足的升级卡；无新屏。
- **对象状态**：授权档位仍为两态；硬地板确认沿用授权卡；升级/无权限沿用 gate 卡；不新增组件词汇/语气词。
- **是否触碰两端共享段**：否。
- **原型先行**：授权选择器仅文案/跨线程共享状态变化，沿用现有原型与设计语言；若新增状态行，按既有 dock 原型登记 ADJUSTMENTS。

## Impact

- **后端**：`assistant/router.py`（_gate_fn/execute_gate_event）、`assistant/write_gate.py`、`assistant/tools*.py`、`assistant/scopes.py`、`assistant/tool_contracts.py`、`auth_local/deps.py`、`assistant/session` 书级授权读取。
- **数据**：`agent_book_grants`；审批状态与事件（runtime 的 `agent_approvals/agent_events`）。
- **前端**：授权档位选择器改为书级状态；授权卡/升级卡以服务端状态为准（client-sync 协作）。
- **测试**：工具 × effect × feature × domain × approval 矩阵、空 thread、read-feature、硬地板、档位变更中运行、跨账号。
