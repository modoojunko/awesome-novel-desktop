"""c-agent-runtime-sqlite 1.10：``agent_backup_bindings`` 幂等映射与重映射原语。

职责边界（**不**做完整备份序列化、KMS、导入包解析、文件/DB 事务整体编排、
HTTP 路由/导入器）：3.x 负责读取/写入备份内容；本模块只提供恢复所需的
幂等身份映射、线程/会话目标与归属引用重绑、失效目标探测和清理辅助。

身份与幂等
----------

绑定身份是数据库唯一键 ``(backup_origin_id, kind, source_id)``。同一身份：

- 首次 ``register_binding`` 写入并返回 ``created=True``；
- 同账号同目标书、同目标 id 再次注册返回原行（``created=False``），不新增；
- 已存在且目标 id 不同 -> :class:`BackupBindingConflictError`；
- 已存在但属于其他账号/目标书 -> :class:`BackupBindingOwnershipError`，
  本模块所有按用户查询的接口都不会把别人的 target_id 返回给调用方；
- 历史行 ``target_id`` 为空时，允许同归属调用补全一次（``completed=True``）；
- ``IntegrityError`` 在 SAVEPOINT 内处理并回读先到者，因此并发写唯一冲突
  安全（失败方要么读到同一绑定返回已绑定，要么得到冲突，由调用方跳过该项）；
- 所有函数只 ``flush`` 不 ``commit``。恢复失败时调用方回滚事务即可丢弃
  映射与业务行；重试时该身份不存在，重新注册成功。

``backup_origin_id``
--------------------

完整备份 manifest 必须保存稳定的来源 id（:func:`new_backup_origin_id` 生成
``bkp_`` + 32 hex，或调用方传入 1..64 字符、无控制字符/首尾空白的字符串）。
同一份备份无论导入多少次都传同一个 origin；不同备份彼此独立。不要用
“本次恢复目标 id”或时间戳充当 origin，否则重复恢复不会幂等。

恢复调用顺序（3.6/3.x）
-----------------------

1. 恢复目标书（可能是同名新建的《书名（备份）》），得到 ``novel_id``。
2. ``resolve_target_thread(backup_origin_id, user_id, source_novel_id,
   novel_id, thread_key)``：不存在则创建线程（``queue_state='queued'``）
   并登记 ``kind='thread'`` 映射；已存在则**不**改 current/queue。
   线程映射的 ``source_id`` 是 ``source_novel_id:thread_key``，因为
   thread_key 只在书内唯一，不能直接当作跨备份的全局来源 id。
3. ``ensure_restored_session(...)``：首次创建 session 并登记
   ``kind='session'`` 映射；二次恢复/并发恢复返回已有 session（跳过）。
   目标线程若在本机原本就存在（没有本 origin 的 thread 映射），恢复会话
   一律写 ``archived_at``；不会改线程 current。
4. 恢复完该线程的会话后 ``finalize_restored_thread(...,
   source_current_session_id=备份当前会话来源 id)``：仅对由本 origin
   创建且 current 仍为空的新线程设置当前会话；来源当前会话未恢复/已清空
   时回退到本 origin 在本线程恢复的最近会话（created_at DESC, id DESC）。
   已存在线程、已被用户切换过指针的线程永不覆盖。
5. message/artifact/compaction/book_memory/book_decision/interaction 等
   继续用泛型 :func:`get_binding` / :func:`register_binding`：写入新目标行
   与绑定必须放同一事务；插入前 ``get_binding`` 命中即跳过，不要覆盖本机。
6. 审批/确认卡的用户/书/session/message 归属重绑用
   :func:`resolve_restored_references`：user_id/novel_id 取恢复目标，
   thread_key 保留，session/message 查映射并校验归属/清空墓碑；无法映射
   返回 ``unresolved`` 或抛明确错误，调用方计未完成、不得写孤儿。

失效目标
--------

- 已删除书（novel 不存在/不属于当前用户）：``BackupTargetUnavailableError``
  code ``novel_not_found`` / ``novel_owner_mismatch``。
- 已清空会话：``inspect_restored_session`` 返回 ``cleared`` 标记；
  ``ensure_restored_session`` / 引用解析抛 ``session_cleared``，不会复活墓碑。
- 映射存在但目标行不见：``missing`` / ``session_missing`` / ``thread_missing``。
- 线程映射存在但线程被清理：``thread_missing``（先清理绑定再恢复，避免
  用悬挂映射静默重建）。

清理/改名
---------

- 删书（清理矩阵中的目标书绑定）：:func:`delete_bindings_for_novel`。
- 删账号：:func:`delete_bindings_for_account`（已有 account 清理服务也按
  ``user_id`` 全删 ``agent_backup_bindings``）。
- 新书换 id（如恢复后重命名/换新书 id）：:func:`rebind_bindings_to_novel`，
  同步 ``novel_id`` 与 ``kind='novel'`` 的 target_id；按
  ``(user_id, backup_origin_id, kind, source_id)`` 查询用 :func:`list_bindings`。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import and_, delete, func, or_, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from assistant import agent_repository as repo
from assistant.agent_repository import AgentConflictError, AgentRepositoryError
from models.agent_runtime import (
    AgentBackupBinding,
    AgentMessage,
    AgentSession,
    AgentThread,
)
from models.project import Novel

# ── 常量 ────────────────────────────────────────────────────────────

KIND_NOVEL = "novel"
KIND_THREAD = "thread"
KIND_SESSION = "session"
KIND_MESSAGE = "message"
KIND_ARTIFACT = "artifact"
KIND_APPROVAL = "approval"
KIND_INTERACTION = "interaction"
KIND_COMPACTION = "compaction"
KIND_BOOK_AGENT_MEMORY = "book_agent_memory"
KIND_BOOK_DECISION = "book_decision"
KIND_WRITER_PROFILE = "writer_profile"

#: 备份恢复涉及的 ID/记录类别白名单。新增类别必须显式加到这里并补测试。
BINDING_KINDS: tuple[str, ...] = (
    KIND_NOVEL,
    KIND_THREAD,
    KIND_SESSION,
    KIND_MESSAGE,
    KIND_ARTIFACT,
    KIND_APPROVAL,
    KIND_INTERACTION,
    KIND_COMPACTION,
    KIND_BOOK_AGENT_MEMORY,
    KIND_BOOK_DECISION,
    KIND_WRITER_PROFILE,
)

BACKUP_ORIGIN_PREFIX = "bkp_"
MAX_BACKUP_ORIGIN_LEN = 64
MAX_SOURCE_ID_LEN = 128
MAX_TARGET_ID_LEN = 128
MAX_PAGE_LIMIT = 1000

#: ``inspect_restored_session`` 的状态标记。
SESSION_TARGET_UNMAPPED = "unmapped"
SESSION_TARGET_OK = "ok"
SESSION_TARGET_MISSING = "missing"
SESSION_TARGET_CLEARED = "cleared"
SESSION_TARGET_OWNER_MISMATCH = "owner_mismatch"
SESSION_TARGET_THREAD_MISMATCH = "thread_mismatch"

_SESSION_STATUS_ERROR_CODES = {
    SESSION_TARGET_UNMAPPED: "session_unmapped",
    SESSION_TARGET_MISSING: "session_missing",
    SESSION_TARGET_CLEARED: "session_cleared",
    SESSION_TARGET_OWNER_MISMATCH: "session_owner_mismatch",
    SESSION_TARGET_THREAD_MISMATCH: "session_thread_mismatch",
}

_UNSET: Any = object()


# ── 异常 ────────────────────────────────────────────────────────────


class BackupBindingError(AgentRepositoryError):
    """备份映射/重映射基础异常。"""


class BackupBindingValidationError(BackupBindingError, ValueError):
    """origin/kind/source/target 非法。"""


class BackupBindingConflictError(AgentConflictError):
    """同一身份已有不同目标，或并发写冲突后无法收敛。"""


class BackupBindingOwnershipError(BackupBindingConflictError):
    """同一身份已被其他账号或目标书占用（不泄漏对方 target）。"""


class BackupBindingNotFoundError(BackupBindingError):
    """要求的映射不存在。"""

    def __init__(
        self, message: str = "备份映射不存在", *, code: str = "not_found"
    ) -> None:
        super().__init__(message)
        self.code = code


class BackupTargetUnavailableError(BackupBindingError):
    """映射目标或恢复目标不可用（已删除书/已清空会话/缺失行等）。"""

    def __init__(self, code: str, message: str | None = None) -> None:
        super().__init__(message or f"备份恢复目标不可用: {code}")
        self.code = code


class _ConcurrentSessionRestore(Exception):
    """内部信号：注册时发现另一恢复者已抢先绑定 session。"""


# ── 返回结构 ────────────────────────────────────────────────────────


@dataclass(frozen=True)
class BindingResult:
    binding: AgentBackupBinding
    created: bool
    completed: bool = False

    @property
    def outcome(self) -> str:
        if self.created:
            return "created"
        if self.completed:
            return "completed"
        return "already_bound"

    @property
    def target_id(self) -> str | None:
        return self.binding.target_id


@dataclass(frozen=True)
class ThreadRestoreResult:
    thread: AgentThread
    binding: AgentBackupBinding | None
    created: bool
    current_session_changed: bool

    @property
    def current_session_id(self) -> str | None:
        return self.thread.current_session_id


@dataclass(frozen=True)
class SessionTargetStatus:
    status: str
    binding: AgentBackupBinding | None = None
    session: AgentSession | None = None
    target_id: str | None = None


@dataclass(frozen=True)
class SessionRestoreResult:
    session: AgentSession
    binding: AgentBackupBinding
    created: bool

    @property
    def already_restored(self) -> bool:
        return not self.created


@dataclass(frozen=True)
class RestoredReferences:
    user_id: str
    novel_id: str
    thread_key: str | None
    session_id: str | None
    message_id: str | None
    unresolved: tuple[str, ...] = ()

    @property
    def resolved(self) -> bool:
        return not self.unresolved


# ── 校验 / origin ───────────────────────────────────────────────────


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _new_id() -> str:
    return str(uuid.uuid4())


async def _ensure_savepoint_transaction(db: AsyncSession) -> None:
    """SQLite 在还没有真实 BEGIN 时发 SAVEPOINT 会丢失外层回滚语义。

    SQLAlchemy 的逻辑事务在只做过 SELECT 时可能已经“开始”，但 pysqlite
    仍在 autocommit（``driver_connection.in_transaction`` 为 False）：此时
    SAVEPOINT 由 SQLite 隐式开启并在 RELEASE 后提交，调用方随后 rollback
    也无法撤销本服务的写入。发 SAVEPOINT 前补一个真实 BEGIN，保证
    “恢复失败回滚、重试幂等”成立。已有真实写事务时不做任何事。
    """
    connection = await db.connection()
    if connection.dialect.name != "sqlite":
        return
    raw = await connection.get_raw_connection()
    in_transaction = getattr(raw.driver_connection, "in_transaction", None)
    if in_transaction is False:
        await db.execute(text("BEGIN"))


def _check_text(
    name: str,
    value: Any,
    *,
    max_len: int,
    allow_empty: bool = False,
) -> str:
    if not isinstance(value, str):
        raise BackupBindingValidationError(f"{name} 必须是字符串")
    if not value:
        if allow_empty:
            return value
        raise BackupBindingValidationError(f"{name} 不能为空")
    if value != value.strip():
        raise BackupBindingValidationError(f"{name} 不能有首尾空白")
    if len(value) > max_len:
        raise BackupBindingValidationError(f"{name} 超过 {max_len} 字符")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise BackupBindingValidationError(f"{name} 不能含控制字符")
    return value


def validate_backup_origin_id(value: Any) -> str:
    """校验调用方提供的稳定备份来源 id（1..64 字符）。"""
    return _check_text("backup_origin_id", value, max_len=MAX_BACKUP_ORIGIN_LEN)


def validate_binding_kind(kind: Any) -> str:
    """校验绑定类别在明确白名单内。"""
    if not isinstance(kind, str) or kind not in BINDING_KINDS:
        raise BackupBindingValidationError(f"不支持的备份映射类别: {kind!r}")
    return kind


def new_backup_origin_id() -> str:
    """生成一个稳定备份来源 id；调用方应把它写入 manifest 并在各次恢复复用。"""
    return f"{BACKUP_ORIGIN_PREFIX}{uuid.uuid4().hex}"


def _validate_user_id(user_id: Any) -> str:
    return _check_text("user_id", user_id, max_len=64)


def _validate_novel_id(novel_id: Any) -> str:
    return _check_text("novel_id", novel_id, max_len=36)


def _validate_source_id(source_id: Any) -> str:
    return _check_text("source_id", source_id, max_len=MAX_SOURCE_ID_LEN)


def _validate_target_id(target_id: Any) -> str:
    return _check_text("target_id", target_id, max_len=MAX_TARGET_ID_LEN)


def _validate_session_id(session_id: Any) -> str:
    return _check_text("session_id", session_id, max_len=36)


def _validate_thread_key(thread_key: Any) -> str:
    return _check_text("thread_key", thread_key, max_len=64)


def _validate_page_cursor(page_cursor: Any) -> str:
    if not isinstance(page_cursor, str):
        raise BackupBindingValidationError("page_cursor 必须是字符串")
    if len(page_cursor) > 255:
        raise BackupBindingValidationError("page_cursor 超过 255 字符")
    return page_cursor


def thread_binding_source_id(source_novel_id: str, thread_key: str) -> str:
    """线程的全局来源 id：``source_novel_id:thread_key``（thread_key 书内唯一）。

    不能只用 thread_key 当 source_id：同一份备份的多本书都可能有 ``tab`` 线程，
    会撞唯一键 ``(backup_origin_id, kind, source_id)``。
    """
    source = _check_text("source_novel_id", source_novel_id, max_len=MAX_SOURCE_ID_LEN)
    key = _validate_thread_key(thread_key)
    value = f"{source}:{key}"
    if len(value) > MAX_SOURCE_ID_LEN:
        raise BackupBindingValidationError("线程来源 id 超过 128 字符")
    return value


# ── 绑定 CRUD：幂等注册 / 查询 / 删除 / 清理 ────────────────────────


async def _select_binding_by_identity(
    db: AsyncSession, *, backup_origin_id: str, kind: str, source_id: str
) -> AgentBackupBinding | None:
    stmt = (
        select(AgentBackupBinding)
        .where(
            AgentBackupBinding.backup_origin_id == backup_origin_id,
            AgentBackupBinding.kind == kind,
            AgentBackupBinding.source_id == source_id,
        )
        .limit(1)
    )
    return (await db.scalars(stmt)).first()


async def _existing_registration_result(
    db: AsyncSession,
    existing: AgentBackupBinding,
    *,
    user_id: str,
    novel_id: str | None,
    target_id: str,
) -> BindingResult:
    if existing.user_id != user_id or existing.novel_id != novel_id:
        raise BackupBindingOwnershipError("该备份映射已归属其他账号或目标书")
    if existing.target_id == target_id:
        return BindingResult(existing, created=False)
    if existing.target_id is None:
        # 兼容历史上 target_id 为空的占位行：只允许同归属补全一次，CAS 防并发。
        result = await db.execute(
            update(AgentBackupBinding)
            .where(
                AgentBackupBinding.id == existing.id,
                AgentBackupBinding.user_id == user_id,
                AgentBackupBinding.target_id.is_(None),
            )
            .values(target_id=target_id)
            .execution_options(synchronize_session=False)
        )
        if (result.rowcount or 0) == 1:
            existing.target_id = target_id
            await db.flush()
            return BindingResult(existing, created=False, completed=True)
        await db.refresh(existing)
        if existing.target_id == target_id:
            return BindingResult(existing, created=False)
        if existing.target_id is None:
            raise BackupBindingConflictError("备份映射补全发生并发冲突，请重试")
    raise BackupBindingConflictError("同一备份来源已绑定到其它目标")


async def register_binding(
    db: AsyncSession,
    *,
    backup_origin_id: str,
    kind: str,
    source_id: str,
    target_id: str,
    user_id: str,
    novel_id: str | None = None,
) -> BindingResult:
    """幂等注册一条映射；同身份同目标返回原行，不同目标/归属冲突。

    并发 insert 的唯一约束冲突在 SAVEPOINT 内处理：回读先到者，按其归属和
    target 判定为已绑定或抛冲突。只 ``flush``，不 ``commit``。
    """
    origin = validate_backup_origin_id(backup_origin_id)
    kind_value = validate_binding_kind(kind)
    source = _validate_source_id(source_id)
    target = _validate_target_id(target_id)
    user = _validate_user_id(user_id)
    novel = _validate_novel_id(novel_id) if novel_id is not None else None

    existing = await _select_binding_by_identity(
        db, backup_origin_id=origin, kind=kind_value, source_id=source
    )
    if existing is not None:
        return await _existing_registration_result(
            db, existing, user_id=user, novel_id=novel, target_id=target
        )

    row = AgentBackupBinding(
        id=_new_id(),
        backup_origin_id=origin,
        user_id=user,
        novel_id=novel,
        kind=kind_value,
        source_id=source,
        target_id=target,
    )
    await _ensure_savepoint_transaction(db)
    try:
        async with db.begin_nested():
            db.add(row)
            await db.flush()
    except IntegrityError:
        if row in db:
            db.expunge(row)
        existing = await _select_binding_by_identity(
            db, backup_origin_id=origin, kind=kind_value, source_id=source
        )
        if existing is None:
            raise
        return await _existing_registration_result(
            db, existing, user_id=user, novel_id=novel, target_id=target
        )
    return BindingResult(row, created=True)


async def get_binding(
    db: AsyncSession,
    *,
    backup_origin_id: str,
    kind: str,
    source_id: str,
    user_id: str,
    novel_id: Any = _UNSET,
) -> AgentBackupBinding | None:
    """按身份查询；只返回属于 ``user_id`` 的映射（别人的视为不存在）。

    ``novel_id`` 省略=不限目标书；传 ``None``=只查账号级映射（无目标书）；
    传书 id=只查该书映射。
    """
    origin = validate_backup_origin_id(backup_origin_id)
    kind_value = validate_binding_kind(kind)
    source = _validate_source_id(source_id)
    user = _validate_user_id(user_id)
    row = await _select_binding_by_identity(
        db, backup_origin_id=origin, kind=kind_value, source_id=source
    )
    if row is None or row.user_id != user:
        return None
    if novel_id is not _UNSET:
        if novel_id is None:
            if row.novel_id is not None:
                return None
        else:
            novel = _validate_novel_id(novel_id)
            if row.novel_id != novel:
                return None
    return row


async def require_binding(
    db: AsyncSession,
    *,
    backup_origin_id: str,
    kind: str,
    source_id: str,
    user_id: str,
    novel_id: Any = _UNSET,
) -> AgentBackupBinding:
    row = await get_binding(
        db,
        backup_origin_id=backup_origin_id,
        kind=kind,
        source_id=source_id,
        user_id=user_id,
        novel_id=novel_id,
    )
    if row is None:
        raise BackupBindingNotFoundError(
            f"备份映射不存在: {kind}/{source_id}", code="binding_not_found"
        )
    return row


async def resolve_target_id(
    db: AsyncSession,
    *,
    backup_origin_id: str,
    kind: str,
    source_id: str,
    user_id: str,
    novel_id: Any = _UNSET,
) -> str | None:
    """同账号映射的 target_id；未映射/属于别人/未完成映射返回 None。"""
    row = await get_binding(
        db,
        backup_origin_id=backup_origin_id,
        kind=kind,
        source_id=source_id,
        user_id=user_id,
        novel_id=novel_id,
    )
    return row.target_id if row is not None and row.target_id else None


async def require_target_id(
    db: AsyncSession,
    *,
    backup_origin_id: str,
    kind: str,
    source_id: str,
    user_id: str,
    novel_id: Any = _UNSET,
) -> str:
    target = await resolve_target_id(
        db,
        backup_origin_id=backup_origin_id,
        kind=kind,
        source_id=source_id,
        user_id=user_id,
        novel_id=novel_id,
    )
    if target is None:
        raise BackupBindingNotFoundError(
            f"备份映射不存在或目标未完成: {kind}/{source_id}",
            code=f"{kind}_unmapped",
        )
    return target


def _binding_filter_conditions(
    *,
    user_id: str,
    novel_id: Any = _UNSET,
    backup_origin_id: str | None = None,
    kind: str | None = None,
    source_id: str | None = None,
    target_id: str | None = None,
) -> list[Any]:
    conditions: list[Any] = [AgentBackupBinding.user_id == _validate_user_id(user_id)]
    if novel_id is not _UNSET:
        if novel_id is None:
            conditions.append(AgentBackupBinding.novel_id.is_(None))
        else:
            conditions.append(
                AgentBackupBinding.novel_id == _validate_novel_id(novel_id)
            )
    if backup_origin_id is not None:
        conditions.append(
            AgentBackupBinding.backup_origin_id
            == validate_backup_origin_id(backup_origin_id)
        )
    if kind is not None:
        conditions.append(AgentBackupBinding.kind == validate_binding_kind(kind))
    if source_id is not None:
        conditions.append(
            AgentBackupBinding.source_id == _validate_source_id(source_id)
        )
    if target_id is not None:
        conditions.append(
            AgentBackupBinding.target_id == _validate_target_id(target_id)
        )
    return conditions


async def list_bindings(
    db: AsyncSession,
    *,
    user_id: str,
    novel_id: Any = _UNSET,
    backup_origin_id: str | None = None,
    kind: str | None = None,
    source_id: str | None = None,
    target_id: str | None = None,
    limit: int | None = None,
    offset: int = 0,
) -> list[AgentBackupBinding]:
    """按用户 + 书/origin/kind/source/target 查询；结果永不含其他账号。"""
    if offset < 0:
        raise BackupBindingValidationError("offset 不能为负")
    conditions = _binding_filter_conditions(
        user_id=user_id,
        novel_id=novel_id,
        backup_origin_id=backup_origin_id,
        kind=kind,
        source_id=source_id,
        target_id=target_id,
    )
    stmt = (
        select(AgentBackupBinding)
        .where(*conditions)
        .order_by(AgentBackupBinding.created_at.asc(), AgentBackupBinding.id.asc())
    )
    if limit is not None:
        if isinstance(limit, bool) or limit <= 0 or limit > MAX_PAGE_LIMIT:
            raise BackupBindingValidationError(f"limit 必须在 1..{MAX_PAGE_LIMIT}")
        stmt = stmt.limit(limit)
    if offset:
        stmt = stmt.offset(offset)
    return list((await db.scalars(stmt)).all())


async def count_bindings(
    db: AsyncSession,
    *,
    user_id: str,
    novel_id: Any = _UNSET,
    backup_origin_id: str | None = None,
    kind: str | None = None,
    source_id: str | None = None,
    target_id: str | None = None,
) -> int:
    conditions = _binding_filter_conditions(
        user_id=user_id,
        novel_id=novel_id,
        backup_origin_id=backup_origin_id,
        kind=kind,
        source_id=source_id,
        target_id=target_id,
    )
    value = await db.scalar(
        select(func.count()).select_from(AgentBackupBinding).where(*conditions)
    )
    return int(value or 0)


async def _delete_binding_where(db: AsyncSession, *conditions: Any) -> int:
    result = await db.execute(
        delete(AgentBackupBinding)
        .where(*conditions)
        .execution_options(synchronize_session="fetch")
    )
    return int(result.rowcount or 0)


async def delete_binding(
    db: AsyncSession,
    *,
    backup_origin_id: str,
    kind: str,
    source_id: str,
    user_id: str,
    novel_id: Any = _UNSET,
) -> bool:
    """按身份删除自己账号的映射；不属于该用户时返回 False 且不删。"""
    origin = validate_backup_origin_id(backup_origin_id)
    kind_value = validate_binding_kind(kind)
    source = _validate_source_id(source_id)
    user = _validate_user_id(user_id)
    conditions: list[Any] = [
        AgentBackupBinding.backup_origin_id == origin,
        AgentBackupBinding.kind == kind_value,
        AgentBackupBinding.source_id == source,
        AgentBackupBinding.user_id == user,
    ]
    if novel_id is not _UNSET:
        if novel_id is None:
            conditions.append(AgentBackupBinding.novel_id.is_(None))
        else:
            conditions.append(
                AgentBackupBinding.novel_id == _validate_novel_id(novel_id)
            )
    return (await _delete_binding_where(db, *conditions)) > 0


async def delete_bindings_for_novel(
    db: AsyncSession, *, user_id: str, novel_id: str
) -> int:
    """删书清理：删除该用户目标书绑定（含 kind=novel 指向该书的映射）。"""
    user = _validate_user_id(user_id)
    novel = _validate_novel_id(novel_id)
    condition = or_(
        AgentBackupBinding.novel_id == novel,
        and_(
            AgentBackupBinding.kind == KIND_NOVEL,
            AgentBackupBinding.target_id == novel,
        ),
    )
    return await _delete_binding_where(
        db, AgentBackupBinding.user_id == user, condition
    )


async def delete_bindings_for_account(db: AsyncSession, *, user_id: str) -> int:
    """删账号清理：删除该账号全部备份绑定（幂等，返回删除数）。"""
    user = _validate_user_id(user_id)
    return await _delete_binding_where(db, AgentBackupBinding.user_id == user)


async def delete_bindings_for_origin(
    db: AsyncSession,
    *,
    user_id: str,
    backup_origin_id: str,
    novel_id: Any = _UNSET,
    kind: str | None = None,
) -> int:
    """按 origin（可再按书/kind）清理某账号的历史恢复映射，幂等。"""
    conditions = _binding_filter_conditions(
        user_id=user_id,
        novel_id=novel_id,
        backup_origin_id=backup_origin_id,
        kind=kind,
    )
    return await _delete_binding_where(db, *conditions)


async def rebind_bindings_to_novel(
    db: AsyncSession,
    *,
    user_id: str,
    from_novel_id: str,
    to_novel_id: str,
    backup_origin_id: str | None = None,
) -> int:
    """新书换 id 后重绑该用户全部映射到新目标书（幂等，返回更新行数）。

    ``kind='novel'`` 的 target_id 一并从旧书 id 改成新书 id；其它 kind 的
    目标 id（session/message/...）不变，只改归属 ``novel_id``。
    """
    user = _validate_user_id(user_id)
    old_novel = _validate_novel_id(from_novel_id)
    new_novel = _validate_novel_id(to_novel_id)
    if old_novel == new_novel:
        return 0
    await require_target_novel(db, user_id=user, novel_id=new_novel)
    conditions: list[Any] = [
        AgentBackupBinding.user_id == user,
        AgentBackupBinding.novel_id == old_novel,
    ]
    if backup_origin_id is not None:
        conditions.append(
            AgentBackupBinding.backup_origin_id
            == validate_backup_origin_id(backup_origin_id)
        )
    rows = list((await db.scalars(select(AgentBackupBinding).where(*conditions))).all())
    for row in rows:
        row.novel_id = new_novel
        if row.kind == KIND_NOVEL and row.target_id == old_novel:
            row.target_id = new_novel
    if rows:
        await db.flush()
    return len(rows)


# ── 目标书 / 线程 / 会话原语 ────────────────────────────────────────


async def require_target_novel(
    db: AsyncSession, *, user_id: str, novel_id: str
) -> Novel:
    """确认恢复目标书仍存在且属于当前账号，否则抛明确失效错误。"""
    user = _validate_user_id(user_id)
    novel = _validate_novel_id(novel_id)
    row = await db.get(Novel, novel)
    if row is None:
        raise BackupTargetUnavailableError(
            "novel_not_found", f"恢复目标书不存在（可能已删除）: {novel}"
        )
    if row.user_id != user:
        raise BackupTargetUnavailableError(
            "novel_owner_mismatch", "恢复目标书不属于当前账号"
        )
    return row


async def _session_created_by_thread_restore(
    db: AsyncSession,
    *,
    backup_origin_id: str,
    user_id: str,
    novel_id: str,
    thread_key: str,
) -> bool:
    stmt = (
        select(AgentBackupBinding.id)
        .where(
            AgentBackupBinding.backup_origin_id == backup_origin_id,
            AgentBackupBinding.kind == KIND_THREAD,
            AgentBackupBinding.user_id == user_id,
            AgentBackupBinding.novel_id == novel_id,
            AgentBackupBinding.target_id == thread_key,
        )
        .limit(1)
    )
    return (await db.scalar(stmt)) is not None


async def _require_live_session_in_thread(
    db: AsyncSession,
    *,
    session_id: str,
    user_id: str,
    novel_id: str,
    thread_key: str,
) -> AgentSession:
    sid = _validate_session_id(session_id)
    session = await db.get(AgentSession, sid)
    if session is None:
        raise BackupTargetUnavailableError(
            "session_not_found", f"会话不存在（可能已清理）: {sid}"
        )
    if session.user_id != user_id or session.novel_id != novel_id:
        raise BackupTargetUnavailableError(
            "session_owner_mismatch", "会话不属于目标账号/书"
        )
    if session.cleared_at is not None:
        raise BackupTargetUnavailableError(
            "session_cleared", "会话已清空，不能作为恢复目标"
        )
    if session.thread_key != thread_key:
        raise BackupTargetUnavailableError(
            "session_thread_mismatch", "会话不属于目标线程"
        )
    return session


async def inspect_restored_session(
    db: AsyncSession,
    *,
    backup_origin_id: str,
    source_session_id: str,
    user_id: str,
    novel_id: str,
    thread_key: str | None = None,
) -> SessionTargetStatus:
    """探测 source session 的映射目标状态（不写库，不抛“已清空/缺失”）。

    返回标记：``unmapped`` / ``ok`` / ``missing`` / ``cleared`` /
    ``owner_mismatch`` / ``thread_mismatch``。目标书已删除/不属于该用户时
    直接抛 :class:`BackupTargetUnavailableError`（book 级错误无法映射）。
    """
    origin = validate_backup_origin_id(backup_origin_id)
    source = _validate_source_id(source_session_id)
    user = _validate_user_id(user_id)
    novel = _validate_novel_id(novel_id)
    await require_target_novel(db, user_id=user, novel_id=novel)
    if thread_key is not None:
        thread_key = _validate_thread_key(thread_key)
    binding = await get_binding(
        db,
        backup_origin_id=origin,
        kind=KIND_SESSION,
        source_id=source,
        user_id=user,
        novel_id=novel,
    )
    if binding is None:
        return SessionTargetStatus(status=SESSION_TARGET_UNMAPPED)
    target_id = binding.target_id
    if not target_id:
        return SessionTargetStatus(
            status=SESSION_TARGET_MISSING, binding=binding, target_id=None
        )
    session = await db.get(AgentSession, target_id)
    if session is None:
        return SessionTargetStatus(
            status=SESSION_TARGET_MISSING, binding=binding, target_id=target_id
        )
    if session.user_id != user or session.novel_id != novel:
        return SessionTargetStatus(
            status=SESSION_TARGET_OWNER_MISMATCH,
            binding=binding,
            session=session,
            target_id=target_id,
        )
    if session.cleared_at is not None:
        return SessionTargetStatus(
            status=SESSION_TARGET_CLEARED,
            binding=binding,
            session=session,
            target_id=target_id,
        )
    if thread_key is not None and session.thread_key != thread_key:
        return SessionTargetStatus(
            status=SESSION_TARGET_THREAD_MISMATCH,
            binding=binding,
            session=session,
            target_id=target_id,
        )
    return SessionTargetStatus(
        status=SESSION_TARGET_OK,
        binding=binding,
        session=session,
        target_id=target_id,
    )


async def resolve_target_thread(
    db: AsyncSession,
    *,
    backup_origin_id: str,
    user_id: str,
    source_novel_id: str,
    novel_id: str,
    thread_key: str,
    current_session_id: str | None = None,
    now: datetime | None = None,
) -> ThreadRestoreResult:
    """解析/创建恢复目标线程（不覆盖已存在线程的 current/queue）。

    - 线程已存在：原样返回（``created=False``），不会写 thread 映射；
    - 线程不存在：创建 ``queue_state='queued'`` 的线程，写 ``kind='thread'``
      映射（target_id=thread_key，source_id=source_novel_id:thread_key）。
      可显式传已重映射好的 ``current_session_id``；否则先留空，由
      :func:`finalize_restored_thread` 在会话恢复后按映射/最近会话补指针。
    - 有 thread 映射但线程行不见：抛 ``thread_missing``，不静默重建。
    """
    origin = validate_backup_origin_id(backup_origin_id)
    user = _validate_user_id(user_id)
    source_novel = _validate_novel_id(source_novel_id)
    novel = _validate_novel_id(novel_id)
    key = _validate_thread_key(thread_key)
    source_thread_id = thread_binding_source_id(source_novel, key)
    await require_target_novel(db, user_id=user, novel_id=novel)

    thread = await repo.get_thread(db, user, novel, key)
    binding = await get_binding(
        db,
        backup_origin_id=origin,
        kind=KIND_THREAD,
        source_id=source_thread_id,
        user_id=user,
        novel_id=novel,
    )
    if thread is not None:
        return ThreadRestoreResult(
            thread=thread, binding=binding, created=False, current_session_changed=False
        )
    if binding is not None:
        raise BackupTargetUnavailableError(
            "thread_missing", "线程映射存在但目标线程已不存在（可能已清理）"
        )
    if current_session_id is not None:
        await _require_live_session_in_thread(
            db,
            session_id=current_session_id,
            user_id=user,
            novel_id=novel,
            thread_key=key,
        )

    ts = now or _utcnow()
    thread_row = AgentThread(
        user_id=user,
        novel_id=novel,
        thread_key=key,
        current_session_id=current_session_id,
        queue_state="queued",
        queue_reason=None,
        updated_at=ts,
    )
    binding_row = AgentBackupBinding(
        id=_new_id(),
        backup_origin_id=origin,
        user_id=user,
        novel_id=novel,
        kind=KIND_THREAD,
        source_id=source_thread_id,
        target_id=key,
    )
    await _ensure_savepoint_transaction(db)
    try:
        async with db.begin_nested():
            db.add(thread_row)
            await db.flush()
            db.add(binding_row)
            await db.flush()
    except IntegrityError as exc:
        if thread_row in db:
            db.expunge(thread_row)
        if binding_row in db:
            db.expunge(binding_row)
        fresh_thread = await repo.get_thread(db, user, novel, key)
        fresh_binding = await get_binding(
            db,
            backup_origin_id=origin,
            kind=KIND_THREAD,
            source_id=source_thread_id,
            user_id=user,
            novel_id=novel,
        )
        if fresh_thread is not None:
            other = await _select_binding_by_identity(
                db,
                backup_origin_id=origin,
                kind=KIND_THREAD,
                source_id=source_thread_id,
            )
            if fresh_binding is None and other is not None:
                raise BackupBindingOwnershipError(
                    "线程来源映射已被其他账号或目标书占用"
                ) from exc
            return ThreadRestoreResult(
                thread=fresh_thread,
                binding=fresh_binding,
                created=False,
                current_session_changed=False,
            )
        other = await _select_binding_by_identity(
            db, backup_origin_id=origin, kind=KIND_THREAD, source_id=source_thread_id
        )
        if other is not None and (other.user_id != user or other.novel_id != novel):
            raise BackupBindingOwnershipError(
                "线程来源映射已被其他账号或目标书占用"
            ) from exc
        raise BackupBindingConflictError(
            "创建目标线程/线程映射时发生并发冲突，请重试"
        ) from exc
    return ThreadRestoreResult(
        thread=thread_row,
        binding=binding_row,
        created=True,
        current_session_changed=False,
    )


async def resolve_target_current_session(
    db: AsyncSession,
    *,
    backup_origin_id: str,
    user_id: str,
    novel_id: str,
    thread_key: str,
    source_current_session_id: str | None = None,
) -> str | None:
    """为目标线程选恢复后的 current_session_id（只读、不写线程）。

    先看备份当前会话的来源映射是否有效；未映射/已清空/不属该线程时回退到
    本 origin 在本线程恢复且未清空的最近会话（created_at DESC, id DESC），
    没有则 None。
    """
    origin = validate_backup_origin_id(backup_origin_id)
    user = _validate_user_id(user_id)
    novel = _validate_novel_id(novel_id)
    key = _validate_thread_key(thread_key)
    await require_target_novel(db, user_id=user, novel_id=novel)

    if source_current_session_id is not None:
        _validate_source_id(source_current_session_id)
        state = await inspect_restored_session(
            db,
            backup_origin_id=origin,
            source_session_id=source_current_session_id,
            user_id=user,
            novel_id=novel,
            thread_key=key,
        )
        if state.status == SESSION_TARGET_OK and state.session is not None:
            return state.session.id

    stmt = (
        select(AgentSession.id)
        .join(
            AgentBackupBinding,
            AgentBackupBinding.target_id == AgentSession.id,
        )
        .where(
            AgentBackupBinding.backup_origin_id == origin,
            AgentBackupBinding.kind == KIND_SESSION,
            AgentBackupBinding.user_id == user,
            AgentBackupBinding.novel_id == novel,
            AgentSession.user_id == user,
            AgentSession.novel_id == novel,
            AgentSession.thread_key == key,
            AgentSession.cleared_at.is_(None),
        )
        .order_by(AgentSession.created_at.desc(), AgentSession.id.desc())
        .limit(1)
    )
    value = await db.scalar(stmt)
    return str(value) if value else None


async def finalize_restored_thread(
    db: AsyncSession,
    *,
    backup_origin_id: str,
    user_id: str,
    source_novel_id: str,
    novel_id: str,
    thread_key: str,
    source_current_session_id: str | None = None,
    target_current_session_id: Any = _UNSET,
    now: datetime | None = None,
) -> ThreadRestoreResult:
    """在会话恢复后补新线程的 current_session 指针（只对新线程、只补一次）。

    只有当前 origin 创建且仍有 thread 映射的线程才可被设置；已存在线程/已被
    用户改过 current 的线程不覆盖。可显式传已映射的 target_current_session_id，
    否则按 :func:`resolve_target_current_session` 选择。
    """
    origin = validate_backup_origin_id(backup_origin_id)
    user = _validate_user_id(user_id)
    source_novel = _validate_novel_id(source_novel_id)
    novel = _validate_novel_id(novel_id)
    key = _validate_thread_key(thread_key)
    source_thread_id = thread_binding_source_id(source_novel, key)
    await require_target_novel(db, user_id=user, novel_id=novel)

    binding = await get_binding(
        db,
        backup_origin_id=origin,
        kind=KIND_THREAD,
        source_id=source_thread_id,
        user_id=user,
        novel_id=novel,
    )
    thread = await repo.get_thread(db, user, novel, key)
    if thread is None:
        if binding is not None:
            raise BackupTargetUnavailableError(
                "thread_missing", "线程映射存在但目标线程已不存在"
            )
        raise BackupTargetUnavailableError("thread_not_found", "目标线程不存在")
    if binding is None:
        return ThreadRestoreResult(
            thread=thread, binding=None, created=False, current_session_changed=False
        )
    if thread.current_session_id is not None:
        return ThreadRestoreResult(
            thread=thread, binding=binding, created=False, current_session_changed=False
        )

    if target_current_session_id is _UNSET:
        candidate = await resolve_target_current_session(
            db,
            backup_origin_id=origin,
            user_id=user,
            novel_id=novel,
            thread_key=key,
            source_current_session_id=source_current_session_id,
        )
    else:
        candidate = target_current_session_id
        if candidate is not None:
            candidate = _validate_session_id(candidate)
            await _require_live_session_in_thread(
                db,
                session_id=candidate,
                user_id=user,
                novel_id=novel,
                thread_key=key,
            )
    if candidate is None:
        return ThreadRestoreResult(
            thread=thread, binding=binding, created=False, current_session_changed=False
        )

    thread.current_session_id = candidate
    thread.updated_at = now or _utcnow()
    await db.flush()
    return ThreadRestoreResult(
        thread=thread, binding=binding, created=False, current_session_changed=True
    )


async def ensure_restored_session(
    db: AsyncSession,
    *,
    backup_origin_id: str,
    source_session_id: str,
    user_id: str,
    novel_id: str,
    thread_key: str,
    created_at: datetime | None = None,
    archived_at: datetime | None = None,
    page_cursor: str = "",
    target_session_id: str | None = None,
    now: datetime | None = None,
) -> SessionRestoreResult:
    """幂等恢复一个会话目标：首次创建 session + session 映射，二次跳过。

    - 若目标线程在本机原本已存在（没有本 origin 的 thread 映射），新恢复
      的 session 一律带 ``archived_at``，不改变线程 current/queue；
    - 若映射已存在但目标 session 已清空/缺失/归属不符，抛明确错误，不复活；
    - 新 session 默认用新 UUID；也可传 ``target_session_id``（冲突检测）。
    整个“插入 session + 注册映射”在 SAVEPOINT 内，并发失败方回滚自己的
    session 后回读先到者（同目标/同会话视为跳过）。
    """
    origin = validate_backup_origin_id(backup_origin_id)
    source = _validate_source_id(source_session_id)
    user = _validate_user_id(user_id)
    novel = _validate_novel_id(novel_id)
    key = _validate_thread_key(thread_key)
    cursor = _validate_page_cursor(page_cursor)
    if target_session_id is not None:
        _validate_session_id(target_session_id)

    state = await inspect_restored_session(
        db,
        backup_origin_id=origin,
        source_session_id=source,
        user_id=user,
        novel_id=novel,
        thread_key=key,
    )
    if state.status == SESSION_TARGET_OK:
        assert state.session is not None and state.binding is not None
        return SessionRestoreResult(state.session, state.binding, created=False)
    if state.status != SESSION_TARGET_UNMAPPED:
        raise BackupTargetUnavailableError(
            _SESSION_STATUS_ERROR_CODES.get(state.status, f"session_{state.status}"),
            f"会话映射目标不可用: {state.status}",
        )

    thread = await repo.get_thread(db, user, novel, key)
    if thread is None:
        raise BackupTargetUnavailableError("thread_not_found", "目标线程不存在")
    thread_restored = await _session_created_by_thread_restore(
        db, backup_origin_id=origin, user_id=user, novel_id=novel, thread_key=key
    )
    ts = now or _utcnow()
    effective_archived_at = archived_at
    if not thread_restored and effective_archived_at is None:
        # 目标线程原本就在：恢复会话只作归档，绝不改其 current/queue。
        effective_archived_at = ts

    new_id = target_session_id or _new_id()
    candidate = AgentSession(
        id=new_id,
        user_id=user,
        novel_id=novel,
        thread_key=key,
        page_cursor=cursor,
        created_at=created_at or ts,
        archived_at=effective_archived_at,
    )
    await _ensure_savepoint_transaction(db)
    try:
        async with db.begin_nested():
            db.add(candidate)
            await db.flush()
            registration = await register_binding(
                db,
                backup_origin_id=origin,
                kind=KIND_SESSION,
                source_id=source,
                target_id=new_id,
                user_id=user,
                novel_id=novel,
            )
            if not (registration.created or registration.completed):
                raise _ConcurrentSessionRestore
            binding = registration.binding
    except BackupBindingOwnershipError:
        if candidate in db:
            db.expunge(candidate)
        raise
    except BackupBindingConflictError:
        if candidate in db:
            db.expunge(candidate)
        refreshed = await inspect_restored_session(
            db,
            backup_origin_id=origin,
            source_session_id=source,
            user_id=user,
            novel_id=novel,
            thread_key=key,
        )
        if (
            refreshed.status == SESSION_TARGET_OK
            and refreshed.session is not None
            and refreshed.binding is not None
        ):
            return SessionRestoreResult(
                refreshed.session, refreshed.binding, created=False
            )
        raise
    except (IntegrityError, _ConcurrentSessionRestore) as exc:
        if candidate in db:
            db.expunge(candidate)
        refreshed = await inspect_restored_session(
            db,
            backup_origin_id=origin,
            source_session_id=source,
            user_id=user,
            novel_id=novel,
            thread_key=key,
        )
        if (
            refreshed.status == SESSION_TARGET_OK
            and refreshed.session is not None
            and refreshed.binding is not None
        ):
            return SessionRestoreResult(
                refreshed.session, refreshed.binding, created=False
            )
        if isinstance(exc, IntegrityError):
            raise BackupBindingConflictError(
                "目标会话 id 已存在或并发写入冲突"
            ) from exc
        raise BackupTargetUnavailableError(
            _SESSION_STATUS_ERROR_CODES.get(
                refreshed.status, f"session_{refreshed.status}"
            ),
            f"并发恢复后目标状态不可用: {refreshed.status}",
        ) from exc
    return SessionRestoreResult(candidate, binding, created=True)


# ── 审批/确认卡归属引用重绑 ─────────────────────────────────────────


async def resolve_restored_references(
    db: AsyncSession,
    *,
    backup_origin_id: str,
    user_id: str,
    novel_id: str,
    thread_key: str | None = None,
    source_session_id: str | None = None,
    source_message_id: str | None = None,
    require: bool = True,
) -> RestoredReferences:
    """把来源 session/message 引用重绑到当前 user/目标书/目标映射。

    user_id/novel_id 取当前恢复账号/目标书；thread_key 保留。session/message
    查 ``agent_backup_bindings`` 并校验目标仍在、未清空、归属一致、消息属于
    对应 session。``require=False`` 时把无法映射的代码放进 ``unresolved``
    （调用方计未完成/失败、不得写孤儿）；``require=True`` 时抛
    :class:`BackupBindingNotFoundError`（``*_unmapped``）或
    :class:`BackupTargetUnavailableError`（目标失效）。
    """
    origin = validate_backup_origin_id(backup_origin_id)
    user = _validate_user_id(user_id)
    novel = _validate_novel_id(novel_id)
    if thread_key is not None:
        thread_key = _validate_thread_key(thread_key)
    await require_target_novel(db, user_id=user, novel_id=novel)

    unresolved: list[str] = []
    target_session_id: str | None = None
    session_ok = False
    if source_session_id is not None:
        source_session = _validate_source_id(source_session_id)
        binding = await get_binding(
            db,
            backup_origin_id=origin,
            kind=KIND_SESSION,
            source_id=source_session,
            user_id=user,
            novel_id=novel,
        )
        if binding is None or not binding.target_id:
            unresolved.append("session_unmapped")
        else:
            session = await db.get(AgentSession, binding.target_id)
            if session is None:
                unresolved.append("session_missing")
            elif session.user_id != user or session.novel_id != novel:
                unresolved.append("session_owner_mismatch")
            elif session.cleared_at is not None:
                unresolved.append("session_cleared")
            elif thread_key is not None and session.thread_key != thread_key:
                unresolved.append("session_thread_mismatch")
            else:
                target_session_id = session.id
                session_ok = True

    target_message_id: str | None = None
    if source_message_id is not None:
        source_message = _validate_source_id(source_message_id)
        binding = await get_binding(
            db,
            backup_origin_id=origin,
            kind=KIND_MESSAGE,
            source_id=source_message,
            user_id=user,
            novel_id=novel,
        )
        if binding is None or not binding.target_id:
            unresolved.append("message_unmapped")
        else:
            message = await db.get(AgentMessage, binding.target_id)
            if message is None:
                unresolved.append("message_missing")
            else:
                message_session = await db.get(AgentSession, message.session_id)
                if message_session is None:
                    unresolved.append("message_session_missing")
                elif (
                    message_session.user_id != user or message_session.novel_id != novel
                ):
                    unresolved.append("message_owner_mismatch")
                elif message_session.cleared_at is not None:
                    unresolved.append("message_session_cleared")
                elif (
                    thread_key is not None and message_session.thread_key != thread_key
                ):
                    unresolved.append("message_thread_mismatch")
                elif session_ok and message_session.id != target_session_id:
                    unresolved.append("message_session_mismatch")
                else:
                    target_message_id = message.id

    if require and unresolved:
        code = unresolved[0]
        if code.endswith("_unmapped"):
            raise BackupBindingNotFoundError(f"恢复归属引用未映射: {code}", code=code)
        raise BackupTargetUnavailableError(code, f"恢复归属引用目标失效: {code}")

    return RestoredReferences(
        user_id=user,
        novel_id=novel,
        thread_key=thread_key,
        session_id=target_session_id if session_ok else None,
        message_id=target_message_id,
        unresolved=tuple(unresolved),
    )
