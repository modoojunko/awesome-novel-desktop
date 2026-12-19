"""c-agent-client-sync 2.1 / 2.2 / 2.5：助手同步读侧 HTTP/SSE 路由（新独立前缀）。

前缀 ``/api/assistant/v2``，**不改**旧 ``/api/novels/{project_id}/assistant``
对话路由。所有端点只用现有登录鉴权（``get_current_user``）与只读 service；
没有任何清理/写动作端点（命令写入口在 ``agent_sync_command_router`` 的
``POST /commands`` / ``GET /commands/{command_id}`` / ``GET /requests/{request_id}``）。

端点
----

- ``GET /books/{novel_id}/threads/{thread_key}/snapshot``
  线程 snapshot。``session_id`` 省略=线程 current；``limit``（= message_limit）
  与 ``messages_before_seq`` / ``messages_after_seq`` 控制历史分页；
  ``known_session_cursor`` / ``known_scope_versions``（JSON 查询参数）或扁平
  ``known_session_seq`` / ``known_session_id`` / ``known_user_seq`` /
  ``known_book_seq`` / ``known_thread_seq`` 触发 ``snapshot_required``。
- ``GET /books/{novel_id}/threads/{thread_key}/follow``
  会话 durable 事件 SSE。``session_id``（省略=current）、``after_seq``；
  传入 ``scope_cursors`` JSON（``{"user":n,"book":n,"thread":n}``，缺省键=0）
  时同一流附带 user/book/thread scope 事件。事件帧 ``event: session_event`` /
  ``scope_event``；``include_transient``（默认 true）时另在同一流转发进程内
  暂态帧 ``event: transient``（``kind=transient``，带 type/run_id/session_id/
  attempt_id/message_id/seq/offset/phase/payload，``durable=false``、
  ``cursor=null``，**不推进 durable 游标**）；心跳 ``event: heartbeat``，游标过期/清空
  ``event: snapshot_required`` 后流结束。**断开流只是取消只读轮询**：不会
  改 run/queue/终态（read-only service，没有该写路径）。
- ``GET /books/{novel_id}/threads/{thread_key}/history?limit=...&offset=...``
  线程历史会话分页（current+归档，排除 cleared 墓碑）。envelope
  ``kind="thread_history"``、``sessions``（与 snapshot.history_sessions 相同
  summary 形状，含 ``is_current`` / ``read_only``）、
  ``page={limit, offset, has_more, next_offset}``；排序固定新→旧
  （``created_at desc, id desc``）。``limit`` 默认 30、上限 500（超限钳制）；
  ``offset`` 是非负位置偏移（非游标）：两次请求之间新增/清空会移动窗口，
  客户端应按 id 去重并在写入后回到第一页。越界返回空页。
- ``GET /sessions/{session_id}/events``
  durable 会话事件增量（``after_seq`` / ``limit`` / ``include_transient``）。
  默认过滤 ``assistant.thinking`` / ``assistant.text_delta``；详见
  ``agent_sync_service`` 的游标语义。
- ``GET /scopes/user/events``、``GET /books/{novel_id}/scopes/book/events``、
  ``GET /books/{novel_id}/scopes/thread/{thread_key}/events``
  单 scope 增量事件。
- ``GET /books/{novel_id}/scopes/events``
  2.5 书级多路复用数据集：``cursors`` JSON
  （``{"user":n,"book":n,"threads":{"thread_key":n}}``）+ ``limit``，一次返回
  user/book/全部 thread scope 的版本 + 增量事件（每 scope 独立游标/过期标记）。
- ``GET /books/{novel_id}/overview``
  书级 overview（``thread_limit``；``known_scope_versions``（user/book）与
  ``known_thread_versions``（thread_key→游标）JSON 查询参数）。

错误语义：查询参数不合法 400；未登录由 get_current_user 401；目标不存在/
不属于当前用户或不属于该书/线程/会话统一 404（不泄漏存在性）。

SSE 说明：使用 Starlette ``StreamingResponse`` + async generator；SSE 的
``event:`` 名与 JSON 的 ``kind`` 一致（session_event / scope_event /
heartbeat / snapshot_required）。客户端用 fetch + Bearer（同现有 API）读取流。
follow 端点不把 ``Depends(get_db)`` 的 session 带进流里：每次轮询用短生命周期
session 读取，避免长连接占用连接池；因此测试/嵌入方 monkeypatch
``db.async_session`` 即可注入工厂（见 service 的 ``session_factory`` 参数）。
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import aclosing
from typing import Any, NoReturn

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

import db as db_module
from assistant import agent_context_service
from assistant import agent_repository as repo
from assistant import agent_snapshot_service as snapshot_service
from assistant import agent_sync_contract as contract
from assistant import agent_sync_service as sync_service
from auth_local.middleware import get_current_user
from db import get_db

router = APIRouter(prefix="/api/assistant/v2", tags=["assistant-sync"])

#: 容量查询回调（agent_context_service 的 canonical projector + token meter）。
#: 读侧 snapshot 在读取失败时由 snapshot_service 兜底回 None，不伪造数字。
context_capacity_provider: snapshot_service.ContextCapacityProvider | None = (
    agent_context_service.context_capacity_provider
)

SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}


# ── 小工具 ──────────────────────────────────────────────────────────


def _user_id(user: Any) -> str:
    uid = user.get("id") if isinstance(user, dict) else None
    if not isinstance(uid, str) or not uid:
        raise HTTPException(status_code=401, detail="未登录")
    return uid


def _json_query(name: str, raw: str | None) -> Any:
    if raw is None or raw == "":
        return None
    try:
        return json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=400, detail=f"{name} 必须是合法 JSON"
        ) from exc


def _raise_http(exc: Exception) -> NoReturn:
    """把 service 异常映射为 HTTP；未知异常原样抛出（不吞 bug）。"""
    if isinstance(exc, sync_service.SyncParamError):
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if isinstance(exc, snapshot_service.SnapshotValidationError):
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if isinstance(
        exc,
        (
            snapshot_service.SnapshotNotVisibleError,
            repo.SessionUnavailableError,
            repo.AgentNotFoundError,
        ),
    ):
        raise HTTPException(status_code=404, detail="目标不可见或不存在") from exc
    if isinstance(exc, ValueError):
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    raise exc


def _known_session_cursor(
    raw_json: str | None,
    known_session_seq: int | None,
    known_session_id: str | None,
) -> Any:
    parsed = _json_query("known_session_cursor", raw_json)
    if parsed is not None:
        if known_session_seq is not None or known_session_id is not None:
            raise HTTPException(
                status_code=400,
                detail="known_session_cursor 与 known_session_seq/known_session_id 只能给一种",
            )
        return parsed
    if known_session_seq is not None:
        if known_session_id is not None:
            return {"session_id": known_session_id, "session_seq": known_session_seq}
        return known_session_seq
    if known_session_id is not None:
        raise HTTPException(
            status_code=400, detail="known_session_id 需要同时给 known_session_seq"
        )
    return None


def _known_scope_versions(
    raw_json: str | None,
    known_user_seq: int | None,
    known_book_seq: int | None,
    known_thread_seq: int | None,
) -> Any:
    parsed = _json_query("known_scope_versions", raw_json)
    flat: dict[str, int] = {}
    for key, value in (
        ("user", known_user_seq),
        ("book", known_book_seq),
        ("thread", known_thread_seq),
    ):
        if value is not None:
            flat[key] = value
    if parsed is not None and flat:
        raise HTTPException(
            status_code=400,
            detail="known_scope_versions 与 known_*_seq 只能给一种",
        )
    if parsed is not None:
        return parsed
    return flat or None


# ── snapshot / overview ─────────────────────────────────────────────


@router.get("/books/{novel_id}/threads/{thread_key}/snapshot")
async def get_thread_snapshot(
    novel_id: str,
    thread_key: str,
    session_id: str | None = Query(default=None),
    limit: int | None = Query(default=None),
    message_limit: int | None = Query(default=None),
    messages_before_seq: int | None = Query(default=None),
    messages_after_seq: int | None = Query(default=None),
    artifact_limit: int | None = Query(default=None),
    approval_limit: int | None = Query(default=None),
    interaction_limit: int | None = Query(default=None),
    history_limit: int | None = Query(default=None),
    context_source: str | None = Query(default=None),
    known_session_cursor: str | None = Query(default=None),
    known_session_seq: int | None = Query(default=None),
    known_session_id: str | None = Query(default=None),
    known_scope_versions: str | None = Query(default=None),
    known_user_seq: int | None = Query(default=None),
    known_book_seq: int | None = Query(default=None),
    known_thread_seq: int | None = Query(default=None),
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """线程 snapshot（``agent_snapshot_service.get_thread_snapshot`` 原样返回）。"""
    user_id = _user_id(user)
    if (
        limit is not None
        and message_limit is not None
        and limit != message_limit
    ):
        raise HTTPException(
            status_code=400, detail="limit 与 message_limit 只能给一个（或给相同值）"
        )
    effective_limit = message_limit if message_limit is not None else limit
    known_session = _known_session_cursor(
        known_session_cursor, known_session_seq, known_session_id
    )
    known_scopes = _known_scope_versions(
        known_scope_versions,
        known_user_seq,
        known_book_seq,
        known_thread_seq,
    )
    try:
        result = await snapshot_service.get_thread_snapshot(
            db,
            user_id=user_id,
            novel_id=novel_id,
            thread_key=thread_key,
            session_id=session_id,
            message_limit=effective_limit,
            messages_before_seq=messages_before_seq,
            messages_after_seq=messages_after_seq,
            artifact_limit=artifact_limit,
            approval_limit=approval_limit,
            interaction_limit=interaction_limit,
            history_limit=history_limit,
            known_session_cursor=known_session,
            known_scope_versions=known_scopes,
            context_provider=context_capacity_provider,
            context_source=context_source,
        )
    except Exception as exc:  # noqa: BLE001 - _raise_http 重新抛出未知异常
        _raise_http(exc)
    return contract.snapshot_response(result)


@router.get("/books/{novel_id}/threads/{thread_key}/history")
async def get_thread_history(
    novel_id: str,
    thread_key: str,
    limit: int | None = Query(default=None),
    offset: int = Query(default=0),
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """线程历史会话分页（offset 语义见模块 docstring / service）。"""
    user_id = _user_id(user)
    try:
        result = await snapshot_service.get_thread_history(
            db,
            user_id=user_id,
            novel_id=novel_id,
            thread_key=thread_key,
            limit=limit,
            offset=offset,
        )
    except Exception as exc:  # noqa: BLE001 - _raise_http 重新抛出未知异常
        _raise_http(exc)
    return contract.thread_history_response(result)


@router.get("/books/{novel_id}/overview")
async def get_book_overview(
    novel_id: str,
    thread_limit: int | None = Query(default=None),
    known_scope_versions: str | None = Query(default=None),
    known_thread_versions: str | None = Query(default=None),
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """书级 overview（``get_book_overview``）：各线程活跃 run/队列摘要/当前会话/scope 版本。"""
    user_id = _user_id(user)
    try:
        result = await snapshot_service.get_book_overview(
            db,
            user_id=user_id,
            novel_id=novel_id,
            thread_limit=thread_limit,
            known_scope_versions=_json_query(
                "known_scope_versions", known_scope_versions
            ),
            known_thread_versions=_json_query(
                "known_thread_versions", known_thread_versions
            ),
        )
    except Exception as exc:  # noqa: BLE001
        _raise_http(exc)
    return contract.overview_response(result)


# ── 事件增量读取 ─────────────────────────────────────────────────────


@router.get("/sessions/{session_id}/events")
async def get_session_events(
    session_id: str,
    after_seq: int = Query(default=0, ge=0),
    limit: int = Query(default=sync_service.DEFAULT_EVENT_PAGE_LIMIT, ge=1),
    include_transient: bool = Query(default=False),
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """会话 durable 事件（默认不含 thinking/text_delta 暂态帧）。"""
    user_id = _user_id(user)
    try:
        return await sync_service.read_session_events_page(
            db,
            user_id=user_id,
            session_id=session_id,
            after_seq=after_seq,
            limit=limit,
            include_transient=include_transient,
        )
    except Exception as exc:  # noqa: BLE001
        _raise_http(exc)


@router.get("/scopes/user/events")
async def get_user_scope_events(
    after_seq: int = Query(default=0, ge=0),
    limit: int = Query(default=sync_service.DEFAULT_EVENT_PAGE_LIMIT, ge=1),
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    user_id = _user_id(user)
    try:
        return await sync_service.read_user_scope_events_page(
            db, user_id=user_id, after_seq=after_seq, limit=limit
        )
    except Exception as exc:  # noqa: BLE001
        _raise_http(exc)


@router.get("/books/{novel_id}/scopes/book/events")
async def get_book_scope_events(
    novel_id: str,
    after_seq: int = Query(default=0, ge=0),
    limit: int = Query(default=sync_service.DEFAULT_EVENT_PAGE_LIMIT, ge=1),
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    user_id = _user_id(user)
    try:
        return await sync_service.read_book_scope_events_page(
            db,
            user_id=user_id,
            novel_id=novel_id,
            after_seq=after_seq,
            limit=limit,
        )
    except Exception as exc:  # noqa: BLE001
        _raise_http(exc)


@router.get("/books/{novel_id}/scopes/thread/{thread_key}/events")
async def get_thread_scope_events(
    novel_id: str,
    thread_key: str,
    after_seq: int = Query(default=0, ge=0),
    limit: int = Query(default=sync_service.DEFAULT_EVENT_PAGE_LIMIT, ge=1),
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    user_id = _user_id(user)
    try:
        return await sync_service.read_thread_scope_events_page(
            db,
            user_id=user_id,
            novel_id=novel_id,
            thread_key=thread_key,
            after_seq=after_seq,
            limit=limit,
        )
    except Exception as exc:  # noqa: BLE001
        _raise_http(exc)


@router.get("/books/{novel_id}/scopes/events")
async def get_book_scope_dataset(
    novel_id: str,
    cursors: str | None = Query(default=None),
    limit: int = Query(default=sync_service.DEFAULT_EVENT_PAGE_LIMIT, ge=1),
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """2.5：按 book 聚合 user/book/全部 thread scope 的版本与事件（多路复用数据集）。"""
    user_id = _user_id(user)
    parsed = _json_query("cursors", cursors)
    try:
        return await sync_service.read_book_scope_dataset(
            db,
            user_id=user_id,
            novel_id=novel_id,
            cursors=parsed,
            limit=limit,
        )
    except Exception as exc:  # noqa: BLE001
        _raise_http(exc)


# ── follow SSE ──────────────────────────────────────────────────────


async def _sse_from_frames(
    frames: AsyncIterator[dict[str, Any]],
) -> AsyncIterator[str]:
    """帧生成器 -> SSE 文本生成器；用 aclosing 保证断连时关闭内层生成器。"""
    async with aclosing(frames) as iterator:
        async for frame in iterator:
            yield contract.sse_encode_frame(frame)


@router.get("/books/{novel_id}/threads/{thread_key}/follow")
async def follow_thread_events(
    novel_id: str,
    thread_key: str,
    session_id: str | None = Query(default=None),
    after_seq: int = Query(default=0, ge=0),
    scope_cursors: str | None = Query(default=None),
    limit: int = Query(default=sync_service.DEFAULT_EVENT_PAGE_LIMIT, ge=1),
    include_transient: bool = Query(default=True),
    user: dict = Depends(get_current_user),
):
    """SSE：订阅会话 durable 事件（可选附带 user/book/thread scope 事件）。

    * ``after_seq`` 是已消费的会话游标（exclusive）；重连时带回最后消费值即可
      不重不漏补齐（暂态帧不在 durable 事件流里，也不推进游标）。
    * ``scope_cursors`` 传入（JSON 对象）即在同一流附带给定的 scope：缺省键
      从 0 开始（推荐值取自 snapshot 的 ``scope_cursors`` / overview 的
      ``scope_cursors``）。省略该参数则只跟会话。
     * ``session_id`` 省略时在连接建立时解析为线程 current session 并固定；
      流中 current_session 变化不会自动换流（客户端按 scope 事件重新取快照）。
     * ``include_transient`` 默认 true：额外转发进程内暂态帧
       ``event: transient``；它们不占 durable ``session_seq``、不进
       events(after)/snapshot，也不改变游标。``include_transient=false`` 时
       只发 durable 事件与心跳。
     * 断连仅结束只读轮询；不写 run/queue/终态（本路由没有该写路径）。
    """
    user_id = _user_id(user)
    parsed_cursors = _json_query("scope_cursors", scope_cursors)
    try:
        normalized_cursors = sync_service.normalize_thread_scope_cursors(
            parsed_cursors
        )
        # 参数先校验（400），再做归属校验（404），避免流已开始才报错。
        sync_service.check_limit(limit)
    except sync_service.SyncParamError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    try:
        async with db_module.async_session() as db:
            resolved_session_id = await sync_service.resolve_follow_session_id(
                db,
                user_id=user_id,
                novel_id=novel_id,
                thread_key=thread_key,
                session_id=session_id,
            )
    except Exception as exc:  # noqa: BLE001
        _raise_http(exc)

    frames = sync_service.follow_thread_frames(
        user_id=user_id,
        novel_id=novel_id,
        thread_key=thread_key,
        session_id=resolved_session_id,
        after_seq=after_seq,
        scope_cursors=normalized_cursors,
        limit=limit,
        include_transient=include_transient,
    )
    return StreamingResponse(
        _sse_from_frames(frames),
        media_type="text/event-stream",
        headers=dict(SSE_HEADERS),
    )


__all__ = [
    "SSE_HEADERS",
    "context_capacity_provider",
    "router",
]
