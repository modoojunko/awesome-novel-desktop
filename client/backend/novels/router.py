import json
import os
import tempfile
import uuid
from dataclasses import asdict

from fastapi import APIRouter, Depends, File, HTTPException, Response, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy import delete as sa_delete
from sqlalchemy import select, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from ai_client import AITimeoutError, get_ai_client
from auth_local.deps import ai_feature, require_ai_access, require_project_limit
from auth_local.middleware import get_current_user
from db import get_db
from filesystem.storage import get_storage
from genres.theme_catalog import normalize_theme
from novels.importer import IMPORT_TEMPLATE_MD, parse_file
from novels.service import (
    build_project_tree,
    create_project,
    delete_project,
    finish_novel,
    get_novel,
    get_project_by_slug,
    list_projects,
    novel_to_dict,
    rename_project,
    reopen_novel,
    slugify,
)
from workflow.readiness import compute_readiness

router = APIRouter(prefix="/api/novels", tags=["novels"])

ai_router = APIRouter(prefix="/api/ai", tags=["ai"])


class CreateProjectBody(BaseModel):
    name: str
    synopsis: str = ""
    genre_profile: str = ""
    genre: str = ""  # 展示名（书架卡片类型胶囊），写入 story.yaml.genre
    source: str = "manual"


class SuggestMetaBody(BaseModel):
    premise: str


class RenameProjectBody(BaseModel):
    name: str


class UpdateStoryBody(BaseModel):
    synopsis: str = ""


class ArcVolumeRow(BaseModel):
    title: str = ""
    conflict: str = ""
    chapters: str = ""  # 字符串：数字或「待定」/?


class ArcEndingBody(BaseModel):
    scene: str = ""  # 问①：最后一幕，镜头里是什么画面
    hero: str = ""  # 问②：走到终点时，主角变成了什么样的人
    tone: str = ""  # 问③：想让读者心里留下什么感觉（自由文本）


class StoryArcBody(BaseModel):
    fullstory: str = ""  # 这本书从头到尾说什么（比简介更全、可剧透）
    ending: ArcEndingBody = ArcEndingBody()
    # premise：legacy 一句话主线（读侧归一进 fullstory，写侧由 fullstory 镜像回填）
    premise: str = ""
    # volumes：分卷规划已移交写作阶段（storyline-settings-v2）；仅接受旧客户端
    # 整份 PUT 时回传原值，本页不再读写新行
    volumes: list[ArcVolumeRow] = []


# 内容硬上限（防滥用；600 字为建议值不做硬校验）——storyline-settings-v2
ARC_FULLSTORY_MAX = 2000
ARC_ENDING_FIELD_MAX = 200


def _arc_normalize(arc: dict) -> dict:
    """story_arc 归一读：fullstory ?? premise（legacy 一句话主线升位为全景）。"""
    fullstory = str(arc.get("fullstory", "") or "").strip()
    premise = str(arc.get("premise", "") or "").strip()
    if not fullstory:
        fullstory = premise
    ending = arc.get("ending") if isinstance(arc.get("ending"), dict) else {}
    volumes = arc.get("volumes") if isinstance(arc.get("volumes"), list) else []
    return {
        "fullstory": fullstory,
        # premise 随行返回（双写镜像的读侧证据；保存后恒等于 fullstory）
        "premise": fullstory,
        "ending": {f: str(ending.get(f, "") or "").strip() for f in ("scene", "hero", "tone")},
        "volumes": [
            {f: str(v.get(f, "") or "") for f in ("title", "conflict", "chapters")}
            for v in volumes
            if isinstance(v, dict)
        ],
    }


def _arc_has_content(arc: dict) -> bool:
    """主线有有效内容：全景或结局三问任一非空（volumes 已移交写作阶段，不参与判定）。"""
    norm = _arc_normalize(arc)
    if norm["fullstory"]:
        return True
    return any(norm["ending"][f] for f in ("scene", "hero", "tone"))


GENRE_CORPUS_NAMES = {
    "suspense-crime": "悬疑刑侦",
    "urban-romance": "都市言情",
    "ancient-politics": "古风权谋",
    "scifi-apocalypse": "科幻末世",
    "xuanhuan": "传统玄幻",
    "xianxia": "东方仙侠",
    "western-fantasy": "西方奇幻",
    "urban-daily": "都市日常",
}


@router.post("", status_code=201)
async def create(
    body: CreateProjectBody,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    _limit: bool = Depends(require_project_limit),
):
    project = await create_project(
        db,
        user["id"],
        body.name,
        synopsis=body.synopsis,
        genre_profile=body.genre_profile,
        genre=body.genre,
        source=body.source,
    )
    return novel_to_dict(project)


@ai_router.post("/suggest-meta")
@ai_feature("ai-plan")
async def suggest_meta(
    body: SuggestMetaBody,
    user: dict = Depends(get_current_user),
    _: bool = Depends(require_ai_access),
    db: AsyncSession = Depends(get_db),
    _limit: bool = Depends(require_project_limit),
):
    """Given a story premise, suggest titles, synopsis, genre, and pen name."""
    from prompts import load_layers

    system, prompt = load_layers("suggest_meta")
    prompt = prompt.format(premise=body.premise)

    # 新版 API Key 多配置：get_ai_client() 优先从 api_configs 表读取（解密），
    # config.json 仅作迁移期兜底；未配置 Key 时 AIClient 构造抛 ValueError。
    try:
        client = await get_ai_client()
    except ValueError as e:
        raise HTTPException(503, f"AI service not configured — {e}")

    try:
        usage: dict = {}
        try:
            text = await client.chat(
                model="haiku",
                system=system,
                messages=[{"role": "user", "content": prompt}],
                max_tokens=1200,
                usage=usage,
                operation="suggest_meta",
            )
        except AITimeoutError:
            from api_configs.usage import record_usage

            await record_usage(
                db,
                user_id=user["id"],
                project_id=None,
                operation="suggest_meta_fail",
                model=client.model,
                tokens_in=usage.get("tokens_in", 0),
                tokens_out=usage.get("tokens_out", 0),
                force=True,
            )
            raise HTTPException(502, "AI 服务响应超时，请稍后重试")
        except Exception as e:  # noqa: BLE001 — 失败也留痕（调用已发生）
            from api_configs.usage import record_usage

            await record_usage(
                db,
                user_id=user["id"],
                project_id=None,
                operation="suggest_meta_fail",
                model=client.model,
                tokens_in=usage.get("tokens_in", 0),
                tokens_out=usage.get("tokens_out", 0),
                force=True,
            )
            raise HTTPException(502, f"AI suggestion failed: {e!s}") from e
        # Extract JSON from response (handle ```json fences)
        if "```" in text:
            text = text.split("```")[1]
            text = text.removeprefix("json")
        from api_configs.usage import record_usage

        await record_usage(
            db,
            user_id=user["id"],
            project_id=None,
            operation="suggest_meta",
            # 建书期豁免路径（无 novel_id）：记客户端实际模型（降级链结果）
            model=client.model,
            tokens_in=usage.get("tokens_in", 0),
            tokens_out=usage.get("tokens_out", 0),
        )
        return json.loads(text.strip())
    except ValueError as e:
        raise HTTPException(500, f"AI suggestion failed: {e!s}")


@router.get("")
async def list_all(
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    projects = await list_projects(db, user["id"])

    # 书架卡片富化（只读、附加字段，数据模型不动）：
    #   word_count — 章表 word_count 聚合
    #   synopsis   — story.yaml（创建/导入时写入）
    #   genre      — 题材展示名：新契约核心承诺优先，老书回退 story.yaml.genre / KV 题材；
    #                空值＝题材未设定，前端以「待定题材」占位（用户 2026-09-10 拍板）
    words: dict[str, int] = {}
    ch_count: dict[str, int] = {}
    arch_count: dict[str, int] = {}
    if projects:
        from collections import Counter

        from sqlalchemy.orm import load_only

        from models.chapter import Chapter

        # 主线口径（2026-09-17 拍板＋2026-09-17 rewrite 单源化）：回退/重写产生的
        # 旧稿支线章不计入字数/章数/归档数——书架卡片与工作台卷章树必须同结论
        ch_rows = (
            await db.scalars(
                select(Chapter)
                .where(
                    Chapter.project_id.in_([p.id for p in projects]),
                    Chapter.ghost_of.is_(None),
                )
                .options(
                    load_only(Chapter.project_id, Chapter.word_count, Chapter.status, Chapter.origin)
                )
            )
        ).all()
        counter = Counter()
        counts = Counter()
        archived = Counter()
        authored = Counter()
        authored_archived = Counter()
        for ch in ch_rows:
            key = str(ch.project_id)
            counter[key] += ch.word_count or 0
            counts[key] += 1
            if ch.status == "archived":
                archived[key] += 1
            if ch.origin != "import":
                authored[key] += 1
                if ch.status == "archived":
                    authored_archived[key] += 1
        words = dict(counter)
        ch_count = dict(counts)
        arch_count = dict(archived)
        authored_count = dict(authored)
        authored_arch_count = dict(authored_archived)

    kv_genres = await _batch_kv_genre_names(db, projects)
    core_promises = await _batch_core_promises(db, projects)
    storage = get_storage()
    out = []
    for p in projects:
        d = novel_to_dict(p)
        d["word_count"] = words.get(str(p.id), 0)
        # 章数/已归档章数按章表聚合覆盖（章表＝唯一事实源，novel 上的列只是缓存）：
        # 书架卡片阶段（stageFromChapters）与「打开书的落点」必须同结论，任何一处读旧缓存
        # 都会自相矛盾（如「卡片已归档 / 落点写作」）；同时自愈历史库里的漂移计数。
        d["total_chapters"] = ch_count.get(str(p.id), 0)
        d["total_archives"] = arch_count.get(str(p.id), 0)
        d["authored_total"] = authored_count.get(str(p.id), 0)
        d["authored_archived"] = authored_arch_count.get(str(p.id), 0)
        try:
            story = await storage.read_yaml(p.root_path, "story.yaml") or {}
        except Exception:
            story = {}
        d["synopsis"] = story.get("synopsis") or ""
        # 题材展示名：题材目录（story.yaml.genre/sub_genre，01 格选的「什么题材」）→
        # 老书核心承诺 → 老书 KV 题材名 → None（前端以「待定题材」占位）
        d["genre"] = (
            _compose_theme_label(story.get("genre"), story.get("sub_genre"))
            or core_promises.get(str(p.id))
            or kv_genres.get(str(p.id))
        )
        # 归一题材（c-library-genre-gate）：角色卡跨书门禁的前端过滤用；与卡片
        # genre_norm 同走 normalize_theme，源取 story.genre（与卡片题材继承同源）
        d["genre_norm"] = normalize_theme(story.get("genre"))
        out.append(d)
    from image_assets.service import current_cover_refs
    covers = await current_cover_refs(db, user["id"], [str(p.id) for p in projects])
    for d in out:
        d["cover"] = covers.get(d["id"])
    return out


def _compose_theme_label(theme: str | None, sub_type: str | None) -> str:
    """题材展示名＝**大类**（用户 2026-09-10 拍板「胶囊就显示大类」）。

    子类刻意不进展示位：卡片顶栏窄、且大类已足够定位一本书；子类在题材面板
    与注入里仍然是完整信息（`theme`/`sub_genre` 照常下发）。"""
    return (theme or "").strip()


async def _batch_core_promises(db: AsyncSession, projects) -> dict[str, str]:
    """新契约「题材」的核心承诺（novel_genre.core_promise），按 novel_id 批量取。

    题材自 D19 关系化后住 novel_genre 表；`core_promise` 是其中唯一可作短展示名的字段，
    且是题材面板第一格——空值即「题材未设定」，由前端以「待定题材」占位。
    """
    if not projects:
        return {}
    try:
        from models.novel_genre import NovelGenre

        rows = (
            await db.scalars(
                select(NovelGenre).where(
                    NovelGenre.novel_id.in_([p.id for p in projects])
                )
            )
        ).all()
        return {
            str(r.novel_id): (r.core_promise or "").strip()
            for r in rows
            if (r.core_promise or "").strip()
        }
    except Exception:
        return {}  # 表缺失/异常不 500，退化到历史来源


async def _batch_kv_genre_names(db: AsyncSession, projects) -> dict[str, str]:
    """project_settings KV key=genre → genres.name，按 root_path 批量对齐。"""
    if not projects:
        return {}
    try:
        from models.genre import Genre
        from models.project_setting import ProjectSetting

        settings = (
            await db.scalars(
                select(ProjectSetting).where(
                    ProjectSetting.root_path.in_([p.root_path for p in projects]),
                    ProjectSetting.key == "genre",
                )
            )
        ).all()
        gid_by_root: dict[str, str | None] = {}
        for row in settings:
            try:
                gid_by_root[row.root_path] = json.loads(row.content).get("genre_id")
            except Exception:
                gid_by_root[row.root_path] = None
        gids = {g for g in gid_by_root.values() if g}
        names = {}
        if gids:
            for g in (await db.scalars(select(Genre).where(Genre.id.in_(gids)))).all():
                names[g.id] = g.name
        return {
            str(p.id): names.get(gid_by_root[p.root_path])
            for p in projects
            if gid_by_root.get(p.root_path)
        }
    except Exception:
        return {}  # KV 缺失/损坏不 500，卡片少一个类型胶囊而已


@router.get("/by-slug/{slug}")
async def get_one_by_slug(
    slug: str,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    project = await get_project_by_slug(db, user["id"], slug)
    if not project:
        raise HTTPException(404, "Novel not found")
    data = novel_to_dict(project)
    from image_assets.service import current_cover_refs
    data["cover"] = (await current_cover_refs(db, user["id"], [project.id])).get(project.id)
    return data


@router.get("/{project_id}")
async def get_one(
    project_id: str,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    project = await get_novel(db, project_id, user["id"])
    if not project:
        raise HTTPException(404, "Novel not found")
    data = novel_to_dict(project)
    # BE-04：详情端点合并题材（project_settings KV + 全局 genres 表）；
    # KV 缺失/损坏 → genre/genre_name None，不 500（NovelBar 以 genre 优先于 type 展示）
    data["genre"] = None
    data["genre_name"] = None
    # 题材展示名（书内标签与书架卡片胶囊同源）：题材目录（01 大类/子类）→ 老书核心承诺
    # → 老书 story.yaml.genre / KV 题材名；空值＝题材未设定，前端以「待定题材」占位
    data["genre_label"] = None
    data["theme"] = ""
    data["sub_genre"] = ""
    try:
        from models.genre import Genre
        from models.novel_genre import NovelGenre
        from models.project_setting import ProjectSetting

        ng = await db.get(NovelGenre, project.id)
        if ng is not None and (ng.core_promise or "").strip():
            data["genre_label"] = ng.core_promise.strip()

        row = (
            await db.execute(
                select(ProjectSetting).where(
                    ProjectSetting.root_path == project.root_path,
                    ProjectSetting.key == "genre",
                )
            )
        ).scalar_one_or_none()
        if row is not None:
            cfg = json.loads(row.content)
            genre_id = cfg.get("genre_id")
            data["genre"] = genre_id
            if genre_id:
                g = (
                    await db.execute(select(Genre).where(Genre.id == genre_id))
                ).scalar_one_or_none()
                if g is not None:
                    data["genre_name"] = g.name
    except Exception:
        pass  # KV 缺失/损坏不 500

    try:
        story = await get_storage().read_yaml(project.root_path, "story.yaml") or {}
    except Exception:
        story = {}
    data["theme"] = story.get("genre") or ""
    data["sub_genre"] = story.get("sub_genre") or ""
    # 题材目录是展示名主来源（子类拼「大类 · 子类」）；无选题材时回落到核心承诺/KV 题材名
    data["genre_label"] = (
        _compose_theme_label(story.get("genre"), story.get("sub_genre"))
        or data["genre_label"]
        or data["genre_name"]
    )
    from image_assets.service import current_cover_refs
    data["cover"] = (await current_cover_refs(db, user["id"], [project.id])).get(project.id)
    return data


@router.patch("/{project_id}")
async def rename(
    project_id: str,
    body: RenameProjectBody,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Rename a novel (display name only — slug/root_path unchanged)."""
    new_name = body.name.strip()
    if not new_name:
        raise HTTPException(422, "书名不能为空")
    if len(new_name) > 200:
        raise HTTPException(422, "书名过长")
    project = await get_novel(db, project_id, user["id"])
    if not project:
        raise HTTPException(404, "Novel not found")
    if new_name == project.name:
        return novel_to_dict(project)  # idempotent same-name save
    renamed = await rename_project(db, project, new_name)
    return novel_to_dict(renamed)


@router.post("/{project_id}/finish")
async def finish(
    project_id: str,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """完本（works-finish-flow）：主线章全部归档后把书标为已完结（finished_at）。

    守卫与书架卡片判据同源（主线口径 ghost_of IS NULL）——卡片亮出「完本」的
    前提就是全归档，接口不放宽；旧稿支线章不挡完本也不计入。"""
    project = await get_novel(db, project_id, user["id"])
    if not project:
        raise HTTPException(404, "Novel not found")
    if project.finished_at:
        raise HTTPException(409, "这本书已完结，不用重复完本")
    from models.chapter import Chapter

    statuses = (
        await db.execute(
            select(Chapter.status, Chapter.origin).where(
                Chapter.project_id == project.id,
                Chapter.ghost_of.is_(None),
            )
        )
    ).all()
    authored = [(s, o) for s, o in statuses if o != "import"]
    authored_total = len(authored)
    authored_archived = sum(1 for s, _ in authored if s == "archived")
    if authored_total <= 0 or authored_archived < authored_total:
        raise HTTPException(409, "还没有写完自己的作者章，完本前先把作者章全部归档")
    finished = await finish_novel(db, project)
    return novel_to_dict(finished)


@router.post("/{project_id}/reopen")
async def reopen(
    project_id: str,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """撤完本（works-finish-flow）：清完结时间戳，书回到待完本/写作中（按章派生）。"""
    project = await get_novel(db, project_id, user["id"])
    if not project:
        raise HTTPException(404, "Novel not found")
    if not project.finished_at:
        raise HTTPException(409, "这本书还未完结，不能撤完本")
    reopened = await reopen_novel(db, project)
    return novel_to_dict(reopened)


@router.get("/{project_id}/story")
async def get_story(
    project_id: str,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Read story.yaml (synopsis etc.) for the synopsis card."""
    project = await get_novel(db, project_id, user["id"])
    if not project:
        raise HTTPException(404, "Novel not found")
    story = await get_storage().read_yaml(project.root_path, "story.yaml") or {}
    return {"synopsis": story.get("synopsis", "")}


@router.put("/{project_id}/story")
async def update_story(
    project_id: str,
    body: UpdateStoryBody,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Write story.yaml.synopsis (manual backfill — never triggers AI prefill)."""
    project = await get_novel(db, project_id, user["id"])
    if not project:
        raise HTTPException(404, "Novel not found")
    story = await get_storage().read_yaml(project.root_path, "story.yaml") or {}
    story["synopsis"] = body.synopsis.strip()
    await get_storage().write_yaml(project.root_path, "story.yaml", story)
    return {"ok": True, "synopsis": body.synopsis.strip()}


@router.get("/{project_id}/story/arc")
async def get_story_arc(
    project_id: str,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """读主线卡（story.yaml.story_arc，整存整取；空卡返回空结构；legacy premise 归一进 fullstory）。"""
    project = await get_novel(db, project_id, user["id"])
    if not project:
        raise HTTPException(404, "Novel not found")
    story = await get_storage().read_yaml(project.root_path, "story.yaml") or {}
    arc = story.get("story_arc")
    if not isinstance(arc, dict):
        arc = {}
    data = _arc_normalize(arc)
    return {**data, "has_content": _arc_has_content(data)}


@router.put("/{project_id}/story/arc")
async def update_story_arc(
    project_id: str,
    body: StoryArcBody,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """写主线卡（整份覆盖；空/待定均合法，不触发 AI；双写镜像保 legacy 读方）。

    legacy 兼容：旧客户端整份 PUT 只带 premise——按归一规则升位进 fullstory
    （fullstory 空 && premise 非空时取 premise），镜像同值。
    """
    project = await get_novel(db, project_id, user["id"])
    if not project:
        raise HTTPException(404, "Novel not found")
    fullstory = body.fullstory.strip()
    premise_in = body.premise.strip()
    if not fullstory and premise_in:
        fullstory = premise_in
    if len(fullstory) > ARC_FULLSTORY_MAX:
        raise HTTPException(400, f"主线全文过长（{len(fullstory)}/{ARC_FULLSTORY_MAX} 字）——建议 600 字以内")
    ending = {
        "scene": body.ending.scene.strip(),
        "hero": body.ending.hero.strip(),
        "tone": body.ending.tone.strip(),
    }
    for f, v in ending.items():
        if len(v) > ARC_ENDING_FIELD_MAX:
            raise HTTPException(400, f"结局「{ {'scene': '最后一幕画面', 'hero': '主角最终怎样', 'tone': '基调'}[f] }」过长（{len(v)}/{ARC_ENDING_FIELD_MAX} 字）")
    arc = {
        "fullstory": fullstory,
        # 双写镜像：旧代码与资产包导入仍读 premise，等价内容（storyline-settings-v2 D1）
        "premise": fullstory,
        "ending": ending,
    }
    story = await get_storage().read_yaml(project.root_path, "story.yaml") or {}
    # volumes 已移交写作阶段：PUT 缺省（空）时保留 KV 原值不删；旧客户端整份
    # PUT 回传 volumes 时按原样写回，避免覆盖丢行
    body_volumes = [v.model_dump() for v in body.volumes]
    if body_volumes:
        arc["volumes"] = [
            {f: str(row.get(f, "") or "").strip() for f in ("title", "conflict", "chapters")}
            for row in body_volumes
        ]
    elif isinstance(story.get("story_arc"), dict) and isinstance(
        (story["story_arc"] or {}).get("volumes"), list
    ):
        arc["volumes"] = story["story_arc"]["volumes"]
    story["story_arc"] = arc
    await get_storage().write_yaml(project.root_path, "story.yaml", story)
    return {"ok": True, **_arc_normalize(arc), "has_content": _arc_has_content(arc)}


@router.delete("/{project_id}")
async def delete(
    project_id: str,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    # 删除保持幂等（重复删除仍 200）；其余业务读取一律看不到软删书
    project = await get_novel(db, project_id, user["id"], include_deleted=True)
    if not project:
        raise HTTPException(404, "Novel not found")
    from image_assets.service import delete_assets_for_novel
    await delete_assets_for_novel(db, user["id"], project.id)
    # 3.5：新助手表可用时，先走书级 fence→取消 run→清理书范围助手数据；
    # 旧库/未初始化新表的测试环境安全降级到原 delete_book_memory。
    try:
        from assistant import agent_book_cleanup_service as book_cleanup
        from assistant.agent_fence_service import MaintenanceFenceConflictError

        if await book_cleanup.book_cleanup_tables_ready(db):
            try:
                await book_cleanup.clear_book_assistant_data(
                    db, user_id=user["id"], novel_id=str(project.id)
                )
            except book_cleanup.BookCleanupBlockedError as exc:
                raise HTTPException(409, str(exc)) from exc
            except MaintenanceFenceConflictError as exc:
                raise HTTPException(
                    409, "该书有正在进行的维护操作，请稍后重试。"
                ) from exc
    except ImportError:
        # 新清理服务不可用的旧环境：回落旧 delete_book_memory 路径。
        pass
    except OperationalError as exc:
        # 未迁移旧库可能只有部分新表/缺少新列：不让正常删书失败。
        text = str(exc).lower()
        if "no such table" not in text and "no such column" not in text:
            raise
    # 书级 agent 记忆与项目决策随书级联清（c-agent-chat-memory 批3；零孤儿）
    # 与软删放同一事务提交（commit=False）；决策 JSONL 旧文件清理沿用原逻辑。
    from assistant.memory import delete_book_memory
    await delete_book_memory(db, str(project.id), commit=False)
    await delete_project(db, project)
    return {"ok": True}


@router.get("/{project_id}/tree")
async def get_project_tree(
    project_id: str,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    project = await get_novel(db, project_id, user["id"])
    if not project:
        raise HTTPException(404, "Novel not found")
    tree = await build_project_tree(db, project)
    return tree


@router.get("/{project_id}/readiness")
async def get_readiness(
    project_id: str,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """7 项内容就绪判定（PRD 3.4）：complete / missing[{key,label,jump}] / warning 中文。"""
    project = await get_novel(db, project_id, user["id"])
    if not project:
        raise HTTPException(404, "Novel not found")
    return await compute_readiness(project.root_path, project.id)


async def _dump_project_snapshot(zf, db, project) -> None:
    """全量入库后的导出：zip 内容全部由 DB 组装（盘上不再有业务文件）。

    目录布局沿用旧文件树（settings/*.yaml、volumes/、chapters/、versions/、
    archives/、prompts/），外加 project.json 元数据。
    """
    import yaml

    from archive.router import _archive_filename
    from chapters.store import assemble_chapter
    from filesystem.paths import PATH_TO_KEY, THREADS_PATH
    from models.archive import Archive, ChapterPrompt
    from models.chapter import Chapter, ChapterVersion
    from models.volume import Volume
    from volumes.service import get_volume

    def _yaml(name: str, data: dict) -> None:
        zf.writestr(name, yaml.safe_dump(data, allow_unicode=True, sort_keys=False))

    from ai_label import AI_NOTICE

    zf.writestr(
        "project.json",
        json.dumps(
            {**novel_to_dict(project), "ai_notice": AI_NOTICE},
            ensure_ascii=False, indent=2,
        ),
    )
    # AI 生成显式标识（标识办法第四条）：包内固定声明文件，显眼且机器可查
    zf.writestr("AI-GENERATED.txt", AI_NOTICE + "\n")

    # 设定（KV 表）→ settings yaml 树
    storage = get_storage()
    for relative_path in PATH_TO_KEY:
        data = await storage.read_yaml(project.root_path, relative_path)
        if data:
            _yaml(relative_path, data)
    threads = await storage.read_yaml(project.root_path, THREADS_PATH)
    if threads:
        _yaml(THREADS_PATH, threads)
    # 角色段 v2（character-settings-v2）：真表 → characters/ 新布局
    from backup.export import _dump_characters

    await _dump_characters(zf, db, project)

    # 伏笔段 v3（foreshadow-settings-v2）：真表 → hooks/hooks.yaml——复用备份链
    # 的同一个导出函数（章引用 id→ref），settings/ 树不再含 hooks。本端点与
    # /backup/export 共用导入器，缺这段会让作品包路径静默丢伏笔
    from backup.export import _dump_hooks

    await _dump_hooks(zf, db, project)

    # 卷纲 + 章纲/正文 + 版本快照 + 生成提示词
    volumes = (
        await db.scalars(
            select(Volume)
            .where(Volume.project_id == project.id)
            .order_by(Volume.volume_no)
        )
    ).all()
    for vol in volumes:
        vol_ref = f"vol-{vol.volume_no}"
        vol_data = await get_volume(db, project, vol_ref)
        if vol_data:
            _yaml(f"volumes/{vol_ref}.yaml", vol_data)

        chapters = (
            await db.scalars(
                select(Chapter)
                .where(Chapter.volume_id == vol.id)
                .order_by(Chapter.chapter_no)
            )
        ).all()
        for ch in chapters:
            _yaml(f"chapters/{ch.ref}.yaml", assemble_chapter(ch))
            for ver in (
                await db.scalars(
                    select(ChapterVersion)
                    .where(ChapterVersion.chapter_id == ch.id)
                    .order_by(ChapterVersion.version)
                )
            ).all():
                zf.writestr(f"versions/{ch.ref}/v{ver.version}.json", ver.snapshot)
            for prompt in (
                await db.scalars(
                    select(ChapterPrompt).where(ChapterPrompt.chapter_id == ch.id)
                )
            ).all():
                zf.writestr(f"prompts/{ch.ref}-{prompt.name}.md", prompt.content)

    # 归档
    archives = (
        await db.scalars(
            select(Archive).join(Chapter).where(Chapter.project_id == project.id)
        )
    ).all()
    for arch in archives:
        name = _archive_filename(arch.chapter.ref, arch.title)
        zf.writestr(f"archives/{name}", arch.content)


@router.get("/{project_id}/export")
async def export_project(
    project_id: str,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """从 DB 打包项目全量（元数据/设定/卷章正文/版本/归档/提示词）为 zip。"""
    project = await get_novel(db, project_id, user["id"])
    if not project or project.status == "deleted":
        raise HTTPException(404, "Novel not found")

    import io
    import zipfile

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        await _dump_project_snapshot(zf, db, project)
    buffer.seek(0)

    # RFC 5987 编码中文文件名（slug 保留汉字，latin-1 header 会 UnicodeEncodeError）
    from urllib.parse import quote

    filename = f"{project.slug}.zip"
    return StreamingResponse(
        buffer,
        media_type="application/zip",
        headers={
            "Content-Disposition": (
                f"attachment; filename=export.zip; filename*=UTF-8''{quote(filename)}"
            )
        },
    )


# ── Import endpoints ───────────────────────────────────────────────────────────


MAX_UPLOAD_SIZE = 10 * 1024 * 1024  # 10 MB


class ChapterItem(BaseModel):
    title: str
    content: str


class VolumeItem(BaseModel):
    title: str
    chapters: list[ChapterItem]


class ImportPersistBody(BaseModel):
    name: str
    volumes: list[VolumeItem]


IMPORT_SESSION_TTL_HOURS = 24


@router.post("/import/own/parse", status_code=200)
async def import_own_parse(
    file: UploadFile = File(...),
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """A 路第 1 步：只收 txt，冻结 manifest，返回卷章预览与 import_id。

    源文件落在 DATA_ROOT/import-sessions/<id>.txt；manifest 存区间不存全文。
    过期由 /import/own/persist 校验（过期→要求重新解析）。
    """
    from datetime import UTC, datetime, timedelta

    from config import DATA_ROOT
    from deconstruct.textparse import MAX_SOURCE_BYTES, build_manifest
    from models.import_session import ImportSession
    from novels.import_backfill import cleanup_expired_import_sessions

    # 长时间运行的应用没有重启 sweep：每次新解析顺手清一遍过期会话与源文件。
    try:
        await cleanup_expired_import_sessions()
    except Exception:  # noqa: BLE001 — 清理失败不挡本次解析
        pass

    if file.size is not None and file.size > MAX_SOURCE_BYTES:
        raise HTTPException(413, "文件大小超过 50MB 限制")
    raw = await file.read()
    if len(raw) > MAX_SOURCE_BYTES:
        raise HTTPException(413, "文件大小超过 50MB 限制")
    filename = file.filename or "upload.txt"
    if os.path.splitext(filename)[1].lower() != ".txt":
        raise HTTPException(415, "第一期仅支持 .txt 文件")

    try:
        # 解析是同步 CPU/正则活，放线程池避免阻塞事件循环（50MB 大文件尤其明显）。
        manifest = await run_in_threadpool(build_manifest, raw, filename)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e

    session_id = uuid.uuid4().hex
    sessions_dir = os.path.abspath(os.path.join(DATA_ROOT, "import-sessions"))
    os.makedirs(sessions_dir, exist_ok=True)
    source_path = os.path.join(sessions_dir, session_id + ".txt")
    with open(source_path, "wb") as f:
        f.write(raw)
    now = datetime.now(UTC).replace(tzinfo=None)
    row = ImportSession(
        id=session_id,
        user_id=user["id"],
        source_path=source_path,
        filename=filename,
        manifest_json=json.dumps(manifest, ensure_ascii=False),
        source_sha256=manifest["source_sha256"],
        encoding=manifest["encoding"],
        char_count=manifest["char_count"],
        expires_at=now + timedelta(hours=IMPORT_SESSION_TTL_HOURS),
    )
    db.add(row)
    try:
        await db.commit()
    except Exception:
        await db.rollback()
        try:
            os.unlink(source_path)
        except OSError:
            pass
        raise

    title = os.path.splitext(os.path.basename(filename))[0].strip() or "未命名作品"
    return {
        "import_id": session_id,
        "title": title,
        "filename": filename,
        "encoding": manifest["encoding"],
        "char_count": manifest["char_count"],
        "chapter_count": len(manifest["chapters"]),
        "volumes": manifest["volumes"],
        "chapters": [
            {
                "source_no": c["source_no"],
                "title": c["title"],
                "title_raw": c["title_raw"],
                "volume_title": c["volume_title"],
            }
            for c in manifest["chapters"]
        ],
        "warnings": manifest["warnings"],
        "risk": manifest["risk"],
        "parser_version": manifest["parser_version"],
        "source_sha256": manifest["source_sha256"],
    }


class ImportVolumeRange(BaseModel):
    title: str = ""
    chapter_from: int
    chapter_to: int


class ImportOwnPersistBody(BaseModel):
    import_id: str
    name: str
    volumes: list[ImportVolumeRange]
    import_token: str
    excluded_source_nos: list[int] = []


@router.post("/import/own/persist", status_code=201)
async def import_own_persist(
    body: ImportOwnPersistBody,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """A 路落库：按 import_id 的冻结 manifest + 确认结构，单事务建书。"""
    import json as _json
    from datetime import UTC, datetime
    from types import SimpleNamespace

    from auth_local.deps import require_project_limit
    from models.import_session import ImportSession
    from models.project import Novel
    from novels.import_structure import StructureError
    from novels.import_writer import (
        ImportSourceMismatch,
        persist_import,
        slice_import_prose,
    )

    existing = await db.scalar(
        select(Novel).where(Novel.import_token == body.import_token)
    )
    if existing is not None:
        if existing.user_id != user["id"]:
            raise HTTPException(409, "导入令牌已被使用")
        return {"id": str(existing.id), "name": existing.name}

    session = await db.get(ImportSession, body.import_id)
    if session is None or session.user_id != user["id"]:
        raise HTTPException(404, "导入会话不存在，请重新解析文件")
    now = datetime.now(UTC).replace(tzinfo=None)
    if session.expires_at < now:
        source_path = session.source_path
        try:
            os.unlink(source_path)
        except FileNotFoundError:
            pass
        except OSError:
            # 文件删不掉就保留会话行，交给下一次 sweep 重试（避免永久孤儿文件）。
            raise HTTPException(410, "导入会话已过期，请重新解析文件") from None
        await db.delete(session)
        await db.commit()
        raise HTTPException(410, "导入会话已过期，请重新解析文件")

    # 幂等命中已返回；余下路径才检查配额，避免重试被 403。
    # rollback 可能让 ORM 实例过期；先把 writer 需要的字段快照成普通对象。
    snap = SimpleNamespace(
        manifest_json=session.manifest_json,
        source_path=session.source_path,
        encoding=session.encoding,
        source_sha256=session.source_sha256,
    )
    await db.rollback()
    await require_project_limit(user=user, db=db)
    await db.rollback()

    try:
        book = await persist_import(
            db,
            user_id=user["id"],
            name=body.name,
            session=snap,
            structure=body.volumes,
            import_token=body.import_token,
            excluded_source_nos=body.excluded_source_nos,
        )
    except StructureError as e:
        raise HTTPException(400, str(e)) from e
    except ImportSourceMismatch as e:
        raise HTTPException(409, str(e)) from e
    except ValueError as e:
        raise HTTPException(400, str(e)) from e

    # 简介机械识别（本机、不调模型）：第一章前 200 字；失败不影响建书。
    try:
        manifest = _json.loads(snap.manifest_json)
        first = next(
            c for c in manifest["chapters"]
            if int(c["source_no"]) not in set(body.excluded_source_nos or [])
        )
        with open(snap.source_path, "rb") as f:
            raw = f.read()
        text = raw.decode(snap.encoding or manifest["encoding"])
        synopsis = slice_import_prose(
            text, first["body_ranges"], manifest.get("volume_heading_ranges") or []
        )[:200]
        if synopsis:
            storage = get_storage()
            current = await storage.read_yaml(book.root_path, "story.yaml") or {}
            current["synopsis"] = synopsis
            current["synopsis_source"] = "import_auto"
            await storage.write_yaml(book.root_path, "story.yaml", current)
    except Exception:
        pass

    # 成功落库后回收临时会话与源文件；文件先删，删不掉就保留会话行给 sweep 重试。
    source_removed = True
    try:
        os.unlink(snap.source_path)
    except FileNotFoundError:
        pass  # 文件已经不在了 = 清理目标已达成，行也要删
    except OSError:
        source_removed = False  # 会话行仍在，下次启动 sweep 重试
    if source_removed:
        try:
            await db.execute(
                sa_delete(ImportSession).where(ImportSession.id == body.import_id)
            )
            await db.commit()
        except Exception:  # noqa: BLE001 — 清理失败留给启动 sweep
            await db.rollback()

    return {"id": str(book.id), "name": book.name}


@router.post("/import/parse", status_code=200)
async def import_parse(
    file: UploadFile = File(...),
    user: dict = Depends(get_current_user),
):
    """Parse an uploaded file and return structured volume/chapter data."""
    # Read content and enforce 10 MB limit
    raw = await file.read()
    if len(raw) > MAX_UPLOAD_SIZE:
        raise HTTPException(413, "文件大小超过 10MB 限制")

    filename = file.filename or "upload.txt"
    ext = os.path.splitext(filename)[1].lower() or ".txt"

    # Write to temp file for parsing
    fd, tmp_path = tempfile.mkstemp(suffix=ext)
    try:
        os.write(fd, raw)
    finally:
        os.close(fd)

    try:
        result = parse_file(tmp_path, filename)
    finally:
        os.unlink(tmp_path)

    return {
        "volumes": [asdict(v) for v in result.volumes],
        "warnings": [asdict(w) for w in result.warnings],
        "title": result.title,
    }


@router.post("/import/persist", status_code=201)
async def import_persist(
    body: ImportPersistBody,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    _: bool = Depends(require_project_limit),
):
    """Persist parsed volumes/chapters as a new novel project."""
    from config import book_root
    from models.project import Novel

    # ── Generate unique slug & root_path ──────────────────────────────
    slug = slugify(body.name)
    existing = await db.execute(
        select(Novel).where(Novel.user_id == user["id"], Novel.slug == slug)
    )
    if existing.scalar_one_or_none():
        slug = f"{slug}-{uuid.uuid4().hex[:6]}"

    root_path = book_root(slug)
    project: Novel | None = None

    try:
        # ── 1. Create DB project row first（数据全量入库，盘上无目录）──
        project = Novel(
            user_id=user["id"],
            name=body.name,
            slug=slug,
            root_path=root_path,
            source="import",
            total_volumes=len(body.volumes),
            total_chapters=sum(len(v.chapters) for v in body.volumes),
            # 同 create_project：导入即进入 settings 阶段，避免 init 下建卷 500
            current_phase="settings",
        )
        db.add(project)
        await db.commit()
        await db.refresh(project)
        project_id = str(project.id)  # 失败清理用：rollback 后 ORM 实例属性不可靠

        # ── 3. Write volumes & chapters to DB ────────────────────────
        from chapters import store as chapter_store
        from repositories import chapter_repo, volume_repo

        for vi, vol in enumerate(body.volumes, start=1):
            vol_row = await volume_repo.upsert(
                db, project.id, vi, title=vol.title, summary=""
            )
            vol_row.chapter_count = len(vol.chapters)
            await db.commit()
            for ci, ch in enumerate(vol.chapters, start=1):
                ch_ref = f"vol-{vi}-ch-{ci}"
                await chapter_repo.upsert(
                    db, project.id, vol_row.id, chapter_no=ci, ref=ch_ref,
                    title=ch.title, status="draft",
                )
                await db.commit()
                # 统一写入口：章纲/正文落库 + 元数据派生 + 导入初始快照
                await chapter_store.save_chapter(
                    root_path, ch_ref,
                    {
                        "volume": vi, "chapter": ci, "title": ch.title,
                        "status": "draft", "prose": ch.content,
                    },
                )

        # 旧导入端点保留兼容，但不再造「无来源的 draft 书」：标记 legacy + origin=import。
        from datetime import UTC, datetime

        from models.chapter import Chapter

        project.import_kind = "legacy"
        await db.execute(
            update(Chapter)
            .where(Chapter.project_id == project.id)
            .values(origin="import", imported_at=datetime.now(UTC).replace(tzinfo=None))
        )
        await db.commit()

        # ── 4. Genre detection & synopsis extraction (free-tier) ─────
        try:
            # 从第一章正文匹配类型（story 走 settings KV，内容入库）
            first_ch = body.volumes[0].chapters[0] if body.volumes else None
            if first_ch and first_ch.content:
                from novels.genre_matcher import extract_synopsis, match_genre

                synopsis = extract_synopsis(first_ch.content)
                genre, confidence = match_genre(first_ch.content)
                if genre:
                    storage = get_storage()
                    await storage.write_yaml(
                        root_path,
                        "story.yaml",
                        {
                            "synopsis": synopsis,
                            "genre": genre,
                            "genre_confidence": confidence,
                            "genre_source": "auto_detect",
                        },
                    )
        except Exception:
            pass  # 非关键，失败不中断导入

        return {"id": str(project.id), "name": body.name}

    except Exception as e:
        # 失败清理：项目行已提交时软删，防孤儿书；盘上无目录可清
        # （数据全量入库，c-retire-local-file-storage 删 mkdir/rmtree）。
        # 逐章 commit 失败会让会话处于失败态——必须先 rollback 再用裸
        # update 按已捕获的 id 软删；清理自身失败不得掩盖原始错误。
        try:
            await db.rollback()
            if project_id:
                await db.execute(
                    update(Novel).where(Novel.id == project_id).values(status="deleted")
                )
                await db.commit()
        except Exception:  # noqa: BLE001
            pass
        raise HTTPException(500, f"导入持久化失败: {e!s}")


@router.get("/import/template")
async def import_template():
    """Return the import template markdown for the "下载导入模板" link."""
    return Response(
        content=IMPORT_TEMPLATE_MD,
        media_type="text/markdown; charset=utf-8",
    )
