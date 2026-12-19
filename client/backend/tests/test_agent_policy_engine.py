"""c-agent-policy-approval 1.1/1.3：工具策略矩阵 + PolicyEngine + 启动对拍。"""

from __future__ import annotations

from dataclasses import replace

from assistant import scopes
from assistant.agent_policy import (
    KNOWN_FEATURES,
    TOOL_SPECS,
    ApprovalLevel,
    BookGrants,
    PolicyContext,
    PolicyEngine,
    PolicyOutcome,
    PolicyResult,
    ToolEffect,
    ToolSpec,
    evaluate_tool_policy,
    hard_floor_tool_names,
    hash_tool_args,
    policy_context_from_snapshot,
    validate_tool_policy_matrix,
)
from assistant.agent_policy_snapshot import build_policy_snapshot, is_max_member
from assistant.tools import TOOL_REGISTRY, Tool, get_tool


def _specs() -> dict[str, ToolSpec]:
    return {spec.name: spec for spec in TOOL_SPECS}


def _ctx(
    thread: str = "ch:prose",
    *,
    tier: str = "free",
    features: set[str] | frozenset[str] | None = None,
    grants: BookGrants | str | dict | None = None,
) -> PolicyContext:
    return PolicyContext(
        user_id="u1",
        novel_id="n1",
        thread=thread,
        tier=tier,
        features=frozenset(features or ()),
        grants=grants if grants is not None else BookGrants(),
    )


def _tool_all_of(name: str) -> Tool:
    tool = get_tool(name)
    assert tool is not None
    return tool


# ── 1.1 矩阵覆盖注册表 100% ────────────────────────────────────────────────


def test_policy_matrix_covers_registry_100_percent_without_duplicates():
    registry_names = [t.name for t in TOOL_REGISTRY]
    spec_names = [s.name for s in TOOL_SPECS]
    assert len(registry_names) == len(set(registry_names)), "注册表名字不得重复"
    assert len(spec_names) == len(set(spec_names)), "策略表名字不得重复"
    assert set(spec_names) == set(registry_names), "注册表 ↔ 策略表必须双向覆盖"
    assert len(TOOL_SPECS) == len(TOOL_REGISTRY)
    assert validate_tool_policy_matrix() == []


def test_every_registered_tool_has_closed_policy_metadata():
    valid_effects = {e.value for e in ToolEffect}
    valid_outcomes = {o.value for o in PolicyOutcome}
    assert valid_outcomes == {
        "allow",
        "deny",
        "upgrade_required",
        "approval_required",
        "out_of_scope",
    }
    for spec in TOOL_SPECS:
        assert spec.effect.value in valid_effects
        assert spec.risk.value in {"low", "medium", "high"}
        assert spec.approval.value in {"never", "confirm", "hard_floor"}
        assert spec.domain, f"{spec.name} 必须有域"
        assert spec.domain <= {"shared", *scopes.known_scope_keys()}
        if spec.feature is not None:
            assert spec.feature in KNOWN_FEATURES

    for tool in TOOL_REGISTRY:
        spec = _specs()[tool.name]
        if tool.feature_key:
            assert tool.feature_key in KNOWN_FEATURES, tool.name
        if tool.kind == "write":
            assert spec.effect is ToolEffect.WRITE
            assert spec.requires_execute is True
            assert tool.requires_feature == "assistant-execute"
            assert spec.approval.value != "never"
        elif tool.kind == "card":
            assert spec.effect is ToolEffect.GENERATE
            assert spec.requires_execute is False
            assert spec.approval.value == "never"
        else:
            assert tool.kind == "read"
            assert spec.effect in {
                ToolEffect.READ,
                ToolEffect.INTERNAL,
                ToolEffect.NAVIGATE,
            }
            assert spec.requires_execute is False
            assert tool.requires_feature == ""


def test_read_feature_mapping_is_complete_and_never_free_by_kind():
    specs = _specs()
    assert specs["read_prose_checks"].feature == "human-taste"
    assert specs["kb_search_craft"].feature == "kb-official"
    # kb_read 的注册表旧 feature_key 为空，策略矩阵仍必须按 kb-official 声明。
    assert _tool_all_of("kb_read").feature_key == ""
    assert specs["kb_read"].feature == "kb-official"
    assert specs["read_genre_catalog"].feature is None
    assert specs["read_prose_checks"].effect is ToolEffect.READ
    assert specs["kb_search_craft"].effect is ToolEffect.READ
    assert specs["kb_read"].effect is ToolEffect.READ

    declared_feature_reads = {
        t.name for t in TOOL_REGISTRY if t.kind == "read" and t.feature_key
    }
    assert declared_feature_reads <= {
        name for name, spec in specs.items() if spec.feature
    }
    for name in declared_feature_reads:
        assert specs[name].feature == _tool_all_of(name).feature_key


def test_1_6_startup_matrix_read_exempt_only_assistant_execute_never_feature():
    """读类只豁免 assistant-execute；带 feature 的读工具不得声明成无 feature。"""
    specs = _specs()
    read_tools = [tool for tool in TOOL_REGISTRY if tool.kind == "read"]
    assert read_tools
    declared_read_feature = set()
    for tool in read_tools:
        spec = specs[tool.name]
        assert tool.requires_feature == "", tool.name
        assert spec.requires_execute is False, tool.name
        if tool.feature_key:
            declared_read_feature.add(tool.name)
            assert spec.feature == tool.feature_key, (
                f"{tool.name} 带 feature_key 但策略表未声明对应 feature"
            )
        if spec.feature:
            assert spec.feature in KNOWN_FEATURES
            assert (
                evaluate_tool_policy(_ctx("ch:prose"), tool.name).outcome
                is PolicyOutcome.UPGRADE_REQUIRED
            ), tool.name
    assert declared_read_feature == {
        "read_prose_checks",
        "kb_search_craft",
    }
    # kb_read 的注册表旧 feature_key 为空，策略矩阵仍必须显式声明 kb-official。
    assert specs["kb_read"].feature == "kb-official"
    assert set(specs) == {tool.name for tool in TOOL_REGISTRY}
    assert validate_tool_policy_matrix() == []
    dropped_kb_read = [
        replace(spec, feature=None) if spec.name == "kb_read" else spec
        for spec in TOOL_SPECS
    ]
    errs = validate_tool_policy_matrix(TOOL_REGISTRY, dropped_kb_read)
    assert any(
        "kb_read" in error and "不得声明成无 feature" in error for error in errs
    ), errs


# ── PolicyEngine 规范化结果矩阵 ────────────────────────────────────────────


def test_read_feature_gate_is_enforced_even_for_effect_read():
    free_prose = _ctx("ch:prose")
    d = evaluate_tool_policy(free_prose, "read_prose_checks")
    assert isinstance(d, PolicyResult)
    assert d.outcome is PolicyOutcome.UPGRADE_REQUIRED
    assert d.effect is ToolEffect.READ
    assert d.feature == "human-taste"
    assert d.missing_features == ("human-taste",)
    assert d.allowed is False

    entitled = _ctx("ch:prose", features={"human-taste"})
    assert evaluate_tool_policy(entitled, "read_prose_checks").outcome is (
        PolicyOutcome.ALLOW
    )

    for name in ("kb_search_craft", "kb_read"):
        blocked = evaluate_tool_policy(_ctx("ch:prose"), name)
        assert blocked.outcome is PolicyOutcome.UPGRADE_REQUIRED, name
        assert blocked.effect is ToolEffect.READ
        assert blocked.feature == "kb-official"
        allowed = evaluate_tool_policy(
            _ctx("ch:prose", features={"kb-official"}), name
        )
        assert allowed.outcome is PolicyOutcome.ALLOW, name

    # 没有声明 feature 的读工具仍走统一矩阵：共享读放行，但不是「kind=read 免费」。
    assert (
        evaluate_tool_policy(_ctx("set:genre"), "read_genre_catalog").outcome
        is PolicyOutcome.ALLOW
    )
    assert (
        evaluate_tool_policy(_ctx("ch:og"), "read_chapter").outcome
        is PolicyOutcome.ALLOW
    )


def test_domain_matrix_uses_thread_scope_not_blanket_shared():
    all_features = {"assistant-execute", "ai-plan", "settings-ai-fields", "human-taste"}
    vol_writer = _ctx(
        "vol",
        tier="max",
        features=all_features,
        grants=BookGrants("allow_book"),
    )
    assert (
        evaluate_tool_policy(vol_writer, "write_volume_fields").outcome
        is PolicyOutcome.ALLOW
    )
    assert (
        evaluate_tool_policy(
            _ctx("ch:og", tier="max", features=all_features, grants="allow_book"),
            "write_volume_fields",
        ).outcome
        is PolicyOutcome.OUT_OF_SCOPE
    )
    # 多域工具在声明的页签可用、未声明的页签 out_of_scope。
    consistency = _ctx("ch:settings", features={"ai-plan"})
    assert (
        evaluate_tool_policy(consistency, "check_consistency").outcome
        is PolicyOutcome.ALLOW
    )
    assert (
        evaluate_tool_policy(_ctx("ch:prose", features={"ai-plan"}), "check_consistency").outcome
        is PolicyOutcome.OUT_OF_SCOPE
    )
    assert (
        evaluate_tool_policy(_ctx("ch:actions"), "switch_tab").outcome
        is PolicyOutcome.ALLOW
    )
    assert (
        evaluate_tool_policy(_ctx("set:genre"), "switch_tab").outcome
        is PolicyOutcome.OUT_OF_SCOPE
    )


def test_empty_or_invalid_thread_is_denied_even_for_shared_read():
    all_features = {"assistant-execute", "ai-plan"}
    for thread in ("", "   ", "not-a-scope", "ch:unknown", "ch:style"):
        assert scopes.scope_key_of_thread(thread) is None, thread
        ctx = _ctx(
            thread,
            tier="max",
            features=all_features,
            grants=BookGrants("allow_book"),
        )
        d = evaluate_tool_policy(ctx, "read_chapter")
        assert d.outcome is PolicyOutcome.DENY, thread
        assert d.reason == "invalid_thread"
    assert scopes.scope_key_of_thread("set:genre") == "set:"
    assert scopes.scope_key_of_thread("ch:og:extra") == "ch:og"


def test_missing_context_ids_fail_closed():
    ctx = PolicyContext(user_id="", novel_id="n1", thread="ch:prose")
    d = evaluate_tool_policy(ctx, "read_chapter")
    assert d.outcome is PolicyOutcome.DENY
    assert d.reason == "invalid_context"
    ctx2 = PolicyContext(user_id="u1", novel_id="", thread="ch:prose")
    assert evaluate_tool_policy(ctx2, "read_chapter").outcome is PolicyOutcome.DENY


def test_unknown_tool_and_unregistered_spec_fail_closed():
    ctx = _ctx("ch:prose", features={"human-taste"})
    unknown = evaluate_tool_policy(ctx, "not_a_tool")
    assert unknown.outcome is PolicyOutcome.DENY
    assert unknown.reason == "unknown_tool"

    fake = ToolSpec("not_a_tool", "read", None, "shared", "low", "never")
    assert evaluate_tool_policy(ctx, fake).outcome is PolicyOutcome.DENY

    # 用同名但放宽策略的 ToolSpec 不能绕过策略表。
    tampered = ToolSpec(
        "read_prose_checks", "read", None, "shared", "low", "never"
    )
    mismatch = evaluate_tool_policy(_ctx("ch:prose"), tampered)
    assert mismatch.outcome is PolicyOutcome.DENY
    assert mismatch.reason == "policy_spec_mismatch"


def test_write_tool_requires_execute_then_business_feature_then_approval():
    spec = _specs()["write_volume_fields"]
    assert spec.required_features() == ("assistant-execute", "ai-plan")

    no_features = evaluate_tool_policy(_ctx("vol"), "write_volume_fields")
    assert no_features.outcome is PolicyOutcome.UPGRADE_REQUIRED
    assert no_features.missing_features == ("assistant-execute", "ai-plan")
    assert no_features.feature == "assistant-execute"

    # 执行键在手、业务 feature 缺失：仍然升级，不进审批。
    only_execute = evaluate_tool_policy(
        _ctx("vol", features={"assistant-execute"}), "write_volume_fields"
    )
    assert only_execute.outcome is PolicyOutcome.UPGRADE_REQUIRED
    assert only_execute.missing_features == ("ai-plan",)

    both = {"assistant-execute", "ai-plan"}
    default_grant = evaluate_tool_policy(
        _ctx("vol", features=both), "write_volume_fields"
    )
    assert default_grant.outcome is PolicyOutcome.APPROVAL_REQUIRED
    assert default_grant.human_only is False

    # 非 MAX 即使书级 grants=allow_book 也不能自动放行。
    non_max = evaluate_tool_policy(
        _ctx("vol", tier="pro", features=both, grants=BookGrants("allow_book")),
        "write_volume_fields",
    )
    assert non_max.outcome is PolicyOutcome.APPROVAL_REQUIRED

    auto = evaluate_tool_policy(
        _ctx("vol", tier="max", features=both, grants=BookGrants("allow_book")),
        "write_volume_fields",
    )
    assert auto.outcome is PolicyOutcome.ALLOW
    assert auto.reason == "allowed_by_book_grant"

    # 存量 allow_all 读取语义＝allow_book，仍要求 MAX。
    legacy_ok = evaluate_tool_policy(
        _ctx("vol", tier="max", features=both, grants=BookGrants("allow_all")),
        "write_volume_fields",
    )
    assert legacy_ok.outcome is PolicyOutcome.ALLOW
    legacy_non_max = evaluate_tool_policy(
        _ctx("vol", tier="pro", features=both, grants=BookGrants("allow_all")),
        "write_volume_fields",
    )
    assert legacy_non_max.outcome is PolicyOutcome.APPROVAL_REQUIRED
    # 未知档位/未知 grants 回落最严格：不自动放行。
    assert (
        evaluate_tool_policy(
            _ctx("vol", tier="max", features=both, grants="yolo_mode"),
            "write_volume_fields",
        ).outcome
        is PolicyOutcome.APPROVAL_REQUIRED
    )
    # feature 校验先于授权梯度：无权限时即使 allow_book+MAX 也升级。
    assert (
        evaluate_tool_policy(
            _ctx("vol", tier="max", features=set(), grants="allow_book"),
            "write_volume_fields",
        ).outcome
        is PolicyOutcome.UPGRADE_REQUIRED
    )


def test_field_write_requires_execute_without_business_feature():
    spec = _specs()["write_chapter_fields"]
    assert spec.feature is None
    assert spec.required_features() == ("assistant-execute",)
    blocked = evaluate_tool_policy(_ctx("ch:og"), "write_chapter_fields")
    assert blocked.outcome is PolicyOutcome.UPGRADE_REQUIRED
    assert blocked.missing_features == ("assistant-execute",)
    allowed = evaluate_tool_policy(
        _ctx("ch:og", features={"assistant-execute"}), "write_chapter_fields"
    )
    assert allowed.outcome is PolicyOutcome.APPROVAL_REQUIRED


def test_allow_book_only_for_active_max_or_lifetime_members():
    features = {"assistant-execute"}
    for tier in ("max", "lifetime"):
        d = evaluate_tool_policy(
            _ctx("ch:prose", tier=tier, features=features, grants="allow_book"),
            "confirm_chapter",
        )
        assert d.outcome is PolicyOutcome.ALLOW, tier
    for tier in ("free", "standard", "pro", "trial", "yearly", "monthly"):
        d = evaluate_tool_policy(
            _ctx(
                "ch:prose",
                tier=tier,
                features=features,
                grants="allow_book",
            ),
            "confirm_chapter",
        )
        assert d.outcome is PolicyOutcome.APPROVAL_REQUIRED, tier
    assert is_max_member({"is_member": True, "tier": "max"}) is True
    assert is_max_member({"is_member": True, "tier": "lifetime"}) is True
    assert is_max_member({"is_member": False, "tier": "max"}) is False
    assert is_max_member({"is_member": True, "tier": "yearly"}) is False
    assert is_max_member({"is_member": True, "tier": "pro"}) is False


def test_hard_floor_and_human_only_cannot_be_auto_allowed():
    hard_floor = ToolSpec(
        "delete_book",
        "write",
        None,
        "shared",
        "high",
        "hard_floor",
        human_only=True,
        requires_execute=True,
    )
    engine = PolicyEngine([hard_floor])
    for tier in ("pro", "max"):
        for grants in ("confirm_each", "allow_book", "allow_all"):
            ctx = _ctx(
                "ch:prose",
                tier=tier,
                features={"assistant-execute"},
                grants=grants,
            )
            d = engine.evaluate(ctx, "delete_book")
            assert d.outcome is PolicyOutcome.APPROVAL_REQUIRED
            assert d.human_only is True
            assert d.reason == "hard_floor"
            assert d.allowed is False
    # 不经自定义引擎时，表外 ToolSpec 仍被默认引擎拒绝（防绕表）。
    assert (
        evaluate_tool_policy(
            _ctx("ch:prose", tier="max", features={"assistant-execute"}),
            hard_floor,
        ).outcome
        is PolicyOutcome.DENY
    )


def test_write_tools_without_runtime_effect_adapter_are_hard_floor():
    """2.5：无同事务 effect/undo adapter 的 write 工具必须 hard_floor/human_only。"""
    from assistant.agent_loop_executor import _RUNTIME_EFFECT_WRITE_TOOLS

    write_tools = {tool.name for tool in TOOL_REGISTRY if tool.kind == "write"}
    without_effect = write_tools - _RUNTIME_EFFECT_WRITE_TOOLS
    assert without_effect == {
        "archive_chapter",
        "add_volume",
        "add_chapter",
    }
    assert set(hard_floor_tool_names()) == without_effect
    for name in without_effect:
        spec = _specs()[name]
        assert spec.approval is ApprovalLevel.HARD_FLOOR, name
        assert spec.human_only is True, name
    ctx = PolicyContext(
        user_id="u1",
        novel_id="n1",
        thread="ch:prose",
        tier="max",
        features=frozenset(KNOWN_FEATURES),
        grants=BookGrants("allow_book"),
    )
    for name in without_effect:
        decision = evaluate_tool_policy(ctx, name)
        assert decision.outcome is PolicyOutcome.APPROVAL_REQUIRED, name
        assert decision.human_only is True, name
        assert decision.reason == "hard_floor", name


def test_future_hard_floor_tool_without_handler_is_rejected_by_startup_matrix():
    from assistant.agent_policy import hard_floor_tool_names

    floor_spec = replace(
        _specs()["write_volume_fields"], approval="hard_floor", human_only=True
    )
    tools = [
        replace(tool, fn=None) if tool.name == "write_volume_fields" else tool
        for tool in TOOL_REGISTRY
    ]
    specs = [
        floor_spec if spec.name == "write_volume_fields" else spec
        for spec in TOOL_SPECS
    ]
    errs = validate_tool_policy_matrix(tools, specs)
    assert any("write_volume_fields" in e and "handler" in e for e in errs), errs
    assert hard_floor_tool_names([floor_spec]) == {"write_volume_fields"}


def test_args_are_part_of_decision_fingerprint_and_order_insensitive():
    ctx = _ctx("ch:prose", features={"human-taste"})
    a = evaluate_tool_policy(ctx, "read_prose_checks", {"chapter_ref": "vol-1-ch-2"})
    b = evaluate_tool_policy(ctx, "read_prose_checks", {"chapter_ref": "vol-1-ch-2"})
    assert a.args_hash == b.args_hash == hash_tool_args({"chapter_ref": "vol-1-ch-2"})
    c = evaluate_tool_policy(ctx, "read_prose_checks", {"chapter_ref": "vol-1-ch-3"})
    assert c.args_hash != a.args_hash
    assert a.outcome is c.outcome is PolicyOutcome.ALLOW
    assert hash_tool_args({"b": 2, "a": 1}) == hash_tool_args({"a": 1, "b": 2})
    assert hash_tool_args({"x": object()}) == ""


def test_policy_spec_hash_changes_when_policy_metadata_changes():
    spec = _specs()["write_volume_fields"]
    assert spec.tool_policy_hash == _specs()["write_volume_fields"].tool_policy_hash
    harder = replace(spec, risk="high", human_only=False)
    assert harder.tool_policy_hash == spec.tool_policy_hash
    changed = replace(spec, approval="hard_floor", human_only=True)
    assert changed.tool_policy_hash != spec.tool_policy_hash


# ── 1.3 启动双向对拍：错误配置 fail loud ──────────────────────────────────


def test_validation_reports_missing_and_out_of_table_tools():
    missing = validate_tool_policy_matrix(
        TOOL_REGISTRY, [s for s in TOOL_SPECS if s.name != "read_progress"]
    )
    assert any("read_progress" in e and "缺少声明" in e for e in missing), missing

    ghost = ToolSpec("ghost_tool", "read", None, "shared", "low", "never")
    extra = validate_tool_policy_matrix(TOOL_REGISTRY, [*TOOL_SPECS, ghost])
    assert any("ghost_tool" in e and "注册表外" in e for e in extra), extra

    ghost_tool = Tool(name="ghost_tool", kind="read", description="ghost", fn=object())
    undeclared = validate_tool_policy_matrix(
        [*TOOL_REGISTRY, ghost_tool], TOOL_SPECS
    )
    assert any("ghost_tool" in e and "缺少声明" in e for e in undeclared), undeclared


def test_validation_reports_duplicate_registry_and_policy_conflicts():
    dup_spec = validate_tool_policy_matrix(
        TOOL_REGISTRY, [*TOOL_SPECS, TOOL_SPECS[0]]
    )
    assert any("策略表重复声明" in e and "read_chapter" in e for e in dup_spec), dup_spec

    dup_reg = validate_tool_policy_matrix(
        [*TOOL_REGISTRY, TOOL_REGISTRY[0]], TOOL_SPECS
    )
    assert any("工具注册表重复声明" in e and "read_chapter" in e for e in dup_reg), dup_reg

    # dict 的键与 spec.name 不一致也算冲突。
    bad_mapping = {s.name: s for s in TOOL_SPECS}
    bad_mapping["read_chapter"] = _specs()["read_progress"]
    conflicts = validate_tool_policy_matrix(TOOL_REGISTRY, bad_mapping)
    assert any("键名" in e and "ToolSpec.name" in e for e in conflicts), conflicts


def test_validation_rejects_feature_and_execute_drift():
    dropped = replace(
        _specs()["read_prose_checks"], feature=None
    )
    specs = [dropped if s.name == "read_prose_checks" else s for s in TOOL_SPECS]
    errs = validate_tool_policy_matrix(TOOL_REGISTRY, specs)
    assert any("read_prose_checks" in e and "feature" in e for e in errs), errs

    unknown_feature = replace(_specs()["read_chapter"], feature="not-a-feature")
    specs = [
        unknown_feature if s.name == "read_chapter" else s for s in TOOL_SPECS
    ]
    errs = validate_tool_policy_matrix(TOOL_REGISTRY, specs)
    assert any("not-a-feature" in e and "不存在" in e for e in errs), errs

    no_execute = replace(
        _specs()["write_volume_fields"], requires_execute=False
    )
    specs = [
        no_execute if s.name == "write_volume_fields" else s for s in TOOL_SPECS
    ]
    errs = validate_tool_policy_matrix(TOOL_REGISTRY, specs)
    assert any("write_volume_fields" in e and "assistant-execute" in e for e in errs), errs

    # 读类不得声明执行键：策略侧与注册表对拍能发现。
    bad_execute_read = replace(
        _specs()["read_chapter"], requires_execute=True
    )
    specs = [
        bad_execute_read if s.name == "read_chapter" else s for s in TOOL_SPECS
    ]
    errs = validate_tool_policy_matrix(TOOL_REGISTRY, specs)
    assert any("read_chapter" in e and "assistant-execute" in e for e in errs), errs


def test_validation_rejects_domain_drift_and_missing_handler():
    bad_domain = replace(_specs()["write_volume_fields"], domain=("ch:og",))
    specs = [
        bad_domain if s.name == "write_volume_fields" else s for s in TOOL_SPECS
    ]
    errs = validate_tool_policy_matrix(TOOL_REGISTRY, specs)
    assert any("write_volume_fields" in e and "页签域" in e for e in errs), errs

    empty_domain = replace(_specs()["read_chapter"], domain=())
    specs = [
        empty_domain if s.name == "read_chapter" else s for s in TOOL_SPECS
    ]
    errs = validate_tool_policy_matrix(TOOL_REGISTRY, specs)
    assert any("read_chapter" in e and "domain 为空" in e for e in errs), errs

    bad_unknown_domain = replace(
        _specs()["read_chapter"], domain=("ch:og", "nope:")
    )
    specs = [
        bad_unknown_domain if s.name == "read_chapter" else s for s in TOOL_SPECS
    ]
    errs = validate_tool_policy_matrix(TOOL_REGISTRY, specs)
    assert any("nope:" in e and "不存在的域" in e for e in errs), errs

    no_handler = [
        replace(tool, fn=None) if tool.name == "read_chapter" else tool
        for tool in TOOL_REGISTRY
    ]
    errs = validate_tool_policy_matrix(no_handler, TOOL_SPECS)
    assert any("read_chapter" in e and "handler" in e for e in errs), errs


def test_validation_fails_loud_when_empty_thread_resolves_to_a_scope(monkeypatch):
    assert validate_tool_policy_matrix() == []
    original = scopes.scope_key_of_thread

    def _leaky(thread: str):
        if not str(thread or "").strip():
            return "shared"
        return original(thread)

    monkeypatch.setattr(scopes, "scope_key_of_thread", _leaky)
    errs = validate_tool_policy_matrix()
    assert any("空 thread" in e for e in errs), errs


def test_validation_accepts_injected_consistent_subset():
    # 正例注入：校验器按传入清单对拍，不硬编码完整注册表。
    tool = _tool_all_of("write_chapter_fields")
    spec = _specs()["write_chapter_fields"]
    assert validate_tool_policy_matrix([tool], [spec]) == []


# ── 1.2 run 快照 → PolicyContext 的 fail-closed 形状 ───────────────────────


def test_policy_context_from_snapshot_missing_or_malformed_fields_fail_closed():
    ctx = policy_context_from_snapshot(
        user_id="u1", novel_id="n1", thread="ch:prose", snapshot=None
    )
    assert ctx.tier == "free"
    assert ctx.features == frozenset()
    assert evaluate_tool_policy(ctx, "kb_read").outcome is (
        PolicyOutcome.UPGRADE_REQUIRED
    )

    malformed = policy_context_from_snapshot(
        user_id="u1",
        novel_id="n1",
        thread="ch:prose",
        snapshot={"tier": "max", "is_member": True, "features": "kb-official"},
    )
    assert malformed.features == frozenset(), "features 非集合形状必须 fail-closed"
    assert (
        evaluate_tool_policy(malformed, "kb_search_craft").outcome
        is PolicyOutcome.UPGRADE_REQUIRED
    )

    missing_member = policy_context_from_snapshot(
        user_id="u1",
        novel_id="n1",
        thread="ch:prose",
        snapshot={
            "tier": "max",
            "features": ["assistant-execute"],
            "grants": {"tier": "allow_book"},
        },
    )
    assert missing_member.tier == "free"
    assert missing_member.features == frozenset()
    assert (
        evaluate_tool_policy(missing_member, "confirm_chapter").outcome
        is PolicyOutcome.UPGRADE_REQUIRED
    )


def test_policy_context_from_snapshot_non_member_cannot_keep_max_or_features():
    ctx = policy_context_from_snapshot(
        user_id="u1",
        novel_id="n1",
        thread="ch:prose",
        snapshot={
            "tier": "max",
            "is_member": False,
            "features": ["assistant-execute", "human-taste"],
            "grants": {"tier": "allow_book"},
        },
    )
    assert ctx.tier == "free"
    assert ctx.features == frozenset()
    d = evaluate_tool_policy(ctx, "confirm_chapter")
    assert d.outcome is PolicyOutcome.UPGRADE_REQUIRED
    assert d.missing_features == ("assistant-execute",)


def test_build_policy_snapshot_normalizes_grants_and_non_member_entitlement():
    snapshot = build_policy_snapshot(
        permission={
            "tier": "max",
            "is_member": False,
            "entitlement": {
                "features": ["assistant-execute"],
                "limits": {"max_projects": None},
            },
        },
        grant_tier="allow_all",
    )
    assert snapshot["version"] == 1
    assert snapshot["tier"] == "free"
    assert snapshot["is_member"] is False
    assert snapshot["features"] == []
    assert snapshot["grants"] == {"tier": "allow_book"}

    snapshot = build_policy_snapshot(
        permission={
            "tier": "max",
            "is_member": True,
            "entitlement": {
                "features": ["human-taste", "assistant-execute"],
                "limits": {"max_projects": None},
            },
        },
        grant_tier="bogus",
    )
    assert snapshot["tier"] == "max"
    assert snapshot["features"] == ["assistant-execute", "human-taste"]
    assert snapshot["grants"] == {"tier": "confirm_each"}
