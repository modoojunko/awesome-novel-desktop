"""queue_edit snapshot.text → durable user message + worker input 契约测试。"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta

import pytest
from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import ai_client as ai_client_mod
import models  # noqa: F401 —— 注册 Base.metadata 全部表
from assistant import agent_command_service as cmd
from assistant import agent_queue_service as queue
from assistant import agent_repository as repo
from assistant import agent_snapshot_service as snapshot_service
from assistant.agent_loop_executor import AgentLoopExecutor
from assistant.agent_worker import AgentWorker
from db import Base
from models.agent_runtime import (
    AgentEvent,
    AgentInbox,
    AgentMessage,
    AgentScopeEvent,
)
from models.project import Novel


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


def _run(tmp_path, scenario, name="agent_queue_edit_text.db"):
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


async def _seed_novel(factory, tmp_path) -> None:
    async with factory() as db:
        db.add(
            Novel(
                id="n1",
                user_id="u1",
                name="测试书",
                slug="queue-edit-text-book",
                root_path=str(tmp_path / "novel"),
            )
        )
        await db.commit()


async def _submit(
    factory,
    text: str,
    *,
    command_id: str,
    snapshot: dict | None = None,
    thread: str = "ch:prose",
    now: datetime | None = None,
) -> dict:
    async with factory() as db:
        receipt = await cmd.dispatch_command(
            db,
            command_id=command_id,
            user_id="u1",
            command_type="submit_input",
            payload={
                "novel_id": "n1",
                "thread_key": thread,
                "text": text,
                "snapshot": snapshot if snapshot is not None else {"page": "write"},
            },
            now=now or _t(1),
        )
        await db.commit()
        return dict(receipt.result)


async def _edit(
    factory,
    inbox_id: str,
    snapshot: dict,
    *,
    command_id: str,
    user_id: str = "u1",
    now: datetime | None = None,
) -> cmd.CommandReceipt:
    async with factory() as db:
        receipt = await cmd.dispatch_command(
            db,
            command_id=command_id,
            user_id=user_id,
            command_type="queue_edit",
            payload={"inbox_id": inbox_id, "snapshot": snapshot},
            now=now or _t(2),
        )
        await db.commit()
        return receipt


async def _messages(factory) -> list[AgentMessage]:
    async with factory() as db:
        return list(
            (await db.scalars(select(AgentMessage).order_by(AgentMessage.seq))).all()
        )


async def _payload_blobs(factory) -> list[str]:
    async with factory() as db:
        events = list((await db.scalars(select(AgentEvent))).all())
        scopes = list((await db.scalars(select(AgentScopeEvent))).all())
        return [e.payload_json or "" for e in events] + [
            e.payload_json or "" for e in scopes
        ]


async def _count(factory, model) -> int:
    async with factory() as db:
        return int(await db.scalar(select(func.count()).select_from(model)))


# ── 1. submit_input 的提交快照带 text，出队内存快照也带 text ─────────────


async def _submit_snapshot_text_scenario(factory, tmp_path):
    await _seed_novel(factory, tmp_path)
    secret = "SECRET-PROSE-SUBMIT-DO-NOT-LEAK"
    async with factory() as db:
        receipt = await cmd.dispatch_command(
            db,
            command_id="submit-text-1",
            user_id="u1",
            command_type="submit_input",
            payload={
                "novel_id": "n1",
                "thread_key": "tab",
                "text": "提交时的原文",
                "snapshot": {
                    "page": "write",
                    "focus": "editor",
                    "unsaved": True,
                    "prose_text": secret,
                },
            },
            now=_t(1),
        )
        await db.commit()
        result = receipt.result
        inbox = await repo.get_inbox_item(db, result["inbox_id"], user_id="u1")
        assert inbox is not None and inbox.status == "queued"
        payload = json.loads(inbox.payload_json)
        assert payload == {
            "page": "write",
            "focus": "editor",
            "unsaved": True,
            "prose_text": secret,
            "text": "提交时的原文",
        }
        message = await db.get(AgentMessage, result["message_id"])
        assert message is not None and message.role == "user"
        assert message.content == "提交时的原文"
        assert json.loads(message.payload_json)["request_id"] == "submit-text-1"
        assert secret not in message.payload_json
        assert "prose_text" not in message.payload_json
        # snapshot.text 是 handler 合入待处理 inbox 的，不反向写入命令幂等载荷。
        command_row = await repo.get_command(db, "submit-text-1")
        stored_payload = json.loads(command_row.payload_json)
        assert stored_payload["text"] == "提交时的原文"
        assert "text" not in stored_payload["snapshot"]
        # 队列事件/持久事件只带元数据，不带 snapshot.text 或 prose_text。
        blobs = await _payload_blobs(factory)
        assert blobs
        assert all(secret not in blob for blob in blobs)
        assert all("提交时的原文" not in blob for blob in blobs)

    async with factory() as db:
        dispatched = await queue.dispatch_available(db, user_id="u1", now=_t(2))
        await db.commit()
        assert len(dispatched) == 1 and dispatched[0].run is not None
        snapshot = dispatched[0].snapshot
        assert snapshot is not None
        assert snapshot["text"] == "提交时的原文"
        assert snapshot["page"] == "write" and snapshot["unsaved"] is True
        assert snapshot["prose_text"] == secret
        inbox = await db.get(AgentInbox, result["inbox_id"])
        assert inbox is not None and inbox.status == "consumed"
        assert inbox.payload_json == "{}"


def test_submit_input_snapshot_includes_text_and_consumed_snapshot_keeps_it(
    tmp_path,
):
    _run(
        tmp_path,
        lambda factory: _submit_snapshot_text_scenario(factory, tmp_path),
    )


# ── 2. queue_edit 同步 durable user message；fake model 实际收到新文本 ─────


def _final(text: str) -> str:
    return json.dumps(
        {"thought": "收口", "action": "final", "tool": "", "args": {}, "reply": text},
        ensure_ascii=False,
    )


class _TextClient:
    def __init__(self, steps: list[str]):
        self.steps = list(steps)
        self.calls: list[dict] = []

    async def chat_stream(self, **kwargs):
        from ai_client import StreamEvent

        self.calls.append(dict(kwargs))
        text = self.steps.pop(0) if self.steps else _final("好了。")
        yield StreamEvent(thinking="想一下")
        yield StreamEvent(text=text, is_done=True, tokens=10, tokens_in=20)

    async def chat(self, **kwargs):
        self.calls.append({"compact": kwargs})
        return "压缩摘要"


def _patch_client(monkeypatch, client) -> None:
    async def _get(_novel_id, *, api_config_id=None, model=None):
        return client

    monkeypatch.setattr(ai_client_mod, "get_ai_client_for_novel", _get)


async def _edit_worker_scenario(factory, tmp_path, monkeypatch):
    await _seed_novel(factory, tmp_path)
    secret = "SECRET-PROSE-EDIT-DO-NOT-LEAK"
    original_snapshot = {
        "page": "write",
        "focus": "editor",
        "unsaved": True,
        "keep": {"nested": [1, 2], "label": "客户端字段"},
        "prose_text": secret,
    }
    submitted = await _submit(
        factory,
        "编辑前正文",
        command_id="submit-edit-1",
        snapshot=original_snapshot,
    )
    async with factory() as db:
        before = await db.get(AgentMessage, submitted["message_id"])
        before_payload = before.payload_json
        item_before = await repo.get_inbox_item(db, submitted["inbox_id"], user_id="u1")
        position_before = item_before.position
        summary_before = await repo.thread_queue_summary(
            db, user_id="u1", novel_id="n1", thread_key="ch:prose"
        )
        scope_before = await _count(factory, AgentScopeEvent)
    edited_snapshot = {**original_snapshot, "text": "编辑后的正文"}
    receipt = await _edit(
        factory,
        submitted["inbox_id"],
        edited_snapshot,
        command_id="edit-text-1",
    )
    assert receipt.result["outcome"] == "edited"
    assert receipt.result["applied"] is True
    assert receipt.result["status"] == "queued"
    assert receipt.result["position"] == position_before
    assert receipt.result["summary"]["pending_count"] == 1

    async with factory() as db:
        item = await repo.get_inbox_item(db, submitted["inbox_id"], user_id="u1")
        assert item is not None and item.status == "queued"
        assert item.position == position_before
        payload = json.loads(item.payload_json)
        assert payload == edited_snapshot  # 其它快照字段原样保留
        assert payload["keep"] == {"nested": [1, 2], "label": "客户端字段"}
        message = await db.get(AgentMessage, submitted["message_id"])
        assert message is not None and message.content == "编辑后的正文"
        assert message.payload_json == before_payload  # 只改 content，不重写消息载荷
        assert secret not in message.payload_json
        assert "prose_text" not in message.payload_json
        summary_after = await repo.thread_queue_summary(
            db, user_id="u1", novel_id="n1", thread_key="ch:prose"
        )
        assert summary_after.pending_count == summary_before.pending_count
        assert summary_after.queue_state == summary_before.queue_state
        assert summary_after.queue_reason == summary_before.queue_reason
        assert await _count(factory, AgentInbox) == 1
        assert await _count(factory, AgentMessage) == 1
        assert await _count(factory, AgentScopeEvent) == scope_before + 1
        # 编辑事件仍只有元数据。
        blobs = await _payload_blobs(factory)
        assert all(secret not in blob for blob in blobs)
        assert all("编辑后的正文" not in blob for blob in blobs)

    # 同 command id / 同载荷 replay：返回原结果，不新增事件或重复写消息。
    async with factory() as db:
        scope_count = await _count(factory, AgentScopeEvent)
    replay = await _edit(
        factory,
        submitted["inbox_id"],
        edited_snapshot,
        command_id="edit-text-1",
        now=_t(3),
    )
    assert replay.replayed is True
    assert replay.result == receipt.result
    async with factory() as db:
        assert await _count(factory, AgentScopeEvent) == scope_count
        messages = await _messages(factory)
        assert len(messages) == 1
        assert messages[0].content == "编辑后的正文"

    # worker 真正执行：fake model 的第一条 user 输入是编辑后的 durable content。
    client = _TextClient([_final("已收到编辑后的输入。")])
    _patch_client(monkeypatch, client)
    worker = AgentWorker(
        session_factory=factory,
        executor=AgentLoopExecutor(),
        worker_id="w1",
        lease_ttl=30,
        heartbeat_interval=5,
    )
    records = await worker.run_until_idle()
    assert [record.status for record in records] == ["completed"]
    assert client.calls
    user_contents = [
        str(m.get("content") or "")
        for m in client.calls[0]["messages"]
        if m.get("role") == "user"
    ]
    # executor 会在 user 输入后追加当前页面说明；开头必须是编辑后的 durable 正文。
    assert len(user_contents) == 1
    assert user_contents[0].startswith("编辑后的正文\n")
    assert all("编辑前正文" not in text for text in user_contents)
    call_blob = json.dumps(client.calls, ensure_ascii=False)
    assert secret not in call_blob
    async with factory() as db:
        messages = list(
            (await db.scalars(select(AgentMessage).order_by(AgentMessage.seq))).all()
        )
        assert [(m.role, m.content) for m in messages] == [
            ("user", "编辑后的正文"),
            ("assistant", "已收到编辑后的输入。"),
        ]
        assert await _count(factory, AgentInbox) == 1
        inbox = await db.get(AgentInbox, submitted["inbox_id"])
        assert inbox is not None and inbox.status == "consumed"
        assert inbox.payload_json == "{}"
        for blob in await _payload_blobs(factory):
            assert secret not in blob


def test_queue_edit_updates_durable_user_message_and_worker_model_input(
    tmp_path, monkeypatch
):
    _run(
        tmp_path,
        lambda factory: _edit_worker_scenario(factory, tmp_path, monkeypatch),
    )


# ── 3. 不同 request 不误改 + 无 text 兼容 ───────────────────────────────


async def _isolation_and_compat_scenario(factory, tmp_path):
    await _seed_novel(factory, tmp_path)
    first = await _submit(
        factory,
        "第一条旧",
        command_id="sub-a",
        snapshot={"page": "one", "prose_text": "prose-one"},
    )
    second = await _submit(
        factory,
        "第二条旧",
        command_id="sub-b",
        snapshot={"page": "two", "prose_text": "prose-two"},
    )
    third = await _submit(
        factory,
        "第三条旧",
        command_id="sub-c",
        snapshot={"page": "three"},
    )
    await _edit(
        factory,
        first["inbox_id"],
        {"page": "one", "prose_text": "prose-one", "text": "第一条新"},
        command_id="edit-a",
    )
    async with factory() as db:
        msg1 = await db.get(AgentMessage, first["message_id"])
        msg2 = await db.get(AgentMessage, second["message_id"])
        msg3 = await db.get(AgentMessage, third["message_id"])
        assert msg1.content == "第一条新"
        assert msg2.content == "第二条旧"
        assert msg3.content == "第三条旧"
        inbox2 = await repo.get_inbox_item(db, second["inbox_id"], user_id="u1")
        assert json.loads(inbox2.payload_json)["text"] == "第二条旧"
        assert json.loads(inbox2.payload_json)["page"] == "two"
        inbox1 = await repo.get_inbox_item(db, first["inbox_id"], user_id="u1")
        assert json.loads(inbox1.payload_json)["page"] == "one"
        assert json.loads(inbox1.payload_json)["prose_text"] == "prose-one"

    # snapshot 不含 text：保持只替换快照的兼容行为，durable 消息不被改动。
    await _edit(
        factory,
        third["inbox_id"],
        {"page": "three-edited", "prose_text": "只改快照"},
        command_id="edit-c",
    )
    async with factory() as db:
        msg3 = await db.get(AgentMessage, third["message_id"])
        assert msg3.content == "第三条旧"
        inbox3 = await repo.get_inbox_item(db, third["inbox_id"], user_id="u1")
        payload3 = json.loads(inbox3.payload_json)
        assert payload3 == {"page": "three-edited", "prose_text": "只改快照"}
        assert "text" not in payload3
        # 给第三条带 text 再次编辑仍能同步消息。
    await _edit(
        factory,
        third["inbox_id"],
        {"page": "three-edited", "text": "第三条新"},
        command_id="edit-c-2",
    )
    async with factory() as db:
        msg3 = await db.get(AgentMessage, third["message_id"])
        assert msg3.content == "第三条新"
        assert (await db.get(AgentMessage, first["message_id"])).content == "第一条新"
        assert (await db.get(AgentMessage, second["message_id"])).content == "第二条旧"


def test_queue_edit_only_updates_matching_request_and_no_text_is_compatible(
    tmp_path,
):
    _run(
        tmp_path,
        lambda factory: _isolation_and_compat_scenario(factory, tmp_path),
    )


# ── 4. consumed/removed 拒绝、跨用户/跨 session 归属、无半写 ─────────────


async def _terminal_scope_and_halfwrite_scenario(factory, tmp_path):
    await _seed_novel(factory, tmp_path)

    # removed 拒绝编辑：命令失败不留占位，消息内容不变。
    removed = await _submit(
        factory, "移除前原文", command_id="sub-removed", snapshot={"page": "x"}
    )
    async with factory() as db:
        await cmd.dispatch_command(
            db,
            command_id="remove-1",
            user_id="u1",
            command_type="queue_remove",
            payload={"inbox_id": removed["inbox_id"]},
            now=_t(2),
        )
        await db.commit()
    with pytest.raises(queue.QueueItemStateError):
        await _edit(
            factory,
            removed["inbox_id"],
            {"page": "x", "text": "不应写入"},
            command_id="edit-removed",
            now=_t(3),
        )
    async with factory() as db:
        message = await db.get(AgentMessage, removed["message_id"])
        assert message.content == "移除前原文"
        assert await repo.get_command(db, "edit-removed") is None
        inbox = await db.get(AgentInbox, removed["inbox_id"])
        assert inbox.status == "removed" and inbox.payload_json == "{}"

    # consumed 拒绝编辑：快照与消息都不变。
    consumed = await _submit(
        factory, "消费前原文", command_id="sub-consumed", snapshot={"page": "y"}
    )
    async with factory() as db:
        dispatched = await queue.dispatch_available(db, user_id="u1", now=_t(4))
        await db.commit()
        assert any(d.item and d.item.id == consumed["inbox_id"] for d in dispatched)
    with pytest.raises(queue.QueueItemStateError):
        await _edit(
            factory,
            consumed["inbox_id"],
            {"page": "y", "text": "不应写入"},
            command_id="edit-consumed",
            now=_t(5),
        )
    async with factory() as db:
        message = await db.get(AgentMessage, consumed["message_id"])
        assert message.content == "消费前原文"
        assert await repo.get_command(db, "edit-consumed") is None
        inbox = await db.get(AgentInbox, consumed["inbox_id"])
        assert inbox.status == "consumed" and inbox.payload_json == "{}"

    # 跨用户编辑被拒绝，不泄露/不修改 u1 的消息。
    cross = await _submit(
        factory, "自己的原文", command_id="sub-cross", snapshot={"page": "z"}
    )
    with pytest.raises(repo.AgentNotFoundError):
        await _edit(
            factory,
            cross["inbox_id"],
            {"page": "z", "text": "跨用户入侵"},
            command_id="edit-cross-user",
            user_id="u2",
            now=_t(6),
        )
    async with factory() as db:
        message = await db.get(AgentMessage, cross["message_id"])
        assert message.content == "自己的原文"
        await db.rollback()

    # 跨 session 同 request_id 的用户消息绝不能被改；只改 inbox.session_id 对应那条。
    async with factory() as db:
        other_session = await repo.create_session(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="other-thread",
            now=_t(7),
        )
        other_message = await repo.append_message(
            db,
            other_session.id,
            role="user",
            kind="text",
            content="其它会话同 request_id",
            payload_json={"request_id": "sub-cross"},
            user_id="u1",
        )
        await db.commit()
        other_id = other_message.id
    await _edit(
        factory,
        cross["inbox_id"],
        {"page": "z", "text": "自己的新正文"},
        command_id="edit-cross",
        now=_t(8),
    )
    async with factory() as db:
        assert (
            await db.get(AgentMessage, cross["message_id"])
        ).content == "自己的新正文"
        assert (await db.get(AgentMessage, other_id)).content == "其它会话同 request_id"
        assert await _count(factory, AgentMessage) == 4

    # 没有对应 durable user message 的队列项：带 text 编辑失败，inbox 快照也回滚。
    async with factory() as db:
        orphan = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="orphan-thread",
            request_id="orphan-1",
            payload_json={"page": "orphan"},
            auto_schedule=False,
            now=_t(9),
        )
        await db.commit()
        orphan_id = orphan.item.id
    async with factory() as db:
        with pytest.raises(queue.QueueServiceError):
            await queue.edit_inbox_item(
                db,
                inbox_id=orphan_id,
                user_id="u1",
                payload_json={"page": "orphan-edited", "text": "没有消息可改"},
                now=_t(10),
            )
        # 直接调用 queue 服务时同样靠内部 SAVEPOINT 回滚，不残留半写的 inbox 快照。
        item = await repo.get_inbox_item(db, orphan_id, user_id="u1")
        assert json.loads(item.payload_json) == {"page": "orphan"}
        await db.rollback()


def test_queue_edit_rejects_terminal_and_foreign_scope_without_half_write(
    tmp_path,
):
    _run(
        tmp_path,
        lambda factory: _terminal_scope_and_halfwrite_scenario(factory, tmp_path),
    )


# ── 5. prose_text 不进入消息/prompt/事件 ──────────────────────────────


async def _prose_boundary_scenario(factory, tmp_path, monkeypatch):
    await _seed_novel(factory, tmp_path)
    secret = "SECRET-PROSE-EDIT-3.3-BOUNDARY"
    submitted = await _submit(
        factory,
        "原始问题",
        command_id="prose-edit-1",
        snapshot={"page": "write", "prose_text": secret},
    )
    await _edit(
        factory,
        submitted["inbox_id"],
        {"page": "write", "prose_text": secret, "text": "编辑后的真实问题"},
        command_id="prose-edit-2",
    )
    # 编辑后、执行前：消息与事件都不含 prose_text。
    async with factory() as db:
        message = await db.get(AgentMessage, submitted["message_id"])
        assert message.content == "编辑后的真实问题"
        assert secret not in (message.content or "")
        assert secret not in (message.payload_json or "")
        for blob in await _payload_blobs(factory):
            assert secret not in blob
    client = _TextClient([_final("好的。")])
    _patch_client(monkeypatch, client)
    worker = AgentWorker(
        session_factory=factory,
        executor=AgentLoopExecutor(),
        worker_id="w1",
        lease_ttl=30,
        heartbeat_interval=5,
    )
    records = await worker.run_until_idle()
    assert [record.status for record in records] == ["completed"]
    blob = json.dumps(client.calls, ensure_ascii=False)
    assert "编辑后的真实问题" in blob
    assert secret not in blob
    async with factory() as db:
        inbox = await db.get(AgentInbox, submitted["inbox_id"])
        assert inbox.status == "consumed" and inbox.payload_json == "{}"
        for message in await _messages(factory):
            assert secret not in (message.content or "")
            assert secret not in (message.payload_json or "")
        for blob in await _payload_blobs(factory):
            assert secret not in blob


def test_prose_text_stays_out_of_message_prompt_and_events(tmp_path, monkeypatch):
    _run(
        tmp_path,
        lambda factory: _prose_boundary_scenario(factory, tmp_path, monkeypatch),
    )


# ── 6. 读取端剔除 prose_text 后编辑不丢旧正文；显式提供仍可替换 ─────────


async def _edit_preserves_sanitized_prose_text_scenario(factory, tmp_path):
    await _seed_novel(factory, tmp_path)
    old_secret = "SECRET-PROSE-OLD-KEEP-ON-EDIT"
    new_secret = "SECRET-PROSE-NEW-EXPLICIT-REPLACE"
    submitted = await _submit(
        factory,
        "最初问题",
        command_id="privacy-edit-1",
        snapshot={
            "page": "write",
            "focus": "editor",
            "keep": {"x": 1},
            "drop_me": True,
            "prose_text": old_secret,
        },
    )
    async with factory() as db:
        inbox = await repo.get_inbox_item(db, submitted["inbox_id"], user_id="u1")
        safe, has_prose = snapshot_service._sanitize_inbox_payload(inbox.payload_json)
        assert has_prose is True
        assert "prose_text" not in safe
        assert safe["page"] == "write" and safe["keep"] == {"x": 1}
        assert safe["text"] == "最初问题"

    # 模拟前端编辑：基于读取端的无 prose_text 快照，加新 text、改 page、删字段、加字段。
    frontend_snapshot = {
        **safe,
        "page": "outline",
        "added": "client-field",
        "text": "编辑后正文",
    }
    frontend_snapshot.pop("drop_me")
    assert "prose_text" not in frontend_snapshot
    await _edit(
        factory,
        submitted["inbox_id"],
        frontend_snapshot,
        command_id="privacy-edit-2",
    )
    async with factory() as db:
        item = await repo.get_inbox_item(db, submitted["inbox_id"], user_id="u1")
        payload = json.loads(item.payload_json)
        # 未回传的旧 prose_text 保留；其它字段仍按新快照完全替换。
        assert payload["prose_text"] == old_secret
        assert payload["page"] == "outline"
        assert payload["added"] == "client-field"
        assert "drop_me" not in payload
        assert payload["keep"] == {"x": 1}
        assert payload["text"] == "编辑后正文"
        message = await db.get(AgentMessage, submitted["message_id"])
        assert message.content == "编辑后正文"
        assert old_secret not in (message.content or "")
        assert old_secret not in (message.payload_json or "")
        assert "prose_text" not in (message.payload_json or "")
        safe_after, has_prose_after = snapshot_service._sanitize_inbox_payload(
            item.payload_json
        )
        assert has_prose_after is True
        assert "prose_text" not in safe_after
        assert safe_after["text"] == "编辑后正文"
        assert all(old_secret not in blob for blob in await _payload_blobs(factory))

    # 显式提供 prose_text：按替换值处理，不保留旧正文。
    await _edit(
        factory,
        submitted["inbox_id"],
        {"page": "write", "text": "最终正文", "prose_text": new_secret},
        command_id="privacy-edit-3",
    )
    async with factory() as db:
        item = await repo.get_inbox_item(db, submitted["inbox_id"], user_id="u1")
        assert json.loads(item.payload_json) == {
            "page": "write",
            "text": "最终正文",
            "prose_text": new_secret,
        }
        message = await db.get(AgentMessage, submitted["message_id"])
        assert message.content == "最终正文"
        assert new_secret not in (message.content or "")
        assert new_secret not in (message.payload_json or "")
        blobs = await _payload_blobs(factory)
        assert all(old_secret not in blob for blob in blobs)
        assert all(new_secret not in blob for blob in blobs)

    # 无 text 的编辑仍只替换快照、保留旧 prose_text，不改 durable 消息正文。
    await _edit(
        factory,
        submitted["inbox_id"],
        {"page": "minimal"},
        command_id="privacy-edit-4",
    )
    async with factory() as db:
        item = await repo.get_inbox_item(db, submitted["inbox_id"], user_id="u1")
        assert json.loads(item.payload_json) == {
            "page": "minimal",
            "prose_text": new_secret,
        }
        message = await db.get(AgentMessage, submitted["message_id"])
        assert message.content == "最终正文"


def test_queue_edit_preserves_prose_text_omitted_by_snapshot_reader(tmp_path):
    _run(
        tmp_path,
        lambda factory: _edit_preserves_sanitized_prose_text_scenario(
            factory, tmp_path
        ),
    )
