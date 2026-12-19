## ADDED Requirements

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

## MODIFIED Requirements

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
