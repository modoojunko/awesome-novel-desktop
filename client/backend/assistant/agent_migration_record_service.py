"""c-agent-runtime-sqlite 3.2a —— ``agent_migration_records`` 永久迁移记录。

职责边界（**不**做 3.2 入口集成、3.3 db-generation 排除、3.5/3.6 备份与清理
编排、HTTP 路由、导入本身）：

- 每次迁移尝试写入**一行** ``agent_migration_records``，不覆盖旧记录；状态限定
  ``in_progress / succeeded / no_legacy_data / partial_failed / failed /
  pending_books``。
- 记录只由显式迁移流程/后端调用写入；本模块**不是**迁移触发入口，不调用
  importer、不自动重试、不自动补迁。``start_attempt`` / ``record_attempt``
  只写记录。
- 计数是**本次真实新增**（不是源总数/已存在/跳过数）：来自
  :class:`LegacyAssistantImportReport` 的 ``conversation_count`` /
  ``decision_count`` / ``memory_count`` / ``profile_count``。
  ``unfinished_count`` 与 ``unfinished_json`` 的口径与 importer 报告一致：
  ``unfinished_items = unfinished + pending``；待补迁也算“本次未完成”。
  每条未完成项至少保留 ``kind`` / ``source_id`` / ``reason``，并额外带
  ``category`` = ``unfinished`` 或 ``pending``，供上层区分“部分失败”与
  “待补迁”（:func:`pending_count`）。``error_message`` 是报告的错误摘要。
  ``report.errors`` 只进 ``error_message``（不重复塞进 unfinished_json），
  与 importer 报告的 ``unfinished_count`` / ``unfinished_json`` 口径一致。
- 状态必须与数据自洽，不伪造成功：
  ``succeeded`` 不得带未完成项/错误；``no_legacy_data`` 必须零计数且无未完成/
  错误；``failed`` 必须有可读 ``error_message``；``partial_failed`` 必须至少
  有未完成项或错误；``pending_books`` 必须至少有一条 pending 未完成项。
  这些在 :class:`AttemptOutcome` 构造时校验，非法结果不会被写入。
- 未迁移不写记录：:func:`read_migration_history` 在没有记录时返回派生状态
  ``not_migrated``（:data:`STATE_NOT_MIGRATED`，不是数据库状态，不落库）。
- 读取只按账号归属：最新一条 / 历次记录 / 指定 attempt_seq / 重试链原点。
  不读“本版不再提醒”“完成已阅”等提醒偏好；这些标志不抑制/不隐藏/不清除
  记录。记录是账号级：删书不清（账号清理矩阵按 ``user_id`` 清理
  ``agent_migration_records``，现有 ``agent_account_service`` 已覆盖）；不随
  完整备份/单书交付导出（3.5/3.6 的序列化边界，本模块不提供导出）。
- 幂等：同一 attempt 的重复终态落定返回原行且不改 ``finished_at``；对同一
  已落定记录提交**不同**结果抛 :class:`MigrationRecordConflictError`，绝不
  覆盖旧记录。传稳定 ``record_id`` 的 ``start_attempt`` / ``record_attempt``
  重放返回同一行（可作调用方幂等键）；不传则每次调用就是一次**新尝试**
  （例如用户重试 ×2 产生两条新记录，旧记录保留）。
- 重试关联只写 ``retry_of_record_id``（必须指向同账号既有记录），记录层不
  代做导入；重试不重复导入已成功项依赖 importer 的按来源 id 去重。
- 事务风格与 repository 一致：所有函数只 ``flush``，**不** ``commit``；调用方
  用同一 ``AsyncSession`` 提交。``attempt_seq`` 用单条
  ``INSERT ... SELECT COALESCE(MAX(attempt_seq), 0) + 1`` 分配（SQLite 写锁语义
  下并发安全），唯一约束冲突在 SAVEPOINT 内重试。
- 终态落定用 ``UPDATE ... WHERE status='in_progress'`` 的 CAS：并发落定只有
  一个赢家；失败方回读后若结果一致则幂等返回，不一致抛冲突。
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import func, insert, literal, null, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from assistant.agent_repository import AgentRepositoryError
from models.agent_runtime import AgentMigrationRecord

if TYPE_CHECKING:
    from assistant.agent_importer import LegacyAssistantImportReport

# ── 状态常量（与 models.agent_runtime 的 CHECK 约束一致）──────────────

STATUS_IN_PROGRESS = "in_progress"
STATUS_SUCCEEDED = "succeeded"
STATUS_NO_LEGACY_DATA = "no_legacy_data"
STATUS_PARTIAL_FAILED = "partial_failed"
STATUS_FAILED = "failed"
STATUS_PENDING_BOOKS = "pending_books"

STATUSES = (
    STATUS_IN_PROGRESS,
    STATUS_SUCCEEDED,
    STATUS_NO_LEGACY_DATA,
    STATUS_PARTIAL_FAILED,
    STATUS_FAILED,
    STATUS_PENDING_BOOKS,
)
TERMINAL_STATUSES = tuple(s for s in STATUSES if s != STATUS_IN_PROGRESS)
#: 可被用户“重试”的终态（不强制 retry_of_record_id 只能是这些，仅是业务提示）。
RETRYABLE_STATUSES = (
    STATUS_FAILED,
    STATUS_PARTIAL_FAILED,
    STATUS_PENDING_BOOKS,
)

#: 没有记录时由读取接口**推导**的未迁移状态；不是允许写入的持久状态。
STATE_NOT_MIGRATED = "not_migrated"

#: 未完成项分类（写进 unfinished_json 每项的 ``category`` 字段）。
CATEGORY_UNFINISHED = "unfinished"
CATEGORY_PENDING = "pending"
UNFINISHED_CATEGORIES = (CATEGORY_UNFINISHED, CATEGORY_PENDING)

_SEQ_RETRIES = 5

#: 落定/幂等比较时忽略的列（时间不是结果内容）。
_RESULT_FIELDS = (
    "status",
    "conversation_count",
    "memory_count",
    "decision_count",
    "profile_count",
    "unfinished_count",
    "unfinished_json",
    "error_message",
    "source_retained",
)


# ── 异常 ────────────────────────────────────────────────────────────


class MigrationRecordError(AgentRepositoryError):
    """迁移记录服务基础异常。"""


class MigrationRecordNotFoundError(MigrationRecordError):
    """记录不存在，或存在但不属于给定账号（对调用方一视同仁）。"""


class MigrationRecordConflictError(MigrationRecordError):
    """记录已落定且与本次结果不同：不能覆盖旧记录。"""


class MigrationRecordStatusError(MigrationRecordError):
    """状态非法 / 不满足该状态的数据自洽条件。"""


class MigrationRecordSequenceError(MigrationRecordError):
    """attempt_seq 并发冲突重试耗尽。"""


class MigrationRecordFormatError(MigrationRecordError):
    """持久化的 unfinished_json 损坏或重试链损坏。"""


# ── 小工具 ──────────────────────────────────────────────────────────


def _utcnow() -> datetime:
    """naive UTC（与 SQLite 全仓存储口径一致）。"""
    return datetime.now(UTC).replace(tzinfo=None)


def _new_id() -> str:
    return str(uuid.uuid4())


def _to_naive_utc(value: datetime | None, *, name: str) -> datetime | None:
    if value is None:
        return None
    if not isinstance(value, datetime):
        raise MigrationRecordError(f"{name} 必须是 datetime")
    if value.tzinfo is not None:
        return value.astimezone(UTC).replace(tzinfo=None)
    return value


def _validate_user_id(user_id: str) -> None:
    if not isinstance(user_id, str) or not user_id.strip():
        raise MigrationRecordError("user_id 不能为空")


def _validate_record_id(record_id: str) -> None:
    if not isinstance(record_id, str) or not record_id.strip():
        raise MigrationRecordError("record_id 不能为空")


def _validate_status(status: str) -> None:
    if status not in STATUSES:
        raise MigrationRecordStatusError(f"非法的迁移记录状态: {status!r}")


def _count(name: str, value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise MigrationRecordError(f"{name} 必须是非负整数")
    if value < 0:
        raise MigrationRecordError(f"{name} 不能为负")
    return value


def _optional_text(name: str, value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise MigrationRecordError(f"{name} 必须是字符串")
    stripped = value.strip()
    return stripped or None


def _category_of(item: Mapping[str, Any]) -> str:
    category = item.get("category")
    if category is None:
        return CATEGORY_UNFINISHED
    return str(category)


def _normalize_unfinished_items(
    items: Iterable[Mapping[str, Any] | Any],
) -> tuple[dict[str, Any], ...]:
    """校验并规范化未完成项：至少 kind/source_id/reason + category。"""
    out: list[dict[str, Any]] = []
    for index, raw in enumerate(items):
        if isinstance(raw, Mapping):
            data = dict(raw)
        else:
            as_dict = getattr(raw, "as_dict", None)
            if not callable(as_dict):
                raise MigrationRecordError(
                    f"unfinished_items[{index}] 必须是 dict 或带 as_dict() 的项"
                )
            data = dict(as_dict())
        for key in ("kind", "source_id", "reason"):
            if key not in data:
                raise MigrationRecordError(f"unfinished_items[{index}] 缺少 {key}")
            if not isinstance(data[key], str):
                raise MigrationRecordError(
                    f"unfinished_items[{index}].{key} 必须是字符串"
                )
        if not data["kind"].strip() or not data["reason"].strip():
            raise MigrationRecordError(
                f"unfinished_items[{index}] 的 kind/reason 不能为空"
            )
        category = _category_of(data)
        if category not in UNFINISHED_CATEGORIES:
            raise MigrationRecordError(
                f"unfinished_items[{index}].category 非法: {category!r}"
            )
        data["category"] = category
        try:
            # 独立副本；同时保证 unfinished_json 可稳定序列化。
            data = json.loads(json.dumps(data, ensure_ascii=False))
        except (TypeError, ValueError) as exc:
            raise MigrationRecordError(
                f"unfinished_items[{index}] 无法序列化为 JSON"
            ) from exc
        out.append(data)
    return tuple(out)


def _serialize_unfinished(items: tuple[dict[str, Any], ...]) -> str:
    return json.dumps(
        list(items),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def parse_unfinished_json(raw: str | None) -> list[dict[str, Any]]:
    """解析记录上的 ``unfinished_json``；损坏时抛 :class:`MigrationRecordFormatError`。"""
    if raw is None or raw == "":
        return []
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise MigrationRecordFormatError("unfinished_json 不是合法 JSON") from exc
    if not isinstance(parsed, list):
        raise MigrationRecordFormatError("unfinished_json 必须是 JSON 数组")
    items: list[dict[str, Any]] = []
    for index, item in enumerate(parsed):
        if not isinstance(item, dict):
            raise MigrationRecordFormatError(f"unfinished_json[{index}] 必须是对象")
        items.append(item)
    return items


def count_pending_items(items: Iterable[Mapping[str, Any]]) -> int:
    """未完成项中 ``category == 'pending'`` 的数量（待补迁口径）。"""
    return sum(1 for item in items if _category_of(item) == CATEGORY_PENDING)


def unfinished_items_of(record: AgentMigrationRecord) -> list[dict[str, Any]]:
    return parse_unfinished_json(record.unfinished_json)


def pending_count(record: AgentMigrationRecord) -> int:
    return count_pending_items(unfinished_items_of(record))


# ── 一次迁移尝试的结果（写入终态前校验过的不可变值对象）────────────


@dataclass(frozen=True)
class AttemptOutcome:
    """一次迁移尝试的终态结果。构造即校验（不合法不会落库）。"""

    status: str
    conversation_count: int = 0
    memory_count: int = 0
    decision_count: int = 0
    profile_count: int = 0
    unfinished_items: tuple[dict[str, Any], ...] = ()
    error_message: str | None = None
    legacy_version: str | None = None
    target_version: str | None = None
    source_retained: bool = False

    def __post_init__(self) -> None:
        _validate_status(self.status)
        if self.status not in TERMINAL_STATUSES:
            raise MigrationRecordStatusError(
                f"终态结果不能是 {self.status!r}；进行中请用 start_attempt"
            )
        for name in (
            "conversation_count",
            "memory_count",
            "decision_count",
            "profile_count",
        ):
            _count(name, getattr(self, name))
        object.__setattr__(
            self, "unfinished_items", _normalize_unfinished_items(self.unfinished_items)
        )
        object.__setattr__(
            self, "error_message", _optional_text("error_message", self.error_message)
        )
        object.__setattr__(
            self,
            "legacy_version",
            _optional_text("legacy_version", self.legacy_version),
        )
        object.__setattr__(
            self,
            "target_version",
            _optional_text("target_version", self.target_version),
        )
        if not isinstance(self.source_retained, bool):
            raise MigrationRecordError("source_retained 必须是 bool")

        count = len(self.unfinished_items)
        has_error = self.error_message is not None
        counts = (
            self.conversation_count,
            self.memory_count,
            self.decision_count,
            self.profile_count,
        )
        if self.status == STATUS_SUCCEEDED:
            if count or has_error:
                raise MigrationRecordStatusError(
                    "succeeded 不得带未完成项或 error_message（不能伪造成功）"
                )
        elif self.status == STATUS_NO_LEGACY_DATA:
            if any(counts) or count or has_error:
                raise MigrationRecordStatusError(
                    "no_legacy_data 必须零计数且无未完成项/错误"
                )
        elif self.status == STATUS_FAILED:
            if not has_error:
                raise MigrationRecordStatusError("failed 需要可读的 error_message")
        elif self.status == STATUS_PARTIAL_FAILED:
            if not count and not has_error:
                raise MigrationRecordStatusError(
                    "partial_failed 需要至少一条未完成项或可读错误"
                )
        elif self.status == STATUS_PENDING_BOOKS and self.pending_count == 0:
            raise MigrationRecordStatusError(
                "pending_books 需要至少一条 category=pending 的未完成项"
            )

    @property
    def unfinished_count(self) -> int:
        # 口径与 importer 的 report.unfinished_count 一致：unfinished + pending。
        return len(self.unfinished_items)

    @property
    def pending_count(self) -> int:
        return count_pending_items(self.unfinished_items)

    @property
    def unfinished_json(self) -> str:
        return _serialize_unfinished(self.unfinished_items)


def _issue_to_dict(issue: Any) -> dict[str, Any]:
    if isinstance(issue, Mapping):
        return dict(issue)
    as_dict = getattr(issue, "as_dict", None)
    if callable(as_dict):
        return dict(as_dict())
    return {
        "kind": getattr(issue, "kind", ""),
        "source_id": getattr(issue, "source_id", ""),
        "reason": getattr(issue, "reason", ""),
    }


def infer_status_from_report(report: LegacyAssistantImportReport) -> str:
    """按 importer 的 ``outcome_hint`` 口径推导迁移记录终态。

    - 有错误且没有源数据 / 没有导入任何新增 -> ``failed``
    - 没有旧数据 -> ``no_legacy_data``
    - 有未完成项或错误 -> ``partial_failed``
    - 只有 pending -> ``pending_books``
    - 其余 -> ``succeeded``
    """
    if report.errors and not any(report.source_counts.values()):
        return STATUS_FAILED
    if not report.has_legacy_data:
        return STATUS_NO_LEGACY_DATA
    if report.errors and not any(report.imported.values()):
        return STATUS_FAILED
    if report.unfinished or report.errors:
        return STATUS_PARTIAL_FAILED
    if report.pending:
        return STATUS_PENDING_BOOKS
    return STATUS_SUCCEEDED


def outcome_from_report(
    report: LegacyAssistantImportReport,
    *,
    status: str | None = None,
    source_retained: bool | None = None,
    error_message: str | None = None,
) -> AttemptOutcome:
    """把 importer 报告映射为一条迁移记录结果（**只映射，不导入**）。

    - ``conversation_count`` = report.conversation_count（新增 sessions）
    - ``decision_count`` = report.decision_count（新增 decisions）
    - ``memory_count`` / ``profile_count`` 取 report 字段（当前 importer 为 0）
    - ``unfinished_count`` / ``unfinished_json`` = report.unfinished + report.pending
      （每项附 category，pending 保留为独立分类）；与 report.unfinished_count 一致
    - ``error_message`` = report.error_message（或用传入的覆盖）
    - 状态默认 :func:`infer_status_from_report`（与 report.outcome_hint 一致）
    - ``legacy_version`` / ``target_version`` / ``source_retained`` 取 report 字段，
      ``source_retained`` 可由调用方在确认旧源是否仍保留后覆盖。
    """
    chosen = status or infer_status_from_report(report)
    items: list[dict[str, Any]] = []
    for issue in list(report.unfinished):
        data = _issue_to_dict(issue)
        data["category"] = CATEGORY_UNFINISHED
        items.append(data)
    for issue in list(report.pending):
        data = _issue_to_dict(issue)
        data["category"] = CATEGORY_PENDING
        items.append(data)
    if error_message is None:
        error_message = report.error_message
    return AttemptOutcome(
        status=chosen,
        conversation_count=int(getattr(report, "conversation_count", 0) or 0),
        memory_count=int(getattr(report, "memory_count", 0) or 0),
        decision_count=int(getattr(report, "decision_count", 0) or 0),
        profile_count=int(getattr(report, "profile_count", 0) or 0),
        unfinished_items=tuple(items),
        error_message=error_message,
        legacy_version=report.legacy_version,
        target_version=report.target_version,
        source_retained=(
            report.source_retained if source_retained is None else source_retained
        ),
    )


# ── 读取（只按账号归属；不读提醒/已阅偏好）─────────────────────────


def _record_select(user_id: str, *conditions: Any) -> Any:
    return (
        select(AgentMigrationRecord)
        .where(AgentMigrationRecord.user_id == user_id, *conditions)
        .execution_options(populate_existing=True)
    )


async def get_record(
    db: AsyncSession, *, user_id: str, record_id: str
) -> AgentMigrationRecord | None:
    """按 id 读取；不存在或属于其它账号都返回 None（不泄露归属）。"""
    _validate_user_id(user_id)
    if not isinstance(record_id, str) or not record_id:
        return None
    return await db.scalar(
        _record_select(user_id, AgentMigrationRecord.id == record_id)
    )


async def get_attempt(
    db: AsyncSession, *, user_id: str, attempt_seq: int
) -> AgentMigrationRecord | None:
    """按账号内序号读取一次历史尝试。"""
    _validate_user_id(user_id)
    return await db.scalar(
        _record_select(user_id, AgentMigrationRecord.attempt_seq == attempt_seq)
    )


async def get_latest_record(
    db: AsyncSession, *, user_id: str
) -> AgentMigrationRecord | None:
    _validate_user_id(user_id)
    stmt = (
        _record_select(user_id)
        .order_by(
            AgentMigrationRecord.attempt_seq.desc(),
            AgentMigrationRecord.id.desc(),
        )
        .limit(1)
    )
    return await db.scalar(stmt)


async def list_records(
    db: AsyncSession,
    *,
    user_id: str,
    limit: int | None = None,
    offset: int = 0,
    newest_first: bool = True,
    status: str | None = None,
) -> list[AgentMigrationRecord]:
    """历次迁移记录（默认最新在前）；可按状态过滤。"""
    _validate_user_id(user_id)
    if status is not None:
        _validate_status(status)
    if limit is not None and (isinstance(limit, bool) or not isinstance(limit, int)):
        raise MigrationRecordError("limit 必须是整数或 None")
    if limit is not None and limit < 0:
        raise MigrationRecordError("limit 不能为负")
    if offset < 0:
        raise MigrationRecordError("offset 不能为负")
    stmt = _record_select(user_id)
    if status is not None:
        stmt = stmt.where(AgentMigrationRecord.status == status)
    if newest_first:
        stmt = stmt.order_by(
            AgentMigrationRecord.attempt_seq.desc(),
            AgentMigrationRecord.id.desc(),
        )
    else:
        stmt = stmt.order_by(
            AgentMigrationRecord.attempt_seq.asc(),
            AgentMigrationRecord.id.asc(),
        )
    if limit is not None:
        stmt = stmt.limit(limit)
    if offset:
        stmt = stmt.offset(offset)
    return list((await db.scalars(stmt)).all())


async def count_records(
    db: AsyncSession, *, user_id: str, status: str | None = None
) -> int:
    _validate_user_id(user_id)
    stmt = (
        select(func.count())
        .select_from(AgentMigrationRecord)
        .where(AgentMigrationRecord.user_id == user_id)
    )
    if status is not None:
        _validate_status(status)
        stmt = stmt.where(AgentMigrationRecord.status == status)
    return int(await db.scalar(stmt) or 0)


async def get_retry_chain(
    db: AsyncSession, *, user_id: str, record_id: str
) -> list[AgentMigrationRecord]:
    """返回从 origin（最早）到 ``record_id`` 的重试链（按 retry_of_record_id）。"""
    anchor = await get_record(db, user_id=user_id, record_id=record_id)
    if anchor is None:
        raise MigrationRecordNotFoundError(f"迁移记录不存在: {record_id}")
    chain = [anchor]
    seen = {anchor.id}
    current = anchor
    while current.retry_of_record_id:
        parent_id = current.retry_of_record_id
        if parent_id in seen:
            raise MigrationRecordFormatError("迁移记录重试链存在环")
        parent = await get_record(db, user_id=user_id, record_id=parent_id)
        if parent is None:
            raise MigrationRecordFormatError(f"迁移记录重试链断链: {parent_id}")
        if parent.user_id != user_id:
            raise MigrationRecordFormatError("迁移记录重试链跨账号")
        seen.add(parent.id)
        chain.append(parent)
        current = parent
    chain.reverse()
    return chain


async def get_retry_origin(
    db: AsyncSession, *, user_id: str, record_id: str
) -> AgentMigrationRecord:
    """重试链原点（最早那条 attempt）。"""
    return (await get_retry_chain(db, user_id=user_id, record_id=record_id))[0]


# ── 读视图（JSON-ready）─────────────────────────────────────────────


def record_to_dict(
    record: AgentMigrationRecord, *, include_unfinished: bool = True
) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": record.id,
        "user_id": record.user_id,
        "attempt_seq": record.attempt_seq,
        "started_at": (
            record.started_at.isoformat() if record.started_at is not None else None
        ),
        "finished_at": (
            record.finished_at.isoformat() if record.finished_at is not None else None
        ),
        "status": record.status,
        "conversation_count": record.conversation_count,
        "memory_count": record.memory_count,
        "decision_count": record.decision_count,
        "profile_count": record.profile_count,
        "unfinished_count": record.unfinished_count,
        "error_message": record.error_message,
        "retry_of_record_id": record.retry_of_record_id,
        "legacy_version": record.legacy_version,
        "target_version": record.target_version,
        "source_retained": bool(record.source_retained),
    }
    if include_unfinished:
        items = parse_unfinished_json(record.unfinished_json)
        data["unfinished"] = items
        data["pending_count"] = count_pending_items(items)
    return data


@dataclass(frozen=True)
class MigrationSummary:
    """按账号的永久迁移记录读模型；``state=not_migrated`` 由无记录推导。"""

    user_id: str
    state: str
    latest: AgentMigrationRecord | None
    records: tuple[AgentMigrationRecord, ...]
    total: int

    @property
    def has_records(self) -> bool:
        return self.latest is not None


async def read_migration_history(
    db: AsyncSession, *, user_id: str, limit: int | None = None
) -> MigrationSummary:
    """读最新结果 + 历次记录（最新在前）；没有记录时 state=not_migrated。

    只查本账号的记录，不读也不受“本版不再提醒”“完成已阅”等偏好影响；
    读取不会写任何行。
    """
    _validate_user_id(user_id)
    records = await list_records(db, user_id=user_id, limit=limit)
    total = await count_records(db, user_id=user_id)
    # 即使调用方只要展示最近 N 条（或 limit=0），state/latest 也不能误判为未迁移。
    latest = await get_latest_record(db, user_id=user_id)
    return MigrationSummary(
        user_id=user_id,
        state=latest.status if latest is not None else STATE_NOT_MIGRATED,
        latest=latest,
        records=tuple(records),
        total=total,
    )


def summary_to_dict(summary: MigrationSummary) -> dict[str, Any]:
    return {
        "user_id": summary.user_id,
        "state": summary.state,
        "has_records": summary.has_records,
        "total": summary.total,
        "latest": (
            record_to_dict(summary.latest) if summary.latest is not None else None
        ),
        "records": [record_to_dict(row) for row in summary.records],
    }


# ── 写入 ────────────────────────────────────────────────────────────


def _outcome_columns(
    outcome: AttemptOutcome | None,
) -> dict[str, Any]:
    if outcome is None:
        return {
            "conversation_count": 0,
            "memory_count": 0,
            "decision_count": 0,
            "profile_count": 0,
            "unfinished_count": 0,
            "unfinished_json": "[]",
            "error_message": None,
            "source_retained": False,
        }
    return {
        "conversation_count": outcome.conversation_count,
        "memory_count": outcome.memory_count,
        "decision_count": outcome.decision_count,
        "profile_count": outcome.profile_count,
        "unfinished_count": outcome.unfinished_count,
        "unfinished_json": outcome.unfinished_json,
        "error_message": outcome.error_message,
        "source_retained": outcome.source_retained,
    }


def _lit(value: Any) -> Any:
    return null() if value is None else literal(value)


async def _load_record(
    db: AsyncSession, *, user_id: str, record_id: str
) -> AgentMigrationRecord | None:
    return await db.scalar(
        _record_select(user_id, AgentMigrationRecord.id == record_id)
    )


async def _insert_attempt(
    db: AsyncSession,
    *,
    user_id: str,
    record_id: str,
    retry_of_record_id: str | None,
    status: str,
    started_at: datetime,
    finished_at: datetime | None,
    legacy_version: str | None,
    target_version: str | None,
    outcome: AttemptOutcome | None,
) -> AgentMigrationRecord:
    """单条 INSERT..SELECT 原子分配 attempt_seq 并写入；冲突时重试。"""
    columns = [
        "id",
        "user_id",
        "attempt_seq",
        "started_at",
        "finished_at",
        "status",
        "conversation_count",
        "memory_count",
        "decision_count",
        "profile_count",
        "unfinished_count",
        "unfinished_json",
        "error_message",
        "retry_of_record_id",
        "legacy_version",
        "target_version",
        "source_retained",
    ]
    values = _outcome_columns(outcome)
    last_error: IntegrityError | None = None
    for _ in range(_SEQ_RETRIES):
        seq_expr = (
            select(func.coalesce(func.max(AgentMigrationRecord.attempt_seq), 0) + 1)
            .where(AgentMigrationRecord.user_id == user_id)
            .scalar_subquery()
        )
        select_stmt = select(
            _lit(record_id),
            _lit(user_id),
            seq_expr,
            _lit(started_at),
            _lit(finished_at),
            _lit(status),
            _lit(values["conversation_count"]),
            _lit(values["memory_count"]),
            _lit(values["decision_count"]),
            _lit(values["profile_count"]),
            _lit(values["unfinished_count"]),
            _lit(values["unfinished_json"]),
            _lit(values["error_message"]),
            _lit(retry_of_record_id),
            _lit(legacy_version),
            _lit(target_version),
            _lit(values["source_retained"]),
        )
        try:
            async with db.begin_nested():
                result = await db.execute(
                    insert(AgentMigrationRecord)
                    .from_select(columns, select_stmt)
                    .returning(AgentMigrationRecord)
                )
        except IntegrityError as exc:
            last_error = exc
            if record_id is not None:
                existing = await _load_record(db, user_id=user_id, record_id=record_id)
                if existing is not None:
                    return existing
                other = await db.get(AgentMigrationRecord, record_id)
                if other is not None:
                    raise MigrationRecordNotFoundError(
                        f"迁移记录不存在或不属于该账号: {record_id}"
                    ) from exc
            continue
        row = result.scalar_one_or_none()
        if row is None:
            raise MigrationRecordError("迁移记录写入后无法回读")
        return row
    raise MigrationRecordSequenceError(
        "迁移记录 attempt_seq 分配多次冲突"
    ) from last_error


async def _validate_retry_ref(
    db: AsyncSession, *, user_id: str, retry_of_record_id: str | None
) -> str | None:
    if retry_of_record_id is None:
        return None
    _validate_record_id(retry_of_record_id)
    ref = await get_record(db, user_id=user_id, record_id=retry_of_record_id)
    if ref is None:
        raise MigrationRecordNotFoundError(
            f"retry_of_record_id 不存在或不属于该账号: {retry_of_record_id}"
        )
    return retry_of_record_id


async def start_attempt(
    db: AsyncSession,
    *,
    user_id: str,
    retry_of_record_id: str | None = None,
    legacy_version: str | None = None,
    target_version: str | None = None,
    record_id: str | None = None,
    started_at: datetime | None = None,
) -> AgentMigrationRecord:
    """开始一次迁移尝试（status=in_progress）。

    - 不传 ``record_id``：每次调用分配下一个 attempt_seq，写一条新记录。
    - 传 ``record_id``：幂等键；同账号已有该行时返回原行（无论状态），不新写。
    - ``retry_of_record_id`` 必须指向同账号既有记录（失败后重试关联）。
    """
    _validate_user_id(user_id)
    retry = await _validate_retry_ref(
        db, user_id=user_id, retry_of_record_id=retry_of_record_id
    )
    if record_id is not None:
        _validate_record_id(record_id)
        existing = await _load_record(db, user_id=user_id, record_id=record_id)
        if existing is not None:
            return existing
    row_id = record_id or _new_id()
    return await _insert_attempt(
        db,
        user_id=user_id,
        record_id=row_id,
        retry_of_record_id=retry,
        status=STATUS_IN_PROGRESS,
        started_at=_to_naive_utc(started_at, name="started_at") or _utcnow(),
        finished_at=None,
        legacy_version=_optional_text("legacy_version", legacy_version),
        target_version=_optional_text("target_version", target_version),
        outcome=None,
    )


def _assert_outcome_matches(
    record: AgentMigrationRecord, outcome: AttemptOutcome
) -> None:
    diffs: list[str] = []
    if record.status != outcome.status:
        diffs.append("status")
    for name in (
        "conversation_count",
        "memory_count",
        "decision_count",
        "profile_count",
    ):
        if getattr(record, name) != getattr(outcome, name):
            diffs.append(name)
    if record.unfinished_count != outcome.unfinished_count:
        diffs.append("unfinished_count")
    if record.unfinished_json != outcome.unfinished_json:
        diffs.append("unfinished_json")
    if record.error_message != outcome.error_message:
        diffs.append("error_message")
    if bool(record.source_retained) != outcome.source_retained:
        diffs.append("source_retained")
    if (
        outcome.legacy_version is not None
        and record.legacy_version != outcome.legacy_version
    ):
        diffs.append("legacy_version")
    if (
        outcome.target_version is not None
        and record.target_version != outcome.target_version
    ):
        diffs.append("target_version")
    if diffs:
        raise MigrationRecordConflictError(
            "迁移记录已落定，不能覆盖旧记录 "
            f"(attempt_seq={record.attempt_seq}, 差异: {', '.join(diffs)})"
        )


async def finish_attempt(
    db: AsyncSession,
    *,
    record_id: str,
    user_id: str,
    outcome: AttemptOutcome,
    finished_at: datetime | None = None,
) -> AgentMigrationRecord:
    """把 in_progress 记录幂等落定为终态（CAS，不覆盖旧记录）。

    - 已落定为**相同**结果：返回原行，不改 ``finished_at``（幂等）。
    - 已落定为**不同**结果：抛 :class:`MigrationRecordConflictError`。
    - ``outcome.legacy_version`` / ``target_version`` 为 None 时保留启动时的值。
    """
    _validate_user_id(user_id)
    _validate_record_id(record_id)
    if not isinstance(outcome, AttemptOutcome):
        raise MigrationRecordError("outcome 必须是 AttemptOutcome")
    ts = _to_naive_utc(finished_at, name="finished_at") or _utcnow()
    outcome_cols = _outcome_columns(outcome)
    last_row: AgentMigrationRecord | None = None
    for _ in range(_SEQ_RETRIES):
        values: dict[str, Any] = {
            **outcome_cols,
            "status": outcome.status,
            "finished_at": ts,
        }
        if outcome.legacy_version is not None:
            values["legacy_version"] = outcome.legacy_version
        if outcome.target_version is not None:
            values["target_version"] = outcome.target_version
        stmt = (
            update(AgentMigrationRecord)
            .where(
                AgentMigrationRecord.id == record_id,
                AgentMigrationRecord.user_id == user_id,
                AgentMigrationRecord.status == STATUS_IN_PROGRESS,
            )
            .values(**values)
            .execution_options(synchronize_session=False)
        )
        result = await db.execute(stmt)
        if (result.rowcount or 0) == 1:
            row = await _load_record(db, user_id=user_id, record_id=record_id)
            if row is None:
                raise MigrationRecordError("迁移记录落定后无法回读")
            return row
        last_row = await _load_record(db, user_id=user_id, record_id=record_id)
        if last_row is None:
            raise MigrationRecordNotFoundError(
                f"迁移记录不存在或不属于该账号: {record_id}"
            )
        if last_row.status != STATUS_IN_PROGRESS:
            _assert_outcome_matches(last_row, outcome)
            return last_row
    raise MigrationRecordConflictError("迁移记录状态并发更新失败，请重试") from None


async def complete_attempt_from_report(
    db: AsyncSession,
    *,
    record_id: str,
    user_id: str,
    report: LegacyAssistantImportReport,
    status: str | None = None,
    source_retained: bool | None = None,
    error_message: str | None = None,
    finished_at: datetime | None = None,
) -> AgentMigrationRecord:
    """按 importer 报告落定已开始的记录（只映射计数/未完成项，不导入）。"""
    outcome = outcome_from_report(
        report,
        status=status,
        source_retained=source_retained,
        error_message=error_message,
    )
    return await finish_attempt(
        db,
        record_id=record_id,
        user_id=user_id,
        outcome=outcome,
        finished_at=finished_at,
    )


async def record_attempt(
    db: AsyncSession,
    *,
    user_id: str,
    status: str,
    retry_of_record_id: str | None = None,
    report: LegacyAssistantImportReport | None = None,
    outcome: AttemptOutcome | None = None,
    unfinished_items: Iterable[Mapping[str, Any]] | None = None,
    error_message: str | None = None,
    source_retained: bool | None = None,
    legacy_version: str | None = None,
    target_version: str | None = None,
    record_id: str | None = None,
    started_at: datetime | None = None,
    finished_at: datetime | None = None,
) -> AgentMigrationRecord:
    """写一次尝试记录（终态一次落定；``status='in_progress'`` 等同开始）。

    - 终态可由 :class:`AttemptOutcome`、``report`` 或显式字段构造；三者互斥
      （``outcome`` > ``report`` > 显式字段）。显式字段模式计数为 0。
    - ``report`` / ``outcome`` 里未提供的版本用参数补。
    - 传 ``record_id`` 时幂等：已有同账号记录且结果一致返回原行；若该行还在
      in_progress 则按本次终态落定；不一致抛冲突。
    """
    _validate_user_id(user_id)
    _validate_status(status)
    retry = await _validate_retry_ref(
        db, user_id=user_id, retry_of_record_id=retry_of_record_id
    )
    if record_id is not None:
        _validate_record_id(record_id)
    if status == STATUS_IN_PROGRESS:
        if report is not None or outcome is not None:
            raise MigrationRecordError("in_progress 记录不接受 report/outcome")
        if unfinished_items or error_message is not None:
            raise MigrationRecordError("in_progress 记录不接受未完成项/错误原因")
        if finished_at is not None:
            raise MigrationRecordError("in_progress 记录不能有 finished_at")
        return await start_attempt(
            db,
            user_id=user_id,
            retry_of_record_id=retry,
            legacy_version=legacy_version,
            target_version=target_version,
            record_id=record_id,
            started_at=started_at,
        )

    if outcome is not None:
        if report is not None:
            raise MigrationRecordError("outcome 与 report 只能传一个")
        if unfinished_items is not None or error_message is not None:
            raise MigrationRecordError(
                "传 outcome 时不要再传 unfinished_items/error_message"
            )
        if outcome.status != status:
            raise MigrationRecordStatusError(
                f"status={status} 与 outcome.status={outcome.status} 不一致"
            )
        final = outcome
        if source_retained is not None:
            final = AttemptOutcome(
                status=final.status,
                conversation_count=final.conversation_count,
                memory_count=final.memory_count,
                decision_count=final.decision_count,
                profile_count=final.profile_count,
                unfinished_items=final.unfinished_items,
                error_message=final.error_message,
                legacy_version=final.legacy_version,
                target_version=final.target_version,
                source_retained=bool(source_retained),
            )
    elif report is not None:
        if unfinished_items is not None:
            raise MigrationRecordError("传 report 时不要再传 unfinished_items")
        final = outcome_from_report(
            report,
            status=status,
            source_retained=source_retained,
            error_message=error_message,
        )
    else:
        final = AttemptOutcome(
            status=status,
            unfinished_items=tuple(unfinished_items or ()),
            error_message=error_message,
            source_retained=bool(source_retained),
        )

    if legacy_version is not None:
        final = AttemptOutcome(
            status=final.status,
            conversation_count=final.conversation_count,
            memory_count=final.memory_count,
            decision_count=final.decision_count,
            profile_count=final.profile_count,
            unfinished_items=final.unfinished_items,
            error_message=final.error_message,
            legacy_version=legacy_version,
            target_version=final.target_version,
            source_retained=final.source_retained,
        )
    if target_version is not None:
        final = AttemptOutcome(
            status=final.status,
            conversation_count=final.conversation_count,
            memory_count=final.memory_count,
            decision_count=final.decision_count,
            profile_count=final.profile_count,
            unfinished_items=final.unfinished_items,
            error_message=final.error_message,
            legacy_version=final.legacy_version,
            target_version=target_version,
            source_retained=final.source_retained,
        )

    started = _to_naive_utc(started_at, name="started_at")
    finished = _to_naive_utc(finished_at, name="finished_at")
    row_id = record_id or _new_id()

    if record_id is not None:
        existing = await _load_record(db, user_id=user_id, record_id=record_id)
        if existing is not None:
            if existing.status == STATUS_IN_PROGRESS:
                return await finish_attempt(
                    db,
                    record_id=record_id,
                    user_id=user_id,
                    outcome=final,
                    finished_at=finished,
                )
            _assert_outcome_matches(existing, final)
            return existing

    now = _utcnow()
    row = await _insert_attempt(
        db,
        user_id=user_id,
        record_id=row_id,
        retry_of_record_id=retry,
        status=final.status,
        started_at=started or now,
        finished_at=finished or now,
        legacy_version=final.legacy_version,
        target_version=final.target_version,
        outcome=final,
    )
    if record_id is not None and row.status != final.status:
        # 并发同 record_id 先到者可能是 in_progress；按终态落定或比对。
        if row.status == STATUS_IN_PROGRESS:
            return await finish_attempt(
                db,
                record_id=record_id,
                user_id=user_id,
                outcome=final,
                finished_at=finished,
            )
        _assert_outcome_matches(row, final)
    return row


async def complete_attempt(
    db: AsyncSession,
    *,
    record_id: str,
    user_id: str,
    status: str,
    report: LegacyAssistantImportReport | None = None,
    outcome: AttemptOutcome | None = None,
    unfinished_items: Iterable[Mapping[str, Any]] | None = None,
    error_message: str | None = None,
    source_retained: bool | None = None,
    legacy_version: str | None = None,
    target_version: str | None = None,
    finished_at: datetime | None = None,
) -> AgentMigrationRecord:
    """把已开始（in_progress）的记录幂等落定为任意终态（只写记录，不导入）。

    可按 ``report`` 映射，也可传 :class:`AttemptOutcome`，或用显式字段
    （``status='failed', error_message=...``；``status='no_legacy_data'`` 零计数；
    ``status='pending_books'`` 时用 ``unfinished_items`` 带 pending 项）。
    结果自洽性由 :class:`AttemptOutcome` 校验；重复落定同结果幂等，不同结果
    抛 :class:`MigrationRecordConflictError`。
    """
    _validate_status(status)
    if status == STATUS_IN_PROGRESS:
        raise MigrationRecordStatusError(
            "complete_attempt 只落定终态；进行中请用 start_attempt"
        )
    if outcome is not None:
        if report is not None:
            raise MigrationRecordError("outcome 与 report 只能传一个")
        if unfinished_items is not None or error_message is not None:
            raise MigrationRecordError(
                "传 outcome 时不要再传 unfinished_items/error_message"
            )
        if outcome.status != status:
            raise MigrationRecordStatusError(
                f"status={status} 与 outcome.status={outcome.status} 不一致"
            )
        final = outcome
    elif report is not None:
        if unfinished_items is not None:
            raise MigrationRecordError("传 report 时不要再传 unfinished_items")
        final = outcome_from_report(
            report,
            status=status,
            source_retained=source_retained,
            error_message=error_message,
        )
    else:
        final = AttemptOutcome(
            status=status,
            unfinished_items=tuple(unfinished_items or ()),
            error_message=error_message,
            source_retained=bool(source_retained),
        )
    if source_retained is not None and outcome is not None:
        final = replace(final, source_retained=bool(source_retained))
    if legacy_version is not None:
        final = replace(final, legacy_version=legacy_version)
    if target_version is not None:
        final = replace(final, target_version=target_version)
    return await finish_attempt(
        db,
        record_id=record_id,
        user_id=user_id,
        outcome=final,
        finished_at=finished_at,
    )


async def record_attempt_from_report(
    db: AsyncSession,
    *,
    user_id: str,
    report: LegacyAssistantImportReport,
    status: str | None = None,
    retry_of_record_id: str | None = None,
    source_retained: bool | None = None,
    error_message: str | None = None,
    record_id: str | None = None,
    started_at: datetime | None = None,
    finished_at: datetime | None = None,
) -> AgentMigrationRecord:
    """一步写入一条终态记录（新尝试；给已拿到 report 的调用方用）。"""
    outcome = outcome_from_report(
        report,
        status=status,
        source_retained=source_retained,
        error_message=error_message,
    )
    return await record_attempt(
        db,
        user_id=user_id,
        status=outcome.status,
        retry_of_record_id=retry_of_record_id,
        outcome=outcome,
        record_id=record_id,
        started_at=started_at,
        finished_at=finished_at,
    )


#: 别名：与 complete_attempt_from_report 相同语义（在已有 in_progress 记录上落定）。
finish_attempt_from_report = complete_attempt_from_report
