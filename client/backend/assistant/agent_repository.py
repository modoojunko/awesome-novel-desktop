"""Agent Harness v2 SQLite repository — c-agent-runtime-sqlite 1.3.

职责边界（只做 repository，不做命令分发/队列状态机/维护 fence 取得/快照）：

- 线程→当前会话显式解析与 CAS 切换；线程级 model/thinking 覆盖读写。
- 会话内消息 ``seq``、事件 ``session_seq``、scope 事件 ``scope_seq`` 的原子分配
  与游标分页（稠密；落后/缺口返回 ``snapshot_required``）。
- 线程级活跃 run 唯一（数据库部分唯一索引兜底）与线程队列摘要/队列项/并发统计。
- ``agent_commands`` 幂等落库基础（同 id 同载荷重放返回原行，不同载荷冲突）。
- attempt / request 记录与查询。
- inbox / run / maintenance generation 字段的基库读写与 CAS。
- 按 scope 的清理查询/删除基础（不做完整删书/删号服务，不处理 fence/tombstone 编排）。

所有函数都接收调用方的 :class:`AsyncSession`，只 ``flush`` **不** ``commit``，
因此可以和业务写入/事件/命令结果放进同一个事务。读取按传入的 ``user_id``
做归属校验（按主键 get 时可显式传 ``user_id`` 收紧）。

序列分配用单条 ``INSERT ... SELECT COALESCE(MAX(seq), 0) + 1`` 语句完成：
SQLite 的写语句先拿写锁再求值，跨连接并发不会读到同一个 max；唯一约束兜底，
``IntegrityError`` 在 SAVEPOINT 内重试。因此调用方不要先自己 SELECT max 再 INSERT。
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import pairwise
from typing import Any

from sqlalchemy import (
    and_,
    delete,
    exists,
    func,
    insert,
    literal,
    null,
    or_,
    select,
    update,
)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from models.agent_runtime import (
    AgentAccountState,
    AgentApproval,
    AgentArtifact,
    AgentAttempt,
    AgentBackupBinding,
    AgentBookGrant,
    AgentCommand,
    AgentCompaction,
    AgentContextSource,
    AgentEvent,
    AgentInbox,
    AgentInteraction,
    AgentMaintenanceFence,
    AgentMessage,
    AgentMigrationPending,
    AgentMigrationRecord,
    AgentQuestion,
    AgentRequest,
    AgentRun,
    AgentScopeEvent,
    AgentSession,
    AgentThread,
    AgentWriteEffect,
)
from models.project import Novel

_UNSET: Any = object()

# ── 状态常量（与 models.agent_runtime / assistant-runtime 规格同名）──────────

ACTIVE_RUN_STATUSES = ("running", "waiting_approval", "cancelling")
TERMINAL_RUN_STATUSES = (
    "completed",
    "cancelled",
    "failed",
    "interrupted",
    "budget_exhausted",
)
RUN_STATUSES = ACTIVE_RUN_STATUSES + TERMINAL_RUN_STATUSES

INBOX_PENDING_STATUSES = (
    "queued",
    "paused",
    "held_after_restart",
    "held_after_logout",
)
INBOX_TERMINAL_STATUSES = ("consumed", "removed")
INBOX_STATUSES = INBOX_PENDING_STATUSES + INBOX_TERMINAL_STATUSES

INBOX_REASONS_BY_STATUS: dict[str, frozenset[str]] = {
    "queued": frozenset({"thread_busy", "concurrency_wait"}),
    "paused": frozenset({"user_stop", "run_failed", "budget_exhausted"}),
    "held_after_restart": frozenset({"app_restart"}),
    "held_after_logout": frozenset({"logout", "account_switch"}),
    "consumed": frozenset(),
    "removed": frozenset(),
}

SCOPE_TYPES = ("user", "book", "thread")

#: 线程当前会话指针变更的 scope 事件（1.8）。``switch_current_session`` 只在
#: 指针真实变化时追加，幂等同会话重放不追加。
EVENT_THREAD_CURRENT_SESSION_CHANGED = "thread.current_session_changed"

#: 游标分页单页上限（防一次拉爆内存；客户端可循环拉取）。
MAX_PAGE_LIMIT = 500
_DEFAULT_PAGE_LIMIT = 100
_SEQ_RETRIES = 5


# ── 异常 ────────────────────────────────────────────────────────────


class AgentRepositoryError(Exception):
    """repository 基础异常。"""


class AgentNotFoundError(AgentRepositoryError):
    """目标行不存在。"""


class SessionUnavailableError(AgentRepositoryError):
    """会话不存在 / 已清空 / 不属于给定 user 或线程。"""


class AgentConflictError(AgentRepositoryError):
    """并发/幂等/CAS 冲突的基类。"""


class CurrentSessionConflictError(AgentConflictError):
    """线程当前会话指针 CAS 失败（被其它窗口改过）。"""


class ActiveRunExistsError(AgentConflictError):
    """同线程已有活跃 run（running/waiting_approval/cancelling）。"""


class RunStatusConflictError(AgentConflictError):
    """run 状态 CAS 失败（已被其它写者推进）。"""


class InboxStatusConflictError(AgentConflictError):
    """inbox 状态 CAS 失败。"""


class InboxRequestConflictError(AgentConflictError):
    """同线程 request_id 已存在（agent_inbox.request_id UNIQUE）。"""


class CommandConflictError(AgentConflictError):
    """同 command_id 但不同用户/类型/载荷/作用域。"""


class ScopeVersionConflictError(AgentConflictError):
    """scope 事件 expected_version CAS 失败。"""


class QueueStateConflictError(AgentConflictError):
    """线程队列摘要 CAS 失败。"""


class SequenceAllocationError(AgentRepositoryError):
    """多次重试后仍无法分配序列（唯一约束/自增逻辑异常）。"""


# ── 小工具 ──────────────────────────────────────────────────────────


def _utcnow() -> datetime:
    """naive UTC（与 SQLite 全仓存储口径一致）。"""
    return datetime.now(UTC).replace(tzinfo=None)


def _new_id() -> str:
    return str(uuid.uuid4())


def to_json_text(value: Any, *, default: str = "{}") -> str:
    """把 dict/list 写成 JSON 文本；已是 str 则按原样（调用方保证是合法 JSON）。"""
    if value is None:
        return default
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _canonical_json(text: str) -> str:
    """解析并重排 JSON 键，用于“同载荷”比较（键顺序不同不算不同载荷）。"""
    try:
        parsed = json.loads(text)
    except (TypeError, ValueError):
        return text
    return json.dumps(parsed, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _lit(value: Any) -> Any:
    return null() if value is None else literal(value)


def _check_str(name: str, value: str, *, max_len: int, allow_empty: bool = False) -> None:
    if not isinstance(value, str):
        raise TypeError(f"{name} 必须是字符串")
    if not allow_empty and not value:
        raise ValueError(f"{name} 不能为空")
    if len(value) > max_len:
        raise ValueError(f"{name} 超过 {max_len} 字符")


def _page_limit(limit: int) -> int:
    if not isinstance(limit, int) or isinstance(limit, bool) or limit <= 0:
        raise ValueError("limit 必须是正整数")
    return min(limit, MAX_PAGE_LIMIT)


def _optional_limit(limit: int | None) -> int | None:
    if limit is None:
        return None
    if not isinstance(limit, int) or isinstance(limit, bool) or limit <= 0:
        raise ValueError("limit 必须是正整数")
    return limit


def _validate_run_status(status: str) -> None:
    if status not in RUN_STATUSES:
        raise ValueError(f"未知 run 状态: {status!r}")


def validate_inbox_state(status: str, status_reason: str | None) -> None:
    """校验 inbox 四态/终止态与原因名称（只校验枚举，不做状态机迁移判断）。"""
    if status not in INBOX_STATUSES:
        raise ValueError(f"未知 inbox 状态: {status!r}")
    if status_reason is not None and not isinstance(status_reason, str):
        raise ValueError("status_reason 必须是字符串或 None")
    allowed = INBOX_REASONS_BY_STATUS[status]
    if status_reason is not None and status_reason not in allowed:
        raise ValueError(f"状态 {status!r} 不接受原因 {status_reason!r}")
    if status in ("paused", "held_after_restart", "held_after_logout") and status_reason is None:
        raise ValueError(f"状态 {status!r} 必须带原因")


def _validate_scope(scope_type: str, scope_id: str) -> None:
    if scope_type not in SCOPE_TYPES:
        raise ValueError(f"未知 scope_type: {scope_type!r}")
    _check_str("scope_id", scope_id, max_len=128)


def thread_scope_id(novel_id: str, thread_key: str) -> str:
    """线程 scope 的稳定 id（book 内唯一；以 ``novel_id:`` 前缀便于按书清理）。"""
    if not novel_id or not thread_key:
        raise ValueError("novel_id/thread_key 不能为空")
    value = f"{novel_id}:{thread_key}"
    if len(value) > 128:
        raise ValueError("thread scope_id 超过 128 字符")
    return value


# ── 返回结构 ────────────────────────────────────────────────────────


@dataclass(frozen=True)
class ThreadState:
    user_id: str
    novel_id: str
    thread_key: str
    current_session_id: str | None
    model_override: str | None
    thinking_override: str | None
    queue_state: str
    queue_reason: str | None

    @classmethod
    def from_row(cls, row: AgentThread) -> ThreadState:
        return cls(
            user_id=row.user_id,
            novel_id=row.novel_id,
            thread_key=row.thread_key,
            current_session_id=row.current_session_id,
            model_override=row.model_override,
            thinking_override=row.thinking_override,
            queue_state=row.queue_state,
            queue_reason=row.queue_reason,
        )


@dataclass(frozen=True)
class QueueSummary:
    queue_state: str
    queue_reason: str | None
    pending_count: int
    queued_count: int
    paused_count: int
    held_after_restart_count: int
    held_after_logout_count: int
    active_run_id: str | None
    next_position: int

    @property
    def has_active_run(self) -> bool:
        return self.active_run_id is not None

    @property
    def is_idle(self) -> bool:
        return self.active_run_id is None and self.pending_count == 0


@dataclass(frozen=True)
class ConcurrencyStats:
    user_active_runs: int
    book_active_runs: int


@dataclass(frozen=True)
class MessagePage:
    messages: list[AgentMessage]
    has_more: bool
    latest_seq: int
    next_after_seq: int


@dataclass(frozen=True)
class MessageBeforePage:
    """``seq < before_seq`` 的向前分页（页面仍按 seq 升序返回）。"""

    messages: list[AgentMessage]
    has_more: bool
    latest_seq: int
    next_before_seq: int | None


@dataclass(frozen=True)
class EventCursorPage:
    events: list[AgentEvent]
    has_more: bool
    latest_seq: int
    next_after_seq: int
    snapshot_required: bool


@dataclass(frozen=True)
class ScopeEventCursorPage:
    events: list[AgentScopeEvent]
    has_more: bool
    latest_seq: int
    next_after_seq: int
    snapshot_required: bool


# ── 线程 / 会话 ─────────────────────────────────────────────────────


async def get_thread(
    db: AsyncSession, user_id: str, novel_id: str, thread_key: str
) -> AgentThread | None:
    return await db.get(AgentThread, (user_id, novel_id, thread_key))


async def get_or_create_thread(
    db: AsyncSession, user_id: str, novel_id: str, thread_key: str
) -> AgentThread:
    row = await get_thread(db, user_id, novel_id, thread_key)
    if row is not None:
        return row
    row = AgentThread(
        user_id=user_id,
        novel_id=novel_id,
        thread_key=thread_key,
        queue_state="queued",
        queue_reason=None,
    )
    try:
        async with db.begin_nested():
            db.add(row)
            await db.flush()
    except IntegrityError:
        # 另一个写者抢先创建了同 PK 的线程；回读先到者（SAVEPOINT 已回滚）。
        if row in db:
            db.expunge(row)
        existing = await get_thread(db, user_id, novel_id, thread_key)
        if existing is None:
            raise
        return existing
    return row


async def get_thread_state(
    db: AsyncSession, user_id: str, novel_id: str, thread_key: str
) -> ThreadState | None:
    row = await get_thread(db, user_id, novel_id, thread_key)
    return ThreadState.from_row(row) if row is not None else None


async def set_thread_state(
    db: AsyncSession,
    *,
    user_id: str,
    novel_id: str,
    thread_key: str,
    model_override: Any = _UNSET,
    thinking_override: Any = _UNSET,
) -> ThreadState:
    """写线程级模型/思考覆盖（传 ``None`` 清除；不传则保持原值）。"""
    thread = await get_or_create_thread(db, user_id, novel_id, thread_key)
    changed = False
    if model_override is not _UNSET:
        if model_override is not None and (
            not isinstance(model_override, str) or len(model_override) > 200
        ):
            raise ValueError("model_override 必须是 ≤200 字符的字符串或 None")
        thread.model_override = model_override
        changed = True
    if thinking_override is not _UNSET:
        if thinking_override is not None and not isinstance(thinking_override, str):
            thinking_override = to_json_text(thinking_override)
        thread.thinking_override = thinking_override
        changed = True
    if changed:
        thread.updated_at = _utcnow()
        await db.flush()
    return ThreadState.from_row(thread)


async def create_session(
    db: AsyncSession,
    *,
    user_id: str,
    novel_id: str,
    thread_key: str,
    session_id: str | None = None,
    page_cursor: str = "",
    make_current: bool = False,
    now: datetime | None = None,
) -> AgentSession:
    """新建会话（不要求线程空闲——结构命令的守卫由调用方负责）。

    书已软删（``Novel.status='deleted'``）时拒绝：删书清理后旧窗口/迟到
    操作不得靠自动建 thread/session 复活助手行。书行不存在（单测夹具）时
    保持原行为。
    """
    novel = await db.get(Novel, novel_id)
    if novel is not None and (
        novel.status == "deleted" or novel.user_id != user_id
    ):
        raise AgentNotFoundError(f"书籍不存在或已删除: {novel_id}")
    await get_or_create_thread(db, user_id, novel_id, thread_key)
    ts = now or _utcnow()
    row = AgentSession(
        id=session_id or _new_id(),
        user_id=user_id,
        novel_id=novel_id,
        thread_key=thread_key,
        page_cursor=page_cursor,
        created_at=ts,
    )
    db.add(row)
    await db.flush()
    if make_current:
        await switch_current_session(
            db,
            user_id=user_id,
            novel_id=novel_id,
            thread_key=thread_key,
            session_id=row.id,
            now=ts,
        )
    return row


async def resolve_current_session(
    db: AsyncSession, user_id: str, novel_id: str, thread_key: str
) -> AgentSession | None:
    """只按显式 ``agent_threads.current_session_id`` 解析；不回退列表/mtime。"""
    thread = await get_thread(db, user_id, novel_id, thread_key)
    if thread is None or not thread.current_session_id:
        return None
    row = await db.get(AgentSession, thread.current_session_id)
    if row is None or row.cleared_at is not None:
        return None
    if (
        row.user_id != user_id
        or row.novel_id != novel_id
        or row.thread_key != thread_key
    ):
        return None
    return row


async def switch_current_session(
    db: AsyncSession,
    *,
    user_id: str,
    novel_id: str,
    thread_key: str,
    session_id: str,
    expected_current_session_id: Any = _UNSET,
    now: datetime | None = None,
) -> AgentSession:
    """CAS 切换线程当前会话指针（显式；不新建/不搬队列/不恢复 run）。

    - 目标必须属于同一线程且未清空，否则 ``SessionUnavailableError``。
    - ``expected_current_session_id`` 传入时与线程当前指针比较；不一致抛
      ``CurrentSessionConflictError``（含传 ``None`` 表示期望线程还没有当前会话）。
    - 已是当前会话时幂等返回（仍先校验 expected）。
    - 旧当前会话打 ``archived_at`` 标记，目标会话清除归档标记。
    """
    session = await db.get(AgentSession, session_id)
    if (
        session is None
        or session.user_id != user_id
        or session.novel_id != novel_id
        or session.thread_key != thread_key
    ):
        raise SessionUnavailableError(f"会话不存在或不属于该线程: {session_id}")
    if session.cleared_at is not None:
        raise SessionUnavailableError(f"会话已清空: {session_id}")
    thread = await get_thread(db, user_id, novel_id, thread_key)
    if thread is None:
        raise SessionUnavailableError("线程不存在")
    current = thread.current_session_id
    if expected_current_session_id is not _UNSET and current != expected_current_session_id:
        raise CurrentSessionConflictError(
            f"线程当前会话已变化: 期望 {expected_current_session_id!r}，实际 {current!r}"
        )
    if current == session_id:
        return session
    ts = now or _utcnow()
    conditions = [
        AgentThread.user_id == user_id,
        AgentThread.novel_id == novel_id,
        AgentThread.thread_key == thread_key,
    ]
    expected_value = (
        expected_current_session_id if expected_current_session_id is not _UNSET else current
    )
    if expected_value is None:
        conditions.append(AgentThread.current_session_id.is_(None))
    else:
        conditions.append(AgentThread.current_session_id == expected_value)
    result = await db.execute(
        update(AgentThread)
        .where(*conditions)
        .values(current_session_id=session_id, updated_at=ts)
        .execution_options(synchronize_session=False)
    )
    if (result.rowcount or 0) == 0:
        raise CurrentSessionConflictError("线程当前会话已被其它写者修改")
    db.expire(thread)
    if current is not None:
        old = await db.get(AgentSession, current)
        if old is not None:
            old.archived_at = ts
    session.archived_at = None
    await db.flush()
    # 当前会话指针是线程级跨会话状态：状态与 scope 事件同一事务提交；只有
    # 指针真实变化才追加一条（上面的同会话早返回保证幂等重放不重复写）。
    await append_scope_event(
        db,
        scope_type="thread",
        scope_id=thread_scope_id(novel_id, thread_key),
        event_type=EVENT_THREAD_CURRENT_SESSION_CHANGED,
        payload_json={
            "action": "switched",
            "session_id": session_id,
            "current_session_id": session_id,
            "previous_session_id": current,
        },
    )
    return session


async def get_session(
    db: AsyncSession, session_id: str, *, user_id: str | None = None
) -> AgentSession | None:
    row = await db.get(AgentSession, session_id)
    if row is None:
        return None
    if user_id is not None and row.user_id != user_id:
        return None
    return row


async def list_sessions(
    db: AsyncSession,
    *,
    user_id: str,
    novel_id: str,
    thread_key: str,
    include_cleared: bool = False,
    archived_only: bool = False,
    limit: int | None = None,
    offset: int = 0,
) -> list[AgentSession]:
    """线程会话列表（新→旧）。默认含当前+归档、不含 cleared 墓碑。"""
    conditions = [
        AgentSession.user_id == user_id,
        AgentSession.novel_id == novel_id,
        AgentSession.thread_key == thread_key,
    ]
    if not include_cleared:
        conditions.append(AgentSession.cleared_at.is_(None))
    if archived_only:
        thread = await get_thread(db, user_id, novel_id, thread_key)
        if thread is None or thread.current_session_id is None:
            return []
        conditions.append(AgentSession.id != thread.current_session_id)
    stmt = (
        select(AgentSession)
        .where(*conditions)
        .order_by(AgentSession.created_at.desc(), AgentSession.id.desc())
    )
    if offset:
        stmt = stmt.offset(offset)
    lim = _optional_limit(limit)
    if lim is not None:
        stmt = stmt.limit(lim)
    return list((await db.scalars(stmt)).all())


async def list_threads(
    db: AsyncSession,
    *,
    user_id: str,
    novel_id: str,
    limit: int | None = None,
    offset: int = 0,
) -> list[AgentThread]:
    """书内线程列表（最近更新在前）；供 overview 跨线程读取。"""
    if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
        raise ValueError("offset 必须是非负整数")
    stmt = (
        select(AgentThread)
        .where(
            AgentThread.user_id == user_id,
            AgentThread.novel_id == novel_id,
        )
        .order_by(AgentThread.updated_at.desc(), AgentThread.thread_key.asc())
    )
    if offset:
        stmt = stmt.offset(offset)
    lim = _optional_limit(limit)
    if lim is not None:
        stmt = stmt.limit(lim)
    return list((await db.scalars(stmt)).all())


async def mark_session_cleared(
    db: AsyncSession,
    session_id: str,
    *,
    user_id: str | None = None,
    now: datetime | None = None,
) -> bool:
    """只写 ``cleared_at`` 墓碑（幂等）；删除内容由 ``delete_session_contents`` 负责。"""
    row = await db.get(AgentSession, session_id)
    if row is None or (user_id is not None and row.user_id != user_id):
        return False
    if row.cleared_at is None:
        row.cleared_at = now or _utcnow()
        await db.flush()
    return True


# ── 消息 / 会话事件 / scope 事件 ─────────────────────────────────────


async def append_message(
    db: AsyncSession,
    session_id: str,
    *,
    role: str,
    content: str = "",
    kind: str = "",
    payload_json: Any = "{}",
    status: str = "done",
    run_id: str | None = None,
    attempt_id: str | None = None,
    tool_call_id: str | None = None,
    user_id: str | None = None,
    message_id: str | None = None,
) -> AgentMessage:
    """原子追加消息并返回：``seq = COALESCE(MAX(seq),0)+1``（会话内稠密）。"""
    payload = to_json_text(payload_json)
    columns = [
        "id",
        "session_id",
        "seq",
        "role",
        "kind",
        "content",
        "payload_json",
        "status",
        "run_id",
        "attempt_id",
        "tool_call_id",
    ]
    session_conditions = [
        AgentSession.id == session_id,
        AgentSession.cleared_at.is_(None),
    ]
    if user_id is not None:
        session_conditions.append(AgentSession.user_id == user_id)
    last_error: IntegrityError | None = None
    for attempt_index in range(_SEQ_RETRIES):
        row_id = message_id if (message_id and attempt_index == 0) else _new_id()
        seq_expr = (
            select(func.coalesce(func.max(AgentMessage.seq), 0) + 1)
            .where(AgentMessage.session_id == session_id)
            .scalar_subquery()
        )
        select_stmt = (
            select(
                literal(row_id),
                literal(session_id),
                seq_expr,
                literal(role),
                literal(kind),
                literal(content),
                literal(payload),
                literal(status),
                _lit(run_id),
                _lit(attempt_id),
                _lit(tool_call_id),
            )
            .select_from(AgentSession)
            .where(*session_conditions)
        )
        try:
            async with db.begin_nested():
                result = await db.execute(insert(AgentMessage).from_select(columns, select_stmt))
        except IntegrityError as exc:  # 唯一约束兜底：重算 max 再试
            if message_id is not None:
                existing = await db.get(AgentMessage, message_id)
                if existing is not None:
                    raise AgentConflictError(
                        f"message_id 已存在: {message_id}"
                    ) from exc
            last_error = exc
            continue
        if (result.rowcount or 0) == 0:
            raise SessionUnavailableError(
                f"会话不存在/已清空/不属于该用户: {session_id}"
            )
        row = await db.get(AgentMessage, row_id)
        if row is None:
            raise AgentRepositoryError("消息写入后无法回读")
        return row
    raise SequenceAllocationError("消息 seq 分配多次冲突") from last_error


async def latest_message_seq(db: AsyncSession, session_id: str) -> int:
    value = await db.scalar(
        select(func.coalesce(func.max(AgentMessage.seq), 0)).where(
            AgentMessage.session_id == session_id
        )
    )
    return int(value or 0)


async def list_messages(
    db: AsyncSession,
    session_id: str,
    *,
    after_seq: int = 0,
    limit: int = _DEFAULT_PAGE_LIMIT,
    user_id: str | None = None,
) -> MessagePage:
    """按会话内 ``seq`` 递增游标分页（返回 ``after_seq`` 之后的连续消息）。"""
    if after_seq < 0:
        raise ValueError("after_seq 不能为负")
    lim = _page_limit(limit)
    stmt = select(AgentMessage).where(
        AgentMessage.session_id == session_id, AgentMessage.seq > after_seq
    )
    if user_id is not None:
        stmt = stmt.join(AgentSession, AgentSession.id == AgentMessage.session_id).where(
            AgentSession.user_id == user_id
        )
    rows = list((await db.scalars(stmt.order_by(AgentMessage.seq).limit(lim + 1))).all())
    has_more = len(rows) > lim
    page = rows[:lim]
    latest = await latest_message_seq(db, session_id)
    next_after = page[-1].seq if page else after_seq
    return MessagePage(
        messages=page,
        has_more=has_more,
        latest_seq=latest,
        next_after_seq=next_after,
    )


async def list_messages_before(
    db: AsyncSession,
    session_id: str,
    *,
    before_seq: int,
    limit: int = _DEFAULT_PAGE_LIMIT,
    user_id: str | None = None,
) -> MessageBeforePage:
    """取 ``seq < before_seq`` 的最近一页，按 seq 升序返回（用于向上翻旧消息）。"""
    if before_seq < 0:
        raise ValueError("before_seq 不能为负")
    lim = _page_limit(limit)
    stmt = select(AgentMessage).where(
        AgentMessage.session_id == session_id,
        AgentMessage.seq < before_seq,
    )
    if user_id is not None:
        stmt = stmt.join(AgentSession, AgentSession.id == AgentMessage.session_id).where(
            AgentSession.user_id == user_id
        )
    rows = list(
        (
            await db.scalars(
                stmt.order_by(AgentMessage.seq.desc()).limit(lim + 1)
            )
        ).all()
    )
    has_more = len(rows) > lim
    page = list(reversed(rows[:lim]))
    latest = await latest_message_seq(db, session_id)
    return MessageBeforePage(
        messages=page,
        has_more=has_more,
        latest_seq=latest,
        next_before_seq=page[0].seq if page and has_more else None,
    )


async def get_message(
    db: AsyncSession, message_id: str, *, user_id: str | None = None
) -> AgentMessage | None:
    stmt = select(AgentMessage).where(AgentMessage.id == message_id)
    if user_id is not None:
        stmt = stmt.join(AgentSession, AgentSession.id == AgentMessage.session_id).where(
            AgentSession.user_id == user_id
        )
    return (await db.scalars(stmt)).first()


async def append_event(
    db: AsyncSession,
    session_id: str,
    *,
    event_type: str,
    payload_json: Any = "{}",
    run_id: str | None = None,
    user_id: str | None = None,
) -> AgentEvent:
    """原子追加会话事件并返回：``session_seq`` 会话内稠密单调。"""
    _check_str("event_type", event_type, max_len=64)
    payload = to_json_text(payload_json)
    columns = ["session_id", "session_seq", "run_id", "type", "payload_json"]
    session_conditions = [
        AgentSession.id == session_id,
        AgentSession.cleared_at.is_(None),
    ]
    if user_id is not None:
        session_conditions.append(AgentSession.user_id == user_id)
    last_error: IntegrityError | None = None
    for _ in range(_SEQ_RETRIES):
        seq_expr = (
            select(func.coalesce(func.max(AgentEvent.session_seq), 0) + 1)
            .where(AgentEvent.session_id == session_id)
            .scalar_subquery()
        )
        select_stmt = (
            select(
                literal(session_id),
                seq_expr,
                _lit(run_id),
                literal(event_type),
                literal(payload),
            )
            .select_from(AgentSession)
            .where(*session_conditions)
        )
        try:
            async with db.begin_nested():
                result = await db.execute(
                    insert(AgentEvent)
                    .from_select(columns, select_stmt)
                    .returning(AgentEvent)
                )
        except IntegrityError as exc:
            last_error = exc
            continue
        event = result.scalar_one_or_none()
        if event is None:
            raise SessionUnavailableError(
                f"会话不存在/已清空/不属于该用户: {session_id}"
            )
        return event
    raise SequenceAllocationError("事件 session_seq 分配多次冲突") from last_error


async def latest_event_seq(db: AsyncSession, session_id: str) -> int:
    value = await db.scalar(
        select(func.coalesce(func.max(AgentEvent.session_seq), 0)).where(
            AgentEvent.session_id == session_id
        )
    )
    return int(value or 0)


def _check_dense_page(
    seqs: list[int], after_seq: int, latest: int, has_more: bool
) -> bool:
    """返回是否需要 snapshot_required（越界游标或页内/页首缺口）。"""
    if after_seq > latest:
        return True
    if after_seq == latest:
        return False
    if not seqs:
        return True
    if seqs[0] != after_seq + 1:
        return True
    for prev, curr in pairwise(seqs):
        if curr != prev + 1:
            return True
    return bool(not has_more and seqs[-1] != latest)


async def read_session_events(
    db: AsyncSession,
    session_id: str,
    *,
    after_seq: int = 0,
    limit: int = _DEFAULT_PAGE_LIMIT,
    user_id: str | None = None,
) -> EventCursorPage:
    """按 ``(session_id, session_seq)`` 增量读取；不连续/越界 → snapshot_required。"""
    if after_seq < 0:
        raise ValueError("after_seq 不能为负")
    lim = _page_limit(limit)
    session = await db.get(AgentSession, session_id)
    if session is None or (user_id is not None and session.user_id != user_id):
        raise SessionUnavailableError(f"会话不存在或不属于该用户: {session_id}")
    if session.cleared_at is not None:
        # 已清空会话不再有事件；旧游标必须重新取 snapshot。
        return EventCursorPage(
            events=[],
            has_more=False,
            latest_seq=0,
            next_after_seq=after_seq,
            snapshot_required=after_seq > 0,
        )
    latest = await latest_event_seq(db, session_id)
    stmt = (
        select(AgentEvent)
        .where(AgentEvent.session_id == session_id, AgentEvent.session_seq > after_seq)
        .order_by(AgentEvent.session_seq)
        .limit(lim + 1)
    )
    rows = list((await db.scalars(stmt)).all())
    has_more = len(rows) > lim
    page = rows[:lim]
    seqs = [row.session_seq for row in page]
    snapshot_required = _check_dense_page(seqs, after_seq, latest, has_more)
    if snapshot_required:
        return EventCursorPage(
            events=[],
            has_more=False,
            latest_seq=latest,
            next_after_seq=after_seq,
            snapshot_required=True,
        )
    return EventCursorPage(
        events=page,
        has_more=has_more,
        latest_seq=latest,
        next_after_seq=seqs[-1] if seqs else after_seq,
        snapshot_required=False,
    )


async def append_scope_event(
    db: AsyncSession,
    *,
    scope_type: str,
    scope_id: str,
    event_type: str,
    payload_json: Any = "{}",
    expected_version: Any = _UNSET,
) -> AgentScopeEvent:
    """原子追加 scope 事件；可带 expected_version 做 scope 版本 CAS。"""
    _validate_scope(scope_type, scope_id)
    _check_str("event_type", event_type, max_len=64)
    payload = to_json_text(payload_json)
    scope_conditions = [
        AgentScopeEvent.scope_type == scope_type,
        AgentScopeEvent.scope_id == scope_id,
    ]
    last_error: IntegrityError | None = None
    for _ in range(_SEQ_RETRIES):
        version_expr = (
            select(func.coalesce(func.max(AgentScopeEvent.scope_seq), 0))
            .where(*scope_conditions)
            .scalar_subquery()
        )
        select_stmt = select(
            literal(scope_type),
            literal(scope_id),
            version_expr + 1,
            literal(event_type),
            literal(payload),
        )
        if expected_version is not _UNSET:
            select_stmt = select_stmt.where(version_expr == expected_version)
        try:
            async with db.begin_nested():
                result = await db.execute(
                    insert(AgentScopeEvent)
                    .from_select(
                        [
                            "scope_type",
                            "scope_id",
                            "scope_seq",
                            "type",
                            "payload_json",
                        ],
                        select_stmt,
                    )
                    .returning(AgentScopeEvent)
                )
        except IntegrityError as exc:
            last_error = exc
            continue
        event = result.scalar_one_or_none()
        if event is None:
            raise ScopeVersionConflictError(
                f"scope 版本 CAS 失败: {scope_type}/{scope_id} 期望 {expected_version!r}"
            )
        return event
    raise SequenceAllocationError("scope 事件 seq 分配多次冲突") from last_error


async def append_thread_scope_event(
    db: AsyncSession,
    *,
    novel_id: str,
    thread_key: str,
    event_type: str,
    payload_json: Any = "{}",
    expected_version: Any = _UNSET,
) -> AgentScopeEvent:
    """便捷：按 thread_scope_id 追加一条 thread scope 事件。"""
    return await append_scope_event(
        db,
        scope_type="thread",
        scope_id=thread_scope_id(novel_id, thread_key),
        event_type=event_type,
        payload_json=payload_json,
        expected_version=expected_version,
    )


async def latest_scope_version(
    db: AsyncSession, scope_type: str, scope_id: str
) -> int:
    _validate_scope(scope_type, scope_id)
    value = await db.scalar(
        select(func.coalesce(func.max(AgentScopeEvent.scope_seq), 0)).where(
            AgentScopeEvent.scope_type == scope_type,
            AgentScopeEvent.scope_id == scope_id,
        )
    )
    return int(value or 0)


async def read_scope_events(
    db: AsyncSession,
    *,
    scope_type: str,
    scope_id: str,
    after_seq: int = 0,
    limit: int = _DEFAULT_PAGE_LIMIT,
) -> ScopeEventCursorPage:
    """按 ``(scope_type, scope_id, scope_seq)`` 增量读取；不连续/越界 → snapshot_required。"""
    _validate_scope(scope_type, scope_id)
    if after_seq < 0:
        raise ValueError("after_seq 不能为负")
    lim = _page_limit(limit)
    latest = await latest_scope_version(db, scope_type, scope_id)
    stmt = (
        select(AgentScopeEvent)
        .where(
            AgentScopeEvent.scope_type == scope_type,
            AgentScopeEvent.scope_id == scope_id,
            AgentScopeEvent.scope_seq > after_seq,
        )
        .order_by(AgentScopeEvent.scope_seq)
        .limit(lim + 1)
    )
    rows = list((await db.scalars(stmt)).all())
    has_more = len(rows) > lim
    page = rows[:lim]
    seqs = [row.scope_seq for row in page]
    snapshot_required = _check_dense_page(seqs, after_seq, latest, has_more)
    if snapshot_required:
        return ScopeEventCursorPage(
            events=[],
            has_more=False,
            latest_seq=latest,
            next_after_seq=after_seq,
            snapshot_required=True,
        )
    return ScopeEventCursorPage(
        events=page,
        has_more=has_more,
        latest_seq=latest,
        next_after_seq=seqs[-1] if seqs else after_seq,
        snapshot_required=False,
    )


# ── 队列 / run ──────────────────────────────────────────────────────


async def get_active_run(
    db: AsyncSession, user_id: str, novel_id: str, thread_key: str
) -> AgentRun | None:
    stmt = select(AgentRun).where(
        AgentRun.user_id == user_id,
        AgentRun.novel_id == novel_id,
        AgentRun.thread_key == thread_key,
        AgentRun.status.in_(ACTIVE_RUN_STATUSES),
    )
    return (await db.scalars(stmt.limit(1))).first()


async def get_run(
    db: AsyncSession, run_id: str, *, user_id: str | None = None
) -> AgentRun | None:
    row = await db.get(AgentRun, run_id)
    if row is None:
        return None
    if user_id is not None and row.user_id != user_id:
        return None
    return row


async def create_run(
    db: AsyncSession,
    *,
    user_id: str,
    novel_id: str,
    thread_key: str,
    session_id: str,
    inbox_id: str | None = None,
    status: str = "running",
    status_reason: str | None = None,
    policy_snapshot_json: Any = "{}",
    model_snapshot_json: Any = "{}",
    maintenance_generation: int = 0,
    lease_owner: str | None = None,
    lease_until: datetime | None = None,
    run_id: str | None = None,
    now: datetime | None = None,
) -> AgentRun:
    """创建活跃 run；同线程（跨 session）已有活跃 run 时抛 ``ActiveRunExistsError``。

    唯一性由 ``uq_agent_runs_active_thread`` 部分唯一索引兜底（会话无关）。
    只插活跃状态；run 状态机由 worker 层推进。``inbox_id`` 传入时会校验 inbox
    属于同一线程。
    """
    if status not in ACTIVE_RUN_STATUSES:
        raise ValueError(f"create_run 只能创建活跃 run 状态: {status!r}")
    row_id = run_id or _new_id()
    started_at = now or _utcnow()
    select_stmt = (
        select(
            literal(row_id),
            AgentSession.user_id,
            AgentSession.novel_id,
            AgentSession.thread_key,
            AgentSession.id,
            _lit(inbox_id),
            literal(status),
            _lit(status_reason),
            _lit(lease_owner),
            _lit(lease_until),
            literal(to_json_text(policy_snapshot_json)),
            literal(to_json_text(model_snapshot_json)),
            literal(maintenance_generation),
            literal(False),
            literal(started_at),
        )
        .select_from(AgentSession)
        .where(
            AgentSession.id == session_id,
            AgentSession.user_id == user_id,
            AgentSession.novel_id == novel_id,
            AgentSession.thread_key == thread_key,
            AgentSession.cleared_at.is_(None),
        )
    )
    if inbox_id is not None:
        select_stmt = select_stmt.where(
            exists(
                select(AgentInbox.id).where(
                    AgentInbox.id == inbox_id,
                    AgentInbox.user_id == user_id,
                    AgentInbox.novel_id == novel_id,
                    AgentInbox.thread_key == thread_key,
                )
            )
        )
    columns = [
        "id",
        "user_id",
        "novel_id",
        "thread_key",
        "session_id",
        "inbox_id",
        "status",
        "status_reason",
        "lease_owner",
        "lease_until",
        "policy_snapshot_json",
        "model_snapshot_json",
        "maintenance_generation",
        "cancel_requested",
        "started_at",
    ]
    try:
        async with db.begin_nested():
            result = await db.execute(insert(AgentRun).from_select(columns, select_stmt))
    except IntegrityError as exc:
        existing = await get_active_run(db, user_id, novel_id, thread_key)
        if existing is not None:
            raise ActiveRunExistsError(
                f"线程已有活跃 run: {existing.id}"
            ) from exc
        raise
    if (result.rowcount or 0) == 0:
        raise SessionUnavailableError(
            f"会话不存在/已清空/不属于该线程或 inbox 不匹配: {session_id}"
        )
    row = await db.get(AgentRun, row_id)
    if row is None:
        raise AgentRepositoryError("run 写入后无法回读")
    return row


async def update_run_status(
    db: AsyncSession,
    run_id: str,
    *,
    status: str,
    expected_status: Any = _UNSET,
    status_reason: Any = _UNSET,
    ended_at: Any = _UNSET,
    error: Any = _UNSET,
    lease_owner: Any = _UNSET,
    lease_until: Any = _UNSET,
    cancel_requested: Any = _UNSET,
    policy_snapshot_json: Any = _UNSET,
    model_snapshot_json: Any = _UNSET,
) -> AgentRun:
    """CAS 更新 run（``expected_status`` 可为状态名或状态序列）；不做迁移合法性表。"""
    _validate_run_status(status)
    row = await db.get(AgentRun, run_id)
    if row is None:
        raise AgentNotFoundError(f"run 不存在: {run_id}")
    values: dict[str, Any] = {"status": status}
    for name, value in (
        ("status_reason", status_reason),
        ("ended_at", ended_at),
        ("error", error),
        ("lease_owner", lease_owner),
        ("lease_until", lease_until),
        ("cancel_requested", cancel_requested),
    ):
        if value is not _UNSET:
            values[name] = value
    if policy_snapshot_json is not _UNSET:
        values["policy_snapshot_json"] = to_json_text(policy_snapshot_json)
    if model_snapshot_json is not _UNSET:
        values["model_snapshot_json"] = to_json_text(model_snapshot_json)
    conditions = [AgentRun.id == run_id]
    if expected_status is not _UNSET:
        allowed = (
            (expected_status,) if isinstance(expected_status, str) else tuple(expected_status)
        )
        for value in allowed:
            _validate_run_status(value)
        conditions.append(AgentRun.status.in_(allowed))
    result = await db.execute(
        update(AgentRun)
        .where(*conditions)
        .values(**values)
        .execution_options(synchronize_session=False)
    )
    if (result.rowcount or 0) == 0:
        raise RunStatusConflictError(f"run 状态 CAS 失败: {run_id} 期望 {expected_status!r}")
    await db.refresh(row)
    return row


async def list_runs(
    db: AsyncSession,
    *,
    user_id: str | None = None,
    novel_id: str | None = None,
    thread_key: str | None = None,
    session_id: str | None = None,
    status: str | None = None,
    limit: int | None = None,
) -> list[AgentRun]:
    conditions: list[Any] = []
    if user_id is not None:
        conditions.append(AgentRun.user_id == user_id)
    if novel_id is not None:
        conditions.append(AgentRun.novel_id == novel_id)
    if thread_key is not None:
        conditions.append(AgentRun.thread_key == thread_key)
    if session_id is not None:
        conditions.append(AgentRun.session_id == session_id)
    if status is not None:
        _validate_run_status(status)
        conditions.append(AgentRun.status == status)
    stmt = select(AgentRun).where(*conditions).order_by(
        AgentRun.started_at.asc(), AgentRun.id.asc()
    )
    lim = _optional_limit(limit)
    if lim is not None:
        stmt = stmt.limit(lim)
    return list((await db.scalars(stmt)).all())


async def count_active_runs(
    db: AsyncSession,
    *,
    user_id: str | None = None,
    novel_id: str | None = None,
) -> int:
    conditions = [AgentRun.status.in_(ACTIVE_RUN_STATUSES)]
    if user_id is not None:
        conditions.append(AgentRun.user_id == user_id)
    if novel_id is not None:
        conditions.append(AgentRun.novel_id == novel_id)
    value = await db.scalar(
        select(func.count()).select_from(AgentRun).where(*conditions)
    )
    return int(value or 0)


async def concurrency_stats(
    db: AsyncSession, *, user_id: str, novel_id: str
) -> ConcurrencyStats:
    """每用户/每书活跃 run 计数（活跃含 waiting_approval/cancelling）。"""
    user_active = await count_active_runs(db, user_id=user_id)
    book_active = await count_active_runs(db, user_id=user_id, novel_id=novel_id)
    return ConcurrencyStats(user_active_runs=user_active, book_active_runs=book_active)


async def enqueue_inbox_item(
    db: AsyncSession,
    *,
    user_id: str,
    novel_id: str,
    thread_key: str,
    session_id: str,
    request_id: str,
    payload_json: Any = "{}",
    status: str = "queued",
    status_reason: str | None = None,
    maintenance_generation: int = 0,
    position: int | None = None,
    inbox_id: str | None = None,
    now: datetime | None = None,
) -> AgentInbox:
    """持久化线程 inbox 项；``position`` 缺省时原子取线程内 max+1。"""
    _check_str("request_id", request_id, max_len=64)
    validate_inbox_state(status, status_reason)
    if status not in INBOX_PENDING_STATUSES:
        raise ValueError("入队只能是待处理状态")
    payload = to_json_text(payload_json)
    ts = now or _utcnow()
    row_id = inbox_id or _new_id()
    if position is None:
        position_expr = (
            select(func.coalesce(func.max(AgentInbox.position), 0) + 1)
            .where(
                AgentInbox.user_id == user_id,
                AgentInbox.novel_id == novel_id,
                AgentInbox.thread_key == thread_key,
            )
            .scalar_subquery()
        )
    else:
        if position <= 0:
            raise ValueError("position 必须是正整数")
        position_expr = literal(position)
    select_stmt = (
        select(
            literal(row_id),
            literal(user_id),
            literal(novel_id),
            literal(thread_key),
            AgentSession.id,
            literal(request_id),
            literal(payload),
            literal(status),
            _lit(status_reason),
            position_expr,
            _lit(None),
            literal(maintenance_generation),
            literal(ts),
            literal(ts),
            _lit(None),
        )
        .select_from(AgentSession)
        .where(
            AgentSession.id == session_id,
            AgentSession.user_id == user_id,
            AgentSession.novel_id == novel_id,
            AgentSession.thread_key == thread_key,
            AgentSession.cleared_at.is_(None),
        )
    )
    columns = [
        "id",
        "user_id",
        "novel_id",
        "thread_key",
        "session_id",
        "request_id",
        "payload_json",
        "status",
        "status_reason",
        "position",
        "run_id",
        "maintenance_generation",
        "created_at",
        "updated_at",
        "consumed_at",
    ]
    try:
        async with db.begin_nested():
            result = await db.execute(insert(AgentInbox).from_select(columns, select_stmt))
    except IntegrityError as exc:
        existing = await get_inbox_by_request_id(db, request_id)
        if existing is not None:
            raise InboxRequestConflictError(
                f"request_id 已存在: {request_id} (inbox {existing.id})"
            ) from exc
        raise
    if (result.rowcount or 0) == 0:
        raise SessionUnavailableError(
            f"会话不存在/已清空/不属于该线程: {session_id}"
        )
    row = await db.get(AgentInbox, row_id)
    if row is None:
        raise AgentRepositoryError("inbox 写入后无法回读")
    return row


async def get_inbox_item(
    db: AsyncSession, inbox_id: str, *, user_id: str | None = None
) -> AgentInbox | None:
    row = await db.get(AgentInbox, inbox_id)
    if row is None:
        return None
    if user_id is not None and row.user_id != user_id:
        return None
    return row


async def get_inbox_by_request_id(
    db: AsyncSession, request_id: str, *, user_id: str | None = None
) -> AgentInbox | None:
    stmt = select(AgentInbox).where(AgentInbox.request_id == request_id)
    if user_id is not None:
        stmt = stmt.where(AgentInbox.user_id == user_id)
    return (await db.scalars(stmt)).first()


async def list_inbox_items(
    db: AsyncSession,
    *,
    user_id: str,
    novel_id: str,
    thread_key: str,
    include_terminal: bool = False,
    statuses: Any = None,
    limit: int | None = None,
) -> list[AgentInbox]:
    conditions = [
        AgentInbox.user_id == user_id,
        AgentInbox.novel_id == novel_id,
        AgentInbox.thread_key == thread_key,
    ]
    if statuses is not None:
        if isinstance(statuses, str):
            statuses = [statuses]
        status_list = list(statuses)
        for value in status_list:
            if value not in INBOX_STATUSES:
                raise ValueError(f"未知 inbox 状态: {value!r}")
        conditions.append(AgentInbox.status.in_(status_list))
    elif not include_terminal:
        conditions.append(AgentInbox.status.in_(INBOX_PENDING_STATUSES))
    stmt = select(AgentInbox).where(*conditions).order_by(
        AgentInbox.position.asc(), AgentInbox.created_at.asc(), AgentInbox.id.asc()
    )
    lim = _optional_limit(limit)
    if lim is not None:
        stmt = stmt.limit(lim)
    return list((await db.scalars(stmt)).all())

async def update_inbox_item(
    db: AsyncSession,
    inbox_id: str,
    *,
    expected_status: Any = _UNSET,
    status: Any = _UNSET,
    status_reason: Any = _UNSET,
    run_id: Any = _UNSET,
    payload_json: Any = _UNSET,
    maintenance_generation: Any = _UNSET,
    consumed_at: Any = _UNSET,
    now: datetime | None = None,
) -> AgentInbox:
    """CAS 更新 inbox 项（只做枚举校验和 ``expected_status`` 匹配，不做状态机）。"""
    row = await db.get(AgentInbox, inbox_id)
    if row is None:
        raise AgentNotFoundError(f"inbox 项不存在: {inbox_id}")
    values: dict[str, Any] = {}
    if status is not _UNSET:
        values["status"] = status
    if status_reason is not _UNSET:
        values["status_reason"] = status_reason
    if run_id is not _UNSET:
        values["run_id"] = run_id
    if payload_json is not _UNSET:
        values["payload_json"] = to_json_text(payload_json)
    if maintenance_generation is not _UNSET:
        values["maintenance_generation"] = maintenance_generation
    if consumed_at is not _UNSET:
        values["consumed_at"] = consumed_at
    resulting_status = values.get("status", row.status)
    resulting_reason = values.get("status_reason", row.status_reason)
    validate_inbox_state(resulting_status, resulting_reason)
    if not values:
        return row
    conditions = [AgentInbox.id == inbox_id]
    if expected_status is not _UNSET:
        allowed = (
            (expected_status,) if isinstance(expected_status, str) else tuple(expected_status)
        )
        for value in allowed:
            if value not in INBOX_STATUSES:
                raise ValueError(f"未知 inbox 状态: {value!r}")
        conditions.append(AgentInbox.status.in_(allowed))
    values["updated_at"] = now or _utcnow()
    result = await db.execute(
        update(AgentInbox)
        .where(*conditions)
        .values(**values)
        .execution_options(synchronize_session=False)
    )
    if (result.rowcount or 0) == 0:
        raise InboxStatusConflictError(
            f"inbox 状态 CAS 失败: {inbox_id} 期望 {expected_status!r}"
        )
    await db.refresh(row)
    return row


async def set_thread_queue_summary(
    db: AsyncSession,
    *,
    user_id: str,
    novel_id: str,
    thread_key: str,
    queue_state: str,
    queue_reason: str | None = None,
    expected_queue_state: Any = _UNSET,
    now: datetime | None = None,
) -> AgentThread:
    """写线程队列摘要（四态与原因枚举校验；原因/迁移规则由队列层负责）。"""
    validate_inbox_state(queue_state, queue_reason)
    thread = await get_or_create_thread(db, user_id, novel_id, thread_key)
    ts = now or _utcnow()
    conditions = [
        AgentThread.user_id == user_id,
        AgentThread.novel_id == novel_id,
        AgentThread.thread_key == thread_key,
    ]
    if expected_queue_state is not _UNSET:
        conditions.append(AgentThread.queue_state == expected_queue_state)
    result = await db.execute(
        update(AgentThread)
        .where(*conditions)
        .values(
            queue_state=queue_state,
            queue_reason=queue_reason,
            queue_updated_at=ts,
            updated_at=ts,
        )
        .execution_options(synchronize_session=False)
    )
    if (result.rowcount or 0) == 0:
        raise QueueStateConflictError(
            f"线程队列摘要 CAS 失败: 期望 {expected_queue_state!r}"
        )
    await db.refresh(thread)
    return thread


async def queue_depth(
    db: AsyncSession, *, user_id: str, novel_id: str, thread_key: str
) -> int:
    value = await db.scalar(
        select(func.count())
        .select_from(AgentInbox)
        .where(
            AgentInbox.user_id == user_id,
            AgentInbox.novel_id == novel_id,
            AgentInbox.thread_key == thread_key,
            AgentInbox.status.in_(INBOX_PENDING_STATUSES),
        )
    )
    return int(value or 0)


async def thread_queue_summary(
    db: AsyncSession, *, user_id: str, novel_id: str, thread_key: str
) -> QueueSummary | None:
    """线程队列摘要：线程持久 queue_state/reason + 四态计数 + 活跃 run + 下一 position。"""
    thread = await get_thread(db, user_id, novel_id, thread_key)
    if thread is None:
        return None
    rows = await db.execute(
        select(AgentInbox.status, func.count())
        .where(
            AgentInbox.user_id == user_id,
            AgentInbox.novel_id == novel_id,
            AgentInbox.thread_key == thread_key,
            AgentInbox.status.in_(INBOX_PENDING_STATUSES),
        )
        .group_by(AgentInbox.status)
    )
    counts = {status: int(count) for status, count in rows.all()}
    max_position = await db.scalar(
        select(func.coalesce(func.max(AgentInbox.position), 0)).where(
            AgentInbox.user_id == user_id,
            AgentInbox.novel_id == novel_id,
            AgentInbox.thread_key == thread_key,
        )
    )
    active = await get_active_run(db, user_id, novel_id, thread_key)
    pending_count = sum(counts.values())
    return QueueSummary(
        queue_state=thread.queue_state,
        queue_reason=thread.queue_reason,
        pending_count=pending_count,
        queued_count=counts.get("queued", 0),
        paused_count=counts.get("paused", 0),
        held_after_restart_count=counts.get("held_after_restart", 0),
        held_after_logout_count=counts.get("held_after_logout", 0),
        active_run_id=active.id if active is not None else None,
        next_position=int(max_position or 0) + 1,
    )


async def thread_is_idle(
    db: AsyncSession, *, user_id: str, novel_id: str, thread_key: str
) -> bool:
    """线程无活跃 run 且无任何待处理队列项（含 paused/held）时为空闲。"""
    if await get_active_run(db, user_id, novel_id, thread_key) is not None:
        return False
    return await queue_depth(db, user_id=user_id, novel_id=novel_id, thread_key=thread_key) == 0


# ── 维护 fence 只读基础（取得/释放/重绑由 1.6 实现）──────────────────


async def get_active_maintenance_fence(
    db: AsyncSession, scope_type: str, scope_id: str
) -> AgentMaintenanceFence | None:
    if scope_type not in ("user", "book"):
        raise ValueError("fence scope_type 只能是 user/book")
    stmt = select(AgentMaintenanceFence).where(
        AgentMaintenanceFence.scope_type == scope_type,
        AgentMaintenanceFence.scope_id == scope_id,
        AgentMaintenanceFence.status == "active",
    )
    return (await db.scalars(stmt.limit(1))).first()


async def latest_maintenance_generation(
    db: AsyncSession, scope_type: str, scope_id: str
) -> int:
    if scope_type not in ("user", "book"):
        raise ValueError("fence scope_type 只能是 user/book")
    value = await db.scalar(
        select(func.coalesce(func.max(AgentMaintenanceFence.generation), 0)).where(
            AgentMaintenanceFence.scope_type == scope_type,
            AgentMaintenanceFence.scope_id == scope_id,
        )
    )
    return int(value or 0)


async def next_maintenance_generation(
    db: AsyncSession, scope_type: str, scope_id: str
) -> int:
    """供 1.6 取得 fence 时取单调新 generation（本函数不写库）。"""
    return await latest_maintenance_generation(db, scope_type, scope_id) + 1


# ── agent_commands 幂等基础 ──────────────────────────────────────────


def _command_signature(
    command_type: str,
    payload_json: str,
    novel_id: str | None,
    thread_key: str | None,
    session_id: str | None,
) -> tuple[str, str, str | None, str | None, str | None]:
    return (
        command_type,
        _canonical_json(payload_json),
        novel_id,
        thread_key,
        session_id,
    )


def _check_command_match(
    row: AgentCommand,
    *,
    user_id: str,
    command_type: str,
    payload_json: str,
    novel_id: str | None,
    thread_key: str | None,
    session_id: str | None,
) -> None:
    if row.user_id != user_id:
        raise CommandConflictError(f"command_id 已被其它用户使用: {row.command_id}")
    if _command_signature(
        row.type, row.payload_json, row.novel_id, row.thread_key, row.session_id
    ) != _command_signature(
        command_type, payload_json, novel_id, thread_key, session_id
    ):
        raise CommandConflictError(
            f"command_id 重放载荷不一致: {row.command_id}"
        )


async def get_command(
    db: AsyncSession, command_id: str, *, user_id: str | None = None
) -> AgentCommand | None:
    stmt = select(AgentCommand).where(AgentCommand.command_id == command_id)
    if user_id is not None:
        stmt = stmt.where(AgentCommand.user_id == user_id)
    return (await db.scalars(stmt)).first()


async def claim_command(
    db: AsyncSession,
    *,
    command_id: str,
    user_id: str,
    command_type: str,
    payload_json: Any = "{}",
    novel_id: str | None = None,
    thread_key: str | None = None,
    session_id: str | None = None,
) -> tuple[AgentCommand, bool]:
    """幂等占位：返回 ``(command_row, created)``。

    - 新 command_id：插入（``result_json=None``，调用方执行后 ``complete_command``）。
    - 同 id 同用户/类型/载荷/作用域：返回原行，``created=False``（重放）。
    - 同 id 任一不同：``CommandConflictError``（不执行第二个请求）。
    """
    _check_str("command_id", command_id, max_len=64)
    _check_str("command_type", command_type, max_len=64)
    payload = _canonical_json(to_json_text(payload_json))
    existing = await get_command(db, command_id)
    if existing is not None:
        _check_command_match(
            existing,
            user_id=user_id,
            command_type=command_type,
            payload_json=payload,
            novel_id=novel_id,
            thread_key=thread_key,
            session_id=session_id,
        )
        return existing, False
    row = AgentCommand(
        command_id=command_id,
        user_id=user_id,
        novel_id=novel_id,
        thread_key=thread_key,
        session_id=session_id,
        type=command_type,
        payload_json=payload,
        result_json=None,
    )
    try:
        async with db.begin_nested():
            db.add(row)
            await db.flush()
    except IntegrityError:
        if row in db:
            db.expunge(row)
        existing = await get_command(db, command_id)
        if existing is None:
            raise
        _check_command_match(
            existing,
            user_id=user_id,
            command_type=command_type,
            payload_json=payload,
            novel_id=novel_id,
            thread_key=thread_key,
            session_id=session_id,
        )
        return existing, False
    return row, True


async def complete_command(
    db: AsyncSession, command_id: str, result_json: Any = "{}"
) -> AgentCommand:
    """写入命令结果；已有结果时不覆盖（重放返回最先落库的原结果）。"""
    row = await get_command(db, command_id)
    if row is None:
        raise AgentNotFoundError(f"命令不存在: {command_id}")
    if row.result_json is None:
        row.result_json = to_json_text(result_json)
        await db.flush()
    return row


async def save_command_result(
    db: AsyncSession,
    *,
    command_id: str,
    user_id: str,
    command_type: str,
    payload_json: Any = "{}",
    result_json: Any = "{}",
    novel_id: str | None = None,
    thread_key: str | None = None,
    session_id: str | None = None,
) -> AgentCommand:
    """一次性保存幂等命令结果（重放返回原结果；载荷冲突抛错）。"""
    row, _created = await claim_command(
        db,
        command_id=command_id,
        user_id=user_id,
        command_type=command_type,
        payload_json=payload_json,
        novel_id=novel_id,
        thread_key=thread_key,
        session_id=session_id,
    )
    if row.result_json is None:
        row.result_json = to_json_text(result_json)
        await db.flush()
    return row


# ── attempt / request ────────────────────────────────────────────────


async def _require_live_session(
    db: AsyncSession, session_id: str, *, user_id: str | None = None
) -> AgentSession:
    row = await db.get(AgentSession, session_id)
    if row is None or row.cleared_at is not None:
        raise SessionUnavailableError(f"会话不存在或已清空: {session_id}")
    if user_id is not None and row.user_id != user_id:
        raise SessionUnavailableError(f"会话不属于该用户: {session_id}")
    return row


async def create_attempt(
    db: AsyncSession,
    *,
    session_id: str,
    run_id: str,
    message_id: str | None = None,
    status: str = "streaming",
    content: str = "",
    tokens_in: int = 0,
    tokens_out: int = 0,
    user_id: str | None = None,
) -> AgentAttempt:
    await _require_live_session(db, session_id, user_id=user_id)
    row = AgentAttempt(
        session_id=session_id,
        run_id=run_id,
        message_id=message_id,
        status=status,
        content=content,
        tokens_in=tokens_in,
        tokens_out=tokens_out,
    )
    db.add(row)
    await db.flush()
    return row


async def update_attempt(
    db: AsyncSession,
    attempt_id: str,
    *,
    status: Any = _UNSET,
    content: Any = _UNSET,
    tokens_in: Any = _UNSET,
    tokens_out: Any = _UNSET,
    message_id: Any = _UNSET,
) -> AgentAttempt:
    row = await db.get(AgentAttempt, attempt_id)
    if row is None:
        raise AgentNotFoundError(f"attempt 不存在: {attempt_id}")
    if status is not _UNSET:
        row.status = status
    if content is not _UNSET:
        row.content = content
    if tokens_in is not _UNSET:
        row.tokens_in = tokens_in
    if tokens_out is not _UNSET:
        row.tokens_out = tokens_out
    if message_id is not _UNSET:
        row.message_id = message_id
    row.updated_at = _utcnow()
    await db.flush()
    return row


async def get_attempt(
    db: AsyncSession, attempt_id: str, *, user_id: str | None = None
) -> AgentAttempt | None:
    stmt = select(AgentAttempt).where(AgentAttempt.id == attempt_id)
    if user_id is not None:
        stmt = stmt.join(AgentSession, AgentSession.id == AgentAttempt.session_id).where(
            AgentSession.user_id == user_id
        )
    return (await db.scalars(stmt)).first()


async def list_attempts(
    db: AsyncSession,
    *,
    session_id: str | None = None,
    run_id: str | None = None,
    message_id: str | None = None,
    user_id: str | None = None,
    limit: int | None = None,
) -> list[AgentAttempt]:
    conditions: list[Any] = []
    if session_id is not None:
        conditions.append(AgentAttempt.session_id == session_id)
    if run_id is not None:
        conditions.append(AgentAttempt.run_id == run_id)
    if message_id is not None:
        conditions.append(AgentAttempt.message_id == message_id)
    stmt = select(AgentAttempt).where(*conditions)
    if user_id is not None:
        stmt = stmt.join(AgentSession, AgentSession.id == AgentAttempt.session_id).where(
            AgentSession.user_id == user_id
        )
    stmt = stmt.order_by(AgentAttempt.started_at.asc(), AgentAttempt.id.asc())
    lim = _optional_limit(limit)
    if lim is not None:
        stmt = stmt.limit(lim)
    return list((await db.scalars(stmt)).all())


async def create_request(
    db: AsyncSession,
    *,
    session_id: str,
    run_id: str | None = None,
    attempt_id: str | None = None,
    provider: str = "",
    model: str = "",
    context_window: int | None = None,
    max_output: int | None = None,
    thinking_json: Any = "{}",
    tool_manifest_hash: str | None = None,
    system_prompt_hash: str | None = None,
    prompt_pack_version: str | None = None,
    persona_hash: str | None = None,
    usage_json: Any = "{}",
    user_id: str | None = None,
) -> AgentRequest:
    await _require_live_session(db, session_id, user_id=user_id)
    row = AgentRequest(
        session_id=session_id,
        run_id=run_id,
        attempt_id=attempt_id,
        provider=provider,
        model=model,
        context_window=context_window,
        max_output=max_output,
        thinking_json=to_json_text(thinking_json),
        tool_manifest_hash=tool_manifest_hash,
        system_prompt_hash=system_prompt_hash,
        prompt_pack_version=prompt_pack_version,
        persona_hash=persona_hash,
        usage_json=to_json_text(usage_json),
    )
    db.add(row)
    await db.flush()
    return row


async def update_request(
    db: AsyncSession,
    request_id: str,
    *,
    provider: Any = _UNSET,
    model: Any = _UNSET,
    context_window: Any = _UNSET,
    max_output: Any = _UNSET,
    thinking_json: Any = _UNSET,
    tool_manifest_hash: Any = _UNSET,
    system_prompt_hash: Any = _UNSET,
    prompt_pack_version: Any = _UNSET,
    persona_hash: Any = _UNSET,
    usage_json: Any = _UNSET,
) -> AgentRequest:
    row = await db.get(AgentRequest, request_id)
    if row is None:
        raise AgentNotFoundError(f"request 不存在: {request_id}")
    for name, value in (
        ("provider", provider),
        ("model", model),
        ("context_window", context_window),
        ("max_output", max_output),
        ("tool_manifest_hash", tool_manifest_hash),
        ("system_prompt_hash", system_prompt_hash),
        ("prompt_pack_version", prompt_pack_version),
        ("persona_hash", persona_hash),
    ):
        if value is not _UNSET:
            setattr(row, name, value)
    if thinking_json is not _UNSET:
        row.thinking_json = to_json_text(thinking_json)
    if usage_json is not _UNSET:
        row.usage_json = to_json_text(usage_json)
    await db.flush()
    return row


async def update_request_usage(
    db: AsyncSession, request_id: str, usage_json: Any
) -> AgentRequest:
    return await update_request(db, request_id, usage_json=usage_json)


async def get_request(
    db: AsyncSession, request_id: str, *, user_id: str | None = None
) -> AgentRequest | None:
    stmt = select(AgentRequest).where(AgentRequest.id == request_id)
    if user_id is not None:
        stmt = stmt.join(AgentSession, AgentSession.id == AgentRequest.session_id).where(
            AgentSession.user_id == user_id
        )
    return (await db.scalars(stmt)).first()


async def list_requests(
    db: AsyncSession,
    *,
    session_id: str | None = None,
    run_id: str | None = None,
    attempt_id: str | None = None,
    user_id: str | None = None,
    limit: int | None = None,
) -> list[AgentRequest]:
    conditions: list[Any] = []
    if session_id is not None:
        conditions.append(AgentRequest.session_id == session_id)
    if run_id is not None:
        conditions.append(AgentRequest.run_id == run_id)
    if attempt_id is not None:
        conditions.append(AgentRequest.attempt_id == attempt_id)
    stmt = select(AgentRequest).where(*conditions)
    if user_id is not None:
        stmt = stmt.join(AgentSession, AgentSession.id == AgentRequest.session_id).where(
            AgentSession.user_id == user_id
        )
    stmt = stmt.order_by(AgentRequest.created_at.asc(), AgentRequest.id.asc())
    lim = _optional_limit(limit)
    if lim is not None:
        stmt = stmt.limit(lim)
    return list((await db.scalars(stmt)).all())


# ── 按 scope 清理 / 幂等删除基础（不含 fence/tombstone/命令编排）────────


async def _count_query(db: AsyncSession, model: Any, *conditions: Any) -> int:
    value = await db.scalar(
        select(func.count()).select_from(model).where(*conditions)
    )
    return int(value or 0)


async def _user_novel_ids(db: AsyncSession, user_id: str) -> list[str]:
    ids: set[str] = set()
    for model in (
        AgentThread,
        AgentSession,
        AgentRun,
        AgentInbox,
        AgentBookGrant,
        AgentApproval,
        AgentInteraction,
        AgentMigrationPending,
        AgentBackupBinding,
    ):
        rows = await db.scalars(
            select(model.novel_id)
            .where(model.user_id == user_id, model.novel_id.is_not(None))
            .distinct()
        )
        ids.update(value for value in rows if value)
    return sorted(ids)


def _scope_event_condition_for_book(novel_id: str) -> Any:
    return or_(
        and_(AgentScopeEvent.scope_type == "book", AgentScopeEvent.scope_id == novel_id),
        and_(
            AgentScopeEvent.scope_type == "thread",
            AgentScopeEvent.scope_id.startswith(f"{novel_id}:"),
        ),
    )


async def count_scope_rows(
    db: AsyncSession, *, user_id: str, novel_id: str | None = None
) -> dict[str, int]:
    """按 user（或 user+novel）统计各 agent_* 表行数，供清理/幂等断言使用。"""
    counts: dict[str, int] = {}
    session_ids = select(AgentSession.id).where(AgentSession.user_id == user_id)
    run_ids = select(AgentRun.id).where(AgentRun.user_id == user_id)
    if novel_id is not None:
        session_ids = session_ids.where(AgentSession.novel_id == novel_id)
        run_ids = run_ids.where(AgentRun.novel_id == novel_id)

    def scoped(model: Any) -> tuple[Any, ...]:
        conditions: list[Any] = [model.user_id == user_id]
        if novel_id is not None:
            conditions.append(model.novel_id == novel_id)
        return tuple(conditions)

    counts["agent_threads"] = await _count_query(db, AgentThread, *scoped(AgentThread))
    counts["agent_sessions"] = await _count_query(db, AgentSession, *scoped(AgentSession))
    counts["agent_messages"] = await _count_query(
        db, AgentMessage, AgentMessage.session_id.in_(session_ids)
    )
    counts["agent_attempts"] = await _count_query(
        db, AgentAttempt, AgentAttempt.session_id.in_(session_ids)
    )
    counts["agent_events"] = await _count_query(
        db, AgentEvent, AgentEvent.session_id.in_(session_ids)
    )
    counts["agent_inbox"] = await _count_query(db, AgentInbox, *scoped(AgentInbox))
    command_conditions: list[Any] = [AgentCommand.user_id == user_id]
    if novel_id is not None:
        command_conditions.append(
            or_(
                AgentCommand.novel_id == novel_id,
                AgentCommand.session_id.in_(session_ids),
            )
        )
    counts["agent_commands"] = await _count_query(db, AgentCommand, *command_conditions)
    counts["agent_runs"] = await _count_query(db, AgentRun, *scoped(AgentRun))
    counts["agent_requests"] = await _count_query(
        db, AgentRequest, AgentRequest.session_id.in_(session_ids)
    )
    counts["agent_context_sources"] = await _count_query(
        db, AgentContextSource, AgentContextSource.session_id.in_(session_ids)
    )
    counts["agent_approvals"] = await _count_query(db, AgentApproval, *scoped(AgentApproval))
    counts["agent_artifacts"] = await _count_query(
        db, AgentArtifact, AgentArtifact.session_id.in_(session_ids)
    )
    counts["agent_write_effects"] = await _count_query(
        db, AgentWriteEffect, AgentWriteEffect.run_id.in_(run_ids)
    )
    counts["agent_compactions"] = await _count_query(
        db, AgentCompaction, AgentCompaction.session_id.in_(session_ids)
    )
    counts["agent_book_grants"] = await _count_query(db, AgentBookGrant, *scoped(AgentBookGrant))
    if novel_id is not None:
        fence_condition = and_(
            AgentMaintenanceFence.scope_type == "book",
            AgentMaintenanceFence.scope_id == novel_id,
        )
        interaction_conditions = (
            AgentInteraction.user_id == user_id,
            AgentInteraction.novel_id == novel_id,
        )
        backup_conditions = (
            AgentBackupBinding.user_id == user_id,
            AgentBackupBinding.novel_id == novel_id,
        )
        pending_conditions = (
            AgentMigrationPending.user_id == user_id,
            AgentMigrationPending.novel_id == novel_id,
        )
        counts["agent_scope_events"] = await _count_query(
            db, AgentScopeEvent, _scope_event_condition_for_book(novel_id)
        )
    else:
        novel_ids = await _user_novel_ids(db, user_id)
        fence_conditions = [
            and_(
                AgentMaintenanceFence.scope_type == "user",
                AgentMaintenanceFence.scope_id == user_id,
            )
        ]
        scope_conditions = [
            and_(
                AgentScopeEvent.scope_type == "user",
                AgentScopeEvent.scope_id == user_id,
            )
        ]
        for nid in novel_ids:
            fence_conditions.append(
                and_(
                    AgentMaintenanceFence.scope_type == "book",
                    AgentMaintenanceFence.scope_id == nid,
                )
            )
            scope_conditions.append(
                and_(
                    AgentScopeEvent.scope_type == "book",
                    AgentScopeEvent.scope_id == nid,
                )
            )
            scope_conditions.append(
                and_(
                    AgentScopeEvent.scope_type == "thread",
                    AgentScopeEvent.scope_id.startswith(f"{nid}:"),
                )
            )
        fence_condition = or_(*fence_conditions)
        interaction_conditions = (AgentInteraction.user_id == user_id,)
        backup_conditions = (AgentBackupBinding.user_id == user_id,)
        pending_conditions = (AgentMigrationPending.user_id == user_id,)
        counts["agent_scope_events"] = await _count_query(
            db, AgentScopeEvent, or_(*scope_conditions)
        )
    counts["agent_maintenance_fences"] = await _count_query(
        db, AgentMaintenanceFence, fence_condition
    )
    counts["agent_migration_pending"] = await _count_query(
        db, AgentMigrationPending, *pending_conditions
    )
    counts["agent_interactions"] = await _count_query(
        db, AgentInteraction, *interaction_conditions
    )
    counts["agent_backup_bindings"] = await _count_query(
        db, AgentBackupBinding, *backup_conditions
    )
    if novel_id is None:
        counts["agent_migration_records"] = await _count_query(
            db, AgentMigrationRecord, AgentMigrationRecord.user_id == user_id
        )
        counts["agent_account_states"] = await _count_query(
            db, AgentAccountState, AgentAccountState.user_id == user_id
        )
    return counts


async def _delete_all(db: AsyncSession, model: Any, *conditions: Any) -> int:
    result = await db.execute(
        delete(model).where(*conditions).execution_options(synchronize_session="fetch")
    )
    return int(result.rowcount or 0)


_SESSION_SCOPED_MODELS: tuple[tuple[str, Any], ...] = (
    ("agent_messages", AgentMessage),
    ("agent_attempts", AgentAttempt),
    ("agent_events", AgentEvent),
    ("agent_requests", AgentRequest),
    ("agent_context_sources", AgentContextSource),
    ("agent_compactions", AgentCompaction),
    ("agent_artifacts", AgentArtifact),
    ("agent_questions", AgentQuestion),
)


async def delete_session_contents(
    db: AsyncSession, session_id: str, *, user_id: str | None = None
) -> dict[str, int]:
    """删除单个 session 范围内的助手行（不删 session 行/墓碑、不动书级数据）。

    幂等：不存在/不属于该 user 时返回全 0。调用方（1.4/1.5）负责“仅归档会话可清”
    守卫与 ``mark_session_cleared``；这里只是事务内删除基础。
    """
    counts: dict[str, int] = {}
    session = await db.get(AgentSession, session_id)
    if session is None or (user_id is not None and session.user_id != user_id):
        counts["agent_write_effects"] = 0
        for name, _model in _SESSION_SCOPED_MODELS:
            counts[name] = 0
        for name in (
            "agent_approvals",
            "agent_interactions",
            "agent_inbox",
            "agent_commands",
            "agent_runs",
        ):
            counts[name] = 0
        return counts
    run_ids = list(
        (await db.scalars(select(AgentRun.id).where(AgentRun.session_id == session_id))).all()
    )
    if run_ids:
        counts["agent_write_effects"] = await _delete_all(
            db, AgentWriteEffect, AgentWriteEffect.run_id.in_(run_ids)
        )
    else:
        counts["agent_write_effects"] = 0
    for name, model in _SESSION_SCOPED_MODELS:
        counts[name] = await _delete_all(db, model, model.session_id == session_id)
    counts["agent_approvals"] = await _delete_all(
        db, AgentApproval, AgentApproval.session_id == session_id
    )
    counts["agent_interactions"] = await _delete_all(
        db, AgentInteraction, AgentInteraction.session_id == session_id
    )
    counts["agent_inbox"] = await _delete_all(
        db, AgentInbox, AgentInbox.session_id == session_id
    )
    counts["agent_commands"] = await _delete_all(
        db, AgentCommand, AgentCommand.session_id == session_id
    )
    counts["agent_runs"] = await _delete_all(
        db, AgentRun, AgentRun.session_id == session_id
    )
    return counts


async def delete_thread_scope(
    db: AsyncSession, *, user_id: str, novel_id: str, thread_key: str
) -> dict[str, int]:
    """删除单个线程的全部助手行（含全部 session/run/事件/队列/命令）。

    不含维护 fence 取得/取消/墓碑编排（1.6 服务负责）。幂等：线程不存在时返回全 0。
    """
    counts: dict[str, int] = {}
    session_ids = list(
        (
            await db.scalars(
                select(AgentSession.id).where(
                    AgentSession.user_id == user_id,
                    AgentSession.novel_id == novel_id,
                    AgentSession.thread_key == thread_key,
                )
            )
        ).all()
    )
    run_ids = list(
        (
            await db.scalars(
                select(AgentRun.id).where(
                    AgentRun.user_id == user_id,
                    AgentRun.novel_id == novel_id,
                    AgentRun.thread_key == thread_key,
                )
            )
        ).all()
    )
    if run_ids:
        counts["agent_write_effects"] = await _delete_all(
            db, AgentWriteEffect, AgentWriteEffect.run_id.in_(run_ids)
        )
    else:
        counts["agent_write_effects"] = 0
    if session_ids:
        for name, model in _SESSION_SCOPED_MODELS:
            counts[name] = await _delete_all(db, model, model.session_id.in_(session_ids))
    else:
        for name, _model in _SESSION_SCOPED_MODELS:
            counts[name] = 0
    if session_ids:
        counts["agent_approvals"] = await _delete_all(
            db, AgentApproval, AgentApproval.session_id.in_(session_ids)
        )
        counts["agent_interactions"] = await _delete_all(
            db, AgentInteraction, AgentInteraction.session_id.in_(session_ids)
        )
    else:
        counts["agent_approvals"] = 0
        counts["agent_interactions"] = 0
    counts["agent_inbox"] = await _delete_all(
        db,
        AgentInbox,
        AgentInbox.user_id == user_id,
        AgentInbox.novel_id == novel_id,
        AgentInbox.thread_key == thread_key,
    )
    command_conditions = [
        AgentCommand.user_id == user_id,
        and_(AgentCommand.novel_id == novel_id, AgentCommand.thread_key == thread_key),
    ]
    if session_ids:
        command_conditions[1] = or_(
            command_conditions[1], AgentCommand.session_id.in_(session_ids)
        )
    counts["agent_commands"] = await _delete_all(db, AgentCommand, *command_conditions)
    counts["agent_runs"] = await _delete_all(
        db,
        AgentRun,
        AgentRun.user_id == user_id,
        AgentRun.novel_id == novel_id,
        AgentRun.thread_key == thread_key,
    )
    counts["agent_sessions"] = await _delete_all(
        db,
        AgentSession,
        AgentSession.user_id == user_id,
        AgentSession.novel_id == novel_id,
        AgentSession.thread_key == thread_key,
    )
    counts["agent_threads"] = await _delete_all(
        db,
        AgentThread,
        AgentThread.user_id == user_id,
        AgentThread.novel_id == novel_id,
        AgentThread.thread_key == thread_key,
    )
    counts["agent_scope_events"] = await _delete_all(
        db,
        AgentScopeEvent,
        AgentScopeEvent.scope_type == "thread",
        AgentScopeEvent.scope_id == thread_scope_id(novel_id, thread_key),
    )
    return counts
