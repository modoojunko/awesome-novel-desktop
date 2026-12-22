"""c-agent-runtime-sqlite 1.9：账号生命周期与 ``deleted`` 清理编排。

职责边界：

- ``agent_account_states`` 的持久 ``deleted`` 信号与清理状态
  ``pending/failed/done``；``ensure_deleted_state`` 是**显式后端入口**
  （路由/启动检查/登录检查/会话检查）调用的唯一创建入口。普通 401、会话
  过期、配对失败没有写入口——本模块不提供 401 handler，只提供纯函数
  :func:`plan_ordinary_auth_failure` 说明它只清本地凭据，不触碰数据库。
- ``account.logout`` / ``account.switch`` 服务：用户级 fence → 取消活动 run
  → 全部待处理队列转 ``held_after_logout``（logout / account_switch）→ 释放
  fence；保留历史/记忆/决策/画像/作品。命令 id 可选走 ``agent_commands``
  幂等封装。
- ``deleted`` 清理：用户级 fence → 取消活动 run → 清空全部队列（含
  ``prose_text`` 快照）→ 按账号清理矩阵删除全部助手数据（含 legacy
  ``book_agent_memory`` / ``book_decisions`` / ``writer_profiles`` /
  ``writer_profile_events`` / ``assistant_personas``）→ 释放 fence → 删除
  已释放 fence 与 scope 事件 → 仅在全部成功且零残留后置 ``done``。失败
  保持 ``failed``（attempts/last_error 可查），可重试、可重启续清、幂等。
  清理矩阵保留作品/知识/模型配置，保留唯一的 ``agent_account_states``
  ``deleted/done`` 生命周期状态。

事务风格与 repository 一致：所有函数只 ``flush``，绝不 ``commit``；调用方
用同一 ``AsyncSession`` 提交。需要保证“失败不留脏写”的清理在内部使用
SAVEPOINT；失败时回滚到 SAVEPOINT 但把 ``failed`` 状态写在外层事务里，
调用方 catch/return 后提交即可持久化失败状态（重启续清会再次尝试）。

HTTP 入口见 ``auth_local/account_router.py``（3.7：logout/switch、显式
deleted 信号、cleanup/retry/state/ack）。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import and_, delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from assistant import agent_fence_service as fence_service
from assistant import agent_queue_service as queue_service
from assistant import agent_repository as repo
from assistant.agent_repository import AgentConflictError, AgentRepositoryError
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
from models.assistant import (
    AssistantPersona,
    BookAgentMemory,
    BookDecision,
    WriterProfile,
    WriterProfileEvent,
    WriterProfileSummaryJob,
    WritingContextSnapshot,
)
from models.project import Novel

# ── 常量 ────────────────────────────────────────────────────────────

EVENT_ACCOUNT_STATE_CHANGED = "account.state_changed"

CLEANUP_STATUS_PENDING = "pending"
CLEANUP_STATUS_FAILED = "failed"
CLEANUP_STATUS_DONE = "done"
CLEANUP_STATUSES = (
    CLEANUP_STATUS_PENDING,
    CLEANUP_STATUS_FAILED,
    CLEANUP_STATUS_DONE,
)

#: 受控 deleted 信号的合法产生位置（写入 scope 事件作审计，不是授权凭据）。
SOURCE_EXPLICIT_ACCOUNT_DELETE = "explicit_account_delete"
SOURCE_ACCOUNT_DELETE_COMMAND = "account_delete_command"
SOURCE_STARTUP_CHECK = "startup_check"
SOURCE_LOGIN_CHECK = "login_check"
SOURCE_SESSION_CHECK = "session_check"
DELETED_SIGNAL_SOURCES = (
    SOURCE_EXPLICIT_ACCOUNT_DELETE,
    SOURCE_ACCOUNT_DELETE_COMMAND,
    SOURCE_STARTUP_CHECK,
    SOURCE_LOGIN_CHECK,
    SOURCE_SESSION_CHECK,
)

LOGOUT_REASONS = ("logout", "account_switch")

#: 普通认证失效的固定文案（只清本地登录凭据，绝不入 assistant 数据）。
ORDINARY_AUTH_FAILURE_MESSAGE = "登录已过期，请重新登录。"

CLEANUP_ERROR_MAX_LENGTH = 2000


# ── 异常 ────────────────────────────────────────────────────────────


class AccountServiceError(AgentRepositoryError):
    """账号服务基础异常（非并发冲突类错误）。"""


class AccountStateFormatError(AccountServiceError):
    """持久账号状态/命令结果格式非法。"""


class AccountDeletedError(AgentConflictError):
    """账号已存在显式 deleted 信号，登出/换号等普通入口拒绝执行。"""

    code = "account_deleted"

    def __init__(self, user_id: str) -> None:
        self.user_id = user_id
        super().__init__(
            "该账号已收到显式删除信号，不能执行登出/换号；请完成账号清理。"
        )


class AccountCleanupBlockedError(AgentConflictError):
    """账号清理被进行中的维护 fence 阻止（可重试）。"""

    code = "account_cleanup_blocked"

    def __init__(self, *, user_id: str, fence_ids: tuple[str, ...]) -> None:
        self.user_id = user_id
        self.fence_ids = fence_ids
        super().__init__(
            "账号清理被正在进行的维护操作阻止，请稍后重试。"
            f"（active fence: {', '.join(fence_ids)}）"
        )


class AccountCommandPendingError(AgentConflictError):
    """同 command id 已占位但结果尚未写入（极少见，可重试）。"""

    code = "account_command_pending"


# ── 返回结构 ────────────────────────────────────────────────────────


@dataclass(frozen=True)
class AccountStateView:
    """无对话内容的账号生命周期状态只读视图。"""

    user_id: str
    deleted: bool
    deleted_at: datetime | None
    cleanup_status: str | None
    cleanup_attempts: int
    last_error: str | None
    signal_version: int
    updated_at: datetime | None = None

    @property
    def needs_cleanup(self) -> bool:
        return bool(self.deleted and self.cleanup_status != CLEANUP_STATUS_DONE)

    @property
    def cleanup_done(self) -> bool:
        return bool(self.deleted and self.cleanup_status == CLEANUP_STATUS_DONE)

    def to_dict(self) -> dict[str, Any]:
        return {
            "user_id": self.user_id,
            "deleted": self.deleted,
            "deleted_at": _iso(self.deleted_at),
            "cleanup_status": self.cleanup_status,
            "cleanup_attempts": self.cleanup_attempts,
            "last_error": self.last_error,
            "signal_version": self.signal_version,
            "updated_at": _iso(self.updated_at),
            "needs_cleanup": self.needs_cleanup,
            "cleanup_done": self.cleanup_done,
        }


@dataclass(frozen=True)
class OrdinaryAuthFailurePlan:
    """普通 401/过期/配对失败的明确 no-op 说明。"""

    clears_local_credentials: bool = True
    creates_deleted_state: bool = False
    changes_assistant_data: bool = False
    changes_queue: bool = False
    cancels_runs: bool = False
    message: str = ORDINARY_AUTH_FAILURE_MESSAGE


@dataclass(frozen=True)
class LogoutPlan:
    """登出/换号的可复用只读计划（不写任何行）。"""

    action: str
    user_id: str
    reason: str
    fence_scope_type: str
    fence_scope_id: str
    active_run_ids: tuple[str, ...]
    pending_item_ids: tuple[str, ...]
    pending_count: int
    blocked_by_deleted: bool
    preserves: tuple[str, ...] = (
        "history",
        "memory",
        "decisions",
        "profile",
        "works",
    )
    steps: tuple[str, ...] = (
        "acquire_user_fence",
        "cancel_active_runs",
        "hold_pending_after_logout",
        "release_fence",
        "clear_local_credentials",
    )


@dataclass(frozen=True)
class AccountLogoutResult:
    """登出/换号结果。

    ``held_count`` / ``held_item_ids`` 是操作后该账号全部
    ``held_after_logout`` 待处理项（即“暂挂数量”）；``newly_held_*`` 是本次
    调用实际从其它状态迁移过来的项（幂等重放/重复调用为 0）。
    """

    user_id: str
    action: str
    reason: str
    fence_id: str | None
    fence_generation: int | None
    cancelled_run_ids: tuple[str, ...]
    cancelled_approval_ids: tuple[str, ...]
    held_item_ids: tuple[str, ...]
    held_count: int
    pending_count: int
    thread_keys: tuple[tuple[str, str, str], ...]
    newly_held_item_ids: tuple[str, ...] = ()
    newly_held_count: int = 0
    replayed: bool = False
    command_id: str | None = None
    history_preserved: bool = True

    @property
    def cancelled_runs(self) -> tuple[str, ...]:
        return self.cancelled_run_ids

    @property
    def suspended_count(self) -> int:
        return self.held_count

    def to_dict(self) -> dict[str, Any]:
        return {
            "user_id": self.user_id,
            "action": self.action,
            "reason": self.reason,
            "fence_id": self.fence_id,
            "fence_generation": self.fence_generation,
            "cancelled_run_ids": list(self.cancelled_run_ids),
            "cancelled_approval_ids": list(self.cancelled_approval_ids),
            "held_item_ids": list(self.held_item_ids),
            "held_count": self.held_count,
            "pending_count": self.pending_count,
            "thread_keys": [list(key) for key in self.thread_keys],
            "newly_held_item_ids": list(self.newly_held_item_ids),
            "newly_held_count": self.newly_held_count,
            "replayed": self.replayed,
            "command_id": self.command_id,
            "history_preserved": self.history_preserved,
        }


@dataclass(frozen=True)
class AccountCleanupResult:
    user_id: str
    performed: bool
    deleted: bool
    cleanup_status: str | None
    cleanup_attempts: int
    signal_version: int
    deleted_at: datetime | None
    last_error: str | None
    cancelled_run_ids: tuple[str, ...] = ()
    cancelled_approval_ids: tuple[str, ...] = ()
    cleared_item_ids: tuple[str, ...] = ()
    deleted_counts: dict[str, int] | None = None
    fence_id: str | None = None
    fence_generation: int | None = None
    failed: bool = False
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "user_id": self.user_id,
            "performed": self.performed,
            "deleted": self.deleted,
            "cleanup_status": self.cleanup_status,
            "cleanup_attempts": self.cleanup_attempts,
            "signal_version": self.signal_version,
            "deleted_at": _iso(self.deleted_at),
            "last_error": self.last_error,
            "cancelled_run_ids": list(self.cancelled_run_ids),
            "cancelled_approval_ids": list(self.cancelled_approval_ids),
            "cleared_item_ids": list(self.cleared_item_ids),
            "deleted_counts": dict(self.deleted_counts or {}),
            "fence_id": self.fence_id,
            "fence_generation": self.fence_generation,
            "failed": self.failed,
            "error": self.error,
        }


@dataclass(frozen=True)
class DeletedCleanupPlan:
    """deleted 清理的只读计划（供 1.4/路由/启动检查判断与展示）。"""

    user_id: str
    allowed: bool
    already_done: bool
    cleanup_status: str | None
    active_run_ids: tuple[str, ...]
    pending_item_ids: tuple[str, ...]
    novel_ids: tuple[str, ...]
    blocked_by_active_fences: bool
    tables: tuple[str, ...]
    retains: tuple[str, ...]
    steps: tuple[str, ...]


#: 账号清理矩阵中的所有助手侧表（含既有 legacy 助手表）。
ACCOUNT_CLEANUP_TABLES = (
    "agent_threads",
    "agent_sessions",
    "agent_messages",
    "agent_attempts",
    "agent_events",
    "agent_scope_events",
    "agent_inbox",
    "agent_commands",
    "agent_runs",
    "agent_requests",
    "agent_context_sources",
    "agent_approvals",
    "agent_artifacts",
    "agent_write_effects",
    "agent_compactions",
    "agent_book_grants",
    "agent_maintenance_fences",
    "agent_migration_pending",
    "agent_migration_records",
    "agent_interactions",
    "agent_questions",
    "agent_backup_bindings",
    "book_agent_memory",
    "book_decisions",
    "writer_profiles",
    "writer_profile_events",
    "writer_profile_summary_jobs",
    "writing_context_snapshots",
    "assistant_personas",
)

ACCOUNT_RETAINED_TABLES = (
    "novels",
    "volumes",
    "chapters",
    "chapter_contents",
    "characters",
    "project_settings",
    "kb_entries",
    "kb_book_entries",
    "api_configs",
    "users",
)


@dataclass(frozen=True)
class _Ownership:
    user_id: str
    novel_ids: tuple[str, ...]
    session_ids: tuple[str, ...]
    message_ids: tuple[str, ...]
    run_ids: tuple[str, ...]


@dataclass(frozen=True)
class _CleanupOutcome:
    cancelled_run_ids: tuple[str, ...]
    cancelled_approval_ids: tuple[str, ...]
    cleared_item_ids: tuple[str, ...]
    deleted_counts: dict[str, int]
    fence_id: str
    fence_generation: int


# ── 小工具 ──────────────────────────────────────────────────────────


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _validate_user_id(user_id: str) -> None:
    if not isinstance(user_id, str) or not user_id or len(user_id) > 64:
        raise ValueError("user_id 必须是 1..64 字符串")


def _validate_reason(reason: str) -> None:
    if reason not in LOGOUT_REASONS:
        raise ValueError("登出/换号原因只能是 logout/account_switch")


def _validate_signal_source(source: str) -> None:
    if not isinstance(source, str) or not source or len(source) > 64:
        raise ValueError("source 必须是 1..64 字符串")


def _validate_optional_signal_version(signal_version: int | None) -> None:
    if signal_version is None:
        return
    if (
        not isinstance(signal_version, int)
        or isinstance(signal_version, bool)
        or signal_version < 0
    ):
        raise ValueError("signal_version 必须是非负整数")


def _state_view(state: AgentAccountState) -> AccountStateView:
    return AccountStateView(
        user_id=state.user_id,
        deleted=bool(state.deleted),
        deleted_at=state.deleted_at,
        cleanup_status=state.cleanup_status,
        cleanup_attempts=int(state.cleanup_attempts or 0),
        last_error=state.last_error,
        signal_version=int(state.signal_version or 0),
        # updated_at 带 onupdate，flush 后可能被 expire；直接读会触发同步
        # lazy load（异步下 MissingGreenlet）。只读视图不主动加载它。
        updated_at=state.__dict__.get("updated_at"),
    )


def _as_view(
    state: AgentAccountState | AccountStateView | None,
) -> AccountStateView | None:
    if state is None:
        return None
    if isinstance(state, AccountStateView):
        return state
    return _state_view(state)


def account_state_to_dict(
    state: AgentAccountState | AccountStateView | None,
) -> dict[str, Any] | None:
    """客户端可重放读取的账号状态字典（无任何对话内容）。"""
    view = _as_view(state)
    return view.to_dict() if view is not None else None


def account_state_ack(
    state: AgentAccountState | AccountStateView | None,
) -> dict[str, Any] | None:
    """幂等 ack 读取：仅清理成功后返回可重放的 done 凭据，否则 None。

    schema 没有单独的 ack 列；客户端以 ``(user_id, signal_version,
    cleanup_status=done)`` 作为成功凭据重放读取。
    """
    view = _as_view(state)
    if view is None or not view.cleanup_done:
        return None
    return {
        "user_id": view.user_id,
        "deleted": True,
        "cleanup_status": view.cleanup_status,
        "signal_version": view.signal_version,
        "deleted_at": _iso(view.deleted_at),
    }


async def _append_account_state_event(
    db: AsyncSession,
    state: AgentAccountState,
    *,
    action: str,
    source: str | None = None,
    now: datetime | None = None,
) -> AgentScopeEvent:
    payload: dict[str, Any] = {
        "action": action,
        "user_id": state.user_id,
        "deleted": bool(state.deleted),
        "deleted_at": _iso(state.deleted_at),
        "cleanup_status": state.cleanup_status,
        "cleanup_attempts": int(state.cleanup_attempts or 0),
        "last_error": state.last_error,
        "signal_version": int(state.signal_version or 0),
    }
    if source is not None:
        payload["source"] = source
    if now is not None:
        payload["occurred_at"] = _iso(now)
    return await repo.append_scope_event(
        db,
        scope_type="user",
        scope_id=state.user_id,
        event_type=EVENT_ACCOUNT_STATE_CHANGED,
        payload_json=payload,
    )


def _format_error(exc: BaseException) -> str:
    text = f"{type(exc).__name__}: {exc}".strip()
    if not text:
        text = type(exc).__name__
    return text[:CLEANUP_ERROR_MAX_LENGTH]


def plan_ordinary_auth_failure() -> OrdinaryAuthFailurePlan:
    """普通 401/会话过期/配对失败的明确 no-op（不接收 DB session）。

    调用方只清本地登录凭据并回登录页；不得把普通认证失效交给
    :func:`ensure_deleted_state` / :func:`run_deleted_cleanup`。
    """
    return OrdinaryAuthFailurePlan()


# ── agent_account_states 读写 ───────────────────────────────────────


async def get_account_state(
    db: AsyncSession, user_id: str
) -> AgentAccountState | None:
    """按 user 读取持久账号状态（没有时返回 None，不创建行）。"""
    _validate_user_id(user_id)
    stmt = (
        select(AgentAccountState)
        .where(AgentAccountState.user_id == user_id)
        .execution_options(populate_existing=True)
    )
    return (await db.scalars(stmt)).first()


async def get_account_state_view(
    db: AsyncSession, user_id: str
) -> AccountStateView | None:
    state = await get_account_state(db, user_id)
    return _state_view(state) if state is not None else None


async def read_account_state(
    db: AsyncSession, user_id: str
) -> dict[str, Any] | None:
    state = await get_account_state(db, user_id)
    return account_state_to_dict(state)


async def read_account_state_ack(
    db: AsyncSession, user_id: str
) -> dict[str, Any] | None:
    state = await get_account_state(db, user_id)
    return account_state_ack(state)


async def is_account_deleted(db: AsyncSession, user_id: str) -> bool:
    """登录/会话检查可查询的持久 deleted 信号（只读，不创建状态）。"""
    state = await get_account_state(db, user_id)
    return bool(state is not None and state.deleted)


async def list_deleted_account_states(
    db: AsyncSession,
) -> list[AccountStateView]:
    """列出所有保留的 deleted 生命周期状态（无对话内容，供重放/发现）。

    进程重启且本地凭据已清空后，客户端仍需要一个可读入口找到“该清理哪个
    账号”。这里只返回显式 ``deleted`` 的最小状态，不创建行、不读助手内容。
    """
    stmt = (
        select(AgentAccountState)
        .where(AgentAccountState.deleted.is_(True))
        .order_by(AgentAccountState.updated_at, AgentAccountState.user_id)
    )
    rows = (await db.scalars(stmt)).all()
    return [_state_view(row) for row in rows]


async def ensure_deleted_state(
    db: AsyncSession,
    *,
    user_id: str,
    signal_version: int | None = None,
    source: str = SOURCE_EXPLICIT_ACCOUNT_DELETE,
    now: datetime | None = None,
) -> AccountStateView:
    """显式后端入口持久化 deleted 信号（幂等）。

    - 首次调用：创建 ``deleted=True, cleanup_status='pending'`` 的持久状态，
      写 ``account.state_changed`` scope 事件。
    - 重复调用同 ``signal_version`` / 不传：不改状态、不重复追加事件。
    - 传入更大的 ``signal_version``：只更新版本并追加一次事件；已
      ``pending/failed/done`` 的清理状态不会被重置为 pending。
    - 已 ``done`` 的账号再次收到信号仍保持 done（不会复活旧数据）。
    """
    _validate_user_id(user_id)
    _validate_signal_source(source)
    _validate_optional_signal_version(signal_version)
    ts = now or _utcnow()
    state = await get_account_state(db, user_id)
    if state is None:
        state = AgentAccountState(
            user_id=user_id,
            deleted=True,
            deleted_at=ts,
            cleanup_status=CLEANUP_STATUS_PENDING,
            cleanup_attempts=0,
            last_error=None,
            signal_version=1 if signal_version is None else signal_version,
        )
        db.add(state)
        await db.flush()
        await _append_account_state_event(
            db, state, action="deleted", source=source, now=ts
        )
        # updated_at 带 server_default/onupdate，flush 后被 expire；异步下必须
        # 显式 refresh 才能安全读取视图字段（不能触发同步 lazy load）。
        await db.refresh(state)
        return _state_view(state)

    changed = False
    if not state.deleted:
        state.deleted = True
        state.deleted_at = ts
        state.cleanup_status = CLEANUP_STATUS_PENDING
        state.cleanup_attempts = 0
        state.last_error = None
        base = int(state.signal_version or 0)
        state.signal_version = (
            signal_version
            if signal_version is not None and signal_version > base
            else base + 1
        )
        changed = True
    elif state.cleanup_status not in CLEANUP_STATUSES:
        state.cleanup_status = CLEANUP_STATUS_PENDING
        base = int(state.signal_version or 0)
        if signal_version is None or signal_version <= base:
            state.signal_version = base + 1
        changed = True

    if signal_version is not None and signal_version > int(state.signal_version or 0):
        state.signal_version = signal_version
        changed = True

    if changed:
        await db.flush()
        await _append_account_state_event(
            db, state, action="deleted", source=source, now=ts
        )
        await db.refresh(state)
    return _state_view(state)


async def list_accounts_needing_cleanup(
    db: AsyncSession,
) -> list[AccountStateView]:
    """重启/启动检查扫描：已 deleted 且 cleanup_status 为 pending/failed/None。"""
    stmt = (
        select(AgentAccountState)
        .where(
            AgentAccountState.deleted.is_(True),
            or_(
                AgentAccountState.cleanup_status.in_(
                    (CLEANUP_STATUS_PENDING, CLEANUP_STATUS_FAILED)
                ),
                AgentAccountState.cleanup_status.is_(None),
            ),
        )
        .order_by(AgentAccountState.updated_at, AgentAccountState.user_id)
    )
    rows = (await db.scalars(stmt)).all()
    return [_state_view(row) for row in rows]


# ── 普通登出 / 换号 ─────────────────────────────────────────────────


async def plan_account_logout(
    db: AsyncSession, *, user_id: str, reason: str = "logout"
) -> LogoutPlan:
    """只读计划：列出将被取消的 run / 将转 held 的队列项与保留范围。"""
    _validate_user_id(user_id)
    _validate_reason(reason)
    active_ids = (
        await db.scalars(
            select(AgentRun.id)
            .where(
                AgentRun.user_id == user_id,
                AgentRun.status.in_(repo.ACTIVE_RUN_STATUSES),
            )
            .order_by(AgentRun.started_at, AgentRun.id)
        )
    ).all()
    pending_ids = (
        await db.scalars(
            select(AgentInbox.id)
            .where(
                AgentInbox.user_id == user_id,
                AgentInbox.status.in_(repo.INBOX_PENDING_STATUSES),
            )
            .order_by(AgentInbox.position, AgentInbox.id)
        )
    ).all()
    state = await get_account_state(db, user_id)
    return LogoutPlan(
        action=reason,
        user_id=user_id,
        reason=reason,
        fence_scope_type="user",
        fence_scope_id=user_id,
        active_run_ids=tuple(active_ids),
        pending_item_ids=tuple(pending_ids),
        pending_count=len(pending_ids),
        blocked_by_deleted=bool(state is not None and state.deleted),
    )


async def _perform_logout(
    db: AsyncSession,
    *,
    user_id: str,
    reason: str,
    now: datetime | None,
) -> AccountLogoutResult:
    ts = now or _utcnow()
    state = await get_account_state(db, user_id)
    if state is not None and state.deleted:
        raise AccountDeletedError(user_id)

    acquisition = await fence_service.acquire_fence(
        db,
        scope_type="user",
        scope_id=user_id,
        kind=(
            fence_service.FENCE_KIND_LOGOUT
            if reason == "logout"
            else fence_service.FENCE_KIND_ACCOUNT_SWITCH
        ),
        owner="agent_account_service",
        note=f"account.{'logout' if reason == 'logout' else 'switch'}",
        cancel_active_runs=True,
        cancel_reason=reason,
        now=ts,
    )
    hold = await queue_service.hold_queues_for_logout(
        db,
        user_id=user_id,
        reason=reason,
        cancel_active_runs=False,
        now=ts,
    )
    released = await fence_service.release_fence(
        db, fence_id=acquisition.fence.id, auto_dispatch=False, now=ts
    )
    if released is None or not released.changed:
        raise AccountServiceError("登出/换号 fence 释放失败")

    pending_count = int(
        await db.scalar(
            select(func.count())
            .select_from(AgentInbox)
            .where(
                AgentInbox.user_id == user_id,
                AgentInbox.status.in_(repo.INBOX_PENDING_STATUSES),
            )
        )
        or 0
    )
    held_ids = tuple(
        (
            await db.scalars(
                select(AgentInbox.id)
                .where(
                    AgentInbox.user_id == user_id,
                    AgentInbox.status == "held_after_logout",
                )
                .order_by(AgentInbox.position, AgentInbox.id)
            )
        ).all()
    )
    return AccountLogoutResult(
        user_id=user_id,
        action="logout" if reason == "logout" else "account_switch",
        reason=reason,
        fence_id=acquisition.fence.id,
        fence_generation=acquisition.fence.generation,
        cancelled_run_ids=acquisition.cancelled_run_ids,
        cancelled_approval_ids=acquisition.cancelled_approval_ids,
        held_item_ids=held_ids,
        held_count=len(held_ids),
        pending_count=pending_count,
        thread_keys=hold.thread_keys,
        newly_held_item_ids=hold.changed_item_ids,
        newly_held_count=len(hold.changed_item_ids),
        replayed=False,
        command_id=None,
        history_preserved=True,
    )


def _command_type_for_reason(reason: str) -> str:
    return "account.logout" if reason == "logout" else "account.switch"


def _stored_logout_result(
    row: AgentCommand, *, expected_action: str
) -> AccountLogoutResult:
    if row.result_json is None:
        raise AccountCommandPendingError(
            f"命令 {row.command_id} 已占位但结果尚未写入，请重试"
        )
    try:
        data = json.loads(row.result_json)
    except (TypeError, ValueError) as exc:
        raise AccountStateFormatError(
            f"命令 {row.command_id} 的结果不是合法 JSON"
        ) from exc
    if not isinstance(data, dict):
        raise AccountStateFormatError(f"命令 {row.command_id} 的结果格式非法")
    try:
        raw_thread_keys = data.get("thread_keys") or []
        thread_keys = tuple(
            tuple(str(part) for part in key) for key in raw_thread_keys
        )
        return AccountLogoutResult(
            user_id=str(data.get("user_id") or row.user_id),
            action=str(data.get("action") or expected_action),
            reason=str(data.get("reason") or "logout"),
            fence_id=data.get("fence_id"),
            fence_generation=data.get("fence_generation"),
            cancelled_run_ids=tuple(data.get("cancelled_run_ids") or ()),
            cancelled_approval_ids=tuple(
                data.get("cancelled_approval_ids") or ()
            ),
            held_item_ids=tuple(data.get("held_item_ids") or ()),
            held_count=int(data.get("held_count") or 0),
            pending_count=int(data.get("pending_count") or 0),
            thread_keys=thread_keys,
            newly_held_item_ids=tuple(
                data.get("newly_held_item_ids")
                if data.get("newly_held_item_ids") is not None
                else data.get("held_item_ids") or ()
            ),
            newly_held_count=int(
                data.get("newly_held_count")
                if data.get("newly_held_count") is not None
                else len(data.get("held_item_ids") or ())
            ),
            replayed=True,
            command_id=row.command_id,
            history_preserved=bool(data.get("history_preserved", True)),
        )
    except (TypeError, ValueError) as exc:
        raise AccountStateFormatError(
            f"命令 {row.command_id} 的结果字段非法"
        ) from exc


async def run_account_logout(
    db: AsyncSession,
    *,
    user_id: str,
    reason: str = "logout",
    command_id: str | None = None,
    now: datetime | None = None,
) -> AccountLogoutResult:
    """受控登出/换号：fence → 取消 run → held_after_logout → 释放 fence。

    ``command_id`` 可选：提供时走 ``agent_commands`` 幂等封装（类型
    ``account.logout`` / ``account.switch``，同 id 不同载荷拒绝，重放返回
    原结果且不重复取消/暂挂）。
    """
    _validate_user_id(user_id)
    _validate_reason(reason)
    action = "logout" if reason == "logout" else "account_switch"
    if command_id is None:
        return await _perform_logout(
            db, user_id=user_id, reason=reason, now=now
        )

    command_type = _command_type_for_reason(reason)
    payload = {"reason": reason}
    async with db.begin_nested():
        row, created = await repo.claim_command(
            db,
            command_id=command_id,
            user_id=user_id,
            command_type=command_type,
            payload_json=payload,
        )
        if not created:
            return _stored_logout_result(row, expected_action=action)
        result = await _perform_logout(
            db, user_id=user_id, reason=reason, now=now
        )
        result = replace(result, command_id=command_id, replayed=False)
        await repo.complete_command(db, command_id, result.to_dict())
        return result


async def account_logout(
    db: AsyncSession,
    *,
    user_id: str,
    command_id: str | None = None,
    now: datetime | None = None,
) -> AccountLogoutResult:
    """显式登出入口（可由 1.4 dispatcher / 本地后端路由调用，绝不从 401 调用）。"""
    return await run_account_logout(
        db, user_id=user_id, reason="logout", command_id=command_id, now=now
    )


async def account_switch(
    db: AsyncSession,
    *,
    user_id: str,
    command_id: str | None = None,
    now: datetime | None = None,
) -> AccountLogoutResult:
    """显式换号入口（与登出同语义，队列原因=account_switch）。"""
    return await run_account_logout(
        db,
        user_id=user_id,
        reason="account_switch",
        command_id=command_id,
        now=now,
    )


# ── deleted 清理：范围收集 / 条件构造 ────────────────────────────────


async def _collect_ownership(db: AsyncSession, user_id: str) -> _Ownership:
    novel_ids: set[str] = set()
    rows = (await db.scalars(select(Novel.id).where(Novel.user_id == user_id))).all()
    novel_ids.update(value for value in rows if value)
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
        AgentCommand,
    ):
        values = (
            await db.scalars(
                select(model.novel_id).where(
                    model.user_id == user_id, model.novel_id.is_not(None)
                )
            )
        ).all()
        novel_ids.update(value for value in values if value)
    legacy_novels = (
        await db.scalars(
            select(WriterProfileEvent.novel_id).where(
                WriterProfileEvent.user_id == user_id,
                WriterProfileEvent.novel_id != "",
            )
        )
    ).all()
    novel_ids.update(value for value in legacy_novels if value)

    session_ids = tuple(
        sorted(
            value
            for value in (
                await db.scalars(
                    select(AgentSession.id).where(
                        AgentSession.user_id == user_id
                    )
                )
            ).all()
            if value
        )
    )
    run_ids = tuple(
        sorted(
            value
            for value in (
                await db.scalars(
                    select(AgentRun.id).where(AgentRun.user_id == user_id)
                )
            ).all()
            if value
        )
    )
    if session_ids:
        message_ids = tuple(
            sorted(
                value
                for value in (
                    await db.scalars(
                        select(AgentMessage.id).where(
                            AgentMessage.session_id.in_(session_ids)
                        )
                    )
                ).all()
                if value
            )
        )
    else:
        message_ids = ()
    return _Ownership(
        user_id=user_id,
        novel_ids=tuple(sorted(novel_ids)),
        session_ids=session_ids,
        message_ids=message_ids,
        run_ids=run_ids,
    )


def _build_cleanup_conditions(
    scope: _Ownership,
) -> tuple[
    list[tuple[str, Any, tuple[Any, ...]]],
    Any,
    Any,
]:
    """构造账号清理矩阵的删除条件（同一条件也用于零残留校验）。"""
    uid = scope.user_id
    novel_ids = list(scope.novel_ids)
    session_ids = list(scope.session_ids)
    message_ids = list(scope.message_ids)
    run_ids = list(scope.run_ids)


    approval_alts: list[Any] = [AgentApproval.user_id == uid]
    if novel_ids:
        approval_alts.append(AgentApproval.novel_id.in_(novel_ids))
    if session_ids:
        approval_alts.append(AgentApproval.session_id.in_(session_ids))
    if message_ids:
        approval_alts.append(AgentApproval.message_id.in_(message_ids))
    if run_ids:
        approval_alts.append(AgentApproval.run_id.in_(run_ids))
    approval_cond = or_(*approval_alts)

    interaction_alts: list[Any] = [AgentInteraction.user_id == uid]
    if novel_ids:
        interaction_alts.append(AgentInteraction.novel_id.in_(novel_ids))
    if session_ids:
        interaction_alts.append(AgentInteraction.session_id.in_(session_ids))
    interaction_cond = or_(*interaction_alts)

    effects_alts: list[Any] = []
    if run_ids:
        effects_alts.append(AgentWriteEffect.run_id.in_(run_ids))
    if message_ids:
        effects_alts.append(AgentWriteEffect.receipt_message_id.in_(message_ids))
    effects_cond = or_(*effects_alts) if effects_alts else AgentWriteEffect.id.in_([])

    legacy_event_alts: list[Any] = [WriterProfileEvent.user_id == uid]
    if novel_ids:
        legacy_event_alts.append(WriterProfileEvent.novel_id.in_(novel_ids))
    legacy_event_cond = or_(*legacy_event_alts)

    ops: list[tuple[str, Any, tuple[Any, ...]]] = [
        ("agent_write_effects", AgentWriteEffect, (effects_cond,)),
        (
            "agent_context_sources",
            AgentContextSource,
            (AgentContextSource.session_id.in_(session_ids),),
        ),
        (
            "agent_requests",
            AgentRequest,
            (AgentRequest.session_id.in_(session_ids),),
        ),
        (
            "agent_attempts",
            AgentAttempt,
            (AgentAttempt.session_id.in_(session_ids),),
        ),
        (
            "agent_events",
            AgentEvent,
            (AgentEvent.session_id.in_(session_ids),),
        ),
        (
            "agent_messages",
            AgentMessage,
            (AgentMessage.session_id.in_(session_ids),),
        ),
        (
            "agent_compactions",
            AgentCompaction,
            (AgentCompaction.session_id.in_(session_ids),),
        ),
        (
            "agent_artifacts",
            AgentArtifact,
            (AgentArtifact.session_id.in_(session_ids),),
        ),
        ("agent_approvals", AgentApproval, (approval_cond,)),
        ("agent_interactions", AgentInteraction, (interaction_cond,)),
        ("agent_questions", AgentQuestion, (AgentQuestion.user_id == uid,)),
        ("agent_inbox", AgentInbox, (AgentInbox.user_id == uid,)),
        ("agent_commands", AgentCommand, (AgentCommand.user_id == uid,)),
        ("agent_runs", AgentRun, (AgentRun.user_id == uid,)),
        ("agent_book_grants", AgentBookGrant, (AgentBookGrant.user_id == uid,)),
        (
            "agent_migration_pending",
            AgentMigrationPending,
            (AgentMigrationPending.user_id == uid,),
        ),
        (
            "agent_migration_records",
            AgentMigrationRecord,
            (AgentMigrationRecord.user_id == uid,),
        ),
        (
            "agent_backup_bindings",
            AgentBackupBinding,
            (AgentBackupBinding.user_id == uid,),
        ),
        ("agent_threads", AgentThread, (AgentThread.user_id == uid,)),
        ("agent_sessions", AgentSession, (AgentSession.user_id == uid,)),
        (
            "writer_profile_events",
            WriterProfileEvent,
            (legacy_event_cond,),
        ),
        (
            "writer_profile_summary_jobs",
            WriterProfileSummaryJob,
            (WriterProfileSummaryJob.user_id == uid,),
        ),
        (
            "writing_context_snapshots",
            WritingContextSnapshot,
            (WritingContextSnapshot.novel_id.in_(novel_ids),),
        ),
        ("writer_profiles", WriterProfile, (WriterProfile.user_id == uid,)),
        (
            "assistant_personas",
            AssistantPersona,
            (AssistantPersona.user_id == uid,),
        ),
        (
            "book_agent_memory",
            BookAgentMemory,
            (BookAgentMemory.novel_id.in_(novel_ids),),
        ),
        (
            "book_decisions",
            BookDecision,
            (BookDecision.novel_id.in_(novel_ids),),
        ),
    ]

    fence_alts: list[Any] = [
        and_(
            AgentMaintenanceFence.scope_type == "user",
            AgentMaintenanceFence.scope_id == uid,
        )
    ]
    if novel_ids:
        fence_alts.append(
            and_(
                AgentMaintenanceFence.scope_type == "book",
                AgentMaintenanceFence.scope_id.in_(novel_ids),
            )
        )
    fence_cond = or_(*fence_alts)

    scope_alts: list[Any] = [
        and_(AgentScopeEvent.scope_type == "user", AgentScopeEvent.scope_id == uid)
    ]
    if novel_ids:
        scope_alts.append(
            and_(
                AgentScopeEvent.scope_type == "book",
                AgentScopeEvent.scope_id.in_(novel_ids),
            )
        )
        scope_alts.append(
            and_(
                AgentScopeEvent.scope_type == "thread",
                or_(
                    *[
                        AgentScopeEvent.scope_id.startswith(f"{novel_id}:")
                        for novel_id in novel_ids
                    ]
                ),
            )
        )
    scope_cond = or_(*scope_alts)
    return ops, fence_cond, scope_cond


async def _delete_rows(
    db: AsyncSession, model: Any, conditions: tuple[Any, ...]
) -> int:
    result = await db.execute(
        delete(model)
        .where(*conditions)
        .execution_options(synchronize_session=False)
    )
    return int(result.rowcount or 0)


async def _count_rows(
    db: AsyncSession, model: Any, conditions: tuple[Any, ...]
) -> int:
    value = await db.scalar(
        select(func.count()).select_from(model).where(*conditions)
    )
    return int(value or 0)



async def _active_fences_in_scope(
    db: AsyncSession, *, user_id: str, novel_ids: tuple[str, ...]
) -> list[AgentMaintenanceFence]:
    """列出该账号 scope 内的 active fence。

    不用 OR/IN 组合 SQL 查带 partial unique index 的 fences 表（SQLite 在
    ``OR + IN + status='active'`` 组合上会报 internal query planner error）；
    active fence 很少，读取后按 scope 精确过滤即可。
    """
    rows = (
        await db.scalars(
            select(AgentMaintenanceFence).where(
                AgentMaintenanceFence.status == fence_service.FENCE_STATUS_ACTIVE
            )
        )
    ).all()
    novels = set(novel_ids)
    return [
        row
        for row in rows
        if (row.scope_type == "user" and row.scope_id == user_id)
        or (row.scope_type == "book" and row.scope_id in novels)
    ]


async def plan_deleted_cleanup(
    db: AsyncSession, *, user_id: str
) -> DeletedCleanupPlan:
    """只读清理计划（不取得 fence、不写行、不取消 run）。"""
    _validate_user_id(user_id)
    state = await get_account_state(db, user_id)
    scope = await _collect_ownership(db, user_id)
    active_ids = (
        await db.scalars(
            select(AgentRun.id)
            .where(
                AgentRun.user_id == user_id,
                AgentRun.status.in_(repo.ACTIVE_RUN_STATUSES),
            )
            .order_by(AgentRun.started_at, AgentRun.id)
        )
    ).all()
    pending_ids = (
        await db.scalars(
            select(AgentInbox.id)
            .where(
                AgentInbox.user_id == user_id,
                AgentInbox.status.in_(repo.INBOX_PENDING_STATUSES),
            )
            .order_by(AgentInbox.position, AgentInbox.id)
        )
    ).all()
    active_fences = await _active_fences_in_scope(
        db, user_id=user_id, novel_ids=scope.novel_ids
    )
    allowed = bool(
        state is not None
        and state.deleted
        and state.cleanup_status != CLEANUP_STATUS_DONE
    )
    return DeletedCleanupPlan(
        user_id=user_id,
        allowed=allowed,
        already_done=bool(
            state is not None
            and state.deleted
            and state.cleanup_status == CLEANUP_STATUS_DONE
        ),
        cleanup_status=state.cleanup_status if state is not None else None,
        active_run_ids=tuple(active_ids),
        pending_item_ids=tuple(pending_ids),
        novel_ids=scope.novel_ids,
        blocked_by_active_fences=bool(active_fences),
        tables=ACCOUNT_CLEANUP_TABLES,
        retains=ACCOUNT_RETAINED_TABLES,
        steps=(
            "acquire_user_fence",
            "cancel_active_runs",
            "clear_all_queues_and_snapshots",
            "delete_assistant_matrix",
            "release_fence",
            "delete_released_fences_and_scope_events",
            "verify_zero_residue",
            "mark_cleanup_done",
        ),
    )


async def _cleanup_account_in_savepoint(
    db: AsyncSession, *, user_id: str, now: datetime
) -> _CleanupOutcome:
    scope = await _collect_ownership(db, user_id)
    ops, fence_cond, scope_cond = _build_cleanup_conditions(scope)

    active_fences = await _active_fences_in_scope(
        db, user_id=user_id, novel_ids=scope.novel_ids
    )
    if active_fences:
        raise AccountCleanupBlockedError(
            user_id=user_id,
            fence_ids=tuple(row.id for row in active_fences),
        )

    acquisition = await fence_service.acquire_fence(
        db,
        scope_type="user",
        scope_id=user_id,
        kind=fence_service.FENCE_KIND_ACCOUNT_DELETE,
        owner="agent_account_service",
        note="deleted cleanup",
        cancel_active_runs=True,
        cancel_reason="account_delete",
        now=now,
    )
    cleared = await queue_service.clear_queues_for_account(
        db,
        user_id=user_id,
        cancel_active_runs=False,
        include_terminal=True,
        now=now,
    )

    counts: dict[str, int] = {}
    for name, model, conditions in ops:
        counts[name] = await _delete_rows(db, model, conditions)
    counts["agent_inbox"] = counts.get("agent_inbox", 0) + int(
        cleared.deleted_inbox_count
    )

    released = await fence_service.release_fence(
        db, fence_id=acquisition.fence.id, auto_dispatch=False, now=now
    )
    if released is None or not released.changed:
        raise AccountServiceError("账号清理 fence 释放失败")

    active_left = await _active_fences_in_scope(
        db, user_id=user_id, novel_ids=scope.novel_ids
    )
    if active_left:
        raise AccountServiceError(
            f"账号清理释放 fence 后仍有 {len(active_left)} 个 active fence，拒绝删除"
        )
    counts["agent_maintenance_fences"] = await _delete_rows(
        db, AgentMaintenanceFence, (fence_cond,)
    )
    counts["agent_scope_events"] = await _delete_rows(
        db, AgentScopeEvent, (scope_cond,)
    )

    residual: dict[str, int] = {}
    for name, model, conditions in ops:
        remaining = await _count_rows(db, model, conditions)
        if remaining:
            residual[name] = remaining
    for name, model, conditions in (
        ("agent_maintenance_fences", AgentMaintenanceFence, (fence_cond,)),
        ("agent_scope_events", AgentScopeEvent, (scope_cond,)),
    ):
        remaining = await _count_rows(db, model, conditions)
        if remaining:
            residual[name] = remaining
    if residual:
        raise AccountServiceError(f"账号清理后仍有残留: {residual}")

    return _CleanupOutcome(
        cancelled_run_ids=acquisition.cancelled_run_ids,
        cancelled_approval_ids=acquisition.cancelled_approval_ids,
        cleared_item_ids=cleared.cleared_item_ids,
        deleted_counts=counts,
        fence_id=acquisition.fence.id,
        fence_generation=acquisition.fence.generation,
    )


def _noop_cleanup_result(
    user_id: str, state: AgentAccountState | None
) -> AccountCleanupResult:
    return AccountCleanupResult(
        user_id=user_id,
        performed=False,
        deleted=bool(state.deleted) if state is not None else False,
        cleanup_status=state.cleanup_status if state is not None else None,
        cleanup_attempts=(
            int(state.cleanup_attempts or 0) if state is not None else 0
        ),
        signal_version=int(state.signal_version or 0) if state is not None else 0,
        deleted_at=state.deleted_at if state is not None else None,
        last_error=state.last_error if state is not None else None,
    )


async def run_deleted_cleanup(
    db: AsyncSession,
    *,
    user_id: str,
    now: datetime | None = None,
) -> AccountCleanupResult:
    """执行（或重试）显式 deleted 账号的清理。

    - 没有 ``deleted`` 持久状态：无操作，返回 ``performed=False``（普通 401
      不会调用本函数，也没有任何自动创建 deleted 的路径）。
    - 已 ``done``：幂等无操作返回 done（不改 attempts、不重写数据）。
    - ``pending/failed``：attempts+1、置 pending、SAVEPOINT 内 fence→取消
      run→清空队列→清理矩阵→释放 fence→删已释放 fence/scope 事件→零残留
      校验；全部成功后才置 done。任何异常回滚 SAVEPOINT 并置 failed
      （last_error 可读），调用方提交后即可重试/重启续清。
    """
    _validate_user_id(user_id)
    ts = now or _utcnow()
    state = await get_account_state(db, user_id)
    if state is None or not state.deleted:
        return _noop_cleanup_result(user_id, state)
    if state.cleanup_status == CLEANUP_STATUS_DONE:
        return _noop_cleanup_result(user_id, state)

    if state.deleted_at is None:
        state.deleted_at = ts
    state.cleanup_status = CLEANUP_STATUS_PENDING
    state.last_error = None
    state.cleanup_attempts = int(state.cleanup_attempts or 0) + 1
    state.signal_version = int(state.signal_version or 0) + 1
    await db.flush()
    await _append_account_state_event(
        db,
        state,
        action="cleanup_started",
        source=SOURCE_EXPLICIT_ACCOUNT_DELETE,
        now=ts,
    )

    try:
        async with db.begin_nested():
            outcome = await _cleanup_account_in_savepoint(
                db, user_id=user_id, now=ts
            )
    except Exception as exc:
        error_text = _format_error(exc)
        refreshed = (
            await db.scalars(
                select(AgentAccountState)
                .where(AgentAccountState.user_id == user_id)
                .execution_options(populate_existing=True)
            )
        ).first()
        if refreshed is None:
            raise AccountServiceError("账号清理失败后无法回读 deleted 状态") from exc
        refreshed.cleanup_status = CLEANUP_STATUS_FAILED
        refreshed.last_error = error_text
        refreshed.signal_version = int(refreshed.signal_version or 0) + 1
        await db.flush()
        await _append_account_state_event(
            db,
            refreshed,
            action="cleanup_failed",
            source=SOURCE_EXPLICIT_ACCOUNT_DELETE,
            now=ts,
        )
        return AccountCleanupResult(
            user_id=user_id,
            performed=True,
            deleted=True,
            cleanup_status=CLEANUP_STATUS_FAILED,
            cleanup_attempts=int(refreshed.cleanup_attempts or 0),
            signal_version=int(refreshed.signal_version or 0),
            deleted_at=refreshed.deleted_at,
            last_error=error_text,
            failed=True,
            error=error_text,
        )

    refreshed = (
        await db.scalars(
            select(AgentAccountState)
            .where(AgentAccountState.user_id == user_id)
            .execution_options(populate_existing=True)
        )
    ).first()
    if refreshed is None:
        raise AccountServiceError("账号清理成功后无法回读 deleted 状态")
    refreshed.cleanup_status = CLEANUP_STATUS_DONE
    refreshed.last_error = None
    refreshed.signal_version = int(refreshed.signal_version or 0) + 1
    await db.flush()
    return AccountCleanupResult(
        user_id=user_id,
        performed=True,
        deleted=True,
        cleanup_status=CLEANUP_STATUS_DONE,
        cleanup_attempts=int(refreshed.cleanup_attempts or 0),
        signal_version=int(refreshed.signal_version or 0),
        deleted_at=refreshed.deleted_at,
        last_error=None,
        cancelled_run_ids=outcome.cancelled_run_ids,
        cancelled_approval_ids=outcome.cancelled_approval_ids,
        cleared_item_ids=outcome.cleared_item_ids,
        deleted_counts=outcome.deleted_counts,
        fence_id=outcome.fence_id,
        fence_generation=outcome.fence_generation,
    )


async def retry_cleanup(
    db: AsyncSession,
    *,
    user_id: str,
    now: datetime | None = None,
) -> AccountCleanupResult:
    """失败/待清理的重试入口（幂等；done 直接返回 done，不重置状态）。"""
    return await run_deleted_cleanup(db, user_id=user_id, now=now)


async def resume_deleted_cleanups(
    db: AsyncSession,
    *,
    include_failed: bool = True,
    now: datetime | None = None,
) -> list[AccountCleanupResult]:
    """启动/重启续清：扫描 deleted 且 pending/failed/None 的账号逐个清理。

    单个账号失败只把该账号置 failed（不抛出、不阻塞其它账号）；调用方提交
    后失败状态持久化，下次启动/重试仍会继续。
    """
    statuses: tuple[str, ...] = (CLEANUP_STATUS_PENDING,)
    if include_failed:
        statuses = (CLEANUP_STATUS_PENDING, CLEANUP_STATUS_FAILED)
    stmt = (
        select(AgentAccountState)
        .where(
            AgentAccountState.deleted.is_(True),
            or_(
                AgentAccountState.cleanup_status.in_(statuses),
                AgentAccountState.cleanup_status.is_(None),
            ),
        )
        .order_by(AgentAccountState.updated_at, AgentAccountState.user_id)
    )
    rows = (await db.scalars(stmt)).all()
    results: list[AccountCleanupResult] = []
    for row in rows:
        results.append(
            await run_deleted_cleanup(db, user_id=row.user_id, now=now)
        )
    return results


__all__ = [
    "ACCOUNT_CLEANUP_TABLES",
    "ACCOUNT_RETAINED_TABLES",
    "CLEANUP_STATUSES",
    "CLEANUP_STATUS_DONE",
    "CLEANUP_STATUS_FAILED",
    "CLEANUP_STATUS_PENDING",
    "DELETED_SIGNAL_SOURCES",
    "EVENT_ACCOUNT_STATE_CHANGED",
    "LOGOUT_REASONS",
    "ORDINARY_AUTH_FAILURE_MESSAGE",
    "SOURCE_ACCOUNT_DELETE_COMMAND",
    "SOURCE_EXPLICIT_ACCOUNT_DELETE",
    "SOURCE_LOGIN_CHECK",
    "SOURCE_SESSION_CHECK",
    "SOURCE_STARTUP_CHECK",
    "AccountCleanupBlockedError",
    "AccountCleanupResult",
    "AccountCommandPendingError",
    "AccountDeletedError",
    "AccountLogoutResult",
    "AccountServiceError",
    "AccountStateFormatError",
    "AccountStateView",
    "DeletedCleanupPlan",
    "LogoutPlan",
    "OrdinaryAuthFailurePlan",
    "account_logout",
    "account_state_ack",
    "account_state_to_dict",
    "account_switch",
    "ensure_deleted_state",
    "get_account_state",
    "get_account_state_view",
    "is_account_deleted",
    "list_accounts_needing_cleanup",
    "list_deleted_account_states",
    "plan_account_logout",
    "plan_deleted_cleanup",
    "plan_ordinary_auth_failure",
    "read_account_state",
    "read_account_state_ack",
    "resume_deleted_cleanups",
    "retry_cleanup",
    "run_account_logout",
    "run_deleted_cleanup",
]
