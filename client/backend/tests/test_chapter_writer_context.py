"""ai-prompt-crafting — 素材包组装层测试（ChapterContext 升级）

验证：前情上下文三分支（章纲语义优先 / 无章纲回退正文末段 / 开篇固定句 +
卷首章读上卷末章）；裁剪预算（世界观 ≤600 字 / 伏笔 ≤8 / 角色 ≤5）；
无 {…} 占位符；word_target 夹取；material_markdown 骨架。

用法：
    cd client/backend
    python -m pytest tests/test_chapter_writer_context.py -v
"""

import asyncio
import datetime
import os
import re
import tempfile

import pytest

# ── Test environment (isolated temp DB + data root) ──────────────────────
_tmp_db = tempfile.NamedTemporaryFile(suffix="_cwc.db", delete=False)  # noqa: SIM115
_tmp_db.close()
_tmp_data_root = tempfile.mkdtemp(prefix="test_chapter_writer_context_")

os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{_tmp_db.name}"
os.environ["DATA_ROOT"] = _tmp_data_root

from chapters.service import create_chapter  # noqa: E402
from chapters.store import save_chapter  # noqa: E402
from db import Base, async_session, engine  # noqa: E402
from models import Novel  # noqa: E402
from write.chapter_writer import (  # noqa: E402
    ChapterContext,
    build_chapter_context,
    build_previous_context,
    clamp_word_target,
)

USER_ID = "cwc_user"

_PLACEHOLDER = re.compile(r"\{[^}\n]*\}")


def _run_async(coro):
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


async def _create_tables():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


@pytest.fixture(scope="session", autouse=True)
def _setup_db():
    _run_async(_create_tables())
    yield


async def _new_project(name: str) -> Novel:
    root = os.path.join(_tmp_data_root, name)
    os.makedirs(os.path.join(root, "volumes"), exist_ok=True)
    os.makedirs(os.path.join(root, "chapters"), exist_ok=True)
    project = Novel(
        user_id=USER_ID,
        name=name,
        slug=name,
        root_path=root,
        source="manual",
        current_phase="outline",
    )
    async with async_session() as session:
        session.add(project)
        await session.commit()
        await session.refresh(project)
        return project


async def _make_chapter(project: Novel, vol: int, data: dict) -> str:
    from repositories import volume_repo

    async with async_session() as session:
        proj = await session.get(Novel, project.id)
        await volume_repo.upsert(session, proj.id, vol, title=f"第{vol}卷")
        await session.refresh(proj)
        ch = await create_chapter(session, proj, f"vol-{vol}", title=data.get("title", ""))
        await save_chapter(project.root_path, ch["ref"], data)
        return ch["ref"]


# ── word_target 夹取 ─────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "raw,expected",
    [
        (None, 2500),
        ("abc", 2500),
        (100, 2500),      # 低于下限 → 默认
        (10000, 2500),    # 超上限 → 默认
        (800, 800),
        (6000, 6000),
        ("3000", 3000),
    ],
)
def test_clamp_word_target(raw, expected):
    assert clamp_word_target(raw) == expected


# ── 前情三分支（build_previous_context 单元）──────────────────────────────


def test_previous_context_semantic_from_outline():
    """c-og-slim-v2 换源：前情取上章概要＋必须完成的变化＋章末落点。"""
    prev = {
        "outline": {"summary": "她夜探库房调包账册"},
        "memo": {
            "required_changes": ["主角与师父决裂"],
            "reader_expectation": {"detail": "想知道师父到底是谁"},
        },
        "ladder_exit": "拿到半张地图，连夜出门，更不安",
    }
    text, semantic = build_previous_context(prev)
    assert semantic is True
    assert "上章写的是：她夜探库房调包账册" in text
    assert "上章必须完成的改变" in text
    assert "上章章末落点" in text


def test_previous_context_fallback_when_outline_empty():
    # 上章章纲情绪字段全空 → 语义模式不可用，正文尾段由 previous_tail 承载
    text, semantic = build_previous_context({"prose": "正文。", "outline": {}})
    assert semantic is False
    assert text == ""


# ── 上章结尾原文（c-chapter-seam-hardcut）────────────────────────────────


def test_clip_tail_to_sentence_boundary():
    from write.chapter_writer import clip_tail_to_sentence_boundary

    # 未超限原样返回
    assert clip_tail_to_sentence_boundary("短句。", 100) == "短句。"
    # 超限回退句边界起头，不以残句开头
    long_text = "短。" * 40  # 120 字，窗口内必有边界
    out = clip_tail_to_sentence_boundary(long_text, 60)
    assert len(out) <= 60
    assert out.startswith("短。")
    assert not out.startswith(("，", "很", "得"))
    # 全篇无句边界的病态文本：宁残不空
    assert clip_tail_to_sentence_boundary("啊" * 300, 50) == "啊" * 50
    assert clip_tail_to_sentence_boundary("", 50) == ""
    # 弯引号台词收尾：边界后紧跟的闭合引号一并吞掉，不返回孤立右引号开头
    quoted = "前情提要。" + "垫" * 100 + "他喊道：“哪里走！”她追了上去。"
    out2 = clip_tail_to_sentence_boundary(quoted, 40)
    assert not out2.startswith("”")
    assert out2.startswith("她")
    # 扩窗分支：起头完整优先于预算，上限 2×max_chars
    huge = "开头一句。" + "垫" * 190 + "中段句。到此为止。"
    out3 = clip_tail_to_sentence_boundary(huge, 60)
    assert out3.endswith("到此为止。")
    assert not out3.startswith("垫")
    assert len(out3) <= 120


def test_clip_tail_paragraphs():
    from write.chapter_writer import clip_tail_paragraphs

    # 多段从末向前累加（10 字放不下三段 → 丢第一段）
    text = "第一段。\n第二段。\n第三段。"
    assert clip_tail_paragraphs(text, 10) == "第二段。\n第三段。"
    # 超长单段：段内回退句边界（扩窗保起头完整，上限 2×预算）
    huge = "开头一句。" + "长" * 120 + "结束。"
    out = clip_tail_paragraphs(huge, 60)
    assert out.endswith("结束。")
    assert out.startswith("长")
    assert len(out) <= 120
    assert clip_tail_paragraphs("", 100) == ""
    assert clip_tail_paragraphs(None, 100) == ""


def test_previous_tail_block_both_paths_and_absent():
    """两路同源：直写与素材包同款定位句；无尾块时两路与现状逐字一致。"""

    ctx = _rich_context()
    ctx.previous_tail = "枪口对着他，众人在等他放下刀。"
    material = ctx.material_markdown()
    user = ctx.to_user_material()
    assert "【上章结尾（原文）】" in material
    assert "## 上章结尾（原文）" in user
    # 两路定位句同款、尾文同字
    assert "本章第一段从这里直接接下去写" in material
    assert "本章第一段从这里直接接下去写" in user
    assert "枪口对着他，众人在等他放下刀。" in material
    assert "枪口对着他，众人在等他放下刀。" in user
    # 仲裁句只在语义前情在场时携带（_rich_context 有 previous_context）
    assert "以这段原文为准" in material and "以这段原文为准" in user
    # 无尾块：整块缺席
    ctx2 = _rich_context()
    assert "上章结尾（原文）" not in ctx2.material_markdown()
    assert "上章结尾（原文）" not in ctx2.to_user_material()
    # 恒定层不受素材影响：含/不含尾块两章的 system 段逐字节一致
    assert ctx.build_system_prompt() == ctx2.build_system_prompt()



def test_should_refresh_stored_prompt():
    """c-chapter-seam-hardcut：存量粗组稿代际守卫四态。"""
    from write.chapter_writer import should_refresh_stored_prompt

    ctx = ChapterContext()
    ctx.previous_tail = "枪口对着他。"
    # 粗组稿缺块 + 素材含尾块 → 回落重组
    assert should_refresh_stored_prompt("## 当前章节\n章纲：旧稿", ctx) is True
    # 存量空 → False（无存量走粗组兜底，无需守卫）
    assert should_refresh_stored_prompt("", ctx) is False
    # c-scene-density 扩锚后：无尾块但缺「字数与场景分量」节 → 仍回落（缺锚必旧代际）
    assert should_refresh_stored_prompt("## 当前章节\n章纲：旧稿", ChapterContext()) is True
    # 含新节锚、无尾块 → False（新代际行照旧复用）
    assert (
        should_refresh_stored_prompt(
            "## 当前章节\n章纲：新稿\n## 字数与场景分量\n…", ChapterContext()
        )
        is False
    )
    # 存量稿两锚齐备（上章结尾＋场景分量，新代际）→ False
    assert (
        should_refresh_stored_prompt(
            "## 上章结尾（原文）\n枪口。\n## 字数与场景分量\n…", ctx
        )
        is False
    )
    # 润色稿（三锚）缺块 → False（作者资产不覆盖）
    polished = "## 任务指示\n旧润色。\n## 红线\n无。\n## 质感\n细节。"
    assert should_refresh_stored_prompt(polished, ctx) is False


def test_should_refresh_scene_share_anchor():
    """c-scene-density 评审（产品：存量行缺「字数与场景分量」节会绕过分量链）：
    字数线恒出＝新节恒在：缺锚即旧代际，与条数/目标组合无关（拍板 2026-10-13）。"""
    from write.chapter_writer import ChapterContext, should_refresh_stored_prompt

    old_line = "## 当前章节\n章纲：旧稿"
    ctx = ChapterContext()
    ctx.word_target = 2500
    ctx.plot_items = ["一", "二", "三", "四", "五"]
    assert should_refresh_stored_prompt(old_line, ctx) is True
    # 存量已含锚（新代际）→ False
    assert (
        should_refresh_stored_prompt(old_line + "\n## 字数与场景分量\n…", ctx) is False
    )
    # 空 ctx / 薄目标章同样回落（字数线恒出，缺锚＝旧行）
    thin = ChapterContext()
    thin.word_target = 600
    thin.plot_items = ["一", "二", "三", "四"]
    assert should_refresh_stored_prompt(old_line, thin) is True
    assert should_refresh_stored_prompt(old_line, ChapterContext()) is True
    # 润色稿照旧不动（作者资产，两分支同罩）
    polished = "## 任务指示\n旧润色。\n## 红线\n无。\n## 质感\n细节。"
    assert should_refresh_stored_prompt(polished, ctx) is False


# ── 预算与占位符守卫（纯 ChapterContext）─────────────────────────────────


def _rich_context() -> ChapterContext:
    ctx = ChapterContext()
    ctx.novel_title = "暗流"
    ctx.volume_no = 1
    ctx.chapter_no = 2
    ctx.word_target = 1800
    ctx.premise = "退役刑警调查悬案"
    ctx.world_setting = {
        "stage": "很" * 300,  # 段落吃满预算
        "extra": [{"key": f"名目{i}", "value": "容" * 180} for i in range(4)],
    }
    ctx.style_setting = {
        "role": "冷峻的叙事者",
        "few_shot_examples": ["雨点砸在铁皮棚上，他没抬头。"],
        "style_samples": ["他把账本合上，往桌上一拍，屋里人都静了。"],
    }
    ctx.hooks = [{"description": f"伏笔{i}"} for i in range(12)]
    ctx.characters = [{"name": f"角色{i}", "state": "在场"} for i in range(8)]
    ctx.chapter_outline = {"summary": "她夜探库房调包账册", "characters": ["角色0"]}
    ctx.challenge = "旧档堆不对活人开放"
    ctx.plot_stage = "矛盾升级"
    ctx.plot_items = ["她翻墙进了库房", "灯下的账册是假的"]
    ctx.micro_payoffs = [
        {"kind": "clue", "description": "半块玉佩"},
    ]
    ctx.ladder_exit = "拿到地图，出门，更不安"
    ctx.required_changes = ["主角与师父决裂"]
    ctx.previous_context = "上章结尾情绪：紧张"
    return ctx


def test_budgets_world_hooks_characters():
    """c-write-prompt-layering：写正文恒定层世界块改全量注入——不裁剪、无「从略」；
    伏笔 ≤8 上限留在 user 层（伏笔8 在、伏笔11 不在）。"""
    ctx = _rich_context()
    system = ctx.build_system_prompt()
    assert "从略" not in system, "恒定层世界块全量注入，SHALL NOT 显式从略"
    assert "…" * 50 not in system
    assert "名目3" in system  # 4 条 extra 全量在场（旧 600 预算下必被从略）
    user = ctx.to_user_material()
    assert "伏笔7" in user
    assert "伏笔11" not in user


def test_red_lines_carry_all_constraints_verbatim():
    """铁律免死金牌（D4）：10 条铁律逐条完整进红线区，世界块不含铁律。"""
    ctx = _rich_context()
    ctx.world_setting = {
        "stage": "云梁界修仙世界",
        "constraints": [
            {"key": f"铁律{i}", "value": "死者不可复生，灵根不可后天再造"} for i in range(10)
        ],
    }
    system = ctx.build_system_prompt()
    # 世界铁律区（c-write-prompt-layering 上收恒定层）：10 条全量在场且完整
    for i in range(10):
        assert f"世界铁律·铁律{i}：死者不可复生，灵根不可后天再造" in system
    # 世界块不含铁律（铁律独立成节）
    block = next(
        (l for l in system.splitlines() if l.startswith("世界观：")), ""
    )
    if block:
        block_idx = system.index(block)
        block_end = system.find("\n##", block_idx)
        world_block = system[block_idx:block_end if block_end > 0 else len(system)]
        assert "世界铁律" not in world_block
    # user 层章级红线 SHALL NOT 再携带世界铁律
    assert "世界铁律·铁律0" not in ctx.to_user_material()


def test_story_engine_terrain_reads_v2_stage():
    """story engine terrain 改读 v2 stage（tasks 2.5 回归钉）：归一化后取 stage。"""
    from settings.world_model import normalize_world

    v2 = normalize_world({"stage": "南境多山，北境大漠"})
    assert v2.get("stage") == "南境多山，北境大漠"
    # v1 旧形状归一化后同样能取到 stage（engine.load_from_project 的取数口径）
    legacy = normalize_world({"geography": {"scenes": "南境修仙界"}})
    assert legacy.get("stage") == "南境修仙界"


def test_characters_full_roster_no_cap():
    """c-ai-material-audit：在场者不再封 5 人——第 6 个起也必须在提示词里（旧实现里"根本不存在"）。"""
    prompt = _rich_context().to_user_material()
    assert "角色4" in prompt
    assert "角色7" in prompt  # 旧断言「角色7 不在」＝5 人上限，已退役


def test_no_placeholders_in_prompt_or_material():
    for text in (
        _rich_context().to_user_material(),
        _rich_context().build_system_prompt(),
        _rich_context().material_markdown(),
    ):
        assert not _PLACEHOLDER.search(text)
    # 空上下文也不产生占位符
    empty = ChapterContext()
    assert not _PLACEHOLDER.search(empty.to_user_material())
    assert not _PLACEHOLDER.search(empty.build_system_prompt())
    assert not _PLACEHOLDER.search(empty.material_markdown())


def test_prompt_consumes_surviving_fields():
    """c-og-slim-v2：user 层消费留存格子（章纲概要/挑战/阶段/剧情条目/爽点/落点）。"""
    ctx = _rich_context()
    prompt = ctx.to_user_material()
    assert "章纲：她夜探库房调包账册" in prompt
    assert "本章要撞的墙：旧档堆不对活人开放" in prompt
    assert "本章在卷剧情里的位置：矛盾升级" in prompt
    assert "- 她翻墙进了库房" in prompt  # 剧情条目块
    assert "爽点设计（读者获得）：线索·半块玉佩" in prompt
    assert "章末落点：拿到地图，出门，更不安" in prompt
    # 文风例句随恒定层上收 system（c-write-prompt-layering 归属表）；
    # 示范段同层（c-deconstruct-style-transfer）
    assert "雨点砸在铁皮棚上，他没抬头。" in ctx.build_system_prompt()
    assert "文风示范段（本书原文摘录" in ctx.build_system_prompt()
    assert "〔1〕他把账本合上" in ctx.build_system_prompt()
    # 退役面：场景原材料/权重/关键情节点一律不进提示词
    assert "场景原材料" not in prompt
    assert "权重：" not in prompt
    assert "关键情节点" not in prompt
    # 字数动态化：1800 而非硬编码 2500
    assert "写故事至少 1800 字" in prompt
    assert "写故事至少 2500 字" not in prompt


def test_material_markdown_skeleton():
    ctx = _rich_context()
    md = ctx.material_markdown()
    for label in (
        "【叙事身份】",
        "【任务指示】",
        "【前情上下文】",
        "【故事背景】",
        "【章纲概要】",
        "【本章要撞的墙】",
        "【本章在卷剧情里的位置】",
        "【角色初始状态】",
        "【活跃伏笔】",
        "【约束红线（最高优先级，任何压缩不得删改）】",
        "【文风示范段（本书原文摘录）】",
    ):
        assert label in md
    # 例句段随例句字段退役、量化段随蒸馏退役（c-style-quant-retire-draft-style）
    assert "【文风例句" not in md
    assert "量化文风基线" not in md
    # 场景原材料块随场景卡退役（c-og-slim-v2）
    assert "【场景原材料】" not in md
    assert "字数要求：写故事至少 1800 字" in md
    assert "扩写策略" in md
    # 「叙事完整性优先」逃生门与超限压缩策略退役（字数只设下限，可多不可少）
    assert "叙事完整性优先" not in md
    assert "压缩策略" not in md


# ── 前情三分支（build_chapter_context 集成）──────────────────────────────


def test_word_target_default_from_book_prefs():
    """章纲未填目标字数 → 走作品偏好「章节默认字数」（c-chapter-default-words，内测反馈#10）；
    逐章显式值优先（现状不变）；未设置＝缺省 2500（存量行为不变）。"""

    async def _run():
        from filesystem.paths import BOOK_PREFS_PATH
        from filesystem.storage import get_storage

        project = await _new_project("cwc_bookprefs")
        ref_empty = await _make_chapter(project, 1, {"title": "未填章"})
        ref_set = await _make_chapter(
            project, 1, {"title": "定值章", "word_target": 1000}
        )
        # 未设置作品偏好：缺省 2500（存量口径）
        ctx = await build_chapter_context(project.root_path, ref_empty, "暗流")
        assert ctx.word_target == 2500
        # 本书设置 3000：未填章跟随；逐章显式值不受影响
        await get_storage().write_yaml(
            project.root_path, BOOK_PREFS_PATH, {"chapter_word_target": 3000}
        )
        ctx = await build_chapter_context(project.root_path, ref_empty, "暗流")
        assert ctx.word_target == 3000
        assert "至少 3000 字" in ctx.to_user_material()  # 实际生成口径生效
        ctx = await build_chapter_context(project.root_path, ref_set, "暗流")
        assert ctx.word_target == 1000
        # 值损坏（越界）→ 回落缺省，不阻塞写章
        await get_storage().write_yaml(
            project.root_path, BOOK_PREFS_PATH, {"chapter_word_target": 99999}
        )
        ctx = await build_chapter_context(project.root_path, ref_empty, "暗流")
        assert ctx.word_target == 2500

    _run_async(_run())


def test_build_context_semantic_previous():
    """ch-2 且上章章纲有留存字段 → 语义前情＋上章结尾原文尾块两路并存。"""

    async def _run():
        project = await _new_project("cwc_sem")
        await _make_chapter(
            project,
            1,
            {
                "title": "第一章",
                "prose": "第一章的正文内容。\n结尾停在枪口对着他。",
                "outline": {"summary": "她在码头截住船家"},
                "ladder_exit": "主角决定查到底，焦虑升级",
            },
        )
        ref2 = await _make_chapter(project, 1, {"title": "第二章"})
        ctx = await build_chapter_context(project.root_path, ref2, "暗流")
        assert ctx.previous_context_semantic is True
        assert "上章写的是：她在码头截住船家" in ctx.previous_context
        assert "上章章末落点" in ctx.previous_context
        assert "主角决定查到底" in ctx.previous_context
        # 语义模式不把上章正文混进前情段（原文由尾块另路承载）
        assert "第一章的正文内容" not in ctx.previous_context
        assert ctx.previous_chapter_recap == ""
        # c-chapter-seam-hardcut：尾块承载上章正文结尾（文本级衔接）
        assert ctx.previous_tail != ""
        assert "结尾停在枪口对着他。" in ctx.previous_tail
        material = ctx.material_markdown()
        user = ctx.to_user_material()
        assert "【上章结尾（原文）】" in material
        assert "## 上章结尾（原文）" in user
        assert "以这段原文为准" in material and "以这段原文为准" in user

    _run_async(_run())


def test_build_context_fallback_to_prev_prose_tail():
    """上章章纲全空但正文存在 → 回退块化：无语义前情段，尾块承载正文末段。"""

    async def _run():
        project = await _new_project("cwc_fb")
        tail = "结尾处的最后一句。" * 60  # >800 字，验证裁剪
        await _make_chapter(
            project,
            1,
            {
                "title": "第一章",
                "prose": "开头。主角推门。" + "中段。" * 100 + tail,
            },
        )
        ref2 = await _make_chapter(project, 1, {"title": "第二章"})
        ctx = await build_chapter_context(project.root_path, ref2, "暗流")
        # 回退块化：硬截摘要退役，正文尾段由 previous_tail 承载
        assert ctx.previous_context == ""
        assert ctx.previous_context_semantic is False
        assert ctx.previous_chapter_recap == ""
        assert len(ctx.previous_tail) <= 800
        assert ctx.previous_tail.endswith("结尾处的最后一句。")
        assert "开头。主角推门" not in ctx.previous_tail
        # 尾块在场，且回退态定位句不带仲裁句（无章末落点摘要可仲裁）
        user = ctx.to_user_material()
        assert "## 上章结尾（原文）" in user
        assert "以这段原文为准" not in user
        material = ctx.material_markdown()
        assert "【上章结尾（原文）】" in material

    _run_async(_run())


def test_build_context_first_chapter_fixed_sentence():
    """全书第一章（vol-1-ch-1）→ 开篇固定句。"""

    async def _run():
        project = await _new_project("cwc_ch1")
        ref1 = await _make_chapter(project, 1, {"title": "第一章"})
        ctx = await build_chapter_context(project.root_path, ref1, "暗流")
        assert ctx.previous_context == "无前置章节，开篇直接切入角色当下行动，禁止大段世界观背景介绍。"
        assert ctx.previous_context_semantic is True
        # c-chapter-seam-hardcut：首章无尾块，章首接点铁律自然不触发
        assert ctx.previous_tail == ""
        assert "上章结尾（原文）" not in ctx.to_user_material()

    _run_async(_run())


def test_build_context_volume_first_chapter_reads_prev_volume_tail():
    """vol-2-ch-1（卷首章）→ 读上一卷末章章纲。"""

    async def _run():
        project = await _new_project("cwc_vol2")
        await _make_chapter(project, 1, {"title": "1-1"})
        await _make_chapter(
            project,
            1,
            {
                "title": "1-2",
                "outline": {"summary": "卷一收官：她拿回族谱"},
                "ladder_exit": "卷一末章落点",
            },
        )
        ref_v2 = await _make_chapter(project, 2, {"title": "2-1"})
        ctx = await build_chapter_context(project.root_path, ref_v2, "暗流")
        assert ctx.volume_no == 2
        assert ctx.previous_context_semantic is True
        assert "她拿回族谱" in ctx.previous_context
        assert "卷一末章落点" in ctx.previous_context

    _run_async(_run())


def test_build_context_word_target_from_chapter():
    """章纲 word_target 落库 → ctx 夹取后取用。"""

    async def _run():
        project = await _new_project("cwc_wt")
        ref1 = await _make_chapter(
            project, 1, {"title": "第一章", "word_target": 1800}
        )
        ctx = await build_chapter_context(project.root_path, ref1, "暗流")
        assert ctx.word_target == 1800
        assert "写故事至少 1800 字" in ctx.to_user_material()

    _run_async(_run())


def test_build_context_writing_rules_only_confirmed_and_effective():
    """c-agent-kb-memory 3.1：正文只注入有效 writing_rule，note/decision 不进。"""

    async def _run():
        from assistant import memory

        project = await _new_project("cwc_memory_kind")
        ref = await _make_chapter(project, 1, {"title": "记忆边界章"})
        async with async_session() as session:
            await memory.upsert_memory(
                session, project.id, "RULE 正文第一人称", kind="writing_rule"
            )
            await memory.upsert_memory(
                session, project.id, "NOTE 只给助手", kind="note"
            )
            await memory.upsert_memory(
                session, project.id, "DECISION 只给助手", kind="decision"
            )
            cleared = await memory.upsert_memory(
                session, project.id, "CLEARED 已清不进正文", kind="writing_rule"
            )
            cleared.cleared_at = datetime.datetime.now()
            disabled = await memory.upsert_memory(
                session, project.id, "DISABLED 停用不进正文", kind="writing_rule"
            )
            await memory.set_memory_disabled(
                session, project.id, disabled.id, disabled=True
            )
            await session.commit()
            assistant_section = await memory.load_book_memory_section(
                session, project.id
            )
            assert "NOTE 只给助手" in assistant_section
            assert "DECISION 只给助手" in assistant_section
            assert "CLEARED 已清不进正文" not in assistant_section
            assert "DISABLED 停用不进正文" not in assistant_section

        ctx = await build_chapter_context(
            project.root_path, ref, project.name, novel_id=project.id
        )
        prompt = ctx.to_user_material()
        assert "RULE 正文第一人称" in prompt
        assert "NOTE 只给助手" not in prompt
        assert "DECISION 只给助手" not in prompt
        assert "CLEARED 已清不进正文" not in prompt
        assert "DISABLED 停用不进正文" not in prompt
        assert ctx.writing_rules_section in prompt
        assert "RULE 正文第一人称" in ctx.material_markdown()

        # 新确认 / 修改 / 停用后存量 write-prompt 必须按当前快照重组。
        from assistant.memory import WRITING_RULES_HEADER
        from write.chapter_writer import should_refresh_stored_prompt

        stored = "旧存稿，没有字数与场景分量节。"
        assert should_refresh_stored_prompt(stored, ctx) is True
        assert should_refresh_stored_prompt("x 字数与场景分量 " + ctx.writing_rules_section, ctx) is False
        # 停用后：旧存稿里还带已确认写作规矩 → 必须刷新，后续生成不再带
        async with async_session() as session:
            rows = await memory.list_memories(
                session, project.id, kind="writing_rule"
            )
            rule = next(r for r in rows if r.content.startswith("RULE "))
            await memory.set_memory_disabled(
                session, project.id, rule.id, disabled=True
            )
        ctx2 = await build_chapter_context(
            project.root_path, ref, project.name, novel_id=project.id
        )
        assert ctx2.writing_rules_section == ""
        assert "RULE 正文第一人称" not in ctx2.to_user_material()
        stale_with_rules = "x 字数与场景分量 " + ctx.writing_rules_section
        assert should_refresh_stored_prompt(stale_with_rules, ctx2) is True
        assert WRITING_RULES_HEADER not in ctx2.to_user_material()

    _run_async(_run())


def test_profile_is_not_injected_into_body_prompt():
    """3.5 负向：作家画像只用于助手起草/发散，正文 prompt 永不自动注入。"""

    async def _run():
        from assistant import profile

        project = await _new_project("cwc_no_profile_in_body")
        ref = await _make_chapter(project, 1, {"title": "画像负向章"})
        async with async_session() as session:
            await profile.update_sections(
                session, user_id=USER_ID, novel_id=project.id,
                updates={"style": ["PROFILE_SECRET_BODY_MARKER"]}, kind="manual",
            )
        ctx = await build_chapter_context(
            project.root_path, ref, project.name, novel_id=project.id
        )
        # build_system_prompt 需提示词包源（无源环境 skip）；正文 user/material
        # 两路单独断言 + 其它 context 字段均无画像。
        assert "PROFILE_SECRET_BODY_MARKER" not in ctx.to_user_material()
        assert "PROFILE_SECRET_BODY_MARKER" not in ctx.material_markdown()
        assert "PROFILE_SECRET_BODY_MARKER" not in ctx.writing_rules_section

    _run_async(_run())


def test_writing_rules_context_snapshot_revision_and_stale_retention():
    """3.4：正文写作规矩注入有来源快照/版本/预算；规则改动不篡改旧快照。"""

    async def _run():
        import hashlib
        import json

        from assistant import memory
        from assistant.writing_context_snapshot_service import (
            decrypt_writing_context_snapshot,
            list_writing_context_snapshots,
        )
        from models.assistant import WritingContextSnapshot

        project = await _new_project("cwc_rule_snapshot")
        ref = await _make_chapter(project, 1, {"title": "快照章"})
        async with async_session() as session:
            await memory.upsert_memory(
                session, project.id, "RULE SNAP 第一人称", kind="writing_rule"
            )
            await memory.upsert_memory(
                session, project.id, "NOTE SNAP 不进正文", kind="note"
            )
        ctx = await build_chapter_context(
            project.root_path, ref, project.name, novel_id=project.id
        )
        assert ctx.writing_rules_snapshot_id
        assert ctx.writing_rules_revision.startswith("sha256:")
        assert "RULE SNAP 第一人称" in ctx.writing_rules_section
        assert "NOTE SNAP 不进正文" not in ctx.writing_rules_section
        async with async_session() as session:
            row = await session.get(
                WritingContextSnapshot, ctx.writing_rules_snapshot_id
            )
            assert row is not None
            assert row.novel_id == project.id and row.chapter_ref == ref
            assert row.source == "writing_rules"
            assert row.revision == ctx.writing_rules_revision
            assert row.text_hash == hashlib.sha256(
                ctx.writing_rules_section.encode("utf-8")
            ).hexdigest()
            content_ref = json.loads(row.content_ref_json or "{}")
            assert content_ref["entity_type"] == "book_memory_section"
            assert content_ref["scope"] == "chapter_body"
            assert content_ref["budget"] == memory.MEMORY_CHAR_BUDGET
            assert content_ref["entity_id"] == project.id
            assert ctx.writing_rules_content_ref["memory_ids"] == content_ref["memory_ids"]
            assert decrypt_writing_context_snapshot(row) == ctx.writing_rules_section
            snapshots = await list_writing_context_snapshots(
                session, novel_id=project.id, chapter_ref=ref
            )
            assert snapshots and snapshots[0].id == row.id
            old_text = ctx.writing_rules_section

        # 修改/新增确认规则 → 新 ctx 有新 revision，旧快照内容不变
        async with async_session() as session:
            await memory.upsert_memory(
                session, project.id, "RULE SNAP 追加的新规则", kind="writing_rule"
            )
        ctx2 = await build_chapter_context(
            project.root_path, ref, project.name, novel_id=project.id
        )
        assert ctx2.writing_rules_revision != ctx.writing_rules_revision
        assert "RULE SNAP 追加的新规则" in ctx2.writing_rules_section
        async with async_session() as session:
            old = await session.get(WritingContextSnapshot, ctx.writing_rules_snapshot_id)
            assert old.revision == ctx.writing_rules_revision
            assert decrypt_writing_context_snapshot(old) == old_text
            assert "RULE SNAP 追加的新规则" not in decrypt_writing_context_snapshot(old)

    _run_async(_run())


def test_writing_rules_budget_keeps_order_and_reports_omitted():
    """3.4 预算：800 字以内保留最前规则；超限明确尾注不静默丢弃，并进快照。"""

    async def _run():
        import json

        from assistant import memory
        from models.assistant import WritingContextSnapshot

        project = await _new_project("cwc_rule_budget")
        ref = await _make_chapter(project, 1, {"title": "预算章"})
        async with async_session() as session:
            for i in range(12):
                await memory.upsert_memory(
                    session, project.id,
                    f"RULE BUDGET {i} " + "规" * 90, kind="writing_rule",
                )
        ctx = await build_chapter_context(
            project.root_path, ref, project.name, novel_id=project.id
        )
        text = ctx.writing_rules_section
        # 新→旧保留最新规则；最旧规则被预算裁减并有明确尾注
        assert "RULE BUDGET 11" in text
        assert "RULE BUDGET 0" not in text
        assert "超出预算未注入" in text
        assert ctx.writing_rules_included_count >= 1
        assert ctx.writing_rules_omitted_count == (
            12 - ctx.writing_rules_included_count
        )
        assert ctx.writing_rules_omitted_count > 0
        # 被省略的旧规则正文不在注入段里
        assert "RULE BUDGET 0" not in text
        async with async_session() as session:
            row = await session.get(
                WritingContextSnapshot, ctx.writing_rules_snapshot_id
            )
            assert row is not None
            assert row.omitted_count == ctx.writing_rules_omitted_count
            assert row.budget == memory.MEMORY_CHAR_BUDGET
            ref_obj = json.loads(row.content_ref_json or "{}")
            assert ref_obj["omitted_count"] == row.omitted_count
            assert ref_obj["budget"] == row.budget
            assert len(ref_obj["memory_ids"]) == ctx.writing_rules_included_count

    _run_async(_run())


def test_build_context_writing_rules_isolated_per_book_and_account():
    """c-agent-kb-memory 5.2：同账号另一本书、别的账号的书上的写作规矩都不串入本书正文。

    这是生成提示词 fixture 层的边界（真实路由的 API 级版本见
    tests/test_writing_rules_generation_e2e.py：真实 /write 调用的模型入参断言）。
    """

    async def _run():
        from assistant import memory

        project_a = await _new_project("cwc_rules_book_a")
        project_b = await _new_project("cwc_rules_book_b")
        # 别的账号的书（同库、不同 user_id）：验证 prompt 装配只按 novel_id 归属取料
        foreign_root = os.path.join(_tmp_data_root, "cwc_rules_foreign_account")
        os.makedirs(os.path.join(foreign_root, "volumes"), exist_ok=True)
        os.makedirs(os.path.join(foreign_root, "chapters"), exist_ok=True)
        async with async_session() as session:
            foreign = Novel(
                user_id="cwc_other_account_user",
                name="cwc_rules_foreign_account",
                slug="cwc_rules_foreign_account",
                root_path=foreign_root,
                source="manual",
                current_phase="outline",
            )
            session.add(foreign)
            await session.commit()
            await session.refresh(foreign)
        ref_a = await _make_chapter(project_a, 1, {"title": "A 章"})
        ref_b = await _make_chapter(project_b, 1, {"title": "B 章"})
        ref_foreign = await _make_chapter(foreign, 1, {"title": "外账号章"})

        async with async_session() as session:
            await memory.upsert_memory(
                session, project_a.id, "RULE_ISOLATED_A_ONLY", kind="writing_rule"
            )
            await memory.upsert_memory(
                session, project_b.id, "RULE_ISOLATED_B_ONLY", kind="writing_rule"
            )
            await memory.upsert_memory(
                session,
                foreign.id,
                "RULE_ISOLATED_OTHER_ACCOUNT_ONLY",
                kind="writing_rule",
            )

        ctx_a = await build_chapter_context(
            project_a.root_path, ref_a, project_a.name, novel_id=project_a.id
        )
        prompt_a = ctx_a.to_user_material()
        assert "RULE_ISOLATED_A_ONLY" in ctx_a.writing_rules_section
        assert "RULE_ISOLATED_A_ONLY" in prompt_a
        # 另一本书 + 别的账号的规矩都没进本书 prompt
        assert "RULE_ISOLATED_B_ONLY" not in prompt_a
        assert "RULE_ISOLATED_OTHER_ACCOUNT_ONLY" not in prompt_a
        assert "RULE_ISOLATED_B_ONLY" not in ctx_a.writing_rules_section
        assert "RULE_ISOLATED_OTHER_ACCOUNT_ONLY" not in ctx_a.writing_rules_section

        ctx_b = await build_chapter_context(
            project_b.root_path, ref_b, project_b.name, novel_id=project_b.id
        )
        prompt_b = ctx_b.to_user_material()
        assert "RULE_ISOLATED_B_ONLY" in prompt_b
        assert "RULE_ISOLATED_A_ONLY" not in prompt_b
        assert "RULE_ISOLATED_OTHER_ACCOUNT_ONLY" not in prompt_b

        # 外账号自己的 context（同库）只看自己的规矩：不串账号也不串书
        ctx_foreign = await build_chapter_context(
            foreign.root_path, ref_foreign, foreign.name, novel_id=foreign.id
        )
        prompt_foreign = ctx_foreign.to_user_material()
        assert "RULE_ISOLATED_OTHER_ACCOUNT_ONLY" in prompt_foreign
        assert "RULE_ISOLATED_A_ONLY" not in prompt_foreign
        assert "RULE_ISOLATED_B_ONLY" not in prompt_foreign

    _run_async(_run())
