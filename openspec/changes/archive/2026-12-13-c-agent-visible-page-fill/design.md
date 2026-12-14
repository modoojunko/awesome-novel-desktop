## Context

见 `proposal.md - Why`（0.49.10 真机：助手已落库但页面不可见，作家误操作覆盖）。

现状约束（review 后修正）：

- dock 产物卡采纳 → `dockWriteBack.ts` 直接调设置/故事/世界/角色/卷纲端点，再 `refreshDomain` 让面板重挂；dirty 时宿主不重挂，只 toast。
- 面板自带 AI 采纳 → 多数只 `patch` 表单 state 不保存；伏笔/角色走即时 server 写入；文风 learn/commit 走 server。
- 直接写工具服务端执行；`step_end` 带完整 `args` + `writeLog`（含 before/after/entity），`run_end.effects` 只有 domain/description（无 target/step 身份）；`run_tool` 失败也发 `step_end.ok=false`。
- 章纲 `ogForm` 与 assistant 写入脱节；`useOutline.saveChapter` 用 `{...existing}` 合并旧 `chaptersMap` 后整表 PUT；`chatRefreshSeq` 只 reload 正文/状态，不更新 ogForm，随后保存会覆盖。
- 后端写入核存在两个会破坏本次可见写的 bug：`caps/chapter.py` 同族字段浅合并（summary+characters、required_changes+prohibitions 互相覆盖）；`caps/settings.py` 世界条目 `str(value)` 落 repr、`no_power=false` 落 `"False"`（读取侧为真）。`write_volume_fields` 无 effect_domain，卷 fallback 无刷新。
- 各面板保存闭包不同（Genre `data`、useStoryArc `arc`、Chapter `ogForm`、World `dataRef`），异步动画后直接调旧 `save` 会 PUT 旧值；`saving` 守卫会静默吞第二次保存。
- 简介已有 `streamSynopsis` 原型（逐字→PUT→回执撤销），本设计抽取为通用机制。

## Goals / Non-Goals

**Goals:**

- 一个共享填充工具 + 字段级应用 hook + 按 `projectId + target` 注册的可见写回总线。
- 三类入口统一；显式采纳覆盖目标字段，自动授权不抢聚焦/脏字段。
- 字段级自动保存：只合并本次字段，其它未保存编辑保持 dirty；每面板串行 latest-wins。
- 章纲 `saveChapterPatch` + 快照按键更新，消灭旧表单覆盖。
- 直接写只重放 `ok && writeLog.entity` 匹配的写步；失败/不可见不客户端重写。
- 生命周期取消/结算：切书/切页/停止/断网/unmount 不跨书写、不悬挂。
- P0 后端写入核修复，使可见写的前提成立。

**Non-Goals:**

- 不新增工具/表/迁移；授权梯度、写闸、提示词、计费不变。
- 不改跨端共享段；新增高亮为 C端 业务层类。
- 不为纯报告/体检加动效。
- 本批不给 `settings_og_fill` / `settings_hooks_*` / `lore_suggest` 新增采纳入口（当前没有；另立 change）。
- 不做服务端版本历史改造；撤销是客户端补偿写，基于 `writeLog.before`，非审计级 undo。

## Decisions

### D1. 共享填充工具 + 字段应用 hook

`lib/assistantFill.ts`：

- `streamText`（RAF/easeOutCubic/0.5–1.6s/可取消/reduced-motion 直落）
- `revealList` / `revealRows`（逐项，约 100ms/项）
- `animateNumber`（约 600ms）
- `flashField(selector)`（`.ai-fill-flash`，~900ms，复用 accent/accent-soft）
- `ensureVisible(selector)`：展开祖先 `<details>/[data-collapsed]`，`scrollIntoView({block:"center"})`；仍不可见返回 false（按不可见回退）。
- `announce(message)`：aria-live 终值播报一次。

`hooks/useAssistantFieldFill.ts`：

- 入参：字段 spec、`read()`（ref 读当前表单）、`write(patch)`（同步写 state+ref）、`saveField(field, value)`（字段级保存）、`record(text, revert)`。
- `applyPatchVisible(patch, meta)`：ensureVisible → 按 spec 逐字段动画（同字段 token 打断、跨字段排队）→ 写最终值 → 逐字段 `saveField`（或批量一次）→ 用**保存的 payload** 更新快照 → 挂回执 → 返回文案。
- 取消/卸载/切书：所有动画与保存通过 run-scoped token 结算；`settle("superseded"|"cancelled"|"unmounted"|"failed")` 必须调用，Promise 不悬挂。

### D2. 按 projectId + target 注册的可见写回总线

`NovelWorkspace` 持有 `visibleAppliersRef: Map<string, ApplyFn>`，键：

- `settings:<projectId>:<stype>:<field>`
- `chapter:<projectId>:<ref>:<field>`
- `volume:<projectId>:<ref>:<field>`

注册条件：当前书匹配、页面可见、数据已加载且无 loadError；cleanup 注销（只在 map.get(k)===fn 时删，防 StrictMode 双挂）。

- `SettingsView` 按当前面板注册该面板字段（intro → story:synopsis；genre → 五字段 + theme/sub_genre；arc → story:arc；world → 八键；style/hooks/chars 各自）。
- `ChapterWorkspace` 在章纲页签 + 当前章 + 非归档 + 表单已加载时注册 chapter 字段。
- `VolumeWorkspace` 在当前选中卷 + 编辑器加载完成时注册 volume 字段。
- 未注册/未加载 → 返回 null，走既有后台写 + 刷新。

### D3. 三条入口统一路由

- **dock 卡采纳**：按 payload 归一化出 `{target, patch}`（复用 `dockWriteBack` 的 core_promise/catalog/world topic→v2/合并上限/空值守卫，抽 `lib/visibleWriteNormalize.ts`）；命中→`apply`；未命中→原 `writeBack*` + `refreshDomain`。可见 save 失败时卡片不翻已采纳。
- **直接写工具**：`step_end` 必须 `ok===true` 且 `writeLog.entity` 匹配目标才排入 per-run 可见写队列；失败/不匹配/不可见不做客户端重写，只让 effects 刷新。服务端已写，重放是幂等再保存。
- **面板 AI 采纳**：各面板调自己的 `applyPatchVisible`；面板可见但字段被折叠/隐藏时先展开，仍不可见则按不可见回退。

### D4. 字段级保存与串行

| 面板 | saveField 实现 | 快照更新 |
|---|---|---|
| 简介 | `PUT /story {synopsis}` | `snapshotLoaded(保存的 synopsis)` + baseText |
| 题材 | GET 当前 genre → 合并本次字段 → PUT `/settings/genre` | 只把本次键合并进快照 |
| 主线 | GET `/story/arc` → 合并本次键 → PUT | 只合并本次键 |
| 世界 | GET `/settings/world` → 合并本次键 → PUT | 只合并本次键 |
| 章纲 | `saveChapterPatch(ref, partial)`（新 API）→ PUT 只含本次字段 | ogForm/ogSnapRef 只合并本次键 |
| 文风 | GET `/settings/style` → 合并本次键 → PUT（白名单） | 只合并本次键 |
| 伏笔/角色 | 既有字段级 PATCH 队列 | 既有 |
| 卷纲 | 新增 `saveVolumePatch(ref, fields)`：PUT partial，更新本地 detail，不关闭编辑器 | 既有 |

- 每个面板一个保存队列：串行、latest-wins；旧请求返回不覆盖新值。
- `saveField` 失败必须 throw（不得被 `saving` 守卫吞）；快照用保存 payload，不用 await 后的当前 state。
- 有版本号的写（角色）处理 409：提示重新载入/重试。

### D5. 非文本与可访问性

- 文本逐字；列表/标签逐项；滑块/数值滑动；下拉/开关落值+高亮。
- 控件加 `data-ai-field="<field>"`；高亮只改 background/box-shadow，不改布局。
- 填入期间 `readOnly`（不是 disabled）；IME 组合中等待/取消后再填；显式采纳可聚焦，自动授权写不抢焦点；完成 aria-live 只播最终值。
- reduced-motion 关闭动画，保留终值/高亮/回执。

### D6. 回执与撤销

- 归属单一：面板 AI → 页脚；卡/直接写工具 → 对话。
- 撤销源：直接写/卡用 `writeLog.before`；面板 AI 用采纳前表单值（与服务器一致）。
- 撤销前校验当前值 === 本次 after；不等则提示「内容已变——重新载入后再撤销」，不覆盖。
- 撤销=补偿保存 before；失败保留回执；不是审计级版本历史。

### D7. 生命周期、跨书与效果顺序

- 可见写绑定发起时的 run/页面/项目；切书/切页/切章/停止/断网/unmount → 取消并结算，不写入新页面。
- `step_end` 的 args 只用于 live 重放；历史回放不含完整 args，不重放。
- `run_end` 的 effects 按 run 捕获：onDone 先清 UI streaming 状态，再 await 本 run 可见写，再派发本 run effects；不做按域跳过。
- volume 工具加 `effect_domain="volumes"`；宿主补卷刷新。
- 断网/onError 同样结算本 run 可见写队列并清空 effects。

### D8. 后端写入核（P0）

- `caps/chapter.py`：`outline`/`memo` 按族深合并，preview/write_log 与实际落库一致。
- `caps/settings.py`：世界条目用 `normalize_world` + 结构化写入（合并/去重/上限）；`no_power` 布尔；非法形状零写入。
- `tools.py`：`write_volume_fields` 加 `effect_domain="volumes"`。
- 单测覆盖：同族双字段、世界条目往返、no_power 关闭、非法形状零写入、volume effect。

## Risks / Trade-offs

- [字段级保存仍可能覆盖并发服务端改动] → 读-改-写（GET 当前卡片后 merge）缩小窗口；有 rev 的资源用 rev；409 提示重载。无版本号的设置卡仍存在极小竞态，接受并记录。
- [直接写服务端已写，前端重放再写一次] → 幂等；失败只影响观感，服务端值保留；提示「重新载入」而不是覆盖式保存。
- [自动授权写不填聚焦/脏字段] → 用户体验上多一步「查看/应用」，但不会吞输入；显式采纳不受影响。
- [字段级保存实现比整表单复杂] → 抽 `saveField`/`saveChapterPatch`/`saveVolumePatch`，各面板只适配 read/write；比整表单更安全。
- [动效延迟保存] → 时长封顶 1.6s；可点击/Esc 立即完成；连续采纳缩短动画。
- [注册表跨页/跨书残留] → 键含 projectId + 加载门禁 + cleanup（identity 检查）；切书/切页取消。
- [P0 后端修复扩大范围] → 独立任务组先行合入；修完再加可见写，避免"显示坏数据"。
- [像素基线抖动] → 高亮只改颜色/阴影，不改尺寸；`design:check` 对比。

## Migration Plan

- P0 后端写入核修复（可独立合入）→ P1 设定四页 → P2 章纲 → P3 文风/伏笔/角色/卷纲。每阶段独立可回滚。
- 纯前端 + 小后端修复，无数据迁移；回滚=回退对应批次代码。
- 原型先行：更新 `genre-signup.html`（视觉参考；建书流程不在本 change）、`book.html`，核对 style/character/foreshadow 原型；在 `ADJUSTMENTS.md` 与 `design-language.html` §5 登记「AI 填充过程态」。
