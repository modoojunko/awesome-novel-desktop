"""c-agent-runtime-sqlite 1.5: 线程队列持久状态 / 调度 / 摘要作用域事件测试。"""

import asyncio
import json
from datetime import datetime

import pytest
from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import models  # noqa: F401 —— 注册 Base.metadata 全部表
from assistant import agent_queue_service as queue
from assistant import agent_repository as repo
from assistant.agent_runtime_limits import (
    DEFAULT_MAX_ACTIVE_RUNS_PER_BOOK,
    DEFAULT_MAX_ACTIVE_RUNS_PER_USER,
    DEFAULT_MAX_PENDING_ITEMS_PER_THREAD,
    DEFAULT_RUN_TOKEN_BUDGET,
    RuntimeLimits,
    budget_exhausted_message,
    concurrency_wait_message,
    queue_full_message,
)
from db import Base
from models.agent_runtime import (
    AgentApproval,
    AgentEvent,
    AgentInbox,
    AgentMessage,
    AgentRun,
    AgentScopeEvent,
    AgentSession,
    AgentThread,
)

SECRET = "这是绝不能进入消息事件日志的屏上正文"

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


def _run(tmp_path, scenario, name="agent_queue.db"):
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
    return datetime(2026, 1, 1, 12, 0, second)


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


# ── 产品配置默认值 / 文案 ───────────────────────────────────────────


def test_product_limit_defaults_config_and_messages():
    limits = RuntimeLimits()
    assert limits.max_active_runs_per_user == DEFAULT_MAX_ACTIVE_RUNS_PER_USER == 2
    assert limits.max_active_runs_per_book == DEFAULT_MAX_ACTIVE_RUNS_PER_BOOK == 1
    assert (
        limits.max_pending_items_per_thread
        == DEFAULT_MAX_PENDING_ITEMS_PER_THREAD
        == 10
    )
    assert limits.run_token_budget == DEFAULT_RUN_TOKEN_BUDGET == 1_000_000
    assert limits.run_cost_budget is None

    overridden = RuntimeLimits.from_product_config(
        {
            "max_active_runs_per_user": 4,
            "max_active_runs_per_book": 2,
            "max_pending_items_per_thread": 3,
            "run_token_budget": 500,
            "run_cost_budget": 1.5,
            "unrelated_product_setting": "ignored",
        }
    )
    assert overridden.max_active_runs_per_user == 4
    assert overridden.max_active_runs_per_book == 2
    assert overridden.max_pending_items_per_thread == 3
    assert overridden.run_token_budget == 500
    assert overridden.run_cost_budget == 1.5
    assert overridden.with_overrides(max_pending_items_per_thread=7).max_pending_items_per_thread == 7
    assert limits.max_pending_items_per_thread == 10  # 原对象不可变

    for bad in (0, -1, True):
        with pytest.raises(ValueError):
            RuntimeLimits(max_pending_items_per_thread=bad)
    with pytest.raises(ValueError):
        RuntimeLimits(run_cost_budget=0)
    with pytest.raises(ValueError):
        RuntimeLimits(run_cost_budget=True)

    assert (
        queue_full_message(10)
        == "这个对话的待处理消息已满（上限 10 条）。请等前面的消息处理完，或先移除一条，再发送。"
    )
    assert concurrency_wait_message(
        reason="user", user_limit=2, book_limit=1
    ) == "当前已有 2 个助手任务在运行，这条已排队，有空位后自动开始。"
    assert (
        concurrency_wait_message(reason="book", user_limit=2, book_limit=1)
        == "这本书已有助手在运行，这条已排队，有空位后自动开始。"
    )
    assert "1,000,000 tokens" in budget_exhausted_message(
        limits, paused_count=3
    )
    assert "后面 3 条消息已暂停" in budget_exhausted_message(limits, paused_count=3)
    cost_limits = limits.with_overrides(run_cost_budget=12.5)
    assert "单次费用上限（12.5）" in budget_exhausted_message(
        cost_limits, paused_count=1, cost_triggered=True
    )


# ── 入队：thread/session 解析、快照与事件 ──────────────────────────


async def _enqueue_snapshot_scenario(factory):
    async with factory() as db:
        payload = {
            "page": "write",
            "focus": "editor",
            "unsaved": True,
            "tool_hint": "continue",
            "model": "m1",
            "thinking": {"mode": "high"},
            "prose_text": SECRET,
        }
        result = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            request_id="req-1",
            payload_json=payload,
            auto_schedule=False,
            now=_t(0),
        )
        await db.commit()
        assert result.created is True
        assert result.item.status == "queued"
        assert result.item.status_reason is None
        assert result.summary.queue_state == "queued"
        assert result.summary.queue_reason is None
        assert result.summary.pending_count == 1
        assert result.run is None
        assert json.loads(result.item.payload_json)["prose_text"] == SECRET
        thread = await repo.get_thread(db, "u1", "n1", "tab")
        assert thread.current_session_id == result.item.session_id
        session = await db.get(AgentSession, result.item.session_id)
        assert session is not None and session.cleared_at is None
        # 入队服务不写聊天消息；不写会话事件。
        assert await _count(db, AgentMessage) == 0
        assert await _count(db, AgentEvent) == 0

        scope_page = await repo.read_scope_events(
            db,
            scope_type="thread",
            scope_id=repo.thread_scope_id("n1", "tab"),
        )
        assert [e.scope_seq for e in scope_page.events] == list(
            range(1, len(scope_page.events) + 1)
        )
        assert "thread.queue_changed" in {e.type for e in scope_page.events}
        for ev in scope_page.events:
            assert SECRET not in ev.payload_json
            assert "prose_text" not in ev.payload_json

        # 同 request_id 同载荷重放：幂等、不重复写事件。
        event_count_before = await _count(db, AgentScopeEvent)
        replayed = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            request_id="req-1",
            payload_json=payload,
            auto_schedule=False,
            now=_t(1),
        )
        assert replayed.created is False
        assert replayed.item.id == result.item.id
        assert await _count(db, AgentScopeEvent) == event_count_before
        # 同 request_id 不同载荷：冲突。
        with pytest.raises(repo.InboxRequestConflictError):
            await queue.enqueue_input_for_thread(
                db,
                user_id="u1",
                novel_id="n1",
                thread_key="tab",
                request_id="req-1",
                payload_json={"prose_text": "不同载荷"},
                auto_schedule=False,
            )

        dispatch = await queue.schedule_next_for_thread(
            db, user_id="u1", novel_id="n1", thread_key="tab", now=_t(2)
        )
        await db.commit()
        assert dispatch.outcome == "dispatched"
        assert dispatch.run is not None
        assert dispatch.snapshot is not None
        assert dispatch.snapshot["prose_text"] == SECRET
        assert dispatch.run.inbox_id == result.item.id
        assert dispatch.run.session_id == result.item.session_id
        assert dispatch.run.maintenance_generation == 0
        consumed = await repo.get_inbox_item(db, result.item.id)
        assert consumed.status == "consumed"
        assert consumed.payload_json == "{}"
        assert consumed.run_id == dispatch.run.id
        assert consumed.consumed_at is not None
        # 正文只在 inbox 待处理快照里；出队后库里/事件里没有可读取副本。
        all_events = list((await db.scalars(select(AgentScopeEvent))).all())
        assert all(SECRET not in ev.payload_json for ev in all_events)
        assert all("prose_text" not in ev.payload_json for ev in all_events)
        assert await _count(db, AgentMessage) == 0
        assert await _count(db, AgentEvent) == 0
        # 快照消费后同 request_id 重放仍幂等（不能因 payload 已清空误判冲突）。
        replay_after_consume = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            request_id="req-1",
            payload_json=payload,
            auto_schedule=False,
        )
        assert replay_after_consume.created is False
        assert replay_after_consume.item.id == result.item.id
        assert await _count(db, AgentInbox) == 1
        # 其它账号读不到该 inbox 快照，也不能用同 request_id 冒领。
        assert await repo.get_inbox_item(db, result.item.id, user_id="u2") is None
        with pytest.raises(repo.InboxRequestConflictError):
            await queue.enqueue_input_for_thread(
                db,
                user_id="u2",
                novel_id="n1",
                thread_key="tab",
                request_id="req-1",
                payload_json=payload,
                auto_schedule=False,
            )


def test_enqueue_resolves_thread_session_and_clears_prose_snapshot(tmp_path):
    _run(tmp_path, _enqueue_snapshot_scenario)


# ── 队列上限（四态计入，不含活跃 run；先于并发满）────────────────────


async def _queue_limit_scenario(factory):
    async with factory() as db:
        items = []
        for i in range(10):
            res = await queue.enqueue_input_for_thread(
                db,
                user_id="u1",
                novel_id="n1",
                thread_key="tab",
                request_id=f"r{i}",
                payload_json={"prose_text": f"正文{i}", "page": "write"},
                auto_schedule=False,
                now=_t(i),
            )
            items.append(res.item)
        assert await repo.queue_depth(
            db, user_id="u1", novel_id="n1", thread_key="tab"
        ) == 10
        thread_count = await _count(db, AgentThread)
        session_count = await _count(db, AgentSession)
        event_count = await _count(db, AgentScopeEvent)
        with pytest.raises(queue.QueueLimitExceededError) as exc_info:
            await queue.enqueue_input_for_thread(
                db,
                user_id="u1",
                novel_id="n1",
                thread_key="tab",
                request_id="r10",
                payload_json={"prose_text": "第十一条正文"},
                auto_schedule=False,
            )
        err = exc_info.value
        assert err.queue_limit == 10
        assert str(err) == queue_full_message(10)
        # 不建 inbox/消息/run/thread/session，原队列不变。
        assert await _count(db, AgentInbox) == 10
        assert await _count(db, AgentRun) == 0
        assert await _count(db, AgentMessage) == 0
        assert await _count(db, AgentThread) == thread_count
        assert await _count(db, AgentSession) == session_count
        assert await _count(db, AgentScopeEvent) == event_count
        assert await repo.get_inbox_by_request_id(db, "r10") is None

        # 全部暂停后仍计入队列深度；队列满拒绝先于并发状态判断。
        transition = await queue.transition_thread_queue_state(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            to_status="paused",
            to_reason="user_stop",
            now=_t(20),
        )
        assert len(transition.changed_item_ids) == 10
        assert transition.summary.queue_state == "paused"
        assert transition.summary.paused_count == 10
        with pytest.raises(queue.QueueLimitExceededError):
            await queue.enqueue_input_for_thread(
                db,
                user_id="u1",
                novel_id="n1",
                thread_key="tab",
                request_id="r10b",
                payload_json={"prose_text": "仍满"},
                auto_schedule=False,
            )

        # 移除一条释放名额并清空快照；暂停队列新提交继承暂停状态。
        removed = await queue.remove_inbox_item(
            db, inbox_id=items[0].id, user_id="u1", now=_t(21)
        )
        assert removed.changed is True
        assert removed.item.status == "removed"
        assert removed.item.payload_json == "{}"
        assert removed.summary.pending_count == 9

        accepted = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            request_id="r11",
            payload_json={"prose_text": "暂停期间的新提交"},
            auto_schedule=True,
            now=_t(22),
        )
        await db.commit()
        assert accepted.item.status == "paused"
        assert accepted.item.status_reason == "user_stop"
        assert accepted.dispatch is None
        assert accepted.summary.queue_state == "paused"
        assert accepted.summary.queue_reason == "user_stop"
        assert accepted.summary.pending_count == 10
        assert await _count(db, AgentRun) == 0
        assert await repo.queue_depth(
            db, user_id="u1", novel_id="n1", thread_key="tab"
        ) == 10
        # 移除项不计深度，consumed 也不计深度。
        pending_ids = {i.id for i in await _pending(db)}
        assert items[0].id not in pending_ids


def test_queue_limit_counts_all_four_states_and_rejects_atomically(tmp_path):
    _run(tmp_path, _queue_limit_scenario)


# ── 状态迁移矩阵：停止/失败/预算/重启/登出/清号 ─────────────────────


async def _pause_matrix2_scenario(factory):
    async with factory() as db:
        first = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            request_id="tab-run",
            payload_json={"page": "write"},
            now=_t(1),
        )
        assert first.run is not None
        second = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            request_id="tab-2",
            payload_json={"prose_text": "第二条"},
            now=_t(2),
        )
        third = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            request_id="tab-3",
            payload_json={"prose_text": "第三条"},
            now=_t(3),
        )
        assert second.item.status == "queued"
        assert second.item.status_reason == "thread_busy"
        assert second.summary.queue_state == "queued"
        assert second.summary.queue_reason == "thread_busy"
        assert third.item.position == 3

        stopped = await queue.apply_run_outcome(
            db,
            run_id=first.run.id,
            status="cancelled",
            status_reason="user_stop",
            now=_t(4),
        )
        assert stopped.run.status == "cancelled"
        assert stopped.run.status_reason == "user_stop"
        assert stopped.effective_status_reason == "user_stop"
        assert set(stopped.transitioned_item_ids) == {second.item.id, third.item.id}
        pending = await _pending(db)
        assert {i.status for i in pending} == {"paused"}
        assert {i.status_reason for i in pending} == {"user_stop"}
        # paused 仍保留提交快照（prose_text 只在待处理 inbox）。
        assert json.loads(pending[0].payload_json)["prose_text"] == "第二条"
        summary = await repo.thread_queue_summary(
            db, user_id="u1", novel_id="n1", thread_key="tab"
        )
        assert summary.queue_state == "paused"
        assert summary.queue_reason == "user_stop"
        assert summary.paused_count == 2

        # 暂停期间新提交继承 paused/user_stop，不自动开始。
        fourth = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            request_id="tab-4",
            payload_json={"prose_text": "第四条"},
            auto_schedule=True,
            now=_t(5),
        )
        assert fourth.item.status == "paused"
        assert fourth.item.status_reason == "user_stop"
        assert fourth.dispatch is None
        assert fourth.item.position == 4
        assert await repo.get_active_run(db, "u1", "n1", "tab") is None

        # 失败 → paused/run_failed。
        f1 = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab-fail",
            request_id="fail-run",
            now=_t(6),
        )
        assert f1.run is not None
        f2 = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab-fail",
            request_id="fail-2",
            payload_json={"prose_text": "失败后的项"},
            now=_t(7),
        )
        failed = await queue.apply_run_outcome(
            db, run_id=f1.run.id, status="failed", status_reason="provider_error", now=_t(8)
        )
        assert failed.run.status == "failed"
        failed_pending = await _pending(db, thread="tab-fail")
        assert [i.status for i in failed_pending] == ["paused"]
        assert [i.status_reason for i in failed_pending] == ["run_failed"]
        failed_summary = await repo.thread_queue_summary(
            db, user_id="u1", novel_id="n1", thread_key="tab-fail"
        )
        assert failed_summary.queue_state == "paused"
        assert failed_summary.queue_reason == "run_failed"
        assert f2.item.id in failed.transitioned_item_ids

        # 预算耗尽 → paused/budget_exhausted。
        b1 = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab-budget",
            request_id="budget-run",
            now=_t(9),
        )
        b2 = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab-budget",
            request_id="budget-2",
            now=_t(10),
        )
        budget = await queue.apply_run_outcome(
            db, run_id=b1.run.id, status="budget_exhausted", status_reason="budget_exhausted", now=_t(11)
        )
        budget_pending = await _pending(db, thread="tab-budget")
        assert [i.status for i in budget_pending] == ["paused"]
        assert [i.status_reason for i in budget_pending] == ["budget_exhausted"]
        assert b2.item.id in budget.transitioned_item_ids
        assert budget.effective_status_reason == "budget_exhausted"

        # 预算完毕后仍活动的 run 收口后不会自动启动 paused 队列。
        assert await repo.get_active_run(db, "u1", "n1", "tab-budget") is None

        # 重启：全部待处理（含原 paused）→ held_after_restart/app_restart；
        # 另建一个活跃 run 验证 interrupted。
        h1 = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab-restart-run",
            request_id="restart-run",
            now=_t(12),
        )
        h2 = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab-restart-run",
            request_id="restart-run-2",
            now=_t(13),
        )
        assert h1.run is not None
        restarted = await queue.hold_queues_for_restart(db, user_id="u1", now=_t(14))
        await db.commit()
        assert h1.run.id in restarted.cancelled_run_ids
        refreshed = await repo.get_run(db, h1.run.id)
        assert refreshed.status == "interrupted"
        assert refreshed.status_reason == "app_restart"
        # 原 paused 的 tab/tab-fail/tab-budget 全部 held_after_restart。
        for thread_key in ("tab", "tab-fail", "tab-budget", "tab-restart-run"):
            items = await _pending(db, thread=thread_key)
            assert items, thread_key
            assert {i.status for i in items} == {"held_after_restart"}, thread_key
            assert {i.status_reason for i in items} == {"app_restart"}, thread_key
            summary = await repo.thread_queue_summary(
                db, user_id="u1", novel_id="n1", thread_key=thread_key
            )
            assert summary.queue_state == "held_after_restart"
            assert summary.queue_reason == "app_restart"
        # held 期间新提交继承 held_after_restart/app_restart。
        after_restart = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            request_id="after-restart",
            payload_json={"prose_text": "重启后提交"},
            auto_schedule=True,
            now=_t(15),
        )
        assert after_restart.item.status == "held_after_restart"
        assert after_restart.item.status_reason == "app_restart"
        assert after_restart.dispatch is None
        assert await repo.get_active_run(db, "u1", "n1", "tab") is None
        assert h2.item.id in restarted.changed_item_ids or h2.item.id in [
            i.id for i in await _pending(db, thread="tab-restart-run")
        ]


def test_queue_state_transitions_stop_failed_budget_restart(tmp_path):
    _run(tmp_path, _pause_matrix2_scenario)


async def _logout_scenario(factory):
    async with factory() as db:
        # 两个线程各一个活跃 run + 待处理项；一个 pending 审批验证收口。
        r_a = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="a",
            request_id="a-run",
            now=_t(1),
        )
        assert r_a.run is not None
        q_a = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="a",
            request_id="a-2",
            payload_json={"prose_text": "登出保留快照"},
            now=_t(2),
        )
        assert q_a.item.status == "queued"
        r_b = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n2",
            thread_key="b",
            request_id="b-run",
            now=_t(3),
        )
        assert r_b.run is not None
        approval = AgentApproval(
            user_id="u1",
            novel_id="n1",
            thread_key="a",
            session_id=r_a.run.session_id,
            message_id="m-approval",
            run_id=r_a.run.id,
            tool_name="update_chapter",
            status="pending",
            origin="runtime",
        )
        db.add(approval)
        await db.flush()
        approval_id = approval.id

        held = await queue.hold_queues_for_logout(
            db, user_id="u1", reason="logout", now=_t(4)
        )
        await db.commit()
        assert set(held.cancelled_run_ids) == {r_a.run.id, r_b.run.id}
        for run_id in (r_a.run.id, r_b.run.id):
            run = await repo.get_run(db, run_id)
            assert run.status == "cancelled"
            assert run.status_reason == "logout"
        a_items = await _pending(db, thread="a")
        assert [i.status for i in a_items] == ["held_after_logout"]
        assert [i.status_reason for i in a_items] == ["logout"]
        assert a_items[0].payload_json != "{}"  # 换号只 held 保留快照，owner 可见
        assert json.loads(a_items[0].payload_json)["prose_text"] == "登出保留快照"
        summary = await repo.thread_queue_summary(
            db, user_id="u1", novel_id="n1", thread_key="a"
        )
        assert summary.queue_state == "held_after_logout"
        assert summary.queue_reason == "logout"
        approval = await db.get(AgentApproval, approval_id)
        assert approval.status == "cancelled"
        assert approval.decided_by == "system"

        # 旧账号数据对其他账号不可见、不可读；新账号有自己的线程/队列。
        assert await repo.get_inbox_item(db, a_items[0].id, user_id="u2") is None
        assert await repo.list_inbox_items(
            db, user_id="u2", novel_id="n1", thread_key="a"
        ) == []
        other = await queue.enqueue_input_for_thread(
            db,
            user_id="u2",
            novel_id="n1",
            thread_key="a",
            request_id="u2-run",
            now=_t(5),
        )
        assert other.run is not None
        assert other.item.session_id != a_items[0].session_id

        # held 期间新提交继承 held_after_logout/logout，不自动开始。
        after_logout = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="a",
            request_id="a-3",
            payload_json={"prose_text": "登出后提交"},
            auto_schedule=True,
            now=_t(6),
        )
        assert after_logout.item.status == "held_after_logout"
        assert after_logout.item.status_reason == "logout"
        assert after_logout.dispatch is None
        assert await repo.get_active_run(db, "u1", "n1", "a") is None

        # 换号 reason 也走 held_after_logout。
        switched = await queue.hold_queues_for_logout(
            db, user_id="u1", reason="account_switch", now=_t(7)
        )
        await db.commit()
        a_items = await _pending(db, thread="a")
        assert {i.status_reason for i in a_items} == {"account_switch"}
        assert {i.status for i in a_items} == {"held_after_logout"}
        summary = await repo.thread_queue_summary(
            db, user_id="u1", novel_id="n1", thread_key="a"
        )
        assert summary.queue_state == "held_after_logout"
        assert summary.queue_reason == "account_switch"
        assert switched.changed_item_ids

        # 账号删除：取消活动 run、清空该账号全部 inbox 及快照（含 terminal）。
        deleting = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n3",
            thread_key="c",
            request_id="delete-run",
            now=_t(8),
        )
        assert deleting.run is not None
        cleared = await queue.clear_queues_for_account(
            db, user_id="u1", include_terminal=True, now=_t(9)
        )
        await db.commit()
        assert deleting.run.id in cleared.cancelled_run_ids
        assert (
            await db.scalar(
                select(func.count())
                .select_from(AgentInbox)
                .where(AgentInbox.user_id == "u1")
            )
        ) == 0
        assert cleared.deleted_inbox_count >= 1
        remaining_scope = list((await db.scalars(select(AgentScopeEvent))).all())
        assert all("登出保留快照" not in e.payload_json for e in remaining_scope)
        # 其它账号数据不受影响。
        assert await repo.get_active_run(db, "u2", "n1", "a") is not None
        # 删除后旧 request_id 不会复活队列项（同账号只能新建，不代表旧队列复活）。
        after_delete = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="a",
            request_id="after-delete",
            now=_t(10),
        )
        assert after_delete.created is True
        assert after_delete.run is not None  # u1 无活动 run、无 fence：新提交正常开始
        await db.commit()


def test_account_logout_switch_restart_and_delete_queue_primitives(tmp_path):
    _run(tmp_path, _logout_scenario)


async def _ordinary_401_is_noop_scenario(factory):
    """普通 401 没有队列迁移入口：只读查询后状态完全不变。"""
    async with factory() as db:
        r = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            request_id="auth-run",
            now=_t(1),
        )
        q = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            request_id="auth-2",
            now=_t(2),
        )
        await db.commit()
        before_runs = await repo.list_runs(db, user_id="u1")
        before_items = await repo.list_inbox_items(
            db, user_id="u1", novel_id="n1", thread_key="tab", include_terminal=True
        )
        before_thread = await repo.get_thread_state(db, "u1", "n1", "tab")
        # 模拟认证失效时客户端可做的只读检查：不调用任何写原语。
        assert (await repo.get_active_run(db, "u1", "n1", "tab")).id == r.run.id
        assert (await repo.get_thread_state(db, "u1", "n1", "tab")).queue_state == "queued"
        assert [i.id for i in await repo.list_inbox_items(
            db, user_id="u1", novel_id="n1", thread_key="tab"
        )] == [q.item.id]
        # 不调用 hold/clear/apply：状态保持不变。
        after_runs = await repo.list_runs(db, user_id="u1")
        after_items = await repo.list_inbox_items(
            db, user_id="u1", novel_id="n1", thread_key="tab", include_terminal=True
        )
        after_thread = await repo.get_thread_state(db, "u1", "n1", "tab")
        assert [x.id for x in after_runs] == [x.id for x in before_runs]
        assert [x.status for x in after_runs] == ["running"]
        assert [x.id for x in after_items] == [x.id for x in before_items]
        assert [x.status for x in after_items] == ["consumed", "queued"]
        assert after_thread == before_thread
        # 代码层面没有 401 → 队列写入口（避免被误用为账号删除）。
        assert not hasattr(queue, "handle_auth_failure")
        assert not hasattr(queue, "on_401")


def test_ordinary_401_does_not_touch_queue_or_run(tmp_path):
    _run(tmp_path, _ordinary_401_is_noop_scenario)


# ── 显式继续：one/all、幂等、活跃 run 拒绝、自动排空 ─────────────────


async def _continue_one_scenario(factory):
    sid = await _seed_session(factory)
    async with factory() as db:
        first = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            session_id=sid,
            request_id="one-run",
            now=_t(1),
        )
        assert first.run is not None
        paused_items = []
        for i in range(3):
            res = await queue.enqueue_input_for_thread(
                db,
                user_id="u1",
                novel_id="n1",
                thread_key="tab",
                session_id=sid,
                request_id=f"one-{i}",
                payload_json={"prose_text": f"逐条正文{i}"},
                now=_t(2 + i),
            )
            paused_items.append(res.item)
        stopped = await queue.apply_run_outcome(
            db, run_id=first.run.id, status="cancelled", status_reason="user_stop", now=_t(10)
        )
        await db.commit()
        assert set(stopped.transitioned_item_ids) == {i.id for i in paused_items}
        summary = await repo.thread_queue_summary(
            db, user_id="u1", novel_id="n1", thread_key="tab"
        )
        assert summary.queue_state == "paused"
        assert summary.paused_count == 3
        assert summary.active_run_id is None

        # 逐条：只释放队首一条，其余保持 paused。
        one = await queue.continue_one(
            db, user_id="u1", novel_id="n1", thread_key="tab", now=_t(11)
        )
        await db.commit()
        assert one.dispatch is not None
        assert one.dispatch.outcome == "dispatched"
        assert one.dispatch.run is not None
        assert one.dispatch.run.inbox_id == paused_items[0].id
        assert one.released_item_ids == (paused_items[0].id,)
        run1_id = one.dispatch.run.id
        items = await _pending(db)
        assert [(i.status, i.status_reason) for i in items] == [
            ("paused", "user_stop"),
            ("paused", "user_stop"),
        ]
        summary = await repo.thread_queue_summary(
            db, user_id="u1", novel_id="n1", thread_key="tab"
        )
        assert summary.queue_state == "paused"
        assert summary.queue_reason == "user_stop"
        assert summary.active_run_id == run1_id
        # 快照仍只在剩余待处理项上，未进事件。
        assert json.loads(items[0].payload_json)["prose_text"] == "逐条正文1"
        assert await _count(db, AgentMessage) == 0

        # 活跃 run 时继续命令被拒绝且不改队列（one/all 都是）。
        with pytest.raises(queue.QueueActiveRunError):
            await queue.continue_one(db, user_id="u1", novel_id="n1", thread_key="tab")
        with pytest.raises(queue.QueueActiveRunError):
            await queue.continue_all(db, user_id="u1", novel_id="n1", thread_key="tab")
        assert [i.id for i in await _pending(db)] == [
            paused_items[1].id,
            paused_items[2].id,
        ]

        # 完成当前 run 不自动下一条（剩余 paused）。
        done1 = await queue.apply_run_outcome(
            db, run_id=run1_id, status="completed", now=_t(12)
        )
        await db.commit()
        assert done1.dispatched_runs == ()
        assert await repo.get_active_run(db, "u1", "n1", "tab") is None
        assert [i.status for i in await _pending(db)] == ["paused", "paused"]

        # 再逐条释放第二条。
        two = await queue.continue_one(
            db, user_id="u1", novel_id="n1", thread_key="tab", now=_t(13)
        )
        await db.commit()
        assert two.dispatch.run.inbox_id == paused_items[1].id
        assert [i.status for i in await _pending(db)] == ["paused"]
        done2 = await queue.apply_run_outcome(
            db, run_id=two.dispatch.run.id, status="completed", now=_t(14)
        )
        assert done2.dispatched_runs == ()
        assert [i.status for i in await _pending(db)] == ["paused"]

        # 最后一条释放后，线程摘要清除暂停状态为 queued/None。
        three = await queue.continue_one(
            db, user_id="u1", novel_id="n1", thread_key="tab", now=_t(15)
        )
        await db.commit()
        assert three.dispatch.run.inbox_id == paused_items[2].id
        assert three.summary.queue_state == "queued"
        assert three.summary.queue_reason is None
        assert await _pending(db) == []
        done3 = await queue.apply_run_outcome(
            db, run_id=three.dispatch.run.id, status="completed", now=_t(16)
        )
        assert done3.dispatched_runs == ()
        final_summary = await repo.thread_queue_summary(
            db, user_id="u1", novel_id="n1", thread_key="tab"
        )
        assert final_summary.queue_state == "queued"
        assert final_summary.queue_reason is None
        assert final_summary.pending_count == 0
        # 没有队列时继续：幂等空结果。
        empty = await queue.continue_one(
            db, user_id="u1", novel_id="n1", thread_key="tab"
        )
        assert empty.released_item_ids == ()
        assert empty.dispatch is None
        assert empty.summary.pending_count == 0


def test_continue_one_releases_only_front_and_keeps_pause(tmp_path):
    _run(tmp_path, _continue_one_scenario)


async def _continue_all_scenario(factory):
    sid = await _seed_session(factory)
    async with factory() as db:
        first = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            session_id=sid,
            request_id="all-run",
            now=_t(1),
        )
        assert first.run is not None
        queued = []
        for i in range(3):
            res = await queue.enqueue_input_for_thread(
                db,
                user_id="u1",
                novel_id="n1",
                thread_key="tab",
                session_id=sid,
                request_id=f"all-{i}",
                now=_t(2 + i),
            )
            queued.append(res.item)
        await queue.apply_run_outcome(
            db, run_id=first.run.id, status="cancelled", status_reason="user_stop", now=_t(10)
        )
        await db.commit()
        assert [i.status for i in await _pending(db)] == ["paused"] * 3

        all_cont = await queue.continue_all(
            db, user_id="u1", novel_id="n1", thread_key="tab", now=_t(11)
        )
        await db.commit()
        assert all_cont.dispatch is not None
        assert all_cont.dispatch.outcome == "dispatched"
        assert all_cont.dispatch.run is not None
        assert all_cont.dispatch.run.inbox_id == queued[0].id
        assert set(all_cont.released_item_ids) == {i.id for i in queued}
        pending = await _pending(db)
        assert [i.status for i in pending] == ["queued", "queued"]
        assert [i.status_reason for i in pending] == ["thread_busy", "thread_busy"]
        summary = await repo.thread_queue_summary(
            db, user_id="u1", novel_id="n1", thread_key="tab"
        )
        assert summary.queue_state == "queued"
        assert summary.queue_reason == "thread_busy"
        # 活跃 run 拒绝重复全部继续。
        with pytest.raises(queue.QueueActiveRunError):
            await queue.continue_all(db, user_id="u1", novel_id="n1", thread_key="tab")
        # 开启后的自动排空：每个 completed 自动按序启动下一条。
        completed_runs = []
        out = await queue.apply_run_outcome(
            db, run_id=all_cont.dispatch.run.id, status="completed", now=_t(12)
        )
        assert len(out.dispatched_runs) == 1
        assert out.dispatched_runs[0].inbox_id == queued[1].id
        completed_runs.append(all_cont.dispatch.run.id)
        out = await queue.apply_run_outcome(
            db, run_id=out.dispatched_runs[0].id, status="completed", now=_t(13)
        )
        assert len(out.dispatched_runs) == 1
        assert out.dispatched_runs[0].inbox_id == queued[2].id
        out = await queue.apply_run_outcome(
            db, run_id=out.dispatched_runs[0].id, status="completed", now=_t(14)
        )
        await db.commit()
        assert out.dispatched_runs == ()
        assert await repo.get_active_run(db, "u1", "n1", "tab") is None
        assert await _pending(db) == []
        final_summary = await repo.thread_queue_summary(
            db, user_id="u1", novel_id="n1", thread_key="tab"
        )
        assert final_summary.queue_state == "queued"
        assert final_summary.queue_reason is None
        assert await _count(db, AgentMessage) == 0


def test_continue_all_converts_and_auto_drains_in_order(tmp_path):
    _run(tmp_path, _continue_all_scenario)


# ── 并发上限（用户 2 / 书 1，含 waiting_approval/cancelling）─────────


async def _concurrency_scenario(factory):
    async with factory() as db:
        a = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="a",
            request_id="a1",
            now=_t(1),
        )
        assert a.run is not None
        b = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="b",
            request_id="b1",
            now=_t(2),
        )
        assert b.run is None
        assert b.item.status == "queued"
        assert b.item.status_reason == "concurrency_wait"
        assert b.summary.queue_state == "queued"
        assert b.summary.queue_reason == "concurrency_wait"
        c = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n2",
            thread_key="c",
            request_id="c1",
            now=_t(3),
        )
        assert c.run is not None  # 跨书可用第二个用户名额
        d = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n3",
            thread_key="d",
            request_id="d1",
            now=_t(4),
        )
        assert d.run is None
        assert d.item.status_reason == "concurrency_wait"
        assert await repo.count_active_runs(db, user_id="u1") == 2
        assert await repo.count_active_runs(db, user_id="u1", novel_id="n1") == 1
        # waiting_approval / cancelling 仍占活跃名额。
        await repo.update_run_status(
            db, a.run.id, status="waiting_approval", expected_status="running"
        )
        await repo.update_run_status(
            db, c.run.id, status="cancelling", expected_status="running"
        )
        assert await repo.concurrency_stats(db, user_id="u1", novel_id="n1") == (
            repo.ConcurrencyStats(user_active_runs=2, book_active_runs=1)
        )
        e = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n4",
            thread_key="e",
            request_id="e1",
            now=_t(5),
        )
        assert e.run is None and e.item.status_reason == "concurrency_wait"

        # 完成 a（waiting_approval→completed），自动选全局最早等待的 b（同书名额已空）。
        out = await queue.apply_run_outcome(
            db, run_id=a.run.id, status="completed", now=_t(10)
        )
        await db.commit()
        assert out.already_terminal is False
        assert len(out.dispatched_runs) == 1
        assert out.dispatched_runs[0].thread_key == "b"
        assert out.dispatched_runs[0].novel_id == "n1"
        # 用户名额仍满：b、c；d/e 还等。
        assert await repo.count_active_runs(db, user_id="u1") == 2
        pending_d = (await _pending(db, novel="n3", thread="d"))[0]
        pending_e = (await _pending(db, novel="n4", thread="e"))[0]
        assert pending_d.status == "queued"
        assert pending_d.status_reason == "concurrency_wait"
        assert pending_e.status_reason == "concurrency_wait"

        # 完成 c（cancelling→completed）：释放跨书名额，自动选下一个最早等待 d。
        c_run = await repo.get_run(db, c.run.id)
        out2 = await queue.apply_run_outcome(
            db, run_id=c_run.id, status="completed", now=_t(11)
        )
        await db.commit()
        assert len(out2.dispatched_runs) == 1
        assert out2.dispatched_runs[0].thread_key == "d"
        assert out2.dispatched_runs[0].novel_id == "n3"
        # e 仍等用户名额。
        e_item = (await _pending(db, novel="n4", thread="e"))[0]
        assert e_item.status_reason == "concurrency_wait"

        # 产品配置覆盖：用户 3 / 书 2 时可有第三个跨书 run / 同书第二线程。
        override = RuntimeLimits(
            max_active_runs_per_user=3, max_active_runs_per_book=2
        )
        f = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n5",
            thread_key="f",
            request_id="f1",
            limits=override,
            now=_t(12),
        )
        assert f.run is not None  # 当前活跃 b、d 两个 + f =3
        assert f.summary.queue_state == "queued"
        # 同书 n1 第二个线程 b2：override 书 2，用户 3 已满 → 仍 concurrency_wait。
        b2 = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="b2",
            request_id="b2",
            limits=override,
            now=_t(13),
        )
        assert b2.run is None and b2.item.status_reason == "concurrency_wait"
        await db.commit()


def test_concurrency_per_user_per_book_wait_auto_dispatch_and_override(tmp_path):
    _run(tmp_path, _concurrency_scenario)


# ── 调度校验：队首、generation、失效会话清理 ────────────────────────


async def _dispatch_validation_scenario(factory):
    s = await _seed_session(factory, thread="order")
    bad_session = await _seed_session(factory, novel="n3", thread="invalid")
    async with factory() as db:
        # 无活跃 run 时，只有队首 queued 被调度。
        one = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="order",
            session_id=s,
            request_id="order-1",
            auto_schedule=False,
            now=_t(1),
        )
        two = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="order",
            session_id=s,
            request_id="order-2",
            auto_schedule=False,
            now=_t(2),
        )
        first_dispatch = await queue.schedule_next_for_thread(
            db, user_id="u1", novel_id="n1", thread_key="order", now=_t(3)
        )
        assert first_dispatch.outcome == "dispatched"
        assert first_dispatch.run.inbox_id == one.item.id
        blocked = await queue.schedule_next_for_thread(
            db, user_id="u1", novel_id="n1", thread_key="order", now=_t(4)
        )
        assert blocked.outcome == "blocked_active_run"
        assert blocked.run is None
        assert await _count(db, AgentRun) == 1

        # 运行完成后队列仍有 queued 项时自动调度下一条（同线程）。
        completed = await queue.apply_run_outcome(
            db, run_id=first_dispatch.run.id, status="completed", now=_t(5)
        )
        assert len(completed.dispatched_runs) == 1
        assert completed.dispatched_runs[0].inbox_id == two.item.id

        # stale generation：不建 run、不改 item 状态。
        st = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n2",
            thread_key="stale",
            request_id="stale-1",
            auto_schedule=False,
            now=_t(6),
        )
        await repo.update_inbox_item(
            db, st.item.id, maintenance_generation=99, now=_t(7)
        )
        stale = await queue.schedule_next_for_thread(
            db, user_id="u1", novel_id="n2", thread_key="stale", now=_t(8)
        )
        assert stale.outcome == "stale_generation"
        assert stale.run is None
        refreshed = await repo.get_inbox_item(db, st.item.id)
        assert refreshed.status == "queued"
        assert refreshed.maintenance_generation == 99
        await repo.update_inbox_item(
            db, st.item.id, maintenance_generation=0, now=_t(9)
        )
        ok = await queue.schedule_next_for_thread(
            db, user_id="u1", novel_id="n2", thread_key="stale", now=_t(10)
        )
        assert ok.outcome == "dispatched"
        # 清理两个活跃 run，释放用户并发名额后再验证失效会话清理。
        await queue.apply_run_outcome(
            db, run_id=completed.dispatched_runs[0].id, status="completed", now=_t(10)
        )
        await queue.apply_run_outcome(
            db, run_id=ok.run.id, status="completed", now=_t(10)
        )
        assert await repo.count_active_runs(db, user_id="u1") == 0

        # 失效会话的队首项被清除并写事件，随后有效项可调度。
        bad = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n3",
            thread_key="invalid",
            session_id=bad_session,
            request_id="invalid-1",
            payload_json={"prose_text": "失效会话正文"},
            auto_schedule=False,
            now=_t(11),
        )
        await repo.mark_session_cleared(db, bad_session, user_id="u1", now=_t(12))
        good = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n3",
            thread_key="invalid",
            request_id="invalid-2",
            auto_schedule=False,
            now=_t(13),
        )
        # 旧会话清空后 create_session(make_current=True) 建新会话承接新项。
        assert good.item.session_id != bad_session
        dispatched = await queue.schedule_next_for_thread(
            db, user_id="u1", novel_id="n3", thread_key="invalid", now=_t(14)
        )
        await db.commit()
        assert dispatched.outcome == "dispatched"
        assert dispatched.purged_item_ids == (bad.item.id,)
        assert dispatched.run.inbox_id == good.item.id
        purged = await repo.get_inbox_item(db, bad.item.id)
        assert purged.status == "removed"
        assert purged.payload_json == "{}"


def test_dispatch_head_order_generation_and_invalid_session_cleanup(tmp_path):
    _run(tmp_path, _dispatch_validation_scenario)


async def _concurrent_dispatch_scenario(factory):
    async with factory() as db:
        item = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            request_id="race-1",
            auto_schedule=False,
            now=_t(1),
        )
        await db.commit()
        item_id = item.item.id

    async def _attempt():
        async with factory() as db:
            try:
                res = await queue.schedule_next_for_thread(
                    db, user_id="u1", novel_id="n1", thread_key="tab"
                )
                await db.commit()
                return ("result", res.outcome, res.run.id if res.run else None)
            except Exception as exc:  # noqa: BLE001 - 记录竞争失败类别
                await db.rollback()
                return ("error", type(exc).__name__, str(exc))

    results = await asyncio.gather(_attempt(), _attempt())
    kinds = [r[0] for r in results]
    assert "result" in kinds
    outcomes = [r[1] for r in results if r[0] == "result"]
    assert outcomes.count("dispatched") == 1
    assert all(
        (
            r[0] == "result"
            and r[1]
            in (
                "dispatched",
                "blocked_active_run",
                "conflict",
                "empty",
                "concurrency_wait",
            )
        )
        or r[0] == "error"
        for r in results
    ), results
    async with factory() as db:
        runs = await repo.list_runs(db, user_id="u1", novel_id="n1", thread_key="tab")
        assert len(runs) == 1
        assert runs[0].inbox_id == item_id
        inbox = await repo.get_inbox_item(db, item_id)
        assert inbox.status == "consumed"
        assert inbox.run_id == runs[0].id


def test_concurrent_dispatch_only_creates_one_run(tmp_path):
    _run(tmp_path, _concurrent_dispatch_scenario)


# ── 摘要 / scope 事件 / prose 生命周期 ──────────────────────────────


async def _summary_events_scenario(factory):
    sid = await _seed_session(factory)
    async with factory() as db:
        enq = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            session_id=sid,
            request_id="ev-1",
            payload_json={"prose_text": SECRET},
            auto_schedule=False,
            now=_t(1),
        )
        assert enq.item.status == "queued"
        transition = await queue.transition_thread_queue_state(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            to_status="paused",
            to_reason="user_stop",
            now=_t(2),
        )
        assert transition.summary.queue_state == "paused"
        assert transition.summary.queue_reason == "user_stop"
        page = await repo.read_scope_events(
            db, scope_type="thread", scope_id=repo.thread_scope_id("n1", "tab")
        )
        seqs = [e.scope_seq for e in page.events]
        assert seqs == list(range(1, len(seqs) + 1))
        state_events = [
            e for e in page.events if e.type == "thread.queue_state_changed"
        ]
        item_events = [e for e in page.events if e.type == "thread.queue_changed"]
        assert state_events and item_events
        payload = json.loads(state_events[-1].payload_json)
        assert payload["queue_state"] == "paused"
        assert payload["queue_reason"] == "user_stop"
        assert payload["pending_count"] == 1
        assert payload["queue_limit"] == 10
        assert payload["user_limit"] == 2
        assert payload["book_limit"] == 1
        for ev in page.events:
            assert SECRET not in ev.payload_json
            assert "prose_text" not in ev.payload_json
        # 幂等 sync：状态/原因未变时不追加 scope 状态事件。
        before = await repo.latest_scope_version(
            db, "thread", repo.thread_scope_id("n1", "tab")
        )
        await queue.sync_thread_queue_state(
            db, user_id="u1", novel_id="n1", thread_key="tab", now=_t(3)
        )
        after = await repo.latest_scope_version(
            db, "thread", repo.thread_scope_id("n1", "tab")
        )
        assert after == before
        # 摘要持久在 agent_threads。
        thread_state = await repo.get_thread_state(db, "u1", "n1", "tab")
        assert thread_state.queue_state == "paused"
        assert thread_state.queue_reason == "user_stop"
        # 再次入队继承 paused，摘要不再变化；再 continue_all 清除暂停。
        inherited = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            session_id=sid,
            request_id="ev-2",
            auto_schedule=True,
            now=_t(4),
        )
        assert inherited.item.status == "paused"
        assert inherited.item.status_reason == "user_stop"
        all_cont = await queue.continue_all(
            db, user_id="u1", novel_id="n1", thread_key="tab", now=_t(5)
        )
        assert all_cont.summary.queue_state == "queued"
        assert all_cont.dispatch is not None
        assert all_cont.dispatch.run is not None
        final_state = await repo.get_thread_state(db, "u1", "n1", "tab")
        assert final_state.queue_state == "queued"
        # 两条都恢复 queued，第一条启动后另一条等待该活跃 run。
        assert final_state.queue_reason == "thread_busy"
        await db.commit()


def test_queue_summary_and_scope_events_synced_idempotently(tmp_path):
    _run(tmp_path, _summary_events_scenario)


async def _prose_lifecycle_scenario(factory):
    clear_session_id = await _seed_session(factory, thread="tab-clear")
    async with factory() as db:
        item = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            request_id="prose-1",
            payload_json={"prose_text": SECRET, "page": "write"},
            auto_schedule=False,
            now=_t(1),
        )
        assert item.item.status == "queued"
        edited = await queue.edit_inbox_item(
            db,
            inbox_id=item.item.id,
            user_id="u1",
            payload_json={"prose_text": "编辑后的正文", "page": "write"},
            now=_t(2),
        )
        assert edited.changed is True
        assert edited.item.status == "queued"
        assert edited.item.position == item.item.position
        assert json.loads(edited.item.payload_json)["prose_text"] == "编辑后的正文"
        assert edited.summary.pending_count == 1
        # 编辑事件不泄漏正文。
        page = await repo.read_scope_events(
            db, scope_type="thread", scope_id=repo.thread_scope_id("n1", "tab")
        )
        assert all("编辑后的正文" not in e.payload_json for e in page.events)
        assert all(SECRET not in e.payload_json for e in page.events)
        # 其它账号不能编辑/移除/读取。
        with pytest.raises(repo.AgentNotFoundError):
            await queue.edit_inbox_item(
                db, inbox_id=item.item.id, user_id="u2", payload_json={"x": 1}
            )
        with pytest.raises(repo.AgentNotFoundError):
            await queue.remove_inbox_item(db, inbox_id=item.item.id, user_id="u2")

        removed = await queue.remove_inbox_item(
            db, inbox_id=item.item.id, user_id="u1", now=_t(3)
        )
        assert removed.changed is True
        assert removed.item.status == "removed"
        assert removed.item.payload_json == "{}"
        assert removed.summary.pending_count == 0
        assert removed.summary.queue_state == "queued"
        assert removed.summary.queue_reason is None
        # 幂等移除；已移除项不能编辑；移除释放名额。
        again = await queue.remove_inbox_item(
            db, inbox_id=item.item.id, user_id="u1", now=_t(4)
        )
        assert again.changed is False
        with pytest.raises(queue.QueueItemStateError):
            await queue.edit_inbox_item(
                db, inbox_id=item.item.id, user_id="u1", payload_json={"x": 1}
            )

        # 登录态 hold 保留快照仅供 owner；账号清理清除全部待处理+终态。
        held_item = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab-hold",
            request_id="prose-2",
            payload_json={"prose_text": "登出也要保留的正文"},
            auto_schedule=False,
            now=_t(5),
        )
        held = await queue.hold_queues_for_logout(
            db, user_id="u1", reason="logout", now=_t(6)
        )
        assert held_item.item.id in held.changed_item_ids
        owner_item = await repo.get_inbox_item(db, held_item.item.id, user_id="u1")
        assert owner_item.status == "held_after_logout"
        assert "登出也要保留的正文" in owner_item.payload_json
        assert await repo.get_inbox_item(db, held_item.item.id, user_id="u2") is None

        # 归档会话清空（repository 会话范围清理）会删除归属队列项与快照。
        clear_item = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab-clear",
            session_id=clear_session_id,
            request_id="prose-clear",
            payload_json={"prose_text": "归档清空正文"},
            auto_schedule=False,
            now=_t(7),
        )
        assert "归档清空正文" in clear_item.item.payload_json
        await repo.mark_session_cleared(db, clear_session_id, user_id="u1")
        await repo.delete_session_contents(db, clear_session_id, user_id="u1")
        assert await repo.get_inbox_item(db, clear_item.item.id) is None
        await db.commit()

        # 账号删除清队列（含所有 held 与 prose 快照、terminal 行）。
        cleared = await queue.clear_queues_for_account(
            db, user_id="u1", include_terminal=True, now=_t(8)
        )
        await db.commit()
        assert await _count(db, AgentInbox) == 0
        assert cleared.deleted_inbox_count >= 1
        events = list((await db.scalars(select(AgentScopeEvent))).all())
        assert all("登出也要保留的正文" not in e.payload_json for e in events)
        assert all("归档清空正文" not in e.payload_json for e in events)


def test_prose_text_lifecycle_edit_remove_session_clear_and_account_clear(tmp_path):
    _run(tmp_path, _prose_lifecycle_scenario)


async def _concurrent_continue_scenario(factory):
    sid = await _seed_session(factory, thread="tab")
    async with factory() as db:
        first = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            session_id=sid,
            request_id="cc-run",
            now=_t(1),
        )
        assert first.run is not None
        for i in range(2):
            await queue.enqueue_input_for_thread(
                db,
                user_id="u1",
                novel_id="n1",
                thread_key="tab",
                session_id=sid,
                request_id=f"cc-{i}",
                now=_t(2 + i),
            )
        await queue.apply_run_outcome(
            db, run_id=first.run.id, status="cancelled", status_reason="user_stop", now=_t(5)
        )
        await db.commit()

    async def _attempt():
        async with factory() as db:
            try:
                res = await queue.continue_one(
                    db, user_id="u1", novel_id="n1", thread_key="tab", now=_t(6)
                )
                await db.commit()
                return (
                    "ok",
                    res.dispatch.run.id if res.dispatch and res.dispatch.run else None,
                )
            except queue.QueueActiveRunError:
                await db.rollback()
                return ("active_run", None)
            except queue.QueueServiceError as exc:
                await db.rollback()
                return ("conflict", str(exc))
            except Exception as exc:  # noqa: BLE001 - 记录竞争失败类别
                await db.rollback()
                return ("error", type(exc).__name__)

    results = await asyncio.gather(_attempt(), _attempt())
    started = [r[1] for r in results if r[0] == "ok" and r[1]]
    assert len(started) == 1, results
    async with factory() as db:
        runs = await repo.list_runs(db, user_id="u1", novel_id="n1", thread_key="tab")
        active = [
            r for r in runs if r.status in ("running", "waiting_approval", "cancelling")
        ]
        assert len(active) == 1
        assert active[0].id == started[0]
        consumed_items = await repo.list_inbox_items(
            db, user_id="u1", novel_id="n1", thread_key="tab", statuses="consumed"
        )
        # 初始 run 的 inbox 项 + 这次 continue_one 释放的一项。
        assert len(consumed_items) == 2
        assert [i.run_id for i in consumed_items].count(started[0]) == 1
        # 两条中只释放了一条到活跃 run，另一条保持 paused；不会重复启动。
        paused_items = await repo.list_inbox_items(
            db, user_id="u1", novel_id="n1", thread_key="tab", statuses="paused"
        )
        assert len(paused_items) == 1


def test_concurrent_continue_one_starts_exactly_one_item(tmp_path):
    _run(tmp_path, _concurrent_continue_scenario)


async def _concurrent_queue_full_scenario(factory):
    async with factory() as db:
        # 先建线程/会话并填到上限前一条。
        for i in range(9):
            await queue.enqueue_input_for_thread(
                db,
                user_id="u1",
                novel_id="n1",
                thread_key="tab",
                request_id=f"cq-{i}",
                auto_schedule=False,
                now=_t(i),
            )
        await db.commit()

    async def _attempt(index: int):
        async with factory() as db:
            try:
                res = await queue.enqueue_input_for_thread(
                    db,
                    user_id="u1",
                    novel_id="n1",
                    thread_key="tab",
                    request_id=f"cq-race-{index}",
                    auto_schedule=False,
                    now=_t(20 + index),
                )
                await db.commit()
                return ("ok", res.item.id)
            except queue.QueueLimitExceededError as exc:
                await db.rollback()
                assert exc.queue_limit == 10
                return ("full", exc.queue_limit)
            except Exception as exc:  # noqa: BLE001 - 并发断言要看到具体异常
                await db.rollback()
                return ("error", f"{type(exc).__name__}: {exc}")

    results = await asyncio.gather(_attempt(0), _attempt(1))
    assert sorted(r[0] for r in results) == ["full", "ok"], results
    async with factory() as db:
        assert await repo.queue_depth(
            db, user_id="u1", novel_id="n1", thread_key="tab"
        ) == 10
        assert await _count(db, AgentInbox) == 10
        assert await _count(db, AgentRun) == 0


def test_concurrent_enqueue_at_limit_rejects_one_with_queue_full(tmp_path):
    _run(tmp_path, _concurrent_queue_full_scenario)


# ── 同线程不同 session：线程级唯一，不并行 ──────────────────────────


async def _same_thread_other_session_scenario(factory):
    async with factory() as db:
        s1 = await repo.create_session(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            make_current=True,
            now=_t(0),
        )
        first = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            request_id="same-thread-s1",
            now=_t(1),
        )
        assert first.run is not None
        assert first.run.session_id == s1.id
        # 模拟线程切到另一个 session（历史/归档留着）：线程级唯一必须仍然生效。
        s2 = await repo.create_session(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            make_current=True,
            now=_t(2),
        )
        await db.commit()

    async with factory() as db:
        second = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            request_id="same-thread-s2",
            now=_t(3),
        )
        await db.commit()
        assert second.item.session_id == s2.id
        assert second.run is None
        assert second.item.status == "queued"
        assert second.item.status_reason == "thread_busy"
        assert second.summary.queue_state == "queued"
        assert second.summary.queue_reason == "thread_busy"
        assert await repo.count_active_runs(
            db, user_id="u1", novel_id="n1"
        ) == 1
        assert await _count(db, AgentRun) == 1

    # 历史 session 只读：不能向非当前会话提交第二条 chat。
    async with factory() as db:
        with pytest.raises(repo.SessionUnavailableError):
            await queue.enqueue_input_for_thread(
                db,
                user_id="u1",
                novel_id="n1",
                thread_key="tab",
                session_id=s1.id,
                request_id="same-thread-old",
                auto_schedule=False,
                now=_t(4),
            )
        await db.rollback()

    # 当前 run 完成：自动调度第二条，且它属于 s2；不存在并行双 run。
    async with factory() as db:
        outcome = await queue.apply_run_outcome(
            db, run_id=first.run.id, status="completed", now=_t(10)
        )
        await db.commit()
        assert outcome.already_terminal is False
        assert len(outcome.dispatched_runs) == 1
        follow = outcome.dispatched_runs[0]
        assert follow.session_id == s2.id
        assert follow.inbox_id == second.item.id
        assert await repo.count_active_runs(
            db, user_id="u1", novel_id="n1"
        ) == 1


def test_same_thread_second_session_chat_queues_not_parallel(tmp_path):
    _run(tmp_path, _same_thread_other_session_scenario)
