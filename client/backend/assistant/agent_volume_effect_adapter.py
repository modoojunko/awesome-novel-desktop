"""卷字段（``write_volume_fields``）的写 effect adapter 与同事务写链。

这是 2.5 的第一个真实实体接入：

- :func:`write_volume_fields_with_effect`：在调用方传入的同一个 ``AsyncSession`` /
  事务里，按既有 ``volumes.service.apply_volume_update`` 校验链写卷字段，给每个
  真正改变的字段写一条 ``agent_write_effects``（before/after/版本/回执/run/
  tool_call 来源）并追加 ``write.effect`` 事件。不 commit；异常由调用方回滚，
  业务写、effect、事件要么一起生效要么一起消失。
- :class:`VolumeEffectAdapter` + ``register_adapter``：给版本保护撤销提供真实
  adapter。实体版本来自 ``volumes.version``（每次 ORM UPDATE 自增），撤销时要求
  当前版本仍等于 ``version_after`` 且字段当前值仍等于 after，再用同一校验链
  恢复 before 并把新版本返回给 effect 服务。
- :func:`write_volume_fields_with_runtime_receipt`：新 runtime executor 在审批
  通过后经 ToolContext 注入的 ``RunContext.write_transaction`` 调用；同一事务
  内做业务写 + effect + 预分配 id 的 ``tool_result`` 回执消息 + ``write.effect``
  事件（工具结果消息不再由 executor 二次追加）。

明确边界：不改旧 router 的 ``write_volume_fields`` 工具执行路径——ToolContext
没有 runtime 注入时仍走原 write_log 行为；不改 executor 的写 gate/审批。
"""

from __future__ import annotations

from typing import Any

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from assistant import agent_repository as repo
from assistant import agent_write_effect_service as effects
from models.project import Novel
from models.volume import Volume
from repositories import volume_repo
from volumes.schemas import VolumeUpdate
from volumes.service import apply_volume_update

ENTITY_TYPE_VOLUME = "volume"

# 与 assistant.tools.VOLUME_FIELD_WHITELIST 同集合（这里独立列出，避免服务层
# 反向依赖旧工具注册表；测试断言两者一致）。
VOLUME_EFFECT_FIELDS = frozenset(
    {
        "title",
        "summary",
        "core_conflict",
        "ending",
        "chapter_target",
        "antagonist_type",
        "antagonist_line",
    }
)
_VOLUME_FIELD_ORDER = (
    "title",
    "summary",
    "core_conflict",
    "ending",
    "chapter_target",
    "antagonist_type",
    "antagonist_line",
)


class VolumeEffectAdapter(effects.WriteEffectAdapter):
    """卷字段的版本/值读取与版本保护恢复。"""

    entity_type = ENTITY_TYPE_VOLUME

    def supports_field(self, field_path: str) -> bool:
        return field_path in VOLUME_EFFECT_FIELDS

    async def _load(
        self, db: AsyncSession, *, novel_id: str, entity_id: str
    ) -> Volume:
        volume = await db.get(Volume, entity_id)
        if volume is None:
            raise effects.WriteEffectConflictError(
                "目标卷已不存在，不能用版本保护撤销；当前内容没有被覆盖。",
                details={"reason": "entity_missing", "entity_id": entity_id},
            )
        if volume.project_id != novel_id:
            raise effects.WriteEffectConflictError(
                "目标卷不属于该 effect 的书，拒绝撤销。",
                details={"reason": "entity_scope_mismatch", "entity_id": entity_id},
            )
        return volume

    async def read_field(
        self,
        db: AsyncSession,
        *,
        novel_id: str,
        entity_id: str,
        field_path: str,
    ) -> effects.EntityFieldState:
        volume = await self._load(db, novel_id=novel_id, entity_id=entity_id)
        if not self.supports_field(field_path):
            raise effects.WriteEffectNotUndoableError(
                f"卷字段 {field_path!r} 没有写 effect adapter",
                details={
                    "entity_type": ENTITY_TYPE_VOLUME,
                    "field_path": field_path,
                    "reason": "field_not_supported",
                },
            )
        version = int(volume.version) if volume.version is not None else None
        return effects.EntityFieldState(value=getattr(volume, field_path), version=version)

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
        volume = await self._load(db, novel_id=novel_id, entity_id=entity_id)
        if not self.supports_field(field_path):
            raise effects.WriteEffectNotUndoableError(
                f"卷字段 {field_path!r} 没有写 effect adapter",
                details={"reason": "field_not_supported", "field_path": field_path},
            )
        current_version = int(volume.version) if volume.version is not None else None
        if current_version != expected_version:
            raise effects.WriteEffectConflictError(
                "这个字段在你之后又被修改过，不能再撤销这次更新；当前内容没有被覆盖。",
                details={
                    "reason": "version_mismatch",
                    "expected_version": expected_version,
                    "current_version": current_version,
                },
            )
        current_value = getattr(volume, field_path)
        if not _same_value(current_value, after):
            raise effects.WriteEffectConflictError(
                "这个字段在你之后又被修改过，不能再撤销这次更新；当前内容没有被覆盖。",
                details={
                    "reason": "value_mismatch",
                    "expected_version": expected_version,
                    "current_version": current_version,
                },
            )
        try:
            # 同一校验链（VolumeUpdate）；恢复 before 时不再清 legacy goal，避免
            # 撤销本身多改一个与本次 effect 无关的字段。
            body = VolumeUpdate(**{field_path: before})
        except ValidationError as exc:
            raise effects.WriteEffectConflictError(
                "写入前的旧值不再通过当前字段校验，不能自动撤销。",
                details={"reason": "before_invalid"},
            ) from exc

        # 用已加载的 volume 对象直接走同一 apply_volume_update 核心（避免按 ref
        # 再查一次导致身份映射外的对象）；构造 ref 与当前 volume_no 对齐。
        ref = f"vol-{volume.volume_no}"
        await apply_volume_update(
            db,
            await _project_for(db, novel_id),
            ref,
            body,
            clear_goal=False,
        )
        await db.flush()
        # 回读 flush 后的版本（before_update 监听器在 UPDATE 时自增）。
        new_version = int(volume.version or 0)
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


def _same_value(left: Any, right: Any) -> bool:
    try:
        return effects.to_effect_json(left) == effects.to_effect_json(right)
    except effects.WriteEffectError:
        return left == right


async def _project_for(db: AsyncSession, novel_id: str) -> Novel:
    project = await db.get(Novel, novel_id)
    if project is None:
        raise effects.WriteEffectConflictError(
            "目标书已不存在，不能撤销。",
            details={"reason": "novel_missing", "novel_id": novel_id},
        )
    return project


async def write_volume_fields_with_effect(
    db: AsyncSession,
    *,
    run_id: str,
    user_id: str,
    ref: str,
    fields: dict[str, Any],
    tool_call_id: str | None = None,
    receipt_message_id: str | None = None,
    emit_events: bool = True,
) -> dict[str, Any]:
    """同事务写卷字段 + ``agent_write_effects`` + ``write.effect`` 事件。

    返回 ``effects``（逐字段），``version_before/after``，``changed`` 与 ``entity``。
    不 commit；调用方负责 ``await db.commit()``，异常时 rollback。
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
        raise effects.WriteEffectValidationError("没有给出要写的字段。")
    bad = [key for key in fields if key not in VOLUME_EFFECT_FIELDS]
    if bad:
        raise effects.WriteEffectValidationError(
            f"字段不在白名单：{bad}",
            details={"fields": sorted(str(k) for k in bad)},
        )
    for key in ("title", "summary"):
        if key in fields and fields[key] is None:
            raise effects.WriteEffectValidationError(
                f"「{key}」不能用空值（null）改。"
            )
    try:
        body = VolumeUpdate(**fields)
    except ValidationError as exc:
        raise effects.WriteEffectValidationError(
            f"卷纲字段校验不过：{exc.errors()[0].get('msg', '字段值不合法')}"
            if exc.errors()
            else "卷纲字段校验不过"
        ) from exc

    clean_ref = str(ref or "").strip()
    if not clean_ref.startswith("vol-"):
        clean_ref = f"vol-{clean_ref}"
    try:
        vol_no = int(clean_ref.replace("vol-", ""))
    except ValueError as exc:
        raise effects.WriteEffectValidationError(
            f"卷 ref 认不出来：{ref}（如 vol-1）"
        ) from exc
    volume = await volume_repo.get_by_volume_no(db, project.id, vol_no)
    if volume is None:
        raise effects.WriteEffectNotFoundError(
            f"卷不存在：{clean_ref}",
            code="volume_not_found",
            details={"ref": clean_ref},
        )

    requested = [k for k in _VOLUME_FIELD_ORDER if k in fields]
    before = {k: getattr(volume, k, None) for k in requested}
    # 只把真正变化的字段交给写链：同值赋值在 SQLAlchemy 里也可能标脏并推进版本，
    # 那会让一个 no-op 写把之前可撤销的 effect 误判成「后续修改」。
    effective = {
        k: getattr(body, k) for k in requested if not _same_value(before[k], getattr(body, k))
    }
    if not effective:
        return {
            "ok": True,
            "changed": False,
            "entity_type": ENTITY_TYPE_VOLUME,
            "entity_id": volume.id,
            "entity_ref": f"vol-{volume.volume_no}",
            "version_before": int(volume.version or 0),
            "version_after": int(volume.version or 0),
            "fields": [],
            "effects": [],
            "receipt_message_id": receipt_message_id,
        }
    effective_body = VolumeUpdate(**effective)
    version_before = int(volume.version or 0)
    await apply_volume_update(db, project, clean_ref, effective_body)
    await db.flush()
    after = {k: getattr(volume, k, None) for k in requested}
    version_after = int(volume.version or 0)
    changed = [k for k in requested if k in effective and not _same_value(before[k], after[k])]

    recorded: list[Any] = []
    for field_path in changed:
        effect = await effects.record_effect(
            db,
            run_id=run_id,
            entity_type=ENTITY_TYPE_VOLUME,
            entity_id=volume.id,
            field_path=field_path,
            before=before[field_path],
            after=after[field_path],
            version_before=version_before,
            version_after=version_after,
            undoable=effects.supports_effect(ENTITY_TYPE_VOLUME, field_path),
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
        "changed": bool(changed),
        "entity_type": ENTITY_TYPE_VOLUME,
        "entity_id": volume.id,
        "entity_ref": f"vol-{volume.volume_no}",
        "version_before": version_before,
        "version_after": version_after,
        "fields": changed,
        "effects": [effects.effect_to_dict(e) for e in recorded],
        "receipt_message_id": receipt_message_id,
    }


async def write_volume_fields_with_runtime_receipt(
    db: AsyncSession,
    *,
    run_id: str,
    user_id: str,
    ref: str,
    fields: dict[str, Any],
    tool_call_id: str,
    receipt_message_id: str,
    step_id: str = "",
    attempt_id: str | None = None,
) -> dict[str, Any]:
    """新 runtime 的 write_volume_fields 事务内写链：业务写 + effect + 回执 + 事件。

    调用方（executor 注入的 ``RunContext.write_transaction``）提供同一事务的
    ``db``；回执消息就是该工具步的 ``role=tool/kind=tool_result`` 消息（使用
    executor 预分配的 message id），executor 的 step_end 消费者会用回执 id
    跳过再次插消息，避免重复回执。先写业务/effect 并暂不 emit，创建回执消息
    并 ``attach_receipt`` 后再 emit ``write.effect`` 事件，整个过程同一事务。
    """
    if not str(receipt_message_id or "").strip():
        raise effects.WriteEffectValidationError("runtime 回执 message id 不能为空")
    run = await repo.get_run(db, run_id, user_id=user_id)
    if run is None:
        raise effects.WriteEffectNotFoundError(
            f"run 不存在或不属于该用户: {run_id}",
            code="run_not_found",
            details={"run_id": run_id},
        )
    out = await write_volume_fields_with_effect(
        db,
        run_id=run_id,
        user_id=user_id,
        ref=ref,
        fields=fields,
        tool_call_id=tool_call_id,
        receipt_message_id=None,
        emit_events=False,
    )
    from assistant.page_schema import volume_field_labels

    labels = volume_field_labels()
    names = "、".join(str(labels.get(k, k)) for k in fields)
    summary = f"已写入 {out['entity_ref']}：{names}"
    from assistant.scopes import domain_of_thread

    receipt = await repo.append_message(
        db,
        run.session_id,
        role="tool",
        kind="tool_result",
        content=summary,
        payload_json={
            "tool": "write_volume_fields",
            "args": {"ref": ref, "fields": fields},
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


def register_volume_effect_adapter() -> None:
    effects.register_adapter(VolumeEffectAdapter())


register_volume_effect_adapter()


__all__ = [
    "ENTITY_TYPE_VOLUME",
    "VOLUME_EFFECT_FIELDS",
    "VolumeEffectAdapter",
    "register_volume_effect_adapter",
    "write_volume_fields_with_effect",
    "write_volume_fields_with_runtime_receipt",
]
