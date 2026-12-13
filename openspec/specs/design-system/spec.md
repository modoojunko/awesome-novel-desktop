# design-system Specification

## Purpose

Single source of truth for product-wide visual vocabulary across both frontends (C-end React SPA in `client/frontend`, S-end Vue console in `server/frontend`), so every UI-touching change reuses the same tokens, status language, component roles and destructive-action rules instead of inventing local variants. Authoritative detail lives in `docs/ux/design-language.html` (state language, terminology) and `docs/ux/cross-end.html` (three-layer contract, drift rulings, migration map); this spec holds the enforceable requirements.

## Requirements

### Requirement: One shared token palette and theme
- Both frontends SHALL use one light theme built on identical oklch tokens (`--bg`, `--surface`, `--fg`, `--muted`, `--border`, `--accent`, `--accent-strong`, `--accent-soft`, `--ok`/`--ok-soft`, `--warn`/`--warn-soft`, `--err`/`--err-soft`, `--fg-soft`) declared in each end's `src/design/base.css`; token drift between ends is a defect.
- The default accent SHALL remain teal (`--accent: oklch(48% 0.11 170)`, `--accent-strong: oklch(41% 0.10 170)`); user-selectable accent themes (catalog defined in the `theme-preferences` capability) SHALL be expressed only through a shared `:root[data-theme="<key>"]` override layer that redefines `--accent`/`--accent-strong` (soft variants keep deriving via `color-mix`), located inside the `@cross` shared segment in both frontends.
- Text on accent or dark surfaces SHALL use an explicit foreground token, never a borrowed surface or background token.
- Derived soft variants SHALL be produced with `color-mix(in oklch, …, transparent)`; raw hex/rgb literals are forbidden in either end's source.
- Status colors follow N6: red (`--err`) means irreversible-or-immediate actions only; cautionary-but-safe content uses `--warn` or accent.
- Introducing or retiring an accent hue — default or theme — SHALL be registered in the ux standard doc (`docs/ux/cross-end.html`) 色相登记簿 in the same batch as the token change; the registry tracks the theme catalog as a set, not a single brand hue.

#### Scenario: Same warning surface in either console
- Given a screen needs a persistent cautionary notice
- When it is styled
- Then it uses the warn soft background through the notice family and not red

#### Scenario: Accent renders as ink on both ends
- Given any screen on either frontend renders an accent element (primary button, logo mark, accent pill, breathing dot) under `data-theme="ink"`
- When its computed accent color is read
- Then it resolves to the ink hue oklch(37% 0.01 250) on both ends, and no theme override exists outside the shared `@cross` segment

#### Scenario: Default teal is untouched
- Given both frontends render without a `data-theme` attribute
- When accent color is computed
- Then it resolves to oklch(48% 0.11 170), identical to the pre-theme-system baseline

### Requirement: Shared status language and tone words

- Progress-bearing objects SHALL express state through the three-state dot classes (`dot-empty`, `dot-warn`, `dot-ok`) plus a title attribute wherever progress semantics exist.
- Evidence-bearing chapter rows in the reading preview (目录行) SHALL NOT use the three-state dot; they SHALL express 成稿状态 through the `.pill` status family with the labels 拟定 / 草稿 / 原文（导入的历史章） / 已归档, plus a word-count number in the mono/tabular style. 章纲 gap detail stays in the writing view.
- Badges SHALL use the `.pill` family (roles tag/status/count x tones); callout bars SHALL use the `.notice` family with explicit modifiers; toast severity may add `warn`.
- **待确认（AI 产出等作者裁决）为新增对象状态行**：页签行待确认计数 SHALL 以 count role × accent tone 软底泡泡表达（清零自消，非恒显警示），台账节奏类计数（如「该收 N」）SHALL 用 count role × warn tone；实底填充与新胶囊形态 SHALL NOT 引入（含微信式实底红——红色按 N6 保留给不可逆/即时生效，阻断缺项沿用既有 err 表达）。
- The cross-end tone vocabulary is fixed at info / ok / warn / err. Retired synonyms (success/danger as notice or badge tones, the `.b` badge names, `.strip`) MUST NOT reappear. The save-state ladder remains autosaving, unsaved, failed-with-retry, saved.
- Streaming/AI activity SHALL be expressed by a breathing accent dot; prose layout MUST NOT animate during streaming.

#### Scenario: Same object viewed twice
- Given a chapter with a fixed 成稿状态 (无正文 / 有正文未归档 / 导入未归档 / 已归档)
- When the preview view lists that chapter
- Then the 目录行 shows the matching `.pill` status label (拟定 / 草稿 / 原文 / 已归档) derived from the same chapter data, with the word count in mono/tabular style — never a three-state dot

#### Scenario: 导入章使用同一状态家族
- Given a chapter imported from the author's own manuscript (`origin=import`, not archived)
- When the preview or chapter tree lists that chapter
- Then it uses the existing `.pill` status family with the label 「原文」, not a new capsule shape, solid fill, or red treatment

#### Scenario: S端 console uses unified badge and notice vocabulary
- Given any S端 console, auth or landing screen needs a badge or a callout bar
- When the page renders
- Then badges use `.pill` role × tone classes and callout bars use `.notice` with an explicit tone, and no `.b` or `.strip` class remains in S端 source or rendered DOM

#### Scenario: 页签待确认泡泡用既有词汇组合
- Given the chapter workbench needs a pending-confirmation count on a tab
- When the bubble is rendered
- Then it composes existing `.pill` count role with an existing tone (accent for 待确认 / warn for 台账节奏), shows a number with a title attribute, and disappears at zero — no solid fill, no red, no fourth capsule form

### Requirement: Prototype-first flow with per-end gates
- Any user-visible C-end change SHALL update `docs/design-c/prototypes/<screen>.html` and record deviations in `docs/design-c/prototypes/ADJUSTMENTS.md` before implementation, and SHALL pass `npm run design:check` under 0.2% pixel difference per baseline scenario.
- S-end changes have no prototype baseline; they SHALL provide before/after screenshot pairs inside the change folder as consistency evidence.
- Vocabulary edits SHALL land in both ends' `scripts/design-vocab.mjs` in the same batch, derived from the standard doc (`docs/ux/design-language.html`), so the doc and the whitelists never diverge.

#### Scenario: Deviating spacing needs registration
- Given an implementation keeps a denser rhythm than the default spacing scale
- When reviewed
- Then ADJUSTMENTS.md documents the deviation and its reason, or the change is rejected

### Requirement: Component vocabulary reuse before invention
- Buttons SHALL map to the existing `.btn` size/variant ladder; C-end wrappers around it MUST NOT be introduced, and S-end shell components SHALL compile down to those same classes.
- Static capsules belong to pill roles (tag/status/count); clickable capsule-like controls belong to the chip family.
- File-format checkbox rows in the download overlay (`.ex-fmt`) SHALL be a single reusable control (role=checkbox semantics, visible selected state) rather than ad-hoc toggle markup, and its selected state SHALL use token-derived color-mix values only.
- Progress lists in task overlays (`.ex-steps`) SHALL express per-item state as text (等待 / 下载中 / 完成) with the ok tone reserved for the completed state; they MUST NOT animate prose or the reading area.
- Destructive confirmations SHALL render through an in-app modal confirm (no native `window.confirm`), listing affected items as inventory when deletion cascades.
- Empty states SHALL offer at least one actionable exit alongside the descriptive line.

#### Scenario: Delete affecting linked content
- Given deleting a config that books depend on
- When the user confirms
- Then an in-app dialog lists the affected items as inventory chips before deletion executes

#### Scenario: 格式勾选行即统一控件
- Given 下载成稿弹层渲染三种格式
- When 用户点选其中一行
- Then 该行呈现选中态（token 派生配色）且可键盘操作，另两行保持未选态

### Requirement: Cross-end shared-class synchronization
- Classes that must render identically — tokens block (including `--on-accent`), `.btn` ladder, modal family, form base and error states, toast (including the `warn` tone), notices (`.notice` with explicit `info/ok/warn/err` tones), pills (`.pill` role × tone family), skeleton atoms (`.sk` + `sk-pulse`), panel cards (`.panel` + `hoverable/hl/compact`), empty-state slots — SHALL exist under the same name with the same declarations in both ends' `src/design/base.css`, inside a `@cross-begin/@cross-end` marked segment.
- The `@cross-begin/@cross-end` markers and the validation script `scripts/design-cross.mjs` (repo root) SHALL exist; both ends' `package.json` SHALL expose it as `design:cross`.
- When legal values diverge between ends, the parity-gated C-end value wins unless the change registers a reasoned deviation.
- The validation script SHALL fail on single-side drift of the shared segment, and icon registries' common keys SHALL have identical path data.

#### Scenario: One snippet, two apps
- Given an HTML fragment using shared classes
- When pasted into a C-end screen and an S-end screen
- Then the rendered results match apart from font fallbacks

#### Scenario: Single-side drift fails validation
- Given one end edits a shared-class declaration alone
- When the cross check runs
- Then it exits non-zero naming the divergent selector

#### Scenario: Shared segment baseline is zero-diff
- Given the change that establishes the markers has landed
- When `design:cross` runs on both ends
- Then the marked segments are byte-identical after whitespace normalization

### Requirement: Free vs PRO gating stays visible

- 会员专属能力（各档位）SHALL keep their entry points visible to lower-tier users in locked form with one sentence describing what unlocking provides; hiding entries is the documented exception requiring compensating notice.
- Gating vocabulary in UI text SHALL avoid internal terms (gate/readiness/license errors); it describes what is missing and how to proceed（补救语句带可点击出口）。
- **档位感知锁文案**：同一锁定行对不同用户 SHALL 呈对应口径——免费用户「开通解锁」类、标准用户对 PRO/MAX 件「PRO 专属 / MAX 专属」、PRO 用户对 MAX 件「MAX 专属」；文案出自单一 helper（输入 minTier），SHALL NOT 在组件内散写字面量。

#### Scenario: Free hits project limit

- Given a free account already has the maximum number of projects
- When they view the shelf
- Then create/import appear locked with an upgrade path rather than being hidden

#### Scenario: 同一锁行按档位出文案

- Given 免费/标准/PRO 三位用户分别查看工作台右栏同一 AI 行
- Then 三人分别看到「开通解锁」「PRO 专属」「MAX 专属」口径（按该行 minTier 与用户档位推导），形态一致仅文案分档

### Requirement: AI 写作助手卡片与结果区组件词汇
- 「AI 写作助手」卡片组件（C端设定视图右栏）：头部＝**档位角标**（随套餐：免费版／标准会员／PRO 会员／MAX 会员，文案单源）＋标题＋**可选**功能性副行（无 Key／缺模型／能力包未就绪／朱雀显示开关关等功能性说明；SHALL NOT 出套餐营销文案）；内部为**并列能力行**（每行＝名称上＋描述下从属＋右侧箭头，整行可点）；底部一条来源/去向声明。命名 `.rail-assist` + `.ra-*`。
- AI 结果呈现 SHALL 统一为**「AI 出卡确认弹窗」**：复用全局弹窗壳（`design/Modal`）与写作域既有弹窗词汇，右栏能力行点击后结果进弹窗、弹窗内确认才写回、关闭即弃。**`.ai-sink` / `.aiz-*` 内嵌结果区词汇自本 change 起退役**，SHALL NOT 再作为设定域 AI 结果的渲染面；体检检查行沿各域既有 `chk-*`（角色页 `chk-row`）词汇**重挂**到弹窗卡体容器（Modal portal 到 body，`.settings-v .ai-sink` 前缀不再命中，词汇定义本身不变、只换挂载作用域）。
- 弹窗四种卡形（不新增视觉词汇定义，逐一对齐写作域既有实现）：**文本卡**（内容＋「换一个」＋按域确认键）／**体检报告卡**（检查行列表＋「关闭」「重新检查」，无采纳键）／**候选勾选卡**（候选行可勾选＋「采纳」）／**结构化卡**（kv 行/势力行/逐格 diff 沿各域既有行词汇）。四卡形 footer 骨架统一＝次级「关闭」＋主行动键（按域文案）＋可选「换一个」；生成中 footer 隐藏主行动、占位常显。
- **生成中关闭的保护口径**：生成中（running 态）允许关闭弹窗，最近一次生成结果 SHALL 缓存在面板 state；重开同一能力行 SHALL 直接展示缓存结果、不再发请求、不重复计 usage；「换一个」才重新生成。生成尚未返回即关闭＝放弃该次结果（请求在途自然丢弃），不弹挽留。
- **版数计数**：文本卡 SHALL 显示已生成版数（「第 N 版」，从 1 起、每次「换一个」递增）；「换一个」在途期间旧版 SHALL 保持可读可采纳，新版到达后替换。
- 生成中弹窗 SHALL 有进行中占位（prog 语气、aria-busy），占位 SHALL 附「AI 创作中，请勿关闭弹窗」提示行（c-ai-modal-no-close-tip：全 AI 弹窗统一、创作类用「AI 创作中」，盘点/检查/推演等非创作类按实义动词；只作文案提醒，不改变上方可关闭口径）；失败 SHALL 给可读提示＋可点击出口，动词单源：生成类失败＝「重试」、体检类＝「重新检查」；确认写回后 SHALL 沿既有回执一步撤销（ChangeReceipt）词汇。
- 这些是 **C端局部组件**（不在两端共享 `base.css` 共享段），归 C端工作台设定视图作用域（`book.css` 或设定视图局部样式）；只复用共享令牌，不新增全局 token、不新增状态档位/胶囊形态/字号档位。
- 能力行在无套餐时 SHALL 复用既有「可见 + 锁定」门控（见 Requirement: Free vs PRO gating stays visible）：整卡降透明、档位角标转灰、行降透明 + cursor:not-allowed，点击给统一升级提示，不各自弹窗；锁定态卡片名 `.rail-assist.locked`。门控 key 用已登记的 `settings-ai-fields`（memberOnly），而非未登记的新 key。

#### Scenario: 结果区不用可编辑底色
- Given 简介/题材 AI 反馈已产出（弹窗卡内呈现）
- When 查看弹窗卡内容区样式
- Then 内容为 fg-soft 只读底、无输入控件（不误判可编辑）；写回只经弹窗确认键，与可编辑表单区（surface）可区分

#### Scenario: 结果在弹窗确认后才写回
- Given 简介 AI 补缺失已出候选
- When 弹窗内点确认
- Then 建议写回对应控件；未点确认直接关闭弹窗则不写回任何内容

#### Scenario: 体检报告卡无采纳
- Given 任一设定域体检已出报告
- When 查看体检报告卡
- Then 卡内为只读检查行列表＋「关闭」「重新检查」，无写回控件

#### Scenario: 弹窗内换一个重新生成
- Given 文本卡已出一版结果（显示「第 1 版」）
- When 点「换一个」
- Then 弹窗内就地重新生成并替换当前内容（版数递增为「第 2 版」），无历史条切换 UI；「换一个」在途期间旧版保持可读、可采纳

#### Scenario: 生成中关闭后重开不重复计费
- Given 主线起草这类长文生成进行中（30 秒级）
- When 作者误按 Esc 关闭弹窗，随后再点同一能力行
- Then 弹窗直接展示已缓存的那次结果（不再发请求、不重复计 usage）；点「换一个」才重新生成

#### Scenario: 生成未返回即关闭＝放弃
- Given 生成请求在途且尚未返回
- When 作者关闭弹窗
- Then 不弹挽留；该次结果放弃（在途响应被丢弃），面板与表单无残留

#### Scenario: 能力行锁定态可见且不可点
- Given 无套餐用户
- When 查看 AI 写作助手卡片
- Then 能力行名称/描述可见、整体降透明、点击给升级提示且不产出结果

### Requirement: 角色页的状态与体检行词汇

角色设定页 SHALL 只使用既有状态语言与组件词汇，新增的状态与行型 SHALL 按下述口径登记：

- 角色类型（主角 / 配角 / 反派 / 路人）SHALL 作为可点击胶囊复用既有 chip 家族（`.chip` + `.chip.on`），SHALL NOT 另造胶囊类名。
- 人物关系的类型标签 SHALL 复用既有状态胶囊（`.pill` + 既有语气档），SHALL NOT 另造胶囊类名。
- 徽标 SHALL 只用既有档位 `ok / warn / prog / empty`；「已确认」SHALL 用 `ok`（绿）且其文案 SHALL NOT 与其他状态混用。
- 保存态 SHALL 复用既有四态（saving / saved / dirty / failed），失败态 SHALL 给可点击的重试出口。
- 体检（一致性检查）逐项行在角色页 SHALL 使用独立类名（`.chk-row`：名称与结论一行、依据一行），SHALL NOT 覆盖既有 `.chk-line` 的样式作用域；体检结果 SHALL 落在「AI 出卡确认弹窗」的体检报告卡内（`.ai-sink` 已退役）。
- 体检结论的第四个取值 SHALL 命名为 `conflict`（矛盾），渲染走 err 色；该取值 SHALL NOT 加入既有世界页的结论白名单（避免把「矛盾」在世界页显示成「缺失」）。
- 「内容有变 · 待重新确认」这一状态的文案 SHALL NOT 含「已确认」字样（依据 §5 状态语言 S-R2 与「已确认 → ok 软底徽标」条目；状态措辞以标准正文为准，不在 spec 里另行转述）。
- 「草稿」这类**常态化**状态 SHALL NOT 用 warn 徽标（依据 §5 的 S-R3：警示性徽标不得常态化）；未确认只是常态属性，SHALL 用中性档位表达。

#### Scenario: 角色体检落弹窗报告卡
- **WHEN** 作者对当前角色跑一致性体检
- **THEN** 结果呈现在 AI 出卡弹窗的体检报告卡内（逐项 `.chk-row` 行、四态结论＋依据），弹窗关闭后不残留面板内结果区

#### Scenario: 只复用既有胶囊与徽标
- **WHEN** 查看角色页的类型胶囊、关系标签与徽标
- **THEN** 它们分别来自既有 chip / pill / badge 档位，页面样式表内不出现新的胶囊类名

#### Scenario: 体检行与既有体检互不影响
- **WHEN** 角色页渲染体检逐项，且世界页/主线页的体检行也存在于同一应用
- **THEN** 角色页的逐项样式只作用于 `.chk-row`，既有 `.chk-line` 的显示不变

#### Scenario: 第四态不污染世界页
- **WHEN** 角色页体检返回 `conflict`
- **THEN** 世界页体检的取值集合仍只含既有三态（不出现 `conflict`）

#### Scenario: 第三态文案合规
- **WHEN** 角色项因内容变动退回未完成
- **THEN** 徽标文案为「内容有变 · 待重新确认」，不含「已确认」字样

### Requirement: 认知六层的理解层次标记

角色认知六层区块 SHALL 在层头补一句大白话 hint（给作家看的，不出现「理解层次/NLP/上三层下三层/精神层」等术语）：
- 世界观：「他眼里的世界是什么样的？」
- 自我观：「他把自己当成谁？」
- 价值观：「他在乎什么？为什么做这些事？」
- 能力：「他能做什么？怎么做到的？」
- 行为：「遇到事，他会怎么做？」
- 环境：「他身边有什么人、什么事？」
s5 的展示口径 SHALL 为「宿命认知观」＋hint「他和这个世界到底是怎么回事？这条路走到头，他注定要面对什么？」。层名 SHALL 保留既有叫法不改写。hint 与分组标记 SHALL 复用既有 `.cog-layer-tag` 档位（或同档位等价类），SHALL NOT 新增胶囊形态。

#### Scenario: 层头带大白话 hint
- **WHEN** 作者展开认知六层的「自我观」层
- **THEN** 层头可见 hint「他把自己当成谁？」；s5 格位 hint 为「他和这个世界到底是怎么回事？这条路走到头，他注定要面对什么？」

#### Scenario: 词表双源一致
- **WHEN** 后端 character_model 与前端 characterModel 的 label/口径变更
- **THEN** 两端同批修改且 parity 测试通过（镜像个数为零）

### Requirement: 伏笔面板的词表与状态词汇

- 伏笔台账与伏笔卡 SHALL 使用 settings-v 作用域的 hk-* 词表（台账两行条目、分组头、伏笔卡档案表）， SHALL NOT 复用世界面板现役 `.kv-row` 等同名异义类——落地时以 ADJUSTMENTS 登记的类名映射表为准（`.kv` 家族作用域化或改名 `.hk-kv`）。
- 伏笔对象的状态语言 SHALL 全链同源（N5）：活跃＝实心 warn、已收束＝实心 ok、废弃＝muted 描边；台账点、分组头点、卡面状态徽标、状态切换控件共用同一套语义色，禁止为单屏发明第四种组合。
- 面板徽标口径：还没有伏笔=empty、N 条待收束=warn、已确认 · N 条待收束=done、全部收束=ok、内容有变 · 待重新确认=warn（优先级最高）。
- 回执 SHALL 面板内自管（不经 SettingsView 回执通道），语义沿用回执语言：最近一条、8 秒自清窗口、撤销按钮。
- 面板脚 SHALL 呈现保存态（保存中…/已自动保存，mono 小字），「存草稿」按钮对伏笔隐藏。

#### Scenario: 状态点与卡面徽标同色

- **WHEN** 一条伏笔处于「已收束」状态
- **THEN** 台账状态点、分组头计数点与卡面状态徽标均为 ok 语义色，三者由同一 status 派生

#### Scenario: 类名不撞世界面板

- **WHEN** 伏笔面板与世界面板同处于设定视图
- **THEN** 伏笔卡的档案表样式不改变世界面板 `.kv-row` 的布局（类名经映射表隔离）

### Requirement: 设定页内页签与文风量化词表

- 设定面板内层级 SHALL 允许页签（`.settings-v .ptabs/.ptab`），并在 ADJUSTMENTS 登记页签回归例外（仅面板内层级，面板间导航仍走左树）；页签激活态沿 modnav 口径（accent 下划线）。
- 文风面板自本 change 起为单表单（面板内页签退役，页签例外登记随改）：锚定块 `.fblock/.fb-head/.fb-no/.hint` 与锚定链 `.anchor-chain/.ac-node/.ac-arrow/.ac-note` 词表保留（settings-v 作用域，book.css 本地段，随 ADJUSTMENTS 登记映射）；基线族 `.dims/.dims-meta/.bx-row/.bx-head/.bx-name/.bx-dims/.bx-vals/.bx-note/.lock-btn/.five-bar/.fb-legend/.det-row` 与蒸馏族 `.sample-box/.sample-row/.s-name/.s-cnt/.s-check/.sample-total/.dist-step/.ds-no/.ds-b/.ds-ok/.portrait/.pz-head/.pz-note/.pz-ask/.pz-act` 随量化参数退役**整段移出词表与 book.css**（ADJUSTMENTS 登记移除映射），相关类名 SHALL NOT 在新界面复用发明。
- `Cfg` 折叠组件 SHALL 加可选 `sum` 摘要位（组头一行灰字，收起态也传达信息）；`ListEditor` SHALL 加可选上移与 `x/y` 计数（`maxItems` 到量隐藏添加钮已有）；均 SHALL 以可选 prop 扩展，SHALL NOT 新造平行词表。
- `.hk-sec-label/.hk-sl-tag` SHALL 提升为 `.settings-v .sec-label/.sl-tag` 共享类（hk-* 保留别名或机械改名，映射表随 ADJUSTMENTS 登记），SHALL NOT 长期两套。
- 已撤并入口的遗留词表（src-card 家族、genre-grid/g-chip、badge.done）SHALL NOT 入库。
- 基线锁定按钮与五层占比条随基线族退役（aria-pressed/aria-hidden 口径随类一并移出）。

#### Scenario: 页签例外已登记

- **WHEN** design:lint 检查 settings-v 作用域新类
- **THEN** ptabs/ptab 在 ADJUSTMENTS 例外清单内放行；面板间导航未出现第二套页签

#### Scenario: 退役词表不再存在

- **WHEN** design:lint 检查 book.css 本地段与组件类
- **THEN** 基线族与蒸馏族类名已不在册；锚定块/锚定链词表照常在册

#### Scenario: 锁定状态可被辅助技术读出

- **WHEN** 审查文风面板存留的交互控件
- **THEN** 基线锁定按钮与五层占比条已随基线族退役不再存在；存留控件（如禁用词/句式行操作钮）的可访问名与状态语义照常可被辅助技术读出

### Requirement: C端 书架阶段徽标四态档位

- C端 书架卡片的阶段徽标（`.b` 家族，C端 业务层专属，与 S端「`.b` 退役」口径无关）SHALL 呈现四态档位，档位-语气映射固定：
  - `setting` 设定中——中性底（fg-soft/muted）；
  - `writing` 写作中——warn 底（进行中的提醒语气）；
  - `ready` 待完本——**accent 底**（可行动召唤：全书已归档、就差完本这个动作）；
  - `done` 已完结——ok 底（完成语气；本 change 前该档语义为「已归档」，语义更名、底色不变）。
- SHALL NOT 新增第四种胶囊形态、SHALL NOT 引入 info/ok/warn/err 之外的新语气词；`ready` 档复用 accent 语义色，SHALL NOT 新造令牌。
- docs/ux/design-language.html §5 状态语言总表 SHALL 同批补「待完本（accent）」「已完结（ok）」两行；两端 `design-vocab.mjs` 若将 `.b` 档位纳入白名单 SHALL 两端同批登记（S端 无此形态，仅登记不生效）。

#### Scenario: 书架徽标四态渲染

- **WHEN** 书架上同时存在设定中/写作中/待完本/已完结四本书
- **THEN** 四张卡片的徽标分别命中 setting（中性）/writing（warn）/ready（accent）/done（ok）四档，无其它形态

### Requirement: 中栏空态卡的四档词汇（`.e-empty` 家族）

中栏默认页的空态卡 SHALL 用四档版式层级表达「这一屏在问你什么」，档位与命名固定为：

- **眉标** `.e-empty .be-mark`：小号等宽强调字（mono 10px／字距 .14em／`--accent` 色），放状态类信息
  （设定 N/7 已确认／第N卷 · 名字 已就绪／卷数·章数·字数进度），SHALL NOT 承载提问。
- **主句** `.e-empty .be-k`：19px 展示体＋墨色，放这一屏的提问或主行动语
  （这本书怎么开始？／开始写第一章？／接着写第 N 章？），SHALL 是全卡视觉最重的一行文字。
- **说明** `.e-empty .be-t`：13.5px muted（380 字宽内居中），放一句操作说明。
- **动作** `.e-empty .be-acts`：按钮行（保持既有按钮语言，不新增按钮档位）。

- 四档 SHALL 按「眉标 → 主句 → 说明 → 动作」自上而下排列；三张卡（起手卡／落点卡／书主页卡）SHALL 同批同档。
- `.be-desc` SHALL NOT 使用（该类在共享/业务层均无定义；说明句一律走 `.be-t`）。
- 四档 SHALL 只复用既有共享令牌与字体族（`--accent`／`--fg`／`--muted`／`--font-mono`／`--font-display`），
  SHALL NOT 新增 token、SHALL NOT 触碰两端共享段。

#### Scenario: 三张卡同档

- **WHEN** 依次看到起手卡（0 卷）、落点卡（有卷未排章）、书主页卡（有卷有章）
- **THEN** 三张卡呈现的档位顺序都是 `be-mark → be-k → be-t → be-acts`，提问落在 `.be-k` 上

#### Scenario: 提问是这一屏最重的字

- **WHEN** 起手卡显示「设定 0/7 已确认」与「这本书怎么开始？」
- **THEN** 「这本书怎么开始？」是 19px 主句（`.be-k`），「设定 0/7 已确认」是眉标（`.be-mark`）——
  程序计数 SHALL NOT 成为全卡最大的字

### Requirement: 朱雀检测的组件词汇与结果呈现

- 模型配置页页签行 SHALL 使用 `.cfg-tabs/.cfg-tab` 词汇（C端 model-config 作用域，business 层），页签激活态沿 seg 口径（surface 提亮＋fg）；「添加 API Key」按钮的页签级显隐归 zhuque-config 域约束。
- 朱雀检测结果在章标题行的呈现 SHALL 裸排（`.zq-hd` 及 `.hd-top/.hd-bar/.hd-ratio/.hd-act/.hd-errline/.hd-run` 行内词），SHALL NOT 套卡片壳；正文段落标注 SHALL 使用 `.zq-warn/.zq-err/.zq-mark`（m-ok/m-warn/m-err 三语气档＋`.zq-mark.stale` 过期置灰档），挂编辑器作用域（`.editor`），SHALL NOT 挂通用 `.prose` 名。
- 右栏检测行的引导态 SHALL 用 `.ra-step.zq-guide`（虚线变体）、锁定态 SHALL 用 `.ra-step.zq-maxlk`（复用既有锁定视觉：降透明＋cursor not-allowed＋MAX 专属 warn 徽章），SHALL NOT 新发明第四种行形态；徽章 SHALL 用既有 `.pill` warn 语气档。配置面板的 Key 行/统计行/步骤条 SHALL 使用 `.zg-keyrow/.zg-stats/.zg-flow`，显示开关行 SHALL 使用 `.zq-toggle-row`（开关本体复用现役 `.switch-btn` 家族）。
- 「AI 结果统一出卡确认弹窗」条款（见 Requirement: AI 写作助手卡片与结果区组件词汇）的适用域 SHALL 为**有写回语义的 AI 产物**（生成文本、候选、补缺建议等确认后才落库的结果）；朱雀检测是只读测量、无写回动作，其结果 SHALL 就地呈现（章标题区结果条＋正文装饰层），SHALL NOT 强制走出卡弹窗，清除即弃（无确认语义）。本条为该条款适用域的裁定：只读测量类结果与「结果进弹窗」字面冲突时，以本条为准。
- 本条新增词全部为 C端 business 层（book.css / model-config.css 本地段），SHALL 只复用共享令牌，不新增全局 token、不新增状态档位/胶囊形态/字号档位；开关 SHALL 复用现役 `.switch-btn/.sw-track/.sw-knob`，SHALL NOT 另造 `.switch` 样式。

#### Scenario: 检测结果不走卡弹窗

- Given MAX 作者点击右栏检测行且检测成功
- When 查看结果呈现位置
- Then 结果在章标题行右侧与正文标注中就地展示，无弹窗、无确认键；「清除标注」即弃

#### Scenario: 新词通过设计门禁

- Given zhuque 域新词已登记入 book.css / model-config.css 本地段
- When 跑 npm run design:lint 与 design:check
- Then 无禁令违规、基线场景像素差 <0.2%

### Requirement: C端 写作能力弹窗与菜单项词汇

- 「写作能力」引导弹窗 SHALL 复用既有设计系统弹窗骨架（`Modal`/`mcard` 形态与进出场、
  Esc/遮罩关闭、焦点圈行为），SHALL NOT 新造弹窗骨架；进度呈现为分步行（检查版本 →
  下载 → 校验安装）而非百分比环形。
- 弹窗三模式（首装自动／更新确认／手动检查）的标题、进度行、完成行与失败行文案
  SHALL 在 design-language 状态总表登记新行；状态语气沿用既有 info/warn/err 档，
  不新增语气档。（design-vocab.mjs 无新登记项——其机制只辖任意值/opacity 档/禁用
  色板，类名与文案不入其白名单；review-agent 轮 P3 对齐。）
- 账号面板「数据」组「写作能力」菜单项 SHALL 复用 `am-item` 组件词汇与图标位规格
  （与「模型配置 · API Key」同行规），状态随行文案三态：`已就绪 vX`／`未就绪`／
  `有新版本`；面板 foot 的 `am-pack` 小字行词汇与样式 SHALL 随本批退役。
- 用户可见名词延续既有口径：统一「写作能力」，提示词包/pack/manifest/验签/换钥等
  内部词 SHALL NOT 出现在弹窗与菜单项任何文案中。

#### Scenario: 原型先行登记
- **WHEN** 实现写作能力弹窗与菜单项
- **THEN** 书架原型先行登记弹窗三模式变体（含进度行/完成行/失败行）并在 ADJUSTMENTS.md
  留档，design-language 状态总表登记后才落实现（design-vocab.mjs 无涉，机制见上）

#### Scenario: 内部词不进文案
- **WHEN** 检查弹窗三模式与菜单项全部用户可见文案
- **THEN** 仅出现「写作能力」及既有状态词汇；无「提示词包/manifest/验签」等内部词

### Requirement: C端 toast 自动消失与可关闭基线

- C端 全站 toast（底部居中深底胶囊）SHALL 默认 **3 秒自动消失**；多条叠放时 SHALL 各自独立计时、互不清除。
- 每条 toast SHALL 带 **× 手动关闭钮**（无障碍名「关闭」）；点击 × SHALL 立即收掉该条。
- toast SHALL NOT 常驻屏幕：不得存在永不自动消失的 toast（既有「sticky 常驻回执」口径自本 change 起退役）。
- 撤销类入口（如剧情采纳回执的「撤销」链接）SHALL 随所在 toast 存活——toast 自动消失或被 × 关闭后，
  该撤销入口不再可得；需要更长撤销窗口的场景走面板内自管回执（如软删除 8 秒撤销窗口，§12 L4），SHALL NOT
  借 toast 常驻实现。
- 自动消失与 × 关闭 SHALL NOT 中断 toast 内动作入口——窗口内点击撤销/补救链接 SHALL 照常生效；
  动作处理方需要时可在自身回调内主动收掉该条（如剧情撤销链路经「编辑即收」），未主动收的按本基线自动收口。

#### Scenario: 三秒自动消失

- **WHEN** 任一操作弹出 toast 且作者 3 秒内不做任何点击
- **THEN** 该 toast 自动消失，屏幕恢复干净；同屏多条 toast 各自计时、先到先走

#### Scenario: × 立即收掉

- **WHEN** toast 在场时作者点其右侧 ×
- **THEN** 该条立即消失，其余 toast 不受影响

#### Scenario: 撤销入口只在窗口内可得

- **WHEN** 带撤销链接的 toast 弹出后作者未在窗口内点击，toast 自动消失
- **THEN** 撤销入口一并消失，无法再触发该次撤销；已生效的操作结果保持不变

### Requirement: 档位徽标与档位名词表

- 顶栏/账号面板/偏好弹窗的档位徽标（pill）SHALL 支持 standard/pro/max 三档会员态＋免费/试用态，语气词沿用 info/ok/warn 族：免费=中性、试用=warn（临期转 err 遵循既有口径）、三档会员=ok；SHALL NOT 新增第四种胶囊形态与新语气词。
- 档位显示文案 SHALL 取服务端下发的 display_name（单源），前端不写死档位中文名。
- docs/ux/design-language.html §5/§13 与两端 design-vocab.mjs 若登记档位词 SHALL 两端同批。

#### Scenario: 五态档位徽标

- **WHEN** 五类档位用户（免费/试用/标准/PRO/MAX）查看顶栏徽标
- **THEN** 徽标分别命中中性/warn/ok/ok/ok 底色且文案为 display_name，无新形态

### Requirement: C端 生成弹窗模型选择器词汇

- 「AI 生成正文」弹窗的模型选择位 SHALL 复用 C端 model-config 作用域既有的**组合框＋弹层**词汇（`.mp-wrap` / `.mp-panel` / `.mp-list` / `.mp-item`，含 `.cur`/`.on` 状态位），SHALL NOT 新建平行词汇、SHALL NOT 用原生 `<select>`。
- 本次新增三词并登记：`.mp-trigger`（触发位：字段触感 + 「配置名 · 模型名」值文案 + chevron）、`.mp-group`（弹层内配置组头：配置名 + 供应商，muted 小字）、`.mp-flag`（模型行尾注「本书模型」标记，muted 小字）；既有 `.mp-item` 由 block 改 flex 以容纳尾注（行型不变）。三词 SHALL 只用既有 token（`--muted`/`--border` 与既有字号档），SHALL NOT 引入新令牌档位、新语气档或第四种胶囊形态。
- 弹层 SHALL 走既有「portal 到 body + fixed 定位」先例（`.mp-panel` 的 Modal 裁剪对策），SHALL NOT 在弹窗卡内做绝对定位浮层。
- 弹层高度与定位 SHALL 由弹层自身承担：`.mp-panel` 带视口上限并整层滚动（`.mp-list` SHALL NOT 再带自身上下限），定位 SHALL 按 `html` 的 zoom（大屏缩放层）折算后再铺到 fixed 的 top/left/width 上——SHALL NOT 把 `getBoundingClientRect()` 的视觉值直铺入被 zoom 的子树（会双重放大）。

#### Scenario: 弹层不被弹窗裁剪

- **WHEN** 生成弹窗内容区可滚动且弹层已展开
- **THEN** 弹层完整可见（portal 挂 body、fixed 定位），不被 `.mcard` 的滚动裁剪

#### Scenario: 词汇无新增语气档

- **WHEN** 检查本次新增样式（`.mp-group`/`.mp-flag`）
- **THEN** 只出现既有 token 与既有字号档，无裸 hex/rgb、无 emoji、无 info/ok/warn/err 之外的新语气词

### Requirement: 出场角色胶囊身份小标与悬停身份卡词汇

- 胶囊内身份小标 SHALL 沿「chip 内小标」既有形制（`.no-card` 同款 10px 胶囊），登记为 `.cast-role`，四档配色沿既有**角色类型色语言**（关系图 `.rg-node.role-*` 先例）：主角 accent、反派 err、配角 muted、路人虚线 muted；SHALL NOT 为本屏发明新状态色、SHALL NOT 引入 info/ok/warn/err 之外语气档、SHALL NOT 新增第四种胶囊形态。
- 悬停身份卡 SHALL 登记为 `.cast-hover` 一族（面卡＋标题行＋别名行＋人设行＋档案行＋脚注行），仅用既有 token（`--surface/--border/--muted/--fg-soft/--shadow-card` 与既有字号档 10/11/11.5/12/12.5/13.5px；浮层阴影沿 `.mp-panel`/`.acct-menu` 的 `--shadow-card` 先例），SHALL NOT 引入新令牌档位或裸色值。
- 身份卡浮层 SHALL 走既有「portal 到 body ＋ fixed 定位」先例（`.mp-panel` 的滚动裁剪对策），定位 SHALL 按 `html` 的 zoom（大屏缩放层）折算后再铺到 fixed 的 top/left 上，SHALL NOT 把 `getBoundingClientRect()` 视觉值直铺入被 zoom 的子树。

#### Scenario: 词汇无新增语气档与胶囊形态

- **WHEN** 检查本次新增样式（`.cast-role` / `.cast-hover` 一族）
- **THEN** 只出现既有 token 与既有字号档，无裸 hex/rgb、无 emoji、无 info/ok/warn/err 之外的新语气词，身份小标仍是 10px 小标形制（非新胶囊形态）

#### Scenario: 身份卡不被滚动容器裁剪

- **WHEN** 章纲面板可滚动且悬停身份卡已展开
- **THEN** 身份卡完整可见（portal 挂 body、fixed 定位），不被 `.og-pane` 的滚动裁切

#### Scenario: 大屏缩放下定位不双重放大

- **WHEN** 大屏缩放层 `--ui-zoom > 1` 时悬停任一胶囊
- **THEN** 身份卡锚在该胶囊旁（按 zoom 折算后的坐标铺 fixed），不偏移、不放大两倍

### Requirement: 旧内核颜色兼容层（构建期生成）

- C端发布构建 SHALL 在保留原样式表字节不变的前提下，额外生成一份完整等价的旧内核兼容表 `legacy-colors-<hash>.css`：把样式表中的每个 `oklch()` 与 `color-mix()` 表达式求值为具体 `rgb()/rgba()`，并按 `:root[data-theme="<key>"]` 展开主题相关值。
- 兼容表的规则顺序、选择器、`@media`、`@keyframes` 与 `!important` SHALL 与原样式表逐条同构；生成器 SHALL 在结构漂移、残留颜色函数、表达式不可解（未知变量/非 oklch·srgb 的混色空间）时使构建失败，SHALL NOT 产出带错误的兼容表。
- 应用 SHALL 仅在不支持 `oklch()` 或 `color-mix()` 的内核上加载兼容表（特性检测，同步于首帧前完成）；支持这两个函数的内核 SHALL NOT 加载或应用兼容表，其生效规则与兼容层引入前逐字节一致。
- 组件内联样式 SHALL NOT 直接使用 `oklch()`/`color-mix()`；动态颜色 SHALL 引用设计令牌或经运行时助手输出 rgba。构建 SHALL 扫描 `src` 下的 `.ts`/`.tsx`，命中颜色函数即失败。
- C端组件专用令牌 SHALL 定义在 `@cross` 共享段之外；共享段 SHALL 与 S端逐字一致（`design:cross` 校验）。
- 本要求不改变源文件规范：`src/design/base.css` 等源文件中的色令牌 SHALL 继续以 `oklch`/`color-mix` 声明（见「One shared token palette and theme」）；兼容表中的 `rgb/rgba` 属于构建产物，不受「源文件禁止裸 hex/rgb」约束。

#### Scenario: 旧内核上颜色不丢失

- **WHEN** 桌面应用在不支持 `oklch()`/`color-mix()` 的内核（如 Chromium 108 的 WebView2）中打开
- **THEN** 页面加载兼容表，令牌与组件颜色按默认主题或所选主题正确呈现，布局与文字不受影响

#### Scenario: 现代内核零变化

- **WHEN** 应用在支持 `oklch()`/`color-mix()` 的内核中打开
- **THEN** 兼容表不被加载，原样式表字节与生效规则与引入兼容层之前完全一致

#### Scenario: 主题派生色逐主题展开

- **WHEN** 用户选择 ink / bamboo / rouge / wisteria / celadon 任一主题
- **THEN** 依赖 `--accent`/`--accent-strong` 的派生色取该主题的具体值，与 `oklch`/`color-mix` 原生计算一致（允许 ±1 通道的 8bit 舍入）

#### Scenario: 内联样式不在旧内核掉色

- **WHEN** 旧内核渲染用量饼图、版本对比、引导卡等使用组件内联样式的界面
- **THEN** 内联样式只引用令牌或运行时算好的 rgba，颜色与 111+ 一致

#### Scenario: 生成期闸门拦截回归

- **WHEN** 样式源出现生成器不支持的语法，或生成结果的结构/选择器/声明顺序与原表不一致
- **THEN** 构建失败并指明具体选择器、属性或表达式

### Requirement: 导入向导与原文状态词汇

- 导入向导 SHALL 复用既有弹窗壳、`.notice`（格式/风险/配额）、`.field`/`.textarea`（卷名/书名）、`.btn`（主次动作）、`.pill`（原文/任务状态/来源）、列表行与 chevron 折叠词汇；SHALL NOT 新增胶囊形态、实底填充、emoji 图形或未登记字号。
- 用户可见词 SHALL 冻结为：「导入」「导入我的书」「直接导入（只带正文）」「AI 拆书」「开书」「原文」「每章摘要」「补齐本章」「10 项拆书产物」「手动拆书」「回到上次写作」「写下一章」「已完成·待开书」「已开书」「导入 / 拆书」；`imported/frontier/baseline/pipeline/dossier` 等内部词 SHALL NOT 上屏。
- 新增词 SHALL 在 `docs/ux/design-language.html` §5/§6/§13 与 C端 `client/frontend/scripts/design-vocab.mjs` 登记；若词汇被 S端 复用，再双端同批。
- 第 2 步切分编辑器 SHALL 用列表行＋chevron 折叠表达卷/章；只提供「分卷/少一章/多一章/合并/改名/不导入此章」，SHALL NOT 出现拖拽单章跨卷、复选框任意归卷等暗示非法结构的控件。
- 格式风险、书名/卷名校验与配额阻断 SHALL 使用 info/warn/err 三种既有 notice 语气；不可逆动作（不导入章节、删除本书重新导入）SHALL 走应用内确认并列出影响范围。
- 原型 SHALL 先落到 `docs/design-c/prototypes/` 并在 `ADJUSTMENTS.md` 登记偏差，再改实现。

#### Scenario: 新增标签只用既有词汇
- **WHEN** 原文章目录行、导入任务行、开书完成态渲染
- **THEN** 它们分别使用既有 `.pill` 的 tag/status/count 组合，标签为「原文」「导入」「已完成·待开书」「已开书」，没有新胶囊形态或实底红

#### Scenario: 切分编辑器不提供非法动作
- **WHEN** 作者在第 2 步调整卷边界
- **THEN** 只能看到「分卷/少一章/多一章/合并/改名/不导入此章」，看不到拖拽单章或复选框任意归卷

#### Scenario: 阻断与风险走既有 notice
- **WHEN** 书架已满或格式风险出现
- **THEN** 分别以 warn/err 的 `.notice` 呈现并提供动作出口；不使用 toast 代替阻断说明

#### Scenario: 原型与门禁先行
- **WHEN** 导入向导进入实现
- **THEN** `docs/design-c/prototypes/` 下的对应屏与 `ADJUSTMENTS.md` 已更新，`npm run design:lint` 与 `npm run design:check` 有通过记录；否则实现不合并

### Requirement: AI 填充过程态

当 AI 把内容填入当前可见页面时，界面 SHALL 呈现一个短暂的"AI 填充过程态"：文本逐字出现、列表/条目逐项出现、数值从旧值滑向新值、被写入的控件短暂高亮；过程态 SHALL 复用既有 info 语气与 accent/accent-soft token，SHALL NOT 新增颜色、字号档位、胶囊形态、提示条形态或第四种语气；SHALL NOT 造成页面布局跳动。过程态 SHALL 在 `design-language.html` §5 状态语言总表登记，动效时长 SHALL 使用既有动效档（高亮沿用既有 flash 档，逐字/逐项为交互过程，不新增静态视觉档）；系统开启 prefers-reduced-motion 时 SHALL 关闭动效但保留最终值、高亮与回执。填入期间控件 SHALL readOnly，完成时用 aria-live 只播报最终值一次。

#### Scenario: 文本流式
- **WHEN** AI 往简介框写内容
- **THEN** 文字逐字出现，过程中不遮挡、不改变周围布局，结束后高亮淡出

#### Scenario: 列表逐项
- **WHEN** AI 往标签/条目格写多条内容
- **THEN** 条目逐项出现，计数随条目更新，结束后高亮淡出

#### Scenario: 动效降级
- **WHEN** 系统开启 prefers-reduced-motion
- **THEN** 不播放逐字/逐项/滑动动画，直接显示最终值并保留高亮、回执与 aria-live 终值播报

#### Scenario: 状态语言登记
- **WHEN** 设计评审查看 §5 状态语言
- **THEN** 能查到"AI 填充中"这一瞬态及其退出条件（完成/失败/取消），且语气仍为 info
