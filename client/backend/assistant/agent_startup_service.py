"""c-agent-runtime-sqlite 2.3: 进程启动清理。

启动时**不等待 lease 过期**，立即收口上一实例遗留状态：

1. 全部 ``running/waiting_approval/cancelling`` run → ``interrupted``
   （status_reason=``app_restart``），未决 runtime approval → ``expired``，
   全部待处理 inbox（含原 ``paused``/``held_*``）→ ``held_after_restart`` /
   ``app_restart``，不自动运行。run/approval/queue 部分复用
   ``agent_queue_service.hold_queues_for_restart``，并补
   ``approval_service.expire_pending_for_restart`` 覆盖没有活跃 run 的 pending
   approval。
2. 未闭合 turn 收口：仍处于 streaming/running/... 的 message/attempt 关闭为
   ``interrupted``；content 为空时补固定占位文案（保留已产出前缀）。
3. 刚被 interrupted 且完全没有 assistant 消息的 run，补一条 deterministic id
   的 synthetic assistant 结果（status=``interrupted``，payload 带
   ``synthetic: true`` / ``reason: app_restart``），并写 ``run.turn_closed``
   收口事件。已有 streaming 前缀的消息只关闭不改写内容。
4. 幂等：重复调用不会再命中 active run / 未闭 message / synthetic id，无新写入。
   空库调用无副作用。

本模块只提供可调用的启动入口，不接入 main lifespan；调用方负责 commit/rollback。
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from assistant import agent_approval_service as approval_service
from assistant import agent_question_service as question_service
from assistant import agent_queue_service as queue_service
from assistant import agent_repository as repo
from assistant.agent_queue_service import QueueHoldResult
from assistant.agent_runtime_limits import RuntimeLimits
from models.agent_runtime import AgentAttempt, AgentMessage, AgentRun, AgentSession

#: 与 importer 保持同一收口语义：这些状态视为“未闭合/半截”。
RUNNING_MESSAGE_STATUSES = frozenset(
    {"streaming", "running", "pending", "in_progress", "generating"}
)
RUNNING_ATTEMPT_STATUSES = frozenset(
    {"streaming", "running", "pending", "in_progress", "generating"}
)

#: 与 importer 的空内容占位一致，避免永久空白/流式气泡。
SYNTHETIC_INTERRUPTED_CONTENT = "（这一轮没有完成——上次中途被打断了。）"

EVENT_TURN_CLOSED = "run.turn_closed"

_SYNTHETIC_MESSAGE_NAMESPACE = uuid.UUID("6f4a0e6e-9a10-4c1e-9a7c-2a5b6f0a1c7d")


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _synthetic_message_id(run_id: str) -> str:
    return str(uuid.uuid5(_SYNTHETIC_MESSAGE_NAMESPACE, f"interrupted-run:{run_id}"))


@dataclass(frozen=True)
class StartupCleanupResult:
    """一次启动清理的结果（重复调用应为空 / changed=False）。"""

    run_ids: tuple[str, ...] = ()
    approval_ids: tuple[str, ...] = ()
    held_item_ids: tuple[str, ...] = ()
    closed_message_ids: tuple[str, ...] = ()
    closed_attempt_ids: tuple[str, ...] = ()
    synthetic_message_ids: tuple[str, ...] = ()
    #: 从模型 attempt 前缀恢复出来的 interrupted assistant 消息（不是占位符）。
    recovered_message_ids: tuple[str, ...] = ()
    hold: QueueHoldResult | None = None

    @property
    def changed(self) -> bool:
        return bool(
            self.run_ids
            or self.approval_ids
            or self.held_item_ids
            or self.closed_message_ids
            or self.closed_attempt_ids
            or self.synthetic_message_ids
            or self.recovered_message_ids
        )

    @property
    def already_clean(self) -> bool:
        return not self.changed


async def _append_turn_closed_event(
    db: AsyncSession,
    *,
    session_id: str,
    user_id: str | None,
    run_id: str | None,
    payload: dict[str, Any],
) -> None:
    try:
        await repo.append_event(
            db,
            session_id,
            event_type=EVENT_TURN_CLOSED,
            payload_json=payload,
            run_id=run_id,
            user_id=user_id,
        )
    except repo.SessionUnavailableError:
        # 会话已清空/删除：不阻塞启动清理。
        pass


async def startup_cleanup(
    db: AsyncSession,
    *,
    user_id: str | None = None,
    limits: RuntimeLimits | None = None,
    now: datetime | None = None,
) -> StartupCleanupResult:
    """进程启动清理入口（按 user 或全量）；幂等，调用方负责 commit。

    ``user_id=None`` 表示全量清理所有账号；给 ``user_id`` 只清理该账号的
    run/approval/queue/message/attempt，不影响其他账号。
    """
    ts = now or _utcnow()

    # 1) 活跃 run → interrupted、未决审批 → expired、全部待处理 inbox → held。
    hold = await queue_service.hold_queues_for_restart(
        db, user_id=user_id, limits=limits, now=ts
    )
    for run_id in hold.cancelled_run_ids:
        await question_service.cancel_pending_for_run(db, run_id, now=ts)
    approval_ids: list[str] = list(hold.cancelled_approval_ids)
    # 覆盖未绑定活跃 run 的 pending approval（close_active_runs 只处理其 run 的）。
    expired = await approval_service.expire_pending_for_restart(
        db, user_id=user_id, now=ts
    )
    for row in expired:
        if row.id not in approval_ids:
            approval_ids.append(row.id)

    # 2) 未闭合 message（按用户 scope 过滤；跳过已清空会话）。
    message_stmt = (
        select(AgentMessage)
        .join(AgentSession, AgentSession.id == AgentMessage.session_id)
        .where(
            AgentSession.cleared_at.is_(None),
            AgentMessage.status.in_(RUNNING_MESSAGE_STATUSES),
        )
    )
    if user_id is not None:
        message_stmt = message_stmt.where(AgentSession.user_id == user_id)
    stale_messages = list(
        (await db.scalars(message_stmt.order_by(AgentMessage.session_id, AgentMessage.seq))).all()
    )
    closed_message_ids: list[str] = []
    closed_by_run: dict[str | None, list[str]] = defaultdict(list)
    closed_session_by_run: dict[str | None, str] = {}
    closed_user_by_run: dict[str | None, str] = {}
    for message in stale_messages:
        message.status = "interrupted"
        if not message.content:
            message.content = SYNTHETIC_INTERRUPTED_CONTENT
        message.updated_at = ts
        closed_message_ids.append(message.id)
        closed_by_run[message.run_id].append(message.id)
        closed_session_by_run[message.run_id] = message.session_id
        closed_user_by_run[message.run_id] = user_id
    if stale_messages:
        await db.flush()

    # 2b) 未闭合 attempt → interrupted（保留 content 前缀）。
    attempt_stmt = (
        select(AgentAttempt)
        .join(AgentSession, AgentSession.id == AgentAttempt.session_id)
        .where(
            AgentSession.cleared_at.is_(None),
            AgentAttempt.status.in_(RUNNING_ATTEMPT_STATUSES),
        )
    )
    if user_id is not None:
        attempt_stmt = attempt_stmt.where(AgentSession.user_id == user_id)
    stale_attempts = list(
        (await db.scalars(attempt_stmt.order_by(AgentAttempt.started_at, AgentAttempt.id))).all()
    )
    closed_attempt_ids: list[str] = []
    for attempt in stale_attempts:
        attempt.status = "interrupted"
        attempt.updated_at = ts
        closed_attempt_ids.append(attempt.id)
        if attempt.message_id is not None and attempt.message_id not in closed_message_ids:
            # attempt 指向的消息若此刻仍非 interrupted/done，也按未闭合收口。
            linked = await db.get(AgentMessage, attempt.message_id)
            if (
                linked is not None
                and linked.status in RUNNING_MESSAGE_STATUSES
                and linked.id not in closed_message_ids
            ):
                linked.status = "interrupted"
                if not linked.content:
                    linked.content = SYNTHETIC_INTERRUPTED_CONTENT
                linked.updated_at = ts
                closed_message_ids.append(linked.id)
                closed_by_run[linked.run_id].append(linked.id)
                closed_session_by_run[linked.run_id] = linked.session_id
    if stale_attempts:
        await db.flush()

    # 2c) 未闭合 attempt 的已交付前缀若还没有对应消息（executor 只在 settlement
    # 时才建 assistant 消息），重启收口必须把它恢复成 durable interrupted 消息；
    # 否则快照只能看到占位文案，已交付前缀会从客户端视图里丢失。
    recovered_prefix_by_run: dict[str, tuple[str, str]] = {}
    for attempt in stale_attempts:
        content = attempt.content or ""
        if not content:
            continue
        linked = (
            await db.get(AgentMessage, attempt.message_id)
            if attempt.message_id is not None
            else None
        )
        if linked is None:
            recovered_prefix_by_run[attempt.run_id] = (attempt.id, content)

    # 3) 刚 interrupted 的 run：无 assistant 消息则补 synthetic 结果；
    #    每个 run 写一次 run.turn_closed 事件（幂等：重复调用不会再次命中）。
    newly_interrupted_runs: list[AgentRun] = []
    if hold.cancelled_run_ids:
        runs = list(
            (
                await db.scalars(
                    select(AgentRun)
                    .where(AgentRun.id.in_(hold.cancelled_run_ids))
                    .order_by(AgentRun.started_at, AgentRun.id)
                )
            ).all()
        )
        newly_interrupted_runs = runs

    synthetic_message_ids: list[str] = []
    recovered_message_ids: list[str] = []
    events_written_for_runs: set[str] = set()
    for run in newly_interrupted_runs:
        assistant_count = 0
        assistant_rows = (
            await db.scalars(
                select(AgentMessage).where(
                    AgentMessage.run_id == run.id,
                    AgentMessage.role == "assistant",
                )
            )
        ).all()
        assistant_count = len(assistant_rows)
        synthetic_id: str | None = None
        recovered = recovered_prefix_by_run.get(run.id)
        recovered_id: str | None = None
        if assistant_count == 0 or recovered is not None:
            candidate_id = _synthetic_message_id(run.id)
            existing = await db.get(AgentMessage, candidate_id)
            if existing is None:
                recovered = recovered_prefix_by_run.get(run.id)
                if recovered is not None:
                    content = recovered[1]
                    kind = "text"
                    payload_json: dict[str, Any] = {
                        "synthetic": False,
                        "recovered_prefix": True,
                        "reason": "app_restart",
                        "run_id": run.id,
                        "status": "interrupted",
                        "attempt_id": recovered[0],
                    }
                else:
                    content = SYNTHETIC_INTERRUPTED_CONTENT
                    kind = "interrupted"
                    payload_json = {
                        "synthetic": True,
                        "reason": "app_restart",
                        "run_id": run.id,
                        "status": "interrupted",
                    }
                try:
                    synthetic = await repo.append_message(
                        db,
                        run.session_id,
                        role="assistant",
                        kind=kind,
                        content=content,
                        payload_json=payload_json,
                        status="interrupted",
                        run_id=run.id,
                        user_id=run.user_id,
                        message_id=candidate_id,
                    )
                except repo.SessionUnavailableError:
                    synthetic = None
                if synthetic is not None:
                    if recovered is not None:
                        recovered_message_ids.append(synthetic.id)
                        recovered_id = synthetic.id
                    else:
                        synthetic_message_ids.append(synthetic.id)
                        synthetic_id = synthetic.id
                    closed_by_run[run.id].append(synthetic.id)
            else:
                if recovered is not None:
                    recovered_id = existing.id
                else:
                    synthetic_id = existing.id
        closed_ids = closed_by_run.get(run.id, [])
        payload: dict[str, Any] = {
            "run_id": run.id,
            "status": "interrupted",
            "status_reason": "app_restart",
            "reason": "app_restart",
            "synthetic": synthetic_id is not None,
            "closed_message_ids": list(closed_ids),
        }
        if synthetic_id is not None:
            payload["synthetic_message_id"] = synthetic_id
        if recovered_id is not None:
            payload["recovered_message_id"] = recovered_id
        await _append_turn_closed_event(
            db,
            session_id=run.session_id,
            user_id=run.user_id,
            run_id=run.id,
            payload=payload,
        )
        events_written_for_runs.add(run.id)

    # 4) 已终态 run 但仍有未闭 message（例如上次清理只完成了 run 收口）：
    #    关闭消息后同样写一次收口事件，幂等（下次无未闭消息）。
    new_run_id_set = set(hold.cancelled_run_ids)
    for run_id, message_ids in closed_by_run.items():
        if run_id is None or run_id in new_run_id_set or run_id in events_written_for_runs:
            continue
        session_id = closed_session_by_run.get(run_id)
        if session_id is None:
            continue
        await _append_turn_closed_event(
            db,
            session_id=session_id,
            user_id=closed_user_by_run.get(run_id),
            run_id=run_id,
            payload={
                "run_id": run_id,
                "status": "interrupted",
                "reason": "app_restart",
                "synthetic": False,
                "closed_message_ids": list(message_ids),
            },
        )
        events_written_for_runs.add(run_id)
    # 尝试仅关闭过 attempt（没有 message）的旧 run 也写收口事件。
    for attempt in stale_attempts:
        if attempt.run_id in new_run_id_set or attempt.run_id in events_written_for_runs:
            continue
        payload = {
            "run_id": attempt.run_id,
            "status": "interrupted",
            "reason": "app_restart",
            "synthetic": False,
            "closed_attempt_ids": [attempt.id],
            "closed_message_ids": [],
        }
        await _append_turn_closed_event(
            db,
            session_id=attempt.session_id,
            user_id=user_id,
            run_id=attempt.run_id,
            payload=payload,
        )
        events_written_for_runs.add(attempt.run_id)

    return StartupCleanupResult(
        run_ids=tuple(hold.cancelled_run_ids),
        approval_ids=tuple(approval_ids),
        held_item_ids=tuple(hold.changed_item_ids),
        closed_message_ids=tuple(closed_message_ids),
        closed_attempt_ids=tuple(closed_attempt_ids),
        synthetic_message_ids=tuple(synthetic_message_ids),
        recovered_message_ids=tuple(recovered_message_ids),
        hold=hold,
    )


#: 语义别名：调用方常用“重启后清理”命名。
cleanup_after_restart = startup_cleanup


__all__ = [
    "EVENT_TURN_CLOSED",
    "RUNNING_ATTEMPT_STATUSES",
    "RUNNING_MESSAGE_STATUSES",
    "SYNTHETIC_INTERRUPTED_CONTENT",
    "StartupCleanupResult",
    "cleanup_after_restart",
    "startup_cleanup",
]
