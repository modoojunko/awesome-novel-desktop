"""文风字段写 effect 适配器与同事务写链（c-settings-unified-protocol）。

文风文档存 ``project_settings`` 的 ``style`` 行，版本来自该行 ``version``。
历史快照直接取 ``read_style(raw)`` 的六组白名单字段；写入统一走
``put_style`` 归一后用 ``write_yaml_in_session`` 落库并推进版本，所有实际变化
字段各自记录一条 ``agent_write_effects``（before/after/version/可撤销）。

只做业务写 + effect，不 commit；撤销与版本保护由 ``StyleEffectAdapter``
在调用事务内恢复 before 并返回新版本。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from assistant import agent_repository as repo
from assistant import agent_write_effect_service as effects
from filesystem.db_storage import read_yaml_in_session, write_yaml_in_session
from filesystem.paths import KEY_TO_PATH
from models.project import Novel
from models.project_setting import ProjectSetting
from settings.style_model import (
    STYLE_WRITE_KEYS,
    migrate_anti_ai_into_style_in_session,
    put_style,
    read_style,
)

ENTITY_TYPE_STYLE = "style"
STYLE_EFFECT_FIELDS = frozenset(STYLE_WRITE_KEYS)
STYLE_KEY = "style"
STYLE_PATH = KEY_TO_PATH["style"]


def _same_value(left: Any, right: Any) -> bool:
    try:
        return effects.to_effect_json(left) == effects.to_effect_json(right)
    except effects.WriteEffectError:
        return left == right


async def _load_project(
    db: AsyncSession, *, novel_id: str, entity_id: str
) -> Novel:
    if str(entity_id) != str(novel_id):
        raise effects.WriteEffectConflictError(
            "文风 effect 的目标书与所属 run 不一致，拒绝撤销。",
            details={"reason": "entity_scope_mismatch", "entity_id": entity_id},
        )
    project = await db.get(Novel, novel_id)
    if project is None or project.status == "deleted":
        raise effects.WriteEffectConflictError(
            "目标书不存在或已删除，不能读写文风 effect。",
            details={"reason": "novel_missing", "entity_id": entity_id},
        )
    return project


class StyleEffectAdapter(effects.WriteEffectAdapter):
    """文风六组字段的版本/值读取与版本保护撤销。"""

    entity_type = ENTITY_TYPE_STYLE

    def supports_field(self, field_path: str) -> bool:
        return field_path in STYLE_EFFECT_FIELDS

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
                f"文风字段 {field_path!r} 没有写 effect adapter",
                details={
                    "entity_type": ENTITY_TYPE_STYLE,
                    "field_path": field_path,
                    "reason": "field_not_supported",
                },
            )
        project = await _load_project(db, novel_id=novel_id, entity_id=entity_id)
        raw = await read_yaml_in_session(db, project.root_path, STYLE_PATH) or {}
        view = read_style(raw if isinstance(raw, dict) else {})
        row = await db.get(ProjectSetting, (project.root_path, STYLE_KEY))
        return effects.EntityFieldState(
            value=view.get(field_path),
            version=int(row.version or 0) if row is not None else 0,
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
        if not self.supports_field(field_path):
            raise effects.WriteEffectNotUndoableError(
                f"文风字段 {field_path!r} 没有写 effect adapter",
                details={"reason": "field_not_supported", "field_path": field_path},
            )
        project = await _load_project(db, novel_id=novel_id, entity_id=entity_id)
        raw = await read_yaml_in_session(db, project.root_path, STYLE_PATH) or {}
        raw = raw if isinstance(raw, dict) else {}
        view = read_style(raw)
        row = await db.get(ProjectSetting, (project.root_path, STYLE_KEY))
        current_version = int(row.version or 0) if row is not None else 0
        if current_version != expected_version:
            raise effects.WriteEffectConflictError(
                "文风在你之后又被修改过，不能再撤销这次更新；当前内容没有被覆盖。",
                details={
                    "reason": "version_mismatch",
                    "expected_version": expected_version,
                    "current_version": current_version,
                },
            )
        if not _same_value(view.get(field_path), after):
            raise effects.WriteEffectConflictError(
                "文风这个字段在你之后又被修改过，不能再撤销这次更新；当前内容没有被覆盖。",
                details={
                    "reason": "value_mismatch",
                    "expected_version": expected_version,
                    "current_version": current_version,
                },
            )
        merged = put_style(raw, {field_path: before})
        new_row = await write_yaml_in_session(
            db, project.root_path, STYLE_PATH, merged
        )
        new_version = int(new_row.version or 0) if new_row is not None else 0
        if new_version <= current_version:
            raise effects.WriteEffectConflictError(
                "撤销没有推进文风版本，已中止；当前内容没有被覆盖。",
                details={
                    "reason": "version_not_advanced",
                    "expected_version": expected_version,
                    "current_version": new_version,
                },
            )
        return new_version


async def write_style_fields_with_effect(
    db: AsyncSession,
    *,
    run_id: str,
    user_id: str,
    fields: Mapping[str, Any],
    tool_call_id: str | None = None,
    receipt_message_id: str | None = None,
    emit_events: bool = True,
) -> dict[str, Any]:
    """同事务写文风字段 + ``agent_write_effects`` + 可选 ``write.effect`` 事件。"""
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
    if not isinstance(fields, Mapping) or not fields:
        raise effects.WriteEffectValidationError("没有给出要写的文风字段。")
    bad = [str(k) for k in fields if k not in STYLE_EFFECT_FIELDS]
    if bad:
        raise effects.WriteEffectValidationError(
            f"字段不在文风写白名单：{'、'.join(bad)}",
            details={"fields": sorted(bad)},
        )
    clean = {str(k): v for k, v in fields.items() if v is not None}
    if not clean:
        raise effects.WriteEffectValidationError("没有给出要写的文风字段。")

    # 迁移属于读前归一准备；先在同一事务完成，再取真实 before 版本。
    await migrate_anti_ai_into_style_in_session(db, project.root_path)
    raw = await read_yaml_in_session(db, project.root_path, STYLE_PATH) or {}
    raw = raw if isinstance(raw, dict) else {}
    row_before = await db.get(ProjectSetting, (project.root_path, STYLE_KEY))
    version_before = int(row_before.version or 0) if row_before is not None else 0
    before_view = read_style(raw)
    merged = put_style(raw, clean)
    after_view = read_style(merged)
    changed = [
        field for field in clean
        if not _same_value(before_view.get(field), after_view.get(field))
    ]
    if not changed:
        return {
            "ok": True,
            "changed": False,
            "entity_type": ENTITY_TYPE_STYLE,
            "entity_id": project.id,
            "version_before": version_before,
            "version_after": version_before,
            "fields": [],
            "effects": [],
            "receipt_message_id": receipt_message_id,
        }
    new_row = await write_yaml_in_session(db, project.root_path, STYLE_PATH, merged)
    version_after = int(new_row.version or 0) if new_row is not None else 0
    if version_after <= version_before:
        raise effects.WriteEffectError(
            "文风版本未推进，不能记录可撤销 effect。",
            code="version_not_advanced",
            details={
                "version_before": version_before,
                "version_after": version_after,
            },
        )
    recorded: list[Any] = []
    for field in changed:
        effect = await effects.record_effect(
            db,
            run_id=run_id,
            entity_type=ENTITY_TYPE_STYLE,
            entity_id=project.id,
            field_path=field,
            before=before_view.get(field),
            after=after_view.get(field),
            version_before=version_before,
            version_after=version_after,
            undoable=effects.supports_effect(ENTITY_TYPE_STYLE, field),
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
        "entity_type": ENTITY_TYPE_STYLE,
        "entity_id": project.id,
        "version_before": version_before,
        "version_after": version_after,
        "fields": changed,
        "before": {field: before_view.get(field) for field in changed},
        "after": {field: after_view.get(field) for field in changed},
        "effects": [effects.effect_to_dict(e) for e in recorded],
        "receipt_message_id": receipt_message_id,
    }


async def write_style_fields_with_runtime_receipt(
    db: AsyncSession,
    *,
    run_id: str,
    user_id: str,
    fields: Mapping[str, Any],
    tool_call_id: str,
    receipt_message_id: str,
    step_id: str = "",
    attempt_id: str | None = None,
    tool_name: str = "write_style_fields",
) -> dict[str, Any]:
    """runtime 文风写：业务写 + effect + 预分配 tool_result 回执 + 事件。"""
    if not str(receipt_message_id or "").strip():
        raise effects.WriteEffectValidationError("runtime 回执 message id 不能为空")
    run = await repo.get_run(db, run_id, user_id=user_id)
    if run is None:
        raise effects.WriteEffectNotFoundError(
            f"run 不存在或不属于该用户: {run_id}",
            code="run_not_found",
            details={"run_id": run_id},
        )
    out = await write_style_fields_with_effect(
        db,
        run_id=run_id,
        user_id=user_id,
        fields=fields,
        tool_call_id=tool_call_id,
        receipt_message_id=None,
        emit_events=False,
    )
    summary = "已写入文风：" + "、".join(str(k) for k in fields)
    from assistant.scopes import domain_of_thread

    receipt = await repo.append_message(
        db,
        run.session_id,
        role="tool",
        kind="tool_result",
        content=summary,
        payload_json={
            "tool": tool_name,
            "args": {"fields": dict(fields)},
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


def register_style_effect_adapter() -> None:
    effects.register_adapter(StyleEffectAdapter())


register_style_effect_adapter()


__all__ = [
    "ENTITY_TYPE_STYLE",
    "STYLE_EFFECT_FIELDS",
    "StyleEffectAdapter",
    "register_style_effect_adapter",
    "write_style_fields_with_effect",
    "write_style_fields_with_runtime_receipt",
]
