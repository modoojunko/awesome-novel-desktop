"""c-agent-runtime-sqlite 3.3：db-generation 排除旧助手表与 FTS 派生结构、重建。

覆盖：
- 新版本 Base.metadata/create_all 不再建 assistant_sessions/assistant_messages
  （旧 ORM 模型隔离到独立 legacy metadata；只读 importer 仍能读旧源）。
- 旧助手源表/FTS5 虚表+shadow+同步触发器不进 plan/tables_skipped/行损失/完整性/
  清理门禁；新 FTS 表按 sqlite_master 内省自动归 derived。
- 迁移后按目标 FTS 虚表全量重建（普通内容型按源虚表补内容，外部内容型
  'rebuild'），更新 app_meta 索引代次；失败不阻塞三块迁移、不返回旧/空索引。
- 跨版本两跳 carry 演练 + 旧 report/history 排除兼容。
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from sqlalchemy import create_engine

import models  # noqa: F401 —— 注册新版本全表
from db import Base
from migration.engine import build_plan, is_complete_report, run_migration
from migration.exclusions import LEGACY_ASSISTANT_TABLES
from migration.fts_index import (
    FTS_INDEX_STATE_KEY,
    FtsIndexNeedsRebuild,
    fts_index_status,
    maybe_rebuild_derived_indexes_on_startup,
    rebuild_derived_indexes_for_path,
    require_fts_index_ready,
    search_fts,
)
from models.assistant import (
    AssistantMessage,
    AssistantSession,
    LegacyAssistantBase,
)
from schema_version import db_filename_for

FTS_SHADOW_SUFFIXES = ("_data", "_idx", "_content", "_docsize", "_config")


@pytest.fixture()
def sandbox(tmp_path, monkeypatch):
    from db import Base as _Base  # same object; local alias documents target schema

    root = tmp_path / "data"
    root.mkdir()
    active = root / db_filename_for("0.25")
    se = create_engine(f"sqlite:///{active}")
    _Base.metadata.create_all(se)
    se.dispose()
    monkeypatch.setattr("migration.engine.DATA_ROOT", root)
    monkeypatch.setattr("migration.router.DATA_ROOT", root)
    return root, active


def _seed_core(path: Path, names: tuple[str, ...] = ("Alpha Book", "Beta Book")) -> Path:
    """最小旧版业务库（novels/volumes/chapters/app_meta）。"""
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE novels (id TEXT PRIMARY KEY, user_id TEXT, name TEXT, slug TEXT, "
        "root_path TEXT, current_phase TEXT, status TEXT, total_volumes INTEGER, "
        "total_chapters INTEGER, created_at TIMESTAMP, updated_at TIMESTAMP)"
    )
    conn.execute(
        "CREATE TABLE volumes (id TEXT PRIMARY KEY, novel_id TEXT, volume_no INTEGER, "
        "title TEXT, summary TEXT, chapter_count INTEGER, created_at TIMESTAMP, "
        "updated_at TIMESTAMP)"
    )
    conn.execute(
        "CREATE TABLE chapters (id TEXT PRIMARY KEY, novel_id TEXT, volume_id TEXT, "
        "chapter_no INTEGER, ref TEXT, title TEXT, status TEXT)"
    )
    conn.execute("CREATE TABLE app_meta (key TEXT PRIMARY KEY, value TEXT)")
    conn.execute("INSERT INTO app_meta (key, value) VALUES ('schema_id', 'old_fp')")
    for i, name in enumerate(names):
        conn.execute(
            "INSERT INTO novels (id, user_id, name, slug, root_path, current_phase, "
            "status, total_volumes, total_chapters, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (
                f"n{i}", f"u{i}", name, f"old-{i}", f"./data/old-{i}", "write",
                "active", 1, 0, "2026-01-01 00:00:00", "2026-01-02 00:00:00",
            ),
        )
        conn.execute(
            "INSERT INTO volumes (id, novel_id, volume_no, title, summary, chapter_count, "
            "created_at, updated_at) VALUES (?,?,?,?,?,?,?,?)",
            (f"v{i}", f"n{i}", 1, "第一卷", "概要", 0,
             "2026-01-01 00:00:00", "2026-01-02 00:00:00"),
        )
        conn.execute(
            "INSERT INTO chapters (id, novel_id, volume_id, chapter_no, ref, title, status) "
            "VALUES (?,?,?,?,?,?,?)",
            (f"c{i}-1", f"n{i}", f"v{i}", 1, f"第 {i + 1} 章", f"章节{i}", "draft"),
        )
    conn.commit()
    conn.close()
    return path


def _seed_legacy_assistant(path: Path, *, novel_id: str = "n0") -> Path:
    eng = create_engine(f"sqlite:///{path}")
    LegacyAssistantBase.metadata.create_all(
        eng, tables=[AssistantSession.__table__, AssistantMessage.__table__]
    )
    with eng.begin() as conn:
        conn.execute(AssistantSession.__table__.insert(), [{
            "id": "legacy-session-1", "user_id": "u0", "novel_id": novel_id,
            "thread_key": "tab", "page_cursor": "tab", "grants_json": "{}",
            "compaction_json": "{}", "created_at": "2026-01-01 00:00:00",
            "updated_at": "2026-01-01 00:00:00",
        }])
        conn.execute(AssistantMessage.__table__.insert(), [{
            "id": "legacy-message-1", "session_id": "legacy-session-1",
            "novel_id": novel_id, "seq": 1, "role": "user", "page": "tab",
            "content": "旧助手消息", "payload_json": "{}", "card_kind": "",
            "status": "done", "run_id": "", "tokens_in": 0, "tokens_out": 0,
            "created_at": "2026-01-01 00:01:00",
        }])
    eng.dispose()
    return path


def _install_plain_fts(path: Path, table: str = "novels_fts", *, populate: bool = False) -> Path:
    """未来版本 schema：普通内容型 FTS5 虚表 + novels 同步触发器。"""
    conn = sqlite3.connect(path)
    conn.executescript(
        f'CREATE VIRTUAL TABLE "{table}" USING fts5(title, body);\n'
        f'CREATE TRIGGER "{table}_ai" AFTER INSERT ON novels BEGIN '
        f'INSERT INTO "{table}"(rowid, title, body) '
        "VALUES (new.rowid, new.name, new.slug); END;\n"
        f'CREATE TRIGGER "{table}_ad" AFTER DELETE ON novels BEGIN '
        f'DELETE FROM "{table}" WHERE rowid = old.rowid; END;\n'
    )
    if populate:
        conn.execute(
            f'INSERT INTO "{table}"(rowid, title, body) '
            "SELECT rowid, name, slug FROM novels"
        )
    conn.commit()
    conn.close()
    return path


def _install_external_content_fts(path: Path, table: str = "kb_search_fts_v2") -> Path:
    """外置内容型 FTS5（content=novels）：只靠目标 'rebuild' 全量重建。"""
    conn = sqlite3.connect(path)
    conn.executescript(
        f'CREATE VIRTUAL TABLE "{table}" USING fts5(name, slug, '
        "content='novels', content_rowid='rowid');\n"
        f'CREATE TRIGGER "{table}_ai" AFTER INSERT ON novels BEGIN '
        f'INSERT INTO "{table}"(rowid, name, slug) '
        "VALUES (new.rowid, new.name, new.slug); END;\n"
    )
    conn.commit()
    conn.close()
    return path


def _sqlite_tables(path: Path) -> set[str]:
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        return {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )}
    finally:
        conn.close()


def _copy_db(src: Path, dst: Path) -> Path:
    s = sqlite3.connect(str(src))
    d = sqlite3.connect(str(dst))
    try:
        s.backup(d)
    finally:
        d.close()
        s.close()
    return dst


# ── 旧助手 ORM 隔离 ────────────────────────────────────────────────────────


def test_new_base_metadata_and_create_all_do_not_create_legacy_assistant_tables(sandbox):
    _root, active = sandbox
    base_tables = set(Base.metadata.tables)
    assert set(LEGACY_ASSISTANT_TABLES).isdisjoint(base_tables)
    # 新 agent_* 表在；旧模型仍在独立 legacy metadata 供旧 fixture/importer 使用。
    assert {"agent_sessions", "agent_messages", "agent_threads"} <= base_tables
    assert set(LEGACY_ASSISTANT_TABLES) <= set(LegacyAssistantBase.metadata.tables)
    actual = _sqlite_tables(active)
    assert set(LEGACY_ASSISTANT_TABLES).isdisjoint(actual)
    assert {"agent_sessions", "agent_messages"} <= actual


def test_legacy_assistant_only_source_is_complete_cleanable_and_importer_can_read(
    sandbox, monkeypatch
):
    root, active = sandbox
    src = root / "novel.db"
    _seed_legacy_assistant(src)
    assert _sqlite_tables(src) == set(LEGACY_ASSISTANT_TABLES)

    plan = build_plan(src)
    assert plan["tables"] == []
    assert plan["tables_skipped"] == []
    assert set(LEGACY_ASSISTANT_TABLES) <= set(plan["excluded"]["legacy_tables"])
    assert set(LEGACY_ASSISTANT_TABLES) <= set(plan["excluded"]["tables"])

    rep = run_migration(root, "novel.db", active)
    assert rep["status"] == "ok"
    assert rep["tables"] == []
    assert rep["tables_skipped"] == []
    assert rep["complete"] is True
    assert is_complete_report(rep) is True
    assert set(LEGACY_ASSISTANT_TABLES).isdisjoint(_sqlite_tables(active))

    # 旧助手只读 importer 仍能读旧源（源表没被删/改）。
    from assistant.agent_importer import _read_legacy_db

    raw = _read_legacy_db(src)
    assert raw["sessions"] and raw["messages"]
    assert raw["sessions"][0]["id"] == "legacy-session-1"
    assert not raw["errors"]

    # 清理门禁用同一完整性判定放行该源（排除项不是 skipped/损失）。
    from migration import router

    last = {"source_stamp": "S-LEGACY-ONLY", "report": rep}

    def fake_meta(key: str):
        if key == "migration.last":
            return json.dumps(last)
        return None

    monkeypatch.setattr(router, "_app_meta_value", fake_meta)
    assert router._migrated_stamps() == {"S-LEGACY-ONLY"}

    # 旧 report 兼容：历史 tables_skipped 里的显式排除项（旧助手表）不再否完整；
    # 真正未迁表仍一票否决；历史 tables 里的排除项行损失也不计入。
    old_with_skipped = {
        **rep,
        "tables_skipped": [
            {"table": "assistant_sessions", "reason": "table_retired"},
            {"table": "assistant_messages", "reason": "table_retired"},
        ],
    }
    assert is_complete_report(old_with_skipped) is True
    assert is_complete_report({
        **rep, "tables_skipped": [{"table": "legacy_junk", "reason": "table_retired"}]
    }) is False
    old_with_rows = {
        **rep, "tables": [{"table": "assistant_messages", "rows_missing": 3}],
    }
    assert is_complete_report(old_with_rows) is True


# ── FTS 内省排除与重建 ─────────────────────────────────────────────────────


def test_fts_structures_excluded_and_plain_fts_rebuilt_from_source(sandbox):
    root, active = sandbox
    src = root / "novel.db"
    _seed_core(src, names=("Alpha Book", "Beta Book"))
    _seed_legacy_assistant(src)
    _install_plain_fts(src, "novels_fts", populate=True)
    # 目标模拟「下一版本已声明自己的 FTS 虚表+触发器」。
    _install_plain_fts(active, "novels_fts")
    before = src.read_bytes()

    plan = build_plan(src)
    table_names = {e["table"] for e in plan["tables"]}
    skipped_names = {e["table"] for e in plan["tables_skipped"]}
    assert "novels_fts" not in table_names
    assert set(LEGACY_ASSISTANT_TABLES).isdisjoint(table_names)
    assert "novels_fts" not in skipped_names
    for suffix in FTS_SHADOW_SUFFIXES:
        assert "novels_fts" + suffix not in table_names | skipped_names
    assert set(LEGACY_ASSISTANT_TABLES).isdisjoint(skipped_names)
    assert plan["tables_skipped"] == []
    excluded = plan["excluded"]
    assert "novels_fts" in excluded["derived"]["virtual_tables"]
    assert {"novels_fts" + s for s in FTS_SHADOW_SUFFIXES} <= set(
        excluded["derived"]["shadow_tables"]
    )
    assert {"novels_fts_ai", "novels_fts_ad"} <= set(excluded["derived"]["triggers"])
    assert set(LEGACY_ASSISTANT_TABLES) <= set(excluded["legacy_tables"])
    # 所有读源表清单的消费者共用同一排除结果（schema 体检 / 迁移 probe）。
    from db_lifecycle import inspect_schema, migration_probe

    schema_tables = set(inspect_schema(src) or {})
    probe_tables = set(migration_probe(src).get("tables") or [])
    assert "novels_fts" not in schema_tables | probe_tables
    assert set(LEGACY_ASSISTANT_TABLES).isdisjoint(schema_tables | probe_tables)
    for suffix in FTS_SHADOW_SUFFIXES:
        assert "novels_fts" + suffix not in schema_tables | probe_tables

    rep = run_migration(root, "novel.db", active)
    assert rep["status"] == "ok", rep
    assert rep["tables_skipped"] == []
    assert rep["complete"] is True
    assert is_complete_report(rep) is True
    assert src.read_bytes() == before, "源库字节必须零接触"
    assert "novels_fts" not in {e["table"] for e in rep["tables"]}
    assert rep["derived_index"]["status"] == "ok"
    assert rep["derived_index"]["rebuilt"] == ["novels_fts"]
    assert rep["derived_index"]["generation"] >= 1

    conn = sqlite3.connect(active)
    try:
        assert set(LEGACY_ASSISTANT_TABLES).isdisjoint(_sqlite_tables(active))
        assert conn.execute("SELECT COUNT(*) FROM novels_fts").fetchone()[0] == 2
        hits = search_fts(conn, "novels_fts", "Alpha")
        assert len(hits) == 1 and hits[0]["title"] == "Alpha Book"
        state_raw = conn.execute(
            "SELECT value FROM app_meta WHERE key=?", (FTS_INDEX_STATE_KEY,)
        ).fetchone()[0]
        state = json.loads(state_raw)
        assert state["status"] == "ok"
        assert state["generation"] == rep["derived_index"]["generation"]
        assert fts_index_status(conn)["ready"] is True
        require_fts_index_ready(conn, "novels_fts")
    finally:
        conn.close()


def test_new_fts_table_auto_excluded_and_rebuilt(sandbox):
    root, active = sandbox
    src = root / "novel.db"
    _seed_core(src, names=("Gamma Book",))
    _install_external_content_fts(src, "kb_search_fts_v2")
    _install_external_content_fts(active, "kb_search_fts_v2")

    plan = build_plan(src)
    assert "kb_search_fts_v2" in plan["excluded"]["derived"]["virtual_tables"]
    assert {e["table"] for e in plan["tables_skipped"]} == set()
    assert "kb_search_fts_v2" not in {e["table"] for e in plan["tables"]}
    for suffix in ("_data", "_idx", "_docsize", "_config"):
        assert "kb_search_fts_v2" + suffix in plan["excluded"]["derived"]["shadow_tables"]

    rep = run_migration(root, "novel.db", active)
    assert rep["status"] == "ok" and rep["complete"] is True
    assert rep["tables_skipped"] == []
    assert "kb_search_fts_v2" in rep["derived_index"]["rebuilt"]
    conn = sqlite3.connect(active)
    try:
        hits = search_fts(conn, "kb_search_fts_v2", "Gamma")
        assert len(hits) == 1 and hits[0]["name"] == "Gamma Book"
    finally:
        conn.close()


def test_cross_version_carry_re_excludes_and_rebuilds(sandbox):
    root, active = sandbox
    src = root / "novel.db"
    _seed_core(src, names=("Alpha Book", "Beta Book"))
    _seed_legacy_assistant(src)
    _install_plain_fts(src, "novels_fts", populate=True)
    _install_plain_fts(active, "novels_fts")

    rep1 = run_migration(root, "novel.db", active)
    assert rep1["status"] == "ok" and rep1["complete"] is True

    # 下一版本：以刚 carry 完的库为源，再带进新的目标库（目标同样声明 FTS schema）。
    next_src = root / "v25-carry-source.db"
    _copy_db(active, next_src)
    active2 = root / db_filename_for("0.26")
    se = create_engine(f"sqlite:///{active2}")
    Base.metadata.create_all(se)
    se.dispose()
    _install_plain_fts(active2, "novels_fts")

    rep2 = run_migration(root, next_src.name, active2)
    assert rep2["status"] == "ok", rep2
    assert rep2["tables_skipped"] == []
    assert rep2["complete"] is True
    assert rep2["derived_index"]["status"] == "ok"
    assert set(LEGACY_ASSISTANT_TABLES).isdisjoint(_sqlite_tables(active2))
    conn = sqlite3.connect(active2)
    try:
        assert conn.execute("SELECT COUNT(*) FROM novels_fts").fetchone()[0] == 2
        assert len(search_fts(conn, "novels_fts", "Beta")) == 1
    finally:
        conn.close()


# ── 重建失败 / 未完成不返回旧结果 ──────────────────────────────────────────


def test_rebuild_failure_does_not_block_three_block_migration_or_serve_index(
    sandbox,
):
    root, active = sandbox
    src = root / "novel.db"
    _seed_core(src, names=("Alpha Book",))
    conn = sqlite3.connect(active)
    conn.execute(
        "CREATE VIRTUAL TABLE broken_fts USING fts5("
        "title, content='missing_docs', content_rowid='id')"
    )
    conn.commit()
    conn.close()

    rep = run_migration(root, "novel.db", active)
    # 三块作品/模型配置/角色库不受派生索引失败影响
    assert rep["status"] == "ok"
    assert rep["complete"] is True
    assert rep["book_count_source"] == 1 and rep["book_count_present"] == 1
    assert rep["derived_index"]["ok"] is False
    assert rep["derived_index"]["status"] == "needs_rebuild"
    assert any(f.get("table") == "broken_fts" for f in rep["derived_index"]["failed"])

    conn = sqlite3.connect(active)
    try:
        assert conn.execute("SELECT COUNT(*) FROM novels").fetchone()[0] == 1
        assert fts_index_status(conn)["ready"] is False
        with pytest.raises(FtsIndexNeedsRebuild) as exc_info:
            require_fts_index_ready(conn, "broken_fts")
        assert "重建" in str(exc_info.value)
        with pytest.raises(FtsIndexNeedsRebuild):
            search_fts(conn, "broken_fts", "Alpha")
    finally:
        conn.close()

    # 修复源表后重建成功 → 检索恢复
    conn = sqlite3.connect(active)
    conn.execute("CREATE TABLE missing_docs (id INTEGER PRIMARY KEY, title TEXT)")
    conn.execute("INSERT INTO missing_docs (id, title) VALUES (1, 'Alpha Book')")
    conn.commit()
    conn.close()
    fixed = rebuild_derived_indexes_for_path(active)
    assert fixed["ok"] is True and fixed["status"] == "ok"
    conn = sqlite3.connect(active)
    try:
        hits = search_fts(conn, "broken_fts", "Alpha")
        assert len(hits) == 1 and hits[0]["title"] == "Alpha Book"
        assert fts_index_status(conn)["ready"] is True
    finally:
        conn.close()


def test_fts_without_rebuild_state_never_serves_stale_rows(tmp_path):
    path = tmp_path / "stale.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        "CREATE TABLE docs (id INTEGER PRIMARY KEY, title TEXT);"
        "CREATE VIRTUAL TABLE docs_fts USING fts5(title);"
        "INSERT INTO docs_fts(rowid, title) VALUES (1, 'Old Content');"
    )
    conn.commit()
    # 有可命中的旧行，但没有任何就绪代次 → 门禁必须拒绝，不能返回旧结果。
    assert conn.execute(
        "SELECT COUNT(*) FROM docs_fts WHERE docs_fts MATCH 'Old'"
    ).fetchone()[0] == 1
    assert fts_index_status(conn)["ready"] is False
    with pytest.raises(FtsIndexNeedsRebuild):
        search_fts(conn, "docs_fts", "Old")
    conn.close()

    # 启动入口：无状态即重建并代次 +1；再次启动状态就绪不重复重建。
    first = maybe_rebuild_derived_indexes_on_startup(path)
    assert first["ok"] is True and first["status"] == "ok"
    assert first["generation"] == 1
    second = maybe_rebuild_derived_indexes_on_startup(path)
    assert second["status"] == "ready" and second["generation"] == 1

    conn = sqlite3.connect(path)
    try:
        assert search_fts(conn, "docs_fts", "Old")
    finally:
        conn.close()
