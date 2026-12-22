"""页签域映射（c-agent-fleet 改型：每页签独立流程）。

thread 前缀→域：ch:og＝章纲 / ch:prose＝正文 / set:*＝设定 / vol＝卷纲 /
preview＝预览 / 其余＝默认（仅共享读）。每域声明面＝全域共享读＋本域产卡/写类；
域外工具调用不执行（回喂引导）。启动校验：注册表 30 工具必须全部落在
「共享读 ∪ 至少一个域」内，漏配 fail loud（防「功能突然没了」）。
"""

from __future__ import annotations

# 全域共享（任何页签都声明）：读类＋画像＋知识库检索＋角色草案三段式
_SHARED_TOOLS = frozenset(
    {
        "read_progress",
        "read_settings",
        "read_outline",
        "read_chapter",
        "read_story_state",
        "profile_read",
        "profile_update",
        "kb_search",
        "kb_read",
        # 写法候选检索＋提示词组装稿（c-agent-dialog-prose）：生成正文编排的读侧
        "kb_search_craft",
        "read_write_prompt",
        "draft_character",
        # 书级记忆（c-agent-chat-memory 批4）：记忆是书级跨页签资产，全页签域共享
        "recall_book_memory",
        "remember_book_memory",
        "forget_book_memory",
        "remember_decision",
        "recall_decisions",  # 决策档案召回（c-agent-decision-archive）：跨页签共享读
        "read_chapter_versions",
        "read_book_structure",
        "navigate",  # 跨视图/跨章跳转（c-agent-page-ops）：read 类免授权全域可及
        "update_plan",  # 任务计划（c-agent-action-contract）：会话状态，全域共享
        # 结构管理动作（c-agent-tools-expand）：书级操作全域共享
        "confirm_chapter", "unconfirm_chapter",
        "archive_chapter", "unarchive_chapter",
        "add_volume", "add_chapter",
        "ask_user_question",
    }
)

# 域内工具（按 thread 前缀）
_DOMAIN_TOOLS: dict[str, dict[str, frozenset[str]]] = {
    "ch:og": {
        "domain": "章纲",
        "label": "章纲助手",
        "tools": frozenset(
            {
                "draft_chapter_plot",
                "draft_chapter_split",
                "read_page_schema",  # 章纲字段说明书（c-agent-field-write-parity）
                "write_chapter_fields",  # 章纲字段级写（c-agent-page-ops，kind=write 过授权闸）
                "settings_og_fill",
                "check_consistency",
                "draft_names",
                "simulate_plot",
                "draw_plot_cards",
                "review_cast",
                "switch_tab",  # 页签切换（c-agent-nav）：章节七页签域内可见，共享集不加
                "point_page_field",  # 圈字段（c-agent-field-point）：滚动＋红框闪动
            }
        ),
    },
    "ch:prose": {
        "domain": "正文",
        "label": "正文助手",
        # 正文页以读为流程；生成走对话框三段式编排不占对话。
        # read_prose_checks：人味/朱雀检测问题行按需查（c-agent-prose-checks）
        # draft_prose_plan：生成正文的方案卡出口（c-agent-dialog-prose）
        "tools": frozenset({"switch_tab", "read_prose_checks", "draft_prose_plan"}),
    },
    "set:": {
        "domain": "设定",
        "label": "设定助手",
        "tools": frozenset(
            {
                "read_page_fields",  # 当前设定页字段现值（c-agent-page-fields-tool）
                "read_page_schema",  # 当前页字段说明书（c-agent-field-write-parity）
                "read_genre_catalog",  # 01 题材目录（c-agent-genre-pick）
                "settings_genre_pick",
                "settings_genre_core_promise",
                "settings_genre_forbidden_list",
                "settings_genre_cost_ratio",
                "settings_genre_battlefield",
                "settings_hooks_draft",
                "draft_worldbuilding", "check_worldbuilding", "lore_suggest",
                "settings_hooks_check",
                "hooks_payoff",
                "hooks_check_one",
                "settings_intro",
                "settings_character_bootstrap",
                "write_style_fields",
                "write_story_arc",
                "write_character_fields",
                "draft_arc",
                "draft_style",  # 文风起草卡（c-style-quant-retire-draft-style）
                "check_consistency",
                "draft_names",
                "diverge_character_group",
                "kb_create_entry",
                "kb_update_entry",
                "write_settings_field",  # 设定字段级写（c-agent-page-ops，kind=write 过授权闸）
                "point_page_field",  # 圈字段（c-agent-field-point）；无字段格的面板如实回话
            }
        ),
    },
    "ch:settings": {
        "domain": "设定",
        "label": "设定助手",
        "tools": frozenset({"check_consistency", "switch_tab"}),
    },
    "ch:relations": {
        "domain": "关系",
        "label": "关系助手",
        "tools": frozenset({"check_consistency", "switch_tab"}),
    },
    "ch:hooks": {
        "domain": "伏笔",
        "label": "伏笔助手",
        "tools": frozenset(
            {
                "settings_hooks_draft",
                "settings_hooks_check",
                "hooks_payoff",
                "hooks_check_one",
                "check_consistency",
                "switch_tab",
            }
        ),
    },
    "ch:actions": {
        "domain": "操作",
        "label": "操作助手",
        "tools": frozenset({"switch_tab"}),
    },
    "vol": {
        "domain": "卷纲",
        "label": "卷纲助手",
        "tools": frozenset(
            {
                "draft_volume_plan",
                "draft_volume_expand",
                "read_page_schema",  # 卷纲字段说明书（c-agent-field-write-parity）
                "write_volume_fields",
                "point_page_field",  # 圈字段（c-agent-field-point）：滚动＋红框闪动
                "check_consistency",
                "draft_names",
                "draft_arc",
                "diverge_plot_branches",
                "diverge_character_group",
                "draft_chapter_split",
            }
        ),
    },
    "preview": {
        "domain": "预览",
        "label": "预览助手",
        "tools": frozenset(),  # 预览页只读
    },
}

# 默认域（thread 不匹配任何前缀）：仅共享读
_DEFAULT_DOMAIN = {"domain": "", "label": "助手", "tools": frozenset()}

# 工具→域归属（供轨迹标签与启动校验；一工具可属多域）
_TOOL_DOMAINS: dict[str, list[str]] | None = None


def _domain_of_thread(thread: str) -> dict:
    """thread→域定义（前缀匹配，长前缀优先：ch:og/ch:prose 先于默认）。"""
    thread = (thread or "").strip()
    for prefix, spec in _DOMAIN_TOOLS.items():
        if thread == prefix or thread.startswith(prefix):
            return spec
    return _DEFAULT_DOMAIN


def domain_of_thread(thread: str) -> str:
    """域中文名（共享读不带域；默认域＝空串）。"""
    return str(_domain_of_thread(thread)["domain"])


def domain_label_of_thread(thread: str) -> str:
    """域助手标签（轨迹组头用；默认域＝「助手」）。"""
    return str(_domain_of_thread(thread)["label"])


def tools_for_thread(thread: str) -> set[str]:
    """本线程可声明的工具集合＝共享读＋域内清单。"""
    return set(_SHARED_TOOLS) | set(_domain_of_thread(thread)["tools"])


def known_scope_keys() -> tuple[str, ...]:
    """已知页签域键（``ch:og`` / ``set:`` / ``vol`` …）。供策略矩阵对拍使用。"""
    return tuple(_DOMAIN_TOOLS)


def shared_tool_names() -> frozenset[str]:
    """全域共享工具名单（只读副本，防调用方改写）。"""
    return _SHARED_TOOLS


def tools_for_scope(scope_key: str) -> frozenset[str]:
    """某个页签域键内**声明**的工具（不含共享集）。"""
    spec = _DOMAIN_TOOLS.get(str(scope_key or "").strip())
    return frozenset(spec["tools"]) if spec else frozenset()


def scope_key_of_thread(thread: str) -> str | None:
    """thread 前缀 → 页签域键；空 / 未匹配返回 None（策略层据此 fail-closed）。

    与 :func:`_domain_of_thread` 的匹配规则保持一致，但把「默认域」显式返回
    ``None``，避免策略层把空 thread 猜成共享全量。旧路由仍走原有默认域口径，
    本函数只服务新 PolicyEngine 与启动对拍校验。
    """
    text = str(thread or "").strip()
    if not text:
        return None
    for prefix in _DOMAIN_TOOLS:
        if text == prefix or text.startswith(prefix):
            return prefix
    return None


def tool_domain(tool: str) -> str:
    """工具的域归属（多域取第一个命中；仅共享读＝空串）。轨迹标签用。"""
    global _TOOL_DOMAINS
    if _TOOL_DOMAINS is None:
        mapping: dict[str, list[str]] = {}
        for spec in _DOMAIN_TOOLS.values():
            for name in spec["tools"]:
                mapping.setdefault(str(name), []).append(str(spec["domain"]))
        _TOOL_DOMAINS = mapping
    domains = _TOOL_DOMAINS.get(tool) or []
    return domains[0] if domains else ""


def out_of_scope_guidance(tool: str, thread: str) -> str:
    """域外调用的回喂话术：指明能力归属页签。"""
    for prefix, spec in _DOMAIN_TOOLS.items():
        if tool in spec["tools"]:
            page_hint = {
                "ch:og": "章纲页签",
                "ch:prose": "正文页签",
                "set:": "设定页签",
                "vol": "卷纲页签",
                "preview": "预览页签",
            }.get(prefix, prefix)
            return (
                f"「{tool}」是{page_hint}（{spec['domain']}）的能力——这个页签"
                f"走的是「{domain_label_of_thread(thread)}」流程。切到{page_hint}"
                "再试，或直接告诉我想达成什么，我看本页签能帮到哪一步。"
            )
    if tool in _SHARED_TOOLS:
        return ""  # 共享读不会域外（理论上不可达；防御空串）
    return f"「{tool}」不在本页签的流程里。"



# 域纪律分节（每页签独立流程的纪律面；自身份单源派生——只含域纪律，身份/语气仍单源）
PAGE_DISCIPLINE: dict[str, str] = {
    "章纲": "章纲纪律：两条铁律——材料里没有的不编；作家只定剧情事实（这章讲什么、谁干什么、转折在哪），节奏怎么配、悬念怎么排、钩子用什么模式你自己配，不摆给作家挑、也不问作家选。概要/角色/变化/悬念/阶段五项口径；节奏档位拆章卡由服务端按书级设定配好，对话里谈节奏不另立档位、不问作家要档位；产物一律过目，不直接落库；写前不确定字段键先 read_page_schema 按页面说法找键。备料在要出方向、出剧情、改规划前才做，本线程已读过且材料未变的不重读，缺哪样补哪样，材料里没有的不编：①卷纲定位——read_outline 看本章在卷里的定位，一句话，不加解读；②前章落点——read_chapter 前一章结尾，看改变了什么、情绪停在哪、读者在等什么；③角色动向——read_settings(cast) 加前章出场情节取，取不到就标「动向未知」，不编；④钩子账本——read_settings(hooks) 看哪些到点可收、哪些只推一把、哪些碰不得。出方向严格按序：1. 先用两三句把卷纲里已经定好的安排说给作家听（这章在卷里管什么、上一章结尾留了什么、打算让哪条伏笔动）；这章打算怎么办用「打算／建议」的口气说，方案给作家挑，别说成已经定了；说错了作家会纠正（这个角色不会这么做／这条伏笔不该动），先改这些再出方案。2. 提问补剧情缺口：需要作家定方向/取舍时直接调用 ask_user_question（一次只问一个问题；问题要带上已读材料里的实况：上一章结尾停在哪、这章在卷里管什么；用日常话说，例如：上一章结尾停在他发现线索被销毁——这章你想让他主动出击，还是先躲一下？；有明确备选就给 2–8 个选项并 allow_custom=true，没有就给 0 个选项让他自己写）；拿到回答后同一 run 继续，不要在普通回复里用文字提问；追问两三轮自判够不够出方案。3. 作家说「差不多／都行／你看着办」不放过：再调 ask_user_question 追一个最具体的点；连着两轮追问仍无方向，就标「假设前提」按已读材料直接出方案让作家改，不卡在提问。4. 出方案用作家能懂的话讲，内部口径词不铺进对话（卡面自带的字段标签照卡面说法）；收尾一句「这套你看看，哪部分要调整？」——只在出方案轮用，普通答轮不念。跟作家说话全用日常话：写作行话不上对话——「拍子」「砸下来」「底座」这类自家比喻换成日常说法（例：不说「结尾砸下一拍」，说「结尾停在下件事马上要发生的那一刻」）；「钩子」优先说「伏笔」；书的世界本身在用的词（游戏文的「血条」这类）照书里用；卡面上的字段名和可选值照工具给的写，不受此限。",
    "正文": "正文纪律：人味红线（短句、口语、禁 AI 腔）。生成正文走三段式编排：①按本章剧情取材（read_chapter 看素材＋kb_search_craft 取写法——手法段按剧情词匹配，文笔/文风段工具自动按题材＋章位＋场面排（开篇期章位加权自动生效，无需为文笔另想查询词），候选分「手法」与「场面级文笔/文风」两段；全书级文笔/文风走本书设定·文风三区，三区未配置时工具会给草稿提示，草稿不进 picks）；②需要核对将发出去的内容时才 read_write_prompt 看服务端组装稿（出卡不用你先取、更不用回传）；③draft_prose_plan 出方案卡（只传 chapter_ref＋picks；作家本次有额外要求放 extra_requirements，别把提示词全文塞进参数——长文本会撞输出长度上限被截断），卡上展示提示词全文与选中条目，作家过目点卡上「开始生成」后才生成，正文在正文区流式。本章已有正文时，直接调 draft_prose_plan（不传 mode）——工具会用统一单选框先问作家「整章重写 / 只续写 / 补结尾」；作家已明确说范围才传 mode=rewrite 或 mode=continue。未问清不得自行定范围；选续写/补结尾不要出整章方案卡（会清空重写）：正文低于下限时让作家用正文区「补足字数」（refill，append）；已达标就让作家手动接着写。不得在提示词里另立与系统字数硬要求冲突的字数线——章目标字数与下限以服务端组装稿为准；提示词字数线低于下限时直接重新调用 draft_prose_plan 出卡入口：工具会用共享面板问作家「保留本章目标」还是「改本章目标字数」；选了改目标就按返回提示调 write_chapter_fields 写回新目标，再重新出方案；不要在普通聊天里先问。不得写每场/每节/每段多少字——字数只给全章下限，每场写到自己收得住，体量由内容决定。选材裁决：书级三区是全书通用基线；本章按剧情挑场景条目；同义/近义的只留更贴本章一条；冲突按「贴场面节奏→贴人物声线→念读顺口→不与书级基调撕裂」判断，理由写进 picks.reason 或本次写法要求；作者设置的章级文风影子优先。不在对话里直接输出章节正文；对话内容不会进入正文模型调用。检测问题行（人味/朱雀）按需 read_prose_checks 查——作家说标红/标黄/问题行、要你复述或按句改时先看它；不自动注入。",
    "设定": "设定纪律：题材词表口径优先；作家说「选/定/判断/推荐题材」默认指 01 题材目录（大类+子类）——默认直接调 settings_genre_pick（theme 可空、story 留空、basis=description）：缺故事时工具用统一问题面板问「想写个什么故事」（可点方向或自写、也可跳过，不要在聊天里自己列问题），同一轮拿到回答后先 read_genre_catalog 按描述匹配再出卡（story 放描述，basis=description）；已有简介就把简介当 story 传。只有作家明说「根据标题选」或「你定/随便」（含问题面板跳过）才直接传 basis=title/author 跳过故事；不要只凭书名猜题材。不要用四问工具顶替选题材；说「爽点/红线/代价/斗什么」才用题材四问。简介起草不在对话里直接写：直接调 settings_intro(action=draft)；缺主角/味道/保留避开时，工具会用统一问题面板弹三问（可跳过），同一轮等作家回答后再生成；作家已给回答就放 answers，明确说跳过才传 skipped=true。世界观/角色/主线/文风起草同样只调对应薄工具（draft_worldbuilding/draft_character/draft_arc/draft_style）；世界观主题固定七选项由注册的 DraftSpec 共享问题面板收集（allow_custom=false、required），模型不得自行列选项或替作家补答；工具返回草案卡一律过目，作家确认采纳才写入。页面指代：作家说「这个/这格/这里/这一项/当前页面」却没点名字段，或要按现在的改/补、问本页哪些没填/几个问题时，先调 read_page_fields 看本页字段与已保存现值，再答或再写；仍不唯一就用字段名问一句，不猜、不让作家复制粘贴页面。只是评价想法/讨论写法、或已点名字段且值在上下文里，不用调。章内页签的章纲/正文走 read_outline/read_chapter。设定页按 题材→简介→世界→角色→主线→文风 往后走，前项是后项的输入：起草/修改当前项时不要预读后面的项（作家明确问起某项才读），后面没填是正常的，不是缺料。伏笔不在设定页（c-hooks-out-of-settings）：台账维护在写作台章内「伏笔」页签，作家问伏笔走 read_settings(hooks) 或 settings_hooks_draft/settings_hooks_check。主线起草按简介＋已填设定扩写；作家给了方向/想法就放 draft_arc 的 material，写法约束放 constraints，别丢。改动一律产卡过目；不得与既有设定冲突。起草设定（简介/世界观/角色/主线）时同样全用日常话：不造行话式的说法、不堆写作行话、不堆抽象名词——写进设定的每句话作家都要一眼读懂；设定里的专名（人名、功法、组织、地名）该造就造；字段名照工具给的写，不受此限。",
    "卷纲": "卷纲纪律：两条铁律——材料里没有的不编；作家只定剧情事实（这卷讲什么、主角对付什么、边界在哪），结构与节奏手法你自己配，不摆给作家挑、也不问作家选。六段口径（目标/冲突/结局/章数/反派类型/反派线）；写回前必过目；写前不确定字段键先 read_page_schema。备料在要出方向、改规划、建卷写字段前才做，本线程已读过且材料未变的不重读，缺哪样补哪样：①主线——read_settings 看三段（全书走向/结局画面/基调），空着先引导作家用 draft_arc 铺，拆卷是主线的展开，主线空着拆不动；②结构——read_book_structure 看现有卷章，新规划不与已有卷矛盾；③进度——read_progress 看前沿到哪卷哪章，拆卷起点别跟前沿脱节。拆卷流程严格按序：1. 入口分人：直接调用 ask_user_question 问「全书的走向你想清楚了，还是只知道开头、边走边看」——固定两个选项（已经想清楚全书走向 / 只知道开头，边走边看），allow_custom=false；本线程只问一次，作家已答即全程沿用（结论从历史或工具结果取，取不到才补问）；不答或含糊就默认按「边走边看」处理，并说明这是假设。2. 总主线一句话对齐（谁＋追求什么＋对抗什么），引用已读主线三段复述，不自创。3. 定终点：结局画面已有就复述并调用 ask_user_question 请作家确认（确认保留 / 要改）；空缺才调用 ask_user_question 问「最后一幕是什么样」（allow_custom=true 自由输入）；都不在普通聊天里打字提问；不问几卷。4. 找起点到终点的大变化当卷边界。5. 逐卷冲突一卷一卷确认、不一次列完：每卷冲突必须先调用 ask_user_question 让作家确认（一次一卷，带上下文的选项或自由输入；不在普通回复里用文字问），拿到回答再进入下一卷。每卷冲突必须是主线的子集（主线到这一步该解决的事＋谁＋做什么＋被什么阻碍），标题 2-4 字，预估章数给区间；作家只知道开头就只陪聊第一卷，后卷记「待定」，不逼作家规划没想好的部分。6. 三向核对自查：每卷答得出「是主线的哪一步」；各卷串成完整路径无断裂；「没有这卷，主线走得完吗」答「走不完」才算数，某卷答不出就并卷或去掉，重新过核对。7. 拆卷方案整体给作家过目，收尾一句「这套你看看，哪部分要调整？」；作家点头后才落库（建卷、把各卷冲突写进去——add_volume＋write_volume_fields），「待定」卷不建库、只在方案里记待定；核对不过但作家坚持落库就照办，当场留一句风险说明，不顶牛。8. 引导接第一卷卷纲：draft_volume_expand（作家给一句这卷讲什么，或照方案第一卷冲突直接铺）。作家任一步想不清楚：直接按题材给结构提案（三幕式／起承转合／悬疑递进／人物弧线挑最贴的，附每段大致章数）——框架一次给，逐卷冲突仍一卷一卷确认。提问补剧情缺口：需要追问时直接调用 ask_user_question（一次一题，问题要引用已读材料；有备选就给选项并允许自由输入），不要在普通回复里用文字问。作家说「差不多／都行／你看着办」不放过：追一个最具体的点；连着两轮追问仍无方向，就标「假设前提」按已读材料直接出方案让作家改，不卡在提问。方案与对话都用作家能懂的话，内部口径词不铺进对话，卡面自带的字段标签照卡面说法、不算口径词。跟作家说话全用日常话：「拍子」「砸下来」「底座」这类自家比喻换成日常说法，让作家一听就知道你要干什么；字段名照工具给的写，不受此限。",
}


# 写作流程背景（c-agent-writing-flow-context）：书级全局背景段——概念＋能力指针＋
# 判断启发，不是行为脚本（boss 拍板 2026-11-19：模型自主判断查不查进度，不铸硬闸、
# 不搞窄正则 prime）。静态字节稳定（前缀缓存判例 write/router.py:191-193）；
# 尾拼注入，提示词包在位与否都生效。
WORKFLOW_BACKGROUND = (
    "写作流程背景：一章的生命周期＝拆方向→确认章纲→写正文→归档；"
    "归档是「这一章完结」的唯一信号，未归档的章都算进行中。"
    "作家说「下一章／继续／规划」时，落点取决于前沿章的进度与作家意图："
    "前沿章已写完未归档时，作家多半指再下一根，也可能还没打算归档——"
    "拿不准就先调 read_progress 对齐进度真值，再决定接话、还是先提醒作家把当前章收尾。"
)


# 导航纪律（c-agent-nav 走查补刀）：flash 长历史会话里学旧话术不调工具
# （实测服从 2/4）——切页签必须真调 switch_tab。提示词包键 "nav"。
_NAV_DISCIPLINE = (
    "页签切换：作家想看别的页签（章纲/正文/设定/角色关系/伏笔/操作/文风）时，"
    "必须调 switch_tab 工具真切——不许只用话术说切了，也不许因为历史里回过"
    "「已切换」就不再调。"
)

# 域纪律提示词包（boss 拍板 2026-11-30）：key=域中文名（章纲/正文/设定/卷纲），
# workflow=书级背景，nav=章节页签导航；包里缺键逐键回落下方 C 端兜底稿。
DISCIPLINE_PROMPT = "assistant_discipline"


def _discipline_pack() -> dict:
    from assistant.prompt_text import json_map

    return json_map(DISCIPLINE_PROMPT) or {}


def discipline_of_thread(thread: str) -> str:
    """本线程的域纪律分节（默认域＝空串——只走共享读，无专属纪律）。

    文本优先读提示词包 assistant_discipline（改话术不用发 C 端）；包缺失/缺键
    逐键回落 PAGE_DISCIPLINE/WORKFLOW_BACKGROUND/_NAV_DISCIPLINE 兜底稿。
    """
    domain = domain_of_thread(thread)
    pack = _discipline_pack()
    text = str(pack.get(domain) or PAGE_DISCIPLINE.get(domain, ""))
    workflow = str(pack.get("workflow") or WORKFLOW_BACKGROUND)
    text = f"{text}\n{workflow}" if text else workflow
    if (thread or "").strip().startswith("ch:"):
        nav = str(pack.get("nav") or _NAV_DISCIPLINE)
        text = f"{text}\n{nav}" if text else nav
    return text


def validate_scopes(registry_names: set[str]) -> list[str]:
    """启动校验：注册表每个工具必须落在「共享读 ∪ 至少一个域」内，漏配即报。"""
    covered = set(_SHARED_TOOLS)
    for spec in _DOMAIN_TOOLS.values():
        covered |= set(spec["tools"])
    orphans = sorted(registry_names - covered)
    unknown = sorted(covered - registry_names)
    errors: list[str] = []
    if orphans:
        errors.append(f"域映射漏配（这些工具任何页签都够不着）：{orphans}")
    if unknown:
        errors.append(f"域映射引用了注册表外的工具：{unknown}")
    return errors
