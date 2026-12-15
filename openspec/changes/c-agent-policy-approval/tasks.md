## 1. 策略模型与矩阵

- [x] 1.1 定义 ToolSpec 策略字段与 PolicyEngine 结果类型；把现有工具注册表逐项映射到 effect/feature/domain/risk/approval（验证：矩阵单测覆盖全部工具，无遗漏）
- [ ] 1.2 接入所有工具/命令执行入口：移除按 `kind == "read"` 的提前放行；缺 feature/域/空 thread/未知工具 fail-closed（验证：read-feature、空 thread、域外、未知工具测试）
- [x] 1.3 启动校验：注册表 × 策略表双向对拍；未声明/引用表外工具/空 thread 解析失败阻止加载（验证：启动校验测试）
- [ ] 1.4 修正功能门边界：`read_prose_checks→human-taste`、`kb_search_craft`、`kb_read→kb-official` 按档位执行；补矩阵与升级卡测试；与 active tier change 的 specs 对拍（验证：feature gate/升级卡测试）
- [ ] 1.5 以 MODIFIED requirement 改写旧 assistant-tools `正文检测问题行按需查询`/`题材目录选择工具`/`执行类工具声明所需能力键` 中“读类免付费/免档位”表述，以及 writing-assistant `档位门控与免费体验`：统一读工具 feature 矩阵，读类不再因 kind 免费（验证：`openspec validate` + 旧 requirement 文本 diff + 测试）
- [x] 1.6 启动矩阵/矩阵测试断言：带 feature 的读工具不得被声明成无 feature；读类仅 `assistant-execute` 豁免，不豁免 feature（验证：矩阵覆盖注册表 100%）

## 2. 授权档位与审批语义

- [x] 2.1 新增/迁移书级 `agent_book_grants`；`/auth`、permission-tier 写书级；新会话继承；删除会话 meta grants 的运行时依赖（验证：跨线程/新会话/legacy allow_all 测试）
- [x] 2.2 实现两层授权与硬地板规则：`confirm_each`、`allow_book`（仅 MAX）、human_only；授权档位只能作者命令修改（验证：档位矩阵、非 MAX 拒绝、硬地板测试）
- [ ] 2.3 授权卡预览走真实写链；不合法参数不弹卡并回喂人话（验证：schema/预览测试）
- [x] 2.4 审批绑定与 superseded：保存 args_hash/preview_hash/target_versions_json/tool_policy_hash/binding_hash/run 快照/expires_at；待批准或已批准→执行前参数/实体版本/策略元数据变化时旧卡置 superseded、旧批准不得执行、追加新 pending 并关联旧→新；到期 expired、停止 cancelled 区分；批准幂等；拒绝只给模型非诊断语；审计理由只给作者（验证：参数变化/版本冲突/策略元数据变化/新卡/旧卡只读/停止/过期/幂等/运行中切档测试）
- [x] 2.4a 不实现“撤销当前授权”命令/事件；仅拒绝 pending、停止 run、调低档位（后续 run）三条控制路径；删除相关测试/文档承诺（验证：命令/事件清单无 revoke + 切档仅后续生效测试）
- [x] 2.5 清理硬地板名单：未注册无 handler 的条目移除或提供真实 handler；未来 destructive 工具策略元数据必填（验证：矩阵清单与注册表一致）

## 3. 前端与规格退役

- [x] 3.1 授权选择器改为书级状态、两层；`/auth` 命令与选择器共用同一策略；切线程/新会话/重启状态一致（验证：前端单测 + e2e）
- [x] 3.2 授权/升级/硬地板卡按服务端事件显示；失败 409/网络错误不误标为拒绝（验证：卡状态矩阵 + client-sync fixture）
- [ ] 3.3 更新/退役 `writing-assistant` 旧三档授权 requirement 与 `assistant-chat-ui` 会话级授权 requirement（验证：`openspec validate` + 相关回归）
- [ ] 3.4 更新 `assistant-tools` 策略元数据 requirement 与相关启动校验（验证：tool contract/registry 测试）

## 4. 测试与评审

- [x] 4.1 全矩阵测试：每个工具 × 用户档位 × feature × 域 × 授权档位 × approval 结果（验证：自动化矩阵）
- [ ] 4.2 并发/运行中变更：run 快照、档位切换、跨账号、跨书、会话继承（验证：pytest + e2e）
- [x] 4.3 与 runtime/client-sync 交叉：审批事件/过期/停止/取消一致；回归全部 gate 相关测试（验证：集成测试与评审记录）
- [x] 4.4 `openspec validate` 与后端/前端门禁（验证：命令与输出）
- [x] 4.5 交叉对拍 runtime 的 `continue_one/all`、`/new`、`/compact`、history continue 命令与审批状态事件；确认 client-sync 使用同一 approval superseded/档位字段（验证：跨 change 契约测试）
