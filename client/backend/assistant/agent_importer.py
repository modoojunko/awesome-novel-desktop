"""c-agent-runtime-sqlite 3.1 —— 旧助手 JSONL / legacy DB 一次性 importer。

职责边界（只做只读迁移入口，不接 UI / 路由 / 迁移记录 / db-generation 排除）：

- 读取旧 ``DATA_ROOT/sessions/<novel>/*.jsonl``（meta 首行完整读取，不截 2KB）与
  旧 ``DATA_ROOT/decisions/<novel>.jsonl``；读取 legacy DB 的
  ``assistant_sessions`` / ``assistant_messages`` / ``book_decisions``。
- 按 ``user_id`` 归属导入新 ``agent_*`` 表与 ``book_decisions``；JSONL 优先，
  legacy DB 按 id 补缺。session / message 保留来源 id 作为新表主键（稳定、可
  重放），gate / artifact / compaction 使用确定性的 uuid5 派生 id。
- 全部历史 session 保留；线程当前会话按 ``created_at`` / 最新消息时间选择
  （不按文件 mtime）。旧 streaming/running 行收口为 ``interrupted``；不创建
  ``agent_runs`` / ``agent_attempts``，旧 run 引用不作为可执行 run 恢复。
- 旧 compaction 边界丢弃（``covered_through_seq=0``），摘要只作只读历史记录；
  消息全部保留，按消息重建上下文。
- 旧 gate（三种历史形状）→ ``agent_approvals`` 只读历史行（``origin=legacy_import``，
  pending→expired；已决同义映射），并要求 user/novel/thread/session/message
  归属齐全；归属缺失记未完成项，不写孤儿。
- 旧产物卡 → ``agent_artifacts``（旧 adopted → status=adopted + adopted_at；
  其余只读 ``read_only``）；旧 plan → ``plan_snapshot``；旧过程/工具步 →
  ``trace_snapshot``（来自消息 payload，不重建可执行 tool call）。
- 旧 session grants 取最严格档位写 ``agent_book_grants``（任一 confirm_each
  即 confirm_each；allow_all 读取语义映射为 allow_book）。
- 对应书尚未迁入：不写该书的任何新行，只在 ``agent_migration_pending`` 写
  待迁 manifest（含 source/fingerprint/原因/重试次数），源文件/旧库不删除。
  书迁入后再次调用会补迁并把对应 manifest 标记为 resolved。
- 不 commit；所有写入都在调用方事务内（本模块内部用 SAVEPOINT 包裹，失败时
  回滚本次写入后原样抛出）。源快照在结束时校验；若源在导入期间变化，抛
  :class:`LegacySourceChangedError`，调用方回滚并重试/中止。

调用方可直接把 :class:`LegacyAssistantImportReport` 转成 3.2a 的
``agent_migration_records`` 字段：``conversation_count`` / ``decision_count`` /
``memory_count=0`` / ``profile_count=0`` / ``unfinished_count`` /
``unfinished_json`` / ``error_message``。记忆与画像属于其他任务，本模块不写。
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from assistant import agent_repository as repo
from assistant.decision_migration import parse_legacy_disabled_at
from models.agent_runtime import (
    AgentApproval,
    AgentArtifact,
    AgentBookGrant,
    AgentCompaction,
    AgentMessage,
    AgentMigrationPending,
    AgentSession,
)
from models.assistant import BookDecision
from models.project import Novel

# ── 常量 ────────────────────────────────────────────────────────────

ORIGIN_LEGACY = "legacy_import"

ARTIFACT_STATUS_ADOPTED = "adopted"
ARTIFACT_STATUS_READ_ONLY = "read_only"

ARTIFACT_KIND_PLAN = "plan_snapshot"
ARTIFACT_KIND_TRACE = "trace_snapshot"

PENDING_STATE_PENDING = "pending"
PENDING_STATE_RESOLVED = "resolved"

PENDING_REASON_NOVEL_MISSING = "novel_not_migrated"
PENDING_REASON_ATTRIBUTION_INCOMPLETE = "attribution_incomplete"
PENDING_REASON_SESSION_ID_MISSING = "session_id_missing"
PENDING_REASON_META_MISSING = "meta_missing"
PENDING_REASON_USER_MISMATCH = "user_mismatch"
PENDING_REASON_DECISION_SOURCE_INVALID = "invalid_decision_source"
PENDING_REASON_ORPHAN_MESSAGE = "orphan_message_without_session"

SOURCE_TYPE_JSONL_SESSION = "jsonl_session"
SOURCE_TYPE_LEGACY_DB_SESSION = "legacy_db_session"
SOURCE_TYPE_JSONL_DECISIONS = "jsonl_decisions"
SOURCE_TYPE_LEGACY_DB_DECISIONS = "legacy_db_decisions"
SOURCE_TYPE_LEGACY_DB_ORPHAN = "legacy_db_orphan_messages"

SOURCE_MARKER_JSONL = "jsonl"
SOURCE_MARKER_LEGACY_DB = "legacy_db"

#: 旧消息状态里视为「运行中/半截」的值。收口成新表的 interrupted。
_RUNNING_MESSAGE_STATUSES = frozenset(
    {"streaming", "running", "pending", "in_progress", "generating"}
)

#: 收口后空 content 的占位（与旧 session_store 的自愈口径一致，避免空白气泡）。
_INTERRUPTED_CONTENT_FALLBACK = "（这一轮没有完成——上次中途被打断了。）"

_GATE_STATUS_SYNONYMS: dict[str, str] = {
    "approved": "approved",
    "approve": "approved",
    "denied": "denied",
    "deny": "denied",
    "rejected": "denied",
    "reject": "denied",
    "expired": "expired",
    "expire": "expired",
    "cancelled": "cancelled",
    "canceled": "cancelled",
    "cancel": "cancelled",
    "superseded": "superseded",
    "pending": "pending",
    "requested": "pending",
    "waiting": "pending",
    "awaiting": "pending",
}

#: 旧 grants 档位的最严格值口径（assistant-policy）。
_ALLOW_TIERS = frozenset({"allow_book", "allow_all"})

_UUID_NS = uuid.UUID("6b3f6a2e-5d4c-4d1b-9a0e-0b7a2f6c1d11")

_METRIC_KEYS = (
    "threads",
    "sessions",
    "messages",
    "decisions",
    "approvals",
    "artifacts",
    "compactions",
    "book_grants",
)


class LegacySourceChangedError(RuntimeError):
    """源快照在导入期间发生变化——调用方应回滚本事务后重试/中止。"""


# ── 返回结构 ────────────────────────────────────────────────────────


@dataclass
class LegacyImportIssue:
    """一条未完成项 / 待迁 manifest 项 / 错误。"""

    kind: str
    source_id: str
    reason: str
    source_type: str = ""
    source_path: str = ""
    novel_id: str | None = None
    source_fingerprint: str | None = None
    detail: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "kind": self.kind,
            "source_id": self.source_id,
            "reason": self.reason,
        }
        if self.source_type:
            out["source_type"] = self.source_type
        if self.source_path:
            out["source_path"] = self.source_path
        if self.novel_id is not None:
            out["novel_id"] = self.novel_id
        if self.source_fingerprint:
            out["source_fingerprint"] = self.source_fingerprint
        if self.detail:
            out["detail"] = self.detail
        return out


@dataclass
class LegacyAssistantImportReport:
    """一次 importer 尝试的结果（真实新增计数；重复/已存在不算新增）。"""

    user_id: str
    source_counts: dict[str, int] = field(default_factory=dict)
    imported: dict[str, int] = field(default_factory=dict)
    skipped: dict[str, int] = field(default_factory=dict)
    deduped: dict[str, int] = field(default_factory=dict)
    artifacts_by_kind: dict[str, int] = field(default_factory=dict)
    by_novel: dict[str, dict[str, Any]] = field(default_factory=dict)
    unfinished: list[LegacyImportIssue] = field(default_factory=list)
    pending: list[LegacyImportIssue] = field(default_factory=list)
    errors: list[LegacyImportIssue] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    grants: list[dict[str, Any]] = field(default_factory=list)
    source_markers: list[str] = field(default_factory=list)
    source_fingerprint: str = ""
    legacy_version: str | None = None
    target_version: str | None = None
    pending_resolved: int = 0
    streaming_closed: int = 0
    adopted_at_fallback: int = 0

    # ---- 3.2a 迁移记录可直接用的聚合字段 ----

    @property
    def conversation_count(self) -> int:
        """新导入的会话数（「段对话」；已存在/跳过/待迁不计新增）。"""
        return int(self.imported.get("sessions", 0))

    @property
    def decision_count(self) -> int:
        return int(self.imported.get("decisions", 0))

    @property
    def memory_count(self) -> int:
        return 0

    @property
    def profile_count(self) -> int:
        return 0

    @property
    def pending_count(self) -> int:
        return len(self.pending)

    @property
    def unfinished_items(self) -> list[LegacyImportIssue]:
        return [*self.unfinished, *self.pending]

    @property
    def unfinished_count(self) -> int:
        # 待补迁同样是「这次没完成」的项；上层可用 pending_count 单独显示待补迁。
        return len(self.unfinished) + len(self.pending)

    @property
    def unfinished_json(self) -> str:
        return json.dumps(
            [item.as_dict() for item in self.unfinished_items],
            ensure_ascii=False,
        )

    @property
    def error_message(self) -> str | None:
        if not self.errors:
            return None
        return "；".join(f"{e.kind}:{e.source_id}:{e.reason}" for e in self.errors)

    @property
    def has_legacy_data(self) -> bool:
        return bool(self.source_counts and any(self.source_counts.values()))

    @property
    def has_failures(self) -> bool:
        return bool(self.errors or self.unfinished)

    @property
    def cards_imported(self) -> int:
        return int(self.imported.get("artifacts", 0)) + int(
            self.imported.get("approvals", 0)
        )

    @property
    def outcome_hint(self) -> str:
        """给 3.2a 的状态提示（最终状态由迁移记录层决定）。"""
        if self.errors and not any(self.source_counts.values()):
            return "failed"
        if not self.has_legacy_data:
            return "no_legacy_data"
        if self.errors and not any(self.imported.values()):
            return "failed"
        if self.unfinished or self.errors:
            return "partial_failed"
        if self.pending:
            return "pending_books"
        return "succeeded"

    @property
    def source_retained(self) -> bool:
        # importer 从不删除源；源是否存在由调用方判定后记录。
        return self.has_legacy_data

    def to_dict(self) -> dict[str, Any]:
        return {
            "user_id": self.user_id,
            "source_counts": dict(self.source_counts),
            "imported": dict(self.imported),
            "skipped": dict(self.skipped),
            "deduped": dict(self.deduped),
            "artifacts_by_kind": dict(self.artifacts_by_kind),
            "by_novel": json.loads(json.dumps(self.by_novel, ensure_ascii=False)),
            "unfinished": [i.as_dict() for i in self.unfinished],
            "pending": [i.as_dict() for i in self.pending],
            "errors": [e.as_dict() for e in self.errors],
            "warnings": list(self.warnings),
            "notes": list(self.notes),
            "grants": list(self.grants),
            "source_markers": list(self.source_markers),
            "source_fingerprint": self.source_fingerprint,
            "legacy_version": self.legacy_version,
            "target_version": self.target_version,
            "pending_resolved": self.pending_resolved,
            "streaming_closed": self.streaming_closed,
            "adopted_at_fallback": self.adopted_at_fallback,
            "conversation_count": self.conversation_count,
            "decision_count": self.decision_count,
            "cards_imported": self.cards_imported,
            "memory_count": self.memory_count,
            "profile_count": self.profile_count,
            "pending_count": self.pending_count,
            "unfinished_count": self.unfinished_count,
            "unfinished_json": self.unfinished_json,
            "error_message": self.error_message,
            "outcome_hint": self.outcome_hint,
        }


# ── 小工具 ──────────────────────────────────────────────────────────


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _new_id() -> str:
    return str(uuid.uuid4())


def _stable_uuid(kind: str, source: str) -> str:
    return str(uuid.uuid5(_UUID_NS, f"{kind}:{source}"))


def _canonical_json(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )


def _sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _sha256_json(value: Any) -> str:
    return _sha256_text(_canonical_json(value))


def _coerce_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str) and value:
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError):
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def _parse_datetime(value: Any) -> datetime | None:
    """旧时间串/epoch → naive UTC datetime；无法解析返回 None。"""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            return value.astimezone(UTC).replace(tzinfo=None)
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            return datetime.fromtimestamp(float(value), UTC).replace(tzinfo=None)
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            # 旧档案偶有 "YYYY-MM-DD HH:MM:SS.ffffff" / "YYYY/MM/DD ..."。
            for fmt in (
                "%Y-%m-%d %H:%M:%S.%f",
                "%Y-%m-%d %H:%M:%S",
                "%Y-%m-%d",
                "%Y/%m/%d %H:%M:%S",
            ):
                try:
                    parsed = datetime.strptime(text, fmt)
                    break
                except ValueError:
                    continue
            else:
                return None
        if parsed.tzinfo is not None:
            return parsed.astimezone(UTC).replace(tzinfo=None)
        return parsed
    return None


def _truthy(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return bool(value)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _init_counts() -> dict[str, int]:
    return {key: 0 for key in _METRIC_KEYS}


def _bump(
    report: LegacyAssistantImportReport,
    bucket: str,
    key: str,
    novel_id: str | None = None,
    amount: int = 1,
) -> None:
    counts = getattr(report, bucket)
    counts[key] = int(counts.get(key, 0)) + amount
    if novel_id:
        book = report.by_novel.setdefault(
            novel_id,
            {"imported": {}, "skipped": {}, "deduped": {}, "pending": 0},
        )
        sub = book.setdefault(bucket, {})
        sub[key] = int(sub.get(key, 0)) + amount


def _add_issue(
    report: LegacyAssistantImportReport,
    bucket: str,
    issue: LegacyImportIssue,
) -> None:
    getattr(report, bucket).append(issue)
    if bucket == "pending" and issue.novel_id:
        book = report.by_novel.setdefault(
            issue.novel_id,
            {"imported": {}, "skipped": {}, "deduped": {}, "pending": 0},
        )
        book["pending"] = int(book.get("pending", 0)) + 1


def _add_unfinished(
    report: LegacyAssistantImportReport,
    *,
    kind: str,
    source_id: str,
    reason: str,
    novel_id: str | None = None,
    unit: _SourceUnit | None = None,
    detail: dict[str, Any] | None = None,
) -> LegacyImportIssue:
    issue = LegacyImportIssue(
        kind=kind,
        source_id=source_id,
        reason=reason,
        source_type=unit.source_type if unit else "",
        source_path=unit.source_path if unit else "",
        novel_id=novel_id,
        source_fingerprint=unit.fingerprint if unit else None,
        detail=detail or {},
    )
    _add_issue(report, "unfinished", issue)
    return issue


def _add_pending(
    report: LegacyAssistantImportReport,
    *,
    unit: _SourceUnit,
    source_id: str,
    kind: str,
    novel_id: str | None,
    reason: str,
    detail: dict[str, Any] | None = None,
) -> LegacyImportIssue:
    issue = LegacyImportIssue(
        kind=kind,
        source_id=source_id,
        reason=reason,
        source_type=unit.source_type,
        source_path=unit.source_path,
        novel_id=novel_id,
        source_fingerprint=unit.fingerprint,
        detail=detail or {},
    )
    _add_issue(report, "pending", issue)
    return issue


def _add_error(
    report: LegacyAssistantImportReport,
    *,
    kind: str,
    source_id: str,
    reason: str,
    source_type: str = "",
    source_path: str = "",
    detail: dict[str, Any] | None = None,
) -> None:
    report.errors.append(
        LegacyImportIssue(
            kind=kind,
            source_id=source_id,
            reason=reason,
            source_type=source_type,
            source_path=source_path,
            detail=detail or {},
        )
    )


# ── 原始源结构 ──────────────────────────────────────────────────────


@dataclass
class _SourceUnit:
    """一个可能写入 manifest 的原始来源单元。"""

    source: str  # "jsonl" | "legacy_db"
    source_type: str
    source_path: str
    fingerprint: str


@dataclass
class _RawSessionUnit:
    unit: _SourceUnit
    raw: dict[str, Any]
    messages: list[dict[str, Any]]
    parse_problem: str | None = None


@dataclass
class _DecisionSource:
    unit: _SourceUnit
    novel_id: str
    rows: list[dict[str, Any]]


@dataclass
class _SourceSnapshot:
    session_units: list[_RawSessionUnit] = field(default_factory=list)
    decision_sources: list[_DecisionSource] = field(default_factory=list)
    orphan_messages: list[dict[str, Any]] = field(default_factory=list)
    orphan_unit: _SourceUnit | None = None
    source_counts: dict[str, int] = field(default_factory=dict)
    source_markers: list[str] = field(default_factory=list)
    novel_owners: dict[str, set[str]] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    errors: list[LegacyImportIssue] = field(default_factory=list)
    fingerprint: str = ""


# ── JSONL 读取 ──────────────────────────────────────────────────────


def _read_text_file(path: Path) -> tuple[str | None, str | None, str | None]:
    """返回 (text, fingerprint, error)。整文件读入——不截断超长 meta 首行。"""
    try:
        raw = path.read_bytes()
    except OSError as exc:
        return None, None, f"无法读取 {path}: {exc}"
    fingerprint = hashlib.sha256(raw).hexdigest()
    try:
        return raw.decode("utf-8"), fingerprint, None
    except UnicodeDecodeError:
        # 崩溃残迹可能带半截 UTF-8；替换后仍可逐行自愈，不因一个坏字节丢整份。
        return raw.decode("utf-8", errors="replace"), fingerprint, None


def _parse_session_jsonl(
    path: Path,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]], int, str | None, str]:
    """读取一个旧 session JSONL：完整首行 meta + 全部 msg；坏行/残尾跳过。"""
    text, fingerprint, error = _read_text_file(path)
    if text is None:
        return None, [], 0, error, ""
    meta: dict[str, Any] | None = None
    messages: list[dict[str, Any]] = []
    bad_lines = 0
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except (json.JSONDecodeError, ValueError):
            bad_lines += 1
            continue
        if not isinstance(obj, dict):
            bad_lines += 1
            continue
        line_type = obj.get("type")
        if line_type == "meta":
            if meta is None:
                meta = obj
        elif line_type == "msg":
            messages.append(obj)
        elif "role" in obj:
            # 旧导出偶有省略 type 的 msg 行；能认出角色就仍按消息收。
            messages.append(obj)
        else:
            bad_lines += 1
    return meta, messages, bad_lines, None, fingerprint or ""


def _read_decision_jsonl(
    path: Path,
) -> tuple[list[dict[str, Any]], str | None, int, str]:
    text, fingerprint, error = _read_text_file(path)
    if text is None:
        return [], error, 0, ""
    rows: list[dict[str, Any]] = []
    bad = 0
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except (json.JSONDecodeError, ValueError):
            bad += 1
            continue
        if not isinstance(obj, dict) or not obj.get("id"):
            bad += 1
            continue
        rows.append(obj)
    return rows, None, bad, fingerprint or ""


# ── legacy DB 读取 ───────────────────────────────────────────────────


def _read_legacy_db(
    path: Path,
) -> dict[str, Any]:
    """只读打开旧 SQLite，返回旧助手三表原始行；不写源库。"""
    result: dict[str, Any] = {
        "sessions": [],
        "messages": [],
        "decisions": [],
        "tables": set(),
        "errors": [],
        "warnings": [],
    }
    if not path.exists():
        result["warnings"].append(f"旧数据库不存在，跳过：{path}")
        return result
    uri = f"file:{quote(str(path.resolve()))}?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True)
    except sqlite3.Error as exc:
        result["errors"].append(f"无法只读打开旧数据库 {path}: {exc}")
        return result
    try:
        conn.row_factory = sqlite3.Row
        tables = {
            str(row[0])
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        result["tables"] = tables

        def _rows(table: str) -> list[dict[str, Any]]:
            if table not in tables:
                return []
            try:
                cur = conn.execute(f'SELECT * FROM "{table}"')
            except sqlite3.Error as exc:
                result["errors"].append(f"读取旧表 {table} 失败: {exc}")
                return []
            return [dict(row) for row in cur.fetchall()]

        result["sessions"] = _rows("assistant_sessions")
        result["messages"] = _rows("assistant_messages")
        result["decisions"] = _rows("book_decisions")
    except sqlite3.Error as exc:
        result["errors"].append(f"读取旧数据库 {path} 失败: {exc}")
    finally:
        try:
            conn.close()
        except sqlite3.Error:
            pass
    return result


# ── 源装载（合并前） ────────────────────────────────────────────────


def _add_owner(owners: dict[str, set[str]], novel_id: Any, user_id: Any) -> None:
    nid = str(novel_id or "").strip()
    uid = str(user_id or "").strip()
    if nid and uid:
        owners.setdefault(nid, set()).add(uid)


def _load_sources(
    *,
    sessions_root: Path | None,
    decisions_root: Path | None,
    legacy_db_path: Path | None,
) -> _SourceSnapshot:
    snap = _SourceSnapshot(
        source_counts={},
        errors=[],
        warnings=[],
    )
    counts = {
        "jsonl_sessions": 0,
        "jsonl_messages": 0,
        "jsonl_decisions": 0,
        "legacy_db_sessions": 0,
        "legacy_db_messages": 0,
        "legacy_db_decisions": 0,
    }
    units_seen: list[str] = []

    # 1) JSONL sessions（完整 meta 首行；坏行自愈）
    if sessions_root is not None:
        root = Path(sessions_root)
        if root.is_dir():
            files = sorted(
                (p for p in root.rglob("*.jsonl") if p.is_file()),
                key=lambda p: str(p),
            )
            for path in files:
                meta, messages, bad_lines, error, fp = _parse_session_jsonl(path)
                if error:
                    snap.errors.append(
                        LegacyImportIssue(
                            kind="source",
                            source_id=str(path),
                            reason=error,
                            source_type=SOURCE_TYPE_JSONL_SESSION,
                            source_path=str(path),
                        )
                    )
                    continue
                unit = _SourceUnit(
                    source=SOURCE_MARKER_JSONL,
                    source_type=SOURCE_TYPE_JSONL_SESSION,
                    source_path=str(path),
                    fingerprint=fp,
                )
                units_seen.append(fp)
                if bad_lines:
                    snap.warnings.append(
                        f"{path}: 跳过 {bad_lines} 行坏/残缺 JSONL 行（继续导入有效行）"
                    )
                if meta is None:
                    snap.session_units.append(
                        _RawSessionUnit(
                            unit=unit,
                            raw={},
                            messages=messages,
                            parse_problem=PENDING_REASON_META_MISSING,
                        )
                    )
                    counts["jsonl_messages"] += len(messages)
                    continue
                sid = str(meta.get("id") or "").strip()
                counts["jsonl_sessions"] += 1
                counts["jsonl_messages"] += len(messages)
                snap.session_units.append(
                    _RawSessionUnit(
                        unit=unit,
                        raw=meta,
                        messages=messages,
                        parse_problem=None
                        if sid
                        else PENDING_REASON_SESSION_ID_MISSING,
                    )
                )
                _add_owner(snap.novel_owners, meta.get("novel_id"), meta.get("user_id"))
        elif root.exists():
            snap.warnings.append(f"会话目录不是目录，跳过：{root}")

    # 2) JSONL decisions
    if decisions_root is not None:
        root = Path(decisions_root)
        if root.is_dir():
            for path in sorted(root.glob("*.jsonl"), key=lambda p: str(p)):
                novel_id = path.stem
                if not novel_id:
                    snap.warnings.append(f"决策文件名无 novel_id，跳过：{path}")
                    continue
                rows, error, bad, fp = _read_decision_jsonl(path)
                if error:
                    snap.errors.append(
                        LegacyImportIssue(
                            kind="source",
                            source_id=str(path),
                            reason=error,
                            source_type=SOURCE_TYPE_JSONL_DECISIONS,
                            source_path=str(path),
                        )
                    )
                    continue
                unit = _SourceUnit(
                    source=SOURCE_MARKER_JSONL,
                    source_type=SOURCE_TYPE_JSONL_DECISIONS,
                    source_path=str(path),
                    fingerprint=fp,
                )
                units_seen.append(fp)
                if bad:
                    snap.warnings.append(
                        f"{path}: 跳过 {bad} 行坏/缺 id 的决策 JSONL 行"
                    )
                if rows:
                    counts["jsonl_decisions"] += len(rows)
                    snap.decision_sources.append(
                        _DecisionSource(unit=unit, novel_id=novel_id, rows=rows)
                    )
        elif root.exists():
            snap.warnings.append(f"决策目录不是目录，跳过：{root}")

    # 3) legacy DB
    if legacy_db_path is not None:
        db_path = Path(legacy_db_path)
        raw = _read_legacy_db(db_path)
        resolved = str(db_path.resolve())
        for message in raw["warnings"]:
            snap.warnings.append(message)
        for error in raw["errors"]:
            snap.errors.append(
                LegacyImportIssue(
                    kind="source",
                    source_id=resolved,
                    reason=error,
                    source_type=SOURCE_TYPE_LEGACY_DB_SESSION,
                    source_path=resolved,
                )
            )
        sessions = raw["sessions"]
        messages = raw["messages"]
        decisions = raw["decisions"]
        counts["legacy_db_sessions"] += len(sessions)
        counts["legacy_db_messages"] += len(messages)
        counts["legacy_db_decisions"] += len(decisions)

        messages_by_session: dict[str, list[dict[str, Any]]] = {}
        for msg in messages:
            sid = str(msg.get("session_id") or "")
            messages_by_session.setdefault(sid, []).append(msg)
        known_session_ids = {str(row.get("id") or "") for row in sessions}

        for index, row in enumerate(sessions):
            sid = str(row.get("id") or "").strip()
            msgs = messages_by_session.get(sid, []) if sid else []
            fp = _sha256_json({"session": row, "messages": msgs})
            units_seen.append(fp)
            unit = _SourceUnit(
                source=SOURCE_MARKER_LEGACY_DB,
                source_type=SOURCE_TYPE_LEGACY_DB_SESSION,
                source_path=(
                    f"{resolved}#assistant_sessions/{sid}"
                    if sid
                    else f"{resolved}#assistant_sessions/<missing-{index}>"
                ),
                fingerprint=fp,
            )
            snap.session_units.append(
                _RawSessionUnit(
                    unit=unit,
                    raw=row,
                    messages=msgs,
                    parse_problem=None if sid else PENDING_REASON_SESSION_ID_MISSING,
                )
            )
            _add_owner(snap.novel_owners, row.get("novel_id"), row.get("user_id"))

        # 旧 DB 中有 message 但没有 session 行：无法确定 user/thread/session 归属。
        orphan_keys: list[str] = []
        for sid, msgs in messages_by_session.items():
            if sid and sid in known_session_ids:
                continue
            if not sid:
                # 无 session_id 的行也属于孤儿，单独一组。
                pass
            orphan_keys.append(sid)
        for sid in orphan_keys:
            msgs = messages_by_session.get(sid, [])
            if not msgs:
                continue
            snap.orphan_messages.extend(msgs)
        if snap.orphan_messages:
            fp = _sha256_json(snap.orphan_messages)
            units_seen.append(fp)
            snap.orphan_unit = _SourceUnit(
                source=SOURCE_MARKER_LEGACY_DB,
                source_type=SOURCE_TYPE_LEGACY_DB_ORPHAN,
                source_path=f"{resolved}#assistant_messages/orphans",
                fingerprint=fp,
            )

        by_novel: dict[str, list[dict[str, Any]]] = {}
        for row in decisions:
            nid = str(row.get("novel_id") or "").strip()
            by_novel.setdefault(nid, []).append(row)
            _add_owner(snap.novel_owners, nid, row.get("user_id"))
        for nid, rows in sorted(by_novel.items()):
            fp = _sha256_json(rows)
            units_seen.append(fp)
            unit = _SourceUnit(
                source=SOURCE_MARKER_LEGACY_DB,
                source_type=SOURCE_TYPE_LEGACY_DB_DECISIONS,
                source_path=(f"{resolved}#book_decisions/{nid or '<missing>'}"),
                fingerprint=fp,
            )
            snap.decision_sources.append(
                _DecisionSource(unit=unit, novel_id=nid, rows=rows)
            )

    snap.source_counts = counts
    markers: list[str] = []
    if any(counts[k] for k in ("jsonl_sessions", "jsonl_messages", "jsonl_decisions")):
        markers.append(SOURCE_MARKER_JSONL)
    if any(
        counts[k]
        for k in (
            "legacy_db_sessions",
            "legacy_db_messages",
            "legacy_db_decisions",
        )
    ):
        markers.append(SOURCE_MARKER_LEGACY_DB)
    snap.source_markers = markers
    if units_seen:
        snap.fingerprint = _sha256_text("\n".join(sorted(units_seen)))
    return snap


# ── 归一化 / 合并 ───────────────────────────────────────────────────


@dataclass
class _Msg:
    source_id: str
    raw_seq: int
    order: int
    role: str
    page: str
    content: str
    payload: dict[str, Any]
    card_kind: str
    status: str
    created_at: datetime | None
    run_id: str | None
    adopted_at: datetime | None = None


@dataclass
class _MergedSession:
    source_id: str
    user_id: str
    novel_id: str
    thread_key: str
    page_cursor: str
    grants: dict[str, Any]
    compaction: dict[str, Any]
    created_at: datetime | None
    messages: dict[str, _Msg] = field(default_factory=dict)
    units: list[_SourceUnit] = field(default_factory=list)
    sources: set[str] = field(default_factory=set)


def _synthetic_message_id(
    session_id: str, raw: dict[str, Any], payload: dict[str, Any]
) -> str:
    basis = _canonical_json(
        {
            "session": session_id,
            "seq": raw.get("seq"),
            "role": raw.get("role"),
            "created_at": raw.get("created_at"),
            "content": raw.get("content"),
            "payload": payload,
        }
    )
    return _stable_uuid("legacy-message", basis)


def _adopted_at_hint(raw: dict[str, Any], payload: dict[str, Any]) -> datetime | None:
    card = payload.get("card") if isinstance(payload.get("card"), dict) else {}
    for holder in (raw, payload, card):
        for key in ("adopted_at", "adoptedAt"):
            parsed = _parse_datetime(holder.get(key))
            if parsed is not None:
                return parsed
    return None


def _normalize_message(raw: dict[str, Any], *, session_id: str, order: int) -> _Msg:
    payload = raw.get("payload")
    if not isinstance(payload, dict):
        payload = _coerce_dict(raw.get("payload_json"))
    raw_seq = 0
    try:
        raw_seq = int(raw.get("seq") or 0)
    except (TypeError, ValueError):
        raw_seq = 0
    source_id = str(raw.get("id") or "").strip()
    if not source_id:
        source_id = _synthetic_message_id(session_id, raw, payload)
    return _Msg(
        source_id=source_id,
        raw_seq=raw_seq,
        order=order,
        role=str(raw.get("role") or ""),
        page=str(raw.get("page") or ""),
        content=str(raw.get("content") or ""),
        payload=payload,
        card_kind=str(raw.get("card_kind") or ""),
        status=str(raw.get("status") or "done"),
        created_at=_parse_datetime(raw.get("created_at")),
        run_id=str(raw.get("run_id") or "") or None,
        adopted_at=_adopted_at_hint(raw, payload),
    )


def _session_draft(
    unit: _RawSessionUnit,
) -> dict[str, Any] | None:
    if unit.parse_problem:
        return None
    raw = unit.raw
    sid = str(raw.get("id") or "").strip()
    if not sid:
        return None
    if unit.unit.source == SOURCE_MARKER_JSONL:
        grants = _coerce_dict(raw.get("grants"))
        compaction = _coerce_dict(raw.get("compaction"))
    else:
        grants = _coerce_dict(raw.get("grants_json"))
        compaction = _coerce_dict(raw.get("compaction_json"))
    messages: dict[str, _Msg] = {}
    duplicates = 0
    for idx, msg_raw in enumerate(unit.messages):
        msg = _normalize_message(msg_raw, session_id=sid, order=idx)
        if msg.source_id in messages:
            duplicates += 1
            continue
        messages[msg.source_id] = msg
    return {
        "source_id": sid,
        "user_id": str(raw.get("user_id") or "").strip(),
        "novel_id": str(raw.get("novel_id") or "").strip(),
        "thread_key": str(raw.get("thread_key") or ""),
        "page_cursor": str(raw.get("page_cursor") or ""),
        "grants": grants,
        "compaction": compaction,
        "created_at": _parse_datetime(raw.get("created_at")),
        "messages": messages,
        "duplicates": duplicates,
    }


def _merge_session_drafts(
    drafts: list[tuple[dict[str, Any], _SourceUnit]],
) -> _MergedSession:
    first_draft, first_unit = drafts[0]
    merged = _MergedSession(
        source_id=first_draft["source_id"],
        user_id=first_draft["user_id"],
        novel_id=first_draft["novel_id"],
        thread_key=first_draft["thread_key"],
        page_cursor=first_draft["page_cursor"],
        grants=dict(first_draft["grants"]),
        compaction=dict(first_draft["compaction"]),
        created_at=first_draft["created_at"],
        messages=dict(first_draft["messages"]),
        units=[first_unit],
        sources={first_unit.source},
    )
    for draft, unit in drafts[1:]:
        # JSONL 优先；后者只补缺（空串/空 dict/无时间）。
        if not merged.user_id and draft["user_id"]:
            merged.user_id = draft["user_id"]
        if not merged.novel_id and draft["novel_id"]:
            merged.novel_id = draft["novel_id"]
        if not merged.thread_key and draft["thread_key"]:
            merged.thread_key = draft["thread_key"]
        if not merged.page_cursor and draft["page_cursor"]:
            merged.page_cursor = draft["page_cursor"]
        if not merged.grants and draft["grants"]:
            merged.grants = dict(draft["grants"])
        if not merged.compaction and draft["compaction"]:
            merged.compaction = dict(draft["compaction"])
        if merged.created_at is None and draft["created_at"] is not None:
            merged.created_at = draft["created_at"]
        for mid, msg in draft["messages"].items():
            if mid not in merged.messages:
                merged.messages[mid] = msg
        merged.units.append(unit)
        merged.sources.add(unit.source)
    return merged


def _message_effective_time(msg: _Msg, session_created: datetime) -> datetime:
    return msg.created_at or session_created


def _session_sort_messages(s: _MergedSession, session_created: datetime) -> list[_Msg]:
    return sorted(
        s.messages.values(),
        key=lambda m: (
            m.raw_seq if m.raw_seq > 0 else 10**9,
            _message_effective_time(m, session_created),
            m.source_id,
        ),
    )


def _session_activity(s: _MergedSession) -> datetime:
    assert s.created_at is not None
    times = [m.created_at for m in s.messages.values() if m.created_at is not None]
    latest = max(times) if times else s.created_at
    return max(s.created_at, latest)


def _choose_current(sessions: Iterable[_MergedSession]) -> _MergedSession | None:
    best: _MergedSession | None = None
    best_key: tuple[datetime, datetime, str] | None = None
    for s in sessions:
        assert s.created_at is not None
        key = (_session_activity(s), s.created_at, s.source_id)
        if best_key is None or key > best_key:
            best, best_key = s, key
    return best


def _strictest_tier(tiers: list[str]) -> str:
    known = [t if t in _ALLOW_TIERS else "confirm_each" for t in tiers] or [
        "confirm_each"
    ]
    return "allow_book" if all(t in _ALLOW_TIERS for t in known) else "confirm_each"


# ── gate 形状解析 ───────────────────────────────────────────────────


@dataclass
class _GateRep:
    gate_key: str
    gate_id: str | None
    message: _Msg
    canonical: bool
    preview: dict[str, Any]
    tool_name: str
    human_only: bool
    raw_status: str
    status: (
        str  # 归一化：pending / approved / denied / expired / cancelled / superseded
    )
    decided_at: datetime | None
    decided_by: str | None
    expires_at: datetime | None


def _gate_status_token(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    token = value.strip().lower()
    return _GATE_STATUS_SYNONYMS.get(token)


def _extract_gate_status(
    card: dict[str, Any], payload: dict[str, Any], msg: _Msg
) -> tuple[str, str]:
    """返回 (归一化状态, 原始状态串)。无状态视为旧 pending。"""
    for holder in (card, payload):
        for key in (
            "status",
            "decision",
            "gateStatus",
            "gate_status",
            "state",
            "resolved",
        ):
            value = holder.get(key)
            mapped = _gate_status_token(value)
            if mapped:
                return mapped, str(value).strip().lower()
    mapped_msg = _gate_status_token(msg.status)
    if mapped_msg:
        return mapped_msg, str(msg.status).strip().lower()
    return "pending", "pending"


def _gate_rep(
    card: dict[str, Any],
    *,
    msg: _Msg,
    payload: dict[str, Any],
    canonical: bool,
) -> _GateRep:
    gate_id = str(card.get("gateId") or card.get("gate_id") or "").strip() or None
    preview = card.get("preview")
    if not isinstance(preview, dict):
        preview = (
            payload.get("preview") if isinstance(payload.get("preview"), dict) else {}
        )
    tool_name = str(
        card.get("tool") or preview.get("tool") or payload.get("tool") or ""
    )
    human_only = _truthy(
        card.get("humanOnly")
        if card.get("humanOnly") is not None
        else card.get("human_only")
        if card.get("human_only") is not None
        else payload.get("humanOnly")
        if payload.get("humanOnly") is not None
        else payload.get("human_only")
    )
    status, raw_status = _extract_gate_status(card, payload, msg)
    decided_at = None
    decided_by = None
    expires_at = None
    for holder in (card, payload):
        for key in ("decidedAt", "decided_at"):
            if decided_at is None:
                decided_at = _parse_datetime(holder.get(key))
        for key in ("decidedBy", "decided_by"):
            if decided_by is None and holder.get(key):
                decided_by = str(holder.get(key))
        for key in ("expiresAt", "expires_at"):
            if expires_at is None:
                expires_at = _parse_datetime(holder.get(key))
    return _GateRep(
        gate_key=gate_id or f"message:{msg.source_id}",
        gate_id=gate_id,
        message=msg,
        canonical=canonical,
        preview=preview,
        tool_name=tool_name,
        human_only=human_only,
        raw_status=raw_status,
        status=status,
        decided_at=decided_at,
        decided_by=decided_by,
        expires_at=expires_at,
    )


def _gate_representations(msg: _Msg) -> list[_GateRep]:
    payload = msg.payload
    reps: list[_GateRep] = []
    auth = payload.get("authorization_card")
    if isinstance(auth, dict):
        reps.append(_gate_rep(auth, msg=msg, payload=payload, canonical=True))
    pending = payload.get("pending_gate")
    if isinstance(pending, dict):
        reps.append(_gate_rep(pending, msg=msg, payload=payload, canonical=False))
    if (
        not reps
        and msg.card_kind == "gate"
        and any(
            key in payload
            for key in (
                "gateId",
                "gate_id",
                "preview",
                "tool",
                "humanOnly",
                "human_only",
            )
        )
    ):
        # 裸 gate 形状（旧夹具可能出现）；纯 no_key/client_error 通知卡没有
        # 授权预览/参数，不当作授权历史。
        reps.append(_gate_rep(payload, msg=msg, payload=payload, canonical=False))
    return reps


def _gate_rep_rank(rep: _GateRep) -> tuple[int, int, int]:
    return (
        1 if rep.status != "pending" else 0,
        1 if rep.canonical else 0,
        rep.message.raw_seq,
    )


def _merge_gate_reps(reps: list[_GateRep]) -> _GateRep:
    best = max(reps, key=_gate_rep_rank)
    # 以最优代表为主，但补齐缺失的 preview/tool 属性。
    merged = _GateRep(
        gate_key=best.gate_key,
        gate_id=best.gate_id,
        message=best.message,
        canonical=best.canonical,
        preview=dict(best.preview),
        tool_name=best.tool_name,
        human_only=best.human_only,
        raw_status=best.raw_status,
        status=best.status,
        decided_at=best.decided_at,
        decided_by=best.decided_by,
        expires_at=best.expires_at,
    )
    for rep in reps:
        if rep is best:
            continue
        if not merged.preview and rep.preview:
            merged.preview = dict(rep.preview)
        if not merged.tool_name and rep.tool_name:
            merged.tool_name = rep.tool_name
        if not merged.human_only and rep.human_only:
            merged.human_only = True
        if not merged.expires_at and rep.expires_at:
            merged.expires_at = rep.expires_at
        if merged.status == "pending" and rep.status != "pending":
            merged.status = rep.status
            merged.raw_status = rep.raw_status
            merged.message = rep.message
            merged.decided_at = rep.decided_at
            merged.decided_by = rep.decided_by
    if merged.status == "pending":
        merged.status = "expired"  # 旧 pending 按进程重启语义过期
    return merged


# ── 待迁 manifest 读写 ──────────────────────────────────────────────


async def _load_pending_index(
    db: AsyncSession, user_id: str
) -> dict[tuple[str, str], AgentMigrationPending]:
    rows = (
        await db.scalars(
            select(AgentMigrationPending).where(
                AgentMigrationPending.user_id == user_id
            )
        )
    ).all()
    index: dict[tuple[str, str], AgentMigrationPending] = {}
    for row in rows:
        index.setdefault((row.source_type, row.source_path), row)
    return index


def _mark_pending(
    db: AsyncSession,
    index: dict[tuple[str, str], AgentMigrationPending],
    *,
    user_id: str,
    unit: _SourceUnit,
    novel_id: str | None,
    reason: str,
    now: datetime,
) -> None:
    key = (unit.source_type, unit.source_path)
    row = index.get(key)
    if row is None:
        row = AgentMigrationPending(
            id=_new_id(),
            user_id=user_id,
            novel_id=novel_id,
            source_type=unit.source_type,
            source_path=unit.source_path,
            source_fingerprint=unit.fingerprint,
            state=PENDING_STATE_PENDING,
            reason=reason,
            attempts=1,
        )
        db.add(row)
        index[key] = row
        return
    row.novel_id = novel_id
    row.source_fingerprint = unit.fingerprint
    row.state = PENDING_STATE_PENDING
    row.reason = reason
    row.attempts = int(row.attempts or 0) + 1
    row.updated_at = now


def _resolve_pending(
    index: dict[tuple[str, str], AgentMigrationPending],
    unit: _SourceUnit,
    now: datetime,
) -> bool:
    row = index.get((unit.source_type, unit.source_path))
    if row is None or row.state == PENDING_STATE_RESOLVED:
        return False
    row.state = PENDING_STATE_RESOLVED
    row.updated_at = now
    return True


# ── 导入：sessions / messages / cards ────────────────────────────────


def _artifact_target_key(kind: str, payload: dict[str, Any]) -> str:
    for key in ("targetKey", "target_key"):
        value = payload.get(key)
        if isinstance(value, str) and value:
            return value
    if payload.get("vol_no") is not None:
        return f"vol-{payload.get('vol_no')}"
    for key in ("ref", "entry_id", "chapter_ref"):
        value = payload.get(key)
        if isinstance(value, str) and value:
            return value
    stype = payload.get("stype")
    field_name = payload.get("field")
    if isinstance(stype, str) and stype and isinstance(field_name, str) and field_name:
        return f"{stype}.{field_name}"
    return kind or "card"


def _artifact_target_version(payload: dict[str, Any]) -> str | None:
    for key in ("targetVersion", "target_version"):
        value = payload.get(key)
        if value is not None and str(value):
            return str(value)
    return None


def _artifact_payload(msg: _Msg) -> dict[str, Any]:
    card = msg.payload.get("card")
    if isinstance(card, dict):
        return card
    return msg.payload


def _message_status_for_import(status: str) -> tuple[str, bool]:
    if status.strip().lower() in _RUNNING_MESSAGE_STATUSES:
        return "interrupted", True
    return status or "done", False


async def _import_session_content(
    db: AsyncSession,
    *,
    session_row: AgentSession,
    s: _MergedSession,
    report: LegacyAssistantImportReport,
    now: datetime,
) -> None:
    sid = session_row.id
    created = s.created_at or now
    ordered = _session_sort_messages(s, created)

    existing_messages = list(
        (
            await db.scalars(select(AgentMessage).where(AgentMessage.session_id == sid))
        ).all()
    )
    existing_by_id = {m.id: m for m in existing_messages}
    used_seq = {m.seq: m.id for m in existing_messages}
    next_seq = max(used_seq, default=0) + 1

    for index, msg in enumerate(ordered):
        message_id = msg.source_id
        if message_id in existing_by_id:
            _bump(report, "skipped", "messages", s.novel_id)
            continue
        desired_seq = index + 1
        if desired_seq in used_seq:
            seq = next_seq
            next_seq += 1
        else:
            seq = desired_seq
            if seq >= next_seq:
                next_seq = seq + 1
        used_seq[seq] = message_id
        status, closed = _message_status_for_import(msg.status)
        content = msg.content
        if closed and not content:
            content = _INTERRUPTED_CONTENT_FALLBACK
        msg_time = msg.created_at or created
        row = AgentMessage(
            id=message_id,
            session_id=sid,
            seq=seq,
            role=msg.role or "",
            kind=msg.card_kind,
            content=content,
            payload_json=json.dumps(msg.payload, ensure_ascii=False),
            status=status,
            run_id=None,
            attempt_id=None,
            tool_call_id=None,
            created_at=msg_time,
            updated_at=msg_time,
        )
        db.add(row)
        existing_by_id[message_id] = row
        _bump(report, "imported", "messages", s.novel_id)
        if closed:
            report.streaming_closed += 1
    await db.flush()

    # 已有卡（重复导入/上次半途中断）→ 按确定性 id 跳过，不重复。
    existing_artifact_ids = set(
        (
            await db.scalars(
                select(AgentArtifact.id).where(AgentArtifact.session_id == sid)
            )
        ).all()
    )

    # 旧 gate 的多种落库形状按 gateId 合并（canonical 优先；已决优先）。
    gates_by_key: dict[str, list[_GateRep]] = {}
    for msg in ordered:
        for rep in _gate_representations(msg):
            gates_by_key.setdefault(rep.gate_key, []).append(rep)
    for key, reps in gates_by_key.items():
        for _ in reps[1:]:
            _bump(report, "deduped", "approvals", s.novel_id)
        gate = _merge_gate_reps(reps)
        approval_id = _stable_uuid("legacy-approval", f"{s.source_id}:{key}")
        if await db.get(AgentApproval, approval_id) is not None:
            _bump(report, "skipped", "approvals", s.novel_id)
            continue
        if gate.message.source_id not in existing_by_id:
            _add_unfinished(
                report,
                kind="approval",
                source_id=key,
                reason="source_message_missing",
                novel_id=s.novel_id,
                detail={"session_id": s.source_id},
            )
            continue
        preview_json = (
            json.dumps(gate.preview, ensure_ascii=False) if gate.preview else None
        )
        args = gate.preview.get("args") if isinstance(gate.preview, dict) else None
        args_json = json.dumps(args, ensure_ascii=False) if args is not None else None
        mapped_status = gate.status
        decided_at = gate.decided_at
        if decided_at is None and mapped_status in ("approved", "denied", "cancelled"):
            decided_at = gate.message.created_at or created
        decided_by = gate.decided_by
        if decided_by is None and mapped_status in ("approved", "denied"):
            decided_by = s.user_id
        elif decided_by is None and mapped_status in (
            "expired",
            "cancelled",
            "superseded",
        ):
            decided_by = "system"
        approval = AgentApproval(
            id=approval_id,
            user_id=s.user_id,
            novel_id=s.novel_id,
            thread_key=s.thread_key,
            session_id=sid,
            message_id=gate.message.source_id,
            run_id=None,  # legacy 历史行不得绑定可执行 run
            tool_call_id=gate.gate_id,
            tool_name=gate.tool_name,
            args_hash=_sha256_text(args_json) if args_json is not None else None,
            args_json=args_json,
            preview_json=preview_json,
            preview_hash=(
                _sha256_text(preview_json) if preview_json is not None else None
            ),
            human_only=bool(gate.human_only),
            status=mapped_status,
            expires_at=gate.expires_at,
            created_at=gate.message.created_at or created,
            decided_at=decided_at,
            decided_by=decided_by,
            target_versions_json=None,
            tool_policy_hash=None,
            binding_hash=None,
            supersedes_approval_id=None,
            superseded_by_approval_id=None,
            superseded_at=None,
            origin=ORIGIN_LEGACY,
            legacy_status=gate.raw_status or "pending",
        )
        db.add(approval)
        _bump(report, "imported", "approvals", s.novel_id)
    await db.flush()

    def _add_artifact(
        *,
        artifact_id: str,
        kind: str,
        payload: dict[str, Any],
        message: _Msg,
        status: str,
        adopted_at: datetime | None,
        target_key: str | None,
        target_version: str | None,
    ) -> None:
        if artifact_id in existing_artifact_ids:
            _bump(report, "skipped", "artifacts", s.novel_id)
            return
        artifact = AgentArtifact(
            id=artifact_id,
            session_id=sid,
            run_id=None,
            message_id=message.source_id,
            kind=kind,
            payload_json=json.dumps(payload, ensure_ascii=False),
            target_key=target_key,
            target_version=target_version,
            status=status,
            adopted_at=adopted_at,
            created_at=message.created_at or created,
            origin=ORIGIN_LEGACY,
        )
        db.add(artifact)
        existing_artifact_ids.add(artifact_id)
        _bump(report, "imported", "artifacts", s.novel_id)
        report.artifacts_by_kind[kind] = int(report.artifacts_by_kind.get(kind, 0)) + 1

    for msg in ordered:
        if msg.source_id not in existing_by_id:
            continue
        kind = msg.card_kind
        time = msg.created_at or created

        if kind and kind not in ("gate", "plan"):
            card_payload = _artifact_payload(msg)
            is_adopted = msg.status.strip().lower() == "adopted"
            adopted_at = None
            if is_adopted:
                adopted_at = msg.adopted_at
                if adopted_at is None:
                    adopted_at = time
                    report.adopted_at_fallback += 1
            _add_artifact(
                artifact_id=_stable_uuid(
                    "legacy-artifact", f"{s.source_id}:{msg.source_id}:card"
                ),
                kind=kind,
                payload=card_payload,
                message=msg,
                status=(
                    ARTIFACT_STATUS_ADOPTED if is_adopted else ARTIFACT_STATUS_READ_ONLY
                ),
                adopted_at=adopted_at,
                target_key=_artifact_target_key(kind, card_payload),
                target_version=_artifact_target_version(card_payload),
            )

        if kind == "plan":
            plan = msg.payload.get("plan") if isinstance(msg.payload, dict) else None
            plan_id = (
                str(plan.get("id"))
                if isinstance(plan, dict) and plan.get("id")
                else None
            )
            _add_artifact(
                artifact_id=_stable_uuid(
                    "legacy-artifact", f"{s.source_id}:{msg.source_id}:plan"
                ),
                kind=ARTIFACT_KIND_PLAN,
                payload=msg.payload,
                message=msg,
                status=ARTIFACT_STATUS_READ_ONLY,
                adopted_at=None,
                target_key=plan_id,
                target_version=None,
            )

        process = msg.payload.get("process")
        trace = msg.payload.get("trace")
        is_tool = msg.role == "tool"
        has_process = isinstance(process, list) and bool(process)
        has_trace = isinstance(trace, (list, dict)) and bool(trace)
        if is_tool or has_process or has_trace:
            if is_tool:
                trace_payload: dict[str, Any] = {
                    "kind": "tool_step",
                    "role": msg.role,
                    "content": msg.content,
                    "payload": msg.payload,
                    "created_at": _iso(time),
                }
            else:
                trace_payload = {
                    "kind": "process",
                    "role": msg.role,
                    "content": msg.content,
                    "process": process,
                    "trace": trace,
                    "payload": msg.payload,
                    "created_at": _iso(time),
                }
            _add_artifact(
                artifact_id=_stable_uuid(
                    "legacy-artifact", f"{s.source_id}:{msg.source_id}:trace"
                ),
                kind=ARTIFACT_KIND_TRACE,
                payload=trace_payload,
                message=msg,
                status=ARTIFACT_STATUS_READ_ONLY,
                adopted_at=None,
                target_key=None,
                target_version=None,
            )
    await db.flush()

    if s.compaction:
        compaction_id = _stable_uuid("legacy-compaction", s.source_id)
        if await db.get(AgentCompaction, compaction_id) is not None:
            _bump(report, "skipped", "compactions", s.novel_id)
        else:
            comp = s.compaction
            working_state = comp.get("working_state")
            if working_state is not None and not isinstance(working_state, str):
                working_state = json.dumps(working_state, ensure_ascii=False)
            model = comp.get("model_used") or comp.get("model")
            created_at = _parse_datetime(comp.get("created_at")) or created
            row = AgentCompaction(
                id=compaction_id,
                session_id=sid,
                # 旧边界丢弃：不再作为新上下文的覆盖边界，只留只读历史摘要。
                covered_through_seq=0,
                summary_text=str(comp.get("summary_text") or ""),
                working_state=working_state if isinstance(working_state, str) else None,
                model=str(model) if model else None,
                created_at=created_at,
            )
            db.add(row)
            _bump(report, "imported", "compactions", s.novel_id)
        await db.flush()


async def _import_grants(
    db: AsyncSession,
    *,
    user_id: str,
    novel_id: str,
    sessions: list[_MergedSession],
    report: LegacyAssistantImportReport,
    now: datetime,
) -> None:
    """旧会话 grants → 书级最严格值；已有书级授权不覆盖。"""
    tiers: list[str] = []
    sources: list[str] = []
    session_grants: list[dict[str, Any]] = []
    for s in sessions:
        tier = str(s.grants.get("tier") or "").strip()
        if not tier:
            continue
        tiers.append(tier)
        sources.extend(s.sources)
        session_grants.append(
            {
                "session_id": s.source_id,
                "sources": sorted(s.sources),
                "tier": tier,
            }
        )
    if not tiers:
        return
    mapped = _strictest_tier(tiers)
    existing = await db.get(AgentBookGrant, (user_id, novel_id))
    entry: dict[str, Any] = {
        "novel_id": novel_id,
        "legacy_tiers": sorted(set(tiers)),
        "sources": sorted(set(sources)),
        "mapped_tier": mapped,
        "conflict": len(set(tiers)) > 1,
        "session_grants": session_grants,
    }
    if existing is not None:
        entry["action"] = "existing_kept"
        entry["existing_tier"] = existing.tier
        report.grants.append(entry)
        _bump(report, "skipped", "book_grants", novel_id)
        return
    if mapped != "confirm_each":
        # 冲突只在确实不同时记一条说明（报告/审计）。
        report.notes.append(
            f"novel {novel_id}: 旧 grants {sorted(set(tiers))} → {mapped}"
        )
    row = AgentBookGrant(
        user_id=user_id,
        novel_id=novel_id,
        tier=mapped,
        updated_at=now,
    )
    db.add(row)
    _bump(report, "imported", "book_grants", novel_id)
    entry["action"] = "created"
    report.grants.append(entry)
    await db.flush()


# ── 导入主流程 ──────────────────────────────────────────────────────


async def _import_decisions(
    db: AsyncSession,
    *,
    user_id: str,
    snapshot: _SourceSnapshot,
    novel_cache: dict[str, Novel | None],
    report: LegacyAssistantImportReport,
    pending_index: dict[tuple[str, str], AgentMigrationPending],
    now: datetime,
) -> None:
    async def _novel(nid: str) -> Novel | None:
        if nid not in novel_cache:
            novel_cache[nid] = await db.get(Novel, nid) if nid else None
        return novel_cache[nid]

    groups: dict[str, list[_DecisionSource]] = {}
    for source in snapshot.decision_sources:
        groups.setdefault(source.novel_id, []).append(source)

    for novel_id, sources in groups.items():
        if not novel_id:
            for source in sources:
                _add_unfinished(
                    report,
                    kind="decision",
                    source_id=source.unit.source_path,
                    reason=PENDING_REASON_DECISION_SOURCE_INVALID,
                    unit=source.unit,
                )
                _add_pending(
                    report,
                    unit=source.unit,
                    source_id=source.unit.source_path,
                    kind="decision",
                    novel_id=None,
                    reason=PENDING_REASON_DECISION_SOURCE_INVALID,
                )
                _mark_pending(
                    db,
                    pending_index,
                    user_id=user_id,
                    unit=source.unit,
                    novel_id=None,
                    reason=PENDING_REASON_DECISION_SOURCE_INVALID,
                    now=now,
                )
            continue
        owners = snapshot.novel_owners.get(novel_id, set())
        novel = await _novel(novel_id)
        allowed = False
        pending_reason: str | None = None
        if novel is not None:
            if novel.user_id == user_id:
                allowed = True
            else:
                # 目标书存在但属于别的账号：不属于本次迁移，静默不碰。
                continue
        else:
            if owners and user_id not in owners:
                continue
            pending_reason = PENDING_REASON_NOVEL_MISSING
        if pending_reason is not None:
            for source in sources:
                _add_pending(
                    report,
                    unit=source.unit,
                    source_id=novel_id,
                    kind="decision",
                    novel_id=novel_id,
                    reason=pending_reason,
                )
                _mark_pending(
                    db,
                    pending_index,
                    user_id=user_id,
                    unit=source.unit,
                    novel_id=novel_id,
                    reason=pending_reason,
                    now=now,
                )
            continue
        if not allowed:
            continue

        # JSONL 优先：所有 JSONL source 先并入，DB 只补 id 缺失项。
        ordered_sources = sorted(
            sources, key=lambda s: 0 if s.unit.source == SOURCE_MARKER_JSONL else 1
        )
        merged_rows: dict[str, dict[str, Any]] = {}
        for source in ordered_sources:
            for row in source.rows:
                did = str(row.get("id") or "").strip()
                if not did:
                    continue
                if did in merged_rows:
                    _bump(report, "deduped", "decisions", novel_id)
                    continue
                merged_rows[did] = row

        for did, row in merged_rows.items():
            existing = await db.get(BookDecision, did)
            if existing is not None:
                if existing.novel_id != novel_id:
                    _add_unfinished(
                        report,
                        kind="decision",
                        source_id=did,
                        reason="decision_id_conflict",
                        novel_id=novel_id,
                        detail={"existing_novel_id": existing.novel_id},
                    )
                    continue
                _bump(report, "skipped", "decisions", novel_id)
                continue
            created_at = str(row.get("created_at") or "") or now.strftime(
                "%Y-%m-%d %H:%M:%S"
            )
            db.add(
                BookDecision(
                    id=did,
                    novel_id=novel_id,
                    decision=str(row.get("decision") or ""),
                    reason=str(row.get("reason") or ""),
                    created_at=created_at,
                    disabled_at=parse_legacy_disabled_at(row.get("disabled_at")),
                )
            )
            _bump(report, "imported", "decisions", novel_id)
        await db.flush()
        for source in sources:
            if _resolve_pending(pending_index, source.unit, now):
                report.pending_resolved += 1


async def _import_snapshot(
    db: AsyncSession,
    *,
    user_id: str,
    snapshot: _SourceSnapshot,
    report: LegacyAssistantImportReport,
    now: datetime,
) -> None:
    pending_index = await _load_pending_index(db, user_id)

    # 1) 解析失败的 session 源：pending + unfinished（不静默丢）。
    good_units: list[_RawSessionUnit] = []
    for raw_unit in snapshot.session_units:
        if raw_unit.parse_problem:
            problem = raw_unit.parse_problem
            _add_unfinished(
                report,
                kind="session",
                source_id=raw_unit.unit.source_path,
                reason=problem,
                novel_id=str(raw_unit.raw.get("novel_id") or "") or None,
                unit=raw_unit.unit,
            )
            _add_pending(
                report,
                unit=raw_unit.unit,
                source_id=str(raw_unit.raw.get("id") or raw_unit.unit.source_path),
                kind="session",
                novel_id=str(raw_unit.raw.get("novel_id") or "") or None,
                reason=problem,
            )
            _mark_pending(
                db,
                pending_index,
                user_id=user_id,
                unit=raw_unit.unit,
                novel_id=str(raw_unit.raw.get("novel_id") or "") or None,
                reason=problem,
                now=now,
            )
        else:
            good_units.append(raw_unit)

    # 2) 合并同 id 的 JSONL / legacy DB session；JSONL 优先、DB 补缺。
    drafts: dict[str, list[tuple[dict[str, Any], _SourceUnit]]] = {}
    for raw_unit in good_units:
        draft = _session_draft(raw_unit)
        if draft is None:
            continue
        drafts.setdefault(draft["source_id"], []).append((draft, raw_unit.unit))
    merged_sessions: dict[str, _MergedSession] = {}
    for sid, entries in drafts.items():
        merged = _merge_session_drafts(entries)
        if len(entries) > 1:
            _bump(
                report,
                "deduped",
                "sessions",
                merged.novel_id or None,
                amount=len(entries) - 1,
            )
        deduped_messages = (
            sum(len(draft["messages"]) for draft, _unit in entries)
            - len(merged.messages)
            + sum(int(draft.get("duplicates", 0)) for draft, _unit in entries)
        )
        if deduped_messages > 0:
            _bump(
                report,
                "deduped",
                "messages",
                merged.novel_id or None,
                amount=deduped_messages,
            )
        # created_at 兜底：最早消息时间（再没有才用 now）。
        if merged.created_at is None:
            msg_times = [m.created_at for m in merged.messages.values() if m.created_at]
            merged.created_at = min(msg_times) if msg_times else now
        merged_sessions[sid] = merged

    # 3) 归属不完整/用户不匹配/书未迁入的分类。
    novel_cache: dict[str, Novel | None] = {}

    async def _novel(nid: str) -> Novel | None:
        if nid not in novel_cache:
            novel_cache[nid] = await db.get(Novel, nid) if nid else None
        return novel_cache[nid]

    active: dict[tuple[str, str], list[_MergedSession]] = {}
    for sid, s in merged_sessions.items():
        if s.user_id and s.user_id != user_id:
            continue  # 不属于本次账号
        missing = []
        if not s.user_id:
            missing.append("user_id")
        if not s.novel_id:
            missing.append("novel_id")
        if missing:
            reason = f"{PENDING_REASON_ATTRIBUTION_INCOMPLETE}:{'+'.join(missing)}"
            for unit in s.units:
                _add_unfinished(
                    report,
                    kind="session",
                    source_id=sid,
                    reason=reason,
                    novel_id=s.novel_id or None,
                    unit=unit,
                    detail={"missing_fields": missing},
                )
                _add_pending(
                    report,
                    unit=unit,
                    source_id=sid,
                    kind="session",
                    novel_id=s.novel_id or None,
                    reason=reason,
                )
                _mark_pending(
                    db,
                    pending_index,
                    user_id=user_id,
                    unit=unit,
                    novel_id=s.novel_id or None,
                    reason=reason,
                    now=now,
                )
            # 旧 gate 归属缺失：不写孤儿 approval，逐 gate 记未完成。
            gate_keys: set[str] = set()
            for msg in s.messages.values():
                for rep in _gate_representations(msg):
                    if rep.gate_key in gate_keys:
                        continue
                    gate_keys.add(rep.gate_key)
                    _add_unfinished(
                        report,
                        kind="approval",
                        source_id=rep.gate_key,
                        reason=reason,
                        novel_id=s.novel_id or None,
                        detail={
                            "session_id": sid,
                            "message_id": rep.message.source_id,
                            "missing_fields": missing,
                        },
                    )
            continue
        novel = await _novel(s.novel_id)
        if novel is None:
            for unit in s.units:
                _add_pending(
                    report,
                    unit=unit,
                    source_id=sid,
                    kind="session",
                    novel_id=s.novel_id,
                    reason=PENDING_REASON_NOVEL_MISSING,
                )
                _mark_pending(
                    db,
                    pending_index,
                    user_id=user_id,
                    unit=unit,
                    novel_id=s.novel_id,
                    reason=PENDING_REASON_NOVEL_MISSING,
                    now=now,
                )
            continue
        if novel.user_id != user_id:
            for unit in s.units:
                _add_unfinished(
                    report,
                    kind="session",
                    source_id=sid,
                    reason="novel_owner_mismatch",
                    novel_id=s.novel_id,
                    unit=unit,
                )
            continue
        active.setdefault((s.novel_id, s.thread_key), []).append(s)

    # 4) 逐线程导入 sessions/messages/cards。
    imported_grant_sessions: dict[str, list[_MergedSession]] = {}
    for (novel_id, thread_key), sessions in active.items():
        thread = await repo.get_thread(db, user_id, novel_id, thread_key)
        if thread is None:
            thread = await repo.get_or_create_thread(db, user_id, novel_id, thread_key)
            _bump(report, "imported", "threads", novel_id)
        preexisting_current = thread.current_session_id
        candidate = _choose_current(sessions)
        candidate_id = candidate.source_id if candidate is not None else None
        processed_session_ids: set[str] = set()

        for s in sorted(sessions, key=lambda x: (x.created_at or now, x.source_id)):
            existing = await db.get(AgentSession, s.source_id)
            if existing is not None:
                if (
                    existing.user_id != s.user_id
                    or existing.novel_id != s.novel_id
                    or existing.thread_key != s.thread_key
                ):
                    for unit in s.units:
                        _add_unfinished(
                            report,
                            kind="session",
                            source_id=s.source_id,
                            reason="session_id_conflict",
                            novel_id=s.novel_id,
                            unit=unit,
                            detail={
                                "existing_user_id": existing.user_id,
                                "existing_novel_id": existing.novel_id,
                                "existing_thread_key": existing.thread_key,
                            },
                        )
                    continue
                _bump(report, "skipped", "sessions", s.novel_id)
                if existing.cleared_at is not None:
                    # 清空墓碑语义：不复活已清空的归档会话。
                    for unit in s.units:
                        if _resolve_pending(pending_index, unit, now):
                            report.pending_resolved += 1
                    continue
                processed_session_ids.add(s.source_id)
                await _import_session_content(
                    db,
                    session_row=existing,
                    s=s,
                    report=report,
                    now=now,
                )
                for unit in s.units:
                    if _resolve_pending(pending_index, unit, now):
                        report.pending_resolved += 1
                imported_grant_sessions.setdefault(novel_id, []).append(s)
                continue

            will_be_current = (
                preexisting_current is None and s.source_id == candidate_id
            )
            row = await repo.create_session(
                db,
                user_id=user_id,
                novel_id=novel_id,
                thread_key=thread_key,
                session_id=s.source_id,
                page_cursor=s.page_cursor,
                make_current=False,
                now=s.created_at or now,
            )
            row.archived_at = None if will_be_current else (s.created_at or now)
            await db.flush()
            processed_session_ids.add(s.source_id)
            _bump(report, "imported", "sessions", novel_id)
            await _import_session_content(
                db,
                session_row=row,
                s=s,
                report=report,
                now=now,
            )
            for unit in s.units:
                if _resolve_pending(pending_index, unit, now):
                    report.pending_resolved += 1
            imported_grant_sessions.setdefault(novel_id, []).append(s)

        if preexisting_current is None and processed_session_ids:
            eligible = [s for s in sessions if s.source_id in processed_session_ids]
            chosen = _choose_current(eligible)
            candidate_id = chosen.source_id if chosen is not None else None
        if preexisting_current is None and candidate_id is not None:
            candidate_row = await db.get(AgentSession, candidate_id)
            if (
                candidate_row is not None
                and candidate_row.cleared_at is None
                and candidate_row.user_id == user_id
                and candidate_row.novel_id == novel_id
                and candidate_row.thread_key == thread_key
            ):
                await repo.switch_current_session(
                    db,
                    user_id=user_id,
                    novel_id=novel_id,
                    thread_key=thread_key,
                    session_id=candidate_id,
                    expected_current_session_id=None,
                    now=now,
                )

    # 旧 grants 取全书最严格值（同书全部线程的相关会话一起算）。
    for novel_id, sessions in imported_grant_sessions.items():
        await _import_grants(
            db,
            user_id=user_id,
            novel_id=novel_id,
            sessions=sessions,
            report=report,
            now=now,
        )

    # 5) 旧孤儿 message（无 session 归属）：不写孤儿行，记未完成 + manifest。
    if snapshot.orphan_messages:
        keys: set[str] = set()
        for msg in snapshot.orphan_messages:
            for rep in _gate_representations(
                _normalize_message(msg, session_id="", order=0)
            ):
                if rep.gate_key in keys:
                    continue
                keys.add(rep.gate_key)
                _add_unfinished(
                    report,
                    kind="approval",
                    source_id=rep.gate_key,
                    reason=PENDING_REASON_ORPHAN_MESSAGE,
                    novel_id=str(msg.get("novel_id") or "") or None,
                    unit=snapshot.orphan_unit,
                    detail={"message_id": str(msg.get("id") or "")},
                )
        if snapshot.orphan_unit is not None:
            _add_pending(
                report,
                unit=snapshot.orphan_unit,
                source_id=str(snapshot.orphan_unit.source_path),
                kind="message",
                novel_id=None,
                reason=PENDING_REASON_ORPHAN_MESSAGE,
            )
            _mark_pending(
                db,
                pending_index,
                user_id=user_id,
                unit=snapshot.orphan_unit,
                novel_id=None,
                reason=PENDING_REASON_ORPHAN_MESSAGE,
                now=now,
            )

    # 6) decisions（旧决策文件 + 旧 DB book_decisions 按 id 去重/合并）。
    await _import_decisions(
        db,
        user_id=user_id,
        snapshot=snapshot,
        novel_cache=novel_cache,
        report=report,
        pending_index=pending_index,
        now=now,
    )

    if report.adopted_at_fallback:
        report.notes.append(
            f"旧 adopted 卡缺采纳时间 {report.adopted_at_fallback} 张：adopted_at 取该消息 created_at"
        )
    await db.flush()


def _resolve_extra_paths(
    sessions_root: Any,
    decisions_root: Any,
) -> tuple[Path | None, Path | None]:
    if sessions_root is None or decisions_root is None:
        try:
            from config import DATA_ROOT
        except Exception:  # pragma: no cover - 配置模块在测试/嵌入场景缺失
            DATA_ROOT = None
        if sessions_root is None and DATA_ROOT is not None:
            sessions_root = Path(DATA_ROOT) / "sessions"
        if decisions_root is None and DATA_ROOT is not None:
            decisions_root = Path(DATA_ROOT) / "decisions"
    return (
        Path(sessions_root) if sessions_root is not None else None,
        Path(decisions_root) if decisions_root is not None else None,
    )


async def import_legacy_assistant_data(
    db: AsyncSession,
    *,
    user_id: str,
    sessions_root: Any = None,
    decisions_root: Any = None,
    legacy_db_path: Any = None,
    legacy_version: str | None = None,
    target_version: str | None = None,
    verify_source_snapshot: bool = True,
) -> LegacyAssistantImportReport:
    """旧助手数据一次性导入的新表入口。

    参数：
      db: 目标库 AsyncSession（不 commit；所有写入随调用方事务）。
      user_id: 本次迁移账号；旧源 ``user_id`` 不匹配的记录不导入。
      sessions_root / decisions_root: 旧 ``DATA_ROOT/sessions`` /
        ``DATA_ROOT/decisions``；不传时惰性读 ``config.DATA_ROOT``。
      legacy_db_path: 旧版本 SQLite 文件路径；不存在/未传视为无 legacy DB。
      legacy_version / target_version: 透传进结果，供 3.2a 记录版本标识。
      verify_source_snapshot: 结束时重读源并比对 fingerprint；若源在导入期间
        变化，抛 :class:`LegacySourceChangedError`（本次 SAVEPOINT 已回滚）。

    返回 :class:`LegacyAssistantImportReport`；重复调用不新增重复行。
    源文件/旧库始终只读、不删除。
    """
    if not isinstance(user_id, str) or not user_id:
        raise ValueError("user_id 必填")
    now = _utcnow()
    sessions_path, decisions_path = _resolve_extra_paths(sessions_root, decisions_root)
    legacy_path = Path(legacy_db_path) if legacy_db_path is not None else None

    snapshot = _load_sources(
        sessions_root=sessions_path,
        decisions_root=decisions_path,
        legacy_db_path=legacy_path,
    )

    report = LegacyAssistantImportReport(
        user_id=user_id,
        source_counts=dict(snapshot.source_counts),
        imported=_init_counts(),
        skipped=_init_counts(),
        deduped={
            "sessions": 0,
            "messages": 0,
            "decisions": 0,
            "approvals": 0,
        },
        by_novel={},
        source_markers=list(snapshot.source_markers),
        source_fingerprint=snapshot.fingerprint,
        legacy_version=legacy_version,
        target_version=target_version,
        warnings=list(snapshot.warnings),
        errors=list(snapshot.errors),
    )

    if (
        not snapshot.session_units
        and not snapshot.decision_sources
        and not snapshot.orphan_messages
    ):
        return report

    async with db.begin_nested():
        await _import_snapshot(
            db,
            user_id=user_id,
            snapshot=snapshot,
            report=report,
            now=now,
        )
        if verify_source_snapshot:
            check = _load_sources(
                sessions_root=sessions_path,
                decisions_root=decisions_path,
                legacy_db_path=legacy_path,
            )
            if check.fingerprint != snapshot.fingerprint:
                raise LegacySourceChangedError(
                    "旧助手源在导入期间发生变化，请回滚后重试"
                )
    return report
