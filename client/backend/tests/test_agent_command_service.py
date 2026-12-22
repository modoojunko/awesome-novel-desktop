"""c-agent-runtime-sqlite 1.4: 命令分发 / 幂等键 / deferred 接口测试。

覆盖：submit_input、cancel_run、approve/deny、队列编辑移除继续、/new、
continue_session、clear_archived_session、/auth、interaction 四个命令、
account.logout/switch、deleted cleanup/retry、真实 adopt、undo、真实 /compact。
"""

import asyncio
import json
from datetime import datetime, timedelta

import pytest
from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import models  # noqa: F401 — 注册 Base.metadata 全部表
from assistant import agent_account_service as account
from assistant import agent_approval_service as approval
from assistant import agent_command_service as cmd
from assistant import agent_fence_service as fence
from assistant import agent_interaction_service as interaction
from assistant import agent_queue_service as queue
from assistant import agent_repository as repo
from assistant import agent_scope_service as scope
from assistant.agent_runtime_limits import RuntimeLimits
from db import Base
from models.agent_runtime import (
    AgentApproval,
    AgentArtifact,
    AgentCommand,
    AgentCompaction,
    AgentEvent,
    AgentInbox,
    AgentInteraction,
    AgentMessage,
    AgentRun,
    AgentScopeEvent,
    AgentSession,
    AgentThread,
    AgentWriteEffect,
)
from models.project import Novel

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


def _run(tmp_path, scenario, name="agent_commands.db"):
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
    return datetime(2026, 1, 1, 12, 0) + timedelta(seconds=second)


async def _count(db, model) -> int:
    return int((await db.scalar(select(func.count()).select_from(model))) or 0)


def _novel(novel_id: str = "n1", user_id: str = "u1") -> Novel:
    return Novel(
        id=novel_id,
        user_id=user_id,
        name=f"Book {novel_id}",
        slug=f"slug-{novel_id}-{user_id}",
        root_path=f"/tmp/book-{novel_id}-{user_id}",
    )


async def _seed_novel(factory, novel_id="n1", user_id="u1") -> None:
    async with factory() as db:
        db.add(_novel(novel_id, user_id))
        await db.commit()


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
            now=_t(0),
        )
        await db.commit()
        return row.id


def _binding():
    return approval.build_binding(
        tool_name="update_chapter",
        tool_policy_hash="tool-policy-v1",
        expires_at=_t(100),
        args={"chapter_id": "c1", "field": "title", "value": "新的标题"},
        preview={"title": "修改第 1 章标题", "detail": "把标题改成新的标题"},
        target_versions={"chapter:c1": 3},
        tool_call_id="call-1",
    )


async def _seed_approval_env(factory, *, user="u1", novel="n1", thread="tab"):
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
            now=_t(0),
        )
        message = await repo.append_message(
            db,
            session.id,
            role="assistant",
            kind="tool_call",
            content="",
            run_id=run.id,
            user_id=user,
        )
        row = await approval.create_runtime_approval(
            db,
            run_id=run.id,
            user_id=user,
            message_id=message.id,
            binding=_binding(),
            now=_t(1),
        )
        await db.commit()
        return {
            "session_id": session.id,
            "run_id": run.id,
            "message_id": message.id,
            "approval_id": row.id,
            "user": user,
            "novel": novel,
            "thread": thread,
        }


async def _add_runtime_approval(factory, env):
    async with factory() as db:
        message = await repo.append_message(
            db,
            env["session_id"],
            role="assistant",
            kind="tool_call",
            content="",
            run_id=env["run_id"],
            user_id=env["user"],
        )
        row = await approval.create_runtime_approval(
            db,
            run_id=env["run_id"],
            user_id=env["user"],
            message_id=message.id,
            binding=_binding(),
            now=_t(2),
        )
        await db.commit()
        return row.id


async def _seed_paused_queue(
    factory, *, count_items: int = 3, thread: str = "tab"
) -> dict:
    """首条启动一个 run，其余 queued；收口 cancelled 后全部转 paused/user_stop。"""
    async with factory() as db:
        first = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key=thread,
            request_id=f"pq-{thread}-0",
            payload_json={"prose_text": "第一条"},
            now=_t(1),
        )
        assert first.run is not None
        for index in range(1, count_items):
            await queue.enqueue_input_for_thread(
                db,
                user_id="u1",
                novel_id="n1",
                thread_key=thread,
                request_id=f"pq-{thread}-{index}",
                payload_json={"prose_text": f"第{index + 1}条"},
                auto_schedule=False,
                now=_t(1 + index),
            )
        await db.commit()
        run_id = first.run.id
        sid = first.item.session_id
    async with factory() as db:
        await queue.apply_run_outcome(
            db,
            run_id=run_id,
            status="cancelled",
            status_reason="user_stop",
            now=_t(10),
        )
        await db.commit()
    return {"run_id": run_id, "session_id": sid, "thread": thread}


# ── 1. 命令矩阵 / payload 校验 / 延迟登记可识别 ──────────────────────


async def _matrix_scenario(factory):
    specs = {row["command_type"]: row for row in cmd.list_command_specs()}
    for expected in (
        "submit_input",
        "cancel_run",
        "approve",
        "deny",
        "queue_edit",
        "queue_remove",
        "continue_one",
        "continue_all",
        "new",
        "compact",
        "continue_session",
        "clear_archived_session",
        "auth",
        "adopt_artifact",
        "undo_effect",
        "interaction_edit",
        "interaction_approve",
        "interaction_deny",
        "interaction_withdraw",
        "account.logout",
        "account.switch",
        "account.cleanup",
        "account.cleanup_retry",
    ):
        assert expected in specs, expected
    # adopt_artifact 已接真实 artifact/write-effect 服务（不再 deferred）。
    assert specs["adopt_artifact"]["deferred"] is False
    assert specs["adopt_artifact"]["reason"] is None
    assert specs["adopt_artifact"]["dependencies"] == []
    # /compact 已接真实上下文压缩服务（不再 deferred）。
    assert specs["compact"]["deferred"] is False
    assert specs["compact"]["reason"] is None
    assert specs["compact"]["dependencies"] == []
    # 2.5 已接真实写 effect 服务：undo_effect 不再是 deferred
    assert specs["undo_effect"]["deferred"] is False
    assert specs["submit_input"]["deferred"] is False
    assert cmd.is_command_deferred("/compact") is False
    assert cmd.is_command_deferred("/new") is False
    assert cmd.is_command_deferred("no-such-command") is False
    assert cmd.get_command_spec("/new").command_type == "new"

    async with factory() as db:
        with pytest.raises(cmd.CommandUnknownTypeError):
            await cmd.dispatch_command(
                db,
                command_id="bad-1",
                user_id="u1",
                command_type="totally_unknown",
                payload={},
            )
        with pytest.raises(cmd.CommandValidationError):
            await cmd.dispatch_command(
                db,
                command_id="bad-2",
                user_id="u1",
                command_type="new",
                payload={"novel_id": "n1", "thread_key": "tab", "extra": 1},
            )
        with pytest.raises(cmd.CommandValidationError):
            await cmd.dispatch_command(
                db,
                command_id="bad-3",
                user_id="u1",
                command_type="submit_input",
                payload="not-an-object",
            )
        with pytest.raises(cmd.CommandValidationError):
            await cmd.dispatch_command(
                db,
                command_id="bad-4",
                user_id="u1",
                command_type="interaction_edit",
                payload={"interaction_id": "i1", "revision": 0, "final_text": "x"},
            )
        with pytest.raises(cmd.CommandValidationError):
            await cmd.dispatch_command(
                db,
                command_id="",
                user_id="u1",
                command_type="new",
                payload={"novel_id": "n1", "thread_key": "tab"},
            )
        assert await _count(db, AgentCommand) == 0
        assert await _count(db, AgentSession) == 0
        await db.rollback()


def test_command_matrix_payload_validation_and_deferred_flags(tmp_path):
    _run(tmp_path, _matrix_scenario)


# ── 2. submit_input：真实 inbox/run/message + 接受收据 + 幂等 ─────────


async def _submit_scenario(factory):
    sid = await _seed_session(factory)
    secret = "绝不能进入消息或事件的屏上正文"
    payload = {
        "novel_id": "n1",
        "thread_key": "tab",
        "session_id": sid,
        "text": "你好，助手",
        "snapshot": {
            "page": "write",
            "focus": "editor",
            "unsaved": True,
            "tool_hint": "continue",
            "prose_text": secret,
        },
    }
    async with factory() as db:
        receipt = await cmd.dispatch_command(
            db,
            command_id="sub-1",
            user_id="u1",
            command_type="submit_input",
            payload=payload,
            now=_t(1),
        )
        await db.commit()
        result = receipt.result
        assert receipt.replayed is False
        assert result["outcome"] == "accepted"
        assert result["applied"] is True
        assert result["request_id"] == "sub-1"
        assert result["session_id"] == sid
        # 命令入口不再在 HTTP 请求内自动出队：只入队并写用户消息，run 留给 worker。
        assert result["inbox_id"] and result["message_id"]
        assert result["run_id"] is None
        assert result["status"] == "queued"
        assert result["dispatch"] is None
        assert result["queue_state"] == "queued"
        assert json.loads(json.dumps(receipt.to_dict()))["ok"] is True
        assert secret not in json.dumps(receipt.to_dict())

        inbox = await repo.get_inbox_item(db, result["inbox_id"], user_id="u1")
        assert inbox is not None and inbox.status == "queued"
        assert secret in inbox.payload_json  # 待处理快照仍只在 inbox
        assert await _count(db, AgentRun) == 0
        message = await db.get(AgentMessage, result["message_id"])
        assert message is not None and message.role == "user"
        assert message.content == "你好，助手" and message.run_id is None
        assert secret not in message.payload_json
        assert "prose_text" not in message.payload_json
        row = await repo.get_command(db, "sub-1")
        assert row.type == "submit_input"
        assert (row.novel_id, row.thread_key, row.session_id) == ("n1", "tab", sid)
        events = await repo.read_session_events(db, sid, limit=200)
        assert events.snapshot_required is False
        for event_row in events.events:
            assert secret not in event_row.payload_json
            assert "prose_text" not in event_row.payload_json

        # worker 通过 queue.dispatch_available 出队（真实 worker 会在此同事务
        # CAS 领取并持有仅内存 snapshot；这里用队列原语验证交接语义）。
        dispatched = await queue.dispatch_available(db, user_id="u1", now=_t(2))
        assert len(dispatched) == 1 and dispatched[0].run is not None
        run = dispatched[0].run
        await db.commit()
        assert run.status == "running"
        assert run.session_id == sid and run.inbox_id == inbox.id
        assert dispatched[0].snapshot["prose_text"] == secret
        inbox = await repo.get_inbox_item(db, result["inbox_id"], user_id="u1")
        assert inbox is not None and inbox.status == "consumed"
        assert inbox.payload_json == "{}" and inbox.run_id == run.id
        # 提交时写的用户消息不追溯改写；run 通过 inbox.run_id 关联。
        message = await db.get(AgentMessage, result["message_id"])
        assert message is not None and message.run_id is None

    async with factory() as db:
        before = {name: await _count(db, model) for name, model in (
            ("inbox", AgentInbox), ("run", AgentRun), ("msg", AgentMessage),
            ("cmd", AgentCommand), ("event", AgentEvent),
        )}
        # 同 id 同载荷（键序不同）→ 重放，不新增副作用/事件
        replay = await cmd.dispatch_command(
            db,
            command_id="sub-1",
            user_id="u1",
            command_type="submit_input",
            payload={
                "snapshot": payload["snapshot"],
                "text": payload["text"],
                "session_id": sid,
                "thread_key": "tab",
                "novel_id": "n1",
            },
            now=_t(2),
        )
        await db.commit()
        assert replay.replayed is True
        assert replay.result == result
        for name, model in (
            ("inbox", AgentInbox), ("run", AgentRun), ("msg", AgentMessage),
            ("cmd", AgentCommand), ("event", AgentEvent),
        ):
            assert await _count(db, model) == before[name], name
        # 同 id 不同用户 / 类型 / 载荷 / 作用域 → 冲突
        for changed in (
            {"user_id": "u2", "command_type": "submit_input", "payload": payload},
            {
                "user_id": "u1",
                "command_type": "submit_input",
                "payload": {**payload, "text": "别的内容"},
            },
            {"user_id": "u1", "command_type": "cancel_run", "payload": payload},
            {
                "user_id": "u1",
                "command_type": "submit_input",
                "payload": {**payload, "novel_id": "n2"},
            },
        ):
            with pytest.raises(cmd.CommandConflictError):
                await cmd.dispatch_command(
                    db, command_id="sub-1", now=_t(3), **changed
                )
        # 新命令（不同 command id）在线程有活跃 run 时进入队列而不是并行 run
        second = await cmd.dispatch_command(
            db,
            command_id="sub-2",
            user_id="u1",
            command_type="submit_input",
            payload={**payload, "text": "第二条"},
            now=_t(3),
        )
        await db.commit()
        assert second.result["outcome"] == "accepted"
        assert second.result["status"] == "queued"
        assert second.result["status_reason"] == "thread_busy"
        assert second.result["run_id"] is None
        assert second.result["message_id"]
        assert second.result["dispatch"] is None
        assert await _count(db, AgentInbox) == 2
        assert await _count(db, AgentRun) == 1
        assert await _count(db, AgentMessage) == 2
        assert await _count(db, AgentCommand) == 2

    # 跨用户隔离：显式指定别人的 session 不能提交，且不留下命令占位/消息
    async with factory() as db:
        with pytest.raises(repo.SessionUnavailableError):
            await cmd.dispatch_command(
                db,
                command_id="sub-u2",
                user_id="u2",
                command_type="submit_input",
                payload={**payload, "text": "越权"},
                now=_t(4),
            )
        await db.rollback()
        assert await repo.get_command(db, "sub-u2") is None
        assert await _count(db, AgentInbox) == 2
        assert await _count(db, AgentMessage) == 2


def test_submit_input_receipt_replay_conflicts_and_scope_isolation(tmp_path):
    _run(tmp_path, _submit_scenario)


async def _queue_full_scenario(factory):
    limits = RuntimeLimits(max_pending_items_per_thread=2)
    async with factory() as db:
        for index in range(2):
            await queue.enqueue_input_for_thread(
                db,
                user_id="u1",
                novel_id="n1",
                thread_key="tab",
                request_id=f"full-q-{index}",
                payload_json={"page": "write"},
                auto_schedule=False,
                now=_t(index),
            )
        await db.commit()
        first_item = (await repo.list_inbox_items(
            db, user_id="u1", novel_id="n1", thread_key="tab"
        ))[0]

    async with factory() as db:
        with pytest.raises(queue.QueueLimitExceededError) as exc_info:
            await cmd.dispatch_command(
                db,
                command_id="full-cmd",
                user_id="u1",
                command_type="submit_input",
                payload={
                    "novel_id": "n1",
                    "thread_key": "tab",
                    "text": "队列满时不应保留",
                    "snapshot": {"prose_text": "满队正文"},
                },
                limits=limits,
                now=_t(5),
            )
        assert exc_info.value.queue_limit == 2
        mapped = cmd.command_error_to_dict(exc_info.value)
        assert mapped["ok"] is False
        assert mapped["code"] == "queue_full"
        assert mapped["details"]["queue_limit"] == 2
        await db.rollback()
        assert await repo.get_command(db, "full-cmd") is None
        assert await _count(db, AgentInbox) == 2
        assert await _count(db, AgentMessage) == 0
        assert await _count(db, AgentRun) == 0

    async with factory() as db:
        await queue.remove_inbox_item(
            db, inbox_id=first_item.id, user_id="u1", limits=limits, now=_t(6)
        )
        await db.commit()
        remaining = await repo.list_inbox_items(
            db, user_id="u1", novel_id="n1", thread_key="tab"
        )
        assert len(remaining) == 1
        remaining_item_id = remaining[0].id

    # 同一 command id 在条件满足后可重试成功（失败不留占位）
    async with factory() as db:
        receipt = await cmd.dispatch_command(
            db,
            command_id="full-cmd",
            user_id="u1",
            command_type="submit_input",
            payload={
                "novel_id": "n1",
                "thread_key": "tab",
                "text": "现在可以了",
                "snapshot": {"prose_text": "满队正文"},
            },
            limits=limits,
            now=_t(7),
        )
        await db.commit()
        assert receipt.result["outcome"] == "accepted"
        # submit_input 不在请求内出队：两条都 queued，等 worker 调度。
        assert receipt.result["run_id"] is None
        assert receipt.result["dispatch"] is None
        assert receipt.result["message_id"] is not None
        assert await _count(db, AgentRun) == 0
        # worker 调度时先派发此前留下的队首项；新提交仍排队。
        dispatched = await queue.dispatch_available(
            db, user_id="u1", limits=limits, now=_t(8)
        )
        assert len(dispatched) == 1
        assert dispatched[0].item is not None
        assert dispatched[0].item.id == remaining_item_id
        assert dispatched[0].run is not None
        await db.commit()
        pending = await repo.list_inbox_items(
            db, user_id="u1", novel_id="n1", thread_key="tab"
        )
        assert len(pending) == 1 and pending[0].id == receipt.result["inbox_id"]
        assert pending[0].status == "queued"
        assert await _count(db, AgentRun) == 1
        assert await _count(db, AgentCommand) == 1


def test_submit_input_queue_full_rolls_back_and_same_id_can_retry(tmp_path):
    _run(tmp_path, _queue_full_scenario)


async def _fence_blocked_submit_scenario(factory):
    sid = await _seed_session(factory)
    async with factory() as db:
        await fence.acquire_fence(
            db,
            scope_type="user",
            scope_id="u1",
            kind=fence.FENCE_KIND_BACKUP_RESTORE,
            owner="test",
            cancel_active_runs=False,
            now=_t(1),
        )
        await db.commit()
    payload = {
        "novel_id": "n1",
        "thread_key": "tab",
        "session_id": sid,
        "text": "维护期间拒绝",
    }
    async with factory() as db:
        with pytest.raises(queue.QueueMaintenanceBlockedError):
            await cmd.dispatch_command(
                db,
                command_id="fenced-1",
                user_id="u1",
                command_type="submit_input",
                payload=payload,
                now=_t(2),
            )
        await db.rollback()
        assert await repo.get_command(db, "fenced-1") is None
        assert await _count(db, AgentInbox) == 0
        assert await _count(db, AgentMessage) == 0
        assert await _count(db, AgentRun) == 0
    async with factory() as db:
        await fence.release_fence(
            db,
            scope_type="user",
            scope_id="u1",
            auto_dispatch=False,
            now=_t(3),
        )
        await db.commit()
    async with factory() as db:
        receipt = await cmd.dispatch_command(
            db,
            command_id="fenced-1",
            user_id="u1",
            command_type="submit_input",
            payload=payload,
            now=_t(4),
        )
        await db.commit()
        assert receipt.result["outcome"] == "accepted"
        # fence 已释放：入队成功，仍由 worker 领取后才创建 run。
        assert receipt.result["status"] == "queued"
        assert receipt.result["run_id"] is None
        assert receipt.result["dispatch"] is None
        assert await _count(db, AgentRun) == 0
        dispatched = await queue.dispatch_available(db, user_id="u1", now=_t(5))
        assert len(dispatched) == 1 and dispatched[0].run is not None
        await db.commit()


def test_submit_input_blocked_by_maintenance_fence_leaves_no_residue(tmp_path):
    _run(tmp_path, _fence_blocked_submit_scenario)


async def _rollback_scenario(factory):
    sid = await _seed_session(factory)
    original = repo.append_message

    async def _boom(*args, **kwargs):
        raise RuntimeError("message write failed")

    async with factory() as db:
        repo.append_message = _boom
        try:
            with pytest.raises(RuntimeError):
                await cmd.dispatch_command(
                    db,
                    command_id="rb-1",
                    user_id="u1",
                    command_type="submit_input",
                    payload={
                        "novel_id": "n1",
                        "thread_key": "tab",
                        "session_id": sid,
                        "text": "事务失败回滚",
                    },
                    now=_t(1),
                )
        finally:
            repo.append_message = original
        await db.rollback()
        assert await _count(db, AgentInbox) == 0
        assert await _count(db, AgentRun) == 0
        assert await _count(db, AgentMessage) == 0
        assert await _count(db, AgentCommand) == 0
        thread = await repo.get_thread(db, "u1", "n1", "tab")
        assert thread is not None and thread.current_session_id == sid
        # 同一 command id 重试成功
        receipt = await cmd.dispatch_command(
            db,
            command_id="rb-1",
            user_id="u1",
            command_type="submit_input",
            payload={
                "novel_id": "n1",
                "thread_key": "tab",
                "session_id": sid,
                "text": "事务失败回滚",
            },
            now=_t(2),
        )
        await db.commit()
        assert receipt.result["outcome"] == "accepted"
        assert await _count(db, AgentMessage) == 1


def test_submit_input_failure_rolls_back_all_writes_and_claim(tmp_path):
    _run(tmp_path, _rollback_scenario)


async def _concurrent_duplicate_scenario(factory):
    sid = await _seed_session(factory)
    payload = {
        "novel_id": "n1",
        "thread_key": "tab",
        "session_id": sid,
        "text": "并发重复点击只执行一次",
        "snapshot": {"page": "write"},
    }

    async def _attempt(index: int):
        async with factory() as db:
            try:
                receipt = await cmd.dispatch_command(
                    db,
                    command_id="race-sub",
                    user_id="u1",
                    command_type="submit_input",
                    payload=payload,
                    now=_t(20 + index),
                )
                await db.commit()
                return (
                    "ok",
                    receipt.replayed,
                    receipt.result["inbox_id"],
                    receipt.result["run_id"],
                    receipt.result["message_id"],
                )
            except cmd.CommandInProgressError as exc:
                await db.rollback()
                return ("in_progress", str(exc))
            except Exception as exc:  # noqa: BLE001 - 并发断言要看到具体异常
                await db.rollback()
                return ("error", f"{type(exc).__name__}: {exc}")

    results = await asyncio.gather(_attempt(0), _attempt(1))
    oks = [row for row in results if row[0] == "ok"]
    assert len(oks) >= 1, results
    assert all(row[0] in ("ok", "in_progress") for row in results), results
    if len(oks) == 2:
        assert sorted(row[1] for row in oks) == [False, True], results
        assert oks[0][2:] == oks[1][2:], results
    async with factory() as db:
        assert await _count(db, AgentInbox) == 1
        # 命令入口只入队一次；run 由 worker 出队时创建。
        assert await _count(db, AgentRun) == 0
        assert await _count(db, AgentMessage) == 1
        assert await _count(db, AgentCommand) == 1
        dispatched = await queue.dispatch_available(db, user_id="u1", now=_t(30))
        assert len(dispatched) == 1 and dispatched[0].run is not None
        await db.commit()
        assert await _count(db, AgentRun) == 1


def test_concurrent_duplicate_command_executes_once(tmp_path):
    _run(tmp_path, _concurrent_duplicate_scenario)


# ── 3. cancel_run ────────────────────────────────────────────────────


async def _cancel_run_scenario(factory):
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
        message = await repo.append_message(
            db,
            sid,
            role="assistant",
            kind="tool_call",
            content="",
            run_id=run.id,
            user_id="u1",
        )
        ap = await approval.create_runtime_approval(
            db,
            run_id=run.id,
            user_id="u1",
            message_id=message.id,
            binding=_binding(),
            now=_t(1),
        )
        first = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            request_id="cancel-q1",
            payload_json={"prose_text": "q1"},
            auto_schedule=False,
            now=_t(2),
        )
        second = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            request_id="cancel-q2",
            payload_json={"prose_text": "q2"},
            auto_schedule=False,
            now=_t(3),
        )
        await db.commit()
        run_id, approval_id = run.id, ap.id
        item_ids = [first.item.id, second.item.id]

    async with factory() as db:
        receipt = await cmd.dispatch_command(
            db,
            command_id="cancel-1",
            user_id="u1",
            command_type="cancel_run",
            payload={"run_id": run_id},
            now=_t(5),
        )
        await db.commit()
        assert receipt.result["outcome"] == "cancelled"
        assert receipt.applied is True
        assert receipt.result["cancelled_approval_ids"] == [approval_id]
        assert set(receipt.result["transitioned_item_ids"]) == set(item_ids)
        assert receipt.result["summary"]["queue_state"] == "paused"
        assert receipt.result["summary"]["queue_reason"] == "user_stop"
        run = await repo.get_run(db, run_id)
        assert run.status == "cancelled" and run.status_reason == "user_stop"
        ap = await approval.get_approval(db, approval_id)
        assert ap.status == "cancelled"
        for item_id in item_ids:
            item = await repo.get_inbox_item(db, item_id, user_id="u1")
            assert item.status == "paused"
            assert item.status_reason == "user_stop"
        events = await repo.read_session_events(db, sid, limit=500)
        types = [row.type for row in events.events]
        assert types.count("run.terminal") == 1
        assert types.count("approval.cancelled") == 1
        event_count = len(events.events)

    async with factory() as db:
        replay = await cmd.dispatch_command(
            db,
            command_id="cancel-1",
            user_id="u1",
            command_type="cancel_run",
            payload={"run_id": run_id},
            now=_t(6),
        )
        await db.commit()
        assert replay.replayed is True
        assert replay.result == receipt.result
        events = await repo.read_session_events(db, sid, limit=500)
        assert len(events.events) == event_count
        again = await cmd.dispatch_command(
            db,
            command_id="cancel-2",
            user_id="u1",
            command_type="cancel_run",
            payload={"run_id": run_id},
            now=_t(7),
        )
        await db.commit()
        assert again.result["outcome"] == "already_terminal"
        assert again.applied is False
        events = await repo.read_session_events(db, sid, limit=500)
        assert len(events.events) == event_count

    # 他人的 run 不能被当成本人的取消：不泄漏、不写占位
    async with factory() as db:
        with pytest.raises(repo.AgentNotFoundError):
            await cmd.dispatch_command(
                db,
                command_id="cancel-u2",
                user_id="u2",
                command_type="cancel_run",
                payload={"run_id": run_id},
                now=_t(8),
            )
        await db.rollback()
        assert await repo.get_command(db, "cancel-u2") is None
        run = await repo.get_run(db, run_id)
        assert run.status == "cancelled"


def test_cancel_run_terminalizes_pauses_queue_cancels_approval_and_is_idempotent(tmp_path):
    _run(tmp_path, _cancel_run_scenario)


# ── 4. approve / deny ────────────────────────────────────────────────


async def _approval_command_scenario(factory):
    env = await _seed_approval_env(factory)
    async with factory() as db:
        before_events = await _count(db, AgentEvent)
        receipt = await cmd.dispatch_command(
            db,
            command_id="approve-1",
            user_id="u1",
            command_type="approve",
            payload={"approval_id": env["approval_id"]},
            now=_t(2),
        )
        await db.commit()
        assert receipt.result["outcome"] == "applied"
        assert receipt.result["status"] == "approved"
        assert receipt.applied is True
        ap = await approval.get_approval(db, env["approval_id"])
        assert ap.status == "approved" and ap.decided_by == "u1"
        assert await _count(db, AgentEvent) == before_events + 1
        event_count = await _count(db, AgentEvent)

    async with factory() as db:
        replay = await cmd.dispatch_command(
            db,
            command_id="approve-1",
            user_id="u1",
            command_type="approve",
            payload={"approval_id": env["approval_id"]},
            now=_t(3),
        )
        await db.commit()
        assert replay.replayed is True
        assert replay.result == receipt.result
        assert await _count(db, AgentEvent) == event_count
        # 新 command id 重复批准：终态幂等，不再写事件
        again = await cmd.dispatch_command(
            db,
            command_id="approve-2",
            user_id="u1",
            command_type="approve",
            payload={"approval_id": env["approval_id"]},
            now=_t(4),
        )
        await db.commit()
        assert again.result["outcome"] == "already_processed"
        assert again.applied is False
        assert await _count(db, AgentEvent) == event_count
        # 别人的审批不可见/不可操作
        with pytest.raises(approval.ApprovalNotFoundError):
            await cmd.dispatch_command(
                db,
                command_id="approve-u2",
                user_id="u2",
                command_type="approve",
                payload={"approval_id": env["approval_id"]},
                now=_t(5),
            )
        await db.rollback()
        assert await repo.get_command(db, "approve-u2") is None

    # deny
    deny_id = await _add_runtime_approval(factory, env)
    async with factory() as db:
        before = await _count(db, AgentEvent)
        denied = await cmd.dispatch_command(
            db,
            command_id="deny-1",
            user_id="u1",
            command_type="deny",
            payload={"approval_id": deny_id, "reason": "不批准本次写入"},
            now=_t(6),
        )
        await db.commit()
        assert denied.result["outcome"] == "applied"
        assert denied.result["status"] == "denied"
        assert await _count(db, AgentEvent) == before + 1
        ap = await approval.get_approval(db, deny_id)
        assert ap.status == "denied"
    async with factory() as db:
        replay = await cmd.dispatch_command(
            db,
            command_id="deny-1",
            user_id="u1",
            command_type="deny",
            payload={"approval_id": deny_id, "reason": "不批准本次写入"},
            now=_t(7),
        )
        assert replay.replayed is True
        replay2 = await cmd.dispatch_command(
            db,
            command_id="deny-2",
            user_id="u1",
            command_type="deny",
            payload={"approval_id": deny_id},
            now=_t(8),
        )
        assert replay2.result["outcome"] == "already_processed"
        assert replay2.applied is False

    # legacy 历史审批只读：批准被拒绝且不留下占位
    async with factory() as db:
        db.add(
            AgentApproval(
                id="legacy-approval",
                user_id="u1",
                novel_id="n1",
                thread_key="tab",
                session_id=env["session_id"],
                message_id=env["message_id"],
                run_id=None,
                tool_name="update_chapter",
                status="pending",
                origin="legacy_import",
                legacy_status="pending",
            )
        )
        await db.commit()
    async with factory() as db:
        with pytest.raises(approval.LegacyApprovalReadOnlyError):
            await cmd.dispatch_command(
                db,
                command_id="approve-legacy",
                user_id="u1",
                command_type="approve",
                payload={"approval_id": "legacy-approval"},
                now=_t(9),
            )
        await db.rollback()
        assert await repo.get_command(db, "approve-legacy") is None


def test_approve_deny_idempotent_cross_user_and_legacy_readonly(tmp_path):
    _run(tmp_path, _approval_command_scenario)


async def _approve_busy_snapshot_retry_scenario(factory, monkeypatch):
    """模拟 gate 在命令首个 SELECT 后提交写：WAL 快照冲突应自动回滚重试。"""
    env = await _seed_approval_env(factory)
    original_get_command = cmd.repo.get_command
    state = {"raced": False, "calls": 0}

    async def racing_get_command(db, command_id):
        row = await original_get_command(db, command_id)
        if command_id == "approve-busy-race":
            state["calls"] += 1
            # 第 1 次是 dispatch 的首个 SELECT；第 2 次在 claim_command 的
            # SAVEPOINT 内。模拟 gate/waiter 在该读快照之后提交写事务。
            if state["calls"] == 2 and not state["raced"]:
                state["raced"] = True
                async with factory() as other:
                    await repo.append_event(
                        other,
                        env["session_id"],
                        event_type="test.race_writer",
                        payload_json={"interleaved": True},
                        user_id="u1",
                    )
                    await other.commit()
        return row

    monkeypatch.setattr(cmd.repo, "get_command", racing_get_command)
    attempts: list[int] = []
    original_once = cmd._dispatch_command_once

    async def counting_once(*args, **kwargs):
        attempts.append(1)
        return await original_once(*args, **kwargs)

    monkeypatch.setattr(cmd, "_dispatch_command_once", counting_once)
    async with factory() as db:
        receipt = await cmd.dispatch_command(
            db,
            command_id="approve-busy-race",
            user_id="u1",
            command_type="approve",
            payload={"approval_id": env["approval_id"]},
            now=_t(3),
        )
        await db.commit()
        assert receipt.replayed is False
        assert receipt.result["status"] == "approved"
    assert state["raced"] is True
    assert len(attempts) >= 2
    async with factory() as db:
        row = await approval.get_approval(db, env["approval_id"])
        assert row is not None and row.status == "approved"
        assert (
            int(
                (
                    await db.scalar(
                        select(func.count())
                        .select_from(AgentCommand)
                        .where(
                            AgentCommand.command_id == "approve-busy-race"
                        )
                    )
                )
                or 0
            )
            == 1
        )
        decided = list(
            (
                await db.scalars(
                    select(AgentEvent).where(
                        AgentEvent.session_id == env["session_id"],
                        AgentEvent.type == "approval.decided",
                    )
                )
            ).all()
        )
        assert len(decided) == 1
        command = await repo.get_command(db, "approve-busy-race")
        assert command is not None and command.result_json


def test_approve_retries_busy_snapshot_after_concurrent_waiter_write(
    tmp_path, monkeypatch
):
    _run(
        tmp_path,
        lambda factory: _approve_busy_snapshot_retry_scenario(
            factory, monkeypatch
        ),
    )


# ── 5. queue_edit / queue_remove ─────────────────────────────────────


async def _queue_edit_remove_scenario(factory):
    async with factory() as db:
        enqueued = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            request_id="qe-1",
            payload_json={"page": "write"},
            auto_schedule=False,
            now=_t(1),
        )
        await db.commit()
        inbox_id = enqueued.item.id

    async with factory() as db:
        edited = await cmd.dispatch_command(
            db,
            command_id="edit-1",
            user_id="u1",
            command_type="queue_edit",
            payload={
                "inbox_id": inbox_id,
                "snapshot": {"page": "outline", "prose_text": "编辑后的队列正文"},
            },
            now=_t(2),
        )
        await db.commit()
        assert edited.result["outcome"] == "edited"
        assert edited.result["applied"] is True
        assert edited.result["status"] == "queued"
        item = await repo.get_inbox_item(db, inbox_id, user_id="u1")
        assert item.position == enqueued.item.position
        assert json.loads(item.payload_json)["prose_text"] == "编辑后的队列正文"
        assert await _count(db, AgentInbox) == 1
        event_count = await _count(db, AgentScopeEvent)

    async with factory() as db:
        replay = await cmd.dispatch_command(
            db,
            command_id="edit-1",
            user_id="u1",
            command_type="queue_edit",
            payload={
                "inbox_id": inbox_id,
                "snapshot": {"page": "outline", "prose_text": "编辑后的队列正文"},
            },
            now=_t(3),
        )
        await db.commit()
        assert replay.replayed is True
        assert replay.result == edited.result
        assert await _count(db, AgentScopeEvent) == event_count
        # 别人的队列项不可见
        with pytest.raises(repo.AgentNotFoundError):
            await cmd.dispatch_command(
                db,
                command_id="edit-u2",
                user_id="u2",
                command_type="queue_edit",
                payload={"inbox_id": inbox_id, "snapshot": {"page": "x"}},
                now=_t(4),
            )
        await db.rollback()
        assert await repo.get_command(db, "edit-u2") is None

    async with factory() as db:
        removed = await cmd.dispatch_command(
            db,
            command_id="remove-1",
            user_id="u1",
            command_type="queue_remove",
            payload={"inbox_id": inbox_id},
            now=_t(5),
        )
        await db.commit()
        assert removed.result["outcome"] == "removed"
        assert removed.result["applied"] is True
        item = await repo.get_inbox_item(db, inbox_id, user_id="u1")
        assert item.status == "removed" and item.payload_json == "{}"
        assert await repo.queue_depth(
            db, user_id="u1", novel_id="n1", thread_key="tab"
        ) == 0

    async with factory() as db:
        replay = await cmd.dispatch_command(
            db,
            command_id="remove-1",
            user_id="u1",
            command_type="queue_remove",
            payload={"inbox_id": inbox_id},
            now=_t(6),
        )
        await db.commit()
        assert replay.replayed is True
        again = await cmd.dispatch_command(
            db,
            command_id="remove-2",
            user_id="u1",
            command_type="queue_remove",
            payload={"inbox_id": inbox_id},
            now=_t(7),
        )
        await db.commit()
        assert again.result["outcome"] == "already_removed"
        assert again.applied is False
        # 已移除项不能再编辑；失败不残留命令占位
        with pytest.raises(queue.QueueItemStateError):
            await cmd.dispatch_command(
                db,
                command_id="edit-removed",
                user_id="u1",
                command_type="queue_edit",
                payload={"inbox_id": inbox_id, "snapshot": {"page": "x"}},
                now=_t(8),
            )
        await db.rollback()
        assert await repo.get_command(db, "edit-removed") is None

    # 已 consumed 的队列项不能编辑
    async with factory() as db:
        consumed = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            request_id="qe-consumed",
            payload_json={"page": "write"},
            now=_t(9),
        )
        await db.commit()
        consumed_id = consumed.item.id
        assert consumed.run is not None
    async with factory() as db:
        with pytest.raises(queue.QueueItemStateError):
            await cmd.dispatch_command(
                db,
                command_id="edit-consumed",
                user_id="u1",
                command_type="queue_edit",
                payload={"inbox_id": consumed_id, "snapshot": {"page": "x"}},
                now=_t(10),
            )
        await db.rollback()
        assert await repo.get_command(db, "edit-consumed") is None


def test_queue_edit_remove_idempotent_scope_and_terminal_states(tmp_path):
    _run(tmp_path, _queue_edit_remove_scenario)


# ── 6. continue_one / continue_all ───────────────────────────────────


async def _continue_one_scenario(factory):
    await _seed_paused_queue(factory, count_items=3, thread="tab")
    async with factory() as db:
        before_runs = await _count(db, AgentRun)
        receipt = await cmd.dispatch_command(
            db,
            command_id="cont-one-1",
            user_id="u1",
            command_type="continue_one",
            payload={"novel_id": "n1", "thread_key": "tab"},
            now=_t(11),
        )
        await db.commit()
        assert receipt.result["outcome"] == "continued"
        assert receipt.applied is True
        assert receipt.result["run_id"] is not None
        assert len(receipt.result["released_item_ids"]) == 1
        assert await _count(db, AgentRun) == before_runs + 1
        active = await repo.get_active_run(db, "u1", "n1", "tab")
        assert active is not None and active.id == receipt.result["run_id"]
        pending = await repo.list_inbox_items(
            db, user_id="u1", novel_id="n1", thread_key="tab"
        )
        # 初始 run 的首条已 consumed；队首那一条也被本次继续消费，只剩一条 paused
        assert len(pending) == 1
        assert all(item.status == "paused" for item in pending)
        assert all(item.status_reason == "user_stop" for item in pending)

    async with factory() as db:
        runs_before = await _count(db, AgentRun)
        replay = await cmd.dispatch_command(
            db,
            command_id="cont-one-1",
            user_id="u1",
            command_type="continue_one",
            payload={"novel_id": "n1", "thread_key": "tab"},
            now=_t(12),
        )
        await db.commit()
        assert replay.replayed is True
        assert replay.result == receipt.result
        assert await _count(db, AgentRun) == runs_before
        # 有活跃 run 时新的继续命令被拒且不残留占位
        with pytest.raises(queue.QueueActiveRunError):
            await cmd.dispatch_command(
                db,
                command_id="cont-one-2",
                user_id="u1",
                command_type="continue_one",
                payload={"novel_id": "n1", "thread_key": "tab"},
                now=_t(13),
            )
        await db.rollback()
        assert await repo.get_command(db, "cont-one-2") is None
        assert await _count(db, AgentRun) == runs_before


def test_continue_one_releases_only_front_and_replay_does_not_relaunch(tmp_path):
    _run(tmp_path, _continue_one_scenario)


async def _continue_all_scenario(factory):
    await _seed_paused_queue(factory, count_items=3, thread="tab-all")
    async with factory() as db:
        receipt = await cmd.dispatch_command(
            db,
            command_id="cont-all-1",
            user_id="u1",
            command_type="continue_all",
            payload={"novel_id": "n1", "thread_key": "tab-all"},
            now=_t(11),
        )
        await db.commit()
        assert receipt.result["outcome"] == "continued"
        # 首条早先已 consumed；本次释放并调度剩余 2 条 pending 项
        assert len(receipt.result["released_item_ids"]) == 2
        assert receipt.result["run_id"] is not None
        assert receipt.result["summary"]["queue_state"] == "queued"
        assert receipt.result["summary"]["paused_count"] == 0
        pending = await repo.list_inbox_items(
            db, user_id="u1", novel_id="n1", thread_key="tab-all"
        )
        assert [item.status for item in pending] == ["queued"]
        assert await repo.count_active_runs(db, user_id="u1", novel_id="n1") == 1

    async with factory() as db:
        runs_before = await _count(db, AgentRun)
        replay = await cmd.dispatch_command(
            db,
            command_id="cont-all-1",
            user_id="u1",
            command_type="continue_all",
            payload={"novel_id": "n1", "thread_key": "tab-all"},
            now=_t(12),
        )
        await db.commit()
        assert replay.replayed is True
        assert replay.result == receipt.result
        assert await _count(db, AgentRun) == runs_before
        with pytest.raises(queue.QueueActiveRunError):
            await cmd.dispatch_command(
                db,
                command_id="cont-all-2",
                user_id="u1",
                command_type="continue_all",
                payload={"novel_id": "n1", "thread_key": "tab-all"},
                now=_t(13),
            )
        await db.rollback()
        assert await repo.get_command(db, "cont-all-2") is None


def test_continue_all_releases_all_and_is_idempotent(tmp_path):
    _run(tmp_path, _continue_all_scenario)


# ── 7. /new ──────────────────────────────────────────────────────────


async def _new_scenario(factory):
    sid = await _seed_session(factory)
    async with factory() as db:
        await repo.append_message(
            db, sid, role="user", content="旧会话消息", user_id="u1"
        )
        await db.commit()
    async with factory() as db:
        before_sessions = await _count(db, AgentSession)
        receipt = await cmd.dispatch_command(
            db,
            command_id="new-1",
            user_id="u1",
            command_type="/new",
            payload={"novel_id": "n1", "thread_key": "tab"},
            now=_t(1),
        )
        await db.commit()
        assert receipt.command_type == "new"
        assert receipt.result["outcome"] == "created"
        assert receipt.applied is True
        assert receipt.result["session_id"] != sid
        assert receipt.result["previous_session_id"] == sid
        assert receipt.result["current_session_id"] == receipt.result["session_id"]
        assert await _count(db, AgentSession) == before_sessions + 1
        thread = await repo.get_thread(db, "u1", "n1", "tab")
        assert thread.current_session_id == receipt.result["session_id"]
        old = await repo.get_session(db, sid)
        assert old.archived_at is not None
        new_sid = receipt.result["session_id"]
        new_messages = await repo.list_messages(db, new_sid)
        assert new_messages.messages == []
        # 旧会话消息未删除
        old_messages = await repo.list_messages(db, sid)
        assert [m.content for m in old_messages.messages] == ["旧会话消息"]
        row = await repo.get_command(db, "new-1")
        assert row.type == "new"

    async with factory() as db:
        sessions_before = await _count(db, AgentSession)
        replay = await cmd.dispatch_command(
            db,
            command_id="new-1",
            user_id="u1",
            command_type="/new",
            payload={"novel_id": "n1", "thread_key": "tab"},
            now=_t(2),
        )
        await db.commit()
        assert replay.replayed is True
        assert replay.result == receipt.result
        assert await _count(db, AgentSession) == sessions_before


def test_new_creates_session_switches_current_and_replays(tmp_path):
    _run(tmp_path, _new_scenario)


async def _new_guards_scenario(factory):
    # 活跃 run 守卫
    busy_sid = await _seed_session(factory, thread="busy")
    async with factory() as db:
        run = await repo.create_run(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="busy",
            session_id=busy_sid,
            now=_t(0),
        )
        await db.commit()
        run_id = run.id
    async with factory() as db:
        with pytest.raises(cmd.CommandRejectedError) as exc_info:
            await cmd.dispatch_command(
                db,
                command_id="new-busy",
                user_id="u1",
                command_type="new",
                payload={"novel_id": "n1", "thread_key": "busy"},
                now=_t(1),
            )
        assert exc_info.value.code == "active_run"
        assert exc_info.value.details["active_run_id"] == run_id
        await db.rollback()
        assert await repo.get_command(db, "new-busy") is None
        thread = await repo.get_thread(db, "u1", "n1", "busy")
        assert thread.current_session_id == busy_sid
        sessions = await repo.list_sessions(
            db, user_id="u1", novel_id="n1", thread_key="busy"
        )
        assert len(sessions) == 1

    # 待处理队列（queued）守卫；移除后可重试同一 command id
    queue_sid = await _seed_session(factory, thread="queued-thread")
    async with factory() as db:
        enqueued = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="queued-thread",
            session_id=queue_sid,
            request_id="new-queue-item",
            payload_json={"page": "write"},
            auto_schedule=False,
            now=_t(2),
        )
        await db.commit()
        item_id = enqueued.item.id
    async with factory() as db:
        with pytest.raises(cmd.CommandRejectedError) as exc_info:
            await cmd.dispatch_command(
                db,
                command_id="new-queue",
                user_id="u1",
                command_type="new",
                payload={"novel_id": "n1", "thread_key": "queued-thread"},
                now=_t(3),
            )
        assert exc_info.value.code == "queue_not_empty"
        assert exc_info.value.details["pending_count"] == 1
        await db.rollback()
        assert await repo.get_command(db, "new-queue") is None
        sessions = await repo.list_sessions(
            db, user_id="u1", novel_id="n1", thread_key="queued-thread"
        )
        assert len(sessions) == 1
    async with factory() as db:
        await queue.remove_inbox_item(
            db, inbox_id=item_id, user_id="u1", now=_t(4)
        )
        await db.commit()
    async with factory() as db:
        receipt = await cmd.dispatch_command(
            db,
            command_id="new-queue",
            user_id="u1",
            command_type="new",
            payload={"novel_id": "n1", "thread_key": "queued-thread"},
            now=_t(5),
        )
        await db.commit()
        assert receipt.result["outcome"] == "created"
        assert receipt.result["previous_session_id"] == queue_sid


def test_new_rejects_active_run_or_pending_queue_without_state_change(tmp_path):
    _run(tmp_path, _new_guards_scenario)


# ── 8. continue_session ──────────────────────────────────────────────


async def _continue_session_scenario(factory):
    async with factory() as db:
        first = await repo.create_session(
            db, user_id="u1", novel_id="n1", thread_key="tab",
            make_current=True, now=_t(0),
        )
        second = await repo.create_session(
            db, user_id="u1", novel_id="n1", thread_key="tab",
            make_current=False, now=_t(1),
        )
        await db.commit()
        first_id, second_id = first.id, second.id

    async with factory() as db:
        receipt = await cmd.dispatch_command(
            db,
            command_id="cs-1",
            user_id="u1",
            command_type="continue_session",
            payload={"session_id": second_id},
            now=_t(2),
        )
        await db.commit()
        assert receipt.result["outcome"] == "switched"
        assert receipt.applied is True
        assert receipt.result["previous_session_id"] == first_id
        assert receipt.result["current_session_id"] == second_id
        thread = await repo.get_thread(db, "u1", "n1", "tab")
        assert thread.current_session_id == second_id
        old = await repo.get_session(db, first_id)
        assert old.archived_at is not None

    async with factory() as db:
        replay = await cmd.dispatch_command(
            db,
            command_id="cs-1",
            user_id="u1",
            command_type="continue_session",
            payload={"session_id": second_id},
            now=_t(3),
        )
        assert replay.replayed is True
        assert replay.result == receipt.result
        already = await cmd.dispatch_command(
            db,
            command_id="cs-2",
            user_id="u1",
            command_type="continue_session",
            payload={"session_id": second_id},
            now=_t(4),
        )
        await db.commit()
        assert already.result["outcome"] == "already_current"
        assert already.applied is False
        # 陈旧 expected 版本 → 拒绝并提示刷新，不改指针、不残留占位
        with pytest.raises(cmd.CommandRejectedError) as exc_info:
            await cmd.dispatch_command(
                db,
                command_id="cs-stale",
                user_id="u1",
                command_type="continue_session",
                payload={
                    "session_id": first_id,
                    "expected_current_session_id": first_id,
                },
                now=_t(5),
            )
        assert exc_info.value.code == "current_session_changed"
        await db.rollback()
        assert await repo.get_command(db, "cs-stale") is None
        thread = await repo.get_thread(db, "u1", "n1", "tab")
        assert thread.current_session_id == second_id

    # 活跃 run 守卫（线程级，跨 session）
    async with factory() as db:
        run = await repo.create_run(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            session_id=second_id,
            now=_t(6),
        )
        await db.commit()
        run_id = run.id
    async with factory() as db:
        with pytest.raises(cmd.CommandRejectedError) as exc_info:
            await cmd.dispatch_command(
                db,
                command_id="cs-busy",
                user_id="u1",
                command_type="continue_session",
                payload={"session_id": first_id},
                now=_t(7),
            )
        assert exc_info.value.code == "thread_not_idle"
        assert exc_info.value.details["active_run_id"] == run_id
        await db.rollback()
        assert await repo.get_command(db, "cs-busy") is None
        thread = await repo.get_thread(db, "u1", "n1", "tab")
        assert thread.current_session_id == second_id
    # 待处理队列同样守卫
    async with factory() as db:
        enqueued = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            session_id=second_id,
            request_id="cs-q1",
            payload_json={"page": "write"},
            auto_schedule=False,
            now=_t(8),
        )
        await db.commit()
        item_id = enqueued.item.id
    async with factory() as db:
        with pytest.raises(cmd.CommandRejectedError) as exc_info:
            await cmd.dispatch_command(
                db,
                command_id="cs-queue",
                user_id="u1",
                command_type="continue_session",
                payload={"session_id": first_id},
                now=_t(9),
            )
        assert exc_info.value.code == "thread_not_idle"
        assert exc_info.value.details["pending_count"] == 1
        await db.rollback()
        assert await repo.get_command(db, "cs-queue") is None
    # 清理队列与当前 run 后可继续
    async with factory() as db:
        await queue.remove_inbox_item(
            db, inbox_id=item_id, user_id="u1", now=_t(10)
        )
        await queue.apply_run_outcome(
            db,
            run_id=run_id,
            status="cancelled",
            status_reason="user_stop",
            now=_t(11),
        )
        await db.commit()
    async with factory() as db:
        receipt2 = await cmd.dispatch_command(
            db,
            command_id="cs-3",
            user_id="u1",
            command_type="continue_session",
            payload={"session_id": first_id, "expected_current_session_id": second_id},
            now=_t(12),
        )
        await db.commit()
        assert receipt2.result["outcome"] == "switched"
        thread = await repo.get_thread(db, "u1", "n1", "tab")
        assert thread.current_session_id == first_id

    # 别人的会话不可继续
    async with factory() as db:
        with pytest.raises(repo.SessionUnavailableError):
            await cmd.dispatch_command(
                db,
                command_id="cs-u2",
                user_id="u2",
                command_type="continue_session",
                payload={"session_id": first_id},
                now=_t(13),
            )
        await db.rollback()
        assert await repo.get_command(db, "cs-u2") is None


def test_continue_session_guards_cas_replay_and_scope_isolation(tmp_path):
    _run(tmp_path, _continue_session_scenario)


async def _continue_session_cleared_scenario(factory):
    async with factory() as db:
        first = await repo.create_session(
            db, user_id="u1", novel_id="n1", thread_key="tab",
            make_current=True, now=_t(0),
        )
        second = await repo.create_session(
            db, user_id="u1", novel_id="n1", thread_key="tab",
            make_current=False, now=_t(1),
        )
        await db.commit()
        first_id, second_id = first.id, second.id
    async with factory() as db:
        cleared = await cmd.dispatch_command(
            db,
            command_id="clear-pre",
            user_id="u1",
            command_type="clear_archived_session",
            payload={"session_id": second_id},
            now=_t(2),
        )
        await db.commit()
        assert cleared.result["outcome"] == "cleared"
    async with factory() as db:
        with pytest.raises(repo.SessionUnavailableError):
            await cmd.dispatch_command(
                db,
                command_id="cs-cleared",
                user_id="u1",
                command_type="continue_session",
                payload={"session_id": second_id},
                now=_t(3),
            )
        await db.rollback()
        assert await repo.get_command(db, "cs-cleared") is None
        thread = await repo.get_thread(db, "u1", "n1", "tab")
        assert thread.current_session_id == first_id


def test_continue_session_rejects_cleared_session(tmp_path):
    _run(tmp_path, _continue_session_cleared_scenario)


# ── 9. clear_archived_session ────────────────────────────────────────


async def _clear_archived_scenario(factory):
    async with factory() as db:
        first = await repo.create_session(
            db, user_id="u1", novel_id="n1", thread_key="tab",
            make_current=True, now=_t(0),
        )
        second = await repo.create_session(
            db, user_id="u1", novel_id="n1", thread_key="tab",
            make_current=False, now=_t(1),
        )
        await db.commit()
        first_id, second_id = first.id, second.id
    async with factory() as db:
        await repo.append_message(
            db, first_id, role="user", content="当前会话消息", user_id="u1"
        )
        await repo.append_message(
            db, second_id, role="user", content="归档会话消息", user_id="u1"
        )
        run = await repo.create_run(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            session_id=first_id,
            now=_t(2),
        )
        await db.commit()
        run_id = run.id

    async with factory() as db:
        receipt = await cmd.dispatch_command(
            db,
            command_id="clear-1",
            user_id="u1",
            command_type="clear_archived_session",
            payload={"session_id": second_id},
            now=_t(3),
        )
        await db.commit()
        assert receipt.result["outcome"] == "cleared"
        assert receipt.result["applied"] is True
        assert receipt.result["cleared"] is True
        assert receipt.result["deleted_counts"]["agent_messages"] == 1
        session = await repo.get_session(db, second_id)
        assert session.cleared_at is not None
        assert await _count(db, AgentMessage) == 1
        current_messages = await repo.list_messages(db, first_id)
        assert [m.content for m in current_messages.messages] == ["当前会话消息"]
        # 清空归档不取消当前 run
        active = await repo.get_run(db, run_id)
        assert active.status == "running"
        listed = await repo.list_sessions(
            db, user_id="u1", novel_id="n1", thread_key="tab"
        )
        assert [row.id for row in listed] == [first_id]

    async with factory() as db:
        replay = await cmd.dispatch_command(
            db,
            command_id="clear-1",
            user_id="u1",
            command_type="clear_archived_session",
            payload={"session_id": second_id},
            now=_t(4),
        )
        await db.commit()
        assert replay.replayed is True
        assert replay.result == receipt.result
        again = await cmd.dispatch_command(
            db,
            command_id="clear-2",
            user_id="u1",
            command_type="clear_archived_session",
            payload={"session_id": second_id},
            now=_t(5),
        )
        await db.commit()
        assert again.result["outcome"] == "already_cleared"
        assert again.applied is False
        # 当前会话不可清空
        with pytest.raises(book_cleanup_service_error()):
            await cmd.dispatch_command(
                db,
                command_id="clear-current",
                user_id="u1",
                command_type="clear_archived_session",
                payload={"session_id": first_id},
                now=_t(6),
            )
        await db.rollback()
        assert await repo.get_command(db, "clear-current") is None
        session = await repo.get_session(db, first_id)
        assert session.cleared_at is None

    async with factory() as db:
        with pytest.raises(book_cleanup_service_error()):
            await cmd.dispatch_command(
                db,
                command_id="clear-u2",
                user_id="u2",
                command_type="clear_archived_session",
                payload={"session_id": second_id},
                now=_t(7),
            )
        await db.rollback()
        assert await repo.get_command(db, "clear-u2") is None


def book_cleanup_service_error():
    """延迟导入清理服务的异常类型，避免测试模块顶部过多导入。"""
    from assistant import agent_book_cleanup_service as service

    return (service.SessionClearNotAllowedError, service.SessionClearNotFoundError)


def test_clear_archived_session_guards_idempotent_and_keeps_current(tmp_path):
    _run(tmp_path, _clear_archived_scenario)


async def _clear_archived_fenced_scenario(factory):
    async with factory() as db:
        current = await repo.create_session(
            db, user_id="u1", novel_id="n1", thread_key="tab",
            make_current=True, now=_t(0),
        )
        archived = await repo.create_session(
            db, user_id="u1", novel_id="n1", thread_key="tab",
            make_current=False, now=_t(1),
        )
        await repo.append_message(
            db, current.id, role="user", content="当前会话消息", user_id="u1"
        )
        await repo.append_message(
            db, archived.id, role="user", content="归档会话消息", user_id="u1"
        )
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
        archived_id = archived.id

    async with factory() as db:
        with pytest.raises(queue.QueueMaintenanceBlockedError):
            await cmd.dispatch_command(
                db,
                command_id="clear-fenced",
                user_id="u1",
                command_type="clear_archived_session",
                payload={"session_id": archived_id},
                now=_t(3),
            )
        await db.rollback()
        assert await repo.get_command(db, "clear-fenced") is None
        assert await _count(db, AgentMessage) == 2
        session = await repo.get_session(db, archived_id)
        assert session.cleared_at is None

    async with factory() as db:
        await fence.release_fence(
            db,
            scope_type="user",
            scope_id="u1",
            auto_dispatch=False,
            now=_t(4),
        )
        await db.commit()
    async with factory() as db:
        receipt = await cmd.dispatch_command(
            db,
            command_id="clear-fenced",
            user_id="u1",
            command_type="clear_archived_session",
            payload={"session_id": archived_id},
            now=_t(5),
        )
        await db.commit()
        assert receipt.result["outcome"] == "cleared"
        session = await repo.get_session(db, archived_id)
        assert session.cleared_at is not None
        assert await _count(db, AgentMessage) == 1


def test_clear_archived_session_blocked_by_maintenance_fence(tmp_path):
    _run(tmp_path, _clear_archived_fenced_scenario)


# ── 10. /auth ────────────────────────────────────────────────────────


async def _auth_scenario(factory, monkeypatch):
    await _seed_novel(factory, "n1", "u1")
    monkeypatch.setattr(cmd, "is_max_member", lambda: True)
    async with factory() as db:
        queried = await cmd.dispatch_command(
            db,
            command_id="auth-query",
            user_id="u1",
            command_type="/auth",
            payload={"novel_id": "n1"},
            now=_t(1),
        )
        await db.commit()
        assert queried.result["outcome"] == "queried"
        assert queried.result["tier"] == "confirm_each"
        assert queried.applied is False
        assert await _count(db, AgentScopeEvent) == 0
        # 显式切到默认档 confirm_each 语义不变，不追加事件
        default_set = await cmd.dispatch_command(
            db,
            command_id="auth-default",
            user_id="u1",
            command_type="auth",
            payload={"novel_id": "n1", "tier": "confirm_each"},
            now=_t(1),
        )
        await db.commit()
        assert default_set.result["outcome"] == "unchanged"
        assert default_set.applied is False
        assert await _count(db, AgentScopeEvent) == 0
    async with factory() as db:
        changed = await cmd.dispatch_command(
            db,
            command_id="auth-1",
            user_id="u1",
            command_type="/auth",
            payload={"novel_id": "n1", "tier": "allow_book"},
            now=_t(2),
        )
        await db.commit()
        assert changed.command_type == "auth"
        assert changed.result["outcome"] == "changed"
        assert changed.result["applied"] is True
        assert changed.result["tier"] == "allow_book"
        assert changed.result["previous_tier"] == "confirm_each"
        assert await _count(db, AgentScopeEvent) == 1
        row = await repo.get_command(db, "auth-1")
        assert row.type == "auth" and row.novel_id == "n1"
        # 规范化：allow_all 语义别名与 allow_book 同 canonical payload
        alias_equal = await cmd.dispatch_command(
            db,
            command_id="auth-1",
            user_id="u1",
            command_type="/auth",
            payload={"novel_id": "n1", "tier": "allow_all"},
            now=_t(3),
        )
        assert alias_equal.replayed is True
        assert alias_equal.result == changed.result

    async with factory() as db:
        unchanged = await cmd.dispatch_command(
            db,
            command_id="auth-2",
            user_id="u1",
            command_type="auth",
            payload={"novel_id": "n1", "tier": "allow_book"},
            now=_t(4),
        )
        await db.commit()
        assert unchanged.result["outcome"] == "unchanged"
        assert unchanged.applied is False
        assert await _count(db, AgentScopeEvent) == 1
        lowered = await cmd.dispatch_command(
            db,
            command_id="auth-3",
            user_id="u1",
            command_type="auth",
            payload={"novel_id": "n1", "tier": "confirm_each"},
            now=_t(5),
        )
        await db.commit()
        assert lowered.result["outcome"] == "changed"
        assert lowered.result["tier"] == "confirm_each"
        assert await _count(db, AgentScopeEvent) == 2

    async with factory() as db:
        with pytest.raises(cmd.CommandValidationError):
            await cmd.dispatch_command(
                db,
                command_id="auth-bad",
                user_id="u1",
                command_type="auth",
                payload={"novel_id": "n1", "tier": "allow_everything"},
                now=_t(6),
            )
        with pytest.raises(cmd.CommandValidationError):
            await cmd.dispatch_command(
                db,
                command_id="auth-extra",
                user_id="u1",
                command_type="auth",
                payload={"novel_id": "n1", "tier": "allow_book", "extra": True},
                now=_t(7),
            )
        assert await repo.get_command(db, "auth-bad") is None
        # 别人的书不可切档/查询
        with pytest.raises(repo.AgentNotFoundError):
            await cmd.dispatch_command(
                db,
                command_id="auth-u2",
                user_id="u2",
                command_type="auth",
                payload={"novel_id": "n1", "tier": "allow_book"},
                now=_t(8),
            )
        await db.rollback()
        assert await repo.get_command(db, "auth-u2") is None
        assert await _count(db, AgentScopeEvent) == 2


def test_auth_query_switch_idempotent_and_validates_tier(tmp_path, monkeypatch):
    _run(tmp_path, lambda factory: _auth_scenario(factory, monkeypatch))


async def _auth_non_max_scenario(factory, monkeypatch):
    await _seed_novel(factory, "n1", "u1")
    async with factory() as db:
        await scope.set_book_grant(
            db, user_id="u1", novel_id="n1", tier="allow_book", now=_t(1)
        )
        await db.commit()
    monkeypatch.setattr(cmd, "is_max_member", lambda: False)

    async with factory() as db:
        queried = await cmd.dispatch_command(
            db,
            command_id="auth-nonmax-query",
            user_id="u1",
            command_type="auth",
            payload={"novel_id": "n1"},
            now=_t(2),
        )
        await db.commit()
        assert queried.result["tier"] == "allow_book"
        with pytest.raises(cmd.CommandRejectedError) as excinfo:
            await cmd.dispatch_command(
                db,
                command_id="auth-nonmax-set",
                user_id="u1",
                command_type="auth",
                payload={"novel_id": "n1", "tier": "allow_book"},
                now=_t(3),
            )
        assert excinfo.value.code == "max_required"
        assert excinfo.value.details == {
            "feature": "assistant-execute",
            "tier_required": "max",
        }
        await db.rollback()
        assert await repo.get_command(db, "auth-nonmax-set") is None

        lowered = await cmd.dispatch_command(
            db,
            command_id="auth-nonmax-lower",
            user_id="u1",
            command_type="auth",
            payload={"novel_id": "n1", "tier": "confirm_each"},
            now=_t(4),
        )
        await db.commit()
        assert lowered.result["outcome"] == "changed"
        assert lowered.result["tier"] == "confirm_each"
        row = await scope.get_book_grant(db, user_id="u1", novel_id="n1")
        assert row is not None and row.tier == "confirm_each"


def test_auth_non_max_cannot_raise_but_can_lower(tmp_path, monkeypatch):
    _run(tmp_path, lambda factory: _auth_non_max_scenario(factory, monkeypatch))


def test_only_auth_command_changes_book_grant_and_no_revoke_command():
    specs = {row["command_type"] for row in cmd.list_command_specs()}
    assert "auth" in specs
    assert not {name for name in specs if "revoke" in name.lower()}
    assert not {
        name for name in cmd.COMMAND_ALIASES if "revoke" in name.lower()
    }
    from assistant import agent_approval_service as approval

    event_values = [
        str(getattr(approval, name))
        for name in dir(approval)
        if name.startswith("EVENT_")
    ]
    assert not any("revoke" in value.lower() for value in event_values)


async def _commands_preserve_pending_approval_scenario(factory):
    """4.5：/new、/compact、continue_one/all、history continue 在活跃/待审批
    线程上都被守卫拒绝，不改审批状态、不丢 approval 关联事件。"""
    env = await _seed_approval_env(factory)
    async with factory() as db:
        before_events = await _count(db, AgentEvent)
        cases = (
            ("guard-new", "new", {"novel_id": "n1", "thread_key": env["thread"]}),
            ("guard-compact", "compact", {"novel_id": "n1", "thread_key": env["thread"]}),
            (
                "guard-continue-one",
                "continue_one",
                {"novel_id": "n1", "thread_key": env["thread"]},
            ),
            (
                "guard-continue-all",
                "continue_all",
                {"novel_id": "n1", "thread_key": env["thread"]},
            ),
            (
                "guard-history-continue",
                "continue_session",
                {"session_id": env["session_id"]},
            ),
        )
        for command_id, command_type, payload in cases:
            with pytest.raises((cmd.CommandRejectedError, repo.AgentConflictError)):
                await cmd.dispatch_command(
                    db,
                    command_id=command_id,
                    user_id="u1",
                    command_type=command_type,
                    payload=payload,
                    now=_t(5),
                )
            await db.rollback()
            assert await repo.get_command(db, command_id) is None
        row = await approval.get_approval(db, env["approval_id"], user_id="u1")
        assert row is not None and row.status == "pending"
        assert await _count(db, AgentEvent) == before_events


def test_commands_preserve_pending_approval_and_are_guarded(tmp_path):
    _run(tmp_path, _commands_preserve_pending_approval_scenario)


# ── 11. interaction 编辑 / 确认 / 拒绝 / 撤下 ─────────────────────────


async def _interaction_scenario(factory):
    sid = await _seed_session(factory)

    async def _create(key: str) -> str:
        async with factory() as db:
            result = await interaction.create_interaction(
                db,
                user_id="u1",
                kind=interaction.KIND_WRITING_RULE_CONFIRM,
                original_text="原提案",
                novel_id="n1",
                session_id=sid,
                target_key=key,
                now=_t(1),
            )
            await db.commit()
            return result.interaction.id

    first_id = await _create("rule-1")
    async with factory() as db:
        edited = await cmd.dispatch_command(
            db,
            command_id="ie-1",
            user_id="u1",
            command_type="interaction_edit",
            payload={
                "interaction_id": first_id,
                "revision": 1,
                "final_text": "作者修改后的规则",
            },
            now=_t(2),
        )
        await db.commit()
        assert edited.result["outcome"] == "applied"
        assert edited.result["applied"] is True
        assert edited.result["revision"] == 2
        assert edited.result["status"] == "pending"
        assert edited.result["final_text"] == "作者修改后的规则"
        row = await repo.get_command(db, "ie-1")
        assert row.type == "interaction_edit"
        assert (row.novel_id, row.thread_key, row.session_id) == ("n1", "tab", sid)
        events_before = await _count(db, AgentEvent)

    async with factory() as db:
        replay = await cmd.dispatch_command(
            db,
            command_id="ie-1",
            user_id="u1",
            command_type="interaction_edit",
            payload={
                "interaction_id": first_id,
                "revision": 1,
                "final_text": "作者修改后的规则",
            },
            now=_t(3),
        )
        await db.commit()
        assert replay.replayed is True
        assert replay.result == edited.result
        assert await _count(db, AgentEvent) == events_before
        # 旧 revision 被拒、不残留占位
        with pytest.raises(interaction.InteractionRevisionConflictError):
            await cmd.dispatch_command(
                db,
                command_id="ie-stale",
                user_id="u1",
                command_type="interaction_edit",
                payload={
                    "interaction_id": first_id,
                    "revision": 1,
                    "final_text": "再用旧版本",
                },
                now=_t(4),
            )
        await db.rollback()
        assert await repo.get_command(db, "ie-stale") is None

    async with factory() as db:
        approved = await cmd.dispatch_command(
            db,
            command_id="ia-1",
            user_id="u1",
            command_type="interaction_approve",
            payload={
                "interaction_id": first_id,
                "revision": 2,
                "final_text": "最终确认的规则",
            },
            now=_t(5),
        )
        await db.commit()
        assert approved.result["outcome"] == "applied"
        assert approved.result["status"] == "approved"
        assert approved.result["revision"] == 3
        assert approved.result["final_text"] == "最终确认的规则"
        row = await interaction.get_interaction(db, first_id)
        assert row.status == "approved" and row.decided_by == "u1"
        events_after_approve = await _count(db, AgentEvent)
    async with factory() as db:
        replay = await cmd.dispatch_command(
            db,
            command_id="ia-1",
            user_id="u1",
            command_type="interaction_approve",
            payload={
                "interaction_id": first_id,
                "revision": 2,
                "final_text": "最终确认的规则",
            },
            now=_t(6),
        )
        assert replay.replayed is True
        again = await cmd.dispatch_command(
            db,
            command_id="ia-2",
            user_id="u1",
            command_type="interaction_approve",
            payload={"interaction_id": first_id, "revision": 3},
            now=_t(7),
        )
        await db.commit()
        assert again.result["outcome"] == "already_processed"
        assert again.applied is False
        assert await _count(db, AgentEvent) == events_after_approve
        # 别人的交互不可操作
        with pytest.raises(interaction.InteractionNotFoundError):
            await cmd.dispatch_command(
                db,
                command_id="ia-u2",
                user_id="u2",
                command_type="interaction_approve",
                payload={"interaction_id": first_id, "revision": 3},
                now=_t(8),
            )
        await db.rollback()
        assert await repo.get_command(db, "ia-u2") is None

    # deny / withdraw
    deny_id = await _create("rule-2")
    async with factory() as db:
        denied = await cmd.dispatch_command(
            db,
            command_id="id-1",
            user_id="u1",
            command_type="interaction_deny",
            payload={"interaction_id": deny_id, "revision": 1},
            now=_t(9),
        )
        await db.commit()
        assert denied.result["outcome"] == "applied"
        assert denied.result["status"] == "denied"
    async with factory() as db:
        replay = await cmd.dispatch_command(
            db,
            command_id="id-1",
            user_id="u1",
            command_type="interaction_deny",
            payload={"interaction_id": deny_id, "revision": 1},
            now=_t(10),
        )
        assert replay.replayed is True
        again = await cmd.dispatch_command(
            db,
            command_id="id-2",
            user_id="u1",
            command_type="interaction_deny",
            payload={"interaction_id": deny_id, "revision": 1},
            now=_t(11),
        )
        await db.commit()
        assert again.result["outcome"] == "already_processed"

    withdraw_id = await _create("rule-3")
    async with factory() as db:
        withdrawn = await cmd.dispatch_command(
            db,
            command_id="iw-1",
            user_id="u1",
            command_type="interaction_withdraw",
            payload={"interaction_id": withdraw_id, "revision": 1},
            now=_t(12),
        )
        await db.commit()
        assert withdrawn.result["outcome"] == "applied"
        assert withdrawn.result["status"] == "withdrawn"
    async with factory() as db:
        replay = await cmd.dispatch_command(
            db,
            command_id="iw-1",
            user_id="u1",
            command_type="interaction_withdraw",
            payload={"interaction_id": withdraw_id, "revision": 1},
            now=_t(13),
        )
        assert replay.replayed is True
        again = await cmd.dispatch_command(
            db,
            command_id="iw-2",
            user_id="u1",
            command_type="interaction_withdraw",
            payload={"interaction_id": withdraw_id, "revision": 1},
            now=_t(14),
        )
        await db.commit()
        assert again.result["outcome"] == "already_processed"

    # 与既有 command_* 入口互认同一条 agent_commands 记录
    cross_id = await _create("rule-cross")
    async with factory() as db:
        existing = await interaction.command_edit_interaction(
            db,
            command_id="ie-cross",
            user_id="u1",
            interaction_id=cross_id,
            revision=1,
            final_text="既有入口写入",
            now=_t(15),
        )
        await db.commit()
        assert existing.replayed is False
    async with factory() as db:
        replay = await cmd.dispatch_command(
            db,
            command_id="ie-cross",
            user_id="u1",
            command_type="interaction_edit",
            payload={
                "interaction_id": cross_id,
                "revision": 1,
                "final_text": "既有入口写入",
            },
            now=_t(16),
        )
        await db.commit()
        assert replay.replayed is True
        assert replay.result["revision"] == 2
        assert await _count(db, AgentEvent) == events_after_approve + 6

    cross_id2 = await _create("rule-cross-2")
    async with factory() as db:
        ours = await cmd.dispatch_command(
            db,
            command_id="ie-cross-2",
            user_id="u1",
            command_type="interaction_edit",
            payload={
                "interaction_id": cross_id2,
                "revision": 1,
                "final_text": "dispatcher 写入",
            },
            now=_t(17),
        )
        await db.commit()
        assert ours.result["revision"] == 2
    async with factory() as db:
        replay = await interaction.command_edit_interaction(
            db,
            command_id="ie-cross-2",
            user_id="u1",
            interaction_id=cross_id2,
            revision=1,
            final_text="dispatcher 写入",
            now=_t(18),
        )
        assert replay.replayed is True
        assert replay.revision == 2


def test_interaction_commands_idempotent_and_share_command_table_with_existing_path(tmp_path):
    _run(tmp_path, _interaction_scenario)


# ── 12. account.logout / account.switch ──────────────────────────────


async def _account_logout_scenario(factory):
    async with factory() as db:
        first = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            request_id="logout-q1",
            payload_json={"page": "write"},
            now=_t(1),
        )
        second = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            request_id="logout-q2",
            payload_json={"prose_text": "待暂挂正文"},
            auto_schedule=False,
            now=_t(2),
        )
        await db.commit()
        run_id = first.run.id
        held_item_id = second.item.id
        sid = first.item.session_id

    async with factory() as db:
        receipt = await cmd.dispatch_command(
            db,
            command_id="logout-1",
            user_id="u1",
            command_type="account.logout",
            now=_t(5),
        )
        await db.commit()
        assert receipt.result["outcome"] == "logged_out"
        assert receipt.result["action"] == "logout"
        assert receipt.applied is True
        assert receipt.result["held_count"] == 1
        assert receipt.result["held_item_ids"] == [held_item_id]
        assert run_id in receipt.result["cancelled_run_ids"]
        run = await repo.get_run(db, run_id)
        assert run.status == "cancelled" and run.status_reason == "logout"
        item = await repo.get_inbox_item(db, held_item_id, user_id="u1")
        assert item.status == "held_after_logout"
        assert item.status_reason == "logout"
        thread = await repo.get_thread(db, "u1", "n1", "tab")
        assert thread.queue_state == "held_after_logout"
        # 历史保留
        assert await _count(db, AgentRun) == 1
        assert await _count(db, AgentInbox) == 2

    async with factory() as db:
        event_count = await _count(db, AgentScopeEvent)
        replay = await cmd.dispatch_command(
            db,
            command_id="logout-1",
            user_id="u1",
            command_type="account.logout",
            now=_t(6),
        )
        await db.commit()
        assert replay.replayed is True
        assert replay.result == receipt.result
        assert await _count(db, AgentScopeEvent) == event_count
        again = await cmd.dispatch_command(
            db,
            command_id="logout-2",
            user_id="u1",
            command_type="account.logout",
            now=_t(7),
        )
        await db.commit()
        assert again.result["outcome"] == "logged_out"
        assert again.result["newly_held_count"] == 0
        assert again.result["cancelled_run_ids"] == []
        # 跨用户不能复用同一个 command id
        with pytest.raises(cmd.CommandConflictError):
            await cmd.dispatch_command(
                db,
                command_id="logout-1",
                user_id="u2",
                command_type="account.logout",
                now=_t(8),
            )

    # 登出后新提交继承 held_after_logout，不自动启动
    async with factory() as db:
        after = await cmd.dispatch_command(
            db,
            command_id="logout-after-submit",
            user_id="u1",
            command_type="submit_input",
            payload={
                "novel_id": "n1",
                "thread_key": "tab",
                "session_id": sid,
                "text": "登出后的提交",
            },
            now=_t(9),
        )
        await db.commit()
        assert after.result["outcome"] == "accepted"
        assert after.result["status"] == "held_after_logout"
        assert after.result["status_reason"] == "logout"
        assert after.result["run_id"] is None
        assert await repo.get_active_run(db, "u1", "n1", "tab") is None

    # account.switch：新账号独立数据，原因 account_switch
    async with factory() as db:
        await queue.enqueue_input_for_thread(
            db,
            user_id="u2",
            novel_id="n1",
            thread_key="tab",
            request_id="switch-q1",
            payload_json={"page": "write"},
            now=_t(10),
        )
        await queue.enqueue_input_for_thread(
            db,
            user_id="u2",
            novel_id="n1",
            thread_key="tab",
            request_id="switch-q2",
            payload_json={"prose_text": "换号后暂挂"},
            auto_schedule=False,
            now=_t(10),
        )
        await db.commit()
    async with factory() as db:
        switched = await cmd.dispatch_command(
            db,
            command_id="switch-1",
            user_id="u2",
            command_type="account.switch",
            now=_t(11),
        )
        await db.commit()
        assert switched.result["outcome"] == "switched"
        assert switched.result["reason"] == "account_switch"
        items = await repo.list_inbox_items(
            db, user_id="u2", novel_id="n1", thread_key="tab"
        )
        assert items and all(
            item.status == "held_after_logout"
            and item.status_reason == "account_switch"
            for item in items
        )


def test_account_logout_and_switch_hold_queue_preserve_history_and_replay(tmp_path):
    _run(tmp_path, _account_logout_scenario)


# ── 13. account.cleanup / cleanup_retry ──────────────────────────────


async def _account_cleanup_scenario(factory):
    await _seed_novel(factory, "n1", "u1")
    async with factory() as db:
        first = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            request_id="clean-q1",
            payload_json={"prose_text": "待清理快照"},
            now=_t(1),
        )
        await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            request_id="clean-q2",
            payload_json={"prose_text": "也要清理"},
            auto_schedule=False,
            now=_t(2),
        )
        await db.commit()
        sid = first.item.session_id

    async with factory() as db:
        await account.ensure_deleted_state(
            db,
            user_id="u1",
            source=account.SOURCE_EXPLICIT_ACCOUNT_DELETE,
            now=_t(3),
        )
        await db.commit()

    # 显式 deleted 后，普通命令拒绝执行且不写行
    async with factory() as db:
        with pytest.raises(account.AccountDeletedError):
            await cmd.dispatch_command(
                db,
                command_id="after-delete",
                user_id="u1",
                command_type="submit_input",
                payload={
                    "novel_id": "n1",
                    "thread_key": "tab",
                    "session_id": sid,
                    "text": "不应执行",
                },
                now=_t(4),
            )
        await db.rollback()
        assert await repo.get_command(db, "after-delete") is None
        assert await _count(db, AgentInbox) == 2

    async with factory() as db:
        receipt = await cmd.dispatch_command(
            db,
            command_id="clean-1",
            user_id="u1",
            command_type="account.cleanup",
            now=_t(5),
        )
        await db.commit()
        assert receipt.persisted is False
        assert receipt.result["outcome"] == "cleaned"
        assert receipt.result["applied"] is True
        assert receipt.result["cleanup_status"] == "done"
        assert receipt.result["deleted"] is True
        state = await account.get_account_state(db, "u1")
        assert state is not None and state.deleted is True
        assert state.cleanup_status == "done"
        # 清理矩阵：助手表全部清空，作品保留
        for model in (
            AgentThread,
            AgentSession,
            AgentInbox,
            AgentRun,
            AgentMessage,
            AgentEvent,
            AgentCommand,
            AgentInteraction,
            AgentApproval,
            AgentArtifact,
            AgentWriteEffect,
            AgentCompaction,
        ):
            assert await _count(db, model) == 0, model.__name__
        assert await db.get(Novel, "n1") is not None

    async with factory() as db:
        replay = await cmd.dispatch_command(
            db,
            command_id="clean-1",
            user_id="u1",
            command_type="account.cleanup",
            now=_t(6),
        )
        await db.commit()
        assert replay.replayed is False
        assert replay.persisted is False
        assert replay.result["outcome"] == "already_done"
        assert replay.result["applied"] is False
        assert await _count(db, AgentCommand) == 0
        # 清理后迟到普通命令被拒绝且不复活行
        with pytest.raises(account.AccountDeletedError):
            await cmd.dispatch_command(
                db,
                command_id="post-clean-submit",
                user_id="u1",
                command_type="submit_input",
                payload={
                    "novel_id": "n1",
                    "thread_key": "tab",
                    "text": "不应复活",
                },
                now=_t(7),
            )
        await db.rollback()
        assert await _count(db, AgentCommand) == 0

    # 没有 deleted 状态时 cleanup 被拒
    async with factory() as db:
        with pytest.raises(cmd.CommandRejectedError) as exc_info:
            await cmd.dispatch_command(
                db,
                command_id="clean-noise",
                user_id="u2",
                command_type="account.cleanup",
                now=_t(8),
            )
        assert exc_info.value.code == "account_not_deleted"
        await db.rollback()
        assert await _count(db, AgentCommand) == 0


def test_account_cleanup_is_state_based_idempotent_and_preserves_novel(tmp_path):
    _run(tmp_path, _account_cleanup_scenario)


async def _account_cleanup_retry_scenario(factory):
    await _seed_novel(factory, "n3", "u3")
    async with factory() as db:
        first = await queue.enqueue_input_for_thread(
            db,
            user_id="u3",
            novel_id="n3",
            thread_key="tab",
            request_id="retry-q1",
            payload_json={"prose_text": "待清理"},
            now=_t(1),
        )
        await db.commit()
        run_id = first.run.id
    async with factory() as db:
        await account.ensure_deleted_state(db, user_id="u3", now=_t(2))
        await db.commit()
    async with factory() as db:
        await fence.acquire_fence(
            db,
            scope_type="user",
            scope_id="u3",
            kind=fence.FENCE_KIND_BACKUP_RESTORE,
            owner="test",
            cancel_active_runs=False,
            now=_t(3),
        )
        await db.commit()

    async with factory() as db:
        failed = await cmd.dispatch_command(
            db,
            command_id="clean-fail",
            user_id="u3",
            command_type="account.cleanup",
            now=_t(4),
        )
        await db.commit()
        assert failed.persisted is True
        assert failed.result["outcome"] == "cleanup_failed"
        assert failed.result["failed"] is True
        assert failed.result["cleanup_status"] == "failed"
        state = await account.get_account_state(db, "u3")
        assert state.cleanup_status == "failed"
        assert state.cleanup_attempts == 1
        assert await repo.get_command(db, "clean-fail") is not None
        row = await repo.get_command(db, "clean-fail")
        assert json.loads(row.result_json)["cleanup_status"] == "failed"

    async with factory() as db:
        # 同 command id 重放失败结果，不重复尝试清理
        replay = await cmd.dispatch_command(
            db,
            command_id="clean-fail",
            user_id="u3",
            command_type="account.cleanup",
            now=_t(5),
        )
        await db.commit()
        assert replay.replayed is True
        assert replay.result["cleanup_status"] == "failed"
        state = await account.get_account_state(db, "u3")
        assert state.cleanup_attempts == 1

    async with factory() as db:
        await fence.release_fence(
            db,
            scope_type="user",
            scope_id="u3",
            auto_dispatch=False,
            now=_t(6),
        )
        await db.commit()

    async with factory() as db:
        retried = await cmd.dispatch_command(
            db,
            command_id="clean-retry",
            user_id="u3",
            command_type="account.cleanup_retry",
            now=_t(7),
        )
        await db.commit()
        assert retried.persisted is False
        assert retried.result["outcome"] == "cleaned"
        assert retried.result["cleanup_status"] == "done"
        assert retried.result["applied"] is True
        state = await account.get_account_state(db, "u3")
        assert state.cleanup_status == "done"
        assert state.cleanup_attempts == 2
        assert await _count(db, AgentCommand) == 0
        assert await _count(db, AgentRun) == 0
        assert await _count(db, AgentInbox) == 0
        assert await db.get(Novel, "n3") is not None
        # 失败清理前的活动 run 在成功后已收口
        assert await repo.get_run(db, run_id) is None


def test_account_cleanup_failure_persists_receipt_then_retry_succeeds(tmp_path):
    _run(tmp_path, _account_cleanup_retry_scenario)


# ── 14. 真实 adopt 的不可见拒绝 + 扩展注册（undo / compact 已接真实服务）──


async def _deferred_scenario(factory):
    await _seed_session(factory)
    models_to_check = (
        AgentArtifact,
        AgentWriteEffect,
        AgentCompaction,
        AgentCommand,
        AgentMessage,
        AgentSession,
    )
    async with factory() as db:
        before = {model.__name__: await _count(db, model) for model in models_to_check}
        # adopt_artifact 已接真实服务：不存在的 artifact 是 404 语义的不可见错误，
        # 不写命令占位/effect/业务行，同一 command id 可在目标存在后重试。
        with pytest.raises(cmd.ArtifactNotFoundError) as exc_info:
            await cmd.dispatch_command(
                db,
                command_id="adopt-1",
                user_id="u1",
                command_type="adopt_artifact",
                payload={"artifact_id": "a1"},
                now=_t(1),
            )
        assert exc_info.value.code == "artifact_not_found"
        assert cmd.is_command_deferred("adopt_artifact") is False
        assert cmd.command_error_to_dict(exc_info.value)["code"] == "artifact_not_found"
        await db.rollback()
        assert await repo.get_command(db, "adopt-1") is None
        for model in models_to_check:
            assert await _count(db, model) == before[model.__name__], model.__name__

        with pytest.raises(cmd.CommandRejectedError) as exc_info:
            await cmd.dispatch_command(
                db,
                command_id="undo-1",
                user_id="u1",
                command_type="undo_effect",
                payload={"effect_id": "e1"},
                now=_t(2),
            )
        # 2.5：undo_effect 已接真实服务；不存在的 effect 明确拒绝、不写任何行
        assert exc_info.value.code == "effect_not_found"
        await db.rollback()
        assert await repo.get_command(db, "undo-1") is None
        for model in models_to_check:
            assert await _count(db, model) == before[model.__name__], model.__name__

    # /compact：有活跃 run 时先被线程守卫拒绝；空闲后执行真实压缩（空会话=no_content）
    async with factory() as db:
        first = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            request_id="compact-q1",
            payload_json={},
            now=_t(3),
        )
        pending = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            request_id="compact-q2",
            payload_json={"prose_text": "待处理"},
            auto_schedule=False,
            now=_t(3),
        )
        await db.commit()
        run_id = first.run.id
        pending_item_id = pending.item.id
    async with factory() as db:
        with pytest.raises(cmd.CommandRejectedError) as exc_info:
            await cmd.dispatch_command(
                db,
                command_id="compact-busy",
                user_id="u1",
                command_type="compact",
                payload={"novel_id": "n1", "thread_key": "tab"},
                now=_t(4),
            )
        assert exc_info.value.code == "thread_not_idle"
        assert exc_info.value.details["active_run_id"] == run_id
        await db.rollback()
        assert await repo.get_command(db, "compact-busy") is None
        assert await _count(db, AgentCompaction) == 0
    async with factory() as db:
        await queue.apply_run_outcome(
            db,
            run_id=run_id,
            status="cancelled",
            status_reason="user_stop",
            now=_t(5),
        )
        await db.commit()
    # 非空暂停队列（paused 也算）同样拒绝 /compact
    async with factory() as db:
        with pytest.raises(cmd.CommandRejectedError) as exc_info:
            await cmd.dispatch_command(
                db,
                command_id="compact-queued",
                user_id="u1",
                command_type="compact",
                payload={"novel_id": "n1", "thread_key": "tab"},
                now=_t(5),
            )
        assert exc_info.value.code == "thread_not_idle"
        assert exc_info.value.details["pending_count"] == 1
        await db.rollback()
        assert await repo.get_command(db, "compact-queued") is None
        assert await _count(db, AgentCompaction) == 0
    async with factory() as db:
        await queue.remove_inbox_item(
            db, inbox_id=pending_item_id, user_id="u1", now=_t(6)
        )
        await db.commit()
    async with factory() as db:
        receipt = await cmd.dispatch_command(
            db,
            command_id="compact-1",
            user_id="u1",
            command_type="/compact",
            payload={"novel_id": "n1", "thread_key": "tab"},
            now=_t(6),
        )
        await db.commit()
        affected = receipt.result
        assert affected["outcome"] == "no_content"
        assert affected["applied"] is False
        assert await _count(db, AgentCompaction) == 0
        assert await _count(db, AgentCommand) == 1
        assert await _count(db, AgentMessage) == 0

    # 扩展注册接口：deferred → 真实 handler → 幂等
    try:
        cmd.register_deferred_command(
            "test_echo",
            reason="temporary_test_impl",
            dependencies=("test-dependency",),
            description="test extension",
        )
        assert cmd.is_command_deferred("test_echo") is True
        async with factory() as db:
            with pytest.raises(cmd.CommandDeferredError):
                await cmd.dispatch_command(
                    db,
                    command_id="echo-1",
                    user_id="u1",
                    command_type="test_echo",
                    payload={"x": 1},
                    now=_t(7),
                )
            await db.rollback()
            assert await repo.get_command(db, "echo-1") is None

        async def _echo(ctx):
            return {
                "outcome": "echoed",
                "applied": True,
                "echo": ctx.args["x"],
                "scope": {
                    "novel_id": ctx.novel_id,
                    "thread_key": ctx.thread_key,
                    "session_id": ctx.session_id,
                },
            }

        cmd.register_command_handler("test_echo", handler=_echo, replace=True)
        assert cmd.is_command_deferred("test_echo") is False
        with pytest.raises(cmd.CommandValidationError):
            cmd.register_command_handler("test_echo", handler=_echo)
        async with factory() as db:
            receipt = await cmd.dispatch_command(
                db,
                command_id="echo-1",
                user_id="u1",
                command_type="test_echo",
                payload={"x": 7, "nested": {"b": 2, "a": 1}},
                now=_t(8),
            )
            await db.commit()
            assert receipt.result["outcome"] == "echoed"
            assert receipt.result["echo"] == 7
            assert receipt.replayed is False
        async with factory() as db:
            replay = await cmd.dispatch_command(
                db,
                command_id="echo-1",
                user_id="u1",
                command_type="test_echo",
                payload={"nested": {"a": 1, "b": 2}, "x": 7},
                now=_t(9),
            )
            assert replay.replayed is True
            assert replay.result == receipt.result
            with pytest.raises(cmd.CommandConflictError):
                await cmd.dispatch_command(
                    db,
                    command_id="echo-1",
                    user_id="u1",
                    command_type="test_echo",
                    payload={"x": 8},
                    now=_t(10),
                )
    finally:
        cmd.unregister_command_handler("test_echo")
        assert cmd.is_command_deferred("test_echo") is False


def test_deferred_commands_explicit_no_side_effects_and_extension_registry(tmp_path):
    _run(tmp_path, _deferred_scenario)


# ── 15. 错误映射 / 模型快照与 task-1.4 约定 ───────────────────────────


async def _error_mapping_scenario(factory):
    sid = await _seed_session(factory)
    async with factory() as db:
        receipt = await cmd.dispatch_command(
            db,
            command_id="map-1",
            user_id="u1",
            command_type="submit_input",
            payload={
                "novel_id": "n1",
                "thread_key": "tab",
                "session_id": sid,
                "text": "第一条",
            },
            now=_t(1),
        )
        await db.commit()
        assert receipt.result["run_id"] is None
        dispatched = await queue.dispatch_available(db, user_id="u1", now=_t(1.5))
        assert len(dispatched) == 1 and dispatched[0].run is not None
        await db.commit()
        # 第二条在活跃 run 期间排队，再用同一 command id 重放 → 原结果
        queued = await cmd.dispatch_command(
            db,
            command_id="map-2",
            user_id="u1",
            command_type="submit_input",
            payload={
                "novel_id": "n1",
                "thread_key": "tab",
                "session_id": sid,
                "text": "第二条",
            },
            now=_t(2),
        )
        await db.commit()
        assert queued.result["status"] == "queued"

        mapped = cmd.command_error_to_dict(cmd.CommandValidationError("bad payload"))
        assert mapped == {
            "ok": False,
            "code": "invalid_command_payload",
            "message": "bad payload",
        }
        rejected = cmd.command_error_to_dict(
            cmd.CommandRejectedError(
                "被拒", code="test_rejected", details={"why": "test"}
            )
        )
        assert rejected["code"] == "test_rejected"
        assert rejected["details"] == {"why": "test"}

        saved = await repo.get_command(db, "map-1")
        assert saved is not None and saved.result_json is not None
        json.loads(saved.result_json)
        # 失败命令不写结果：有活跃 run 时的 continue_one 由队列服务拒绝
        await queue.remove_inbox_item(
            db, inbox_id=queued.result["inbox_id"], user_id="u1", now=_t(2)
        )
        await db.commit()
    async with factory() as db:
        with pytest.raises(queue.QueueActiveRunError):
            await cmd.dispatch_command(
                db,
                command_id="map-continue-reject",
                user_id="u1",
                command_type="continue_one",
                payload={"novel_id": "n1", "thread_key": "tab"},
                now=_t(3),
            )
        await db.rollback()
        assert await repo.get_command(db, "map-continue-reject") is None


def test_error_mapping_and_failed_commands_do_not_persist(tmp_path):
    _run(tmp_path, _error_mapping_scenario)


# ── 16. 注册表扩展行为：别名不入库成别名 ───────────────────────────────


async def _alias_scenario(factory):
    await _seed_novel(factory, "n1", "u1")
    await _seed_session(factory)
    async with factory() as db:
        receipt = await cmd.dispatch_command(
            db,
            command_id="alias-auth-1",
            user_id="u1",
            command_type="/auth",
            payload={"novel_id": "n1"},
            now=_t(1),
        )
        await db.commit()
        assert receipt.command_type == "auth"
        row = await repo.get_command(db, "alias-auth-1")
        assert row.type == "auth"
        canonical_replay = await cmd.dispatch_command(
            db,
            command_id="alias-auth-1",
            user_id="u1",
            command_type="auth",
            payload={"novel_id": "n1"},
            now=_t(2),
        )
        assert canonical_replay.replayed is True
        assert canonical_replay.result == receipt.result


def test_aliases_normalize_to_canonical_type(tmp_path):
    _run(tmp_path, _alias_scenario)


# ── 17. account.logout 跨入口（既有 command_id 路径 ↔ 统一 dispatcher）──


async def _account_cross_path_scenario(factory):
    for user, request in (("u9", "acct-cross-q1"), ("u10", "acct-cross-q2")):
        async with factory() as db:
            await queue.enqueue_input_for_thread(
                db,
                user_id=user,
                novel_id="n1",
                thread_key="tab",
                request_id=request,
                payload_json={"page": "write"},
                now=_t(1),
            )
            await queue.enqueue_input_for_thread(
                db,
                user_id=user,
                novel_id="n1",
                thread_key="tab",
                request_id=request + "-pending",
                payload_json={"prose_text": "待暂挂"},
                auto_schedule=False,
                now=_t(1),
            )
            await db.commit()

    async with factory() as db:
        existing = await account.account_logout(
            db, user_id="u9", command_id="acct-existing", now=_t(2)
        )
        await db.commit()
        assert existing.replayed is False
        assert existing.command_id == "acct-existing"
        assert existing.held_count >= 1
    async with factory() as db:
        replay = await cmd.dispatch_command(
            db,
            command_id="acct-existing",
            user_id="u9",
            command_type="account.logout",
            payload={"reason": "logout"},
            now=_t(3),
        )
        await db.commit()
        assert replay.replayed is True
        assert replay.result["held_count"] == existing.held_count
        assert replay.result["command_id"] == "acct-existing"
        with pytest.raises(cmd.CommandConflictError):
            await cmd.dispatch_command(
                db,
                command_id="acct-existing",
                user_id="u9",
                command_type="account.switch",
                payload={"reason": "account_switch"},
                now=_t(4),
            )

    async with factory() as db:
        ours = await cmd.dispatch_command(
            db,
            command_id="acct-dispatch",
            user_id="u10",
            command_type="account.logout",
            now=_t(5),
        )
        await db.commit()
        assert ours.result["outcome"] == "logged_out"
        assert ours.result["held_count"] >= 1
    async with factory() as db:
        via_existing = await account.account_logout(
            db, user_id="u10", command_id="acct-dispatch", now=_t(6)
        )
        await db.commit()
        assert via_existing.replayed is True
        assert via_existing.held_count == ours.result["held_count"]
        assert via_existing.command_id == "acct-dispatch"


def test_account_logout_commands_share_receipts_with_existing_command_id_path(tmp_path):
    _run(tmp_path, _account_cross_path_scenario)
