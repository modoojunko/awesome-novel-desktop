"""知识查询门面（c-agent-kb-memory 1.1）——按 owner/novel 收窄的合并域检索。

`KnowledgeService` 是知识消费面的统一查询入口：
- 合并域：官方 baseline（已排 hide、已套 overlay edit）、用户 overlay、账号库
  （kb_entries）、书级副本（kb_book_entries，按 novel_id 收窄，副本不按官方
  feature 门禁）、实例（kb_knowledge_instances）；
- 结果：稳定 `entry_id`、标题/摘要、来源 `source`、适用条件 `when`、bm25 `score`
  与可比较的稳定次序（score DESC, doc_key ASC）；
- 分页：游标绑定 query revision——两页之间任何被索引的源数据变化（触发器 +
  修订号）都会让旧游标因 revision 不符而抛 `KnowledgeRevisionChanged`，不会静默
  跳行/重复；
- 官方层（baseline/overlay）默认不纳入，调用方必须显式 `include_baseline=True`
  （实时官方 feature 门禁的判定在 service/策略层，本门面不做档位猜测）；书级
  副本是书内内容，按 `novel_id` + user_id 隔离，不随官方门禁收窄；
- 写入/基线同步/隐藏/书级同步后的索引更新由 `kb.search_index` 的触发器＋按域
  增量重灌负责；重建/损坏/失败错误语义。任何跨账号/跨书 id 都因 SQL 里同时
  限定 user_id / novel_id 而不可见。

事务提示：检索路径的索引自检/按域重灌会 commit 当前 session（与 kb.service
既有读写函数的 commit 口径一致）；需要自己控制事务边界时请用独立 session。
"""
from __future__ import annotations

import base64
import hashlib
import json
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from kb.search_index import (
    KB_FTS_REBUILD_MESSAGE,
    KB_FTS_TABLE,
    hard_reset_kb_search_index,
    match_expression,
    sync_kb_search_index,
)

_ALLOWED_SOURCES = ("baseline", "overlay", "account", "book", "instance")


class KnowledgeSearchError(RuntimeError):
    """知识检索可读错误基类（API/工具层可直接展示）。"""

    code = "knowledge_search_error"


class KnowledgeRevisionChanged(KnowledgeSearchError):
    """游标绑定的 query revision 已失效（源数据在翻页之间变化）。"""

    code = "revision_changed"

    def __init__(self, cursor_revision: int, current_revision: int):
        super().__init__(
            "知识库在翻页期间发生变化（检索修订已更新），请从第一页重新检索"
        )
        self.cursor_revision = int(cursor_revision)
        self.current_revision = int(current_revision)


class KnowledgeCursorInvalid(KnowledgeSearchError):
    code = "cursor_invalid"


@dataclass(slots=True)
class KnowledgeHit:
    entry_id: str
    title: str
    summary: str
    source: str
    score: float
    genre: str = ""
    concept: str = ""
    concept_id: str = ""
    when: dict[str, Any] = field(default_factory=dict)
    rev: int = 0
    parent_entry_id: str = ""
    instance_id: str = ""
    novel_id: str = ""
    src_kind: str = ""
    src_key: str = ""
    overlaid: bool = False

    @property
    def layer(self) -> str:
        """来源层别名（baseline/overlay/account/book/instance）。"""
        return self.source

    @property
    def applicability(self) -> dict[str, Any]:
        """适用条件别名（同 when_json 解析后的 dict）。"""
        return self.when

    def as_dict(self) -> dict[str, Any]:
        return {
            "entry_id": self.entry_id,
            "title": self.title,
            "summary": self.summary,
            "source": self.source,
            "layer": self.source,
            "score": self.score,
            "applicability": self.when,
            "genre": self.genre,
            "concept": self.concept,
            "concept_id": self.concept_id,
            "when": self.when,
            "rev": self.rev,
            "parent_entry_id": self.parent_entry_id,
            "instance_id": self.instance_id,
            "novel_id": self.novel_id,
            "src_kind": self.src_kind,
            "src_key": self.src_key,
            "overlaid": self.overlaid,
        }


@dataclass(slots=True)
class KnowledgeSearchPage:
    items: list[KnowledgeHit]
    next_cursor: str = ""
    revision: int = 0
    query: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "items": [i.as_dict() for i in self.items],
            "next_cursor": self.next_cursor,
            "revision": self.revision,
            "query": self.query,
        }


@dataclass(slots=True)
class KnowledgeRecord:
    """读取面：条目的完整字段 + 来源/归属（用于稳定 id 回读）。"""

    entry_id: str
    source: str
    title: str = ""
    summary: str = ""
    instruction: str = ""
    definition: str = ""
    example: str = ""
    negative_example: str = ""
    quote: str = ""
    payload: dict[str, Any] = field(default_factory=dict)
    when: dict[str, Any] = field(default_factory=dict)
    fields: dict[str, Any] = field(default_factory=dict)
    genre: str = ""
    concept: str = ""
    concept_id: str = ""
    rev: int = 0
    version: int = 0
    src_kind: str = ""
    src_key: str = ""
    novel_id: str = ""
    parent_entry_id: str = ""
    instance_id: str = ""
    overlaid: bool = False
    updated_at: Any = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "entry_id": self.entry_id,
            "source": self.source,
            "title": self.title,
            "summary": self.summary,
            "instruction": self.instruction,
            "definition": self.definition,
            "example": self.example,
            "negative_example": self.negative_example,
            "quote": self.quote,
            "payload": self.payload,
            "when": self.when,
            "fields": self.fields,
            "genre": self.genre,
            "concept": self.concept,
            "concept_id": self.concept_id,
            "rev": self.rev,
            "version": self.version,
            "src_kind": self.src_kind,
            "src_key": self.src_key,
            "novel_id": self.novel_id,
            "parent_entry_id": self.parent_entry_id,
            "instance_id": self.instance_id,
            "overlaid": self.overlaid,
            "updated_at": str(self.updated_at) if self.updated_at is not None else "",
        }


def _json_dict(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    try:
        value = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _json_load(raw: Any) -> Any:
    try:
        return json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}


def _cursor_encode(payload: dict) -> str:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return base64.urlsafe_b64encode(raw.encode("utf-8")).decode("ascii")


def _cursor_decode(cursor: str) -> dict:
    try:
        pad = "=" * (-len(cursor) % 4)
        data = json.loads(base64.urlsafe_b64decode(cursor + pad).decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise KnowledgeCursorInvalid("分页游标无效，请从第一页重新检索") from exc
    if not isinstance(data, dict) or data.get("v") != 1:
        raise KnowledgeCursorInvalid("分页游标版本不支持，请从第一页重新检索")
    return data


class KnowledgeService:
    """按请求绑定的查询门面（db session + 已认证 user_id）。"""

    def __init__(self, db: AsyncSession, *, user_id: str):
        self.db = db
        self.user_id = str(user_id or "")

    # ── 查询 ────────────────────────────────────────────────────────────

    def _visibility_sql(
        self, *, novel_id: str, include_baseline: bool, include_material: bool,
        sources: tuple[str, ...] | None,
    ) -> tuple[str, dict[str, Any]]:
        allowed = set(sources) if sources else set(_ALLOWED_SOURCES)
        allowed &= set(_ALLOWED_SOURCES)
        parts: list[str] = []
        params: dict[str, Any] = {"uid": self.user_id}
        if "account" in allowed:
            origin = "" if include_material else " AND e.origin <> 'material'"
            parts.append(
                "(f.source = 'account' AND f.user_id = :uid AND EXISTS ("
                "SELECT 1 FROM kb_entries e WHERE e.id = f.entry_id "
                "AND e.user_id = :uid AND e.status = 'active' "
                f"AND e.archived_at IS NULL{origin}))"
            )
        if "instance" in allowed:
            origin = "" if include_material else " AND e.origin <> 'material'"
            parts.append(
                "(f.source = 'instance' AND f.user_id = :uid AND EXISTS ("
                "SELECT 1 FROM kb_knowledge_instances i "
                "JOIN kb_entries e ON e.id = i.knowledge_id "
                "WHERE i.id = f.instance_id AND e.user_id = :uid "
                "AND e.status = 'active' "
                f"AND e.archived_at IS NULL{origin}))"
            )
        if include_baseline and "baseline" in allowed:
            parts.append(
                "(f.source = 'baseline' AND EXISTS ("
                "SELECT 1 FROM kb_baseline_entries b WHERE b.entry_id = f.entry_id) "
                "AND NOT EXISTS (SELECT 1 FROM kb_baseline_overlays o "
                "WHERE o.user_id = :uid AND o.src_key = f.src_key "
                "AND o.action IN ('edit', 'hide')))"
            )
        if include_baseline and "overlay" in allowed:
            parts.append(
                "(f.source = 'overlay' AND f.user_id = :uid AND EXISTS ("
                "SELECT 1 FROM kb_baseline_overlays o "
                "WHERE o.user_id = f.user_id AND o.src_key = f.src_key "
                "AND o.action = 'edit' AND trim(coalesce(o.content, '')) <> '') "
                "AND EXISTS (SELECT 1 FROM kb_baseline_entries b "
                "WHERE b.entry_id = f.entry_id))"
            )
        if novel_id and "book" in allowed:
            params["novel_id"] = novel_id
            parts.append(
                "(f.source = 'book' AND f.user_id = :uid AND f.novel_id = :novel_id "
                "AND EXISTS (SELECT 1 FROM kb_book_entries b "
                "WHERE b.id = f.entry_id AND b.user_id = :uid "
                "AND b.novel_id = :novel_id AND b.status = 'active'))"
            )
        if not parts:
            return "0", params
        return "(" + " OR ".join(parts) + ")", params

    async def search(
        self, q: str = "", *,
        genre: str = "", concept: str = "",
        scene: str = "", emotion: str = "", chapter_pos: str = "",
        novel_id: str = "", include_baseline: bool = False,
        include_material: bool = False, sources: tuple[str, ...] | list[str] | None = None,
        match_generic: bool = False, limit: int = 20, cursor: str = "",
    ) -> KnowledgeSearchPage:
        """合并域检索。返回 (items, next_cursor, revision)，游标失效抛异常。

        派生索引缺失/损坏（MATCH/DELETE 抛 SQLite 错误）时自动整表 DROP 重建并
        只重试一次；重建失败抛可读 :class:`FtsIndexNeedsRebuild`，不返回旧结果。
        """
        kwargs = {
            "genre": genre, "concept": concept, "scene": scene, "emotion": emotion,
            "chapter_pos": chapter_pos, "novel_id": novel_id,
            "include_baseline": include_baseline, "include_material": include_material,
            "sources": sources, "match_generic": match_generic, "limit": limit,
            "cursor": cursor,
        }
        try:
            return await self._search_once(q, **kwargs)
        except KnowledgeSearchError:
            raise
        except Exception as exc:  # noqa: BLE001 —— 损坏自愈一次，再失败给可读错误
            from sqlalchemy.exc import DBAPIError

            from migration.fts_index import FtsIndexNeedsRebuild

            if isinstance(exc, (FtsIndexNeedsRebuild, DBAPIError)):
                await hard_reset_kb_search_index(self.db)
                try:
                    return await self._search_once(q, **kwargs)
                except KnowledgeSearchError:
                    raise
                except Exception as exc2:  # noqa: BLE001
                    raise FtsIndexNeedsRebuild(
                        KB_FTS_REBUILD_MESSAGE, detail=str(exc2)
                    ) from exc2
            raise

    async def _search_once(
        self, q: str = "", *,
        genre: str = "", concept: str = "",
        scene: str = "", emotion: str = "", chapter_pos: str = "",
        novel_id: str = "", include_baseline: bool = False,
        include_material: bool = False, sources: tuple[str, ...] | list[str] | None = None,
        match_generic: bool = False, limit: int = 20, cursor: str = "",
    ) -> KnowledgeSearchPage:
        state = await sync_kb_search_index(self.db)
        revision = int(state.get("revision") or 0)
        q_s = str(q or "").strip()
        genre = str(genre or "").strip()
        concept = str(concept or "").strip()
        scene = str(scene or "").strip()
        emotion = str(emotion or "").strip()
        chapter_pos = str(chapter_pos or "").strip()
        novel_id = str(novel_id or "").strip()
        src_tuple = tuple(s for s in (sources or ()) if s in _ALLOWED_SOURCES) or None
        try:
            limit = max(1, min(int(limit or 20), 100))
        except (TypeError, ValueError):
            limit = 20

        sig_payload = {
            "q": q_s, "genre": genre, "concept": concept, "scene": scene,
            "emotion": emotion, "chapter_pos": chapter_pos, "novel_id": novel_id,
            "include_baseline": bool(include_baseline),
            "include_material": bool(include_material),
            "sources": sorted(src_tuple) if src_tuple else None,
            "match_generic": bool(match_generic),
        }
        sig = hashlib.sha256(
            json.dumps(sig_payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest()[:24]

        cur: dict | None = None
        if cursor:
            cur = _cursor_decode(str(cursor))
            if cur.get("sig") != sig:
                raise KnowledgeCursorInvalid("分页游标与本次查询不一致，请重新检索")
            if int(cur.get("revision") or -1) != revision:
                raise KnowledgeRevisionChanged(int(cur.get("revision") or 0), revision)

        vis_sql, params = self._visibility_sql(
            novel_id=novel_id, include_baseline=include_baseline,
            include_material=include_material, sources=src_tuple,
        )
        params: dict[str, Any] = dict(params)
        match_expr, _tokens = match_expression(q_s)
        where = [vis_sql]
        if match_expr:
            params["match"] = match_expr
            score_expr = f"ROUND(-bm25({KB_FTS_TABLE}), 6)"
            match_sql = f"{KB_FTS_TABLE} MATCH :match"
        else:
            score_expr = "0.0"
            match_sql = "1 = 1"
        if genre:
            params["genre"] = genre
            where.append("(f.genre = :genre OR f.genre = '')" if match_generic
                         else "f.genre = :genre")
        if concept:
            params["concept"] = concept
            where.append("f.concept = :concept")
        for key, value in (
            ("scene", scene), ("emotion", emotion), ("chapter_pos", chapter_pos),
        ):
            if value:
                params[key] = value
                where.append(
                    f"(json_valid(f.when_json) = 1 AND "
                    f"json_extract(f.when_json, '$.{key}') = :{key})"
                )

        inner = (
            "SELECT f.doc_key AS doc_key, f.entry_id AS entry_id, "
            "f.source AS source, f.parent_entry_id AS parent_entry_id, "
            "f.instance_id AS instance_id, f.novel_id AS novel_id, "
            "f.genre AS genre, f.concept AS concept, f.concept_id AS concept_id, "
            "f.title AS title, f.summary AS summary, f.when_json AS when_json, "
            "f.rev AS rev, f.src_kind AS src_kind, f.src_key AS src_key, "
            "f.overlaid AS overlaid, "
            f"{score_expr} AS score "
            f"FROM {KB_FTS_TABLE} AS f WHERE {match_sql} AND "
            + " AND ".join(where)
        )
        outer_where = ""
        if cur is not None:
            params["cur_score"] = float(cur.get("score") or 0.0)
            params["cur_key"] = str(cur.get("doc_key") or "")
            outer_where = (
                " WHERE (r.score < :cur_score OR "
                "(r.score = :cur_score AND r.doc_key > :cur_key))"
            )
        params["limit"] = limit + 1
        sql = (
            f"SELECT * FROM ({inner}) AS r{outer_where} "
            "ORDER BY r.score DESC, r.doc_key ASC LIMIT :limit"
        )
        rows = (await self.db.execute(text(sql), params)).mappings().all()
        has_more = len(rows) > limit
        rows = rows[:limit]
        hits: list[KnowledgeHit] = []
        last_score = 0.0
        last_key = ""
        for row in rows:
            last_score = float(row.get("score") or 0.0)
            last_key = str(row.get("doc_key") or "")
            hits.append(KnowledgeHit(
                entry_id=str(row.get("entry_id") or ""),
                title=str(row.get("title") or ""),
                summary=str(row.get("summary") or ""),
                source=str(row.get("source") or ""),
                score=last_score,
                genre=str(row.get("genre") or ""),
                concept=str(row.get("concept") or ""),
                concept_id=str(row.get("concept_id") or ""),
                when=_json_dict(row.get("when_json")),
                rev=int(row.get("rev") or 0),
                parent_entry_id=str(row.get("parent_entry_id") or ""),
                instance_id=str(row.get("instance_id") or ""),
                novel_id=str(row.get("novel_id") or ""),
                src_kind=str(row.get("src_kind") or ""),
                src_key=str(row.get("src_key") or ""),
                overlaid=bool(row.get("overlaid")),
            ))
        next_cursor = ""
        if has_more and rows:
            next_cursor = _cursor_encode({
                "v": 1, "revision": revision, "sig": sig,
                "score": last_score, "doc_key": last_key,
            })
        return KnowledgeSearchPage(
            items=hits, next_cursor=next_cursor, revision=revision, query=q_s,
        )

    # ── 读取 ────────────────────────────────────────────────────────────

    async def read(
        self, entry_id: str, *, novel_id: str = "", include_baseline: bool = False,
        include_material: bool = False,
        sources: tuple[str, ...] | list[str] | None = None,
    ) -> KnowledgeRecord | None:
        """按稳定 entry_id 回读全文：account / book / baseline(overlay) / instance。

        归属校验在 SQL 层：account 限 user_id；book 限 user_id + novel_id；
        instance join 所属 kb_entries 限 user_id；baseline 需显式
        include_baseline，并套用当前用户 hide/edit overlay。

        ``sources`` 可把查找域收窄（如 ``("baseline","overlay")`` 只读官方层、
        ``("instance",)`` 只按实例 id 读）；不给＝合并域。调用方仍需按档位
        传 ``include_baseline``（实时官方门禁不在本门面里判档位）。
        """
        eid = str(entry_id or "").strip()
        if not eid:
            return None
        allowed = (
            set(sources) if sources else set(_ALLOWED_SOURCES)
        ) & set(_ALLOWED_SOURCES)
        if not allowed:
            return None
        origin = "" if include_material else " AND origin <> 'material'"
        if "account" in allowed:
            row = (await self.db.execute(text(
                "SELECT id, user_id, genre, concept, concept_id, title, instruction, "
                "definition, example, negative_example, payload_json, when_json, rev, "
                "version, src_kind, src_key, updated_at FROM kb_entries "
                "WHERE id = :id AND user_id = :uid AND status = 'active' "
                f"AND archived_at IS NULL{origin}"
            ), {"id": eid, "uid": self.user_id})).mappings().first()
            if row is not None:
                return self._record_from_row(row, source="account")

        if novel_id and "book" in allowed:
            brow = (await self.db.execute(text(
                "SELECT id, novel_id, user_id, genre, concept, concept_id, title, "
                "instruction, definition, example, negative_example, payload_json, "
                "when_json, rev, version, src_kind, src_key, updated_at "
                "FROM kb_book_entries WHERE id = :id AND user_id = :uid "
                "AND novel_id = :novel_id AND status = 'active'"
            ), {"id": eid, "uid": self.user_id, "novel_id": novel_id})).mappings().first()
            if brow is not None:
                return self._record_from_row(brow, source="book", novel_id=novel_id)

        irow = None
        if "instance" in allowed:
            irow = (await self.db.execute(text(
                "SELECT i.id AS instance_id, i.knowledge_id AS parent_entry_id, "
                "i.text, i.quote, i.fields_json, i.source_kind AS instance_source_kind, "
                "i.source_novel, i.source_chapter, i.updated_at AS instance_updated_at, "
                "e.id, e.user_id, e.genre, e.concept, e.concept_id, e.title, "
                "e.instruction, e.definition, e.example, e.negative_example, "
                "e.payload_json, e.when_json, e.rev, e.version, e.src_kind, e.src_key, "
                "e.updated_at FROM kb_knowledge_instances i "
                "JOIN kb_entries e ON e.id = i.knowledge_id "
                "WHERE i.id = :id AND e.user_id = :uid AND e.status = 'active' "
                f"AND e.archived_at IS NULL{origin.replace('origin', 'e.origin')}"
            ), {"id": eid, "uid": self.user_id})).mappings().first()
        if irow is not None:
            rec = self._record_from_row(irow, source="instance")
            rec.entry_id = str(irow.get("instance_id") or eid)
            rec.instruction = str(irow.get("text") or "")
            rec.summary = rec.instruction[:160]
            rec.quote = str(irow.get("quote") or "")
            rec.fields = _json_load(irow.get("fields_json"))
            rec.parent_entry_id = str(irow.get("parent_entry_id") or "")
            rec.instance_id = str(irow.get("instance_id") or "")
            rec.src_kind = str(irow.get("instance_source_kind") or rec.src_kind)
            rec.updated_at = irow.get("instance_updated_at")
            rec.novel_id = ""
            return rec

        if include_baseline and allowed & {"baseline", "overlay"}:
            base = (await self.db.execute(text(
                "SELECT entry_id, src_key, genre, concept, title, instruction, "
                "payload_json, when_json, example, published_at "
                "FROM kb_baseline_entries WHERE entry_id = :id"
            ), {"id": eid})).mappings().first()
            if base is not None:
                overlay = (await self.db.execute(text(
                    "SELECT action, content FROM kb_baseline_overlays "
                    "WHERE user_id = :uid AND src_key = :src_key"
                ), {"uid": self.user_id, "src_key": base["src_key"]})).mappings().first()
                action = str(overlay.get("action") or "") if overlay else ""
                if action == "hide":
                    return None
                source = "baseline"
                instruction = str(base.get("instruction") or "")
                overlaid = False
                if action == "edit" and str(overlay.get("content") or "").strip():
                    instruction = str(overlay.get("content") or "").strip()
                    source = "overlay"
                    overlaid = True
                if source not in allowed:
                    return None
                return KnowledgeRecord(
                    entry_id=str(base["entry_id"]),
                    source=source,
                    title=str(base.get("title") or ""),
                    summary=instruction[:160],
                    instruction=instruction,
                    example=str(base.get("example") or ""),
                    payload=_json_dict(base.get("payload_json")),
                    when=_json_dict(base.get("when_json")),
                    genre=str(base.get("genre") or ""),
                    concept=str(base.get("concept") or ""),
                    concept_id=f"{base.get('genre') or ''}:{base.get('concept') or ''}",
                    rev=1, version=1, src_kind="baseline",
                    src_key=str(base.get("src_key") or ""), overlaid=overlaid,
                    updated_at=base.get("published_at"),
                )
        return None

    @staticmethod
    def _record_from_row(row, *, source: str, novel_id: str = "") -> KnowledgeRecord:
        payload = _json_dict(row.get("payload_json"))
        instruction = str(row.get("instruction") or "")
        return KnowledgeRecord(
            entry_id=str(row.get("id") or ""),
            source=source,
            title=str(row.get("title") or ""),
            summary=str(row.get("definition") or instruction)[:160],
            instruction=instruction,
            definition=str(row.get("definition") or ""),
            example=str(row.get("example") or ""),
            negative_example=str(row.get("negative_example") or ""),
            payload=payload,
            when=_json_dict(row.get("when_json")),
            genre=str(row.get("genre") or ""),
            concept=str(row.get("concept") or ""),
            concept_id=str(row.get("concept_id") or ""),
            rev=int(row.get("rev") or 0),
            version=int(row.get("version") or 0),
            src_kind=str(row.get("src_kind") or ""),
            src_key=str(row.get("src_key") or ""),
            novel_id=novel_id or str(row.get("novel_id") or ""),
            updated_at=row.get("updated_at"),
        )

    # ── 维护 ────────────────────────────────────────────────────────────

    async def rebuild(self) -> dict:
        from kb.search_index import rebuild_kb_search_index

        return await rebuild_kb_search_index(self.db)


async def search_knowledge(db: AsyncSession, *, user_id: str, **kwargs) -> KnowledgeSearchPage:
    return await KnowledgeService(db, user_id=user_id).search(**kwargs)


async def read_knowledge(db: AsyncSession, *, user_id: str, entry_id: str,
                         **kwargs) -> KnowledgeRecord | None:
    return await KnowledgeService(db, user_id=user_id).read(entry_id, **kwargs)
