"""备份导出（c-novel-export-roundtrip PR1）。

双包产物（用户拍板中文名自标识）：
- 资产包 爱小说-备份-{日期}.zip——全部活跃书，每书一目录（projects/{slug}/…）
- 配置包 爱小说-备份-配置-{日期}.zip——user 子集 + api_configs（密钥明文，导入端重加密）
- 单书 《书名》-作品包-{日期}.zip——交付场景，零配置零密钥

格式契约 v1（backup-restore capability）：
- 给代码读的一律 yaml（project.yaml 契约头 + settings 树 + 卷章全字段）
- versions/prompts/archives 为冻结原文，字节级直写
- archives/manifest.yaml 旁路补元数据（v0 导出曾丢 title/summary）
"""

import asyncio
import io
import re
import zipfile
from datetime import UTC, datetime
from pathlib import Path

import yaml
from sqlalchemy import func, select

import brand
from backup.format import FORMAT_VERSION
from db import async_session
from filesystem.paths import PATH_TO_KEY, THREADS_PATH
from filesystem.storage import get_storage
from job_runner import JobError, run_thread
from job_runner import set_job as _jr_set
from job_runner import start as _jr_start
from job_runner import status as _jr_status

# ── 产物命名（中文自标识；书名清洗防 OS 非法字符） ────────────────────────────


def sanitize_book_filename(name: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\r\n]', "", (name or "").strip())
    cleaned = cleaned.rstrip(". ")
    if not cleaned:
        cleaned = "未命名"
    return cleaned[:60]


def _d(now: datetime | None = None) -> str:
    return (now or datetime.now(UTC).replace(tzinfo=None)).strftime("%Y-%m-%d")


def backup_zip_name(now: datetime | None = None) -> str:
    # 前缀取品牌单源（brand-name-single-source）；「爱小说-备份-」为 backup-restore 冻结契约现值
    return f"{brand.BRAND_NAME}-备份-{_d(now)}.zip"


def config_zip_name(now: datetime | None = None) -> str:
    return f"{brand.BRAND_NAME}-备份-配置-{_d(now)}.zip"


def single_zip_name(book_name: str, now: datetime | None = None) -> str:
    return (
        f"《{sanitize_book_filename(book_name)}》-作品包-{_d(now)}.zip"
    )


def _contract_header() -> dict:
    return {
        "format_version": FORMAT_VERSION,
        "exported_at": datetime.now(UTC).replace(tzinfo=None).isoformat(timespec="seconds"),
    }


def _library_section(rows, blobs: dict[str, dict[str, bytes]]) -> list[dict]:
    """账号级角色库段（config 包 v8）：文本字段 + 头像哈希/字节数描述。

    头像字节走独立二进制条目（character_library/avatars/{id}-{variant}.webp）。
    """
    import hashlib
    import json as _json

    def _parsed(text: str, fallback):
        try:
            value = _json.loads(text or "")
        except (TypeError, ValueError):
            return fallback
        return value if isinstance(value, type(fallback)) else fallback

    out: list[dict] = []
    for c in rows:
        variants = blobs.get(c.id) or {}
        avatar = {}
        for variant in ("full", "thumb"):
            data = variants.get(variant)
            if data:
                avatar[variant] = {
                    "sha256": hashlib.sha256(data).hexdigest(),
                    "bytes": len(data),
                }
        out.append(
            {
                "id": c.id,
                "name": c.name,
                "aliases": _parsed(c.aliases, []),
                "role": c.role,
                "genre": c.genre,
                "kind": c.kind,
                "persona": c.persona,
                "dossier": _parsed(c.dossier, {}),
                "cog": _parsed(c.cog, {}),
                "src_kind": c.src_kind,
                "src_ref": c.src_ref,
                "src_character_id": c.src_character_id,
                "src_novel_name": c.src_novel_name,
                "rev": c.rev,
                "created_at": c.created_at.isoformat() if c.created_at else None,
                "avatar": avatar,
            }
        )
    return out


def _yaml_str(data: dict) -> str:
    return yaml.safe_dump(data, allow_unicode=True, sort_keys=False)


# ── 每书导出（单书/多书共用：prefix 区分包内路径） ────────────────────────────


async def dump_book_into(zf, db, project, prefix: str = "") -> None:
    """把一本书的全部资产写进 zip（prefix 为空=单书包根，多书=projects/{slug}/）。"""
    from sqlalchemy import select

    from archive.router import _archive_filename
    from chapters.store import assemble_chapter
    from models.archive import Archive, ChapterPrompt
    from models.chapter import Chapter, ChapterVersion
    from models.volume import Volume
    from novels.service import novel_to_dict
    from volumes.service import get_volume

    def put(name: str, data: str) -> None:
        zf.writestr(prefix + name, data)

    def put_yaml(name: str, data: dict) -> None:
        put(name, _yaml_str({**_contract_header(), **data}) if name == "project.yaml" else _yaml_str(data))

    # 元数据（契约头 + novel_to_dict 原样）
    put(
        "project.yaml",
        _yaml_str({**_contract_header(), **novel_to_dict(project)}),
    )

    # 设定（KV 表）→ settings yaml 树；非空才写（沿用单书包口径）
    storage = get_storage()
    for relative_path in PATH_TO_KEY:
        data = await storage.read_yaml(project.root_path, relative_path)
        if data:
            put_yaml(relative_path, data)
    threads = await storage.read_yaml(project.root_path, THREADS_PATH)
    if threads:
        put_yaml(THREADS_PATH, threads)

    # 角色段（character-settings-v2）：真表 → characters/ 新布局；不再写旧角色目录树
    await _dump_characters(zf, db, project, prefix)

    # 图像段（c-cover-avatar v7）：current 封面/头像 + full/thumb BLOB + 设置
    await _dump_images(zf, db, project, prefix)

    # 伏笔段（foreshadow-settings-v2）：真表 → hooks/hooks.yaml；settings 树不再含 hooks
    await _dump_hooks(zf, db, project, prefix)

    # 知识库书内段（c-knowledge-base v9）：绑定（含快照）＋选择运行 → kb/kb-book.yaml
    await _dump_kb_book(zf, db, project, prefix)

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
            put_yaml(f"volumes/{vol_ref}.yaml", vol_data)

        chapters = (
            await db.scalars(
                select(Chapter)
                .where(Chapter.volume_id == vol.id)
                .order_by(Chapter.chapter_no)
            )
        ).all()
        for ch in chapters:
            put_yaml(f"chapters/{ch.ref}.yaml", assemble_chapter(ch))
            for ver in (
                await db.scalars(
                    select(ChapterVersion)
                    .where(ChapterVersion.chapter_id == ch.id)
                    .order_by(ChapterVersion.version)
                )
            ).all():
                put(f"versions/{ch.ref}/v{ver.version}.json", ver.snapshot)
            for prompt in (
                await db.scalars(
                    select(ChapterPrompt).where(ChapterPrompt.chapter_id == ch.id)
                )
            ).all():
                put(f"prompts/{ch.ref}-{prompt.name}.md", prompt.content)

            # 朱雀检测存档（c-zhuque-persist：备份＝完整资料迁移）；无档不写；
            # 存档 JSON 损坏 → 跳过该章（与导入侧容错对齐），不炸整书导出
            from models.zhuque import ZhuqueResultArchive

            zq = await db.get(ZhuqueResultArchive, ch.id)
            if zq is not None:
                import json as _json

                try:
                    _zq_result = _json.loads(zq.result)
                except ValueError:
                    _zq_result = None
                if _zq_result is not None:
                    put(
                        f"zhuque/{ch.ref}.json",
                        _json.dumps({
                            "prose_hash": zq.prose_hash,
                            "result": _zq_result,
                            "checked_at": zq.checked_at,
                        }, ensure_ascii=False),
                    )

    # 归档（原文 + manifest 旁路元数据）——书级块，与卷遍历解耦（c-backup-archive-dedup：
    # 误置卷循环内会致 N 卷书每条归档写 N 遍 + manifest N 倍追加 + 全文字段 SELECT 放大）。
    # 排序键须全序（c-backup-archive-dedup PR 评审 P1）：ghost 支线章与主章同卷同章号，
    # 卷序+章序不足以定序，补 ref（同书唯一）兜底，manifest 顺序不再依赖查询计划。
    # join(Volume) 只为排序存在——「章必有卷」（volume_id NOT NULL + FK CASCADE）为不变量。
    manifest_archives: list[dict] = []
    archives = (
        await db.scalars(
            select(Archive)
            .join(Chapter)
            .join(Volume)
            .where(Chapter.project_id == project.id)
            .order_by(Volume.volume_no, Chapter.chapter_no, Chapter.ref)
        )
    ).all()
    for arch in archives:
        name = _archive_filename(arch.chapter.ref, arch.title)
        put(f"archives/{name}", arch.content)
        manifest_archives.append({
            "filename": name,
            "ref": arch.chapter.ref,
            "title": arch.title,
            "summary": arch.summary,
            "archived_at": arch.archived_at.isoformat()
            if arch.archived_at
            else None,
        })

    if manifest_archives:
        put_yaml("archives/manifest.yaml", {"archives": manifest_archives})


# ── 配置包（user 子集 + api_configs，密钥明文——导入端重加密） ────────────────



async def _origin_chapter_ref(db, chapter_id: str | None) -> str:
    """关系来源章 id → 导出 ref（vol-N-ch-M）；解析失败留空（不阻断导出）。"""
    if not chapter_id:
        return ""
    from models.chapter import Chapter

    row = await db.get(Chapter, chapter_id)
    return row.ref if row is not None else ""

async def _dump_characters(zf, db, project, prefix: str = "") -> None:
    """角色段 v2：characters/characters.yaml + characters/relations.yaml。

    prefix：多书包每书目录前缀（c-backup-characters-prefix——曾漏传致整库包多书
    角色文件写包根互相覆盖且导入端读不到）；单书布局默认空串（包根）。

    id / seq / legacy 原文全部随包往返（roundtrip 断言的稳定性依据）。
    """
    from characters.legacy_map import character_to_export
    from models.character import Character, CharacterRelation

    cards = (
        await db.scalars(
            select(Character)
            .where(Character.novel_id == project.id)
            .order_by(Character.seq)
        )
    ).all()
    if not cards:
        return
    rels = (
        await db.scalars(
            select(CharacterRelation).where(CharacterRelation.novel_id == project.id)
        )
    ).all()
    payload = {
        "characters": [character_to_export(c) for c in cards],
        "relations": [
            {
                "id": r.id,
                "owner_id": r.owner_id,
                "other_id": r.other_id,
                "rel_type": r.rel_type,
                "stance": r.stance,
                "note": r.note,
                "ch_ref": r.ch_ref,
                # archive-reconcile：来源章（章 id → 导出时解析为 ref；不可解析留空）
                "origin_chapter": await _origin_chapter_ref(db, r.origin_chapter_id),
            }
            for r in rels
        ],
    }
    zf.writestr(
        prefix + "characters/characters.yaml",
        yaml.safe_dump(payload["characters"], allow_unicode=True, sort_keys=False),
    )
    zf.writestr(
        prefix + "characters/relations.yaml",
        yaml.safe_dump(payload["relations"], allow_unicode=True, sort_keys=False),
    )



async def _dump_images(zf, db, project, prefix: str = "") -> None:
    """v7 图像段：current 封面/头像 + full/thumb + 书/角色图像设置。

    候选/previous 是运行期临时资产，不随包；恢复后 current 直接成为当前图。
    """
    from models.character import Character
    from models.image_asset import (
        BookImageSettings,
        CharacterImageSettings,
        ImageAsset,
        ImageAssetBlob,
        ImageConfig,
    )

    settings = await db.get(BookImageSettings, project.id)
    char_ids = select(Character.id).where(Character.novel_id == project.id)
    char_settings = (
        await db.scalars(
            select(CharacterImageSettings).where(
                CharacterImageSettings.character_id.in_(char_ids)
            )
        )
    ).all()
    assets = (
        await db.scalars(
            select(ImageAsset)
            .where(ImageAsset.novel_id == project.id, ImageAsset.status == "current")
            .order_by(ImageAsset.kind, ImageAsset.created_at)
        )
    ).all()
    if not settings and not char_settings and not assets:
        return

    config_name = ""
    if settings and settings.image_config_id:
        cfg = await db.get(ImageConfig, settings.image_config_id)
        config_name = cfg.name if cfg else ""

    manifest = {
        "version": 1,
        "book": {
            "style_key": settings.style_key if settings else "ink",
            "cover_prompt": settings.cover_prompt if settings else "",
            "image_model": settings.image_model if settings else "",
            "image_config_name": config_name,
        },
        "characters": [
            {
                "character_id": row.character_id,
                "avatar_prompt": row.avatar_prompt,
            }
            for row in char_settings
        ],
        "assets": [
            {
                "asset_id": a.id,
                "kind": a.kind,
                "character_id": a.character_id,
                "version": a.version,
                "sha256": a.sha256,
                "mime": a.mime,
                "width": a.width,
                "height": a.height,
                "bytes": a.bytes,
                "source": a.source,
                "provider": a.provider,
                "model": a.model,
                "style_key": a.style_key,
                "prompt_hash": a.prompt_hash,
                "prompt_text": a.prompt_text,
                "negative_prompt": a.negative_prompt,
                "prompt_template_version": a.prompt_template_version,
                "seed": a.seed,
                "adopted_at": a.adopted_at.isoformat() if a.adopted_at else None,
            }
            for a in assets
        ],
    }
    for asset in assets:
        blobs = (
            await db.execute(
                select(ImageAssetBlob.variant, ImageAssetBlob.data).where(
                    ImageAssetBlob.asset_id == asset.id
                )
            )
        ).all()
        for variant, data in blobs:
            if variant in ("full", "thumb"):
                zf.writestr(f"{prefix}images/{asset.id}-{variant}.webp", data)
    zf.writestr(
        prefix + "images/manifest.yaml",
        yaml.safe_dump(manifest, allow_unicode=True, sort_keys=False),
    )


async def _dump_hooks(zf, db, project, prefix: str = "") -> None:
    """伏笔段 v3（foreshadow-settings-v2 tasks 3.1）：hooks/hooks.yaml。

    spec 字段白名单：seq/description/type/priority/status/四列章 ref/payoff_note。
    章引用一律 id→ref 解析（ref=vol-N-ch-M 规范形，与 chapters/{ref}.yaml 同名），
    解析不了置空——包不存运行态 chapter id，导入时章 id 重新生成。seq 原样导出。
    无伏笔的书不写该文件（沿用角色段口径，老包形状不受影响）。
    """
    from models.chapter import Chapter
    from models.hook import NovelHook

    hooks = (
        await db.scalars(
            select(NovelHook)
            .where(NovelHook.novel_id == project.id)
            .order_by(NovelHook.seq)
        )
    ).all()
    if not hooks:
        return
    rows = (
        await db.execute(
            select(Chapter.id, Chapter.ref).where(Chapter.project_id == project.id)
        )
    ).all()
    id_to_ref = {cid: ref for cid, ref in rows}

    def _ref(chapter_id: str | None) -> str:
        return id_to_ref.get(chapter_id, "") if chapter_id else ""

    payload = {
        "hooks": [
            {
                "seq": h.seq,
                "description": h.description,
                "type": h.type,
                "priority": h.priority,
                "status": h.status,
                # 计划收束卷（c-db-version-hardening：白名单漏键致备份→恢复丢字段）
                "planned_volume_no": h.planned_volume_no,
                "introduced_chapter_ref": _ref(h.introduced_chapter_id),
                "planned_chapter_ref": _ref(h.planned_chapter_id),
                "resolved_chapter_ref": _ref(h.resolved_chapter_id),
                "mentioned_chapter_ref": _ref(h.mentioned_chapter_id),
                "payoff_note": h.payoff_note,
            }
            for h in hooks
        ],
    }
    zf.writestr(
        prefix + "hooks/hooks.yaml",
        yaml.safe_dump(payload, allow_unicode=True, sort_keys=False),
    )



async def _dump_kb_book(zf, db, project, prefix: str = "") -> None:
    """知识库书内段（c-knowledge-base v9）：书内 3 表 → kb/kb-book.yaml。

    bindings 带快照整行；match_runs/items 随书级联（无行不写，沿用单书包口径）。
    """
    from sqlalchemy import select as _select

    from models.kb import (
        KbBookBinding,
        KbBookEntry,
        KbBookEntryTag,
        KbMatchItem,
        KbMatchRun,
        KbPref,
    )

    def _rows(rows):
        out = []
        for r in rows:
            d = {}
            for c in r.__table__.columns:
                v = getattr(r, c.name)
                d[c.name] = v.isoformat() if isinstance(v, datetime) else v
            out.append(d)
        return out

    bindings = (
        await db.scalars(_select(KbBookBinding).where(KbBookBinding.novel_id == project.id).order_by(KbBookBinding.id))
    ).all()
    runs = (
        await db.scalars(_select(KbMatchRun).where(KbMatchRun.novel_id == project.id).order_by(KbMatchRun.id))
    ).all()
    book_entries = (
        await db.scalars(_select(KbBookEntry).where(KbBookEntry.novel_id == project.id).order_by(KbBookEntry.id))
    ).all()
    if not bindings and not runs and not book_entries:
        return
    # 书级副本的物化标签（c-kb-book-scope）：选择器候选域＝标签，必须随包走——
    # 只带条目不带标签，恢复后写法块会静默为空（delta 明文要求「重建标签索引」）
    book_tags = []
    book_prefs = []
    if book_entries:
        ids = [e.id for e in book_entries]
        for start in range(0, len(ids), 500):
            chunk = ids[start:start + 500]
            book_tags.extend(
                (
                    await db.scalars(
                        _select(KbBookEntryTag)
                        .where(KbBookEntryTag.entry_id.in_(chunk))
                        .order_by(KbBookEntryTag.id)
                    )
                ).all()
            )
            # 书副本的反馈权重（有用率）：随副本 id 天然书级，换机恢复后不得归零
            book_prefs.extend(
                (
                    await db.scalars(
                        _select(KbPref)
                        .where(KbPref.entry_id.in_(chunk))
                        .order_by(KbPref.id)
                    )
                ).all()
            )
    items = []
    if runs:
        items = (
            await db.scalars(
                _select(KbMatchItem).where(KbMatchItem.run_id.in_([r.id for r in runs])).order_by(KbMatchItem.id)
            )
        ).all()
    zf.writestr(
        prefix + "kb/kb-book.yaml",
        _yaml_str({
            "bindings": _rows(bindings),
            "match_runs": _rows(runs),
            "match_items": _rows(items),
            "book_entries": _rows(book_entries),  # c-kb-book-scope：书级知识副本（兼容键不升版）
            "book_entry_tags": _rows(book_tags),  # 物化标签投影（恢复重建索引用）
            "book_prefs": _rows(book_prefs),  # 副本反馈权重（书级心智随包走）
        }),
    )


async def build_config_package_bytes(
    db, user_id: str, backup_origin_id: str | None = None,
    book_ids: list[str] | None = None,
) -> tuple[bytes, str]:
    from models.user import User

    user = await db.get(User, user_id)
    if user is None:
        raise ExportJobError("user_not_found", "用户不存在")
    from api_configs.crypto import decrypt_api_key
    from api_configs.model_limits import parse_model_output_limits
    from models.api_config import ApiConfig
    from models.image_asset import ImageConfig

    rows = (
        await db.scalars(select(ApiConfig).where(ApiConfig.user_id == user.id))
    ).all()
    configs = sorted(rows, key=lambda c: c.created_at or datetime.min)
    image_rows = (
        await db.scalars(select(ImageConfig).where(ImageConfig.user_id == user.id))
    ).all()
    image_configs = sorted(image_rows, key=lambda c: c.created_at or datetime.min)

    from models.character_library import CharacterLibrary, CharacterLibraryBlob

    library_rows = (
        await db.scalars(select(CharacterLibrary).where(CharacterLibrary.user_id == user.id))
    ).all()
    library_rows = sorted(library_rows, key=lambda c: c.created_at or datetime.min)
    library_blobs: dict[str, dict[str, bytes]] = {}
    if library_rows:
        blob_rows = (
            await db.scalars(
                select(CharacterLibraryBlob).where(
                    CharacterLibraryBlob.library_id.in_([c.id for c in library_rows])
                )
            )
        ).all()
        for b in blob_rows:
            library_blobs.setdefault(b.library_id, {})[b.variant] = b.data

    kb_section, kb_entry_blob_rows = await _kb_account_section(db, user.id)

    from assistant.agent_backup_binding_service import new_backup_origin_id
    from backup.assistant_export import export_account_assistant

    origin = backup_origin_id or new_backup_origin_id()
    assistant_section = await export_account_assistant(
        db, user_id=user.id, book_ids=book_ids
    )

    payload = {
        "format_version": FORMAT_VERSION,
        "backup_origin_id": origin,
        "exported_at": datetime.now(UTC).replace(tzinfo=None).isoformat(timespec="seconds"),
        "user": {
            "display_name": user.display_name or "",
            # legacy 默认 AI 三件套：仅非空时导出（导入端同口径只补空）
            "api_key": user.api_key or "",
            "api_base_url": user.api_base_url or "",
            "api_model": user.api_model or "",
        },
        "api_configs": [
            {
                "name": c.name,
                "vendor": c.vendor,
                "vendor_display_name": c.vendor_display_name,
                "vendor_override": c.vendor_override,
                # 加键兼容契约内（不升 format_version）；旧版导入端忽略未知键
                "api_format": getattr(c, "api_format", None) or "openai",
                # 思考参数（c-thinking-config）：同上兼容契约，旧包无此键导入端兜底
                "thinking_enabled": bool(getattr(c, "thinking_enabled", False)),
                "thinking_effort": getattr(c, "thinking_effort", None) or "low",
                # 模型级输出上限（c-modelconfig-max-output）：旧包无此键导入端兜底空 map
                "model_output_limits": parse_model_output_limits(
                    getattr(c, "model_output_limits", None)
                ),
                "api_key": decrypt_api_key(c.api_key) if c.api_key else "",
                "base_url": c.base_url,
                "models": c.models,
                "models_updated_at": c.models_updated_at.isoformat()
                if c.models_updated_at
                else None,
                "created_at": c.created_at.isoformat() if c.created_at else None,
            }
            for c in configs
        ],
        "image_configs": [
            {
                "name": c.name,
                "provider": c.provider,
                "base_url": c.base_url,
                "api_key": decrypt_api_key(c.api_key) if c.api_key else "",
                "default_model": c.default_model,
                "models": c.models,
                "declared_capabilities": c.declared_capabilities,
                "is_default": bool(c.is_default),
                "status": c.status,
                "created_at": c.created_at.isoformat() if c.created_at else None,
            }
            for c in image_configs
        ],
        "character_library": _library_section(library_rows, library_blobs),
        # 知识库段（c-knowledge-base v9）：账号 8 表；导入端跳过 tags、恢复后重建索引
        "knowledge_base": kb_section,
        # 助手账号级段（v10）：作家画像内容/暂停/清空状态 + 独立账号级终态交互。
        # 画像事件（行为事件源）不随包；这里也不含任何会话/消息/运行日志。
        "assistant": assistant_section,
        "assistant_present": bool(assistant_section.get("present")),
    }
    raw = _yaml_str(payload)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("config.yaml", raw)
        # 头像照图像资产先例走独立二进制条目（不塞 base64）
        for cid, variants in library_blobs.items():
            for variant, data in variants.items():
                zf.writestr(f"character_library/avatars/{cid}-{variant}.webp", data)
        # 知识库条目头像（刀2c ① 新卡字节住 kb_entry_blobs）：同先例独立条目
        for b in kb_entry_blob_rows:
            zf.writestr(f"kb/entry-avatars/{b['entry_id']}-{b['variant']}.webp", b["data"])
    return buf.getvalue(), config_zip_name()


async def _kb_account_section(db, user_id: str) -> tuple[dict, list[dict]]:
    """配置包 knowledge_base 段：账号 8 表全量行（datetime isoformat；json 列原样字符串）。

    第二返回值＝条目头像字节行（带 data，只进 zip 独立条目；yaml 段只留元数据）。
    """
    from models.kb import (
        KbBaselineOverlay,
        KbConcept,
        KbEntryBlob,
        KbEntryMerge,
        KbEntryTag,
        KbKnowledge,
        KbLibrary,
        KbLibraryItem,
        KbOrganizeFeedback,
        KbOrganizeFinding,
        KbOrganizeOutput,
        KbOrganizeRun,
        KbPref,
        KbRelation,
    )

    def _rows(rows):
        out = []
        for r in rows:
            d = {}
            for c in r.__table__.columns:
                v = getattr(r, c.name)
                d[c.name] = v.isoformat() if isinstance(v, datetime) else v
            out.append(d)
        return out

    sections = {}
    for name, model in (
        ("entries", KbKnowledge), ("concepts", KbConcept), ("entry_tags", KbEntryTag),
        ("relations", KbRelation), ("organize_runs", KbOrganizeRun),
        ("organize_findings", KbOrganizeFinding),
        ("organize_feedback", KbOrganizeFeedback),
        ("libraries", KbLibrary), ("prefs", KbPref),
        # 基线覆盖（c-kb-baseline 批B）：账号级用户资产（hide/edit 副本）随账号包走；
        # 只读基线层是设备级、靠重同步重建，不进备份
        ("baseline_overlays", KbBaselineOverlay),
    ):
        rows = (await db.scalars(select(model).where(model.user_id == user_id))).all()
        sections[name] = _rows(rows)
    # 库成员 join 表无 user_id 列：经用户库收敛（防串账号）
    lib_ids = [r["id"] for r in sections["libraries"]]
    if lib_ids:
        rows = (await db.scalars(select(KbLibraryItem).where(KbLibraryItem.library_id.in_(lib_ids)))).all()
        sections["library_items"] = _rows(rows)
    else:
        sections["library_items"] = []
    # 整理明细与合并指向无 user_id 列：经用户 run/条目收敛（防串账号）
    run_ids = [r["id"] for r in sections["organize_runs"]]
    if run_ids:
        sections["organize_outputs"] = _rows(
            (await db.scalars(select(KbOrganizeOutput).where(KbOrganizeOutput.run_id.in_(run_ids)))).all()
        )
    else:
        sections["organize_outputs"] = []
    entry_ids = [r["id"] for r in sections["entries"]]
    if entry_ids:
        sections["entry_merges"] = _rows(
            (await db.scalars(select(KbEntryMerge).where(KbEntryMerge.surviving_id.in_(entry_ids)))).all()
        )
    else:
        sections["entry_merges"] = []
    # 条目头像字节（表无 user_id 列：经用户条目收敛，防串账号）；字节不进 yaml
    blob_rows: list[dict] = []
    entry_ids = [r["id"] for r in sections["entries"]]
    if entry_ids:
        for b in (
            await db.scalars(select(KbEntryBlob).where(KbEntryBlob.entry_id.in_(entry_ids)))
        ).all():
            blob_rows.append({"entry_id": b.entry_id, "variant": b.variant, "data": b.data})
    sections["entry_blobs"] = [
        {"entry_id": b["entry_id"], "variant": b["variant"]} for b in blob_rows
    ]
    # 基线覆盖带上「导出设备当时的原件元数据」（c-kb-baseline 评审 P2）：恢复端若该
    # src_key 已不在当前基线层（官方下架/包更新），没有这份元数据就只能干瞪眼——
    # 覆盖行仍在但永远不可见。enrichment 让它能就地提升为用户自有条目。
    ovs = sections.get("baseline_overlays") or []
    keys = [o["src_key"] for o in ovs if o.get("src_key")]
    if keys:
        from models.kb import KbBaselineEntry

        base = {
            r.src_key: r
            for r in (
                await db.scalars(select(KbBaselineEntry).where(KbBaselineEntry.src_key.in_(keys)))
            ).all()
        }
        for o in ovs:
            b = base.get(o.get("src_key"))
            if b is not None:
                o["base_meta"] = {
                    "genre": b.genre, "concept": b.concept, "title": b.title,
                    "payload_json": b.payload_json, "when_json": b.when_json,
                    "instruction": b.instruction,
                }
    return sections, blob_rows


async def config_preview(db, user_id: str) -> dict:
    from models.user import User

    user = await db.get(User, user_id)
    """下载前确认数据：掩码密钥（前 3 后 4），两步导出确认弹层用。"""
    from api_configs.crypto import decrypt_api_key
    from models.api_config import ApiConfig

    def _mask(key: str) -> str:
        if not key:
            return "未填"
        return f"{key[:3]}{'*' * 8}{key[-4:]}" if len(key) > 8 else "*" * len(key)

    rows = (await db.scalars(select(ApiConfig).where(ApiConfig.user_id == user.id))).all()
    from models.kb import KbBaselineOverlay, KbKnowledge, KbLibrary

    kb_entries_n = (
        await db.scalars(select(func.count(KbKnowledge.id)).where(KbKnowledge.user_id == user.id))
    ).first() or 0
    kb_libs_n = (
        await db.scalars(select(func.count(KbLibrary.id)).where(KbLibrary.user_id == user.id))
    ).first() or 0
    kb_overlays_n = (
        await db.scalars(
            select(func.count(KbBaselineOverlay.id)).where(KbBaselineOverlay.user_id == user.id)
        )
    ).first() or 0
    return {
        "warning": "配置包含明文 API Key，请妥善保管与传输",
        "knowledge_base": {
            "entries": int(kb_entries_n or 0),
            "libraries": int(kb_libs_n or 0),
            "baseline_overlays": int(kb_overlays_n or 0),
        },
        "account": user.display_name or user.email,
        "configs": [
            {
                "name": c.name,
                "vendor_display_name": c.vendor_display_name or c.vendor,
                "base_url": c.base_url,
                "api_key_masked": _mask(
                    decrypt_api_key(c.api_key) if c.api_key else ""
                ),
            }
            for c in rows
        ],
    }


# ── 任务化导出：选目录 → 后台线程写双包 → status 轮询真进度 ───────────────────


# 任务机制已抽到 job_runner（c-manual任务骨架单源）；本模块只留薄适配——
# 对外签名（start_backup_job/start_single_job/job_status/_set/_phase/ExportJobError）不变，
# 负载字段（books_total/current_book 等）归 backup 私有，扁平结构与既有测试/前端零消费面兼容。
ExportJobError = JobError


def _set(**kw) -> None:
    _jr_set(**kw)


def _phase(name: str, current_book: str | None = None) -> None:
    from job_runner import phase as _jp

    _jp(name, current_book=current_book) if current_book is not None else _jp(name)


def start_backup_job(target_dir: str, user_id: str, include_config: bool) -> dict | None:
    """单飞：已有任务在跑返回 None（路由层转 409）。"""
    return _jr_start(
        "backup", _run_backup_thread, user_id,
        target_dir=target_dir or "", target_file="",
        include_config=include_config,
        books_total=0, books_done=0, current_book="",
        bytes_written=0, files=[],
    )


def start_single_job(target_file: str, user_id: str, book_id: str) -> dict | None:
    return _jr_start(
        "single", _run_single_thread, user_id,
        target_dir="", target_file=target_file or "",
        book_id=book_id or "",
        include_config=True,
        books_total=0, books_done=0, current_book="",
        bytes_written=0, files=[],
    )


def job_status() -> dict:
    return _jr_status()


def _run_backup_thread(payload: dict, user_id: str) -> None:
    def _body() -> None:
        asyncio.run(export_backup_to_dir(payload["target_dir"], user_id, payload["include_config"]))

    run_thread(_body)


async def _dump_assistant_book(zf, db, project, prefix: str = "") -> bool:
    """完整备份 v10：把一本书的助手段写入 agent/assistant.yaml。

    单书交付不调用本函数（``dump_book_into`` 保持不含任何助手私有数据）。
    只在有记录时写文件；无记录的书保持旧包形状（v10 空段也属“旧备份缺段”）。
    """
    from backup.assistant_export import export_book_assistant

    section = await export_book_assistant(
        db, user_id=project.user_id, novel_id=project.id
    )
    if not section.get("present"):
        return False
    zf.writestr(prefix + "agent/assistant.yaml", _yaml_str(section))
    return True


async def export_backup_to_dir(target_dir: str, user_id: str, include_config: bool) -> None:
    from assistant.agent_backup_binding_service import new_backup_origin_id
    from models.project import Novel
    from models.user import User

    target = Path(target_dir)
    _phase("probe")
    target.mkdir(parents=True, exist_ok=True)
    probe = target / ".ainovel-write-probe"
    probe.write_text("ok")
    probe.unlink()

    # 稳定备份来源 id：同一份备份重复恢复复用这一身份（binding 幂等），
    # 每次导出新备份各自独立。配置包与资产包共用一个 origin。
    backup_origin_id = new_backup_origin_id()

    async with async_session() as db:
        # 单一一致性读事务：显式 BEGIN 后整次导出（书籍 + 助手 + 配置）读同一
        # 已提交快照；绝不复制活跃 WAL/主库文件。SQLite 的 pysqlite 驱动对
        # SELECT 不自动 BEGIN，故显式发起（无写事务时）。
        from sqlalchemy import text as _sql_text

        connection = await db.connection()
        if connection.dialect.name == "sqlite":
            raw_connection = await connection.get_raw_connection()
            if getattr(raw_connection.driver_connection, "in_transaction", None) is False:
                await db.execute(_sql_text("BEGIN"))
        # loginless-data-exit：user_id=None → 免登整库无主化（事故场景可能
        # User 行残缺——不再以 User 行存在为前提）；登录态按用户范围不变
        if user_id is None:
            books = (
                await db.scalars(
                    select(Novel)
                    .where(Novel.status != "deleted")
                    .order_by(Novel.created_at)
                )
            ).all()
        else:
            user = await db.get(User, user_id)
            if user is None:
                raise ExportJobError("user_not_found", "用户不存在")
            books = (
                await db.scalars(
                    select(Novel)
                    .where(Novel.user_id == user_id, Novel.status != "deleted")
                    .order_by(Novel.created_at)
                )
            ).all()
        _set(books_total=len(books))

        # 是否含助手记录（manifest 标志）：逐书助手段 + 配置包账号级画像/交互。
        # 旧包缺该段/标志时导入端不触碰本机助手数据。
        from backup.assistant_export import has_account_assistant

        assistant_in_config = False
        if include_config and user_id is not None:
            assistant_in_config = await has_account_assistant(db, user_id=user_id)

        _phase("assets")
        assets_path = target / backup_zip_name()
        part = Path(str(assets_path) + ".part")
        books_meta: list[dict] = []
        has_assistant_records = assistant_in_config
        with zipfile.ZipFile(part, "w", zipfile.ZIP_DEFLATED) as zf:
            for idx, project in enumerate(books, start=1):
                prefix = f"projects/{project.slug}/"
                _phase("assets", project.name)
                await dump_book_into(zf, db, project, prefix=prefix)
                book_assistant_present = await _dump_assistant_book(
                    zf, db, project, prefix=prefix
                )
                if book_assistant_present:
                    has_assistant_records = True
                books_meta.append({
                    "slug": project.slug, "name": project.name,
                    "created_at": project.created_at.isoformat() if project.created_at else None,
                    "assistant_present": book_assistant_present,
                })
                _set(books_done=idx)
            # 包级清单（契约文件：导入端形态探测的锚点）；写在最后以获得
            # has_assistant_records（books 顺序/内容与旧版一致，仅追加字段）。
            zf.writestr("backup.yaml", _yaml_str({
                **_contract_header(),
                "backup_origin_id": backup_origin_id,
                "has_assistant_records": bool(has_assistant_records),
                "assistant_present": bool(has_assistant_records),
                "books": books_meta,
            }))
        part.replace(assets_path)

        config_name = None
        if include_config:
            _phase("config")
            data, config_name = await build_config_package_bytes(
                db, user_id, backup_origin_id=backup_origin_id,
                book_ids=[b.id for b in books],
            )
            config_path = target / config_name
            config_part = Path(str(config_path) + ".part")
            config_part.write_bytes(data)
            config_part.replace(config_path)

        files = [assets_path.name] + ([config_name] if config_name else [])
        _set(files=files)


def _run_single_thread(payload: dict, user_id: str) -> None:
    def _body() -> None:
        asyncio.run(_single_async(payload["target_file"], user_id, payload["book_id"]))

    run_thread(_body)


async def _single_async(target_file: str, user_id: str, book_id: str) -> None:
    from models.project import Novel

    target = Path(target_file)
    _phase("assets")
    target.parent.mkdir(parents=True, exist_ok=True)
    async with async_session() as db:
        project = await db.get(Novel, book_id)
        if project is None or project.status == "deleted":
            raise ExportJobError("not_found", "作品不存在")
        part = Path(str(target) + ".part")
        with zipfile.ZipFile(part, "w", zipfile.ZIP_DEFLATED) as zf:
            await dump_book_into(zf, db, project, prefix="")
        part.replace(target)
        _set(files=[target.name])
