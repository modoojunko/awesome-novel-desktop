"""c-agent-kb-memory 3.2a/3.3：软清空水位、分组边界、确认卡历史与 UTC。"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import models  # noqa: F401
from assistant import agent_interaction_service as interactions
from assistant import memory, profile
from assistant import memory_consent_service as consent
from db import Base
from models.agent_runtime import AgentInteraction
from models.assistant import BookAgentMemory, WriterProfile, WriterProfileEvent


def _run(tmp_path, scenario, name="kb_memory_clear.db"):
    async def _go():
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / name}")
        try:
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            factory = async_sessionmaker(engine, expire_on_commit=False)
            await scenario(factory)
        finally:
            await engine.dispose()

    asyncio.run(_go())


async def _add_decision(factory, novel_id, decision, reason=""):
    async with factory() as db:
        row = await memory.add_decision(
            novel_id, decision, reason, db=db
        )
        await db.commit()
        return row


async def _list_decisions(factory, novel_id, **kwargs):
    async with factory() as db:
        return await memory.list_decisions(novel_id, db=db, **kwargs)


async def _pending(factory, *, user_id="u1", novel_id="n-clear", kind="writing_rule_confirm"):
    async with factory() as db:
        created = await interactions.create_interaction(
            db, user_id=user_id, novel_id=novel_id, kind=kind,
            original_text="pending 原提案",
        )
        await db.commit()
        return created.interaction.id


def test_clear_writing_rules_only_group_soft_watermark_and_pending(tmp_path):
    async def scenario(factory):
        async with factory() as db:
            rule = await memory.upsert_memory(
                db, "n-clear", "RULE 要清除的写作规矩", kind="writing_rule"
            )
            note = await memory.upsert_memory(
                db, "n-clear", "NOTE 不清的笔记", kind="note"
            )
            decision = await memory.upsert_memory(
                db, "n-clear", "DECISION 不清的决定", kind="decision"
            )
            other = await memory.upsert_memory(
                db, "n-other", "RULE 别的书不动", kind="writing_rule"
            )
            db.add(WriterProfile(
                user_id="u1", sections_json='{"style":"画像不动"}',
                paused=False, updated_at="old-profile-time",
            ))
            await db.commit()
            rule_id, note_id, decision_id = rule.id, note.id, decision.id

        await _add_decision(factory, "n-clear", "项目决策不动", "理由也不动")
        before_decisions = await _list_decisions(factory, "n-clear")
        wr_pending = await _pending(factory, kind="writing_rule_confirm")
        prof_pending = await _pending(factory, kind="profile_proposal")
        other_pending = await _pending(
            factory, user_id="u2", novel_id="n-other", kind="writing_rule_confirm"
        )

        ts = datetime(2026, 3, 4, 5, 6, 7, 123456)
        async with factory() as db:
            result = await memory.clear_writing_rules(
                db, "n-clear", user_id="u1", now=ts
            )
        assert result["ok"] is True
        assert result["memory_group"] == "clear_writing_rules"
        assert result["kind"] == "writing_rule"
        assert result["cleared"] == 1
        assert result["cleared_ids"] == [rule_id]
        assert result["withdrawn"] == 1
        assert result["withdrawn_ids"] == [wr_pending]

        async with factory() as db:
            rule_after = await db.get(BookAgentMemory, rule_id)
            note_after = await db.get(BookAgentMemory, note_id)
            decision_after = await db.get(BookAgentMemory, decision_id)
            assert rule_after.cleared_at == ts
            # 只动 writing_rule；note/decision 记忆原样
            assert note_after.cleared_at is None and note_after.content == "NOTE 不清的笔记"
            assert decision_after.cleared_at is None
            assert (await db.get(BookAgentMemory, other.id)).cleared_at is None
            # 画像行一字未动
            prof = await db.get(WriterProfile, "u1")
            assert prof.sections_json == '{"style":"画像不动"}'
            assert prof.updated_at == "old-profile-time"
            # 该范围 pending 转 withdrawn；其它 kind/别的书 pending 不动
            wr = await db.get(AgentInteraction, wr_pending)
            assert wr.status == "withdrawn" and wr.decided_by == "u1"
            assert wr.decided_at == ts
            assert (await db.get(AgentInteraction, prof_pending)).status == "pending"
            assert (await db.get(AgentInteraction, other_pending)).status == "pending"
            # 清空后：writing_rule 不进正文/对话，note/decision 仍只进对话
            assert await memory.load_writing_rules_section(db, "n-clear") == ""
            assistant = await memory.load_book_memory_section(db, "n-clear")
            assert "RULE 要清除的写作规矩" not in assistant
            assert "NOTE 不清的笔记" in assistant
            assert "DECISION 不清的决定" in assistant
        assert [
            d.id for d in await _list_decisions(factory, "n-clear")
        ] == [d.id for d in before_decisions]

        # 重复清空幂等：不再写 cleared_at/事件/撤回
        async with factory() as db:
            again = await memory.clear_writing_rules(
                db, "n-clear", user_id="u1", now=datetime(2026, 3, 5)
            )
        assert again["cleared"] == 0 and again["withdrawn"] == 0
        async with factory() as db:
            assert (await db.get(BookAgentMemory, rule_id)).cleared_at == ts
            assert (await db.get(AgentInteraction, wr_pending)).decided_at == ts

        # 旧行不复活：拿 cleared 的 id 再写仍不带 cleared_at；新写才生效
        async with factory() as db:
            await memory.upsert_memory(
                db, "n-clear", "旧 id 的新内容", memory_id=rule_id,
                kind="writing_rule",
            )
            assert await memory.load_writing_rules_section(db, "n-clear") == ""
            new_rule = await memory.upsert_memory(
                db, "n-clear", "再次明确确认的新规矩", kind="writing_rule"
            )
            assert "再次明确确认的新规矩" in await memory.load_writing_rules_section(
                db, "n-clear"
            )
            assert new_rule.id != rule_id
        assert await _list_decisions(factory, "n-clear") == before_decisions

    _run(tmp_path, scenario)


def test_clear_notes_only_note_and_never_bulk_decisions(tmp_path):
    async def scenario(factory):
        async with factory() as db:
            rule = await memory.upsert_memory(
                db, "n-clear", "RULE 不动", kind="writing_rule"
            )
            note = await memory.upsert_memory(
                db, "n-clear", "NOTE 要清", kind="note"
            )
            decision = await memory.upsert_memory(
                db, "n-clear", "DECISION 不动", kind="decision"
            )
            await db.commit()
            note_id = note.id
        await _add_decision(factory, "n-clear", "决策档案不动")
        before = await _list_decisions(factory, "n-clear")
        wr_pending = await _pending(factory, kind="writing_rule_confirm")
        prof_pending = await _pending(factory, kind="profile_proposal")

        async with factory() as db:
            result = await memory.clear_notes(
                db, "n-clear", user_id="u1", now=datetime(2026, 4, 1)
            )
            assert result["memory_group"] == "clear_notes"
            assert result["cleared"] == 1 and result["withdrawn"] == 0
            assert await db.get(BookAgentMemory, note_id) is not None
            n = await db.get(BookAgentMemory, note_id)
            assert n.cleared_at == datetime(2026, 4, 1)
            assert (await db.get(BookAgentMemory, rule.id)).cleared_at is None
            assert (await db.get(BookAgentMemory, decision.id)).cleared_at is None
            # clear_notes 不撤任何 pending，也不动写作规矩/画像待确认卡
            assert (await db.get(AgentInteraction, wr_pending)).status == "pending"
            assert (await db.get(AgentInteraction, prof_pending)).status == "pending"
            assert "NOTE 要清" not in await memory.load_book_memory_section(
                db, "n-clear"
            )
            assert "RULE 不动" in await memory.load_writing_rules_section(
                db, "n-clear"
            )
        assert await _list_decisions(factory, "n-clear") == before

        # 明确没有批量清决策/all 的入口（未知 group 拒绝）
        async with factory() as db:
            for bad in ("clear_decisions", "clear_all", "decision", ""):
                try:
                    await memory.clear_memory_group(db, "n-clear", bad)
                except ValueError:
                    pass
                else:  # pragma: no cover
                    raise AssertionError(f"不允许的 group 被接受: {bad!r}")
            await db.rollback()
            assert (await db.get(BookAgentMemory, decision.id)).cleared_at is None
            assert await _list_decisions(factory, "n-clear") == before

    _run(tmp_path, scenario, name="kb_memory_clear_notes.db")


def test_approved_interaction_history_survives_clear_and_disable(tmp_path):
    async def scenario(factory):
        async with factory() as db:
            created = await consent.create_writing_rule_confirmation(
                db, user_id="u1", novel_id="n-clear", content="已确认写作规矩"
            )
            await db.commit()
            iid = created.id
            result = await interactions.approve_interaction(
                db, iid, user_id="u1", final_text="最终确认写作规矩"
            )
            await db.commit()
            assert result.status == "approved"
            before = await db.get(AgentInteraction, iid)
            snapshot = (
                before.status, before.revision, before.decided_at,
                before.decided_by, before.payload_json, before.superseded_by_id,
            )
            row = (await db.scalars(select(BookAgentMemory))).one()
            assert row.source_interaction_id == iid
            rule_id = row.id

        async with factory() as db:
            await memory.clear_writing_rules(db, "n-clear", user_id="u1")
            # 已停用/清空不反写 approved 卡片历史
            await memory.set_memory_disabled(db, "n-clear", rule_id, disabled=True)
            after = await db.get(AgentInteraction, iid)
            assert (
                after.status, after.revision, after.decided_at,
                after.decided_by, after.payload_json, after.superseded_by_id,
            ) == snapshot
            row = await db.get(BookAgentMemory, rule_id)
            assert row is not None and row.cleared_at is not None
            assert row.disabled_at is not None

    _run(tmp_path, scenario, name="kb_memory_clear_card_history.db")


def test_profile_clear_watermark_and_summary_excludes_pre_clear_events(tmp_path):
    async def scenario(factory):
        uid = "u-clear-profile"
        async with factory() as db:
            await profile.update_sections(
                db, user_id=uid, updates={"style": ["旧画像"]}, novel_id="n1"
            )
            # 20 条旧事件（清空前）埋一个标记，清空后的总结不能看到它
            for i in range(profile.SUMMARY_EVERY_EVENTS):
                await profile.record_event(
                    db, user_id=uid, novel_id="n1", kind="adopted",
                    payload={"marker": "OLD_EVENT_MARKER", "i": i},
                )
            await db.commit()
            await db.execute(
                WriterProfileEvent.__table__.update()
                .where(WriterProfileEvent.user_id == uid)
                .values(created_at="2020-01-01 00:00:00.000000")
            )
            await db.commit()
            # 非画像 pending（writing_rule_confirm）不得被画像清空撤掉
            wr = await interactions.create_interaction(
                db, user_id=uid, novel_id="n1", kind="writing_rule_confirm",
                original_text="写作规矩不受画像清空影响",
            )
            prof = await interactions.create_interaction(
                db, user_id=uid, novel_id="n1", kind="profile_proposal",
                original_text="画像提案", final_text="画像提案",
            )
            await db.commit()
            wr_id, prof_id = wr.interaction.id, prof.interaction.id
            # 书级记忆也不受画像清空影响
            mem_rule = await memory.upsert_memory(
                db, "n1", "RULE 画像清空不动", kind="writing_rule"
            )
            mem_rule_id = mem_rule.id

            await profile.clear_profile(
                db, uid, now=datetime(2026, 6, 1, 0, 0, 0)
            )
            await db.commit()
            prow = await db.get(WriterProfile, uid)
            assert prow is not None and prow.sections_json == "{}"
            assert prow.cleared_at == datetime(2026, 6, 1, 0, 0, 0)
            assert json.loads(prow.sections_json) == {}
            assert (await db.get(AgentInteraction, prof_id)).status == "withdrawn"
            assert (await db.get(AgentInteraction, wr_id)).status == "pending"
            assert (await db.get(BookAgentMemory, mem_rule_id)).cleared_at is None
            # 旧事件仍留审计
            old_event = (await db.scalars(
                select(WriterProfileEvent).where(
                    WriterProfileEvent.user_id == uid,
                    WriterProfileEvent.payload_json.contains("OLD_EVENT_MARKER"),
                ).limit(1)
            )).first()
            assert old_event is not None

            # 清空后没有新事件：旧事件再多也不能触发总结（不复活）
            calls: list[tuple[str, str]] = []

            async def no_call(system, user_text):
                calls.append((system, user_text))
                return "{}"

            r0 = await profile.maybe_summarize(
                db, user_id=uid, novel_id="n1", complete_fn=no_call
            )
            assert r0["skipped"] == "below_threshold"
            assert calls == []

        # 清空后新事件（含采纳/拒绝/修改）才可作总结数据源
        async with factory() as db:
            for i, kind in enumerate(
                ["adopted", "rejected", "revised"] * 7
            ):
                await profile.record_event(
                    db, user_id=uid, novel_id="n1", kind=kind,
                    payload={"marker": "NEW_EVENT_MARKER", "i": i},
                )
            digest_seen: dict[str, str] = {}

            async def complete(system, user_text):
                digest_seen["user"] = user_text
                return json.dumps({"freeform": "新画像：采纳/拒绝/修改都有"})

            r1 = await profile.maybe_summarize(
                db, user_id=uid, novel_id="n1", complete_fn=complete
            )
            assert r1.get("ok") is True
            assert "NEW_EVENT_MARKER" in digest_seen["user"]
            assert "OLD_EVENT_MARKER" not in digest_seen["user"]
            assert "adopted" in digest_seen["user"]
            assert "rejected" in digest_seen["user"]
            assert "revised" in digest_seen["user"]
            sections = await profile.load_sections(db, uid)
            assert "新画像" in sections.get("freeform", "")
            assert "旧画像" not in json.dumps(sections, ensure_ascii=False)

            r2 = await profile.maybe_summarize(
                db, user_id=uid, novel_id="n1", complete_fn=complete
            )
            assert r2["skipped"] == "below_threshold"

    _run(tmp_path, scenario, name="kb_memory_profile_clear.db")


def test_memory_profile_timestamps_are_utc_naive():
    now_utc = datetime.now(UTC).replace(tzinfo=None)
    for fn in (memory._now, profile._now):
        parsed = datetime.strptime(fn(), "%Y-%m-%d %H:%M:%S.%f")
        assert abs((parsed - now_utc).total_seconds()) < 60, (fn, parsed, now_utc)
    # aware 输入转成 naive UTC（UTC+8 的 00:00 = 前一日 16:00 UTC）
    aware = datetime(2026, 1, 2, 0, 0, tzinfo=timezone(timedelta(hours=8)))
    assert memory._now(aware) == "2026-01-01 16:00:00.000000"
    assert memory._utc_naive(aware) == datetime(2026, 1, 1, 16, 0)


def test_manual_clear_endpoint_only_exposes_two_groups(tmp_path):
    from fastapi import HTTPException

    from assistant.router import clear_book_memory_group
    from models.project import Novel

    class _Req:
        def __init__(self, body):
            self.body = body

        async def json(self):
            return self.body

    async def scenario(factory):
        async with factory() as db:
            db.add(Novel(
                id="n-api", user_id="u-api", name="清空接口书",
                slug="clear-api-book", root_path="/tmp/clear-api-book",
            ))
            await db.commit()
            await memory.upsert_memory(
                db, "n-api", "API RULE", kind="writing_rule"
            )
            await memory.upsert_memory(db, "n-api", "API NOTE", kind="note")
            out = await clear_book_memory_group(
                project_id="n-api", request=_Req({"group": "clear_writing_rules"}),
                user={"id": "u-api"}, db=db,
            )
            assert out["cleared"] == 1 and out["memory_group"] == "clear_writing_rules"
            assert await memory.load_writing_rules_section(db, "n-api") == ""
            assert "API NOTE" in await memory.load_book_memory_section(db, "n-api")
            for bad in ("clear_all", "clear_decisions"):
                try:
                    await clear_book_memory_group(
                        project_id="n-api", request=_Req({"group": bad}),
                        user={"id": "u-api"}, db=db,
                    )
                except HTTPException as exc:
                    assert exc.status_code == 422
                else:  # pragma: no cover
                    raise AssertionError(f"bad group accepted: {bad}")

    _run(tmp_path, scenario, name="kb_memory_clear_api.db")


def test_memory_profile_utc_timestamps_stable_under_tz_switch():
    import os
    import time

    prev = os.environ.get("TZ")
    try:
        for tz in ("Asia/Shanghai", "America/New_York"):
            os.environ["TZ"] = tz
            time.tzset()
            for fn in (memory._now, profile._now):
                parsed = datetime.strptime(fn(), "%Y-%m-%d %H:%M:%S.%f")
                assert abs(
                    (parsed - datetime.now(UTC).replace(tzinfo=None)).total_seconds()
                ) < 60, (tz, fn, parsed)
    finally:
        if prev is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = prev
        time.tzset()
