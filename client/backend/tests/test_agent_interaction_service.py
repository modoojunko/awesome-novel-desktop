"""c-agent-runtime-sqlite 1.7: agent_interactions 六态/命令幂等/事件/边界测试。

每组用例在自己的临时文件 SQLite 上建全量 ``Base.metadata``，用独立 async
engine 验证事务/事件/重启语义，不依赖全局测试库状态，也不改旧 assistant 存储。
"""

import asyncio
import json
from datetime import datetime, timedelta

import pytest
from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import models  # noqa: F401 —— 注册 Base.metadata 全部表
from assistant import agent_interaction_service as svc
from assistant import agent_repository as repo
from db import Base
from models.agent_runtime import (
    AgentApproval,
    AgentCommand,
    AgentEvent,
    AgentInteraction,
)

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


def _run(tmp_path, scenario, name="agent_interactions.db"):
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
    return datetime(2026, 1, 1, 12, 0, second)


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


def _payload(row) -> dict:
    return json.loads(row.payload_json)


async def _session_actions(db, session_id) -> list[str]:
    page = await repo.read_session_events(db, session_id, limit=500)
    assert page.snapshot_required is False
    return [
        json.loads(row.payload_json)["action"]
        for row in page.events
        if row.type == svc.EVENT_INTERACTION_CHANGED
    ]


async def _session_events(db, session_id) -> list[dict]:
    page = await repo.read_session_events(db, session_id, limit=500)
    assert page.snapshot_required is False
    return [
        json.loads(row.payload_json)
        for row in page.events
        if row.type == svc.EVENT_INTERACTION_CHANGED
    ]


async def _scope_events(db, scope_type, scope_id) -> list[dict]:
    page = await repo.read_scope_events(
        db, scope_type=scope_type, scope_id=scope_id, limit=500
    )
    assert page.snapshot_required is False
    return [
        json.loads(row.payload_json)
        for row in page.events
        if row.type == svc.EVENT_INTERACTION_CHANGED
    ]


async def _count(db, model) -> int:
    return int((await db.scalar(select(func.count()).select_from(model))) or 0)


async def _create(
    db,
    *,
    user_id="u1",
    kind=svc.KIND_WRITING_RULE_CONFIRM,
    original_text="规则",
    novel_id="n1",
    session_id=None,
    target_key=None,
    now_value=None,
    **kwargs,
):
    result = await svc.create_interaction(
        db,
        user_id=user_id,
        kind=kind,
        original_text=original_text,
        novel_id=novel_id,
        session_id=session_id,
        target_key=target_key,
        now=now_value if now_value is not None else _t(1),
        **kwargs,
    )
    return result.interaction


# ── 创建：归属 / kind / payload / 证据 / 事件 scope ─────────────────


async def _create_scenario(factory):
    sid = await _seed_session(factory)
    sid_u2 = await _seed_session(factory, user="u2", novel="n2", thread="tab")

    async with factory() as db:
        msg = await repo.append_message(
            db, sid, role="user", content="请记住：少用形容词", user_id="u1"
        )
        run = await repo.create_run(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            session_id=sid,
            now=_t(1),
        )
        await db.commit()
        msg_id, run_id = msg.id, run.id

    async with factory() as db:
        result = await svc.create_interaction(
            db,
            user_id="u1",
            kind=svc.KIND_WRITING_RULE_CONFIRM,
            original_text="少用形容词",
            session_id=sid,
            target={"memory_kind": "writing_rule", "novel_id": "n1"},
            validation={"ok": True, "checks": ["nonempty"]},
            extra_payload={"memory_kind": "writing_rule"},
            target_key="rule:style",
            source_message_id=msg_id,
            source_run_id=run_id,
            consent_kind="authored_message",
            consent_message_id=msg_id,
            now=_t(2),
        )
        row = result.interaction
        assert result.superseded == ()
        assert row.user_id == "u1"
        assert row.novel_id == "n1"  # 有会话时默认取会话所属书
        assert row.session_id == sid
        assert row.kind == svc.KIND_WRITING_RULE_CONFIRM
        assert row.status == svc.STATUS_PENDING
        assert row.revision == 1
        assert row.created_at == _t(2) and row.updated_at == _t(2)
        assert row.decided_at is None and row.decided_by is None
        assert row.superseded_by_id is None
        assert row.source_message_id == msg_id
        assert row.source_run_id == run_id
        assert row.consent_kind == "authored_message"
        assert row.consent_message_id == msg_id
        assert row.target_key == "rule:style"
        payload = _payload(row)
        assert payload["original_text"] == "少用形容词"
        assert payload["final_text"] == "少用形容词"
        assert payload["target"] == {"memory_kind": "writing_rule", "novel_id": "n1"}
        assert payload["validation"] == {"ok": True, "checks": ["nonempty"]}
        assert payload["memory_kind"] == "writing_rule"
        assert payload["edited_by"] is None and payload["edited_at"] is None
        first_id = row.id
        await db.commit()

    # 账号级画像提案：无书/无会话是合法的，落 user scope。
    async with factory() as db:
        result = await svc.create_interaction(
            db,
            user_id="u1",
            kind=svc.KIND_PROFILE_PROPOSAL,
            original_text="作者身份：独立写作者",
            target_key="profile:identity",
            now=_t(3),
        )
        profile = result.interaction
        assert profile.novel_id is None and profile.session_id is None
        profile_id = profile.id
        await db.commit()

    # 校验失败不得留下任何行。
    async with factory() as db:
        before = await _count(db, AgentInteraction)
        with pytest.raises(ValueError):
            await svc.create_interaction(
                db, user_id="u1", kind="not_a_kind", original_text="x", novel_id="n1"
            )
        with pytest.raises(ValueError):
            await svc.create_interaction(
                db,
                user_id="u1",
                kind=svc.KIND_WRITING_RULE_CONFIRM,
                original_text="x",
            )
        with pytest.raises(ValueError):
            await svc.create_interaction(
                db,
                user_id="u1",
                kind=svc.KIND_WRITING_RULE_CONFIRM,
                original_text="   ",
                novel_id="n1",
            )
        with pytest.raises(ValueError):
            await svc.create_interaction(
                db,
                user_id="u1",
                kind=svc.KIND_WRITING_RULE_CONFIRM,
                original_text="x",
                novel_id="n1",
                extra_payload={"original_text": "覆盖"},
            )
        with pytest.raises(ValueError):
            await svc.create_interaction(
                db,
                user_id="u1",
                kind=svc.KIND_WRITING_RULE_CONFIRM,
                original_text="x",
                session_id=sid,
                novel_id="n2",
            )
        with pytest.raises(repo.SessionUnavailableError):
            await svc.create_interaction(
                db,
                user_id="u1",
                kind=svc.KIND_WRITING_RULE_CONFIRM,
                original_text="x",
                session_id=sid_u2,
            )
        assert await _count(db, AgentInteraction) == before

    async with factory() as db:
        rows = await svc.list_interactions(db, user_id="u1", novel_id="n1")
        assert [row.id for row in rows] == [first_id]
        rows = await svc.list_interactions(db, user_id="u1", novel_id=None)
        assert [row.id for row in rows] == [profile_id]
        assert await svc.count_pending_interactions(db, user_id="u1") == 2
        assert await svc.count_pending_interactions(db, user_id="u1", novel_id="n1") == 1
        assert await svc.get_interaction(db, first_id, user_id="u1") is not None
        assert await svc.get_interaction(db, first_id, user_id="u2") is None
        with pytest.raises(ValueError):
            await svc.list_interactions(db, user_id="u1", status="bogus")

    # 事件：会话 + book scope；账号级 → user scope，无 session 事件。
    async with factory() as db:
        session_events = await _session_events(db, sid)
        assert len(session_events) == 1
        ev = session_events[0]
        assert ev["action"] == "created" and ev["status"] == "pending"
        assert ev["interaction_id"] == first_id
        assert ev["kind"] == svc.KIND_WRITING_RULE_CONFIRM
        assert ev["revision"] == 1 and ev["previous_status"] is None
        assert ev["target_key"] == "rule:style"
        assert ev["session_id"] == sid and ev["novel_id"] == "n1"
        # 事件只带元数据，不带提案正文。
        assert "original_text" not in ev and "final_text" not in ev
        book_events = await _scope_events(db, "book", "n1")
        assert [e["interaction_id"] for e in book_events] == [first_id]
        user_events = await _scope_events(db, "user", "u1")
        assert [e["interaction_id"] for e in user_events] == [profile_id]
        assert user_events[0]["novel_id"] is None
        assert user_events[0]["session_id"] is None
        # profile 提案没有任何会话事件（它没有 session）。
        assert await _scope_events(db, "book", "n2") == []


def test_create_validation_payload_scope_events(tmp_path):
    _run(tmp_path, _create_scenario)


# ── 编辑 / 修改后确认 / 终态幂等 ────────────────────────────────────


async def _edit_approve_scenario(factory):
    sid = await _seed_session(factory)

    async with factory() as db:
        row = await _create(
            db,
            original_text="原提案：少用形容词",
            session_id=sid,
            target_key="rule:style",
            now_value=_t(1),
        )
        iid = row.id
        await db.commit()

    async with factory() as db:
        r = await svc.edit_interaction(
            db,
            iid,
            user_id="u1",
            final_text="第一次修改",
            expected_revision=1,
            now=_t(2),
        )
        assert r.applied is True
        assert r.outcome == svc.OUTCOME_APPLIED
        assert r.status == svc.STATUS_PENDING
        assert r.previous_status == svc.STATUS_PENDING
        assert r.interaction.revision == 2
        await db.commit()

    async with factory() as db:
        row = await svc.get_interaction(db, iid, user_id="u1")
        payload = _payload(row)
        assert payload["original_text"] == "原提案：少用形容词"
        assert payload["final_text"] == "第一次修改"
        assert payload["edited_by"] == "u1"
        assert payload["edited_at"] == _t(2).isoformat()
        assert row.status == svc.STATUS_PENDING and row.decided_by is None
        assert await _session_actions(db, sid) == ["created", "edited"]

        # 旧 revision 的编辑被拒（不写库、不写事件），调用方刷新后可重试。
        with pytest.raises(svc.InteractionRevisionConflictError) as exc:
            await svc.edit_interaction(
                db,
                iid,
                user_id="u1",
                final_text="旧窗口",
                expected_revision=1,
                now=_t(3),
            )
        assert exc.value.expected_revision == 1 and exc.value.actual_revision == 2
        with pytest.raises(svc.InteractionRevisionConflictError):
            await svc.approve_interaction(
                db, iid, user_id="u1", expected_revision=1, now=_t(3)
            )
        assert row.revision == 2
        assert await _session_actions(db, sid) == ["created", "edited"]

        # 文本未变：不递增 revision、不写事件。
        same = await svc.edit_interaction(
            db,
            iid,
            user_id="u1",
            final_text="第一次修改",
            expected_revision=2,
            now=_t(4),
        )
        assert same.applied is False
        assert same.outcome == svc.OUTCOME_UNCHANGED
        assert same.interaction.revision == 2

        edit2 = await svc.edit_interaction(
            db,
            iid,
            user_id="u1",
            final_text="第二次修改",
            expected_revision=2,
            now=_t(5),
        )
        assert edit2.applied is True and edit2.interaction.revision == 3

        # “按修改后的内容确认”：同一张卡，revision 因文本改变再 +1，不产生新卡。
        ok = await svc.approve_interaction(
            db,
            iid,
            user_id="u1",
            final_text="作者终稿",
            expected_revision=3,
            now=_t(6),
        )
        assert ok.applied is True and ok.status == svc.STATUS_APPROVED
        assert ok.outcome == svc.OUTCOME_APPLIED
        assert ok.interaction.revision == 4
        assert ok.interaction.decided_by == "u1"
        assert ok.interaction.decided_at == _t(6)
        await db.commit()

    async with factory() as db:
        row = await svc.get_interaction(db, iid, user_id="u1")
        assert row.status == svc.STATUS_APPROVED
        assert row.decided_by == "u1" and row.decided_at == _t(6)
        payload = _payload(row)
        assert payload["original_text"] == "原提案：少用形容词"
        assert payload["final_text"] == "作者终稿"
        assert payload["edited_by"] == "u1"
        assert payload["edited_at"] == _t(6).isoformat()
        assert await _count(db, AgentInteraction) == 1  # 不产生第二张卡
        assert await _session_actions(db, sid) == [
            "created",
            "edited",
            "edited",
            "approved",
        ]
        book_events = await _scope_events(db, "book", "n1")
        assert [e["action"] for e in book_events] == [
            "created",
            "edited",
            "edited",
            "approved",
        ]
        assert book_events[-1]["status"] == "approved"
        assert book_events[-1]["revision"] == 4
        assert book_events[-1]["decided_by"] == "u1"

        # 终态不可逆：所有操作返回已处理，不改状态/payload/事件。
        events_before = len(await _session_events(db, sid))
        calls = [
            lambda: svc.approve_interaction(db, iid, user_id="u1", now=_t(7)),
            lambda: svc.deny_interaction(db, iid, user_id="u1", now=_t(7)),
            lambda: svc.withdraw_interaction(db, iid, user_id="u1", now=_t(7)),
            lambda: svc.expire_interaction(db, iid, user_id="u1", now=_t(7)),
            lambda: svc.edit_interaction(
                db, iid, user_id="u1", final_text="终态再改", now=_t(7)
            ),
        ]
        for call in calls:
            res = await call()
            assert res.applied is False
            assert res.outcome == svc.OUTCOME_ALREADY_PROCESSED
            assert res.status == svc.STATUS_APPROVED
        assert row.status == svc.STATUS_APPROVED
        assert row.decided_at == _t(6) and row.decided_by == "u1"
        assert row.revision == 4
        assert _payload(row)["final_text"] == "作者终稿"
        assert len(await _session_events(db, sid)) == events_before
        await db.commit()

    # 未先编辑、直接在确认时带终稿：revision 也 +1，原提案保留。
    async with factory() as db:
        row2 = await _create(
            db,
            original_text="直接确认的原提案",
            session_id=sid,
            target_key="rule:direct",
            now_value=_t(8),
        )
        iid2 = row2.id
        await db.commit()

    async with factory() as db:
        r = await svc.approve_interaction(
            db,
            iid2,
            user_id="u1",
            final_text="直接修改后的终稿",
            expected_revision=1,
            now=_t(9),
        )
        assert r.applied is True and r.status == svc.STATUS_APPROVED
        assert r.interaction.revision == 2
        payload = _payload(r.interaction)
        assert payload["original_text"] == "直接确认的原提案"
        assert payload["final_text"] == "直接修改后的终稿"
        assert payload["edited_by"] == "u1" and payload["edited_at"] == _t(9).isoformat()
        await db.commit()


def test_edit_and_approve_with_final_text(tmp_path):
    _run(tmp_path, _edit_approve_scenario)


# ── 六态合法性 / 终态不可逆 ─────────────────────────────────────────


async def _six_state_scenario(factory):
    for from_status in svc.STATUSES:
        for to_status in svc.STATUSES:
            expected = from_status == svc.STATUS_PENDING and to_status in svc.TERMINAL_STATUSES
            assert svc.is_valid_transition(from_status, to_status) is expected
    svc.validate_transition(svc.STATUS_PENDING, svc.STATUS_APPROVED)
    for from_status in svc.TERMINAL_STATUSES:
        for to_status in svc.STATUSES:
            with pytest.raises(ValueError):
                svc.validate_transition(from_status, to_status)
    with pytest.raises(ValueError):
        svc.validate_transition("pending", "pending")
    with pytest.raises(ValueError):
        svc.is_valid_transition("nope", "approved")

    sid = await _seed_session(factory)
    async with factory() as db:
        approved = await _create(
            db, original_text="approved 提案", session_id=sid, target_key="rule:approved", now_value=_t(1)
        )
        denied = await _create(
            db, original_text="denied 提案", session_id=sid, target_key="rule:denied", now_value=_t(2)
        )
        withdrawn = await _create(
            db, original_text="withdrawn 提案", session_id=sid, target_key="rule:withdrawn", now_value=_t(3)
        )
        expired = await _create(
            db, original_text="expired 提案", session_id=sid, target_key="rule:expired", now_value=_t(4)
        )
        old = await _create(
            db, original_text="被替代的旧提案", session_id=sid, target_key="rule:supersede", now_value=_t(5)
        )
        replacement = await _create(
            db, original_text="新提案", session_id=sid, target_key="rule:supersede", now_value=_t(6)
        )
        pending = await _create(
            db, original_text="保持 pending", session_id=sid, target_key="rule:pending", now_value=_t(7)
        )
        await db.commit()

    async with factory() as db:
        await svc.approve_interaction(db, approved.id, user_id="u1", now=_t(10))
        await svc.deny_interaction(db, denied.id, user_id="u1", now=_t(11))
        await svc.withdraw_interaction(db, withdrawn.id, user_id="u1", now=_t(12))
        await svc.expire_interaction(
            db, expired.id, user_id="u1", reason="target_missing", now=_t(13)
        )
        await db.commit()

    async with factory() as db:
        arow = await svc.get_interaction(db, approved.id, user_id="u1")
        assert arow.status == svc.STATUS_APPROVED and arow.decided_by == "u1"
        assert arow.decided_at == _t(10)
        assert (await svc.get_interaction(db, denied.id, user_id="u1")).status == svc.STATUS_DENIED
        wrow = await svc.get_interaction(db, withdrawn.id, user_id="u1")
        assert wrow.status == svc.STATUS_WITHDRAWN and wrow.decided_by == "u1"
        erow = await svc.get_interaction(db, expired.id, user_id="u1")
        assert erow.status == svc.STATUS_EXPIRED and erow.decided_by == "system"
        assert erow.decided_at == _t(13)
        old_row = await svc.get_interaction(db, old.id, user_id="u1")
        assert old_row.status == svc.STATUS_SUPERSEDED
        assert old_row.superseded_by_id == replacement.id
        assert old_row.decided_by == "system" and old_row.decided_at == _t(6)
        assert (await svc.get_interaction(db, replacement.id, user_id="u1")).status == svc.STATUS_PENDING
        assert (await svc.get_interaction(db, pending.id, user_id="u1")).status == svc.STATUS_PENDING
        # 被 supersede 的事件仍保留，供回放。
        actions = await _session_actions(db, sid)
        assert actions.count("superseded") == 1
        assert actions.count("approved") == 1
        assert actions.count("denied") == 1
        assert actions.count("withdrawn") == 1
        assert actions.count("expired") == 1

        status_before = {
            row.id: (
                row.status,
                row.revision,
                row.decided_at,
                row.decided_by,
                row.superseded_by_id,
            )
            for row in await svc.list_interactions(db, user_id="u1")
        }
        events_before = len(await _session_events(db, sid))

        terminal_cases = [
            (approved.id, svc.OUTCOME_ALREADY_PROCESSED),
            (denied.id, svc.OUTCOME_ALREADY_PROCESSED),
            (withdrawn.id, svc.OUTCOME_ALREADY_PROCESSED),
            (expired.id, svc.OUTCOME_ALREADY_INVALIDATED),
            (old.id, svc.OUTCOME_ALREADY_INVALIDATED),
        ]
        for iid, expected_outcome in terminal_cases:
            for op in ("approve", "deny", "withdraw", "expire", "edit"):
                if op == "approve":
                    res = await svc.approve_interaction(db, iid, user_id="u1", now=_t(30))
                elif op == "deny":
                    res = await svc.deny_interaction(db, iid, user_id="u1", now=_t(30))
                elif op == "withdraw":
                    res = await svc.withdraw_interaction(db, iid, user_id="u1", now=_t(30))
                elif op == "expire":
                    res = await svc.expire_interaction(db, iid, user_id="u1", now=_t(30))
                else:
                    res = await svc.edit_interaction(
                        db, iid, user_id="u1", final_text="终态编辑", now=_t(30)
                    )
                assert res.applied is False
                assert res.outcome == expected_outcome
        after = {
            row.id: (
                row.status,
                row.revision,
                row.decided_at,
                row.decided_by,
                row.superseded_by_id,
            )
            for row in await svc.list_interactions(db, user_id="u1")
        }
        assert after == status_before
        assert len(await _session_events(db, sid)) == events_before

        # 终态再被 supersede_interaction 指向别的新提案也不得改写。
        replacement2 = await _create(
            db, original_text="另一个新提案", session_id=sid, target_key="rule:approved2", now_value=_t(40)
        )
        r = await svc.supersede_interaction(
            db,
            approved.id,
            user_id="u1",
            superseded_by_id=replacement2.id,
            now=_t(41),
        )
        assert r.applied is False and r.outcome == svc.OUTCOME_ALREADY_PROCESSED
        assert r.interaction.superseded_by_id is None
        await db.commit()


def test_six_states_and_terminal_immutability(tmp_path):
    _run(tmp_path, _six_state_scenario)


# ── supersede 规则：只限同 user/范围/kind/target_key ─────────────────


async def _supersede_scenario(factory):
    async with factory() as db:
        old = await _create(
            db, original_text="旧规则", novel_id="n1", target_key="t1", now_value=_t(1)
        )
        other_target = await _create(
            db, original_text="别的目标", novel_id="n1", target_key="t2", now_value=_t(2)
        )
        other_kind = await _create(
            db,
            kind=svc.KIND_PROFILE_PROPOSAL,
            original_text="同 target 但不同 kind",
            novel_id="n1",
            target_key="t1",
            now_value=_t(3),
        )
        other_book = await _create(
            db, original_text="别的书同 target", novel_id="n2", target_key="t1", now_value=_t(4)
        )
        acct_profile = await _create(
            db,
            kind=svc.KIND_PROFILE_PROPOSAL,
            original_text="账号级画像",
            novel_id=None,
            target_key="p1",
            now_value=_t(5),
        )
        book_profile = await _create(
            db,
            kind=svc.KIND_PROFILE_PROPOSAL,
            original_text="书级画像",
            novel_id="n1",
            target_key="p1",
            now_value=_t(6),
        )
        acct_profile2 = await _create(
            db,
            kind=svc.KIND_PROFILE_PROPOSAL,
            original_text="账号级画像新",
            novel_id=None,
            target_key="p1",
            now_value=_t(7),
        )
        no_key_a = await _create(
            db, original_text="无目标键 A", novel_id="n1", target_key=None, now_value=_t(8)
        )
        no_key_b = await _create(
            db, original_text="无目标键 B", novel_id="n1", target_key=None, now_value=_t(9)
        )
        await db.commit()

    async with factory() as db:
        old_row = await svc.get_interaction(db, old.id)
        assert old_row.status == svc.STATUS_PENDING  # 尚无同目标新提案
        acct_row = await svc.get_interaction(db, acct_profile.id)
        assert acct_row.status == svc.STATUS_SUPERSEDED
        assert acct_row.superseded_by_id == acct_profile2.id
        assert acct_row.decided_by == "system"
        book_profile_row = await svc.get_interaction(db, book_profile.id)
        assert book_profile_row.status == svc.STATUS_PENDING  # 书级 != 账号级
        await db.commit()

    async with factory() as db:
        new = await _create(
            db, original_text="新规则", novel_id="n1", target_key="t1", now_value=_t(10)
        )
        await db.commit()
        result_superseded = new
        assert new.status == svc.STATUS_PENDING

    async with factory() as db:
        old_row = await svc.get_interaction(db, old.id)
        assert old_row.status == svc.STATUS_SUPERSEDED
        assert old_row.superseded_by_id == result_superseded.id
        assert old_row.decided_by == "system" and old_row.decided_at == _t(10)
        # 仅同 scope/kind/target 的旧 pending 被替代。
        for unaffected in (
            other_target.id,
            other_kind.id,
            other_book.id,
            book_profile.id,
            no_key_a.id,
            no_key_b.id,
        ):
            assert (
                await svc.get_interaction(db, unaffected)
            ).status == svc.STATUS_PENDING
        # 这些交互都没有 session → 没有会话事件；创建事件里带出被替代卡 id。
        assert await _count(db, AgentEvent) == 0
        book_events = await _scope_events(db, "book", "n1")
        created = [e for e in book_events if e["action"] == "created" and e["interaction_id"] == result_superseded.id]
        assert created and created[0]["superseded_interaction_ids"] == [old.id]
        superseded_events = [
            e
            for e in book_events
            if e["action"] == "superseded" and e["interaction_id"] == old.id
        ]
        assert len(superseded_events) == 1
        assert superseded_events[0]["status"] == "superseded"
        assert superseded_events[0]["superseded_by_id"] == result_superseded.id
        await db.commit()

    # 第三次同目标：只 supersede 仍 pending 的第二张；已终态的旧卡不改写。
    async with factory() as db:
        third = await _create(
            db, original_text="第三张规则", novel_id="n1", target_key="t1", now_value=_t(20)
        )
        await db.commit()
    async with factory() as db:
        first = await svc.get_interaction(db, old.id)
        second = await svc.get_interaction(db, result_superseded.id)
        assert first.status == svc.STATUS_SUPERSEDED
        assert first.superseded_by_id == result_superseded.id  # 旧终态不改写
        assert second.status == svc.STATUS_SUPERSEDED
        assert second.superseded_by_id == third.id
        assert (await svc.get_interaction(db, third.id)).status == svc.STATUS_PENDING
        await db.commit()

    # 显式 supersede_interaction：校验同范围/同目标/同 kind；终态幂等。
    async with factory() as db:
        # 两个 pending，先造不同 target 再直接改成一个相同 target（测试用 setup）。
        a = await _create(db, original_text="A", novel_id="n1", target_key="s:x", now_value=_t(30))
        b = await _create(db, original_text="B", novel_id="n1", target_key="s:y", now_value=_t(31))
        b.target_key = "s:x"
        await db.flush()
        res = await svc.supersede_interaction(
            db, a.id, user_id="u1", superseded_by_id=b.id, now=_t(32)
        )
        assert res.applied is True and res.status == svc.STATUS_SUPERSEDED
        assert res.interaction.superseded_by_id == b.id
        assert res.interaction.decided_by == "system"
        # 幂等：再次调用不改写。
        again = await svc.supersede_interaction(
            db, a.id, user_id="u1", superseded_by_id=b.id, now=_t(33)
        )
        assert again.applied is False and again.outcome == svc.OUTCOME_ALREADY_INVALIDATED
        assert again.interaction.decided_at == _t(32)

        c = await _create(db, original_text="C", novel_id="n1", target_key="s:c", now_value=_t(34))
        d = await _create(db, original_text="D", novel_id="n1", target_key="s:d", now_value=_t(35))
        with pytest.raises(ValueError):
            await svc.supersede_interaction(
                db, c.id, user_id="u1", superseded_by_id=d.id, now=_t(36)
            )
        assert (await svc.get_interaction(db, c.id)).status == svc.STATUS_PENDING
        other_user = await _create(
            db, user_id="u2", original_text="他人", novel_id="n1", target_key="s:c", now_value=_t(37)
        )
        with pytest.raises(svc.InteractionNotFoundError):
            await svc.supersede_interaction(
                db, c.id, user_id="u1", superseded_by_id=other_user.id, now=_t(38)
            )
        with pytest.raises(ValueError):
            await svc.supersede_interaction(
                db, c.id, user_id="u1", superseded_by_id=c.id, now=_t(38)
            )
        await db.commit()


def test_supersede_same_scope_target_only(tmp_path):
    _run(tmp_path, _supersede_scenario)


# ── supersede 的“范围”是用户+书，不是单个 session ──────────────────


async def _supersede_across_sessions_scenario(factory):
    s1 = await _seed_session(factory, thread="ta")
    s2 = await _seed_session(factory, thread="tb", make_current=False)
    async with factory() as db:
        old = await _create(
            db,
            original_text="会话一里的旧规则",
            session_id=s1,
            target_key="rule:same-book",
            now_value=_t(1),
        )
        await db.commit()

    async with factory() as db:
        new = await svc.create_interaction(
            db,
            user_id="u1",
            kind=svc.KIND_WRITING_RULE_CONFIRM,
            original_text="另一会话里的新规则",
            session_id=s2,
            target_key="rule:same-book",
            now=_t(2),
        )
        await db.commit()
        new_id = new.interaction.id
        assert new.interaction.status == svc.STATUS_PENDING
        assert [row.id for row in new.superseded] == [old.id]

    async with factory() as db:
        old_row = await svc.get_interaction(db, old.id)
        assert old_row.status == svc.STATUS_SUPERSEDED
        assert old_row.superseded_by_id == new_id
        # 旧卡所在会话与新卡所在会话都有各自的 interaction.changed 事件。
        assert await _session_actions(db, s1) == ["created", "superseded"]
        assert await _session_actions(db, s2) == ["created"]
        assert (await _scope_events(db, "book", "n1"))[-1]["action"] == "superseded"
        await db.commit()


def test_supersede_spans_sessions_within_same_book(tmp_path):
    _run(tmp_path, _supersede_across_sessions_scenario)


# ── 幂等命令：revision / 重放 / 冲突 / 终态迟到 ─────────────────────


async def _command_scenario(factory):
    sid = await _seed_session(factory)
    async with factory() as db:
        row = await _create(
            db, original_text="原规则", session_id=sid, target_key="rule:cmd", now_value=_t(1)
        )
        iid = row.id
        await db.commit()

    async with factory() as db:
        r = await svc.command_edit_interaction(
            db,
            command_id="cmd-edit-1",
            user_id="u1",
            interaction_id=iid,
            revision=1,
            final_text="改稿一",
            now=_t(2),
        )
        assert r.applied is True and r.replayed is False
        assert r.outcome == svc.OUTCOME_APPLIED
        assert r.status == svc.STATUS_PENDING and r.revision == 2
        assert r.final_text == "改稿一"
        cmd = await repo.get_command(db, "cmd-edit-1")
        assert isinstance(cmd, AgentCommand)
        assert cmd.type == svc.COMMAND_INTERACTION_EDIT
        assert cmd.user_id == "u1" and cmd.novel_id == "n1" and cmd.session_id == sid
        assert cmd.thread_key == "tab"
        assert json.loads(cmd.payload_json) == {
            "interaction_id": iid,
            "revision": 1,
            "final_text": "改稿一",
        }
        stored = json.loads(cmd.result_json)
        assert stored["status"] == "pending" and stored["revision"] == 2
        assert stored["outcome"] == "applied" and stored["applied"] is True
        await db.commit()

    async with factory() as db:
        events_before = len(await _session_events(db, sid))
        replay = await svc.command_edit_interaction(
            db,
            command_id="cmd-edit-1",
            user_id="u1",
            interaction_id=iid,
            revision=1,
            final_text="改稿一",
            now=_t(3),
        )
        assert replay.replayed is True
        assert replay.applied is True
        assert replay.outcome == svc.OUTCOME_APPLIED
        assert replay.status == svc.STATUS_PENDING and replay.revision == 2
        await db.commit()
        assert len(await _session_events(db, sid)) == events_before

    # 同 command id 不同载荷/类型/用户：repo.claim_command 冲突不得被吞。
    async with factory() as db:
        with pytest.raises(repo.CommandConflictError):
            await svc.command_edit_interaction(
                db,
                command_id="cmd-edit-1",
                user_id="u1",
                interaction_id=iid,
                revision=1,
                final_text="另一文本",
            )
        with pytest.raises(repo.CommandConflictError):
            await svc.command_edit_interaction(
                db,
                command_id="cmd-edit-1",
                user_id="u1",
                interaction_id=iid,
                revision=2,
                final_text="改稿一",
            )
        with pytest.raises(repo.CommandConflictError):
            await svc.command_approve_interaction(
                db,
                command_id="cmd-edit-1",
                user_id="u1",
                interaction_id=iid,
                revision=2,
            )
        with pytest.raises(repo.CommandConflictError):
            await svc.command_edit_interaction(
                db,
                command_id="cmd-edit-1",
                user_id="u2",
                interaction_id=iid,
                revision=1,
                final_text="改稿一",
            )
        await db.commit()

    async with factory() as db:
        r = await svc.command_approve_interaction(
            db,
            command_id="cmd-approve-1",
            user_id="u1",
            interaction_id=iid,
            revision=2,
            final_text="作者终稿",
            now=_t(10),
        )
        assert r.applied is True and r.status == svc.STATUS_APPROVED
        assert r.revision == 3 and r.decided_by == "u1"
        assert r.final_text == "作者终稿"
        await db.commit()

    async with factory() as db:
        replay = await svc.command_approve_interaction(
            db,
            command_id="cmd-approve-1",
            user_id="u1",
            interaction_id=iid,
            revision=2,
            final_text="作者终稿",
            now=_t(11),
        )
        assert replay.replayed is True and replay.status == svc.STATUS_APPROVED
        assert replay.revision == 3
        await db.commit()

    # 终态迟到：即使 revision 已过时也先返回已处理/已失效，不抛冲突、不写事件。
    async with factory() as db:
        events_before = len(await _session_events(db, sid))
        late = await svc.command_deny_interaction(
            db,
            command_id="cmd-deny-late",
            user_id="u1",
            interaction_id=iid,
            revision=2,
            now=_t(12),
        )
        assert late.applied is False
        assert late.outcome == svc.OUTCOME_ALREADY_PROCESSED
        assert late.status == svc.STATUS_APPROVED and late.revision == 3
        await db.commit()
        assert len(await _session_events(db, sid)) == events_before

    async with factory() as db:
        replay_late = await svc.command_deny_interaction(
            db,
            command_id="cmd-deny-late",
            user_id="u1",
            interaction_id=iid,
            revision=2,
            now=_t(13),
        )
        assert replay_late.replayed is True
        assert replay_late.outcome == svc.OUTCOME_ALREADY_PROCESSED
        assert replay_late.applied is False

    # pending 上的旧 revision：抛冲突；SAVEPOINT 回滚占位，刷新后可复用同 id。
    async with factory() as db:
        row2 = await _create(
            db, original_text="第二张", session_id=sid, target_key="rule:cmd2", now_value=_t(20)
        )
        iid2 = row2.id
        await db.commit()
    async with factory() as db:
        ok = await svc.command_edit_interaction(
            db,
            command_id="cmd-edit-2",
            user_id="u1",
            interaction_id=iid2,
            revision=1,
            final_text="A",
            now=_t(21),
        )
        assert ok.applied is True and ok.revision == 2
        await db.commit()

    async with factory() as db:
        with pytest.raises(svc.InteractionRevisionConflictError) as exc:
            await svc.command_edit_interaction(
                db,
                command_id="cmd-stale",
                user_id="u1",
                interaction_id=iid2,
                revision=1,
                final_text="B",
                now=_t(22),
            )
        assert exc.value.expected_revision == 1 and exc.value.actual_revision == 2
        assert await repo.get_command(db, "cmd-stale") is None
        retry = await svc.command_edit_interaction(
            db,
            command_id="cmd-stale",
            user_id="u1",
            interaction_id=iid2,
            revision=2,
            final_text="B",
            now=_t(23),
        )
        assert retry.applied is True and retry.revision == 3
        await db.commit()

    async with factory() as db:
        row = await svc.get_interaction(db, iid2, user_id="u1")
        assert row.status == svc.STATUS_PENDING and row.revision == 3
        assert _payload(row)["final_text"] == "B"
        await db.commit()


def test_command_idempotency_revision_and_conflicts(tmp_path):
    _run(tmp_path, _command_scenario)


# ── pending 不阻塞 run / 不自动过期 / 重启仍可操作 ─────────────────


def test_pending_survives_restart_and_does_not_block_run(tmp_path):
    path = tmp_path / "agent_interactions_restart.db"

    async def _first():
        engine = _new_engine(path)
        try:
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            factory = async_sessionmaker(engine, expire_on_commit=False)
            async with factory() as db:
                session = await repo.create_session(
                    db,
                    user_id="u1",
                    novel_id="n1",
                    thread_key="tab",
                    make_current=True,
                    now=_t(0),
                )
                sid = session.id
                run = await repo.create_run(
                    db,
                    user_id="u1",
                    novel_id="n1",
                    thread_key="tab",
                    session_id=sid,
                    now=_t(1),
                )
                rid = run.id
                c = await svc.create_interaction(
                    db,
                    user_id="u1",
                    kind=svc.KIND_WRITING_RULE_CONFIRM,
                    original_text="重启后仍可确认的规则",
                    session_id=sid,
                    target_key="rule:restart",
                    now=_t(2),
                )
                iid = c.interaction.id
                await db.commit()
                assert await _count(db, AgentApproval) == 0
                assert await _count(db, AgentEvent) == 1
                run_now = await repo.get_run(db, rid)
                assert run_now.status == "running"
                assert run_now.status != "waiting_approval"
                return iid, sid, rid
        finally:
            await engine.dispose()

    iid, sid, rid = asyncio.run(_first())

    async def _second():
        engine = _new_engine(path)
        try:
            factory = async_sessionmaker(engine, expire_on_commit=False)
            async with factory() as db:
                row = await svc.get_interaction(db, iid, user_id="u1")
                assert row is not None
                assert row.status == svc.STATUS_PENDING and row.revision == 1
                run = await repo.get_run(db, rid)
                assert run.status == "running"
                assert await svc.count_pending_interactions(db, user_id="u1") == 1
                # 重启后事件仍在，可回放 created。
                actions = await _session_actions(db, sid)
                assert actions == ["created"]

                # 不按时间自动过期：很晚才读取仍 pending；再创建别的交互也不会扫掉它。
                later = _t(2) + timedelta(days=365)
                other = await svc.create_interaction(
                    db,
                    user_id="u1",
                    kind=svc.KIND_PROFILE_PROPOSAL,
                    original_text="另一条提案",
                    novel_id=None,
                    target_key="profile:later",
                    now=later,
                )
                assert other.interaction.status == svc.STATUS_PENDING
                row = await svc.get_interaction(db, iid, user_id="u1")
                assert row.status == svc.STATUS_PENDING
                await db.commit()

            async with factory() as db:
                r = await svc.approve_interaction(
                    db,
                    iid,
                    user_id="u1",
                    now=_t(2) + timedelta(days=400),
                )
                assert r.applied is True and r.status == svc.STATUS_APPROVED
                run = await repo.get_run(db, rid)
                # 确认也不会改变/恢复 run 状态。
                assert run.status == "running"
                assert await _count(db, AgentApproval) == 0
                await db.commit()
        finally:
            await engine.dispose()

    asyncio.run(_second())


# ── 记忆清空：只撤对应 scope pending；已终态历史不改写 ──────────────


async def _memory_clear_scenario(factory):
    s1 = await _seed_session(factory, novel="n1", thread="tab1")
    s2 = await _seed_session(factory, novel="n1", thread="tab2", make_current=False)
    s3 = await _seed_session(factory, novel="n2", thread="tab3", make_current=False)

    async with factory() as db:
        p1 = await _create(
            db, original_text="规则一", novel_id="n1", session_id=s1, target_key="r1", now_value=_t(1)
        )
        approved1 = await _create(
            db, original_text="已确认规则", novel_id="n1", session_id=s1, target_key="r2", now_value=_t(2)
        )
        await svc.approve_interaction(db, approved1.id, user_id="u1", now=_t(3))
        p2 = await _create(
            db, original_text="规则二", novel_id="n1", session_id=s2, target_key="r3", now_value=_t(4)
        )
        p4 = await _create(
            db, original_text="管理入口规则", novel_id="n1", target_key="r5", now_value=_t(5)
        )
        profile1 = await _create(
            db,
            kind=svc.KIND_PROFILE_PROPOSAL,
            original_text="画像提案一",
            novel_id="n1",
            session_id=s1,
            target_key="p1",
            now_value=_t(6),
        )
        other_book = await _create(
            db, original_text="别的书规则", novel_id="n2", session_id=s3, target_key="r4", now_value=_t(7)
        )
        profile2 = await _create(
            db,
            kind=svc.KIND_PROFILE_PROPOSAL,
            original_text="账号级画像提案",
            novel_id=None,
            target_key="p2",
            now_value=_t(8),
        )
        approved_profile = await _create(
            db,
            kind=svc.KIND_PROFILE_PROPOSAL,
            original_text="已确认画像提案",
            novel_id=None,
            target_key="p3",
            now_value=_t(9),
        )
        await svc.approve_interaction(db, approved_profile.id, user_id="u1", now=_t(10))
        await db.commit()

    # clear_notes 没有对应确认卡，不能顺手撤写作规矩/画像。
    async with factory() as db:
        events_before = len(await _session_events(db, s1))
        out = await svc.withdraw_pending_for_memory_clear(
            db, user_id="u1", memory_group=svc.MEMORY_GROUP_CLEAR_NOTES, novel_id="n1", now=_t(20)
        )
        assert out == ()
        assert (await svc.get_interaction(db, p1.id)).status == svc.STATUS_PENDING
        assert (await svc.get_interaction(db, profile1.id)).status == svc.STATUS_PENDING
        assert len(await _session_events(db, s1)) == events_before
        await db.commit()

    async with factory() as db:
        out = await svc.withdraw_pending_for_memory_clear(
            db,
            user_id="u1",
            memory_group=svc.MEMORY_GROUP_CLEAR_WRITING_RULES,
            novel_id="n1",
            now=_t(21),
        )
        assert {row.id for row in out} == {p1.id, p2.id, p4.id}
        for row in out:
            assert row.status == svc.STATUS_WITHDRAWN
            assert row.decided_by == "u1" and row.decided_at == _t(21)
        await db.commit()

    async with factory() as db:
        assert (await svc.get_interaction(db, approved1.id)).status == svc.STATUS_APPROVED
        assert (await svc.get_interaction(db, approved1.id)).decided_at == _t(3)
        assert (await svc.get_interaction(db, profile1.id)).status == svc.STATUS_PENDING
        assert (await svc.get_interaction(db, other_book.id)).status == svc.STATUS_PENDING
        assert (await svc.get_interaction(db, profile2.id)).status == svc.STATUS_PENDING
        assert (await svc.get_interaction(db, approved_profile.id)).status == svc.STATUS_APPROVED
        actions_s1 = await _session_actions(db, s1)
        assert actions_s1.count("withdrawn") == 1  # p1
        actions_s2 = await _session_actions(db, s2)
        assert actions_s2.count("withdrawn") == 1  # p2
        actions_s3 = await _session_actions(db, s3)
        assert "withdrawn" not in actions_s3
        book_events = await _scope_events(db, "book", "n1")
        assert sum(1 for e in book_events if e["action"] == "withdrawn") == 3

        # 幂等：再清一次没有 pending，不新增事件。
        n_before = len(book_events)
        again = await svc.withdraw_pending_for_memory_clear(
            db,
            user_id="u1",
            memory_group=svc.MEMORY_GROUP_CLEAR_WRITING_RULES,
            novel_id="n1",
            now=_t(22),
        )
        assert again == ()
        assert len(await _scope_events(db, "book", "n1")) == n_before
        await db.commit()

    # 未知分组 / 缺 book 必须拒绝，不得模糊清空。
    async with factory() as db:
        with pytest.raises(ValueError):
            await svc.withdraw_pending_for_memory_clear(
                db, user_id="u1", memory_group="clear_all", novel_id="n1"
            )
        with pytest.raises(ValueError):
            await svc.withdraw_pending_for_memory_clear(
                db, user_id="u1", memory_group=svc.MEMORY_GROUP_CLEAR_WRITING_RULES
            )
        await db.commit()

    # 清空画像只撤 user 级 pending profile_proposal（含挂书的），不动写作规矩。
    async with factory() as db:
        out = await svc.withdraw_pending_for_memory_clear(
            db, user_id="u1", memory_group=svc.MEMORY_GROUP_CLEAR_PROFILE, now=_t(30)
        )
        assert {row.id for row in out} == {profile1.id, profile2.id}
        for row in out:
            assert row.status == svc.STATUS_WITHDRAWN
            assert row.decided_by == "u1" and row.decided_at == _t(30)
        await db.commit()

    async with factory() as db:
        assert (await svc.get_interaction(db, approved_profile.id)).status == svc.STATUS_APPROVED
        assert (await svc.get_interaction(db, profile1.id)).status == svc.STATUS_WITHDRAWN
        assert (await svc.get_interaction(db, profile2.id)).status == svc.STATUS_WITHDRAWN
        assert (await svc.get_interaction(db, other_book.id)).status == svc.STATUS_PENDING
        # 账号级画像没有会话：只有 user scope 的 created/withdrawn 事件。
        user_events = await _scope_events(db, "user", "u1")
        assert [
            e["action"] for e in user_events if e["interaction_id"] == profile2.id
        ] == ["created", "withdrawn"]
        await db.commit()


def test_memory_group_clear_withdraws_only_matching_pending(tmp_path):
    _run(tmp_path, _memory_clear_scenario)


# ── 清理/备份边界：session/thread/book/account + pending 不进备份 ───


async def _delete_and_backup_scenario(factory):
    assert svc.BACKUP_INCLUDES_PENDING_INTERACTIONS is False
    assert svc.SINGLE_BOOK_DELIVERY_INCLUDES_INTERACTIONS is False

    s1 = await _seed_session(factory, user="u1", novel="n1", thread="t1")
    s2 = await _seed_session(factory, user="u1", novel="n1", thread="t2", make_current=False)
    s3 = await _seed_session(factory, user="u1", novel="n2", thread="t3", make_current=False)
    s4 = await _seed_session(factory, user="u1", novel="n1", thread="t4", make_current=False)
    su2 = await _seed_session(factory, user="u2", novel="n9", thread="t9")

    async with factory() as db:
        i_s1_pending = await _create(
            db, original_text="会话1 pending", novel_id="n1", session_id=s1, target_key="a", now_value=_t(1)
        )
        i_s1_approved = await _create(
            db, original_text="会话1 approved", novel_id="n1", session_id=s1, target_key="b", now_value=_t(2)
        )
        await svc.approve_interaction(db, i_s1_approved.id, user_id="u1", now=_t(3))
        i_s2 = await _create(
            db, original_text="线程2", novel_id="n1", session_id=s2, target_key="c", now_value=_t(4)
        )
        i_s3 = await _create(
            db, original_text="别的书", novel_id="n2", session_id=s3, target_key="d", now_value=_t(5)
        )
        i_book = await _create(
            db, original_text="书级管理入口", novel_id="n1", target_key="e", now_value=_t(6)
        )
        i_acct = await _create(
            db, kind=svc.KIND_PROFILE_PROPOSAL, original_text="账号级画像", novel_id=None, target_key="f", now_value=_t(7)
        )
        i_s4 = await _create(
            db, original_text="会话4 待清空", novel_id="n1", session_id=s4, target_key="g", now_value=_t(8)
        )
        i_u2 = await _create(
            db, user_id="u2", original_text="他人交互", novel_id="n9", session_id=su2, target_key="h", now_value=_t(9)
        )
        await db.commit()

    async with factory() as db:
        # 完整备份候选：只含终态；pending 一律不导出。
        backup = await svc.list_terminal_interactions_for_backup(db, user_id="u1")
        assert [row.id for row in backup] == [i_s1_approved.id]
        assert await svc.list_terminal_interactions_for_backup(
            db, user_id="u1", novel_id="n1"
        )
        terminal = await svc.list_interactions(db, user_id="u1", terminal_only=True)
        assert [row.id for row in terminal] == [i_s1_approved.id]
        pending = await svc.list_interactions(db, user_id="u1", status=svc.STATUS_PENDING)
        assert i_s1_pending.id in {row.id for row in pending}
        assert i_s1_approved.id not in {row.id for row in pending}
        await db.commit()

    async with factory() as db:
        # 归档会话清空：repo.delete_session_contents 已包含删除该会话交互。
        counts = await repo.delete_session_contents(db, s4, user_id="u1")
        assert counts["agent_interactions"] == 1
        assert await svc.get_interaction(db, i_s4.id, user_id="u1") is None
        await db.commit()

    async with factory() as db:
        deleted = await svc.delete_interactions_for_session(db, s1, user_id="u1")
        assert deleted == 2
        assert await svc.get_interaction(db, i_s1_pending.id, user_id="u1") is None
        assert await svc.get_interaction(db, i_s1_approved.id, user_id="u1") is None
        assert (await svc.get_interaction(db, i_s2.id)).status == svc.STATUS_PENDING
        assert await svc.delete_interactions_for_session(db, s1, user_id="u1") == 0
        await db.commit()

    async with factory() as db:
        deleted = await svc.delete_interactions_for_thread(
            db, user_id="u1", novel_id="n1", thread_key="t2"
        )
        assert deleted == 1
        assert await svc.get_interaction(db, i_s2.id) is None
        assert await svc.get_interaction(db, i_book.id) is not None
        assert await svc.delete_interactions_for_thread(
            db, user_id="u1", novel_id="n1", thread_key="t2"
        ) == 0
        await db.commit()

    async with factory() as db:
        deleted = await svc.delete_interactions_for_book(db, user_id="u1", novel_id="n1")
        assert deleted == 1  # 只剩无 session 的书级交互
        assert await svc.get_interaction(db, i_book.id) is None
        assert await svc.get_interaction(db, i_s3.id) is not None
        assert await svc.get_interaction(db, i_acct.id) is not None
        assert await svc.get_interaction(db, i_u2.id) is not None
        assert await svc.delete_interactions_for_book(
            db, user_id="u1", novel_id="n1"
        ) == 0
        await db.commit()

    async with factory() as db:
        deleted = await svc.delete_interactions_for_account(db, user_id="u1")
        assert deleted == 2  # 剩 i_s3（别的书）+ i_acct（账号级）
        await db.commit()

    async with factory() as db:
        remaining = list((await db.scalars(select(AgentInteraction))).all())
        assert [row.id for row in remaining] == [i_u2.id]
        assert await svc.delete_interactions_for_account(db, user_id="u1") == 0
        assert await svc.delete_interactions_for_account(db, user_id="u2") == 1
        await db.commit()
        assert await _count(db, AgentInteraction) == 0


def test_cleanup_helpers_and_backup_pending_boundary(tmp_path):
    _run(tmp_path, _delete_and_backup_scenario)


async def _backup_cleared_scenario(factory):
    sid = await _seed_session(factory)
    async with factory() as db:
        pending = await _create(
            db, original_text="pending", session_id=sid, target_key="b1", now_value=_t(1)
        )
        approved = await _create(
            db, original_text="approved", session_id=sid, target_key="b2", now_value=_t(2)
        )
        await svc.approve_interaction(db, approved.id, user_id="u1", now=_t(3))
        await db.commit()
        pending_id, approved_id = pending.id, approved.id

    async with factory() as db:
        rows = await svc.list_terminal_interactions_for_backup(db, user_id="u1")
        assert [row.id for row in rows] == [approved_id]
        assert all(row.status in svc.TERMINAL_STATUSES for row in rows)
        assert pending_id not in {row.id for row in rows}
        await db.commit()

    # 只写 cleared_at 墓碑（不删交互）时，备份查询也不能带回已清空会话残留。
    async with factory() as db:
        assert await repo.mark_session_cleared(db, sid, user_id="u1")
        await db.commit()

    async with factory() as db:
        assert await svc.list_terminal_interactions_for_backup(db, user_id="u1") == []
        # 终态仍可经普通查询回放（清理只在清空会话/删书/删号时发生）。
        rows = await svc.list_interactions(db, user_id="u1", terminal_only=True)
        assert [row.id for row in rows] == [approved_id]


def test_backup_excludes_pending_and_cleared_session_leftovers(tmp_path):
    _run(tmp_path, _backup_cleared_scenario)


# ── 跨用户隔离 / 引用归属 / 证据字段 ───────────────────────────────


async def _isolation_scenario(factory):
    s1 = await _seed_session(factory, user="u1", novel="n1", thread="t1")
    s1b = await _seed_session(
        factory, user="u1", novel="n1", thread="t1b", make_current=False
    )
    s2 = await _seed_session(factory, user="u2", novel="n1", thread="t2")

    async with factory() as db:
        msg1 = await repo.append_message(db, s1, role="user", content="请记住", user_id="u1")
        msg1b = await repo.append_message(db, s1b, role="user", content="另一会话", user_id="u1")
        msg2 = await repo.append_message(db, s2, role="user", content="他人消息", user_id="u2")
        run1 = await repo.create_run(
            db, user_id="u1", novel_id="n1", thread_key="t1", session_id=s1, now=_t(1)
        )
        run2 = await repo.create_run(
            db, user_id="u2", novel_id="n1", thread_key="t2", session_id=s2, now=_t(1)
        )
        await db.commit()
        msg1_id, msg1b_id, msg2_id = msg1.id, msg1b.id, msg2.id
        run1_id, run2_id = run1.id, run2.id

    async with factory() as db:
        c = await svc.create_interaction(
            db,
            user_id="u1",
            kind=svc.KIND_WRITING_RULE_CONFIRM,
            original_text="规则",
            session_id=s1,
            target_key="rule:iso",
            source_message_id=msg1_id,
            source_run_id=run1_id,
            consent_kind="authored_message",
            consent_message_id=msg1_id,
            now=_t(2),
        )
        iid = c.interaction.id
        assert c.interaction.source_message_id == msg1_id
        assert c.interaction.source_run_id == run1_id
        assert c.interaction.consent_kind == "authored_message"
        assert c.interaction.consent_message_id == msg1_id
        await db.commit()

        # 引用存在时必须归属一致（跨用户 / 跨会话都被拒，且不落行）。
        before = await _count(db, AgentInteraction)
        with pytest.raises(svc.InteractionNotFoundError):
            await svc.create_interaction(
                db, user_id="u1", kind=svc.KIND_WRITING_RULE_CONFIRM,
                original_text="x", session_id=s1, target_key="ref1", source_message_id=msg2_id,
            )
        with pytest.raises(svc.InteractionNotFoundError):
            await svc.create_interaction(
                db, user_id="u1", kind=svc.KIND_WRITING_RULE_CONFIRM,
                original_text="x", session_id=s1, target_key="ref2", source_run_id=run2_id,
            )
        with pytest.raises(svc.InteractionNotFoundError):
            await svc.create_interaction(
                db, user_id="u1", kind=svc.KIND_WRITING_RULE_CONFIRM,
                original_text="x", session_id=s1, target_key="ref3", consent_message_id=msg2_id,
            )
        with pytest.raises(ValueError):
            await svc.create_interaction(
                db, user_id="u1", kind=svc.KIND_WRITING_RULE_CONFIRM,
                original_text="x", session_id=s1, target_key="ref4", source_message_id=msg1b_id,
            )
        assert await _count(db, AgentInteraction) == before

        # u2 读不到 u1 的交互，也不能做任何状态迁移。
        assert await svc.get_interaction(db, iid, user_id="u2") is None
        assert await svc.get_interaction(db, iid) is not None
        assert await svc.list_interactions(db, user_id="u2") == []
        with pytest.raises(repo.SessionUnavailableError):
            await svc.create_interaction(
                db, user_id="u2", kind=svc.KIND_WRITING_RULE_CONFIRM,
                original_text="x", session_id=s1, novel_id="n1",
            )
        with pytest.raises(svc.InteractionNotFoundError):
            await svc.edit_interaction(db, iid, user_id="u2", final_text="hack")
        with pytest.raises(svc.InteractionNotFoundError):
            await svc.approve_interaction(db, iid, user_id="u2")
        with pytest.raises(svc.InteractionNotFoundError):
            await svc.deny_interaction(db, iid, user_id="u2")
        with pytest.raises(svc.InteractionNotFoundError):
            await svc.withdraw_interaction(db, iid, user_id="u2")
        with pytest.raises(svc.InteractionNotFoundError):
            await svc.expire_interaction(db, iid, user_id="u2")
        with pytest.raises(svc.InteractionNotFoundError):
            await svc.command_deny_interaction(
                db, command_id="u2-fresh-cmd", user_id="u2", interaction_id=iid, revision=1
            )
        assert (await svc.get_interaction(db, iid)).status == svc.STATUS_PENDING

        # u2 在自己会话里建交互只属于 u2，不出现在 u1 列表。
        u2_row = await svc.create_interaction(
            db, user_id="u2", kind=svc.KIND_WRITING_RULE_CONFIRM,
            original_text="u2 规则", session_id=s2, target_key="rule:iso",
            now=_t(3),
        )
        assert u2_row.interaction.user_id == "u2"
        assert await svc.count_pending_interactions(db, user_id="u1") == 1
        assert await svc.count_pending_interactions(db, user_id="u2") == 1
        await db.commit()

    async with factory() as db:
        # 同 target 但跨用户：u2 的新提案不会 supersede u1 的 pending。
        row = await svc.get_interaction(db, iid)
        assert row.status == svc.STATUS_PENDING


def test_cross_user_isolation_and_reference_ownership(tmp_path):
    _run(tmp_path, _isolation_scenario)
