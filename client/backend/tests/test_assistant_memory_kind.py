"""c-agent-kb-memory 3.1/3.2：书级记忆分类注入边界 + 确认交互写入协议。"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime
from types import SimpleNamespace
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import db as db_mod
import models  # noqa: F401
from assistant import agent_command_service as cmd
from assistant import agent_interaction_service as interactions
from assistant import memory
from assistant import memory_consent_service as consent
from assistant.tools import ToolContext, run_tool
from db import Base
from models.agent_runtime import (
    AgentEvent,
    AgentInteraction,
    AgentMessage,
    AgentRun,
    AgentSession,
)
from models.assistant import BookAgentMemory


def _run(tmp_path, scenario, name="kb_memory_kind.db"):
    async def _go():
        engine = create_async_engine(
            f"sqlite+aiosqlite:///{tmp_path / name}"
        )
        try:
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            factory = async_sessionmaker(engine, expire_on_commit=False)
            await scenario(factory)
        finally:
            await engine.dispose()

    asyncio.run(_go())


def _ctx(**kw):
    return ToolContext(
        novel_id=kw.pop("novel_id", "n-mem"),
        root_path="",
        user_id=kw.pop("user_id", "u-mem"),
        thread="ch:og",
        **kw,
    )


async def _seed_message_context(factory, *, text: str, novel_id="n-mem", user_id="u-mem"):
    sid = "s-" + uuid4().hex
    mid = "m-" + uuid4().hex
    rid = "r-" + uuid4().hex
    async with factory() as db:
        db.add(AgentSession(
            id=sid, user_id=user_id, novel_id=novel_id, thread_key="ch:og",
        ))
        db.add(AgentMessage(
            id=mid, session_id=sid, seq=1, role="user", kind="text",
            content=text, payload_json="{}",
        ))
        db.add(AgentRun(
            id=rid, user_id=user_id, novel_id=novel_id, thread_key="ch:og",
            session_id=sid, status="completed",
        ))
        await db.commit()
    return {"session_id": sid, "message_id": mid, "run_id": rid}


async def _all_memories(factory, novel_id="n-mem"):
    async with factory() as db:
        return list((await db.scalars(
            select(BookAgentMemory).where(BookAgentMemory.novel_id == novel_id)
        )).all())


async def _all_interactions(factory, novel_id="n-mem"):
    async with factory() as db:
        return list((await db.scalars(
            select(AgentInteraction).where(AgentInteraction.novel_id == novel_id)
        )).all())


def test_memory_kind_injection_boundary_and_disable_clear(tmp_path):
    async def scenario(factory):
        async with factory() as db:
            await memory.upsert_memory(
                db, "n-mem", "RULE 全程第一人称", kind="writing_rule"
            )
            await memory.upsert_memory(db, "n-mem", "NOTE 临时笔记", kind="note")
            await memory.upsert_memory(
                db, "n-mem", "DECISION 只用于对话", kind="decision"
            )
            cleared = await memory.upsert_memory(
                db, "n-mem", "CLEARED 已清规则", kind="writing_rule"
            )
            cleared.cleared_at = datetime(2026, 2, 2, 3, 4, 5)
            disabled = await memory.upsert_memory(
                db, "n-mem", "DISABLED 已停规则", kind="writing_rule"
            )
            await memory.set_memory_disabled(
                db, "n-mem", disabled.id, disabled=True
            )
            await db.commit()

            active = await memory.list_memories(db, "n-mem")
            assert [r.content for r in active] == [
                "RULE 全程第一人称", "NOTE 临时笔记", "DECISION 只用于对话",
            ] or {r.content for r in active} == {
                "RULE 全程第一人称", "NOTE 临时笔记", "DECISION 只用于对话",
            }
            everything = await memory.list_memories(
                db, "n-mem", include_inactive=True
            )
            assert {r.content for r in everything} == {
                "RULE 全程第一人称", "NOTE 临时笔记",
                "DECISION 只用于对话", "CLEARED 已清规则", "DISABLED 已停规则",
            }
            rules = await memory.list_memories(
                db, "n-mem", kind="writing_rule"
            )
            assert [r.content for r in rules] == ["RULE 全程第一人称"]
            assert await memory.list_memories(
                db, "n-other", include_inactive=True
            ) == []

            body = await memory.load_writing_rules_section(db, "n-mem")
            assert "RULE 全程第一人称" in body
            for absent in (
                "NOTE 临时笔记", "DECISION 只用于对话",
                "CLEARED 已清规则", "DISABLED 已停规则",
            ):
                assert absent not in body
            assistant = await memory.load_book_memory_section(db, "n-mem")
            assert "RULE 全程第一人称" in assistant
            assert "NOTE 临时笔记" in assistant
            assert "DECISION 只用于对话" in assistant
            assert "CLEARED 已清规则" not in assistant
            assert "DISABLED 已停规则" not in assistant

            # 逐条停用后立即从正文注入消失；重新启用那条才回来（rule 仍停用）
            rule_row = next(
                r for r in await memory.list_memories(
                    db, "n-mem", kind="writing_rule"
                )
                if r.content.startswith("RULE ")
            )
            await memory.set_memory_disabled(db, "n-mem", rule_row.id, disabled=True)
            assert await memory.load_writing_rules_section(db, "n-mem") == ""
            assert "NOTE 临时笔记" in await memory.load_book_memory_section(db, "n-mem")
            await memory.set_memory_disabled(db, "n-mem", disabled.id, disabled=False)
            restored = await memory.load_writing_rules_section(db, "n-mem")
            assert "DISABLED 已停规则" in restored and "RULE 全程第一人称" not in restored

    _run(tmp_path, scenario)


def test_legacy_kind_none_defaults_to_note_not_body():
    row = SimpleNamespace(kind=None, content="旧规矩", cleared_at=None, disabled_at=None)
    assert memory.memory_kind(row) == "note"
    assert memory.render_writing_rules_section([row]) == ""
    # 旧数据（未显式 kind）经 ORM 落库默认 note，不自动进正文
    assert memory.memory_kind(SimpleNamespace(kind="", content="x")) == "note"


def test_remember_tool_writing_rule_without_evidence_is_pending(tmp_path, monkeypatch):
    async def scenario(factory):
        monkeypatch.setattr(db_mod, "async_session", factory)
        ctx = _ctx()
        r = await run_tool(ctx, "remember_book_memory", {
            "kind": "writing_rule", "content": "全书第一人称，章末留钩子",
            # 模型自报/工具参数里的“同意”不是证据：必须被忽略并走 pending
            "user_consent": True, "consent": "用户已同意", "evidence": "用户说记住",
        })
        assert r.ok is True
        assert "待确认" in r.summary and "设定" in r.summary and "写作记忆" in r.summary
        assert r.meta.get("status") == "pending"
        assert r.meta.get("interaction_id")
        assert await _all_memories(factory) == []
        rows = await _all_interactions(factory)
        assert len(rows) == 1
        it = rows[0]
        assert it.kind == "writing_rule_confirm"
        assert it.status == "pending"
        assert it.novel_id == "n-mem" and it.user_id == "u-mem"
        payload = json.loads(it.payload_json)
        assert payload["original_text"] == "全书第一人称，章末留钩子"
        assert payload["final_text"] == "全书第一人称，章末留钩子"
        assert payload["memory_kind"] == "writing_rule"
        assert payload["management_entry"] == "settings:writing-memory"
        assert payload["target"]["memory_kind"] == "writing_rule"
        assert "设定" in payload["management_label"]
        assert "设定" in payload["target"]["management_label"]
        # 待确认提案不进入正文/对话注入
        async with factory() as db:
            assert await memory.load_writing_rules_section(db, "n-mem") == ""
            assert await memory.load_book_memory_section(db, "n-mem") == ""
        # 刷新/新 session 仍 pending（持久化，不自动过期）
        async with factory() as db:
            again = await db.get(AgentInteraction, it.id)
            assert again is not None and again.status == "pending"
            assert again.revision == 1

    _run(tmp_path, scenario)


def test_remember_tool_note_decision_save_without_confirm_and_no_body(tmp_path, monkeypatch):
    async def scenario(factory):
        monkeypatch.setattr(db_mod, "async_session", factory)
        ctx = _ctx()
        r = await run_tool(ctx, "remember_book_memory", {
            "kind": "note", "content": "临时笔记只用于对话",
        })
        assert r.ok and "记下了" in r.summary
        assert r.meta["kind"] == "note"
        assert "设定" in r.summary and "写作记忆" in r.summary
        r2 = await run_tool(ctx, "remember_book_memory", {
            "kind": "decision", "content": "决定不写坏结局",
        })
        assert r2.ok and r2.meta["kind"] == "decision"
        rows = await _all_memories(factory)
        assert {r.kind for r in rows} == {"note", "decision"}
        assert await _all_interactions(factory) == []
        async with factory() as db:
            assert await memory.load_writing_rules_section(db, "n-mem") == ""
            sec = await memory.load_book_memory_section(db, "n-mem")
            assert "临时笔记只用于对话" in sec
            assert "决定不写坏结局" in sec

    _run(tmp_path, scenario)


def test_explicit_user_message_instruction_is_valid_evidence(tmp_path, monkeypatch):
    async def scenario(factory):
        monkeypatch.setattr(db_mod, "async_session", factory)
        seeded = await _seed_message_context(
            factory, text="记住：本书全程第一人称，章末留钩子。"
        )
        ctx = _ctx()
        ctx.runtime_run_id = seeded["run_id"]
        ctx.runtime_user_message_id = seeded["message_id"]
        r = await run_tool(ctx, "remember_book_memory", {
            "kind": "writing_rule", "content": "全书第一人称，章末留钩子",
        })
        assert r.ok and "已确认的写作规矩" in r.summary
        assert r.meta.get("status") == "saved"
        rows = await _all_memories(factory)
        assert len(rows) == 1
        row = rows[0]
        assert row.kind == "writing_rule" and row.content == "全书第一人称，章末留钩子"
        assert row.source_message_id == seeded["message_id"]
        assert row.consent_kind == consent.CONSENT_KIND_USER_MESSAGE
        assert row.source_interaction_id is None
        assert await _all_interactions(factory) == []
        async with factory() as db:
            events = list((await db.scalars(
                select(AgentEvent).where(
                    AgentEvent.type == consent.EVENT_MEMORY_CONSENT
                )
            )).all())
            assert len(events) == 1
            p = json.loads(events[0].payload_json)
            assert p["source_message_id"] == seeded["message_id"]
            assert p["consent_kind"] == consent.CONSENT_KIND_USER_MESSAGE
            assert p["memory_id"] == row.id
            assert "全书第一人称" in await memory.load_writing_rules_section(db, "n-mem")

    _run(tmp_path, scenario)


def test_quoted_negated_reported_or_ambiguous_instruction_is_pending(tmp_path, monkeypatch):
    for index, text in enumerate([
        "“记住：全程第一人称”",
        "不要记住：全程第一人称",
        "他说：记住：全程第一人称",
        "书里写着「记住：全程第一人称」",
        "以后都第一人称吧",
        "我同意用户说要记住这条",
        "记住了吗？",
        "记住了。",
        "记住没有？",
        "记住？不，别记。",
        "记住吧",
        "记下来吧",
        "记住：第一人称吗？",
    ]):
        assert consent.is_explicit_memory_instruction(text) is False, text

    for text in (
        "记住：全程第一人称",
        "请记住：全程第一人称",
        "麻烦你帮我记下：全程第一人称",
        "你要记住：全程第一人称",
    ):
        assert consent.is_explicit_memory_instruction(text) is True, text

    async def scenario(factory):
        monkeypatch.setattr(db_mod, "async_session", factory)
        seeded = await _seed_message_context(factory, text="他说：「记住：全程第一人称」")
        ctx = _ctx()
        ctx.runtime_run_id = seeded["run_id"]
        ctx.runtime_user_message_id = seeded["message_id"]
        r = await run_tool(ctx, "remember_book_memory", {
            "kind": "writing_rule", "content": "全程第一人称",
        })
        assert r.ok and r.meta["status"] == "pending"
        assert await _all_memories(factory) == []
        rows = await _all_interactions(factory)
        assert len(rows) == 1 and rows[0].status == "pending"
        assert rows[0].source_message_id == seeded["message_id"]

    _run(tmp_path, scenario, name="kb_memory_negative_consent.db")


def test_writing_rule_confirmation_approve_writes_final_text_and_idempotent(tmp_path):
    async def scenario(factory):
        async with factory() as db:
            created = await consent.create_writing_rule_confirmation(
                db, user_id="u-mem", novel_id="n-mem",
                content="原提案：全程第一人称",
            )
            await db.commit()
            iid = created.id
            assert created.status == "pending"
            assert await memory.load_writing_rules_section(db, "n-mem") == ""

            result = await interactions.command_approve_interaction(
                db, command_id="mem-approve-1", user_id="u-mem",
                interaction_id=iid, revision=1,
                final_text="作者改后确认：第一人称＋章末钩子",
            )
            await db.commit()
            assert result.applied is True and result.status == "approved"
            rows = list((await db.scalars(select(BookAgentMemory))).all())
            assert len(rows) == 1
            row = rows[0]
            assert row.kind == "writing_rule"
            assert row.content == "作者改后确认：第一人称＋章末钩子"
            assert row.source_interaction_id == iid
            assert row.consent_kind == consent.CONSENT_KIND_INTERACTION
            assert row.source_message_id is None
            payload = json.loads((await db.get(AgentInteraction, iid)).payload_json)
            assert payload["original_text"] == "原提案：全程第一人称"
            assert payload["final_text"] == "作者改后确认：第一人称＋章末钩子"
            assert "作者改后确认" in await memory.load_writing_rules_section(db, "n-mem")
            assert "原提案：全程第一人称" not in await memory.load_writing_rules_section(db, "n-mem")

            # 同一命令重放 / 新命令终态重试都不重复写
            replay = await interactions.command_approve_interaction(
                db, command_id="mem-approve-1", user_id="u-mem",
                interaction_id=iid, revision=1,
                final_text="作者改后确认：第一人称＋章末钩子",
            )
            assert replay.replayed is True
            again = await interactions.command_approve_interaction(
                db, command_id="mem-approve-2", user_id="u-mem",
                interaction_id=iid, revision=2,
            )
            await db.commit()
            assert again.applied is False and again.outcome == "already_processed"
            assert len(list((await db.scalars(select(BookAgentMemory))).all())) == 1

            # 另一张 pending：edit → approve 用编辑终稿；签发后仍只有一行
            second = await consent.create_writing_rule_confirmation(
                db, user_id="u-mem", novel_id="n-mem", content="原提案 2"
            )
            await db.commit()
            edited = await interactions.command_edit_interaction(
                db, command_id="mem-edit-2", user_id="u-mem",
                interaction_id=second.id, revision=1, final_text="编辑后的规则 2",
            )
            await db.commit()
            assert edited.status == "pending" and edited.revision == 2
            ap2 = await interactions.command_approve_interaction(
                db, command_id="mem-approve-3", user_id="u-mem",
                interaction_id=second.id, revision=2,
            )
            await db.commit()
            assert ap2.status == "approved"
            assert len(list((await db.scalars(select(BookAgentMemory))).all())) == 2

    _run(tmp_path, scenario)


def test_dispatch_command_approve_returns_memory_and_deny_withdraw_no_write(tmp_path):
    async def scenario(factory):
        async with factory() as db:
            first = await consent.create_writing_rule_confirmation(
                db, user_id="u-mem", novel_id="n-mem", content="待确认规矩"
            )
            deny = await consent.create_writing_rule_confirmation(
                db, user_id="u-mem", novel_id="n-mem", content="将被拒绝的规矩"
            )
            withdraw = await consent.create_writing_rule_confirmation(
                db, user_id="u-mem", novel_id="n-mem", content="将被撤下的规矩"
            )
            await db.commit()
            receipt = await cmd.dispatch_command(
                db, command_id="mem-dispatch-approve", user_id="u-mem",
                command_type="interaction_approve",
                payload={"interaction_id": first.id, "revision": 1,
                         "final_text": "最终规矩"},
            )
            await db.commit()
            assert receipt.result["status"] == "approved"
            assert receipt.result.get("memory_id")
            mid = receipt.result["memory_id"]
            row = await db.get(BookAgentMemory, mid)
            assert row is not None and row.content == "最终规矩"
            assert row.kind == "writing_rule"
            assert row.source_interaction_id == first.id

            denied = await cmd.dispatch_command(
                db, command_id="mem-dispatch-deny", user_id="u-mem",
                command_type="interaction_deny",
                payload={"interaction_id": deny.id, "revision": 1},
            )
            await db.commit()
            assert denied.result["status"] == "denied"
            withdrawn = await cmd.dispatch_command(
                db, command_id="mem-dispatch-withdraw", user_id="u-mem",
                command_type="interaction_withdraw",
                payload={"interaction_id": withdraw.id, "revision": 1},
            )
            await db.commit()
            assert withdrawn.result["status"] == "withdrawn"
            rows = list((await db.scalars(select(BookAgentMemory))).all())
            assert [r.id for r in rows] == [mid]
            assert await memory.load_writing_rules_section(db, "n-mem") == (
                memory.WRITING_RULES_HEADER + "\n- 最终规矩"
            )

    _run(tmp_path, scenario)


def test_promote_note_to_writing_rule_requires_confirmation(tmp_path, monkeypatch):
    async def scenario(factory):
        monkeypatch.setattr(db_mod, "async_session", factory)
        ctx = _ctx()
        # 先以普通 note 存入（只用于对话）
        async with factory() as db:
            note = await memory.upsert_memory(
                db, "n-mem", "原本只是笔记，需要逐条提升", kind="note"
            )
            note_id = note.id
        before_pending = await run_tool(ctx, "remember_book_memory", {
            "kind": "writing_rule", "content": "提升后：全程第一人称",
            "memory_id": note_id,
        })
        assert before_pending.ok and before_pending.meta["status"] == "pending"
        async with factory() as db:
            row = await db.get(BookAgentMemory, note_id)
            assert row.kind == "note" and row.content == "原本只是笔记，需要逐条提升"
            assert await memory.load_writing_rules_section(db, "n-mem") == ""
            it = (await db.scalars(select(AgentInteraction))).one()
            assert it.status == "pending"
            payload = json.loads(it.payload_json)
            assert payload.get("memory_id") == note_id
            # 作者确认终稿 → 同一行被提升为 writing_rule
            result, mem_row = await consent.approve_interaction_with_memory(
                db, it.id, user_id="u-mem", expected_revision=1,
                final_text="提升后：全程第一人称＋章末钩子",
            )
            await db.commit()
            assert result.status == "approved" and mem_row is not None
            assert mem_row.id == note_id and mem_row.kind == "writing_rule"
            assert mem_row.content == "提升后：全程第一人称＋章末钩子"
            body = await memory.load_writing_rules_section(db, "n-mem")
            assert "提升后" in body and "原本只是笔记" not in body

    _run(tmp_path, scenario)


def test_direct_approve_interaction_also_materializes_memory(tmp_path):
    async def scenario(factory):
        async with factory() as db:
            created = await interactions.create_interaction(
                db, user_id="u-mem", kind="writing_rule_confirm",
                original_text="直接确认的写作规矩", novel_id="n-mem",
            )
            await db.commit()
            result = await interactions.approve_interaction(
                db, created.interaction.id, user_id="u-mem",
                final_text="直接确认后的终稿",
            )
            await db.commit()
            assert result.applied is True and result.status == "approved"
            rows = list((await db.scalars(select(BookAgentMemory))).all())
            assert len(rows) == 1
            assert rows[0].kind == "writing_rule"
            assert rows[0].content == "直接确认后的终稿"
            assert rows[0].source_interaction_id == created.interaction.id
            assert "直接确认后的终稿" in await memory.load_writing_rules_section(
                db, "n-mem"
            )
            # 再次调用 approve_interaction 是终态幂等，不重复写
            again = await interactions.approve_interaction(
                db, created.interaction.id, user_id="u-mem"
            )
            await db.commit()
            assert again.applied is False
            assert len(list((await db.scalars(select(BookAgentMemory))).all())) == 1

    _run(tmp_path, scenario)
