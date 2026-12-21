"""Legacy character AI HTTP compatibility adapter (transitional only)."""
from fastapi import APIRouter

from settings.characters_ai_kernel import (
    bootstrap_protagonist,
    check_character,
    draft_all_character,
    draft_character,
)

router = APIRouter(prefix="/api/novels/{project_id}/settings", tags=["characters-ai-legacy"])
router.add_api_route("/ai/characters/{character_id}/draft", draft_character, methods=["POST"])
router.add_api_route("/ai/characters/{character_id}/check", check_character, methods=["POST"])
router.add_api_route("/ai/characters/bootstrap", bootstrap_protagonist, methods=["POST"])
router.add_api_route("/ai/characters/draft-all", draft_all_character, methods=["POST"])
