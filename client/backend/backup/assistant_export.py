"""完整备份 v10 的助手数据导出切面。

只导出**已成历史**的助手数据：线程指针、会话、消息、产物、压缩摘要、
终态审批回执、终态确认交互、书级记忆/决策与账号级作家画像。活动 run、
队列/提交快照（含 ``prose_text``）、内部事件与工具日志、未决审批、pending
交互、迁移记录与账号 deleted 状态**永不**出现在这里。

单书交付不走本模块（见 ``backup/export.dump_book_into``）——完整备份是唯一
携带助手私有数据的入口。
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import select

from assistant.agent_approval_service import list_approvals_for_backup
from assistant.agent_interaction_service import list_terminal_interactions_for_backup
from models.agent_runtime import (
    AgentApproval,
    AgentArtifact,
    AgentCompaction,
    AgentInteraction,
    AgentMessage,
    AgentSession,
    AgentThread,
)
from models.assistant import BookAgentMemory, BookDecision, WriterProfile

ASSISTANT_SECTION_VERSION = 1

# 导出字段白名单（保持稳定来源 id；不含 run/attempt 等运行期引用）。
MESSAGE_FIELDS = (
    "id", "session_id", "seq", "role", "kind", "content", "payload_json",
    "status", "created_at", "updated_at",
)
ARTIFACT_FIELDS = (
    "id", "session_id", "message_id", "kind", "payload_json", "target_key",
    "target_version", "status", "adopted_at", "created_at", "origin",
)
COMPACTION_FIELDS = (
    "id", "session_id", "covered_through_seq", "summary_text", "working_state",
    "model", "created_at",
)
APPROVAL_FIELDS = (
    "id", "user_id", "novel_id", "thread_key", "session_id", "message_id",
    "run_id", "tool_call_id", "tool_name", "args_hash", "args_json",
    "preview_json", "preview_hash", "human_only", "status", "expires_at",
    "created_at", "decided_at", "decided_by", "target_versions_json",
    "tool_policy_hash", "binding_hash", "supersedes_approval_id",
    "superseded_by_approval_id", "superseded_at", "origin", "legacy_status",
)
INTERACTION_FIELDS = (
    "id", "user_id", "novel_id", "session_id", "kind", "payload_json",
    # source_run_id 是运行期引用，不随包导出（不恢复 run）。
    "source_message_id", "consent_kind", "consent_message_id", "target_key",
    "status", "created_at", "updated_at", "decided_at", "decided_by",
    "superseded_by_id", "revision",
)
MEMORY_FIELDS = (
    "id", "content", "kind", "cleared_at", "disabled_at",
    "source_message_id", "source_interaction_id", "consent_kind",
    "created_at", "updated_at",
)
DECISION_FIELDS = ("id", "decision", "reason", "created_at", "disabled_at")


def _json_value(value):
    """datetime → isoformat；其余原样（JSON 列已经是字符串）。"""
    if isinstance(value, datetime):
        return value.isoformat()
    return value


def _row_fields(row, fields) -> dict:
    return {name: _json_value(getattr(row, name)) for name in fields}


def profile_has_content(row: WriterProfile | None) -> bool:
    """本机/备份画像是否真的“已有画像”。

    ``GET /assistant/profile`` 会顺手建一行空画像；仅凭行存在会把空自动行
    误当已有画像，从而挡住备份恢复。有内容、暂停或清空水位才算有画像。
    """
    if row is None:
        return False
    if row.paused or row.cleared_at is not None:
        return True
    try:
        import json

        data = json.loads(row.sections_json or "{}")
    except (TypeError, ValueError):
        return bool((row.sections_json or "").strip())
    if not isinstance(data, dict):
        return bool(data)
    return any(bool(v) for v in data.values())


def serialize_writer_profile(row: WriterProfile) -> dict:
    return {
        "user_id": row.user_id,
        "sections_json": row.sections_json,
        "paused": bool(row.paused),
        "cleared_at": _json_value(row.cleared_at),
        "updated_at": row.updated_at,
    }


async def export_book_assistant(db, *, user_id: str, novel_id: str) -> dict:
    """导出单本书的助手历史切面（不含账号级画像）。

    返回 section（含 ``present``）；无任何助手记录时各数组为空、present=False。
    使用调用方的 async session（与整次导出同一事务/连接）。
    """
    sessions = (
        await db.scalars(
            select(AgentSession)
            .where(
                AgentSession.user_id == user_id,
                AgentSession.novel_id == novel_id,
                AgentSession.cleared_at.is_(None),
            )
            .order_by(AgentSession.created_at, AgentSession.id)
        )
    ).all()
    session_ids = {s.id for s in sessions}

    threads = (
        await db.scalars(
            select(AgentThread)
            .where(AgentThread.user_id == user_id, AgentThread.novel_id == novel_id)
            .order_by(AgentThread.thread_key)
        )
    ).all()

    messages: list[AgentMessage] = []
    artifacts: list[AgentArtifact] = []
    compactions: list[AgentCompaction] = []
    if session_ids:
        # streaming 消息是活动 run 的半成品——不导出半事务数据。
        messages = list(
            (
                await db.scalars(
                    select(AgentMessage)
                    .where(
                        AgentMessage.session_id.in_(session_ids),
                        AgentMessage.status != "streaming",
                    )
                    .order_by(AgentMessage.session_id, AgentMessage.seq, AgentMessage.id)
                )
            ).all()
        )
        artifacts = list(
            (
                await db.scalars(
                    select(AgentArtifact)
                    .where(AgentArtifact.session_id.in_(session_ids))
                    .order_by(AgentArtifact.created_at, AgentArtifact.id)
                )
            ).all()
        )
        compactions = list(
            (
                await db.scalars(
                    select(AgentCompaction)
                    .where(AgentCompaction.session_id.in_(session_ids))
                    .order_by(AgentCompaction.created_at, AgentCompaction.id)
                )
            ).all()
        )

    approvals: list[AgentApproval] = await list_approvals_for_backup(
        db, user_id=user_id, novel_id=novel_id
    )
    interactions: list[AgentInteraction] = await list_terminal_interactions_for_backup(
        db, user_id=user_id, novel_id=novel_id
    )
    # 账号级画像提案若由某本书的会话发起，跟随该书导出（恢复时可重绑 session）。
    account_level = await list_terminal_interactions_for_backup(
        db, user_id=user_id, novel_id=None
    )
    seen = {i.id for i in interactions}
    for row in account_level:
        if row.id not in seen and row.session_id and row.session_id in session_ids:
            interactions.append(row)
            seen.add(row.id)
    interactions.sort(key=lambda r: (r.created_at or datetime.min, r.id))

    memories = (
        await db.scalars(
            select(BookAgentMemory)
            .where(BookAgentMemory.novel_id == novel_id)
            .order_by(BookAgentMemory.created_at, BookAgentMemory.id)
        )
    ).all()
    decisions = (
        await db.scalars(
            select(BookDecision)
            .where(BookDecision.novel_id == novel_id)
            .order_by(BookDecision.created_at, BookDecision.id)
        )
    ).all()

    return {
        "version": ASSISTANT_SECTION_VERSION,
        "source_novel_id": novel_id,
        "agent_threads": [
            {
                "thread_key": t.thread_key,
                "current_session_source_id": (
                    t.current_session_id
                    if t.current_session_id and t.current_session_id in session_ids
                    else None
                ),
                "model_override": t.model_override,
                "thinking_override": t.thinking_override,
            }
            for t in threads
        ],
        "agent_sessions": [
            {
                "id": s.id,
                "thread_key": s.thread_key,
                "page_cursor": s.page_cursor,
                "created_at": _json_value(s.created_at),
                "archived_at": _json_value(s.archived_at),
            }
            for s in sessions
        ],
        "agent_messages": [_row_fields(m, MESSAGE_FIELDS) for m in messages],
        "agent_artifacts": [_row_fields(a, ARTIFACT_FIELDS) for a in artifacts],
        "agent_compactions": [_row_fields(c, COMPACTION_FIELDS) for c in compactions],
        "agent_approvals": [_row_fields(a, APPROVAL_FIELDS) for a in approvals],
        "agent_interactions": [_row_fields(i, INTERACTION_FIELDS) for i in interactions],
        "book_agent_memory": [_row_fields(m, MEMORY_FIELDS) for m in memories],
        "book_decisions": [_row_fields(d, DECISION_FIELDS) for d in decisions],
        "present": bool(
            threads or sessions or messages or artifacts or compactions
            or approvals or interactions or memories or decisions
        ),
    }


async def export_account_assistant(
    db, *, user_id: str, book_ids: list[str] | None = None
) -> dict:
    """导出账号级助手配置：作家画像 + 无所属书会话的终态确认交互。

    画像事件（writer_profile_events）是内部行为事件源，不随包（摘要/内容与
    暂停/清空状态由 writer_profiles 行承载）。``book_ids`` 给出本次导出的
    书集合时，只排除这些书的会话所绑定的账号级交互（其余账号级交互仍在配置
    包中，不被遗漏）。
    """
    profile_row = await db.get(WriterProfile, user_id)
    profile = (
        serialize_writer_profile(profile_row)
        if profile_has_content(profile_row)
        else None
    )

    session_filter = [
        AgentSession.user_id == user_id,
        AgentSession.cleared_at.is_(None),
    ]
    if book_ids is not None:
        session_filter.append(AgentSession.novel_id.in_(list(book_ids)))
    all_live_sessions = set(
        (await db.scalars(select(AgentSession.id).where(*session_filter))).all()
    )
    account_interactions = await list_terminal_interactions_for_backup(
        db, user_id=user_id, novel_id=None
    )
    # 已随某本书导出的会话交互不在此重复；只留独立账号级（无会话/会话不在导出集合）。
    config_interactions = [
        row
        for row in account_interactions
        if not row.session_id or row.session_id not in all_live_sessions
    ]
    return {
        "writer_profile": profile,
        "interactions": [
            _row_fields(i, INTERACTION_FIELDS) for i in config_interactions
        ],
        "present": bool(profile is not None or config_interactions),
    }


async def has_account_assistant(db, *, user_id: str) -> bool:
    """是否有账号级助手数据（用于 manifest 的 has_assistant_records）。"""
    profile_row = await db.get(WriterProfile, user_id)
    if profile_has_content(profile_row):
        return True
    account_interactions = await list_terminal_interactions_for_backup(
        db, user_id=user_id, novel_id=None
    )
    return bool(account_interactions)
