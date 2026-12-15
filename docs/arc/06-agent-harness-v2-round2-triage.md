# AI Agent Harness v2 — 第二轮评审责任分派与关闭门禁

> 架构师：lead（本文件）  
> 日期：2026-12-15  
> 输入：`docs/arc/06-agent-harness-v2-review-2.md` 与四路第二轮评审记录  
> 规则：本文件只做责任分派与关闭定义，不代替修复。产品口径由产品经理定稿；前端负责 `c-agent-client-sync` 与客户端契约；后端负责运行时/数据/迁移/策略/上下文/知识记忆；架构师复核后门禁关闭。
> **最终状态（2026-12-15）**：产品决定见 `06-agent-harness-v2-product-decisions-2.md`；后端/前端已按本文件修复；架构师复核 **Gate PASS**；五个 change `openspec validate --strict` 通过。以下保留分派/关闭定义记录。

## 角色与文件边界

- **产品经理**：只决定产品状态、文案、入口、默认值、恢复/清空语义；先产出决策文件，不直接改技术规格。
- **前端**：修改 `openspec/changes/c-agent-client-sync/**` 与客户端契约；涉及服务器数据模型时依赖后端的实现定义。
- **后端**：修改 `c-agent-runtime-sqlite/**`、`c-agent-context-compaction/**`、`c-agent-policy-approval/**`、`c-agent-kb-memory/**`（含其中的 proposal/design/specs/tasks 与 `frontend-auth-heal` 相关增量）。
- **架构师**：复核产品决策、跨 change 一致性、`openspec validate`、迁移/数据不变量；未通过前不得进入实现。总体设计和评审文档由架构师收尾更新。
- **禁止**：本轮不实现产品代码；不改主 `openspec/specs`（通过 change delta 表达）；不重新打开用户已确认口径（升级入口/用户触发、不自动迁移；SQLite 唯一业务存储；授权两层+硬地板；记忆暂停只控画像；账号删除只清助手数据作品保留；单书交付不带助手私聊、完整备份 v10；资源默认 2/10/1,000,000；书级知识保护本地修改和官方降级副本）。

## 关闭项

### 已关闭（架构师直接修复）

| ID | 问题 | 结果 |
|---|---|---|
| R2-24 | 自动补迁/第二条助手迁移入口与“保持现有升级逻辑”冲突 | 已改为仅用户从既有“本机旧版本数据”入口再次点击迁移；规范已改并 validate 通过 |

### P0 责任项（角色已修复，架构师复核 PASS）

| ID | 问题 | 责任 | 关闭定义 |
|---|---|---|---|
| R2-01 | 旧读类工具“免费/免档位” requirement 与 PolicyEngine 冲突 | 后端 | 在 policy change 中 MODIFY/REMOVE 旧表述；带 feature 读工具统一过矩阵；补 `read_prose_checks→human-taste`、`kb_search_craft/kb_read→kb-official` 测试 |
| R2-02 | db-generation 完整性判定被退役旧助手表/FTS shadow 表破坏 | 后端 | 显式把旧助手源表与 FTS 派生表/shadow/触发器从 plan、metadata、tables_skipped 中排除；旧助手表只由 importer 读；补 carry/完整性/清理门禁测试 |
| R2-03 | 记忆确认/敏感提案无持久化模型与交互契约 | 产品 → 后端 + 前端 | 统一 interaction 表（字段/状态/证据/归属）、命令/事件、snapshot/回放/删除/备份；产品定生命周期/是否阻塞 run/入口/清空范围 |
| R2-04 | 队列 `prose` 快照与旧 `prose_text` 不落库互斥 | 产品 → 前端 | 明确二选一；推荐允许作为队列项快照且仅队列生命周期保留，备份不导出；更新旧 requirement 与保留/清理/测试 |
| R2-05 | 旧备份缺助手段与当前助手数据/画像/单书交付语义不定 | 产品 → 后端 | 明确缺段是否触碰现有助手数据、画像恢复策略、单书交付排除书级决策/记忆等；更新 backup v10 规格与文案 |
| R2-15 | 备份 v10 恢复缺 user/book/session/message/artifact/thread 映射 | 产品 → 后端 | 列出 assistant 导出表/字段、恢复账号/新书重绑定、thread 指针、幂等与不恢复活动 run；补迁移测试 |
| R2-26 | 管理入口/清空/确认卡等产品状态 | 产品 → 前端 + 后端 | 按 R2-03/R2-19 一并关闭；不得以“待产品确认”留在实现前 |

### P1 责任项（角色已修复，架构师复核 PASS）

| ID | 问题 | 责任 | 关闭定义 |
|---|---|---|---|
| R2-06 | “连接中断”未区分客户端订阅断线/上游模型流断线 | 后端 + 前端 | 术语条款统一；客户端断开不改变 run；只有上游/停止/重启产 interrupted；补对照测试 |
| R2-07 | thread 与 session 的 run 唯一/队列边界；历史“继续此对话”无守卫 | 产品 → 后端 + 前端 | 明确 thread/session 语义（推荐 thread 级 run/队列 + 切换守卫）；`/new`、`/compact`、继续历史给确定结果；补并发/队列测试 |
| R2-08 | stop 暂停队列、held 状态无持久字段/恢复命令/新提交规则 | 产品 → 后端 + 前端 | 定义暂停/held 状态、resume/continue 幂等命令、dequeue 检查、逐条/批量、新提交行为、`/new` 队列处理与 UI 文案 |
| R2-09 | 审批缺实体版本绑定字段与 stale/superseded 状态 | 产品 → 后端 + 前端 | 保存 target versions/绑定 hash；定义需重新确认状态/事件/旧卡失效/新卡关联/冲突返回与 UI 文案 |
| R2-10 | 删书/账号删除枚举不全，可能残留 inbox/held/thread 等 | 后端 | 按 scope 枚举全部 `agent_*` 及相关表；fence 后清理；补零残留/无幽灵测试 |
| R2-11 | run 未保存 maintenance generation，旧 worker 可能越过 fence | 后端 | run/inbox 启动快照保存 generation；dequeue/submit 校验 fence/current generation；fence 活动约束与并发测试 |
| R2-12 | 书/线程/用户级状态缺事件/版本通道，多窗口留旧值 | 后端 + 前端 | 明确 scope 事件流/版本或等价收敛机制，覆盖 grants/current_session/队列暂停/画像暂停；快照/overview 与测试 |
| R2-13 | 账号登出/换号/删除缺后端触发；`deleted` 信号或在 401 丢失 | 后端 + 前端 | 本地后端受控登出/换号/删除入口，先 fence/取消/held；账号删除在后端 SQLite 清理助手数据并保留作品；删除信号可消费、可重试 |
| R2-14 | FTS5 派生表在跨版本 carry 被当普通源表 | 后端 | 在知识/迁移规格明确 derived 排除、重建与启动/carry 后检索可用 |
| R2-16 | `agent_context_sources` 只有 hash，无法还原注入文本 | 后端 | 增加 content_ref/受限 rendered_text（可加密）与保留边界；补回放/重建测试 |
| R2-17 | 旧计划卡“断点续跑”与不恢复半截 run 冲突 | 产品 → 前端 | 改为手动重新发起新 run/重新安排；不自动执行；中断/取消/失败/授权失效文案与半截内容保留 |
| R2-18 | 旧 `writing-assistant`「agent 页面操作」的 write_log/未保存守卫与新覆盖策略冲突 | 前端 | MODIFY 或移除旧 requirement；导航守卫可留，助手写入刷新走新 effect/undo/非阻塞覆盖 |
| R2-19 | 记忆确认卡生命周期/主管理入口/清空分组未定义 | 产品 → 后端 + 前端 | 与 R2-03 一并定稿；清空不隐式清 `book_decisions`；补编辑/审核/撤销/回放 |
| R2-20 | 官方降级后已复制副本门禁；同步入口/另存落点有歧义 | 产品 → 后端 | 明确实时官方门禁与书级已复制副本的区别、唯一同步入口、预览“来源不再提供”、另存落点 |
| R2-21 | 资源默认值/配置归属/触顶唯一行为未落到 requirement | 产品 → 后端 + 前端 | 2/10/1,000,000 写入；单书并发默认值与配置归属；队列满/并发满/预算耗尽各自唯一行为与文案 |
| R2-22 | 旧 gate/adopted 卡/plan/trace 未映射到新 approval/artifact | 后端 | 定义每类旧卡状态映射（旧 gate→历史 approval、adopted→artifact 状态/时间）、fixture 与回放测试 |
| R2-23 | 书级记忆/知识新增列及默认值的 DB carry 语义缺失 | 后端 | `kb_book_entries` 来源版本/基线/local_modified、`book_agent_memory.kind/cleared_at`、`writer_profiles.cleared_at` 等 schema/backfill/server_default；旧库搬运后 kind=note 等测试 |

### P2 后置（可在实现阶段关闭，但不能消失）

- 前端 e2e parity 补：历史只读拒绝输入、审批 superseded 卡、“继续/清空”竞态、held 逐条/批量、IME/可访问性、分页/长会话性能、记忆提案 refresh/multi-window。
- UI 原型：队列编辑/移除、暂停/继续/held、审批重新确认、记忆确认/敏感提案、“恢复草稿 vs 撤销更新”两个动作分离。
- 旧主规格 Purpose 清理、最终文档与 ADJUSTMENTS 登记。

## 门禁

1. 产品经理先产出 `docs/arc/06-agent-harness-v2-product-decisions-2.md`，覆盖全部 P0/P1 产品项，不重开已确认口径。
2. 后端完成其关闭定义；前端在后端数据模型确定后完成其关闭定义。
3. 架构师复核：跨 change 不冲突、旧 requirement 已改/退、五个 `openspec validate` 通过、每条关闭定义有测试/场景。
4. 未通过前不进入实现；通过后按 `c-agent-runtime-sqlite → c-agent-client-sync → c-agent-context-compaction → c-agent-policy-approval → c-agent-kb-memory` 实现。
