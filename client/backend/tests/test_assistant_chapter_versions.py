"""read_chapter_versions 工具回归（c-agent-chat-memory 批9）：模块名错导致整工具不可用。

线上实锤：工具执行失败 `No module named 'models.chapters'`——模型文件是
models/chapter.py。本文件直调工具函数＋假 session，钉住 import 与回执格式。
"""

from types import SimpleNamespace

import pytest

from assistant.tools import ToolContext, _read_chapter_versions


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return self._rows


class _Session:
    def __init__(self, rows):
        self._rows = rows

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def scalars(self, _stmt):
        return _Result(self._rows)


def _ctx() -> ToolContext:
    return ToolContext(novel_id="n1", root_path="", user_id="u1")


@pytest.mark.asyncio
async def test_read_chapter_versions_lists_snapshots(monkeypatch):
    import db as db_mod

    rows = [
        SimpleNamespace(version=1797218172970, snapshot='{"prose": "新稿两字"}'),
        SimpleNamespace(version=1795852524285, snapshot='{"prose": "旧稿四字呢"}'),
    ]
    monkeypatch.setattr(db_mod, "async_session", lambda: _Session(rows))

    res = await _read_chapter_versions(_ctx(), "vol-1-ch-7")

    assert res.ok is True
    assert "共 2 个版本（新→旧）" in res.summary
    assert "约 4 字" in res.summary
    assert "约 5 字" in res.summary


@pytest.mark.asyncio
async def test_read_chapter_versions_empty(monkeypatch):
    import db as db_mod

    monkeypatch.setattr(db_mod, "async_session", lambda: _Session([]))

    res = await _read_chapter_versions(_ctx(), "vol-1-ch-7")

    assert res.ok is True
    assert "还没有版本历史" in res.summary


@pytest.mark.asyncio
async def test_read_chapter_versions_requires_ref():
    res = await _read_chapter_versions(_ctx())
    assert res.ok is False
    assert "告诉我章号" in res.summary
