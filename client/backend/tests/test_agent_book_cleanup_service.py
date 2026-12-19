"""c-agent-runtime-sqlite 3.5：书级删书清理与清空归档会话测试。"""

from __future__ import annotations

import asyncio
from datetime import datetime

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import models  # noqa: F401 —— 注册 Base.metadata 全部表
from assistant import agent_book_cleanup_service as cleanup
from assistant import agent_fence_service as fence
from assistant import agent_interaction_service as interaction_service
from assistant import agent_queue_service as queue_service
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


# ── 测试基座 ─────────────────────────────────────────────────────────


def _new_engine(path):
    return create_async_engine(
        f"sqlite+aiosqlite:///{path}", connect_args={"check_same_thread": False}
    )


def _run(tmp_path, scenario, name="agent_book_cleanup.db"):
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


async def _count(db, model, *conditions) -> int:
    return int(
        (await db.scalar(select(func.count()).select_from(model).where(*conditions)))
        or 0
    )


def _t(second: int) -> datetime:
    return datetime(2026, 1, 1, 12, 0, second)


# ── 账号级 / 书级 seed ──────────────────────────────────────────────


async def _seed_account(db, *, user_id: str, tag: str) -> None:
    """账号级记录：书级清理必须保留这些 row。"""
    db.add(User(id=user_id, email=f"{tag}@example.com", password_hash="x"))
    db.add(
        ApiConfig(id=f"cfg-{tag}", user_id=user_id, name="cfg", vendor="openai")
    )
    db.add(
        AssistantPersona(user_id=user_id, identity_json='{"name": "x"}', updated_at="")
    )
    db.add(
        WriterProfile(
            user_id=user_id, sections_json='{"style": "x"}', paused=False, updated_at=""
        )
    )
    db.add(
        AgentMigrationRecord(
            id=f"migr-{tag}", user_id=user_id, attempt_seq=1, status="succeeded"
        )
    )
    db.add(
        AgentAccountState(
            user_id=user_id,
            deleted=False,
            cleanup_attempts=0,
            signal_version=0,
        )
    )
    db.add(
        AgentScopeEvent(
            scope_type="user",
            scope_id=user_id,
            scope_seq=1,
            type="grants.changed",
            payload_json="{}",
        )
    )
    db.add(
        AgentMaintenanceFence(
            id=f"fence-user-{tag}",
            scope_type="user",
            scope_id=user_id,
            kind="backup_restore",
            generation=1,
            status="released",
            started_at=_t(0),
            finished_at=_t(1),
        )
    )
    # 账号级（novel_id IS NULL）记录不属于任何书，删书不得清除。
    db.add(
        AgentInteraction(
            id=f"inter-account-{tag}",
            user_id=user_id,
            novel_id=None,
            session_id=None,
            kind="profile_proposal",
            payload_json="{}",
            status="pending",
        )
    )
    db.add(
        AgentMigrationPending(
            id=f"migp-account-{tag}",
            user_id=user_id,
            novel_id=None,
            source_type="legacy_db",
            state="pending",
        )
    )
    await db.flush()


async def _seed_book(
    db,
    *,
    user_id: str,
    novel_id: str,
    tag: str,
    with_active_run: bool = True,
) -> dict[str, object]:
    """seed 一本书的全助手矩阵（含 legacy 无 run_id 审批与快照正文）。"""
    current = f"sess-{tag}"
    archived = f"sess-{tag}-arch"
    cleared = f"sess-{tag}-cleared"
    message = f"msg-{tag}"
    active_run = f"run-{tag}-active"
    done_run = f"run-{tag}-done"
    request_row = f"reqrow-{tag}"
    approval = f"appr-{tag}"
    legacy = f"legacy-{tag}"
    # 这两个旧 gate 的 novel_id 故意不是本书：归属只靠 session / message。
    legacy_session = f"legacy-session-{tag}"
    legacy_message = f"legacy-message-{tag}"

    db.add(
        Novel(
            id=novel_id,
            user_id=user_id,
            name=f"Book {tag}",
            slug=f"slug-{tag}",
            root_path=f"/tmp/book-{tag}",
        )
    )
    db.add(
        ProjectSetting(
            root_path=f"/tmp/book-{tag}", key=f"setting-{tag}", content='{"x": 1}'
        )
    )
    db.add(
        KbEntry(
            id=f"kb-{tag}",
            user_id=user_id,
            concept="setting",
            title="account kb",
            payload_json="{}",
        )
    )
    db.add(
        KbBookEntry(
            id=f"kbb-{tag}",
            novel_id=novel_id,
            user_id=user_id,
            concept="setting",
            title="book kb",
            payload_json="{}",
            src_kind="book_copy",
        )
    )

    db.add(
        AgentThread(
            user_id=user_id,
            novel_id=novel_id,
            thread_key="tab",
            current_session_id=current,
            queue_state="queued",
        )
    )
    db.add(
        AgentSession(
            id=current,
            user_id=user_id,
            novel_id=novel_id,
            thread_key="tab",
            created_at=_t(1),
        )
    )
    db.add(
        AgentSession(
            id=archived,
            user_id=user_id,
            novel_id=novel_id,
            thread_key="tab",
            created_at=_t(0),
            archived_at=_t(0),
        )
    )
    db.add(
        AgentSession(
            id=cleared,
            user_id=user_id,
            novel_id=novel_id,
            thread_key="tab",
            created_at=_t(0),
            archived_at=_t(0),
            cleared_at=_t(0),
        )
    )
    db.add(
        AgentMessage(
            id=message,
            session_id=current,
            seq=1,
            role="user",
            content=f"对话正文-{tag}",
            payload_json="{}",
        )
    )
    db.add(
        AgentAttempt(
            id=f"att-{tag}",
            session_id=current,
            run_id=active_run,
            message_id=message,
            status="streaming",
            content="partial",
        )
    )
    db.add(
        AgentEvent(
            session_id=current,
            session_seq=1,
            run_id=active_run,
            type="message.created",
            payload_json="{}",
        )
    )
    db.add(
        AgentScopeEvent(
            scope_type="book",
            scope_id=novel_id,
            scope_seq=1,
            type="book.memory_changed",
            payload_json="{}",
        )
    )
    db.add(
        AgentScopeEvent(
            scope_type="thread",
            scope_id=f"{novel_id}:tab",
            scope_seq=1,
            type="thread.queue_changed",
            payload_json="{}",
        )
    )
    db.add(
        AgentRun(
            id=active_run,
            user_id=user_id,
            novel_id=novel_id,
            thread_key="tab",
            session_id=current,
            status="running" if with_active_run else "completed",
            started_at=_t(2),
        )
    )
    db.add(
        AgentRun(
            id=done_run,
            user_id=user_id,
            novel_id=novel_id,
            thread_key="tab",
            session_id=current,
            status="completed",
            started_at=_t(0),
            ended_at=_t(1),
        )
    )
    db.add(
        AgentCommand(
            id=f"cmdrow-{tag}",
            command_id=f"cmd-{tag}",
            user_id=user_id,
            novel_id=novel_id,
            thread_key="tab",
            session_id=current,
            type="submit_input",
            payload_json="{}",
            result_json="{}",
        )
    )
    db.add(
        AgentRequest(
            id=request_row,
            session_id=current,
            run_id=active_run,
            attempt_id=f"att-{tag}",
            provider="test",
            model="m",
        )
    )
    db.add(
        AgentContextSource(
            id=f"ctx-{tag}",
            request_id=request_row,
            session_id=current,
            source="memory",
            content_ref_json="{}",
            rendered_text_encrypted=b"secret",
            rendered_text_bytes=6,
        )
    )
    db.add(
        AgentApproval(
            id=approval,
            user_id=user_id,
            novel_id=novel_id,
            thread_key="tab",
            session_id=current,
            message_id=message,
            run_id=active_run,
            tool_name="write",
            status="pending",
            origin="runtime",
        )
    )
    for row_id, novel in (
        (legacy, novel_id),
        (legacy_session, f"legacy-novel-{tag}"),
        (legacy_message, f"legacy-novel-msg-{tag}"),
    ):
        db.add(
            AgentApproval(
                id=row_id,
                user_id=user_id,
                novel_id=novel,
                thread_key="tab",
                session_id=current,
                message_id=message,
                run_id=None,
                tool_name="write",
                status="expired",
                origin="legacy_import",
                legacy_status="pending",
            )
        )
    db.add(
        AgentArtifact(
            id=f"art-{tag}",
            session_id=current,
            run_id=done_run,
            message_id=message,
            kind="struct",
            payload_json="{}",
            status="proposed",
        )
    )
    db.add(
        AgentWriteEffect(
            id=f"eff-{tag}",
            run_id=active_run,
            entity_type="book",
            entity_id=novel_id,
            field_path="title",
            after_json="{}",
            receipt_message_id=message,
        )
    )
    db.add(
        AgentCompaction(
            id=f"comp-{tag}",
            session_id=current,
            covered_through_seq=1,
            summary_text="summary",
        )
    )
    db.add(AgentBookGrant(user_id=user_id, novel_id=novel_id))
    db.add(
        AgentMaintenanceFence(
            id=f"fence-book-{tag}",
            scope_type="book",
            scope_id=novel_id,
            kind="book_delete",
            generation=1,
            status="released",
            started_at=_t(0),
            finished_at=_t(1),
        )
    )
    db.add(
        AgentMigrationPending(
            id=f"migp-{tag}",
            user_id=user_id,
            novel_id=novel_id,
            source_type="legacy_db",
            state="pending",
        )
    )
    db.add(
        AgentInteraction(
            id=f"inter-{tag}",
            user_id=user_id,
            novel_id=novel_id,
            session_id=current,
            kind="writing_rule_confirm",
            payload_json="{}",
            status="pending",
        )
    )
    db.add(
        AgentInteraction(
            id=f"inter-book-{tag}",
            user_id=user_id,
            novel_id=novel_id,
            session_id=None,
            kind="writing_rule_confirm",
            payload_json="{}",
            status="pending",
        )
    )
    db.add(
        AgentBackupBinding(
            id=f"back-{tag}",
            backup_origin_id=f"origin-{tag}",
            user_id=user_id,
            novel_id=novel_id,
            kind="novel",
            source_id=f"src-{tag}",
            target_id=novel_id,
        )
    )
    db.add(
        WriterProfileEvent(
            id=f"wpe-{tag}",
            user_id=user_id,
            novel_id=novel_id,
            kind="adopted",
            payload_json="{}",
            created_at="",
        )
    )
    db.add(
        BookAgentMemory(
            id=f"mem-{tag}",
            novel_id=novel_id,
            content="memory",
            created_at="",
            updated_at="",
        )
    )
    db.add(
        BookDecision(
            id=f"dec-{tag}",
            novel_id=novel_id,
            decision="d",
            reason="r",
            created_at="",
        )
    )

    inbox_specs = (
        ("queued", None),
        ("paused", "user_stop"),
        ("held_after_restart", "app_restart"),
        ("held_after_logout", "logout"),
        ("consumed", None),
        ("removed", None),
    )
    inbox_ids: list[str] = []
    for index, (status, reason) in enumerate(inbox_specs):
        inbox_id = f"in-{tag}-{index}"
        inbox_ids.append(inbox_id)
        payload = (
            '{"prose_text": "' + SECRET + '"}'
            if status in repo.INBOX_PENDING_STATUSES
            else "{}"
        )
        db.add(
            AgentInbox(
                id=inbox_id,
                user_id=user_id,
                novel_id=novel_id,
                thread_key="tab",
                session_id=current,
                request_id=f"req-{tag}-{index}",
                payload_json=payload,
                status=status,
                status_reason=reason,
                position=index + 1,
                run_id=active_run if status == "consumed" else None,
                maintenance_generation=1,
            )
        )
    await db.flush()
    return {
        "session_ids": (current, archived, cleared),
        "message_id": message,
        "inbox_ids": tuple(inbox_ids),
        "approval_ids": (approval, legacy, legacy_session, legacy_message),
        "active_run": active_run,
        "done_run": done_run,
        "request_row": request_row,
    }


async def _seed_two_accounts_with_other_book(factory) -> None:
    async with factory() as db:
        await _seed_account(db, user_id="u1", tag="u1")
        await _seed_account(db, user_id="u2", tag="u2")
        await _seed_book(db, user_id="u1", novel_id="n1", tag="u1")
        await _seed_book(db, user_id="u1", novel_id="n1b", tag="u1b")
        await _seed_book(db, user_id="u2", novel_id="n2", tag="u2")
        await db.commit()


# ── 书级清理全矩阵 / 账号隔离 / 幂等 ────────────────────────────────


async def _book_cleanup_matrix_scenario(factory):
    await _seed_two_accounts_with_other_book(factory)
    async with factory() as db:
        u1_before = await repo.count_scope_rows(db, user_id="u1", novel_id="n1b")
        u2_before = await repo.count_scope_rows(db, user_id="u2", novel_id="n2")
        user_scope_events_before = await _count(
            db, AgentScopeEvent, AgentScopeEvent.scope_type == "user"
        )
        user_fence_before = await _count(
            db, AgentMaintenanceFence, AgentMaintenanceFence.scope_type == "user"
        )
        migration_records_before = await _count(db, AgentMigrationRecord)
        account_states_before = await _count(db, AgentAccountState)
        profiles_before = await _count(db, WriterProfile)
        personas_before = await _count(db, AssistantPersona)

        result = await cleanup.clear_book_assistant_data(
            db, user_id="u1", novel_id="n1", now=_t(10)
        )
        await db.commit()

        assert result.performed is True
        assert result.fence_id is not None
        assert result.fence_generation is not None
        assert "run-u1-active" in result.cancelled_run_ids
        assert "appr-u1" in result.cancelled_approval_ids
        assert len(result.cleared_item_ids) == 6
        for name in cleanup.BOOK_CLEANUP_TABLES:
            assert name in result.deleted_counts
        assert result.deleted_counts["agent_inbox"] == 6
        assert result.deleted_counts["agent_approvals"] == 4
        assert result.deleted_counts["book_agent_memory"] == 1
        assert result.deleted_counts["book_decisions"] == 1

        # 逐表零残留：repo 的书 scope 计数 + 书级 legacy 表。
        after = await repo.count_scope_rows(db, user_id="u1", novel_id="n1")
        assert all(count == 0 for count in after.values()), after
        assert await _count(
            db, BookAgentMemory, BookAgentMemory.novel_id == "n1"
        ) == 0
        assert await _count(db, BookDecision, BookDecision.novel_id == "n1") == 0
        assert await _count(
            db, WriterProfileEvent, WriterProfileEvent.novel_id == "n1"
        ) == 0
        # legacy 无 run_id 的审批按 novel / session / message 归属全部清除。
        for approval_id in (
            "appr-u1",
            "legacy-u1",
            "legacy-session-u1",
            "legacy-message-u1",
        ):
            assert await db.get(AgentApproval, approval_id) is None, approval_id
        # 所有 session（含清空墓碑）与 thread 行都不留。
        for session_id in ("sess-u1", "sess-u1-arch", "sess-u1-cleared"):
            assert await db.get(AgentSession, session_id) is None
        assert await repo.get_thread(db, "u1", "n1", "tab") is None
        # fence：书级（含历史与本轮）清理；user 级 active/历史不得被删。
        assert await _count(
            db, AgentMaintenanceFence, AgentMaintenanceFence.scope_id == "n1"
        ) == 0
        assert await _count(
            db, AgentScopeEvent,
            AgentScopeEvent.scope_type == "book", AgentScopeEvent.scope_id == "n1"
        ) == 0
        assert await _count(
            db, AgentScopeEvent,
            AgentScopeEvent.scope_type == "thread",
            AgentScopeEvent.scope_id.startswith("n1:"),
        ) == 0

        # 作品 / 知识 / 模型配置 / 账号级画像与迁移记录保留。
        novel = await db.get(Novel, "n1")
        assert novel is not None and novel.status != "deleted"
        assert await _count(db, Novel) == 3
        assert await _count(db, ProjectSetting) == 3
        assert await _count(db, KbEntry) == 3
        assert await _count(db, KbBookEntry) == 3
        assert await _count(db, ApiConfig) == 2
        assert await _count(db, User) == 2
        assert await _count(db, WriterProfile) == profiles_before
        assert await _count(db, AssistantPersona) == personas_before
        assert await _count(db, AgentMigrationRecord) == migration_records_before
        assert await _count(db, AgentAccountState) == account_states_before
        assert await _count(
            db, AgentScopeEvent, AgentScopeEvent.scope_type == "user"
        ) == user_scope_events_before
        assert await _count(
            db, AgentMaintenanceFence, AgentMaintenanceFence.scope_type == "user"
        ) == user_fence_before
        # 账号级（novel_id NULL）交互与迁移待办不属于书。
        assert await db.get(AgentInteraction, "inter-account-u1") is not None
        assert await db.get(AgentMigrationPending, "migp-account-u1") is not None

        # 其它书（同账号）与其它账号完全不受影响。
        assert await repo.count_scope_rows(db, user_id="u1", novel_id="n1b") == u1_before
        assert await repo.count_scope_rows(db, user_id="u2", novel_id="n2") == u2_before
        assert await db.get(AgentApproval, "legacy-u2") is not None
        assert await db.get(BookAgentMemory, "mem-u2") is not None
        assert await db.get(AgentThread, ("u2", "n2", "tab")) is not None
        assert await db.get(BookAgentMemory, "mem-u1b") is not None

        # 幂等：第二次无操作，不新建 fence/事件，不留任何行。
        second = await cleanup.clear_book_assistant_data(
            db, user_id="u1", novel_id="n1", now=_t(11)
        )
        await db.commit()
        assert second.performed is False
        assert all(value == 0 for value in second.deleted_counts.values())
        assert second.cancelled_run_ids == ()
        assert second.fence_id is None
        assert await _count(
            db, AgentMaintenanceFence, AgentMaintenanceFence.scope_id == "n1"
        ) == 0
        assert await _count(
            db, AgentScopeEvent,
            AgentScopeEvent.scope_type == "book", AgentScopeEvent.scope_id == "n1"
        ) == 0


def test_book_cleanup_full_matrix_zero_residue_preserves_other_and_idempotent(tmp_path):
    _run(tmp_path, _book_cleanup_matrix_scenario)


# ── fence 阻塞 / 不取得 user fence ──────────────────────────────────


async def _book_cleanup_blocked_by_active_user_fence_scenario(factory):
    async with factory() as db:
        await _seed_account(db, user_id="u1", tag="u1")
        await _seed_book(db, user_id="u1", novel_id="n1", tag="u1")
        await db.commit()

    async with factory() as db:
        acquisition = await fence.acquire_fence(
            db,
            scope_type="user",
            scope_id="u1",
            kind=fence.FENCE_KIND_BACKUP_RESTORE,
            cancel_active_runs=False,
            now=_t(5),
        )
        await db.commit()
        user_fence_id = acquisition.fence.id

    async with factory() as db:
        with pytest.raises(cleanup.BookCleanupBlockedError) as exc_info:
            await cleanup.clear_book_assistant_data(
                db, user_id="u1", novel_id="n1", now=_t(6)
            )
        await db.rollback()
        assert user_fence_id in exc_info.value.fence_ids
        active = await db.get(AgentMaintenanceFence, user_fence_id)
        assert active is not None and active.status == "active"
        # 书数据原封不动，没有偷偷先取得书 fence 再失败。
        assert await _count(
            db, AgentMessage, AgentMessage.session_id == "sess-u1"
        ) == 1
        assert await _count(
            db, AgentMaintenanceFence,
            AgentMaintenanceFence.scope_type == "book",
            AgentMaintenanceFence.scope_id == "n1",
        ) == 1  # seed 的历史行
        assert await _count(
            db, AgentMaintenanceFence,
            AgentMaintenanceFence.scope_type == "user",
            AgentMaintenanceFence.scope_id == "u1",
        ) == 2  # seed 历史 + active

    # 释放 user fence 后清理成功，user 级 fence 记录/scope 事件仍保留。
    async with factory() as db:
        released = await fence.release_fence(db, fence_id=user_fence_id, now=_t(7))
        await db.commit()
        assert released is not None and released.changed
    async with factory() as db:
        result = await cleanup.clear_book_assistant_data(
            db, user_id="u1", novel_id="n1", now=_t(8)
        )
        await db.commit()
        assert result.performed is True
        assert await _count(
            db, AgentMaintenanceFence,
            AgentMaintenanceFence.scope_type == "user",
            AgentMaintenanceFence.scope_id == "u1",
        ) == 2
        assert await _count(
            db, AgentScopeEvent,
            AgentScopeEvent.scope_type == "user", AgentScopeEvent.scope_id == "u1",
        ) >= 1
        assert await _count(
            db, AgentMaintenanceFence,
            AgentMaintenanceFence.scope_type == "book",
            AgentMaintenanceFence.scope_id == "n1",
        ) == 0


def test_book_cleanup_blocked_by_active_user_fence_then_succeeds(tmp_path):
    _run(tmp_path, _book_cleanup_blocked_by_active_user_fence_scenario)


async def _book_cleanup_blocked_by_active_book_fence_scenario(factory):
    async with factory() as db:
        await _seed_account(db, user_id="u1", tag="u1")
        await _seed_book(db, user_id="u1", novel_id="n1", tag="u1")
        await db.commit()
    async with factory() as db:
        acquisition = await fence.acquire_fence(
            db,
            scope_type="book",
            scope_id="n1",
            kind=fence.FENCE_KIND_BACKUP_RESTORE,
            cancel_active_runs=False,
            now=_t(5),
        )
        await db.commit()
        fence_id = acquisition.fence.id
    async with factory() as db:
        with pytest.raises(cleanup.BookCleanupBlockedError):
            await cleanup.clear_book_assistant_data(
                db, user_id="u1", novel_id="n1", now=_t(6)
            )
        await db.rollback()
        active = await db.get(AgentMaintenanceFence, fence_id)
        assert active is not None and active.status == "active"
        assert await _count(
            db, AgentMessage, AgentMessage.session_id == "sess-u1"
        ) == 1


def test_book_cleanup_blocked_by_active_book_fence_keeps_data(tmp_path):
    _run(tmp_path, _book_cleanup_blocked_by_active_book_fence_scenario)


async def _book_cleanup_cross_account_guard_scenario(factory):
    async with factory() as db:
        await _seed_account(db, user_id="u1", tag="u1")
        await _seed_book(db, user_id="u1", novel_id="n1", tag="u1")
        await db.commit()
    async with factory() as db:
        with pytest.raises(Exception) as exc_info:
            await cleanup.clear_book_assistant_data(
                db, user_id="u2", novel_id="n1"
            )
        await db.rollback()
        assert "不属于" in str(exc_info.value) or "不存在" in str(exc_info.value)
        assert await _count(
            db, AgentMessage, AgentMessage.session_id == "sess-u1"
        ) == 1
        assert await db.get(BookAgentMemory, "mem-u1") is not None
        # 没有产生任何书级 fence。
        assert await _count(
            db, AgentMaintenanceFence,
            AgentMaintenanceFence.scope_type == "book",
            AgentMaintenanceFence.scope_id == "n1",
        ) == 1


def test_book_cleanup_cross_account_guard(tmp_path):
    _run(tmp_path, _book_cleanup_cross_account_guard_scenario)


# ── 清空归档会话 ────────────────────────────────────────────────────


async def _seed_archive_clear_scenario(factory) -> None:
    async with factory() as db:
        await _seed_account(db, user_id="u1", tag="u1")
        await _seed_account(db, user_id="u2", tag="u2")
        await _seed_book(db, user_id="u1", novel_id="n1", tag="u1")
        await _seed_book(db, user_id="u2", novel_id="n2", tag="u2")
        await db.commit()


async def _archive_clear_scenario(factory):
    await _seed_archive_clear_scenario(factory)
    async with factory() as db:
        # 当前会话 s1 上有活跃 run + 一条队列项：清空 s2 不得阻塞/取消/删除它们。
        thread = await repo.get_thread(db, "u1", "n1", "tab")
        assert thread is not None
        s1 = "sess-u1"
        s2 = "sess-u1-arch"
        s3 = "sess-u1-cleared"  # seed 的已清空墓碑：重复清空应幂等
        current_inbox = AgentInbox(
            id="in-current-u1",
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            session_id=s1,
            request_id="req-current-u1",
            payload_json='{"prose_text": "当前会话正文"}',
            status="queued",
            position=10,
            maintenance_generation=1,
        )
        db.add(current_inbox)
        # 归档会话 s2 放满会话归属行（含 legacy 无 run_id 审批、快照）。这里的
        # 行 id/seq 与 seed 的当前会话区分开。
        db.add(AgentMessage(id="msg-s2", session_id=s2, seq=1, role="user", content="旧对话"))
        db.add(AgentAttempt(id="att-s2", session_id=s2, run_id="run-s2", status="done", content="x"))
        db.add(AgentEvent(session_id=s2, session_seq=1, run_id="run-s2", type="message.created"))
        db.add(AgentInbox(
            id="in-s2-pending", user_id="u1", novel_id="n1", thread_key="tab",
            session_id=s2, request_id="req-s2-pending",
            payload_json='{"prose_text": "' + SECRET + '"}',
            status="held_after_logout", status_reason="logout", position=11,
        ))
        db.add(AgentInbox(
            id="in-s2-consumed", user_id="u1", novel_id="n1", thread_key="tab",
            session_id=s2, request_id="req-s2-consumed", payload_json="{}",
            status="consumed", position=12,
        ))
        db.add(AgentCommand(
            id="cmd-s2", command_id="cmd-s2-id", user_id="u1", novel_id="n1",
            thread_key="tab", session_id=s2, type="submit_input", payload_json="{}",
        ))
        db.add(AgentRun(
            id="run-s2", user_id="u1", novel_id="n1", thread_key="tab",
            session_id=s2, status="completed", started_at=_t(1), ended_at=_t(2),
        ))
        db.add(AgentRequest(
            id="req-s2", session_id=s2, run_id="run-s2", attempt_id="att-s2",
            provider="test", model="m",
        ))
        db.add(AgentContextSource(
            id="ctx-s2", request_id="req-s2", session_id=s2, source="memory",
            content_ref_json="{}", rendered_text_encrypted=b"secret",
            rendered_text_bytes=6,
        ))
        db.add(AgentArtifact(
            id="art-s2", session_id=s2, run_id="run-s2", message_id="msg-s2",
            kind="struct", payload_json="{}", status="proposed",
        ))
        db.add(AgentWriteEffect(
            id="eff-s2", run_id="run-s2", entity_type="book", entity_id="n1",
            field_path="title", after_json="{}", receipt_message_id="msg-s2",
        ))
        db.add(AgentCompaction(
            id="comp-s2", session_id=s2, covered_through_seq=1, summary_text="summary",
        ))
        db.add(AgentApproval(
            id="appr-s2", user_id="u1", novel_id="n1", thread_key="tab",
            session_id=s2, message_id="msg-s2", run_id=None, tool_name="write",
            status="expired", origin="legacy_import", legacy_status="pending",
        ))
        db.add(AgentInteraction(
            id="inter-s2", user_id="u1", novel_id="n1", session_id=s2,
            kind="writing_rule_confirm", payload_json="{}", status="pending",
        ))
        # 书级（session 为空）交互/记忆/决策/画像事件：清空会话不得删除。
        db.add(AgentInteraction(
            id="inter-book-keep", user_id="u1", novel_id="n1", session_id=None,
            kind="writing_rule_confirm", payload_json="{}", status="pending",
        ))
        await db.flush()
        await db.commit()

    async with factory() as db:
        s1_counts_before = {
            "messages": await _count(db, AgentMessage, AgentMessage.session_id == s1),
            "inbox": await _count(db, AgentInbox, AgentInbox.session_id == s1),
            "runs": await _count(db, AgentRun, AgentRun.session_id == s1),
        }
        result = await cleanup.clear_archived_session(
            db, session_id=s2, user_id="u1", now=_t(20)
        )
        await db.commit()

        assert result.performed is True
        assert result.cleared is True
        assert result.already_cleared is False
        assert result.cleared_at == _t(20)
        tomb = await db.get(AgentSession, s2)
        assert tomb is not None and tomb.cleared_at == _t(20)
        # 会话归属子表全部清除。
        assert await _count(db, AgentMessage, AgentMessage.session_id == s2) == 0
        assert await _count(db, AgentAttempt, AgentAttempt.session_id == s2) == 0
        assert await _count(db, AgentEvent, AgentEvent.session_id == s2) == 0
        assert await _count(db, AgentRequest, AgentRequest.session_id == s2) == 0
        assert await _count(
            db, AgentContextSource, AgentContextSource.session_id == s2
        ) == 0
        assert await _count(db, AgentArtifact, AgentArtifact.session_id == s2) == 0
        assert await _count(
            db, AgentCompaction, AgentCompaction.session_id == s2
        ) == 0
        assert await _count(db, AgentApproval, AgentApproval.session_id == s2) == 0
        assert await _count(db, AgentInteraction, AgentInteraction.session_id == s2) == 0
        assert await _count(db, AgentInbox, AgentInbox.session_id == s2) == 0
        assert await _count(db, AgentCommand, AgentCommand.session_id == s2) == 0
        assert await _count(db, AgentRun, AgentRun.session_id == s2) == 0
        assert await _count(db, AgentWriteEffect, AgentWriteEffect.id == "eff-s2") == 0
        # 墓碑保留；thread/current 指针、当前会话与当前队列、其它会话不变。
        assert await db.get(AgentSession, s2) is not None
        thread_after = await repo.get_thread(db, "u1", "n1", "tab")
        assert thread_after is not None and thread_after.current_session_id == s1
        assert await _count(db, AgentMessage, AgentMessage.session_id == s1) == s1_counts_before["messages"]
        assert await _count(db, AgentInbox, AgentInbox.session_id == s1) == s1_counts_before["inbox"]
        assert await _count(db, AgentRun, AgentRun.session_id == s1) == s1_counts_before["runs"]
        assert await db.get(AgentInbox, "in-current-u1") is not None
        assert await db.get(AgentSession, s3) is not None
        # 书级记忆/决策/画像事件/交互/授权不受影响（书级资产保留）。
        assert await db.get(BookAgentMemory, "mem-u1") is not None
        assert await db.get(BookDecision, "dec-u1") is not None
        assert await db.get(WriterProfileEvent, "wpe-u1") is not None
        assert await db.get(AgentInteraction, "inter-book-keep") is not None
        assert await db.get(AgentBookGrant, ("u1", "n1")) is not None
        assert await db.get(AgentInteraction, "inter-book-u1") is not None
        # 另一账号的会话内容不变。
        assert await db.get(AgentSession, "sess-u2") is not None
        assert await _count(db, AgentMessage, AgentMessage.session_id == "sess-u2") == 1

        # 幂等重复清空：不再删除任何行，墓碑保持。
        again = await cleanup.clear_archived_session(
            db, session_id=s2, user_id="u1", now=_t(21)
        )
        await db.commit()
        assert again.cleared is True and again.already_cleared is True
        assert again.performed is False
        assert all(v == 0 for v in again.deleted_counts.values())
        assert (await db.get(AgentSession, s2)).cleared_at == _t(20)

        # 迟到操作：继续/入队/消息写入都因 cleared_at 被拒，不复活内容。
        with pytest.raises(repo.SessionUnavailableError):
            await repo.switch_current_session(
                db, user_id="u1", novel_id="n1", thread_key="tab", session_id=s2
            )
        with pytest.raises(repo.SessionUnavailableError):
            await repo.append_message(db, s2, role="user", content="迟到正文")
        with pytest.raises(repo.SessionUnavailableError):
            await interaction_service.create_interaction(
                db,
                user_id="u1",
                novel_id="n1",
                kind="writing_rule_confirm",
                original_text="x",
                session_id=s2,
            )
        await db.rollback()
        assert await _count(db, AgentMessage, AgentMessage.session_id == s2) == 0


def test_clear_archived_session_tombstone_content_scope_and_late_rejection(tmp_path):
    _run(tmp_path, _archive_clear_scenario)


async def _archive_clear_rejections_scenario(factory):
    await _seed_archive_clear_scenario(factory)
    async with factory() as db:
        # 当前会话拒绝。
        with pytest.raises(cleanup.SessionClearNotAllowedError) as exc_info:
            await cleanup.clear_archived_session(
                db, session_id="sess-u1", user_id="u1"
            )
        await db.rollback()
        assert exc_info.value.reason == "current_session"
        assert (await db.get(AgentSession, "sess-u1")).cleared_at is None
        assert await _count(
            db, AgentMessage, AgentMessage.session_id == "sess-u1"
        ) == 1

    async with factory() as db:
        # 另一线程内：归档会话自身仍有活跃 run，清空必须拒绝且不写墓碑。
        db.add(AgentThread(
            user_id="u1", novel_id="n1", thread_key="tab-arch",
            current_session_id="sess-arch-current", queue_state="queued",
        ))
        db.add(AgentSession(
            id="sess-arch-current", user_id="u1", novel_id="n1",
            thread_key="tab-arch", created_at=_t(3),
        ))
        db.add(AgentSession(
            id="sess-arch-active", user_id="u1", novel_id="n1",
            thread_key="tab-arch", created_at=_t(2), archived_at=_t(2),
        ))
        db.add(AgentMessage(
            id="msg-arch-active", session_id="sess-arch-active", seq=1,
            role="user", content="活跃归档会话正文",
        ))
        db.add(AgentRun(
            id="run-arch-active", user_id="u1", novel_id="n1",
            thread_key="tab-arch", session_id="sess-arch-active",
            status="waiting_approval", started_at=_t(3),
        ))
        await db.commit()
    async with factory() as db:
        with pytest.raises(cleanup.SessionClearNotAllowedError) as exc_info:
            await cleanup.clear_archived_session(
                db, session_id="sess-arch-active", user_id="u1"
            )
        await db.rollback()
        assert exc_info.value.reason == "active_run"
        assert exc_info.value.active_run_ids == ("run-arch-active",)
        assert (await db.get(AgentSession, "sess-arch-active")).cleared_at is None
        assert await db.get(AgentRun, "run-arch-active") is not None
        assert await db.get(AgentMessage, "msg-arch-active") is not None

    async with factory() as db:
        # 跨账号不可清；不存在的会话同报不存在。
        with pytest.raises(cleanup.SessionClearNotFoundError):
            await cleanup.clear_archived_session(
                db, session_id="sess-arch-active", user_id="u2"
            )
        await db.rollback()
        assert (await db.get(AgentSession, "sess-arch-active")).cleared_at is None
        with pytest.raises(cleanup.SessionClearNotFoundError):
            await cleanup.clear_archived_session(
                db, session_id="sess-does-not-exist", user_id="u1"
            )
        await db.rollback()

    # 线程在其当前会话（sess-u1）上的活跃 run 不阻塞清空另一归档会话，
    # 也不会被取消或删除。
    async with factory() as db:
        result = await cleanup.clear_archived_session(
            db, session_id="sess-u1-arch", user_id="u1", now=_t(30)
        )
        await db.commit()
        assert result.cleared is True
        assert result.already_cleared is False
        assert (await db.get(AgentSession, "sess-u1-arch")).cleared_at == _t(30)
        assert (await db.get(AgentSession, "sess-u1")).cleared_at is None
        assert await db.get(AgentRun, "run-u1-active") is not None
        assert await _count(
            db, AgentMessage, AgentMessage.session_id == "sess-u1"
        ) == 1


def test_clear_archived_session_rejects_current_active_run_and_cross_account(tmp_path):
    _run(tmp_path, _archive_clear_rejections_scenario)


# ── 路由接线（直接调用 delete 协程，避免模块级 env 相互影响）───────────


async def _route_delete_scenario(factory):
    from novels.router import delete as delete_novel_route

    async with factory() as db:
        await _seed_account(db, user_id="u1", tag="u1")
        await _seed_book(db, user_id="u1", novel_id="n1", tag="u1")
        await _seed_book(db, user_id="u1", novel_id="n1b", tag="u1b")
        await db.commit()

    async with factory() as db:
        other_before = await repo.count_scope_rows(db, user_id="u1", novel_id="n1b")
        result = await delete_novel_route("n1", user={"id": "u1"}, db=db)
        await db.commit()
        assert result == {"ok": True}
        novel = await db.get(Novel, "n1")
        assert novel is not None and novel.status == "deleted"
        after = await repo.count_scope_rows(db, user_id="u1", novel_id="n1")
        assert all(count == 0 for count in after.values()), after
        assert await _count(db, BookAgentMemory, BookAgentMemory.novel_id == "n1") == 0
        assert await _count(db, BookDecision, BookDecision.novel_id == "n1") == 0
        assert await _count(db, WriterProfileEvent, WriterProfileEvent.novel_id == "n1") == 0
        assert await repo.count_scope_rows(db, user_id="u1", novel_id="n1b") == other_before
        assert await db.get(BookAgentMemory, "mem-u1b") is not None

        # 重复删除：仍 200/ok，幂等且不再留行。
        again = await delete_novel_route("n1", user={"id": "u1"}, db=db)
        await db.commit()
        assert again == {"ok": True}
        assert await _count(
            db, AgentMaintenanceFence, AgentMaintenanceFence.scope_id == "n1"
        ) == 0
        # 已删书的旧窗口迟到队列提交被拒，不重建 thread/session/inbox。
        with pytest.raises(repo.AgentNotFoundError):
            await queue_service.enqueue_input_for_thread(
                db,
                user_id="u1",
                novel_id="n1",
                thread_key="tab",
                request_id="late-after-book-delete",
                auto_schedule=False,
            )
        await db.rollback()
        with pytest.raises(repo.AgentNotFoundError):
            await repo.create_session(
                db,
                user_id="u1",
                novel_id="n1",
                thread_key="tab",
                make_current=True,
            )
        await db.rollback()
        with pytest.raises(repo.AgentNotFoundError):
            await queue_service.continue_one(
                db, user_id="u1", novel_id="n1", thread_key="tab"
            )
        await db.rollback()
        assert await _count(db, AgentThread, AgentThread.novel_id == "n1") == 0
        assert await _count(db, AgentSession, AgentSession.novel_id == "n1") == 0
        assert await _count(db, AgentInbox, AgentInbox.novel_id == "n1") == 0

    # 逻辑归属校验：别的账号删除这本书应当 404，且书/助手数据仍在。
    async with factory() as db:
        from fastapi import HTTPException

        with pytest.raises(HTTPException) as exc_info:
            await delete_novel_route("n1b", user={"id": "u2"}, db=db)
        assert exc_info.value.status_code == 404
        await db.rollback()

    # 书级 active fence 时删书被 409 阻塞，作品与助手数据都不动。
    async with factory() as db:
        acquisition = await fence.acquire_fence(
            db, scope_type="book", scope_id="n1b",
            kind=fence.FENCE_KIND_BACKUP_RESTORE, cancel_active_runs=False, now=_t(4),
        )
        await db.commit()
        fence_id = acquisition.fence.id
    async with factory() as db:
        from fastapi import HTTPException

        with pytest.raises(HTTPException) as exc_info:
            await delete_novel_route("n1b", user={"id": "u1"}, db=db)
        assert exc_info.value.status_code == 409
        await db.rollback()
        assert (await db.get(Novel, "n1b")).status != "deleted"
        assert await db.get(AgentMaintenanceFence, fence_id) is not None
        assert await _count(
            db, AgentMessage, AgentMessage.session_id == "sess-u1b"
        ) == 1


def test_novel_delete_route_wires_book_cleanup_and_keeps_owner_guard(tmp_path):
    _run(tmp_path, _route_delete_scenario)


def test_novel_delete_route_without_agent_tables_is_graceful(tmp_path):
    """旧库/未初始化 agent_* 表时，删书路由仍成功并清理旧书级记忆。"""

    async def _go():
        engine = _new_engine(tmp_path / "legacy_only.db")
        try:
            tables = [
                table
                for name, table in Base.metadata.tables.items()
                if not name.startswith("agent_")
            ]
            async with engine.begin() as conn:
                await conn.run_sync(
                    lambda sync_conn: Base.metadata.create_all(
                        sync_conn, tables=tables
                    )
                )
            factory = async_sessionmaker(engine, expire_on_commit=False)
            async with factory() as db:
                db.add(User(id="u-legacy", email="u-legacy@example.com", password_hash="*"))
                db.add(Novel(
                    id="n-legacy", user_id="u-legacy", name="Legacy",
                    slug="legacy", root_path="/tmp/legacy",
                ))
                db.add(BookAgentMemory(
                    id="mem-legacy", novel_id="n-legacy", content="legacy memory",
                    created_at="", updated_at="",
                ))
                await db.commit()
            async with factory() as db:
                from novels.router import delete as delete_novel_route

                assert await cleanup.book_cleanup_tables_ready(db) is False
                result = await delete_novel_route(
                    "n-legacy", user={"id": "u-legacy"}, db=db
                )
                assert result == {"ok": True}
                novel = await db.get(Novel, "n-legacy")
                assert novel is not None and novel.status == "deleted"
                assert await _count(
                    db, BookAgentMemory, BookAgentMemory.novel_id == "n-legacy"
                ) == 0
        finally:
            await engine.dispose()

    asyncio.run(_go())
