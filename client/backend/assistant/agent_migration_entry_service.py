"""c-agent-runtime-sqlite 3.2 —— 旧数据迁移入口的助手数据集成。

本模块把三块（作品/模型配置/角色库）迁移与 3.1 的
:func:`assistant.agent_importer.import_legacy_assistant_data` / 3.2a 的
``agent_migration_records`` 串起来。它**不是**新的迁移触发入口：没有 HTTP 路由、
不会自动迁移/自动补迁；只由既有 ``migration.router`` 的 start 流程显式调用。

边界（与 db-generation / assistant-storage 规格对应）：

- 旧助手源＝``DATA_ROOT/sessions`` / ``DATA_ROOT/decisions`` 下的 JSONL，以及候选旧
  数据库里的 ``assistant_sessions`` / ``assistant_messages`` / ``book_decisions``。
  源只读，本模块不删除任何旧文件。
- 每次尝试先提交一行 ``in_progress`` 记录（让 status/历史查询能看见），import 与
  终态落定在同一事务里完成；失败时把 ``failed`` + 可读 ``error_message`` 落定，
  不覆盖历史记录。``retry_of_record_id`` 指向最近一次可重试（或中断）的记录。
- 计数一律取 importer 报告的**真实新增**，不把已存在/跳过/待迁算作导入。
  书未迁入由 importer 记入 pending（unfinished_json 中 ``category=pending``）。
- 记录按账号永久可读：读取只查 ``agent_migration_records``/``agent_migration_pending``，
  **不读** ``migration.snoozed`` / ``migration.receipt_acked`` / ``migration.dismissed``，
  所以提醒抑制/已阅收起不影响告知区与迁移记录。
- 未迁移（没有记录）由无记录推导为 ``not_migrated``，绝不伪造成功；是否还有旧
  源由本模块的只读探测给出（``has_legacy_data`` / ``sources``）。
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any
from urllib.parse import quote

from assistant import agent_migration_record_service as records
from assistant.agent_importer import (
    LegacyAssistantImportReport,
    LegacySourceChangedError,
    import_legacy_assistant_data,
)

logger = logging.getLogger("migration")

#: 旧 DB 里属于助手域的源表（只读探测用；是否搬走由 3.3 的排除登记决定）。
ASSISTANT_SOURCE_TABLES = (
    "assistant_sessions",
    "assistant_messages",
    "book_decisions",
)

#: 列表型来源明细的返回上限（只读展示用，完整计数仍给真值）。
SOURCE_FILE_LIST_CAP = 50

_SOURCE_JSONL = "jsonl"
_SOURCE_LEGACY_DB = "legacy_db"

#: 「助手迁移已完成、源可以被清理」的状态：其余任何状态（含进行中/失败/待补迁）
#: 都表示旧源仍被需要，-cleaning 白名单必须保守拒绝。
_COMPLETE_STATUSES = frozenset({records.STATUS_SUCCEEDED, records.STATUS_NO_LEGACY_DATA})


# ── 旧源只读探测 ────────────────────────────────────────────────────


def _jsonl_files(root: Path, *, recursive: bool) -> list[str]:
    if not root.is_dir():
        return []
    try:
        iterator = root.rglob("*.jsonl") if recursive else root.glob("*.jsonl")
        return sorted(
            p.relative_to(root).as_posix() for p in iterator if p.is_file()
        )
    except OSError:
        return []


def _probe_jsonl(data_root: Path) -> dict[str, Any]:
    session_files = _jsonl_files(Path(data_root) / "sessions", recursive=True)
    decision_files = _jsonl_files(Path(data_root) / "decisions", recursive=False)
    return {
        "present": bool(session_files or decision_files),
        "session_file_count": len(session_files),
        "decision_file_count": len(decision_files),
        "session_files": session_files[:SOURCE_FILE_LIST_CAP],
        "decision_files": decision_files[:SOURCE_FILE_LIST_CAP],
    }


def probe_legacy_db(path: Path) -> dict[str, Any]:
    """只读探测一个候选旧库里的助手源表（不写源、不抛）。"""
    item: dict[str, Any] = {
        "filename": path.name,
        "present": path.exists(),
        "readable": False,
        "has_assistant_data": False,
        "assistant_tables": [],
        "session_count": 0,
        "message_count": 0,
        "decision_count": 0,
    }
    if not path.exists():
        return item
    try:
        uri = f"file:{quote(str(path.resolve()))}?mode=ro"
        con = sqlite3.connect(uri, uri=True, timeout=3)
    except sqlite3.Error as exc:
        item["error"] = str(exc)
        return item
    try:
        tables = {
            str(row[0])
            for row in con.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        item["readable"] = True
        present_tables = [t for t in ASSISTANT_SOURCE_TABLES if t in tables]
        item["assistant_tables"] = present_tables
        for table, key in (
            ("assistant_sessions", "session_count"),
            ("assistant_messages", "message_count"),
            ("book_decisions", "decision_count"),
        ):
            if table not in tables:
                continue
            try:
                item[key] = int(
                    con.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0] or 0
                )
            except sqlite3.Error:
                item[key] = 0
        item["has_assistant_data"] = bool(
            item["session_count"] or item["message_count"] or item["decision_count"]
        )
    except sqlite3.Error as exc:
        item["error"] = str(exc)
    finally:
        try:
            con.close()
        except sqlite3.Error:
            pass
    return item


def _default_legacy_db_filenames(data_root: Path) -> list[str]:
    """没有候选清单时的兜底：DATA_ROOT 顶层的旧库文件（不含活跃库名本身）。

    活跃库没有旧 ``assistant_sessions`` 表（新表统一 ``agent_*``），即便扫到也不会
    被报告为旧助手数据源；这里仍按文件名尽量避开，减少无谓读取。
    """
    try:
        root = Path(data_root)
        if not root.is_dir():
            return []
        try:
            from config import DATABASE_URL

            active_name = Path(DATABASE_URL.split("///")[-1]).name
        except Exception:  # pragma: no cover - 配置缺失时退化为不过滤
            active_name = ""
        return sorted(
            p.name
            for p in root.glob("*.db")
            if p.is_file() and p.name != active_name
        )
    except OSError:
        return []


def probe_assistant_sources(
    data_root: Path,
    legacy_db_filenames: Iterable[str] | None = None,
) -> dict[str, Any]:
    """旧助手源只读探测（告知区/永久记录读模型共用）。

    返回的 ``present`` 为「存在任一旧助手源」：JSONL 文件存在或任一旧库的助手表
    有数据。旧的 DB 源只列包含助手表结构的库（``has_assistant_data`` 指示是否有行），
    不含助手表的旧库不算助手数据源。
    """
    root = Path(data_root)
    jsonl = _probe_jsonl(root)
    if legacy_db_filenames is None:
        names = _default_legacy_db_filenames(root)
    else:
        names = list(dict.fromkeys(str(n) for n in legacy_db_filenames if n))
    legacy_dbs = []
    for name in names:
        if not name or "/" in name or "\\" in name:
            continue
        probe = probe_legacy_db(root / name)
        if probe["assistant_tables"] or probe["has_assistant_data"]:
            legacy_dbs.append(probe)
    markers: list[str] = []
    if jsonl["present"]:
        markers.append(_SOURCE_JSONL)
    if any(db["has_assistant_data"] for db in legacy_dbs):
        markers.append(_SOURCE_LEGACY_DB)
    return {
        "present": bool(jsonl["present"] or any(
            db["has_assistant_data"] for db in legacy_dbs
        )),
        "markers": markers,
        "jsonl": jsonl,
        "legacy_db": legacy_dbs,
    }


# ── 永久读取读模型 ──────────────────────────────────────────────────


def record_view(record: Any) -> dict[str, Any]:
    """``record_to_dict`` + 未完成项原文 + 是否可重试。"""
    data = records.record_to_dict(record)
    data["unfinished_json"] = record.unfinished_json
    data["retryable"] = bool(record.status in records.RETRYABLE_STATUSES)
    return data


def empty_summary(
    user_id: str | None, sources: dict[str, Any], *, read_error: str | None = None
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "user_id": user_id,
        "state": records.STATE_NOT_MIGRATED,
        "status": records.STATE_NOT_MIGRATED,
        "has_records": False,
        "total": 0,
        "latest": None,
        "records": [],
        "has_legacy_data": bool(sources.get("present")),
        "sources": sources,
        "retryable": False,
        "legacy_version": None,
        "target_version": None,
        "source_retained": None,
        "unfinished_count": 0,
        "unfinished": [],
        "unfinished_json": "[]",
        "error_message": None,
    }
    if read_error is not None:
        out["read_error"] = read_error
    return out


def summary_payload(
    summary: Any,
    sources: dict[str, Any],
    *,
    include_records: bool = True,
) -> dict[str, Any]:
    """把 ``MigrationSummary`` 转成稳定 JSON 视图（字段与 3.2b 契约一致）。"""
    latest = summary.latest if summary is not None else None
    latest_view = record_view(latest) if latest is not None else None
    state = (
        summary.state if summary is not None else records.STATE_NOT_MIGRATED
    )
    payload: dict[str, Any] = {
        "user_id": summary.user_id if summary is not None else None,
        "state": state,
        "status": state,
        "has_records": bool(summary.has_records) if summary is not None else False,
        "total": int(summary.total) if summary is not None else 0,
        "latest": latest_view,
        "has_legacy_data": bool(sources.get("present")),
        "sources": sources,
        "retryable": bool(
            latest is not None and latest.status in records.RETRYABLE_STATUSES
        ),
        "legacy_version": latest.legacy_version if latest is not None else None,
        "target_version": latest.target_version if latest is not None else None,
        "source_retained": (
            bool(latest.source_retained) if latest is not None else None
        ),
        "unfinished_count": latest.unfinished_count if latest is not None else 0,
        "unfinished": latest_view["unfinished"] if latest_view is not None else [],
        "unfinished_json": latest.unfinished_json if latest is not None else "[]",
        "error_message": latest.error_message if latest is not None else None,
    }
    if include_records:
        payload["records"] = [
            record_view(row) for row in (summary.records if summary else [])
        ]
    else:
        payload["records"] = []
    return payload


async def read_assistant_summary(
    user_id: str | None,
    *,
    data_root: Path,
    legacy_db_filenames: Iterable[str] | None = None,
    sources: dict[str, Any] | None = None,
    include_records: bool = True,
) -> dict[str, Any]:
    """按账号读取助手迁移告知/结果/历次记录（永久可读，不受提醒偏好影响）。

    ``user_id`` 为空（未登录/未识别账号）时只返回源探测与
    ``state=not_migrated``，不读也不泄露任何账号的记录。
    """
    if sources is None:
        sources = await asyncio.to_thread(
            probe_assistant_sources, Path(data_root), legacy_db_filenames
        )
    if not user_id:
        return empty_summary(None, sources)
    try:
        from db import async_session

        async with async_session() as db:
            summary = await records.read_migration_history(db, user_id=user_id)
    except Exception as exc:  # noqa: BLE001 — 读失败不伪造成功，降级为未迁移+错误
        logger.warning(
            "event=assistant_migration_history_read_failed user=%s error=%s",
            user_id,
            exc,
        )
        return empty_summary(user_id, sources, read_error=str(exc))
    return summary_payload(summary, sources, include_records=include_records)


# ── 一次迁移尝试（由 migration.router 的既有 start 调用）───────────────


def _readable_error(exc: BaseException) -> str:
    text = str(exc).strip()
    if isinstance(exc, LegacySourceChangedError):
        return text or "旧助手源在导入期间发生变化，请重试"
    if not text:
        text = exc.__class__.__name__
    return f"{exc.__class__.__name__}: {text}"[:1000]


def _retry_reference(latest: Any) -> str | None:
    """仅把最近一条可重试/中断的记录作为重试关联（成功后的再次迁移不冒称重试）。"""
    if latest is None:
        return None
    if latest.status in records.RETRYABLE_STATUSES or latest.status == records.STATUS_IN_PROGRESS:
        return latest.id
    return None


async def run_assistant_migration_attempt(
    *,
    user_id: str,
    data_root: Path,
    source_filename: str,
    legacy_version: str | None = None,
    target_version: str | None = None,
    on_start: Callable[[dict[str, Any]], None] | None = None,
) -> tuple[dict[str, Any], LegacyAssistantImportReport | None]:
    """执行一次助手迁移尝试并落 ``agent_migration_records`` 终态。

    - 先写并提交 ``in_progress`` 记录（调用方可在 status 里看到迁移中）。
    - import 与终态落定在同一事务边界内：成功用报告映射真实计数/未完成项；
      抛异常（如源在导入期间变化）则落 ``failed`` + 可读原因，源保留。
    - 返回 ``(record_view, import_report_or_None)``。调用方负责确保异常不会向上
      影响三块迁移结果。
    """
    from db import async_session

    root = Path(data_root)
    legacy_db_path = root / source_filename
    report: LegacyAssistantImportReport | None = None
    async with async_session() as db:
        latest = await records.get_latest_record(db, user_id=user_id)
        retry_of = _retry_reference(latest)
        record = await records.start_attempt(
            db,
            user_id=user_id,
            retry_of_record_id=retry_of,
            legacy_version=legacy_version,
            target_version=target_version,
        )
        await db.commit()
        record_id = record.id
        if on_start is not None:
            try:
                on_start(record_view(record))
            except Exception:  # noqa: BLE001 — 进度回调失败不阻断迁移
                logger.exception("event=assistant_migration_on_start_failed")
        try:
            report = await import_legacy_assistant_data(
                db,
                user_id=user_id,
                sessions_root=root / "sessions",
                decisions_root=root / "decisions",
                legacy_db_path=legacy_db_path,
                legacy_version=legacy_version,
                target_version=target_version,
            )
            record = await records.complete_attempt_from_report(
                db,
                record_id=record_id,
                user_id=user_id,
                report=report,
            )
            await db.commit()
            return record_view(record), report
        except Exception as exc:  # noqa: BLE001 — 助手失败不阻塞三块
            logger.warning(
                "event=assistant_migration_attempt_failed user=%s record=%s error=%s",
                user_id,
                record_id,
                exc,
            )
            await db.rollback()
            try:
                sources = probe_assistant_sources(root, [source_filename])
                record = await records.complete_attempt(
                    db,
                    record_id=record_id,
                    user_id=user_id,
                    status=records.STATUS_FAILED,
                    error_message=_readable_error(exc),
                    source_retained=bool(sources.get("present")),
                )
                await db.commit()
                return record_view(record), None
            except Exception:  # noqa: BLE001 — 落失败记录也失败时保留 in_progress 原样
                logger.exception(
                    "event=assistant_migration_attempt_finalize_failed record=%s",
                    record_id,
                )
                await db.rollback()
                raise


# ── 清理门槛（旧源校验通过前不删；助手未完成/待补迁时保留源） ─────────


async def assistant_migration_blocks_cleanup(
    user_id: str | None,
    *,
    data_root: Path,
    legacy_db_filenames: Iterable[str] | None = None,
) -> bool:
    """旧源清理/归档是否应被助手迁移状态拦住。

    - 有记录：最新终态不是 ``succeeded`` / ``no_legacy_data`` → 拦（失败/部分失败/
      待补迁/进行中都不删旧源；重试通过后才能清理）。
    - 没记录：若探测到旧助手源（JSONL 或旧库助手表有数据）→ 拦（不能在三块
      迁移的成功白名单里把还没做助手迁移的旧库删掉）。
    - 无账号时无法做助手迁移：仍有旧助手源 → 拦；无源/无记录 → 不额外拦截。
    """
    sources: dict[str, Any] | None = None
    if user_id:
        try:
            from db import async_session

            async with async_session() as db:
                latest = await records.get_latest_record(db, user_id=user_id)
        except Exception as exc:  # noqa: BLE001 — 查不到状态时保守拦截
            logger.warning(
                "event=assistant_migration_cleanup_gate_read_failed user=%s error=%s",
                user_id,
                exc,
            )
            return True
        if latest is not None:
            return latest.status not in _COMPLETE_STATUSES
    sources = await asyncio.to_thread(
        probe_assistant_sources, Path(data_root), legacy_db_filenames
    )
    return bool(sources.get("present"))
