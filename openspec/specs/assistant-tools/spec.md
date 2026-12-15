# assistant-tools Specification

## Purpose
agent 工具面：后端既有能力封装为封闭注册表的 agent 工具——作家在对话里一句话完成结构管理与世界观起草，写类走授权梯度。

## Requirements

### Requirement: 结构管理动作收编

agent SHALL 提供书结构管理写工具（封闭注册表，写类，走授权梯度默认每写必确认）：确认章纲/撤回章纲确认、章节归档/取消归档、新增一卷、新增一章。写授权卡 SHALL 携带人话预览（作家批前看得见改什么）；拒绝则不执行。结构动作 SHALL 复用既有后端服务（与面板同源），SHALL NOT 新建平行写路径。

#### Scenario: 一句话确认章纲
- **WHEN** 作家说「确认第七章的章纲」
- **THEN** 助手经写工具执行确认（授权卡批复后），回执告知确认完成

#### Scenario: 新增一卷一章
- **WHEN** 作家说「开第二卷，加第一章」
- **THEN** 授权后建卷建章，回执带卷/章定位，左侧目录即时可见

### Requirement: 世界观能力收编

agent SHALL 提供世界观三读/产卡工具：世界观起草（按设定出世界观候选卡）、世界观校验（找设定冲突）、传说建议（从指定章提 lore 候选）——与设定·世界观面板同源（同一后端能力），产物过目采纳，SHALL NOT 自动写回设定。

传说建议工具 SHALL 接受可选章引用，缺省取当前写作前沿章；无可用章或该章正文为空时 SHALL 回人话失败语引导作家先在正文页写一章，SHALL NOT 以异常断流。候选卡 SHALL 保留每条建议的 `set/key/value/origin`（展示名可为「set·key」），SHALL NOT 因展示映射丢弃这些字段；摘要 SHALL 逐条列出建议。

#### Scenario: 起草世界观
- **WHEN** 作家在设定语境说「帮我起草这个世界的设定」
- **THEN** 助手产世界观候选卡（含锚点标注），过目后由作家采纳；不自动写回

#### Scenario: 传说建议按当前章出候选
- **WHEN** 作家在设定语境说「这章有哪些世界要素可以提」
- **THEN** 工具以当前写作前沿章为引用调用同源能力，产出 pick 卡（每条含 set/key/value），摘要逐条列出建议

#### Scenario: 传说建议无章可提
- **WHEN** 全书还没有写过正文的章，作家要求提世界要素
- **THEN** 工具回人话说明「先在正文页写一章再来提」，SHALL NOT 抛异常或返回空卡

### Requirement: 域挂账与启动校验

新工具 SHALL 挂入 scopes 域（结构动作全域共享；世界观挂设定域）并通过启动校验（registry ⊆ 域∪共享）；未挂账工具拒绝加载。

#### Scenario: 启动校验覆盖
- **WHEN** 应用启动装配工具注册表
- **THEN** 校验通过（无表外工具），新工具在全页签可被意图命中

### Requirement: 页面操作工具族——导航与字段级写

注册表 SHALL 新增页面操作工具（除写正文外——对话不代笔纪律不变）：

- `navigate`（kind=read，全域共享，免授权）：跨大视图（书架/写作/设定/预览）与跨章＋章内页签的真跳转，走既有 navigate effect 通道；target 编码 `view[:章ref[:页签]]`，工具层校验视图/页签白名单；
- `write_chapter_fields`（kind=write）：章纲字段 patch 写（章纲概要/出场角色/碰到的挑战/阶段/章末落点/剧情/必须完成的变化/禁止事项/主情绪/本章目标字数），白名单外字段拒绝；落库走 `save_chapter` patch-gates（缺键保现值）。一次传多个字段时 SHALL 按字段族合并（`outline`/`memo`/`emotional_design` 族内互不覆盖），所有 provided 字段 SHALL 全部进入 patch；
- `write_settings_field`（kind=write）：设定字段写，按面板分派（genre 四字段现卡合并后整卡校验落库、story synopsis 单键、world v2 键合并），SHALL NOT 覆盖未提及字段。02 短标签 `core_promise` SHALL NOT 进入 agent 可写集（标签走 `settings_genre_core_promise` 采纳卡；主句写 `promise_note`）。world 字段 SHALL 保留页面契约的原生类型：`no_power` 为布尔、`history`/`factions`/`constraints`/`extra` 为条目数组；SHALL NOT 以字符串化形态落库。
- `write_volume_fields`（kind=write）：卷纲字段 patch 写（卷名/本卷主旨/主要冲突/卷末收在哪里/章数目标/坎的类型/坎的一句话），白名单外字段拒绝；授权卡 preview SHALL 按页面名呈现字段前后，且与 `VolumeUpdate` 同源校验（闭集/上限），写不进去的卡 SHALL NOT 弹出。

字段级写工具 SHALL 走既有服务链（章纲 `save_chapter` patch-gates、设定 caps、卷纲 `volumes.service`），SHALL NOT 直调路由 handler 或伪造表单快照；SHALL 抓取写入前值构造「字段：写入前 → 写入后」对比（授权卡 preview 与 `agent_write_effects` 的 before/after/version 撤销数据源同源）；SHALL 无 feature_key（作家编辑自己的字段不吃付费档位闸）；作用域 SHALL 按编辑面挂域（章纲字段写→章纲域、设定字段写→设定域、卷纲字段写→卷纲域）并过启动校验。

字段级写工具的参数说明 SHALL 与页面可见字段名和实际值形态一致；跨字段同族写入 SHALL NOT 因浅合并丢失（如章纲 `summary`＋`characters`、`required_changes`＋`prohibitions` 同时给出时两条都要落库）。写入链的契约校验（`WorldIn` / `NovelGenreIn` / 章纲字段校验）SHALL 与页面写入口同源，违规值 SHALL 返回人话错误且不落库。

#### Scenario: 字段级写只动给定字段
- **WHEN** agent 调 write_chapter_fields 只写「碰到的挑战」
- **THEN** 该章其他章纲字段保持现值（patch-gates），changes 携带「写入前 → 写入后」

#### Scenario: 章纲一次写同族多字段全部落库
- **WHEN** agent 调 write_chapter_fields 同时写 `summary` 与 `characters`（或同时写 `required_changes` 与 `prohibitions`）
- **THEN** 两个字段都写入并出现在回执 changes 中，SHALL NOT 出现后者覆盖前者导致某一字段静默不落库

#### Scenario: genre 单字段写不覆盖他字段
- **WHEN** agent 调 write_settings_field 写 genre.battlefield
- **THEN** 现卡整体合并后整卡校验落库，core_promise/promise_note/forbidden_list 保持现值

#### Scenario: world 开关与条目保留原生形态
- **WHEN** agent 调 write_settings_field 写 `world.no_power=false` 或写 `world.history` 条目数组
- **THEN** 落库值为布尔 `false` / 条目数组；随后 GET 世界面板读回同一形态（开关为关、条目可见），SHALL NOT 出现字符串 `"False"` 或 Python repr 条目

#### Scenario: 卷纲授权卡按页面名看前后
- **WHEN** agent 调 write_volume_fields 写 `summary`
- **THEN** 授权卡显示「本卷主旨：旧值 → 新值」；未知字段/闭集外值（如 antagonist_type）SHALL NOT 弹卡

#### Scenario: 口述转写主要看什么
- **WHEN** 作家说「把我刚说的这段写进主要看什么」，授权卡批复
- **THEN** write_settings_field 写 genre.promise_note 成功落库（超长/非法值被人话报错拦下）；授权卡 preview 显示「主要看什么：写入前 → 写入后」

#### Scenario: 题材不走字段级写
- **WHEN** agent 被要求写 01 题材
- **THEN** write_settings_field 拒绝 theme/sub_genre（白名单外）；题材经题材目录采纳卡成对写入

### Requirement: 任务计划工具

注册表 SHALL 新增 `update_plan` 工具（kind=read 的会话状态工具，全域共享，免授权）：入参 `items`（每项含稳定 id、人话标题、状态）＋ `mode`（replace/merge，缺省 merge）＋可选 `note`。该工具 SHALL 只写会话内任务计划，SHALL NOT 写书内数据、SHALL NOT 触发授权梯度、SHALL NOT 出现在写类授权卡清单。

工具结果摘要 SHALL 是人话回执（如「计划已更新：3 件，做完 1 件」），SHALL NOT 回显裸 JSON。计划工具 SHALL 挂入共享读集并通过启动校验（registry ⊆ 域∪共享）；连续同工具同参数的调用去重守卫照常生效。

#### Scenario: 建立计划

- **WHEN** 模型在一条多交付物请求的首步调用 `update_plan` 建三项计划
- **THEN** 会话内计划建立，工具回执为人话摘要，不弹授权卡、不写书内数据

#### Scenario: 更新状态

- **WHEN** 模型完成第一项后调用 `update_plan` 把该项置为做完
- **THEN** 计划快照更新，回执说明当前完成件数

#### Scenario: 启动校验与去重

- **WHEN** 应用启动装配注册表且模型连续两次同参调用 `update_plan`
- **THEN** 启动校验通过（工具在共享读集）；第二次调用被去重劝退，不执行

### Requirement: 起草工具入参分层——素材与写法约束

`draft_arc` 的参数 SHALL 拆为两层：`material`（素材——设定、人物、世界观等故事内容）与 `constraints`（写法约束——主题、节奏、文风、披露时机等，只影响怎么写，不是故事内容）；`input` SHALL 保留为兼容别名（`material` 为空时回落 `input`）。

工具层 SHALL 以明确分隔块把两层拼给既有能力核，SHALL NOT 让写法约束混进故事素材被当内容扩写。产物卡 SHALL 回显本次使用的写法约束（人话标签「写法约束」），使作家能核对「按哪条约束校准」。

#### Scenario: 分层入参

- **WHEN** 模型调用 `draft_arc`，`material` 写故事素材、`constraints` 写「真谛前期不点，中期撕开」等写法要求
- **THEN** 能力核收到带分隔的两段文本；写法约束不被扩写成故事内容

#### Scenario: 旧调用兼容

- **WHEN** 旧提示词或旧调用只传 `input`
- **THEN** 工具按 `material` 回落处理，行为与本次变更前一致

#### Scenario: 卡面回显约束

- **WHEN** 带 `constraints` 的 `draft_arc` 返回文本卡
- **THEN** 卡面出现「写法约束」行，列出本次约束；作家过目后可采纳

### Requirement: 当前设定页字段按需查询

助手 SHALL 通过只读工具 `read_page_fields` 按需查询当前设定面板的字段清单与已保存现值，SHALL NOT 依赖自动注入的页面字段值：

- 工具 SHALL 为零参数；当前面板 SHALL 由请求的 `thread`（`set:<panel>`）决定，模型 SHALL NOT 传 `thread/page/book_id`。
- 工具 SHALL 只挂设定域（`set:*`）；SHALL NOT 返回章节正文/章纲、别的面板、别的书、模型配置、未保存输入或选中文字。
- 返回 SHALL 包含：当前面板名、字段中文标签、可写字段键、已保存现值、未保存提醒（如有）；题材面板 SHALL 覆盖 01 题材目录＋02 主要看什么＋03 绝对禁止＋04 吃苦指数＋05 本小说斗什么，且与 `read_settings(genre)` 同源渲染。
- 值 SHALL 裁短并受总预算约束；空字段 SHALL 统一显示「未填」（数值格可用「未定」）；读失败 SHALL fail-soft 成可读提示，不打断对话。
- 工具描述/设定纪律 SHALL 定义调用条件：作家用「这个/这格/这里/这一项/当前页面」指字段但未点名，或要按现值改/补，或问本页哪些填了哪些没填，或写前目标字段不唯一时 SHALL 先调；字段已点名且值在上下文、通用知识、导航/命令、同轮已调且页面未变、与页面无关的讨论 SHOULD NOT 调。
- 同一轮同一面板 SHALL 最多查询一次；页面/面板变化后才重新查询；写工具 preview 自读 before，SHALL NOT 为 preview 额外查询。
- 查询后仍不唯一 SHALL 用返回的字段名向作家确认一句；SHALL NOT 猜页面上不存在的字段或把「未填」当值写回。

#### Scenario: 「这格」指代
- **WHEN** 作家在题材页说「这格改成更狠的」，未点名字段
- **THEN** 助手先调 `read_page_fields`，按返回的 02/03/05 候选用字段名问一句，不直接写、不猜

#### Scenario: 字段已点名
- **WHEN** 作家说「把 02 主要看什么改成『靠算计翻盘』」
- **THEN** 助手不调 `read_page_fields`，直接走写工具；preview 自读 before

#### Scenario: 页面状态盘点
- **WHEN** 作家问「这页还有哪些没填？」
- **THEN** 助手调 `read_page_fields`，逐格如实报已填/未填，不编值

#### Scenario: 未保存修改
- **WHEN** 页面有未保存修改，作家问「我刚改的主要看什么你看到了吗？」
- **THEN** 工具结果头标明「已保存值」与「本页有未保存修改」；助手说明读到的是已保存值，并问按哪个写

#### Scenario: 非设定页
- **WHEN** 作家在章纲页问「这页有几个问题？」
- **THEN** 工具不在本域；助手用 `read_outline`/`read_chapter`，不调 `read_page_fields`

### Requirement: 正文检测问题行按需查询

助手 SHALL 通过只读工具 `read_prose_checks` 按需查看一章正文被检测标出的问题行，SHALL NOT 依赖自动注入的检测结果：

- 工具 SHALL 为只读低风险、声明 feature `human-taste`，经统一 PolicyEngine 的档位矩阵检查；无对应权益时 SHALL 返回升级引导、不返回检测结果且不执行 handler，SHALL NOT 因只读而免档位；`chapter_ref` MAY 缺省（＝当前聚焦章）。
- 结果 SHALL 包含两段：人味检测（本地现算：人味率/条数汇总；逐条段号＋级别（一票否决/提示）＋规则名＋该段整句原文＋为什么＋改法）与朱雀检测（最近一次存档：判 AI/疑似的段号与原句、结果是否过期；无存档如实说明）。
- 正文源 SHALL 按此优先级：请求章恰为当前章且有屏上文本 → 屏上文本（头部标注「按屏上当前正文现算（可能有未保存改动）」）；否则 → 已保存正文（头部标注来源；`page_unsaved` 含未保存而拿不到屏上文本时 SHALL 提示结果可能与屏上标注不一致）。SHALL NOT 用屏上文本冒充别的章。
- 朱雀存档与当前正文指纹不一致时 SHALL 标注「结果已过期」，只给段号/级别、SHALL NOT 给原句（段号可能对不上，防误导），并提示重新检测。
- 结果 SHALL 受总预算约束（明细超出记「后面 N 条先不展开」）；空正文/缺章号 SHALL fail-soft 成可读提示。
- 工具 SHALL 只挂正文域（`ch:prose`）与文风域（`ch:style`）；工具描述与正文纪律 SHALL 定义触发条件：作家提到人味检测/朱雀检测/标红/标黄/标记的问题行，或要复述、解释、按这些问题行改时先调；整章正文仍用 `read_chapter`。

#### Scenario: 无 human-taste 权益时被门控

- **WHEN** 用户没有 `human-taste` 权益却调用 `read_prose_checks`
- **THEN** PolicyEngine 返回 upgrade_required 与升级引导卡，工具不执行、不返回检测问题行；有权益用户才看到结果

#### Scenario: 屏上未保存正文的问题行
- **WHEN** 作家在正文页（正文尚未保存）问「人味检测标红的几行你都看到了吗」
- **THEN** 助手调 `read_prose_checks`（缺省当前章），结果头标注「按屏上当前正文现算」，逐条给出段号/原句/为什么/改法，与屏上标注同口径

#### Scenario: 跨章提问
- **WHEN** 作家在打开第 7 章时问「第 3 章人味检测标了什么」
- **THEN** 工具用第 3 章已保存正文现算，SHALL NOT 拿第 7 章屏上文本冒充

#### Scenario: 朱雀存档过期
- **WHEN** 朱雀档案是在正文修改前测的
- **THEN** 结果标注「正文改过，结果已过期」，只列段号与级别、不给原句，并建议重新检测

#### Scenario: 非正文域
- **WHEN** 作家在章纲页问检测问题行
- **THEN** 工具不在本域，助手用 `switch_tab` 引导切到正文页签

### Requirement: 题材目录选择工具

助手 SHALL 具备「按标题选 01 题材目录」的能力，与题材四格（爽点/红线/代价/战场）区分：

- 只读工具 `read_genre_catalog` SHALL 返回封闭题材目录（`genres/theme_catalog.py` 的全部大类与子类，含解读与案例），供模型按书名/简介判断；SHALL NOT 允许模型自造目录外题材。
- 产卡工具 `settings_genre_pick` SHALL 接收 `theme`（必填）、`sub_genre`（可空）、`note`（理由，可空），并按目录校验：大类不存在或子类不属于该大类时 SHALL 返回可读的可选清单（不抛裸异常、不落库）。
- 合法调用 SHALL 产出采纳卡，payload 为 `{stype:"genre", field:"catalog", value:{theme, sub_genre, note}}`；工具 SHALL NOT 直接写设定（写回只在作家点采纳后发生）。
- 助手在作家说「选/定/判断/推荐题材」「这本书算什么题材」时 SHALL 优先使用上述两工具；SHALL NOT 用 `settings_genre_core_promise` 等四格工具顶替「选题材」。说「爽点/红线/代价/斗什么」时才用四格工具。
- 两工具 SHALL 在设定域（`set:` 线程）声明；读工具 `read_genre_catalog` 不声明付费 feature_key（按 PolicyEngine 矩阵作为共享读，不因 kind 跳过矩阵），产卡工具沿用 `settings-ai-fields` 档位。读类工具若未来声明 feature，必须经同一矩阵门禁，不得另设“免档位”旁路。
- 设定域内，作家消息命中「根据/按标题选/定/判断/推荐题材」「这本书算什么题材」时，循环 SHALL 首步确定性调用 `read_genre_catalog`（显式 chip tool_hint 优先；域外不触发），确保目录真值进入当轮上下文。

#### Scenario: 按标题推荐题材
- **WHEN** 作家说「根据标题，帮我选定题材」
- **THEN** 助手先读题材目录，再给出一个大类＋子类（或仅大类）的推荐卡，含推荐理由；不产出爽点/红线等四格卡

#### Scenario: 目录外题材被拒
- **WHEN** 模型传入目录外的 `theme` 或不属于该大类的 `sub_genre`
- **THEN** 工具返回可选清单的人话提示，不产卡、不写库，模型可改对后重试

#### Scenario: 采纳写回 01 题材
- **WHEN** 作家在题材推荐卡点「采纳 · 写入」
- **THEN** 写回本书 `theme`/`sub_genre`，其余题材四格与设定字段保持不变，并给可读回执

#### Scenario: 目录读工具走统一矩阵

- **WHEN** 模型调用 `read_genre_catalog`
- **THEN** 执行前仍经 PolicyEngine：无 feature 声明时按共享读评估；若声明了 feature 则按对应档位检查，不能借只读绕过

### Requirement: 设定读面——五格与简介真值

`read_settings` 工具 SHALL 在既有 premise/world/cast/hooks 之外新增两个共享读分区，使模型按需可读设定页现值（与 `read_page_fields` 分工：本工具给全量/全文按需细读，`read_page_fields` 给当前面板字段＋已保存现值；两者都不自动注入提示词）：

- `genre` 分区：返回题材五格现值与未填点名（未填字段逐格点名「未填」，已填给值；题材含大类＋子类；禁忌/战场为中文词汇 label）——与题材目录工具（读 36 类封闭目录的「可选值」）分工明确：本分区读「这本书现在填了什么」。
- `intro` 分区：返回简介现值；无简介时返回「（简介还没有内容）」。
- 两分区 SHALL 保持共享读属性（全域页签可读、免授权），并随注册表过启动校验。

#### Scenario: 读五格现值

- **WHEN** 模型在任意页签调 read_settings(area="genre")，五格已部分填写
- **THEN** 返回已填字段现值＋未填字段逐格点名（非整段空白或异常）

#### Scenario: 读简介

- **WHEN** 模型调 read_settings(area="intro") 且简介已写
- **THEN** 返回简介全文（预算截断内）；未写时返回「（简介还没有内容）」

#### Scenario: 全域可读

- **WHEN** 作家在章纲页签让助手「看看题材定了没」
- **THEN** read_settings 在共享读集内可被调用，模型如实报五格状态

### Requirement: 字段写入核的形状与合并

字段写入工具 SHALL 按字段族正确合并与写入，SHALL NOT 因浅合并或字符串化造成数据丢失/类型损坏：

- `write_chapter_fields` 一次写同一族多个字段（`summary+characters` 同属 outline，`required_changes+prohibitions` 同属 memo）时，SHALL 逐族深合并，两个字段都落库；preview 与写 effect（`agent_write_effects`）的 changes 与实际落库一致；
- `write_settings_field` 写世界条目（history/factions/constraints/extra）SHALL 按结构化行写入（合并/去重/上限），SHALL NOT 以 `str(value)` 的 Python repr 落库；
- `write_settings_field` 写 `no_power` SHALL 落布尔，SHALL NOT 落字符串 `"False"`（读取侧仍为真）；
- 参数形状不合法时 SHALL 返回可读错误并零写入，SHALL NOT 以字符串兜底落库。

#### Scenario: 章纲同族双字段
- **WHEN** 助手一次写 summary 与 characters
- **THEN** 两个字段都在库中且 preview 与写 effect 都记录二者

#### Scenario: 世界条目结构化
- **WHEN** 助手写世界势力/铁律条目
- **THEN** 库中为结构化行数组，世界面板 GET 能显示全部条目，不出现空列表或 repr 字符串

#### Scenario: 关闭现实向
- **WHEN** 助手把 no_power 从 true 改为 false
- **THEN** 读取侧得到布尔 false，现实向开关确实关闭

#### Scenario: 非法形状零写入
- **WHEN** world 条目收到非数组/非对象形状
- **THEN** 返回可读错误，库与版本历史零变化

### Requirement: 工具输入输出契约与启动校验

工具注册表 SHALL 为每个工具配套一份契约：输入 JSON Schema（与 `Tool.parameters` 同源，不得手写第二份）、由 schema 派生的合法输入形状示例、按 kind 声明的输出形状、以及 `ToolResult` envelope 的输出形状示例。

契约示例 SHALL 只用于**参数校验失败时**回喂给模型；SHALL NOT 全量注入系统前缀，SHALL NOT 作为常驻工具目录内容。示例 SHALL 标注为形状示例，SHALL NOT 包含真实书稿或作家数据。

启动校验 SHALL 双向对拍：每个注册工具都有契约、契约没有孤儿；缺契约/孤儿 SHALL 让启动失败，不得静默跳过。

#### Scenario: 注册表全量有契约

- **WHEN** 应用启动装配工具注册表
- **THEN** 每个工具都能取到输入 schema、输入形状示例、输出形状与输出示例，启动校验通过

#### Scenario: 示例是合法形状

- **WHEN** 某工具的输入形状示例按该工具 schema 校验
- **THEN** 示例通过 required/type/enum 校验，不把必然被拒的示例交给模型

#### Scenario: 缺契约拒绝启动

- **WHEN** 注册表存在一个没有契约的工具
- **THEN** 启动校验失败并指出工具名，应用不以缺契约状态提供服务

### Requirement: 页面字段说明书（read_page_schema）

agent SHALL 有零参数只读工具 `read_page_schema`，按当前页面（thread）返回字段元数据：页面可见名、别名、字段键、类型/上限、写入口。agent 写改前 SHALL 先用它把作家说法做精确或语义匹配，再按写入口请求授权写入。

- 覆盖有字段级写入口的页面：设定题材/简介/世界、章纲、卷纲；无字段级写入口的页面 SHALL 如实说明并指向现值读取工具，SHALL NOT 编造字段。
- SHALL 只给元数据、不给现值；现值走 `read_page_fields`（设定）/`read_chapter`（章纲，按本表逐格）/`read_outline`（卷纲，按本表逐格）。
- 字段标签 SHALL 与页面小标题一致（复用写核字段名单一源）；类型/上限 SHALL 与写链契约一致。
- 匹配仍不唯一时 agent SHALL 用字段名问一句，SHALL NOT 猜字段。

#### Scenario: 按页面说法找到对应字段
- **WHEN** 作家说「把主要看什么改成……」
- **THEN** agent 先调 `read_page_schema` 得到「主要看什么 → promise_note｜≤200 字｜write_settings_field」，再按该键请求写入；`core_promise` 标为「页面标签，不直接写」并指向「出爽点」采纳卡

#### Scenario: 非字段写页面
- **WHEN** 在角色/主线/文风/正文等没有字段级写入口的页面调用
- **THEN** 工具返回「本页没有字段级写入口」并指向对应面板/AI 卡与现值读取工具，SHALL NOT 列出可写字段

### Requirement: 执行类工具声明所需能力键

工具注册表 SHALL 为每条执行类工具（书内实体写、知识库写、页面字段写）声明所需能力键 `assistant-execute`；读类与只读检索工具 MUST NOT 要求该键；该键只表示执行类能力，不替代 feature_key/档位矩阵——读类工具已声明的 feature（`read_prose_checks→human-taste`、`kb_search_craft/kb_read→kb-official`）仍 SHALL 经 PolicyEngine 门控。启动校验 SHALL 拒绝缺少能力键声明的执行类工具（fail loud，不静默放行）；对拍测试 SHALL 枚举注册表并双向断言：执行类工具清单与声明集合一致、读类工具不含该键。

#### Scenario: 缺声明启动失败
- **WHEN** 某执行类工具未在注册表声明 `assistant-execute`
- **THEN** 启动校验以明确错误拒绝加载，指出工具名与缺失键

#### Scenario: 注册表对拍
- **WHEN** 运行工具注册表对拍测试
- **THEN** 所有执行类工具均声明 `assistant-execute`，所有读类/只读工具均未声明，双向无遗漏

#### Scenario: 执行前判定顺序
- **WHEN** 助手调用带声明的执行类工具
- **THEN** 框架先判 `assistant-execute`（无权即回升级事件），有权后再进入既有授权梯度（授权卡/放行）流程

#### Scenario: 读类工具缺能力键但仍需档位

- **WHEN** 一个带 `feature_key` 的只读工具被调用
- **THEN** 它不要求 `assistant-execute`，但仍必须经对应 feature 的档位判定；无权益即升级引导，不执行 handler

### Requirement: 写法候选按概念分桶并附书级文风草稿

`kb_search_craft` 的检索结果 SHALL 按概念分段返回：手法候选段、场面级文笔/文风候选段；两段各自按既有确定性打分排序取前 N（N 为调用方 limit）。某段零候选时 SHALL 明确说明原因——场面级文笔/文风段为零时 SHALL 说明「库内没有场面级文笔/文风条目；全书级文笔/文风不参与写章检索」，SHALL NOT 静默省略该段或让调用方误以为知识库只有手法。

当本书文风三区为空（`style.role/rules/craft/few_shot_examples` 全空）时，检索结果 SHALL 追加「本书文风三区未配置」段：按本书题材取知识库**全书级**文风/文笔草稿（与 `GET /settings/style/kb-draft` 同一取数口径：同题材＋跨题材通用、`when_json` 为空、用户条目＋官方基线 merged），按与本章剧情的词重合度取前 6 条（名称＋写法短句）。该段 SHALL 标注「非写章块条目、不进 picks；建议在设定·文风 → 按题材填文风采纳，长期生效」。工具 SHALL NOT 写任何书设定或 KV。

当本书文风三区已配置时，SHALL NOT 追加该草稿段（避免与书级文风重复）。

#### Scenario: 候选按概念分桶

- **WHEN** 本书题材内同时存在手法条目与场面级文笔/文风条目，且均与本章剧情有词重合
- **THEN** 结果分「手法」「场面级文笔/文风」两段返回，各自排序取前 N，调用方可分别挑选

#### Scenario: 场面级文笔/文风为零时说明原因

- **WHEN** 候选域内文笔/文风条目全部是全书级（`scope=base`），场面级为 0
- **THEN** 场面级段 SHALL 明确显示「无场面级文笔/文风条目；全书级不参与写章检索」，SHALL NOT 只返回手法段而不解释

#### Scenario: 三区为空时附书级草稿

- **WHEN** 本书 `style` 三区全空，且知识库存在本书题材的全书级文风/文笔条目
- **THEN** 检索结果追加「本书文风三区未配置」段，列出至多 6 条草稿（名称＋写法短句）与采纳出口；书设定与 KV 均不发生写入

#### Scenario: 三区已配置不附草稿

- **WHEN** 本书 `style` 三区已配置且存在书级文风基线
- **THEN** 检索结果不出现草稿段（书级文风由 system 层 `{style_block}` 承载）

### Requirement: 方案卡 picks 参数形态兼容与失败可见

`draft_prose_plan` 的 `picks` 参数 SHALL 同时接受数组形态与 JSON 字符串形态（字符串先按 JSON 解析，解析结果为数组则按数组处理）。解析失败或结果非数组时 SHALL 返回失败回执并说明原因，SHALL NOT 静默按空数组处理。

回执 SHALL 区分三种状态并如实呈现：未带条目（picks 为空）、N 个条目 id 无效已剔除（逐个点名）、已解析 N 条（列条目名）。picks 为空时回执 SHALL 提示「提示词里若引用了知识库条目，请把对应 entry_id 放进 picks」，避免「对话里说选中、卡上却零条目」的自相矛盾。

#### Scenario: JSON 字符串形态成功解析

- **WHEN** agent 以 `picks: "[{\"entry_id\":\"e1\",\"reason\":\"…\"}]"` 字符串形态提交
- **THEN** 方案卡 picks 解析为 1 条有效条目，生成时写法块按该条目注入；回执显示「已解析 1 条」而非「未命中」

#### Scenario: 非法形态明确报错

- **WHEN** `picks` 是既非数组也非合法 JSON 数组的形态（如纯文本、对象、坏 JSON）
- **THEN** 工具返回失败回执并说明期望形态，SHALL NOT 出卡、SHALL NOT 静默清空

#### Scenario: 空数组如实说未带条目

- **WHEN** `picks` 为 `[]`
- **THEN** 方案卡正常出卡，回执明确「未带写法条目」并提示核对提示词里是否引用了未登记的条目

#### Scenario: 无效 id 剔除并点名

- **WHEN** `picks` 含一个库内不存在的 entry_id
- **THEN** 回执显示「1 个条目 id 无效已剔除」并带出该 id；有效条目照常进卡

### Requirement: 工具策略元数据与启动校验

每个注册工具 SHALL 声明策略元数据：effect（read/generate/write/internal/navigate）、feature（可空）、domain、risk 与 approval 等级；未声明或引用不存在 handler/feature/域的工具 SHALL 在启动校验中 fail loud。工具执行前 SHALL 由 PolicyEngine 统一判定，工具 handler 内 SHALL NOT 再以 kind 或零散条件绕过策略；工具契约校验（参数/结果）与策略校验 SHALL 分别负责形状与权限，二者不可互相替代。

#### Scenario: 新工具缺策略声明

- **WHEN** 开发新增工具但未定义 effect/approval 等策略字段
- **THEN** 启动校验失败并列出缺失字段，工具不被加载

#### Scenario: 工具 handler 不能被绕过

- **WHEN** 任何调用路径到达工具执行层
- **THEN** 策略结果已先计算并写入 run/step 事件；缺策略/拒绝时 handler 不运行

#### Scenario: 读类工具声明 feature

- **WHEN** 读工具声明 `feature=kb-official`
- **THEN** 策略矩阵把它当作需要档位的能力，界面对免费用户出升级引导而非执行
