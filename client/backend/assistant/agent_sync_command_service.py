"""c-agent-client-sync 2.3：命令 HTTP 适配的收据文档与 requestId 映射查询。

本模块只做两件事：

1. 把 :class:`assistant.agent_command_service.CommandReceipt`（或
   ``agent_commands`` 已落库的原结果）规范化为 HTTP 收据文档。除 command
   service 原字段外，顶层稳定给出 ``request_id``/``command_id``/
   ``command_type``/``inbox_id``/``run_id``/``message_id``/
   ``assistant_message_id``/``status``/``dispatch`` 以及等价的 ``mapping``
   对象；不存在的关联一律 ``None``，绝不由客户端或本模块编造 id。
2. 只读查询 ``request_id → inbox_id → run_id → user message → assistant
   message`` 的当前映射，供 run 出队/消息生成后补齐客户端本地 echo。

映射语义
--------

- ``submit_input`` 接受收据：``inbox_id`` 是 durable ``agent_inbox`` 行，
  ``message_id`` 是接受时写入的 user message，``run_id`` 在出队前为
  ``None``，出队后通过 ``agent_inbox.run_id``/``agent_runs.inbox_id`` 补齐；
  ``assistant_message_id`` 只在 run 生成 durable assistant text message 后
  才非空（取该 run 最新一条）。
- ``request_id`` 唯一标识一次提交；同一提交换 command id 重放时，
  ``agent_inbox`` 按 request_id 复用原项，映射仍指向同一条 inbox。
- 查询按 ``user_id`` 过滤，别人的 request/inbox/run/message 统一视为不存在
  （HTTP 层 404），不泄漏存在性。
- ``GET /commands/{command_id}`` 读取的是**首次落库的原接受收据**；不会把
  后来生成的 run/assistant message 覆盖进原收据。当前映射请查
  ``GET /requests/{request_id}``。
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from assistant import agent_command_service as command_service
from assistant import agent_repository as repo
from models.agent_runtime import AgentInbox, AgentMessage, AgentRun

MAPPING_FIELDS = (
    "request_id",
    "inbox_id",
    "run_id",
    "message_id",
    "assistant_message_id",
)

#: submit_input 收据 result 内可用的产品限额/等待范围字段。只从服务端原始
#: result 复刻到 HTTP 收据顶层，缺省绝不填默认值或由客户端推断。
RECEIPT_LIMIT_FIELDS = (
    "queue_limit",
    "user_limit",
    "book_limit",
    "wait_reason",
    "wait_scope",
    "limit_kind",
    "limit_value",
    "active_user_runs",
    "active_book_runs",
)


def derive_command_id(user_id: str, request_id: str) -> str:
    """仅传 request_id 时的确定性 command id 映射。

    ``sha256(user_id + NUL + request_id)`` 截到 60 位加 ``req-`` 前缀，总长
    64（与 command_id 上限一致）。相同的 user/request 永远映射到同一 id（重试
    安全），不同用户用同一 request_id 也不会互相占用 command id；但 64 位
    command_id 的重放/冲突语义仍由命令服务按原样校验。
    """
    raw = f"{user_id}\x00{request_id}".encode()
    return "req-" + hashlib.sha256(raw).hexdigest()[:60]


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def _loads_object(text: Any) -> dict[str, Any]:
    if isinstance(text, Mapping):
        return dict(text)
    if not isinstance(text, str):
        return {}
    try:
        parsed = json.loads(text)
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _receipt_request_id(
    result: Mapping[str, Any],
    payload: Mapping[str, Any],
    envelope_request_id: str | None,
) -> str | None:
    for value in (
        result.get("request_id"),
        payload.get("request_id"),
        envelope_request_id,
    ):
        if isinstance(value, str) and value:
            return value
    return None


def build_receipt_document(
    *,
    command_id: str,
    command_type: str,
    user_id: str,
    novel_id: str | None,
    thread_key: str | None,
    session_id: str | None,
    payload: Any,
    result: Any,
    replayed: bool,
    persisted: bool,
    envelope_request_id: str | None = None,
) -> dict[str, Any]:
    """构造稳定 HTTP 收据文档（原 result 原样保留在 ``result``）。"""
    payload_obj = dict(payload) if isinstance(payload, Mapping) else {}
    result_obj = dict(result) if isinstance(result, Mapping) else {}
    dispatch = result_obj.get("dispatch")
    if not isinstance(dispatch, Mapping):
        dispatch = None
    else:
        dispatch = dict(dispatch)

    inbox_id = result_obj.get("inbox_id")
    if inbox_id is None:
        inbox_id = result_obj.get("dispatched_inbox_id")
    if not isinstance(inbox_id, str):
        inbox_id = None
    run_id = result_obj.get("run_id")
    if run_id is None and dispatch is not None:
        run_id = dispatch.get("run_id")
    if not isinstance(run_id, str):
        run_id = None
    message_id = result_obj.get("message_id")
    if message_id is None:
        message_id = result_obj.get("receipt_message_id")
    if not isinstance(message_id, str):
        message_id = None
    assistant_message_id = result_obj.get("assistant_message_id")
    if not isinstance(assistant_message_id, str):
        assistant_message_id = None
    request_id = _receipt_request_id(result_obj, payload_obj, envelope_request_id)
    status = result_obj.get("status")
    if not isinstance(status, str):
        status = None
    status_reason = result_obj.get("status_reason")
    if not isinstance(status_reason, str):
        status_reason = None

    # 收据行自身的作用域（session_id 对 continue_session/clear/new 结构命令
    # 按命令服务约定留空）；扁平字段允许用 result 里的实际目标补齐，便于
    # 客户端直接读取，但不覆盖 scope 的“命令行归属”含义。
    effective_novel_id = novel_id or result_obj.get("novel_id")
    effective_thread_key = thread_key or result_obj.get("thread_key")
    effective_session_id = session_id or result_obj.get("session_id")
    scope = {
        "novel_id": effective_novel_id,
        "thread_key": effective_thread_key,
        "session_id": effective_session_id,
    }
    document: dict[str, Any] = {
        "ok": True,
        "command_id": command_id,
        "request_id": request_id,
        "command_type": command_type,
        "type": command_type,
        "user_id": user_id,
        "scope": scope,
        "novel_id": effective_novel_id,
        "thread_key": effective_thread_key,
        "session_id": effective_session_id,
        "payload": payload_obj,
        "result": result_obj,
        "replayed": bool(replayed),
        "persisted": bool(persisted),
        "inbox_id": inbox_id,
        "run_id": run_id,
        "message_id": message_id,
        "assistant_message_id": assistant_message_id,
        "status": status,
        "status_reason": status_reason,
        "dispatch": dispatch,
        "outcome": result_obj.get("outcome"),
        "applied": bool(result_obj.get("applied", False)),
    }
    document["mapping"] = {name: document[name] for name in MAPPING_FIELDS}
    for name in RECEIPT_LIMIT_FIELDS:
        if name not in result_obj:
            continue
        value = result_obj[name]
        if isinstance(value, bool):
            continue
        if isinstance(value, (int, str)) and value != "":
            document[name] = value
    return document


def receipt_document(
    receipt: command_service.CommandReceipt,
    *,
    envelope_request_id: str | None = None,
) -> dict[str, Any]:
    """把 ``CommandReceipt`` 转成 HTTP 文档（另带 envelope 的 request_id 回显）。"""
    return build_receipt_document(
        command_id=receipt.command_id,
        command_type=receipt.command_type,
        user_id=receipt.user_id,
        novel_id=receipt.novel_id,
        thread_key=receipt.thread_key,
        session_id=receipt.session_id,
        payload=receipt.payload,
        result=receipt.result,
        replayed=receipt.replayed,
        persisted=receipt.persisted,
        envelope_request_id=envelope_request_id,
    )


async def read_command_receipt(
    db: AsyncSession, *, user_id: str, command_id: str
) -> dict[str, Any] | None:
    """读取已落库命令的原接受收据（按 user 过滤；不存在/非本人返回 None）。"""
    row = await repo.get_command(db, command_id, user_id=user_id)
    if row is None:
        return None
    if row.result_json is None:
        raise command_service.CommandInProgressError(
            f"命令 {command_id} 已占位但结果尚未写入，请稍后使用同一 command id 重试。"
        )
    try:
        result = json.loads(row.result_json)
    except (TypeError, ValueError) as exc:
        raise command_service.CommandError(
            f"命令 {command_id} 的结果不是合法 JSON"
        ) from exc
    if not isinstance(result, dict):
        raise command_service.CommandError(f"命令 {command_id} 的结果格式非法")
    payload = _loads_object(row.payload_json)
    return build_receipt_document(
        command_id=row.command_id,
        command_type=row.type,
        user_id=row.user_id,
        novel_id=row.novel_id,
        thread_key=row.thread_key,
        session_id=row.session_id,
        payload=payload,
        result=result,
        replayed=True,
        persisted=True,
    )


async def _find_request_user_message(
    db: AsyncSession, inbox: AgentInbox
) -> AgentMessage | None:
    """找该 request 的 durable user message（按 payload.request_id，不按时间猜）。"""
    rows = (
        await db.scalars(
            select(AgentMessage)
            .where(
                AgentMessage.session_id == inbox.session_id,
                AgentMessage.role == "user",
            )
            .order_by(AgentMessage.seq.asc())
        )
    ).all()
    for row in rows:
        payload = _loads_object(row.payload_json)
        if payload.get("request_id") == inbox.request_id:
            return row
    return None


async def _find_assistant_message(
    db: AsyncSession, *, run: AgentRun, session_id: str
) -> AgentMessage | None:
    """取该 run 已持久化的最新一条 assistant 文本消息（未生成则 None）。"""
    stmt = (
        select(AgentMessage)
        .where(
            AgentMessage.run_id == run.id,
            AgentMessage.session_id == session_id,
            AgentMessage.role == "assistant",
            AgentMessage.kind == "text",
        )
        .order_by(AgentMessage.seq.desc())
        .limit(1)
    )
    return (await db.scalars(stmt)).first()


async def get_request_mapping(
    db: AsyncSession, *, user_id: str, request_id: str
) -> dict[str, Any] | None:
    """按 request_id 查当前映射；不存在/不属于当前用户返回 None（HTTP 404）。"""
    inbox = await repo.get_inbox_by_request_id(db, request_id, user_id=user_id)
    if inbox is None:
        return None
    run: AgentRun | None = None
    if inbox.run_id:
        run = await repo.get_run(db, inbox.run_id, user_id=user_id)
    if run is None:
        run = (
            await db.scalars(
                select(AgentRun)
                .where(
                    AgentRun.inbox_id == inbox.id,
                    AgentRun.user_id == user_id,
                    AgentRun.session_id == inbox.session_id,
                )
                .order_by(AgentRun.started_at.asc())
                .limit(1)
            )
        ).first()

    user_message = await _find_request_user_message(db, inbox)
    assistant_message: AgentMessage | None = None
    if run is not None:
        assistant_message = await _find_assistant_message(
            db, run=run, session_id=inbox.session_id
        )

    command_id: str | None = None
    if user_message is not None:
        message_payload = _loads_object(user_message.payload_json)
        value = message_payload.get("command_id")
        if isinstance(value, str) and value:
            command_id = value

    inbox_status = inbox.status
    inbox_reason = inbox.status_reason
    run_status = run.status if run is not None else None
    run_reason = run.status_reason if run is not None else None
    current_status = run_status if run is not None else inbox_status
    current_reason = run_reason if run is not None else inbox_reason

    mapping = {
        "request_id": inbox.request_id,
        "inbox_id": inbox.id,
        "run_id": run.id if run is not None else None,
        "message_id": user_message.id if user_message is not None else None,
        "assistant_message_id": (
            assistant_message.id if assistant_message is not None else None
        ),
    }
    document: dict[str, Any] = {
        "ok": True,
        "request_id": inbox.request_id,
        "command_id": command_id,
        "inbox_id": inbox.id,
        "run_id": mapping["run_id"],
        "message_id": mapping["message_id"],
        "assistant_message_id": mapping["assistant_message_id"],
        "status": current_status,
        "status_reason": current_reason,
        "inbox_status": inbox_status,
        "inbox_status_reason": inbox_reason,
        "run_status": run_status,
        "run_status_reason": run_reason,
        "novel_id": inbox.novel_id,
        "thread_key": inbox.thread_key,
        "session_id": inbox.session_id,
        "inbox": {
            "id": inbox.id,
            "request_id": inbox.request_id,
            "novel_id": inbox.novel_id,
            "thread_key": inbox.thread_key,
            "session_id": inbox.session_id,
            "status": inbox.status,
            "status_reason": inbox.status_reason,
            "position": int(inbox.position or 0),
            "run_id": inbox.run_id,
            "created_at": _iso(inbox.created_at),
            "updated_at": _iso(inbox.updated_at),
            "consumed_at": _iso(inbox.consumed_at),
        },
        "run": (
            {
                "id": run.id,
                "status": run.status,
                "status_reason": run.status_reason,
                "inbox_id": run.inbox_id,
                "session_id": run.session_id,
                "started_at": _iso(run.started_at),
                "ended_at": _iso(run.ended_at),
            }
            if run is not None
            else None
        ),
        "assistant_message": (
            {
                "id": assistant_message.id,
                "seq": assistant_message.seq,
                "status": assistant_message.status,
                "created_at": _iso(assistant_message.created_at),
            }
            if assistant_message is not None
            else None
        ),
        "mapping": mapping,
    }
    return document


__all__ = [
    "MAPPING_FIELDS",
    "RECEIPT_LIMIT_FIELDS",
    "build_receipt_document",
    "derive_command_id",
    "get_request_mapping",
    "read_command_receipt",
    "receipt_document",
]
