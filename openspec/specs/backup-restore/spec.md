# backup-restore Specification

## Purpose
C端 备份导出与恢复导入：把用户的全部小说资产打包为与数据库无关的开放格式文件（yaml/md），并能从包完整恢复；同时携带账号与模型配置的配置包，使升级/换机后无需重配。是 C端 长期本地升级向前兼容的保底能力。

## Requirements

### Requirement: 双包格式契约 v1

双包契约新增/明确以下字段归属（其余不变）：

- `chapters/{ref}.yaml` 的出场引用行 SHALL 携带 `state_change`（可空）；导入 SHALL 原样落库。
- `relations.yaml` 的关系记录 SHALL 携带 `origin_chapter`（章 ref 形式，可空）；导入 SHALL 按 ref→id 重绑为 `origin_chapter_id`，目标章不存在时 SHALL 留空并计入导入告警（不阻断）。
- `hooks/hooks.yaml` 的伏笔行 SHALL 携带 `planned_volume_no`（可空，计划收束卷号）；导入 SHALL 原样落库，键缺失按空处理（加键兼容，格式版本号不变）。
- `chapter_reconcile`（归档收尾提案/进度）SHALL 属**运行态待办，不随包**——包边界原则：丢了不心疼的内容不进包；登记归属即界外。
- 导出 SHALL 在包内 `manifest` 或相应段登记上述字段的存在（格式版本号不变，加键兼容）。
- 既有约束 SHALL 原样保留：包为数据库无关 yaml/md、章引用一律 ref 形态、versions/archives 冻结原文不重排；`token_log`、模型切换历史、埋点 events、助手内部 run/queue/工具事件日志不随包。自 `format_version: 10` 起，完整备份额外按「助手数据随完整备份」requirement 携带助手会话/卡片/计划/审批回执、书级决策、画像与书级记忆；这不等于把内部运行事件日志导出。活动 run、队列/提交快照（含 `prose_text`）、待确认记忆交互/未决审批也不随任何包。

#### Scenario: v3 包含伏笔段且不含旧 KV 键

- **WHEN** 对含伏笔的书执行导出
- **THEN** 包内存在 `hooks/hooks.yaml`（章引用为 ref 形态），不存在 `settings/hooks.yaml`

#### Scenario: 备份导出双包

- **WHEN** 已登录用户在设置发起备份并选择保存目录
- **THEN** 所选目录内生成资产包与配置包两个 zip，包含全部活跃书的 8 类资产对象与全部 api_configs（密钥明文，本机解密导出）
- **AND** 用量台账（token_log）、模型切换历史、埋点（events）、助手内部 run/queue/工具事件日志不出现在任何包内；完整备份 v10 的助手用户会话/决策/画像/书级记忆按助手段出现

#### Scenario: 冻结原文不重排

- **WHEN** 导出含版本快照与归档的书
- **THEN** versions/*.json 与 archives/*.md 的内容为库内原文字节级直写，不做任何格式转换

#### Scenario: format_version 演进规则

- **WHEN** 导入端遇到包内 format_version
- **THEN** 缺失（v0 旧包）按兼容模式全量回吃；v1–v4 按既有版本门槛（1=v1 契约、2=角色 v2、3=伏笔段、4=本 change 卷纲段换代；**≤3 包的卷纲段不承诺恢复**——旧键不承载、静默忽略，属本版豁免登记，见卷纲段契约）；v5–v9 按各自既有段契约读取；v10 读取助手数据段（缺失/空按旧备份缺段规则，不触碰现有助手数据）；大于当前支持版本 v10 拒绝并提示「请先升级应用」
- **AND** 未来演进：加键=兼容不升版；删键/改布局=升版，读窗策略按当次 change 另行裁定（本版按无用户口径豁免 N-1）

#### Scenario: 出场引用带状态变化跨机恢复

- **WHEN** 导出含「第 3 章出场沉舟 state_change=从犹豫到决意」的包并在新机导入
- **THEN** 该字段原样恢复，且「截至本章」视图可显示

#### Scenario: 关系来源章跨机重绑

- **WHEN** 导出关系记录 origin_chapter=vol-1-ch-5 并在新机导入
- **THEN** 来源章重绑为对应章 id；若该章缺失则来源留空并出现导入告警

#### Scenario: 计划收束卷跨机恢复

- **WHEN** 导出含「伏笔 #H-0007 planned_volume_no=3」的包并在新机导入
- **THEN** 该字段原样恢复；旧包（无此键）导入按空处理且不报错

#### Scenario: 收尾提案不随包

- **WHEN** 作者有 3 条待确认提案未处理即导出全书
- **THEN** 包内不含提案数据，新机导入后提案区为空（不视为数据丢失）

### Requirement: 备份导出（目录选择+后端直写）

备份导出 SHALL 通过壳层原生目录选择框（js_api 桥）由用户指定保存目录，后端（本机进程）直接将双包写入该目录并提供进度查询；无壳环境回退 HTTP 下载。单书交付导出 SHALL 通过壳层保存框指定文件名。

- 备份与「下载成稿」（`manuscript-download` 能力）SHALL 共用全局单飞任务机制：同一时间全系统只允许一个任务（备份或下载）在跑；互斥被触发时 409 响应 SHALL 携带在跑任务的类型（`running_kind`），备份被下载挡回时前端提示 SHALL 说明「已有下载在进行」。
- 账号菜单备份项的提示文案 SHALL NOT 使用「导出」动词（「选择文件夹导出」→「选择文件夹保存」）；书卡菜单的单书交付「导出」用法不变。

#### Scenario: 选目录一键备份

- **WHEN** 用户点「选择保存位置」完成目录选择并发起备份
- **THEN** 后端将资产包与配置包写入所选目录，前端轮询获得真进度（逐书阶段）
- **AND** 磁盘满/权限错误时给出人话原因与「换个位置/重试」出口，已写文件清理语义明确

#### Scenario: 单书交付导出

- **WHEN** 用户在书卡菜单点「导出」
- **THEN** 通过保存框得到《书名》-作品包-日期.zip，不含任何配置或密钥

#### Scenario: 备份被进行中的下载挡回

- **WHEN** 下载成稿任务进行中用户发起备份
- **THEN** 备份发起被拒绝（409），响应体标明在跑任务为下载，前端提示「已有下载在进行」且不并发写盘

### Requirement: 恢复导入（双槽位+逐书原子）

恢复 SHALL 提供两个明确槽位（作品备份/账号与模型配置）分别选择文件，至少一项；parse 校验归并预览（作品块+配置块分块、冲突标记、warnings 通道），persist 按**书为原子单元**逐书落库（单书单事务全成全败，书间独立，失败可单独重试），配置包落库后执行**智能挂回**（active 配置唯一→全挂；书内模型名命中恰一个配置→挂之；否则置空待选），挂回以本书当前是否已有挂接的模型配置为准，已有则不重挂（幂等）。同名书恢复为《书名（备份）》递增命名；同名配置跳过不覆盖。免费额度只拦新建，恢复放行。每书成功落库 SHALL 立即持久化（显式提交，不依赖数据库方言的隐式提交行为），persist 成功返回前书、配置与挂回结果 SHALL 全部持久化（对新会话/新请求可见）；挂回环节失败时，persist SHALL 以错误结束，已成功落库的书 SHALL 保持（逐书原子），挂回不生效（相应书置空待选）。

#### Scenario: 双包一次恢复

- **WHEN** 用户选择资产包与配置包并发起恢复
- **THEN** 书与配置全部恢复，完成摘要报告恢复数、挂回结果（已接回/待选择）与 warnings
- **WHEN** 用户只选择作品包
- **THEN** 仅恢复书，配置保持现状（合法单包）

#### Scenario: 坏包不落半截

- **WHEN** 包损坏/路径穿越/format_version 过高/元数据缺失
- **THEN** 422 整包拒绝（或按容错矩阵跳过单项+warning），数据库无半截行

#### Scenario: 恢复后可再导出（幂等）

- **WHEN** 恢复完成的项目再次导出
- **THEN** 新包与原包目录布局与 yaml 键集合相等（防「导入即降级」漂移）

#### Scenario: 单配置恢复全链可用

- **WHEN** 用户恰好有一个 active（非朱雀）模型配置，恢复包含至少一书的包
- **THEN** persist 成功返回，摘要报告挂回结果为已接回，书在新会话可见且已挂接该配置

#### Scenario: 智能挂回持久生效

- **WHEN** 恢复完成后再发起新请求（书架、写作、再导出）
- **THEN** 已挂回的模型配置关联仍然生效，不随本次请求结束丢失

#### Scenario: 挂回异常书保持

- **WHEN** 挂回环节发生异常（如配置数据异常）
- **THEN** persist 以错误响应结束，挂回结果不生效（相应书置空待选），挂回前已成功落库的书保持原样不回滚（逐书原子）

### Requirement: 旧库留档与升级演练

新版本启动 SHALL 按库文件版本治理处理存量数据（**语义单源在 db-generation 能力**，本条只引用不另立口径）：本版库不存在则空库启动并将旧版本库、旧命名库（`novel.db`）与历史 `.legacy-*` 文件列为迁入候选（源文件只读，永不自动改名或删除）；「升级即整库留档重置」与「代内补列」旧机制均已退役。任何 schema 破坏性版本的发布验收 MUST 包含 version-chain 全链演练（db-generation 口径）：seed 旧版本库→装新版（源文件逐字节不变＋空库＋候选检出断言）→**带回**（含密钥转接与预置题材源行胜出，计数与等价对拍）→迁后新格式导出→导入 roundtrip 全绿；loginless-export 阶段（免登导出→包内无配置块）同门执行。带回的用户入口与呈现（告知卡四步、稍后带、不完整提醒）以 db-generation 的「带回告知卡」requirement 为准。

#### Scenario: 升级后旧数据可救

- **WHEN** 用户升级后删除新库（极端救援）
- **THEN** 旧版本库文件原样保留，重新启动可再走带回找回；或以旧库机器上的免登导出包在新库导入 roundtrip 全绿
- **AND** 任何历史文件全程未被新版本触碰

#### Scenario: 演练留档断言

- **WHEN** 旧形态库（含旧卷纲字段）装入本版启动
- **THEN** 空库以新 schema 启动且旧文件字节不变，候选端点检出该文件（不再产生自动改名留档）

#### Scenario: 已声明退役差异不留档

- **WHEN** 历史留档机制（archive_if_legacy 三件套改名）被移除
- **THEN** 同版本损坏库以 `.corrupt-<stamp>` 隔离件形式保留并只读可见（隔离件不进迁入候选，成因不明需人工判定）；历史上已存在的 `.legacy-*` 文件全部纳入迁入候选枚举

### Requirement: 角色段的导入导出契约（v2）

资产包的角色段 SHALL 随本次改版升到 `format_version: 2`：角色与人物关系从"派生键的文件树"改为**真表结构**的导出形态，并保留 N-1 读窗（**新版 SHALL 能读旧包**；旧版本读新包不在承诺内——本机应用回退会触发旧库留档，须由新版重新导入）。导入 SHALL 把旧包（v1，角色为若干平铺字段的 yaml）按映射搬进新形状：已有归属的字段逐格落位、**无归宿的老字段只保留原文、不上界面**。导入 SHALL NOT 把角色写回旧的派生键位置（`character:` 前缀），且恢复完成后该前缀下的行数 SHALL 为 0。角色与关系的 id SHALL 在"导出 → 导入 → 再导出"后保持稳定；出场引用未命中角色时 SHALL 落原文快照并在恢复摘要里计数告警，SHALL NOT 使整包导入失败。包内出现多位主角或重名时，导入 SHALL 做确定性收敛并给出告警。

#### Scenario: 新包导出形态
- **WHEN** 用本版导出资产包
- **THEN** 角色段以新形态落盘（不再写旧的角色目录树），元数据 `format_version` 为 2

#### Scenario: 读旧包并搬进新形状
- **WHEN** 导入一个 v1 资产包
- **THEN** 角色与其关系的可归属字段全部落位，无归宿字段的原文被保留，界面不展示它们；老包缺的格保持为空等待作者补

#### Scenario: 角色不写回旧位置
- **WHEN** 导入完成后检查存储
- **THEN** `character:` 前缀下的行数为 0，角色数据只存在于新结构里

#### Scenario: id 往返稳定
- **WHEN** 导出后导入、再导出同一本书
- **THEN** 角色与关系记录的 id 逐条一致

#### Scenario: 出场引用未命中
- **WHEN** 包内某章的出场角色名在书中找不到对应角色
- **THEN** 该名字按原文快照保留，恢复摘要里计数告警，整包导入仍然成功

#### Scenario: 包内多主角
- **WHEN** 导入的包里有多位主角或重名
- **THEN** 导入按确定性规则收敛（保留最早的一位，其余降级 / 重名报错），并在摘要中给出告警

### Requirement: 伏笔段的导入导出契约（v3）

- 导出端 SHALL 把 novel_hooks 行序列化为伏笔段：章引用四列做 id→ref 解析（无法解析的置空）；seq 原样导出。
- 导入端 SHALL 在「章循环落库之后」执行 ref→id 重绑（与既有的「characters 先于 chapters」顺序约束并存，落库顺序须显式注释）；目标 ref 不存在时 SHALL 置 NULL 并计入 warnings，SHALL NOT 丢行。
- v1 读窗：导入器 SHALL 接受旧包 `settings/hooks.yaml` 的三数组形状——数组名→status；`introduced_in` 自由文本经规范归一后按章 ref 绑定 introduced_chapter_id（绑不上置 NULL）；旧条目 `status:"mentioned"` SHALL 迁为 status=active＋mentioned_in_chapter_id=引入章（无引入章则列空）；priority 接受 int/字符串/"high" 形混形归一；未知 type 置空。旧 KV 形状导入后 SHALL NOT 在 project_settings 残留 hooks 键。
- roundtrip 验收 SHALL 含伏笔段：计数对拍、章引用经 ref 对拍一致、status 映射逐条相等；升级演练（留档→空库→v1 包恢复）SHALL 扩伏笔种子（含短格式/垃圾文本/mentioned/priority 混形/空描述样例）并断言幂等重跑。

#### Scenario: v1 包恢复不丢伏笔

- **WHEN** 旧版书（KV 三数组，含 mentioned 与绑不上章的条目）经「留档＋空库＋v1 包恢复」升级
- **THEN** 每条有效伏笔成为一行真表数据：status 映射正确、可解析的章引用绑定到新章 id、不可解析的置 NULL、mentioned 条目转为 active＋mentioned 列；行数与有效条数一致

#### Scenario: v3 包 roundtrip 引用跟随

- **WHEN** 导出 v3 包并在另一空库导入
- **THEN** 伏笔计数一致，每条伏笔的四个章引用指向与源库「同 ref」的章（id 允许重映射，引用跟随）

### Requirement: 卷纲段的导入导出契约（v4）

- 资产包的卷纲段 SHALL 随本次换代升 `format_version: 4`：`volumes/vol-N.yaml` 的卷纲键集合改为 本卷主旨/结构模板/章数目标/核心矛盾/整体目标/预期结局/登场人物行集/关键剧情节点行集/埋下伏笔/揭露信息，行长纪律沿用四档。
- 导入端 SHALL 按新键集落库；**N-1 读窗对本版豁免**（无用户：无任何真实旧包需要承载，SHALL NOT 写旧键映射或容错分支，该豁免经本 change 登记）。
- 导出→导入→再导出的卷纲段 SHALL 等价（键集合、行序、内容不漂移）。

#### Scenario: v4 卷纲往返

- **WHEN** 导出含完整卷纲（含登场人物两行、剧情节点两行、埋下伏笔三行）的书并在新机导入
- **THEN** 卷纲全字段与行序原样恢复，再次导出与原子包卷纲段等价（八层 roundtrip 断言含卷纲层）

### Requirement: 归档段唯一性与完整性

备份包（整库资产包 `kind=backup` 与单书交付导出 `kind=single`）的归档段 SHALL 满足：zip 内 `archives/` 每条归档**恰一个条目**（多卷书不得因卷循环产生同名重复条目）；`archives/manifest.yaml` 的 `archives` 列表条数 SHALL 恰等于**归档行数**（Archive 表行数；一章至多一行），且 `filename` 字段无重复。

- 归档查询 SHALL 保持书级口径（按 `Chapter.project_id` 全量），与卷遍历解耦，并带显式排序（卷序 + 章序）保证 manifest 顺序确定。
- 本条款为既有意图的契约化，不改任何字段与布局，`format_version` 不变；多卷包内条目顺序由「逐卷交错」变为「收拢于卷循环之后」（无消费方依赖顺序）。
- `GET /novels/{id}/export`（并行旧端点）不在本条款覆盖面。

#### Scenario: 多卷书归档条目唯一

- **WHEN** 一本 2 卷、每卷各含 1 条归档（共 2 条归档行）的书执行整库备份导出
- **THEN** 包内 `projects/{slug}/archives/` 下恰有 2 个归档条目（`namelist` 计数为 2，无同名重复——断言必须用 list 计数，集合会掩盖重复），manifest 的 `archives` 列表恰 2 条且 `filename` 互不相同

#### Scenario: 单卷书行为不变

- **WHEN** 单卷书的常规导出执行
- **THEN** 归档段产物与修复前逐字段一致（条目名、条目内容字节、manifest 字段集不变；条目相对顺序仅在多卷时变化）

### Requirement: 归档条目名安全字符集

归档条目名 SHALL 为 `{chapter_ref}-{slug}.md` 形态，其中 slug SHALL NOT 含路径分隔符（`/`、`\`）、SHALL NOT 使全名出现 `..` 序列（路径段与子串两义皆禁；含截断边界——拼接 `.md` 后仍不得出现）。导出实现 SHALL 保证包内每条 `archives/*.md` 条目名通过导入端路径校验（无 `..` 路径段），且产出的 `filename` 恒可被归档文件名解析器解析（`GET /archives/{filename}` 的规范地址可寻址）。

- 归档写接口返回的 `archive_path` 的 basename SHALL 与列表接口的 `filename` 相等（命名规则单源，不得存在第二份手抄公式）。
- 恢复后归档 title SHALL 等于完整条目名 stem（既有语义），且 SHALL NOT 因路径分隔符或 `..` 被截断。
- 不含危险字符且**截断窗口（前 50 字）不以点结尾**的标题命名 SHALL 逐字节保持不变（无历史命名漂移）；截断窗口尾点者按安全规则剥除（有意漂移，防拼接 `..`）。

#### Scenario: 危险标题的书导出包可导入且不再被分隔符截断

- **WHEN** 一本含归档且标题带 `/` 与 `..` 的书执行备份导出并导入空库
- **THEN** 包内条目名无路径分隔符、无 `..` 序列（路径校验通过）；恢复后该归档 title 等于完整条目名 stem（含 ref-slug 全名——既有语义），与修复前「被分隔符截断为尾段」不同

#### Scenario: 截断边界不产生 `..`

- **WHEN** 标题为 `"a" * 49 + "."` 形（slug 截断后以点结尾）执行导出
- **THEN** 条目名中不出现 `..` 子串，`_parse_archive_filename` 可解析（修复前该形态列表有、GET 404）

#### Scenario: 写接口与列表同源

- **WHEN** 对某章执行归档写操作
- **THEN** 响应 `archive_path` 的 basename 与随后列表接口返回的该归档 `filename` 逐字节相等

#### Scenario: 普通标题命名零漂移

- **WHEN** 标题不含 `/`、`\`、连续点且不以 `.` 开头/结尾
- **THEN** 产出的条目名与既有实现逐字节相同

### Requirement: 多书包每书段落位置（prefix 纪律）

资产包内全部书级段落（`project.yaml`、`story.yaml`、`threads.yaml`、`settings/`、`chapters/`、`versions/`、`prompts/`、`archives/`、`characters/`、`hooks/`）SHALL 位于各书 `projects/{slug}/` 前缀下。**多书包导出实现 SHALL 经统一 prefix 机制写入**（不得有段落硬写包根）；prefix 为空（包根布局）SHALL 仅用于单书交付导出（`kind=single`）与 `GET /novels/{id}/export` 两个单书端点。导入端 SHALL 逐书按 `{book_dir}` 前缀读取，SHALL NOT 跨书混用或回退到包根取值。

- 本条款为既有布局契约的显式化与实现对齐（`_dump_characters` 曾漏传 prefix，整库包多书角色文件写包根互相覆盖且导入端读不到）。

#### Scenario: 两书角色段各归其位

- **WHEN** 两本各有角色的书执行整库备份导出
- **THEN** 包内 `projects/{slugA}/characters/characters.yaml` 与 `projects/{slugB}/characters/characters.yaml` 均存在且内容互异（各自书内角色），包根不出现 `characters/` 目录

#### Scenario: 整库包恢复角色逐书对拍

- **WHEN** 上述整库包导入空库
- **THEN** 每本书恢复后的角色数与关系数与源库逐书一致（非「最后一本的发给每本书」，也不是全部丢失）

#### Scenario: 单书导出布局不变

- **WHEN** 单书交付导出执行
- **THEN** 角色段仍位于包根 `characters/characters.yaml`（prefix 为空），与既有单书包逐字节同构

### Requirement: 图像资产与图像配置随包（v7）

备份格式 SHALL 从 v6 升至 v7，资产包每书 SHALL 包含 `images/manifest.yaml` 与 current 封面/头像的 full/thumb WebP；manifest SHALL 记录书级 `style_key/cover_prompt/image_model/image_config_name`、角色级 `avatar_prompt` 与资产业务元数据。配置包 SHALL 新增 `image_configs` 段（导出明文 Key，导入按目标库钥匙重加密）。旧 v6 包无图像段时导入 SHALL 正常跳过，MUST NOT 报错；v7 包多出已退役的 `cover_seed`/`seed` 键时导入 SHALL 静默忽略，MUST NOT 报错。

#### Scenario: 封面头像跨机恢复

- **WHEN** 用户导出含 current 封面和头像的 v7 资产包，并在新库导入
- **THEN** 两本书的 current 资产、full/thumb BLOB、书级画风/描述与角色头像描述 MUST 原样恢复；seed 不随包迁移（新库按书/角色 id 派生）

#### Scenario: 图像配置 Key 重加密

- **WHEN** 导入 v7 配置包里的 `image_configs`
- **THEN** 明文 Key MUST 按目标库当前 Fernet 钥匙重加密；导入后能解密回原值

#### Scenario: 旧包无图像段

- **WHEN** 导入 v6 或更早包
- **THEN** 图像段缺失 MUST 被跳过，书/角色恢复不受影响

#### Scenario: 旧版 v7 包含种子键

- **WHEN** 导入早期 v7 包（manifest 带已退役的 `cover_seed`/`seed` 键）
- **THEN** 导入 SHALL 成功且忽略这两键，MUST NOT 报错或告警

#### Scenario: 迁移图像 Key

- **WHEN** 同机升级搬库且源库有 `image_configs`
- **THEN** 目标钥匙解不开的行 MUST 用源库钥匙转接；报告 SHALL 给出 `dead_api_keys` 与 `dead_image_keys`，`dead_keys` 保留总数兼容

#### Scenario: 发布门禁

- **WHEN** 准备发布带图版本
- **THEN** v7 roundtrip（封面+头像+设置+配置 Key）MUST 通过；未通过 MUST NOT 发布

### Requirement: 角色库段随包（配置包 v8）

备份格式 SHALL 从 v7 升至 v8：配置包 `config.yaml` SHALL 新增 `character_library` 段，承载账号级角色库全部角色卡的文本字段（名字、别名、人设、基础档案八格、认知 30 格、题材/定位/小类、来源信息）以及头像描述（full/thumb 各自 sha256 与字节数）；头像字节 SHALL 照图像资产先例以独立二进制条目入 zip（`character_library/avatars/{id}-{variant}.webp`），SHALL NOT 以 base64 塞进 yaml。资产包（逐书）SHALL NOT 携带角色库内容（角色库是账号级资产，与书无关）。导入 SHALL 幂等（按库卡 id 冲突即忽略）；头像文件缺失或被篡改（sha256 不符）时卡片 SHALL 照常入库并计入 warning，MUST NOT 阻断整包恢复；导入端遇到 v7 或更早配置包（无该段）SHALL 正常跳过、MUST NOT 报错。

#### Scenario: 换机恢复角色库

- **WHEN** 用户在新机导入 v8 配置包
- **THEN** 角色库全部角色卡及头像原样恢复，页头统计与库内分类不变

#### Scenario: 旧包缺段

- **WHEN** 导入 v7 或更早配置包
- **THEN** 角色库段缺失被跳过，其余段恢复不受影响，不出现报错

### Requirement: 单书备份书级知识段

单书备份 SHALL 携带书级知识副本（条目行＋物化标签投影＋反馈权重），恢复 SHALL 重建书级副本、标签索引与有用率；兼容键不升 format_version（旧导入端忽略未知段）。

#### Scenario: 换机恢复书级知识

- **WHEN** 单书备份在换机后恢复
- **THEN** 本书副本条目、标签索引与反馈权重重建，写法块选择行为与备份前一致

### Requirement: 助手数据随完整备份

完整备份（资产包 + 配置包）SHALL 升到 `format_version: 10`，并在 manifest 中记录稳定的 `backup_origin_id` 与“是否含助手记录”标志；助手段 SHALL 携带的切面为：资产包逐书 `agent_threads`（thread_key 与当前会话来源 id）、`agent_sessions`（不含已清空墓碑）、`agent_messages`、`agent_artifacts`（含已采纳状态与 `adopted_at`）、`agent_compactions` 的摘要历史、**终态** `agent_approvals`（审批回执，含归属与 legacy 标记）、**终态** `agent_interactions`（已决确认卡/回执），以及 `book_agent_memory`、`book_decisions`；配置包含账号级作家画像内容与画像配置（含暂停/清空状态）。导出字段至少含：threads(thread_key,current_session_source_id,model_override,thinking_override)、sessions(id,thread_key,created_at,archived_at)、messages(id,session_id,seq,role,kind,content,payload_json,status,created_at)、artifacts(id,session_id,message_id,kind,payload_json,target_key,target_version,status,adopted_at,created_at)、approvals(终态：id,user_id,novel_id,thread_key,session_id,message_id,run_id,origin,legacy_status,tool_name,args_hash,args_json,preview_json,preview_hash,human_only,status,decided_at)、interactions(终态：id,kind,payload_json,status,decided_at,decided_by)、compactions 摘要历史、book_agent_memory(id,content,kind,cleared_at,created_at,updated_at)、book_decisions(id,decision,reason,created_at)、writer_profiles(sections_json,paused,cleared_at,updated_at)；各 id 以稳定来源 id 导出。每类记录 SHALL 携带原始来源 id 与可映射的引用（session/message/artifact/thread 来源 id），审批行还必须携带 user/novel/thread/session/message 来源归属，供恢复重绑。导出/恢复 SHALL 使用单一一致性读事务读取已提交数据，不改用原始 SQLite 文件复制，也不导出半事务数据。备份 SHALL NOT 导出：活动 run、`agent_runs`、队列与提交快照（含 `prose_text`）、`agent_events`/`agent_scope_events`/`agent_attempts`/`agent_requests`/`agent_context_sources`/`agent_commands`/`agent_write_effects`/维护 fence/迁移待办/`agent_migration_records` 等内部运行与工具事件日志、未决审批、pending 记忆交互。旧版本备份缺少助手段（或 v10 但助手段为空）SHALL 允许恢复且不触动本机助手数据（见旧备份条款）。

#### Scenario: 完整备份带回助手历史

- **WHEN** 用户导出 format v10 完整备份并在新安装恢复
- **THEN** 助手会话/消息/卡片（含已采纳状态与时间）、终态审批回执/确认卡、书级决策、画像与书级记忆可读回，归属到恢复后的账号/书且引用完整；活动 run、队列、未决交互、内部事件日志不恢复

#### Scenario: 完整备份导出不包含活动/瞬态数据

- **WHEN** 导出时存在活动 run、queued/held 队列（含 `prose_text`）、pending 审批或 pending 记忆交互
- **THEN** 包内没有这些记录或其快照；只有已形成历史的会话/终态回执/决策/记忆/画像；不导出任何 `prose_text`

#### Scenario: 单书交付不泄露助手私有数据

- **WHEN** 作家从书卡菜单导出单书作品包
- **THEN** 包内包含作品与书级知识副本，但不包含助手会话/消息/卡片/计划/审批回执、书级决策、书级记忆与作家画像；没有把这些助手私有数据并入单书的选项；作品内容不因来源是助手而排除或回滚

#### Scenario: 活跃库一致性

- **WHEN** 导出时有活跃写入或 run
- **THEN** 使用一致性读事务读取已提交的助手会话/决策/记忆，不导出半事务数据，也不直接复制活跃 WAL 主文件

#### Scenario: 单书包含书级知识副本与作品

- **WHEN** 单书交付包的书内有书级知识副本（含官方复制副本、来源信息与本地修改）
- **THEN** 这些副本作为作品数据随包导出，来源状态与本地内容原样保留；导出不访问实时官方层、不受档位门禁影响

### Requirement: 完整备份恢复只补充不清理

恢复带助手数据的 v10 完整备份 SHALL 只补充缺失项，SHALL NOT 清空本机现有助手数据、SHALL NOT 删除本机已有而备份中不存在的助手会话/决策/记忆/画像，SHALL NOT 以备份整体替换现有助手数据；本机已有同身份项时默认跳过并保留本机内容。同身份 SHALL 以 `backup_origin_id + 类别 + 来源行 id` 建立幂等映射并保存于 `agent_backup_bindings`：同一目标书范围内的重复恢复、失败重试复用已绑定目标并跳过已完成项，不重复新增助手记录；不同备份产生的记录各自独立。恢复的归属 SHALL 重绑：`user_id` 取当前恢复账号，`novel_id` 取恢复后目标书的 id（若因同名新建《书名（备份）》则助手数据跟新书，不得挂到本机旧书），thread_key 保留；session/message/artifact/approval/interaction id 重映射，跨表引用随之重绑；被恢复记录引用的 run 不恢复（历史回执的 run 引用标记为历史不可执行）。审批行（含 `origin='legacy_import'` 的旧 gate 历史）SHALL 按上述规则重绑 `user_id`/`novel_id`，并按 session/message id 映射重绑 `session_id`/`message_id`；`origin`/`legacy_status` 保留，旧 gate 行 SHALL NOT 恢复为 pending 或可批准/执行，`run_id` SHALL NOT 恢复为可执行 run 引用（置空或仅作历史不可执行引用）；归属无法映射的审批项 SHALL 计入未完成/失败计数而不写孤儿，重试幂等。

线程指针映射 SHALL 为：目标 `(user_id, novel_id, thread_key)` 已存在时 SHALL NOT 覆盖其 `current_session_id`、`queue_state` 或队列，恢复的会话作为归档会话（不改变本机当前会话）；线程不存在时创建之，`current_session_id` 映射到备份中当前会话（该会话未恢复/被跳过时取最近恢复会话，否则空），`queue_state=queued`、不恢复任何队列。已清空墓碑不导出。终态审批回执/确认卡按原终态恢复为只读历史（不得恢复为 pending/可操作），未决审批与 pending 交互不导出、不恢复；恢复不得产生运行、排队、自动继续或旧计划续跑。

作家画像是唯一可显式覆盖的助手数据：本机已有画像时默认“保留本机画像，不覆盖”；只有作者在恢复预览中显式选择“用备份画像覆盖本机画像”并再次确认后，才替换当前作家画像（写回备份内容与其暂停/清空配置），覆盖确认只在预览发生、不在成功摘要补问；备份没有画像时本机画像不改动。恢复结果 SHALL 返回成功/跳过/失败的真实计数（按会话/消息/卡片/交互/决策/记忆/画像等）与 `assistant_present`、`local_assistant_present`、画像处理结果字段，支持“本机原本没有助手记录/本机已有助手记录”两种文案与“已跳过 N 条本机已有记录”等摘要；部分失败按项计数、保留已成功项、可重试且不重复。恢复是维护操作：遵循维护 fence 规则（必要时收口目标范围活动 run、暂挂相关队列），但不得因此改写/删除现有助手历史/决策/记忆/画像内容。

#### Scenario: 恢复到已有助手数据的设备只补充

- **WHEN** 本机已有会话、记忆、决策与画像，再恢复另一份 v10 完整备份
- **THEN** 备份中有而本机没有的助手项补充进来；本机已有同身份项被跳过、本机内容不被覆盖；本机已有而备份没有的助手数据仍保留；摘要计数准确，不出现“已清空/替换”

#### Scenario: 同名书新建时助手数据跟随恢复书

- **WHEN** 恢复一份书名与本机现有书同名的备份而新建《书名（备份）》书
- **THEN** 恢复的助手线程/会话/决策/记忆挂在恢复后新书 id 上，不挂到本机旧书；user_id 为当前恢复账号，跨表 id/引用重映射正确

#### Scenario: 重复恢复与失败重试幂等

- **WHEN** 同一备份对同一目标书重复恢复，或部分失败后重试
- **THEN** 已绑定完成的会话/消息/卡片/交互/决策/记忆不再新增或覆盖；仅补齐其余缺失项；重复恢复总计计数不增长

#### Scenario: thread 指针与活动 run 不恢复

- **WHEN** 恢复到已存在相同 thread_key 的书，且备份中含有当前会话指针与历史 run
- **THEN** 本机线程的 current_session_id/queue_state 不被覆盖；恢复的会话进入归档；活动 run、队列、pending 交互与待尝试授权不恢复、不自动执行

#### Scenario: 旧备份缺助手画像不改动现有画像

- **WHEN** 恢复 v10 备份但备份中没有作家画像，而本机已有画像
- **THEN** 本机画像原样保留，摘要说明此备份不含作家画像、本机画像未改动

#### Scenario: 画像默认跳过与显式覆盖

- **WHEN** 本机已有画像而备份也有画像
- **THEN** 默认保留本机画像、不覆盖；仅当作者在恢复预览显式选择“用备份画像覆盖本机画像”并二次确认后，才用备份画像替换本机画像；不删除其它助手数据，不在成功摘要里补问

#### Scenario: 恢复终态交互为只读历史

- **WHEN** 恢复 v10 中已 approved/denied/withdrawn 的记忆确认卡与终态审批回执
- **THEN** 历史回放显示原终态与内容，按钮不可操作；不会恢复为 pending 或可确认卡；pending 交互本来就不在包内

#### Scenario: v10 重绑旧 gate 历史审批归属

- **WHEN** 导出含 `origin='legacy_import'` 且 `run_id` 为空的旧 gate 终态审批的 v10 备份，并在另一账号/同名新建《书名（备份）》的书恢复
- **THEN** 恢复行的 `user_id` 为当前恢复账号、`novel_id` 为恢复后的目标书、`session_id`/`message_id` 按 id 映射重绑；`origin='legacy_import'` 与 `legacy_status` 保留，`run_id` 不恢复为可执行引用；该审批仍只读不可批准、可回放；无法映射归属的项计入未完成且不写孤儿，重复恢复不重复

### Requirement: 旧备份缺助手记录时不触碰本机助手数据

恢复不含助手记录（旧格式包或 v10 但助手段为空）的备份 SHALL 不写入、不覆盖、不清空、不置空、不把本机当前账号已有的助手历史、决策、记忆、画像与待确认内容改为空；SHALL NOT 将“按空恢复”实现为清空已有助手数据；SHALL NOT 在摘要宣称“助手记录已恢复”。恢复预览与摘要 SHALL 能区分本机原本无助手记录与本机已有助手记录两种结果，分别说明“此备份不含助手记录，本机助手数据仍为空”/“此备份不含助手记录；本机现有助手对话、决策、记忆与画像未改动”，且不得出现“已清空助手数据”。旧备份缺助手数据 SHALL NOT 阻塞书籍/模型配置恢复。备份恢复仍是维护操作，可按维护规则收口恢复目标范围的活动 run、暂挂相关队列，但这不是删除或改写现有助手历史/决策/记忆/画像内容。

#### Scenario: 已有助手数据设备恢复旧备份

- **WHEN** 本机已有助手会话/决策/记忆/画像，恢复一份不含助手段的旧备份（或 v10 空助手段）
- **THEN** 书籍/模型配置按旧格式恢复成功；恢复前后所有助手表内容与归属逐行不变，摘要明确说明本机现有助手数据未改动；不出现“按空恢复”“已清空助手数据”

#### Scenario: 全新设备恢复旧备份

- **WHEN** 全新设备恢复不含助手段的备份
- **THEN** 书籍/配置恢复成功；助手区自然为空；摘要说明此备份不含助手记录，不宣称恢复了助手对话

#### Scenario: 旧备份预览提示

- **WHEN** 恢复前预览一份不含助手记录的备份
- **THEN** 预览显示该备份不含助手记录（不会清空本机助手数据），无论本机当前是否已有助手数据

### Requirement: 单书交付助手私有数据边界

单书交付包 SHALL 排除全部助手私有数据：助手会话与消息、卡片/计划/审批回执、书级决策（含 `book_decisions`）、书级记忆（writing_rule/note/项目决策类记忆）与作家画像；单书交付包 SHALL 包含作品数据本身以及书级知识副本。助手已经写入书稿/设定/知识/角色/大纲的内容属于作品数据，随单书交付走，不因来源是助手而排除，也不回滚。单书交付不提供把助手私有数据并入的选项；完整备份 v10 是唯一携带助手私有数据的备份。书级知识副本（含官方复制副本、来源信息与本地修改）作为作品数据随包；导出不访问实时官方层、不受档位门禁影响。

#### Scenario: 单书包断言

- **WHEN** 导出并解包单书交付包
- **THEN** 包内无助手会话/消息/卡片/计划/审批回执、书级决策、书级记忆与作家画像；有书稿/设定/角色/大纲/知识库副本与作品；没有包含助手私有数据的选项

#### Scenario: 完整备份与单书边界对照

- **WHEN** 同一本书分别导出完整备份 v10 与单书交付包
- **THEN** 完整备份含助手会话/终态回执/决策/书级记忆/画像，不含队列/活动 run/内部事件；单书包不含任何助手私有数据；书级知识副本两边都随书
