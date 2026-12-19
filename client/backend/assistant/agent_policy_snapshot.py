"""run 启动时的策略快照捕获（c-agent-policy-approval 1.2 接线）。

快照来源（仅此一处读实时来源，写进 ``agent_runs.policy_snapshot_json``）：

* 用户档位与 feature 权益：``auth_local.service.check_permission()``（本地账号
  的权益快照/目录/档位兜底，与旧门控同一判定层）；非会员一律落成 free/空
  features，过期或注销中不自动放行；
* 书级 grants：``agent_book_grants``（``agent_scope_service.get_book_grant``），
  缺行默认 confirm_each，旧 allow_all 规范化读作 allow_book。

executor 只从 claim 时的 run snapshot 构造 PolicyContext，不再次读这里的实时
来源——运行中切档/切授权只影响后续 run。
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from assistant.agent_policy import GRANT_CONFIRM_EACH, MAX_TIERS, PolicyContext

logger = logging.getLogger(__name__)

POLICY_SNAPSHOT_VERSION = 1


def is_max_member(permission: Mapping[str, Any] | None = None) -> bool:
    """当前有效会员是否为 MAX（仅 author 的 allow_book 档位变更/自动放行需要）。

    与旧 router ``_is_max_member`` 同口径：必须同时 is_member 且 tier 属于
    max/lifetime；过期/注销中的旧 MAX 不算。判定层异常按非 MAX 处理。
    """
    if permission is None:
        try:
            from auth_local import service as auth_service

            permission = auth_service.check_permission()
        except Exception:  # noqa: BLE001 - 判定不可用：不允许更高授权
            return False
    if not isinstance(permission, Mapping):
        return False
    tier = str(permission.get("tier") or "").strip()
    return bool(permission.get("is_member", False)) and tier in MAX_TIERS


def _effective_features(permission: Mapping[str, Any]) -> frozenset[str]:
    """从 check_permission() 结果解析该 run 的有效 feature 集合。

    权益快照完整时以快照 features 为准（与旧 ``_require_member_and_tier`` 的
    快照单源一致）；没有快照/不完整时退 ``standard_fallback_for(tier)``
    （check_permission 在目录兜底分支已合成 entitlement，此处覆盖老服务端
    的档位兜底分支）。任何异常都返回空集（fail-closed）。
    """
    if not permission.get("is_member", False):
        return frozenset()
    entitlement = permission.get("entitlement")
    if isinstance(entitlement, Mapping) and isinstance(
        entitlement.get("features"), list
    ):
        return frozenset(
            str(item).strip()
            for item in entitlement["features"]
            if isinstance(item, str) and item.strip()
        )
    try:
        from auth_local import service as auth_service

        fallback = auth_service.standard_fallback_for(
            str(permission.get("tier") or "none")
        )
    except Exception:  # noqa: BLE001 - 判定层不可用时 fail-closed
        return frozenset()
    raw = fallback.get("features") if isinstance(fallback, Mapping) else None
    if not isinstance(raw, list):
        return frozenset()
    return frozenset(
        str(item).strip() for item in raw if isinstance(item, str) and item.strip()
    )


def build_policy_snapshot(
    *,
    permission: Mapping[str, Any] | None,
    grant_tier: str | None,
    captured_at: datetime | None = None,
) -> dict[str, Any]:
    """纯函数：把权限结果 + 书级 grant 变成可 JSON 化的 run 快照。"""
    perm = permission if isinstance(permission, Mapping) else {}
    is_member = bool(perm.get("is_member", False))
    raw_tier = str(perm.get("tier") or "free").strip() or "free"
    # 非会员/过期的 raw tier 可能仍留 max：快照只写有效档位，不给 allow_book
    # 的「仅 MAX 成员」与 feature 门禁留可绕空间。
    effective_tier = raw_tier if is_member else "free"
    features = _effective_features(perm) if is_member else frozenset()

    tier = str(grant_tier or GRANT_CONFIRM_EACH).strip() or GRANT_CONFIRM_EACH
    if tier == "allow_all":
        tier = "allow_book"
    if tier not in ("confirm_each", "allow_book"):
        tier = GRANT_CONFIRM_EACH
    ts = captured_at or datetime.now(UTC)
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=UTC)
    return {
        "version": POLICY_SNAPSHOT_VERSION,
        "tier": effective_tier,
        "is_member": is_member,
        "features": sorted(features),
        "grants": {"tier": tier},
        "captured_at": ts.isoformat(),
    }


async def capture_policy_snapshot(
    db: AsyncSession,
    *,
    user_id: str,
    novel_id: str,
    now: datetime | None = None,
    permission: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """在 run 创建事务里捕获快照（queue.schedule_next_for_thread 调用）。"""
    from assistant import agent_scope_service as scope_service

    grant = await scope_service.get_book_grant(
        db, user_id=user_id, novel_id=novel_id
    )
    raw_tier = (
        grant.tier if grant is not None else scope_service.GRANT_TIER_CONFIRM_EACH
    )
    try:
        grant_tier = scope_service.normalize_grant_tier(raw_tier)
    except (TypeError, ValueError):
        # 历史脏值不得扩大授权：回落最严格的 confirm_each。
        grant_tier = scope_service.GRANT_TIER_CONFIRM_EACH

    if permission is None:
        try:
            from auth_local import service as auth_service

            permission = auth_service.check_permission()
        except Exception:  # noqa: BLE001 - 判定层不可用：fail-closed 落空权益
            logger.warning(
                "agent_policy_snapshot_permission_unavailable; fail closed",
                exc_info=False,
            )
            permission = {"tier": "free", "is_member": False}
    return build_policy_snapshot(
        permission=permission, grant_tier=grant_tier, captured_at=now
    )


def policy_context_for_run(
    *,
    user_id: str,
    novel_id: str,
    thread: str,
    run_id: str,
    snapshot: Mapping[str, Any] | None,
) -> PolicyContext:
    """executor 侧便捷入口（避免重复记住 snapshot key 约定）。"""
    from assistant.agent_policy import policy_context_from_snapshot

    return policy_context_from_snapshot(
        user_id=user_id,
        novel_id=novel_id,
        thread=thread,
        run_id=run_id,
        snapshot=snapshot,
    )


__all__ = [
    "POLICY_SNAPSHOT_VERSION",
    "build_policy_snapshot",
    "capture_policy_snapshot",
    "is_max_member",
    "policy_context_for_run",
]
