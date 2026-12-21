"""Isolated app for retired legacy settings-AI HTTP contract tests.

Production main.app no longer mounts the legacy routes. These tests still
exercise kernel validation/status behavior through the test-only adapters.
"""
from fastapi import FastAPI

from main import app as main_app
from tests.legacy_ai_router import router as legacy_ai_router
from tests.legacy_characters_ai_router import router as legacy_characters_ai_router

app = FastAPI()
app.exception_handlers.update(main_app.exception_handlers)
app.dependency_overrides = main_app.dependency_overrides
app.include_router(legacy_characters_ai_router)
app.include_router(legacy_ai_router)
app.router.routes.extend(main_app.router.routes)
