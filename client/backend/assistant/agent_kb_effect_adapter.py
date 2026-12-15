"""KB 条目（``kb_entry``）的写 effect adapter 与同事务写链（c-agent-kb-memory 2.2）。

- ``kb_create_entry``：在调用方传入的同一 AsyncSession/事务里走 ``kb.service.
  create_entry(commit=False)``（先业务/schema 校验后落库）→ ``agent_write_effects``
  （特殊字段 ``__created__``，before={exists:false}/after={exists:true,id,rev}，
  version 0→1，可撤销）→ 预分配 tool_result 回执 → ``write.effect`` 事件。
- ``kb_update_entry``：同一事务里带 ``rev`` 乐观并发调用 ``update_entry(
  commit=False)``；只对真正变化的字段逐字段记 before/after/version_before/after
  的可撤销 effect；随后回执 + ``write.effect``。失败/校验冲突整段由 runtime 事务
  回滚，不留下半写。
- ``KbEntryEffectAdapter``：undo_effect 的版本保护恢复。更新字段逐字段恢复
  before（要求当前 rev 仍为 effect.version_after 且当前值仍等于 after），恢复前
  走同一 kb.update_entry 校验链；创建 effect 的撤销把该条目标记为 archived
  并推进 rev（before={exists:false}）。
- 旧 router 工具路径（无 runtime 注入）仍走原来的 write_log / commit 语义，不
  产生 agent_write_effects。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from assistant import agent_repository as repo
from assistant import agent_write_effect_service as effects
from kb.service import create_entry, get_entry, update_entry
from models.kb import KbEntry
from models.project import Novel

ENTITY_TYPE_KB_ENTRY = "kb_entry"
CREATE_FIELD = "__created__"
#: kb_update_entry 允许写入、因此可撤销的字段（与 assistant.tools_kb 白名单同集）
KB_EFFECT_FIELDS = frozenset(
    {"title", "instruction", "payload", "example", "negative_example", "genre"}
)


class KbEntryEffectAdapter(effects.WriteEffectAdapter):
    """KB 条目的版本/值读取与版本保护恢复（账号级条目，随 run 所属用户校验）。"""

    entity_type = ENTITY_TYPE_KB_ENTRY

    def supports_field(self, field_path: str) -> bool:
        return field_path == CREATE_FIELD or field_path in KB_EFFECT_FIELDS

    async def _load(
        self, db: AsyncSession, *, novel_id: str, entity_id: str,
    ) -> tuple[KbEntry, Novel]:
        entry = await db.get(KbEntry, entity_id)
        if entry is None:
            raise effects.WriteEffectConflictError(
                "目标知识条目已不存在，不能用版本保护撤销；当前内容没有被覆盖。",
                details={"reason": "entity_missing", "entity_id": entity_id},
            )
        novel = await db.get(Novel, novel_id)
        if novel is None or novel.user_id != entry.user_id:
            raise effects.WriteEffectConflictError(
                "目标知识条目不属于该 effect 的书/账号，拒绝撤销。",
                details={"reason": "entity_scope_mismatch", "entity_id": entity_id},
            )
        if entry.status != "active" or entry.archived_at is not None:
            raise effects.WriteEffectConflictError(
                "目标知识条目已归档/停用，不能用版本保护撤销；当前内容没有被覆盖。",
                details={"reason": "entity_inactive", "entity_id": entity_id},
            )
        return entry, novel

    async def read_field(
        self, db: AsyncSession, *, novel_id: str, entity_id: str, field_path: str,
    ) -> effects.EntityFieldState:
        entry, _novel = await self._load(
            db, novel_id=novel_id, entity_id=entity_id
        )
        if not self.supports_field(field_path):
            raise effects.WriteEffectNotUndoableError(
                f"知识条目字段 {field_path!r} 没有写 effect adapter",
                details={
                    "entity_type": ENTITY_TYPE_KB_ENTRY,
                    "field_path": field_path,
                    "reason": "field_not_supported",
                },
            )
        version = int(entry.rev or 0)
        if field_path == CREATE_FIELD:
            value = {"exists": True, "id": entry.id, "rev": version}
        else:
            value = _field_value(entry, field_path)
        return effects.EntityFieldState(value=value, version=version)

    async def restore_field(
        self, db: AsyncSession, *, novel_id: str, entity_id: str,
        field_path: str, before: Any, after: Any, expected_version: int,
    ) -> int:
        entry, novel = await self._load(
            db, novel_id=novel_id, entity_id=entity_id
        )
        if not self.supports_field(field_path):
            raise effects.WriteEffectNotUndoableError(
                f"知识条目字段 {field_path!r} 没有写 effect adapter",
                details={"reason": "field_not_supported", "field_path": field_path},
            )
        current_version = int(entry.rev or 0)
        if current_version != expected_version:
            raise effects.WriteEffectConflictError(
                "这个知识条目在你之后又被修改过，不能再撤销这次更新；当前内容没有被覆盖。",
                details={
                    "reason": "version_mismatch",
                    "expected_version": expected_version,
                    "current_version": current_version,
                },
            )
        current_value = (
            {"exists": True, "id": entry.id, "rev": current_version}
            if field_path == CREATE_FIELD
            else _field_value(entry, field_path)
        )
        if not _same_value(current_value, after):
            raise effects.WriteEffectConflictError(
                "这个知识条目字段在你之后又被修改过，不能再撤销这次更新；当前内容没有被覆盖。",
                details={
                    "reason": "value_mismatch",
                    "expected_version": expected_version,
                    "current_version": current_version,
                },
            )
        if field_path == CREATE_FIELD:
            # 撤销“新建”：软归档（保留审计与数据，不物理删除），推进 rev 失效旧版本。
            entry.status = "archived"
            entry.archived_at = datetime.now(UTC).replace(tzinfo=None)
            entry.rev = current_version + 1
            await db.flush()
            return int(entry.rev)
        # 恢复 before 走同一 kb.update_entry 校验链，不绕开 load/payload/闸门校验。
        result = await update_entry(
            db, user_id=novel.user_id, entry_id=entity_id, rev=expected_version,
            commit=False, **{field_path: before},
        )
        entry2, gate, err = result
        if entry2 is None or (gate is not None and not gate.ok) or err is not None:
            raise effects.WriteEffectConflictError(
                "写入前的旧值不再通过当前字段校验，不能自动撤销。",
                details={
                    "reason": "before_invalid",
                    "field_path": field_path,
                    "error": err,
                },
            )
        new_version = int(entry2.rev or 0)
        if new_version <= expected_version:
            raise effects.WriteEffectConflictError(
                "撤销没有推进实体版本，已中止；当前内容没有被覆盖。",
                details={
                    "reason": "version_not_advanced",
                    "expected_version": expected_version,
                    "current_version": new_version,
                },
            )
        return new_version


def _json_obj(raw: Any) -> dict:
    import json

    try:
        value = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _field_value(entry: KbEntry, field_path: str) -> Any:
    if field_path == "payload":
        return _json_obj(entry.payload_json)
    return getattr(entry, field_path, None)


def _same_value(left: Any, right: Any) -> bool:
    try:
        return effects.to_effect_json(left) == effects.to_effect_json(right)
    except effects.WriteEffectError:
        return left == right


def _domain_for_run(run) -> str:
    from assistant.scopes import domain_of_thread

    return domain_of_thread(str(run.thread_key or ""))


async def _assert_run_scope(
    db: AsyncSession, *, run_id: str, user_id: str,
):
    run = await repo.get_run(db, run_id, user_id=user_id)
    if run is None:
        raise effects.WriteEffectNotFoundError(
            f"run 不存在或不属于该用户: {run_id}",
            code="run_not_found", details={"run_id": run_id},
        )
    novel = await db.get(Novel, run.novel_id)
    if novel is None or novel.user_id != user_id or novel.status == "deleted":
        raise effects.WriteEffectNotFoundError(
            "书不存在或不属于当前作家。",
            code="novel_not_found", details={"novel_id": run.novel_id},
        )
    return run, novel


def _validation_message(gate: Any, err: dict | None) -> str:
    if isinstance(err, dict):
        code = str(err.get("code") or "")
        if code == "rev_conflict":
            return (
                f"条目已被修改（当前 rev={err.get('current_rev')}），"
                "请先用 kb_read 重新读取后再更新，未覆盖任何内容。"
            )
        if code == "not_found":
            return "条目不存在或不属于当前账号。"
        if code == "payload":
            return f"条目内容校验未通过：{err.get('message') or 'payload 不合法'}"
        if code == "gates":
            errors = getattr(gate, "errors", None) or {}
            if isinstance(errors, dict) and errors:
                return "条目校验未通过：" + "；".join(
                    str(v) for v in errors.values()
                )
            return "条目校验未通过。"
    errors = getattr(gate, "errors", None) or {}
    if isinstance(errors, dict) and errors:
        return "条目校验未通过：" + "；".join(str(v) for v in errors.values())
    return "条目校验未通过。"


async def create_kb_entry_with_effect(
    db: AsyncSession, *, run_id: str, user_id: str,
    genre: str, concept: str, title: str, payload: dict[str, Any],
    instruction: str = "", example: str = "",
    tool_call_id: str | None = None, receipt_message_id: str | None = None,
    emit_events: bool = True,
) -> dict[str, Any]:
    """同事务新建知识条目 + ``agent_write_effects``（可撤销 create effect）。"""
    run, _novel = await _assert_run_scope(
        db, run_id=run_id, user_id=user_id
    )
    entry, gate, err = await create_entry(
        db, user_id=user_id, genre=str(genre or ""), concept=str(concept or ""),
        title=str(title or ""), payload=payload if isinstance(payload, dict) else {},
        instruction=str(instruction or ""), example=str(example or ""),
        src_kind="assistant", src_ref="c-writing-agent", commit=False,
    )
    if entry is None or err is not None or not getattr(gate, "ok", False):
        raise effects.WriteEffectValidationError(
            _validation_message(gate, err), details={"code": (err or {}).get("code")}
        )
    version_after = int(entry.rev or 0)
    effect = await effects.record_effect(
        db,
        run_id=run_id,
        entity_type=ENTITY_TYPE_KB_ENTRY, entity_id=entry.id,
        field_path=CREATE_FIELD,
        before={"exists": False},
        after={"exists": True, "id": entry.id, "rev": version_after},
        version_before=max(0, version_after - 1), version_after=version_after,
        undoable=True, tool_call_id=tool_call_id,
        receipt_message_id=receipt_message_id,
    )
    recorded = [effect]
    if emit_events:
        for item in recorded:
            await effects.emit_effect_event(db, item, run=run)
    await db.flush()
    return {
        "ok": True, "changed": True,
        "entity_type": ENTITY_TYPE_KB_ENTRY, "entity_id": entry.id,
        "title": entry.title, "concept": entry.concept, "genre": entry.genre,
        "rev": version_after, "version_before": max(0, version_after - 1),
        "version_after": version_after, "fields": [CREATE_FIELD],
        "effects": [effects.effect_to_dict(e) for e in recorded],
        "receipt_message_id": receipt_message_id,
    }


async def update_kb_entry_with_effect(
    db: AsyncSession, *, run_id: str, user_id: str, entry_id: str,
    fields: dict[str, Any], rev: int | None = None,
    tool_call_id: str | None = None, receipt_message_id: str | None = None,
    emit_events: bool = True,
) -> dict[str, Any]:
    """同事务按 rev 乐观并发更新知识条目 + 逐字段可撤销 effect。"""
    run, _novel = await _assert_run_scope(
        db, run_id=run_id, user_id=user_id
    )
    fields = dict(fields or {})
    if not fields:
        raise effects.WriteEffectValidationError("没有给出要改的字段。")
    bad = sorted(k for k in fields if k not in KB_EFFECT_FIELDS)
    if bad:
        raise effects.WriteEffectValidationError(
            f"字段不在白名单：{bad}",
            details={"fields": bad},
        )
    entry = await get_entry(db, user_id=user_id, entry_id=entry_id)
    if entry is None:
        raise effects.WriteEffectNotFoundError(
            f"条目不存在：{entry_id}", code="entry_not_found",
            details={"entry_id": entry_id},
        )
    version_before = int(entry.rev or 0)
    expected_rev = version_before if rev is None else int(rev)
    if expected_rev != version_before:
        raise effects.WriteEffectConflictError(
            "条目已被修改（rev 不匹配），请重新读取后再更新；未覆盖任何内容。",
            details={
                "reason": "rev_conflict",
                "expected_rev": expected_rev,
                "current_rev": version_before,
            },
        )
    effective = {
        key: value for key, value in fields.items()
        if value is not None and not _same_value(_field_value(entry, key), value)
    }
    if not effective:
        return {
            "ok": True, "changed": False,
            "entity_type": ENTITY_TYPE_KB_ENTRY, "entity_id": entry.id,
            "title": entry.title, "rev": version_before,
            "version_before": version_before, "version_after": version_before,
            "fields": [], "effects": [], "receipt_message_id": receipt_message_id,
        }
    before = {key: _field_value(entry, key) for key in effective}
    entry2, gate, err = await update_entry(
        db, user_id=user_id, entry_id=entry_id, rev=expected_rev, commit=False,
        **effective,
    )
    if err is not None or entry2 is None or not getattr(gate, "ok", False):
        code = (err or {}).get("code")
        if code in ("rev_conflict",):
            raise effects.WriteEffectConflictError(
                "条目已被修改（rev 不匹配），请重新读取后再更新；未覆盖任何内容。",
                details=err or {"reason": "rev_conflict"},
            )
        if code == "not_found":
            raise effects.WriteEffectNotFoundError(
                f"条目不存在：{entry_id}", code="entry_not_found",
                details={"entry_id": entry_id},
            )
        raise effects.WriteEffectValidationError(_validation_message(gate, err))
    version_after = int(entry2.rev or 0)
    changed = [
        key for key in effective
        if not _same_value(before[key], _field_value(entry2, key))
    ]
    recorded: list[Any] = []
    for field_path in changed:
        effect = await effects.record_effect(
            db,
            run_id=run_id,
            entity_type=ENTITY_TYPE_KB_ENTRY, entity_id=entry2.id,
            field_path=field_path,
            before=before[field_path],
            after=_field_value(entry2, field_path),
            version_before=version_before, version_after=version_after,
            undoable=effects.supports_effect(ENTITY_TYPE_KB_ENTRY, field_path),
            tool_call_id=tool_call_id,
            receipt_message_id=receipt_message_id,
        )
        recorded.append(effect)
    if emit_events:
        for item in recorded:
            await effects.emit_effect_event(db, item, run=run)
    await db.flush()
    return {
        "ok": True, "changed": bool(changed),
        "entity_type": ENTITY_TYPE_KB_ENTRY, "entity_id": entry2.id,
        "title": entry2.title, "rev": version_after,
        "version_before": version_before, "version_after": version_after,
        "fields": changed,
        "effects": [effects.effect_to_dict(e) for e in recorded],
        "receipt_message_id": receipt_message_id,
    }


async def _append_receipt(
    db: AsyncSession, *, run, user_id: str, tool: str, args: dict,
    content: str, tool_call_id: str, receipt_message_id: str,
    step_id: str, attempt_id: str | None,
):
    from assistant import agent_repository as repository

    return await repository.append_message(
        db,
        run.session_id,
        role="tool", kind="tool_result", content=content,
        payload_json={
            "tool": tool, "args": args, "ok": True,
            "stepId": step_id, "domain": _domain_for_run(run),
            "run_id": run.id,
        },
        run_id=run.id, attempt_id=attempt_id,
        tool_call_id=tool_call_id, user_id=user_id,
        message_id=receipt_message_id,
    )


async def _finalize_runtime_receipt(
    db: AsyncSession, *, run, out: dict, summary: str, tool: str,
    args: dict, user_id: str, tool_call_id: str, receipt_message_id: str,
    step_id: str, attempt_id: str | None,
) -> dict:
    receipt = await _append_receipt(
        db, run=run, user_id=user_id, tool=tool, args=args,
        content=summary, tool_call_id=tool_call_id,
        receipt_message_id=receipt_message_id, step_id=step_id,
        attempt_id=attempt_id,
    )
    attached: list[Any] = []
    effect_ids = [str(e["id"]) for e in out.get("effects") or []]
    if effect_ids:
        attached = await effects.attach_receipt(
            db, effect_ids=effect_ids, receipt_message_id=receipt.id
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
            else out.get("effects") or []
        ),
    }


async def create_kb_entry_with_runtime_receipt(
    db: AsyncSession, *, run_id: str, user_id: str,
    genre: str, concept: str, title: str, payload: dict[str, Any],
    instruction: str = "", example: str = "",
    tool_call_id: str, receipt_message_id: str,
    step_id: str = "", attempt_id: str | None = None,
) -> dict[str, Any]:
    """新 runtime 写链：create_entry 业务写 + create effect + 预分配回执 + 事件。"""
    if not str(receipt_message_id or "").strip():
        raise effects.WriteEffectValidationError("runtime 回执 message id 不能为空")
    run, _novel = await _assert_run_scope(
        db, run_id=run_id, user_id=user_id
    )
    out = await create_kb_entry_with_effect(
        db, run_id=run_id, user_id=user_id, genre=genre, concept=concept,
        title=title, payload=payload, instruction=instruction, example=example,
        tool_call_id=tool_call_id, receipt_message_id=None, emit_events=False,
    )
    summary = (
        f"已新建知识库条目（{out.get('genre')}/{out.get('concept')}）："
        f"{out.get('title')}（id: {out.get('entity_id')}，rev: {out.get('rev')}）"
    )
    args = {
        "genre": genre, "concept": concept, "title": title, "payload": payload,
        "instruction": instruction, "example": example,
    }
    return await _finalize_runtime_receipt(
        db, run=run, out=out, summary=summary, tool="kb_create_entry",
        args=args, user_id=user_id, tool_call_id=tool_call_id,
        receipt_message_id=receipt_message_id, step_id=step_id,
        attempt_id=attempt_id,
    )


async def update_kb_entry_with_runtime_receipt(
    db: AsyncSession, *, run_id: str, user_id: str, entry_id: str,
    fields: dict[str, Any], rev: int | None = None,
    tool_call_id: str, receipt_message_id: str,
    step_id: str = "", attempt_id: str | None = None,
) -> dict[str, Any]:
    """新 runtime 写链：update_entry 业务写 + 逐字段 effect + 回执 + 事件。"""
    if not str(receipt_message_id or "").strip():
        raise effects.WriteEffectValidationError("runtime 回执 message id 不能为空")
    run, _novel = await _assert_run_scope(
        db, run_id=run_id, user_id=user_id
    )
    out = await update_kb_entry_with_effect(
        db, run_id=run_id, user_id=user_id, entry_id=entry_id, fields=fields,
        rev=rev, tool_call_id=tool_call_id, receipt_message_id=None,
        emit_events=False,
    )
    if out.get("changed"):
        summary = (
            f"已更新知识库条目 {entry_id}（rev {out.get('version_before')}→"
            f"{out.get('version_after')}）：{'、'.join(out.get('fields') or [])}"
        )
    else:
        summary = "没有需要更新的字段（内容未变）。"
    args = {"entry_id": entry_id, "fields": fields}
    if rev is not None:
        args["rev"] = rev
    return await _finalize_runtime_receipt(
        db, run=run, out=out, summary=summary, tool="kb_update_entry",
        args=args, user_id=user_id, tool_call_id=tool_call_id,
        receipt_message_id=receipt_message_id, step_id=step_id,
        attempt_id=attempt_id,
    )


def register_kb_entry_effect_adapter() -> None:
    effects.register_adapter(KbEntryEffectAdapter())


register_kb_entry_effect_adapter()


__all__ = [
    "CREATE_FIELD",
    "ENTITY_TYPE_KB_ENTRY",
    "KB_EFFECT_FIELDS",
    "KbEntryEffectAdapter",
    "create_kb_entry_with_effect",
    "create_kb_entry_with_runtime_receipt",
    "register_kb_entry_effect_adapter",
    "update_kb_entry_with_effect",
    "update_kb_entry_with_runtime_receipt",
]
