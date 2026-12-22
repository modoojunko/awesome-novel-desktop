"""上下文/工具人话口径钉子（v2 runtime 共用）。

- read_progress / build_book_brief 的进度与设定真值措辞；
- outbound window 的 latest reminder 插入位置（不截断历史）；
- 页面字段真值与题材行读取键名。

旧 v1 router 的 transcript/恢复聚焦/授权卡 preview/页面标签 helper 已随
对话路由退役，对应钉子同步移除（preview 覆盖见 test_agent_policy_write_previews）。
"""

import pytest


@pytest.mark.asyncio
async def test_read_progress_summary_is_human(monkeypatch):
    """read_progress 摘要人话口径（boss 走查 2026-11-17：frontier/draft 内部词禁出模型口）。

    三态真值（c-agent-writing-flow-context）：「草稿」改「正文已写 N 字·未归档」；
    摘要尾部给「再往后是 第 N+1 章」——一次调用给全「下一章落点」决策依据。"""
    import chapters.frontier as _fr

    async def _fake_frontier(db, novel_id):
        return {
            "chapters": [
                {"ref": f"vol-1-ch-{i}", "has_prose": True, "archived": i < 6,
                 "word_count": 700 if i < 6 else 4199}
                for i in range(1, 8)
            ],
            "frontier": {"ref": "vol-1-ch-7", "global_no": 7, "state": "draft",
                         "has_prose": True, "word_count": 4199, "writable": True},
        }

    monkeypatch.setattr(_fr, "frontier_info", _fake_frontier)
    from assistant.tools import ToolContext, run_tool

    r = await run_tool(ToolContext(novel_id="n", root_path="", user_id="u"), "read_progress", {})
    assert "frontier" not in r.summary
    assert "draft" not in r.summary
    assert "全书 7 章" in r.summary and "已归档 5" in r.summary
    assert "第 7 章" in r.summary and "正文已写 4,199 字·未归档" in r.summary
    assert "草稿" not in r.summary  # 单一「草稿」掩盖已写完——三态真值禁用
    assert "再往后是 第 8 章" in r.summary


@pytest.mark.asyncio
async def test_read_progress_pending_and_planned_states(monkeypatch):
    """read_progress 三态口径：planned＝没写、pending＝全归档待拆纲（不与 draft 混）。"""
    import chapters.frontier as _fr
    from assistant.tools import ToolContext, run_tool

    async def _planned(db, novel_id):
        return {
            "chapters": [
                {"ref": f"vol-1-ch-{i}", "has_prose": True, "archived": i < 6,
                 "word_count": 700}
                for i in range(1, 8)
            ],
            "frontier": {"ref": "vol-1-ch-7", "global_no": 7, "state": "planned",
                         "has_prose": False, "word_count": 0, "writable": True},
        }

    monkeypatch.setattr(_fr, "frontier_info", _planned)
    r = await run_tool(ToolContext(novel_id="n", root_path="", user_id="u"), "read_progress", {})
    assert "已排定·正文未写·未归档" in r.summary

    async def _pending(db, novel_id):
        return {
            "chapters": [
                {"ref": f"vol-1-ch-{i}", "has_prose": True, "archived": True,
                 "word_count": 700}
                for i in range(1, 8)
            ],
            "frontier": {"ref": "vol-1-ch-8", "global_no": 8, "state": "pending",
                         "has_prose": False, "word_count": 0, "writable": True,
                         "pending": True},
        }

    monkeypatch.setattr(_fr, "frontier_info", _pending)
    r = await run_tool(ToolContext(novel_id="n", root_path="", user_id="u"), "read_progress", {})
    assert "各章均已归档，下一章是 第 8 章（待拆纲，可以开写）" in r.summary


# ── 书级 brief 进度行三态真值（c-agent-writing-flow-context）─────────────────────


class _BriefNovel:
    """build_book_brief 入参最小桩：name/id/root_path；题材解析失败即静默跳过。"""

    name = "夜行录"
    id = "n"
    root_path = ""


async def _brief_with_frontier(monkeypatch, info: dict) -> str:
    import chapters.frontier as _fr
    from assistant.context import build_book_brief

    async def _fake_frontier(db, novel_id):
        return info

    monkeypatch.setattr(_fr, "frontier_info", _fake_frontier)
    return await build_book_brief(_BriefNovel(), None)


@pytest.mark.asyncio
async def test_book_brief_draft_state_carries_words_and_unarchived(monkeypatch):
    """前沿章有正文未归档：brief 说「正文已写 N 字·未归档」，不再压成「草稿」。"""
    brief = await _brief_with_frontier(
        monkeypatch,
        {
            "chapters": [
                {"ref": f"vol-1-ch-{i}", "has_prose": True, "archived": i < 6,
                 "word_count": 700 if i < 6 else 4199}
                for i in range(1, 8)
            ],
            "frontier": {"ref": "vol-1-ch-7", "global_no": 7, "state": "draft",
                         "has_prose": True, "word_count": 4199, "writable": True},
        },
    )
    assert "全书 7 章（已归档 5）" in brief
    assert "正文已写 4,199 字·未归档" in brief
    assert "草稿" not in brief


@pytest.mark.asyncio
async def test_book_brief_planned_and_pending_states(monkeypatch):
    """planned＝已排定没写；pending＝全归档、下一章待拆纲——三态可区分。"""
    planned = await _brief_with_frontier(
        monkeypatch,
        {
            "chapters": [
                {"ref": f"vol-1-ch-{i}", "has_prose": True, "archived": i < 6,
                 "word_count": 700}
                for i in range(1, 8)
            ],
            "frontier": {"ref": "vol-1-ch-7", "global_no": 7, "state": "planned",
                         "has_prose": False, "word_count": 0, "writable": True},
        },
    )
    assert "第 7 章 已排定·正文未写·未归档" in planned

    pending = await _brief_with_frontier(
        monkeypatch,
        {
            "chapters": [
                {"ref": f"vol-1-ch-{i}", "has_prose": True, "archived": True,
                 "word_count": 700}
                for i in range(1, 8)
            ],
            "frontier": {"ref": "vol-1-ch-8", "global_no": 8, "state": "pending",
                         "has_prose": False, "word_count": 0, "writable": True,
                         "pending": True},
        },
    )
    assert "各章均已归档；下一章 第 8 章（待拆纲）" in pending


async def _brief_parts_with_frontier(monkeypatch, info: dict):
    import chapters.frontier as _fr
    from assistant.context import build_book_brief_parts

    async def _fake_frontier(db, novel_id):
        return info

    monkeypatch.setattr(_fr, "frontier_info", _fake_frontier)
    return await build_book_brief_parts(_BriefNovel(), None)


@pytest.mark.asyncio
async def test_book_brief_parts_stable_progress_separated(monkeypatch):
    """c-agent-prompt-cache：书名/题材（稳定）与进度（动态）分段——进度变化
    不改稳定段，稳定段才能留在系统前缀吃缓存。"""
    info_a = {
        "chapters": [
            {"ref": f"vol-1-ch-{i}", "has_prose": True, "archived": i < 6,
             "word_count": 700 if i < 6 else 1000}
            for i in range(1, 7)
        ],
        "frontier": {"ref": "vol-1-ch-6", "global_no": 6, "state": "draft",
                     "has_prose": True, "word_count": 1000, "writable": True},
    }
    stable, dynamic = await _brief_parts_with_frontier(monkeypatch, info_a)
    assert stable.startswith("书名：夜行录")
    assert "进度" not in stable
    assert dynamic.startswith("进度：")
    assert "正文已写 1,000 字" in dynamic

    info_b = {
        **info_a,
        "chapters": [
            {"ref": f"vol-1-ch-{i}", "has_prose": True, "archived": i < 6,
             "word_count": 700 if i < 6 else 2000}
            for i in range(1, 7)
        ],
        "frontier": {**info_a["frontier"], "word_count": 2000},
    }
    stable_b, dynamic_b = await _brief_parts_with_frontier(monkeypatch, info_b)
    assert stable_b == stable
    assert dynamic_b != dynamic
    assert "2,000 字" in dynamic_b


# ── 设定填报真值行（c-agent-settings-fill-truth）─────────────────────────────
# 2026-12-06 真机实锤：上下文零设定信号时，flash 从「空书」脑补「题材简介还没
# 填/设定面板基本是空的」（0 步 2 秒纯幻觉）——动态 brief 注入填报状态真值。


async def _brief_parts_with_readiness(monkeypatch, readiness: dict):
    """readiness 打桩：真 checker 会碰 DB/YAML，单测只验拼装口径。"""
    import workflow.readiness as _rd
    from assistant.context import build_book_brief_parts

    async def _fake_readiness(root_path, novel_id=None):
        return readiness

    monkeypatch.setattr(_rd, "compute_readiness", _fake_readiness)
    return await build_book_brief_parts(_BriefNovel(), None)


async def _brief_parts_both(monkeypatch, info: dict, readiness: dict):
    import chapters.frontier as _fr

    async def _fake_frontier(db, novel_id):
        return info

    monkeypatch.setattr(_fr, "frontier_info", _fake_frontier)
    return await _brief_parts_with_readiness(monkeypatch, readiness)


def _readiness(filled_labels: list[str]) -> dict:
    all_labels = [
        "题材类型", "故事简介", "世界设定", "角色管理", "主线规划", "文风",
    ]
    return {
        "complete": not filled_labels,
        "missing": [
            {"key": "k", "label": x, "jump": "j"}
            for x in all_labels if x not in filled_labels
        ],
        "warning": "",
    }


@pytest.mark.asyncio
async def test_book_brief_empty_book_scopes_kongshu_and_carries_fill_truth(monkeypatch):
    """空书措辞限定正文＋设定填报真值随行——模型不再把「空书」读成设定全空。"""
    _stable, dynamic = await _brief_parts_both(
        monkeypatch,
        {"chapters": [], "frontier": {}},
        _readiness(["题材类型", "故事简介", "世界设定"]),
    )
    assert "还没有章节" in dynamic
    assert "「空书」只指正文" in dynamic
    assert "进度：空书（还没有章节）" not in dynamic  # 旧措辞退役
    assert "设定：已填 3/6（题材类型、故事简介、世界设定）" in dynamic
    assert "未填：角色管理、主线规划、文风" in dynamic


@pytest.mark.asyncio
async def test_book_brief_settings_fill_line_all_filled(monkeypatch):
    """六项齐：报 6/6＋「6 项齐了」，不再出「未填」名单（分母随判定集）。"""
    _stable, dynamic = await _brief_parts_both(
        monkeypatch,
        {"chapters": [], "frontier": {}},
        _readiness([
            "题材类型", "故事简介", "世界设定", "角色管理", "主线规划", "文风",
        ]),
    )
    assert "设定：已填 6/6" in dynamic
    assert "6 项齐了" in dynamic
    assert "未填：" not in dynamic


@pytest.mark.asyncio
async def test_book_brief_settings_fill_line_fail_soft(monkeypatch):
    """readiness 炸了→设定行缺席不致命，进度行仍在（降级不升级）。"""
    import workflow.readiness as _rd

    async def _boom(root_path, novel_id=None):
        raise RuntimeError("db down")

    monkeypatch.setattr(_rd, "compute_readiness", _boom)
    _stable, dynamic = await _brief_parts_with_frontier(
        monkeypatch, {"chapters": [], "frontier": {}}
    )
    assert "设定：" not in dynamic
    assert "还没有章节" in dynamic


def test_latest_reminder_text_fixed_date():
    """c-agent-latest-reminder：日期/星期按 Asia/Shanghai、中文星期、空 location。"""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from assistant.context import latest_reminder_text

    text = latest_reminder_text(
        datetime(2026, 11, 9, 12, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    )
    assert text == "2026-11-09,星期一,,App,中文"


def test_outbound_window_inserts_reminder_before_last_user():
    """提醒只插在最后一条 user 前；历史 user 不补插；无提醒零变化。"""
    from assistant.context import build_outbound_window

    transcript = [
        {"role": "user", "content": "旧问题"},
        {"role": "assistant", "content": "旧回答"},
        {"role": "user", "content": "新问题"},
    ]
    msgs, _ = build_outbound_window(
        transcript, reminder="2026-11-09,星期一,,App,中文"
    )
    assert [m["role"] for m in msgs] == [
        "user", "assistant", "latest_reminder", "user"
    ]
    assert msgs[2]["content"] == "2026-11-09,星期一,,App,中文"

    native_msgs, _ = build_outbound_window(
        transcript, native=True, reminder="R"
    )
    assert [m["role"] for m in native_msgs] == [
        "user", "assistant", "latest_reminder", "user"
    ]

    plain, _ = build_outbound_window(transcript)
    assert all(m["role"] != "latest_reminder" for m in plain)


# ── 页面字段真值（c-agent-page-field-truth）─────────────────────────────────


@pytest.mark.asyncio
async def test_book_brief_genre_line_reads_theme_keys(monkeypatch):
    """题材行真值：resolve 返回键是 theme/sub_genre——旧代码读 genre/genre_name
    ＝死代码，「题材：X」从未注入过（键名回归钉）。"""
    import genres.service as _gs
    from assistant.context import build_book_brief_parts

    async def _fake_ctx(root_path, novel_id):
        return {"theme": "玄幻", "sub_genre": "凡人流"}

    monkeypatch.setattr(_gs, "resolve_genre_context", _fake_ctx)
    stable, _ = await build_book_brief_parts(_BriefNovel(), None)
    assert "题材：玄幻（凡人流）" in stable


@pytest.mark.asyncio
async def test_book_brief_genre_line_theme_only(monkeypatch):
    import genres.service as _gs
    from assistant.context import build_book_brief_parts

    async def _fake_ctx(root_path, novel_id):
        return {"theme": "都市"}

    monkeypatch.setattr(_gs, "resolve_genre_context", _fake_ctx)
    stable, _ = await build_book_brief_parts(_BriefNovel(), None)
    assert "题材：都市" in stable


@pytest.mark.asyncio
async def test_book_brief_genre_line_skips_when_empty(monkeypatch):
    """五格全空（resolve 返回 None）：brief 不给空题材行——未填点名归 set:genre 真值。"""
    import genres.service as _gs
    from assistant.context import build_book_brief_parts

    async def _none_ctx(root_path, novel_id):
        return None

    monkeypatch.setattr(_gs, "resolve_genre_context", _none_ctx)
    stable, _ = await build_book_brief_parts(_BriefNovel(), None)
    assert stable.startswith("书名：夜行录")
    assert "题材" not in stable


@pytest.mark.asyncio
async def test_read_settings_genre_area_lists_truth(monkeypatch):
    """read_settings genre 区：五格现值＋未填点名（与题材目录工具分工：
    本区读「这本书现在填了什么」）。"""
    import genres.service as _gs
    from assistant.tools import ToolContext, run_tool

    async def _fake_ctx(root_path, novel_id):
        return {
            "theme": "玄幻",
            "sub_genre": "凡人流",
            "cost_ratio": 7,
            "forbidden": ["禁天降外援"],
            "battlefield": ["抢资源"],
        }

    monkeypatch.setattr(_gs, "resolve_genre_context", _fake_ctx)
    r = await run_tool(
        ToolContext(novel_id="n", root_path="/r", user_id="u"), "read_settings", {"area": "genre"}
    )
    assert "01 题材=玄幻（凡人流）" in r.summary
    assert "03 绝对禁止=禁天降外援" in r.summary
    assert "04 吃苦指数=7" in r.summary
    assert "05 本小说斗什么=抢资源" in r.summary


@pytest.mark.asyncio
async def test_read_settings_genre_area_all_unfilled(monkeypatch):
    import genres.service as _gs
    from assistant.tools import ToolContext, run_tool

    async def _none_ctx(root_path, novel_id):
        return None

    monkeypatch.setattr(_gs, "resolve_genre_context", _none_ctx)
    r = await run_tool(
        ToolContext(novel_id="n", root_path="/r", user_id="u"), "read_settings", {"area": "genre"}
    )
    assert "01 题材=未填" in r.summary
    assert "04 吃苦指数=未定" in r.summary


@pytest.mark.asyncio
async def test_read_settings_intro_area(monkeypatch):
    """read_settings intro 区：简介现值；空给「还没有内容」（同区空态口径）。"""
    import filesystem.storage as _st
    from assistant.tools import ToolContext, run_tool

    class _Storage:
        def __init__(self, files: dict):
            self.files = files

        async def read_yaml(self, root, path):
            return self.files.get(path, {}) or {}

    monkeypatch.setattr(
        _st, "get_storage",
        lambda: _Storage({"story.yaml": {"synopsis": "一个夜班守护者的故事"}}),
    )
    r = await run_tool(
        ToolContext(novel_id="n", root_path="/r", user_id="u"), "read_settings", {"area": "intro"}
    )
    assert r.summary == "一个夜班守护者的故事"

    monkeypatch.setattr(_st, "get_storage", lambda: _Storage({}))
    r = await run_tool(
        ToolContext(novel_id="n", root_path="/r", user_id="u"), "read_settings", {"area": "intro"}
    )
    assert r.summary == "（简介还没有内容）"
