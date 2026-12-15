"""c-agent-runtime-sqlite 1.8：跨线程 scope 状态的少量写入原语。

本模块补齐 1.3~1.7 已实现服务之外、storage spec 明确要求的 user/book scope
事件通道：

- ``grants.changed``：书级授权档位（``agent_book_grants``）。
- ``user.profile_paused_changed`` / ``user.profile_cleared``：作家画像开关与清空。

线程当前会话指针的事件由 :func:`assistant.agent_repository.switch_current_session`
在同一事务写入；队列、交互、fence、账号、审批事件分别由既有服务写入。

风格与 repository 一致：只 ``flush``，**绝不 commit**，调用方用同一个
``AsyncSession`` 提交，确保状态与 scope 事件同事务。幂等性：状态没有实际
变化时不追加事件（重复命令/重放不重复写）。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from assistant import agent_repository as repo
from models.agent_runtime import AgentBookGrant
from models.assistant import WriterProfile
from models.project import Novel

# ── scope 事件类型（storage / client-sync spec 规定）──────────────────

EVENT_BOOK_GRANTS_CHANGED = "grants.changed"
EVENT_USER_PROFILE_PAUSED_CHANGED = "user.profile_paused_changed"
EVENT_USER_PROFILE_CLEARED = "user.profile_cleared"

GRANT_TIER_CONFIRM_EACH = "confirm_each"
GRANT_TIER_ALLOW_BOOK = "allow_book"
GRANT_TIERS = (GRANT_TIER_CONFIRM_EACH, GRANT_TIER_ALLOW_BOOK)
#: 存量 ``allow_all`` SHALL 按 ``allow_book`` 读取语义处理（不再扩大授权）。
_LEGACY_GRANT_ALIASES = {"allow_all": GRANT_TIER_ALLOW_BOOK}


class ScopeServiceError(repo.AgentRepositoryError):
    """scope 写入原语的基础异常。"""


class ScopeTargetNotVisibleError(repo.AgentNotFoundError):
    """书不存在或不属于该用户（不区分两种情形，避免泄漏存在性）。"""


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _profile_now() -> str:
    # UTC naive 微秒格式（与 assistant.profile._now 同源；3.3 统一 UTC）。
    return datetime.now(UTC).replace(tzinfo=None).strftime("%Y-%m-%d %H:%M:%S.%f")


def _utc_naive_now(value: datetime | None) -> datetime:
    if value is None:
        return _utcnow()
    if value.tzinfo is not None:
        return value.astimezone(UTC).replace(tzinfo=None)
    return value


def _check_id(name: str, value: Any, max_len: int) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{name} 必填")
    if len(value) > max_len:
        raise ValueError(f"{name} 超过 {max_len} 字符")
    return value


def normalize_grant_tier(tier: Any) -> str:
    """规范化书级授权档位；仅保留当前两档，旧 allow_all 兼容映射为 allow_book。"""
    if not isinstance(tier, str):
        raise TypeError("授权档位必须是字符串")
    normalized = _LEGACY_GRANT_ALIASES.get(tier, tier)
    if normalized not in GRANT_TIERS:
        raise ValueError(f"未知授权档位: {tier!r}")
    return normalized


async def require_owned_book(
    db: AsyncSession, *, user_id: str, novel_id: str
) -> Novel:
    """按 novels 归属校验 user/book；不存在或跨用户统一抛不可见错误。"""
    _check_id("user_id", user_id, 64)
    _check_id("novel_id", novel_id, 36)
    row = await db.scalar(
        select(Novel).where(Novel.id == novel_id, Novel.user_id == user_id)
    )
    if row is None:
        raise ScopeTargetNotVisibleError("目标不可见或不存在")
    return row


async def get_book_grant(
    db: AsyncSession, *, user_id: str, novel_id: str
) -> AgentBookGrant | None:
    """读取书级授权行（不创建默认行；读取语义见 snapshot 的 grants 投影）。"""
    _check_id("user_id", user_id, 64)
    _check_id("novel_id", novel_id, 36)
    return await db.get(AgentBookGrant, (user_id, novel_id))


async def set_book_grant(
    db: AsyncSession,
    *,
    user_id: str,
    novel_id: str,
    tier: str,
    now: datetime | None = None,
) -> AgentBookGrant:
    """设置书级授权档位；状态变化与 ``grants.changed`` 同事务、幂等。

    默认档位（无行 / ``confirm_each``）语义等价；从默认切到默认不追加事件。
    不授权具体操作、不重写 run 的快照——这里只有书级档位事实。
    """
    normalized = normalize_grant_tier(tier)
    await require_owned_book(db, user_id=user_id, novel_id=novel_id)
    row = await get_book_grant(db, user_id=user_id, novel_id=novel_id)
    previous = row.tier if row is not None else GRANT_TIER_CONFIRM_EACH
    # 旧 allow_all 读作 allow_book；事件里给出规范化后的值。
    previous_normalized = _LEGACY_GRANT_ALIASES.get(previous, previous)
    ts = now or _utcnow()
    if row is None:
        row = AgentBookGrant(
            user_id=user_id,
            novel_id=novel_id,
            tier=normalized,
            updated_at=ts,
        )
        db.add(row)
        await db.flush()
    elif previous_normalized != normalized or previous != normalized:
        row.tier = normalized
        row.updated_at = ts
        await db.flush()
    if previous != normalized:
        await repo.append_scope_event(
            db,
            scope_type="book",
            scope_id=novel_id,
            event_type=EVENT_BOOK_GRANTS_CHANGED,
            payload_json={
                "action": "changed",
                "user_id": user_id,
                "novel_id": novel_id,
                "tier": normalized,
                "previous_tier": previous,
            },
        )
    return row


async def set_profile_paused(
    db: AsyncSession, *, user_id: str, paused: bool
) -> bool:
    """设置作家画像暂停开关并写 user scope 事件；返回是否真实变化。

    该开关只作用于画像（账号级、跨书），不写画像内容。无行时创建默认空画像。
    """
    _check_id("user_id", user_id, 64)
    if not isinstance(paused, bool):
        raise TypeError("paused 必须是 bool")
    row = await db.scalar(
        select(WriterProfile).where(WriterProfile.user_id == user_id)
    )
    if row is None:
        row = WriterProfile(
            user_id=user_id,
            sections_json="{}",
            paused=False,
            updated_at=_profile_now(),
        )
        db.add(row)
        await db.flush()
    previous = bool(row.paused)
    if previous == paused:
        return False
    row.paused = paused
    row.updated_at = _profile_now()
    await db.flush()
    await repo.append_scope_event(
        db,
        scope_type="user",
        scope_id=user_id,
        event_type=EVENT_USER_PROFILE_PAUSED_CHANGED,
        payload_json={
            "action": "paused" if paused else "resumed",
            "paused": paused,
            "previous_paused": previous,
        },
    )
    return True


def _sections_has_content(sections_json: str | None) -> bool:
    text = sections_json or "{}"
    try:
        parsed = json.loads(text)
    except (TypeError, ValueError):
        return bool(text.strip() and text.strip() != "{}")
    return bool(parsed)


async def _cancel_profile_summary_jobs(
    db: AsyncSession, *, user_id: str, now: datetime
) -> None:
    """画像清空时撤销该 user 的 pending/running 总结 job（旧任务不复活）。"""
    from assistant.profile import (
        SUMMARY_JOB_STATUS_CANCELLED,
        SUMMARY_JOB_STATUS_PENDING,
        SUMMARY_JOB_STATUS_RUNNING,
    )
    from models.assistant import WriterProfileSummaryJob

    await db.execute(
        update(WriterProfileSummaryJob)
        .where(
            WriterProfileSummaryJob.user_id == user_id,
            WriterProfileSummaryJob.status.in_(
                (SUMMARY_JOB_STATUS_PENDING, SUMMARY_JOB_STATUS_RUNNING)
            ),
        )
        .values(
            status=SUMMARY_JOB_STATUS_CANCELLED,
            lease_owner=None,
            lease_until=None,
            next_attempt_at=None,
            completed_at=now,
            updated_at=now,
            result_json=json.dumps({"reason": "profile_cleared"}),
        )
    )


async def clear_profile_state(
    db: AsyncSession, *, user_id: str, now: datetime | None = None
) -> bool:
    """清空作家画像内容、写 cleared_at 水位并撤回 pending profile_proposal。

    只作用于画像（user 级）：不动书级 writing_rule/note/决策/知识/书稿。
    水位之前的画像事件保留审计，但不再注入/总结（assistant.profile 过滤）。
    返回是否真实清掉了内容（重复清空幂等）。
    """
    _check_id("user_id", user_id, 64)
    ts = _utc_naive_now(now)
    from assistant import agent_interaction_service as interactions

    row = await db.scalar(
        select(WriterProfile).where(WriterProfile.user_id == user_id)
    )
    if row is None:
        row = WriterProfile(
            user_id=user_id,
            sections_json="{}",
            paused=False,
            cleared_at=ts,
            updated_at=_profile_now(),
        )
        db.add(row)
        await db.flush()
        await _cancel_profile_summary_jobs(db, user_id=user_id, now=ts)
        await interactions.withdraw_pending_for_memory_clear(
            db, user_id=user_id,
            memory_group=interactions.MEMORY_GROUP_CLEAR_PROFILE, now=ts,
        )
        return False
    had_content = _sections_has_content(row.sections_json)
    if not had_content:
        if row.sections_json != "{}":
            row.sections_json = "{}"
            row.updated_at = _profile_now()
        if row.cleared_at is None:
            row.cleared_at = ts
        await db.flush()
        await _cancel_profile_summary_jobs(db, user_id=user_id, now=ts)
        await interactions.withdraw_pending_for_memory_clear(
            db, user_id=user_id,
            memory_group=interactions.MEMORY_GROUP_CLEAR_PROFILE, now=ts,
        )
        return False
    row.sections_json = "{}"
    row.updated_at = _profile_now()
    row.cleared_at = ts
    await db.flush()
    # 事件只证明清空发生，不携带画像正文。
    await repo.append_scope_event(
        db,
        scope_type="user",
        scope_id=user_id,
        event_type=EVENT_USER_PROFILE_CLEARED,
        payload_json={"action": "cleared", "cleared_at": ts.isoformat()},
    )
    await _cancel_profile_summary_jobs(db, user_id=user_id, now=ts)
    await interactions.withdraw_pending_for_memory_clear(
        db, user_id=user_id,
        memory_group=interactions.MEMORY_GROUP_CLEAR_PROFILE, now=ts,
    )
    return True


__all__ = [
    "EVENT_BOOK_GRANTS_CHANGED",
    "EVENT_USER_PROFILE_CLEARED",
    "EVENT_USER_PROFILE_PAUSED_CHANGED",
    "GRANT_TIERS",
    "GRANT_TIER_ALLOW_BOOK",
    "GRANT_TIER_CONFIRM_EACH",
    "ScopeServiceError",
    "ScopeTargetNotVisibleError",
    "clear_profile_state",
    "get_book_grant",
    "normalize_grant_tier",
    "require_owned_book",
    "set_book_grant",
    "set_profile_paused",
]
