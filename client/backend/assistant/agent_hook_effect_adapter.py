"""Hook write-effect adapter for v2 artifact adoption undo.

NovelHook has no per-row version column; its immutable row identity plus the
full editable snapshot is enough for optimistic concurrency here: an effect
may undo only while the hook still exists and every adopted field still
matches the recorded ``after`` snapshot. Creation effects delete the adopted
row; payoff effects restore status/resolved chapter/payoff note.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any, ClassVar

from sqlalchemy.ext.asyncio import AsyncSession

from assistant.agent_write_effect_service import (
    EntityFieldState,
    WriteEffectAdapter,
    WriteEffectConflictError,
    register_adapter,
)
from models.hook import NovelHook

_FIELDS = (
    "description",
    "type",
    "priority",
    "status",
    "planned_volume_no",
    "introduced_chapter_id",
    "planned_chapter_id",
    "resolved_chapter_id",
    "mentioned_chapter_id",
    "payoff_note",
)
def hook_snapshot(row: NovelHook) -> dict[str, Any]:
    """Stable editable snapshot (timestamps/seq are not business state)."""
    return {key: getattr(row, key) for key in _FIELDS}


def hook_artifact_matches(base: Mapping[str, Any], current: Mapping[str, Any]) -> bool:
    """Payoff adoption never writes planned_chapter_id, so planning-only edits
    (including clearing an optional plan chapter) must not make the card stale."""
    return {k: v for k, v in base.items() if k != "planned_chapter_id"} == {
        k: v for k, v in current.items() if k != "planned_chapter_id"
    }


def hook_version(row: NovelHook) -> int:
    """Microsecond timestamp doubles as the hook's optimistic version."""
    value = row.updated_at
    if value is None:
        return 0
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return int(value.timestamp() * 1_000_000)


def touch_hook(row: NovelHook) -> None:
    """Bump updated_at monotonically even for same-microsecond edits."""
    now = datetime.now(UTC).replace(tzinfo=None)
    old = row.updated_at
    if old is not None and now <= old:
        now = old + timedelta(microseconds=1)
    row.updated_at = now


class HookEffectAdapter(WriteEffectAdapter):
    entity_type: ClassVar[str] = "hook"

    async def read_field(
        self,
        db: AsyncSession,
        *,
        novel_id: str,
        entity_id: str,
        field_path: str,
    ) -> EntityFieldState:
        row = await db.get(NovelHook, entity_id)
        if row is None or row.novel_id != novel_id:
            raise WriteEffectConflictError(
                "这条伏笔已被删除，不能自动撤销这次写入；请核对台账。",
                code="hook_missing",
            )
        return EntityFieldState(value=hook_snapshot(row), version=hook_version(row))

    async def restore_field(
        self,
        db: AsyncSession,
        *,
        novel_id: str,
        entity_id: str,
        field_path: str,
        before: Any,
        after: Any,
        expected_version: int,
    ) -> int:
        row = await db.get(NovelHook, entity_id)
        if row is None or row.novel_id != novel_id:
            raise WriteEffectConflictError(
                "这条伏笔已被删除，不能自动撤销这次写入；请核对台账。",
                code="hook_missing",
            )
        if expected_version != hook_version(row) or hook_snapshot(row) != after:
            raise WriteEffectConflictError(
                "这条伏笔在采纳后又被修改过，不能再撤销；当前内容没有被覆盖。",
                code="hook_changed",
            )
        if before is None:
            await db.delete(row)
        else:
            if not isinstance(before, Mapping):
                raise WriteEffectConflictError(
                    "这次伏笔写入的撤销前像不完整，无法自动恢复。",
                    code="hook_before_invalid",
                )
            for key in _FIELDS:
                if key in before:
                    setattr(row, key, before[key])
            touch_hook(row)
        await db.flush()
        return expected_version + 1 if before is None else hook_version(row)


register_adapter(HookEffectAdapter())
