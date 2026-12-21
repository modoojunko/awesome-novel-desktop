"""c-agent-runtime-sqlite 2.5：写 effect 记录与版本保护撤销。

这是「助手业务写 → effect → 回执 → 撤销」的唯一服务入口：

- :func:`record_effect`：只 ``flush`` 不 ``commit``，由调用方把业务写与 effect
  放进同一个事务（现有工具无法传事务时，用本模块的 outbox/adapter 接口补齐，
  不伪造「同事务」）。
- :func:`list_effects` / :func:`get_effect` / :func:`effect_to_dict`：查询与审计；
  回执消息 id 可随写入给出，也可之后用 :func:`attach_receipt` 关联。
- :func:`undo_effect`：版本保护撤销。仅当 effect ``undoable``、未撤销、当前值
  仍等于 after 且实体当前版本仍等于 ``version_after`` 才恢复 before；之后有人
  改过（即使改回 after）也按冲突拒绝，不覆盖新值。成功时恢复业务值、标记
  ``undone_at``、追加一条撤销回执消息与一条 ``write.effect.undone`` 事件，全部
  与撤销处于同一事务；重复用同 command id 由命令层重放原结果，新的撤销请求
  遇到已撤销 effect 一律拒绝（不二次写）。

实体接入走 :class:`WriteEffectAdapter` 注册表（``register_adapter``）；未注册
adapter 的实体类型不能记成 ``undoable=True``，撤销时也会明确拒绝，绝不自动
覆盖。当前已接 adapter 的有 ``volume``（``assistant.agent_volume_effect_adapter``
7 个卷字段）、``kb_entry``（``assistant.agent_kb_effect_adapter`` 字段恢复 +
新建 ``__created__`` 软归档）、``chapter``（``assistant.agent_chapter_effect_adapter``
12 个章纲字段 + confirm/unconfirm/unarchive 的 ``__state__`` 状态快照）与
``setting``（``assistant.agent_setting_effect_adapter``：story/world 的
project_settings KV + genre 题材关系表）。其余写工具（archive_chapter/
add_volume/add_chapter 等）尚未接 adapter，不得把它们的写入标成 undoable。
文件型 staged apply 原语在 ``assistant.agent_staged_apply``，尚未接任何 caps
adapter（当前设定/章纲数据已全量入库，不是 YAML 文件）。
表结构仍是既有 ``agent_write_effects``，没有新增列/表：回执 message id
在该表 ``receipt_message_id``，撤销回执消息与事件里的 effect id 提供反向审计。

所有函数接收调用方 ``AsyncSession``；本模块只 ``flush``/``execute``，**不 commit**。
调用方（命令分发器用 SAVEPOINT）在异常时必须回滚，才能保证业务写与 effect
不出现半写。
"""

from __future__ import annotations

import importlib
import json
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, ClassVar

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from assistant import agent_repository as repo
from models.agent_runtime import AgentArtifact, AgentMessage, AgentRun, AgentWriteEffect

EVENT_WRITE_EFFECT = "write.effect"
EVENT_WRITE_EFFECT_UNDONE = "write.effect.undone"
MESSAGE_KIND_WRITE_EFFECT_UNDO = "write_effect_undo"

DEFAULT_LIST_LIMIT = 100
MAX_LIST_LIMIT = 500


# ── 异常（稳定 code + 可读 details，供命令层/路由映射）────────────────────


class WriteEffectError(repo.AgentRepositoryError):
    """写 effect / 撤销的基础异常；``code`` 与 ``details`` 是客户端契约。"""

    code = "write_effect_error"

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        if code is not None:
            self.code = code
        self.details = dict(details or {})
        super().__init__(message)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": False,
            "code": self.code,
            "message": str(self),
            "details": dict(self.details),
        }


class WriteEffectValidationError(WriteEffectError):
    """非法 effect 入参/回执关联（不写任何行）。"""

    code = "write_effect_invalid"


class WriteEffectNotFoundError(WriteEffectError):
    """effect 不存在或不属于当前用户。"""

    code = "effect_not_found"


class WriteEffectNotUndoableError(WriteEffectError):
    """effect 明确不可撤销，或实体类型/字段没有注册 adapter。"""

    code = "effect_not_undoable"


class WriteEffectAlreadyUndoneError(WriteEffectError):
    """已撤销的 effect 不得再次撤销（新的 command id 也不行）。"""

    code = "effect_already_undone"


class WriteEffectConflictError(WriteEffectError):
    """版本/当前值已变（后续修改）或 expected_version 不匹配；拒绝覆盖。"""

    code = "effect_version_conflict"


# ── 序列化小工具 ──────────────────────────────────────────────────────


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def to_effect_json(value: Any) -> str:
    """业务值 → 稳定 JSON 文本（null 也存成文本，避免与「没有 before」混淆）。"""
    try:
        return json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise WriteEffectValidationError(
            f"effect 的 before/after 必须是可 JSON 序列化的值: {exc}"
        ) from exc


def from_effect_json(text: str | None) -> Any:
    if text is None:
        return None
    try:
        return json.loads(text)
    except (TypeError, ValueError) as exc:
        raise WriteEffectError(
            "agent_write_effects 的 before/after JSON 已损坏",
            code="write_effect_corrupt",
        ) from exc


def _same_value(left: Any, right: Any) -> bool:
    try:
        return to_effect_json(left) == to_effect_json(right)
    except WriteEffectValidationError:
        return left == right


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


# ── 可扩展 adapter 注册表 ──────────────────────────────────────────────


@dataclass(frozen=True)
class EntityFieldState:
    value: Any
    version: int | None


class WriteEffectAdapter(ABC):
    """一个可撤销实体类型的版本/值读写契约。

    实现方必须保证 :meth:`restore_field` 的写入业务值 + 推进实体版本发生在传入
    的同一 ``AsyncSession`` 内且**不 commit**，并且只有在当前版本仍等于
    ``expected_version``、当前值仍等于 ``after`` 时才写入；否则抛
    :class:`WriteEffectConflictError`。adapter 不应自行写 effect 行或事件。
    """

    entity_type: ClassVar[str] = ""

    def supports_field(self, field_path: str) -> bool:
        """该 entity_type 下可撤销的字段（默认全部字段）。"""
        return True

    @abstractmethod
    async def read_field(
        self,
        db: AsyncSession,
        *,
        novel_id: str,
        entity_id: str,
        field_path: str,
    ) -> EntityFieldState:
        """读取当前业务值与实体版本；实体缺失/归属不符抛 conflict。"""

    @abstractmethod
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
        """版本保护恢复 before，返回恢复后的实体版本（不得 commit）。"""


_ADAPTERS: dict[str, WriteEffectAdapter] = {}
_BUILTIN_ADAPTER_MODULES = (
    "assistant.agent_volume_effect_adapter",
    "assistant.agent_kb_effect_adapter",
    "assistant.agent_chapter_effect_adapter",
    "assistant.agent_setting_effect_adapter",
    "assistant.agent_style_effect_adapter",
    "assistant.agent_character_effect_adapter",
    "assistant.agent_hook_effect_adapter",
)
_builtins_loaded = False


def register_adapter(adapter: WriteEffectAdapter) -> None:
    """登记/替换一个实体 adapter（后续 change 接其余写工具时调用）。"""
    entity_type = str(getattr(adapter, "entity_type", "") or "").strip()
    if not entity_type:
        raise ValueError("adapter.entity_type 不能为空")
    _ADAPTERS[entity_type] = adapter


def unregister_adapter(entity_type: str) -> None:
    """测试/扩展用；生产内置 volume adapter 不会被自动卸载。"""
    _ADAPTERS.pop(entity_type, None)


def _load_builtin_adapters() -> None:
    global _builtins_loaded
    if _builtins_loaded:
        return
    _builtins_loaded = True
    try:
        for module_name in _BUILTIN_ADAPTER_MODULES:
            importlib.import_module(module_name)
    except Exception:
        _builtins_loaded = False
        raise


def get_adapter(entity_type: str) -> WriteEffectAdapter | None:
    _load_builtin_adapters()
    return _ADAPTERS.get(entity_type)


def registered_entity_types() -> tuple[str, ...]:
    _load_builtin_adapters()
    return tuple(sorted(_ADAPTERS))


def supports_effect(entity_type: str, field_path: str) -> bool:
    adapter = get_adapter(entity_type)
    return adapter is not None and adapter.supports_field(field_path)


# ── effect 记录 / 查询 / 回执关联 ─────────────────────────────────────


async def _validate_receipt(
    db: AsyncSession,
    *,
    receipt_message_id: str,
    run: AgentRun,
) -> AgentMessage:
    message = await db.get(AgentMessage, receipt_message_id)
    if message is None or message.session_id != run.session_id:
        raise WriteEffectValidationError(
            "回执消息不存在或不属于该 run 的会话，effect 未关联",
            code="write_effect_receipt_mismatch",
            details={"receipt_message_id": receipt_message_id},
        )
    return message


async def record_effect(
    db: AsyncSession,
    *,
    run_id: str,
    entity_type: str,
    entity_id: str,
    field_path: str,
    before: Any,
    after: Any,
    version_before: int | None,
    version_after: int | None,
    undoable: bool = False,
    tool_call_id: str | None = None,
    receipt_message_id: str | None = None,
) -> AgentWriteEffect:
    """写一条 ``agent_write_effects``（只 flush，调用方决定 commit/rollback）。

    ``undoable=True`` 时要求已登记 adapter 且该字段受支持、版本非空且真的推进
    （``version_after > version_before``）；否则抛错，绝不先把一条无法撤销的写
    标成可撤销。未接 adapter 的写入可以记成 ``undoable=False`` 供审计，但不会
    提供撤销入口。
    """
    if not str(run_id or "").strip():
        raise WriteEffectValidationError("run_id 不能为空")
    if not isinstance(undoable, bool):
        raise WriteEffectValidationError("undoable 必须是布尔值")
    entity_type = str(entity_type or "").strip()
    entity_id = str(entity_id or "").strip()
    field_path = str(field_path or "").strip()
    if not entity_type or not entity_id:
        raise WriteEffectValidationError("entity_type/entity_id 不能为空")
    if len(field_path) > 255 or len(entity_id) > 128:
        raise WriteEffectValidationError("field_path/entity_id 超长")
    for label, value in (("version_before", version_before), ("version_after", version_after)):
        if value is not None and (isinstance(value, bool) or not isinstance(value, int)):
            raise WriteEffectValidationError(f"{label} 必须是整数或空")

    run = await db.get(AgentRun, run_id)
    if run is None:
        raise WriteEffectNotFoundError(
            f"effect 所属 run 不存在: {run_id}",
            code="run_not_found",
            details={"run_id": run_id},
        )
    if receipt_message_id is not None:
        await _validate_receipt(db, receipt_message_id=receipt_message_id, run=run)

    if undoable:
        adapter = get_adapter(entity_type)
        if adapter is None:
            raise WriteEffectNotUndoableError(
                f"实体类型 {entity_type!r} 尚未接入写 effect adapter，不能标记为可撤销",
                details={
                    "entity_type": entity_type,
                    "field_path": field_path,
                    "reason": "adapter_missing",
                },
            )
        if not adapter.supports_field(field_path):
            raise WriteEffectNotUndoableError(
                f"实体字段 {entity_type}.{field_path} 尚未接入写 effect adapter",
                details={
                    "entity_type": entity_type,
                    "field_path": field_path,
                    "reason": "field_not_supported",
                },
            )
        if version_before is None or version_after is None:
            raise WriteEffectValidationError(
                "可撤销 effect 必须记录 version_before 与 version_after"
            )
        if version_after <= version_before:
            raise WriteEffectValidationError(
                "可撤销 effect 的 version_after 必须大于 version_before"
            )

    effect = AgentWriteEffect(
        run_id=run_id,
        tool_call_id=tool_call_id,
        entity_type=entity_type,
        entity_id=entity_id,
        field_path=field_path,
        before_json=to_effect_json(before),
        after_json=to_effect_json(after),
        version_before=version_before,
        version_after=version_after,
        undoable=bool(undoable),
        receipt_message_id=receipt_message_id,
    )
    db.add(effect)
    await db.flush()
    return effect


async def attach_receipt(
    db: AsyncSession,
    *,
    effect_ids: list[str],
    receipt_message_id: str,
) -> list[AgentWriteEffect]:
    """把一条回执消息关联到 effect 列表（同事务）；校验同会话归属。"""
    message = await db.get(AgentMessage, receipt_message_id)
    if message is None:
        raise WriteEffectValidationError(
            "回执消息不存在",
            code="write_effect_receipt_mismatch",
            details={"receipt_message_id": receipt_message_id},
        )
    out: list[AgentWriteEffect] = []
    for effect_id in effect_ids:
        effect = await db.get(AgentWriteEffect, effect_id)
        if effect is None:
            raise WriteEffectNotFoundError(
                f"effect 不存在: {effect_id}", details={"effect_id": effect_id}
            )
        run = await db.get(AgentRun, effect.run_id)
        if run is None or run.session_id != message.session_id:
            raise WriteEffectValidationError(
                "回执消息与 effect 不属于同一会话",
                code="write_effect_receipt_mismatch",
                details={"effect_id": effect_id, "receipt_message_id": receipt_message_id},
            )
        effect.receipt_message_id = receipt_message_id
        out.append(effect)
    await db.flush()
    return out


async def get_effect(db: AsyncSession, effect_id: str) -> AgentWriteEffect | None:
    return await db.get(AgentWriteEffect, effect_id)


async def get_effect_for_user(
    db: AsyncSession, effect_id: str, *, user_id: str
) -> AgentWriteEffect | None:
    stmt = (
        select(AgentWriteEffect)
        .join(AgentRun, AgentRun.id == AgentWriteEffect.run_id)
        .where(
            AgentWriteEffect.id == effect_id,
            AgentRun.user_id == user_id,
        )
    )
    return (await db.scalars(stmt)).first()


async def resolve_effect_scope(
    db: AsyncSession, effect_id: str, user_id: str
) -> dict[str, Any]:
    """给命令分发器解析 effect 所属 run 的 book/thread/session 作用域。"""
    stmt = (
        select(AgentWriteEffect, AgentRun)
        .join(AgentRun, AgentRun.id == AgentWriteEffect.run_id)
        .where(
            AgentWriteEffect.id == effect_id,
            AgentRun.user_id == user_id,
        )
    )
    row = (await db.execute(stmt)).first()
    if row is None:
        raise WriteEffectNotFoundError(
            f"写 effect 不存在或不属于当前用户: {effect_id}",
            details={"effect_id": effect_id},
        )
    _effect, run = row
    return {
        "novel_id": run.novel_id,
        "thread_key": run.thread_key,
        "session_id": run.session_id,
    }


def effect_to_dict(effect: AgentWriteEffect) -> dict[str, Any]:
    """审计视图：解析 before/after、给出 undo 是否可用与不可用原因。"""
    adapter = get_adapter(effect.entity_type)
    if effect.undone_at is not None:
        available, reason = False, "effect_already_undone"
    elif not effect.undoable:
        available, reason = False, "not_undoable"
    elif adapter is None:
        available, reason = False, "adapter_missing"
    elif not adapter.supports_field(effect.field_path):
        available, reason = False, "field_not_supported"
    else:
        available, reason = True, None
    return {
        "id": effect.id,
        "run_id": effect.run_id,
        "tool_call_id": effect.tool_call_id,
        "entity_type": effect.entity_type,
        "entity_id": effect.entity_id,
        "field_path": effect.field_path,
        "before": from_effect_json(effect.before_json),
        "after": from_effect_json(effect.after_json),
        "version_before": effect.version_before,
        "version_after": effect.version_after,
        "undoable": bool(effect.undoable),
        "receipt_message_id": effect.receipt_message_id,
        "undone_at": _iso(effect.undone_at),
        "created_at": _iso(effect.created_at),
        "undo_available": available,
        "undo_unavailable_reason": reason,
    }


async def list_effects(
    db: AsyncSession,
    *,
    run_id: str | None = None,
    entity_type: str | None = None,
    entity_id: str | None = None,
    receipt_message_id: str | None = None,
    include_undone: bool = True,
    limit: int = DEFAULT_LIST_LIMIT,
) -> list[AgentWriteEffect]:
    """按 run/实体/回执查询 effect（审计、回执渲染用）。"""
    try:
        lim = int(limit)
    except (TypeError, ValueError):
        lim = DEFAULT_LIST_LIMIT
    lim = max(1, min(lim, MAX_LIST_LIMIT))
    stmt = select(AgentWriteEffect)
    if run_id is not None:
        stmt = stmt.where(AgentWriteEffect.run_id == run_id)
    if entity_type is not None:
        stmt = stmt.where(AgentWriteEffect.entity_type == entity_type)
    if entity_id is not None:
        stmt = stmt.where(AgentWriteEffect.entity_id == entity_id)
    if receipt_message_id is not None:
        stmt = stmt.where(AgentWriteEffect.receipt_message_id == receipt_message_id)
    if not include_undone:
        stmt = stmt.where(AgentWriteEffect.undone_at.is_(None))
    stmt = stmt.order_by(AgentWriteEffect.created_at, AgentWriteEffect.id).limit(lim)
    return list((await db.scalars(stmt)).all())


async def emit_effect_event(
    db: AsyncSession,
    effect: AgentWriteEffect,
    *,
    run: AgentRun | None = None,
) -> Any:
    """在 run 的会话里追加 ``write.effect`` 事件（与业务写同事务）。"""
    if run is None:
        run = await db.get(AgentRun, effect.run_id)
    if run is None:
        raise WriteEffectNotFoundError(
            f"effect 所属 run 不存在: {effect.run_id}",
            code="run_not_found",
            details={"run_id": effect.run_id},
        )
    # 时间线锚点由服务端给出：普通写工具的回执 message 或 adopt 产物所属
    # message；前端不再按 tool_call_id 前缀/运行时刻猜这张 effect 卡挂在哪。
    anchor_message_id = effect.receipt_message_id
    if not anchor_message_id and effect.tool_call_id:
        if effect.tool_call_id.startswith("adopt:"):
            artifact = await db.get(
                AgentArtifact, effect.tool_call_id.split(":", 1)[1]
            )
            anchor_message_id = artifact.message_id if artifact is not None else None
        else:
            anchor_message_id = await db.scalar(
                select(AgentMessage.id)
                .where(
                    AgentMessage.run_id == effect.run_id,
                    AgentMessage.tool_call_id == effect.tool_call_id,
                    AgentMessage.kind == "tool_call",
                )
                .limit(1)
            )
    payload = {
        "effect_id": effect.id,
        "run_id": effect.run_id,
        "tool_call_id": effect.tool_call_id,
        "timeline_anchor": {
            "run_id": effect.run_id,
            "message_id": anchor_message_id,
            "tool_call_id": effect.tool_call_id,
            "order_key": f"write_effect:{effect.id}",
        },
        "entity_type": effect.entity_type,
        "entity_id": effect.entity_id,
        "field_path": effect.field_path,
        "before": from_effect_json(effect.before_json),
        "after": from_effect_json(effect.after_json),
        "version_before": effect.version_before,
        "version_after": effect.version_after,
        "undoable": bool(effect.undoable),
        "receipt_message_id": effect.receipt_message_id,
    }
    return await repo.append_event(
        db,
        run.session_id,
        event_type=EVENT_WRITE_EFFECT,
        payload_json=payload,
        run_id=run.id,
        user_id=run.user_id,
    )


# ── 版本保护撤销 ──────────────────────────────────────────────────────


async def undo_effect(
    db: AsyncSession,
    *,
    effect_id: str,
    user_id: str,
    expected_version: int | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """服务端版本保护的撤销（只 flush，不 commit；失败时调用方必须回滚）。

    顺序：归属 → 已撤销/不可撤销/版本前置 → adapter 读当前值/版本 → 条件占用
    effect → adapter 版本保护恢复 → 回执消息 + 事件。
    """
    effect = await get_effect_for_user(db, effect_id, user_id=user_id)
    if effect is None:
        raise WriteEffectNotFoundError(
            f"写 effect 不存在或不属于当前用户: {effect_id}",
            details={"effect_id": effect_id},
        )
    run = await db.get(AgentRun, effect.run_id)
    if run is None:
        raise WriteEffectNotFoundError(
            "写 effect 所属的 run 不存在",
            code="run_not_found",
            details={"effect_id": effect_id, "run_id": effect.run_id},
        )
    if effect.undone_at is not None:
        raise WriteEffectAlreadyUndoneError(
            "这条写入已经撤销过了，不会再次执行。",
            details={
                "effect_id": effect.id,
                "undone_at": _iso(effect.undone_at),
            },
        )
    if not effect.undoable:
        raise WriteEffectNotUndoableError(
            "这次写入已标记为不可撤销，没有可用的撤销命令。",
            details={
                "effect_id": effect.id,
                "entity_type": effect.entity_type,
                "field_path": effect.field_path,
                "reason": "marked_not_undoable",
            },
        )
    adapter = get_adapter(effect.entity_type)
    if adapter is None:
        raise WriteEffectNotUndoableError(
            "这个实体还没有接入写 effect adapter，不能自动撤销。",
            details={
                "effect_id": effect.id,
                "entity_type": effect.entity_type,
                "reason": "adapter_missing",
            },
        )
    if not adapter.supports_field(effect.field_path):
        raise WriteEffectNotUndoableError(
            "这个字段还没有接入写 effect adapter，不能自动撤销。",
            details={
                "effect_id": effect.id,
                "entity_type": effect.entity_type,
                "field_path": effect.field_path,
                "reason": "field_not_supported",
            },
        )
    if expected_version is not None and expected_version != effect.version_after:
        raise WriteEffectConflictError(
            "版本校验不匹配，这次撤销依据的写入版本已不是当前版本；当前内容没有被覆盖。",
            details={
                "effect_id": effect.id,
                "reason": "expected_version_mismatch",
                "expected_version": expected_version,
                "effect_version_after": effect.version_after,
            },
        )
    if effect.version_after is None:
        raise WriteEffectConflictError(
            "这条写入没有记录实体版本，不能用版本保护撤销；当前内容没有被覆盖。",
            details={"effect_id": effect.id, "reason": "version_missing"},
        )

    before = from_effect_json(effect.before_json)
    after = from_effect_json(effect.after_json)
    try:
        state = await adapter.read_field(
            db,
            novel_id=run.novel_id,
            entity_id=effect.entity_id,
            field_path=effect.field_path,
        )
    except WriteEffectConflictError as exc:
        exc.details.setdefault("effect_id", effect.id)
        raise
    if state.version is None or state.version != effect.version_after:
        raise WriteEffectConflictError(
            "这个字段在你之后又被修改过，不能再撤销这次更新；当前内容没有被覆盖。",
            details={
                "effect_id": effect.id,
                "reason": "version_mismatch",
                "expected_version": effect.version_after,
                "current_version": state.version,
            },
        )
    if not _same_value(state.value, after):
        raise WriteEffectConflictError(
            "这个字段在你之后又被修改过，不能再撤销这次更新；当前内容没有被覆盖。",
            details={
                "effect_id": effect.id,
                "reason": "value_mismatch",
                "expected_version": effect.version_after,
                "current_version": state.version,
            },
        )

    undone_at = now or _utcnow()
    claim = await db.execute(
        update(AgentWriteEffect)
        .where(
            AgentWriteEffect.id == effect.id,
            AgentWriteEffect.undone_at.is_(None),
        )
        .values(undone_at=undone_at)
    )
    if (claim.rowcount or 0) != 1:
        raise WriteEffectAlreadyUndoneError(
            "这条写入已经撤销过了，不会再次执行。",
            details={"effect_id": effect.id, "reason": "concurrent_claim_lost"},
        )
    await db.refresh(effect)

    new_version = await adapter.restore_field(
        db,
        novel_id=run.novel_id,
        entity_id=effect.entity_id,
        field_path=effect.field_path,
        before=before,
        after=after,
        expected_version=effect.version_after,
    )

    receipt_payload = {
        "kind": MESSAGE_KIND_WRITE_EFFECT_UNDO,
        "effect_id": effect.id,
        "undo_of_effect_id": effect.id,
        "run_id": run.id,
        "entity_type": effect.entity_type,
        "entity_id": effect.entity_id,
        "field_path": effect.field_path,
        "restored": before,
        "replaced": after,
        "version_before": effect.version_after,
        "version_after": new_version,
        "effect_version_before": effect.version_before,
        "effect_version_after": effect.version_after,
    }
    message = await repo.append_message(
        db,
        run.session_id,
        role="assistant",
        kind=MESSAGE_KIND_WRITE_EFFECT_UNDO,
        content="已撤销助手这次更新，字段已恢复为更新前的值。",
        payload_json=receipt_payload,
        run_id=run.id,
        user_id=user_id,
    )
    event_payload = {
        **receipt_payload,
        "undo_receipt_message_id": message.id,
    }
    event = await repo.append_event(
        db,
        run.session_id,
        event_type=EVENT_WRITE_EFFECT_UNDONE,
        payload_json=event_payload,
        run_id=run.id,
        user_id=user_id,
    )
    await db.flush()
    return {
        "ok": True,
        "outcome": "undone",
        "effect_id": effect.id,
        "entity_type": effect.entity_type,
        "entity_id": effect.entity_id,
        "field_path": effect.field_path,
        "before": before,
        "after": after,
        "restored": before,
        # 撤销这一次操作的版本前后（进入前是原写入的 version_after）。
        "version_before": effect.version_after,
        "version_after": new_version,
        "undo_version": effect.version_after,
        # 原写入 effect 记录的两端版本，供审计对账。
        "effect_version_before": effect.version_before,
        "effect_version_after": effect.version_after,
        "receipt_message_id": message.id,
        "event_id": event.id,
        "event_seq": event.session_seq,
        "undone_at": _iso(undone_at),
    }


__all__ = [
    "EVENT_WRITE_EFFECT",
    "EVENT_WRITE_EFFECT_UNDONE",
    "MESSAGE_KIND_WRITE_EFFECT_UNDO",
    "EntityFieldState",
    "WriteEffectAdapter",
    "WriteEffectAlreadyUndoneError",
    "WriteEffectConflictError",
    "WriteEffectError",
    "WriteEffectNotFoundError",
    "WriteEffectNotUndoableError",
    "WriteEffectValidationError",
    "attach_receipt",
    "effect_to_dict",
    "emit_effect_event",
    "from_effect_json",
    "get_adapter",
    "get_effect",
    "get_effect_for_user",
    "list_effects",
    "record_effect",
    "register_adapter",
    "registered_entity_types",
    "resolve_effect_scope",
    "supports_effect",
    "to_effect_json",
    "undo_effect",
    "unregister_adapter",
]
