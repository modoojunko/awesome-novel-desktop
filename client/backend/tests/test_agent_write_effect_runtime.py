"""c-agent-runtime-sqlite 2.5：新 runtime 审批通过后 write_volume_fields 的真实写链。

覆盖：approved 后同一事务写业务值 + agent_write_effects + tool_result 回执 +
write.effect 事件；版本/after 正确；撤销命令可恢复；失败整事务回滚无半写；
未批准/拒绝不写 effect；无 runtime 注入的离线 ToolContext 只完成业务写、不产生
agent_write_effects（旧 write_log 撤销数据源已随 v1 router 移除）。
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
import models  # noqa: F401 —— 注册 Base.metadata 全部表
from assistant import agent_approval_service as approval_service
from assistant import agent_command_service as cmd
from assistant import agent_write_effect_service as effects
from assistant.agent_loop_executor import AgentLoopExecutor
from assistant.agent_worker import AgentWorker
from assistant.tools import ToolContext, run_tool
from auth_local import service as auth_service
from db import Base
from models.agent_runtime import (
    AgentEvent,
    AgentMessage,
    AgentWriteEffect,
)
from models.character import Character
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


def _run(tmp_path, scenario, name="agent_write_effect_runtime.db"):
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


async def _seed_novel_with_volume(factory, tmp_path) -> str:
    async with factory() as db:
        db.add(
            Novel(
                id="n1",
                user_id="u1",
                name="测试书",
                slug="effects-runtime-book",
                root_path=str(tmp_path / "novel"),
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
        volume_id = volume.id
        await db.commit()
        return volume_id


async def _submit(factory, text: str, *, command_id: str, thread: str = "vol") -> dict:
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
            "thought": "改卷纲",
            "action": "tool",
            "tool": name,
            "args": args,
            "reply": "",
        },
        ensure_ascii=False,
    )


class _TextClient:
    def __init__(self, steps: list[str], *, thinking: str = "想一下"):
        self.steps = list(steps)
        self.thinking = thinking
        self.calls: list[dict] = []

    async def chat_stream(self, **kwargs):
        from ai_client import StreamEvent

        self.calls.append(dict(kwargs))
        text = self.steps.pop(0) if self.steps else _final("好了。")
        if self.thinking:
            yield StreamEvent(thinking=self.thinking)
        yield StreamEvent(text=text, is_done=True, tokens=10, tokens_in=20)

    async def chat(self, **kwargs):
        self.calls.append({"compact": kwargs})
        return "压缩摘要"


def _patch_client(monkeypatch, client) -> None:
    async def _get(_novel_id, *, api_config_id=None, model=None):
        return client

    monkeypatch.setattr(ai_client_mod, "get_ai_client_for_novel", _get)


def _set_permission(
    monkeypatch,
    *,
    tier: str = "pro",
    features: set[str] | frozenset[str] = frozenset({"assistant-execute", "ai-plan"}),
    is_member: bool = True,
) -> None:
    feats = sorted(str(item) for item in features)

    def _perm() -> dict:
        return {
            "allowed": True,
            "tier": tier,
            "is_member": is_member,
            "expired": False,
            "entitlement": {
                "features": feats,
                "limits": {"max_projects": None if is_member else 1},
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
            # pending 行提交后，executor 还要写 assistant.gate 事件再进入等待；
            # 让出一点时间，避免测试的 approve/deny 命令撞上它的写事务。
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


# ── 1. 批准后：写业务值 + effect + tool_result 回执 + 事件同事务 ──────────


async def _approved_volume_write_scenario(factory, tmp_path, monkeypatch):
    # preview_builder 也走 db.async_session；让它与测试 factory 指向同一个库。
    monkeypatch.setattr(db_mod, "async_session", factory)
    volume_id = await _seed_novel_with_volume(factory, tmp_path)
    _set_permission(monkeypatch)
    await _submit(factory, "帮我改第一卷的标题", command_id="vol-write-1")
    client = _TextClient(
        [
            _tool_action(
                "write_volume_fields",
                {"ref": "vol-1", "fields": {"title": "新卷名"}},
            ),
            _final("改好了。"),
        ]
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
        # 未批准：还没有写业务值/effect/回执/写事件
        async with factory() as db:
            assert await _count(db, AgentWriteEffect) == 0
            assert await _count(
                db, AgentEvent, AgentEvent.type == effects.EVENT_WRITE_EFFECT
            ) == 0
            volume = await db.get(Volume, volume_id)
            assert volume is not None
            assert volume.title == "旧卷名" and volume.version == 1
            row = await approval_service.get_approval(
                db, approval_id, user_id="u1"
            )
            assert row is not None and row.status == "pending"
            preview = json.loads(row.preview_json or "{}")
            assert preview.get("tool") == "write_volume_fields"
            preview_fields = preview.get("changes") or []
            assert preview_fields and preview_fields[0].get("before") == "旧卷名"
            assert preview_fields[0].get("after") == "新卷名"
        async with factory() as db:
            receipt = await cmd.dispatch_command(
                db,
                command_id="vol-approve-1",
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
    assert len(client.calls) == 2

    async with factory() as db:
        volume = await db.get(Volume, volume_id)
        assert volume is not None
        assert volume.title == "新卷名" and volume.version == 2
        rows = list(
            (await db.scalars(select(AgentWriteEffect))).all()
        )
        assert len(rows) == 1
        effect = rows[0]
        assert effect.entity_type == "volume"
        assert effect.entity_id == volume_id
        assert effect.field_path == "title"
        assert effect.run_id == claimed[0].run_id
        assert effect.tool_call_id
        assert effect.before_json == '"旧卷名"'
        assert effect.after_json == '"新卷名"'
        assert effect.version_before == 1 and effect.version_after == 2
        assert effect.undoable is True
        assert effect.receipt_message_id
        message = await db.get(AgentMessage, effect.receipt_message_id)
        assert message is not None
        assert message.role == "tool" and message.kind == "tool_result"
        assert message.run_id == claimed[0].run_id
        assert message.tool_call_id == effect.tool_call_id
        assert "已写入 vol-1：卷名" in message.content
        payload = json.loads(message.payload_json)
        assert payload["tool"] == "write_volume_fields"
        assert payload["ok"] is True
        assert payload["stepId"]
        assert payload["run_id"] == claimed[0].run_id
        # 同一步只有这条 tool_result 回执，executor 没有重复追加
        tool_results = [
            m
            for m in await _all_messages(factory)
            if m.role == "tool" and m.kind == "tool_result"
        ]
        assert len(tool_results) == 1
        assert tool_results[0].id == message.id
        events = await _all_events(factory)
        write_events = [
            e for e in events if e.type == effects.EVENT_WRITE_EFFECT
        ]
        assert len(write_events) == 1
        write_payload = json.loads(write_events[0].payload_json)
        assert write_payload["effect_id"] == effect.id
        assert write_payload["receipt_message_id"] == message.id
        assert write_payload["timeline_anchor"] == {
            "run_id": claimed[0].run_id,
            "message_id": message.id,
            "tool_call_id": effect.tool_call_id,
            "order_key": f"write_effect:{effect.id}",
        }
        assert write_payload["entity_type"] == "volume"
        assert write_payload["field_path"] == "title"
        assert write_payload["before"] == "旧卷名"
        assert write_payload["after"] == "新卷名"
        assert write_payload["version_before"] == 1
        assert write_payload["version_after"] == 2
        assert write_payload["undoable"] is True
        finished = [
            e for e in events if e.type == "tool.step_finished"
        ]
        assert finished
        finished_payload = json.loads(finished[-1].payload_json)
        assert finished_payload["message_id"] == message.id
        effect_id = effect.id
        version_after = effect.version_after

    # 版本保护撤销命令能真实恢复，并写 undo 回执/事件
    async with factory() as db:
        undo = await cmd.dispatch_command(
            db,
            command_id="vol-undo-1",
            user_id="u1",
            command_type="undo_effect",
            payload={"effect_id": effect_id, "expected_version": version_after},
            now=_t(30),
        )
        await db.commit()
        assert undo.result["outcome"] == "undone"
        assert undo.result["restored"] == "旧卷名"
        undo_message_id = undo.result["receipt_message_id"]
    async with factory() as db:
        volume = await db.get(Volume, volume_id)
        assert volume is not None
        assert volume.title == "旧卷名" and volume.version == 3
        undo_message = await db.get(AgentMessage, undo_message_id)
        assert undo_message is not None
        assert undo_message.kind == effects.MESSAGE_KIND_WRITE_EFFECT_UNDO
        assert await _count(
            db, AgentEvent, AgentEvent.type == effects.EVENT_WRITE_EFFECT_UNDONE
        ) == 1
        done = await effects.get_effect(db, effect_id)
        assert done is not None and done.undone_at is not None


def test_approved_volume_write_effect_receipt_and_undo(tmp_path, monkeypatch):
    _run(
        tmp_path,
        lambda factory: _approved_volume_write_scenario(
            factory, tmp_path, monkeypatch
        ),
    )


# ── 2. 拒绝审批：不写卷、不产生 effect/write.effect 事件 ────────────────


async def _denied_volume_write_scenario(factory, tmp_path, monkeypatch):
    volume_id = await _seed_novel_with_volume(factory, tmp_path)
    _set_permission(monkeypatch)
    await _submit(factory, "帮我改卷名", command_id="vol-deny-write")
    client = _TextClient(
        [
            _tool_action(
                "write_volume_fields",
                {"ref": "vol-1", "fields": {"title": "不应写入"}},
            ),
            _final("这一步不做。"),
        ]
    )
    _patch_client(monkeypatch, client)
    worker = _worker(
        factory, AgentLoopExecutor(approval_poll_interval_seconds=0.02)
    )
    claimed = await worker.claim_due()
    task = asyncio.create_task(worker.execute_claimed(claimed[0]))
    try:
        approval_id = await _wait_for_pending_approval(
            factory, claimed[0].run_id
        )
        async with factory() as db:
            denied = await cmd.dispatch_command(
                db,
                command_id="vol-deny-cmd",
                user_id="u1",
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
        volume = await db.get(Volume, volume_id)
        assert volume is not None
        assert volume.title == "旧卷名" and volume.version == 1
        assert await _count(db, AgentWriteEffect) == 0
        assert await _count(
            db, AgentEvent, AgentEvent.type == effects.EVENT_WRITE_EFFECT
        ) == 0
        events = await _all_events(factory)
        types = [e.type for e in events]
        assert "tool.step_started" not in types
        assert "tool.step_finished" not in types
        messages = await _all_messages(factory)
        assert any(
            m.role == "tool"
            and m.kind == "tool_result"
            and "这一步没有执行" in m.content
            for m in messages
        )
        assert not any(
            m.role == "tool"
            and m.kind == "tool_result"
            and "已写入" in m.content
            for m in messages
        )


def test_denied_approval_does_not_write_volume_effect(tmp_path, monkeypatch):
    _run(
        tmp_path,
        lambda factory: _denied_volume_write_scenario(
            factory, tmp_path, monkeypatch
        ),
    )


# ── 3. 事务中失败：业务值/effect/回执/事件全回滚，无半写 ─────────────────


async def _failed_volume_write_rolls_back_scenario(factory, tmp_path, monkeypatch):
    volume_id = await _seed_novel_with_volume(factory, tmp_path)
    _set_permission(monkeypatch)
    await _submit(factory, "帮我改卷名和主旨", command_id="vol-fail-write")
    client = _TextClient(
        [
            _tool_action(
                "write_volume_fields",
                {
                    "ref": "vol-1",
                    "fields": {"title": "不应保留", "summary": "也不应保留"},
                },
            ),
            _final("这一步失败了。"),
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
                command_id="vol-fail-approve",
                user_id="u1",
                command_type="approve",
                payload={"approval_id": approval_id},
            )
            await db.commit()
            assert receipt.result["status"] == "approved"

        # 模拟 effect 事件写入失败（业务值与 effect 已在同一事务里写过）→ 整个
        # writer 事务必须回滚；run_tool 归为失败工具结果，run 仍正常收口。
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
        volume = await db.get(Volume, volume_id)
        assert volume is not None
        assert volume.title == "旧卷名" and volume.summary == "旧主旨"
        assert volume.version == 1
        assert await _count(db, AgentWriteEffect) == 0
        assert await _count(
            db, AgentEvent, AgentEvent.type == effects.EVENT_WRITE_EFFECT
        ) == 0
        messages = await _all_messages(factory)
        failed_tool_results = [
            m
            for m in messages
            if m.role == "tool"
            and m.kind == "tool_result"
            and "工具执行失败" in m.content
        ]
        assert len(failed_tool_results) == 1
        # 预分配的回执 id 没有残留下成功回执
        assert all(
            m.content.find("已写入") < 0
            for m in messages
            if m.role == "tool" and m.kind == "tool_result"
        )


def test_failed_volume_write_transaction_rolls_back_without_half_write(
    tmp_path, monkeypatch
):
    _run(
        tmp_path,
        lambda factory: _failed_volume_write_rolls_back_scenario(
            factory, tmp_path, monkeypatch
        ),
    )


# ── 4. 离线 ToolContext：无 runtime 注入，仅业务写、无 effect ────────────


async def _legacy_volume_tool_path_scenario(factory, tmp_path, monkeypatch):
    volume_id = await _seed_novel_with_volume(factory, tmp_path)
    # 旧工具内部 `from db import async_session` → 指到本次测试库。
    monkeypatch.setattr(db_mod, "async_session", factory)
    ctx = ToolContext(
        novel_id="n1", root_path=str(tmp_path / "novel"), user_id="u1"
    )
    result = await run_tool(
        ctx,
        "write_volume_fields",
        {"ref": "vol-1", "fields": {"title": "旧路由改的标题"}},
    )
    assert result.ok is True, result.summary
    assert "write_log" not in result.meta
    assert "runtime_receipt_message_id" not in result.meta
    async with factory() as db:
        volume = await db.get(Volume, volume_id)
        assert volume is not None
        assert volume.title == "旧路由改的标题"
        # 旧路径不写 new-runtime write effect 数据源
        assert await _count(db, AgentWriteEffect) == 0
        assert await _count(
            db, AgentEvent, AgentEvent.type == effects.EVENT_WRITE_EFFECT
        ) == 0
        # 也没有 runtime 回执 message（没有 run/session）
        assert await _count(db, AgentMessage) == 0


def test_offline_volume_tool_path_writes_without_effects_or_write_log(
    tmp_path, monkeypatch
):
    _run(
        tmp_path,
        lambda factory: _legacy_volume_tool_path_scenario(
            factory, tmp_path, monkeypatch
        ),
    )


# ── 5. runtime 上下文缺失/旧默认字段不误伤 ─────────────────────────────


async def _runtime_context_absent_scenario(factory, tmp_path, monkeypatch):
    volume_id = await _seed_novel_with_volume(factory, tmp_path)
    monkeypatch.setattr(db_mod, "async_session", factory)
    ctx = ToolContext(
        novel_id="n1", root_path=str(tmp_path / "novel"), user_id="u1"
    )
    # 只有 runtime_run_id 但没有事务回调：不走 runtime 分支，仍按旧链写。
    ctx.runtime_run_id = "run-x"
    result = await run_tool(
        ctx,
        "write_volume_fields",
        {"ref": "vol-1", "fields": {"summary": "旧链主旨"}},
    )
    assert result.ok is True and "write_log" not in result.meta
    async with factory() as db:
        volume = await db.get(Volume, volume_id)
        assert volume is not None and volume.summary == "旧链主旨"
        assert await _count(db, AgentWriteEffect) == 0


def test_absent_runtime_transaction_still_uses_legacy_path(tmp_path, monkeypatch):
    _run(
        tmp_path,
        lambda factory: _runtime_context_absent_scenario(
            factory, tmp_path, monkeypatch
        ),
    )


# ── 6. 2.3：不合法参数不创建 pending approval、不弹卡、回喂人话 ────────────


async def _invalid_preview_no_approval_scenario(factory, tmp_path, monkeypatch):
    monkeypatch.setattr(db_mod, "async_session", factory)
    volume_id = await _seed_novel_with_volume(factory, tmp_path)
    _set_permission(monkeypatch)
    await _submit(factory, "帮我改第一卷", command_id="vol-preview-bad-1")
    client = _TextClient(
        [
            _tool_action(
                "write_volume_fields",
                # schema 形状合法（string），但真实写链 VolumeUpdate 校验不通过
                # （title min_length=1）→ preview_builder 抛 PreviewRejected。
                {"ref": "vol-1", "fields": {"title": ""}},
            ),
            _final("参数不合法，这一步先不写。"),
        ]
    )
    _patch_client(monkeypatch, client)
    worker = _worker(factory, AgentLoopExecutor())
    claimed = await worker.claim_due()
    assert len(claimed) == 1
    record = await worker.execute_claimed(claimed[0])
    assert record.status == "completed"
    assert len(client.calls) == 2
    async with factory() as db:
        assert await _count(db, AgentWriteEffect) == 0
        volume = await db.get(Volume, volume_id)
        assert volume is not None and volume.title == "旧卷名"
        assert (
            await approval_service.list_approvals_for_run(
                db, claimed[0].run_id
            )
            == []
        )
    events = await _all_events(factory)
    types = [event.type for event in events]
    assert "approval.created" not in types
    assert "tool.step_started" not in types
    gate = next(
        json.loads(event.payload_json)["gate_event"]
        for event in events
        if event.type == "assistant.gate"
    )
    assert gate["approved"] is False
    assert gate["outcome"] == "approval_required"
    assert gate["reason"] == "preview_rejected"
    assert "卷纲字段校验不过" in gate["refusal"]
    assert "太短" in gate["refusal"]
    second_call = json.dumps(client.calls[1].get("messages"), ensure_ascii=False)
    assert "卷纲字段校验不过" in second_call


def test_invalid_real_preview_does_not_create_pending_approval(
    tmp_path, monkeypatch
):
    _run(
        tmp_path,
        lambda factory: _invalid_preview_no_approval_scenario(
            factory, tmp_path, monkeypatch
        ),
    )


async def _missing_target_preview_no_approval_scenario(
    factory, tmp_path, monkeypatch
):
    """2.3：真实 confirm_chapter preview 缺目标 → 无授权卡、回喂人话、零写入。"""
    monkeypatch.setattr(db_mod, "async_session", factory)
    await _seed_novel_with_volume(factory, tmp_path)
    _set_permission(monkeypatch)
    await _submit(
        factory,
        "确认第 99 章",
        command_id="confirm-preview-missing-1",
        thread="ch:og",
    )
    client = _TextClient(
        [
            _tool_action(
                "confirm_chapter", {"chapter_ref": "vol-1-ch-99"}
            ),
            _final("没找到这一章，这一步先不写。"),
        ]
    )
    _patch_client(monkeypatch, client)
    worker = _worker(factory, AgentLoopExecutor())
    claimed = await worker.claim_due()
    assert len(claimed) == 1
    record = await worker.execute_claimed(claimed[0])
    assert record.status == "completed"
    assert len(client.calls) == 2
    async with factory() as db:
        assert await _count(db, AgentWriteEffect) == 0
        assert (
            await approval_service.list_approvals_for_run(
                db, claimed[0].run_id
            )
            == []
        )
    events = await _all_events(factory)
    types = [event.type for event in events]
    assert "approval.created" not in types
    assert "tool.step_started" not in types
    gate = next(
        json.loads(event.payload_json)["gate_event"]
        for event in events
        if event.type == "assistant.gate"
    )
    assert gate["approved"] is False
    assert gate["outcome"] == "approval_required"
    assert gate["reason"] == "preview_rejected"
    assert "没找到" in gate["refusal"]
    second_call = json.dumps(client.calls[1].get("messages"), ensure_ascii=False)
    assert "没找到" in second_call


def test_missing_target_preview_does_not_create_pending_approval(
    tmp_path, monkeypatch
):
    _run(
        tmp_path,
        lambda factory: _missing_target_preview_no_approval_scenario(
            factory, tmp_path, monkeypatch
        ),
    )


async def _schema_invalid_no_approval_scenario(factory, tmp_path, monkeypatch):
    monkeypatch.setattr(db_mod, "async_session", factory)
    volume_id = await _seed_novel_with_volume(factory, tmp_path)
    _set_permission(monkeypatch)
    await _submit(factory, "帮我改第一卷", command_id="vol-schema-bad-1")
    client = _TextClient(
        [
            _tool_action("write_volume_fields", {"ref": "vol-1"}),
            _final("参数缺字段，这一步先不写。"),
        ]
    )
    _patch_client(monkeypatch, client)
    worker = _worker(factory, AgentLoopExecutor())
    claimed = await worker.claim_due()
    assert len(claimed) == 1
    record = await worker.execute_claimed(claimed[0])
    assert record.status == "completed"
    assert len(client.calls) == 2
    async with factory() as db:
        assert await _count(db, AgentWriteEffect) == 0
        volume = await db.get(Volume, volume_id)
        assert volume is not None and volume.title == "旧卷名"
        assert (
            await approval_service.list_approvals_for_run(
                db, claimed[0].run_id
            )
            == []
        )
    events = await _all_events(factory)
    types = [event.type for event in events]
    assert "approval.created" not in types
    assert "assistant.gate" not in types
    second_call = json.dumps(client.calls[1].get("messages"), ensure_ascii=False)
    assert "不符合声明" in second_call
    assert "fields" in second_call


def test_schema_invalid_args_do_not_create_pending_approval(
    tmp_path, monkeypatch
):
    _run(
        tmp_path,
        lambda factory: _schema_invalid_no_approval_scenario(
            factory, tmp_path, monkeypatch
        ),
    )


# ── 5.2 崩溃矩阵：写入已提交后、worker 收口前硬中断 ─────────────────────


class _SimulatedProcessCrash(RuntimeError):
    pass


async def _crash_after_committed_write_scenario(factory, tmp_path, monkeypatch):
    from assistant import agent_startup_service as startup
    from models.agent_runtime import AgentRun

    monkeypatch.setattr(db_mod, "async_session", factory)
    volume_id = await _seed_novel_with_volume(factory, tmp_path)
    _set_permission(monkeypatch)
    await _submit(factory, "崩溃前已提交的写", command_id="crash-write-1")
    client = _TextClient(
        [
            _tool_action(
                "write_volume_fields",
                {"ref": "vol-1", "fields": {"title": "崩溃前已提交"}},
            ),
            _final("写好了。"),
        ]
    )
    _patch_client(monkeypatch, client)
    worker = _worker(
        factory, AgentLoopExecutor(approval_poll_interval_seconds=0.02)
    )
    claimed = await worker.claim_due()
    assert len(claimed) == 1
    run_id = claimed[0].run_id

    async def _crash_finalize(_ctx, _result, _error):
        # 模拟业务事务/effect 已提交后、worker 写终态前进程被硬中断。
        raise _SimulatedProcessCrash("crash after committed write")

    monkeypatch.setattr(worker, "_finalize", _crash_finalize)
    task = asyncio.create_task(worker.execute_claimed(claimed[0]))
    approval_id = await _wait_for_pending_approval(factory, run_id)
    async with factory() as db:
        receipt = await cmd.dispatch_command(
            db,
            command_id="crash-approve-1",
            user_id="u1",
            command_type="approve",
            payload={"approval_id": approval_id},
        )
        await db.commit()
        assert receipt.result["status"] == "approved"
    with pytest.raises(_SimulatedProcessCrash):
        await asyncio.wait_for(task, 5)

    async with factory() as db:
        volume = await db.get(Volume, volume_id)
        assert volume is not None
        assert volume.title == "崩溃前已提交" and volume.version == 2
        assert await _count(db, AgentWriteEffect) == 1
        assert await _count(
            db, AgentEvent, AgentEvent.type == effects.EVENT_WRITE_EFFECT
        ) == 1
        crashed_run = await db.get(AgentRun, run_id)
        assert crashed_run is not None and crashed_run.status == "running"

    async with factory() as db:
        messages_before = await _count(db, AgentMessage)
        effects_before = await _count(db, AgentWriteEffect)
        result = await startup.startup_cleanup(db, user_id="u1", now=_t(50))
        await db.commit()
        assert run_id in result.run_ids

    async with factory() as db:
        run = await db.get(AgentRun, run_id)
        assert run is not None and run.status == "interrupted"
        assert run.status_reason == "app_restart"
        volume = await db.get(Volume, volume_id)
        assert volume is not None and volume.title == "崩溃前已提交"
        assert await _count(db, AgentWriteEffect) == effects_before == 1
        assert await _count(db, AgentMessage) == messages_before

    calls_before = len(client.calls)
    worker2 = _worker(factory, AgentLoopExecutor())
    records = await worker2.run_until_idle()
    assert records == []
    assert len(client.calls) == calls_before
    async with factory() as db:
        assert await _count(db, AgentWriteEffect) == 1
        assert await _count(db, AgentRun) == 1
        volume = await db.get(Volume, volume_id)
        assert volume.title == "崩溃前已提交"


def test_crash_after_committed_write_does_not_replay(tmp_path, monkeypatch):
    _run(
        tmp_path,
        lambda factory: _crash_after_committed_write_scenario(
            factory, tmp_path, monkeypatch
        ),
    )


# ── 新增设定写工具的真实 runtime 审批 → 写 → effect → 撤销 ──────────────


async def _approved_settings_write_scenario(
    factory, tmp_path, monkeypatch, *, kind: str
):
    await _seed_novel_with_volume(factory, tmp_path)
    if kind == "style":
        thread = "set:style"
        tool_name = "write_style_fields"
        tool_args = {"fields": {"role": "新文风"}}
        entity_type = "style"
        entity_id = "n1"
        field_path = "role"
        before = "旧文风"
        after = "新文风"
    elif kind == "story":
        thread = "set:story"
        tool_name = "write_story_arc"
        tool_args = {
            "arc": {
                "fullstory": "新全景",
                "ending": {"scene": "新场景", "hero": "新主角", "tone": "新语气"},
            }
        }
        entity_type = "setting"
        entity_id = "n1"
        field_path = "story.arc"
        before = "旧全景"
        after = "新全景"
    elif kind == "character":
        thread = "set:character"
        tool_name = "write_character_fields"
        tool_args = {"character_id": "ch1", "fields": {"persona": "新人设"}}
        entity_type = "character"
        entity_id = "ch1"
        field_path = "persona"
        before = "旧人设"
        after = "新人设"
    else:  # pragma: no cover
        raise AssertionError(kind)

    # tools_settings 的 preview builder 在模块导入时绑定了 async_session；
    # 测试的独立 SQLite factory 必须同时注入，否则会去默认库查不到角色而拒绝预览。
    from assistant import tools_settings as tools_settings_mod

    monkeypatch.setattr(tools_settings_mod, "async_session", factory)
    async with factory() as db:
        novel = await db.get(Novel, "n1")
        assert novel is not None
        root_path = novel.root_path
        if kind == "style":
            db.add(
                ProjectSetting(
                    root_path=root_path,
                    key="style",
                    content=json.dumps({"role": before}, ensure_ascii=False),
                    version=1,
                )
            )
        elif kind == "story":
            db.add(
                ProjectSetting(
                    root_path=root_path,
                    key="story",
                    content=json.dumps(
                        {
                            "story_arc": {
                                "fullstory": before,
                                "premise": before,
                                "ending": {
                                    "scene": "旧场景",
                                    "hero": "旧主角",
                                    "tone": "旧语气",
                                },
                                "volumes": [],
                            }
                        },
                        ensure_ascii=False,
                    ),
                    version=1,
                )
            )
        else:
            db.add(
                Character(
                    id="ch1",
                    novel_id="n1",
                    seq=1,
                    name="旧名",
                    role="配角",
                    persona=before,
                    aliases="[]",
                    dossier="{}",
                    cog="{}",
                    legacy="{}",
                    rev=1,
                )
            )
        await db.commit()

    _set_permission(monkeypatch)
    await _submit(factory, "帮我改这个设定", command_id=f"{kind}-write-1", thread=thread)
    client = _TextClient([_tool_action(tool_name, tool_args), _final("改好了。")])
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
            pending = await approval_service.get_approval(
                db, approval_id, user_id="u1"
            )
            assert pending is not None and pending.status == "pending"
            preview = json.loads(pending.preview_json or "{}")
            assert preview.get("tool") == tool_name
        async with factory() as db:
            receipt = await cmd.dispatch_command(
                db,
                command_id=f"{kind}-approve-1",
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
    assert len(client.calls) == 2

    async with factory() as db:
        rows = list((await db.scalars(select(AgentWriteEffect))).all())
        assert len(rows) == 1
        effect = rows[0]
        assert effect.entity_type == entity_type
        assert effect.entity_id == entity_id
        assert effect.field_path == field_path
        assert effect.run_id == claimed[0].run_id
        assert effect.undoable is True
        effect_id = effect.id
        version_after = effect.version_after
        receipt_row = await db.get(AgentMessage, effect.receipt_message_id)
        assert receipt_row is not None
        assert receipt_row.role == "tool" and receipt_row.kind == "tool_result"
        receipt_payload = json.loads(receipt_row.payload_json)
        assert receipt_payload["tool"] == tool_name
        assert receipt_payload["ok"] is True
        assert receipt_payload["run_id"] == claimed[0].run_id
        if kind == "story":
            assert receipt_payload["args"] == {"arc": tool_args["arc"]}
        assert "已写入" in receipt_row.content or "已更新角色" in receipt_row.content
        assert await _count(
            db, AgentEvent, AgentEvent.type == effects.EVENT_WRITE_EFFECT
        ) == 1
        if kind == "style":
            row = await db.get(ProjectSetting, (root_path, "style"))
            assert row is not None and json.loads(row.content)["role"] == after
        elif kind == "story":
            row = await db.get(ProjectSetting, (root_path, "story"))
            assert row is not None
            arc = json.loads(row.content)["story_arc"]
            assert arc["fullstory"] == after
        else:
            row = await db.get(Character, "ch1")
            assert row is not None and row.persona == after

    async with factory() as db:
        undo = await cmd.dispatch_command(
            db,
            command_id=f"{kind}-undo-1",
            user_id="u1",
            command_type="undo_effect",
            payload={"effect_id": effect_id, "expected_version": version_after},
            now=_t(30),
        )
        await db.commit()
        assert undo.result["outcome"] == "undone"
    async with factory() as db:
        if kind == "style":
            row = await db.get(ProjectSetting, (root_path, "style"))
            assert row is not None and json.loads(row.content)["role"] == before
        elif kind == "story":
            row = await db.get(ProjectSetting, (root_path, "story"))
            assert row is not None
            assert json.loads(row.content)["story_arc"]["fullstory"] == before
        else:
            row = await db.get(Character, "ch1")
            assert row is not None and row.persona == before


def test_approved_style_write_effect_receipt_and_undo(tmp_path, monkeypatch):
    _run(
        tmp_path,
        lambda factory: _approved_settings_write_scenario(
            factory, tmp_path, monkeypatch, kind="style"
        ),
        name="agent_style_write_effect_runtime.db",
    )


def test_approved_story_arc_write_effect_receipt_and_undo(tmp_path, monkeypatch):
    _run(
        tmp_path,
        lambda factory: _approved_settings_write_scenario(
            factory, tmp_path, monkeypatch, kind="story"
        ),
        name="agent_story_arc_write_effect_runtime.db",
    )


def test_approved_character_write_effect_receipt_and_undo(tmp_path, monkeypatch):
    _run(
        tmp_path,
        lambda factory: _approved_settings_write_scenario(
            factory, tmp_path, monkeypatch, kind="character"
        ),
        name="agent_character_write_effect_runtime.db",
    )
