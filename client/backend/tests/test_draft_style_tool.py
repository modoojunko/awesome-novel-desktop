"""draft_style 卡工具契约（c-style-quant-retire-draft-style）。

只测纯函数层与注册契约（LLM 核走 monkeypatch 假客户端，不触真实网络）：
- registry 在册、kind=card、feature=settings-ai-fields、免例句（spec style-draft）
- core 出参六组；keep 标记随三区现值下发
- 工具层 HTTPException→ToolResult 转 struct
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest
from fastapi import HTTPException

from assistant.tools import TOOL_REGISTRY
from assistant.tools_settings import DRAFT_STYLE_TOOL, _style_draft_digest


def test_draft_style_registered_as_card():
    names = [t.name for t in TOOL_REGISTRY]
    assert "draft_style" in names
    assert DRAFT_STYLE_TOOL.kind == "card"
    assert DRAFT_STYLE_TOOL.feature_key == "settings-ai-fields"
    # 零入参：书情与知识库参考由核自取（免发提示词包）
    assert DRAFT_STYLE_TOOL.parameters.get("properties") == {}


def test_core_six_groups_and_keep(monkeypatch):
    """核出参六组；keep 随三区现值；LLM 不产例句/词表（来自知识库）。"""
    import settings.ai_router as ar

    class _Proj:
        id = "p1"
        root_path = "/tmp/book"
        ai_config_id = None
        ai_model = ""
        name = "书"

    async def _fake_get_novel(db, pid, uid):
        return _Proj()

    monkeypatch.setattr(ar, "get_novel", _fake_get_novel)
    import genres.service as gs

    async def _fake_gctx(root, nid=None):
        return {"theme": "悬疑"}

    monkeypatch.setattr(gs, "resolve_genre_context", _fake_gctx)

    from settings import style_kb, style_model

    async def _fake_style(root):
        return {"role": "已有身份", "rules": ["已有红线"], "craft": []}

    monkeypatch.setattr(style_model, "read_style_migrated", _fake_style)

    async def _fake_kb(db, *, user_id, theme):
        return {
            "theme": theme, "role": "", "rules": [], "craft": [],
            "banned_words": ["与此同时"], "tic_patterns": [{"pattern": "不是…而是"}],
            "style_samples": ["示范段"], "counts": {},
        }

    monkeypatch.setattr(style_kb, "style_draft_from_kb", _fake_kb)
    monkeypatch.setattr(ar, "load_prompt", lambda name: "{premise}{context}")
    async def _fake_client(pid):
        return _FakeClient()

    monkeypatch.setattr(ar, "get_ai_client_for_novel", _fake_client)

    class _FakeClient:
        async def chat(self, **kwargs):
            return '{"role": "新身份", "rules": ["规则一"], "craft": []}'

    async def _no_rec(*args, **kw):
        return None

    monkeypatch.setattr(ar, "_record_failure", _no_rec)
    monkeypatch.setattr("api_configs.usage.record_usage", _no_rec)

    import asyncio

    out = asyncio.run(ar.draft_style_core("p1", {"id": "u1"}, db=None))
    assert out["role"] == "新身份"
    assert out["rules"] == ["规则一"]
    assert out["banned"] == ["与此同时"]
    assert out["samples"] == ["示范段"]
    assert out["keep"] == {"role": True, "rules": True, "craft": False}


def test_core_502_on_bad_json(monkeypatch):
    import settings.ai_router as ar

    class _Proj:
        id = "p1"
        root_path = "/tmp/book"
        ai_config_id = None
        ai_model = ""
        name = "书"

    async def _fake_get_novel(db, pid, uid):
        return _Proj()

    monkeypatch.setattr(ar, "get_novel", _fake_get_novel)
    import genres.service as gs

    async def _fake_gctx(root, nid=None):
        return {"theme": ""}

    monkeypatch.setattr(gs, "resolve_genre_context", _fake_gctx)
    from settings import style_kb, style_model

    async def _fake_style_empty(root):
        return {}

    monkeypatch.setattr(style_model, "read_style_migrated", _fake_style_empty)

    async def _fake_kb(db, *, user_id, theme):
        return {"theme": theme, "role": "", "rules": [], "craft": [], "banned_words": [], "tic_patterns": [], "style_samples": [], "counts": {}}

    monkeypatch.setattr(style_kb, "style_draft_from_kb", _fake_kb)
    monkeypatch.setattr(ar, "load_prompt", lambda name: "{premise}{context}")

    class _BadClient:
        async def chat(self, **kwargs):
            return "不是 JSON"

    async def _fake_bad_client(pid):
        return _BadClient()

    monkeypatch.setattr(ar, "get_ai_client_for_novel", _fake_bad_client)

    async def _no_rec(*args, **kw):
        return None

    monkeypatch.setattr(ar, "_record_failure", _no_rec)
    monkeypatch.setattr("api_configs.usage.record_usage", _no_rec)

    import asyncio

    with pytest.raises(HTTPException) as ei:
        asyncio.run(ar.draft_style_core("p1", {"id": "u1"}, db=None))
    assert ei.value.status_code == 502


def test_digest_mentions_groups_and_keep():
    text = _style_draft_digest({
        "role": "新身份", "rules": ["规则一"], "craft": [],
        "banned": ["与此同时"], "tics": [], "samples": [],
        "keep": {"role": True, "rules": False, "craft": False},
    })
    assert "叙事身份" in text and "保留现值" in text
    assert "硬约束" in text
    assert "禁用词" in text
    assert "可后补" in text  # 空组给后补出路（文案带出口）
