"""c-agent-kb-memory 3.4：正文生成写作规矩注入的受限上下文来源快照。

复用 agent_context_sources 的字段口径（revision / text_hash / content_ref /
受限加密渲染快照）但不伪造 session/request：正文生成不是 agent run，故落
writing_context_snapshots（按 novel/chapter 归属；读取需另经书主权校验）。
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models.assistant import WritingContextSnapshot

SOURCE_WRITING_RULES = "writing_rules"


def _utc_naive(value: datetime | None = None) -> datetime:
    if value is None:
        return datetime.now(UTC).replace(tzinfo=None)
    if value.tzinfo is not None:
        return value.astimezone(UTC).replace(tzinfo=None)
    return value


async def record_writing_context_snapshot(
    db: AsyncSession,
    *,
    novel_id: str,
    chapter_ref: str,
    rendered_text: str,
    content_ref: dict[str, Any] | None = None,
    omitted_count: int = 0,
    budget: int = 0,
    now: datetime | None = None,
) -> WritingContextSnapshot:
    """写一条正文写作规矩来源行（只 flush，调用方决定 commit）。"""
    from assistant.agent_context_source_service import (
        RENDERED_TEXT_MAX_CHARS,
        hash_context_text,
        source_revision,
    )

    text = str(rendered_text or "")
    revision = source_revision(text)
    snapshot = text[:RENDERED_TEXT_MAX_CHARS]
    try:
        from api_configs.crypto import encrypt_sensitive_text

        encrypted = encrypt_sensitive_text(snapshot)
    except Exception:  # noqa: BLE001 — 快照加密不可用不阻断正文生成，回放诚实降级
        encrypted = None
    ref = dict(content_ref or {})
    ref.setdefault("entity_type", "book_memory_section")
    ref.setdefault("entity_id", str(novel_id))
    ref.setdefault("field", "writing_rules")
    ref["version"] = revision
    ref.setdefault("scope", "chapter_body")
    row = WritingContextSnapshot(
        id=uuid.uuid4().hex,
        novel_id=str(novel_id),
        chapter_ref=str(chapter_ref or ""),
        source=SOURCE_WRITING_RULES,
        revision=revision,
        text_hash=hash_context_text(text),
        content_ref_json=json.dumps(ref, ensure_ascii=False, sort_keys=True),
        rendered_text_encrypted=encrypted,
        rendered_text_bytes=len(snapshot.encode("utf-8")),
        omitted_count=int(omitted_count or 0),
        budget=int(budget or 0),
        created_at=_utc_naive(now),
    )
    db.add(row)
    await db.flush()
    return row


async def list_writing_context_snapshots(
    db: AsyncSession,
    *,
    novel_id: str,
    chapter_ref: str | None = None,
    limit: int = 20,
) -> list[WritingContextSnapshot]:
    """最近 N 条正文来源快照（调用方先校验 Novel owner）。"""
    stmt = select(WritingContextSnapshot).where(
        WritingContextSnapshot.novel_id == str(novel_id)
    )
    if chapter_ref is not None:
        stmt = stmt.where(WritingContextSnapshot.chapter_ref == str(chapter_ref))
    stmt = stmt.order_by(
        WritingContextSnapshot.created_at.desc(),
        WritingContextSnapshot.id.desc(),
    ).limit(max(1, min(int(limit or 20), 100)))
    return list((await db.scalars(stmt)).all())


def writing_context_snapshot_to_dict(
    row: WritingContextSnapshot, *, include_text: bool = False
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": row.id,
        "novel_id": row.novel_id,
        "chapter_ref": row.chapter_ref,
        "source": row.source,
        "revision": row.revision,
        "text_hash": row.text_hash,
        "content_ref": json.loads(row.content_ref_json or "{}"),
        "rendered_text_bytes": int(row.rendered_text_bytes or 0),
        "omitted_count": int(row.omitted_count or 0),
        "budget": int(row.budget or 0),
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }
    if include_text:
        try:
            from api_configs.crypto import decrypt_sensitive_text

            out["rendered_text"] = (
                decrypt_sensitive_text(row.rendered_text_encrypted)
                if row.rendered_text_encrypted is not None
                else None
            )
        except Exception:  # noqa: BLE001
            out["rendered_text"] = None
    return out


def decrypt_writing_context_snapshot(row: WritingContextSnapshot) -> str | None:
    if row.rendered_text_encrypted is None:
        return None
    try:
        from api_configs.crypto import decrypt_sensitive_text

        return decrypt_sensitive_text(row.rendered_text_encrypted)
    except Exception:  # noqa: BLE001
        return None


__all__ = [
    "SOURCE_WRITING_RULES",
    "decrypt_writing_context_snapshot",
    "list_writing_context_snapshots",
    "record_writing_context_snapshot",
    "writing_context_snapshot_to_dict",
]
