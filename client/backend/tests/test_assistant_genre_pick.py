"""题材目录选择（c-agent-genre-pick）：读目录 -> 出采纳卡，校验封闭目录。"""

import pytest

# 先完成注册表装配，避免 tools_settings 循环导入
import assistant.tools  # noqa: F401
from assistant.scopes import tools_for_thread
from assistant.tools_settings import _read_genre_catalog, _settings_genre_pick


@pytest.mark.asyncio
async def test_read_genre_catalog_lists_closed_catalog():
    res = await _read_genre_catalog(None)
    assert res.ok is True
    assert res.card is None
    assert "都市" in res.summary
    assert "都市职场" in res.summary
    assert "只能从这里选" in res.summary


@pytest.mark.asyncio
async def test_pick_emits_catalog_card_without_writing():
    res = await _settings_genre_pick(
        None,
        theme="都市",
        sub_genre="都市职场",
        note="夜班便利店对上了都市职场",
        story="主角在夜班便利店遇到各种怪事",
    )
    assert res.ok is True
    assert res.card == {
        "kind": "text",
        "payload": {
            "stype": "genre",
            "field": "catalog",
            "value": {"theme": "都市", "sub_genre": "都市职场", "note": "夜班便利店对上了都市职场"},
        },
    }
    assert "01 题材" in res.summary
    assert "按你的故事描述匹配" in res.summary


@pytest.mark.asyncio
async def test_pick_interview_reads_prompt_pack(monkeypatch):
    """访谈脚本优先读提示词包：包改文本不用发 C 端。"""
    from assistant import prompt_text

    monkeypatch.setattr(prompt_text, "text", lambda name, fallback="": "包里的题材访谈")
    res = await _settings_genre_pick(None, theme="都市")
    assert res.ok is True
    assert res.card is None
    assert res.summary == "包里的题材访谈"


@pytest.mark.asyncio
async def test_pick_asks_for_story_before_choosing():
    """没说故事就不出卡：先把「想写个什么故事」回给模型去问作家。"""
    res = await _settings_genre_pick(
        None, theme="都市", sub_genre="都市职场", note="书名带夜班"
    )
    assert res.ok is True
    assert res.card is None
    for kw in ("想写个什么故事", "主角是什么人", "什么脾气", "basis=title", "basis=author"):
        assert kw in res.summary


@pytest.mark.asyncio
async def test_pick_allows_title_basis_without_story():
    """作家明说按标题选：不问故事，直接出卡。"""
    res = await _settings_genre_pick(None, theme="都市", sub_genre="", note="", basis="title")
    assert res.ok is True
    assert res.card["payload"]["value"] == {"theme": "都市", "sub_genre": "", "note": ""}
    assert "按书名匹配" in res.summary


@pytest.mark.asyncio
async def test_pick_allows_author_basis_without_story():
    """作家说「你定/随便」：不问故事，直接出卡。"""
    res = await _settings_genre_pick(None, theme="都市", sub_genre="", note="", basis="author")
    assert res.ok is True
    assert res.card is not None
    assert "按你的要求定" in res.summary


@pytest.mark.asyncio
async def test_pick_rejects_unknown_theme_with_readable_list():
    res = await _settings_genre_pick(None, theme="不存在的题材", basis="title")
    assert res.ok is False
    assert res.card is None
    assert "只能从目录" in res.summary


@pytest.mark.asyncio
async def test_pick_rejects_sub_not_under_theme():
    res = await _settings_genre_pick(None, theme="都市", sub_genre="都市职场2", basis="title")
    assert res.ok is False
    assert res.card is None
    assert "可选" in res.summary


def test_both_tools_declared_in_genre_scope():
    names = set(tools_for_thread("set:genre"))
    assert {"read_genre_catalog", "settings_genre_pick"} <= names


def test_genre_prime_hint_reads_catalog_on_narrow_intent():
    from assistant.router import genre_prime_hint

    want = {"tool": "read_genre_catalog", "args": {}}
    assert genre_prime_hint("set:genre", "根据标题，帮我选定题材") == want
    assert genre_prime_hint("set:genre", "帮我选个题材") == want
    assert genre_prime_hint("set:genre", "这本书算什么题材") == want
    # 显式 tool_hint 优先；域外/非选题材不 prime
    explicit = {"tool": "settings_intro", "args": {"action": "draft"}}
    assert genre_prime_hint("set:genre", "根据标题帮我选题材", explicit) == explicit
    assert genre_prime_hint("ch:og", "根据标题帮我选题材") is None
    assert genre_prime_hint("set:genre", "给我几个爽点") is None


def test_clean_battlefield_normalizes_dicts_to_ids():
    """battlefield 写回契约是 list[str]；生成核的 {tagId}/{text} 要归一。"""
    from assistant.caps.settings import _clean_battlefield

    assert _clean_battlefield(
        [{"tagId": "battlefield:status"}, {"text": "脸面"}, "", None]
    ) == ["battlefield:status", "脸面"]


def test_ensure_genre_value_rejects_empty_candidates():
    """空候选不能写：否则采纳会把作者已有禁区/战场/看点清空。"""
    import pytest

    from assistant.caps.settings import CapabilityError, _ensure_genre_value

    for field, value in (
        ("forbidden_list", []),
        ("battlefield", []),
        ("core_promise", ""),
        ("core_promise", {"value": "", "note": ""}),
    ):
        with pytest.raises(CapabilityError):
            _ensure_genre_value(field, value)

    _ensure_genre_value("forbidden_list", [{"tagId": "forbidden:no-deus-ex-machina"}])
    _ensure_genre_value("battlefield", ["battlefield:status"])
    _ensure_genre_value("core_promise", {"value": "以弱破强"})


def test_core_promise_fields_maps_ai_value_shapes():
    """生成核的 {value,note}/多看点数组不能整包塞 core_promise（NovelGenreIn 是 str）。"""
    from assistant.caps.settings import _core_promise_fields

    assert _core_promise_fields({"value": "以弱破强", "note": "读者要看到弱者翻盘"}) == {
        "core_promise": "以弱破强",
        "promise_note": "读者要看到弱者翻盘",
    }
    # 只有 note：不写空标签，note 落到 promise_note
    assert _core_promise_fields({"note": "翻盘瞬间要爽"}) == {
        "core_promise": "",
        "promise_note": "翻盘瞬间要爽",
    }
    # 多看点数组：镜像面板多选语义——标签置空、各条 note 拼接
    assert _core_promise_fields(
        [{"value": "以弱破强", "note": "弱者翻盘"}, {"value": "绝处逢生", "note": "死里逃生"}]
    ) == {"core_promise": "", "promise_note": "弱者翻盘\n死里逃生"}
    # 纯字符串原样
    assert _core_promise_fields("以弱破强") == {"core_promise": "以弱破强"}
