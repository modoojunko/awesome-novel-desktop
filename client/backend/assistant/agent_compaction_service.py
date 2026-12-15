"""c-agent-context-compaction 2.1/2.3：持久化上下文压缩与手动 ``/compact``。

本模块只负责新运行时的 durable 压缩记录（``agent_compactions``）与
``compaction.start`` / ``compaction.summary`` / ``compaction.end``（失败时
``compaction.failed``）事件，以及一次显式压缩的完整编排。它不读写旧
``session_store``、不改旧 assistant router 的对话路径。

关键边界
--------

- **canonical 消息永不删除**：压缩只推进 ``covered_through_seq``。外发上下文由
  ``agent_context_service.project_canonical_context`` 按「最新有效摘要块 +
  seq > covered 的消息」重建。
- **安全切割**：只覆盖已收口（status 不在 streaming/running/...）、不属于活跃
  run、不属于未完成 attempt 的消息；边界永远落在完整 tool call/result 组之后，
  不会留下孤儿 tool 消息。当前未完成 attempt 及其后的消息保持原样。
- **可重复压缩**：以前一条有效 compaction 的 ``covered_through_seq`` 为起点，
  只摘要新增区间，并把上一份摘要（含 working_state）交给 summarizer 折叠。
  历史 ``covered_through_seq=0`` 的旧导入摘要不参与边界推进。
- **失败不落库**：摘要调用前先写 ``compaction.start``，成功才写
  ``agent_compactions`` 行 + ``compaction.summary`` + ``compaction.end``；
  失败写 ``compaction.failed`` 事件并抛错，不写 compaction 行，也不写假摘要。
  未闭合的 start 事件不会被投影器或查询 helper 当作成功压缩。
- **命令不入历史**：压缩只写事件/压缩记录/用量记录，不追加任何
  ``agent_messages``；事件 payload 只含 id/seq/计数/usage 元数据，不含
  对话正文、摘要正文或 system prompt 明文。
- **用量可审计**：摘要调用统一走 ``AIClient.chat``（operation
  ``assistant_compact``）。手动 ``/compact`` 没有 run，因此不伪造 run 归属：
  用量落在该会话的 ``agent_requests`` 行（``run_id=NULL``）与
  ``compaction.summary`` 事件（``tokens_in``/``tokens_out`` 仅在 provider
  确实回填时记录）；若未来自动压缩在 run 内调用，可传 ``usage_tracker``
  （或自动取当前任务的 ``current_run_usage_sink()``）把同一次调用计入该
  run 的 ``RunBudgetTracker``，不重复计。
- **事务边界**：本模块只 ``flush`` 不 ``commit``。模型调用前需要驱动事务的
  调用方自己决定事务边界；命令入口沿用 ``agent_command_service`` 的
  SAVEPOINT 原子边界（摘要失败时占位与所有业务写入一起回滚）。摘要开始前后
  都会复核线程空闲、维护 fence/generation 与上下文快照是否被并发推进。
"""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from itertools import pairwise
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from assistant import agent_context_service as context_service
from assistant import agent_repository as repo
from assistant import compact as compact_mod
from assistant.agent_repository import ACTIVE_RUN_STATUSES
from models.agent_runtime import (
    AgentAttempt,
    AgentCompaction,
    AgentMessage,
    AgentRequest,
    AgentRun,
    AgentSession,
)

logger = logging.getLogger(__name__)

# ── 事件 / 常量 ─────────────────────────────────────────────────────

EVENT_COMPACTION_START = "compaction.start"
EVENT_COMPACTION_SUMMARY = "compaction.summary"
EVENT_COMPACTION_END = "compaction.end"
EVENT_COMPACTION_FAILED = "compaction.failed"
#: 工具结果先行的裁剪记录（不推进 covered seq、不替代摘要生命周期）。
EVENT_COMPACTION_PRUNE = "compaction.prune"
COMPACTION_EVENT_TYPES = frozenset(
    {
        EVENT_COMPACTION_START,
        EVENT_COMPACTION_SUMMARY,
        EVENT_COMPACTION_END,
        EVENT_COMPACTION_FAILED,
        EVENT_COMPACTION_PRUNE,
    }
)

#: 工具结果裁剪：小于该字符数的结果不值得替换（占位文本反而更长）。
PRUNE_MIN_CHARS = 80
PRUNE_PLACEHOLDER = (
    "［工具结果已裁剪（原 {before} 字{tool_note}）；需要细节时请重新调用工具读取。］"
)

TRIGGER_MANUAL = "manual"
TRIGGER_AUTO_PRESSURE = "auto_pressure"
TRIGGER_CONTEXT_OVERFLOW = "context_overflow"

_SUMMARY_OPERATION = "assistant_compact"

#: 这些 status 的消息仍是半截输出 / 未收口 attempt，不能进入摘要覆盖区间。
_RUNNING_MESSAGE_STATUSES = frozenset(
    {"streaming", "running", "pending", "in_progress", "generating"}
)
_UNSETTLED_EXTRA_STATUSES = frozenset({"partial"})


class CompactionError(Exception):
    """压缩失败 / 拒绝（带稳定 code 与可序列化 details）。"""

    code = "compaction_error"

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        if code:
            self.code = code
        self.details = dict(details or {})

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": False,
            "code": self.code,
            "message": str(self),
            "details": dict(self.details),
        }


class CompactionRejectedError(CompactionError):
    """前置条件（线程忙 / fence / generation / 并发冲突）拒绝，无任何业务写入。"""

    code = "compaction_rejected"


@dataclass
class CompactionResult:
    """一次压缩尝试的结果（可直接序列化为命令回执）。"""

    outcome: str  # compacted | no_content
    applied: bool
    session_id: str
    compaction_id: str | None
    covered_through_seq: int
    previous_covered_through_seq: int
    model: str | None = None
    before: dict[str, Any] | None = None
    after: dict[str, Any] | None = None
    usage: dict[str, Any] = field(default_factory=dict)
    usage_reported: bool = False
    request_id: str | None = None
    command_id: str | None = None
    reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "outcome": self.outcome,
            "applied": self.applied,
            "session_id": self.session_id,
            "compaction_id": self.compaction_id,
            "covered_through_seq": self.covered_through_seq,
            "previous_covered_through_seq": self.previous_covered_through_seq,
            "model": self.model,
            "before": self.before,
            "after": self.after,
            "usage": dict(self.usage),
            "usage_reported": self.usage_reported,
        }
        if self.request_id is not None:
            payload["request_id"] = self.request_id
        if self.command_id is not None:
            payload["command_id"] = self.command_id
        if self.reason is not None:
            payload["reason"] = self.reason
        return payload


# ── 小工具 ──────────────────────────────────────────────────────────


@dataclass
class PruneResult:
    """一次工具结果裁剪的结果/审计摘要（无摘要调用，不改 covered seq）。"""

    trigger: str
    pruned_count: int = 0
    message_ids: list[str] = field(default_factory=list)
    message_seqs: list[int] = field(default_factory=list)
    chars_before: int = 0
    chars_after: int = 0
    saved_chars: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "trigger": self.trigger,
            "pruned_count": self.pruned_count,
            "message_ids": list(self.message_ids),
            "message_seqs": list(self.message_seqs),
            "chars_before": self.chars_before,
            "chars_after": self.chars_after,
            "saved_chars": self.saved_chars,
        }


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _as_naive_utc(value: datetime | None) -> datetime:
    ts = value or _utcnow()
    if ts.tzinfo is not None:
        ts = ts.astimezone(UTC).replace(tzinfo=None)
    return ts


def _iso(value: Any) -> str | None:
    if isinstance(value, datetime):
        return value.isoformat()
    if value is None:
        return None
    return str(value)


_MISSING = object()


def _get(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, Mapping):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _payload_of(obj: Any) -> dict[str, Any]:
    raw = _get(obj, "payload_json", _MISSING)
    if raw is _MISSING:
        raw = _get(obj, "payload", None)
    if isinstance(raw, Mapping):
        return dict(raw)
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
        except (TypeError, ValueError):
            return {}
        if isinstance(parsed, Mapping):
            return dict(parsed)
    return {}


def _seq_of(obj: Any) -> int:
    try:
        return int(_get(obj, "seq", 0) or 0)
    except (TypeError, ValueError):
        return 0


def _role_of(obj: Any) -> str:
    return str(_get(obj, "role", "") or "")


def _kind_of(obj: Any) -> str:
    return str(_get(obj, "kind", "") or "")


def _int_or(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _compaction_key(row: Any) -> tuple[int, str, str]:
    return (
        _int_or(_get(row, "covered_through_seq", 0)),
        _iso(_get(row, "created_at", None)) or "",
        str(_get(row, "id", "") or ""),
    )


def is_compaction_valid(row: Any) -> bool:
    """有效压缩：有覆盖边界且摘要或 working_state 非空（未完成的空摘要无效）。"""
    covered = _int_or(_get(row, "covered_through_seq", 0))
    summary = str(_get(row, "summary_text", "") or "")
    working_state = str(_get(row, "working_state", "") or "")
    return covered > 0 and bool(summary.strip() or working_state.strip())


def _latest_valid(rows: Sequence[Any]) -> Any | None:
    candidates = [row for row in rows if is_compaction_valid(row)]
    if not candidates:
        return None
    return max(candidates, key=_compaction_key)


# ── 记录 / 查询 API helper ──────────────────────────────────────────


async def _load_all_messages(
    db: AsyncSession, session_id: str
) -> list[AgentMessage]:
    return list(
        (
            await db.scalars(
                select(AgentMessage)
                .where(AgentMessage.session_id == session_id)
                .order_by(AgentMessage.seq.asc())
            )
        ).all()
    )


async def _load_all_compactions(
    db: AsyncSession, session_id: str
) -> list[AgentCompaction]:
    return list(
        (
            await db.scalars(
                select(AgentCompaction)
                .where(AgentCompaction.session_id == session_id)
                .order_by(
                    AgentCompaction.covered_through_seq.asc(),
                    AgentCompaction.created_at.asc(),
                    AgentCompaction.id.asc(),
                )
            )
        ).all()
    )


async def list_compactions(
    db: AsyncSession, session_id: str, *, limit: int | None = None
) -> list[AgentCompaction]:
    """按会话列出全部压缩记录（最新边界/时间在前；无效旧导入行也在列表中）。"""
    stmt = (
        select(AgentCompaction)
        .where(AgentCompaction.session_id == session_id)
        .order_by(
            AgentCompaction.covered_through_seq.desc(),
            AgentCompaction.created_at.desc(),
            AgentCompaction.id.desc(),
        )
    )
    if limit is not None:
        stmt = stmt.limit(max(0, int(limit)))
    return list((await db.scalars(stmt)).all())


async def get_latest_compaction(
    db: AsyncSession, session_id: str, *, valid_only: bool = True
) -> AgentCompaction | None:
    """按会话取最新压缩。

    ``valid_only=True``（默认）只返回能推进边界的有效记录：旧导入
    ``covered_through_seq=0`` 的只读摘要 / 空摘要不参与边界推进。需要看
    原始最新行时传 ``valid_only=False``（排序与投影器同源：covered、
    created_at、id）。
    """
    rows = await _load_all_compactions(db, session_id)
    if not rows:
        return None
    if not valid_only:
        return max(rows, key=_compaction_key)
    return _latest_valid(rows)


def serialize_compaction(row: Any) -> dict[str, Any]:
    """稳定可序列化形状（供客户端/查询 API；含摘要正文，仅授权读取路径使用）。"""
    covered = _int_or(_get(row, "covered_through_seq", 0))
    return {
        "id": str(_get(row, "id", "") or ""),
        "session_id": str(_get(row, "session_id", "") or ""),
        "covered_through_seq": covered,
        "summary_text": str(_get(row, "summary_text", "") or ""),
        "working_state": _get(row, "working_state", None),
        "model": _get(row, "model", None),
        "created_at": _iso(_get(row, "created_at", None)),
        "valid": is_compaction_valid(row),
    }


async def get_compaction_coverage(
    db: AsyncSession, session_id: str
) -> dict[str, Any]:
    """返回会话压缩覆盖范围：最新有效边界、最新消息 seq 与未覆盖消息数。"""
    latest = await get_latest_compaction(db, session_id, valid_only=True)
    covered = _int_or(_get(latest, "covered_through_seq", 0)) if latest else 0
    latest_seq = int(
        (
            await db.scalar(
                select(func.coalesce(func.max(AgentMessage.seq), 0)).where(
                    AgentMessage.session_id == session_id
                )
            )
        )
        or 0
    )
    uncovered = int(
        (
            await db.scalar(
                select(func.count())
                .select_from(AgentMessage)
                .where(
                    AgentMessage.session_id == session_id,
                    AgentMessage.seq > covered,
                )
            )
        )
        or 0
    )
    total = int(
        (
            await db.scalar(
                select(func.count())
                .select_from(AgentCompaction)
                .where(AgentCompaction.session_id == session_id)
            )
        )
        or 0
    )
    latest_id = str(_get(latest, "id", "") or "") if latest else None
    return {
        "session_id": session_id,
        "compaction_id": latest_id or None,
        "covered_through_seq": covered,
        "latest_message_seq": latest_seq,
        "uncovered_messages": uncovered,
        "compactions": total,
        "latest": serialize_compaction(latest) if latest is not None else None,
    }


# ── 安全切割（纯函数）──────────────────────────────────────────────


def _settled_message(
    row: Any,
    *,
    active_run_ids: frozenset[str],
    running_attempt_ids: frozenset[str],
) -> bool:
    status = str(_get(row, "status", "done") or "done").strip().lower()
    if status in _RUNNING_MESSAGE_STATUSES or status in _UNSETTLED_EXTRA_STATUSES:
        return False
    run_id = str(_get(row, "run_id", "") or "")
    if run_id and run_id in active_run_ids:
        return False
    attempt_id = str(_get(row, "attempt_id", "") or "")
    return not (attempt_id and attempt_id in running_attempt_ids)


def _eligible_max_seq(
    messages: Sequence[Any],
    *,
    start_seq: int,
    active_run_ids: frozenset[str],
    running_attempt_ids: frozenset[str],
) -> int:
    """从 ``start_seq`` 之后起，最远可被覆盖的已收口消息 seq。"""
    eligible = start_seq
    for row in sorted(messages, key=_seq_of):
        seq = _seq_of(row)
        if seq <= start_seq:
            continue
        if not _settled_message(
            row,
            active_run_ids=active_run_ids,
            running_attempt_ids=running_attempt_ids,
        ):
            break
        eligible = seq
    return eligible


def _safe_boundaries(
    messages: Sequence[Any], *, start_seq: int, eligible_max_seq: int
) -> list[int]:
    """在 ``(start_seq, eligible_max_seq]`` 内给出不拆 tool 配对的安全边界 seq。

    边界语义是「包含式」：``covered_through_seq = boundary`` 表示 seq ≤ boundary
    的消息都被摘要覆盖。若 assistant tool_call 还有后续 tool 结果（即使结果在
    eligible 范围之外），call 到最后一个 result 之间的消息都不能作为边界；
    边界也不能恰好停在一条 tool 结果之前（否则尾部以孤儿 tool 开头）。
    """
    rows = sorted((row for row in messages if _seq_of(row) > start_seq), key=_seq_of)
    if not rows:
        return []

    results_by_call: dict[str, list[int]] = {}
    calls_at: dict[int, list[str]] = {}
    for row in rows:
        seq = _seq_of(row)
        role = _role_of(row)
        if role == "tool":
            call_id = str(_get(row, "tool_call_id", "") or "")
            if call_id:
                results_by_call.setdefault(call_id, []).append(seq)
        elif role == "assistant" and _kind_of(row) == "tool_call":
            payload = _payload_of(row)
            raw_calls = payload.get("tool_calls")
            ids: list[str] = []
            if isinstance(raw_calls, list):
                for call in raw_calls:
                    if isinstance(call, Mapping) and call.get("id"):
                        ids.append(str(call.get("id")))
            calls_at[seq] = ids

    blocked: set[int] = set()
    for call_seq, ids in calls_at.items():
        ends = [call_seq]
        for call_id in ids:
            ends.extend(
                seq for seq in results_by_call.get(call_id, []) if seq > call_seq
            )
        end = max(ends)
        if end > call_seq:
            for row in rows:
                seq = _seq_of(row)
                if call_seq <= seq < end:
                    blocked.add(seq)

    # 边界后面紧跟 tool 结果 = 尾部可能从孤儿 tool 开始（已有配对组也已覆盖）。
    for prev_row, next_row in pairwise(rows):
        if _role_of(next_row) == "tool":
            blocked.add(_seq_of(prev_row))

    return [
        seq
        for seq in (_seq_of(row) for row in rows)
        if seq <= eligible_max_seq and seq not in blocked
    ]


# ── 会话上下文 / 容量 / 模型解析 ────────────────────────────────────


async def _assert_thread_idle(
    db: AsyncSession, *, user_id: str, novel_id: str, thread_key: str
) -> None:
    active = await repo.get_active_run(db, user_id, novel_id, thread_key)
    depth = await repo.queue_depth(
        db, user_id=user_id, novel_id=novel_id, thread_key=thread_key
    )
    if active is not None or depth:
        raise CompactionRejectedError(
            "现在还不能压缩上下文：请先等这一轮结束，并处理完待处理消息。",
            code="thread_not_idle",
            details={
                "active_run_id": active.id if active is not None else None,
                "pending_count": int(depth),
            },
        )


async def _assert_fence_generation(
    db: AsyncSession, *, user_id: str, novel_id: str, generation: int
) -> None:
    from assistant import agent_fence_service as fence_service

    validation = await fence_service.check_worker_commit(
        db, user_id=user_id, novel_id=novel_id, generation=generation
    )
    if validation.ok:
        return
    code = "maintenance_rejected"
    if validation.reason == "maintenance_fence_active":
        code = "maintenance_fence_active"
    elif validation.reason == "generation_stale":
        code = "maintenance_generation_changed"
    raise CompactionRejectedError(
        "维护操作进行中或上下文状态已变化，暂时不能压缩，请稍后重试。",
        code=code,
        details={
            "reason": validation.reason,
            "generation": validation.generation,
            "current_generation": validation.current_generation,
            "user_fence_id": validation.user_fence_id,
            "book_fence_id": validation.book_fence_id,
        },
    )


async def _load_prompt_context(
    db: AsyncSession, *, user_id: str, novel_id: str, thread_key: str
) -> dict[str, Any]:
    """与 ``context_capacity_provider`` / executor 同源解析 system/tools/model。"""
    (
        model,
        vendor,
        api_format,
        native,
        echo_reasoning,
        system,
        tools,
        resolution,
    ) = await context_service._resolve_session_window_and_prompt(
        db, user_id=user_id, novel_id=novel_id, thread_key=thread_key
    )
    return {
        "model": model,
        "vendor": vendor,
        "api_format": api_format,
        "native": native,
        "echo_reasoning": echo_reasoning,
        "system": system,
        "tools": tools,
        "resolution": resolution,
    }


def _capacity_from_parts(
    *,
    messages: Sequence[Any],
    compactions: Sequence[Any],
    prompt_ctx: Mapping[str, Any],
) -> dict[str, Any]:
    projection = context_service.project_canonical_context(
        messages,
        compactions=compactions,
        native=bool(prompt_ctx.get("native")),
        echo_reasoning=bool(prompt_ctx.get("echo_reasoning")),
    )
    return context_service.context_capacity(
        messages=projection.messages,
        system=str(prompt_ctx.get("system") or ""),
        tools=prompt_ctx.get("tools") or [],
        model=str(prompt_ctx.get("model") or ""),
        provider=str(prompt_ctx.get("api_format") or ""),
        vendor=str(prompt_ctx.get("vendor") or ""),
    )


async def _create_summary_client(
    db: AsyncSession,
    *,
    user_id: str,
    novel_id: str,
    thread_key: str,
    model: str = "",
) -> Any:
    """按本书绑定 / 线程 model_override 构造统一 AI client（与 executor 同源）。

    测试可 monkeypatch 本函数注入假 client；生产路径只走
    ``ai_client.get_ai_client_for_novel``。
    """
    from ai_client import get_ai_client_for_novel
    from models.project import Novel

    novel = await db.get(Novel, novel_id)
    if novel is None:
        raise ValueError("书籍不存在")
    thread = await repo.get_thread(db, user_id, novel_id, thread_key)
    override = str(getattr(thread, "model_override", "") or "")
    api_config_id = str(getattr(novel, "ai_config_id", "") or "") if override else ""
    return await get_ai_client_for_novel(
        novel_id,
        api_config_id=api_config_id or None,
        model=override or None,
    )


def _recorded_usage(raw: Mapping[str, Any] | None) -> dict[str, Any]:
    """只保留 provider/AI client 真正回填了的用量字段，不猜、不补齐。"""
    out: dict[str, Any] = {}
    if not isinstance(raw, Mapping):
        return out
    for key in ("tokens_in", "tokens_out"):
        if key not in raw:
            continue
        value = raw.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        number = int(value)
        if number >= 0:
            out[key] = number
    if "cost" in raw:
        value = raw.get("cost")
        if not isinstance(value, bool) and isinstance(value, (int, float)):
            number_f = float(value)
            if number_f >= 0:
                out["cost"] = number_f
    return out


def _history_summary_text(prior: Any) -> str:
    if prior is None:
        return ""
    summary = str(_get(prior, "summary_text", "") or "").strip()
    working_state = str(_get(prior, "working_state", "") or "").strip()
    if working_state:
        return (
            (summary + "\n\n" if summary else "")
            + "## Previous working state\n"
            + working_state
        ).strip()
    return summary


def build_summary_transcript(span_rows: Sequence[Any]) -> list[dict[str, Any]]:
    """canonical 行 → summarizer 可读的 native 转写（含成对 tool_calls/tool）。

    复用 canonical 投影器；不过这里的输入只用于生成摘要，不用于外发请求。
    """
    projection = context_service.project_canonical_context(
        list(span_rows),
        native=True,
        include_cross_turn_tools=True,
        current_run_id="",
    )
    return [
        message
        for message in projection.messages
        if message.get("role") in ("user", "assistant", "tool")
    ]


def _projection_for_rows(
    messages: Sequence[Any], compactions: Sequence[Any], *, native: bool
) -> list[dict[str, Any]]:
    return context_service.project_canonical_context(
        messages, compactions=compactions, native=native
    ).messages


async def _emit_event(
    db: AsyncSession,
    session_id: str,
    *,
    user_id: str,
    event_type: str,
    payload: Mapping[str, Any],
    run_id: str | None = None,
) -> Any:
    return await repo.append_event(
        db,
        session_id,
        event_type=event_type,
        payload_json=dict(payload),
        run_id=run_id,
        user_id=user_id,
    )


async def _emit_failed_event(
    db: AsyncSession,
    *,
    session_id: str,
    user_id: str,
    payload: Mapping[str, Any],
    run_id: str | None = None,
) -> None:
    """失败事件是 best-effort：事务已坏时不能覆盖原始失败。"""
    try:
        await _emit_event(
            db,
            session_id,
            user_id=user_id,
            event_type=EVENT_COMPACTION_FAILED,
            payload=payload,
            run_id=run_id,
        )
    except Exception:  # noqa: BLE001 - 不让失败事件覆盖主错误
        logger.warning("compaction.failed event could not be recorded", exc_info=True)


# ── 主入口 ──────────────────────────────────────────────────────────


async def prune_tool_results(
    db: AsyncSession,
    *,
    session_id: str,
    user_id: str,
    trigger: str = TRIGGER_AUTO_PRESSURE,
    run_id: str | None = None,
    expected_generation: int | None = None,
    keep_recent_current_run: int = 1,
) -> PruneResult:
    """工具结果优先裁剪：替换大的旧 tool_result 内容后可由调用方重新计量。

    - 只改 ``agent_messages.content`` + payload 审计元数据，不删消息、不动
      role/kind/tool_call_id（native tool call/result 配对不变）；
    - 已 covered 的消息不再动；优先裁旧结果，当前 run 最近
      ``keep_recent_current_run`` 条 tool 结果保留原文；
    - 每次实际裁剪写 ``compaction.prune`` 事件（trigger/message_seqs/字符数），
      不写 compaction 行、不调用摘要模型、不伪造摘要。
    """
    session = await db.get(AgentSession, session_id)
    if (
        session is None
        or session.user_id != user_id
        or session.cleared_at is not None
    ):
        raise CompactionRejectedError(
            "会话不存在、已清空或不属于该用户",
            code="session_unavailable",
            details={"session_id": session_id},
        )
    if expected_generation is not None:
        await _assert_fence_generation(
            db,
            user_id=user_id,
            novel_id=session.novel_id,
            generation=expected_generation,
        )
    messages = await _load_all_messages(db, session_id)
    compactions = await _load_all_compactions(db, session_id)
    prior = _latest_valid(compactions)
    prior_covered = _int_or(_get(prior, "covered_through_seq", 0)) if prior else 0

    candidates = [
        row
        for row in messages
        if _seq_of(row) > prior_covered
        and _role_of(row) == "tool"
        and str(_get(row, "content", "") or "") and len(str(_get(row, "content", "") or "")) > PRUNE_MIN_CHARS
    ]
    # 当前 run 最近一条工具结果保留原文（模型刚看过）；更旧的结果优先裁。
    current_run_id = str(run_id or "")
    if current_run_id and keep_recent_current_run > 0:
        current_tool_rows = [
            row for row in candidates if str(_get(row, "run_id", "") or "") == current_run_id
        ]
        protected = {
            str(_get(row, "id", "") or "")
            for row in current_tool_rows[-keep_recent_current_run:]
        }
        candidates = [
            row for row in candidates if str(_get(row, "id", "") or "") not in protected
        ]

    result = PruneResult(trigger=trigger)
    for row in candidates:
        content = str(_get(row, "content", "") or "")
        if len(content) <= PRUNE_MIN_CHARS:
            continue
        payload = _payload_of(row)
        tool_name = str(payload.get("tool") or "").strip()
        tool_note = f"，{tool_name}" if tool_name else ""
        placeholder = PRUNE_PLACEHOLDER.format(before=len(content), tool_note=tool_note)
        if len(placeholder) >= len(content):
            continue
        before_sha = hashlib.sha256(content.encode("utf-8")).hexdigest()
        row.content = placeholder
        payload["pruned"] = {
            "by": "agent_context_pruner",
            "trigger": trigger,
            "chars_before": len(content),
            "chars_after": len(placeholder),
            "sha256_before": before_sha,
        }
        row.payload_json = json.dumps(payload, ensure_ascii=False)
        result.pruned_count += 1
        result.message_ids.append(str(_get(row, "id", "") or ""))
        result.message_seqs.append(_seq_of(row))
        result.chars_before += len(content)
        result.chars_after += len(placeholder)
    if result.pruned_count:
        result.saved_chars = result.chars_before - result.chars_after
        await db.flush()
        await _emit_event(
            db,
            session_id,
            user_id=user_id,
            event_type=EVENT_COMPACTION_PRUNE,
            payload={
                **result.to_dict(),
                "model": None,
            },
            run_id=run_id,
        )
    return result


async def compact_session(
    db: AsyncSession,
    *,
    session_id: str,
    user_id: str,
    novel_id: str | None = None,
    thread_key: str | None = None,
    trigger: str = TRIGGER_MANUAL,
    command_id: str | None = None,
    now: datetime | None = None,
    require_idle: bool = True,
    expected_generation: int | None = None,
    complete_fn: Callable[[str, str], Awaitable[str]] | None = None,
    client: Any | None = None,
    model: str = "",
    provider: str = "",
    run_id: str | None = None,
    attempt_id: str | None = None,
    usage_tracker: Any | None = None,
    protect_from_seq: int | None = None,
) -> CompactionResult:
    """对会话做一次安全压缩。

    - 无新的已收口消息 / 无内容：返回 ``outcome='no_content'``，不写压缩记录、
      事件、请求用量行。
    - 成功：写 ``agent_compactions`` 与 start/summary/end 事件，返回前后容量。
    - 失败 / 并发冲突：不写 compaction 行，抛 :class:`CompactionError`。
    - ``protect_from_seq``：自动压缩在活跃 run 内执行时，禁止覆盖 >= 该 seq 的
      消息（当前轮 user 消息可能 run_id 为空而被误判已收口；保护它与其后的
      当前轮步骤）。默认 None（手动 /compact 无此保护，要求线程空闲）。
    """
    session = await db.get(AgentSession, session_id)
    if (
        session is None
        or session.user_id != user_id
        or session.cleared_at is not None
    ):
        raise CompactionRejectedError(
            "会话不存在、已清空或不属于该用户",
            code="session_unavailable",
            details={"session_id": session_id},
        )
    resolved_novel = novel_id or session.novel_id
    resolved_thread = (
        thread_key if thread_key is not None else str(session.thread_key or "")
    )

    if require_idle:
        await _assert_thread_idle(
            db,
            user_id=user_id,
            novel_id=resolved_novel,
            thread_key=resolved_thread,
        )
    from assistant import agent_queue_service as queue_service

    generation = (
        int(expected_generation)
        if expected_generation is not None
        else await queue_service.current_maintenance_generation(
            db, user_id=user_id, novel_id=resolved_novel
        )
    )
    await _assert_fence_generation(
        db,
        user_id=user_id,
        novel_id=resolved_novel,
        generation=generation,
    )

    prompt_ctx: dict[str, Any] | None = None
    try:
        prompt_ctx = await _load_prompt_context(
            db,
            user_id=user_id,
            novel_id=resolved_novel,
            thread_key=resolved_thread,
        )
    except Exception:  # noqa: BLE001 - 容量只是增强，不阻断压缩
        logger.warning("compaction prompt/capacity context failed", exc_info=True)
        prompt_ctx = None

    messages = await _load_all_messages(db, session_id)
    compactions = await _load_all_compactions(db, session_id)
    prior = _latest_valid(compactions)
    prior_covered = _int_or(_get(prior, "covered_through_seq", 0)) if prior else 0
    prior_id = str(_get(prior, "id", "") or "") if prior is not None else None
    prior_count = len(compactions)
    latest_seq_at_prepare = max((_seq_of(m) for m in messages), default=0)

    def _safe_before() -> dict[str, Any] | None:
        if prompt_ctx is None:
            return None
        try:
            return _capacity_from_parts(
                messages=messages, compactions=compactions, prompt_ctx=prompt_ctx
            )
        except Exception:  # noqa: BLE001
            logger.warning("compaction before-capacity failed", exc_info=True)
            return None

    before_capacity = _safe_before()

    from assistant.agent_startup_service import RUNNING_ATTEMPT_STATUSES

    active_run_ids = frozenset(
        str(v)
        for v in (
            await db.scalars(
                select(AgentRun.id).where(
                    AgentRun.session_id == session_id,
                    AgentRun.status.in_(ACTIVE_RUN_STATUSES),
                )
            )
        ).all()
    )
    running_attempt_ids = frozenset(
        str(v)
        for v in (
            await db.scalars(
                select(AgentAttempt.id).where(
                    AgentAttempt.session_id == session_id,
                    AgentAttempt.status.in_(RUNNING_ATTEMPT_STATUSES),
                )
            )
        ).all()
    )
    # 与 startup/importer 同一组「未收口」状态；attempt 状态直接复用 startup。
    eligible_max = _eligible_max_seq(
        messages,
        start_seq=prior_covered,
        active_run_ids=active_run_ids,
        running_attempt_ids=running_attempt_ids,
    )
    if protect_from_seq is not None:
        eligible_max = min(
            eligible_max, max(prior_covered, int(protect_from_seq) - 1)
        )
    candidates = _safe_boundaries(
        messages, start_seq=prior_covered, eligible_max_seq=eligible_max
    )

    if not candidates:
        has_any_pending = any(_seq_of(m) > prior_covered for m in messages)
        return CompactionResult(
            outcome="no_content",
            applied=False,
            session_id=session_id,
            compaction_id=None,
            covered_through_seq=prior_covered,
            previous_covered_through_seq=prior_covered,
            model=None,
            before=before_capacity,
            after=before_capacity,
            command_id=command_id,
            reason=(
                "nothing_compactable"
                if has_any_pending
                else "no_new_messages"
            ),
        )

    # 显式 /compact 覆盖全部已收口且可安全切割的消息；保留不可切割/未收口尾部。
    boundary = candidates[-1]
    span_rows = [
        row
        for row in messages
        if prior_covered < _seq_of(row) <= boundary
    ]
    transcript = build_summary_transcript(span_rows)
    if not transcript:
        return CompactionResult(
            outcome="no_content",
            applied=False,
            session_id=session_id,
            compaction_id=None,
            covered_through_seq=prior_covered,
            previous_covered_through_seq=prior_covered,
            model=None,
            before=before_capacity,
            after=before_capacity,
            command_id=command_id,
            reason="nothing_compactable",
        )

    resolved_model = str(model or "")
    if prompt_ctx is not None:
        resolved_model = resolved_model or str(prompt_ctx.get("model") or "")
        provider = provider or str(prompt_ctx.get("api_format") or "")
        if not provider:
            provider = str(prompt_ctx.get("vendor") or "")
    if complete_fn is None and client is None:
        try:
            client = await _create_summary_client(
                db,
                user_id=user_id,
                novel_id=resolved_novel,
                thread_key=resolved_thread,
                model=resolved_model,
            )
        except Exception as exc:
            raise CompactionError(
                "无法调用摘要模型，原上下文保持不变。",
                code="summary_model_unavailable",
                details={"error_type": type(exc).__name__},
            ) from exc
    if not resolved_model and client is not None:
        resolved_model = str(
            getattr(client, "_model", "") or getattr(client, "model", "") or ""
        )
    if not provider and client is not None:
        provider = str(
            getattr(client, "_provider", "") or getattr(client, "provider", "") or ""
        )

    compaction_id = str(uuid.uuid4())
    now_ts = _as_naive_utc(now)
    start_payload = {
        "compaction_id": compaction_id,
        "trigger": trigger,
        "command_id": command_id,
        "model": resolved_model or None,
        "previous_covered_through_seq": prior_covered,
        "covered_through_seq": boundary,
        "message_count": len(span_rows),
    }
    await _emit_event(
        db,
        session_id,
        user_id=user_id,
        event_type=EVENT_COMPACTION_START,
        payload=start_payload,
        run_id=run_id,
    )

    prior_summary = _history_summary_text(prior)
    usage_dict: dict[str, Any] = {}

    async def _complete(system: str, user_text: str) -> str:
        if complete_fn is not None:
            return await complete_fn(system, user_text)
        return await client.chat(
            model=resolved_model,
            system=system,
            messages=[{"role": "user", "content": user_text}],
            max_tokens=compact_mod.SUMMARY_MAX_TOKENS,
            usage=usage_dict,
            operation=_SUMMARY_OPERATION,
        )

    def _record_failed_usage(failed_usage: Mapping[str, Any]) -> dict[str, Any]:
        """失败摘要若 provider 真回填了 usage，也要计入 run 预算（不伪成功）。"""
        recorded = _recorded_usage(failed_usage)
        if recorded:
            tracker = usage_tracker
            if tracker is None:
                from assistant.agent_budget_service import current_run_usage_sink

                tracker = current_run_usage_sink()
            usage_tracker_for_compaction(
                tracker, recorded_usage=recorded, model=resolved_model
            )
        return recorded

    try:
        summary = await compact_mod.summarize_span(
            _complete, transcript, prior_summary=prior_summary
        )
    except Exception as exc:
        failed_usage = _record_failed_usage(usage_dict)
        await _emit_failed_event(
            db,
            session_id=session_id,
            user_id=user_id,
            payload={
                **start_payload,
                "reason": "summary_failed",
                "error_type": type(exc).__name__,
                "usage": failed_usage,
                "usage_reported": bool(failed_usage),
            },
            run_id=run_id,
        )
        raise CompactionError(
            "上下文压缩失败，原上下文保持不变，可稍后重试。",
            code="compaction_failed",
            details={
                "reason": "summary_failed",
                "error_type": type(exc).__name__,
            },
        ) from exc

    summary = str(summary or "").strip()
    if not summary:
        failed_usage = _record_failed_usage(usage_dict)
        await _emit_failed_event(
            db,
            session_id=session_id,
            user_id=user_id,
            payload={
                **start_payload,
                "reason": "empty_summary",
                "usage": failed_usage,
                "usage_reported": bool(failed_usage),
            },
            run_id=run_id,
        )
        raise CompactionError(
            "上下文压缩没有产出有效摘要，原上下文保持不变。",
            code="compaction_failed",
            details={"reason": "empty_summary"},
        )

    working_state = compact_mod.extract_working_state(transcript)

    # ── 摘要调用完成后、落库之前复核：空闲 / fence / generation / 快照未变 ──
    try:
        if require_idle:
            await _assert_thread_idle(
                db,
                user_id=user_id,
                novel_id=resolved_novel,
                thread_key=resolved_thread,
            )
        await _assert_fence_generation(
            db,
            user_id=user_id,
            novel_id=resolved_novel,
            generation=generation,
        )
        refresh_compactions = await _load_all_compactions(db, session_id)
        refresh_prior = _latest_valid(refresh_compactions)
        refresh_prior_id = (
            str(_get(refresh_prior, "id", "") or "")
            if refresh_prior is not None
            else None
        )
        refresh_prior_covered = (
            _int_or(_get(refresh_prior, "covered_through_seq", 0))
            if refresh_prior is not None
            else 0
        )
        refresh_messages = await _load_all_messages(db, session_id)
        refresh_latest_seq = max((_seq_of(m) for m in refresh_messages), default=0)
        if (
            refresh_prior_id != prior_id
            or refresh_prior_covered != prior_covered
            or len(refresh_compactions) != prior_count
            or refresh_latest_seq != latest_seq_at_prepare
        ):
            raise CompactionRejectedError(
                "上下文在压缩期间发生了变化，请稍后重试。",
                code="compaction_conflict",
                details={
                    "expected_covered_through_seq": prior_covered,
                    "current_covered_through_seq": refresh_prior_covered,
                    "expected_latest_seq": latest_seq_at_prepare,
                    "current_latest_seq": refresh_latest_seq,
                },
            )
    except CompactionError as exc:
        await _emit_failed_event(
            db,
            session_id=session_id,
            user_id=user_id,
            payload={
                **start_payload,
                "reason": exc.code,
                "error_type": type(exc).__name__,
            },
            run_id=run_id,
        )
        raise

    row = AgentCompaction(
        id=compaction_id,
        session_id=session_id,
        covered_through_seq=boundary,
        summary_text=summary,
        working_state=working_state or None,
        model=resolved_model or None,
        created_at=now_ts,
    )
    db.add(row)
    await db.flush()

    recorded_usage = _recorded_usage(usage_dict)
    usage_reported = bool(recorded_usage)
    usage_json: dict[str, Any] = {
        "operation": _SUMMARY_OPERATION,
        "source": trigger,
        "command_id": command_id,
        "compaction_id": compaction_id,
        "usage_reported": usage_reported,
    }
    if recorded_usage:
        usage_json.update(recorded_usage)

    request_row: AgentRequest = await repo.create_request(
        db,
        session_id=session_id,
        run_id=run_id,
        attempt_id=attempt_id,
        provider=provider,
        model=resolved_model,
        context_window=(
            prompt_ctx["resolution"].window
            if prompt_ctx is not None and prompt_ctx.get("resolution") is not None
            else None
        ),
        max_output=compact_mod.SUMMARY_MAX_TOKENS,
        thinking_json={"mode": "summarizer"},
        tool_manifest_hash=None,
        system_prompt_hash=hashlib.sha256(
            compact_mod.summarizer_messages(
                transcript, prior_summary=prior_summary
            )[0]["content"].encode("utf-8")
        ).hexdigest(),
        prompt_pack_version=compact_mod.COMPACT_PROMPT,
        persona_hash=None,
        usage_json=usage_json,
        user_id=user_id,
    )
    effective_tracker = usage_tracker
    if effective_tracker is None:
        # 自动压缩若运行在已绑定 run 预算的任务里，AI client 的
        # assistant_compact operation 会被 LOOP_REPORTED_OPERATIONS 跳过，
        # 这里从同一个 ContextVar sink 取 tracker 补记一次（manual 无 sink）。
        from assistant.agent_budget_service import current_run_usage_sink

        effective_tracker = current_run_usage_sink()
    usage_tracker_for_compaction(
        effective_tracker,
        recorded_usage=recorded_usage,
        model=resolved_model,
    )

    after_capacity: dict[str, Any] | None = None
    if prompt_ctx is not None:
        try:
            after_capacity = _capacity_from_parts(
                messages=messages,
                compactions=[*compactions, row],
                prompt_ctx=prompt_ctx,
            )
        except Exception:  # noqa: BLE001
            logger.warning("compaction after-capacity failed", exc_info=True)

    await _emit_event(
        db,
        session_id,
        user_id=user_id,
        event_type=EVENT_COMPACTION_SUMMARY,
        payload={
            "compaction_id": compaction_id,
            "trigger": trigger,
            "command_id": command_id,
            "model": resolved_model or None,
            "previous_covered_through_seq": prior_covered,
            "covered_through_seq": boundary,
            "message_count": len(span_rows),
            "summary_chars": len(summary),
            "working_state_chars": len(working_state or ""),
            "usage": recorded_usage,
            "usage_reported": usage_reported,
            "request_id": request_row.id,
        },
        run_id=run_id,
    )
    await _emit_event(
        db,
        session_id,
        user_id=user_id,
        event_type=EVENT_COMPACTION_END,
        payload={
            "compaction_id": compaction_id,
            "trigger": trigger,
            "command_id": command_id,
            "model": resolved_model or None,
            "covered_through_seq": boundary,
            "status": "completed",
            "estimated_tokens_before": (
                before_capacity.get("estimated_tokens")
                if isinstance(before_capacity, Mapping)
                else None
            ),
            "estimated_tokens_after": (
                after_capacity.get("estimated_tokens")
                if isinstance(after_capacity, Mapping)
                else None
            ),
        },
        run_id=run_id,
    )

    return CompactionResult(
        outcome="compacted",
        applied=True,
        session_id=session_id,
        compaction_id=compaction_id,
        covered_through_seq=boundary,
        previous_covered_through_seq=prior_covered,
        model=resolved_model or None,
        before=before_capacity,
        after=after_capacity,
        usage=recorded_usage,
        usage_reported=usage_reported,
        request_id=request_row.id,
        command_id=command_id,
    )


def usage_tracker_for_compaction(
    tracker: Any | None,
    *,
    recorded_usage: Mapping[str, Any],
    model: str,
) -> None:
    """把本次摘要调用计入调用方提供的 run 用量计量器（manual 无 tracker 为 no-op）。

    AI client 的 ``assistant_compact`` operation 在 ``note_model_usage`` 里被跳过
    （旧 AgentLoop 通过 on_usage 显式上报），所以这里由调用方持有 tracker 时
    显式记一次，保证「工具内部/摘要调用」都进入同一 run 预算，不重复计。
    """
    if tracker is None or not recorded_usage:
        return
    tokens_in = _int_or(recorded_usage.get("tokens_in", 0))
    tokens_out = _int_or(recorded_usage.get("tokens_out", 0))
    if not (tokens_in or tokens_out):
        return
    recorder = getattr(tracker, "record_model_usage", None)
    if callable(recorder):
        recorder(
            tokens_in,
            tokens_out,
            cost=recorded_usage.get("cost"),
            operation=_SUMMARY_OPERATION,
            model=model,
        )
    else:
        recorder = getattr(tracker, "record", None)
        if callable(recorder):
            recorder(
                tokens_in,
                tokens_out,
                cost=recorded_usage.get("cost"),
            )


__all__ = [
    "COMPACTION_EVENT_TYPES",
    "EVENT_COMPACTION_END",
    "EVENT_COMPACTION_FAILED",
    "EVENT_COMPACTION_PRUNE",
    "EVENT_COMPACTION_START",
    "EVENT_COMPACTION_SUMMARY",
    "PRUNE_MIN_CHARS",
    "TRIGGER_AUTO_PRESSURE",
    "TRIGGER_CONTEXT_OVERFLOW",
    "TRIGGER_MANUAL",
    "CompactionError",
    "CompactionRejectedError",
    "CompactionResult",
    "PruneResult",
    "build_summary_transcript",
    "compact_session",
    "get_compaction_coverage",
    "get_latest_compaction",
    "is_compaction_valid",
    "list_compactions",
    "prune_tool_results",
    "serialize_compaction",
]
