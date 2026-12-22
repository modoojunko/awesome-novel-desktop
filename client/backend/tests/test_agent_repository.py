"""c-agent-runtime-sqlite 1.3: agent repository 测试。

每组用例在自己的临时文件 SQLite 上建全量 ``Base.metadata``，用独立 async
engine 验证事务/并发/游标语义，不依赖全局测试库状态也不改旧 assistant 存储。

并发 seq 用多个 ``AsyncSession``/连接同时写同一 session：INSERT ... SELECT 的
原子分配 + 唯一约束兜底必须是唯一真源，调用方没有预先 SELECT max。
"""

import asyncio
import json
from datetime import UTC, datetime

import pytest
from sqlalchemy import delete, event
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import models  # noqa: F401 —— 注册 Base.metadata 全部表
from assistant import agent_repository as repo
from db import Base
from models.agent_runtime import (
    AgentEvent,
    AgentMaintenanceFence,
    AgentScopeEvent,
)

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


def _run(tmp_path, scenario):
    path = tmp_path / "agent_repo.db"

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


async def _seed_session(
    factory, *, user="u1", novel="n1", thread="tab", make_current=True
) -> str:
    async with factory() as db:
        row = await repo.create_session(
            db,
            user_id=user,
            novel_id=novel,
            thread_key=thread,
            make_current=make_current,
        )
        await db.commit()
        return row.id


def _utcnow():
    return datetime.now(UTC).replace(tzinfo=None)


# ── 线程当前会话 / CAS ──────────────────────────────────────────────


async def _thread_session_scenario(factory):
    async with factory() as db:
        thread = await repo.get_or_create_thread(db, "u1", "n1", "tab")
        await db.commit()
        assert thread.current_session_id is None
        assert await repo.resolve_current_session(db, "u1", "n1", "tab") is None

        first = await repo.create_session(db, user_id="u1", novel_id="n1", thread_key="tab")
        await db.commit()
        # 新建会话不自动改指针（必须显式 make_current/switch）
        assert (await repo.get_thread(db, "u1", "n1", "tab")).current_session_id is None
        assert await repo.resolve_current_session(db, "u1", "n1", "tab") is None

        switched = await repo.switch_current_session(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            session_id=first.id,
            expected_current_session_id=None,
        )
        await db.commit()
        assert switched.id == first.id
        assert (await repo.resolve_current_session(db, "u1", "n1", "tab")).id == first.id

        second = await repo.create_session(
            db, user_id="u1", novel_id="n1", thread_key="tab", make_current=True
        )
        await db.commit()
        assert (await repo.get_thread(db, "u1", "n1", "tab")).current_session_id == second.id
        assert (await repo.get_session(db, first.id)).archived_at is not None
        assert (await repo.get_session(db, second.id)).archived_at is None
        assert (await repo.resolve_current_session(db, "u1", "n1", "tab")).id == second.id

        listed = await repo.list_sessions(db, user_id="u1", novel_id="n1", thread_key="tab")
        assert [row.id for row in listed] == [second.id, first.id]
        archived = await repo.list_sessions(
            db, user_id="u1", novel_id="n1", thread_key="tab", archived_only=True
        )
        assert [row.id for row in archived] == [first.id]

        # 陈旧 expected CAS 必须拒绝且不改指针
        with pytest.raises(repo.CurrentSessionConflictError):
            await repo.switch_current_session(
                db,
                user_id="u1",
                novel_id="n1",
                thread_key="tab",
                session_id=first.id,
                expected_current_session_id="stale-session-id",
            )
        await db.commit()
        assert (await repo.get_thread(db, "u1", "n1", "tab")).current_session_id == second.id

        # 显式切回历史会话：只改指针；未变指针的陈旧 CAS 也要失败
        back = await repo.switch_current_session(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            session_id=first.id,
            expected_current_session_id=second.id,
        )
        await db.commit()
        assert back.id == first.id
        assert back.archived_at is None
        assert (await repo.get_session(db, second.id)).archived_at is not None
        with pytest.raises(repo.CurrentSessionConflictError):
            await repo.switch_current_session(
                db,
                user_id="u1",
                novel_id="n1",
                thread_key="tab",
                session_id=second.id,
                expected_current_session_id=second.id,
            )

        # 已是当前会话且 expected 匹配 → 幂等
        same = await repo.switch_current_session(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            session_id=first.id,
            expected_current_session_id=first.id,
        )
        assert same.id == first.id

        # 跨线程 / 跨用户 / 已清空会话都不能切
        foreign = await repo.create_session(
            db, user_id="u1", novel_id="n1", thread_key="tab2", make_current=True
        )
        with pytest.raises(repo.SessionUnavailableError):
            await repo.switch_current_session(
                db,
                user_id="u1",
                novel_id="n1",
                thread_key="tab",
                session_id=foreign.id,
            )
        assert await repo.get_session(db, foreign.id, user_id="u2") is None
        u2_session = await repo.create_session(
            db, user_id="u2", novel_id="n1", thread_key="tab", make_current=True
        )
        with pytest.raises(repo.SessionUnavailableError):
            await repo.switch_current_session(
                db,
                user_id="u1",
                novel_id="n1",
                thread_key="tab",
                session_id=u2_session.id,
            )

        third = await repo.create_session(db, user_id="u1", novel_id="n1", thread_key="tab")
        await repo.mark_session_cleared(db, third.id, user_id="u1")
        await db.commit()
        with pytest.raises(repo.SessionUnavailableError):
            await repo.switch_current_session(
                db,
                user_id="u1",
                novel_id="n1",
                thread_key="tab",
                session_id=third.id,
                expected_current_session_id=first.id,
            )

        # 墓碑：当前会话被清空后解析返回 None（不回退到其它历史会话）
        await repo.mark_session_cleared(db, first.id, user_id="u1")
        await db.commit()
        assert await repo.resolve_current_session(db, "u1", "n1", "tab") is None
        visible = await repo.list_sessions(db, user_id="u1", novel_id="n1", thread_key="tab")
        assert first.id not in [row.id for row in visible]
        visible_all = await repo.list_sessions(
            db, user_id="u1", novel_id="n1", thread_key="tab", include_cleared=True
        )
        assert first.id in [row.id for row in visible_all]
        assert await repo.mark_session_cleared(db, "no-such-session") is False


def test_thread_current_session_explicit_switch_and_cas(tmp_path):
    _run(tmp_path, _thread_session_scenario)


# ── 线程 state / effort ─────────────────────────────────────────────


async def _thread_state_scenario(factory):
    async with factory() as db:
        state = await repo.set_thread_state(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            model_override="provider/model-a",
            thinking_override="high",
        )
        await db.commit()
        assert state.model_override == "provider/model-a"
        assert state.thinking_override == "high"
        assert (await repo.get_thread_state(db, "u1", "n1", "tab")).thinking_override == "high"

        await repo.set_thread_state(
            db, user_id="u1", novel_id="n1", thread_key="tab", model_override="model-b"
        )
        await db.commit()
        after = await repo.get_thread_state(db, "u1", "n1", "tab")
        assert after.model_override == "model-b"
        assert after.thinking_override == "high"  # 未传的保持

        await repo.set_thread_state(
            db, user_id="u1", novel_id="n1", thread_key="tab", thinking_override=None
        )
        await db.commit()
        assert (await repo.get_thread_state(db, "u1", "n1", "tab")).thinking_override is None

        await repo.set_thread_state(
            db, user_id="u1", novel_id="n1", thread_key="tab", model_override=None
        )
        await db.commit()
        cleared = await repo.get_thread_state(db, "u1", "n1", "tab")
        assert cleared.model_override is None

        # 线程身份 (user, novel, thread_key) 隔离；未创建线程返回 None
        await repo.set_thread_state(
            db, user_id="u2", novel_id="n1", thread_key="tab", model_override="other"
        )
        await db.commit()
        assert (await repo.get_thread_state(db, "u1", "n1", "tab")).model_override is None
        assert (await repo.get_thread_state(db, "u1", "n1", "absent")) is None
        assert (
            await repo.get_thread_state(db, "u1", "n1", "tab")
        ).model_override is None

        with pytest.raises(ValueError):
            await repo.set_thread_state(
                db, user_id="u1", novel_id="n1", thread_key="tab", model_override="x" * 201
            )


def test_thread_state_overrides_and_isolation(tmp_path):
    _run(tmp_path, _thread_state_scenario)


# ── 消息 seq / 分页 ─────────────────────────────────────────────────


async def _message_scenario(factory):
    sid = await _seed_session(factory)
    async with factory() as db:
        for index in range(3):
            msg = await repo.append_message(
                db,
                sid,
                role="user",
                content=f"m{index}",
                payload_json={"i": index},
                user_id="u1",
            )
            assert msg.seq == index + 1
            assert msg.created_at is not None
            assert json.loads(msg.payload_json) == {"i": index}
        await db.commit()
        assert await repo.latest_message_seq(db, sid) == 3
        with pytest.raises(repo.SessionUnavailableError):
            await repo.append_message(db, sid, role="user", content="x", user_id="u2")
        with pytest.raises(repo.SessionUnavailableError):
            await repo.append_message(db, "missing-session", role="user", content="x")

        first_page = await repo.list_messages(db, sid, after_seq=0, limit=2)
        assert [row.seq for row in first_page.messages] == [1, 2]
        assert first_page.has_more is True
        assert first_page.latest_seq == 3
        assert first_page.next_after_seq == 2

        second_page = await repo.list_messages(db, sid, after_seq=2, limit=2)
        assert [row.seq for row in second_page.messages] == [3]
        assert second_page.has_more is False
        assert second_page.next_after_seq == 3

        tail = await repo.list_messages(db, sid, after_seq=3)
        assert tail.messages == [] and tail.has_more is False
        assert tail.next_after_seq == 3

        assert (await repo.list_messages(db, sid, user_id="u2")).messages == []
        assert await repo.get_message(db, first_page.messages[0].id, user_id="u1") is not None
        assert await repo.get_message(db, first_page.messages[0].id, user_id="u2") is None

    # 并发：多个连接同时为同一会话分配 seq，必须恰好 4..13 无重复无空洞
    async def _append(index):
        async with factory() as db:
            msg = await repo.append_message(
                db, sid, role="assistant", content=f"c{index}", user_id="u1"
            )
            await db.commit()
            return msg.seq

    seqs = await asyncio.gather(*[_append(i) for i in range(10)])
    assert sorted(seqs) == list(range(4, 14))
    async with factory() as db:
        assert await repo.latest_message_seq(db, sid) == 13
        all_page = await repo.list_messages(db, sid, after_seq=0, limit=100)
        assert [row.seq for row in all_page.messages] == list(range(1, 14))


def test_message_seq_concurrency_and_pagination(tmp_path):
    _run(tmp_path, _message_scenario)


# ── 会话事件 dense seq / 游标 ───────────────────────────────────────


async def _event_scenario(factory):
    sid = await _seed_session(factory)
    async with factory() as db:
        for index in range(5):
            event = await repo.append_event(
                db,
                sid,
                event_type=f"e{index}",
                payload_json={"i": index},
                user_id="u1",
            )
            assert event.session_seq == index + 1
            assert isinstance(event.id, int)
            assert event.type == f"e{index}"
        await db.commit()
        assert await repo.latest_event_seq(db, sid) == 5

        page = await repo.read_session_events(db, sid, after_seq=0, limit=2)
        assert [ev.session_seq for ev in page.events] == [1, 2]
        assert page.has_more is True
        assert page.latest_seq == 5
        assert page.next_after_seq == 2
        assert page.snapshot_required is False

        rest = await repo.read_session_events(db, sid, after_seq=2, limit=10)
        assert [ev.session_seq for ev in rest.events] == [3, 4, 5]
        assert rest.has_more is False
        assert rest.next_after_seq == 5
        assert rest.snapshot_required is False

        end = await repo.read_session_events(db, sid, after_seq=5)
        assert end.events == [] and end.snapshot_required is False

        ahead = await repo.read_session_events(db, sid, after_seq=99)
        assert ahead.snapshot_required is True and ahead.events == []

        with pytest.raises(repo.SessionUnavailableError):
            await repo.read_session_events(db, sid, user_id="u2")
        with pytest.raises(repo.SessionUnavailableError):
            await repo.read_session_events(db, "missing-session")
        with pytest.raises(ValueError):
            await repo.read_session_events(db, sid, after_seq=-1)

        # 被物理挖掉一条（非法/损坏场景）时不能静默跳段
        await db.execute(
            delete(AgentEvent).where(
                AgentEvent.session_id == sid, AgentEvent.session_seq == 3
            )
        )
        await db.commit()
        gap = await repo.read_session_events(db, sid, after_seq=2)
        assert gap.snapshot_required is True and gap.events == []

    # 并发：新会话 8 条事件必须恰好 1..8
    sid2 = await _seed_session(factory, thread="tab2")

    async def _append(index):
        async with factory() as db:
            event = await repo.append_event(db, sid2, event_type="x")
            await db.commit()
            return event.session_seq

    seqs = await asyncio.gather(*[_append(i) for i in range(8)])
    assert sorted(seqs) == list(range(1, 9))
    async with factory() as db:
        assert await repo.latest_event_seq(db, sid2) == 8
        full = await repo.read_session_events(db, sid2, after_seq=0, limit=100)
        assert [ev.session_seq for ev in full.events] == list(range(1, 9))
        assert full.snapshot_required is False


def test_event_dense_seq_concurrency_and_cursor(tmp_path):
    _run(tmp_path, _event_scenario)


# ── scope 事件 cursor / 版本 / CAS ───────────────────────────────────


async def _scope_scenario(factory):
    async with factory() as db:
        scope = repo.thread_scope_id("n1", "tab")
        assert scope == "n1:tab"
        for index in range(3):
            event = await repo.append_scope_event(
                db,
                scope_type="thread",
                scope_id=scope,
                event_type=f"t{index}",
                payload_json={"i": index},
            )
            assert event.scope_seq == index + 1
            assert isinstance(event.id, int)
        await db.commit()
        assert await repo.latest_scope_version(db, "thread", scope) == 3
        assert await repo.latest_scope_version(db, "book", "n1") == 0

        book_event = await repo.append_scope_event(
            db, scope_type="book", scope_id="n1", event_type="grants.changed"
        )
        await db.commit()
        assert book_event.scope_seq == 1  # 不同 scope 独立计数

        first = await repo.read_scope_events(
            db, scope_type="thread", scope_id=scope, after_seq=0, limit=1
        )
        assert [ev.scope_seq for ev in first.events] == [1]
        assert first.has_more is True and first.next_after_seq == 1
        assert first.snapshot_required is False

        page = await repo.read_scope_events(
            db, scope_type="thread", scope_id=scope, after_seq=1, limit=10
        )
        assert [ev.scope_seq for ev in page.events] == [2, 3]
        assert page.has_more is False and page.next_after_seq == 3
        assert page.latest_seq == 3 and page.snapshot_required is False

        end = await repo.read_scope_events(
            db, scope_type="thread", scope_id=scope, after_seq=3
        )
        assert end.events == [] and end.snapshot_required is False
        ahead = await repo.read_scope_events(
            db, scope_type="thread", scope_id=scope, after_seq=99
        )
        assert ahead.snapshot_required is True

        # expected_version CAS：成功 + 过期失败（失败不落库）
        cas = await repo.append_scope_event(
            db,
            scope_type="thread",
            scope_id=scope,
            event_type="t3",
            expected_version=3,
        )
        assert cas.scope_seq == 4
        await db.commit()
        with pytest.raises(repo.ScopeVersionConflictError):
            await repo.append_scope_event(
                db,
                scope_type="thread",
                scope_id=scope,
                event_type="bad",
                expected_version=3,
            )
        assert await repo.latest_scope_version(db, "thread", scope) == 4

        # 便捷 helper 写 thread scope
        helper_event = await repo.append_thread_scope_event(
            db, novel_id="n1", thread_key="tab", event_type="thread.queue_changed"
        )
        await db.commit()
        assert helper_event.scope_seq == 5

        # 中间丢一条 → 不连续，返回 snapshot_required
        await db.execute(
            delete(AgentScopeEvent).where(
                AgentScopeEvent.scope_type == "thread",
                AgentScopeEvent.scope_id == scope,
                AgentScopeEvent.scope_seq == 2,
            )
        )
        await db.commit()
        gap = await repo.read_scope_events(
            db, scope_type="thread", scope_id=scope, after_seq=1
        )
        assert gap.snapshot_required is True and gap.events == []

        with pytest.raises(ValueError):
            await repo.append_scope_event(
                db, scope_type="session", scope_id="x", event_type="bad"
            )

    # 并发 scope 追加：新 scope 恰好 1..6
    scope2 = repo.thread_scope_id("n2", "tab")

    async def _append_scope(index):
        async with factory() as db:
            event = await repo.append_scope_event(
                db, scope_type="thread", scope_id=scope2, event_type="q"
            )
            await db.commit()
            return event.scope_seq

    seqs = await asyncio.gather(*[_append_scope(i) for i in range(6)])
    assert sorted(seqs) == list(range(1, 7))


def test_scope_events_cursor_version_cas_and_concurrency(tmp_path):
    _run(tmp_path, _scope_scenario)


# ── 线程活跃 run 唯一 / 队列摘要 / 并发统计 ─────────────────────────


async def _queue_scenario(factory):
    sid = await _seed_session(factory, thread="tab")
    other_sid = await _seed_session(factory, thread="tab", make_current=False)
    third_sid = await _seed_session(factory, thread="tab2")

    async with factory() as db:
        run = await repo.create_run(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            session_id=sid,
            policy_snapshot_json={"tier": "confirm_each"},
            model_snapshot_json={"model": "m1"},
            maintenance_generation=2,
        )
        await db.commit()
        assert run.status == "running"
        assert run.maintenance_generation == 2
        assert json.loads(run.policy_snapshot_json) == {"tier": "confirm_each"}
        assert run.started_at is not None

        # 同线程不同 session（历史会话）不能再开第二个活跃 run
        with pytest.raises(repo.ActiveRunExistsError):
            await repo.create_run(
                db,
                user_id="u1",
                novel_id="n1",
                thread_key="tab",
                session_id=other_sid,
            )
        assert await repo.count_active_runs(db, user_id="u1") == 1
        assert await repo.count_active_runs(db, user_id="u1", novel_id="n1") == 1
        stats = await repo.concurrency_stats(db, user_id="u1", novel_id="n1")
        assert stats.user_active_runs == 1 and stats.book_active_runs == 1
        assert await repo.thread_is_idle(
            db, user_id="u1", novel_id="n1", thread_key="tab"
        ) is False
        assert (await repo.get_active_run(db, "u1", "n1", "tab")).id == run.id

        # 不同线程（同书）各自可有一个活跃 run：唯一约束是线程级不是书级
        run2 = await repo.create_run(
            db, user_id="u1", novel_id="n1", thread_key="tab2", session_id=third_sid
        )
        await db.commit()
        assert await repo.count_active_runs(db, user_id="u1", novel_id="n1") == 2
        assert await repo.count_active_runs(db, user_id="u1") == 2
        assert (await repo.get_active_run(db, "u1", "n1", "tab")).id == run.id
        assert (await repo.get_active_run(db, "u1", "n1", "tab2")).id == run2.id

        # 队列项：四态 + 原因；position 线程内单调
        item1 = await repo.enqueue_inbox_item(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            session_id=sid,
            request_id="r1",
            payload_json={"prose_text": "screen text"},
            status="queued",
            status_reason="thread_busy",
        )
        item2 = await repo.enqueue_inbox_item(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            session_id=sid,
            request_id="r2",
            status="queued",
            status_reason="concurrency_wait",
        )
        item3 = await repo.enqueue_inbox_item(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            session_id=other_sid,
            request_id="r3",
            status="paused",
            status_reason="user_stop",
        )
        item4 = await repo.enqueue_inbox_item(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            session_id=sid,
            request_id="r4",
            status="held_after_restart",
            status_reason="app_restart",
        )
        item5 = await repo.enqueue_inbox_item(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            session_id=sid,
            request_id="r5",
            status="held_after_logout",
            status_reason="logout",
        )
        await db.commit()
        assert [i.position for i in (item1, item2, item3, item4, item5)] == [1, 2, 3, 4, 5]
        assert json.loads(item1.payload_json) == {"prose_text": "screen text"}

        with pytest.raises(repo.InboxRequestConflictError):
            await repo.enqueue_inbox_item(
                db,
                user_id="u1",
                novel_id="n1",
                thread_key="tab",
                session_id=sid,
                request_id="r1",
            )

        with pytest.raises(ValueError):
            await repo.enqueue_inbox_item(
                db,
                user_id="u1",
                novel_id="n1",
                thread_key="tab",
                session_id=sid,
                request_id="bad-state",
                status="paused",
                status_reason=None,
            )
        with pytest.raises(ValueError):
            await repo.enqueue_inbox_item(
                db,
                user_id="u1",
                novel_id="n1",
                thread_key="tab",
                session_id=sid,
                request_id="bad-state2",
                status="bogus",
            )

        ordered = await repo.list_inbox_items(
            db, user_id="u1", novel_id="n1", thread_key="tab"
        )
        assert [i.request_id for i in ordered] == ["r1", "r2", "r3", "r4", "r5"]
        limited = await repo.list_inbox_items(
            db, user_id="u1", novel_id="n1", thread_key="tab", limit=2
        )
        assert [i.position for i in limited] == [1, 2]

        summary = await repo.thread_queue_summary(
            db, user_id="u1", novel_id="n1", thread_key="tab"
        )
        assert summary is not None
        assert summary.queue_state == "queued" and summary.queue_reason is None
        assert summary.pending_count == 5
        assert summary.queued_count == 2
        assert summary.paused_count == 1
        assert summary.held_after_restart_count == 1
        assert summary.held_after_logout_count == 1
        assert summary.active_run_id == run.id
        assert summary.next_position == 6
        assert summary.has_active_run is True and summary.is_idle is False
        assert (
            await repo.queue_depth(db, user_id="u1", novel_id="n1", thread_key="tab")
            == 5
        )

        # 线程队列摘要持久 state/reason + CAS
        updated_thread = await repo.set_thread_queue_summary(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            queue_state="paused",
            queue_reason="user_stop",
            expected_queue_state="queued",
        )
        await db.commit()
        assert updated_thread.queue_state == "paused"
        assert (
            await repo.get_thread_state(db, "u1", "n1", "tab")
        ).queue_reason == "user_stop"
        with pytest.raises(repo.QueueStateConflictError):
            await repo.set_thread_queue_summary(
                db,
                user_id="u1",
                novel_id="n1",
                thread_key="tab",
                queue_state="queued",
                expected_queue_state="queued",
            )
        with pytest.raises(ValueError):
            await repo.set_thread_queue_summary(
                db,
                user_id="u1",
                novel_id="n1",
                thread_key="tab",
                queue_state="paused",
                queue_reason="logout",
            )

        # inbox CAS + 消费清除 payload
        consumed = await repo.update_inbox_item(
            db,
            item1.id,
            expected_status="queued",
            status="consumed",
            status_reason=None,
            run_id=run.id,
            payload_json="{}",
            consumed_at=_utcnow(),
        )
        await db.commit()
        assert consumed.status == "consumed"
        assert consumed.payload_json == "{}"
        assert consumed.consumed_at is not None
        assert consumed.run_id == run.id
        with pytest.raises(repo.InboxStatusConflictError):
            await repo.update_inbox_item(db, item1.id, expected_status="queued", status="removed")
        after_consume = await repo.thread_queue_summary(
            db, user_id="u1", novel_id="n1", thread_key="tab"
        )
        assert after_consume.pending_count == 4 and after_consume.queued_count == 1
        including_terminal = await repo.list_inbox_items(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            include_terminal=True,
        )
        assert len(including_terminal) == 5
        assert including_terminal[0].id == item1.id  # 仍按 position 排序
        assert await repo.get_inbox_by_request_id(db, "r1") is not None
        assert await repo.get_inbox_by_request_id(db, "r1", user_id="u2") is None
        assert await repo.get_inbox_item(db, item1.id, user_id="u2") is None

        # run 终态 CAS：running → completed；之后线程内可再起新 run
        done = await repo.update_run_status(
            db,
            run.id,
            status="completed",
            expected_status="running",
            ended_at=_utcnow(),
            status_reason="completed",
        )
        await db.commit()
        assert done.status == "completed" and done.ended_at is not None
        with pytest.raises(repo.RunStatusConflictError):
            await repo.update_run_status(db, run.id, status="failed", expected_status="running")
        assert await repo.get_active_run(db, "u1", "n1", "tab") is None
        after_done = await repo.thread_queue_summary(
            db, user_id="u1", novel_id="n1", thread_key="tab"
        )
        assert after_done.active_run_id is None
        assert after_done.pending_count == 4

        new_run = await repo.create_run(
            db, user_id="u1", novel_id="n1", thread_key="tab", session_id=other_sid
        )
        await db.commit()
        assert new_run.status == "running"
        assert await repo.count_active_runs(db, user_id="u1", novel_id="n1") == 2
        assert await repo.get_run(db, run.id) is not None
        assert await repo.get_run(db, run.id, user_id="u2") is None

        # 非活跃状态不能 create；未知状态枚举拒绝
        with pytest.raises(ValueError):
            await repo.create_run(
                db,
                user_id="u1",
                novel_id="n1",
                thread_key="tab3",
                session_id=sid,
                status="completed",
            )
        with pytest.raises(ValueError):
            await repo.update_run_status(db, run.id, status="bogus")


def test_thread_active_run_unique_queue_summary_and_stats(tmp_path):
    _run(tmp_path, _queue_scenario)


# ── 维护 generation / inbox-run 字段基本读写 ────────────────────────


async def _generation_scenario(factory):
    sid = await _seed_session(factory)
    async with factory() as db:
        item = await repo.enqueue_inbox_item(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            session_id=sid,
            request_id="gen-r1",
            maintenance_generation=7,
            payload_json={"page": "write"},
        )
        await db.commit()
        inbox = await repo.get_inbox_item(db, item.id, user_id="u1")
        assert inbox.maintenance_generation == 7

        run = await repo.create_run(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            session_id=sid,
            inbox_id=item.id,
            maintenance_generation=7,
            lease_owner="worker-1",
            lease_until=_utcnow(),
        )
        await db.commit()
        assert run.maintenance_generation == 7
        assert run.inbox_id == item.id
        assert run.lease_owner == "worker-1"

        # inbox_id 必须属于同一线程
        with pytest.raises(repo.SessionUnavailableError):
            await repo.create_run(
                db,
                user_id="u1",
                novel_id="n1",
                thread_key="tab",
                session_id=sid,
                inbox_id="no-such-inbox",
            )

        fence = AgentMaintenanceFence(
            scope_type="book",
            scope_id="n1",
            kind="delete_book",
            generation=3,
            status="active",
            owner="test-owner",
        )
        db.add(fence)
        await db.commit()
        assert await repo.latest_maintenance_generation(db, "book", "n1") == 3
        assert await repo.next_maintenance_generation(db, "book", "n1") == 4
        active_fence = await repo.get_active_maintenance_fence(db, "book", "n1")
        assert active_fence is not None and active_fence.id == fence.id
        assert await repo.latest_maintenance_generation(db, "user", "u1") == 0
        assert await repo.get_active_maintenance_fence(db, "user", "u1") is None
        with pytest.raises(ValueError):
            await repo.latest_maintenance_generation(db, "thread", "tab")

        # waiting_approval / cancelling 也计入活跃并发
        waiting = await repo.update_run_status(
            db, run.id, status="waiting_approval", expected_status="running"
        )
        await db.commit()
        assert waiting.status == "waiting_approval"
        assert await repo.count_active_runs(db, user_id="u1") == 1
        cancelling = await repo.update_run_status(
            db, run.id, status="cancelling", expected_status="waiting_approval"
        )
        await db.commit()
        assert cancelling.status == "cancelling"
        assert await repo.count_active_runs(db, user_id="u1") == 1
        assert [r.id for r in await repo.list_runs(db, user_id="u1")] == [run.id]


def test_maintenance_generation_and_inbox_run_helpers(tmp_path):
    _run(tmp_path, _generation_scenario)


# ── agent_commands 幂等基础 ─────────────────────────────────────────


async def _command_scenario(factory):
    async with factory() as db:
        row, created = await repo.claim_command(
            db,
            command_id="cmd-1",
            user_id="u1",
            command_type="submit_input",
            payload_json={"b": 2, "a": 1},
            novel_id="n1",
            thread_key="tab",
            session_id="s1",
        )
        assert created is True
        assert row.result_json is None
        await db.commit()

        # 同 id 同载荷（JSON 键序不同也算同载荷）→ 重放
        replay, created_again = await repo.claim_command(
            db,
            command_id="cmd-1",
            user_id="u1",
            command_type="submit_input",
            payload_json={"a": 1, "b": 2},
            novel_id="n1",
            thread_key="tab",
            session_id="s1",
        )
        assert created_again is False
        assert replay.id == row.id

        # 同 id 不同载荷 / 类型 / 用户 / 作用域 → 冲突，不执行第二个请求
        for kwargs in (
            {"payload_json": {"a": 1, "b": 3}},
            {"command_type": "cancel_run"},
            {"user_id": "u2"},
            {"novel_id": "n2"},
            {"thread_key": "other-tab"},
            {"session_id": "s2"},
        ):
            call = {
                "command_id": "cmd-1",
                "user_id": "u1",
                "command_type": "submit_input",
                "payload_json": {"a": 1, "b": 2},
                "novel_id": "n1",
                "thread_key": "tab",
                "session_id": "s1",
            }
            call.update(kwargs)
            with pytest.raises(repo.CommandConflictError):
                await repo.claim_command(db, **call)

        completed = await repo.complete_command(db, "cmd-1", {"status": "accepted"})
        await db.commit()
        assert json.loads(completed.result_json) == {"status": "accepted"}

        # 已有结果时不被覆盖（重放返回最先落库的原结果）
        same = await repo.complete_command(db, "cmd-1", {"status": "different"})
        assert json.loads(same.result_json) == {"status": "accepted"}
        await db.commit()

        # 一次性保存结果 + 重放返回原结果
        saved = await repo.save_command_result(
            db,
            command_id="cmd-2",
            user_id="u1",
            command_type="approve",
            payload_json={"approval_id": "a1"},
            result_json={"status": "approved"},
        )
        await db.commit()
        assert json.loads(saved.result_json) == {"status": "approved"}
        replayed = await repo.save_command_result(
            db,
            command_id="cmd-2",
            user_id="u1",
            command_type="approve",
            payload_json={"approval_id": "a1"},
            result_json={"status": "denied"},
        )
        assert json.loads(replayed.result_json) == {"status": "approved"}
        with pytest.raises(repo.CommandConflictError):
            await repo.save_command_result(
                db,
                command_id="cmd-2",
                user_id="u1",
                command_type="approve",
                payload_json={"approval_id": "a2"},
                result_json={"status": "denied"},
            )

        assert await repo.get_command(db, "cmd-1") is not None
        assert await repo.get_command(db, "cmd-1", user_id="u2") is None
        assert await repo.get_command(db, "no-such-command") is None
        with pytest.raises(repo.AgentNotFoundError):
            await repo.complete_command(db, "no-such-command")


def test_command_idempotency_payload_conflict(tmp_path):
    _run(tmp_path, _command_scenario)


# ── attempt / request 记录与查询 ────────────────────────────────────


async def _attempt_request_scenario(factory):
    sid = await _seed_session(factory)
    async with factory() as db:
        attempt = await repo.create_attempt(
            db,
            session_id=sid,
            run_id="run-1",
            status="streaming",
            content="hel",
            tokens_in=3,
            user_id="u1",
        )
        await db.flush()
        assert attempt.id and attempt.started_at is not None
        updated = await repo.update_attempt(
            db,
            attempt.id,
            content="hello",
            status="done",
            tokens_out=5,
        )
        assert updated.content == "hello"
        assert updated.status == "done" and updated.tokens_out == 5

        request = await repo.create_request(
            db,
            session_id=sid,
            run_id="run-1",
            attempt_id=attempt.id,
            provider="provider-a",
            model="model-a",
            context_window=32000,
            max_output=4096,
            thinking_json={"effort": "high"},
            tool_manifest_hash="tool-hash",
            system_prompt_hash="prompt-hash",
            prompt_pack_version="v1",
            persona_hash="persona-hash",
            usage_json={"in": 3},
            user_id="u1",
        )
        await db.commit()
        assert request.id and request.created_at is not None
        assert request.context_window == 32000 and request.max_output == 4096
        assert json.loads(request.thinking_json) == {"effort": "high"}
        assert request.tool_manifest_hash == "tool-hash"

        changed = await repo.update_request_usage(
            db, request.id, {"in": 3, "out": 5}
        )
        await db.commit()
        assert json.loads(changed.usage_json)["out"] == 5

        assert [a.id for a in await repo.list_attempts(db, session_id=sid)] == [attempt.id]
        assert [a.id for a in await repo.list_attempts(db, run_id="run-1")] == [attempt.id]
        assert [a.id for a in await repo.list_attempts(db, message_id="none")] == []
        assert [a.id for a in await repo.list_attempts(db, user_id="u1")] == [attempt.id]
        assert [a.id for a in await repo.list_attempts(db, user_id="u2")] == []
        assert [r.id for r in await repo.list_requests(db, attempt_id=attempt.id)] == [
            request.id
        ]
        assert [r.id for r in await repo.list_requests(db, session_id=sid)] == [request.id]
        assert await repo.get_attempt(db, attempt.id, user_id="u1") is not None
        assert await repo.get_attempt(db, attempt.id, user_id="u2") is None
        assert await repo.get_request(db, request.id, user_id="u1") is not None
        assert await repo.get_request(db, request.id, user_id="u2") is None

        with pytest.raises(repo.SessionUnavailableError):
            await repo.create_attempt(db, session_id="missing", run_id="r")
        with pytest.raises(repo.SessionUnavailableError):
            await repo.create_request(db, session_id=sid, user_id="u2")
        with pytest.raises(repo.AgentNotFoundError):
            await repo.update_attempt(db, "missing-attempt", content="x")
        with pytest.raises(repo.AgentNotFoundError):
            await repo.update_request(db, "missing-request", usage_json={})


def test_attempt_and_request_records_queries(tmp_path):
    _run(tmp_path, _attempt_request_scenario)


# ── scope 清理 / 幂等删除基础 ───────────────────────────────────────


async def _cleanup_scenario(factory):
    sid = await _seed_session(factory, thread="tab")
    other_sid = await _seed_session(factory, thread="tab", make_current=False)
    second_thread_sid = await _seed_session(factory, thread="tab2")

    async with factory() as db:
        message = await repo.append_message(db, sid, role="user", content="m1")
        await repo.append_event(db, sid, event_type="message.created")
        await repo.append_message(db, other_sid, role="user", content="other")
        await repo.append_event(db, other_sid, event_type="message.created")
        second_message = await repo.append_message(
            db, second_thread_sid, role="user", content="second"
        )
        inbox = await repo.enqueue_inbox_item(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            session_id=sid,
            request_id="cleanup-r1",
        )
        run = await repo.create_run(
            db, user_id="u1", novel_id="n1", thread_key="tab", session_id=sid
        )
        attempt = await repo.create_attempt(db, session_id=sid, run_id=run.id)
        request = await repo.create_request(db, session_id=sid, run_id=run.id, attempt_id=attempt.id)
        command = await repo.save_command_result(
            db,
            command_id="cleanup-cmd",
            user_id="u1",
            command_type="submit_input",
            payload_json={"session": sid},
            result_json={"ok": True},
            novel_id="n1",
            thread_key="tab",
            session_id=sid,
        )
        await repo.append_thread_scope_event(
            db, novel_id="n1", thread_key="tab", event_type="thread.queue_changed"
        )
        book_event = await repo.append_scope_event(
            db, scope_type="book", scope_id="n1", event_type="grants.changed"
        )
        await repo.append_thread_scope_event(
            db, novel_id="n1", thread_key="tab2", event_type="thread.queue_changed"
        )
        await db.commit()

        counts = await repo.count_scope_rows(db, user_id="u1", novel_id="n1")
        assert counts["agent_threads"] == 2
        assert counts["agent_sessions"] == 3
        assert counts["agent_messages"] == 3
        assert counts["agent_events"] == 2
        assert counts["agent_inbox"] == 1
        assert counts["agent_runs"] == 1
        assert counts["agent_attempts"] == 1
        assert counts["agent_requests"] == 1
        assert counts["agent_commands"] == 1
        # 3 条手工 scope 事件 + 两次 make_current 的 thread.current_session_changed。
        assert counts["agent_scope_events"] == 5
        user_counts = await repo.count_scope_rows(db, user_id="u1")
        assert user_counts["agent_threads"] == 2 and user_counts["agent_messages"] == 3

        deleted = await repo.delete_thread_scope(
            db, user_id="u1", novel_id="n1", thread_key="tab"
        )
        await db.commit()
        assert deleted["agent_messages"] == 2
        assert deleted["agent_events"] == 2
        assert deleted["agent_inbox"] == 1
        assert deleted["agent_runs"] == 1
        assert deleted["agent_attempts"] == 1
        assert deleted["agent_requests"] == 1
        assert deleted["agent_commands"] == 1
        assert deleted["agent_sessions"] == 2
        assert deleted["agent_threads"] == 1

        remaining = await repo.count_scope_rows(db, user_id="u1", novel_id="n1")
        assert remaining["agent_threads"] == 1
        assert remaining["agent_sessions"] == 1
        assert remaining["agent_messages"] == 1
        assert remaining["agent_events"] == 0
        assert remaining["agent_inbox"] == 0
        assert remaining["agent_runs"] == 0
        assert remaining["agent_attempts"] == 0
        assert remaining["agent_requests"] == 0
        assert remaining["agent_commands"] == 0
        assert remaining["agent_scope_events"] == 3  # book + tab2 的 current/queue 事件

        assert await repo.get_session(db, sid) is None
        assert await repo.get_message(db, message.id) is None
        assert await repo.get_inbox_item(db, inbox.id) is None
        assert await repo.get_run(db, run.id) is None
        assert await repo.get_attempt(db, attempt.id) is None
        assert await repo.get_request(db, request.id) is None
        assert await repo.get_command(db, command.id) is None
        assert await repo.latest_event_seq(db, sid) == 0
        assert await repo.get_session(db, second_thread_sid) is not None
        assert (
            await repo.latest_scope_version(db, "book", "n1")
            >= book_event.scope_seq
        )

        again = await repo.delete_thread_scope(
            db, user_id="u1", novel_id="n1", thread_key="tab"
        )
        assert all(value == 0 for value in again.values())

        # 单会话内容清理（不清墓碑/书级数据）+ 幂等
        await repo.append_event(db, second_thread_sid, event_type="x")
        await db.commit()
        cleared_counts = await repo.delete_session_contents(
            db, second_thread_sid, user_id="u1"
        )
        await db.commit()
        assert cleared_counts["agent_messages"] == 1
        assert cleared_counts["agent_events"] == 1
        marked = await repo.mark_session_cleared(db, second_thread_sid, user_id="u1")
        await db.commit()
        assert marked is True
        assert await repo.get_session(db, sid) is None  # 原 tab 会话已被整线程删除
        tombstone = await repo.get_session(db, second_thread_sid)
        assert tombstone is not None and tombstone.cleared_at is not None
        assert await repo.get_message(db, second_message.id) is None
        assert await repo.latest_event_seq(db, second_thread_sid) == 0
        empty = await repo.delete_session_contents(db, second_thread_sid, user_id="u1")
        assert all(value == 0 for value in empty.values())
        assert await repo.delete_session_contents(
            db, "missing-session", user_id="u1"
        ) == {
            "agent_write_effects": 0,
            "agent_messages": 0,
            "agent_attempts": 0,
            "agent_events": 0,
            "agent_requests": 0,
            "agent_context_sources": 0,
            "agent_compactions": 0,
            "agent_artifacts": 0,
            "agent_approvals": 0,
            "agent_interactions": 0,
            "agent_questions": 0,
            "agent_inbox": 0,
            "agent_commands": 0,
            "agent_runs": 0,
        }


def test_scope_cleanup_and_idempotent_deletes(tmp_path):
    _run(tmp_path, _cleanup_scenario)


# ── 已清空会话的事件游标必须 snapshot_required ─────────────────────


async def _cleared_cursor_scenario(factory):
    sid = await _seed_session(factory)
    async with factory() as db:
        await repo.append_event(db, sid, event_type="e1")
        await repo.append_event(db, sid, event_type="e2")
        await db.commit()
        assert await repo.delete_session_contents(db, sid, user_id="u1")
        await repo.mark_session_cleared(db, sid, user_id="u1")
        await db.commit()

    async with factory() as db:
        page = await repo.read_session_events(db, sid, after_seq=1)
        assert page.snapshot_required is True
        assert page.events == []
        fresh = await repo.read_session_events(db, sid, after_seq=0)
        assert fresh.snapshot_required is False and fresh.events == []
        with pytest.raises(repo.SessionUnavailableError):
            await repo.append_event(db, sid, event_type="late")
        with pytest.raises(repo.SessionUnavailableError):
            await repo.append_message(db, sid, role="user", content="late")


def test_cleared_session_event_cursor_requires_snapshot(tmp_path):
    _run(tmp_path, _cleared_cursor_scenario)


# ── 并发幂等占位：同 command_id 只能有一行 ──────────────────────────


async def _command_race_scenario(factory):
    async def _claim(_index):
        async with factory() as db:
            row, created = await repo.claim_command(
                db,
                command_id="race-cmd",
                user_id="u1",
                command_type="submit_input",
                payload_json={"x": 1},
            )
            await db.commit()
            return row.id, created

    results = await asyncio.gather(*[_claim(i) for i in range(4)])
    assert sum(1 for _row_id, created in results if created) == 1
    assert len({row_id for row_id, _created in results}) == 1

    async with factory() as db:
        from sqlalchemy import select

        from models.agent_runtime import AgentCommand

        rows = (
            await db.scalars(
                select(AgentCommand).where(AgentCommand.command_id == "race-cmd")
            )
        ).all()
        assert len(rows) == 1

    # 并发 get_or_create_thread 也只能有一行
    async def _thread(_index):
        async with factory() as db:
            row = await repo.get_or_create_thread(db, "u2", "n2", "same-thread")
            await db.commit()
            return row.user_id

    assert await asyncio.gather(*[_thread(i) for i in range(4)]) == ["u2"] * 4


def test_concurrent_command_claim_and_thread_create(tmp_path):
    _run(tmp_path, _command_race_scenario)
