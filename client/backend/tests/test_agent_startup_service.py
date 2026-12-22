"""c-agent-runtime-sqlite 2.3: 进程启动清理测试。

覆盖：running/waiting_approval/cancelling + 未过期 lease → interrupted；
未决 approval → expired；queued/paused/held_* → held_after_restart/app_restart；
未闭合 streaming message/attempt 收口并保留前缀；无 assistant 的 run 补
synthetic 结果；幂等；按 user / 全量；不自动运行。
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta

from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import models  # noqa: F401 —— 注册 Base.metadata 全部表
from assistant import agent_approval_service as approval
from assistant import agent_queue_service as queue
from assistant import agent_repository as repo
from assistant import agent_startup_service as startup
from db import Base
from models.agent_runtime import (
    AgentApproval,
    AgentAttempt,
    AgentEvent,
    AgentInbox,
    AgentMessage,
    AgentRun,
    AgentScopeEvent,
)


def _new_engine(path):
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{path}", connect_args={"check_same_thread": False}
    )

    @event.listens_for(engine.sync_engine, "connect")
    def _pragma(dbapi_connection, _connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA busy_timeout=15000")
        cursor.close()

    return engine


def _run(tmp_path, scenario, name="agent_startup.db"):
    path = tmp_path / name

    async def _go():
        engine = _new_engine(path)
        try:
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            factory = async_sessionmaker(engine, expire_on_commit=False)
            await scenario(factory)
        finally:
            await engine.dispose()

    asyncio.run(_go())


def _t(second: float) -> datetime:
    return datetime(2026, 1, 1, 12, 0) + timedelta(seconds=second)


async def _count(db, model, *conditions) -> int:
    stmt = select(func.count()).select_from(model)
    if conditions:
        stmt = stmt.where(*conditions)
    return int((await db.scalar(stmt)) or 0)


def _binding():
    return approval.build_binding(
        tool_name="update_chapter",
        tool_policy_hash="tool-policy-v1",
        expires_at=_t(900),
        args={"field": "summary"},
        preview={"summary": "预览"},
    )


async def _seed_thread_run(
    factory,
    *,
    user: str,
    novel: str,
    thread: str,
    status: str,
    lease_until: datetime | None,
) -> dict:
    """创建 session + 指定活跃态 run（直接 repo.create_run，绕开并发限制）。"""
    async with factory() as db:
        session = await repo.create_session(
            db,
            user_id=user,
            novel_id=novel,
            thread_key=thread,
            make_current=True,
            now=_t(0),
        )
        run = await repo.create_run(
            db,
            user_id=user,
            novel_id=novel,
            thread_key=thread,
            session_id=session.id,
            status=status,
            lease_owner="old-worker" if lease_until is not None else None,
            lease_until=lease_until,
            now=_t(0),
        )
        await db.commit()
        return {"session_id": session.id, "run_id": run.id}


async def _seed_pending_item(
    factory, *, user: str, novel: str, thread: str, request_id: str, snapshot=None
) -> str:
    async with factory() as db:
        item = await queue.enqueue_input_for_thread(
            db,
            user_id=user,
            novel_id=novel,
            thread_key=thread,
            request_id=request_id,
            payload_json=snapshot or {"page": "write"},
            auto_schedule=False,
            now=_t(1),
        )
        await db.commit()
        return item.item.id


async def _startup_scenario(factory):
    # ── u1: 3 种活跃态 run（lease 都未过期）───────────────
    t_running = await _seed_thread_run(
        factory, user="u1", novel="n1", thread="t-running",
        status="running", lease_until=_t(999),
    )
    t_waiting = await _seed_thread_run(
        factory, user="u1", novel="n1", thread="t-waiting",
        status="waiting_approval", lease_until=_t(999),
    )
    t_cancelling = await _seed_thread_run(
        factory, user="u1", novel="n1", thread="t-cancelling",
        status="cancelling", lease_until=_t(999),
    )
    # t-running: streaming 前缀消息 + streaming attempt（未闭合 turn）
    async with factory() as db:
        msg_running = await repo.append_message(
            db,
            t_running["session_id"],
            role="assistant",
            kind="text",
            content="已经交付的前缀",
            status="streaming",
            run_id=t_running["run_id"],
            user_id="u1",
        )
        attempt_running = await repo.create_attempt(
            db,
            session_id=t_running["session_id"],
            run_id=t_running["run_id"],
            message_id=msg_running.id,
            status="streaming",
            content="已经交付的前缀",
            tokens_in=3,
            tokens_out=2,
            user_id="u1",
        )
        await db.commit()
        msg_running_id = msg_running.id
        attempt_running_id = attempt_running.id
    # t-waiting: 一张 done 的 assistant tool_call 消息 + 未决 runtime approval
    async with factory() as db:
        msg_waiting = await repo.append_message(
            db,
            t_waiting["session_id"],
            role="assistant",
            kind="tool_call",
            content="",
            status="done",
            run_id=t_waiting["run_id"],
            user_id="u1",
        )
        ap = await approval.create_runtime_approval(
            db,
            run_id=t_waiting["run_id"],
            user_id="u1",
            message_id=msg_waiting.id,
            binding=_binding(),
            now=_t(2),
        )
        await db.commit()
        approval_id = ap.id
    # t-cancelling: 无 assistant 消息 → 应补 synthetic。

    # 各活跃 run 线程上的待处理项（queued/thread_busy）。
    item_running = await _seed_pending_item(
        factory, user="u1", novel="n1", thread="t-running", request_id="q-running"
    )
    item_waiting = await _seed_pending_item(
        factory, user="u1", novel="n1", thread="t-waiting", request_id="q-waiting"
    )
    item_cancelling = await _seed_pending_item(
        factory, user="u1", novel="n1", thread="t-cancelling", request_id="q-cancelling"
    )

    # 无活跃 run、四种待处理状态各一个线程（相同 user/novel 不影响，仅直接造数据）。
    state_threads = {}
    for index, (thread, target_status, target_reason) in enumerate(
        [
            ("t-queued", None, None),
            ("t-paused", "paused", "user_stop"),
            ("t-held-logout", "held_after_logout", "logout"),
            ("t-held-restart", "held_after_restart", "app_restart"),
        ]
    ):
        async with factory() as db:
            session = await repo.create_session(
                db,
                user_id="u1",
                novel_id="n1",
                thread_key=thread,
                make_current=True,
                now=_t(0),
            )
            await db.commit()
        item_id = await _seed_pending_item(
            factory,
            user="u1",
            novel="n1",
            thread=thread,
            request_id=f"q-{thread}",
            snapshot={"page": "write", "prose_text": f"held-secret-{index}"},
        )
        if target_status is not None:
            async with factory() as db:
                await queue.transition_thread_queue_state(
                    db,
                    user_id="u1",
                    novel_id="n1",
                    thread_key=thread,
                    to_status=target_status,
                    to_reason=target_reason,
                    now=_t(2),
                )
                await db.commit()
        state_threads[thread] = {"session_id": session.id, "item_id": item_id}

    # ── u2: 另一账号的活跃 run（user scope 清理不得影响它）─────────
    t_u2 = await _seed_thread_run(
        factory, user="u2", novel="n1", thread="t-u2",
        status="running", lease_until=_t(999),
    )
    item_u2 = await _seed_pending_item(
        factory, user="u2", novel="n1", thread="t-u2", request_id="q-u2"
    )

    # ── 执行按 user 清理（now < lease_until，证明不依赖 lease 过期）──────
    async with factory() as db:
        result = await startup.startup_cleanup(db, user_id="u1", now=_t(100))
        await db.commit()

    assert set(result.run_ids) == {
        t_running["run_id"],
        t_waiting["run_id"],
        t_cancelling["run_id"],
    }
    assert approval_id in result.approval_ids
    # held_after_restart/app_restart 的旧项已是目标状态，不重复命中 changed。
    assert set(result.held_item_ids) == {
        item_running,
        item_waiting,
        item_cancelling,
        state_threads["t-queued"]["item_id"],
        state_threads["t-paused"]["item_id"],
        state_threads["t-held-logout"]["item_id"],
    }
    assert result.closed_message_ids == (msg_running_id,)
    assert result.closed_attempt_ids == (attempt_running_id,)
    assert len(result.synthetic_message_ids) == 1
    assert result.changed is True

    async with factory() as db:
        # run → interrupted(app_restart)，lease 已清（未等待过期）。
        runs_u1 = list(
            (await db.scalars(select(AgentRun).where(AgentRun.user_id == "u1"))).all()
        )
        assert len(runs_u1) == 3
        for run in runs_u1:
            assert run.status == "interrupted"
            assert run.status_reason == "app_restart"
            assert run.ended_at is not None
            assert run.lease_owner is None and run.lease_until is None

        # 未决 approval → expired（即使 expires_at 还没到）。
        ap = await approval.get_approval(db, approval_id)
        assert ap.status == "expired"
        assert ap.decided_at is not None

        # 全部待处理 inbox（含原 paused/held）→ held_after_restart/app_restart。
        inbox_u1 = list(
            (await db.scalars(select(AgentInbox).where(AgentInbox.user_id == "u1"))).all()
        )
        assert len(inbox_u1) == 7
        for item in inbox_u1:
            assert item.status == "held_after_restart", (item.id, item.status)
            assert item.status_reason == "app_restart"
            assert item.run_id is None or item.status == "held_after_restart"
        for thread in (
            "t-running", "t-waiting", "t-cancelling", "t-queued",
            "t-paused", "t-held-logout", "t-held-restart",
        ):
            thread_row = await repo.get_thread(db, "u1", "n1", thread)
            assert thread_row is not None
            assert thread_row.queue_state == "held_after_restart"
            assert thread_row.queue_reason == "app_restart"

        # streaming message/attempt → interrupted，前缀保留；attempt 不丢。
        msg = await db.get(AgentMessage, msg_running_id)
        assert msg.status == "interrupted"
        assert msg.content == "已经交付的前缀"
        att = await db.get(AgentAttempt, attempt_running_id)
        assert att.status == "interrupted"
        assert att.content == "已经交付的前缀"
        assert att.tokens_in == 3 and att.tokens_out == 2

        # t-cancelling 的 run 无 assistant 消息 → 恰好一条 synthetic 结果。
        synthetic = await db.get(
            AgentMessage, result.synthetic_message_ids[0]
        )
        assert synthetic is not None
        assert synthetic.role == "assistant"
        assert synthetic.status == "interrupted"
        assert synthetic.kind == "interrupted"
        payload = json.loads(synthetic.payload_json)
        assert payload["synthetic"] is True
        assert payload["reason"] == "app_restart"
        assert synthetic.content == startup.SYNTHETIC_INTERRUPTED_CONTENT
        assert synthetic.run_id == t_cancelling["run_id"]
        # t-waiting 有 assistant 消息 → 不补 synthetic。
        assert (
            await _count(
                db,
                AgentMessage,
                AgentMessage.run_id == t_waiting["run_id"],
                AgentMessage.role == "assistant",
            )
            == 1
        )

        # 收口事件：每个 interrupted run 一条 turn_closed + 一条 run.terminal。
        events = list((await db.scalars(select(AgentEvent))).all())
        turn_closed = [e for e in events if e.type == "run.turn_closed"]
        assert {e.run_id for e in turn_closed} == set(result.run_ids)
        assert len(turn_closed) == 3
        assert len([e for e in events if e.type == "run.terminal"]) == 3

        # 不自动运行：清理后没有 running run，也不再创建 run。
        assert (
            await _count(
                db,
                AgentRun,
                AgentRun.user_id == "u1",
                AgentRun.status == "running",
            )
            == 0
        )
        run_count_before = await _count(db, AgentRun)

    # 幂等：再次清理（无论 user 还是全量）对 u1 无新写入。
    async with factory() as db:
        counts_before = {
            model.__name__: await _count(db, model)
            for model in (
                AgentRun, AgentInbox, AgentMessage, AgentAttempt,
                AgentApproval, AgentEvent, AgentScopeEvent,
            )
        }
        again = await startup.startup_cleanup(db, user_id="u1", now=_t(101))
        await db.commit()
        assert again.changed is False
        assert again.already_clean is True
        assert again.run_ids == ()
        assert again.held_item_ids == ()
        assert again.synthetic_message_ids == ()
        for model in (
            AgentRun, AgentInbox, AgentMessage, AgentAttempt,
            AgentApproval, AgentEvent, AgentScopeEvent,
        ):
            assert await _count(db, model) == counts_before[model.__name__], model
        assert await _count(db, AgentRun) == run_count_before

    # 队列不会自动跑（held 队项：dispatch_available 不创建 run）。
    async with factory() as db:
        dispatched = await queue.dispatch_available(db, user_id="u1", now=_t(102))
        assert all(d.run is None for d in dispatched)
        await db.commit()
        assert await _count(db, AgentRun) == run_count_before

    # ── user scope：u2 完全未受影响 ─────────────────────────────────
    async with factory() as db:
        run_u2 = await repo.get_run(db, t_u2["run_id"])
        assert run_u2.status == "running"
        assert run_u2.lease_owner == "old-worker"
        item = await repo.get_inbox_item(db, item_u2)
        assert item.status == "queued"
        assert await _count(db, AgentEvent, AgentEvent.type == "run.terminal") == 3

    # ── 全量（user_id=None）清理收口 u2，且对已经清理的 u1 再次幂等 ──────
    async with factory() as db:
        result_all = await startup.startup_cleanup(db, now=_t(103))
        await db.commit()
    assert result_all.run_ids == (t_u2["run_id"],)
    assert result_all.held_item_ids == (item_u2,)
    assert result_all.synthetic_message_ids and len(result_all.synthetic_message_ids) == 1
    async with factory() as db:
        run_u2 = await repo.get_run(db, t_u2["run_id"])
        assert run_u2.status == "interrupted"
        item = await repo.get_inbox_item(db, item_u2)
        assert item.status == "held_after_restart"
        assert item.status_reason == "app_restart"
        # 全量后再次调用无任何新写入。
        counts = {
            model.__name__: await _count(db, model)
            for model in (
                AgentRun, AgentInbox, AgentMessage, AgentAttempt,
                AgentApproval, AgentEvent, AgentScopeEvent,
            )
        }
        final = await startup.startup_cleanup(db, now=_t(104))
        await db.commit()
        assert final.changed is False
        for model in (
            AgentRun, AgentInbox, AgentMessage, AgentAttempt,
            AgentApproval, AgentEvent, AgentScopeEvent,
        ):
            assert await _count(db, model) == counts[model.__name__], model


def test_startup_cleanup_all_states_unexpired_lease_and_idempotent(tmp_path):
    _run(tmp_path, _startup_scenario)


async def _empty_scenario(factory):
    async with factory() as db:
        result = await startup.startup_cleanup(db, now=_t(0))
        await db.commit()
        assert result.changed is False
        assert result.already_clean is True
        assert result.run_ids == ()
        assert result.approval_ids == ()
        assert result.held_item_ids == ()
        assert result.synthetic_message_ids == ()
        for model in (AgentRun, AgentInbox, AgentMessage, AgentEvent):
            assert await _count(db, model) == 0


def test_startup_cleanup_empty_database_is_noop(tmp_path):
    _run(tmp_path, _empty_scenario)


async def _expired_lease_before_startup_scenario(factory):
    """lease 已过期的 run 也由启动清理（而非 sweep）收口；不带 lease 的活跃 run 一样。"""
    t_expired = await _seed_thread_run(
        factory, user="u1", novel="n1", thread="t-expired",
        status="running", lease_until=_t(1),
    )
    t_unleased = await _seed_thread_run(
        factory, user="u1", novel="n1", thread="t-unleased",
        status="running", lease_until=None,
    )
    await _seed_pending_item(
        factory, user="u1", novel="n1", thread="t-expired", request_id="q-exp"
    )
    await _seed_pending_item(
        factory, user="u1", novel="n1", thread="t-unleased", request_id="q-unl"
    )
    async with factory() as db:
        result = await startup.startup_cleanup(db, user_id="u1", now=_t(50))
        await db.commit()
        assert set(result.run_ids) == {t_expired["run_id"], t_unleased["run_id"]}
        await db.commit()
    async with factory() as db:
        for run_id in (t_expired["run_id"], t_unleased["run_id"]):
            run = await repo.get_run(db, run_id)
            assert run.status == "interrupted"
            assert run.status_reason == "app_restart"


def test_startup_cleanup_handles_expired_and_unleased_active_runs(tmp_path):
    _run(tmp_path, _expired_lease_before_startup_scenario)


async def _partial_leftover_scenario(factory):
    """run 已 interrupted 但仍有 streaming message：启动清理只关闭消息/attempt，不造新 run。"""
    seed = await _seed_thread_run(
        factory, user="u1", novel="n1", thread="t",
        status="running", lease_until=None,
    )
    async with factory() as db:
        await repo.update_run_status(
            db,
            seed["run_id"],
            status="interrupted",
            expected_status="running",
            status_reason="app_restart",
            ended_at=_t(1),
        )
        await db.commit()
    async with factory() as db:
        msg = await repo.append_message(
            db,
            seed["session_id"],
            role="assistant",
            kind="text",
            content="半截前缀",
            status="streaming",
            run_id=seed["run_id"],
            user_id="u1",
        )
        att = await repo.create_attempt(
            db,
            session_id=seed["session_id"],
            run_id=seed["run_id"],
            message_id=msg.id,
            status="streaming",
            content="半截前缀",
            user_id="u1",
        )
        await db.commit()
        msg_id, att_id = msg.id, att.id

    async with factory() as db:
        result = await startup.startup_cleanup(db, user_id="u1", now=_t(5))
        await db.commit()
    assert result.run_ids == ()
    assert result.closed_message_ids == (msg_id,)
    assert result.closed_attempt_ids == (att_id,)
    async with factory() as db:
        msg = await db.get(AgentMessage, msg_id)
        att = await db.get(AgentAttempt, att_id)
        assert msg.status == "interrupted" and msg.content == "半截前缀"
        assert att.status == "interrupted" and att.content == "半截前缀"
        events = list((await db.scalars(select(AgentEvent))).all())
        assert len([e for e in events if e.type == "run.turn_closed"]) == 1
        assert await _count(db, AgentRun) == 1


def test_startup_cleanup_closes_stranded_streaming_turn_idempotently(tmp_path):
    _run(tmp_path, _partial_leftover_scenario)
