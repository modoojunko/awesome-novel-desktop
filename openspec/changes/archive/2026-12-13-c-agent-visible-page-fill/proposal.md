## Why

0.49.10 真机暴露：助手把简介写进了书里，但页面上的简介框没有任何"正在写入"的过程——dirty 守卫挡住重载后，作家看到的是空框，随后按提示保存，把刚采纳的内容覆盖成空。同类风险存在于所有"助手填页面"的入口：dock 产物卡采纳、对话里直接写字段（write_settings_field / write_chapter_fields）、面板自带 AI 采纳，当前都是后台落库 + 刷新（或被 dirty 守卫拦下），不是页面上看得见的写入。

作家要的是：AI 往哪写、写了什么，当场在控件里看见；填完自动保存。否则"没生效"的错觉会诱发覆盖、重试等破坏性操作。

## What Changes

- 新增统一的"可见填入"层：文本逐字流式、列表/标签逐项落入、滑块从旧值滑到新值、变更控件短暂高亮；尊重 prefers-reduced-motion；折叠区先展开、视口外先滚入，仍不可见则按不可见回退。
- 填入完成后**字段级自动保存**：只把本次写入的字段合并进服务端现有卡片/章纲（读-改-写或 partial），同页其它未保存编辑保持 dirty；每面板串行 latest-wins，失败不吞。
- 覆盖"助手填页面"的现有页面：设定（简介/题材/主线/世界/文风/角色/伏笔）、章纲、卷纲；分阶段交付（P1 设定四页 → P2 章纲 → P3 其余），spec 一次覆盖。
- 三类入口统一：dock 产物卡采纳、对话直接写字段、面板自带 AI 采纳；直接写工具只重放 `step_end.ok === true` 且 `writeLog.entity` 匹配的写步，目标不可见时不做客户端重写。
- 目标绑定 projectId + 页面加载完成门禁；运行中切书/切页/停止/断网/unmount 一律取消并结算，不跨书、不悬挂。
- 后端写入核修复（P0，前置）：`write_chapter_fields` 同族字段（outline/memo）深合并；`write_settings_field` 世界条目按结构写入、`no_power` 按布尔写入；`write_volume_fields` 补 `effect_domain="volumes"` 与宿主刷新。
- 回执与撤销：面板自带 AI → 页脚回执；dock 卡/直接写工具 → 对话回执。撤销以服务端 `writeLog.before` 为准做补偿写，校验当前值仍等于 after 才执行；失败保留回执与出口。
- 不新增工具/数据表/迁移；复用现有保存端点。新增一个 C端 业务层高亮类与共享填充工具/hook/注册表。

## Capabilities

### New Capabilities

- `assistant-visible-write`: 助手写当前可见页面字段时的统一可见填入、字段级自动保存、串行保存、回执撤销、目标不可见/未加载回退、章纲表单同步防覆盖、生命周期取消与 a11y。

### Modified Capabilities

- `assistant-panel-consolidate`: dock 产物卡采纳后的行为由"写回 + 刷新面板"改为"目标字段可见则先可见填入并字段级保存，不可见才走写回 + 刷新"；失败态与回执归属改写。
- `assistant-effects`: run_end effects 的消费顺序与语义调整——命中可见写入的写步先等可见填入保存完成再按域刷新；不做按域跳过（effects 无 target/step 身份）；volume 写补 effect 与宿主刷新。
- `writing-assistant`: 生成类工具采纳与直接写类工具写入增加"目标可见先填入、填完字段级保存"；直接写仍走授权梯度；自动授权写不得抢占聚焦/脏字段。
- `assistant-tools`: 字段写入核的形状与合并修正——章纲同族字段深合并、世界条目结构化写入、`no_power` 布尔、错误参数不得以字符串形态落库。
- `intro-genre-settings`: 简介与题材的 AI 采纳由"只填入输入框、等用户保存"改为"可见填入 + 字段级自动保存"，回执撤销同步落库。
- `storyline-settings`: 主线 AI 采纳（起草/校准/基调）改为可见填入 + 字段级自动保存（GET+merge+PUT，不洗其它字段）。
- `world-settings`: 世界观 AI 采纳改为可见填入（文本流/逐行）+ 字段级自动保存，保留合并与上限语义；依赖 `assistant-tools` 的世界形状修复。
- `outline-ai-draft`: 章纲缺项补全与助手直写字段改为可见填入 + `saveChapterPatch`（只提交本次字段）；补加载/归档/非当前章回退与旧表单防覆盖。
- `design-system`: 新增"AI 填充过程态"的瞬态视觉（逐字/逐项/滑动/高亮），沿用既有 info 语气与 token；登记状态语言与动效时长；reduced-motion 关闭动效。
- `style-banned-words`: 文风面板 AI 采纳（知识库/润色/例句）改为可见填入 + 字段级自动保存；banned/tics 形状不变。
- `foreshadow-settings`: 伏笔 AI 采纳的条目逐条出现与字段高亮；沿用既有自动保存队列，不新增写路径。
- `character-settings`: 角色草案卡在角色面板可见时面板内建卡、选中、persona 逐字填入（走既有 setField 队列）；409 冲突可重载重试。
- `volume-plan-ai`: 卷纲草案卡/`write_volume_fields` 在当前卷可见时可见填入 + 局部保存；卷编辑器不被关闭；别的卷回退后台写并刷新。

## Impact

**Design Impact**

- 受影响端：C端（本仓）；S端零改动。
- 受影响屏/弹层：设定视图（简介/题材/主线/世界/文风/角色/伏笔）、工作台章纲页签、卷纲编辑器、右侧助手 dock（产物卡/授权卡/直接写回执）。
- 对象状态：新增"AI 填充中"瞬态（进度可见、控件高亮、完成 aria-live），沿用既有 info 语气与 accent/accent-soft；完成/失败/撤销沿用现有已采纳、回执、err 状态，不新增语气词。
- 共享段：零改动（不新增 token、不改 base.css 基础类；高亮动画为 C端 业务层 `.ai-fill-flash`，复用既有颜色与动效时长档；reduced-motion 关闭）。
- 原型先行：需要。更新 `prototypes/genre-signup.html`（简介/题材视觉参考；建书流程本身不在本 change 范围）、`book.html`（章纲/卷纲），核对 `style-settings.html`、`character-settings.html`、`foreshadow-settings.html`；在 `ADJUSTMENTS.md` 与 `design-language.html` §5.2 登记"AI 填充过程态"。
- 文案：回执/按钮/失败提示按 design-language §13——动词、人话、不出现内部术语；失败提示带可点击出口（重新载入/重试/查看）。

**Code / systems**

- 前端新增：`lib/assistantFill.ts`、`hooks/useAssistantFieldFill.ts`、按目标键（含 projectId）的可见写回注册表、`lib/visibleWriteNormalize.ts`（与 dockWriteBack 共用的 core_promise/catalog/world 归一）。
- 前端修改：`Aui2Dock.tsx`（卡采纳路由、step_end ok 门禁与重放、per-run pending writes/effects、onError/stop settle）、`SettingsView.tsx` 及 genre/arc/world/style/hooks/character 表单、`ChapterWorkspace.tsx`/`OgPane.tsx`/`chapterForm.ts`、`VolumeWorkspace.tsx`、`book.css`、`useOutline`（`saveChapterPatch`）。
- 后端修改（P0）：`assistant/caps/chapter.py` 深合并；`assistant/caps/settings.py` 世界形状/布尔；`assistant/tools.py` volume effect_domain；对应单测。
- 测试：新增填充工具/各面板字段级保存/注册表生命周期/step_end ok 门禁/章纲旧表单覆盖回归/跨书与切页取消/409/undo/效果顺序；前端全量 vitest + tsc；真机走查清单。
