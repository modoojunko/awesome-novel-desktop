"""本地后端受控账号 HTTP 入口（c-agent-runtime-sqlite 3.7）。

路由挂在 ``/api/auth/account``：

- ``POST /logout`` / ``POST /switch``：显式登出/换号（先 fence → 取消 run →
  队列 ``held_after_logout`` → 释放 fence；保留历史/记忆/决策/画像/作品）。
  可选 ``command_id`` 走幂等命令回执。
- ``POST /delete``：显式产生持久 ``deleted`` 信号（需现有登录鉴权），随后
  fence → 取消 run → 清空队列/快照 → 账号清理矩阵 → 成功才 ``done``。
- ``GET /state?user_id=…``：读取无对话内容的生命周期状态（普通登录失效
  后也可读）。``GET /states`` 列出全部保留的 deleted 状态供重启后重放。
- ``POST /cleanup`` / ``POST /cleanup/retry``：对已有 ``deleted`` 状态执行/
  重试清理（不要求普通登录仍有效——显式 deleted 状态本身是清理依据）。
- ``GET /cleanup/ack?user_id=…``：清理成功（``done``）的幂等重放凭据；未
  done 返回 ``ack=None``，客户端不得据此显示“已清理”。

普通 401/会话过期/配对失败不经过本路由，也不会创建 deleted（见
``auth_local.service.browser_auth``）。
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Body, Depends, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from assistant import agent_account_service as account_service
from assistant import agent_command_service as command_service
from assistant.agent_repository import AgentRepositoryError
from auth_local.middleware import get_current_user
from auth_local.service import (
    clear_deleted_account_login_credentials,
    get_local_config,
)
from db import get_db

logger = logging.getLogger("auth_local.account")

router = APIRouter(prefix="/account", tags=["account"])

SOURCE_ACCOUNT_DELETE_COMMAND = "account_delete_command"


class AccountCommandIn(BaseModel):
    command_id: str | None = Field(default=None, min_length=1, max_length=64)


class AccountDeleteIn(BaseModel):
    command_id: str | None = Field(default=None, min_length=1, max_length=64)
    signal_version: int | None = Field(default=None, ge=0)


class AccountCleanupIn(BaseModel):
    user_id: str | None = Field(default=None, min_length=1, max_length=64)
    command_id: str | None = Field(default=None, min_length=1, max_length=64)


def _configured_username() -> str:
    try:
        return str(get_local_config().get("username") or "")
    except Exception:  # noqa: BLE001 — 旧/损坏 config 视为无当前账号
        return ""


def _error_response(exc: BaseException) -> JSONResponse:
    if isinstance(exc, SQLAlchemyError):
        logger.warning("event=account_http.db_unavailable error=%s", exc)
        return JSONResponse(
            status_code=503,
            content={
                "ok": False,
                "code": "account_state_unavailable",
                "message": "账号状态存储尚未就绪（旧库可能尚未迁移），请稍后重试。",
            },
        )
    if isinstance(exc, ValueError) and not isinstance(
        exc, command_service.CommandValidationError
    ):
        return JSONResponse(
            status_code=422,
            content={
                "ok": False,
                "code": "invalid_request",
                "message": str(exc),
            },
        )
    body = command_service.command_error_to_dict(exc)
    if isinstance(
        exc, command_service.CommandValidationError
    ):
        status = 422
    else:
        status = 409
    logger.info(
        "event=account_http.rejected code=%s status=%s user=%s",
        body.get("code"),
        status,
        getattr(exc, "user_id", None),
    )
    return JSONResponse(status_code=status, content=body)


def _state_summary(state: dict[str, Any] | None) -> dict[str, Any]:
    if not state:
        return {
            "deleted": False,
            "cleanup_status": None,
            "cleanup_attempts": 0,
            "last_error": None,
            "signal_version": 0,
            "deleted_at": None,
            "needs_cleanup": False,
            "cleanup_done": False,
        }
    return {
        "deleted": bool(state.get("deleted")),
        "cleanup_status": state.get("cleanup_status"),
        "cleanup_attempts": int(state.get("cleanup_attempts") or 0),
        "last_error": state.get("last_error"),
        "signal_version": int(state.get("signal_version") or 0),
        "deleted_at": state.get("deleted_at"),
        "needs_cleanup": bool(state.get("needs_cleanup")),
        "cleanup_done": bool(state.get("cleanup_done")),
    }


def _logout_response(
    result_doc: dict[str, Any],
    state: dict[str, Any] | None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {"ok": True}
    payload.update(result_doc)
    payload["replayed"] = bool(result_doc.get("replayed", False))
    payload["result"] = result_doc
    payload["account_state"] = state
    payload.update(_state_summary(state))
    return payload


def _cleanup_response(
    *,
    action: str,
    user_id: str,
    result_doc: dict[str, Any],
    state: dict[str, Any] | None,
    replayed: bool = False,
    command_id: str | None = None,
    persisted: bool = True,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "ok": True,
        "action": action,
        "user_id": user_id,
        "deleted": True,
        "deleted_at": result_doc.get("deleted_at")
        or (state.get("deleted_at") if state else None),
        "cleanup_status": result_doc.get("cleanup_status"),
        "cleanup_attempts": int(result_doc.get("cleanup_attempts") or 0),
        "last_error": result_doc.get("last_error"),
        "signal_version": int(result_doc.get("signal_version") or 0),
        "failed": bool(result_doc.get("failed")),
        "error": result_doc.get("error"),
        "performed": bool(result_doc.get("performed")),
        "deleted_counts": dict(result_doc.get("deleted_counts") or {}),
        "cancelled_run_ids": list(result_doc.get("cancelled_run_ids") or []),
        "cancelled_approval_ids": list(
            result_doc.get("cancelled_approval_ids") or []
        ),
        "cleared_item_ids": list(result_doc.get("cleared_item_ids") or []),
        "fence_id": result_doc.get("fence_id"),
        "fence_generation": result_doc.get("fence_generation"),
        "command_id": command_id or result_doc.get("command_id"),
        "replayed": bool(replayed or result_doc.get("replayed", False)),
        "persisted": bool(persisted),
        "result": result_doc,
        "cleanup": result_doc,
        "account_state": state,
    }
    state_summary = _state_summary(state)
    payload["cleanup_done"] = bool(state_summary["cleanup_done"])
    payload["needs_cleanup"] = bool(state_summary["needs_cleanup"])
    return payload


async def _read_state(
    db: AsyncSession, user_id: str
) -> dict[str, Any] | None:
    view = await account_service.get_account_state_view(db, user_id)
    return view.to_dict() if view is not None else None


async def _run_logout_request(
    db: AsyncSession,
    *,
    user_id: str,
    reason: str,
    command_id: str | None,
) -> dict[str, Any] | JSONResponse:
    try:
        if reason == "logout":
            result = await account_service.account_logout(
                db, user_id=user_id, command_id=command_id
            )
        else:
            result = await account_service.account_switch(
                db, user_id=user_id, command_id=command_id
            )
        await db.commit()
        state = await _read_state(db, user_id)
    except Exception as exc:  # noqa: BLE001 — 统一映射领域/DB 错误
        if isinstance(exc, (AgentRepositoryError, ValueError, SQLAlchemyError)):
            await db.rollback()
            return _error_response(exc)
        raise
    return _logout_response(result.to_dict(), state)


async def _run_cleanup_request(
    db: AsyncSession,
    *,
    user_id: str,
    command_id: str | None,
    retry: bool,
    action: str,
) -> dict[str, Any] | JSONResponse:
    try:
        state = await account_service.get_account_state_view(db, user_id)
        if state is None or not state.deleted:
            return JSONResponse(
                status_code=409,
                content={
                    "ok": False,
                    "code": "account_not_deleted",
                    "message": "该账号没有显式 deleted 状态，无需执行账号清理。",
                },
            )
        if command_id:
            receipt = await command_service.dispatch_command(
                db,
                command_id=command_id,
                user_id=user_id,
                command_type=(
                    command_service.COMMAND_ACCOUNT_CLEANUP_RETRY
                    if retry
                    else command_service.COMMAND_ACCOUNT_CLEANUP
                ),
                payload={},
            )
            result_doc = dict(receipt.result)
            replayed = receipt.replayed
            persisted = receipt.persisted
            used_command_id: str | None = receipt.command_id
        else:
            result = await account_service.run_deleted_cleanup(
                db, user_id=user_id
            )
            result_doc = result.to_dict()
            replayed = False
            persisted = True
            used_command_id = None
        await db.commit()
        after = await _read_state(db, user_id)
    except Exception as exc:  # noqa: BLE001 — 统一映射领域/DB 错误
        if isinstance(exc, (AgentRepositoryError, ValueError, SQLAlchemyError)):
            await db.rollback()
            return _error_response(exc)
        raise
    return _cleanup_response(
        action=action,
        user_id=user_id,
        result_doc=result_doc,
        state=after,
        replayed=replayed,
        command_id=used_command_id,
        persisted=persisted,
    )


@router.post("/logout")
async def api_account_logout(
    body: AccountCommandIn | None = Body(default=None),
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """显式登出：fence → 取消 run → 待处理队列 held_after_logout → 保留历史。"""
    return await _run_logout_request(
        db,
        user_id=str(user["id"]),
        reason="logout",
        command_id=body.command_id if body is not None else None,
    )


@router.post("/switch")
async def api_account_switch(
    body: AccountCommandIn | None = Body(default=None),
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """显式换号：与登出同语义，队列 reason=account_switch。"""
    return await _run_logout_request(
        db,
        user_id=str(user["id"]),
        reason="account_switch",
        command_id=body.command_id if body is not None else None,
    )


@router.post("/delete")
async def api_account_delete(
    body: AccountDeleteIn | None = Body(default=None),
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """显式账号删除入口：先持久 deleted 信号，再执行清理（成功才 done）。"""
    user_id = str(user["id"])
    parsed = body or AccountDeleteIn()
    try:
        await account_service.ensure_deleted_state(
            db,
            user_id=user_id,
            signal_version=parsed.signal_version,
            source=SOURCE_ACCOUNT_DELETE_COMMAND,
        )
        # deleted 信号必须先落盘（再清登录凭据/开始清理）；崩溃/清理失败时
        # 重启与重试入口都能回到同一状态。
        await db.commit()
        credentials_cleared = clear_deleted_account_login_credentials(user_id)
        if parsed.command_id:
            receipt = await command_service.dispatch_command(
                db,
                command_id=parsed.command_id,
                user_id=user_id,
                command_type=command_service.COMMAND_ACCOUNT_CLEANUP,
                payload={},
            )
            result_doc = dict(receipt.result)
            replayed = receipt.replayed
            persisted = receipt.persisted
            used_command_id: str | None = receipt.command_id
        else:
            result = await account_service.run_deleted_cleanup(
                db, user_id=user_id
            )
            result_doc = result.to_dict()
            replayed = False
            persisted = True
            used_command_id = None
        await db.commit()
        after = await _read_state(db, user_id)
    except Exception as exc:  # noqa: BLE001
        if isinstance(exc, (AgentRepositoryError, ValueError, SQLAlchemyError)):
            await db.rollback()
            return _error_response(exc)
        raise
    payload = _cleanup_response(
        action="account_delete",
        user_id=user_id,
        result_doc=result_doc,
        state=after,
        replayed=replayed,
        command_id=used_command_id,
        persisted=persisted,
    )
    payload["local_credentials_cleared"] = credentials_cleared
    payload["signal_source"] = SOURCE_ACCOUNT_DELETE_COMMAND
    return payload


@router.get("/state")
async def api_account_state(
    user_id: str | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
):
    """读取最小账号生命周期/清理状态（无需普通登录仍有效）。"""
    uid = str(user_id or _configured_username() or "")
    if not uid:
        # 无当前身份（S端 deleted 后 config 已清）：一次返回全部 deleted 状态，
        # 方便已清凭据的客户端直接发现待清理账号（等价于 /states 的精简入口）。
        try:
            rows = await account_service.list_deleted_account_states(db)
        except (SQLAlchemyError, ValueError) as exc:
            return _error_response(exc)
        return {
            "ok": True,
            "user_id": None,
            "account_state": None,
            "accounts": [row.to_dict() for row in rows],
            "count": len(rows),
            **_state_summary(None),
        }
    try:
        state = await account_service.read_account_state(db, uid)
    except (SQLAlchemyError, ValueError) as exc:
        return _error_response(exc)
    return {
        "ok": True,
        "user_id": uid,
        "account_state": state,
        **_state_summary(state),
    }


@router.get("/states")
async def api_account_states(
    db: AsyncSession = Depends(get_db),
):
    """列出全部保留的 deleted 状态（本地凭据已清后仍可发现待清理账号）。"""
    try:
        rows = await account_service.list_deleted_account_states(db)
    except (SQLAlchemyError, ValueError) as exc:
        return _error_response(exc)
    return {
        "ok": True,
        "accounts": [row.to_dict() for row in rows],
        "count": len(rows),
    }


@router.post("/cleanup")
async def api_account_cleanup(
    body: AccountCleanupIn | None = Body(default=None),
    db: AsyncSession = Depends(get_db),
):
    """执行已有 deleted 状态的清理（幂等；不要求普通登录仍然有效）。"""
    parsed = body or AccountCleanupIn()
    uid = str(parsed.user_id or _configured_username() or "")
    if not uid:
        return JSONResponse(
            status_code=422,
            content={
                "ok": False,
                "code": "user_id_required",
                "message": "user_id 必填（或当前 config 中仍有账号标识）。",
            },
        )
    return await _run_cleanup_request(
        db,
        user_id=uid,
        command_id=parsed.command_id,
        retry=False,
        action="account_cleanup",
    )


@router.post("/cleanup/retry")
async def api_account_cleanup_retry(
    body: AccountCleanupIn | None = Body(default=None),
    db: AsyncSession = Depends(get_db),
):
    """重试 failed/pending 的 deleted 清理（done 时幂等返回 done）。"""
    parsed = body or AccountCleanupIn()
    uid = str(parsed.user_id or _configured_username() or "")
    if not uid:
        return JSONResponse(
            status_code=422,
            content={
                "ok": False,
                "code": "user_id_required",
                "message": "user_id 必填（或当前 config 中仍有账号标识）。",
            },
        )
    return await _run_cleanup_request(
        db,
        user_id=uid,
        command_id=parsed.command_id,
        retry=True,
        action="account_cleanup_retry",
    )


@router.get("/cleanup/ack")
async def api_account_cleanup_ack(
    user_id: str | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
):
    """清理成功凭据重放：仅 deleted+cleanup_status=done 返回 ack，否则为 null。"""
    uid = str(user_id or _configured_username() or "")
    if not uid:
        return JSONResponse(
            status_code=422,
            content={
                "ok": False,
                "code": "user_id_required",
                "message": "user_id 必填（或当前 config 中仍有账号标识）。",
            },
        )
    try:
        state_view = await account_service.get_account_state_view(db, uid)
        ack = account_service.account_state_ack(state_view)
    except (SQLAlchemyError, ValueError) as exc:
        return _error_response(exc)
    state = state_view.to_dict() if state_view is not None else None
    return {
        "ok": True,
        "user_id": uid,
        "ack": ack,
        "account_state": state,
        **_state_summary(state),
    }


__all__ = [
    "SOURCE_ACCOUNT_DELETE_COMMAND",
    "AccountCleanupIn",
    "AccountCommandIn",
    "AccountDeleteIn",
    "router",
]
