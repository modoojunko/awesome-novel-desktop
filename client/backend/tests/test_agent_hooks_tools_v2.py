"""c-settings-unified-protocol / c-retire-settings-ai-routes：hooks Agent 四能力。"""

from __future__ import annotations

import asyncio

from assistant.scopes import tools_for_thread
from assistant.tools import ToolContext, get_tool


def _call(monkeypatch, name: str, args: dict | None = None):
    import assistant.caps.settings as caps_settings
    import assistant.tools_settings as ts

    seen: list[tuple[str, str, dict | None]] = []

    async def fake_action(novel_id: str, action: str, user_id: str, body=None):
        seen.append((novel_id, action, body))
        if action == "draft":
            return {
                "candidates": [
                    {"label": "旧钥匙", "description": "钥匙上留着争吵声", "type": "clue", "priority": 1}
                ]
            }
        if action == "audit":
            return {"checks": [{"code": "F1", "status": "miss", "note": "无回收计划"}]}
        if action == "payoff":
            return {"resolved_chapter_ref": "vol-1-ch-3", "payoff_note": "在第三章回收"}
        if action == "check":
            return {
                "checks": [{"name": "题材 × 伏笔", "status": "miss", "note": "不一致"}],
                "verdict": "不一致",
            }
        raise AssertionError(action)

    async def project_ok(_ctx):
        return True

    monkeypatch.setattr(caps_settings, "hooks_ai_action", fake_action)
    monkeypatch.setattr(ts, "_project_ok", project_ok)
    tool = get_tool(name)
    assert tool is not None
    result = asyncio.run(tool.fn(ToolContext(novel_id="n1", root_path="/tmp", user_id="u1"), **(args or {})))
    return result, seen


def test_hooks_agent_tools_cover_all_four_actions(monkeypatch):
    draft, seen_draft = _call(monkeypatch, "settings_hooks_draft")
    assert draft.ok and seen_draft == [("n1", "draft", None)]
    assert draft.card and draft.card["payload"]["action"] == "draft"
    assert draft.card["payload"]["hooks_action"] == "draft"
    candidate = draft.card["payload"]["candidates"][0]
    assert candidate["description"] == "钥匙上留着争吵声"
    assert candidate["type"] == "clue" and candidate["priority"] == 1
    assert "钥匙上留着争吵声" in candidate["synopsis"]
    assert draft.card["payload"]["project_id"] == "n1"

    audit, seen_audit = _call(monkeypatch, "settings_hooks_check")
    assert audit.ok and seen_audit == [("n1", "audit", None)]
    assert "无回收计划" in audit.summary

    args = {
        "hook_id": "h1",
        "description": "旧钥匙的争吵",
        "type": "clue",
        "priority": 1,
        "code": "F1",
        "planned_chapter_id": "vol-1-ch-3",
    }
    payoff, seen_payoff = _call(monkeypatch, "hooks_payoff", args)
    assert payoff.ok and seen_payoff[0][1] == "payoff"
    assert seen_payoff[0][2]["hook_id"] == "h1"
    assert seen_payoff[0][2]["planned_chapter_id"] == "vol-1-ch-3"
    assert "收束方案" in payoff.summary
    assert payoff.card["payload"]["hooks_action"] == "payoff"
    assert payoff.card["payload"]["hook_id"] == "h1"
    assert payoff.card["payload"]["resolved_chapter_ref"] == "vol-1-ch-3"
    assert payoff.card["payload"]["payoff_note"] == "在第三章回收"
    assert "vol-1-ch-3" in payoff.card["payload"]["draft"]

    single, seen_single = _call(monkeypatch, "hooks_check_one", args)
    assert single.ok and seen_single[0][1] == "check"
    assert seen_single[0][2]["description"] == "旧钥匙的争吵"
    assert single.card and "题材 × 伏笔" in single.card["payload"]["draft"]
    assert "题材 × 伏笔" in single.summary


def test_hooks_tools_are_exposed_on_hooks_and_settings_threads():
    names = {"settings_hooks_draft", "settings_hooks_check", "hooks_payoff", "hooks_check_one"}
    assert names <= tools_for_thread("ch:hooks")
    assert names <= tools_for_thread("set:genre")


def test_hooks_payoff_nullable_planned_and_artifact_snapshot_ignore_plan_only_edits():
    from assistant.agent_hook_effect_adapter import hook_artifact_matches
    from assistant.tool_contracts import prepare_tool_args

    tool = get_tool("hooks_payoff")
    assert tool is not None
    normalized, errs = prepare_tool_args(
        tool,
        {
            "hook_id": "h1",
            "description": "旧钥匙里的争吵",
            "planned_chapter_id": None,
        },
    )
    assert errs == []
    assert normalized["planned_chapter_id"] is None
    # Payoff adoption never writes planned_chapter_id, so clearing a plan
    # chapter must not make the artifact stale or block adoption.
    assert hook_artifact_matches(
        {"description": "旧钥匙", "status": "active", "planned_chapter_id": "c2"},
        {"description": "旧钥匙", "status": "active", "planned_chapter_id": None},
    )
    assert not hook_artifact_matches(
        {"description": "旧钥匙", "status": "active"},
        {"description": "作者改过", "status": "active"},
    )
