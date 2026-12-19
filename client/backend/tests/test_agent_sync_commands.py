"""c-agent-client-sync 2.3：/api/assistant/v2 命令入口 HTTP 契约测试。

覆盖：submit_input 接受收据/幂等重放/同 id 冲突/仅 request_id 派生；
requestId→inboxId→runId→user message→assistant message 映射补齐（含
run.started/assistant.message 事件与 snapshot.active_run.request_id）；
队列编辑/移除/继续、cancel_run、/new、continue_session、清空归档会话、
/auth、交互/审批/undo 代表性命令、账号 logout/switch、deferred 不产生
副作用、命令收据查询、未登录 401、跨用户 404、结构化错误与并发重试。
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import db as db_module
import main as main_module
import models  # noqa: F401 — 注册 Base.metadata 全部表
from assistant import agent_account_service as account_service
from assistant import agent_approval_service as approval
from assistant import agent_artifact_service as artifact_service
from assistant import agent_interaction_service as interaction
from assistant import agent_queue_service as queue
from assistant import agent_repository as repo
from assistant import agent_sync_command_service as command_http_service
from assistant import agent_volume_effect_adapter as volume_effects
from auth_local import service as auth_service
from auth_local.middleware import get_current_user
from db import Base
from main import app
from models.agent_runtime import (
    AgentArtifact,
    AgentCommand,
    AgentCompaction,
    AgentInbox,
    AgentMessage,
    AgentRun,
)
from models.project import Novel
from models.project_setting import ProjectSetting
from models.volume import Volume

SYNC_PREFIX = "/api/assistant/v2"
COMMANDS_URL = f"{SYNC_PREFIX}/commands"
REQUESTS_URL = f"{SYNC_PREFIX}/requests/{{request_id}}"
SNAPSHOT_URL = f"{SYNC_PREFIX}/books/n1/threads/tab/snapshot"
NEW_PLACEHOLDER_ID = "pending-command-placeholder"


def _run(coro):
    return asyncio.run(coro)


def _t(second: float) -> datetime:
    return datetime(2026, 1, 1, 12, 0, 0) + timedelta(seconds=second)


async def _count(db, model, *where) -> int:
    stmt = select(func.count()).select_from(model)
    if where:
        stmt = stmt.where(*where)
    return int((await db.scalar(stmt)) or 0)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    db_path = tmp_path / "agent_sync_commands.db"
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_path}",
        poolclass=__import__("sqlalchemy.pool", fromlist=["NullPool"]).NullPool,
        connect_args={"check_same_thread": False},
    )

    from sqlalchemy import event as sa_event

    @sa_event.listens_for(engine.sync_engine, "connect")
    def _pragma(dbapi_connection, _connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA busy_timeout=15000")
        cursor.close()

    async def _create():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    _run(_create())
    factory = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(db_module, "async_session", factory)

    data_root = tmp_path / "data"
    data_root.mkdir()
    config_path = data_root / "config.json"
    monkeypatch.setattr(auth_service, "CONFIG_DIR", str(data_root))
    monkeypatch.setattr(auth_service, "CONFIG_FILE", str(config_path))
    monkeypatch.setattr(
        __import__("auth_local.middleware", fromlist=["CONFIG_FILE"]),
        "CONFIG_FILE",
        str(config_path),
    )
    auth_service._reset_config_cache()
    auth_service.save_local_config(
        {
            "pc_hash": "pc-sync-cmd-test",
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


# ── 种子 ─────────────────────────────────────────────────────────────


def _novel(novel_id: str = "n1", user_id: str = "u1") -> Novel:
    return Novel(
        id=novel_id,
        user_id=user_id,
        name=f"Book {novel_id}",
        slug=f"slug-{novel_id}-{user_id}",
        root_path=f"/tmp/book-{novel_id}-{user_id}",
    )


async def _seed_novel(factory, novel_id="n1", user_id="u1") -> None:
    async with factory() as db:
        db.add(_novel(novel_id, user_id))
        await db.commit()


async def _seed_session(factory, *, user="u1", novel="n1", thread="tab", make_current=True) -> str:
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


def _binding():
    return approval.build_binding(
        tool_name="update_chapter",
        tool_policy_hash="tool-policy-v1",
        # HTTP 命令按真实当前时间 dispatch，绑定必须在真实未来有效。
        expires_at=datetime.now(UTC).replace(tzinfo=None) + timedelta(days=1),
        args={"chapter_id": "c1", "field": "title", "value": "新的标题"},
        preview={"title": "修改第 1 章标题", "detail": "把标题改成新的标题"},
        target_versions={"chapter:c1": 3},
        tool_call_id="call-1",
    )


async def _seed_approval_env(factory, *, user="u1", novel="n1", thread="tab"):
    async with factory() as db:
        session = await repo.create_session(
            db,
            user_id=user,
            novel_id=novel,
            thread_key=thread,
            make_current=True,
            now=_t(0),
        )
        run = await repo.create_run(
            db,
            user_id=user,
            novel_id=novel,
            thread_key=thread,
            session_id=session.id,
            now=_t(0),
        )
        message = await repo.append_message(
            db,
            session.id,
            role="assistant",
            kind="tool_call",
            content="",
            run_id=run.id,
            user_id=user,
        )
        row = await approval.create_runtime_approval(
            db,
            run_id=run.id,
            user_id=user,
            message_id=message.id,
            binding=_binding(),
            now=_t(1),
        )
        await db.commit()
        return {
            "session_id": session.id,
            "run_id": run.id,
            "message_id": message.id,
            "approval_id": row.id,
            "user": user,
            "novel": novel,
            "thread": thread,
        }


async def _add_runtime_approval(factory, seed) -> str:
    async with factory() as db:
        message = await repo.append_message(
            db,
            seed["session_id"],
            role="assistant",
            kind="tool_call",
            content="",
            run_id=seed["run_id"],
            user_id="u1",
        )
        row = await approval.create_runtime_approval(
            db,
            run_id=seed["run_id"],
            user_id="u1",
            message_id=message.id,
            binding=_binding(),
            now=_t(2),
        )
        await db.commit()
        return row.id


def _post(env, body, *, expected: int | None = 200):
    response = env.client.post(COMMANDS_URL, json=body)
    if expected is not None:
        assert response.status_code == expected, response.text
    return response


def _mapping(env, request_id, *, expected=200):
    response = env.client.get(f"{SYNC_PREFIX}/requests/{request_id}")
    assert response.status_code == expected, response.text
    return response.json()


def _command_receipt(env, command_id, *, expected=200):
    response = env.client.get(f"{SYNC_PREFIX}/commands/{command_id}")
    assert response.status_code == expected, response.text
    return response.json()


# ── 1. submit_input 收据 / 幂等 / 冲突 / 映射生命周期 ─────────────────


def test_submit_input_http_receipt_replay_conflict_and_mapping_lifecycle(env):
    _run(_seed_novel(env.factory))

    body = {
        "command_id": "cmd-submit-1",
        "request_id": "req-submit-1",
        "command_type": "submit_input",
        "payload": {
            "novel_id": "n1",
            "thread_key": "tab",
            "text": "第一条消息",
            "snapshot": {"a": 1, "b": {"c": 2, "d": 3}},
        },
    }
    accepted = _post(env, body).json()
    assert accepted["ok"] is True
    assert accepted["command_id"] == "cmd-submit-1"
    assert accepted["request_id"] == "req-submit-1"
    assert accepted["command_type"] == "submit_input"
    assert accepted["type"] == "submit_input"
    inbox_id = accepted["inbox_id"]
    message_id = accepted["message_id"]
    session_id = accepted["session_id"]
    assert isinstance(inbox_id, str) and inbox_id
    assert isinstance(message_id, str) and message_id
    assert accepted["assistant_message_id"] is None
    assert accepted["run_id"] is None
    assert accepted["status"] == "queued"
    assert accepted["dispatch"] is None
    assert accepted["replayed"] is False
    assert accepted["persisted"] is True
    # submit_input 收据同时带产品限额（result 与顶层一致），普通 queued 无等待
    # 原因时不伪造 limit scope。
    assert accepted["result"]["queue_limit"] == 10
    assert accepted["result"]["user_limit"] == 2
    assert accepted["result"]["book_limit"] == 1
    assert (accepted["queue_limit"], accepted["user_limit"], accepted["book_limit"]) == (
        10,
        2,
        1,
    )
    for field in (
        "wait_reason",
        "wait_scope",
        "limit_kind",
        "limit_value",
        "active_user_runs",
        "active_book_runs",
    ):
        assert field not in accepted
        assert field not in accepted["result"]
    assert accepted["scope"] == {
        "novel_id": "n1",
        "thread_key": "tab",
        "session_id": session_id,
    }
    mapping = accepted["mapping"]
    assert mapping == {
        "request_id": "req-submit-1",
        "inbox_id": inbox_id,
        "run_id": None,
        "message_id": message_id,
        "assistant_message_id": None,
    }
    assert accepted["result"]["request_id"] == "req-submit-1"

    # 持久事实：1 inbox + 1 user message + 1 command，尚无 run/assistant
    async def _counts():
        async with env.factory() as db:
            return {
                "inbox": await _count(db, AgentInbox),
                "messages": await _count(db, AgentMessage),
                "commands": await _count(db, AgentCommand),
                "runs": await _count(db, AgentRun),
            }

    assert _run(_counts()) == {"inbox": 1, "messages": 1, "commands": 1, "runs": 0}

    # 可查询映射：出队前已有 inbox/user message，run/assistant 为 null
    queued_map = _mapping(env, "req-submit-1")
    assert queued_map["ok"] is True
    assert queued_map["inbox_id"] == inbox_id
    assert queued_map["message_id"] == message_id
    assert queued_map["run_id"] is None
    assert queued_map["assistant_message_id"] is None
    assert queued_map["command_id"] == "cmd-submit-1"
    assert queued_map["status"] == "queued"
    assert queued_map["inbox_status"] == "queued"
    assert queued_map["session_id"] == session_id

    # 命令收据查询返回原接受收据（不是重新执行）
    queried = _command_receipt(env, "cmd-submit-1")
    assert queried["replayed"] is True
    assert queried["command_id"] == "cmd-submit-1"
    assert queried["request_id"] == "req-submit-1"
    assert queried["inbox_id"] == inbox_id
    assert queried["message_id"] == message_id
    assert queried["run_id"] is None
    assert queried["assistant_message_id"] is None
    assert queried["queue_limit"] == 10
    assert queried["user_limit"] == 2
    assert queried["book_limit"] == 1
    assert queried["result"]["user_limit"] == 2

    # 同 id 同载荷重放：返回原收据，replayed=true，不新增任何行
    replay = _post(env, body).json()
    assert replay["replayed"] is True
    assert replay["command_id"] == "cmd-submit-1"
    assert replay["inbox_id"] == inbox_id
    assert replay["message_id"] == message_id
    assert replay["user_limit"] == 2
    assert replay["book_limit"] == 1
    assert replay["result"] == accepted["result"]
    assert _run(_counts()) == {"inbox": 1, "messages": 1, "commands": 1, "runs": 0}
    # 同 payload 的键顺序/嵌套键顺序不同不算不同载荷（统一 normalize）
    reordered = {
        **body,
        "payload": {
            **body["payload"],
            "snapshot": {"b": {"d": 3, "c": 2}, "a": 1},
        },
    }
    assert _post(env, reordered).json()["replayed"] is True
    assert _run(_counts()) == {"inbox": 1, "messages": 1, "commands": 1, "runs": 0}

    # 同 id 不同 payload / 不同类型 → 409 command_conflict，仍不新增
    conflict = _post(
        env,
        {
            **body,
            "payload": {"novel_id": "n1", "thread_key": "tab", "text": "改过的内容"},
        },
        expected=409,
    ).json()
    assert conflict["ok"] is False
    assert conflict["code"] == "command_conflict"
    assert conflict["details"] == {}
    assert conflict["retryable"] is False
    different_type = _post(
        env,
        {
            "command_id": "cmd-submit-1",
            "request_id": "req-submit-1",
            "command_type": "new",
            "payload": {"novel_id": "n1", "thread_key": "tab"},
        },
        expected=409,
    ).json()
    assert different_type["code"] == "command_conflict"
    assert _run(_counts()) == {"inbox": 1, "messages": 1, "commands": 1, "runs": 0}

    # 仅传 request_id：确定性派生 command_id，同 request 重试安全
    only_rid_body = {
        "request_id": "req-only-2",
        "command_type": "submit_input",
        "payload": {"novel_id": "n1", "thread_key": "tab", "text": "第二条消息"},
    }
    only_rid = _post(env, only_rid_body).json()
    derived_id = only_rid["command_id"]
    assert derived_id == command_http_service.derive_command_id("u1", "req-only-2")
    assert derived_id.startswith("req-") and len(derived_id) == 64
    assert only_rid["request_id"] == "req-only-2"
    only_rid_replay = _post(env, only_rid_body).json()
    assert only_rid_replay["replayed"] is True
    assert only_rid_replay["inbox_id"] == only_rid["inbox_id"]
    assert _run(_counts())["inbox"] == 2

    # run 出队：映射补齐 run_id，仍无 assistant_message_id
    async def _dispatch():
        async with env.factory() as db:
            results = await queue.dispatch_available(db, user_id="u1", now=_t(10))
            await db.commit()
            assert len(results) == 1
            assert results[0].run is not None
            return results[0].run.id

    run_id = _run(_dispatch())
    started = _mapping(env, "req-submit-1")
    assert started["run_id"] == run_id
    assert started["message_id"] == message_id
    assert started["assistant_message_id"] is None
    assert started["status"] == "running"
    assert started["inbox_status"] == "consumed"
    assert started["run_status"] == "running"
    assert started["run"]["id"] == run_id

    # snapshot.active_run 同样带稳定 request_id
    snapshot = env.client.get(SNAPSHOT_URL)
    assert snapshot.status_code == 200, snapshot.text
    assert snapshot.json()["snapshot"]["active_run"]["request_id"] == "req-submit-1"

    # assistant message 生成后映射补齐 assistant_message_id
    async def _assistant_message():
        async with env.factory() as db:
            row = await repo.append_message(
                db,
                session_id,
                role="assistant",
                kind="text",
                content="助手回复",
                run_id=run_id,
                user_id="u1",
            )
            await db.commit()
            return row.id

    assistant_id = _run(_assistant_message())
    completed = _mapping(env, "req-submit-1")
    assert completed["assistant_message_id"] == assistant_id
    assert completed["assistant_message"]["id"] == assistant_id
    assert completed["run_id"] == run_id
    assert completed["message_id"] == message_id
    assert completed["mapping"]["assistant_message_id"] == assistant_id

    # 原命令收据不会被后来的映射覆盖（仍是接受时的快照）
    still_original = _command_receipt(env, "cmd-submit-1")
    assert still_original["assistant_message_id"] is None
    assert still_original["run_id"] is None


def test_submit_input_http_receipt_user_wait_scope_and_replay(env):
    """HTTP 收据顶层/result 都带实际限额与明确 user 等待范围。"""
    for novel in ("n1", "n2", "n3"):
        _run(_seed_novel(env.factory, novel))

    async def _seed_active():
        async with env.factory() as db:
            for novel, thread in (("n1", "tab1"), ("n2", "tab2")):
                session = await repo.create_session(
                    db,
                    user_id="u1",
                    novel_id=novel,
                    thread_key=thread,
                    make_current=True,
                    now=_t(0),
                )
                await repo.create_run(
                    db,
                    user_id="u1",
                    novel_id=novel,
                    thread_key=thread,
                    session_id=session.id,
                    now=_t(1),
                )
            await db.commit()

    _run(_seed_active())
    body = {
        "command_id": "cmd-http-wait-user",
        "request_id": "req-http-wait-user",
        "command_type": "submit_input",
        "payload": {"novel_id": "n3", "thread_key": "tab3", "text": "排队"},
    }
    accepted = _post(env, body).json()
    result = accepted["result"]
    assert result["status"] == "queued"
    assert result["status_reason"] == "concurrency_wait"
    assert result["wait_reason"] == "concurrency_wait"
    assert result["wait_scope"] == "user"
    assert result["limit_kind"] == "user"
    assert result["limit_value"] == 2
    assert result["active_user_runs"] == 2
    assert result["active_book_runs"] == 0
    assert (result["queue_limit"], result["user_limit"], result["book_limit"]) == (
        10,
        2,
        1,
    )
    for field in (
        "queue_limit",
        "user_limit",
        "book_limit",
        "wait_reason",
        "wait_scope",
        "limit_kind",
        "limit_value",
        "active_user_runs",
        "active_book_runs",
    ):
        assert accepted[field] == result[field]

    queried = _command_receipt(env, "cmd-http-wait-user")
    assert queried["replayed"] is True
    assert queried["wait_scope"] == "user"
    assert queried["user_limit"] == 2
    assert queried["limit_value"] == 2
    assert queried["result"]["wait_scope"] == "user"

    replay = _post(env, body).json()
    assert replay["replayed"] is True
    assert replay["result"] == result
    assert replay["wait_scope"] == "user"
    assert replay["user_limit"] == 2


def test_submit_input_http_receipt_book_wait_scope(env):
    _run(_seed_novel(env.factory))

    async def _seed_active():
        async with env.factory() as db:
            session = await repo.create_session(
                db,
                user_id="u1",
                novel_id="n1",
                thread_key="tab1",
                make_current=True,
                now=_t(0),
            )
            await repo.create_run(
                db,
                user_id="u1",
                novel_id="n1",
                thread_key="tab1",
                session_id=session.id,
                now=_t(1),
            )
            await db.commit()

    _run(_seed_active())
    accepted = _post(
        env,
        {
            "command_id": "cmd-http-wait-book",
            "request_id": "req-http-wait-book",
            "command_type": "submit_input",
            "payload": {"novel_id": "n1", "thread_key": "tab2", "text": "排队"},
        },
    ).json()
    result = accepted["result"]
    assert result["wait_scope"] == "book"
    assert result["limit_kind"] == "book"
    assert result["limit_value"] == 1
    assert result["active_user_runs"] == 1
    assert result["active_book_runs"] == 1
    assert accepted["wait_scope"] == "book"
    assert accepted["limit_value"] == 1


def test_worker_run_and_assistant_message_events_carry_request_id(env, monkeypatch):
    """真实 worker+loop executor：run.started / assistant.message 带 requestId。"""
    import ai_client as ai_client_mod
    from assistant import agent_loop_executor as exec_mod
    from assistant import agent_worker as worker_mod

    _run(_seed_novel(env.factory))
    accepted = _post(
        env,
        {
            "command_id": "cmd-exec-1",
            "request_id": "req-exec-1",
            "command_type": "submit_input",
            "payload": {"novel_id": "n1", "thread_key": "tab", "text": "请回复"},
        },
    ).json()

    class _TextClient:
        async def chat_stream(self, **kwargs):
            from ai_client import StreamEvent

            text = json.dumps(
                {
                    "thought": "收口",
                    "action": "final",
                    "tool": "",
                    "args": {},
                    "reply": "助手回复",
                },
                ensure_ascii=False,
            )
            yield StreamEvent(thinking="想一下")
            yield StreamEvent(text=text, is_done=True, tokens=10, tokens_in=20)

        async def chat(self, **kwargs):
            return "摘要"

    async def _get_client(_novel_id, *, api_config_id=None, model=None):
        return _TextClient()

    monkeypatch.setattr(ai_client_mod, "get_ai_client_for_novel", _get_client)

    async def _run_worker():
        worker = worker_mod.AgentWorker(
            session_factory=env.factory,
            executor=exec_mod.AgentLoopExecutor(),
            worker_id="w-sync-cmd",
            lease_ttl=30,
            heartbeat_interval=5,
        )
        return await worker.run_until_idle()

    records = _run(_run_worker())
    assert [r.status for r in records] == ["completed"]

    mapped = _mapping(env, "req-exec-1")
    assert mapped["run_id"]
    assert mapped["assistant_message_id"]
    session_id = mapped["session_id"]

    events_response = env.client.get(f"{SYNC_PREFIX}/sessions/{session_id}/events")
    assert events_response.status_code == 200, events_response.text
    events = events_response.json()["events"]
    run_started = next(e for e in events if e["type"] == "run.started")
    assert run_started["payload"]["request_id"] == "req-exec-1"
    assert run_started["payload"]["inbox_id"] == accepted["inbox_id"]
    assert run_started["run_id"] == mapped["run_id"]
    assistant_events = [e for e in events if e["type"] == "assistant.message"]
    assert assistant_events
    assistant_payload = assistant_events[-1]["payload"]
    assert assistant_payload["request_id"] == "req-exec-1"
    assert assistant_payload["inbox_id"] == accepted["inbox_id"]
    assert assistant_payload["message_id"] == mapped["assistant_message_id"]
    assert mapped["mapping"]["assistant_message_id"] == assistant_payload["message_id"]

    # reload snapshot：durable user/assistant message payload 都带 request_id，
    # 客户端无需依赖暂态连接也能重建 request→run→assistantMessageId
    snapshot_response = env.client.get(SNAPSHOT_URL)
    assert snapshot_response.status_code == 200, snapshot_response.text
    snapshot = snapshot_response.json()["snapshot"]
    assistant_rows = [
        row for row in snapshot["messages"] if row["role"] == "assistant"
    ]
    assert assistant_rows[-1]["payload"]["request_id"] == "req-exec-1"
    assert assistant_rows[-1]["payload"]["inbox_id"] == accepted["inbox_id"]
    user_rows = [row for row in snapshot["messages"] if row["role"] == "user"]
    assert user_rows[-1]["payload"]["request_id"] == "req-exec-1"


# ── 2. 校验 / 错误映射 / 跨用户 / 鉴权 / deferred ────────────────────


def test_command_http_validation_error_mapping_auth_and_cross_user(env):
    _run(_seed_novel(env.factory))
    _post(
        env,
        {
            "command_id": "cmd-own-1",
            "request_id": "req-own-1",
            "command_type": "submit_input",
            "payload": {"novel_id": "n1", "thread_key": "tab", "text": "自己的消息"},
        },
    )

    # 缺少命令类型 / 未知类型 / payload 非法 / 两个类型字段冲突
    missing = _post(env, {"payload": {}}, expected=422).json()
    assert missing["ok"] is False and missing["code"] == "missing_command_type"
    assert "details" in missing and missing["retryable"] is False
    unknown = _post(
        env, {"command_type": "not_a_command", "payload": {}}, expected=422
    ).json()
    assert unknown["code"] == "unknown_command_type"
    bad_payload = _post(
        env,
        {
            "command_type": "submit_input",
            "payload": {"novel_id": "n1", "thread_key": "tab"},
        },
        expected=422,
    ).json()
    assert bad_payload["code"] == "invalid_command_payload"
    type_conflict = _post(
        env,
        {
            "command_type": "new",
            "type": "cancel_run",
            "payload": {},
        },
        expected=422,
    ).json()
    assert type_conflict["code"] == "command_type_conflict"
    bad_cid = _post(
        env,
        {
            "command_id": "x" * 65,
            "command_type": "new",
            "payload": {"novel_id": "n1", "thread_key": "tab"},
        },
        expected=422,
    ).json()
    assert bad_cid["code"] == "invalid_command_id"
    bad_request_id = _post(
        env,
        {
            "request_id": "r" * 65,
            "command_type": "new",
            "payload": {"novel_id": "n1", "thread_key": "tab"},
        },
        expected=422,
    ).json()
    assert bad_request_id["code"] == "invalid_request_id"
    rid_conflict = _post(
        env,
        {
            "request_id": "req-a",
            "command_type": "submit_input",
            "payload": {
                "novel_id": "n1",
                "thread_key": "tab",
                "text": "x",
                "request_id": "req-b",
            },
        },
        expected=422,
    ).json()
    assert rid_conflict["code"] == "request_id_conflict"

    # 未知命令类型失败不落 command 占位
    async def _only_one_command():
        async with env.factory() as db:
            assert await _count(db, AgentCommand) == 1

    _run(_only_one_command())

    # 跨用户：他人 request/command 一律 404；他人 run 不可 cancel
    env.current["id"] = "u2"
    assert env.client.get(f"{SYNC_PREFIX}/requests/req-own-1").status_code == 404
    assert env.client.get(f"{SYNC_PREFIX}/commands/cmd-own-1").status_code == 404
    # 同 command id 被其它用户复用 → 409 command_conflict，不执行第二个请求
    cross_id = _post(
        env,
        {
            "command_id": "cmd-own-1",
            "request_id": "req-own-1",
            "command_type": "submit_input",
            "payload": {
                "novel_id": "n1",
                "thread_key": "tab",
                "text": "自己的消息",
                "snapshot": {"a": 1, "b": {"c": 2, "d": 3}},
            },
        },
        expected=409,
    ).json()
    assert cross_id["code"] == "command_conflict"
    assert "result" not in cross_id
    cross_cancel = _post(
        env,
        {
            "command_id": "u2-cancel-own-run",
            "command_type": "cancel_run",
            "payload": {"run_id": "some-run"},
        },
        expected=404,
    ).json()
    assert cross_cancel["code"] == "not_found" or cross_cancel["code"].endswith("not_found")
    cross_submit = _post(
        env,
        {
            "command_id": "u2-submit-n1",
            "command_type": "submit_input",
            "payload": {"novel_id": "n1", "thread_key": "tab", "text": "越权"},
        },
        expected=404,
    ).json()
    assert cross_submit["ok"] is False
    env.current["id"] = "u1"

    # 100.. 不存在的 request/command 也 404
    assert env.client.get(f"{SYNC_PREFIX}/requests/no-such-request").status_code == 404
    assert env.client.get(f"{SYNC_PREFIX}/commands/no-such-command").status_code == 404

    # 真实鉴权（不 override get_current_user）：未登录 401
    saved = app.dependency_overrides.pop(get_current_user)
    try:
        body = {
            "command_type": "new",
            "payload": {"novel_id": "n1", "thread_key": "tab"},
        }
        assert env.client.post(COMMANDS_URL, json=body).status_code == 401
        assert env.client.get(f"{SYNC_PREFIX}/requests/req-own-1").status_code == 401
        assert env.client.get(f"{SYNC_PREFIX}/commands/cmd-own-1").status_code == 401
        ok = env.client.post(
            COMMANDS_URL,
            json={
                "command_id": "cmd-real-auth",
                "command_type": "auth",
                "payload": {"novel_id": "n1"},
            },
            headers={"Authorization": "Bearer tok-u1"},
        )
        assert ok.status_code == 200, ok.text
    finally:
        app.dependency_overrides[get_current_user] = saved

    # 新路由注册；v1 对话路由已退役
    paths = app.openapi()["paths"]
    assert f"{SYNC_PREFIX}/commands" in paths
    assert f"{SYNC_PREFIX}/commands/{{command_id}}" in paths
    assert f"{SYNC_PREFIX}/requests/{{request_id}}" in paths
    assert "/api/novels/{project_id}/assistant/chat" not in paths
    assert "/api/novels/{project_id}/assistant/session" not in paths
    assert main_module.assistant_sync_router.prefix == SYNC_PREFIX


def test_missing_adopt_artifact_http_404_without_side_effects(env):
    _run(_seed_novel(env.factory))
    before_counts = {}

    async def _snapshot_counts():
        async with env.factory() as db:
            return {
                "artifact": await _count(db, AgentArtifact),
                "compaction": await _count(db, AgentCompaction),
                "command": await _count(db, AgentCommand),
                "message": await _count(db, AgentMessage),
            }

    before_counts = _run(_snapshot_counts())
    adopt = _post(
        env,
        {
            "command_id": "cmd-adopt-1",
            "request_id": "req-adopt-1",
            "command_type": "adopt_artifact",
            "payload": {"artifact_id": "artifact-1"},
        },
        expected=404,
    ).json()
    assert adopt["ok"] is False
    assert adopt["code"] == "artifact_not_found"
    assert adopt["retryable"] is False
    assert "deferred" not in adopt["details"]

    compact = _post(
        env,
        {
            "command_id": "cmd-compact-1",
            "command_type": "/compact",
            "payload": {"novel_id": "n1", "thread_key": "tab"},
        },
    ).json()
    # /compact 已接真实压缩：没有当前会话时是成功回执 no_content（不写压缩/消息），
    # 命令占位按正常幂等语义落库。
    assert compact["ok"] is True
    assert compact["result"]["outcome"] == "no_content"
    assert compact["result"]["applied"] is False
    assert compact["result"]["reason"] == "no_session"
    after_compact_counts = _run(_snapshot_counts())
    assert after_compact_counts["artifact"] == before_counts["artifact"]
    assert after_compact_counts["compaction"] == before_counts["compaction"]
    assert after_compact_counts["message"] == before_counts["message"]
    assert after_compact_counts["command"] == before_counts["command"] + 1
    # 同一 command id 重放原回执，不新增行/不重复压缩。
    replay = _post(
        env,
        {
            "command_id": "cmd-compact-1",
            "command_type": "compact",
            "payload": {"novel_id": "n1", "thread_key": "tab"},
        },
    ).json()
    assert replay["replayed"] is True
    assert replay["result"] == compact["result"]
    assert _run(_snapshot_counts()) == after_compact_counts
    # 不存在的 artifact 在命令占位前就 404，失败不落命令占位，同一 command id
    # 可在目标存在后重试（artifact 采纳成功用例见 test_agent_adopt_artifact.py）。
    retry = _post(
        env,
        {
            "command_id": "cmd-adopt-1",
            "request_id": "req-adopt-1",
            "command_type": "adopt_artifact",
            "payload": {"artifact_id": "artifact-1"},
        },
        expected=404,
    ).json()
    assert retry["code"] == "artifact_not_found"
    assert _run(_snapshot_counts()) == after_compact_counts


def test_adopt_artifact_http_writes_effect_adopts_and_is_idempotent(env):
    _run(_seed_novel(env.factory))

    async def _seed() -> str:
        async with env.factory() as db:
            db.add(
                ProjectSetting(
                    root_path="/tmp/book-n1-u1",
                    key="world",
                    content=json.dumps(
                        {
                            "no_power": False,
                            "stage": "旧舞台",
                            "power": "",
                            "cost": "",
                            "history": [],
                            "factions": [],
                            "constraints": [],
                            "extra": [],
                        },
                        ensure_ascii=False,
                    ),
                    version=1,
                )
            )
            session = await repo.create_session(
                db,
                user_id="u1",
                novel_id="n1",
                thread_key="tab",
                make_current=True,
                now=_t(0),
            )
            run = await repo.create_run(
                db,
                user_id="u1",
                novel_id="n1",
                thread_key="tab",
                session_id=session.id,
                now=_t(0),
            )
            artifact = await artifact_service.upsert_tool_artifact(
                db,
                session_id=session.id,
                novel_id="n1",
                run_id=run.id,
                card_id="step-1",
                kind="text",
                payload={
                    "topic": "世界舞台",
                    "draft": "新舞台内容",
                    "origin": "divergent",
                    "value": None,
                    "shape": "text",
                },
                now=_t(1),
            )
            await db.commit()
            return artifact.id

    artifact_id = _run(_seed())
    body = {
        "command_id": "cmd-adopt-http-1",
        "request_id": "req-adopt-http-1",
        "command_type": "adopt_artifact",
        "payload": {
            "artifact_id": artifact_id,
            "expected_target_version": "1",
        },
    }
    accepted = _post(env, body).json()
    assert accepted["ok"] is True
    assert accepted["type"] == "adopt_artifact"
    assert accepted["replayed"] is False
    result = accepted["result"]
    assert result["outcome"] == "adopted"
    assert result["applied"] is True
    assert result["artifact_id"] == artifact_id
    assert result["artifact_status"] == "adopted"
    assert result["version_changed"] is False
    assert result["field_path"] == "world.stage"
    assert result["version_before"] == 1 and result["version_after"] == 2
    effect_id = result["effect_id"]
    assert effect_id == result["effects"][0]["id"]
    assert result["effects"][0]["undoable"] is True

    # 同 command id 重放原结果；GET 回执也是同一结果，不重复写业务/effect。
    replay = _post(env, body).json()
    assert replay["replayed"] is True
    assert replay["result"] == result
    fetched = _command_receipt(env, "cmd-adopt-http-1")
    assert fetched["result"] == result

    # 新 command id 再采纳同一张已 adopted 卡：409 + 可刷新 code，不写成功。
    conflict = _post(
        env,
        {
            "command_id": "cmd-adopt-http-2",
            "command_type": "adopt_artifact",
            "payload": {"artifact_id": artifact_id},
        },
        expected=409,
    ).json()
    assert conflict["ok"] is False
    assert conflict["code"] == "artifact_already_adopted"
    assert conflict["details"]["artifact_id"] == artifact_id

    # 写 effect 可从同一条命令链撤销（版本保护）。
    undo = _post(
        env,
        {
            "command_id": "cmd-undo-adopt-http",
            "command_type": "undo_effect",
            "payload": {"effect_id": effect_id, "expected_version": 2},
        },
    ).json()
    assert undo["ok"] is True
    assert undo["result"]["outcome"] == "undone"

    async def _check() -> None:
        async with env.factory() as db:
            setting = await db.get(
                ProjectSetting, ("/tmp/book-n1-u1", "world")
            )
            assert setting.version == 3
            assert json.loads(setting.content)["stage"] == "旧舞台"
            artifact = await db.get(AgentArtifact, artifact_id)
            assert artifact.status == "adopted"

    _run(_check())


# ── 3. 队列编辑/移除/继续与 cancel_run ───────────────────────────────


def test_queue_edit_remove_continue_and_cancel_http(env):
    _run(_seed_novel(env.factory))
    accepted = _post(
        env,
        {
            "command_id": "q-submit-1",
            "request_id": "q-req-1",
            "command_type": "submit_input",
            "payload": {"novel_id": "n1", "thread_key": "tab", "text": "原消息"},
        },
    ).json()
    inbox_id = accepted["inbox_id"]
    message_id = accepted["message_id"]

    edit_body = {
        "command_id": "q-edit-1",
        "command_type": "queue_edit",
        "payload": {
            "inbox_id": inbox_id,
            "snapshot": {"prose_text": "编辑后的快照", "tool_hint": "改写"},
        },
    }
    edited = _post(env, edit_body).json()
    assert edited["ok"] is True
    assert edited["outcome"] == "edited"
    assert edited["applied"] is True
    assert edited["inbox_id"] == inbox_id
    assert edited["status"] == "queued"
    assert edited["result"]["inbox_id"] == inbox_id
    replay = _post(env, edit_body).json()
    assert replay["replayed"] is True
    assert replay["inbox_id"] == inbox_id
    conflict = _post(
        env,
        {**edit_body, "payload": {"inbox_id": inbox_id, "snapshot": {"prose_text": "另一个"}}},
        expected=409,
    ).json()
    assert conflict["code"] == "command_conflict"

    # 编辑不改变 request 映射里的 user message 身份
    mapped = _mapping(env, "q-req-1")
    assert mapped["inbox_id"] == inbox_id
    assert mapped["message_id"] == message_id
    assert mapped["run_id"] is None

    remove_body = {
        "command_id": "q-remove-1",
        "command_type": "queue_remove",
        "payload": {"inbox_id": inbox_id},
    }
    removed = _post(env, remove_body).json()
    assert removed["outcome"] == "removed"
    assert removed["applied"] is True
    assert removed["status"] == "removed"
    assert removed["inbox_id"] == inbox_id
    assert _mapping(env, "q-req-1")["inbox_status"] == "removed"
    # 同 id 重放：仍是首次结果
    assert _post(env, remove_body).json()["replayed"] is True
    # 已移除项编辑：409 inbox_state，不落占位
    late_edit = _post(
        env,
        {
            "command_id": "q-edit-late",
            "command_type": "queue_edit",
            "payload": {"inbox_id": inbox_id, "snapshot": {"prose_text": "迟到"}},
        },
        expected=409,
    ).json()
    assert late_edit["code"] == "inbox_state"
    late_edit_retry = _post(
        env,
        {
            "command_id": "q-edit-late",
            "command_type": "queue_edit",
            "payload": {"inbox_id": inbox_id, "snapshot": {"prose_text": "迟到"}},
        },
        expected=409,
    ).json()
    assert late_edit_retry["code"] == "inbox_state"

    # 暂停队列：首条 run 收口 cancelled 后其余项 paused/user_stop
    async def _seed_paused_thread():
        async with env.factory() as db:
            first = await queue.enqueue_input_for_thread(
                db,
                user_id="u1",
                novel_id="n1",
                thread_key="tab2",
                request_id="paused-0",
                payload_json={"prose_text": "零"},
                now=_t(1),
            )
            assert first.run is not None
            for index in (1, 2):
                await queue.enqueue_input_for_thread(
                    db,
                    user_id="u1",
                    novel_id="n1",
                    thread_key="tab2",
                    request_id=f"paused-{index}",
                    payload_json={"prose_text": str(index)},
                    auto_schedule=False,
                    now=_t(1 + index),
                )
            await db.commit()
            run_id = first.run.id
        async with env.factory() as db:
            await queue.apply_run_outcome(
                db,
                run_id=run_id,
                status="cancelled",
                status_reason="user_stop",
                now=_t(10),
            )
            await db.commit()
            items = await repo.list_inbox_items(
                db, user_id="u1", novel_id="n1", thread_key="tab2"
            )
            return [item.status for item in items]

    assert _run(_seed_paused_thread()) == ["paused", "paused"]

    continue_body = {
        "command_id": "continue-one-1",
        "command_type": "continue_one",
        "payload": {"novel_id": "n1", "thread_key": "tab2"},
    }
    continued = _post(env, continue_body).json()
    assert continued["ok"] is True
    assert continued["outcome"] == "continued"
    assert continued["applied"] is True
    assert continued["run_id"]
    assert continued["inbox_id"] == continued["result"]["dispatched_inbox_id"]
    assert len(continued["result"]["released_item_ids"]) == 1
    continued_run = continued["run_id"]
    replay_continue = _post(env, continue_body).json()
    assert replay_continue["replayed"] is True
    assert replay_continue["run_id"] == continued_run
    # 不同 command id 再继续：活跃 run 拒绝（409 active_run，可刷新）
    again = _post(
        env,
        {
            "command_id": "continue-one-2",
            "command_type": "continue_one",
            "payload": {"novel_id": "n1", "thread_key": "tab2"},
        },
        expected=409,
    ).json()
    assert again["code"] == "active_run"
    assert again["details"]["run_id"] == continued_run
    assert again["details"]["thread_key"] == "tab2"

    cancelled = _post(
        env,
        {
            "command_id": "cancel-1",
            "command_type": "cancel_run",
            "payload": {"run_id": continued_run},
        },
    ).json()
    assert cancelled["outcome"] == "cancelled"
    assert cancelled["applied"] is True
    assert cancelled["run_id"] == continued_run
    assert cancelled["status"] == "cancelled"
    assert cancelled["status_reason"] == "user_stop"
    # 同 id 重放原收据；新 command id 再取消为 already_terminal（刷新语义）
    assert _post(
        env,
        {
            "command_id": "cancel-1",
            "command_type": "cancel_run",
            "payload": {"run_id": continued_run},
        },
    ).json()["replayed"] is True
    already = _post(
        env,
        {
            "command_id": "cancel-2",
            "command_type": "cancel_run",
            "payload": {"run_id": continued_run},
        },
    ).json()
    assert already["outcome"] == "already_terminal"
    assert already["applied"] is False
    assert already["status"] == "cancelled"

    # 取消后其余 paused 仍在；continue_all 恢复全部并启动一个 run
    cont_all = _post(
        env,
        {
            "command_id": "continue-all-1",
            "command_type": "continue_all",
            "payload": {"novel_id": "n1", "thread_key": "tab2"},
        },
    ).json()
    assert cont_all["ok"] is True
    assert cont_all["applied"] is True
    assert cont_all["run_id"]
    assert len(cont_all["result"]["released_item_ids"]) == 1
    assert cont_all["outcome"] == "continued"
    assert _post(
        env,
        {
            "command_id": "continue-all-1",
            "command_type": "continue_all",
            "payload": {"novel_id": "n1", "thread_key": "tab2"},
        },
    ).json()["replayed"] is True


# ── 4. /new、continue_session、清空归档会话、/auth ───────────────────


def test_new_continue_session_clear_archived_and_auth_http(env):
    _run(_seed_novel(env.factory))
    # 书级 allow_book 变更仅有效 MAX 可做；本用例验证其它命令时把测试本地账号
    # 升到 MAX（同 env 配置路径，不改产品判定逻辑）。
    cfg = auth_service.get_local_config()
    cfg["tier"] = "max"
    auth_service.save_local_config(cfg)
    new_body = {
        "command_id": "new-1",
        "type": "/new",
        "payload": {"novel_id": "n1", "thread_key": "tab"},
    }
    first = _post(env, new_body).json()
    assert first["ok"] is True
    assert first["command_type"] == "new"
    assert first["type"] == "new"
    assert first["outcome"] == "created"
    assert first["applied"] is True
    session_1 = first["session_id"]
    assert session_1 and first["result"]["current_session_id"] == session_1
    assert first["result"]["previous_session_id"] is None
    assert _post(env, new_body).json()["replayed"] is True
    assert _post(env, new_body).json()["session_id"] == session_1

    second = _post(
        env,
        {
            "command_id": "new-2",
            "command_type": "new",
            "payload": {"novel_id": "n1", "thread_key": "tab"},
        },
    ).json()
    session_2 = second["session_id"]
    assert session_2 and session_2 != session_1
    assert second["result"]["previous_session_id"] == session_1

    # continue_session：显式切回 s1；陈旧 expected 指针 → 409 current_session_changed
    switched = _post(
        env,
        {
            "command_id": "continue-session-1",
            "command_type": "continue_session",
            "payload": {
                "session_id": session_1,
                "expected_current_session_id": session_2,
            },
        },
    ).json()
    assert switched["outcome"] == "switched"
    assert switched["applied"] is True
    assert switched["session_id"] == session_1
    assert switched["result"]["current_session_id"] == session_1

    stale = _post(
        env,
        {
            "command_id": "continue-session-stale",
            "command_type": "continue_session",
            "payload": {
                "session_id": session_2,
                "expected_current_session_id": session_2,
            },
        },
        expected=409,
    ).json()
    assert stale["code"] == "current_session_changed"
    assert stale["details"]["expected_current_session_id"] == session_2

    resume_2 = _post(
        env,
        {
            "command_id": "continue-session-2",
            "command_type": "continue_session",
            "payload": {
                "session_id": session_2,
                "expected_current_session_id": session_1,
            },
        },
    ).json()
    assert resume_2["applied"] is True
    assert resume_2["session_id"] == session_2

    # 清空归档会话：s1 非当前，可清空；同 id 重放
    clear_body = {
        "command_id": "clear-1",
        "command_type": "clear_archived_session",
        "payload": {"session_id": session_1},
    }
    cleared = _post(env, clear_body).json()
    assert cleared["outcome"] == "cleared"
    assert cleared["applied"] is True
    assert cleared["session_id"] == session_1
    assert cleared["result"]["session_id"] == session_1
    assert _post(env, clear_body).json()["replayed"] is True

    # 清空当前会话 → 409 session_clear_not_allowed
    not_allowed = _post(
        env,
        {
            "command_id": "clear-current",
            "command_type": "clear_archived_session",
            "payload": {"session_id": session_2},
        },
        expected=409,
    ).json()
    assert not_allowed["code"] == "session_clear_not_allowed"

    # /auth alias：先查询再改档，幂等重放
    auth_query = _post(
        env,
        {
            "command_id": "auth-query-1",
            "command_type": "/auth",
            "payload": {"novel_id": "n1"},
        },
    ).json()
    assert auth_query["command_type"] == "auth"
    assert auth_query["outcome"] == "queried"
    assert auth_query["applied"] is False
    assert auth_query["result"]["allowed_tiers"] == ["confirm_each", "allow_book"]

    auth_set_body = {
        "command_id": "auth-set-1",
        "command_type": "auth",
        "payload": {"novel_id": "n1", "tier": "allow_book"},
    }
    auth_set = _post(env, auth_set_body).json()
    assert auth_set["outcome"] == "changed"
    assert auth_set["applied"] is True
    assert auth_set["result"]["tier"] == "allow_book"
    assert auth_set["result"]["previous_tier"] == "confirm_each"
    assert _post(env, auth_set_body).json()["replayed"] is True
    auth_after = _post(
        env,
        {
            "command_id": "auth-query-2",
            "command_type": "auth",
            "payload": {"novel_id": "n1"},
        },
    ).json()
    assert auth_after["result"]["tier"] == "allow_book"


def test_auth_allow_book_requires_max_http(env):
    _run(_seed_novel(env.factory))
    denied = _post(
        env,
        {
            "command_id": "auth-nonmax-set",
            "command_type": "auth",
            "payload": {"novel_id": "n1", "tier": "allow_book"},
        },
        expected=409,
    ).json()
    assert denied["code"] == "max_required"
    assert denied["details"] == {
        "feature": "assistant-execute",
        "tier_required": "max",
    }
    queried = _post(
        env,
        {
            "command_id": "auth-nonmax-query",
            "command_type": "auth",
            "payload": {"novel_id": "n1"},
        },
    ).json()
    assert queried["result"]["tier"] == "confirm_each"
    lowered = _post(
        env,
        {
            "command_id": "auth-nonmax-confirm",
            "command_type": "auth",
            "payload": {"novel_id": "n1", "tier": "confirm_each"},
        },
    ).json()
    assert lowered["result"]["tier"] == "confirm_each"


# ── 5. approval / interaction HTTP 已实现命令 ─────────────────────────


def test_approval_and_interaction_http_commands(env):
    seed = _run(_seed_approval_env(env.factory))
    approval_id = seed["approval_id"]
    approve_body = {
        "command_id": "approve-http-1",
        "request_id": "approve-request-1",
        "command_type": "approve",
        "payload": {"approval_id": approval_id},
    }
    approved = _post(env, approve_body).json()
    assert approved["ok"] is True
    assert approved["command_type"] == "approve"
    assert approved["request_id"] == "approve-request-1"
    assert approved["result"]["status"] == "approved"
    assert approved["result"]["outcome"] == "applied"
    assert approved["applied"] is True
    assert approved["status"] == "approved"
    assert approved["run_id"] == seed["run_id"]
    # 同 id 重放：原收据
    replayed = _post(env, approve_body).json()
    assert replayed["replayed"] is True
    assert replayed["result"] == approved["result"]
    # 命令查询与接受收据稳定一致（含 envelope request_id）
    queried_approve = _command_receipt(env, "approve-http-1")
    assert queried_approve["request_id"] == "approve-request-1"
    assert queried_approve["status"] == "approved"
    assert queried_approve["result"]["request_id"] == "approve-request-1"
    # 新 command id 迟到批准：200 already_processed（刷新语义，不重复事件）
    late = _post(
        env,
        {
            "command_id": "approve-http-2",
            "command_type": "approve",
            "payload": {"approval_id": approval_id},
        },
    ).json()
    assert late["outcome"] == "already_processed"
    assert late["applied"] is False

    # deny 另一张卡
    deny_id = _run(_add_runtime_approval(env.factory, seed))
    denied = _post(
        env,
        {
            "command_id": "deny-http-1",
            "command_type": "deny",
            "payload": {"approval_id": deny_id, "reason": "不批准"},
        },
    ).json()
    assert denied["result"]["status"] == "denied"
    assert denied["applied"] is True
    # 重复 deny（新 id）→ already_processed
    assert _post(
        env,
        {
            "command_id": "deny-http-2",
            "command_type": "deny",
            "payload": {"approval_id": deny_id},
        },
    ).json()["outcome"] == "already_processed"

    # 跨用户审批：404 approval_not_found，不泄漏存在性
    env.current["id"] = "u2"
    cross = _post(
        env,
        {
            "command_id": "approve-u2",
            "command_type": "approve",
            "payload": {"approval_id": approval_id},
        },
        expected=404,
    ).json()
    assert cross["code"] == "approval_not_found"
    env.current["id"] = "u1"

    # interaction：edit → stale revision 409 → approve → 终态重复刷新
    async def _create_interaction():
        async with env.factory() as db:
            result = await interaction.create_interaction(
                db,
                user_id="u1",
                kind=interaction.KIND_WRITING_RULE_CONFIRM,
                original_text="原提案",
                novel_id="n1",
                session_id=seed["session_id"],
                target_key="rule-http-1",
                now=_t(3),
            )
            await db.commit()
            return result.interaction.id

    interaction_id = _run(_create_interaction())
    edit_body = {
        "command_id": "ie-http-1",
        "command_type": "interaction_edit",
        "payload": {
            "interaction_id": interaction_id,
            "revision": 1,
            "final_text": "作者修改后的规则",
        },
    }
    edited = _post(env, edit_body).json()
    assert edited["outcome"] == "applied"
    assert edited["status"] == "pending"
    assert edited["result"]["revision"] == 2
    assert edited["applied"] is True

    stale_edit = _post(
        env,
        {
            "command_id": "ie-http-stale",
            "command_type": "interaction_edit",
            "payload": {
                "interaction_id": interaction_id,
                "revision": 1,
                "final_text": "旧 revision",
            },
        },
        expected=409,
    ).json()
    assert stale_edit["code"] == "interaction_revision_conflict"
    assert stale_edit["details"]["actual_revision"] == 2

    approved_interaction = _post(
        env,
        {
            "command_id": "ia-http-1",
            "command_type": "interaction_approve",
            "payload": {
                "interaction_id": interaction_id,
                "revision": 2,
                "final_text": "最终规则",
            },
        },
    ).json()
    assert approved_interaction["status"] == "approved"
    assert approved_interaction["result"]["revision"] == 3
    again_interaction = _post(
        env,
        {
            "command_id": "ia-http-2",
            "command_type": "interaction_approve",
            "payload": {"interaction_id": interaction_id, "revision": 3},
        },
    ).json()
    assert again_interaction["outcome"] == "already_processed"
    assert again_interaction["applied"] is False

    # 跨用户交互 404 interaction_not_found
    env.current["id"] = "u2"
    cross_interaction = _post(
        env,
        {
            "command_id": "ia-u2",
            "command_type": "interaction_approve",
            "payload": {"interaction_id": interaction_id, "revision": 3},
        },
        expected=404,
    ).json()
    assert cross_interaction["code"] == "interaction_not_found"
    env.current["id"] = "u1"


# ── 6. undo_effect HTTP 成功 + 已撤销冲突 ─────────────────────────────


def test_undo_effect_http_success_replay_and_conflict(env):
    async def _seed_effect():
        async with env.factory() as db:
            db.add(_novel())
            await db.flush()
            volume = Volume(
                project_id="n1",
                volume_no=1,
                title="旧卷名",
                summary="旧主旨",
                core_conflict="旧冲突",
                ending="旧结尾",
                chapter_target=3,
                antagonist_type="人物",
                antagonist_line="旧反派",
            )
            db.add(volume)
            await db.flush()
            session = await repo.create_session(
                db,
                user_id="u1",
                novel_id="n1",
                thread_key="tab",
                make_current=True,
                now=_t(0),
            )
            run = await repo.create_run(
                db,
                user_id="u1",
                novel_id="n1",
                thread_key="tab",
                session_id=session.id,
                now=_t(0),
            )
            receipt = await repo.append_message(
                db,
                session.id,
                role="assistant",
                kind="write_receipt",
                content="助手写入回执",
                run_id=run.id,
                user_id="u1",
            )
            await db.commit()
            out = await volume_effects.write_volume_fields_with_effect(
                db,
                run_id=run.id,
                user_id="u1",
                ref="vol-1",
                fields={"title": "新卷名"},
                tool_call_id="call-title",
                receipt_message_id=receipt.id,
            )
            await db.commit()
            return out["effects"][0]["id"]

    effect_id = _run(_seed_effect())
    body = {
        "command_id": "undo-http-1",
        "command_type": "undo_effect",
        "payload": {"effect_id": effect_id, "expected_version": 2},
    }
    undone = _post(env, body).json()
    assert undone["ok"] is True
    assert undone["outcome"] == "undone"
    assert undone["result"]["effect_id"] == effect_id
    assert undone["result"]["restored"] == "旧卷名"
    assert undone["result"]["version_after"] == 3
    assert undone["message_id"] == undone["result"]["receipt_message_id"]
    assert undone["replayed"] is False
    # 同 id 重放：原收据、不重复写
    replay = _post(env, body).json()
    assert replay["replayed"] is True
    assert replay["result"] == undone["result"]
    # 新 command id 撤销已撤销 effect → 409 effect_already_undone
    already = _post(
        env,
        {
            "command_id": "undo-http-2",
            "command_type": "undo_effect",
            "payload": {"effect_id": effect_id},
        },
        expected=409,
    ).json()
    assert already["code"] == "effect_already_undone"
    assert already["retryable"] is False
    # 不存在的 effect → 409 effect_not_found
    missing = _post(
        env,
        {
            "command_id": "undo-http-missing",
            "command_type": "undo_effect",
            "payload": {"effect_id": "no-such-effect"},
        },
        expected=409,
    ).json()
    assert missing["code"] == "effect_not_found"
    # 跨用户 undo → 404 或不泄漏；当前用户不存在该 effect 时也是 effect 错误
    # （命令服务对不归属的 effect 统一返回 effect_not_found，不泄漏存在性）
    env.current["id"] = "u2"
    other = _post(
        env,
        {
            "command_id": "undo-u2",
            "command_type": "undo_effect",
            "payload": {"effect_id": effect_id},
        },
        expected=409,
    ).json()
    assert other["code"] == "effect_not_found"
    env.current["id"] = "u1"


# ── 7. 账号 logout / switch ───────────────────────────────────────────


def test_account_logout_and_switch_http_commands(env):
    _run(_seed_novel(env.factory))
    _post(
        env,
        {
            "command_id": "acct-submit-1",
            "request_id": "acct-req-1",
            "command_type": "submit_input",
            "payload": {"novel_id": "n1", "thread_key": "tab", "text": "运行中消息"},
        },
    ).json()
    second = _post(
        env,
        {
            "command_id": "acct-submit-2",
            "request_id": "acct-req-2",
            "command_type": "submit_input",
            "payload": {"novel_id": "n1", "thread_key": "tab", "text": "排队消息"},
        },
    ).json()

    async def _dispatch():
        async with env.factory() as db:
            results = await queue.dispatch_available(db, user_id="u1", now=_t(5))
            await db.commit()
            return results[0].run.id

    run_id = _run(_dispatch())
    logout_body = {
        "command_id": "logout-http-1",
        "command_type": "account.logout",
        "payload": {},
    }
    logout = _post(env, logout_body).json()
    assert logout["ok"] is True
    assert logout["command_type"] == "account.logout"
    assert logout["outcome"] == "logged_out"
    assert logout["applied"] is True
    assert logout["result"]["action"] == "logout"
    assert logout["result"]["reason"] == "logout"
    assert run_id in logout["result"]["cancelled_run_ids"]
    assert second["inbox_id"] in logout["result"]["held_item_ids"]
    assert logout["result"]["held_count"] == 1
    assert logout["result"]["history_preserved"] is True
    # 幂等重放：原结果，不重复取消/暂挂
    replay = _post(env, logout_body).json()
    assert replay["replayed"] is True
    assert replay["result"] == logout["result"]

    async def _state():
        async with env.factory() as db:
            row = await db.get(AgentRun, run_id)
            inbox = await db.get(AgentInbox, second["inbox_id"])
            return row.status, inbox.status, inbox.status_reason

    assert _run(_state()) == ("cancelled", "held_after_logout", "logout")

    switch = _post(
        env,
        {
            "command_id": "switch-http-1",
            "command_type": "account.switch",
            "payload": {},
        },
    ).json()
    assert switch["outcome"] == "switched"
    assert switch["result"]["reason"] == "account_switch"
    assert switch["result"]["action"] == "account_switch"

    async def _state2():
        async with env.factory() as db:
            inbox = await db.get(AgentInbox, second["inbox_id"])
            return inbox.status, inbox.status_reason

    assert _run(_state2()) == ("held_after_logout", "account_switch")


def test_account_cleanup_http_command_persisted_false_receipt(env):
    _run(_seed_novel(env.factory))
    _post(
        env,
        {
            "command_id": "cleanup-submit-1",
            "request_id": "cleanup-req-1",
            "command_type": "submit_input",
            "payload": {"novel_id": "n1", "thread_key": "tab", "text": "将被清理"},
        },
    )

    async def _mark_deleted():
        async with env.factory() as db:
            await account_service.ensure_deleted_state(
                db, user_id="u1", signal_version=1
            )
            await db.commit()

    _run(_mark_deleted())
    cleanup = _post(
        env,
        {"command_id": "cleanup-1", "command_type": "account.cleanup", "payload": {}},
    ).json()
    assert cleanup["ok"] is True, cleanup
    assert cleanup["command_type"] == "account.cleanup"
    assert cleanup["persisted"] is False
    assert cleanup["result"]["cleanup_status"] == "done"
    assert cleanup["result"]["outcome"] in ("cleaned", "already_done")
    # 成功清理删除了该账号全部命令/队列/消息（回执按持久账号状态承接幂等）
    async def _after():
        async with env.factory() as db:
            return (
                await _count(db, AgentCommand),
                await _count(db, AgentInbox),
                await _count(db, AgentMessage),
            )

    assert _run(_after()) == (0, 0, 0)
    # 已 done：再次 cleanup 返回幂等空操作（不重新写命令表，不丢作品）
    again = _post(
        env,
        {"command_id": "cleanup-2", "command_type": "account.cleanup_retry", "payload": {}},
    ).json()
    assert again["ok"] is True
    assert again["persisted"] is False
    assert again["outcome"] == "already_done"
    assert _run(_after()) == (0, 0, 0)


# ── 8. 命令收据查询的进行中占位 + 并发重试安全 ───────────────────────


def test_command_receipt_in_progress_and_concurrent_retry_safety(env):
    _run(_seed_novel(env.factory))

    async def _claim_placeholder():
        async with env.factory() as db:
            await repo.claim_command(
                db,
                command_id=NEW_PLACEHOLDER_ID,
                user_id="u1",
                command_type="new",
                payload_json={"novel_id": "n1", "thread_key": "tab"},
                novel_id="n1",
                thread_key="tab",
            )
            await db.commit()

    _run(_claim_placeholder())
    pending = env.client.get(f"{SYNC_PREFIX}/commands/{NEW_PLACEHOLDER_ID}")
    assert pending.status_code == 409, pending.text
    pending_body = pending.json()
    assert pending_body["ok"] is False
    assert pending_body["code"] == "command_in_progress"
    assert pending_body["retryable"] is True
    assert pending.headers.get("retry-after") == "1"

    body = {
        "command_id": "concurrent-submit-1",
        "request_id": "concurrent-req-1",
        "command_type": "submit_input",
        "payload": {"novel_id": "n1", "thread_key": "tab", "text": "并发重试"},
    }

    async def _concurrent():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver"
        ) as client:
            responses = await asyncio.gather(
                client.post(COMMANDS_URL, json=body),
                client.post(COMMANDS_URL, json=body),
            )
        return [
            (response.status_code, response.json())
            for response in responses
        ]

    results = _run(_concurrent())
    statuses = [status for status, _ in results]
    for status in statuses:
        assert status in (200, 409, 503), results
    if any(status == 409 for status in statuses):
        for status, doc in results:
            if status == 409:
                assert doc["code"] == "command_in_progress"
                assert doc["retryable"] is True
    if any(status == 503 for status in statuses):
        for status, doc in results:
            if status == 503:
                assert doc["code"] == "command_store_unavailable"
                assert doc["retryable"] is True
    successes = [doc for status, doc in results if status == 200]
    assert successes, results
    assert all(doc["inbox_id"] for doc in successes)
    assert len({doc["inbox_id"] for doc in successes}) == 1
    assert all(doc["request_id"] == "concurrent-req-1" for doc in successes)
    # 至少一次真实执行，不会重复执行出两个 inbox
    assert any(doc["replayed"] is False for doc in successes)

    async def _count_inbox():
        async with env.factory() as db:
            return await _count(
                db, AgentInbox, AgentInbox.request_id == "concurrent-req-1"
            )

    assert _run(_count_inbox()) == 1
    # 无论前面是 in-progress/503 还是另一个 200 replay，同 body 再试都收敛为原收据
    retry = _post(env, body).json()
    assert retry["ok"] is True
    assert retry["replayed"] is True
    assert retry["request_id"] == "concurrent-req-1"
    assert _run(_count_inbox()) == 1
