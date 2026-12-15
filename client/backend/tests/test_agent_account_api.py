"""c-agent-runtime-sqlite 3.7：本地后端账号 HTTP 入口 / deleted 持久信号测试。"""

from __future__ import annotations

import asyncio
import base64
import json
import sqlite3
import time
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

import db as db_module
import main as main_module
import models  # noqa: F401 — 注册 Base.metadata 全部表
from assistant import agent_account_service as account
from auth_local import middleware, service
from auth_local.middleware import get_current_user
from db import Base
from main import app
from models.agent_runtime import (
    AgentAccountState,
    AgentApproval,
    AgentInbox,
    AgentMaintenanceFence,
    AgentMessage,
    AgentMigrationRecord,
    AgentRun,
    AgentScopeEvent,
    AgentSession,
    AgentThread,
)
from models.api_config import ApiConfig
from models.assistant import (
    AssistantPersona,
    BookAgentMemory,
    BookDecision,
    WriterProfile,
    WriterProfileEvent,
)
from models.kb import KbBookEntry, KbEntry
from models.project import Novel
from models.project_setting import ProjectSetting
from models.user import User

TRIGGER = "injected_account_cleanup_api_failure"


def _run(coro):
    return asyncio.run(coro)


def _jwt(payload: dict) -> str:
    def _b64(raw: bytes) -> str:
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()

    head = _b64(b'{"alg":"HS256","typ":"JWT"}')
    return f"{head}.{_b64(json.dumps(payload).encode())}.sig"


def _expired_token() -> str:
    return _jwt({"sub": "u1", "username": "u1", "exp": time.time() - 3600})


def _write_cfg(env, **updates) -> dict:
    cfg = json.loads(env.config_path.read_text(encoding="utf-8"))
    cfg.update(updates)
    service.save_local_config(cfg)
    return cfg


@pytest.fixture()
def env(tmp_path, monkeypatch):
    db_path = tmp_path / "agent_account_api.db"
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
    monkeypatch.setattr(db_module, "async_session", factory)

    data_root = tmp_path / "data"
    data_root.mkdir()
    config_path = data_root / "config.json"
    monkeypatch.setattr(service, "CONFIG_DIR", str(data_root))
    monkeypatch.setattr(service, "CONFIG_FILE", str(config_path))
    monkeypatch.setattr(middleware, "CONFIG_FILE", str(config_path))
    service._reset_config_cache()
    service.save_local_config(
        {
            "pc_hash": "pc-api-test",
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
        db_path=db_path,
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


async def _seed_account(factory, *, user_id: str, novel_id: str) -> None:
    """种一个账号的最小跨表样例（对话/队列/run/审批/legacy 画像 + 作品保留）。"""
    tag = user_id
    session_id = f"sess-{tag}"
    run_id = f"run-{tag}"
    message_id = f"msg-{tag}"
    async with factory() as db:
        db.add_all(
            [
                User(id=user_id, email=f"{tag}@example.com", password_hash="x"),
                ApiConfig(
                    id=f"cfg-{tag}", user_id=user_id, name="cfg", vendor="openai"
                ),
                Novel(
                    id=novel_id,
                    user_id=user_id,
                    name=f"Book {tag}",
                    slug=f"slug-{tag}",
                    root_path=f"/tmp/book-{tag}",
                ),
                ProjectSetting(
                    root_path=f"/tmp/book-{tag}",
                    key="setting",
                    content='{"x": 1}',
                ),
                KbEntry(
                    id=f"kb-{tag}",
                    user_id=user_id,
                    concept="setting",
                    title="account kb",
                    payload_json="{}",
                ),
                KbBookEntry(
                    id=f"kbb-{tag}",
                    novel_id=novel_id,
                    user_id=user_id,
                    concept="setting",
                    title="book kb",
                    payload_json="{}",
                    src_kind="book_copy",
                ),
                AgentThread(
                    user_id=user_id,
                    novel_id=novel_id,
                    thread_key="tab",
                    current_session_id=session_id,
                    queue_state="queued",
                ),
                AgentSession(
                    id=session_id,
                    user_id=user_id,
                    novel_id=novel_id,
                    thread_key="tab",
                ),
                AgentMessage(
                    id=message_id,
                    session_id=session_id,
                    seq=1,
                    role="user",
                    content=f"对话正文-{tag}",
                    payload_json="{}",
                ),
                AgentRun(
                    id=run_id,
                    user_id=user_id,
                    novel_id=novel_id,
                    thread_key="tab",
                    session_id=session_id,
                    status="running",
                ),
                AgentApproval(
                    id=f"appr-{tag}",
                    user_id=user_id,
                    novel_id=novel_id,
                    thread_key="tab",
                    session_id=session_id,
                    message_id=message_id,
                    run_id=run_id,
                    tool_name="write",
                    status="pending",
                    origin="runtime",
                ),
                AgentScopeEvent(
                    scope_type="user",
                    scope_id=user_id,
                    scope_seq=1,
                    type="grants.changed",
                    payload_json="{}",
                ),
                AgentMigrationRecord(
                    id=f"migr-{tag}",
                    user_id=user_id,
                    attempt_seq=1,
                    status="succeeded",
                ),
                WriterProfile(
                    user_id=user_id,
                    sections_json='{"style": "x"}',
                    paused=False,
                    updated_at="",
                ),
                WriterProfileEvent(
                    id=f"wpe-{tag}",
                    user_id=user_id,
                    novel_id=novel_id,
                    kind="adopted",
                    payload_json="{}",
                    created_at="",
                ),
                AssistantPersona(
                    user_id=user_id, identity_json="{}", updated_at=""
                ),
                BookAgentMemory(
                    id=f"mem-{tag}",
                    novel_id=novel_id,
                    content="memory",
                    created_at="",
                    updated_at="",
                ),
                BookDecision(
                    id=f"dec-{tag}",
                    novel_id=novel_id,
                    decision="d",
                    reason="r",
                    created_at="",
                ),
            ]
        )
        await db.flush()
        for index, (status, reason) in enumerate(
            (
                ("queued", None),
                ("paused", "user_stop"),
                ("held_after_restart", "app_restart"),
            )
        ):
            db.add(
                AgentInbox(
                    id=f"in-{tag}-{index}",
                    user_id=user_id,
                    novel_id=novel_id,
                    thread_key="tab",
                    session_id=session_id,
                    request_id=f"req-{tag}-{index}",
                    payload_json=json.dumps(
                        {"prose_text": f"待处理快照-{tag}"}, ensure_ascii=False
                    ),
                    status=status,
                    status_reason=reason,
                    position=index + 1,
                    maintenance_generation=1,
                )
            )
        await db.commit()


async def _state_of(factory, user_id: str):
    async with factory() as db:
        return await account.get_account_state_view(db, user_id)


async def _create_trigger(engine) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text(
                f"CREATE TRIGGER {TRIGGER} BEFORE DELETE ON agent_messages "
                f"BEGIN SELECT RAISE(ABORT, '{TRIGGER}'); END"
            )
        )


async def _drop_trigger(engine) -> None:
    async with engine.begin() as conn:
        await conn.execute(text(f"DROP TRIGGER IF EXISTS {TRIGGER}"))


def _mock_server(monkeypatch, responses: dict, calls: list | None = None):
    async def fake_call(
        endpoint, method="GET", params=None, json_body=None, with_token=False
    ):
        if calls is not None:
            calls.append(endpoint)
        return responses[endpoint]

    monkeypatch.setattr(service, "call_server_api", fake_call)
    monkeypatch.setattr(service, "_ensure_local_user", _noop_async)


async def _noop_async(*args, **kwargs):
    return None


# ── 1. 受控登出/换号 HTTP 入口 ──────────────────────────────────────


def test_logout_switch_http_idempotent_fence_held_preserve_history(env):
    _run(_seed_account(env.factory, user_id="u1", novel_id="n1"))
    _run(_seed_account(env.factory, user_id="u2", novel_id="n2"))

    r = env.client.post(
        "/api/auth/account/logout", json={"command_id": "api-logout-1"}
    )
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["ok"] is True
    assert d["user_id"] == "u1"
    assert d["action"] == "logout"
    assert d["reason"] == "logout"
    assert d["command_id"] == "api-logout-1"
    assert d["replayed"] is False
    assert d["cancelled_run_ids"] == ["run-u1"]
    assert d["cancelled_approval_ids"] == ["appr-u1"]
    assert d["held_count"] == 3
    assert d["pending_count"] == 3
    assert d["newly_held_count"] == 3
    assert d["history_preserved"] is True
    assert d["fence_id"] and d["fence_generation"] == 1
    assert d["account_state"] is None
    assert d["deleted"] is False and d["cleanup_status"] is None

    async def _after_logout():
        async with env.factory() as db:
            run = await db.get(AgentRun, "run-u1")
            assert run.status == "cancelled" and run.status_reason == "logout"
            approval = await db.get(AgentApproval, "appr-u1")
            assert approval.status == "cancelled"
            items = (
                await db.scalars(
                    select(AgentInbox).where(AgentInbox.user_id == "u1")
                )
            ).all()
            assert len(items) == 3
            assert all(
                item.status == "held_after_logout"
                and item.status_reason == "logout"
                and "待处理快照-u1" in item.payload_json
                for item in items
            )
            assert await db.get(AgentMessage, "msg-u1") is not None
            assert await db.get(BookAgentMemory, "mem-u1") is not None
            assert await db.get(BookDecision, "dec-u1") is not None
            assert await db.get(WriterProfile, "u1") is not None
            assert await db.get(AssistantPersona, "u1") is not None
            assert await db.get(Novel, "n1") is not None

            # 其它账号的 active run / 待处理队列不动。
            u2_run = await db.get(AgentRun, "run-u2")
            assert u2_run.status == "running"
            u2_items = (
                await db.scalars(
                    select(AgentInbox).where(AgentInbox.user_id == "u2")
                )
            ).all()
            assert len(u2_items) == 3
            assert all(item.status != "held_after_logout" for item in u2_items)

            fences = (
                await db.scalars(
                    select(AgentMaintenanceFence).where(
                        AgentMaintenanceFence.scope_type == "user",
                        AgentMaintenanceFence.scope_id == "u1",
                    )
                )
            ).all()
            assert len(fences) == 1 and fences[0].status == "released"

    _run(_after_logout())

    # 同 command id 重放：返回原回执，不新增 fence/取消/暂挂。
    r2 = env.client.post(
        "/api/auth/account/logout", json={"command_id": "api-logout-1"}
    )
    assert r2.status_code == 200
    d2 = r2.json()
    assert d2["replayed"] is True
    assert d2["fence_id"] == d["fence_id"]
    assert d2["cancelled_run_ids"] == d["cancelled_run_ids"]
    assert d2["held_item_ids"] == d["held_item_ids"]
    assert d2["newly_held_count"] == d["newly_held_count"]

    async def _fence_count():
        async with env.factory() as db:
            return int(
                await db.scalar(
                    select(func.count())
                    .select_from(AgentMaintenanceFence)
                    .where(AgentMaintenanceFence.scope_id == "u1")
                )
            )

    assert _run(_fence_count()) == 1

    # 同 command id 换另一个命令类型 → 409，不执行第二次副作用。
    r3 = env.client.post(
        "/api/auth/account/switch", json={"command_id": "api-logout-1"}
    )
    assert r3.status_code == 409
    assert r3.json()["ok"] is False

    # 不带 command id 的重复登出：状态幂等，无新取消/新暂挂，历史仍在。
    r4 = env.client.post("/api/auth/account/logout", json={})
    assert r4.status_code == 200
    d4 = r4.json()
    assert d4["replayed"] is False
    assert d4["cancelled_run_ids"] == []
    assert d4["newly_held_count"] == 0
    assert d4["held_count"] == 3
    assert d4["history_preserved"] is True

    # 换号：当前账号 u2，队列原因=account_switch；u1 历史保持。
    env.current["id"] = "u2"
    r5 = env.client.post(
        "/api/auth/account/switch", json={"command_id": "api-switch-u2"}
    )
    assert r5.status_code == 200, r5.text
    d5 = r5.json()
    assert d5["user_id"] == "u2"
    assert d5["action"] == "account_switch"
    assert d5["reason"] == "account_switch"
    assert d5["cancelled_run_ids"] == ["run-u2"]
    assert d5["held_count"] == 3
    assert d5["history_preserved"] is True

    async def _after_switch():
        async with env.factory() as db:
            u2_items = (
                await db.scalars(
                    select(AgentInbox).where(AgentInbox.user_id == "u2")
                )
            ).all()
            assert all(
                item.status == "held_after_logout"
                and item.status_reason == "account_switch"
                for item in u2_items
            )
            u2_run = await db.get(AgentRun, "run-u2")
            assert u2_run.status == "cancelled"
            assert u2_run.status_reason == "account_switch"
            assert await db.get(AgentMessage, "msg-u1") is not None
            assert await db.get(AgentMessage, "msg-u2") is not None
            assert await db.get(BookAgentMemory, "mem-u2") is not None

    _run(_after_switch())

    r6 = env.client.post(
        "/api/auth/account/switch", json={"command_id": "api-switch-u2"}
    )
    assert r6.status_code == 200 and r6.json()["replayed"] is True


# ── 2. 显式 deleted：失败不 done → 查询 → 重试 → ack → 跨账号 ───────


def test_deleted_cleanup_http_failure_retry_state_ack_and_isolation(env):
    _run(_seed_account(env.factory, user_id="u1", novel_id="n1"))
    _run(_seed_account(env.factory, user_id="u2", novel_id="n2"))
    _run(_create_trigger(env.engine))

    r = env.client.post("/api/auth/account/delete", json={})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["ok"] is True
    assert d["action"] == "account_delete"
    assert d["user_id"] == "u1"
    assert d["deleted"] is True
    assert d["cleanup_status"] == "failed"
    assert d["failed"] is True
    assert d["cleanup_attempts"] == 1
    assert d["last_error"] and TRIGGER in d["last_error"]
    assert d["cleanup"]["performed"] is True
    assert d["cleanup"]["last_error"] == d["last_error"]
    assert d["cleanup_done"] is False
    assert d["needs_cleanup"] is True
    assert d["local_credentials_cleared"] is True

    cfg = json.loads(env.config_path.read_text(encoding="utf-8"))
    assert cfg["token"] == "" and cfg["username"] == ""
    assert cfg["api_key"] == "sk-test" and cfg["pc_hash"] == "pc-api-test"

    # 普通登录凭据已清，状态查询/列表/ack 仍可读（不需要 auth header）。
    r = env.client.get("/api/auth/account/state")
    assert r.status_code == 200
    assert [a["user_id"] for a in r.json()["accounts"]] == ["u1"]

    r = env.client.get("/api/auth/account/state", params={"user_id": "u1"})
    assert r.status_code == 200
    sd = r.json()
    assert sd["ok"] is True and sd["user_id"] == "u1"
    assert sd["deleted"] is True
    assert sd["cleanup_status"] == "failed"
    assert sd["cleanup_attempts"] == 1
    assert TRIGGER in sd["last_error"]
    assert sd["needs_cleanup"] is True and sd["cleanup_done"] is False
    assert sd["account_state"]["user_id"] == "u1"

    r = env.client.get("/api/auth/account/states")
    assert r.status_code == 200
    accounts = r.json()["accounts"]
    assert [a["user_id"] for a in accounts] == ["u1"]
    assert accounts[0]["cleanup_status"] == "failed"

    r = env.client.get("/api/auth/account/cleanup/ack", params={"user_id": "u1"})
    assert r.status_code == 200
    assert r.json()["ack"] is None
    assert r.json()["cleanup_done"] is False

    # 失败时 SAVEPOINT 回滚：数据/队列完整，另一账号更不动。
    async def _failed_data():
        async with env.factory() as db:
            assert await db.get(AgentMessage, "msg-u1") is not None
            items = (
                await db.scalars(
                    select(AgentInbox).where(AgentInbox.user_id == "u1")
                )
            ).all()
            assert len(items) == 3
            assert await db.get(Novel, "n1") is not None
            assert await db.get(AgentMessage, "msg-u2") is not None
            assert await db.get(Novel, "n2") is not None

    _run(_failed_data())

    _run(_drop_trigger(env.engine))
    r = env.client.post(
        "/api/auth/account/cleanup/retry", json={"user_id": "u1"}
    )
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["ok"] is True
    assert d["action"] == "account_cleanup_retry"
    assert d["cleanup_status"] == "done"
    assert d["failed"] is False
    assert d["cleanup_attempts"] == 2
    assert d["last_error"] is None
    assert d["cleanup_done"] is True
    assert d["needs_cleanup"] is False
    assert d["deleted_counts"]["agent_messages"] >= 1
    assert d["deleted_counts"]["agent_inbox"] >= 3
    assert d["deleted_counts"]["agent_runs"] >= 1
    assert d["cancelled_run_ids"] == ["run-u1"]
    assert len(d["cleared_item_ids"]) == 3

    async def _after_done():
        async with env.factory() as db:
            assert await db.get(AgentMessage, "msg-u1") is None
            for model, where in (
                (AgentThread, AgentThread.user_id == "u1"),
                (AgentSession, AgentSession.user_id == "u1"),
                (AgentRun, AgentRun.user_id == "u1"),
                (AgentApproval, AgentApproval.user_id == "u1"),
                (AgentInbox, AgentInbox.user_id == "u1"),
                (AgentMigrationRecord, AgentMigrationRecord.user_id == "u1"),
                (WriterProfile, WriterProfile.user_id == "u1"),
                (AssistantPersona, AssistantPersona.user_id == "u1"),
                (BookAgentMemory, BookAgentMemory.novel_id == "n1"),
                (BookDecision, BookDecision.novel_id == "n1"),
            ):
                row = await db.scalar(
                    select(func.count()).select_from(model).where(where)
                )
                assert int(row or 0) == 0, model.__tablename__
            scope_left = await db.scalar(
                select(func.count())
                .select_from(AgentScopeEvent)
                .where(
                    AgentScopeEvent.scope_type == "user",
                    AgentScopeEvent.scope_id == "u1",
                )
            )
            assert int(scope_left or 0) == 0
            # 作品/配置/知识保留；另一账号全部保留。
            assert await db.get(Novel, "n1") is not None
            assert await db.get(ApiConfig, "cfg-u1") is not None
            assert await db.get(KbEntry, "kb-u1") is not None
            assert await db.get(KbBookEntry, "kbb-u1") is not None
            assert await db.get(User, "u1") is not None
            assert await db.get(AgentMessage, "msg-u2") is not None
            assert await db.get(Novel, "n2") is not None
            state = await account.get_account_state(db, "u1")
            assert state is not None and state.deleted is True
            assert state.cleanup_status == "done"
            assert state.cleanup_attempts == 2

    _run(_after_done())

    r = env.client.get("/api/auth/account/state", params={"user_id": "u1"})
    sd = r.json()
    assert sd["cleanup_status"] == "done"
    assert sd["cleanup_done"] is True

    r = env.client.get("/api/auth/account/cleanup/ack", params={"user_id": "u1"})
    ack = r.json()["ack"]
    assert ack is not None
    assert ack["user_id"] == "u1"
    assert ack["deleted"] is True
    assert ack["cleanup_status"] == "done"
    assert ack["signal_version"] == d["signal_version"]

    # 成功后重试幂等：done 不降级、不重跑、不丢最小状态。
    r = env.client.post("/api/auth/account/cleanup", json={"user_id": "u1"})
    assert r.status_code == 200
    d2 = r.json()
    assert d2["cleanup_status"] == "done"
    assert d2["performed"] is False
    assert d2["cleanup_attempts"] == 2

    r = env.client.post(
        "/api/auth/account/cleanup/retry",
        json={"user_id": "u1", "command_id": "retry-after-done"},
    )
    assert r.status_code == 200
    d3 = r.json()
    assert d3["cleanup_status"] == "done"
    assert d3["performed"] is False
    assert d3["persisted"] is False

    async def _final_state():
        async with env.factory() as db:
            state = await account.get_account_state(db, "u1")
            return state.cleanup_status, state.cleanup_attempts

    assert _run(_final_state()) == ("done", 2)


# ── 3. S端 deleted / 登录检查 / 普通 401 对照 ─────────────────────────


def test_s_deleted_persists_before_clearing_credentials(env, monkeypatch):
    _run(_seed_account(env.factory, user_id="u1", novel_id="n1"))
    _write_cfg(
        env,
        token="jwt-old",
        username="u1",
        tier="yearly",
        expires_at="2030-01-01",
        deletion_pending=False,
    )
    before = json.loads(env.config_path.read_text(encoding="utf-8"))
    _mock_server(monkeypatch, {"check-auth": {"code": 1, "data": {"deleted": True}}})

    # 在“清凭据后的 config 落盘”这一刻检查 deleted 行已持久化（先信号、后清凭据）。
    noticed = {}
    original_save = service.save_local_config

    def _spy_save(cfg):
        if cfg.get("token") == "" and cfg.get("username") == "" and not noticed:
            con = sqlite3.connect(env.db_path)
            try:
                noticed["row"] = con.execute(
                    "SELECT user_id, deleted, cleanup_status "
                    "FROM agent_account_states WHERE user_id = 'u1'"
                ).fetchone()
            finally:
                con.close()
        original_save(cfg)

    monkeypatch.setattr(service, "save_local_config", _spy_save)
    result = _run(service.browser_auth(silent=True))

    assert result["code"] == 1
    data = result["data"]
    assert data["session_invalid"] is True
    assert data["deleted"] is True
    assert data["cleanup_status"] == "pending"
    assert data["cleanup_done"] is False
    assert data["needs_cleanup"] is True
    assert data["user_id"] == "u1"
    assert data["account_state"]["deleted"] is True
    assert noticed["row"] == ("u1", 1, "pending")

    cfg = json.loads(env.config_path.read_text(encoding="utf-8"))
    for key in (
        "token",
        "username",
        "expires_at",
        "last_login_at",
        "entitlement_fetched_at",
    ):
        assert cfg[key] == ""
    assert cfg["tier"] == "none"
    assert cfg["deletion_pending"] is False
    assert cfg["api_key"] == before["api_key"]
    assert cfg["pc_hash"] == before["pc_hash"]
    assert cfg["device_secret"] == before["device_secret"]

    async def _after_signal():
        async with env.factory() as db:
            state = await account.get_account_state(db, "u1")
            assert state is not None and state.deleted is True
            assert state.cleanup_status == "pending"
            assert state.cleanup_attempts == 0
            # 此时只持久化信号，未动助手数据/队列/run。
            assert await db.get(AgentMessage, "msg-u1") is not None
            run = await db.get(AgentRun, "run-u1")
            assert run.status == "running"
            items = (
                await db.scalars(
                    select(AgentInbox).where(AgentInbox.user_id == "u1")
                )
            ).all()
            assert {item.status for item in items} == {
                "queued",
                "paused",
                "held_after_restart",
            }

    _run(_after_signal())

    # 清理走已有 account service：HTTP cleanup 可执行并最终 done，作品/保留表不动。
    r = env.client.post("/api/auth/account/cleanup", json={"user_id": "u1"})
    assert r.status_code == 200
    assert r.json()["cleanup_status"] == "done"
    assert _run(_state_of(env.factory, "u1")).cleanup_status == "done"
    assert _run(_history_count(env.factory, "u1")) == 0


async def _history_count(factory, user_id: str) -> int:
    async with factory() as db:
        return int(
            await db.scalar(
                select(func.count())
                .select_from(AgentMessage)
                .where(
                    AgentMessage.session_id.in_(
                        select(AgentSession.id).where(
                            AgentSession.user_id == user_id
                        )
                    )
                )
            )
            or 0
        )


def test_persisted_deleted_replayed_by_login_check_without_reviving(env, monkeypatch):
    _run(_seed_account(env.factory, user_id="u1", novel_id="n1"))
    _run(_ensure_deleted(env.factory, "u1"))
    _write_cfg(env, token="jwt-old", username="u1", tier="yearly")
    calls: list[str] = []
    _mock_server(
        monkeypatch,
        {
            "check-auth": {
                "code": 0,
                "data": {
                    "token": "new-token-must-not-be-saved",
                    "username": "u1",
                    "tier": "yearly",
                },
            }
        },
        calls,
    )

    result = _run(service.browser_auth(silent=True))
    assert result["code"] == 1
    assert result["data"]["session_invalid"] is True
    assert result["data"]["deleted"] is True
    assert result["data"]["cleanup_status"] == "pending"
    # 持久 deleted 优先于 S端登录刷新：不再触网写回新 token。
    assert calls == []
    cfg = json.loads(env.config_path.read_text(encoding="utf-8"))
    assert cfg["token"] == "" and cfg["username"] == ""
    assert "new-token-must-not-be-saved" not in env.config_path.read_text(
        encoding="utf-8"
    )
    # 未复活：没有新消息，原 run 仍未变。
    async def _no_revive():
        async with env.factory() as db:
            count = await db.scalar(
                select(func.count()).select_from(AgentMessage)
            )
            assert int(count or 0) == 1
            run = await db.get(AgentRun, "run-u1")
            assert run.status == "running"

    _run(_no_revive())

    # 凭据已清后，verify_session 仍可重放 pending deleted（fallback 扫待清理状态）。
    verify = _run(service.verify_session())
    assert verify["valid"] is False
    assert verify["deleted"] is True
    assert verify["cleanup_status"] == "pending"

    r = env.client.post("/api/auth/account/cleanup", json={"user_id": "u1"})
    assert r.status_code == 200 and r.json()["cleanup_status"] == "done"
    verify_after = _run(service.verify_session())
    # done 不阻塞重新登录；最小状态由状态查询接口重放。
    assert verify_after.get("valid") is False
    assert verify_after.get("deleted") is not True
    assert verify_after.get("msg") == "未登录"


async def _ensure_deleted(factory, user_id: str):
    async with factory() as db:
        await account.ensure_deleted_state(db, user_id=user_id)
        await db.commit()


def test_ordinary_auth_failures_do_not_create_deleted_or_touch_assistant_data(
    env, monkeypatch
):
    _run(_seed_account(env.factory, user_id="u1", novel_id="n1"))

    async def _snapshot():
        async with env.factory() as db:
            states = (
                await db.scalars(select(AgentAccountState))
            ).all()
            assert states == []
            assert await db.get(AgentMessage, "msg-u1") is not None
            run = await db.get(AgentRun, "run-u1")
            assert run.status == "running"
            items = (
                await db.scalars(
                    select(AgentInbox).where(AgentInbox.user_id == "u1")
                )
            ).all()
            assert {item.status for item in items} == {
                "queued",
                "paused",
                "held_after_restart",
            }

    # 普通 401/会话失效（无 deleted）：沿用原清凭据行为，不建 deleted、不动数据。
    _write_cfg(env, token="jwt-old", username="u1", tier="yearly")
    _mock_server(monkeypatch, {"check-auth": {"code": 1, "data": {}}})
    result = _run(service.browser_auth(silent=True))
    assert result["code"] == 1
    assert result["data"]["session_invalid"] is True
    assert result["data"]["deleted"] is False
    assert "cleanup_status" not in result["data"]
    cfg = json.loads(env.config_path.read_text(encoding="utf-8"))
    assert cfg["token"] == "" and cfg["username"] == ""
    _run(_snapshot())

    # 本地 token 过期（verify_session）：只返回 valid=False，不写任何状态。
    _write_cfg(
        env,
        token="jwt-old",
        username="u1",
        tier="yearly",
        last_login_at="2020-01-01T00:00:00+00:00",
    )
    verify = _run(service.verify_session())
    assert verify["valid"] is False
    assert verify.get("deleted") is not True
    _run(_snapshot())

    # 配对失败（过期令牌 + pair/exchange 终局拒绝）：pairing_broken，不建 deleted。
    _write_cfg(env, token=_expired_token(), username="u1", tier="yearly")

    async def fake_call(endpoint, **kwargs):
        if endpoint == "check-auth":
            return {"code": 0, "data": {"tier": "yearly"}}
        if endpoint == "pair/exchange":
            return {"code": 1, "msg": "配对失败"}
        raise AssertionError(endpoint)

    monkeypatch.setattr(service, "call_server_api", fake_call)
    pairing = _run(service.browser_auth(silent=True))
    assert pairing["code"] == 1
    assert pairing["data"]["pairing_broken"] is True
    assert pairing["data"].get("deleted") is not True
    _run(_snapshot())


# ── 4. 启动续清 / 旧库缺新表安全降级 / 真实鉴权 ───────────────────────


def test_startup_resume_deleted_cleanup_and_legacy_schema_safety(
    env, monkeypatch, tmp_path
):
    _run(_seed_account(env.factory, user_id="u1", novel_id="n1"))
    _run(_seed_account(env.factory, user_id="u2", novel_id="n2"))
    _run(_ensure_deleted(env.factory, "u1"))
    monkeypatch.setattr(main_module, "async_session", env.factory)

    resumed = _run(main_module.resume_account_cleanups_on_startup())
    assert len(resumed) == 1
    assert resumed[0]["user_id"] == "u1"
    assert resumed[0]["cleanup_status"] == "done"

    async def _after_resume():
        async with env.factory() as db:
            assert await db.get(AgentMessage, "msg-u1") is None
            assert await db.get(AgentMessage, "msg-u2") is not None
            assert await db.get(Novel, "n1") is not None
            state = await account.get_account_state(db, "u1")
            assert state is not None and state.cleanup_status == "done"
            assert state.cleanup_attempts == 1

    _run(_after_resume())

    # 旧库连 agent_account_states 都没有：启动续清必须安全降级，不抛出、不挡启动。
    broken_engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / 'legacy_old.db'}",
        poolclass=NullPool,
        connect_args={"check_same_thread": False},
    )
    broken_factory = async_sessionmaker(broken_engine, expire_on_commit=False)
    monkeypatch.setattr(main_module, "async_session", broken_factory)
    assert _run(main_module.resume_account_cleanups_on_startup()) == []
    _run(broken_engine.dispose())


def test_account_http_requires_existing_auth_and_works_with_real_middleware(env):
    _run(_seed_account(env.factory, user_id="u1", novel_id="n1"))
    saved = app.dependency_overrides.pop(get_current_user)
    try:
        # 无 Bearer → 现有 get_current_user 的 401。
        r = env.client.post("/api/auth/account/logout", json={})
        assert r.status_code == 401
        r = env.client.post("/api/auth/account/delete", json={})
        assert r.status_code == 401
        assert _run(_state_of(env.factory, "u1")) is None

        # 真实中间件：config token + username 匹配 → 通过。
        _write_cfg(
            env,
            token="tok-u1",
            username="u1",
            last_login_at=datetime.now(UTC).isoformat(),
        )
        r = env.client.post(
            "/api/auth/account/logout",
            headers={"Authorization": "Bearer tok-u1"},
            json={},
        )
        assert r.status_code == 200, r.text
        assert r.json()["user_id"] == "u1"

        # 会话状态查询不需要普通登录凭据：清掉 token 后仍 200 可读。
        _write_cfg(env, token="", username="", last_login_at="")
        r = env.client.get(
            "/api/auth/account/state", params={"user_id": "u1"}
        )
        assert r.status_code == 200
    finally:
        app.dependency_overrides[get_current_user] = saved


def test_account_state_http_old_schema_returns_503(env, monkeypatch, tmp_path):
    broken_engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / 'legacy_state.db'}",
        poolclass=NullPool,
        connect_args={"check_same_thread": False},
    )
    broken_factory = async_sessionmaker(broken_engine, expire_on_commit=False)

    async def broken_get_db():
        async with broken_factory() as session:
            yield session

    old = app.dependency_overrides[db_module.get_db]
    app.dependency_overrides[db_module.get_db] = broken_get_db
    try:
        r = env.client.get(
            "/api/auth/account/state", params={"user_id": "u1"}
        )
        assert r.status_code == 503
        body = r.json()
        assert body["ok"] is False
        assert body["code"] == "account_state_unavailable"
    finally:
        app.dependency_overrides[db_module.get_db] = old
        _run(broken_engine.dispose())
