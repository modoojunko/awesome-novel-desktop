"""c-agent-runtime-sqlite 2.5：写 effect + 版本保护撤销 + volume adapter 实切。

覆盖：effect 记录/查询/回执关联、业务写与 effect 同事务（回滚无半写）、未接
adapter 拒绝、版本冲突（版本变更 / 同版本值变更 / 预期版本不匹配）、重复撤销
幂等（同 command id 重放）与旧撤销不可二次执行、undo 回执消息/事件、权限归属、
文件型 staged apply 原语的原子替换/预期 sha 冲突/幂等重试。
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta

import pytest
from sqlalchemy import event, func, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import models  # noqa: F401 —— 注册 Base.metadata 全部表
from assistant import agent_command_service as cmd
from assistant import agent_repository as repo
from assistant import agent_staged_apply as staged
from assistant import agent_volume_effect_adapter as volume_effects
from assistant import agent_write_effect_service as effects
from db import Base
from models.agent_runtime import (
    AgentCommand,
    AgentEvent,
    AgentMessage,
    AgentWriteEffect,
)
from models.project import Novel
from models.volume import Volume
from volumes.schemas import VolumeUpdate
from volumes.service import update_volume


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


def _run(tmp_path, scenario, name="agent_write_effects.db"):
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


async def _seed(factory) -> dict:
    """Novel + Volume(version 1) + Session + Running run + 一条回执消息。"""
    async with factory() as db:
        db.add(
            Novel(
                id="n1",
                user_id="u1",
                name="测试书",
                slug="effects-book",
                root_path="/tmp/effects-book",
            )
        )
        await db.flush()
        volume = Volume(
            project_id="n1",
            volume_no=1,
            title="旧卷名",
            summary="旧主旨",
            core_conflict="旧冲突",
            ending="旧结尾",
            chapter_target=3,
            antagonist_type="人物",
            antagonist_line="旧反派",
        )
        db.add(volume)
        await db.flush()
        session = await repo.create_session(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            make_current=True,
            now=_t(0),
        )
        run = await repo.create_run(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            session_id=session.id,
            now=_t(0),
        )
        receipt = await repo.append_message(
            db,
            session.id,
            role="assistant",
            kind="write_receipt",
            content="助手写入回执",
            run_id=run.id,
            user_id="u1",
        )
        await db.commit()
        return {
            "novel_id": "n1",
            "user_id": "u1",
            "volume_id": volume.id,
            "volume_ref": "vol-1",
            "session_id": session.id,
            "run_id": run.id,
            "receipt_id": receipt.id,
        }


async def _write_title(factory, env, *, title="新卷名", receipt_id=None) -> dict:
    async with factory() as db:
        out = await volume_effects.write_volume_fields_with_effect(
            db,
            run_id=env["run_id"],
            user_id="u1",
            ref="vol-1",
            fields={"title": title},
            tool_call_id="call-title",
            receipt_message_id=receipt_id,
        )
        await db.commit()
        return out


async def _message_event_counts(db) -> tuple[int, int]:
    return (
        await _count(db, AgentMessage),
        await _count(db, AgentEvent),
    )


# ── 1. effect 记录 / 查询 / 回执关联 / 未接 adapter 拒绝 ───────────────


async def _record_query_scenario(factory):
    env = await _seed(factory)
    async with factory() as db:
        eff = await effects.record_effect(
            db,
            run_id=env["run_id"],
            entity_type="volume",
            entity_id=env["volume_id"],
            field_path="title",
            before="旧卷名",
            after="新卷名",
            version_before=1,
            version_after=2,
            undoable=True,
            tool_call_id="call-7",
            receipt_message_id=env["receipt_id"],
        )
        await db.flush()
        effect_id = eff.id
        # 未绑定回执的 effect 之后可 attach；同会话校验
        eff2 = await effects.record_effect(
            db,
            run_id=env["run_id"],
            entity_type="volume",
            entity_id=env["volume_id"],
            field_path="summary",
            before="旧主旨",
            after="新主旨",
            version_before=1,
            version_after=2,
            undoable=True,
            tool_call_id="call-8",
        )
        await effects.attach_receipt(
            db, effect_ids=[eff2.id], receipt_message_id=env["receipt_id"]
        )
        await db.commit()
        second_id = eff2.id

    async with factory() as db:
        row = await effects.get_effect(db, effect_id)
        assert row is not None
        assert row.receipt_message_id == env["receipt_id"]
        d = effects.effect_to_dict(row)
        assert d["entity_type"] == "volume" and d["field_path"] == "title"
        assert d["before"] == "旧卷名" and d["after"] == "新卷名"
        assert d["version_before"] == 1 and d["version_after"] == 2
        assert d["undoable"] is True and d["undo_available"] is True
        assert d["undo_unavailable_reason"] is None
        rows = await effects.list_effects(
            db, run_id=env["run_id"], receipt_message_id=env["receipt_id"]
        )
        assert {r.id for r in rows} == {effect_id, second_id}
        assert await _count(db, AgentWriteEffect) == 2
        # 查询按实体/字段过滤
        by_entity = await effects.list_effects(
            db, entity_type="volume", entity_id=env["volume_id"], include_undone=False
        )
        assert len(by_entity) == 2

    # 未接 adapter 的实体不能记成 undoable；只能记审计行（undoable=False）
    async with factory() as db:
        before = await _count(db, AgentWriteEffect)
        with pytest.raises(effects.WriteEffectNotUndoableError) as exc_info:
            await effects.record_effect(
                db,
                run_id=env["run_id"],
                entity_type="unknown_entity",
                entity_id="ch-1",
                field_path="summary",
                before="a",
                after="b",
                version_before=1,
                version_after=2,
                undoable=True,
            )
        assert exc_info.value.code == "effect_not_undoable"
        assert exc_info.value.details["reason"] == "adapter_missing"
        await db.rollback()
        assert await _count(db, AgentWriteEffect) == before

        # 已接 adapter 但不支持的字段也不能标 undoable
        with pytest.raises(effects.WriteEffectNotUndoableError) as exc_info:
            await effects.record_effect(
                db,
                run_id=env["run_id"],
                entity_type="volume",
                entity_id=env["volume_id"],
                field_path="version",
                before=1,
                after=2,
                version_before=1,
                version_after=2,
                undoable=True,
            )
        assert exc_info.value.details["reason"] == "field_not_supported"
        await db.rollback()

        audit = await effects.record_effect(
            db,
            run_id=env["run_id"],
            entity_type="character",
            entity_id="ch-1",
            field_path="summary",
            before="a",
            after="b",
            version_before=None,
            version_after=None,
            undoable=False,
        )
        await db.commit()
        assert audit.undoable is False
        assert effects.effect_to_dict(audit)["undo_available"] is False
        assert effects.effect_to_dict(audit)["undo_unavailable_reason"] == "not_undoable"

    # 可撤销 effect 必须真有版本推进；非法 before/after 不可 JSON 化要拒绝
    async with factory() as db:
        with pytest.raises(effects.WriteEffectValidationError):
            await effects.record_effect(
                db,
                run_id=env["run_id"],
                entity_type="volume",
                entity_id=env["volume_id"],
                field_path="title",
                before="a",
                after="b",
                version_before=2,
                version_after=2,
                undoable=True,
            )
        await db.rollback()
        with pytest.raises(effects.WriteEffectValidationError):
            await effects.record_effect(
                db,
                run_id=env["run_id"],
                entity_type="volume",
                entity_id=env["volume_id"],
                field_path="title",
                before=object(),
                after="b",
                version_before=1,
                version_after=2,
                undoable=False,
            )
        await db.rollback()
        # 回执消息必须属于该 run 的会话
        with pytest.raises(effects.WriteEffectValidationError):
            await effects.record_effect(
                db,
                run_id=env["run_id"],
                entity_type="volume",
                entity_id=env["volume_id"],
                field_path="title",
                before="a",
                after="b",
                version_before=1,
                version_after=2,
                undoable=True,
                receipt_message_id="no-such-message",
            )
        await db.rollback()


def test_record_query_receipt_and_unsupported_entity_rejected(tmp_path):
    _run(tmp_path, _record_query_scenario)


# ── 2. 真实实体：业务写 + effect 同事务、同事务回滚无半写 ───────────────


async def _volume_write_rollback_scenario(factory):
    env = await _seed(factory)
    async with factory() as db:
        out = await volume_effects.write_volume_fields_with_effect(
            db,
            run_id=env["run_id"],
            user_id="u1",
            ref="vol-1",
            fields={"title": "新卷名", "summary": "新主旨", "chapter_target": 5},
            tool_call_id="call-1",
            receipt_message_id=env["receipt_id"],
        )
        assert out["changed"] is True
        assert out["version_before"] == 1 and out["version_after"] == 2
        assert out["fields"] == ["title", "summary", "chapter_target"]
        rows = await effects.list_effects(db, run_id=env["run_id"])
        assert len(rows) == 3
        for row in rows:
            assert row.undoable is True
            assert row.version_before == 1 and row.version_after == 2
            assert row.receipt_message_id == env["receipt_id"]
            assert row.tool_call_id == "call-1"
            assert row.entity_type == "volume" and row.entity_id == env["volume_id"]
        by_field = {r.field_path: r for r in rows}
        assert json.loads(by_field["title"].before_json) == "旧卷名"
        assert json.loads(by_field["title"].after_json) == "新卷名"
        assert json.loads(by_field["chapter_target"].before_json) == 3
        assert json.loads(by_field["chapter_target"].after_json) == 5
        await db.commit()
        effect_ids = [r.id for r in rows]

    async with factory() as db:
        volume = await db.get(Volume, env["volume_id"])
        assert volume.title == "新卷名"
        assert volume.summary == "新主旨"
        assert volume.chapter_target == 5
        assert volume.version == 2
        events = list(
            (
                await db.scalars(
                    select(AgentEvent).where(AgentEvent.type == effects.EVENT_WRITE_EFFECT)
                )
            ).all()
        )
        assert len(events) == 3
        assert {json.loads(e.payload_json)["effect_id"] for e in events} == set(effect_ids)
        first_payload = json.loads(events[0].payload_json)
        assert first_payload["entity_type"] == "volume"
        assert "before" in first_payload and "after" in first_payload
        assert "version_after" in first_payload and first_payload["undoable"] is True

    # 显式 rollback：volume 字段、version、effect、event 一起消失
    async with factory() as db:
        await volume_effects.write_volume_fields_with_effect(
            db,
            run_id=env["run_id"],
            user_id="u1",
            ref="vol-1",
            fields={"title": "不应保留", "summary": "也不应保留"},
            tool_call_id="call-rollback",
        )
        await db.rollback()
    async with factory() as db:
        volume = await db.get(Volume, env["volume_id"])
        assert volume.title == "新卷名" and volume.summary == "新主旨"
        assert volume.version == 2
        assert await _count(db, AgentWriteEffect) == 3
        assert await _count(db, AgentEvent, AgentEvent.type == effects.EVENT_WRITE_EFFECT) == 3

    # 校验失败：business write 未发生，effect 也不会留下
    async with factory() as db:
        with pytest.raises(effects.WriteEffectValidationError):
            await volume_effects.write_volume_fields_with_effect(
                db,
                run_id=env["run_id"],
                user_id="u1",
                ref="vol-1",
                fields={"antagonist_type": "外星人"},
            )
        await db.rollback()
        with pytest.raises(effects.WriteEffectValidationError):
            await volume_effects.write_volume_fields_with_effect(
                db,
                run_id=env["run_id"],
                user_id="u1",
                ref="vol-1",
                fields={"unknown_field": "x"},
            )
        await db.rollback()
    async with factory() as db:
        assert await _count(db, AgentWriteEffect) == 3
        assert await _count(db, AgentEvent, AgentEvent.type == effects.EVENT_WRITE_EFFECT) == 3
        assert (await db.get(Volume, env["volume_id"])).title == "新卷名"

    # 业务值已经写完、effect 记录时失败：同一事务回滚后没有半写
    async with factory() as db:
        original = effects.record_effect

        async def _boom(*_args, **_kwargs):
            raise RuntimeError("simulated effect write failure")

        effects.record_effect = _boom
        try:
            with pytest.raises(RuntimeError):
                await volume_effects.write_volume_fields_with_effect(
                    db,
                    run_id=env["run_id"],
                    user_id="u1",
                    ref="vol-1",
                    fields={"title": "也不应留下"},
                )
        finally:
            effects.record_effect = original
        await db.rollback()
    async with factory() as db:
        volume = await db.get(Volume, env["volume_id"])
        assert volume.title == "新卷名" and volume.version == 2
        assert await _count(db, AgentWriteEffect) == 3
        assert await _count(db, AgentEvent, AgentEvent.type == effects.EVENT_WRITE_EFFECT) == 3

    # 无变化的同值写：不推进版本、不记假 effect
    async with factory() as db:
        unchanged = await volume_effects.write_volume_fields_with_effect(
            db,
            run_id=env["run_id"],
            user_id="u1",
            ref="vol-1",
            fields={"title": "新卷名"},
        )
        assert unchanged["changed"] is False and unchanged["effects"] == []
        await db.commit()
    async with factory() as db:
        assert (await db.get(Volume, env["volume_id"])).version == 2
        assert await _count(db, AgentWriteEffect) == 3


def test_volume_write_and_effect_share_transaction_with_clean_rollback(tmp_path):
    _run(tmp_path, _volume_write_rollback_scenario)


# ── 3. undo：成功、回执/事件、同 command id 重放、旧撤销不可二次 ─────────


async def _undo_success_scenario(factory):
    env = await _seed(factory)
    out = await _write_title(factory, env, receipt_id=env["receipt_id"])
    effect_id = out["effects"][0]["id"]
    assert out["effects"][0]["undo_available"] is True
    assert out["effects"][0]["after"] == "新卷名"

    async with factory() as db:
        receipt = await cmd.dispatch_command(
            db,
            command_id="undo-1",
            user_id="u1",
            command_type="undo_effect",
            payload={"effect_id": effect_id, "expected_version": 2},
            now=_t(10),
        )
        await db.commit()
        result = receipt.result
        assert receipt.replayed is False
        assert receipt.novel_id == "n1"
        assert receipt.thread_key == "tab"
        assert receipt.session_id == env["session_id"]
        assert result["outcome"] == "undone"
        assert result["effect_id"] == effect_id
        assert result["restored"] == "旧卷名" and result["before"] == "旧卷名"
        assert result["after"] == "新卷名"
        assert result["version_before"] == 2 and result["version_after"] == 3
        assert result["undo_version"] == 2
        assert result["effect_version_before"] == 1
        assert result["effect_version_after"] == 2
        assert result["receipt_message_id"]
        assert result["event_seq"] >= 1
        undo_message_id = result["receipt_message_id"]
        event_id = result["event_id"]

    async with factory() as db:
        volume = await db.get(Volume, env["volume_id"])
        assert volume.title == "旧卷名" and volume.version == 3
        effect = await effects.get_effect(db, effect_id)
        assert effect.undone_at is not None
        assert effect.receipt_message_id == env["receipt_id"]
        view = effects.effect_to_dict(effect)
        assert view["undo_available"] is False
        assert view["undo_unavailable_reason"] == "effect_already_undone"
        message = await db.get(AgentMessage, undo_message_id)
        assert message.kind == effects.MESSAGE_KIND_WRITE_EFFECT_UNDO
        assert message.role == "assistant" and message.run_id == env["run_id"]
        msg_payload = json.loads(message.payload_json)
        assert msg_payload["effect_id"] == effect_id
        assert msg_payload["restored"] == "旧卷名"
        assert msg_payload["replaced"] == "新卷名"
        assert msg_payload["version_after"] == 3
        event = await db.get(AgentEvent, event_id)
        assert event.type == effects.EVENT_WRITE_EFFECT_UNDONE
        ev_payload = json.loads(event.payload_json)
        assert ev_payload["effect_id"] == effect_id
        assert ev_payload["undo_receipt_message_id"] == undo_message_id
        assert ev_payload["restored"] == "旧卷名"
        command_row = await repo.get_command(db, "undo-1")
        assert command_row is not None
        assert json.loads(command_row.result_json)["outcome"] == "undone"
        baseline = (
            await _count(db, AgentMessage),
            await _count(db, AgentEvent),
            await _count(db, AgentWriteEffect),
            await _count(db, AgentCommand),
        )

    # 同一 command id 重放：返回原结果，不产生第二条消息/事件/业务写
    async with factory() as db:
        replay = await cmd.dispatch_command(
            db,
            command_id="undo-1",
            user_id="u1",
            command_type="undo_effect",
            payload={"effect_id": effect_id, "expected_version": 2},
            now=_t(11),
        )
        await db.commit()
        assert replay.replayed is True
        assert replay.result == result
        assert (
            await _count(db, AgentMessage),
            await _count(db, AgentEvent),
            await _count(db, AgentWriteEffect),
            await _count(db, AgentCommand),
        ) == baseline
        assert (await db.get(Volume, env["volume_id"])).version == 3

    # 换新 command id 再撤销同一条已撤销 effect：拒绝，不二次写
    async with factory() as db:
        with pytest.raises(cmd.CommandRejectedError) as exc_info:
            await cmd.dispatch_command(
                db,
                command_id="undo-2",
                user_id="u1",
                command_type="undo_effect",
                payload={"effect_id": effect_id},
                now=_t(12),
            )
        assert exc_info.value.code == "effect_already_undone"
        await db.rollback()
        assert await repo.get_command(db, "undo-2") is None
    async with factory() as db:
        assert (
            await _count(db, AgentMessage),
            await _count(db, AgentEvent),
            await _count(db, AgentWriteEffect),
            await _count(db, AgentCommand),
        ) == baseline
        assert (await db.get(Volume, env["volume_id"])).title == "旧卷名"
        # 直接调 service 也一样拒绝
        with pytest.raises(effects.WriteEffectAlreadyUndoneError):
            await effects.undo_effect(db, effect_id=effect_id, user_id="u1")
        await db.rollback()


def test_undo_effect_success_receipt_event_replay_and_no_second_undo(tmp_path):
    _run(tmp_path, _undo_success_scenario)


async def _undo_failure_rollback_scenario(factory):
    env = await _seed(factory)
    out = await _write_title(factory, env)
    effect_id = out["effects"][0]["id"]
    async with factory() as db:
        messages_before = await _count(db, AgentMessage)
        events_before = await _count(db, AgentEvent)

    # 撤销已恢复业务值并写了回执消息，但事件写入失败：SAVEPOINT 回滚必须把
    # 业务值恢复、undone_at 占用、回执消息、命令占位全部撤回（无半写）。
    original = repo.append_event

    async def _boom(*_args, **_kwargs):
        raise RuntimeError("simulated undo event failure")

    repo.append_event = _boom
    try:
        async with factory() as db:
            with pytest.raises(RuntimeError):
                await cmd.dispatch_command(
                    db,
                    command_id="undo-fail-event",
                    user_id="u1",
                    command_type="undo_effect",
                    payload={"effect_id": effect_id},
                    now=_t(15),
                )
            await db.rollback()
    finally:
        repo.append_event = original

    async with factory() as db:
        volume = await db.get(Volume, env["volume_id"])
        assert volume.title == "新卷名" and volume.version == 2
        effect = await effects.get_effect(db, effect_id)
        assert effect.undone_at is None
        assert await _count(db, AgentMessage) == messages_before
        assert await _count(db, AgentEvent) == events_before
        assert await _count(db, AgentCommand, AgentCommand.command_id == "undo-fail-event") == 0
        assert await _count(
            db, AgentEvent, AgentEvent.type == effects.EVENT_WRITE_EFFECT_UNDONE
        ) == 0
        # 回滚后同一 effect 仍可被正常撤销（失败未把它标成已撤销）
        receipt = await cmd.dispatch_command(
            db,
            command_id="undo-after-failure",
            user_id="u1",
            command_type="undo_effect",
            payload={"effect_id": effect_id},
            now=_t(16),
        )
        await db.commit()
        assert receipt.result["outcome"] == "undone"
    async with factory() as db:
        assert (await db.get(Volume, env["volume_id"])).title == "旧卷名"


def test_undo_effect_failure_after_restore_rolls_back_all_writes(tmp_path):
    _run(tmp_path, _undo_failure_rollback_scenario)


# ── 4. 版本冲突：后续修改、改回 after、同版本值变化、expected_version ──


async def _undo_conflict_scenario(factory):
    env = await _seed(factory)
    out = await _write_title(factory, env)
    effect_id = out["effects"][0]["id"]

    # 作者随后用普通 update_volume 改写 → 版本继续推进
    async with factory() as db:
        project = await db.get(Novel, "n1")
        await update_volume(db, project, "vol-1", VolumeUpdate(title="作者改的标题"))
        assert (await db.get(Volume, env["volume_id"])).version == 3

    async with factory() as db:
        counts_before = await _message_event_counts(db)
        with pytest.raises(cmd.CommandRejectedError) as exc_info:
            await cmd.dispatch_command(
                db,
                command_id="undo-conflict-1",
                user_id="u1",
                command_type="undo_effect",
                payload={"effect_id": effect_id},
                now=_t(11),
            )
        assert exc_info.value.code == "effect_version_conflict"
        assert exc_info.value.details["reason"] == "version_mismatch"
        assert exc_info.value.details["expected_version"] == 2
        assert exc_info.value.details["current_version"] == 3
        assert "没有被覆盖" in str(exc_info.value)
        await db.rollback()
        assert await repo.get_command(db, "undo-conflict-1") is None
    async with factory() as db:
        assert (await db.get(Volume, env["volume_id"])).title == "作者改的标题"
        assert (await effects.get_effect(db, effect_id)).undone_at is None
        assert await _message_event_counts(db) == counts_before
        assert await _count(
            db, AgentEvent, AgentEvent.type == effects.EVENT_WRITE_EFFECT_UNDONE
        ) == 0

    # 作者又改回 after 的值：值相等但版本已前进 → 仍冲突（版本保护不能靠值绕过）
    async with factory() as db:
        project = await db.get(Novel, "n1")
        await update_volume(db, project, "vol-1", VolumeUpdate(title="新卷名"))
        assert (await db.get(Volume, env["volume_id"])).version == 4
    async with factory() as db:
        with pytest.raises(cmd.CommandRejectedError) as exc_info:
            await cmd.dispatch_command(
                db,
                command_id="undo-conflict-2",
                user_id="u1",
                command_type="undo_effect",
                payload={"effect_id": effect_id},
            )
        assert exc_info.value.code == "effect_version_conflict"
        assert exc_info.value.details["reason"] == "version_mismatch"
        assert exc_info.value.details["current_version"] == 4
        await db.rollback()
    async with factory() as db:
        assert (await db.get(Volume, env["volume_id"])).title == "新卷名"
        assert (await effects.get_effect(db, effect_id)).undone_at is None

    # expected_version 与 effect.version_after 不一致：拒绝、不写
    async with factory() as db:
        with pytest.raises(cmd.CommandRejectedError) as exc_info:
            await cmd.dispatch_command(
                db,
                command_id="undo-expected-1",
                user_id="u1",
                command_type="undo_effect",
                payload={"effect_id": effect_id, "expected_version": 99},
            )
        assert exc_info.value.code == "effect_version_conflict"
        assert exc_info.value.details["reason"] == "expected_version_mismatch"
        await db.rollback()


def test_undo_effect_rejects_version_conflicts_even_when_value_reverted(tmp_path):
    _run(tmp_path, _undo_conflict_scenario)


async def _value_mismatch_scenario(factory):
    env = await _seed(factory)
    out = await _write_title(factory, env)
    effect_id = out["effects"][0]["id"]

    # 用 Core UPDATE 绕过 ORM before_update：版本仍是 2，但当前值不再是 after
    async with factory() as db:
        await db.execute(
            update(Volume)
            .where(Volume.id == env["volume_id"])
            .values(title="绕过版本直接改")
        )
        await db.commit()
    async with factory() as db:
        volume = await db.get(Volume, env["volume_id"])
        assert volume.version == 2 and volume.title == "绕过版本直接改"
        with pytest.raises(cmd.CommandRejectedError) as exc_info:
            await cmd.dispatch_command(
                db,
                command_id="undo-value-mismatch",
                user_id="u1",
                command_type="undo_effect",
                payload={"effect_id": effect_id},
            )
        assert exc_info.value.code == "effect_version_conflict"
        assert exc_info.value.details["reason"] == "value_mismatch"
        await db.rollback()
    async with factory() as db:
        assert (await db.get(Volume, env["volume_id"])).title == "绕过版本直接改"
        assert (await effects.get_effect(db, effect_id)).undone_at is None
        assert await _count(
            db, AgentEvent, AgentEvent.type == effects.EVENT_WRITE_EFFECT_UNDONE
        ) == 0


def test_undo_effect_rejects_value_mismatch_at_same_entity_version(tmp_path):
    _run(tmp_path, _value_mismatch_scenario)


async def _sibling_undo_limitation_scenario(factory):
    env = await _seed(factory)
    async with factory() as db:
        out = await volume_effects.write_volume_fields_with_effect(
            db,
            run_id=env["run_id"],
            user_id="u1",
            ref="vol-1",
            fields={"title": "新卷名", "summary": "新主旨"},
            tool_call_id="call-multi",
        )
        await db.commit()
        assert out["version_after"] == 2
        by_field = {e["field_path"]: e["id"] for e in out["effects"]}
        assert set(by_field) == {"title", "summary"}
        title_id, summary_id = by_field["title"], by_field["summary"]

    # 同一写入拆成逐字段 effect：撤销 title 后实体版本推进，兄弟 summary 的
    # effect 按「实体被后续修改」版本冲突拒绝，不会覆盖/重复写（已记录的保守限制）。
    async with factory() as db:
        undo = await cmd.dispatch_command(
            db,
            command_id="undo-sibling-title",
            user_id="u1",
            command_type="undo_effect",
            payload={"effect_id": title_id},
            now=_t(20),
        )
        await db.commit()
        assert undo.result["restored"] == "旧卷名"
    async with factory() as db:
        volume = await db.get(Volume, env["volume_id"])
        assert volume is not None
        assert volume.title == "旧卷名" and volume.summary == "新主旨"
        assert volume.version == 3
        with pytest.raises(cmd.CommandRejectedError) as exc_info:
            await cmd.dispatch_command(
                db,
                command_id="undo-sibling-summary",
                user_id="u1",
                command_type="undo_effect",
                payload={"effect_id": summary_id},
                now=_t(21),
            )
        assert exc_info.value.code == "effect_version_conflict"
        assert exc_info.value.details["reason"] == "version_mismatch"
        await db.rollback()
    async with factory() as db:
        volume = await db.get(Volume, env["volume_id"])
        assert volume is not None and volume.summary == "新主旨"
        assert (await effects.get_effect(db, summary_id)).undone_at is None


def test_multi_field_write_sibling_effect_undo_conflict_is_conservative(tmp_path):
    _run(tmp_path, _sibling_undo_limitation_scenario)


# ── 5. 未接 adapter / 不可撤销 / 归属 / 所有者校验 ─────────────────────


async def _not_undoable_scenario(factory):
    env = await _seed(factory)
    out = await _write_title(factory, env)
    effect_id = out["effects"][0]["id"]

    # 归属：别人的用户永远看不到/撤不了这条 effect
    async with factory() as db:
        with pytest.raises(cmd.CommandRejectedError) as exc_info:
            await cmd.dispatch_command(
                db,
                command_id="undo-other-user",
                user_id="u2",
                command_type="undo_effect",
                payload={"effect_id": effect_id},
            )
        assert exc_info.value.code == "effect_not_found"
        await db.rollback()
        assert await repo.get_command(db, "undo-other-user") is None
        with pytest.raises(effects.WriteEffectNotFoundError):
            await effects.undo_effect(db, effect_id=effect_id, user_id="u2")
        await db.rollback()
    async with factory() as db:
        assert (await db.get(Volume, env["volume_id"])).title == "新卷名"

    # 未接 adapter：即使 effect 标成 undoable，也拒绝自动覆盖
    effects.unregister_adapter("volume")
    try:
        async with factory() as db:
            with pytest.raises(cmd.CommandRejectedError) as exc_info:
                await cmd.dispatch_command(
                    db,
                    command_id="undo-adapter-missing",
                    user_id="u1",
                    command_type="undo_effect",
                    payload={"effect_id": effect_id},
                )
            assert exc_info.value.code == "effect_not_undoable"
            assert exc_info.value.details["reason"] == "adapter_missing"
            await db.rollback()
    finally:
        volume_effects.register_volume_effect_adapter()

    async with factory() as db:
        assert (await db.get(Volume, env["volume_id"])).title == "新卷名"
        assert (await effects.get_effect(db, effect_id)).undone_at is None
        assert await _count(
            db, AgentCommand, AgentCommand.command_id == "undo-adapter-missing"
        ) == 0
        assert await _count(
            db, AgentEvent, AgentEvent.type == effects.EVENT_WRITE_EFFECT_UNDONE
        ) == 0

    # 明确标注 undoable=False 的审计 effect：不提供撤销命令
    async with factory() as db:
        audit = await effects.record_effect(
            db,
            run_id=env["run_id"],
            entity_type="volume",
            entity_id=env["volume_id"],
            field_path="title",
            before="新卷名",
            after="审计写入",
            version_before=None,
            version_after=None,
            undoable=False,
        )
        await db.commit()
        audit_id = audit.id
    async with factory() as db:
        with pytest.raises(cmd.CommandRejectedError) as exc_info:
            await cmd.dispatch_command(
                db,
                command_id="undo-not-undoable",
                user_id="u1",
                command_type="undo_effect",
                payload={"effect_id": audit_id},
            )
        assert exc_info.value.code == "effect_not_undoable"
        assert exc_info.value.details["reason"] == "marked_not_undoable"
        await db.rollback()
    async with factory() as db:
        assert (await db.get(Volume, env["volume_id"])).title == "新卷名"
        assert await _count(
            db, AgentCommand, AgentCommand.command_id == "undo-not-undoable"
        ) == 0
        # 不存在的 effect 也明确拒绝，不落命令占位
        with pytest.raises(cmd.CommandRejectedError) as exc_info:
            await cmd.dispatch_command(
                db,
                command_id="undo-missing",
                user_id="u1",
                command_type="undo_effect",
                payload={"effect_id": "no-such-effect"},
            )
        assert exc_info.value.code == "effect_not_found"
        await db.rollback()
        assert await repo.get_command(db, "undo-missing") is None


def test_undo_effect_rejects_missing_adapter_not_undoable_and_other_user(tmp_path):
    _run(tmp_path, _not_undoable_scenario)


async def _not_undoable_field_scenario(factory):
    env = await _seed(factory)
    # 直接构造一条 undoable=True 但字段已不受 adapter 支持的旧行，验证 service 层拒绝
    async with factory() as db:
        row = AgentWriteEffect(
            run_id=env["run_id"],
            entity_type="volume",
            entity_id=env["volume_id"],
            field_path="not_a_field",
            before_json='"a"',
            after_json='"b"',
            version_before=1,
            version_after=2,
            undoable=True,
        )
        db.add(row)
        await db.commit()
        row_id = row.id
    async with factory() as db:
        with pytest.raises(effects.WriteEffectNotUndoableError) as exc_info:
            await effects.undo_effect(db, effect_id=row_id, user_id="u1")
        assert exc_info.value.details["reason"] == "field_not_supported"
        await db.rollback()
        assert effects.effect_to_dict(await effects.get_effect(db, row_id))[
            "undo_unavailable_reason"
        ] == "field_not_supported"


def test_undo_effect_rejects_field_without_adapter_support(tmp_path):
    _run(tmp_path, _not_undoable_field_scenario)


# ── 6. 文件型 staged apply 原语 ────────────────────────────────────────


def test_staged_apply_atomic_expected_sha_idempotent_and_path_guard(tmp_path):
    root = tmp_path / "book"
    root.mkdir()
    first = staged.staged_write_text(str(root), "outline/volume-1.yaml", "a: 1\n")
    assert first.changed is True and first.bytes_written == len(b"a: 1\n")
    target = root / "outline" / "volume-1.yaml"
    assert target.read_text(encoding="utf-8") == "a: 1\n"
    assert staged.current_sha256(str(root), "outline/volume-1.yaml") == first.after_sha256
    assert not list(target.parent.glob("*.staged"))

    # 幂等重试：目标内容相同 → 不写盘、changed=False
    again = staged.staged_write_text(
        str(root), "outline/volume-1.yaml", "a: 1\n",
        expected_sha256=first.after_sha256,
    )
    assert again.changed is False and again.bytes_written == 0
    assert again.before_sha256 == again.after_sha256 == first.after_sha256

    # 预期 sha 不匹配（别人先改过）→ 拒绝覆盖
    with pytest.raises(staged.StagedApplyConflictError) as exc_info:
        staged.staged_write_text(
            str(root), "outline/volume-1.yaml", "a: 2\n",
            expected_sha256="deadbeef",
        )
    assert exc_info.value.code == "staged_apply_conflict"
    assert target.read_text(encoding="utf-8") == "a: 1\n"

    changed = staged.staged_write_text(
        str(root), "outline/volume-1.yaml", "a: 2\n",
        expected_sha256=first.after_sha256,
    )
    assert changed.changed is True
    assert target.read_text(encoding="utf-8") == "a: 2\n"

    for bad in ("../outside.txt", "/tmp/outside.txt", ""):
        with pytest.raises(staged.StagedApplyPathError):
            staged.staged_write_text(str(root), bad, "x")
    assert not (tmp_path / "outside.txt").exists()


# ── 7. 注册表/字段矩阵与旧工具白名单一致（不会漏接成开放覆盖）──────────


def test_volume_effect_fields_match_existing_tool_whitelist():
    from assistant.tools import VOLUME_FIELD_WHITELIST

    assert set(VOLUME_FIELD_WHITELIST) == set(volume_effects.VOLUME_EFFECT_FIELDS)
    assert effects.supports_effect("volume", "title") is True
    assert effects.supports_effect("volume", "not_a_field") is False
    assert effects.supports_effect("character", "summary") is False
    assert effects.supports_effect("chapter", "summary") is True
    assert effects.supports_effect("setting", "story.synopsis") is True
    assert "volume" in effects.registered_entity_types()


def test_adapter_registry_is_extensible_for_future_entities():
    class DummyAdapter(effects.WriteEffectAdapter):
        entity_type = "test_entity"

        async def read_field(self, db, *, novel_id, entity_id, field_path):
            return effects.EntityFieldState(value="v", version=1)

        async def restore_field(
            self, db, *, novel_id, entity_id, field_path, before, after, expected_version
        ):
            return expected_version + 1

    effects.register_adapter(DummyAdapter())
    try:
        assert effects.supports_effect("test_entity", "anything") is True
        assert effects.supports_effect("not_registered", "anything") is False
        assert "test_entity" in effects.registered_entity_types()
        assert isinstance(effects.get_adapter("test_entity"), DummyAdapter)
    finally:
        effects.unregister_adapter("test_entity")
    assert effects.get_adapter("test_entity") is None
    assert effects.supports_effect("test_entity", "anything") is False


def test_volume_version_bumps_on_ordinary_update_volume(tmp_path):
    async def scenario(factory):
        env = await _seed(factory)
        async with factory() as db:
            project = await db.get(Novel, "n1")
            await update_volume(db, project, "vol-1", VolumeUpdate(title="普通保存"))
        async with factory() as db:
            volume = await db.get(Volume, env["volume_id"])
            assert volume.title == "普通保存"
            assert volume.version == 2

    _run(tmp_path, scenario)
