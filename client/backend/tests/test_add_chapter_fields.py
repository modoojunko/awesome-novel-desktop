# c-add-chapter-fields：add_chapter 增加可选章纲字段（fields）——作家已确认的
# 剧情「建壳＋写纲」一次授权一次落库（boss 拍板：agent 决策用什么写什么）。
# 旧回执「可以直接去写正文」把模型带偏（跳过补纲）——壳版回执改为明示章纲还空着。
from types import SimpleNamespace

import pytest

from assistant import tools as assistant_tools


@pytest.mark.asyncio
async def test_add_chapter_with_fields_writes_outline(monkeypatch):
    calls = {"add": [], "fields": []}

    async def fake_add_cap(novel_id, user_id, volume_ref, title):
        calls["add"].append((novel_id, user_id, volume_ref, title))
        return {"ref": "vol-1-ch-1", "title": title}

    async def fake_fields_cap(novel_id, ref, user_id, fields):
        calls["fields"].append((novel_id, ref, user_id, fields))
        return {
            "changes": [
                {"field": "summary", "label": "章纲概要"},
                {"field": "plot_items", "label": "剧情"},
            ]
        }

    monkeypatch.setattr("assistant.caps.chapter.add_chapter_cap", fake_add_cap)
    monkeypatch.setattr("assistant.caps.chapter.write_chapter_fields_cap", fake_fields_cap)
    ctx = SimpleNamespace(novel_id="n1", user_id="u1")

    fields = {
        "summary": "渥恩接下死号单活，第一笔账从训练师开始",
        "plot_items": ["拔剑试号，系统提示删号即真死", "训练师摊开账本，限期三天"],
    }
    result = await assistant_tools._add_chapter(
        ctx, volume_ref="vol-1", title="死不起", fields=fields
    )
    assert result.ok
    assert "vol-1-ch-1" in result.summary
    assert "章纲概要" in result.summary and "剧情" in result.summary
    assert "章页面即见" in result.summary
    assert calls["add"] == [("n1", "u1", "vol-1", "死不起")]
    assert calls["fields"] == [("n1", "vol-1-ch-1", "u1", fields)]


@pytest.mark.asyncio
async def test_add_chapter_shell_only_receipt_honest_about_empty_outline(monkeypatch):
    calls = {"fields": []}

    async def fake_add_cap(novel_id, user_id, volume_ref, title):
        return {"ref": "vol-1-ch-2", "title": title}

    async def fake_fields_cap(*args):
        calls["fields"].append(args)
        return {"changes": []}

    monkeypatch.setattr("assistant.caps.chapter.add_chapter_cap", fake_add_cap)
    monkeypatch.setattr("assistant.caps.chapter.write_chapter_fields_cap", fake_fields_cap)
    ctx = SimpleNamespace(novel_id="n1", user_id="u1")

    result = await assistant_tools._add_chapter(ctx, title="未命名章")
    assert result.ok
    # 旧回执「可以直接去写正文」误导模型跳过补纲——新壳版回执必须明示章纲还空着
    assert "章纲还是空的" in result.summary
    assert "可以直接去写正文" not in result.summary
    assert calls["fields"] == []  # 没传 fields 不触发写纲
