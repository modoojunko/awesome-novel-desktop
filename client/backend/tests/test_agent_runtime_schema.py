"""c-agent-runtime-sqlite 1.1: agent_* ORM 模型的表/字段/约束测试。

使用独立的内存 SQLite 建 `Base.metadata`，不依赖全局测试库状态。
"""

from datetime import datetime

import pytest
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

import models  # noqa: F401 —— 注册全部 ORM 表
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
    AgentQuestion,
    AgentMigrationRecord,
    AgentRequest,
    AgentRun,
    AgentScopeEvent,
    AgentSession,
    AgentThread,
    AgentWriteEffect,
)

# design.md §1 / docs/arc/06-agent-harness-v2-design.md §5 的 22 张新表及字段。
EXPECTED_COLUMNS = {
    "agent_threads": {
        "user_id", "novel_id", "thread_key", "current_session_id",
        "model_override", "thinking_override", "queue_state", "queue_reason",
        "queue_updated_at", "updated_at",
    },
    "agent_sessions": {
        "id", "user_id", "novel_id", "thread_key", "page_cursor",
        "created_at", "archived_at", "cleared_at",
    },
    "agent_messages": {
        "id", "session_id", "seq", "role", "kind", "content", "payload_json",
        "status", "run_id", "attempt_id", "tool_call_id", "created_at", "updated_at",
    },
    "agent_attempts": {
        "id", "session_id", "run_id", "message_id", "status", "content",
        "tokens_in", "tokens_out", "started_at", "updated_at",
    },
    "agent_events": {
        "id", "session_id", "session_seq", "run_id", "type", "payload_json",
        "created_at",
    },
    "agent_scope_events": {
        "id", "scope_type", "scope_id", "scope_seq", "type", "payload_json",
        "created_at",
    },
    "agent_inbox": {
        "id", "user_id", "novel_id", "thread_key", "session_id", "request_id",
        "payload_json", "status", "status_reason", "position", "run_id",
        "maintenance_generation", "created_at", "updated_at", "consumed_at",
    },
    "agent_commands": {
        "id", "command_id", "user_id", "novel_id", "thread_key", "session_id",
        "type", "payload_json", "result_json", "created_at",
    },
    "agent_runs": {
        "id", "user_id", "novel_id", "thread_key", "session_id", "inbox_id",
        "status", "status_reason", "lease_owner", "lease_until",
        "policy_snapshot_json", "model_snapshot_json", "maintenance_generation",
        "cancel_requested", "started_at", "ended_at", "error",
    },
    "agent_requests": {
        "id", "session_id", "run_id", "attempt_id", "provider", "model",
        "context_window", "max_output", "thinking_json", "tool_manifest_hash",
        "system_prompt_hash", "prompt_pack_version", "persona_hash", "usage_json",
        "created_at",
    },
    "agent_context_sources": {
        "id", "request_id", "session_id", "source", "revision", "text_hash",
        "content_ref_json", "rendered_text_encrypted", "rendered_text_bytes",
        "created_at",
    },
    "agent_approvals": {
        "id", "user_id", "novel_id", "thread_key", "session_id", "message_id",
        "run_id", "tool_call_id", "tool_name", "args_hash", "args_json",
        "preview_json", "preview_hash", "human_only", "status", "expires_at",
        "created_at", "decided_at", "decided_by", "target_versions_json",
        "tool_policy_hash", "binding_hash", "supersedes_approval_id",
        "superseded_by_approval_id", "superseded_at", "origin", "legacy_status",
    },
    "agent_artifacts": {
        "id", "session_id", "run_id", "message_id", "kind", "payload_json",
        "target_key", "target_version", "status", "adopted_at", "created_at",
        "origin",
    },
    "agent_write_effects": {
        "id", "run_id", "tool_call_id", "entity_type", "entity_id", "field_path",
        "before_json", "after_json", "version_before", "version_after", "undoable",
        "receipt_message_id", "undone_at", "created_at",
    },
    "agent_compactions": {
        "id", "session_id", "covered_through_seq", "summary_text", "working_state",
        "model", "created_at",
    },
    "agent_book_grants": {"user_id", "novel_id", "tier", "updated_at"},
    "agent_maintenance_fences": {
        "id", "scope_type", "scope_id", "kind", "generation", "status",
        "started_at", "finished_at", "owner", "note",
    },
    "agent_migration_pending": {
        "id", "user_id", "novel_id", "source_type", "source_path",
        "source_fingerprint", "state", "reason", "attempts", "created_at",
        "updated_at",
    },
    "agent_migration_records": {
        "id", "user_id", "attempt_seq", "started_at", "finished_at", "status",
        "conversation_count", "memory_count", "decision_count", "profile_count",
        "unfinished_count", "unfinished_json", "error_message",
        "retry_of_record_id", "legacy_version", "target_version", "source_retained",
    },
    "agent_questions": {
        "id", "user_id", "novel_id", "thread_key", "session_id", "run_id",
        "tool_call_id", "message_id", "status", "revision", "questions_json",
        "answers_json", "created_at", "updated_at", "answered_at", "answered_by",
    },
    "agent_interactions": {
        "id", "user_id", "novel_id", "session_id", "kind", "payload_json",
        "source_message_id", "source_run_id", "consent_kind", "consent_message_id",
        "target_key", "status", "created_at", "updated_at", "decided_at",
        "decided_by", "superseded_by_id", "revision",
    },
    "agent_account_states": {
        "user_id", "deleted", "deleted_at", "cleanup_status", "cleanup_attempts",
        "last_error", "signal_version", "updated_at",
    },
    "agent_backup_bindings": {
        "id", "backup_origin_id", "user_id", "novel_id", "kind", "source_id",
        "target_id", "created_at",
    },
}


@pytest.fixture()
def engine():
    eng = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(eng)
    yield eng
    eng.dispose()


@pytest.fixture()
def session(engine):
    with Session(engine, expire_on_commit=False) as s:
        yield s


# ─── 最小对象工厂 ────────────────────────────────────────────────────


def _run(run_id: str, *, thread_key: str = "t1", session_id: str = "s1",
         user_id: str = "u1", novel_id: str = "n1", status: str = "running") -> AgentRun:
    return AgentRun(
        id=run_id, user_id=user_id, novel_id=novel_id, thread_key=thread_key,
        session_id=session_id, status=status,
    )


def _approval(approval_id: str, **overrides) -> AgentApproval:
    data = {
        "id": approval_id,
        "user_id": "u1",
        "novel_id": "n1",
        "thread_key": "t1",
        "session_id": "s1",
        "message_id": "m1",
        "tool_name": "write_chapter_fields",
    }
    data.update(overrides)
    return AgentApproval(**data)


def _fence(fence_id: str, *, scope_type: str = "book", scope_id: str = "n1",
           generation: int = 1, status: str = "active") -> AgentMaintenanceFence:
    return AgentMaintenanceFence(
        id=fence_id, scope_type=scope_type, scope_id=scope_id, kind="delete_book",
        generation=generation, status=status,
    )


def _inbox(inbox_id: str, request_id: str, *, position: int = 1) -> AgentInbox:
    return AgentInbox(
        id=inbox_id, user_id="u1", novel_id="n1", thread_key="t1",
        session_id="s1", request_id=request_id, position=position,
    )


def _commit(session: Session, obj) -> None:
    session.add(obj)
    session.commit()


def _assert_integrity_error(session: Session, obj) -> None:
    session.add(obj)
    with pytest.raises(IntegrityError):
        session.commit()
    session.rollback()


# ─── 表/字段清单 ─────────────────────────────────────────────────────


def test_metadata_has_all_agent_tables_and_key_columns():
    tables = Base.metadata.tables
    agent_tables = {name for name in tables if name.startswith("agent_")}
    assert set(EXPECTED_COLUMNS) <= agent_tables

    for table_name, expected in EXPECTED_COLUMNS.items():
        actual = set(tables[table_name].columns.keys())
        assert expected <= actual, f"{table_name}: missing {expected - actual}"

    # c-agent-runtime-sqlite 3.3：退役旧助手语义表已隔离到独立 legacy
    # metadata，不再进新版本 Base.metadata / create_all 目标。
    assert {"assistant_sessions", "assistant_messages"}.isdisjoint(tables)
    from models.assistant import LegacyAssistantBase

    assert {"assistant_sessions", "assistant_messages"} <= set(
        LegacyAssistantBase.metadata.tables
    )
    # 也不引入已废弃的 profile proposals 表。
    assert "agent_profile_proposals" not in tables


def test_model_classes_are_exported_from_models_package():
    export_names = [
        "AgentThread", "AgentSession", "AgentMessage", "AgentAttempt",
        "AgentEvent", "AgentInbox", "AgentCommand", "AgentRun", "AgentRequest",
        "AgentContextSource", "AgentApproval", "AgentArtifact", "AgentWriteEffect",
        "AgentCompaction", "AgentBookGrant", "AgentMaintenanceFence",
        "AgentMigrationPending", "AgentMigrationRecord", "AgentInteraction",
        "AgentScopeEvent", "AgentAccountState", "AgentBackupBinding",
    ]
    for name in export_names:
        cls = getattr(models, name)
        assert cls.__tablename__ in EXPECTED_COLUMNS


# ─── create_all 与索引 ──────────────────────────────────────────────


def test_sqlite_create_all_builds_all_tables_and_indexes(engine):
    inspector = inspect(engine)
    table_names = set(inspector.get_table_names())
    assert set(EXPECTED_COLUMNS) <= table_names

    def index_names(table_name: str) -> set[str]:
        # SQLite 的 UniqueConstraint 由自动索引承载，inspector 归入
        # get_unique_constraints 而不是 get_indexes，这里合并判断。
        indexes = {index["name"] for index in inspector.get_indexes(table_name)}
        uniques = {
            uq["name"] for uq in inspector.get_unique_constraints(table_name)
        }
        return indexes | uniques

    assert "uq_agent_events_session_seq" in index_names("agent_events")
    assert "uq_agent_scope_events_scope_seq" in index_names("agent_scope_events")
    assert "uq_agent_messages_session_seq" in index_names("agent_messages")
    assert "uq_agent_inbox_request_id" in index_names("agent_inbox")
    assert "uq_agent_commands_command_id" in index_names("agent_commands")
    assert "uq_agent_backup_bindings_origin_kind_source" in index_names(
        "agent_backup_bindings"
    )
    assert "uq_agent_migration_records_user_attempt" in index_names(
        "agent_migration_records"
    )
    assert "uq_agent_runs_active_thread" in index_names("agent_runs")
    assert "uq_agent_maintenance_fences_active_scope" in index_names(
        "agent_maintenance_fences"
    )
    assert "uq_agent_maintenance_fences_scope_generation" in index_names(
        "agent_maintenance_fences"
    )

    # SQLite 部分唯一索引必须带 WHERE 谓词，不能是普通唯一索引。
    with engine.connect() as conn:
        run_index_sql = conn.execute(
            text(
                "SELECT sql FROM sqlite_master WHERE type='index' "
                "AND name='uq_agent_runs_active_thread'"
            )
        ).scalar_one()
        fence_index_sql = conn.execute(
            text(
                "SELECT sql FROM sqlite_master WHERE type='index' "
                "AND name='uq_agent_maintenance_fences_active_scope'"
            )
        ).scalar_one()
    assert "WHERE" in run_index_sql.upper()
    assert "running" in run_index_sql
    assert "waiting_approval" in run_index_sql
    assert "cancelling" in run_index_sql
    assert "WHERE" in fence_index_sql.upper()
    assert "active" in fence_index_sql


# ─── 会话内唯一键 ────────────────────────────────────────────────────


def test_message_session_seq_is_unique(session):
    _commit(session, AgentMessage(id="m1", session_id="s1", seq=1, role="user"))
    _assert_integrity_error(
        session, AgentMessage(id="m2", session_id="s1", seq=1, role="assistant")
    )

    # 不同 session 可以复用 seq。
    _commit(session, AgentMessage(id="m3", session_id="s2", seq=1, role="user"))
    _commit(session, AgentMessage(id="m4", session_id="s1", seq=2, role="assistant"))


def test_event_session_seq_unique(session):
    _commit(session, AgentEvent(session_id="s1", session_seq=1, type="message.created"))
    _assert_integrity_error(
        session, AgentEvent(session_id="s1", session_seq=1, type="message.updated")
    )
    _commit(session, AgentEvent(session_id="s2", session_seq=1, type="message.created"))


def test_scope_event_unique_is_per_scope(session):
    _commit(
        session,
        AgentScopeEvent(scope_type="thread", scope_id="t1", scope_seq=1, type="x"),
    )
    _assert_integrity_error(
        session,
        AgentScopeEvent(scope_type="thread", scope_id="t1", scope_seq=1, type="y"),
    )
    # 同 seq、不同 scope_id / scope_type 各自独立。
    _commit(
        session,
        AgentScopeEvent(scope_type="thread", scope_id="t2", scope_seq=1, type="x"),
    )
    _commit(
        session,
        AgentScopeEvent(scope_type="book", scope_id="t1", scope_seq=1, type="x"),
    )


def test_inbox_request_id_command_id_and_backup_binding_unique(session):
    _commit(session, _inbox("i1", "req-1"))
    _assert_integrity_error(session, _inbox("i2", "req-1", position=2))
    _commit(session, _inbox("i3", "req-2", position=2))

    _commit(
        session,
        AgentCommand(id="c1", command_id="cmd-1", user_id="u1", type="submit_input"),
    )
    _assert_integrity_error(
        session,
        AgentCommand(id="c2", command_id="cmd-1", user_id="u1", type="cancel_run"),
    )
    _commit(
        session,
        AgentCommand(id="c3", command_id="cmd-2", user_id="u1", type="cancel_run"),
    )

    _commit(
        session,
        AgentBackupBinding(
            id="b1", backup_origin_id="origin-1", user_id="u1", kind="message",
            source_id="m1", target_id="tm1",
        ),
    )
    _assert_integrity_error(
        session,
        AgentBackupBinding(
            id="b2", backup_origin_id="origin-1", user_id="u1", kind="message",
            source_id="m1", target_id="tm2",
        ),
    )
    # 类别不同属于不同身份。
    _commit(
        session,
        AgentBackupBinding(
            id="b3", backup_origin_id="origin-1", user_id="u1", kind="session",
            source_id="m1", target_id="ts1",
        ),
    )


def test_migration_record_attempt_seq_unique_per_user(session):
    _commit(session, AgentMigrationRecord(id="mr1", user_id="u1", attempt_seq=1))
    _assert_integrity_error(
        session, AgentMigrationRecord(id="mr2", user_id="u1", attempt_seq=1)
    )
    _commit(session, AgentMigrationRecord(id="mr3", user_id="u2", attempt_seq=1))
    _commit(session, AgentMigrationRecord(id="mr4", user_id="u1", attempt_seq=2))


# ─── run 线程级活跃唯一部分索引 ─────────────────────────────────────


def test_active_run_unique_is_thread_level_and_partial(session):
    _commit(session, _run("r1", session_id="s1", status="running"))

    # 同线程不同 session 也冲突：唯一约束在线程级，不是 session 级。
    _assert_integrity_error(session, _run("r2", session_id="s2", status="running"))
    for active_status in ("waiting_approval", "cancelling"):
        _assert_integrity_error(session, _run("rx", status=active_status))

    # 另一个线程（同书/同用户）可以同时活跃。
    _commit(session, _run("r3", thread_key="t2", session_id="s3", status="running"))

    # 终态不占活跃名额，可保留多条。
    for idx, terminal in enumerate(
        ("completed", "cancelled", "failed", "interrupted", "budget_exhausted")
    ):
        _commit(session, _run(f"rt-{idx}", status=terminal))

    # 活跃 run 结束后，同线程可再有一个活跃 run。
    r1 = session.get(AgentRun, "r1")
    r1.status = "completed"
    session.commit()
    _commit(session, _run("r4", status="running"))
    r4 = session.get(AgentRun, "r4")
    r4.status = "cancelled"
    session.commit()
    _commit(session, _run("r5", status="running"))


def test_run_status_check_rejects_unknown_status(session):
    _assert_integrity_error(session, _run("r1", status="queued"))


# ─── 维护 fence 部分唯一 + generation ───────────────────────────────


def test_maintenance_fence_active_partial_unique(session):
    _commit(session, _fence("f1", generation=1))
    _assert_integrity_error(session, _fence("f2", generation=2))

    # 其他 scope 可同时 active（同 scope_id 但不同 scope_type 也独立）。
    _commit(session, _fence("f3", scope_id="n2", generation=1))
    _commit(session, _fence("f4", scope_type="user", scope_id="n1", generation=1))

    # 释放后可取得下一代 active；同 scope 下 generation 不可重复。
    f1 = session.get(AgentMaintenanceFence, "f1")
    f1.status = "released"
    f1.finished_at = datetime.now()
    session.commit()
    _commit(session, _fence("f5", generation=2))
    _assert_integrity_error(session, _fence("f6", generation=3))  # 已有 active
    f5 = session.get(AgentMaintenanceFence, "f5")
    f5.status = "released"
    session.commit()
    _assert_integrity_error(session, _fence("f7", generation=1))  # 重复 generation
    _commit(session, _fence("f8", generation=3))


def test_maintenance_fence_scope_and_status_checks(session):
    _assert_integrity_error(session, _fence("f1", scope_type="thread"))
    _assert_integrity_error(session, _fence("f2", status="closed"))


# ─── 审批归属/run_id CHECK ──────────────────────────────────────────


def test_approval_runtime_requires_run_id(session):
    _assert_integrity_error(session, _approval("a1", origin="runtime", run_id=None))
    _commit(session, _approval("a2", origin="runtime", run_id="r1"))


def test_approval_legacy_import_may_have_null_run_id(session):
    _commit(session, _approval("a1", origin="legacy_import", run_id=None))
    _commit(session, _approval("a2", origin="legacy_import", run_id="r-other"))


def test_approval_requires_attribution_even_for_legacy_import(session):
    # 旧 gate 不得写无主行：session/message（以及 user/novel）都必填。
    _assert_integrity_error(
        session, _approval("a1", origin="legacy_import", session_id=None)
    )
    _assert_integrity_error(
        session, _approval("a2", origin="legacy_import", message_id=None)
    )
    _assert_integrity_error(
        session, _approval("a3", origin="legacy_import", user_id=None)
    )
    _assert_integrity_error(
        session, _approval("a4", origin="legacy_import", novel_id=None)
    )


def test_approval_origin_and_status_checks(session):
    _assert_integrity_error(session, _approval("a1", origin="other", run_id="r1"))
    _assert_integrity_error(
        session, _approval("a2", origin="runtime", run_id="r1", status="void")
    )


# ─── 其他枚举 CHECK ─────────────────────────────────────────────────


def test_scope_type_check(session):
    _assert_integrity_error(
        session,
        AgentScopeEvent(scope_type="novel", scope_id="n1", scope_seq=1, type="x"),
    )


def test_inbox_status_check(session):
    _assert_integrity_error(
        session,
        AgentInbox(
            id="i1", user_id="u1", novel_id="n1", thread_key="t1",
            session_id="s1", request_id="req-1", position=1, status="done",
        ),
    )
    _commit(
        session,
        AgentInbox(
            id="i2", user_id="u1", novel_id="n1", thread_key="t1", session_id="s1",
            request_id="req-2", position=1, status="held_after_restart",
            status_reason="app_restart",
        ),
    )


def test_interaction_status_and_kind_check(session):
    _assert_integrity_error(
        session,
        AgentInteraction(
            id="in1", user_id="u1", kind="writing_rule_confirm", status="open"
        ),
    )
    _assert_integrity_error(
        session,
        AgentInteraction(id="in2", user_id="u1", kind="unknown_kind"),
    )
    _commit(
        session,
        AgentInteraction(
            id="in3", user_id="u1", kind="profile_proposal", status="withdrawn"
        ),
    )


def test_migration_record_status_and_account_cleanup_status_check(session):
    _assert_integrity_error(
        session,
        AgentMigrationRecord(
            id="mr1", user_id="u1", attempt_seq=1, status="partial"
        ),
    )
    _commit(
        session,
        AgentMigrationRecord(id="mr2", user_id="u1", attempt_seq=1, status="pending_books"),
    )

    _assert_integrity_error(
        session,
        AgentAccountState(user_id="u1", cleanup_status="running"),
    )
    # cleanup_status 可为 NULL（尚未触发删除清理）。
    _commit(session, AgentAccountState(user_id="u1", cleanup_status=None))
    _commit(session, AgentAccountState(user_id="u2", deleted=True, cleanup_status="done"))


# ─── 默认值与可空性 ─────────────────────────────────────────────────


def test_thread_and_session_defaults_and_tombstone_nullable(session):
    thread = AgentThread(user_id="u1", novel_id="n1", thread_key="t1")
    _commit(session, thread)
    assert thread.current_session_id is None
    assert thread.queue_state == "queued"
    assert thread.queue_reason is None
    assert thread.queue_updated_at is None
    assert thread.model_override is None
    assert thread.updated_at is not None

    sess = AgentSession(id="s1", user_id="u1", novel_id="n1", thread_key="t1")
    _commit(session, sess)
    assert sess.page_cursor == ""
    assert sess.archived_at is None
    assert sess.cleared_at is None
    assert sess.created_at is not None

    # cleared_at 墓碑可写非空值并保留。
    sess.cleared_at = datetime.now()
    session.commit()
    assert session.get(AgentSession, "s1").cleared_at is not None
    assert thread.current_session_id is None


def test_run_inbox_and_message_defaults(session):
    run = _run("r1")
    _commit(session, run)
    assert run.status == "running"
    assert run.status_reason is None
    assert run.lease_owner is None
    assert run.lease_until is None
    assert run.maintenance_generation == 0
    assert run.cancel_requested is False
    assert run.policy_snapshot_json == "{}"
    assert run.model_snapshot_json == "{}"
    assert run.started_at is not None
    assert run.ended_at is None
    assert run.error is None

    inbox = _inbox("i1", "req-1")
    _commit(session, inbox)
    assert inbox.status == "queued"
    assert inbox.status_reason is None
    assert inbox.payload_json == "{}"
    assert inbox.maintenance_generation == 0
    assert inbox.run_id is None
    assert inbox.consumed_at is None

    msg = AgentMessage(id="m1", session_id="s1", seq=1, role="user")
    _commit(session, msg)
    assert msg.kind == ""
    assert msg.content == ""
    assert msg.payload_json == "{}"
    assert msg.status == "done"
    assert msg.run_id is None
    assert msg.attempt_id is None
    assert msg.tool_call_id is None

    att = AgentAttempt(id="at1", session_id="s1", run_id="r1")
    _commit(session, att)
    assert att.status == "streaming"
    assert att.content == ""
    assert att.tokens_in == 0
    assert att.tokens_out == 0
    assert att.message_id is None


def test_approval_and_interaction_defaults(session):
    approval = _approval("a1", run_id="r1")
    _commit(session, approval)
    assert approval.origin == "runtime"
    assert approval.status == "pending"
    assert approval.human_only is False
    assert approval.legacy_status is None
    assert approval.decided_at is None
    assert approval.supersedes_approval_id is None
    assert approval.superseded_by_approval_id is None

    interaction = AgentInteraction(id="in1", user_id="u1", kind="writing_rule_confirm")
    _commit(session, interaction)
    assert interaction.status == "pending"
    assert interaction.revision == 1
    assert interaction.payload_json == "{}"
    assert interaction.novel_id is None
    assert interaction.session_id is None
    assert interaction.decided_at is None
    assert interaction.decided_by is None
    assert interaction.superseded_by_id is None


def test_migration_record_account_state_and_remaining_defaults(session):
    record = AgentMigrationRecord(id="mr1", user_id="u1", attempt_seq=1)
    _commit(session, record)
    assert record.status == "in_progress"
    assert record.conversation_count == 0
    assert record.memory_count == 0
    assert record.decision_count == 0
    assert record.profile_count == 0
    assert record.unfinished_count == 0
    assert record.unfinished_json == "[]"
    assert record.source_retained is False
    assert record.finished_at is None
    assert record.error_message is None
    assert record.retry_of_record_id is None

    account = AgentAccountState(user_id="u1")
    _commit(session, account)
    assert account.deleted is False
    assert account.deleted_at is None
    assert account.cleanup_status is None
    assert account.cleanup_attempts == 0
    assert account.last_error is None
    assert account.signal_version == 0

    grant = AgentBookGrant(user_id="u1", novel_id="n1")
    _commit(session, grant)
    assert grant.tier == "confirm_each"

    source = AgentContextSource(id="cs1", request_id="req1", session_id="s1", source="memory")
    _commit(session, source)
    assert source.content_ref_json is None
    assert source.rendered_text_encrypted is None
    assert source.rendered_text_bytes == 0

    effect = AgentWriteEffect(
        id="we1", run_id="r1", entity_type="chapter", entity_id="c1"
    )
    _commit(session, effect)
    assert effect.field_path == ""
    assert effect.before_json is None
    assert effect.version_before is None
    assert effect.undoable is False
    assert effect.receipt_message_id is None
    assert effect.undone_at is None

    compaction = AgentCompaction(id="cp1", session_id="s1", covered_through_seq=3)
    _commit(session, compaction)
    assert compaction.summary_text == ""
    assert compaction.working_state is None
    assert compaction.model is None

    request = AgentRequest(id="rq1", session_id="s1")
    _commit(session, request)
    assert request.provider == ""
    assert request.model == ""
    assert request.context_window is None
    assert request.max_output is None
    assert request.thinking_json == "{}"
    assert request.usage_json == "{}"

    command = AgentCommand(id="c1", command_id="cmd-1", user_id="u1", type="submit_input")
    _commit(session, command)
    assert command.payload_json == "{}"
    assert command.result_json is None
    assert command.novel_id is None
    assert command.thread_key is None
    assert command.session_id is None

    pending = AgentMigrationPending(
        id="mp1", user_id="u1", source_type="jsonl"
    )
    _commit(session, pending)
    assert pending.state == "pending"
    assert pending.attempts == 0
    assert pending.novel_id is None
    assert pending.source_path == ""

    artifact = AgentArtifact(id="af1", session_id="s1", kind="plan_snapshot", status="adopted")
    _commit(session, artifact)
    assert artifact.payload_json == "{}"
    assert artifact.adopted_at is None
    assert artifact.origin == "runtime"
    assert artifact.run_id is None
    assert artifact.message_id is None


def test_artifact_status_is_required(session):
    _assert_integrity_error(session, AgentArtifact(id="af1", session_id="s1", kind="x"))


def test_session_tombstone_query_still_finds_row(session):
    _commit(session, AgentSession(id="s1", user_id="u1", novel_id="n1", thread_key="t1"))
    s1 = session.get(AgentSession, "s1")
    s1.cleared_at = datetime.now()
    session.commit()
    rows = session.scalars(select(AgentSession).where(AgentSession.cleared_at.is_not(None))).all()
    assert [row.id for row in rows] == ["s1"]
