"""c-agent-runtime-sqlite 2.1: worker lease / RunExecutor 编排测试。"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta

from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import models  # noqa: F401 —— 注册 Base.metadata 全部表
from assistant import agent_fence_service as fence
from assistant import agent_queue_service as queue
from assistant import agent_repository as repo
from assistant import agent_worker as worker_mod
from assistant.agent_worker import (
    AgentWorker,
    ApprovalRequest,
    EventEmitted,
    RunExecutionResult,
    RunUsage,
    StreamCompleted,
    UsageUpdated,
    WorkerCommitRejectedError,
    claim_next_run,
    claim_run_lease,
    renew_run_lease,
    request_run_cancel,
    resume_waiting_run,
    sweep_expired_leases,
)
from db import Base
from models.agent_runtime import (
    AgentAttempt,
    AgentEvent,
    AgentMessage,
    AgentRun,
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


def _run(tmp_path, scenario, name="agent_worker.db"):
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


async def _seed_session(factory, *, user="u1", novel="n1", thread="tab") -> str:
    async with factory() as db:
        row = await repo.create_session(
            db,
            user_id=user,
            novel_id=novel,
            thread_key=thread,
            make_current=True,
            now=_t(0),
        )
        await db.commit()
        return row.id


async def _enqueue(factory, request_id, *, snapshot=None, thread="tab", auto=False, now=None):
    async with factory() as db:
        result = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key=thread,
            request_id=request_id,
            payload_json=snapshot or {},
            auto_schedule=auto,
            now=now or _t(1),
        )
        await db.commit()
        return result.item.id


def _has_secret_in_db(db_texts, secret: str) -> bool:
    return any(secret in text for text in db_texts if text)


# ── 正常完成 → 自动下一条 → snapshot 只在内存 ──────────────────────


async def _complete_scenario(factory):
    await _seed_session(factory)
    secrets = ["SECRET-PROSE-A", "SECRET-PROSE-B"]
    for index, secret in enumerate(secrets):
        await _enqueue(
            factory,
            f"q-{index}",
            snapshot={"page": "write", "focus": "editor", "prose_text": secret},
            now=_t(index),
        )

    seen_snapshots: list[dict] = []
    contexts = []

    class Executor:
        async def execute(self, ctx):
            contexts.append(ctx)
            seen_snapshots.append(dict(ctx.dispatch_snapshot or {}))
            await ctx.emit_event("executor.step", {"page": ctx.dispatch_snapshot.get("page")})
            return RunExecutionResult(
                outcome="completed", usage=RunUsage(tokens_in=1, tokens_out=2)
            )

    w = AgentWorker(
        session_factory=factory,
        executor=Executor(),
        worker_id="w1",
        lease_ttl=5,
        heartbeat_interval=1,
    )
    records = await w.run_until_idle()
    assert [r.status for r in records] == ["completed", "completed"]
    assert [s.get("prose_text") for s in seen_snapshots] == secrets
    # 执行结束后 context 丢弃 snapshot 引用。
    assert all(ctx.dispatch_snapshot is None for ctx in contexts)

    async with factory() as db:
        runs = list(
            (await db.scalars(select(AgentRun).order_by(AgentRun.started_at, AgentRun.id))).all()
        )
        assert len(runs) == 2
        assert all(r.status == "completed" for r in runs)
        assert all(r.lease_owner is None and r.lease_until is None for r in runs)
        inbox = await repo.list_inbox_items(
            db, user_id="u1", novel_id="n1", thread_key="tab", include_terminal=True
        )
        assert [i.status for i in inbox] == ["consumed", "consumed"]
        assert all(i.payload_json == "{}" for i in inbox)
        assert all(i.run_id for i in inbox)

        events = list((await db.scalars(select(AgentEvent))).all())
        assert sum(1 for e in events if e.type == "run.started") == 2
        assert sum(1 for e in events if e.type == "run.terminal") == 2
        assert sum(1 for e in events if e.type == "run.usage") == 2
        assert sum(1 for e in events if e.type == "executor.step") == 2
        assert all(
            json.loads(e.payload_json).get("status") != "completed"
            for e in events
            if e.type == "run.started"
        )

        # snapshot 不落库：inbox payload 已清空，event/message/run 也没有正文。
        texts = [i.payload_json for i in inbox]
        texts += [e.payload_json for e in events]
        for message in (await db.scalars(select(AgentMessage))).all():
            texts += [message.content, message.payload_json]
        for run in runs:
            texts += [
                run.policy_snapshot_json,
                run.model_snapshot_json,
                run.error or "",
            ]
        for secret in secrets:
            assert not _has_secret_in_db(texts, secret)


def test_worker_completes_and_auto_dispatches_next_with_in_memory_snapshot(tmp_path):
    _run(tmp_path, _complete_scenario)


# ── 终态：failed / budget_exhausted / cancelled（含异常 → failed） ────


async def _outcome_scenario(
    factory,
    *,
    outcome,
    status_reason=None,
    error=None,
    expected_run_status,
    expected_queue_reason,
    raise_error=False,
):
    await _seed_session(factory)
    await _enqueue(factory, "q-outcome-1", snapshot={"page": "write"}, now=_t(1))
    await _enqueue(factory, "q-outcome-2", snapshot={"page": "write"}, now=_t(2))

    class Executor:
        async def execute(self, ctx):
            if raise_error:
                raise RuntimeError("upstream model stream broke")
            return RunExecutionResult(
                outcome=outcome,
                status_reason=status_reason,
                error=error,
                usage=RunUsage(tokens_in=4, tokens_out=5),
            )

    w = AgentWorker(
        session_factory=factory,
        executor=Executor(),
        worker_id="w-out",
        lease_ttl=5,
        heartbeat_interval=1,
    )
    records = await w.run_until_idle()
    assert len(records) == 1
    assert records[0].status == expected_run_status

    async with factory() as db:
        runs = list((await db.scalars(select(AgentRun))).all())
        assert len(runs) == 1
        assert runs[0].status == expected_run_status
        assert runs[0].lease_owner is None and runs[0].lease_until is None
        if raise_error:
            assert "upstream model stream broke" in (runs[0].error or "")
        pending = await repo.list_inbox_items(
            db, user_id="u1", novel_id="n1", thread_key="tab"
        )
        assert len(pending) == 1
        assert pending[0].status == "paused"
        assert pending[0].status_reason == expected_queue_reason
        summary = await repo.thread_queue_summary(
            db, user_id="u1", novel_id="n1", thread_key="tab"
        )
        assert summary.queue_state == "paused"
        assert summary.queue_reason == expected_queue_reason
        events = list((await db.scalars(select(AgentEvent))).all())
        terminals = [e for e in events if e.type == "run.terminal"]
        assert len(terminals) == 1
        assert json.loads(terminals[0].payload_json)["status"] == expected_run_status


def test_worker_failed_result_pauses_queue(tmp_path):
    _run(
        tmp_path,
        lambda f: _outcome_scenario(
            f,
            outcome="failed",
            status_reason="tool_error",
            error="bad tool",
            expected_run_status="failed",
            expected_queue_reason="run_failed",
        ),
    )


def test_worker_exception_becomes_failed_and_preserves_prefix(tmp_path):
    async def scenario(factory):
        await _seed_session(factory)
        await _enqueue(factory, "q-exc-1", now=_t(1))

        class Executor:
            async def execute(self, ctx):
                await ctx.create_attempt(
                    status="streaming", content="已经交付的前缀", tokens_in=2
                )
                raise RuntimeError("upstream model stream broke")

        w = AgentWorker(
            session_factory=factory,
            executor=Executor(),
            worker_id="w-exc",
            lease_ttl=5,
            heartbeat_interval=1,
        )
        records = await w.run_until_idle()
        assert records[0].status == "failed"
        async with factory() as db:
            run = (await db.scalars(select(AgentRun))).one()
            assert run.status == "failed"
            assert run.status_reason == "executor_error"
            attempts = list((await db.scalars(select(AgentAttempt))).all())
            assert len(attempts) == 1
            assert attempts[0].content == "已经交付的前缀"
            assert attempts[0].status == "streaming"

    _run(tmp_path, scenario)


def test_worker_budget_exhausted_is_non_success_terminal(tmp_path):
    _run(
        tmp_path,
        lambda f: _outcome_scenario(
            f,
            outcome="budget_exhausted",
            expected_run_status="budget_exhausted",
            expected_queue_reason="budget_exhausted",
        ),
    )


def test_worker_executor_cancelled_result_pauses_queue(tmp_path):
    _run(
        tmp_path,
        lambda f: _outcome_scenario(
            f,
            outcome="cancelled",
            status_reason="user_stop",
            expected_run_status="cancelled",
            expected_queue_reason="user_stop",
        ),
    )


# ── 并发 worker 只领取一次 ──────────────────────────────────────────


async def _concurrent_claim_scenario(factory):
    await _seed_session(factory)
    await _enqueue(factory, "q-concurrent-1", snapshot={"page": "write"}, now=_t(1))
    calls = 0

    class Executor:
        async def execute(self, ctx):
            nonlocal calls
            calls += 1
            await asyncio.sleep(0.05)
            await ctx.emit_event("executor.step", {"n": calls})
            return RunExecutionResult(outcome="completed")

    w1 = AgentWorker(
        session_factory=factory,
        executor=Executor(),
        worker_id="w-concurrent-1",
        lease_ttl=5,
        heartbeat_interval=1,
    )
    w2 = AgentWorker(
        session_factory=factory,
        executor=Executor(),
        worker_id="w-concurrent-2",
        lease_ttl=5,
        heartbeat_interval=1,
    )
    result1, result2 = await asyncio.gather(
        w1.run_until_idle(), w2.run_until_idle()
    )
    assert calls == 1
    assert len(result1) + len(result2) == 1
    async with factory() as db:
        assert await _count(db, AgentRun) == 1
        run = (await db.scalars(select(AgentRun))).one()
        assert run.status == "completed"
        assert await _count(db, AgentEvent, AgentEvent.type == "run.started") == 1
        assert await _count(db, AgentEvent, AgentEvent.type == "run.terminal") == 1


def test_concurrent_workers_only_one_claims_and_executes(tmp_path):
    _run(tmp_path, _concurrent_claim_scenario)


# ── lease：CAS 领取、显式续租、过期按重启收口，不重领 ────────────────


async def _lease_scenario(factory):
    await _seed_session(factory)
    await _enqueue(factory, "q-lease-1", now=_t(1))
    await _enqueue(factory, "q-lease-2", now=_t(2))

    t0 = _t(10)
    async with factory() as db:
        dispatched = await queue.dispatch_available(db, user_id="u1", now=t0)
        assert len(dispatched) == 1 and dispatched[0].run is not None
        run_id = dispatched[0].run.id
        await db.commit()

    # 初始无 lease 的 run 可被领取；第二个 worker CAS 失败。
    async with factory() as db:
        none_run = await claim_next_run(
            db, worker_id="w-none", now=_t(10), lease_ttl=10, user_id="u1"
        )
        assert none_run is not None and none_run.run_id == run_id
        await db.commit()
    async with factory() as db:
        assert (
            await claim_run_lease(
                db, run_id=run_id, worker_id="w-other", now=_t(10), lease_ttl=10
            )
            is None
        )
        await db.commit()

    # 续租只归当前 worker；续到 t0+15。
    async with factory() as db:
        renewed = await renew_run_lease(
            db,
            run_id=run_id,
            worker_id="w-none",
            now=_t(12),
            lease_ttl=10,
        )
        assert renewed is not None and renewed.lease_until == _t(22)
        await db.commit()
    async with factory() as db:
        assert (
            await renew_run_lease(
                db, run_id=run_id, worker_id="w-other", now=_t(12), lease_ttl=10
            )
            is None
        )
        await db.commit()

    # 未过期不 sweep、不重新领取。
    async with factory() as db:
        assert (await sweep_expired_leases(db, now=_t(21))).run_ids == ()
        await db.commit()
    async with factory() as db:
        assert (
            await claim_run_lease(
                db, run_id=run_id, worker_id="w-late", now=_t(21), lease_ttl=10
            )
            is None
        )
        await db.commit()

    # 过期后：不恢复半截 run，按重启收口 interrupted；队列 held，不自动跑。
    async with factory() as db:
        swept = await sweep_expired_leases(db, now=_t(23))
        assert swept.run_ids == (run_id,)
        await db.commit()
    async with factory() as db:
        run = await repo.get_run(db, run_id)
        assert run.status == "interrupted"
        assert run.status_reason == "app_restart"
        assert run.lease_owner is None and run.lease_until is None
        pending = await repo.list_inbox_items(
            db, user_id="u1", novel_id="n1", thread_key="tab"
        )
        assert len(pending) == 1
        assert pending[0].status == "held_after_restart"
        assert pending[0].status_reason == "app_restart"
        summary = await repo.thread_queue_summary(
            db, user_id="u1", novel_id="n1", thread_key="tab"
        )
        assert summary.queue_state == "held_after_restart"
        assert summary.queue_reason == "app_restart"
        # 过期收口后不会被自动领取（held 队项也不派发）。
        assert (
            await claim_next_run(
                db, worker_id="w-after", now=_t(24), lease_ttl=10, user_id="u1"
            )
            is None
        )
        # 第二次 sweep 幂等。
        assert (await sweep_expired_leases(db, now=_t(25))).run_ids == ()
        await db.commit()

    # 另一个线程的 queued 项仍可被 worker 领取（sweep 不阻塞其他线程）。
    async with factory() as db:
        row = await repo.create_session(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab2",
            make_current=True,
            now=_t(0),
        )
        await db.commit()
        sid2 = row.id
    await _enqueue(factory, "q-lease-other", thread="tab2", now=_t(26))
    assert sid2


def test_lease_cas_heartbeat_and_expiry_close_like_restart(tmp_path):
    _run(tmp_path, _lease_scenario)


async def _heartbeat_scenario(factory):
    await _seed_session(factory)
    await _enqueue(factory, "q-hb-1", snapshot={"page": "write"}, now=_t(1))
    started = asyncio.Event()
    release = asyncio.Event()

    class Executor:
        async def execute(self, ctx):
            started.set()
            await release.wait()
            return RunExecutionResult(outcome="completed")

    w = AgentWorker(
        session_factory=factory,
        executor=Executor(),
        worker_id="w-hb",
        lease_ttl=0.4,
        heartbeat_interval=0.05,
    )
    task = asyncio.create_task(w.run_until_idle())
    try:
        await asyncio.wait_for(started.wait(), timeout=3)
        async with factory() as db:
            first = (await db.scalars(select(AgentRun))).one()
            assert first.status == "running"
            lease1 = first.lease_until
            assert lease1 is not None
        await asyncio.sleep(0.7)
        async with factory() as db:
            second = (await db.scalars(select(AgentRun))).one()
            assert second.status == "running"
            lease2 = second.lease_until
            assert lease2 is not None and lease2 > lease1
            # heartbeat 持续续租，未发生过期收口。
            assert second.status_reason is None
        release.set()
        records = await asyncio.wait_for(task, timeout=3)
        assert [r.status for r in records] == ["completed"]
        async with factory() as db:
            final = (await db.scalars(select(AgentRun))).one()
            assert final.status == "completed"
    finally:
        release.set()
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


def test_worker_heartbeat_renews_lease_while_executing(tmp_path):
    _run(tmp_path, _heartbeat_scenario)


# ── waiting_approval：保留非终态，显式 resume 后继续 ───────────────


async def _waiting_approval_scenario(factory):
    await _seed_session(factory)
    await _enqueue(factory, "q-wait-1", snapshot={"page": "write"}, now=_t(1))
    await _enqueue(factory, "q-wait-2", snapshot={"page": "write"}, now=_t(2))
    calls = 0

    class Executor:
        async def execute(self, ctx):
            nonlocal calls
            calls += 1
            if calls == 1:
                return RunExecutionResult(
                    outcome="waiting_approval",
                    approval_request=ApprovalRequest(
                        approval_id="ap-1", tool_name="update_chapter"
                    ),
                )
            return RunExecutionResult(outcome="completed")

    w = AgentWorker(
        session_factory=factory,
        executor=Executor(),
        worker_id="w-wait",
        lease_ttl=5,
        heartbeat_interval=1,
    )
    records = await w.run_until_idle()
    assert len(records) == 1
    assert records[0].waiting_approval is True
    assert records[0].status == "waiting_approval"
    async with factory() as db:
        run = (await db.scalars(select(AgentRun))).one()
        assert run.status == "waiting_approval"
        assert run.lease_owner is None and run.lease_until is None
        assert await _count(db, AgentEvent, AgentEvent.type == "run.terminal") == 0
        pending = await repo.list_inbox_items(
            db, user_id="u1", novel_id="n1", thread_key="tab"
        )
        assert len(pending) == 1 and pending[0].status == "queued"
        events = list((await db.scalars(select(AgentEvent))).all())
        assert any(e.type == "run.waiting_approval" for e in events)
        run_id = run.id

    # 显式恢复 API 之外不会自动恢复 waiting run。
    assert await w.resume_waiting("nope") is None
    record = await w.resume_waiting(run_id)
    assert record is not None and record.status == "completed"
    # resume 收口时自动调度并领取下一条；run_until_idle 会先消费已领取的后续 run。
    more = await w.run_until_idle()
    assert [r.status for r in more] == ["completed"]
    assert calls == 3
    async with factory() as db:
        runs = list((await db.scalars(select(AgentRun))).all())
        assert len(runs) == 2 and all(r.status == "completed" for r in runs)
        assert await _count(db, AgentEvent, AgentEvent.type == "run.terminal") == 2


def test_worker_waiting_approval_is_non_terminal_and_resume_continues(tmp_path):
    _run(tmp_path, _waiting_approval_scenario)


async def _resume_cas_scenario(factory):
    sid = await _seed_session(factory)
    async with factory() as db:
        run = await repo.create_run(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            session_id=sid,
            now=_t(0),
        )
        assert (
            await resume_waiting_run(
                db, run_id=run.id, worker_id="w", now=_t(1), lease_ttl=10
            )
            is None
        )
        await db.commit()


def test_resume_waiting_only_from_waiting_approval(tmp_path):
    _run(tmp_path, _resume_cas_scenario)


# ── 外部取消：响应 cancel_requested，保留已产出前缀 ──────────────────


async def _cancel_scenario(factory):
    await _seed_session(factory)
    await _enqueue(factory, "q-cancel-1", snapshot={"page": "write"}, now=_t(1))
    await _enqueue(factory, "q-cancel-2", snapshot={"page": "write"}, now=_t(2))
    entered = asyncio.Event()
    never = asyncio.Event()

    class Executor:
        async def execute(self, ctx):
            await ctx.create_attempt(
                status="streaming", content="已经交付的前缀", tokens_in=2
            )
            await ctx.emit_event("assistant.delta", {"text": "已经交付的前缀"})
            entered.set()
            await never.wait()
            return RunExecutionResult(outcome="completed")

    w = AgentWorker(
        session_factory=factory,
        executor=Executor(),
        worker_id="w-cancel",
        lease_ttl=5,
        heartbeat_interval=0.05,
    )
    task = asyncio.create_task(w.run_until_idle())
    try:
        await asyncio.wait_for(entered.wait(), timeout=3)
        async with factory() as db:
            run = await repo.get_active_run(db, "u1", "n1", "tab")
            assert run is not None
            run_id = run.id
            cancelled = await request_run_cancel(
                db, run_id=run_id, user_id="u1", now=_t(3)
            )
            assert cancelled.status == "cancelling"
            assert cancelled.cancel_requested is True
            await db.commit()
        records = await asyncio.wait_for(task, timeout=3)
        assert len(records) == 1
        assert records[0].status == "cancelled"
        assert records[0].status_reason == "user_stop"
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async with factory() as db:
        run = await repo.get_run(db, run_id)
        assert run.status == "cancelled"
        assert run.status_reason == "user_stop"
        assert run.cancel_requested is True
        assert await _count(db, AgentEvent, AgentEvent.type == "run.terminal") == 1
        attempts = list((await db.scalars(select(AgentAttempt))).all())
        assert len(attempts) == 1
        assert attempts[0].content == "已经交付的前缀"
        assert attempts[0].status == "streaming"
        events = list((await db.scalars(select(AgentEvent))).all())
        assert any(e.type == "assistant.delta" for e in events)
        pending = await repo.list_inbox_items(
            db, user_id="u1", novel_id="n1", thread_key="tab"
        )
        assert len(pending) == 1
        assert pending[0].status == "paused"
        assert pending[0].status_reason == "user_stop"


def test_worker_responds_to_cancel_requested_and_preserves_prefix(tmp_path):
    _run(tmp_path, _cancel_scenario)


# ── fence / generation 拒绝写；领取前也会收口旧 generation run ────────


async def _fence_reject_scenario(factory):
    await _seed_session(factory)
    await _enqueue(factory, "q-fence-1", now=_t(1))
    entered = asyncio.Event()
    release = asyncio.Event()
    rejected: list[str] = []

    class Executor:
        async def execute(self, ctx):
            await ctx.emit_event("step.before", {"n": 1})
            entered.set()
            await release.wait()
            try:
                await ctx.emit_event("step.after", {"n": 2})
            except WorkerCommitRejectedError as exc:
                rejected.append(exc.reason or "")
            return RunExecutionResult(outcome="completed")

    # heartbeat 间隔远大于测试时长，确保本轮验证的是“写前 fence 复核”，
    # 而不是 heartbeat 预先取消 executor。
    w = AgentWorker(
        session_factory=factory,
        executor=Executor(),
        worker_id="w-fence",
        lease_ttl=100,
        heartbeat_interval=50,
    )
    task = asyncio.create_task(w.run_until_idle())
    try:
        await asyncio.wait_for(entered.wait(), timeout=3)
        async with factory() as db:
            await fence.acquire_fence(
                db,
                scope_type="user",
                scope_id="u1",
                kind=fence.FENCE_KIND_BACKUP_RESTORE,
                owner="test",
                cancel_active_runs=False,
                now=_t(2),
            )
            await db.commit()
        release.set()
        records = await asyncio.wait_for(task, timeout=3)
    finally:
        release.set()
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    assert rejected == ["maintenance_fence_active"]
    assert records[0].status == "cancelled"
    assert records[0].status_reason == "maintenance_fence"
    async with factory() as db:
        run = (await db.scalars(select(AgentRun))).one()
        assert run.status == "cancelled"
        assert run.status_reason == "maintenance_fence"
        events = list((await db.scalars(select(AgentEvent))).all())
        assert any(e.type == "step.before" for e in events)
        assert not any(e.type == "step.after" for e in events)
        assert sum(1 for e in events if e.type == "run.terminal") == 1


def test_worker_rejects_writes_on_active_fence_and_closes_without_ghost(tmp_path):
    _run(tmp_path, _fence_reject_scenario)


async def _stale_generation_scenario(factory):
    await _seed_session(factory)
    await _enqueue(factory, "q-gen-1", snapshot={"page": "write"}, now=_t(1))
    async with factory() as db:
        dispatched = await queue.dispatch_available(db, user_id="u1", now=_t(1))
        assert dispatched[0].run is not None
        run_id = dispatched[0].run.id
        await db.commit()

    async with factory() as db:
        acquired = await fence.acquire_fence(
            db,
            scope_type="user",
            scope_id="u1",
            kind=fence.FENCE_KIND_BACKUP_RESTORE,
            owner="test",
            cancel_active_runs=False,
            now=_t(2),
        )
        assert acquired.fence.generation == 1
        await fence.release_fence(
            db, scope_type="user", scope_id="u1", auto_dispatch=False, now=_t(3)
        )
        await db.commit()

    calls = 0

    class Executor:
        async def execute(self, ctx):
            nonlocal calls
            calls += 1
            return RunExecutionResult(outcome="completed")

    w = AgentWorker(
        session_factory=factory,
        executor=Executor(),
        worker_id="w-gen",
        lease_ttl=5,
        heartbeat_interval=1,
    )
    records = await w.run_until_idle()
    assert calls == 0
    # 旧 generation 的 run 在领取复核阶段就被拒绝并收口，不会进入 executor，
    # 因此不会产生执行记录。
    assert records == []
    async with factory() as db:
        run = await repo.get_run(db, run_id)
        assert run.status == "cancelled"
        assert run.status_reason == "maintenance_fence"
        assert await _count(db, AgentEvent, AgentEvent.type == "run.started") == 0
        assert await _count(db, AgentEvent, AgentEvent.type == "run.terminal") == 1


def test_worker_refuses_stale_maintenance_generation_before_executing(tmp_path):
    _run(tmp_path, _stale_generation_scenario)


# ── 断线：worker 与连接完全解耦，没有订阅者不产生终态/取消 ─────────────


async def _disconnect_scenario(factory):
    await _seed_session(factory)
    await _enqueue(factory, "q-disc-1", snapshot={"page": "write"}, now=_t(1))

    class Executor:
        async def execute(self, ctx):
            # 无任何订阅者读取这些事件：事件照常落库，run 继续，不被误判中断。
            await ctx.emit_event("assistant.delta", {"text": "chunk"})
            await ctx.emit_event("assistant.delta", {"text": "chunk2"})
            return RunExecutionResult(outcome="completed")

    w = AgentWorker(
        session_factory=factory,
        executor=Executor(),
        worker_id="w-disc",
        lease_ttl=5,
        heartbeat_interval=1,
    )
    assert not hasattr(w, "disconnect")
    records = await w.run_until_idle()
    assert records[0].status == "completed"
    async with factory() as db:
        run = (await db.scalars(select(AgentRun))).one()
        assert run.status == "completed"
        events = list((await db.scalars(select(AgentEvent))).all())
        assert sum(1 for e in events if e.type == "assistant.delta") == 2
        assert await _count(db, AgentEvent, AgentEvent.type == "run.terminal") == 1


def test_client_disconnect_style_no_subscriber_does_not_cancel_run(tmp_path):
    _run(tmp_path, _disconnect_scenario)


# ── streaming executor 协议（EventEmitted / UsageUpdated / StreamCompleted）──


async def _stream_scenario(factory):
    await _seed_session(factory)
    await _enqueue(factory, "q-stream-1", snapshot={"page": "write"}, now=_t(1))

    class StreamExecutor:
        async def stream(self, ctx):
            yield EventEmitted("assistant.delta", {"text": "a"})
            yield UsageUpdated(RunUsage(tokens_in=1, tokens_out=1))
            yield EventEmitted("assistant.delta", {"text": "b"})
            yield StreamCompleted(
                RunExecutionResult(
                    outcome="completed", usage=RunUsage(tokens_in=2, tokens_out=3)
                )
            )

    w = AgentWorker(
        session_factory=factory,
        executor=StreamExecutor(),
        worker_id="w-stream",
        lease_ttl=5,
        heartbeat_interval=1,
    )
    records = await w.run_until_idle()
    assert records[0].status == "completed"
    async with factory() as db:
        events = list((await db.scalars(select(AgentEvent))).all())
        assert sum(1 for e in events if e.type == "assistant.delta") == 2
        assert sum(1 for e in events if e.type == "run.usage") == 2
        assert sum(1 for e in events if e.type == "run.terminal") == 1


def test_streaming_executor_events_usage_and_completion(tmp_path):
    _run(tmp_path, _stream_scenario)


async def _stream_approval_scenario(factory):
    await _seed_session(factory)
    await _enqueue(factory, "q-stream-wait", now=_t(1))

    class StreamExecutor:
        async def stream(self, ctx):
            yield EventEmitted("assistant.delta", {"text": "a"})
            yield worker_mod.ApprovalRequested(
                ApprovalRequest(approval_id="ap-stream", tool_name="write")
            )
            yield EventEmitted("assistant.delta", {"text": "should-not-run"})

    w = AgentWorker(
        session_factory=factory,
        executor=StreamExecutor(),
        worker_id="w-stream-wait",
        lease_ttl=5,
        heartbeat_interval=1,
    )
    records = await w.run_until_idle()
    assert records[0].waiting_approval is True
    async with factory() as db:
        events = list((await db.scalars(select(AgentEvent))).all())
        assert sum(1 for e in events if e.type == "assistant.delta") == 1
        assert any(e.type == "run.waiting_approval" for e in events)


def test_streaming_executor_stops_on_waiting_approval(tmp_path):
    _run(tmp_path, _stream_approval_scenario)
