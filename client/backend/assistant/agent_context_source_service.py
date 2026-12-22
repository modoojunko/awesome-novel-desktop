"""c-agent-context-compaction 1.3/1.5：动态上下文来源的记录与只读回放。

动态上下文（页面/进度/记忆/画像/未保存标记/时间锚等）只拼在当前 user 消息尾部，
不改写稳定 system 前缀。每次主模型请求都会在 ``agent_context_sources`` 落一行
（与 ``request_id`` / ``session_id`` / ``run_id`` 关联），记录：

- ``source``：page / progress / memory / profile / unsaved / time_anchor 等来源；
- ``revision``：内容寻址的短版本（``sha256:`` + 前 16 hex；实体版本同值）；
- ``text_hash``：完整注入文本的 sha256；
- ``content_ref_json``：实体类型/实体 id/版本/字段（瞬时来源 version=null）；
- ``rendered_text_encrypted``：受限长度渲染快照的 Fernet 密文（复用数据库
  ``app_meta.fernet_key``，与 API Key 加密同源）；``rendered_text_bytes`` 是
  UTF-8 明文字节数。

回放严格只读（不把旧来源当当前上下文重新注入）：

1. ``content_ref`` 带 version 且实体仍可重建出相同 text_hash 的文本 →
   ``reconstructed_ref``；
2. 否则解密 ``rendered_text_encrypted`` 且 sha256 与记录一致 →
   ``reconstructed_snapshot``；
3. 两者都不可得 / hash 不符（含快照截断）→ ``not_reconstructable``，带
   ``label = 无法重建（source/revision）``，绝不用今天的当前值补齐。

隐私边界：快照只来自已注入片段的截断（天然不含队列 ``prose_text`` / 本地未保存
草稿字段值）；未保存来源只在 ``content_ref_json.fields`` 保存字段名。渲染快照仅
所属账号可读（所有公开读 helper 都按 session.user_id 校验）。来源行随会话清空 /
删书 / 账号删除的既有清理矩阵删除；压缩不删除来源行（由既有清理/压缩服务保证）。
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from api_configs.crypto import decrypt_sensitive_text, encrypt_sensitive_text
from models.agent_runtime import AgentContextSource, AgentRequest, AgentSession

logger = logging.getLogger(__name__)

#: 单个渲染快照的明文上限（字符）。超过则只加密保存前缀，回放不冒称完整。
RENDERED_TEXT_MAX_CHARS = 4096

#: 来源名（请求级行；测试/快照读可按这些名字过滤）。
SOURCE_PAGE = "page"
SOURCE_PROGRESS = "progress"
SOURCE_MEMORY = "memory"
SOURCE_PROFILE = "profile"
SOURCE_UNSAVED = "unsaved"
SOURCE_TIME_ANCHOR = "time_anchor"
SOURCE_HISTORY_GAP = "history_gap"
SOURCE_TAB = "tab"

STATUS_RECONSTRUCTED_REF = "reconstructed_ref"
STATUS_RECONSTRUCTED_SNAPSHOT = "reconstructed_snapshot"
STATUS_NOT_RECONSTRUCTABLE = "not_reconstructable"

VIA_CONTENT_REF = "content_ref"
VIA_RENDERED_SNAPSHOT = "rendered_snapshot"

NOT_RECONSTRUCTABLE_PREFIX = "无法重建（"


@dataclass(frozen=True)
class ContextSourceDraft:
    """准备写入的一条动态来源（尚未分配 request_id / 未加密）。"""

    source: str
    rendered_text: str
    revision: str = ""
    content_ref: dict[str, Any] | None = None


def hash_context_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def source_revision(text: str) -> str:
    """内容寻址短版本（实体版本与 revision 用同一口径，不猜时间）。"""
    return "sha256:" + hash_context_text(text)[:16]


def make_context_source_draft(
    source: str,
    rendered_text: str,
    *,
    entity_type: str = "",
    entity_id: str = "",
    field: str = "",
    versioned: bool = False,
    extra_ref: Mapping[str, Any] | None = None,
    revision: str | None = None,
) -> ContextSourceDraft:
    """构造来源草稿：revision 默认由内容短哈希派生；content_ref 可带实体版本。"""
    text = str(rendered_text or "")
    rev = str(revision or "") or source_revision(text)
    ref: dict[str, Any] | None = None
    if entity_type:
        ref = {
            "entity_type": str(entity_type),
            "entity_id": str(entity_id or ""),
            "version": rev if versioned else None,
            "field": str(field or ""),
        }
        if extra_ref:
            ref.update(dict(extra_ref))
    return ContextSourceDraft(
        source=str(source), rendered_text=text, revision=rev, content_ref=ref
    )


# ── 各类动态来源的草稿构造（executor 与回放共用字段口径） ─────────────


def page_source_draft(
    rendered_text: str, *, page: str, focus_ref: str = ""
) -> ContextSourceDraft:
    return make_context_source_draft(
        SOURCE_PAGE,
        rendered_text,
        entity_type="page_state",
        entity_id=page,
        field="page_note",
        versioned=False,
        extra_ref={"focus_ref": focus_ref or ""},
    )


def unsaved_source_draft(
    rendered_text: str, *, page: str, fields: Sequence[str]
) -> ContextSourceDraft:
    return make_context_source_draft(
        SOURCE_UNSAVED,
        rendered_text,
        entity_type="page_unsaved",
        entity_id=page,
        field="unsaved_fields",
        versioned=False,
        extra_ref={"fields": [str(x) for x in fields]},
    )


def profile_source_draft(rendered_text: str, *, user_id: str) -> ContextSourceDraft:
    return make_context_source_draft(
        SOURCE_PROFILE,
        rendered_text,
        entity_type="writer_profile",
        entity_id=user_id,
        field="sections_json",
        versioned=True,
    )


def progress_source_draft(rendered_text: str, *, novel_id: str) -> ContextSourceDraft:
    return make_context_source_draft(
        SOURCE_PROGRESS,
        rendered_text,
        entity_type="book_progress",
        entity_id=novel_id,
        field="dynamic_brief",
        versioned=True,
    )


def memory_source_draft(rendered_text: str, *, novel_id: str) -> ContextSourceDraft:
    return make_context_source_draft(
        SOURCE_MEMORY,
        rendered_text,
        entity_type="book_memory_section",
        entity_id=novel_id,
        field="memory_section",
        versioned=True,
    )


def history_gap_source_draft(
    rendered_text: str, *, session_id: str
) -> ContextSourceDraft:
    return make_context_source_draft(
        SOURCE_HISTORY_GAP,
        rendered_text,
        entity_type="history_gap",
        entity_id=session_id,
        field="gap_note",
        versioned=False,
    )


def tab_source_draft(rendered_text: str, *, thread_key: str) -> ContextSourceDraft:
    return make_context_source_draft(
        SOURCE_TAB,
        rendered_text,
        entity_type="thread",
        entity_id=thread_key,
        field="tab_label",
        versioned=False,
    )


def time_anchor_source_draft(rendered_text: str) -> ContextSourceDraft:
    return make_context_source_draft(
        SOURCE_TIME_ANCHOR,
        rendered_text,
        entity_type="time_anchor",
        entity_id="",
        field="latest_reminder",
        versioned=False,
    )


def render_profile_context(sections: Mapping[str, Any]) -> str:
    """与 executor 注入完全同形的作家画像片段（重建路径共用，避免漂移）。"""
    if not sections:
        return ""
    from assistant.tools import _clip

    return (
        "［作家画像（体谅口味、避开雷点）："
        + _clip(json.dumps(dict(sections), ensure_ascii=False), 400)
        + "］"
    )


# ── 请求级写入（由 RunContext 在 lease/fence 事务内调用） ────────────


def _coerce_draft(item: Any) -> ContextSourceDraft | None:
    if isinstance(item, ContextSourceDraft):
        return item if item.rendered_text else None
    if not isinstance(item, Mapping):
        return None
    text = str(item.get("rendered_text") or item.get("text") or "")
    if not text:
        return None
    ref_raw = item.get("content_ref")
    ref = dict(ref_raw) if isinstance(ref_raw, Mapping) else None
    return ContextSourceDraft(
        source=str(item.get("source") or ""),
        rendered_text=text,
        revision=str(item.get("revision") or "") or source_revision(text),
        content_ref=ref,
    )


async def record_context_sources(
    db: AsyncSession,
    *,
    request_id: str,
    session_id: str,
    sources: Sequence[Any],
) -> list[AgentContextSource]:
    """写入请求级 context sources 行（只 flush；事务/lease/fence 由调用方管理）。

    快照超过 ``RENDERED_TEXT_MAX_CHARS`` 时只加密保存前缀；``text_hash`` 始终
    记录完整文本 hash，回放时 hash 不符会显式 not_reconstructable，不谎报完整。
    """
    rows: list[AgentContextSource] = []
    for item in sources or ():
        draft = _coerce_draft(item)
        if draft is None:
            continue
        text = draft.rendered_text
        revision = draft.revision or source_revision(text)
        snapshot = text[:RENDERED_TEXT_MAX_CHARS]
        try:
            encrypted = encrypt_sensitive_text(snapshot)
        except Exception as exc:  # noqa: BLE001 - 加密不可用不阻断模型请求，回放诚实降级
            logger.warning(
                "context source snapshot encrypt failed (source=%s): %s",
                draft.source,
                exc,
            )
            encrypted = None
        ref_json = (
            json.dumps(draft.content_ref, ensure_ascii=False, sort_keys=True)
            if draft.content_ref is not None
            else None
        )
        row = AgentContextSource(
            request_id=request_id,
            session_id=session_id,
            source=draft.source,
            revision=revision,
            text_hash=hash_context_text(text),
            content_ref_json=ref_json,
            rendered_text_encrypted=encrypted,
            rendered_text_bytes=len(snapshot.encode("utf-8")),
        )
        db.add(row)
        rows.append(row)
    if rows:
        await db.flush()
    return rows


# ── 只读查询（全部按 session.user_id 校验，跨账号不可读） ─────────────


def _parse_content_ref(raw: Any) -> dict[str, Any] | None:
    if isinstance(raw, Mapping):
        return dict(raw)
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
        except (TypeError, ValueError):
            return None
        return dict(parsed) if isinstance(parsed, Mapping) else None
    return None


def _created_at_iso(value: Any) -> str | None:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return value.isoformat()
    return str(value) if value else None


async def list_context_sources_for_request(
    db: AsyncSession,
    request_id: str,
    *,
    user_id: str,
    source: str | None = None,
) -> list[AgentContextSource]:
    """按 request 读来源行（仅所属账号）——旧数据坏 content_ref 也原样返回。"""
    stmt = (
        select(AgentContextSource)
        .join(AgentRequest, AgentRequest.id == AgentContextSource.request_id)
        .join(AgentSession, AgentSession.id == AgentContextSource.session_id)
        .where(
            AgentContextSource.request_id == request_id,
            AgentRequest.session_id == AgentContextSource.session_id,
            AgentSession.user_id == user_id,
        )
    )
    if source:
        stmt = stmt.where(AgentContextSource.source == source)
    stmt = stmt.order_by(
        AgentContextSource.created_at.asc(),
        AgentContextSource.source.asc(),
        AgentContextSource.id.asc(),
    )
    return list((await db.scalars(stmt)).all())


async def list_context_sources_for_session(
    db: AsyncSession,
    session_id: str,
    *,
    user_id: str,
    source: str | None = None,
    request_id: str | None = None,
) -> list[AgentContextSource]:
    """按 session 读来源行（仅所属账号；可按 source / request 过滤）。"""
    stmt = (
        select(AgentContextSource)
        .join(AgentSession, AgentSession.id == AgentContextSource.session_id)
        .where(
            AgentContextSource.session_id == session_id,
            AgentSession.user_id == user_id,
        )
    )
    if source:
        stmt = stmt.where(AgentContextSource.source == source)
    if request_id:
        stmt = stmt.where(AgentContextSource.request_id == request_id)
    stmt = stmt.order_by(
        AgentContextSource.created_at.asc(),
        AgentContextSource.source.asc(),
        AgentContextSource.id.asc(),
    )
    return list((await db.scalars(stmt)).all())


async def _owned_request_session(
    db: AsyncSession, request_id: str, user_id: str
) -> tuple[AgentRequest, AgentSession] | None:
    row = (
        await db.execute(
            select(AgentRequest, AgentSession)
            .join(AgentSession, AgentSession.id == AgentRequest.session_id)
            .where(
                AgentRequest.id == request_id,
                AgentSession.user_id == user_id,
            )
        )
    ).first()
    if row is None:
        return None
    return row[0], row[1]


async def _owned_novel(db: AsyncSession, novel_id: str, user_id: str) -> Any | None:
    from models.project import Novel

    return await db.scalar(
        select(Novel).where(Novel.id == novel_id, Novel.user_id == user_id)
    )


# ── 只读重建：content_ref → rendered snapshot → not_reconstructable ────


async def _rebuild_from_content_ref(
    db: AsyncSession,
    ref: Mapping[str, Any],
    *,
    user_id: str,
    novel_id: str,
) -> str | None:
    entity_type = str(ref.get("entity_type") or ref.get("type") or "")
    entity_id = str(ref.get("entity_id") or ref.get("id") or "")
    version = ref.get("version")
    if version in (None, ""):
        return None
    if entity_type in ("book_memory_section", "book_progress"):
        if entity_id != novel_id:
            return None
        novel = await _owned_novel(db, novel_id, user_id)
        if novel is None:
            return None
        if entity_type == "book_memory_section":
            from assistant.memory import load_book_memory_section

            return await load_book_memory_section(db, novel_id)
        from assistant.context import build_book_brief_parts

        _stable, dynamic = await build_book_brief_parts(novel, db)
        return dynamic
    if entity_type == "writer_profile":
        if entity_id != user_id:
            return None
        from models.assistant import WriterProfile

        row = await db.scalar(
            select(WriterProfile).where(WriterProfile.user_id == user_id)
        )
        if row is None:
            return None
        try:
            sections = json.loads(row.sections_json or "{}")
        except (TypeError, ValueError):
            return None
        if not isinstance(sections, dict) or not sections:
            return None
        return render_profile_context(sections)
    return None


def _not_reconstructable_label(row: AgentContextSource) -> str:
    return f"{NOT_RECONSTRUCTABLE_PREFIX}{row.source or ''}/{row.revision or ''}）"


async def _reconstruct_row(
    db: AsyncSession,
    row: AgentContextSource,
    *,
    user_id: str,
    novel_id: str,
) -> dict[str, Any]:
    ref = _parse_content_ref(row.content_ref_json)
    text_hash = str(row.text_hash or "")
    ref_reason: str | None = None
    if ref is None:
        ref_reason = "content_ref_missing"
    elif ref.get("version") in (None, ""):
        ref_reason = "content_ref_version_missing"
    else:
        try:
            text = await _rebuild_from_content_ref(
                db, ref, user_id=user_id, novel_id=novel_id
            )
        except Exception as exc:  # noqa: BLE001 - 回放失败降级，不炸 snapshot
            logger.warning("context source content_ref rebuild failed: %s", exc)
            text = None
        if text is not None and text_hash and hash_context_text(text) == text_hash:
            return _reconstructed_result(
                row, ref, text, STATUS_RECONSTRUCTED_REF, VIA_CONTENT_REF
            )
        ref_reason = (
            "content_ref_entity_missing"
            if text is None
            else "content_ref_hash_mismatch"
        )

    snapshot_reason = "rendered_snapshot_missing"
    if row.rendered_text_encrypted:
        snapshot = decrypt_sensitive_text(row.rendered_text_encrypted)
        if snapshot is None:
            snapshot_reason = "rendered_snapshot_decrypt_failed"
        elif text_hash and hash_context_text(snapshot) == text_hash:
            return _reconstructed_result(
                row,
                ref,
                snapshot,
                STATUS_RECONSTRUCTED_SNAPSHOT,
                VIA_RENDERED_SNAPSHOT,
            )
        else:
            snapshot_reason = (
                "rendered_snapshot_truncated"
                if len(snapshot) >= RENDERED_TEXT_MAX_CHARS
                else "rendered_snapshot_hash_mismatch"
            )
    return {
        **_row_base(row, ref),
        "status": STATUS_NOT_RECONSTRUCTABLE,
        "reconstructed": False,
        "exact": False,
        "via": None,
        "text": None,
        "reason": f"{ref_reason}; {snapshot_reason}",
        "label": _not_reconstructable_label(row),
    }


def _row_base(row: AgentContextSource, ref: Mapping[str, Any] | None) -> dict[str, Any]:
    return {
        "id": row.id,
        "request_id": row.request_id,
        "session_id": row.session_id,
        "source": row.source,
        "revision": row.revision,
        "text_hash": row.text_hash,
        "content_ref": dict(ref) if ref is not None else None,
        "rendered_text_bytes": int(row.rendered_text_bytes or 0),
        "created_at": _created_at_iso(getattr(row, "created_at", None)),
    }


def _reconstructed_result(
    row: AgentContextSource,
    ref: Mapping[str, Any] | None,
    text: str,
    status: str,
    via: str,
) -> dict[str, Any]:
    return {
        **_row_base(row, ref),
        "status": status,
        "reconstructed": True,
        "exact": True,
        "via": via,
        "text": text,
        "reason": None,
        "label": None,
    }


async def reconstruct_context_source(
    db: AsyncSession,
    row: AgentContextSource,
    *,
    user_id: str,
    novel_id: str,
) -> dict[str, Any]:
    """只读重建一条来源（先校验所属账号/书，再 ref → snapshot → 缺失标注）。"""
    owner = await db.scalar(
        select(AgentSession.id).where(
            AgentSession.id == row.session_id, AgentSession.user_id == user_id
        )
    )
    if owner is None:
        # 不泄漏跨账号行存在性：与"不可得"同一形状，但绝不读取内容。
        return {
            "id": row.id,
            "request_id": row.request_id,
            "session_id": row.session_id,
            "source": row.source,
            "revision": row.revision,
            "text_hash": row.text_hash,
            "content_ref": None,
            "rendered_text_bytes": 0,
            "created_at": None,
            "status": STATUS_NOT_RECONSTRUCTABLE,
            "reconstructed": False,
            "exact": False,
            "via": None,
            "text": None,
            "reason": "not_visible",
            "label": _not_reconstructable_label(row),
        }
    return await _reconstruct_row(db, row, user_id=user_id, novel_id=novel_id)


async def replay_context_sources_for_request(
    db: AsyncSession,
    request_id: str,
    *,
    user_id: str,
    source: str | None = None,
) -> list[dict[str, Any]]:
    """回放某次请求的动态来源（属于该账号才可读；三种路径见模块 docstring）。"""
    owned = await _owned_request_session(db, request_id, user_id)
    if owned is None:
        return []
    _request, session = owned
    rows = await list_context_sources_for_request(
        db, request_id, user_id=user_id, source=source
    )
    return [
        await _reconstruct_row(db, row, user_id=user_id, novel_id=session.novel_id)
        for row in rows
    ]


async def latest_context_sources_snapshot(
    db: AsyncSession,
    *,
    session_id: str,
    user_id: str,
    source: str | None = None,
) -> dict[str, Any] | None:
    """snapshot 用：取本会话最近一条带来源的请求，回放其 sources。

    最近请求优先按最新 ``assistant.attempt_started`` 事件的 attempt_id 定位
    （同秒创建多条请求时也不靠随机 UUID 排序）；无事件（旧数据/手建种子）回退
    ``AgentRequest.created_at DESC``。来源行/快照只在所属账号可读；没有任何
    来源行时返回 None。
    """
    from models.agent_runtime import AgentEvent

    latest_event = await db.scalar(
        select(AgentEvent)
        .where(
            AgentEvent.session_id == session_id,
            AgentEvent.type == "assistant.attempt_started",
        )
        .order_by(AgentEvent.session_seq.desc())
        .limit(1)
    )
    if latest_event is not None:
        try:
            event_payload = json.loads(latest_event.payload_json or "{}")
        except (TypeError, ValueError):
            event_payload = {}
        attempt_id = (
            str(event_payload.get("attempt_id") or "")
            if isinstance(event_payload, Mapping)
            else ""
        )
        if attempt_id:
            candidate = await db.scalar(
                select(AgentRequest)
                .join(AgentSession, AgentSession.id == AgentRequest.session_id)
                .where(
                    AgentRequest.session_id == session_id,
                    AgentSession.user_id == user_id,
                    AgentRequest.attempt_id == attempt_id,
                )
                .limit(1)
            )
            if candidate is not None:
                candidate_owned = await _owned_request_session(
                    db, candidate.id, user_id
                )
                if candidate_owned is not None:
                    _req, candidate_session = candidate_owned
                    candidate_rows = await list_context_sources_for_request(
                        db, candidate.id, user_id=user_id, source=source
                    )
                    if candidate_rows:
                        return {
                            "request_id": candidate.id,
                            "items": [
                                await _reconstruct_row(
                                    db,
                                    row,
                                    user_id=user_id,
                                    novel_id=candidate_session.novel_id,
                                )
                                for row in candidate_rows
                            ],
                            "count": len(candidate_rows),
                        }
    stmt = (
        select(AgentRequest)
        .join(AgentSession, AgentSession.id == AgentRequest.session_id)
        .join(AgentContextSource, AgentContextSource.request_id == AgentRequest.id)
        .where(
            AgentRequest.session_id == session_id,
            AgentSession.user_id == user_id,
        )
    )
    if source:
        stmt = stmt.where(AgentContextSource.source == source)
    request = await db.scalar(
        stmt.order_by(
            AgentRequest.created_at.desc(),
            AgentRequest.id.desc(),
        ).limit(1)
    )
    if request is None:
        return None
    owned = await _owned_request_session(db, request.id, user_id)
    if owned is None:
        return None
    _request, session = owned
    rows = await list_context_sources_for_request(
        db, request.id, user_id=user_id, source=source
    )
    items = [
        await _reconstruct_row(db, row, user_id=user_id, novel_id=session.novel_id)
        for row in rows
    ]
    return {"request_id": request.id, "items": items, "count": len(items)}


__all__ = [
    "NOT_RECONSTRUCTABLE_PREFIX",
    "RENDERED_TEXT_MAX_CHARS",
    "SOURCE_HISTORY_GAP",
    "SOURCE_MEMORY",
    "SOURCE_PAGE",
    "SOURCE_PROFILE",
    "SOURCE_PROGRESS",
    "SOURCE_TAB",
    "SOURCE_TIME_ANCHOR",
    "SOURCE_UNSAVED",
    "STATUS_NOT_RECONSTRUCTABLE",
    "STATUS_RECONSTRUCTED_REF",
    "STATUS_RECONSTRUCTED_SNAPSHOT",
    "VIA_CONTENT_REF",
    "VIA_RENDERED_SNAPSHOT",
    "ContextSourceDraft",
    "hash_context_text",
    "history_gap_source_draft",
    "latest_context_sources_snapshot",
    "list_context_sources_for_request",
    "list_context_sources_for_session",
    "make_context_source_draft",
    "memory_source_draft",
    "page_source_draft",
    "profile_source_draft",
    "progress_source_draft",
    "reconstruct_context_source",
    "record_context_sources",
    "render_profile_context",
    "replay_context_sources_for_request",
    "source_revision",
    "tab_source_draft",
    "time_anchor_source_draft",
    "unsaved_source_draft",
]
