"""Test-only legacy settings AI HTTP response-contract adapter.

Production main.app no longer mounts these routes; tests exercising the retired
HTTP status/validation contracts mount this router on an isolated app.


Production retirement (c-retire-settings-ai-routes) removes this router from
main.app and deletes this adapter after the hooks UI/Agent migration lands.
All generation logic lives in settings.ai_kernel (no routing dependency).
"""
from fastapi import APIRouter

from settings.ai_kernel import (
    adopt_intro_synopsis,
    check_world_consistency,
    draft_world_topic,
    generate_field,
    intro_ai,
    lore_suggest_world,
    run_arc_ai,
    run_hooks_ai,
)

router = APIRouter(prefix="/api/novels/{project_id}/settings", tags=["settings-ai-legacy"])
router.add_api_route("/ai/intro/adopt", adopt_intro_synopsis, methods=["POST"])
router.add_api_route("/ai/intro/{action}", intro_ai, methods=["POST"])
router.add_api_route("/ai/world/draft", draft_world_topic, methods=["POST"])
router.add_api_route("/ai/world/check", check_world_consistency, methods=["POST"])
router.add_api_route("/ai/world/lore-suggest", lore_suggest_world, methods=["POST"])
router.add_api_route("/ai/arc/{action}", run_arc_ai, methods=["POST"])
router.add_api_route("/ai/hooks/{action}", run_hooks_ai, methods=["POST"])
router.add_api_route("/ai/{stype}/{field}", generate_field, methods=["POST"])
