"""章纲字段（``write_chapter_fields``）的写 effect adapter 与同事务写链（2.5）。

- ``write_chapter_fields_with_effect``：同一 ``AsyncSession`` 内用 ``assistant.caps.
  chapter.build_chapter_patch`` 构造/校验 patch，再走 ``chapters.store.
  apply_chapter_data`` 拆装核；对真正变化的字段逐字段写 ``agent_write_effects``
  并 emit ``write.effect``。版本来自 ``Chapter.version``（每次 ORM UPDATE 自增；
  ``store.save_chapter`` 对子表-only 修改也显式推进）。
- ``write_chapter_fields_with_runtime_receipt``：新 runtime executor 经 ToolContext
  注入的短事务入口；同一事务里业务写 + effect + 预分配 id 的 tool_result 回执 +
  事件，随后由 executor ``_on_step_end`` 复用回执 id，不再追加第二条 tool_result。
- ``ChapterEffectAdapter``：版本保护 undo。读取章当前字段（从 ``assemble_chapter``
  口径取值，与旧 write_chapter_fields 的 before/after 同源），恢复前校验当前
  version == expected_version 且当前值 == after；恢复走 build_chapter_patch +
  apply_chapter_data 校验链并返回新 version。

旧 router 无 runtime 注入时仍走 ``assistant.caps.chapter.write_chapter_fields_cap``
（原 save_chapter 独立 session + write_log），本模块不改变旧路径行为。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from assistant import agent_repository as repo
from assistant import agent_write_effect_service as effects
from assistant.caps.chapter import (
    CHAPTER_FIELD_WRITE_KEYS,
    CapabilityError,
    _chapter_after_value,
    _chapter_prev_value,
    build_chapter_patch,
)
from chapters.store import (
    _mark_next_stale_on_exit_change,
    apply_chapter_data,
    assemble_chapter,
)
from models.chapter import Chapter
from models.project import Novel
from repositories import chapter_repo
from workflow.engine import strip_suffix

ENTITY_TYPE_CHAPTER = "chapter"
CHAPTER_EFFECT_FIELDS = frozenset(CHAPTER_FIELD_WRITE_KEYS)


def _same_value(left: Any, right: Any) -> bool:
    try:
        return effects.to_effect_json(left) == effects.to_effect_json(right)
    except effects.WriteEffectError:
        return left == right


def _current_payoff(assembled: dict) -> dict:
    memo = assembled.get("memo") if isinstance(assembled.get("memo"), dict) else {}
    payoff = memo.get("payoff_plan") if isinstance(memo.get("payoff_plan"), dict) else {}
    return payoff


async def _apply_chapter_patch(
    db: AsyncSession, row: Chapter, data: dict
) -> None:
    """与 store.save_chapter 同核（无提交/无版本快照），并显式推进实体版本。"""
    version_before = int(row.version or 0)
    old_exit = (row.ladder_exit or "").strip()
    await apply_chapter_data(db, row, data)
    if row.stale:
        row.stale = False
    await _mark_next_stale_on_exit_change(db, row, data, old_exit)
    if int(row.version or 0) == version_before:
        # 子表-only 修改没有触发父行 before_update：touch updated_at 让监听推进一次。
        row.updated_at = datetime.now(UTC).replace(tzinfo=None)
    await db.flush()


async def write_chapter_fields_with_effect(
    db: AsyncSession,
    *,
    run_id: str,
    user_id: str,
    chapter_ref: str,
    fields: dict[str, Any],
    tool_call_id: str | None = None,
    receipt_message_id: str | None = None,
    emit_events: bool = True,
) -> dict[str, Any]:
    """同事务写章纲字段 + ``agent_write_effects`` + ``write.effect`` 事件。

    只 flush 不 commit；调用方负责提交/回滚。没有实际变化的字段不写 effect
    （也不写业务值，避免 no-op 让旧版本保护 effect 失效）。
    """
    run = await repo.get_run(db, run_id, user_id=user_id)
    if run is None:
        raise effects.WriteEffectNotFoundError(
            f"run 不存在或不属于该用户: {run_id}",
            code="run_not_found",
            details={"run_id": run_id},
        )
    project = await db.get(Novel, run.novel_id)
    if project is None or project.user_id != user_id or project.status == "deleted":
        raise effects.WriteEffectNotFoundError(
            "书不存在或不属于当前作家。",
            code="novel_not_found",
            details={"novel_id": run.novel_id},
        )
    if not isinstance(fields, dict) or not fields:
        raise effects.WriteEffectValidationError("没有要写的字段。")
    unknown = [k for k in fields if k not in CHAPTER_EFFECT_FIELDS]
    if unknown:
        raise effects.WriteEffectValidationError(
            f"不支持的章纲字段：{'、'.join(str(k) for k in unknown)}",
            details={"fields": sorted(str(k) for k in unknown)},
        )
    ref = strip_suffix(str(chapter_ref or "").strip())
    if not ref:
        raise effects.WriteEffectValidationError("没说要写哪一章。")
    row = await chapter_repo.get_by_ref(db, project.id, ref)
    if row is None:
        raise effects.WriteEffectNotFoundError(
            f"章节 {ref} 不存在。",
            code="chapter_not_found",
            details={"chapter_ref": ref},
        )
    current = assemble_chapter(row)
    try:
        data = build_chapter_patch(fields, _current_payoff(current))
    except CapabilityError as exc:
        raise effects.WriteEffectValidationError(str(exc.message)) from exc
    before = {k: _chapter_prev_value(current, k) for k in fields}
    expected_after = {k: _chapter_after_value(data, k) for k in fields}
    changed = [
        k for k in fields if not _same_value(before[k], expected_after[k])
    ]
    if not changed:
        return {
            "ok": True,
            "changed": False,
            "entity_type": ENTITY_TYPE_CHAPTER,
            "entity_id": row.id,
            "entity_ref": row.ref,
            "version_before": int(row.version or 0),
            "version_after": int(row.version or 0),
            "fields": [],
            "effects": [],
            "receipt_message_id": receipt_message_id,
        }

    version_before = int(row.version or 0)
    await _apply_chapter_patch(db, row, data)
    after_assembled = assemble_chapter(row)
    after = {k: _chapter_prev_value(after_assembled, k) for k in changed}
    version_after = int(row.version or 0)
    if version_after <= version_before:
        raise effects.WriteEffectError(
            "章版本未推进，不能记录可撤销 effect。",
            code="version_not_advanced",
            details={"version_before": version_before, "version_after": version_after},
        )
    recorded: list[Any] = []
    for field_path in changed:
        effect = await effects.record_effect(
            db,
            run_id=run_id,
            entity_type=ENTITY_TYPE_CHAPTER,
            entity_id=row.id,
            field_path=field_path,
            before=before[field_path],
            after=after[field_path],
            version_before=version_before,
            version_after=version_after,
            undoable=effects.supports_effect(ENTITY_TYPE_CHAPTER, field_path),
            tool_call_id=tool_call_id,
            receipt_message_id=receipt_message_id,
        )
        recorded.append(effect)
    if emit_events:
        for effect in recorded:
            await effects.emit_effect_event(db, effect, run=run)
    await db.flush()
    return {
        "ok": True,
        "changed": True,
        "entity_type": ENTITY_TYPE_CHAPTER,
        "entity_id": row.id,
        "entity_ref": row.ref,
        "version_before": version_before,
        "version_after": version_after,
        "fields": changed,
        "effects": [effects.effect_to_dict(e) for e in recorded],
        "receipt_message_id": receipt_message_id,
    }


def _chapter_summary(chapter_ref: str, fields: dict[str, Any]) -> str:
    labels = "、".join(
        str(CHAPTER_FIELD_WRITE_KEYS.get(k, k)) for k in fields
    )
    return f"已写入：{labels}（{chapter_ref}）。"


async def write_chapter_fields_with_runtime_receipt(
    db: AsyncSession,
    *,
    run_id: str,
    user_id: str,
    chapter_ref: str,
    fields: dict[str, Any],
    tool_call_id: str,
    receipt_message_id: str,
    step_id: str = "",
    attempt_id: str | None = None,
) -> dict[str, Any]:
    """新 runtime：业务写 + effect + 预分配 tool_result 回执 + write.effect 事件。"""
    if not str(receipt_message_id or "").strip():
        raise effects.WriteEffectValidationError("runtime 回执 message id 不能为空")
    run = await repo.get_run(db, run_id, user_id=user_id)
    if run is None:
        raise effects.WriteEffectNotFoundError(
            f"run 不存在或不属于该用户: {run_id}",
            code="run_not_found",
            details={"run_id": run_id},
        )
    out = await write_chapter_fields_with_effect(
        db,
        run_id=run_id,
        user_id=user_id,
        chapter_ref=chapter_ref,
        fields=fields,
        tool_call_id=tool_call_id,
        receipt_message_id=None,
        emit_events=False,
    )
    summary = _chapter_summary(str(out.get("entity_ref") or chapter_ref), fields)
    from assistant.scopes import domain_of_thread

    receipt = await repo.append_message(
        db,
        run.session_id,
        role="tool",
        kind="tool_result",
        content=summary,
        payload_json={
            "tool": "write_chapter_fields",
            "args": {"chapter_ref": chapter_ref, "fields": fields},
            "ok": True,
            "stepId": step_id,
            "domain": domain_of_thread(str(run.thread_key or "")),
            "run_id": run_id,
        },
        run_id=run_id,
        attempt_id=attempt_id,
        tool_call_id=tool_call_id,
        user_id=user_id,
        message_id=receipt_message_id,
    )
    attached: list[Any] = []
    if out["effects"]:
        attached = await effects.attach_receipt(
            db,
            effect_ids=[str(e["id"]) for e in out["effects"]],
            receipt_message_id=receipt.id,
        )
        for row in attached:
            await effects.emit_effect_event(db, row, run=run)
    await db.flush()
    return {
        **out,
        "summary": summary,
        "receipt_message_id": receipt.id,
        "effects": (
            [effects.effect_to_dict(row) for row in attached]
            if attached
            else out["effects"]
        ),
    }


class ChapterEffectAdapter(effects.WriteEffectAdapter):
    """章纲字段的版本/值读取与版本保护恢复。"""

    entity_type = ENTITY_TYPE_CHAPTER

    def supports_field(self, field_path: str) -> bool:
        return field_path in CHAPTER_EFFECT_FIELDS

    async def _load(
        self, db: AsyncSession, *, novel_id: str, entity_id: str
    ) -> Chapter:
        row = await db.scalar(select(Chapter).where(Chapter.id == entity_id))
        if row is None:
            raise effects.WriteEffectConflictError(
                "目标章节已不存在，不能用版本保护撤销；当前内容没有被覆盖。",
                details={"reason": "entity_missing", "entity_id": entity_id},
            )
        if row.project_id != novel_id:
            raise effects.WriteEffectConflictError(
                "目标章节不属于该 effect 的书，拒绝撤销。",
                details={"reason": "entity_scope_mismatch", "entity_id": entity_id},
            )
        return row

    async def read_field(
        self,
        db: AsyncSession,
        *,
        novel_id: str,
        entity_id: str,
        field_path: str,
    ) -> effects.EntityFieldState:
        row = await self._load(db, novel_id=novel_id, entity_id=entity_id)
        if not self.supports_field(field_path):
            raise effects.WriteEffectNotUndoableError(
                f"章纲字段 {field_path!r} 没有写 effect adapter",
                details={
                    "entity_type": ENTITY_TYPE_CHAPTER,
                    "field_path": field_path,
                    "reason": "field_not_supported",
                },
            )
        assembled = assemble_chapter(row)
        return effects.EntityFieldState(
            value=_chapter_prev_value(assembled, field_path),
            version=int(row.version or 0),
        )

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
        row = await self._load(db, novel_id=novel_id, entity_id=entity_id)
        if not self.supports_field(field_path):
            raise effects.WriteEffectNotUndoableError(
                f"章纲字段 {field_path!r} 没有写 effect adapter",
                details={"reason": "field_not_supported", "field_path": field_path},
            )
        current_version = int(row.version or 0)
        if current_version != expected_version:
            raise effects.WriteEffectConflictError(
                "这个章节在你之后又被修改过，不能再撤销这次更新；当前内容没有被覆盖。",
                details={
                    "reason": "version_mismatch",
                    "expected_version": expected_version,
                    "current_version": current_version,
                },
            )
        current_assembled = assemble_chapter(row)
        current_value = _chapter_prev_value(current_assembled, field_path)
        if not _same_value(current_value, after):
            raise effects.WriteEffectConflictError(
                "这个字段在你之后又被修改过，不能再撤销这次更新；当前内容没有被覆盖。",
                details={
                    "reason": "value_mismatch",
                    "expected_version": expected_version,
                    "current_version": current_version,
                },
            )
        if field_path == "word_target" and before is None:
            data: dict[str, Any] = {"word_target": None}
        else:
            try:
                data = build_chapter_patch(
                    {field_path: before}, _current_payoff(current_assembled)
                )
            except CapabilityError as exc:
                raise effects.WriteEffectConflictError(
                    "写入前的旧值不再通过当前章纲校验，不能自动撤销。",
                    details={"reason": "before_invalid"},
                ) from exc
        await _apply_chapter_patch(db, row, data)
        new_version = int(row.version or 0)
        if new_version <= expected_version:
            raise effects.WriteEffectConflictError(
                "撤销没有推进章实体版本，已中止；当前内容没有被覆盖。",
                details={
                    "reason": "version_not_advanced",
                    "expected_version": expected_version,
                    "current_version": new_version,
                },
            )
        return new_version


def register_chapter_effect_adapter() -> None:
    effects.register_adapter(ChapterEffectAdapter())


register_chapter_effect_adapter()


__all__ = [
    "CHAPTER_EFFECT_FIELDS",
    "ENTITY_TYPE_CHAPTER",
    "ChapterEffectAdapter",
    "register_chapter_effect_adapter",
    "write_chapter_fields_with_effect",
    "write_chapter_fields_with_runtime_receipt",
]
