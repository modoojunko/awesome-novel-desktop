"""c-agent-runtime-sqlite 1.9: 账号状态 / 受控登出换号 / deleted 清理测试。"""

import asyncio
from datetime import datetime

import pytest
from sqlalchemy import event, func, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import models  # noqa: F401 —— 注册 Base.metadata 全部表
from assistant import agent_account_service as account
from assistant import agent_fence_service as fence
from assistant import agent_repository as repo
from db import Base
from models.agent_runtime import (
    AgentAccountState,
    AgentApproval,
    AgentArtifact,
    AgentAttempt,
    AgentBackupBinding,
    AgentBookGrant,
    AgentCommand,
    AgentCompaction,
    AgentContextSource,
    AgentEvent,
    AgentInbox,
    AgentInteraction,
    AgentMaintenanceFence,
    AgentMessage,
    AgentMigrationPending,
    AgentMigrationRecord,
    AgentRequest,
    AgentRun,
    AgentScopeEvent,
    AgentSession,
    AgentThread,
    AgentWriteEffect,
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

SECRET = "绝不能进入日志或事件的待处理快照正文"
TRIGGER = "injected_account_cleanup_failure"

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


def _run(tmp_path, scenario, name="agent_account.db"):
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


async def _count(db, model) -> int:
    return int((await db.scalar(select(func.count()).select_from(model))) or 0)


def _t(second: int) -> datetime:
    return datetime(2026, 1, 1, 12, 0, second)


# ── 全矩阵 seed（账号 u + 一本作品 n）──────────────────────────────


SEED_COUNTS = {
    "agent_threads": 1,
    "agent_sessions": 1,
    "agent_messages": 1,
    "agent_attempts": 1,
    "agent_events": 1,
    "agent_scope_events": 3,
    "agent_inbox": 6,
    "agent_commands": 1,
    "agent_runs": 2,
    "agent_requests": 1,
    "agent_context_sources": 1,
    "agent_approvals": 2,
    "agent_artifacts": 1,
    "agent_write_effects": 1,
    "agent_compactions": 1,
    "agent_book_grants": 1,
    "agent_maintenance_fences": 2,
    "agent_migration_pending": 1,
    "agent_migration_records": 1,
    "agent_interactions": 1,
    "agent_backup_bindings": 1,
    "book_agent_memory": 1,
    "book_decisions": 1,
    "writer_profiles": 1,
    "writer_profile_events": 1,
    "assistant_personas": 1,
}

_COUNT_MODELS = {
    "agent_threads": AgentThread,
    "agent_sessions": AgentSession,
    "agent_messages": AgentMessage,
    "agent_attempts": AgentAttempt,
    "agent_events": AgentEvent,
    "agent_scope_events": AgentScopeEvent,
    "agent_inbox": AgentInbox,
    "agent_commands": AgentCommand,
    "agent_runs": AgentRun,
    "agent_requests": AgentRequest,
    "agent_context_sources": AgentContextSource,
    "agent_approvals": AgentApproval,
    "agent_artifacts": AgentArtifact,
    "agent_write_effects": AgentWriteEffect,
    "agent_compactions": AgentCompaction,
    "agent_book_grants": AgentBookGrant,
    "agent_maintenance_fences": AgentMaintenanceFence,
    "agent_migration_pending": AgentMigrationPending,
    "agent_migration_records": AgentMigrationRecord,
    "agent_interactions": AgentInteraction,
    "agent_backup_bindings": AgentBackupBinding,
    "book_agent_memory": BookAgentMemory,
    "book_decisions": BookDecision,
    "writer_profiles": WriterProfile,
    "writer_profile_events": WriterProfileEvent,
    "assistant_personas": AssistantPersona,
}

_WORK_MODELS = {
    "users": User,
    "api_configs": ApiConfig,
    "novels": Novel,
    "project_settings": ProjectSetting,
    "kb_entries": KbEntry,
    "kb_book_entries": KbBookEntry,
}


async def _all_counts(db) -> dict[str, int]:
    return {
        name: await _count(db, model)
        for name, model in {**_COUNT_MODELS, **_WORK_MODELS}.items()
    }


async def _seed_account_matrix(
    db, *, user_id: str, novel_id: str, tag: str
) -> None:
    """seed 一个账号的全矩阵（含 legacy 助手表 + 作品/知识样例）。"""
    session_id = f"sess-{tag}"
    run_id = f"run-{tag}"
    message_id = f"msg-{tag}"

    db.add_all(
        [
            User(id=user_id, email=f"{tag}@example.com", password_hash="x"),
            ApiConfig(id=f"cfg-{tag}", user_id=user_id, name="cfg", vendor="openai"),
            Novel(
                id=novel_id,
                user_id=user_id,
                name=f"Book {tag}",
                slug=f"slug-{tag}",
                root_path=f"/tmp/book-{tag}",
            ),
            ProjectSetting(
                root_path=f"/tmp/book-{tag}", key="setting", content='{"x": 1}'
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
        ]
    )

    db.add_all(
        [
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
            AgentAttempt(
                id=f"att-{tag}",
                session_id=session_id,
                run_id=run_id,
                status="streaming",
                content="partial",
            ),
            AgentEvent(
                session_id=session_id,
                session_seq=1,
                run_id=run_id,
                type="message.created",
                payload_json="{}",
            ),
            AgentScopeEvent(
                scope_type="user",
                scope_id=user_id,
                scope_seq=1,
                type="grants.changed",
                payload_json="{}",
            ),
            AgentScopeEvent(
                scope_type="book",
                scope_id=novel_id,
                scope_seq=1,
                type="book.memory_changed",
                payload_json="{}",
            ),
            AgentScopeEvent(
                scope_type="thread",
                scope_id=f"{novel_id}:tab",
                scope_seq=1,
                type="thread.queue_changed",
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
            AgentRun(
                id=f"runterm-{tag}",
                user_id=user_id,
                novel_id=novel_id,
                thread_key="tab",
                session_id=session_id,
                status="completed",
            ),
            AgentCommand(
                id=f"cmdrow-{tag}",
                command_id=f"cmd-{tag}",
                user_id=user_id,
                novel_id=novel_id,
                thread_key="tab",
                session_id=session_id,
                type="submit_input",
                payload_json="{}",
                result_json="{}",
            ),
            AgentRequest(
                id=f"reqrow-{tag}",
                session_id=session_id,
                run_id=run_id,
                attempt_id=f"att-{tag}",
                provider="test",
                model="m",
            ),
            AgentContextSource(
                id=f"ctx-{tag}",
                request_id=f"reqrow-{tag}",
                session_id=session_id,
                source="memory",
                content_ref_json="{}",
                rendered_text_encrypted=b"secret",
                rendered_text_bytes=6,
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
            AgentApproval(
                id=f"legacy-{tag}",
                user_id=user_id,
                novel_id=novel_id,
                thread_key="tab",
                session_id=session_id,
                message_id=message_id,
                run_id=None,
                tool_name="write",
                status="expired",
                origin="legacy_import",
                legacy_status="pending",
            ),
            AgentArtifact(
                id=f"art-{tag}",
                session_id=session_id,
                run_id=run_id,
                message_id=message_id,
                kind="struct",
                payload_json="{}",
                status="proposed",
            ),
            AgentWriteEffect(
                id=f"eff-{tag}",
                run_id=run_id,
                entity_type="book",
                entity_id=novel_id,
                field_path="title",
                after_json="{}",
                receipt_message_id=message_id,
            ),
            AgentCompaction(
                id=f"comp-{tag}",
                session_id=session_id,
                covered_through_seq=1,
                summary_text="summary",
            ),
            AgentBookGrant(user_id=user_id, novel_id=novel_id),
            AgentMaintenanceFence(
                id=f"fence-{tag}-user",
                scope_type="user",
                scope_id=user_id,
                kind="backup_restore",
                generation=1,
                status="released",
                started_at=_t(0),
                finished_at=_t(1),
            ),
            AgentMaintenanceFence(
                id=f"fence-{tag}-book",
                scope_type="book",
                scope_id=novel_id,
                kind="book_delete",
                generation=1,
                status="released",
                started_at=_t(0),
                finished_at=_t(1),
            ),
            AgentMigrationPending(
                id=f"migp-{tag}",
                user_id=user_id,
                novel_id=novel_id,
                source_type="legacy_db",
                state="pending",
            ),
            AgentMigrationRecord(
                id=f"migr-{tag}",
                user_id=user_id,
                attempt_seq=1,
                status="succeeded",
            ),
            AgentInteraction(
                id=f"inter-{tag}",
                user_id=user_id,
                novel_id=novel_id,
                session_id=session_id,
                kind="writing_rule_confirm",
                payload_json="{}",
                status="pending",
            ),
            AgentBackupBinding(
                id=f"back-{tag}",
                backup_origin_id=f"origin-{tag}",
                user_id=user_id,
                novel_id=novel_id,
                kind="book",
                source_id=f"src-{tag}",
                target_id=novel_id,
            ),
            # legacy 助手表（按规格账号清理）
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

    inbox_specs = (
        ("queued", None),
        ("paused", "user_stop"),
        ("held_after_restart", "app_restart"),
        ("held_after_logout", "logout"),
        ("consumed", None),
        ("removed", None),
    )
    for index, (status, reason) in enumerate(inbox_specs):
        payload = (
            '{"prose_text": "'
            + SECRET
            + '"}'
            if status in repo.INBOX_PENDING_STATUSES
            else "{}"
        )
        db.add(
            AgentInbox(
                id=f"in-{tag}-{index}",
                user_id=user_id,
                novel_id=novel_id,
                thread_key="tab",
                session_id=session_id,
                request_id=f"req-{tag}-{index}",
                payload_json=payload,
                status=status,
                status_reason=reason,
                position=index + 1,
                run_id=run_id if status == "consumed" else None,
                maintenance_generation=1,
            )
        )
    await db.flush()


async def _seed_full_accounts(factory) -> None:
    async with factory() as db:
        await _seed_account_matrix(db, user_id="u1", novel_id="n1", tag="u1")
        await _seed_account_matrix(db, user_id="u2", novel_id="n2", tag="u2")
        await db.commit()


# ── agent_account_states 读写 ───────────────────────────────────────


def test_account_state_read_create_signal_version_and_ack(tmp_path):
    async def scenario(factory):
        async with factory() as db:
            assert await account.get_account_state(db, "u1") is None
            assert await account.is_account_deleted(db, "u1") is False
            assert await account.read_account_state(db, "u1") is None
            assert await account.read_account_state_ack(db, "u1") is None
            assert await account.list_accounts_needing_cleanup(db) == []
            await db.commit()

        async with factory() as db:
            view = await account.ensure_deleted_state(
                db, user_id="u1", source=account.SOURCE_LOGIN_CHECK
            )
            await db.commit()
            assert view.deleted is True
            assert view.cleanup_status == "pending"
            assert view.cleanup_attempts == 0
            assert view.signal_version == 1
            assert view.deleted_at is not None
            assert view.needs_cleanup is True
            assert view.cleanup_done is False

        async with factory() as db:
            # 同版本/无版本重复信号幂等：不改状态、不重复追加事件。
            again = await account.ensure_deleted_state(
                db, user_id="u1", source=account.SOURCE_STARTUP_CHECK
            )
            await db.commit()
            assert again.signal_version == 1
            events = (
                await db.scalars(
                    select(AgentScopeEvent).where(
                        AgentScopeEvent.scope_type == "user",
                        AgentScopeEvent.scope_id == "u1",
                    )
                )
            ).all()
            assert len(events) == 1
            assert events[0].type == account.EVENT_ACCOUNT_STATE_CHANGED

            # 显式更高 signal_version 只更新版本一次并追加一次事件。
            bumped = await account.ensure_deleted_state(
                db, user_id="u1", signal_version=5
            )
            await db.commit()
            assert bumped.signal_version == 5
            assert bumped.cleanup_status == "pending"
            assert await _count(db, AgentScopeEvent) == 2
            assert account.account_state_ack(bumped) is None
            assert account.account_state_to_dict(bumped) == {
                "user_id": "u1",
                "deleted": True,
                "deleted_at": bumped.deleted_at.isoformat(),
                "cleanup_status": "pending",
                "cleanup_attempts": 0,
                "last_error": None,
                "signal_version": 5,
                "updated_at": bumped.updated_at.isoformat()
                if bumped.updated_at is not None
                else None,
                "needs_cleanup": True,
                "cleanup_done": False,
            }
            # 低版本重复不倒退
            lower = await account.ensure_deleted_state(
                db, user_id="u1", signal_version=2
            )
            await db.commit()
            assert lower.signal_version == 5
            assert await _count(db, AgentScopeEvent) == 2
            # 其它账号不可见
            assert await account.get_account_state(db, "u2") is None
            needing = await account.list_accounts_needing_cleanup(db)
            assert [view.user_id for view in needing] == ["u1"]

    _run(tmp_path, scenario)


def test_ordinary_auth_failure_is_explicit_noop(tmp_path):
    plan = account.plan_ordinary_auth_failure()
    assert plan.clears_local_credentials is True
    assert plan.creates_deleted_state is False
    assert plan.changes_assistant_data is False
    assert plan.changes_queue is False
    assert plan.cancels_runs is False
    assert plan.message == "登录已过期，请重新登录。"

    async def scenario(factory):
        async with factory() as db:
            session = await repo.create_session(
                db, user_id="u1", novel_id="n1", thread_key="tab", make_current=True
            )
            await repo.append_message(db, session.id, role="user", content="keep")
            run = await repo.create_run(
                db,
                user_id="u1",
                novel_id="n1",
                thread_key="tab",
                session_id=session.id,
            )
            await repo.enqueue_inbox_item(
                db,
                user_id="u1",
                novel_id="n1",
                thread_key="tab",
                session_id=session.id,
                request_id="req-u1",
                payload_json={"prose_text": SECRET},
                status="queued",
            )
            await db.commit()
            before = await _all_counts(db)

        # 普通 401/过期/配对失败：没有任何 account service 写入口。
        async with factory() as db:
            assert await account.get_account_state(db, "u1") is None
            assert await account.is_account_deleted(db, "u1") is False
            result = await account.run_deleted_cleanup(db, user_id="u1")
            retried = await account.retry_cleanup(db, user_id="u1")
            resumed = await account.resume_deleted_cleanups(db)
            await db.commit()
            assert result.performed is False
            assert result.deleted is False
            assert retried.performed is False
            assert resumed == []

        async with factory() as db:
            after = await _all_counts(db)
            assert after == before
            assert await account.get_account_state(db, "u1") is None
            inbox = await repo.get_inbox_by_request_id(db, "req-u1")
            assert inbox is not None
            assert inbox.status == "queued"
            assert inbox.status_reason is None
            stored_run = await repo.get_run(db, run.id, user_id="u1")
            assert stored_run is not None and stored_run.status == "running"
            messages = await repo.list_messages(db, session.id)
            assert len(messages.messages) == 1 and messages.messages[0].content == "keep"

    _run(tmp_path, scenario)


# ── 登出 / 换号 ─────────────────────────────────────────────────────


async def _seed_logout_state(factory) -> dict:
    async with factory() as db:
        u1_session = await repo.create_session(
            db, user_id="u1", novel_id="n1", thread_key="tab", make_current=True
        )
        u1_paused = await repo.create_session(
            db, user_id="u1", novel_id="n1", thread_key="tab2", make_current=True
        )
        u1_restart = await repo.create_session(
            db, user_id="u1", novel_id="n1", thread_key="tab3", make_current=True
        )
        u1_held = await repo.create_session(
            db, user_id="u1", novel_id="n1", thread_key="tab4", make_current=True
        )
        u2_session = await repo.create_session(
            db, user_id="u2", novel_id="n2", thread_key="tab", make_current=True
        )
        await repo.append_message(
            db, u1_session.id, role="user", content="已产出的历史内容"
        )
        await repo.append_message(db, u2_session.id, role="user", content="u2 history")
        u1_run = await repo.create_run(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            session_id=u1_session.id,
        )
        u2_run = await repo.create_run(
            db,
            user_id="u2",
            novel_id="n2",
            thread_key="tab",
            session_id=u2_session.id,
        )
        approval = AgentApproval(
            id="appr-logout",
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            session_id=u1_session.id,
            message_id="msg-logout",
            run_id=u1_run.id,
            tool_name="write",
            status="pending",
        )
        db.add(approval)
        specs = (
            (u1_session, "req-u1-tab", "queued", None),
            (u1_paused, "req-u1-paused", "paused", "user_stop"),
            (u1_restart, "req-u1-restart", "held_after_restart", "app_restart"),
            (u1_held, "req-u1-held", "held_after_logout", "logout"),
            (u2_session, "req-u2-tab", "queued", None),
        )
        for index, (session, request_id, status, reason) in enumerate(specs):
            db.add(
                AgentInbox(
                    id=f"inbox-logout-{index}",
                    user_id="u1" if session is not u2_session else "u2",
                    novel_id="n1" if session is not u2_session else "n2",
                    thread_key=session.thread_key,
                    session_id=session.id,
                    request_id=request_id,
                    payload_json='{"prose_text": "' + SECRET + '"}',
                    status=status,
                    status_reason=reason,
                    position=index + 1,
                    maintenance_generation=1,
                )
            )
        # 历史 / 记忆 / 决策 / 画像：登出必须保留（legacy 表样例）
        db.add_all(
            [
                Novel(
                    id="n1",
                    user_id="u1",
                    name="U1 Book",
                    slug="u1-book",
                    root_path="/tmp/u1-book",
                ),
                BookAgentMemory(
                    id="mem-u1", novel_id="n1", content="memory", created_at="", updated_at=""
                ),
                BookDecision(
                    id="dec-u1", novel_id="n1", decision="d", reason="r", created_at=""
                ),
                WriterProfile(
                    user_id="u1", sections_json='{"style": "x"}', paused=False, updated_at=""
                ),
                WriterProfileEvent(
                    id="wpe-u1",
                    user_id="u1",
                    novel_id="n1",
                    kind="adopted",
                    payload_json="{}",
                    created_at="",
                ),
                AssistantPersona(user_id="u1", identity_json="{}", updated_at=""),
            ]
        )
        await db.commit()
        return {"u1_run": u1_run.id, "u2_run": u2_run.id, "approval": approval.id}


def test_account_logout_fences_cancels_holds_preserves_and_is_idempotent(tmp_path):
    async def scenario(factory):
        ids = await _seed_logout_state(factory)

        async with factory() as db:
            plan = await account.plan_account_logout(db, user_id="u1", reason="logout")
            await db.commit()
            assert plan.action == "logout"
            assert plan.fence_scope_type == "user"
            assert plan.active_run_ids == (ids["u1_run"],)
            assert plan.pending_count == 4
            assert plan.blocked_by_deleted is False
            legacy_runs_before = await repo.get_run(
                db, ids["u2_run"], user_id="u2"
            )
            assert legacy_runs_before is not None and legacy_runs_before.status == "running"

        async with factory() as db:
            result = await account.account_logout(
                db, user_id="u1", command_id="cmd-logout-1"
            )
            await db.commit()
            assert result.replayed is False
            assert result.command_id == "cmd-logout-1"
            assert result.reason == "logout"
            assert result.cancelled_run_ids == (ids["u1_run"],)
            assert result.cancelled_approval_ids == (ids["approval"],)
            assert result.held_count == 4
            assert len(result.held_item_ids) == 4
            # 其中 tab4 原本就是 held_after_logout/logout，幂等迁移跳过，只新增暂挂 3 条
            assert result.newly_held_count == 3
            assert len(result.newly_held_item_ids) == 3
            assert result.pending_count == 4
            assert result.history_preserved is True
            assert result.fence_id is not None and result.fence_generation == 1

        # 新事务读取，验证状态持久化
        async with factory() as db:
            run = await repo.get_run(db, ids["u1_run"], user_id="u1")
            assert run is not None
            assert run.status == "cancelled"
            assert run.status_reason == "logout"
            approval = await db.get(AgentApproval, ids["approval"])
            assert approval is not None and approval.status == "cancelled"

            inbox_rows = (
                await db.scalars(
                    select(AgentInbox).where(AgentInbox.user_id == "u1")
                )
            ).all()
            assert len(inbox_rows) == 4
            for item in inbox_rows:
                assert item.status == "held_after_logout"
                assert item.status_reason == "logout"
                assert SECRET in item.payload_json
            for thread_key, expected_state in (
                ("tab", "held_after_logout"),
                ("tab2", "held_after_logout"),
                ("tab3", "held_after_logout"),
                ("tab4", "held_after_logout"),
            ):
                thread = await repo.get_thread(db, "u1", "n1", thread_key)
                assert thread.queue_state == expected_state
                assert thread.queue_reason == "logout"

            # 已产出内容与历史/记忆/决策/画像/作品保留
            assert await _count(db, AgentMessage) == 2
            assert await db.get(BookAgentMemory, "mem-u1") is not None
            assert await db.get(BookDecision, "dec-u1") is not None
            assert await db.get(WriterProfile, "u1") is not None
            assert await db.get(WriterProfileEvent, "wpe-u1") is not None
            assert await db.get(AssistantPersona, "u1") is not None
            assert await db.get(Novel, "n1") is not None

            # 其它账号不受影响，且看不到/读不到 u1 的数据
            u2_run = await repo.get_run(db, ids["u2_run"], user_id="u2")
            assert u2_run is not None and u2_run.status == "running"
            u2_items = await repo.list_inbox_items(
                db, user_id="u2", novel_id="n2", thread_key="tab"
            )
            assert len(u2_items) == 1 and u2_items[0].status == "queued"
            assert (
                await repo.get_run(db, ids["u1_run"], user_id="u2") is None
            )
            assert (
                await repo.list_inbox_items(
                    db, user_id="u2", novel_id="n1", thread_key="tab"
                )
                == []
            )

            active_fences = (
                await db.scalars(
                    select(AgentMaintenanceFence).where(
                        AgentMaintenanceFence.scope_type == "user",
                        AgentMaintenanceFence.scope_id == "u1",
                        AgentMaintenanceFence.status == "active",
                    )
                )
            ).all()
            assert active_fences == []
            fence_rows = (
                await db.scalars(
                    select(AgentMaintenanceFence).where(
                        AgentMaintenanceFence.scope_type == "user",
                        AgentMaintenanceFence.scope_id == "u1",
                    )
                )
            ).all()
            assert len(fence_rows) == 1
            assert fence_rows[0].status == "released"
            assert fence_rows[0].kind == "logout"

        # 同 command_id 重放：返回原结果，不再 fence/取消/暂挂
        async with factory() as db:
            counts_before = {
                "fences": await _count(db, AgentMaintenanceFence),
                "events": await _count(db, AgentScopeEvent),
                "commands": await _count(db, AgentCommand),
                "inbox": await _count(db, AgentInbox),
            }
            replay = await account.account_logout(
                db, user_id="u1", command_id="cmd-logout-1"
            )
            await db.commit()
            assert replay.replayed is True
            assert replay.fence_id == result.fence_id
            assert replay.cancelled_run_ids == result.cancelled_run_ids
            assert replay.held_item_ids == result.held_item_ids
            assert replay.newly_held_item_ids == result.newly_held_item_ids
            assert replay.newly_held_count == result.newly_held_count
            assert replay.command_id == "cmd-logout-1"
            assert counts_before == {
                "fences": await _count(db, AgentMaintenanceFence),
                "events": await _count(db, AgentScopeEvent),
                "commands": await _count(db, AgentCommand),
                "inbox": await _count(db, AgentInbox),
            }
            with pytest.raises(repo.CommandConflictError):
                await account.account_switch(
                    db, user_id="u1", command_id="cmd-logout-1"
                )

        # 无 command id 重复调用：状态幂等，无新取消/无新暂挂，历史仍在
        async with factory() as db:
            again = await account.account_logout(db, user_id="u1")
            await db.commit()
            assert again.held_count == 4
            assert again.newly_held_count == 0
            assert again.cancelled_run_ids == ()
            assert again.pending_count == 4
            assert await _count(db, AgentMessage) == 2
            assert await db.get(BookAgentMemory, "mem-u1") is not None
            assert await db.get(WriterProfile, "u1") is not None
            active_after = (
                await db.scalars(
                    select(AgentMaintenanceFence).where(
                        AgentMaintenanceFence.scope_type == "user",
                        AgentMaintenanceFence.scope_id == "u1",
                        AgentMaintenanceFence.status == "active",
                    )
                )
            ).all()
            assert active_after == []
            u2_items = await repo.list_inbox_items(
                db, user_id="u2", novel_id="n2", thread_key="tab"
            )
            assert len(u2_items) == 1 and u2_items[0].status == "queued"

    _run(tmp_path, scenario)


def test_account_switch_uses_account_switch_reason_and_keeps_other_accounts(tmp_path):
    async def scenario(factory):
        async with factory() as db:
            u1_session = await repo.create_session(
                db, user_id="u1", novel_id="n1", thread_key="tab", make_current=True
            )
            u2_session = await repo.create_session(
                db, user_id="u2", novel_id="n2", thread_key="tab", make_current=True
            )
            await repo.enqueue_inbox_item(
                db,
                user_id="u1",
                novel_id="n1",
                thread_key="tab",
                session_id=u1_session.id,
                request_id="req-switch-u1",
                payload_json={"prose_text": SECRET},
                status="queued",
            )
            await repo.enqueue_inbox_item(
                db,
                user_id="u2",
                novel_id="n2",
                thread_key="tab",
                session_id=u2_session.id,
                request_id="req-switch-u2",
                payload_json={"prose_text": "u2"},
                status="queued",
            )
            await db.commit()

        async with factory() as db:
            plan = await account.plan_account_logout(
                db, user_id="u1", reason="account_switch"
            )
            assert plan.action == "account_switch"
            result = await account.account_switch(
                db, user_id="u1", command_id="cmd-switch-1"
            )
            await db.commit()
            assert result.reason == "account_switch"
            assert result.action == "account_switch"
            assert result.held_count == 1
            assert result.pending_count == 1

        async with factory() as db:
            u1_items = (await db.scalars(select(AgentInbox).where(AgentInbox.user_id == "u1"))).all()
            assert len(u1_items) == 1
            assert u1_items[0].status == "held_after_logout"
            assert u1_items[0].status_reason == "account_switch"
            assert SECRET in u1_items[0].payload_json
            u2_items = (await db.scalars(select(AgentInbox).where(AgentInbox.user_id == "u2"))).all()
            assert len(u2_items) == 1
            assert u2_items[0].status == "queued"
            assert u2_items[0].status_reason is None
            u1_thread = await repo.get_thread(db, "u1", "n1", "tab")
            assert u1_thread.queue_state == "held_after_logout"
            assert u1_thread.queue_reason == "account_switch"
            assert (
                await db.scalars(
                    select(AgentMaintenanceFence).where(
                        AgentMaintenanceFence.scope_id == "u1",
                        AgentMaintenanceFence.status == "active",
                    )
                )
            ).all() == []
            fence_rows = (
                await db.scalars(
                    select(AgentMaintenanceFence).where(
                        AgentMaintenanceFence.scope_id == "u1"
                    )
                )
            ).all()
            assert len(fence_rows) == 1 and fence_rows[0].kind == "account_switch"

    _run(tmp_path, scenario)


# ── deleted 清理 ────────────────────────────────────────────────────


def test_deleted_cleanup_full_matrix_preserves_works_and_is_idempotent(tmp_path):
    async def scenario(factory):
        await _seed_full_accounts(factory)
        async with factory() as db:
            after_seed = await _all_counts(db)
            await db.commit()

        async with factory() as db:
            await account.ensure_deleted_state(db, user_id="u1")
            await db.commit()

        async with factory() as db:
            plan = await account.plan_deleted_cleanup(db, user_id="u1")
            assert plan.allowed is True
            assert plan.already_done is False
            assert plan.cleanup_status == "pending"
            assert plan.novel_ids == ("n1",)
            assert plan.blocked_by_active_fences is False
            assert "agent_account_states" not in plan.tables
            assert "book_agent_memory" in plan.tables
            result = await account.run_deleted_cleanup(db, user_id="u1")
            await db.commit()
            assert result.performed is True
            assert result.failed is False
            assert result.cleanup_status == "done"
            assert result.last_error is None
            assert result.cleanup_attempts == 1
            assert result.cancelled_run_ids == ("run-u1",)
            assert result.fence_id is not None
            assert result.deleted_counts is not None
            for name, expected in SEED_COUNTS.items():
                if name in (
                    "agent_scope_events",
                    "agent_maintenance_fences",
                    "agent_events",
                ):
                    continue
                assert result.deleted_counts[name] == expected, name
            # 清理时新增的事件（run.terminal / approval.cancelled）与 fence/scope
            # 事件也被删掉（计入 deleted_counts）
            assert result.deleted_counts["agent_events"] >= SEED_COUNTS["agent_events"]
            assert result.deleted_counts["agent_maintenance_fences"] == 3
            assert result.deleted_counts["agent_scope_events"] >= 3

        async with factory() as db:
            after = await _all_counts(db)
            for name, expected in SEED_COUNTS.items():
                assert after[name] == after_seed[name] - expected, name
                assert after[name] == expected, name
            for name in _WORK_MODELS:
                assert after[name] == after_seed[name], name

            state = await account.get_account_state(db, "u1")
            assert state is not None
            assert state.deleted is True
            assert state.cleanup_status == "done"
            assert state.cleanup_attempts == 1
            assert state.last_error is None
            assert state.deleted_at is not None
            assert await _count(db, AgentAccountState) == 1
            assert await account.get_account_state(db, "u2") is None
            ack = await account.read_account_state_ack(db, "u1")
            assert ack == {
                "user_id": "u1",
                "deleted": True,
                "cleanup_status": "done",
                "signal_version": state.signal_version,
                "deleted_at": state.deleted_at.isoformat(),
            }
            assert await account.read_account_state_ack(db, "u2") is None
            # 旧队列/历史/旧 gate 无残留（按 u1 查询全空）
            assert (
                await db.scalars(select(AgentInbox).where(AgentInbox.user_id == "u1"))
            ).all() == []
            assert (
                await db.scalars(
                    select(AgentApproval).where(AgentApproval.user_id == "u1")
                )
            ).all() == []
            assert (
                await db.scalars(
                    select(AgentSession).where(AgentSession.user_id == "u1")
                )
            ).all() == []
            # 其它账号数据与作品完整保留
            assert await _count(db, BookAgentMemory) == 1
            assert await db.get(BookAgentMemory, "mem-u2") is not None
            assert await db.get(WriterProfile, "u2") is not None
            assert await db.get(AssistantPersona, "u2") is not None
            assert await db.get(Novel, "n2") is not None
            assert await db.get(Novel, "n1") is not None
            assert await db.get(KbBookEntry, "kbb-u1") is not None
            assert await db.get(KbEntry, "kb-u1") is not None
            assert await db.get(ApiConfig, "cfg-u1") is not None
            assert await db.get(ProjectSetting, ("/tmp/book-u1", "setting")) is not None

        # 重复清理：幂等 done，无新事件/尝试/数据
        async with factory() as db:
            before_repeat = await _all_counts(db)
            state_before = await account.get_account_state(db, "u1")
            again = await account.run_deleted_cleanup(db, user_id="u1")
            await db.commit()
            assert again.performed is False
            assert again.cleanup_status == "done"
            assert again.cleanup_attempts == state_before.cleanup_attempts
            assert again.signal_version == state_before.signal_version
            assert await _all_counts(db) == before_repeat

        # 清理后旧入口拒绝；再次 deleted 信号不会复活旧队列或重置 done
        async with factory() as db:
            with pytest.raises(account.AccountDeletedError):
                await account.account_logout(db, user_id="u1")
            with pytest.raises(account.AccountDeletedError):
                await account.account_switch(db, user_id="u1")
            await db.rollback()

        async with factory() as db:
            reseen = await account.ensure_deleted_state(
                db, user_id="u1", signal_version=99
            )
            await db.commit()
            assert reseen.deleted is True
            assert reseen.cleanup_status == "done"
            assert reseen.signal_version == 99
            assert await _count(db, AgentInbox) == 6  # 只有 u2 的
            assert (
                await db.scalars(select(AgentInbox).where(AgentInbox.user_id == "u1"))
            ).all() == []
            done_again = await account.run_deleted_cleanup(db, user_id="u1")
            await db.commit()
            assert done_again.performed is False
            assert done_again.cleanup_status == "done"
            assert await _count(db, AgentAccountState) == 1
            assert await _count(db, AgentMessage) == 1  # 只有 u2 的消息
            # 清理成功后不会复活旧命令
            assert (
                await db.scalars(
                    select(AgentCommand).where(AgentCommand.user_id == "u1")
                )
            ).all() == []

    _run(tmp_path, scenario)


def test_deleted_cleanup_failure_is_retryable_and_resumes_after_restart(tmp_path):
    path = tmp_path / "agent_account_restart.db"

    async def phase_one():
        engine = _new_engine(path)
        try:
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            factory = async_sessionmaker(engine, expire_on_commit=False)
            await _seed_full_accounts(factory)
            async with factory() as db:
                after_seed = await _all_counts(db)
                await account.ensure_deleted_state(db, user_id="u1")
                await db.execute(
                    text(
                        f"CREATE TRIGGER {TRIGGER} BEFORE DELETE ON agent_messages "
                        f"BEGIN SELECT RAISE(ABORT, '{TRIGGER}'); END"
                    )
                )
                await db.commit()

            async with factory() as db:
                result = await account.run_deleted_cleanup(db, user_id="u1")
                await db.commit()
                assert result.performed is True
                assert result.failed is True
                assert result.cleanup_status == "failed"
                assert result.cleanup_attempts == 1
                assert result.last_error is not None
                assert TRIGGER in result.last_error
                state = await account.get_account_state(db, "u1")
                assert state is not None
                assert state.cleanup_status == "failed"
                assert state.cleanup_attempts == 1
                assert state.last_error == result.last_error
                assert await account.read_account_state_ack(db, "u1") is None

            async with factory() as db:
                # SAVEPOINT 回滚：失败不留下半清理数据
                counts = await _all_counts(db)
                for name in _COUNT_MODELS:
                    if name == "agent_scope_events":
                        continue
                    assert counts[name] == after_seed[name], name
                # ensure_deleted_state 的 1 条 + cleanup_started 1 条 + failed 1 条
                assert counts["agent_scope_events"] == after_seed["agent_scope_events"] + 3
                assert await account.is_account_deleted(db, "u1") is True
                needing = await account.list_accounts_needing_cleanup(db)
                assert [view.user_id for view in needing] == ["u1"]
            await engine.dispose()
        except Exception:
            await engine.dispose()
            raise

    asyncio.run(phase_one())

    async def phase_two():
        engine = _new_engine(path)
        try:
            factory = async_sessionmaker(engine, expire_on_commit=False)
            async with factory() as db:
                state = await account.get_account_state(db, "u1")
                assert state is not None
                assert state.deleted is True
                assert state.cleanup_status == "failed"
                assert state.cleanup_attempts == 1
                assert state.last_error is not None and TRIGGER in state.last_error
                # 模拟重启后故障消除
                await db.execute(text(f"DROP TRIGGER IF EXISTS {TRIGGER}"))
                await db.commit()

            async with factory() as db:
                results = await account.resume_deleted_cleanups(db)
                await db.commit()
                assert len(results) == 1
                retried = results[0]
                assert retried.user_id == "u1"
                assert retried.performed is True
                assert retried.failed is False
                assert retried.cleanup_status == "done"
                assert retried.cleanup_attempts == 2
                assert retried.last_error is None
                state = await account.get_account_state(db, "u1")
                assert state is not None
                assert state.cleanup_status == "done"
                assert state.cleanup_attempts == 2
                assert await _count(db, AgentAccountState) == 1

            async with factory() as db:
                # 只有 u2 的矩阵还在（每表 1 份的 seed 计数）
                for name, expected in SEED_COUNTS.items():
                    assert await _count(db, _COUNT_MODELS[name]) == expected, name
                assert await _count(db, AgentMessage) == 1
                assert (await db.get(AgentMessage, "msg-u1")) is None
                assert (await db.get(AgentMessage, "msg-u2")) is not None
                # 再次续清/重试无操作
                more = await account.resume_deleted_cleanups(db)
                await db.commit()
                assert more == []
                state = await account.get_account_state(db, "u1")
                assert state.cleanup_attempts == 2
            await engine.dispose()
        except Exception:
            await engine.dispose()
            raise

    asyncio.run(phase_two())


def test_pending_deleted_state_resumes_after_restart(tmp_path):
    path = tmp_path / "agent_account_pending_restart.db"

    async def phase_one():
        engine = _new_engine(path)
        try:
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            factory = async_sessionmaker(engine, expire_on_commit=False)
            await _seed_full_accounts(factory)
            async with factory() as db:
                await account.ensure_deleted_state(db, user_id="u1")
                await db.commit()
            await engine.dispose()
        except Exception:
            await engine.dispose()
            raise

    asyncio.run(phase_one())

    async def phase_two():
        engine = _new_engine(path)
        try:
            factory = async_sessionmaker(engine, expire_on_commit=False)
            async with factory() as db:
                needing = await account.list_accounts_needing_cleanup(db)
                assert [view.user_id for view in needing] == ["u1"]
                results = await account.resume_deleted_cleanups(db)
                await db.commit()
                assert len(results) == 1
                assert results[0].cleanup_status == "done"
                state = await account.get_account_state(db, "u1")
                assert state is not None
                assert state.cleanup_status == "done"
                assert state.cleanup_attempts == 1
                assert await _count(db, AgentMessage) == 1
                assert (await db.get(AgentMessage, "msg-u1")) is None
                assert (await db.get(AgentMessage, "msg-u2")) is not None
            await engine.dispose()
        except Exception:
            await engine.dispose()
            raise

    asyncio.run(phase_two())


def test_deleted_cleanup_blocked_by_active_fence_keeps_fence_and_data(tmp_path):
    async def scenario(factory):
        await _seed_full_accounts(factory)
        async with factory() as db:
            await account.ensure_deleted_state(db, user_id="u1")
            await db.commit()

        async with factory() as db:
            # 其它维护操作（书级 fence）正在进行：不得被账号清理删掉。
            acquisition = await fence.acquire_fence(
                db,
                scope_type="book",
                scope_id="n1",
                kind="book_delete",
                cancel_active_runs=False,
                now=_t(5),
            )
            await db.commit()
            fence_id = acquisition.fence.id

        async with factory() as db:
            blocked = await account.run_deleted_cleanup(db, user_id="u1")
            await db.commit()
            assert blocked.failed is True
            assert blocked.cleanup_status == "failed"
            assert blocked.cleanup_attempts == 1
            assert "AccountCleanupBlockedError" in (blocked.last_error or "")
            state = await account.get_account_state(db, "u1")
            assert state.cleanup_status == "failed"
            # 数据与 active fence 完好（fence 在第 1 次尝试前被拦下）
            active = await db.get(AgentMaintenanceFence, fence_id)
            assert active is not None and active.status == "active"
            assert await _count(db, AgentMessage) == 2
            assert await _count(db, AgentInbox) == 12

        async with factory() as db:
            released = await fence.release_fence(db, fence_id=fence_id, now=_t(6))
            await db.commit()
            assert released is not None and released.changed is True

        async with factory() as db:
            retried = await account.retry_cleanup(db, user_id="u1")
            await db.commit()
            assert retried.failed is False
            assert retried.cleanup_status == "done"
            assert retried.cleanup_attempts == 2
            assert await _count(db, AgentMessage) == 1
            assert (await db.get(AgentMessage, "msg-u1")) is None
            assert (await db.get(AgentMessage, "msg-u2")) is not None
            # retry 成功后 fence 也被清理（只留 u2 的两条历史）
            assert await _count(db, AgentMaintenanceFence) == 2

    _run(tmp_path, scenario)
