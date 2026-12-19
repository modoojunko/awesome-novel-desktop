"""book_decisions SQLite 契约：运行时不再碰 decisions/ JSONL，旧文件只走启动迁移。"""

from __future__ import annotations

import json
import sqlite3
import uuid
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from assistant import decision_migration, memory
from assistant.decision_migration import (
    ensure_book_decisions_disabled_at,
    migrate_book_decisions,
)
from assistant.tools import ToolContext, run_tool
from db import async_session
from models.assistant import BookDecision


def _novel_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def _decision_id() -> str:
    return f"dec-{uuid.uuid4().hex[:12]}"


@pytest.mark.asyncio
async def test_runtime_reads_and_writes_sqlite_without_jsonl_file():
    novel_id = _novel_id("n_db")
    first = await memory.add_decision(novel_id, "DB 有效决定", "理由甲")
    second = await memory.add_decision(novel_id, "DB 待停用决定", "理由乙")

    # 运行时不再写 DATA_ROOT/decisions/<novel>.jsonl
    from config import DATA_ROOT

    assert not (Path(DATA_ROOT) / "decisions" / f"{novel_id}.jsonl").exists()

    async with async_session() as db:
        stored = await db.get(BookDecision, first.id)
        assert stored is not None
        assert stored.novel_id == novel_id and stored.reason == "理由甲"
        assert stored.disabled_at is None

        rows = await memory.list_decisions(novel_id, db=db)
        assert [r.id for r in rows] == [second.id, first.id]

        disabled = await memory.set_decision_disabled(
            novel_id, second.id, disabled=True, db=db
        )
        assert disabled is not None and disabled.disabled_at
        assert [r.id for r in await memory.list_decisions(novel_id, db=db)] == [
            first.id
        ]
        all_rows = await memory.list_decisions(
            novel_id, include_inactive=True, db=db
        )
        assert len(all_rows) == 2
        assert next(r for r in all_rows if r.id == second.id).disabled_at

        # 注入同源：只出现有效决策
        section = await memory.load_book_memory_section(db, novel_id)
        assert "DB 有效决定" in section
        assert "DB 待停用决定" not in section

        # 恢复
        await memory.set_decision_disabled(
            novel_id, second.id, disabled=False, db=db
        )
        assert len(await memory.list_decisions(novel_id, db=db)) == 2

    # recall 工具走同一 SQLite 源
    ctx = ToolContext(
        novel_id=novel_id, root_path="/tmp", user_id="u", page="ch:og"
    )
    recalled = await run_tool(ctx, "recall_decisions", {"query": "待停用"})
    assert recalled.ok and "DB 待停用决定" in recalled.summary

    # 跨书 id 不匹配不删；同一书删除成功
    assert await memory.delete_decision(_novel_id("other"), first.id) is False
    assert await memory.delete_decision(novel_id, second.id) is True
    assert await memory.delete_decision(novel_id, second.id) is False
    assert [r.id for r in await memory.list_decisions(
        novel_id, include_inactive=True
    )] == [first.id]


@pytest.mark.asyncio
async def test_legacy_jsonl_import_preserves_disabled_at_and_idempotent(tmp_path):
    novel_id = _novel_id("n_legacy")
    active_id = _decision_id()
    disabled_id = _decision_id()
    root = tmp_path / "data"
    path = root / "decisions" / f"{novel_id}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = [
        {
            "id": active_id,
            "decision": "旧文件有效决定",
            "reason": "旧理由",
            "created_at": "2026-05-03 09:00:00.0",
        },
        {
            "id": disabled_id,
            "decision": "旧文件停用决定",
            "reason": "旧停用理由",
            "created_at": "2026-06-01 09:00:00.0",
            "disabled_at": "2026-07-02 10:11:12.123456",
        },
    ]
    path.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n",
        encoding="utf-8",
    )
    out = await migrate_book_decisions(data_root=root)
    assert out["migrated"] == 2
    assert out["failed"] == 0

    active = await memory.list_decisions(novel_id)
    assert [r.id for r in active] == [active_id]
    all_rows = {
        r.id: r
        for r in await memory.list_decisions(novel_id, include_inactive=True)
    }
    assert all_rows[active_id].decision == "旧文件有效决定"
    assert all_rows[active_id].reason == "旧理由"
    assert all_rows[active_id].created_at == "2026-05-03 09:00:00.0"
    assert all_rows[active_id].disabled_at == ""
    assert all_rows[disabled_id].decision == "旧文件停用决定"
    assert all_rows[disabled_id].reason == "旧停用理由"
    assert all_rows[disabled_id].created_at == "2026-06-01 09:00:00.0"
    assert all_rows[disabled_id].disabled_at
    # 迁移后源文件改名归档（保留内容），不再被运行时/迁移重复读取
    assert not path.exists()
    archived = path.with_name(path.name + ".migrated")
    assert archived.exists()
    # 重复迁移幂等：把同一文件再放回也不新增
    path.write_text(archived.read_text(encoding="utf-8"), encoding="utf-8")
    out2 = await migrate_book_decisions(data_root=root)
    assert out2["migrated"] == 0 and out2["skipped"] == 2
    assert len(await memory.list_decisions(
        novel_id, include_inactive=True
    )) == 2


@pytest.mark.asyncio
async def test_migration_failure_does_not_raise_and_keeps_source_for_retry(
    tmp_path, monkeypatch
):
    novel_id = _novel_id("n_fail")
    root = tmp_path / "data"
    path = root / "decisions" / f"{novel_id}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    original = json.dumps({
        "id": _decision_id(), "decision": "失败也要保留",
        "reason": "", "created_at": "2026-05-03 09:00:00.0",
    }, ensure_ascii=False) + "\n"
    path.write_text(original, encoding="utf-8")

    async def _ensure_ok():
        return False

    monkeypatch.setattr(
        decision_migration, "ensure_book_decisions_disabled_at", _ensure_ok
    )
    import db as db_mod

    class _BrokenSession:
        async def __aenter__(self):
            raise RuntimeError("database is locked")

        async def __aexit__(self, *args):
            return False

    original_factory = db_mod.async_session
    monkeypatch.setattr(db_mod, "async_session", lambda: _BrokenSession())
    try:
        out = await migrate_book_decisions(data_root=root)
    finally:
        monkeypatch.setattr(db_mod, "async_session", original_factory)
    assert out["migrated"] == 0
    assert out["failed"] == 1
    assert path.exists() and path.read_text(encoding="utf-8") == original
    assert not path.with_name(path.name + ".migrated").exists()
    assert await memory.list_decisions(novel_id, include_inactive=True) == []


@pytest.mark.asyncio
async def test_existing_sqlite_without_disabled_at_gets_idempotent_column(tmp_path):
    db_path = tmp_path / "old-active.db"
    con = sqlite3.connect(db_path)
    try:
        con.execute(
            "CREATE TABLE book_decisions ("
            "id TEXT PRIMARY KEY, novel_id TEXT NOT NULL, "
            "decision TEXT NOT NULL, reason TEXT NOT NULL, "
            "created_at TEXT NOT NULL)"
        )
        con.execute(
            "INSERT INTO book_decisions "
            "(id, novel_id, decision, reason, created_at) "
            "VALUES ('old-1', 'n_old', '旧库决定', '旧理由', '2026-01-01')"
        )
        con.commit()
    finally:
        con.close()

    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    try:
        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with factory() as db:
            assert await ensure_book_decisions_disabled_at(db) is True
            assert await ensure_book_decisions_disabled_at(db) is False
            rows = await memory.list_decisions(
                "n_old", include_inactive=True, db=db
            )
            assert len(rows) == 1
            assert rows[0].decision == "旧库决定"
            assert rows[0].disabled_at == ""  # 旧数据缺列回填 NULL＝有效
            disabled = await memory.set_decision_disabled(
                "n_old", "old-1", disabled=True, db=db
            )
            assert disabled is not None and disabled.disabled_at
            assert await memory.list_decisions("n_old", db=db) == []
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_delete_book_memory_removes_active_and_disabled_decisions():
    novel_id = _novel_id("n_del")
    active = await memory.add_decision(novel_id, "有效决定")
    disabled = await memory.add_decision(novel_id, "停用决定")
    await memory.set_decision_disabled(novel_id, disabled.id, disabled=True)
    async with async_session() as db:
        await memory.delete_book_memory(db, novel_id)
        rows = (
            await db.execute(
                select(BookDecision).where(BookDecision.novel_id == novel_id)
            )
        ).scalars().all()
    assert rows == []
    assert await memory.list_decisions(
        novel_id, include_inactive=True
    ) == []
    assert active.id != disabled.id
