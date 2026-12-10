# c-read-outline-ref：read_outline 卷 ref 兼容全系统标准格式 vol-N——
# 0.49.22 真机实锤：传 vol-1 匹配不上被误报「还没有任何卷」（卷明明在）。
# 顺手钉两件事：报错不再撒谎（有卷但 ref 没对上＝「没有找到」＋列出现有卷）；
# ref 带数字时按卷号精确匹配（旧实现「1」子串能误中第 12 卷）。
from types import SimpleNamespace

import pytest

from assistant import tools as assistant_tools


class _FakeSession:
    async def __aenter__(self):
        return None

    async def __aexit__(self, *args):
        return False


def _volume(no, title):
    return SimpleNamespace(volume_no=no, title=title)


@pytest.mark.asyncio
async def test_read_outline_accepts_canonical_vol_ref(monkeypatch):
    vols = [_volume(1, "死号开局"), _volume(2, "破境")]
    monkeypatch.setattr("db.async_session", lambda: _FakeSession())

    async def fake_list(session, novel_id):
        return vols

    monkeypatch.setattr("repositories.volume_repo.list_by_project", fake_list)
    ctx = SimpleNamespace(novel_id="n1")

    for ref in ("vol-1", "1", "第1卷", "死号开局"):
        result = await assistant_tools._read_outline(ctx, scope="volume", ref=ref)
        assert result.ok, f"ref={ref} 应命中第 1 卷"
        assert "死号开局" in result.summary


@pytest.mark.asyncio
async def test_read_outline_title_with_digits_still_matches_by_title(monkeypatch):
    # 回归钉：书名含数字（卷 5 名「2人逃生」）传书名当 ref——书名子串兜底
    # 不受卷号门限制（旧实现可中，修复不得让它漏）
    vols = [_volume(1, "死号开局"), _volume(5, "2人逃生")]
    monkeypatch.setattr("db.async_session", lambda: _FakeSession())

    async def fake_list(session, novel_id):
        return vols

    monkeypatch.setattr("repositories.volume_repo.list_by_project", fake_list)
    ctx = SimpleNamespace(novel_id="n1")
    result = await assistant_tools._read_outline(ctx, scope="volume", ref="2人逃生")
    assert result.ok
    assert "2人逃生" in result.summary


@pytest.mark.asyncio
async def test_read_outline_ref_no_match_reports_honestly(monkeypatch):
    vols = [_volume(1, "死号开局")]
    monkeypatch.setattr("db.async_session", lambda: _FakeSession())

    async def fake_list(session, novel_id):
        return vols

    monkeypatch.setattr("repositories.volume_repo.list_by_project", fake_list)

    ctx = SimpleNamespace(novel_id="n1")
    result = await assistant_tools._read_outline(ctx, scope="volume", ref="vol-9")
    assert not result.ok
    # 不再谎报「还没有任何卷」——卷在，是 ref 没对上，并列出现有卷
    assert "还没有任何卷" not in result.summary
    assert "没有找到" in result.summary
    assert "第1卷" in result.summary


@pytest.mark.asyncio
async def test_read_outline_digit_ref_matches_exact_volume_no(monkeypatch):
    vols = [_volume(1, "死号开局"), _volume(12, "破境")]
    monkeypatch.setattr("db.async_session", lambda: _FakeSession())

    async def fake_list(session, novel_id):
        return vols

    monkeypatch.setattr("repositories.volume_repo.list_by_project", fake_list)

    # 旧实现「1」子串能误中第 12 卷——现在按卷号精确匹配
    ctx = SimpleNamespace(novel_id="n1")
    result = await assistant_tools._read_outline(ctx, scope="volume", ref="12")
    assert result.ok
    assert "破境" in result.summary
    result1 = await assistant_tools._read_outline(ctx, scope="volume", ref="1")
    assert result1.ok
    assert "死号开局" in result1.summary
    assert "破境" not in result1.summary
