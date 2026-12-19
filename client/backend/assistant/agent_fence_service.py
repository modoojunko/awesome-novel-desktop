"""c-agent-runtime-sqlite 1.6：维护 fence / generation 服务。

维护操作（删书、旧数据迁移、备份恢复、账号删除、登出/换号）先用
:func:`acquire_fence` 取得 user 或 book scope 的持久 fence：

- 同 scope 至多一个 active fence（数据库部分唯一索引 + 服务冲突检查）。
- generation 单调：**全局**单调分配（新 generation = 所有 fence 的最大值 + 1）。
  这是为了满足 ``agent_runs.maintenance_generation`` / ``agent_inbox`` 只有
  一个整数字段、却同时受 user 与 book 两级 fence 约束：线程持有的 generation
  取 ``max(该 user 最新 generation, 该书最新 generation)``（
  ``agent_queue_service.current_maintenance_generation``）。若按 scope 各自
  从 1 递增，user fence generation 与 book fence generation 可能碰巧相等，
  旧 worker 的 generation 比较会被新旧 fence 同值绕过；全局单调从根上排除
  这种碰撞。全局单调当然满足规格要求的“严格大于同 scope 已存在最大值”。
- 取得后阻止新提交/新 run（由队列服务检查 active fence），并取消 scope 内
  相关活跃 run（写 run 终态会话事件、pending 审批 → cancelled）；调用方按
  操作语义再迁移队列（登出→held、删号→清队列、重启→interrupted 等）。
- 释放时在同一事务中把 scope 内仍有效的待处理 inbox 的 generation 重绑到
  当前值（队列状态/原因不变：queued 仍可自动调度、paused/held 仍需显式
  继续）；目标书/会话已失效的项清除（status=removed、payload 清空）并写
  thread queue scope 事件。释放后默认自动调度 queued 项（paused/held 不动）。
- 提供 :func:`check_worker_commit` / :func:`validate_worker_commit`：worker 在
  每次写、effect、事件前复核“无活动 fence 且 generation 等于当前 generation”
  且 run 仍是活跃态，不满足即拒绝写入（无幽灵写入）。

所有函数只 ``flush`` 不 ``commit``；调用方用同一 ``AsyncSession`` 提交。
不实现 worker/模型循环、1.4 command dispatcher、1.9 account lifecycle 服务。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from assistant import agent_queue_service as queue_service
from assistant import agent_repository as repo
from assistant.agent_repository import (
    ACTIVE_RUN_STATUSES,
    AgentConflictError,
    AgentNotFoundError,
    AgentRepositoryError,
    QueueSummary,
)
from assistant.agent_runtime_limits import RuntimeLimits
from models.agent_runtime import (
    AgentInbox,
    AgentMaintenanceFence,
    AgentRun,
    AgentSession,
)

# ── 常量 ────────────────────────────────────────────────────────────

FENCE_SCOPE_TYPES = ("user", "book")
FENCE_STATUS_ACTIVE = "active"
FENCE_STATUS_RELEASED = "released"
FENCE_STATUSES = (FENCE_STATUS_ACTIVE, FENCE_STATUS_RELEASED)

#: 常用维护 kind（字段允许其它非空 kind；1.9 等可复用这些常量）。
FENCE_KIND_BOOK_DELETE = "book_delete"
FENCE_KIND_ASSISTANT_MIGRATION = "assistant_migration"
FENCE_KIND_BACKUP_RESTORE = "backup_restore"
FENCE_KIND_ACCOUNT_DELETE = "account_delete"
FENCE_KIND_LOGOUT = "logout"
FENCE_KIND_ACCOUNT_SWITCH = "account_switch"
FENCE_KINDS = (
    FENCE_KIND_BOOK_DELETE,
    FENCE_KIND_ASSISTANT_MIGRATION,
    FENCE_KIND_BACKUP_RESTORE,
    FENCE_KIND_ACCOUNT_DELETE,
    FENCE_KIND_LOGOUT,
    FENCE_KIND_ACCOUNT_SWITCH,
)

EVENT_FENCE_CHANGED = "fence.changed"

_GENERATION_RETRIES = 5


# ── 异常 / 返回结构 ─────────────────────────────────────────────────


class MaintenanceFenceConflictError(AgentConflictError):
    """同 scope 已有 active fence（并发取得时只有一个成功）。"""

    code = "fence_conflict"

    def __init__(
        self,
        *,
        scope_type: str,
        scope_id: str,
        active_fence_id: str | None = None,
        generation: int | None = None,
    ) -> None:
        self.scope_type = scope_type
        self.scope_id = scope_id
        self.active_fence_id = active_fence_id
        self.generation = generation
        super().__init__(
            f"维护操作冲突：{scope_type}/{scope_id} 已有 active fence"
            + (f"（id={active_fence_id}, generation={generation}）" if active_fence_id else "")
        )


class WorkerCommitRejectedError(AgentConflictError):
    """worker 的 generation/fence 复核失败：必须收口、不得继续写。"""

    code = "maintenance_commit_rejected"

    def __init__(self, validation: WorkerCommitValidation) -> None:
        self.validation = validation
        self.reason = validation.reason
        super().__init__(
            "维护 generation/fence 复核失败，拒绝写入："
            f"{validation.reason}"
            + (
                f"（当前 generation {validation.current_generation}，"
                f"提交 generation {validation.generation}）"
                if validation.current_generation is not None
                else ""
            )
        )


@dataclass(frozen=True)
class FenceAcquisition:
    fence: AgentMaintenanceFence
    cancelled_run_ids: tuple[str, ...] = ()
    cancelled_approval_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class FenceReleaseResult:
    fence: AgentMaintenanceFence | None
    changed: bool
    rebound_item_ids: tuple[str, ...] = ()
    purged_item_ids: tuple[str, ...] = ()
    dispatched_run_ids: tuple[str, ...] = ()
    summaries: tuple[QueueSummary, ...] = ()


@dataclass(frozen=True)
class WorkerCommitValidation:
    """``check_worker_commit`` 的复核结果。"""

    ok: bool
    reason: str | None
    user_id: str | None
    novel_id: str | None
    generation: int | None
    current_generation: int | None
    user_fence_id: str | None = None
    book_fence_id: str | None = None
    run_id: str | None = None
    inbox_id: str | None = None
    run_status: str | None = None
    inbox_status: str | None = None
    detail: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "reason": self.reason,
            "user_id": self.user_id,
            "novel_id": self.novel_id,
            "generation": self.generation,
            "current_generation": self.current_generation,
            "user_fence_id": self.user_fence_id,
            "book_fence_id": self.book_fence_id,
            "run_id": self.run_id,
            "inbox_id": self.inbox_id,
            "run_status": self.run_status,
            "inbox_status": self.inbox_status,
            "detail": self.detail,
        }


# ── 小工具 ──────────────────────────────────────────────────────────


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _validate_scope(scope_type: str, scope_id: str) -> None:
    if scope_type not in FENCE_SCOPE_TYPES:
        raise ValueError("fence scope_type 只能是 user/book")
    if not isinstance(scope_id, str) or not scope_id or len(scope_id) > 64:
        raise ValueError("fence scope_id 必须是 1..64 字符串")


def _validate_kind(kind: str) -> None:
    if not isinstance(kind, str) or not kind or len(kind) > 32:
        raise ValueError("fence kind 必须是 1..32 字符串")


async def _latest_global_generation(db: AsyncSession) -> int:
    value = await db.scalar(
        select(func.coalesce(func.max(AgentMaintenanceFence.generation), 0))
    )
    return int(value or 0)


async def _next_global_generation(db: AsyncSession) -> int:
    return await _latest_global_generation(db) + 1


def _fence_changed_payload(
    fence: AgentMaintenanceFence,
    *,
    action: str,
    **extra: Any,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "action": action,
        "fence_id": fence.id,
        "scope_type": fence.scope_type,
        "scope_id": fence.scope_id,
        "kind": fence.kind,
        "generation": fence.generation,
        "status": fence.status,
        "active": fence.status == FENCE_STATUS_ACTIVE,
        "owner": fence.owner,
        "started_at": _iso(fence.started_at),
        "finished_at": _iso(fence.finished_at),
    }
    payload.update(extra)
    return payload


async def _append_fence_event(
    db: AsyncSession,
    fence: AgentMaintenanceFence,
    *,
    action: str,
    **extra: Any,
) -> None:
    await repo.append_scope_event(
        db,
        scope_type=fence.scope_type,
        scope_id=fence.scope_id,
        event_type=EVENT_FENCE_CHANGED,
        payload_json=_fence_changed_payload(fence, action=action, **extra),
    )


# ── 取得 / 释放 ─────────────────────────────────────────────────────


async def acquire_fence(
    db: AsyncSession,
    *,
    scope_type: str,
    scope_id: str,
    kind: str,
    owner: str | None = None,
    note: str | None = None,
    cancel_active_runs: bool = True,
    cancel_reason: str | None = None,
    now: datetime | None = None,
) -> FenceAcquisition:
    """取得 user/book scope 的 active 维护 fence（同 scope 同时只能一个）。

    1. 校验 scope/kind；已有 active fence → :class:`MaintenanceFenceConflictError`。
    2. 分配全局单调 generation 并插入；唯一约束冲突时重试/转为可读冲突。
    3. 写 ``fence.changed``（action=acquired）scope 事件。
    4. 默认取消 scope 内全部活跃 run（cancelled；pending 审批 cancelled）——
       不自动恢复、不制造新 run。调用方可传 ``cancel_active_runs=False`` 自
       己按语义收口（例如备份恢复需要的“暂挂”队列由后续 queue 原语处理）。
    """
    _validate_scope(scope_type, scope_id)
    _validate_kind(kind)
    if owner is not None and (not isinstance(owner, str) or len(owner) > 128):
        raise ValueError("owner 必须是 ≤128 字符字符串或 None")
    ts = now or _utcnow()
    active = await repo.get_active_maintenance_fence(db, scope_type, scope_id)
    if active is not None:
        raise MaintenanceFenceConflictError(
            scope_type=scope_type,
            scope_id=scope_id,
            active_fence_id=active.id,
            generation=active.generation,
        )
    fence: AgentMaintenanceFence | None = None
    for _attempt in range(_GENERATION_RETRIES):
        active = await repo.get_active_maintenance_fence(db, scope_type, scope_id)
        if active is not None:
            raise MaintenanceFenceConflictError(
                scope_type=scope_type,
                scope_id=scope_id,
                active_fence_id=active.id,
                generation=active.generation,
            )
        generation = await _next_global_generation(db)
        candidate = AgentMaintenanceFence(
            id=str(uuid.uuid4()),
            scope_type=scope_type,
            scope_id=scope_id,
            kind=kind,
            generation=generation,
            status=FENCE_STATUS_ACTIVE,
            started_at=ts,
            owner=owner,
            note=note,
        )
        try:
            async with db.begin_nested():
                db.add(candidate)
                await db.flush()
        except IntegrityError as exc:
            if candidate in db:
                db.expunge(candidate)
            active = await repo.get_active_maintenance_fence(
                db, scope_type, scope_id
            )
            if active is not None:
                raise MaintenanceFenceConflictError(
                    scope_type=scope_type,
                    scope_id=scope_id,
                    active_fence_id=active.id,
                    generation=active.generation,
                ) from exc
            # generation 与另一 scope 的其他 fence 冲突（很少见）：重试。
            continue
        fence = candidate
        break
    if fence is None:
        raise AgentRepositoryError("取得维护 fence 多次 generation 冲突")

    await _append_fence_event(db, fence, action="acquired")
    cancelled_run_ids: tuple[str, ...] = ()
    cancelled_approval_ids: tuple[str, ...] = ()
    if cancel_active_runs:
        reason = (cancel_reason or f"fence_{kind}")[:32]
        closed = await queue_service.close_active_runs(
            db,
            user_id=scope_id if scope_type == "user" else None,
            novel_id=scope_id if scope_type == "book" else None,
            status="cancelled",
            status_reason=reason,
            approval_status="cancelled",
            now=ts,
            event_context={
                "cause": "maintenance_fence",
                "fence_id": fence.id,
                "fence_generation": fence.generation,
                "fence_kind": fence.kind,
            },
        )
        cancelled_run_ids = closed.run_ids
        cancelled_approval_ids = closed.approval_ids
    return FenceAcquisition(
        fence=fence,
        cancelled_run_ids=cancelled_run_ids,
        cancelled_approval_ids=cancelled_approval_ids,
    )


async def _is_target_valid_async(db: AsyncSession, item: AgentInbox) -> bool:
    session = await db.get(AgentSession, item.session_id)
    if session is None or session.cleared_at is not None:
        return False
    if (
        session.user_id != item.user_id
        or session.novel_id != item.novel_id
        or session.thread_key != item.thread_key
    ):
        return False
    thread = await repo.get_thread(
        db, item.user_id, item.novel_id, item.thread_key
    )
    return thread is not None


async def release_fence(
    db: AsyncSession,
    *,
    fence_id: str | None = None,
    scope_type: str | None = None,
    scope_id: str | None = None,
    auto_dispatch: bool = False,
    limits: RuntimeLimits | None = None,
    now: datetime | None = None,
) -> FenceReleaseResult | None:
    """释放 active fence 并原子重绑待处理项 generation。

    可按 ``fence_id`` 或 ``(scope_type, scope_id)`` 定位：
    - 已释放同一 ``fence_id`` → 幂等返回 changed=False（不重复事件/重绑）。
    - 按 scope 找不到 active fence → 返回 ``None``（幂等无操作）。
    - active → 置 released/finished_at；有效待处理项 generation 重绑为当前值
      （状态/原因不变）；无效项置 removed 并清空 payload、写事件。
    - 写 ``fence.changed``（action=released，带 rebound/purged 计数）。
    - 默认只做重绑，保持队列状态/原因不变、不隐式启动新 run；调用方在
      维护操作真正完成后可传 ``auto_dispatch=True`` 或单独调用
      ``agent_queue_service.dispatch_available`` 自动调度 queued 项
      （paused/held 不动）。
    """
    ts = now or _utcnow()
    fence: AgentMaintenanceFence | None = None
    if fence_id is not None:
        fence = await db.get(AgentMaintenanceFence, fence_id)
        if fence is None:
            raise AgentNotFoundError(f"维护 fence 不存在: {fence_id}")
        if fence.status == FENCE_STATUS_RELEASED:
            return FenceReleaseResult(fence=fence, changed=False)
    else:
        if scope_type is None or scope_id is None:
            raise ValueError("release_fence 需要 fence_id 或 scope_type+scope_id")
        _validate_scope(scope_type, scope_id)
        fence = await repo.get_active_maintenance_fence(db, scope_type, scope_id)
        if fence is None:
            return None
    if fence.scope_type not in FENCE_SCOPE_TYPES:  # pragma: no cover
        raise ValueError("未知 fence scope")
    result = await db.execute(
        update(AgentMaintenanceFence)
        .where(
            AgentMaintenanceFence.id == fence.id,
            AgentMaintenanceFence.status == FENCE_STATUS_ACTIVE,
        )
        .values(status=FENCE_STATUS_RELEASED, finished_at=ts)
        .execution_options(synchronize_session=False)
    )
    if (result.rowcount or 0) == 0:
        await db.refresh(fence)
        return FenceReleaseResult(fence=fence, changed=False)
    await db.refresh(fence)

    conditions = [AgentInbox.status.in_(queue_service.INBOX_PENDING_STATUSES)]
    if fence.scope_type == "user":
        conditions.append(AgentInbox.user_id == fence.scope_id)
    else:
        conditions.append(AgentInbox.novel_id == fence.scope_id)
    items = list(
        (
            await db.scalars(
                select(AgentInbox)
                .where(*conditions)
                .order_by(AgentInbox.position, AgentInbox.id)
            )
        ).all()
    )
    rebound: list[str] = []
    purged: list[str] = []
    affected_threads: set[tuple[str, str, str]] = set()
    affected_users: set[str] = set()
    for item in items:
        affected_users.add(item.user_id)
        affected_threads.add((item.user_id, item.novel_id, item.thread_key))
        if not await _is_target_valid_async(db, item):
            previous_status = item.status
            previous_reason = item.status_reason
            await repo.update_inbox_item(
                db,
                item.id,
                expected_status=previous_status,
                status="removed",
                status_reason=None,
                payload_json="{}",
                now=ts,
            )
            await queue_service._append_item_event(  # noqa: SLF001
                db,
                item,
                "purged_invalid_target",
                previous_status=previous_status,
                previous_reason=previous_reason,
                extra={"fence_id": fence.id, "snapshot_cleared": True},
            )
            purged.append(item.id)
            continue
        new_generation = await queue_service.current_maintenance_generation(
            db, user_id=item.user_id, novel_id=item.novel_id
        )
        if item.maintenance_generation != new_generation:
            old_generation = item.maintenance_generation
            await repo.update_inbox_item(
                db,
                item.id,
                expected_status=item.status,
                maintenance_generation=new_generation,
                now=ts,
            )
            await queue_service._append_item_event(  # noqa: SLF001
                db,
                item,
                "generation_rebound",
                previous_status=item.status,
                previous_reason=item.status_reason,
                extra={
                    "previous_generation": old_generation,
                    "fence_id": fence.id,
                },
            )
            rebound.append(item.id)
    summaries: list[QueueSummary] = []
    for user_id, novel_id, thread_key in sorted(affected_threads):
        summary = await queue_service.sync_thread_queue_state(
            db,
            user_id=user_id,
            novel_id=novel_id,
            thread_key=thread_key,
            limits=limits,
            now=ts,
        )
        summaries.append(summary)
    await _append_fence_event(
        db,
        fence,
        action="released",
        rebound_count=len(rebound),
        purged_count=len(purged),
    )

    dispatched_run_ids: list[str] = []
    if auto_dispatch:
        for user_id in sorted(affected_users):
            results = await queue_service.dispatch_available(
                db,
                user_id=user_id,
                novel_id=fence.scope_id if fence.scope_type == "book" else None,
                limits=limits,
                now=ts,
            )
            dispatched_run_ids.extend(
                r.run.id for r in results if r.run is not None
            )
    return FenceReleaseResult(
        fence=fence,
        changed=True,
        rebound_item_ids=tuple(rebound),
        purged_item_ids=tuple(purged),
        dispatched_run_ids=tuple(dispatched_run_ids),
        summaries=tuple(summaries),
    )


# ── worker 写入前复核 ───────────────────────────────────────────────


def _validation(
    *,
    ok: bool,
    reason: str | None,
    user_id: str | None,
    novel_id: str | None,
    generation: int | None,
    current_generation: int | None,
    user_fence: AgentMaintenanceFence | None = None,
    book_fence: AgentMaintenanceFence | None = None,
    run: AgentRun | None = None,
    inbox: AgentInbox | None = None,
    detail: str | None = None,
) -> WorkerCommitValidation:
    return WorkerCommitValidation(
        ok=ok,
        reason=reason,
        user_id=user_id,
        novel_id=novel_id,
        generation=generation,
        current_generation=current_generation,
        user_fence_id=user_fence.id if user_fence is not None else None,
        book_fence_id=book_fence.id if book_fence is not None else None,
        run_id=run.id if run is not None else None,
        inbox_id=inbox.id if inbox is not None else None,
        run_status=run.status if run is not None else None,
        inbox_status=inbox.status if inbox is not None else None,
        detail=detail,
    )


async def check_worker_commit(
    db: AsyncSession,
    *,
    run_id: str | None = None,
    inbox_id: str | None = None,
    run: AgentRun | None = None,
    inbox: AgentInbox | None = None,
    user_id: str | None = None,
    novel_id: str | None = None,
    generation: int | None = None,
) -> WorkerCommitValidation:
    """复核“当前无 active fence 且 generation 未前进且 run 仍活跃”。

    可传 ``run_id``/``run``（worker 常规用法）或 ``inbox_id``/``inbox``，或
    显式 ``user_id`` + ``novel_id`` + ``generation``。返回结构化结果，不抛异常。
    复核顺序：scope 归属 → active user/book fence → generation 相等 → run 活跃
    → inbox 已 consumed 且属于该 run。
    """
    run_row: AgentRun | None = run
    inbox_row: AgentInbox | None = inbox
    if run_row is None and run_id is not None:
        run_row = await repo.get_run(db, run_id)
    if inbox_row is None and inbox_id is not None:
        inbox_row = await repo.get_inbox_item(db, inbox_id)
    if run_row is None and run_id is not None:
        return _validation(
            ok=False,
            reason="run_not_found",
            user_id=user_id,
            novel_id=novel_id,
            generation=generation,
            current_generation=None,
            inbox=inbox_row,
        )
    if inbox_row is None and inbox_id is not None:
        return _validation(
            ok=False,
            reason="inbox_not_found",
            user_id=user_id,
            novel_id=novel_id,
            generation=generation,
            current_generation=None,
            run=run_row,
        )
    if run_row is not None:
        if run_id is not None and run_row.id != run_id:
            return _validation(
                ok=False,
                reason="run_mismatch",
                user_id=user_id,
                novel_id=novel_id,
                generation=generation,
                current_generation=None,
                run=run_row,
                inbox=inbox_row,
            )
        if user_id is not None and user_id != run_row.user_id:
            return _validation(
                ok=False,
                reason="scope_mismatch",
                user_id=user_id,
                novel_id=novel_id,
                generation=generation,
                current_generation=None,
                run=run_row,
                inbox=inbox_row,
            )
        if novel_id is not None and novel_id != run_row.novel_id:
            return _validation(
                ok=False,
                reason="scope_mismatch",
                user_id=user_id,
                novel_id=novel_id,
                generation=generation,
                current_generation=None,
                run=run_row,
                inbox=inbox_row,
            )
        user_id = run_row.user_id
        novel_id = run_row.novel_id
        if generation is None:
            generation = run_row.maintenance_generation
    if inbox_row is not None:
        if inbox_row.user_id != user_id and user_id is not None:
            return _validation(
                ok=False,
                reason="scope_mismatch",
                user_id=user_id,
                novel_id=novel_id,
                generation=generation,
                current_generation=None,
                run=run_row,
                inbox=inbox_row,
            )
        if inbox_row.user_id != user_id and user_id is None:
            user_id = inbox_row.user_id
        if novel_id is None:
            novel_id = inbox_row.novel_id
        if novel_id != inbox_row.novel_id:
            return _validation(
                ok=False,
                reason="scope_mismatch",
                user_id=user_id,
                novel_id=novel_id,
                generation=generation,
                current_generation=None,
                run=run_row,
                inbox=inbox_row,
            )
        if generation is None:
            generation = inbox_row.maintenance_generation
    if user_id is None or novel_id is None or generation is None:
        raise ValueError(
            "check_worker_commit 需要 run_id/inbox_id 或 user_id+novel_id+generation"
        )
    user_fence = await repo.get_active_maintenance_fence(db, "user", user_id)
    book_fence = await repo.get_active_maintenance_fence(db, "book", novel_id)
    current_generation = await queue_service.current_maintenance_generation(
        db, user_id=user_id, novel_id=novel_id
    )
    if user_fence is not None or book_fence is not None:
        return _validation(
            ok=False,
            reason="maintenance_fence_active",
            user_id=user_id,
            novel_id=novel_id,
            generation=generation,
            current_generation=current_generation,
            user_fence=user_fence,
            book_fence=book_fence,
            run=run_row,
            inbox=inbox_row,
            detail=(
                f"active fence user={user_fence.id if user_fence else None} "
                f"book={book_fence.id if book_fence else None}"
            ),
        )
    if generation != current_generation:
        return _validation(
            ok=False,
            reason="generation_stale",
            user_id=user_id,
            novel_id=novel_id,
            generation=generation,
            current_generation=current_generation,
            user_fence=user_fence,
            book_fence=book_fence,
            run=run_row,
            inbox=inbox_row,
        )
    if run_row is not None and run_row.status not in ACTIVE_RUN_STATUSES:
        return _validation(
            ok=False,
            reason="run_not_active",
            user_id=user_id,
            novel_id=novel_id,
            generation=generation,
            current_generation=current_generation,
            user_fence=user_fence,
            book_fence=book_fence,
            run=run_row,
            inbox=inbox_row,
        )
    if inbox_row is not None:
        if inbox_row.status != "consumed":
            return _validation(
                ok=False,
                reason="inbox_not_consumed",
                user_id=user_id,
                novel_id=novel_id,
                generation=generation,
                current_generation=current_generation,
                user_fence=user_fence,
                book_fence=book_fence,
                run=run_row,
                inbox=inbox_row,
            )
        if run_row is not None and inbox_row.run_id != run_row.id:
            return _validation(
                ok=False,
                reason="inbox_run_mismatch",
                user_id=user_id,
                novel_id=novel_id,
                generation=generation,
                current_generation=current_generation,
                user_fence=user_fence,
                book_fence=book_fence,
                run=run_row,
                inbox=inbox_row,
            )
    return _validation(
        ok=True,
        reason=None,
        user_id=user_id,
        novel_id=novel_id,
        generation=generation,
        current_generation=current_generation,
        user_fence=user_fence,
        book_fence=book_fence,
        run=run_row,
        inbox=inbox_row,
    )


async def validate_worker_commit(
    db: AsyncSession,
    *,
    run_id: str | None = None,
    inbox_id: str | None = None,
    run: AgentRun | None = None,
    inbox: AgentInbox | None = None,
    user_id: str | None = None,
    novel_id: str | None = None,
    generation: int | None = None,
) -> WorkerCommitValidation:
    """同 :func:`check_worker_commit`，但复核失败抛 :class:`WorkerCommitRejectedError`。

    worker 在写消息/effect/事件/审批前必须调用；失败时不得写入，必须收口 run
    （如已因 fence 取消则由 fence/清理负责）。本函数自身不写任何表。
    """
    validation = await check_worker_commit(
        db,
        run_id=run_id,
        inbox_id=inbox_id,
        run=run,
        inbox=inbox,
        user_id=user_id,
        novel_id=novel_id,
        generation=generation,
    )
    if not validation.ok:
        raise WorkerCommitRejectedError(validation)
    return validation


__all__ = [
    "EVENT_FENCE_CHANGED",
    "FENCE_KINDS",
    "FENCE_KIND_ACCOUNT_DELETE",
    "FENCE_KIND_ACCOUNT_SWITCH",
    "FENCE_KIND_ASSISTANT_MIGRATION",
    "FENCE_KIND_BACKUP_RESTORE",
    "FENCE_KIND_BOOK_DELETE",
    "FENCE_KIND_LOGOUT",
    "FENCE_STATUSES",
    "FenceAcquisition",
    "FenceReleaseResult",
    "MaintenanceFenceConflictError",
    "WorkerCommitRejectedError",
    "WorkerCommitValidation",
    "acquire_fence",
    "check_worker_commit",
    "release_fence",
    "validate_worker_commit",
]
