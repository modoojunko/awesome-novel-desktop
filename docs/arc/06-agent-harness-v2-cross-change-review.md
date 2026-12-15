# AI Agent Harness v2 — 跨 change 评审记录

> 日期：2026-12-16；分支：`c-agent-harness-v2`。
> 对应任务：`c-agent-client-sync` 5.4（与 `c-agent-runtime-sqlite`、`c-agent-context-compaction`、`c-agent-policy-approval`、`c-agent-kb-memory` 交叉评审：事件 / 队列 / 授权 / 交互 / 上下文 / 账号字段名无冲突，灰度 / 回退开关可用）。
> 方式：阅读五个 change 的 `proposal.md` / `design.md` / `specs/**/spec.md` 与已落主规格、关键实现和测试；不修改代码与 tasks 勾选。
> 结论：**契约层未发现字段名 / 枚举值冲突**；前端灰度开关存在且默认关闭，关闭时走旧路径（已由自动化用例验证）。**仍有下述残余，不能把 5.4 的“评审通过”当成所有实现任务已完成**；是否勾 5.4 见文末「可勾性」。

## 1. 事件

| 项 | 约定 | 一致性证据 |
|---|---|---|
| 会话事件 | `agent_events` 按 `(session_id, session_seq)` 唯一、连续；`session_seq` 只在本会话解释 | `assistant-storage`「消息、事件与状态的一致性」；`assistant-runtime`「历史会话切换…」；前端 `SessionEventEnvelope` / `SessionCursor`（`protocol.ts`） |
| scope 事件 | `agent_scope_events` 按 `(scope_type, scope_id, scope_seq)` 唯一；`scope_type ∈ user/book/thread` | `assistant-storage`「跨线程状态事件与版本通道」；`assistant-runtime`「所有控制命令幂等且串行」；前端 `ScopeEventEnvelope` / `ScopeCursor` |
| scope type 名 | `grants.changed`、`thread.current_session_changed`、`thread.queue_state_changed`、`thread.queue_changed`、`user.profile_paused_changed`、`user.profile_cleared`、`book.memory_changed`、`interaction.changed`、`fence.changed`、`account.state_changed` | 同名字符串同时出现在 `assistant-storage`、`assistant-runtime`、`assistant-policy`（grants）、`assistant-memory`（interaction）、`assistant-context` / 知识主规格（`book.memory_changed`）与前端 store reducer 测试 |
| 游标落后 | 返回 `snapshot_required`，不得静默跳段；live/replay 同一 reducer | `assistant-client-sync`「会话快照与事件游标」「跨线程 scope 事件与多窗口收敛」；`assistantSyncEquivalence.test.ts`（live / replay / duplicate / out-of-order / gap / lost / snapshot_required 全收敛）；`test_agent_sync_events.py` |
| 跨端共享字段 | `assistant_sync_contract.json` 同时被前端 `protocol.test.ts` 与后端 `test_agent_policy_cross_change_contract.py` 读取 | 后一个测试直接断言 `_approval_to_dict` 投影字段集与前端 fixture 一致，且 `GRANT_TIERS` 与后端 `scope.GRANT_TIERS` 等值 |

## 2. 队列

| 项 | 约定 | 一致性证据 |
|---|---|---|
| 线程容器 | `(user_id, novel_id, thread_key)`；线程级最多一个活跃 run（`running/waiting_approval/cancelling`）；队列深度按线程 | `assistant-runtime`「Run 是持久化执行单元」「队列持久状态与继续命令」；`assistant-storage`「线程与会话身份」；`assistant-context` 的 `/compact` 守卫、`assistant-policy` 授权快照均引用同一“线程”单位 |
| 四态 | `queued` / `paused` / `held_after_restart` / `held_after_logout`；原因 `thread_busy` / `concurrency_wait` / `user_stop` / `run_failed` / `budget_exhausted` / `app_restart` / `logout` / `account_switch` | `assistant-runtime` 队列 requirement；后端 `agent_queue_service.py` 状态机；前端 `protocol.ts` `QUEUE_STATES` / `QUEUE_REASONS` / `QUEUE_ITEM_STATUSES`（含内部 `consumed`/`removed`）与 `assistantSyncQueue.test.ts` |
| 队列持久字段 | `agent_inbox.status/status_reason/position/maintenance_generation`，`agent_threads.queue_state/queue_reason` | `assistant-storage`「线程与会话身份」；运行时 `queue_state`/`queue_reason`；scope 事件 `thread.queue_state_changed` / `thread.queue_changed` |
| 继续命令 | `continue_one` / `continue_all` 幂等、有活跃 run 拒绝；逐条只放队首 | `assistant-runtime`「队列持久状态与继续命令」「所有控制命令幂等且串行」；前端 `assistantSyncQueue.ts` 稳定 command id / envelope（`queue_edit` / `queue_remove` / `continue_one` / `continue_all`） |
| `prose_text` | 只允许存于待处理 `agent_inbox.payload_json` 提交快照；出队/移除/清空/删书/删号清除；不进提示词/消息/事件/摘要/日志/备份 | `assistant-runtime`「队列提交快照与 prose_text 保留边界」；`assistant-storage` 清理矩阵；前端 `protocol.ts` 只有 `has_prose_text`（快照才带），事件不带正文 |
| `/new` `/compact` 守卫 | 线程无活跃 run 且无任一待处理项（含 paused/held）才执行 | `assistant-runtime`「历史会话切换、/new、/compact 与归档清空」；`assistant-context`「上下文压缩生命周期」；`assistantSyncHistory.test.ts` 固定文案 |

## 3. 授权 / 审批

| 项 | 约定 | 一致性证据 |
|---|---|---|
| 书级档位 | `agent_book_grants(user_id, novel_id, tier)`，只有 `confirm_each` / `allow_book`；旧 `allow_all` 读取映射 `allow_book`，旧会话 grants 取最严格值迁移 | `assistant-policy`「两层授权与硬地板」「授权档位为书级并随运行快照」；`assistant-runtime`「旧数据一次性迁入」；`test_agent_policy_cross_change_contract.py` 断言 `GRANT_TIERS` 前后端一致 |
| 审批状态 | `pending/approved/denied/expired/cancelled/superseded` | `assistant-policy`「授权卡预览与执行前复核」；`assistant-runtime`「审批绑定、失效状态与执行前复核」；前端 `protocol.ts` `APPROVAL_STATUSES`；`test_agent_policy_cross_change_contract.py` |
| 绑定字段 | `args_hash`、`preview_hash`、`target_versions_json`（前端 `target_versions`）、`tool_policy_hash`、`binding_hash`、`supersedes_approval_id`、`superseded_by_approval_id`、run 启动快照、`expires_at` | `assistant-policy`、`assistant-runtime` 同字段；`test_agent_policy_cross_change_contract.py` 对投影字段集逐字段断言；`Aui2DockSyncV2.test.tsx` 对 superseded 旧卡只读 / 新版追加 / 无“撤销当前授权”断言 |
| 不做“撤销当前授权” | 无命令/无事件/无入口；只有拒绝 pending、停止 run、改低档位影响后续 run | `assistant-policy`「授权卡预览与执行前复核」末段；`assistant-runtime` 同段；前端负向断言（`Aui2DockSyncV2.test.tsx:2805`）；后端 `test_agent_approval_service.py:1109` 断言 `hasattr(svc, "revoke_approval")` 为假 |
| 硬地板 / `assistant-execute` | `hard_floor` 始终人工确认；执行类工具需 `assistant-execute`，读类 feature 门控不因 kind=read 免费 | `assistant-policy`「统一策略评估」「两层授权与硬地板」；`assistant-tools` MODIFIED requirements；`test_agent_policy_engine.py` / `full_matrix` / `cross_change_contract`（本轮 32 passed） |

## 4. 交互

| 项 | 约定 | 一致性证据 |
|---|---|---|
| 交互表 | `agent_interactions`，按 user/book 归属，`kind ∈ writing_rule_confirm / profile_proposal` | `assistant-runtime`「记忆确认与敏感提案交互持久化」；`assistant-memory`「记忆写入授权证据与确认交互」「书级记忆管理入口」；前端 `protocol.ts` `INTERACTION_KINDS` |
| 六态 | `pending/approved/denied/expired/superseded/withdrawn`；只允许 pending → 终态；终态不可逆；pending 不阻塞 run、不自动过期 | `assistant-runtime` 交互 requirement；`assistant-memory` 同状态机；前端 `INTERACTION_STATUSES`；`assistantSyncInteraction.test.ts` |
| 命令 / 证据 | `interaction_edit` / `interaction_approve` / `interaction_deny` / `interaction_withdraw`；`consent_kind` / `consent_message_id`；作者修改后确认保留原提案与终稿 | `assistant-runtime`「所有控制命令幂等且串行」；`assistant-memory`「记忆写入授权证据与确认交互」；`test_agent_interaction_service.py`、`test_agent_sync_commands.py` |
| 与审批区分 | 交互不是审批，不进 approval 状态机，`waiting_approval` 只属于 run 审批等待 | `assistant-runtime`「记忆确认与敏感提案交互持久化」场景「不阻塞当前 run」；`assistant-policy` 审批口径；前端 `assistantSyncApproval.test.ts` / `assistantSyncInteraction.test.ts` 分开测 |

## 5. 上下文

| 项 | 约定 | 一致性证据 |
|---|---|---|
| 压缩边界 | `covered_through_seq` 为摘要覆盖的消息区间；canonical 消息不删除；不用压缩后下标 | `assistant-context`「模型上下文从 canonical 事件派生」「上下文压缩生命周期」；`agent_compaction_service.py`；`test_agent_compaction_service.py` / `test_agent_auto_compaction.py` |
| 动态来源 | `agent_context_sources(source, revision, text_hash, content_ref_json, rendered_text_encrypted, rendered_text_bytes)`；content_ref 精确版本优先，瞬时注入用受限渲染快照；两者不可得显式标记 | `assistant-context`「上下文来源快照与回放重建」；`assistant-storage` 新表清单与删除矩阵；`assistant-runtime`「删除、归档与账号清理」清理该表；`test_agent_context_source_service.py` |
| 请求身份 | provider/model、context window、max output、thinking、工具清单 hash、system prompt / prompt pack / persona hash；可用 `agent_requests` 记录 | `assistant-context`「请求身份与版本可审计」「预算使用模型窗口与 provider 用量」；`assistant-storage` 表清单；运行时表清单与设计一致 |
| 预算 / 容量 | 每 run token 1,000,000、成本上限默认关闭；`budget_exhausted`；容量取同一估算来源 | `assistant-context`「预算使用模型窗口与 provider 用量」「上下文容量与动态上下文可回看」；`assistant-runtime`「资源上限默认值、计量与触顶行为」；`assistant-policy` 档位门控不改这些值 |

## 6. 账号

| 项 | 约定 | 一致性证据 |
|---|---|---|
| 账号状态 | `agent_account_states(deleted, deleted_at, cleanup_status, cleanup_attempts, last_error, signal_version)`；`cleanup_status ∈ pending/failed/done` | `assistant-storage`「删除、归档与账号清理」；`assistant-runtime`「账号登出、换号、删除与 deleted 信号」；前端 `ACCOUNT_CLEANUP_STATUSES`；`test_agent_account_service.py` / `test_agent_account_api.py` |
| 显式登出 / 换号 | `account.logout` / `account.switch`（幂等 command id）→ 用户级 fence → 取消活跃 run → 待处理项 `held_after_logout` → 保留历史/记忆/画像 | `assistant-runtime` 同段；`assistant-storage` 账号清理；`assistant-client-sync`「账号登出、切换与 deleted 清理客户端契约」；`frontend-auth-heal`「账号删除与普通认证失效的本地数据边界」；`test_agent_sync_commands.py` / `test_agent_sync_events.py` |
| 普通 401 | 只清本地登录凭据回登录页；不创建 `deleted`、不清助手数据/队列、不取消 run、不改队列 | `assistant-runtime` 同段；`frontend-auth-heal` 新增 requirement；`assistant-storage`「删除、归档与账号清理」场景「普通失效不删助手数据」 |
| 清理范围 | 书级 / 账号级清理矩阵（含 `agent_interactions`、`agent_context_sources`、`agent_scope_events`、`agent_backup_bindings` 等）；保留作品与书级知识副本；`agent_account_states` 仅保留最小 deleted/done 信号 | `assistant-storage`「删除、归档与账号清理」；`assistant-runtime` 账号清理；`novel-delete`「删书级联清理助手数据」；`backup-restore`「单书交付助手私有数据边界」；各表在同两个 requirement 中出现且语义一致 |

## 7. 灰度 / 回退开关（可用性核对）

| 项 | 证据 | 结论 |
|---|---|---|
| 前端开关 | `Aui2Dock.tsx:2452-2453`：`assistantSyncV2 ?? import.meta.env.VITE_ASSISTANT_SYNC_V2 === "1"`；默认 undefined 即关闭 | **可用**，默认关闭 |
| 关闭时回退 | `Aui2DockSyncV2.test.tsx`「默认不开开关：即使 hook 返回了摘要也不渲染，旧路径不受影响」；旧路由仍注册（`test_agent_sync_api.py::test_new_router_registered_old_route_kept_and_real_auth_required` 断言 `/assistant/chat`、`/assistant/session` 仍存在） | **可用**（旧路径原样保留） |
| 打开时新契约 | `Aui2DockSyncV2.test.tsx` 77 tests passed；`src/lib/assistantSync` 15 files / 183 tests passed（2026-12-16 本轮实际运行） | **可用** |
| 后端开关 | `grep -rn 'ASSISTANT_SYNC_V2' client/backend` 无命中；新 `/api/assistant/v2` 路由始终注册（`test_agent_sync_api.py` 覆盖） | 无后端灰度开关；灰度只在前端 UI 路径 |
| 数据回退 | runtime 设计 §Migration Plan 6：新版库只由 v10 备份恢复，不承诺旧客户端可读新助手数据；旧 JSONL 路径在 1.2/4.1 完成前仍在 | **无旧版数据回退承诺**；开关回退只回到仍在的旧前端路径 |
| 演练方式 | 本记录基于自动化测试 + 代码核对；未做真机手动切 flag 的灰度演练，也未在真机观察事件丢失率 / 重连成功 / 队列长度 | 手工灰度演练未做，属残余 |

## 8. 本轮实际跑过的验证

```text
cd client/frontend && npx vitest run src/lib/assistantSync
  → Test Files 15 passed (15) / Tests 183 passed (183)
cd client/frontend && npx vitest run src/__tests__/Aui2DockSyncV2.test.tsx
  → Test Files 1 passed (1) / Tests 77 passed (77)
cd client/backend && python -m pytest -q \
  tests/test_agent_sync_api.py tests/test_agent_sync_commands.py \
  tests/test_agent_sync_events.py tests/test_agent_sync_transient.py \
  tests/test_agent_policy_cross_change_contract.py \
  tests/test_agent_context_source_service.py \
  tests/test_kb_book_sync.py tests/test_kb_baseline_sync.py
  → 97 passed
npx --yes @fission-ai/openspec validate --specs   （见 archive-readiness 记录）
```

## 9. 残余 / 不可声称完成的部分

1. **client-sync 主规格 delta 已落（2026-12-16 第三轮补）**：`assistant-client-sync` 主 spec 已创建（13 条），`assistant-chat-ui` / `assistant-effects` / `assistant-visible-write` / `writing-assistant` 的 ADDED/MODIFIED/REMOVED 已全部应用，`openspec validate --specs` 90 passed / 0 failed；字段对拍以已落主规格为准（见 `06-agent-harness-v2-archive-readiness.md` §1–§2）。
2. **前端实现残余**：`c-agent-client-sync` 未勾的是 1.2/2.3/3.4/4.1/4.3/5.2/5.3/6.x（1.3、5.4 已由 lead 勾）；`adopt_artifact` 在新路径仍 deferred；`useAssistantFieldFill` 仍 `saveFields`；旧 mirror / 旧 stop / 旧 reconcile / 旧可见重放仍在默认关闭的旧分支。详见 `openspec/changes/c-agent-client-sync/retirement-checklist.md`。
3. **runtime 实现残余**：`c-agent-runtime-sqlite` 1.2 / 1.4 / 4.1 / 4.3 / 4.5（及 5.x 验收）仍未勾。旧 `/assistant/chat`、`/assistant/session` 仍注册，旧 `session_store` 仍写 JSONL、`memory.py` 仍读写 `DATA_ROOT/decisions/*.jsonl`、`main.py` 仍在启动时调用 `migrate_db_sessions` / `migrate_book_decisions`。已落的 runtime 主规格写「SQLite 是唯一业务存储」「`assistant-session-files` 退役」「决策 SQLite 契约」，在本轮实现下**尚未达到**；在 1.2/4.1 完成前不能宣称 runtime 主规格已与实现全等。
4. **旧路径与灰度开关的细节**：后端没有 flag；flag off 时新 v2 runtime/前端均不生效，仍走旧 JSONL 链路，因此“新主规格已落地”不等于线上默认行为已切换。

## 10. 可勾性

- **评审记录**：本文件完成（字段名/枚举冲突 = 未发现；开关可用性有代码 + 自动化证据）。
- **5.4 已勾**（lead 已据此评审记录勾选；手工灰度演练仍未做，自动化开关用例见 §7）。
- **5.5 规格/文档侧可勾**（第三轮已落 client-sync 主规格 delta、清旧术语/Purpose、登记 ADJUSTMENTS；详见 archive-readiness §1–§4/§7）；但整批 archive 总闸仍未通过（实现任务与 runtime JSONL 残余见 §9）。
