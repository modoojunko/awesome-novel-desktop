## Context

本 change 依赖 `c-agent-runtime-sqlite` 的 SQLite 消息/事件/压缩表。现状压缩用 `boundary_index` 指向压缩后的 outbound 视图，却与 canonical transcript 下标比较；remap 用截断到 600 字的最新用户文本做锚；预算从 `json.dumps` 字符/4 估算、固定 128k 窗口、不含 system prompt 与 tools，provider usage 只记账不参与判定。`is_context_overflow` 没有调用点。

## Goals / Non-Goals

**Goals:**

- 模型上下文完全由 canonical 事件/消息 + compaction 记录确定性重建。
- 压缩可重复、可中断、可审计，不丢未被覆盖的消息、不拆 native tool 配对。
- 请求身份/工具面/模型窗口/用量可审计；溢出可恢复；动态上下文可重建。

**Non-Goals:**

- 不改模型供应商协议；不引入新 tokenizer 依赖（可用 provider usage 锚 + 固定启发式兜底）。
- 不改变工具结果的具体业务内容或工具注册表；不在此 change 做提示词包内容分发变更。
- 不迁移旧压缩边界；旧消息保留。

## Decisions

### 1. canonical 日志 + 投影

消息以 session 内 `seq` 保存，事件保存模型可见的请求头/工具调用/结果/卡片/上下文来源。模型历史由纯投影算法从 canonical 消息与 artifact 记录派生：始终 `[最新摘要块] + messages(seq > covered_through_seq)`；不再把压缩后的视图当作下一次压缩的输入。工具结果、卡片 payload 的投影按事件类型显式声明；native tool call/result 必须成对，provider 要求的 `reasoning_content` 随对应 assistant 行回传。

### 2. 压缩记录与安全切割

`agent_compactions` 保存 `covered_through_seq`、summary、working_state、model、时间；压缩还写 start/summary/end 事件。`covered_through_seq` 必须落在安全边界（user/assistant 消息边界，且不拆 tool call/result）。摘要生成可调用模型但不在 DB 长事务中；失败的尝试写 failed/error 状态，不写“已完成”。二次及以后压缩覆盖上一段并保留新摘要链。`agent_requests` 持久化每次请求身份与 `contextWindow`/工具清单/system 版本/usage；`agent_context_sources` 保存动态注入来源、revision、text_hash、`content_ref_json` 与受限可加密的 `rendered_text` 快照（不能只有 hash），供按实体版本重建或按渲染快照回放；`agent_attempts` 保存输出前缀检查点。

### 3. 模型窗口与用量

模型能力表/配置提供 `contextWindow`；未知模型用保守默认。每次请求记录 `request/header`（provider/model/thinking/max output/contextWindow/tool manifest 版本或哈希/system prompt & persona & prompt pack 的版本/哈希）。用量来自 provider 的 usage（含 cache tokens），只有相同规范请求 envelope 时才作为锚；否则按当前投影重估。上下文预算包含 system prompt/tools schema/动态上下文/历史；每 run 的 token/成本预算（默认 token 1,000,000，成本上限可选默认关闭，产品配置）计入该 run 发起的全部模型调用（含工具内部与压缩/摘要），在下一步调用前检查，耗尽由 runtime 以 `budget_exhausted` 非完全成功的终态收口并暂停队列。触发阈值按窗口比例，保留输出余量。

### 4. 溢出恢复

provider 返回上下文长度类错误时，服务端强制压缩（可优先裁工具结果），持久化新 compaction 后重试一次；重试仍失败才以错误终态收口。每步/每工具调用的 token 账与是否完成都要记录，工具内部 LLM 调用与摘要调用同样走计量路径。

### 5. 请求可重建与隐私

默认记录请求头与版本/哈希，不永久落明文 system prompt；需要排障时可显式开启加密调试快照，按请求/模型/工具版本索引。system prompt 的稳定前缀保持跨轮字节稳定，动态进度/记忆/画像/页面状态拼当前 user 消息尾部并带来源/版本记录；记录历史上下文时不把它们误当成当前状态。动态来源优先保存可精确重建的 `content_ref`（实体类型/id/版本/字段）并对 `text_hash` 校验；页面焦点/未保存标记/时间锚等瞬时注入另存受限长度、可加密的渲染快照兜底；两者都不可得时回放明确标记“无法重建”，不得拿当前值替代。渲染快照不包含队列 `prose_text`/本地未保存草稿，随会话清空/删书/删号清除，不进入完整备份 v10 或单书交付。

### 6. 容量与 UI 数据

`GET /session` 或快照返回估算 tokens、window、百分比、是否临近压缩；估算使用同一 token meter/最近 provider usage 锚，不再固定 128k。`/compact` 是幂等命令，返回前后规模对比；只在当前线程无活跃 run 且没有任何待处理队列项（含 paused/held）时执行，否则拒绝且不写压缩、不改上下文；命令/回执不入消息历史，失败不留残缺摘要。上下文容量、grants 与当前 attempt 的已交付前缀在客户端快照中一起返回。

## Risks / Trade-offs

- [字符启发式对中文/JSON schema 不准] → provider usage 锚点 + 显式 envelope 匹配；无法匹配时保守估算；显示值不作为计费/硬判断。
- [摘要/压缩调用也消耗用量] → 所有模型调用统一计量，压缩记录带 usage/模型；测试覆盖。
- [错误压缩丢失上下文] → 不删 canonical 消息，只提升 covered seq；压缩失败不推进；边界保持 tool 配对。
- [system prompt 不存全文导致旧请求无法逐字重建] → 记录版本/哈希并保留对应 prompt pack 版本；关键排障使用加密调试快照；spec 明确依赖。
- [动态上下文记录可能增加历史/成本] → 只记来源与渲染版本；投影时保留必要上下文；压缩优先裁旧工具结果。

## Migration Plan

1. 旧会话导入时保留全部消息，丢弃旧 `boundary_index`/summary 的边界用途；旧摘要只作只读迁移记录。
2. 新表/新字段随新版本库创建；后续版本走 `db-generation`。
3. 切换上下文构建器到新投影器，保留旧 builder 的 golden 测试作为对照；以真实会话样本验证双次压缩/长消息/溢出。
4. 发布顺序：runtime → context/compaction → client 容量显示；旧客户端不承诺读懂新压缩记录。

## Open Questions

无阻塞性问题。模型窗口的未知模型默认值是配置常量，可在上线后按实际供应商清单补齐。

### 7. 上下文来源保留与回放边界

`agent_context_sources` 行带 `content_ref_json`（实体引用/版本/字段）与受限 `rendered_text_encrypted`（长度/字节数）；回放先按记录的实体版本重建并核对 `text_hash`，不可取得精确版本或瞬时注入时用渲染快照，两者皆无显式标“无法重建”，不以今天状态静默替代。来源随请求/会话保留，会话清空/删书/账号删除时清除；完整备份 v10 与单书交付不导出内部请求日志/来源快照（属于运行审计，不是导出历史）；压缩不删除历史来源行。prose_text/本地未保存草稿绝不进入来源快照。
