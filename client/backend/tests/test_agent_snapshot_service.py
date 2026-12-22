"""c-agent-runtime-sqlite 1.8: snapshot / overview 只读版本通道测试。"""

import asyncio
import json
from datetime import datetime, timedelta

import pytest
from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import models  # noqa: F401 —— 注册 Base.metadata 全部表
from assistant import agent_account_service as account
from assistant import agent_approval_service as approval
from assistant import agent_interaction_service as interaction
from assistant import agent_queue_service as queue
from assistant import agent_repository as repo
from assistant import agent_scope_service as scope
from assistant import agent_snapshot_service as snapshot
from assistant import profile as profile_mod
from db import Base
from models.agent_runtime import (
    AgentAccountState,
    AgentApproval,
    AgentArtifact,
    AgentAttempt,
    AgentBookGrant,
    AgentEvent,
    AgentInbox,
    AgentInteraction,
    AgentMessage,
    AgentRun,
    AgentScopeEvent,
    AgentSession,
    AgentThread,
)
from models.project import Novel

SECRET = "绝不能出现在普通 snapshot 里的正文"


# ── 测试基座 ─────────────────────────────────────────────────────────


def _new_engine(path):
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


def _run(tmp_path, scenario, name="agent_snapshot.db"):
    path = tmp_path / name

    async def _go():
        engine = _new_engine(path)
        try:
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            factory = async_sessionmaker(engine, expire_on_commit=False)
            await scenario(factory)
        finally:
            await engine.dispose()

    asyncio.run(_go())


def _t(second: int = 0) -> datetime:
    return datetime(2026, 1, 1, 12, 0, 0) + timedelta(seconds=second)


async def _seed_novel(factory, *, user="u1", novel="n1") -> None:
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
    user="u1",
    novel="n1",
    thread="tab",
    make_current=True,
    page_cursor="",
) -> str:
    async with factory() as db:
        row = await repo.create_session(
            db,
            user_id=user,
            novel_id=novel,
            thread_key=thread,
            make_current=make_current,
            page_cursor=page_cursor,
            now=_t(0),
        )
        await db.commit()
        return row.id


async def _count(db, model) -> int:
    return int((await db.scalar(select(func.count()).select_from(model))) or 0)


async def _latest_scope(db, scope_type: str, scope_id: str) -> int:
    return await repo.latest_scope_version(db, scope_type, scope_id)


async def _build_binding(**overrides):
    values = {
        "tool_name": "draft_chapter",
        "tool_policy_hash": "policy-v1",
        "expires_at": _t(3600),
        "args": {"chapter": "c1", "text": "补充一段"},
        "preview": {"title": "将修改第 1 章", "summary": "追加一段"},
        "target_versions": {"chapter:c1": "v1"},
        "tool_call_id": "call-1",
    }
    values.update(overrides)
    return approval.build_binding(**values)


async def _seed_rich(factory):
    """一个含四态队列、活跃 run/attempt、pending 审批/交互、grants 的线程。"""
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
        sid = current.id
        await repo.set_thread_state(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            model_override="model-x",
            thinking_override={"budget": 2048},
        )
        for index in range(1, 5):
            await repo.append_message(
                db,
                sid,
                role="user" if index % 2 else "assistant",
                kind="chat",
                content=f"message-{index}",
                payload_json={"index": index},
                user_id="u1",
            )
        db.add_all(
            [
                AgentArtifact(
                    session_id=sid,
                    kind="plan_snapshot",
                    payload_json=json.dumps(
                        {"title": "计划", "items": [{"done": False}]},
                        ensure_ascii=False,
                    ),
                    target_key="plan:1",
                    target_version="v1",
                    status="adopted",
                    adopted_at=_t(5),
                    created_at=_t(5),
                    origin="runtime",
                ),
                AgentArtifact(
                    session_id=sid,
                    kind="report",
                    payload_json=json.dumps({"title": "卡片"}, ensure_ascii=False),
                    status="pending",
                    created_at=_t(6),
                    origin="runtime",
                ),
            ]
        )
        await db.flush()

        run = await repo.create_run(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            session_id=sid,
            status="waiting_approval",
            policy_snapshot_json={"tier": "confirm_each"},
            model_snapshot_json={"model": "model-x"},
            now=_t(10),
        )
        # 四态待处理 inbox 项；每个项的 payload 都带 prose_text（含嵌套）。
        for index, (request_id, status, reason) in enumerate(
            [
                ("q-queued", "queued", None),
                ("q-paused", "paused", "user_stop"),
                ("q-restart", "held_after_restart", "app_restart"),
                ("q-logout", "held_after_logout", "logout"),
            ],
            start=1,
        ):
            await repo.enqueue_inbox_item(
                db,
                user_id="u1",
                novel_id="n1",
                thread_key="tab",
                session_id=sid,
                request_id=request_id,
                payload_json={
                    "prose_text": f"{SECRET}-{index}",
                    "page": "write",
                    "nested": {"prose_text": f"{SECRET}-nested-{index}", "n": index},
                },
                status=status,
                status_reason=reason,
                now=_t(20 + index),
            )
        await queue.sync_thread_queue_state(
            db, user_id="u1", novel_id="n1", thread_key="tab", now=_t(30)
        )

        attempt = await repo.create_attempt(
            db,
            session_id=sid,
            run_id=run.id,
            status="streaming",
            content="已交付前缀",
            tokens_in=11,
            tokens_out=7,
            user_id="u1",
        )
        approval_message = await repo.append_message(
            db,
            sid,
            role="assistant",
            kind="approval",
            content="请确认这次修改",
            run_id=run.id,
            payload_json={"approval_id_hint": "not-the-id"},
            user_id="u1",
        )
        binding = await _build_binding()
        approval_row = await approval.create_runtime_approval(
            db,
            run_id=run.id,
            user_id="u1",
            message_id=approval_message.id,
            binding=binding,
            now=_t(31),
        )
        created_interaction = await interaction.create_interaction(
            db,
            user_id="u1",
            kind="writing_rule_confirm",
            original_text="写作规矩原提案",
            final_text="写作规矩终稿",
            novel_id="n1",
            session_id=sid,
            target={"chapter": "c1"},
            target_key="rule-1",
            now=_t(32),
        )
        await scope.set_book_grant(
            db, user_id="u1", novel_id="n1", tier="allow_book", now=_t(33)
        )
        await scope.set_profile_paused(db, user_id="u1", paused=True)
        await account.ensure_deleted_state(db, user_id="u1", now=_t(34))
        await db.commit()
        return {
            "session_id": sid,
            "archived_session_id": archived.id,
            "run_id": run.id,
            "attempt_id": attempt.id,
            "approval_id": approval_row.id,
            "message_id": approval_message.id,
            "interaction_id": created_interaction.interaction.id,
        }


# ── 线程 snapshot ───────────────────────────────────────────────────


async def _snapshot_scenario(factory):
    seed = await _seed_rich(factory)
    async with factory() as db:
        result = await snapshot.get_thread_snapshot(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            message_limit=50,
        )
        assert result.snapshot_required is False
        snap = result.snapshot
        assert snap is not None
        assert snap["current_session_id"] == seed["session_id"]
        assert snap["session"]["id"] == seed["session_id"]
        assert snap["session"]["is_current"] is True
        assert snap["read_only"] is False
        assert snap["thread"]["current_session_id"] == seed["session_id"]
        assert snap["thread"]["model_override"] == "model-x"
        assert snap["thread"]["thinking_override"] == {"budget": 2048}
        assert snap["thread"]["state"]["model_override"] == "model-x"
        assert snap["thread"]["state"]["thinking_override"] == {"budget": 2048}

        # 消息按 seq 升序；最后一个游标来自同一事务。
        assert [row["seq"] for row in snap["messages"]] == [1, 2, 3, 4, 5]
        assert snap["messages_page"]["latest_seq"] == 5
        assert snap["messages_page"]["has_more"] is False
        assert snap["last_event_cursor"]["session_id"] == seed["session_id"]
        assert snap["last_event_cursor"]["session_seq"] == await repo.latest_event_seq(
            db, seed["session_id"]
        )

        assert [row["kind"] for row in snap["artifacts"]] == [
            "plan_snapshot",
            "report",
        ]
        assert snap["artifacts"][0]["status"] == "adopted"
        assert snap["artifacts"][0]["adopted_at"] is not None

        active = snap["active_run"]
        assert active["id"] == seed["run_id"]
        assert active["status"] == "waiting_approval"
        assert active["policy_snapshot"] == {"tier": "confirm_each"}
        assert snap["active_attempt"]["id"] == seed["attempt_id"]
        assert snap["active_attempt"]["content"] == "已交付前缀"

        queue_state = snap["queue"]
        assert snap["queue_state"] == "paused"
        assert snap["queue_reason"] == "user_stop"
        assert queue_state["queue_state"] == "paused"
        assert queue_state["queue_reason"] == "user_stop"
        assert queue_state["pending_count"] == 4
        assert queue_state["counts"] == {
            "queued": 1,
            "paused": 1,
            "held_after_restart": 1,
            "held_after_logout": 1,
        }
        assert [item["position"] for item in queue_state["items"]] == [1, 2, 3, 4]
        assert [item["status"] for item in queue_state["items"]] == [
            "queued",
            "paused",
            "held_after_restart",
            "held_after_logout",
        ]
        assert [item["status_reason"] for item in queue_state["items"]] == [
            "thread_busy",
            "user_stop",
            "app_restart",
            "logout",
        ]
        assert all(item["has_prose_text"] is True for item in queue_state["items"])

        assert len(snap["pending_approvals"]) == 1
        pending_approval = snap["pending_approvals"][0]
        assert pending_approval["id"] == seed["approval_id"]
        assert pending_approval["status"] == "pending"
        assert pending_approval["actionable"] is True
        assert pending_approval["preview"]["title"] == "将修改第 1 章"
        assert snap["approvals_page"]["has_more"] is False

        assert [row["id"] for row in snap["session_interactions"]] == [
            seed["interaction_id"]
        ]
        assert snap["session_interactions"][0]["status"] == "pending"
        assert snap["session_interactions"][0]["actionable"] is True
        assert [row["id"] for row in snap["pending_interactions"]] == [
            seed["interaction_id"]
        ]
        assert snap["pending_interactions"][0]["payload"]["final_text"] == "写作规矩终稿"

        assert snap["grants"]["tier"] == "allow_book"
        assert snap["grants"]["configured"] is True
        assert snap["account_state"]["deleted"] is True
        assert snap["account_state"]["cleanup_status"] == "pending"
        assert snap["profile_paused"] is True
        assert snap["context_capacity"] is None  # 未注入 provider 不伪造数字

        assert snap["scopes"]["user"]["scope_id"] == "u1"
        assert snap["scopes"]["book"]["scope_id"] == "n1"
        assert snap["scopes"]["thread"]["scope_id"] == "n1:tab"
        assert snap["scope_versions"]["user"] == await repo.latest_scope_version(
            db, "user", "u1"
        )
        assert snap["scope_versions"]["book"] == await repo.latest_scope_version(
            db, "book", "n1"
        )
        assert snap["scope_versions"]["thread"] == await repo.latest_scope_version(
            db, "thread", "n1:tab"
        )
        assert all(scope["consumed"] is None for scope in snap["scopes"].values())

        # 历史会话分页也来自当前读事务；当前会话/归档都在。
        ids = {row["id"] for row in snap["history_sessions"]}
        assert seed["session_id"] in ids
        assert seed["archived_session_id"] in ids
        assert snap["history_page"]["has_more"] is False


def test_thread_snapshot_aggregates_all_read_only_state(tmp_path):
    _run(tmp_path, _snapshot_scenario)


async def _prose_and_no_write_scenario(factory):
    await _seed_rich(factory)
    models_to_count = [
        AgentThread,
        AgentSession,
        AgentMessage,
        AgentAttempt,
        AgentEvent,
        AgentScopeEvent,
        AgentInbox,
        AgentRun,
        AgentArtifact,
        AgentApproval,
        AgentInteraction,
        AgentAccountState,
        AgentBookGrant,
    ]
    async with factory() as db:
        before = {model.__tablename__: await _count(db, model) for model in models_to_count}
    async with factory() as db:
        result = await snapshot.get_thread_snapshot(
            db, user_id="u1", novel_id="n1", thread_key="tab"
        )
        # 重放一次 snapshot 仍不得写状态。
        again = await snapshot.get_thread_snapshot(
            db, user_id="u1", novel_id="n1", thread_key="tab"
        )
        assert result.snapshot_required is False
        assert again.snapshot_required is False
        text = json.dumps(result.snapshot, ensure_ascii=False)
        assert SECRET not in text
        assert '"prose_text":' not in text
        for item in result.snapshot["queue"]["items"]:
            assert item["has_prose_text"] is True
            assert "prose_text" not in item["payload"]
            assert "prose" not in item["payload"]
            assert item["payload"]["page"] == "write"
            assert "nested" in item["payload"]
            assert "prose_text" not in item["payload"]["nested"]
            assert item["payload"]["nested"]["n"] >= 1
    async with factory() as db:
        after = {model.__tablename__: await _count(db, model) for model in models_to_count}
        assert after == before
        inbox_rows = list((await db.scalars(select(AgentInbox))).all())
        assert all(SECRET in row.payload_json for row in inbox_rows)


def test_snapshot_never_leaks_prose_text_and_has_no_write_side_effects(tmp_path):
    _run(tmp_path, _prose_and_no_write_scenario, name="agent_snapshot_no_write.db")


async def _pagination_scenario(factory):
    await _seed_novel(factory)
    sid = await _seed_session(factory)
    async with factory() as db:
        for index in range(1, 7):
            await repo.append_message(
                db, sid, role="user", content=f"p{index}", user_id="u1"
            )
        await db.commit()

    async with factory() as db:
        latest = await snapshot.get_thread_snapshot(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            message_limit=2,
        )
        assert [row["seq"] for row in latest.snapshot["messages"]] == [5, 6]
        page = latest.snapshot["messages_page"]
        assert page["mode"] == "latest"
        assert page["has_more"] is True
        assert page["latest_seq"] == 6
        assert page["next_before_seq"] == 5

        older = await snapshot.get_thread_snapshot(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            message_limit=2,
            messages_before_seq=5,
        )
        assert [row["seq"] for row in older.snapshot["messages"]] == [3, 4]
        assert older.snapshot["messages_page"]["has_more"] is True
        assert older.snapshot["messages_page"]["next_before_seq"] == 3

        oldest = await snapshot.get_thread_snapshot(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            message_limit=2,
            messages_before_seq=3,
        )
        assert [row["seq"] for row in oldest.snapshot["messages"]] == [1, 2]
        assert oldest.snapshot["messages_page"]["has_more"] is False
        assert oldest.snapshot["messages_page"]["next_before_seq"] is None

        after = await snapshot.get_thread_snapshot(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            message_limit=2,
            messages_after_seq=2,
        )
        assert [row["seq"] for row in after.snapshot["messages"]] == [3, 4]
        assert after.snapshot["messages_page"]["mode"] == "after"
        assert after.snapshot["messages_page"]["has_more"] is True
        assert after.snapshot["messages_page"]["next_after_seq"] == 4

        after_last = await snapshot.get_thread_snapshot(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            message_limit=2,
            messages_after_seq=4,
        )
        assert [row["seq"] for row in after_last.snapshot["messages"]] == [5, 6]
        assert after_last.snapshot["messages_page"]["has_more"] is False
        assert after_last.snapshot["messages_page"]["next_after_seq"] == 6

        with pytest.raises(snapshot.SnapshotValidationError):
            await snapshot.get_thread_snapshot(
                db,
                user_id="u1",
                novel_id="n1",
                thread_key="tab",
                messages_before_seq=3,
                messages_after_seq=1,
            )
        with pytest.raises(snapshot.SnapshotValidationError):
            await snapshot.get_thread_snapshot(
                db,
                user_id="u1",
                novel_id="n1",
                thread_key="tab",
                messages_after_seq=-1,
            )


def test_message_pagination_latest_before_after_has_more(tmp_path):
    _run(tmp_path, _pagination_scenario, name="agent_snapshot_page.db")


async def _cursor_scenario(factory):
    await _seed_novel(factory)
    sid = await _seed_session(factory)
    async with factory() as db:
        for index in range(1, 4):
            await repo.append_event(db, sid, event_type="e", payload_json={"i": index})
        await db.commit()

    async with factory() as db:
        ok = await snapshot.get_thread_snapshot(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            known_session_cursor={"session_id": sid, "session_seq": 1},
        )
        assert ok.snapshot_required is False
        ahead = await snapshot.get_thread_snapshot(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            known_session_cursor={"session_id": sid, "session_seq": 99},
        )
        assert ahead.snapshot_required is True
        assert ahead.snapshot is None
        assert ahead.reason == snapshot.REASON_SESSION_CURSOR_STALE
        wrong_session = await snapshot.get_thread_snapshot(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            known_session_cursor={"session_id": "another-session", "session_seq": 1},
        )
        assert wrong_session.snapshot_required is True
        assert wrong_session.snapshot is None

    async with factory() as db:
        await repo.mark_session_cleared(db, sid, user_id="u1")
        await db.commit()
    async with factory() as db:
        cleared = await snapshot.get_thread_snapshot(
            db, user_id="u1", novel_id="n1", thread_key="tab", session_id=sid
        )
        assert cleared.snapshot_required is True
        assert cleared.snapshot is None
        assert cleared.reason == snapshot.REASON_SESSION_CLEARED
        cleared_current = await snapshot.get_thread_snapshot(
            db, user_id="u1", novel_id="n1", thread_key="tab"
        )
        assert cleared_current.snapshot_required is True
        assert cleared_current.reason == snapshot.REASON_SESSION_CLEARED
        assert cleared_current.snapshot is None


def test_snapshot_required_for_cleared_session_and_stale_cursor(tmp_path):
    _run(tmp_path, _cursor_scenario, name="agent_snapshot_cursor.db")


async def _scope_gap_scenario(factory):
    await _seed_novel(factory)
    await _seed_session(factory)
    async with factory() as db:
        for index in range(1, 4):
            await repo.append_scope_event(
                db,
                scope_type="book",
                scope_id="n1",
                event_type="grants.changed",
                payload_json={"i": index},
            )
        await db.commit()
    async with factory() as db:
        latest = await repo.latest_scope_version(db, "book", "n1")
        assert latest == 3
        good = await snapshot.get_thread_snapshot(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            known_scope_versions={"book": latest},
        )
        assert good.snapshot_required is False
        assert good.snapshot["scopes"]["book"]["consumed"] == latest
        early = await snapshot.get_thread_snapshot(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            known_scope_versions={"book": 0},
        )
        assert early.snapshot_required is False
        ahead = await snapshot.get_thread_snapshot(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            known_scope_versions={"book": 99},
        )
        assert ahead.snapshot_required is True
        assert ahead.reason == snapshot.REASON_SCOPE_CURSOR_STALE
        assert ahead.snapshot is None

    async with factory() as db:
        await db.execute(
            AgentScopeEvent.__table__.delete().where(
                AgentScopeEvent.scope_type == "book",
                AgentScopeEvent.scope_id == "n1",
                AgentScopeEvent.scope_seq == 2,
            )
        )
        await db.commit()
    async with factory() as db:
        gap = await snapshot.get_thread_snapshot(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            known_scope_versions={"book": 0},
        )
        assert gap.snapshot_required is True
        assert gap.snapshot is None
        assert gap.reason == snapshot.REASON_SCOPE_CURSOR_STALE


def test_scope_cursor_gap_and_ahead_return_snapshot_required(tmp_path):
    _run(tmp_path, _scope_gap_scenario, name="agent_snapshot_scope.db")


async def _same_transaction_scenario(factory):
    await _seed_novel(factory)
    await _seed_session(factory)
    async with factory() as db:
        await scope.set_book_grant(
            db, user_id="u1", novel_id="n1", tier="allow_book"
        )
        await db.commit()
        book_version = await repo.latest_scope_version(db, "book", "n1")
    assert book_version == 1
    provider_calls = []

    async def provider(**kwargs):
        provider_calls.append(kwargs)
        # 在 snapshot 读事务进行到一半时，另一连接提交一笔授权变更 + scope 事件。
        async with factory() as other:
            await scope.set_book_grant(
                other, user_id="u1", novel_id="n1", tier="confirm_each"
            )
            await other.commit()
        return {"window": 128000, "used": 100}

    async with factory() as db:
        result = await snapshot.get_thread_snapshot(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            context_provider=provider,
        )
        assert result.snapshot_required is False
        snap = result.snapshot
        # 状态与版本都必须是事务开始时的快照：外部并发提交不得穿插进来。
        assert snap["grants"]["tier"] == "allow_book"
        assert snap["scope_versions"]["book"] == book_version
        assert snap["context_capacity"] == {"window": 128000, "used": 100}
        assert provider_calls[0]["user_id"] == "u1"
        assert provider_calls[0]["novel_id"] == "n1"
        assert provider_calls[0]["thread_key"] == "tab"
        assert provider_calls[0]["session_id"] is not None
        assert provider_calls[0]["db"] is db

    async with factory() as db:
        fresh = await snapshot.get_thread_snapshot(
            db, user_id="u1", novel_id="n1", thread_key="tab"
        )
        assert fresh.snapshot["grants"]["tier"] == "confirm_each"
        assert fresh.snapshot["scope_versions"]["book"] == book_version + 1

        def sync_provider(**kwargs):
            return {"note": "sync-provider"}

        sync_result = await snapshot.get_thread_snapshot(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            context_provider=sync_provider,
        )
        assert sync_result.snapshot["context_capacity"] == {
            "note": "sync-provider"
        }
        no_context = await snapshot.get_thread_snapshot(
            db, user_id="u1", novel_id="n1", thread_key="tab"
        )
        assert no_context.snapshot["context_capacity"] is None


def test_snapshot_state_and_versions_share_one_read_transaction(tmp_path):
    _run(tmp_path, _same_transaction_scenario, name="agent_snapshot_tx.db")


async def _isolation_scenario(factory):
    await _seed_novel(factory, user="u1", novel="n1")
    await _seed_novel(factory, user="u2", novel="n2")
    sid = await _seed_session(factory, thread="tab")
    await _seed_session(factory, thread="tab2")
    await _seed_session(factory, user="u2", novel="n2", thread="tab")

    async with factory() as db:
        with pytest.raises(snapshot.SnapshotNotVisibleError):
            await snapshot.get_thread_snapshot(
                db, user_id="u2", novel_id="n1", thread_key="tab"
            )
        with pytest.raises(snapshot.SnapshotNotVisibleError):
            await snapshot.get_thread_snapshot(
                db, user_id="u1", novel_id="n2", thread_key="tab"
            )
        with pytest.raises(snapshot.SnapshotNotVisibleError):
            await snapshot.get_thread_snapshot(
                db, user_id="u1", novel_id="n1", thread_key="missing"
            )
        # 另一线程的 session id：即使同 user/书也不能串读。
        other_session = await repo.get_thread(db, "u1", "n1", "tab2")
        with pytest.raises(snapshot.SnapshotNotVisibleError):
            await snapshot.get_thread_snapshot(
                db,
                user_id="u1",
                novel_id="n1",
                thread_key="tab",
                session_id=other_session.current_session_id,
            )
        # 同用户另一书的 session 也不能借书串读。
        foreign_book = await repo.get_thread(db, "u2", "n2", "tab")
        with pytest.raises(snapshot.SnapshotNotVisibleError):
            await snapshot.get_thread_snapshot(
                db,
                user_id="u1",
                novel_id="n1",
                thread_key="tab",
                session_id=foreign_book.current_session_id,
            )
        with pytest.raises(snapshot.SnapshotNotVisibleError):
            await snapshot.get_book_overview(db, user_id="u2", novel_id="n1")
        with pytest.raises(snapshot.SnapshotNotVisibleError):
            await snapshot.get_book_overview(db, user_id="u1", novel_id="n2")
        # 正常归属可读。
        ok = await snapshot.get_thread_snapshot(
            db, user_id="u1", novel_id="n1", thread_key="tab"
        )
        assert ok.snapshot["session"]["id"] == sid
        assert ok.snapshot_required is False


def test_snapshot_and_overview_cross_user_and_cross_book_isolation(tmp_path):
    _run(tmp_path, _isolation_scenario, name="agent_snapshot_isolation.db")


async def _book_grants_snapshot_isolation_scenario(factory):
    """4.2：书级 grants 跨会话继承、跨书不串、跨账号不可见。"""
    await _seed_novel(factory, user="u1", novel="n1")
    await _seed_novel(factory, user="u1", novel="n2")
    await _seed_novel(factory, user="u2", novel="n3")
    await _seed_session(factory, novel="n1", thread="tab")
    await _seed_session(factory, novel="n2", thread="tab")
    await _seed_session(factory, user="u2", novel="n3", thread="tab")
    async with factory() as db:
        await scope.set_book_grant(
            db, user_id="u1", novel_id="n1", tier="allow_book", now=_t(1)
        )
        await db.commit()

    async with factory() as db:
        first = await snapshot.get_thread_snapshot(
            db, user_id="u1", novel_id="n1", thread_key="tab"
        )
        assert first.snapshot["grants"]["tier"] == "allow_book"
        assert first.snapshot["grants"]["configured"] is True

        # 新会话（同书、同线程的新 session）读同一个书级 grant——不靠 session meta。
        new_session = await repo.create_session(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            make_current=False,
            now=_t(2),
        )
        await db.commit()
        new_snapshot = await snapshot.get_thread_snapshot(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            session_id=new_session.id,
        )
        assert new_snapshot.snapshot["grants"]["tier"] == "allow_book"

        # 同用户另一本书不继承：缺行＝confirm_each。
        other_book = await snapshot.get_thread_snapshot(
            db, user_id="u1", novel_id="n2", thread_key="tab"
        )
        assert other_book.snapshot["grants"]["tier"] == "confirm_each"

        # 另一账号不能读 u1 的书；u2 自己书的 grant 默认 confirm_each。
        with pytest.raises(snapshot.SnapshotNotVisibleError):
            await snapshot.get_thread_snapshot(
                db, user_id="u1", novel_id="n3", thread_key="tab"
            )
        other_user = await snapshot.get_thread_snapshot(
            db, user_id="u2", novel_id="n3", thread_key="tab"
        )
        assert other_user.snapshot["grants"]["tier"] == "confirm_each"


def test_book_grants_snapshot_isolation_new_session_inheritance_and_cross_user_book(
    tmp_path,
):
    _run(
        tmp_path,
        _book_grants_snapshot_isolation_scenario,
        name="agent_snapshot_grants_isolation.db",
    )


async def _archived_readonly_scenario(factory):
    await _seed_novel(factory)
    old_sid = await _seed_session(factory, make_current=False)
    current_sid = await _seed_session(factory, make_current=True)
    async with factory() as db:
        run = await repo.create_run(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            session_id=old_sid,
            status="waiting_approval",
        )
        message = await repo.append_message(
            db,
            old_sid,
            role="assistant",
            kind="approval",
            content="旧会话的审批",
            run_id=run.id,
            user_id="u1",
        )
        approval_row = await approval.create_runtime_approval(
            db,
            run_id=run.id,
            user_id="u1",
            message_id=message.id,
            binding=await _build_binding(),
            now=_t(5),
        )
        created = await interaction.create_interaction(
            db,
            user_id="u1",
            kind="writing_rule_confirm",
            original_text="旧会话的规矩",
            novel_id="n1",
            session_id=old_sid,
            target_key="old-rule",
        )
        await db.commit()
        interaction_id = created.interaction.id

    async with factory() as db:
        old = await snapshot.get_thread_snapshot(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            session_id=old_sid,
        )
        assert old.snapshot_required is False
        assert old.snapshot["session"]["id"] == old_sid
        assert old.snapshot["session"]["is_current"] is False
        assert old.snapshot["read_only"] is True
        assert old.snapshot["pending_approvals"][0]["id"] == approval_row.id
        assert old.snapshot["pending_approvals"][0]["status"] == "pending"
        assert old.snapshot["pending_approvals"][0]["actionable"] is False
        old_interaction = old.snapshot["session_interactions"][0]
        assert old_interaction["id"] == interaction_id
        assert old_interaction["status"] == "pending"
        assert old_interaction["actionable"] is False
        pending_old = next(
            row
            for row in old.snapshot["pending_interactions"]
            if row["id"] == interaction_id
        )
        assert pending_old["actionable"] is False

        current = await snapshot.get_thread_snapshot(
            db, user_id="u1", novel_id="n1", thread_key="tab"
        )
        assert current.snapshot["session"]["id"] == current_sid
        assert current.snapshot["read_only"] is False
        assert all(
            row["id"] != approval_row.id
            for row in current.snapshot["pending_approvals"]
        )

    async with factory() as db:
        denied = await interaction.deny_interaction(
            db, interaction_id, user_id="u1"
        )
        assert denied.status == "denied"
        await db.commit()
    async with factory() as db:
        replay = await snapshot.get_thread_snapshot(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            session_id=old_sid,
        )
        terminal = replay.snapshot["session_interactions"][0]
        assert terminal["id"] == interaction_id
        assert terminal["status"] == "denied"
        assert terminal["actionable"] is False
        assert all(
            row["id"] != interaction_id
            for row in replay.snapshot["pending_interactions"]
        )


def test_archived_session_snapshot_is_read_only_and_shows_terminal_state(tmp_path):
    _run(tmp_path, _archived_readonly_scenario, name="agent_snapshot_readonly.db")


# ── 书级 overview ───────────────────────────────────────────────────


async def _overview_scenario(factory):
    await _seed_novel(factory)
    async with factory() as db:
        a = await repo.create_session(
            db, user_id="u1", novel_id="n1", thread_key="tab-a",
            make_current=True, now=_t(0),
        )
        b = await repo.create_session(
            db, user_id="u1", novel_id="n1", thread_key="tab-b",
            make_current=True, now=_t(1),
        )
        run_a = await repo.create_run(
            db, user_id="u1", novel_id="n1", thread_key="tab-a",
            session_id=a.id, status="waiting_approval", now=_t(2),
        )
        await repo.enqueue_inbox_item(
            db, user_id="u1", novel_id="n1", thread_key="tab-a",
            session_id=a.id, request_id="a-paused", payload_json={"x": 1},
            status="paused", status_reason="user_stop", now=_t(3),
        )
        await repo.enqueue_inbox_item(
            db, user_id="u1", novel_id="n1", thread_key="tab-a",
            session_id=a.id, request_id="a-held", payload_json={"x": 2},
            status="held_after_restart", status_reason="app_restart", now=_t(4),
        )
        await repo.enqueue_inbox_item(
            db, user_id="u1", novel_id="n1", thread_key="tab-b",
            session_id=b.id, request_id="b-queued", payload_json={"x": 3},
            status="queued", now=_t(5),
        )
        await queue.sync_thread_queue_state(
            db, user_id="u1", novel_id="n1", thread_key="tab-a", now=_t(6)
        )
        await queue.sync_thread_queue_state(
            db, user_id="u1", novel_id="n1", thread_key="tab-b", now=_t(7)
        )
        msg = await repo.append_message(
            db, a.id, role="assistant", kind="approval", content="审批内容",
            run_id=run_a.id, user_id="u1",
        )
        approval_row = await approval.create_runtime_approval(
            db, run_id=run_a.id, user_id="u1", message_id=msg.id,
            binding=await _build_binding(), now=_t(8),
        )
        created = await interaction.create_interaction(
            db, user_id="u1", kind="writing_rule_confirm",
            original_text="书级规矩", novel_id="n1", session_id=a.id,
            target_key="book-rule", now=_t(9),
        )
        await scope.set_book_grant(
            db, user_id="u1", novel_id="n1", tier="allow_book", now=_t(10)
        )
        await scope.set_profile_paused(db, user_id="u1", paused=True)
        await db.commit()
        ids = {
            "a": a.id, "b": b.id, "run_a": run_a.id,
            "approval": approval_row.id, "interaction": created.interaction.id,
        }

    async with factory() as db:
        result = await snapshot.get_book_overview(db, user_id="u1", novel_id="n1")
        assert result.snapshot_required is False
        ov = result.overview
        assert ov["thread_count"] == 2
        threads = {row["thread_key"]: row for row in ov["threads"]}
        assert set(threads) == {"tab-a", "tab-b"}
        ta, tb = threads["tab-a"], threads["tab-b"]
        assert ta["current_session_id"] == ids["a"]
        assert ta["current_session"]["id"] == ids["a"]
        assert tb["current_session_id"] == ids["b"]
        assert ta["queue_state"] == "paused"
        assert ta["queue_reason"] == "user_stop"
        assert ta["queue"]["pending_count"] == 2
        assert ta["queue"]["counts"]["paused"] == 1
        assert ta["queue"]["counts"]["held_after_restart"] == 1
        assert tb["queue_state"] == "queued"
        assert tb["queue_reason"] == "concurrency_wait"
        assert tb["queue"]["pending_count"] == 1
        assert ta["active_run"]["id"] == ids["run_a"]
        assert tb["active_run"] is None
        assert ta["pending_approval_count"] == 1
        assert ta["pending_approval_ids"] == [ids["approval"]]
        assert tb["pending_approval_count"] == 0
        assert ta["pending_interaction_count"] == 1
        assert tb["pending_interaction_count"] == 1
        assert [row["id"] for row in ov["active_runs"]] == [ids["run_a"]]
        assert [row["id"] for row in ov["pending_approvals"]] == [ids["approval"]]
        assert ov["pending_approvals"][0]["thread_key"] == "tab-a"
        assert [row["id"] for row in ov["pending_interactions"]] == [
            ids["interaction"]
        ]
        assert ov["grants"]["tier"] == "allow_book"
        assert ov["profile_paused"] is True
        assert ov["scope_versions"]["book"] == await repo.latest_scope_version(
            db, "book", "n1"
        )
        assert ov["scope_versions"]["user"] == await repo.latest_scope_version(
            db, "user", "u1"
        )
        assert ta["scope"]["scope_id"] == "n1:tab-a"
        assert ta["scope_versions"]["thread"] == await repo.latest_scope_version(
            db, "thread", "n1:tab-a"
        )
        assert ov["threads_has_more"] is False
        version_a = ta["scope_versions"]["thread"]
        version_b = tb["scope_versions"]["thread"]

        valid = await snapshot.get_book_overview(
            db,
            user_id="u1",
            novel_id="n1",
            known_scope_versions={"book": ov["scope_versions"]["book"]},
            known_thread_versions={"tab-a": version_a, "tab-b": version_b},
        )
        assert valid.snapshot_required is False
        assert valid.overview["scopes"]["book"]["consumed"] == ov["scope_versions"]["book"]
        assert valid.overview["threads"][0]["scope"]["consumed"] is not None
        ahead = await snapshot.get_book_overview(
            db,
            user_id="u1",
            novel_id="n1",
            known_thread_versions={"tab-a": version_a + 100},
        )
        assert ahead.snapshot_required is True
        assert ahead.reason == snapshot.REASON_THREAD_CURSOR_STALE
        assert ahead.overview is None
        stale_book = await snapshot.get_book_overview(
            db,
            user_id="u1",
            novel_id="n1",
            known_scope_versions={"book": 10**6},
        )
        assert stale_book.snapshot_required is True
        assert stale_book.reason == snapshot.REASON_SCOPE_CURSOR_STALE
        assert stale_book.overview is None

    # 窗口 A 通过队列状态变更写入 thread scope 事件；overview 立即看到新状态/新版本。
    async with factory() as db:
        await queue.transition_thread_queue_state(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab-b",
            to_status="paused",
            to_reason="user_stop",
            now=_t(11),
        )
        await db.commit()
    async with factory() as db:
        after = await snapshot.get_book_overview(
            db, user_id="u1", novel_id="n1"
        )
        tb_after = next(
            row for row in after.overview["threads"] if row["thread_key"] == "tab-b"
        )
        assert tb_after["queue_state"] == "paused"
        assert tb_after["queue_reason"] == "user_stop"
        assert tb_after["scope_versions"]["thread"] > version_b


def test_book_overview_covers_threads_queue_runs_approvals_interactions_and_converges(
    tmp_path,
):
    _run(tmp_path, _overview_scenario, name="agent_snapshot_overview.db")


# ── scope 写入通道（1.8 同事务/幂等）──────────────────────────────────


async def _scope_writers_scenario(factory):
    await _seed_novel(factory)
    await _seed_session(factory)
    async with factory() as db:
        # 只 flush 不 commit：状态 + scope 事件在同一事务中可见，可一起回滚。
        await scope.set_book_grant(
            db, user_id="u1", novel_id="n1", tier="allow_book"
        )
        grant = await scope.get_book_grant(db, user_id="u1", novel_id="n1")
        assert grant is not None and grant.tier == "allow_book"
        page = await repo.read_scope_events(
            db, scope_type="book", scope_id="n1", after_seq=0
        )
        assert [e.type for e in page.events] == ["grants.changed"]
        await db.rollback()
    async with factory() as db:
        assert (
            await scope.get_book_grant(db, user_id="u1", novel_id="n1") is None
        )
        assert await repo.latest_scope_version(db, "book", "n1") == 0

    async with factory() as db:
        await scope.set_book_grant(
            db, user_id="u1", novel_id="n1", tier="allow_all"
        )
        await db.commit()
        assert (
            await scope.get_book_grant(db, user_id="u1", novel_id="n1")
        ).tier == "allow_book"
        book_version = await repo.latest_scope_version(db, "book", "n1")
        assert book_version == 1
        # 同档重复：不重复追加事件。
        await scope.set_book_grant(
            db, user_id="u1", novel_id="n1", tier="allow_book"
        )
        await db.commit()
        assert await repo.latest_scope_version(db, "book", "n1") == book_version
        with pytest.raises(ValueError):
            await scope.set_book_grant(
                db, user_id="u1", novel_id="n1", tier="unknown"
            )
        with pytest.raises(scope.ScopeTargetNotVisibleError):
            await scope.set_book_grant(
                db, user_id="u2", novel_id="n1", tier="allow_book"
            )

    async with factory() as db:
        user_version = await repo.latest_scope_version(db, "user", "u1")
        # 旧 profile 入口现在也走 scope 事件，且重复设置不重复写。
        await profile_mod.set_paused(db, "u1", paused=True)
        assert await repo.latest_scope_version(db, "user", "u1") == user_version + 1
        await profile_mod.set_paused(db, "u1", paused=True)
        assert await repo.latest_scope_version(db, "user", "u1") == user_version + 1
        await profile_mod.set_paused(db, "u1", paused=False)
        assert await repo.latest_scope_version(db, "user", "u1") == user_version + 2
        events = await repo.read_scope_events(
            db, scope_type="user", scope_id="u1"
        )
        assert events.events[-1].type == "user.profile_paused_changed"
        payload = json.loads(events.events[-1].payload_json)
        assert payload["paused"] is False
        assert payload["previous_paused"] is True

    async with factory() as db:
        await profile_mod.update_sections(
            db, user_id="u1", updates={"style": ["克制"]}, novel_id="n1"
        )
    async with factory() as db:
        before = await repo.latest_scope_version(db, "user", "u1")
        await profile_mod.clear_profile(db, "u1")
        after = await repo.latest_scope_version(db, "user", "u1")
        assert after == before + 1
        events = await repo.read_scope_events(
            db, scope_type="user", scope_id="u1", after_seq=before
        )
        assert [e.type for e in events.events] == ["user.profile_cleared"]
        assert "克制" not in events.events[0].payload_json
        # 已空画像重复清空：幂等，不追加。
        await profile_mod.clear_profile(db, "u1")
        assert await repo.latest_scope_version(db, "user", "u1") == after

    # 线程当前会话指针：真实切换才写 thread.current_session_changed。
    async with factory() as db:
        thread = await repo.get_thread(db, "u1", "n1", "tab")
        first = thread.current_session_id
        second = await repo.create_session(
            db, user_id="u1", novel_id="n1", thread_key="tab"
        )
        await db.commit()
        before = await repo.latest_scope_version(db, "thread", "n1:tab")
        await repo.switch_current_session(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            session_id=second.id,
        )
        await db.commit()
        after = await repo.latest_scope_version(db, "thread", "n1:tab")
        assert after == before + 1
        page = await repo.read_scope_events(
            db, scope_type="thread", scope_id="n1:tab", after_seq=before
        )
        assert [e.type for e in page.events] == ["thread.current_session_changed"]
        payload = json.loads(page.events[0].payload_json)
        assert payload["previous_session_id"] == first
        assert payload["current_session_id"] == second.id
        # 已是当前会话的幂等切换不追加。
        await repo.switch_current_session(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            session_id=second.id,
        )
        await db.commit()
        assert await repo.latest_scope_version(db, "thread", "n1:tab") == after


def test_scope_writers_are_transactional_and_idempotent(tmp_path):
    _run(tmp_path, _scope_writers_scenario, name="agent_snapshot_scope_write.db")
