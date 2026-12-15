## 1. 上下文模型与契约

- [x] 1.1 定义 canonical 消息投影器：输入消息/事件/artifact/compaction，输出 outbound 消息；声明每类事件是否进入/以摘要进入下一轮；native tool call/result 配对与 reasoning 回传规则（验证：投影快照测试 + native fixture）
- [x] 1.2 用 `agent_requests` 记录请求头（模型/窗口/tool manifest 版本哈希/persona/prompt pack 版本哈希/thinking/max output）与用量；system prefix 稳定（验证：同线程跨轮 prefix hash 不变；不同模型切换记录变化）
- [x] 1.3 用 `agent_context_sources` 记录动态上下文来源（页面/进度/记忆/画像/未保存标记/时间锚）、revision、text_hash、`content_ref_json` 与受限可加密 `rendered_text` 快照；按当前 user 消息注入且不篡改系统前缀；回放优先按实体版本重建、瞬时注入用渲染快照、两者皆无显式标“无法重建”；不在快照存 `prose_text`/本地未保存草稿（验证：重放时来源仍在；当前状态不复活旧状态；按版本重建/渲染兜底/不可得标记/长度上限/只属主可读）
- [x] 1.5 上下文来源保留与删除边界：随会话保留至清空归档会话/删书/删账号清除；完整备份 v10 与单书交付不导出；压缩不删历史来源行（验证：清理后无残留、备份包无来源、清空会话后回放不出现旧来源）
- [x] 1.4 上下文容量查询：返回估算 tokens/window/pct/压缩建议；不再固定 128k（验证：多模型窗口/未知模型默认测试）

## 2. 压缩与溢出

- [x] 2.1 实现 `agent_compactions` 记录与 start/summary/end 事件；`covered_through_seq` 安全切割、二次以上压缩、失败/中断不伪完成（验证：两次压缩/长消息/中断/失败测试）
- [x] 2.2 摘要调用走统一模型调用与用量计量；每 run token/成本预算计入工具内部/压缩/摘要等全部模型调用，并在下一步调用前检查；耗尽由 runtime 以 budget_exhausted 收口并暂停队列；失败重试/降级策略与工具结果 pruner 接线；切割保持 tool 配对（验证：摘要失败降级/配对/usage/预算计入测试）
- [x] 2.3 自动压力触发与 context-overflow 错误识别：强制压缩/裁剪后重试一次；仍失败走错误终态；`/compact` 幂等命令与回执，只在当前线程无活跃 run 且无任何待处理队列项（含 paused/held）时执行，否则拒绝且不压不改上下文；命令/回执不入消息历史；失败/无内容不留残缺摘要（验证：溢出 mock 重试 + 手动 compact 守卫/幂等/无内容/失败测试）
- [x] 2.4 迁移兼容：旧会话丢弃旧边界、保留消息、可重建压缩；旧摘要不作新边界；`agent_context_sources` 新列随新版本库创建并参与旧库搬运默认值（验证：含超 2KB meta/旧边界的导入测试 + schema 默认值）

## 3. 移除旧逻辑与接线

- [ ] 3.1 移除 `boundary_index` 作为跨轮压缩输入/remap 的实现与测试依赖，保留旧数据读取只用于迁移（验证：grep 无生产路径；测试全绿）
- [ ] 3.2 将 AgentLoop/router 切到新 ContextAssembler/TokenMeter；保留工具 harness 行为（验证：现有 loop/native/text 测试 + 新增上下文测试）
- [ ] 3.3 更新 `writing-assistant` 规格与相关测试，移除「会话存储与 compact」旧 requirement 及其场景；容量条接入新数据（验证：`openspec validate` + 前端/后端容量测试）

## 4. 测试与回归

- [x] 4.1 上下文 golden：固定模型/工具/prompt 版本的多轮请求逐字/逐字段比对；system/tools 纳入预算（验证：golden fixture）
- [x] 4.2 边界矩阵：两次压缩、长用户消息、tool 配对、图片/推理字段（按 provider）、窗口切换、provider usage 缺失（验证：自动化矩阵）
- [x] 4.3 与 runtime/client-sync 交叉：压缩事件、快照 cursor、中断/重试、容量显示一致（验证：集成测试 + 评审记录）
- [x] 4.4 `openspec validate`、相关 pytest/vitest（记录实际输出）（验证：命令与结果）
