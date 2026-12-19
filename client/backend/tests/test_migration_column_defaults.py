"""c-agent-runtime-sqlite 3.4: 新增列的模型默认值与旧库列交集搬运。

钉住更新后的规格（assistant-storage / db-generation / knowledge-base）：
- book_agent_memory.kind server_default='note'（旧记忆不得自动变 writing_rule）；
  cleared_at 可空 NULL。
- writer_profiles.cleared_at 可空 NULL。
- kb_book_entries.source_version=0 / source_baseline_json='' / local_modified=false /
  source_state='available' / resolved_source_version=NULL —— 旧副本未知基线，
  后续同步必须按「本地已修改」保守冲突处理（本 change 不做同步业务）。
- 旧库缺列时通用列交集搬运由 DDL server_default 补齐（不整表跳过、rows_missing=0）；
  旧值不被默认值覆盖；重复搬运默认值稳定。
"""

import sqlite3
from pathlib import Path

import pytest
from sqlalchemy import Boolean, create_engine
from sqlalchemy import inspect as sa_inspect

import models  # noqa: F401 —— 注册全表
from db import Base
from migration.engine import run_migration
from schema_version import db_filename_for

CUR = db_filename_for("0.25")


@pytest.fixture()
def sandbox(tmp_path, monkeypatch):
    """独立 DATA_ROOT + 当前 schema 目标库（create_all）。"""
    root = tmp_path / "data"
    root.mkdir()
    se = create_engine(f"sqlite:///{root / CUR}")
    Base.metadata.create_all(se)
    se.dispose()
    monkeypatch.setattr("migration.engine.DATA_ROOT", root)
    monkeypatch.setattr("migration.router.DATA_ROOT", root)
    return root, root / CUR


# ── 旧库 fixture：只有旧版列（或带新列但可空，用于旧值/NULL 矩阵）────────────


def _old_ddl(with_new_columns: bool) -> dict[str, str]:
    new_kb = (
        ", source_version INTEGER, source_baseline_json TEXT, local_modified BOOLEAN,"
        " source_state TEXT, resolved_source_version INTEGER"
        if with_new_columns else ""
    )
    new_memory = (
        ", kind TEXT, cleared_at TIMESTAMP" if with_new_columns else ""
    )
    new_profile = ", cleared_at TIMESTAMP" if with_new_columns else ""
    new_decision = ", disabled_at TIMESTAMP" if with_new_columns else ""
    return {
        "novels": (
            "CREATE TABLE novels (id TEXT PRIMARY KEY, user_id TEXT, name TEXT, slug TEXT,"
            " root_path TEXT, current_phase TEXT, status TEXT, total_volumes INTEGER,"
            " total_chapters INTEGER, created_at TIMESTAMP, updated_at TIMESTAMP)"
        ),
        "kb_book_entries": (
            "CREATE TABLE kb_book_entries (id TEXT PRIMARY KEY, novel_id TEXT NOT NULL,"
            " user_id TEXT NOT NULL, genre TEXT NOT NULL, concept TEXT NOT NULL,"
            " concept_id TEXT NOT NULL, title TEXT NOT NULL, payload_json TEXT NOT NULL,"
            " payload_version INTEGER NOT NULL, instruction TEXT NOT NULL,"
            " example TEXT NOT NULL, negative_example TEXT NOT NULL, when_json TEXT NOT NULL,"
            " evidence TEXT NOT NULL, evidence_json TEXT NOT NULL, status TEXT NOT NULL,"
            " rev INTEGER NOT NULL, definition TEXT NOT NULL, version INTEGER NOT NULL,"
            " origin TEXT NOT NULL, archived_at TIMESTAMP, src_kind TEXT NOT NULL,"
            " src_ref TEXT NOT NULL, src_key TEXT NOT NULL, src_novel_name TEXT NOT NULL,"
            " created_at TIMESTAMP NOT NULL, updated_at TIMESTAMP NOT NULL"
            + new_kb + ")"
        ),
        "book_agent_memory": (
            "CREATE TABLE book_agent_memory (id TEXT PRIMARY KEY, novel_id TEXT NOT NULL,"
            " content TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL"
            + new_memory + ")"
        ),
        "writer_profiles": (
            "CREATE TABLE writer_profiles (user_id TEXT PRIMARY KEY,"
            " sections_json TEXT NOT NULL, paused BOOLEAN NOT NULL, updated_at TEXT NOT NULL"
            + new_profile + ")"
        ),
        "book_decisions": (
            "CREATE TABLE book_decisions (id TEXT PRIMARY KEY, novel_id TEXT NOT NULL,"
            " decision TEXT NOT NULL, reason TEXT NOT NULL, created_at TEXT NOT NULL"
            + new_decision + ")"
        ),
        # 旧版动态上下文来源表：缺少 2.4 新列 content_ref_json /
        # rendered_text_encrypted / rendered_text_bytes。
        "agent_context_sources": (
            "CREATE TABLE agent_context_sources (id TEXT PRIMARY KEY,"
            " request_id TEXT NOT NULL, session_id TEXT NOT NULL,"
            " source TEXT NOT NULL, revision TEXT, text_hash TEXT,"
            " created_at TIMESTAMP)"
        ),
    }


def _kb_row(**overrides) -> dict:
    row = {
        "id": "kb1", "novel_id": "n1", "user_id": "u1", "genre": "玄幻",
        "concept": "文风", "concept_id": "", "title": "旧副本",
        "payload_json": '{"text": "旧内容"}', "payload_version": 1,
        "instruction": "旧指引", "example": "", "negative_example": "",
        "when_json": "{}", "evidence": "", "evidence_json": "{}", "status": "active",
        "rev": 1, "definition": "", "version": 1, "origin": "manual",
        "archived_at": None, "src_kind": "book_copy", "src_ref": "n1",
        "src_key": "src1", "src_novel_name": "书1",
        "created_at": "2026-01-01 00:00:00", "updated_at": "2026-01-02 00:00:00",
    }
    row.update(overrides)
    return row


def _insert(con: sqlite3.Connection, table: str, row: dict) -> None:
    """只插源表实有列（旧库缺的新列不写，交由 target DDL 默认）。"""
    have = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
    keys = [k for k in row if k in have]
    con.execute(
        f"INSERT INTO {table} ({','.join(keys)}) VALUES ({','.join('?' * len(keys))})",
        [row[k] for k in keys],
    )


def _write_old_db(root: Path, *, with_new_columns: bool = False) -> Path:
    p = root / "novel.db"
    con = sqlite3.connect(p)
    for ddl in _old_ddl(with_new_columns).values():
        con.execute(ddl)
    con.execute(
        "INSERT INTO novels (id, user_id, name, slug, root_path, current_phase, status,"
        " total_volumes, total_chapters, created_at, updated_at) VALUES"
        " ('n1','u1','旧书','old-1','./data/old-1','write','active',1,3,"
        " '2026-01-01 00:00:00','2026-01-02 00:00:00')"
    )
    for i in (1, 2, 3):
        row = _kb_row(
            id=f"kb{i}", title=f"旧副本{i}", src_key=f"src{i}",
            payload_json=f'{{"text": "旧内容{i}"}}',
        )
        if with_new_columns:
            row.update({"source_version": None, "source_baseline_json": None,
                        "local_modified": None, "source_state": None,
                        "resolved_source_version": None})
        _insert(con, "kb_book_entries", row)
    for i in (1, 2, 3):
        row = {
            "id": f"m{i}", "novel_id": "n1", "content": f"旧记忆{i}",
            "created_at": f"2026-01-0{i} 00:00:00",
            "updated_at": f"2026-01-0{i} 01:00:00",
        }
        if with_new_columns:
            row.update({"kind": None, "cleared_at": None})
        _insert(con, "book_agent_memory", row)
    for i in (1, 2):
        row = {"user_id": f"u{i}", "sections_json": f'{{"style": "旧{i}"}}',
               "paused": 0, "updated_at": f"2026-01-0{i} 00:00:00"}
        if with_new_columns:
            row["cleared_at"] = None
        _insert(con, "writer_profiles", row)
    for i in (1, 2):
        row = {
            "id": f"d{i}", "novel_id": "n1", "decision": f"旧决定{i}",
            "reason": f"旧理由{i}", "created_at": f"2026-01-0{i} 00:00:00",
        }
        if with_new_columns:
            row["disabled_at"] = None
        _insert(con, "book_decisions", row)
    con.execute(
        "INSERT INTO agent_context_sources (id, request_id, session_id, source,"
        " revision, text_hash, created_at)"
        " VALUES ('cs-old','req-old','s-old','memory','r1','hash-old',"
        "'2026-01-01 00:00:00')"
    )
    con.commit()
    con.close()
    return p


def _entry(rep: dict, table: str) -> dict:
    return next(e for e in rep["tables"] if e["table"] == table)


def _scalar_values(active: Path, table: str, columns: list[str]) -> list[tuple]:
    con = sqlite3.connect(f"file:{active}?mode=ro", uri=True)
    try:
        return con.execute(
            f"SELECT {','.join(columns)} FROM {table} ORDER BY 1"
        ).fetchall()
    finally:
        con.close()


# ── 模型 / DDL 层 ─────────────────────────────────────────────────────────


def test_metadata_declares_new_columns_and_semantic_server_defaults():
    kb = Base.metadata.tables["kb_book_entries"].columns
    assert kb["source_version"].nullable is False
    assert kb["source_version"].server_default.arg == "0"
    assert kb["source_baseline_json"].nullable is False
    assert kb["source_baseline_json"].server_default.arg == ""
    assert kb["local_modified"].nullable is False
    assert isinstance(kb["local_modified"].type, Boolean)
    assert kb["local_modified"].server_default.arg == "0"
    assert kb["source_state"].nullable is False
    assert kb["source_state"].server_default.arg == "available"
    assert kb["resolved_source_version"].nullable is True

    mem = Base.metadata.tables["book_agent_memory"].columns
    assert mem["kind"].nullable is False
    assert mem["kind"].server_default.arg == "note"
    assert mem["cleared_at"].nullable is True
    assert mem["cleared_at"].server_default is None

    profile = Base.metadata.tables["writer_profiles"].columns
    assert profile["cleared_at"].nullable is True
    assert profile["cleared_at"].server_default is None

    decision = Base.metadata.tables["book_decisions"].columns
    assert decision["disabled_at"].nullable is True
    assert decision["disabled_at"].server_default is None


def test_create_all_ddl_fills_missing_new_columns_with_server_defaults(tmp_path):
    """SQLite create_all 后，SQL 直插（绕过 ORM Python default）也拿语义默认。"""
    db = tmp_path / "fresh.db"
    eng = create_engine(f"sqlite:///{db}")
    Base.metadata.create_all(eng)
    eng.dispose()
    con = sqlite3.connect(db)
    have_mem = {r[1] for r in con.execute("PRAGMA table_info(book_agent_memory)")}
    assert {"kind", "cleared_at"} <= have_mem
    con.execute(
        "INSERT INTO book_agent_memory (id, novel_id, content, created_at, updated_at)"
        " VALUES ('m1','n1','旧记忆','','')"
    )
    con.execute(
        "INSERT INTO writer_profiles (user_id, sections_json, paused, updated_at)"
        " VALUES ('u1','{}',0,'')"
    )
    _insert(con, "kb_book_entries", _kb_row())
    con.commit()

    assert con.execute(
        "SELECT kind, cleared_at FROM book_agent_memory WHERE id='m1'"
    ).fetchone() == ("note", None)
    assert con.execute(
        "SELECT cleared_at FROM writer_profiles WHERE user_id='u1'"
    ).fetchone() == (None,)
    assert con.execute(
        "SELECT source_version, source_baseline_json, local_modified, source_state,"
        " resolved_source_version FROM kb_book_entries WHERE id='kb1'"
    ).fetchone() == (0, "", 0, "available", None)
    con.close()

    inspector = sa_inspect(create_engine(f"sqlite:///{db}"))
    assert {"source_version", "source_baseline_json", "local_modified",
            "source_state", "resolved_source_version"} <= {
        c["name"] for c in inspector.get_columns("kb_book_entries")
    }
    assert {"kind", "cleared_at", "disabled_at", "source_message_id",
            "source_interaction_id", "consent_kind"} <= {
        c["name"] for c in inspector.get_columns("book_agent_memory")
    }
    assert "cleared_at" in {
        c["name"] for c in inspector.get_columns("writer_profiles")
    }
    assert "disabled_at" in {
        c["name"] for c in inspector.get_columns("book_decisions")
    }


# ── 旧库列交集搬运 ───────────────────────────────────────────────────────


def test_carry_old_db_missing_new_columns_uses_semantic_defaults(sandbox):
    root, active = sandbox
    _write_old_db(root, with_new_columns=False)
    rep = run_migration(root, "novel.db", active)
    assert rep["status"] == "ok", rep
    assert rep["complete"] is True, rep
    for t in (
        "kb_book_entries", "book_agent_memory", "writer_profiles", "book_decisions"
    ):
        assert not any(s["table"] == t for s in rep["tables_skipped"]), rep["tables_skipped"]
        assert _entry(rep, t)["rows_missing"] == 0, _entry(rep, t)

    # 旧记忆一律 note（不提升为 writing_rule），cleared_at NULL，旧内容保留
    assert _scalar_values(
        active, "book_agent_memory", ["kind", "cleared_at", "content"]
    ) == [
        ("note", None, "旧记忆1"), ("note", None, "旧记忆2"), ("note", None, "旧记忆3"),
    ]
    # 旧画像 cleared_at NULL（未清空），旧内容仍可读
    assert _scalar_values(active, "writer_profiles", ["cleared_at", "sections_json"]) == [
        (None, '{"style": "旧1"}'), (None, '{"style": "旧2"}'),
    ]
    # 旧决策缺 disabled_at 列：搬入后补 NULL（有效），旧内容/时间不丢
    assert _scalar_values(
        active, "book_decisions",
        ["id", "decision", "reason", "created_at", "disabled_at"],
    ) == [
        ("d1", "旧决定1", "旧理由1", "2026-01-01 00:00:00", None),
        ("d2", "旧决定2", "旧理由2", "2026-01-02 00:00:00", None),
    ]
    assert _entry(rep, "book_decisions")["server_default_fills"] == []
    # 旧知识副本基线未知：0/''/false/available/NULL —— 首次同步须按保守冲突
    assert _scalar_values(
        active, "kb_book_entries",
        ["source_version", "source_baseline_json", "local_modified", "source_state",
         "resolved_source_version", "title"],
    ) == [
        (0, "", 0, "available", None, "旧副本1"),
        (0, "", 0, "available", None, "旧副本2"),
        (0, "", 0, "available", None, "旧副本3"),
    ]

    # 报告登记缺失列的默认回填（列/值/源行数）；旧记忆默认 note 数量=3
    mem_fills = _entry(rep, "book_agent_memory")["server_default_fills"]
    assert {"column": "kind", "value": "note", "rows": 3} in mem_fills
    assert all(f["column"] != "cleared_at" for f in mem_fills)  # 可空、默认 NULL
    # 3.1/3.2 的停用/来源证据列也须在旧库搬运后存在且默认 NULL
    con_mem = sqlite3.connect(f"file:{active}?mode=ro", uri=True)
    try:
        mem_cols = {
            row[1] for row in con_mem.execute("PRAGMA table_info(book_agent_memory)")
        }
        assert {"disabled_at", "source_message_id", "source_interaction_id",
                "consent_kind"} <= mem_cols
        assert con_mem.execute(
            "SELECT disabled_at, source_message_id, source_interaction_id, consent_kind"
            " FROM book_agent_memory WHERE id='m1'"
        ).fetchone() == (None, None, None, None)
    finally:
        con_mem.close()
    kb_fills = {f["column"]: f for f in _entry(rep, "kb_book_entries")["server_default_fills"]}
    assert kb_fills["source_version"] == {
        "column": "source_version", "value": "0", "rows": 3}
    assert kb_fills["source_baseline_json"] == {
        "column": "source_baseline_json", "value": "", "rows": 3}
    assert kb_fills["local_modified"] == {
        "column": "local_modified", "value": "0", "rows": 3}
    assert kb_fills["source_state"] == {
        "column": "source_state", "value": "available", "rows": 3}
    assert "resolved_source_version" not in kb_fills  # 可空、默认 NULL
    assert _entry(rep, "writer_profiles")["server_default_fills"] == []


def test_carry_preserves_old_values_and_heals_null_new_columns(sandbox):
    """旧值矩阵：已有新列的非空旧值原样保留；旧列存在但为 NULL 的用语义默认，
    不得落成中性空串（kind 不得变 ''）。"""
    root, active = sandbox
    p = _write_old_db(root, with_new_columns=True)
    con = sqlite3.connect(p)
    # 非空旧值：不得被默认值覆盖
    con.execute(
        "UPDATE kb_book_entries SET source_version=7, source_baseline_json='{\"title\":\"基线\"}',"
        " local_modified=1, source_state='source_removed', resolved_source_version=7"
        " WHERE id='kb1'"
    )
    con.execute(
        "UPDATE book_agent_memory SET kind='writing_rule', cleared_at='2026-02-02 03:04:05'"
        " WHERE id='m1'"
    )
    con.execute(
        "UPDATE book_agent_memory SET kind='decision' WHERE id='m3'"
    )
    con.execute(
        "UPDATE writer_profiles SET cleared_at='2026-02-02 03:04:05' WHERE user_id='u1'"
    )
    con.execute(
        "UPDATE book_decisions SET disabled_at='2026-02-02 03:04:05' WHERE id='d1'"
    )
    con.commit()
    con.close()

    rep = run_migration(root, "novel.db", active)
    assert rep["status"] == "ok", rep
    assert rep["complete"] is True, rep
    for t in (
        "kb_book_entries", "book_agent_memory", "writer_profiles", "book_decisions"
    ):
        assert _entry(rep, t)["rows_missing"] == 0, _entry(rep, t)
        # 列存在 → 无 server_default 回填记录
        assert _entry(rep, t)["server_default_fills"] == []

    con = sqlite3.connect(f"file:{active}?mode=ro", uri=True)
    try:
        kb = con.execute(
            "SELECT source_version, source_baseline_json, local_modified, source_state,"
            " resolved_source_version FROM kb_book_entries WHERE id='kb1'"
        ).fetchone()
        assert kb == (7, '{"title":"基线"}', 1, "source_removed", 7)
        # kb2/kb3 新列在源里为 NULL → COALESCE 到语义默认（注：kb3 同）
        null_kb = con.execute(
            "SELECT source_version, source_baseline_json, local_modified, source_state,"
            " resolved_source_version FROM kb_book_entries WHERE id='kb2'"
        ).fetchone()
        assert null_kb == (0, "", 0, "available", None)
        mem = con.execute(
            "SELECT kind, cleared_at FROM book_agent_memory WHERE id='m1'"
        ).fetchone()
        assert mem == ("writing_rule", "2026-02-02 03:04:05")
        assert con.execute(
            "SELECT kind, cleared_at FROM book_agent_memory WHERE id='m2'"
        ).fetchone() == ("note", None)
        assert con.execute(
            "SELECT kind FROM book_agent_memory WHERE id='m3'"
        ).fetchone() == ("decision",)
        assert con.execute(
            "SELECT cleared_at FROM writer_profiles WHERE user_id='u1'"
        ).fetchone() == ("2026-02-02 03:04:05",)
        assert con.execute(
            "SELECT cleared_at FROM writer_profiles WHERE user_id='u2'"
        ).fetchone() == (None,)
        assert con.execute(
            "SELECT disabled_at FROM book_decisions WHERE id='d1'"
        ).fetchone() == ("2026-02-02 03:04:05",)
        assert con.execute(
            "SELECT disabled_at FROM book_decisions WHERE id='d2'"
        ).fetchone() == (None,)
    finally:
        con.close()


def test_repeated_carry_keeps_defaults_and_rows_missing_zero(sandbox):
    root, active = sandbox
    _write_old_db(root, with_new_columns=False)
    rep1 = run_migration(root, "novel.db", active)
    assert rep1["status"] == "ok", rep1
    snapshot = {
        "mem": _scalar_values(active, "book_agent_memory", ["id", "kind", "cleared_at"]),
        "kb": _scalar_values(
            active, "kb_book_entries",
            ["id", "source_version", "source_baseline_json", "local_modified",
             "source_state", "resolved_source_version"],
        ),
        "profile": _scalar_values(active, "writer_profiles", ["user_id", "cleared_at"]),
        "decisions": _scalar_values(
            active, "book_decisions",
            ["id", "decision", "reason", "created_at", "disabled_at"],
        ),
    }
    assert all(kind == "note" for _, kind, _ in snapshot["mem"])
    assert all(row[1:4] == (0, "", 0) and row[4] == "available" and row[5] is None
               for row in snapshot["kb"])

    rep2 = run_migration(root, "novel.db", active)
    assert rep2["status"] == "ok", rep2
    for t in (
        "kb_book_entries", "book_agent_memory", "writer_profiles", "book_decisions"
    ):
        e = _entry(rep2, t)
        assert e["rows_inserted"] == 0, e
        assert e["rows_missing"] == 0, e
    assert snapshot == {
        "mem": _scalar_values(active, "book_agent_memory", ["id", "kind", "cleared_at"]),
        "kb": _scalar_values(
            active, "kb_book_entries",
            ["id", "source_version", "source_baseline_json", "local_modified",
             "source_state", "resolved_source_version"],
        ),
        "profile": _scalar_values(active, "writer_profiles", ["user_id", "cleared_at"]),
        "decisions": _scalar_values(
            active, "book_decisions",
            ["id", "decision", "reason", "created_at", "disabled_at"],
        ),
    }
    # 默认归为 note 的数量在重带报告里仍可核对（源行数），无重复行
    mem_fills = _entry(rep2, "book_agent_memory")["server_default_fills"]
    assert {"column": "kind", "value": "note", "rows": 3} in mem_fills
    assert len(snapshot["mem"]) == 3 and len(snapshot["kb"]) == 3
    assert all(row[-1] is None for row in snapshot["decisions"])



def test_carry_old_context_sources_uses_new_column_defaults(sandbox):
    """2.4: old agent_context_sources lacks rendered snapshot columns; the
    generic column-intersection carry must fill the new DDL defaults (0 bytes),
    keep NULL for nullable source refs/encrypted snapshot, and keep old rows."""
    root, active = sandbox
    _write_old_db(root, with_new_columns=False)
    rep = run_migration(root, "novel.db", active)
    assert rep["status"] == "ok", rep
    assert rep["complete"] is True, rep
    entry = _entry(rep, "agent_context_sources")
    assert entry["rows_missing"] == 0, entry
    fills = {f["column"]: f for f in entry["server_default_fills"]}
    assert fills["rendered_text_bytes"] == {
        "column": "rendered_text_bytes",
        "value": "0",
        "rows": 1,
    }
    assert "content_ref_json" not in fills
    assert "rendered_text_encrypted" not in fills
    assert _scalar_values(
        active,
        "agent_context_sources",
        [
            "id",
            "request_id",
            "session_id",
            "source",
            "revision",
            "text_hash",
            "content_ref_json",
            "rendered_text_encrypted",
            "rendered_text_bytes",
        ],
    ) == [
        (
            "cs-old",
            "req-old",
            "s-old",
            "memory",
            "r1",
            "hash-old",
            None,
            None,
            0,
        )
    ]
