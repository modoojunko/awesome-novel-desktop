"""c-agent-runtime-sqlite 2.5：confirm/unconfirm/unarchive 同事务状态 effect + 回执 + undo。"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta

from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import ai_client as ai_client_mod
import db as db_mod
import models  # noqa: F401
from assistant import agent_approval_service as approval_service
from assistant import agent_command_service as cmd
from assistant import agent_write_effect_service as effects
from assistant.agent_loop_executor import AgentLoopExecutor
from assistant.agent_worker import AgentWorker
from auth_local import service as auth_service
from db import Base
from models.agent_runtime import AgentEvent, AgentMessage, AgentWriteEffect
from models.archive import Archive
from models.chapter import Chapter, ChapterRequiredChange
from models.project import Novel
from models.volume import Volume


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


def _run(tmp_path, scenario, name="agent_chapter_status_effect_runtime.db"):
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


async def _seed_chapter(
    factory,
    tmp_path,
    *,
    status: str = "outline",
    confirmed_at: datetime | None = None,
    archived_at: datetime | None = None,
    outline_status: str | None = None,
) -> str:
    async with factory() as db:
        db.add(
            Novel(
                id="n1",
                user_id="u1",
                name="状态测试书",
                slug="chapter-status-effect-runtime",
                root_path=str(tmp_path / "novel"),
                total_archives=1 if status == "archived" else 0,
            )
        )
        await db.flush()
        volume = Volume(project_id="n1", volume_no=1, title="第一卷")
        db.add(volume)
        await db.flush()
        chapter = Chapter(
            project_id="n1",
            volume_id=volume.id,
            chapter_no=1,
            ref="vol-1-ch-1",
            title="第1章",
            status=status,
            summary="旧概要",
            primary_mood="紧张",
            confirmed_at=confirmed_at,
            archived_at=archived_at,
            outline_status=outline_status or (
                "confirmed" if status == "confirmed" else "unfilled"
            ),
        )
        db.add(chapter)
        await db.flush()
        db.add(
            ChapterRequiredChange(
                chapter_id=chapter.id,
                sort_order=0,
                change_type="",
                content="旧变化",
            )
        )
        if status == "archived":
            db.add(
                Archive(
                    chapter_id=chapter.id,
                    title="归档标题",
                    summary="归档摘要",
                    content="归档正文内容",
                    archived_at=_t(5),
                )
            )
        await db.flush()
        chapter_id = chapter.id
        await db.commit()
        return chapter_id


async def _submit(factory, text: str, *, command_id: str) -> dict:
    async with factory() as db:
        receipt = await cmd.dispatch_command(
            db,
            command_id=command_id,
            user_id="u1",
            command_type="submit_input",
            payload={
                "novel_id": "n1",
                "thread_key": "ch:og",
                "text": text,
                "snapshot": {"page": "outline"},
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
    return json.dumps(
        {"thought": "状态操作", "action": "tool", "tool": name, "args": args, "reply": ""},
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
        return "压缩摘要"


def _patch_client(monkeypatch, client) -> None:
    async def _get(_novel_id, *, api_config_id=None, model=None):
        return client

    monkeypatch.setattr(ai_client_mod, "get_ai_client_for_novel", _get)


def _set_permission(monkeypatch) -> None:
    def _perm() -> dict:
        return {
            "allowed": True,
            "tier": "pro",
            "is_member": True,
            "expired": False,
            "entitlement": {
                "features": ["assistant-execute", "ai-plan"],
                "limits": {"max_projects": None},
            },
        }

    monkeypatch.setattr(auth_service, "check_permission", _perm)


def _worker(factory, executor) -> AgentWorker:
    return AgentWorker(
        session_factory=factory,
        executor=executor,
        worker_id="w1",
        lease_ttl=30,
        heartbeat_interval=5,
    )


async def _wait_for_pending_approval(factory, run_id: str, *, timeout: float = 5.0) -> str:
    deadline = asyncio.get_running_loop().time() + timeout
    while True:
        async with factory() as db:
            rows = await approval_service.list_approvals_for_run(
                db, run_id, status="pending"
            )
            pending_id = rows[-1].id if rows else None
        if pending_id is not None:
            await asyncio.sleep(0.05)
            return pending_id
        if asyncio.get_running_loop().time() >= deadline:
            raise AssertionError(f"run {run_id} 没有等到 pending approval")
        await asyncio.sleep(0.01)


async def _run_approved(
    factory, monkeypatch, *, tool: str, chapter_ref: str, command_prefix: str,
):
    monkeypatch.setattr(db_mod, "async_session", factory)
    _set_permission(monkeypatch)
    await _submit(factory, "请做章节状态操作", command_id=f"{command_prefix}-submit")
    client = _TextClient(
        [_tool_action(tool, {"chapter_ref": chapter_ref}), _final("好了。")]
    )
    _patch_client(monkeypatch, client)
    worker = _worker(
        factory, AgentLoopExecutor(approval_poll_interval_seconds=0.02)
    )
    claimed = await worker.claim_due()
    assert len(claimed) == 1
    task = asyncio.create_task(worker.execute_claimed(claimed[0]))
    try:
        approval_id = await _wait_for_pending_approval(
            factory, claimed[0].run_id
        )
        async with factory() as db:
            assert await _count(db, AgentWriteEffect) == 0
            assert await _count(
                db, AgentEvent, AgentEvent.type == effects.EVENT_WRITE_EFFECT
            ) == 0
            row = await approval_service.get_approval(
                db, approval_id, user_id="u1"
            )
            assert row is not None
            preview = json.loads(row.preview_json or "{}")
            assert preview["entity"] == f"chapter:{chapter_ref}"
            assert preview["changes"]
            targets = json.loads(row.target_versions_json or "{}")
            assert f"chapter:{chapter_ref}" in targets
        async with factory() as db:
            receipt = await cmd.dispatch_command(
                db,
                command_id=f"{command_prefix}-approve",
                user_id="u1",
                command_type="approve",
                payload={"approval_id": approval_id},
            )
            await db.commit()
            assert receipt.result["status"] == "approved"
        record = await asyncio.wait_for(task, 5)
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    assert record.status == "completed"
    return claimed[0].run_id


async def _assert_state_effect_and_receipt(
    factory, *, run_id: str, chapter_id: str, before_status: str,
    after_status: str,
):
    async with factory() as db:
        rows = list((await db.scalars(select(AgentWriteEffect))).all())
        assert len(rows) == 1
        effect = rows[0]
        assert effect.entity_type == "chapter"
        assert effect.entity_id == chapter_id
        assert effect.field_path == "__state__"
        assert effect.run_id == run_id
        assert effect.version_before == 1 and effect.version_after == 2
        assert effect.undoable is True and effect.receipt_message_id
        before = json.loads(effect.before_json)
        after = json.loads(effect.after_json)
        assert before["status"] == before_status
        assert after["status"] == after_status
        assert effect.tool_call_id
        message = await db.get(AgentMessage, effect.receipt_message_id)
        assert message is not None
        assert message.role == "tool" and message.kind == "tool_result"
        assert message.tool_call_id == effect.tool_call_id
        payload = json.loads(message.payload_json)
        assert payload["ok"] is True
        assert payload["run_id"] == run_id
        assert payload["tool"] in (
            "confirm_chapter", "unconfirm_chapter", "unarchive_chapter",
        )
        results = await _count(
            db, AgentMessage, AgentMessage.role == "tool", AgentMessage.kind == "tool_result"
        )
        assert results == 1
        events = await _all_events(factory)
        write_events = [
            e for e in events if e.type == effects.EVENT_WRITE_EFFECT
        ]
        assert len(write_events) == 1
        wp = json.loads(write_events[0].payload_json)
        assert wp["effect_id"] == effect.id
        assert wp["receipt_message_id"] == message.id
        assert wp["entity_type"] == "chapter"
        assert wp["field_path"] == "__state__"
        return effect.id, effect.version_after


async def _all_events(factory):
    async with factory() as db:
        return list(
            (await db.scalars(select(AgentEvent).order_by(AgentEvent.id))).all()
        )


async def _confirm_scenario(factory, tmp_path, monkeypatch):
    chapter_id = await _seed_chapter(factory, tmp_path)
    run_id = await _run_approved(
        factory, monkeypatch, tool="confirm_chapter",
        chapter_ref="vol-1-ch-1", command_prefix="confirm",
    )
    async with factory() as db:
        chapter = await db.get(Chapter, chapter_id)
        assert chapter is not None
        assert chapter.status == "confirmed"
        assert chapter.outline_status == "confirmed"
        assert chapter.confirmed_at is not None
        assert chapter.version == 2
    effect_id, version_after = await _assert_state_effect_and_receipt(
        factory, run_id=run_id, chapter_id=chapter_id,
        before_status="outline", after_status="confirmed",
    )
    async with factory() as db:
        undo = await cmd.dispatch_command(
            db,
            command_id="confirm-undo",
            user_id="u1",
            command_type="undo_effect",
            payload={"effect_id": effect_id, "expected_version": version_after},
            now=_t(30),
        )
        await db.commit()
        assert undo.result["outcome"] == "undone"
        assert undo.result["restored"]["status"] == "outline"
    async with factory() as db:
        chapter = await db.get(Chapter, chapter_id)
        assert chapter is not None
        assert chapter.status == "outline"
        assert chapter.outline_status == "unfilled"
        assert chapter.confirmed_at is None
        assert chapter.version == 3


def test_approved_confirm_chapter_state_effect_receipt_and_undo(tmp_path, monkeypatch):
    _run(tmp_path, lambda factory: _confirm_scenario(factory, tmp_path, monkeypatch))


async def _unconfirm_scenario(factory, tmp_path, monkeypatch):
    confirmed_at = _t(5)
    chapter_id = await _seed_chapter(
        factory, tmp_path, status="confirmed", confirmed_at=confirmed_at,
        outline_status="confirmed",
    )
    run_id = await _run_approved(
        factory, monkeypatch, tool="unconfirm_chapter",
        chapter_ref="vol-1-ch-1", command_prefix="unconfirm",
    )
    async with factory() as db:
        chapter = await db.get(Chapter, chapter_id)
        assert chapter is not None
        assert chapter.status == "draft"
        assert chapter.confirmed_at is None
        assert chapter.outline_status == "unfilled"
        assert chapter.version == 2
    effect_id, version_after = await _assert_state_effect_and_receipt(
        factory, run_id=run_id, chapter_id=chapter_id,
        before_status="confirmed", after_status="draft",
    )
    async with factory() as db:
        undo = await cmd.dispatch_command(
            db,
            command_id="unconfirm-undo",
            user_id="u1",
            command_type="undo_effect",
            payload={"effect_id": effect_id, "expected_version": version_after},
            now=_t(30),
        )
        await db.commit()
        assert undo.result["outcome"] == "undone"
    async with factory() as db:
        chapter = await db.get(Chapter, chapter_id)
        assert chapter is not None
        assert chapter.status == "confirmed"
        assert chapter.outline_status == "confirmed"
        assert chapter.confirmed_at == confirmed_at
        assert chapter.version == 3


def test_approved_unconfirm_chapter_state_effect_receipt_and_undo(tmp_path, monkeypatch):
    _run(tmp_path, lambda factory: _unconfirm_scenario(factory, tmp_path, monkeypatch))


async def _unarchive_scenario(factory, tmp_path, monkeypatch):
    chapter_id = await _seed_chapter(
        factory, tmp_path, status="archived", archived_at=_t(5),
        outline_status="confirmed",
    )
    run_id = await _run_approved(
        factory, monkeypatch, tool="unarchive_chapter",
        chapter_ref="vol-1-ch-1", command_prefix="unarchive",
    )
    async with factory() as db:
        chapter = await db.get(Chapter, chapter_id)
        assert chapter is not None
        assert chapter.status == "draft" and chapter.archived_at is None
        assert chapter.outline_status == "unfilled"
        assert chapter.version == 2
        assert await _count(db, Archive, Archive.chapter_id == chapter_id) == 0
        project = await db.get(Novel, "n1")
        assert project is not None and project.total_archives == 0
    effect_id, version_after = await _assert_state_effect_and_receipt(
        factory, run_id=run_id, chapter_id=chapter_id,
        before_status="archived", after_status="draft",
    )
    async with factory() as db:
        undo = await cmd.dispatch_command(
            db,
            command_id="unarchive-undo",
            user_id="u1",
            command_type="undo_effect",
            payload={"effect_id": effect_id, "expected_version": version_after},
            now=_t(30),
        )
        await db.commit()
        assert undo.result["outcome"] == "undone"
    async with factory() as db:
        chapter = await db.get(Chapter, chapter_id)
        assert chapter is not None
        assert chapter.status == "archived"
        assert chapter.archived_at == _t(5)
        assert chapter.outline_status == "confirmed"
        assert chapter.version == 3
        archives = list(
            (await db.scalars(select(Archive).where(Archive.chapter_id == chapter_id))).all()
        )
        assert len(archives) == 1
        assert archives[0].title == "归档标题"
        assert archives[0].summary == "归档摘要"
        assert archives[0].content == "归档正文内容"
        assert archives[0].archived_at == _t(5)
        project = await db.get(Novel, "n1")
        assert project is not None and project.total_archives == 1


def test_approved_unarchive_chapter_state_effect_receipt_and_undo(tmp_path, monkeypatch):
    _run(tmp_path, lambda factory: _unarchive_scenario(factory, tmp_path, monkeypatch))
