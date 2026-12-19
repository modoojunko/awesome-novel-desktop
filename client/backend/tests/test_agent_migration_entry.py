"""c-agent-runtime-sqlite 3.2：迁移入口的助手数据集成（三块 + 助手，同一次点击）。

覆盖：候选契约不变/助手告知独立且不被 snooze/acked 抑制；start 一次跑三块+助手；
仅 JSONL/仅旧 DB/并存；书缺失 pending；助手部分失败/抛异常不阻塞三块；attempt
记录与重试关联/真实计数/未完成项；刷新/重启/重读；无旧数据；源保留与清理门槛；
无第四块/无助手专用触发端点。
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

import config
import db as db_module
import models  # noqa: F401 —— 注册 Base.metadata 全部表
from assistant import agent_migration_entry_service as entry
from assistant.agent_importer import import_legacy_assistant_data as real_import
from auth_local import middleware as auth_middleware
from db import Base
from main import app
from migration import router
from models.assistant import AssistantMessage, AssistantSession, BookDecision
from models.project import Novel
from schema_version import app_version

# 旧库文件名：解析出版本 0.24（CLIENT_VERSION=0.25）。
OLD = "novel-v0.24.db"


# ── 夹具 ────────────────────────────────────────────────────────────


def _new_async_engine(path: Path):
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{path}",
        poolclass=NullPool,
        connect_args={"check_same_thread": False},
    )

    @event.listens_for(engine.sync_engine, "connect")
    def _pragma(dbapi_connection, _connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA busy_timeout=15000")
        cursor.close()

    return engine


class Env:
    def __init__(self, root: Path, db_path: Path, factory):
        self.root = root
        self.db_path = db_path
        self.factory = factory
        self.client = TestClient(app)
        self._engine = None

    def close(self) -> None:
        self.client.close()

    def run(self, coro):
        return asyncio.run(coro)

    def db(self, factory=None):
        return (factory or self.factory)()

    def set_factory(self, factory) -> None:
        """模拟重启/重连：换一条新的 AsyncSession 工厂。"""
        self.factory = factory

    async def rows(self, model):
        async with self.factory() as db:
            from sqlalchemy import select

            return list((await db.scalars(select(model))).all())

    async def add_novel(self, novel_id: str, user_id: str = "u1"):
        async with self.factory() as db:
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


@pytest.fixture()
def env(tmp_path, monkeypatch):
    root = tmp_path / "data"
    root.mkdir()
    db_path = tmp_path / "target.db"

    engine = _new_async_engine(db_path)

    async def _create():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    asyncio.run(_create())
    factory = async_sessionmaker(engine, expire_on_commit=False)

    monkeypatch.setattr(db_module, "async_session", factory)
    monkeypatch.setattr(config, "DATABASE_URL", f"sqlite+aiosqlite:///{db_path}")
    monkeypatch.setattr(router, "DATA_ROOT", root)

    # config.json = 本地当前账号（与 account_router 同源）。
    cfg = root / "config.json"
    cfg.write_text(json.dumps({"username": "u1"}), encoding="utf-8")
    monkeypatch.setattr(auth_middleware, "CONFIG_FILE", str(cfg))

    e = Env(root, db_path, factory)
    e._engine = engine
    yield e
    e.close()


# ── 旧源夹具 ────────────────────────────────────────────────────────


def _old_db(
    root: Path,
    name: str = OLD,
    *,
    book_id: str = "b1",
    user_id: str = "u1",
    with_assistant_tables: bool = False,
    sessions: tuple[dict, ...] = (),
    messages: tuple[dict, ...] = (),
    decisions: tuple[dict, ...] = (),
) -> Path:
    """最小旧库：novels/volumes/chapters/app_meta +（可选）旧助手三表。"""
    path = root / name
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
    conn.execute(
        "INSERT INTO app_meta (key, value) VALUES ('schema_id', 'old_fp_should_not_migrate')"
    )
    conn.execute(
        "INSERT INTO app_meta (key, value) VALUES ('other_key', 'pollution')"
    )
    conn.execute(
        "INSERT INTO novels (id, user_id, name, slug, root_path, current_phase, status, "
        "total_volumes, total_chapters, created_at, updated_at) VALUES "
        "(?,?,?,?,?,?,?,?,?,?,?)",
        (
            book_id, user_id, "旧书", "old-book", f"./data/old-{book_id}", "write",
            "active", 1, 0, "2026-01-01 00:00:00", "2026-01-02 00:00:00",
        ),
    )
    conn.execute(
        "INSERT INTO volumes (id, novel_id, volume_no, title, summary, chapter_count, "
        "created_at, updated_at) VALUES (?,?,?,?,?,?,?,?)",
        (
            f"{book_id}-v1", book_id, 1, "第一卷", "概要", 0,
            "2026-01-01 00:00:00", "2026-01-02 00:00:00",
        ),
    )
    conn.commit()
    conn.close()

    if with_assistant_tables or sessions or messages or decisions:
        eng = create_engine(f"sqlite:///{path}")
        Base.metadata.create_all(
            eng,
            tables=[
                AssistantSession.__table__,
                AssistantMessage.__table__,
                BookDecision.__table__,
            ],
        )
        with eng.begin() as c:
            if sessions:
                c.execute(AssistantSession.__table__.insert(), list(sessions))
            if messages:
                c.execute(AssistantMessage.__table__.insert(), list(messages))
            if decisions:
                c.execute(BookDecision.__table__.insert(), list(decisions))
        eng.dispose()
    return path


def _legacy_session(
    sid: str,
    *,
    novel_id: str = "b1",
    user_id: str = "u1",
    thread_key: str = "tab",
) -> dict:
    return {
        "id": sid,
        "user_id": user_id,
        "novel_id": novel_id,
        "thread_key": thread_key,
        "page_cursor": "",
        "grants_json": "{}",
        "compaction_json": "{}",
        "created_at": "2026-01-01 10:00:00",
        "updated_at": "2026-01-01 10:00:00",
    }


def _legacy_message(
    mid: str,
    sid: str,
    *,
    novel_id: str = "b1",
) -> dict:
    return {
        "id": mid,
        "session_id": sid,
        "novel_id": novel_id,
        "seq": 1,
        "role": "user",
        "page": "",
        "content": "hi",
        "payload_json": "{}",
        "card_kind": "",
        "status": "done",
        "run_id": "",
        "tokens_in": 0,
        "tokens_out": 0,
        "created_at": "2026-01-01 10:00:01",
    }


def _write_session_jsonl(
    root: Path,
    sid: str,
    *,
    novel_id: str = "b1",
    user_id: str = "u1",
    thread_key: str = "tab",
) -> Path:
    folder = root / "sessions" / novel_id
    folder.mkdir(parents=True, exist_ok=True)
    meta = {
        "type": "meta",
        "id": sid,
        "user_id": user_id,
        "novel_id": novel_id,
        "thread_key": thread_key,
        "page_cursor": "",
        "grants": {},
        "compaction": {},
        "created_at": "2026-01-01 10:00:00",
        "updated_at": "2026-01-01 10:00:00",
    }
    msg = {
        "type": "msg",
        "session_id": sid,
        "novel_id": novel_id,
        "id": f"{sid}-m1",
        "seq": 1,
        "role": "user",
        "page": "",
        "content": "hi",
        "payload": {},
        "card_kind": "",
        "status": "done",
        "run_id": "",
        "tokens_in": 0,
        "tokens_out": 0,
        "created_at": "2026-01-01 10:00:01",
    }
    path = folder / f"20260101__{thread_key}__{sid}.jsonl"
    path.write_text(
        json.dumps(meta, ensure_ascii=False) + "\n"
        + json.dumps(msg, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return path


def _write_decision_jsonl(root: Path, novel_id: str, decision_id: str) -> Path:
    root = root / "decisions"
    root.mkdir(parents=True, exist_ok=True)
    path = root / f"{novel_id}.jsonl"
    row = {
        "id": decision_id,
        "novel_id": novel_id,
        "decision": "决定",
        "reason": "原因",
        "created_at": "2026-01-01 10:00:02",
    }
    path.write_text(json.dumps(row, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


# ── HTTP 辅助 ───────────────────────────────────────────────────────


def _candidates(client: TestClient) -> dict:
    r = client.get("/api/backup/db-migration/candidates")
    assert r.status_code == 200, r.text
    return r.json()["data"]


def _assistant(client: TestClient, **params) -> dict:
    r = client.get("/api/backup/db-migration/assistant", params=params)
    assert r.status_code == 200, r.text
    return r.json()["data"]


def _start(client: TestClient, filename: str = OLD) -> dict:
    r = client.post(
        "/api/backup/db-migration/start", json={"source_filename": filename}
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["code"] == 0, body
    return body["data"]


def _wait_done(client: TestClient, timeout: float = 20.0) -> dict:
    deadline = time.time() + timeout
    data: dict = {}
    while time.time() < deadline:
        r = client.get("/api/backup/db-migration/status")
        assert r.status_code == 200, r.text
        data = r.json()["data"]
        if data.get("state") in ("done", "error"):
            break
        time.sleep(0.05)
    assert data.get("state") == "done", data
    return data


# ── 候选/告知契约 ───────────────────────────────────────────────────


def test_assistant_notice_is_independent_and_not_a_fourth_block(env):
    _old_db(env.root)  # 只有作品，无助手数据
    data = _candidates(env.client)
    items = data["candidates"]
    assert [c["filename"] for c in items] == [OLD]
    # 三块既有候选契约仍在：recommended 挂 manifest，三块计数可核对。
    rec = next(c for c in items if c["recommended"])
    manifest = rec["manifest"]
    assert manifest["books_total"] == 1
    assert manifest["configs_total"] == 0
    assert manifest["library_total"] == 0
    # 助手不是第四块：不在 candidates 列表里、候选项没有助手选择字段。
    assert all("assistant" not in json.dumps(c, ensure_ascii=False) for c in items)
    assert "assistant_migration" in data

    am = data["assistant_migration"]
    assert am["state"] == "not_migrated"
    assert am["has_records"] is False and am["latest"] is None and am["total"] == 0
    assert am["has_legacy_data"] is False
    assert am["sources"]["markers"] == []
    assert am["sources"]["jsonl"]["present"] is False

    # 有 JSONL 旧源但尚无记录 → 仍是 not_migrated（不伪造成功），源探测为真。
    _write_session_jsonl(env.root, "s-json")
    am2 = _candidates(env.client)["assistant_migration"]
    assert am2["state"] == "not_migrated"
    assert am2["has_records"] is False
    assert am2["has_legacy_data"] is True
    assert am2["sources"]["markers"] == ["jsonl"]
    assert am2["sources"]["jsonl"]["session_file_count"] == 1


def test_no_legacy_data_start_records_no_legacy_data(env):
    _old_db(env.root)
    _start(env.client)
    status = _wait_done(env.client)
    assert status["report"]["status"] == "ok"
    am = status["assistant_migration"]
    assert am["state"] == "no_legacy_data"
    latest = am["latest"]
    assert latest["status"] == "no_legacy_data"
    assert latest["conversation_count"] == 0
    assert latest["memory_count"] == 0
    assert latest["decision_count"] == 0
    assert latest["profile_count"] == 0
    assert latest["unfinished_count"] == 0
    assert latest["error_message"] is None
    assert latest["legacy_version"] == "0.24"
    assert latest["target_version"] == app_version()
    assert latest["source_retained"] is False
    assert am["has_legacy_data"] is False

    again = _assistant(env.client)
    assert again["state"] == "no_legacy_data"
    assert again["total"] == 1
    assert again["records"][0]["id"] == latest["id"]
    assert again["records"][0]["unfinished_json"] == "[]"


# ── 仅 JSONL / 仅旧 DB / 并存 ──────────────────────────────────────


def test_jsonl_only_start_imports_in_same_click(env):
    _old_db(env.root)
    _write_session_jsonl(env.root, "s-json")
    _write_decision_jsonl(env.root, "b1", "d-json")
    data = _start(env.client)
    assert data["assistant_migration"]["state"] == "not_migrated"  # 立即快照，随后轮询
    status = _wait_done(env.client)
    assert status["report"]["status"] == "ok"
    assert status["report"]["book_count_migrated"] == 1

    am = status["assistant_migration"]
    latest = am["latest"]
    assert status["report"]["assistant_migration"]["latest"]["id"] == latest["id"]
    assert latest["status"] == "succeeded"
    assert latest["conversation_count"] == 1
    assert latest["decision_count"] == 1
    assert latest["unfinished_count"] == 0
    assert latest["error_message"] is None
    assert latest["retry_of_record_id"] is None
    assert latest["source_retained"] is True
    assert latest["legacy_version"] == "0.24"
    assert latest["target_version"] == app_version()
    assert am["has_legacy_data"] is True
    assert "jsonl" in am["sources"]["markers"]
    assert am["sources"]["jsonl"]["session_file_count"] == 1
    assert am["sources"]["jsonl"]["decision_file_count"] == 1
    assert am["import_report"]["imported"]["sessions"] == 1
    assert am["import_report"]["imported"]["decisions"] == 1
    # 三块计数与助手计数分离，可分别核对
    assert status["report"]["book_count_migrated"] == 1
    assert latest["conversation_count"] == 1


def test_legacy_db_only_source_readonly_and_imported(env):
    old = _old_db(
        env.root,
        with_assistant_tables=True,
        sessions=(
            _legacy_session("s-db", thread_key="tab-db"),
            _legacy_session("s-other", novel_id="b-other", thread_key="tab-other"),
        ),
        messages=(
            _legacy_message("m-db", "s-db"),
            _legacy_message("m-other", "s-other", novel_id="b-other"),
        ),
    )
    before = old.read_bytes()
    _start(env.client)
    status = _wait_done(env.client)
    assert status["report"]["status"] == "ok"
    am = status["assistant_migration"]
    latest = am["latest"]
    assert latest["status"] == "pending_books"  # b-other 书未迁入 → 待补迁
    assert latest["conversation_count"] == 1  # 只有 b1 的 session 真正新增
    assert latest["unfinished_count"] >= 1
    assert latest["source_retained"] is True
    assert "legacy_db" in am["sources"]["markers"]
    db_items = am["sources"]["legacy_db"]
    assert [d["filename"] for d in db_items] == [OLD]
    assert db_items[0]["has_assistant_data"] is True
    assert db_items[0]["session_count"] == 2
    pending_items = [
        i for i in latest["unfinished"] if i.get("category") == "pending"
    ]
    assert pending_items and any(
        i["reason"] == "novel_not_migrated" for i in pending_items
    )
    assert old.read_bytes() == before, "旧源必须只读不变"


def test_both_sources_imported_together(env):
    _old_db(
        env.root,
        with_assistant_tables=True,
        sessions=(_legacy_session("s-db", thread_key="tab-db"),),
        messages=(_legacy_message("m-db", "s-db"),),
    )
    _write_session_jsonl(env.root, "s-json", thread_key="tab-json")
    _write_decision_jsonl(env.root, "b1", "d-json")
    _start(env.client)
    status = _wait_done(env.client)
    am = status["assistant_migration"]
    latest = am["latest"]
    assert latest["status"] == "succeeded"
    assert latest["conversation_count"] == 2
    assert latest["decision_count"] == 1
    assert set(am["sources"]["markers"]) == {"jsonl", "legacy_db"}
    assert latest["unfinished_count"] == 0
    assert am["import_report"]["source_counts"]["jsonl_sessions"] == 1
    assert am["import_report"]["source_counts"]["legacy_db_sessions"] == 1


# ── 书缺失 pending、重试、清理门槛 ──────────────────────────────────


def test_pending_book_retry_records_attempts_and_blocks_cleanup(env):
    _old_db(
        env.root,
        sessions=(
            _legacy_session("s1", thread_key="tab1"),
            _legacy_session("s2", novel_id="b-missing", thread_key="tab2"),
        ),
        messages=(
            _legacy_message("m1", "s1"),
            _legacy_message("m2", "s2", novel_id="b-missing"),
        ),
    )
    _start(env.client)
    status = _wait_done(env.client)
    assert status["report"]["status"] == "ok"
    first = _assistant(env.client)
    first_latest = first["latest"]
    assert first_latest["status"] == "pending_books"
    assert first_latest["conversation_count"] == 1
    assert first_latest["pending_count"] == 1
    assert first_latest["attempt_seq"] == 1
    assert first_latest["retry_of_record_id"] is None
    p_items = [i for i in first_latest["unfinished"] if i.get("category") == "pending"]
    assert p_items and p_items[0]["kind"] == "session"
    assert p_items[0]["source_id"] == "s2"
    assert p_items[0]["reason"] == "novel_not_migrated"
    assert first_latest["source_retained"] is True

    # 助手待补迁：三块完成也不进待删/清理/归档（旧源校验通过前不删）。
    r = env.client.get("/api/backup/db-migration/retention")
    assert r.status_code == 200
    assert r.json()["data"]["items"] == []
    r = env.client.post(
        "/api/backup/db-migration/cleanup", json={"filenames": [OLD]}
    )
    assert r.json()["data"]["deleted"] == []
    assert OLD in r.json()["data"]["refused"]
    assert (env.root / OLD).exists()
    r = env.client.post(
        "/api/backup/db-migration/archive", json={"filenames": [OLD]}
    )
    assert r.json()["data"]["archived"] == []
    assert (env.root / OLD).exists()

    # 书补迁后再次从既有入口点击迁移（重试）→ 只导新增项，关联上一条记录。
    env.run(env.add_novel("b-missing"))
    _start(env.client)
    _wait_done(env.client)
    after = _assistant(env.client)
    assert after["total"] == 2
    latest = after["latest"]
    assert latest["attempt_seq"] == 2
    assert latest["status"] == "succeeded"
    assert latest["retry_of_record_id"] == first_latest["id"]
    assert latest["conversation_count"] == 1  # s2 新增；s1 已存在不重复计数
    assert latest["unfinished_count"] == 0
    assert [r["id"] for r in after["records"]] == [latest["id"], first_latest["id"]]
    # 重试成功后清理门槛放行（既有清理白名单恢复）。
    r = env.client.get("/api/backup/db-migration/retention")
    items = r.json()["data"]["items"]
    assert [i["filename"] for i in items] == [OLD]
    r = env.client.post(
        "/api/backup/db-migration/cleanup", json={"filenames": [OLD]}
    )
    assert r.json()["data"]["deleted"] == [OLD]
    assert not (env.root / OLD).exists()


# ── 助手部分失败/抛异常不阻塞三块 ──────────────────────────────────


def test_assistant_partial_failure_does_not_block_three_blocks(env):
    _old_db(env.root)
    _write_session_jsonl(env.root, "s-good", thread_key="tab-good")
    _write_session_jsonl(env.root, "s-bad", thread_key="tab-bad", user_id="")
    _start(env.client)
    status = _wait_done(env.client)
    assert status["report"]["status"] == "ok"
    assert status["report"]["book_count_migrated"] == 1
    am = status["assistant_migration"]
    latest = am["latest"]
    assert latest["status"] == "partial_failed"
    assert latest["conversation_count"] == 1
    assert latest["unfinished_count"] >= 1
    assert latest["unfinished_count"] == len(latest["unfinished"])
    for item in latest["unfinished"]:
        assert {"kind", "source_id", "reason"} <= set(item)
    parsed = json.loads(latest["unfinished_json"])
    assert parsed == latest["unfinished"]
    assert any(i["reason"].startswith("attribution_incomplete") for i in parsed)
    assert latest["error_message"] is None
    assert latest["source_retained"] is True


def test_assistant_exception_marks_failed_keeps_source_and_retry_links(env, monkeypatch):
    old = _old_db(env.root)
    _write_session_jsonl(env.root, "s1")
    before_db = old.read_bytes()
    session_path = env.root / "sessions" / "b1"
    before_jsonl = {
        p.name: p.read_bytes() for p in session_path.rglob("*.jsonl")
    }

    def _boom(*args, **kwargs):
        raise entry.LegacySourceChangedError("旧助手源在导入期间发生变化，请回滚后重试")

    monkeypatch.setattr(entry, "import_legacy_assistant_data", _boom)
    _start(env.client)
    status = _wait_done(env.client)
    # 三块仍成功、可用；助手记录 failed；不宣称整体成功。
    assert status["report"]["status"] == "ok"
    assert status["report"]["book_count_migrated"] == 1
    am = status["assistant_migration"]
    latest = am["latest"]
    assert latest["status"] == "failed"
    assert "旧助手源在导入期间发生变化" in latest["error_message"]
    assert latest["conversation_count"] == 0
    assert latest["source_retained"] is True
    assert am["retryable"] is True
    assert old.read_bytes() == before_db
    assert {
        p.name: p.read_bytes() for p in session_path.rglob("*.jsonl")
    } == before_jsonl

    # 解除故障后再从既有入口点击一次 = 重试；新 attempt 关联失败记录并成功。
    monkeypatch.setattr(
        entry,
        "import_legacy_assistant_data",
        real_import,
    )
    _start(env.client)
    _wait_done(env.client)
    after = _assistant(env.client)
    assert after["total"] == 2
    retry = after["latest"]
    assert retry["attempt_seq"] == 2
    assert retry["status"] == "succeeded"
    assert retry["retry_of_record_id"] == latest["id"]
    assert retry["conversation_count"] == 1
    assert after["records"][1]["status"] == "failed"


# ── 抑制标志不影响记录/告知；刷新重启永久可读 ──────────────────────


def test_snooze_ack_dismiss_do_not_hide_assistant_records(env):
    _old_db(env.root)
    _write_session_jsonl(env.root, "s1")
    _start(env.client)
    _wait_done(env.client)
    before = _assistant(env.client)
    assert before["state"] == "succeeded"

    r = env.client.post(
        "/api/backup/db-migration/dismiss", json={"filename": OLD}
    )
    assert r.status_code == 200 and r.json()["code"] == 0, r.text
    r = env.client.post(
        "/api/backup/db-migration/receipt-ack", json={"filename": OLD}
    )
    assert r.status_code == 200 and r.json()["code"] == 0, r.text

    after = _assistant(env.client)
    assert after["total"] == before["total"]
    assert after["latest"]["id"] == before["latest"]["id"]
    assert after["state"] == "succeeded"
    cands = _candidates(env.client)
    assert cands["candidates"][0]["suppressed"] is True
    assert cands["candidates"][0]["receipt_acked"] is True
    am = cands["assistant_migration"]
    assert am["state"] == "succeeded"
    assert am["latest"]["id"] == before["latest"]["id"]


def test_records_survive_restart_and_new_session(env):
    _old_db(env.root)
    _write_session_jsonl(env.root, "s1")
    _start(env.client)
    _wait_done(env.client)
    before = _assistant(env.client)
    assert before["latest"]["status"] == "succeeded"
    assert "unfinished_json" in before["latest"]
    assert before["latest"]["legacy_version"] == "0.24"
    assert before["latest"]["target_version"] == app_version()

    # 模拟重启：新 engine/session maker，同一库文件；新 TestClient 重读。
    new_engine = _new_async_engine(env.db_path)
    new_factory = async_sessionmaker(new_engine, expire_on_commit=False)
    env.set_factory(new_factory)
    import db as dbm

    # 让服务读取用新工厂（monkeypatch 在本用例期间仍生效在 db.async_session）。
    dbm.async_session = new_factory
    try:
        client2 = TestClient(app)
        again = _assistant(client2)
        assert again["total"] == before["total"]
        assert again["latest"]["id"] == before["latest"]["id"]
        assert again["latest"]["conversation_count"] == 1
        assert again["records"][0]["unfinished_json"] == before["records"][0]["unfinished_json"]
        st = client2.get("/api/backup/db-migration/status").json()["data"]
        assert st["assistant_migration"]["latest"]["id"] == before["latest"]["id"]
        client2.close()
    finally:
        # monkeypatch 会自动还原 db.async_session；这里只收新的 engine。
        asyncio.run(new_engine.dispose())


def test_assistant_status_in_progress_is_visible(env, monkeypatch):
    _old_db(env.root)
    _write_session_jsonl(env.root, "s-slow")
    orig = entry.import_legacy_assistant_data

    async def _slow(*args, **kwargs):
        await asyncio.sleep(1.2)
        return await orig(*args, **kwargs)

    monkeypatch.setattr(entry, "import_legacy_assistant_data", _slow)
    _start(env.client)
    saw_in_progress = False
    deadline = time.time() + 10
    while time.time() < deadline:
        st = env.client.get("/api/backup/db-migration/status").json()["data"]
        am = st.get("assistant_migration") or {}
        if am.get("state") == "in_progress":
            latest = am["latest"]
            assert latest["status"] == "in_progress"
            assert latest["finished_at"] is None
            assert latest["conversation_count"] == 0
            saw_in_progress = True
            break
        if st.get("state") in ("done", "error"):
            break
        time.sleep(0.02)
    assert saw_in_progress, "status 应能看到助手迁移 in_progress 记录"
    status = _wait_done(env.client)
    latest = status["assistant_migration"]["latest"]
    assert latest["status"] == "succeeded"
    assert latest["finished_at"] is not None


# ── 一次迁移同时带三块既有数据与助手数据 ─────────────────────────────


def test_one_migration_carries_all_three_blocks_and_assistant(env):
    from sqlalchemy import create_engine, select

    from models.api_config import ApiConfig
    from models.character_library import CharacterLibrary

    old = _old_db(env.root)
    con = sqlite3.connect(old)
    con.execute(
        "CREATE TABLE api_configs (id TEXT PRIMARY KEY, user_id TEXT, name TEXT, "
        "vendor TEXT, api_format TEXT, base_url TEXT, api_key TEXT, models TEXT, "
        "status TEXT, created_at TEXT)"
    )
    con.execute(
        "INSERT INTO api_configs VALUES "
        "('cfg-all', 'u1', '旧版模型配置', 'deepseek', 'openai', "
        "'https://example.invalid', '', '[]', 'active', '2026-01-01')"
    )
    con.commit()
    con.close()

    old_engine = create_engine(f"sqlite:///{old}")
    CharacterLibrary.__table__.create(old_engine)
    with old_engine.begin() as c:
        c.execute(
            CharacterLibrary.__table__.insert(),
            [
                {
                    "id": "lib-all",
                    "user_id": "u1",
                    "name": "旧版角色卡",
                    "aliases": "[]",
                    "role": "主角",
                    "genre": "都市",
                    "kind": "",
                    "persona": "",
                    "dossier": "{}",
                    "cog": "{}",
                    "src_kind": "manual",
                    "src_ref": "",
                    "src_character_id": "",
                    "src_novel_name": "",
                    "rev": 1,
                }
            ],
        )
    old_engine.dispose()
    _write_session_jsonl(env.root, "s-all-blocks", thread_key="tab-all")

    # 既有三块候选契约/计数保持：作品、模型配置、角色库都真实计数；助手不在候选里。
    data = _candidates(env.client)
    assert [c["filename"] for c in data["candidates"]] == [OLD]
    manifest = data["candidates"][0]["manifest"]
    assert manifest["books_total"] == 1
    assert manifest["configs_total"] == 1
    assert manifest["library_total"] == 1
    assert all("assistant" not in json.dumps(c, ensure_ascii=False)
               for c in data["candidates"])
    assert "assistant_migration" in data

    _start(env.client)
    status = _wait_done(env.client)
    report = status["report"]
    assert report["status"] == "ok"
    assert report["book_count_migrated"] == 1
    rows = {e["table"]: e for e in report["tables"]}
    assert rows["api_configs"]["rows_inserted"] == 1
    assert rows["character_library"]["rows_inserted"] == 1
    latest = status["assistant_migration"]["latest"]
    assert latest["status"] == "succeeded"
    assert latest["conversation_count"] == 1
    assert status["report"]["book_count_migrated"] == 1  # 三块计数与助手计数分离

    async def _check_target():
        async with env.factory() as db:
            config = await db.get(ApiConfig, "cfg-all")
            library = await db.get(CharacterLibrary, "lib-all")
            books = list((await db.scalars(select(Novel))).all())
            return config, library, books

    config, library, books = env.run(_check_target())
    assert config is not None and config.user_id == "u1"
    assert library is not None and library.name == "旧版角色卡"
    assert {b.id for b in books} >= {"b1"}


# ── 维护 fence：迁移中有活动 run ────────────────────────────────────


def test_migration_fence_cancels_active_run_blocks_submit_and_releases(
    env, monkeypatch
):
    from assistant import agent_queue_service as queue
    from assistant import agent_repository as repo
    from models.agent_runtime import (
        AgentInbox,
        AgentMaintenanceFence,
        AgentRun,
    )

    _old_db(env.root)
    _write_session_jsonl(env.root, "s-mig-fence")

    async def _seed():
        async with env.factory() as db:
            db.add(
                Novel(
                    id="n-active",
                    user_id="u1",
                    name="迁移期间活动书",
                    slug="active-book",
                    root_path="projects/n-active",
                )
            )
            await db.flush()
            first = await queue.enqueue_input_for_thread(
                db,
                user_id="u1",
                novel_id="n-active",
                thread_key="tab",
                request_id="mig-active-1",
            )
            second = await queue.enqueue_input_for_thread(
                db,
                user_id="u1",
                novel_id="n-active",
                thread_key="tab",
                request_id="mig-active-2",
            )
            await db.commit()
            assert first.run is not None
            assert second.run is None
            return first.run.id, second.item.id

    run_id, queued_id = env.run(_seed())

    orig = entry.import_legacy_assistant_data

    async def _slow(*args, **kwargs):
        await asyncio.sleep(1.0)
        return await orig(*args, **kwargs)

    monkeypatch.setattr(entry, "import_legacy_assistant_data", _slow)
    _start(env.client)

    saw_in_progress = False
    deadline = time.time() + 10
    while time.time() < deadline:
        st = env.client.get("/api/backup/db-migration/status").json()["data"]
        am = st.get("assistant_migration") or {}
        if am.get("state") == "in_progress":
            saw_in_progress = True
            break
        if st.get("state") in ("done", "error"):
            break
        time.sleep(0.02)
    assert saw_in_progress, "应在助手迁移进行中观察到活动 fence"

    async def _during():
        async with env.factory() as db:
            fence = await repo.get_active_maintenance_fence(db, "user", "u1")
            run = await db.get(AgentRun, run_id)
            item = await db.get(AgentInbox, queued_id)
            return fence, run, item

    fence, run, item = env.run(_during())
    assert fence is not None and fence.kind == "assistant_migration"
    assert fence.status == "active"
    assert run is not None and run.status == "cancelled"
    assert run.status_reason == "assistant_migration"
    assert item.status == "queued" and item.maintenance_generation != fence.generation

    async def _blocked_submit():
        from sqlalchemy import func, select

        async with env.factory() as db:
            inbox_before = await db.scalar(
                select(func.count()).select_from(AgentInbox)
            )
            run_before = await db.scalar(select(func.count()).select_from(AgentRun))
            with pytest.raises(queue.QueueMaintenanceBlockedError) as exc:
                await queue.enqueue_input_for_thread(
                    db,
                    user_id="u1",
                    novel_id="n-active",
                    thread_key="tab",
                    request_id="mig-blocked",
                )
            await db.rollback()
            inbox_after = await db.scalar(
                select(func.count()).select_from(AgentInbox)
            )
            run_after = await db.scalar(select(func.count()).select_from(AgentRun))
            return (
                exc.value.kind,
                inbox_before,
                inbox_after,
                run_before,
                run_after,
            )

    kind, inbox_before, inbox_after, run_before, run_after = env.run(
        _blocked_submit()
    )
    assert kind == "assistant_migration"
    assert inbox_after == inbox_before
    assert run_after == run_before

    status = _wait_done(env.client)
    assert status["assistant_migration"]["latest"]["status"] == "succeeded"

    async def _after():
        from sqlalchemy import select

        async with env.factory() as db:
            active = await repo.get_active_maintenance_fence(db, "user", "u1")
            fences = list(
                (
                    await db.scalars(
                        select(AgentMaintenanceFence).where(
                            AgentMaintenanceFence.scope_type == "user",
                            AgentMaintenanceFence.scope_id == "u1",
                            AgentMaintenanceFence.kind == "assistant_migration",
                        )
                    )
                ).all()
            )
            item_after = await db.get(AgentInbox, queued_id)
            run_after = await db.get(AgentRun, run_id)
            return active, fences, item_after, run_after

    active, fences, item_after, run_after = env.run(_after())
    assert active is None
    assert len(fences) == 1 and fences[0].status == "released"
    assert item_after.status == "queued"
    assert item_after.maintenance_generation == fences[0].generation
    assert run_after.status == "cancelled"


def test_migration_fence_released_when_job_fails(env, monkeypatch):
    import migration.engine as migration_engine
    from assistant import agent_repository as repo
    from models.agent_runtime import AgentMaintenanceFence

    _old_db(env.root)
    _write_session_jsonl(env.root, "s-mig-fail")

    def _boom(*_args, **_kwargs):
        raise RuntimeError("simulated migration job failure")

    monkeypatch.setattr(migration_engine, "run_migration", _boom)
    _start(env.client)

    deadline = time.time() + 10
    state: dict = {}
    while time.time() < deadline:
        st = env.client.get("/api/backup/db-migration/status").json()["data"]
        state = st
        if st.get("state") in ("done", "error"):
            break
        time.sleep(0.02)
    assert state.get("state") == "error", state

    async def _check():
        from sqlalchemy import select

        async with env.factory() as db:
            active = await repo.get_active_maintenance_fence(db, "user", "u1")
            fences = list(
                (
                    await db.scalars(
                        select(AgentMaintenanceFence).where(
                            AgentMaintenanceFence.scope_type == "user",
                            AgentMaintenanceFence.scope_id == "u1",
                        )
                    )
                ).all()
            )
            return active, fences

    active, fences = env.run(_check())
    assert active is None
    assert len(fences) == 1 and fences[0].status == "released"
    assert fences[0].kind == "assistant_migration"


# ── 无第四块/无助手专用触发入口 ────────────────────────────────────


def test_no_assistant_trigger_endpoint_and_candidate_signature(env):
    _old_db(env.root)
    schema = app.openapi()
    paths = [p for p in schema["paths"] if "db-migration" in p and "assistant" in p]
    assert paths == ["/api/backup/db-migration/assistant"]
    assert set(schema["paths"]["/api/backup/db-migration/assistant"]) == {"get"}
    # 既有触发入口仍是 start（唯一）；不存在助手专用 start/retry 端点。
    for p in schema["paths"]:
        if "db-migration" in p and "assistant" in p:
            assert "post" not in schema["paths"][p]
    r = env.client.post("/api/backup/db-migration/assistant", json={})
    assert r.status_code == 405
    # candidates 的既有顶层键仍在，assistant 单独挂载（不混入候选项）。
    data = _candidates(env.client)
    assert {"candidates", "quarantined", "current_version"} <= set(data)
    assert isinstance(data["candidates"], list)
    assert "assistant_migration" in data
