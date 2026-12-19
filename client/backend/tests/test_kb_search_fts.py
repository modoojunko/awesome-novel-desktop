"""c-agent-kb-memory 1.2：FTS5 派生索引（中文/重建/增量/损坏/迁移排除）。"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import uuid
from pathlib import Path

import pytest
from sqlalchemy import create_engine, delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session

import models  # noqa: F401 —— 注册全部模型
from db import Base, async_session
from kb import search_index
from kb.knowledge_service import KnowledgeService
from kb.rebuild_fts import main as rebuild_cli_main
from kb.search_index import (
    KB_FTS_COUNTERS_TABLE,
    KB_FTS_STATE_KEY,
    KB_FTS_TABLE,
    ensure_kb_search_schema_for_path,
    kb_fts_index_status_sync,
    match_expression,
    rebuild_kb_search_index_for_path,
    search_text,
    search_tokens,
)
from migration.engine import build_plan, run_migration
from migration.exclusions import inspect_exclusions
from migration.fts_index import rebuild_derived_indexes_for_path
from models.kb import (
    KbBaselineEntry,
    KbBaselineOverlay,
    KbBookEntry,
    KbEntry,
    KbKnowledgeAlias,
    KbKnowledgeInstance,
    KbLibrary,
)
from schema_version import db_filename_for


def _run(coro):
    return asyncio.run(coro)


def _db_path() -> Path:
    from config import DATABASE_URL

    return Path(DATABASE_URL.split("///", 1)[-1])


@pytest.fixture()
def uid():
    value = "kbft" + uuid.uuid4().hex[:12]
    yield value
    _run(_cleanup(value))


async def _cleanup(user_id: str) -> None:
    async with async_session() as db:
        ids = list((await db.execute(
            select(KbEntry.id).where(KbEntry.user_id == user_id)
        )).scalars().all())
        if ids:
            await db.execute(delete(KbKnowledgeInstance).where(
                KbKnowledgeInstance.knowledge_id.in_(ids)))
            await db.execute(delete(KbKnowledgeAlias).where(
                KbKnowledgeAlias.knowledge_id.in_(ids)))
        await db.execute(delete(KbBookEntry).where(KbBookEntry.user_id == user_id))
        await db.execute(delete(KbBaselineOverlay).where(
            KbBaselineOverlay.user_id == user_id))
        await db.execute(delete(KbBaselineEntry).where(
            KbBaselineEntry.src_key.like(f"{user_id}%")))
        await db.execute(delete(KbEntry).where(KbEntry.user_id == user_id))
        await db.execute(delete(KbLibrary).where(KbLibrary.user_id == user_id))
        await db.commit()


def _entry(user_id: str, title: str, instruction: str, **kw) -> KbEntry:
    return KbEntry(
        user_id=user_id, genre=kw.pop("genre", "都市"), concept=kw.pop("concept", "手法"),
        concept_id="都市:手法", title=title, instruction=instruction,
        payload_json=json.dumps({"instruction": instruction, "scene": "日常"},
                                ensure_ascii=False),
        when_json=kw.pop("when_json", "{}"), rev=1, **kw,
    )


async def _add_entries(
    user_id: str, specs: list[tuple[str, str]], *, session_factory=async_session,
) -> list[str]:
    ids = []
    async with session_factory() as db:
        for title, instruction in specs:
            row = _entry(user_id, title, instruction)
            db.add(row)
            await db.flush()
            ids.append(row.id)
        await db.commit()
    return ids


def _isolated_db(tmp_path: Path):
    """独立临时库：破坏性 FTS 测试不得碰会话级共享测试库。"""
    path = tmp_path / f"kbfts-{uuid.uuid4().hex[:8]}.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{path}")
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async def _init():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    _run(_init())
    return engine, factory, path


def test_中文预分词命中长句(uid):
    # 中文无空格：两字词「雨巷」必须能命中长句（CJK 单字+二元组分词口径）。
    tokens = search_tokens("两人在雨巷中交手")
    assert "雨巷" in tokens and "交手" in tokens
    expr, _ = match_expression("雨巷")
    assert "雨巷" in expr.split(" OR ")

    async def scenario():
        ids = await _add_entries(uid, [
            ("雨巷短打", "两人在雨巷中交手，招式短促凌厉"),
            ("无关条目", "城门口叫卖声此起彼伏，人来人往"),
        ])
        async with async_session() as db:
            svc = KnowledgeService(db, user_id=uid)
            hits = (await svc.search("雨巷")).items
            return ids, [h.entry_id for h in hits]

    ids, hit_ids = _run(scenario())
    assert ids[0] in hit_ids and ids[1] not in hit_ids


def test_重建命令与增量写入可见(uid, capsys):
    async def seed_and_check():
        ids = await _add_entries(uid, [
            ("星火初式", "星火燎原第一式，出招短促"),
        ])
        async with async_session() as db:
            svc = KnowledgeService(db, user_id=uid)
            rebuilt = await svc.rebuild()
            assert rebuilt["ok"] is True and rebuilt["status"] == "ok"
            assert rebuilt["doc_count"] >= 1
            assert rebuilt["generation"] >= 1
            first = await svc.search("星火")
            assert any(h.entry_id == ids[0] for h in first.items)

            # 增量：不手工 rebuild，写入/更新/实例/别名都能被下一条查询看到。
            new_ids = await _add_entries(uid, [("星火新式", "星火燎原新式，借势压腕")])
            new_id = new_ids[0]
            await db.execute(text(
                "UPDATE kb_entries SET instruction = :ins, payload_json = :pj "
                "WHERE id = :id"
            ), {"ins": "换了完全不同的琉璃词句", "id": ids[0],
                "pj": json.dumps({"instruction": "换了完全不同的琉璃词句",
                                  "scene": "日常"}, ensure_ascii=False)})
            await db.commit()
            # 原来的「星火」对该条不再命中；新词命中
            after_old = await svc.search("出招短促")
            assert all(h.entry_id != ids[0] for h in after_old.items)
            after_new = await svc.search("琉璃")
            assert any(h.entry_id == ids[0] for h in after_new.items)
            star_hits = await svc.search("星火")
            assert any(h.entry_id == new_id for h in star_hits.items)
            async with async_session() as db2:
                db2.add(KbKnowledgeInstance(
                    knowledge_id=new_id, text="实例补充：腕底翻出一线寒芒"))
                db2.add(KbKnowledgeAlias(knowledge_id=new_id, alias="压腕绝招"))
                await db2.commit()
            inst_hits = await svc.search("一线寒芒")
            assert any(h.source == "instance" and h.parent_entry_id == new_id
                       for h in inst_hits.items)
            alias_hits = await svc.search("压腕绝招")
            assert any(h.entry_id == new_id for h in alias_hits.items)

            # 删除（归档）后不可检索
            await db.execute(text(
                "UPDATE kb_entries SET status = 'archived' WHERE id = :id"), {"id": new_id}
            )
            await db.commit()
            assert all(h.entry_id != new_id for h in (await svc.search("星火")).items)
            return first.revision

    rev = _run(seed_and_check())

    # 同步 CLI：直接按库文件重建并输出 JSON 回执。
    path = _db_path()
    result = rebuild_kb_search_index_for_path(path)
    assert result["ok"] is True and result["status"] == "ok"
    assert result["generation"] >= 1
    con = sqlite3.connect(path)
    try:
        assert kb_fts_index_status_sync(con)["ready"] is True
    finally:
        con.close()
    rc = rebuild_cli_main(["--db", str(path), "--json"])
    captured = capsys.readouterr()
    payload = json.loads(captured.out.strip())
    assert rc == 0 and payload["ok"] is True
    assert payload["revision"] > rev


def test_索引缺失损坏自动重建(uid, tmp_path):
    engine, factory, _path = _isolated_db(tmp_path)
    try:
        async def seed():
            return await _add_entries(uid, [
                ("雨巷短打", "两人在雨巷中交手，招式短促凌厉"),
                ("城门口", "城门口叫卖声此起彼伏"),
            ], session_factory=factory)

        ids = _run(seed())

        async def scenario():
            async with factory() as db:
                svc = KnowledgeService(db, user_id=uid)
                assert {h.entry_id for h in (await svc.search("雨巷")).items} == {ids[0]}

                # 1) 虚表整张缺失
                await db.execute(text(f"DROP TABLE {KB_FTS_TABLE}"))
                await db.commit()
                hits = (await svc.search("雨巷")).items
                assert [h.entry_id for h in hits] == [ids[0]]

                # 2) shadow _data 被清零：MATCH 可能静默空集，靠 integrity-check 识别
                await db.execute(text(
                    f"UPDATE {KB_FTS_TABLE}_data SET block = zeroblob(length(block))"
                ))
                await db.commit()
                hits = (await svc.search("雨巷")).items
                assert [h.entry_id for h in hits] == [ids[0]]

                # 3) shadow 表整张删除
                await db.execute(text(f"DROP TABLE {KB_FTS_TABLE}_data"))
                await db.commit()
                hits = (await svc.search("雨巷")).items
                assert [h.entry_id for h in hits] == [ids[0]]

                # 4) 状态丢失也自愈
                await db.execute(text(
                    "DELETE FROM app_meta WHERE key = :k"), {"k": KB_FTS_STATE_KEY})
                await db.commit()
                hits = (await svc.search("雨巷")).items
                assert [h.entry_id for h in hits] == [ids[0]]

        _run(scenario())
    finally:
        _run(engine.dispose())


def test_配置shadow损坏后自愈且数据库仍完整(uid, tmp_path):
    """旧版 SQLite 在 _config 缺失/损坏时普通 DROP 也报 vtable constructor failed。

    生产自愈必须能摘掉坏虚表并重建，不能把共享/真实数据库留成 malformed：
    这里用独立临时库模拟，修完检查 integrity_check=ok 且其它表仍可读。
    """
    engine, factory, path = _isolated_db(tmp_path)
    try:
        async def scenario():
            ids = await _add_entries(uid, [
                ("雨巷短打", "两人在雨巷中交手"),
            ], session_factory=factory)
            async with factory() as db:
                svc = KnowledgeService(db, user_id=uid)
                assert [h.entry_id for h in (await svc.search("雨巷")).items] == ids
                # _config 缺失 → 旧 SQLite 上 DROP TABLE 也会 vtable constructor failed
                await db.execute(text(f"DROP TABLE {KB_FTS_TABLE}_config"))
                await db.commit()
                hits = (await svc.search("雨巷")).items
                assert [h.entry_id for h in hits] == ids
                # 恢复后普通 SQL 仍可用
                row = (await db.execute(text("SELECT count(*) FROM app_meta"))).scalar()
                assert row is not None

        _run(scenario())
        con = sqlite3.connect(path)
        try:
            assert con.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            tables = {r[0] for r in con.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'")}
            assert KB_FTS_TABLE in tables
            assert KB_FTS_TABLE + "_config" in tables
        finally:
            con.close()
    finally:
        _run(engine.dispose())


def test_重建失败返回可读错误且不返回旧索引(uid, monkeypatch, tmp_path):
    engine, factory, _path = _isolated_db(tmp_path)
    try:
        async def seed():
            return await _add_entries(uid, [
                ("星火一", "星火燎原第一式"), ("星火二", "星火燎原第二式"),
            ], session_factory=factory)

        ids = _run(seed())

        async def warm():
            async with factory() as db:
                svc = KnowledgeService(db, user_id=uid)
                hits = (await svc.search("星火")).items
                assert {h.entry_id for h in hits} == set(ids)

        _run(warm())

        async def boom(db, domain):
            raise RuntimeError("模拟重建失败")

        monkeypatch.setattr(search_index, "_async_collect_docs", boom)

        from migration.fts_index import FtsIndexNeedsRebuild

        async def failing():
            async with factory() as db:
                svc = KnowledgeService(db, user_id=uid)
                # 强制走整库重建路径（状态丢失），此时注入的收集器会失败。
                await db.execute(text(
                    "DELETE FROM app_meta WHERE key = :k"), {"k": KB_FTS_STATE_KEY})
                await db.commit()
                with pytest.raises(FtsIndexNeedsRebuild) as exc:
                    await svc.search("星火")
                assert "重建" in str(exc.value)
                state_row = (await db.execute(text(
                    "SELECT value FROM app_meta WHERE key = :k"), {"k": KB_FTS_STATE_KEY}
                )).first()
                state = json.loads(state_row[0])
                assert state["status"] == "needs_rebuild"
                assert state["error"]
                # 旧索引已清空：不得有旧行可供返回
                count = (await db.execute(text(
                    f"SELECT COUNT(*) FROM {KB_FTS_TABLE}"))).scalar()
                assert count == 0
                # 再次查询仍是可读错误（不会悄悄返回空列表冒充正常）
                with pytest.raises(FtsIndexNeedsRebuild):
                    await svc.search("星火")

        _run(failing())

        monkeypatch.undo()

        async def recover():
            async with factory() as db:
                svc = KnowledgeService(db, user_id=uid)
                hits = (await svc.search("星火")).items
                assert {h.entry_id for h in hits} == set(ids)
                state_row = (await db.execute(text(
                    "SELECT value FROM app_meta WHERE key = :k"), {"k": KB_FTS_STATE_KEY}
                )).first()
                assert json.loads(state_row[0])["status"] == "ok"

        _run(recover())
    finally:
        _run(engine.dispose())


def test_索引结构内省排除且新FTS表自动排除(uid, tmp_path):
    engine, factory, db_path = _isolated_db(tmp_path)
    try:
        async def warm():
            await _add_entries(uid, [("雨巷短打", "两人在雨巷中交手")],
                               session_factory=factory)
            async with factory() as db:
                await KnowledgeService(db, user_id=uid).search("雨巷")

        _run(warm())
        con = sqlite3.connect(db_path)
        try:
            excluded = inspect_exclusions(con)
        finally:
            con.close()
        assert KB_FTS_TABLE in excluded["derived"]["virtual_tables"]
        for suffix in ("_data", "_idx", "_content", "_docsize", "_config"):
            assert KB_FTS_TABLE + suffix in excluded["derived"]["shadow_tables"]
        assert KB_FTS_COUNTERS_TABLE in excluded["tables"]
        assert KB_FTS_COUNTERS_TABLE in excluded["derived"]["sidecar_tables"]
        assert any(t.startswith("kb_search_trg_account_entries_")
                   for t in excluded["derived"]["triggers"]), "同步触发器应被内省为 derived"

        # 后续版本新增一张任意 FTS5 表（不登记任何名字清单）：自动归 derived。
        future = tmp_path / "future.db"
        con = sqlite3.connect(future)
        try:
            con.executescript(
                "CREATE TABLE docs (id INTEGER PRIMARY KEY, body TEXT);"
                "CREATE VIRTUAL TABLE nextgen_fts USING fts5(body, content='docs', "
                "content_rowid='id');"
                "CREATE TRIGGER docs_ai AFTER INSERT ON docs BEGIN "
                "INSERT INTO nextgen_fts(rowid, body) VALUES (new.id, new.body); END;"
            )
            con.commit()
            from migration.exclusions import inspect_exclusions_from_master
            from migration.fts_index import classify_fts

            rows = [tuple(r) for r in con.execute(
                "SELECT type, name, tbl_name, sql FROM sqlite_master "
                "WHERE type IN ('table', 'trigger')")]
            try:
                table_list = [tuple(r) for r in con.execute("PRAGMA table_list")]
            except sqlite3.DatabaseError:
                table_list = None
            info = classify_fts(rows, table_list)
            assert "nextgen_fts" in info["virtual_tables"]
            assert {"nextgen_fts_data", "nextgen_fts_idx",
                    "nextgen_fts_docsize", "nextgen_fts_config"} <= set(info["shadow_tables"])
            assert "docs_ai" in info["triggers"]
            manifest = inspect_exclusions_from_master(rows, table_list)
            assert "nextgen_fts" in manifest["derived"]["virtual_tables"]
        finally:
            con.close()
    finally:
        _run(engine.dispose())


def _seed_core(path: Path) -> Path:
    """最小旧版业务库（novels/volumes/chapters/app_meta）。"""
    con = sqlite3.connect(path)
    con.executescript(
        "CREATE TABLE novels (id TEXT PRIMARY KEY, user_id TEXT, name TEXT, slug TEXT, "
        "root_path TEXT, current_phase TEXT, status TEXT, total_volumes INTEGER, "
        "total_chapters INTEGER, created_at TIMESTAMP, updated_at TIMESTAMP);"
        "CREATE TABLE volumes (id TEXT PRIMARY KEY, novel_id TEXT, volume_no INTEGER, "
        "title TEXT, summary TEXT, chapter_count INTEGER, created_at TIMESTAMP, "
        "updated_at TIMESTAMP);"
        "CREATE TABLE chapters (id TEXT PRIMARY KEY, novel_id TEXT, volume_id TEXT, "
        "chapter_no INTEGER, ref TEXT, title TEXT, status TEXT);"
        "CREATE TABLE app_meta (key TEXT PRIMARY KEY, value TEXT);"
    )
    con.execute("INSERT INTO app_meta (key, value) VALUES ('schema_id', 'old_fp')")
    con.execute(
        "INSERT INTO novels (id, user_id, name, slug, root_path, current_phase, "
        "status, total_volumes, total_chapters, created_at, updated_at) "
        "VALUES ('n0','u0','Carry Book','old-0','./data/old-0','write','active',1,0,"
        "'2026-01-01 00:00:00','2026-01-02 00:00:00')"
    )
    con.execute(
        "INSERT INTO volumes (id, novel_id, volume_no, title, summary, chapter_count, "
        "created_at, updated_at) VALUES ('v0','n0',1,'第一卷','概要',0,"
        "'2026-01-01 00:00:00','2026-01-02 00:00:00')"
    )
    con.commit()
    con.close()
    return path


def test_跨版本carry排除旧索引并从源表全量重建(tmp_path, monkeypatch):
    root = tmp_path / "data"
    root.mkdir()
    active = root / db_filename_for("0.25")
    engine = create_engine(f"sqlite:///{active}")
    Base.metadata.create_all(engine)
    engine.dispose()
    monkeypatch.setattr("migration.engine.DATA_ROOT", root)
    monkeypatch.setattr("migration.router.DATA_ROOT", root)

    src = root / "novel.db"
    _seed_core(src)

    # 旧版源库：当前模型的 KB 表 + 两张源条目 + 一份旧 FTS（含一条不在源表的陈旧行）
    kb_tables = [
        KbEntry.__table__, KbKnowledgeInstance.__table__, KbKnowledgeAlias.__table__,
        KbBookEntry.__table__, KbBaselineEntry.__table__, KbBaselineOverlay.__table__,
    ]
    src_engine = create_engine(f"sqlite:///{src}")
    Base.metadata.create_all(src_engine, tables=kb_tables)
    with Session(src_engine) as s:
        s.add(KbEntry(
            user_id="carry-user", genre="都市", concept="手法",
            concept_id="都市:手法", title="迁移雨巷条目",
            instruction="两人在雨巷中交手，招式短促凌厉",
            payload_json="{}", when_json="{}", rev=1,
        ))
        s.add(KbEntry(
            user_id="carry-user", genre="都市", concept="手法",
            concept_id="都市:手法", title="迁移星火条目",
            instruction="星火燎原第一式，借势压腕",
            payload_json="{}", when_json="{}", rev=1,
        ))
        s.add(KbBaselineEntry(
            entry_id="carry-base-1", src_key="carry-base-key", pack_version=1,
            genre="都市", concept="手法", title="迁移基线",
            instruction="剑光冷如霜雪，招招逼人", payload_json="{}", when_json="{}",
        ))
        s.commit()
    src_engine.dispose()

    # 源库已带旧 FTS/状态/触发器（上一版本产物）
    ensure_kb_search_schema_for_path(src)
    rebuilt = rebuild_kb_search_index_for_path(src)
    assert rebuilt["ok"] is True
    con = sqlite3.connect(src)
    con.execute(
        f"INSERT INTO {KB_FTS_TABLE} (doc_key, entry_id, source, user_id, title, "
        "summary, when_json, payload_json, rev, src_kind, src_key, overlaid, "
        "updated_at, raw_text, search_text) VALUES "
        "('stale:old-index-only', 'stale-entry', 'account', 'carry-user', '陈旧旧索引', "
        "'不该被搬运的旧索引行', '{}', '{}', 1, 'manual', '', 0, '', "
        "'陈旧旧索引', ?)",
        (search_text("陈旧旧索引残留"),),
    )
    con.commit()
    con.close()
    # 源表新增一行但源 FTS 尚未更新：迁移后必须从源表重建出它（而不是复用旧索引）。
    src_engine = create_engine(f"sqlite:///{src}")
    with Session(src_engine) as s:
        s.add(KbEntry(
            user_id="carry-user", genre="都市", concept="手法",
            concept_id="都市:手法", title="迁移晚到条目",
            instruction="晚到的独特词藻琥珀出现在源表",
            payload_json="{}", when_json="{}", rev=1,
        ))
        s.commit()
    src_engine.dispose()

    plan = build_plan(src)
    assert KB_FTS_TABLE in plan["excluded"]["derived"]["virtual_tables"]
    assert KB_FTS_COUNTERS_TABLE in plan["excluded"]["tables"]
    for suffix in ("_data", "_idx", "_content", "_docsize", "_config"):
        assert KB_FTS_TABLE + suffix in plan["excluded"]["derived"]["shadow_tables"]
    assert any(t.startswith("kb_search_trg_") for t in plan["excluded"]["derived"]["triggers"])
    all_plan_tables = {e["table"] for e in plan["tables"]} | {
        e["table"] for e in plan["tables_skipped"]
    }
    assert not any(t.startswith(KB_FTS_TABLE) for t in all_plan_tables)
    assert plan["tables_skipped"] == []

    rep = run_migration(root, "novel.db", active)
    assert rep["status"] == "ok", rep
    assert rep["complete"] is True
    assert rep["tables_skipped"] == []
    assert KB_FTS_TABLE not in {e["table"] for e in rep["tables"]}

    # 目标迁移完成后按源表重建（模拟应用启动的 ensure + 通用 FTS 门禁 rebuild）。
    ensure_kb_search_schema_for_path(active)
    after = rebuild_derived_indexes_for_path(active)
    assert after["ok"] is True and after["status"] == "ok"
    assert KB_FTS_TABLE in after["rebuilt"]

    con = sqlite3.connect(active)
    try:
        status = kb_fts_index_status_sync(con)
        assert status["ready"] is True and status["status"] == "ok"
        hits = con.execute(
            f"SELECT entry_id, title FROM {KB_FTS_TABLE} "
            "WHERE " + KB_FTS_TABLE + " MATCH ?",
            (match_expression("雨巷")[0],),
        ).fetchall()
        assert any(r[1] == "迁移雨巷条目" for r in hits)
        late = con.execute(
            f"SELECT entry_id, title FROM {KB_FTS_TABLE} "
            "WHERE " + KB_FTS_TABLE + " MATCH ?",
            (match_expression("琥珀")[0],),
        ).fetchall()
        assert any(r[1] == "迁移晚到条目" for r in late), "迁移后必须从源表重建"
        stale = con.execute(
            f"SELECT COUNT(*) FROM {KB_FTS_TABLE} WHERE doc_key = 'stale:old-index-only'"
        ).fetchone()[0]
        assert stale == 0, "旧索引内容不得污染目标"
        # 目标触发器重建且计数表从零开始（源计数器不随搬运）
        trig = con.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE type='trigger' "
            "AND name LIKE 'kb_search_trg_%'"
        ).fetchone()[0]
        assert trig == 18
        counters = dict(con.execute(
            f"SELECT key, value FROM {KB_FTS_COUNTERS_TABLE}").fetchall())
        assert counters.get("account") == 0
        # baseline 域也重建出来了
        base_hit = con.execute(
            f"SELECT COUNT(*) FROM {KB_FTS_TABLE} WHERE source = 'baseline' "
            "AND doc_key LIKE 'baseline:%'"
        ).fetchone()[0]
        assert base_hit == 1
    finally:
        con.close()
