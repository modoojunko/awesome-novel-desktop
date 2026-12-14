# creation-flow Specification

## Purpose
TBD - created by archiving change creation-simplify. Update Purpose after archive.

## Requirements

### Requirement: Name-only creation
- The create modal SHALL collect only a book name (single-stage).
- The modal SHALL have no import entry, no AI naming, and no synopsis/genre collection.
- An empty name SHALL disable the create button.
- Submitting (in-flight) SHALL lock all close paths (backdrop, X, Esc).
- The create endpoint SHALL NOT require AI access, so free-tier users can create novels.

#### Scenario: Name-only create
- Given an author opens the create modal
- When they enter a book name and click create
- Then a novel is created with that name and they enter the novel page
- And no synopsis, genre or AI steps were involved

#### Scenario: Empty name blocks
- Given the create modal is open
- When the name input is empty
- Then the create button is disabled

### Requirement: Rename (display name only)
- The backend PATCH /api/novels/{id} endpoint SHALL rename the display name only.
- slug and root_path SHALL remain unchanged.
- An empty name SHALL return 422.
- Saving the same name SHALL be idempotent (200).
- A missing novel SHALL return 404.
- Two frontend entries SHALL exist: the list-card dropdown menu and the detail-page title inline edit.
- The inline-edit pencil SHALL be always visible (not hover-only).

#### Scenario: Rename keeps slug
- Given an existing novel with slug "abc"
- When the author renames it via PATCH
- Then the name changes and the slug stays "abc"

#### Scenario: Rename from two entries
- Given a novel on the list page
- When the author uses the card dropdown "重命名" or the title inline edit
- Then the rename modal/input appears and saving updates the name in place

### Requirement: Settings backfill (manual synopsis)
- GET /api/novels/{id}/story SHALL read story.yaml.synopsis.
- PUT /api/novels/{id}/story SHALL write story.yaml.synopsis and SHALL NOT trigger AI prefill.
- A synopsis card SHALL be globally visible across all settings sub-items.
- The AI one-click generation entry SHALL be hidden in settings this iteration.

#### Scenario: Write and read back synopsis
- Given a novel with empty synopsis
- When the author saves a synopsis via the card
- Then GET /story returns the same text and the card shows "已补录"

#### Scenario: Free-tier create/rename not blocked
- Given a free-tier user without AI access
- When they create a novel or rename one
- Then the request succeeds (no 403 from require_ai_access)

### Requirement: 设定视图三段式布局

设定视图 SHALL 与写作视图采用一致的三段式布局：左侧设定项导航、中间当前设定项表单、右侧 AI 栏。AI 相关功能在右侧 AI 栏呈现，而非嵌入表单内部。「文风」面板 SHALL 为**面板内单表单**（文字文风全量平铺：三区＋禁用词/句式＋示范段），面板内两页签（文字文风/量化参数）与页签徽标（未填/未改动/已自定义、未蒸馏/已蒸馏）自本 change 起退役，面板内不再有页签层级。各面板右栏 AI 能力的结果 SHALL 统一经「AI 出卡确认弹窗」呈现：确认才写回、关闭即弃；体检类＝只读报告卡（无采纳）；面板与卡片内不再渲染格下/卡底内嵌结果区（`.ai-sink` 退役，见 design-system）。

文风三区（叙事身份/硬约束/描写手法）SHALL NOT 由建书模板预置默认内容；建书只播种通用 AI 腔护栏（禁用词与句式规则）。文风的两个 AI 来源 SHALL 都在右栏：**「起草文风」**（助手 chip，发指令进对话——AI 综合本书设定与知识库同题材条目起草候选，产物卡过目、采纳走可见写回，挂 `settings-ai-fields` 门控）与**「按题材填文风」**（面板内知识库勾选卡）：该入口读本书题材对应的知识库基线（文风/文笔），不调用模型、不受套餐或模型状态门控（`ungated`）；点击结果 SHALL 经候选勾选卡过目，作家勾选/改身份后点「采纳」才填进表单，SHALL NOT 自动保存或自动落库。原蒸馏/润色/锚定体检/例句提炼四行能力随蒸馏退役不再提供。

设定页 SHALL NOT 包含伏笔维护项（c-hooks-out-of-settings：伏笔卡整体迁出设定域，维护口落写作台伏笔页签，见 foreshadow-settings capability）；设定项导航、右栏 AI 栏与确认前进流均 SHALL NOT 出现伏笔条目。

#### Scenario: 三栏呈现

- **WHEN** 用户进入设定视图（≥1024px 宽）
- **THEN** 界面呈三栏：左为设定项导航与进度，中为当前设定项表单与确认按钮，右为 AI 栏
- **AND** AI 栏有左边框分隔，视觉与写作视图的右栏一致

#### Scenario: 主线面板的 AI 栏

- **WHEN** 用户选中「主线」设定项
- **THEN** 右侧 AI 栏显示「AI 写作助手」三行能力卡（起草主线 / 结局校准 / 主线体检），答案经弹窗出卡确认才写回
- **AND** 主线表单内不再渲染四步向导入口（结局基调第三问的行内「AI 帮我填」属字段级入口，不受此限）

#### Scenario: 其他面板的 AI 栏

- **WHEN** 用户选中「世界」
- **THEN** AI 栏显示该设定项的能力行卡（字段级快捷钮结果与右栏同走弹窗出卡；「AI痕迹控制」面板已退役并入文风，本场景枚举随之改准）
- **WHEN** 用户选中「简介 / 题材」
- **THEN** AI 栏分别显示简介三行 / 题材四行能力卡（见 intro-genre-settings capability；原「无 AI 能力」清单为存量过期口径）
- **WHEN** 用户选中「AI 模型」
- **THEN** AI 栏显示「当前设定项暂无 AI 功能」占位说明
- **AND** 设定项导航中不存在「伏笔」节点（伏笔 AI 四行随维护口迁写作台伏笔页签）

#### Scenario: 伏笔面板的 AI 栏

- **WHEN** 作者在设定页寻找伏笔 AI 栏
- **THEN** 设定页不存在该入口（本场景保留作退役索引）：伏笔 AI 四行（起草伏笔 / 拟收束方案 / 埋坑体检 / 查一致性）随维护口迁写作台章内「伏笔」页签，仍经弹窗出卡确认才写回、免费态仍可见＋锁定（见 foreshadow-settings capability）

#### Scenario: 文风面板的两页签与 AI 栏

- **WHEN** 用户选中「文风」设定项
- **THEN** 中间栏为单表单（三区＋禁用词/句式＋示范段平铺）——两页签（文字文风/量化参数）与页签徽标（三态文字徽标、未蒸馏/已蒸馏）自本 change 起退役，SHALL NOT 再出现
- **AND** 右侧 AI 栏 chips 恰为两颗：「起草文风」（发指令进对话，挂 settings-ai-fields 门控）与「按题材填文风」（读知识库、不调模型、免费可用）：有同题材条目时描述显示题材与条数；无题材或库空时置灰并给出「先定题材」/「库是空的」
- **AND** 「起草文风」产物经助手产物卡过目、采纳走可见写回（确认才写回）；原蒸馏/润色/锚定体检/例句提炼能力不再出现

#### Scenario: 按题材填文风（知识库勾选卡）

- **WHEN** 作家在文风面板右栏点「按题材填文风」且本书已定题材、知识库有同题材或跨题材通用的基线条目
- **THEN** 弹出候选勾选卡：按叙事身份/硬约束/描写手法/禁用词/句式规则/示范段分组，组头显示「已勾 N/M」并支持全选/全不选；默认只勾身份 1 条、硬约束前 5 条、手法前 3 条，禁用词与句式全勾、示范段不勾
- **AND** 点「采纳，填进文风」后：勾中的三区替换现有内容（某块一条未勾则原样不动），禁用词/句式/示范段合并去重；表单变「有未保存修改」，页脚回执可一步撤销；SHALL NOT 自动保存
- **WHEN** 本书未定题材，或知识库没有该题材的基线条目
- **THEN** 只给提示（先去定题材 / 先拆一本同题材的书或去知识库记几条），SHALL NOT 打开空卡

#### Scenario: 角色面板的 AI 栏

- **WHEN** 用户选中「角色」设定项
- **THEN** 右侧 AI 栏显示「AI 写作助手」能力行（起草角色 / 一致性体检 / 从简介立主角）；起草角色一次补齐整张卡、只补空格
- **AND** 有选中卡时只对当前卡生效；无选中卡时起草角色按已确认设定新建配角/反派卡（采纳才建卡）
- **AND** 每行结构沿用既有能力行（名称 + 描述，描述内含「会读什么」）
- **AND** 全部结果经弹窗出卡呈现（起草角色＝结构化卡逐格 diff，体检＝只读报告卡），右栏只作按钮、不内嵌答案

#### Scenario: 多对象设定的内嵌子双栏

- **WHEN** 用户选中「角色」设定项
- **THEN** 中间栏呈内嵌子双栏：左侧为对象列表（含新增入口），右侧为选中对象的配置表单
- **WHEN** 用户在内嵌左栏点「新增」
- **THEN** 列表加入新对象并选中，右侧表单切换为新对象的配置
- **WHEN** 用户在内嵌左栏切换选中对象
- **THEN** 右侧表单切换为该对象已保存的内容；面板级切换保护与现有口径一致
- **WHEN** 用户选中单对象设定项（题材/简介/主线/世界/文风/AI 模型）
- **THEN** 中间栏保持单表单（无内嵌左栏；文风为无页签的单表单）

#### Scenario: 窄屏堆叠

- **WHEN** 视口宽度 <1024px
- **THEN** 设定视图左栏置顶、主栏与 AI 栏纵向堆叠，AI 栏不隐藏（AI 能力仍可用）

#### Scenario: 两页签切换与确认前进

- **WHEN** 用户在文风单表单（页签已退役）填叙事身份并点确认完成
- **THEN** 保存 PUT /settings/style（payload 仅三区＋禁用词/句式＋示范段，无例句键）→ 确认成功
- **AND** 文风为可确认设定末项（伏笔已退役），确认成功后 SHALL NOT 自动前进到其他面板，停留在文风面板（左栏进度行随之更新）

#### Scenario: 身份为空确认被预检

- **WHEN** 叙事身份为空，用户点确认完成
- **THEN** 提示「先写叙事身份……」且不前进；按钮不置灰

#### Scenario: 保存不写撤并键

- **WHEN** 存量书 style KV 带 possible_mistakes/tone 旧数据，用户在新 UI 修改硬约束并保存
- **THEN** PUT 后 style KV 的 possible_mistakes/tone 键值保持原样（零写回）


### Requirement: 多对象设定的内嵌子双栏

「角色」设定项的中间栏 SHALL 呈内嵌子双栏，且占满中间栏内容区。

#### Scenario: 子双栏占满中间栏

- **WHEN** 用户选中「角色」设定项（≥1024px 宽）
- **THEN** 内嵌子双栏占满中间栏内容区的整宽（不受 660px 版心限制）与整高（列表自上而下贯穿，表单区内部滚动）
- **AND** 面板头部标题与底部确认按钮位置保持不变

#### Scenario: 单对象设定项不受影响

- **WHEN** 用户选中单对象设定项（题材/简介/主线/世界/风格/AI 模型）
- **THEN** 中间栏保持 660px 版心卡居中不变

#### Scenario: 新增与切换对象

- **WHEN** 用户在内嵌左栏新增或切换对象
- **THEN** 行为与改版前一致（新增即选中、切换加载已保存内容、脏切换保护口径不变）

#### Scenario: 角色列表按类型分组且可搜

- **WHEN** 用户选中「角色」且书中角色数量达到数十人量级
- **THEN** 内嵌左栏按「主角 / 配角 / 反派 / 路人」分组折叠，显示各组数量，列表自身滚动
- **AND** 顶部有搜索框，按键入即时在本地过滤（按名称或别名命中，不发网络请求）
- **AND** 新增入口固定在列表顶部，不随滚动消失

#### Scenario: 大列表不产生请求放大

- **WHEN** 用户打开「角色」面板或在其内切换选中对象
- **THEN** 列表内容由一次请求返回（含类型、别名、首次出场与缺口提示），切换选中不逐角色再取

### Requirement: 设定完成入口（去写作）

设定可确认项全部确认（done === total；total 与 readiness 判定集同源，c-hooks-out-of-settings 起＝6）且存在「去写作」出口时，设定页左栏进度行 SHALL 升级为完成卡：行头对勾图标＋「设定完成 6/6」＋「全部就绪」徽标，整块 ok-soft 底＋ok 描边，进度条满格转绿，块内展开主 CTA「去写作」；CTA 下方 SHALL 保留一行小字「写作时也能回来改设定，不冲突」。未完成（done < total）时进度行 SHALL 保持现状样式，SHALL NOT 出现完成卡。点击「去写作」SHALL 切换到写作视图（onGoWrite 契约不变）。改版前的全宽普通主按钮「设定完成 · 去写作」SHALL 从左栏移除。

#### Scenario: 全部确认后出现完成卡

- **WHEN** 设定 6 项全部确认，作者回到设定页
- **THEN** 左栏进度行升级为完成卡：对勾＋「设定完成 6/6」＋「全部就绪」＋「去写作」CTA

#### Scenario: 去写作切换视图

- **WHEN** 作者点击完成卡上的「去写作」
- **THEN** 应用切换到写作视图（原 onGoWrite 行为）

#### Scenario: 未完成不出现完成卡

- **WHEN** 设定仅 5 项确认（差 1 项未确认）
- **THEN** 左栏保持普通进度行，SHALL NOT 出现完成卡

#### Scenario: 旧按钮退役

- **WHEN** 进入设定页任意状态
- **THEN** 左栏不再出现「设定完成 · 去写作」全宽普通主按钮

