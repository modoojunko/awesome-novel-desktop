"""c-agent-client-sync 2.1/2.2/2.5：durable 事件与 SSE follow 行为测试。

覆盖：durable/transient 分类与游标语义、稠密分页/has_more、缺口/清空
snapshot_required、scope 事件、follow 的 live 增量、心跳（run 状态+游标）、
多订阅者独立游标、断线重连补齐、断线不改变 run/queue/终态、SSE 编码。
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta

import pytest
from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import models  # noqa: F401 — 注册 Base.metadata 全部表
from assistant import agent_queue_service as queue
from assistant import agent_repository as repo
from assistant import agent_sync_contract as contract
from assistant import agent_sync_service as sync
from db import Base
from models.agent_runtime import (
    AgentEvent,
    AgentInbox,
    AgentRun,
    AgentScopeEvent,
    AgentThread,
)
from models.project import Novel


def _t(second: int = 0) -> datetime:
    return datetime(2026, 1, 1, 12, 0, 0) + timedelta(seconds=second)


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


def _run(tmp_path, scenario, name: str = "agent_sync_events.db"):
    path = tmp_path / name

    async def _go():
        engine = _new_engine(path)
        try:
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            factory = async_sessionmaker(engine, expire_on_commit=False)
            return await scenario(factory)
        finally:
            await engine.dispose()

    return asyncio.run(_go())


async def _seed_base(factory, *, make_current: bool = True) -> str:
    async with factory() as db:
        db.add(
            Novel(
                id="n1",
                user_id="u1",
                name="书-n1",
                slug="n1",
                root_path="/tmp/n1",
            )
        )
        await db.commit()
        session = await repo.create_session(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            make_current=make_current,
            now=_t(1),
        )
        await db.commit()
        return session.id


async def _seed_active_run(factory, session_id: str) -> str:
    async with factory() as db:
        run = await repo.create_run(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            session_id=session_id,
            status="running",
            now=_t(10),
        )
        await db.commit()
        return run.id


async def _seed_queue(
    factory,
    session_id: str,
    *,
    status: str = "queued",
    status_reason: str | None = None,
    request_id: str = "q-1",
) -> None:
    async with factory() as db:
        await repo.enqueue_inbox_item(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            session_id=session_id,
            request_id=request_id,
            payload_json={"text": "later", "prose_text": "secret"},
            status=status,
            status_reason=status_reason,
            now=_t(20),
        )
        await queue.sync_thread_queue_state(
            db, user_id="u1", novel_id="n1", thread_key="tab", now=_t(21)
        )
        await db.commit()


async def _append_event(
    factory,
    session_id: str,
    event_type: str,
    payload: dict | None = None,
    *,
    run_id: str | None = None,
    user_id: str = "u1",
) -> None:
    async with factory() as db:
        await repo.append_event(
            db,
            session_id,
            event_type=event_type,
            payload_json=payload or {},
            run_id=run_id,
            user_id=user_id,
        )
        await db.commit()


async def _append_scope(factory, *, scope_type: str, scope_id: str, event_type: str, payload: dict | None = None) -> None:
    async with factory() as db:
        await repo.append_scope_event(
            db,
            scope_type=scope_type,
            scope_id=scope_id,
            event_type=event_type,
            payload_json=payload or {},
        )
        await db.commit()


def _session_seqs(frames):
    return [f["session_seq"] for f in frames if f["kind"] == "session_event"]


def _scope_seqs(frames):
    return [
        (f["scope_type"], f["scope_seq"])
        for f in frames
        if f["kind"] == "scope_event"
    ]


async def _next(gen, timeout: float = 3.0):
    return await asyncio.wait_for(gen.__anext__(), timeout=timeout)


async def _collect_until(gen, predicate, *, timeout: float = 3.0):
    frames = []
    while True:
        frame = await _next(gen, timeout)
        frames.append(frame)
        if predicate(frame):
            return frames


async def _all_frames(gen, *, timeout: float = 3.0):
    frames = []
    while True:
        try:
            frames.append(await _next(gen, timeout))
        except StopAsyncIteration:
            return frames


# ── durable session events ──────────────────────────────────────────


async def _durable_scenario(factory):
    sid = await _seed_base(factory)
    types = [
        "run.started",
        "assistant.thinking",
        "assistant.text_delta",
        "assistant.message",
        "assistant.attempt_settled",
        "tool.step_finished",
        "run.terminal",
        "assistant.text",
    ]
    for event_type in types:
        await _append_event(
            factory, sid, event_type, {"type": event_type}, run_id="r1"
        )
    async with factory() as db:
        page = await sync.read_session_events_page(
            db, user_id="u1", session_id=sid, after_seq=0, limit=2
        )
    assert [e["session_seq"] for e in page["events"]] == [1, 4]
    assert [e["type"] for e in page["events"]] == ["run.started", "assistant.message"]
    assert page["has_more"] is True
    assert page["next_after_seq"] == 4
    assert page["latest_seq"] == 8
    assert page["snapshot_required"] is False
    assert page["cursor"] == {"session_id": sid, "session_seq": 4}
    assert page["include_transient"] is False
    assert all(e["durable"] is True for e in page["events"])
    first = page["events"][0]
    assert first["kind"] == "session_event"
    assert first["global_id"] > 0
    assert first["run_id"] == "r1"
    assert first["payload"] == {"type": "run.started"}
    assert first["created_at"] is not None
    assert first["cursor"] == {"session_id": sid, "session_seq": 1}

    async with factory() as db:
        rest = await sync.read_session_events_page(
            db, user_id="u1", session_id=sid, after_seq=4, limit=10
        )
    # settlement / 工具事件 / terminal / assistant.text 是 durable，不能被过滤掉
    assert [e["session_seq"] for e in rest["events"]] == [5, 6, 7, 8]
    assert [e["type"] for e in rest["events"]] == [
        "assistant.attempt_settled",
        "tool.step_finished",
        "run.terminal",
        "assistant.text",
    ]
    assert rest["has_more"] is False
    assert rest["next_after_seq"] == 8

    async with factory() as db:
        raw = await sync.read_session_events_page(
            db,
            user_id="u1",
            session_id=sid,
            after_seq=0,
            limit=3,
            include_transient=True,
        )
    assert [e["session_seq"] for e in raw["events"]] == [1, 2, 3]
    assert [e["durable"] for e in raw["events"]] == [True, False, False]
    assert raw["next_after_seq"] == 3 and raw["has_more"] is True
    assert raw["include_transient"] is True

    # 尾部只有暂态帧：cursor 不前进（不推进 durable 游标），但 latest_seq 可见
    await _append_event(factory, sid, "assistant.text_delta", {"text": "tail"})
    await _append_event(factory, sid, "assistant.thinking", {"text": "tail"})
    async with factory() as db:
        tail = await sync.read_session_events_page(
            db, user_id="u1", session_id=sid, after_seq=8, limit=10
        )
    assert tail["events"] == []
    assert tail["has_more"] is False
    assert tail["next_after_seq"] == 8  # 不因暂态 seq 9/10 前进
    assert tail["latest_seq"] == 10
    # 新 durable 事件到来后，从同一 durable 游标继续（跨过暂态槽位，不跳号）
    await _append_event(factory, sid, "run.started", {"again": True})
    async with factory() as db:
        resumed = await sync.read_session_events_page(
            db, user_id="u1", session_id=sid, after_seq=8, limit=10
        )
    assert [e["session_seq"] for e in resumed["events"]] == [11]
    assert resumed["next_after_seq"] == 11


def test_session_durable_filter_and_cursor_semantics(tmp_path):
    _run(tmp_path, _durable_scenario)


async def _gap_scenario(factory):
    sid = await _seed_base(factory)
    for idx in range(1, 6):
        await _append_event(factory, sid, f"evt.{idx}", {"i": idx})

    async with factory() as db:
        out_of_range = await sync.read_session_events_page(
            db, user_id="u1", session_id=sid, after_seq=99
        )
    assert out_of_range["snapshot_required"] is True
    assert out_of_range["reason"] == "session_cursor_stale"
    assert out_of_range["events"] == []
    assert out_of_range["after_seq"] == 99

    # 真实缺口（中间行被删）→ snapshot_required，不静默跳段
    async with factory() as db:
        row = await db.scalar(
            select(AgentEvent).where(
                AgentEvent.session_id == sid, AgentEvent.session_seq == 3
            )
        )
        await db.delete(row)
        await db.commit()
    async with factory() as db:
        gap = await sync.read_session_events_page(
            db, user_id="u1", session_id=sid, after_seq=2, limit=10
        )
    assert gap["snapshot_required"] is True
    assert gap["reason"] == "session_cursor_stale"
    assert gap["events"] == []
    assert gap["next_after_seq"] == 2

    # 跨用户 / 不存在 → 抛 SessionUnavailableError（路由层映射 404）
    with pytest.raises(repo.SessionUnavailableError):
        async with factory() as db:
            await sync.read_session_events_page(
                db, user_id="u2", session_id=sid, after_seq=0
            )
    with pytest.raises(repo.SessionUnavailableError):
        async with factory() as db:
            await sync.read_session_events_page(
                db, user_id="u1", session_id="missing", after_seq=0
            )

    # 清空会话 → session_cleared（即使 after_seq=0）
    async with factory() as db:
        await repo.mark_session_cleared(db, sid, user_id="u1")
        await db.commit()
    async with factory() as db:
        cleared = await sync.read_session_events_page(
            db, user_id="u1", session_id=sid, after_seq=0
        )
    assert cleared["snapshot_required"] is True
    assert cleared["reason"] == "session_cleared"
    assert cleared["events"] == []
    assert cleared["latest_seq"] == 0


def test_session_durable_snapshot_required_gap_cleared_isolation(tmp_path):
    _run(tmp_path, _gap_scenario)


async def _scope_scenario(factory):
    await _seed_base(factory, make_current=False)
    await _append_scope(
        factory,
        scope_type="user",
        scope_id="u1",
        event_type="user.profile_paused_changed",
        payload={"paused": True},
    )
    await _append_scope(
        factory,
        scope_type="book",
        scope_id="n1",
        event_type="grants.changed",
        payload={"tier": "allow_book"},
    )
    for i in (1, 2):
        await _append_scope(
            factory,
            scope_type="thread",
            scope_id="n1:tab",
            event_type="thread.queue_changed",
            payload={"i": i},
        )
    async with factory() as db:
        page = await sync.read_user_scope_events_page(
            db, user_id="u1", after_seq=0, limit=1
        )
        assert page["scope_type"] == "user"
        assert page["events"][0]["scope_seq"] == 1
        assert page["has_more"] is False  # only 1 user event
        thread = await sync.read_thread_scope_events_page(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            after_seq=0,
            limit=1,
        )
        assert thread["scope_id"] == "n1:tab"
        assert thread["thread_key"] == "tab"
        assert thread["has_more"] is True
        assert thread["next_after_seq"] == 1
        assert thread["events"][0]["thread_key"] == "tab"
        dataset = await sync.read_book_scope_dataset(
            db,
            user_id="u1",
            novel_id="n1",
            cursors={"user": 0, "book": 0, "threads": {"tab": 1}},
            limit=10,
        )
        assert dataset["scope_versions"]["user"] == 1
        assert dataset["scope_versions"]["book"] == 1
        assert dataset["scope_versions"]["threads"] == {"tab": 2}
        entries = {
            (e["scope_type"], e.get("thread_key")): e for e in dataset["scopes"]
        }
        assert [e["scope_seq"] for e in entries[("user", None)]["events"]] == [1]
        assert entries[("book", None)]["events"][0]["type"] == "grants.changed"
        assert [e["scope_seq"] for e in entries[("thread", "tab")]["events"]] == [2]
        assert dataset["snapshot_required"] is False

    # scope 缺口 → snapshot_required；before gap row removed
    async with factory() as db:
        row = await db.scalar(
            select(AgentScopeEvent).where(
                AgentScopeEvent.scope_type == "thread",
                AgentScopeEvent.scope_id == "n1:tab",
                AgentScopeEvent.scope_seq == 1,
            )
        )
        await db.delete(row)
        await db.commit()
    async with factory() as db:
        gap = await sync.read_thread_scope_events_page(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            after_seq=0,
        )
    assert gap["snapshot_required"] is True
    assert gap["reason"] == "scope_cursor_stale"
    assert gap["events"] == []

    # 参数校验
    with pytest.raises(sync.SyncParamError):
        sync.normalize_thread_scope_cursors({"bogus": 1})
    with pytest.raises(sync.SyncParamError):
        sync.normalize_thread_scope_cursors({"user": -1})
    with pytest.raises(sync.SyncParamError):
        sync.normalize_book_scope_cursors({"threads": {"": 1}})
    with pytest.raises(sync.SyncParamError):
        await sync.read_book_scope_dataset(
            None, user_id="u1", novel_id="n1", limit=0
        )


def test_scope_events_and_book_dataset_cursor_semantics(tmp_path):
    _run(tmp_path, _scope_scenario)


# ── follow ──────────────────────────────────────────────────────────


async def _follow_initial_scenario(factory):
    sid = await _seed_base(factory, make_current=False)
    run_id = await _seed_active_run(factory, sid)
    await _seed_queue(factory, sid)
    await _append_event(factory, sid, "run.started", {"status": "running"}, run_id=run_id)
    await _append_event(factory, sid, "assistant.thinking", {"text": "想"}, run_id=run_id)
    await _append_event(factory, sid, "assistant.text_delta", {"text": "字"}, run_id=run_id)
    await _append_event(factory, sid, "assistant.message", {"message_id": "m1"}, run_id=run_id)
    await _append_scope(
        factory,
        scope_type="user",
        scope_id="u1",
        event_type="user.profile_paused_changed",
        payload={"paused": True},
    )
    await _append_scope(
        factory,
        scope_type="book",
        scope_id="n1",
        event_type="grants.changed",
        payload={"tier": "allow_book"},
    )
    # thread scope 的 queue_state_changed 已由 _seed_queue 的
    # sync_thread_queue_state 写入（queued/thread_busy），这里不再手工重复。
    gen = sync.follow_thread_frames(
        user_id="u1",
        novel_id="n1",
        thread_key="tab",
        session_id=sid,
        after_seq=0,
        scope_cursors={"user": 0, "book": 0, "thread": 0},
        limit=50,
        session_factory=factory,
        poll_interval=0.01,
        heartbeat_interval=3600.0,
        max_polls=1,
    )
    frames = await _all_frames(gen)
    # 会话只含 durable 事件（run.started, assistant.message），暂态 thinking/text_delta 不进流
    assert _session_seqs(frames) == [1, 4]
    assert all(f["kind"] != "session_event" or f["durable"] for f in frames)
    # thread scope 由 _seed_queue 产生两条（inbox reason_changed + queue_state_changed）
    assert _scope_seqs(frames) == [
        ("user", 1),
        ("book", 1),
        ("thread", 1),
        ("thread", 2),
    ]
    heartbeat = [f for f in frames if f["kind"] == "heartbeat"]
    assert len(heartbeat) == 1
    hb = heartbeat[0]
    assert hb["session_id"] == sid
    assert hb["cursor"] == {"session_id": sid, "session_seq": 4}
    assert hb["session_seq"] == 4
    assert hb["latest_seq"] == 4
    assert hb["run_id"] == run_id
    assert hb["run_status"] == "running"
    assert hb["run"]["id"] == run_id and hb["run"]["status"] == "running"
    assert hb["queue_state"] == "queued"
    assert hb["queue_reason"] == "thread_busy"
    assert hb["scope_cursors"]["user"]["scope_seq"] == 1
    assert hb["scope_cursors"]["book"]["scope_seq"] == 1
    assert hb["scope_cursors"]["thread"]["scope_seq"] == 2


def test_follow_initial_events_scopes_and_heartbeat(tmp_path):
    _run(tmp_path, _follow_initial_scenario)


async def _follow_reconnect_scenario(factory):
    sid = await _seed_base(factory)
    for idx, event_type in enumerate(
        [
            "run.started",
            "assistant.thinking",
            "assistant.message",
            "assistant.text_delta",
            "assistant.attempt_settled",
            "run.terminal",
        ],
        start=1,
    ):
        await _append_event(factory, sid, event_type, {"i": idx})

    gen1 = sync.follow_thread_frames(
        user_id="u1",
        novel_id="n1",
        thread_key="tab",
        session_id=sid,
        after_seq=0,
        limit=2,
        session_factory=factory,
        poll_interval=0.01,
        heartbeat_interval=3600.0,
    )
    # 只消费到本页两条 durable 事件（limit=2）后断开
    first = await _collect_until(
        gen1, lambda f: f["kind"] == "session_event" and f["session_seq"] == 3
    )
    assert _session_seqs(first) == [1, 3]  # 2 是 thinking、4 是 text_delta
    await gen1.aclose()

    # 重连：带最后消费游标 3 补齐；不重复、不跳号，暂态帧被跳过
    gen2 = sync.follow_thread_frames(
        user_id="u1",
        novel_id="n1",
        thread_key="tab",
        session_id=sid,
        after_seq=3,
        limit=10,
        session_factory=factory,
        poll_interval=0.01,
        heartbeat_interval=3600.0,
        max_polls=1,
    )
    rest = await _all_frames(gen2)
    assert _session_seqs(rest) == [5, 6]

    # 清零来重放全量（模拟全新窗口 snapshot 之后的事件页）
    gen3 = sync.follow_thread_frames(
        user_id="u1",
        novel_id="n1",
        thread_key="tab",
        session_id=sid,
        after_seq=0,
        limit=50,
        session_factory=factory,
        poll_interval=0.01,
        heartbeat_interval=3600.0,
        max_polls=1,
    )
    everything = await _all_frames(gen3)
    assert _session_seqs(everything) == [1, 3, 5, 6]
    assert sorted(_session_seqs(first) + _session_seqs(rest)) == _session_seqs(
        everything
    )

    # 追加新 durable 事件后，从 6 继续只取新事件
    await _append_event(factory, sid, "run.started", {"new": True})
    await _append_event(factory, sid, "assistant.text_delta", {"text": "x"})
    await _append_event(factory, sid, "assistant.gate", {"ok": True})
    gen4 = sync.follow_thread_frames(
        user_id="u1",
        novel_id="n1",
        thread_key="tab",
        session_id=sid,
        after_seq=6,
        limit=50,
        session_factory=factory,
        poll_interval=0.01,
        heartbeat_interval=3600.0,
        max_polls=1,
    )
    tail = await _all_frames(gen4)
    assert _session_seqs(tail) == [7, 9]


def test_follow_reconnect_catches_up_without_duplicates_or_gaps(tmp_path):
    _run(tmp_path, _follow_reconnect_scenario)


async def _follow_live_scenario(factory):
    sid = await _seed_base(factory)
    await _append_event(factory, sid, "run.started", {"i": 1})
    gen = sync.follow_thread_frames(
        user_id="u1",
        novel_id="n1",
        thread_key="tab",
        session_id=sid,
        after_seq=0,
        limit=50,
        session_factory=factory,
        poll_interval=0.01,
        heartbeat_interval=3600.0,
    )
    initial = await _collect_until(gen, lambda f: f["kind"] == "heartbeat")
    assert _session_seqs(initial) == [1]

    # 运行中追加 durable + transient；下一次轮询应补齐 durable，不送 transient
    await _append_event(factory, sid, "assistant.thinking", {"text": "想"})
    await _append_event(factory, sid, "assistant.message", {"message_id": "m2"})
    await _append_event(factory, sid, "assistant.text_delta", {"text": "字"})
    live = await _collect_until(gen, lambda f: f["kind"] == "session_event")
    assert _session_seqs(live) == [3]
    await gen.aclose()


def test_follow_live_events_after_cursor(tmp_path):
    _run(tmp_path, _follow_live_scenario)


async def _follow_subscribers_scenario(factory):
    sid = await _seed_base(factory)
    for i in range(1, 5):
        await _append_event(factory, sid, "run.usage", {"i": i})
    gen_a = sync.follow_thread_frames(
        user_id="u1",
        novel_id="n1",
        thread_key="tab",
        session_id=sid,
        after_seq=0,
        limit=50,
        session_factory=factory,
        poll_interval=0.01,
        heartbeat_interval=3600.0,
    )
    gen_b = sync.follow_thread_frames(
        user_id="u1",
        novel_id="n1",
        thread_key="tab",
        session_id=sid,
        after_seq=2,
        limit=50,
        session_factory=factory,
        poll_interval=0.01,
        heartbeat_interval=3600.0,
    )
    a_initial = await _collect_until(gen_a, lambda f: f["kind"] == "heartbeat")
    b_initial = await _collect_until(gen_b, lambda f: f["kind"] == "heartbeat")
    assert _session_seqs(a_initial) == [1, 2, 3, 4]
    assert _session_seqs(b_initial) == [3, 4]

    # 新事件到达：两个订阅各自的游标独立推进，互不覆盖
    await _append_event(factory, sid, "run.terminal", {"status": "completed"})
    a_live = await _collect_until(
        gen_a, lambda f: f["kind"] == "session_event" and f["session_seq"] == 5
    )
    b_live = await _collect_until(
        gen_b, lambda f: f["kind"] == "session_event" and f["session_seq"] == 5
    )
    assert _session_seqs(a_live) == [5]
    assert _session_seqs(b_live) == [5]
    # a 的初始游标仍停在它消费到的位置（没有因 b 的游标回跳/重复）
    assert [f["session_seq"] for f in a_initial if f["kind"] == "session_event"] == [
        1,
        2,
        3,
        4,
    ]
    await gen_a.aclose()
    await gen_b.aclose()


def test_follow_multiple_subscribers_have_independent_cursors(tmp_path):
    _run(tmp_path, _follow_subscribers_scenario)


async def _follow_disconnect_scenario(factory):
    sid = await _seed_base(factory)
    run_id = await _seed_active_run(factory, sid)
    await _seed_queue(factory, sid)
    await _append_event(factory, sid, "run.started", {"run_id": run_id}, run_id=run_id)

    async def _state():
        async with factory() as db:
            run = await db.get(AgentRun, run_id)
            inbox = await db.scalar(select(AgentInbox).order_by(AgentInbox.id))
            thread = await db.scalar(select(AgentThread))
            events = int(
                await db.scalar(select(func.count()).select_from(AgentEvent)) or 0
            )
            scope_events = int(
                await db.scalar(select(func.count()).select_from(AgentScopeEvent))
                or 0
            )
            return {
                "run": (run.status, run.status_reason, run.ended_at),
                "inbox": (inbox.status, inbox.status_reason),
                "thread": (
                    thread.current_session_id,
                    thread.queue_state,
                    thread.queue_reason,
                ),
                "events": events,
                "scope_events": scope_events,
            }

    before = await _state()
    gen = sync.follow_thread_frames(
        user_id="u1",
        novel_id="n1",
        thread_key="tab",
        session_id=sid,
        after_seq=0,
        limit=50,
        session_factory=factory,
        poll_interval=0.01,
        heartbeat_interval=3600.0,
    )
    frame = await _next(gen)
    assert frame["kind"] == "session_event"
    # 客户端断开（关闭订阅）——只结束只读生成器
    await gen.aclose()
    await asyncio.sleep(0.05)
    after = await _state()
    assert after == before
    assert after["run"][0] == "running"
    assert after["inbox"][0] == "queued"
    assert after["thread"][1] == "queued"

    # 另一个订阅者（不同游标）仍可正常连上并补齐，run 状态不受前一个断开影响
    gen2 = sync.follow_thread_frames(
        user_id="u1",
        novel_id="n1",
        thread_key="tab",
        session_id=sid,
        after_seq=0,
        limit=50,
        session_factory=factory,
        poll_interval=0.01,
        heartbeat_interval=3600.0,
        max_polls=1,
    )
    frames = await _all_frames(gen2)
    assert _session_seqs(frames) == [1]
    assert (await _state()) == before


def test_follow_disconnect_does_not_change_run_queue_or_terminal(tmp_path):
    _run(tmp_path, _follow_disconnect_scenario)


async def _follow_snapshot_required_scenario(factory):
    sid = await _seed_base(factory)
    await _append_event(factory, sid, "run.started", {"i": 1})
    await _append_scope(
        factory,
        scope_type="user",
        scope_id="u1",
        event_type="user.profile_paused_changed",
        payload={"paused": True},
    )

    stale_gen = sync.follow_thread_frames(
        user_id="u1",
        novel_id="n1",
        thread_key="tab",
        session_id=sid,
        after_seq=99,
        limit=50,
        session_factory=factory,
        poll_interval=0.01,
        heartbeat_interval=3600.0,
    )
    stale = await _all_frames(stale_gen)
    assert len(stale) == 1 and stale[0]["kind"] == "snapshot_required"
    assert stale[0]["reason"] == "session_cursor_stale"
    assert stale[0]["after_seq"] == 99
    assert stale[0]["session_id"] == sid

    scope_gen = sync.follow_thread_frames(
        user_id="u1",
        novel_id="n1",
        thread_key="tab",
        session_id=sid,
        after_seq=0,
        scope_cursors={"user": 99},
        limit=50,
        session_factory=factory,
        poll_interval=0.01,
        heartbeat_interval=3600.0,
    )
    scope_stale = await _all_frames(scope_gen)
    assert len(scope_stale) == 1
    assert scope_stale[0]["kind"] == "snapshot_required"
    assert scope_stale[0]["reason"] == "scope_cursor_stale"
    assert scope_stale[0]["scope"]["scope_type"] == "user"
    assert scope_stale[0]["scope"]["after_seq"] == 99
    assert scope_stale[0]["scope"]["latest_seq"] == 1

    missing_gen = sync.follow_thread_frames(
        user_id="u1",
        novel_id="n1",
        thread_key="tab",
        session_id="missing-session",
        after_seq=0,
        limit=50,
        session_factory=factory,
        poll_interval=0.01,
        heartbeat_interval=3600.0,
    )
    missing = await _all_frames(missing_gen)
    assert len(missing) == 1
    assert missing[0]["kind"] == "snapshot_required"
    assert missing[0]["reason"] == "session_unavailable"

    # 清空会话：snapshot_required session_cleared 后流结束
    async with factory() as db:
        other = await repo.create_session(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab2",
            make_current=False,
            now=_t(2),
        )
        await db.commit()
        other_sid = other.id
    await _append_event(factory, other_sid, "run.started", {"i": 1})
    async with factory() as db:
        await repo.mark_session_cleared(db, other_sid, user_id="u1")
        await db.commit()
    cleared_gen = sync.follow_thread_frames(
        user_id="u1",
        novel_id="n1",
        thread_key="tab2",
        session_id=other_sid,
        after_seq=0,
        limit=50,
        session_factory=factory,
        poll_interval=0.01,
        heartbeat_interval=3600.0,
    )
    cleared = await _all_frames(cleared_gen)
    assert len(cleared) == 1
    assert cleared[0]["kind"] == "snapshot_required"
    assert cleared[0]["reason"] == "session_cleared"


def test_follow_snapshot_required_on_stale_scope_cleared_or_missing(tmp_path):
    _run(tmp_path, _follow_snapshot_required_scenario)


def test_sse_encode_frame_shape():
    frame = {
        "kind": "heartbeat",
        "session_id": "s1",
        "cursor": {"session_id": "s1", "session_seq": 3},
        "note": "多行\n文本",
    }
    encoded = contract.sse_encode_frame(frame)
    assert encoded.startswith("event: heartbeat\ndata: ")
    assert encoded.endswith("\n\n")
    lines = encoded.rstrip("\n").split("\n")
    assert len(lines) == 2  # 数据中的换行被 JSON 转义，不会破坏 SSE 帧
    data = lines[1][len("data: ") :]
    assert json.loads(data) == frame

    stale = contract.snapshot_required_frame(
        reason="session_cursor_stale",
        session_id="s1",
        after_seq=5,
        latest_seq=9,
    )
    assert stale["kind"] == "snapshot_required"
    assert stale["cursor"] == {"session_id": "s1", "session_seq": 5}
    assert stale["after_seq"] == 5 and stale["latest_seq"] == 9
    assert contract.sse_encode_frame(stale).startswith(
        "event: snapshot_required\ndata: "
    )
