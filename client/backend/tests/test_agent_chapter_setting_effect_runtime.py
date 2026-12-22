"""c-agent-runtime-sqlite 2.5：write_chapter_fields / write_settings_field runtime effect。

覆盖：审批前不写；批准后同一事务写业务值 + agent_write_effects + tool_result 回执 +
write.effect 事件；effect before/after/version 正确；undo_effect 版本保护恢复；
运行时写链失败整事务回滚；story/world/genre 三类设定字段的 adapter 写与撤销。
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta

import pytest
from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import ai_client as ai_client_mod
import db as db_mod
import models  # noqa: F401
from assistant import agent_approval_service as approval_service
from assistant import agent_chapter_effect_adapter as chapter_effects
from assistant import agent_command_service as cmd
from assistant import agent_repository as repo
from assistant import agent_setting_effect_adapter as setting_effects
from assistant import agent_write_effect_service as effects
from assistant.agent_loop_executor import AgentLoopExecutor
from assistant.agent_worker import AgentWorker
from auth_local import service as auth_service
from db import Base
from models.agent_runtime import AgentEvent, AgentMessage, AgentWriteEffect
from models.chapter import Chapter
from models.novel_genre import NovelGenre
from models.project import Novel
from models.project_setting import ProjectSetting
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


def _run(tmp_path, scenario, name="agent_chapter_setting_effect_runtime.db"):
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


async def _seed_novel(factory, tmp_path) -> Novel:
    async with factory() as db:
        novel = Novel(
            id="n1",
            user_id="u1",
            name="测试书",
            slug="chapter-setting-effect-runtime",
            root_path=str(tmp_path / "novel"),
        )
        db.add(novel)
        await db.commit()
        return novel


async def _seed_chapter(factory, tmp_path) -> str:
    await _seed_novel(factory, tmp_path)
    async with factory() as db:
        volume = Volume(project_id="n1", volume_no=1, title="第一卷")
        db.add(volume)
        await db.flush()
        chapter = Chapter(
            project_id="n1",
            volume_id=volume.id,
            chapter_no=1,
            ref="vol-1-ch-1",
            title="第1章",
            summary="旧概要",
            word_target=2000,
        )
        db.add(chapter)
        await db.flush()
        chapter_id = chapter.id
        await db.commit()
        return chapter_id


async def _seed_settings(factory, tmp_path) -> None:
    novel = await _seed_novel(factory, tmp_path)
    async with factory() as db:
        db.add(
            ProjectSetting(
                root_path=novel.root_path,
                key="story",
                content=json.dumps({"synopsis": "旧简介"}, ensure_ascii=False),
                version=1,
            )
        )
        world = {
            "no_power": False,
            "stage": "旧舞台",
            "power": "旧力量体系",
            "cost": "旧代价",
            "history": [],
            "factions": [],
            "constraints": [],
            "extra": [],
        }
        db.add(
            ProjectSetting(
                root_path=novel.root_path,
                key="world",
                content=json.dumps(world, ensure_ascii=False),
                version=1,
            )
        )
        db.add(
            NovelGenre(
                novel_id="n1",
                promise_note="旧主句",
                cost_ratio=5,
                version=1,
            )
        )
        await db.commit()


async def _seed_run(factory, *, thread: str = "set:") -> tuple[str, str]:
    async with factory() as db:
        session = await repo.create_session(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key=thread,
            make_current=True,
            now=_t(0),
        )
        run = await repo.create_run(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key=thread,
            session_id=session.id,
            now=_t(0),
        )
        await db.commit()
        return run.id, session.id


async def _submit(factory, text: str, *, command_id: str, thread: str) -> dict:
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
        {
            "thought": "写字段",
            "action": "tool",
            "tool": name,
            "args": args,
            "reply": "",
        },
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


async def _all_messages(factory) -> list[AgentMessage]:
    async with factory() as db:
        return list(
            (
                await db.scalars(
                    select(AgentMessage).order_by(AgentMessage.seq, AgentMessage.id)
                )
            ).all()
        )


async def _all_events(factory) -> list[AgentEvent]:
    async with factory() as db:
        return list(
            (await db.scalars(select(AgentEvent).order_by(AgentEvent.id))).all()
        )


async def _run_approved_tool(
    factory, tmp_path, monkeypatch, *, tool: str, args: dict, thread: str,
    command_prefix: str,
) -> tuple[str, str, object]:
    """驱动一次真实 worker+审批，返回 (run_id, approval_id, record)。"""
    monkeypatch.setattr(db_mod, "async_session", factory)
    _set_permission(monkeypatch)
    await _submit(factory, "请改字段", command_id=f"{command_prefix}-submit", thread=thread)
    client = _TextClient([_tool_action(tool, args), _final("改好了。")])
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
    return claimed[0].run_id, approval_id, record


# ── 1. write_chapter_fields：批准后真实写 + effect/回执 + undo ──────────


async def _approved_chapter_scenario(factory, tmp_path, monkeypatch):
    chapter_id = await _seed_chapter(factory, tmp_path)
    run_id, _approval_id, _record = await _run_approved_tool(
        factory,
        tmp_path,
        monkeypatch,
        tool="write_chapter_fields",
        args={
            "chapter_ref": "vol-1-ch-1",
            "fields": {"summary": "新概要", "word_target": 3000},
        },
        thread="ch:og",
        command_prefix="chapter-write",
    )
    async with factory() as db:
        chapter = await db.get(Chapter, chapter_id)
        assert chapter is not None
        assert chapter.summary == "新概要" and chapter.word_target == 3000
        assert chapter.version == 2
        rows = list((await db.scalars(select(AgentWriteEffect))).all())
        assert len(rows) == 2
        by_field = {r.field_path: r for r in rows}
        assert set(by_field) == {"summary", "word_target"}
        for effect in rows:
            assert effect.entity_type == "chapter"
            assert effect.entity_id == chapter_id
            assert effect.run_id == run_id
            assert effect.undoable is True
            assert effect.version_before == 1 and effect.version_after == 2
            assert effect.tool_call_id
            assert effect.receipt_message_id
        summary_effect = by_field["summary"]
        assert json.loads(summary_effect.before_json) == "旧概要"
        assert json.loads(summary_effect.after_json) == "新概要"
        target_effect = by_field["word_target"]
        assert json.loads(target_effect.before_json) == 2000
        assert json.loads(target_effect.after_json) == 3000
        message = await db.get(AgentMessage, summary_effect.receipt_message_id)
        assert message is not None
        assert message.role == "tool" and message.kind == "tool_result"
        assert message.tool_call_id == summary_effect.tool_call_id
        assert "已写入：" in message.content
        assert "章纲概要" in message.content
        payload = json.loads(message.payload_json)
        assert payload["tool"] == "write_chapter_fields"
        assert payload["ok"] is True
        assert payload["args"]["chapter_ref"] == "vol-1-ch-1"
        assert payload["run_id"] == run_id
        # 两步字段共用同一条回执，且只有一条 tool_result（未重复追加）
        assert target_effect.receipt_message_id == message.id
        results = await _count(
            db, AgentMessage, AgentMessage.role == "tool", AgentMessage.kind == "tool_result"
        )
        assert results == 1
        events = await _all_events(factory)
        write_events = [
            e for e in events if e.type == effects.EVENT_WRITE_EFFECT
        ]
        assert len(write_events) == 2
        for event in write_events:
            wp = json.loads(event.payload_json)
            assert wp["entity_type"] == "chapter"
            assert wp["receipt_message_id"] == message.id
            assert wp["effect_id"] in {r.id for r in rows}
        effect_id = summary_effect.id
        version_after = summary_effect.version_after

    async with factory() as db:
        undo = await cmd.dispatch_command(
            db,
            command_id="chapter-write-undo",
            user_id="u1",
            command_type="undo_effect",
            payload={"effect_id": effect_id, "expected_version": version_after},
            now=_t(30),
        )
        await db.commit()
        assert undo.result["outcome"] == "undone"
        assert undo.result["restored"] == "旧概要"
    async with factory() as db:
        chapter = await db.get(Chapter, chapter_id)
        assert chapter is not None
        assert chapter.summary == "旧概要" and chapter.word_target == 3000
        assert chapter.version == 3
        done = await effects.get_effect(db, effect_id)
        assert done is not None and done.undone_at is not None
        assert await _count(
            db, AgentEvent, AgentEvent.type == effects.EVENT_WRITE_EFFECT_UNDONE
        ) == 1


def test_approved_chapter_fields_effect_receipt_and_undo(tmp_path, monkeypatch):
    _run(
        tmp_path,
        lambda factory: _approved_chapter_scenario(factory, tmp_path, monkeypatch),
    )


async def _failed_chapter_rollback_scenario(factory, tmp_path, monkeypatch):
    chapter_id = await _seed_chapter(factory, tmp_path)
    monkeypatch.setattr(db_mod, "async_session", factory)
    _set_permission(monkeypatch)
    await _submit(factory, "请改章纲", command_id="chapter-fail-submit", thread="ch:og")
    client = _TextClient(
        [
            _tool_action(
                "write_chapter_fields",
                {
                    "chapter_ref": "vol-1-ch-1",
                    "fields": {"summary": "不应保留", "word_target": 9999},
                },
            ),
            _final("失败了。"),
        ]
    )
    _patch_client(monkeypatch, client)
    worker = _worker(
        factory, AgentLoopExecutor(approval_poll_interval_seconds=0.02)
    )
    claimed = await worker.claim_due()
    task = asyncio.create_task(worker.execute_claimed(claimed[0]))
    original_emit = effects.emit_effect_event
    try:
        approval_id = await _wait_for_pending_approval(
            factory, claimed[0].run_id
        )
        async with factory() as db:
            receipt = await cmd.dispatch_command(
                db,
                command_id="chapter-fail-approve",
                user_id="u1",
                command_type="approve",
                payload={"approval_id": approval_id},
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
        chapter = await db.get(Chapter, chapter_id)
        assert chapter is not None
        assert chapter.summary == "旧概要" and chapter.word_target == 2000
        assert chapter.version == 1
        assert await _count(db, AgentWriteEffect) == 0
        assert await _count(
            db, AgentEvent, AgentEvent.type == effects.EVENT_WRITE_EFFECT
        ) == 0
        messages = await _all_messages(factory)
        assert any(
            m.role == "tool"
            and m.kind == "tool_result"
            and "工具执行失败" in m.content
            for m in messages
        )
        assert not any(
            m.role == "tool"
            and m.kind == "tool_result"
            and "已写入" in m.content
            for m in messages
        )


def test_failed_chapter_write_transaction_rolls_back_without_half_write(
    tmp_path, monkeypatch
):
    _run(
        tmp_path,
        lambda factory: _failed_chapter_rollback_scenario(
            factory, tmp_path, monkeypatch
        ),
    )


# ── 2. write_settings_field：story runtime 审批 + 回执 + undo ─────────


async def _approved_story_scenario(factory, tmp_path, monkeypatch):
    await _seed_settings(factory, tmp_path)
    run_id, _approval_id, _record = await _run_approved_tool(
        factory,
        tmp_path,
        monkeypatch,
        tool="write_settings_field",
        args={"stype": "story", "field": "synopsis", "value": "新简介"},
        thread="set:",
        command_prefix="setting-story",
    )
    async with factory() as db:
        row = await db.get(ProjectSetting, (str(tmp_path / "novel"), "story"))
        assert row is not None
        assert json.loads(row.content)["synopsis"] == "新简介"
        assert row.version == 2
        effects_rows = list((await db.scalars(select(AgentWriteEffect))).all())
        assert len(effects_rows) == 1
        effect = effects_rows[0]
        assert effect.entity_type == "setting"
        assert effect.entity_id == "n1"
        assert effect.field_path == "story.synopsis"
        assert json.loads(effect.before_json) == "旧简介"
        assert json.loads(effect.after_json) == "新简介"
        assert effect.version_before == 1 and effect.version_after == 2
        assert effect.undoable is True and effect.receipt_message_id
        assert effect.run_id == run_id
        message = await db.get(AgentMessage, effect.receipt_message_id)
        assert message is not None
        assert message.role == "tool" and message.kind == "tool_result"
        assert "已写入：简介" in message.content
        payload = json.loads(message.payload_json)
        assert payload["tool"] == "write_settings_field"
        assert payload["args"] == {
            "stype": "story", "field": "synopsis", "value": "新简介",
        }
        assert payload["ok"] is True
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
        assert wp["before"] == "旧简介" and wp["after"] == "新简介"
        effect_id, version_after = effect.id, effect.version_after

    async with factory() as db:
        undo = await cmd.dispatch_command(
            db,
            command_id="setting-story-undo",
            user_id="u1",
            command_type="undo_effect",
            payload={"effect_id": effect_id, "expected_version": version_after},
            now=_t(30),
        )
        await db.commit()
        assert undo.result["outcome"] == "undone"
        assert undo.result["restored"] == "旧简介"
    async with factory() as db:
        row = await db.get(ProjectSetting, (str(tmp_path / "novel"), "story"))
        assert row is not None
        assert json.loads(row.content)["synopsis"] == "旧简介"
        assert row.version == 3
        assert await _count(
            db, AgentEvent, AgentEvent.type == effects.EVENT_WRITE_EFFECT_UNDONE
        ) == 1


def test_approved_settings_story_effect_receipt_and_undo(tmp_path, monkeypatch):
    _run(
        tmp_path,
        lambda factory: _approved_story_scenario(factory, tmp_path, monkeypatch),
    )


# ── 3. 其它设定面板 adapter：world / genre 写 + 版本保护 undo ────────────


async def _world_genre_adapter_scenario(factory, tmp_path):
    await _seed_settings(factory, tmp_path)
    run_id, _session_id = await _seed_run(factory, thread="set:")
    async with factory() as db:
        world_out = await setting_effects.write_settings_field_with_effect(
            db,
            run_id=run_id,
            user_id="u1",
            stype="world",
            field="power",
            value="新力量体系",
            tool_call_id="call-world",
        )
        await db.commit()
        assert world_out["changed"] is True
        assert world_out["before"] == "旧力量体系"
        assert world_out["after"] == "新力量体系"
        assert world_out["version_before"] == 1
        assert world_out["version_after"] == 2
        world_effect_id = world_out["effects"][0]["id"]
        assert world_out["effects"][0]["field_path"] == "world.power"

        genre_out = await setting_effects.write_settings_field_with_effect(
            db,
            run_id=run_id,
            user_id="u1",
            stype="genre",
            field="promise_note",
            value="新主句",
            tool_call_id="call-genre",
        )
        await db.commit()
        assert genre_out["changed"] is True
        assert genre_out["before"] == "旧主句"
        assert genre_out["after"] == "新主句"
        assert genre_out["version_before"] == 1
        assert genre_out["version_after"] == 2
        genre_effect_id = genre_out["effects"][0]["id"]

    async with factory() as db:
        row = await db.get(ProjectSetting, (str(tmp_path / "novel"), "world"))
        assert row is not None and row.version == 2
        genre = await db.get(NovelGenre, "n1")
        assert genre is not None and genre.promise_note == "新主句"
        assert genre.version == 2
        undo_world = await effects.undo_effect(
            db, effect_id=world_effect_id, user_id="u1", now=_t(20)
        )
        await db.commit()
        assert undo_world["restored"] == "旧力量体系"
        undo_genre = await effects.undo_effect(
            db, effect_id=genre_effect_id, user_id="u1", now=_t(21)
        )
        await db.commit()
        assert undo_genre["restored"] == "旧主句"
    async with factory() as db:
        row = await db.get(ProjectSetting, (str(tmp_path / "novel"), "world"))
        assert row is not None
        assert json.loads(row.content)["power"] == "旧力量体系"
        assert row.version == 3
        genre = await db.get(NovelGenre, "n1")
        assert genre is not None and genre.promise_note == "旧主句"
        assert genre.version == 3


def test_settings_world_and_genre_adapter_write_undo(tmp_path):
    _run(tmp_path, lambda factory: _world_genre_adapter_scenario(factory, tmp_path))


async def _chapter_conflict_scenario(factory, tmp_path):
    chapter_id = await _seed_chapter(factory, tmp_path)
    run_id, _session_id = await _seed_run(factory, thread="ch:og")
    async with factory() as db:
        out = await chapter_effects.write_chapter_fields_with_effect(
            db,
            run_id=run_id,
            user_id="u1",
            chapter_ref="vol-1-ch-1",
            fields={"summary": "新概要"},
            tool_call_id="call-conflict",
        )
        await db.commit()
        assert out["changed"] is True
        effect_id = out["effects"][0]["id"]
        assert out["version_after"] == 2
    # 作者后续直接修改 Chapter ORM 行（before_update 监听推进版本）→ 撤销冲突
    async with factory() as db:
        row = await db.get(Chapter, chapter_id)
        assert row is not None
        row.summary = "作者后改"
        await db.commit()
        assert row.version == 3
    async with factory() as db:
        with pytest.raises(effects.WriteEffectConflictError) as exc_info:
            await effects.undo_effect(db, effect_id=effect_id, user_id="u1")
        assert exc_info.value.details["reason"] == "version_mismatch"
        await db.rollback()
    async with factory() as db:
        row = await db.get(Chapter, chapter_id)
        assert row is not None and row.summary == "作者后改"
        done = await effects.get_effect(db, effect_id)
        assert done is not None and done.undone_at is None


async def _world_list_adapter_scenario(factory, tmp_path):
    await _seed_settings(factory, tmp_path)
    run_id, _session_id = await _seed_run(factory, thread="set:")
    async with factory() as db:
        out = await setting_effects.write_settings_field_with_effect(
            db,
            run_id=run_id,
            user_id="u1",
            stype="world",
            field="history",
            value=[{"key": "旧事", "value": "内容"}],
            tool_call_id="call-world-list",
        )
        await db.commit()
        assert out["before"] == []
        assert out["after"] == [{"key": "旧事", "value": "内容"}]
        assert out["version_before"] == 1 and out["version_after"] == 2
        effect_id = out["effects"][0]["id"]
    async with factory() as db:
        undo = await effects.undo_effect(
            db, effect_id=effect_id, user_id="u1", now=_t(20)
        )
        await db.commit()
        assert undo["restored"] == []
    async with factory() as db:
        row = await db.get(ProjectSetting, (str(tmp_path / "novel"), "world"))
        assert row is not None
        assert json.loads(row.content)["history"] == []
        assert row.version == 3


def test_settings_world_list_can_be_restored_to_empty_default(tmp_path):
    _run(tmp_path, lambda factory: _world_list_adapter_scenario(factory, tmp_path))


def test_chapter_adapter_rejects_undo_after_later_version_change(tmp_path):
    _run(tmp_path, lambda factory: _chapter_conflict_scenario(factory, tmp_path))
