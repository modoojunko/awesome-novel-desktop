"""c-agent-runtime-sqlite 1.6: 维护 fence / generation / worker 提交复核测试。"""

import asyncio
import json
from datetime import datetime

import pytest
from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import models  # noqa: F401 —— 注册 Base.metadata 全部表
from assistant import agent_fence_service as fence
from assistant import agent_queue_service as queue
from assistant import agent_repository as repo
from db import Base
from models.agent_runtime import (
    AgentApproval,
    AgentEvent,
    AgentInbox,
    AgentMaintenanceFence,
    AgentRun,
    AgentScopeEvent,
    AgentSession,
    AgentThread,
)

SECRET = "维护期间也绝不能泄漏到事件的正文"

# ── 测试基座 ─────────────────────────────────────────────────────────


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


def _run(tmp_path, scenario, name="agent_fence.db"):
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


def _t(second: int) -> datetime:
    return datetime(2026, 1, 1, 13, 0, second)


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


async def _count(db, model) -> int:
    return int((await db.scalar(select(func.count()).select_from(model))) or 0)


async def _pending(db, *, user="u1", novel="n1", thread="tab"):
    return await repo.list_inbox_items(
        db, user_id=user, novel_id=novel, thread_key=thread
    )


# ── 取得/释放、generation 单调、active 唯一、scope 事件 ──────────────


async def _fence_basic_scenario(factory):
    async with factory() as db:
        first = await fence.acquire_fence(
            db,
            scope_type="book",
            scope_id="n1",
            kind=fence.FENCE_KIND_BOOK_DELETE,
            owner="tester",
            note="delete book",
            now=_t(1),
        )
        await db.commit()
        assert first.fence.status == "active"
        assert first.fence.generation >= 1
        first_generation = first.fence.generation
        # 同 scope 第二个 active 被拒（不写第二条 fence）。
        with pytest.raises(fence.MaintenanceFenceConflictError):
            await fence.acquire_fence(
                db, scope_type="book", scope_id="n1", kind="backup_restore"
            )
        await db.rollback()
        active = await repo.get_active_maintenance_fence(db, "book", "n1")
        assert active is not None and active.id == first.fence.id

        # 不同 scope 的 generation 也严格递增（全局单调，防止 user/book 碰撞）。
        user_fence = await fence.acquire_fence(
            db,
            scope_type="user",
            scope_id="u1",
            kind=fence.FENCE_KIND_LOGOUT,
            now=_t(2),
        )
        await db.commit()
        assert user_fence.fence.generation > first_generation
        assert (
            await repo.latest_maintenance_generation(db, "book", "n1")
            == first_generation
        )

        # 取得 fence 写该 scope 的 fence.changed。
        book_events = await repo.read_scope_events(
            db, scope_type="book", scope_id="n1"
        )
        user_events = await repo.read_scope_events(
            db, scope_type="user", scope_id="u1"
        )
        assert [e.type for e in book_events.events] == ["fence.changed"]
        assert [e.type for e in user_events.events] == ["fence.changed"]
        assert json.loads(book_events.events[0].payload_json)["action"] == "acquired"
        assert json.loads(book_events.events[0].payload_json)["generation"] == first_generation
        assert [e.scope_seq for e in book_events.events] == [1]
        assert [e.scope_seq for e in user_events.events] == [1]

        # release by fence_id → released/finished_at + fence.changed released。
        released = await fence.release_fence(
            db, fence_id=first.fence.id, now=_t(3)
        )
        await db.commit()
        assert released is not None and released.changed is True
        assert released.fence.status == "released"
        assert released.fence.finished_at is not None
        assert await repo.get_active_maintenance_fence(db, "book", "n1") is None
        book_events = await repo.read_scope_events(
            db, scope_type="book", scope_id="n1"
        )
        assert [e.scope_seq for e in book_events.events] == [1, 2]
        assert json.loads(book_events.events[-1].payload_json)["action"] == "released"
        # 幂等释放：不再写事件。
        before = await _count(db, AgentScopeEvent)
        released_again = await fence.release_fence(db, fence_id=first.fence.id)
        assert released_again.changed is False
        assert await _count(db, AgentScopeEvent) == before
        # 按 scope 找不到 active → None（幂等无操作）。
        assert await fence.release_fence(db, scope_type="book", scope_id="n1") is None
        # 不存在的 fence_id → NotFound。
        with pytest.raises(repo.AgentNotFoundError):
            await fence.release_fence(db, fence_id="no-such-fence")

        # 再取得：generation 严格大于该 scope 最大值以及全库所有 generation。
        second = await fence.acquire_fence(
            db, scope_type="book", scope_id="n1", kind="assistant_migration", now=_t(4)
        )
        await db.commit()
        assert second.fence.generation > max(
            first_generation, user_fence.fence.generation
        )
        # 释放 user fence + book fence（按 scope 形式）。
        rel_user = await fence.release_fence(
            db, scope_type="user", scope_id="u1", now=_t(5)
        )
        assert rel_user is not None and rel_user.changed
        rel_second = await fence.release_fence(
            db, scope_type="book", scope_id="n1", now=_t(5)
        )
        await db.commit()
        assert rel_second is not None and rel_second.changed
        book_events = await repo.read_scope_events(
            db, scope_type="book", scope_id="n1"
        )
        actions = [
            json.loads(e.payload_json)["action"]
            for e in book_events.events
            if e.type == "fence.changed"
        ]
        assert actions == ["acquired", "released", "acquired", "released"]
        assert [e.scope_seq for e in book_events.events] == [1, 2, 3, 4]
        user_events = await repo.read_scope_events(
            db, scope_type="user", scope_id="u1"
        )
        assert [
            json.loads(e.payload_json)["action"] for e in user_events.events
        ] == ["acquired", "released"]
        # 同一 scope 的 generation 不可重复（DB 唯一约束）。
        rows = list(
            (
                await db.scalars(
                    select(AgentMaintenanceFence).where(
                        AgentMaintenanceFence.scope_type == "book",
                        AgentMaintenanceFence.scope_id == "n1",
                    )
                )
            ).all()
        )
        assert len({r.generation for r in rows}) == len(rows) == 2


def test_fence_acquire_release_monotonic_unique_and_scope_events(tmp_path):
    _run(tmp_path, _fence_basic_scenario)


async def _fence_conflict_race_scenario(factory):
    async def _attempt():
        async with factory() as db:
            try:
                acq = await fence.acquire_fence(
                    db,
                    scope_type="book",
                    scope_id="n1",
                    kind=fence.FENCE_KIND_BACKUP_RESTORE,
                    owner="race",
                )
                await db.commit()
                return ("ok", acq.fence.id, acq.fence.generation)
            except fence.MaintenanceFenceConflictError:
                await db.rollback()
                return ("conflict", None, None)
            except Exception as exc:  # noqa: BLE001 - 记录竞争失败类别供断言
                await db.rollback()
                return ("error", type(exc).__name__, str(exc))

    results = await asyncio.gather(_attempt(), _attempt())
    assert [r[0] for r in results].count("ok") == 1
    assert [r[0] for r in results].count("conflict") == 1, results
    async with factory() as db:
        active = list(
            (
                await db.scalars(
                    select(AgentMaintenanceFence).where(
                        AgentMaintenanceFence.scope_type == "book",
                        AgentMaintenanceFence.scope_id == "n1",
                        AgentMaintenanceFence.status == "active",
                    )
                )
            ).all()
        )
        assert len(active) == 1
        assert active[0].generation == next(r[2] for r in results if r[0] == "ok")
        fences = await _count(db, AgentMaintenanceFence)
        assert fences >= 1


def test_concurrent_fence_acquire_only_one_active(tmp_path):
    _run(tmp_path, _fence_conflict_race_scenario)


# ── fence 阻止新提交/新 run；取得时取消活跃 run ────────────────────


async def _fence_blocks_submit_scenario(factory):
    sid = await _seed_session(factory, thread="tab")
    async with factory() as db:
        pending = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            session_id=sid,
            request_id="block-1",
            payload_json={"prose_text": SECRET},
            auto_schedule=False,
            now=_t(1),
        )
        active = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n2",
            thread_key="other",
            request_id="block-run",
            now=_t(2),
        )
        assert active.run is not None
        active_run = active.run
        # 为 active run 建 pending 审批，验证取得 fence 会取消审批。
        approval = AgentApproval(
            user_id="u1",
            novel_id="n2",
            thread_key="other",
            session_id=active_run.session_id,
            message_id="m-1",
            run_id=active_run.id,
            tool_name="write_chapter",
            status="pending",
            origin="runtime",
        )
        db.add(approval)
        await db.flush()
        approval_id = approval.id
        await db.commit()

        acq = await fence.acquire_fence(
            db,
            scope_type="book",
            scope_id="n1",
            kind=fence.FENCE_KIND_BOOK_DELETE,
            now=_t(3),
        )
        # n2 的 run 不在 book n1 范围，不被取消；book n1 的 pending 不被删。
        await db.commit()
        assert acq.cancelled_run_ids == ()
        assert (await repo.get_run(db, active_run.id)).status == "running"
        assert (await db.get(AgentApproval, approval_id)).status == "pending"
        before_inbox = await _count(db, AgentInbox)
        before_runs = await _count(db, AgentRun)
        before_threads = await _count(db, AgentThread)
        before_sessions = await _count(db, AgentSession)
        before_events = await _count(db, AgentScopeEvent)

        # book fence active：新提交/新 run 被拒且不建 inbox/消息/run。
        with pytest.raises(queue.QueueMaintenanceBlockedError) as exc_info:
            await queue.enqueue_input_for_thread(
                db,
                user_id="u1",
                novel_id="n1",
                thread_key="tab",
                request_id="block-2",
                payload_json={"prose_text": "被拒绝的新提交"},
                now=_t(4),
            )
        assert exc_info.value.scope_type == "book"
        assert exc_info.value.generation == acq.fence.generation
        assert await _count(db, AgentInbox) == before_inbox
        assert await _count(db, AgentRun) == before_runs
        assert await _count(db, AgentThread) == before_threads
        assert await _count(db, AgentSession) == before_sessions
        assert await _count(db, AgentScopeEvent) == before_events
        assert await repo.get_inbox_by_request_id(db, "block-2") is None

        # 继续命令与调度原语也被 fence 阻止；队列项/摘要保持不变。
        with pytest.raises(queue.QueueMaintenanceBlockedError):
            await queue.continue_one(
                db, user_id="u1", novel_id="n1", thread_key="tab"
            )
        with pytest.raises(queue.QueueMaintenanceBlockedError):
            await queue.continue_all(
                db, user_id="u1", novel_id="n1", thread_key="tab"
            )
        disp = await queue.schedule_next_for_thread(
            db, user_id="u1", novel_id="n1", thread_key="tab", now=_t(5)
        )
        assert disp.outcome == "fence_active"
        assert disp.run is None
        assert disp.blocking_scope == "book"
        item = await repo.get_inbox_item(db, pending.item.id)
        assert item.status == "queued"
        assert item.maintenance_generation == 0
        assert await repo.get_active_run(db, "u1", "n1", "tab") is None
        # 释放 book fence 时 rebind 但不自动调度（auto_dispatch=False）。
        rel = await fence.release_fence(
            db, fence_id=acq.fence.id, auto_dispatch=False, now=_t(6)
        )
        await db.commit()
        assert rel.changed and rel.rebound_item_ids == (pending.item.id,)
        assert rel.dispatched_run_ids == ()
        item = await repo.get_inbox_item(db, pending.item.id)
        assert item.status == "queued"
        assert item.maintenance_generation == acq.fence.generation

        # user scope fence 同样阻止提交（即使 book 无 fence）。
        user_f = await fence.acquire_fence(
            db,
            scope_type="user",
            scope_id="u1",
            kind=fence.FENCE_KIND_LOGOUT,
            now=_t(7),
        )
        await db.commit()
        assert active_run.id in user_f.cancelled_run_ids
        cancelled = await repo.get_run(db, active_run.id)
        assert cancelled.status == "cancelled"
        assert cancelled.status_reason.startswith("fence_")
        assert (await db.get(AgentApproval, approval_id)).status == "cancelled"
        with pytest.raises(queue.QueueMaintenanceBlockedError):
            await queue.enqueue_input_for_thread(
                db,
                user_id="u1",
                novel_id="n1",
                thread_key="tab",
                request_id="block-3",
                now=_t(8),
            )
        await fence.release_fence(
            db, fence_id=user_f.fence.id, auto_dispatch=False, now=_t(9)
        )
        await db.commit()
        item = await repo.get_inbox_item(db, pending.item.id)
        assert item.maintenance_generation == user_f.fence.generation


def test_fence_blocks_submit_continue_dispatch_and_cancels_runs(tmp_path):
    _run(tmp_path, _fence_blocks_submit_scenario)


# ── 释放重绑：有效项 generation 前进、失效项清除、queued 自动调度 ──


async def _fence_release_rebind_scenario(factory):
    sid_a = await _seed_session(factory, thread="a")
    sid_b = await _seed_session(factory, thread="b")
    sid_bad = await _seed_session(factory, thread="bad")
    async with factory() as db:
        a_item = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="a",
            session_id=sid_a,
            request_id="rebind-a",
            payload_json={"prose_text": "A 正文"},
            auto_schedule=False,
            now=_t(1),
        )
        b_item = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="b",
            session_id=sid_b,
            request_id="rebind-b",
            payload_json={"prose_text": "B 正文"},
            auto_schedule=False,
            now=_t(2),
        )
        await queue.transition_thread_queue_state(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="b",
            to_status="paused",
            to_reason="user_stop",
            now=_t(3),
        )
        bad_item = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="bad",
            session_id=sid_bad,
            request_id="rebind-bad",
            payload_json={"prose_text": "失效目标正文"},
            auto_schedule=False,
            now=_t(4),
        )
        await repo.mark_session_cleared(db, sid_bad, user_id="u1", now=_t(5))
        acq = await fence.acquire_fence(
            db,
            scope_type="book",
            scope_id="n1",
            kind=fence.FENCE_KIND_BACKUP_RESTORE,
            now=_t(6),
        )
        await db.commit()
        assert acq.fence.generation >= 1
        # fence active 期间 generation 尚未重绑。
        for res in (a_item, b_item, bad_item):
            current = await repo.get_inbox_item(db, res.item.id)
            assert current.maintenance_generation == 0

        rel = await fence.release_fence(db, fence_id=acq.fence.id, now=_t(7))
        await db.commit()
        assert rel is not None and rel.changed
        assert set(rel.rebound_item_ids) == {a_item.item.id, b_item.item.id}
        assert set(rel.purged_item_ids) == {bad_item.item.id}
        assert rel.dispatched_run_ids == ()
        # 释放只重绑，不隐式启动新 run：队列状态/原因保持（a 仍 queued）。
        a_queued = await repo.get_inbox_item(db, a_item.item.id)
        assert a_queued.status == "queued"
        assert a_queued.maintenance_generation == acq.fence.generation
        # 调用调度原语后 queued 才自动开始、paused 不动。
        dispatched = await queue.dispatch_available(
            db, user_id="u1", novel_id="n1", now=_t(8)
        )
        await db.commit()
        assert len([r for r in dispatched if r.run is not None]) == 1
        a_after = await repo.get_inbox_item(db, a_item.item.id)
        # a 是 queued：调度后成为新 run，generation 已重绑到当前。
        assert a_after.status == "consumed"
        assert a_after.maintenance_generation == acq.fence.generation
        a_run = await repo.get_active_run(db, "u1", "n1", "a")
        assert a_run is not None
        assert a_run.maintenance_generation == acq.fence.generation
        # b 是 paused：generation 重绑但保持 paused/user_stop，不自动开始。
        b_after = await repo.get_inbox_item(db, b_item.item.id)
        assert b_after.status == "paused"
        assert b_after.status_reason == "user_stop"
        assert b_after.maintenance_generation == acq.fence.generation
        assert await repo.get_active_run(db, "u1", "n1", "b") is None
        summary_b = await repo.thread_queue_summary(
            db, user_id="u1", novel_id="n1", thread_key="b"
        )
        assert summary_b.queue_state == "paused"
        assert summary_b.queue_reason == "user_stop"
        # 失效目标：removed + payload 清空 + 事件。
        bad_after = await repo.get_inbox_item(db, bad_item.item.id)
        assert bad_after.status == "removed"
        assert bad_after.payload_json == "{}"
        # 事件：fence released（带计数）、queue_changed generation_rebound / purged。
        book_events = await repo.read_scope_events(
            db, scope_type="book", scope_id="n1"
        )
        assert json.loads(book_events.events[-1].payload_json)["action"] == "released"
        assert json.loads(book_events.events[-1].payload_json)["rebound_count"] == 2
        assert json.loads(book_events.events[-1].payload_json)["purged_count"] == 1
        a_events = await repo.read_scope_events(
            db,
            scope_type="thread",
            scope_id=repo.thread_scope_id("n1", "a"),
        )
        actions = [
            json.loads(e.payload_json)["action"]
            for e in a_events.events
            if e.type == "thread.queue_changed"
        ]
        assert "generation_rebound" in actions
        assert "consumed" in actions
        bad_events = await repo.read_scope_events(
            db,
            scope_type="thread",
            scope_id=repo.thread_scope_id("n1", "bad"),
        )
        bad_actions = [
            json.loads(e.payload_json)["action"]
            for e in bad_events.events
            if e.type == "thread.queue_changed"
        ]
        assert "purged_invalid_target" in bad_actions
        for ev in list(book_events.events) + list(a_events.events) + list(bad_events.events):
            assert SECRET not in ev.payload_json
            assert "prose_text" not in ev.payload_json
        # 幂等释放不重复重绑/追加事件。
        before = await _count(db, AgentScopeEvent)
        again = await fence.release_fence(db, fence_id=acq.fence.id)
        assert again.changed is False
        assert await _count(db, AgentScopeEvent) == before


def test_release_rebinds_valid_purges_invalid_and_dispatch_starts_only_queued(tmp_path):
    _run(tmp_path, _fence_release_rebind_scenario)


# ── 多 scope fence：先释放低级 fence 仍被另一 scope 阻塞 ──────────────


async def _multi_scope_scenario(factory):
    sid = await _seed_session(factory, thread="tab")
    async with factory() as db:
        item = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            session_id=sid,
            request_id="multi-1",
            auto_schedule=False,
            now=_t(1),
        )
        book_f = await fence.acquire_fence(
            db,
            scope_type="book",
            scope_id="n1",
            kind=fence.FENCE_KIND_BACKUP_RESTORE,
            now=_t(2),
        )
        user_f = await fence.acquire_fence(
            db,
            scope_type="user",
            scope_id="u1",
            kind=fence.FENCE_KIND_ACCOUNT_SWITCH,
            now=_t(3),
        )
        await db.commit()
        assert user_f.fence.generation > book_f.fence.generation
        # 只释放 book：item generation 重绑到当前 max（user generation），
        # 但 user fence 仍 active，调度必须被阻塞。
        rel_book = await fence.release_fence(
            db, fence_id=book_f.fence.id, now=_t(4)
        )
        await db.commit()
        assert rel_book.changed
        assert rel_book.rebound_item_ids == (item.item.id,)
        assert rel_book.dispatched_run_ids == ()
        current = await repo.get_inbox_item(db, item.item.id)
        assert current.status == "queued"
        assert current.maintenance_generation == user_f.fence.generation
        disp = await queue.schedule_next_for_thread(
            db, user_id="u1", novel_id="n1", thread_key="tab", now=_t(5)
        )
        assert disp.outcome == "fence_active"
        assert disp.blocking_scope == "user"
        assert await repo.get_active_run(db, "u1", "n1", "tab") is None
        # 释放 user fence：当前 generation 已同值，无需再重绑；释放本身不隐式
        # 启动 run，显式调度后才自动开始。
        rel_user = await fence.release_fence(
            db, fence_id=user_f.fence.id, now=_t(6)
        )
        await db.commit()
        assert rel_user.changed
        assert rel_user.rebound_item_ids == ()
        assert rel_user.dispatched_run_ids == ()
        assert await repo.get_active_run(db, "u1", "n1", "tab") is None
        dispatched = await queue.dispatch_available(
            db, user_id="u1", novel_id="n1", now=_t(7)
        )
        await db.commit()
        assert len([r for r in dispatched if r.run is not None]) == 1
        run = await repo.get_active_run(db, "u1", "n1", "tab")
        assert run is not None
        assert run.maintenance_generation == user_f.fence.generation
        consumed = await repo.get_inbox_item(db, item.item.id)
        assert consumed.status == "consumed"


def test_release_one_scope_waits_for_other_scope_fence(tmp_path):
    _run(tmp_path, _multi_scope_scenario)


# ── worker 写入前复核：active fence / generation / run 终态 ──────────


async def _worker_validation_scenario(factory):
    async with factory() as db:
        started = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            request_id="val-1",
            payload_json={"page": "write"},
            now=_t(1),
        )
        assert started.run is not None
        await db.commit()
        run1 = started.run
        ok = await fence.check_worker_commit(db, run_id=run1.id)
        assert ok.ok is True
        assert ok.reason is None
        assert ok.generation == 0
        assert ok.current_generation == 0
        assert ok.run_status == "running"
        validated = await fence.validate_worker_commit(db, run_id=run1.id)
        assert validated.ok is True
        # 带 inbox_id 复核：inbox 已被消费且属于该 run。
        val_inbox = await fence.validate_worker_commit(
            db, run_id=run1.id, inbox_id=started.item.id
        )
        assert val_inbox.ok is True

        # 取得 fence → run 被取消；旧 worker 的复核失败，不得写任何东西。
        acq = await fence.acquire_fence(
            db,
            scope_type="book",
            scope_id="n1",
            kind=fence.FENCE_KIND_BOOK_DELETE,
            now=_t(2),
        )
        await db.commit()
        assert run1.id in acq.cancelled_run_ids
        counts_before = {
            "events": await _count(db, AgentEvent),
            "scope_events": await _count(db, AgentScopeEvent),
            "approvals": await _count(db, AgentApproval),
        }
        blocked = await fence.check_worker_commit(db, run_id=run1.id)
        assert blocked.ok is False
        assert blocked.reason == "maintenance_fence_active"
        assert blocked.user_fence_id is None
        assert blocked.book_fence_id == acq.fence.id
        with pytest.raises(fence.WorkerCommitRejectedError) as exc_info:
            await fence.validate_worker_commit(db, run_id=run1.id)
        assert exc_info.value.validation.reason == "maintenance_fence_active"
        # 复核不写表（无幽灵事件/审批/effect）。
        assert await _count(db, AgentEvent) == counts_before["events"]
        assert await _count(db, AgentScopeEvent) == counts_before["scope_events"]
        assert await _count(db, AgentApproval) == counts_before["approvals"]

        # 释放后 generation 前进：旧 run 仍是 cancelled，先被 generation_stale 拒绝。
        rel = await fence.release_fence(
            db, fence_id=acq.fence.id, auto_dispatch=False, now=_t(3)
        )
        await db.commit()
        assert rel.changed
        stale = await fence.check_worker_commit(db, run_id=run1.id)
        assert stale.ok is False
        assert stale.reason == "generation_stale"
        assert stale.generation == 0
        assert stale.current_generation == acq.fence.generation
        with pytest.raises(fence.WorkerCommitRejectedError):
            await fence.validate_worker_commit(db, run_id=run1.id)
        # 新提交 → 新 run 捕获当前 generation，可正常复核。
        fresh = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            request_id="val-2",
            now=_t(4),
        )
        await db.commit()
        assert fresh.run is not None
        fresh_run_id = fresh.run.id
        fresh_item_id = fresh.item.id
        assert fresh.run.maintenance_generation == acq.fence.generation
        fresh_ok = await fence.validate_worker_commit(
            db, run_id=fresh_run_id, inbox_id=fresh_item_id
        )
        assert fresh_ok.ok is True
        assert fresh_ok.generation == acq.fence.generation
        # 同 run 的 generation 再前进（新 fence）后旧 generation 的复核失败。
        acq2 = await fence.acquire_fence(
            db,
            scope_type="user",
            scope_id="u1",
            kind=fence.FENCE_KIND_LOGOUT,
            now=_t(5),
        )
        await db.commit()
        old_gen = await fence.check_worker_commit(db, run_id=fresh_run_id)
        assert old_gen.ok is False
        assert old_gen.reason == "maintenance_fence_active"
        await fence.release_fence(
            db, fence_id=acq2.fence.id, auto_dispatch=False, now=_t(6)
        )
        await db.commit()
        advanced = await fence.check_worker_commit(db, run_id=fresh_run_id)
        assert advanced.ok is False
        assert advanced.reason == "generation_stale"
        # run 终态复核失败（即使 generation 匹配也不能提交）。
        refreshed = await repo.get_run(db, fresh_run_id)
        assert refreshed.status == "cancelled"
        # 手工把 generation 对齐以单测 run_not_active 分支。
        await db.execute(
            AgentRun.__table__.update()
            .where(AgentRun.id == fresh_run_id)
            .values(maintenance_generation=advanced.current_generation)
        )
        await db.flush()
        db.expire_all()
        inactive = await fence.check_worker_commit(db, run_id=fresh_run_id)
        assert inactive.ok is False
        assert inactive.reason == "run_not_active"
        # 缺参数 / 不存在的 run 不应静默 ok。
        with pytest.raises(ValueError):
            await fence.check_worker_commit(db)
        missing = await fence.check_worker_commit(db, run_id="missing-run")
        assert missing.ok is False
        assert missing.reason == "run_not_found"
        await db.rollback()


def test_worker_commit_validation_rejects_active_fence_and_stale_generation(tmp_path):
    _run(tmp_path, _worker_validation_scenario)


# ── 与登出/换号的组合：fence 取消 run → held → 释放不自动执行 ────────


async def _fence_logout_scenario(factory):
    async with factory() as db:
        started = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            request_id="logout-fence-run",
            now=_t(1),
        )
        assert started.run is not None
        pending = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            request_id="logout-fence-2",
            payload_json={"prose_text": "换号保留"},
            now=_t(2),
        )
        await db.commit()
        user_fence = await fence.acquire_fence(
            db,
            scope_type="user",
            scope_id="u1",
            kind=fence.FENCE_KIND_LOGOUT,
            now=_t(3),
        )
        await db.commit()
        assert started.run.id in user_fence.cancelled_run_ids
        # 1.9 语义：fence 取消 run 后，queue 原语把全部待处理项转 held。
        held = await queue.hold_queues_for_logout(
            db, user_id="u1", reason="logout", cancel_active_runs=False, now=_t(4)
        )
        await db.commit()
        assert pending.item.id in held.changed_item_ids
        item = await repo.get_inbox_item(db, pending.item.id)
        assert item.status == "held_after_logout"
        assert item.status_reason == "logout"
        assert item.maintenance_generation == 0  # 等 fence 释放重绑
        # 释放 fence（默认只重绑）：held 项仍不自动执行，只重绑。
        rel = await fence.release_fence(db, fence_id=user_fence.fence.id, now=_t(5))
        await db.commit()
        assert rel.changed
        assert rel.rebound_item_ids == (pending.item.id,)
        assert rel.dispatched_run_ids == ()
        item = await repo.get_inbox_item(db, pending.item.id)
        assert item.status == "held_after_logout"
        assert item.status_reason == "logout"
        assert item.maintenance_generation == user_fence.fence.generation
        assert await repo.get_active_run(db, "u1", "n1", "tab") is None
        summary = await repo.thread_queue_summary(
            db, user_id="u1", novel_id="n1", thread_key="tab"
        )
        assert summary.queue_state == "held_after_logout"
        assert summary.queue_reason == "logout"
        # 旧账号重新登录后显式 continue_all 才另起新 run（generation 当前）。
        resumed = await queue.continue_all(
            db, user_id="u1", novel_id="n1", thread_key="tab", now=_t(6)
        )
        await db.commit()
        assert resumed.dispatch is not None and resumed.dispatch.run is not None
        assert resumed.dispatch.run.id != started.run.id
        assert resumed.dispatch.run.maintenance_generation == user_fence.fence.generation


def test_fence_acquire_logout_hold_release_rebind_and_explicit_continue(tmp_path):
    _run(tmp_path, _fence_logout_scenario)
