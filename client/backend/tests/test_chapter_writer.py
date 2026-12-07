"""Tests for ChapterContext builder（c-write-prompt-layering 分层口径）.

system 恒定层（build_system_prompt）＝本书设定：角色/契约/题材/文风/世界观/铁律/卷纲/档案锚，
逐章字节一致；user 章级素材（to_user_material）＝章纲/条目/落点/状态/影子覆盖/伏笔/章级红线/字数。
"""

from settings.style_model import normalize_style
from write.chapter_writer import (
    WRITE_CLOSING_LINE,
    ChapterContext,
    is_legacy_write_prompt,
    legacy_prompt_kind,
    lint_assembled_prompt,
    resolve_persona,
)


def _longest_common_run(a: str, b: str) -> str:
    """两段文本的最长逐字公共子串（防回声钉用：同义不同句的量化判据）。"""
    best = ""
    for i in range(len(a)):
        for j in range(len(b)):
            k = 0
            while i + k < len(a) and j + k < len(b) and a[i + k] == b[j + k]:
                k += 1
            if k > len(best):
                best = a[i : i + k]
    return best


class TestUserMaterial:
    """to_user_material：章级动态素材（原 to_prompt 整包退役）。"""

    def test_empty_context_returns_valid_material(self):
        ctx = ChapterContext()
        prompt = ctx.to_user_material()
        assert isinstance(prompt, str)
        assert len(prompt) > 50
        assert "## 当前章节" in prompt
        # 恒定块 SHALL NOT 回到 user 层
        assert "## 角色定位" not in prompt
        assert "## 故事背景" not in prompt
        assert "## 题材设定" not in prompt
        assert "## 文风" not in prompt
        assert "## 原则与禁忌" not in prompt

    def test_with_ladder_exit(self):
        ctx = ChapterContext()
        ctx.ladder_exit = "枪口对着林野，同僚等他放下刀"
        prompt = ctx.to_user_material()
        assert "章末落点：枪口对着林野" in prompt

    def test_with_hooks_carry_code_and_priority(self):
        """伏笔行带 [编号]＋优先级前缀，与素材包渲染器同口径（设计决策 3）。"""
        ctx = ChapterContext()
        ctx.hooks = [
            {"description": "刀身异样", "code": "H-0002", "priority_label": "高"},
            {"description": "神秘信件"},
        ]
        prompt = ctx.to_user_material()
        assert "[H-0002] 刀身异样（优先级：高）" in prompt
        assert "- 神秘信件" in prompt

    def test_with_characters(self):
        ctx = ChapterContext()
        ctx.characters = [
            {"name": "张三", "state": "正在调查", "speech": "话短句沉"},
            {"name": "李四", "state": "隐藏身份"},
        ]
        prompt = ctx.to_user_material()
        assert "- 张三：正在调查（语言特征：话短句沉）" in prompt
        assert "- 李四：隐藏身份" in prompt

    def test_character_state_cell_passes_through_complete(self):
        """c-field-truncation-alignment 终版：角色状态逐格完整直通（旧 40 字封顶退役）——
        超长格逐字进素材，不被切。"""
        ctx = ChapterContext()
        long_cell = "他" + "想" * 60 + "。"
        ctx.characters = [{"name": "张三", "state": long_cell}]
        prompt = ctx.to_user_material()
        assert long_cell in prompt

    def test_with_previous_chapter_recap(self):
        ctx = ChapterContext()
        ctx.previous_chapter_recap = "上一章结尾，张三推开了那扇门。"
        prompt = ctx.to_user_material()
        assert "上一章结尾" in prompt

    def test_word_target_floor_and_expansion(self):
        """字数要求＝只设下限（目标-10%），可多不可少；不足走扩写既有场景。"""
        ctx = ChapterContext()
        ctx.word_target = 4000
        prompt = ctx.to_user_material()
        assert "写故事至少 4000 字，可以多，不可以少" in prompt
        assert "低于 3600 字不合格" in prompt
        assert "扩写既有场景" in prompt

    def test_chapter_red_lines_exclude_world_iron_rules(self):
        """世界铁律上收 system 恒定层；user 章级红线只留随章变化的承诺。"""
        ctx = ChapterContext()
        ctx.world_setting = {
            "constraints": [{"name": "血族畏光", "note": "正午直射阳光三秒焚毁"}],
        }
        ctx.required_changes = ["林野从巡护员变成被围住的疑似半血"]
        ctx.prohibitions = ["不写林野主动暴露血脉"]
        prompt = ctx.to_user_material()
        assert "本章必须完成：林野从巡护员" in prompt
        assert "禁止：不写林野主动暴露血脉" in prompt
        assert "血族畏光" not in prompt
        assert "世界铁律见指令恒定层" in prompt

    def test_shadow_override_block_in_user_not_system(self):
        """章级文风影子随蒸馏退役（c-style-quant-retire-draft-style）：存量
        style_quant/style_shadow 数据留存不读——user 层无覆盖块、system 层无基线。"""
        ctx = ChapterContext()
        ctx.style_quant = {
            "confidence": 8,
            "baseline": {
                "syntax": {"value": "平均句长13.2字", "tolerance": 20},
                "narrative": {"value": "第三人称限知", "tolerance": 20},
            },
        }
        ctx.style_shadow = {
            "syntax": {"value": "平均句长8字", "reason": "回退章节奏加快"},
        }
        user = ctx.to_user_material()
        assert "## 本章文风覆盖" not in user
        assert "平均句长8字" not in user
        system = ctx.build_system_prompt()
        assert "本章覆盖" not in system
        assert "平均句长13.2字" not in system  # 量化基线不再注入

    def test_no_shadow_no_override_block(self):
        ctx = ChapterContext()
        assert "## 本章文风覆盖" not in ctx.to_user_material()


class TestSystemPrompt:
    """build_system_prompt：本书恒定层——恒定块齐全、空段跳过、逐章一致。"""

    def test_contract_and_arbiter_present(self):
        ctx = ChapterContext()
        system = ctx.build_system_prompt()
        assert "只输出正文本身" in system
        assert "视为已写情节" in system
        assert "未命名的次要角色用泛指" in system

    def test_anti_ai_red_lines_in_system(self):
        """c-write-prompt-anti-ai：反AI结构红线清单进恒定层（模板静态文本）。"""
        ctx = ChapterContext()
        system = ctx.build_system_prompt()
        assert "## 写法要求（反AI结构红线）" in system
        assert "结构强禁令" in system
        assert "尾随标签" in system and "引语三明治" in system
        assert "叙述句意思说完才打句号" in system
        assert "与素材的约束红线、剧情条目、章末落点冲突时，素材优先" in system
        # craft_rules 占位注入退役：旧一句话口径不得再出现在渲染产物中
        assert "按场景权重分配笔墨" not in system

    def test_persona_default_on_empty_string(self):
        """历史「你是。」缺陷：role 键存在但为空串 → 兜底默认身份。"""
        assert resolve_persona({"role": ""}) == "一位小说家"
        assert resolve_persona({}) == "一位小说家"
        assert resolve_persona({"role": "冷峻的叙事者"}) == "冷峻的叙事者"
        ctx = ChapterContext()
        ctx.style_setting = {"role": ""}
        assert "你是。" not in ctx.build_system_prompt()
        assert "一位小说家" in ctx.build_system_prompt()

    def test_persona_strips_sentence_tail_keeps_ellipsis(self):
        """c-cast-split-user-layer 配套：role 尾部句读剥除（模板「叙事身份：{persona}。」
        自带句号），省略号不算句尾——剥了会剩半句。"""
        assert resolve_persona({"role": "冷静克制，不替他下判断。"}) == "冷静克制，不替他下判断"
        assert resolve_persona({"role": "冷峻叙事者！"}) == "冷峻叙事者"
        assert resolve_persona({"role": "他是个……"}) == "他是个……"

    def test_persona_pure_punctuation_falls_back_to_default(self):
        """纯句读 role 剥尾后为空 → 与空串同路兜底默认（「你是。」残句变体防御）。"""
        assert resolve_persona({"role": "。"}) == "一位小说家"
        assert resolve_persona({"role": "！！！"}) == "一位小说家"

    def test_theme_in_identity_line(self):
        """身份句先立题材作家（v9）：「深耕{theme}题材」；空题材兜底「网文」。"""
        ctx = ChapterContext()
        ctx.theme = "西式奇幻（黑暗奇幻）"
        system = ctx.build_system_prompt()
        assert system.startswith("你是深耕西式奇幻（黑暗奇幻）题材的中文连载小说家")
        assert "本次执笔的叙事身份：一位小说家。" in system
        empty = ChapterContext()
        assert "深耕网文题材" in empty.build_system_prompt()

    def test_premise_and_arc_in_system(self):
        ctx = ChapterContext()
        ctx.novel_title = "暗流"
        ctx.premise = "一个退役刑警调查悬案的故事"
        ctx.story_arc = "从悬案追到体制黑幕"
        system = ctx.build_system_prompt()
        assert "暗流" in system
        assert "退役刑警" in system
        assert "全书主线：从悬案追到体制黑幕" in system

    def test_genre_in_system_not_user(self):
        ctx = ChapterContext()
        ctx.genre_section = "题材：西式奇幻\n核心承诺：以弱破强的痛快"
        system = ctx.build_system_prompt()
        assert "核心承诺" in system

    def test_style_settings_render_into_system(self):
        """style-settings-v2 三区文风段随恒定层上收（ADR-006 双态仍兼容）。"""
        ctx = ChapterContext()
        ctx.style_setting = normalize_style({
            "role": "冷峻的叙事者",
            "core_principles": ["简洁", "有力"],
            "possible_mistakes": ["不要滥用形容词"],
            "depiction_techniques": {"action": "快速剪辑"},
        })
        system = ctx.build_system_prompt()
        assert "冷峻的叙事者" in system
        assert "快速剪辑" in system
        assert "简洁" in system and "有力" in system
        assert "叙事基调" not in system
        assert "文风常见错误" not in system

    def test_banned_words_in_system_and_skip_when_empty(self):
        ctx = ChapterContext()
        ctx.style_setting = {"role": "一位小说家", "banned_words": ["突然", "忽然"]}
        system = ctx.build_system_prompt()
        assert "禁止使用以下词汇：突然, 忽然" in system
        empty = ChapterContext().build_system_prompt()
        assert "禁止使用以下词汇" not in empty
        assert "## 原则与禁忌" not in empty

    def test_few_shot_examples_in_system(self):
        ctx = ChapterContext()
        ctx.style_setting = {"few_shot_examples": ["他把刀放回鞘里，像掩埋一句话。"]}
        assert "他把刀放回鞘里" in ctx.build_system_prompt()

    def test_style_samples_in_system_and_skip_when_empty(self):
        """示范段（c-deconstruct-style-transfer）：进恒定层、编号呈现；未配置不出空节。"""
        ctx = ChapterContext()
        ctx.style_setting = {"style_samples": ["夜里落了雪。他把炉门推开一条缝，火光照在他半边脸上。"]}
        system = ctx.build_system_prompt()
        assert "文风示范段（本书原文摘录" in system
        assert "最高依据，照着写" in system
        assert "〔1〕夜里落了雪" in system
        empty = ChapterContext().build_system_prompt()
        # 断言钉节头而非短语：缺省笔法静态行（prompts v12 前后均含「文风示范段」字样）
        # 合法提及该词，未配置时真正不该出现的是「文风示范段（本书原文摘录」节
        assert "文风示范段（本书原文摘录" not in empty

    def test_style_samples_cap_three(self):
        """注入只取前 3 条：恒定层体积可控、逐章一致。"""
        ctx = ChapterContext()
        ctx.style_setting = {"style_samples": [f"样本{i}" for i in range(1, 6)]}
        system = ctx.build_system_prompt()
        assert "〔3〕样本3" in system
        assert "样本4" not in system

    def test_world_full_injection_no_omission_note(self):
        """势力全量：无预算截断、无「另有 N 条从略」（设计决策 1/归属表）。"""
        ctx = ChapterContext()
        ctx.world_setting = {
            "stage": "十九世纪末煤气灯港城",
            "factions": [
                {"name": "夜巡守夜人", "note": "出售巡逻路线换取停战"},
                {"name": "圣银教团", "note": "视半血为待验圣器"},
                {"name": "血族议会", "note": "主战派与豢养派分裂"},
            ],
        }
        system = ctx.build_system_prompt()
        assert "夜巡守夜人" in system
        assert "圣银教团" in system
        assert "血族议会" in system
        assert "从略" not in system

    def test_world_iron_rules_section(self):
        ctx = ChapterContext()
        ctx.world_setting = {
            "constraints": [{"key": "血族畏光", "value": "正午直射阳光三秒焚毁"}],
        }
        system = ctx.build_system_prompt()
        assert "世界铁律·血族畏光" in system

    def test_empty_sections_dropped(self):
        """空段整节跳过：无题材/无卷纲/无角色 → 不出空节（恒定层 SHALL NOT 空节）。"""
        system = ChapterContext().build_system_prompt()
        assert "## 题材设定" not in system
        assert "## 本卷卷纲" not in system
        assert "## 人物档案" not in system

    def test_system_has_no_cast_profiles_full_roster(self):
        """c-cast-user-only：system 层零人物档案——主角/反派/配角/未设一律不进；
        主角完整卡（含认知层）无条件进 user 视点块（不看出场命中）。"""
        ctx = ChapterContext()
        ctx.cast_items = [
            {
                "name": "林野",
                "role": "主角",
                "persona": "求安稳的夜班巡护员",
                "dossier": {"speech": "短句，少形容词"},
                "cog": {"v1": "让妹妹过安稳日子"},
            },
            {
                "name": "玄夜",
                "role": "反派",
                "persona": "教团主教",
                "cog": {"v1": "夺回圣银圣物"},
            },
            {"name": "银铎", "role": "配角", "persona": "教团猎魔人"},
            {"name": "猎魔人", "role": "", "dossier": {"speech": "教规腔"}},
        ]
        system = ctx.build_system_prompt()
        assert "## 人物档案" not in system
        assert "林野" not in system
        assert "求安稳的夜班巡护员" not in system
        assert "玄夜" not in system
        assert "银铎" not in system
        assert "猎魔人" not in system
        # 角色增改不改 system 字节（缓存前缀与角色数据彻底解耦）
        grown = ChapterContext()
        grown.cast_items = [
            *ctx.cast_items,
            {"name": "新丁", "role": "配角", "persona": "新来的"},
        ]
        assert grown.build_system_prompt() == system
        # user 层：主角完整卡无条件进视点块；反派/配角未提名不出
        user = ctx.to_user_material()
        assert "## 本章视点角色" in user
        assert "林野" in user
        assert "求安稳的夜班巡护员" in user
        assert "让妹妹过安稳日子" in user
        assert "玄夜" not in user
        assert "银铎" not in user

    def test_system_stable_across_chapters(self):
        """同书两章（不同出场/剧情/前情/影子）system 逐字节一致。"""
        base_quant = {
            "confidence": 8,
            "baseline": {"syntax": {"value": "平均句长13字", "tolerance": 20}},
        }
        a = ChapterContext()
        b = ChapterContext()
        a.characters = [{"name": "张三", "state": "调查中"}]
        a.previous_chapter_recap = "上章结尾……"
        a.required_changes = ["张三黑化"]
        # 存量量化/影子数据留存不读（蒸馏退役）——两层都不再出现，system 逐章一致
        a.style_quant = base_quant
        b.style_quant = base_quant
        b.style_shadow = {"syntax": {"value": "平均句长8字", "reason": "支线章"}}
        assert a.build_system_prompt() == b.build_system_prompt()
        assert "平均句长13字" not in a.build_system_prompt()
        assert "平均句长8字" not in b.to_user_material()

    def test_new_character_changes_system_once_user_carries_appearance(self):
        """c-cast-user-only：新增配角 system 逐字节不变；出场角色走 user 层。

        前作 c-cast-split-user-layer 已把配角挪出 system，本变更收尾：
        system 层零人物档案，反派/配角/未设角色按本章素材文本匹配出场进 user。
        """
        base = ChapterContext()
        base.cast_items = [{"name": "林野", "role": "主角", "persona": "巡护员"}]
        grown = ChapterContext()
        grown.cast_items = [
            {"name": "林野", "role": "主角", "persona": "巡护员"},
            {"name": "银铎", "role": "配角", "persona": "教团猎魔人"},
        ]
        # 新增配角：system 不动（缓存前缀不受新角色影响）
        assert base.build_system_prompt() == grown.build_system_prompt()
        # 本章素材提到银铎 → user 层出「本章出场角色」卡
        onstage = ChapterContext()
        onstage.cast_items = grown.cast_items
        onstage.plot_items = ["银铎在巷口拦住林野盘问"]
        user = onstage.to_user_material()
        assert "## 本章出场角色" in user
        assert "银铎" in user
        # 未出场 → 两层都不出现
        offstage = ChapterContext()
        offstage.cast_items = grown.cast_items
        assert "银铎" not in offstage.to_user_material()

    def test_antagonist_onstage_hit_and_miss(self):
        """c-cast-user-only：反派并入出场命中——提名章 user 出完整卡（含认知层），
        未提名章两层都不出现。"""
        card = {
            "name": "玄夜",
            "role": "反派",
            "persona": "教团主教",
            "cog": {"v1": "夺回圣银圣物"},
        }
        hit = ChapterContext()
        hit.cast_items = [card]
        hit.plot_items = ["玄夜在钟楼俯瞰全城"]
        user = hit.to_user_material()
        assert "## 本章出场角色" in user
        assert "玄夜" in user
        assert "夺回圣银圣物" in user
        miss = ChapterContext()
        miss.cast_items = [card]
        assert "玄夜" not in miss.to_user_material()
        assert "玄夜" not in miss.build_system_prompt()

    def test_protagonist_not_duplicated_in_onstage_block(self):
        """主角由视点块单独承载：素材提名主角也不进「本章出场角色」块。"""
        ctx = ChapterContext()
        ctx.cast_items = [
            {"name": "林野", "role": "主角", "persona": "巡护员"},
            {"name": "玄夜", "role": "反派", "persona": "主教"},
        ]
        ctx.plot_items = ["林野与玄夜在城门对峙"]
        user = ctx.to_user_material()
        # 视点块位置靠前：在当前章节（章纲行）之后
        assert user.index("## 本章视点角色") > user.index("章纲：")
        assert "## 本章出场角色" in user
        onstage = user.split("## 本章出场角色", 1)[1]
        assert "玄夜" in onstage
        assert "林野" not in onstage

    def test_no_cast_no_user_cast_sections(self):
        """无角色书：视点/出场两块都不出空节。"""
        user = ChapterContext().to_user_material()
        assert "## 本章视点角色" not in user
        assert "## 本章出场角色" not in user

    def test_supporting_cast_matched_by_alias(self):
        """出场判定含别名：本章素材用别名提到，卡仍按出场注入。"""
        ctx = ChapterContext()
        ctx.cast_items = [
            {"name": "银铎", "role": "配角", "aliases": ["教团女人"], "persona": "猎魔人"},
        ]
        ctx.previous_tail = "教团女人收起银盘，转身离开。"
        user = ctx.to_user_material()
        assert "## 本章出场角色" in user
        assert "银铎" in user

    def test_braces_in_material_do_not_crash(self):
        """花括号素材（JSON/修辞）不崩：占位符填充 SHALL 用顺序 replace。"""
        ctx = ChapterContext()
        ctx.premise = '他的信条只有一条：{"活下去": 1}——其余都是借口'
        ctx.style_setting = {"banned_words": ["{突然}"]}
        system = ctx.build_system_prompt()
        assert '{"活下去": 1}' in system


class TestLegacyAndLint:
    """legacy 分级判定＋组装 lint（c-write-prompt-layering）。"""

    def test_legacy_headings_detected(self):
        assert is_legacy_write_prompt("## 角色定位\n你是。")
        assert is_legacy_write_prompt("## 故事背景\n故事前提：……")

    def test_legacy_polished_row_by_three_anchors(self):
        # 润色稿行：无恒定块标题但三锚同现（任务指示/红线/质感）
        polished = "## 任务指示\n写一场巷战\n## 红线\n不可违反\n## 质感\n细节克制"
        assert is_legacy_write_prompt(polished)
        # 新 user 层（含「## 当前章节」但无三锚中的「任务指示」「质感」）→ 非 legacy
        fresh = ChapterContext().to_user_material()
        assert not is_legacy_write_prompt(fresh)

    def test_plain_stored_row_not_legacy(self):
        assert not is_legacy_write_prompt("既有润色行")

    def test_legacy_kind_graded(self):
        """分级：粗组存稿旧行＝raw（建议刷新）；润色行＝polished（只信息性）。"""
        assert legacy_prompt_kind("## 角色定位\n你是。") == "raw"
        polished = "## 任务指示\n写巷战\n## 红线\n不可违反\n## 质感\n克制"
        assert legacy_prompt_kind(polished) == "polished"
        assert legacy_prompt_kind("既有润色行") == ""

    def test_polished_row_with_heading_echo_stays_polished(self):
        """评审 P2：润色产物回显【故事背景】【文风】节头（material_markdown 含这些块，
        prompt_crafting 要求产物保持分节）仍判 polished——三锚优先于节头标记，
        不把刚润色的行误判 raw 去建议刷新。"""
        echoed = (
            "## 任务指示\n第 2 章，写巷战。\n"
            "## 故事背景\n本段是《暗流》的一章。\n"
            "## 文风\n冷峻克制\n"
            "## 红线\n不可违反\n## 质感\n细节克制"
        )
        assert legacy_prompt_kind(echoed) == "polished"

    def test_lint_required_changes_uncovered(self):
        warns = lint_assembled_prompt(
            ["林野从巡护员变成被围住的疑似半血"], ["夜禁后巷口伏击战开场"], []
        )
        assert any("未获剧情条目覆盖" in w for w in warns)
        # 条目为空 → 单条告警
        warns = lint_assembled_prompt(["转变一"], [], [])
        assert any("剧情条目为空" in w for w in warns)

    def test_lint_required_changes_covered_no_warn(self):
        warns = lint_assembled_prompt(
            ["林野被同僚举枪围住"], ["同僚举枪围住林野，等他放下刀"], []
        )
        assert not any("未获剧情条目覆盖" in w for w in warns)

    def test_lint_revealed_hook_in_active_list(self):
        warns = lint_assembled_prompt([], ["条目"], [{"description": "揭：林野得知灭门真相"}])
        assert any("混入已兑现记录" in w for w in warns)


def test_closing_line_constant():
    """收尾重申行：同词不同句（与模板铁律 1 措辞异形，防被当回声）。"""
    assert "仅正文" in WRITE_CLOSING_LINE
    assert "Markdown" in WRITE_CLOSING_LINE
    assert "章末落点" in WRITE_CLOSING_LINE
    assert "不写一个字" in WRITE_CLOSING_LINE


def test_closing_line_scene_fill():
    """c-scene-density：收尾重申行补「场景写足」——最末字节的信号不再只催停。"""
    assert "每个场景都写足" in WRITE_CLOSING_LINE
    assert "不是提前收卷的理由" in WRITE_CLOSING_LINE


class TestSceneShareSection:
    """c-scene-density：字数与场景分量独立节——分量是定性要求（每场写足再走）。

    用户拍板 2026-10-13：字数只评估场景条数（住素材【本章字数】），素材 SHALL NOT
    投出「每条约 N 字」的逐场配额结论——数字配额诱导每场注水凑数。"""

    def test_scene_line_qualitative_no_per_scene_number(self):
        ctx = ChapterContext()
        ctx.word_target = 2500
        ctx.plot_items = ["一", "二", "三", "四", "五"]
        prompt = ctx.to_user_material()
        assert "## 字数与场景分量" in prompt
        assert "本章剧情共 5 场戏" in prompt
        assert "这场没写完不进下一场" in prompt

    def test_material_carries_no_per_scene_word_quota(self):
        """任何条数×字数组合下素材都不得出现「每条约 N 字」式配额。"""
        for wt in (500, 600, 2500, 6000):
            for n in (0, 1, 4, 12):
                ctx = ChapterContext()
                ctx.word_target = wt
                ctx.plot_items = [f"条{i}" for i in range(n)]
                prompt = ctx.to_user_material()
                assert "平均每条约" not in prompt
                assert "每条约" not in prompt
                assert "写故事至少" in prompt  # 章级下限不受影响

    def test_no_plot_items_keeps_word_floor_only(self):
        ctx = ChapterContext()
        ctx.word_target = 2500
        prompt = ctx.to_user_material()
        assert "## 字数与场景分量" in prompt
        assert "写故事至少 2500 字，可以多，不可以少" in prompt
        assert "场景分量：本章剧情共" not in prompt

    def test_closing_line_not_verbatim_of_share_line(self):
        """防回声：收尾行与素材分量行同词不同句——逐字复读会被当回声折价。"""
        ctx = ChapterContext()
        ctx.word_target = 2500
        ctx.plot_items = ["一", "二", "三", "四", "五"]
        prompt = ctx.to_user_material()
        share_line = next(
            ln for ln in prompt.splitlines() if "场景分量：本章剧情共" in ln
        )
        # 两段文本不存在 ≥8 字的逐字公共串（短词「写足」「下一场」同用不算回声）
        common = _longest_common_run(share_line, WRITE_CLOSING_LINE)
        assert len(common) < 8, f"收尾行与分量行逐字重复：{common!r}"

    def test_refill_line_not_verbatim_of_closing(self):
        """c-shortfall-refill 治理钉：续写指令行与收尾行/字数节同词不同句
        （字数只评估结构不投配额——指令行仅报下限缺口，无逐场字数）。"""
        from write.chapter_writer import refill_instruction

        for wt in (500, 600, 2500, 3000, 4000, 6000):
            line = refill_instruction(int(wt * 0.85), wt, int(wt * 0.9))
            ctx = ChapterContext()
            ctx.word_target = wt
            ctx.plot_items = ["一", "二", "三", "四", "五"]
            mat = ctx.to_user_material()
            assert len(_longest_common_run(line, mat)) < 8, (wt, mat)
            assert len(_longest_common_run(line, WRITE_CLOSING_LINE)) < 8, wt
            assert "每条约" not in line  # 无逐场配额（拍板 2026-10-13）

    def test_closing_line_not_verbatim_of_word_section(self):
        """防回声扩面（评审 2026-10-13）：收尾行 vs 整节「字数与场景分量」——
        不止分量行，字数下限行与扩写句同样不许被逐字复读。"""
        ctx = ChapterContext()
        ctx.word_target = 2500
        ctx.plot_items = ["一", "二", "三", "四", "五"]
        section = ctx.to_user_material().split("## 字数与场景分量", 1)[1]
        common = _longest_common_run(section, WRITE_CLOSING_LINE)
        assert len(common) < 8, f"收尾行与字数节逐字重复：{common!r}"

    def test_word_section_outside_red_lines_header(self):
        """字数线不再挂在「优先于字数」节内——字面上不再是最低优先级。"""
        ctx = ChapterContext()
        ctx.word_target = 2500
        ctx.required_changes = ["林野交出账本"]
        prompt = ctx.to_user_material()
        red_header = prompt.index("## 章级红线")
        word_header = prompt.index("## 字数与场景分量")
        assert red_header < word_header
        assert "写故事至少" not in prompt[red_header:word_header]
