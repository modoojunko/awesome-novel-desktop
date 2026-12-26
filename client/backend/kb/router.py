"""写作知识库 API 端点——挂 /api/kb 前缀。"""

from __future__ import annotations

import json
from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from auth_local.deps import ai_access_granted, get_current_user
from db import get_db
from genres.theme_catalog import THEME_NAMES
from kb import service as knowledge_service
from kb.concepts import CONCEPTS, THEMES
from kb.migrate_library import ensure_legacy_migrated
from kb.query_scope import visible_knowledge_filter
from kb.service import (
    create_entry,
    delete_entry,
    genre_counts,
    get_entry,
    list_entries,
    list_libraries,
    update_entry,
)
from library.service import ensure_genre_backfill
from models.kb import KbBookBinding, KbBookEntry, KbEntry, KbPref
from novels.service import get_novel

router = APIRouter(prefix="/api/kb", tags=["kb"])


def _user(dep: dict) -> str:
    return dep["id"]


def _entry_dict(e: KbEntry, *, has_avatar: bool = False) -> dict[str, Any]:
    """条目 API 形状（用户条目与基线条目 MergedEntry 共用）。

    基线层来源标签「官方精选」随层派生：src_kind="baseline" 只出现在响应里，
    永不落 kb_entries（knowledge-base delta 明文）。layer/official_update 供 B6
    前端只读操作面与「官方有新版」提示使用。
    """
    from kb.merged import has_official_update

    def _iso(v):
        return v.isoformat() if v is not None else ""

    layer = getattr(e, "layer", "user")
    return {
        "id": e.id,
        "genre": e.genre,
        "concept": e.concept,
        "concept_id": e.concept_id,
        "title": e.title,
        "instruction": e.instruction,
        # 知识 v2 四列（c-kb-knowledge-v2）：视图「知识定义」段与其他字段依赖；
        # 基线 MergedEntry 无这些属性时 getattr 兜底
        "definition": getattr(e, "definition", ""),
        # 知识字段元数据（c-kb-summarize schema 层）：前端知识卡按其渲染字段段
        "schema_json": getattr(e, "schema_json", "[]"),
        "version": getattr(e, "version", 1),
        "origin": getattr(e, "origin", "manual"),
        "archived_at": _iso(getattr(e, "archived_at", None)),
        "payload": json.loads(e.payload_json),
        "example": e.example,
        "negative_example": e.negative_example,
        "when": json.loads(e.when_json),
        "evidence": e.evidence,
        "rev": e.rev,
        "status": e.status,
        "src_kind": e.src_kind,
        "src_novel_name": e.src_novel_name,
        "created_at": _iso(e.created_at),
        "updated_at": _iso(e.updated_at),
        "layer": layer,
        "src_key": getattr(e, "src_key", ""),
        "overlaid": bool(getattr(e, "overlaid", False)),
        "hidden": bool(getattr(e, "hidden", False)),
        "official_update": has_official_update(e) if layer == "baseline" else False,
        # 角色设定条目与角色库同源（kb_entries）：有字节出图、无字节前端出姓氏占位
        "has_avatar": bool(has_avatar) and e.concept == "角色设定",
    }


# ─── 官方精选同步状态（c-kb-baseline）：未就绪可重试 ───────


@router.get("/baseline/status")
async def baseline_status_api(
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """基线层就绪状态（设备级；不要求登录态才有数据，这里只是展示口）。

    `last_sync` 透出最近一次同步摘要（accepted/skipped/carried/promoted）：
    skipped>0 表示包里有本端读不懂的条目（已沿用旧层原文，≠下架），便于发现两端口径漂移。
    """
    import json as _json

    from kb.baseline import (
        HIGHWATER_KEY,
        INSTALL_KEY,
        LAST_REJECT_KEY,
        LAST_SYNC_KEY,
        VERSION_KEY,
    )
    from models.app_meta import AppMeta
    from models.kb import KbBaselineEntry

    meta = await db.get(AppMeta, VERSION_KEY)
    version = int(meta.value) if meta and str(meta.value).isdigit() else 0
    n = (
        await db.execute(select(func.count(KbBaselineEntry.entry_id)))
    ).scalar_one()
    last = await db.get(AppMeta, LAST_SYNC_KEY)
    try:
        last_sync = _json.loads(last.value) if last and last.value else {}
    except ValueError:
        last_sync = {}
    hw_meta = await db.get(AppMeta, HIGHWATER_KEY)
    highwater = int(hw_meta.value) if hw_meta and str(hw_meta.value).isdigit() else version
    inst = await db.get(AppMeta, INSTALL_KEY)
    try:
        install = _json.loads(inst.value) if inst and inst.value else {}
    except ValueError:
        install = {}
    rej = await db.get(AppMeta, LAST_REJECT_KEY)
    try:
        last_reject = _json.loads(rej.value) if rej and rej.value else {}
    except ValueError:
        last_reject = {}
    return {
        "ok": True,
        "data": {
            "version": version, "entries": int(n or 0), "last_sync": last_sync,
            "highwater": int(highwater), "install": install,
            "last_reject": last_reject,
        },
    }


@router.get("/baseline/probe")
async def baseline_probe_api(
    user: dict = Depends(get_current_user),
):
    """官方知识版本探测（照 prompt-pack /probe 口径）：只读探测，不触发同步。"""
    from kb.baseline import probe_latest

    return {"ok": True, "data": await probe_latest()}


@router.post("/baseline/sync")
async def baseline_sync_api(
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """手动重试同步（启动补偿失败后的重试面；幂等，失败保旧层）。"""
    from kb.baseline import sync_baseline

    result = await sync_baseline(db)
    return {"ok": True, "data": result}


@router.post("/baseline/restore")
async def baseline_restore_api(
    body: dict = Body(...),
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """显式恢复到指定旧版官方基线（独立于 /baseline/sync 的受控降级入口）。

    body: {"version": N, "confirm": true}。未带 confirm 只返回风险/目标版本，
    不落层；普通同步永远不会自动降级（downgrade_blocked）。
    """
    from kb.baseline import restore_baseline_version

    try:
        target = int(body.get("version") or 0)
    except (TypeError, ValueError):
        target = 0
    result = await restore_baseline_version(
        target, db=db, confirm=bool(body.get("confirm"))
    )
    return {"ok": True, "data": result}


# ─── 题材栏 ──────────────────────────────────────────────

@router.get("/genres")
async def get_genres(
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    uid = _user(user)
    # 题材回填挂点（c-library-genre-gate 跟进）：本端点与条目列表并行发起，计数
    # 若先算会漏掉刚回填的条目——这里同挂一次，保证首屏计数与列表同口径（幂等自熄）
    await ensure_genre_backfill(db, uid)
    counts = await genre_counts(
        db, user_id=uid, include_baseline=ai_access_granted("kb-official"),
    )
    items = []
    for t in THEMES:
        items.append({"name": t, "count": counts.get(t, 0)})
    if "" in counts:
        items.append({"name": "跨题材通用", "count": counts[""], "key": ""})
    return {"ok": True, "data": items}


# ─── 条目列表 ─────────────────────────────────────────────

@router.get("/entries")
async def list_entries_api(
    genre: str = "",
    concept: str = "",
    src: str = "",
    q: str = "",
    cursor: str = "",
    limit: int = 30,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    uid = _user(user)
    # 老版角色库存量一次性迁移挂点（c-kb-library-once-migration）：升级账号首次
    # 触达知识库读面即整账号搬入；幂等自熄，失败降级不阻断（详见 ensure 文档）
    await ensure_legacy_migrated(db, user_id=uid)
    # 题材回填挂点（c-library-genre-gate）：来源可解的空题材条目补题材，幂等自熄
    await ensure_genre_backfill(db, uid)
    entries, next_cursor = await list_entries(
        db, user_id=uid, genre=genre, concept=concept,
        src=src, q=q, cursor=cursor, limit=limit,
        include_baseline=ai_access_granted("kb-official"),
    )
    from library.service import avatar_presence

    presence = await avatar_presence(db, entries)
    return {
        "ok": True,
        "data": {
            "entries": [
                _entry_dict(e, has_avatar=presence.get(e.id, False)) for e in entries
            ],
            "next_cursor": next_cursor,
        },
    }


# ─── 条目详情 ─────────────────────────────────────────────

@router.get("/entries/{entry_id}")
async def get_entry_api(
    entry_id: str,
    include_merged: bool = False,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    uid = _user(user)
    e = await get_entry(db, user_id=uid, entry_id=entry_id, include_merged=include_merged)
    if not e:
        # 基线层条目：代理 id 落 kb_baseline_entries（merged 域回读，含副本/hide 判定）
        from kb.merged import get_merged_entry

        base = await get_merged_entry(db, user_id=uid, entry_id=entry_id)
        if not base:
            raise HTTPException(404, "Entry not found")
        if not ai_access_granted("kb-official"):
            raise HTTPException(
                403,
                detail={
                    "reason": "feature_required",
                    "feature": "kb-official",
                    "tier_required": "pro",
                    "message": "官方写作知识库是 PRO 权益；升级后即可查看。",
                },
            )
        return {"ok": True, "data": _entry_dict(base)}
    from library.service import avatar_presence

    presence = await avatar_presence(db, [e])
    data = _entry_dict(e, has_avatar=presence.get(e.id, False))
    if e.status == "merged":
        # c-kb-organize 追溯：合并指向＋保留条目摘要
        from models.kb import KbEntryMerge

        m = (
            await db.execute(select(KbEntryMerge).where(KbEntryMerge.merged_id == e.id))
        ).scalar_one_or_none()
        surv = await db.get(KbEntry, m.surviving_id) if m else None
        data["merged_into"] = (
            {"surviving_id": m.surviving_id, "title": surv.title if surv else ""}
            if m and surv
            else None
        )
    return {"ok": True, "data": data}


# ─── 手录 ─────────────────────────────────────────────────

class CreateEntryRequest(BaseModel):
    genre: str = ""
    concept: str = ""
    concept_id: str = ""
    title: str = ""
    payload: dict[str, Any] = {}
    instruction: str = ""
    example: str = ""
    negative_example: str = ""
    when_json: dict[str, Any] = {}
    # c-kb-summarize：默认落素材态；编辑器直建知识（修正场景）显式置 true
    as_knowledge: bool = False
    definition: str = ""


@router.post("/entries")
async def create_entry_api(
    body: CreateEntryRequest,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    uid = _user(user)
    entry, gate, _error = await create_entry(
        db,
        user_id=uid,
        genre=body.genre,
        concept=body.concept,
        concept_id=body.concept_id,
        title=body.title,
        payload=body.payload,
        instruction=body.instruction,
        example=body.example,
        negative_example=body.negative_example,
        when_json=body.when_json,
        src_kind="manual",
        definition=body.definition,
        as_material=not body.as_knowledge,
        as_knowledge=body.as_knowledge,
    )
    # 失败统一看 entry is None（service 的情节拒收/payload/闸门臂 error 恒 None，
    # 错误明细在 gate.errors——真机 500 实锤后修正的接法）
    if entry is None:
        first = next(iter(gate.errors.values()), "入库校验未通过")
        raise HTTPException(422, detail={"message": first, "errors": gate.errors, "warnings": gate.warnings})
    return {"ok": True, "data": _entry_dict(entry)}


# ─── 概念元数据 ────────────────────────────────────────────

@router.get("/concepts")
async def get_concepts(
    genre: str = "",
    user: dict = Depends(get_current_user),
):
    """概念元数据——前端按此生成手录动态字段。"""
    from kb.payloads import _PAYLOAD_MODELS
    result = []
    for name in CONCEPTS:
        model_cls = _PAYLOAD_MODELS.get(name)
        fields = []
        if model_cls:
            for fname, fprop in model_cls.model_fields.items():
                fields.append({
                    "key": fname,
                    "required": fprop.is_required(),
                    "max_length": fprop.metadata[0].max_length if fprop.metadata and hasattr(fprop.metadata[0], 'max_length') else None,
                })
        result.append({
            "name": name,
            "fields": fields,
            "readonly": name == "情节",
        })
    return {"ok": True, "data": {"concepts": result, "themes": THEMES}}


# ─── 库列表 ──────────────────────────────────────────────

@router.get("/libraries")
async def list_libraries_api(
    genre: str = "",
    novel_id: str = "",
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    uid = _user(user)
    libs = await list_libraries(db, user_id=uid, genre=genre)
    # 几本书启用（库卡亮相批3）：绑定行按库分组计数（跨书）
    bound_counts: dict[str, int] = {
        row[0]: row[1]
        for row in (
            await db.execute(
                select(KbBookBinding.library_id, func.count(KbBookBinding.id))
                .where(KbBookBinding.enabled.is_(True))
                .group_by(KbBookBinding.library_id)
            )
        ).all()
    }
    # 成员数（含场景条目）：auto 库按 (user,genre,concept) 计数；手动圈选库走 items
    from models.kb import KbLibraryItem

    entry_counts: dict[str, int] = {}
    for l in libs:
        if l.rule_kind == "auto":
            n = (
                await db.execute(
                    select(func.count(KbEntry.id)).where(
                        KbEntry.user_id == uid,
                        KbEntry.genre == l.genre,
                        KbEntry.concept == l.concept,
                        KbEntry.status == "active",
                        visible_knowledge_filter(),
                    )
                )
            ).scalar_one()
        else:
            n = (
                await db.execute(
                    select(func.count(KbLibraryItem.id)).where(KbLibraryItem.library_id == l.id)
                )
            ).scalar_one()
        entry_counts[l.id] = int(n or 0)
    items = []
    for l in libs:
        # 本书是否已启用（库卡「本书已启用」徽章；novel_id 缺省＝账号级浏览）
        bound = 0
        if novel_id:
            bound = 1 if (
                await db.execute(
                    select(KbBookBinding.id).where(
                        KbBookBinding.novel_id == novel_id,
                        KbBookBinding.library_id == l.id,
                        KbBookBinding.enabled.is_(True),
                    )
                )
            ).scalar_one_or_none() else 0
        items.append(
            {
                "id": l.id,
                "genre": l.genre,
                "concept": l.concept,
                "name": l.name,
                "purpose": l.purpose,
                "contract": l.contract,
                "enabled": l.enabled,
                "entry_count": entry_counts.get(l.id, 0),
                "bound_novels": bound_counts.get(l.id, 0),
                "bound_in_book": bound,
            }
        )
    return {"ok": True, "data": items}


# ─── 全局图（c-kb-organize 批7：聚合＋下钻；关系边随 AI 整理二阶段）──


@router.get("/graph/aggregate")
async def graph_aggregate_api(
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """聚合视图：题材×概念格子节点（默认首屏 ≤80 节点内）＋题材—格子层级边。"""
    uid = _user(user)
    official = ai_access_granted("kb-official")
    counts = await genre_counts(db, user_id=uid, include_baseline=official)
    # 格子计数：用户条目 ∪ 基线层（PRO 起；标准/免费档只看自己的条目）
    rows = (
        await db.execute(
            select(KbEntry.genre, KbEntry.concept, func.count(KbEntry.id)).where(
                KbEntry.user_id == uid, KbEntry.status == "active"
            ).where(visible_knowledge_filter()).group_by(KbEntry.genre, KbEntry.concept)
        )
    ).all()
    cells: dict[tuple[str, str], int] = {(g, c): int(n) for g, c, n in rows}
    if official:
        from kb.merged import baseline_cell_counts

        for key, n in (await baseline_cell_counts(db, user_id=uid)).items():
            cells[key] = cells.get(key, 0) + n
    nodes = []
    links = []
    for (genre, concept), n in cells.items():
        gid = f"genre:{genre or '_general'}"
        cid = f"cell:{genre or '_general'}:{concept}"
        nodes.append({"id": cid, "kind": "cell", "genre": genre or "", "concept": concept, "count": int(n)})
        links.append({"source": gid, "target": cid})
    seen = set()
    for lnk in links:
        gid = lnk["source"]
        if gid in seen:
            continue
        seen.add(gid)
        gname = "" if gid == "genre:_general" else gid.removeprefix("genre:")
        nodes.append({
            "id": gid, "kind": "genre", "genre": gname, "concept": "",
            "count": int(counts.get(gname, 0)),
        })
    return {"ok": True, "data": {"nodes": nodes, "links": links}}


@router.get("/graph/cell")
async def graph_cell_api(
    genre: str = "",
    concept: str = "",
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """下钻：一个格子里的条目节点（悬停邻域高亮在前端；条目—格子边前端补）。"""
    uid = _user(user)
    entries, _cursor = await list_entries(
        db, user_id=uid, genre=genre, concept=concept, limit=100, include_material=False,
        include_baseline=ai_access_granted("kb-official"),
    )
    nodes = [
        {
            "id": e.id,
            "kind": "entry",
            "genre": e.genre,
            "concept": e.concept,
            "title": e.title or e.instruction[:20],
            "scope": "scene" if json.loads(e.when_json or "{}") else "base",
        }
        for e in entries
    ]
    return {"ok": True, "data": {"nodes": nodes}}


# ─── 角色库迁移（c-kb-character-migration 批6）──────────────


@router.post("/migrate-library")
async def migrate_library_api(
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """角色库全量 → 知识库条目（幂等，可重复执行）。"""
    from kb.migrate_library import migrate_character_library

    result = await migrate_character_library(db, user_id=_user(user))
    return {"ok": True, "data": result}


# ─── 条目编辑/删除（c-kb-character-migration 刀2a）──────────


class UpdateEntryRequest(BaseModel):
    rev: int | None = None
    title: str | None = None
    instruction: str | None = None
    payload: dict[str, Any] | None = None
    example: str | None = None
    negative_example: str | None = None
    when_json: dict[str, Any] | None = None


@router.patch("/entries/{entry_id}")
async def update_entry_api(
    entry_id: str,
    body: UpdateEntryRequest,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    uid = _user(user)
    entry, gate, error = await update_entry(
        db, user_id=uid, entry_id=entry_id,
        rev=body.rev, title=body.title, instruction=body.instruction,
        payload=body.payload, example=body.example,
        negative_example=body.negative_example, when_json=body.when_json,
    )
    if error and error.get("code") == "not_found":
        # 书级副本编辑路径（c-agent-kb-memory 1.3）：独立存储不回写账号库；
        # 写完立即按 source_baseline_json 重算并持久 local_modified。
        from kb.book_sync import update_book_copy_local

        entry, gate, error = await update_book_copy_local(
            db, user_id=uid, entry_id=entry_id,
            rev=body.rev, title=body.title, instruction=body.instruction,
            payload=body.payload, example=body.example,
            negative_example=body.negative_example, when_json=body.when_json,
        )
    if error:
        if error["code"] == "not_found":
            raise HTTPException(404, "Entry not found")
        if error["code"] == "rev_conflict":
            raise HTTPException(409, detail={"message": "内容已被另一处改过，刷新后再试", "code": "rev_conflict", "rev": error["current_rev"]})
        if error["code"] == "payload":
            raise HTTPException(422, detail={"message": error.get("message") or "内容校验未通过"})
        raise HTTPException(422, detail={"message": "入库校验未通过", "errors": gate.errors, "warnings": gate.warnings})
    data = _entry_dict(entry)
    if hasattr(entry, "local_modified"):
        data.update({
            "local_modified": bool(entry.local_modified),
            "source_version": int(entry.source_version or 0),
            "source_state": entry.source_state,
            "resolved_source_version": entry.resolved_source_version,
            "novel_id": entry.novel_id,
        })
    return {"ok": True, "data": data}


@router.delete("/entries/{entry_id}")
async def delete_entry_api(
    entry_id: str,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    uid = _user(user)
    removed = await delete_entry(db, user_id=uid, entry_id=entry_id)
    if not removed:
        from kb.book_sync import archive_book_copy_local

        removed = await archive_book_copy_local(db, user_id=uid, entry_id=entry_id)
    if not removed:
        raise HTTPException(404, "Entry not found")
    return {"ok": True, "data": {"deleted": entry_id}}


# ─── 基线条目覆盖（c-kb-baseline 批B）：写时复制 ───────────


class BaselineOverrideRequest(BaseModel):
    action: str  # hide | edit
    instruction: str = ""


@router.put("/entries/{entry_id}/baseline-override")
async def set_baseline_override_api(
    entry_id: str,
    body: BaselineOverrideRequest,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """隐藏／存副本（编辑基线＝在用户层物化副本，官方原件不变）。

    只读层条目 SHALL 无编辑与删除：本端点是基线层唯一写口，且只写用户层。
    """
    from kb.merged import set_overlay

    result = await set_overlay(
        db, user_id=_user(user), entry_id=entry_id,
        action=body.action, instruction=body.instruction,
    )
    if result.get("error") == "not_found":
        raise HTTPException(404, "Entry not found")
    if result.get("error") == "action":
        raise HTTPException(422, detail={"message": "不支持的覆盖动作"})
    if result.get("error") == "gate":
        raise HTTPException(422, detail={"message": result.get("message") or "内容校验未通过"})
    return {"ok": True, "data": {"entry_id": entry_id, "action": body.action}}


@router.delete("/entries/{entry_id}/baseline-override")
async def clear_baseline_override_api(
    entry_id: str,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """恢复默认／恢复官方版：删覆盖记录，原件重新透出（基线层零变化）。"""
    from kb.merged import clear_overlay

    result = await clear_overlay(db, user_id=_user(user), entry_id=entry_id)
    if result.get("error") == "not_found":
        raise HTTPException(404, "Entry not found")
    return {"ok": True, "data": {"entry_id": entry_id, "restored": True}}


# ─── 原型使用计数（c-kb-character 批4）─────────────────────


@router.post("/entries/{entry_id}/prototype-use")
async def prototype_use_api(
    entry_id: str,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """用作原型计数回写：KbPref.adopt_count 累加（账号级，跨书共享）。"""
    uid = _user(user)
    e = await get_entry(db, user_id=uid, entry_id=entry_id)
    if not e or e.concept != "角色设定":
        raise HTTPException(404, "原型不存在")
    from datetime import datetime

    pref = (
        await db.execute(select(KbPref).where(KbPref.user_id == uid, KbPref.entry_id == entry_id))
    ).scalar_one_or_none()
    if pref:
        pref.adopt_count += 1
        pref.last_used_at = datetime.utcnow()
    else:
        pref = KbPref(user_id=uid, entry_id=entry_id, weight=1.0, adopt_count=1, last_used_at=datetime.utcnow())
        db.add(pref)
    await db.commit()
    return {"ok": True, "data": {"entry_id": entry_id, "adopt_count": pref.adopt_count}}


# ─── 书内绑定（c-kb-snapshot 批3：启用落设定）──────────────


class BindRequest(BaseModel):
    novel_id: str = ""
    library_id: str = ""


@router.post("/bindings")
async def bind_library_api(
    body: BindRequest,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    uid = _user(user)
    project = await get_novel(db, body.novel_id, uid)
    if not project:
        raise HTTPException(404, "Project not found")
    from kb.snapshot import bind_library

    binding, info, error = await bind_library(
        db,
        user_id=uid,
        novel_id=body.novel_id,
        root_path=project.root_path,
        library_id=body.library_id,
    )
    if error:
        raise HTTPException(404, error)
    return {"ok": True, "data": {"binding_id": binding.id, **info}}


@router.get("/bindings")
async def list_bindings_api(
    novel_id: str = "",
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    uid = _user(user)
    project = await get_novel(db, novel_id, uid)
    if not project:
        raise HTTPException(404, "Project not found")
    from kb.snapshot import list_bindings

    return {"ok": True, "data": await list_bindings(db, novel_id=novel_id)}


@router.post("/bindings/{binding_id}/sync")
async def sync_binding_api(
    binding_id: str,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    uid = _user(user)
    binding = (
        await db.execute(
            select(KbBookBinding).where(KbBookBinding.id == binding_id)
        )
    ).scalar_one_or_none()
    if not binding:
        raise HTTPException(404, "Binding not found")
    project = await get_novel(db, binding.novel_id, uid)
    if not project:
        raise HTTPException(404, "Project not found")
    from kb.snapshot import sync_binding

    result = await sync_binding(db, binding, project.root_path)
    if result.get("error"):
        raise HTTPException(409, result["error"])
    return {"ok": True, "data": result}


@router.delete("/bindings/{binding_id}")
async def unbind_api(
    binding_id: str,
    novel_id: str = "",
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    uid = _user(user)
    project = await get_novel(db, novel_id, uid)
    if not project:
        raise HTTPException(404, "Project not found")
    from kb.snapshot import unbind

    removed = await unbind(db, novel_id=novel_id, binding_id=binding_id)
    if not removed:
        raise HTTPException(404, "Binding not found")
    return {"ok": True, "data": {"unbound": binding_id}}


@router.post("/entries/{entry_id}/pref")
async def set_pref_api(
    entry_id: str,
    body: dict,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """有用/没用回写（c-kb-write-block C3）：kb_prefs 账号级 (user_id, entry_id)。

    useful=True→adopt_count+1，否则 drop_count+1；weight 存当前有用率
    （采纳/(采纳+弃用)，下限 0.2）。可重复调用＝可改口。
    基线条目同样可反馈（反馈记在代理 id 上，供官方修订聚合，c-kb-baseline 批B）。"""
    from models.kb import KbEntry, KbPref

    uid = _user(user)
    # 双域（c-kb-book-scope 批B）：副本 id 优先查书级（novel_id 归属校验防跨书打标），
    # miss 回退账号级（存量语义）

    copy = (
        await db.execute(
            select(KbBookEntry).where(
                KbBookEntry.id == entry_id,
                KbBookEntry.user_id == uid,
                KbBookEntry.status == "active",
            )
        )
    ).scalar_one_or_none()
    entry = (
        await db.execute(
            select(KbEntry).where(
                KbEntry.id == entry_id, KbEntry.user_id == uid, KbEntry.status == "active"
            )
        )
    ).scalar_one_or_none() if copy is None else copy
    if entry is None:
        from kb.merged import get_merged_entry

        if await get_merged_entry(db, user_id=uid, entry_id=entry_id) is None:
            raise HTTPException(404, "Entry not found")
    useful = bool(body.get("useful"))
    pref = (
        await db.execute(
            select(KbPref).where(KbPref.user_id == uid, KbPref.entry_id == entry_id)
        )
    ).scalar_one_or_none()
    if pref is None:
        pref = KbPref(user_id=uid, entry_id=entry_id)
        db.add(pref)
    if useful:
        pref.adopt_count = (pref.adopt_count or 0) + 1
    else:
        pref.drop_count = (pref.drop_count or 0) + 1
    total = (pref.adopt_count or 0) + (pref.drop_count or 0)
    pref.weight = max(0.2, (pref.adopt_count or 0) / total) if total else 1.0
    pref.last_used_at = func.now()
    await db.commit()
    return {
        "ok": True,
        "data": {
            "entry_id": entry_id,
            "adopt_count": pref.adopt_count,
            "drop_count": pref.drop_count,
            "useful_rate": round(pref.weight, 3),
        },
    }


@router.get("/match-runs")
async def match_runs_api(
    novel_id: str = "",
    chapter_ref: str = "",
    limit: int = 10,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """选择运行清单（c-kb-write-block C3）：逐条目留痕供前端只读区与反馈回显。"""
    from models.kb import KbMatchItem, KbMatchRun

    uid = _user(user)
    # kb_match_runs 无 user_id 列（书级级联）——归属经 Novel join 认证
    from models.project import Novel as _Novel

    stmt = (
        select(KbMatchRun)
        .join(_Novel, _Novel.id == KbMatchRun.novel_id)
        .where(_Novel.user_id == uid)
    )
    if novel_id:
        stmt = stmt.where(KbMatchRun.novel_id == novel_id)
    if chapter_ref:
        stmt = stmt.where(KbMatchRun.chapter_ref == chapter_ref)
    stmt = stmt.order_by(KbMatchRun.created_at.desc(), KbMatchRun.id.desc()).limit(max(1, min(limit, 50)))
    runs = (await db.execute(stmt)).scalars().all()
    out = []
    for r in runs:
        items = (
            await db.execute(
                select(KbMatchItem).where(KbMatchItem.run_id == r.id).order_by(KbMatchItem.id)
            )
        ).scalars().all()
        out.append(
            {
                "run_id": r.id,
                "novel_id": r.novel_id,
                "chapter_ref": r.chapter_ref,
                "brief_hash": r.brief_hash,
                "scene": r.scene,
                "emotion": r.emotion,
                "chapter_pos": r.chapter_pos,
                "status": r.status,
                "created_at": r.created_at.isoformat() if r.created_at else "",
                "items": [
                    {
                        "clause": i.clause,
                        "entry_id": i.entry_id,
                        "decision": i.decision,
                        "score": i.score,
                        "reason": i.reason,
                    }
                    for i in items
                ],
            }
        )
    return {"ok": True, "data": {"runs": out}}


# ─── 知识整理（c-kb-organize 批C：手动触发/状态/待确认清单/采纳与反馈/条目图） ──


@router.post("/organize/run")
async def organize_run_api(
    body: dict,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """手动整理一次（幂等：该题材 running 中返回提示不重复跑）。full=True 走全量深度。"""
    from kb.organize import run_manual

    genre = str(body.get("genre") or "").strip()
    if not genre:
        raise HTTPException(400, "缺 genre")
    result = await run_manual(
        db, user_id=_user(user), genre=genre, full=bool(body.get("full"))
    )
    if not result.get("ok") and result.get("code") == "running":
        return {"ok": True, "data": {"skipped": True, "message": result["message"]}}
    if not result.get("ok"):
        raise HTTPException(502, result.get("message") or "整理失败")
    return {"ok": True, "data": result}


@router.get("/organize/status")
async def organize_status_api(
    genre: str = "",
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    from kb.organize import organize_status

    if not genre:
        raise HTTPException(400, "缺 genre")
    return {"ok": True, "data": await organize_status(db, user_id=_user(user), genre=genre)}


@router.get("/organize/findings")
async def organize_findings_api(
    genre: str = "",
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """待确认清单：pending 关系＋四类建议汇聚（作家逐条采纳/忽略）。"""
    from kb.organize import list_pending

    return {"ok": True, "data": await list_pending(db, user_id=_user(user), genre=genre)}


@router.post("/organize/findings/{finding_id}/adopt")
async def organize_finding_adopt_api(
    finding_id: str,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """采纳建议（merge/reclass/quality 动数据；subconcept 仅落状态）。"""
    from kb.organize import adopt_finding

    ok, message = await adopt_finding(db, user_id=_user(user), finding_id=finding_id)
    if not ok:
        raise HTTPException(404 if message == "not_found" else 409, message)
    return {"ok": True, "data": {"message": message}}


@router.post("/organize/findings/{finding_id}/ignore")
async def organize_finding_ignore_api(
    finding_id: str,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """忽略建议：同签名不再提出（条目实质更新后可再提）。"""
    from kb.organize import ignore_finding

    if not await ignore_finding(db, user_id=_user(user), finding_id=finding_id):
        raise HTTPException(404, "not_found")
    return {"ok": True, "data": {"message": "已忽略"}}


@router.post("/relations/{relation_id}/adopt")
async def organize_relation_adopt_api(
    relation_id: str,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """待确认关系 → 生效（进全局图与计数）。"""
    from kb.organize import adopt_pending_relation

    ok, message = await adopt_pending_relation(db, user_id=_user(user), relation_id=relation_id)
    if not ok:
        raise HTTPException(404 if message == "not_found" else 409, message)
    return {"ok": True, "data": {"message": message}}


@router.post("/relations/{relation_id}/reject")
async def organize_relation_reject_api(
    relation_id: str,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """否决待确认关系（archived，不删行）。"""
    from kb.organize import reject_pending_relation

    ok, message = await reject_pending_relation(db, user_id=_user(user), relation_id=relation_id)
    if not ok:
        raise HTTPException(404 if message == "not_found" else 409, message)
    return {"ok": True, "data": {"message": message}}


@router.get("/entries/{entry_id}/relations")
async def entry_relations_api(
    entry_id: str,
    status: str = "all",
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """条目详情的关系列表（active＋pending；merged 条目附合并指向）。

    ?status=active 只回生效关系（c-kb-relations-view 知识视图段）。
    """
    from kb.organize import entry_relations

    if status not in ("all", "active"):
        raise HTTPException(422, "status 只支持 all / active")
    data = await entry_relations(
        db, user_id=_user(user), entry_id=entry_id, status=status
    )
    if data.get("error"):
        raise HTTPException(404, "Entry not found")
    return {"ok": True, "data": data}


@router.post("/relations/{relation_id}/feedback")
async def organize_relation_feedback_api(
    relation_id: str,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """「这条不对」：落签名反馈，下次整理降低同类候选权重；关系本体不动。"""
    from kb.organize import relation_feedback

    ok, message = await relation_feedback(db, user_id=_user(user), relation_id=relation_id)
    if not ok:
        raise HTTPException(404, "not_found")
    return {"ok": True, "data": {"message": message}}


@router.get("/graph/entries")
async def graph_entries_api(
    genre: str = "",
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """条目图：题材内 active 条目为节点、active 关系为边（≤500 按置信降序）。"""
    from kb.organize import graph_entries

    return {"ok": True, "data": await graph_entries(db, user_id=_user(user), genre=genre)}

@router.post("/book-scope/import")
async def import_book_scope_api(
    body: dict,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """存量书补平（c-kb-book-scope 批C）：按书题材把账号库「命中＋通用」增量导入
    书级副本（幂等，只补新条）。非流式出口（来源行一键导入）。"""
    from models.project import Novel as _Novel

    uid = _user(user)
    novel_id = str(body.get("novel_id") or "")
    novel = await db.get(_Novel, novel_id)
    if novel is None or novel.user_id != uid or novel.status == "deleted":
        raise HTTPException(404, "Book not found")
    from kb.book_scope import import_genre_knowledge, novel_genre

    result = await import_genre_knowledge(
        db, novel_id=novel_id, user_id=uid, genre=await novel_genre(novel.root_path),
        include_baseline=ai_access_granted("kb-official"),
    )
    return {"ok": True, "data": result}


@router.post("/book-scope/import/stream")
async def import_book_scope_stream_api(
    body: dict,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """题材知识导入进度流（c-kb-book-scope 弹窗二选一）：SSE 逐概念组下发进度。

    事件：phase(copy,total) → phase(copy,concept,done,total)×N → phase(baseline)
    → done{imported,skipped,...}；流内失败以 error 事件收尾（前端可读）。"""
    from fastapi.responses import StreamingResponse

    from models.project import Novel as _Novel

    uid = _user(user)
    novel_id = str(body.get("novel_id") or "")
    novel = await db.get(_Novel, novel_id)
    if novel is None or novel.user_id != uid or novel.status == "deleted":
        raise HTTPException(404, "Book not found")
    from kb.book_scope import novel_genre, stream_import_genre_knowledge

    genre = await novel_genre(novel.root_path)

    async def _gen():
        try:
            async for ev in stream_import_genre_knowledge(
                db, novel_id=novel_id, user_id=uid, genre=genre,
                include_baseline=ai_access_granted("kb-official"),
            ):
                yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
        except Exception as e:  # noqa: BLE001 —— 流内失败以事件收尾，不静默断流
            yield (
                "data: "
                + json.dumps(
                    {"type": "error", "message": str(e) or "导入失败"},
                    ensure_ascii=False,
                )
                + "\n\n"
            )

    return StreamingResponse(
        _gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/book-scope/decline")
async def book_scope_decline_api(
    body: dict,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """弹窗二选一里的「我自己设定」：落 declined 标记，设定页不再自动弹窗
    （来源行保留手动导入出口）。"""
    from models.project import Novel as _Novel

    uid = _user(user)
    novel_id = str(body.get("novel_id") or "")
    novel = await db.get(_Novel, novel_id)
    if novel is None or novel.user_id != uid or novel.status == "deleted":
        raise HTTPException(404, "Book not found")
    from kb.book_scope import write_import_declined

    declined = bool(body.get("declined", True))
    await write_import_declined(novel.root_path, declined)
    return {"ok": True, "data": {"declined": declined}}


@router.get("/book-scope/diff")
async def book_scope_diff_api(
    novel_id: str = "",
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """「库有 N 条新增」差异计数＋导入决策（c-kb-book-scope）：题材命中未复制的
    active 条目数；declined=作家已选过「我自己设定」。"""
    from models.project import Novel as _Novel

    uid = _user(user)
    novel = await db.get(_Novel, novel_id)
    if novel is None or novel.user_id != uid or novel.status == "deleted":
        raise HTTPException(404, "Book not found")
    from kb.book_scope import load_import_state, novel_genre, read_import_declined

    genre = await novel_genre(novel.root_path)
    # 差异＝merged 视图（用户条目∪基线层，PRO 起）里尚未复制进本书的条数——与导入同一口径
    _sources, todo = await load_import_state(
        db, novel_id=novel_id, user_id=uid, genre=genre,
        include_baseline=ai_access_granted("kb-official"),
    )
    new_count = len(todo)
    declined = await read_import_declined(novel.root_path)
    return {
        "ok": True,
        "data": {"new_count": int(new_count or 0), "declined": declined},
    }


@router.get("/book-scope/sync-preview")
async def book_scope_sync_preview_api(
    novel_id: str = "",
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """书级知识同步预览（c-agent-kb-memory 1.3）：固定六组三方差异、只读。

    唯一入口由「设定 › 书级知识」面板调用；include_baseline 按当前 kb-official
    门禁传入（未授权时官方来源仅标可见性、不泄露内容也不进新增）。"""
    from kb.book_scope import novel_genre
    from kb.book_sync import preview_book_knowledge_sync
    from models.project import Novel as _Novel

    uid = _user(user)
    novel = await db.get(_Novel, novel_id)
    if novel is None or novel.user_id != uid or novel.status == "deleted":
        raise HTTPException(404, "Book not found")
    data = await preview_book_knowledge_sync(
        db, novel_id=novel_id, user_id=uid,
        genre=await novel_genre(novel.root_path),
        include_baseline=ai_access_granted("kb-official"),
    )
    return {"ok": True, "data": data}


@router.get("/book-scope/entries")
async def book_scope_entries_api(
    novel_id: str = "",
    limit: int = 200,
    offset: int = 0,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """本书知识副本的只读列表（c-book-knowledge）：按书隔离，仅返回 active 副本。"""
    import json

    from models.kb import KbBaselineEntry, KbBookEntry
    from models.project import Novel as _Novel

    uid = _user(user)
    novel = await db.get(_Novel, novel_id)
    if novel is None or novel.user_id != uid or novel.status == "deleted":
        raise HTTPException(404, "Book not found")
    limit = max(1, min(int(limit), 500))
    offset = max(0, int(offset))
    base_conds = (
        KbBookEntry.novel_id == novel_id,
        KbBookEntry.user_id == uid,
        KbBookEntry.status == "active",
    )
    total = int(
        await db.scalar(select(func.count()).select_from(KbBookEntry).where(*base_conds))
        or 0
    )
    concept_order = case(
        (KbBookEntry.concept == "手法", 0),
        (KbBookEntry.concept == "文风", 1),
        (KbBookEntry.concept == "文笔", 2),
        (KbBookEntry.concept == "世界设定", 3),
        (KbBookEntry.concept == "角色设定", 4),
        else_=99,
    )
    rows = (
        await db.execute(
            select(KbBookEntry)
            .where(*base_conds)
            .order_by(concept_order, KbBookEntry.title, KbBookEntry.id)
            .offset(offset)
            .limit(limit)
        )
    ).scalars().all()

    def _json_obj(raw: str) -> dict:
        try:
            value = json.loads(raw or "{}")
        except (TypeError, ValueError):
            return {}
        return value if isinstance(value, dict) else {}

    missing_source_keys = [
        row.src_key
        for row in rows
        if row.src_key and not _json_obj(row.source_baseline_json).get("layer")
    ]
    baseline_keys: set[str] = set()
    if missing_source_keys:
        baseline_keys = set(
            (
                await db.scalars(
                    select(KbBaselineEntry.entry_id).where(
                        KbBaselineEntry.entry_id.in_(missing_source_keys)
                    )
                )
            ).all()
        )
    items = []
    for row in rows:
        baseline = _json_obj(row.source_baseline_json)
        items.append(
            {
                "id": row.id,
                "novel_id": row.novel_id,
                "title": row.title or "",
                "concept": row.concept or "",
                "concept_id": row.concept_id or "",
                "genre": row.genre or "",
                "definition": row.definition or "",
                "instruction": row.instruction or "",
                "example": row.example or "",
                "negative_example": row.negative_example or "",
                "payload": _json_obj(row.payload_json),
                "when": _json_obj(row.when_json),
                "evidence": row.evidence or "",
                "source_kind": row.src_kind or "",
                "source_key": row.src_key or "",
                "source_ref": row.src_ref or "",
                "source_novel_name": row.src_novel_name or "",
                "origin": row.origin or "",
                "source_layer": str(
                    baseline.get("layer")
                    or ("baseline" if row.src_key in baseline_keys else "account")
                ),
                "source_version": int(row.source_version or 0),
                "local_modified": bool(row.local_modified),
                "source_state": row.source_state or "available",
                "resolved_source_version": row.resolved_source_version,
                "version": int(row.version or 0),
                "rev": int(row.rev or 0),
                "updated_at": row.updated_at.isoformat() if row.updated_at else None,
            }
        )
    return {
        "ok": True,
        "data": {
            "count": len(items),
            "total": total,
            "has_more": offset + len(items) < total,
            "items": items,
        },
    }


@router.post("/book-scope/sync-apply")
async def book_scope_sync_apply_api(
    body: dict = Body(...),
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """应用作者选中的书级知识同步项（未选中的不动；冲突须逐条显式动作）。"""
    from kb.book_scope import novel_genre
    from kb.book_sync import BookSyncError, apply_book_knowledge_sync
    from models.project import Novel as _Novel

    uid = _user(user)
    novel_id = str(body.get("novel_id") or "")
    novel = await db.get(_Novel, novel_id)
    if novel is None or novel.user_id != uid or novel.status == "deleted":
        raise HTTPException(404, "Book not found")
    try:
        data = await apply_book_knowledge_sync(
            db, novel_id=novel_id, user_id=uid,
            decisions=body.get("decisions") or [],
            genre=await novel_genre(novel.root_path),
            include_baseline=ai_access_granted("kb-official"),
        )
    except BookSyncError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True, "data": data}


# ── 知识 v2：归档/恢复/实例（c-kb-knowledge-v2）─────────────────────────


@router.post("/entries/{entry_id}/archive")
async def archive_entry_api(
    entry_id: str,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: dict = Depends(get_current_user),
):
    ok = await knowledge_service.archive_knowledge(db, user_id=_user(user), entry_id=entry_id)
    if not ok:
        return JSONResponse(status_code=404, content={"ok": False, "error": "知识不存在或已归档"})
    return {"ok": True, "entry_id": entry_id}


@router.post("/entries/{entry_id}/restore")
async def restore_entry_api(
    entry_id: str,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: dict = Depends(get_current_user),
):
    ok = await knowledge_service.restore_knowledge(db, user_id=_user(user), entry_id=entry_id)
    if not ok:
        return JSONResponse(status_code=404, content={"ok": False, "error": "知识不存在或未归档"})
    return {"ok": True, "entry_id": entry_id}


@router.get("/entries/{entry_id}/instances")
async def list_instances_api(
    entry_id: str,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: dict = Depends(get_current_user),
):
    uid = _user(user)
    # c-agent-kb-memory 2.3：实例路由按所属 kb_entries 做账号归属校验——跨账号
    # entry_id 不能读实例（404，不返回内容/空列表冒充成功）。
    if await get_entry(db, user_id=uid, entry_id=entry_id) is None:
        return JSONResponse(
            status_code=404, content={"ok": False, "error": "知识不存在或无权访问"}
        )
    rows = await knowledge_service.list_instances(
        db, knowledge_id=entry_id, user_id=uid
    )
    return {"ok": True, "data": {"instances": [
        {"id": r.id, "text": r.text, "source_kind": r.source_kind,
         "source_novel": r.source_novel, "source_chapter": r.source_chapter,
         "quote": r.quote, "fields_json": r.fields_json, "sort": r.sort}
        for r in rows
    ]}}


@router.post("/entries/{entry_id}/instances")
async def add_instance_api(
    entry_id: str,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: dict = Depends(get_current_user),
    body: dict[str, Any] = Body(...),
):
    uid = _user(user)
    # 归属校验走 service 同一口径（kb_entries 主键 + user_id）：跨账号 id 不可写。
    inst = await knowledge_service.add_instance(
        db, knowledge_id=entry_id, user_id=uid,
        text=body.get("text", ""),
        source_kind=body.get("source_kind", "拆书"),
        source_novel=body.get("source_novel", ""),
        source_chapter=body.get("source_chapter", ""),
        quote=body.get("quote", ""),
        sort=body.get("sort", 0),
    )
    if inst is None:
        return JSONResponse(
            status_code=404, content={"ok": False, "error": "知识不存在或无权访问"}
        )
    return {"ok": True, "instance": {"id": inst.id, "text": inst.text}}


@router.get("/instances")
async def list_instances_flat_api(
    genre: str = "",
    concept: str = "",
    q: str = "",
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """跨知识实例行列表（c-kb-instance-list）——全量返回，无游标/分页字段。"""
    # 迁移/自愈挂点：实例臂是新列表 UI 的主查询（实例臂不发 /entries）——读面自愈
    # （迁移＋题材归一＋章锚剥除＋素材自指实例清理）必须在此可达，否则永不触发
    await ensure_legacy_migrated(db, user_id=_user(user))
    rows = await knowledge_service.list_instances_flat(
        db, user_id=_user(user), genre=genre, concept=concept, q=q,
    )
    return {"ok": True, "data": {"rows": rows}}


# ─── 知识总结（c-kb-summarize）：定期任务自动整理，知识直接生效 ──────────


class SummarizeRunRequest(BaseModel):
    genre: str


@router.post("/summarize/run")
async def summarize_run_api(
    body: SummarizeRunRequest,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    from kb.summarize import run_summarize

    genre = (body.genre or "").strip()
    if not genre:
        raise HTTPException(422, detail="总结需要题材")
    summary, error = await run_summarize(
        db, user_id=_user(user), genre=genre, trigger="manual"
    )
    if summary is None and error == "running":
        return {"ok": True, "data": {"skipped": True, "message": "该题材正在总结中"}}
    if error:
        return JSONResponse(status_code=503, content={"ok": False, "detail": error})
    return {"ok": True, "data": {**summary, "genre": genre}}


@router.get("/summarize/status")
async def summarize_status_api(
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    from kb.summarize import material_stats

    uid = _user(user)
    stats = await material_stats(db, user_id=uid)
    return {
        "ok": True,
        "data": {
            "materials_by_genre": stats,
            "threshold": 5,
        },
    }


# ─── 知识提炼（c-kb-refine）：「其他」暂存原始材料 → 归类进树／长新节点 ──


class RefineRunRequest(BaseModel):
    genre: str


@router.post("/refine/run")
async def refine_run_api(
    body: RefineRunRequest,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    from kb.refine import run_refine

    genre = (body.genre or "").strip()
    if not genre:
        raise HTTPException(422, detail="提炼需要题材")
    summary, error = await run_refine(db, user_id=_user(user), genre=genre, llm=True)
    if summary is None and error == "running":
        return {"ok": True, "data": {"skipped": True, "message": "该题材正在提炼中"}}
    if error:
        return JSONResponse(status_code=503, content={"ok": False, "detail": error})
    return {"ok": True, "data": {**summary, "genre": genre}}


# ─── 知识提炼任务（原型定稿 2026-11-08）：任务归任务清单，提炼＋关系梳理一炉 ──


class RefineTaskCreateRequest(BaseModel):
    genre: str


@router.post("/refine/tasks")
async def refine_task_create_api(
    body: RefineTaskCreateRequest,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """建知识提炼任务（queued）并投递后台执行；同题材未完成任务在跑则拒。"""
    from kb.refine_task import create_task, schedule

    genre = (body.genre or "").strip()
    if not genre:
        raise HTTPException(422, detail="提炼需要题材")
    task, error = await create_task(db, user_id=_user(user), genre=genre)
    if task is None:
        return JSONResponse(status_code=409, content={"ok": False, "detail": error})
    schedule(task["id"], user_id=_user(user), genre=genre)
    return {"ok": True, "data": task}


@router.get("/refine/tasks")
async def refine_task_list_api(
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    from kb.refine_task import list_tasks

    rows = await list_tasks(db, user_id=_user(user))
    return {"ok": True, "data": {"tasks": rows}}


@router.get("/refine/tasks/{task_id}")
async def refine_task_get_api(
    task_id: str,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    from kb.refine_task import get_task

    task = await get_task(db, user_id=_user(user), task_id=task_id)
    if task is None:
        raise HTTPException(404, detail="任务不存在")
    return {"ok": True, "data": task}


@router.post("/refine/tasks/{task_id}/cancel")
async def refine_task_cancel_api(
    task_id: str,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """取消 queued/running 任务：已归位的批保留，剩余留守其他。"""
    from kb.refine_task import cancel_task

    task, error = await cancel_task(db, user_id=_user(user), task_id=task_id)
    if task is None:
        return JSONResponse(status_code=409, content={"ok": False, "detail": error})
    return {"ok": True, "data": task}


@router.delete("/refine/tasks/{task_id}")
async def refine_task_delete_api(
    task_id: str,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    from kb.refine_task import delete_task

    error = await delete_task(db, user_id=_user(user), task_id=task_id)
    if error:
        return JSONResponse(status_code=409, content={"ok": False, "detail": error})
    return {"ok": True}


@router.get("/graph/tree")
async def graph_tree_api(
    genre: str = "",
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """知识树装配（c-kb-summarize 批E）：概念根 → 知识枝干（parent_id 逐层）＋六类关联边。

    素材行不进树；层级无上限（前端折叠是展示策略）；关联边只走既有六类关系。
    """
    from models.kb import KbRelation

    uid = _user(user)
    conds = [
        KbEntry.user_id == uid,
        KbEntry.status == "active",
        KbEntry.concept != "情节",
        visible_knowledge_filter(),
    ]
    if genre:
        conds.append(KbEntry.genre == genre)
    rows = (
        await db.execute(
            select(KbEntry).where(*conds).order_by(KbEntry.id)
        )
    ).scalars().all()
    rel_rows = (
        await db.execute(
            select(KbRelation.from_id, KbRelation.to_id, KbRelation.rel_type).where(
                KbRelation.user_id == uid,
                KbRelation.status == "active",
                KbRelation.rel_type.in_(("refines", "contradicts", "depends_on", "instance_of", "derived_from", "applies_to")),
            )
        )
    ).all()

    by_id = {e.id: e for e in rows}
    # 孤儿重挂：parent 行不在集内（被归档/删除）的知识重挂概念根——子树不随父消失
    for e in rows:
        pid = e.parent_id or ""
        if pid and pid not in by_id:
            e.parent_id = ""

    def _clean_def(e) -> str:
        """definition 剥「题材·标题——」前缀（懒物化落库时拼的，树面只留纯定义）。"""
        d = (getattr(e, "definition", "") or "")
        prefix = f"{e.genre}·{e.title}——"
        return d[len(prefix):] if prefix and d.startswith(prefix) else d

    def _node(e) -> dict:
        kids = [_node(k) for k in children.get(e.id, [])]
        return {
            "id": e.id,
            "kind": "knowledge",
            "title": e.title or (e.instruction or "")[:20],
            "concept": e.concept,
            "genre": e.genre,
            "definition": _clean_def(e)[:60],
            "children": kids,
        }

    children: dict[str | None, list] = {}
    for e in rows:
        children.setdefault(e.parent_id or None, []).append(e)

    # 单根装配（boss 2026-11-08 截图定罪：旧概念根装配把迁移镜像老知识行平铺在
    # 树根层、概念根无标题还飘游离箭头）——唯一根＝「写作知识」根行；孤儿
    # （parent_id 空且非根行，如老角色库迁移行）不进树（列表臂仍可见）；
    # 同级按发版树文件序排（笔法→世界→角色→其他），未收录标题排尾。
    # 谓词补 concept==""——根行是懒物化的 summary 行（concept 恒空串）；
    # 手录/改名行撞「写作知识」标题时 concept 必属六类，不会顶替真根（评审 P2）
    root_rows = [e for e in rows if not e.parent_id and e.title == "写作知识" and e.concept == ""]
    roots = []
    # c-kb-tree-cdn：树是 CDN 数据——未同步/损坏时排序降级为标题序，
    # 旧 DB 根行（用户数据）仍可展示，不 500。
    from kb.taxonomy import is_ready as taxonomy_ready
    from kb.tree_sync import tree_state

    tree_meta = tree_state()
    tax_order: dict[str, int] = {}
    if root_rows and taxonomy_ready():
        from kb.taxonomy import nodes as taxonomy_nodes

        # 注意：nodes() 是 key→节点 dict；序要取节点的 title（行上没有 key）
        tax_order = {n.get("title", ""): i for i, n in enumerate(taxonomy_nodes().values())}

        def _sort_key(e):
            return (0, tax_order.get(e.title, len(tax_order)), e.title)

        def _build(e) -> dict:
            kids = sorted(children.get(e.id, []), key=_sort_key)
            return {
                "id": e.id,
                "kind": "knowledge",
                "title": e.title or (e.instruction or "")[:20],
                "concept": e.concept,
                "genre": e.genre,
                "definition": _clean_def(e)[:60],
                "children": [_build(k) for k in kids],
            }

        if genre:
            # 选定题材：该题材自己的树（写作知识 → 笔法/世界/角色/其他）
            root_row = root_rows[0]
            roots.append(_build(root_row))
        else:
            # 全部题材（boss 2026-11-09：写作知识下就是题材分开各自的树）——
            # 总根「写作知识」→ 题材层（虚拟节点，只管开合）→ 各题材自己的树；
            # 树上看得见题材，不再随机只见一棵
            # 题材层按左栏 THEMES 同源定序（码点序会把「都市」排末位，评审 P2）
            theme_order = {name: i for i, name in enumerate(THEME_NAMES)}
            genre_nodes = []
            seen_genres: set[str] = set()
            for rr in sorted(root_rows, key=lambda e: theme_order.get(e.genre, len(theme_order))):
                subtree = _build(rr)
                seen_genres.add(rr.genre)
                genre_nodes.append({
                    "id": f"genre:{rr.genre or '_general'}",
                    "kind": "genre",
                    "title": rr.genre or "通用",
                    "concept": "",
                    "genre": rr.genre,
                    "definition": "",
                    "children": subtree["children"],
                })
            # 无根行题材（手录先行、未跑过总结）也合成虚拟题材节点——概念根树搬
            # 回落分支装配；否则该题材知识在全部题材视图整树缺席而单题材视图
            # 可见，自相矛盾（评审 P2）
            orphan_genres = sorted({e.genre for e in rows if e.genre and e.genre not in seen_genres},
                                   key=lambda g: theme_order.get(g, len(theme_order)))
            for g in orphan_genres:
                g_rows = [e for e in rows if e.genre == g]
                g_children_map: dict[str | None, list] = {}
                for e in g_rows:
                    g_children_map.setdefault(e.parent_id or None, []).append(e)
                g_roots = [e for e in g_children_map.get(None, []) if e.concept]
                genre_nodes.append({
                    "id": f"genre:{g}",
                    "kind": "genre",
                    "title": g,
                    "concept": "",
                    "genre": g,
                    "definition": "",
                    "children": [_node(x) for x in sorted(g_roots, key=lambda e: (e.concept, e.title))],
                })
            roots.append({
                "id": "kb-all",
                "kind": "root",
                "title": "写作知识",
                "concept": "",
                "genre": "",
                "definition": "按题材分开的各自的树",
                "children": genre_nodes,
            })
    else:
        # 老库未重洗（无根行）——回落旧概念根装配（不炸）
        root_groups: dict[tuple[str, str], list] = {}
        for e in children.get(None, []):
            root_groups.setdefault((e.genre, e.concept), []).append(e)
        for (g, c), items in sorted(root_groups.items()):
            roots.append({
                "id": f"root:{g or '_general'}:{c}",
                "kind": "root",
                "genre": g or "",
                "concept": c,
                "children": [_node(x) for x in items],
            })
    # 关联边（两端都在树内的才输出）
    edges = [
        {"source": f, "target": t, "rel_type": rt}
        for f, t, rt in rel_rows
        if f in by_id and t in by_id
    ]
    return {"ok": True, "data": {"roots": roots, "rel_edges": edges, "tree": tree_meta}}


# ─── 知识树同步（c-kb-tree-cdn）：树是 CDN 数据，端点只做诊断/手动触发 ──


@router.get("/tree/sync-status")
async def tree_sync_status_api(user: dict = Depends(get_current_user)):
    from kb.tree_sync import tree_state

    return {"ok": True, "data": tree_state()}


@router.get("/tree/probe")
async def tree_probe_api(user: dict = Depends(get_current_user)):
    from kb.tree_sync import probe_latest

    return {"ok": True, "data": await probe_latest()}


@router.post("/tree/sync")
async def tree_sync_api(user: dict = Depends(get_current_user)):
    from kb.tree_sync import sync_tree

    return {"ok": True, "data": await sync_tree()}
