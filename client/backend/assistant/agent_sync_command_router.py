"""c-agent-client-sync 2.3：``/api/assistant/v2`` 命令写侧 HTTP 入口。

端点
----

- ``POST /api/assistant/v2/commands``
  统一命令信封：

  ``{command_id?, request_id?, command_type|type, payload}``

  - ``command_id`` 是幂等键。省略时：有 ``request_id`` 则用
    ``derive_command_id(user_id, request_id)`` 的确定性映射（同一用户同一
    request 重试安全，用户之间不互相占用）；两者都没有时服务端生成一次性
    id（返回在收据里，客户端需保存才能安全重试）。
  - ``request_id`` 对应提交回显 id。``submit_input`` 会注入
    ``payload.request_id``；若 payload 与信封都带但不同 → 422。其它命令只在
    本次响应回显信封 request_id，不进入规范化 payload。
  - ``command_type`` 与 ``type`` 等价，均可为命令别名（``/new``、``/compact``、
    ``/auth``）；入库/收据的 ``command_type`` 为规范名。两者同时给且规范名
    不一致 → 422。
  - 同一 id 同用户/类型/规范化载荷重放：返回首次落库原收据
    ``replayed=true``，不重复副作用；不同用户/类型/载荷 → 409
    ``command_conflict``。已占位未完成/写锁竞争 → 409
    ``command_in_progress``（``retryable=true``，用同一 id 重试）。
  - ``adopt_artifact`` 已接真实 artifact/write-effect 服务：同命令写世界设定 +
    effect + adopted 状态 + 事件；失败/不存在的产物不伪造成功。``/compact`` 已接
    真实压缩：空闲线程执行并落 durable compaction/用量，命令与回执不进消息历史。
- ``GET /api/assistant/v2/commands/{command_id}``
  读取本人已落库的原接受收据（不是重新执行）；进行中占位 → 409
  ``command_in_progress``；不存在/非本人 → 404。
- ``GET /api/assistant/v2/requests/{request_id}``
  当前只读映射：``request_id → inbox_id → run_id → message_id →
  assistant_message_id``，随 run 出队/assistant message 生成补齐；不存在/非
  本人 → 404。``message_id`` 是持久 user message（绝不返回临时/编造 id）。

错误体统一 ``{ok:false, code, message, details, retryable}``：参数/命令载荷
校验 422；未登录 401；不存在/跨用户 404；状态/幂等/进行中/deferred 冲突
409；SQLite/存储临时不可用 503。所有写仅在 dispatch_command 同一事务内完成，
HTTP 断开不会取消 run 或回滚已提交命令。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from fastapi import APIRouter, Body, Depends
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from assistant import agent_approval_service as approval_service
from assistant import agent_book_cleanup_service as book_cleanup_service
from assistant import agent_command_service as command_service
from assistant import agent_interaction_service as interaction_service
from assistant import agent_question_service as question_service
from assistant import agent_queue_service as queue_service
from assistant import agent_repository as repo
from assistant import agent_sync_command_service as command_http_service
from assistant import agent_write_effect_service as effect_service
from auth_local.middleware import get_current_user
from db import get_db

router = APIRouter(prefix="/api/assistant/v2", tags=["assistant-sync-commands"])

#: 领域异常 → 稳定错误 code（有 ``.code`` 的异常优先用类上的 code）。
_EXCEPTION_CODES: dict[type[BaseException], str] = {
    repo.AgentNotFoundError: "not_found",
    repo.SessionUnavailableError: "session_unavailable",
    repo.CurrentSessionConflictError: "current_session_conflict",
    repo.ActiveRunExistsError: "active_run_exists",
    repo.RunStatusConflictError: "run_status_conflict",
    repo.InboxStatusConflictError: "inbox_status_conflict",
    repo.InboxRequestConflictError: "request_conflict",
    repo.ScopeVersionConflictError: "scope_version_conflict",
    repo.QueueStateConflictError: "queue_state_conflict",
    repo.SequenceAllocationError: "sequence_allocation_failed",
    repo.AgentConflictError: "conflict",
    repo.AgentRepositoryError: "repository_error",
    approval_service.ApprovalNotFoundError: "approval_not_found",
    approval_service.ApprovalOwnershipError: "approval_ownership_conflict",
    approval_service.ApprovalValidationError: "invalid_approval_payload",
    approval_service.ApprovalConflictError: "approval_conflict",
    approval_service.ApprovalRunInactiveError: "approval_run_inactive",
    approval_service.ApprovalStateConflictError: "approval_state_conflict",
    approval_service.LegacyApprovalReadOnlyError: "legacy_approval_readonly",
    approval_service.ApprovalServiceError: "approval_error",
    interaction_service.InteractionNotFoundError: "interaction_not_found",
    interaction_service.InteractionServiceError: "interaction_error",
    question_service.QuestionNotFoundError: "question_not_found",
    question_service.QuestionStateConflictError: "question_state_conflict",
    question_service.QuestionRevisionConflictError: "question_revision_conflict",
    question_service.QuestionValidationError: "invalid_question_payload",
    question_service.QuestionServiceError: "question_error",
    book_cleanup_service.SessionClearNotFoundError: "session_not_found",
    book_cleanup_service.SessionClearError: "session_clear_error",
    book_cleanup_service.BookCleanupError: "book_cleanup_error",
    effect_service.WriteEffectError: "write_effect_error",
    queue_service.QueueServiceError: "queue_error",
    command_service.CommandError: "command_error",
}

#: 可用同一 command id 稍后重试的错误（HTTP 409/503 + Retry-After）。
_RETRYABLE_CODES = frozenset(
    {
        "command_in_progress",
        "queue_busy",
        "maintenance_fence_active",
        "account_cleanup_blocked",
        "account_command_pending",
        "interaction_command_pending",
        "command_store_unavailable",
        "storage_unavailable",
    }
)


def _user_id(user: Any) -> str:
    uid = user.get("id") if isinstance(user, Mapping) else None
    if not isinstance(uid, str) or not uid:
        from fastapi import HTTPException

        raise HTTPException(status_code=401, detail="未登录")
    return uid


def _validate_optional_id(name: str, value: Any, *, code: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value or len(value) > 64:
        raise command_service.CommandValidationError(
            f"{name} 必须是 1..64 字符的字符串", code=code
        )
    return value


def _parse_envelope(body: Any, *, user_id: str) -> dict[str, Any]:
    """校验 HTTP 信封并解析 command_id/request_id/规范 command_type/payload。"""
    if not isinstance(body, Mapping):
        raise command_service.CommandValidationError(
            "请求体必须是 JSON 对象", code="invalid_request_body"
        )
    raw_command_type = body.get("command_type")
    raw_type = body.get("type")
    if raw_command_type is not None and raw_type is not None:
        left = command_service.COMMAND_ALIASES.get(raw_command_type, raw_command_type)
        right = command_service.COMMAND_ALIASES.get(raw_type, raw_type)
        if left != right:
            raise command_service.CommandValidationError(
                "command_type 与 type 不一致", code="command_type_conflict"
            )
        raw_command_type = left
    if raw_command_type is None:
        raw_command_type = raw_type
    if not isinstance(raw_command_type, str) or not raw_command_type:
        raise command_service.CommandValidationError(
            "缺少字段 command_type（或 type）", code="missing_command_type"
        )
    command_type = command_service.COMMAND_ALIASES.get(
        raw_command_type, raw_command_type
    )

    command_id = _validate_optional_id(
        "command_id", body.get("command_id"), code="invalid_command_id"
    )
    request_id = _validate_optional_id(
        "request_id", body.get("request_id"), code="invalid_request_id"
    )
    payload = body.get("payload")
    if payload is None:
        payload = {}

    effective_request_id: str | None = request_id
    if command_type == command_service.COMMAND_SUBMIT_INPUT and isinstance(
        payload, Mapping
    ):
        payload = dict(payload)
        payload_request_id = payload.get("request_id")
        if request_id is not None:
            if (
                payload_request_id is not None
                and payload_request_id != request_id
            ):
                raise command_service.CommandValidationError(
                    "request_id 与 payload.request_id 不一致",
                    code="request_id_conflict",
                )
            payload["request_id"] = request_id
        elif isinstance(payload_request_id, str) and payload_request_id:
            effective_request_id = payload_request_id

    if command_id is None:
        if effective_request_id:
            command_id = command_http_service.derive_command_id(
                user_id, effective_request_id
            )
        else:
            command_id = command_service.new_command_id()

    return {
        "command_id": command_id,
        "request_id": request_id,
        "effective_request_id": effective_request_id,
        "command_type": command_type,
        "payload": payload,
    }


def _error_code(exc: BaseException) -> str:
    code = getattr(exc, "code", None)
    if isinstance(code, str) and code:
        return code
    for cls in type(exc).__mro__:
        mapped = _EXCEPTION_CODES.get(cls)
        if mapped is not None:
            return mapped
    if isinstance(exc, SQLAlchemyError):
        return "command_store_unavailable"
    return type(exc).__name__


def _error_status(exc: BaseException) -> int:
    if isinstance(
        exc,
        (command_service.CommandValidationError, question_service.QuestionValidationError),
    ):
        return 422
    if isinstance(exc, SQLAlchemyError):
        return 503
    if isinstance(
        exc, (repo.AgentNotFoundError, question_service.QuestionNotFoundError)
    ):
        return 404
    if isinstance(exc, ValueError):
        return 422
    if isinstance(
        exc,
        (
            command_service.CommandError,
            repo.AgentRepositoryError,
            approval_service.ApprovalServiceError,
            interaction_service.InteractionServiceError,
            question_service.QuestionServiceError,
            book_cleanup_service.BookCleanupError,
            effect_service.WriteEffectError,
            queue_service.QueueServiceError,
        ),
    ):
        return 409
    if isinstance(exc, OSError):
        return 503
    return 500


def _error_response(exc: BaseException) -> JSONResponse:
    status = _error_status(exc)
    if status == 500:  # pragma: no cover - 未识别错误由路由重新抛出
        raise exc
    body = command_service.command_error_to_dict(exc)
    body["ok"] = False
    body["code"] = _error_code(exc)
    body["message"] = str(exc) or str(body.get("message") or body["code"])
    details = body.get("details")
    details = dict(details) if isinstance(details, Mapping) else {}
    retryable = body["code"] in _RETRYABLE_CODES or status == 503
    if retryable:
        details.setdefault("retryable", True)
    body["details"] = details
    body["retryable"] = retryable
    if status == 503:
        body["code"] = "command_store_unavailable"
        body["message"] = "命令存储暂时不可用，请稍后使用同一 command id 重试。"
        retryable = True
    headers = {"Retry-After": "1"} if retryable else None
    return JSONResponse(
        status_code=status,
        content=jsonable_encoder(body),
        headers=headers,
    )


async def _rollback_quietly(db: AsyncSession) -> None:
    try:
        await db.rollback()
    except Exception:  # noqa: BLE001 - 回滚失败不覆盖原始错误
        pass


def _not_found(code: str, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=404,
        content={
            "ok": False,
            "code": code,
            "message": message,
            "details": {},
            "retryable": False,
        },
    )


@router.post("/commands")
async def post_command(
    body: Any = Body(default=None),
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """统一命令入口：幂等分发 + 接受收据（不自动取消/回滚在途 run）。"""
    user_id = _user_id(user)
    try:
        envelope = _parse_envelope(body, user_id=user_id)
    except Exception as exc:  # noqa: BLE001 - 仅领域/参数错误映射，其余重抛
        if isinstance(exc, (command_service.CommandError, ValueError)):
            return _error_response(exc)
        raise
    try:
        receipt = await command_service.dispatch_command(
            db,
            command_id=envelope["command_id"],
            user_id=user_id,
            command_type=envelope["command_type"],
            payload=envelope["payload"],
            receipt_request_id=envelope["request_id"],
        )
        await db.commit()
    except Exception as exc:  # noqa: BLE001 - 显式回滚后按领域错误映射
        await _rollback_quietly(db)
        if isinstance(
            exc,
            (
                command_service.CommandError,
                repo.AgentRepositoryError,
                approval_service.ApprovalServiceError,
                interaction_service.InteractionServiceError,
                question_service.QuestionServiceError,
                book_cleanup_service.BookCleanupError,
                effect_service.WriteEffectError,
                queue_service.QueueServiceError,
                ValueError,
                SQLAlchemyError,
            ),
        ):
            return _error_response(exc)
        raise
    return command_http_service.receipt_document(
        receipt, envelope_request_id=envelope["request_id"]
    )


@router.get("/commands/{command_id}")
async def get_command(
    command_id: str,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """读取本人已落库的原接受收据（不重新执行；不返回其它用户命令）。"""
    user_id = _user_id(user)
    try:
        document = await command_http_service.read_command_receipt(
            db, user_id=user_id, command_id=command_id
        )
    except Exception as exc:  # noqa: BLE001
        if isinstance(
            exc,
            (
                command_service.CommandError,
                repo.AgentRepositoryError,
                ValueError,
                SQLAlchemyError,
            ),
        ):
            return _error_response(exc)
        raise
    if document is None:
        return _not_found(
            "command_not_found", "命令不存在或不属于当前用户"
        )
    return document


@router.get("/requests/{request_id}")
async def get_request_mapping(
    request_id: str,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """当前 requestId→inboxId→runId→messageId→assistantMessageId 只读映射。"""
    user_id = _user_id(user)
    try:
        document = await command_http_service.get_request_mapping(
            db, user_id=user_id, request_id=request_id
        )
    except Exception as exc:  # noqa: BLE001
        if isinstance(
            exc,
            (
                command_service.CommandError,
                repo.AgentRepositoryError,
                ValueError,
                SQLAlchemyError,
            ),
        ):
            return _error_response(exc)
        raise
    if document is None:
        return _not_found(
            "request_not_found", "请求不存在或不属于当前用户"
        )
    return document


__all__ = ["router"]
