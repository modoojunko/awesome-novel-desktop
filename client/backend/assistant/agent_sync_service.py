"""c-agent-client-sync 2.1 / 2.2 / 2.5：读侧同步服务（snapshot/events/overview/follow）。

本模块**只读**：不写 run、队列、审批、交互、artifact，也不 ``commit``。
HTTP 路由在 :mod:`assistant.agent_sync_router`；本模块给路由、测试与后续
subscription manager 复用。

读取契约（详细字段见 ``agent_sync_contract``）：

- ``read_session_events_page``：按 ``(session_id, session_seq)`` 增量读。
  durable 模式（默认）只返回 durable 事件；运行期暂态帧（thinking /
  text_delta）已改走进程内 bus，**不写 agent_events、不占 session_seq**，
  因此 durable seq 稠密。历史库里可能残留旧版写入的 thinking/text_delta 行，
  读侧仍按兼容 denylist 过滤，**不进入**返回的 events，也**不推进** durable
  游标（``next_after_seq`` 永远停在页内最后一条 durable 事件的 seq；页内没有
  durable 事件时保持 ``after_seq``）。游标推进完全由 durable 事件决定——
  因此重连/刷新不会因暂态帧号出现 gap 或重复回放。``include_transient``
  仅兼容诊断旧库原始行（按原始 seq 分页游标推进）；新流量不会出现暂态行。
- ``read_scope_events_page``：按 ``(scope_type, scope_id, scope_seq)`` 增量读
  user/book/thread scope 事件（均为 durable）；``snapshot_required`` 时不返回
  断片事件。
- ``read_book_scope_dataset``：按 book 聚合 user/book/所有 thread scope 的
  版本与增量事件（2.5 订阅管理器数据集）。输入 cursors：
  ``{"user": n, "book": n, "threads": {"thread_key": n}}``（缺省 0）。
- ``follow_thread_frames``：SSE 语义的异步帧生成器（不依赖 FastAPI），轮询
  短读 + 暂态总线订阅 + heartbeat + snapshot_required。每次轮询用短生命周期
  session，不跨帧持连接。**客户端断开只结束生成器/退订，没有任何写路径/
  终态副作用**。

所有游标 ``after_seq`` 都是“已消费到的 seq”（exclusive）：读 seq > after_seq。
``snapshot_required`` 的 reason 与 ``agent_snapshot_service.REASON_*`` 同值。
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from assistant import agent_repository as repo
from assistant import agent_scope_service as scope_service
from assistant import agent_snapshot_service as snapshot_service
from assistant.agent_sync_contract import (
    is_transient_session_event,
    scope_cursor,
    scope_event_envelope,
    session_cursor,
    session_event_envelope,
    snapshot_required_frame,
)
from assistant.agent_transient_bus import get_transient_bus
from models.agent_runtime import AgentEvent, AgentSession

#: 事件接口默认/最大每页条数（与 repo.MAX_PAGE_LIMIT 对齐，便于 has_more 前瞻）。
DEFAULT_EVENT_PAGE_LIMIT = 200
MAX_EVENT_PAGE_LIMIT = repo.MAX_PAGE_LIMIT

#: follow 默认轮询/心跳间隔；测试与调用方可显式注入更短值。
DEFAULT_FOLLOW_POLL_INTERVAL = 0.5
DEFAULT_FOLLOW_HEARTBEAT_INTERVAL = 15.0

SessionFactory = Callable[[], Any]


class SyncParamError(ValueError):
    """同步读接口的查询参数/游标输入不合法（HTTP 层映射为 400）。"""


# ── 参数校验 / 规范化 ───────────────────────────────────────────────


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _check_nonneg_int(name: str, value: Any) -> int:
    if not _is_int(value) or value < 0:
        raise SyncParamError(f"{name} 必须是非负整数")
    return int(value)


def check_limit(value: Any, *, name: str = "limit") -> int:
    """正整数并截到 MAX_EVENT_PAGE_LIMIT；与 snapshot 的 _check_limit 同风格。"""
    if value is None:
        return DEFAULT_EVENT_PAGE_LIMIT
    if not _is_int(value) or value <= 0:
        raise SyncParamError(f"{name} 必须是正整数")
    return min(int(value), MAX_EVENT_PAGE_LIMIT)


def normalize_thread_scope_cursors(value: Any) -> dict[str, int] | None:
    """校验 follow 的 ``scope_cursors``：``{"user": n, "book": n, "thread": n}``。"""
    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise SyncParamError("scope_cursors 必须是对象")
    result: dict[str, int] = {}
    for key, raw in value.items():
        if key not in ("user", "book", "thread"):
            raise SyncParamError(f"scope_cursors 不接受键: {key!r}")
        result[str(key)] = _check_nonneg_int(f"scope_cursors.{key}", raw)
    return result


def normalize_book_scope_cursors(value: Any) -> dict[str, Any]:
    """校验 book scope 数据集 cursors：
    ``{"user": n, "book": n, "threads": {"thread_key": n}}``（缺省 0）。
    """
    if value is None:
        return {"user": 0, "book": 0, "threads": {}}
    if not isinstance(value, Mapping):
        raise SyncParamError("cursors 必须是对象")
    unknown = set(value) - {"user", "book", "threads"}
    if unknown:
        raise SyncParamError(f"cursors 不接受键: {sorted(unknown)!r}")
    threads_raw = value.get("threads", {})
    if threads_raw is None:
        threads_raw = {}
    if not isinstance(threads_raw, Mapping):
        raise SyncParamError("cursors.threads 必须是对象")
    threads: dict[str, int] = {}
    for thread_key, raw in threads_raw.items():
        if not isinstance(thread_key, str) or not thread_key:
            raise SyncParamError("cursors.threads 的键必须是非空 thread_key")
        threads[thread_key] = _check_nonneg_int(
            f"cursors.threads[{thread_key!r}]", raw
        )
    return {
        "user": _check_nonneg_int("cursors.user", value.get("user", 0)),
        "book": _check_nonneg_int("cursors.book", value.get("book", 0)),
        "threads": threads,
    }


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    isoformat = getattr(value, "isoformat", None)
    if callable(isoformat):
        return isoformat()
    return str(value)


def _now_iso() -> str:
    return datetime.now(UTC).replace(tzinfo=None).isoformat()


# ── 会话 durable 事件 ───────────────────────────────────────────────


def _session_events_response(
    *,
    session_id: str,
    events: list[dict[str, Any]],
    after_seq: int,
    next_after_seq: int,
    has_more: bool,
    latest_seq: int,
    snapshot_required: bool,
    reason: str | None,
    limit: int,
    include_transient: bool,
) -> dict[str, Any]:
    return {
        "kind": "session_events",
        "session_id": session_id,
        "events": events,
        "after_seq": after_seq,
        "next_after_seq": next_after_seq,
        "has_more": has_more,
        "latest_seq": latest_seq,
        "snapshot_required": snapshot_required,
        "reason": reason,
        "include_transient": include_transient,
        "limit": limit,
        "cursor": session_cursor(session_id, next_after_seq),
    }


async def read_session_events_page(
    db: AsyncSession,
    *,
    user_id: str,
    session_id: str,
    after_seq: Any = 0,
    limit: Any = DEFAULT_EVENT_PAGE_LIMIT,
    include_transient: bool = False,
) -> dict[str, Any]:
    """按会话游标增量读 durable 事件（见模块 docstring 的过滤/游标语义）。"""
    after = _check_nonneg_int("after_seq", after_seq)
    lim = check_limit(limit)
    async with snapshot_service.snapshot_read_transaction(db):
        session = await db.get(AgentSession, session_id)
        if session is None or session.user_id != user_id:
            raise repo.SessionUnavailableError(
                f"会话不存在或不属于该用户: {session_id}"
            )
        if session.cleared_at is not None:
            return _session_events_response(
                session_id=session_id,
                events=[],
                after_seq=after,
                next_after_seq=after,
                has_more=False,
                latest_seq=0,
                snapshot_required=True,
                reason=snapshot_service.REASON_SESSION_CLEARED,
                limit=lim,
                include_transient=include_transient,
            )
        if include_transient:
            page = await repo.read_session_events(
                db, session_id, after_seq=after, limit=lim, user_id=user_id
            )
            if page.snapshot_required:
                return _session_events_response(
                    session_id=session_id,
                    events=[],
                    after_seq=after,
                    next_after_seq=after,
                    has_more=False,
                    latest_seq=page.latest_seq,
                    snapshot_required=True,
                    reason=snapshot_service.REASON_SESSION_CURSOR_STALE,
                    limit=lim,
                    include_transient=True,
                )
            return _session_events_response(
                session_id=session_id,
                events=[session_event_envelope(row) for row in page.events],
                after_seq=after,
                next_after_seq=page.next_after_seq,
                has_more=page.has_more,
                latest_seq=page.latest_seq,
                snapshot_required=False,
                reason=None,
                limit=lim,
                include_transient=True,
            )

        # durable 模式：用 repo.read_session_events 的稠密校验分页扫原始行，
        # 丢掉暂态帧并在攒够 limit+1 条 durable（前瞻 has_more）时停。
        durable: list[AgentEvent] = []
        latest_seq = 0
        raw_after = after
        while True:
            page = await repo.read_session_events(
                db,
                session_id,
                after_seq=raw_after,
                limit=MAX_EVENT_PAGE_LIMIT,
                user_id=user_id,
            )
            if page.snapshot_required:
                return _session_events_response(
                    session_id=session_id,
                    events=[],
                    after_seq=after,
                    next_after_seq=after,
                    has_more=False,
                    latest_seq=page.latest_seq,
                    snapshot_required=True,
                    reason=snapshot_service.REASON_SESSION_CURSOR_STALE,
                    limit=lim,
                    include_transient=False,
                )
            latest_seq = page.latest_seq
            for row in page.events:
                if is_transient_session_event(row.type):
                    continue
                durable.append(row)
                if len(durable) > lim:
                    break
            raw_after = page.next_after_seq
            if len(durable) > lim or not page.has_more:
                break
            if not page.events:  # pragma: no cover - repo 稠密校验已覆盖
                break

        has_more = len(durable) > lim
        page_rows = durable[:lim]
        next_after = int(page_rows[-1].session_seq) if page_rows else after
        return _session_events_response(
            session_id=session_id,
            events=[session_event_envelope(row) for row in page_rows],
            after_seq=after,
            next_after_seq=next_after,
            has_more=has_more,
            latest_seq=latest_seq,
            snapshot_required=False,
            reason=None,
            limit=lim,
            include_transient=False,
        )


async def read_user_events_page(
    db: AsyncSession,
    *,
    user_id: str,
    session_id: str,
    after_seq: Any = 0,
    limit: Any = DEFAULT_EVENT_PAGE_LIMIT,
    include_transient: bool = False,
) -> dict[str, Any]:
    """语义化别名（路由用）：按登录用户读其会话事件。"""
    return await read_session_events_page(
        db,
        user_id=user_id,
        session_id=session_id,
        after_seq=after_seq,
        limit=limit,
        include_transient=include_transient,
    )


# ── scope 事件 ──────────────────────────────────────────────────────


def _scope_events_response(
    *,
    scope_type: str,
    scope_id: str,
    thread_key: str | None,
    events: list[dict[str, Any]],
    after_seq: int,
    next_after_seq: int,
    has_more: bool,
    latest_seq: int,
    snapshot_required: bool,
    reason: str | None,
    limit: int,
) -> dict[str, Any]:
    return {
        "kind": "scope_events",
        "scope_type": scope_type,
        "scope_id": scope_id,
        "thread_key": thread_key,
        "events": events,
        "after_seq": after_seq,
        "next_after_seq": next_after_seq,
        "has_more": has_more,
        "latest_seq": latest_seq,
        "version": latest_seq,
        "snapshot_required": snapshot_required,
        "reason": reason,
        "limit": limit,
        "cursor": scope_cursor(scope_type, scope_id, next_after_seq),
    }


async def read_scope_events_page(
    db: AsyncSession,
    *,
    scope_type: str,
    scope_id: str,
    after_seq: Any = 0,
    limit: Any = DEFAULT_EVENT_PAGE_LIMIT,
    thread_key: str | None = None,
) -> dict[str, Any]:
    """低层 scope 读取（调用方须已确认 scope_id 属于当前用户/书/线程）。"""
    if scope_type not in snapshot_service.SCOPE_TYPES:
        raise SyncParamError(f"未知 scope_type: {scope_type!r}")
    after = _check_nonneg_int("after_seq", after_seq)
    lim = check_limit(limit)
    async with snapshot_service.snapshot_read_transaction(db):
        page = await repo.read_scope_events(
            db,
            scope_type=scope_type,
            scope_id=scope_id,
            after_seq=after,
            limit=lim,
        )
        if page.snapshot_required:
            return _scope_events_response(
                scope_type=scope_type,
                scope_id=scope_id,
                thread_key=thread_key,
                events=[],
                after_seq=after,
                next_after_seq=after,
                has_more=False,
                latest_seq=page.latest_seq,
                snapshot_required=True,
                reason=snapshot_service.REASON_SCOPE_CURSOR_STALE,
                limit=lim,
            )
        # 在事务/连接关闭前把 ORM 行转成纯 dict（rollback 会 expire 实例）。
        return _scope_events_response(
            scope_type=scope_type,
            scope_id=scope_id,
            thread_key=thread_key,
            events=[
                scope_event_envelope(row, thread_key=thread_key)
                for row in page.events
            ],
            after_seq=after,
            next_after_seq=page.next_after_seq,
            has_more=page.has_more,
            latest_seq=page.latest_seq,
            snapshot_required=False,
            reason=None,
            limit=lim,
        )


async def read_user_scope_events_page(
    db: AsyncSession,
    *,
    user_id: str,
    after_seq: Any = 0,
    limit: Any = DEFAULT_EVENT_PAGE_LIMIT,
) -> dict[str, Any]:
    """当前登录用户的 user scope（镜像 scope_id == user_id）。"""
    return await read_scope_events_page(
        db, scope_type="user", scope_id=user_id, after_seq=after_seq, limit=limit
    )


async def read_book_scope_events_page(
    db: AsyncSession,
    *,
    user_id: str,
    novel_id: str,
    after_seq: Any = 0,
    limit: Any = DEFAULT_EVENT_PAGE_LIMIT,
) -> dict[str, Any]:
    """书级 scope（先按 novels 归属校验，不可见抛 AgentNotFoundError）。"""
    try:
        await scope_service.require_owned_book(db, user_id=user_id, novel_id=novel_id)
    except scope_service.ScopeTargetNotVisibleError as exc:
        raise repo.AgentNotFoundError("目标不可见或不存在") from exc
    return await read_scope_events_page(
        db, scope_type="book", scope_id=novel_id, after_seq=after_seq, limit=limit
    )


async def read_thread_scope_events_page(
    db: AsyncSession,
    *,
    user_id: str,
    novel_id: str,
    thread_key: str,
    after_seq: Any = 0,
    limit: Any = DEFAULT_EVENT_PAGE_LIMIT,
) -> dict[str, Any]:
    """线程 scope 读取；线程须属于该书（否则 404 语义）。"""
    try:
        await scope_service.require_owned_book(db, user_id=user_id, novel_id=novel_id)
    except scope_service.ScopeTargetNotVisibleError as exc:
        raise repo.AgentNotFoundError("目标不可见或不存在") from exc
    thread = await repo.get_thread(db, user_id, novel_id, thread_key)
    if thread is None:
        raise repo.AgentNotFoundError("目标不可见或不存在")
    scope_id = repo.thread_scope_id(novel_id, thread_key)
    return await read_scope_events_page(
        db,
        scope_type="thread",
        scope_id=scope_id,
        after_seq=after_seq,
        limit=limit,
        thread_key=thread_key,
    )


# ── 书级多路复用数据集（2.5） ────────────────────────────────────────


async def read_book_scope_dataset(
    db: AsyncSession,
    *,
    user_id: str,
    novel_id: str,
    cursors: Any = None,
    limit: Any = DEFAULT_EVENT_PAGE_LIMIT,
) -> dict[str, Any]:
    """按 book 聚合 user/book/全部 thread scope 的版本 + 增量事件。

    返回 ``kind=book_scope_dataset``：``scope_versions``（user/book/threads 版本）、
    ``scopes``（每项即一个 ``scope_events`` 页，含 thread_key 与 cursor）、
    顶层 ``snapshot_required``/``reason``（任一 scope 游标过期或客户端带了
    已不可见线程的非零游标）。单个 scope 过期不影响其它 scope 的有效事件，
    但客户端必须对过期 scope 重取快照/overview，不能静默跳段。
    """
    lim = check_limit(limit)
    normalized = normalize_book_scope_cursors(cursors)
    async with snapshot_service.snapshot_read_transaction(db):
        try:
            await scope_service.require_owned_book(
                db, user_id=user_id, novel_id=novel_id
            )
        except scope_service.ScopeTargetNotVisibleError as exc:
            raise repo.AgentNotFoundError("目标不可见或不存在") from exc
        threads = await repo.list_threads(
            db, user_id=user_id, novel_id=novel_id
        )
        thread_keys = [row.thread_key for row in threads]
        stale_thread_cursor = any(
            key not in thread_keys and seq > 0
            for key, seq in normalized["threads"].items()
        )

        scopes: list[dict[str, Any]] = []
        scopes.append(
            await read_scope_events_page(
                db,
                scope_type="user",
                scope_id=user_id,
                after_seq=normalized["user"],
                limit=lim,
            )
        )
        scopes.append(
            await read_scope_events_page(
                db,
                scope_type="book",
                scope_id=novel_id,
                after_seq=normalized["book"],
                limit=lim,
            )
        )
        versions: dict[str, Any] = {
            "user": scopes[0]["latest_seq"],
            "book": scopes[1]["latest_seq"],
            "threads": {},
        }
        for thread in threads:
            thread_key = thread.thread_key
            scope_id = repo.thread_scope_id(novel_id, thread_key)
            page = await read_scope_events_page(
                db,
                scope_type="thread",
                scope_id=scope_id,
                after_seq=normalized["threads"].get(thread_key, 0),
                limit=lim,
                thread_key=thread_key,
            )
            scopes.append(page)
            versions["threads"][thread_key] = page["latest_seq"]

        any_required = stale_thread_cursor or any(
            scope["snapshot_required"] for scope in scopes
        )
        reason: str | None = None
        if stale_thread_cursor:
            reason = snapshot_service.REASON_THREAD_CURSOR_STALE
        else:
            for scope in scopes:
                if scope["snapshot_required"]:
                    reason = scope["reason"]
                    break
        return {
            "kind": "book_scope_dataset",
            "user_id": user_id,
            "novel_id": novel_id,
            "generated_at": _now_iso(),
            "limit": lim,
            "scope_versions": versions,
            "scopes": scopes,
            "has_more": any(scope["has_more"] for scope in scopes),
            "snapshot_required": any_required,
            "reason": reason,
        }


# ── follow：SSE 帧生成器（纯读；断开无写副作用） ─────────────────────


@dataclass
class _ScopeChannel:
    scope_type: str
    scope_id: str
    thread_key: str | None
    cursor: int

    def cursor_object(self) -> dict[str, Any]:
        return scope_cursor(self.scope_type, self.scope_id, self.cursor)


def _thread_scope_channels(
    *,
    user_id: str,
    novel_id: str,
    thread_key: str,
    scope_cursors: Mapping[str, int] | None,
) -> dict[str, _ScopeChannel]:
    if scope_cursors is None:
        return {}
    return {
        "user": _ScopeChannel(
            "user", user_id, None, int(scope_cursors.get("user", 0))
        ),
        "book": _ScopeChannel(
            "book", novel_id, None, int(scope_cursors.get("book", 0))
        ),
        "thread": _ScopeChannel(
            "thread",
            repo.thread_scope_id(novel_id, thread_key),
            thread_key,
            int(scope_cursors.get("thread", 0)),
        ),
    }


def _heartbeat_run_view(run: Any) -> dict[str, Any] | None:
    if run is None:
        return None
    return {
        "id": run.id,
        "status": run.status,
        "status_reason": run.status_reason,
        "session_id": run.session_id,
        "thread_key": run.thread_key,
        "cancel_requested": bool(run.cancel_requested),
        "started_at": _iso(run.started_at),
        "ended_at": _iso(run.ended_at),
    }


async def _thread_heartbeat(
    db: AsyncSession,
    *,
    user_id: str,
    novel_id: str,
    thread_key: str,
    session_id: str | None,
    session_cursor_seq: int,
    channels: Mapping[str, _ScopeChannel],
    heartbeat_interval: float,
) -> dict[str, Any]:
    active_run = await repo.get_active_run(db, user_id, novel_id, thread_key)
    thread = await repo.get_thread(db, user_id, novel_id, thread_key)
    latest_seq: int | None = None
    if session_id is not None:
        latest_seq = await repo.latest_event_seq(db, session_id)
    scope_cursors = {
        name: channel.cursor_object() for name, channel in channels.items()
    }
    return {
        "kind": "heartbeat",
        "channel": "thread_follow",
        "user_id": user_id,
        "novel_id": novel_id,
        "thread_key": thread_key,
        "session_id": session_id,
        "session_seq": session_cursor_seq if session_id is not None else None,
        "cursor": (
            session_cursor(session_id, session_cursor_seq)
            if session_id is not None
            else None
        ),
        "latest_seq": latest_seq,
        "run_id": active_run.id if active_run is not None else None,
        "run_status": active_run.status if active_run is not None else None,
        "run": _heartbeat_run_view(active_run),
        "queue_state": thread.queue_state if thread is not None else None,
        "queue_reason": thread.queue_reason if thread is not None else None,
        "scope_cursors": scope_cursors,
        "heartbeat_interval_seconds": float(heartbeat_interval),
        "generated_at": _now_iso(),
    }


async def resolve_follow_session_id(
    db: AsyncSession,
    *,
    user_id: str,
    novel_id: str,
    thread_key: str,
    session_id: str | None = None,
) -> str | None:
    """鉴权并解析 follow 的目标会话：显式 session 须属于该用户/书/线程；
    省略时取线程 current_session_id（可为 None，仍只 follow scope）。
    不可见统一抛 ``repo.AgentNotFoundError``。
    """
    try:
        await scope_service.require_owned_book(db, user_id=user_id, novel_id=novel_id)
    except scope_service.ScopeTargetNotVisibleError as exc:
        raise repo.AgentNotFoundError("目标不可见或不存在") from exc
    thread = await repo.get_thread(db, user_id, novel_id, thread_key)
    if thread is None:
        raise repo.AgentNotFoundError("目标不可见或不存在")
    if session_id is None:
        return thread.current_session_id
    row = await repo.get_session(db, session_id, user_id=user_id)
    if (
        row is None
        or row.novel_id != novel_id
        or row.thread_key != thread_key
    ):
        raise repo.AgentNotFoundError("目标不可见或不存在")
    return session_id


async def follow_thread_frames(
    *,
    user_id: str,
    novel_id: str,
    thread_key: str,
    session_id: str | None,
    after_seq: Any = 0,
    scope_cursors: Any = None,
    limit: Any = DEFAULT_EVENT_PAGE_LIMIT,
    include_transient: bool = True,
    transient_bus: Any = None,
    session_factory: SessionFactory | None = None,
    poll_interval: float = DEFAULT_FOLLOW_POLL_INTERVAL,
    heartbeat_interval: float = DEFAULT_FOLLOW_HEARTBEAT_INTERVAL,
    max_polls: int | None = None,
    sleep: Callable[[float], Any] | None = None,
    clock: Callable[[], float] | None = None,
) -> AsyncIterator[dict[str, Any]]:
    """按会话游标（可附带 user/book/thread scope）轮询并产出 follow 帧。

    帧顺序：每次轮询先交付读到的 durable 事件 envelope（``session_event`` /
    ``scope_event``），再交付已排队的暂态帧（``kind="transient"``，默认
    ``include_transient=True``），按需交付 ``heartbeat``；游标过期/清空时只产出
    ``snapshot_required`` 并**结束生成器**（客户端重取快照/overview 后重连）。
    等待下一轮 durable 轮询期间，暂态帧到达会立即产出（不等 poll_interval）。

    暂态帧来自进程内 :mod:`assistant.agent_transient_bus`，**不推进 durable
    游标**（``session_cursor_seq`` 只由 durable 事件更新），不会进入
    ``events(after)``/snapshot 历史；订阅只在本生成器存活期间存在，生成器
    close/cancel 只退订，没有任何写 run/queue/terminal 的路径。心跳仍含
    run/队列/游标，且不会被大量暂态帧压制。

    可注入：``session_factory``（默认运行期解析 ``db.async_session``）、
    ``transient_bus``（默认进程单例）、``sleep`` / ``clock`` /
    ``poll_interval`` / ``heartbeat_interval`` / ``max_polls``（测试用有界
    运行）。调用方须先用 ``resolve_follow_session_id`` 做归属校验。本生成器
    全程只做 SELECT；消费者 close/cancel 不会改变持久状态。
    """
    after = _check_nonneg_int("after_seq", after_seq)
    lim = check_limit(limit)
    normalized_scopes = normalize_thread_scope_cursors(scope_cursors)
    channels = _thread_scope_channels(
        user_id=user_id,
        novel_id=novel_id,
        thread_key=thread_key,
        scope_cursors=normalized_scopes,
    )
    if session_factory is None:
        import db as db_module

        session_factory = db_module.async_session
    sleep_fn = sleep or asyncio.sleep
    clock_fn = clock or time.monotonic
    heartbeat_gap = max(0.0, float(heartbeat_interval))
    session_cursor_seq = after
    first_poll = True
    polls = 0
    last_emit_at = clock_fn()
    subscription = None
    if include_transient and session_id is not None:
        bus = transient_bus if transient_bus is not None else get_transient_bus()
        subscription = bus.subscribe(
            session_id=session_id,
            user_id=user_id,
            novel_id=novel_id,
            thread_key=thread_key,
        )

    try:
        while max_polls is None or polls < max_polls:
            frames: list[dict[str, Any]] = []
            has_more = False
            stale_frame: dict[str, Any] | None = None
            session_latest_seq: int | None = None
            heartbeat: dict[str, Any] | None = None

            async with (
                session_factory() as db,
                snapshot_service.snapshot_read_transaction(db),
            ):
                if session_id is not None:
                    try:
                        response = await read_session_events_page(
                            db,
                            user_id=user_id,
                            session_id=session_id,
                            after_seq=session_cursor_seq,
                            limit=lim,
                        )
                    except repo.SessionUnavailableError:
                        stale_frame = snapshot_required_frame(
                            reason=snapshot_service.REASON_SESSION_UNAVAILABLE,
                            session_id=session_id,
                            after_seq=session_cursor_seq,
                            latest_seq=0,
                        )
                        response = None
                    if stale_frame is None and response is not None:
                        session_latest_seq = response["latest_seq"]
                        if response["snapshot_required"]:
                            stale_frame = snapshot_required_frame(
                                reason=response["reason"]
                                or snapshot_service.REASON_SESSION_CURSOR_STALE,
                                session_id=session_id,
                                after_seq=session_cursor_seq,
                                latest_seq=response["latest_seq"],
                            )
                        else:
                            frames.extend(response["events"])
                            session_cursor_seq = response["next_after_seq"]
                            has_more = has_more or bool(response["has_more"])

                if stale_frame is None:
                    for channel in channels.values():
                        response = await read_scope_events_page(
                            db,
                            scope_type=channel.scope_type,
                            scope_id=channel.scope_id,
                            after_seq=channel.cursor,
                            limit=lim,
                            thread_key=channel.thread_key,
                        )
                        if response["snapshot_required"]:
                            stale_frame = snapshot_required_frame(
                                reason=response["reason"]
                                or snapshot_service.REASON_SCOPE_CURSOR_STALE,
                                session_id=session_id,
                                after_seq=session_cursor_seq,
                                latest_seq=session_latest_seq,
                                scope={
                                    "scope_type": channel.scope_type,
                                    "scope_id": channel.scope_id,
                                    "thread_key": channel.thread_key,
                                    "after_seq": channel.cursor,
                                    "latest_seq": response["latest_seq"],
                                    "cursor": channel.cursor_object(),
                                },
                            )
                            break
                        frames.extend(response["events"])
                        channel.cursor = response["next_after_seq"]
                        has_more = has_more or bool(response["has_more"])

                if stale_frame is None and (
                    first_poll
                    or (
                        not frames
                        and (clock_fn() - last_emit_at) >= heartbeat_gap
                    )
                ):
                    heartbeat = await _thread_heartbeat(
                        db,
                        user_id=user_id,
                        novel_id=novel_id,
                        thread_key=thread_key,
                        session_id=session_id,
                        session_cursor_seq=session_cursor_seq,
                        channels=channels,
                        heartbeat_interval=heartbeat_gap,
                    )

            if stale_frame is not None:
                yield stale_frame
                return
            if heartbeat is not None:
                frames.append(heartbeat)
            for frame in frames:
                yield frame
            # durable 帧之后的暂态帧：不推进 session_cursor_seq，也不触发心跳抑制。
            if subscription is not None:
                for transient in subscription.drain(lim):
                    yield transient
            if frames:
                last_emit_at = clock_fn()
            first_poll = False
            polls += 1
            if max_polls is not None and polls >= max_polls:
                return
            if has_more:
                continue
            if subscription is None:
                await sleep_fn(poll_interval)
                continue
            # 等下一轮 durable 轮询时，暂态帧到达立即产出（不改变轮询节奏）。
            next_poll_at = clock_fn() + max(0.0, float(poll_interval))
            while clock_fn() < next_poll_at:
                remaining = max(0.0, next_poll_at - clock_fn())
                transient = await subscription.get(timeout=remaining)
                if transient is None:
                    break
                yield transient
                for extra in subscription.drain(lim):
                    yield extra
    finally:
        if subscription is not None:
            subscription.close()


__all__ = [
    "DEFAULT_EVENT_PAGE_LIMIT",
    "DEFAULT_FOLLOW_HEARTBEAT_INTERVAL",
    "DEFAULT_FOLLOW_POLL_INTERVAL",
    "MAX_EVENT_PAGE_LIMIT",
    "SyncParamError",
    "check_limit",
    "follow_thread_frames",
    "normalize_book_scope_cursors",
    "normalize_thread_scope_cursors",
    "read_book_scope_dataset",
    "read_book_scope_events_page",
    "read_scope_events_page",
    "read_session_events_page",
    "read_thread_scope_events_page",
    "read_user_events_page",
    "read_user_scope_events_page",
    "resolve_follow_session_id",
]
