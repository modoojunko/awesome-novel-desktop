"""c-agent-client-sync 2.1/2.2/2.5：同步读侧 HTTP 契约测试。

覆盖：snapshot（current/显式会话/历史分页/known cursor→snapshot_required）、
session durable events（过滤暂态帧/分页/稠密游标）、scope 事件（user/book/thread）、
book scope 多路复用数据集、overview、新路由注册与真实登录鉴权、跨用户隔离、
以及所有读端点无写副作用。
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

import db as db_module
import main as main_module
import models  # noqa: F401 — 注册 Base.metadata 全部表
from assistant import agent_queue_service as queue
from assistant import agent_repository as repo
from assistant import agent_sync_contract as contract
from assistant import agent_sync_service as sync_service
from auth_local import service
from auth_local.middleware import get_current_user
from db import Base
from main import app
from models.agent_runtime import (
    AgentEvent,
    AgentInbox,
    AgentRun,
    AgentScopeEvent,
    AgentThread,
)
from models.project import Novel

SYNC_PREFIX = "/api/assistant/v2"
SNAPSHOT_URL = f"{SYNC_PREFIX}/books/n1/threads/tab/snapshot"
HISTORY_URL = f"{SYNC_PREFIX}/books/n1/threads/tab/history"
OVERVIEW_URL = f"{SYNC_PREFIX}/books/n1/overview"
EVENTS_URL = f"{SYNC_PREFIX}/sessions/{{session_id}}/events"


def _run(coro):
    return asyncio.run(coro)


def _t(second: int = 0) -> datetime:
    return datetime(2026, 1, 1, 12, 0, 0) + timedelta(seconds=second)


def _write_cfg(env, **updates) -> dict:
    cfg = json.loads(env.config_path.read_text(encoding="utf-8"))
    cfg.update(updates)
    service.save_local_config(cfg)
    service._reset_config_cache()
    return cfg


@pytest.fixture()
def env(tmp_path, monkeypatch):
    db_path = tmp_path / "agent_sync_api.db"
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_path}",
        poolclass=NullPool,
        connect_args={"check_same_thread": False},
    )

    async def _create():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    _run(_create())
    factory = async_sessionmaker(engine, expire_on_commit=False)
    # follow 路由每次轮询用 db.async_session 新开短连接；其它读路由走 get_db override。
    monkeypatch.setattr(db_module, "async_session", factory)

    data_root = tmp_path / "data"
    data_root.mkdir()
    config_path = data_root / "config.json"
    monkeypatch.setattr(service, "CONFIG_DIR", str(data_root))
    monkeypatch.setattr(service, "CONFIG_FILE", str(config_path))
    monkeypatch.setattr(
        __import__("auth_local.middleware", fromlist=["CONFIG_FILE"]),
        "CONFIG_FILE",
        str(config_path),
    )
    service._reset_config_cache()
    service.save_local_config(
        {
            "pc_hash": "pc-sync-test",
            "pc_name": "TestPC",
            "device_secret": "device-secret-test",
            "api_key": "sk-test",
            "api_base_url": "https://api.deepseek.com/anthropic",
            "api_model": "deepseek-v4-flash",
            "token": "tok-u1",
            "username": "u1",
            "tier": "yearly",
            "expires_at": "2030-01-01",
            "last_login_at": datetime.now(UTC).isoformat(),
            "server_api": "",
            "portal_url": "",
            "deletion_pending": False,
            "entitlement": None,
        }
    )
    current = {"id": "u1"}

    async def override_get_db():
        async with factory() as session:
            yield session

    async def override_user():
        return {"id": current["id"]}

    previous_db = app.dependency_overrides.get(db_module.get_db)
    previous_user = app.dependency_overrides.get(get_current_user)
    app.dependency_overrides[db_module.get_db] = override_get_db
    app.dependency_overrides[get_current_user] = override_user
    client = TestClient(app)
    namespace = SimpleNamespace(
        client=client,
        factory=factory,
        engine=engine,
        current=current,
        config_path=config_path,
        data_root=data_root,
    )
    try:
        yield namespace
    finally:
        client.close()
        if previous_db is None:
            app.dependency_overrides.pop(db_module.get_db, None)
        else:
            app.dependency_overrides[db_module.get_db] = previous_db
        if previous_user is None:
            app.dependency_overrides.pop(get_current_user, None)
        else:
            app.dependency_overrides[get_current_user] = previous_user
        _run(engine.dispose())


async def _seed_novel(factory, *, user: str = "u1", novel: str = "n1") -> None:
    async with factory() as db:
        db.add(
            Novel(
                id=novel,
                user_id=user,
                name=f"书-{novel}",
                slug=novel,
                root_path=f"/tmp/{novel}",
            )
        )
        await db.commit()


async def _seed_session(
    factory,
    *,
    user: str = "u1",
    novel: str = "n1",
    thread: str = "tab",
    make_current: bool = True,
    page_cursor: str = "",
    second: int = 1,
) -> str:
    async with factory() as db:
        row = await repo.create_session(
            db,
            user_id=user,
            novel_id=novel,
            thread_key=thread,
            make_current=make_current,
            page_cursor=page_cursor,
            now=_t(second),
        )
        await db.commit()
        return row.id


async def _append_event(
    factory,
    session_id: str,
    event_type: str,
    payload: dict | None = None,
    *,
    run_id: str | None = None,
    user: str = "u1",
) -> int:
    async with factory() as db:
        row = await repo.append_event(
            db,
            session_id,
            event_type=event_type,
            payload_json=payload or {},
            run_id=run_id,
            user_id=user,
        )
        await db.commit()
        return int(row.id)


# ── snapshot ────────────────────────────────────────────────────────


async def _seed_snapshot_bundle(factory):
    await _seed_novel(factory)
    async with factory() as db:
        archived = await repo.create_session(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            make_current=False,
            page_cursor="vol:1",
            now=_t(0),
        )
        current = await repo.create_session(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            make_current=True,
            now=_t(1),
        )
        for idx in range(1, 6):
            await repo.append_message(
                db,
                current.id,
                role="user" if idx % 2 else "assistant",
                kind="chat",
                content=f"message-{idx}",
                payload_json={"index": idx},
                user_id="u1",
            )
        await repo.set_thread_state(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            model_override="model-x",
            thinking_override={"budget": 2048},
        )
        await db.commit()
        return archived.id, current.id


def test_snapshot_http_current_pagination_alias_and_snapshot_required(env):
    archived_id, current_id = _run(_seed_snapshot_bundle(env.factory))
    url = SNAPSHOT_URL

    r = env.client.get(url)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["kind"] == "thread_snapshot"
    assert body["snapshot_required"] is False and body["reason"] is None
    snap = body["snapshot"]
    assert snap["current_session_id"] == current_id
    assert snap["session"]["id"] == current_id
    assert snap["session"]["read_only"] is False
    assert snap["read_only"] is False
    assert [m["seq"] for m in snap["messages"]] == [1, 2, 3, 4, 5]
    assert snap["messages_page"]["has_more"] is False
    assert snap["messages_page"]["latest_seq"] == 5
    assert body["cursor"] == snap["last_event_cursor"]
    assert body["scope_cursors"]["user"]["scope_type"] == "user"
    assert body["scope_cursors"]["book"]["scope_id"] == "n1"
    assert body["scope_cursors"]["thread"]["scope_id"] == "n1:tab"
    assert snap["thread"]["state"]["model_override"] == "model-x"
    assert snap["thread"]["state"]["thinking_override"] == {"budget": 2048}
    assert snap["thread"]["queue_state"] == "queued"
    # snapshot service 聚合字段原样透传（不丢 read 模型）
    for key in (
        "active_run",
        "active_attempt",
        "queue",
        "pending_approvals",
        "approval_history",
        "session_interactions",
        "pending_interactions",
        "artifacts",
        "artifacts_page",
        "context_capacity",
        "grants",
        "account_state",
        "history_sessions",
        "scope_versions",
        "scopes",
        "maintenance",
    ):
        assert key in snap, key
    capacity = snap["context_capacity"]
    assert isinstance(capacity, dict)
    assert capacity["window"] > 0
    assert capacity["estimated_tokens"] > 0
    assert 0 <= capacity["pct"] <= 100
    assert "should_compact" in capacity

    # 显式归档会话：只读
    r = env.client.get(url, params={"session_id": archived_id})
    assert r.status_code == 200, r.text
    archived_snap = r.json()["snapshot"]
    assert archived_snap["session"]["id"] == archived_id
    assert archived_snap["read_only"] is True
    assert archived_snap["session"]["read_only"] is True

    # messages_before_seq / messages_after_seq / limit 分页
    r = env.client.get(url, params={"messages_before_seq": 4, "limit": 2})
    assert r.status_code == 200, r.text
    before = r.json()["snapshot"]
    assert [m["seq"] for m in before["messages"]] == [2, 3]
    assert before["messages_page"]["has_more"] is True
    r = env.client.get(url, params={"messages_after_seq": 2, "limit": 2})
    assert r.status_code == 200, r.text
    after = r.json()["snapshot"]
    assert [m["seq"] for m in after["messages"]] == [3, 4]
    assert after["messages_page"]["has_more"] is True
    assert after["messages_page"]["next_after_seq"] == 4
    r = env.client.get(url, params={"limit": 2})
    assert len(r.json()["snapshot"]["messages"]) == 2
    r = env.client.get(url, params={"limit": 2, "message_limit": 3})
    assert r.status_code == 400
    r = env.client.get(
        url, params={"messages_before_seq": 2, "messages_after_seq": 2}
    )
    assert r.status_code == 400
    r = env.client.get(url, params={"known_session_cursor": "not-json"})
    assert r.status_code == 400

    # known session cursor 越界/缺口 -> snapshot_required（不返回断片）
    r = env.client.get(
        url,
        params={
            "known_session_cursor": json.dumps(
                {"session_id": current_id, "session_seq": 99}
            )
        },
    )
    body = r.json()
    assert body["snapshot_required"] is True
    assert body["snapshot"] is None and body["cursor"] is None
    assert body["reason"] == "session_cursor_stale"
    r = env.client.get(url, params={"known_session_seq": 99})
    assert r.json()["snapshot_required"] is True
    assert r.json()["reason"] == "session_cursor_stale"
    # known scope 版本超前 -> scope_cursor_stale
    r = env.client.get(
        url, params={"known_scope_versions": json.dumps({"book": 999})}
    )
    body = r.json()
    assert body["snapshot_required"] is True
    assert body["reason"] == "scope_cursor_stale"
    r = env.client.get(url, params={"known_user_seq": 999})
    assert r.json()["snapshot_required"] is True
    assert r.json()["reason"] == "scope_cursor_stale"
    # known scope 结构非法 -> 400
    r = env.client.get(
        url, params={"known_scope_versions": json.dumps({"bogus": 1})}
    )
    assert r.status_code == 400

    # 带当前合法游标/版本 -> 正常 snapshot（客户端恢复路径）
    latest = snap["last_event_cursor"]["session_seq"]
    r = env.client.get(
        url,
        params={
            "known_session_cursor": json.dumps(
                {"session_id": current_id, "session_seq": latest}
            ),
            "known_scope_versions": json.dumps(snap["scope_versions"]),
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["snapshot_required"] is False
    assert r.json()["snapshot"]["current_session_id"] == current_id


# ── session events ──────────────────────────────────────────────────


def test_session_events_dense_pagination_durable_filter_and_snapshot_required(env):
    async def _seed():
        await _seed_novel(env.factory)
        sid = await _seed_session(env.factory)
        await _append_event(env.factory, sid, "run.started", {"status": "running"})
        await _append_event(env.factory, sid, "assistant.thinking", {"text": "想"})
        await _append_event(env.factory, sid, "assistant.text_delta", {"text": "字"})
        await _append_event(env.factory, sid, "assistant.message", {"message_id": "m1"})
        await _append_event(env.factory, sid, "assistant.attempt_settled", {"attempt_id": "a1"})
        await _append_event(env.factory, sid, "run.terminal", {"status": "completed"})
        return sid

    sid = _run(_seed())
    url = EVENTS_URL.format(session_id=sid)

    r = env.client.get(url, params={"after_seq": 0, "limit": 2})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["kind"] == "session_events"
    assert [e["session_seq"] for e in body["events"]] == [1, 4]
    assert [e["type"] for e in body["events"]] == ["run.started", "assistant.message"]
    assert body["has_more"] is True
    assert body["next_after_seq"] == 4
    assert body["latest_seq"] == 6
    assert body["snapshot_required"] is False
    assert body["cursor"] == {"session_id": sid, "session_seq": 4}
    first = body["events"][0]
    # envelope 固定字段
    assert first["kind"] == "session_event"
    assert first["session_id"] == sid
    assert first["session_seq"] == 1
    assert isinstance(first["global_id"], int)
    assert first["run_id"] is None
    assert first["type"] == "run.started"
    assert first["payload"] == {"status": "running"}
    assert first["created_at"] is not None
    assert first["durable"] is True
    assert first["cursor"] == {"session_id": sid, "session_seq": 1}
    # 暂态帧不在默认 durable 页里
    assert all(e["type"] not in ("assistant.thinking", "assistant.text_delta") for e in body["events"])

    r = env.client.get(url, params={"after_seq": 4, "limit": 10})
    body = r.json()
    assert [e["session_seq"] for e in body["events"]] == [5, 6]
    assert all(e["durable"] for e in body["events"])
    assert body["has_more"] is False
    assert body["next_after_seq"] == 6
    r = env.client.get(url, params={"after_seq": 6})
    assert r.json()["events"] == []
    assert r.json()["snapshot_required"] is False
    assert r.json()["next_after_seq"] == 6

    # include_transient=true：原始回放（带 durable 标记区分）
    r = env.client.get(url, params={"after_seq": 0, "include_transient": "true"})
    body = r.json()
    assert [e["session_seq"] for e in body["events"]] == [1, 2, 3, 4, 5, 6]
    assert [e["durable"] for e in body["events"]] == [True, False, False, True, True, True]
    assert body["include_transient"] is True

    # 越界游标 -> snapshot_required
    r = env.client.get(url, params={"after_seq": 99})
    body = r.json()
    assert body["snapshot_required"] is True
    assert body["events"] == []
    assert body["reason"] == "session_cursor_stale"

    # 中间有真实缺口（删除一条 durable 事件）-> 不静默跳段
    async def _delete_middle():
        async with env.factory() as db:
            row = await db.scalar(
                select(AgentEvent).where(
                    AgentEvent.session_id == sid, AgentEvent.session_seq == 4
                )
            )
            await db.delete(row)
            await db.commit()

    _run(_delete_middle())
    r = env.client.get(url, params={"after_seq": 3})
    body = r.json()
    assert body["snapshot_required"] is True
    assert body["reason"] == "session_cursor_stale"
    assert body["events"] == []

    # 已清空会话：任何旧游标/新游标都要求重取快照（session_cleared）
    async def _clear():
        async with env.factory() as db:
            await repo.mark_session_cleared(db, sid, user_id="u1")
            await db.commit()

    _run(_clear())
    r = env.client.get(url, params={"after_seq": 0})
    body = r.json()
    assert body["snapshot_required"] is True
    assert body["reason"] == "session_cleared"
    assert body["events"] == []


def test_session_events_unknown_cross_user_and_negative_params(env):
    _run(_seed_novel(env.factory))
    sid = _run(_seed_session(env.factory, make_current=True))
    r = env.client.get(EVENTS_URL.format(session_id="no-such-session"))
    assert r.status_code == 404
    r = env.client.get(EVENTS_URL.format(session_id=sid), params={"after_seq": -1})
    assert r.status_code == 422
    r = env.client.get(EVENTS_URL.format(session_id=sid), params={"limit": 0})
    assert r.status_code == 422

    env.current["id"] = "u2"
    r = env.client.get(EVENTS_URL.format(session_id=sid))
    assert r.status_code == 404
    env.current["id"] = "u1"
    assert env.client.get(EVENTS_URL.format(session_id=sid)).status_code == 200


# ── scope 事件 + book 多路复用数据集 ─────────────────────────────────


async def _seed_scope_data(factory):
    await _seed_novel(factory)
    await _seed_novel(factory, user="u2", novel="n2")
    async with factory() as db:
        await repo.get_or_create_thread(db, "u1", "n1", "tab")
        await repo.get_or_create_thread(db, "u1", "n1", "chat")
        await repo.append_scope_event(
            db,
            scope_type="user",
            scope_id="u1",
            event_type="user.profile_paused_changed",
            payload_json={"paused": True},
        )
        await repo.append_scope_event(
            db,
            scope_type="user",
            scope_id="u1",
            event_type="user.profile_paused_changed",
            payload_json={"paused": False},
        )
        await repo.append_scope_event(
            db,
            scope_type="book",
            scope_id="n1",
            event_type="grants.changed",
            payload_json={"tier": "allow_book"},
        )
        await repo.append_thread_scope_event(
            db,
            novel_id="n1",
            thread_key="tab",
            event_type="thread.queue_state_changed",
            payload_json={"queue_state": "paused", "queue_reason": "user_stop"},
        )
        await repo.append_thread_scope_event(
            db,
            novel_id="n1",
            thread_key="tab",
            event_type="thread.queue_changed",
            payload_json={"action": "pause"},
        )
        await repo.append_thread_scope_event(
            db,
            novel_id="n1",
            thread_key="chat",
            event_type="thread.current_session_changed",
            payload_json={"session_id": "s-chat"},
        )
        await db.commit()


def test_scope_events_user_book_thread_and_book_dataset(env):
    _run(_seed_scope_data(env.factory))

    # user scope（隐式当前登录用户）
    r = env.client.get(f"{SYNC_PREFIX}/scopes/user/events", params={"limit": 1})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["kind"] == "scope_events"
    assert body["scope_type"] == "user" and body["scope_id"] == "u1"
    assert body["events"][0]["type"] == "user.profile_paused_changed"
    assert body["events"][0]["scope_seq"] == 1
    assert body["events"][0]["payload"] == {"paused": True}
    assert body["events"][0]["durable"] is True
    assert body["events"][0]["cursor"] == {
        "scope_type": "user",
        "scope_id": "u1",
        "scope_seq": 1,
    }
    assert body["has_more"] is True and body["next_after_seq"] == 1
    assert body["latest_seq"] == 2 and body["version"] == 2
    r = env.client.get(
        f"{SYNC_PREFIX}/scopes/user/events", params={"after_seq": 1}
    )
    assert [e["scope_seq"] for e in r.json()["events"]] == [2]

    # book scope
    r = env.client.get(
        f"{SYNC_PREFIX}/books/n1/scopes/book/events", params={"after_seq": 0}
    )
    body = r.json()
    assert body["scope_type"] == "book" and body["scope_id"] == "n1"
    assert [e["type"] for e in body["events"]] == ["grants.changed"]
    assert body["events"][0]["global_id"] > 0
    assert body["events"][0]["session_id"] is None
    assert body["latest_seq"] == 1

    # thread scope（thread_key 与 scope_id 双标识）
    r = env.client.get(
        f"{SYNC_PREFIX}/books/n1/scopes/thread/tab/events",
        params={"after_seq": 0, "limit": 10},
    )
    body = r.json()
    assert body["scope_type"] == "thread"
    assert body["scope_id"] == "n1:tab"
    assert body["thread_key"] == "tab"
    assert [e["scope_seq"] for e in body["events"]] == [1, 2]
    assert all(e["thread_key"] == "tab" for e in body["events"])
    assert body["latest_seq"] == 2

    # scope 游标越界 -> snapshot_required（不返回断片）
    r = env.client.get(
        f"{SYNC_PREFIX}/books/n1/scopes/thread/tab/events",
        params={"after_seq": 99},
    )
    body = r.json()
    assert body["snapshot_required"] is True
    assert body["reason"] == "scope_cursor_stale"
    assert body["events"] == []

    # 2.5 多路复用数据集：版本 + 各 scope 增量
    cursors = {"user": 1, "book": 0, "threads": {"tab": 1, "chat": 1}}
    r = env.client.get(
        f"{SYNC_PREFIX}/books/n1/scopes/events",
        params={"cursors": json.dumps(cursors)},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["kind"] == "book_scope_dataset"
    assert body["snapshot_required"] is False
    assert body["scope_versions"] == {
        "user": 2,
        "book": 1,
        "threads": {"tab": 2, "chat": 1},
    }
    by_key = {}
    for entry in body["scopes"]:
        key = entry["scope_type"] if entry["scope_type"] != "thread" else f"thread:{entry['thread_key']}"
        by_key[key] = entry
    assert set(by_key) == {"user", "book", "thread:tab", "thread:chat"}
    assert [e["scope_seq"] for e in by_key["user"]["events"]] == [2]
    assert by_key["user"]["after_seq"] == 1 and by_key["user"]["next_after_seq"] == 2
    assert [e["scope_seq"] for e in by_key["book"]["events"]] == [1]
    assert [e["scope_seq"] for e in by_key["thread:tab"]["events"]] == [2]
    assert by_key["thread:chat"]["events"] == []
    assert by_key["thread:chat"]["next_after_seq"] == 1
    assert body["has_more"] is False

    # 某个 scope 过期：该 scope snapshot_required，其它 scope 仍可读
    r = env.client.get(
        f"{SYNC_PREFIX}/books/n1/scopes/events",
        params={"cursors": json.dumps({"user": 99})},
    )
    body = r.json()
    assert body["snapshot_required"] is True
    assert body["reason"] == "scope_cursor_stale"
    user_entry = next(e for e in body["scopes"] if e["scope_type"] == "user")
    assert user_entry["snapshot_required"] is True
    assert user_entry["events"] == []
    book_entry = next(e for e in body["scopes"] if e["scope_type"] == "book")
    assert book_entry["snapshot_required"] is False
    assert len(book_entry["events"]) == 1

    # 客户端带了已不可见线程的非零游标 -> thread_cursor_stale
    r = env.client.get(
        f"{SYNC_PREFIX}/books/n1/scopes/events",
        params={"cursors": json.dumps({"threads": {"ghost": 5}})},
    )
    body = r.json()
    assert body["snapshot_required"] is True
    assert body["reason"] == "thread_cursor_stale"
    r = env.client.get(
        f"{SYNC_PREFIX}/books/n1/scopes/events", params={"cursors": "not-json"}
    )
    assert r.status_code == 400

    # 跨用户：看不到 u1 的书 scope / 数据集；自己的 user scope 互不影响
    env.current["id"] = "u2"
    assert (
        env.client.get(f"{SYNC_PREFIX}/books/n1/scopes/book/events").status_code
        == 404
    )
    assert (
        env.client.get(f"{SYNC_PREFIX}/books/n1/scopes/events").status_code == 404
    )
    assert (
        env.client.get(
            f"{SYNC_PREFIX}/books/n1/scopes/thread/tab/events"
        ).status_code
        == 404
    )
    r = env.client.get(f"{SYNC_PREFIX}/scopes/user/events")
    assert r.status_code == 200
    assert r.json()["scope_id"] == "u2"
    assert r.json()["events"] == []
    env.current["id"] = "u1"
    # 未登录 scope 用户不对书校验；未知线程 404
    assert (
        env.client.get(
            f"{SYNC_PREFIX}/books/n1/scopes/thread/nope/events"
        ).status_code
        == 404
    )


# ── overview ────────────────────────────────────────────────────────


async def _seed_overview(factory):
    await _seed_novel(factory)
    async with factory() as db:
        s1 = await repo.create_session(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            make_current=True,
            now=_t(1),
        )
        s2 = await repo.create_session(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="chat",
            make_current=True,
            now=_t(2),
        )
        run = await repo.create_run(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            session_id=s1.id,
            status="running",
            now=_t(10),
        )
        await repo.enqueue_inbox_item(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            session_id=s1.id,
            request_id="q-1",
            payload_json={"text": "later", "prose_text": "secret"},
            status="queued",
            now=_t(11),
        )
        await queue.sync_thread_queue_state(
            db, user_id="u1", novel_id="n1", thread_key="tab", now=_t(12)
        )
        await repo.enqueue_inbox_item(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="chat",
            session_id=s2.id,
            request_id="q-2",
            payload_json={"text": "paused"},
            status="paused",
            status_reason="user_stop",
            now=_t(13),
        )
        await queue.sync_thread_queue_state(
            db, user_id="u1", novel_id="n1", thread_key="chat", now=_t(14)
        )
        await db.commit()
        return run.id, s1.id, s2.id


def test_overview_across_threads_queue_run_current_and_scope_versions(env):
    run_id, s1, s2 = _run(_seed_overview(env.factory))
    r = env.client.get(OVERVIEW_URL)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["kind"] == "book_overview"
    assert body["snapshot_required"] is False
    overview = body["overview"]
    threads = {t["thread_key"]: t for t in overview["threads"]}
    assert set(threads) == {"tab", "chat"}
    tab = threads["tab"]
    assert tab["active_run"]["id"] == run_id
    assert tab["active_run"]["status"] == "running"
    assert tab["queue_state"] == "queued"
    assert tab["queue_reason"] == "thread_busy"
    assert tab["queue"]["pending_count"] == 1
    assert tab["queue"]["counts"]["queued"] == 1
    assert tab["current_session_id"] == s1
    assert tab["current_session"]["id"] == s1
    assert "items" not in tab["queue"]  # overview 只给摘要，不塞队列项 payload
    chat = threads["chat"]
    assert chat["active_run"] is None
    assert chat["queue_state"] == "paused"
    assert chat["queue_reason"] == "user_stop"
    assert chat["queue"]["counts"]["paused"] == 1
    assert chat["current_session_id"] == s2
    assert overview["active_runs"][0]["id"] == run_id
    assert body["scope_cursors"]["user"]["scope_id"] == "u1"
    assert body["scope_cursors"]["book"]["scope_id"] == "n1"
    assert body["scope_cursors"]["threads"]["tab"]["scope_type"] == "thread"
    assert overview["scope_versions"]["user"] == 0
    assert overview["scope_versions"]["book"] == 0
    assert tab["scope"]["version"] >= 1
    assert "secret" not in json.dumps(overview, ensure_ascii=False)

    # thread_limit -> threads_has_more
    r = env.client.get(OVERVIEW_URL, params={"thread_limit": 1})
    body = r.json()["overview"]
    assert len(body["threads"]) == 1 and body["threads_has_more"] is True

    # known scope / thread 游标过期 -> snapshot_required
    r = env.client.get(
        OVERVIEW_URL, params={"known_scope_versions": json.dumps({"user": 999})}
    )
    body = r.json()
    assert body["snapshot_required"] is True
    assert body["overview"] is None
    assert body["reason"] == "scope_cursor_stale"
    r = env.client.get(
        OVERVIEW_URL, params={"known_thread_versions": json.dumps({"tab": 999})}
    )
    body = r.json()
    assert body["snapshot_required"] is True
    assert body["reason"] == "thread_cursor_stale"
    r = env.client.get(
        OVERVIEW_URL, params={"known_thread_versions": json.dumps({"ghost": 9})}
    )
    assert r.json()["snapshot_required"] is True
    assert r.json()["reason"] == "thread_cursor_stale"
    # 非法 JSON / 在 overview 里传 thread scope -> 400
    r = env.client.get(OVERVIEW_URL, params={"known_scope_versions": "x"})
    assert r.status_code == 400
    r = env.client.get(
        OVERVIEW_URL,
        params={"known_scope_versions": json.dumps({"thread": 1})},
    )
    assert r.status_code == 400

    # 跨用户/不存在的书
    env.current["id"] = "u2"
    assert env.client.get(OVERVIEW_URL).status_code == 404
    env.current["id"] = "u1"
    assert (
        env.client.get(f"{SYNC_PREFIX}/books/nope/overview").status_code == 404
    )
    assert (
        env.client.get(
            f"{SYNC_PREFIX}/books/n1/threads/tab/snapshot",
            params={"session_id": s2},
        ).status_code
        == 404
    )


# ── 路由注册 / 鉴权 / 无写副作用 ─────────────────────────────────────


def test_new_router_registered_old_route_kept_and_real_auth_required(env):
    _run(_seed_snapshot_bundle(env.factory))
    paths = app.openapi()["paths"]
    expected = [
        f"{SYNC_PREFIX}/books/{{novel_id}}/threads/{{thread_key}}/snapshot",
        f"{SYNC_PREFIX}/books/{{novel_id}}/threads/{{thread_key}}/history",
        f"{SYNC_PREFIX}/books/{{novel_id}}/threads/{{thread_key}}/follow",
        f"{SYNC_PREFIX}/books/{{novel_id}}/overview",
        f"{SYNC_PREFIX}/sessions/{{session_id}}/events",
        f"{SYNC_PREFIX}/scopes/user/events",
        f"{SYNC_PREFIX}/books/{{novel_id}}/scopes/book/events",
        f"{SYNC_PREFIX}/books/{{novel_id}}/scopes/thread/{{thread_key}}/events",
        f"{SYNC_PREFIX}/books/{{novel_id}}/scopes/events",
    ]
    for path in expected:
        assert path in paths, path
        assert "get" in paths[path]
    # v1 对话路由已退役；v2 sync router 是唯一对话实现
    assert "/api/novels/{project_id}/assistant/chat" not in paths
    assert "/api/novels/{project_id}/assistant/session" not in paths
    assert main_module.assistant_sync_router.prefix == SYNC_PREFIX

    # 真实依赖（不 override get_current_user）：无 Bearer -> 401
    saved = app.dependency_overrides.pop(get_current_user)
    try:
        r = env.client.get(SNAPSHOT_URL)
        assert r.status_code == 401
        r = env.client.get(OVERVIEW_URL)
        assert r.status_code == 401
        r = env.client.get(
            SNAPSHOT_URL, headers={"Authorization": "Bearer wrong-token"}
        )
        assert r.status_code == 401
        r = env.client.get(
            SNAPSHOT_URL, headers={"Authorization": "Bearer tok-u1"}
        )
        assert r.status_code == 200, r.text
        assert r.json()["snapshot"]["current_session_id"]
    finally:
        app.dependency_overrides[get_current_user] = saved


async def _read_counts(factory):
    async with factory() as db:
        return {
            "events": int(
                await db.scalar(select(func.count()).select_from(AgentEvent)) or 0
            ),
            "scope_events": int(
                await db.scalar(select(func.count()).select_from(AgentScopeEvent))
                or 0
            ),
            "runs": [
                (row.id, row.status, row.status_reason)
                for row in (
                    await db.scalars(select(AgentRun).order_by(AgentRun.id))
                ).all()
            ],
            "inbox": [
                (row.id, row.status, row.status_reason)
                for row in (
                    await db.scalars(select(AgentInbox).order_by(AgentInbox.id))
                ).all()
            ],
            "threads": [
                (row.thread_key, row.current_session_id, row.queue_state, row.queue_reason)
                for row in (
                    await db.scalars(select(AgentThread).order_by(AgentThread.thread_key))
                ).all()
            ],
        }


def test_read_endpoints_have_no_write_side_effects(env):
    run_id, s1, _s2 = _run(_seed_overview(env.factory))
    _run(_append_event(env.factory, s1, "run.started", {"run_id": run_id}, run_id=run_id))
    _run(_append_event(env.factory, s1, "assistant.thinking", {"text": "x"}, run_id=run_id))
    _run(_append_event(env.factory, s1, "run.terminal", {"status": "completed"}, run_id=run_id))
    before = _run(_read_counts(env.factory))

    calls = [
        (SNAPSHOT_URL, None),
        (HISTORY_URL, None),
        (OVERVIEW_URL, None),
        (EVENTS_URL.format(session_id=s1), {"after_seq": 0}),
        (EVENTS_URL.format(session_id=s1), {"include_transient": "true"}),
        (f"{SYNC_PREFIX}/scopes/user/events", None),
        (f"{SYNC_PREFIX}/books/n1/scopes/book/events", None),
        (f"{SYNC_PREFIX}/books/n1/scopes/thread/tab/events", None),
        (f"{SYNC_PREFIX}/books/n1/scopes/events", None),
    ]
    for url, params in calls:
        r = env.client.get(url, params=params)
        assert r.status_code == 200, (url, r.text)

    after = _run(_read_counts(env.factory))
    assert after == before
    assert any(row[1] == "running" for row in after["runs"])
    assert any(row[1] == "queued" for row in after["inbox"])


def test_follow_sse_http_endpoint_returns_text_event_stream_and_frame(env):
    """HTTP 层 SSE 冒烟：过期游标 → 单帧 snapshot_required 后流结束。

    注：当前 starlette TestClient 的 ``stream()`` 会先缓冲完整个响应，所以
    无限 follow 流的 live/断连语义在 ``test_agent_sync_events`` 里直接注入
    短读生成器验证（含断线不改终态）。这里只验证 HTTP 管线/Content-Type/
    SSE 线格式。过期游标是有界流，能顺便验证服务端确实流式返回 SSE envelope。
    """
    _run(_seed_novel(env.factory))
    sid = _run(_seed_session(env.factory, make_current=True))
    _run(_append_event(env.factory, sid, "run.started", {"i": 1}))
    url = f"{SYNC_PREFIX}/books/n1/threads/tab/follow"
    with env.client.stream(
        "GET", url, params={"session_id": sid, "after_seq": 99}
    ) as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        assert response.headers["cache-control"] == "no-cache"
        lines = list(response.iter_lines())
    assert "event: snapshot_required" in lines
    data_lines = [line for line in lines if line.startswith("data: ")]
    assert len(data_lines) == 1
    frame = json.loads(data_lines[0][len("data: ") :])
    assert frame["kind"] == "snapshot_required"
    assert frame["reason"] == "session_cursor_stale"
    assert frame["session_id"] == sid
    assert frame["after_seq"] == 99
    # 读请求没有产生任何 run/terminal
    async def _state():
        async with env.factory() as db:
            return (await db.scalars(select(AgentRun))).all(), (
                await db.scalars(select(AgentEvent))
            ).all()

    runs, events = _run(_state())
    assert runs == []
    assert [row.type for row in events] == ["run.started"]


def test_follow_sse_forwards_transient_frames_and_honors_include_transient(
    env, monkeypatch
):
    """HTTP 层：follow 转发 ``event: transient``，include_transient=false 关闭。"""
    _run(_seed_novel(env.factory))
    sid = _run(_seed_session(env.factory, make_current=True))
    calls: list[dict] = []

    async def fake_frames(**kwargs):
        calls.append(dict(kwargs))
        if kwargs.get("include_transient", True):
            yield contract.transient_frame(
                event_type="assistant.text_delta",
                phase="text",
                session_id=sid,
                run_id="run-1",
                seq=1,
                offset=0,
                attempt_id="attempt-1",
                payload={"text": "字"},
                user_id="u1",
                novel_id="n1",
                thread_key="tab",
            )
        yield {
            "kind": "heartbeat",
            "session_id": sid,
            "session_seq": 0,
            "cursor": {"session_id": sid, "session_seq": 0},
        }

    monkeypatch.setattr(sync_service, "follow_thread_frames", fake_frames)
    url = f"{SYNC_PREFIX}/books/n1/threads/tab/follow"

    with env.client.stream(
        "GET", url, params={"session_id": sid}
    ) as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        lines = list(response.iter_lines())
    assert calls[-1]["include_transient"] is True
    assert "event: transient" in lines
    data_lines = [line for line in lines if line.startswith("data: ")]
    transient = None
    for line in data_lines:
        frame = json.loads(line[len("data: ") :])
        if frame.get("kind") == "transient":
            transient = frame
            break
    assert transient is not None
    assert transient["session_id"] == sid
    assert transient["run_id"] == "run-1"
    assert transient["attempt_id"] == "attempt-1"
    assert transient["message_id"] is None
    assert transient["type"] == "assistant.text_delta"
    assert transient["phase"] == "text"
    assert transient["seq"] == 1 and transient["offset"] == 0
    assert transient["payload"] == {"text": "字"}
    assert transient["durable"] is False
    assert transient["cursor"] is None

    with env.client.stream(
        "GET", url, params={"session_id": sid, "include_transient": "false"}
    ) as response:
        assert response.status_code == 200
        lines_no = list(response.iter_lines())
    assert calls[-1]["include_transient"] is False
    assert "event: transient" not in lines_no
    assert "event: heartbeat" in lines_no


# ── thread history（独立 offset 分页）──────────────────────────────────


async def _seed_history_sessions(
    factory,
    *,
    count: int = 5,
    same_time: bool = False,
    thread: str = "tab",
    prefix: str = "h",
    user: str = "u1",
    novel: str = "n1",
    only_last_current: bool = False,
) -> list[str]:
    """创建一批可预测 id 的会话；默认每次 make_current，旧会话被归档。"""
    ids: list[str] = []
    async with factory() as db:
        for idx in range(count):
            row = await repo.create_session(
                db,
                user_id=user,
                novel_id=novel,
                thread_key=thread,
                session_id=f"{prefix}-{idx:04d}",
                make_current=(
                    idx == count - 1 if only_last_current else True
                ),
                now=_t(5 if same_time else idx + 1),
            )
            ids.append(row.id)
        await db.commit()
    return ids


def test_thread_history_pagination_order_current_archived_and_snapshot_consistency(
    env,
):
    _run(_seed_novel(env.factory))
    ids = _run(_seed_history_sessions(env.factory, count=5))
    # created_at 递增创建 → 新→旧 = 逆序；排序键 (created_at desc, id desc)。
    expected = list(reversed(ids))

    r = env.client.get(HISTORY_URL)
    assert r.status_code == 200, r.text
    body = r.json()
    assert set(body) == {"kind", "sessions", "page"}
    assert body["kind"] == "thread_history"
    assert body["page"] == {
        "limit": 30,
        "offset": 0,
        "has_more": False,
        "next_offset": None,
    }
    sessions = body["sessions"]
    assert [s["id"] for s in sessions] == expected
    summary_keys = {
        "id",
        "user_id",
        "novel_id",
        "thread_key",
        "page_cursor",
        "created_at",
        "archived_at",
        "cleared_at",
        "is_current",
        "read_only",
    }
    for item in sessions:
        assert set(item) == summary_keys
        assert item["user_id"] == "u1"
        assert item["novel_id"] == "n1"
        assert item["thread_key"] == "tab"
        assert item["cleared_at"] is None
    current = [s for s in sessions if s["is_current"]]
    assert [s["id"] for s in current] == [ids[-1]]
    assert current[0]["read_only"] is False
    assert current[0]["archived_at"] is None
    assert all(s["read_only"] for s in sessions if not s["is_current"])
    # 旧会话在后续 make_current 时写入 archived_at（当前会话在最前）
    assert all(s["archived_at"] is not None for s in sessions[1:])
    timestamps = [s["created_at"] for s in sessions]
    assert timestamps == sorted(timestamps, reverse=True)

    # 与 snapshot.history_sessions 同形、同序、同内容；snapshot 既有
    # history_page 只有 has_more/limit，不被新分页字段破坏。
    snap = env.client.get(
        SNAPSHOT_URL, params={"history_limit": 30}
    ).json()["snapshot"]
    assert snap["history_sessions"] == sessions
    assert snap["history_page"] == {"has_more": False, "limit": 30}
    snap2 = env.client.get(
        SNAPSHOT_URL, params={"history_limit": 2}
    ).json()["snapshot"]
    first_page = env.client.get(HISTORY_URL, params={"limit": 2}).json()
    assert snap2["history_sessions"] == first_page["sessions"]
    assert snap2["history_page"] == {"has_more": True, "limit": 2}

    # limit/offset 翻页：拼接后与完整有序列表一致，无重复无遗漏。
    collected: list[str] = []
    offset = 0
    pages = 0
    while True:
        resp = env.client.get(
            HISTORY_URL, params={"limit": 2, "offset": offset}
        )
        assert resp.status_code == 200, resp.text
        page_body = resp.json()
        page = page_body["page"]
        assert page["limit"] == 2
        assert page["offset"] == offset
        page_ids = [s["id"] for s in page_body["sessions"]]
        assert len(page_ids) == len(set(page_ids))
        collected.extend(page_ids)
        pages += 1
        if page["has_more"]:
            assert page["next_offset"] == offset + 2
            offset = page["next_offset"]
        else:
            assert page["next_offset"] is None
            break
    assert pages == 3
    assert collected == expected
    assert len(collected) == len(set(collected)) == 5

    # 恰好等于总数 / 越界 → 空页、无 has_more、next_offset=None。
    for off in (len(ids), len(ids) + 7, 10**9):
        resp = env.client.get(
            HISTORY_URL, params={"limit": 2, "offset": off}
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["sessions"] == []
        assert resp.json()["page"] == {
            "limit": 2,
            "offset": off,
            "has_more": False,
            "next_offset": None,
        }

    # limit 有界（> MAX_PAGE_LIMIT 被钳制而非报错），非法参数 400。
    resp = env.client.get(HISTORY_URL, params={"limit": 10_000})
    assert resp.status_code == 200
    assert resp.json()["page"]["limit"] == repo.MAX_PAGE_LIMIT
    for params in ({"limit": 0}, {"limit": -1}, {"offset": -1}):
        assert env.client.get(HISTORY_URL, params=params).status_code == 400
    assert (
        env.client.get(HISTORY_URL, params={"limit": "not-int"}).status_code
        in (400, 422)
    )


def test_thread_history_same_timestamp_stable_order_and_full_pagination(env):
    _run(_seed_novel(env.factory))
    ids = _run(
        _seed_history_sessions(
            env.factory, count=7, same_time=True, prefix="same"
        )
    )
    expected = sorted(ids, reverse=True)
    first = env.client.get(HISTORY_URL, params={"limit": 2}).json()
    assert all(
        s["created_at"] == first["sessions"][0]["created_at"]
        for s in first["sessions"]
    )

    # 同 created_at 的 7 个 session 用 id desc 决定唯一顺序；limit=2 翻完
    # 全部页不重不漏，并且每次重复请求同页得到同样结果。
    collected: list[str] = []
    offset = 0
    while True:
        resp = env.client.get(
            HISTORY_URL, params={"limit": 2, "offset": offset}
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        page_ids = [s["id"] for s in body["sessions"]]
        assert page_ids == sorted(page_ids, reverse=True)
        assert len(page_ids) == len(set(page_ids))
        collected.extend(page_ids)
        if not body["page"]["has_more"]:
            assert body["page"]["next_offset"] is None
            break
        offset = body["page"]["next_offset"]
    assert collected == expected
    assert len(collected) == len(set(collected)) == 7
    for off in (0, 1, 3, 6):
        a = env.client.get(
            HISTORY_URL, params={"limit": 2, "offset": off}
        ).json()
        b = env.client.get(
            HISTORY_URL, params={"limit": 2, "offset": off}
        ).json()
        assert a == b
        assert [s["id"] for s in a["sessions"]] == expected[off : off + 2]


def test_thread_history_limit_bounded_covers_more_than_one_page(env):
    _run(_seed_novel(env.factory))
    ids = _run(
        _seed_history_sessions(
            env.factory,
            count=repo.MAX_PAGE_LIMIT + 5,
            same_time=True,
            prefix="bulk",
            only_last_current=True,
        )
    )
    expected = sorted(ids, reverse=True)
    first = env.client.get(HISTORY_URL, params={"limit": 100_000})
    assert first.status_code == 200, first.text
    first_body = first.json()
    assert first_body["page"] == {
        "limit": repo.MAX_PAGE_LIMIT,
        "offset": 0,
        "has_more": True,
        "next_offset": repo.MAX_PAGE_LIMIT,
    }
    assert [s["id"] for s in first_body["sessions"]] == expected[
        : repo.MAX_PAGE_LIMIT
    ]

    second = env.client.get(
        HISTORY_URL, params={"offset": repo.MAX_PAGE_LIMIT}
    ).json()
    assert second["page"] == {
        "limit": 30,
        "offset": repo.MAX_PAGE_LIMIT,
        "has_more": False,
        "next_offset": None,
    }
    assert [s["id"] for s in second["sessions"]] == expected[
        repo.MAX_PAGE_LIMIT :
    ]


def test_thread_history_excludes_cleared_tombstones_and_matches_snapshot(env):
    _run(_seed_novel(env.factory))
    ids = _run(_seed_history_sessions(env.factory, count=4, prefix="clear"))

    async def _clear():
        async with env.factory() as db:
            assert await repo.mark_session_cleared(
                db, ids[1], user_id="u1", now=_t(50)
            )
            await db.commit()

    _run(_clear())
    expected = [i for i in reversed(ids) if i != ids[1]]
    r = env.client.get(HISTORY_URL)
    assert r.status_code == 200, r.text
    body = r.json()
    assert [s["id"] for s in body["sessions"]] == expected
    assert ids[1] not in {s["id"] for s in body["sessions"]}
    assert all(s["cleared_at"] is None for s in body["sessions"])
    # cleared 被排除后 total=3：offset=2 只剩最旧一条，offset=3 越界空页。
    tail = env.client.get(HISTORY_URL, params={"offset": 2}).json()
    assert [s["id"] for s in tail["sessions"]] == [expected[-1]]
    assert tail["page"] == {
        "limit": 30,
        "offset": 2,
        "has_more": False,
        "next_offset": None,
    }
    empty = env.client.get(HISTORY_URL, params={"offset": 3}).json()
    assert empty["sessions"] == [] and empty["page"]["has_more"] is False

    snap = env.client.get(
        SNAPSHOT_URL, params={"history_limit": 30}
    ).json()["snapshot"]
    assert snap["history_sessions"] == body["sessions"]
    assert snap["history_page"] == {"has_more": False, "limit": 30}
    # 清空归档会话不影响当前会话指针/其它历史。
    assert snap["current_session_id"] == ids[-1]
    assert snap["session"]["id"] == ids[-1]


def test_thread_history_offset_window_shifts_after_concurrent_head_insert(env):
    _run(_seed_novel(env.factory))
    ids = _run(_seed_history_sessions(env.factory, count=3, prefix="shift"))
    page1 = env.client.get(HISTORY_URL, params={"limit": 2}).json()
    assert [s["id"] for s in page1["sessions"]] == [ids[2], ids[1]]

    async def _insert_new():
        async with env.factory() as db:
            row = await repo.create_session(
                db,
                user_id="u1",
                novel_id="n1",
                thread_key="tab",
                session_id="shift-new",
                make_current=True,
                now=_t(100),
            )
            await db.commit()
            return row.id

    new_id = _run(_insert_new())
    # 新插入落到头部：offset=0 的窗口立即包含它；offset=2 是“新列表”的
    # 位置切片（旧第一页尾条 shift-0001 会再次出现在第二页）——offset 不是
    # 游标，契约已在 docs/代码注释注明：客户端按 id 去重并在写入后重取第一页。
    head = env.client.get(HISTORY_URL, params={"limit": 2}).json()
    assert [s["id"] for s in head["sessions"]] == [new_id, ids[2]]
    shifted = env.client.get(
        HISTORY_URL, params={"limit": 2, "offset": 2}
    ).json()
    assert [s["id"] for s in shifted["sessions"]] == [ids[1], ids[0]]
    assert shifted["page"]["has_more"] is False
    assert shifted["page"]["next_offset"] is None
    # 单次响应内部仍严格有序且无重复；重取完整列表能看到全部 4 条。
    for resp in (head, shifted):
        page_ids = [s["id"] for s in resp["sessions"]]
        assert len(page_ids) == len(set(page_ids))
        assert page_ids == sorted(page_ids, reverse=True)
    full = env.client.get(HISTORY_URL, params={"limit": 10}).json()
    assert [s["id"] for s in full["sessions"]] == [
        new_id,
        ids[2],
        ids[1],
        ids[0],
    ]
    assert len({s["id"] for s in full["sessions"]}) == 4


def test_thread_history_unknown_thread_cross_user_and_unauth(env):
    _run(_seed_novel(env.factory))
    _run(_seed_novel(env.factory, user="u2", novel="n2"))
    tab_ids = _run(_seed_history_sessions(env.factory, count=2, prefix="tab"))
    other_ids = _run(
        _seed_history_sessions(
            env.factory, count=1, thread="other", prefix="other"
        )
    )
    other_user_ids = _run(
        _seed_history_sessions(
            env.factory,
            count=2,
            prefix="u2tab",
            user="u2",
            novel="n2",
        )
    )

    # 线程隔离：tab 不混入 other 线程的会话。
    r = env.client.get(HISTORY_URL)
    assert [s["id"] for s in r.json()["sessions"]] == list(reversed(tab_ids))
    r = env.client.get(f"{SYNC_PREFIX}/books/n1/threads/other/history")
    assert r.status_code == 200
    assert [s["id"] for s in r.json()["sessions"]] == other_ids

    # 未知线程/未知书 → 404（不泄漏存在性）。
    assert (
        env.client.get(
            f"{SYNC_PREFIX}/books/n1/threads/missing/history"
        ).status_code
        == 404
    )
    assert (
        env.client.get(
            f"{SYNC_PREFIX}/books/nope/threads/tab/history"
        ).status_code
        == 404
    )
    # 跨用户双向 404。
    env.current["id"] = "u2"
    assert env.client.get(HISTORY_URL).status_code == 404
    r = env.client.get(f"{SYNC_PREFIX}/books/n2/threads/tab/history")
    assert r.status_code == 200
    assert [s["id"] for s in r.json()["sessions"]] == list(
        reversed(other_user_ids)
    )
    env.current["id"] = "u1"
    assert (
        env.client.get(
            f"{SYNC_PREFIX}/books/n2/threads/tab/history"
        ).status_code
        == 404
    )

    # 真实依赖（去掉 override）：无 Bearer / 错误 token → 401；正确 token 200。
    saved = app.dependency_overrides.pop(get_current_user)
    try:
        assert env.client.get(HISTORY_URL).status_code == 401
        assert (
            env.client.get(
                HISTORY_URL, headers={"Authorization": "Bearer wrong-token"}
            ).status_code
            == 401
        )
        r = env.client.get(
            HISTORY_URL, headers={"Authorization": "Bearer tok-u1"}
        )
        assert r.status_code == 200, r.text
        assert r.json()["kind"] == "thread_history"
    finally:
        app.dependency_overrides[get_current_user] = saved
