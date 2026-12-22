## Context

本 change 依赖 `c-agent-runtime-sqlite` 的 SQLite 会话/运行/approval 表和 `c-agent-client-sync` 的服务端状态投影；`assistant-policy` 不重复实现审批存储，而是定义谁在什么条件下允许执行、何时必须提问以及执行前如何复核。

现状中的冲突：`_gate_fn` 对 `kind == "read"` 提前 return，导致 `read_prose_checks`（human-taste）与 `kb_search_craft`（kb-official）的 feature_key 不生效；空 thread 的 `_allowed_tools()` 返回 None；`HARD_FLOOR_TOOLS` 里的名字未注册为工具；`allow_all` 存在但前端只展示两层；授权档位在 session meta 中，`/auth` 重写全部会话文件。旧 `writing-assistant` requirement 仍写三档授权，需退役。

## Goals / Non-Goals

**Goals:**

- 一个策略入口同时处理 feature、域、授权、硬地板、审批与执行前复核；所有工具/命令都经过它。
- 授权档位是书级且可审计；运行中变更不影响当前 run；agent 不具备自授权路径。
- 读工具也走 feature 检查；空 thread/未知工具/缺权限 fail-closed。

**Non-Goals:**

- 不改会员档位目录/支付；不新增强制步骤上限；不在此 change 修改上下文/压缩或前端同步协议。
- 不实现暂未存在的 destructive tool；只确保现有可达工具与命令有准确分类，未来新增必须进入矩阵。

## Decisions

### 1. PolicyEngine 与 ToolSpec

每个策略对象声明 `effect`（read/generate/write/internal/navigate）、`feature`（可空）、`domain`（shared 或页签域）、`risk`、`approval`（never/confirm/hard_floor）；`PolicyEngine.evaluate(run_ctx, tool, args)` 返回 allow/deny/upgrade/approval_required/out_of_scope。`kind` 不再作为跳过策略的捷径；读取工具若声明 feature 必须经过对应档位检查（`read_prose_checks→human-taste`、`kb_search_craft`/`kb_read→kb-official`）。启动校验枚举注册表与策略表，缺声明/引用不存在/空 thread 解析不合法均 fail-loud；运行时对未知/域外/缺权限 fail-closed。旧 `assistant-tools`/`writing-assistant` 中“读类工具免付费/免档位”表述必须用 MODIFIED requirement 改写（正文检测、题材目录、执行类能力键、档位门控），不得与新矩阵并存。

### 2. 两层授权与硬地板

- `confirm_each`：每写必确认；`allow_book`：本书内自动执行，仅 MAX 成员；存量 `allow_all` 映射到 `allow_book` 语义。
- 硬地板属性附着在策略对象/命令上：删除全书、批量删除章节、覆盖已确认设定、变更授权档位等。任何匹配对象始终 `human_only`，无自动路径；当前未作为 agent 工具暴露的 destructive 操作保持不可达，若未来暴露必须先在矩阵登记并保持 hard_floor。授权档位只能由作者在设置/命令切换，agent 注册表不包含该能力。
- 授权档位存 `agent_book_grants`（书级），新会话继承书级值；`/auth` 是作者命令，写一个事务并产生事件，不重写会话数据。run 启动时捕获 tier/feature/model 快照，运行中改档位只影响后续 run。旧 session grants 迁移为书级时取**最严格值**：任一相关会话为 `confirm_each` 就落 `confirm_each`，仅所有相关会话均为允许时才落 `allow_book`；冲突、来源会话与映射值写入迁移报告/审计，不得因单个旧会话 `allow_all` 扩大全书授权。

### 3. 审批语义与复核

写工具生成授权卡前先按真实写链做参数/形状/预览构造；注定不合法的请求不弹卡，回喂可操作的拒绝语。停车等待不改变并发语义：run 进入 waiting_approval，作者批准/拒绝/超时/不可用都有服务端结果。每张卡绑定一个 run 内一个工具调用的一步：工具名、`args_hash`、预览/`preview_hash`、`target_versions_json`、`tool_policy_hash`、`binding_hash`、run 启动的档位/feature/模型快照、`expires_at`；批准命令幂等。批准后执行前复核参数 hash、目标实体版本与工具策略元数据；档位/feature/model 以 run 启动快照为准。参数 hash、目标实体版本或工具策略元数据（定义/风险/硬地板属性）任一变化 → 旧卡 `superseded`（保留旧预览只读、不可再批准/执行），追加新 pending 卡与新预览并记录旧→新关联；旧卡不原位改写，即使新卡拒绝/过期也不恢复。到期/重启的未决卡 `expired`、run 停止 `cancelled`，均与 superseded 区分。本版本不提供独立“撤销当前授权”命令/入口/事件：只能拒绝 pending 卡、停止 run（暂停队列）或调低档位（只影响后续 run）；已批准步骤只由停止 run 终止。拒绝给模型的文本不泄露内部策略/实体细节，完整理由只在授权卡审计中。

### 4. 与 runtime/前端的分工

`assistant-runtime` 负责 approval 行/过期/事件/与 run 状态；`assistant-policy` 负责评估、预览校验、执行复核与审计语义；`assistant-client-sync` 只负责把服务端状态投影到卡面。因此不存在前端本地把失败当 denied 或通过当前页签停止的错误态来源。

### 5. 现有的兼容与迁移

旧 session grants 中的 `allow_all` 读取时映射为 `allow_book`；`/auth` 两档命令保留，但书级存储替换会话级 meta；迁移冲突按最严格值并记录报告。旧的 `HARD_FLOOR_TOOLS` 名单若没有对应真实 handler 则移除该条目；策略矩阵只列真实工具/命令，避免“看起来有护栏但永远不可达”。旧工具 feature_key 若有未接入的读工具，必须补评估或移除声明（由矩阵测试决定）。

## Risks / Trade-offs

- [策略矩阵改造面大、可能误伤现有能力] → 启动校验 + 全矩阵单测；对每个工具分类并保持现有可用性；特性开关可按工具回退。
- [硬地板名单与真实工具不一致] → 以实际可达命令清单为源，删无 handler 条目；未来 destructive 工具必须标注 hard_floor；测试断言。
- [运行中切换策略] → 捕获快照并用测试固定；用户想立即生效只能先停止后重发（新 run）；不提供显式撤销当前授权事件。
- [跨账号/跨书] → 所有查询带 user/book scope；授权档位书级，不跨书共享。
- [旧数据 grants] → 迁移到书级表；`allow_all` 兼容映射并加测试。

## Migration Plan

1. 新策略模块接管 `/auth`/permission-tier/工具 gate；旧 write_gate 作为低层执行器保留或被策略调用。
2. 将 session grants 迁移为书级 grants（幂等、冲突取最严格值、保留历史值映射与报告）；删除按会话重写逻辑。
3. 更新工具元数据与启动校验；补矩阵测试；退役旧 requirement 中的三档/会话级描述。
4. 发布/回滚：新策略与旧客户端协议保持事件兼容；旧客户端只读旧权限档，需按发布顺序说明。

## Open Questions

无阻塞性问题。具体 destructive 命令是否新增为可被 agent 调用的能力不在本 change；若产品未来要求，必须另立 change 并保持 hard_floor。

### 6. 读类旧规则修订

`assistant-tools` 与 `writing-assistant` 的旧 requirement 以 MODIFIED 改写：`read_prose_checks` 去掉“免付费档位”并声明 `human-taste`；`read_genre_catalog` 不声明付费 feature（仍走统一矩阵，不得另设旁路）；`assistant-tools` 的执行类能力键条款明确不替代 feature 矩阵；`writing-assistant` 档位门控改为读工具也按 feature 判定。矩阵/升级卡测试必须覆盖 `read_prose_checks→human-taste` 与 `kb_search_craft/kb_read→kb-official`。
