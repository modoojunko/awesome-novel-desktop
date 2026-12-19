"""角色建卡/字段写 effect 适配器（c-settings-unified-protocol）。

角色主键 id 稳定，卡级乐观锁在 ``characters.rev``。本模块把角色建卡与字段
更新接入统一 ``agent_write_effects``：

- 新建：entity_id=新角色 id，field_path=``__created__``，before=None、
  after=卡快照（name/role/persona/aliases/dossier/cog/rev），version_before=0
  version_after=创建后的 rev；撤销时校验当前快照仍等于 after 且没有被后续
  关系引用，再删除这张本次新建的卡，不碰其它角色。
- 更新：支持顶层 name/role/persona/aliases 与 dossier.<key>/cog.<key> 单格；
  before/after 为字段原值，版本为角色 rev；撤销校验 rev 与当前值后恢复 before
  并推进 rev。

所有函数只 flush 不 commit，由命令 SAVEPOINT 或 runtime 事务统一收口。
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from assistant import agent_repository as repo
from assistant import agent_write_effect_service as effects
from models.character import Character, CharacterRelation
from models.project import Novel
from settings import character_service as svc

ENTITY_TYPE_CHARACTER = "character"
CREATED_FIELD = "__created__"
_TOP_FIELDS = frozenset({"name", "role", "persona", "aliases"})


def _json_obj(raw: str | None) -> dict[str, Any]:
    try:
        val = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return val if isinstance(val, dict) else {}


def _snapshot(ch: Character) -> dict[str, Any]:
    try:
        aliases = json.loads(ch.aliases or "[]")
    except (TypeError, ValueError):
        aliases = []
    return {
        "name": str(ch.name or ""),
        "role": str(ch.role or ""),
        "persona": str(ch.persona or ""),
        "aliases": [str(x) for x in aliases] if isinstance(aliases, list) else [],
        "dossier": _json_obj(ch.dossier),
        "cog": _json_obj(ch.cog),
        "rev": int(ch.rev or 0),
    }


def _same_value(left: Any, right: Any) -> bool:
    try:
        return effects.to_effect_json(left) == effects.to_effect_json(right)
    except effects.WriteEffectError:
        return left == right


def _field_value(ch: Character, field_path: str) -> Any:
    if field_path == "aliases":
        try:
            val = json.loads(ch.aliases or "[]")
        except (TypeError, ValueError):
            val = []
        return [str(x) for x in val] if isinstance(val, list) else []
    if field_path.startswith("dossier."):
        return _json_obj(ch.dossier).get(field_path.split(".", 1)[1], "")
    if field_path.startswith("cog."):
        return _json_obj(ch.cog).get(field_path.split(".", 1)[1], "")
    return getattr(ch, field_path, None)


def _set_field_value(ch: Character, field_path: str, value: Any) -> None:
    if field_path in _TOP_FIELDS:
        if field_path == "aliases":
            ch.aliases = json.dumps([str(x) for x in (value or [])], ensure_ascii=False)
        else:
            setattr(ch, field_path, str(value or ""))
        return
    if field_path.startswith(("dossier.", "cog.")):
        bucket, key = field_path.split(".", 1)
        current = _json_obj(getattr(ch, bucket))
        if str(value or "").strip():
            current[key] = str(value).strip()
        else:
            current.pop(key, None)
        setattr(ch, bucket, json.dumps(current, ensure_ascii=False))
        return
    raise effects.WriteEffectValidationError(f"不支持的角色的字段：{field_path}")


class CharacterEffectAdapter(effects.WriteEffectAdapter):
    """角色建卡与字段更新的版本保护撤销。"""

    entity_type = ENTITY_TYPE_CHARACTER

    def supports_field(self, field_path: str) -> bool:
        return (
            field_path == CREATED_FIELD
            or field_path in _TOP_FIELDS
            or field_path.startswith(("dossier.", "cog."))
        )

    async def _load(
        self, db: AsyncSession, *, novel_id: str, entity_id: str
    ) -> Character:
        row = await db.scalar(select(Character).where(Character.id == entity_id))
        if row is None:
            raise effects.WriteEffectConflictError(
                "目标角色已不存在，不能用版本保护撤销；当前内容没有被覆盖。",
                details={"reason": "entity_missing", "entity_id": entity_id},
            )
        if str(row.novel_id) != str(novel_id):
            raise effects.WriteEffectConflictError(
                "目标角色不属于该 effect 的书，拒绝撤销。",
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
        if not self.supports_field(field_path):
            raise effects.WriteEffectNotUndoableError(
                f"角色字段 {field_path!r} 没有写 effect adapter",
                details={
                    "entity_type": ENTITY_TYPE_CHARACTER,
                    "field_path": field_path,
                    "reason": "field_not_supported",
                },
            )
        row = await self._load(db, novel_id=novel_id, entity_id=entity_id)
        value = _snapshot(row) if field_path == CREATED_FIELD else _field_value(row, field_path)
        return effects.EntityFieldState(value=value, version=int(row.rev or 0))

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
        if not self.supports_field(field_path):
            raise effects.WriteEffectNotUndoableError(
                f"角色字段 {field_path!r} 没有写 effect adapter",
                details={"reason": "field_not_supported", "field_path": field_path},
            )
        row = await self._load(db, novel_id=novel_id, entity_id=entity_id)
        current_version = int(row.rev or 0)
        if current_version != expected_version:
            raise effects.WriteEffectConflictError(
                "这个角色在你之后又被修改过，不能再撤销上次写入；当前内容没有被覆盖。",
                details={
                    "reason": "version_mismatch",
                    "expected_version": expected_version,
                    "current_version": current_version,
                },
            )
        if field_path == CREATED_FIELD:
            current = _snapshot(row)
            if not _same_value(current, after):
                raise effects.WriteEffectConflictError(
                    "这个角色在建卡后又被修改过，不能自动撤销建卡；请先核对再手动处理。",
                    details={"reason": "value_mismatch", "expected_version": expected_version},
                )
            rel_count = (
                await db.scalars(
                    select(CharacterRelation.id).where(
                        (CharacterRelation.owner_id == row.id)
                        | (CharacterRelation.other_id == row.id)
                    ).limit(1)
                )
            ).first()
            if rel_count is not None:
                raise effects.WriteEffectConflictError(
                    "这个角色已建立关系，不能自动撤销建卡；请先处理关系再手动删除。",
                    details={"reason": "entity_in_use", "entity_id": entity_id},
                )
            await db.delete(row)
            await db.flush()
            return current_version + 1
        current_value = _field_value(row, field_path)
        if not _same_value(current_value, after):
            raise effects.WriteEffectConflictError(
                "这个角色字段在你之后又被修改过，不能再撤销上次写入；当前内容没有被覆盖。",
                details={"reason": "value_mismatch", "expected_version": expected_version},
            )
        try:
            _set_field_value(row, field_path, before)
        except effects.WriteEffectValidationError as exc:
            raise effects.WriteEffectConflictError(
                "写入前的旧值不再符合角色字段格式，不能自动撤销。",
                details={"reason": "before_invalid"},
            ) from exc
        row.rev = current_version + 1
        await db.flush()
        return int(row.rev)


async def _run_and_project(
    db: AsyncSession, *, run_id: str, user_id: str
) -> tuple[Any, Novel]:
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
    return run, project


async def create_character_with_effect(
    db: AsyncSession,
    *,
    run_id: str,
    user_id: str,
    name: str,
    role: str = "配角",
    persona: str = "",
    aliases: list[str] | None = None,
    dossier: dict[str, Any] | None = None,
    cog: dict[str, Any] | None = None,
    tool_call_id: str | None = None,
    receipt_message_id: str | None = None,
    emit_events: bool = True,
) -> dict[str, Any]:
    """统一采纳建卡：建卡 + 同事务 effect（撤销前校验版本/快照/关系引用）。"""
    run, project = await _run_and_project(db, run_id=run_id, user_id=user_id)
    try:
        ch = await svc.create_character(
            db,
            project.id,
            name,
            role,
            persona=persona,
            aliases=aliases,
            dossier=dossier,
            cog=cog,
            commit=False,
        )
    except svc.Conflict as exc:
        raise effects.WriteEffectValidationError(str(exc)) from exc
    except svc.Unprocessable as exc:
        raise effects.WriteEffectValidationError(str(exc)) from exc
    await db.flush()
    after = _snapshot(ch)
    version_after = int(ch.rev or 1)
    effect = await effects.record_effect(
        db,
        run_id=run_id,
        entity_type=ENTITY_TYPE_CHARACTER,
        entity_id=ch.id,
        field_path=CREATED_FIELD,
        before=None,
        after=after,
        version_before=0,
        version_after=version_after,
        undoable=True,
        tool_call_id=tool_call_id,
        receipt_message_id=receipt_message_id,
    )
    if emit_events:
        await effects.emit_effect_event(db, effect, run=run)
    await db.flush()
    return {
        "ok": True,
        "changed": True,
        "entity_type": ENTITY_TYPE_CHARACTER,
        "entity_id": ch.id,
        "character_id": ch.id,
        "fields": ["name", "role", "persona"],
        "after": after,
        "effects": [effects.effect_to_dict(effect)],
        "receipt_message_id": receipt_message_id,
        "message": f"新角色「{svc._display_name(ch.name)}」已建卡（{ch.role}）。",
    }


async def write_character_fields_with_effect(
    db: AsyncSession,
    *,
    run_id: str,
    user_id: str,
    character_id: str = "",
    name: str = "",
    fields: Mapping[str, Any],
    tool_call_id: str | None = None,
    receipt_message_id: str | None = None,
    emit_events: bool = True,
) -> dict[str, Any]:
    """更新既有角色字段/格位，逐字段记录版本保护 effect。"""
    run = await _run_and_project(db, run_id=run_id, user_id=user_id)
    run_obj, project = run
    target = str(character_id or "").strip()
    if target:
        row = await db.get(Character, target)
        if row is None or str(row.novel_id) != str(project.id):
            raise effects.WriteEffectValidationError("角色不存在或不属于当前书。")
    else:
        nm = str(name or "").strip()
        if not nm:
            raise effects.WriteEffectValidationError("没说要改哪个角色（给 character_id 或 name）。")
        row = (
            await db.scalars(
                select(Character).where(
                    Character.novel_id == project.id, Character.name == nm
                )
            )
        ).first()
        if row is None:
            raise effects.WriteEffectValidationError(f"书里没有叫「{nm}」的角色。")
    flat: dict[str, Any] = {}
    if not isinstance(fields, Mapping) or not fields:
        raise effects.WriteEffectValidationError("没有给出要修改的角色字段。")
    for key, value in fields.items():
        if key in ("dossier", "cog") and isinstance(value, Mapping):
            for sub, sv in value.items():
                flat[f"{key}.{sub}"] = sv
        else:
            flat[str(key)] = value
    bad = [k for k in flat if not (k in ("name", "role", "persona", "aliases") or k.startswith(("dossier.", "cog.")))]
    if bad:
        raise effects.WriteEffectValidationError(
            "不支持的角色的字段：" + "、".join(sorted(str(k) for k in bad))
        )
    before: dict[str, Any] = {}
    after: dict[str, Any] = {}
    changed: list[str] = []
    for key, value in flat.items():
        old = _field_value(row, key)
        before[key] = old
        candidate = str(value or "").strip() if key not in ("aliases",) else value
        if key == "role" and candidate not in ("主角", "配角", "反派", "路人"):
            raise effects.WriteEffectValidationError(
                "角色类型只能是 主角/配角/反派/路人。"
            )
        if key == "name":
            candidate = str(value or "").strip()[:50]
            if not candidate:
                raise effects.WriteEffectValidationError("角色名不能写成空。")
            clash = (
                await db.scalars(
                    select(Character).where(
                        Character.novel_id == project.id,
                        Character.name == candidate,
                        Character.id != row.id,
                    )
                )
            ).first()
            if clash is not None:
                raise effects.WriteEffectValidationError(f"已有角色叫「{candidate}」。")
        if key == "persona":
            candidate = str(value or "").strip()[:300]
        if key == "aliases":
            if not isinstance(value, list):
                raise effects.WriteEffectValidationError("角色别名必须是字符串数组。")
            candidate = [str(x).strip()[:50] for x in value if str(x).strip()][:20]
        _set_field_value(row, key, candidate)
        after_val = _field_value(row, key)
        after[key] = after_val
        if not _same_value(old, after_val):
            changed.append(key)
    if not changed:
        return {
            "ok": True,
            "changed": False,
            "entity_type": ENTITY_TYPE_CHARACTER,
            "entity_id": row.id,
            "fields": [],
            "effects": [],
            "receipt_message_id": receipt_message_id,
        }
    version_before = int(row.rev or 0)
    row.rev = version_before + 1
    await db.flush()
    version_after = int(row.rev)
    recorded: list[Any] = []
    for key in changed:
        effect = await effects.record_effect(
            db,
            run_id=run_id,
            entity_type=ENTITY_TYPE_CHARACTER,
            entity_id=row.id,
            field_path=key,
            before=before[key],
            after=after[key],
            version_before=version_before,
            version_after=version_after,
            undoable=True,
            tool_call_id=tool_call_id,
            receipt_message_id=receipt_message_id,
        )
        recorded.append(effect)
    if emit_events:
        for effect in recorded:
            await effects.emit_effect_event(db, effect, run=run_obj)
    await db.flush()
    return {
        "ok": True,
        "changed": True,
        "entity_type": ENTITY_TYPE_CHARACTER,
        "entity_id": row.id,
        "fields": changed,
        "effects": [effects.effect_to_dict(e) for e in recorded],
        "message": f"已更新角色「{svc._display_name(row.name)}」。",
        "receipt_message_id": receipt_message_id,
    }


async def write_character_fields_with_runtime_receipt(
    db: AsyncSession,
    *,
    run_id: str,
    user_id: str,
    character_id: str,
    name: str,
    fields: Mapping[str, Any],
    tool_call_id: str,
    receipt_message_id: str,
    step_id: str = "",
    attempt_id: str | None = None,
) -> dict[str, Any]:
    from assistant.scopes import domain_of_thread

    if not str(receipt_message_id or "").strip():
        raise effects.WriteEffectValidationError("runtime 回执 message id 不能为空")
    run = await repo.get_run(db, run_id, user_id=user_id)
    if run is None:
        raise effects.WriteEffectNotFoundError(
            f"run 不存在或不属于该用户: {run_id}",
            code="run_not_found",
            details={"run_id": run_id},
        )
    out = await write_character_fields_with_effect(
        db,
        run_id=run_id,
        user_id=user_id,
        character_id=character_id,
        name=name,
        fields=fields,
        tool_call_id=tool_call_id,
        receipt_message_id=None,
        emit_events=False,
    )
    summary = str(out.get("message") or "已更新角色。")
    receipt = await repo.append_message(
        db,
        run.session_id,
        role="tool",
        kind="tool_result",
        content=summary,
        payload_json={
            "tool": "write_character_fields",
            "args": {
                "character_id": character_id,
                "name": name,
                "fields": dict(fields),
            },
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


def register_character_effect_adapter() -> None:
    effects.register_adapter(CharacterEffectAdapter())


register_character_effect_adapter()


__all__ = [
    "ENTITY_TYPE_CHARACTER",
    "CREATED_FIELD",
    "CharacterEffectAdapter",
    "create_character_with_effect",
    "register_character_effect_adapter",
    "write_character_fields_with_effect",
    "write_character_fields_with_runtime_receipt",
]
