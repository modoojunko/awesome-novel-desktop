"""c-retire-settings-ai-routes：生产 app 不再暴露旧设定 AI 路由。"""

from __future__ import annotations

import inspect
from pathlib import Path

from fastapi.testclient import TestClient

from main import app
from settings import ai_kernel, characters_ai_kernel

LEGACY_SUFFIXES = (
    "/settings/ai/intro/adopt",
    "/settings/ai/intro/draft",
    "/settings/ai/world/draft",
    "/settings/ai/world/check",
    "/settings/ai/world/lore-suggest",
    "/settings/ai/arc/draft",
    "/settings/ai/hooks/draft",
    "/settings/ai/hooks/audit",
    "/settings/ai/hooks/payoff",
    "/settings/ai/hooks/check",
    "/settings/ai/genre/core_promise",
    "/settings/ai/characters/bootstrap",
    "/settings/ai/characters/draft-all",
)


def test_production_openapi_has_no_legacy_settings_ai_paths():
    paths = app.openapi().get("paths", {})
    assert not [p for p in paths if "/settings/ai/" in p]
    for suffix in LEGACY_SUFFIXES:
        assert not any(p.endswith(suffix) for p in paths), suffix


def test_retired_legacy_paths_return_explicit_404():
    client = TestClient(app)
    for suffix in (
        "/api/novels/none/settings/ai/intro/adopt",
        "/api/novels/none/settings/ai/hooks/draft",
        "/api/novels/none/settings/ai/hooks/payoff",
        "/api/novels/none/settings/ai/characters/bootstrap",
        "/api/novels/none/settings/ai/world/draft",
        "/api/novels/none/settings/ai/genre/core_promise",
    ):
        r = client.post(suffix, json={})
        assert r.status_code == 404, (suffix, r.status_code, r.text)
        assert r.json().get("code") == "settings_ai_route_retired"


def test_kernels_have_no_router_or_fastapi_route_decorators():
    for mod in (ai_kernel, characters_ai_kernel):
        assert not hasattr(mod, "router")
        src = inspect.getsource(mod)
        assert "APIRouter" not in src
        assert "@router." not in src
        for forbidden in ("router.add_api_route", "router.post", "router.get"):
            assert forbidden not in src


def test_caps_and_tools_import_kernels_not_legacy_routes():
    backend = Path(__file__).resolve().parents[1]
    for rel in (
        "assistant/caps/settings.py",
        "assistant/caps/world.py",
        "assistant/tools_settings.py",
    ):
        src = (backend / rel).read_text()
        assert "settings.ai_router" not in src
        assert "from settings.characters_ai " not in src
        assert "import settings.characters_ai " not in src
        assert "settings.ai_kernel" in src or "settings.characters_ai_kernel" in src
