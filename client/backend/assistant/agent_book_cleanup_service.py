"""c-agent-runtime-sqlite 3.5：书级删除清理与清空归档会话。

职责边界（不实现账号删除、备份 v10、旧 JSONL 文件清理/旧运行时下线）：

- :func:`clear_book_assistant_data`：删书助手数据清理原语。先检查账号级/
  书级 active fence（有则拒绝，绝不删除 active user fence、不取得 user fence），
  再只取得 ``kind='book_delete'`` 的书级 fence（取得时取消该书活跃 run 与
  未决审批）→ 清空该书全部 inbox（四态/终态，含 ``prose_text`` 快照）→ 在
  同一事务清理书范围全部 ``agent_*`` 与书级关联表 → 释放书 fence → 删除
  该书全部 fence 历史 → 删除 book/thread scope 事件 → 幂等零残留校验。
  清理 ``agent_approvals``（含 ``origin='legacy_import'`` 且 ``run_id`` 为
  空的旧 gate 历史行）按 user/novel/session/message/run 归属匹配，绝不仅
  按 run_id；不删除 user 级 ``writer_profiles`` / ``assistant_personas``、
  账号级 ``agent_migration_records`` / ``agent_account_states``、其它书与
  作品/知识/模型配置。书级 ``book_agent_memory`` / ``book_decisions`` /
  ``writer_profile_events`` 随书清理。

- :func:`clear_archived_session`：清空归档/历史会话。只允许“非当前且未清空”
  的会话；当前会话、目标会话上仍有活跃 run 的会话拒绝（线程在别的会话上
  运行不阻塞清空，且不取消当前 run）。写 ``agent_sessions.cleared_at`` 墓碑，
  清理该会话 messages/attempts/events/requests/context_sources/compactions/
  artifacts/write_effects/approvals/interactions/inbox/commands/runs；保留
  墓碑与 thread 当前会话/记录、其它会话、书级记忆/决策/画像/知识/作品。
  重复清空幂等，迟到操作依赖 ``cleared_at`` 墓碑拒绝、不会复活。

事务风格与 repository 一致：只 ``flush``，不 ``commit``；所有写操作放在
调用方当前事务内的 SAVEPOINT 中，失败回滚该 SAVEPOINT、不留半截清理。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import and_, delete, false, func, or_, select
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.ext.asyncio import AsyncSession

from assistant import agent_fence_service as fence_service
from assistant import agent_queue_service as queue_service
from assistant import agent_repository as repo
from assistant.agent_repository import (
    AgentConflictError,
    AgentNotFoundError,
    AgentRepositoryError,
)
from models.agent_runtime import (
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
    AgentQuestion,
    AgentRequest,
    AgentRun,
    AgentScopeEvent,
    AgentSession,
    AgentThread,
    AgentWriteEffect,
)
from models.assistant import (
    BookAgentMemory,
    BookDecision,
    WriterProfileEvent,
    WritingContextSnapshot,
)
from models.project import Novel

# ── 清理矩阵 ─────────────────────────────────────────────────────────

#: 书级清理涉及的助手/关联表（含旧助手书级表）。顺序即删除顺序：先删引用方，
#: 再删 session/run/thread 本行；清理结束后用同一组条件做零残留校验。
BOOK_CLEANUP_TABLES: tuple[str, ...] = (
    "agent_write_effects",
    "agent_attempts",
    "agent_events",
    "agent_requests",
    "agent_context_sources",
    "agent_compactions",
    "agent_artifacts",
    "agent_approvals",
    "agent_interactions",
    "agent_questions",
    "agent_messages",
    "agent_inbox",
    "agent_commands",
    "agent_runs",
    "agent_threads",
    "agent_sessions",
    "agent_book_grants",
    "agent_migration_pending",
    "agent_backup_bindings",
    "writer_profile_events",
    "writing_context_snapshots",
    "book_agent_memory",
    "book_decisions",
    "agent_maintenance_fences",
    "agent_scope_events",
)

#: 删书明确不删除的账号级/作品表（用于结果说明与测试断言）。
BOOK_RETAINED_TABLES: tuple[str, ...] = (
    "novels",
    "volumes",
    "chapters",
    "characters",
    "project_settings",
    "kb_entries",
    "kb_book_entries",
    "api_configs",
    "users",
    "writer_profiles",
    "assistant_personas",
    "agent_migration_records",
    "agent_account_states",
)

#: 清空归档会话时删除的会话归属表（与 repo.delete_session_contents 的返回键一致）。
SESSION_CLEAR_TABLES: tuple[str, ...] = (
    "agent_write_effects",
    "agent_messages",
    "agent_attempts",
    "agent_events",
    "agent_requests",
    "agent_context_sources",
    "agent_compactions",
    "agent_artifacts",
    "agent_approvals",
    "agent_interactions",
    "agent_questions",
    "agent_inbox",
    "agent_commands",
    "agent_runs",
)

_BACKUP_KIND_NOVEL = "novel"


# ── 异常 ────────────────────────────────────────────────────────────


class BookCleanupError(AgentRepositoryError):
    """书级助手清理基础异常。"""


class BookCleanupBlockedError(AgentConflictError):
    """存在其他维护 active fence（user 或 book 级），拒绝开始书级清理。"""

    code = "book_cleanup_blocked"

    def __init__(
        self,
        *,
        user_id: str,
        novel_id: str,
        fence_ids: tuple[str, ...],
        fence_scopes: tuple[str, ...],
    ) -> None:
        self.user_id = user_id
        self.novel_id = novel_id
        self.fence_ids = fence_ids
        self.fence_scopes = fence_scopes
        super().__init__(
            "该书有正在进行的维护操作，请稍后重试。"
            f"（active fence: {', '.join(fence_scopes)} / {', '.join(fence_ids)}）"
        )


class BookCleanupIncompleteError(BookCleanupError):
    """清理结束后仍能按书范围查到残留（说明清理矩阵漏表或条件不完整）。"""


class SessionClearError(AgentRepositoryError):
    """归档会话清空基础异常。"""


class SessionClearNotAllowedError(AgentConflictError):
    """目标会话不允许清空（当前会话或仍有活跃 run）。"""

    code = "session_clear_not_allowed"

    def __init__(self, *, session_id: str, reason: str, active_run_ids: tuple[str, ...] = ()) -> None:
        self.session_id = session_id
        self.reason = reason
        self.active_run_ids = active_run_ids
        if reason == "current_session":
            message = "当前会话不能清空；请先 /new 归档后再清空历史会话。"
        elif reason == "active_run":
            message = "该会话仍有活跃 run，稍后再清空。"
        else:  # pragma: no cover - 调用方只传已知 reason
            message = "该会话不允许清空。"
        super().__init__(message)


class SessionClearNotFoundError(AgentNotFoundError):
    """会话不存在、不属于该用户、或对应书籍已删除。"""


# ── 返回结构 ────────────────────────────────────────────────────────


@dataclass(frozen=True)
class BookCleanupResult:
    """删书助手数据清理结果。

    ``performed=False`` 表示调用前该书已无任何书级助手行（幂等无操作），
    此时 ``deleted_counts`` 全为 0。``cancelled_run_ids`` /
    ``cancelled_approval_ids`` 来自书级 fence 取得时的收口；``cleared_item_ids``
    是本次删除的全部 inbox 行（四态 + 终态），包含提交快照正文不清零计数。
    """

    user_id: str
    novel_id: str
    performed: bool
    deleted_counts: dict[str, int]
    cancelled_run_ids: tuple[str, ...] = ()
    cancelled_approval_ids: tuple[str, ...] = ()
    cleared_item_ids: tuple[str, ...] = ()
    fence_id: str | None = None
    fence_generation: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "user_id": self.user_id,
            "novel_id": self.novel_id,
            "performed": self.performed,
            "deleted_counts": dict(self.deleted_counts),
            "cancelled_run_ids": list(self.cancelled_run_ids),
            "cancelled_approval_ids": list(self.cancelled_approval_ids),
            "cleared_item_ids": list(self.cleared_item_ids),
            "fence_id": self.fence_id,
            "fence_generation": self.fence_generation,
        }


@dataclass(frozen=True)
class ClearArchivedSessionResult:
    """归档会话清空结果。``cleared=True`` 表示调用后会话处于墓碑态。"""

    session_id: str
    user_id: str
    novel_id: str
    thread_key: str
    performed: bool
    cleared: bool
    already_cleared: bool
    cleared_at: datetime | None
    deleted_counts: dict[str, int]

    def to_dict(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "user_id": self.user_id,
            "novel_id": self.novel_id,
            "thread_key": self.thread_key,
            "performed": self.performed,
            "cleared": self.cleared,
            "already_cleared": self.already_cleared,
            "cleared_at": self.cleared_at.isoformat() if self.cleared_at else None,
            "deleted_counts": dict(self.deleted_counts),
        }


@dataclass(frozen=True)
class _BookScope:
    novel_id: str
    session_ids: tuple[str, ...]
    message_ids: tuple[str, ...]
    run_ids: tuple[str, ...]


# ── 小工具 ──────────────────────────────────────────────────────────


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _validate_user_id(user_id: str) -> None:
    if not isinstance(user_id, str) or not user_id.strip() or len(user_id) > 64:
        raise ValueError("user_id 必须是 1..64 字符字符串")


def _validate_novel_id(novel_id: str) -> None:
    if not isinstance(novel_id, str) or not novel_id.strip() or len(novel_id) > 36:
        raise ValueError("novel_id 必须是 1..36 字符字符串")


def _validate_session_id(session_id: str) -> None:
    if not isinstance(session_id, str) or not session_id.strip() or len(session_id) > 36:
        raise ValueError("session_id 必须是 1..36 字符字符串")


async def _delete_rows(db: AsyncSession, model: Any, conditions: tuple[Any, ...]) -> int:
    result = await db.execute(
        delete(model)
        .where(*conditions)
        .execution_options(synchronize_session=False)
    )
    return int(result.rowcount or 0)


async def _count_rows(db: AsyncSession, model: Any, conditions: tuple[Any, ...]) -> int:
    value = await db.scalar(
        select(func.count()).select_from(model).where(*conditions)
    )
    return int(value or 0)


def _ids(values: Any) -> tuple[str, ...]:
    return tuple(sorted(value for value in values if isinstance(value, str) and value))


# ── 书级清理 ────────────────────────────────────────────────────────


async def book_cleanup_tables_ready(db: AsyncSession) -> bool:
    """书级清理所需表是否已建好（旧库/仅旧表测试环境安全降级用）。"""

    def _check(sync_session: Any) -> bool:
        names = set(sa_inspect(sync_session.get_bind()).get_table_names())
        return all(name in names for name in BOOK_CLEANUP_TABLES)

    return bool(await db.run_sync(_check))


async def _collect_book_scope(
    db: AsyncSession, *, novel_id: str
) -> _BookScope:
    session_ids = _ids(
        (
            await db.scalars(
                select(AgentSession.id).where(AgentSession.novel_id == novel_id)
            )
        ).all()
    )
    if session_ids:
        message_ids = _ids(
            (
                await db.scalars(
                    select(AgentMessage.id).where(
                        AgentMessage.session_id.in_(session_ids)
                    )
                )
            ).all()
        )
    else:
        message_ids = ()
    run_conditions: list[Any] = [AgentRun.novel_id == novel_id]
    if session_ids:
        run_conditions.append(AgentRun.session_id.in_(session_ids))
    run_ids = _ids(
        (await db.scalars(select(AgentRun.id).where(or_(*run_conditions)))).all()
    )
    return _BookScope(
        novel_id=novel_id,
        session_ids=session_ids,
        message_ids=message_ids,
        run_ids=run_ids,
    )


def _book_cleanup_ops(
    scope: _BookScope,
) -> list[tuple[str, Any, tuple[Any, ...]]]:
    """构造书范围清理条件；同一条件用于删除与零残留校验。

    - 带 ``novel_id`` 的主表按书 scope（不依赖 user_id，避免 legacy/异常归属
      漏清）；消息/attempt/event 等按本书 session 派生。
    - approvals 额外按 session/message/run 归属命中 ``run_id`` 为空的 legacy 行。
    """

    nid = scope.novel_id
    sessions = list(scope.session_ids)
    messages = list(scope.message_ids)
    runs = list(scope.run_ids)

    return [
        (
            "agent_write_effects",
            AgentWriteEffect,
            (
                or_(
                    AgentWriteEffect.run_id.in_(runs) if runs else false(),
                    AgentWriteEffect.receipt_message_id.in_(messages)
                    if messages
                    else false(),
                ),
            ),
        ),
        ("agent_attempts", AgentAttempt, (AgentAttempt.session_id.in_(sessions),)),
        ("agent_events", AgentEvent, (AgentEvent.session_id.in_(sessions),)),
        ("agent_requests", AgentRequest, (AgentRequest.session_id.in_(sessions),)),
        (
            "agent_context_sources",
            AgentContextSource,
            (AgentContextSource.session_id.in_(sessions),),
        ),
        ("agent_compactions", AgentCompaction, (AgentCompaction.session_id.in_(sessions),)),
        ("agent_artifacts", AgentArtifact, (AgentArtifact.session_id.in_(sessions),)),
        (
            "agent_approvals",
            AgentApproval,
            (
                or_(
                    AgentApproval.novel_id == nid,
                    AgentApproval.session_id.in_(sessions),
                    AgentApproval.message_id.in_(messages),
                    AgentApproval.run_id.in_(runs) if runs else false(),
                ),
            ),
        ),
        (
            "agent_interactions",
            AgentInteraction,
            (
                or_(
                    AgentInteraction.novel_id == nid,
                    AgentInteraction.session_id.in_(sessions),
                ),
            ),
        ),
        (
            "agent_questions",
            AgentQuestion,
            (
                or_(
                    AgentQuestion.novel_id == nid,
                    AgentQuestion.session_id.in_(sessions),
                ),
            ),
        ),
        ("agent_messages", AgentMessage, (AgentMessage.session_id.in_(sessions),)),
        (
            "agent_inbox",
            AgentInbox,
            (
                or_(
                    AgentInbox.novel_id == nid,
                    AgentInbox.session_id.in_(sessions),
                ),
            ),
        ),
        (
            "agent_commands",
            AgentCommand,
            (
                or_(
                    AgentCommand.novel_id == nid,
                    AgentCommand.session_id.in_(sessions),
                ),
            ),
        ),
        (
            "agent_runs",
            AgentRun,
            (
                or_(
                    AgentRun.novel_id == nid,
                    AgentRun.session_id.in_(sessions),
                ),
            ),
        ),
        ("agent_threads", AgentThread, (AgentThread.novel_id == nid,)),
        ("agent_sessions", AgentSession, (AgentSession.novel_id == nid,)),
        ("agent_book_grants", AgentBookGrant, (AgentBookGrant.novel_id == nid,)),
        (
            "agent_migration_pending",
            AgentMigrationPending,
            (AgentMigrationPending.novel_id == nid,),
        ),
        (
            "agent_backup_bindings",
            AgentBackupBinding,
            (
                or_(
                    AgentBackupBinding.novel_id == nid,
                    and_(
                        AgentBackupBinding.kind == _BACKUP_KIND_NOVEL,
                        AgentBackupBinding.target_id == nid,
                    ),
                ),
            ),
        ),
        (
            "writer_profile_events",
            WriterProfileEvent,
            (WriterProfileEvent.novel_id == nid,),
        ),
        (
            "writing_context_snapshots",
            WritingContextSnapshot,
            (WritingContextSnapshot.novel_id == nid,),
        ),
        ("book_agent_memory", BookAgentMemory, (BookAgentMemory.novel_id == nid,)),
        ("book_decisions", BookDecision, (BookDecision.novel_id == nid,)),
        (
            "agent_maintenance_fences",
            AgentMaintenanceFence,
            (
                and_(
                    AgentMaintenanceFence.scope_type == "book",
                    AgentMaintenanceFence.scope_id == nid,
                ),
            ),
        ),
        (
            "agent_scope_events",
            AgentScopeEvent,
            (
                or_(
                    and_(
                        AgentScopeEvent.scope_type == "book",
                        AgentScopeEvent.scope_id == nid,
                    ),
                    and_(
                        AgentScopeEvent.scope_type == "thread",
                        AgentScopeEvent.scope_id.startswith(f"{nid}:"),
                    ),
                ),
            ),
        ),
    ]


async def _active_blocking_fences(
    db: AsyncSession, *, user_id: str, novel_id: str
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """返回 user/book 两 scope 的 active fence（只读；不删不改）。"""

    fences: list[AgentMaintenanceFence] = []
    user_fence = await repo.get_active_maintenance_fence(db, "user", user_id)
    if user_fence is not None:
        fences.append(user_fence)
    book_fence = await repo.get_active_maintenance_fence(db, "book", novel_id)
    if book_fence is not None:
        fences.append(book_fence)
    return (
        tuple(row.id for row in fences),
        tuple(f"{row.scope_type}/{row.scope_id}" for row in fences),
    )


async def _collect_inbox_ids(db: AsyncSession, scope: _BookScope) -> tuple[str, ...]:
    conditions: list[Any] = [AgentInbox.novel_id == scope.novel_id]
    if scope.session_ids:
        conditions.append(AgentInbox.session_id.in_(scope.session_ids))
    rows = (
        await db.scalars(
            select(AgentInbox.id)
            .where(or_(*conditions))
            .order_by(AgentInbox.position, AgentInbox.id)
        )
    ).all()
    return _ids(rows)


async def clear_book_assistant_data(
    db: AsyncSession,
    *,
    user_id: str,
    novel_id: str,
    now: datetime | None = None,
) -> BookCleanupResult:
    """删除一本书的全部助手数据（幂等、可重试、不 commit）。

    流程：active fence 检查（user 或 book 级 → 拒绝且不调用 acquire）→ 取得
    书级 ``book_delete`` fence（取消活跃 run / 未决审批）→ 删除全部书范围
    助手行 → 释放 fence → 删除该书 fence 历史与 book/thread scope 事件 →
    按同一归属条件校验零残留。无书级助手行时直接幂等返回（不新写 fence 事件）。
    """
    _validate_user_id(user_id)
    _validate_novel_id(novel_id)
    ts = now or _utcnow()

    async with db.begin_nested():
        novel = await db.get(Novel, novel_id)
        if novel is not None and novel.user_id != user_id:
            raise AgentNotFoundError("书籍不存在或不属于该用户")

        fence_ids, fence_scopes = await _active_blocking_fences(
            db, user_id=user_id, novel_id=novel_id
        )
        if fence_ids:
            raise BookCleanupBlockedError(
                user_id=user_id,
                novel_id=novel_id,
                fence_ids=fence_ids,
                fence_scopes=fence_scopes,
            )

        scope = await _collect_book_scope(db, novel_id=novel_id)
        ops = _book_cleanup_ops(scope)
        pre_counts = {
            name: await _count_rows(db, model, conditions)
            for name, model, conditions in ops
        }
        if not any(pre_counts.values()):
            return BookCleanupResult(
                user_id=user_id,
                novel_id=novel_id,
                performed=False,
                deleted_counts={name: 0 for name in BOOK_CLEANUP_TABLES},
            )

        cleared_item_ids = await _collect_inbox_ids(db, scope)
        acquisition = await fence_service.acquire_fence(
            db,
            scope_type="book",
            scope_id=novel_id,
            kind=fence_service.FENCE_KIND_BOOK_DELETE,
            owner="agent_book_cleanup_service",
            note="book delete cleanup",
            cancel_active_runs=True,
            cancel_reason="book_delete",
            now=ts,
        )

        counts: dict[str, int] = {}
        for name, model, conditions in ops:
            if name in ("agent_maintenance_fences", "agent_scope_events"):
                continue
            counts[name] = await _delete_rows(db, model, conditions)

        released = await fence_service.release_fence(
            db, fence_id=acquisition.fence.id, auto_dispatch=False, now=ts
        )
        if released is None or not released.changed:
            raise BookCleanupError("书级清理 fence 释放失败")

        for name, model, conditions in ops:
            if name not in ("agent_maintenance_fences", "agent_scope_events"):
                continue
            counts[name] = await _delete_rows(db, model, conditions)

        residual: dict[str, int] = {}
        for name, model, conditions in ops:
            remaining = await _count_rows(db, model, conditions)
            if remaining:
                residual[name] = remaining
        if residual:
            raise BookCleanupIncompleteError(f"书级清理后仍有残留: {residual}")

        return BookCleanupResult(
            user_id=user_id,
            novel_id=novel_id,
            performed=True,
            deleted_counts={name: counts.get(name, 0) for name in BOOK_CLEANUP_TABLES},
            cancelled_run_ids=acquisition.cancelled_run_ids,
            cancelled_approval_ids=acquisition.cancelled_approval_ids,
            cleared_item_ids=cleared_item_ids,
            fence_id=acquisition.fence.id,
            fence_generation=acquisition.fence.generation,
        )


# ── 清空归档会话 ────────────────────────────────────────────────────


async def _queues_need_resync(
    db: AsyncSession, *, thread: AgentThread | None, deleted_counts: dict[str, int]
) -> None:
    if thread is None or not deleted_counts.get("agent_inbox", 0):
        return
    await queue_service.sync_thread_queue_state(
        db,
        user_id=thread.user_id,
        novel_id=thread.novel_id,
        thread_key=thread.thread_key,
    )


async def clear_archived_session(
    db: AsyncSession,
    *,
    session_id: str,
    user_id: str,
    now: datetime | None = None,
) -> ClearArchivedSessionResult:
    """清空一个归档/历史会话（写 tombstone + 删除会话范围内容；幂等）。

    只允许非当前且未清空的会话；目标会话自身仍有活跃 run 时拒绝。线程当前
    会话上的活跃 run 不阻塞本操作，也不会被取消；清空不影响当前队列/其它
    会话、不撤销已写入作品。重复清空已墓碑会话返回 ``already_cleared=True``
    并再清一次可能残留的会话行（正常情况下为 0）。
    """
    _validate_user_id(user_id)
    _validate_session_id(session_id)
    ts = now or _utcnow()

    async with db.begin_nested():
        session = await db.get(AgentSession, session_id)
        if session is None or session.user_id != user_id:
            raise SessionClearNotFoundError("会话不存在或不属于该用户")
        novel = await db.get(Novel, session.novel_id)
        if novel is not None and novel.user_id != user_id:
            raise SessionClearNotFoundError("会话不存在或不属于该用户")
        # 清空归档会话也是破坏性写操作：备份恢复/迁移持有 active maintenance
        # fence 时拒绝，不能绕过其它命令共用的维护互斥（含直接 service 调用方）。
        fence = await repo.get_active_maintenance_fence(db, "user", user_id)
        if fence is None:
            fence = await repo.get_active_maintenance_fence(db, "book", session.novel_id)
        if fence is not None:
            raise queue_service.QueueMaintenanceBlockedError(
                scope_type=fence.scope_type,
                scope_id=fence.scope_id,
                fence_id=fence.id,
                kind=fence.kind,
                generation=fence.generation,
            )
        thread = await repo.get_thread(
            db, session.user_id, session.novel_id, session.thread_key
        )

        already_cleared = session.cleared_at is not None
        if not already_cleared:
            if thread is not None and thread.current_session_id == session_id:
                raise SessionClearNotAllowedError(
                    session_id=session_id, reason="current_session"
                )
            active_run_ids = _ids(
                (
                    await db.scalars(
                        select(AgentRun.id).where(
                            AgentRun.session_id == session_id,
                            AgentRun.status.in_(repo.ACTIVE_RUN_STATUSES),
                        )
                    )
                ).all()
            )
            if active_run_ids:
                raise SessionClearNotAllowedError(
                    session_id=session_id,
                    reason="active_run",
                    active_run_ids=active_run_ids,
                )
            session.cleared_at = ts
            await db.flush()

        counts = await repo.delete_session_contents(db, session_id, user_id=user_id)
        deleted_counts = {
            name: int(counts.get(name, 0)) for name in SESSION_CLEAR_TABLES
        }

        # repo.delete_session_contents 已删除会话内 inbox（含快照）；若确有
        # 待处理项被删，线程摘要需在同一事务收敛，避免残留 paused 状态。
        await _queues_need_resync(
            db, thread=thread, deleted_counts=deleted_counts
        )

        return ClearArchivedSessionResult(
            session_id=session_id,
            user_id=user_id,
            novel_id=session.novel_id,
            thread_key=session.thread_key,
            performed=any(deleted_counts.values()),
            cleared=True,
            already_cleared=already_cleared,
            cleared_at=session.cleared_at,
            deleted_counts=deleted_counts,
        )


__all__ = [
    "BOOK_CLEANUP_TABLES",
    "BOOK_RETAINED_TABLES",
    "SESSION_CLEAR_TABLES",
    "BookCleanupBlockedError",
    "BookCleanupError",
    "BookCleanupIncompleteError",
    "BookCleanupResult",
    "ClearArchivedSessionResult",
    "SessionClearError",
    "SessionClearNotAllowedError",
    "SessionClearNotFoundError",
    "book_cleanup_tables_ready",
    "clear_archived_session",
    "clear_book_assistant_data",
]
