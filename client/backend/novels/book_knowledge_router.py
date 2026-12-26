"""书内知识总览的只读聚合：物品与时间线（c-book-knowledge items/timeline）。

只消费已有数据：世界设定「物品与信物」＋章档 accepted 变化＋伏笔章节引用。
不新增表，不聚合 pending/rejected，不在本接口做任何写操作。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from auth_local.middleware import get_current_user
from db import get_db
from filesystem.storage import get_storage
from models.chapter import (
    Chapter,
    ChapterItemChange,
    ChapterKnowledgeChange,
    ChapterRelationChange,
    ChapterSettingChange,
)
from models.hook import NovelHook
from models.volume import Volume
from novels.service import get_novel

router = APIRouter(prefix="/api/novels", tags=["book-knowledge"])

ITEM_CHANGE_LABELS = {
    "obtain": "获得",
    "lose": "失去",
    "transfer": "易手",
    "modify": "修改",
    "destroy": "损毁",
}
HOOK_TYPE_LABELS = {
    "mystery": "悬念",
    "threat": "威胁",
    "promise": "承诺",
    "clue": "线索",
    "relationship": "关系",
    "power": "力量",
    "emotion": "情感",
    "choice": "选择",
    "desire": "欲望",
}
KIND_ORDER = {"relation": 0, "setting": 1, "item": 2, "knowledge": 3, "hook": 4}
KIND_LABELS = {"relation": "关系", "setting": "设定", "item": "物品", "knowledge": "认知", "hook": "伏笔"}


def _clean(value: Any) -> str:
    return str(value or "").strip()


def _chapter_meta(chapter: Chapter, volume: Volume) -> dict[str, Any]:
    return {
        "chapter_id": chapter.id,
        "chapter_ref": chapter.ref,
        "chapter_no": chapter.chapter_no,
        "chapter_title": chapter.title,
        "volume_id": volume.id,
        "volume_no": volume.volume_no,
        "volume_title": volume.title,
    }


async def _manual_item_entries(novel) -> list[dict[str, str]]:
    """世界设定「物品与信物」free text；读失败时覆盖层仍可显示章档数据。"""
    try:
        from settings.world_model import read_world

        raw = await get_storage().read_yaml(novel.root_path, "settings/world-setting.yaml") or {}
        world = read_world(raw)
    except Exception:
        return []
    out: list[dict[str, str]] = []
    for entry in world.get("extra") or []:
        if not isinstance(entry, dict):
            continue
        key = _clean(entry.get("key"))
        value = _clean(entry.get("value"))
        if value and ("物品" in key or "信物" in key):
            out.append({"key": key, "value": value})
    return out


async def _chapter_rows(db: AsyncSession, novel_id: str):
    return (
        await db.execute(
            select(Chapter, Volume)
            .join(Volume, Volume.id == Chapter.volume_id)
            .where(Chapter.project_id == novel_id, Chapter.ghost_of.is_(None))
            .order_by(Volume.volume_no, Chapter.chapter_no, Chapter.id)
        )
    ).all()


@router.get("/{novel_id}/book-knowledge/items")
async def book_knowledge_items(
    novel_id: str,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """物品聚合：按 item_name 归并 accepted 章档变化，并附世界设定手写条目。"""
    novel = await get_novel(db, novel_id, user["id"])
    if novel is None:
        raise HTTPException(404, "Book not found")
    rows = (
        await db.execute(
            select(ChapterItemChange, Chapter, Volume)
            .join(Chapter, Chapter.id == ChapterItemChange.chapter_id)
            .join(Volume, Volume.id == Chapter.volume_id)
            .where(
                Chapter.project_id == novel_id,
                Chapter.ghost_of.is_(None),
                ChapterItemChange.status == "accepted",
            )
            .order_by(
                Volume.volume_no,
                Chapter.chapter_no,
                ChapterItemChange.sort_order,
                ChapterItemChange.id,
            )
        )
    ).all()
    grouped: dict[str, dict[str, Any]] = {}
    for change, chapter, volume in rows:
        name = _clean(change.item_name)
        if not name:
            continue
        chapter_meta = _chapter_meta(chapter, volume)
        item = grouped.setdefault(
            name,
            {
                "name": name,
                "summary": _clean(change.detail) or name,
                "holder": "",
                "status": "active",
                "first_chapter": {k: chapter_meta[k] for k in ("chapter_id", "chapter_ref", "chapter_no", "chapter_title")},
                "changes": [],
            },
        )
        change_type = _clean(change.change_type)
        holder = _clean(change.holder_name)
        item["changes"].append(
            {
                "id": change.id,
                **chapter_meta,
                "change_type": change_type,
                "change_type_label": ITEM_CHANGE_LABELS.get(change_type, change_type),
                "holder_name": holder,
                "detail": _clean(change.detail),
                "evidence": _clean(change.evidence),
                "sort_order": int(change.sort_order or 0),
            }
        )
        until_this = item["changes"][-1]
        until_this["is_current"] = True
        for prev in item["changes"][:-1]:
            prev["is_current"] = False
        if change_type == "destroy":
            item["holder"] = ""
            item["status"] = "destroyed"
        elif holder:
            item["holder"] = holder
            item["status"] = "active"
        elif change_type == "lose":
            item["holder"] = ""
        if len(item["changes"]) == 1:
            item["summary"] = _clean(change.detail) or name
    items = [grouped[name] for name in sorted(grouped, key=lambda n: (grouped[n]["first_chapter"]["chapter_no"], n))]
    manual = await _manual_item_entries(novel)
    return {"ok": True, "data": {"count": len(items), "items": items, "manual_entries": manual}}


def _timeline_event(
    *, event_id: str, kind: str, source: str, meta: dict[str, Any],
    title: str, detail: str, evidence: str, sort_order: int,
) -> dict[str, Any]:
    return {
        "id": event_id,
        **meta,
        "kind": kind,
        "kind_label": KIND_LABELS[kind],
        "title": title,
        "detail": detail,
        "source": source,
        "evidence": evidence,
        "sort_order": sort_order,
        "kind_order": KIND_ORDER[kind],
    }


@router.get("/{novel_id}/book-knowledge/timeline")
async def book_knowledge_timeline(
    novel_id: str,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """故事时间线：章档 accepted 变化 + 伏笔引入/收束，按卷章与 sort_order 排序。"""
    novel = await get_novel(db, novel_id, user["id"])
    if novel is None:
        raise HTTPException(404, "Book not found")
    chapter_rows = await _chapter_rows(db, novel_id)
    meta_by_chapter: dict[str, dict[str, Any]] = {}
    for chapter, volume in chapter_rows:
        meta_by_chapter[chapter.id] = _chapter_meta(chapter, volume)
    chapter_ids = list(meta_by_chapter)
    events: list[dict[str, Any]] = []

    if chapter_ids:
        change_specs = [
            (
                ChapterSettingChange,
                "setting",
                "章档 · 设定变化",
                lambda r: f"{_clean(r.area) or '设定'} · 设定变化",
                lambda r: _clean(r.content),
            ),
            (
                ChapterRelationChange,
                "relation",
                "章档 · 人物关系",
                lambda r: f"{_clean(r.owner_name) or '某人'} → {_clean(r.other_name) or '某人'} · {_clean(r.rel_type) or '关系变化'}",
                lambda r: _clean(r.change_note),
            ),
            (
                ChapterItemChange,
                "item",
                "章档 · 物品变化",
                lambda r: f"{_clean(r.item_name) or '物品'} · {ITEM_CHANGE_LABELS.get(_clean(r.change_type), _clean(r.change_type) or '变化')}",
                lambda r: " · ".join(x for x in (_clean(r.holder_name), _clean(r.detail)) if x),
            ),
            (
                ChapterKnowledgeChange,
                "knowledge",
                "章档 · 角色认知",
                lambda r: f"{_clean(r.character_name) or '角色'} · {'得知' if r.learned else '仍不知'}：{_clean(r.fact)}",
                lambda r: _clean(r.fact),
            ),
        ]
        for model, kind, source, title_fn, detail_fn in change_specs:
            rows = (
                await db.execute(
                    select(model)
                    .where(model.chapter_id.in_(chapter_ids), model.status == "accepted")
                )
            ).scalars().all()
            for row in rows:
                meta = meta_by_chapter.get(row.chapter_id)
                if meta is None:
                    continue
                events.append(
                    _timeline_event(
                        event_id=f"{kind}:{row.id}",
                        kind=kind,
                        source=source,
                        meta=meta,
                        title=title_fn(row),
                        detail=detail_fn(row),
                        evidence=_clean(row.evidence),
                        sort_order=int(row.sort_order or 0),
                    )
                )

    hooks = (
        await db.execute(select(NovelHook).where(NovelHook.novel_id == novel_id))
    ).scalars().all()
    for hook in hooks:
        description = _clean(hook.description) or "未描述伏笔"
        kind_label = HOOK_TYPE_LABELS.get(_clean(hook.type), _clean(hook.type) or "伏笔")
        base_title = f"伏笔 #{int(hook.seq or 0):04d} · {kind_label}"
        if hook.introduced_chapter_id and hook.introduced_chapter_id in meta_by_chapter:
            events.append(
                _timeline_event(
                    event_id=f"hook-introduced:{hook.id}",
                    kind="hook", source="伏笔台账 · 引入", meta=meta_by_chapter[hook.introduced_chapter_id],
                    title=f"{base_title} · 引入：{description}", detail=description,
                    evidence="", sort_order=int(hook.seq or 0),
                )
            )
        if hook.resolved_chapter_id and hook.resolved_chapter_id in meta_by_chapter:
            events.append(
                _timeline_event(
                    event_id=f"hook-resolved:{hook.id}",
                    kind="hook", source="伏笔台账 · 收束", meta=meta_by_chapter[hook.resolved_chapter_id],
                    title=f"{base_title} · 收束：{description}",
                    detail=_clean(hook.payoff_note) or description,
                    evidence="", sort_order=int(hook.seq or 0),
                )
            )

    events.sort(
        key=lambda e: (
            e["volume_no"], e["chapter_no"], e["kind_order"], e["sort_order"], e["id"]
        )
    )
    return {"ok": True, "data": {"count": len(events), "events": events}}
