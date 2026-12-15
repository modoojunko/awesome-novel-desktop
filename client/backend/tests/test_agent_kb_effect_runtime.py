"""c-agent-kb-memory 2.2：新 runtime 下 kb_create_entry/kb_update_entry 同事务 effect 写链。

覆盖：审批前不写/无 effect；批准后同一事务写业务值 + agent_write_effects +
预分配 tool_result 回执 + write.effect 事件；undo_effect 版本保护恢复（含新建
撤销软归档）；审批拒绝不写 effect；事务中途失败整段回滚无半写。
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta

from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import ai_client as ai_client_mod
import models  # noqa: F401
from assistant import agent_approval_service as approval_service
from assistant import agent_command_service as cmd
from assistant import agent_write_effect_service as effects
from assistant.agent_loop_executor import AgentLoopExecutor
from assistant.agent_worker import AgentWorker
from auth_local import service as auth_service
from db import Base
from models.agent_runtime import AgentEvent, AgentMessage, AgentWriteEffect
from models.kb import KbEntry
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


def _run(tmp_path, scenario, name="agent_kb_effect_runtime.db"):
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


async def _count(db, model, *where) -> int:
    stmt = select(func.count()).select_from(model)
    if where:
        stmt = stmt.where(*where)
    return int((await db.scalar(stmt)) or 0)


async def _seed_novel(factory, tmp_path) -> None:
    async with factory() as db:
        db.add(Novel(
            id="n1", user_id="u1", name="测试书", slug="kb-effect-runtime-book",
            root_path=str(tmp_path / "novel"),
        ))
        await db.commit()


async def _seed_kb_entry(factory, *, title="旧标题", rev=1) -> str:
    async with factory() as db:
        row = KbEntry(
            user_id="u1", genre="都市", concept="手法", concept_id="都市:手法",
            title=title, instruction="交手先守后攻。",
            payload_json=json.dumps(
                {"instruction": "交手先守后攻。", "scene": "打斗"},
                ensure_ascii=False,
            ),
            when_json="{}", rev=rev, status="active",
        )
        db.add(row)
        await db.flush()
        entry_id = row.id
        await db.commit()
        return entry_id


async def _submit(factory, text: str, *, command_id: str, thread: str = "set:") -> dict:
    async with factory() as db:
        receipt = await cmd.dispatch_command(
            db, command_id=command_id, user_id="u1",
            command_type="submit_input",
            payload={
                "novel_id": "n1", "thread_key": thread, "text": text,
                "snapshot": {"page": "settings"},
            },
            now=_t(1),
        )
        await db.commit()
        return dict(receipt.result)


def _final(text: str) -> str:
    return json.dumps(
        {"thought": "收口", "action": "final", "tool": "", "args": {}, "reply": text},
        ensure_ascii=False,
    )


def _tool_action(name: str, args: dict) -> str:
    return json.dumps({
        "thought": "写知识", "action": "tool", "tool": name,
        "args": args, "reply": "",
    }, ensure_ascii=False)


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
        return "压缩摘要"


def _patch_client(monkeypatch, client) -> None:
    async def _get(_novel_id, *, api_config_id=None, model=None):
        return client

    monkeypatch.setattr(ai_client_mod, "get_ai_client_for_novel", _get)


def _set_permission(monkeypatch, *, features=("assistant-execute", "ai-plan")) -> None:
    feats = sorted(features)

    def _perm() -> dict:
        return {
            "allowed": True, "tier": "pro", "is_member": True, "expired": False,
            "entitlement": {
                "features": feats, "limits": {"max_projects": None},
            },
        }

    monkeypatch.setattr(auth_service, "check_permission", _perm)


def _worker(factory, executor) -> AgentWorker:
    return AgentWorker(
        session_factory=factory, executor=executor,
        worker_id="w1", lease_ttl=30, heartbeat_interval=5,
    )


async def _wait_for_pending_approval(factory, run_id: str, *, timeout: float = 5.0) -> str:
    deadline = asyncio.get_running_loop().time() + timeout
    while True:
        async with factory() as db:
            rows = await approval_service.list_approvals_for_run(db, run_id, status="pending")
            pending_id = rows[-1].id if rows else None
        if pending_id is not None:
            await asyncio.sleep(0.05)
            return pending_id
        if asyncio.get_running_loop().time() >= deadline:
            raise AssertionError(f"run {run_id} 没有等到 pending approval")
        await asyncio.sleep(0.01)


async def _all_messages(factory) -> list[AgentMessage]:
    async with factory() as db:
        return list((await db.scalars(
            select(AgentMessage).order_by(AgentMessage.seq, AgentMessage.id)
        )).all())


async def _all_events(factory) -> list[AgentEvent]:
    async with factory() as db:
        return list((await db.scalars(select(AgentEvent).order_by(AgentEvent.id))).all())


async def _approved_create_scenario(factory, tmp_path, monkeypatch):
    await _seed_novel(factory, tmp_path)
    _set_permission(monkeypatch)
    await _submit(factory, "新建知识条目", command_id="kb-create-1")
    client = _TextClient([
        _tool_action("kb_create_entry", {
            "genre": "都市", "concept": "手法", "title": "运行时时新建条目",
            "payload": {"instruction": "交手先守后攻。", "scene": "打斗"},
            "instruction": "交手先守后攻。",
        }),
        _final("建好了。"),
    ])
    _patch_client(monkeypatch, client)
    worker = _worker(factory, AgentLoopExecutor(approval_poll_interval_seconds=0.02))
    claimed = await worker.claim_due()
    assert len(claimed) == 1
    task = asyncio.create_task(worker.execute_claimed(claimed[0]))
    try:
        approval_id = await _wait_for_pending_approval(factory, claimed[0].run_id)
        async with factory() as db:
            assert await _count(db, KbEntry) == 0
            assert await _count(db, AgentWriteEffect) == 0
            assert await _count(
                db, AgentEvent, AgentEvent.type == effects.EVENT_WRITE_EFFECT
            ) == 0
        async with factory() as db:
            receipt = await cmd.dispatch_command(
                db, command_id="kb-create-approve-1", user_id="u1",
                command_type="approve", payload={"approval_id": approval_id},
            )
            await db.commit()
            assert receipt.result["status"] == "approved"
        record = await asyncio.wait_for(task, 5)
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    assert record.status == "completed"

    async with factory() as db:
        entry = (await db.scalars(select(KbEntry))).one_or_none()
        assert entry is not None and entry.title == "运行时时新建条目"
        assert entry.user_id == "u1" and entry.rev == 1
        rows = list((await db.scalars(select(AgentWriteEffect))).all())
        assert len(rows) == 1
        effect = rows[0]
        assert effect.entity_type == "kb_entry"
        assert effect.entity_id == entry.id
        assert effect.field_path == "__created__"
        assert effect.before_json == '{"exists":false}'
        assert json.loads(effect.after_json) == {
            "exists": True, "id": entry.id, "rev": 1,
        }
        assert effect.version_before == 0 and effect.version_after == 1
        assert effect.undoable is True and effect.receipt_message_id
        message = await db.get(AgentMessage, effect.receipt_message_id)
        assert message is not None and message.role == "tool" and message.kind == "tool_result"
        assert "已新建知识库条目" in message.content and entry.id in message.content
        payload = json.loads(message.payload_json)
        assert payload["tool"] == "kb_create_entry" and payload["ok"] is True
        assert payload["run_id"] == claimed[0].run_id
        results = [m for m in await _all_messages(factory)
                   if m.role == "tool" and m.kind == "tool_result"
                   and (json.loads(m.payload_json or "{}").get("tool") == "kb_create_entry")]
        assert len(results) == 1
        events = await _all_events(factory)
        write_events = [e for e in events if e.type == effects.EVENT_WRITE_EFFECT]
        assert len(write_events) == 1
        wp = json.loads(write_events[0].payload_json)
        assert wp["effect_id"] == effect.id and wp["entity_type"] == "kb_entry"
        assert wp["receipt_message_id"] == message.id
        effect_id, version_after = effect.id, effect.version_after

    # undo_effect 版本保护撤销新建：软归档条目，写 undo 回执/事件
    async with factory() as db:
        undo = await cmd.dispatch_command(
            db, command_id="kb-create-undo-1", user_id="u1",
            command_type="undo_effect",
            payload={"effect_id": effect_id, "expected_version": version_after},
            now=_t(30),
        )
        await db.commit()
        assert undo.result["outcome"] == "undone"
        assert undo.result["restored"] == {"exists": False}
        undo_msg_id = undo.result["receipt_message_id"]
    async with factory() as db:
        row = await db.get(KbEntry, entry.id)
        assert row is not None and row.status == "archived" and row.rev == 2
        assert await _count(
            db, AgentEvent, AgentEvent.type == effects.EVENT_WRITE_EFFECT_UNDONE
        ) == 1
        msg = await db.get(AgentMessage, undo_msg_id)
        assert msg is not None and msg.kind == effects.MESSAGE_KIND_WRITE_EFFECT_UNDO
        done = await effects.get_effect(db, effect_id)
        assert done is not None and done.undone_at is not None
        assert await _count(
            db, KbEntry, KbEntry.title == "运行时时新建条目", KbEntry.status == "active"
        ) == 0


def test_approved_kb_create_effect_receipt_and_undo(tmp_path, monkeypatch):
    _run(tmp_path, lambda factory: _approved_create_scenario(factory, tmp_path, monkeypatch))


async def _approved_update_scenario(factory, tmp_path, monkeypatch):
    await _seed_novel(factory, tmp_path)
    entry_id = await _seed_kb_entry(factory, title="旧标题", rev=1)
    _set_permission(monkeypatch)
    await _submit(factory, "改知识标题", command_id="kb-update-1")
    client = _TextClient([
        _tool_action("kb_update_entry", {
            "entry_id": entry_id, "fields": {"title": "新标题"}, "rev": 1,
        }),
        _final("改好了。"),
    ])
    _patch_client(monkeypatch, client)
    worker = _worker(factory, AgentLoopExecutor(approval_poll_interval_seconds=0.02))
    claimed = await worker.claim_due()
    task = asyncio.create_task(worker.execute_claimed(claimed[0]))
    try:
        approval_id = await _wait_for_pending_approval(factory, claimed[0].run_id)
        async with factory() as db:
            row = await db.get(KbEntry, entry_id)
            assert row.title == "旧标题" and row.rev == 1
            assert await _count(db, AgentWriteEffect) == 0
        async with factory() as db:
            receipt = await cmd.dispatch_command(
                db, command_id="kb-update-approve-1", user_id="u1",
                command_type="approve", payload={"approval_id": approval_id},
            )
            await db.commit()
            assert receipt.result["status"] == "approved"
        record = await asyncio.wait_for(task, 5)
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    assert record.status == "completed"

    async with factory() as db:
        row = await db.get(KbEntry, entry_id)
        assert row.title == "新标题" and row.rev == 2
        effects_rows = list((await db.scalars(select(AgentWriteEffect))).all())
        assert len(effects_rows) == 1
        effect = effects_rows[0]
        assert effect.entity_type == "kb_entry" and effect.entity_id == entry_id
        assert effect.field_path == "title"
        assert effect.before_json == '"旧标题"' and effect.after_json == '"新标题"'
        assert effect.version_before == 1 and effect.version_after == 2
        assert effect.undoable is True and effect.receipt_message_id
        message = await db.get(AgentMessage, effect.receipt_message_id)
        assert message is not None
        assert "已更新知识库条目" in message.content and "rev 1→2" in message.content
        assert json.loads(message.payload_json)["tool"] == "kb_update_entry"
        assert await _count(
            db, AgentEvent, AgentEvent.type == effects.EVENT_WRITE_EFFECT
        ) == 1
        effect_id, version_after = effect.id, effect.version_after

    async with factory() as db:
        undo = await cmd.dispatch_command(
            db, command_id="kb-update-undo-1", user_id="u1",
            command_type="undo_effect",
            payload={"effect_id": effect_id, "expected_version": version_after},
            now=_t(30),
        )
        await db.commit()
        assert undo.result["outcome"] == "undone"
        assert undo.result["restored"] == "旧标题"
    async with factory() as db:
        row = await db.get(KbEntry, entry_id)
        assert row.title == "旧标题" and row.rev == 3
        assert await _count(
            db, AgentEvent, AgentEvent.type == effects.EVENT_WRITE_EFFECT_UNDONE
        ) == 1


def test_approved_kb_update_effect_receipt_and_undo(tmp_path, monkeypatch):
    _run(tmp_path, lambda factory: _approved_update_scenario(factory, tmp_path, monkeypatch))


async def _denied_update_scenario(factory, tmp_path, monkeypatch):
    await _seed_novel(factory, tmp_path)
    entry_id = await _seed_kb_entry(factory, title="旧标题", rev=1)
    _set_permission(monkeypatch)
    await _submit(factory, "改知识标题（拒绝）", command_id="kb-deny-1")
    client = _TextClient([
        _tool_action("kb_update_entry", {
            "entry_id": entry_id, "fields": {"title": "不应写入"}, "rev": 1,
        }),
        _final("不做。"),
    ])
    _patch_client(monkeypatch, client)
    worker = _worker(factory, AgentLoopExecutor(approval_poll_interval_seconds=0.02))
    claimed = await worker.claim_due()
    task = asyncio.create_task(worker.execute_claimed(claimed[0]))
    try:
        approval_id = await _wait_for_pending_approval(factory, claimed[0].run_id)
        async with factory() as db:
            denied = await cmd.dispatch_command(
                db, command_id="kb-deny-cmd", user_id="u1",
                command_type="deny",
                payload={"approval_id": approval_id, "reason": "不批准"},
            )
            await db.commit()
            assert denied.result["status"] == "denied"
        record = await asyncio.wait_for(task, 5)
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    assert record.status == "completed"
    async with factory() as db:
        row = await db.get(KbEntry, entry_id)
        assert row.title == "旧标题" and row.rev == 1
        assert await _count(db, AgentWriteEffect) == 0
        assert await _count(
            db, AgentEvent, AgentEvent.type == effects.EVENT_WRITE_EFFECT
        ) == 0
        messages = await _all_messages(factory)
        assert not any(
            m.role == "tool" and "已更新知识库条目" in m.content for m in messages
        )


def test_denied_approval_does_not_write_kb_effect(tmp_path, monkeypatch):
    _run(tmp_path, lambda factory: _denied_update_scenario(factory, tmp_path, monkeypatch))


async def _failed_create_rollback_scenario(factory, tmp_path, monkeypatch):
    await _seed_novel(factory, tmp_path)
    _set_permission(monkeypatch)
    await _submit(factory, "新建知识（失败）", command_id="kb-fail-1")
    client = _TextClient([
        _tool_action("kb_create_entry", {
            "genre": "都市", "concept": "手法", "title": "不应保留",
            "payload": {"instruction": "交手先守后攻。", "scene": "打斗"},
            "instruction": "交手先守后攻。",
        }),
        _final("失败。"),
    ])
    _patch_client(monkeypatch, client)
    worker = _worker(factory, AgentLoopExecutor(approval_poll_interval_seconds=0.02))
    claimed = await worker.claim_due()
    task = asyncio.create_task(worker.execute_claimed(claimed[0]))
    original_emit = effects.emit_effect_event
    try:
        approval_id = await _wait_for_pending_approval(factory, claimed[0].run_id)
        async with factory() as db:
            receipt = await cmd.dispatch_command(
                db, command_id="kb-fail-approve", user_id="u1",
                command_type="approve", payload={"approval_id": approval_id},
            )
            await db.commit()
            assert receipt.result["status"] == "approved"

        async def _boom(*_args, **_kwargs):
            raise RuntimeError("simulated write.effect event failure")

        monkeypatch.setattr(effects, "emit_effect_event", _boom)
        record = await asyncio.wait_for(task, 5)
    finally:
        monkeypatch.setattr(effects, "emit_effect_event", original_emit)
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    assert record.status == "completed"
    async with factory() as db:
        assert await _count(db, KbEntry) == 0
        assert await _count(db, AgentWriteEffect) == 0
        assert await _count(
            db, AgentEvent, AgentEvent.type == effects.EVENT_WRITE_EFFECT
        ) == 0
        messages = await _all_messages(factory)
        assert not any(
            m.role == "tool" and "已新建知识库条目" in m.content for m in messages
        )


def test_failed_kb_create_transaction_rolls_back(tmp_path, monkeypatch):
    _run(tmp_path, lambda factory: _failed_create_rollback_scenario(factory, tmp_path, monkeypatch))


async def _adapter_version_protection_scenario(factory, tmp_path):
    await _seed_novel(factory, tmp_path)
    entry_id = await _seed_kb_entry(factory, title="旧标题", rev=1)
    from assistant.agent_kb_effect_adapter import KbEntryEffectAdapter
    from kb.service import update_entry

    adapter = KbEntryEffectAdapter()
    async with factory() as db:
        state = await adapter.read_field(
            db, novel_id="n1", entity_id=entry_id, field_path="title"
        )
        assert state.value == "旧标题" and state.version == 1
        await update_entry(db, user_id="u1", entry_id=entry_id, title="后续修改")
    async with factory() as db:
        try:
            await adapter.restore_field(
                db, novel_id="n1", entity_id=entry_id, field_path="title",
                before="旧标题", after="旧标题", expected_version=1,
            )
        except effects.WriteEffectConflictError as exc:
            assert exc.details.get("reason") == "version_mismatch"
        else:
            raise AssertionError("版本已变，adapter 必须拒绝撤销")
    async with factory() as db:
        row = await db.get(KbEntry, entry_id)
        assert row is not None and row.title == "后续修改" and row.rev == 2


def test_kb_adapter_undo_version_protection(tmp_path):
    _run(tmp_path, lambda factory: _adapter_version_protection_scenario(factory, tmp_path))
