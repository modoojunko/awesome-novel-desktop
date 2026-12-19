"""c-agent-runtime-sqlite 2.1: worker lease、线程队列运行编排与 RunExecutor 协议。

本模块只做**运行编排**，不实现真实 AgentLoop/模型调用（下一实现切片接入）：

- 领取：``AgentWorker.claim_due`` 在同一个 ``BEGIN IMMEDIATE`` 事务里调用
  ``queue.dispatch_available`` 取得 run 与**仅内存**的 dispatch snapshot，并用
  CAS 写入 ``agent_runs.lease_owner/lease_until``；也支持领取此前已存在、尚无
  lease 的 running run（例如 continue 命令/其他自动调度创建但未领取的 run）。
  不把已消费的 prose snapshot 从持久库重建，也不把 snapshot 写入事件/消息。
- lease：``claim_run_lease`` / ``renew_run_lease`` / ``resume_waiting_run``
  都是事务内 CAS；``AgentWorker`` 在 execute 期间用有界 heartbeat 续租并观察
  ``cancel_requested``/run 终态。lease 过期不会恢复旧 run：``sweep_expired_leases``
  按重启语义收口 interrupted，且不自动执行旧队列。
- 执行：注入 ``RunExecutor``（async ``execute``）或 ``StreamingRunExecutor``
  （async iterator ``stream``）。执行期间不持有 DB 事务；每次写 event/attempt
  都通过 ``RunContext`` 在短事务里先复核 lease + maintenance fence/generation。
- 终态：completed/failed/cancelled/budget_exhausted 统一走
  ``queue.apply_run_outcome``（run 终态事件 + 队列迁移唯一入口）。worker 用
  ``auto_dispatch=False`` 收口，再在同一事务里自行 ``dispatch_available`` 并
  领取下一条 run，从而把下一条的 dispatch snapshot 留在内存交给 executor。
  waiting_approval 保留活跃非终态：流式 executor 的停车结果清 lease 后由
  ``resume_waiting`` 显式恢复；内存 gate 停车用
  ``mark_run_waiting_approval_keep_lease`` 保留 lease、heartbeat 续租，决定后
  由 ``resume_waiting_run_in_place`` 原地回到 running（不做跨进程恢复）。
- 客户端订阅/断线完全不在本模块内：没有连接生命周期回调，断线不会产生终态。
- 启动清理（2.3）在 ``agent_startup_service``；本模块不自动启动任何任务。
  只暴露可调用 API；``run_forever`` 是 daemon 循环骨架，必须在显式调用时才跑。

2.2/2.2a 的真实模型 executor 在 ``assistant.agent_loop_executor.AgentLoopExecutor``：
它复用 AgentLoop，通过 LoopHooks 在 next_step/pre_model/pre_tool 调 ``checkpoint``
并经 ``RunContext`` 写 attempt/事件/消息（含检查点频率、前缀 flush 与 settlement）。
本模块只提供“经过 fence/lease 校验的短事务写入能力”：``create_attempt`` /
``update_attempt`` / ``append_message`` / ``emit_event`` / ``record_plan_snapshot``；
取消收口时 run 处于
``cancelling`` 仍允许这些写入 flush 已交付前缀（终态/lease/fence 失效仍拒绝）。
2.4 approval 绑定/superseded、2.5 effect/undo 以及 1.4 其余命令不在本模块范围内。
"""

from __future__ import annotations

import asyncio
import inspect
import json
import uuid
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol, runtime_checkable

from sqlalchemy import select, text, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from assistant import agent_approval_service as approval_service
from assistant import agent_question_service as question_service
from assistant import agent_artifact_service as artifact_service
from assistant import agent_fence_service as fence_service
from assistant import agent_plan_snapshot as plan_snapshot_service
from assistant import agent_queue_service as queue_service
from assistant import agent_repository as repo
from assistant.agent_fence_service import WorkerCommitRejectedError
from assistant.agent_queue_service import DispatchResult, QueueBusyError
from assistant.agent_repository import (
    ACTIVE_RUN_STATUSES,
    TERMINAL_RUN_STATUSES,
    AgentConflictError,
    AgentNotFoundError,
    AgentRepositoryError,
    RunStatusConflictError,
)
from assistant.agent_runtime_limits import RuntimeLimits
from assistant.agent_sync_contract import transient_frame
from assistant.agent_transient_bus import get_transient_bus
from models.agent_runtime import (
    AgentApproval,
    AgentAttempt,
    AgentInbox,
    AgentRequest,
    AgentRun,
)

# ── 常量 / 异常 ─────────────────────────────────────────────────────

DEFAULT_LEASE_TTL_SECONDS = 30.0
DEFAULT_HEARTBEAT_INTERVAL_SECONDS = 10.0
DEFAULT_CLAIM_RETRIES = 6

EVENT_RUN_STARTED = "run.started"
EVENT_RUN_CANCELLING = "run.cancelling"
EVENT_RUN_CANCEL_REQUESTED = "run.cancel_requested"
EVENT_RUN_WAITING_APPROVAL = "run.waiting_approval"
EVENT_RUN_RESUMED = "run.resumed"
EVENT_RUN_USAGE = "run.usage"

#: executor 可以返回的最小终态/暂停结构；interrupted 只保留给服务端重启收口。
EXECUTOR_OUTCOMES = (
    "completed",
    "failed",
    "cancelled",
    "budget_exhausted",
    "waiting_approval",
)

#: 活跃态之间的合法迁移。终态不可再离开；终态收口最后由 queue.apply_run_outcome
#: 统一执行（它接受任意活跃态 → 任一终态）。
ALLOWED_RUN_TRANSITIONS: dict[str, frozenset[str]] = {
    "running": frozenset(
        {
            "running",
            "waiting_approval",
            "cancelling",
            "completed",
            "cancelled",
            "failed",
            "interrupted",
            "budget_exhausted",
        }
    ),
    "waiting_approval": frozenset(
        {
            "running",
            "cancelling",
            "cancelled",
            "failed",
            "interrupted",
        }
    ),
    "cancelling": frozenset({"cancelled", "failed", "interrupted"}),
    "completed": frozenset(),
    "cancelled": frozenset(),
    "failed": frozenset(),
    "interrupted": frozenset(),
    "budget_exhausted": frozenset(),
}


class WorkerError(AgentRepositoryError):
    """worker 编排基础异常（非冲突类）。"""


class WorkerStateError(WorkerError):
    """非法状态/参数，或 executor 返回了契约外的结构。"""


class LeaseUnavailableError(AgentConflictError, WorkerError):
    """CAS 领取失败：run 不处于可领取状态或已有 lease。"""

    code = "lease_unavailable"


class LeaseLostError(AgentConflictError, WorkerError):
    """执行中 lease 不再属于当前 worker（过期/被他人持有/run 已非活跃）。"""

    code = "lease_lost"


class ExecutorProtocolError(WorkerError):
    """注入的 executor 不满足 RunExecutor/StreamingRunExecutor 协议。"""


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def validate_run_transition(previous_status: str, next_status: str) -> None:
    allowed = ALLOWED_RUN_TRANSITIONS.get(previous_status)
    if allowed is None:
        raise WorkerStateError(f"未知 run 状态: {previous_status!r}")
    if next_status not in allowed:
        raise WorkerStateError(
            f"非法 run 状态迁移: {previous_status!r} → {next_status!r}"
        )


def _is_busy_error(exc: BaseException) -> bool:
    text_value = str(exc).lower()
    return "locked" in text_value or "busy" in text_value


async def _begin_immediate(db: AsyncSession) -> None:
    """在全新 session 上先拿 SQLite 写锁，再读/复核/写，避免陈旧读快照。

    调用方必须是尚未执行任何语句的 session（worker 内部短事务/心跳/上下文写
    都使用新 session）。公开函数（claim_* / sweep_* / resume_* 等）只做 CAS，
    不强行改变调用方事务隔离级别。
    """
    await db.execute(text("BEGIN IMMEDIATE"))


def _parse_json_object(value: str | None) -> dict[str, Any]:
    if not value:
        return {}
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


# ── executor 协议与最小结构 ─────────────────────────────────────────


@dataclass(frozen=True)
class RunUsage:
    """executor 可报告的最小用量结构（不在此做预算判定/检查点持久化策略）。"""

    tokens_in: int = 0
    tokens_out: int = 0
    cost: float | None = None

    def __post_init__(self) -> None:
        for name in ("tokens_in", "tokens_out"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"{name} 必须是非负整数，收到 {value!r}")
        if self.cost is not None:
            if isinstance(self.cost, bool) or not isinstance(self.cost, (int, float)):
                raise ValueError(f"cost 必须是非负数或 None，收到 {self.cost!r}")
            if self.cost < 0:
                raise ValueError(f"cost 必须是非负数或 None，收到 {self.cost!r}")


@dataclass(frozen=True)
class ApprovalRequest:
    """executor 请求等待审批时的最小描述。

    内存 gate 停车由 executor 通过 approval_service 创建/绑定 pending approval；
    本结构用于把 approval id/tool/message 归属带进 ``run.waiting_approval``
    事件（流式 executor 的停车协议仍使用它作为描述）。
    """

    approval_id: str | None = None
    tool_name: str | None = None
    tool_call_id: str | None = None
    payload: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class RunExecutionResult:
    """executor 的一次执行结果（可被 worker 合法收口的状态）。"""

    outcome: str = "completed"
    status_reason: str | None = None
    error: str | None = None
    usage: RunUsage | None = None
    approval_request: ApprovalRequest | None = None
    #: outcome=budget_exhausted 时由 executor 标明先到的是 token 还是成本上限；
    #: 队列终态收口据此用当前产品配置生成固定文案（None 按 token 处理）。
    budget_trigger: str | None = None

    def __post_init__(self) -> None:
        if self.outcome not in EXECUTOR_OUTCOMES:
            raise ValueError(
                f"executor outcome 必须是 {EXECUTOR_OUTCOMES} 之一，收到 {self.outcome!r}"
            )
        if self.budget_trigger not in (None, "tokens", "cost"):
            raise ValueError(
                f"budget_trigger 只能是 'tokens'/'cost'/None，收到 {self.budget_trigger!r}"
            )


# ── streaming executor 事件（可选协议）─────────────────────────────────


@dataclass(frozen=True)
class EventEmitted:
    """要求 worker 经 fence/lease 校验后写一条会话事件。"""

    event_type: str
    payload: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class UsageUpdated:
    """要求 worker 记录一条 ``run.usage`` 事件。"""

    usage: RunUsage


@dataclass(frozen=True)
class ApprovalRequested:
    """流式执行在此暂停，run → waiting_approval（非终态）。"""

    request: ApprovalRequest


@dataclass(frozen=True)
class StreamCompleted:
    """流式执行结束；携带最终 RunExecutionResult。"""

    result: RunExecutionResult


ExecutorEvent = EventEmitted | UsageUpdated | ApprovalRequested | StreamCompleted


@runtime_checkable
class RunExecutor(Protocol):
    """一次性 async executor 协议：worker 以 ``await execute(context)`` 调用。"""

    async def execute(self, context: RunContext) -> RunExecutionResult: ...


@runtime_checkable
class StreamingRunExecutor(Protocol):
    """流式 executor 协议：worker 迭代 ``stream(context)`` 的 ExecutorEvent。"""

    def stream(self, context: RunContext) -> AsyncIterator[ExecutorEvent]: ...


# ── 领取结果 / 运行上下文 ───────────────────────────────────────────


@dataclass(frozen=True)
class ClaimedRun:
    """一次成功领取的 run 不可变快照。

    ``dispatch_snapshot`` 仅从 queue.dispatch_available 的内存返回值复制而来，
    是已从 inbox 清除的提交快照（可能含 prose_text）。它只能交给 executor 读取，
    不得写日志/事件/消息/其他表；worker 执行结束后立即丢弃引用。
    """

    run_id: str
    user_id: str
    novel_id: str
    thread_key: str
    session_id: str
    inbox_id: str | None
    maintenance_generation: int
    worker_id: str
    lease_until: datetime | None
    policy_snapshot: Mapping[str, Any] = field(default_factory=dict)
    model_snapshot: Mapping[str, Any] = field(default_factory=dict)
    dispatch_snapshot: Mapping[str, Any] | None = None
    resumed: bool = False

    @classmethod
    def from_run(
        cls,
        run: AgentRun,
        *,
        snapshot: Mapping[str, Any] | None = None,
        resumed: bool = False,
    ) -> ClaimedRun:
        return cls(
            run_id=run.id,
            user_id=run.user_id,
            novel_id=run.novel_id,
            thread_key=run.thread_key,
            session_id=run.session_id,
            inbox_id=run.inbox_id,
            maintenance_generation=run.maintenance_generation,
            worker_id=run.lease_owner or "",
            lease_until=run.lease_until,
            policy_snapshot=_parse_json_object(run.policy_snapshot_json),
            model_snapshot=_parse_json_object(run.model_snapshot_json),
            dispatch_snapshot=dict(snapshot) if snapshot is not None else None,
            resumed=resumed,
        )


@dataclass(frozen=True)
class RunMessageRef:
    """``RunContext.append_message`` 返回的最小消息引用（不暴露 ORM 对象）。"""

    id: str
    seq: int


@dataclass
class RunContext:
    """交给 RunExecutor 的执行上下文（下一段可直接在其上接 AgentLoop）。

    下一段可用能力：
    - 身份：run_id/user_id/novel_id/thread_key/session_id/inbox_id/worker_id、
      maintenance_generation、policy_snapshot、model_snapshot、dispatch_snapshot；
    - 取消：``cancel_event``（heartbeat 观察 cancel_requested/run 终态后会 set，
      同时取消 executor task；executor 可合作检查后自行 flush 前缀/返回 cancelled）；
    - 持久化：``check_commit()`` 复核 lease+fence；``emit_event`` 写会话事件；
      ``create_attempt/update_attempt`` 写模型输出前缀检查点（仅提供能力，2.2 的
      频率/边界策略由下一段实现）；``record_usage`` 写 run.usage 事件。
    每个写方法都使用独立短事务，在写前复核 lease + active fence + generation；
    校验失败抛 ``WorkerCommitRejectedError`` / ``LeaseLostError``，调用方不得
    继续写，worker 会按维护/重启语义收口。
    """

    worker: AgentWorker
    claimed: ClaimedRun
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)
    cancel_reason: str | None = None
    heartbeat_error: BaseException | None = None
    _dispatch_snapshot: dict[str, Any] | None = field(init=False, default=None)
    _executor_task: asyncio.Task[Any] | None = field(
        init=False, default=None, repr=False
    )
    _transient_seq: int = field(init=False, default=0, repr=False)

    def __post_init__(self) -> None:
        if self.claimed.dispatch_snapshot is not None:
            self._dispatch_snapshot = dict(self.claimed.dispatch_snapshot)

    # 常用身份字段直接透传，便于下一段 AgentLoop 使用。
    @property
    def run_id(self) -> str:
        return self.claimed.run_id

    @property
    def worker_id(self) -> str:
        return self.claimed.worker_id

    @property
    def user_id(self) -> str:
        return self.claimed.user_id

    @property
    def novel_id(self) -> str:
        return self.claimed.novel_id

    @property
    def thread_key(self) -> str:
        return self.claimed.thread_key

    @property
    def session_id(self) -> str:
        return self.claimed.session_id

    @property
    def inbox_id(self) -> str | None:
        return self.claimed.inbox_id

    @property
    def maintenance_generation(self) -> int:
        return self.claimed.maintenance_generation

    @property
    def policy_snapshot(self) -> Mapping[str, Any]:
        return self.claimed.policy_snapshot

    @property
    def model_snapshot(self) -> Mapping[str, Any]:
        return self.claimed.model_snapshot

    @property
    def dispatch_snapshot(self) -> Mapping[str, Any] | None:
        """仅内存的提交快照；执行结束后为 None，不得持久化。"""
        return self._dispatch_snapshot

    def take_dispatch_snapshot(self) -> dict[str, Any] | None:
        value = self._dispatch_snapshot
        self._dispatch_snapshot = None
        return value

    def clear_dispatch_snapshot(self) -> None:
        self._dispatch_snapshot = None

    def request_cancel(self, reason: str | None = None) -> None:
        """heartbeat/worker 内部请求停止 executor（设置 event 并取消 task）。"""
        if reason is not None and self.cancel_reason is None:
            self.cancel_reason = reason
        self.cancel_event.set()
        task = self._executor_task
        if task is not None and not task.done():
            task.cancel()

    async def check_commit(self) -> None:
        """复核当前 worker 的 lease + active fence/generation（不写任何行）。"""
        now = self.worker._now()
        async with self.worker.session_factory() as db:
            await _begin_immediate(db)
            try:
                await self.worker._assert_lease_and_fence(db, self.run_id, now=now)
            finally:
                await db.rollback()

    async def _write(self, writer: Callable[[AsyncSession, datetime], Any]) -> Any:
        now = self.worker._now()
        async with self.worker.session_factory() as db:
            await _begin_immediate(db)
            # 取消请求先把 run 置为 cancelling，仍允许 executor 在 lease/fence
            # 有效时 flush 已交付前缀并落终态前的部分消息（2.2a）；终态/失去
            # lease/fence 失效仍拒绝。内存审批等待（waiting_approval）期间
            # 同一 executor 仍需落 gate 卡事件，故同样只按 lease+fence 把关。
            await self.worker._assert_lease_and_fence(
                db,
                self.run_id,
                now=now,
                allow_cancelling=True,
                allow_waiting_approval=True,
            )
            value = await writer(db, now)
            await db.commit()
            return value

    async def write_transaction(
        self, writer: Callable[[AsyncSession, datetime], Any]
    ) -> Any:
        """经 lease/fence 校验的短事务入口，供工具做业务写 + effect + 回执。

        与 :meth:`_write` 同一 BEGIN IMMEDIATE / lease+fence 复核 / commit 语义；
        writer 抛错时不 commit（调用方按失败处理，不留下半写）。
        """
        return await self._write(writer)

    async def enter_approval_wait(
        self,
        *,
        binding: approval_service.ApprovalBinding,
        message_id: str,
        tool_name: str,
        tool_call_id: str | None,
    ) -> AgentApproval:
        """同事务创建 runtime pending approval 并把 run 置 waiting_approval。

        保留本 worker 的 lease（heartbeat 继续续租）；返回的审批行由 gate 在
        内存中等待决定，不释放 run、不产生 worker 终态。创建前再次复核
        lease+fence（与所有 RunContext 写入口一致）。
        """
        now = self.worker._now()
        async with self.worker.session_factory() as db:
            await _begin_immediate(db)
            await self.worker._assert_lease_and_fence(db, self.run_id, now=now)
            approval = await approval_service.create_runtime_approval(
                db,
                run_id=self.run_id,
                user_id=self.user_id,
                message_id=message_id,
                binding=binding,
                now=now,
            )
            request = ApprovalRequest(
                approval_id=approval.id,
                tool_name=tool_name,
                tool_call_id=tool_call_id,
                payload={
                    "args_hash": approval.args_hash,
                    "preview_hash": approval.preview_hash,
                    "tool_policy_hash": approval.tool_policy_hash,
                    "binding_hash": approval.binding_hash,
                    "tool_name": approval.tool_name,
                },
            )
            run = await mark_run_waiting_approval_keep_lease(
                db,
                run_id=self.run_id,
                worker_id=self.worker_id,
                approval_request=request,
                now=now,
            )
            if run is None:
                await db.rollback()
                raise LeaseLostError(
                    f"run 无法进入 waiting_approval（lease 已失效）: {self.run_id}"
                )
            await db.commit()
            return approval

    async def read_approval_for_wait(
        self, approval_id: str
    ) -> AgentApproval | None:
        """等待期间只读查看审批行（不写、不需要 lease）。"""
        async with self.worker.session_factory() as db:
            return await approval_service.get_approval(
                db, approval_id, user_id=self.user_id
            )

    async def validate_waiting_approval(
        self,
        approval_id: str,
        *,
        binding: approval_service.ApprovalBinding,
    ) -> approval_service.ExecutionCheck:
        """批准后执行前复核（run 仍处于 waiting_approval，lease 仍属本 worker）。"""
        now = self.worker._now()
        async with self.worker.session_factory() as db:
            await _begin_immediate(db)
            await self.worker._assert_lease_and_fence(
                db,
                self.run_id,
                now=now,
                allow_waiting_approval=True,
            )
            check = await approval_service.validate_for_execution(
                db,
                approval_id,
                args_hash=binding.args_hash,
                target_versions=binding.target_versions_json,
                tool_policy_hash=binding.tool_policy_hash,
                now=now,
                user_id=self.user_id,
                replacement=binding,
                preview_hash=binding.preview_hash,
            )
            await db.commit()
            return check

    async def expire_overdue_waiting_approvals(self) -> tuple[str, ...]:
        """等待期间把本 run 已到期的 pending approval 置 expired（提交后唤醒）。"""
        now = self.worker._now()
        async with self.worker.session_factory() as db:
            await _begin_immediate(db)
            await self.worker._assert_lease_and_fence(
                db,
                self.run_id,
                now=now,
                allow_waiting_approval=True,
            )
            rows = await approval_service.expire_overdue_approvals(
                db, now=now, run_id=self.run_id, statuses=("pending",)
            )
            await db.commit()
            return tuple(row.id for row in rows)

    async def create_replacement_approval(
        self,
        old_approval_id: str,
        *,
        binding: approval_service.ApprovalBinding,
        message_id: str,
        tool_name: str,
        tool_call_id: str | None,
    ) -> AgentApproval:
        """等待中旧卡已 superseded 但未关联新卡时，补一张绑定新预览的 pending。

        用于批准命令先按旧预览复核失败把旧卡置 superseded（尚无 replacement）
        的路径：gate 在此按当前写链重新构造绑定并补卡，继续等作者确认。
        """
        now = self.worker._now()
        async with self.worker.session_factory() as db:
            await _begin_immediate(db)
            await self.worker._assert_lease_and_fence(
                db,
                self.run_id,
                now=now,
                allow_waiting_approval=True,
            )
            row = await approval_service.create_runtime_approval(
                db,
                run_id=self.run_id,
                user_id=self.user_id,
                message_id=message_id,
                binding=binding,
                now=now,
                supersedes_approval_id=old_approval_id,
            )
            await db.commit()
            return row

    async def resume_after_approval(self) -> AgentRun:
        """原地把 waiting_approval → running（保持/续租本 worker lease）。"""
        now = self.worker._now()
        async with self.worker.session_factory() as db:
            await _begin_immediate(db)
            await self.worker._assert_lease_and_fence(
                db,
                self.run_id,
                now=now,
                allow_waiting_approval=True,
            )
            run = await resume_waiting_run_in_place(
                db,
                run_id=self.run_id,
                worker_id=self.worker_id,
                now=now,
                lease_ttl=self.worker.lease_ttl,
            )
            if run is None:
                await db.rollback()
                raise LeaseLostError(
                    f"run 无法从 waiting_approval 恢复（lease 已失效）: {self.run_id}"
                )
            await db.commit()
            return run

    async def emit_event(
        self, event_type: str, payload: Mapping[str, Any] | None = None
    ) -> None:
        """经 lease/fence 校验后写一条会话事件（短事务，不持锁等模型）。"""
        body = dict(payload) if payload is not None else {}

        async def _writer(db: AsyncSession, now: datetime) -> None:
            await repo.append_event(
                db,
                self.session_id,
                event_type=event_type,
                payload_json=body,
                run_id=self.run_id,
                user_id=self.user_id,
            )

        await self._write(_writer)

    def publish_transient(
        self,
        event_type: str,
        *,
        phase: str,
        payload: Mapping[str, Any] | None = None,
        attempt_id: str | None = None,
        message_id: str | None = None,
        offset: int = 0,
    ) -> dict[str, Any] | None:
        """发布一条进程内暂态帧（同步、无 DB 写、不占 durable session_seq）。

        暂态流只用于运行中呈现；不在 events(after)/messages/snapshot 历史里。
        帧发布失败不得打断模型执行，因此这里吞掉总线异常并返回 None。
        """
        self._transient_seq += 1
        try:
            frame = transient_frame(
                event_type=event_type,
                phase=phase,
                session_id=self.session_id,
                run_id=self.run_id,
                seq=self._transient_seq,
                offset=offset,
                attempt_id=attempt_id,
                message_id=message_id,
                payload=dict(payload) if payload is not None else {},
                user_id=self.user_id,
                novel_id=self.novel_id,
                thread_key=self.thread_key,
            )
            return get_transient_bus().publish(frame)
        except Exception:  # noqa: BLE001 - 暂态显示失败不阻塞/破坏 run
            return None

    async def record_plan_snapshot(
        self,
        plan: Mapping[str, Any],
        *,
        message_id: str | None = None,
    ) -> None:
        """经 lease/fence 校验后写本 run 的只读 ``plan_snapshot`` artifact。

        同一 run 内同一 plan 多次更新是幂等的（原地更新 payload）；新 run /
        新 plan 使用新 artifact id，旧快照保留。这里只持久化展示快照，不提供
        从计划恢复/续跑 run 的任何能力。
        """

        async def _writer(db: AsyncSession, now: datetime) -> None:
            await plan_snapshot_service.upsert_plan_snapshot(
                db,
                session_id=self.session_id,
                run_id=self.run_id,
                plan=plan,
                message_id=message_id,
                now=now,
            )

        await self._write(_writer)

    async def record_tool_artifact(
        self,
        *,
        card_id: str,
        kind: str,
        payload: Mapping[str, Any] | None = None,
        message_id: str | None = None,
    ) -> Any:
        """经 lease/fence 校验后幂等持久化本 run 的工具产物卡。

        同一 run/step（cardId）重复事件不重复插入、不覆盖已采纳状态；只
        flush/提交 artifact 行，事件仍由 executor 的 ``tool.artifact`` 发送。
        """

        async def _writer(db: AsyncSession, now: datetime) -> Any:
            return await artifact_service.upsert_tool_artifact(
                db,
                session_id=self.session_id,
                novel_id=self.novel_id,
                run_id=self.run_id,
                card_id=card_id,
                kind=kind,
                payload=payload,
                message_id=message_id,
                now=now,
            )

        return await self._write(_writer)

    async def record_usage(self, usage: RunUsage) -> None:
        if not isinstance(usage, RunUsage):
            raise WorkerStateError("record_usage 需要 RunUsage")
        await self.emit_event(
            EVENT_RUN_USAGE,
            {
                "run_id": self.run_id,
                "tokens_in": usage.tokens_in,
                "tokens_out": usage.tokens_out,
                "cost": usage.cost,
            },
        )

    async def create_attempt(
        self,
        *,
        status: str = "streaming",
        content: str = "",
        message_id: str | None = None,
        tokens_in: int = 0,
        tokens_out: int = 0,
    ) -> str:
        """写一条 attempt 前缀检查点并返回 attempt id（短事务 + fence 校验）。"""

        async def _writer(db: AsyncSession, now: datetime) -> str:
            row = await repo.create_attempt(
                db,
                session_id=self.session_id,
                run_id=self.run_id,
                message_id=message_id,
                status=status,
                content=content,
                tokens_in=tokens_in,
                tokens_out=tokens_out,
                user_id=self.user_id,
            )
            return row.id

        return await self._write(_writer)

    async def update_attempt(
        self,
        attempt_id: str,
        *,
        status: str | None = None,
        content: str | None = None,
        tokens_in: int | None = None,
        tokens_out: int | None = None,
        message_id: str | None = None,
    ) -> None:
        """更新本 run 的 attempt 前缀（短事务 + fence 校验；不实现 2.2 策略）。"""

        async def _writer(db: AsyncSession, now: datetime) -> None:
            attempt = await db.get(AgentAttempt, attempt_id)
            if attempt is None or attempt.run_id != self.run_id:
                raise WorkerStateError(
                    f"attempt 不存在或不属于该 run: {attempt_id}"
                )
            kwargs: dict[str, Any] = {}
            if status is not None:
                kwargs["status"] = status
            if content is not None:
                kwargs["content"] = content
            if tokens_in is not None:
                kwargs["tokens_in"] = tokens_in
            if tokens_out is not None:
                kwargs["tokens_out"] = tokens_out
            if message_id is not None:
                kwargs["message_id"] = message_id
            if kwargs:
                await repo.update_attempt(db, attempt_id, **kwargs)

        await self._write(_writer)

    async def create_request(
        self,
        *,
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
        context_sources: Sequence[Any] = (),
    ) -> str:
        """写一条模型请求头（归属当前 run/session/attempt；短事务 + fence 校验）。

        对应 ``agent_requests``：只保存请求身份/版本哈希与用量，不保存 system
        prompt 明文。attempt_id 必须属于本 run（与 update_attempt 同一归属校验）。
        ``context_sources`` 在同一事务/同一 lease+fence 复核下写入
        ``agent_context_sources``（请求级动态来源与 encrypted 快照）；请求行与来源
        行要么一起提交，要么一起回滚。
        """

        async def _writer(db: AsyncSession, now: datetime) -> str:
            if attempt_id is not None:
                attempt = await db.get(AgentAttempt, attempt_id)
                if attempt is None or attempt.run_id != self.run_id:
                    raise WorkerStateError(
                        f"attempt 不存在或不属于该 run: {attempt_id}"
                    )
            row = await repo.create_request(
                db,
                session_id=self.session_id,
                run_id=self.run_id,
                attempt_id=attempt_id,
                provider=provider,
                model=model,
                context_window=context_window,
                max_output=max_output,
                thinking_json=thinking_json,
                tool_manifest_hash=tool_manifest_hash,
                system_prompt_hash=system_prompt_hash,
                prompt_pack_version=prompt_pack_version,
                persona_hash=persona_hash,
                usage_json=usage_json,
                user_id=self.user_id,
            )
            if context_sources:
                from assistant import agent_context_source_service as source_service

                await source_service.record_context_sources(
                    db,
                    request_id=row.id,
                    session_id=self.session_id,
                    sources=context_sources,
                )
            return row.id

        return await self._write(_writer)

    async def update_request_usage(
        self, request_id: str, *, usage_json: Any
    ) -> None:
        """更新本 run 某条请求的用量（短事务 + fence 校验；不重复记 run.usage）。"""

        async def _writer(db: AsyncSession, now: datetime) -> None:
            row = await db.get(AgentRequest, request_id)
            if (
                row is None
                or row.run_id != self.run_id
                or row.session_id != self.session_id
            ):
                raise WorkerStateError(
                    f"request 不存在或不属于该 run: {request_id}"
                )
            await repo.update_request_usage(db, request_id, usage_json)

        await self._write(_writer)

    async def append_message(
        self,
        *,
        role: str,
        content: str = "",
        kind: str = "",
        payload_json: Any = "{}",
        status: str = "done",
        run_id: str | None = None,
        attempt_id: str | None = None,
        tool_call_id: str | None = None,
    ) -> RunMessageRef:
        """经 lease/fence 校验后追加一条会话消息（短事务，不持锁等模型）。

        默认归属当前 run；``run_id`` 可显式覆盖（例如测试/导入场景）。返回最小
        引用（id/seq），避免调用方在 session 关闭后继续使用 ORM 对象。
        """

        async def _writer(db: AsyncSession, now: datetime) -> RunMessageRef:
            row = await repo.append_message(
                db,
                self.session_id,
                role=role,
                content=content,
                kind=kind,
                payload_json=payload_json,
                status=status,
                run_id=self.run_id if run_id is None else run_id,
                attempt_id=attempt_id,
                tool_call_id=tool_call_id,
                user_id=self.user_id,
            )
            return RunMessageRef(id=row.id, seq=row.seq)

        return await self._write(_writer)


# ── 事件辅助 ────────────────────────────────────────────────────────


async def _append_run_event(
    db: AsyncSession,
    run: AgentRun,
    event_type: str,
    payload: Mapping[str, Any],
) -> None:
    body = dict(payload)
    if (
        event_type == EVENT_RUN_STARTED
        and run.inbox_id
        and "request_id" not in body
    ):
        # c-agent-client-sync 2.3：run 启动事件补稳定 requestId 映射（按用户/session
        # 归属校验，不把别的用户的 inbox 映射到本 run）。只新增字段，不改旧 shape。
        inbox = await db.get(AgentInbox, run.inbox_id)
        if (
            inbox is not None
            and inbox.user_id == run.user_id
            and inbox.session_id == run.session_id
        ):
            body["request_id"] = inbox.request_id
    try:
        await repo.append_event(
            db,
            run.session_id,
            event_type=event_type,
            payload_json=body,
            run_id=run.id,
            user_id=run.user_id,
        )
    except repo.SessionUnavailableError:
        # 会话已被清空/删除（例如删书并发收口）：不因事件写入阻塞 run 收口。
        pass


def _run_started_payload(run: AgentRun, worker_id: str) -> dict[str, Any]:
    return {
        "run_id": run.id,
        "inbox_id": run.inbox_id,
        "status": "running",
        "maintenance_generation": run.maintenance_generation,
        "worker_id": worker_id,
    }


# ── 纯函数：CAS 领取 / 续租 / lease 过期收口 ───────────────────────────


async def _claim_specific_run(
    db: AsyncSession,
    *,
    run_id: str,
    worker_id: str,
    now: datetime,
    lease_ttl: float,
) -> AgentRun | None:
    """CAS：只有 status='running' 且 lease_owner IS NULL 的 run 可被领取。"""
    lease_until = now + timedelta(seconds=lease_ttl)
    result = await db.execute(
        update(AgentRun)
        .where(
            AgentRun.id == run_id,
            AgentRun.status == "running",
            AgentRun.lease_owner.is_(None),
        )
        .values(lease_owner=worker_id, lease_until=lease_until)
        .execution_options(synchronize_session=False)
    )
    if (result.rowcount or 0) == 0:
        return None
    row = (
        await db.scalars(
            select(AgentRun)
            .where(AgentRun.id == run_id)
            .execution_options(populate_existing=True)
        )
    ).first()
    return row


async def claim_run_lease(
    db: AsyncSession,
    *,
    run_id: str,
    worker_id: str,
    now: datetime | None = None,
    lease_ttl: float = DEFAULT_LEASE_TTL_SECONDS,
    snapshot: Mapping[str, Any] | None = None,
) -> ClaimedRun | None:
    """事务内 CAS 领取一个指定 run；无 lease 且 running 才成功。

    调用方负责 commit/rollback 与（可选的）fence 复核；worker 内部封装
    ``AgentWorker.claim_due``。``snapshot`` 只保存在返回对象/内存中。
    """
    if not isinstance(worker_id, str) or not worker_id or len(worker_id) > 128:
        raise ValueError("worker_id 必须是 1..128 字符串")
    if lease_ttl <= 0:
        raise ValueError("lease_ttl 必须为正数")
    ts = now or _utcnow()
    run = await _claim_specific_run(
        db, run_id=run_id, worker_id=worker_id, now=ts, lease_ttl=lease_ttl
    )
    if run is None:
        return None
    return ClaimedRun.from_run(run, snapshot=snapshot)


async def _claim_next_unleased_run(
    db: AsyncSession,
    *,
    worker_id: str,
    now: datetime,
    lease_ttl: float,
    user_id: str | None = None,
    novel_id: str | None = None,
    thread_key: str | None = None,
) -> AgentRun | None:
    while True:
        conditions = [
            AgentRun.status == "running",
            AgentRun.lease_owner.is_(None),
        ]
        if user_id is not None:
            conditions.append(AgentRun.user_id == user_id)
        if novel_id is not None:
            conditions.append(AgentRun.novel_id == novel_id)
        if thread_key is not None:
            conditions.append(AgentRun.thread_key == thread_key)
        candidate = (
            await db.scalars(
                select(AgentRun)
                .where(*conditions)
                .order_by(AgentRun.started_at.asc(), AgentRun.id.asc())
                .limit(1)
            )
        ).first()
        if candidate is None:
            return None
        run = await _claim_specific_run(
            db,
            run_id=candidate.id,
            worker_id=worker_id,
            now=now,
            lease_ttl=lease_ttl,
        )
        if run is not None:
            return run
        # CAS 失败（并发领取/状态变化）：重新读取下一个候选。


async def claim_next_run(
    db: AsyncSession,
    *,
    worker_id: str,
    now: datetime | None = None,
    lease_ttl: float = DEFAULT_LEASE_TTL_SECONDS,
    user_id: str | None = None,
    novel_id: str | None = None,
    thread_key: str | None = None,
) -> ClaimedRun | None:
    """事务内 CAS 领取最早的无 lease running run（不调用 queue 调度）。"""
    if not isinstance(worker_id, str) or not worker_id or len(worker_id) > 128:
        raise ValueError("worker_id 必须是 1..128 字符串")
    if lease_ttl <= 0:
        raise ValueError("lease_ttl 必须为正数")
    ts = now or _utcnow()
    run = await _claim_next_unleased_run(
        db,
        worker_id=worker_id,
        now=ts,
        lease_ttl=lease_ttl,
        user_id=user_id,
        novel_id=novel_id,
        thread_key=thread_key,
    )
    if run is None:
        return None
    return ClaimedRun.from_run(run)


async def renew_run_lease(
    db: AsyncSession,
    *,
    run_id: str,
    worker_id: str,
    now: datetime | None = None,
    lease_ttl: float = DEFAULT_LEASE_TTL_SECONDS,
) -> AgentRun | None:
    """CAS 续租：仍是当前 worker 持有的 running run 才更新 lease_until。

    返回更新后的 run，或 None（非本 worker/终态/已过期或不存在）。lease 过期
    后不会因本函数重新获得所有权（被 sweep 收口或交由重启语义）。
    """
    if lease_ttl <= 0:
        raise ValueError("lease_ttl 必须为正数")
    ts = now or _utcnow()
    lease_until = ts + timedelta(seconds=lease_ttl)
    result = await db.execute(
        update(AgentRun)
        .where(
            AgentRun.id == run_id,
            AgentRun.lease_owner == worker_id,
            AgentRun.status == "running",
            AgentRun.lease_until.is_not(None),
            AgentRun.lease_until > ts,
        )
        .values(lease_until=lease_until)
        .execution_options(synchronize_session=False)
    )
    if (result.rowcount or 0) == 0:
        return None
    return (
        await db.scalars(
            select(AgentRun)
            .where(AgentRun.id == run_id)
            .execution_options(populate_existing=True)
        )
    ).first()


async def release_run_lease(
    db: AsyncSession, *, run_id: str, worker_id: str
) -> bool:
    """清掉本 worker 的 lease（不改变 run 状态）；返回是否命中。"""
    result = await db.execute(
        update(AgentRun)
        .where(AgentRun.id == run_id, AgentRun.lease_owner == worker_id)
        .values(lease_owner=None, lease_until=None)
        .execution_options(synchronize_session=False)
    )
    return bool(result.rowcount)


async def request_run_cancel(
    db: AsyncSession,
    *,
    run_id: str,
    user_id: str | None = None,
    now: datetime | None = None,
) -> AgentRun:
    """协作式取消请求：置 cancel_requested，并把 running → cancelling。

    不会直接写终态；运行中的 worker heartbeat 会观察并取消 executor，随后按
    cancelled(user_stop) 收口。若 run 已终态则幂等返回原行。审批/暂停等非
    running 活跃态只置 cancel_requested 并写事件（具体审批取消沿用现有服务）。
    """
    run = await repo.get_run(db, run_id, user_id=user_id)
    if run is None:
        raise AgentNotFoundError(f"run 不存在或不属于该用户: {run_id}")
    if run.status in TERMINAL_RUN_STATUSES:
        return run
    if run.status == "running":
        validate_run_transition("running", "cancelling")
        run = await repo.update_run_status(
            db,
            run_id,
            status="cancelling",
            expected_status="running",
            cancel_requested=True,
        )
        await _append_run_event(
            db,
            run,
            EVENT_RUN_CANCELLING,
            {
                "run_id": run.id,
                "previous_status": "running",
                "status": "cancelling",
                "status_reason": "user_stop",
                "cancel_requested": True,
            },
        )
    else:
        if not run.cancel_requested:
            run.cancel_requested = True
            await db.flush()
            await _append_run_event(
                db,
                run,
                EVENT_RUN_CANCEL_REQUESTED,
                {
                    "run_id": run.id,
                    "status": run.status,
                    "cancel_requested": True,
                },
            )
    return run


@dataclass(frozen=True)
class LeaseSweepResult:
    run_ids: tuple[str, ...] = ()
    approval_ids: tuple[str, ...] = ()


async def sweep_expired_leases(
    db: AsyncSession,
    *,
    now: datetime | None = None,
    user_id: str | None = None,
    novel_id: str | None = None,
    limits: RuntimeLimits | None = None,
) -> LeaseSweepResult:
    """把 lease 已过期的活跃 run 按“进程重启”语义收口为 interrupted。

    - 不恢复半截 run、不自动执行旧队列（队列按 interrupted 迁移为
      held_after_restart/app_restart，不会自动运行）；
    - 未决 approval 过期（expired）；
    - 不依赖 run 的 lease 是否已被其他人续租：只有 ``lease_until < now`` 命中。
      初次无 lease 的 run 不在此列（它会被正常领取）。
    - 调用方负责 commit。
    """
    ts = now or _utcnow()
    stmt = select(AgentRun).where(
        AgentRun.status.in_(ACTIVE_RUN_STATUSES),
        AgentRun.lease_until.is_not(None),
        AgentRun.lease_until < ts,
    )
    if user_id is not None:
        stmt = stmt.where(AgentRun.user_id == user_id)
    if novel_id is not None:
        stmt = stmt.where(AgentRun.novel_id == novel_id)
    runs = list((await db.scalars(stmt.order_by(AgentRun.started_at, AgentRun.id))).all())
    closed_run_ids: list[str] = []
    approval_ids: list[str] = []
    for run in runs:
        try:
            await queue_service.apply_run_outcome(
                db,
                run_id=run.id,
                status="interrupted",
                status_reason="app_restart",
                limits=limits,
                now=ts,
                auto_dispatch=False,
            )
        except RunStatusConflictError:
            continue
        closed_run_ids.append(run.id)
        expired = await approval_service.expire_pending_for_restart(
            db, run_id=run.id, now=ts
        )
        approval_ids.extend(row.id for row in expired)
    return LeaseSweepResult(
        run_ids=tuple(closed_run_ids), approval_ids=tuple(approval_ids)
    )


async def mark_run_waiting_approval(
    db: AsyncSession,
    *,
    run_id: str,
    worker_id: str,
    approval_request: ApprovalRequest | None = None,
    now: datetime | None = None,
) -> AgentRun | None:
    """CAS：本 worker 持有的 running run → waiting_approval，清除 lease（旧停车协议）。

    返回更新后的 run；不满足（非 running/非本 worker/无 lease）返回 None。
    只写状态与 ``run.waiting_approval`` 事件；绑定与审批创建由调用方完成。
    内存 gate 停车用 ``mark_run_waiting_approval_keep_lease``（保留 lease）。
    """
    ts = now or _utcnow()
    run = await repo.get_run(db, run_id)
    if run is None or run.status != "running" or run.lease_owner != worker_id:
        return None
    if run.lease_until is None or run.lease_until <= ts:
        return None
    validate_run_transition("running", "waiting_approval")
    run = await repo.update_run_status(
        db,
        run_id,
        status="waiting_approval",
        expected_status="running",
        status_reason=None,
        lease_owner=None,
        lease_until=None,
    )
    payload: dict[str, Any] = {
        "run_id": run.id,
        "status": "waiting_approval",
        "inbox_id": run.inbox_id,
    }
    if approval_request is not None:
        if approval_request.approval_id is not None:
            payload["approval_id"] = approval_request.approval_id
        if approval_request.tool_name is not None:
            payload["tool_name"] = approval_request.tool_name
        if approval_request.tool_call_id is not None:
            payload["tool_call_id"] = approval_request.tool_call_id
        if approval_request.payload is not None:
            payload["request"] = dict(approval_request.payload)
    await _append_run_event(
        db, run, EVENT_RUN_WAITING_APPROVAL, payload
    )
    return run


async def mark_run_waiting_approval_keep_lease(
    db: AsyncSession,
    *,
    run_id: str,
    worker_id: str,
    approval_request: ApprovalRequest | None = None,
    now: datetime | None = None,
) -> AgentRun | None:
    """CAS running → waiting_approval，**保留** 本 worker 的 lease/到期时间。

    gate 在内存中等待审批时使用：heartbeat 继续为本 run 续租，之后同一
    executor 任务在批准/拒绝后原地回到 running 并继续，不做跨进程 resume。
    旧的 ``mark_run_waiting_approval``（清 lease、由 resume_waiting 重新领取）
    保持原语义，供流式 executor 的显式停车协议使用。
    """
    ts = now or _utcnow()
    run = await repo.get_run(db, run_id)
    if run is None or run.status != "running" or run.lease_owner != worker_id:
        return None
    if run.lease_until is None or run.lease_until <= ts:
        return None
    validate_run_transition("running", "waiting_approval")
    run = await repo.update_run_status(
        db,
        run_id,
        status="waiting_approval",
        expected_status="running",
        status_reason=None,
    )
    payload: dict[str, Any] = {
        "run_id": run.id,
        "status": "waiting_approval",
        "inbox_id": run.inbox_id,
        "in_memory": True,
        "lease_kept": True,
        "worker_id": worker_id,
    }
    if approval_request is not None:
        if approval_request.approval_id is not None:
            payload["approval_id"] = approval_request.approval_id
        if approval_request.tool_name is not None:
            payload["tool_name"] = approval_request.tool_name
        if approval_request.tool_call_id is not None:
            payload["tool_call_id"] = approval_request.tool_call_id
        if approval_request.payload is not None:
            payload["request"] = dict(approval_request.payload)
    await _append_run_event(db, run, EVENT_RUN_WAITING_APPROVAL, payload)
    return run


async def resume_waiting_run_in_place(
    db: AsyncSession,
    *,
    run_id: str,
    worker_id: str,
    now: datetime | None = None,
    lease_ttl: float = DEFAULT_LEASE_TTL_SECONDS,
) -> AgentRun | None:
    """CAS：保留 lease 的 waiting_approval → running（原地 gate 继续）。

    仅接受仍由同一 worker 持有且未过期 lease 的 waiting run；lease 被他人持有/
    已过期时返回 None（调用方必须 fail-closed，不得执行工具）。续租到
    ``now + lease_ttl`` 并写 ``run.resumed`` 事件。
    """
    if lease_ttl <= 0:
        raise ValueError("lease_ttl 必须为正数")
    ts = now or _utcnow()
    run = await repo.get_run(db, run_id)
    if run is None or run.status != "waiting_approval":
        return None
    if run.lease_owner != worker_id:
        return None
    if run.lease_until is None or run.lease_until <= ts:
        return None
    validate_run_transition("waiting_approval", "running")
    lease_until = ts + timedelta(seconds=lease_ttl)
    result = await db.execute(
        update(AgentRun)
        .where(
            AgentRun.id == run_id,
            AgentRun.status == "waiting_approval",
            AgentRun.lease_owner == worker_id,
        )
        .values(
            status="running",
            status_reason=None,
            lease_until=lease_until,
        )
        .execution_options(synchronize_session=False)
    )
    if (result.rowcount or 0) == 0:
        return None
    updated = (
        await db.scalars(
            select(AgentRun)
            .where(AgentRun.id == run_id)
            .execution_options(populate_existing=True)
        )
    ).first()
    if updated is None:
        return None
    await _append_run_event(
        db,
        updated,
        EVENT_RUN_RESUMED,
        {
            "run_id": updated.id,
            "status": "running",
            "previous_status": "waiting_approval",
            "worker_id": worker_id,
            "in_place": True,
        },
    )
    return updated


async def resume_waiting_run(
    db: AsyncSession,
    *,
    run_id: str,
    worker_id: str,
    now: datetime | None = None,
    lease_ttl: float = DEFAULT_LEASE_TTL_SECONDS,
) -> AgentRun | None:
    """CAS：waiting_approval → running 并重新写 lease；失败/已收口返回 None。

    审批是否已批准、执行前复核等由调用方（审批命令/callback）负责；本函数只
    做 worker 可继续执行的状态 + lease 领取。若 fence/generation 已失效，会
    先按 cancelled(maintenance_fence) 收口该 run 并返回 None，避免幽灵写。
    """
    if lease_ttl <= 0:
        raise ValueError("lease_ttl 必须为正数")
    ts = now or _utcnow()
    run = await repo.get_run(db, run_id)
    if run is None or run.status != "waiting_approval":
        return None
    validation = await fence_service.check_worker_commit(db, run=run)
    if not validation.ok:
        reason = validation.reason or ""
        if reason not in ("run_not_active", "run_not_found"):
            try:
                await queue_service.apply_run_outcome(
                    db,
                    run_id=run.id,
                    status="cancelled",
                    status_reason="maintenance_fence",
                    limits=None,
                    now=ts,
                    auto_dispatch=False,
                )
                await approval_service.cancel_pending_for_run(
                    db, run.id, reason="maintenance_fence", now=ts
                )
                await question_service.cancel_pending_for_run(db, run.id, now=ts)
            except RunStatusConflictError:
                pass
        return None
    validate_run_transition("waiting_approval", "running")
    lease_until = ts + timedelta(seconds=lease_ttl)
    result = await db.execute(
        update(AgentRun)
        .where(
            AgentRun.id == run_id,
            AgentRun.status == "waiting_approval",
            AgentRun.lease_owner.is_(None),
        )
        .values(
            status="running",
            status_reason=None,
            lease_owner=worker_id,
            lease_until=lease_until,
        )
        .execution_options(synchronize_session=False)
    )
    if (result.rowcount or 0) == 0:
        return None
    updated = (
        await db.scalars(
            select(AgentRun)
            .where(AgentRun.id == run_id)
            .execution_options(populate_existing=True)
        )
    ).first()
    if updated is None:
        return None
    await _append_run_event(
        db,
        updated,
        EVENT_RUN_RESUMED,
        {
            "run_id": updated.id,
            "status": "running",
            "previous_status": "waiting_approval",
            "worker_id": worker_id,
        },
    )
    return updated


# ── Worker 编排 ──────────────────────────────────────────────────────


@dataclass(frozen=True)
class RunExecutionRecord:
    """一次 ``AgentWorker.execute_claimed`` / ``run_once`` 的结果摘要。"""

    run_id: str
    status: str
    status_reason: str | None = None
    already_terminal: bool = False
    waiting_approval: bool = False
    lease_lost: bool = False
    skipped: bool = False
    error: str | None = None
    followup_run_ids: tuple[str, ...] = ()


class AgentWorker:
    """线程队列 worker：领取 run → 注入 executor → 统一终态/队列迁移。"""

    def __init__(
        self,
        *,
        session_factory: Any,
        executor: RunExecutor | StreamingRunExecutor,
        worker_id: str | None = None,
        limits: RuntimeLimits | None = None,
        lease_ttl: float = DEFAULT_LEASE_TTL_SECONDS,
        heartbeat_interval: float = DEFAULT_HEARTBEAT_INTERVAL_SECONDS,
        clock: Callable[[], datetime] | None = None,
        claim_retries: int = DEFAULT_CLAIM_RETRIES,
    ) -> None:
        if not callable(session_factory):
            raise TypeError("session_factory 必须可调用（返回 AsyncSession 上下文）")
        if not isinstance(lease_ttl, (int, float)) or lease_ttl <= 0:
            raise ValueError("lease_ttl 必须为正数")
        if (
            not isinstance(heartbeat_interval, (int, float))
            or heartbeat_interval <= 0
            or heartbeat_interval >= lease_ttl
        ):
            raise ValueError("heartbeat_interval 必须 >0 且小于 lease_ttl")
        if isinstance(claim_retries, bool) or not isinstance(claim_retries, int) or claim_retries < 1:
            raise ValueError("claim_retries 必须是正整数")
        resolved_worker_id = worker_id or f"agent-worker-{uuid.uuid4()}"
        if not isinstance(resolved_worker_id, str) or not resolved_worker_id or len(resolved_worker_id) > 128:
            raise ValueError("worker_id 必须是 1..128 字符串")
        self.session_factory = session_factory
        self.executor = executor
        self.worker_id = resolved_worker_id
        self.limits = limits or RuntimeLimits()
        self.lease_ttl = float(lease_ttl)
        self.heartbeat_interval = float(heartbeat_interval)
        self._clock = clock or _utcnow
        self.claim_retries = claim_retries
        #: run_once() 收口后自动调度产生、已领取但尚未执行的后续 run（含 snapshot）。
        self._ready: list[ClaimedRun] = []

    def _now(self) -> datetime:
        return self._clock()

    # ── 领取 ────────────────────────────────────────────────────────

    async def claim_due(
        self,
        *,
        user_id: str | None = None,
        novel_id: str | None = None,
        now: datetime | None = None,
        sweep_expired: bool = True,
    ) -> list[ClaimedRun]:
        """调度 queued 线程并领取 run（含仅内存 snapshot）；必要时先 sweep lease。

        同一 ``BEGIN IMMEDIATE`` 事务里执行 dispatch + CAS lease，确保被派发的
        run 和 snapshot 配对地留在本 worker，而不会被另一个 worker 领走后错配。
        """
        attempts = self.claim_retries
        last_error: BaseException | None = None
        for attempt in range(attempts):
            try:
                return await self._claim_due_once(
                    user_id=user_id,
                    novel_id=novel_id,
                    now=now or self._now(),
                    sweep_expired=sweep_expired,
                )
            except (OperationalError, QueueBusyError) as exc:
                if isinstance(exc, OperationalError) and not _is_busy_error(exc):
                    raise
                last_error = exc
                await asyncio.sleep(0.01 * (attempt + 1))
        if last_error is not None:
            raise last_error
        return []

    async def _claim_due_once(
        self,
        *,
        user_id: str | None,
        novel_id: str | None,
        now: datetime,
        sweep_expired: bool,
    ) -> list[ClaimedRun]:
        async with self.session_factory() as db:
            await _begin_immediate(db)
            if sweep_expired:
                await sweep_expired_leases(
                    db,
                    now=now,
                    user_id=user_id,
                    novel_id=novel_id,
                    limits=self.limits,
                )
            results: list[DispatchResult] = []
            if user_id is not None:
                results = await queue_service.dispatch_available(
                    db,
                    user_id=user_id,
                    novel_id=novel_id,
                    limits=self.limits,
                    now=now,
                )
            else:
                user_rows = (
                    await db.scalars(
                        select(AgentInbox.user_id)
                        .where(AgentInbox.status == "queued")
                        .distinct()
                        .order_by(AgentInbox.user_id)
                    )
                ).all()
                for uid in user_rows:
                    results.extend(
                        await queue_service.dispatch_available(
                            db,
                            user_id=str(uid),
                            novel_id=novel_id,
                            limits=self.limits,
                            now=now,
                        )
                    )
            claimed = await self._claim_dispatch_results(db, results, now=now)
            # 领取同样存在但无 dispatch snapshot 的 run（例如 continue/fence
            # 释放/其他路径已自动调度但未领取的 run）。
            while True:
                run = await _claim_next_unleased_run(
                    db,
                    worker_id=self.worker_id,
                    now=now,
                    lease_ttl=self.lease_ttl,
                    user_id=user_id,
                    novel_id=novel_id,
                )
                if run is None:
                    break
                validation = await fence_service.check_worker_commit(db, run=run)
                if not validation.ok:
                    await self._close_invalid_claim(db, run, validation, now=now)
                    continue
                await _append_run_event(
                    db,
                    run,
                    EVENT_RUN_STARTED,
                    _run_started_payload(run, self.worker_id),
                )
                claimed.append(ClaimedRun.from_run(run))
            await db.commit()
            return claimed

    async def _claim_dispatch_results(
        self,
        db: AsyncSession,
        results: list[DispatchResult],
        *,
        now: datetime,
    ) -> list[ClaimedRun]:
        claimed: list[ClaimedRun] = []
        for dispatch in results:
            if dispatch.run is None or dispatch.outcome != "dispatched":
                continue
            run = await _claim_specific_run(
                db,
                run_id=dispatch.run.id,
                worker_id=self.worker_id,
                now=now,
                lease_ttl=self.lease_ttl,
            )
            if run is None:
                continue
            validation = await fence_service.check_worker_commit(db, run=run)
            if not validation.ok:
                await self._close_invalid_claim(db, run, validation, now=now)
                continue
            await _append_run_event(
                db,
                run,
                EVENT_RUN_STARTED,
                _run_started_payload(run, self.worker_id),
            )
            claimed.append(ClaimedRun.from_run(run, snapshot=dispatch.snapshot))
        return claimed

    async def claim_dispatch_result(
        self,
        db: AsyncSession,
        dispatch: DispatchResult,
        *,
        now: datetime | None = None,
    ) -> ClaimedRun | None:
        """供命令层/后续集成把 queue 返回的 dispatch（含 snapshot）交给本 worker。

        调用方需在同一个数据库事务里把返回的 ClaimedRun 交给 worker 执行并
        commit。保留 snapshot 在内存，不写回任何表。
        """
        claimed = await self._claim_dispatch_results(
            db, [dispatch], now=now or self._now()
        )
        return claimed[0] if claimed else None

    async def _close_invalid_claim(
        self,
        db: AsyncSession,
        run: AgentRun,
        validation: Any,
        *,
        now: datetime,
    ) -> None:
        reason = getattr(validation, "reason", "") or ""
        if reason in ("run_not_active", "run_not_found"):
            return
        status_reason = (
            "maintenance_fence"
            if reason in ("maintenance_fence_active", "generation_stale")
            else "worker_invalid_state"
        )
        try:
            await queue_service.apply_run_outcome(
                db,
                run_id=run.id,
                status="cancelled",
                status_reason=status_reason,
                limits=self.limits,
                now=now,
                auto_dispatch=False,
            )
        except RunStatusConflictError:
            return
        await approval_service.cancel_pending_for_run(
            db, run.id, reason=status_reason, now=now
        )
        await question_service.cancel_pending_for_run(db, run.id, now=now)

    # ── 执行 ────────────────────────────────────────────────────────

    async def _assert_lease_and_fence(
        self,
        db: AsyncSession,
        run_id: str,
        *,
        now: datetime,
        allow_cancelling: bool = False,
        allow_waiting_approval: bool = False,
    ) -> AgentRun:
        run = await repo.get_run(db, run_id)
        if run is None:
            raise LeaseLostError(f"run 不存在: {run_id}")
        # 默认只有 running 可写；RunContext 的落库入口在取消收口时允许
        # cancelling（仅 lease+fence 仍有效时）写已交付前缀/部分消息。
        if (
            run.status != "running"
            and not (allow_cancelling and run.status == "cancelling")
            and not (
                allow_waiting_approval and run.status == "waiting_approval"
            )
        ):
            raise LeaseLostError(f"run 已非 running: {run.status}")
        if run.lease_owner != self.worker_id:
            raise LeaseLostError(
                f"run lease 不属于当前 worker: {run.lease_owner!r}"
            )
        if run.lease_until is None or run.lease_until <= now:
            raise LeaseLostError("run lease 已过期")
        validation = await fence_service.check_worker_commit(db, run=run)
        if not validation.ok:
            raise WorkerCommitRejectedError(validation)
        return run

    async def _invoke_executor(self, ctx: RunContext) -> RunExecutionResult:
        executor = self.executor
        execute = getattr(executor, "execute", None)
        if callable(execute):
            outcome = execute(ctx)
            if inspect.isawaitable(outcome):
                outcome = await outcome
            if isinstance(outcome, RunExecutionResult):
                return outcome
            if hasattr(outcome, "__aiter__"):
                return await self._consume_stream(outcome, ctx)
            raise ExecutorProtocolError(
                "executor.execute 必须返回 RunExecutionResult（或 async iterator）"
            )
        stream = getattr(executor, "stream", None)
        if callable(stream):
            return await self._consume_stream(stream(ctx), ctx)
        raise ExecutorProtocolError(
            "executor 必须实现 async execute(context) 或 stream(context)"
        )

    async def _consume_stream(
        self, stream: AsyncIterator[Any], ctx: RunContext
    ) -> RunExecutionResult:
        final: RunExecutionResult | None = None
        try:
            async for event in stream:
                if isinstance(event, StreamCompleted):
                    final = event.result
                    break
                if isinstance(event, RunExecutionResult):
                    final = event
                    break
                if isinstance(event, EventEmitted):
                    await ctx.emit_event(event.event_type, event.payload)
                    continue
                if isinstance(event, UsageUpdated):
                    await ctx.record_usage(event.usage)
                    continue
                if isinstance(event, ApprovalRequested):
                    final = RunExecutionResult(
                        outcome="waiting_approval",
                        approval_request=event.request,
                    )
                    break
                raise ExecutorProtocolError(
                    f"未知的 executor stream 事件: {type(event).__name__}"
                )
        finally:
            aclose = getattr(stream, "aclose", None)
            if callable(aclose):
                try:
                    await aclose()
                except Exception:  # noqa: BLE001 - 关闭生成器失败不掩盖主结果
                    pass
        if final is None:
            final = RunExecutionResult(outcome="completed")
        return final

    async def _heartbeat_loop(self, ctx: RunContext) -> None:
        while True:
            try:
                await asyncio.sleep(self.heartbeat_interval)
            except asyncio.CancelledError:
                return
            if ctx.cancel_event.is_set():
                return
            try:
                await self._heartbeat_once(ctx)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - 记录后让 finalize 按 failed 收口
                ctx.heartbeat_error = exc
                ctx.request_cancel("heartbeat_error")
                return
            if ctx.cancel_reason is not None:
                return

    async def _heartbeat_once(self, ctx: RunContext) -> None:
        now = self._now()
        async with self.session_factory() as db:
            await _begin_immediate(db)
            run = await repo.get_run(db, ctx.run_id)
            if run is None:
                await db.rollback()
                ctx.request_cancel("run_missing")
                return
            if run.status in TERMINAL_RUN_STATUSES:
                await db.rollback()
                ctx.request_cancel("run_terminal")
                return
            if run.lease_owner != self.worker_id:
                await db.rollback()
                ctx.request_cancel("lease_lost")
                return
            if run.cancel_requested or run.status == "cancelling":
                if run.status == "running":
                    validate_run_transition("running", "cancelling")
                    await repo.update_run_status(
                        db,
                        run.id,
                        status="cancelling",
                        expected_status="running",
                        cancel_requested=True,
                    )
                    await _append_run_event(
                        db,
                        run,
                        EVENT_RUN_CANCELLING,
                        {
                            "run_id": run.id,
                            "previous_status": "running",
                            "status": "cancelling",
                            "status_reason": "user_stop",
                            "cancel_requested": True,
                        },
                    )
                await db.commit()
                ctx.request_cancel("cancel_requested")
                return
            validation = await fence_service.check_worker_commit(db, run=run)
            if not validation.ok:
                await db.rollback()
                ctx.request_cancel(validation.reason or "fence_rejected")
                return
            if run.lease_until is None or run.lease_until <= now:
                await db.rollback()
                ctx.request_cancel("lease_lost")
                return
            lease_until = now + timedelta(seconds=self.lease_ttl)
            # 审批 gate 在内存中等待时 run 为 waiting_approval 且仍由本 worker
            # 持有 lease；heartbeat 必须继续续租，不能按“非 running 即失租”
            # 提前终止等待（旧等待协议会先释放 lease，再走 resume_waiting）。
            renewable_statuses = ("running", "waiting_approval")
            if run.status not in renewable_statuses:
                await db.rollback()
                ctx.request_cancel("lease_lost")
                return
            result = await db.execute(
                update(AgentRun)
                .where(
                    AgentRun.id == run.id,
                    AgentRun.lease_owner == self.worker_id,
                    AgentRun.status == run.status,
                )
                .values(lease_until=lease_until)
                .execution_options(synchronize_session=False)
            )
            if (result.rowcount or 0) == 0:
                await db.rollback()
                ctx.request_cancel("lease_lost")
                return
            await db.commit()

    async def _finalize(
        self,
        ctx: RunContext,
        result: RunExecutionResult | None,
        error: BaseException | None,
    ) -> tuple[RunExecutionRecord, list[ClaimedRun]]:
        now = self._now()
        async with self.session_factory() as db:
            await _begin_immediate(db)
            run = await repo.get_run(db, ctx.run_id)
            if run is None:
                await db.rollback()
                return (
                    RunExecutionRecord(
                        run_id=ctx.run_id,
                        status="missing",
                        skipped=True,
                        lease_lost=True,
                    ),
                    [],
                )
            if run.status in TERMINAL_RUN_STATUSES:
                record = RunExecutionRecord(
                    run_id=run.id,
                    status=run.status,
                    status_reason=run.status_reason,
                    already_terminal=True,
                )
                await db.rollback()
                return record, []
            # lease 已丢失（过期/被他人持有）：不写任何终态，留给 sweep/重启收口。
            if (
                run.lease_owner != self.worker_id
                or run.lease_until is None
                or run.lease_until <= now
                or ctx.cancel_reason == "lease_lost"
            ):
                record = RunExecutionRecord(
                    run_id=run.id,
                    status=run.status,
                    status_reason=run.status_reason,
                    lease_lost=True,
                    skipped=True,
                )
                await db.rollback()
                return record, []
            validation = await fence_service.check_worker_commit(db, run=run)
            if not validation.ok:
                reason = validation.reason or "fence_rejected"
                if reason in ("run_not_active", "run_not_found"):
                    record = RunExecutionRecord(
                        run_id=run.id,
                        status=run.status,
                        status_reason=run.status_reason,
                    )
                    await db.rollback()
                    return record, []
                status_reason = (
                    "maintenance_fence"
                    if reason in ("maintenance_fence_active", "generation_stale")
                    else "worker_invalid_state"
                )
                try:
                    await queue_service.apply_run_outcome(
                        db,
                        run_id=run.id,
                        status="cancelled",
                        status_reason=status_reason,
                        limits=self.limits,
                        now=now,
                        auto_dispatch=False,
                    )
                    await approval_service.cancel_pending_for_run(
                        db, run.id, reason=status_reason, now=now
                    )
                    await question_service.cancel_pending_for_run(db, run.id, now=now)
                except RunStatusConflictError:
                    await db.rollback()
                    return (
                        RunExecutionRecord(
                            run_id=run.id,
                            status="conflict",
                            skipped=True,
                        ),
                        [],
                    )
                await db.commit()
                return (
                    RunExecutionRecord(
                        run_id=run.id,
                        status="cancelled",
                        status_reason=status_reason,
                    ),
                    [],
                )

            cancel_reason = ctx.cancel_reason
            target: RunExecutionResult
            if (
                run.cancel_requested
                or run.status == "cancelling"
                or cancel_reason
                in ("cancel_requested", "run_terminal", "executor_cancelled")
            ):
                target = RunExecutionResult(
                    outcome="cancelled", status_reason="user_stop"
                )
            elif cancel_reason == "heartbeat_error":
                target = RunExecutionResult(
                    outcome="failed",
                    status_reason="worker_error",
                    error=(
                        f"heartbeat failed: {ctx.heartbeat_error!r}"
                        if ctx.heartbeat_error is not None
                        else "heartbeat failed"
                    ),
                )
            elif error is not None:
                target = RunExecutionResult(
                    outcome="failed",
                    status_reason="executor_error",
                    error=f"{type(error).__name__}: {error}",
                )
            elif result is None:
                target = RunExecutionResult(
                    outcome="failed",
                    status_reason="executor_error",
                    error="executor produced no result",
                )
            else:
                target = result

            if target.outcome == "waiting_approval":
                validate_run_transition(run.status, "waiting_approval")
                run = await repo.update_run_status(
                    db,
                    run.id,
                    status="waiting_approval",
                    expected_status=("running",),
                    status_reason=None,
                    lease_owner=None,
                    lease_until=None,
                )
                payload: dict[str, Any] = {
                    "run_id": run.id,
                    "status": "waiting_approval",
                    "inbox_id": run.inbox_id,
                }
                request = target.approval_request
                if request is not None:
                    if request.approval_id is not None:
                        payload["approval_id"] = request.approval_id
                    if request.tool_name is not None:
                        payload["tool_name"] = request.tool_name
                    if request.tool_call_id is not None:
                        payload["tool_call_id"] = request.tool_call_id
                    if request.payload is not None:
                        payload["request"] = dict(request.payload)
                await _append_run_event(
                    db, run, EVENT_RUN_WAITING_APPROVAL, payload
                )
                await db.commit()
                return (
                    RunExecutionRecord(
                        run_id=run.id,
                        status="waiting_approval",
                        waiting_approval=True,
                    ),
                    [],
                )

            if target.usage is not None:
                await _append_run_event(
                    db,
                    run,
                    EVENT_RUN_USAGE,
                    {
                        "run_id": run.id,
                        "tokens_in": target.usage.tokens_in,
                        "tokens_out": target.usage.tokens_out,
                        "cost": target.usage.cost,
                    },
                )

            reason = target.status_reason
            if target.outcome == "cancelled" and (
                run.cancel_requested or run.status == "cancelling"
            ):
                reason = "user_stop"
            if target.outcome == "cancelled" and reason is None:
                reason = "user_stop"
            if target.outcome == "failed" and reason is None:
                reason = "executor_error"
            if target.outcome == "budget_exhausted" and reason is None:
                reason = "budget_exhausted"
            if reason is not None:
                reason = str(reason)[:32]
            try:
                await queue_service.apply_run_outcome(
                    db,
                    run_id=run.id,
                    status=target.outcome,
                    status_reason=reason,
                    limits=self.limits,
                    now=now,
                    auto_dispatch=False,
                    budget_trigger=(
                        target.budget_trigger
                        if target.outcome == "budget_exhausted"
                        else None
                    ),
                )
                await approval_service.cancel_pending_for_run(
                    db, run.id, reason=target.outcome, now=now
                )
                await question_service.cancel_pending_for_run(db, run.id, now=now)
            except RunStatusConflictError:
                await db.rollback()
                return (
                    RunExecutionRecord(
                        run_id=run.id, status="conflict", skipped=True
                    ),
                    [],
                )
            # 终态收口后在同一事务里补做 queue.apply_run_outcome 原本会自动做的
            # 并发名额释放调度；自行调用 dispatch_available 才能拿到并领取下一条
            # 的仅内存 snapshot（apply_run_outcome 只返回 run，不返回 snapshot）。
            dispatches = await queue_service.dispatch_available(
                db,
                user_id=run.user_id,
                limits=self.limits,
                now=now,
            )
            followups = await self._claim_dispatch_results(db, dispatches, now=now)
            await db.commit()
            return (
                RunExecutionRecord(
                    run_id=run.id,
                    status=target.outcome,
                    status_reason=reason,
                    error=target.error,
                    followup_run_ids=tuple(f.run_id for f in followups),
                ),
                followups,
            )

    async def _execute_claimed(
        self, claimed: ClaimedRun
    ) -> tuple[RunExecutionRecord, list[ClaimedRun]]:
        ctx = RunContext(worker=self, claimed=claimed)
        try:
            await ctx.check_commit()
        except WorkerCommitRejectedError as exc:
            ctx.cancel_reason = exc.reason or "fence_rejected"
            return await self._finalize(ctx, None, None)
        except LeaseLostError:
            ctx.cancel_reason = "lease_lost"
            return await self._finalize(ctx, None, None)

        executor_task = asyncio.create_task(self._invoke_executor(ctx))
        ctx._executor_task = executor_task
        heartbeat_task = asyncio.create_task(self._heartbeat_loop(ctx))
        result: RunExecutionResult | None = None
        error: BaseException | None = None
        try:
            try:
                result = await executor_task
            except asyncio.CancelledError:
                if ctx.cancel_reason is None and not ctx.cancel_event.is_set():
                    ctx.cancel_reason = "executor_cancelled"
                    ctx.cancel_event.set()
            except Exception as exc:  # noqa: BLE001 - executor 异常按 failed 收口
                error = exc
        finally:
            heartbeat_task.cancel()
            await asyncio.gather(heartbeat_task, return_exceptions=True)
            ctx._executor_task = None
            ctx.clear_dispatch_snapshot()
        # 注：result.usage 不在这里写事件；统一由 _finalize 在同一个受校验的
        # 短事务里写 run.usage + run.terminal，避免重复事件。
        record, followups = await self._finalize(ctx, result, error)
        if followups:
            record = replace(
                record,
                followup_run_ids=tuple(f.run_id for f in followups),
            )
        return record, followups

    async def execute_claimed(self, claimed: ClaimedRun) -> RunExecutionRecord:
        """执行一个本 worker 已领取的 run；自动收口终态并把后续 run 暂存。"""
        record, followups = await self._execute_claimed(claimed)
        self._ready.extend(followups)
        return record

    async def resume_waiting(
        self, run_id: str, *, now: datetime | None = None
    ) -> RunExecutionRecord | None:
        """显式恢复 waiting_approval run（审批通过后的 callback/resume API）。

        审批命令/批准校验不在此实现；调用方确认可恢复后调用。CAS 将 run 置回
        running 并重新领取 lease，然后执行 executor（dispatch snapshot 已丢弃，
        不会从未经授权的位置重建）。
        """
        ts = now or self._now()
        async with self.session_factory() as db:
            await _begin_immediate(db)
            run = await resume_waiting_run(
                db,
                run_id=run_id,
                worker_id=self.worker_id,
                now=ts,
                lease_ttl=self.lease_ttl,
            )
            if run is None:
                await db.rollback()
                return None
            claimed = ClaimedRun.from_run(run, snapshot=None, resumed=True)
            await db.commit()
        record, followups = await self._execute_claimed(claimed)
        self._ready.extend(followups)
        return record

    async def run_once(
        self,
        *,
        user_id: str | None = None,
        novel_id: str | None = None,
        now: datetime | None = None,
    ) -> list[RunExecutionRecord]:
        """执行一批：优先执行上批收口后自动派发的后续 run，否则领取新 run。"""
        pending = list(self._ready)
        self._ready.clear()
        if not pending:
            pending = await self.claim_due(
                user_id=user_id, novel_id=novel_id, now=now
            )
        if not pending:
            return []
        results = await asyncio.gather(
            *(self._execute_claimed(claimed) for claimed in pending)
        )
        records: list[RunExecutionRecord] = []
        for record, followups in results:
            records.append(record)
            self._ready.extend(followups)
        return records

    async def run_until_idle(
        self,
        *,
        user_id: str | None = None,
        novel_id: str | None = None,
        max_batches: int = 100,
    ) -> list[RunExecutionRecord]:
        """连续执行（含正常完成自动下一条）直到没有可执行 run 或达到批次上限。"""
        records: list[RunExecutionRecord] = []
        for _ in range(max_batches):
            batch = await self.run_once(user_id=user_id, novel_id=novel_id)
            if not batch:
                break
            records.extend(batch)
        return records

    async def run_forever(
        self,
        *,
        stop_event: asyncio.Event | None = None,
        poll_interval: float = 1.0,
        user_id: str | None = None,
    ) -> None:
        """daemon 循环骨架；不会在 import 时启动，由调用方显式运行。"""
        if poll_interval <= 0:
            raise ValueError("poll_interval 必须为正数")
        while True:
            if stop_event is not None and stop_event.is_set():
                return
            await self.run_until_idle(user_id=user_id)
            if stop_event is None:
                await asyncio.sleep(poll_interval)
            else:
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=poll_interval)
                except TimeoutError:
                    pass


__all__ = [
    "ALLOWED_RUN_TRANSITIONS",
    "DEFAULT_HEARTBEAT_INTERVAL_SECONDS",
    "DEFAULT_LEASE_TTL_SECONDS",
    "EVENT_RUN_CANCELLING",
    "EVENT_RUN_CANCEL_REQUESTED",
    "EVENT_RUN_RESUMED",
    "EVENT_RUN_STARTED",
    "EVENT_RUN_USAGE",
    "EVENT_RUN_WAITING_APPROVAL",
    "EXECUTOR_OUTCOMES",
    "AgentWorker",
    "ApprovalRequest",
    "ApprovalRequested",
    "ClaimedRun",
    "EventEmitted",
    "ExecutorProtocolError",
    "LeaseLostError",
    "LeaseSweepResult",
    "LeaseUnavailableError",
    "RunContext",
    "RunExecutionRecord",
    "RunExecutionResult",
    "RunExecutor",
    "RunMessageRef",
    "RunUsage",
    "StreamCompleted",
    "StreamingRunExecutor",
    "UsageUpdated",
    "WorkerError",
    "WorkerStateError",
    "claim_next_run",
    "claim_run_lease",
    "mark_run_waiting_approval",
    "mark_run_waiting_approval_keep_lease",
    "release_run_lease",
    "renew_run_lease",
    "request_run_cancel",
    "resume_waiting_run",
    "resume_waiting_run_in_place",
    "sweep_expired_leases",
    "validate_run_transition",
]
