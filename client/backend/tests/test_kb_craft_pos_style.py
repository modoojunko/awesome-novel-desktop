# c-kb-craft-pos-style：kb_search_craft 检索双轴化——手法桶加章位加权（开篇期
# 开篇写法浮上来），文笔/文风桶弃剧情 bigram（题材＋条件轴，不再被剧情词饿死）。
# 打分纯函数直接单测（_score_tech/_score_style），接线（章位推算）真机走查覆盖。
import json
from datetime import UTC, datetime
from types import SimpleNamespace

import assistant.tools  # noqa: F401  # 先初始化工具链（tools_kb ↔ tools 环）
from assistant.tools_kb import _score_style, _score_tech

NOW = datetime.utcnow().replace(tzinfo=None)  # naive utc，与生产 _dt.datetime.utcnow() 同型


def _entry(concept, title, instruction, when=None, genre="游戏文", uid="kb-1"):
    return SimpleNamespace(
        concept=concept,
        title=title,
        instruction=instruction,
        when_json=json.dumps(when) if when else "",
        genre=genre,
        id=uid,
        updated_at=datetime.now(UTC).replace(tzinfo=None),  # _freshness 要读（同批同新鲜度＝1.0）
    )


def test_ch1_pos_weight_ranks_opening_before_vol_end():
    # 第 1 章（cur_pos=开头）检索：零剧情重合的开篇写法（章位=开头）要排在
    # 剧情重合但章位=卷末的条目前——章位轴加权（缺口 A 回归钉）
    rows = [
        _entry("手法", "卷末收束三拍", "收束本卷主线", when={"chapter_pos": "卷末"}, uid="kb-volend"),
        _entry("手法", "黄金三章立目标", "开场就立目标与麻烦", when={"chapter_pos": "开头"}, uid="kb-open"),
    ]
    q_terms = {"穿越", "开局"}  # 与两条 instruction 都零重合
    scored = _score_tech(rows, q_terms, cur_pos="开头", prefs={}, now=NOW)
    assert [e.id for _, _, e in scored] == ["kb-open", "kb-volend"]
    # 零剧情重合的开篇条目也进了候选（旧实现 overlap==0 直接丢弃）
    tags = {t for _, t, _ in scored}
    assert any("✓本章" in t for t in tags if t)
    assert any("非本章" in t for t in tags if t)


def test_style_bucket_survives_without_plot_words():
    # 文笔/文风条目文本与剧情词零重合（缺口 B 回归钉）：旧实现按剧情 bigram
    # 打分该桶必空——新排序轴（题材＋条件）下仍成桶且命中条带标
    rows = [
        _entry("文笔", "冷硬短句账目式", "句子砍到主谓宾，情绪藏在数字里", when={"scene": "开篇"}),
        _entry("文风", "游戏系统腔", "系统面板文本穿插叙事"),
    ]
    scored = _score_style(
        rows,
        scene_sig="开篇",
        emo_sig="",
        cur_pos="开头",
        genre="游戏文",
        prefs={},
        now=NOW,
    )
    assert len(scored) == 2
    assert any("场面✓" in t for _, t, _ in scored)


def test_no_when_entries_get_neutral_not_penalized():
    # 无 when 条目＝全书适用：中性 0.5，不因章位不匹配被降权
    rows = [_entry("手法", "通用节奏张弛", "张弛交替", when=None), _entry("手法", "开篇立目标", "开场立目标", when={"chapter_pos": "开头"})]
    scored = _score_tech(rows, q_terms=set(), cur_pos="开头", prefs={}, now=NOW)
    # 无 when＋零剧情：0.6*0.15+0.4*0.5＝0.29；开篇条目：0.6*0.15+0.4*1.0＝0.49 → 排前
    assert [e.id for _, _, e in scored] == ["kb-2", "kb-1"] or scored[0][2].title == "开篇立目标"
    assert scored[0][2].title == "开篇立目标"


def test_neutral_when_when_no_cur_pos():
    # 章位判不出（cur_pos 空）→ 全体中性，排序退回剧情/有用率轴，不加权不降权
    rows = [_entry("手法", "甲", "甲甲"), _entry("手法", "乙", "乙乙")]
    scored = _score_tech(rows, q_terms={"甲甲"}, cur_pos="", prefs={}, now=NOW)
    assert scored[0][2].title == "甲"
    assert scored[0][1] == ""  # 中性无标
