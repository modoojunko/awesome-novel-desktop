# 原型基线的产品化调整登记（PR 1-3，2026-08-22）

原则：原型即 parity 基线。
> **路径指引（2026-09-26）**：登记条目中引用的 `docs/design-c/drafts/*.html` 已随功能实现清出——
> git 跟踪件在 git 历史可找回，未跟踪件与过程文档在 `docs/archive/design-c-drafts-2026-09-25/`（09-25 批）
> 与 `docs/archive/design-c-drafts-2026-09-26/`（09-26 批）。条目原文不改，按此对位。
产品需要而原型未建模/含演示脚手架的部分，
**先改原型再同步实现**（设计先行，不私下偏移）。每条调整都在此登记。

只动 `list.html`（本屏基线）：

1. **appbar 移除「示例书 · 书工作台」导航链接**
   原型跨页演示导航，产品无此入口（用户的书从书架卡片进入）。窄屏
   `a[href="book.html"]` 隐藏规则随之失效可忽略（选择器不再命中）。

2. **page-head 增加「导入」btn-secondary（新建作品左侧）**
   产品功能：导入已有稿子（.md/.txt/.docx），spec-review-report §五确认
   原型未建模导入流程。按同一设计语言扩展（btn-secondary + upload 图标，
   图标路径 `M12 15V4M7 8l5-5 5 5M5 20h14`，与应用 src/components/icons.tsx 一致）。

3. **footer 文案 `© 2026 爱小说 · 界面重设计 v2 · 原型文件` → `© 2026 爱小说`**
   原型元信息不是产品文案。

4. **localStorage 空数组语义**
   `ainovel.books=[]` 显式表示空态（parity 用）；原来空数组会回落 SEED，
   导致设计好的 .empty 空态不可达。仅改守卫条件，SEED 数据不变。

未动原型、只在应用侧扩展的（不进 parity 截图，见 src/design/list.css 注释）：
- 卡片悬浮 ⋯ 菜单（重命名/删除）——默认 opacity 0，悬浮/聚焦才出现
- notice 提示条（试用/过期/Key 未配置）——parity 态全部隐藏
- 加载骨架、加载失败空态
- 新建弹窗类型「暂不选择」空选项（选填语义）
- 删除小说确认弹窗（c-del-confirm-space-tolerant）——不可逆删除的输入确认门禁：比对双方剥除空白后逐字相等（全角括号字形留白视觉似空格，手敲带入空白不拦，内容不符仍禁），原文旁「复制」钮一键复制（已复制短反馈，失败 toast 带「重试」）；原型无此弹层，不进 parity

---

## PR 2（model-config.html）

只动 `model-config.html`（本屏基线）：

1. **appbar 移除「示例书 · 书工作台」导航链接 + 补「设置」按钮**
   同 list.html 调整 #1 的口径；设置按钮对齐应用全局 Navbar（list.html 已有）。

2. **footer 文案 `© 2026 爱小说 · 界面重设计 v2 · 原型文件` → `© 2026 爱小说`**
   同 list.html 调整 #3。

3. **localStorage 空数组语义**
   `ainovel.apiconfigs=[]` 显式空态（parity 用），原来空数组回落 SEED。
   仅改守卫条件，SEED 数据不变。同 list.html 调整 #4。

未动原型、只在应用侧扩展的（不进 parity 截图）：
- 迁移提示条（MigrationBanner）——仅老用户未迁移（profile.migration_completed=false）出现
- 用量面板最近更新文案——由真实 queried_at 算相对时间（parity 打桩 now →「刚刚」）
- 卡片测试失败 res 行——真实后端错误文案（原型模拟数据无此态）
- 「归档 AI 摘要」开关——从本屏迁至全局设置弹窗（PrefsModal 行），原型未建模该偏好

---

## PR 3（book.html）

只动 `book.html`（本屏基线）：

1. **章纲表单字段集替换为产品现行全字段（数据模型不动）**
   原型示例字段（卷纲定位/读者缺口/角色状态/钩子盘点/key_points 三锚点/情感基调/情绪钩子/兑现埋设/段落拆分/目标字数/本章提示词）→ 产品 OutlineEditor 全字段：
   章纲概要/关键事件/出场角色/地点/时间/叙事视角/视角指导/核心任务/读者当前状态/预期策略/预期细节说明/必须在本章回收/必须维持悬念/可部分推进/必须完成的变化/禁止事项/主情绪（9 选 + 自定义）/段落规划（行编辑：概要 + 目标字数，可增删/上移）。
   必填口径 REQUIRED 对齐后端 gate_chapter_ready 六项：核心任务/读者当前状态/预期策略/必须完成的变化/主情绪/段落规划（缺口 chip 标签 = 后端中文标签）。
   随之：章级「目标字数」移出表单（右栏进度卡就地编辑持有）；「本章提示词」组移除（提示词页签持有）；列表型字段（关键事件/出场角色/兑现三清单/禁止事项）以 textarea 一行一条呈现（产品 ListEditor 语义等价）。

2. **设定计数 6 → 7 项**
   ITEMS 增加「AI痕迹控制」（antiAI，可后补，未填）——产品设定树第 5 项；DESCS/BODIES/进度条/modnav 计数同步 /7。

3. **新章默认目标字数 4000 → 2000**
   对齐产品 DEFAULT_TARGET_WORDS = 2000（右栏进度卡百分比口径一致）。

4. **卷折叠初始态 `expanded: { v2: false }` → `expanded: {}`**
   演示脚手架的硬编码折叠不参与持久化；统一「默认全部展开，折叠是用户操作」，
   与应用树默认口径一致（parity 态两侧同为全展开）。

5. **树行渲染归档章 `.arch-tag`（大纲树 + 预览树）**
   CSS 已定义 `.ch .arch-tag`（含选中态配色）但演示 JS 未输出——补齐设计意图；
   产品归档章需在树中可辨识（c2 为归档示例）。

6. **三屏 `.btn` 统一 `letter-spacing: 0.01em`**
   book.html 的 `.btn` 已有该字距，list.html / model-config.html 缺失——设计系统
   同源规则不应分叉。以 book.html（最新稿）为准回填另两屏，应用 base.css 同步。

未动原型、只在应用侧扩展的（不进 parity 截图，或 parity 态取免费版）：
- 树行 hover 操作含「改名」铅笔（产品重命名功能，原型未建模）
- PRO 态右栏续写/润色/扩写为可用工具行（原型标「规划中」；免费态与原型一致）
- 版本历史/归档/升级 PRO：PR 3 沿用现有交互过渡，PR 5 弹窗化
- 提示词页签内部沿用现行 PromptManagementPage（段落提示词管理），外壳/badge 按原型
- 章纲面板保留 3s 自动保存（原型只有手动保存；后台自动保存不改确认状态）。~~仅显式「保存草稿/确认章纲」触发自动确认~~——旧「保存草稿无缺项自动确认」随 c-og-draft-no-autconfirm 退役（2026-09-30）：保存草稿只保存，确认仅走「确认章纲」；撤回确认入口见下方本 change 段
- 归档章只读横幅带「恢复编辑」按钮（正文页顶 banner + confirm；原型 archCard 仅提示「本章已归档 · 只读查看」无操作入口——右栏 archCard 按原型，banner 为产品功能）

PR 3 收口时顺手修的两处应用侧 bug（无原型分歧，纯回归修复，不进 parity）：
- 预览视图 `/volumes` 无限拉取环——ArchivePage 挂载即调 onRefresh 且以其为 effect
  依赖，壳层传的内联箭头每次渲染换新引用，与 refresh→setVolumes→重渲染结成死循环
  （预览态约 9ms 一次请求）。壳层 memo onRefresh 引用后根治。
- 过渡期卷工作台页 h1 展示裸 title，未走 nodeTitle 单一事实源口径（#164：
  `第X卷 · 名称`，与大纲树标签一致）。改用 nodeLabel 派生。

---

## PR 5（book.html）—— 弹窗群 + spec-report 清账

原型侧零改动：modalDelete/modalUnlock/modalArchive/modalHistory/modalUpgrade/
modalAi/modalPrefs 标记与 CSS 在 PR 3/PR 4 已随屏落地（spec-report §6 两项已入原型）。
本 PR 全部为应用侧产品化扩展，逐条登记：

1. **升级 PRO 确认动作 → 跳 S 端门户**
   原型 `upgradeConfirm` 置 `S.pro=true`（演示语义）；产品无站内购买，
   PRO 来自 S 端会员（member-block 弹窗同口径）：确认升级取 `/auth/config`
   的 `portal_url` 新开页（无地址则 toast 提示）。弹窗视觉/文案按原型。

2. **版本历史行内「行/词对比」扩展（原型未建模 diff）**
   modalHistory ver-row 列表按原型；产品保留 VersionDiff（行/词对比）能力：
   非当前版本行尾追加 ghost「对比」按钮，点击在弹窗内展开对照视图、
   「返回列表」收回。恢复按原型直点直恢复（toast「已恢复至该版本」）。

3. **AI 弹窗提示词编辑真实生效**
   原型 aiPrompt 可编辑但演示不回传；产品新增 `GET …/write/prompt`
   （返回组装提示词 + 是否有章纲，供预填/aiHint）与 `POST …/write` 可选
   `prompt` 覆盖参数——编辑后的提示词真实用于生成（并照常存档供回看）。

4. **版本列表带字数（后端扩展）**
   原型 ver-row「版本 N · N 字」需要每版字数；产品 `GET /versions` 列表
   补 `words` 字段（快照 prose 去空白口径，与全书字数统计同源）。

5. **本书偏好弹窗（设置入口切换）**
   modalPrefs 三偏好 per-book 落库（localStorage `pref.book.{pid}.*`，
   全局默认兜底）：字号/行距作用于本书各章正文与预览；归档 AI 摘要接
   现有归档逻辑。appbar「设置」在 /novel/:id 内从全局偏好弹窗切到本书
   偏好弹窗（账号行 tier 来自 /auth/verify，免费态文案对齐原型
   「免费版 · 单机使用」，全局/本书两弹窗同口径；免费态「升级 PRO」链
   升级弹窗）；
   书架/模型配置屏仍用全局偏好弹窗。

6. **解锁链覆盖右栏全部 AI 工具（真 bug #1 修复口径）**
   原型只演示「AI 生成正文」的解除只读链；产品右栏续写/润色/扩写在
   归档章上同样先弹解除只读确认，解锁后继续原动作（选区在弹确认前捕获）。
   全部 AI 动作触发时自动切到正文页签并聚焦（真 bug #2）。

7. **润色/扩写对照弹窗重皮（ContrastPreviewModal）**
   原型未建模；从 daisyUI dialog 重绘为设计弹窗（wide + 原文/对照双栏 +
   拒绝/换一个/接受），保留 Enter 接受、失败重试。

8. **提示词管理页轻重皮 + 措辞（spec #9）**
   PromptManagementPage 内部从 daisyUI 色换设计 token（功能不动）；
   「生成提示词」→「生成段落提示词」。

9. **spec-report 其余项（复核后落地口径）**
   - #1 导入 ≤10MB：上传/拖放真实校验大小（此前只查扩展名）。
   - #2 导入预览统计：`共 N 章节` → `共 N 章节 · N 字`。
   - #8 保存失败态：「保存失败」+独立重试钮 → 聚合「保存失败 · 重试」单击重试。
   - 轻微 #1 序号：导入预览未命名兜底 `卷 1/第 1 章` → 中文数字（工作台
     侧 PR 3 已统一 nodeLabel 中文序号）。
   - 轻微 #3 措辞：设定面板「变更历史」→「变更时间线」、「用量统计」→「本书用量面板」。
   - 复核免改：#7 角色发声 label（查看态旧文案已随 PR 4 卷纲改版移除，
     现仅编辑态「下一卷想做的事」placeholder，即目标态）；轻微 #2 空卷
     hover 建章（PR 3 树 .acts hover 对空卷同样生效，已是目标态）。

---

## PR 4（book.html）—— 卷纲面板 / 设定视图 / 右栏 / 预览

只动 `book.html`（本屏基线）：

1. **卷纲面板字段集替换为产品现行全字段（数据模型不动）**
   原型演示字段（卷状态徽标/结构模板+阶段分配映射文本/核心冲突/情绪曲线/信息差文本/冲突阶梯文本/场景盘点文本）→ 产品 VolumeDetail 全字段：
   卷摘要*/结构模板（4 选：三幕式/起承転結/悬疑递进/人物弧线，「起承転結」为 PRD 种子值保留）/章数目标（1-9999，留空为不设）/核心冲突*（≤150）/弧线模式（5 选）/主导驱动力（5 选）/方向来源（选项文案中文、value 用产品编码 template/character_voice/manual）/情绪弧线（≤150）/信息差（开卷+收卷两栏，≤300）+ 四子表行内卡（阶段分配/冲突阶梯/章节规划/角色发声：行编辑实时写回、增删局部重渲；新行工厂——冲突层级号自增、章规划章号取现有 max+1；数字字段按产品口径钳制）。

2. **卷级状态概念移除（徽标恒「草稿」）**
   产品 VolumeDetail 无 status 字段（确认态只在章节）→ panel-head 徽标固定
   `<span class="badge warn">草稿</span>`；保存不再置 og.status、不再有
   「已确认/草稿」双分支 toast，统一 `《title》卷纲已保存`；done-note 不出现于卷纲。
   （树中卷行三态 dot 语义不变——按章纲/正文聚合推导，与产品一致。）

3. **设定 7 面板字段集替换为产品现行全字段（数据模型不动）+ Tabs→details.cfg 折叠组**
   原型演示占位（题材单行卡/世界 3 区/风格 4 区/伏笔空态/角色弹窗 demo）→ 产品 SETTINGS_TYPES 全字段：
   题材（当前题材卡+选择器；类型禁忌只读 chips/提示词注入段开关+分段注入 seg+注入预览/题材配置 4 组提示词 ListInputs/故事弧模板卡片可选中）、
   简介（≤500 字 textarea+右下 x/500 计数，详细说明块移除）、
   世界（地理 3/政治 4/规则 3，逐字段 AI 补全）、
   风格（叙事人设+3 组指令清单+基调=叙事角色+默认基调+3 清单，ADR-006 保存时合并）、
   AI痕迹控制（疲劳词 7 类逐类编辑/句式偏好 Tic 卡）、
   伏笔（活跃/已收束/废弃三分组，9 类钩子+优先级）、
   角色（左列角色行+14 字段三组折叠卡）。
   产品的表单 Tabs 统一折叠进 `.cfg` 折叠组（OgPane 同款 idiom）。

4. **AI 模型为第 8 个导航项（工具 tag，不计入 n/N 进度）**
   nav 渲染在 7 设定项之后追加 `data-k="aiModel"` 项（tag「工具」、badge 恒「已确认」）、
   panel 无「确认完成」脚注、注记「工具项 · 恒可用，不参与设定进度」。左栏计数仍 x/7。

5. **徽标两态化：done/empty（prog 样式保留但产品不可达）**
   产品设定无中间态 → 演示默认 done：题材/简介/风格，empty：世界/AI痕迹/伏笔/角色，
   左栏 3/7；编辑态不改徽标（保存后仍是 done）。

6. **题材选择器弹窗：6 产品分组 + 去「最近使用」+ 新建题材入口**
   GENRES 换产品 GENRE_CATEGORIES（都市系/历史系/玄幻系/悬疑系/科幻系/独立类型）；
   「最近使用」无产品数据落库 → 删组；弹窗头加「新建题材」text-btn（应用侧接 createGenre）。

7. **段落概要 textarea 化（spec #5，顺手修）**
   章纲面板 seg-row 段落概要：单行 input → `textarea rows=2`（可纵向拉伸），
   seg-row 顶部对齐；应用侧 OgPane 同步改。

8. **简介 x/500 计数（spec #3，顺手修）**
   textarea `maxlength=500`，右下 `.cnt` 实时 `${len}/500`；应用侧 SynopsisCard 同步。

9. **已确认面板保留保存路径（按钮改文案「保存修改」）**
   原型 done 态隐藏「确认完成」→ 已确认面板无任何保存入口，二次编辑无法落库
   （演示脚手架可接受，产品不可）。产品保留 panel-foot 主按钮，已确认态文案
   「保存修改」——只 save 不再 confirm；未确认态仍「确认完成」（先 save 后 confirm，
   gap3 口径）。原型侧不动（演示语义成立），仅应用侧扩展。

10. **AI 模型面板 parity 排除**
    原型 aiModel 为静态演示（当前/选项/历史/用量四块假数据）；产品渲染真实模型
    状态（configured/no_key/no_model/invalid 徽标）、可用模型选择（按配置分组）、
    变更历史（恢复入口）与真实用量统计（含饼图）——信息密度高于原型，不做像素
    比对。左栏导航项/进度条仍按原型 parity。

11. **伏笔空列表仍渲染「添加伏笔」按钮（原型 bug 修复）**
    hookRows 原实现空列表早退只渲染「暂无」→ 空项目永远无法添加第一条伏笔。
    改为空态注记 + 按钮恒渲染；应用侧同口径。

12. **预览语义：全书只读通读（旧归档阅读页退役）**
    原型预览 = 左树全部章（三态 dot/已归档 tag）+ 只读正文，任何章皆可读。
    产品旧「预览小说」仅归档章可读（ArchivePage/ArchiveReader）→ 按设计稿改为
    全书只读通读（草稿与归档章皆可读，正文按章拉取）；旧归档阅读页退役，
    「编辑跳回工作台」入口随之移除（预览为纯只读，modnav 即返回路径）。

13. **预览树选择为本地态，不回写写作视图选中**
    原型写作/预览共享同一份选中状态（点击预览树 = 切换工作台选中）。产品写作
    视图常驻挂载（保正文脏状态），隐藏态被预览切章会有静默脏丢风险 → 预览
    选中只落在预览内部（初始定档取写作视图当前章），离开即弃。
14. **章纲面板信息差只读块（PR6 功能增强，parity 不覆盖）**
    原型章纲面板无信息差元素。PR6「信息差对齐」在章纲 panel-head/desc 下新增
    只读块（.og-infogap：accent 竖条浅底，两行——本卷信息差起→止 + 本章信息差，
    卷未配置时不渲染），数据源 = 卷纲 §三 卷级字段 + §七章节规划行按章号对齐。
    属功能增强而非视觉复刻，原型不补元素；parity 章工作台 case 用 gapless 桩
    保持与原型一致（volume case 卷纲面板字段保留）。

15. **全局更新提示条新增（client-update-notify，PR 首任务原型先行）**
    list.html / book.html 在 appbar 之上新增 update-strip 全局层：.notice info
    语气（家族四条样式逐字同实现侧 list.css——原型本自不含该家族，需自含拷贝）
    + 既有 btn 词汇（secondary 主按钮「去下载」、ghost「查看更新内容」与关闭
    「知道了」沿用 MigrationBanner 先例词）。布局分两版：书架随内容栏
    min(100%,1080px) 居中（上距 20px），工作台全宽贴边（padding 12px 16px 0，
    appbar 口径）。无新增共享段类；update-strip 为业务层作用域。
    parity 口径：design-parity 书架屏 spec 需同步打桩 /api/update-check
    返回 v0.13 + 摘要「提升章纲 AI 起草的稳定性，修复若干问题」（与原型字面量
    一致），否则常显提示条将破坏像素基线；无更新场景基线不变（实现侧条件渲染）。

---

## 规范治理（2026-08-29，ux 标准层对齐）

1. **权威声明分层化**：`prototypes/CLAUDE.md` 从「全站唯一权威规范」降为**原型层规范**（token 逐字值 / 组件类尺寸 / 页面清单 / 避坑）；标准层权威归属 `docs/ux/design-language.html`（裁决见 `cross-end.html`），两层冲突时以标准层为准并回登本簿。`docs/ux/README.md` 分工节同步改为三层并指向本文件。
2. **六份规范块 token 对齐**：ux 五份文档（design-language / home / components / cross-end / audit）与 `prototypes/CLAUDE.md` §2 的 `:root` 逐字一致（23 个令牌）——补齐 `--font-display` 的 `'Iowan Old Style'`（4 份缺）、`--on-accent`（3 份缺）、`--shadow-pop`（3 份缺）。原型 HTML 未动（`--on-accent`/`--shadow-pop` 属实现层令牌，CLAUDE.md 注明不要求原型包含）。
3. **徽标命名迁移口径**：CLAUDE.md §3 注明 `.b`/`.badge` 为原型现状，实现层按 ux 标准 §6.2 收敛为 `.pill-*` 四角色；改名须先登记后一次完成，禁止两套类名长期并存。

同批顺带核出（未动，待原登记流程处理）：design-c/prototypes 新稿存在 3 处死控件（`.ai-fill`「AI 帮我填」、list `#btnImport`、model-config `#btnPrefs`——渲染有样式无行为）与 `.row-3 { repeat(3, 1fr) }` 裸 input 移动端溢出（§7.1 同款坑）；新 UI 的 `data-od-id` 仅 +1，设定 7 面板 / 卷纲 4 子表 / 章纲全字段暂进不了 parity 截图比对。

    追记（同 PR）：book.html 本地 `.btn-sm` padding 0 11px 为历史孤本漂移
    （list.html 与实现侧 base.css 均为 0 12px）——更新提示条三按钮累计
    6px 错位致 parity 超阈，对齐为 0 12px 收敛；book.html 其余 sm 按钮
    （novelbar 升级等）宽度 +2px，各 parity 场景复核通过。

## 静态首页改版（c-static-home，2026-08-29）

4. **`.welcome` 静态首页入口卡登记**：`/` 改版为免登录入口卡（设计源
   `docs/ux/home.html` home 态，用户已过稿；裁定 v2——`/` 免登录静态页，
   已登录自动跳书架）。组件落 `client/frontend/src/design/landing.css`
   本地段，**非共享段**（S端 无此页，无双端同批义务）。原营销版
   LandingPage（mkt-* 轻重皮）整体退役，`landing.css` 营销段随之清空。
   书架原型 `list.html` 不受影响（.welcome 只出现在 `/`，非 parity 对象）；
   书架三态（`.resume` 继续创作条/首启空态/满额墙）等品牌意见后另批登记。

## 静态首页重设计（c-home-redesign，2026-08-29）

5. **`home.html` 六变体评审稿立项**：c-static-home 上线的 welcome 入口卡被评
   「太丑」，按 OpenDesign 原型规范重做静态首页，出六变体（玄墨/卷首/朱印/
   断章/悬丝/对仗，slogan 均为用户定稿「人铸灵魂，AI 行笔墨」）供拍板，右下
   角切换器非基线。评审修订：应用户反馈移除 hero 区独立「爱」字图标（品牌
   图形收敛在 appbar logo）。本文件只承载设计评审；选定变体由实现侧落
   `landing.css` + `LandingPage.tsx` 后，选定变体转正为 home 页原型基线并回
   登本簿。未动既有四页基线。
   【回登 2026-08-29】用户拍板变体 a 玄墨并经三轮评审修订（品牌 lockup 三段式
   布局 + slogan「人铸灵魂，AI 行笔墨」+ 「直接开写/新手教程」路径卡 + 移除
   hero 独立爱字图标），已落地 landing.css + LandingPage.tsx；a 转正为 home
   页原型基线，b-f 保留作品牌 agent 迭代参考。新手教程暂指 GitHub 使用说明
   （站内引导流未立项）。

## 品牌评审修订（Brand Guardian，2026-08-29）

6. **品牌字标字距全局统一**：appbar `.logo` 与静态首页 `.brand-cn` 统一
   `letter-spacing: 0.08em`（原 hero 0.16em 偏散、appbar 无字距，同一资产
   两种排印）。五份原型 + base.css 六处 `.logo` 同批更新，parity 双侧同步。
   同批速赢：`.brand-en` 右夹线 `margin-left:-0.42em` 光学居中；`.brand-ver`
   加 tabular-nums 与 `.num` 同源；`.ink-glow` 改 `min()` 尺寸 + 透明端 55%
   防窄窗硬裁（墨晕化）。路径卡副文去「第一句」意象重复，改「落笔即存，
   想到哪写到哪」。待拍板：mark/wordmark 双轨规则（agent 倾向「mark 只存
   于 chrome，内容层纯文字字标」）。
   【拍板回登 2026-08-29】用户同意品牌 agent 方案 (b)：「爱」方标只存在于
   系统层（appbar/窗口/安装图标），内容层一律纯文字字标（letter-spacing
   0.08em）。规则已写入 design-language.html §七 布局骨架与本文件 §3。
   当前实现全合规；唯一非合规点：S端 AuthPage 授权表单的 brand-row 方标
   （内容层），留 S端 下一批 UI 收编时去除。design-language §七 全局壳的
   「/ 无 appbar、Footer 隐藏」过时描述一并按 c-static-home 后现状对齐。

## 书架三态落地（c-bookshelf-states，2026-08-29）

7. **list.html 升级三态**（回访/首启/满额，设计源 docs/ux/home.html，品牌 agent
   评审意见同批吸收）：books 态顶部新增 `.resume` 继续创作条（updated_at 最大
   者置顶直达，**该书从网格剔除避免同书双入口**）；empty 态由单行空卡升级为
   三步引导（`.first-run` 独占容器，非 .cards 网格项）；新增 quota 满额态
   （notice.info「免费版书架已满（1/1）」+ 主按钮带锁仍可点 + 网格尾
   `.lock-tile` 升级锁卡——主图标=锁，sparkle 只在出口按钮；「无限」营销腔
   弃用，与 notice 逐字同口径）。免费注入约定：`localStorage ainovel.member='0'`
   = 免费待遇（缺省=会员）。`resume .rm b` 用 fg 而非 ok 绿（页面内不出现
   双绿）；STEP 03 口播与 page-head sub 去重，改「第一句想到什么就写什么」。
   实现侧 `list.css` 本地段 + `NovelListPage` 同步；design:check books/empty/
   quota 三场景零漂移。
   【二次裁定回登 2026-08-29】用户拍板：继续创作条裁撤——「书架上每本书都有
   继续创作的简单状态就好，书架排序即修改时间倒排」。list.html/实现/list.css
   同步移除 .resume；书架网格显式按 updated_at 降序（最近有进展的排前面）；
   满额 notice + 锁定主按钮 + 升级锁卡保留。原型 resumeSlot/ainovel.member
   注入约定中 member 语义不变。

## 客服外跳入口（contact-support-page，2026-08-29）

8. **list.html / book.html appbar 加「联系客服」**：设置按钮旁新增
   `btn btn-ghost btn-sm` 同规格锚点按钮，原型内 href="#" 占位（落地实现为
   `<portal_url>/support` 外跳，target=_blank 新窗口）。按钮原样落地，预期
   零偏差（无新组件词汇、无档位变更）。未登录形态不加（官网落地页页脚覆盖）。

## backup-restore.html（备份导出/恢复导入，2026-09-04）

新屏原型（7 屏+子态，单文件，右下 .rv 屏切换器 / 左下 .rv2 子态切换器 / 数字键与 #2:s3 式 hash 直达）。
产出流程：UX 交互稿定流程与文案 → 本原型做视觉层；规格与偏差明细见 backup-restore.spec.md。
状态：停审批口（c-novel-export-roundtrip 设计阶段），批后随 change 实现收编为 parity 基线。

登记条目：

1. **评审脚手架非基线**：.rv / .rv2 / .rev-cap（形态对照小标）/ .rev-new（「新增」虚线角标）/ .demo-open（强制显示悬浮菜单）均为评审辅助，实现对照与 parity 截图排除（同 list.html 评审切换器先例）。

2. **进度步 locked 画进结构**：备份/恢复弹窗进度步与打包中态去掉 X 与取消（scrim 点击/Esc 语义随封装 Modal locked），「不可中断」由结构表达非文案。

3. **serif 30px 大百分比**：进度主数字用设计语言 §3.1 预留的 display 档（备份/恢复共用），不引入进度条新组件；.bk-* 新词汇清单见 spec（.bk-step-tag/.bk-files/.bk-row 等，实现时按需同源同步 list.css）。

4. **首启恢复卡主 CTA 用 primary**（偏离 EmptyState 默认约定，交互稿定稿）——待用户终裁，若驳回改回 EmptyState 默认档。

5. **⋯ 菜单删除色归位 err**：原型按设计语言 N6 画 err；现网 list.css 误用 warn，属顺手修正项（实现 PR 内同步）。

6. **敏感四层视觉**：勾选时就地 warn（L1）/完成页钥匙 warn（L2）/产物文件名自标识（L3）/恢复预览掩码+块级取消勾选（L4）——均为新屏内容，无现网对照。

## 模型配置弹窗加宽（config-modal-input-width，2026-09-05）

9. **model-config.html `#modalConfig .mcard` 460 → 520px（仅此弹窗，其余维持 460 家族档）**
   选供应商自动预填的 Base URL 最长 49 字符（Qwen `https://dashscope.aliyuncs.com/compatible-mode/v1`），
   13px 等宽需 382px，460px 弹窗的等宽文本区仅 384px——1.8px 卡线，真实环境字体度量稍宽即截断
   （用户实测「输入框不够长」）；API Key 常见 40-60 字符同样看不全。520px 提供约 444px 文本区，
   URL 稳放、≤55 字符 Key 全程可见（更长 Key 属密码框固有滚动，不追）。
   parity：本屏 parity 只截 configs/empty 页面级两场景，弹窗不进基线，零漂移；
   实现侧 `ApiConfigForm` Modal width 460→520 同步。

## 接口格式字段（c-api-format，2026-09-06）

10. **modalConfig Base URL label 行新增两态 .seg（OpenAI 格式 / Anthropic 格式）+ 新样式 .seg.lock**
    接口格式是 Base URL 的属性（厂商文档成对给两个地址，选择器与输入框同行，照抄视线不迁移）。
    厂商锁定矩阵：openai / anthropic / ollama 卡单格式锁定（.seg.lock 降透明禁点击，双端 base.css 共享段同批新增）；
    glm / kimi / deepseek / qwen / openai-compat 可切换。编辑态 seg 可点、供应商仍 vfix 锁定——
    换厂商=换一家服务（身份级，锁）；格式=同一家服务的两种报文契约（可改，改后模型列表与测试状态失效须重测）。
    .seg 组件样式与 base.css / book.html 同值；.label-row 为新增页面级布局类（model-config.css 同步）。

11. **Base URL 预填废除 + 无地址引导文案（拍板 2026-09-06）**
    选供应商不再写 value（VENDORS[].base 字段删除，520px 加宽的历史动机随之失效，宽度档维持不回退）；
    placeholder 随格式给示例域名（openai → https://api.openai.com / anthropic → https://api.anthropic.com）；
    切格式 / 换供应商均不改动已输入 URL，仅清测试结果；界面不提供任何厂商地址文案（GLM Coding Plan 帮助小字拍板删除，URL 照抄厂商文档自备）。
    parity：本屏 parity 只截 configs / empty 页面级两场景，弹窗不进基线（既有口径），零漂移；
    实现侧 ApiConfigForm 同批落地（seg 控件、锁定矩阵、api_format 随 create/update/test-connection 契约上送）。

## 底部状态条（c-version-account-visibility，2026-09-07）

12. **list.html / book.html / model-config.html 新增固定底部状态条 `.statusbar`（V3 落点，视觉稿已批）**
    用户拍板「版本号要常驻」，四变体视觉稿后定版 V3=窗口底部状态条（`docs/design-c/drafts/version-placement-draft.html`）。
    结构：左版权「© 2026 爱小说」+ 右版本号 `.sb-ver`（mono tabular-nums），26px 高、border-top 细线、
    muted 12px、z-index 30（scrim 40 之下，弹窗遮罩盖得住）、`position:fixed` 贴窗口底；
    `body { padding-bottom: 26px }` 预留防遮挡。三屏 `.pagefoot`（© 单行）随之退役删除——版权并入状态条，
    窗口底部只保留这一条（禁双底条）。`home.html` 豁免不加：落地页自带品牌页脚已含版本行（v0.9），
    营销页非应用态且页脚经三轮评审定稿；`index.html` 为设计说明页非应用态，不加。
    版本号字面量随 parity 打桩口径（运行时为真实烘焙版本）：list/book 场景 stub `update`（current=0.11）→ `v0.11`；
    model-config 场景 stub `none`（current=0.13）→ `v0.13`。
    实现侧同批落地：`StatusBar` 组件挂 `ClientShell`（路由 `/` 豁免同口径）、App 级 `<Footer />`（.pagefoot）退役、
    index.css 新增 `.statusbar` 业务层段（无共享段改动）、`.sb-ver` 样式与原型逐字同值。
    【追记（同 PR 评审修正）】工作台/登录须**真实让位 26px**，否则固定条盖住列底且 app 侧多 26px 幽灵滚动
    （body padding 对 overflow:hidden 的 flex 内容盒无效）：book.html 改用链内 `.sb-spacer`（.view flex:1
    随之收缩），实现侧 book.css `.wb` 高度 `calc(100vh - 48px - 26px)`、landing.css `.auth-wrap`
    `min-height: calc(100vh - 26px)`。list/model-config 内容自然增长，维持 body padding-bottom 口径不变。

13. **同批 rider：update-strip 字面量带当前版本对照（list.html / book.html）**
    更新提示条文案「发现新版本 v0.13」→「发现新版本 v0.13（当前 v0.11）」（client-update MODIFIED
    需求的对照文案，stub `update` 场景 current=0.11）。parity：两屏 update 场景基线随字面量同批重铸。

14. **同批弹窗版本行：list.html / book.html modalPrefs 底部加 muted 版本小字**
    两弹窗 `.mcard-foot` 左置版本行（`data-od-id="pref-version"`，v0.11 与本屏 stub 口径一致；
    book.html 用既有 `.note` 左置样式，list.html 内联同值）。设置弹窗账号行不加用户名到 book.html
    （本书偏好弹窗不新增账号身份，既有套餐文案行保持）。

    **存量观察（非本 change，待原登记流程处理）**：`book.html` 原型设定树为 7 项（无「主线」），
    而实现侧 story-arc 主线合并后设定为 8 项——book.settings 场景 parity 自主线合并起结构性超阈
    （主仓 baselines 停在 2026-08-29）。工作台原型随主线收编另批处理，本 change 不动。

15. **书架权益异常提示条（c-s-entitlement-sync，2026-09-06）**
    书架顶部新增条件渲染 notice（warn 语义，信息=「权益信息同步异常，已按套餐标准处理」+ 可复制问题详情 + 联系客服出口）。
    复用既有 .notice 组件形态（无新增组件/第四种胶囊）；仅 entitlement_degraded=true 时渲染，
    默认态不出现 → 书架 parity 基线（empty/quota 场景）零漂移，实现侧登记免原型改版。


16. **顶栏头像控制中心面板（c-account-control-center，2026-09-07）**
    三屏 appbar（list/book/model-config）动作区收敛为头像胶囊唯一入口：移除「联系客服」「设置」
    常驻按钮，新增 `.acct-trigger`（首字头像 + 四态套餐徽章 + caret）。list.html 设置弹窗
    （modalPrefs）整段退役，替换为 `.acct-menu` 控制中心面板（账号区头完整档 + 数据组备份/恢复 +
    模型配置 + 支持组客服外跳 + 退出登录轻确认 + 版本行）；book.html 面板工作台语境增挂
    「本书偏好」项承接原「设置」按钮（modalPrefs 本书偏好弹窗与其归档 seg 保留不动）。
    badge 三色沿用语气词映射：accent=PRO 会员、muted=免费版（含过期合并单档）/试用充裕、
    warn=试用临期（≤3 天含 0 天）与 S端失联变色（前端同步失败信号，文案不变仅换色）。
    用户名 >12ch 截断悬停见全文；外点白名单含触发钮防 toggle 双触发。

17. **创建期引导：本书模型 + 简介 + 题材（genre-signup-redesign，2026-09-09）**
    新增 `genre-signup.html`（自 `drafts/genre-signup-draft.html` v8.5 收编），承载创建期前两步的
    新交互：**三窗**＝① 本书模型（四态徽章 + 按 API 配置分组的卡片选择器 + 选择与生效分离确认键）
    → ② 简介（编辑框 + 「怎么写」六段模板折叠 + 右栏 AI 写作助手三能力）→ ③ 题材（六格 +
    右栏五行 AI），AI 反馈统一落左侧输入框下方 `.ai-sink`。

    **IA 偏差（有意）**：模型步写在流程条第 ① 步，但**不进 `SETTINGS_ITEMS`**（不参与 readiness/
    完成度判定与「确认即前进」序列）——它是 AI 前置引导步，非设定项。

    **组件归属**：`.rail-assist`（AI 写作助手卡）/`.ai-sink`（AI 结果区）为 **C端局部组件类**，
    只复用共享令牌（`--fg-soft`/`--surface`/`--border`），**不新增全局 token**、不进 base.css 共享段。

    **两处陈旧注释已修正**：原「（AI 前置，仅 PRO/MAX）」→「免费版也能配，差别只在右侧 AI 助手灰」；
    原「选中即保存，无确认键」→「选择与生效分离＝点行只标亮、点确认才落库」。

    **门禁范围**：本页**暂未纳入** `design-vocab.mjs` 的 `strictGlobs`（实现侧页面未落地，
    纳入会使 `design:check` 无对应实现而必红）；待实现收编后随原型基线一批纳入。

18. **角色设定改版（character-settings-v2，2026-09-13）**
    新增 `character-settings.html`（自 Downloads 工作稿 v6 收编，`data-od-id` 全量保留）。本页取代：
    `book.html` 内的旧角色面板（14 字段折叠卡）与 `ADJUSTMENTS.md:181` 登记的「角色（左列角色行 +
    14 字段三组折叠卡）」条目——两处保留为历史，不再作为该屏的实现依据。

    **词汇归属（复用，不新增胶囊/徽标档位）**：角色类型＝可点击胶囊 `.chip` / `.chip.on`；
    人物关系类型＝状态胶囊 `.pill` + 语气档；徽标只用 `ok / warn / prog / empty`；保存态对齐既有
    四态（`saving / saved / dirty / failed`）；体检逐项行用**新类名 `.chk-row`**（名称＋结论一行、
    依据一行），不覆盖既有 `.chk-line` 作用域；体检第四个取值命名 `conflict`（渲染走 err 色；值名
    不与传输失败态 `err` 撞名），**不进世界页结论白名单**。原型内 `.chip/.pill` 的尺寸与现役
    `book.css/base.css` 略有出入——**以现役为准**（原型尺寸仅示意）。

    **状态语义登记**：第三态文案定为「内容有变 · 待重新确认」（不含「已确认」字样，守 §5 S-R2
    「已确认→ok 绿」硬规则）；**常态「草稿」不再挂 warn 徽标**（§5 S-R3：警示徽标禁止常态化），
    未确认改为中性档位/副标题表达。删除/合并走卡内 `.ops-panel` + **输入角色名解锁确认**（L3 语义
    与 §12 一致，但机制是内联面板而非 `DeleteConfirmModal`——差异在此登记）。

    **落点声明**：体检与三处补全的 AI 结果一律落卡片内 `.ai-sink`（右栏只放按钮），沿用
    intro-genre 的「结果落对应槽位」规则；回执沿用面板脚 `.receipt`（单行、最近一条、切卡清空）。

    **门禁范围**：本文件已加入 `design-vocab.mjs` 的 `strictGlobs`（严格文件 26→27，lint 通过）；
    顺手清理 3 条失效登记项（`Footer.tsx` / `GenreEditModal.tsx` / `CharacterCreateModal.tsx`，
    文件均已不存在）。类名映射表（原型 164 类 → 现役复用 / `.settings-v` 局部新增）随 5.1a 落
    `book.css` 时同批产出。稿纸列宽（232/244/236）不绑定实现，以现役 `.three-col` / `.subsplit`
    几何为准。演示种子为 9 卡 10 关系（非 43——43 是压测词表）。

    **已知边界**：原型 `save-state` 仅演示 `saving → saved` 两态；`dirty / failed` 的形态以
    `ChapterWorkspace` 的现役四态实现为准，parity 基线不覆盖（靠 e2e）。


19. **设定屏·角色 parity 首跑（character-settings-v2 tasks 6.2，2026-09-14）**

    `design-parity-book.spec.ts` 参数化 `PROTO_FILE`，新增 `settings-characters` 场景：
    原型侧隐藏稿头/窗体标题栏并归一化满幅（body margin/padding、win 描边），比对裁剪
    以 col-tree 左缘→col-ai 右缘为内容锚点（容器 padding 差不造成整体错位）；应用侧
    打桩 43 卡聚合/单卡/关系/gate/readiness(4 缺=3+角色已填 4/8)/settings-status。

    **首跑揪出并已修**：① 应用 `.sub-wrap` 纵排把人物卡挤到可视区外 → `.char-sub`
    双栏（236px 列表 + 卡）；② 卡片区块顺序 错（人物关系在认知内核前）→ 按原型改为
    基础档案→认知内核→人物关系；③ 左树徽标把"已填"冒充"已确认"（5.4 登记过的纠正
    只改了面板头没改树）→ 树也走 stale>confirmed>filled 三级；④ 列表聚合补 specs:149
    要求的 首次出场（chapter_characters×chapters×volumes 一次 GROUP BY 取最小阅读序）
    与更新时间，卡 meta/列表副标换真字段；⑤ 右栏 chars 分支缺失（四能力孤岛）→
    CharsAiRail 接线；⑥ 原型演示数据对齐现役：右栏头行文案、3/8→4/8、草稿→已填、
    三栏网格 232/244→280/236（以现役 shell 为准）、别名 join 口径、更新于改日期时间。

    **遗留（skip 断言的理由）**：两套独立实现的内部间距节奏仍有差——树行起点差
    ~23px、面板头差 ~7px、模型设定行宽差 8px、字体光栅差异；0.2% 阈值按同源 CSS
    校准，不适用于跨实现比对。基线三张图照常落 `docs/design-c/baselines/`，逐项
    对齐间距后把 skip 换回阈值断言。认知六层/关系区在首屏之外，靠 e2e 覆盖。

20. **伏笔设定改版（foreshadow-settings-v2，2026-09-15）**
    新增 `foreshadow-settings.html`（自 `drafts/ai-novel-c端-伏笔设定.html` v3 终稿收编，
    `data-od-id` 全量保留）。本稿取代 `book.html` 设定段登记的「伏笔（活跃/已收束/废弃三分组，
    9 类钩子+优先级）」旧口径（PR 4 #3，留作历史）；实现依据以本稿＋
    `openspec/changes/foreshadow-settings-v2/specs/foreshadow-settings` 契约为准。

    **类名映射表（.kv 家族作用域化，避让世界面板现役 .kv-row/book.css:694）**：
    `.kv`→`.hk-kv`、`.kv-row`→`.hk-kv-row`、`.kv-k`→`.hk-kv-k`、`.kv-static`→`.hk-kv-static`、
    `.kv-hint`→`.hk-kv-hint`（`.kv-row.span2` 语义并入 `.hk-kv-row.span2`）。台账两行条目
    `.hk-item/.hk-dot/.hk-b/.hk-name/.hk-meta` 与分组头 `.sub-group-label`（g-dot 三色）为
    settings-v 作用域新类；其余（.cap/.cap-row/.seg-note/.badge/.btn/.input/.textarea/.opt/
    .text-btn/.save-state/.sub-empty/.receipt-bar/.ai-sink/.chk-line/.rail-assist/.tree-*/.
    sec-label/.sl-tag/.panel-foot）全部现役复用，不新增第四种胶囊/徽标档位。

    **状态语言登记**：状态点三色 活跃=实心 warn／已收束=实心 ok／废弃=muted 描边——台账点、
    分组头点、卡面状态徽标（.sl-tag st-*）、状态切换控件全链同源；面板徽标五态：
    还没有伏笔=empty／N 条待收束=warn／已确认 · N 条待收束=done／全部收束=ok／
    内容有变 · 待重新确认=warn（优先级最高，文案不含「已确认」，守 §5 S-R2）。
    保存四态（saving/saved/dirty/failed）落面板脚 .save-state（mono 小字）；「存草稿」
    按钮对伏笔隐藏。data-aiact=h1-h4；**空态 AI 旁路（btn-empty-ai）＝「编辑区零 AI 按钮」
    的唯一登记例外**，随 aiState 门控矩阵走（免费可见＋锁定）。

    **词汇修正（相对 v3 稿面，有意的偏差）**：类型下拉中文标签以后端词表单源
    `settings/hooks_model.py` 镜像为准——悬念/威胁/承诺/线索/关系伏笔/能力伏笔/情绪钩/
    选择钩/渴望钩（稿面 谜团/关系/力量/情感/选择/欲望 为草稿期旧词）；demo 候选标签同步。

    **评审脚手架（非基线，实现对照与 parity 截图排除）**：doc-head 稿头、win-titlebar、
    appbar「客服/设置」演示按钮、modnav 页签、右下 toast 演示。转正补 modnav（对齐
    character-settings.html 先例）；demo 内两处 id（badgeLedger/abandonedNote）改名
    stateBadge/dropNote——避让 design:lint 裸 hex 正则（`#bad`/`#aba` 命中），语义不变。

    **门禁范围**：本文件已加入 `design-vocab.mjs` 的 `strictGlobs`（严格原型 5→6，lint 通过）。

21. **文风设定改版（style-settings-v2，2026-09-15）**
    新增 `style-settings.html`（自 `drafts/ai-novel-c端-文风设定.html` 终稿收编）。
    面板内两页签（文字文风／量化参数）＝**页签回归例外**（design-language §7 tabs
    语言，仅面板内层级，面板间导航仍走左树）——用户拍板，替代单页长滚动。

    **类名映射表（settings-v 作用域新类，落 book.css 本地段）**：页签
    `.ptabs/.ptab`（+`.ptab-pro` 小徽，视觉档同 plan-badge 缩小）；锚定块
    `.fblock/.fb-head/.fb-no/.hint` 与锚定链 `.anchor-chain/.ac-node/.ac-arrow/.ac-note`；
    基线 `.dims/.dims-meta/.bx-row/.bx-head/.bx-name/.bx-dims/.bx-vals/.bx-note/
    .lock-btn/.five-bar/.fb-legend`；明细 `.det-row/.dk/.dv2`；蒸馏 `.sample-box/
    .sample-row/.s-name/.s-cnt/.s-check/.sample-total/.dist-step/.ds-no/.ds-b/.ds-ok/
    .portrait/.pz-head/.pz-note/.pz-ask/.pz-act`；空态复用 sub-empty 家族。
    **共享化**：`.hk-sec-label/.hk-sl-tag` 提升为 `.settings-v .sec-label/.sl-tag`
    （hk-* 保留别名，HooksSettingForm 不改名）。**组件扩展（不新增词表）**：
    `Cfg` +sum 摘要位、`ListEditor` +上移/`x/y` 计数（`.li-cnt`）。
    **不入库**（稿内演示残留）：src-card 家族、genre-grid/g-chip、badge.done、
    badge.acc（页签 PRO 小徽用 .ptab-pro）。

    **状态语言登记**：页签徽标 文字文风=「题材默认」ok→「已自定义 · N 处」warn；
    量化=「未蒸馏」empty→「已蒸馏」acc；蒸馏三步完成=ok；锁定按钮 aria-pressed、
    五层条 aria-hidden。**data-od-id**：style-tabs/input-style-role/list-rules/
    list-craft/list-fewshots/field-*/chain-anchor/quant-*/lock-{row}/distill-*/
    author-portrait/btn-portrait-keep/btn-portrait-retry/sink-style-check。

    **门禁范围**：design-vocab.mjs strictGlobs 增补本文件（严格原型 6→7）。

---

22. **禁用词收编文风（banned-words-into-style，2026-09-16）**
    「禁用词句」独立面板退役，内容收编为文风卡硬约束区两个折叠组。三文件同批：

    **book.html**（settings 屏 parity 基线）：
    1. 设定左栏 `ITEMS` 去掉 `antiAI`（AI痕迹控制）项——内容菜单 8→7，
       末项变为伏笔；`DESCS` 同步摘除；「AI痕迹控制」措辞全清。
    2. 摘除 antiAI 面板渲染器与演示死数据（`FATIGUE_CATS`/`SET_ANTI`/`ticCards`）。
    3. 面板种子注释同步（空面板清单去 AI痕迹）。

    **style-settings.html**（文风卡基线）：
    4. 左栏示意 nav 去禁用词句项（与 book.html 同口径）。
    5. 硬约束区（②）后新增两个折叠组（Cfg，默认收起、组头 sum 常显「N 条」，
       设计语言高密度表单口径）：**禁用词**（词表 ≤100，模板按七类预填 37 条，
       `data-od-id="group-banned-words/list-banned-words"`）与**句式规则**
       （正则＋阈值＋严重度 ≤20 条，sub-block tics 形态，
       `data-od-id="group-tic-patterns/list-tic-patterns"`）；组头计数 `#bannedCount/
       #ticCount` 随增删同步。
    6. 文案改口：②硬约束 hint「通用的 AI 词句归『禁用词句』面板拦」→「归下方
       『禁用词』『句式规则』两组拦（同一处管体检）」；锚定体检 desc、蒸馏 ra-foot、
       lexicon note、AI 体检头/行 同步去面板指涉改组指涉。
    7. 设计注记补 ⑥（收编口径）；⑤ 历史注记不改写。

    **foreshadow-settings.html**：
    8. 左栏示意 nav 去禁用词句项；hookOkNote「确认即前进到『禁用词句』」→
       「确认后停留本格（已是最后一项）」；确认 toast 同步（伏笔成为末项）。

    **parity 影响**：settings CASE 只截左栏＋默认简介面板——左栏少一行即像素变化，
    基线需重录；文风卡新版面（两折叠组）不在现有 CASE 截图内，暂无新增 CASE
    （该卡交互多、折叠态多，等实现侧稳定后随 parity 重录一并评估）。
---

23. **书内行头归一（appbar-single-row，2026-09-16）**
    `book.html` 原双行头（appbar 48「logo＋返回我的小说＋账户」＋ novelbar 44
    「书名＋题材＋免费提示/PRO 徽＋升级钮」）并成**一行 48px**：logo（即返回入口，
    title「返回我的小说」，跳 list.html）｜书名｜题材胶囊｜**当前主线定位 bar-here**
    ｜账户胶囊。口径取自 `drafts/storyline.html`（写作工作台原型）顶栏段，用户拍板
    「行头归一以此为准」；省出一整条给正文。

    **砍掉的顶栏位**：「← 我的小说」返回链接（返回=点 logo）；免费提示 free-hint
    与「升级 PRO」钮（免费态标识收敛到账户胶囊档位徽「免费版」；升级入口仍在右栏
    locked 卡与本书偏好弹窗）。`applyPro()` 同步摘除 freeHint/proPill/btnUpgrade
    三处引用。

    **新增顶栏段 bar-here**：`bh-k 当前主线｜bh-rule｜bh-t 第 N 章＋题｜bh-prog
    卷序 · 已归档/总章＋prog-bar`。**v1 口径＝最新归档章为端点**（无归档落首章；
    空书留空槽），storyline.html 的拟定/待写 frontier 口径待主线状态机立项后切换。
    响应式三档随 storyline：≤1320px 藏题材、≤1180px 藏 bh-prog、≤920px 折行。

    **类名**：`.bar-here/.bh-k/.bh-rule/.bh-t(+.n)/.bh-prog/.bh-vol/.prog-bar`
    直接收编（storyline 同名），应用侧落 book.css 顶栏段并 `.bar-here` 前缀作用域；
    删 `.appbar .back`/`.novelbar`/`.free-hint`/`.pill-pro`（无其他使用点）。
    **data-od-id**：appbar-logo（原 back-to-list 退役）、current-position。

    **同步实现**：Navbar 书内变体退役（/novel/* 返回 null），合并头由
    NovelWorkspace 渲染（AcctMenu＋BookPrefsModal 随迁）；wb.volumes 即数据源。

24. **设定完成入口重设计（settings-done-entry，2026-09-16）**
    （编号沿革：本条与上方「书内行头归一」曾撞号 23，2026-09-16 按「先写者留号」后移为 24；
    `openspec/changes/archive/2026-09-16-settings-done-entry/` 内对 #23 的两处引用已同步改 #24。）
    新增 `settings-done-entry.html`（自 `drafts/ai-novel-c端-设定完成去写作.html` v2 合一版收编）。
    「设定 8/8」进度行在完成态升级为完成卡：`.settings-progress.done` 变体（ok-soft 底＋ok
    描边）＋ `.pb-check/.pb-badge/.done-btn/.done-foot` 词表；状态语言沿 §5 完成=ok 绿。
    **口径**：完成入口不再使用普通主按钮（长得和「保存」一样）；未完成态零像素变化。
    非基线演示元素：doc-head、win-titlebar、appbar/modnav、右下状态切换器与 toast。
    门禁范围：design-vocab.mjs strictGlobs 增补本文件。

25. **认知六层对齐理解层次（cog-logical-levels，2026-09-16）**
    认知区词表补两处**提示文案**（只读小字，无交互、无新形态）：
    ① 层头六问 hint `.cog-layer-hint`（他眼里的世界是什么样的？/ 他把自己当成谁？/
    他在乎什么？为什么做这些事？/ 他能做什么？怎么做到的？/ 遇到事，他会怎么做？/
    他身边有什么人、什么事？）；② s5 格位 hint——复用 base.css 既有 `.f-hint`（label 下
    一行小字：「他和这个世界到底是怎么回事？这条路走到头，他注定要面对什么？」）。
    词表双源：`character_model.py` ↔ `characterModel.ts` 的 `COG_LEVEL_HINTS`/
    `COG_FIELD_HINTS`（parity 用例对拍文案逐字）。
    **原型未同步本区**：认知六层在 `character-settings.html` 里位于首屏之外；角色屏 parity 用例
    （`design-parity-book.spec.ts` 的 `settings-characters` 条目）当前整体 skip（间距节奏待逐项
    对齐，见第 19 条）且截图裁剪只覆盖三栏首屏，认知区进不了像素基线。本批文案的覆盖＝实现侧
    vitest（层头渲染＋展开 s5 格断言）＋ e2e 文本断言（`settings-forms.spec.ts`
    「认知区提示」用例钉住层头 hint 与 `.cog-field .f-hint` 的 s5 原文）；故不加原型、不改基线。
    **口径**：一律大白话，「理解层次/NLP/上三层下三层/精神层/张力」等术语不上界面。

26. **顶栏「续写」＝回到上次退出前的进度（appbar-resume-session，2026-09-16）**
    用户拍板：bar-here 的「续写」不是跳队列末端开新章，而是**回到上次退出前的位置**
    （哪一章＋编辑器滚动位置）。设备本机 localStorage `pref.book.{pid}.last_write`
    （ref＋滚动比例＋ts；ProsePane 输入/滚动节流 1s 记录）；bar-here 主线端点随之
    **优先显示上次写到的章**，无记录回落「最新归档章」→ 首章。新增
    `.bh-tag/.bh-tag-live` 草稿徽（storyline .tag/.tag-live 同款收编改名，避让 cfg
    摘要 .tag）：端点章有正文未归档即显示「草稿」；「拟定」徽待主线状态机（自由
    写作模式无拟定态，该徽正确地不出现）。**data-od-id**：resume-cta。原型的队列
    门禁语义（拟定排队/末端开写）仍待状态机立项，本条不覆盖。

    **草稿徽语气登记**：取**中性**款（`.bh-tag-live` = fg 字色 + fg/38% 描边，非
    warn）——依 design-language §5 规则 **S-R3**「警示性的常态化徽标禁止（永久挂
    「草稿」warn 徽标会把警示日常化）」，bar-here 的「草稿」是恒显常态属性，故不上
    警示色；§5 令牌表「草稿 → warn」的映射适用于瞬时/非恒显状态位（如章节行
    dot-warn），两者不冲突。storyline 原型 `.tag-live` 同为中性款，收编一致。

27. **storyline.html 二三/四期行为整批登记（workbench-storyline-2-4，2026-09-17）**
    原型 storyline.html 为这批行为的唯一事实源（drafts 目录，未进原型基线扫描）；`book.html`
    基线不随批改动（新页签与弹窗属 storyline 范围）。逐项：
    ① **主线端点与排队门禁**：`GET /frontier`（首个未归档章；全归档→待写占位）；正文 PUT 与
    AI 写章对非 frontier/支线章返回 409，正文页就地只读横幅（复用既有只读家族文案）；bar-here
    主线口径由「最新归档章」切换为 frontier（上条第 26 项的回落链随之更新：会话→frontier→首章）。
    ② **回退与旧稿支线**：「操作」页签 `.revert-card`（data-od-id `revert-card`/`revert-btn`，
    不可逆二次确认）；被回退章 `ghost_of` 标记转支线只读（`.ghost-group`），派生数据按章序清除。
    ③ **角色关系页签**：storyline 同款确定性定距圆布图（`.relations-graph`，边标签「关系类型 ·
    立场」）＋文本清单兜底。
    ④ **文风本章影子**：「文风」页签（`.style-pane`/`.style-shadow`；**全档位**）——全书
    基线只读＋本章覆盖行手工增/改/还原（行内编辑＋添加行控件）＋AI 建议（PRO）；
    shadow 数据落 `chapters.style_shadow`（拍板③）。**档位口径 2026-09-17 拍板**：
    手工覆盖行免费（与全书文风三区同权），AI 建议归 PRO——原「免费占位」口径废止
    （spec 见 style-shadow-free-tier 归档，workbench 需求重写为「文风页签（全档位）」。
    ⑤ **剧情推演弹窗**（`.sim-*` 家族）：storyline sim modal 逐段复刻——按回合逐步展开、未定
    走法不能推进、「收进章纲」写「预期策略」（走法行=任一回合一拗→中途先接一次意外）；产物不
    落库。AI 失败回落原型同款确定性推演（弹窗永远可用）。
    ⑥ **提示词六来源**：「提示词」页签顶部 `.src-chips`＋`.psrc-list` 只读展示六处来源
    （chars/preview/未填标注），与写作组装链同源。
    ⑦ **章内「伏笔」页签**（第 8 个，原型 hooksHTML）：`.hooks-pane` 只读台账投影——
    汇总（N 条·M 悬置·本章埋/收）＋行（编号/描述/埋于第 N 章·题名/悬置｜已收｜已弃），
    本章埋下或回收的条目 `.hp-row.hit` 高亮；空态引导去「设定 · 伏笔」。
    ⑧ **右栏「AI 辅助」随页签面板**（原型 aiShell 各页签段）：`.rail-assist` 每页签
    引导语＋`.rail-stats` 统计卡＋`.rail-acts` 动作清单；~~未实现动作＝禁用＋「规划中」~~
    （用户拍板：先占位后续逐个补）——**该占位机制已退役**：补货批次全部完成（见 ⑫），
    动作清单不再有「规划中」，不可用一律 `disabled`；已实现动作：章纲（AI 起草/剧情推演）、
    正文（续写/润色/扩写沿用原工具卡，仅正文页签呈现）；文风调参等页签内已有动作不重复。
    ⑨ **重写这一章**（chapter-rewrite，原型 readActionsHTML/applyRewrite/m-ch-confirm）：
    「操作」页签 `.revert-card` 同款卡（data-od-id rewrite-card/rewrite-btn，仅有正文
    且非支线渲染）→ `.rw-list` 三行影响面确认弹窗（旧稿/后续/设定）→ 确认即事务：
    旧稿内容寻址快照入支线（`.ghost-row` 分组，ref=`{ref}-r{8hex}`）＋归档章解锁；
    下游章挂 `.tag-stale` 虚线中性角标（§5 常态徽标禁警示色；避让 cfg 摘要 `.tag`，
    data-testid=ch-stale），三面呈现（树行/设定投影 `ch-stale-note`/右栏操作统计
    `下游挂着旧设定 N 章`）；本章保存成功即刷树消角标。
    ⑩ **归档收尾计划预览＋关系页签按章投影**（原型 archivePlanHTML/relsHTML）：
    归档弹窗 `.arch-plan`（PRO 五件事＋「未确认不参与后续提示词」；免费档说明无
    提案）；「角色关系」页签本章边高亮（accent 加粗）＋行内「· 本章」标注、来源列
    （第 N 章·题名／开书设定·全书统一）与状态列（开书设定/随剧情演变/基于旧设定）、
    图下「还没连线」孤立点行。
    ⑪ **右栏「操作」页签两项动作不设入口（2026-09-17 设计修正）**：原型
    「生成本章变更摘要／生成下一章建议」的产物在原型里就地显示于 AI 面板结果卡；
    C端 右栏无结果区，且与既有消费面重复——变更摘要＝归档 AI 摘要（Archive.summary
    ＋ai_summary 开关）＋收尾提案（设定变化/关系/伏笔）＋设定页签「本章变化」；
    下一章建议＝下一章章纲的 AI 起草（以主线/前情/设定为输入）。故两项从占位清单
    撤销，不再列入补货批次。
    ⑫ **右栏检测/精修族落地＋三项重复动作撤销（2026-09-17 补货批次）**：⑧ 的占位清单
    按页签逐个补实现——检测族（六类 ai-check：`POST …/ai-check {kind}` 就地弹窗，finding
    列表/空态/重试，`data-testid=ai-check-list|ai-check-empty`）＝章纲「与卷纲冲突检测」、
    文风「文风一致性检查」「标记偏离段落」、关系「关系冲突检测」「建议补边」、伏笔
    「伏笔冲突检测」；精修族（`POST …/write/prompt/refine {mode}` 提案制弹窗，采纳走既有
    提示词保存链 `PUT …/prompts/write`，`data-testid=refine-preview|refine-adopt`）＝提示词
    「补全负向约束」「精简提示词」；章纲「补全缺失字段」＝`POST …/outline/fill-gaps`（AI
    产物回填章纲表单，落库走既有保存链），并在面板补 ⑧ 曾缺的「还缺」清单（原型
    `aiList('还缺')`）。**撤三个重复动作**（各与既有消费面同产出，同 ⑪ 口径）：
    「重新组装提示词」＝提示词页签内的「AI 润色」（组装＋落库同一动作，且粗组稿本就每次
    重算）；「本章关系变化检测」＝「操作」页签 reconcile 关系收尾（识别角色与物品变化＋
    待确认行）；「建议本章回收」＝reconcile 伏笔收尾的「收束」提案。产物一律不落库
    （检测/精修皆为提案制或表单承接）。同批把本原型内联的伏笔类型词表 `HOOK_TYPES`
    由草稿期旧词（谜团/关系/力量/情感/选择/欲望）校正为应用侧单源标签
    （悬念/威胁/承诺/线索/关系伏笔/能力伏笔/情绪钩/选择钩/渴望钩，见
    `client/backend/settings/hooks_model.py` 镜像）。
    **门控**：①-③ 免费可用；④ 影子手工编辑全档位、AI 建议 PRO（2026-09-17 拍板定案）、⑤ AI 归 PRO。
    **测试覆盖**：后端 pytest（frontier/ghost/style_shadow/plot_sim/prompt_sources）＋前端 vitest
    ＋e2e（plot-sim.spec.ts 等）；无原型像素基线（storyline 未收编严格扫描）。

---

## preview.html（阅读预览三栏，c-preview-reader，2026-09-17）

设计源：`docs/design-c/drafts/preview.html`（2026-09-17 设计侧会话产出）收编为本屏基线。
**原型即基线：本文件入库，baselines/ 比对 PNG 为本地产物不入库。**

只动 `preview.html`（新屏基线）：

1. **预览独立成屏，book.html `#viewPreview` 两栏段下线**
   原 book.html 预览 = 左树 + 只读正文两栏；本屏起预览为三栏阅读器
   （全书目录 / 阅读 / 配置与概览）。book.html 的 `#viewPreview` 段与其
   parity preview 场景迁移至本屏（design-parity-preview.spec.ts）。

2. **目录行状态：章纲三态 dot → 成稿状态标签（.pill 家族）**
   通读场景只需要成稿状态（拟定/草稿/已归档），章纲缺口细节归写作视图。
   设计稿自造的 `.tag/.tag.live/.tag.wip` 收敛为 `.pill` 家族
   （拟定=pill-faint、草稿=pill-accent、已归档=默认中性），第四态
   「待写」随产品状态机移除。**已归档优先**：archived 章无论有无正文一律已归档。

3. **章节行序号列（阿拉伯 mono `.no`）移除，单列 nodeLabel 全标签**
   产品序号单源 `nodeTitle.ts`（「第三章 · 静默带」，全局章号中文数字）；
   设计稿「第3章 + 标题」双列与单源口径冲突，按产品口径合并为一列。

4. **卷头拼串 bug 修正**：设计稿 `'第 '+v.name` 会渲染成「第 第一卷 · 星海初航」；
   收编稿改为 `<b>{卷全标签}</b> · {N} 章`。

5. **阅读主题补 `--pv-bg` 消费规则**
   设计稿三个主题类只定义 `--pv-bg/--pv-fg/--pv-muted` 变量、无任何规则消费
   `--pv-bg`（夜间档浅底浅字不可读）。收编稿 `.pv-prose-wrap` 补
   `background: var(--pv-bg); color: var(--pv-fg)`。护眼/夜间的 oklch 字面量
   为登记的 token 化例外（与设计稿逐字一致，不新开全站 token）。

6. **阅读配置持久化（新增）**：设计稿只持久化选中章；产品四轴（字号/字体/行距/主题）
   书级持久化（`pref.book.{pid}.read.*`），原型以 `ainovel.reading.v1` 演示同语义。

7. **下载成稿卡与弹层不在本屏基线**（归属 c-manuscript-download）
   设计稿右栏「导出成稿…」卡与导出弹层随该 change 修订后
   （文案「下载成稿」、PDF 项移除）再落本屏基线；本屏右栏只含
   全书概览 + 四组阅读配置。术语拍板：读者成稿动作 =「下载」，
   系统数据资产 =「备份/恢复」。

8. **token 映射（不新开）**：设计稿的 `--accent-ink`→`--accent-strong`、
   `--hl`→`--fg-soft`、`--faint`→就地 `color-mix`、`--radius-sm/pill`→
   `--radius`/999px。左栏宽沿用 `--col-left`（280px）不用设计稿 250px。

9. **初始章 = 首章**：设计稿默认选中「最后一章有正文的」；产品语义 =
   写作视图当前章（initialRef，ADJUSTMENTS #13 本地态口径），parity 态即首章。

10. **翻页控件例外登记**：阅读区「上一章 / 下一章」为翻页控件，
    非动词按钮词（design-language §13 惯例例外，与分页器同族）。

11. **壳层逐字同 book.html**（appbar/modnav/update-strip/tokens，
    `--radius-lg:14px`），种子数据（星海拾遗 3 卷 17 章）为演示数据，
    与 design-parity-preview stub 逐字段对齐。

---

## preview.html 下载弹层修订（c-manuscript-download，2026-09-17）

在 `preview.html`（c-preview-reader 收编稿）上做本 change 的原型修订：

1. **右栏「下载成稿」入口进基线**：设计稿「导出成稿…」按术语拍板改名「下载成稿…」
   （读者成稿动作 =「下载」；系统数据资产 =「备份/恢复」，本原型不再出现「导出」字样）。
2. **PDF 项移除（缓办拍板）**：首版格式 = Markdown / 纯文本 / Word 三项，PDF 不出现
   也不以禁用项占位；PDF 待阅读排版渲染管线另立版本后回补。
3. **重开弹层读回已完成态**：设计稿 `exOpen` 把 done 重置回 form；产品语义 =
   进行中关闭弹层为「后台运行」，重开可读到完成态与产出文件清单（spec 口径），按 spec 修正。
4. **弹窗底座**：原型内联 `.modal/.sheet` 简化底座仅作演示；实现走 `Modal` 组件
   （wbStyle 版式），像素基线只锁右栏入口卡与右栏区，弹层打开态不在基线场景内。
5. **实现侧新增词汇**：`.ex-fmt`（格式勾选行，role=checkbox 语义）/`.ex-path`（位置行）/
   `.ex-steps`（进度清单，等待/下载中/完成/失败四态，ok/err 语气字）/
   `.ex-done`（完成块）/`.ex-bar`（进度条）/`.dl-need-desktop`（无壳降级提示）。
6. **账号菜单备份项提示**同步收紧：`list.html` / `book.html` 同款文案
   「选择文件夹导出」→「选择文件夹保存」（术语分离，同批落实现与两份基线原型）。
7. **完成态补「再次下载」出口**（2026-09-18，#414 双路评审登记的遗留 P2）：弹层挂书工作台
   壳层常驻、`phase` 不随 `open` 复位（第 3 条要求重开读回完成态），完成态原本只有
   「打开文件夹」→ 用户一次成功后发不起第二次，只能切回书架再进书。原型完成态 footer
   由「完成 + 打开文件夹」改为「再次下载 + 打开文件夹」（后者为主按钮），点击回表单并沿用
   目录/文件名/格式；「完成」不再单独出按钮（X/Esc/遮罩关闭口径不变）。

---

## style-settings.html 粘贴样本修订（c-style-paste-distill，2026-09-18）

蒸馏样本补第三路「直接粘贴文本」：量化空态主入口改为粘贴弹窗，确认卡补落卡基线预览。
本稿在 c-preview-reader 收编稿（style-settings-v2 终态）上做增量修订：

1. **量化空态改双入口**：原「去蒸馏我的文风」单按钮改为「粘贴文本蒸馏」（主，直开
   粘贴弹窗）＋「从文件/章节选样本」（次，进原样本选择页，沿用 `btn-open-distill`
   行为与 id——存量 e2e 按此断言）。粘贴成为第一入口：新书两路样本皆空时原入口是死路。
2. **样本选择页加粘贴入口**：样本框顶部加「直接粘贴文本」text-btn（`btn-open-paste`），
   与勾选两路并存，同一蒸馏管线。
3. **粘贴弹窗层**：词表逐字同 preview.html 弹窗底座（`.modal/.backdrop/.sheet`，宽
   560）；大 textarea＋实时去空白字数＋区间状态提示（不足报还差多少字／超限劝挑代表
   性段落，warn 语气；区间内 ok；区间外禁用提交）；不做硬截断——超限由提示＋禁用兜住。
   **打开态不入 parity 基线场景**；且 style-settings 屏本无像素 parity CASE（parity
   仅 list 屏三场景），门禁影响面＝design-lint 严格名单扫描（禁裸 hex/emoji）。
4. **确认卡补「落卡基线预览」**：作者画像之下、确认按钮之上，展示将要落卡的六行基线
   （行名＋「约 X（±容差%）」，与落卡后 `quant-baseline` 同构只读）；**锁定行如实显示
   将保留的上一版值并带「保留上一版」badge（empty 中性档）**——预览与落卡逐行一致，
   宁如实告知锁定行不更新，不做场景豁免。demo 数据：rhythm 行锁定保留 v2（52/22/16/7/3），
   其余行取新蒸值。
5. **确认卡补「取消，稍后再说」ghost**：原确认卡只有落卡/再学一次两出口，旧画像挂起时
   用户被锁死（粘贴成第一入口后「换样本重来」诉求变多）；新增第三出口＝收起面板保留
   draft，重进蒸馏可恢复确认卡。
6. **右栏蒸馏行 desc 补第三路**：「输入：novel-samples 或已归档章节」→「输入：粘贴文本、
   novel-samples 或已归档章节」（实现侧 `SettingsView.tsx` 同批改）。
7. **弹窗与字数为演示逻辑**：原型内联 JS 只做字数统计（码点口径）与区间提示演示；实现
   走 `Modal` 组件（wbStyle 版式）＋`StylePasteModal.tsx`，后端强校验为权威口径。

---

## storyline.html 卷视图整页落地（c-volume-view-storyline，2026-09-19）

设计源：`docs/design-c/drafts/storyline.html` 卷视图段（`volumeEditorHTML` 头部＋四页签
「卷纲｜本卷章节｜角色关系｜伏笔」、`volOutlineHTML` 两态卷纲、`volChaptersHTML` 本卷章节
台账、卷域投影 `relsHTML(0, order, false)`/`hooksHTML(0, order)`、右栏 `aiVolHTML`），
本稿入库为该屏事实源（同 #27 口径：drafts 目录、不入像素 parity 基线）。逐项偏差：

1. **章数目标编辑态保留可编辑输入**：原型编辑表单无此输入（total 恒承旧值，字段将永为
   「不设」），产品保留输入框；布局沿 c-workbench-outline-fixes ② 口径——标签单行、提示
   「1-9999，留空为不设」移输入框下方小字。
2. **卷域 AI 动作清单暂缺**：原型 `aiVolHTML` 四页签均渲染动作清单，本 change 右栏只落
   引导语＋统计卡，不渲染动作、无「规划中」占位（卷域动作需新端点，另行立项）。**原型该段
   领先于实现，勿按原型补卡**。
3. **装配全空返回空串**：原型 `volOutlineText` 全空返回占位符「（卷纲未填）」；产品返回
   空串以维持 prompt-sources「未填＝chars 0/empty=true」既有断言，占位语义由来源投影的
   未填标注承担。
4. **结构模板字面沿产品单源**：原型「起承转結」vs 产品枚举「起承転結」——沿产品单源不改字面。
5. **章工作台「信息差对齐」块退役**：该块（ChapterWorkspace 顶部只读块）消费本 change 退役的
   `info_gap_start/end` 与 `chapter_plans`，随字段换代整体退役（ADJUSTMENTS #14 的 parity
   gapless 桩同步处置）。
6. **book.html 卷纲面板段过时**：storyline 卷视图为其事实源；book 屏 parity 的 `volume`
   用例与 `book.volume.*.png` 基线下线（事实源转移登记）；如未来重录需先换 book.html 该段。
7. **卷域投影截至本卷末**：按原型 `relsHTML(0, order, false)`/`hooksHTML(0, order)` 截断语义
   实现；**伏笔归类标注（本卷埋下/本卷回收/跨卷悬置）与关系图例「截止本卷末」说明为原型外
   新增**（原型仅右栏统计，无页签内标注）。
8. **本机库首启留档重置＋备份 N-1 读窗/演练豁免**：无用户口径，schema 换代走既有留档
   doctrine（不做旧字段映射/迁移）；format_version 升 4，v0-v3 包卷纲段不承诺恢复；
   破坏性版本 N-1 恢复演练对本版豁免，验收＝留档断言＋新格式自身八层 roundtrip。
9. **待写口径取 frontier**：原型 `pendingInfo` 待写＝首个拟定章＋末端占位；产品取「首个未
   归档章（含草稿）」与排队门禁/写章 409 同源（非 frontier 章不可写，指向拟定章会误导）。
10. **卷名编辑入口移入卷纲编辑表单**：原型 `v-name` 即如此；树上铅笔改名维持（两入口同写
    一列，不冲突）。
11. **标准正文随批登记**：`docs/ux/design-language.html` 的 SubTable 范式示例（卷纲四子表）
    随字段换代失去实体——示例待标准正文下一版更新为「行集（登场人物/剧情节点）＋一行一条」
    口径；本 change 不改标准正文。
12. **右栏统计卡窄列折行修正（上线后实测）**：`.rail-stats` 两列网格在右栏实宽下标签折行
    （「章数目标」折成「章数目／标」，与 QA ② 同款观感；playwright 实测标签高 38.75px＝两行）
    ——`.k/.v` 补 `white-space: nowrap`＋`li` 加 `align-items: baseline`（book.css 业务层；
    该族为章/卷模式共用，章模式同宽度下同样受益）。原型右栏较宽不出现此象，属实现宽度差。
    另实测四页签 centerY 全等（179.5），胶囊「下沉」为底色＋字重视觉错觉，不修。
13. **中栏/右栏视觉语言整体对齐 storyline（用户 09-19 验收指出卷/章布局均不一致）**：初版
    实施错在「映射到 app 现役组件族」（白卡片＋折叠卡＋胶囊页签），与原型编辑器的平面
    编辑语言不符。本次整体换肤（类名保留、视觉替换，e2e 选择器零破坏）：中栏去卡片
    （col-panel/panel 画布化）、头部改 e-head（kicker＋display 大标题＋tag 徽章 meta，章视图
    补 kicker=卷全标签＋状态/字数徽章）、页签改下划线式（.chtab 选中绿字＋2px 底线，计数徽标
    缩为 mono 小字）、分组改 cfgset 语言（＋/－ 标记＋分隔线，.cfg 类名保留）、卷纲查看态
    fro 行式字段/fgrid/ledger 台账（lrow·lname·lstate）/node·stg 节点/pos-line em-b 结构/
    flist 圆点列表；右栏改 aiShell 语言（AI 助手＋PRO 徽章＋当前页签 chip＋白卡 2×2 统计
    ［.rail-stats 类名保留重绘］＋ai-foot 免费版说明；章模式同头）。**app 保留项（原型未画）**：
    editor-toolbar 字号/行距/专注/版本历史/归档控件降为工具条右对齐保留，专注模式隐藏规则
    随 .col-ai 新样式补特异性。editor 皮肤其余页签（OgPane 表单等）经 .cfg 作用域重绘自动对齐。
14. **编辑表单统一（同批续）**：卷纲编辑态初版残留旧 .field/.tpl-row/.sub-row 结构，与章纲
    编辑（olFormHTML）不一致——原型两编辑态本就是同一套语言。统一：卷名/结构模板入
    .fgrid、章数目标独立 fro（提示下移，沿偏差①）、主旨/剧情三字段/伏笔两块改 fro（mono
    标签＋req/em）；登场人物/剧情节点行改 rowx（序号＋cols.c3/.cn＋xbtn）、添加改 edit-bar
    （＋ 加一行人物／＋ 加一个节点）；章纲 OgPane 等 .field 经作用域 CSS 就地获得 fro 语言
    （结构不动）；控件补 aria-label（em 替换 label 后可访问名保持）。

---

## list.html 书架屏换代：四态＋完本链路（c-works-finish-flow，2026-09-19）

设计源：`docs/design-c/drafts/works.html`（2026-09-17）晋级为 `prototypes/list.html` 基线
换代（books/empty/quota 场景数据扩四态、新增 finish 弹窗场景；drafts 原样留存）。原型并入
`.b.ready`（accent 底待完本徽标）、`.foot-acts`（回看＋完本动作组）、`fin-*` 完本清单弹窗
家族、待完本提示条（`#readySlot`）；SEED_BOOKS 与 parity PROTO_BOOKS 同步四态
（写作中/待完本/设定中/已完结）。逐项偏差：

1. **「已归档」标签退役、`done` 语义更名已完结**：全归档未完结＝`ready` 待完本（原型
   works.html 口径）；完结需要完本动作落库（`novels.finished_at`＋finish/reopen 端点）。
2. **「全书收尾后台跑」文案对齐现实**：书级收尾后台任务不建（另行立项）——完结 toast 与
   弹窗③行改为「归档收尾提案可在书的『操作』页逐条确认」（章级 archive-reconcile 既有
   机制）；原型 works.html 的后台叙事不照搬。
3. **伏笔「留白」勾选不落库**：弹窗内 useState 辅助确认（重开重置），SHALL NOT 写伏笔表
   （「故意留白≠弃坑」的持久语义待书级收尾专项定夺）；落库后的行级形态（fin-hook.on）
   原型已备，实现侧后续启用零视觉差。parity finish 场景按空 hooks（第二行 ok 形态）采样。
4. **⋯ 菜单保留＋已完结书补「完本信息 · 撤完本」入口**：原型无卡片菜单也无撤完本入口
   （演示稿程序可达）——产品保留重命名/删除菜单，并为已完结书加弹窗入口（应用侧扩展，
   不入 parity 图，沿本簿既有口径）。
5. **待完本提示条「知道了」＝会话内按书记忆**：不落 localStorage——提示条语义是「当期可
   办的事」，持久关闭会错过后续第二本待完本；完结或关闭后顺延提示下一条（排序最前）。
6. **卡片排序仍按 updated_at 倒排**：原型 SEED 顺序为演示摆位；产品排序不变，parity 注入
   数据按排序结论摆位（写作中 2 小时前→待完本 昨天→设定中 昨天→已完结 3 天前）。
7. **待完本卡本体点击落写作（不落预览）**：预览由页脚「回看/查看」显式进入（一次性
   location state 落点覆盖，认领即清防刷新重放）；与「卡片标签与落点同结论」口径一致。
8. **Banner 群（权益/试用/满额）不入 parity 图**：quota 场景只比额度墙＋锁卡（既有口径
   延续）；待完本提示条**入图**（books/finish 场景，原型已建模）。
9. **更新提示条文案沿 stub 字面**：list.html 的 update-strip 保留「发现新版本 v0.13（当前
   v0.11）·提升章纲 AI 起草的稳定性」（stubUpdateNotice 同文案打桩，既有 #15 口径）；
   works.html 草稿里的 v0.19 文案为演示字面，不采用。
10. **完本弹窗伏笔行数据源**：`hooksApi.list` 过滤 active＋卷章树换算「第 N 章埋下」（原型
    SEED 的 `from: N` 字面量在产品里由 introduced_chapter_id→章号映射得出，映射缺失显示
    「埋下章未定」）。
11. **lint 存量不随批**：`design:lint` 的严格范围违规（preview.html / AcctMenu.tsx 裸 hex）
    为 main 存量（本 change 前已红），不随批处置、不阻断本换代（parity 四场景全绿）。

---

## login.html 登录屏立卷（c-loginless-data-exit，2026-09-19）

**补历史欠账＋新增建模**：登录屏此前从未有原型基线（LoginPage.tsx 无基线直跑），本稿收编
现状 auth-card 形态并新增 UpgradeGate 两场景与免登备份入口（2026-09-19 事故直接对策）。

1. **s1 常规登录**为现状收编（parity 首立以 s1 为界）；新增常驻「不登录也能备份作品」
   text-btn（数据出口不设墙——任何登录态可备份）。
2. **升级卡两场景分档**（s2 需要更新/s3 暂时无法登录）：首答句「你的作品都在这台电脑上」
   ＋可核对计数为情绪主角；主按钮=去下载新版/重试登录，「先备份作品」恒 secondary
   （恐慌由证据化解，不由按钮排序放大）；「版本过旧」全站禁用（challenge 缺失是模糊信号，
   禁止断言客户端版本——事故文案误导根因修正）；s2 空库变体文案行一并立卷。
3. **s4 免登备份弹窗**借 backup-restore 屏 .bk-* 家族口径：无配置开关（服务端强制
   include_config=false，UI 只留静态说明「登录后可一并备份」）；step-tag/zip 预览/
   pick-row 与屏 2 同构，弹窗后三步（进度/完成/失败）复用该屏不另立段。
4. 实现侧 LoginForm 语言不引入工作台 storyline 词汇（e-head/cfgset 等）——登录页非
   工作台语境，防语言越界。

---

## 整书拆纲原型：不走 parity 基线（c-volume-plan-ai，2026-09-20）

`docs/design-c/drafts/ai-novel-c端-整书拆纲.html`（六态可点原型，44 个 data-od-id）为
**交互定稿原型**，本 change 明确**不纳入像素 parity 基线**，理由：

1. 规划台是**弹窗式聚焦页**（Modal 家族），parity 截图工具以整页为界，弹窗态无整页
   基线可比；且生成进度分「弹窗内进度／回填进度」两段，非静态版式。
2. 右栏三态（验证面板／空书规划入口／接着往下规划＋卷的验证）与数据强相关（体检报告、
   分卷依据缺口），stub 数据会双份维护，收益低于组件测试（volumePlan.test.tsx 已盖
   三态与报告渲染）。
3. 原型中栏「起手卡／落点卡」文案在评审中改为作家口径（本书怎么开始？／开始写第一章？），
   实现以 spec 为准、原型不再回改——按「原型=定稿输入，spec=权威字面」口径处理。

设计门禁：`design:lint` 通过（新增 pv-* 类不触严格范围）；本 change 无 parity 场景新增。
5. **（09-21 追加）弹窗壳与按钮类映射**：弹窗用产品 Modal 封装（.mcard.wb-style，680 宽）而非
   原型 .modal/.sheet——C端 弹窗纪律（portal 到 body、防 daisyUI 事故）；内部件类名逐件对齐原型
   （plan-anchor/pa-*、cfgset、dep-row、plan-label、cand 族、genbox/ex-steps、rp-族、plan-foot）。
   原型 `.btn-accent` 映射产品 `.btn-primary`（产品无 accent 档）。portal 弹窗脱离 .wb 作用域，
   表单控件样式在 base.css `.mcard.wb-style` 补一份（与 .wb 同源）。
6. **（09-21 追加）体检报告不带「让 AI 改」按钮**：原型 warn 行带 sc-fix，产品按 spec 口径
   「体检只给判断与定位、不代笔」省略；报告行渲染对齐原型 rp-row（状态点＋结论＋evidence）。
7. **（09-21 追加）卷数行**：原型首卷锚点静态「大约 4 卷」；产品在首次「给我 3 套方案」后才带回
   volume_estimate（明示假设），之前显示引导占位。进场锚点走后端 plan-anchor 单源（事实优先）。

## 版权行加经营主体（© 主体口径统一，2026-09-21）

法定主体「星纬（海口）投资有限公司」进版权行：brand/brand.json 新增 `company` 键
（经营主体单源），两端版权行派生改为「©年 + 主体 + 品牌」——S端 `brandCopyright()`
= ©年+主体+组合名、C端 `copyrightLine` = ©年+主体+name（各自形状不变，仅前置主体）。
Windows 发布者同批对齐（build.spec 读同一 company 键烘版本资源；installer.iss 的
MyAppPublisher 是 Inno 读不了 JSON 的唯一手写字面量副本）。原型同步 6 处 © 行：
list/book/model-config/preview 状态条＋backup-restore pagefoot（旧版式）＋home 落地
页脚；index.html 的「© 爱小说 · 界面重设计 v2」是设计稿 meta 落款、非产品 UI，不改。
对应 e2e 断言同批钉住主体名（statusbar.spec / landing.spec）。

---

## c-volume-antagonist 原型先行（2026-09-21 二稿：五问页重构，旧结构丢弃）

用户审稿指出首版是「旧弹窗＋贴字段」——病根：卷名打头（违背「卷名最后起」）、章数混进创作
问题、五问散在卷纲而非问的时候就在。二稿按「一卷的规划＝回答五个问题」重构：

1. **draft：规划台重做为五问页**（`#plan-desk` 整段重写）——五问依次为 fro 段（序号 qno 高亮）：
   ①讲什么（可空，下挂「没想法？让 AI 给 3 套方案」）②主要冲突 ③这一卷的坎（类型＋一句话，
   新面孔即时提示建卡）④这一卷有哪些角色（cast-row 行集：名字＋作用，可增删、可加新人）
   ⑤卷末收在哪里。底部两动作：**「让 AI 铺完剩下的问题」**（主，PRO——作家答过的它不改，
   只铺空着的；全空＝按设定自由推）与**「直接创建这一卷」**（次，免费——答多少建多少）。
   卷名与章数不在此页（卷名最后起；章数进卷纲）。
2. **draft：入口统一**——手动「＋ 新增一卷」（起手卡/左栏/顶栏三处）与 AI「规划第N卷」打开
   **同一个五问规划台**；独立「添加卷」弹窗（av-modal）**删除**；manual-vol→openPlan。
3. **draft：pick 选方案＝五问全预填**（spine/conflict/ant 拆类型与句/cast/ending）后自动展开；
   生成完成态清单与作家在 Q4 已填行合并去重（AI 只补缺）；genbox 依据文案四态
   （选的方案/你写的那句/你的全书设定）。VOL2 演示数据补 ant/cast（难题型＋两角色）。
4. **book.html：添加卷弹窗按五问序重排**——五问在前（新增第 4 问「这一卷有哪些角色」
   textarea 一行一个），卷名与初始章数降级到底部虚线区（vol-tail 两列；卷名可空兜底
   「第N卷」，label 注「最后起」）；confirm 卷名兜底＋存 cast。原「卷名必填打头＋章数平铺」
   的旧序废弃。
5. 保留项：锚点材料块、分卷依据台账、七条规则、plan-foot（先不规划/关掉/回填）、
   落点卡概要行、回填 11 段序、体检对抗物判据条——均沿用首版已落的形态。
6. **draft：付费＝三选一抽卡弹窗（roguelike 式，用户 09-21 终拍板）**——点右侧「规划第N卷」
   直接弹 **#pick-modal**（940 宽）：**三卡横排**（pick-grid 三列，窄屏纵排），每卡＝五个问题的
   完整答案且三卡互异——只摆对后续章纲/正文生成有帮助的字段：主要冲突／这一卷的坎（类型+是谁）／
   角色（谁登场·作用）／卷末，卡头=侧重轴 pill＋走向大字。点卡选中（描边高亮）→「确认这一套，
   成卷 →」→ 1.2s 铺 → 弹窗关、卷纲直接落库（demo：卷名/章数取 AI 建议、角色进登场人物行集）
   → 落点卡承接。**没有中间编辑步骤**——想改进卷纲再改。底部「↻ 都不满意？换 3 套」重抽
   （PLANS_ALT 首卷备选组，实现侧重调 options 换温度）＋「自己答五个问题」出口（切五问页）。
   免费打开无抽卡、直接五问手写页；规划台内嵌的纵列方案卡退役（plansHTML 置空，三卡前移弹窗）。
7. **draft：卷页布局随字段瘦身重设计（四问一页纸）**——查看态撤全部折叠块（cfgset）：
   进场（只读）→ 四问四行（qno 编号：1 讲什么／2 主要冲突／3 这一位的坎／4 卷末收在哪里，
   与抽卡卡同骨架——卡上选的答案翻开卷就是这四行）→ 两列小区（角色聚合只读｜伏笔与披露
   摘要）→ 留到写的时候 → 进度线 → 排第一章。编辑态同骨架同序（四问编号段标＋卷名/章数＋
   聚合角色＋伏笔）；FORM_BLOCKS 按问序重排。旧「卷基础信息/本卷剧情」分组容器退役。
8. 实现侧（apply 批次）对应：AddVolumeModal 与规划台 VolumePlanModal 合并为四问版式
   （或共用五问区块组件）；付费默认首屏自动调 options（抽卡），免费为空白五问；
   `design:check` 在实现跟上前**预期红**（基线弹窗已五问化）。

复用纪律：新类仅 qno/vol-tail（序号色与两列布局）；五问复用 fro/em/note，行集复用
cast-row，坎行复用 hurdle-row；色彩与组件零新形态。
## c-volume-antagonist 原型先行（2026-09-21，五处新形态）

### 终版落地核对（c-volume-antagonist apply，2026-09-21）

设计与实现逐条对齐（本段是**终态**，与上面二稿条目冲突处以本段为准）：

1. **四问（不是五问）**：`这一卷有哪些角色` 一问**退役**——角色是「写出来的，不是规划出来的」；
   卷页角色改成**聚合只读**（卷下各章章纲 characters 合集＋主角置顶＋坎命中标反派）。
   规划台/抽卡卡/卷页三处同骨架：①讲什么 ②主要冲突 ③这一卷的坎（类型＋一句话）④卷末收在哪里。
2. **抽卡弹窗（付费默认）**：`PickCardsModal` 940 宽三卡横排，卡面＝四问答案＋侧重轴 pill；
   点卡选中 →「确认这一套，成卷 →」→ expand 落库 → 落点卡承接；「↻ 都不满意？换 3 套」重抽；
   「自己答四个问题」切四问页（已答保留）；写请求发出前 Esc/背景＝取消不落库（token 守卫）。
   原型三卡里的「角色」行不渲染（随角色一问退役）。
3. **四问手写页（免费默认）**：`VolumePlanModal` 四问＋「让 AI 铺完剩下的问题」（PRO，答过的不改）
   ＋「直接创建这一卷」（免费，答多少建多少）；卷名兜底「第N卷」、章数不在本页。
4. **卷页四问一页纸**：查看态无折叠块（进场→四问四行→角色聚合→伏笔指引→节点有值才显→留到写
   →进度线）；编辑态同序（四问编号＋卷名/章数＋聚合只读＋节点）。旧「卷基础信息/本卷剧情」
   分组容器、结构模板、整体目标、埋设/揭露 textarea 全部退役。
5. **伏笔归台账**：卷页不再手写伏笔——只留一行指引「住在台账里，切「伏笔」页签看与办」；
   规划台产出的伏笔建议经 `POST /hooks/batch` 入册（服务端 difflib≥0.6 查重，重复给对齐编号）。
6. **AddVolumeModal 退役**：组件已删（`workbench/modals.tsx`）；三处空书入口＋树头「＋」统一接
   规划流（按档分流：付费抽卡／免费四问页）；「初始章数」字段随之退役（落点卡「排第一章」逐章排）。
7. **退役字段**：`template_name/plan_line/goal/volume_cast_members 行集/plants/reveals` 停读停写；
   PUT 带这些键 **422 拒收**；GET 不回；旧卷 `goal` 由服务端并进 `ending` 尾句显示（不丢内容）。
   列/表的物理清理另立项（todo 已登记，属破坏性 schema 变更）。
8. **design:check**：book.html 的添加卷弹窗段与实现同批改到四问版式；parity CASES 不含该弹窗与
   卷纲屏（卷屏事实源早已转 storyline.html），故 parity 不受影响；design:lint 词汇门禁随批次跑。

---

## 三页签回默认主页＋卷页签右栏＋抽卡「上接」（c-write-home-rail-anchor，2026-09-22）

设计源：`drafts/storyline.html` 卷选中态右栏段（`aiVolHTML`）＋ `drafts/ai-novel-c端-整书拆纲.html`
（抽卡卡片 `pickCardsHTML`、默认页段）。两份稿件同属 drafts 目录、**不进像素 parity 基线**（同 #27 口径）。
本 change 同时改实现（`client/frontend`）与这两段原型，逐项：

1. **卷选中态右栏由「四页签统计卡＋卷域动作清单」收窄为「验证面板随页签」**：storyline 稿 `aiVolHTML`
   原四分支渲染统计卡与动作清单（动作无端点、从未落地，见上「卷域 AI 动作清单暂缺」条），本稿按
   `volume-plan-ai` 既有口径收窄——「当前页签」显示真实页签名（卷纲／本卷章节／角色关系／伏笔）、
   引导语随页签、体检报告三组按页签前置、卷纲页签另给「重新规划这一卷（AI）」。**不复活统计卡与动作清单**。
   为收窄所加：`AI_VOL_TAB_NAME`（`outline` 在卷页签叫「卷纲」，章页签才叫「章纲」）＋`aiShell(tab,lead,body,tabName)`
   可选形参＋rp-* 报告类搬入。
2. **抽卡卡片自带上接**：拆纲稿 `pickCardsHTML` 每张 `.pick-card` 卡首插一行 `.pk-row.pk-in`
   （`enterText()` 单源：第二卷起＝上一卷的结尾、首卷＝起点），两行截断（新增 `.pk-in` 截断规则）＋`title` 全文；
   `data-od-id="pick-enter-*"`。实现侧同款落在 `PickCardsModal`（组件内 `useAnchor` 取 `plan-anchor`）。
3. **书主页卡（写作默认页第三态）**：拆纲稿原只有「① 空书起手卡」与「④ 落点卡」，本稿补 `homeCardHTML`
   ＋ demo ⑦；落点卡同批补「＋ 新增一卷」——三态恒有建书入口。实现侧类名角色沿产品既有三态
   （`.be-k` 眉标 / `.be-t` 主句 / `.be-desc` 说明 / `.be-acts` 动作），与原型自有 `.be-mark` 不同名不同层，
   **不为新卡引入未登记类**。
4. **设定与预览的回默认只改落点、不改版式**：设定重复点「设定」拨回默认面板（第一项「简介」）、
   预览定档一律落首章（不再继承写作页当前章）——两处无新版式，故两份原型未改版式段；
   行为口径以 `workbench` / `preview-reader` spec 为准。
5. **基线换基说明（2026-09-22）**：本 change 首版分支切自 c-volume-antagonist（#458）之前；#458 重写规划台后
   本稿把三件事重新落到 origin/main（卡面由 `cand` 族改落 `pick-card` 族、建卷统一走规划流、
   「添加卷」独立弹窗退役）——两段原型与实现同批对齐，`prototypes/book.html` 与全部 parity 基线**不动**。
6. **验证**：两份稿件脚本 `node --check` 通过；Playwright 走查零 JS 报错（卷四页签的「当前页签／组序／动作」
   与抽卡卡片「上接」文本均按预期渲染）。

7. **（09-22 追加）入口分叉：加号＝手填页，抽卡只在右栏**（用户拍板）：各处「＋ 新增一卷」（顶栏空书卡／
   中栏起手卡／中栏落点卡／中栏书主页卡／左栏底部／树头「＋」）SHALL 恒进**四问手写页**，让作家填空、
   **不分档位**；三选一抽卡 SHALL 只从右栏「规划第N卷（AI）」进（该入口仍按档分流：付费＝抽卡、免费＝四问页）。
   原型：拆纲稿 `openPlan(n, manual)` 加 manual 参数、`manual-vol` 传 true；实现：`useVolumePlan.open(volNo, isPro, mode)`，
   `NovelWorkspace` 拆 `openPlanVolumeManual`（加号）与 `openPlanVolume`（右栏 AI）。

8. **（09-22 追加）手动入口的手写页 SHALL NOT 出现 AI 动作**（用户拍板）：加号（各处「＋ 新增一卷」）
   打开的四问手写页只留「直接创建这一卷」，**不出现「让 AI 铺完剩下的问题」**；四问提示文案不承诺
   「答不出的交给 AI」，改为一句指向右栏 AI 入口的说明（「想让 AI 铺空缺：用右侧 AI 助手的『规划第N卷（AI）』」）。
   右栏 AI 入口打开的手写页（免费档）**保留**铺空缺按钮与 PRO 说明（那是 AI 链路的唯一可达页）。
   原型：拆纲稿 `state.manual` ＋ desk 动作条件渲染；实现：`useVolumePlan.state.openMode` ＋
   `VolumePlanModal` 的 `manual` 分支。

## 中栏空态三张卡的层级对齐（c-empty-card-hierarchy，2026-09-22）

**问题**（存量、v0.24 起）：`.e-empty` 家族四档里，实现把**眉标**塞进了 `.be-k`（19px 展示体＋墨色），
**主句**（提问）被挤进 `.be-t`（13.5px muted），说明句还挂了一个**产品 CSS 里根本没有定义的** `.be-desc`
——于是三张卡都是「数字/状态当大字、提问变灰变小」，提问与说明同为灰色小字，读不出这一屏在问什么。
原型是对的（`.be-mark` 眉标 / `.be-k` 主句 / `.be-t` 说明），实现映射错位。

**本稿处置**（原型无需改动）：

1. `client/frontend/src/design/book.css` 的 `.e-empty` 段补回 `.be-mark` 一档（照原型：mono 10px／字距 .14em／
   `--accent` 色／margin 0 0 10px），并把该段注释写成四档角色（`.be-mark`→`.be-k`→`.be-t`→`.be-acts`）。
2. 三张卡（起手卡 `book-empty`／落点卡 `landing-card`／书主页卡 `write-home`）同批改回档位：眉标 → `.be-mark`、
   提问 → `.be-k`、说明 → `.be-t`；**`.be-desc` 退役**（不再有任何使用点）。
3. 影响面：`.e-empty` 只在中栏默认页三态使用；**不在像素 parity 基线**（book.html 基线是「默认章工作台」），
   故无基线漂移。窄窗复核 1024 无溢出（三按钮行实测 506/558）。
4. 验证：真实栈走查三张卡的档位顺序均为 `["be-mark","be-k","be-t","be-acts"]`（断言实测）；
   对照截图 `/tmp/card-1-empty.png`、`/tmp/card-2-landing.png`、`/tmp/card-3-home.png`、`/tmp/card-3-home-1024.png`；
   `design:lint` exit 0、`tsc` 0 error、`vitest` 754 passed、全量 e2e 见 PR。

---

---

## c-db-per-version 原型先行（2026-09-22）

**首启空态出口行常驻并列两出口**：`list.html` 首启 `fr-note`
   由「免费版可创建 1 部」单句改为常驻出口行——「把上一版的作品带过来」（有可搬运旧版数据时）
   与「从备份包恢复」（恒在）并列，形态与 `backup-restore.html` 屏 4 既有 `fr-note` 模式同源
   （有备份文件？从备份恢复 · 没有备份？查看找回办法）。理由：库文件名＝C端 版本后，每版升级
   都要把上一版的作品带过来一次；换安装目录（便携式布局数据不跟随）时候选扫描看不到任何旧库，
   必须第二条出口可达。产品侧实现见 `NovelListPage.tsx` 首启态出口行（`data-od-id` 同名）。
   文案口径：用户可见层不出现文件名/版本号（「找回我的书」→「把上一版的作品带过来」）。
   parity 口径：原型把「旧版作品…带过来」段按状态变体处理（`data-od-id="fr-note-prior"`
   默认 `display:none`，对应 app 在无候选时不渲染该段）——parity 只拍默认态，故两侧一致。
   **2026-09-26 更正（c-og-slim-v2 顺带修）**：上述「两侧一致」与实际不符——实现侧当时把出口行
   另起一个 `fr-note` 放在 `.fr-steps` **之前**，并在 CTA 下重复了一次「免费版可创建 1 部作品 ·
   无需绑卡」，原型则只有 CTA 之后**一行**（出口与免费版文案同句）。后果：`design:check` 书架屏
   `empty` 长期 1.44% 像素差（超 0.2% 阈值）。本批按「原型即基线」把实现收拢回一行（出口＋免费版
   文案同句，位置＝CTA 之后），`design:check` 8/8 转绿；原型未改。


## c-chapter-plan-ai（卷下拆章）收编登记 — 2026-09-23

- **新增 9 个业务类**（追加于文件末尾，来源＝drafts/ai-novel-c端-卷下拆章.html Part C）：
  `.pk-corner`(三方向卡/本章卡右上角标：S 实心「最吸引」、A/B 描边；需 `.pick-card`/`.split-row` 补 `position:relative;overflow:hidden`)、
  `.pk-read`(卡尾「剧情吸引力/差在哪」两块)、`.pk-grade`(落点卡等级徽)、`.pick-card.top`(S 卡淡描边)、
  `.split-row/.s-no/.s-main/.s-lab/.s-entry`(本章卡五段标签行)、`.node-tx`(派生视图行文本)、
  `.stage-card/.stage-hint`(演示舞台，仅原型)。**复用**：`.pick-*/.field/.input/.textarea/.cfgset/.rp-*/.rowx/.cols.cn/.pos-line` 全为既有类，未新增第二套。
- **`--faint` 弹窗失效（同批修）**：令牌仅定义于 `.wb .view.on.three-col`，弹窗（portal 至 body）内 `.pk-row>b` 等失效——book.html 收编段与实现侧同批把令牌上移 `:root`（或 `.mcard.wb-style` 补定义）。
- **弹层结构**：`.scrim + .modal.plan-modal > .mcard.wb-style`（同卷纲规划台）；`.plan-anchor:empty` 不占位。
- **拆章入口**：中栏卷纲页 ol-top 增「拆下一章」（手写五段，全档）；右栏卷的验证面板增「拆下一章（AI）」（PRO；生成类仍 PRO）。中栏 SHALL NOT 出现 AI 卡（口径不变）。
- **派生视图**：卷纲查看态「剧情推进（派生）」＝已排章阶段序列（从章派生、只读、零章空态），替代已退役的关键剧情节点段。

### 检视后追加（2026-09-23，产品超出原型/收编实况登记）

- **收编实况更正**：`book.html` 收编的是 **Part C 样式 ＋ 隐藏空壳容器**（`#split-scrim/#split-body/#split-foot` 为空、无 JS 填充）——拆章屏的 DOM/交互住在应用实现里，原型只承载样式与骨架；`design:check` 因此**没有拆章屏用例**（收编时的「基线自证＝截图字节级相同」只证明原有屏未被改坏，不构成收编内容就位的证据）。
- **产品相对原型多出 4 处入口**（原型未画，规格 5.6/D12 要求）：
  1. 左树章行 hover 动作「改这一章」（`ch-edit`）——不改「点击章行＝选中章」既有行为；
  2. 卷页派生视图行**可点**（`vol-plot-row-N`）开同一张回改卡；
  3. 落点卡第四个出口「改这一章」（`chapter-landing-edit`，ghost 小按钮）；
  4. 免费档锁定态里的**可点**「升级 PRO」（`volume-split-ai-upgrade`）——原型只有说明文字，规格要求「＋升级出口」。
- **回改＝同一张卡面**：`GET /chapters/{ref}/plan-card` 读五段预填，标题「改第N章」、按钮「保存这一章」，保存走章保存链（PUT，不新建）。
- **弹窗内新增两块**：降级原文（`split-degraded`，照卷纲规划台先例）与卡面就地错误行（`chapter-card-error`：读卡失败/排上 422/空草稿拦截都上屏，不静默）。
- **手写输入长度**：五段 `maxLength` 与 AI 输出预算同值（标题 12/剧情 150/挑战 60/结尾 80/行动 4×60），章纲表单「本章行动」同批补 `maxLength=244` ＋ 就地校验（单行 ≤60、≤4 行）。

### 视觉对拍后追加（2026-09-23，七态截图逐对比对收口）

对照 `/tmp/vis-app-*.png` ↔ `/tmp/vis-proto-*.png`（手写/AI 三卡/选卡/两套/失败/落点/派生）发现五处实现偏差，同批修齐：

1. **kicker 补章号**：实现原为「卷下拆章 · 第N卷 · 一次只拆一章」，原型为「卷下拆章 · 第X卷 · 第N章」（卷＝汉字、章＝数字，N＝锚 next_no）。
2. **三方向态底条收「排上」**：实现曾在未选卡时也渲染「排上这一章」（点了只报空草稿错误＝死按钮）；原型该态只有「换 3 个方向／自己写这一章」。出卡失败态底条同收空（三出口在错误块内）。
3. **点卡＝切到本章卡**：实现原在三卡下方追加卡面（网格仍在）；原型是点卡后弹窗体切到本章卡、三卡收起（规格「仍须点卡进入本章卡」取其字面）。产品侧保留出口（「换 3 个方向／自己写这一章」）作为选卡后的回头路——原型该态无回头路（只能关窗重开出卡），登记为产品超出原型第 5 处。**（09-23 修订）出口不另立行悬在卡面上方（实机走查判为败笔），下沉到底条左侧作 ghost 小钮，动作归拢底条动作区。**
4. **排上按钮点名章号＋落地提示**：文案对齐原型「排上这一章（第 N 章）」；卡面在场（非回改）时底条左侧给落地提示「排上后章节列表多出这一章（拟定）；下一章的进场会自动接「〈本章结尾||本章剧情〉」」（回改态不适用，不出）。
5. **进场行点名章号**：三方向态首行对齐原型「第N章的 3 个剧情方向 · 进场已接上：…」（N＝汉字）。

## 拆章保存安全守卫（c-chapter-plan-guards，2026-09-23）

对照原型 `docs/design-c/drafts/ai-novel-c端-卷下拆章.html` 逐态核对，本批为**产品超出原型的守卫项**（原型未覆盖失败/在途态），登记三处偏差：

1. **回改态保存钮按「装载成功」门控**：读卡失败/未装载完成时「保存这一章」置灰，错误行内附「重试」小钮；原型该态直接给可用的保存钮（会写进上一章脏草稿——P0 守卫，见 change 规格「读卡失败不得脏草稿可保存」）。
2. **回改保存回执改「已保存——这一章已更新」**：原型未覆盖回改回执；实现原恒提示「已排上（拟定）」，与实际动作不符（登记为文案修正，非视觉新增）。
3. **自检按钮在途置忙**：自检请求进行中「AI 看一眼这一章」置灰并显示「正在看…」；原型无在途态（重复点击会以晚到响应覆盖新卡面，token 守卫兜底）。

文案自查（design-language §13）：按钮词均为动词（保存/重试/排上）、无内部术语（门控/SSE/装载 等不出现在用户文案，「已保存——这一章已更新」补救语义自明）；语气词沿用 info/ok/warn/err，无新增第四种形态。

## 静默失败守卫五处（c-silent-data-guards，2026-09-23）

对照受影响屏原型逐处核对，本批为**产品超出原型的失败态/置忙态**（原型未覆盖失败路径），登记四处：

1. **设定·主线卡失败态**：加载失败时整面板替换为失败行（「主线卡没加载出来——为避免覆盖已有内容，暂时不能编辑保存」＋「重新加载」钮）；原型无此态（原实现失败即显空卡且可保存＝整卡覆盖数据丢失路径）。
2. **完本弹窗·伏笔清单失败态**：清单加载失败显示「伏笔清单没加载出来」＋warn 徽＋「重新加载」；「完结这本书」置灰直至加载成功。原型只有「无伏笔」与「有 N 条」两态。
3. **建卷建章入口置忙**：空书卡「＋ 新增一章」/落点卡「＋ 在本卷排第一章」/书主页「＋ 新增一章」/树底「＋ 新增一章」/四问页「直接创建这一卷（创建中…）」在请求在途时置灰。原型无在途态。
4. **提示词总览失败态**：卷章骨架或清单加载失败显示「提示词清单没加载出来」＋「重新加载」；单章读取失败（非 404）显示「提示词没读出来」＋重试。原型无失败态。

文案自查（§13）：失败语句均带可点击出口（重新加载）；按钮词动词；无内部术语；语气沿用既有词汇无新形态。

## c-og-fields-slim（章纲必填瘦身）— 2026-09-23

- 章纲视图删「核心任务」「读者当前状态」两折叠组（原「核心任务」组改题为「预期策略」，组内留策略＋细节说明两格）；
  必填门槛六项改四项（预期策略/必须完成的变化/主情绪/段落规划），「还缺/归档门槛 N/6」相应改 N/4。
- 依据：两格在写正文提示词中无消费点（语义被「本章剧情」与上章衔接块覆盖）；DB 列 `current_task`/`expectation_state`
  只留不读写。实现侧同批：OgPane 表单、chapterForm 门槛与映射、落点卡「还差 4 项／补这 4 项」、
  归档门（workflow/gates）、AI 体检/推演/起草补缺白名单。
## c-plot-split（章内剧情拆分）— 2026-09-25

原型 `book.html`（对齐 `docs/design-c/drafts/ai-novel-c端-章内剧情拆分.html` v3.4），任务 1.1 收编登记：

- **新增类**（Part D 段，排在 Part C 覆盖前）：`.plot-sec/.plot-sec-head(+h3/.hint-inline)/.pi-row(+textarea/:focus/.icon-btn)/.pi-no/.plot-sum/.mcard.draw-style(+.mcard-body/.mcard-head .x)/.draw-lead/.f-hint`、`.toast .t-act`（回执动作钮）、`#plotToolWrap.locked .ai-tool`（免费态置灰禁点）。
- **pick 词汇复用（非新增）**：`.plan-modal .kicker/.plans-h/.pick-grid(+820px 降列)/.pick-card(+:hover/.on)/.pk-axis/.pk-title/.pk-row(+/b/span/.pk-in)/.pk-picked/.pick-foot(+/note/.btn/.link)/.pick-busy/.pick-error(+.pv-error)/.pick-error-acts/.ra-spin(+keyframes)/.ai-note` 逐字收编自 book.css（c-volume-antagonist 段）；Part C 的 `.pick-card{position:relative;overflow:hidden}`、`.pk-axis{margin-right:74px}`、`.pk-corner` 角标覆盖仍生效。
- **`.pk-picked` 唯一偏差**：补 `display:inline-flex;align-items:center;gap:4px` 承载勾形 SVG（book.css 原规则无）——实现侧 5.2 需同批进 book.css。
- **`--faint` token 补进原型 :root**（`color-mix(in oklch, var(--muted) 68%, transparent)`，与 base.css:26 同值）：原型原缺，`.pi-no/.pk-row>b` 会渲染差异。
- **draft 字形「✓」换勾形 SVG**：design:lint `emojiRegex`（U+2600–27BF）把 ✓ 当 emoji 拦（实测撞线）；文案「就填这版」不变。
- **免费态口径裁定（draft ↔ spec 分歧，取 spec）**：draft 画独立 `.ai-locked` 卡＋btn-secondary 升级；spec/tasks 承诺「既有 locked 口径置灰禁点不隐藏＋升级出口」→ 落地＝`#plotToolWrap` rail-locked 置灰＋升级出口（btn-secondary「升级 PRO」）在包裹外可点。同时保住 modal-upgrade parity 严格定位器 `.ai-locked .btn-primary` 的唯一性（新卡不造第二处）。
- **弹窗**：`.mcard.draw-style`＝940px（`min(940px, 92vw)`）；kicker「三选一 · 挑一版」、draw-lead 共用首尾说明、三卡 `.pick-grid`（S/A/B `.pk-corner` 角标，S 卡 `.top`＋「最抓人」）、失败块三出口（去模型配置→`model-config.html` 真链／再试一次／先自己写）、底条（换一批／自己写／就填这版）。演示开关一律不加（parity 截图安全）。
- **输入约束**：每条 `maxlength=200`（场景描述不是正文，拍板④）；≤12 条，满 12「加一条」置灰＋越界 toast「最多 12 条剧情」。
- **六态点击路径（自然点击可达）**：①空＝新开（单条空输入框＋placeholder）②已填＝输入／加一条 ③免费＝默认免费态（rail-locked＋升级出口）④AI 出 3 版＝升级 PRO（modalUpgrade 确认）→「给我 3 版剧情」⑤失败＝第一次「换一批」模拟「没凑满 3 版」面板（「再试一次」回卡）⑥填好＝选卡＋「就填这版」→常驻回执。演示种子＝draft v3.4 三版逐字（P_START/P_END 三版共用）。
- **采纳/撤销语义（拍板②）**：整表替换；列表非空时按钮明示「就填这版 · 将替换已写的 N 条」；回执复用 `.toast` 词汇（「剧情已由 AI 填好（N 条）」＋「撤销 · 恢复填写前的列表」），常驻到下次编辑（input/加删条即收），撤销恢复填写前列表（含非空，不清空）；「自己写」/关窗退回原列表不丢内容；代际守卫（`plotGen`）＋「关窗丢晚到」。
- **共享 helper 两处顺手修（超出剧情处，同批登记）**：
  1. `closeModal` 200ms 退场计时器补守卫「退场期间被重开则跳过收尾」——原缺陷：采纳后立刻重开抽卡会被旧计时器闪关（实测撞出）；
  2. `.toast` 补 `pointer-events:auto`（base.css:120 同款，注释即「撤销按钮」用例）——原缺陷：`.toast-wrap` 的 none 穿透导致回执撤销钮不可点。
- **文案自查（design-language §13）**：按钮词动词（加一条／删掉这一条／换一批／自己写／就填这版／再试一次／去模型配置／升级 PRO／给我 3 版剧情）；失败语句带三个可点击出口；无内部术语；语气沿用 info/ok/warn/err 无新形态；剧情这处用作家大白话，其他字段叫法未动。
- **验收证据**：Playwright 六态冒烟 20/20 PASS（零 console 错误，含撤销/常驻/下次编辑收掉/自己写不丢内容断言）＋ design:lint 0 违规；对照截图 `docs/design-c/drafts/c-plot-split-shots/`（01-empty/02-filled/03-free-locked/04-draw-cards/05-draw-error/06-adopted-receipt）。视觉观感未做结论（模型看不了图），待用户过目。

## c-og-slim-v2（章纲字段瘦身：11 格退役＋必填两项）— 2026-09-26

原型 `book.html`（章纲页签 `chapterFormHTML` 与 `readCh`/`chGaps` 同源改动；实现侧 `OgPane`/`chapterForm` 同批）：

- **撤格**：章纲概要组删「关键事件／地点／时间／叙事视角／视角指导」；整组删「预期策略」（含预期细节说明）；
  「兑现与约束」组删「可部分推进」；整组删「段落规划」（含 `segRowsHTML`/`bindSegRows`/`rerenderSegs`/`updateSegTotal`
  四个辅助函数与行内增删上移绑定）。
- **补格**：章纲概要组在「出场角色」后补 `tpl-row`＝「碰到的挑战」（input）＋「阶段」（六档 select，默认开局铺垫）——
  拆章页签排上时写入的这两格，在章纲页此前只能看到不能改（实现侧同批补齐）。
- **必填口径两项**：`REQUIRED = ['changes', 'mood']`、`REQ_LABELS` 同步；`chGaps` 去掉段落规划的特判分支。
- **CSS 退役**：`.seg-row` 家族（9 行）与 `.seg-total`（2 行）删除；`.seg-add-row` 保留（实现侧「读者获得」列表复用）。
- **理由与依据**：见 `openspec/changes/c-og-slim-v2/proposal.md`（同义堆积：发生什么 6 种说法、结尾 3 种、读者侧 4 种）
  与 `design.md`（D1 删列走模型摘除、D2 子表三处收口、D7 场景卡权重不迁移）。
- **parity 影响**：章纲全字段本就不在 parity 截图比对范围（§「未动原型」清单第 259 行口径），
  本次原型与实现同批收缩，不新增偏差；`design:check` 基线不受影响（无新增/改名共享类）。
- **文案自查（design-language §13）**：无新增文案；「碰到的挑战／阶段」沿用拆章页签既有措辞。

## c-version-build-info（右下角版本展示到构建粒度）— 2026-09-26

原型 `list.html`/`book.html`（状态条所在两屏；preview/model-config 状态条同源，不另注）：

- **版本文案口径扩展**：正式构建显示「v{X.Y.Z}」（原型既有示例形态，不动）；dev 构建显示「{分支}@{commit前5位}」
  （如 `main@f456e`，`.sb-ver` muted 等宽小字同款槽位）；构建信息缺失时降级「开发版 dev」；获取失败「版本未知」。
- **原型不改可见文本**：版本行示例值保持正式版形态（v0.19/v0.11），dev 形态属实现态动态文案——以 HTML 注释
  登记在两屏状态条 footer 前，避免改可见文本引起 parity 基线漂移。
- **无样式/类名变化**：不触碰 .statusbar/.sb-ver 定义，不新增共享类，design:check 基线不受影响。
- **依据**：`openspec/changes/c-version-build-info/proposal.md`（报障/验证需从界面确认具体构建）
  与 `specs/client-update` delta（dev 构建文案 scenario）。
- **文案自查（design-language §13）**：纯状态文本无按钮无语气词；`{分支}@{commit}` 为技术标识非用户话术，与「v0.19」同性质。

## c-og-rail-declutter（章工作台收敛：章纲统计上移头部＋排版 seg/版本历史/归档迁位）— 2026-09-27

用户拍板（产品口径直接落实现；`book.html` 原型侧待下次原型同批更新）：

- **章纲统计卡上移**：右栏 AI 助手·章纲页签的统计卡（归档门槛/计划字数/剧情/出场角色）退役，
  四项改以 `.tag` 徽章进中栏头部 `.e-meta` 行（与既有「状态＋字数」两枚同排，e-meta 本就 flex-wrap）。
  右栏该页签只剩引导语＋「还缺」清单＋动作清单；`OgStats` 类型保留（reqOk 供操作页签、
  planWords 供正文页签、missingLabels 供还缺清单与补全动作）。
- **排版 seg 退役**：头部右侧字号（小/中/大）与行距（紧凑/舒适/宽松）两组 seg 删除；
  改值入口在账号菜单「本书偏好」（BookPrefsModal，pref.book.{pid}.* 全套保留）。
  工作台只读回显（ProsePane 的 fs/lh 不变）；`.tsep` 一并撤（右侧只剩专注钮）。
- **版本历史迁位**：头部右侧 → `.ch-tabs` 页签行右端（`.ch-history`＝btn-ghost btn-sm＋
  margin-left:auto；three-col 下 align-self:center）。弹窗本体不变。
- **归档迁位**：头部右侧「归档本章」→ 操作页签首张 `.revert-card` 卡（data-od-id=archive-card，
  testid=archive-btn）；守卫不变（archived/wordCount===0 置灰，空章/已归档给 title 提示）；
  旧稿支线章不渲染归档卡（与重写/回退卡同口径——支线无归档语义，顺手收口）。
- **parity 影响**：workbench 屏与 `book.html` 头部不再逐像素一致（e-meta 六徽章/页签行右端钮/
  头部右侧只剩专注）。design:check 为本地门禁（原型资产 gitignored、不在 CI），基线待原型
  同批更新后重录；此前 run 的 workbench 基线作废不误判。
- **e2e 适配**：四处按名字点「归档本章」的用例同批加「点操作页签」一步（settings-forms/
  free-writing-flow/chapter-rewrite/modals-pr5）；四处 `S_API` 硬编码改吃
  `E2E_S_API`（沿用 ai-assist/chapter-plan 既有约定，隔离栈端口可注入）。
- **文案自查（design-language §13）**：新增卡描述「归档后本章写回主线、正文转只读；设定/关系/
  伏笔的写回提案在下方逐条确认。」沿用操作页签既有句式；无内部术语；按钮词不动（归档本章）。

## c-rail-ai-only（右栏收敛为纯 AI 助手：本章进度卡退役并入头部徽章行）— 2026-09-27

用户拍板（接 c-og-rail-declutter 同日第二轮；`book.html` 原型侧仍待下次原型同批更新）：

- **右栏「本章进度」卡整体退役**：大百分数/进度条/目标字数就地编辑/进度提示语/「本章已归档 ·
  只读查看」卡/mini 统计（本书总字数/本章草稿/目标达成）全部自右栏撤除——右栏章选中态
  SHALL 只承载 AI 相关功能（AI 生成正文工具卡、随页签的 AiAssistPanel、PRO 锁定卡）。
- **信息收编头部 meta 行**：与既有徽章重复的项（本章字数/计划字数）不重复展示；非重复两项
  新增徽章——「完成度 N%」（wordCount/planWords，与正文页签右栏统计卡同口径；计划字数未定
  时不渲染该徽章）与「本书总字数 N」（书级口径）。目标字数就地编辑退役：改值走章纲
  「本章目标字数」格（同一 `word_target` 数据，ogFormIssues 区间校验 500-6000 照常生效）。
- **数据通道不动**：`RailChapterData` 仍全量上抛（wordCount/targetWords/setTargetWords/bookWords/
  unarchive 等），仅 Rail 不再渲染进度卡——后续如需在别处恢复展示无 reconnect 成本。
- **parity 影响**：右栏与原型 `.col-ai` 的进度段不再一致，与上一条 c-og-rail-declutter 偏差
  同批待原型更新后重录 workbench 基线；design:check 为本地门禁不受影响。
- **e2e 适配**：`workbench-features` 「点章强制落章纲」用例的右栏进度卡断言改为头部徽章行
  断言（本章进度 count=0＋完成度/本书总字数在场）。
- **文案自查（design-language §13）**：新徽章「完成度 N%」「本书总字数 N」沿用既有 mono 徽章
  词汇；无新增按钮/语气形态。

## c-prose-write-entry（「AI 生成正文」常驻卡退役：入口收编正文页签面板）— 2026-09-27

用户拍板（右栏纯 AI 化第三刀；原型侧仍待同批更新）：

- **右栏常驻「AI 生成正文」工具卡退役**（标题＋PRO 标＋描述＋按钮，全页签可见的那张）。
  生成正文入口收编 **AiAssistPanel「AI 辅助 · 正文」页签动作清单首位**（label「生成正文」，
  `testid=ai-write-btn` 沿用；点击走页面级解锁链 → AiModal，链路零变化）。免费态按面板
  既有 locked 口径置灰禁点（与原 rail-locked 视觉等价）；PRO 流式期间禁用（同原卡）。
- **至此 AI 写入入口完成两段式收口**（2026-09-20 收口右栏 → 本次收口对应页签面板）：
  正文域动作（生成/续写/润色/扩写/压缩）全部在「AI 辅助 · 正文」或正文工具卡；
  工具卡不再出现在章纲等其它页签的右栏。
- **e2e/单测适配**：modals-pr5 解锁链用例补「点正文页签」一步；NovelWorkspace「AI 流式中点
  写作」用例切 PRO 会话＋先切正文页签（免费态面板动作按 locked 口径禁点，与原卡
  pointer-events:none 真实行为一致；fireEvent 可穿透旧 CSS 置灰属测试伪影，非产品行为）。
- **parity 影响**：右栏与原型 `.col-ai` 的 #aiWriteTools 段不再一致，与前两条偏差同批待原型
  更新后重录 workbench 基线。
- **文案自查（design-language §13）**：动作名沿用「生成正文」；UpgradeModal/顶栏提示文案不动。

## c-ai-rail-shared（右栏 AI 助手全局统一设定模版：ra-* 布局公共化）— 2026-09-27

用户拍板：AI 助手做成公共的前端布局和结构——内容各页可以不一样，造型样子全局一致，以设定域
AiWriterAssistant 为模版。涉及写作域三处右栏面板的全量换装：

- **CSS 公共化**：`.rail-assist` 卡壳与 `ra-head/.plan-badge/.ra-step/.ra-body/.ra-arrow/.ra-foot/`
  `.ra-off/.ra-running/.ra-hint/.locked` 家族从 `.settings-v` 作用域提升为全局（book.css）；
  写作域旧基线（裸 flex 版 `.rail-assist`）退役。原型 `settings.html` 的右栏卡片即全局参照。
- **AiWriterAssistant 公共组件化**：迁 `components/novel/AiWriterAssistant.tsx`（设定/写作共用），
  扩展两个可选槽：行级 `testid`（迁移旧按钮 testid 不断 e2e）与 `children`（报告组/台账等内容块，
  插在能力行与 ra-foot 之间）。
- **AiAssistPanel 八页签全量换装**：每页签＝一张 AI 助手卡（头部 plan-badge＋「AI 助手 · X」＋
  状态副标题；ai-target 作用域行承载原统计卡口径——组装来源/悬置台账/全书基线等；动作行带
  「会读什么/落到哪」描述；ra-foot 承载原 rail-lead 的去向声明）。原 ai-head/pill-pro/ai-ctx/
  rail-lead/rail-stats/rail-list/rail-acts 退役。
- **Rail 外壳瘦身**：ai-head/ai-ctx/LockedCard/续写润色扩写三张 ai-tool 卡/免费「规划中的能力」卡
  全部退役——续写/润色/扩写收编正文页签动作行（内容不变、造型统一）；免费态统一为整卡 locked
  ＋点击走统一升级出口（onUpgrade→UpgradeModal），三种门控并存清零。
- **VolumeAssistPanel 换装**：验证面板/两 idle 态改 ra-head＋动作行＋ra-foot；体检报告 rp-* 组、
  分卷依据 dep-row、「卷的验证」ledger 作为 children 内容保留（内容不同、造型一致）；
  拆下一章免费锁定行＋独立升级出口按既定产品口径保留。
- **门控语义**：章面板＝isPro 映射 ready/member_required（整卡锁定、点击统一升级）；卷面板＝
  体检免费可用（ready），仅 PRO 行单独禁用/hint——与既有产品口径一致。
- **e2e 适配**：ai-assist（免费锁定断言改整卡 locked＋点击走升级弹窗＋零 ai-check 请求）、
  reconcile（.rail-acts→.rail-assist）、volume-plan（.pill-pro→.plan-badge）、workbench-features
  （面板标题 AI 辅助→AI 助手；rail-stats→ai-target）、design-parity-book（modal-upgrade 触发点
  改锁定行点击）；chapter-plan 的锁定三件套 testid 保留原样。
- **parity 影响**：写作域右栏与原型 .col-ai 的差异扩大（本次为口径统一的主动偏离），与
  c-og-rail-declutter/c-rail-ai-only/c-prose-write-entry 同批待原型更新后重录基线。
- **文案自查（design-language §13）**：面板标题「AI 助手 · 页签名」；动作行名沿用原按钮词
  （剧情推演/AI 起草/补全缺失字段/与卷纲冲突检测/生成正文/续写建议/段落润色/场景扩写/压缩啰嗦
  段落/补全负向约束/精简提示词/提取本章变化/AI 建议本章调整/文风一致性检查/标记偏离段落/
  识别角色与物品变化/关系冲突检测/建议补边/伏笔冲突检测/登记新伏笔）；头部副标题与升级文案
  沿用设定域既有措辞；无新增语气形态。

## c-prompt-tab-retire（提示词页签退役：查看/编辑/存稿收编生成正文弹窗）— 2026-09-27

用户拍板（接 c-ai-rail-shared 同日；原型 `book.html` 提示词页签待同批更新）：

- **提示词页签整体退役**（全档位）：章工作台页签八枚→七枚（章纲/正文/设定/文风/角色关系/伏笔/操作）。
  原「提示词 PRO-only 隐藏」口径随之下线（免费态本就不可见，PRO 态不再设此页签）。
- **「最新提示词在哪看」的三层落位**：① 常驻状态＝正文页签 AI 助手卡作用域行
  「本章提示词 自动组装/已自定义 · 组装来源 N 字」；② 全文＝「生成正文」弹窗（每次打开
  都重新拉取/组装，含动态内容；只查看不生成＝打开后取消，零副作用）；③ 编辑落库＝弹窗内
  新增「存为本章提示词」按钮（PUT `prompts/write`，此后每次生成沿用；不点＝仅本次生成用）。
- **精修两行收编**：「补全负向约束」「精简提示词」移入正文页签 AI 助手动作清单（提案制弹窗不变）。
- **退役件清单**：`PromptPane.tsx`、`PromptManagementPage.tsx`（整章单卡：分段渲染/编辑保存/
  AI 润色/种子提示词）与 `.prompt-pane` 内容链、`psrc` 六来源 chips 详情清单、页签徽标
  「已自定义/自动组装」（状态移作用域行）、hasPrompts 探测（移 AiAssistPanel 正文页签懒取）。
- **信号链**：新增 `promptSavedSignal`（NovelWorkspace → ChapterWorkspace → Rail → AiAssistPanel），
  弹窗润色/存稿后状态行即时刷新。
- **e2e 适配**：workbench-features ④「提示词面板」改「页签退役；弹窗查看/编辑/存稿」、④b 无Key
  改「生成正文弹窗就地报错不整页跳」（原 503 就地提示来自 PromptManagementPage，现由弹窗错误态承接）、
  ⑤ 免费态口径改全档退役、⑥ 面板随页签切换删提示词段；ai-assist 精修改从正文页签；
  plot-sim 六来源 chips 用例改「正文页签作用域行组装来源统计」。
- **parity 影响**：workbench 屏少一枚页签，与前四条偏差同批待原型更新后重录基线。
- **文案自查（design-language §13）**：新增「存为本章提示词」按钮与说明行
  「直接『生成正文』＝这一版只用于本次；存下来则本章以后每次生成都用它。」；状态行
  「本章提示词 自动组装/已自定义」沿用既有词汇；无内部术语。

## c-character-intro（章纲人物精盘：盘点出场人物入口＋十一态弹层）— 2026-09-27

原型 `book.html` 照设计稿 v2.4（`drafts/ai-novel-c端-人物精盘.html`）逐类登记（tasks 0.2 六项清单）：

- **① 入口＝ra-step 能力行（第 5 条）**：右栏「AI 助手 · 章纲」统一卡片内新增
  「盘点出场人物」行（`#btn-open-review`，data-aiact=cast-review／data-od-id=rail-cast／
  data-testid=og-cast-review），行描述照设计稿原文；行级门控照卷面板先例——盘点行全档
  免费可点，PRO 行 ra-off＋「需 PRO」（`data-pro` 行，免费态点击走统一升级出口）。旧
  「ai-tool/ai-feat/ai-locked/本章进度/mini-stat」右栏形态随 c-ai-rail-shared 统一模版退役。
- **② ra-* 作用域 12 条去 `.settings-v` 前缀（book.css，与本原型同批）**：
  ra-off／ra-off:hover／ra-hint／ai-target／ai-target b／ai-target .gap-c／ra-foot b／
  locked .ra-body b／locked .ra-arrow／ra-running／ra-running .ra-body i／ra-running .ra-arrow
  ——12 条全部去前缀成全局（行级门控词汇在写作/卷/设定三域右栏同形制生效）；
  三域右栏截图对照回归随 0.3/5.3 门禁执行（`node scripts/design-cross.mjs` 结论待录）。
- **③ 新词全清单（cr-* 弹层内自含，不触共享段）**：cr-row／cr-top／cr-no／cr-tx／cr-why／
  cr-who／cr-gap／cr-pick／cr-opt／cr-sug／cr-done（十一枚）＋ g-head／g-why／g-act／g-done、
  lock-card（免费按钮级锁定卡）、no-card（没卡标）、pick-foot .push（右推注记）、
  pick-busy .none（副行小字）、badge-muted（免费档徽）、cr-sug（「AI 建议」/「默认」小标）。
  实现侧同词（book.css 追加同名段，cr-* 同样弹层内自含）。
- **④ 值差复用登记**：rp-dot 7px（g-done 内完成点；rp-row 内沿用 6px）、
  pick-error .edit-bar（失败态出口排；与拆章 split-error 同构但类名取 edit-bar）、
  kicker（弹层眉批，plan-modal 词汇复用加 margin 10/12）、pick-busy flex-column（双行居中；
  原单行形制未改，盘点/抽卡等待态用双行）。
- **⑤ A/B 角标小字**：pk-corner g-S/g-A/g-B 附小字——S「最合适」／A「也行」／B「备选」
  （v2.3 P0-1：阈值 ≥2 项第一=S、1=A、0=B，三维只有 3 个第一名；小字与分级语义同源）。
- **⑥ 没卡入口（名单区两态承接的原型侧）**：出场角色 chip 行＝候选 chip＋「秦伯」
  没卡标（no-card）＋行级「建卡」入口（只预填称呼）＋写入后「魏七[新]」fresh chip
  （演示显示，之后按普通名字对待）；查看态 .fro 逐名渲染与编辑态 chips 两态同词。
- **文案对照表（v2.1/v2.3/v2.4 注释）**：
  三分类＝老角色能演／不起名也行／缺一个新角色（v2.1 人话标签即闭集取值，「旧人可扛/无名可扛/
  无人可扛」退役）；卡面标签＝他是干什么的／一句人设／怎么出场／怎么退场／老角色为什么不行
  （v2.1：功能定位/进场方式/退场计划/为何不用旧人 退役）；评分三维＝合不合适／差别在哪／
  好不好落地（v2.1）；「缺口」→「缺的人」（v2.1）；「泛称建议」→「不起名的话，叫他」（v2.1）；
  两出口＝「只加名单，先不建卡」／「建卡并写入章纲」（v2）；确认页两形态（v2.4）：
  选卡进＝「写入前最后改一遍 · 每个格子都能改」＋「‹ 返回换一张」；手填进＝
  「自己填——每个格子都可以自己写（不用 AI）」＋无返回（不露任何 AI 预填）；
  失败态（v2.4）＝盘点失败三出口「重试/去模型配置/先不盘点」（无「自己填」）、
  抽卡失败三出口「重试/自己填一个/先不抽了」；回执（v2.4）＝「本章的缺的人都处理完了」/
  「本章还有 N 个缺的人没处理」两分支；配额软话术（v2）＝「有名有姓的角色一般 5–8 个就够讲…
  只影响 AI 抽卡时的建议，你自己填名单永远不受限」。
- **壳层（v2.2/v2.4）**：e-head＋e-meta 八枚徽章（状态/字数/归档门槛 1/2（REQ_FIELDS 分母 2）/
  计划字数/完成度/剧情/出场角色/本书总字数——统计自右栏上移，进度块退役）；章页签七枚
  （章纲/正文/设定/文风/角色关系/伏笔/操作；提示词页签随 c-prompt-tab-retire 退役）。
  版本历史/归档本章/AI 生成正文三钮移页签行右端（实现侧：版本历史同位；归档在操作页签、
  生成正文在右栏正文页签行——原型保留在页签行供演示，位置差登记）。
- **弹层十一态可点通**（demo-bar 演示导航非产品 UI＋真交互链：入口行→②→③→抽卡→两形态→
  写入回程）：①入口/②盘点中/③盘点结果/④零新增/⑤抽卡（PRO）/⑥缺人（免费态）/⑦写入前确认
  （两形态）/⑧完成写入（多缺人回程）/⑨失败未配模型/⑩抽卡中/⑪抽卡失败；档位跟用户不跟场景
  （s5b 起免费、s6/s7 继承，free-mode 随 S.pro 或演示场景）。26 项走查断言全绿（含无 page error）。
- **未动原型、实现侧已建模（不进 parity 截图）**：会话恢复/指纹失效/gapId 批次清理（localStorage
  会话语义，稿面不占态）；warnings 上屏（保存/自动保存/写入三路径 toast）；409 撞名回落与
  created 重试（稿面边界注记）；目标字数改值入口随右栏进度卡退役（值仍在 e-meta 展示）。

## c-character-intro 6.x 名单缺人探测（每章通用逻辑，2026-09-28）

- 探测器：有卡角色（含别名）被本章梗概/剧情条目点名、但不在出场名单——确定性文本匹配（零 AI、每章查看/编辑都在场），就近软提示＋「加入」（走 3s 自动保存链）＋「忽略」（按章会话内记忆）。主角置顶并带「主角」标。
- 新词：cast-miss/cast-miss-row/cast-miss-tx（OgPane 出场角色区就近软提示块）；chip/lnk 复用现役。
- 已知取舍：文本匹配为子串级（同人异名/同名异人不分辨——软提示可忽略，不加白名单）。

## c-character-intro 7.x 缺口「选已有角色」（2026-09-28）

- 缺口卡「加人」区新增第三入口「选已有角色」（零 AI 全免费）：点开列出本书角色卡名（不含别名），已在本章出场名单的置灰标「已在名单」不可点；选中走「只加名单」同款写入链（零建卡），回执标注「用的是书里已有的角色卡（不重复建卡）」。解决同一人物被多段判缺、各段只荐建新卡无处复用的问题。
- 新词：cr-existing/cr-exist-row（缺口卡内嵌候选 chips）；chip/no-card/cr-done/lnk 复用现役。
- 适用场景演示：s5（缺口决策）g-act 行＋内嵌候选块。

## c-chapter-dossier 章档页签（2026-09-28，实现先行于本登记补齐）

- book.html 章页签行新增「章档」页签（伏笔后、操作前，data-chtab=dossier，徽标＝待确认 N）：四域待确认行（点行展开证据句；「证据待核/未登记」黄标 chip）、按域「本域全采纳」＋顶部「全部采纳/全部驳回」、已采纳行带「删除」、底部「截至本章累计状态」预览（服务端聚合口径注记）＋双向指路（伏笔/世界要素提案在「操作」页签）。
- 归档确认弹窗改受理制文案：先 AI 提取四域（用你配置的模型）、提取成功才正式归档、提取期间本章锁定；重归档时追加「清空并重提 N 条（含已采纳 M 条）」警示行（archRewarn）。
- 章档页签内置演示态机（ds-state-btns 四按钮）：提取中（受理→AI 提取→写入章档→置归档四步条＋锁定横幅）/ 失败（错误摘要＋重试＋首败即现「跳过提取仍归档」含代价文案）/ 未提取（横幅＋补提取入口）/ 待确认（默认）。归档确认按钮接 2.6s 定时演示：受理→跳章档页签提取中→自动完成归档。
- 新词：dossier-pane/ds-head/ds-steps/ds-step/ds-domain/ds-row/ds-ev/ds-flag/ds-actions/ds-note/ds-preview/ds-banner/tab-dossier；cnt/chtab/btn 家族复用现役。
- 取舍：页签内演示态切换按钮（ds-state-btns）是原型评审脚手架，实现不带；「操作」页签旧三收尾入口（设定提取/关系识别）在实现中退役（迁章档），原型操作页签未建模该区故零改动。

## c-character-intro 0.3 双端影响判定结论（2026-09-28，归档批补齐）

- 判定成立：book.css 去前缀（12 条）与 AiWriterAssistant `subTitle` 插槽均属共享词汇/共享组件；三域右栏（设定 SettingsView、卷 VolumeAssistPanel、写作工作台 AiAssistPanel）均经 `AiWriterAssistant` 挂载，`subTitle` 消费方为工作台侧（AiAssistPanel），插槽属加法参数、不触 base.css 共享段；cr-* 弹层内自含不触共享段（原文任务判定维持）。
- `node scripts/design-cross.mjs` 结论：初跑**红**——共享段第 16 行起分歧，client 端 c-chapter-plan-ai 期加入的 `--faint` 变量＋注释未同步 server 端；本次按脚本口径两端同提修复，复跑**零差异**。
- 三域回归口径：静态共享段逐字校验（design-cross M1 即为此设）＋全量 vitest 绿（三域视图/右栏 DOM 层）；截图级对照由实现期视觉验收轮覆盖，本登记不重复。

## c-settings-ai-confirm-modal 设定域 AI 出卡确认弹窗（2026-09-28）

- **退役**：设定域四原型（character-settings / foreshadow-settings / genre-signup / style-settings）
  的 `.ai-sink` 内嵌结果区演示节点（全部 `hidden`，不在任何 parity 截图态出现）——DOM 节点移除、
  对应演示 JS 填充加空守卫；`.aiz-hist/.ah-chip`「最近 5 次」历史切条随之退役。
- **替代**：AI 结果统一走应用侧「AI 出卡确认弹窗」（复用 book.html modal-delete/modal-prefs 的
  应用侧模态先例）：确认才写回、关闭即弃；体检＝只读报告卡；候选勾选卡（题材多看点/伏笔起草）；
  版数徽标「第 N 版」＋「换一个」重生成。
- **不进 parity 截图**：弹窗态沿「应用侧扩展不进 parity 截图」先例（同 modal-delete），验收走
  应用侧单测/e2e（DOM 断言＋隔离栈走查截图）。book.html 实测零 `.ai-sink`，不在本批清单。
- 新词：`ai-card-body`（弹窗卡体容器，原 `.settings-v .ai-sink` 作用域词汇 `.chk-line/.chk-grid/
  .cand/.c-tag/.aa-note/.title-check/.tc-*/.mpt-*` 原样重挂其下）；`.ac-ver/.ac-loading/.ac-busy/
  .ac-err/.ac-cache` 五个弹窗辅助词。零新增令牌/字号档位/胶囊形态。

## 拆章入口迁本卷章节页签（c-split-to-chapters-tab，2026-09-29）

设计源：无活原型可比对——卷视图事实源 `drafts/storyline.html` 已随 2026-09-26 drafts 清理下线，
该屏不入像素 parity 基线（同「storyline.html 卷视图整页落地」条口径）；本 change 为实现侧自查，
偏差逐项登记：

1. **拆章族入口唯一页签＝本卷章节**：中栏手写「拆下一章」自卷纲页签 ol-top 迁至本卷章节页签
   标题行（`.seg-h.push-row` 右推位）；右栏「拆下一章（AI）」随本卷章节页签出现。卷纲页签
   动作区收窄为「编辑卷纲」「重拆本卷」（「重拆本卷」为整卷级重排，不属拆章族，原地保留）。
2. **`volume-split-blocked` 提示段随迁**：跟入口走（本卷章节页签），卷纲页签不再出现。
3. **卷纲页签零章空态文案改口**：「还没有排章——去「本卷章节」拆下一章，这里会按章列出推进」，
   「本卷章节」为内联可点出口（切页签，纯视图动作）——原句指向已迁走的入口（死指针）。
4. **右栏新增「卷纲未填」前置拦截段**（`volume-split-ai-outline-gate`）：卷纲关键项为空时
   呈「先补卷纲」＋「去补卷纲」出口（切回卷纲页签）——入口迁离卷纲页签后空门槛保持就地可补救；
   后端 422 兜底不变。
5. **免费锁定文案改口**：「AI 三方向需 PRO——手写拆章免费：用中栏「拆下一章」」（指按钮名，
   消除「自己写这一章」用词漂移）。
6. **顺手口径**：tooltip/注释「五段」→「四段」（c-og-slim-v2 后本章行动退役）；「在本卷新增一章」
   旁补区分 hint（「只起标题，剧情后补——按四段关键剧情拆章用上方「拆下一章」」）。
7. **book.css 增 `.seg-h.push-row` 修饰类**（flex 标题行＋`.push` 右推）——既有 `.push` 右推只在
   `.ol-top` 作用域生效，全局 `.seg-h` 不动；零新增令牌/字号档位/胶囊形态；parity 基线不受影响
   （卷视图不在基线内，design:check 不含 book 屏）。

## 卷态角色关系并入剧情边（c-volume-rels-live，2026-09-29）

设计源：无活原型可比对——卷视图事实源 `drafts/storyline.html` 已随 2026-09-26 drafts 清理下线，
该屏不入像素 parity 基线（同「storyline.html 卷视图整页落地」条口径）；本 change 为数据投影
语义变化、零样式改动（无 CSS/布局/组件词汇变更），实现侧自查，偏差逐项登记：

1. **卷页「角色关系」随时对齐本卷最新已确认关系**（用户 2026-09-29 拍板）：卷选中态的图由
   「只画开书设定边」改为并入截至本卷末章的剧情关系边（preview 折叠单源）＋范围内未归档章的
   已采纳行；旧口径「卷选中态投影不并入剧情边」（c-volume-view-storyline 立项取舍）随之退役。
2. **卷态保持只读**：无章高亮、无确认工作流区，待确认提案不上图（提案去章工作台处理）——
   图上剧情边复用既有「随剧情演变」档，不新增状态词汇。
3. **图例/读屏文案同步**：aria-label「角色关系图（截至第 N 卷末剧情投影）」；图例在
   「截至第 N 卷末（只读投影）」外增「（含剧情演变 X 条）」计数（X>0 时）。
4. **加载门控对齐章态**：剧情边就位前呈「加载中」，不闪开书设定半成品图；投影拉取失败
   静默退回开书设定边（既有章态同口径，无新增提示形态）。

## 章纲保存草稿去自动确认＋撤回确认（c-og-draft-no-autconfirm，2026-09-30）

设计源：章工作台事实源 `book.html` 在 parity 基线内，但撤回确认是新增应用侧动作
（原型未建模，不入 parity 截图）；实现侧自查，偏差逐项登记：

1. **保存草稿只保存**：旧「无缺项自动确认」退役——c-og-slim-v2 必填砍到两项后无缺口
   几乎恒成立，「保存草稿」实际恒确认，按钮语义打架（用户 09-29 实机误触后拍板方案 A）。
   toast 恒「草稿已保存」。
2. **撤回确认入口**：章纲查看态顶栏（去写正文/确认章纲/编辑章纲同行）仅在已确认态出现
   「撤回确认」ghost 按钮（`og-unconfirm`）→ confirm 弹层（info 语气，双出口
   「保留确认/撤回」）→ 章退回草稿态、「确认章纲」恢复可点、树上确认计数回落；
   正文与归档态不受影响。
3. 3s 静默自动保存口径不变（本就不改确认状态）。

---

## c-zhuque-ai-detect（2026-09-30，朱雀 AI 检测）

设计事实源：`docs/design-c/drafts/ai-novel-c端-朱雀检测.html`（v12，10 态，含 v1→v12 决策日志）。
model-config.html 与 book.html 均不在像素 parity 基线内（design-parity 仅覆盖 list/preview），
本批原型改动为设计事实源落地，无基线重录。

### model-config.html（配置屏）

只动 `model-config.html`：

1. **page-head 下新增页签行「写作大模型 / 朱雀 AI 检测」（`.cfg-tabs/.cfg-tab`，新词入册）**
   激活态沿 seg 口径（surface 提亮＋fg）。页签管到页面级动作：头部「添加 API Key」
   按钮随页签切换（朱雀页签时 hidden，其主操作在面板内）。
2. **新增朱雀页签两态面板**（默认演示已配置态，未配置态 markup 同文件 #pane-zq-empty）：
   介绍 notice（MAX 会员权益·试用不含·活动额度引用式表述）→ 配置卡（Key 掩码/更换/删除/
   「在写作台显示朱雀检测」开关/测试连接）→「如何获取 Key」横向三步卡（`.zg-flow`）→
   隐私警示 notice（warn 语气）。新词：`.zg-keyrow/.zg-stats/.zg-flow/.zq-toggle-row`；
   开关复用 `.switch-btn/.sw-track/.sw-knob` 家族口径（禁自造 .switch）；补 `.pill`（base.css
   同名同义）。
3. **JS**：页签切换＋面板显隐＋开关演示拨动；无 parity 影响（本屏不进像素比对）。

### book.html（工作台屏）

只动 `book.html`：

1. **e-head 右侧新增检测结果条**（`.zq-hd` 及 `.hd-*`，裸排无卡片壳）：三色占比条＋
   人工/疑似/AI 三数字＋「概率参考 · 非平台判定」小字＋清除标注/重检；检测中/失败态在
   drafts 设计稿交互稿中（本原型演示结果态）。
2. **右栏补正文页签 AI 助手卡**（原型此前未建模正文右栏卡，实装 AiAssistPanel prose 页签
   早已存在——本批连模型一并补齐）：五行既有动作（生成正文/续写建议/去AI味/场景扩写/
   压缩啰嗦段落）＋末行「朱雀 AI 检测 · 查AI味」；朱雀行四态演示 chips（就绪/未配引导
   zq-guide 虚线/非MAX锁定 zq-maxlk＋MAX 专属 warn 徽章/开关关不渲染）；降级文案变体
   「权益状态确认中」入 specs（zhuque-workbench）。
3. **正文行标注示意**：`.zq-warn/.zq-err` 段底色＋`.zq-mark`（m-ok/m-warn/m-err）行尾
   置信度章，挂 `.editor` 作用域（实现为 TipTap Decorations 覆盖层，不动正文文档）；
   `.zq-mark.stale` 过期置灰档（对应「正文已修改，结果可能过期」态）。
4. **JS**：正文页签切右栏卡；朱雀行四态演示；标注演示（editor.innerHTML 快照恢复，
   仅演示用）。

---

## AI 弹窗生成中「请勿关闭」提示行（c-ai-modal-no-close-tip，2026-09-30）

设计源：部分在册、部分无活原型——章剧情三版／角色盘点（盘点中·抽卡在途）的 busy 态在
`book.html` 有活原型，本 change 先补原型再对齐实现（busy 态瞬态、不入 parity 页集，
design:check 基线不受影响）；拆章三方向／三选一成卷的事实源 drafts（卷下拆章、整书拆纲）
已随 drafts 清理归档，设定域 AI 出卡弹窗、AI 检测、剧情推演、正文改写对比无独立原型——
实现侧自查，按 book.html 同句式落地，偏差逐项登记：

1. **统一提示行句式**：生成中 busy 态在转圈主行下方加一行 11.5px faint 提示——创作类
   「AI 创作中，请勿关闭弹窗」（拆章三方向、三选一成卷、章剧情三版、人物方向抽卡、设定域
   AI 出卡含「换一个」在途、正文改写对比）；非创作类按实义动词：「AI 盘点中，请勿关闭弹窗」
   （角色盘点）／「AI 检查中，请勿关闭弹窗」（AI 检测）／「AI 推演中，请勿关闭弹窗」
   （剧情推演）。首次生成与「换几个」重抽共用同一 busy 态，两态同提示。
2. **book.html 同批补原型**：正在写（plot busy）、盘点中（sc-s2）、抽卡在途（sc-s10）三处
   busy 态补 `.no-close` 行；原型 CSS 补 `.pick-busy .no-close`（11.5px faint，容器既有
   flex-column 纵排）。
3. **只作文案提醒**：不新增状态档位/胶囊形态/提示语气（info/ok/warn/err 词表不变）；不改
   任何弹窗的可关闭行为与守卫语义（「生成中允许关闭」既有口径不变，两侧 delta 已括注）。
4. **例外**：分卷规划台手写页生成盒（VolumePlanModal）不加提示——其设计口径是「生成在后台
   跑，关掉它也不影响」，同屏再加「请勿关闭」会自相矛盾。
5. **词汇**：`book.css` 新增 `.no-close`（11.5px faint）与 `.pick-busy.col` 纵排变体（含
   `.col .none` 12px faint 层级）；C端局部、不触共享段；零新增令牌/字号档位/胶囊形态。

---

## 章纲右栏撤「AI 起草」行（c-og-ai-draft-retire，2026-10-01）

`book.html` 右栏章选卡（`railChapter`）撤「AI 起草」能力行（原剧情推演与补全缺失字段之间的那枚 `ra-step`）：功能与「拆章」（卷纲产出章纲四段排上）＋「补全缺失字段」（按缺口补齐其余格子）重复，2026-10-01 用户拍板退役。实现（`AiAssistPanel` og 页签）同批撤行，章纲页签动作区六行变五行；零新视觉词汇（纯撤行，`ra-step` 既有档位不变），不触共享段。`railChapter` 在 parity 页集内，原型与实现同批撤行，基线自然对齐。原型中更新通知 changelog 的历史句「提升章纲 AI 起草的稳定性」为过往版本记录，不随功能退役改写。
## c-zhuque-mark-band：朱雀正文标注带化（2026-10-01）

改 `book.html` 朱雀标注演示＋CSS 同批；实现 `zhuqueMarks.ts`/`book.css` 对齐，偏差逐项登记：

1. **带尾单章**：连续同判定的非空段聚合为标注带，只在带尾段挂一个章（演示＝2、3 段
   连续疑似成带、章挂第 3 段）；原「每段一（含常驻百分数）」退役。原型 `applyZqMarks`
   demo 数据改 `[2,3,4]`＋`tails` 集合，实现侧为 `bandTails()` 数组相邻分组。
2. **人写段静默**：人写段无章无底色（人工占比由标题区结果条承载）；原型删除 `[1,'ok']`
   演示项与 `.zq-mark.m-ok` CSS，实现侧删人写章分支＋`m-ok` 孤儿类。
3. **置信度收悬停**：章文本只写判定词（「疑似」「AI」），百分数经段落 `title` 属性悬停
   可查（原型/实现同款：着色段逐段挂 title）。
4. **stale 维持现状语义**：段落无底色（只挂 `.zq-stale` 单类）、章灰变体；`book.css`/
   原型删除永不命中的死选择器 `.editor p.zq-stale.zq-warn, .editor p.zq-stale.zq-err`
   （清理性质，无视觉变化）。
5. 底色荧光笔式（`zq-warn/zq-err` 线性渐变）零改动；design:check parity 页集不含
   workbench 屏，本变更无自动门禁，以 ADJUSTMENTS 登记＋真机验收背书。

---

## 章纲右栏「AI 帮写剧情」改名「剧情抽卡」＋行重排（c-plot-draw-rename-lead，2026-10-01）

`book.html` 右栏章选卡（`railChapter`）：「AI 帮写剧情」行改名「剧情抽卡」（行描述不变）；行序调整为 剧情抽卡①／盘点出场人物②／剧情推演③／补全缺失字段④／与卷纲冲突检测⑤（2026-10-01 用户拍板：进页签最高频是给剧情出候选与盘人）。实现 `AiAssistPanel` rows 数组同批改名重排；零新视觉词汇（纯文案与排序），不触共享段。testid `og-plot-draw`／`og-cast-review` 等内部锚点不变。

## 「写作 N/Y 章纲」徽标把归档章计入（c-og-badge-archived-confirm，2026-10-01）

`book.html` 四处判定补「或已归档」，与实现新口径一致（归档＝章纲已定稿，后端单列生命周期
confirmed 被归档覆写，展示层投影）：①`updateModNav` 徽标计数；②树行 dot（归档章黄点→绿点，
与既有「已归档」tag 并存）；③删除盘点 chips（归档章「章纲草稿」→「章纲已确认」）；
④卷卡「去配章纲」firstPending 定位跳过归档章。种子数据（c2＝已归档＋已确认）下新旧规则
像素零差，design:check 基线不受影响；零新视觉词汇（复用 dot-ok／「章纲已确认」既有档位），
不触共享段。
## 朱雀额度本地台账（c-zhuque-quota-ledger，2026-10-01）

model-config.html 不在像素 parity 基线内（同 c-zhuque-ai-detect 登记），本批为内容位替换，
零新样式。只动 `model-config.html`：

1. **已配置态 `zg-stats` 中间统计卡**：静态「50 万 token / 月 · 免费额度（以腾讯云控制台为准）」
   →「12,340 / 50 万 token · 本月已用 · 本地估算，以腾讯云控制台为准」（本地台账月度聚合，
   含整章检测与连接测试消耗；`.st` 结构、mono 数字档、11px 说明档不变，卡数三不变）。
2. **口径**：「本地估算」为必须词——同 Key 在他处消耗、朱雀网页版试用不计入本地台账，
   腾讯侧按月重置时点未知；「查看用量 ↗」外链保留为权威口径。
3. **响应缺 usage 块的防御臂**（版本偏差）：实现回退渲染原静态额度卡内容，不引入「—」
   占位（`zhuqueConfig.test.tsx` 既有「—」单节点锚与卡片无「—」断言不可撞）。
4. **存量 lint 修复（门禁解锁）**：`#zqBadge` 文案「✓ 连接正常」→「连接正常」——✓（U+2713）
   命中 design-lint emojiRegex（\u2600-\u27BF），自本原型入库起 design:lint/design:check
   即存量红（HEAD 实证 exit 1）。状态语气由 `.badge.ok` 底色表达，字符冗余；实现侧
   ZhuquePanel 的「✓ 已配置」在 src 冻结观察范围，不在本次扩围。

## c-retire-continue-writing（2026-10-04）

- AI 续写（右栏「续写建议」卡与文末续写块）全链退役：原型 :1094 续写建议卡删除、railProseSub 副标题与右栏脚注去「续写」。条目 88/138 为退役前的历史登记，保留存档。顶栏「续写」（条目 638）为导航功能，不在退役范围。

## c-archived-readonly（2026-10-04；同日三轮拍板修订为两路径）

- 归档章只读＋两条修改路径：**小改＝横幅「恢复编辑」**（unarchive 直改，不转存旧稿）、**整体重写＝「重写本章」**（操作页签，重写卡属操作页签域未入本原型）。「解除只读」弹窗（modalUnlock）整块删除（AI 写入工具确认即解锁的旁路不复保留），btnAi 点击的归档分支与 unlockConfirm 监听随删；renderChapter 对 btnAi 补归档禁用＋title。
- readonlyBanner 文案对齐应用侧两路径口径（原「可在版本历史中恢复后重新归档」），并补「恢复编辑」按钮（id=unarchiveBtn，点击 ch.archived=false 走 persist/renderTreeAll/renderMiddle）。不涉 parity 基线屏（workbench 屏用非归档章）。

## c-retire-selection-transforms（2026-10-04）

- 选区加工的「场景扩写」「压缩啰嗦段落」两卡退役：原型两卡行删除、右栏脚注去「扩写/压缩」。去AI味单卡保留（反AI红线家族落点）。顶栏「续写」（条目 638）为导航功能不受影响。


## c-chapter-draw-retry-material（2026-10-05）

- **拆章抽卡 busy 态增阶段进度列表——产品超出原型项，不进 `book.html`**：照 c-chapter-plan-ai 收编实况更正（`book.html` 拆章弹窗只收样式＋空壳 `#split-body`，design:check 无拆章屏用例）与 c-chapter-plan-guards 先例（原型未覆盖在途态 → 登记偏差），本批只登记不补 DOM（2026-10-05 用户拍板「照先例登记偏差」）。
- 阶段列表**复用既有 `.ex-steps` 词汇**（`li/b/em/em.ok`＋`ra-spin`；组件本身有 `preview.html`／`pages/*.html` 原型基准），零新增 CSS 族、零新增状态档、零裸 hex；阶段文案终稿＝**「读卷纲与设定／推演 3 个方向／自查与评分」**（design-language §13 口径，无内部术语）。
- 不触两端共享段（`.ex-steps` 定义在 C端 `src/design/book.css`，非 base.css），无需 `design-cross.mjs`。

## c-api-config-vendor-defaults（2026-10-05）

- 供应商默认值预填（2026-10-05 拍板，**反转** 2026-09-06「URL 不预填」）：新增「模型名称」一级字段（`cfModel`，Base URL 与 API Key 之间；创建态显示、编辑态隐藏——模型名称属创建表单，编辑沿用已存值不施加预填）。选已知供应商或切换接口格式按 `VENDOR_DEFAULTS` 登记表预填 Base URL＋模型名称（DeepSeek 全量＝`https://api.deepseek.com`＋`deepseek-v4-pro`；其余供应商按官方文档核对登记 URL、无据模型 id 留空；openai-compat 无登记值整体不预填）。覆盖规则＝字段为空或仍为预填值才随选择更新、用户手改不覆盖（`applyPreset`）。旧「URL 一律不预填」注释三处（FORMAT_LOCK 处、vgrid 点击、fmtSeg 点击）随拍板更新。不涉 parity 基线屏默认态（弹层为交互形态，口径以本条为准）。


---

## 追加（c-prompt-pack-client，2026-10-05）

**book.html 右栏新增「写作能力」四态卡（rail-pack）**——提示词包分发链的 UI 面：

- 已就绪＝整卡隐藏（全静默，右栏与现状逐字节一致，parity 不受影响）；
- 四态经底部新增 demo-bar「写作能力 · 5 态」切换演示：未登录（去登录）／获取中（accent
  呼吸点行内忙点，不弹 toast）／失败（重新获取＋复制诊断信息）／档位不够（该能力随 MAX
  提供→去升级）；
- 全部复用既有 token（--border/--surface/--muted/--accent）与 .ai-locked 卡几何，
  无新组件形态、无新语气档；pk-breath 呼吸点同「流式生成中」语义家族；
- 用户可见名词统一「写作能力」（§13 已登记），「提示词包/manifest/验签」不进 UI。


## c-tier-gating-completion（2026-10-06）

- **文风右栏「蒸馏我的文风」行归 MAX**（四档终拍 10-05/10-06，原型 :33「蒸馏＝会员功能」旧口径退役）：标准档及以下呈 maxlk 锁视觉（`AiWriterAssistant` 行契约——保持可点，点击经后端 403 走统一升级出口，不置 disabled）；MAX 无锁。原型「量化参数（会员）」措辞随拍板读作「MAX 专属」，原型文件不改。
- **拆章手写卡「AI 看一眼这一章」免费档点击拦截**（chapter-review 标准起，tier-plan-four-tiers 3.2 收门的落地半边）：免费档点击不发起请求，走全局升级引导（member-block → UpgradeModal）；卡面摘要行「需开通」胶囊保留。原型 book.html 本无此按钮（实现侧能力，ADJUSTMENTS :1180 在途置忙条目同族），无需改原型。

## c-prompt-pack-onboard-modal（2026-10-07）

**写作能力引导弹窗（首装/更新确认/手动）＋账号菜单入口升级**——提示词包「获取/更新」
从全静默改为作家看得见的显式流程（用户拍板 2026-10-07）：

- **list.html 新增弹窗五变体**（demo-bar「写作能力弹窗 · 5 态」切换演示，非基线；
  「立即更新」演示交互＝直接切「更新进行中」锁定变体，不关窗——产品实现为同一状态机
  内 confirm→running 迁移，e2e 钉「点确认不关窗、转正在更新写作能力＋进度」）：
  首装进行中（标题「正在准备写作能力」＋分步行 检查版本/下载能力包/校验安装，当前步
  accent 呼吸点；**进度期锁定**——X 钮禁用、无 footer 退出出口，完成才提示可关闭
  ＝用户 10-07 二次拍板，推翻初版「可随时关窗」；三次拍板补文案明说「期间不能关闭
  此窗口＋预计 1 分钟左右，网络较慢时可能需要几分钟」，首装/更新同口径，标题分诊
  正在准备写作能力／正在更新写作能力）／更新确认（「当前 v5 →
  最新 v6」＋「暂不更新/立即更新」）／已完成（ok 行「v6 已安装完成，AI 写作可以使用
  了」＋「开始写作」）／失败（warn 行＋「复制诊断信息/重新获取」）。产品实现为单实例
  PromptPackModal（mode×stage 状态机，design D7），此处并列变体供评审。
- 进度呈现＝**分步行而非百分比**（design D4：包 ~300KB 秒级，慢在 S端 冷启动等待，
  分步行是真实瓶颈的诚实表达）；pm-breath 呼吸点与 book.html pk-breath 同语义家族；
  复用 .mcard 骨架与既有 token，无新语气档。
- **账号菜单「数据」组新增「写作能力」项**（list.html + book.html acct-menu 各一处，
  与「模型配置 · API Key」同行规）：hint 三态＝已就绪 vX／未就绪／有新版本（原型示例
  取「已就绪 v5」）。实现侧 AcctMenu foot 的 am-pack 小字行（c-prompt-pack-client 所
  加）随本批退役——产品入口升级为完整菜单项，原型 foot 本无该行无需删除。
- 词汇延续 §13：统一「写作能力」；「提示词包/manifest/验签/换钥」不进任何文案；
  动作词「立即更新/暂不更新/重新获取/开始写作」全动词。

## c-toast-dismiss（2026-10-07）

**全站 toast 默认 3 秒自动消失＋× 手动关闭，sticky 常驻机制退役**（用户拍板 2026-10-07；
起因＝内测投诉章工作台两条回执泡泡永不消失且无法关闭）：

- **list.html toast 示例尾部补 × 关闭钮**（`.toast-x` 原型局部样式，含 hover 变亮；图形用
  close path，`aria-label="关闭"`）；演示自动移除时长 2400→**3000** 对齐新基线（此前演示时长
  非规格值，未登记过偏差）。
- **实现侧 × 走内联样式**（先例＝toast 内撤销/补救 action 按钮的 inline style），不入
  `@cross` 共享段、不新增全局类；与原型 `.toast-x` 的差异＝**无 hover 变色**（内联做不了
  `:hover`，与既有 action 按钮同口径），键盘焦点指示走全局 `:focus-visible` 兜底。
- 剧情采纳回执的「撤销」入口随 toast 存活（3 秒窗口内可点，超时/× 即失）——c-plot-split
  拍板②「撤销入口常驻到下一次编辑」口径退役，主 spec 已随 change MODIFIED。
- **补丁（同日评审轮）**：① list.html `.toast` 补 `pointer-events:auto`——对齐 model-config.html
  先例（该文件此前漏配；list.html toast 原为纯文本未暴露，本批 × 是其首个 toast 内交互钮）；
  ② demo-bar 增「toast · 3 秒自消＋×」演示钮（非基线，先例＝写作能力弹窗五态 chips），供评审
  一键验 × 与 3 秒自消（此前只能走书卡「完本」动作触发）。

## c-chtab-confirm-bubbles（2026-10-08）

**章工作台页签行新增三枚「待确认」计数泡泡**（用户拍板 2026-10-08；交互原型 drafts/ai-novel-c端-归档待确认页签泡泡.html 先行过目）：

- **book.html 页签行**：「设定」加 `pill pill-count pill-accent` 裸数字（5＝设定+物品+认知三域 pending，与页签内「全部采纳（N）」同口径）、「角色关系」同款（3＝关系域 pending）、「伏笔」`pill pill-count pill-warn`「该收 2」（台账该收了计数，规则与台账行标注同源）；均带 title（非视觉等价信息）。
- **配色裁决**：初议「微信红 pill」，按 design-language §5 规则 N6（红只表不可逆/即时生效；同页签行红色已被「缺 N 项」cnt.err 占用）改判 **accent**（本应用「下一步动作」色，与「全部采纳」主按钮同语言）；形态/出现/递减/清零自消行为维持拍板口径。**不做实底填充与新胶囊形态**——`.pill` 家族既有 role×tone 组合，零共享段改动。
- **book.html 补 `.pill` 基础家族样式**（`.pill`/`.pill-count`/`.pill-accent` 逐字对齐 base.css:156-164）：此前原型只有 `.pill-warn`/`.pill-new` 两个 tone 覆盖、无基础类，缺口 chips 处的裸 `class="pill"` 实为无样式渲染，本批顺带补齐（不影响 parity 已登记存量红）。
- **默认 parity 种子（未归档态）不出现泡泡**——泡泡是归档收口后的条件态；book 屏四例 parity 为存量红（4.71%/2.901%/2.76%/~2.7%），归 `c-book-parity-rebaseline` 专户，本批不新增门槛。原型页签行的存量 IA 漂移（「章档」tab 已退役仍在校）同样留归该专户，本批不动。
- **实现侧动效**：泡泡挂载 pop（scale+fade ~220ms，book.css 屏级 keyframes，先例＝.ai-streaming .pulse）；递减不做 bump（数字变化本身可见）；原型为静态不演示动画。

## c-char-ai-card-generic（2026-10-08）
**「角色」右栏新增「一键立卡」行（配角/反派上下文）＋卡区一行指引文案**（内测吐槽「主角能用 AI 帮配置、配角没有」的对称化；change＝openspec/changes/c-char-ai-card-generic）：

- **character-settings.html 右栏**：新增首行 `ra-step`「一键立卡」（`data-aiask="cardDraft"`，`data-od-id="ai-card-draft"`，外包 `#rowCard` 默认 `hidden`）——JS 在 `renderAiTarget()` 按上下文显隐：当前卡为**配角/反派**且人设/档案/认知任一有空格才出现，路人与主角不给行、卡满退场；desc 动态带当前角色名。既有四行 ra-idx 编号顺延 02–05（实现侧右栏行无编号，此为原型局部演示形态，与既有四行同口径不另登记）；ra-foot「这四行」改「这些行」并补「一键立卡只认配角与反派」括注。点击行为＝toast 示例说明（先出稿、采纳才写入）。
- **character-settings.html 卡区**：配角/反派卡且**名称与人设皆空**时，卡头下渲染一行纯文案指引「右侧『一键立卡』可以先为 TA 拟一稿——只补空格，采纳才写入。」（`data-od-id="char-ai-hint"`，`.opt` 既有提示样式，不可点——守「卡片上不放 AI 按钮」拍板；写名字或人设任一即消失）。
- **默认 parity 种子（主角选中态）零变化**：`#rowCard` 初始 hidden、提示行只在配角/反派空卡出现，本页既有 parity 快照不受影响；新行为条件态，验收走 e2e 钉子（`data-aiact="cardDraft"`）。
- **文案 §13 自查**：行名「一键立卡」动词短语；desc/foot/指引均无内部术语（门控/模板/manifest 等），提示行指向右栏出口。
- **顺带存量修复（本 change 截图时实锤）**：`character-settings.html` 的 `renderTree` 在
  `$('#charCount').textContent` 上裸取空引用——该元素已随历史改版移除，JS 行残留，
  file:// 打开首帧即抛 `TypeError` → 整页（含角色卡）从不渲染；因角色屏 parity 用例
  整体 skip，门禁一直没抓到。修复＝加 `if (cc)` 守卫一行（与同函数 `#treeCnt` 邻行
  同风格），不增删任何视觉元素。
- **原型截图**（本 change 目录）：`proto-default-protagonist.png`（主角选中默认态＝
  行隐藏、parity 零变化）、`proto-side-card-row.png`（配角有空格→右栏首行「一键立卡」
  显形、编号顺延）、`proto-side-card-hint.png`（清空名称与人设→卡区提示行显形）。
## c-chars-confirm-scope（角色面板：卡级保存与整项确认分家，2026-10-08）

起因＝内测吐槽「某个角色的设定保存 和 整体角色设定的确认 混一起，容易搞晕」。原型
`character-settings.html` 同批落笔，三处对齐（实现侧此前与原型各有偏差）：

1. **页脚提示改按当前档位出缺口摘要**（五态，`syncFoot()`）——原型的 `charGate()` 此前
   不分档（demo 恒按完整档列举），而真门禁是两档：未确认只查主角名称＋一句话人设。
   提示若恒按完整档报缺口，会把"点了能过"说成"过不去"，故按 `UI.confirmed` 分档；
   缺口卡行统一 `gapLine()`（类型＋名称＋缺失项，超三项缀「等」，多卡缀「（共 N 张卡）」）。
   文案（实现侧逐字同源）：无主角「确认「角色」要先有一位主角——在人物卡上把谁点成主角」；
   首档缺项「还差：主角《X》缺 …（第一次确认只看主角）」；首档可过「主角写全了——第一次
   确认只看主角；配角、反派后补也行，改动会自动保存」；此后档缺项「还差：…（共 N 张卡）」；
   齐了「已确认 · 改动自动保存，可随时重新确认」。**此项替代本页原先沿用的通用静态句**
   「高级项可后补 · 确认即计入进度」（该句仍是其余面板的常态提示，不退役）。
2. **已确认态主按钮文案「重新确认」**（`#btnConfirm` 随 `UI.confirmed` 换字）——原型此前
   只有「确认完成」一种字面，实现侧另有 ADJUSTMENTS #9「已确认面板按钮转保存入口」。
   本批把自动保存制面板（角色 / 伏笔）从该条里收窄为例外：改动即时落库，按钮真正做的是
   重新确认（角色＝重跑门禁＋前移指纹、伏笔＝快照指纹），故用「重新确认」并同步回执
   「已重新确认」；表单制面板（简介/题材/世界/主线/文风）维持「保存修改 / 已保存」。
3. **卡头保存态加对象限定词**：`ch-side` 的保存态由「已自动保存」改「这张卡已自动保存」
   （四态同模板：saving/saved/dirty/failed 词汇与档位不变）。位置本就在卡头（原型即如此，
   实现侧此前漂到卡区上方独立一行，本批移回并与主角徽标/合并·删除同列）——加限定词与
   归位共同承担"这是这张卡的状态，页脚那句才是整项"。

## c-retire-prompt-polish（2026-10-08）

**生成正文弹窗撤「AI 润色」按钮（提示词润色链退役）**——原型无此按钮，本次是实现侧回归基线：

- `book.html` `modalAi` footer 本就只有「取消 / 生成正文」两个动作（无润色按钮、无两段式文案）
  ——两段式「AI 润色」是实现侧扩展且此前未登记；本次撤按钮后弹窗 footer 与原型逐字一致，
  **无需改原型**。
- 弹窗内其余实现侧元素（徽标、「刷新提示词」、「存为本章提示词」、底部引导句）仍是已登记
  的实现侧偏差；本次只改徽标口径：`未润色/已润色` → **`本次组装/本章已存稿`**（语义不变：
  未落库的本次组装稿 / 已落库存量稿；`ai-raw-tag`/`ai-polished-tag` testid 不变，供 e2e 钉）。
  选词对照 §13：避开「润色」一词（能力已退役），用作家日常语「组装/存稿」。
- 正文页签右栏 AI 助手作用域行（「本章提示词 自动组装/已自定义」）与 toast 语气档均不变；
  剧情改动软提示文案改为「提示词还是旧版、没带上新剧情——可以刷新提示词」（出口＝弹窗内
  「刷新提示词」，原「去重新润色」出口随链退役）。
- **标准层待回填（设计侧）**：`docs/ux/design-language.html` 的 A3「组装审阅形」（「先生成可读中间物 → AI 润色 → 用户过目编辑 → 才真正执行」）与 N7 行、`docs/ux/audit.html` S5「PRO 提示词闭环」（「AiModal 两段式 → 流式 → 质检横幅」）仍以两段式为例实例——
  实现侧不擅改标准正文（CLAUDE.md：只写 client/），此处登记待设计侧下次触碰标准时把例实例改为**组装审阅形（单段式）**：组装 → 过目/编辑 → 生成，中间不再有 AI 改写步骤。
- **弹窗保存行引导句按实现改正（同批发现）**：原句「直接生成＝这一版只用于本次，存下来则本章以后每次生成都用它」与实现相悖——`POST /write` 历来把本次所用稿落库为本章提示词行（回归钉 `test_override_still_wins`）。改为「点「生成正文」＝本次用的这一版同时记为本章提示词，只想先存不生成用「存为本章提示词」」；同一口径已同步进 `prose-writing` 与 `workbench` 的 spec delta（原「不回写持久化提示词」「仅用于本次生成」表述更正）。属实文案纠错，无新形态、无新语气档。

## c-genre-flavor-promise-only（2026-10-08）

**「常见口味」胶囊行为收窄：只给 02 一句起点＋再点取消**（用户拍板 2026-10-08；起因＝内测连报「选题材和下面一堆要选要填的联动了，这里不需要」「选中的框无法取消」）：

- **genre-signup.html 口味交互 JS 重写**：点选只写 02 起点句（`GENRES` 补 `note` 字段，五句与实现 `GENRE_FLAVORS[].promiseNote` 逐字同源）＋单颗高亮；再点同颗取消（起点句没动过才还原点前值、作者改过只清高亮，与实现同口径）；不再渲染 03/04/05 联动（`forbid/cost/bf` 字段与 `renderGenre` 退役）；初始化改空态（无选中、吃苦指数「—」，对齐实现「未设」显示）。toast 文案随行为改（「已按「X」给出「主要看什么」一句起点，可改；再点一次取消」／「已取消「X」起点」）。
- **五颗胶囊补 `title`**＝「给「主要看什么」一句起点，可改；再点一次取消」（§13 动作词口径；对齐实现）。
- **实现侧**（GenreSettingForm.tsx）：`applyFlavor` 只写 `core_promise`+`promise_note`、`flavorKey` toggle、回执携带起点全句（接棒 ①b 长回执回归钉载体）；撤销快照含高亮态。零 CSS／共享段改动，`.cap on` 选中态复用，像素 parity 无影响。
- **存量漂移注明（不修）**：该原型 01 格仍是老 IA（口味胶囊行挂在「01 题材」下、无题材目录两级选择器），与实现「口味胶囊在 02 格、01＝目录 Cascader」不符——此漂移早于本批存在，属原型老化，本批只改交互语义不重排 IA；后续原型翻新专户处理。
- **二轮补充（同日）**：作者已写的内容，胶囊**不覆盖**——点选/切换前按「当前句是否为任一颗的起点原句」判定（不依赖高亮，覆盖保存后重进面板高亮丢失的态）；非起点句的既有内容一个字不动＋toast 提示出路（「想用起点先清空那句」）。原型交互 JS 与实现同口径；取消手势（再点同颗）不受影响。

## c-chars-stale-reconfirm（「内容有变 / 重新确认」状态链收口，2026-10-08）

起因＝`c-chars-confirm-scope` 收尾复核：第三态「内容有变 · 待重新确认」这一段同屏两处结论打架
（徽标 warn 与页脚「已确认」＋绿色标注并存），且角色的存档状态**不会自愈**（点「重新确认」后
徽标要刷新页面才恢复；伏笔同场景是即时的）。原型同批落笔：

1. **`character-settings.html` 补 stale 模型**：新增 `gateSnapshot()`（后端 `gate_fingerprint`
   的同构简化版：非路人卡门禁六项按卡序拼接）＋ `UI.snap`（确认/重新确认时快照）＋ `isStale()`。
   **徽标与进度的降级判据由「门禁不齐」改为「内容有变」**——与实现一致（门禁不齐只是点下去
   会被拦，不等于存档过期；实现侧权威是服务端 `stale`）。演示行为随之更真：确认后徽标为
   「已确认」、页脚同时点名未齐的门禁缺口（此前 demo 一确认就显示「内容有变」，把两件事混说）。
2. **页脚让位（两原型同口径）**：内容有变期间页脚不出现「已确认」表述，改
   「内容改过了——点「重新确认」即可，改动已自动保存」；**缺口优先**——有缺口时先说缺口
   （那才是点下去会被拦的原因）。实现侧同步收掉了页脚那枚绿色「✓ 已确认」标注在 stale 期的渲染。
3. **`foreshadow-settings.html` 页脚三态**：`#hookOkNote` 由静态句改为按
   「内容有变 / 已确认 / 未确认」换字（未确认态文案不变，parity 首帧不受影响）。
4. **演示可达性说明**：`character-settings.html` 的演示书门禁本就有缺口（配角缺六项），
   故「无缺口 + 内容有变」那一句在 demo 里点不到（页脚按缺口优先显示）——该分支由实现侧的
   单测与 e2e 钉（`settings-forms` 角色链：改内容 → 双处内容有变 → 重新确认 → 双恢复）。
   重新确认后恢复口径（`重新确认`＝快照跟上最新内容）在原型 todo 与实现同步。

## c-rail-tier-badge（右栏 AI 助手卡头收口＋升级弹窗按档位，2026-10-08）

起因＝PRO 作者报「我已是 PRO，写作页仍让我升级 PRO」：卡头那句「标「需开通／需 PRO／需 MAX」的行按套餐逐档解锁」判据含 MAX 专属 key（对 PRO 恒真），且卡头 PRO 徽标写死。用户拍板：**说明文案直接去掉（锁定行自带行内 hint）＋卡头角标跟套餐走**。原型同批落笔：

1. **`book.html` 两处 AI 助手卡头**：`plan-badge` 由写死「PRO」改为随档位（`only-pro`＝「PRO 会员」／`free-mode`＝「免费版」，用既有两态机制）；删 `rh-t` 里的两态副行文案（「你的 PRO 已包含 · 只加工你写的，不代写」／「标「需开通…」」），卡头＝角标＋标题；`rh-t span.only-free/only-pro` 三条 CSS 退役。页脚两态同文收成一句（免费态尾部那句说明文案退役）。
2. **免费态统一升级出口**：og 卡补 `ra-upgrade` 块＋`#btnUpgrade3`「升级套餐」（`free-mode` 显示）——`design-parity-book` 的 `modal-upgrade` 例本来就点这个 id，此前原型无此元素。行内 `ra-hint` 五处改与实现同源的长口径（「需开通（标准档起）／PRO 专属／MAX 专属」，实现单源＝`lib/features.upgradeHintOf`）。
3. **存量偏差（登记不修）**：`modalUpgrade` 原型仍是 PRO 单档文案（标题＋三行权益），实现已按 `tier_required` 出标准/PRO/MAX 三套口径——`modal-upgrade` parity 例的差带会因此扩大，`book.*` 基线待随 `DESIGN_PARITY=1` 重录（change tasks 3.2）；卷选中栏的「PRO 功能／升级 PRO」卡（`#railVolume`）是更早的过时段（卷纲屏已迁 storyline.html），本批不动。
4. **应用侧同步（不新增视觉词汇）**：`lib/features` 补档位短名单源 `tierLabel`（`upgradeHintOf` 内部也改用），四处档位徽标（抽人锁卡／规划台「铺空缺」／粘贴文风样本／量化页签）不再写字面量；卡头副行新增功能性注记槽 `statusNote`（朱雀显示开关关闭时注明「朱雀检测已关闭 · 其余可用」，功能状态优先）。

## c-lossless-upgrade（2026-10-08）

**新增 `upgrade-carry.html`（书架首屏「带回告知卡」四步，2026-10-08 立项稿自 drafts 移入）**：
升级首启、登录后书架上出现「把作品和模型配置带过来」告知卡——两块平级清单（作品名+字数／
模型配置条数+名称）→ 同意 → 锁定进度 → 完成点确认。底部 demo-strip（8 态＋「排入能力包
弹窗」队列演示）为非产品 UI，先例＝model-config.html demo-bar，不进 parity 截图。

- **屏内构成**：告知卡/进度/结果（正常与不完整两变体）三种 `.mcard` 形态＋常驻行三态
  （完成 ok／稍后带 warn 含「本版不再提醒」／不完整 warn **无静默出口**）＋「⑥ 首次安装」
  态（无卡，只有写作能力弹窗，与现状一致）。复用 `.mcard`/`.notice`/`.mv-list` 与全部
  token，无新语气档（info/ok/warn/err）；两块清单用 `section/h3/ul/li` 语义结构。
- **与既有屏的关系**：appbar/书架外壳复用 list.html 同款（导航链到 index/model-config），
  本文件独立成页只承载首启编排；书架空态（`#none` 态）沿用 list.html 的 `.bk-empty`。
- **不完整变体**（`#partial`）：警示块（warn-soft 底）＋按钮组「先这样，开始写作／重新带
  一次」；确认后常驻行持续提醒且不提供「不再提醒」——数据完整性提醒不可静默（用户拍板）。
- **双端影响判定**：仅 C端、不触 `base.css` 令牌与 `pill/notice/sk/panel/f-err` 共享段
  （proposal Design Impact）→ 无需 design-cross；「设置 › 本机旧版本数据」为本版新增入口，
  实现侧同批建页，原型未建模其内部（后续如需再补登记）。

## c-prose-model-select（「AI 生成正文」弹窗按次换模型，2026-10-08）

用户口径（2026-10-08）：「生成正文的弹窗页面，需要增加一个作者可以选大模型的下拉选项，
选了哪个大模型就用哪个大模型去生成正文，方便作家规划的时候用一种模型，生成正文的时候可以更换。
前提是模型配置有多个模型可选，可以跨模型供应商」。

1. **`book.html` `#modalAi` 增「生成模型」选择位**（置于提示词块之后、底部提示行之前）：
   触发位＝`.input` 触感 + mono 文案「配置名 · 模型名」（默认本书模型），旁挂 chevron 图标；
   弹层＝按配置分组的模型清单（组头＝配置名 + 供应商 mono 小字；组内模型行单选、选中态
   accent；绑定行尾注「本书模型」）。标签行说明「仅本次生成生效，不改本书模型」
   ——与设置页「设为本书模型」（持久、全书生效）显式区分。
2. **词汇复用＋入册三词**：复用 C端 model-config 作用域的 `.mp-*` 组合框＋弹层族
   （`.mp-wrap`/`.mp-panel`/`.mp-list`/`.mp-item`/`.mp-cur|on`），本次新增并登记
   **`.mp-trigger`（触发位）/`.mp-group`（配置组头）/`.mp-flag`（本书模型标记）**；
   `.mp-item` 由 block 改 flex（容纳尾注），仍只用既有 token 与字号档（11.5/12/12.5px），
   无新语气档、无第四种胶囊形态、**SHALL NOT** 用原生 `<select>`/optgroup（intro-genre-settings 口径）。
3. **形态差异登记**：原型弹层**就地展开**（静态演示更直观）；实现侧沿 `.mp-panel` 既有
   **portal 到 body + fixed 定位**先例（弹窗 `.mcard` 滚动区会裁剪卡内浮层——model-config
   评审 P1 结论复用），且只在弹窗打开时挂载取数。原型内附演示 JS（展开/收起 + 点选改触发位，
   重开弹窗回本书模型）＝非基线演示件，先例＝写作能力弹窗五态 chips。
4. **不进 parity 截图的依据**：`#modalAi` 不在 `design-parity-book.spec.ts` 场景清单
   （workbench/volume/settings/modal-delete/modal-prefs/modal-upgrade）内，与设置页模型面板
   （ADJUSTMENTS #10「parity 排除」）同例；故本次无基线像素变更，`design:check` 预期零差异。
5. **可选项 < 2 时不渲染该行**（含本书模型共 1 个可选＝与今日弹窗逐字一致）——原型演示态
   含两个配置三个模型（深度求索 ×2 + 本地 Ollama ×1），仅示多模型场景。

**补丁（同日评审轮，四整改）**：① 弹层高度改由弹层自身承担——`.mp-panel` 加视口上限（`max-height: 360px`）＋整层滚动，`.mp-list` 收掉自带的 `max-height: 240px/overflow-y`（原实现多配置逐组累加后下缘落出视口、fixed 弹层拽不回来）；② 定位换共享助手 `lib/panelAnchor.ts`（`getBoundingClientRect` 的视觉值按 `html { zoom }` 折算回布局 px，并覆盖「模型配置页模型选择器」同一模式）；③ 弹层补 `aria-activedescendant` 指向选项 id（键盘停在哪一行对读屏可见）；④ 后端按次覆盖对改与本书就绪同一谓词（`config_key_usable`：Key 非空＋可解密＋最近连接测试非失败态）。原型侧形态不变（原型弹层就地展开、无 fixed 定位/zoom 问题），本条只登记实现侧收口。

## c-og-cast-role-hover（章纲出场角色胶囊：身份标＋悬停身份卡，2026-10-09）

用户口径（2026-10-09）：「章纲界面出场角色胶囊，每个角色要有标记 ta 是主角、反派、配角的
标记。鼠标放上去可以看到 ta 的基本信息，人设」。

1. **`book.html` `og-char-picker` 胶囊补身份小标 `.cast-role`**：chip 内 10px 小标，沿
   `.no-card`「chip 内小标」形制（10px 胶囊、padding 0 6px、margin-left 5px）；四档配色沿
   **角色类型色语言**（关系图 `.rg-node.role-*` 先例，修饰词同名复用）：主角
   `role-protagonist`（accent-soft 底＋accent-strong 字）／反派 `role-villain`（err-soft 底
   ＋err 字）／配角 `role-extra`（fg-soft 底＋muted 字）／路人 `role-ghost`（muted 虚线
   描边，对应关系图虚线节点语义）。无新状态色、无新语气档、无第四种胶囊形态档位
   （小标＝身份标签非状态，与 `CharacterManager` 卡头 `.badge` 的 ok/warn 状态档分开）。
   demo 种子五名：沉舟[主角]/老陆[配角]/银铎[反派]/老周[路人]/魏七[配角＋「新」标]，
   秦伯维持「没卡」标**不出身份标**（没卡名不出标不出卡）。
2. **悬停身份卡 `.cast-hover` 一族**（正名＋身份标 → 别名行（有才出）→ 一句话人设 →
   基础档案已填格（性别·年龄·种族合一行，其余逐行；空格不出行）→ 首次出场脚注（有才出））；
   卡宽 300px、限高 360px 整层滚动、`--shadow-card` 浮层阴影（沿 `.mp-panel`/`.acct-menu`
   先例）、长值行内折 2 行（line-clamp）；字号只用既有档（10/11/11.5/12/12.5/13.5px）。
   只读信息面，无编辑/跳转动作；档案字段标签取 `characterModel.DOSSIER_FIELDS` 单源。
3. **形态差异登记**：原型悬停卡 demo 就地按 `getBoundingClientRect` 视觉坐标铺 fixed
   （演示件，先例＝写作能力弹窗五态 chips 的演示 JS）；实现侧沿 `.mp-panel` 既有
   **portal 到 body + fixed**（`.og-pane` 滚动容器会裁切卡内绝对定位浮层）＋
   `lib/panelAnchor.ts` 的 `htmlZoom()` zoom 折算（大屏缩放层双重放大对策），开 150ms/
   关 150ms 宽限、Esc 收、滚动/resize 重锚、移出胶囊与卡即收。
4. **`role` 四档同标**（用户点名主角/反派/配角；role 闭集还有「路人」）：缺标会产生
   「没标＝配角还是漏标」歧义，故路人也标。别名胶囊按所属卡标同身份，身份卡正名位
   显示角色卡正名（名单里写作别名也能看到卡上正名）。
5. **不进 parity 截图的依据**：workbench 场景的章纲面板默认呈现查看态（`.fro` 逐名渲染），
   原型只建模编辑态表单（沿 c-character-intro ⑥「查看态 .fro 逐名渲染与编辑态 chips
   两态同词」先例，查看态不入原型）；且 `design-parity-book` 不在 `design:check` 矩阵
   （design:check 只跑 书架＋preview）。原型编辑态胶囊已同貌更新，基线诚实由
   design-parity-book A/B 对拍兜底（见 change tasks 4.5）。

## c-thinking-config（思考开关与强度可配，2026-10-09）

用户口径（2026-10-09）：「我觉得可以把是否 think 的开关拿出来，think 的 low-max 选项
也拿出来可配」。起因＝内测配 GLM（glm-5.3-flashx）连接测试 400：「该模型始终思考，
不支持关闭思考；请使用 low、high 或 max」——GLM-5.3 系列强制思考，`thinking.type`
仅剩 `enabled`，强度改走顶层参数 `reasoning_effort`（官方迁移指引明确 disabled 须改
enabled＋设 effort）。

1. **`model-config.html` `#modalConfig` 增两控件**（置于 API Key 之后、模型名称之前）：
   「思考模式」seg（开启/关闭，默认关闭＝现状语义）＋「思考强度」seg（低 low/高 high/
   深 max，默认低 low）。关闭时强度 seg 走 `.seg.lock` 灰置但保留已选值，重开即还原；
   开启时显示提示行（.cf-hint，组件同 model-config.css 同名类，原型内补样式登记）：
   「开启后模型先思考再作答，更慢、更耗 token；GLM-5.3 系列为强制思考模型，关闭会被
   端点拒绝。」控件为新增形态，不新增语气档/胶囊形态（复用 .seg/.label-row/.cf-hint）。
2. **形态差异登记**：需求确认时的预览稿把强度画成下拉（`[低 low ▾]`）；实现按弹窗既有
   设计语言归一为 **seg 分段钮**（与同弹窗「接口格式」seg 同构，三档全量可见、少一次
   点击），原型与实现一致，均非下拉。
3. **读数语义**：`readForm()` 增 `thinking_enabled`/`thinking_effort`（演示态默认
   false/low）；连接探针与生成调用按同一套参数下发（测试连接＝保存后的真实行为预演）。
4. **判定类不随开关**：JSON 判定/短答复类调用（卷规划等）恒关思考（volume-plan-ai
   口径不变），原型不建模该内部口径。
5. **同批补齐 c-api-config-edit-model 的原型挂账**：该 change 实现已合（#789，编辑弹窗
   模型选择位），但原型编辑态当时未同步（其 tasks「原型基线」在途）。本次原型编辑态补齐
   同一形态——模型字段双态渲染：初值＝已存模型列表首项、清单种子＝已存列表（meta
   「已存 N 个模型」）、已存初值视同手选（不被拉取/测试的默认选中覆盖）、占位文案
   「留空则保留当前模型；可从已存清单改选或手动输入」；编辑态 Key 重填后失焦同口径拉
   清单（raw 轻探针要明文 Key，未重填时被前置条件挡住，不阻塞改选）；保存改选值置首
   （其余已存项保序，截 100）；编辑态未重敲 Key 的「测试连接」用已存密钥测（不误报
   「请填写 API Key」）。

## Base URL 案例引导（2026-10-09 用户反馈）

用户口径：「文案要有引导，不是大模型供应商的标准接口的。需要有个案例，要用户提供
baseurl 到什么程度，要有个案例。」——中转站/自建网关用户不知道 Base URL 填到哪一截
（内测 405 案：填成控制台网页；社区常见误带 `/chat/completions`）。

1. **`model-config.html` `#modalConfig` Base URL 下新增案例提示行**（随接口格式切换、
   ollama 不显——本地服务有专属占位与说明）：openai 格式＝「填到『域名＋版本段』为止：
   标准接口如 `https://api.deepseek.com/v1`，中转站/自建网关如 `https://你的中转域名/v1`；
   不要带 `/chat/completions`，系统自动拼接。」；anthropic 格式＝「填到域名即可（系统
   自动补 `/v1`，误带 `/v1` 也会自动剥掉）：标准接口如 `https://api.anthropic.com`，
   中转站/自建网关如 `https://你的中转域名`。」文案与后端拼接规则逐条对源
   （`_build_probe`：openai 拼 `/chat/completions`＋models 无版本段补 `/v1`；
   anthropic 剥 `/v1` 防双拼后自拼）。
2. **形态**：复用 `.cf-hint`/`code`（原型内补 `.cf-hint code` 样式登记），无新语气档；
   「OpenAI 兼容」供应商的 Gemini/反代引导行保持不变（两条提示互补：一条讲 URL 深度、
   一条讲兼容模版）。

## c-char-batch-import（角色批量导入：下载模版→Excel 填好→上传，2026-10-09）

- **character-settings.html 左栏**：「添加角色」旁新增次级按钮「批量添加」（`data-od-id="btn-batch-add"`，两按钮外包 `data-od-id="char-add-row"` 双列行）。按钮词动词（§13）；「批量添加」刻意避开 e2e `getByRole name:"添加角色"` 的 substring 匹配。
- **新增批量添加弹层**（`data-od-id="batch-modal"`，默认 `hidden`，不进 parity 截图）：单路径三步＝下载模版 →（Excel/WPS 填）→ 选择文件导入 → 预览确认。构成：说明行（含 AI 代替填写出口与「中英文列头都认」）、文件行（下载 .csv / 选择文件 / 文件名）、实时预览表（行内改名字/类型/补人设；行级状态徽标本地位 `.batch-st ok/warn/err`，语气 token 取现役 ok/warn/err——canonical 的 `.pill` 是关系语义档 kin/ally/foe，不复用）、字段说明折叠块（「字段怎么填？」，内容＝模版「填写说明」sheet 同源文案）、计数条＋取消/确认（禁用态随有效行数）。
- **口径钉子**：示例行「示例-」前缀标黄不计数；重名（库内/批内）标黄跳过、不覆盖已有卡；多主角标红禁确认；解析失败红条禁确认；类型不填默认配角（弹窗无默认类型选择器，五轮拍板）；确认回执 toast 报「建 N · 跳过 M」。原型确认只回执不改演示种子（parity 种子零变化）。
- **parity 影响**：默认态唯一新增像素＝左栏「批量添加」按钮（弹层 hidden）。角色屏 parity 用例（design-parity-book `settings-characters`）当前整体 skip（在案），不阻塞；解禁前须把按钮区纳入新基线截图。
- **原型截图**（本 change 验证）：`/tmp/an-chars-proto-shots/60-canon-batch.png`（弹层＋示例行全跳过＋说明块展开）、`61-canon-filled.png`（填好名单 建 2 张）；file:// 全程零 JS 错误。
- **文案 §13 自查**：「批量添加/下载模版/选择文件/建 N 张卡」均动词短语；报错文案带出口（「请用『下载模版』的格式」）；无内部术语。

## c-prose-gen-phases（生成等待呈现＋呼吸灯口径修正，2026-10-10）

- **book.html 生成态新增「等待呈现」**（`#genLine`，默认 `hidden`）：版心首行位置的行内文案＋accent 闪烁光标（`.gl-main/.gl-caret`）＋浅字尾注（`.gl-note`），随原型自包含引入样式（`.gen-line / @keyframes gl-blink`）；与正文同字体（`--font-display`）同首行缩进（2em）。**无框**——不用边框卡片/底色块（用户 10-10 反馈「写作区冒框突兀」）。
- **呼吸灯口径修正（同批）**：原「流式开始即起、只环 680 版心」→「**首个正文片段到达起**、环编辑区整片」——`.editor-wrap.generating` 承载 `stream-breath`（本基线的编辑区即 `.editor-wrap`；实现侧为 [编辑工具行＋正文区] 包裹层）。等待期（`.editor-wrap.awaiting`）不呈现环；等待/生成期占位「从这一章开始写……」退场。环为 box-shadow，SHALL NOT 动版式（流式写作位置不变）。
- **演示链**：`streamGenerate()` 改为「等待三阶段推进（节拍模拟服务端阶段事件，无环）→ 首字到达（行内退场＋环亮起）→ 流式写入」；等待期「停止」＝直接收尾（同产品语义）。
- **parity 影响**：book 屏不在 `design:check` 矩阵（在案）；默认态像素零变化（新元素 `hidden`），仅生成演示链中途可见。
- **验证**：file:// 直驱演示链实测——等待期 `lineShown=true / ring=false`；首字后 `lineShown=false / ring=true` 且正文开写；控制台零报错。截图：`/tmp/an-proto-shots4/bookhtml-awaiting.png`、`/tmp/an-proto-shots4/bookhtml-typing.png`。
- **视觉真值**：本特性界面底稿取**真实应用快照**（v0.31 写作页·编辑态）：`docs/design-c/drafts/ai-novel-c端-生成等待呈现-无框三变体-真界面原型.html`（变体 A 已拍板）；book.html 与真界面的存量漂移不在本条目范围。
- **文案 §13 自查**：阶段句为陈述句（「正在准备本章素材／正在组装提示词／模型思考中，等待首字」），无内部术语；动作出口＝既有动词按钮「停止」。

## c-style-rules-cap-align（硬约束上限对齐后端，2026-10-10）

- **`style-settings.html` `LIMITS`**：`rules: 5` → `rules: 100`——对齐实现 `style_model._MAX_RULES`（PR #825，评审 P3 整改：原型此前演示的正是修掉的那个形态）。背景（测试反馈「禁用词有数量上限」定诊）：模板/迁移把 ≈58 条通用反 AI 红线预填进硬约束，5 条上限使「加一条」在预填即恒隐藏（计数器恒「58/5 条」超限形态），作者加不了新红线；实现侧拍板对齐到 100。
- **预填不动**：原型预填的 5 条红线（题材默认演示内容）保持不变——「红线几条」的设计意图未变，只把**上限**口径与实现对齐；计数器随 LIMITS 呈现「5/100 条」，「加一条」恢复可见。
- **文案**：②硬约束 hint「（3–5 条）」两侧一致保留（本笔未动）。
- **parity 影响**：style-settings.html 不在 `design:check` 截图矩阵；无像素基线重录需求。

## c-update-strip-below-appbar（全局提示条挂顶栏之下，2026-10-11）

- **list.html / book.html / preview.html 的 update-strip 挪到 appbar 之下**（顶栏正下方、页面内容之上）：对齐实现侧挂载调整——顶栏（Navbar/书内应用栏）恒在窗口顶端，提示条只推内容不推顶栏（用户报修：书架屏「发现新版本」横幅把 48px 顶栏推离窗口顶）。原型注释同步（「所有屏顶端」→「顶栏正下方」）；条目 15 的「在 appbar 之上新增 update-strip 全局层」为当时口径，挂载位置以本条目为准（strip 样式、文案字面量、两版布局宽度口径均未动）。
- **parity 影响**：design-parity 书架屏 / 预览屏 / design-parity-book 三侧均以「有更新」打桩（stubUpdateNotice "update"）参加像素比对——原型不同步会产生整条横幅带的基线外像素差（总栈高虽不变，strip 与 appbar 互换位置）。本批同步后两侧 DOM 序一致（strip 均在 appbar 之后），横幅带对位恢复；其余区域零位移。
- **实现侧同批**：ClientShell 收编 Navbar（壳层骨架＝顶栏 → 提示条 → 内容 → 状态条）；/novel/* 壳层整组让位、NovelWorkspace 在书内应用栏之下补挂；openspec change 同名（client-update「更新提示条交互」补呈现位置口径）。
- **范围说明**：backup-restore.html 亦含 update-strip，但该文件是「更新通知两形态」修订演示稿（屏 5 演示先备份链路文案变体，非应用布局基线，不在 design:check/parity 矩阵），本批不动。
- **文案 §13 自查**：本批未新增/未改动任何用户可见文案。

## c-deconstruct-resilience（拆书管线韧性与调用预算，2026-10-18）

- **`ai-novel-c端-拆书.html` 创建页新增「思考档位」字段**（模型选择之下、探针门之上）：
  下拉三档——关闭思考（推荐，默认）/ 思考·低 / 跟随模型配置；hint 注明「强制思考的模型
  （如 GLM-5.3）不支持关闭，将自动以最低档思考运行」。产品依据：拆书是结构化抽取，
  思考与输出共用 max_tokens，burn 预算是截断/空响应的放大器（真机实证），且思考全在
  首 token 前是纯串行等待——档位放创建页让用户按书可选，任务级保存、续拆沿用。
  实现为原生 `select.input`（与创建页其他字段同构；模型选择保持 v7.1 的 mpick 下拉
  形态不变）。
- **文案 §13 自查**：字段名词动词化无内部术语（「思考档位／关闭思考（推荐）／思考·低／
  跟随模型配置」）；hint 为陈述句＋机制说明，无门控/SSE 类词汇。
- **parity 影响**：拆书创建页不在 `design:check` 像素矩阵（drafts 运行资产，非 parity
  基线屏）；无像素基线重录需求。共享段零触碰（仅用既有 field/input/f-hint 形态）。

## c-deconstruct-product-preview（拆书结果目录只读预览，2026-10-19）

- **`ai-novel-c端-拆书.html` 完成态结果目录**：文件名改为可点（悬停 accent 下划线），
  新增「预览弹层」——宽版 `mcard.rd-style`（min(760px, 94vw)）＋`pre.preview-md`
  （pre-wrap、超长滚动，只读呈现）；点文件名打开、✕／关闭／scrim 收起，勾选与出口
  摘要不受影响（stopPropagation）。产品依据：用户实拆 82 万字书后提出「盲选」痛点——
  建书/导出决策前要先看货；原口径「应用内不预览」翻面为「只读预览可以、编辑仍禁止」
  （openspec change 同名 MODIFIED「结果目录与出口勾选」）。
- **文案翻面两处**：目录树头「内容不在应用内预览」→「点文件名可只读预览」；
  底部提示「去哪看内容：…应用内不预览、不编辑拆解产物」→「看内容：点文件名即可在此
  预览全文（只读）…应用内不编辑拆解产物」。
- **文案 §13 自查**：「只读预览」「加载失败 toast 报错」为陈述句，无内部术语；弹层正文
  保留「原型示意」注记（真实内容为按需拉取的产物全文）。
- **parity 影响**：拆书完成页不在 `design:check` 像素矩阵（drafts 运行资产）；无像素
  基线重录需求。`rd-style` 为 C端 本地新增变体，不触共享段（与 `wb-style` 同段位）。

## c-import-direct（导入自有书 A 路原型，2026-10-18）

- **原型迁入 prototypes**：`docs/design-c/drafts/ai-novel-c端-导入自有书-原型.src.html` → `import-own-book.src.html`；产物 → `import-own-book.html`；构建/自检 → `build-import-own-book.py` / `check-import-own-book.py`；抓取物 → `import-own-book-captures/`。宿主仍是当前系统实抓（real.css＋8 段真实 DOM 逐字注入），未手绘近似。
- **第 2 步补章节级修正**（`import-own-book.html` 屏 1）：每章行加「不导入」→ 应用内确认弹层（列出第 X 章/书名/影响）→ 左扫描标「已忽略」并划线、右树移除该章、卷边界按活动章序重排；顶部「撤销」恢复。ok/warn/risk 三态：warn 显示具体问题可继续；risk 必须勾选「我了解质量风险，仍要导入」才放行。数据结构由绝对章号改为「活动章序＋卷范围按活动序派生」，避免忽略中间章后留洞。
- **第 3 步 A 路收敛**：只保留「直接导入（只带正文）」为可选卡；AI 拆书卡置灰「即将开放」不可点。直接导入卡明示 0 token、只在本机处理、不要求 Key、设定留空（简介自动识别）、代价（伏笔/钩子/设定变化不会带过来）。模型已配/未配、书架有空位/已满四态下 A 卡均可选，只有配额满禁用 CTA。
- **A 路成功落点**：新增成功弹窗「书已建好」→ 主 CTA「开始写第 43 章」、次 CTA「去核对设定」；工作台宿主文案改为「第 43 章待写」、中央「开始写第 43 章」，右栏两卡「本书设定留空」「第 43 章待写」并给「补主线/当前卷卷纲」清单。设定页回执改为 A 路口径（正文已就位、设定留空、简介自动识别），不再显示 B 路「7 项＋基线」。
- **原文标签**：右栏「第 43 章待写」卡加「原文 42 章」状态 pill；正文措辞用「原文」而非「历史章/导入章」；预览/章树的全量「原文」标签在实现侧按同一 `.pill` 词汇落地。
- **preview.html 同步**：目录状态加「原文」，概览加「原文 N」与「完本进度 authored」；与实现同批，避免 parity 仍按旧「已归档/草稿/拟定」三桶。
- **词表替换**：直接导入（只带正文）/ 原文 / 开始写第 43 章 / 去核对设定 / 写第 43 章前先补两件事 / 每章摘要（B 路后续）/ 10 项拆书产物（B 路后续）；界面不出现 `imported/frontier/baseline/pipeline`。
- **parity 影响**：`import-own-book.html` 是新屏，不在现有 `design:check` 截图矩阵；默认态不影响 list/book/model-config 基线。若后续纳入 parity，需新录基线并登记。
- **验证截图**：`import-own-book-shots/01-step2-risk.png`、`02-step2-excluded.png`、`03-step2-undo.png`、`04-step2-warn.png`、`05-step2-ok.png`、`10-13-step3-*`、`20-a-success-modal.png`、`21-a-workspace-43.png`、`22-a-start-43.png`、`23-a-settings.png`；file:// 全程零 JS 报错。


## parity 基线同步（2026-10-19，c-import-direct 同批）

`design:check` 原有 8 项存量红来自当前应用与旧原型的独立漂移，不是导入屏引入。本批按当前应用同步，使矩阵恢复 8/8：

- `list.html` / `preview.html` update-strip 改为当前静默升级文案「正在自动准备新版本 v0.13…」（去掉旧「发现新版本 / 去下载」按钮组）；`preview.html` footer 版本对齐 v0.19。
- `list.html` appbar 补「写作工具」下拉触发（当前应用已有，原型此前只有「我的作品 / 模型配置」）；工具栏随之对齐。
- `list.html` 免费额度条文案去掉「免费版」前缀、账号徽标按 `ainovel.member='0'` 显示「免费版」——与当前应用同口径。
- `design-parity.spec.ts`：update-check `current` 对齐 0.19；免费态 verify 夹具补 `project_limit: 1` 与 entitlement `max_projects: 1`（旧夹具缺这两项，应用会按不限量渲染，导致额度墙场景假红）。
- 验证：`npm run design:check` → **8 passed**；`design:lint` → 0 违规。
- 完本页脚/弹窗改用作者章口径（`作者章 N / N 已归档`；导入原文不参与完本计数），与 c-import-direct 的完本分母一致。
- parity 应用侧补 `/prompt-pack/probe` 已安装桩：真栈探测到未装包会弹首装引导，遮住整页基线（2026-10-19 复跑实锤 91% 假红）。

## c-deconstruct-monitor（拆书运行监控面板，2026-10-19）

- **`ai-novel-c端-拆书.html` 运行态升级为监控面板**（用户反馈参考外部拆书监控形态）：
  总进度条上补「批次 N/M · 卡片 N/M · 并发 N」摘要行；十维文字行换**进度条行**
  （em 文案口径不变：完成／进行中 · 归并 x/y／排队）；新增「速度（近 5 分钟）」摘要
  （成功/失败次数 · 平均耗时 · 吞吐 tok/秒 · 累计调用）与「最近」调用流水（时间/阶段/
  耗时/产出/成败，失败行红显原因 kind）；按钮区新增「测试模型」（复用模型探针）。
  数据源＝c-deconstruct-resilience 单元账（deconstruct_units）只读聚合，随详情
  1.5s 轮询刷新；v1 不做独立悬浮窗/折叠挂件（需 pywebview 多窗口，留后续拍板）。
- **文案 §13 自查**：「并发」「吞吐」「累计」为机制陈述词，无门控/SSE 类内部术语；
  失败原因直接展示 kind 英文原串（与失败面板归因同源）。
- **parity 影响**：拆书运行页不在 `design:check` 像素矩阵（drafts 运行资产）；无像素
  基线重录需求。`.mon-*` 落 index.css tools 段（仅令牌），`.pbar` 复用 book.css 既有类，
  共享段零触碰。

- **追加（同日）**：按「原型必须搭在真界面上」v3 配方产出**真界面基线原型**
  `ai-novel-c端-拆书监控-原型.html`——独立栈真跑本分支（vite:5291→uvicorn:8101，
  种子数据按 service 序列化形状直插 jobs＋units，82 万字/258 章镜像参考截图），
  真系统渲染后 Playwright 逐字抓取（real.css 276KB 无外部 url＋.app-shell），
  build 整段逐字注入、file:// 自检零报错；抓取产物入库 `monitor-captures/`
  可重放。手改的 `ai-novel-c端-拆书.html` 运行态注记保留（drafts 对齐稿），
  评审以真界面基线原型为准。

## c-import-direct 追加（分卷输入案例化＋新增卷去对半拆，2026-10-20）

- **「+ 新增卷」语义收窄**：只在无卷时一键建全量「正文」卷；已有卷时不再对半劈最大卷（原 addVolume 的
  `mid = start + floor(len/2)` 分支退役），改为聚焦「在第N章后分卷」输入框——分卷永远按作者输入的章号切，
  消除「机器按平均章节数瞎拆」的观感（用户 2026-10-20 报：258 章无卷书点新增卷出 129/65/64 参差数）。
- **分卷输入加案例提示**：placeholder「如：34」＋固定案例行「案例：输入 34 点「分卷」→ 第 1–34 章留在本卷，
  第 35 章起归入新的一卷。分卷永远按你输入的章号切，不会自动拆。」
- **引导文案残留清理**：gl-timeline 第 2 步「新增卷、选章加入、移出重归；无卷一键全部放入一卷」是任意归卷
  模型残留（切分点编辑器拍板时未同步），改为切分点口径；第 1 步「无卷全部待归卷」→「无卷从空开始手工分卷」。
- **实现同步**：ImportNovelModal 同批（受控输入＋禁用态＋回车分卷）；行为与拍板一致，`addVolume` 对半劈退役。

## c-pack-auth-selfheal 追加（写作能力弹窗认证失败变体，2026-10-20）

- **list.html demo-bar「写作能力弹窗 · 5 态」扩为「· 7 态」**：新增「认证失败」（packAuthFail）与
  「等待授权」（packAuthWait）两变体。
- **认证失败变体**：换钥 401（登录态失效）类失败——文案为完整独立句「登录状态需要刷新，请重新授权
  后再试。手写不受影响。」，**无「随时可以重试」后缀**（认证失败重试不会好，与被换掉的重试出口自洽）；
  footer＝「复制诊断信息」（ghost）＋「重新登录」（primary）。
- **等待授权变体**：点「重新登录」后直驱系统浏览器授权页（不导航登录页——登录页静默自动登录会把
  失效令牌用户自动弹回作品页，授权面不可达，2026-10-20 Mac 真机评审 P1 实锤），弹窗转等待态：轮询
  提示＋「取消」与「重新检查」（超时后的手动复查出口）双 ghost。
- **出口与 tier_denied→去升级同构**：按失败原因分派主出口，文案过 §13（动词按钮、无内部术语、补救
  带可点击出口）；不新增第四种胶囊形态，err 语气沿用既有 pm-warn。
- **非基线变体**：与既有五态同为 demo-bar 演示变体（收编前删除）。

## c-modelconfig-gemini-go 登记（供应商分组页签＋Gemini/OpenCode Go 方块，2026-10-20）

- **供应商区加两页页签**「官方厂商｜中转 · 订阅制」（复用接口格式段同款 .seg 形态，零新组件词汇）：
  官方页＝现有 8 家＋Gemini（「新」角标）；中转页＝存量「OpenAI 兼容」＋OpenCode Go 两张方块
  （通用／Claude 系，带副标与「新」角标）。设计稿（drafts）中的「待排期」方块（Go · Gemini／
  Go · GPT 系）**不实现不上页**（spec SHALL NOT），仅存在于设计稿表达后续意图。
- **页签切换不清已选**：切页仅改可见方块集，已选供应商与已填内容保持。过审设计稿在空表单上演示、
  未定义此细节，实现按 spec「切页不清已选」补全——属原型未定义行为的延伸，非偏差。
- **「OpenAI 兼容」引导文案收窄**：Gemini 官方兼容层地址句移除（Gemini 由专属方块承接），保留
  「手填模型 id」与「反代/转发地址」两句。
- **Gemini 思考提示句**：选中 Gemini 时思考行提示切换为「部分型号（Pro 系）始终会思考，『关闭』
  只对 Flash 系生效。」（厂商级提示，不受思考开关灰置影响）；思考档位「深 max」对 Gemini 按契约
  换算为 high 下发（调用层行为，UI 不增删档位）。
- **顺手修基线既有缺陷**：model-config.html 的 iconSvg 此前把裸 path 数据直接塞进 `<svg>`（缺
  `<path d>` 包裹），供应商图标一直渲染为空——本批修复，非本 change 引入的行为变更。
- **parity 影响**：model-config.html 不在 design:check 像素矩阵（矩阵仅 list.html），走
  design-vocab 词表 lint；新增样式全 token（accent-soft/accent-strong/border），字号仅用已登记的
  11px；共享段零触碰、免 design-cross。

## 2026-10-20 · 思考呈现（c-thinking-display）实现落位

- 认可稿原型（drafts/ai-novel-c端-思考呈现-原型.html，tk- 前缀 graft）落地为正式实现：组件类沿用 tk- 前缀，样式落 src/design/book.css（gen-line 块之后），视觉与原型一致（版心同列 680 相对列宽、accent 左缘、限高滚动锚尾）。
- 占位行让位：思考面板在场即隐藏 .gen-line（首个思考增量到达触发）；无思考增量维持既有阶段行。
- 收起条/回看抽屉/超时卡按认可稿文案与形态；超时卡由服务端错误 kind=thinking_timeout 触发。
- 与原型差异：无新增偏差（账目行同在回看抽屉头）。真机抽检清单见 change tasks 4.2（MiniMax M3.1 / DeepSeek / GLM 三形态各一章）。

## 2026-10-22 · 思考呈现面板顶距收口（真机反馈）

- **偏差**：实时思考面板 `.tk-live` 的 `margin-top` 由认可稿的 `30px` 收为 `0`（`client/frontend/src/design/book.css`）。认可稿原型 `drafts/ai-novel-c端-思考呈现-原型.html` 保持 30px 不动（按「只写 client/ 代码，不改 docs/ 下的规范与原型」）。
- **原因**：真机（5274 C 端）反馈面板与编辑工具行之间空档过大。编辑区 `.editor-wrap` 自身已有 36px 首行留白，叠加 30px 后合计约 66px；且首个思考增量到达、面板从「模型思考中」占位行（绝对定位 top:36px）换成流内面板时会下跳 30px。
- **落位**：面板顶边与占位行、首字后收起条（`.tk-bar` margin-top:0）同高，均为正文首行起点；版心同列 680 与面板宽度不变。
- **同批功能修复（非视觉偏差）**：面板模型名改为优先取本次生成的按次模型选择（c-prose-model-select），仅未换模型时才回退 `/ai-model`——此前弹窗换选模型后面板仍显示本书模型。

## 2026-10-22 · 正文纸面三层（c-prose-paper）

- **原型先行**：认可稿 `drafts/ai-novel-c端-正文纸张-原型.html`（A 连续纸＋白纸，独立栈真机抓取）；
  已按拍板收敛为单形态（B 固定纸／C 只标范围两种备选只留档在 change 的设计说明里，不进原型）。
- **本屏基线改动**（`book.html` 正文页签）：
  1. `.editor-wrap` 从「padding 36/72/120 + 透明底」改为**桌面**（`--paper-desk`，padding:0）；
  2. 新增 `.prose-paper`：白纸＋纸边距（上 56／左右 64～20／下 72）＋`inset` 纸边（不用 `border`，
     否则版心 680 会被吃掉 2px）＋投影；纸宽 `min(680 + 2×64, 100% - 24px)`，两侧恒留最小桌面缝；
  3. 新增 `.prose-frame`：680 版心外一圈 `1px dashed` 写字范围框，**仅 `.editing` 态可见**
     （原型默认查看态，框 `display:none`）；
  4. `.gen-line` 的 `top` 由 `36px`（wrap 内边距魔数）改为 `var(--paper-pt)`；
     呼吸灯由 `.editor-wrap.generating` 环改为环 `.prose-paper`（不罩工具行与两侧桌面）；
  5. `.editor-status` 底色改桌面（纸外的账）。
- **与实现的一处既有偏差**（非本 change 引入）：`.tk-live` 顶距实现为 0、原型无该面板，不涉及。
- **parity 影响**：`book.html` 正文页签与实现同批改，`design:check` 的 book 屏应回到阈值内；
  宽屏 1440 版心 680 不变、1280 档纸边距收到下限 20px 后版心约 636px（先保纸边距、再让版心让路）。

## 2026-10-24 · 图像模型页签进基线＋配置弹窗单模型收敛（c-image-config-ux-fix）

- **背景补档**：图像模型配置 UI 此前只画在 drafts（ai-novel-c端-封面与角色头像-原型.html），#932 落实现时未进本目录基线（model-config.html 无图像段）。本条随 c-image-config-ux-fix 把图像页签按**新设计**一并补进基线， drafts 原型不再维护配置弹窗形态。
- **model-config.html 新增**：
  1. 页签组第三项「图像模型」（`.cfg-tab`，复用朱雀页签词汇；`setCfgTab` 三态切换，页面级「添加 API Key」按钮在图像页签隐藏，图像域用工具行内自己的「添加图像模型」）；
  2. `#pane-image`：notice（Key 只用于封面/头像；免费可上传；测试连接会真实生成一张小图）＋工具行（启用计数/显示已删除/添加按钮）＋配置卡片列表；
  3. `#modalImage`：供应商两列 `.vgrid.img-vgrid`（vbtn 仅文字档，高 44）＋申请 Key 链接行＋名称/Base URL/Key＋**单一「模型」格**（取代原「默认模型＋模型清单」双格——清单字段无功能消费方，纯误导；预填同实现口径：切供应商时 Base/模型为空或仍是上一家预设才替换，模型取预设首个）＋设为默认勾选＋`.tresult` 测试结果行＋foot「测试连接 / 取消 / 保存」；
  4. 卡片改版：`models` chips 区改为 `.img-model-line`「模型：{id}」单行（mono），卡头加测试状态胶囊（`.badge ok`=测试通过·时间 / `.badge empty`=未测试 / **`.badge err`=测试失败**——err 语气为词表内既有语气，非新胶囊形态）；
  5. 新增 CSS 仅 `.badge.err`/`.img-model-line`/`.img-toolbar`/`.img-vgrid` 四条，其余全复用既有词汇。
- **设计要点登记**：测试连接＝后端真实最小试画（不落资产）；编辑保存后旧测试结果重置为未测试（供应商/Base/模型都可能有变，旧「通过」不再可信）；新建态测试通过后**保存会重置为未测试**（create 重置测试三列，已知取舍、文案如实）。
- **交互演示口径**：测试按钮 1.4s 后出结果（真实实现为后端试画、约 75s deadline）；Key 以 `sk-bad` 开头演示失败分支。
- **实现侧落点**：`client/frontend/src/components/image/ImageConfigPanel.tsx`（表单＋卡片）与后端 `image_assets/`（test 端点＋models 派生）随实现 PR 同批对拍；`design:check` 的 model-config 屏图像段为新增基线，实现与原型需逐类名对齐。

## c-modelconfig-volc-doubao 登记（官方页新增豆包方块，2026-10-24）

- **官方厂商页方块集新增「豆包」**（`{ id: 'doubao', label: '豆包', sub: '火山方舟', badge: '新' }`）：
  厂商预设扩展，零新组件词汇——方块复用 .vbtn 词汇，「新」静态角标与副标沿用 Gemini／OpenCode Go
  同款非状态语言徽标；字形新增线性 SVG（山形＋喷发点，24 栅格 stroke 同族）。
- **接口格式锁定**：豆包锁定 OpenAI 格式（FORMAT_LOCK 增 `doubao: 'openai'`，火山方舟无 Anthropic
  兼容口），.seg.lock 锁定语义既有，无新样式。
- **登记表与候选种子同步**：VENDOR_DEFAULTS 增豆包条目（base `https://ark.cn-beijing.volces.com/api/v3`
  ＋默认模型 `doubao-seed-2-1-lite-260915`）、MODEL_SEEDS 增 Seed 2.1 家族三个版本 id——与
  实现侧 vendorDefaults.ts／VENDOR_MODEL_CANDIDATES 同值（登记纪律：均有 2026-10-24 方舟目录
  元数据或真 Key 探针依据）。
- **豆包无厂商级思考提示句**（与 Gemini 的差异）：方舟实测接受 app 现有思考三形态
  （enabled+low／disabled／enabled+max 各 200），无档位换算、无「关闭仅部分型号生效」类边界，
  思考行提示维持通用文案。
- **parity 影响**：model-config.html 自 c-image-config-ux-fix 起进 design:check 像素矩阵
  （图像段新增基线）——本 change 方块集改动与实现同批落，rebase 后 model-config 屏复跑全绿为准；
  走 design-vocab 词表 lint；共享段零触碰、免 design-cross。

## 2026-10-24 · 火山预设换在役款＋清单容量 300（c-model-list-cap-300）

- **预设头**：`IMG_PROVIDERS` 火山 models 首项 `doubao-seedream-5-0-260128` → `doubao-seedream-5-0-flash-260915`（`/models` 实测 260128 已 Retiring、flash-260915 在役且为用户实际使用档）；原 5-0/4-5/4-0 依次后移兜底，弹窗预填与 demo 卡片模型值同批。无版面改动。
- **清单容量**（写作模型侧，非本屏资产）：模型清单归一化上限 100→300——方舟 `/models` 实测 137 条且最老在前，上限 100 把在役新模型整段截掉（「作家拿不到新模型」2026-10-24 实锤）。模型选择器随之可显示全量清单；选择器组件与版面不变。

## c-book-card-cover-column 登记（书卡两列版式·拍板 C，2026-10-24）

- **拍板出处**：`docs/design-c/drafts/ai-novel-c端-封面与角色头像-设计说明.md` §4.3「书卡改版：封面作为第一眼（已拍板 C）」——左侧 104×139 竖版封面＋右侧信息。阶段 2（c-cover-avatar-ui）实现时只落了「44px 方块＋换/＋角标」的封面入口嫁接进旧单列卡（当时同步进本基线的即该形态），未落书卡改版本体；本条把基线反转为拍板 C 形态，**像素基准＝drafts 封面与角色头像原型屏①**（`05-shelf-applied.jpg`）。
- **list.html 书卡改版**（`.book-card` flex 单列 → grid 两列 `104px + 1fr`，padding 22→16、gap 16、align-items:start）：
  1. 左列 `.book-cover`：104px、3:4、圆角 8、克制投影；有封面＝`<img>` object-fit 裁切＋悬浮 `.cover-act`「换封面」（hover/focus-within 浮现，替代常驻 18px「换/＋」角标）；
  2. 无封面占位 `.cover-empty`：字标 seal（`.mono` 复用＋`.ce-seal` 换 accent 语气）＋「还没有封面」；**占位块本身是按钮**（有章节 CTA「生成封面」，点击进封面工坊），0 章加 `.is-later` 不可点、CTA 弱化「可稍后添加」（入口改走 ⋯ 菜单「封面…」）；
  3. 右列 `.book-main`：顶行只放题材/状态胶囊＋⋯ 菜单按钮（封面不再挤顶行）；h3 21→19px、summary 12.5→12px、stats 间距 18/18/14/12→13/10/9/11、foot padding-top 18→10、updated/go 各收 0.5–1px——尺寸全部照 drafts 原型 `.gl-book-main` 值；
  4. 卡底新增 `.cover-meta` 来源说明行：「AI 封面 · {画风}」（生成）/「本地上传」（上传）/「封面位留给作者」（无封面）；
  5. ⋯ 菜单 `.card-menu` 首次进本基线（实现 #845 起已有，原型此前未同步）：「封面…」打头（第二入口）＋重命名＋（已完结加「完本信息 · 撤完本」）＋删除（danger=warn 语气，与实现一致）；
  6. 响应式：≤820px 封面列收 88px（拍板 C 决策表）。
- **演示种子**：星海拾遗 加 data-URI SVG 封面（演示 AI 封面来源行）；新增 0 章书「雪落无声」（演示 is-later 占位）。parity 注入（od.works.v1/FIXED_NOVELS）不变——四本书全无封面，长夜灯 0 章覆盖 is-later 态，占位块/按钮两侧逐像素对齐。
- **实现侧落点**：`NovelListPage.tsx` 书卡结构重排、`list.css` 容器两列、`image-assets.css` 封面列新词（.book-cover/.cover-empty/.cover-act/.cover-meta，44px 旧词 .cover-wrap/.cover-edit/.book-cover-img 退役）、画风词表 `IMAGE_STYLES` 自工坊导出共享；`novelListPage.test.tsx`/`e2e/image-workshop.spec.ts` 入口选择器同批改钉。
- **parity 影响**：书架 7 场景基线随两列版式同批重录对拍；共享段零触碰、免 design-cross。

## c-prose-model-search（生成模型弹层顶搜索，2026-10-25）

用户口径（2026-10-25）：「正文生成弹窗页面选择模型的组件要能支持快速搜索」。动因＝
c-model-list-cap-300 后模型清单上限 300 条（方舟单家实测 137 条），滚动翻找体验不可接受。

1. **`#modalAi` 生成模型弹层（`.mp-panel`）顶部加搜索框**：打开弹层即聚焦（进来就能打字），
   输入即过滤——模型 id 或配置名命中（大小写不敏感），命中配置名＝该组全模型保留，
   无一命中组整组隐藏；无匹配给空态文案「没有匹配的模型，换个词试试」。
2. **键盘口径**（沿 ApiConfigForm 组合框先例）：方向键在过滤结果里移光标、Enter 选中
   光标项（cursor 钳位防过滤后越界）、Esc 只收弹层不关弹窗（吞冒泡）、IME 组合期
   方向键/Enter 归输入法选词；**选中或收层焦点回触发位**（搜索框随弹层卸载，不还＝焦点掉
   body，弹窗里 Tab 从头数——评审 P2 整改；外点关闭不抢焦点）；触发位方向键/Enter 开弹层的
   既有现场不变。
3. **重开清零**：每次打开弹层搜索词重置——上一次的过滤词不替用户做决定（按次选择语义的同款克制）。
4. **词汇入册一词**：`.mp-search`（sticky 顶常驻——清单滚动不带走搜索框；无边框 mono 输入，
   前挂 14px search 图标）。仍只用既有 token 与字号档（12.5px），无新语气档。
5. **不进 parity 截图的依据**：同 c-prose-model-select 第 4 条——`#modalAi` 不在
   `design-parity-book.spec.ts` 场景清单内，本次无基线像素变更，`design:check` 预期零差异；
   原型 `book.html` `#modalAi` 保持静态演示不随批改（产品化差异登记于此）。

## c-deconstruct-style-transfer（拆书文风迁移：示范段＋技法默认并入文风，2026-10-26）

用户反馈「拆书后按拆书文风写正文，成稿没有原书文风与技法」。四道衰减定位后，本批补
消费链三处；原型增量两处，均无 parity 基线影响。

1. **`style-settings.html` 文字文风签新增「文风示范段」折叠组**（例句组之后）：
   tag「拆书导入 · N 条」、sum「拆书带出的原书成段原文，AI 写章时的最高笔法依据」；
   行＝成段原文（pre-wrap，只读）＋「删除」btn-ghost btn-sm，无添加/行内编辑入口
   （来源仅拆书导入）。词汇入册：`.ss-list/.ss-row/.ss-txt`（样式与实现 book.css 同源）。
   原型默认隐藏、演示态展开（`hidden=false`）——真实产品里仅当本书有示范段才渲染。
2. **拆书任务详情「建书」弹窗**（该屏无原型，历史如此）：勾选默认 7 设定项＋写作技法
   （8/10）；技法行标注「（并入文风）」替代原「（默认不勾）」，说明文案同步
   「写作技法并入文风，人物关系/章卷随任务资料」。纯文案与勾选态增量，无新组件形态。
3. **不进 parity 截图的依据**：`style-settings.html` 与拆书任务详情均不在
   design-parity*.spec.ts 四屏（list/book/config/preview）场景内，本次无基线像素变更，
   `design:check` 预期零差异；仅 book.css 业务段新增类（无令牌/共享段改动）。

## c-deconstruct-inline-model-switch（拆书失败详情原地换模型泡泡，2026-10-27）

真机反馈：失败详情「去换模型」一点就跳模型配置页，脱离任务上下文。拍板口径：详情页留在原地，
上面沿用现有泡泡（生成模型选择弹层）表达问题并就地换模型，下面续拆/删除出口原样保留。

1. **失败面板换模型出口改页内泡泡**（该屏无独立原型，历史如此）：瞬时故障与内容审核
   两处「去换模型」从 `/config` 链接改为页内模型选择泡泡触发位（btn-secondary btn-sm）；
   弹层复用 workbench `ModelPicker`（按配置分组＋顶搜索），语境化差异＝无障碍名「换模型」、
   旗标「原模型」、弹层定宽 300 右缘对齐触发位。选定即页内暂存（「已选新模型 ×××」行），
   「从断点续拆」携带新模型（后端 resume 契约 c-deconstruct-resilience D8 原样）。
2. **回落口径**：可选模型 <2（含清单加载失败/为空）或 auth/config/route 类失败（病根在配置）
   仍出 `/config` 链接——单模型用户零变化；鉴权类出口文案「去检查模型配置」不变。
3. **不进 parity 截图的依据**：拆书任务详情不在 design-parity*.spec.ts 四屏场景内，
   本次无基线像素变更，`design:check` 预期零差异；无新 CSS 类/令牌（复用 .mp-*＋.btn）。

## c-style-distill-full（文风蒸馏学全套，2026-10-26）

「正在写的书学参考书」场景：蒸馏从只学量化扩成三层（数字/描述/样本）。原型增量一处，
无 parity 基线影响。

1. **`style-settings.html` 画像确认卡新增「文字层草稿」段**（落卡基线预览之后）：
   三区草稿（身份输入＋规则列表，taboo 已转「避免…」行）＋示范段（ss-list 只读＋删除，
   样式与 #949 示范段组同源）＋两段采纳勾选＋「采纳到文风设定」「重新提取」动作。
   分段采纳语义：未勾的段零写回；示范段采纳即替换 style_samples（回执可撤销）。
2. **进度步数三→四**：蒸馏进度行新增「④ 提取文字层草稿」；粘贴路存量 draft 不自动补跑
   （原文不保留），卡内给「重新粘贴蒸馏」提示——进度/续跑既有语义不变。
3. **不进 parity 截图的依据**：style-settings.html 不在 design-parity*.spec.ts 四屏内；
   book.css 仅业务段小增量（沿用 #949 的 ss-list 家族），无令牌/共享段改动，
   design:check 预期零差异。

## c-style-distill-full-drop-guard（落卡守卫，2026-10-27 复审 P2 整改）

复审发现：基线落卡连 draft.step4 一起清，确认卡上文字层未采纳就点「就是这样，落卡」＝
草稿静默丢失（恢复＝同一样本完整重蒸馏）。修法＝落卡前显式丢弃确认（window.confirm，
沿 NovelWorkspace 未保存拦截同款惯例），本卡采纳过或无文字层时不出现。瞬态确认态、
无新组件形态，不进原型静态稿（原型无法演示二态按钮）；style-settings 不在 parity
四屏内，design:check 预期零差异。

## c-distill-copy-plain（蒸馏/示范段文案大白话化，2026-10-27）

boss 口径：「文案太 AI 了，要用大白话」。清一遍 #949/#955/#956 落进页面的作家可见文案：
内部术语全部退场（文字层→文风草稿、三区草稿→身份和规矩、「最高笔法依据」→「照着这个
腔调写」、采纳→写进），按钮保持动词（写进文风设定/再试一次/重新提取），提示句补全出路。
纯文案改动，无结构/样式/parity 影响（style-settings 不在四屏内）；原型同批同步。

## 2026-10-28 · 预览阅读区上纸（c-preview-paper）

- **背景**：`c-prose-paper` 立项时明确排除预览（原提案「不涉及……预览」），两页对比成视觉断层——
  写作页白纸浮灰桌面，预览默认「白纸」主题没有自己的纸面，正文 66ch 直接铺在整面 `--bg` 浅灰上。
  本条把预览默认档对齐正文纸面；护眼/夜间两档不上纸。
- **本屏基线改动**（`preview.html` 阅读区）：
  1. `.preview-v` 新增纸面令牌块：与写作页 `c-prose-paper` **同源同值**（实现侧 book.css 声明于
     `.col-editor, .preview-v` 两处消费；本页只有预览视图，故只挂 `.preview-v`）；
  2. `.pv-prose-wrap` 从「padding 36/48/96＋`--pv-bg`」改为**桌面**（`--paper-desk`，padding:0，
     改纵向 flex）；滚动容器不变；
  3. 新增 `.pv-paper` 包裹层（渲染模板章头＋正文进纸）：白纸＋纸边距（上 56／左右 64～20／下 72）
     ＋`inset` 纸边（不用 `border`）＋投影；纸宽沿用写作页同款 `min(680 + 2×64, 100% - 24px)`，
     两侧恒留最小桌面缝；`flex: 1 0 auto`——空章/短章纸也撑满桌面（`c-paper-empty-fill` 同语义）；
  4. **内容列仍 66ch**（阅读配置字号决定），纸宽不随字号跳——design.md D4 取舍：纸是稳定空间
     参照，纸内左右留白比写作页略宽，属阅读页呼吸感；
  5. **护眼/夜间显式回退**：wrap 恢复整面填色＋原 padding＋块流（`display:block`），纸面退化为
     透传（无底/无影/无纸边距）；注释钉「新增主题档必须同步回退」；
  6. 写字范围虚线框不上预览（纯只读无编辑态；`--paper-guide-x` 在预览无消费方，未声明）。
- **顺手修**：清理 2268 行残留的 `>>>>>>> e9521dbc` 冲突标记行（#955 合入 main 时带入，非本
  change 引入）。
- **parity 影响**：`preview.html` 与实现同批改，`design:check` 的 preview 屏应回到阈值内；
  白纸档观感＝写作页同款桌面/纸两层，护眼/夜间与改前一致。

## 2026-10-28 · 角色库（c-character-library）——新增页，不设 parity 基线

- **新增**：角色库页（`/tools/characters`）此前不存在，无既有像素基线可比。设计基线＝
  `docs/design-c/drafts/ai-novel-c端-角色库-原型.html`（五场景，v3 真界面实抓）＋设计说明同目录。
- **design:check 豁免**：`design:check` 当前只覆盖 list + preview 两屏（`package.json` scripts 为准），
  新页不在其 parity 用例内——本页的视觉与交互由原型人工评审 + e2e（`e2e/character-library.spec.ts`）
  覆盖；若后续把新页纳入 parity，需先补 seed 注入与截图用例，届时在本文件升级登记。
- **共享段**：零改动（`base.css` 令牌/基础类未触碰）；本页自有样式只住 `src/design/library.css`。

## 2026-10-28 · 拆书第三出口「收进角色库」（c-charlib-deconstruct-exit）

- **受影响屏**：拆书完成详情「选择去向」弹层（`TaskDetailPage`）——第三张去向卡＋内联收录面板。
- **与原型关系**：角色库原型场景④即为本弹层的实抓基线（真弹窗＋运行时挂第三卡）；实现按同版式。
- **偏差登记**：第三卡与两卡同形（`.ex-fmt`）；收录面板为弹层内联面板（不叠第二层 Modal，勾选/灰态/换名开关/提交计数）；已收录行灰态不可勾。无共享段改动。

## 2026-10-29 · 库卡头像生成（c-library-avatar-gen）

- **新增**：角色库编辑/新建弹窗头像位「生成头像/重新生成头像」；新建草稿先落卡再生成并转编辑态。
- **与原型关系**：库页无 parity 基线（既有豁免）；属弹窗内小增件，drafts 原型不追补（评审基线为已合入版）。
- **共享段**：零改动。

## 2026-10-30 · 库卡题材与开书题材目录一致（c-library-genre-align）

- **新增**：角色库编辑/新建弹窗题材格由自由输入改为目录选择器（未分题材＋开书题材目录 21 大类，同源 `lib/themeCatalog.ts`）。
- **与原型关系**：库页无 parity 基线（既有豁免）；drafts 原型不追补。
- **共享段**：零改动。

## 2026-10-30 · 建书成为任务的异步阶段（c-deconstruct-import-async）

- **新增（拆书 drafts，四态）**：`ai-novel-c端-拆书.html` 由六态扩为十态——⑦ 详情·建书中（步骤＋已运行秒数＋取消建书的行内二次确认）、⑧ 详情·已建书（打开这本书＋结果目录与既有出口共存）、⑨ 详情·建书失败（可重试，无「从断点续拆」）、⑩ 新书设定页顶部建书提示条（warn 降级项＋info 说明＋「知道了」）。清单页新增三行（建书中/已建书/建书失败）。
- **改动**：出口弹窗的建书卡文案去掉「确认后直达新书设定页，7 项标待确认」，改为「确认后开始建书，可以离开——完成后在任务详情打开这本书」；主按钮「就建这本书」→「开始建书」，确认即关闭并由 toast 交代去向；摘要行同步。
- **与原型关系**：拆书页是 drafts 运行资产，不在 `design:check` 像素矩阵；新书设定页无 parity 基线（既有豁免），提示条在 drafts 同屏补画，不新开文件。
- **对象状态**：建书中＝`pill-accent`、已建书＝`pill-ok`、建书失败＝`pill-err`；提示条走既有 `notice`（warn 默认／`info` 变体）。未新增令牌/字号档位/胶囊形态。
- **共享段**：零改动（未触碰 `base.css` 令牌与 `pill/notice/sk/panel/f-err` 家族）。
- **截图证据**：`openspec/changes/c-deconstruct-import-async/shots/`（importing / imported / import-fail / settings-notice / importing-cancel-confirm / 06-exit-modal）。
## 2026-10-30 · 节奏会不会照它走＋拆章入口预告（c-pacing-effectiveness）

- **节奏页签（drafts 原型）**：`docs/design-c/drafts/ai-novel-c端-卷纲节奏-原型.src.html` 查看态新增来源行
  （本卷设置／全书默认／题材或之前某一卷未保存／读不出来）、主「保存到这一卷」/次「改为本卷设置」、
  条件承诺（有配置但无章数目标时只说「填上目标后才会照它走」）、之前某一卷建议行；演示条加
  ⑥仅预填 ⑦书默认＋建议 ⑧读不出来 ⑨没填目标 四态。属新增屏块，不触 `prototypes/` parity 基线；
  `build-pacing-proto.py` 重建、`check-pacing-proto.py` 全绿（29 个 pc- 类有溯源、文案无实现词）。
- **拆章弹窗（实现侧状态行，不补 book.html DOM）**：三方向态新增五态——「本章将走：第 K 步 · 步名」
  （任务句 tooltip）／未存节奏＋「去节奏页签」／未设章数目标／超出目标／算不出兜底；过期批标
  「节奏或章数目标变了」＋「重抽」。`book.html` 的拆章弹窗按 1155/1657 先例为隐藏空壳
  （`#split-body` 无 JS 填充），`design:check` 本无拆章屏用例——本批只登记偏差，不补 DOM；
  视觉与交互由实现侧组件测试 + e2e 覆盖。
- **共享段**：零改动（只用既有 `.btn` / `.pc-fine` / `.pc-openline` / `.tag` 语义类，未新增 pc- 类）。

## 2026-11-01 · 书架设定态文案召唤（c-shelf-settings-nudge）

- **文案（list.html 书卡，两处，纯文案零样式）**：设定态（0 章）页脚 CTA「继续创作」→「去补设定」——0 章书默认落点本就是设定页，文案与落点对齐（写作中恒「继续创作」不变）；0 章无封面占位 CTA「可稍后添加」→「可在 ⋯ 菜单添加」——is-later 不可点弱化态语义不变，只把 ⋯ 菜单入口讲清楚。拍板口径＝「文案提示就够」（readiness 进度下发／「设定 N/7」徽章等重方案整体裁撤）。
- **同源同步**：`backup-restore.html` 书架卡 CTA 照 list.html 三分支同步（done→查看／setting→去补设定／其余→继续创作）——该屏不在 parity 矩阵（design:check 只跑 list.html/preview.html），无闸可抓，随批手工对齐。
- **与原型关系**：实现与原型同批改字，无实现-原型偏差；parity 打桩两侧分支条件逐字一致（长夜灯 0 章＝setting，两侧同出「去补设定」），像素对拍零差异。测试钉同批改：`novelListPage.test.tsx` 3 处＋`e2e/image-workshop.spec.ts`。
- **历史段注记**：§c-book-card-cover-column（2026-10-24）所记「CTA 弱化『可稍后添加』」为彼时事实，现行文案以本段为准（历史登记不回改）。
- **共享段**：零改动。

## 2026-11-03 · 按题材填文风＋建书不再预填三区（c-style-kb-fill）

- **文风页（style-settings.html）**：页顶「进页即按题材蓝图填好 / 重置为题材默认」撤掉，改成实话「文风由你定……可从右侧『按题材填文风』取一份同题材的起点」；页签徽标改三态（未填 / 未改动 / 已自定义·N 处），差异行文案由「与题材默认（仙侠/修真蓝图）不同」改为「与上次保存的不同」。右栏首行新增「按题材填文风」，点击弹「知识库勾选卡」（分组勾选＋身份可改＋采纳填进文风），演示打开态随屏。
- **与原型关系**：本屏不在 `design:check` 像素矩阵（只跑 list.html / preview.html），无 parity 基线；演示数据仍按存量书写法展示（三区有内容），新书空态由组件测试与 e2e 覆盖。
- **共享段**：零改动（只用既有 `.modal/.sheet/.modal-foot/.ra-row/.badge`，未新增令牌或家族类）。

## 2026-11-04 · 角色库退役并入知识库·角色设定视角（c-charlib-into-kb）

- **知识库 draft（ai-novel-c端-写作知识库-原型.html）新增场景④「角色视角」**：知识库页壳（页头＋题材栏＋概念页签「角色设定」选中＋来源筛选行）下嵌原角色库档案柜视图体——视图头部（人物档案 eyebrow＋角色/题材/作品三统计＋新建角色）、rail 四组（题材/定位/来源/小类）、toolbar（搜索＋排序＋卡片/列表切换）、演示卡四张（含命中行与头像占位）；编辑卡弹窗（含 AI 随机两格＋生成头像）与用到新书弹窗（同域书单＋改名换龄＋回执留痕注）随屏演示。来源切「官方精选 / 已隐藏」回通用列表的规则以屏上一行说明标注。
- **角色库 draft（ai-novel-c端-角色库-原型.html）与设计说明**：顶部加退役标注（untracked 资产，注在主检出原文件；版式留作考古底稿）。
- **与原型关系**：两屏均不在 `design:check` 像素矩阵（矩阵只跑 list.html / preview.html），无 parity 基线；视角为纯搬运版式（c-character-library 已上线屏），新建角色主按钮/统计条/加载失败 notice 的视图体落点以本屏为准。
- **共享段**：零改动（只用既有 token 与 draft 自有 cv- 前缀类，实现侧沿用 lib-* 家族既有样式，不新增令牌或家族类）。

## 2026-11-04 · 知识条目 Obsidian 式建模＋知识库星图（c-kb-knowledge-v2）

- **登记三张新原型**：
  1. `ai-novel-c端-知识条目-obsidian式建模-原型.html`——知识条目 CRUD：列表→右侧笔记视图（知识名/分类/知识定义/实例/其他字段/关联知识/证据链）→知识编辑器（属性表＋定义＋实例 ListEditor）
  2. `ai-novel-c端-知识库星图-整合原型.html`——星图嵌进知识库页壳：浅色页面壳＋深色圆角画布面板（同「本体星图」槽位）＋浅色概念抽屉
  3. `ai-novel-c端-知识库星图-流程原型.html`——列表→星图入口流程：顶部页签/工具条切换/概念行/行内四入口，落地开概念卡，顶部「知识库」返回
- **预期偏差（实现侧登记）**：
  - 星图画布为深色面板（沿用「本体星图」槽位先例）；画布内星点/连线/核球颜色必须用具体 hex（WebGL 不认 oklch），沿用 `KbGraph.tokenColors()` 的「token→canvas 实色」口径
  - 知识视图抽屉沿用现网 384 宽；知识编辑器为加宽变体 520（登记例外）
  - 删除＝归档（可逆生命周期态）：确认弹窗主按钮用 accent 不用 err 红，文案写清「可在已归档找回」；ConfirmGuard 语义（无 X）
  - 实例编辑器按 ListEditor：编号行＋上移/下移/删除＋20 条上限计数，到量隐藏添加钮
  - 属性键用中文（类别/状态/版本/创建/更新/别名/来源），沿用详情抽屉 mono 小标签写法；不用 frontmatter 英文键
  - 星图首屏全层常显（题材＋概念），点节点只聚焦不收起层级
- **两屏均不在 `design:check` 像素矩阵**（矩阵只跑 list.html / preview.html），无 parity 基线；视觉由实现侧组件测试 + e2e 覆盖。
- **共享段**：零改动（令牌与基础类照 `base.css` 同源使用，未新增令牌或家族类）。

## 2026-11-21 · 拆书第三出口「收进知识库」扩到全维（c-deconstruct-collect-all-dims）

- **受影响屏**：拆书完成详情「选择去向」弹层第三卡＋内联收录面板（`TaskDetailPage`）。
- **改动（实现侧）**：第三卡不再只收角色——按本批产物给「写作技法 / 写作文风 / 世界设定」分组行（条数＋已入库条数，组级勾选）；角色保留逐张勾选与「换个新名字和年龄」；两区可同时提交。**收录范围跟随结果目录勾选（boss 2026-11-21：不勾选的不录进知识库）**：未勾产物对应的组/角色区不出现，提交载荷同步收窄。产物没有题材维度时面板补一个「这些内容归到哪个题材？」下拉（默认先不归，落「未定题材」）；勾中的产物都不可收时说明原因并禁用提交。
- **与原型关系**：拆书屏是 drafts 运行资产，不在 `design:check` 像素矩阵；drafts 原型 `ai-novel-c端-拆书.html` 的出口弹层仍是双卡旧形态（#1021 已上线三卡但原型未回写），本 change 不追补该 drafts；面板族基线沿用角色库原型场景④的版式（无第二层 Modal、内联行、勾选计数）。
- **对象状态**：分组行「已全部收过」＝行灰态不可勾；提交成功 toast 合并两类计数；失败留面板并重取候选灰态。
- **共享段**：零改动（只用既有 token 与 `.ex-fmt` / `.alt` / `.field` 家族，未新增令牌或基础类）。

## 2026-11-22 · 迁移结果卡接「整理旧版数据」两出口（c-carry-candidates-perf）

- **受影响屏/弹层**：`upgrade-carry.html` 迁移结果卡（完整变体）新增整理态——结果卡次按钮「查看旧文件」由 toast 指路改为展开「整理旧文件」弹层（hash `#tidy` 亦可直达）。
- **两出口**：①「归档旧文件」（主出口）——列表＝数据已随链带回的旧槽，动作＝移动到应用数据文件夹 `archive/`（**移动不删除**，可随时放回）；②「删除旧文件」——沿用原 retention 语义（仅本次带回且完整的件、默认保留最近 2 份），次出口按钮用 `.btn-secondary`（实现侧按 Modal 词汇用 `.btn-danger`，语义同「不可逆」）。两出口共用二步确认（展开清单 → 确认），确认文案带「先备份一份」出口；删除路径强调不可撤销、归档路径强调可逆。
- **对象状态**：新增数据态「已归档」（不进候选/待删/隔离清单，无独立界面态——整理完成后列表消空＋完成文案承接）；语气沿用 warn（warn-block），不新增档位。
- **判定单源**：可归档/可删除清单全部后端单源下发（链上溯源＋完整性判定），前端只展示——原型列表数据为示意。
- **共享段**：零改动（复用 `btn/text-btn/carry-sec/sec-h/mv-list/warn-block/mv-sum` 既有类，未新增令牌或家族类）。

## 2026-11-27 · 人味边注窄栏塌缩态锚点＝段尾实测（c-renwei-narrow-dot-anchor）

- **受影响屏/弹层**：章工作台 · 正文页签（人味检测「标记到正文」后的边注覆盖层；查看/编辑两态同层）。
- **实现侧形态（原型未画）**：窄栏塌缩态 8px severity 圆点锚改**段尾实测**——正文末字后缘 Range 矩形（跳过朱雀判定章 `.zq-mark` 等装饰/控件文字；短行跟末字右侧、末行写满贴列缘外侧），纵向按末行行高中点对齐；SHALL NOT 钉边注层右缘/中栏最右缘/右栏模块交界/滚动条旁（11-22 两连判例），也不写死列缘（短行离文字过远）。量测缺席（首帧/无布局）回落 `min(--rw-notes-left, 100%−20px)` 列缘兜底，有内联锚时按同一边界钳制。
- **交互（实现侧）**：窄栏整盒 `pointer-events:none`，只有 8px 圆点与展开后的详情卡接事件——18px 盒压在末字后侧，若吃点击会抢掉「点段尾落光标/继续打字」；逐字编辑用 MutationObserver（rAF 合并、独立 effect）重锚，圆点不落后于末字（不必等 0.7s 重扫）；collapsed Range 高 0 时按段落行高补足（WebKit 防御）。
- **与原型关系**：运行态基线 `book.html` 未包含人味边注；锚点语义沿用 drafts 人味检测原型的「段角胶囊跟段尾走」口径（段角胶囊后因右栏简述退役）。本屏不在 `design:check` 像素矩阵，视觉由组件单测＋真 Chromium 几何探针覆盖。
- **对象状态**：无新增；沿用 err（一票否决，红）/ warn（提示，黄）两档，不新增语气词或胶囊形态。
- **共享段**：零改动（只改 C端 业务层 `.rw-marginlayer.rw-notes-narrow` 与 `RenweiMarginNotes` 测量代码）。

## 2026-12-02 · 助手填页面的可见写入过程态（c-agent-visible-page-fill）

- **受影响屏/弹层**：设定视图（简介/题材/主线/世界/文风/角色/伏笔）、工作台章纲页签、卷纲编辑器、右侧助手 dock（产物卡/授权卡/直接写回执）。
- **过程态（实现侧自查产出）**：AI 往当前可见字段写入时，文本逐字、列表/标签逐项、数值滑动、变更控件短暂高亮（`.ai-fill-flash` 只用 accent/accent-soft，只改颜色/阴影，不改尺寸）；填入期间控件 `readOnly`，完成时 `aria-live` 只播最终值；`prefers-reduced-motion` 直接落终值。
- **与原型关系**：新增交互原型 `ai-fill-process.html`（文本/列表/数值三态可直接操作）；`genre-signup.html`、`book.html` 仅加引用注释，既有静态基线不加入动效，避免影响 `design:check` 像素矩阵。建书创建期流程不在本 change 范围。
- **对象状态**：新增「AI 填充中」瞬态（info 语气，退出＝完成/失败/取消）；完成/失败/撤销沿用既有已采纳/回执/err，不新增语气词、胶囊形态或字号档。
- **共享段**：零改动（不新增 token、不改 `base.css` 基础类；高亮为 C端 业务层类）。

## 2026-12-07 · 文风面板单表单化：蒸馏退役＋起草文风 chip（c-style-quant-retire-draft-style）

- **受影响屏/弹层**：设定·文风页（`style-settings.html` v2）；写作工作台章内「文风」页签随基线退役（工作台原型无此画布，实现侧删页签）；右栏助手 dock chips。
- **改动（原型先行，本批回写 `style-settings.html`）**：①面板内页签（文字文风/量化参数）与三态徽标（未填/未改动/已自定义、未蒸馏/已蒸馏）退役——单表单平铺（三区＋禁用词/句式＋示范段）；②蒸馏全链画布移除（样本选择/三步进度/画像确认卡/粘贴样本弹窗/统计明细/评审切换器「蒸馏流程」态）；③例句组退役（few-shot 杠杆由示范段独占）；④右栏改画**现行对话式助手形态**（照《写作助手对话框》v2：胶囊能力盘 chips「起草文风／按题材填文风」→ 对话流内嵌 style_draft 产物卡（六组＋保留现值注记＋采纳·写入）→ 输入框；旧 rail-assist 行卡形态退役）；⑤禁用词组头摘要去「蒸馏学到的词自动并入」失真文案。
- **词表移除映射**：基线族 `.dims/.dims-meta/.bx-row/.bx-head/.bx-name/.bx-dims/.bx-vals/.bx-note/.lock-btn/.five-bar/.fb-legend/.det-row` 与蒸馏族 `.sample-box/.sample-row/.s-name/.s-cnt/.s-check/.sample-total/.dist-step/.ds-no/.ds-b/.ds-ok/.portrait/.pz-head/.pz-note/.pz-ask/.pz-act/.fp-empty/.paste-meta/.pv-row/.demo-switch` 自 book.css 本地段与原型 style 块一并移除；锚定块/锚定链（`fblock`/`anchor-chain`）与页签机制（`ptabs/ptab`，供他面板复用）保留在册。
- **对象状态**：无新增形态；退役「已蒸馏」徽标与锁定按钮（aria-pressed 口径随基线族移除）；语气沿用 info/ok/warn/err。
- **复刻基线（boss 拍板：设计严格与实际界面一致）**：本稿外壳整层重照**真机 v0.49.16** 复刻——应用栏 appbar-wb（logo/书名「我穿越到魔兽世界无限当术士」/游戏文 tag/当前主线定位「空书 · 第 1 章 待写 · ＋新增一卷」/MAX 会员胶囊）、modnav（设定 5/7 · 写作 0/0 章纲 · 预览 · 「设定·若干项，确认即作为 AI 上下文（可选）」）、左树 7 项＋模型设定工具（设定 5/7；文风 on 未填）、底部状态条（© 星纬 · v0.49.16）。旧稿的「返回工作台/客服/设置」假顶栏、8 项左树、novelbar 书名条全部退役。事实源＝NovelWorkspace.tsx appbar/modnav 段＋SettingsView SETTINGS_ITEMS＋StatusBar。
- **共享段**：零改动（base.css 不动；book.css 本地段删类属业务层退役）。
- **验收**：原型 JS 引用零缺失（脚本自检）；`design:check` 像素矩阵不含本屏（style-settings 原型非 parity 基线场景），实现侧以组件单测＋e2e 覆盖。
## 2026-12-08 · 伏笔整卡迁出设定域——维护口落章内伏笔页签（c-hooks-out-of-settings）

- **拍板**：开书不填伏笔——伏笔是正文里长出来的东西，设定期只能凭空填（用户 2026-12-08）。readiness 判定集 7→6，确认集随单一来源收窄；设定页「07 伏笔」整卡退役。
- **受影响屏/弹层**：设定视图（摘「伏笔」树节点与面板挂载）；章工作台「伏笔」页签（投影段保留＋新增「全书台账」维护区＝原卡形态：台账三分组＋搜索＋添加置顶＋伏笔卡，无确认按钮/确认徽标系，徽标收敛三态「还没有伏笔／N 条待收束／全部收束」）；右栏新增伏笔 AI 四行卡（rail-assist ra-* 模版直用，随页签切换显隐）。卷视图伏笔页签保持只读投影（单活编辑器）。
- **与原型关系**：`book.html` 伏笔页签由壳层惯性页签转为建模内容（`data-chtab="hooks"`：章内投影段照 app hooks-pane 口径＋维护区段移植 foreshadow-settings 卡体；右栏 `railHooks` 四行）；设定树演示数据摘 foreshadow 节点、进度分母改随项数（顺手修 /7 存量过期口径）；`foreshadow-settings.html` 头部登记宿主迁移、保留作形态事实源。实现照此两段结构落 HooksPane＋HooksLedgerPanel。
- **parity**：design-parity-book 的 `settings-foreshadow` 场景随设定侧宿主退役（原为本自跳记录）；维护区在 book.html 属新增建模段，不进既有像素比对场景，视觉由 e2e＋真机走查覆盖。
- **对象状态**：沿用台账三态点（活跃=warn／已收束=ok／废弃=muted）与「显示已废弃（N）」轻开关；退役「已确认／内容有变 · 待重新确认」系（确认流宿主消失）；无新增语气词/胶囊形态/字号档。
- **文案**：「收束」维持唯一系统词；空态指引改指本页签维护区（不再「到设定·伏笔里登记」）；右栏 ra-foot 顺带清「最近 5 次可切回」存量过期口径（「最近 5 次」历史切换已在 foreshadow-settings spec 退役）。
- **AI 四行宿主（设计裁决 2026-12-08，按线上实际收敛）**：写作台右栏已是助手 dock（旧式 rail 收编完毕）——AI 入口落 **dock chips（写作页 AI 表面的现役形态）**，维护区面板保持「编辑区零 AI 按钮」现行纪律不动。四行拆两路：h1 起草/h3 埋坑体检＝对话命令（settings_hooks_draft/check 现役 agent 工具）；h2 拟收束/h4 查一致性＝chip `open` 直开维护区 AiCardModal（onOpenAction→railData.onHooksAi→handle.runAi——SettingsView 右栏经 handle 派发的既有架构移植，该两能力无 agent 工具故不走对话）。免费态＝chips 可见，点击后端 403 → MemberBlockPrompt（N7 允许路径）；no_key/缺模型由面板 runAi 预检（useModelStatus 自持）走 /config 跳转与指路 toast——SettingsView.handleAiBlocked 同口径。徽标三态落页签 seg-title 行（badge 现役词汇）；面板脚保留保存态一行（panel-foot 词汇，无确认按钮）。
- **共享段**：零改动（业务层 L3：hooks-pane/hk-*/tree-* 家族随组件落 book.css/组件样式；base.css 令牌与 pill/notice/sk/panel/f-err 未动，免 design-cross）。

## 2026-12-16 · 写作助手 Harness v2（c-agent-runtime-sqlite / c-agent-client-sync / c-agent-context-compaction / c-agent-policy-approval / c-agent-kb-memory）

- **受影响屏/弹层**：右栏助手 dock（线程队列四态与继续、后台 run 与按 run 停止、历史会话只读/继续/清空、审批 `superseded` 与六态记忆确认卡、计划终态与「重新发起」）；正文/设定/卷纲等页被服务端写入覆盖时的非阻塞提示（两个动作）；账户 › 本机旧版本数据的独立「助手数据迁移」告知区；删书确认/备份恢复/登录失效文案。
- **既有设计语言口径的显式特例（覆盖已存在内容）**：`docs/ux/design-language.html:341` 的通用规则是「AI 结果将覆盖用户已有内容时，必须 confirm 一次」。本批按用户已确认的产品口径（`docs/arc/06-agent-harness-v2-review.md` §本次评审口径）登记特例：服务端结果应用到页面前，把将被替换的本地 dirty 字段快照到**仅内存、仅页面挂载期**的撤销栈（不写服务端/队列/备份/localStorage），给**非阻塞**提示，不等待确认也不暂停 run；提示的两个动作严格分离——「载入我的未保存草稿」只把本地快照放回表单、不保存、不撤销服务端内容；「撤销助手这次更新」走服务端 `undo_effect` 的版本保护（当前值仍等于该 effect 的 after 才恢复，否则冲突提示），可从服务端回执访问、不依赖页面挂载。显式批准/硬地板确认仍走既有授权卡，不在此特例内。见 `c-agent-client-sync` design §8、`assistant-visible-write`「服务端唯一写入与可见呈现」「覆盖提示与本地未保存草稿」「服务端写效果撤销与版本冲突」。
- **新状态复用**：队列四态/继续按钮、历史会话只读/当前标记、审批 `superseded` 追加新卡、记忆确认六态与敏感画像提案、账号清理 `pending/failed/done`、计划终态「重新发起」（只预填，不发送）——沿用既有 notice / pill / err 的词表与语气，不新增语气词、胶囊形态或字号档；不新增视觉体系。
- **与原型关系**：本批没有可复刻的新助手对话框 HTML 原型（`docs/design-c/drafts/ai-novel-c端-写作助手对话框-原型.html` 不在仓）；已补一份状态/文案目录 `docs/design-c/drafts/ai-novel-c端-写作助手对话-状态原型.md`（队列四态、历史会话、审批 superseded、记忆确认六态、计划重新发起、覆盖两动作、账号清理），**是文档不是可交互 HTML，也没有截图对照**；助手对话框不在 `design:check` 的 parity 像素矩阵（只跑 list.html / preview.html）。因此本批以组件/契约单测 + 既有走查清单验收，不声称有新增截图对照；原型侧的完整更新仍属残余。
- **共享段**：零改动（不新增 token、不改 `base.css` 基础类；新组件样式留在助手业务层）。`design:cross` 不因本批改变。
- **验收**：`client/frontend/src/lib/assistantSync` 15 files / 183 tests、`Aui2DockSyncV2.test.tsx` 77 tests、后端 `test_agent_policy_cross_change_contract.py` 等 97 tests（2026-12-16 本轮实际运行）；默认开关关闭的旧路径回退用例通过。视觉/真机走查未在本轮执行。

## 2026-12-16 · 助手对话与知识库记忆可交互原型（补齐 client-sync 1.2 / kb-memory 4.1 原型残余）

- **交付**：新增两份可交互 HTML 原型 `docs/design-c/prototypes/ai-novel-c端-写作助手对话-原型.html`、`docs/design-c/prototypes/ai-novel-c端-知识库记忆-原型.html`；对照说明见 `docs/design-c/drafts/ai-novel-c端-助手与知识库-v2原型对照.md`；原型截图 18 张落 `docs/arc/captures/agent-harness-v2/proto-*.png`。原型自包含（内联 CSS + 原生 JS，无外部依赖），可 `file://` 直接打开。
- **覆盖（client-sync 1.2）**：右栏助手 dock 的队列四态（queued / paused / held_after_restart / held_after_logout）与暂停/逐条继续/全部继续、队列编辑（保存/取消/空值）/移除；审批 superseded 旧卡只读 + 新卡追加（含点旧卡提示、查看新卡、允许/拒绝）；记忆确认 / 敏感画像提案六态（pending / approved / denied / expired / superseded / withdrawn）与修改后确认；计划卡终态（已中断 / 已停止 / 本轮失败 / 达到用量上限）与「重新发起」只预填并聚焦输入框；历史会话加载更多、当前标记、只读详情、继续此对话、线程忙拒绝与清空确认；非阻塞覆盖提示两个动作分离（「载入我的未保存草稿」在表单提示里，「撤销助手这次更新」在写入回执里；含版本冲突）；账号已删除清理页 pending / failed / done 与普通登录过期提示。每个场景下方可切换演示状态，所有按钮只改本页内存。
- **覆盖（kb-memory 4.1）**：设定 › 书级知识唯一入口与徽标、六组差异固定标签/计数、本地冲突逐条三选一（不默认选中、不参与全选）、官方来源当前不可见提示；设定 › 写作记忆的用于正文 / 只用于对话（笔记、项目决定）/ 已停用已清除分组、逐条停用/恢复/删除、按组清空（各自确认、项目决定无批量清空）；记忆确认 / 敏感画像提案；作家画像状态（有效 / 已暂停学习 / 已清空 / 暂无内容）、暂停/恢复学习、保存、一键清空与清除水位、5 个分区、敏感提案四动作与修改后确认。
- **与上一轮条目的关系**：本条对应 2026-12-16「写作助手 Harness v2」条中「与原型关系」的残余（当时只有状态/文案目录，无可交互 HTML 原型）。本轮原型为独立设计工件，不改变上一轮的实现口径；上一轮「本批以组件/契约单测 + 既有走查清单验收，不声称有新增截图对照」的结论仍是对实现验收的描述。
- **与真实实现截图的关系**：`4.1-book-scope-sync-panel.png`、`4.1-writing-memory-panel.png`、`4.1-memory-confirm-cards-pending.png`、`4.1-memory-profile-proposal-card.png`、`4.1-writer-profile-modal.png`、`4.1-writer-profile-proposal.png`、`4.3-account-cleanup-failed.png`、`4.3-account-cleanup-done.png` 用于文案/结构/视觉语言对照。其余状态（队列四态、审批 superseded、计划卡、历史会话、覆盖提示、普通登录过期、书级同步冲突明细、清理 pending）**没有现成实现截图**，原型按状态目录与实现源码固定文案绘制并在原型下方备注里逐场景注明，不冒称有真实截图为证。
- **已知偏差及理由**：① 原型数据全部是本地状态、不调后端，回执/终态由本页模拟（真实由服务端快照/命令推进）；② 原型应用窗固定 720 高、助手 dock 426 宽、知识库 dock 286 宽（真实截图 dock 约 350），以便 1440 视口内并置状态面板与演示条；③ 助手原型中间正文区为空书态/覆盖提示表单示意，不是完整写作台；④ 画像弹窗宽 560（真实 480），为同屏展示 5 个分区与敏感提案；⑤ 动效从简（无 180–200ms 进出场、无清理轮询）；⑥ 原型外侧的文档头/场景导航/演示条/备注为设计工件脚手架，不属于产品页面。**共享段零改动**（只用既有 token/语义词汇，不新增主题 token 或基础类）。`design:lint` 严格扫描范围新增这两份 HTML（共 32 文件）且通过；未改任何规则豁免。
- **边界**：两份原型不是 `design:check` 的 parity 基线（该矩阵仍只跑 list.html / preview.html），不进像素比对；未改任何生产代码、未改 openspec 勾选。原型覆盖范围与未纳入的 1.2 状态（队列满、按 run 停止、审批 expired/cancelled、/new /compact 回执等）见对照说明 §1.3/§9。

## 2026-12-16 · 撤回「写作助手 / 知识库记忆」独立 HTML 原型（用户裁决：以真实实现为原型）

- **撤回**：上一轮（同 2026-12-16 条目）新增的两份自包含 HTML 原型 `ai-novel-c端-写作助手对话-原型.html`、`ai-novel-c端-知识库记忆-原型.html`、对照说明 `docs/design-c/drafts/ai-novel-c端-助手与知识库-v2原型对照.md` 与 18 张 `proto-*.png` 截图**作废并删除**；`design-vocab.mjs` 的 `strictGlobs` 中为这两份文件加的两项同步移除。**上一轮条目保留在历史里，不再作为有效基线**。
- **用户裁决**：不得另画独立 HTML 原型壳并以设计稿/截图重做；**以实际代码设计和布局为准，真实实现即原型**。`client/frontend/src` 的组件、`design/chat.css` / `design/book.css` / `design/base.css` 的实际样式与真实运行界面才是状态、布局、文案的事实源。
- **替代证据（真实运行界面）**：`docs/arc/captures/agent-harness-v2/` 现有真实实现截图（既有 `4.*` 截图继续有效）＋本轮从既有 e2e 用例真实 UI 状态补拍的 `real-1.2-*.png` / `real-kb-*.png`（共 46 张：real-1.2 36 张、real-kb 10 张）；逐状态索引见 `docs/design-c/drafts/ai-novel-c端-助手与知识库-v2真实状态图集.md`，索引列明：要求状态 → 真实截图 → 源码文件/组件 → e2e 用例名。
- **覆盖状态（见图集逐项）**：助手 1.2（队列四态与暂停/逐条继续/全部继续、编辑/移除、审批 superseded、记忆确认/敏感画像提案、计划终态与重新发起、历史分页/当前标记/只读、覆盖提示两动作与撤销冲突、账号清理与登录过期）；知识库/记忆 4.1（书级知识入口/差异/冲突/回执/官方不可见、写作记忆管理/停用/恢复/清空、记忆确认/敏感提案、画像状态/暂停/清空/水位）。**e2e 实际采不到的状态在图集中标「未采集（仅单测覆盖）」并说明原因，不用假画代替**。
- **偏差**：不再有「原型 vs 实现」的偏差登记；真实截图与源码不一致处属于实现缺陷，按源码/测试实际结果登记，不在本目录用原型掩掉。`design:check` 的 parity 矩阵不变（仍只跑 list.html / preview.html，这两份已撤原型从未进入矩阵）。
- **共享段**：零改动（不新增 token / 基础类；只撤回 docs 工件与新增真实截图/e2e 截图调用）。
