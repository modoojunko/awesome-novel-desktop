"""c-agent-client-sync 3.6: submit_input 收据携带产品限额与精确等待范围。

覆盖：默认值/产品配置覆盖、user 满、book 满、两者同时满的固定优先级、
thread_busy、paused/held 不伪造 scope、正常 queued、同 command id 重放原
结果、限额变化只影响下一次新命令，以及 HTTP 收据顶层复刻服务端 limit。
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta

import pytest
from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import models  # noqa: F401 — 注册 Base.metadata 全部表
from assistant import agent_command_service as cmd
from assistant import agent_queue_service as queue
from assistant import agent_repository as repo
from assistant import agent_sync_command_service as receipt_http
from assistant.agent_runtime_limits import RuntimeLimits
from db import Base
from models.agent_runtime import AgentCommand, AgentInbox, AgentRun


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


def _run(tmp_path, scenario, name="agent_submit_limit_info.db"):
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
    return datetime(2026, 1, 1, 12, 0, 0) + timedelta(seconds=second)


async def _count(db, model) -> int:
    return int((await db.scalar(select(func.count()).select_from(model))) or 0)


async def _seed_thread(factory, *, novel="n1", thread="tab") -> str:
    async with factory() as db:
        session = await repo.create_session(
            db,
            user_id="u1",
            novel_id=novel,
            thread_key=thread,
            make_current=True,
            now=_t(0),
        )
        await db.commit()
        return session.id


async def _add_active_run(factory, *, novel="n1", thread="tab") -> str:
    session_id = await _seed_thread(factory, novel=novel, thread=thread)
    async with factory() as db:
        run = await repo.create_run(
            db,
            user_id="u1",
            novel_id=novel,
            thread_key=thread,
            session_id=session_id,
            now=_t(1),
        )
        await db.commit()
        return run.id


async def _submit(
    factory,
    *,
    command_id: str,
    novel="n1",
    thread="tab",
    text="你好",
    request_id: str | None = None,
    limits: RuntimeLimits | None = None,
):
    payload = {
        "novel_id": novel,
        "thread_key": thread,
        "text": text,
        "snapshot": {"page": "write"},
    }
    if request_id is not None:
        payload["request_id"] = request_id
    async with factory() as db:
        receipt = await cmd.dispatch_command(
            db,
            command_id=command_id,
            user_id="u1",
            command_type="submit_input",
            payload=payload,
            limits=limits,
            now=_t(5),
        )
        await db.commit()
        return receipt


NO_WAIT_SCOPE_FIELDS = (
    "wait_reason",
    "wait_scope",
    "limit_kind",
    "limit_value",
    "active_user_runs",
    "active_book_runs",
)


async def _defaults_and_override_scenario(factory):
    default = (
        await _submit(factory, command_id="limit-default")
    ).result
    # 普通 queued（无活跃 run/无名额满）只带产品限额，不伪造等待范围。
    assert default["status"] == "queued"
    assert default["status_reason"] is None
    assert default["queue_state"] == "queued"
    assert default["queue_reason"] is None
    assert (default["queue_limit"], default["user_limit"], default["book_limit"]) == (
        10,
        2,
        1,
    )
    for field in NO_WAIT_SCOPE_FIELDS:
        assert field not in default

    # 产品配置覆盖：下一次新命令使用新的 RuntimeLimits 当前值。
    overridden = RuntimeLimits(
        max_active_runs_per_user=4,
        max_active_runs_per_book=3,
        max_pending_items_per_thread=7,
    )
    changed = (
        await _submit(
            factory,
            command_id="limit-override",
            thread="override",
            limits=overridden,
        )
    ).result
    assert changed["status"] == "queued"
    assert (changed["queue_limit"], changed["user_limit"], changed["book_limit"]) == (
        7,
        4,
        3,
    )
    for field in NO_WAIT_SCOPE_FIELDS:
        assert field not in changed

    # command result_json 持久化同样的字段与值。
    async with factory() as db:
        row = await repo.get_command(db, "limit-override")
        assert row is not None and row.result_json is not None
        stored = json.loads(row.result_json)
        assert stored["queue_limit"] == 7
        assert stored["user_limit"] == 4
        assert stored["book_limit"] == 3
        assert "wait_scope" not in stored


def test_submit_limit_defaults_and_override_without_fake_scope(tmp_path):
    _run(tmp_path, _defaults_and_override_scenario)


async def _user_wait_scenario(factory):
    # 两个跨书活跃 run 占满默认每用户 2 名额；新书没有活跃 run，仅用户名额满。
    await _add_active_run(factory, novel="n1", thread="tab1")
    await _add_active_run(factory, novel="n2", thread="tab2")
    result = (
        await _submit(
            factory,
            command_id="user-wait",
            novel="n3",
            thread="tab3",
        )
    ).result
    assert result["status"] == "queued"
    assert result["status_reason"] == "concurrency_wait"
    assert result["queue_state"] == "queued"
    assert result["queue_reason"] == "concurrency_wait"
    assert result["wait_reason"] == "concurrency_wait"
    assert result["wait_scope"] == "user"
    assert result["limit_kind"] == "user"
    assert result["limit_value"] == 2
    assert result["active_user_runs"] == 2
    assert result["active_book_runs"] == 0
    assert result["user_limit"] == 2
    assert result["book_limit"] == 1


def test_submit_limit_user_wait_scope(tmp_path):
    _run(tmp_path, _user_wait_scenario)


async def _book_wait_scenario(factory):
    # 同一本书已有 1 个活跃 run：用户名额 1/2 未满，书名额 1/1 满。
    await _add_active_run(factory, novel="n1", thread="tab1")
    result = (
        await _submit(
            factory,
            command_id="book-wait",
            novel="n1",
            thread="tab2",
        )
    ).result
    assert result["status"] == "queued"
    assert result["status_reason"] == "concurrency_wait"
    assert result["wait_reason"] == "concurrency_wait"
    assert result["wait_scope"] == "book"
    assert result["limit_kind"] == "book"
    assert result["limit_value"] == 1
    assert result["active_user_runs"] == 1
    assert result["active_book_runs"] == 1


def test_submit_limit_book_wait_scope(tmp_path):
    _run(tmp_path, _book_wait_scenario)


async def _both_full_scenario(factory):
    # 同一本书两个线程活跃（默认 user=2/book=1）：用户与书名额同时满。
    await _add_active_run(factory, novel="n1", thread="tab1")
    await _add_active_run(factory, novel="n1", thread="tab2")
    result = (
        await _submit(
            factory,
            command_id="both-full",
            novel="n1",
            thread="tab3",
        )
    ).result
    assert result["status"] == "queued"
    assert result["status_reason"] == "concurrency_wait"
    # 确定优先级：两者同时满固定选择 user（与既有 concurrency_wait_message
    # 默认 user 分支、以及先检查用户级名额的顺序一致）。
    assert result["wait_scope"] == "user"
    assert result["limit_kind"] == "user"
    assert result["limit_value"] == 2
    assert result["active_user_runs"] == 2
    assert result["active_book_runs"] == 2


def test_submit_limit_both_full_prefers_user(tmp_path):
    _run(tmp_path, _both_full_scenario)


async def _thread_busy_scenario(factory):
    await _add_active_run(factory, novel="n1", thread="tab")
    result = (
        await _submit(factory, command_id="thread-busy", thread="tab")
    ).result
    assert result["status"] == "queued"
    assert result["status_reason"] == "thread_busy"
    assert result["wait_reason"] == "thread_busy"
    # 线程忙不是产品名额等待，不能带 user/book scope。
    for field in (
        "wait_scope",
        "limit_kind",
        "limit_value",
        "active_user_runs",
        "active_book_runs",
    ):
        assert field not in result
    assert (result["queue_limit"], result["user_limit"], result["book_limit"]) == (
        10,
        2,
        1,
    )


def test_submit_limit_thread_busy_has_wait_reason_no_scope(tmp_path):
    _run(tmp_path, _thread_busy_scenario)


async def _paused_held_scenario(factory):
    for index, (status, reason) in enumerate(
        (
            ("paused", "user_stop"),
            ("held_after_restart", "app_restart"),
            ("held_after_logout", "logout"),
        )
    ):
        thread = f"state-{index}"
        await _seed_thread(factory, novel="n1", thread=thread)
        async with factory() as db:
            await queue.enqueue_input_for_thread(
                db,
                user_id="u1",
                novel_id="n1",
                thread_key=thread,
                request_id=f"seed-{index}",
                payload_json={"text": "seed"},
                auto_schedule=False,
                now=_t(index),
            )
            await queue.transition_thread_queue_state(
                db,
                user_id="u1",
                novel_id="n1",
                thread_key=thread,
                to_status=status,
                to_reason=reason,
                now=_t(index + 1),
            )
            await db.commit()
        result = (
            await _submit(
                factory,
                command_id=f"state-submit-{index}",
                thread=thread,
            )
        ).result
        # 新提交继承 paused/held 的状态与原因，不伪造 limit scope。
        assert result["status"] == status
        assert result["status_reason"] == reason
        assert result["queue_state"] == status
        assert result["queue_reason"] == reason
        for field in NO_WAIT_SCOPE_FIELDS:
            assert field not in result
        assert (result["queue_limit"], result["user_limit"], result["book_limit"]) == (
            10,
            2,
            1,
        )


def test_submit_limit_paused_held_inherit_without_scope(tmp_path):
    _run(tmp_path, _paused_held_scenario)


async def _replay_and_limit_change_scenario(factory):
    limits_a = RuntimeLimits(
        max_active_runs_per_user=1,
        max_active_runs_per_book=1,
        max_pending_items_per_thread=4,
    )
    first = await _submit(
        factory,
        command_id="limit-replay",
        request_id="limit-replay-request",
        limits=limits_a,
    )
    original = first.result
    assert (
        original["queue_limit"],
        original["user_limit"],
        original["book_limit"],
    ) == (4, 1, 1)

    limits_b = RuntimeLimits(
        max_active_runs_per_user=5,
        max_active_runs_per_book=3,
        max_pending_items_per_thread=8,
    )
    replay = await _submit(
        factory,
        command_id="limit-replay",
        request_id="limit-replay-request",
        limits=limits_b,
    )
    assert replay.replayed is True
    # 同 command id 返回首次落库的原结果，不随当前配置重算。
    assert replay.result == original
    assert replay.result["user_limit"] == 1
    assert replay.result["book_limit"] == 1
    assert replay.result["queue_limit"] == 4

    async with factory() as db:
        row = await repo.get_command(db, "limit-replay")
        assert row is not None and row.result_json is not None
        stored = json.loads(row.result_json)
        assert stored == original

    # 下一次新命令（新 command id）才使用新的 RuntimeLimits 快照。
    next_result = (
        await _submit(
            factory,
            command_id="limit-next",
            request_id="limit-next-request",
            limits=limits_b,
        )
    ).result
    assert next_result["outcome"] == "accepted"
    assert next_result["user_limit"] == 5
    assert next_result["book_limit"] == 3
    assert next_result["queue_limit"] == 8
    for field in NO_WAIT_SCOPE_FIELDS:
        assert field not in next_result

    # 可查询 command receipt 从持久原结果顶层复刻限额；不编造缺失值。
    async with factory() as db:
        queried = await receipt_http.read_command_receipt(
            db, user_id="u1", command_id="limit-replay"
        )
        assert queried is not None
        assert queried["replayed"] is True
        assert (queried["queue_limit"], queried["user_limit"], queried["book_limit"]) == (
            4,
            1,
            1,
        )
        assert queried["result"]["user_limit"] == 1
        assert "wait_scope" not in queried
        assert "wait_scope" not in queried["result"]

        latest = await receipt_http.read_command_receipt(
            db, user_id="u1", command_id="limit-next"
        )
        assert latest is not None
        assert (
            latest["queue_limit"],
            latest["user_limit"],
            latest["book_limit"],
        ) == (8, 5, 3)


def test_submit_limit_replay_returns_original_and_next_uses_new_limits(tmp_path):
    _run(tmp_path, _replay_and_limit_change_scenario)


async def _queue_full_unchanged_scenario(factory):
    limits = RuntimeLimits(max_pending_items_per_thread=1)
    first = await _submit(factory, command_id="queue-full-1", limits=limits)
    assert first.result["queue_limit"] == 1
    async with factory() as db:
        with pytest.raises(queue.QueueLimitExceededError) as exc_info:
            await cmd.dispatch_command(
                db,
                command_id="queue-full-2",
                user_id="u1",
                command_type="submit_input",
                payload={
                    "novel_id": "n1",
                    "thread_key": "tab",
                    "text": "满队",
                    "snapshot": {},
                },
                limits=limits,
                now=_t(6),
            )
        assert exc_info.value.queue_limit == 1
        mapped = cmd.command_error_to_dict(exc_info.value)
        assert mapped["code"] == "queue_full"
        assert mapped["details"]["queue_limit"] == 1
        await db.rollback()
        # 队列满不建 inbox/command/run/消息；首次成功收据仍只有限额字段。
        assert await _count(db, AgentInbox) == 1
        assert await _count(db, AgentRun) == 0
        assert await _count(db, AgentCommand) == 1


def test_submit_limit_queue_full_error_unchanged(tmp_path):
    _run(tmp_path, _queue_full_unchanged_scenario)
