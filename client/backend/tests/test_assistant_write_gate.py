"""write_gate 预览文案与硬地板契约测试。

旧 v1 授权梯度（evaluate / PARKING / approve 停车）已随对话 router 退役；
这里保留 v2 审批卡兜底预览文案与策略矩阵硬地板集合的契约。
"""

from assistant.write_gate import _preview


def test_preview_carries_tool_and_args():
    args = {"ref": "vol-2", "fields": {"ending": "海边的告别"}}
    p = _preview("write_volume_fields", args)
    assert p["tool"] == "write_volume_fields"
    assert p["args"] == args
    # 人话摘要（2026-11-21）：卡面不再只有内部 key；章节 ref 转「第 N 卷 · 第 M 章」
    assert p["summary"] == "改卷纲：第 2 卷"


def test_preview_humanizes_chapter_ref():
    p = _preview("confirm_chapter", {"chapter_ref": "vol-1-ch-7"})
    assert p["summary"] == "确认章纲：第 1 卷 · 第 7 章"


def test_preview_summary_survives_unknown_args():
    # 认不出的目标也不得让 summary 消失（动作名兜底）
    p = _preview("delete_book", {})
    assert p["summary"] == "删掉这本书"


def test_hard_floor_set_matches_registered_policy_matrix():
    """2.5：硬地板集合由策略矩阵派生，不再含未注册/无 handler 的名字。"""
    from assistant.agent_policy import TOOL_SPECS, ApprovalLevel, hard_floor_tool_names
    from assistant.tools import TOOL_REGISTRY, get_tool

    floors = set(hard_floor_tool_names())
    expected = {
        spec.name
        for spec in TOOL_SPECS
        if spec.human_only or spec.approval is ApprovalLevel.HARD_FLOOR
    }
    assert floors == expected
    registry_names = {tool.name for tool in TOOL_REGISTRY}
    assert floors <= registry_names
    for name in floors:
        tool = get_tool(name)
        assert tool is not None and tool.fn is not None, name
    for legacy in (
        "delete_book",
        "batch_delete_chapters",
        "overwrite_confirmed_setting",
        "set_permission_tier",
    ):
        assert legacy not in floors
        assert get_tool(legacy) is None
