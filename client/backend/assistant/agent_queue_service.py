"""c-agent-runtime-sqlite 1.5：线程队列持久状态与调度原语。

职责边界（不实现 1.4 command dispatcher、worker/模型循环、1.7 interactions、
1.8 snapshot API、1.9 完整 account lifecycle）：

- ``enqueue_input_for_thread``：解析/创建 thread/session、检查 fence 与产品
  上限（队列满拒绝先于并发满）、写 inbox 快照、写 thread scope 事件，并在
  线程可调度时用同一事务调用 :func:`schedule_next_for_thread`。不写对话
  消息——用户消息由 1.4 的命令服务在入队成功后写（队列满拒绝时自然没有
  消息/run）。``prose_text`` 只存在待处理 inbox 的 ``payload_json``。
- 队列四态 ``queued/paused/held_after_restart/held_after_logout`` 与原因
  校验/迁移（复用 repository 的 ``INBOX_REASONS_BY_STATUS``）；线程摘要
  ``queue_state/queue_reason`` 是待处理队列的持久投影，状态/原因变更与
  ``thread.queue_state_changed`` scope 事件同事务。
- 运行终态收口 :func:`apply_run_outcome`：停止→paused/user_stop，失败→
  paused/run_failed，预算→paused/budget_exhausted，重启→held_after_restart，
  登出/换号→held_after_logout，正常完成仅在队列可调度（队首 pending 为
  queued）时自动下一条；并触发并发名额释放后的自动调度。
- 显式继续 :func:`continue_one` / :func:`continue_all`；活跃 run 时拒绝。
- 队列项编辑/移除、登出/换号 hold、重启 hold、账号删除清队列、清理快照。
- 账户普通 401/会话过期/配对失败没有任何写入口：**不要**为它调用这里的
  任何迁移函数（本模块不提供 401 handler，以避免误清队列）。

事务风格与 repository 一致：所有函数只 ``flush``，绝不 ``commit``；调用方
用同一个 ``AsyncSession`` 提交，多个写/事件共享同一事务。需要保证“部分
失败不留脏写”的入口内部使用 SAVEPOINT（``begin_nested``）。

集成约定（后续 1.4 / worker）：

- submit_input 命令：先处理 ``agent_commands`` 幂等，再调用
  :func:`enqueue_input_for_thread`；返回值里 ``dispatch.run`` 为已启动的
  run（可能来自更早的队首项），``dispatch.snapshot`` 是已从 inbox 清除的
  提交快照（含 prose_text）的内存副本，只能直接交给 worker，不得再落库 /
  写日志 / 写入消息或事件。
- worker 终态：统一调用 :func:`apply_run_outcome`（可传
  ``status_reason="user_stop"`` 等），由它写 run 终态事件、队列迁移与自动
  调度。若 worker 已通过 repository 改了 run 终态，也可再调用它（同终态幂等）。
- 维护 fence 模块 ``agent_fence_service`` 复用这里的
  :func:`close_active_runs` / :func:`sync_thread_queue_state` /
  :func:`dispatch_available`；队列模块不反向 import fence 模块。
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, func, insert, literal, null, select, update
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from assistant import agent_approval_service as approval_service
from assistant import agent_plan_snapshot as plan_snapshot_service
from assistant import agent_repository as repo
from assistant.agent_policy_snapshot import capture_policy_snapshot
from assistant.agent_repository import (
    ACTIVE_RUN_STATUSES,
    INBOX_PENDING_STATUSES,
    INBOX_STATUSES,
    TERMINAL_RUN_STATUSES,
    AgentConflictError,
    AgentNotFoundError,
    AgentRepositoryError,
    InboxRequestConflictError,
    QueueSummary,
    SessionUnavailableError,
    to_json_text,
    validate_inbox_state,
)
from assistant.agent_runtime_limits import (
    DEFAULT_RUNTIME_LIMITS,
    RuntimeLimits,
    budget_exhausted_message,
    queue_full_message,
)
from models.agent_runtime import (
    AgentApproval,
    AgentInbox,
    AgentMessage,
    AgentRun,
    AgentSession,
    AgentThread,
)
from models.project import Novel

# ── scope 事件类型（storage spec 规定）────────────────────────────────

EVENT_THREAD_QUEUE_STATE = "thread.queue_state_changed"
EVENT_THREAD_QUEUE_ITEM = "thread.queue_changed"
EVENT_RUN_TERMINAL = "run.terminal"
EVENT_RUN_BUDGET_EXHAUSTED = "run.budget_exhausted"
EVENT_APPROVAL_CANCELLED = "approval.cancelled"
EVENT_APPROVAL_EXPIRED = "approval.expired"

#: 队列四态（待处理）与内部终态；与 repository/model 同名。
QUEUE_PENDING_STATUSES = INBOX_PENDING_STATUSES
QUEUE_TERMINAL_STATUSES = ("consumed", "removed")
QUEUE_STATUSES = INBOX_STATUSES

#: 合法的 inbox 状态迁移表。``consumed`` 只允许从 ``queued`` 出队；
#: ``removed`` 可从任一待处理态由用户移除或清理；终态不可逆。
ALLOWED_QUEUE_TRANSITIONS: dict[str, frozenset[str]] = {
    "queued": frozenset(
        {
            "queued",
            "paused",
            "held_after_restart",
            "held_after_logout",
            "consumed",
            "removed",
        }
    ),
    "paused": frozenset(
        {
            "queued",
            "paused",
            "held_after_restart",
            "held_after_logout",
            "removed",
        }
    ),
    "held_after_restart": frozenset(
        {
            "queued",
            "paused",
            "held_after_restart",
            "held_after_logout",
            "removed",
        }
    ),
    "held_after_logout": frozenset(
        {
            "queued",
            "paused",
            "held_after_restart",
            "held_after_logout",
            "removed",
        }
    ),
    "consumed": frozenset(),
    "removed": frozenset(),
}

#: 排队等待原因 → 对应“每用户/每书并发满”的等待来源（供事件携带 limit）。
CONCURRENCY_WAIT_REASONS = ("thread_busy", "concurrency_wait")


# ── 异常 ────────────────────────────────────────────────────────────


class QueueServiceError(AgentRepositoryError):
    """队列服务基础异常（非冲突类的业务拒绝）。"""


class QueueLimitExceededError(AgentConflictError):
    """线程待处理队列已满（默认 10）：拒绝提交、不建项/消息/run。"""

    code = "queue_full"

    def __init__(self, *, queue_limit: int, queue_depth: int | None = None) -> None:
        self.queue_limit = queue_limit
        self.queue_depth = queue_depth
        super().__init__(queue_full_message(queue_limit))


class QueueMaintenanceBlockedError(AgentConflictError):
    """user/book 维护 fence active，阻止新提交/新 run。"""

    code = "maintenance_fence_active"

    def __init__(
        self,
        *,
        scope_type: str,
        scope_id: str,
        fence_id: str | None = None,
        kind: str | None = None,
        generation: int | None = None,
    ) -> None:
        self.scope_type = scope_type
        self.scope_id = scope_id
        self.fence_id = fence_id
        self.kind = kind
        self.generation = generation
        detail = f"（{scope_type}/{scope_id}"
        if kind:
            detail += f"，{kind}"
        if generation is not None:
            detail += f"，generation {generation}"
        detail += "）"
        super().__init__(f"当前有维护操作正在进行，暂不能提交或启动助手任务{detail}。")


class QueueActiveRunError(AgentConflictError):
    """线程已有活跃 run，显式继续命令被拒绝。"""

    code = "active_run"

    def __init__(self, *, thread_key: str, run_id: str) -> None:
        self.thread_key = thread_key
        self.run_id = run_id
        super().__init__(
            "这个对话正在运行助手任务，暂时不能继续队列。请等它结束或先停止当前任务。"
        )


class QueueItemStateError(AgentConflictError):
    """inbox 项当前状态不允许该操作（如编辑/移除已消耗项）。"""

    code = "inbox_state"


class QueueTransitionError(AgentConflictError):
    """inbox 状态迁移不在合法矩阵内。"""

    code = "invalid_queue_transition"


class QueueBusyError(AgentConflictError):
    """SQLite 写事务竞争（database is locked/busy snapshot），可安全重试。"""

    code = "queue_busy"

    def __init__(self) -> None:
        super().__init__("队列正在被其它操作更新，请稍后重试。")


# ── 返回结构 ────────────────────────────────────────────────────────


@dataclass(frozen=True)
class DispatchResult:
    """一次 ``schedule_next_for_thread`` 的结果。

    ``snapshot`` 仅存在于内存（已出队 inbox 的 payload 内存副本），调用方
    不得写日志/事件/消息/其他表。
    """

    outcome: str
    thread_key: str
    run: AgentRun | None = None
    item: AgentInbox | None = None
    snapshot: dict[str, Any] | None = None
    summary: QueueSummary | None = None
    current_generation: int | None = None
    purged_item_ids: tuple[str, ...] = ()
    blocking_scope: str | None = None

    @property
    def dispatched(self) -> bool:
        return self.run is not None


@dataclass(frozen=True)
class EnqueueResult:
    item: AgentInbox
    created: bool
    queue_limit: int
    summary: QueueSummary
    dispatch: DispatchResult | None = None

    @property
    def run(self) -> AgentRun | None:
        return self.dispatch.run if self.dispatch is not None else None


@dataclass(frozen=True)
class QueueWaitDetail:
    """提交收据上的排队等待来源（只由服务端当次事务内计数推导）。

    ``wait_reason`` 只会有 ``thread_busy`` / ``concurrency_wait``；只有后者
    才可能有 ``wait_scope``。暂停/held/普通 queued 不携带此结构的任何 scope。
    """

    wait_reason: str | None = None
    wait_scope: str | None = None
    active_user_runs: int | None = None
    active_book_runs: int | None = None


@dataclass(frozen=True)
class ContinueResult:
    kind: str
    released_item_ids: tuple[str, ...]
    summary: QueueSummary
    dispatch: DispatchResult | None = None


@dataclass(frozen=True)
class QueueTransitionResult:
    changed_item_ids: tuple[str, ...]
    summary: QueueSummary


@dataclass(frozen=True)
class InboxItemResult:
    item: AgentInbox
    summary: QueueSummary
    changed: bool


@dataclass(frozen=True)
class RunOutcomeResult:
    run: AgentRun
    already_terminal: bool
    transitioned_item_ids: tuple[str, ...]
    summary: QueueSummary | None
    dispatched_runs: tuple[AgentRun, ...]
    effective_status_reason: str | None


@dataclass(frozen=True)
class ClosedRunsResult:
    run_ids: tuple[str, ...]
    approval_ids: tuple[str, ...]


@dataclass(frozen=True)
class QueueHoldResult:
    changed_item_ids: tuple[str, ...]
    cancelled_run_ids: tuple[str, ...]
    cancelled_approval_ids: tuple[str, ...]
    thread_keys: tuple[tuple[str, str, str], ...]
    summaries: tuple[QueueSummary, ...] = ()


@dataclass(frozen=True)
class QueueClearResult:
    cleared_item_ids: tuple[str, ...]
    cancelled_run_ids: tuple[str, ...]
    cancelled_approval_ids: tuple[str, ...]
    deleted_inbox_count: int
    summaries: tuple[QueueSummary, ...] = ()


# ── 小工具 ──────────────────────────────────────────────────────────


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _new_id() -> str:
    return str(uuid.uuid4())


def _lit(value: Any) -> Any:
    return null() if value is None else literal(value)


def _limits(limits: RuntimeLimits | None) -> RuntimeLimits:
    return DEFAULT_RUNTIME_LIMITS if limits is None else limits


def _decode_snapshot(text: str | None) -> dict[str, Any] | None:
    if not text:
        return {}
    try:
        parsed = json.loads(text)
    except (TypeError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _normalize_snapshot(payload_json: Any) -> dict[str, Any]:
    """提交快照必须是 JSON 对象；不校验/不记录本地未保存字段值（由调用方契约保证）。"""
    if payload_json is None:
        return {}
    if isinstance(payload_json, Mapping):
        return dict(payload_json)
    if isinstance(payload_json, str):
        parsed = _decode_snapshot(payload_json)
        if parsed is not None:
            return parsed
    raise ValueError("提交快照必须是 JSON 对象")


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _validate_transition(from_status: str, to_status: str, to_reason: str | None) -> None:
    if from_status not in QUEUE_STATUSES or to_status not in QUEUE_STATUSES:
        raise ValueError(f"未知 inbox 状态: {from_status!r} → {to_status!r}")
    validate_inbox_state(to_status, to_reason)
    if to_status not in ALLOWED_QUEUE_TRANSITIONS[from_status]:
        raise QueueTransitionError(
            f"不允许的队列状态迁移: {from_status} → {to_status}"
        )


async def _raise_if_novel_unavailable(
    db: AsyncSession, *, user_id: str, novel_id: str
) -> None:
    """删书后的旧窗口迟到队列提交不得复活书级助手行。

    书删除是软删（``Novel.status='deleted'``，行保留）；正常测试夹具不建
    ``novels`` 行，故只有书存在时才校验归属/软删状态。已删书的 enqueue 被
    拒绝且不建 thread/session/inbox；线程/当前会话不存在的既有路径也会在
    后续校验中拒绝。
    """
    novel = await db.get(Novel, novel_id)
    if novel is None:
        return
    if novel.user_id != user_id or novel.status == "deleted":
        raise AgentNotFoundError(f"书籍不存在或已删除: {novel_id}")


async def _blocking_fence(
    db: AsyncSession, *, user_id: str, novel_id: str
) -> Any:
    fence = await repo.get_active_maintenance_fence(db, "user", user_id)
    if fence is not None:
        return fence
    return await repo.get_active_maintenance_fence(db, "book", novel_id)


async def _raise_if_maintenance_blocked(
    db: AsyncSession, *, user_id: str, novel_id: str
) -> None:
    fence = await _blocking_fence(db, user_id=user_id, novel_id=novel_id)
    if fence is not None:
        raise QueueMaintenanceBlockedError(
            scope_type=fence.scope_type,
            scope_id=fence.scope_id,
            fence_id=fence.id,
            kind=fence.kind,
            generation=fence.generation,
        )


async def current_maintenance_generation(
    db: AsyncSession, *, user_id: str, novel_id: str
) -> int:
    """run/inbox 持有的单一 generation 对 (user, book) 两个 scope 取最大值。

    fence 取得时使用全局单调 generation（见 ``agent_fence_service``），故
    ``max(user_latest, book_latest)`` 对同线程是严格单调的：任意适用 scope
    取得新 fence 后该值必然前进，旧 run/inbox 的 generation 不可能碰巧相等。
    """
    user_gen = await repo.latest_maintenance_generation(db, "user", user_id)
    book_gen = await repo.latest_maintenance_generation(db, "book", novel_id)
    return max(user_gen, book_gen)


def _queue_item_event_payload(
    item: AgentInbox,
    *,
    action: str,
    previous_status: str | None = None,
    previous_reason: str | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """只带队列元数据，绝不带 ``payload_json`` / prose_text。"""
    payload: dict[str, Any] = {
        "action": action,
        "inbox_id": item.id,
        "session_id": item.session_id,
        "position": item.position,
        "status": item.status,
        "status_reason": item.status_reason,
        "run_id": item.run_id,
        "maintenance_generation": item.maintenance_generation,
    }
    if previous_status is not None:
        payload["previous_status"] = previous_status
    if previous_reason is not None:
        payload["previous_reason"] = previous_reason
    if extra:
        payload.update(extra)
    return payload


def _summary_event_payload(
    summary: QueueSummary,
    *,
    limits: RuntimeLimits,
    generation: int,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "queue_state": summary.queue_state,
        "queue_reason": summary.queue_reason,
        "pending_count": summary.pending_count,
        "counts": {
            "queued": summary.queued_count,
            "paused": summary.paused_count,
            "held_after_restart": summary.held_after_restart_count,
            "held_after_logout": summary.held_after_logout_count,
        },
        "active_run_id": summary.active_run_id,
        "next_position": summary.next_position,
        "queue_limit": limits.max_pending_items_per_thread,
        "user_limit": limits.max_active_runs_per_user,
        "book_limit": limits.max_active_runs_per_book,
        "run_token_budget": limits.run_token_budget,
        "run_cost_budget": limits.run_cost_budget,
        "maintenance_generation": generation,
    }
    if summary.queue_reason in ("thread_busy", "concurrency_wait"):
        payload["wait_reason"] = summary.queue_reason
        if summary.queue_reason == "concurrency_wait":
            payload["limit_kind"] = "book_or_user"
            payload["limit_value"] = min(
                limits.max_active_runs_per_user, limits.max_active_runs_per_book
            )
    return payload


async def _append_item_event(
    db: AsyncSession,
    item: AgentInbox,
    action: str,
    *,
    previous_status: str | None = None,
    previous_reason: str | None = None,
    extra: dict[str, Any] | None = None,
) -> None:
    await repo.append_thread_scope_event(
        db,
        novel_id=item.novel_id,
        thread_key=item.thread_key,
        event_type=EVENT_THREAD_QUEUE_ITEM,
        payload_json=_queue_item_event_payload(
            item,
            action=action,
            previous_status=previous_status,
            previous_reason=previous_reason,
            extra=extra,
        ),
    )


async def _append_state_event(
    db: AsyncSession,
    *,
    user_id: str,
    novel_id: str,
    thread_key: str,
    summary: QueueSummary,
    limits: RuntimeLimits,
) -> None:
    generation = await current_maintenance_generation(
        db, user_id=user_id, novel_id=novel_id
    )
    await repo.append_thread_scope_event(
        db,
        novel_id=novel_id,
        thread_key=thread_key,
        event_type=EVENT_THREAD_QUEUE_STATE,
        payload_json=_summary_event_payload(
            summary, limits=limits, generation=generation
        ),
    )


async def _append_event_safe(
    db: AsyncSession,
    *,
    session_id: str,
    user_id: str | None,
    event_type: str,
    payload: dict[str, Any],
    run_id: str | None = None,
) -> None:
    try:
        await repo.append_event(
            db,
            session_id,
            event_type=event_type,
            payload_json=payload,
            run_id=run_id,
            user_id=user_id,
        )
    except SessionUnavailableError:
        # 会话已被清空/删除（例如删书清理并发收口）：不因事件写入阻塞 run 收口。
        pass


# ── 线程队列摘要同步 ────────────────────────────────────────────────


def _concurrency_wait_scope(
    stats: repo.ConcurrencyStats, limits: RuntimeLimits
) -> str | None:
    """返回并发等待的确定来源；两者同时满时固定为 ``user``。

    优先级与既有 ``concurrency_wait_message`` 的默认分支一致（非 book 即
    user 文案），也先检查用户级名额（更外层的产品并发上限）。因此两个名额
    同时满时不会在两个固定文案之间随机漂移。已有事件 payload 的
    ``limit_kind="book_or_user"`` / ``limit_value=min(...)`` 约定保持不变；
    提交收据另带明确的 ``wait_scope``。
    """
    if stats.user_active_runs >= limits.max_active_runs_per_user:
        return "user"
    if stats.book_active_runs >= limits.max_active_runs_per_book:
        return "book"
    return None


async def _compute_queued_wait_reason(
    db: AsyncSession,
    *,
    user_id: str,
    novel_id: str,
    active_run: AgentRun | None,
    limits: RuntimeLimits,
) -> str | None:
    if active_run is not None:
        return "thread_busy"
    stats = await repo.concurrency_stats(db, user_id=user_id, novel_id=novel_id)
    if _concurrency_wait_scope(stats, limits) is not None:
        return "concurrency_wait"
    return None


async def describe_queued_wait(
    db: AsyncSession,
    *,
    user_id: str,
    novel_id: str,
    wait_reason: str | None,
    limits: RuntimeLimits,
) -> QueueWaitDetail:
    """在调用方同一事务内补充 submit_input 收据的等待范围与实际并发计数。

    - ``thread_busy`` 是线程级活跃 run 的等待，不是产品名额，故不带 scope；
    - ``concurrency_wait`` 读取当前 user/book 活跃 run 计数，明确用户/书名额
      谁满；两者同时满按 :func:`_concurrency_wait_scope` 的固定 ``user``；
    - 其它（paused/held/普通 queued 无等待原因）返回空，绝不伪造 scope。
    """
    if wait_reason == "thread_busy":
        return QueueWaitDetail(wait_reason="thread_busy")
    if wait_reason != "concurrency_wait":
        return QueueWaitDetail()
    stats = await repo.concurrency_stats(db, user_id=user_id, novel_id=novel_id)
    return QueueWaitDetail(
        wait_reason="concurrency_wait",
        wait_scope=_concurrency_wait_scope(stats, limits),
        active_user_runs=stats.user_active_runs,
        active_book_runs=stats.book_active_runs,
    )


async def sync_thread_queue_state(
    db: AsyncSession,
    *,
    user_id: str,
    novel_id: str,
    thread_key: str,
    limits: RuntimeLimits | None = None,
    now: datetime | None = None,
) -> QueueSummary:
    """重算线程队列持久摘要/queued 等待原因并写 scope 事件（同事务）。

    投影规则：有任何 paused → paused（原因取首个 paused）；否则 held_after_restart
    → held_after_restart/app_restart；否则 held_after_logout；否则 queued，
    原因按活跃 run（thread_busy）/并发名额满（concurrency_wait）/无。
    没有待处理项时摘要为 queued/None（暂停态随队项清空而清除）。只有摘要
    状态或原因确实变化才追加 ``thread.queue_state_changed``（幂等重放不重复）。
    """
    runtime_limits = _limits(limits)
    ts = now or _utcnow()
    thread = await repo.get_thread(db, user_id, novel_id, thread_key)
    if thread is None:
        raise AgentNotFoundError(f"线程不存在: {user_id}/{novel_id}/{thread_key}")
    pending = await repo.list_inbox_items(
        db, user_id=user_id, novel_id=novel_id, thread_key=thread_key
    )
    active_run = await repo.get_active_run(db, user_id, novel_id, thread_key)
    desired_queued_reason = await _compute_queued_wait_reason(
        db,
        user_id=user_id,
        novel_id=novel_id,
        active_run=active_run,
        limits=runtime_limits,
    )
    for item in pending:
        if item.status != "queued":
            continue
        if item.status_reason == desired_queued_reason:
            continue
        previous_reason = item.status_reason
        await repo.update_inbox_item(
            db,
            item.id,
            expected_status="queued",
            status="queued",
            status_reason=desired_queued_reason,
            now=ts,
        )
        await _append_item_event(
            db,
            item,
            "reason_changed",
            previous_status="queued",
            previous_reason=previous_reason,
            extra={
                "user_limit": runtime_limits.max_active_runs_per_user,
                "book_limit": runtime_limits.max_active_runs_per_book,
            },
        )
    # pending 对象已随更新刷新；按四态优先级投影线程摘要。
    paused = next((i for i in pending if i.status == "paused"), None)
    held_restart = next(
        (i for i in pending if i.status == "held_after_restart"), None
    )
    held_logout = next((i for i in pending if i.status == "held_after_logout"), None)
    queued = [i for i in pending if i.status == "queued"]
    if paused is not None:
        target_state = "paused"
        target_reason = paused.status_reason
    elif held_restart is not None:
        target_state = "held_after_restart"
        target_reason = held_restart.status_reason
    elif held_logout is not None:
        target_state = "held_after_logout"
        target_reason = held_logout.status_reason
    else:
        target_state = "queued"
        target_reason = queued[0].status_reason if queued else None
    summary = await repo.thread_queue_summary(
        db, user_id=user_id, novel_id=novel_id, thread_key=thread_key
    )
    if summary is None:  # pragma: no cover - thread 已确认存在
        raise AgentNotFoundError(f"线程不存在: {user_id}/{novel_id}/{thread_key}")
    if (
        summary.queue_state != target_state
        or summary.queue_reason != target_reason
    ):
        await repo.set_thread_queue_summary(
            db,
            user_id=user_id,
            novel_id=novel_id,
            thread_key=thread_key,
            queue_state=target_state,
            queue_reason=target_reason,
            now=ts,
        )
        summary = await repo.thread_queue_summary(
            db, user_id=user_id, novel_id=novel_id, thread_key=thread_key
        )
        if summary is None:  # pragma: no cover
            raise AgentNotFoundError("线程队列摘要写入后无法回读")
        await _append_state_event(
            db,
            user_id=user_id,
            novel_id=novel_id,
            thread_key=thread_key,
            summary=summary,
            limits=runtime_limits,
        )
    return summary


async def refresh_thread_queue_summary(
    db: AsyncSession,
    *,
    user_id: str,
    novel_id: str,
    thread_key: str,
    limits: RuntimeLimits | None = None,
    now: datetime | None = None,
) -> QueueSummary:
    """``sync_thread_queue_state`` 的别名（供调用方按语义挑选命名）。"""
    return await sync_thread_queue_state(
        db,
        user_id=user_id,
        novel_id=novel_id,
        thread_key=thread_key,
        limits=limits,
        now=now,
    )


# ── 入队（原子队列满判断 + 快照）────────────────────────────────────


async def _resolve_enqueue_session(
    db: AsyncSession,
    *,
    thread: AgentThread,
    session_id: str | None,
    user_id: str,
    novel_id: str,
    thread_key: str,
    now: datetime,
) -> AgentSession:
    if session_id is not None:
        session = await db.get(AgentSession, session_id)
        if (
            session is None
            or session.user_id != user_id
            or session.novel_id != novel_id
            or session.thread_key != thread_key
        ):
            raise SessionUnavailableError(
                f"会话不存在或不属于该线程: {session_id}"
            )
        if session.cleared_at is not None:
            raise SessionUnavailableError(f"会话已清空: {session_id}")
        if thread.current_session_id is None:
            await repo.switch_current_session(
                db,
                user_id=user_id,
                novel_id=novel_id,
                thread_key=thread_key,
                session_id=session_id,
                expected_current_session_id=None,
                now=now,
            )
        elif thread.current_session_id != session_id:
            raise SessionUnavailableError(
                "只能向线程当前会话提交；历史会话只读，请先显式继续该对话。"
            )
        return session
    current = await repo.resolve_current_session(db, user_id, novel_id, thread_key)
    if current is not None:
        return current
    return await repo.create_session(
        db,
        user_id=user_id,
        novel_id=novel_id,
        thread_key=thread_key,
        make_current=True,
        now=now,
    )


async def _insert_inbox_item_with_limit(
    db: AsyncSession,
    *,
    user_id: str,
    novel_id: str,
    thread_key: str,
    session_id: str,
    request_id: str,
    payload: dict[str, Any],
    status: str,
    status_reason: str | None,
    maintenance_generation: int,
    queue_limit: int,
    now: datetime,
) -> AgentInbox:
    """单条 INSERT ... SELECT 原子检查线程四态深度 < queue_limit 并入队。"""
    row_id = _new_id()
    pending_count = (
        select(func.count())
        .select_from(AgentInbox)
        .where(
            AgentInbox.user_id == user_id,
            AgentInbox.novel_id == novel_id,
            AgentInbox.thread_key == thread_key,
            AgentInbox.status.in_(INBOX_PENDING_STATUSES),
        )
        .scalar_subquery()
    )
    position_expr = (
        select(func.coalesce(func.max(AgentInbox.position), 0) + 1)
        .where(
            AgentInbox.user_id == user_id,
            AgentInbox.novel_id == novel_id,
            AgentInbox.thread_key == thread_key,
        )
        .scalar_subquery()
    )
    select_stmt = (
        select(
            literal(row_id),
            literal(user_id),
            literal(novel_id),
            literal(thread_key),
            AgentSession.id,
            literal(request_id),
            literal(to_json_text(payload)),
            literal(status),
            _lit(status_reason),
            position_expr,
            _lit(None),
            literal(maintenance_generation),
            literal(now),
            literal(now),
            _lit(None),
        )
        .select_from(AgentSession)
        .where(
            AgentSession.id == session_id,
            AgentSession.user_id == user_id,
            AgentSession.novel_id == novel_id,
            AgentSession.thread_key == thread_key,
            AgentSession.cleared_at.is_(None),
            pending_count < queue_limit,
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
            result = await db.execute(
                insert(AgentInbox).from_select(columns, select_stmt)
            )
    except IntegrityError as exc:
        existing = await repo.get_inbox_by_request_id(db, request_id)
        if existing is not None:
            raise InboxRequestConflictError(
                f"request_id 已存在: {request_id} (inbox {existing.id})"
            ) from exc
        raise
    except OperationalError as exc:
        if "locked" in str(exc).lower() or "busy" in str(exc).lower():
            raise QueueBusyError() from exc
        raise
    if (result.rowcount or 0) == 0:
        session = await db.get(AgentSession, session_id)
        if (
            session is None
            or session.user_id != user_id
            or session.novel_id != novel_id
            or session.thread_key != thread_key
            or session.cleared_at is not None
        ):
            raise SessionUnavailableError(
                f"会话不存在/已清空/不属于该线程: {session_id}"
            )
        depth = await repo.queue_depth(
            db, user_id=user_id, novel_id=novel_id, thread_key=thread_key
        )
        if depth >= queue_limit:
            raise QueueLimitExceededError(queue_limit=queue_limit, queue_depth=depth)
        raise AgentRepositoryError("inbox 入队条件不满足（会话/队列上限原子检查失败）")
    row = await db.get(AgentInbox, row_id)
    if row is None:  # pragma: no cover
        raise AgentRepositoryError("inbox 写入后无法回读")
    return row


async def _replay_enqueue(
    db: AsyncSession,
    *,
    existing: AgentInbox,
    user_id: str,
    novel_id: str,
    thread_key: str,
    session_id: str | None,
    payload: dict[str, Any],
    limits: RuntimeLimits,
) -> EnqueueResult:
    if (
        existing.user_id != user_id
        or existing.novel_id != novel_id
        or existing.thread_key != thread_key
        or (session_id is not None and existing.session_id != session_id)
    ):
        raise InboxRequestConflictError(
            f"request_id 已属于其它提交或线程: {existing.request_id}"
        )
    # 待处理项的提交快照仍在库里，可以严格比较载荷；一旦出队/移除，payload
    # 已按边界清除，此时只能按 request_id 归属判断幂等（命令层 idempotency 还会
    # 通过 agent_commands 校验载荷）。不能因快照被清空而把成功提交重放判冲突。
    if existing.status in INBOX_PENDING_STATUSES:
        existing_payload = _decode_snapshot(existing.payload_json)
        if existing_payload is None or _canonical(existing_payload) != _canonical(payload):
            raise InboxRequestConflictError(
                f"request_id 重放载荷不一致: {existing.request_id}"
            )
    summary = await repo.thread_queue_summary(
        db, user_id=user_id, novel_id=novel_id, thread_key=thread_key
    )
    if summary is None:
        raise AgentNotFoundError(f"线程不存在: {user_id}/{novel_id}/{thread_key}")
    return EnqueueResult(
        item=existing,
        created=False,
        queue_limit=limits.max_pending_items_per_thread,
        summary=summary,
        dispatch=None,
    )


async def _enqueue_item_state_for_thread(
    db: AsyncSession,
    *,
    thread: AgentThread,
    user_id: str,
    novel_id: str,
    thread_key: str,
    limits: RuntimeLimits,
) -> tuple[str, str | None, int]:
    """计算新待处理项继承的状态/原因与当前 generation（只读）。"""
    if thread.queue_state in (
        "paused",
        "held_after_restart",
        "held_after_logout",
    ):
        item_status = thread.queue_state
        item_reason = thread.queue_reason
        validate_inbox_state(item_status, item_reason)
    else:
        item_status = "queued"
        active_run = await repo.get_active_run(db, user_id, novel_id, thread_key)
        item_reason = await _compute_queued_wait_reason(
            db,
            user_id=user_id,
            novel_id=novel_id,
            active_run=active_run,
            limits=limits,
        )
    generation = await current_maintenance_generation(
        db, user_id=user_id, novel_id=novel_id
    )
    return item_status, item_reason, generation


async def _finish_enqueue(
    db: AsyncSession,
    *,
    item: AgentInbox,
    user_id: str,
    novel_id: str,
    thread_key: str,
    limits: RuntimeLimits,
    now: datetime,
    auto_schedule: bool,
) -> EnqueueResult:
    await _append_item_event(db, item, "enqueued")
    summary = await sync_thread_queue_state(
        db,
        user_id=user_id,
        novel_id=novel_id,
        thread_key=thread_key,
        limits=limits,
        now=now,
    )
    dispatch: DispatchResult | None = None
    if auto_schedule and summary.queue_state == "queued":
        dispatch = await schedule_next_for_thread(
            db,
            user_id=user_id,
            novel_id=novel_id,
            thread_key=thread_key,
            limits=limits,
            now=now,
        )
        if dispatch.summary is not None:
            summary = dispatch.summary
    return EnqueueResult(
        item=item,
        created=True,
        queue_limit=limits.max_pending_items_per_thread,
        summary=summary,
        dispatch=dispatch,
    )


async def enqueue_input_for_thread(
    db: AsyncSession,
    *,
    user_id: str,
    novel_id: str,
    thread_key: str,
    request_id: str,
    payload_json: Any = None,
    session_id: str | None = None,
    limits: RuntimeLimits | None = None,
    now: datetime | None = None,
    auto_schedule: bool = True,
) -> EnqueueResult:
    """提交一条助手输入到线程持久队列。

    - 解析/创建 thread/session（优先显式 session，否则当前会话；无线程/会话
      时新建并设为当前）。
    - 队列深度先于并发满判断：四态待处理项 ≥ 产品上限时抛
      :class:`QueueLimitExceededError`（不建 inbox/消息/run，原队列不变）；
      函数自身用 SAVEPOINT 保证失败不留部分写。
    - 继承线程当前 paused/held 状态与原因；queued 时按是否有活跃 run / 并发
      名额满填 ``thread_busy`` / ``concurrency_wait``。
    - 写 inbox（``payload_json`` 是提交快照，``prose_text`` 只在此处）与
      thread scope 事件；不写 ``agent_messages``，不写任何含 payload 的事件。
    - ``auto_schedule=True`` 且线程摘要为可调度 queued 时，同一事务调用
      :func:`schedule_next_for_thread`（可能启动更早的队首项）。
    - 同一 ``request_id`` 同载荷重放幂等返回原项（不重复追加事件）；不同
      用户/线程/载荷抛 :class:`InboxRequestConflictError`。
    """
    runtime_limits = _limits(limits)
    ts = now or _utcnow()
    payload = _normalize_snapshot(payload_json)

    await _raise_if_novel_unavailable(db, user_id=user_id, novel_id=novel_id)

    existing = await repo.get_inbox_by_request_id(db, request_id)
    if existing is not None:
        return await _replay_enqueue(
            db,
            existing=existing,
            user_id=user_id,
            novel_id=novel_id,
            thread_key=thread_key,
            session_id=session_id,
            payload=payload,
            limits=runtime_limits,
        )

    if not isinstance(request_id, str) or not request_id or len(request_id) > 64:
        raise ValueError("request_id 必须是 1..64 字符串")
    await _raise_if_maintenance_blocked(db, user_id=user_id, novel_id=novel_id)

    thread = await repo.get_thread(db, user_id, novel_id, thread_key)
    if thread is not None:
        depth = await repo.queue_depth(
            db, user_id=user_id, novel_id=novel_id, thread_key=thread_key
        )
        if depth >= runtime_limits.max_pending_items_per_thread:
            raise QueueLimitExceededError(
                queue_limit=runtime_limits.max_pending_items_per_thread,
                queue_depth=depth,
            )

    # 先在不建 SAVEPOINT 的情况下完成"已有线程/会话"路径的全部只读校验：
    # 这样随后的第一条 INSERT ... SELECT 在一个新 SQLite 事务里拿写锁并读到
    # 并发提交后的真实队列深度（若先把 SELECT 放进 SAVEPOINT，快照会陈旧，
    # 并发满队时 SQLite 返回 database is locked 而不是可读的 queue_full）。
    session: AgentSession | None = None
    needs_setup = thread is None
    if thread is not None:
        if session_id is not None:
            session = await db.get(AgentSession, session_id)
            if (
                session is None
                or session.user_id != user_id
                or session.novel_id != novel_id
                or session.thread_key != thread_key
            ):
                raise SessionUnavailableError(
                    f"会话不存在或不属于该线程: {session_id}"
                )
            if session.cleared_at is not None:
                raise SessionUnavailableError(f"会话已清空: {session_id}")
            if thread.current_session_id is None:
                needs_setup = True  # 需要把该会话设为当前（写入）
            elif thread.current_session_id != session_id:
                raise SessionUnavailableError(
                    "只能向线程当前会话提交；历史会话只读，请先显式继续该对话。"
                )
        else:
            session = await repo.resolve_current_session(
                db, user_id, novel_id, thread_key
            )
            if session is None:
                needs_setup = True  # 无线程当前会话：新建并设为当前（写入）

    if not needs_setup:
        # 快路径：已有线程 + 已解析当前会话，无写前置；INSERT 为 SAVEPOINT 内
        # 第一条语句，原子检查队列深度/会话有效性与并发提交一致。
        assert thread is not None and session is not None
        item_status, item_reason, generation = await _enqueue_item_state_for_thread(
            db,
            thread=thread,
            user_id=user_id,
            novel_id=novel_id,
            thread_key=thread_key,
            limits=runtime_limits,
        )
        async with db.begin_nested():
            item = await _insert_inbox_item_with_limit(
                db,
                user_id=user_id,
                novel_id=novel_id,
                thread_key=thread_key,
                session_id=session.id,
                request_id=request_id,
                payload=payload,
                status=item_status,
                status_reason=item_reason,
                maintenance_generation=generation,
                queue_limit=runtime_limits.max_pending_items_per_thread,
                now=ts,
            )
            return await _finish_enqueue(
                db,
                item=item,
                user_id=user_id,
                novel_id=novel_id,
                thread_key=thread_key,
                limits=runtime_limits,
                now=ts,
                auto_schedule=auto_schedule,
            )

    async with db.begin_nested():
        thread = await repo.get_or_create_thread(db, user_id, novel_id, thread_key)
        session = await _resolve_enqueue_session(
            db,
            thread=thread,
            session_id=session_id,
            user_id=user_id,
            novel_id=novel_id,
            thread_key=thread_key,
            now=ts,
        )
        # create_session(make_current)/switch_current_session 会对 thread 执行
        # expire（随后不能隐式 lazy load）；显式 refresh 后再读取队列摘要。
        await db.refresh(thread)
        item_status, item_reason, generation = await _enqueue_item_state_for_thread(
            db,
            thread=thread,
            user_id=user_id,
            novel_id=novel_id,
            thread_key=thread_key,
            limits=runtime_limits,
        )
        item = await _insert_inbox_item_with_limit(
            db,
            user_id=user_id,
            novel_id=novel_id,
            thread_key=thread_key,
            session_id=session.id,
            request_id=request_id,
            payload=payload,
            status=item_status,
            status_reason=item_reason,
            maintenance_generation=generation,
            queue_limit=runtime_limits.max_pending_items_per_thread,
            now=ts,
        )
        return await _finish_enqueue(
            db,
            item=item,
            user_id=user_id,
            novel_id=novel_id,
            thread_key=thread_key,
            limits=runtime_limits,
            now=ts,
            auto_schedule=auto_schedule,
        )


# ── 调度：只取队首 queued 一条 ─────────────────────────────────────


async def _item_target_valid(db: AsyncSession, item: AgentInbox) -> bool:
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


async def _purge_invalid_queued_item(
    db: AsyncSession, item: AgentInbox, *, now: datetime
) -> None:
    previous_status = item.status
    await repo.update_inbox_item(
        db,
        item.id,
        expected_status="queued",
        status="removed",
        status_reason=None,
        payload_json="{}",
        now=now,
    )
    await _append_item_event(
        db,
        item,
        "purged_invalid_target",
        previous_status=previous_status,
        previous_reason=item.status_reason,
    )


async def schedule_next_for_thread(
    db: AsyncSession,
    *,
    user_id: str,
    novel_id: str,
    thread_key: str,
    limits: RuntimeLimits | None = None,
    now: datetime | None = None,
) -> DispatchResult:
    """在线程内按 position 取最早一项：仅当它是 ``queued`` 且各项校验通过才建 run。

    同一事务写：inbox ``consumed``（payload 清空）→ run（复用 inbox 的 generation）。
    校验：无活跃 run、队首是 queued、无 user/book active fence、generation 与当前
    相等、显式 session 归属有效、每用户/每书并发名额可用。并发满保持 queued 并
    写 concurrency_wait；generation/fence 不满足不建 run（不改状态）。
    返回的 ``snapshot`` 是已清空 inbox payload 的内存副本。
    """
    runtime_limits = _limits(limits)
    ts = now or _utcnow()
    thread = await repo.get_thread(db, user_id, novel_id, thread_key)
    if thread is None:
        return DispatchResult(outcome="no_thread", thread_key=thread_key)
    active_run = await repo.get_active_run(db, user_id, novel_id, thread_key)
    if active_run is not None:
        summary = await sync_thread_queue_state(
            db,
            user_id=user_id,
            novel_id=novel_id,
            thread_key=thread_key,
            limits=runtime_limits,
            now=ts,
        )
        return DispatchResult(
            outcome="blocked_active_run",
            thread_key=thread_key,
            summary=summary,
            current_generation=await current_maintenance_generation(
                db, user_id=user_id, novel_id=novel_id
            ),
        )
    fence = await _blocking_fence(db, user_id=user_id, novel_id=novel_id)
    if fence is not None:
        summary = await sync_thread_queue_state(
            db,
            user_id=user_id,
            novel_id=novel_id,
            thread_key=thread_key,
            limits=runtime_limits,
            now=ts,
        )
        return DispatchResult(
            outcome="fence_active",
            thread_key=thread_key,
            summary=summary,
            current_generation=await current_maintenance_generation(
                db, user_id=user_id, novel_id=novel_id
            ),
            blocking_scope=fence.scope_type,
        )
    pending = await repo.list_inbox_items(
        db, user_id=user_id, novel_id=novel_id, thread_key=thread_key
    )
    generation = await current_maintenance_generation(
        db, user_id=user_id, novel_id=novel_id
    )
    if not pending:
        summary = await sync_thread_queue_state(
            db,
            user_id=user_id,
            novel_id=novel_id,
            thread_key=thread_key,
            limits=runtime_limits,
            now=ts,
        )
        return DispatchResult(
            outcome="empty",
            thread_key=thread_key,
            summary=summary,
            current_generation=generation,
        )
    purged: list[str] = []
    candidate = pending[0]
    while True:
        if candidate.status != "queued":
            summary = await sync_thread_queue_state(
                db,
                user_id=user_id,
                novel_id=novel_id,
                thread_key=thread_key,
                limits=runtime_limits,
                now=ts,
            )
            return DispatchResult(
                outcome="blocked_queue_state",
                thread_key=thread_key,
                item=candidate,
                summary=summary,
                current_generation=generation,
                purged_item_ids=tuple(purged),
            )
        if candidate.maintenance_generation != generation:
            summary = await sync_thread_queue_state(
                db,
                user_id=user_id,
                novel_id=novel_id,
                thread_key=thread_key,
                limits=runtime_limits,
                now=ts,
            )
            return DispatchResult(
                outcome="stale_generation",
                thread_key=thread_key,
                item=candidate,
                summary=summary,
                current_generation=generation,
                purged_item_ids=tuple(purged),
            )
        if not await _item_target_valid(db, candidate):
            await _purge_invalid_queued_item(db, candidate, now=ts)
            purged.append(candidate.id)
            remaining = pending[1:]
            pending = remaining
            if not pending:
                summary = await sync_thread_queue_state(
                    db,
                    user_id=user_id,
                    novel_id=novel_id,
                    thread_key=thread_key,
                    limits=runtime_limits,
                    now=ts,
                )
                return DispatchResult(
                    outcome="empty",
                    thread_key=thread_key,
                    summary=summary,
                    current_generation=generation,
                    purged_item_ids=tuple(purged),
                )
            candidate = pending[0]
            continue
        stats = await repo.concurrency_stats(
            db, user_id=user_id, novel_id=novel_id
        )
        if (
            stats.user_active_runs >= runtime_limits.max_active_runs_per_user
            or stats.book_active_runs >= runtime_limits.max_active_runs_per_book
        ):
            summary = await sync_thread_queue_state(
                db,
                user_id=user_id,
                novel_id=novel_id,
                thread_key=thread_key,
                limits=runtime_limits,
                now=ts,
            )
            return DispatchResult(
                outcome="concurrency_wait",
                thread_key=thread_key,
                item=candidate,
                summary=summary,
                current_generation=generation,
                purged_item_ids=tuple(purged),
            )
        break

    snapshot = _decode_snapshot(candidate.payload_json)
    snapshot_copy = dict(snapshot) if snapshot is not None else None
    candidate_previous_reason = candidate.status_reason
    run_id = _new_id()
    try:
        async with db.begin_nested():
            consumed = await repo.update_inbox_item(
                db,
                candidate.id,
                expected_status="queued",
                status="consumed",
                status_reason=None,
                payload_json="{}",
                run_id=run_id,
                consumed_at=ts,
                now=ts,
            )
            # run 启动快照（c-agent-policy-approval 1.2）：此刻的用户档位/权益 +
            # 书级授权档位冻结进 agent_runs.policy_snapshot_json；之后切档/改授权
            # 只影响后续 run，executor 的 PolicyEngine 只读这份快照。
            policy_snapshot = await capture_policy_snapshot(
                db, user_id=user_id, novel_id=novel_id, now=ts
            )
            run = await repo.create_run(
                db,
                user_id=user_id,
                novel_id=novel_id,
                thread_key=thread_key,
                session_id=candidate.session_id,
                inbox_id=candidate.id,
                maintenance_generation=generation,
                run_id=run_id,
                policy_snapshot_json=policy_snapshot,
                now=ts,
            )
    except repo.InboxStatusConflictError:
        summary = await sync_thread_queue_state(
            db,
            user_id=user_id,
            novel_id=novel_id,
            thread_key=thread_key,
            limits=runtime_limits,
            now=ts,
        )
        active = await repo.get_active_run(db, user_id, novel_id, thread_key)
        return DispatchResult(
            outcome="blocked_active_run" if active is not None else "conflict",
            thread_key=thread_key,
            summary=summary,
            current_generation=generation,
            purged_item_ids=tuple(purged),
        )
    except repo.ActiveRunExistsError:
        summary = await sync_thread_queue_state(
            db,
            user_id=user_id,
            novel_id=novel_id,
            thread_key=thread_key,
            limits=runtime_limits,
            now=ts,
        )
        return DispatchResult(
            outcome="blocked_active_run",
            thread_key=thread_key,
            summary=summary,
            current_generation=generation,
            purged_item_ids=tuple(purged),
        )
    except repo.SessionUnavailableError:
        summary = await sync_thread_queue_state(
            db,
            user_id=user_id,
            novel_id=novel_id,
            thread_key=thread_key,
            limits=runtime_limits,
            now=ts,
        )
        return DispatchResult(
            outcome="session_unavailable",
            thread_key=thread_key,
            item=candidate,
            summary=summary,
            current_generation=generation,
            purged_item_ids=tuple(purged),
        )
    await _append_item_event(
        db,
        consumed,
        "consumed",
        previous_status="queued",
        previous_reason=candidate_previous_reason,
        extra={"snapshot_cleared": True},
    )
    summary = await sync_thread_queue_state(
        db,
        user_id=user_id,
        novel_id=novel_id,
        thread_key=thread_key,
        limits=runtime_limits,
        now=ts,
    )
    return DispatchResult(
        outcome="dispatched",
        thread_key=thread_key,
        run=run,
        item=consumed,
        snapshot=snapshot_copy,
        summary=summary,
        current_generation=generation,
        purged_item_ids=tuple(purged),
    )


async def _queued_thread_candidates(
    db: AsyncSession, *, user_id: str, novel_id: str | None = None
) -> list[tuple[datetime, str, str, str, str]]:
    """返回 (最早 queued 项的 created_at, inbox id, user, novel, thread) 按等待先后。"""
    conditions = [
        AgentInbox.user_id == user_id,
        AgentInbox.status == "queued",
    ]
    if novel_id is not None:
        conditions.append(AgentInbox.novel_id == novel_id)
    rows = await db.execute(select(AgentInbox).where(*conditions))
    earliest_by_thread: dict[tuple[str, str, str], AgentInbox] = {}
    for item in rows.scalars():
        key = (item.user_id, item.novel_id, item.thread_key)
        current = earliest_by_thread.get(key)
        if current is None or (item.position, item.id) < (current.position, current.id):
            earliest_by_thread[key] = item
    candidates: list[tuple[datetime, str, str, str, str]] = []
    for (u, n, t), item in earliest_by_thread.items():
        # 只有线程的最早待处理项本身就是 queued 才可能调度；更早的 paused/held
        # 项挡住同一线程后面的 queued 项。
        pending = await repo.list_inbox_items(
            db, user_id=u, novel_id=n, thread_key=t
        )
        if not pending or pending[0].id != item.id or pending[0].status != "queued":
            continue
        candidates.append((item.created_at, item.id, u, n, t))
    candidates.sort(key=lambda row: (row[0], row[1]))
    return candidates


async def dispatch_available(
    db: AsyncSession,
    *,
    user_id: str,
    novel_id: str | None = None,
    limits: RuntimeLimits | None = None,
    now: datetime | None = None,
) -> list[DispatchResult]:
    """在用户（可选某书）范围内按等待先后填满并发名额的调度原语。

    只调度队首待处理项本身为 ``queued`` 的线程；paused/held 队项不启动。
    名额满时保持 queued（并同步 concurrency_wait 原因）；不会越过队首。
    """
    runtime_limits = _limits(limits)
    ts = now or _utcnow()
    candidates = await _queued_thread_candidates(
        db, user_id=user_id, novel_id=novel_id
    )
    results: list[DispatchResult] = []
    for _created_at, _item_id, u, n, t in candidates:
        result = await schedule_next_for_thread(
            db,
            user_id=u,
            novel_id=n,
            thread_key=t,
            limits=runtime_limits,
            now=ts,
        )
        results.append(result)
    return results


# ── 运行终态 → 队列迁移（停止/失败/预算/重启/成功）──────────────────


async def _transition_pending_items(
    db: AsyncSession,
    *,
    user_id: str,
    novel_id: str,
    thread_key: str,
    to_status: str,
    to_reason: str | None,
    limits: RuntimeLimits,
    now: datetime,
    emit_events: bool = True,
) -> tuple[list[str], QueueSummary]:
    pending = await repo.list_inbox_items(
        db, user_id=user_id, novel_id=novel_id, thread_key=thread_key
    )
    changed: list[str] = []
    for item in pending:
        if item.status == to_status and item.status_reason == to_reason:
            continue
        _validate_transition(item.status, to_status, to_reason)
        previous_status = item.status
        previous_reason = item.status_reason
        await repo.update_inbox_item(
            db,
            item.id,
            expected_status=previous_status,
            status=to_status,
            status_reason=to_reason,
            now=now,
        )
        if to_status == "queued":
            # 释放的 queued 先不带等待原因；sync 会根据并发/活跃 run 重算。
            pass
        if emit_events:
            await _append_item_event(
                db,
                item,
                "status_changed",
                previous_status=previous_status,
                previous_reason=previous_reason,
            )
        changed.append(item.id)
    summary = await sync_thread_queue_state(
        db,
        user_id=user_id,
        novel_id=novel_id,
        thread_key=thread_key,
        limits=limits,
        now=now,
    )
    return changed, summary


async def transition_thread_queue_state(
    db: AsyncSession,
    *,
    user_id: str,
    novel_id: str,
    thread_key: str,
    to_status: str,
    to_reason: str | None,
    limits: RuntimeLimits | None = None,
    now: datetime | None = None,
) -> QueueTransitionResult:
    """把线程全部待处理项迁移到指定待处理状态（供 1.9/worker 组合的原语）。

    只接受合法的 pending → pending 迁移（见 ``ALLOWED_QUEUE_TRANSITIONS``）；
    不接受 consumed/removed。迁移与 scope 事件同事务。调用方仍需负责
    fence/活跃 run 的语义前置条件（如登出先取得 fence）。
    """
    if to_status not in INBOX_PENDING_STATUSES:
        raise QueueTransitionError("迁移目标必须是待处理状态")
    validate_inbox_state(to_status, to_reason)
    limits_value = _limits(limits)
    ts = now or _utcnow()
    changed, summary = await _transition_pending_items(
        db,
        user_id=user_id,
        novel_id=novel_id,
        thread_key=thread_key,
        to_status=to_status,
        to_reason=to_reason,
        limits=limits_value,
        now=ts,
    )
    return QueueTransitionResult(changed_item_ids=tuple(changed), summary=summary)


async def close_active_runs(
    db: AsyncSession,
    *,
    user_id: str | None = None,
    novel_id: str | None = None,
    status: str = "cancelled",
    status_reason: str = "user_stop",
    approval_status: str = "cancelled",
    now: datetime | None = None,
    event_context: Mapping[str, Any] | None = None,
) -> ClosedRunsResult:
    """把 scope 内全部活跃 run 收口为终态，并写终态/审批事件（同事务）。

    ``cancelled`` 用于用户停止/登出/换号/删书/删号；``interrupted`` 用于进程
    重启。活跃态包含 running/waiting_approval/cancelling。关联 pending 审批
    按 ``cancelled``（run 停止）或 ``expired``（重启）处理，避免留下幽灵审批。
    """
    if status not in ("cancelled", "interrupted"):
        raise ValueError("close_active_runs 只能收口为 cancelled/interrupted")
    if not isinstance(status_reason, str) or not status_reason:
        raise ValueError("status_reason 不能为空")
    if approval_status not in ("cancelled", "expired"):
        raise ValueError("approval_status 只能是 cancelled/expired")
    ts = now or _utcnow()
    stmt = select(AgentRun).where(AgentRun.status.in_(ACTIVE_RUN_STATUSES))
    if user_id is not None:
        stmt = stmt.where(AgentRun.user_id == user_id)
    if novel_id is not None:
        stmt = stmt.where(AgentRun.novel_id == novel_id)
    runs = list(
        (await db.scalars(stmt.order_by(AgentRun.started_at, AgentRun.id))).all()
    )
    closed_run_ids: list[str] = []
    closed_approval_ids: list[str] = []
    payload_extra = dict(event_context) if event_context else {}
    for run in runs:
        update_kwargs: dict[str, Any] = {
            "status": status,
            "status_reason": status_reason,
            "ended_at": ts,
            "expected_status": ACTIVE_RUN_STATUSES,
            # 终态不再持有 worker lease：避免已收口 run 仍显示可被心跳续租/领取。
            "lease_owner": None,
            "lease_until": None,
        }
        if status == "cancelled":
            update_kwargs["cancel_requested"] = True
        try:
            await repo.update_run_status(
                db,
                run.id,
                **update_kwargs,
            )
        except repo.RunStatusConflictError:
            continue
        closed_run_ids.append(run.id)
        await _append_event_safe(
            db,
            session_id=run.session_id,
            user_id=run.user_id,
            run_id=run.id,
            event_type=EVENT_RUN_TERMINAL,
            payload={
                "run_id": run.id,
                "status": status,
                "status_reason": status_reason,
                "inbox_id": run.inbox_id,
                "ended_at": _iso(ts),
                **payload_extra,
            },
        )
        approvals = list(
            (
                await db.scalars(
                    select(AgentApproval).where(
                        AgentApproval.run_id == run.id,
                        AgentApproval.status == "pending",
                    )
                )
            ).all()
        )
        for approval in approvals:
            approval.status = approval_status
            approval.decided_at = ts
            approval.decided_by = "system"
            closed_approval_ids.append(approval.id)
        if approvals:
            await db.flush()
            for approval in approvals:
                await _append_event_safe(
                    db,
                    session_id=run.session_id,
                    user_id=run.user_id,
                    run_id=run.id,
                    event_type=(
                        EVENT_APPROVAL_CANCELLED
                        if approval_status == "cancelled"
                        else EVENT_APPROVAL_EXPIRED
                    ),
                    payload={
                        "approval_id": approval.id,
                        "run_id": run.id,
                        "status": approval_status,
                        "status_reason": status_reason,
                        **payload_extra,
                    },
                )
                # 等待中的 gate 只会在提交后醒来；这里登记审批 id，由
                # approval_service 的 after_commit 监听广播（不提前 notify）。
                approval_service.queue_approval_notification(db, approval.id)
    if closed_run_ids:
        # 收口 run 的同时只把仍为 active 的计划项降级为未完成；快照本身保留，
        # 不创建/恢复任何 run。取消/重启/清理共用这一条终态收口路径。
        await plan_snapshot_service.settle_plan_snapshots(
            db, run_ids=closed_run_ids
        )
    return ClosedRunsResult(
        run_ids=tuple(closed_run_ids), approval_ids=tuple(closed_approval_ids)
    )


async def apply_run_outcome(
    db: AsyncSession,
    *,
    run_id: str,
    status: str,
    status_reason: str | None = None,
    user_id: str | None = None,
    limits: RuntimeLimits | None = None,
    now: datetime | None = None,
    auto_dispatch: bool = True,
    budget_trigger: str | None = None,
) -> RunOutcomeResult:
    """收口一个 run 并执行对应队列迁移（worker/测试统一入口；同终态幂等）。

    映射：completed → 可调度队首自动下一条；cancelled(user_stop) →
    paused/user_stop；failed → paused/run_failed；budget_exhausted →
    paused/budget_exhausted；interrupted → held_after_restart/app_restart；
    cancelled(logout/account_switch) → held_after_logout；cancelled 的其它
    维护原因不改队列项（由 fence/清理规则处理）。

    若 run 已是同终态（例如 worker 先调 repository 改状态后再调本函数），
    不重复写 run 终态事件，但仍按持久终态原因做幂等队列迁移/调度。
    若 run 已是别的终态 → ``RunStatusConflictError``。
    """
    runtime_limits = _limits(limits)
    ts = now or _utcnow()
    if status not in TERMINAL_RUN_STATUSES:
        raise ValueError(f"apply_run_outcome 只接受终态状态: {status!r}")
    if budget_trigger not in (None, "tokens", "cost"):
        raise ValueError(
            f"budget_trigger 只能是 'tokens'/'cost'/None，收到 {budget_trigger!r}"
        )
    run = await repo.get_run(db, run_id, user_id=user_id)
    if run is None:
        raise AgentNotFoundError(f"run 不存在或不属于该用户: {run_id}")
    previous_status = run.status
    already_terminal = False
    if previous_status in ACTIVE_RUN_STATUSES:
        update_kwargs: dict[str, Any] = {
            "status": status,
            "status_reason": status_reason,
            "ended_at": ts,
            "expected_status": ACTIVE_RUN_STATUSES,
            # 终态不再持有 worker lease（worker 自己也会在 CAS 收口时清掉）。
            "lease_owner": None,
            "lease_until": None,
        }
        if status == "cancelled":
            update_kwargs["cancel_requested"] = True
        await repo.update_run_status(
            db,
            run_id,
            **update_kwargs,
        )
        terminal_payload: dict[str, Any] = {
            "run_id": run.id,
            "status": status,
            "status_reason": run.status_reason,
            "inbox_id": run.inbox_id,
            "ended_at": _iso(ts),
        }
        if status == "budget_exhausted":
            # 前端按当前产品配置渲染预算触顶固定文案所需的上限/触发来源。
            terminal_payload.update(
                {
                    "budget_trigger": (
                        budget_trigger if budget_trigger in ("tokens", "cost") else "tokens"
                    ),
                    "cost_triggered": budget_trigger == "cost",
                    "limit_tokens": runtime_limits.run_token_budget,
                    "limit_cost": runtime_limits.run_cost_budget,
                }
            )
        await _append_event_safe(
            db,
            session_id=run.session_id,
            user_id=run.user_id,
            run_id=run.id,
            event_type=EVENT_RUN_TERMINAL,
            payload=terminal_payload,
        )
    elif previous_status == status:
        already_terminal = True
    else:
        raise repo.RunStatusConflictError(
            f"run 已是终态 {previous_status!r}，不能再收口为 {status!r}: {run_id}"
        )

    if not already_terminal:
        # 计划快照只读展示：终态后残留的「在做」必须变成未完成（失败为 failed），
        # 已完成项原样保留；不删快照、不据此调度任何新 run。
        await plan_snapshot_service.settle_plan_snapshots(db, run_ids=[run.id])

    effective_reason = run.status_reason
    transitioned: list[str] = []
    summary: QueueSummary | None = None
    should_auto_dispatch = auto_dispatch
    if status == "completed":
        summary = await sync_thread_queue_state(
            db,
            user_id=run.user_id,
            novel_id=run.novel_id,
            thread_key=run.thread_key,
            limits=runtime_limits,
            now=ts,
        )
    elif status == "failed":
        transitioned, summary = await _transition_pending_items(
            db,
            user_id=run.user_id,
            novel_id=run.novel_id,
            thread_key=run.thread_key,
            to_status="paused",
            to_reason="run_failed",
            limits=runtime_limits,
            now=ts,
        )
    elif status == "budget_exhausted":
        transitioned, summary = await _transition_pending_items(
            db,
            user_id=run.user_id,
            novel_id=run.novel_id,
            thread_key=run.thread_key,
            to_status="paused",
            to_reason="budget_exhausted",
            limits=runtime_limits,
            now=ts,
        )
    elif status == "interrupted":
        transitioned, summary = await _transition_pending_items(
            db,
            user_id=run.user_id,
            novel_id=run.novel_id,
            thread_key=run.thread_key,
            to_status="held_after_restart",
            to_reason="app_restart",
            limits=runtime_limits,
            now=ts,
        )
    elif status == "cancelled":
        if effective_reason in (None, "user_stop"):
            transitioned, summary = await _transition_pending_items(
                db,
                user_id=run.user_id,
                novel_id=run.novel_id,
                thread_key=run.thread_key,
                to_status="paused",
                to_reason="user_stop",
                limits=runtime_limits,
                now=ts,
            )
        elif effective_reason == "logout":
            transitioned, summary = await _transition_pending_items(
                db,
                user_id=run.user_id,
                novel_id=run.novel_id,
                thread_key=run.thread_key,
                to_status="held_after_logout",
                to_reason="logout",
                limits=runtime_limits,
                now=ts,
            )
        elif effective_reason == "account_switch":
            transitioned, summary = await _transition_pending_items(
                db,
                user_id=run.user_id,
                novel_id=run.novel_id,
                thread_key=run.thread_key,
                to_status="held_after_logout",
                to_reason="account_switch",
                limits=runtime_limits,
                now=ts,
            )
        elif effective_reason == "app_restart":
            transitioned, summary = await _transition_pending_items(
                db,
                user_id=run.user_id,
                novel_id=run.novel_id,
                thread_key=run.thread_key,
                to_status="held_after_restart",
                to_reason="app_restart",
                limits=runtime_limits,
                now=ts,
            )
        else:
            # 维护 fence 取消：队列项状态不变（fence 活跃期间调度被阻止，
            # 释放时按重绑后的 generation 由 release_fence 自动调度）。
            summary = await sync_thread_queue_state(
                db,
                user_id=run.user_id,
                novel_id=run.novel_id,
                thread_key=run.thread_key,
                limits=runtime_limits,
                now=ts,
            )
    dispatched_runs: list[AgentRun] = []
    if should_auto_dispatch:
        results = await dispatch_available(
            db,
            user_id=run.user_id,
            limits=runtime_limits,
            now=ts,
        )
        dispatched_runs = [r.run for r in results if r.run is not None]
    summary = await repo.thread_queue_summary(
        db,
        user_id=run.user_id,
        novel_id=run.novel_id,
        thread_key=run.thread_key,
    )
    if status == "budget_exhausted" and not already_terminal:
        # 等待队列已经迁到 paused/budget_exhausted 后再写：paused_count 取实际
        # 待处理数（N），文案按当前产品配置金额/token 上限生成（不显示档位/
        # 账户升级）。run.terminal 已带 budget_trigger/limit_* 供前端判定。
        trigger = budget_trigger if budget_trigger in ("tokens", "cost") else "tokens"
        paused_count = summary.pending_count if summary is not None else 0
        await _append_event_safe(
            db,
            session_id=run.session_id,
            user_id=run.user_id,
            run_id=run.id,
            event_type=EVENT_RUN_BUDGET_EXHAUSTED,
            payload={
                "run_id": run.id,
                "status": "budget_exhausted",
                "trigger": trigger,
                "cost_triggered": trigger == "cost",
                "limit_tokens": runtime_limits.run_token_budget,
                "limit_cost": runtime_limits.run_cost_budget,
                "run_token_budget": runtime_limits.run_token_budget,
                "run_cost_budget": runtime_limits.run_cost_budget,
                "paused_count": paused_count,
                "message": budget_exhausted_message(
                    runtime_limits,
                    paused_count=paused_count,
                    cost_triggered=(trigger == "cost"),
                ),
            },
        )
    return RunOutcomeResult(
        run=run,
        already_terminal=already_terminal,
        transitioned_item_ids=tuple(transitioned),
        summary=summary,
        dispatched_runs=tuple(dispatched_runs),
        effective_status_reason=effective_reason,
    )


# ── 显式继续（one/all）──────────────────────────────────────────────


async def _assert_continue_allowed(
    db: AsyncSession,
    *,
    user_id: str,
    novel_id: str,
    thread_key: str,
) -> None:
    active = await repo.get_active_run(db, user_id, novel_id, thread_key)
    if active is not None:
        raise QueueActiveRunError(thread_key=thread_key, run_id=active.id)
    fence = await _blocking_fence(db, user_id=user_id, novel_id=novel_id)
    if fence is not None:
        raise QueueMaintenanceBlockedError(
            scope_type=fence.scope_type,
            scope_id=fence.scope_id,
            fence_id=fence.id,
            kind=fence.kind,
            generation=fence.generation,
        )


async def continue_one(
    db: AsyncSession,
    *,
    user_id: str,
    novel_id: str,
    thread_key: str,
    limits: RuntimeLimits | None = None,
    now: datetime | None = None,
) -> ContinueResult:
    """显式“继续这一条”：无活跃 run 时仅释放队首一条（其它不变）。

    队首若是 paused/held → 只把该条转 queued（其余保持原状态）；随后调用
    :func:`schedule_next_for_thread` 启动新 run（并发名额满时保持 queued 等
    待，不暂停其它项）。有活跃 run 或 active fence → 抛可读错误且不改状态。
    重复点击：第一条已出队成为活跃 run 后再次调用会被活跃 run 拒绝，不会重
    复启动同一条。
    """
    runtime_limits = _limits(limits)
    ts = now or _utcnow()
    thread = await repo.get_thread(db, user_id, novel_id, thread_key)
    if thread is None:
        raise AgentNotFoundError(f"线程不存在: {user_id}/{novel_id}/{thread_key}")
    await _assert_continue_allowed(
        db, user_id=user_id, novel_id=novel_id, thread_key=thread_key
    )
    pending = await repo.list_inbox_items(
        db, user_id=user_id, novel_id=novel_id, thread_key=thread_key
    )
    if not pending:
        summary = await sync_thread_queue_state(
            db,
            user_id=user_id,
            novel_id=novel_id,
            thread_key=thread_key,
            limits=runtime_limits,
            now=ts,
        )
        return ContinueResult(
            kind="continue_one", released_item_ids=(), summary=summary, dispatch=None
        )
    front = pending[0]
    released: list[str] = []
    if front.status != "queued":
        previous_status = front.status
        previous_reason = front.status_reason
        _validate_transition(front.status, "queued", None)
        try:
            await repo.update_inbox_item(
                db,
                front.id,
                expected_status=previous_status,
                status="queued",
                status_reason=None,
                now=ts,
            )
        except repo.InboxStatusConflictError as exc:
            active = await repo.get_active_run(db, user_id, novel_id, thread_key)
            if active is not None:
                raise QueueActiveRunError(
                    thread_key=thread_key, run_id=active.id
                ) from exc
            raise QueueServiceError("队列已被其它窗口修改，请刷新后重试") from exc
        await _append_item_event(
            db,
            front,
            "released",
            previous_status=previous_status,
            previous_reason=previous_reason,
        )
        released.append(front.id)
    await sync_thread_queue_state(
        db,
        user_id=user_id,
        novel_id=novel_id,
        thread_key=thread_key,
        limits=runtime_limits,
        now=ts,
    )
    dispatch = await schedule_next_for_thread(
        db,
        user_id=user_id,
        novel_id=novel_id,
        thread_key=thread_key,
        limits=runtime_limits,
        now=ts,
    )
    summary = dispatch.summary or await repo.thread_queue_summary(
        db, user_id=user_id, novel_id=novel_id, thread_key=thread_key
    )
    return ContinueResult(
        kind="continue_one",
        released_item_ids=tuple(released),
        summary=summary,
        dispatch=dispatch,
    )


async def continue_all(
    db: AsyncSession,
    *,
    user_id: str,
    novel_id: str,
    thread_key: str,
    limits: RuntimeLimits | None = None,
    now: datetime | None = None,
) -> ContinueResult:
    """显式“全部继续”：全部待处理项转 queued 并清除暂停/held，开始自动排空。

    活跃 run 或 active fence 时拒绝且不改队列。后续自动下一条由
    :func:`apply_run_outcome(completed)` 的调度原语驱动；若中途停止/失败/
    预算按新原因重新暂停剩余项。幂等重复调用：已全部 queued 时不再改状态
    （若已有活跃 run 则直接被拒绝）。
    """
    runtime_limits = _limits(limits)
    ts = now or _utcnow()
    thread = await repo.get_thread(db, user_id, novel_id, thread_key)
    if thread is None:
        raise AgentNotFoundError(f"线程不存在: {user_id}/{novel_id}/{thread_key}")
    await _assert_continue_allowed(
        db, user_id=user_id, novel_id=novel_id, thread_key=thread_key
    )
    try:
        released, summary = await _transition_pending_items(
            db,
            user_id=user_id,
            novel_id=novel_id,
            thread_key=thread_key,
            to_status="queued",
            to_reason=None,
            limits=runtime_limits,
            now=ts,
        )
    except repo.InboxStatusConflictError as exc:
        active = await repo.get_active_run(db, user_id, novel_id, thread_key)
        if active is not None:
            raise QueueActiveRunError(
                thread_key=thread_key, run_id=active.id
            ) from exc
        raise QueueServiceError("队列已被其它窗口修改，请刷新后重试") from exc
    dispatch = await schedule_next_for_thread(
        db,
        user_id=user_id,
        novel_id=novel_id,
        thread_key=thread_key,
        limits=runtime_limits,
        now=ts,
    )
    final_summary = dispatch.summary or summary
    return ContinueResult(
        kind="continue_all",
        released_item_ids=tuple(released),
        summary=final_summary,
        dispatch=dispatch,
    )


# ── 队列项编辑 / 移除（幂等）────────────────────────────────────────


def _snapshot_submission_text(payload: Mapping[str, Any]) -> str | None:
    """取队列提交快照里的正文覆盖值；没有 ``text`` 字段返回 ``None``。"""
    if "text" not in payload:
        return None
    value = payload["text"]
    if not isinstance(value, str):
        raise QueueServiceError("提交快照的 text 必须是字符串")
    return value


async def _sync_pending_submission_message(
    db: AsyncSession,
    *,
    item: AgentInbox,
    text: str,
    now: datetime,
) -> None:
    """把待处理队列项对应的 durable user message 正文改为 ``text``。

    只认该 inbox 的 session 内、payload.request_id 等于 inbox.request_id、
    且尚未绑定 run 的 user 消息；session 还必须仍归属 inbox 的 user/novel/thread。
    找不到或多于一条都拒绝（调用方 SAVEPOINT 回滚，不半改）。
    """
    session = await db.get(AgentSession, item.session_id)
    if (
        session is None
        or session.cleared_at is not None
        or session.user_id != item.user_id
        or session.novel_id != item.novel_id
        or session.thread_key != item.thread_key
    ):
        raise SessionUnavailableError(
            f"队列项对应会话不存在、已清空或不属于该队列项: {item.session_id}"
        )
    rows = (
        await db.scalars(
            select(AgentMessage)
            .where(
                AgentMessage.session_id == item.session_id,
                AgentMessage.role == "user",
            )
            .order_by(AgentMessage.seq)
        )
    ).all()
    matches: list[AgentMessage] = []
    for row in rows:
        try:
            message_payload = json.loads(row.payload_json or "{}")
        except (TypeError, ValueError):
            continue
        if (
            isinstance(message_payload, dict)
            and message_payload.get("request_id") == item.request_id
            and row.run_id is None
        ):
            matches.append(row)
    if not matches:
        raise QueueServiceError(
            "队列项找不到可编辑的用户消息（request_id 未对应到该会话的待处理消息）"
        )
    if len(matches) > 1:
        raise QueueServiceError(
            "队列项对应多条用户消息，拒绝编辑正文（request_id 不唯一）"
        )
    message = matches[0]
    if message.content == text:
        return
    result = await db.execute(
        update(AgentMessage)
        .where(
            AgentMessage.id == message.id,
            AgentMessage.session_id == item.session_id,
            AgentMessage.role == "user",
        )
        .values(content=text, updated_at=now)
        .execution_options(synchronize_session=False)
    )
    if (result.rowcount or 0) != 1:  # pragma: no cover - 同事务内唯一主键更新
        raise QueueServiceError("用户消息正文更新失败，请重试")
    await db.refresh(message)


async def edit_inbox_item(
    db: AsyncSession,
    *,
    inbox_id: str,
    user_id: str,
    payload_json: Any,
    now: datetime | None = None,
) -> InboxItemResult:
    """替换待处理项提交快照（不改状态/位置/项数）；不允许编辑已消耗/已移除项。

    快照带 ``text`` 且与该队列项对应的 durable user message 正文不同时，在同一
    SAVEPOINT 内同步更新消息 ``content``，使 executor 下一轮读取到编辑后的输入。
    快照不含 ``text`` 时保持只替换快照的兼容语义。

    snapshot 读取端会剔除 ``prose_text``；前端基于读取结果编辑时不会回传该字段。
    因此新快照未提供 ``prose_text`` 且旧 inbox 快照存在该字段时，隐私正文沿用旧值，
    其余字段仍完全按新快照替换；显式提供 ``prose_text`` 时按新值替换。
    """
    ts = now or _utcnow()
    item = await repo.get_inbox_item(db, inbox_id, user_id=user_id)
    if item is None:
        raise AgentNotFoundError(f"inbox 项不存在或不属于该用户: {inbox_id}")
    if item.status in QUEUE_TERMINAL_STATUSES:
        raise QueueItemStateError(
            f"队列项已终态（{item.status}），不能编辑: {inbox_id}"
        )
    payload = _normalize_snapshot(payload_json)
    old_payload = _decode_snapshot(item.payload_json) or {}
    if "prose_text" not in payload and "prose_text" in old_payload:
        # 读取端只回 has_prose_text，不能把未回传误判成删除旧正文。仅保留这一个
        # 隐私字段；其它字段（含客户端要删除的字段）仍按新快照替换。
        payload["prose_text"] = old_payload["prose_text"]
    text = _snapshot_submission_text(payload)
    # 先 CAS 写 inbox，再写消息；任一失败（含并发 consumed 导致 CAS 失败）都由
    # SAVEPOINT 回滚，不会残留“快照改了但 durable 消息没改”的半写。
    async with db.begin_nested():
        await repo.update_inbox_item(
            db, inbox_id, expected_status=item.status, payload_json=payload, now=ts
        )
        if text is not None:
            await _sync_pending_submission_message(
                db, item=item, text=text, now=ts
            )
        await _append_item_event(db, item, "edited")
    summary = await repo.thread_queue_summary(
        db, user_id=item.user_id, novel_id=item.novel_id, thread_key=item.thread_key
    )
    if summary is None:  # pragma: no cover
        raise AgentNotFoundError("线程队列摘要不存在")
    return InboxItemResult(item=item, summary=summary, changed=True)


async def remove_inbox_item(
    db: AsyncSession,
    *,
    inbox_id: str,
    user_id: str,
    limits: RuntimeLimits | None = None,
    now: datetime | None = None,
) -> InboxItemResult:
    """移除一条待处理队列项：状态 removed、payload 清空、立即释放名额。

    已移除的同用户项重放幂等（changed=False，不重复写事件）；已 consumed 的项
    （已开始 run）不能移除（那属于停止 run，不是移除队列项）。
    """
    runtime_limits = _limits(limits)
    ts = now or _utcnow()
    item = await repo.get_inbox_item(db, inbox_id, user_id=user_id)
    if item is None:
        raise AgentNotFoundError(f"inbox 项不存在或不属于该用户: {inbox_id}")
    if item.status == "removed":
        summary = await repo.thread_queue_summary(
            db, user_id=item.user_id, novel_id=item.novel_id, thread_key=item.thread_key
        )
        if summary is None:  # pragma: no cover
            raise AgentNotFoundError("线程队列摘要不存在")
        return InboxItemResult(item=item, summary=summary, changed=False)
    if item.status == "consumed":
        raise QueueItemStateError(
            f"队列项已出队成为 run，不能作为队列项移除: {inbox_id}"
        )
    previous_status = item.status
    previous_reason = item.status_reason
    _validate_transition(item.status, "removed", None)
    try:
        await repo.update_inbox_item(
            db,
            inbox_id,
            expected_status=previous_status,
            status="removed",
            status_reason=None,
            payload_json="{}",
            now=ts,
        )
    except repo.InboxStatusConflictError as exc:
        refreshed = await repo.get_inbox_item(db, inbox_id, user_id=user_id)
        if refreshed is not None and refreshed.status == "removed":
            summary = await repo.thread_queue_summary(
                db,
                user_id=refreshed.user_id,
                novel_id=refreshed.novel_id,
                thread_key=refreshed.thread_key,
            )
            return InboxItemResult(item=refreshed, summary=summary, changed=False)
        raise QueueServiceError("队列项状态已变化，请刷新后重试") from exc
    await _append_item_event(
        db,
        item,
        "removed",
        previous_status=previous_status,
        previous_reason=previous_reason,
        extra={"snapshot_cleared": True},
    )
    summary = await sync_thread_queue_state(
        db,
        user_id=item.user_id,
        novel_id=item.novel_id,
        thread_key=item.thread_key,
        limits=runtime_limits,
        now=ts,
    )
    return InboxItemResult(item=item, summary=summary, changed=True)


# ── 登出/换号、重启、账号删除的队列迁移原语 ────────────────────────


async def _pending_thread_keys(
    db: AsyncSession,
    *,
    user_id: str | None = None,
    novel_id: str | None = None,
) -> list[tuple[str, str, str]]:
    stmt = select(
        AgentInbox.user_id, AgentInbox.novel_id, AgentInbox.thread_key
    ).where(AgentInbox.status.in_(INBOX_PENDING_STATUSES))
    if user_id is not None:
        stmt = stmt.where(AgentInbox.user_id == user_id)
    if novel_id is not None:
        stmt = stmt.where(AgentInbox.novel_id == novel_id)
    rows = await db.execute(stmt.distinct())
    return sorted({(row[0], row[1], row[2]) for row in rows.all()})


async def hold_queues_for_logout(
    db: AsyncSession,
    *,
    user_id: str,
    reason: str = "logout",
    cancel_active_runs: bool = True,
    limits: RuntimeLimits | None = None,
    now: datetime | None = None,
) -> QueueHoldResult:
    """显式登出/换号原语：取消活动 run，全部待处理项 → held_after_logout。

    只改队列/run，不删除历史/记忆/决策/画像。1.9 的完整 account.logout /
    account.switch 服务应先取得 user fence（fence 获取会先取消 run），再调用
    本函数并写 agent_commands/account_states；本函数本身幂等可重复调用。
    """
    if reason not in ("logout", "account_switch"):
        raise ValueError("登出/换号原因只能是 logout/account_switch")
    runtime_limits = _limits(limits)
    ts = now or _utcnow()
    closed = ClosedRunsResult(run_ids=(), approval_ids=())
    if cancel_active_runs:
        closed = await close_active_runs(
            db,
            user_id=user_id,
            status="cancelled",
            status_reason=reason,
            approval_status="cancelled",
            now=ts,
        )
    thread_keys = await _pending_thread_keys(db, user_id=user_id)
    changed: list[str] = []
    summaries: list[QueueSummary] = []
    for _u, n, t in thread_keys:
        result = await transition_thread_queue_state(
            db,
            user_id=user_id,
            novel_id=n,
            thread_key=t,
            to_status="held_after_logout",
            to_reason=reason,
            limits=runtime_limits,
            now=ts,
        )
        changed.extend(result.changed_item_ids)
        summaries.append(result.summary)
    return QueueHoldResult(
        changed_item_ids=tuple(changed),
        cancelled_run_ids=closed.run_ids,
        cancelled_approval_ids=closed.approval_ids,
        thread_keys=tuple(thread_keys),
        summaries=tuple(summaries),
    )


async def hold_queues_for_restart(
    db: AsyncSession,
    *,
    user_id: str | None = None,
    limits: RuntimeLimits | None = None,
    now: datetime | None = None,
) -> QueueHoldResult:
    """进程重启原语：活跃 run → interrupted，未决审批 → expired，全部待处理
    inbox（含原 paused/held_*）→ held_after_restart/app_restart。

    不自动运行。1.9/2.3 可在启动清理时调用（可按 user 或全量）；不写
    agent_account_states/commands。
    """
    runtime_limits = _limits(limits)
    ts = now or _utcnow()
    closed = await close_active_runs(
        db,
        user_id=user_id,
        status="interrupted",
        status_reason="app_restart",
        approval_status="expired",
        now=ts,
    )
    thread_keys = await _pending_thread_keys(db, user_id=user_id)
    changed: list[str] = []
    summaries: list[QueueSummary] = []
    for u, n, t in thread_keys:
        result = await transition_thread_queue_state(
            db,
            user_id=u,
            novel_id=n,
            thread_key=t,
            to_status="held_after_restart",
            to_reason="app_restart",
            limits=runtime_limits,
            now=ts,
        )
        changed.extend(result.changed_item_ids)
        summaries.append(result.summary)
    return QueueHoldResult(
        changed_item_ids=tuple(changed),
        cancelled_run_ids=closed.run_ids,
        cancelled_approval_ids=closed.approval_ids,
        thread_keys=tuple(thread_keys),
        summaries=tuple(summaries),
    )


async def clear_queues_for_account(
    db: AsyncSession,
    *,
    user_id: str,
    cancel_active_runs: bool = True,
    include_terminal: bool = True,
    now: datetime | None = None,
) -> QueueClearResult:
    """账号删除原语：取消活动 run 并清空该账号全部待处理队列/快照。

    ``include_terminal=True`` 同时删除 consumed/removed 终态行（账号删除矩阵
    要求零残留）；``False`` 只删四态待处理行。每个被删项都不保留 prose_text。
    不删除线程/会话/历史（1.9/清理矩阵随后按 3.5 删除并保留作品）。
    """
    ts = now or _utcnow()
    closed = ClosedRunsResult(run_ids=(), approval_ids=())
    if cancel_active_runs:
        closed = await close_active_runs(
            db,
            user_id=user_id,
            status="cancelled",
            status_reason="account_delete",
            approval_status="cancelled",
            now=ts,
        )
    stmt = select(AgentInbox).where(AgentInbox.user_id == user_id)
    if not include_terminal:
        stmt = stmt.where(AgentInbox.status.in_(INBOX_PENDING_STATUSES))
    items = list((await db.scalars(stmt.order_by(AgentInbox.position, AgentInbox.id))).all())
    pending_items = [i for i in items if i.status in INBOX_PENDING_STATUSES]
    thread_keys = sorted(
        {(i.user_id, i.novel_id, i.thread_key) for i in pending_items}
    )
    for item in pending_items:
        await _append_item_event(
            db,
            item,
            "removed",
            previous_status=item.status,
            previous_reason=item.status_reason,
            extra={"account_clear": True, "snapshot_cleared": True},
        )
    if include_terminal:
        delete_conditions = [AgentInbox.user_id == user_id]
    else:
        delete_conditions = [
            AgentInbox.user_id == user_id,
            AgentInbox.status.in_(INBOX_PENDING_STATUSES),
        ]
    delete_result = await db.execute(
        delete(AgentInbox)
        .where(*delete_conditions)
        .execution_options(synchronize_session="fetch")
    )
    summaries: list[QueueSummary] = []
    for _u, n, t in thread_keys:
        summary = await sync_thread_queue_state(
            db,
            user_id=user_id,
            novel_id=n,
            thread_key=t,
            now=ts,
        )
        summaries.append(summary)
    return QueueClearResult(
        cleared_item_ids=tuple(i.id for i in items),
        cancelled_run_ids=closed.run_ids,
        cancelled_approval_ids=closed.approval_ids,
        deleted_inbox_count=int(delete_result.rowcount or 0),
        summaries=tuple(summaries),
    )
