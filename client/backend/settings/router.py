from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from auth_local.deps import ai_feature, require_tier_access
from auth_local.middleware import get_current_user
from db import get_db
from filesystem.paths import KEY_TO_PATH, MULTI_FILE_SETTING_KEYS
from filesystem.storage import get_storage
from novels.service import get_novel

router = APIRouter(prefix="/api/novels/{project_id}/settings", tags=["settings"])

# 单文件设定 CRUD 类型：从 PATH_TO_KEY 推导（story 走 /story、status 走 /settings/status，
# 均非通用 CRUD；characters 是目录型，天然不在 KEY_TO_PATH）。KEY_TO_PATH 是唯一来源，
# 不重复维护 FILE_MAP。
SINGLE_FILE_TYPES = set(KEY_TO_PATH) - {"story", "status"}


@router.get("/character/{name}")
async def get_character(
    project_id: str,
    name: str,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    project = await get_novel(db, project_id, user["id"])
    if not project:
        raise HTTPException(404, "Project not found")
    return (
        await get_storage().read_yaml(
            project.root_path, f"settings/character-setting/{name}.yaml"
        )
        or {}
    )


@router.put("/character/{name}")
async def update_character(
    project_id: str,
    name: str,
    body: dict,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    project = await get_novel(db, project_id, user["id"])
    if not project:
        raise HTTPException(404, "Project not found")
    await get_storage().write_yaml(
        project.root_path, f"settings/character-setting/{name}.yaml", body
    )
    return {"ok": True}


@router.get("/style/kb-draft")
@ai_feature("kb-official")
async def get_style_kb_draft(
    project_id: str,
    user: dict = Depends(get_current_user),
    _gate: bool = Depends(require_tier_access),
    db: AsyncSession = Depends(get_db),
):
    """按本书题材从知识库取文风草稿（c-style-kb-fill）——只读；官方库 PRO 起。

    两段路径，与通用 `/{type}`（单段）不冲突。没定题材时返回 `theme: ""` ＋空数组，
    由前端给「先定题材」的引导（不 400：面板进页就要拿它渲染右栏行）。
    """
    project = await get_novel(db, project_id, user["id"])
    if not project:
        raise HTTPException(404, "Project not found")
    from settings.style_kb import style_draft_from_kb

    story = await get_storage().read_yaml(project.root_path, "story.yaml") or {}
    theme = str(story.get("genre") or "").strip()
    draft = await style_draft_from_kb(db, user_id=user["id"], theme=theme)
    draft["sub_genre"] = str(story.get("sub_genre") or "").strip()
    return draft


@router.get("/{type}")
async def get_settings(
    project_id: str,
    type: str,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    project = await get_novel(db, project_id, user["id"])
    if not project:
        raise HTTPException(404, "Project not found")
    if type in MULTI_FILE_SETTING_KEYS:
        raise HTTPException(
            400,
            f"「{type}」是目录型设定，无 /settings/{type} 单文件端点；"
            f"角色设定请用 GET/PUT/DELETE /character/{{name}} 与 GET /characters/list",
        )
    if type not in SINGLE_FILE_TYPES:
        raise HTTPException(400, f"Invalid settings type: {type}")
    # world 契约 v2（world-setting-v2）：GET 永远返回归一化 v2 并剥离 `_legacy`
    if type == "world":
        from settings.world_model import read_world

        return read_world(await get_storage().read_yaml(project.root_path, KEY_TO_PATH[type]) or {})
    # style 契约 v2（style-settings-v2）：GET 返回归一三区并剥离 `_legacy_style`；
    # banned-words-into-style：先确保 anti-ai 存量迁移完成再读（GET 也兜迁移底）
    if type == "style":
        from settings.style_model import migrate_anti_ai_into_style, read_style

        await migrate_anti_ai_into_style(project.root_path)
        return read_style(await get_storage().read_yaml(project.root_path, KEY_TO_PATH[type]) or {})
    # genre 已关系化（D19）：对外仍是五字段 JSON，存储层走 novel_genre_service
    if type == "genre":
        from genres.novel_genre_service import get_novel_genre

        data = await get_novel_genre(db, project.id)
        # 题材目录（01 大类/子类）落 KV `story` 键（与简介同族，复用既有 genre 键；story.yaml 是路由键名）：
        # 契约上仍是同一个「题材」，故在这里合成一个响应，前端一次取全
        story = await get_storage().read_yaml(project.root_path, "story.yaml") or {}
        data["theme"] = story.get("genre") or ""
        data["sub_genre"] = story.get("sub_genre") or ""
        return data
    return await get_storage().read_yaml(project.root_path, KEY_TO_PATH[type])


@router.put("/{type}")
async def update_settings(
    project_id: str,
    type: str,
    body: dict,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    project = await get_novel(db, project_id, user["id"])
    if not project:
        raise HTTPException(404, "Project not found")
    if type in MULTI_FILE_SETTING_KEYS:
        raise HTTPException(
            400,
            f"「{type}」是目录型设定，无 /settings/{type} 单文件端点；"
            f"角色设定请用 GET/PUT/DELETE /character/{{name}} 与 GET /characters/list",
        )
    if type not in SINGLE_FILE_TYPES:
        raise HTTPException(400, f"Invalid settings type: {type}")
    # anti-ai 退役（banned-words-into-style）：面板已并入文风硬约束区，写通道退役；
    # GET 一版周期原样返回现值（无前端消费方，仅迁移/回滚兜底）
    if type == "anti-ai":
        raise HTTPException(
            400,
            "「禁用词句」已并入「文风」面板——禁用词与句式规则请在文风面板的硬约束区编辑",
        )
    # world 契约 v2（world-setting-v2）：WorldIn 校验 + 写边界落 `_legacy`（v1 原文留一个版本周期回滚）
    if type == "world":
        from pydantic import ValidationError

        from settings.world_model import (
            WorldIn,
            _is_v1,
            normalize_world,
            put_world_merged,
        )

        raw = await get_storage().read_yaml(project.root_path, KEY_TO_PATH[type]) or {}
        # 兼容旧前端/旧客户端直接 PUT 旧十字段形状：归一化成 v2，原文落 _legacy
        if _is_v1(body):
            merged = put_world_merged(raw, normalize_world(body))
            # `_legacy` 只记首次迁移原文（回滚基准），后续旧客户端重放不覆盖
            merged.setdefault("_legacy", body)
        else:
            try:
                payload = WorldIn.model_validate(body).model_dump(exclude_none=True)
            except ValidationError as e:
                raise HTTPException(400, f"世界设定校验失败：{e.errors()[0]['msg']}") from e
            merged = put_world_merged(raw, payload)
        await get_storage().write_yaml(project.root_path, KEY_TO_PATH[type], merged)
    elif type == "style":
        # style 契约 v2（style-settings-v2）：白名单写（role/rules/craft/style_samples；few_shot_examples 已随蒸馏退役）
        # ＋旧键归一落底（`_legacy_style` 留底；撤并键零写回由白名单保证——评审 P0）
        # banned-words-into-style：先迁移再读 raw（先迁移、再读、再合并写的顺序约定，防迁移写覆盖并发 PUT）
        from settings.style_model import migrate_anti_ai_into_style, put_style

        await migrate_anti_ai_into_style(project.root_path)
        raw = await get_storage().read_yaml(project.root_path, KEY_TO_PATH[type]) or {}
        merged = put_style(raw, body)
        await get_storage().write_yaml(project.root_path, KEY_TO_PATH[type], merged)
    elif type == "genre":
        from pydantic import ValidationError

        from genres.novel_genre_service import NovelGenreIn, put_novel_genre
        from genres.theme_catalog import sub_type_or_none, theme_or_none

        try:
            payload = NovelGenreIn.model_validate(body)
        except ValidationError as e:
            raise HTTPException(400, f"题材字段校验失败：{e.errors()[0]['msg']}") from e

        # 题材目录按「键存在才写」处理：老调用方只 PUT 五字段，不该把已选题材清空
        theme_touched = "theme" in body or "sub_genre" in body
        theme = ""
        sub = ""
        if theme_touched:
            try:
                theme = theme_or_none(body.get("theme")) or ""
                sub = sub_type_or_none(theme, body.get("sub_genre")) or ""
            except ValueError as e:
                raise HTTPException(400, str(e)) from e

        try:
            await put_novel_genre(db, project.id, payload.model_dump())
        except ValueError as e:
            raise HTTPException(400, str(e)) from e

        if theme_touched:
            storage = get_storage()
            story = await storage.read_yaml(project.root_path, "story.yaml") or {}
            # 题材是否真变化（c-kb-book-scope 弹窗二选一）：前端每次保存都带
            # theme/sub_genre 全量字段——只按「键存在」清 declined 会把作家选的
            # 「我自己设定」在同题材改其他格时又清掉、反复弹窗。
            prev_theme = str(story.get("genre") or "").strip()
            prev_sub = str(story.get("sub_genre") or "").strip()
            # 复用既有 genre 键（书卡胶囊/书内标签的展示链一直读它）
            if theme:
                story["genre"] = theme
            else:
                story.pop("genre", None)
            if sub:
                story["sub_genre"] = sub
            else:
                story.pop("sub_genre", None)
            await storage.write_yaml(project.root_path, "story.yaml", story)
            # 定题材即定节奏（c-volume-pacing）：书级默认未设时按映射写入——
            # 作家零触达也有全书默认节奏；卷级可改，以卷为准。
            if theme:
                from filesystem.paths import BOOK_PREFS_PATH
                from volumes.pacing import preset_for_genre

                prefs = await storage.read_yaml(project.root_path, BOOK_PREFS_PATH) or {}
                if not prefs.get("pacing_preset"):
                    from volumes.pacing import PACING_PRESETS, preset_for_genre

                    key = preset_for_genre(theme, sub)
                    prefs["pacing_preset"] = key
                    prefs["pacing_steps_len"] = PACING_PRESETS[key]["steps_len"]
                    await storage.write_yaml(project.root_path, BOOK_PREFS_PATH, prefs)
            # 改题材＝新题材重新征询（c-kb-book-scope）：清「我自己设定」决策；
            # 同题材保存（只改 02~05 其他格）保留决策，不再打扰。
            if (prev_theme, prev_sub) != (theme, sub):
                from kb.book_scope import write_import_declined

                await write_import_declined(project.root_path, False)

    else:
        await get_storage().write_yaml(project.root_path, KEY_TO_PATH[type], body)

    if project.current_phase == "init":
        project.current_phase = "settings"
        await db.commit()

    return {"ok": True}


@router.delete("/character/{name}")
async def delete_character(
    project_id: str,
    name: str,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    project = await get_novel(db, project_id, user["id"])
    if not project:
        raise HTTPException(404, "Project not found")
    await get_storage().delete_file(
        project.root_path, f"settings/character-setting/{name}.yaml"
    )
    return {"ok": True}


@router.post("/world/lore-apply")
async def lore_apply(
    project_id: str,
    body: dict,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """AI lore 建议的人工确认入账：按 (key, origin) 幂等合并进世界设定。"""
    project = await get_novel(db, project_id, user["id"])
    if not project:
        raise HTTPException(404, "Project not found")

    from settings.world_model import (
        lore_apply_entries,
        normalize_world,
        put_world_merged,
        read_world,
    )

    entries = body.get("entries")
    if not isinstance(entries, list) or not entries:
        raise HTTPException(400, "缺少要入账的条目（entries）")
    if len(entries) > 20:
        raise HTTPException(400, "单次最多入账 20 条")

    raw = await get_storage().read_yaml(project.root_path, KEY_TO_PATH["world"]) or {}
    v2 = normalize_world(raw)
    try:
        v2 = lore_apply_entries(v2, entries)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    merged = put_world_merged(raw, v2)
    await get_storage().write_yaml(project.root_path, KEY_TO_PATH["world"], merged)
    return read_world(merged)


@router.get("/characters/list")
async def list_characters(
    project_id: str,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    project = await get_novel(db, project_id, user["id"])
    if not project:
        raise HTTPException(404, "Project not found")
    names = await get_storage().list_dir(
        project.root_path, "settings/character-setting"
    )
    return [n.replace(".yaml", "") for n in names if n.endswith(".yaml")]
