"""执行门声明与权益档位测试（c-writing-agent-tier）。

旧 v1 router 的 execute_gate_event / _is_max_member / permission-tier 路由断言已随
对话后端退役；这里保留仍影响 v2 PolicyEngine 的共享事实：写类工具都声明
assistant-execute、权益兜底表与旧隐式放行口径。
"""

from auth_local.deps import _LEGACY_IMPLICIT_FEATURES, _TIER_RANK
from auth_local.service import STANDARD_FALLBACK


def test_registry_declares_execute_for_all_write_tools():
    from assistant.tools import TOOL_REGISTRY

    write_tools = [t for t in TOOL_REGISTRY if t.kind == "write"]
    assert write_tools, "注册表无写类工具——基准坏了"
    for t in write_tools:
        assert t.requires_feature == "assistant-execute", t.name
    for t in TOOL_REGISTRY:
        if t.kind != "write":
            assert t.requires_feature == "", t.name


def test_fallback_member_tiers_include_key():
    for tier in ("standard", "pro", "max", "trial"):
        assert "assistant-execute" in STANDARD_FALLBACK[tier]["features"], tier
    for tier in ("none", "free"):
        assert "assistant-execute" not in STANDARD_FALLBACK[tier]["features"], tier


def test_legacy_implicit_allows_pro():
    # 三档会员：assistant-execute 标准免费不再发放，隐式放行最低 PRO。
    assert _LEGACY_IMPLICIT_FEATURES["assistant-execute"] == _TIER_RANK["pro"]
