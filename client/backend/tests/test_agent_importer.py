"""c-agent-runtime-sqlite 3.1：旧助手 JSONL / legacy DB importer 测试。

全部用临时目录 + 临时 SQLite 文件；源 JSONL 与旧库始终只读（测试断言字节未变）。
不依赖全局 DATA_ROOT / DATABASE_URL，也不改旧 session_store 行为。
"""

import asyncio
import hashlib
import json
import os
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import create_engine, event, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import models  # noqa: F401 —— 注册 Base.metadata 全部表
from assistant import agent_importer as imp
from assistant.agent_importer import (
    ARTIFACT_KIND_PLAN,
    ARTIFACT_KIND_TRACE,
    ARTIFACT_STATUS_ADOPTED,
    ARTIFACT_STATUS_READ_ONLY,
    ORIGIN_LEGACY,
)
from db import Base
from models.agent_runtime import (
    AgentApproval,
    AgentArtifact,
    AgentAttempt,
    AgentBookGrant,
    AgentCompaction,
    AgentMessage,
    AgentMigrationPending,
    AgentRun,
    AgentSession,
    AgentThread,
    AgentWriteEffect,
)
from models.assistant import AssistantMessage, AssistantSession, BookDecision
from models.project import Novel

# ── 测试基座 ─────────────────────────────────────────────────────────


def _new_engine(path: Path):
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


def _run(tmp_path: Path, scenario):
    target = tmp_path / "target.db"

    async def _go():
        engine = _new_engine(target)
        try:
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            factory = async_sessionmaker(engine, expire_on_commit=False)
            await scenario(factory)
        finally:
            await engine.dispose()

    asyncio.run(_go())


async def _import(
    factory, *, user_id="u1", sessions_root, decisions_root, legacy_db_path=None, **kw
):
    async with factory() as db:
        report = await imp.import_legacy_assistant_data(
            db,
            user_id=user_id,
            sessions_root=sessions_root,
            decisions_root=decisions_root,
            legacy_db_path=legacy_db_path,
            **kw,
        )
        await db.commit()
    return report


async def _seed_novel(factory, novel_id="n1", user_id="u1"):
    async with factory() as db:
        db.add(
            Novel(
                id=novel_id,
                user_id=user_id,
                name=novel_id,
                slug=novel_id,
                root_path=f"projects/{novel_id}",
            )
        )
        await db.commit()


async def _rows(factory, model):
    async with factory() as db:
        return list((await db.scalars(select(model))).all())


async def _count(factory, model):
    async with factory() as db:
        return int(await db.scalar(select(func.count()).select_from(model)) or 0)


def _utc(value: str) -> datetime:
    return datetime.fromisoformat(value)


# ── 旧源夹具（不改旧 session_store） ────────────────────────────────


def _msg(
    mid: str,
    seq: int,
    *,
    role: str = "user",
    content: str = "",
    created_at: str = "2026-01-01 10:00:00",
    payload: dict | None = None,
    card_kind: str = "",
    status: str = "done",
    run_id: str = "",
):
    return {
        "id": mid,
        "seq": seq,
        "role": role,
        "page": "工作台 · 章节",
        "content": content,
        "payload": payload or {},
        "card_kind": card_kind,
        "status": status,
        "run_id": run_id,
        "tokens_in": 0,
        "tokens_out": 0,
        "created_at": created_at,
    }


def _write_session(
    root: Path,
    *,
    session_id: str,
    novel_id: str = "n1",
    user_id: str = "u1",
    thread_key: str = "tab",
    created_at: str = "2026-01-01 10:00:00",
    updated_at: str | None = None,
    grants: dict | None = None,
    compaction: dict | None = None,
    messages: list[dict] | None = None,
    page_cursor: str = "",
    filename: str | None = None,
    mtime: float | None = None,
) -> Path:
    folder = root / novel_id
    folder.mkdir(parents=True, exist_ok=True)
    if filename is None:
        date = created_at[:10].replace("-", "")
        enc_thread = (thread_key or "").replace(":", "-") or "root"
        filename = f"{date}__{enc_thread}__{session_id}.jsonl"
    path = folder / filename
    meta = {
        "type": "meta",
        "id": session_id,
        "user_id": user_id,
        "novel_id": novel_id,
        "thread_key": thread_key,
        "page_cursor": page_cursor,
        "grants": grants or {},
        "compaction": compaction or {},
        "created_at": created_at,
        "updated_at": updated_at or created_at,
    }
    lines = [json.dumps(meta, ensure_ascii=False)]
    for m in messages or []:
        row = {"type": "msg", "session_id": session_id, "novel_id": novel_id}
        row.update(m)
        lines.append(json.dumps(row, ensure_ascii=False))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    if mtime is not None:
        os.utime(path, (mtime, mtime))
    return path


def _write_decisions(root: Path, novel_id: str, rows: list[dict]) -> Path:
    folder = root
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{novel_id}.jsonl"
    path.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n",
        encoding="utf-8",
    )
    return path


def _legacy_session(
    sid: str,
    *,
    novel_id: str = "n1",
    user_id: str = "u1",
    thread_key: str = "tab",
    created_at: str = "2026-01-01 10:00:00",
    updated_at: str | None = None,
    grants: dict | None = None,
    compaction: dict | None = None,
    page_cursor: str = "",
):
    return {
        "id": sid,
        "user_id": user_id,
        "novel_id": novel_id,
        "thread_key": thread_key,
        "page_cursor": page_cursor,
        "grants_json": json.dumps(grants or {}, ensure_ascii=False),
        "compaction_json": json.dumps(compaction or {}, ensure_ascii=False),
        "created_at": created_at,
        "updated_at": updated_at or created_at,
    }


def _legacy_msg(
    mid: str,
    session_id: str,
    seq: int,
    *,
    novel_id: str = "n1",
    role: str = "user",
    content: str = "",
    created_at: str = "2026-01-01 10:00:00",
    payload: dict | None = None,
    card_kind: str = "",
    status: str = "done",
    run_id: str = "",
):
    return {
        "id": mid,
        "session_id": session_id,
        "novel_id": novel_id,
        "seq": seq,
        "role": role,
        "page": "",
        "content": content,
        "payload_json": json.dumps(payload or {}, ensure_ascii=False),
        "card_kind": card_kind,
        "status": status,
        "run_id": run_id,
        "tokens_in": 0,
        "tokens_out": 0,
        "created_at": created_at,
    }


def _make_legacy_db(path: Path, *, sessions=(), messages=(), decisions=()):
    engine = create_engine(f"sqlite:///{path}")
    Base.metadata.create_all(
        engine,
        tables=[
            AssistantSession.__table__,
            AssistantMessage.__table__,
            BookDecision.__table__,
        ],
    )
    with engine.begin() as conn:
        if sessions:
            conn.execute(AssistantSession.__table__.insert(), list(sessions))
        if messages:
            conn.execute(AssistantMessage.__table__.insert(), list(messages))
        if decisions:
            conn.execute(BookDecision.__table__.insert(), list(decisions))
    engine.dispose()
    return path


def _roots(tmp_path: Path):
    return tmp_path / "sessions", tmp_path / "decisions"


# ── 仅 JSONL / 全部历史 / current 选择 ───────────────────────────────


def test_jsonl_only_history_current_selection_and_grants(tmp_path):
    sessions_root, decisions_root = _roots(tmp_path)

    async def scenario(factory):
        await _seed_novel(factory)
        # A: created 最早，但最新消息最晚 → 按「created_at / 最新消息」选当前。
        _write_session(
            sessions_root,
            session_id="s-active",
            created_at="2026-01-01 10:00:00",
            grants={"tier": "confirm_each"},
            messages=[
                _msg("a1", 1, content="问", created_at="2026-01-01 10:00:01"),
                _msg(
                    "a2",
                    2,
                    role="assistant",
                    content="答",
                    created_at="2026-01-03 08:00:00",
                ),
            ],
            mtime=1_700_000_000,
        )
        # B: created 更新但消息较旧；文件 mtime 故意设成最新——current 不按 mtime。
        _write_session(
            sessions_root,
            session_id="s-created-newer",
            created_at="2026-01-02 09:00:00",
            grants={"tier": "allow_all"},
            messages=[
                _msg("b1", 1, content="旧消息", created_at="2026-01-02 09:01:00")
            ],
            mtime=1_800_000_000,
        )
        _write_session(
            sessions_root,
            session_id="s-oldest",
            created_at="2025-12-30 09:00:00",
            grants={"tier": "allow_all"},
            messages=[_msg("c1", 1, content="最旧", created_at="2025-12-30 09:00:01")],
            mtime=1_600_000_000,
        )

        report = await _import(
            factory,
            sessions_root=sessions_root,
            decisions_root=decisions_root,
        )

        assert report.source_markers == ["jsonl"]
        assert report.source_counts["jsonl_sessions"] == 3
        assert report.source_counts["jsonl_messages"] == 4
        assert report.imported["threads"] == 1
        assert report.imported["sessions"] == 3
        assert report.imported["messages"] == 4
        assert report.deduped == {
            "sessions": 0,
            "messages": 0,
            "decisions": 0,
            "approvals": 0,
        }
        assert report.pending == [] and report.unfinished == [] and report.errors == []
        assert report.outcome_hint == "succeeded"
        assert len(report.source_fingerprint) == 64
        assert report.by_novel["n1"]["imported"]["sessions"] == 3

        threads = await _rows(factory, AgentThread)
        assert len(threads) == 1
        assert threads[0].current_session_id == "s-active"
        # current 按最新消息（A 的消息 1/3 晚于 B 的 created 1/2）胜出，不是 mtime。
        sessions = {s.id: s for s in await _rows(factory, AgentSession)}
        assert set(sessions) == {"s-active", "s-created-newer", "s-oldest"}
        assert sessions["s-active"].archived_at is None
        assert sessions["s-created-newer"].archived_at is not None
        assert sessions["s-oldest"].archived_at is not None
        assert sessions["s-active"].created_at == _utc("2026-01-01 10:00:00")

        msgs = await _rows(factory, AgentMessage)
        by_session = {}
        for m in msgs:
            by_session.setdefault(m.session_id, []).append(m)
        assert sorted(m.seq for m in by_session["s-active"]) == [1, 2]
        assert sorted(m.seq for m in by_session["s-created-newer"]) == [1]
        assert len(by_session) == 3

        grants = await _rows(factory, AgentBookGrant)
        assert len(grants) == 1
        assert grants[0].tier == "confirm_each"  # 任一 confirm_each 即最严格
        assert report.grants[0]["mapped_tier"] == "confirm_each"
        assert report.grants[0]["legacy_tiers"] == ["allow_all", "confirm_each"]
        assert report.grants[0]["sources"] == ["jsonl"]

    _run(tmp_path, scenario)


def test_grants_all_allow_maps_to_allow_book_and_existing_kept(tmp_path):
    sessions_root, decisions_root = _roots(tmp_path)

    async def scenario(factory):
        await _seed_novel(factory, "n2")
        await _seed_novel(factory, "n3")
        _write_session(
            sessions_root,
            session_id="g2",
            novel_id="n2",
            grants={"tier": "allow_all"},
            messages=[_msg("g2m", 1, content="x")],
        )
        _write_session(
            sessions_root,
            session_id="g3",
            novel_id="n3",
            grants={"tier": "allow_all"},
            messages=[_msg("g3m", 1, content="x")],
        )
        # 新库已有明确书级授权：importer 不得覆盖/扩大。
        async with factory() as db:
            db.add(AgentBookGrant(user_id="u1", novel_id="n3", tier="confirm_each"))
            await db.commit()

        report = await _import(
            factory,
            sessions_root=sessions_root,
            decisions_root=decisions_root,
        )
        grants = {g.novel_id: g.tier for g in await _rows(factory, AgentBookGrant)}
        assert grants == {"n2": "allow_book", "n3": "confirm_each"}
        actions = {g["novel_id"]: g["action"] for g in report.grants}
        assert actions == {"n2": "created", "n3": "existing_kept"}
        assert report.imported["book_grants"] == 1
        assert report.skipped["book_grants"] == 1

    _run(tmp_path, scenario)


# ── 仅 legacy DB / streaming 收口 / 决策 ─────────────────────────────


def test_legacy_db_only_streaming_closed_and_decisions(tmp_path):
    sessions_root, decisions_root = _roots(tmp_path)

    async def scenario(factory):
        await _seed_novel(factory)
        legacy = _make_legacy_db(
            tmp_path / "legacy.db",
            sessions=[
                _legacy_session(
                    "ls1",
                    created_at="2026-02-01 09:00:00",
                    grants={"tier": "allow_book"},
                    compaction={"boundary_index": 7, "summary_text": "旧摘要"},
                )
            ],
            messages=[
                _legacy_msg(
                    "lm1", "ls1", 1, content="问", created_at="2026-02-01 09:00:01"
                ),
                _legacy_msg(
                    "lm2",
                    "ls1",
                    2,
                    role="assistant",
                    content="半截回答",
                    status="streaming",
                    created_at="2026-02-01 09:00:02",
                ),
            ],
            decisions=[
                {
                    "id": "d1",
                    "novel_id": "n1",
                    "decision": "用第一人称",
                    "reason": "更有代入感",
                    "created_at": "2026-02-01 09:00:03",
                }
            ],
        )
        before = legacy.read_bytes()

        report = await _import(
            factory,
            sessions_root=sessions_root,
            decisions_root=decisions_root,
            legacy_db_path=legacy,
        )
        assert legacy.read_bytes() == before
        assert report.source_markers == ["legacy_db"]
        assert report.source_counts["legacy_db_sessions"] == 1
        assert report.source_counts["legacy_db_messages"] == 2
        assert report.source_counts["legacy_db_decisions"] == 1
        assert report.imported["sessions"] == 1
        assert report.imported["messages"] == 2
        assert report.imported["decisions"] == 1
        assert report.streaming_closed == 1
        assert report.pending == [] and report.unfinished == [] and report.errors == []

        session = (await _rows(factory, AgentSession))[0]
        assert session.id == "ls1"
        msgs = {m.id: m for m in await _rows(factory, AgentMessage)}
        assert msgs["lm1"].status == "done"
        assert msgs["lm2"].status == "interrupted"
        assert msgs["lm2"].content == "半截回答"  # 保留半截内容
        assert sum(1 for m in msgs.values() if m.status == "streaming") == 0
        assert await _count(factory, AgentRun) == 0
        assert await _count(factory, AgentAttempt) == 0
        # 旧 compaction：摘要留档，旧边界丢弃。
        comps = await _rows(factory, AgentCompaction)
        assert len(comps) == 1
        assert comps[0].covered_through_seq == 0
        assert comps[0].summary_text == "旧摘要"
        decisions = await _rows(factory, BookDecision)
        assert len(decisions) == 1
        assert decisions[0].id == "d1" and decisions[0].decision == "用第一人称"
        assert (await _rows(factory, AgentBookGrant))[0].tier == "allow_book"

    _run(tmp_path, scenario)


# ── 双源并存 / 去重优先级 ────────────────────────────────────────────


def test_jsonl_and_legacy_db_coexist_jsonl_wins_db_fills_gaps(tmp_path):
    sessions_root, decisions_root = _roots(tmp_path)

    async def scenario(factory):
        await _seed_novel(factory)
        _write_session(
            sessions_root,
            session_id="s-dup",
            created_at="2026-01-01 10:00:00",
            grants={"tier": "allow_all"},
            messages=[
                _msg(
                    "dup-msg", 1, content="JSONL 优先", created_at="2026-01-01 10:00:01"
                ),
                _msg(
                    "jsonl-only",
                    2,
                    content="只 JSONL",
                    created_at="2026-01-01 10:00:02",
                ),
            ],
        )
        _make_legacy_db(
            tmp_path / "legacy.db",
            sessions=[
                _legacy_session(
                    "s-dup",
                    created_at="2020-01-01 00:00:00",
                    grants={"tier": "confirm_each"},
                )
            ],
            messages=[
                _legacy_msg("dup-msg", "s-dup", 1, content="DB 旧值"),
                _legacy_msg(
                    "db-only",
                    "s-dup",
                    3,
                    content="只 DB",
                    created_at="2026-01-01 10:00:03",
                ),
            ],
            decisions=[
                {
                    "id": "d-dup",
                    "novel_id": "n1",
                    "decision": "DB 决策",
                    "reason": "",
                    "created_at": "2026-01-01",
                    "disabled_at": None,
                },
                {
                    "id": "d-db",
                    "novel_id": "n1",
                    "decision": "只 DB 决策",
                    "reason": "",
                    "created_at": "2026-01-02",
                    "disabled_at": datetime(2026, 3, 4, 5, 6, 7),
                },
            ],
        )
        _write_decisions(
            decisions_root,
            "n1",
            [
                {
                    "id": "d-dup",
                    "novel_id": "n1",
                    "decision": "JSONL 决策",
                    "reason": "",
                    "created_at": "2026-01-01",
                },
                {
                    "id": "d-jsonl",
                    "novel_id": "n1",
                    "decision": "只 JSONL 决策",
                    "reason": "",
                    "created_at": "2026-01-02",
                    "disabled_at": "2026-03-05 06:07:08.0",
                },
            ],
        )

        report = await _import(
            factory,
            sessions_root=sessions_root,
            decisions_root=decisions_root,
            legacy_db_path=tmp_path / "legacy.db",
        )
        assert sorted(report.source_markers) == ["jsonl", "legacy_db"]
        assert report.imported["sessions"] == 1
        assert report.imported["messages"] == 3
        assert report.imported["decisions"] == 3
        assert report.deduped["sessions"] == 1
        assert report.deduped["messages"] == 1
        assert report.deduped["decisions"] == 1

        sessions = await _rows(factory, AgentSession)
        assert len(sessions) == 1
        # JSONL meta 优先（created_at 取 JSONL；grants 也取 JSONL 的 allow_all → allow_book）
        assert sessions[0].created_at == _utc("2026-01-01 10:00:00")
        assert (await _rows(factory, AgentBookGrant))[0].tier == "allow_book"
        msgs = {m.id: m for m in await _rows(factory, AgentMessage)}
        assert set(msgs) == {"dup-msg", "jsonl-only", "db-only"}
        assert msgs["dup-msg"].content == "JSONL 优先"
        decisions = {d.id: d for d in await _rows(factory, BookDecision)}
        assert set(decisions) == {"d-dup", "d-db", "d-jsonl"}
        assert decisions["d-dup"].decision == "JSONL 决策"
        assert decisions["d-dup"].disabled_at is None
        assert decisions["d-db"].disabled_at is not None
        assert decisions["d-jsonl"].disabled_at is not None
        assert report.by_novel["n1"]["imported"]["decisions"] == 3

    _run(tmp_path, scenario)


# ── 超长 meta / compaction 边界 ─────────────────────────────────────


def test_full_meta_over_2kb_compaction_boundary_discarded(tmp_path):
    sessions_root, decisions_root = _roots(tmp_path)

    async def scenario(factory):
        await _seed_novel(factory)
        long_summary = "旧摘要" + (
            "很长" * 3000
        )  # > 2KB，且旧 session_store 2KB 读不到
        compaction = {
            "boundary_index": 99,
            "summary_text": long_summary,
            "working_state": "旧工作状态",
            "user_messages": ["旧问题"],
            "created_at": 1_700_000_100.0,
            "model_used": "legacy-model",
        }
        path = _write_session(
            sessions_root,
            session_id="s-long-meta",
            created_at="2026-01-01 10:00:00",
            compaction=compaction,
            messages=[
                _msg("m1", 1, content="第一条", created_at="2026-01-01 10:00:01"),
                _msg(
                    "m2",
                    2,
                    role="assistant",
                    content="第二条",
                    created_at="2026-01-01 10:00:02",
                ),
                _msg(
                    "m3", 3, content="边界之后仍保留", created_at="2026-01-01 10:00:03"
                ),
            ],
        )
        assert len(path.read_text(encoding="utf-8").splitlines()[0]) > 4096

        report = await _import(
            factory,
            sessions_root=sessions_root,
            decisions_root=decisions_root,
        )
        assert report.imported["sessions"] == 1
        assert report.imported["messages"] == 3
        assert report.imported["compactions"] == 1
        msgs = await _rows(factory, AgentMessage)
        assert len(msgs) == 3  # 旧 boundary 99 不丢任何消息
        comps = await _rows(factory, AgentCompaction)
        assert len(comps) == 1
        assert comps[0].covered_through_seq == 0  # 旧边界丢弃
        assert comps[0].summary_text == long_summary
        assert comps[0].working_state == "旧工作状态"
        assert comps[0].model == "legacy-model"
        assert comps[0].created_at == datetime.fromtimestamp(
            1_700_000_100.0, UTC
        ).replace(tzinfo=None)
        assert comps[0].id != "s-long-meta"

    _run(tmp_path, scenario)


# ── streaming 收口（JSONL）──────────────────────────────────────────


def test_jsonl_streaming_statuses_closed_without_runs(tmp_path):
    sessions_root, decisions_root = _roots(tmp_path)

    async def scenario(factory):
        await _seed_novel(factory)
        _write_session(
            sessions_root,
            session_id="s-stream",
            messages=[
                _msg("st1", 1, content="", status="streaming"),
                _msg("st2", 2, role="assistant", content="有一点", status="running"),
                _msg("st3", 3, role="assistant", content="正常", status="done"),
                _msg("st4", 4, status="error"),
                _msg("st5", 5, card_kind="text", status="adopted"),
            ],
        )
        report = await _import(
            factory,
            sessions_root=sessions_root,
            decisions_root=decisions_root,
        )
        assert report.streaming_closed == 2
        msgs = {m.id: m for m in await _rows(factory, AgentMessage)}
        assert msgs["st1"].status == "interrupted"
        assert msgs["st1"].content  # 空 content 有占位，不丢气泡
        assert msgs["st2"].status == "interrupted"
        assert msgs["st2"].content == "有一点"
        assert msgs["st3"].status == "done"
        assert msgs["st4"].status == "error"
        assert msgs["st5"].status == "adopted"  # 原值保留；adopted 由 artifact 承接
        assert await _count(factory, AgentRun) == 0
        assert await _count(factory, AgentAttempt) == 0

    _run(tmp_path, scenario)


# ── 旧 gate 映射 / 去重 / 已决 / 归属缺失 ─────────────────────────────


def _gate_payload(
    gate_id="gate-1", *, tool="write_chapter_fields", args=None, human=False
):
    return {
        "authorization_card": {
            "gateId": gate_id,
            "preview": {
                "tool": tool,
                "args": args or {"chapter_ref": "vol-1-ch-1"},
                "summary": "改章纲",
            },
            "humanOnly": human,
            "reason": "默认档每写必确认",
        }
    }


def test_old_gate_maps_to_readonly_approvals_and_dedupes_shapes(tmp_path):
    sessions_root, decisions_root = _roots(tmp_path)

    async def scenario(factory):
        await _seed_novel(factory)
        preview = {
            "tool": "write_chapter_fields",
            "args": {"chapter_ref": "vol-1-ch-1", "fields": {"title": "新标题"}},
            "summary": "改章纲",
        }
        _write_session(
            sessions_root,
            session_id="s-gates",
            thread_key="chapter:ch:1",
            created_at="2026-01-10 10:00:00",
            messages=[
                # canonical pending gate
                _msg(
                    "gate-pending-msg",
                    1,
                    role="event",
                    payload={
                        "authorization_card": {
                            "gateId": "gate-pending",
                            "preview": preview,
                            "humanOnly": True,
                            "reason": "默认档每写必确认",
                        }
                    },
                    card_kind="gate",
                    created_at="2026-01-10 10:00:01",
                ),
                # 同一 gate 的旧审计行（旧 pending_gate 形状，streaming）→ 不重复建行
                _msg(
                    "gate-pending-audit",
                    2,
                    role="event",
                    payload={
                        "pending_gate": {
                            "gate_id": "gate-pending",
                            "tool": "write_chapter_fields",
                            "preview": preview,
                            "human_only": True,
                        }
                    },
                    status="streaming",
                    created_at="2026-01-10 10:00:00",
                ),
                # 已批 gate
                _msg(
                    "gate-approved-msg",
                    3,
                    role="event",
                    card_kind="gate",
                    payload={
                        "authorization_card": {
                            "gateId": "gate-approved",
                            "preview": preview,
                            "humanOnly": False,
                            "reason": "默认档",
                            "status": "approved",
                            "decidedAt": "2026-01-10 11:00:00",
                            "decidedBy": "u1",
                        }
                    },
                    created_at="2026-01-10 10:30:00",
                ),
                # 旧前端形状：assistant + card_kind gate + pending_gate，消息 status=denied
                _msg(
                    "gate-denied-msg",
                    4,
                    role="assistant",
                    card_kind="gate",
                    payload={
                        "pending_gate": {
                            "gate_id": "gate-denied",
                            "tool": "delete_book",
                            "preview": {
                                "tool": "delete_book",
                                "args": {"book": "n1"},
                                "summary": "删书",
                            },
                            "human_only": True,
                        }
                    },
                    status="denied",
                    created_at="2026-01-10 10:40:00",
                ),
                _msg(
                    "gate-expired-msg",
                    5,
                    role="event",
                    card_kind="gate",
                    payload={
                        "authorization_card": {
                            "gateId": "gate-expired",
                            "preview": preview,
                            "humanOnly": False,
                            "status": "expired",
                        }
                    },
                    created_at="2026-01-10 10:50:00",
                ),
            ],
        )

        report = await _import(
            factory,
            sessions_root=sessions_root,
            decisions_root=decisions_root,
        )
        assert report.imported["approvals"] == 4
        assert report.deduped["approvals"] == 1
        assert report.unfinished == [] and report.pending == []
        approvals = {a.legacy_status: a for a in await _rows(factory, AgentApproval)}
        # 4 张卡：pending（映射 expired）、approved、denied、expired
        assert len(approvals) == 4
        assert await _count(factory, AgentApproval) == 4

        expired_from_pending = next(
            a for a in approvals.values() if a.tool_call_id == "gate-pending"
        )
        assert expired_from_pending.status == "expired"
        assert expired_from_pending.legacy_status == "pending"
        assert expired_from_pending.origin == ORIGIN_LEGACY
        assert expired_from_pending.user_id == "u1"
        assert expired_from_pending.novel_id == "n1"
        assert expired_from_pending.thread_key == "chapter:ch:1"
        assert expired_from_pending.session_id == "s-gates"
        # canonical 卡选中，不选旧审计行
        assert expired_from_pending.message_id == "gate-pending-msg"
        assert expired_from_pending.run_id is None
        assert expired_from_pending.tool_name == "write_chapter_fields"
        assert json.loads(expired_from_pending.args_json) == preview["args"]
        assert json.loads(expired_from_pending.preview_json) == preview
        assert expired_from_pending.human_only is True
        assert expired_from_pending.created_at == _utc("2026-01-10 10:00:01")
        assert (
            expired_from_pending.args_hash
            == hashlib.sha256(expired_from_pending.args_json.encode()).hexdigest()
        )
        assert (
            expired_from_pending.preview_hash
            == hashlib.sha256(expired_from_pending.preview_json.encode()).hexdigest()
        )

        approved = next(
            a for a in approvals.values() if a.tool_call_id == "gate-approved"
        )
        assert approved.status == "approved"
        assert approved.legacy_status == "approved"
        assert approved.message_id == "gate-approved-msg"
        assert approved.decided_at == _utc("2026-01-10 11:00:00")
        assert approved.decided_by == "u1"
        assert approved.run_id is None

        denied = next(a for a in approvals.values() if a.tool_call_id == "gate-denied")
        assert denied.status == "denied"
        assert denied.legacy_status == "denied"
        assert denied.message_id == "gate-denied-msg"
        assert denied.human_only is True
        assert denied.run_id is None

        old_expired = next(
            a for a in approvals.values() if a.tool_call_id == "gate-expired"
        )
        assert old_expired.status == "expired"
        assert old_expired.legacy_status == "expired"

        # 所有映射行都只读历史：没有任何 pending，也没有可执行 run / write effect。
        assert all(a.status != "pending" for a in await _rows(factory, AgentApproval))
        assert await _count(factory, AgentRun) == 0
        assert await _count(factory, AgentWriteEffect) == 0

    _run(tmp_path, scenario)


def test_gate_with_missing_attribution_writes_no_orphan_and_retries(tmp_path):
    sessions_root, decisions_root = _roots(tmp_path)

    async def scenario(factory):
        await _seed_novel(factory)
        # meta 缺 novel_id：user 可解析，但书归属缺失 → 不写 session/approval。
        path = _write_session(
            sessions_root,
            session_id="s-missing-owner",
            novel_id="",
            messages=[
                _msg("mpending", 1, content="问"),
                _msg(
                    "mgate",
                    2,
                    role="event",
                    card_kind="gate",
                    payload=_gate_payload("gate-missing-owner"),
                    created_at="2026-01-10 10:00:01",
                ),
            ],
        )
        report = await _import(
            factory,
            sessions_root=sessions_root,
            decisions_root=decisions_root,
        )
        assert report.imported["sessions"] == 0
        assert report.imported["approvals"] == 0
        assert await _count(factory, AgentSession) == 0
        assert await _count(factory, AgentApproval) == 0
        assert report.pending_count == 1
        assert any(i.kind == "approval" for i in report.unfinished)
        assert any(i.kind == "session" for i in report.unfinished)
        pending_rows = await _rows(factory, AgentMigrationPending)
        assert len(pending_rows) == 1
        assert pending_rows[0].state == "pending"
        assert pending_rows[0].reason.startswith("attribution_incomplete")
        assert pending_rows[0].source_fingerprint
        assert "novel_id" in pending_rows[0].reason

        # 补齐归属后从既有入口重试：可导入、manifest 变 resolved、源不删。
        meta_line, *msg_lines = path.read_text(encoding="utf-8").splitlines()
        meta = json.loads(meta_line)
        meta["novel_id"] = "n1"
        path.write_text(
            "\n".join([json.dumps(meta, ensure_ascii=False), *msg_lines]) + "\n",
            encoding="utf-8",
        )
        report2 = await _import(
            factory,
            sessions_root=sessions_root,
            decisions_root=decisions_root,
        )
        assert report2.imported["sessions"] == 1
        assert report2.imported["approvals"] == 1
        assert report2.pending == []
        assert report2.unfinished == []
        assert report2.pending_resolved == 1
        approval = (await _rows(factory, AgentApproval))[0]
        assert approval.user_id == "u1"
        assert approval.novel_id == "n1"
        assert approval.thread_key == "tab"
        assert approval.session_id == "s-missing-owner"
        assert approval.message_id == "mgate"
        assert approval.run_id is None
        assert approval.status == "expired"
        assert len(await _rows(factory, AgentMigrationPending)) == 1
        assert (await _rows(factory, AgentMigrationPending))[0].state == "resolved"
        assert path.exists()

    _run(tmp_path, scenario)


def test_orphan_legacy_db_gate_is_unfinished_not_orphan_approval(tmp_path):
    sessions_root, decisions_root = _roots(tmp_path)

    async def scenario(factory):
        await _seed_novel(factory)
        legacy = _make_legacy_db(
            tmp_path / "legacy-orphan.db",
            sessions=[],
            messages=[
                _legacy_msg(
                    "orphan-gate-msg",
                    "missing-session",
                    1,
                    role="event",
                    card_kind="gate",
                    payload=_gate_payload("orphan-gate"),
                )
            ],
        )
        report = await _import(
            factory,
            sessions_root=sessions_root,
            decisions_root=decisions_root,
            legacy_db_path=legacy,
        )
        assert await _count(factory, AgentApproval) == 0
        assert await _count(factory, AgentSession) == 0
        assert any(i.kind == "approval" for i in report.unfinished)
        assert report.pending_count == 1
        pending_rows = await _rows(factory, AgentMigrationPending)
        assert len(pending_rows) == 1
        assert pending_rows[0].reason == "orphan_message_without_session"

    _run(tmp_path, scenario)


# ── 旧 adopted / plan / trace ────────────────────────────────────────


def test_old_adopted_plan_and_trace_are_readonly_artifacts(tmp_path):
    sessions_root, decisions_root = _roots(tmp_path)

    async def scenario(factory):
        await _seed_novel(factory)
        process_payload = {
            "process": [
                {"kind": "thinking", "text": "想一想"},
                {
                    "kind": "tool",
                    "stepId": "step-1",
                    "tool": "read_chapter",
                    "running": False,
                },
            ],
            "extra": "保留",
        }
        plan = {
            "id": "plan-1",
            "items": [
                {"id": "a", "title": "已做", "status": "done"},
                {"id": "b", "title": "未做", "status": "pending"},
            ],
        }
        _write_session(
            sessions_root,
            session_id="s-cards",
            messages=[
                _msg(
                    "art-adopted-time",
                    1,
                    role="assistant",
                    card_kind="text",
                    status="adopted",
                    payload={
                        "card": {
                            "title": "方案",
                            "stype": "story",
                            "field": "synopsis",
                        },
                        "cardId": "card-1",
                        "runId": "old-run",
                        "adoptedAt": "2026-01-05 12:00:00",
                    },
                    created_at="2026-01-05 10:00:00",
                ),
                _msg(
                    "art-adopted-fallback",
                    2,
                    role="assistant",
                    card_kind="struct",
                    status="adopted",
                    payload={"card": {"ref": "vol-1", "targetVersion": "v3"}},
                    created_at="2026-01-05 10:10:00",
                ),
                _msg(
                    "art-readonly",
                    3,
                    role="assistant",
                    card_kind="report",
                    status="done",
                    payload={"card": {"title": "只看不采纳"}, "cardId": "card-3"},
                    created_at="2026-01-05 10:20:00",
                ),
                _msg(
                    "plan-msg",
                    4,
                    role="event",
                    card_kind="plan",
                    payload={"plan": plan},
                    created_at="2026-01-05 10:30:00",
                ),
                _msg(
                    "tool-msg",
                    5,
                    role="tool",
                    content="章纲结果",
                    payload={
                        "tool": "read_chapter",
                        "stepId": "step-1",
                        "runId": "old-run",
                    },
                    created_at="2026-01-05 10:40:00",
                ),
                _msg(
                    "assistant-process",
                    6,
                    role="assistant",
                    content="回答正文",
                    payload=process_payload,
                    created_at="2026-01-05 10:50:00",
                ),
            ],
        )
        report = await _import(
            factory,
            sessions_root=sessions_root,
            decisions_root=decisions_root,
        )
        assert report.imported["artifacts"] == 6
        assert report.artifacts_by_kind == {
            "text": 1,
            "struct": 1,
            "report": 1,
            ARTIFACT_KIND_PLAN: 1,
            ARTIFACT_KIND_TRACE: 2,
        }
        assert report.adopted_at_fallback == 1
        assert any("adopted" in n and "created_at" in n for n in report.notes)
        assert report.imported["approvals"] == 0
        assert await _count(factory, AgentRun) == 0
        assert await _count(factory, AgentWriteEffect) == 0

        artifacts = await _rows(factory, AgentArtifact)
        assert len(artifacts) == 6
        assert all(a.origin == ORIGIN_LEGACY for a in artifacts)
        assert all(a.run_id is None for a in artifacts)

        adopted1 = next(a for a in artifacts if a.message_id == "art-adopted-time")
        assert adopted1.kind == "text"
        assert adopted1.status == ARTIFACT_STATUS_ADOPTED
        assert adopted1.adopted_at == _utc("2026-01-05 12:00:00")
        assert adopted1.created_at == _utc("2026-01-05 10:00:00")
        assert adopted1.target_key == "story.synopsis"
        assert json.loads(adopted1.payload_json) == {
            "title": "方案",
            "stype": "story",
            "field": "synopsis",
        }

        adopted2 = next(a for a in artifacts if a.message_id == "art-adopted-fallback")
        assert adopted2.status == ARTIFACT_STATUS_ADOPTED
        assert adopted2.adopted_at == _utc("2026-01-05 10:10:00")  # fallback 消息时间
        assert adopted2.target_key == "vol-1"
        assert adopted2.target_version == "v3"

        readonly = next(a for a in artifacts if a.message_id == "art-readonly")
        assert readonly.status == ARTIFACT_STATUS_READ_ONLY
        assert readonly.adopted_at is None
        assert readonly.origin == ORIGIN_LEGACY

        plan_artifact = next(a for a in artifacts if a.kind == ARTIFACT_KIND_PLAN)
        assert plan_artifact.status == ARTIFACT_STATUS_READ_ONLY
        assert plan_artifact.message_id == "plan-msg"
        assert plan_artifact.adopted_at is None
        saved_plan = json.loads(plan_artifact.payload_json)["plan"]
        assert saved_plan["items"][1]["status"] == "pending"
        assert saved_plan["items"][0]["status"] == "done"

        trace_tool = next(
            a
            for a in artifacts
            if a.kind == ARTIFACT_KIND_TRACE and a.message_id == "tool-msg"
        )
        trace_payload = json.loads(trace_tool.payload_json)
        assert trace_payload["kind"] == "tool_step"
        assert trace_payload["content"] == "章纲结果"
        assert trace_payload["payload"]["stepId"] == "step-1"
        assert trace_tool.status == ARTIFACT_STATUS_READ_ONLY

        trace_proc = next(
            a
            for a in artifacts
            if a.kind == ARTIFACT_KIND_TRACE and a.message_id == "assistant-process"
        )
        proc_payload = json.loads(trace_proc.payload_json)
        assert proc_payload["kind"] == "process"
        assert proc_payload["process"][0]["kind"] == "thinking"
        assert proc_payload["process"][1]["tool"] == "read_chapter"

        # 消息 payload 原样保留（顺序/内容）；plan/trace 不可执行也没有 tool call 重建。
        msgs = {m.id: m for m in await _rows(factory, AgentMessage)}
        assert json.loads(msgs["assistant-process"].payload_json) == process_payload
        assert json.loads(msgs["plan-msg"].payload_json) == {"plan": plan}
        assert msgs["art-adopted-time"].status == "adopted"
        assert await _count(factory, AgentRun) == 0

    _run(tmp_path, scenario)


# ── 书未迁入 → pending → 稍后补迁 ────────────────────────────────────


def test_missing_book_writes_pending_then_retry_imports_and_resolves(tmp_path):
    sessions_root, decisions_root = _roots(tmp_path)

    async def scenario(factory):
        _write_session(
            sessions_root,
            session_id="s-wait",
            messages=[
                _msg("w1", 1, content="hello", created_at="2026-01-01 10:00:01"),
                _msg(
                    "w2",
                    2,
                    role="assistant",
                    content="world",
                    created_at="2026-01-01 10:00:02",
                ),
            ],
        )
        _write_decisions(
            decisions_root,
            "n1",
            [
                {
                    "id": "wd1",
                    "novel_id": "n1",
                    "decision": "先记着",
                    "reason": "",
                    "created_at": "2026-01-01",
                }
            ],
        )

        # 书还没迁入：不写任何该书的会话/消息/决策，只写 manifest。
        report = await _import(
            factory,
            sessions_root=sessions_root,
            decisions_root=decisions_root,
        )
        assert report.imported["sessions"] == 0
        assert report.imported["messages"] == 0
        assert report.imported["decisions"] == 0
        assert await _count(factory, AgentSession) == 0
        assert await _count(factory, AgentMessage) == 0
        assert await _count(factory, BookDecision) == 0
        assert report.pending_count == 2  # jsonl session 一份 + decisions 文件一份
        assert report.unfinished == []
        assert report.outcome_hint == "pending_books"
        pending_rows = await _rows(factory, AgentMigrationPending)
        assert len(pending_rows) == 2
        assert {r.source_type for r in pending_rows} == {
            "jsonl_session",
            "jsonl_decisions",
        }
        assert all(r.state == "pending" for r in pending_rows)
        assert all(r.reason == "novel_not_migrated" for r in pending_rows)
        assert all(len(r.source_fingerprint or "") == 64 for r in pending_rows)
        assert all(r.attempts == 1 for r in pending_rows)
        assert all(r.novel_id == "n1" for r in pending_rows)

        # 再次调用（书仍未迁入）：幂等，不新增 pending 行；重试计数递增。
        report_same = await _import(
            factory,
            sessions_root=sessions_root,
            decisions_root=decisions_root,
        )
        assert len(await _rows(factory, AgentMigrationPending)) == 2
        assert report_same.pending_count == 2
        assert all(r.attempts == 2 for r in await _rows(factory, AgentMigrationPending))

        # 书迁入后重试 → 补迁成功，pending 行标记 resolved，不重复。
        await _seed_novel(factory)
        report2 = await _import(
            factory,
            sessions_root=sessions_root,
            decisions_root=decisions_root,
        )
        assert report2.imported["sessions"] == 1
        assert report2.imported["messages"] == 2
        assert report2.imported["decisions"] == 1
        assert report2.pending_count == 0
        assert report2.pending_resolved == 2
        assert report2.outcome_hint == "succeeded"
        assert report2.unfinished_count == 0
        assert len(await _rows(factory, AgentMigrationPending)) == 2
        assert all(
            r.state == "resolved" for r in await _rows(factory, AgentMigrationPending)
        )

    _run(tmp_path, scenario)


# ── 重复导入幂等 / 计数 ──────────────────────────────────────────────


def test_repeat_import_is_idempotent_and_counts_only_new_rows(tmp_path):
    sessions_root, decisions_root = _roots(tmp_path)

    async def scenario(factory):
        await _seed_novel(factory)
        _write_session(
            sessions_root,
            session_id="s-idem",
            created_at="2026-03-01 10:00:00",
            grants={"tier": "allow_book"},
            compaction={"boundary_index": 1, "summary_text": "摘要"},
            messages=[
                _msg("i1", 1, content="问", created_at="2026-03-01 10:00:01"),
                _msg(
                    "i-gate",
                    2,
                    role="event",
                    card_kind="gate",
                    payload=_gate_payload("i-gate"),
                    created_at="2026-03-01 10:00:02",
                ),
                _msg(
                    "i-adopted",
                    3,
                    role="assistant",
                    card_kind="text",
                    status="adopted",
                    payload={
                        "card": {"title": "t"},
                        "adoptedAt": "2026-03-01 10:00:03",
                    },
                    created_at="2026-03-01 10:00:03",
                ),
                _msg(
                    "i-plan",
                    4,
                    role="event",
                    card_kind="plan",
                    payload={"plan": {"id": "p", "items": []}},
                    created_at="2026-03-01 10:00:04",
                ),
                _msg(
                    "i-tool",
                    5,
                    role="tool",
                    content="结果",
                    payload={"tool": "x", "stepId": "st"},
                    created_at="2026-03-01 10:00:05",
                ),
                _msg(
                    "i-process",
                    6,
                    role="assistant",
                    content="答",
                    payload={"process": [{"kind": "thinking", "text": "嗯"}]},
                    created_at="2026-03-01 10:00:06",
                ),
            ],
        )
        _write_decisions(
            decisions_root,
            "n1",
            [
                {
                    "id": "id1",
                    "novel_id": "n1",
                    "decision": "决定",
                    "reason": "理由",
                    "created_at": "2026-03-01",
                }
            ],
        )

        first = await _import(
            factory,
            sessions_root=sessions_root,
            decisions_root=decisions_root,
        )
        assert first.imported["sessions"] == 1
        assert first.imported["messages"] == 6
        assert first.imported["approvals"] == 1
        assert first.imported["artifacts"] == 4  # adopted text + plan + 2 trace
        assert first.imported["compactions"] == 1
        assert first.imported["decisions"] == 1
        assert first.imported["book_grants"] == 1
        assert first.imported["threads"] == 1

        models_to_count = [
            AgentThread,
            AgentSession,
            AgentMessage,
            AgentApproval,
            AgentArtifact,
            AgentCompaction,
            AgentBookGrant,
            BookDecision,
            AgentMigrationPending,
        ]
        before = {m.__name__: await _count(factory, m) for m in models_to_count}
        fp_before = first.source_fingerprint

        second = await _import(
            factory,
            sessions_root=sessions_root,
            decisions_root=decisions_root,
        )
        assert all(v == 0 for v in second.imported.values())
        assert second.skipped["sessions"] == 1
        assert second.skipped["messages"] == 6
        assert second.skipped["approvals"] == 1
        assert second.skipped["artifacts"] == 4
        assert second.skipped["compactions"] == 1
        assert second.skipped["decisions"] == 1
        assert second.skipped["book_grants"] == 1
        assert second.source_fingerprint == fp_before
        assert second.pending == [] and second.unfinished == [] and second.errors == []
        after = {m.__name__: await _count(factory, m) for m in models_to_count}
        assert after == before
        # 第二轮 additions 为 0（真实新增计数），且 artifacts_by_kind 为空。
        assert second.artifacts_by_kind == {}
        assert second.outcome_hint == "succeeded"

    _run(tmp_path, scenario)


# ── 残缺尾 / 坏 JSONL 自愈 ───────────────────────────────────────────


def test_corrupt_jsonl_tail_and_bad_lines_self_heal(tmp_path):
    sessions_root, decisions_root = _roots(tmp_path)

    async def scenario(factory):
        await _seed_novel(factory)
        folder = sessions_root / "n1"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "20260101__tab__s-corrupt.jsonl"
        meta = {
            "type": "meta",
            "id": "s-corrupt",
            "user_id": "u1",
            "novel_id": "n1",
            "thread_key": "tab",
            "page_cursor": "",
            "grants": {},
            "compaction": {},
            "created_at": "2026-01-01 10:00:00",
            "updated_at": "2026-01-01 10:00:00",
        }
        good1 = {"type": "msg", "session_id": "s-corrupt", "novel_id": "n1"}
        good1.update(_msg("cg1", 1, content="有效一", created_at="2026-01-01 10:00:01"))
        good2 = {"type": "msg", "session_id": "s-corrupt", "novel_id": "n1"}
        good2.update(
            _msg(
                "cg2",
                2,
                role="assistant",
                content="有效二",
                created_at="2026-01-01 10:00:02",
            )
        )
        lines = [
            json.dumps(meta, ensure_ascii=False),
            json.dumps(good1, ensure_ascii=False),
            '{"type": "msg", "id": "broken", "content": ',  # 坏行（半截）
            json.dumps(good2, ensure_ascii=False),
            "[1,2,3]",  # 合法 JSON 但非对象
        ]
        path.write_text("\n".join(lines), encoding="utf-8")  # 故意无尾换行

        report = await _import(
            factory,
            sessions_root=sessions_root,
            decisions_root=decisions_root,
        )
        assert report.imported["sessions"] == 1
        assert report.imported["messages"] == 2
        assert report.warnings and any("跳过" in w for w in report.warnings)
        assert report.pending == [] and report.unfinished == [] and report.errors == []
        msgs = {m.id: m for m in await _rows(factory, AgentMessage)}
        assert set(msgs) == {"cg1", "cg2"}
        # 重跑仍幂等
        again = await _import(
            factory,
            sessions_root=sessions_root,
            decisions_root=decisions_root,
        )
        assert again.imported["sessions"] == 0
        assert again.imported["messages"] == 0

        # 完全没有 meta 的文件：不写孤儿 session，记未完成 + pending，且不炸。
        bad_path = folder / "20260102__tab__s-no-meta.jsonl"
        bad_path.write_text(
            json.dumps(good2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        report2 = await _import(
            factory,
            sessions_root=sessions_root,
            decisions_root=decisions_root,
        )
        assert report2.imported["sessions"] == 0
        assert any(
            i.kind == "session" and i.reason == "meta_missing"
            for i in report2.unfinished
        )
        assert report2.pending_count == 1
        assert await _count(factory, AgentSession) == 1  # 仍只有 s-corrupt

    _run(tmp_path, scenario)


# ── 源数据不变 / 指纹稳定 ────────────────────────────────────────────


def test_source_change_during_import_aborts_and_rolls_back(tmp_path):
    sessions_root, decisions_root = _roots(tmp_path)

    async def scenario(factory):
        await _seed_novel(factory)
        path = _write_session(
            sessions_root,
            session_id="s-changing",
            messages=[_msg("ch1", 1, content="原消息")],
        )
        original = imp._import_snapshot

        async def mutate_after_read(db, **kwargs):
            await original(db, **kwargs)
            # 模拟导入期间旧源被其它写者追加：结束时校验应发现快照变化。
            with path.open("a", encoding="utf-8") as handle:
                handle.write(
                    json.dumps(
                        {
                            "type": "msg",
                            "session_id": "s-changing",
                            "novel_id": "n1",
                            "id": "ch2",
                            "seq": 2,
                            "role": "assistant",
                            "content": "导入期间新写的",
                            "payload": {},
                            "card_kind": "",
                            "status": "done",
                            "run_id": "",
                            "created_at": "2026-01-01 10:00:09",
                        },
                        ensure_ascii=False,
                    )
                    + "\n"
                )

        original_snapshot = imp._import_snapshot
        imp._import_snapshot = mutate_after_read
        try:
            with pytest.raises(imp.LegacySourceChangedError):
                await _import(
                    factory,
                    sessions_root=sessions_root,
                    decisions_root=decisions_root,
                )
        finally:
            imp._import_snapshot = original_snapshot
        # SAVEPOINT 已回滚：这次尝试不留下半截 session/message。
        assert await _count(factory, AgentSession) == 0
        assert await _count(factory, AgentMessage) == 0

        # 调用方重试（源已稳定）：新快照可导入，且包含追加的消息。
        report = await _import(
            factory,
            sessions_root=sessions_root,
            decisions_root=decisions_root,
        )
        assert report.imported["sessions"] == 1
        assert report.imported["messages"] == 2
        msgs = await _rows(factory, AgentMessage)
        assert {m.id for m in msgs} == {"ch1", "ch2"}

    _run(tmp_path, scenario)


def test_no_legacy_data_returns_no_legacy_data_without_rows(tmp_path):
    sessions_root, decisions_root = _roots(tmp_path)

    async def scenario(factory):
        report = await _import(
            factory,
            sessions_root=sessions_root,
            decisions_root=decisions_root,
        )
        assert report.has_legacy_data is False
        assert report.outcome_hint == "no_legacy_data"
        assert report.imported == {k: 0 for k in report.imported}
        assert report.pending == [] and report.unfinished == [] and report.errors == []
        assert report.source_fingerprint == ""
        assert await _count(factory, AgentSession) == 0
        assert await _count(factory, AgentMigrationPending) == 0

    _run(tmp_path, scenario)


def test_source_files_and_legacy_db_bytes_unchanged(tmp_path):
    sessions_root, decisions_root = _roots(tmp_path)

    async def scenario(factory):
        await _seed_novel(factory)
        sp = _write_session(
            sessions_root,
            session_id="s-bytes",
            messages=[
                _msg("b1", 1, content="内容"),
                _msg(
                    "b2",
                    2,
                    role="event",
                    card_kind="gate",
                    payload=_gate_payload("gate-bytes"),
                ),
            ],
        )
        dp = _write_decisions(
            decisions_root,
            "n1",
            [
                {
                    "id": "bd1",
                    "novel_id": "n1",
                    "decision": "D",
                    "reason": "R",
                    "created_at": "2026-01-01",
                }
            ],
        )
        legacy = _make_legacy_db(
            tmp_path / "legacy-bytes.db",
            sessions=[_legacy_session("ls-bytes")],
            messages=[
                _legacy_msg("lm-bytes", "ls-bytes", 1, content="旧库消息"),
                _legacy_msg(
                    "lm-bytes2",
                    "ls-bytes",
                    2,
                    role="event",
                    card_kind="gate",
                    payload=_gate_payload("legacy-gate"),
                ),
            ],
            decisions=[
                {
                    "id": "ld1",
                    "novel_id": "n1",
                    "decision": "LD",
                    "reason": "LR",
                    "created_at": "2026-01-01",
                }
            ],
        )
        before = {
            "session": sp.read_bytes(),
            "decision": dp.read_bytes(),
            "legacy": legacy.read_bytes(),
            "legacy_stat": legacy.stat().st_size,
        }
        report = await _import(
            factory,
            sessions_root=sessions_root,
            decisions_root=decisions_root,
            legacy_db_path=legacy,
        )
        assert report.imported["sessions"] == 2
        assert report.imported["messages"] == 4
        assert report.imported["approvals"] == 2
        assert sp.read_bytes() == before["session"]
        assert dp.read_bytes() == before["decision"]
        assert legacy.read_bytes() == before["legacy"]
        assert legacy.stat().st_size == before["legacy_stat"]
        # 旧库仍只读可查（未删除/未改表）
        conn = sqlite3.connect(f"file:{legacy}?mode=ro", uri=True)
        try:
            assert (
                conn.execute("select count(*) from assistant_sessions").fetchone()[0]
                == 1
            )
            assert (
                conn.execute("select count(*) from assistant_messages").fetchone()[0]
                == 2
            )
            assert (
                conn.execute("select count(*) from book_decisions").fetchone()[0] == 1
            )
        finally:
            conn.close()

        # 同一源重复导入的 fingerprint 稳定。
        report2 = await _import(
            factory,
            sessions_root=sessions_root,
            decisions_root=decisions_root,
            legacy_db_path=legacy,
        )
        assert report2.source_fingerprint == report.source_fingerprint
        assert len(report.source_fingerprint) == 64

    _run(tmp_path, scenario)
