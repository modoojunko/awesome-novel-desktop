"""c-agent-runtime-sqlite 1.7：``agent_interactions`` 持久化与记忆确认/画像提案状态机。

职责边界（**不**实现 1.4 完整命令分发、1.8 snapshot/overview API、1.9 account
lifecycle、2.4 approval、3.x 完整 backup/secret 逻辑）：

- 创建 ``writing_rule_confirm`` / ``profile_proposal``：kind 校验、用户归属、
  书/会话一致性（会话必须属于该用户且未清空；有会话时 ``novel_id`` 默认取
  会话所属书并必须一致；``writing_rule_confirm`` 必须有书）、payload（原提案
  ``original_text`` / 作者终稿 ``final_text`` / ``target`` / ``validation``）、
  ``source_message_id`` / ``source_run_id``、consent 证据字段与 ``target_key``。
- 六态：``pending → approved/denied/expired/superseded/withdrawn``；终态不可逆。
  pending 不绑定 run、不阻塞、不按时间自动过期（本模块没有按时间扫描或
  自动过期的入口）。编辑 pending 文本递增 ``revision`` 且保留 ``original_text``
  与 ``final_text``；确认（含“修改后确认”）写 ``decided_by=user_id`` /
  ``decided_at``；系统失效/替代写 ``decided_by="system"``。
- 同范围/目标 supersede：创建带 ``target_key`` 的新 pending 时，把同一
  user、同一书（或账号级 ``novel_id IS NULL``）、同一 kind、同一 ``target_key``
  的旧 pending 置 ``superseded`` 并回填 ``superseded_by_id = new.id``。不同
  kind、不同书、账号级与书级、无 ``target_key`` 都不互相 supersede。这就是
  规格里的“同范围/目标”规则，不做其它启发式去重。
- 每次状态/文本变化都在**同一事务**写 ``interaction.changed``：

  * 记录有 ``session_id`` → 该会话 ``agent_events`` 一条（session_seq 稠密）；
  * scope 事件：有书 → ``book/<novel_id>``；账号级（``novel_id IS NULL``）→
    ``user/<user_id>``。不写 thread scope（卡片不按线程归属）。

  事件只带交互元数据，不带提案/终稿正文（正文在 ``payload_json``，由
  snapshot/详情读取）；不携带 run 授权含义。终态重复/迟到操作不写事件。
- 幂等命令入口 ``command_edit_interaction`` / ``command_approve_interaction`` /
  ``command_deny_interaction`` / ``command_withdraw_interaction`` 以
  ``agent_commands`` 落 command id 结果（命令类型同名：``interaction_edit`` 等），
  载荷带 ``revision`` 做乐观并发：旧 revision 的 pending 改写抛
  :class:`InteractionRevisionConflictError`（不写事件、不吞冲突；SAVEPOINT 回滚
  占位，可由调用方刷新后用新 revision 重试）。重复 command id 返回原结果且
  不重复写；同 id 不同载荷/用户/类型/作用域由 ``repo.claim_command`` 抛
  ``CommandConflictError``。终态请求返回 ``outcome=already_processed``（曾
  approved/denied/withdrawn）或 ``already_invalidated``（expired/superseded），
  不改状态、不写事件。
- 清理/边界辅助（不负责 fence/tombstone/命令编排；1.4/1.9 以及 3.x 负责）：

  * ``delete_interactions_for_session`` / ``_for_thread`` / ``_for_book`` /
    ``_for_account``：按 scope 删除（幂等，返回删除行数）。归档会话清空可
    直接复用；``repo.delete_session_contents`` 也已包含删除该会话交互。
  * ``withdraw_pending_for_memory_clear``：``clear_writing_rules`` 只撤该书的
    pending ``writing_rule_confirm``；``clear_profile`` 只撤该 user 的 pending
    ``profile_proposal``；``clear_notes`` 不撤任何交互（笔记无确认卡，且
    SHALL NOT 隐式撤写作规矩/画像）。由 3.2 在写 ``cleared_at`` 的同一事务调用。
  * ``list_terminal_interactions_for_backup``：完整备份 v10 的交互导出候选，
    **只**返回终态（pending 不导出）且排除已清空会话残留；实际备份/secret
    序列化、来源 id 映射由 3.x 完成。**单书交付一律不含交互**（不提供单书
    交互导出入口；``SINGLE_BOOK_DELIVERY_INCLUDES_INTERACTIONS = False``）。
    终态记录不会被自动清理，按会话/书/账号正常清理前可回放。

事务风格与 repository 一致：所有函数只 ``flush``，绝不 ``commit``；调用方用
同一个 ``AsyncSession`` 提交。本模块不写 ``book_agent_memory`` /
``writer_profiles``（3.2 按 approved 的终稿在同一事务落库），不修改 run 状态或
审批卡，不做当前会话只读守卫（1.4 命令分发在调用本服务前检查历史归档会话）。
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from assistant import agent_repository as repo
from assistant.agent_repository import (
    AgentConflictError,
    AgentNotFoundError,
    AgentRepositoryError,
    SessionUnavailableError,
    to_json_text,
)
from models.agent_runtime import (
    AgentCommand,
    AgentInteraction,
    AgentMessage,
    AgentRun,
    AgentSession,
)

# ── 常量 ────────────────────────────────────────────────────────────

KIND_WRITING_RULE_CONFIRM = "writing_rule_confirm"
KIND_PROFILE_PROPOSAL = "profile_proposal"
KINDS = (KIND_WRITING_RULE_CONFIRM, KIND_PROFILE_PROPOSAL)

STATUS_PENDING = "pending"
STATUS_APPROVED = "approved"
STATUS_DENIED = "denied"
STATUS_EXPIRED = "expired"
STATUS_SUPERSEDED = "superseded"
STATUS_WITHDRAWN = "withdrawn"
STATUSES = (
    STATUS_PENDING,
    STATUS_APPROVED,
    STATUS_DENIED,
    STATUS_EXPIRED,
    STATUS_SUPERSEDED,
    STATUS_WITHDRAWN,
)
TERMINAL_STATUSES = (
    STATUS_APPROVED,
    STATUS_DENIED,
    STATUS_EXPIRED,
    STATUS_SUPERSEDED,
    STATUS_WITHDRAWN,
)

#: 只允许 pending → 五个终态之一；终态没有任何出边。
ALLOWED_INTERACTION_TRANSITIONS: dict[str, frozenset[str]] = {
    STATUS_PENDING: frozenset(TERMINAL_STATUSES),
    STATUS_APPROVED: frozenset(),
    STATUS_DENIED: frozenset(),
    STATUS_EXPIRED: frozenset(),
    STATUS_SUPERSEDED: frozenset(),
    STATUS_WITHDRAWN: frozenset(),
}

EVENT_INTERACTION_CHANGED = "interaction.changed"

COMMAND_INTERACTION_EDIT = "interaction_edit"
COMMAND_INTERACTION_APPROVE = "interaction_approve"
COMMAND_INTERACTION_DENY = "interaction_deny"
COMMAND_INTERACTION_WITHDRAW = "interaction_withdraw"
COMMAND_TYPES = (
    COMMAND_INTERACTION_EDIT,
    COMMAND_INTERACTION_APPROVE,
    COMMAND_INTERACTION_DENY,
    COMMAND_INTERACTION_WITHDRAW,
)

#: 结果分类（命令/API 可据此返回“已处理/已失效”）。
OUTCOME_APPLIED = "applied"
OUTCOME_UNCHANGED = "unchanged"
OUTCOME_ALREADY_PROCESSED = "already_processed"
OUTCOME_ALREADY_INVALIDATED = "already_invalidated"
_RESULT_OUTCOMES = (
    OUTCOME_APPLIED,
    OUTCOME_UNCHANGED,
    OUTCOME_ALREADY_PROCESSED,
    OUTCOME_ALREADY_INVALIDATED,
)

#: 记忆清空分组 → 该分组对应的 pending 交互 kind（笔记没有确认卡）。
MEMORY_GROUP_CLEAR_WRITING_RULES = "clear_writing_rules"
MEMORY_GROUP_CLEAR_NOTES = "clear_notes"
MEMORY_GROUP_CLEAR_PROFILE = "clear_profile"
MEMORY_GROUPS = (
    MEMORY_GROUP_CLEAR_WRITING_RULES,
    MEMORY_GROUP_CLEAR_NOTES,
    MEMORY_GROUP_CLEAR_PROFILE,
)
MEMORY_GROUP_INTERACTION_KINDS: dict[str, frozenset[str]] = {
    MEMORY_GROUP_CLEAR_WRITING_RULES: frozenset({KIND_WRITING_RULE_CONFIRM}),
    MEMORY_GROUP_CLEAR_NOTES: frozenset(),
    MEMORY_GROUP_CLEAR_PROFILE: frozenset({KIND_PROFILE_PROPOSAL}),
}

#: 备份/交付边界信号（实际序列化在 3.x；测试可断言这些口径）。
BACKUP_INCLUDES_PENDING_INTERACTIONS = False
SINGLE_BOOK_DELIVERY_INCLUDES_INTERACTIONS = False

#: payload_json 的固定键（extra_payload 不得覆盖）。
_CORE_PAYLOAD_KEYS = frozenset(
    {"original_text", "final_text", "target", "validation", "edited_by", "edited_at"}
)

MAX_INTERACTION_TEXT_LENGTH = 20_000

#: “不筛 novel_id / session_id” 的哨兵；需要筛 NULL 时显式传 ``None``。
UNSET: Any = object()


# ── 异常 ────────────────────────────────────────────────────────────


class InteractionServiceError(AgentRepositoryError):
    """交互服务基础异常（payload 损坏等）。"""


class InteractionNotFoundError(AgentNotFoundError):
    """交互不存在，或不属于给定用户（不泄漏他人交互的存在性）。"""


class InteractionRevisionConflictError(AgentConflictError):
    """乐观并发失败：pending 交互的 revision 已被其它窗口推进。"""

    code = "interaction_revision_conflict"

    def __init__(
        self,
        *,
        interaction_id: str,
        expected_revision: int,
        actual_revision: int,
    ) -> None:
        self.interaction_id = interaction_id
        self.expected_revision = expected_revision
        self.actual_revision = actual_revision
        super().__init__(
            "交互已被其它窗口更新，请刷新后重试"
            f"（期望 revision {expected_revision}，当前 {actual_revision}）"
        )


class InteractionCommandPendingError(AgentConflictError):
    """命令 id 已被占位但结果还未写入（并发/异常中断），调用方应重试或刷新。"""

    code = "interaction_command_pending"


# ── 返回结构 ────────────────────────────────────────────────────────


@dataclass(frozen=True)
class InteractionCreateResult:
    interaction: AgentInteraction
    superseded: tuple[AgentInteraction, ...] = ()


@dataclass(frozen=True)
class InteractionResult:
    """一次状态机操作的结果。

    ``applied`` 表示本次调用确实改了库（状态或文本）；终态重试/重复编辑为
    ``False``。``outcome`` 取值见 ``OUTCOME_*``：终态已处理为
    ``already_processed``（approved/denied/withdrawn），已失效为
    ``already_invalidated``（expired/superseded）。
    """

    interaction: AgentInteraction
    applied: bool
    previous_status: str
    outcome: str
    replayed: bool = False

    @property
    def status(self) -> str:
        return self.interaction.status

    @property
    def already_processed(self) -> bool:
        return self.outcome in (
            OUTCOME_ALREADY_PROCESSED,
            OUTCOME_ALREADY_INVALIDATED,
        )


@dataclass(frozen=True)
class InteractionCommandResult:
    """幂等命令入口的结果（可安全序列化；重放返回命令表里的原结果）。"""

    command_id: str
    interaction_id: str
    status: str
    revision: int
    applied: bool
    outcome: str
    previous_status: str | None
    replayed: bool
    decided_at: datetime | None = None
    decided_by: str | None = None
    superseded_by_id: str | None = None
    final_text: str | None = None

    @property
    def already_processed(self) -> bool:
        return self.outcome in (
            OUTCOME_ALREADY_PROCESSED,
            OUTCOME_ALREADY_INVALIDATED,
        )


# ── 小工具 ──────────────────────────────────────────────────────────


def _utcnow() -> datetime:
    """naive UTC（与 SQLite 全仓存储口径一致）。"""
    return datetime.now(UTC).replace(tzinfo=None)


def _new_id() -> str:
    return str(uuid.uuid4())


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _parse_iso(value: Any) -> datetime | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise InteractionServiceError(f"命令结果时间格式非法: {value!r}")
    try:
        return datetime.fromisoformat(value)
    except ValueError as exc:
        raise InteractionServiceError(f"命令结果时间格式非法: {value!r}") from exc


def _check_str(
    name: str, value: Any, *, max_len: int, required: bool = False
) -> str | None:
    if value is None:
        if required:
            raise ValueError(f"{name} 不能为空")
        return None
    if not isinstance(value, str):
        raise TypeError(f"{name} 必须是字符串")
    if not value:
        raise ValueError(f"{name} 不能为空")
    if len(value) > max_len:
        raise ValueError(f"{name} 超过 {max_len} 字符")
    return value


def _validate_kind(kind: Any) -> str:
    if kind not in KINDS:
        raise ValueError(f"未知交互 kind: {kind!r}")
    return kind


def _validate_status(status: Any) -> str:
    if status not in STATUSES:
        raise ValueError(f"未知交互状态: {status!r}")
    return status


def _validate_text(name: str, value: Any) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{name} 必须是字符串")
    if not value.strip():
        raise ValueError(f"{name} 不能为空")
    if len(value) > MAX_INTERACTION_TEXT_LENGTH:
        raise ValueError(f"{name} 超过 {MAX_INTERACTION_TEXT_LENGTH} 字符")
    return value


def _validate_expected_revision(expected_revision: Any) -> int | None:
    if expected_revision is None:
        return None
    if (
        not isinstance(expected_revision, int)
        or isinstance(expected_revision, bool)
        or expected_revision < 1
    ):
        raise ValueError("revision 必须是正整数")
    return expected_revision


def _validate_limit(limit: int | None) -> int | None:
    if limit is None:
        return None
    if not isinstance(limit, int) or isinstance(limit, bool) or limit <= 0:
        raise ValueError("limit 必须是正整数")
    return limit


def is_valid_transition(from_status: str, to_status: str) -> bool:
    """六态合法迁移判断：只允许 pending → 任一终态；终态没有出边。"""
    _validate_status(from_status)
    _validate_status(to_status)
    return to_status in ALLOWED_INTERACTION_TRANSITIONS[from_status]


def validate_transition(from_status: str, to_status: str) -> None:
    """非法迁移抛 ``ValueError``（终态不可逆）。"""
    if not is_valid_transition(from_status, to_status):
        raise ValueError(f"不允许的交互状态迁移: {from_status} → {to_status}")


def _terminal_outcome(status: str) -> str:
    if status in (STATUS_APPROVED, STATUS_DENIED, STATUS_WITHDRAWN):
        return OUTCOME_ALREADY_PROCESSED
    if status in (STATUS_EXPIRED, STATUS_SUPERSEDED):
        return OUTCOME_ALREADY_INVALIDATED
    raise InteractionServiceError(f"交互状态不是终态: {status!r}")


def _load_payload(interaction: AgentInteraction) -> dict[str, Any]:
    try:
        parsed = json.loads(interaction.payload_json or "{}")
    except (TypeError, ValueError) as exc:
        raise InteractionServiceError(
            f"交互 {interaction.id} 的 payload_json 不是合法 JSON"
        ) from exc
    if not isinstance(parsed, dict):
        raise InteractionServiceError(
            f"交互 {interaction.id} 的 payload_json 必须是 JSON 对象"
        )
    return parsed


def _payload_texts(payload: Mapping[str, Any]) -> tuple[str, str]:
    """读取 (原提案, 终稿)；对迁移/旧数据尽量从另一半回填。"""
    original = payload.get("original_text")
    final = payload.get("final_text")
    original_ok = isinstance(original, str) and bool(original.strip())
    final_ok = isinstance(final, str) and bool(final.strip())
    if not original_ok and final_ok:
        original = final
    if not final_ok and original_ok:
        final = original
    if not isinstance(original, str) or not original.strip():
        raise InteractionServiceError("交互 payload 缺少原提案文本（original_text）")
    if not isinstance(final, str) or not final.strip():
        raise InteractionServiceError("交互 payload 缺少终稿文本（final_text）")
    return original, final


def _check_revision(interaction: AgentInteraction, expected_revision: int | None) -> None:
    if expected_revision is not None and interaction.revision != expected_revision:
        raise InteractionRevisionConflictError(
            interaction_id=interaction.id,
            expected_revision=expected_revision,
            actual_revision=interaction.revision,
        )


async def _require_interaction(
    db: AsyncSession, interaction_id: str, *, user_id: str
) -> AgentInteraction:
    row = await db.get(AgentInteraction, interaction_id)
    if row is None or row.user_id != user_id:
        raise InteractionNotFoundError(
            f"交互不存在或不属于该用户: {interaction_id}"
        )
    return row


def _scope_event_target(interaction: AgentInteraction) -> tuple[str, str]:
    """有书 → book scope；账号级（画像提案可无书）→ user scope。"""
    if interaction.novel_id:
        return "book", interaction.novel_id
    return "user", interaction.user_id


def _interaction_event_payload(
    interaction: AgentInteraction,
    *,
    action: str,
    previous_status: str | None,
    reason: str | None = None,
    extra: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """只带交互元数据，不把提案/终稿正文写进事件流。"""
    payload: dict[str, Any] = {
        "action": action,
        "interaction_id": interaction.id,
        "kind": interaction.kind,
        "status": interaction.status,
        "previous_status": previous_status,
        "revision": interaction.revision,
        "novel_id": interaction.novel_id,
        "session_id": interaction.session_id,
        "target_key": interaction.target_key,
        "decided_at": _iso(interaction.decided_at),
        "decided_by": interaction.decided_by,
        "superseded_by_id": interaction.superseded_by_id,
        "updated_at": _iso(interaction.updated_at),
    }
    if reason is not None:
        payload["reason"] = reason
    if extra:
        payload.update(extra)
    return payload


async def _emit_changed(
    db: AsyncSession,
    interaction: AgentInteraction,
    *,
    action: str,
    previous_status: str | None,
    now: datetime,
    reason: str | None = None,
    extra: Mapping[str, Any] | None = None,
) -> None:
    """同事务写会话事件（如有会话）+ scope 事件。"""
    payload = _interaction_event_payload(
        interaction,
        action=action,
        previous_status=previous_status,
        reason=reason,
        extra=extra,
    )
    if interaction.session_id is not None:
        await repo.append_event(
            db,
            interaction.session_id,
            event_type=EVENT_INTERACTION_CHANGED,
            payload_json=payload,
            run_id=None,
            user_id=interaction.user_id,
        )
    scope_type, scope_id = _scope_event_target(interaction)
    await repo.append_scope_event(
        db,
        scope_type=scope_type,
        scope_id=scope_id,
        event_type=EVENT_INTERACTION_CHANGED,
        payload_json=payload,
    )


async def _validate_message_reference(
    db: AsyncSession,
    message_id: str | None,
    *,
    field: str,
    user_id: str,
    novel_id: str | None,
    session_id: str | None,
) -> None:
    """若消息存在则必须属于该用户且与书/会话一致（不存在不阻塞，由调用方负责）。"""
    if message_id is None:
        return
    message = await db.get(AgentMessage, message_id)
    if message is None:
        return
    message_session = await db.get(AgentSession, message.session_id)
    if message_session is None or message_session.user_id != user_id:
        raise InteractionNotFoundError(f"{field} 不属于该用户: {message_id}")
    if session_id is not None and message.session_id != session_id:
        raise ValueError(f"{field} 不属于给定会话: {message_id}")
    if novel_id is not None and message_session.novel_id != novel_id:
        raise ValueError(f"{field} 与给定书归属不一致: {message_id}")
    if message_session.cleared_at is not None:
        raise SessionUnavailableError(f"{field} 所在会话已清空: {message_id}")


async def _validate_run_reference(
    db: AsyncSession,
    run_id: str | None,
    *,
    field: str,
    user_id: str,
    novel_id: str | None,
    session_id: str | None,
) -> None:
    if run_id is None:
        return
    run = await db.get(AgentRun, run_id)
    if run is None:
        return
    if run.user_id != user_id:
        raise InteractionNotFoundError(f"{field} 不属于该用户: {run_id}")
    if novel_id is not None and run.novel_id != novel_id:
        raise ValueError(f"{field} 与给定书归属不一致: {run_id}")
    if session_id is not None and run.session_id != session_id:
        raise ValueError(f"{field} 不属于给定会话: {run_id}")


# ── 创建 ────────────────────────────────────────────────────────────


async def create_interaction(
    db: AsyncSession,
    *,
    user_id: str,
    kind: str,
    original_text: str,
    final_text: str | None = None,
    novel_id: str | None = None,
    session_id: str | None = None,
    target: Any = None,
    validation: Any = None,
    extra_payload: Mapping[str, Any] | None = None,
    target_key: str | None = None,
    source_message_id: str | None = None,
    source_run_id: str | None = None,
    consent_kind: str | None = None,
    consent_message_id: str | None = None,
    now: datetime | None = None,
) -> InteractionCreateResult:
    """创建 pending 交互；同范围/目标的新 pending 会 supersede 旧 pending。

    - ``kind=writing_rule_confirm`` 必须有书；``profile_proposal`` 可账号级
      （``novel_id``/``session_id`` 都可空）。
    - 有 ``session_id`` 时会话必须存在、未清空、属于该用户；``novel_id``
      缺省取会话所属书，显式传入则必须一致。
    - ``original_text`` / ``final_text`` 都写进 payload；未给终稿时终稿＝原提案，
      ``revision`` 从 1 开始。传入不同终稿时记 ``edited_by=user_id``。
    - ``source_message_id`` / ``source_run_id`` / ``consent_message_id`` 若在
      本库存在则校验归属/书/会话一致性；不强制它们必须存在。
    - 本函数不写 runs/审批，不阻塞任何 run。
    """
    _check_str("user_id", user_id, max_len=64, required=True)
    _validate_kind(kind)
    _validate_text("original_text", original_text)
    _check_str("novel_id", novel_id, max_len=36)
    _check_str("session_id", session_id, max_len=36)
    _check_str("target_key", target_key, max_len=255)
    _check_str("source_message_id", source_message_id, max_len=36)
    _check_str("source_run_id", source_run_id, max_len=36)
    _check_str("consent_kind", consent_kind, max_len=32)
    _check_str("consent_message_id", consent_message_id, max_len=36)

    ts = now or _utcnow()
    session: AgentSession | None = None
    if session_id is not None:
        session = await db.get(AgentSession, session_id)
        if (
            session is None
            or session.cleared_at is not None
            or session.user_id != user_id
        ):
            raise SessionUnavailableError(
                f"会话不存在/已清空/不属于该用户: {session_id}"
            )
        if novel_id is None:
            novel_id = session.novel_id
        elif novel_id != session.novel_id:
            raise ValueError("novel_id 与 session 所属书不一致")

    if kind == KIND_WRITING_RULE_CONFIRM and not novel_id:
        raise ValueError("writing_rule_confirm 必须绑定一本书（novel_id）")

    await _validate_message_reference(
        db,
        source_message_id,
        field="source_message_id",
        user_id=user_id,
        novel_id=novel_id,
        session_id=session_id,
    )
    await _validate_message_reference(
        db,
        consent_message_id,
        field="consent_message_id",
        user_id=user_id,
        novel_id=novel_id,
        session_id=session_id,
    )
    await _validate_run_reference(
        db,
        source_run_id,
        field="source_run_id",
        user_id=user_id,
        novel_id=novel_id,
        session_id=session_id,
    )

    if final_text is None:
        final_text = original_text
    else:
        _validate_text("final_text", final_text)
    edited = final_text != original_text

    payload: dict[str, Any] = {
        "original_text": original_text,
        "final_text": final_text,
        "target": target,
        "validation": validation,
        "edited_by": user_id if edited else None,
        "edited_at": _iso(ts) if edited else None,
    }
    if extra_payload is not None:
        if not isinstance(extra_payload, Mapping):
            raise TypeError("extra_payload 必须是 JSON 对象")
        conflict = set(extra_payload) & _CORE_PAYLOAD_KEYS
        if conflict:
            raise ValueError(f"extra_payload 不得覆盖固定字段: {sorted(conflict)}")
        payload.update(extra_payload)
    try:
        payload_text = to_json_text(payload)
    except (TypeError, ValueError) as exc:
        raise ValueError("payload 必须可 JSON 序列化") from exc

    row = AgentInteraction(
        id=_new_id(),
        user_id=user_id,
        novel_id=novel_id,
        session_id=session_id,
        kind=kind,
        payload_json=payload_text,
        source_message_id=source_message_id,
        source_run_id=source_run_id,
        consent_kind=consent_kind,
        consent_message_id=consent_message_id,
        target_key=target_key,
        status=STATUS_PENDING,
        created_at=ts,
        updated_at=ts,
        revision=1,
    )
    db.add(row)
    await db.flush()

    superseded: list[AgentInteraction] = []
    if target_key is not None:
        conditions = [
            AgentInteraction.user_id == user_id,
            AgentInteraction.kind == kind,
            AgentInteraction.status == STATUS_PENDING,
            AgentInteraction.target_key == target_key,
            AgentInteraction.id != row.id,
        ]
        if novel_id is None:
            conditions.append(AgentInteraction.novel_id.is_(None))
        else:
            conditions.append(AgentInteraction.novel_id == novel_id)
        superseded = list(
            (
                await db.scalars(
                    select(AgentInteraction)
                    .where(*conditions)
                    .order_by(AgentInteraction.created_at, AgentInteraction.id)
                )
            ).all()
        )
        for old in superseded:
            old.status = STATUS_SUPERSEDED
            old.superseded_by_id = row.id
            old.decided_at = ts
            old.decided_by = "system"
            old.updated_at = ts
        if superseded:
            await db.flush()

    await _emit_changed(
        db,
        row,
        action="created",
        previous_status=None,
        now=ts,
        extra=(
            {"superseded_interaction_ids": [old.id for old in superseded]}
            if superseded
            else None
        ),
    )
    for old in superseded:
        await _emit_changed(
            db,
            old,
            action="superseded",
            previous_status=STATUS_PENDING,
            now=ts,
            reason="superseded_by_new_proposal",
        )
    return InteractionCreateResult(interaction=row, superseded=tuple(superseded))


# ── 读取 ────────────────────────────────────────────────────────────


async def get_interaction(
    db: AsyncSession, interaction_id: str, *, user_id: str | None = None
) -> AgentInteraction | None:
    row = await db.get(AgentInteraction, interaction_id)
    if row is None:
        return None
    if user_id is not None and row.user_id != user_id:
        return None
    return row


def _apply_interaction_filters(
    stmt: Any,
    *,
    user_id: str,
    novel_id: Any,
    session_id: Any,
    kind: str | None,
    status: str | None,
    target_key: str | None,
) -> Any:
    stmt = stmt.where(AgentInteraction.user_id == user_id)
    if novel_id is not UNSET:
        if novel_id is None:
            stmt = stmt.where(AgentInteraction.novel_id.is_(None))
        else:
            stmt = stmt.where(AgentInteraction.novel_id == novel_id)
    if session_id is not UNSET:
        if session_id is None:
            stmt = stmt.where(AgentInteraction.session_id.is_(None))
        else:
            stmt = stmt.where(AgentInteraction.session_id == session_id)
    if kind is not None:
        _validate_kind(kind)
        stmt = stmt.where(AgentInteraction.kind == kind)
    if status is not None:
        _validate_status(status)
        stmt = stmt.where(AgentInteraction.status == status)
    if target_key is not None:
        stmt = stmt.where(AgentInteraction.target_key == target_key)
    return stmt


async def list_interactions(
    db: AsyncSession,
    *,
    user_id: str,
    novel_id: Any = UNSET,
    session_id: Any = UNSET,
    kind: str | None = None,
    status: str | None = None,
    target_key: str | None = None,
    terminal_only: bool = False,
    limit: int | None = None,
    offset: int = 0,
) -> list[AgentInteraction]:
    """按用户 + 可选 scope/kind/status 查询；按 (created_at, id) 升序（回放序）。

    ``novel_id=None`` / ``session_id=None`` 是“筛该列为 NULL”而非“不筛”；
    不传则不过滤（账号级画像提案可用 ``novel_id=None`` 查）。
    """
    _check_str("user_id", user_id, max_len=64, required=True)
    if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
        raise ValueError("offset 必须是非负整数")
    lim = _validate_limit(limit)
    stmt = select(AgentInteraction)
    stmt = _apply_interaction_filters(
        stmt,
        user_id=user_id,
        novel_id=novel_id,
        session_id=session_id,
        kind=kind,
        status=status,
        target_key=target_key,
    )
    if terminal_only:
        stmt = stmt.where(AgentInteraction.status.in_(TERMINAL_STATUSES))
    stmt = stmt.order_by(AgentInteraction.created_at, AgentInteraction.id)
    if offset:
        stmt = stmt.offset(offset)
    if lim is not None:
        stmt = stmt.limit(lim)
    return list((await db.scalars(stmt)).all())


async def count_pending_interactions(
    db: AsyncSession,
    *,
    user_id: str,
    novel_id: Any = UNSET,
    kind: str | None = None,
) -> int:
    """snapshot/overview 可复用的 pending 计数（本函数不做 snapshot 响应）。"""
    stmt = select(func.count()).select_from(AgentInteraction)
    stmt = _apply_interaction_filters(
        stmt,
        user_id=user_id,
        novel_id=novel_id,
        session_id=UNSET,
        kind=kind,
        status=STATUS_PENDING,
        target_key=None,
    )
    value = await db.scalar(stmt)
    return int(value or 0)


async def list_terminal_interactions_for_backup(
    db: AsyncSession,
    *,
    user_id: str,
    novel_id: Any = UNSET,
) -> list[AgentInteraction]:
    """完整备份 v10 的交互导出候选：**仅终态**，pending 永不导出。

    - 只做状态过滤（并排除已清空会话的残留），不做序列化、来源 id 映射、
      恢复绑定；这些属于 3.x backup 任务。
    - 单书交付**不得**调用本函数（单书交付不含任何交互，pending 或终态都不含）。
    - 会话清空后其交互应已被删除；这里仍按 ``cleared_at`` 过滤防遗留。
    """
    _check_str("user_id", user_id, max_len=64, required=True)
    stmt = select(AgentInteraction).where(
        AgentInteraction.user_id == user_id,
        AgentInteraction.status.in_(TERMINAL_STATUSES),
    )
    if novel_id is not UNSET:
        if novel_id is None:
            stmt = stmt.where(AgentInteraction.novel_id.is_(None))
        else:
            stmt = stmt.where(AgentInteraction.novel_id == novel_id)
    cleared_sessions = select(AgentSession.id).where(
        AgentSession.cleared_at.is_not(None)
    )
    stmt = stmt.where(
        or_(
            AgentInteraction.session_id.is_(None),
            ~AgentInteraction.session_id.in_(cleared_sessions),
        )
    )
    stmt = stmt.order_by(AgentInteraction.created_at, AgentInteraction.id)
    return list((await db.scalars(stmt)).all())


# ── 编辑 / 终态迁移 ─────────────────────────────────────────────────


def _terminal_noop(interaction: AgentInteraction) -> InteractionResult:
    return InteractionResult(
        interaction=interaction,
        applied=False,
        previous_status=interaction.status,
        outcome=_terminal_outcome(interaction.status),
    )


async def edit_interaction(
    db: AsyncSession,
    interaction_id: str,
    *,
    user_id: str,
    final_text: str,
    expected_revision: int | None = None,
    now: datetime | None = None,
) -> InteractionResult:
    """修改 pending 文本：revision +1，原提案保留，写 edited_by/edited_at 与事件。

    终态（任何终态）返回已处理/已失效、不改不写事件；文本未变返回
    ``outcome=unchanged`` 且不递增 revision；旧 revision 抛
    :class:`InteractionRevisionConflictError`。
    """
    _validate_text("final_text", final_text)
    _validate_expected_revision(expected_revision)
    _check_str("user_id", user_id, max_len=64, required=True)
    interaction = await _require_interaction(db, interaction_id, user_id=user_id)
    if interaction.status != STATUS_PENDING:
        return _terminal_noop(interaction)
    _check_revision(interaction, expected_revision)
    payload = _load_payload(interaction)
    original, current = _payload_texts(payload)
    if current == final_text:
        return InteractionResult(
            interaction=interaction,
            applied=False,
            previous_status=STATUS_PENDING,
            outcome=OUTCOME_UNCHANGED,
        )
    ts = now or _utcnow()
    payload["original_text"] = original
    payload["final_text"] = final_text
    payload["edited_by"] = user_id
    payload["edited_at"] = _iso(ts)
    interaction.payload_json = to_json_text(payload)
    interaction.revision += 1
    interaction.updated_at = ts
    await db.flush()
    await _emit_changed(
        db,
        interaction,
        action="edited",
        previous_status=STATUS_PENDING,
        now=ts,
    )
    return InteractionResult(
        interaction=interaction,
        applied=True,
        previous_status=STATUS_PENDING,
        outcome=OUTCOME_APPLIED,
    )


async def approve_interaction(
    db: AsyncSession,
    interaction_id: str,
    *,
    user_id: str,
    final_text: str | None = None,
    expected_revision: int | None = None,
    now: datetime | None = None,
) -> InteractionResult:
    """作者确认（可带作者修改后的终稿）：pending → approved。

    带 ``final_text`` 且与原终稿不同时，先按编辑规则递增 revision 并写
    edited_by/edited_at，再置 approved（一张卡，不产生第二张）。终态重试返回
    已处理/已失效、不改不写事件。只记状态，不写记忆/画像行（3.2 负责）。
    """
    if final_text is not None:
        _validate_text("final_text", final_text)
    _validate_expected_revision(expected_revision)
    _check_str("user_id", user_id, max_len=64, required=True)
    interaction = await _require_interaction(db, interaction_id, user_id=user_id)
    if interaction.status != STATUS_PENDING:
        return _terminal_noop(interaction)
    _check_revision(interaction, expected_revision)
    ts = now or _utcnow()
    payload = _load_payload(interaction)
    original, current = _payload_texts(payload)
    payload["original_text"] = original
    payload["final_text"] = current
    if final_text is not None and final_text != current:
        payload["final_text"] = final_text
        payload["edited_by"] = user_id
        payload["edited_at"] = _iso(ts)
        interaction.revision += 1
    interaction.payload_json = to_json_text(payload)
    interaction.status = STATUS_APPROVED
    interaction.decided_at = ts
    interaction.decided_by = user_id
    interaction.updated_at = ts
    await db.flush()
    await _emit_changed(
        db,
        interaction,
        action="approved",
        previous_status=STATUS_PENDING,
        now=ts,
    )
    if interaction.kind == KIND_WRITING_RULE_CONFIRM and interaction.novel_id:
        # 3.2：作者确认（含改后确认）终稿 → 同事务写 writing_rule memory；
        # 只影响后续 run/生成。幂等：终态重试不会走到这里，重复调用由
        # source_interaction_id 去重（见 memory_consent_service）。
        from assistant import memory_consent_service

        await memory_consent_service.apply_approved_writing_rule(
            db, interaction, now=ts
        )
    elif interaction.kind == KIND_PROFILE_PROPOSAL:
        # 3.5 后端：敏感画像提案经确认/改后确认才写入画像（不注入正文）。
        from assistant import profile as profile_service

        await profile_service.apply_approved_profile_proposal(
            db, interaction, now=ts
        )
    return InteractionResult(
        interaction=interaction,
        applied=True,
        previous_status=STATUS_PENDING,
        outcome=OUTCOME_APPLIED,
    )


async def deny_interaction(
    db: AsyncSession,
    interaction_id: str,
    *,
    user_id: str,
    expected_revision: int | None = None,
    now: datetime | None = None,
) -> InteractionResult:
    """作者拒绝：pending → denied；终态/迟到返回已处理、不改不写事件。"""
    _validate_expected_revision(expected_revision)
    _check_str("user_id", user_id, max_len=64, required=True)
    interaction = await _require_interaction(db, interaction_id, user_id=user_id)
    if interaction.status != STATUS_PENDING:
        return _terminal_noop(interaction)
    _check_revision(interaction, expected_revision)
    ts = now or _utcnow()
    interaction.status = STATUS_DENIED
    interaction.decided_at = ts
    interaction.decided_by = user_id
    interaction.updated_at = ts
    await db.flush()
    await _emit_changed(
        db,
        interaction,
        action="denied",
        previous_status=STATUS_PENDING,
        now=ts,
    )
    return InteractionResult(
        interaction=interaction,
        applied=True,
        previous_status=STATUS_PENDING,
        outcome=OUTCOME_APPLIED,
    )


async def withdraw_interaction(
    db: AsyncSession,
    interaction_id: str,
    *,
    user_id: str,
    expected_revision: int | None = None,
    reason: str | None = None,
    now: datetime | None = None,
) -> InteractionResult:
    """作者撤下：pending → withdrawn；终态/迟到返回已处理、不改不写事件。"""
    _validate_expected_revision(expected_revision)
    _check_str("user_id", user_id, max_len=64, required=True)
    interaction = await _require_interaction(db, interaction_id, user_id=user_id)
    if interaction.status != STATUS_PENDING:
        return _terminal_noop(interaction)
    _check_revision(interaction, expected_revision)
    ts = now or _utcnow()
    interaction.status = STATUS_WITHDRAWN
    interaction.decided_at = ts
    interaction.decided_by = user_id
    interaction.updated_at = ts
    await db.flush()
    await _emit_changed(
        db,
        interaction,
        action="withdrawn",
        previous_status=STATUS_PENDING,
        now=ts,
        reason=reason,
    )
    return InteractionResult(
        interaction=interaction,
        applied=True,
        previous_status=STATUS_PENDING,
        outcome=OUTCOME_APPLIED,
    )


async def expire_interaction(
    db: AsyncSession,
    interaction_id: str,
    *,
    user_id: str,
    expected_revision: int | None = None,
    reason: str | None = None,
    now: datetime | None = None,
) -> InteractionResult:
    """服务端因依据/目标失效把 pending → expired（不是时间过期）。

    pending 永不因时间/刷新/重启自动过期；只有调用方确认绑定目标或依据已
    失效时才调用本函数。decided_by 记 ``system``。幂等：终态返回已处理/已失效。
    """
    _validate_expected_revision(expected_revision)
    _check_str("user_id", user_id, max_len=64, required=True)
    interaction = await _require_interaction(db, interaction_id, user_id=user_id)
    if interaction.status != STATUS_PENDING:
        return _terminal_noop(interaction)
    _check_revision(interaction, expected_revision)
    ts = now or _utcnow()
    interaction.status = STATUS_EXPIRED
    interaction.decided_at = ts
    interaction.decided_by = "system"
    interaction.updated_at = ts
    await db.flush()
    await _emit_changed(
        db,
        interaction,
        action="expired",
        previous_status=STATUS_PENDING,
        now=ts,
        reason=reason,
    )
    return InteractionResult(
        interaction=interaction,
        applied=True,
        previous_status=STATUS_PENDING,
        outcome=OUTCOME_APPLIED,
    )


async def supersede_interaction(
    db: AsyncSession,
    interaction_id: str,
    *,
    user_id: str,
    superseded_by_id: str,
    expected_revision: int | None = None,
    now: datetime | None = None,
) -> InteractionResult:
    """把 pending 置 superseded（仅限同 user/范围/kind/target_key 的新提案）。

    校验 new 存在且与旧卡同 user、同 kind、同书（含同为 NULL）、同非空
    ``target_key``；否则 ``ValueError``。终态返回已处理/已失效（不改
    ``superseded_by_id``）。一般由 ``create_interaction`` 自动完成；本函数
    供修复/显式迁移调用。
    """
    _validate_expected_revision(expected_revision)
    _check_str("user_id", user_id, max_len=64, required=True)
    _check_str("superseded_by_id", superseded_by_id, max_len=36, required=True)
    interaction = await _require_interaction(db, interaction_id, user_id=user_id)
    if interaction.status != STATUS_PENDING:
        return _terminal_noop(interaction)
    _check_revision(interaction, expected_revision)
    if superseded_by_id == interaction.id:
        raise ValueError("superseded_by_id 不能是交互自身")
    replacement = await db.get(AgentInteraction, superseded_by_id)
    if replacement is None or replacement.user_id != user_id:
        raise InteractionNotFoundError(f"替代提案不存在或不属于该用户: {superseded_by_id}")
    if (
        replacement.kind != interaction.kind
        or replacement.novel_id != interaction.novel_id
        or interaction.target_key is None
        or replacement.target_key != interaction.target_key
    ):
        raise ValueError("superseded 只能指向同用户/同范围/同 kind/同 target_key 的新提案")

    ts = now or _utcnow()
    interaction.status = STATUS_SUPERSEDED
    interaction.superseded_by_id = replacement.id
    interaction.decided_at = ts
    interaction.decided_by = "system"
    interaction.updated_at = ts
    await db.flush()
    await _emit_changed(
        db,
        interaction,
        action="superseded",
        previous_status=STATUS_PENDING,
        now=ts,
    )
    return InteractionResult(
        interaction=interaction,
        applied=True,
        previous_status=STATUS_PENDING,
        outcome=OUTCOME_APPLIED,
    )


# ── 清理 / 记忆清空边界 ─────────────────────────────────────────────


async def _delete_interactions(db: AsyncSession, *conditions: Any) -> int:
    result = await db.execute(
        delete(AgentInteraction)
        .where(*conditions)
        .execution_options(synchronize_session="fetch")
    )
    return int(result.rowcount or 0)


async def delete_interactions_for_session(
    db: AsyncSession, session_id: str, *, user_id: str | None = None
) -> int:
    """删除某会话全部交互（含终态，供归档会话清空用；幂等）。

    只删 ``agent_interactions``；会话墓碑/其它会话/书级记忆由调用方负责。
    清空归档会话请同时调用 ``repo.delete_session_contents`` 或本函数。
    """
    _check_str("session_id", session_id, max_len=36, required=True)
    if user_id is not None:
        _check_str("user_id", user_id, max_len=64, required=True)
        return await _delete_interactions(
            db,
            AgentInteraction.session_id == session_id,
            AgentInteraction.user_id == user_id,
        )
    return await _delete_interactions(
        db, AgentInteraction.session_id == session_id
    )


async def delete_interactions_for_thread(
    db: AsyncSession, *, user_id: str, novel_id: str, thread_key: str
) -> int:
    """删除一个线程内会话关联的交互（含终态）；不删没有 session 的书级交互。"""
    _check_str("user_id", user_id, max_len=64, required=True)
    _check_str("novel_id", novel_id, max_len=36, required=True)
    _check_str("thread_key", thread_key, max_len=64, required=True)
    session_ids = select(AgentSession.id).where(
        AgentSession.user_id == user_id,
        AgentSession.novel_id == novel_id,
        AgentSession.thread_key == thread_key,
    )
    return await _delete_interactions(
        db,
        AgentInteraction.user_id == user_id,
        AgentInteraction.session_id.in_(session_ids),
    )


async def delete_interactions_for_book(
    db: AsyncSession, *, user_id: str, novel_id: str
) -> int:
    """删除一本书范围内的全部交互（书级/会话内，含终态）；幂等。"""
    _check_str("user_id", user_id, max_len=64, required=True)
    _check_str("novel_id", novel_id, max_len=36, required=True)
    session_ids = select(AgentSession.id).where(
        AgentSession.user_id == user_id,
        AgentSession.novel_id == novel_id,
    )
    return await _delete_interactions(
        db,
        AgentInteraction.user_id == user_id,
        or_(
            AgentInteraction.novel_id == novel_id,
            AgentInteraction.session_id.in_(session_ids),
        ),
    )


async def delete_interactions_for_account(db: AsyncSession, *, user_id: str) -> int:
    """删除一个账号的全部交互（含账号级画像提案与所有书，含终态）；幂等。"""
    _check_str("user_id", user_id, max_len=64, required=True)
    return await _delete_interactions(db, AgentInteraction.user_id == user_id)


async def withdraw_pending_interactions(
    db: AsyncSession,
    *,
    user_id: str,
    kind: str,
    novel_id: Any = UNSET,
    reason: str = "memory_cleared",
    decided_by: str | None = None,
    now: datetime | None = None,
) -> tuple[AgentInteraction, ...]:
    """把匹配 scope 的 pending 交互全部置 withdrawn（带事件，同事务）。

    只动 ``status == pending``；approved/denied/expired/superseded 历史不改写。
    幂等：无 pending 时不写事件。``novel_id`` 不传 ＝ 该 user 全部书的该 kind；
    ``novel_id=None`` ＝ 账号级（``novel_id IS NULL``）。
    """
    _validate_kind(kind)
    _check_str("user_id", user_id, max_len=64, required=True)
    ts = now or _utcnow()
    stmt = select(AgentInteraction).where(
        AgentInteraction.user_id == user_id,
        AgentInteraction.kind == kind,
        AgentInteraction.status == STATUS_PENDING,
    )
    if novel_id is not UNSET:
        if novel_id is None:
            stmt = stmt.where(AgentInteraction.novel_id.is_(None))
        else:
            stmt = stmt.where(AgentInteraction.novel_id == novel_id)
    rows = list(
        (
            await db.scalars(
                stmt.order_by(AgentInteraction.created_at, AgentInteraction.id)
            )
        ).all()
    )
    decider = decided_by or "system"
    for row in rows:
        row.status = STATUS_WITHDRAWN
        row.decided_at = ts
        row.decided_by = decider
        row.updated_at = ts
    if rows:
        await db.flush()
        for row in rows:
            await _emit_changed(
                db,
                row,
                action="withdrawn",
                previous_status=STATUS_PENDING,
                now=ts,
                reason=reason,
            )
    return tuple(rows)


async def withdraw_pending_for_memory_clear(
    db: AsyncSession,
    *,
    user_id: str,
    memory_group: str,
    novel_id: str | None = None,
    now: datetime | None = None,
) -> tuple[AgentInteraction, ...]:
    """记忆/画像清空时的 pending 撤回边界（供 3.2 在同一事务调用）。

    - ``clear_writing_rules``：只撤该书（必须给 ``novel_id``）的 pending
      ``writing_rule_confirm``；
    - ``clear_notes``：无对应确认交互，返回空（不得撤写作规矩/画像）；
    - ``clear_profile``：只撤该 user 的 pending ``profile_proposal``（画像为
      user 级，``novel_id`` 不参与过滤）。
    """
    if memory_group not in MEMORY_GROUP_INTERACTION_KINDS:
        raise ValueError(f"未知记忆清空分组: {memory_group!r}")
    if memory_group == MEMORY_GROUP_CLEAR_NOTES:
        return ()
    if memory_group == MEMORY_GROUP_CLEAR_WRITING_RULES:
        if not novel_id:
            raise ValueError("clear_writing_rules 必须提供 novel_id")
        return await withdraw_pending_interactions(
            db,
            user_id=user_id,
            kind=KIND_WRITING_RULE_CONFIRM,
            novel_id=novel_id,
            reason="memory_cleared",
            decided_by=user_id,
            now=now,
        )
    return await withdraw_pending_interactions(
        db,
        user_id=user_id,
        kind=KIND_PROFILE_PROPOSAL,
        reason="profile_cleared",
        decided_by=user_id,
        now=now,
    )


# ── 幂等命令入口（agent_commands）──────────────────────────────────


def _command_payload(
    interaction_id: str, revision: int, final_text: str | None = None
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "interaction_id": interaction_id,
        "revision": revision,
    }
    if final_text is not None:
        payload["final_text"] = final_text
    return payload


def _command_result_document(result: InteractionResult) -> dict[str, Any]:
    interaction = result.interaction
    payload = _load_payload(interaction)
    _, final_text = _payload_texts(payload)
    return {
        "interaction_id": interaction.id,
        "status": interaction.status,
        "revision": interaction.revision,
        "applied": result.applied,
        "outcome": result.outcome,
        "previous_status": result.previous_status,
        "decided_at": _iso(interaction.decided_at),
        "decided_by": interaction.decided_by,
        "superseded_by_id": interaction.superseded_by_id,
        "final_text": final_text,
    }


def _command_result_from_interaction(
    result: InteractionResult, *, command_id: str, replayed: bool
) -> InteractionCommandResult:
    return InteractionCommandResult(
        command_id=command_id,
        interaction_id=result.interaction.id,
        status=result.interaction.status,
        revision=result.interaction.revision,
        applied=result.applied,
        outcome=result.outcome,
        previous_status=result.previous_status,
        replayed=replayed,
        decided_at=result.interaction.decided_at,
        decided_by=result.interaction.decided_by,
        superseded_by_id=result.interaction.superseded_by_id,
        final_text=_payload_texts(_load_payload(result.interaction))[1],
    )


def _stored_command_result(row: AgentCommand) -> InteractionCommandResult:
    if row.result_json is None:
        raise InteractionCommandPendingError(
            f"命令 {row.command_id} 已占位但结果尚未写入，请重试"
        )
    try:
        data = json.loads(row.result_json)
    except (TypeError, ValueError) as exc:
        raise InteractionServiceError(
            f"命令 {row.command_id} 的结果不是合法 JSON"
        ) from exc
    if not isinstance(data, dict) or data.get("outcome") not in _RESULT_OUTCOMES:
        raise InteractionServiceError(f"命令 {row.command_id} 的结果格式非法")
    revision = data.get("revision")
    if not isinstance(revision, int) or isinstance(revision, bool):
        raise InteractionServiceError(f"命令 {row.command_id} 的结果缺 revision")
    return InteractionCommandResult(
        command_id=row.command_id,
        interaction_id=str(data.get("interaction_id") or ""),
        status=str(data.get("status") or ""),
        revision=revision,
        applied=bool(data.get("applied")),
        outcome=str(data["outcome"]),
        previous_status=data.get("previous_status"),
        replayed=True,
        decided_at=_parse_iso(data.get("decided_at")),
        decided_by=data.get("decided_by"),
        superseded_by_id=data.get("superseded_by_id"),
        final_text=data.get("final_text"),
    )


async def _execute_interaction_command(
    db: AsyncSession,
    *,
    command_id: str,
    user_id: str,
    interaction_id: str,
    command_type: str,
    payload: dict[str, Any],
    operation: Callable[[AgentInteraction], Awaitable[InteractionResult]],
) -> InteractionCommandResult:
    """幂等 claim → 执行状态机 → 保存结果（结果与状态/事件同一事务）。"""
    _check_str("command_id", command_id, max_len=64, required=True)
    _check_str("interaction_id", interaction_id, max_len=36, required=True)
    _check_str("user_id", user_id, max_len=64, required=True)
    if command_type not in COMMAND_TYPES:
        raise ValueError(f"未知交互命令类型: {command_type!r}")

    existing = await repo.get_command(db, command_id)
    if existing is not None:
        # 用原行作用域做完整签名校验：同 id 不同用户/类型/载荷/作用域均由
        # repo.claim_command 抛 CommandConflictError（不吞）。
        async with db.begin_nested():
            row, created = await repo.claim_command(
                db,
                command_id=command_id,
                user_id=user_id,
                command_type=command_type,
                payload_json=payload,
                novel_id=existing.novel_id,
                thread_key=existing.thread_key,
                session_id=existing.session_id,
            )
            if not created:
                return _stored_command_result(row)
            # 极罕见：读取后原行消失，新占位成功；继续按新命令执行。
            interaction = await _require_interaction(db, interaction_id, user_id=user_id)
            result = await operation(interaction)
            await repo.complete_command(
                db, command_id, _command_result_document(result)
            )
            return _command_result_from_interaction(
                result, command_id=command_id, replayed=False
            )

    interaction = await _require_interaction(db, interaction_id, user_id=user_id)
    thread_key: str | None = None
    if interaction.session_id is not None:
        session = await db.get(AgentSession, interaction.session_id)
        if session is not None:
            thread_key = session.thread_key
    async with db.begin_nested():
        row, created = await repo.claim_command(
            db,
            command_id=command_id,
            user_id=user_id,
            command_type=command_type,
            payload_json=payload,
            novel_id=interaction.novel_id,
            thread_key=thread_key,
            session_id=interaction.session_id,
        )
        if not created:
            return _stored_command_result(row)
        # claim 后重新读取，避免与调用方先前的 ORM 状态不一致。
        interaction = await _require_interaction(db, interaction_id, user_id=user_id)
        result = await operation(interaction)
        await repo.complete_command(db, command_id, _command_result_document(result))
        return _command_result_from_interaction(
            result, command_id=command_id, replayed=False
        )


async def command_edit_interaction(
    db: AsyncSession,
    *,
    command_id: str,
    user_id: str,
    interaction_id: str,
    revision: int,
    final_text: str,
    now: datetime | None = None,
) -> InteractionCommandResult:
    """幂等命令 ``interaction_edit``：必须带当前 revision；文本变更才 +1。"""
    _validate_expected_revision(revision)
    _validate_text("final_text", final_text)
    payload = _command_payload(interaction_id, revision, final_text)

    async def _op(_interaction: AgentInteraction) -> InteractionResult:
        return await edit_interaction(
            db,
            interaction_id,
            user_id=user_id,
            final_text=final_text,
            expected_revision=revision,
            now=now,
        )

    return await _execute_interaction_command(
        db,
        command_id=command_id,
        user_id=user_id,
        interaction_id=interaction_id,
        command_type=COMMAND_INTERACTION_EDIT,
        payload=payload,
        operation=_op,
    )


async def command_approve_interaction(
    db: AsyncSession,
    *,
    command_id: str,
    user_id: str,
    interaction_id: str,
    revision: int,
    final_text: str | None = None,
    now: datetime | None = None,
) -> InteractionCommandResult:
    """幂等命令 ``interaction_approve``；可带作者修改后的 ``final_text``。"""
    _validate_expected_revision(revision)
    if final_text is not None:
        _validate_text("final_text", final_text)
    payload = _command_payload(interaction_id, revision, final_text)

    async def _op(_interaction: AgentInteraction) -> InteractionResult:
        result = await approve_interaction(
            db,
            interaction_id,
            user_id=user_id,
            final_text=final_text,
            expected_revision=revision,
            now=now,
        )
        if result.applied and result.interaction.status == STATUS_APPROVED:
            # 3.2：同事务写 writing_rule memory（只影响后续 run/生成）。
            # 延迟导入避免 interaction_service ↔ memory_consent_service 循环。
            from assistant import memory_consent_service

            await memory_consent_service.apply_approved_writing_rule(
                db, result.interaction, now=now
            )
        return result

    return await _execute_interaction_command(
        db,
        command_id=command_id,
        user_id=user_id,
        interaction_id=interaction_id,
        command_type=COMMAND_INTERACTION_APPROVE,
        payload=payload,
        operation=_op,
    )


async def command_deny_interaction(
    db: AsyncSession,
    *,
    command_id: str,
    user_id: str,
    interaction_id: str,
    revision: int,
    now: datetime | None = None,
) -> InteractionCommandResult:
    """幂等命令 ``interaction_deny``。"""
    _validate_expected_revision(revision)
    payload = _command_payload(interaction_id, revision)

    async def _op(_interaction: AgentInteraction) -> InteractionResult:
        return await deny_interaction(
            db,
            interaction_id,
            user_id=user_id,
            expected_revision=revision,
            now=now,
        )

    return await _execute_interaction_command(
        db,
        command_id=command_id,
        user_id=user_id,
        interaction_id=interaction_id,
        command_type=COMMAND_INTERACTION_DENY,
        payload=payload,
        operation=_op,
    )


async def command_withdraw_interaction(
    db: AsyncSession,
    *,
    command_id: str,
    user_id: str,
    interaction_id: str,
    revision: int,
    now: datetime | None = None,
) -> InteractionCommandResult:
    """幂等命令 ``interaction_withdraw``（作者显式撤下）。"""
    _validate_expected_revision(revision)
    payload = _command_payload(interaction_id, revision)

    async def _op(_interaction: AgentInteraction) -> InteractionResult:
        return await withdraw_interaction(
            db,
            interaction_id,
            user_id=user_id,
            expected_revision=revision,
            now=now,
        )

    return await _execute_interaction_command(
        db,
        command_id=command_id,
        user_id=user_id,
        interaction_id=interaction_id,
        command_type=COMMAND_INTERACTION_WITHDRAW,
        payload=payload,
        operation=_op,
    )


__all__ = [
    "ALLOWED_INTERACTION_TRANSITIONS",
    "BACKUP_INCLUDES_PENDING_INTERACTIONS",
    "COMMAND_INTERACTION_APPROVE",
    "COMMAND_INTERACTION_DENY",
    "COMMAND_INTERACTION_EDIT",
    "COMMAND_INTERACTION_WITHDRAW",
    "COMMAND_TYPES",
    "EVENT_INTERACTION_CHANGED",
    "KINDS",
    "KIND_PROFILE_PROPOSAL",
    "KIND_WRITING_RULE_CONFIRM",
    "MEMORY_GROUPS",
    "MEMORY_GROUP_CLEAR_NOTES",
    "MEMORY_GROUP_CLEAR_PROFILE",
    "MEMORY_GROUP_CLEAR_WRITING_RULES",
    "MEMORY_GROUP_INTERACTION_KINDS",
    "OUTCOME_ALREADY_INVALIDATED",
    "OUTCOME_ALREADY_PROCESSED",
    "OUTCOME_APPLIED",
    "OUTCOME_UNCHANGED",
    "SINGLE_BOOK_DELIVERY_INCLUDES_INTERACTIONS",
    "STATUSES",
    "STATUS_APPROVED",
    "STATUS_DENIED",
    "STATUS_EXPIRED",
    "STATUS_PENDING",
    "STATUS_SUPERSEDED",
    "STATUS_WITHDRAWN",
    "TERMINAL_STATUSES",
    "UNSET",
    "InteractionCommandPendingError",
    "InteractionCommandResult",
    "InteractionCreateResult",
    "InteractionNotFoundError",
    "InteractionResult",
    "InteractionRevisionConflictError",
    "InteractionServiceError",
    "approve_interaction",
    "command_approve_interaction",
    "command_deny_interaction",
    "command_edit_interaction",
    "command_withdraw_interaction",
    "count_pending_interactions",
    "create_interaction",
    "delete_interactions_for_account",
    "delete_interactions_for_book",
    "delete_interactions_for_session",
    "delete_interactions_for_thread",
    "deny_interaction",
    "edit_interaction",
    "expire_interaction",
    "get_interaction",
    "is_valid_transition",
    "list_interactions",
    "list_terminal_interactions_for_backup",
    "supersede_interaction",
    "validate_transition",
    "withdraw_interaction",
    "withdraw_pending_for_memory_clear",
    "withdraw_pending_interactions",
]
