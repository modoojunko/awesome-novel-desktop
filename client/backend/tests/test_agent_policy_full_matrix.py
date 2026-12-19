"""c-agent-policy-approval 4.1：PolicyEngine 全矩阵自动化测试。

矩阵维度：注册表每个工具 × 用户档位 × feature 权益态 × 页签域（合法/域外）
× 书级授权档位（含 legacy allow_all / 非法值）× 期望 approval 结果。
纯函数评估，不触网/不落库。
"""

from __future__ import annotations

from collections import Counter

from assistant import scopes
from assistant.agent_policy import (
    KNOWN_FEATURES,
    MAX_TIERS,
    TOOL_SPECS,
    ApprovalLevel,
    BookGrants,
    PolicyContext,
    PolicyOutcome,
    ToolEffect,
    evaluate_tool_policy,
    tier_required_for_feature,
)
from assistant.tools import TOOL_REGISTRY

TIERS = ("none", "free", "standard", "pro", "trial", "max", "lifetime", "yearly")
GRANTS = ("confirm_each", "allow_book", "allow_all", "bogus")


def _thread_for_scope(scope_key: str) -> str:
    return "set:genre" if scope_key == "set:" else scope_key


def _domain_variants(spec):
    if "shared" in spec.domain:
        variants = [("ch:prose", "in")]
    else:
        valid_key = min(spec.domain)
        invalid_key = next(
            (key for key in scopes.known_scope_keys() if key not in spec.domain),
            None,
        )
        variants = [(_thread_for_scope(valid_key), "in")]
        if invalid_key is not None:
            variants.append((_thread_for_scope(invalid_key), "out"))
    # 空 thread 是独立 fail-closed 维度：任何工具都不得落到共享全量。
    variants.append(("", "invalid_thread"))
    return variants


def _feature_variants(spec):
    variants = {
        "none": frozenset(),
        "execute_only": frozenset({"assistant-execute"}),
        "required": frozenset(spec.required_features()),
        "all": frozenset(KNOWN_FEATURES),
    }
    if spec.requires_execute and spec.feature:
        variants["business_only"] = frozenset({spec.feature})
    return list(variants.items())


def _expected_outcome(
    spec,
    *,
    features: frozenset[str],
    scope_state: str,
    grant_tier: str,
    tier: str,
) -> PolicyOutcome:
    if scope_state == "invalid_thread":
        return PolicyOutcome.DENY
    if scope_state == "out":
        return PolicyOutcome.OUT_OF_SCOPE
    required = spec.required_features()
    if any(feature not in features for feature in required):
        return PolicyOutcome.UPGRADE_REQUIRED
    if spec.human_only or spec.approval is ApprovalLevel.HARD_FLOOR:
        return PolicyOutcome.APPROVAL_REQUIRED
    if spec.approval is ApprovalLevel.CONFIRM:
        effective_grant = (
            "allow_book"
            if grant_tier in ("allow_book", "allow_all")
            else "confirm_each"
        )
        if effective_grant == "allow_book" and tier in MAX_TIERS:
            return PolicyOutcome.ALLOW
        return PolicyOutcome.APPROVAL_REQUIRED
    if spec.effect is ToolEffect.WRITE:
        return PolicyOutcome.DENY
    return PolicyOutcome.ALLOW


def test_policy_engine_full_matrix_every_tool_tier_feature_domain_grant():
    seen_tools: set[str] = set()
    outcomes: Counter = Counter()
    matrix_cases = 0

    for spec in TOOL_SPECS:
        seen_tools.add(spec.name)
        feature_variants = _feature_variants(spec)
        domain_variants = _domain_variants(spec)
        for tier in TIERS:
            for feature_name, features in feature_variants:
                for thread, scope_state in domain_variants:
                    for grant_tier in GRANTS:
                        matrix_cases += 1
                        ctx = PolicyContext(
                            user_id="u-matrix",
                            novel_id="n-matrix",
                            thread=thread,
                            tier=tier,
                            features=features,
                            grants=BookGrants(grant_tier),
                            run_id="run-matrix",
                        )
                        decision = evaluate_tool_policy(ctx, spec.name)
                        expected = _expected_outcome(
                            spec,
                            features=features,
                            scope_state=scope_state,
                            grant_tier=grant_tier,
                            tier=tier,
                        )
                        label = (
                            spec.name,
                            tier,
                            feature_name,
                            thread,
                            grant_tier,
                        )
                        assert decision.outcome is expected, label
                        assert decision.tool == spec.name
                        assert decision.effect is spec.effect
                        assert decision.approval is spec.approval
                        assert decision.allowed is (expected is PolicyOutcome.ALLOW)
                        outcomes[decision.outcome] += 1

                        if expected is PolicyOutcome.UPGRADE_REQUIRED:
                            missing = tuple(
                                feature
                                for feature in spec.required_features()
                                if feature not in features
                            )
                            assert decision.missing_features == missing, label
                            assert decision.feature == missing[0], label
                            assert decision.tier_required == (
                                tier_required_for_feature(missing[0])
                            ), label
                            assert decision.reason == "missing_feature", label
                        elif expected is PolicyOutcome.DENY:
                            assert decision.reason == "invalid_thread", label
                        elif expected is PolicyOutcome.OUT_OF_SCOPE:
                            assert decision.reason == "out_of_scope", label
                        elif expected is PolicyOutcome.APPROVAL_REQUIRED:
                            if spec.human_only or (
                                spec.approval is ApprovalLevel.HARD_FLOOR
                            ):
                                assert decision.human_only is True, label
                                assert decision.reason == "hard_floor", label
                            else:
                                assert decision.human_only is False, label
                                assert decision.reason == (
                                    "confirmation_required"
                                ), label
                        elif expected is PolicyOutcome.ALLOW:
                            if spec.approval is ApprovalLevel.CONFIRM:
                                assert (
                                    decision.reason == "allowed_by_book_grant"
                                ), label
                            else:
                                assert decision.reason == "allowed", label

    assert seen_tools == {tool.name for tool in TOOL_REGISTRY}
    assert seen_tools == {spec.name for spec in TOOL_SPECS}
    assert matrix_cases > 10_000
    assert outcomes[PolicyOutcome.ALLOW] > 0
    assert outcomes[PolicyOutcome.APPROVAL_REQUIRED] > 0
    assert outcomes[PolicyOutcome.UPGRADE_REQUIRED] > 0
    assert outcomes[PolicyOutcome.OUT_OF_SCOPE] > 0
    assert outcomes[PolicyOutcome.DENY] > 0


def test_full_matrix_hard_floor_writes_never_auto_allow_under_allow_book():
    hard_floor_names = {
        spec.name
        for spec in TOOL_SPECS
        if spec.human_only or spec.approval is ApprovalLevel.HARD_FLOOR
    }
    assert hard_floor_names == {
        "archive_chapter",
        "add_volume",
        "add_chapter",
    }
    features = frozenset(KNOWN_FEATURES)
    for name in hard_floor_names:
        for tier in ("max", "lifetime"):
            for grant in ("allow_book", "allow_all"):
                decision = evaluate_tool_policy(
                    PolicyContext(
                        user_id="u-hardfloor",
                        novel_id="n-hardfloor",
                        thread="ch:prose",
                        tier=tier,
                        features=features,
                        grants=BookGrants(grant),
                    ),
                    name,
                )
                assert decision.outcome is PolicyOutcome.APPROVAL_REQUIRED, (
                    name,
                    tier,
                    grant,
                )
                assert decision.human_only is True, (name, tier, grant)
                assert decision.reason == "hard_floor", (name, tier, grant)
