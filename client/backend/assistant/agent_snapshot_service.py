"""c-agent-runtime-sqlite 1.8：只读的线程 snapshot / 书级 overview。

职责边界：

- 只读聚合 repository 与 1.5~1.9 既有服务（队列、审批、交互、账号、fence）的查询；
  不写任何表、不 ``commit``。
- 线程 snapshot 在同一读事务内返回：显式 current_session、线程 state、队列摘要与
  四态 inbox 项、消息分页、artifact/卡片、活跃 run、待审批、待确认交互、书级 grants、
  账号/画像状态、最后 session 事件游标、context 容量槽位与 user/book/thread scope
  版本；可选地校验客户端带来的 session/scope 游标，落后/不连续 → ``snapshot_required``。
- 书级 overview 返回同书全部线程的 current_session / queue_state / queue_reason /
  活跃 run / 队列与 pending 摘要，以及书级 pending 交互/审批与 scope 版本，供跨线程
  多窗口收敛。

事务契约：

- 服务在干净的 ``AsyncSession`` 上显式 ``BEGIN`` 一条 SQLite 读事务，结束时 ``rollback``；
  所有查询共享同一事务快照（测试里用 context_provider 钩子写另一连接验证）。
- 如果传入的 session 已经处于事务中，则复用调用方事务且不结束它（调用方负责一致性）。
  路由层应为 snapshot/overview 使用未开启事务的新 session（或自行持有读事务）。

隐私：

- inbox ``payload_json`` 里的 ``prose_text``（及旧别名 ``prose``）永不进入 snapshot；
  只给出 ``has_prose_text`` 标记，正文仍只在提交时的内存快照/受控 owner 读取通道。
- 事件/脚本不写入正文；本模块也没有任何写语句。

未实现/后续依赖：

- 上下文容量：``context_provider`` 为可注入回调（上下文压缩 change 将接入）；未注入
  或回调返回 None 时字段为 None，**不伪造数字**。
- HTTP 路由/SSE、前端 store 不在本模块；由 c-agent-client-sync 接入。
- ``book.memory_changed`` 等记忆 scope 事件由 c-agent-kb-memory 实现对应写路径。
"""

from __future__ import annotations

import inspect
import json
import logging
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from assistant import agent_account_service as account_service
from assistant import agent_approval_service as approval_service
from assistant import agent_artifact_service as artifact_service
from assistant import agent_context_source_service as context_source_service
from assistant import agent_interaction_service as interaction_service
from assistant import agent_question_service as question_service
from assistant import agent_repository as repo
from assistant import agent_scope_service as scope_service
from models.agent_runtime import (
    AgentApproval,
    AgentArtifact,
    AgentInbox,
    AgentInteraction,
    AgentRun,
    AgentScopeEvent,
    AgentSession,
)
from models.assistant import WriterProfile

SCOPE_TYPES = ("user", "book", "thread")

#: snapshot_required 原因（客户端可据此决定是否重取完整 snapshot/overview）。
REASON_SESSION_CLEARED = "session_cleared"
REASON_SESSION_UNAVAILABLE = "session_unavailable"
REASON_SESSION_CURSOR_STALE = "session_cursor_stale"
REASON_SCOPE_CURSOR_STALE = "scope_cursor_stale"
REASON_THREAD_CURSOR_STALE = "thread_cursor_stale"

_PROSE_KEYS = frozenset({"prose_text", "prose"})
_DEFAULT_MESSAGE_LIMIT = 50
_DEFAULT_ARTIFACT_LIMIT = 100
_DEFAULT_APPROVAL_LIMIT = 200
_DEFAULT_INTERACTION_LIMIT = 200
_DEFAULT_HISTORY_LIMIT = 30

#: context_provider 的推荐形态（同步或 async 均可）：接收关键字参数
#: db/user_id/novel_id/thread_key/session_id，返回上下文容量视图或 None。
ContextCapacityProvider = Callable[..., Any]


class SnapshotServiceError(repo.AgentRepositoryError):
    """snapshot/overview 基础异常。"""


class SnapshotValidationError(SnapshotServiceError, ValueError):
    """调用参数不合法。"""


class SnapshotNotVisibleError(repo.AgentNotFoundError):
    """目标不存在或不属于当前用户/书/线程（不泄漏跨用户/跨书存在性）。"""


@dataclass(frozen=True)
class SnapshotResult:
    snapshot: dict[str, Any] | None
    snapshot_required: bool = False
    reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "snapshot": self.snapshot,
            "snapshot_required": self.snapshot_required,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class OverviewResult:
    overview: dict[str, Any] | None
    snapshot_required: bool = False
    reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "overview": self.overview,
            "snapshot_required": self.snapshot_required,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class ThreadHistoryPage:
    """线程历史会话的 offset 分页结果（只读）。

    ``next_offset`` 仅在 ``has_more`` 时有值；为 None 表示已到末页。
    """

    sessions: list[dict[str, Any]]
    limit: int
    offset: int
    has_more: bool
    next_offset: int | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "sessions": self.sessions,
            "page": {
                "limit": self.limit,
                "offset": self.offset,
                "has_more": self.has_more,
                "next_offset": self.next_offset,
            },
        }


# ── 只读事务 / 参数校验 ─────────────────────────────────────────────


@asynccontextmanager
async def snapshot_read_transaction(db: AsyncSession) -> AsyncIterator[bool]:
    """在干净的 AsyncSession 上开显式 SQLite 读事务并在结束时回滚。

    产出 ``owned=True`` 表示本函数开启了事务并会在退出时 rollback；若调用方
    已开启事务则原样复用、不做提交/回滚。
    """
    if db.in_transaction():
        yield False
        return
    # pysqlite 默认只为 DML 发 BEGIN；先显式 BEGIN 再读才能固定同一 WAL 快照。
    await db.execute(text("BEGIN"))
    try:
        yield True
    finally:
        await db.rollback()


def _check_str(name: str, value: Any, *, max_len: int) -> str:
    if not isinstance(value, str) or not value:
        raise SnapshotValidationError(f"{name} 必填")
    if len(value) > max_len:
        raise SnapshotValidationError(f"{name} 超过 {max_len} 字符")
    return value


def _check_optional_id(name: str, value: Any, *, max_len: int) -> str | None:
    if value is None:
        return None
    return _check_str(name, value, max_len=max_len)


def _check_limit(name: str, value: Any, *, default: int) -> int:
    if value is None:
        return default
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise SnapshotValidationError(f"{name} 必须是正整数")
    return min(value, repo.MAX_PAGE_LIMIT)


def _check_optional_seq(name: str, value: Any) -> int | None:
    if value is None:
        return None
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise SnapshotValidationError(f"{name} 必须是非负整数")
    return value


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _maybe_json(value: str | None, default: Any = None) -> Any:
    if value is None or value == "":
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return value


def _parse_json_object(value: str | None) -> tuple[dict[str, Any], bool]:
    if not value:
        return {}, True
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        return {}, False
    return (parsed, True) if isinstance(parsed, dict) else ({}, False)


def _thinking_value(value: str | None) -> Any:
    if value is None:
        return None
    return _maybe_json(value, value)


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


async def _require_book(db: AsyncSession, *, user_id: str, novel_id: str) -> None:
    """按 novels 归属校验 user/book；不可见时抛统一错误。"""
    try:
        await scope_service.require_owned_book(
            db, user_id=user_id, novel_id=novel_id
        )
    except scope_service.ScopeTargetNotVisibleError as exc:
        raise SnapshotNotVisibleError(str(exc)) from exc


# ── 序列化 ──────────────────────────────────────────────────────────


def _sanitize_inbox_payload(payload_json: str | None) -> tuple[dict[str, Any], bool]:
    """复制提交快照，递归剔除尘正文；返回 (安全载荷, 是否发现正文标记)。"""
    parsed, ok = _parse_json_object(payload_json)
    if not ok:
        return {}, False
    found = False

    def clean(value: Any) -> Any:
        nonlocal found
        if isinstance(value, dict):
            result: dict[str, Any] = {}
            for key, item in value.items():
                if key in _PROSE_KEYS:
                    found = True
                    continue
                result[key] = clean(item)
            return result
        if isinstance(value, list):
            return [clean(item) for item in value]
        return value

    return clean(parsed), found


def _inbox_item_to_dict(item: AgentInbox) -> dict[str, Any]:
    payload, has_prose = _sanitize_inbox_payload(item.payload_json)
    return {
        "id": item.id,
        "session_id": item.session_id,
        "request_id": item.request_id,
        "position": item.position,
        "status": item.status,
        "status_reason": item.status_reason,
        "run_id": item.run_id,
        "maintenance_generation": int(item.maintenance_generation or 0),
        "created_at": _iso(item.created_at),
        "updated_at": _iso(item.updated_at),
        "payload": payload,
        "has_prose_text": has_prose,
    }


def _queue_summary_dict(summary: repo.QueueSummary) -> dict[str, Any]:
    return {
        "queue_state": summary.queue_state,
        "queue_reason": summary.queue_reason,
        "pending_count": summary.pending_count,
        "counts": {
            "queued": summary.queued_count,
            "paused": summary.paused_count,
            "held_after_restart": summary.held_after_restart_count,
            "held_after_logout": summary.held_after_logout_count,
        },
        "active_run_id": summary.active_run_id,
        "next_position": summary.next_position,
    }


def _message_to_dict(message: Any) -> dict[str, Any]:
    return {
        "id": message.id,
        "seq": message.seq,
        "role": message.role,
        "kind": message.kind,
        "content": message.content,
        "payload": _maybe_json(message.payload_json, {}),
        "status": message.status,
        "run_id": message.run_id,
        "attempt_id": message.attempt_id,
        "tool_call_id": message.tool_call_id,
        "created_at": _iso(message.created_at),
        "updated_at": _iso(message.updated_at),
    }


def _artifact_to_dict(
    artifact: AgentArtifact,
    *,
    stale: bool = False,
    adoptable: bool = False,
) -> dict[str, Any]:
    """artifact 行 + 服务端计算的 stale/adoptable（不改持久 status）。"""
    return {
        "id": artifact.id,
        "session_id": artifact.session_id,
        "run_id": artifact.run_id,
        "message_id": artifact.message_id,
        "timeline_anchor": {
            "run_id": artifact.run_id,
            "message_id": artifact.message_id,
            "step_id": None,
            "tool_call_id": None,
            "order_key": f"artifact:{artifact.id}",
        },
        "kind": artifact.kind,
        "payload": _maybe_json(artifact.payload_json, {}),
        "target_key": artifact.target_key,
        "target_version": artifact.target_version,
        "status": artifact.status,
        "adopted_at": _iso(artifact.adopted_at),
        "created_at": _iso(artifact.created_at),
        "origin": artifact.origin,
        "stale": bool(stale),
        "adoptable": bool(adoptable),
    }


def _attempt_to_dict(attempt: Any) -> dict[str, Any]:
    return {
        "id": attempt.id,
        "session_id": attempt.session_id,
        "run_id": attempt.run_id,
        "message_id": attempt.message_id,
        "status": attempt.status,
        "content": attempt.content,
        # 重连时用 durable attempt 前缀恢复 unsettled 暂态内容；长度字段便于
        # 客户端校验 offset/是否已 flush 到当前前缀。
        "content_length": len(attempt.content or ""),
        "tokens_in": int(attempt.tokens_in or 0),
        "tokens_out": int(attempt.tokens_out or 0),
        "started_at": _iso(attempt.started_at),
        "updated_at": _iso(attempt.updated_at),
    }


def _run_to_dict(run: AgentRun) -> dict[str, Any]:
    return {
        "id": run.id,
        "user_id": run.user_id,
        "novel_id": run.novel_id,
        "thread_key": run.thread_key,
        "session_id": run.session_id,
        "inbox_id": run.inbox_id,
        "status": run.status,
        "status_reason": run.status_reason,
        "lease_owner": run.lease_owner,
        "lease_until": _iso(run.lease_until),
        "policy_snapshot": _maybe_json(run.policy_snapshot_json, {}),
        "model_snapshot": _maybe_json(run.model_snapshot_json, {}),
        "maintenance_generation": int(run.maintenance_generation or 0),
        "cancel_requested": bool(run.cancel_requested),
        "started_at": _iso(run.started_at),
        "ended_at": _iso(run.ended_at),
        "error": run.error,
    }


async def _run_to_snapshot_dict(
    db: AsyncSession, run: AgentRun, *, user_id: str
) -> dict[str, Any]:
    """run 视图 + c-agent-client-sync 2.3 的稳定 request_id（按 inbox 归属校验）。"""
    view = _run_to_dict(run)
    request_id = None
    if run.inbox_id:
        inbox = await db.get(AgentInbox, run.inbox_id)
        if (
            inbox is not None
            and inbox.user_id == user_id
            and inbox.session_id == run.session_id
        ):
            request_id = inbox.request_id
    view["request_id"] = request_id
    return view


def _approval_to_dict(
    approval: AgentApproval, *, actionable: bool | None = None
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "id": approval.id,
        "user_id": approval.user_id,
        "novel_id": approval.novel_id,
        "thread_key": approval.thread_key,
        "session_id": approval.session_id,
        "message_id": approval.message_id,
        "timeline_anchor": {
            "run_id": approval.run_id,
            "message_id": approval.message_id,
            "step_id": None,
            "tool_call_id": approval.tool_call_id,
            "order_key": f"approval:{approval.id}",
        },
        "run_id": approval.run_id,
        "tool_call_id": approval.tool_call_id,
        "tool_name": approval.tool_name,
        "args": _maybe_json(approval.args_json, {}),
        "preview": _maybe_json(approval.preview_json, {}),
        "args_hash": approval.args_hash,
        "preview_hash": approval.preview_hash,
        "human_only": bool(approval.human_only),
        "status": approval.status,
        "is_pending": approval.status == "pending",
        "origin": approval.origin,
        "legacy_status": approval.legacy_status,
        "expires_at": _iso(approval.expires_at),
        "created_at": _iso(approval.created_at),
        "decided_at": _iso(approval.decided_at),
        "decided_by": approval.decided_by,
        "target_versions": _maybe_json(approval.target_versions_json, {}),
        "tool_policy_hash": approval.tool_policy_hash,
        "binding_hash": approval.binding_hash,
        "supersedes_approval_id": approval.supersedes_approval_id,
        "superseded_by_approval_id": approval.superseded_by_approval_id,
        "superseded_at": _iso(approval.superseded_at),
    }
    if actionable is not None:
        result["actionable"] = bool(actionable)
    return result


def _interaction_to_dict(
    interaction: AgentInteraction, *, actionable: bool | None = None
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "id": interaction.id,
        "user_id": interaction.user_id,
        "novel_id": interaction.novel_id,
        "session_id": interaction.session_id,
        "kind": interaction.kind,
        "payload": _maybe_json(interaction.payload_json, {}),
        "source_message_id": interaction.source_message_id,
        "source_run_id": interaction.source_run_id,
        "timeline_anchor": {
            "run_id": interaction.source_run_id,
            "message_id": interaction.source_message_id,
            "step_id": None,
            "tool_call_id": None,
            "order_key": f"interaction:{interaction.id}",
        },
        "consent_kind": interaction.consent_kind,
        "consent_message_id": interaction.consent_message_id,
        "target_key": interaction.target_key,
        "status": interaction.status,
        "is_pending": interaction.status == "pending",
        "created_at": _iso(interaction.created_at),
        "updated_at": _iso(interaction.updated_at),
        "decided_at": _iso(interaction.decided_at),
        "decided_by": interaction.decided_by,
        "superseded_by_id": interaction.superseded_by_id,
        "revision": int(interaction.revision or 0),
    }
    if actionable is not None:
        result["actionable"] = bool(actionable)
    return result


def _session_summary(
    session: AgentSession, *, current_session_id: str | None
) -> dict[str, Any]:
    return {
        "id": session.id,
        "user_id": session.user_id,
        "novel_id": session.novel_id,
        "thread_key": session.thread_key,
        "page_cursor": session.page_cursor,
        "created_at": _iso(session.created_at),
        "archived_at": _iso(session.archived_at),
        "cleared_at": _iso(session.cleared_at),
        "is_current": session.id == current_session_id,
        # 历史列表/显式打开归档会话时的共用只读标记：非当前会话默认只读。
        "read_only": session.id != current_session_id,
    }


def _grant_view(grant_row: Any) -> dict[str, Any]:
    if grant_row is None:
        return {
            "tier": scope_service.GRANT_TIER_CONFIRM_EACH,
            "raw_tier": None,
            "configured": False,
            "legacy_mapped": False,
            "updated_at": None,
        }
    raw = grant_row.tier
    normalized = scope_service.normalize_grant_tier(raw)
    return {
        "tier": normalized,
        "raw_tier": raw,
        "configured": True,
        "legacy_mapped": normalized != raw,
        "updated_at": _iso(grant_row.updated_at),
    }


def _fence_to_dict(fence: Any) -> dict[str, Any]:
    return {
        "id": fence.id,
        "scope_type": fence.scope_type,
        "scope_id": fence.scope_id,
        "kind": fence.kind,
        "generation": int(fence.generation or 0),
        "status": fence.status,
        "started_at": _iso(fence.started_at),
        "finished_at": _iso(fence.finished_at),
        "owner": fence.owner,
        "note": fence.note,
    }


def _scope_view(
    scope_type: str,
    scope_id: str,
    latest: int,
    *,
    consumed: int | None = None,
) -> dict[str, Any]:
    return {
        "scope_type": scope_type,
        "scope_id": scope_id,
        "version": int(latest),
        "cursor": int(latest),
        "consumed": consumed,
    }


# ── 游标校验 ────────────────────────────────────────────────────────


def _normalize_cursor_value(value: Any) -> tuple[str | None, int]:
    """把 cursor 入参规范成 ``(scope_or_session_id | None, seq)``。"""
    if isinstance(value, bool):
        raise SnapshotValidationError("游标 seq 必须是非负整数")
    if isinstance(value, int):
        if value < 0:
            raise SnapshotValidationError("游标 seq 必须是非负整数")
        return None, value
    if isinstance(value, Mapping):
        scope_id = value.get("scope_id", value.get("session_id"))
        seq = value.get("scope_seq", value.get("session_seq"))
        if seq is None:
            seq = value.get("version", value.get("cursor"))
        if not isinstance(seq, int) or isinstance(seq, bool) or seq < 0:
            raise SnapshotValidationError("游标 seq 必须是非负整数")
        if scope_id is not None and (
            not isinstance(scope_id, str) or not scope_id
        ):
            raise SnapshotValidationError("游标 scope_id 必须是非空字符串")
        return scope_id, seq
    raise SnapshotValidationError("游标必须是整数或带 seq 的对象")


def _normalize_scope_cursors(value: Any) -> dict[str, tuple[str | None, int]]:
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise SnapshotValidationError("known_scope_versions 必须是对象")
    result: dict[str, tuple[str | None, int]] = {}
    for scope_type, raw in value.items():
        if scope_type not in SCOPE_TYPES:
            raise SnapshotValidationError(f"未知 scope_type: {scope_type!r}")
        result[scope_type] = _normalize_cursor_value(raw)
    return result


async def _scope_cursor_stale(
    db: AsyncSession,
    *,
    scope_type: str,
    scope_id: str,
    known: tuple[str | None, int] | None,
    latest: int,
) -> bool:
    if known is None:
        return False
    known_id, seq = known
    if known_id is not None and known_id != scope_id:
        return True
    if seq > latest:
        return True
    if seq == latest:
        return False
    # 读 seq 后面的实际行数：不连续（曾被清掉一段）就不能让客户端静默补齐。
    count = await db.scalar(
        select(func.count())
        .select_from(AgentScopeEvent)
        .where(
            AgentScopeEvent.scope_type == scope_type,
            AgentScopeEvent.scope_id == scope_id,
            AgentScopeEvent.scope_seq > seq,
        )
    )
    return int(count or 0) != latest - seq


async def _session_cursor_stale(
    db: AsyncSession,
    *,
    session: AgentSession | None,
    known: tuple[str | None, int] | None,
    user_id: str,
) -> bool:
    if known is None:
        return False
    known_session_id, seq = known
    if session is None:
        return seq > 0 or known_session_id is not None
    if known_session_id is not None and known_session_id != session.id:
        return True
    # 复用 repository 的稠密游标判定（越界/缺口/已清空都返回 snapshot_required）。
    page = await repo.read_session_events(
        db,
        session.id,
        after_seq=seq,
        limit=1,
        user_id=user_id,
    )
    return page.snapshot_required


# ── 分页与聚合 ──────────────────────────────────────────────────────


async def _message_page(
    db: AsyncSession,
    session: AgentSession,
    *,
    limit: int,
    before_seq: int | None,
    after_seq: int | None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    if before_seq is not None and after_seq is not None:
        raise SnapshotValidationError("before_seq 与 after_seq 只能给一个")
    if after_seq is not None:
        page = await repo.list_messages(
            db,
            session.id,
            after_seq=after_seq,
            limit=limit,
            user_id=session.user_id,
        )
        messages = page.messages
        meta = {
            "mode": "after",
            "limit": limit,
            "has_more": page.has_more,
            "latest_seq": page.latest_seq,
            "next_after_seq": page.next_after_seq,
            "next_before_seq": None,
        }
    else:
        latest = await repo.latest_message_seq(db, session.id)
        before = before_seq if before_seq is not None else latest + 1
        page_before = await repo.list_messages_before(
            db,
            session.id,
            before_seq=before,
            limit=limit,
            user_id=session.user_id,
        )
        messages = page_before.messages
        meta = {
            "mode": "before" if before_seq is not None else "latest",
            "limit": limit,
            "has_more": page_before.has_more,
            "latest_seq": page_before.latest_seq,
            "next_after_seq": messages[-1].seq if messages else (before_seq or latest),
            "next_before_seq": page_before.next_before_seq,
        }
    return [_message_to_dict(row) for row in messages], meta


async def _list_artifacts(
    db: AsyncSession, session: AgentSession, *, limit: int
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    stmt = (
        select(AgentArtifact)
        .where(AgentArtifact.session_id == session.id)
        .order_by(AgentArtifact.created_at.asc(), AgentArtifact.id.asc())
        .limit(limit + 1)
    )
    rows = list((await db.scalars(stmt)).all())
    has_more = len(rows) > limit
    views: list[dict[str, Any]] = []
    for row in rows[:limit]:
        # stale/adoptable 是服务端读时计算（目标版本 vs 当前设定版本、形状是否
        # 可写），snapshot 仍是只读查询；客户端不得自行推算。
        stale, adoptable = await artifact_service.artifact_view_state(
            db, novel_id=session.novel_id, artifact=row
        )
        views.append(
            _artifact_to_dict(row, stale=stale, adoptable=adoptable)
        )
    return (
        views,
        {"has_more": has_more, "limit": limit},
    )


async def _pending_interactions(
    db: AsyncSession, *, user_id: str, novel_id: str
) -> list[AgentInteraction]:
    """书级 + 账号级 pending interactions（书内各线程/窗口共享的待确认项）。"""
    book_rows = await interaction_service.list_interactions(
        db,
        user_id=user_id,
        novel_id=novel_id,
        status=interaction_service.STATUS_PENDING,
    )
    account_rows = await interaction_service.list_interactions(
        db,
        user_id=user_id,
        novel_id=None,
        status=interaction_service.STATUS_PENDING,
    )
    seen = {row.id for row in book_rows}
    combined = list(book_rows) + [row for row in account_rows if row.id not in seen]
    combined.sort(key=lambda row: (row.created_at, row.id))
    return combined


async def _maintenance_state(
    db: AsyncSession, *, user_id: str, novel_id: str
) -> dict[str, Any]:
    user_fence = await repo.get_active_maintenance_fence(db, "user", user_id)
    book_fence = await repo.get_active_maintenance_fence(db, "book", novel_id)
    return {
        "user_generation": await repo.latest_maintenance_generation(
            db, "user", user_id
        ),
        "book_generation": await repo.latest_maintenance_generation(
            db, "book", novel_id
        ),
        "user_fence": _fence_to_dict(user_fence) if user_fence else None,
        "book_fence": _fence_to_dict(book_fence) if book_fence else None,
    }


async def _context_capacity(
    provider: ContextCapacityProvider | None,
    *,
    db: AsyncSession,
    user_id: str,
    novel_id: str,
    thread_key: str,
    session_id: str | None,
) -> Any:
    """上下文容量槽位（可注入 c-agent-context-compaction 的真实 meter）。

    没有 provider、provider 返回 None 或 provider 抛错时都返回 None，不编造容量/
    已用量数字，也不让容量槽位失败拖垮整个 snapshot。provider 可同步或 async。
    """
    if provider is None:
        return None
    try:
        value = provider(
            db=db,
            user_id=user_id,
            novel_id=novel_id,
            thread_key=thread_key,
            session_id=session_id,
        )
        if inspect.isawaitable(value):
            value = await value
    except Exception:  # noqa: BLE001 - 容量是可选增强，失败降级 None
        logging.getLogger(__name__).warning(
            "context_provider failed; context_capacity remains null", exc_info=True
        )
        return None
    return value


async def _scope_versions(
    db: AsyncSession, *, user_id: str, novel_id: str, thread_key: str
) -> tuple[int, int, int, str]:
    thread_scope_id = repo.thread_scope_id(novel_id, thread_key)
    user_version = await repo.latest_scope_version(db, "user", user_id)
    book_version = await repo.latest_scope_version(db, "book", novel_id)
    thread_version = await repo.latest_scope_version(
        db, "thread", thread_scope_id
    )
    return user_version, book_version, thread_version, thread_scope_id


# ── 线程 snapshot ───────────────────────────────────────────────────


async def get_thread_snapshot(
    db: AsyncSession,
    *,
    user_id: str,
    novel_id: str,
    thread_key: str,
    session_id: str | None = None,
    message_limit: int | None = None,
    messages_before_seq: int | None = None,
    messages_after_seq: int | None = None,
    artifact_limit: int | None = None,
    approval_limit: int | None = None,
    interaction_limit: int | None = None,
    history_limit: int | None = None,
    known_session_cursor: Any = None,
    known_scope_versions: Mapping[str, Any] | None = None,
    context_provider: ContextCapacityProvider | None = None,
    context_source: str | None = None,
) -> SnapshotResult:
    """构建线程 snapshot（只读，同一读事务内取状态与版本）。

    - ``session_id=None`` 时只按线程显式 ``current_session_id`` 解析；不是目录/mtime 猜测。
      指定归档会话时会带 ``read_only=True``，其中 pending 审批/交互的
      ``actionable`` 均为 False。
    - 消息分页：默认最新一页；``messages_before_seq`` 向前（更旧）；``messages_after_seq``
      向后（更新）；两者互斥。``messages_page.has_more`` 与 latest_seq 同页返回。
    - ``known_session_cursor`` / ``known_scope_versions`` 为客户端已消费游标：
      落后/越界/不连续/会话已清空 → ``SnapshotResult(snapshot=None,
      snapshot_required=True, reason=...)``，不返回断片。
    """
    _check_str("user_id", user_id, max_len=64)
    _check_str("novel_id", novel_id, max_len=36)
    _check_str("thread_key", thread_key, max_len=64)
    _check_optional_id("session_id", session_id, max_len=36)
    if context_source is not None:
        _check_str("context_source", context_source, max_len=64)
    msg_limit = _check_limit("message_limit", message_limit, default=_DEFAULT_MESSAGE_LIMIT)
    art_limit = _check_limit(
        "artifact_limit", artifact_limit, default=_DEFAULT_ARTIFACT_LIMIT
    )
    app_limit = _check_limit(
        "approval_limit", approval_limit, default=_DEFAULT_APPROVAL_LIMIT
    )
    int_limit = _check_limit(
        "interaction_limit", interaction_limit, default=_DEFAULT_INTERACTION_LIMIT
    )
    hist_limit = _check_limit(
        "history_limit", history_limit, default=_DEFAULT_HISTORY_LIMIT
    )
    before_seq = _check_optional_seq("messages_before_seq", messages_before_seq)
    after_seq = _check_optional_seq("messages_after_seq", messages_after_seq)
    if before_seq is not None and after_seq is not None:
        raise SnapshotValidationError("before_seq 与 after_seq 只能给一个")
    known_scope = _normalize_scope_cursors(known_scope_versions)
    known_session = (
        _normalize_cursor_value(known_session_cursor)
        if known_session_cursor is not None
        else None
    )

    async with snapshot_read_transaction(db):
        await _require_book(db, user_id=user_id, novel_id=novel_id)
        thread = await repo.get_thread(db, user_id, novel_id, thread_key)
        if thread is None:
            raise SnapshotNotVisibleError("目标不可见或不存在")

        session: AgentSession | None = None
        if session_id is not None:
            row = await repo.get_session(db, session_id, user_id=user_id)
            if (
                row is None
                or row.novel_id != novel_id
                or row.thread_key != thread_key
            ):
                raise SnapshotNotVisibleError("目标不可见或不存在")
            if row.cleared_at is not None:
                return SnapshotResult(
                    snapshot=None,
                    snapshot_required=True,
                    reason=REASON_SESSION_CLEARED,
                )
            session = row
        elif thread.current_session_id is not None:
            resolved = await repo.resolve_current_session(
                db, user_id, novel_id, thread_key
            )
            if resolved is None:
                pointer = await repo.get_session(
                    db, thread.current_session_id, user_id=user_id
                )
                if pointer is not None and pointer.cleared_at is not None:
                    return SnapshotResult(
                        snapshot=None,
                        snapshot_required=True,
                        reason=REASON_SESSION_CLEARED,
                    )
                return SnapshotResult(
                    snapshot=None,
                    snapshot_required=True,
                    reason=REASON_SESSION_UNAVAILABLE,
                )
            session = resolved

        current_session_id = thread.current_session_id
        read_only = bool(
            session is not None and session.id != current_session_id
        )
        session_dict = (
            _session_summary(session, current_session_id=current_session_id)
            if session is not None
            else None
        )
        if session is not None:
            session_dict["read_only"] = read_only
        queue_summary = await repo.thread_queue_summary(
            db, user_id=user_id, novel_id=novel_id, thread_key=thread_key
        )
        if queue_summary is None:  # pragma: no cover - 线程上面已校验
            raise SnapshotNotVisibleError("目标不可见或不存在")
        inbox_items = await repo.list_inbox_items(
            db, user_id=user_id, novel_id=novel_id, thread_key=thread_key
        )
        active_run = await repo.get_active_run(
            db, user_id, novel_id, thread_key
        )
        active_attempt_dict = None
        if active_run is not None:
            # list_attempts 升序；取该 run 最新 attempt（durable 前缀，不是逐 token）。
            attempts = await repo.list_attempts(
                db, run_id=active_run.id, user_id=user_id
            )
            active_attempt_dict = (
                _attempt_to_dict(attempts[-1]) if attempts else None
            )

        messages: list[dict[str, Any]] = []
        messages_page: dict[str, Any] = {
            "mode": "none",
            "limit": msg_limit,
            "has_more": False,
            "latest_seq": 0,
            "next_after_seq": 0,
            "next_before_seq": None,
        }
        artifacts: list[dict[str, Any]] = []
        artifacts_page = {"has_more": False, "limit": art_limit}
        latest_event_seq = 0
        pending_approvals: list[dict[str, Any]] = []
        approval_history: list[dict[str, Any]] = []
        approvals_page = {"has_more": False, "limit": app_limit}
        session_interactions: list[dict[str, Any]] = []
        interactions_page = {"has_more": False, "limit": int_limit}
        questions: list[dict[str, Any]] = []
        history_sessions: list[dict[str, Any]] = []
        history_page = {"has_more": False, "limit": hist_limit}

        if session is not None:
            messages, messages_page = await _message_page(
                db,
                session,
                limit=msg_limit,
                before_seq=before_seq,
                after_seq=after_seq,
            )
            artifacts, artifacts_page = await _list_artifacts(
                db, session, limit=art_limit
            )
            latest_event_seq = await repo.latest_event_seq(db, session.id)
            all_approvals = await approval_service.list_approvals_for_session(
                db, session.id, user_id=user_id
            )
            # pending 只来自 runtime（legacy 导入行永远不参与可操作 pending）。
            pending_rows = [
                row
                for row in all_approvals
                if row.status == "pending" and row.origin == "runtime"
            ]
            pending_approvals = [
                _approval_to_dict(
                    row, actionable=bool(read_only is False)
                )
                for row in pending_rows
            ]
            recent_approvals = all_approvals[-app_limit:]
            approval_history = [
                _approval_to_dict(
                    row,
                    actionable=bool(
                        row.status == "pending"
                        and row.origin == "runtime"
                        and not read_only
                    ),
                )
                for row in recent_approvals
            ]
            approvals_page = {
                "has_more": len(all_approvals) > app_limit,
                "limit": app_limit,
            }
            raw_interactions = await interaction_service.list_interactions(
                db,
                user_id=user_id,
                session_id=session.id,
                limit=int_limit + 1,
            )
            interactions_page = {
                "has_more": len(raw_interactions) > int_limit,
                "limit": int_limit,
            }
            session_interactions = [
                _interaction_to_dict(
                    row,
                    actionable=bool(
                        row.status == "pending" and not read_only
                    ),
                )
                for row in raw_interactions[:int_limit]
            ]
            question_rows = await question_service.list_questions_for_session(
                db, session.id, limit=80
            )
            questions = [
                question_service.question_to_dict(row) for row in question_rows
            ]

        history_rows = await repo.list_sessions(
            db,
            user_id=user_id,
            novel_id=novel_id,
            thread_key=thread_key,
            limit=hist_limit + 1,
        )
        history_page = {
            "has_more": len(history_rows) > hist_limit,
            "limit": hist_limit,
        }
        history_sessions = [
            _session_summary(row, current_session_id=current_session_id)
            for row in history_rows[:hist_limit]
        ]

        book_scope = await scope_service.get_book_grant(
            db, user_id=user_id, novel_id=novel_id
        )
        account_view = await account_service.get_account_state_view(db, user_id)
        profile_paused_row = await db.scalar(
            select(WriterProfile.paused).where(WriterProfile.user_id == user_id)
        )
        pending_interaction_rows = await _pending_interactions(
            db, user_id=user_id, novel_id=novel_id
        )
        pending_interactions = [
            _interaction_to_dict(
                row, actionable=bool(row.status == "pending" and not read_only)
            )
            for row in pending_interaction_rows
        ]
        maintenance = await _maintenance_state(
            db, user_id=user_id, novel_id=novel_id
        )

        # 可注入的上下文容量槽位：在状态读完、版本读取前调用，也便于验证
        # 整个过程固定在同一读事务快照（外部并发写不应影响后续版本）。
        context_capacity = await _context_capacity(
            context_provider,
            db=db,
            user_id=user_id,
            novel_id=novel_id,
            thread_key=thread_key,
            session_id=session.id if session is not None else None,
        )
        # 动态上下文来源回看：取本会话最近一条带来源的请求并只读重建。只属于
        # 当前账号（helper 内按 session.user_id 校验）；失败不影响 snapshot 本体。
        context_sources_snapshot: dict[str, Any] | None = None
        if session is not None:
            try:
                context_sources_snapshot = (
                    await context_source_service.latest_context_sources_snapshot(
                        db,
                        session_id=session.id,
                        user_id=user_id,
                        source=context_source,
                    )
                )
            except Exception:  # noqa: BLE001 - 回放失败降级为空，不炸 snapshot
                logging.getLogger(__name__).warning(
                    "context_sources snapshot failed", exc_info=True
                )
                context_sources_snapshot = None
        user_version, book_version, thread_version, thread_scope = (
            await _scope_versions(
                db,
                user_id=user_id,
                novel_id=novel_id,
                thread_key=thread_key,
            )
        )
        versions = {
            "user": user_version,
            "book": book_version,
            "thread": thread_version,
        }

        # 游标落后/不连续/清空：返回完整的重新取快照信号，不返回断片。
        if await _session_cursor_stale(
            db, session=session, known=known_session, user_id=user_id
        ):
            return SnapshotResult(
                snapshot=None,
                snapshot_required=True,
                reason=REASON_SESSION_CURSOR_STALE,
            )
        for scope_type, scope_id in (
            ("user", user_id),
            ("book", novel_id),
            ("thread", thread_scope),
        ):
            if await _scope_cursor_stale(
                db,
                scope_type=scope_type,
                scope_id=scope_id,
                known=known_scope.get(scope_type),
                latest=versions[scope_type],
            ):
                return SnapshotResult(
                    snapshot=None,
                    snapshot_required=True,
                    reason=REASON_SCOPE_CURSOR_STALE,
                )

        queue_dict = _queue_summary_dict(queue_summary)
        queue_dict["state"] = queue_summary.queue_state
        queue_dict["reason"] = queue_summary.queue_reason
        queue_dict["items"] = [
            _inbox_item_to_dict(item) for item in inbox_items
        ]

        thread_dict = {
            "user_id": thread.user_id,
            "novel_id": thread.novel_id,
            "thread_key": thread.thread_key,
            "current_session_id": thread.current_session_id,
            "model_override": thread.model_override,
            "thinking_override": _thinking_value(thread.thinking_override),
            "state": {
                "model_override": thread.model_override,
                "thinking_override": _thinking_value(thread.thinking_override),
            },
            "queue_state": thread.queue_state,
            "queue_reason": thread.queue_reason,
            "queue_updated_at": _iso(thread.queue_updated_at),
            "updated_at": _iso(thread.updated_at),
            "scope": _scope_view(
                "thread",
                thread_scope,
                thread_version,
                consumed=(
                    known_scope.get("thread", (None, None))[1]
                    if "thread" in known_scope
                    else None
                ),
            ),
        }
        scopes = {
            "user": _scope_view(
                "user",
                user_id,
                user_version,
                consumed=(
                    known_scope.get("user", (None, None))[1]
                    if "user" in known_scope
                    else None
                ),
            ),
            "book": _scope_view(
                "book",
                novel_id,
                book_version,
                consumed=(
                    known_scope.get("book", (None, None))[1]
                    if "book" in known_scope
                    else None
                ),
            ),
            "thread": thread_dict["scope"],
        }

        snapshot: dict[str, Any] = {
            "generated_at": _iso(_now()),
            "user_id": user_id,
            "novel_id": novel_id,
            "thread_key": thread_key,
            "current_session_id": current_session_id,
            "read_only": read_only,
            "thread": thread_dict,
            "session": session_dict,
            "messages": messages,
            "messages_page": messages_page,
            "last_event_cursor": (
                {"session_id": session.id, "session_seq": latest_event_seq}
                if session is not None
                else None
            ),
            "artifacts": artifacts,
            "artifacts_page": artifacts_page,
            "active_run": (
                await _run_to_snapshot_dict(db, active_run, user_id=user_id)
                if active_run is not None
                else None
            ),
            "active_attempt": active_attempt_dict,
            "queue": queue_dict,
            "queue_state": queue_summary.queue_state,
            "queue_reason": queue_summary.queue_reason,
            "pending_approvals": pending_approvals,
            "approval_history": approval_history,
            "approvals_page": approvals_page,
            "session_interactions": session_interactions,
            "pending_interactions": pending_interactions,
            "interactions_page": interactions_page,
            "questions": questions,
            "grants": _grant_view(book_scope),
            "account_state": account_service.account_state_to_dict(account_view),
            "profile_paused": bool(profile_paused_row),
            "profile_paused_configured": profile_paused_row is not None,
            "context_capacity": context_capacity,
            "context_sources": (
                context_sources_snapshot["items"]
                if context_sources_snapshot is not None
                else []
            ),
            "context_sources_request_id": (
                context_sources_snapshot["request_id"]
                if context_sources_snapshot is not None
                else None
            ),
            "maintenance": maintenance,
            "history_sessions": history_sessions,
            "history_page": history_page,
            "scopes": scopes,
            "scope_versions": {
                "user": user_version,
                "book": book_version,
                "thread": thread_version,
            },
        }
        return SnapshotResult(snapshot=snapshot)


# ── 线程历史会话（独立 offset 分页） ────────────────────────────────


async def get_thread_history(
    db: AsyncSession,
    *,
    user_id: str,
    novel_id: str,
    thread_key: str,
    limit: int | None = None,
    offset: int = 0,
) -> ThreadHistoryPage:
    """线程历史会话列表（新→旧，current+归档，排除 cleared 墓碑）。

    与 snapshot.history_sessions 使用同一 ``_session_summary`` 形状与同一
    ``(created_at desc, id desc)`` 稳定排序；``limit`` 默认 30、上限
    ``repo.MAX_PAGE_LIMIT``（超限被钳制，不是报错）。

    offset 语义：它是**当前有序列表**的位置偏移（0 = 最新一条），不是持久化
    游标。单次请求只发一条带 ``OFFSET/LIMIT`` 的 SELECT（``limit + 1`` 探测
    ``has_more``），因此同一响应内不会重复或漏行、同时间戳会话由 id 降序
    决定唯一顺序。两次请求之间若有写入（新会话插到头部、归档/清空改变集合），
    同一 offset 会指向新的窗口：客户端应按 id 去重，并在写入后重取第一页。
    offset 超过总数（或等于总数）返回空 sessions 与 ``has_more=False``。
    """
    _check_str("user_id", user_id, max_len=64)
    _check_str("novel_id", novel_id, max_len=36)
    _check_str("thread_key", thread_key, max_len=64)
    hist_limit = _check_limit("limit", limit, default=_DEFAULT_HISTORY_LIMIT)
    if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
        raise SnapshotValidationError("offset 必须是非负整数")

    async with snapshot_read_transaction(db):
        await _require_book(db, user_id=user_id, novel_id=novel_id)
        thread = await repo.get_thread(db, user_id, novel_id, thread_key)
        if thread is None:
            raise SnapshotNotVisibleError("目标不可见或不存在")
        # 多取一条探测 has_more；同一 SQL 内的 OFFSET/LIMIT 保证单页原子。
        rows = await repo.list_sessions(
            db,
            user_id=user_id,
            novel_id=novel_id,
            thread_key=thread_key,
            limit=hist_limit + 1,
            offset=offset,
        )
        has_more = len(rows) > hist_limit
        current_session_id = thread.current_session_id
        sessions = [
            _session_summary(row, current_session_id=current_session_id)
            for row in rows[:hist_limit]
        ]

    return ThreadHistoryPage(
        sessions=sessions,
        limit=hist_limit,
        offset=offset,
        has_more=has_more,
        next_offset=(offset + hist_limit) if has_more else None,
    )


# ── 书级 overview ───────────────────────────────────────────────────


async def get_book_overview(
    db: AsyncSession,
    *,
    user_id: str,
    novel_id: str,
    thread_limit: int | None = None,
    known_scope_versions: Mapping[str, Any] | None = None,
    known_thread_versions: Mapping[str, Any] | None = None,
) -> OverviewResult:
    """书级 overview：跨线程 current_session / 队列 / 活跃 run / pending 摘要。

    ``known_scope_versions`` 只接受 user/book；``known_thread_versions`` 以
    thread_key 为键传各线程已消费的 scope 版本。任一游标不连续/越界时返回
    ``OverviewResult(overview=None, snapshot_required=True, reason=...)``。
    """
    _check_str("user_id", user_id, max_len=64)
    _check_str("novel_id", novel_id, max_len=36)
    limit = (
        _check_limit("thread_limit", thread_limit, default=repo.MAX_PAGE_LIMIT)
        if thread_limit is not None
        else None
    )
    known_scope = _normalize_scope_cursors(known_scope_versions)
    if any(scope_type == "thread" for scope_type in known_scope):
        raise SnapshotValidationError(
            "overview 的线程游标请用 known_thread_versions（按 thread_key）"
        )
    known_threads: dict[str, tuple[str | None, int]] = {}
    if known_thread_versions is not None:
        if not isinstance(known_thread_versions, Mapping):
            raise SnapshotValidationError("known_thread_versions 必须是对象")
        for thread_key, raw in known_thread_versions.items():
            if not isinstance(thread_key, str) or not thread_key:
                raise SnapshotValidationError("known_thread_versions 的键必须是 thread_key")
            known_threads[thread_key] = _normalize_cursor_value(raw)

    async with snapshot_read_transaction(db):
        await _require_book(db, user_id=user_id, novel_id=novel_id)
        thread_rows = await repo.list_threads(
            db,
            user_id=user_id,
            novel_id=novel_id,
            limit=(limit + 1) if limit is not None else None,
        )
        threads_has_more = bool(limit is not None and len(thread_rows) > limit)
        if limit is not None:
            thread_rows = thread_rows[:limit]

        user_version = await repo.latest_scope_version(db, "user", user_id)
        book_version = await repo.latest_scope_version(db, "book", novel_id)
        if await _scope_cursor_stale(
            db,
            scope_type="user",
            scope_id=user_id,
            known=known_scope.get("user"),
            latest=user_version,
        ) or await _scope_cursor_stale(
            db,
            scope_type="book",
            scope_id=novel_id,
            known=known_scope.get("book"),
            latest=book_version,
        ):
            return OverviewResult(
                overview=None,
                snapshot_required=True,
                reason=REASON_SCOPE_CURSOR_STALE,
            )

        pending_interaction_rows = await _pending_interactions(
            db, user_id=user_id, novel_id=novel_id
        )
        pending_interactions = [
            _interaction_to_dict(
                row, actionable=bool(row.status == "pending")
            )
            for row in pending_interaction_rows
        ]
        pending_approval_rows = await approval_service.list_approvals(
            db,
            user_id=user_id,
            novel_id=novel_id,
            status="pending",
            origin="runtime",
        )
        pending_approvals = [
            _approval_to_dict(row) for row in pending_approval_rows
        ]
        pending_by_thread: dict[str, list[AgentApproval]] = {}
        for row in pending_approval_rows:
            pending_by_thread.setdefault(row.thread_key, []).append(row)

        active_runs: list[AgentRun] = []
        for status in repo.ACTIVE_RUN_STATUSES:
            active_runs.extend(
                await repo.list_runs(
                    db,
                    user_id=user_id,
                    novel_id=novel_id,
                    status=status,
                )
            )
        active_runs.sort(key=lambda row: (row.started_at, row.id))
        active_by_thread: dict[str, AgentRun] = {
            row.thread_key: row for row in active_runs
        }

        threads: list[dict[str, Any]] = []
        stale_thread = False
        for thread in thread_rows:
            queue_summary = await repo.thread_queue_summary(
                db,
                user_id=user_id,
                novel_id=novel_id,
                thread_key=thread.thread_key,
            )
            if queue_summary is None:  # pragma: no cover
                continue
            thread_scope_id = repo.thread_scope_id(novel_id, thread.thread_key)
            thread_version = await repo.latest_scope_version(
                db, "thread", thread_scope_id
            )
            known_thread = known_threads.get(thread.thread_key)
            if await _scope_cursor_stale(
                db,
                scope_type="thread",
                scope_id=thread_scope_id,
                known=known_thread,
                latest=thread_version,
            ):
                stale_thread = True
                break
            current = None
            if thread.current_session_id is not None:
                session = await repo.get_session(
                    db, thread.current_session_id, user_id=user_id
                )
                if (
                    session is not None
                    and session.novel_id == novel_id
                    and session.thread_key == thread.thread_key
                ):
                    current = _session_summary(
                        session,
                        current_session_id=thread.current_session_id,
                    )
            run = active_by_thread.get(thread.thread_key)
            thread_pending = pending_by_thread.get(thread.thread_key, [])
            queue_dict = _queue_summary_dict(queue_summary)
            queue_dict["state"] = queue_summary.queue_state
            queue_dict["reason"] = queue_summary.queue_reason
            threads.append(
                {
                    "thread_key": thread.thread_key,
                    "current_session_id": thread.current_session_id,
                    "current_session": current,
                    "model_override": thread.model_override,
                    "thinking_override": _thinking_value(
                        thread.thinking_override
                    ),
                    "state": {
                        "model_override": thread.model_override,
                        "thinking_override": _thinking_value(
                            thread.thinking_override
                        ),
                    },
                    "queue_state": thread.queue_state,
                    "queue_reason": thread.queue_reason,
                    "queue": queue_dict,
                    "active_run": _run_to_dict(run) if run is not None else None,
                    "pending_approval_count": len(thread_pending),
                    "pending_approval_ids": [row.id for row in thread_pending],
                    "pending_interaction_count": len(pending_interactions),
                    "scope": _scope_view(
                        "thread",
                        thread_scope_id,
                        thread_version,
                        consumed=(
                            known_thread[1] if known_thread is not None else None
                        ),
                    ),
                    "scope_versions": {"thread": thread_version},
                    "updated_at": _iso(thread.updated_at),
                    "queue_updated_at": _iso(thread.queue_updated_at),
                }
            )
        if stale_thread:
            return OverviewResult(
                overview=None,
                snapshot_required=True,
                reason=REASON_THREAD_CURSOR_STALE,
            )

        # 客户端引用了当前已不可见的线程且带非零游标：要求重取 overview。
        visible_keys = {row.thread_key for row in thread_rows}
        if not threads_has_more and any(
            thread_key not in visible_keys
            and (known[1] > 0 or known[0] is not None)
            for thread_key, known in known_threads.items()
        ):
            return OverviewResult(
                overview=None,
                snapshot_required=True,
                reason=REASON_THREAD_CURSOR_STALE,
            )

        grant_row = await scope_service.get_book_grant(
            db, user_id=user_id, novel_id=novel_id
        )
        account_view = await account_service.get_account_state_view(db, user_id)
        profile_paused_row = await db.scalar(
            select(WriterProfile.paused).where(WriterProfile.user_id == user_id)
        )
        maintenance = await _maintenance_state(
            db, user_id=user_id, novel_id=novel_id
        )
        scopes = {
            "user": _scope_view(
                "user",
                user_id,
                user_version,
                consumed=(
                    known_scope["user"][1] if "user" in known_scope else None
                ),
            ),
            "book": _scope_view(
                "book",
                novel_id,
                book_version,
                consumed=(
                    known_scope["book"][1] if "book" in known_scope else None
                ),
            ),
        }
        overview: dict[str, Any] = {
            "generated_at": _iso(_now()),
            "user_id": user_id,
            "novel_id": novel_id,
            "scopes": scopes,
            "scope_versions": {
                "user": user_version,
                "book": book_version,
            },
            "thread_count": len(threads),
            "threads": threads,
            "threads_has_more": threads_has_more,
            "active_runs": [_run_to_dict(row) for row in active_runs],
            "pending_approvals": pending_approvals,
            "pending_approval_count": len(pending_approvals),
            "pending_interactions": pending_interactions,
            "pending_interaction_count": len(pending_interactions),
            "grants": _grant_view(grant_row),
            "account_state": account_service.account_state_to_dict(account_view),
            "profile_paused": bool(profile_paused_row),
            "profile_paused_configured": profile_paused_row is not None,
            "maintenance": maintenance,
        }
        return OverviewResult(overview=overview)


#: 常用别名（调用方/路由层按 snapshot/overview 命名接入）。
get_snapshot = get_thread_snapshot
get_overview = get_book_overview


__all__ = [
    "REASON_SCOPE_CURSOR_STALE",
    "REASON_SESSION_CLEARED",
    "REASON_SESSION_CURSOR_STALE",
    "REASON_SESSION_UNAVAILABLE",
    "REASON_THREAD_CURSOR_STALE",
    "ContextCapacityProvider",
    "OverviewResult",
    "SnapshotNotVisibleError",
    "SnapshotResult",
    "SnapshotServiceError",
    "SnapshotValidationError",
    "get_book_overview",
    "get_overview",
    "get_snapshot",
    "get_thread_snapshot",
    "snapshot_read_transaction",
]
