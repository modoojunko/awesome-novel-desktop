"""Hook write-effect adapter for v2 artifact adoption undo.

NovelHook has no per-row version column; its immutable row identity plus the
full editable snapshot is enough for optimistic concurrency here: an effect
may undo only while the hook still exists and every adopted field still
matches the recorded ``after`` snapshot. Creation effects delete the adopted
row; payoff effects restore status/resolved chapter/payoff note.
"""

from __future__ import annotations

from collections.abc import Mapping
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
    "introduced_chapter_id",
    "planned_chapter_id",
    "resolved_chapter_id",
    "mentioned_chapter_id",
    "payoff_note",
)
_VERSION = 1


def hook_snapshot(row: NovelHook) -> dict[str, Any]:
    """Stable editable snapshot (timestamps/seq are not business state)."""
    return {key: getattr(row, key) for key in _FIELDS}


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
        return EntityFieldState(value=hook_snapshot(row), version=_VERSION)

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
        if expected_version != _VERSION or hook_snapshot(row) != after:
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
        await db.flush()
        return _VERSION + 1


register_adapter(HookEffectAdapter())

