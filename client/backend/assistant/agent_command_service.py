r"""c-agent-runtime-sqlite 1.4：统一命令分发与幂等键。

本模块是助手域控制命令的**唯一分发入口**。它只做命令校验、幂等占位、
作用域解析与既有服务的编排；不重复实现队列/审批/交互/账号/清理的业务
状态机，也不直接读写任何文件型 JSONL 存储。

命令信封
--------

``dispatch_command(db, *, command_id, user_id, command_type, payload, now=None,
limits=None, receipt_request_id=None) -> CommandReceipt``

- ``command_id``：客户端生成的稳定幂等键（1..64 字符）。同一个 id 必须携带
  相同的用户、命令类型、规范化 payload 与作用域；重放返回首次落库的结果，
  不重复执行副作用；任一不同抛 :class:`CommandConflictError`。
- ``user_id``：命令归属账号；所有目标查询都用它做归属校验，绝不把其它
  用户的 run/审批/交互/队列项当成本人的。
- ``command_type``：见下方命令矩阵。``/new``、``/compact``、``/auth`` 三个
  别名会规范化成 ``new``/``compact``/``auth`` 后入库。
- ``payload``：JSON 对象。作用域 id（``novel_id``/``thread_key``/
  ``session_id``）属于 payload 的一部分（记录型命令由目标记录解析）。
  ``agent_commands`` 的 ``novel_id``/``thread_key``/``session_id`` 列由
  payload 或目标记录**确定性**推导，因此同 payload 必同作用域，不同作用域
  必不同 payload；重放时还会复核仍可解析到的记录作用域。线程结构命令
  （``continue_session``/``clear_archived_session``）的 ``session_id`` 列留空
  （目标会话在 payload 里），作用域落在 thread 上，避免清空归档会话时把
  结构命令自己的幂等回执按 session 范围抹掉；迟到的新命令仍按清空守卫
  拒绝。会话内容/业务命令（submit_input 等）仍按 session 归属被清空删除。
- 所有函数只 ``flush``，**不 commit**。调用方用同一个 :class:`AsyncSession`
  提交，命令占位、业务写入、事件与结果在同一事务里一起生效或一起回滚。

幂等 / 事务语义
---------------

1. 先做纯内存的 payload 规范化与校验（非法 payload 不写任何行）。
2. 先查 ``agent_commands``：命中则校验用户/类型/payload（以及可解析的
   作用域）后直接返回已存结果（``replayed=True``），不再调用业务服务。
   已占位但结果尚未写入 → :class:`CommandInProgressError`（可重试同一 id）。
3. 新命令在**同一个 SAVEPOINT** 内完成 ``claim_command``（唯一约束 + 写锁）
   → 业务服务 → ``complete_command``；本仓 SQLite 驱动下 SAVEPOINT 是占位
   与业务写入的实际原子边界。
4. 业务服务抛错/校验失败/deferred 时 SAVEPOINT 回滚，占位与业务写入一并
   消失；失败不残留占位，条件满足后同一 command id 可重试。
5. 并发重复点击同一 command id：一个事务持锁执行，另一个等待锁；若等待
   超时/快照冲突则得到可重试的 :class:`CommandInProgressError`，拿同一 id
   再调用即读到已提交原结果（``replayed=True``），全程只有一个执行。
   不同 command id 的并发由既有服务自身的队列/审批/fence CAS 与线程级
   唯一约束拒绝或排队，不在这里另造锁。

失败 / 延迟
-----------

- 业务前置条件拒绝沿用既有服务异常（它们已带稳定 ``code`` 与可读中文消息），
  例如 ``QueueLimitExceededError``、``QueueActiveRunError``、
  ``SessionClearNotAllowedError``、``ApprovalStateConflictError``；
  本模块自有的拒绝抛 :class:`CommandRejectedError`（带 ``code``/``details``）。
- ``command_error_to_dict(exc)`` 把任意异常映射成可序列化、可展示的
  ``{"ok": False, "code", "message", ...}``；成功回执用
  ``CommandReceipt.to_dict()``。
- 内置命令均已接真实服务（``adopt_artifact`` 也已接 artifact/write-effect
  服务）。仅保留 deferred 登记接口供后续 change 使用：deferred 命令 payload
  仍按规范校验；通过后抛 :class:`CommandDeferredError`（``code='deferred'``，
  带 ``reason`` 与 ``dependencies``），**不写任何业务行**，占位也随回滚消失。
  未来实现者用 :func:`register_command_handler`（``replace=True``）替换；
  也可用 :func:`register_deferred_command` 为后续 change 声明新的 deferred
  命令。注册表提供 :func:`list_command_specs` / :func:`is_command_deferred`
  供路由与自省使用。

命令矩阵（payload 规范）
------------------------

==================================  ==========================================================  ====
command_type                        payload                                                     deferred
==================================  ==========================================================  ====
``submit_input``                    ``novel_id, thread_key, text, snapshot?, session_id?,``     no
                                    ``request_id?`` (默认 command_id)
``cancel_run``                      ``run_id``                                                  no
``approve``                         ``approval_id, reason?, args_hash?, target_versions?,``     no
                                    ``tool_policy_hash?``
``deny``                            ``approval_id, reason?``                                    no
``queue_edit``                      ``inbox_id, snapshot``                                      no
``queue_remove``                    ``inbox_id``                                                no
``continue_one`` / ``continue_all`` ``novel_id, thread_key``                                    no
``new`` (别名 ``/new``)             ``novel_id, thread_key``                                    no
``continue_session``                ``session_id, expected_current_session_id?``                no
``clear_archived_session``          ``session_id``                                              no
``auth`` (别名 ``/auth``)           ``novel_id, thread_key?, tier?``                            no
``interaction_edit``                ``interaction_id, revision, final_text``                    no
``interaction_approve``             ``interaction_id, revision, final_text?``                   no
``interaction_deny``                ``interaction_id, revision``                                no
``interaction_withdraw``            ``interaction_id, revision``                                no
``account.logout``                  ``reason="logout"`` (可省略)                                 no
``account.switch``                  ``reason="account_switch"`` (可省略)                         no
``account.cleanup``                 ``{}``                                                      no*
``account.cleanup_retry``           ``{}``                                                      no*
``adopt_artifact``                  ``artifact_id, expected_target_version?``                   no
``undo_effect``                     ``effect_id, expected_version?``                            no
``compact`` (别名 ``/compact``)     ``novel_id, thread_key``                                    no
==================================  ==========================================================  ====

\* 账号删除清理命令的特例：成功清理按账号清理矩阵删除该账号全部
``agent_commands``（包含本次占位/结果），所以成功回执 ``persisted=False``；
重放会按持久 ``agent_account_states`` 返回 ``done`` 的幂等空操作结果，
不再写任何行。清理前处于 ``pending``/``failed`` 时 receipt 正常落
``agent_commands``（失败结果可重放，重试请换 ``account.cleanup_retry`` 与
新的 command id）。没有 deleted 信号时命令被拒绝，绝不创建 deleted。

``compact`` 已接真实上下文压缩服务（``agent_compaction_service``）：先做线程结构
守卫（有活跃 run 或任一待处理队列项，含 paused/held 时拒绝），再在
``agent_compactions`` 写摘要/边界与 compaction 事件。命令与回执不进
``agent_messages``；摘要失败/无内容不落压缩记录，同一 ``command_id`` 可重试。

说明：``submit_input`` 只把 ``text`` 写成 ``role='user'`` 的消息（真实
``agent_messages`` 行）并写入持久 inbox 项；**命令入口不再自动调度**
（``auto_schedule=False``）。prose 提交快照只能由 worker 的
``queue.dispatch_available`` 出队时在内存中取得，不能只交给已经返回的 HTTP
调用者；queue 服务由 ``AgentWorker`` 自动调度 queued 线程（队列满/并发满的
状态与优先级规则不变）。因此接受收据里的 ``run_id`` / ``dispatch`` 通常为
``None``，队列项就绪后由 worker 创建 run 并写 ``run.started`` 事件；没有
worker 时队列保持 ``queued``（或继承 paused/held），不存在任何伪造的助手
回复/工具结果。接受收据给出 ``request_id → inbox_id → message_id`` 映射；
后续 run 以 ``agent_inbox.run_id`` 关联。``payload_json`` 的 ``snapshot``
原样交给 queue service，其中 ``prose_text`` 只存在于待处理 inbox（出队清除），
本模块不把它写进消息、事件或结果回执。
"""

from __future__ import annotations

import asyncio
import json
import re
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from assistant import agent_account_service as account_service
from assistant import agent_approval_service as approval_service
from assistant import agent_artifact_service as artifact_service
from assistant import agent_book_cleanup_service as book_cleanup_service
from assistant import agent_compaction_service as compaction_service
from assistant import agent_interaction_service as interaction_service
from assistant import agent_question_service as question_service
from assistant import agent_queue_service as queue_service
from assistant import agent_repository as repo
from assistant import agent_scope_service as scope_service
from assistant import agent_write_effect_service as effect_service
from assistant.agent_policy_snapshot import is_max_member
from assistant.agent_repository import (
    ACTIVE_RUN_STATUSES,
    AgentNotFoundError,
    SessionUnavailableError,
)
from assistant.agent_repository import (
    CommandConflictError as RepositoryCommandConflictError,
)
from assistant.agent_runtime_limits import DEFAULT_RUNTIME_LIMITS, RuntimeLimits
from models.agent_runtime import (
    AgentArtifact,
    AgentCommand,
    AgentMessage,
    AgentSession,
)
from models.project import Novel

# ── 命令类型常量 ────────────────────────────────────────────────────

COMMAND_SUBMIT_INPUT = "submit_input"
COMMAND_CANCEL_RUN = "cancel_run"
COMMAND_APPROVE = "approve"
COMMAND_DENY = "deny"
COMMAND_QUEUE_EDIT = "queue_edit"
COMMAND_QUEUE_REMOVE = "queue_remove"
COMMAND_CONTINUE_ONE = "continue_one"
COMMAND_CONTINUE_ALL = "continue_all"
COMMAND_NEW = "new"
COMMAND_COMPACT = "compact"
COMMAND_CONTINUE_SESSION = "continue_session"
COMMAND_CLEAR_ARCHIVED_SESSION = "clear_archived_session"
COMMAND_AUTH = "auth"
COMMAND_ADOPT_ARTIFACT = "adopt_artifact"
COMMAND_UNDO_EFFECT = "undo_effect"
COMMAND_INTERACTION_EDIT = interaction_service.COMMAND_INTERACTION_EDIT
COMMAND_INTERACTION_APPROVE = interaction_service.COMMAND_INTERACTION_APPROVE
COMMAND_INTERACTION_DENY = interaction_service.COMMAND_INTERACTION_DENY
COMMAND_INTERACTION_WITHDRAW = interaction_service.COMMAND_INTERACTION_WITHDRAW
COMMAND_QUESTION_ANSWER = question_service.COMMAND_QUESTION_ANSWER
COMMAND_ACCOUNT_LOGOUT = "account.logout"
COMMAND_ACCOUNT_SWITCH = "account.switch"
COMMAND_ACCOUNT_CLEANUP = "account.cleanup"
COMMAND_ACCOUNT_CLEANUP_RETRY = "account.cleanup_retry"

#: 别名 → 入库的规范命令类型。
COMMAND_ALIASES: dict[str, str] = {
    "/new": COMMAND_NEW,
    "/compact": COMMAND_COMPACT,
    "/auth": COMMAND_AUTH,
    "account.deleted_cleanup": COMMAND_ACCOUNT_CLEANUP,
    "account.deleted_cleanup_retry": COMMAND_ACCOUNT_CLEANUP_RETRY,
}

#: 账号清理命令：唯一允许在显式 deleted 状态下执行/免占位落库的命令。
ACCOUNT_CLEANUP_COMMANDS = frozenset(
    {COMMAND_ACCOUNT_CLEANUP, COMMAND_ACCOUNT_CLEANUP_RETRY}
)

INTERACTION_COMMANDS = frozenset(
    {
        COMMAND_INTERACTION_EDIT,
        COMMAND_INTERACTION_APPROVE,
        COMMAND_INTERACTION_DENY,
        COMMAND_INTERACTION_WITHDRAW,
    }
)

_SCOPE_KEYS = ("novel_id", "thread_key", "session_id")
_MAX_TEXT_LENGTH = 1_000_000
_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]*$")

#: 结构化错误里额外带出的可读限制/身份字段（供客户端渲染固定文案）。
_ERROR_EXTRA_ATTRS = (
    "queue_limit",
    "queue_depth",
    "user_limit",
    "book_limit",
    "thread_key",
    "run_id",
    "approval_id",
    "inbox_id",
    "interaction_id",
    "session_id",
    "scope_type",
    "scope_id",
    "fence_id",
    "kind",
    "generation",
    "user_id",
    "novel_id",
    "reason",
    "dependencies",
    "expected_revision",
    "actual_revision",
)


# ── 异常 ────────────────────────────────────────────────────────────


class CommandError(repo.AgentRepositoryError):
    """命令服务基础异常。"""

    code = "command_error"


class CommandValidationError(CommandError, ValueError):
    """命令 payload/调用参数不合法（不写任何行）。"""

    code = "invalid_command_payload"

    def __init__(self, message: str, *, code: str | None = None) -> None:
        if code is not None:
            self.code = code
        super().__init__(message)


class CommandUnknownTypeError(CommandValidationError):
    """未注册的命令类型（不是 deferred；deferred 必须显式登记）。"""

    code = "unknown_command_type"


class CommandConflictError(RepositoryCommandConflictError):
    """同 command id 不同用户/类型/载荷/作用域（不执行第二个请求）。"""

    code = "command_conflict"


class ArtifactNotFoundError(AgentNotFoundError):
    """产物卡不存在或不属于当前用户（404，不泄漏他人记录）。"""

    code = "artifact_not_found"


class CommandRejectedError(repo.AgentConflictError):
    """命令前置条件不满足的可读拒绝；``code``/``details`` 供适配器稳定映射。"""

    code = "command_rejected"

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        if code is not None:
            self.code = code
        self.details = dict(details or {})
        super().__init__(message)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": False,
            "code": self.code,
            "message": str(self),
            "details": dict(self.details),
        }


class CommandInProgressError(CommandRejectedError):
    """同 command id 已占位但结果未写入（另一请求执行中，可重试）。"""

    code = "command_in_progress"


class CommandDeferredError(CommandRejectedError):
    """命令已登记但底层能力尚未实现；明确可识别、不产生任何副作用。"""

    code = "deferred"

    def __init__(
        self,
        *,
        command_type: str,
        reason: str,
        dependencies: tuple[str, ...] = (),
        command_id: str | None = None,
        message: str | None = None,
    ) -> None:
        self.command_type = command_type
        self.reason = reason
        self.dependencies = tuple(dependencies)
        self.command_id = command_id
        super().__init__(
            message or f"命令 {command_type} 目前不可用：{reason}",
            code="deferred",
            details={
                "command_type": command_type,
                "reason": reason,
                "dependencies": list(dependencies),
                "deferred": True,
            },
        )

    def to_dict(self) -> dict[str, Any]:
        payload = super().to_dict()
        payload["deferred"] = True
        payload["command_type"] = self.command_type
        payload["reason"] = self.reason
        payload["dependencies"] = list(self.dependencies)
        if self.command_id is not None:
            payload["command_id"] = self.command_id
        return payload


# ── 返回结构 / 上下文 ────────────────────────────────────────────────


@dataclass(frozen=True)
class CommandReceipt:
    """一次命令分发的结果（可序列化；不包含 prose_text 等敏感快照）。

    ``replayed=True`` 表示返回的是 ``agent_commands`` 里首次落库的原结果。
    ``persisted=False`` 只出现在账号删除清理成功/已 done 的回执（清理矩阵
    按设计删除该账号全部 ``agent_commands``，幂等由持久账号状态承接）。
    """

    command_id: str
    command_type: str
    user_id: str
    novel_id: str | None
    thread_key: str | None
    session_id: str | None
    payload: dict[str, Any]
    result: dict[str, Any]
    replayed: bool
    persisted: bool = True

    @property
    def outcome(self) -> Any:
        return self.result.get("outcome")

    @property
    def applied(self) -> bool:
        return bool(self.result.get("applied", False))

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": True,
            "command_id": self.command_id,
            "type": self.command_type,
            "user_id": self.user_id,
            "scope": {
                "novel_id": self.novel_id,
                "thread_key": self.thread_key,
                "session_id": self.session_id,
            },
            "payload": dict(self.payload),
            "result": dict(self.result),
            "replayed": self.replayed,
            "persisted": self.persisted,
        }


@dataclass(frozen=True)
class CommandContext:
    """交给命令 handler 的执行上下文（同一事务内）。"""

    db: AsyncSession
    command_id: str
    user_id: str
    command_type: str
    args: Mapping[str, Any]
    novel_id: str | None
    thread_key: str | None
    session_id: str | None
    now: datetime | None
    limits: RuntimeLimits | None


Normalizer = Callable[[Any, str], dict[str, Any]]
ScopeResolver = Callable[
    [AsyncSession, Mapping[str, Any], str],
    Awaitable[Mapping[str, Any] | None],
]
CommandHandler = Callable[[CommandContext], Awaitable[Mapping[str, Any]]]


@dataclass(frozen=True)
class CommandSpec:
    """一个命令类型的完整登记信息（规范化器 / 作用域解析 / handler）。"""

    command_type: str
    handler: CommandHandler
    normalize: Normalizer
    resolve_scope: ScopeResolver
    description: str = ""
    deferred_reason: str | None = None
    dependencies: tuple[str, ...] = ()


# ── 通用小工具 ──────────────────────────────────────────────────────


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _canonical_json(value: Any) -> str:
    try:
        return json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
    except (TypeError, ValueError) as exc:  # pragma: no cover - normalizer 已校验
        raise CommandValidationError("payload 必须是可 JSON 序列化的对象") from exc


def _canonical_payload_text(text: str) -> str | None:
    try:
        return _canonical_json(json.loads(text))
    except (TypeError, ValueError):
        return None


def _result_dict(value: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise CommandError("命令 handler 必须返回 JSON 对象结果")
    result = dict(value)
    try:
        json.dumps(result, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise CommandError("命令 handler 结果必须可 JSON 序列化") from exc
    return result


def _as_object(payload: Any) -> dict[str, Any]:
    if payload is None:
        return {}
    if not isinstance(payload, Mapping):
        raise CommandValidationError("命令 payload 必须是 JSON 对象")
    obj = dict(payload)
    try:
        json.dumps(obj, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise CommandValidationError("命令 payload 必须可 JSON 序列化") from exc
    return obj


def _only(obj: Mapping[str, Any], allowed: tuple[str, ...], command_type: str) -> None:
    unknown = sorted(set(obj) - set(allowed))
    if unknown:
        raise CommandValidationError(
            f"命令 {command_type} 不支持字段: {', '.join(unknown)}"
        )


def _id_field(
    obj: Mapping[str, Any],
    name: str,
    *,
    max_len: int,
    required: bool = True,
    allow_empty: bool = False,
) -> str | None:
    value = obj.get(name)
    if value is None:
        if required:
            raise CommandValidationError(f"命令 payload 缺少字段: {name}")
        return None
    if not isinstance(value, str):
        raise CommandValidationError(f"字段 {name} 必须是字符串")
    if not value and not allow_empty:
        raise CommandValidationError(f"字段 {name} 不能为空")
    if len(value) > max_len:
        raise CommandValidationError(f"字段 {name} 超过 {max_len} 字符")
    return value


def _optional_text(obj: Mapping[str, Any], name: str, *, max_len: int = 2000) -> str | None:
    value = obj.get(name)
    if value is None:
        return None
    if not isinstance(value, str):
        raise CommandValidationError(f"字段 {name} 必须是字符串")
    if len(value) > max_len:
        raise CommandValidationError(f"字段 {name} 超过 {max_len} 字符")
    return value


def _snapshot_field(value: Any) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise CommandValidationError("snapshot 必须是 JSON 对象")
    snapshot = dict(value)
    try:
        json.dumps(snapshot, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise CommandValidationError("snapshot 必须可 JSON 序列化") from exc
    return snapshot


def _int_field(
    obj: Mapping[str, Any], name: str, *, required: bool = False, minimum: int | None = None
) -> int | None:
    value = obj.get(name)
    if value is None:
        if required:
            raise CommandValidationError(f"命令 payload 缺少字段: {name}")
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise CommandValidationError(f"字段 {name} 必须是整数")
    if minimum is not None and value < minimum:
        raise CommandValidationError(f"字段 {name} 必须 >= {minimum}")
    return value


def _summary_to_dict(summary: Any) -> dict[str, Any] | None:
    if summary is None:
        return None
    return {
        "queue_state": summary.queue_state,
        "queue_reason": summary.queue_reason,
        "pending_count": summary.pending_count,
        "queued_count": summary.queued_count,
        "paused_count": summary.paused_count,
        "held_after_restart_count": summary.held_after_restart_count,
        "held_after_logout_count": summary.held_after_logout_count,
        "active_run_id": summary.active_run_id,
        "next_position": summary.next_position,
    }


# ── payload 规范化（纯内存、先于任何写入）────────────────────────────


def _norm_submit_input(payload: Any, command_id: str) -> dict[str, Any]:
    obj = _as_object(payload)
    _only(
        obj,
        (
            "novel_id",
            "thread_key",
            "session_id",
            "text",
            "snapshot",
            "request_id",
        ),
        COMMAND_SUBMIT_INPUT,
    )
    novel_id = _id_field(obj, "novel_id", max_len=36)
    thread_key = _id_field(obj, "thread_key", max_len=64)
    session_id = _id_field(obj, "session_id", max_len=36, required=False)
    request_id = _id_field(obj, "request_id", max_len=64, required=False)
    text = obj.get("text")
    if not isinstance(text, str):
        raise CommandValidationError("字段 text 必须是字符串")
    if len(text) > _MAX_TEXT_LENGTH:
        raise CommandValidationError(f"字段 text 超过 {_MAX_TEXT_LENGTH} 字符")
    return {
        "novel_id": novel_id,
        "thread_key": thread_key,
        "session_id": session_id,
        "text": text,
        "snapshot": _snapshot_field(obj.get("snapshot")),
        "request_id": request_id if request_id is not None else command_id,
    }


def _norm_cancel_run(payload: Any, command_id: str) -> dict[str, Any]:
    obj = _as_object(payload)
    _only(obj, ("run_id",), COMMAND_CANCEL_RUN)
    return {"run_id": _id_field(obj, "run_id", max_len=36)}


def _norm_approve(payload: Any, command_id: str) -> dict[str, Any]:
    obj = _as_object(payload)
    _only(
        obj,
        ("approval_id", "reason", "args_hash", "target_versions", "tool_policy_hash"),
        COMMAND_APPROVE,
    )
    out: dict[str, Any] = {"approval_id": _id_field(obj, "approval_id", max_len=36)}
    reason = _optional_text(obj, "reason")
    if reason is not None:
        out["reason"] = reason
    args_hash = _optional_text(obj, "args_hash", max_len=128)
    if args_hash is not None:
        if not args_hash:
            raise CommandValidationError("字段 args_hash 不能为空")
        out["args_hash"] = args_hash
    tool_policy_hash = _optional_text(obj, "tool_policy_hash", max_len=128)
    if tool_policy_hash is not None:
        if not tool_policy_hash:
            raise CommandValidationError("字段 tool_policy_hash 不能为空")
        out["tool_policy_hash"] = tool_policy_hash
    target_versions = obj.get("target_versions")
    if target_versions is not None:
        try:
            out["target_versions"] = approval_service.normalize_target_versions(
                target_versions
            )
        except (TypeError, ValueError) as exc:
            raise CommandValidationError("字段 target_versions 不是合法 JSON") from exc
    return out


def _norm_deny(payload: Any, command_id: str) -> dict[str, Any]:
    obj = _as_object(payload)
    _only(obj, ("approval_id", "reason"), COMMAND_DENY)
    out: dict[str, Any] = {"approval_id": _id_field(obj, "approval_id", max_len=36)}
    reason = _optional_text(obj, "reason")
    if reason is not None:
        out["reason"] = reason
    return out


def _norm_queue_edit(payload: Any, command_id: str) -> dict[str, Any]:
    obj = _as_object(payload)
    _only(obj, ("inbox_id", "snapshot"), COMMAND_QUEUE_EDIT)
    if "snapshot" not in obj:
        raise CommandValidationError("命令 payload 缺少字段: snapshot")
    return {
        "inbox_id": _id_field(obj, "inbox_id", max_len=36),
        "snapshot": _snapshot_field(obj.get("snapshot")),
    }


def _norm_queue_remove(payload: Any, command_id: str) -> dict[str, Any]:
    obj = _as_object(payload)
    _only(obj, ("inbox_id",), COMMAND_QUEUE_REMOVE)
    return {"inbox_id": _id_field(obj, "inbox_id", max_len=36)}


def _thread_scope_normalizer(command_type: str) -> Normalizer:
    def _normalize(payload: Any, command_id: str) -> dict[str, Any]:
        obj = _as_object(payload)
        _only(obj, ("novel_id", "thread_key"), command_type)
        return {
            "novel_id": _id_field(obj, "novel_id", max_len=36),
            "thread_key": _id_field(obj, "thread_key", max_len=64),
        }

    return _normalize


def _norm_continue_session(payload: Any, command_id: str) -> dict[str, Any]:
    obj = _as_object(payload)
    _only(obj, ("session_id", "expected_current_session_id"), COMMAND_CONTINUE_SESSION)
    out: dict[str, Any] = {"session_id": _id_field(obj, "session_id", max_len=36)}
    expected = _id_field(
        obj, "expected_current_session_id", max_len=36, required=False
    )
    if expected is not None:
        out["expected_current_session_id"] = expected
    return out


def _norm_clear_archived_session(payload: Any, command_id: str) -> dict[str, Any]:
    obj = _as_object(payload)
    _only(obj, ("session_id",), COMMAND_CLEAR_ARCHIVED_SESSION)
    return {"session_id": _id_field(obj, "session_id", max_len=36)}


def _norm_auth(payload: Any, command_id: str) -> dict[str, Any]:
    obj = _as_object(payload)
    _only(obj, ("novel_id", "thread_key", "tier"), COMMAND_AUTH)
    out: dict[str, Any] = {"novel_id": _id_field(obj, "novel_id", max_len=36)}
    thread_key = _id_field(obj, "thread_key", max_len=64, required=False)
    if thread_key is not None:
        out["thread_key"] = thread_key
    tier = obj.get("tier")
    if tier is None:
        out["tier"] = None
    elif not isinstance(tier, str):
        raise CommandValidationError("字段 tier 必须是字符串")
    else:
        try:
            out["tier"] = scope_service.normalize_grant_tier(tier)
        except (TypeError, ValueError) as exc:
            raise CommandValidationError(f"未知授权档位: {tier!r}") from exc
    return out


def _norm_adopt_artifact(payload: Any, command_id: str) -> dict[str, Any]:
    obj = _as_object(payload)
    _only(
        obj,
        ("artifact_id", "expected_target_version", "choice_index", "choice_indices"),
        COMMAND_ADOPT_ARTIFACT,
    )
    out: dict[str, Any] = {"artifact_id": _id_field(obj, "artifact_id", max_len=36)}
    expected = _id_field(
        obj, "expected_target_version", max_len=64, required=False
    )
    if expected is not None:
        out["expected_target_version"] = expected
    choice = _int_field(obj, "choice_index", minimum=0)
    if choice is not None:
        out["choice_index"] = choice
    raw_indices = obj.get("choice_indices")
    if raw_indices is not None:
        if choice is not None:
            raise CommandValidationError("choice_index 与 choice_indices 只能提供一个")
        if not isinstance(raw_indices, list) or not raw_indices:
            raise CommandValidationError("choice_indices 必须是非空整数数组")
        if len(raw_indices) > 20:
            raise CommandValidationError("choice_indices 最多 20 项")
        indices: list[int] = []
        for item in raw_indices:
            if isinstance(item, bool) or not isinstance(item, int) or item < 0:
                raise CommandValidationError("choice_indices 每项必须是非负整数")
            if item in indices:
                raise CommandValidationError("choice_indices 不能包含重复下标")
            indices.append(item)
        out["choice_indices"] = indices
    return out


def _norm_undo_effect(payload: Any, command_id: str) -> dict[str, Any]:
    obj = _as_object(payload)
    _only(obj, ("effect_id", "expected_version"), COMMAND_UNDO_EFFECT)
    out: dict[str, Any] = {"effect_id": _id_field(obj, "effect_id", max_len=36)}
    expected = _int_field(obj, "expected_version", minimum=0)
    if expected is not None:
        out["expected_version"] = expected
    return out


def _interaction_normalizer(command_type: str) -> Normalizer:
    allows_final_text = command_type in (
        COMMAND_INTERACTION_EDIT,
        COMMAND_INTERACTION_APPROVE,
    )
    allowed = ("interaction_id", "revision")
    if allows_final_text:
        allowed = allowed + ("final_text",)

    def _normalize(payload: Any, command_id: str) -> dict[str, Any]:
        obj = _as_object(payload)
        _only(obj, allowed, command_type)
        out: dict[str, Any] = {
            "interaction_id": _id_field(obj, "interaction_id", max_len=36),
            "revision": _int_field(obj, "revision", required=True, minimum=1),
        }
        final_text = obj.get("final_text")
        if final_text is not None:
            if not isinstance(final_text, str):
                raise CommandValidationError("字段 final_text 必须是字符串")
            out["final_text"] = final_text
        if command_type == COMMAND_INTERACTION_EDIT and "final_text" not in out:
            raise CommandValidationError("命令 payload 缺少字段: final_text")
        return out

    return _normalize


def _account_reason_normalizer(command_type: str, expected_reason: str) -> Normalizer:
    def _normalize(payload: Any, command_id: str) -> dict[str, Any]:
        obj = _as_object(payload)
        _only(obj, ("reason",), command_type)
        reason = obj.get("reason")
        if reason is not None and reason != expected_reason:
            raise CommandValidationError(
                f"命令 {command_type} 的 reason 必须是 {expected_reason!r}"
            )
        return {"reason": expected_reason}

    return _normalize


def _norm_empty(payload: Any, command_id: str) -> dict[str, Any]:
    obj = _as_object(payload)
    if obj:
        raise CommandValidationError(
            f"该命令不接受 payload 字段: {', '.join(sorted(obj))}"
        )
    return {}


def _norm_question_answer(payload: Any, command_id: str) -> dict[str, Any]:
    obj = _as_object(payload)
    _only(obj, ("question_id", "revision", "answers", "skipped"), COMMAND_QUESTION_ANSWER)
    question_id = _id_field(obj, "question_id", max_len=64)
    revision = obj.get("revision")
    if not isinstance(revision, int) or isinstance(revision, bool) or revision < 0:
        raise CommandValidationError("question_answer.revision 必须是非负整数")
    answers = obj.get("answers", [])
    if not isinstance(answers, list):
        raise CommandValidationError("question_answer.answers 必须是数组")
    clean_answers: list[dict[str, Any]] = []
    for answer in answers:
        if not isinstance(answer, Mapping):
            raise CommandValidationError("question_answer.answers 的项目必须是对象")
        _only(answer, ("question_id", "selected", "custom"), COMMAND_QUESTION_ANSWER)
        qid = answer.get("question_id")
        if not isinstance(qid, str) or not qid or len(qid) > 64:
            raise CommandValidationError("answer.question_id 必须是 1..64 字符")
        selected = answer.get("selected", [])
        if not isinstance(selected, list) or any(
            not isinstance(item, str) or not item for item in selected
        ):
            raise CommandValidationError("answer.selected 必须是字符串数组")
        cleaned: dict[str, Any] = {"question_id": qid, "selected": list(selected)}
        custom = answer.get("custom")
        if custom is not None:
            if not isinstance(custom, str) or len(custom) > 10000:
                raise CommandValidationError("answer.custom 必须不超过 10000 字符")
            if custom.strip():
                cleaned["custom"] = custom.strip()
        clean_answers.append(cleaned)
    skipped = obj.get("skipped") is True
    if skipped and clean_answers:
        raise CommandValidationError("skipped=true 时不能同时带 answers")
    return {
        "question_id": question_id,
        "revision": revision,
        "answers": clean_answers,
        "skipped": skipped,
    }


# ── 作用域解析（读取目标记录并校验归属；不写任何行）─────────────────────


async def _scope_from_thread_args(
    db: AsyncSession, args: Mapping[str, Any], user_id: str
) -> dict[str, Any]:
    return {
        "novel_id": args.get("novel_id"),
        "thread_key": args.get("thread_key"),
        "session_id": args.get("session_id"),
    }


async def _resolve_cancel_run(
    db: AsyncSession, args: Mapping[str, Any], user_id: str
) -> dict[str, Any]:
    run = await repo.get_run(db, args["run_id"], user_id=user_id)
    if run is None:
        raise AgentNotFoundError(f"run 不存在或不属于该用户: {args['run_id']}")
    return {
        "novel_id": run.novel_id,
        "thread_key": run.thread_key,
        "session_id": run.session_id,
    }


async def _resolve_approval(
    db: AsyncSession, args: Mapping[str, Any], user_id: str
) -> dict[str, Any]:
    row = await approval_service.get_approval(
        db, args["approval_id"], user_id=user_id
    )
    if row is None:
        raise approval_service.ApprovalNotFoundError(
            f"审批不存在或不属于该用户: {args['approval_id']}"
        )
    return {
        "novel_id": row.novel_id,
        "thread_key": row.thread_key,
        "session_id": row.session_id,
    }


async def _resolve_question(
    db: AsyncSession, args: Mapping[str, Any], user_id: str
) -> dict[str, Any]:
    row = await question_service.get_question(
        db, args["question_id"], user_id=user_id
    )
    if row is None:
        raise question_service.QuestionNotFoundError(
            f"问题不存在或不属于该用户: {args['question_id']}"
        )
    return {
        "novel_id": row.novel_id,
        "thread_key": row.thread_key,
        "session_id": row.session_id,
    }


async def _resolve_interaction(
    db: AsyncSession, args: Mapping[str, Any], user_id: str
) -> dict[str, Any]:
    row = await interaction_service.get_interaction(
        db, args["interaction_id"], user_id=user_id
    )
    if row is None:
        raise interaction_service.InteractionNotFoundError(
            f"交互不存在或不属于该用户: {args['interaction_id']}"
        )
    thread_key: str | None = None
    if row.session_id is not None:
        session = await db.get(AgentSession, row.session_id)
        if session is not None:
            thread_key = session.thread_key
    return {
        "novel_id": row.novel_id,
        "thread_key": thread_key,
        "session_id": row.session_id,
    }


async def _resolve_inbox(
    db: AsyncSession, args: Mapping[str, Any], user_id: str
) -> dict[str, Any]:
    item = await repo.get_inbox_item(db, args["inbox_id"], user_id=user_id)
    if item is None:
        raise AgentNotFoundError(
            f"inbox 项不存在或不属于该用户: {args['inbox_id']}"
        )
    return {
        "novel_id": item.novel_id,
        "thread_key": item.thread_key,
        "session_id": item.session_id,
    }


async def _resolve_continue_session(
    db: AsyncSession, args: Mapping[str, Any], user_id: str
) -> dict[str, Any]:
    session = await repo.get_session(db, args["session_id"], user_id=user_id)
    if session is None:
        raise SessionUnavailableError(
            f"会话不存在或不属于该用户: {args['session_id']}"
        )
    # 线程结构命令落在 thread scope：目标 session_id 在 payload 里，但
    # agent_commands.session_id 留空，这样清空该会话不会抹掉结构命令的
    # 幂等回执（迟到的新命令仍会被 clear 守卫拒绝）。
    return {
        "novel_id": session.novel_id,
        "thread_key": session.thread_key,
        "session_id": None,
    }


async def _resolve_clear_archived(
    db: AsyncSession, args: Mapping[str, Any], user_id: str
) -> dict[str, Any]:
    session = await repo.get_session(db, args["session_id"], user_id=user_id)
    if session is None:
        raise book_cleanup_service.SessionClearNotFoundError(
            "会话不存在或不属于该用户"
        )
    # 同上：清空归档会话的命令本身是线程结构命令，scope 留在线程上，避免
    # 被它自己触发的 session 范围清理删除回执。
    return {
        "novel_id": session.novel_id,
        "thread_key": session.thread_key,
        "session_id": None,
    }


async def _resolve_undo_effect(
    db: AsyncSession, args: Mapping[str, Any], user_id: str
) -> dict[str, Any]:
    try:
        return await effect_service.resolve_effect_scope(
            db, args["effect_id"], user_id
        )
    except effect_service.WriteEffectError as exc:
        raise CommandRejectedError(
            str(exc), code=exc.code, details=exc.details
        ) from exc


async def _resolve_adopt_artifact(
    db: AsyncSession, args: Mapping[str, Any], user_id: str
) -> dict[str, Any]:
    artifact = await db.get(AgentArtifact, args["artifact_id"])
    if artifact is None:
        raise ArtifactNotFoundError("产物卡不存在或不属于当前用户。")
    session = await repo.get_session(db, artifact.session_id, user_id=user_id)
    if session is None or session.cleared_at is not None:
        raise ArtifactNotFoundError("产物卡不存在或不属于当前用户。")
    project = await db.get(Novel, session.novel_id)
    if (
        project is None
        or project.user_id != user_id
        or project.status == "deleted"
    ):
        raise ArtifactNotFoundError("产物卡不存在或不属于当前用户。")
    return {
        "novel_id": session.novel_id,
        "thread_key": session.thread_key,
        "session_id": session.id,
    }


async def _resolve_empty_scope(
    db: AsyncSession, args: Mapping[str, Any], user_id: str
) -> dict[str, Any]:
    return {}


async def _resolve_thread_payload_scope(
    db: AsyncSession, args: Mapping[str, Any], user_id: str
) -> dict[str, Any]:
    return {
        "novel_id": args.get("novel_id"),
        "thread_key": args.get("thread_key"),
        "session_id": None,
    }


async def _resolve_auth_scope(
    db: AsyncSession, args: Mapping[str, Any], user_id: str
) -> dict[str, Any]:
    return {
        "novel_id": args.get("novel_id"),
        "thread_key": args.get("thread_key"),
        "session_id": None,
    }


# ── 通用守卫 ────────────────────────────────────────────────────────


async def _check_novel_available(
    db: AsyncSession, *, user_id: str, novel_id: str
) -> None:
    """书目存在时校验归属/软删；不存在时保持既有测试夹具的宽松行为。"""
    novel = await db.get(Novel, novel_id)
    if novel is not None and (
        novel.user_id != user_id or novel.status == "deleted"
    ):
        raise AgentNotFoundError(f"书籍不存在或已删除: {novel_id}")


async def _blocking_fence(
    db: AsyncSession, *, user_id: str, novel_id: str | None
) -> Any:
    fence = await repo.get_active_maintenance_fence(db, "user", user_id)
    if fence is None and novel_id is not None:
        fence = await repo.get_active_maintenance_fence(db, "book", novel_id)
    return fence


async def _raise_if_fence_blocked(
    db: AsyncSession, *, user_id: str, novel_id: str | None
) -> None:
    fence = await _blocking_fence(db, user_id=user_id, novel_id=novel_id)
    if fence is not None:
        raise queue_service.QueueMaintenanceBlockedError(
            scope_type=fence.scope_type,
            scope_id=fence.scope_id,
            fence_id=fence.id,
            kind=fence.kind,
            generation=fence.generation,
        )


async def _thread_state(
    db: AsyncSession, *, user_id: str, novel_id: str, thread_key: str
) -> tuple[Any, int, Any]:
    active = await repo.get_active_run(db, user_id, novel_id, thread_key)
    depth = await repo.queue_depth(
        db, user_id=user_id, novel_id=novel_id, thread_key=thread_key
    )
    summary = await repo.thread_queue_summary(
        db, user_id=user_id, novel_id=novel_id, thread_key=thread_key
    )
    return active, depth, summary


def _thread_idle_details(active: Any, depth: int) -> dict[str, Any]:
    return {
        "active_run_id": active.id if active is not None else None,
        "pending_count": depth,
    }


# ── handler：submit_input / cancel_run ──────────────────────────────


async def _find_submission_message(
    db: AsyncSession, session_id: str, request_id: str
) -> AgentMessage | None:
    rows = (
        await db.scalars(
            select(AgentMessage)
            .where(
                AgentMessage.session_id == session_id,
                AgentMessage.role == "user",
            )
            .order_by(AgentMessage.seq)
        )
    ).all()
    for row in rows:
        try:
            payload = json.loads(row.payload_json)
        except (TypeError, ValueError):
            continue
        if isinstance(payload, dict) and payload.get("request_id") == request_id:
            return row
    return None


async def _handle_submit_input(ctx: CommandContext) -> dict[str, Any]:
    args = ctx.args
    # 队列编辑以 snapshot.text 作为可更新的 durable 用户消息正文来源；提交时把
    # 顶层 text 合入待处理快照，保留客户端快照的其它字段。不要原地修改 args：
    # 命令幂等载荷/回执只保存客户端原始 snapshot，不额外复制正文。
    queue_snapshot = dict(args["snapshot"])
    queue_snapshot["text"] = args["text"]
    result = await queue_service.enqueue_input_for_thread(
        ctx.db,
        user_id=ctx.user_id,
        novel_id=args["novel_id"],
        thread_key=args["thread_key"],
        request_id=args["request_id"],
        payload_json=queue_snapshot,
        session_id=args.get("session_id"),
        limits=ctx.limits,
        now=ctx.now,
        # 命令入口只入队，不在 HTTP 请求生命周期里出队：prose 提交快照必须由
        # worker 的 ``queue.dispatch_available`` 在同一事务取得并留在内存，
        # 不能只留给已经返回的 HTTP 调用者。worker（AgentWorker.claim_due）
        # 会自动调度 queued 线程；并发满/线程忙时仍按队列状态排队。
        auto_schedule=False,
    )
    item = result.item
    dispatch = result.dispatch
    run_from_this_item = None
    if (
        dispatch is not None
        and dispatch.item is not None
        and dispatch.item.id == item.id
    ):
        run_from_this_item = dispatch.run
    message: AgentMessage | None = None
    if result.created:
        outcome = "accepted"
        applied = True
        message = await repo.append_message(
            ctx.db,
            item.session_id,
            role="user",
            kind="text",
            content=args["text"],
            payload_json={
                "command_id": ctx.command_id,
                "request_id": args["request_id"],
            },
            run_id=run_from_this_item.id if run_from_this_item is not None else None,
            user_id=ctx.user_id,
        )
    else:
        # request_id 已存在：可能是同一次提交换了 command id 重试；只有确认
        # 已写入的用户消息内容一致时才按幂等接受，否则不吞掉冲突。
        outcome = "request_already_accepted"
        applied = False
        message = await _find_submission_message(
            ctx.db, item.session_id, args["request_id"]
        )
        if message is not None and message.content != args["text"]:
            raise CommandConflictError(
                f"request_id 已被内容不同的提交使用: {args['request_id']}"
            )
    dispatch_info = None
    if dispatch is not None:
        dispatch_info = {
            "outcome": dispatch.outcome,
            "inbox_id": dispatch.item.id if dispatch.item is not None else None,
            "run_id": dispatch.run.id if dispatch.run is not None else None,
        }
    summary = result.summary
    effective_limits = ctx.limits or DEFAULT_RUNTIME_LIMITS
    queued_wait_reason = (
        item.status_reason
        if item.status == "queued"
        and item.status_reason in queue_service.CONCURRENCY_WAIT_REASONS
        else None
    )
    wait_detail = await queue_service.describe_queued_wait(
        ctx.db,
        user_id=ctx.user_id,
        novel_id=args["novel_id"],
        wait_reason=queued_wait_reason,
        limits=effective_limits,
    )
    payload: dict[str, Any] = {
        "outcome": outcome,
        "applied": applied,
        "request_id": args["request_id"],
        "inbox_id": item.id,
        "run_id": item.run_id,
        "message_id": message.id if message is not None else None,
        "session_id": item.session_id,
        "novel_id": args["novel_id"],
        "thread_key": args["thread_key"],
        "status": item.status,
        "status_reason": item.status_reason,
        "queue_limit": result.queue_limit,
        "user_limit": effective_limits.max_active_runs_per_user,
        "book_limit": effective_limits.max_active_runs_per_book,
        "queue_state": summary.queue_state if summary is not None else None,
        "queue_reason": summary.queue_reason if summary is not None else None,
        "queue_depth": summary.pending_count if summary is not None else None,
        "dispatch": dispatch_info,
    }
    if wait_detail.wait_reason is not None:
        payload["wait_reason"] = wait_detail.wait_reason
    if wait_detail.wait_scope is not None:
        payload["wait_scope"] = wait_detail.wait_scope
        # 提交收据给客户端直接渲染固定文案用具体范围；既有事件 payload 的
        # ``book_or_user``/min 约定保持不变（见 agent_queue_service）。
        payload["limit_kind"] = wait_detail.wait_scope
        payload["limit_value"] = (
            effective_limits.max_active_runs_per_user
            if wait_detail.wait_scope == "user"
            else effective_limits.max_active_runs_per_book
        )
    if wait_detail.active_user_runs is not None:
        payload["active_user_runs"] = wait_detail.active_user_runs
    if wait_detail.active_book_runs is not None:
        payload["active_book_runs"] = wait_detail.active_book_runs
    return payload


async def _handle_cancel_run(ctx: CommandContext) -> dict[str, Any]:
    args = ctx.args
    run = await repo.get_run(ctx.db, args["run_id"], user_id=ctx.user_id)
    if run is None:
        raise AgentNotFoundError(f"run 不存在或不属于该用户: {args['run_id']}")
    if run.status not in ACTIVE_RUN_STATUSES:
        summary = await repo.thread_queue_summary(
            ctx.db,
            user_id=ctx.user_id,
            novel_id=run.novel_id,
            thread_key=run.thread_key,
        )
        return {
            "outcome": "already_terminal",
            "applied": False,
            "run_id": run.id,
            "status": run.status,
            "status_reason": run.status_reason,
            "cancelled_approval_ids": [],
            "transitioned_item_ids": [],
            "dispatched_run_ids": [],
            "summary": _summary_to_dict(summary),
        }
    try:
        outcome = await queue_service.apply_run_outcome(
            ctx.db,
            run_id=run.id,
            status="cancelled",
            status_reason="user_stop",
            user_id=ctx.user_id,
            limits=ctx.limits,
            now=ctx.now,
        )
    except repo.RunStatusConflictError:
        await ctx.db.refresh(run)
        if run.status in ACTIVE_RUN_STATUSES:
            raise
        summary = await repo.thread_queue_summary(
            ctx.db,
            user_id=ctx.user_id,
            novel_id=run.novel_id,
            thread_key=run.thread_key,
        )
        return {
            "outcome": "already_terminal",
            "applied": False,
            "run_id": run.id,
            "status": run.status,
            "status_reason": run.status_reason,
            "cancelled_approval_ids": [],
            "transitioned_item_ids": [],
            "dispatched_run_ids": [],
            "summary": _summary_to_dict(summary),
        }
    cancelled_approvals = await approval_service.cancel_pending_for_run(
        ctx.db, run.id, reason="user_stop", now=ctx.now
    )
    await ctx.db.refresh(run)
    return {
        "outcome": "cancelled",
        "applied": True,
        "run_id": run.id,
        "status": run.status,
        "status_reason": run.status_reason,
        "cancelled_approval_ids": [row.id for row in cancelled_approvals],
        "transitioned_item_ids": list(outcome.transitioned_item_ids),
        "dispatched_run_ids": [row.id for row in outcome.dispatched_runs],
        "summary": _summary_to_dict(outcome.summary),
    }


# ── handler：approve / deny ─────────────────────────────────────────


def _approval_result_document(result: Any) -> dict[str, Any]:
    approval = result.approval
    return {
        "outcome": result.outcome,
        "applied": bool(result.applied),
        "approval_id": approval.id,
        "status": approval.status,
        "previous_status": result.previous_status,
        "run_id": approval.run_id,
        "decided_at": _iso(approval.decided_at),
        "decided_by": approval.decided_by,
        "replacement_approval_id": (
            result.replacement.id if result.replacement is not None else None
        ),
    }


async def _handle_approve(ctx: CommandContext) -> dict[str, Any]:
    args = ctx.args
    kwargs: dict[str, Any] = {
        "user_id": ctx.user_id,
        "now": ctx.now,
    }
    if "reason" in args:
        kwargs["reason"] = args["reason"]
    if "args_hash" in args:
        kwargs["args_hash"] = args["args_hash"]
    if "tool_policy_hash" in args:
        kwargs["tool_policy_hash"] = args["tool_policy_hash"]
    if "target_versions" in args:
        kwargs["target_versions"] = args["target_versions"]
    result = await approval_service.approve_approval(
        ctx.db, args["approval_id"], **kwargs
    )
    return _approval_result_document(result)


async def _handle_deny(ctx: CommandContext) -> dict[str, Any]:
    args = ctx.args
    kwargs: dict[str, Any] = {"user_id": ctx.user_id, "now": ctx.now}
    if "reason" in args:
        kwargs["reason"] = args["reason"]
    result = await approval_service.deny_approval(
        ctx.db, args["approval_id"], **kwargs
    )
    return _approval_result_document(result)


# ── handler：队列编辑 / 移除 / 继续 ─────────────────────────────────


async def _handle_queue_edit(ctx: CommandContext) -> dict[str, Any]:
    result = await queue_service.edit_inbox_item(
        ctx.db,
        inbox_id=ctx.args["inbox_id"],
        user_id=ctx.user_id,
        payload_json=ctx.args["snapshot"],
        now=ctx.now,
    )
    item = result.item
    return {
        "outcome": "edited",
        "applied": True,
        "inbox_id": item.id,
        "status": item.status,
        "status_reason": item.status_reason,
        "session_id": item.session_id,
        "position": item.position,
        "summary": _summary_to_dict(result.summary),
    }


async def _handle_queue_remove(ctx: CommandContext) -> dict[str, Any]:
    result = await queue_service.remove_inbox_item(
        ctx.db,
        inbox_id=ctx.args["inbox_id"],
        user_id=ctx.user_id,
        limits=ctx.limits,
        now=ctx.now,
    )
    item = result.item
    return {
        "outcome": "removed" if result.changed else "already_removed",
        "applied": bool(result.changed),
        "inbox_id": item.id,
        "status": item.status,
        "status_reason": item.status_reason,
        "session_id": item.session_id,
        "position": item.position,
        "summary": _summary_to_dict(result.summary),
    }


def _continue_result_document(result: Any, *, command_type: str) -> dict[str, Any]:
    dispatch = result.dispatch
    run = dispatch.run if dispatch is not None else None
    return {
        "outcome": "continued" if run is not None else (
            dispatch.outcome if dispatch is not None else "nothing_to_continue"
        ),
        "applied": bool(result.released_item_ids) or run is not None,
        "kind": command_type,
        "released_item_ids": list(result.released_item_ids),
        "run_id": run.id if run is not None else None,
        "dispatched_inbox_id": (
            dispatch.item.id
            if dispatch is not None and dispatch.item is not None
            else None
        ),
        "dispatch_outcome": dispatch.outcome if dispatch is not None else None,
        "summary": _summary_to_dict(result.summary),
    }


async def _handle_continue_one(ctx: CommandContext) -> dict[str, Any]:
    result = await queue_service.continue_one(
        ctx.db,
        user_id=ctx.user_id,
        novel_id=ctx.args["novel_id"],
        thread_key=ctx.args["thread_key"],
        limits=ctx.limits,
        now=ctx.now,
    )
    return _continue_result_document(result, command_type=COMMAND_CONTINUE_ONE)


async def _handle_continue_all(ctx: CommandContext) -> dict[str, Any]:
    result = await queue_service.continue_all(
        ctx.db,
        user_id=ctx.user_id,
        novel_id=ctx.args["novel_id"],
        thread_key=ctx.args["thread_key"],
        limits=ctx.limits,
        now=ctx.now,
    )
    return _continue_result_document(result, command_type=COMMAND_CONTINUE_ALL)


# ── handler：/new、continue_session、clear_archived_session、/auth ──


async def _handle_new(ctx: CommandContext) -> dict[str, Any]:
    args = ctx.args
    novel_id = args["novel_id"]
    thread_key = args["thread_key"]
    await _check_novel_available(ctx.db, user_id=ctx.user_id, novel_id=novel_id)
    await _raise_if_fence_blocked(
        ctx.db, user_id=ctx.user_id, novel_id=novel_id
    )
    thread = await repo.get_thread(
        ctx.db, ctx.user_id, novel_id, thread_key
    )
    active = None
    depth = 0
    if thread is not None:
        active = await repo.get_active_run(
            ctx.db, ctx.user_id, novel_id, thread_key
        )
        if active is not None:
            raise CommandRejectedError(
                "这一轮还在运行，暂时不能新建对话。请等它结束，或先停止当前回复。",
                code="active_run",
                details={"active_run_id": active.id},
            )
        depth = await repo.queue_depth(
            ctx.db, user_id=ctx.user_id, novel_id=novel_id, thread_key=thread_key
        )
        if depth:
            raise CommandRejectedError(
                f"还有 {depth} 条待处理消息，不能新建对话。请先处理或移除它们。",
                code="queue_not_empty",
                details={"pending_count": depth},
            )
    previous = thread.current_session_id if thread is not None else None
    session = await repo.create_session(
        ctx.db,
        user_id=ctx.user_id,
        novel_id=novel_id,
        thread_key=thread_key,
        make_current=True,
        now=ctx.now,
    )
    summary = await repo.thread_queue_summary(
        ctx.db, user_id=ctx.user_id, novel_id=novel_id, thread_key=thread_key
    )
    return {
        "outcome": "created",
        "applied": True,
        "session_id": session.id,
        "previous_session_id": previous,
        "current_session_id": session.id,
        "novel_id": novel_id,
        "thread_key": thread_key,
        "summary": _summary_to_dict(summary),
    }


async def _handle_continue_session(ctx: CommandContext) -> dict[str, Any]:
    args = ctx.args
    session = await repo.get_session(
        ctx.db, args["session_id"], user_id=ctx.user_id
    )
    if session is None:
        raise SessionUnavailableError(
            f"会话不存在或不属于该用户: {args['session_id']}"
        )
    if session.cleared_at is not None:
        raise SessionUnavailableError("会话已清空，不能再继续: " + session.id)
    novel_id = session.novel_id
    thread_key = session.thread_key
    await _raise_if_fence_blocked(
        ctx.db, user_id=ctx.user_id, novel_id=novel_id
    )
    active, depth, _summary = await _thread_state(
        ctx.db, user_id=ctx.user_id, novel_id=novel_id, thread_key=thread_key
    )
    if active is not None or depth:
        raise CommandRejectedError(
            "这个页签还有助手在运行，或还有待处理消息，暂时不能继续这段历史对话。"
            "请等它结束，或先停止并处理完这些消息。",
            code="thread_not_idle",
            details=_thread_idle_details(active, depth),
        )
    thread = await repo.get_thread(
        ctx.db, ctx.user_id, novel_id, thread_key
    )
    previous = thread.current_session_id if thread is not None else None
    kwargs: dict[str, Any] = {
        "user_id": ctx.user_id,
        "novel_id": novel_id,
        "thread_key": thread_key,
        "session_id": session.id,
        "now": ctx.now,
    }
    if "expected_current_session_id" in args:
        kwargs["expected_current_session_id"] = args["expected_current_session_id"]
    try:
        await repo.switch_current_session(ctx.db, **kwargs)
    except repo.CurrentSessionConflictError as exc:
        raise CommandRejectedError(
            "当前状态已变化，请刷新后再试。",
            code="current_session_changed",
            details={"expected_current_session_id": args.get(
                "expected_current_session_id"
            )},
        ) from exc
    return {
        "outcome": "already_current" if previous == session.id else "switched",
        "applied": previous != session.id,
        "session_id": session.id,
        "previous_session_id": previous,
        "current_session_id": session.id,
        "novel_id": novel_id,
        "thread_key": thread_key,
    }


async def _handle_clear_archived_session(ctx: CommandContext) -> dict[str, Any]:
    result = await book_cleanup_service.clear_archived_session(
        ctx.db,
        session_id=ctx.args["session_id"],
        user_id=ctx.user_id,
        now=ctx.now,
    )
    document = result.to_dict()
    document["outcome"] = "already_cleared" if result.already_cleared else "cleared"
    document["applied"] = not result.already_cleared
    return document


async def _handle_auth(ctx: CommandContext) -> dict[str, Any]:
    args = ctx.args
    novel_id = args["novel_id"]
    tier = args.get("tier")
    await scope_service.require_owned_book(
        ctx.db, user_id=ctx.user_id, novel_id=novel_id
    )
    grant = await scope_service.get_book_grant(
        ctx.db, user_id=ctx.user_id, novel_id=novel_id
    )
    previous_raw = grant.tier if grant is not None else None
    previous = (
        scope_service.normalize_grant_tier(previous_raw)
        if previous_raw is not None
        else scope_service.GRANT_TIER_CONFIRM_EACH
    )
    if tier is None:
        return {
            "outcome": "queried",
            "applied": False,
            "novel_id": novel_id,
            "tier": previous,
            "previous_tier": previous,
            "allowed_tiers": list(scope_service.GRANT_TIERS),
        }
    # allow_book 仅有效 MAX 作者可设；降回 confirm_each/查询不设限。旧 allow_all
    # 在 _norm_auth 已规范成 allow_book，同样在这里被拒绝。
    if tier == scope_service.GRANT_TIER_ALLOW_BOOK and not is_max_member():
        raise CommandRejectedError(
            "自动执行是 MAX 专属；升级后我就能在本书内放手干活。",
            code="max_required",
            details={"feature": "assistant-execute", "tier_required": "max"},
        )
    await _raise_if_fence_blocked(
        ctx.db, user_id=ctx.user_id, novel_id=novel_id
    )
    row = await scope_service.set_book_grant(
        ctx.db,
        user_id=ctx.user_id,
        novel_id=novel_id,
        tier=tier,
        now=ctx.now,
    )
    # 无授权行时语义默认是 confirm_each（scope_service 不为此追加事件）。
    effective_previous = (
        previous_raw
        if previous_raw is not None
        else scope_service.GRANT_TIER_CONFIRM_EACH
    )
    changed = effective_previous != tier
    return {
        "outcome": "changed" if changed else "unchanged",
        "applied": changed,
        "novel_id": novel_id,
        "tier": row.tier,
        "previous_tier": previous,
        "allowed_tiers": list(scope_service.GRANT_TIERS),
    }


# ── handler：interaction 命令 ────────────────────────────────────────


async def _handle_interaction(ctx: CommandContext) -> dict[str, Any]:
    args = ctx.args
    interaction_id = args["interaction_id"]
    revision = args["revision"]
    command_type = ctx.command_type
    if command_type == COMMAND_INTERACTION_EDIT:
        result = await interaction_service.edit_interaction(
            ctx.db,
            interaction_id,
            user_id=ctx.user_id,
            final_text=args["final_text"],
            expected_revision=revision,
            now=ctx.now,
        )
    elif command_type == COMMAND_INTERACTION_APPROVE:
        from assistant import memory_consent_service

        result, memory_row = await memory_consent_service.approve_interaction_with_memory(
            ctx.db,
            interaction_id,
            user_id=ctx.user_id,
            final_text=args.get("final_text"),
            expected_revision=revision,
            now=ctx.now,
        )
    elif command_type == COMMAND_INTERACTION_DENY:
        result = await interaction_service.deny_interaction(
            ctx.db,
            interaction_id,
            user_id=ctx.user_id,
            expected_revision=revision,
            now=ctx.now,
        )
    else:
        result = await interaction_service.withdraw_interaction(
            ctx.db,
            interaction_id,
            user_id=ctx.user_id,
            expected_revision=revision,
            now=ctx.now,
        )
    # 与既有 interaction command_* 落库的 result_json 保持同一形状，使两条
    # 幂等入口（本 dispatcher 与既有 command_*）可互相重放彼此的记录。
    document = interaction_service._command_result_document(result)
    if (
        command_type == COMMAND_INTERACTION_APPROVE
        and result.applied
        and memory_row is not None
    ):
        # 作者确认 writing_rule 的终稿 → memory 行 id（后续管理/回执可定位）。
        document["memory_id"] = memory_row.id
        document["memory_kind"] = memory_row.kind
    return document


async def _handle_question_answer(ctx: CommandContext) -> dict[str, Any]:
    args = ctx.args
    result = await question_service.answer_question(
        ctx.db,
        args["question_id"],
        user_id=ctx.user_id,
        expected_revision=args["revision"],
        answers=args["answers"],
        skipped=bool(args.get("skipped")),
        now=ctx.now,
    )
    # 同一进程内 executor 正在等待：事务提交前的唤醒可能读回 pending，
    # waiter 的 0.1s 轮询仍会收口；先 notify 可在提交快速完成时直接唤醒。
    try:
        from assistant.agent_approval_hub import get_approval_hub

        get_approval_hub().notify(str(args["question_id"]))
    except Exception:  # noqa: BLE001 - waiter 轮询兜底
        pass
    return result


# ── handler：账号生命周期 ───────────────────────────────────────────


async def _handle_account_logout(ctx: CommandContext) -> dict[str, Any]:
    result = await account_service.account_logout(
        ctx.db, user_id=ctx.user_id, command_id=None, now=ctx.now
    )
    document = result.to_dict()
    document["command_id"] = ctx.command_id
    document["outcome"] = "logged_out"
    document["applied"] = True
    return document


async def _handle_account_switch(ctx: CommandContext) -> dict[str, Any]:
    result = await account_service.account_switch(
        ctx.db, user_id=ctx.user_id, command_id=None, now=ctx.now
    )
    document = result.to_dict()
    document["command_id"] = ctx.command_id
    document["outcome"] = "switched"
    document["applied"] = True
    return document


async def _handle_account_cleanup(ctx: CommandContext) -> dict[str, Any]:
    state = await account_service.get_account_state(ctx.db, ctx.user_id)
    if state is None or not state.deleted:
        raise CommandRejectedError(
            "该账号没有待清理的删除状态，无需清理。",
            code="account_not_deleted",
        )
    result = await account_service.run_deleted_cleanup(
        ctx.db, user_id=ctx.user_id, now=ctx.now
    )
    document = result.to_dict()
    if result.failed:
        document["outcome"] = "cleanup_failed"
    elif result.cleanup_status == account_service.CLEANUP_STATUS_DONE:
        document["outcome"] = "cleaned" if result.performed else "already_done"
    else:
        document["outcome"] = "cleanup_not_finished"
    document["applied"] = bool(result.performed)
    document["retry"] = ctx.command_type == COMMAND_ACCOUNT_CLEANUP_RETRY
    return document


# ── handler：产物采纳 / undo effect（不伪造领域副作用）──────────────


async def _handle_adopt_artifact(ctx: CommandContext) -> dict[str, Any]:
    """显式采纳一张可写世界草案：业务写 + effect + adopted + 事件同一事务。

    - 只允许持久 ``status='draft'`` 且形状可写（world.*）的产物卡；已 adopted /
      read_only / 形状不对 → 409 明确拒绝，不写业务值。
    - 目标版本已变化不拒绝：按当前版本写入，收据带 ``version_changed`` 提示；写
      effect 的 version_before/version_after 仍由 adapter 记录，撤销沿用版本保护。
    - 同 command id 重放由外层 ``agent_commands`` 幂等返回首次结果；不同命令 id
      再次采纳同一张已 adopted 卡 → 409 ``artifact_already_adopted``（刷新语义）。
    """
    artifact_id = ctx.args["artifact_id"]
    artifact = await ctx.db.get(AgentArtifact, artifact_id)
    if artifact is None:
        raise ArtifactNotFoundError("产物卡不存在或不属于当前用户。")
    session = await repo.get_session(
        ctx.db, artifact.session_id, user_id=ctx.user_id
    )
    if session is None or session.cleared_at is not None:
        raise ArtifactNotFoundError("产物卡不存在或不属于当前用户。")
    if session.novel_id != ctx.novel_id:
        raise ArtifactNotFoundError("产物卡不存在或不属于当前用户。")
    payload = artifact_service.decode_payload(artifact.payload_json)
    if artifact.status == artifact_service.ARTIFACT_STATUS_ADOPTED:
        raise CommandRejectedError(
            "这张产物已经采纳过了，请刷新卡片查看最新状态。",
            code="artifact_already_adopted",
            details={
                "artifact_id": artifact.id,
                "status": artifact.status,
                "adopted_at": _iso(artifact.adopted_at),
            },
        )
    target = artifact_service.classify_adopt_target(artifact.kind, payload)
    if artifact.status != artifact_service.ARTIFACT_STATUS_DRAFT or target is None:
        raise CommandRejectedError(
            "这张产物不能采纳：内容形状不可写或卡片已不是草案状态。",
            code="artifact_not_adoptable",
            details={
                "artifact_id": artifact.id,
                "status": artifact.status,
                "kind": artifact.kind,
            },
        )
    if "choice_indices" in ctx.args and not (
        target.flavor == "hooks" and target.field == "draft"
    ):
        raise CommandRejectedError(
            "这张产物不支持多选候选，请使用对应的选择字段。",
            code="artifact_invalid_choice",
        )
    current_version = await artifact_service.current_target_version(
        ctx.db, novel_id=ctx.novel_id, target_key=target.target_key
    )
    if current_version is None:
        raise CommandRejectedError(
            "这张产物的目标设定当前不可写，不能采纳。",
            code="artifact_not_adoptable",
            details={"artifact_id": artifact.id, "target_key": artifact.target_key},
        )
    expected = ctx.args.get("expected_target_version")
    version_changed = bool(
        (
            artifact.target_version is not None
            and str(current_version) != str(artifact.target_version)
        )
        or (expected is not None and str(current_version) != str(expected))
    )
    if target.flavor == "hooks" and target.field == "payoff":
        # Payoff content drift is checked against base_hook_snapshot in the
        # adopt service (and rejects); timestamp-only changes must not claim
        # the target content changed on an otherwise identical write.
        version_changed = False
    if not artifact.run_id:
        raise CommandRejectedError(
            "这张产物所属的运行已不可用，无法写入并保留撤销。",
            code="artifact_run_unavailable",
            details={"artifact_id": artifact.id},
        )
    run = await repo.get_run(ctx.db, artifact.run_id, user_id=ctx.user_id)
    if (
        run is None
        or run.session_id != session.id
        or run.novel_id != ctx.novel_id
    ):
        raise CommandRejectedError(
            "这张产物所属的运行已不可用，无法写入并保留撤销。",
            code="artifact_run_unavailable",
            details={"artifact_id": artifact.id},
        )

    await _raise_if_fence_blocked(
        ctx.db, user_id=ctx.user_id, novel_id=ctx.novel_id
    )
    from assistant import agent_artifact_adopt_service as adopt_service

    try:
        write_result = await adopt_service.apply_artifact_adoption(
            ctx.db,
            artifact_id=artifact.id,
            run_id=artifact.run_id,
            user_id=ctx.user_id,
            target=target,
            payload=payload if isinstance(payload, Mapping) else {},
            args=ctx.args,
        )
    except adopt_service.ArtifactAdoptError as exc:
        raise CommandRejectedError(
            exc.message, code=exc.code, details=exc.details
        ) from exc
    except effect_service.WriteEffectError as exc:
        raise CommandRejectedError(
            str(exc), code=exc.code, details=exc.details
        ) from exc

    adopted_at = ctx.now or _utcnow()
    # 条件更新 + 同事务：两个不同 command id 并发时只允许一个把 draft → adopted；
    # 后到的那个在写锁释放后看到 status 已变，回滚自己的全部写入。
    from sqlalchemy import update as sa_update

    claimed = await ctx.db.execute(
        sa_update(AgentArtifact)
        .where(
            AgentArtifact.id == artifact.id,
            AgentArtifact.status == artifact_service.ARTIFACT_STATUS_DRAFT,
        )
        .values(
            status=artifact_service.ARTIFACT_STATUS_ADOPTED,
            adopted_at=adopted_at,
        )
        .execution_options(synchronize_session=False)
    )
    if claimed.rowcount != 1:
        raise CommandRejectedError(
            "这张产物已经被其它请求处理，请刷新卡片查看最新状态。",
            code="artifact_already_adopted",
            details={"artifact_id": artifact.id},
        )
    artifact.status = artifact_service.ARTIFACT_STATUS_ADOPTED
    artifact.adopted_at = adopted_at
    await ctx.db.flush()

    # 同事务事件：所有窗口按服务端 adopted 状态更新卡面（write.effect 已由
    # adapter 发出，用同一 run 的会话事件流）。
    event_body = artifact_service.artifact_event_payload(
        artifact, stale=False, adoptable=False
    )
    await repo.append_event(
        ctx.db,
        session.id,
        event_type="tool.artifact",
        payload_json=event_body,
        run_id=artifact.run_id,
        user_id=ctx.user_id,
    )

    effects = list(write_result.get("effects") or [])
    effect_ids = [
        str(effect.get("id"))
        for effect in effects
        if isinstance(effect, Mapping) and effect.get("id")
    ]
    message = (
        "这张产物生成后目标内容已有更新，已按当前版本写入；可在写回执中撤销。"
        if version_changed
        else str(write_result.get("message") or "已写入并保存。")
    )
    document = dict(write_result)
    document.update(
        {
            "outcome": "adopted",
            "applied": True,
            "artifact_id": artifact.id,
            "artifact_status": artifact_service.ARTIFACT_STATUS_ADOPTED,
            "adopted_at": _iso(adopted_at),
            "target_key": artifact.target_key,
            "target_version": artifact.target_version,
            "current_target_version": str(current_version),
            "version_changed": version_changed,
            "stale": version_changed,
            "changed": bool(write_result.get("changed")),
            "effect_id": effect_ids[0] if effect_ids else None,
            "effect_ids": effect_ids,
            "artifact": {
                "id": artifact.id,
                "kind": artifact.kind,
                "status": artifact_service.ARTIFACT_STATUS_ADOPTED,
                "adopted_at": _iso(adopted_at),
                "target_key": artifact.target_key,
                "target_version": artifact.target_version,
            },
            "message": message,
        }
    )
    if expected is not None:
        document["expected_target_version"] = expected
    return document


async def _handle_undo_effect(ctx: CommandContext) -> dict[str, Any]:
    """撤销一条写 effect：服务端版本保护 + 命令幂等占位同一 SAVEPOINT。

    失败（已撤销/冲突/无 adapter）由 effect 服务抛结构化异常，这里映射为
    CommandRejectedError；外层 SAVEPOINT 回滚，不残留命令占位，也不留下
    业务值/effect/事件半写。
    """
    await _raise_if_fence_blocked(
        ctx.db, user_id=ctx.user_id, novel_id=ctx.novel_id
    )
    try:
        return await effect_service.undo_effect(
            ctx.db,
            effect_id=ctx.args["effect_id"],
            user_id=ctx.user_id,
            expected_version=ctx.args.get("expected_version"),
            now=ctx.now,
        )
    except effect_service.WriteEffectError as exc:
        raise CommandRejectedError(
            str(exc), code=exc.code, details=exc.details
        ) from exc


async def _handle_compact(ctx: CommandContext) -> dict[str, Any]:
    args = ctx.args
    novel_id = args["novel_id"]
    thread_key = args["thread_key"]
    await _check_novel_available(ctx.db, user_id=ctx.user_id, novel_id=novel_id)
    await _raise_if_fence_blocked(ctx.db, user_id=ctx.user_id, novel_id=novel_id)
    thread = await repo.get_thread(ctx.db, ctx.user_id, novel_id, thread_key)
    session_id = (
        str(getattr(thread, "current_session_id", "") or "")
        if thread is not None
        else ""
    )
    if not session_id:
        return {
            "outcome": "no_content",
            "applied": False,
            "session_id": None,
            "compaction_id": None,
            "covered_through_seq": 0,
            "previous_covered_through_seq": 0,
            "model": None,
            "before": None,
            "after": None,
            "usage": {},
            "usage_reported": False,
            "reason": "no_session",
        }
    try:
        result = await compaction_service.compact_session(
            ctx.db,
            session_id=session_id,
            user_id=ctx.user_id,
            novel_id=novel_id,
            thread_key=thread_key,
            trigger=compaction_service.TRIGGER_MANUAL,
            command_id=ctx.command_id,
            now=ctx.now,
            require_idle=True,
        )
    except compaction_service.CompactionError as exc:
        raise CommandRejectedError(
            str(exc), code=exc.code, details=exc.details
        ) from exc
    return result.to_dict()


# ── 命令注册表 ──────────────────────────────────────────────────────


_COMMANDS: dict[str, CommandSpec] = {}


def _validate_command_type_name(command_type: Any) -> str:
    if not isinstance(command_type, str) or not command_type:
        raise CommandValidationError("command_type 必须是 1..64 字符的字符串")
    if len(command_type) > 64:
        raise CommandValidationError("command_type 超过 64 字符")
    if not _NAME_RE.match(command_type):
        raise CommandValidationError(
            f"command_type 只能由字母/数字/下划线/点/连字符组成: {command_type!r}"
        )
    return command_type


def _canonical_command_type(command_type: Any) -> str:
    if isinstance(command_type, str) and command_type in COMMAND_ALIASES:
        return COMMAND_ALIASES[command_type]
    return _validate_command_type_name(command_type)


def get_command_spec(command_type: str) -> CommandSpec | None:
    """按（含别名的）命令类型读取登记信息；未登记返回 None。"""
    name = _canonical_command_type(command_type)
    return _COMMANDS.get(name)


def register_command_handler(
    command_type: str,
    *,
    handler: CommandHandler,
    normalize: Normalizer | None = None,
    resolve_scope: ScopeResolver | None = None,
    description: str = "",
    replace: bool = False,
) -> CommandSpec:
    """登记/替换真实命令 handler（扩展接口；``replace=True`` 才可覆盖）。

    替换 deferred 能力时可不传 ``normalize``/``resolve_scope``：沿用该命令
    已登记的规范（例如 ``compact`` 已有的 payload 校验与线程作用域解析）。
    自定义命令默认：payload 必须是 JSON 对象、作用域全部为空。
    """
    if isinstance(command_type, str) and command_type in COMMAND_ALIASES:
        raise CommandValidationError(f"{command_type!r} 是别名，不能用来登记命令")
    name = _validate_command_type_name(command_type)
    if not callable(handler):
        raise TypeError("handler 必须可调用")
    existing = _COMMANDS.get(name)
    if existing is not None and not replace:
        raise CommandValidationError(f"命令类型已登记: {name}")
    if existing is not None:
        normalize = normalize or existing.normalize
        resolve_scope = resolve_scope or existing.resolve_scope
    spec = CommandSpec(
        command_type=name,
        handler=handler,
        normalize=normalize or _generic_normalizer,
        resolve_scope=resolve_scope or _resolve_empty_scope,
        description=description,
        deferred_reason=None,
        dependencies=(),
    )
    _COMMANDS[name] = spec
    return spec


def register_deferred_command(
    command_type: str,
    *,
    reason: str,
    dependencies: tuple[str, ...] = (),
    normalize: Normalizer | None = None,
    resolve_scope: ScopeResolver | None = None,
    description: str = "",
    replace: bool = False,
) -> CommandSpec:
    """登记一个明确 deferred 的命令类型（dispatch 时抛 CommandDeferredError）。"""
    if isinstance(command_type, str) and command_type in COMMAND_ALIASES:
        raise CommandValidationError(f"{command_type!r} 是别名，不能用来登记命令")
    name = _validate_command_type_name(command_type)
    if not isinstance(reason, str) or not reason:
        raise CommandValidationError("deferred reason 不能为空")
    existing = _COMMANDS.get(name)
    if existing is not None and not replace:
        raise CommandValidationError(f"命令类型已登记: {name}")
    if existing is not None:
        normalize = normalize or existing.normalize
        resolve_scope = resolve_scope or existing.resolve_scope

    async def _deferred_handler(ctx: CommandContext) -> dict[str, Any]:
        raise CommandDeferredError(
            command_type=name,
            reason=reason,
            dependencies=tuple(dependencies),
            command_id=ctx.command_id,
        )

    spec = CommandSpec(
        command_type=name,
        handler=_deferred_handler,
        normalize=normalize or _generic_normalizer,
        resolve_scope=resolve_scope or _resolve_empty_scope,
        description=description,
        deferred_reason=reason,
        dependencies=tuple(dependencies),
    )
    _COMMANDS[name] = spec
    return spec


def unregister_command_handler(command_type: str) -> bool:
    """移除一个已登记命令（主要供扩展/测试清理；内置命令请谨慎）。"""
    name = _canonical_command_type(command_type)
    return _COMMANDS.pop(name, None) is not None


def list_command_specs() -> list[dict[str, Any]]:
    """自省：全部已登记命令的类型、说明与 deferred 状态。"""
    specs = []
    for name in sorted(_COMMANDS):
        spec = _COMMANDS[name]
        specs.append(
            {
                "command_type": name,
                "description": spec.description,
                "deferred": spec.deferred_reason is not None,
                "reason": spec.deferred_reason,
                "dependencies": list(spec.dependencies),
            }
        )
    return specs


def is_command_deferred(command_type: str) -> bool:
    spec = get_command_spec(command_type)
    return bool(spec is not None and spec.deferred_reason is not None)


def _generic_normalizer(payload: Any, command_id: str) -> dict[str, Any]:
    return _as_object(payload)


# ── dispatch：幂等 / 事务 ───────────────────────────────────────────


def _validate_envelope(command_id: Any, user_id: Any) -> None:
    if (
        not isinstance(command_id, str)
        or not command_id
        or len(command_id) > 64
    ):
        raise CommandValidationError("command_id 必须是 1..64 字符的字符串")
    if not isinstance(user_id, str) or not user_id or len(user_id) > 64:
        raise CommandValidationError("user_id 必须是 1..64 字符的字符串")


async def _ensure_replay_compatible(
    db: AsyncSession,
    existing: AgentCommand,
    *,
    command_type: str,
    args: Mapping[str, Any],
    spec: CommandSpec,
    user_id: str,
) -> None:
    if existing.user_id != user_id:
        raise CommandConflictError(
            f"command_id 已被其它用户使用: {existing.command_id}"
        )
    if existing.type != command_type:
        raise CommandConflictError(
            f"command_id 已用于其它命令类型: {existing.command_id}"
        )
    stored_canonical = _canonical_payload_text(existing.payload_json)
    if stored_canonical is None:
        raise CommandError(f"命令 {existing.command_id} 的 payload 不是合法 JSON")
    if stored_canonical != _canonical_json(args):
        raise CommandConflictError(
            f"command_id 重放载荷不一致: {existing.command_id}"
        )
    # 作用域由 payload/目标记录确定性推导；若目标记录仍可解析，再复核一次，
    # 保证“同 id 不同作用域”也会被拒绝（记录已清理时无法解析，按已存签名）。
    try:
        scope = await spec.resolve_scope(db, args, user_id) or {}
    except repo.AgentRepositoryError:
        scope = {}
    for key in _SCOPE_KEYS:
        value = scope.get(key)
        if value is not None and value != getattr(existing, key):
            raise CommandConflictError(
                f"command_id 重放作用域不一致: {existing.command_id}"
            )


def _receipt_from_row(
    row: AgentCommand,
    *,
    args: Mapping[str, Any],
    replayed: bool,
) -> CommandReceipt:
    if row.result_json is None:
        raise CommandInProgressError(
            f"命令 {row.command_id} 已占位但结果尚未写入，请稍后使用同一 command id 重试。"
        )
    try:
        result = json.loads(row.result_json)
    except (TypeError, ValueError) as exc:
        raise CommandError(f"命令 {row.command_id} 的结果不是合法 JSON") from exc
    if not isinstance(result, dict):
        raise CommandError(f"命令 {row.command_id} 的结果格式非法")
    try:
        stored_payload = json.loads(row.payload_json)
    except (TypeError, ValueError):
        stored_payload = dict(args)
    if not isinstance(stored_payload, dict):
        stored_payload = dict(args)
    return CommandReceipt(
        command_id=row.command_id,
        command_type=row.type,
        user_id=row.user_id,
        novel_id=row.novel_id,
        thread_key=row.thread_key,
        session_id=row.session_id,
        payload=stored_payload,
        result=result,
        replayed=replayed,
        persisted=True,
    )


async def _dispatch_command_once(
    db: AsyncSession,
    *,
    command_id: str,
    user_id: str,
    command_type: str,
    payload: Any = None,
    now: datetime | None = None,
    limits: RuntimeLimits | None = None,
    receipt_request_id: str | None = None,
) -> CommandReceipt:
    """统一命令执行入口（幂等 + 同事务占位；见模块 docstring）。

    ``receipt_request_id`` 是 HTTP 信封上的客户端 requestId（兼容旧调用为空）。
    首次执行且 handler 结果没有 ``request_id`` 时写入原结果并随命令幂等落库，
    使 ``POST /commands`` 收据与 ``GET /commands/{command_id}`` 查询稳定一致；
    submit_input 的 request_id 已在其 result 中，不受影响。
    """
    _validate_envelope(command_id, user_id)
    command_type = _canonical_command_type(command_type)
    spec = _COMMANDS.get(command_type)
    existing = await repo.get_command(db, command_id)
    if existing is not None:
        # 同 id 不同用户/类型先于载荷校验拒绝：即便新类型下 payload 本身
        # 不合法，也应稳定得到 CommandConflictError（不泄漏他人的原结果）。
        if existing.user_id != user_id:
            raise CommandConflictError(
                f"command_id 已被其它用户使用: {existing.command_id}"
            )
        if existing.type != command_type:
            raise CommandConflictError(
                f"command_id 已用于其它命令类型: {existing.command_id}"
            )
        if spec is None:
            raise CommandUnknownTypeError(
                f"未知命令类型: {command_type!r}（未注册，也没有 deferred 登记）"
            )
        try:
            args = spec.normalize(payload, command_id)
        except CommandValidationError as exc:
            raise CommandConflictError(
                f"command_id 重放载荷不一致: {existing.command_id}"
            ) from exc
        await _ensure_replay_compatible(
            db, existing, command_type=command_type, args=args, spec=spec,
            user_id=user_id,
        )
        return _receipt_from_row(existing, args=args, replayed=True)
    if spec is None:
        raise CommandUnknownTypeError(
            f"未知命令类型: {command_type!r}（未注册，也没有 deferred 登记）"
        )
    args = spec.normalize(payload, command_id)

    if command_type in ACCOUNT_CLEANUP_COMMANDS:
        state = await account_service.get_account_state(db, user_id)
        if state is None or not state.deleted:
            raise CommandRejectedError(
                "该账号没有待清理的删除状态，无需清理。",
                code="account_not_deleted",
            )
        if state.cleanup_status == account_service.CLEANUP_STATUS_DONE:
            # 已 done：清理矩阵已删除全部 agent_commands；直接按持久账号
            # 状态返回幂等空操作，不再写入任何一行。
            ctx = CommandContext(
                db=db,
                command_id=command_id,
                user_id=user_id,
                command_type=command_type,
                args=args,
                novel_id=None,
                thread_key=None,
                session_id=None,
                now=now,
                limits=limits,
            )
            result = _result_dict(await spec.handler(ctx))
            if receipt_request_id and "request_id" not in result:
                result["request_id"] = receipt_request_id
            return CommandReceipt(
                command_id=command_id,
                command_type=command_type,
                user_id=user_id,
                novel_id=None,
                thread_key=None,
                session_id=None,
                payload=dict(args),
                result=result,
                replayed=False,
                persisted=False,
            )
    else:
        if await account_service.is_account_deleted(db, user_id):
            raise account_service.AccountDeletedError(user_id)

    scope = await spec.resolve_scope(db, args, user_id) or {}
    novel_id = scope.get("novel_id")
    thread_key = scope.get("thread_key")
    session_id = scope.get("session_id")

    ctx = CommandContext(
        db=db,
        command_id=command_id,
        user_id=user_id,
        command_type=command_type,
        args=args,
        novel_id=novel_id,
        thread_key=thread_key,
        session_id=session_id,
        now=now,
        limits=limits,
    )
    result: dict[str, Any] = {}
    persisted = True
    # 占位、业务写入、结果必须处在同一个 SAVEPOINT 里：本仓 SQLite 驱动
    # 下 SAVEPOINT 是实际事务边界，失败回滚会同时清掉占位与业务写入，
    # 不会残留 result_json 为空的命令行（与 interaction command_* 同法）。
    async with db.begin_nested():
        try:
            row, created = await repo.claim_command(
                db,
                command_id=command_id,
                user_id=user_id,
                command_type=command_type,
                payload_json=args,
                novel_id=novel_id,
                thread_key=thread_key,
                session_id=session_id,
            )
        except RepositoryCommandConflictError as exc:
            raise CommandConflictError(str(exc)) from exc
        except IntegrityError as exc:
            raise CommandInProgressError(
                "命令正在由另一请求处理，请稍后使用同一 command id 重试。"
            ) from exc
        if not created:
            await _ensure_replay_compatible(
                db, row, command_type=command_type, args=args, spec=spec,
                user_id=user_id,
            )
            return _receipt_from_row(row, args=args, replayed=True)
        result = _result_dict(await spec.handler(ctx))
        if receipt_request_id and "request_id" not in result:
            result["request_id"] = receipt_request_id
        row_after = await repo.get_command(db, command_id)
        if row_after is None:
            if command_type in ACCOUNT_CLEANUP_COMMANDS:
                # 成功账号清理已按清理矩阵删除全部 agent_commands（含
                # 本次占位）；回执按持久账号状态幂等，不再回写。
                persisted = False
            else:
                raise CommandError(
                    "命令占位在执行中被删除，无法保存幂等结果: " + command_id
                )
        else:
            await repo.complete_command(db, command_id, result)
    return CommandReceipt(
        command_id=command_id,
        command_type=command_type,
        user_id=user_id,
        novel_id=novel_id,
        thread_key=thread_key,
        session_id=session_id,
        payload=dict(args),
        result=result,
        replayed=False,
        persisted=persisted,
    )


async def dispatch_command(
    db: AsyncSession,
    *,
    command_id: str,
    user_id: str,
    command_type: str,
    payload: Any = None,
    now: datetime | None = None,
    limits: RuntimeLimits | None = None,
    receipt_request_id: str | None = None,
) -> CommandReceipt:
    """统一命令执行入口（幂等 + 同事务占位；见模块 docstring）。

    正常等待审批的 gate 在后台续租/落 gate 事件时，可能与新命令的首个
    SELECT 交错：SQLite 的延迟事务会先读快照，随后 INSERT 升级写锁时返回
    ``database is locked``（WAL busy-snapshot，busy_timeout 不会等）。命令若
    在调用时没有未提交事务（HTTP/worker 的常规新 session），这里有限重试
    整个 dispatch：回滚到新快照后用**同一 command id** 重放，幂等语义不变；
    若已有调用方事务或重试仍冲突，维持原有可重试的 CommandInProgressError。
    """
    was_idle = not db.in_transaction()
    max_attempts = 4 if was_idle else 1
    for attempt in range(max_attempts):
        try:
            return await _dispatch_command_once(
                db,
                command_id=command_id,
                user_id=user_id,
                command_type=command_type,
                payload=payload,
                now=now,
                limits=limits,
                receipt_request_id=receipt_request_id,
            )
        except OperationalError as exc:
            text_value = str(exc).lower()
            is_busy = "locked" in text_value or "busy" in text_value
            if not is_busy:
                raise
            if was_idle and attempt < max_attempts - 1:
                await db.rollback()
                await asyncio.sleep(0.02 * (attempt + 1))
                continue
            raise CommandInProgressError(
                "命令正在由另一请求处理，请稍后使用同一 command id 重试。"
            ) from exc
    raise CommandError("命令分发重试耗尽，请稍后使用同一 command id 重试。")


def command_error_to_dict(exc: BaseException) -> dict[str, Any]:
    """把命令/领域异常映射成可序列化的可读结果（供路由/本地后端使用）。"""
    if isinstance(exc, CommandRejectedError):
        return exc.to_dict()
    out: dict[str, Any] = {
        "ok": False,
        "code": str(getattr(exc, "code", None) or type(exc).__name__),
        "message": str(exc),
    }
    details: dict[str, Any] = {}
    for name in _ERROR_EXTRA_ATTRS:
        if hasattr(exc, name):
            value = getattr(exc, name)
            if value is not None and not callable(value):
                details[name] = value
    raw_details = getattr(exc, "details", None)
    if isinstance(raw_details, Mapping):
        details.update(raw_details)
    if details:
        out["details"] = details
    return out


def new_command_id() -> str:
    """生成一个稳定 id 的辅助（路由/客户端仍可自行生成并重试同一个 id）。"""
    return str(uuid.uuid4())


# ── 内置命令登记 ────────────────────────────────────────────────────

_INTERACTION_DESCRIPTIONS = {
    COMMAND_INTERACTION_EDIT: "作者修改待确认交互文本",
    COMMAND_INTERACTION_APPROVE: "作者确认待确认交互（可带最终文本）",
    COMMAND_INTERACTION_DENY: "作者拒绝待确认交互",
    COMMAND_INTERACTION_WITHDRAW: "作者撤下待确认交互",
}


def _register_builtin_commands() -> None:
    builtins: list[CommandSpec] = [
        CommandSpec(
            command_type=COMMAND_SUBMIT_INPUT,
            handler=_handle_submit_input,
            normalize=_norm_submit_input,
            resolve_scope=_scope_from_thread_args,
            description="提交用户输入到线程队列（必要时启动 run）并写用户消息",
        ),
        CommandSpec(
            command_type=COMMAND_CANCEL_RUN,
            handler=_handle_cancel_run,
            normalize=_norm_cancel_run,
            resolve_scope=_resolve_cancel_run,
            description="停止当前 run：收口 cancelled、暂停队列、取消未决审批",
        ),
        CommandSpec(
            command_type=COMMAND_APPROVE,
            handler=_handle_approve,
            normalize=_norm_approve,
            resolve_scope=_resolve_approval,
            description="批准 pending 审批（可带执行前复核参数）",
        ),
        CommandSpec(
            command_type=COMMAND_DENY,
            handler=_handle_deny,
            normalize=_norm_deny,
            resolve_scope=_resolve_approval,
            description="拒绝 pending 审批",
        ),
        CommandSpec(
            command_type=COMMAND_QUEUE_EDIT,
            handler=_handle_queue_edit,
            normalize=_norm_queue_edit,
            resolve_scope=_resolve_inbox,
            description="替换待处理队列项的提交快照；带 text 时同步待处理用户消息正文",
        ),
        CommandSpec(
            command_type=COMMAND_QUEUE_REMOVE,
            handler=_handle_queue_remove,
            normalize=_norm_queue_remove,
            resolve_scope=_resolve_inbox,
            description="移除待处理队列项并立即释放队列名额",
        ),
        CommandSpec(
            command_type=COMMAND_CONTINUE_ONE,
            handler=_handle_continue_one,
            normalize=_thread_scope_normalizer(COMMAND_CONTINUE_ONE),
            resolve_scope=_resolve_thread_payload_scope,
            description="显式继续队首一条待处理项",
        ),
        CommandSpec(
            command_type=COMMAND_CONTINUE_ALL,
            handler=_handle_continue_all,
            normalize=_thread_scope_normalizer(COMMAND_CONTINUE_ALL),
            resolve_scope=_resolve_thread_payload_scope,
            description="全部继续：待处理项转 queued 并按序自动执行",
        ),
        CommandSpec(
            command_type=COMMAND_NEW,
            handler=_handle_new,
            normalize=_thread_scope_normalizer(COMMAND_NEW),
            resolve_scope=_resolve_thread_payload_scope,
            description="/new：线程空闲时新建并切换空会话（不搬队列）",
        ),
        CommandSpec(
            command_type=COMMAND_COMPACT,
            handler=_handle_compact,
            normalize=_thread_scope_normalizer(COMMAND_COMPACT),
            resolve_scope=_resolve_thread_payload_scope,
            description="/compact：空闲线程显式压缩上下文（幂等、写入 durable compaction）",
        ),
        CommandSpec(
            command_type=COMMAND_CONTINUE_SESSION,
            handler=_handle_continue_session,
            normalize=_norm_continue_session,
            resolve_scope=_resolve_continue_session,
            description="显式继续历史会话：线程空闲时仅切换 current 指针",
        ),
        CommandSpec(
            command_type=COMMAND_CLEAR_ARCHIVED_SESSION,
            handler=_handle_clear_archived_session,
            normalize=_norm_clear_archived_session,
            resolve_scope=_resolve_clear_archived,
            description="清空非当前归档会话（墓碑；保留书级资产）",
        ),
        CommandSpec(
            command_type=COMMAND_AUTH,
            handler=_handle_auth,
            normalize=_norm_auth,
            resolve_scope=_resolve_auth_scope,
            description="/auth：查询或设置书级授权档位",
        ),
        CommandSpec(
            command_type=COMMAND_ADOPT_ARTIFACT,
            handler=_handle_adopt_artifact,
            normalize=_norm_adopt_artifact,
            resolve_scope=_resolve_adopt_artifact,
            description="采纳可写产物（服务端写设定 + effect + adopted + 事件）",
        ),
        CommandSpec(
            command_type=COMMAND_UNDO_EFFECT,
            handler=_handle_undo_effect,
            normalize=_norm_undo_effect,
            resolve_scope=_resolve_undo_effect,
            description="撤销写入 effect（服务端版本保护；已撤销/后续修改拒绝）",
        ),
        CommandSpec(
            command_type=COMMAND_ACCOUNT_LOGOUT,
            handler=_handle_account_logout,
            normalize=_account_reason_normalizer(COMMAND_ACCOUNT_LOGOUT, "logout"),
            resolve_scope=_resolve_empty_scope,
            description="显式登出：fence→取消 run→队列 held_after_logout",
        ),
        CommandSpec(
            command_type=COMMAND_ACCOUNT_SWITCH,
            handler=_handle_account_switch,
            normalize=_account_reason_normalizer(
                COMMAND_ACCOUNT_SWITCH, "account_switch"
            ),
            resolve_scope=_resolve_empty_scope,
            description="显式换号：与登出同语义，原因 account_switch",
        ),
        CommandSpec(
            command_type=COMMAND_ACCOUNT_CLEANUP,
            handler=_handle_account_cleanup,
            normalize=_norm_empty,
            resolve_scope=_resolve_empty_scope,
            description="执行显式 deleted 账号的清理（幂等，状态驱动）",
        ),
        CommandSpec(
            command_type=COMMAND_ACCOUNT_CLEANUP_RETRY,
            handler=_handle_account_cleanup,
            normalize=_norm_empty,
            resolve_scope=_resolve_empty_scope,
            description="重试 deleted 账号清理（幂等，状态驱动）",
        ),
    ]
    for command_type in (
        COMMAND_INTERACTION_EDIT,
        COMMAND_INTERACTION_APPROVE,
        COMMAND_INTERACTION_DENY,
        COMMAND_INTERACTION_WITHDRAW,
    ):
        builtins.append(
            CommandSpec(
                command_type=command_type,
                handler=_handle_interaction,
                normalize=_interaction_normalizer(command_type),
                resolve_scope=_resolve_interaction,
                description=_INTERACTION_DESCRIPTIONS[command_type],
            )
        )
    builtins.extend(
        [
            CommandSpec(
                command_type=COMMAND_QUESTION_ANSWER,
                handler=_handle_question_answer,
                normalize=_norm_question_answer,
                resolve_scope=_resolve_question,
                description="回答 pending 用户问题（按 revision 幂等保护，答案回给等待中的工具）",
            )
        ]
    )
    for spec in builtins:
        _COMMANDS[spec.command_type] = spec


_register_builtin_commands()


__all__ = [
    "ACCOUNT_CLEANUP_COMMANDS",
    "COMMAND_ACCOUNT_CLEANUP",
    "COMMAND_ACCOUNT_CLEANUP_RETRY",
    "COMMAND_ACCOUNT_LOGOUT",
    "COMMAND_ACCOUNT_SWITCH",
    "COMMAND_ADOPT_ARTIFACT",
    "COMMAND_ALIASES",
    "COMMAND_APPROVE",
    "COMMAND_AUTH",
    "COMMAND_CANCEL_RUN",
    "COMMAND_CLEAR_ARCHIVED_SESSION",
    "COMMAND_COMPACT",
    "COMMAND_CONTINUE_ALL",
    "COMMAND_CONTINUE_ONE",
    "COMMAND_CONTINUE_SESSION",
    "COMMAND_DENY",
    "COMMAND_INTERACTION_APPROVE",
    "COMMAND_INTERACTION_DENY",
    "COMMAND_INTERACTION_EDIT",
    "COMMAND_INTERACTION_WITHDRAW",
    "COMMAND_NEW",
    "COMMAND_QUEUE_EDIT",
    "COMMAND_QUEUE_REMOVE",
    "COMMAND_SUBMIT_INPUT",
    "COMMAND_UNDO_EFFECT",
    "CommandConflictError",
    "CommandContext",
    "CommandDeferredError",
    "CommandError",
    "CommandHandler",
    "CommandInProgressError",
    "CommandReceipt",
    "CommandRejectedError",
    "CommandSpec",
    "CommandUnknownTypeError",
    "CommandValidationError",
    "command_error_to_dict",
    "dispatch_command",
    "get_command_spec",
    "is_command_deferred",
    "list_command_specs",
    "new_command_id",
    "register_command_handler",
    "register_deferred_command",
    "unregister_command_handler",
]
