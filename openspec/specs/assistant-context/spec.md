# assistant-context Specification

## Purpose
把“模型实际看到什么”变成可从事件日志确定性重建的上下文：请求/工具/模型身份可审计，压缩记录以稳定 seq 定位，预算基于模型窗口与真实用量，动态注入有来源、可回放、可压缩。

## Requirements

### Requirement: 模型上下文从 canonical 事件派生

模型请求的历史与工具面 SHALL 从 canonical 消息/事件与 artifact 记录按显式投影规则派生；消息以稳定 seq/ID 定位，压缩 SHALL 以 `covered_through_seq` 表示已摘要覆盖的消息区间，外发上下文 SHALL 由「最新摘要 + 未被覆盖的后续消息」组成。SHALL NOT 使用压缩后视图的下标、自由文本锚或首行 meta 作为压缩边界。投影规则 SHALL 区分 user/assistant 文本、tool call/result、过程事件、产物卡与系统注入；同一 run 内 native tool call/result SHALL 成对进入请求，provider 要求的 reasoning 字段 SHALL 随对应 attempt 回传。跨轮投影沿用既有 user/assistant 文本口径（不默认回传历史 tool_calls）；工具结果/实例细节由显式 read 工具重读，产物卡通过 read_artifact/显式摘要访问；若未来改变跨轮工具历史投影，须另立 change。

#### Scenario: 两次压缩仍连续

- **WHEN** 长会话第一次压缩后继续增长并再次触发压缩
- **THEN** 第二次摘要覆盖新的 seq 区间，外发窗口没有重复或丢失未被覆盖的消息；不需要文本 remap

#### Scenario: 工具配对不被切断

- **WHEN** 压缩边界恰在工具调用附近
- **THEN** 切割点推进到完整 tool call/result 组之后，native 请求不出现孤儿 tool 消息

#### Scenario: 产物卡跨轮可理解

- **WHEN** 作家在下一轮要求修改上一轮生成的产物卡
- **THEN** 模型能通过 read_artifact/按 id 读取或显式摘要得到该卡内容，不依赖上一轮 narration 恰好复述

#### Scenario: 跨轮不依赖历史 tool_calls

- **WHEN** 新的一轮开始时历史中有上一轮工具调用
- **THEN** 跨轮历史按既有 user/assistant 文本投影，不默认回传历史 tool_calls；需要时通过工具重新读取

### Requirement: 请求身份与版本可审计

每次模型请求 SHALL 记录并可从日志读取的请求身份：provider/model、context window、输出上限、思考配置、工具清单版本或哈希、system prompt 版本/哈希、助手人格与提示词包版本/哈希；动态上下文段 SHALL 带来源与版本。默认 SHALL NOT 永久保存完整 system prompt 明文；需要排障时 MAY 通过显式开关保存加密调试快照。系统提示稳定前缀 SHALL 跨轮保持稳定；动态上下文 SHALL 进入当前 user 消息尾部或带来源的上下文记录，SHALL NOT 改写系统前缀后失去可追溯性。

#### Scenario: 请求可解释

- **WHEN** 排查一轮为什么调用了某工具或消耗了多少 token
- **THEN** 能从请求头/事件看到当时的模型、窗口、工具清单版本、人格/提示词包版本与动态上下文来源

#### Scenario: 前缀缓存稳定

- **WHEN** 同线程连续两轮之间作者改了进度/画像，但 prompt pack 与工具面未变
- **THEN** system prompt 前缀不变，动态信息在尾部，供应商可复用前缀缓存

#### Scenario: 人格/提示词包版本已删

- **WHEN** 旧请求使用的提示词包版本已不可取得且没有调试快照
- **THEN** 系统如实说明无法逐字重建该旧 system prompt，不假装可复现

### Requirement: 上下文压缩生命周期

自动压力压缩与 context-overflow 压缩 SHALL 写 append-only 的 start/summary/end 事件；摘要生成过程可被取消/失败，失败 SHALL NOT 被记录成已完成压缩。压缩 SHALL 保留未覆盖消息、保留文档/工具配对，并支持工具结果优先裁剪后再测量；`/compact` SHALL 是幂等的显式命令：只在线程没有活跃 run 且没有任何待处理队列项（含 paused/held）时执行，否则拒绝且不写压缩、不改上下文；命令与回执 SHALL NOT 进入对话消息历史；成功返回压缩前后规模对比，无内容/失败时如实说明且不留下残缺摘要、不覆盖原上下文，重试不重复压缩。

#### Scenario: 压缩中途崩溃

- **WHEN** 服务在写入 summary 前中断
- **THEN** 日志出现未闭合 start，恢复时不把该压缩当作已成功；后续压缩可重新执行

#### Scenario: 工具结果先裁剪

- **WHEN** 上下文因大工具结果逼近窗口
- **THEN** 系统先裁剪/替换旧工具结果并重新计量；只有仍不足时才发起摘要，且裁剪与摘要都有记录

#### Scenario: /compact 命令

- **WHEN** 作家在活动会话输入 /compact
- **THEN** 系统按命令规则执行或拒绝；成功时返回前后估算规模，命令不进入对话消息

### Requirement: 预算使用模型窗口与 provider 用量

上下文预算 SHALL 使用当前模型上下文窗口（来自模型配置/内置默认可覆盖）并计入 system prompt、工具 schema、动态上下文与历史；上下文窗口未知时使用保守默认。模型调用 SHALL 记录 provider 返回的 usage（含缓存相关 token）；只有相同规范请求 envelope 的最近成功 usage 才能作为估算锚，否则重估。每 run 的 token/成本预算（默认 token 1,000,000、成本上限可选默认关闭，产品配置、作者无修改入口）SHALL 计入该 run 发起的全部模型调用（包括工具内部模型调用与压缩/摘要调用），并在下一步模型/工具调用前检查；耗尽由 runtime 以 `budget_exhausted` 非成功终态收口并暂停队列，不继续调用、不自动续跑同一 run。临近阈值与 context-overflow SHALL 触发压缩/裁剪并在溢出错误后重试一次；重试仍失败才进入错误终态。容量显示 SHALL 使用同一估算来源，SHALL NOT 写死单一窗口值。

#### Scenario: 小窗口模型

- **WHEN** 模型 context window 为 32k
- **THEN** 触发线按 32k 计算并留出输出余量，不等到 128k 才压缩

#### Scenario: 溢出后恢复

- **WHEN** provider 返回 context length 错误
- **THEN** 服务端执行一次强制压缩/裁剪后重试请求；成功则继续，失败才报错并保留已产对话

#### Scenario: 用量校准

- **WHEN** provider 对一次请求返回 prompt tokens/usage 且后续请求 envelope 相同
- **THEN** 估算使用该 usage 作为锚，CJK/JSON schema 的启发式误差不会持续累积

### Requirement: 上下文容量与动态上下文可回看

会话快照/容量接口 SHALL 返回外发窗口估算 tokens、模型窗口和占比（以及是否建议压缩）；上下文被压缩后 SHALL 更新估算。模型可见的动态注入（页面、进度、记忆、画像、时间锚、未保存标记）SHALL 带来源与版本落库，并用 `content_ref` 与受限渲染快照保存为可回放内容（见“上下文来源快照与回放重建”）；回放/压缩后 SHALL 不再把旧状态当作当前状态。

#### Scenario: 容量条降级

- **WHEN** 上下文超过压缩阈值
- **THEN** 容量接口显示接近/达到阈值的状态并提示可执行 /compact；压缩完成后指标随即下降

#### Scenario: 动态上下文来源在回放中可见

- **WHEN** 回看一轮历史对话
- **THEN** 能知道当时页面/记忆/画像/进度来源是什么版本；不会把今天的状态当作当时注入内容

### Requirement: 上下文来源快照与回放重建

`agent_context_sources` 每次请求的每条动态注入 SHALL 记录 `source`、`revision`、`text_hash`、`content_ref_json`（可重建引用的实体类型/实体 id/版本/字段）与可空的受限 `rendered_text_encrypted` 快照（加密存储可选，记录长度/字节数）；不能只有 hash。优先 `content_ref`：回放/重建时按记录的实体 id 与版本精确读取当时内容，实体版本仍可取得时以它重建文本并与 `text_hash` 核对；无法取得精确版本或注入本身是瞬时的（页面焦点、进度、未保存标记、时间锚、当前页面状态等）SHALL 使用受限长度的渲染快照兜底。渲染快照 SHALL 有长度上限、按会话/作用域隔离、仅所属账号可读，NOT 被当作当前状态或新的上下文注入；SHALL NOT 包含队列 `prose_text` 或本地未保存字段值（遵循队列快照隐私边界）。两者都不可得时 SHALL 明确标记该来源“无法重建（source/revision）”，不得用今天的当前值静默替代当时注入。来源记录随请求/会话保留至会话清空、删书或账号删除时清除；完整备份 v10 与单书交付 SHALL NOT 导出内部请求日志/上下文来源快照（它们属于运行审计，不属于导出历史）；恢复不重建。压缩只更新 covered 边界，不删除证明旧摘要/旧注入内容的历史来源行；回放不把旧来源当作当前上下文重新注入。

#### Scenario: 可按实体版本重建

- **WHEN** 回看一次注入了书级记忆/画像/进度的请求，对应实体版本仍存在
- **THEN** 系统按 `content_ref` 的实体/版本取回当时文本并与记录 hash 核对，显示当时来源与内容；不使用当前值

#### Scenario: 瞬时注入按渲染快照回放

- **WHEN** 回看一次注入当前页面焦点/未保存标记/时间锚的请求，其页面状态已不可复得
- **THEN** 系统使用受限的加密渲染快照回放当时注入文本；不把今天页面状态当作当时值；快照长度/归属有边界

#### Scenario: 两者不可得时如实标记

- **WHEN** 某条来源既无仍可取得的精确版本，也无渲染快照
- **THEN** 回放显示“无法重建（source/revision）”而不是用当前状态补齐，也不崩溃

#### Scenario: 清空与备份边界

- **WHEN** 清空归档会话、删书、删账号，或导出完整备份 v10 / 单书交付
- **THEN** 对应上下文来源行随会话/书/账号删除；导出包不含 `agent_context_sources`/请求日志或渲染快照；本地未保存草稿与队列 `prose_text` 不进入来源快照
