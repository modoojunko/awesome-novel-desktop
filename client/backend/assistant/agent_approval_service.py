"""c-agent-runtime-sqlite 2.4：``agent_approvals`` 绑定、失效状态与执行前复核。

职责边界（**不**实现 worker/模型循环/队列等待状态/命令分发/route/UI）：

- 创建 **runtime** 审批：非空 run_id、run 必须处于活跃态
  （running/waiting_approval/cancelling），且 user/novel/thread/session/message
  归属与 run 一致；message 必须存在、属于该 run 的会话且未清空。记录
  tool_call_id/tool_name、``args_json``/``args_hash``、
  ``preview_json``/``preview_hash``、``human_only``、``target_versions_json``、
  ``tool_policy_hash``、``binding_hash`` 与 ``expires_at``。run 的
  ``policy_snapshot_json`` / ``model_snapshot_json`` 不改写、不复制到审批行，
  通过 :func:`read_approval_audit` 从 run 审计。
- ``binding_hash`` 必须覆盖 ``args_hash``、``preview_hash``、
  ``target_versions_json``、``tool_policy_hash``；canonical hash 助手见
  :func:`canonical_json` / :func:`compute_binding_hash` / :func:`build_binding`。
- 状态机：``pending → approved/denied/expired/cancelled/superseded``；已批准
  但未执行的卡在绑定变化、到期或 run 不可用时也可以
  ``approved → superseded/expired/cancelled``（这是“批准后执行前复核失败”
  的唯一出边，不提供独立撤销当前授权的命令/事件）。``denied/expired/
  cancelled/superseded`` 终态不可逆。
- 幂等：重复批准/拒绝返回原态且不二次写事件；终态迟到操作返回已处理/
  已失效且不改写。
- 执行前复核 :func:`validate_for_execution` 返回 :class:`ExecutionCheck`。
  参数 hash / 目标版本 / 工具策略 hash 与绑定不一致时不得执行：旧 pending
  或已批准未执行卡转 ``superseded``，如提供 ``replacement`` 则**同事务**
  追加绑定新预览的新 ``pending`` 卡（同一 run 可共存，记录
  ``supersedes_approval_id``/``superseded_by_approval_id``）。旧卡即使新卡
  之后被拒绝/过期也不恢复。批准前到期 → ``expired``；run 被停止 →
  ``cancelled``；进程重启后未决卡由
  :func:`expire_pending_for_restart` 置 ``expired``（由后续 startup 调用）。
- 事件：``approval.created`` / ``approval.decided`` / ``approval.expired`` /
  ``approval.cancelled`` / ``approval.superseded``，写对应会话事件，
  带旧/新 approval id 关联。不写 scope 事件，不推进 run 状态。
- legacy 行（``origin='legacy_import'``）只读：批准/拒绝/执行复核/
  supersede/扫描都不会改它；只参与查询、回放、按归属清理与备份盘面。
- 查询/列表（run/session/user/status/origin）、过期扫描、取消 run 未决审批、
  重启过期、按清理 scope 的删除/备份查询辅助（供 3.x 与 worker 集成）。

事务风格与 repository 一致：所有函数只 ``flush`` **不** ``commit``；
调用方在同一 :class:`AsyncSession` 提交，状态/事件/追加新卡同一事务。
"""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import and_, delete, func, or_, select
from sqlalchemy import event as sa_event
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from assistant import agent_repository as repo
from assistant.agent_repository import (
    ACTIVE_RUN_STATUSES,
    AgentConflictError,
    AgentNotFoundError,
    AgentRepositoryError,
)
from models.agent_runtime import (
    AgentApproval,
    AgentMessage,
    AgentRun,
    AgentSession,
)

# ── 提交后唤醒（进程内 gate 等待）─────────────────────────────────────

_NOTIFY_IDS_KEY = "agent_approval_notify_ids"


def queue_approval_notification(db: AsyncSession, approval_id: str) -> None:
    """登记“本事务提交后唤醒该审批的 gate 等待者”（不提前通知）。

    仅把 id 放进 Session.info；真正的 ``notify`` 由 after_commit 监听执行，
    因此回滚/未提交的审批状态变化不会错误唤醒。调用方也可在事务外显式
    通知等待者，但 gate 本人还会轮询读库，不依赖单一路径。
    """
    if not approval_id:
        return
    sync = getattr(db, "sync_session", None)
    if sync is None:
        return
    ids = sync.info.setdefault(_NOTIFY_IDS_KEY, [])
    if approval_id not in ids:
        ids.append(approval_id)


def _notify_after_commit(session: Session) -> None:
    ids = session.info.pop(_NOTIFY_IDS_KEY, None)
    if not ids:
        return
    try:
        from assistant import agent_approval_hub as approval_hub

        approval_hub.get_approval_hub().notify_many(ids)
    except Exception:  # noqa: BLE001 - 唤醒失败由 gate 轮询兜底，不影响提交
        pass


def _clear_notifications_on_rollback(session: Session, *_args: Any) -> None:
    session.info.pop(_NOTIFY_IDS_KEY, None)


sa_event.listen(Session, "after_commit", _notify_after_commit)
sa_event.listen(Session, "after_soft_rollback", _clear_notifications_on_rollback)

# ── 常量 ────────────────────────────────────────────────────────────

ORIGIN_RUNTIME = "runtime"
ORIGIN_LEGACY_IMPORT = "legacy_import"
ORIGINS = (ORIGIN_RUNTIME, ORIGIN_LEGACY_IMPORT)

STATUS_PENDING = "pending"
STATUS_APPROVED = "approved"
STATUS_DENIED = "denied"
STATUS_EXPIRED = "expired"
STATUS_CANCELLED = "cancelled"
STATUS_SUPERSEDED = "superseded"
STATUSES = (
    STATUS_PENDING,
    STATUS_APPROVED,
    STATUS_DENIED,
    STATUS_EXPIRED,
    STATUS_CANCELLED,
    STATUS_SUPERSEDED,
)
TERMINAL_APPROVAL_STATUSES = (
    STATUS_APPROVED,
    STATUS_DENIED,
    STATUS_EXPIRED,
    STATUS_CANCELLED,
    STATUS_SUPERSEDED,
)
TERMINAL_RECEIPT_STATUSES = (
    STATUS_APPROVED,
    STATUS_DENIED,
    STATUS_EXPIRED,
    STATUS_CANCELLED,
    STATUS_SUPERSEDED,
)

#: pending 的合法出边 + 已批准未执行卡的复核失败/到期/run 终止出边。
#: denied/expired/cancelled/superseded 没有任何出边（终态不可逆）。
ALLOWED_APPROVAL_TRANSITIONS: dict[str, frozenset[str]] = {
    STATUS_PENDING: frozenset(
        {
            STATUS_APPROVED,
            STATUS_DENIED,
            STATUS_EXPIRED,
            STATUS_CANCELLED,
            STATUS_SUPERSEDED,
        }
    ),
    STATUS_APPROVED: frozenset(
        {STATUS_SUPERSEDED, STATUS_EXPIRED, STATUS_CANCELLED}
    ),
    STATUS_DENIED: frozenset(),
    STATUS_EXPIRED: frozenset(),
    STATUS_CANCELLED: frozenset(),
    STATUS_SUPERSEDED: frozenset(),
}

EVENT_APPROVAL_CREATED = "approval.created"
EVENT_APPROVAL_DECIDED = "approval.decided"
EVENT_APPROVAL_EXPIRED = "approval.expired"
EVENT_APPROVAL_CANCELLED = "approval.cancelled"
EVENT_APPROVAL_SUPERSEDED = "approval.superseded"

#: 拒绝时给模型的固定文本：不含内部诊断/实体细节。
MODEL_DENIED_TEXT = "这一步没有执行"

#: 完整备份 v10 仅含终态审批回执；单书交付不含任何审批回执。
BACKUP_INCLUDES_PENDING_APPROVALS = False
SINGLE_BOOK_DELIVERY_INCLUDES_APPROVALS = False

#: 审批结果分类。
OUTCOME_APPLIED = "applied"
OUTCOME_ALREADY_PROCESSED = "already_processed"
OUTCOME_ALREADY_INVALIDATED = "already_invalidated"
OUTCOME_RECONFIRM_REQUIRED = "reconfirm_required"
OUTCOME_EXPIRED = "expired"
OUTCOME_CANCELLED = "cancelled"
OUTCOME_SUPERSEDED = "superseded"

#: 执行前复核结果分类。
EXECUTION_ALLOWED = "allowed"
EXECUTION_NOT_APPROVED = "not_approved"
EXECUTION_RECONFIRM_REQUIRED = "reconfirm_required"
EXECUTION_DENIED = "denied"
EXECUTION_EXPIRED = "expired"
EXECUTION_CANCELLED = "cancelled"
EXECUTION_SUPERSEDED = "superseded"

#: 不筛某个可空列 / 不多给可选参数的哨兵。
UNSET: Any = object()


# ── 异常 ────────────────────────────────────────────────────────────


class ApprovalServiceError(AgentRepositoryError):
    """审批服务基础异常（绑定损坏等）。"""


class ApprovalValidationError(ApprovalServiceError, ValueError):
    """创建/替换绑定参数非法。"""


class ApprovalOwnershipError(ApprovalValidationError):
    """归属与 run 不一致（message/session/novel/thread 等）。"""


class ApprovalNotFoundError(AgentNotFoundError):
    """审批或 run 不存在，或不属于给定用户（不泄漏他人存在性）。"""


class ApprovalConflictError(AgentConflictError):
    """状态/替换链冲突。"""


class ApprovalRunInactiveError(ApprovalConflictError):
    """runtime 审批只能绑定活跃 run（running/waiting_approval/cancelling）。"""


class ApprovalStateConflictError(ApprovalConflictError):
    """非法状态迁移。"""


class LegacyApprovalReadOnlyError(ApprovalConflictError):
    """legacy 历史行只读：不允许批准/拒绝/绑定/执行复核。"""


# ── 返回结构 ────────────────────────────────────────────────────────


@dataclass(frozen=True)
class ApprovalBinding:
    """规范化后的审批绑定：canonical JSON 文本 + hashes。"""

    tool_name: str
    args_json: str
    args_hash: str
    preview_json: str
    preview_hash: str
    target_versions_json: str
    tool_policy_hash: str
    binding_hash: str
    expires_at: datetime
    tool_call_id: str | None = None
    human_only: bool = False


@dataclass(frozen=True)
class ApprovalResult:
    """一次审批状态机操作的结果（重复/迟到操作 ``applied=False``）。"""

    approval: AgentApproval
    applied: bool
    previous_status: str
    outcome: str
    replacement: AgentApproval | None = None


@dataclass(frozen=True)
class ExecutionCheck:
    """执行前复核结论；只有 ``allowed=True`` 才允许这一步继续写。"""

    allowed: bool
    outcome: str
    approval: AgentApproval
    reasons: tuple[str, ...] = ()
    replacement: AgentApproval | None = None


@dataclass(frozen=True)
class ApprovalAudit:
    """审批 + 其 run 的启动策略/模型快照（只读审计，不改 run）。"""

    approval: AgentApproval
    run_id: str | None
    run_status: str | None
    policy_snapshot: Any
    model_snapshot: Any
    binding_valid: bool
    binding_problems: tuple[str, ...] = ()


# ── 小工具 / canonical hash ────────────────────────────────────────


def _utcnow() -> datetime:
    """naive UTC（与 SQLite 全仓存储口径一致）。"""
    return datetime.now(UTC).replace(tzinfo=None)


def _new_id() -> str:
    return str(uuid.uuid4())


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _normalize_dt(value: Any, *, field: str) -> datetime:
    if not isinstance(value, datetime):
        raise ApprovalValidationError(f"{field} 必须是 datetime")
    if value.tzinfo is not None:
        return value.astimezone(UTC).replace(tzinfo=None)
    return value


def _check_str(
    name: str,
    value: Any,
    *,
    max_len: int,
    required: bool = False,
    allow_none: bool = False,
    allow_empty: bool = False,
) -> str | None:
    if value is None:
        if required:
            raise ApprovalValidationError(f"{name} 不能为空")
        if allow_none:
            return None
        return None
    if not isinstance(value, str):
        raise ApprovalValidationError(f"{name} 必须是字符串")
    if not value and not allow_empty:
        raise ApprovalValidationError(f"{name} 不能为空")
    if len(value) > max_len:
        raise ApprovalValidationError(f"{name} 超过 {max_len} 字符")
    return value


def canonical_json(value: Any) -> str:
    """规范化 JSON：UTF-8 保留中文、键排序、无多余空格、拒绝 NaN/Infinity。"""
    try:
        return json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise ApprovalValidationError("value 必须可 JSON 序列化") from exc


def canonical_json_text(value: Any, *, field: str = "value") -> str:
    """把 dict/list/标量或 JSON 文本规范成同一 canonical 文本。

    传入 ``str`` 视为 JSON 文本并解析；解析失败抛
    :class:`ApprovalValidationError`。要表达一个 JSON 字符串值本身，
    请传入已编码文本（例如 ``'"abc"'``）或非字符串值。
    """
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError) as exc:
            raise ApprovalValidationError(f"{field} 不是合法 JSON") from exc
    else:
        parsed = value
    return canonical_json(parsed)


def canonical_hash(value: Any) -> str:
    """JSON 值的 canonical sha256（hex）。"""
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def hash_args(args: Any) -> str:
    """参数 canonical hash：``sha256(canonical_json(args))``。"""
    return canonical_hash(args)


def hash_preview(preview: Any) -> str:
    """人话预览 canonical hash。"""
    return canonical_hash(preview)


def normalize_target_versions(target_versions: Any) -> str:
    """目标实体版本 -> canonical JSON 文本（dict/list 键排序稳定）。"""
    if target_versions is None:
        return "{}"
    return canonical_json_text(target_versions, field="target_versions")


def compute_binding_hash(
    *,
    args_hash: str,
    preview_hash: str,
    target_versions_json: str,
    tool_policy_hash: str,
) -> str:
    """绑定 hash：**必须覆盖** args/preview/targets/tool policy 四项。

    任何一项变化都会改变结果；``target_versions_json`` 先规范化再参与哈希。
    """
    for field, value in (
        ("args_hash", args_hash),
        ("preview_hash", preview_hash),
        ("tool_policy_hash", tool_policy_hash),
    ):
        if not isinstance(value, str) or not value:
            raise ApprovalValidationError(f"{field} 必须是非空字符串")
    if not isinstance(target_versions_json, str) or not target_versions_json:
        raise ApprovalValidationError("target_versions_json 必须是非空字符串")
    normalized_targets = canonical_json_text(
        target_versions_json, field="target_versions_json"
    )
    return canonical_hash(
        {
            "schema": "agent_approval_binding.v1",
            "args_hash": args_hash,
            "preview_hash": preview_hash,
            "target_versions_json": normalized_targets,
            "tool_policy_hash": tool_policy_hash,
        }
    )


def _has_preview_content(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (dict, list, tuple)):
        return bool(value)
    return True


def build_binding(
    *,
    tool_name: str,
    tool_policy_hash: str,
    expires_at: datetime,
    args: Any = None,
    args_json: str | None = None,
    preview: Any = None,
    preview_json: str | None = None,
    target_versions: Any = None,
    target_versions_json: str | None = None,
    tool_call_id: str | None = None,
    human_only: bool = False,
) -> ApprovalBinding:
    """构造规范化绑定（创建/替换新审批卡时使用）。

    ``args`` 与 ``args_json``（``preview``/``preview_json``、
    ``target_versions``/``target_versions_json``）二选一；同时给报错。
    ``preview`` 必须非空。args/target_versions 省略时为 ``{}``。
    """
    _check_str("tool_name", tool_name, max_len=64, required=True)
    _check_str("tool_policy_hash", tool_policy_hash, max_len=128, required=True)
    _check_str("tool_call_id", tool_call_id, max_len=128, allow_none=True)
    if not isinstance(human_only, bool):
        raise ApprovalValidationError("human_only 必须是 bool")
    expires = _normalize_dt(expires_at, field="expires_at")

    if args is not None and args_json is not None:
        raise ApprovalValidationError("args 与 args_json 只能给一个")
    if args_json is not None:
        args_text = canonical_json_text(args_json, field="args_json")
    elif args is not None:
        args_text = canonical_json(args)
    else:
        args_text = "{}"
    args_hash = hashlib.sha256(args_text.encode("utf-8")).hexdigest()

    if preview is not None and preview_json is not None:
        raise ApprovalValidationError("preview 与 preview_json 只能给一个")
    if preview_json is not None:
        preview_text = canonical_json_text(preview_json, field="preview_json")
    elif preview is not None:
        preview_text = canonical_json(preview)
    else:
        raise ApprovalValidationError("preview 不能为空")
    if not _has_preview_content(json.loads(preview_text)):
        raise ApprovalValidationError("preview 不能为空")
    preview_hash = hashlib.sha256(preview_text.encode("utf-8")).hexdigest()

    if target_versions is not None and target_versions_json is not None:
        raise ApprovalValidationError(
            "target_versions 与 target_versions_json 只能给一个"
        )
    if target_versions_json is not None:
        targets_text = normalize_target_versions(target_versions_json)
    elif target_versions is not None:
        targets_text = normalize_target_versions(target_versions)
    else:
        targets_text = "{}"

    binding_hash = compute_binding_hash(
        args_hash=args_hash,
        preview_hash=preview_hash,
        target_versions_json=targets_text,
        tool_policy_hash=tool_policy_hash,
    )
    return ApprovalBinding(
        tool_name=tool_name,
        args_json=args_text,
        args_hash=args_hash,
        preview_json=preview_text,
        preview_hash=preview_hash,
        target_versions_json=targets_text,
        tool_policy_hash=tool_policy_hash,
        binding_hash=binding_hash,
        expires_at=expires,
        tool_call_id=tool_call_id,
        human_only=human_only,
    )


# ── 状态机辅助 ──────────────────────────────────────────────────────


def is_valid_transition(from_status: str, to_status: str) -> bool:
    return to_status in ALLOWED_APPROVAL_TRANSITIONS.get(from_status, frozenset())


def validate_transition(from_status: str, to_status: str) -> None:
    if from_status not in ALLOWED_APPROVAL_TRANSITIONS:
        raise ApprovalValidationError(f"未知审批状态: {from_status!r}")
    if to_status not in ALLOWED_APPROVAL_TRANSITIONS[from_status]:
        raise ApprovalStateConflictError(
            f"非法审批状态迁移: {from_status} -> {to_status}"
        )


def _reject_legacy(approval: AgentApproval) -> None:
    if approval.origin != ORIGIN_RUNTIME:
        raise LegacyApprovalReadOnlyError(
            f"审批 {approval.id} 为 {approval.origin!r} 历史行，只读不可操作"
        )


def _terminal_outcome(status: str) -> str:
    if status in (STATUS_APPROVED, STATUS_DENIED):
        return OUTCOME_ALREADY_PROCESSED
    return OUTCOME_ALREADY_INVALIDATED


def _terminal_noop(approval: AgentApproval) -> ApprovalResult:
    return ApprovalResult(
        approval=approval,
        applied=False,
        previous_status=approval.status,
        outcome=_terminal_outcome(approval.status),
    )


def _approval_event_payload(
    approval: AgentApproval,
    *,
    action: str,
    previous_status: str | None,
    reason: str | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "action": action,
        "approval_id": approval.id,
        "status": approval.status,
        "previous_status": previous_status,
        "origin": approval.origin,
        "run_id": approval.run_id,
        "user_id": approval.user_id,
        "novel_id": approval.novel_id,
        "thread_key": approval.thread_key,
        "session_id": approval.session_id,
        "message_id": approval.message_id,
        "tool_call_id": approval.tool_call_id,
        "tool_name": approval.tool_name,
        "args_hash": approval.args_hash,
        "preview_hash": approval.preview_hash,
        "target_versions_json": approval.target_versions_json,
        "tool_policy_hash": approval.tool_policy_hash,
        "binding_hash": approval.binding_hash,
        "human_only": approval.human_only,
        "expires_at": _iso(approval.expires_at),
        "created_at": _iso(approval.created_at),
        "decided_at": _iso(approval.decided_at),
        "decided_by": approval.decided_by,
        "supersedes_approval_id": approval.supersedes_approval_id,
        "superseded_by_approval_id": approval.superseded_by_approval_id,
        "superseded_at": _iso(approval.superseded_at),
    }
    if reason is not None:
        payload["reason"] = reason
    if extra:
        payload.update(extra)
    return payload


async def _emit_approval_event(
    db: AsyncSession,
    approval: AgentApproval,
    *,
    event_type: str,
    action: str,
    previous_status: str | None,
    reason: str | None = None,
    extra: dict[str, Any] | None = None,
) -> None:
    payload = _approval_event_payload(
        approval,
        action=action,
        previous_status=previous_status,
        reason=reason,
        extra=extra,
    )
    await repo.append_event(
        db,
        approval.session_id,
        event_type=event_type,
        payload_json=payload,
        run_id=approval.run_id,
        user_id=approval.user_id,
    )


async def _transition(
    db: AsyncSession,
    approval: AgentApproval,
    *,
    to_status: str,
    event_type: str,
    action: str,
    now: datetime,
    decided_by: str,
    reason: str | None = None,
    extra: dict[str, Any] | None = None,
) -> None:
    """校验迁移并落状态 + 事件（同一事务，仅 flush）。"""
    _reject_legacy(approval)
    previous = approval.status
    validate_transition(previous, to_status)
    approval.status = to_status
    if previous == STATUS_PENDING:
        approval.decided_at = now
        approval.decided_by = decided_by
    if to_status == STATUS_SUPERSEDED:
        approval.superseded_at = now
    await db.flush()
    await _emit_approval_event(
        db,
        approval,
        event_type=event_type,
        action=action,
        previous_status=previous,
        reason=reason,
        extra=extra,
    )
    queue_approval_notification(db, approval.id)


def _stored_binding_problems(approval: AgentApproval) -> tuple[str, ...]:
    """检查审批行自身绑定完整/自洽（防半写/篡改）；legacy 不调用。"""
    problems: list[str] = []
    if not (
        approval.args_hash
        and approval.preview_hash
        and approval.target_versions_json
        and approval.tool_policy_hash
        and approval.binding_hash
    ):
        return ("binding_incomplete",)
    try:
        expected = compute_binding_hash(
            args_hash=approval.args_hash,
            preview_hash=approval.preview_hash,
            target_versions_json=approval.target_versions_json,
            tool_policy_hash=approval.tool_policy_hash,
        )
    except ApprovalValidationError:
        return ("binding_invalid",)
    if expected != approval.binding_hash:
        problems.append("binding_hash_mismatch")
    for field, text, declared in (
        ("args", approval.args_json, approval.args_hash),
        ("preview", approval.preview_json, approval.preview_hash),
    ):
        if text is None:
            problems.append(f"{field}_json_missing")
            continue
        try:
            parsed = json.loads(text)
        except (TypeError, ValueError):
            problems.append(f"{field}_json_invalid")
            continue
        if canonical_hash(parsed) != declared:
            problems.append(f"{field}_hash_mismatch")
    return tuple(dict.fromkeys(problems))


def _compare_binding(
    approval: AgentApproval,
    *,
    args_hash: str,
    target_versions: Any,
    tool_policy_hash: str,
    preview_hash: str | None = None,
) -> tuple[str, ...]:
    """返回绑定不一致原因列表（空 = 允许执行）。"""
    reasons = list(_stored_binding_problems(approval))
    if approval.args_hash != args_hash:
        reasons.append("args_hash_changed")
    if preview_hash is not None and approval.preview_hash != preview_hash:
        reasons.append("preview_hash_changed")
    try:
        current_targets = normalize_target_versions(target_versions)
    except ApprovalValidationError:
        reasons.append("target_versions_invalid")
    else:
        try:
            stored_targets = normalize_target_versions(
                approval.target_versions_json or "{}"
            )
        except ApprovalValidationError:
            reasons.append("target_versions_stored_invalid")
        else:
            if current_targets != stored_targets:
                reasons.append("target_versions_changed")
    if approval.tool_policy_hash != tool_policy_hash:
        reasons.append("tool_policy_hash_changed")
    return tuple(dict.fromkeys(reasons))


def _run_unusable_reason(run: AgentRun | None) -> tuple[str, str] | None:
    """run 不活跃时返回 (目标审批状态, 原因)。"""
    if run is None:
        return STATUS_CANCELLED, "run_missing"
    if run.status in ACTIVE_RUN_STATUSES:
        return None
    if run.status == "interrupted":
        # 进程重启：未决审批按“过期”而非“用户停止”区分。
        return STATUS_EXPIRED, "run_interrupted"
    return STATUS_CANCELLED, "run_not_active"


async def _settle_unusable(
    db: AsyncSession,
    approval: AgentApproval,
    *,
    now: datetime,
) -> tuple[ApprovalResult, str] | None:
    """执行前把“到期/run 已非活跃”的 pending 或 approved 卡收口。

    只在此时才写状态/事件；幂等调用方在终态时不会再进来。
    """
    if approval.status not in (STATUS_PENDING, STATUS_APPROVED):
        return None
    run = await db.get(AgentRun, approval.run_id) if approval.run_id else None
    target_status: str | None = None
    reason: str | None = None
    unusable = _run_unusable_reason(run)
    if unusable is not None:
        target_status, reason = unusable
    elif approval.expires_at is not None and now >= approval.expires_at:
        target_status, reason = STATUS_EXPIRED, "expired_at"
    if target_status is None:
        return None
    previous = approval.status
    expired = target_status == STATUS_EXPIRED
    await _transition(
        db,
        approval,
        to_status=target_status,
        event_type=EVENT_APPROVAL_EXPIRED if expired else EVENT_APPROVAL_CANCELLED,
        action="expired" if expired else "cancelled",
        now=now,
        decided_by="system",
        reason=reason,
    )
    result = ApprovalResult(
        approval=approval,
        applied=True,
        previous_status=previous,
        outcome=OUTCOME_EXPIRED if expired else OUTCOME_CANCELLED,
    )
    return result, reason or ("expired" if expired else "cancelled")


async def _require_approval(
    db: AsyncSession, approval_id: str, *, user_id: str | None = None
) -> AgentApproval:
    _check_str("approval_id", approval_id, max_len=36, required=True)
    row = await db.get(AgentApproval, approval_id)
    if row is None or (user_id is not None and row.user_id != user_id):
        raise ApprovalNotFoundError(f"审批不存在或不属于该用户: {approval_id}")
    return row


def _new_runtime_row(
    *,
    run: AgentRun,
    message_id: str,
    binding: ApprovalBinding,
    now: datetime,
    supersedes_approval_id: str | None,
    tool_call_id: str | None,
    row_id: str | None = None,
) -> AgentApproval:
    return AgentApproval(
        id=row_id or _new_id(),
        user_id=run.user_id,
        novel_id=run.novel_id,
        thread_key=run.thread_key,
        session_id=run.session_id,
        message_id=message_id,
        run_id=run.id,
        tool_call_id=tool_call_id,
        tool_name=binding.tool_name,
        args_hash=binding.args_hash,
        args_json=binding.args_json,
        preview_json=binding.preview_json,
        preview_hash=binding.preview_hash,
        human_only=binding.human_only,
        status=STATUS_PENDING,
        expires_at=binding.expires_at,
        created_at=now,
        target_versions_json=binding.target_versions_json,
        tool_policy_hash=binding.tool_policy_hash,
        binding_hash=binding.binding_hash,
        supersedes_approval_id=supersedes_approval_id,
        origin=ORIGIN_RUNTIME,
    )


def _replacement_row(
    old: AgentApproval, binding: ApprovalBinding, *, now: datetime
) -> AgentApproval:
    return AgentApproval(
        id=_new_id(),
        user_id=old.user_id,
        novel_id=old.novel_id,
        thread_key=old.thread_key,
        session_id=old.session_id,
        message_id=old.message_id,
        run_id=old.run_id,
        tool_call_id=(
            binding.tool_call_id
            if binding.tool_call_id is not None
            else old.tool_call_id
        ),
        tool_name=binding.tool_name,
        args_hash=binding.args_hash,
        args_json=binding.args_json,
        preview_json=binding.preview_json,
        preview_hash=binding.preview_hash,
        human_only=binding.human_only,
        status=STATUS_PENDING,
        expires_at=binding.expires_at,
        created_at=now,
        target_versions_json=binding.target_versions_json,
        tool_policy_hash=binding.tool_policy_hash,
        binding_hash=binding.binding_hash,
        supersedes_approval_id=old.id,
        origin=ORIGIN_RUNTIME,
    )


async def _apply_supersede(
    db: AsyncSession,
    approval: AgentApproval,
    *,
    new_id: str | None,
    now: datetime,
    reason: str,
    change_reasons: tuple[str, ...] = (),
) -> None:
    _reject_legacy(approval)
    previous = approval.status
    validate_transition(previous, STATUS_SUPERSEDED)
    if previous == STATUS_PENDING:
        approval.decided_at = now
        approval.decided_by = "system"
    approval.status = STATUS_SUPERSEDED
    approval.superseded_at = now
    approval.superseded_by_approval_id = new_id
    await db.flush()
    extra = {"changed": list(change_reasons)} if change_reasons else None
    await _emit_approval_event(
        db,
        approval,
        event_type=EVENT_APPROVAL_SUPERSEDED,
        action="superseded",
        previous_status=previous,
        reason=reason,
        extra=extra,
    )
    queue_approval_notification(db, approval.id)


async def _supersede_runtime_approval(
    db: AsyncSession,
    approval: AgentApproval,
    *,
    replacement: ApprovalBinding | None,
    now: datetime,
    reason: str,
    change_reasons: tuple[str, ...] = (),
) -> AgentApproval | None:
    """旧 pending/approved 未执行卡 -> superseded；如给新绑定则追加 pending。"""
    new: AgentApproval | None = None
    if replacement is not None:
        if replacement.expires_at <= now:
            raise ApprovalValidationError("replacement.expires_at 必须晚于 now")
        new = _replacement_row(approval, replacement, now=now)
        db.add(new)
        await db.flush()
    await _apply_supersede(
        db,
        approval,
        new_id=new.id if new is not None else None,
        now=now,
        reason=reason,
        change_reasons=change_reasons,
    )
    if new is not None:
        await _emit_approval_event(
            db,
            new,
            event_type=EVENT_APPROVAL_CREATED,
            action="created",
            previous_status=None,
            reason="supersedes_previous",
        )
    return new


# ── 创建 ────────────────────────────────────────────────────────────


async def create_runtime_approval(
    db: AsyncSession,
    *,
    run_id: str,
    user_id: str,
    message_id: str,
    binding: ApprovalBinding,
    novel_id: str | None = None,
    thread_key: str | None = None,
    session_id: str | None = None,
    now: datetime | None = None,
    supersedes_approval_id: str | None = None,
) -> AgentApproval:
    """创建 runtime pending 审批（origin='runtime'，非空 run_id）。

    - ``binding`` 由 :func:`build_binding` 生成。
    - 传入的 novel/thread/session 若给则必须与 run 完全一致；user 必填且与
      run 所属用户一致。``message_id`` 必须存在、属于 run 的会话、消息的
      run_id（如有）等于该 run。
    - ``supersedes_approval_id`` 仅用于“绑定变化产生新卡”：旧卡必须属于同
      run/用户；旧卡 pending/approved 时同事务置 superseded 并互相关联；
      旧卡已 superseded 但没有指向新卡时只补关联（不重复写旧卡事件）。
      旧卡其它终态（denied/expired/cancelled）拒绝再替换。
    - 只写 ``approval.created`` 及必要的 ``approval.superseded`` 会话事件；
      不推进 run/队列状态，不改 run 的 policy/model 快照。
    """
    _check_str("run_id", run_id, max_len=36, required=True)
    _check_str("user_id", user_id, max_len=64, required=True)
    _check_str("message_id", message_id, max_len=36, required=True)
    _check_str("novel_id", novel_id, max_len=36)
    _check_str(
        "thread_key", thread_key, max_len=64, allow_none=True, allow_empty=True
    )
    _check_str("session_id", session_id, max_len=36)
    _check_str(
        "supersedes_approval_id", supersedes_approval_id, max_len=36, allow_none=True
    )
    if not isinstance(binding, ApprovalBinding):
        raise ApprovalValidationError("binding 必须是 ApprovalBinding")
    ts = now or _utcnow()
    if binding.expires_at <= ts:
        raise ApprovalValidationError("expires_at 必须晚于 now")

    run = await db.get(AgentRun, run_id)
    if run is None or run.user_id != user_id:
        raise ApprovalNotFoundError(f"run 不存在或不属于该用户: {run_id}")
    if run.status not in ACTIVE_RUN_STATUSES:
        raise ApprovalRunInactiveError(
            f"run 不处于活跃态（running/waiting_approval/cancelling）: {run.status}"
        )
    if novel_id is not None and novel_id != run.novel_id:
        raise ApprovalOwnershipError("novel_id 与 run 归属不一致")
    if thread_key is not None and thread_key != run.thread_key:
        raise ApprovalOwnershipError("thread_key 与 run 归属不一致")
    if session_id is not None and session_id != run.session_id:
        raise ApprovalOwnershipError("session_id 与 run 归属不一致")

    session = await db.get(AgentSession, run.session_id)
    if (
        session is None
        or session.cleared_at is not None
        or session.user_id != run.user_id
        or session.novel_id != run.novel_id
        or session.thread_key != run.thread_key
    ):
        raise ApprovalOwnershipError(
            f"run 的 session 不存在/已清空/归属不一致: {run.session_id}"
        )
    message = await db.get(AgentMessage, message_id)
    if message is None:
        raise ApprovalOwnershipError(f"message 不存在: {message_id}")
    if message.session_id != run.session_id:
        raise ApprovalOwnershipError("message 不属于 run 所在会话")
    if message.run_id is not None and message.run_id != run.id:
        raise ApprovalOwnershipError("message.run_id 与 run 不一致")

    old: AgentApproval | None = None
    supersede_old = False
    link_superseded = False
    if supersedes_approval_id is not None:
        if supersedes_approval_id == "":
            raise ApprovalValidationError("supersedes_approval_id 不能为空")
        old = await db.get(AgentApproval, supersedes_approval_id)
        if old is None or old.user_id != user_id:
            raise ApprovalNotFoundError(
                f"被替代审批不存在或不属于该用户: {supersedes_approval_id}"
            )
        _reject_legacy(old)
        if old.run_id != run.id:
            raise ApprovalOwnershipError("被替代审批不属于同一个 run")
        if old.status in (STATUS_PENDING, STATUS_APPROVED):
            if old.binding_hash == binding.binding_hash:
                raise ApprovalValidationError(
                    "新绑定与原绑定相同，不能以变更理由替换旧审批"
                )
            supersede_old = True
        elif old.status == STATUS_SUPERSEDED:
            if old.superseded_by_approval_id is not None:
                raise ApprovalConflictError("旧审批已有替代卡，不能重复关联")
            link_superseded = True
        else:
            raise ApprovalConflictError(
                f"旧审批已为 {old.status} 终态，不能再被替代"
            )

    row = _new_runtime_row(
        run=run,
        message_id=message_id,
        binding=binding,
        now=ts,
        supersedes_approval_id=supersedes_approval_id,
        tool_call_id=binding.tool_call_id,
    )
    db.add(row)
    await db.flush()
    if old is not None and supersede_old:
        await _apply_supersede(
            db,
            old,
            new_id=row.id,
            now=ts,
            reason="superseded_by_new_approval",
        )
    elif old is not None and link_superseded:
        old.superseded_by_approval_id = row.id
        if old.superseded_at is None:
            old.superseded_at = ts
        await db.flush()
    await _emit_approval_event(
        db,
        row,
        event_type=EVENT_APPROVAL_CREATED,
        action="created",
        previous_status=None,
    )
    return row


# ── 读取 / 查询 ─────────────────────────────────────────────────────


async def get_approval(
    db: AsyncSession, approval_id: str, *, user_id: str | None = None
) -> AgentApproval | None:
    row = await db.get(AgentApproval, approval_id)
    if row is None:
        return None
    if user_id is not None and row.user_id != user_id:
        return None
    return row


def _validate_status_filter(status: Any) -> str:
    if status not in STATUSES:
        raise ApprovalValidationError(f"未知审批状态: {status!r}")
    return status


def _apply_approval_filters(
    stmt: Any,
    *,
    user_id: str | None,
    novel_id: Any,
    thread_key: Any,
    session_id: Any,
    run_id: Any,
    message_id: Any,
    status: str | None,
    origin: str | None,
) -> Any:
    if user_id is not None:
        stmt = stmt.where(AgentApproval.user_id == user_id)
    for column, value in (
        (AgentApproval.novel_id, novel_id),
        (AgentApproval.thread_key, thread_key),
        (AgentApproval.session_id, session_id),
        (AgentApproval.run_id, run_id),
        (AgentApproval.message_id, message_id),
    ):
        if value is UNSET:
            continue
        if value is None:
            stmt = stmt.where(column.is_(None))
        else:
            stmt = stmt.where(column == value)
    if status is not None:
        stmt = stmt.where(AgentApproval.status == _validate_status_filter(status))
    if origin is not None:
        if origin not in ORIGINS:
            raise ApprovalValidationError(f"未知审批 origin: {origin!r}")
        stmt = stmt.where(AgentApproval.origin == origin)
    return stmt


async def list_approvals(
    db: AsyncSession,
    *,
    user_id: str | None = None,
    novel_id: Any = UNSET,
    thread_key: Any = UNSET,
    session_id: Any = UNSET,
    run_id: Any = UNSET,
    message_id: Any = UNSET,
    status: str | None = None,
    origin: str | None = None,
    terminal_only: bool = False,
    limit: int | None = None,
    offset: int = 0,
) -> list[AgentApproval]:
    """按 user/run/session/status 等查询；按 (created_at, id) 升序（回放序）。

    ``user_id=None`` 不做用户过滤（系统/清理场景）；面向作者的调用应传入
    ``user_id``。可空列（如 legacy 的 run_id）传 ``None`` 表示筛 NULL，
    不传则不过滤。
    """
    if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
        raise ApprovalValidationError("offset 必须是非负整数")
    if limit is not None and (
        not isinstance(limit, int) or isinstance(limit, bool) or limit <= 0
    ):
        raise ApprovalValidationError("limit 必须是正整数")
    stmt = _apply_approval_filters(
        select(AgentApproval),
        user_id=user_id,
        novel_id=novel_id,
        thread_key=thread_key,
        session_id=session_id,
        run_id=run_id,
        message_id=message_id,
        status=status,
        origin=origin,
    )
    if terminal_only:
        stmt = stmt.where(AgentApproval.status.in_(TERMINAL_RECEIPT_STATUSES))
    stmt = stmt.order_by(AgentApproval.created_at, AgentApproval.id)
    if offset:
        stmt = stmt.offset(offset)
    if limit is not None:
        stmt = stmt.limit(limit)
    return list((await db.scalars(stmt)).all())


async def list_approvals_for_run(
    db: AsyncSession,
    run_id: str,
    *,
    user_id: str | None = None,
    status: str | None = None,
    terminal_only: bool = False,
) -> list[AgentApproval]:
    return await list_approvals(
        db,
        user_id=user_id,
        run_id=run_id,
        status=status,
        terminal_only=terminal_only,
    )


async def list_approvals_for_session(
    db: AsyncSession,
    session_id: str,
    *,
    user_id: str | None = None,
    status: str | None = None,
    terminal_only: bool = False,
) -> list[AgentApproval]:
    """按会话归属查询：``session_id`` 或 ``message_id`` 属于该会话都算。"""
    _check_str("session_id", session_id, max_len=36, required=True)
    message_ids = select(AgentMessage.id).where(AgentMessage.session_id == session_id)
    stmt = select(AgentApproval).where(
        or_(
            AgentApproval.session_id == session_id,
            AgentApproval.message_id.in_(message_ids),
        )
    )
    if user_id is not None:
        stmt = stmt.where(AgentApproval.user_id == user_id)
    if status is not None:
        stmt = stmt.where(AgentApproval.status == _validate_status_filter(status))
    if terminal_only:
        stmt = stmt.where(AgentApproval.status.in_(TERMINAL_RECEIPT_STATUSES))
    stmt = stmt.order_by(AgentApproval.created_at, AgentApproval.id)
    return list((await db.scalars(stmt)).all())


async def list_approvals_for_replay(
    db: AsyncSession,
    *,
    user_id: str,
    novel_id: Any = UNSET,
    session_id: Any = UNSET,
    thread_key: Any = UNSET,
) -> list[AgentApproval]:
    """会话回放/审计用的只读查询（含 legacy 行与 pending，不改任何状态）。"""
    return await list_approvals(
        db,
        user_id=user_id,
        novel_id=novel_id,
        session_id=session_id,
        thread_key=thread_key,
    )


async def count_pending_approvals(
    db: AsyncSession,
    *,
    user_id: str | None = None,
    novel_id: Any = UNSET,
    run_id: Any = UNSET,
    session_id: Any = UNSET,
) -> int:
    """待人工确认的 runtime 审批数（legacy 不参与 pending 状态机/计数）。"""
    stmt = select(func.count()).select_from(AgentApproval)
    stmt = _apply_approval_filters(
        stmt,
        user_id=user_id,
        novel_id=novel_id,
        thread_key=UNSET,
        session_id=session_id,
        run_id=run_id,
        message_id=UNSET,
        status=STATUS_PENDING,
        origin=ORIGIN_RUNTIME,
    )
    return int((await db.scalar(stmt)) or 0)


async def list_approvals_for_backup(
    db: AsyncSession,
    *,
    user_id: str,
    novel_id: Any = UNSET,
    include_legacy: bool = True,
) -> list[AgentApproval]:
    """完整备份 v10 的审批回执候选：**只终态**，pending 永不导出。

    包含 origin='legacy_import' 的只读历史行（终态；legacy 的 run_id 可空）。
    单书交付不含审批回执（不要调用本函数）。已清空会话的残留排除。
    """
    _check_str("user_id", user_id, max_len=64, required=True)
    stmt = _apply_approval_filters(
        select(AgentApproval),
        user_id=user_id,
        novel_id=novel_id,
        thread_key=UNSET,
        session_id=UNSET,
        run_id=UNSET,
        message_id=UNSET,
        status=None,
        origin=None,
    )
    stmt = stmt.where(AgentApproval.status.in_(TERMINAL_RECEIPT_STATUSES))
    if not include_legacy:
        stmt = stmt.where(AgentApproval.origin == ORIGIN_RUNTIME)
    cleared_sessions = select(AgentSession.id).where(
        AgentSession.cleared_at.is_not(None)
    )
    stmt = stmt.where(~AgentApproval.session_id.in_(cleared_sessions))
    stmt = stmt.order_by(AgentApproval.created_at, AgentApproval.id)
    return list((await db.scalars(stmt)).all())


def _json_or_default(text: str | None, default: Any) -> Any:
    if not text:
        return default
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return default


async def read_approval_audit(
    db: AsyncSession, approval_id: str, *, user_id: str | None = None
) -> ApprovalAudit | None:
    """审批只读审计：包含 run 启动时的 policy/model 快照（从 run 读取）。"""
    approval = await get_approval(db, approval_id, user_id=user_id)
    if approval is None:
        return None
    run = await db.get(AgentRun, approval.run_id) if approval.run_id else None
    problems = _stored_binding_problems(approval)
    return ApprovalAudit(
        approval=approval,
        run_id=approval.run_id,
        run_status=run.status if run is not None else None,
        policy_snapshot=(
            _json_or_default(run.policy_snapshot_json, {}) if run is not None else {}
        ),
        model_snapshot=(
            _json_or_default(run.model_snapshot_json, {}) if run is not None else {}
        ),
        binding_valid=not problems,
        binding_problems=problems,
    )


# ── 批准 / 拒绝 ─────────────────────────────────────────────────────


def _binding_from_replacement_or_none(
    *,
    args_hash: str | None,
    target_versions: Any,
    tool_policy_hash: str | None,
    replacement: ApprovalBinding | None,
) -> tuple[str, Any, str] | None:
    if replacement is not None:
        if args_hash is None:
            args_hash = replacement.args_hash
        if target_versions is UNSET:
            target_versions = replacement.target_versions_json
        if tool_policy_hash is None:
            tool_policy_hash = replacement.tool_policy_hash
    provided = (
        args_hash is not None,
        target_versions is not UNSET,
        tool_policy_hash is not None,
    )
    if not any(provided):
        return None
    if not all(provided):
        raise ApprovalValidationError(
            "批准时复核必须同时提供 args_hash、target_versions、tool_policy_hash"
        )
    assert args_hash is not None and tool_policy_hash is not None
    if not isinstance(args_hash, str) or not args_hash:
        raise ApprovalValidationError("args_hash 必须是非空字符串")
    if not isinstance(tool_policy_hash, str) or not tool_policy_hash:
        raise ApprovalValidationError("tool_policy_hash 必须是非空字符串")
    return args_hash, target_versions, tool_policy_hash


async def approve_approval(
    db: AsyncSession,
    approval_id: str,
    *,
    user_id: str,
    now: datetime | None = None,
    args_hash: str | None = None,
    target_versions: Any = UNSET,
    tool_policy_hash: str | None = None,
    replacement: ApprovalBinding | None = None,
    reason: str | None = None,
) -> ApprovalResult:
    """作者批准 pending 卡。

    - 重复批准 / 终态迟到返回原态且不写事件。
    - 批准前到期 → ``expired``；run 已停止 → ``cancelled``。
    - 传入当前 args/target/policy（或 ``replacement`` 提供这三项）时执行
      “批准时复核”：不一致则旧卡 superseded + （如有 replacement）新 pending，
      返回 ``outcome=reconfirm_required``，不批准。
    """
    _check_str("approval_id", approval_id, max_len=36, required=True)
    _check_str("user_id", user_id, max_len=64, required=True)
    ts = now or _utcnow()
    approval = await _require_approval(db, approval_id, user_id=user_id)
    _reject_legacy(approval)
    if approval.status != STATUS_PENDING:
        return _terminal_noop(approval)
    if replacement is not None and not isinstance(replacement, ApprovalBinding):
        raise ApprovalValidationError("replacement 必须是 ApprovalBinding")

    settled = await _settle_unusable(db, approval, now=ts)
    if settled is not None:
        return settled[0]

    recheck = _binding_from_replacement_or_none(
        args_hash=args_hash,
        target_versions=target_versions,
        tool_policy_hash=tool_policy_hash,
        replacement=replacement,
    )
    if recheck is not None:
        current_args, current_targets, current_policy = recheck
        reasons = _compare_binding(
            approval,
            args_hash=current_args,
            target_versions=current_targets,
            tool_policy_hash=current_policy,
        )
    else:
        reasons = _stored_binding_problems(approval)
    if reasons:
        new = await _supersede_runtime_approval(
            db,
            approval,
            replacement=replacement,
            now=ts,
            reason="binding_changed_on_approve",
            change_reasons=reasons,
        )
        return ApprovalResult(
            approval=approval,
            applied=True,
            previous_status=STATUS_PENDING,
            outcome=OUTCOME_RECONFIRM_REQUIRED,
            replacement=new,
        )

    await _transition(
        db,
        approval,
        to_status=STATUS_APPROVED,
        event_type=EVENT_APPROVAL_DECIDED,
        action="approved",
        now=ts,
        decided_by=user_id,
        reason=reason,
    )
    return ApprovalResult(
        approval=approval,
        applied=True,
        previous_status=STATUS_PENDING,
        outcome=OUTCOME_APPLIED,
    )


async def deny_approval(
    db: AsyncSession,
    approval_id: str,
    *,
    user_id: str,
    now: datetime | None = None,
    reason: str | None = None,
) -> ApprovalResult:
    """作者拒绝 pending 卡（pending → denied）。

    ``reason`` 只进作者可见的审批审计事件；给模型的固定文本请使用
    :data:`MODEL_DENIED_TEXT`（不含内部诊断/实体细节）。
    """
    _check_str("approval_id", approval_id, max_len=36, required=True)
    _check_str("user_id", user_id, max_len=64, required=True)
    ts = now or _utcnow()
    approval = await _require_approval(db, approval_id, user_id=user_id)
    _reject_legacy(approval)
    if approval.status != STATUS_PENDING:
        return _terminal_noop(approval)
    settled = await _settle_unusable(db, approval, now=ts)
    if settled is not None:
        return settled[0]
    await _transition(
        db,
        approval,
        to_status=STATUS_DENIED,
        event_type=EVENT_APPROVAL_DECIDED,
        action="denied",
        now=ts,
        decided_by=user_id,
        reason=reason,
    )
    return ApprovalResult(
        approval=approval,
        applied=True,
        previous_status=STATUS_PENDING,
        outcome=OUTCOME_APPLIED,
    )


# ── 执行前复核 / supersede ──────────────────────────────────────────


async def supersede_approval(
    db: AsyncSession,
    approval_id: str,
    *,
    replacement: ApprovalBinding,
    user_id: str | None = None,
    now: datetime | None = None,
    reason: str | None = None,
    change_reasons: tuple[str, ...] = (),
) -> ApprovalResult:
    """把 pending/approved 未执行卡置 superseded 并追加新 pending 卡。

    仅用于“绑定内容已变化”的复核路径；不是独立撤销入口（没有对应的命令/
    端点/事件）。新绑定必须与原绑定不同。终态旧卡幂等返回已处理/已失效，
    不会再产生新卡。
    """
    _check_str("approval_id", approval_id, max_len=36, required=True)
    if not isinstance(replacement, ApprovalBinding):
        raise ApprovalValidationError("replacement 必须是 ApprovalBinding")
    ts = now or _utcnow()
    approval = await _require_approval(db, approval_id, user_id=user_id)
    _reject_legacy(approval)
    if approval.status not in (STATUS_PENDING, STATUS_APPROVED):
        noop = _terminal_noop(approval)
        if (
            approval.status == STATUS_SUPERSEDED
            and approval.superseded_by_approval_id
        ):
            existing = await db.get(
                AgentApproval, approval.superseded_by_approval_id
            )
            return ApprovalResult(
                approval=noop.approval,
                applied=False,
                previous_status=noop.previous_status,
                outcome=noop.outcome,
                replacement=existing,
            )
        return noop
    if approval.binding_hash == replacement.binding_hash:
        raise ApprovalValidationError(
            "新绑定与原绑定相同，不能以变更理由 supersede（不提供撤销当前授权）"
        )
    previous = approval.status
    new = await _supersede_runtime_approval(
        db,
        approval,
        replacement=replacement,
        now=ts,
        reason=reason or "binding_changed",
        change_reasons=tuple(change_reasons),
    )
    return ApprovalResult(
        approval=approval,
        applied=True,
        previous_status=previous,
        outcome=OUTCOME_SUPERSEDED,
        replacement=new,
    )


async def validate_for_execution(
    db: AsyncSession,
    approval_id: str,
    *,
    args_hash: str,
    target_versions: Any,
    tool_policy_hash: str,
    now: datetime | None = None,
    user_id: str | None = None,
    replacement: ApprovalBinding | None = None,
    preview_hash: str | None = None,
) -> ExecutionCheck:
    """执行前复核：只有 ``allowed=True`` 才允许执行这一步。

    - 非 pending/approved 的终态：不允许执行并返回对应 outcome。
    - pending 未批准：``not_approved``。
    - 到期 → ``expired``；run 被停止/非活跃 → ``cancelled``。
    - approved 且四项绑定（args hash、目标版本、工具策略 hash、以及
      存储的 preview/binding hash 自洽）全部一致 → ``allowed``。
    - 任一不一致：旧 pending/approved 卡转 ``superseded``（旧批准不得执行）；
      提供 ``replacement`` 时同事务追加绑定新预览的新 ``pending`` 卡并互相关联。
      没有 replacement 时旧卡也已失效，调用方随后可用
      ``create_runtime_approval(..., supersedes_approval_id=old.id)`` 补新卡。
    - legacy 行抛 :class:`LegacyApprovalReadOnlyError`。
    """
    _check_str("approval_id", approval_id, max_len=36, required=True)
    if not isinstance(args_hash, str) or not args_hash:
        raise ApprovalValidationError("args_hash 必须是非空字符串")
    if not isinstance(tool_policy_hash, str) or not tool_policy_hash:
        raise ApprovalValidationError("tool_policy_hash 必须是非空字符串")
    if replacement is not None and not isinstance(replacement, ApprovalBinding):
        raise ApprovalValidationError("replacement 必须是 ApprovalBinding")
    ts = now or _utcnow()
    approval = await _require_approval(db, approval_id, user_id=user_id)
    _reject_legacy(approval)

    if approval.status in (STATUS_PENDING, STATUS_APPROVED):
        settled = await _settle_unusable(db, approval, now=ts)
        if settled is not None:
            _, reason = settled
            outcome = (
                EXECUTION_EXPIRED
                if approval.status == STATUS_EXPIRED
                else EXECUTION_CANCELLED
            )
            return ExecutionCheck(
                allowed=False,
                outcome=outcome,
                approval=approval,
                reasons=(reason,),
            )

    if approval.status in (STATUS_PENDING, STATUS_APPROVED):
        reasons = _compare_binding(
            approval,
            args_hash=args_hash,
            target_versions=target_versions,
            tool_policy_hash=tool_policy_hash,
            preview_hash=preview_hash,
        )
        if reasons:
            new = await _supersede_runtime_approval(
                db,
                approval,
                replacement=replacement,
                now=ts,
                reason="binding_changed_before_execution",
                change_reasons=reasons,
            )
            return ExecutionCheck(
                allowed=False,
                outcome=EXECUTION_RECONFIRM_REQUIRED,
                approval=approval,
                reasons=reasons,
                replacement=new,
            )
        if approval.status == STATUS_PENDING:
            return ExecutionCheck(
                allowed=False,
                outcome=EXECUTION_NOT_APPROVED,
                approval=approval,
                reasons=("pending",),
            )
        return ExecutionCheck(
            allowed=True, outcome=EXECUTION_ALLOWED, approval=approval
        )
    if approval.status == STATUS_DENIED:
        return ExecutionCheck(
            allowed=False,
            outcome=EXECUTION_DENIED,
            approval=approval,
            reasons=("denied",),
        )
    if approval.status == STATUS_EXPIRED:
        return ExecutionCheck(
            allowed=False,
            outcome=EXECUTION_EXPIRED,
            approval=approval,
            reasons=("expired",),
        )
    if approval.status == STATUS_CANCELLED:
        return ExecutionCheck(
            allowed=False,
            outcome=EXECUTION_CANCELLED,
            approval=approval,
            reasons=("cancelled",),
        )
    if approval.status == STATUS_SUPERSEDED:
        replacement = None
        if approval.superseded_by_approval_id:
            replacement = await db.get(
                AgentApproval, approval.superseded_by_approval_id
            )
        return ExecutionCheck(
            allowed=False,
            outcome=EXECUTION_SUPERSEDED,
            approval=approval,
            reasons=("superseded",),
            replacement=replacement,
        )
    return ExecutionCheck(
        allowed=False,
        outcome=EXECUTION_NOT_APPROVED,
        approval=approval,
        reasons=("unknown_status",),
    )


# ── 到期 / 取消 / 重启辅助 ──────────────────────────────────────────


async def expire_overdue_approvals(
    db: AsyncSession,
    *,
    now: datetime | None = None,
    user_id: str | None = None,
    novel_id: str | None = None,
    run_id: str | None = None,
    session_id: str | None = None,
    statuses: tuple[str, ...] = (STATUS_PENDING,),
    limit: int | None = None,
) -> tuple[AgentApproval, ...]:
    """扫描并过期到期的 runtime 审批（默认 pending；可含 approved 未执行）。

    ``expires_at <= now`` 的卡写自身状态 + ``approval.expired`` 事件；幂等，
    已过期/终态的不会再次命中。legacy 行不参与。
    """
    if not statuses or any(s not in (STATUS_PENDING, STATUS_APPROVED) for s in statuses):
        raise ApprovalValidationError(
            "statuses 只能是 pending/approved（未决或已批准未执行）"
        )
    if limit is not None and (
        not isinstance(limit, int) or isinstance(limit, bool) or limit <= 0
    ):
        raise ApprovalValidationError("limit 必须是正整数")
    ts = now or _utcnow()
    stmt = select(AgentApproval).where(
        AgentApproval.origin == ORIGIN_RUNTIME,
        AgentApproval.status.in_(statuses),
        AgentApproval.expires_at.is_not(None),
        AgentApproval.expires_at <= ts,
    )
    if user_id is not None:
        stmt = stmt.where(AgentApproval.user_id == user_id)
    if novel_id is not None:
        stmt = stmt.where(AgentApproval.novel_id == novel_id)
    if run_id is not None:
        stmt = stmt.where(AgentApproval.run_id == run_id)
    if session_id is not None:
        stmt = stmt.where(AgentApproval.session_id == session_id)
    stmt = stmt.order_by(AgentApproval.created_at, AgentApproval.id)
    if limit is not None:
        stmt = stmt.limit(limit)
    rows = list((await db.scalars(stmt)).all())
    changed: list[AgentApproval] = []
    for row in rows:
        if row.status not in (STATUS_PENDING, STATUS_APPROVED):
            continue
        await _transition(
            db,
            row,
            to_status=STATUS_EXPIRED,
            event_type=EVENT_APPROVAL_EXPIRED,
            action="expired",
            now=ts,
            decided_by="system",
            reason="expired_at",
        )
        changed.append(row)
    return tuple(changed)


async def expire_pending_for_restart(
    db: AsyncSession,
    *,
    now: datetime | None = None,
    user_id: str | None = None,
    novel_id: str | None = None,
    run_id: str | None = None,
) -> tuple[AgentApproval, ...]:
    """进程重启后把所有 pending runtime 审批置 expired（即使未到 expires_at）。

    由后续 startup/worker 调用；不清 run、不动队列。重复调用无命中。
    """
    ts = now or _utcnow()
    stmt = select(AgentApproval).where(
        AgentApproval.origin == ORIGIN_RUNTIME,
        AgentApproval.status == STATUS_PENDING,
    )
    if user_id is not None:
        stmt = stmt.where(AgentApproval.user_id == user_id)
    if novel_id is not None:
        stmt = stmt.where(AgentApproval.novel_id == novel_id)
    if run_id is not None:
        stmt = stmt.where(AgentApproval.run_id == run_id)
    stmt = stmt.order_by(AgentApproval.created_at, AgentApproval.id)
    rows = list((await db.scalars(stmt)).all())
    for row in rows:
        await _transition(
            db,
            row,
            to_status=STATUS_EXPIRED,
            event_type=EVENT_APPROVAL_EXPIRED,
            action="expired",
            now=ts,
            decided_by="system",
            reason="app_restart",
        )
    return tuple(rows)


async def cancel_pending_approvals(
    db: AsyncSession,
    *,
    user_id: str | None = None,
    novel_id: str | None = None,
    run_id: str | None = None,
    session_id: str | None = None,
    reason: str = "run_cancelled",
    now: datetime | None = None,
) -> tuple[AgentApproval, ...]:
    """把 scope 内 pending runtime 审批置 cancelled（run 停止/维护取消）。"""
    ts = now or _utcnow()
    stmt = select(AgentApproval).where(
        AgentApproval.origin == ORIGIN_RUNTIME,
        AgentApproval.status == STATUS_PENDING,
    )
    if user_id is not None:
        stmt = stmt.where(AgentApproval.user_id == user_id)
    if novel_id is not None:
        stmt = stmt.where(AgentApproval.novel_id == novel_id)
    if run_id is not None:
        stmt = stmt.where(AgentApproval.run_id == run_id)
    if session_id is not None:
        stmt = stmt.where(AgentApproval.session_id == session_id)
    stmt = stmt.order_by(AgentApproval.created_at, AgentApproval.id)
    rows = list((await db.scalars(stmt)).all())
    for row in rows:
        await _transition(
            db,
            row,
            to_status=STATUS_CANCELLED,
            event_type=EVENT_APPROVAL_CANCELLED,
            action="cancelled",
            now=ts,
            decided_by="system",
            reason=reason,
        )
    return tuple(rows)


async def cancel_pending_for_run(
    db: AsyncSession,
    run_id: str,
    *,
    reason: str = "run_cancelled",
    now: datetime | None = None,
) -> tuple[AgentApproval, ...]:
    """取消某 run 的全部 pending runtime 审批（worker/停止路径辅助）。"""
    _check_str("run_id", run_id, max_len=36, required=True)
    return await cancel_pending_approvals(
        db, run_id=run_id, reason=reason, now=now
    )


# ── 清理 scope（按归属，包含 legacy）─────────────────────────────────


async def _delete_approvals(db: AsyncSession, *conditions: Any) -> int:
    result = await db.execute(
        delete(AgentApproval)
        .where(*conditions)
        .execution_options(synchronize_session="fetch")
    )
    return int(result.rowcount or 0)


async def delete_approvals_for_session(
    db: AsyncSession, session_id: str, *, user_id: str | None = None
) -> int:
    """按会话归属删除（含 legacy、含终态）；幂等。覆盖 message_id 残留。"""
    message_ids = select(AgentMessage.id).where(AgentMessage.session_id == session_id)
    conditions = [
        or_(
            AgentApproval.session_id == session_id,
            AgentApproval.message_id.in_(message_ids),
        )
    ]
    if user_id is not None:
        conditions.append(AgentApproval.user_id == user_id)
    return await _delete_approvals(db, *conditions)


async def delete_approvals_for_thread(
    db: AsyncSession, *, user_id: str, novel_id: str, thread_key: str
) -> int:
    """按线程归属删除（含 legacy run_id 为空的行）；幂等。"""
    session_ids = select(AgentSession.id).where(
        AgentSession.user_id == user_id,
        AgentSession.novel_id == novel_id,
        AgentSession.thread_key == thread_key,
    )
    return await _delete_approvals(
        db,
        or_(
            and_(
                AgentApproval.user_id == user_id,
                AgentApproval.novel_id == novel_id,
                AgentApproval.thread_key == thread_key,
            ),
            AgentApproval.session_id.in_(session_ids),
        ),
    )


async def delete_approvals_for_book(
    db: AsyncSession, novel_id: str, *, user_id: str | None = None
) -> int:
    """按书归属删除（含 legacy run_id 为空的行，不能只按 run_id）。"""
    conditions: list[Any] = [AgentApproval.novel_id == novel_id]
    if user_id is not None:
        conditions.append(AgentApproval.user_id == user_id)
    return await _delete_approvals(db, *conditions)


async def delete_approvals_for_account(db: AsyncSession, *, user_id: str) -> int:
    """按账号归属删除全部审批（含 legacy 与无 run_id 行）；幂等。"""
    _check_str("user_id", user_id, max_len=64, required=True)
    return await _delete_approvals(db, AgentApproval.user_id == user_id)


__all__ = [
    "ALLOWED_APPROVAL_TRANSITIONS",
    "BACKUP_INCLUDES_PENDING_APPROVALS",
    "EVENT_APPROVAL_CANCELLED",
    "EVENT_APPROVAL_CREATED",
    "EVENT_APPROVAL_DECIDED",
    "EVENT_APPROVAL_EXPIRED",
    "EVENT_APPROVAL_SUPERSEDED",
    "EXECUTION_ALLOWED",
    "EXECUTION_CANCELLED",
    "EXECUTION_DENIED",
    "EXECUTION_EXPIRED",
    "EXECUTION_NOT_APPROVED",
    "EXECUTION_RECONFIRM_REQUIRED",
    "EXECUTION_SUPERSEDED",
    "MODEL_DENIED_TEXT",
    "ORIGINS",
    "ORIGIN_LEGACY_IMPORT",
    "ORIGIN_RUNTIME",
    "OUTCOME_ALREADY_INVALIDATED",
    "OUTCOME_ALREADY_PROCESSED",
    "OUTCOME_APPLIED",
    "OUTCOME_CANCELLED",
    "OUTCOME_EXPIRED",
    "OUTCOME_RECONFIRM_REQUIRED",
    "OUTCOME_SUPERSEDED",
    "SINGLE_BOOK_DELIVERY_INCLUDES_APPROVALS",
    "STATUSES",
    "STATUS_APPROVED",
    "STATUS_CANCELLED",
    "STATUS_DENIED",
    "STATUS_EXPIRED",
    "STATUS_PENDING",
    "STATUS_SUPERSEDED",
    "TERMINAL_APPROVAL_STATUSES",
    "TERMINAL_RECEIPT_STATUSES",
    "UNSET",
    "ApprovalAudit",
    "ApprovalBinding",
    "ApprovalConflictError",
    "ApprovalNotFoundError",
    "ApprovalOwnershipError",
    "ApprovalResult",
    "ApprovalRunInactiveError",
    "ApprovalServiceError",
    "ApprovalStateConflictError",
    "ApprovalValidationError",
    "ExecutionCheck",
    "LegacyApprovalReadOnlyError",
    "approve_approval",
    "build_binding",
    "cancel_pending_approvals",
    "cancel_pending_for_run",
    "canonical_hash",
    "canonical_json",
    "canonical_json_text",
    "compute_binding_hash",
    "count_pending_approvals",
    "create_runtime_approval",
    "delete_approvals_for_account",
    "delete_approvals_for_book",
    "delete_approvals_for_session",
    "delete_approvals_for_thread",
    "deny_approval",
    "expire_overdue_approvals",
    "expire_pending_for_restart",
    "get_approval",
    "hash_args",
    "hash_preview",
    "is_valid_transition",
    "list_approvals",
    "list_approvals_for_backup",
    "list_approvals_for_replay",
    "list_approvals_for_run",
    "list_approvals_for_session",
    "normalize_target_versions",
    "queue_approval_notification",
    "read_approval_audit",
    "supersede_approval",
    "validate_for_execution",
    "validate_transition",
]
