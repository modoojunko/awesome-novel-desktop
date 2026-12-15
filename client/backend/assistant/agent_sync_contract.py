"""c-agent-client-sync 1.1：助手同步读侧 JSON 契约（纯函数，无 DB/路由依赖）。

这个模块是 snapshot / overview / events / SSE 读侧共享的唯一 envelope 构造点；
路由层与测试都从这里取形状，避免“接口各写一套字段”。后端契约使用 snake_case。

统一约定
--------

- 会话事件游标是 ``(session_id, session_seq)``，scope 事件游标是
  ``(scope_type, scope_id, scope_seq)``。``global_id`` 只是物理主键（SQLite
  autoincrement），**不能**当跨会话/跨 scope 游标解释。
- 事件 envelope 顶层固定字段：
  ``kind`` / ``session_id`` / ``session_seq`` / ``scope_type`` / ``scope_id`` /
  ``scope_seq`` / ``thread_key`` / ``global_id`` / ``run_id`` / ``type`` /
  ``payload`` / ``created_at`` / ``durable`` / ``cursor``。
  会话事件带 ``session_id/session_seq/run_id``；scope 事件带
  ``scope_type/scope_id/scope_seq``；不相关的字段为 ``null``（``thread_key``
  仅 thread scope 有值，其余为 ``null``）。两类事件都带 ``global_id``、
  ``type``、``payload``、``created_at``、``durable`` 与 ``cursor``。
- ``cursor`` 是“消费完这一条事件后应保存的游标对象”，与同一 envelope 里的
  ``session_seq`` / ``scope_seq`` 一致；增量读取时把它里面的 seq 作为下一次
  ``after_seq`` 传回。
- ``payload`` 是 ``payload_json`` 解码后的 JSON 值（通常是对象）；坏 JSON 原样
  返回字符串，不伪造对象。
- ``durable``：运行期暂态帧是 ``assistant.thinking`` / ``assistant.text_delta``
  / ``tool.call`` / ``tool.step_started`` / ``tool.step_finished``，它们经
  进程内 :mod:`assistant.agent_transient_bus` 发送，**不再写入** agent_events
  表，也不占 ``session_seq``。历史库里可能残留旧的
  ``assistant.thinking`` / ``assistant.text_delta`` 行
  （``TRANSIENT_SESSION_EVENT_TYPES`` 是兼容 denylist），durable
  events(after) 永远不返回它们，它们也不推进 durable 游标。**其它所有类型
  （包括未来新增的未知类型）一律 durable=True**，避免未知事件被静默丢掉。
  assistant.attempt_* / assistant.message / assistant.text / run.terminal /
  write.effect 及 tool.call / tool.step_started / tool.step_finished 的**持久
  边界事件**（写入 agent_events 的那一份）都是 durable；同名的
  ``kind="transient"`` 帧只在进程内总线/SSE 出现，两者由 ``kind`` 区分。
- 暂态帧 envelope 的 ``kind`` 固定为 ``"transient"``（SSE 事件名同值），带
  ``type`` / ``phase`` / ``session_id`` / ``run_id`` / ``attempt_id`` /
  ``message_id`` / ``seq``（run 内单调）/ ``offset``（attempt 内字符偏移）/
  ``payload`` / ``durable=False`` / ``cursor=None``；见
  :func:`transient_frame`。``cursor`` 明确为 None：暂态帧绝不推进 durable
  游标。
- snapshot / overview 响应带 ``snapshot_required`` 与 ``reason``（取值与
  :mod:`assistant.agent_snapshot_service` 的 ``REASON_*`` 常量一致：
  ``session_cursor_stale`` / ``scope_cursor_stale`` / ``session_cleared`` /
  ``session_unavailable`` / ``thread_cursor_stale``）。
- thread history 响应 ``kind="thread_history"``：``sessions`` 复用 snapshot
  ``_session_summary`` 形状（含 ``is_current`` / ``read_only``），
  ``page={limit, offset, has_more, next_offset}``。排序固定
  ``created_at desc, id desc``；``offset`` 是当前有序列表的位置偏移而不是
  游标：两次请求之间新增/清空会移动窗口，客户端应按 ``id`` 去重并在写入后
  回到第一页；单次响应内不会重复/漏行，越界返回空页。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any, Literal, TypedDict

#: 旧版曾写入 agent_events 的暂态事件类型：新流量已不落库（改走进程内 bus），
#: 读侧保留这份**显式 denylist** 以兼容历史行，durable events(after) 永不返回
#: 它们。没有列在这里的类型默认 durable（宁可保留未知事件，也不静默丢
#: settlement/message/terminal 之类真实持久事实）。
TRANSIENT_SESSION_EVENT_TYPES = frozenset(
    {
        "assistant.thinking",
        "assistant.text_delta",
    }
)


class ContractError(ValueError):
    """契约层输入（游标/查询参数）不合法。"""


# ── 静态契约类型（供 service / 路由 / 后续客户端 fixture 类型标注复用） ──


class SessionCursor(TypedDict):
    session_id: str
    session_seq: int


class ScopeCursor(TypedDict):
    scope_type: str
    scope_id: str
    scope_seq: int


class SessionEventEnvelope(TypedDict):
    kind: Literal["session_event"]
    session_id: str
    session_seq: int
    scope_type: None
    scope_id: None
    scope_seq: None
    thread_key: None
    global_id: int
    run_id: str | None
    type: str
    payload: Any
    created_at: str | None
    durable: bool
    cursor: SessionCursor


class TransientFrame(TypedDict):
    kind: Literal["transient"]
    type: str
    phase: str
    session_id: str
    run_id: str
    attempt_id: str | None
    message_id: str | None
    seq: int
    offset: int
    payload: dict[str, Any]
    durable: bool
    cursor: None
    created_at: str
    user_id: str | None
    novel_id: str | None
    thread_key: str | None


class ScopeEventEnvelope(TypedDict):
    kind: Literal["scope_event"]
    session_id: None
    session_seq: None
    scope_type: str
    scope_id: str
    scope_seq: int
    thread_key: str | None
    global_id: int
    run_id: None
    type: str
    payload: Any
    created_at: str | None
    durable: bool
    cursor: ScopeCursor


class SessionEventsPage(TypedDict):
    kind: Literal["session_events"]
    session_id: str
    events: list[SessionEventEnvelope]
    after_seq: int
    next_after_seq: int
    has_more: bool
    latest_seq: int
    snapshot_required: bool
    reason: str | None
    include_transient: bool
    limit: int
    cursor: SessionCursor


class ScopeEventsPage(TypedDict):
    kind: Literal["scope_events"]
    scope_type: str
    scope_id: str
    thread_key: str | None
    events: list[ScopeEventEnvelope]
    after_seq: int
    next_after_seq: int
    has_more: bool
    latest_seq: int
    version: int
    snapshot_required: bool
    reason: str | None
    limit: int
    cursor: ScopeCursor


class ThreadSnapshotResponse(TypedDict):
    kind: Literal["thread_snapshot"]
    snapshot_required: bool
    reason: str | None
    snapshot: dict[str, Any] | None
    cursor: SessionCursor | None
    scope_cursors: dict[str, ScopeCursor] | None


class ThreadHistoryPageMeta(TypedDict):
    limit: int
    offset: int
    has_more: bool
    next_offset: int | None


class ThreadHistoryResponse(TypedDict):
    kind: Literal["thread_history"]
    sessions: list[dict[str, Any]]
    page: ThreadHistoryPageMeta


class BookOverviewResponse(TypedDict):
    kind: Literal["book_overview"]
    snapshot_required: bool
    reason: str | None
    overview: dict[str, Any] | None
    scope_cursors: dict[str, Any] | None


class HeartbeatFrame(TypedDict):
    kind: Literal["heartbeat"]
    channel: Literal["thread_follow"]
    user_id: str
    novel_id: str
    thread_key: str
    session_id: str | None
    session_seq: int | None
    cursor: SessionCursor | None
    latest_seq: int | None
    run_id: str | None
    run_status: str | None
    run: dict[str, Any] | None
    queue_state: str | None
    queue_reason: str | None
    scope_cursors: dict[str, ScopeCursor]
    heartbeat_interval_seconds: float
    generated_at: str


def is_transient_session_event(event_type: Any) -> bool:
    """事件类型是否属于暂态流帧（默认 durable，仅显式列出的类型是暂态）。"""
    return isinstance(event_type, str) and event_type in TRANSIENT_SESSION_EVENT_TYPES


def is_durable_session_event(event_type: Any) -> bool:
    return not is_transient_session_event(event_type)


def decode_event_payload(payload_json: Any) -> Any:
    """解码事件载荷；空值 -> {}，坏 JSON -> 原字符串，不丢信息。"""
    if payload_json is None or payload_json == "":
        return {}
    if not isinstance(payload_json, str):
        return payload_json
    try:
        return json.loads(payload_json)
    except (TypeError, ValueError):
        return payload_json


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    isoformat = getattr(value, "isoformat", None)
    if callable(isoformat):
        return isoformat()
    return str(value)


def _now_iso() -> str:
    return datetime.now(UTC).replace(tzinfo=None).isoformat()


def session_cursor(session_id: str, session_seq: int) -> dict[str, Any]:
    """会话事件游标对象（也是输入 known cursor 时可接受的对象形态）。"""
    return {"session_id": session_id, "session_seq": int(session_seq)}


def scope_cursor(scope_type: str, scope_id: str, scope_seq: int) -> dict[str, Any]:
    """scope 事件游标对象。"""
    return {
        "scope_type": scope_type,
        "scope_id": scope_id,
        "scope_seq": int(scope_seq),
    }


def session_event_envelope(event: Any) -> dict[str, Any]:
    """把 ``AgentEvent`` 行转成稳定的 session 事件 envelope。"""
    event_type = event.type
    seq = int(event.session_seq)
    return {
        "kind": "session_event",
        "session_id": event.session_id,
        "session_seq": seq,
        "scope_type": None,
        "scope_id": None,
        "scope_seq": None,
        "thread_key": None,
        "global_id": int(event.id),
        "run_id": event.run_id,
        "type": event_type,
        "payload": decode_event_payload(event.payload_json),
        "created_at": _iso(event.created_at),
        "durable": is_durable_session_event(event_type),
        "cursor": session_cursor(event.session_id, seq),
    }


def scope_event_envelope(
    event: Any, *, thread_key: str | None = None
) -> dict[str, Any]:
    """把 ``AgentScopeEvent`` 行转成稳定的 scope 事件 envelope。"""
    seq = int(event.scope_seq)
    envelope: dict[str, Any] = {
        "kind": "scope_event",
        "session_id": None,
        "session_seq": None,
        "scope_type": event.scope_type,
        "scope_id": event.scope_id,
        "scope_seq": seq,
        "thread_key": thread_key,
        "global_id": int(event.id),
        "run_id": None,
        "type": event.type,
        "payload": decode_event_payload(event.payload_json),
        "created_at": _iso(event.created_at),
        "durable": True,
        "cursor": scope_cursor(event.scope_type, event.scope_id, seq),
    }
    return envelope


def transient_frame(
    *,
    event_type: str,
    phase: str,
    session_id: str,
    run_id: str,
    seq: int,
    payload: dict[str, Any] | None = None,
    offset: int = 0,
    attempt_id: str | None = None,
    message_id: str | None = None,
    user_id: str | None = None,
    novel_id: str | None = None,
    thread_key: str | None = None,
    created_at: str | None = None,
) -> dict[str, Any]:
    """构造运行期暂态帧 envelope（不接触数据库、不分配 durable 序号）。"""
    frame: dict[str, Any] = {
        "kind": "transient",
        "type": event_type,
        "phase": phase,
        "session_id": session_id,
        "run_id": run_id,
        "attempt_id": attempt_id,
        "message_id": message_id,
        "seq": int(seq),
        "offset": int(offset),
        "payload": dict(payload) if payload is not None else {},
        "durable": False,
        "cursor": None,
        "created_at": created_at or _now_iso(),
        "user_id": user_id,
        "novel_id": novel_id,
        "thread_key": thread_key,
    }
    return frame


def _scope_cursor_view(view: Any) -> dict[str, Any] | None:
    if not isinstance(view, dict):
        return None
    try:
        return scope_cursor(
            str(view["scope_type"]),
            str(view["scope_id"]),
            int(view.get("version", view.get("cursor", 0)) or 0),
        )
    except (KeyError, TypeError, ValueError):
        return None


def snapshot_scope_cursors(snapshot: dict[str, Any] | None) -> dict[str, Any] | None:
    """从 snapshot.scopes 投影 user/book/thread 三个版本化游标。"""
    if not isinstance(snapshot, dict):
        return None
    scopes = snapshot.get("scopes")
    if not isinstance(scopes, dict):
        return None
    result: dict[str, Any] = {}
    for name in ("user", "book", "thread"):
        view = _scope_cursor_view(scopes.get(name))
        if view is not None:
            result[name] = view
    return result or None


def snapshot_response(result: Any) -> dict[str, Any]:
    """``SnapshotResult`` -> ``thread_snapshot`` HTTP 响应 envelope。

    保留 service 的 ``snapshot`` 原样（含 messages_page / active_run /
    active_attempt / queue 四态 / approvals / interactions / artifacts /
    context_capacity / grants / scopes 等）；顶层再给一个 ``cursor``（与
    ``snapshot.last_event_cursor`` 相同）与 ``scope_cursors`` 便于客户端一步
    存取。``snapshot_required=True`` 时 snapshot/cursor/scope_cursors 都是 None。
    """
    snapshot = getattr(result, "snapshot", None)
    required = bool(getattr(result, "snapshot_required", False)) or snapshot is None
    if snapshot is None:
        return {
            "kind": "thread_snapshot",
            "snapshot_required": required,
            "reason": getattr(result, "reason", None),
            "snapshot": None,
            "cursor": None,
            "scope_cursors": None,
        }
    return {
        "kind": "thread_snapshot",
        "snapshot_required": required,
        "reason": getattr(result, "reason", None),
        "snapshot": snapshot,
        "cursor": snapshot.get("last_event_cursor"),
        "scope_cursors": snapshot_scope_cursors(snapshot),
    }


def overview_scope_cursors(overview: dict[str, Any] | None) -> dict[str, Any] | None:
    """从 overview 的 user/book scopes 与各线程 scope 投影整套游标。"""
    if not isinstance(overview, dict):
        return None
    scopes = overview.get("scopes") if isinstance(overview.get("scopes"), dict) else {}
    threads: dict[str, Any] = {}
    for thread in overview.get("threads") or []:
        if not isinstance(thread, dict):
            continue
        view = _scope_cursor_view(thread.get("scope"))
        thread_key = thread.get("thread_key")
        if view is not None and isinstance(thread_key, str):
            threads[thread_key] = view
    result: dict[str, Any] = {
        "user": _scope_cursor_view(scopes.get("user")),
        "book": _scope_cursor_view(scopes.get("book")),
        "threads": threads,
    }
    return result


def overview_response(result: Any) -> dict[str, Any]:
    """``OverviewResult`` -> ``book_overview`` HTTP 响应 envelope。"""
    overview = getattr(result, "overview", None)
    required = bool(getattr(result, "snapshot_required", False)) or overview is None
    if overview is None:
        return {
            "kind": "book_overview",
            "snapshot_required": required,
            "reason": getattr(result, "reason", None),
            "overview": None,
            "scope_cursors": None,
        }
    return {
        "kind": "book_overview",
        "snapshot_required": required,
        "reason": getattr(result, "reason", None),
        "overview": overview,
        "scope_cursors": overview_scope_cursors(overview),
    }


def thread_history_response(result: Any) -> dict[str, Any]:
    """``ThreadHistoryPage`` -> ``thread_history`` HTTP 响应 envelope。

    ``page.next_offset`` 仅在 ``has_more=True`` 时为整数，末页/空页为 None。
    """
    return {
        "kind": "thread_history",
        "sessions": list(getattr(result, "sessions", []) or []),
        "page": {
            "limit": int(getattr(result, "limit", 0)),
            "offset": int(getattr(result, "offset", 0)),
            "has_more": bool(getattr(result, "has_more", False)),
            "next_offset": getattr(result, "next_offset", None),
        },
    }


def snapshot_required_frame(
    *,
    reason: str,
    session_id: str | None = None,
    after_seq: int | None = None,
    latest_seq: int | None = None,
    scope: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """SSE ``snapshot_required`` 帧：游标过期/清空时客户端必须重取快照。

    ``after_seq`` / ``latest_seq`` 是失败通道的游标与服务器当前高水位；若
    scope 通道过期，``scope`` 里另带 ``scope_type/scope_id/thread_key``。
    """
    frame: dict[str, Any] = {
        "kind": "snapshot_required",
        "reason": reason,
        "generated_at": _now_iso(),
    }
    if session_id is not None:
        frame["session_id"] = session_id
        frame["after_seq"] = int(after_seq or 0)
        frame["latest_seq"] = int(latest_seq or 0)
        frame["cursor"] = session_cursor(session_id, int(after_seq or 0))
    if scope is not None:
        frame["scope"] = scope
    return frame


def sse_encode_frame(frame: dict[str, Any]) -> str:
    """把一个 JSON 帧编码成一条 SSE 消息（``event:`` + 单行 ``data:``）。"""
    event_name = str(frame.get("kind") or "message")
    data = json.dumps(frame, ensure_ascii=False, separators=(",", ":"))
    return f"event: {event_name}\ndata: {data}\n\n"


__all__ = [
    "TRANSIENT_SESSION_EVENT_TYPES",
    "BookOverviewResponse",
    "ContractError",
    "HeartbeatFrame",
    "ScopeCursor",
    "ScopeEventEnvelope",
    "ScopeEventsPage",
    "SessionCursor",
    "SessionEventEnvelope",
    "SessionEventsPage",
    "ThreadHistoryPageMeta",
    "ThreadHistoryResponse",
    "ThreadSnapshotResponse",
    "TransientFrame",
    "decode_event_payload",
    "is_durable_session_event",
    "is_transient_session_event",
    "overview_response",
    "overview_scope_cursors",
    "scope_cursor",
    "scope_event_envelope",
    "session_cursor",
    "session_event_envelope",
    "snapshot_required_frame",
    "snapshot_response",
    "snapshot_scope_cursors",
    "sse_encode_frame",
    "thread_history_response",
    "transient_frame",
]
