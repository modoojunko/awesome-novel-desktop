"""Agent Harness v2 运行时 SQLite 表模型（c-agent-runtime-sqlite 1.1）。

只声明新 `agent_*` 表与约束，不包含 repository / worker / 路由实现；退役旧
`assistant_sessions` / `assistant_messages` 已隔离在
`models/assistant.py` 的 `LegacyAssistantBase`（不再进新版本 `Base.metadata`
或 `create_all` 目标），只供只读专用 importer 读取旧源使用。

字段与约束依据 `openspec/changes/c-agent-runtime-sqlite/design.md` §1
与 `docs/arc/06-agent-harness-v2-design.md` §5。

时间列统一用 SQLite `DateTime` + `server_default=func.now()`；JSON 列存 Text。
表间关系（session/run/message 等）沿用本仓模型惯例使用 id 列 + 显式索引，
由 repository 在事务内做归属校验，不建 DB 级 FK 以避免清空归档/删除书籍时的
清理顺序耦合。
"""

import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from db import Base


def _uuid() -> str:
    return str(uuid.uuid4())


# ─── 线程／会话／消息 ───────────────────────────────────────────────


class AgentThread(Base):
    """长期线程容器：`(user_id, novel_id, thread_key)` → 当前会话指针、队列摘要。"""

    __tablename__ = "agent_threads"
    __table_args__ = (
        Index("ix_agent_threads_novel", "novel_id"),
    )

    user_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    novel_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    thread_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    current_session_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    model_override: Mapped[str | None] = mapped_column(String(200), nullable=True)
    thinking_override: Mapped[str | None] = mapped_column(Text, nullable=True)
    queue_state: Mapped[str] = mapped_column(
        String(24), nullable=False, default="queued", server_default="queued"
    )
    queue_reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    queue_updated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now(), onupdate=func.now()
    )


class AgentSession(Base):
    """线程内的一次会话；清空归档会话后保留 `cleared_at` 墓碑，内容删除。"""

    __tablename__ = "agent_sessions"
    __table_args__ = (
        Index("ix_agent_sessions_thread", "user_id", "novel_id", "thread_key"),
        Index("ix_agent_sessions_novel", "novel_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(String(64), nullable=False)
    novel_id: Mapped[str] = mapped_column(String(36), nullable=False)
    thread_key: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    page_cursor: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now()
    )
    archived_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    cleared_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class AgentMessage(Base):
    __tablename__ = "agent_messages"
    __table_args__ = (
        UniqueConstraint("session_id", "seq", name="uq_agent_messages_session_seq"),
        Index("ix_agent_messages_run", "run_id"),
        Index("ix_agent_messages_attempt", "attempt_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    session_id: Mapped[str] = mapped_column(String(36), nullable=False)
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    content: Mapped[str] = mapped_column(Text, nullable=False, default="")
    payload_json: Mapped[str] = mapped_column(
        Text, nullable=False, default="{}", server_default="{}"
    )
    status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="done", server_default="done"
    )
    run_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    attempt_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    tool_call_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now(), onupdate=func.now()
    )


class AgentAttempt(Base):
    """模型输出前缀检查点（非逐 token 事件）。"""

    __tablename__ = "agent_attempts"
    __table_args__ = (
        Index("ix_agent_attempts_session", "session_id"),
        Index("ix_agent_attempts_run", "run_id"),
        Index("ix_agent_attempts_message", "message_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    session_id: Mapped[str] = mapped_column(String(36), nullable=False)
    run_id: Mapped[str] = mapped_column(String(36), nullable=False)
    message_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="streaming", server_default="streaming"
    )
    content: Mapped[str] = mapped_column(Text, nullable=False, default="")
    tokens_in: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    tokens_out: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    started_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now(), onupdate=func.now()
    )


# ─── 事件与跨线程 scope 事件 ────────────────────────────────────────


class AgentEvent(Base):
    """会话内单调事件；物理 id 仅主键，客户端游标是 `(session_id, session_seq)`。"""

    __tablename__ = "agent_events"
    __table_args__ = (
        UniqueConstraint("session_id", "session_seq", name="uq_agent_events_session_seq"),
        Index("ix_agent_events_run", "run_id"),
        Index("ix_agent_events_type", "type"),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[str] = mapped_column(String(36), nullable=False)
    session_seq: Mapped[int] = mapped_column(Integer, nullable=False)
    run_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    type: Mapped[str] = mapped_column(String(64), nullable=False)
    payload_json: Mapped[str] = mapped_column(
        Text, nullable=False, default="{}", server_default="{}"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now()
    )


class AgentScopeEvent(Base):
    """user/book/thread 级跨会话状态事件；游标 `(scope_type, scope_id, scope_seq)`。"""

    __tablename__ = "agent_scope_events"
    __table_args__ = (
        UniqueConstraint(
            "scope_type", "scope_id", "scope_seq",
            name="uq_agent_scope_events_scope_seq",
        ),
        CheckConstraint(
            "scope_type IN ('user', 'book', 'thread')",
            name="ck_agent_scope_events_scope_type",
        ),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    scope_type: Mapped[str] = mapped_column(String(16), nullable=False)
    scope_id: Mapped[str] = mapped_column(String(128), nullable=False)
    scope_seq: Mapped[int] = mapped_column(Integer, nullable=False)
    type: Mapped[str] = mapped_column(String(64), nullable=False)
    payload_json: Mapped[str] = mapped_column(
        Text, nullable=False, default="{}", server_default="{}"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now()
    )


# ─── 队列／命令／run ────────────────────────────────────────────────


class AgentInbox(Base):
    """持久化线程 inbox 队列项；`payload_json` 是提交快照，出队后清除。"""

    __tablename__ = "agent_inbox"
    __table_args__ = (
        UniqueConstraint("request_id", name="uq_agent_inbox_request_id"),
        CheckConstraint(
            "status IN ('queued', 'paused', 'held_after_restart', "
            "'held_after_logout', 'consumed', 'removed')",
            name="ck_agent_inbox_status",
        ),
        Index(
            "ix_agent_inbox_thread_queue",
            "user_id", "novel_id", "thread_key", "status", "position",
        ),
        Index("ix_agent_inbox_session", "session_id"),
        Index("ix_agent_inbox_run", "run_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(String(64), nullable=False)
    novel_id: Mapped[str] = mapped_column(String(36), nullable=False)
    thread_key: Mapped[str] = mapped_column(String(64), nullable=False)
    session_id: Mapped[str] = mapped_column(String(36), nullable=False)
    request_id: Mapped[str] = mapped_column(String(64), nullable=False)
    payload_json: Mapped[str] = mapped_column(
        Text, nullable=False, default="{}", server_default="{}"
    )
    status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="queued", server_default="queued"
    )
    status_reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    run_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    maintenance_generation: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now(), onupdate=func.now()
    )
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class AgentCommand(Base):
    """幂等命令结果；同一 `command_id` 重放返回原结果，不同载荷拒绝。"""

    __tablename__ = "agent_commands"
    __table_args__ = (
        UniqueConstraint("command_id", name="uq_agent_commands_command_id"),
        Index("ix_agent_commands_user", "user_id"),
        Index(
            "ix_agent_commands_scope",
            "user_id", "novel_id", "thread_key", "session_id",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    command_id: Mapped[str] = mapped_column(String(64), nullable=False)
    user_id: Mapped[str] = mapped_column(String(64), nullable=False)
    novel_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    thread_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    session_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    type: Mapped[str] = mapped_column(String(64), nullable=False)
    payload_json: Mapped[str] = mapped_column(
        Text, nullable=False, default="{}", server_default="{}"
    )
    result_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now()
    )


class AgentRun(Base):
    """持久化 run；活跃态 `running/waiting_approval/cancelling` 线程级部分唯一。"""

    __tablename__ = "agent_runs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('running', 'waiting_approval', 'cancelling', "
            "'completed', 'cancelled', 'failed', 'interrupted', 'budget_exhausted')",
            name="ck_agent_runs_status",
        ),
        Index(
            "uq_agent_runs_active_thread",
            "user_id", "novel_id", "thread_key",
            unique=True,
            sqlite_where=text(
                "status IN ('running', 'waiting_approval', 'cancelling')"
            ),
        ),
        Index("ix_agent_runs_user_status", "user_id", "status"),
        Index("ix_agent_runs_novel_status", "novel_id", "status"),
        Index("ix_agent_runs_session", "session_id"),
        Index("ix_agent_runs_inbox", "inbox_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(String(64), nullable=False)
    novel_id: Mapped[str] = mapped_column(String(36), nullable=False)
    thread_key: Mapped[str] = mapped_column(String(64), nullable=False)
    session_id: Mapped[str] = mapped_column(String(36), nullable=False)
    inbox_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="running", server_default="running"
    )
    status_reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    lease_owner: Mapped[str | None] = mapped_column(String(128), nullable=True)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    policy_snapshot_json: Mapped[str] = mapped_column(
        Text, nullable=False, default="{}", server_default="{}"
    )
    model_snapshot_json: Mapped[str] = mapped_column(
        Text, nullable=False, default="{}", server_default="{}"
    )
    maintenance_generation: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    cancel_requested: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0"
    )
    started_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now()
    )
    ended_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)


# ─── 请求与上下文来源 ───────────────────────────────────────────────


class AgentRequest(Base):
    __tablename__ = "agent_requests"
    __table_args__ = (
        Index("ix_agent_requests_session", "session_id"),
        Index("ix_agent_requests_run", "run_id"),
        Index("ix_agent_requests_attempt", "attempt_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    session_id: Mapped[str] = mapped_column(String(36), nullable=False)
    run_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    attempt_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    provider: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    model: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    context_window: Mapped[int | None] = mapped_column(Integer, nullable=True)
    max_output: Mapped[int | None] = mapped_column(Integer, nullable=True)
    thinking_json: Mapped[str] = mapped_column(
        Text, nullable=False, default="{}", server_default="{}"
    )
    tool_manifest_hash: Mapped[str | None] = mapped_column(String(128), nullable=True)
    system_prompt_hash: Mapped[str | None] = mapped_column(String(128), nullable=True)
    prompt_pack_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    persona_hash: Mapped[str | None] = mapped_column(String(128), nullable=True)
    usage_json: Mapped[str] = mapped_column(
        Text, nullable=False, default="{}", server_default="{}"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now()
    )


class AgentContextSource(Base):
    """动态上下文来源；可重建用 `content_ref_json`，瞬时注入用加密渲染快照。"""

    __tablename__ = "agent_context_sources"
    __table_args__ = (
        Index("ix_agent_context_sources_request", "request_id"),
        Index("ix_agent_context_sources_session", "session_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    request_id: Mapped[str] = mapped_column(String(36), nullable=False)
    session_id: Mapped[str] = mapped_column(String(36), nullable=False)
    source: Mapped[str] = mapped_column(String(64), nullable=False)
    revision: Mapped[str | None] = mapped_column(String(64), nullable=True)
    text_hash: Mapped[str | None] = mapped_column(String(128), nullable=True)
    content_ref_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    rendered_text_encrypted: Mapped[bytes | None] = mapped_column(
        LargeBinary, nullable=True
    )
    rendered_text_bytes: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now()
    )


# ─── 审批／产物／写 effect ──────────────────────────────────────────


class AgentApproval(Base):
    """审批卡；runtime 必须绑定 run，legacy 历史回执可无 run 但归属字段必填。"""

    __tablename__ = "agent_approvals"
    __table_args__ = (
        CheckConstraint(
            "origin IN ('runtime', 'legacy_import')",
            name="ck_agent_approvals_origin",
        ),
        CheckConstraint(
            "origin = 'legacy_import' OR run_id IS NOT NULL",
            name="ck_agent_approvals_origin_run_id",
        ),
        CheckConstraint(
            "status IN ('pending', 'approved', 'denied', 'expired', "
            "'cancelled', 'superseded')",
            name="ck_agent_approvals_status",
        ),
        Index("ix_agent_approvals_user_novel_status", "user_id", "novel_id", "status"),
        Index("ix_agent_approvals_thread", "user_id", "novel_id", "thread_key"),
        Index("ix_agent_approvals_session", "session_id"),
        Index("ix_agent_approvals_message", "message_id"),
        Index("ix_agent_approvals_run", "run_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(String(64), nullable=False)
    novel_id: Mapped[str] = mapped_column(String(36), nullable=False)
    thread_key: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    session_id: Mapped[str] = mapped_column(String(36), nullable=False)
    message_id: Mapped[str] = mapped_column(String(36), nullable=False)
    run_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    tool_call_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    tool_name: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    args_hash: Mapped[str | None] = mapped_column(String(128), nullable=True)
    args_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    preview_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    preview_hash: Mapped[str | None] = mapped_column(String(128), nullable=True)
    human_only: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0"
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="pending", server_default="pending"
    )
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now()
    )
    decided_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    decided_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    target_versions_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    tool_policy_hash: Mapped[str | None] = mapped_column(String(128), nullable=True)
    binding_hash: Mapped[str | None] = mapped_column(String(128), nullable=True)
    supersedes_approval_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    superseded_by_approval_id: Mapped[str | None] = mapped_column(
        String(36), nullable=True
    )
    superseded_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    origin: Mapped[str] = mapped_column(
        String(16), nullable=False, default="runtime", server_default="runtime"
    )
    legacy_status: Mapped[str | None] = mapped_column(String(32), nullable=True)


class AgentArtifact(Base):
    """产物卡；旧卡迁移的只读历史也落此处。"""

    __tablename__ = "agent_artifacts"
    __table_args__ = (
        Index("ix_agent_artifacts_session", "session_id"),
        Index("ix_agent_artifacts_run", "run_id"),
        Index("ix_agent_artifacts_message", "message_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    session_id: Mapped[str] = mapped_column(String(36), nullable=False)
    run_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    message_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    kind: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    payload_json: Mapped[str] = mapped_column(
        Text, nullable=False, default="{}", server_default="{}"
    )
    target_key: Mapped[str | None] = mapped_column(String(128), nullable=True)
    target_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    adopted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now()
    )
    origin: Mapped[str] = mapped_column(
        String(16), nullable=False, default="runtime", server_default="runtime"
    )


class AgentWriteEffect(Base):
    """业务写前后值/版本/回执，版本保护的撤销唯一数据源。"""

    __tablename__ = "agent_write_effects"
    __table_args__ = (
        Index("ix_agent_write_effects_run", "run_id"),
        Index("ix_agent_write_effects_receipt", "receipt_message_id"),
        Index(
            "ix_agent_write_effects_entity",
            "entity_type", "entity_id", "field_path",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    run_id: Mapped[str] = mapped_column(String(36), nullable=False)
    tool_call_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    entity_type: Mapped[str] = mapped_column(String(64), nullable=False)
    entity_id: Mapped[str] = mapped_column(String(128), nullable=False)
    field_path: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    before_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    after_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    version_before: Mapped[int | None] = mapped_column(Integer, nullable=True)
    version_after: Mapped[int | None] = mapped_column(Integer, nullable=True)
    undoable: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0"
    )
    receipt_message_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    undone_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now()
    )


# ─── 压缩／授权／维护 fence／迁移 ───────────────────────────────────


class AgentCompaction(Base):
    __tablename__ = "agent_compactions"
    __table_args__ = (
        Index("ix_agent_compactions_session", "session_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    session_id: Mapped[str] = mapped_column(String(36), nullable=False)
    covered_through_seq: Mapped[int] = mapped_column(Integer, nullable=False)
    summary_text: Mapped[str] = mapped_column(Text, nullable=False, default="")
    working_state: Mapped[str | None] = mapped_column(Text, nullable=True)
    model: Mapped[str | None] = mapped_column(String(200), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now()
    )


class AgentBookGrant(Base):
    __tablename__ = "agent_book_grants"

    user_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    novel_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    tier: Mapped[str] = mapped_column(
        String(24), nullable=False, default="confirm_each", server_default="confirm_each"
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now(), onupdate=func.now()
    )


class AgentMaintenanceFence(Base):
    """维护 fence：同 scope 至多一个 active；generation 单调且不可重复。"""

    __tablename__ = "agent_maintenance_fences"
    __table_args__ = (
        CheckConstraint(
            "scope_type IN ('user', 'book')",
            name="ck_agent_maintenance_fences_scope_type",
        ),
        CheckConstraint(
            "status IN ('active', 'released')",
            name="ck_agent_maintenance_fences_status",
        ),
        UniqueConstraint(
            "scope_type", "scope_id", "generation",
            name="uq_agent_maintenance_fences_scope_generation",
        ),
        Index(
            "uq_agent_maintenance_fences_active_scope",
            "scope_type", "scope_id",
            unique=True,
            sqlite_where=text("status = 'active'"),
        ),
        Index(
            "ix_agent_maintenance_fences_scope",
            "scope_type", "scope_id",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    scope_type: Mapped[str] = mapped_column(String(16), nullable=False)
    scope_id: Mapped[str] = mapped_column(String(64), nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    generation: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="active", server_default="active"
    )
    started_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now()
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    owner: Mapped[str | None] = mapped_column(String(128), nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)


class AgentMigrationPending(Base):
    __tablename__ = "agent_migration_pending"
    __table_args__ = (
        Index("ix_agent_migration_pending_user_state", "user_id", "state"),
        Index("ix_agent_migration_pending_fingerprint", "source_fingerprint"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(String(64), nullable=False)
    novel_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    source_type: Mapped[str] = mapped_column(String(32), nullable=False)
    source_path: Mapped[str] = mapped_column(Text, nullable=False, default="")
    source_fingerprint: Mapped[str | None] = mapped_column(String(128), nullable=True)
    state: Mapped[str] = mapped_column(
        String(24), nullable=False, default="pending", server_default="pending"
    )
    reason: Mapped[str | None] = mapped_column(String(128), nullable=True)
    attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now(), onupdate=func.now()
    )


class AgentMigrationRecord(Base):
    """每次助手迁移尝试一行，不覆盖旧记录；账号级、永久可重读。"""

    __tablename__ = "agent_migration_records"
    __table_args__ = (
        UniqueConstraint(
            "user_id", "attempt_seq", name="uq_agent_migration_records_user_attempt"
        ),
        CheckConstraint(
            "status IN ('in_progress', 'succeeded', 'no_legacy_data', "
            "'partial_failed', 'failed', 'pending_books')",
            name="ck_agent_migration_records_status",
        ),
        Index("ix_agent_migration_records_user", "user_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(String(64), nullable=False)
    attempt_seq: Mapped[int] = mapped_column(Integer, nullable=False)
    started_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now()
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="in_progress", server_default="in_progress"
    )
    conversation_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    memory_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    decision_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    profile_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    unfinished_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    unfinished_json: Mapped[str] = mapped_column(
        Text, nullable=False, default="[]", server_default="[]"
    )
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    retry_of_record_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    legacy_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    target_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    source_retained: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0"
    )


# ─── 记忆交互／账号状态／备份映射 ────────────────────────────────────


class AgentInteraction(Base):
    """统一记忆确认/敏感画像提案；六态，pending 不绑定 run 授权。"""

    __tablename__ = "agent_interactions"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('writing_rule_confirm', 'profile_proposal')",
            name="ck_agent_interactions_kind",
        ),
        CheckConstraint(
            "status IN ('pending', 'approved', 'denied', 'expired', "
            "'superseded', 'withdrawn')",
            name="ck_agent_interactions_status",
        ),
        Index("ix_agent_interactions_user_status", "user_id", "status"),
        Index("ix_agent_interactions_novel", "novel_id"),
        Index("ix_agent_interactions_session", "session_id"),
        Index("ix_agent_interactions_target", "target_key"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(String(64), nullable=False)
    novel_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    session_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    payload_json: Mapped[str] = mapped_column(
        Text, nullable=False, default="{}", server_default="{}"
    )
    source_message_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    source_run_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    consent_kind: Mapped[str | None] = mapped_column(String(32), nullable=True)
    consent_message_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    target_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="pending", server_default="pending"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now(), onupdate=func.now()
    )
    decided_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    decided_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    superseded_by_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    revision: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default="1"
    )


class AgentQuestion(Base):
    """ask_user_question 的待回答/已回答记录（一次工具调用 = 一批问题）。"""

    __tablename__ = "agent_questions"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'answered', 'skipped', 'cancelled')",
            name="ck_agent_questions_status",
        ),
        Index("ix_agent_questions_session_status", "session_id", "status"),
        Index("ix_agent_questions_run", "run_id"),
        Index("ix_agent_questions_user", "user_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(String(64), nullable=False)
    novel_id: Mapped[str] = mapped_column(String(36), nullable=False)
    thread_key: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    session_id: Mapped[str] = mapped_column(String(36), nullable=False)
    run_id: Mapped[str] = mapped_column(String(36), nullable=False)
    tool_call_id: Mapped[str] = mapped_column(String(128), nullable=False)
    message_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="pending", server_default="pending"
    )
    revision: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default="1"
    )
    questions_json: Mapped[str] = mapped_column(
        Text, nullable=False, default="[]", server_default="[]"
    )
    answers_json: Mapped[str] = mapped_column(
        Text, nullable=False, default="[]", server_default="[]"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now(), onupdate=func.now()
    )
    answered_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    answered_by: Mapped[str | None] = mapped_column(String(64), nullable=True)


class AgentAccountState(Base):
    """本地后端持久 deleted 信号与清理状态（无对话内容）。"""

    __tablename__ = "agent_account_states"
    __table_args__ = (
        CheckConstraint(
            "cleanup_status IS NULL OR cleanup_status IN ('pending', 'failed', 'done')",
            name="ck_agent_account_states_cleanup_status",
        ),
    )

    user_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    deleted: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0"
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    cleanup_status: Mapped[str | None] = mapped_column(String(16), nullable=True)
    cleanup_attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    signal_version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now(), onupdate=func.now()
    )


class AgentBackupBinding(Base):
    """备份恢复的幂等/ID 映射；身份是 `(backup_origin_id, kind, source_id)`。"""

    __tablename__ = "agent_backup_bindings"
    __table_args__ = (
        UniqueConstraint(
            "backup_origin_id", "kind", "source_id",
            name="uq_agent_backup_bindings_origin_kind_source",
        ),
        Index("ix_agent_backup_bindings_user", "user_id"),
        Index("ix_agent_backup_bindings_novel", "novel_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    backup_origin_id: Mapped[str] = mapped_column(String(64), nullable=False)
    user_id: Mapped[str] = mapped_column(String(64), nullable=False)
    novel_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    source_id: Mapped[str] = mapped_column(String(128), nullable=False)
    target_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now()
    )
