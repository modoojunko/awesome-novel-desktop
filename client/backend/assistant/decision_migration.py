"""旧决策 JSONL → SQLite ``book_decisions`` 迁移（c-agent-decision-archive）。

``book_decisions`` 是唯一运行时存储；本模块只给两类迁移代码使用：

- 启动时的一次性幂等导入 :func:`migrate_book_decisions`；
- 旧账号数据导入（``agent_importer``）解析 JSONL/旧 DB 的字段。

约定：

- 按 id 幂等去重，已存在（含别的书）的同 id 行绝不覆盖；
- 保留 id / decision / reason / created_at / disabled_at；
- 导入成功的源文件改名为 ``*.jsonl.migrated`` 归档（不删除，内容原样保留）；
- 迁移失败保留源文件供下次启动重试，单文件失败不阻断其它文件。
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from models.assistant import BookDecision

logger = logging.getLogger(__name__)

_VALID_NOVEL_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")


def legacy_decisions_dir(data_root: Path | str | None = None) -> Path:
    """旧 JSONL 所在目录（缺省跟随 config.DATA_ROOT 的当前值）。"""
    if data_root is not None:
        return Path(data_root) / "decisions"
    import config

    return Path(config.DATA_ROOT) / "decisions"


def parse_legacy_timestamp(value: Any) -> datetime | None:
    """旧 JSONL / 旧 DB 时间字符串 → naive UTC datetime（无法解析返回 None）。"""
    if value is None:
        return None
    if isinstance(value, datetime):
        parsed = value
    else:
        raw = str(value).strip()
        if not raw:
            return None
        candidate = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
        parsed = None
        try:
            parsed = datetime.fromisoformat(candidate)
        except ValueError:
            for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
                try:
                    parsed = datetime.strptime(raw, fmt)
                    break
                except ValueError:
                    continue
        if parsed is None:
            return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(UTC).replace(tzinfo=None)
    return parsed


def parse_legacy_disabled_at(value: Any) -> datetime | None:
    """保留旧停用态：空/NULL＝有效；有值但格式未知按当前时刻停用（不丢语义）。"""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    parsed = parse_legacy_timestamp(value)
    if parsed is not None:
        return parsed
    return datetime.now(UTC).replace(tzinfo=None)


def read_legacy_decision_jsonl(path: Path) -> tuple[list[dict[str, Any]], int]:
    """读一份旧决策 JSONL：返回 (带 id 的对象列表, 坏行数)。

    坏行/半行跳过不炸（崩溃残迹容忍，与旧文件档案口径一致）。
    """
    raw = path.read_text(encoding="utf-8")
    rows: list[dict[str, Any]] = []
    bad = 0
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            bad += 1
            continue
        if isinstance(obj, dict) and obj.get("id"):
            rows.append(obj)
        else:
            bad += 1
    return rows, bad


def _decision_kwargs(
    row: dict[str, Any], novel_id: str
) -> dict[str, Any]:
    return {
        "id": str(row.get("id") or ""),
        "novel_id": novel_id,
        "decision": str(row.get("decision") or ""),
        "reason": str(row.get("reason") or ""),
        "created_at": str(row.get("created_at") or ""),
        "disabled_at": parse_legacy_disabled_at(row.get("disabled_at")),
    }


def _retire_source_file(path: Path) -> Path:
    """成功导入后把源文件改名归档（不删除；已有归档则加时间戳避免覆盖）。"""
    target = path.with_name(f"{path.name}.migrated")
    if target.exists():
        target = path.with_name(f"{path.name}.migrated.{int(time.time() * 1000)}")
    os.replace(path, target)
    return target


async def ensure_book_decisions_disabled_at(
    db: AsyncSession | None = None,
) -> bool:
    """幂等列检测：旧 active 库缺 ``disabled_at`` 时就地补列（NULL 默认＝有效）。

    与 ``kb/knowledge_migration.ensure_kb_knowledge_v2`` 同款启动期轻量 DDL；
    正常按版本建库/搬运路径由 ``Base.metadata`` 直接带列，本函数是其兜底。
    返回是否新增了列。
    """
    if db is None:
        from db import async_session

        async with async_session() as session:
            return await ensure_book_decisions_disabled_at(session)
    cols = [
        str(row[1])
        for row in (
            await db.execute(text("PRAGMA table_info(book_decisions)"))
        ).fetchall()
    ]
    if not cols or "disabled_at" in cols:
        return False
    await db.execute(text(
        "ALTER TABLE book_decisions ADD COLUMN disabled_at DATETIME"
    ))
    await db.commit()
    return True


async def migrate_book_decisions(
    *, data_root: Path | str | None = None
) -> dict[str, int]:
    """启动迁移：旧 ``DATA_ROOT/decisions/*.jsonl`` → SQLite ``book_decisions``。

    幂等（按 id 去重）、保留 disabled_at、单文件失败只记 failed 并保留源文件；
    导入成功的文件改名为 ``.jsonl.migrated``（内容保留可人工核对）。
    """
    from db import async_session

    out = {
        "files": 0,
        "migrated": 0,
        "skipped": 0,
        "bad_lines": 0,
        "failed": 0,
    }
    try:
        await ensure_book_decisions_disabled_at()
    except Exception:
        logger.warning("book decision migration: ensure disabled_at failed", exc_info=True)
        out["failed"] += 1
        return out
    root = legacy_decisions_dir(data_root)
    if not root.is_dir():
        return out

    paths = sorted(root.glob("*.jsonl"), key=lambda p: str(p))
    out["files"] = len(paths)
    for path in paths:
        novel_id = path.stem
        if not _VALID_NOVEL_ID.fullmatch(novel_id or ""):
            logger.warning("book decision migration: bad novel_id file=%s", path)
            out["failed"] += 1
            continue
        try:
            rows, bad = read_legacy_decision_jsonl(path)
        except (OSError, UnicodeDecodeError):
            logger.warning("book decision migration: unreadable file=%s", path, exc_info=True)
            out["failed"] += 1
            continue

        inserted = 0
        skipped = bad
        seen: set[str] = set()
        try:
            async with async_session() as db:
                for raw in rows:
                    did = str(raw.get("id") or "").strip()
                    if not did:
                        skipped += 1
                        continue
                    if did in seen:
                        skipped += 1
                        continue
                    seen.add(did)
                    existing = await db.get(BookDecision, did)
                    if existing is not None:
                        skipped += 1
                        continue
                    db.add(BookDecision(**_decision_kwargs(raw, novel_id)))
                    inserted += 1
                await db.commit()
        except Exception:
            logger.warning(
                "book decision migration: write failed file=%s (source kept for retry)",
                path, exc_info=True,
            )
            out["failed"] += 1
            continue

        out["migrated"] += inserted
        out["skipped"] += skipped
        out["bad_lines"] += bad
        try:
            _retire_source_file(path)
        except OSError:
            logger.warning(
                "book decision migration: imported but could not retire file=%s",
                path, exc_info=True,
            )
    return out


__all__ = [
    "ensure_book_decisions_disabled_at",
    "legacy_decisions_dir",
    "migrate_book_decisions",
    "parse_legacy_disabled_at",
    "parse_legacy_timestamp",
    "read_legacy_decision_jsonl",
]
