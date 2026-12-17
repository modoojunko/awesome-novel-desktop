"""提交快照的 depth-thinking 开关 → LoopConfig 覆盖对象。"""

from assistant.agent_loop_executor import _thinking_from_snapshot


def test_boolean_snapshot_thinking_enables_model_thinking():
    assert _thinking_from_snapshot({"thinking": True}, None) == {"type": "enabled"}
    assert _thinking_from_snapshot({"thinking": False}, None) == {"type": "disabled"}


def test_mapping_override_still_wins_and_missing_keeps_thread_setting():
    assert _thinking_from_snapshot(
        {"thinking": {"type": "enabled", "budget_tokens": 2048}}, None
    ) == {"type": "enabled", "budget_tokens": 2048}
    assert _thinking_from_snapshot({}, None) is None
