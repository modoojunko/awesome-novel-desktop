"""包导入引擎（c-novel-export-roundtrip PR2）。

单轨升级恢复路径：备份包 → 形态探测+校验 → 逐书单事务落库+智能挂回。
零迁移零召回（旧库留档零接触）。
"""

import json
import logging
import re
import uuid
import zipfile
from datetime import datetime
from pathlib import Path

import yaml
from sqlalchemy import select, update

from backup.format import FORMAT_VERSION, belongs_to_ref
from config import book_root

logger = logging.getLogger(__name__)


def _parse_dt(value) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None


def detect_kind(zf: zipfile.ZipFile) -> str:
    names = set(zf.namelist())
    if "backup.yaml" in names:
        return "assets"
    if "config.yaml" in names:
        return "config"
    if "project.yaml" in names or "project.json" in names:
        return "single"
    return "unknown"


def validate_paths(zf: zipfile.ZipFile) -> None:
    for name in zf.namelist():
        p = Path(name)
        if p.is_absolute() or ".." in p.parts or (len(name) > 1 and name[1] == ":"):
            raise ValueError(f"非法路径: {name}")


_ASSISTANT_LIST_KEYS = (
    "agent_threads", "agent_sessions", "agent_messages", "agent_artifacts",
    "agent_compactions", "agent_approvals", "agent_interactions",
    "book_agent_memory", "book_decisions",
)


def _stable_backup_origin(raw: bytes) -> str:
    """老/手工 v10 包缺 ``backup_origin_id`` 时的稳定兜底身份。

    同一份包（同字节）反复导入得到同一 origin，绑定仍幂等；真实导出总带
    manifest 的显式 origin（不依赖这个兜底）。
    """
    import hashlib

    return "bkp_" + hashlib.sha256(raw).hexdigest()[:32]


def _assistant_section_has_records(section) -> bool:
    if not isinstance(section, dict):
        return False
    for key in _ASSISTANT_LIST_KEYS:
        rows = section.get(key)
        if isinstance(rows, list) and rows:
            return True
    return False


def _load_book_assistant_section(zf: zipfile.ZipFile, book_dir: str) -> dict | None:
    """读取 ``agent/assistant.yaml``；缺段/坏段返回 None（旧包兼容）。"""
    name = f"{book_dir}agent/assistant.yaml"
    if name not in set(zf.namelist()):
        return None
    try:
        data = yaml.safe_load(zf.read(name))
    except (yaml.YAMLError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def parse_package(paths: list[str]) -> dict:
    books = []
    config_data = None
    warnings = []
    schema_version = None
    explicit_origin = None
    asset_origin = None
    config_origin = None
    assistant_present = False

    for ps in paths:
        p = Path(ps)
        if not p.exists():
            warnings.append(f"文件不存在: {p.name}")
            continue
        try:
            zf = zipfile.ZipFile(p)
        except zipfile.BadZipFile:
            warnings.append(f"不是有效的 zip 文件: {p.name}")
            continue
        validate_paths(zf)
        kind = detect_kind(zf)
        names = set(zf.namelist())

        if kind == "assets":
            raw_meta = zf.read("backup.yaml")
            meta = yaml.safe_load(raw_meta)
            sv = meta.get("format_version", 0) if meta else 0
            schema_version = max(schema_version or 0, sv)
            origin = (meta or {}).get("backup_origin_id") or _stable_backup_origin(raw_meta)
            if (meta or {}).get("backup_origin_id") and explicit_origin is None:
                explicit_origin = origin
            if asset_origin is None:
                asset_origin = origin
            asset_has_assistant = False
            for entry in meta.get("books", []):
                slug = entry.get("slug", "")
                book_dir = f"projects/{slug}/"
                proj_data = yaml.safe_load(zf.read(f"{book_dir}project.yaml"))
                section = _load_book_assistant_section(zf, book_dir)
                book_assistant = _assistant_section_has_records(section)
                if book_assistant:
                    asset_has_assistant = True
                books.append({
                    "name": proj_data.get("name", ""), "path": book_dir,
                    "source_zip": ps, "assistant_present": book_assistant,
                })
            # 内容为实：manifest 的 has_assistant_records 只是登记标志；段被
            # 删除/为空的 v10 包按“旧备份缺段”处理（不得宣称恢复了助手记录）。
            if asset_has_assistant:
                assistant_present = True
        elif kind == "single":
            pn = "project.yaml" if "project.yaml" in names else "project.json"
            proj_data = yaml.safe_load(zf.read(pn))
            # 单书包同样受版本闸约束（此前只有 assets 包读版本——修洞）
            sv = proj_data.get("format_version", 0) if isinstance(proj_data, dict) else 0
            schema_version = max(schema_version or 0, sv or 0)
            books.append({"name": proj_data.get("name", ""), "path": "", "source_zip": ps})
        elif kind == "config":
            raw_config = zf.read("config.yaml")
            config_data = yaml.safe_load(raw_config)
            # 角色库段（v8）：头像字节从 zip 独立条目读入（旧包无该段＝无键）。
            if isinstance(config_data, dict) and isinstance(
                config_data.get("character_library"), list
            ):
                for entry in config_data["character_library"]:
                    if not isinstance(entry, dict) or not entry.get("id"):
                        continue
                    avatar_data = {}
                    for variant in ("full", "thumb"):
                        name = f"character_library/avatars/{entry['id']}-{variant}.webp"
                        if name in names:
                            avatar_data[variant] = zf.read(name)
                    if avatar_data:
                        entry["avatar_data"] = avatar_data
            # 知识库条目头像（刀2c ①）：字节从 zip 独立条目读入（旧包无该段＝无键）。
            kb_section = (
                config_data.get("knowledge_base") if isinstance(config_data, dict) else None
            )
            if isinstance(kb_section, dict) and isinstance(kb_section.get("entry_blobs"), list):
                for row in kb_section["entry_blobs"]:
                    if not isinstance(row, dict) or not row.get("entry_id"):
                        continue
                    blob_name = f"kb/entry-avatars/{row['entry_id']}-{row.get('variant')}.webp"
                    if blob_name in names:
                        row["data"] = zf.read(blob_name)
            if isinstance(config_data, dict):
                origin = config_data.get("backup_origin_id") or _stable_backup_origin(raw_config)
                if config_data.get("backup_origin_id") and explicit_origin is None:
                    explicit_origin = origin
                if config_origin is None:
                    config_origin = origin
                assistant = config_data.get("assistant")
                if isinstance(assistant, dict):
                    profile = assistant.get("writer_profile")
                    interactions = assistant.get("interactions")
                    if (
                        (isinstance(profile, dict) and bool(profile))
                        or (isinstance(interactions, list) and bool(interactions))
                    ):
                        assistant_present = True

    # 格式契约演进规则（backup-restore spec）：高于本应用支持的格式版本一律拒绝，
    # 防止新格式包被旧应用静默半恢复。v0（无版本号）按兼容模式全量回吃。
    if schema_version and schema_version > FORMAT_VERSION:
        raise ValueError(
            f"备份包格式版本较高（v{int(schema_version)}），请先升级应用到最新版本再恢复"
        )

    backup_origin_id = explicit_origin or asset_origin or config_origin
    return {
        "books": books, "config": config_data, "warnings": warnings,
        "schema_version": schema_version,
        "backup_origin_id": backup_origin_id,
        "assistant_present": bool(assistant_present),
        "has_assistant_records": bool(assistant_present),
    }


async def persist_package(
    db,
    user_id: str,
    paths: list[str],
    include_config: bool = True,
    overwrite_writer_profile: bool = False,
) -> dict:
    """逐书落库+可选配置恢复；书为原子单元（单书 SAVEPOINT），失败可单独重试。

    每书成功即显式提交——SQLite 下无真 BEGIN 时最外层 SAVEPOINT 的 RELEASE 恰好
    等价提交（方言巧合），显式化后持久性不再依赖语句顺序。书全部落库后执行智能
    挂回（backup-restore spec）：active 配置唯一→全挂；书内模型名命中恰一个
    配置→挂之；否则置空待选。收尾提交让配置恢复（含 config-only 包）与挂回
    在返回前确定持久化；挂回异常则冒泡，已落书保持，挂回不生效。

    助手数据（v10）：只补充不清理，同身份经 ``agent_backup_bindings`` 幂等跳过；
    旧包/v10 空段不写不删本机助手数据；画像默认跳过、仅
    ``overwrite_writer_profile=True``（预览里作者显式确认）才覆盖本机画像。
    """
    from backup.assistant_restore import (
        build_assistant_report,
        detect_local_assistant_present,
        merge_assistant_stats,
        new_assistant_stats,
        restore_account_interactions,
        restore_book_assistant,
        restore_writer_profile,
    )

    results = []
    info = parse_package(paths)
    local_assistant_present = await detect_local_assistant_present(db, user_id)
    backup_assistant_present = bool(info.get("assistant_present"))
    assistant_origin = info.get("backup_origin_id")
    assistant_stats = new_assistant_stats()

    config_assistant = None
    config_version = 0
    backup_profile_present = False
    writer_profile_action = "absent"
    config_included = bool(include_config and info.get("config"))
    if isinstance(info.get("config"), dict):
        config_version = int(info["config"].get("format_version") or 0)
        if config_version >= 10:
            candidate = info["config"].get("assistant")
            if isinstance(candidate, dict):
                config_assistant = candidate
                profile = candidate.get("writer_profile")
                backup_profile_present = isinstance(profile, dict) and bool(profile)

    if info["config"] and include_config:
        await _restore_config(db, user_id, info["config"])
        if config_assistant is not None and backup_profile_present and assistant_origin:
            writer_profile_action = await restore_writer_profile(
                db,
                backup_origin_id=assistant_origin,
                user_id=user_id,
                profile_payload=config_assistant.get("writer_profile"),
                stats=assistant_stats,
                overwrite=bool(overwrite_writer_profile),
            )

    novel_ids: list[str] = []
    for ps in paths:
        p = Path(ps)
        if not p.exists():
            continue
        try:
            zf = zipfile.ZipFile(p)
        except zipfile.BadZipFile:
            continue
        kind = detect_kind(zf)
        validate_paths(zf)

        if kind == "assets":
            meta = yaml.safe_load(zf.read("backup.yaml")) or {}
            package_version = int(meta.get("format_version") or 0)
            package_origin = meta.get("backup_origin_id") or assistant_origin
            for entry in meta.get("books", []):
                slug = entry.get("slug", "")
                book_dir = f"projects/{slug}/"
                book_stats = new_assistant_stats()

                # v10 助手段（单书交付包不走这里）：先读段/来源书 id，用于幂等
                # 目标书复用（同一备份的失败重试落在同一目标书、仅补缺失项）。
                section = None
                source_novel_id = ""
                if package_version >= 10:
                    section = _load_book_assistant_section(zf, book_dir)
                    if section is not None and _assistant_section_has_records(section):
                        proj_early = yaml.safe_load(
                            zf.read(f"{book_dir}project.yaml")
                        ) or {}
                        source_novel_id = str(
                            proj_early.get("id") or proj_early.get("slug") or slug
                        )
                    else:
                        section = None

                reuse_novel_id = None
                if section is not None and source_novel_id and package_origin:
                    try:
                        from assistant.agent_backup_binding_service import (
                            KIND_NOVEL,
                            get_binding,
                        )
                        from models.project import Novel as _Novel

                        existing_novel = await get_binding(
                            db,
                            backup_origin_id=package_origin,
                            kind=KIND_NOVEL,
                            source_id=source_novel_id,
                            user_id=user_id,
                        )
                        if existing_novel is not None and existing_novel.target_id:
                            candidate = await db.get(_Novel, existing_novel.target_id)
                            if (
                                candidate is not None
                                and candidate.user_id == user_id
                                and candidate.status != "deleted"
                            ):
                                reuse_novel_id = candidate.id
                    except Exception as exc:  # noqa: BLE001 — 只影响复用判定
                        book_stats["issues"].append(f"助手目标书解析失败：{exc}")

                if reuse_novel_id is not None:
                    # 同一备份重试（首次可能部分失败）：不新建重复作品，只在原目标
                    # 书上补缺失助手项；已绑定项由 binding 幂等跳过。
                    try:
                        async with db.begin_nested():
                            await restore_book_assistant(
                                db,
                                backup_origin_id=package_origin,
                                user_id=user_id,
                                novel_id=reuse_novel_id,
                                source_novel_id=source_novel_id,
                                section=section,
                                stats=book_stats,
                            )
                        await db.commit()
                        novel_ids.append(reuse_novel_id)
                        merge_assistant_stats(assistant_stats, book_stats)
                        results.append({
                            "book_id": book_dir, "status": "ok",
                            "novel_id": reuse_novel_id, "warnings": [],
                            "assistant": book_stats, "reused": True,
                        })
                    except Exception:
                        results.append({"book_id": book_dir, "status": "failed"})
                    continue

                try:
                    async with db.begin_nested():
                        book_warnings: list[str] = []
                        novel_id = await _import_single_book(
                            db, zf, book_dir, user_id, warnings=book_warnings
                        )
                        # 助手私有数据只来自 v10 完整备份的资产包；单书交付包永不恢复。
                        if section is not None and source_novel_id:
                            try:
                                from assistant.agent_backup_binding_service import (
                                    KIND_NOVEL,
                                    register_binding,
                                )

                                async with db.begin_nested():
                                    await register_binding(
                                        db,
                                        backup_origin_id=package_origin,
                                        kind=KIND_NOVEL,
                                        source_id=source_novel_id,
                                        target_id=novel_id,
                                        user_id=user_id,
                                        novel_id=novel_id,
                                    )
                            except Exception as exc:  # noqa: BLE001
                                book_warnings.append(
                                    f"助手目标书映射未建立（不影响作品恢复）：{exc}"
                                )
                            try:
                                async with db.begin_nested():
                                    await restore_book_assistant(
                                        db,
                                        backup_origin_id=package_origin,
                                        user_id=user_id,
                                        novel_id=novel_id,
                                        source_novel_id=source_novel_id,
                                        section=section,
                                        stats=book_stats,
                                    )
                            except Exception as exc:  # noqa: BLE001
                                book_stats["issues"].append(
                                    f"助手数据恢复异常（不影响作品恢复）：{exc}"
                                )
                    await db.commit()
                    novel_ids.append(novel_id)
                    merge_assistant_stats(assistant_stats, book_stats)
                    results.append({
                        "book_id": book_dir, "status": "ok", "novel_id": novel_id,
                        "warnings": book_warnings, "assistant": book_stats,
                    })
                except Exception:
                    results.append({"book_id": book_dir, "status": "failed"})
        elif kind == "single":
            pn = "project.yaml" if "project.yaml" in set(zf.namelist()) else "project.json"
            try:
                async with db.begin_nested():
                    book_warnings = []
                    novel_id = await _import_single_book(
                        db, zf, "", user_id, warnings=book_warnings
                    )
                await db.commit()
                novel_ids.append(novel_id)
                results.append({
                    "book_id": pn, "status": "ok", "novel_id": novel_id,
                    "warnings": book_warnings,
                })
            except Exception:
                results.append({"book_id": pn, "status": "failed"})

    # 账号级（无会话）终态确认交互在书恢复之后重绑/恢复（config 包在书之前已解析）。
    if config_included and config_assistant is not None and assistant_origin:
        try:
            await restore_account_interactions(
                db,
                backup_origin_id=assistant_origin,
                user_id=user_id,
                interactions=config_assistant.get("interactions") or [],
                stats=assistant_stats,
            )
            await db.flush()
        except Exception as exc:  # noqa: BLE001
            assistant_stats["issues"].append(f"账号级助手交互恢复异常：{exc}")

    reattach = (
        await _reattach_configs(db, user_id, novel_ids)
        if novel_ids
        else {"mode": "none", "attached": 0}
    )
    # 收尾提交：配置恢复（含 config-only 包）与挂回在此确定落库
    await db.commit()
    # 旧备份可能带回官方基线派生知识：恢复后强制重扫（版权合规），只清官方来源，
    # 用户拆书/原创不受影响。失败只留痕，不破坏已完成的恢复结果。
    try:
        from kb.revocation import apply_revocations, hooks_enabled

        if hooks_enabled():
            rv = await apply_revocations(db=db, force=True)
            if rv.get("status") == "revoked":
                logger.info("event=kb_revocation_after_restore %s", rv)
    except Exception as e:  # noqa: BLE001 — 清理失败不破坏恢复结果
        logger.warning("event=kb_revocation_after_restore_failed error=%s", e)
    # v0.47.5：旧备份可能带回三本书的用户拆书「世界/角色」，恢复后强制重扫。
    try:
        from kb.revocation import hooks_enabled
        from kb.world_char_purge import apply_world_char_purge

        if hooks_enabled():
            wc = await apply_world_char_purge(db=db, force=True)
            if wc.get("status") == "purged":
                logger.info("event=kb_world_char_after_restore %s", wc)
    except Exception as e:  # noqa: BLE001 — 清理失败不破坏恢复结果
        logger.warning("event=kb_world_char_after_restore_failed error=%s", e)
    # 逐书容错提示（伏笔章引用解析失败等）并进总 warnings——「置 NULL＋warning
    # 计数、不丢行」的契约要能在恢复摘要里看到
    book_level = [w for r in results for w in r.get("warnings", [])]
    assistant_report = build_assistant_report(
        assistant_present=backup_assistant_present,
        local_assistant_present=local_assistant_present,
        stats=assistant_stats,
        writer_profile_action=writer_profile_action,
        backup_profile_present=backup_profile_present,
        config_included=config_included,
    )
    return {
        "results": results,
        "warnings": info.get("warnings", []) + book_level,
        "reattach": reattach,
        "assistant": assistant_report,
        "assistant_present": assistant_report["assistant_present"],
        "local_assistant_present": assistant_report["local_assistant_present"],
        "assistant_summary": assistant_report["summary"],
        "assistant_imported": assistant_report["imported"],
        "assistant_skipped": assistant_report["skipped"],
        "assistant_failed": assistant_report["failed"],
        "writer_profile_result": assistant_report["writer_profile_result"],
        "writer_profile_action": assistant_report["writer_profile_result"],
    }


async def _import_characters(
    db, zf, names: list[str], book_dir: str, novel
) -> list[tuple[str, str]]:
    """返回 origin 重绑待办 [(relation_id, origin_ref)]——章循环落库后重绑。"""
    """角色段恢复：v2 直读 + v1 映射；主角收敛（>1 时保 seq 最小）。"""
    from characters.legacy_map import map_legacy_character
    from models.character import Character, CharacterRelation

    seq = 0
    origin_pending: list[tuple[str, str]] = []


    # v2：characters/characters.yaml（数组，含 id/seq/legacy/relations 内嵌 owner/other id）
    v2_name = f"{book_dir}characters/characters.yaml"
    v2_rel_name = f"{book_dir}characters/relations.yaml"
    if v2_name in set(names):
        cards = yaml.safe_load(zf.read(v2_name)) or []
        # id 冲突策略：包内 id 与本库已有角色撞车（同一包导回同一库/两机互导）→
        # 重新生成 id 保内容；包内引用（relations / chapter_characters）经映射跟随
        all_existing = set(
            await db.scalars(select(Character.id))
        )
        id_remap: dict[str, str] = {}
        for raw in cards:
            old_id = raw.get("id")
            if old_id and old_id in all_existing and old_id not in id_remap:
                id_remap[old_id] = str(uuid.uuid4())
        for raw in cards:
            seq += 1
            original_id = str(raw.get("id") or "")
            raw_id = raw.get("id")
            if raw_id and raw_id in id_remap:
                raw_id = id_remap[raw_id]
            ch = Character(
                id=raw_id or str(uuid.uuid4()),
                novel_id=novel.id,
                seq=raw.get("seq") or seq,
                name=str(raw.get("name") or f"\u0000{uuid.uuid4().hex[:12]}"),
                aliases=json.dumps(raw.get("aliases") or [], ensure_ascii=False),
                role=raw.get("role") or "配角",
                persona=raw.get("persona") or "",
                dossier=json.dumps(raw.get("dossier") or {}, ensure_ascii=False),
                cog=json.dumps(raw.get("cog") or {}, ensure_ascii=False),
                legacy=json.dumps(raw.get("legacy") or {}, ensure_ascii=False),
            )
            db.add(ch)
            if original_id:
                id_remap[original_id] = ch.id
        rels = yaml.safe_load(zf.read(v2_rel_name)) if v2_rel_name in set(names) else []
        from models.character import CharacterRelation as _CR
        all_existing_rels = set(
            await db.scalars(select(_CR.id))
        )
        for raw in rels or []:
            rel_id = raw.get("id")
            if rel_id and rel_id in all_existing_rels:
                rel_id = str(uuid.uuid4())
            if rel_id:
                all_existing_rels.add(rel_id)
            rel_row_id = rel_id or str(uuid.uuid4())
            db.add(CharacterRelation(
                id=rel_row_id,
                novel_id=novel.id,
                owner_id=id_remap.get(raw["owner_id"], raw["owner_id"]),
                other_id=id_remap.get(raw["other_id"], raw["other_id"]),
                rel_type=raw.get("rel_type") or "",
                stance=raw.get("stance") or "", note=raw.get("note") or "",
                ch_ref=raw.get("ch_ref") or "",
            ))
            # archive-reconcile：来源章（包内存 ref 形态）——章循环后重绑 id
            origin_ref = str(raw.get("origin_chapter") or "").strip()
            if origin_ref:
                origin_pending.append((rel_row_id, origin_ref))
        await db.flush()
        # 同步计数器（不倒退、不复用）
        if cards:
            novel.character_seq_high = max(novel.character_seq_high, max(
                int(c.get("seq") or 0) for c in cards))
        return origin_pending, id_remap

    # v1：settings/character-setting/*.yaml → 映射进新形状
    v1_names = sorted(
        n for n in names
        if n.startswith(f"{book_dir}settings/character-setting/") and n.endswith(".yaml")
    )
    prot_seen = False
    for name in v1_names:
        raw = yaml.safe_load(zf.read(name))
        if not raw:
            continue
        mapped = map_legacy_character(raw)
        seq += 1
        role = mapped["role"]
        if role == "主角":
            if prot_seen:
                role = "配角"  # 主角收敛：保第一个
            prot_seen = True
        ch = Character(
            novel_id=novel.id, seq=seq, name=mapped["name"] or f"\u0000{uuid.uuid4().hex[:12]}",
            aliases=json.dumps(mapped["aliases"], ensure_ascii=False),
            role=role, persona=mapped["persona"],
            dossier=json.dumps(mapped["dossier"], ensure_ascii=False),
            cog=json.dumps(mapped["cog"], ensure_ascii=False),
            legacy=json.dumps(mapped["legacy"], ensure_ascii=False),
        )
        db.add(ch)
    if v1_names:
        await db.flush()
        novel.character_seq_high = max(novel.character_seq_high, seq)

    return origin_pending, {}

async def _resolve_character_ids(db, novel_id: str) -> dict[str, str]:
    """本书的名字/别名 → 角色 id（导入路径的 id 绑定用）。"""
    from models.character import Character

    cards = (
        await db.scalars(select(Character).where(Character.novel_id == novel_id))
    ).all()
    out: dict[str, str] = {}
    for c in cards:
        if c.name:
            out.setdefault(c.name, c.id)
        try:
            for alias in json.loads(c.aliases or "[]"):
                out.setdefault(alias, c.id)
        except (TypeError, ValueError):
            continue
    return out


# ── 伏笔段（foreshadow-settings-v2 tasks 3.1/3.2）────────────────────────────

# v1 自由文本章引用 → 规范 ref 的容错形态："vol-1-ch-2" / "1-2"（含全半角连接符）
_CANON_REF_RE = re.compile(r"^vol-(\d+)-ch-(\d+)$", re.IGNORECASE)
_SHORT_REF_RE = re.compile(r"^(\d+)\s*[-–—－]\s*(\d+)$")


def _normalize_free_chapter_ref(value) -> str:
    """v1 `introduced_in` 自由文本 → vol-N-ch-M 规范 ref；解析不了返回空串。

    读窗只归一数字形态（"1-1"/"vol-1-ch-1" 等）；叙述性文本（垃圾文本）返回
    ""，由调用方置 NULL＋warning，不丢行。
    """
    if value is None:
        return ""
    text = str(value).strip()
    if not text:
        return ""
    m = _CANON_REF_RE.match(text)
    if m:
        return f"vol-{int(m.group(1))}-ch-{int(m.group(2))}"
    m = _SHORT_REF_RE.match(text)
    if m:
        return f"vol-{int(m.group(1))}-ch-{int(m.group(2))}"
    return ""


def _hooks_v1_to_entries(data: dict) -> list[dict]:
    """v1 读窗（tasks 3.2）：KV 三数组 {active,resolved,abandoned} → v3 条目列表。

    逐条细则（spec + tasks，全部有测试钉住）：
    - 数组名 → status（条目内 status 只有 "mentioned" 特判：迁为 active＋
      mentioned 走 introduced_in 同一绑定——spec「mentioned_in_chapter_id=引入章」）；
    - introduced_in 自由文本经 _normalize_free_chapter_ref 归一 → introduced/mentioned
      章 ref，包内解析失败由 _import_hooks 置 NULL＋warning；
    - priority 混形（int/"1"/"high"）走 hooks_model.normalize_priority，非法置默认 2；
    - type 未知 slug 置默认 mystery（novel_hooks.type 列 nullable=False 且有默认值，
      「置空」不可落库——spec 两选项按 hooks_model 现状取后者）；
    - v1 无 seq/planned/resolved/payoff_note：seq 留空由导入顺序取号器补，其余置空。
    """
    from settings.hooks_model import HOOK_TYPE_KEYS, normalize_priority

    entries: list[dict] = []
    for array_name, status in (
        ("active", "active"),
        ("resolved", "resolved"),
        ("abandoned", "abandoned"),
    ):
        for raw in data.get(array_name) or []:
            if not isinstance(raw, dict):
                continue  # 数组里的非对象条目是格式噪声，不落行
            raw_introduced = str(raw.get("introduced_in") or "").strip()
            introduced_ref = _normalize_free_chapter_ref(raw_introduced)
            entry_status = status
            mentioned_ref = ""
            if str(raw.get("status") or "").strip().lower() == "mentioned":
                entry_status = "active"
                mentioned_ref = introduced_ref
            try:
                priority = normalize_priority(raw.get("priority"))
            except ValueError:
                priority = 2
            hook_type = str(raw.get("hook_type") or raw.get("type") or "").strip()
            if hook_type not in HOOK_TYPE_KEYS:
                hook_type = "mystery"
            entries.append({
                "seq": raw.get("seq"),
                "description": str(raw.get("description") or ""),
                "type": hook_type,
                "priority": priority,
                "status": entry_status,
                "introduced_chapter_ref": introduced_ref,
                "planned_chapter_ref": "",
                "resolved_chapter_ref": "",
                "mentioned_chapter_ref": mentioned_ref,
                "payoff_note": "",
                # 内部键：有 introduced_in 原文但归一不出 ref → 导入时记 warning
                "_unparsed_ref": raw_introduced if raw_introduced and not introduced_ref else "",
            })
    return entries


# c-og-slim-v2：已退役的章纲键（导入时按忽略处理，不落库、不报错）。
# 计数只为在导入报告里给出可核对的「忽略 N 处」——与 v4 卷纲段「静默忽略」的差别
# 是本批删除面更宽，作者需要知道包里的内容没有被带走。
_RETIRED_CHAPTER_TOP = frozenset({"segments", "scene_cards", "chapter_acts", "knowledge_states", "downtime_functions", "key_choices"})
_RETIRED_OUTLINE = frozenset(
    {"key_points", "location", "time", "narrative_pov", "perspective_guidance"}
)
_RETIRED_EMOTIONAL = frozenset(
    {"mood_progression", "emotional_hook", "intensity_peak", "intensity_level"}
)


def _count_retired_chapter_fields(ch_data: dict) -> int:
    """数出该章载荷里落在已退役键上的处数（含嵌套的 reader_expectation / partial_advance）。"""
    if not isinstance(ch_data, dict):
        return 0
    n = len(_RETIRED_CHAPTER_TOP.intersection(ch_data))
    outline = ch_data.get("outline")
    if isinstance(outline, dict):
        n += len(_RETIRED_OUTLINE.intersection(outline))
    memo = ch_data.get("memo")
    if isinstance(memo, dict):
        rexp = memo.get("reader_expectation")
        if isinstance(rexp, dict):
            n += len(rexp)
        pp = memo.get("payoff_plan")
        if isinstance(pp, dict) and pp.get("partial_advance"):
            n += 1
        for k in ("downtime_functions", "key_choices"):
            if memo.get(k):
                n += 1
    emotional = ch_data.get("emotional_design")
    if isinstance(emotional, dict):
        n += len(_RETIRED_EMOTIONAL.intersection(emotional))
    return n


def _hook_row_fields(raw: dict, warnings: list[str], index: int, ref_to_id: dict) -> dict:
    """v3 条目 → NovelHook 列 dict（白名单外键一律忽略，混形兜底不丢行）。"""
    from settings.hooks_model import (
        DESCRIPTION_MAX,
        HOOK_STATUSES,
        HOOK_TYPE_KEYS,
        PAYOFF_NOTE_MAX,
        normalize_priority,
    )

    try:
        priority = normalize_priority(raw.get("priority"))
    except ValueError:
        priority = 2
        warnings.append(f"伏笔第 {index} 条 priority 非法，已置默认「中」")
    status = str(raw.get("status") or "").strip()
    if status not in HOOK_STATUSES:
        status = "active"
        warnings.append(f"伏笔第 {index} 条 status 非法，已置默认 active")
    hook_type = str(raw.get("type") or "").strip()
    if hook_type not in HOOK_TYPE_KEYS:
        hook_type = "mystery"

    def _bind(column: str) -> str | None:
        ref = str(raw.get(column) or "").strip()
        if not ref:
            return None
        chapter_id = ref_to_id.get(ref)
        if chapter_id is None:
            # 解析失败：置 NULL＋warning，行不丢（backup-restore spec 硬契约）
            warnings.append(f"伏笔第 {index} 条的章节引用 {ref} 无法解析，已置空")
            return None
        return chapter_id

    def _volume_no(value: object) -> int | None:
        """计划收束卷：正整数或空；非法值降级为空并记 warning（不丢行）。"""
        if value is None or value == "":
            return None
        try:
            no = int(value)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            warnings.append(f"伏笔第 {index} 条的计划收束卷非法，已置空")
            return None
        if no <= 0:
            warnings.append(f"伏笔第 {index} 条的计划收束卷非法，已置空")
            return None
        return no

    return {
        "description": str(raw.get("description") or "").strip()[:DESCRIPTION_MAX],
        "type": hook_type,
        "priority": priority,
        "status": status,
        # 计划收束卷（c-db-version-hardening）：键缺失（旧包）按空，加键兼容不升版
        "planned_volume_no": _volume_no(raw.get("planned_volume_no")),
        "introduced_chapter_id": _bind("introduced_chapter_ref"),
        "planned_chapter_id": _bind("planned_chapter_ref"),
        "resolved_chapter_id": _bind("resolved_chapter_ref"),
        "mentioned_chapter_id": _bind("mentioned_chapter_ref"),
        "payoff_note": str(raw.get("payoff_note") or "").strip()[:PAYOFF_NOTE_MAX],
    }


async def _import_hooks(
    db, zf: zipfile.ZipFile, names: set[str], book_dir: str, novel, warnings: list[str]
) -> None:
    """伏笔段恢复：v3 直读（hooks/hooks.yaml）＋ v1 读窗（settings/hooks.yaml 三数组）。

    顺序约束（backup-restore spec，落库顺序显式注释）：本函数必须在「章循环落库
    之后」调用——ref→id 重绑按本书已落库的 chapters(ref) 解析。它与既有的
    「characters 先于 chapters（出场引用绑定 id）」顺序约束并列：角色喂章的
    子表，伏笔在章循环收尾重绑，两段都不倒序。
    """
    from models.chapter import Chapter
    from models.hook import NovelHook

    v3_name = f"{book_dir}hooks/hooks.yaml"
    v1_name = f"{book_dir}settings/hooks.yaml"
    if v3_name in names:
        data = yaml.safe_load(zf.read(v3_name)) or {}
        entries = data.get("hooks") if isinstance(data, dict) else data
        entries = list(entries or [])
    elif v1_name in names:
        # v1 读窗：settings/hooks.yaml 不会进 project_settings——settings 循环里
        # route_relative_path 对 hooks 已无路由（返回 None 被跳过），旧 KV 键零残留
        data = yaml.safe_load(zf.read(v1_name))
        entries = _hooks_v1_to_entries(data if isinstance(data, dict) else {})
    else:
        return
    if not entries:
        return

    # ref → id 表：此刻本书 chapters 已全部落库（顺序约束见 docstring）
    ref_to_id = {
        ref: cid
        for cid, ref in (
            await db.execute(
                select(Chapter.id, Chapter.ref).where(Chapter.project_id == novel.id)
            )
        ).all()
    }

    # 包内 id 撞车重排沿角色先例：包 id 与本库已有伏笔撞车（同包导回同一库/
    # 两机互导）→ 重新生成 id 保内容（v3 导出不写 id，此分支只兜底容错）
    all_existing = set(await db.scalars(select(NovelHook.id)))
    id_remap: dict[str, str] = {}
    for raw in entries:
        if isinstance(raw, dict):
            old_id = raw.get("id")
            if old_id and old_id in all_existing and old_id not in id_remap:
                id_remap[old_id] = str(uuid.uuid4())

    seen_seqs: set[int] = set()
    for index, raw in enumerate(entries, start=1):
        if not isinstance(raw, dict):
            warnings.append(f"伏笔第 {index} 条不是对象，已跳过")
            continue
        if raw.get("_unparsed_ref"):
            # v1 读窗：introduced_in 有原文但归一不出 ref → 置 NULL＋warning，不丢行
            warnings.append(
                f"伏笔第 {index} 条的引入章「{raw['_unparsed_ref']}」无法解析为章节引用，已置空"
            )
        raw_id = raw.get("id")
        if raw_id and raw_id in id_remap:
            raw_id = id_remap[raw_id]
        # seq：包值优先；缺失/非法/包内重复（v1 读窗常态）→ 按导入顺序同事务取号
        try:
            seq = int(raw.get("seq") or 0)
        except (TypeError, ValueError):
            seq = 0
        if seq <= 0 or seq in seen_seqs:
            seq = novel.hook_seq_high + 1
        novel.hook_seq_high = max(novel.hook_seq_high, seq)
        seen_seqs.add(seq)

        fields = _hook_row_fields(raw, warnings, index, ref_to_id)
        db.add(NovelHook(
            id=raw_id or str(uuid.uuid4()),
            novel_id=novel.id,
            seq=seq,
            **fields,
        ))
    await db.flush()


async def _import_kb_book(
    db, zf: zipfile.ZipFile, names: set[str], book_dir: str, novel,
    user_id: str, warnings: list[str],
) -> None:
    """v9 知识库书内段：kb/kb-book.yaml → 书内 3 表（novel_id 重映射；缺段跳过）。"""
    kb_name = f"{book_dir}kb/kb-book.yaml"
    if kb_name not in names:
        return
    from datetime import datetime as _dtc

    from models.kb import (
        KbBookBinding,
        KbBookEntry,
        KbBookEntryTag,
        KbMatchItem,
        KbMatchRun,
        KbPref,
    )

    try:
        doc = yaml.safe_load(zf.read(kb_name)) or {}
    except (yaml.YAMLError, UnicodeDecodeError) as e:
        warnings.append(f"知识库段解析失败，已跳过：{e}")
        return

    def _cols(model, row: dict, **fixed):
        cols = {}
        for c in model.__table__.columns:
            if c.name in fixed:
                cols[c.name] = fixed[c.name]
                continue
            if c.name not in row:
                continue
            v = row[c.name]
            if isinstance(v, str) and c.type.python_type is not str:
                try:
                    v = _dtc.fromisoformat(v) if v else None
                except ValueError:
                    v = None
            cols[c.name] = v
        return cols

    created_b = created_r = created_i = created_e = 0
    run_id_map: dict[str, str] = {}
    # 副本 id 重映射（c-kb-book-scope）：单书恢复总是新建 Novel（同名自动「（备份）」），
    # 原书还在时保留原 id 会撞主键/被去重跳过——恢复照 characters 先例重生成 id，
    # 且必须在插库前建好映射（tags/prefs/run items 都跟着换）。
    entry_id_map: dict[str, str] = {}
    for row in doc.get("bindings") or []:
        if not isinstance(row, dict) or not row.get("library_id"):
            continue
        # 绑定行 id 是自增整数、无外部引用：不沿用（原书还在时会撞主键）
        db.add(KbBookBinding(**_cols(
            KbBookBinding,
            {k: v for k, v in row.items() if k != "id"},
            novel_id=novel.id,
        )))
        created_b += 1
    for row in doc.get("book_entries") or []:
        if not isinstance(row, dict) or not row.get("id"):
            continue
        old_id = str(row["id"])
        new_id = str(uuid.uuid4())
        entry_id_map[old_id] = new_id
        db.add(KbBookEntry(**_cols(KbBookEntry, row, novel_id=novel.id, id=new_id)))
        created_e += 1
    # 书级标签（选择器候选域）：entry_id 随副本换新；id 交自增
    for row in doc.get("book_entry_tags") or []:
        if not isinstance(row, dict) or not row.get("entry_id"):
            continue
        eid = entry_id_map.get(str(row["entry_id"]))
        if not eid:
            continue  # 旧包标签指向账号条目/不存在的副本——书域无对应行
        db.add(KbBookEntryTag(**_cols(
            KbBookEntryTag,
            {k: v for k, v in row.items() if k != "id"},
            novel_id=novel.id,
            entry_id=eid,
        )))
    # 副本反馈权重（有用率）：entry_id 同上换新；旧包无本段＝保持默认 1.0
    for row in doc.get("book_prefs") or []:
        if not isinstance(row, dict) or not row.get("entry_id"):
            continue
        eid = entry_id_map.get(str(row["entry_id"]))
        if not eid:
            continue
        db.add(KbPref(**_cols(
            KbPref,
            {k: v for k, v in row.items() if k != "id"},
            user_id=user_id,
            entry_id=eid,
        )))
    # 运行/清单 id 也全部重生成（原书还在时同 id 落库会撞主键）；
    # 清单的 entry_id 只换副本 id，账号级 legacy id 原样保留（双域回退路径）
    for row in doc.get("match_runs") or []:
        if not isinstance(row, dict):
            continue
        old_id = str(row.get("id") or "")
        new_id = str(uuid.uuid4())
        db.add(KbMatchRun(**_cols(KbMatchRun, row, novel_id=novel.id, id=new_id)))
        if old_id:
            run_id_map[old_id] = new_id
        created_r += 1
    await db.flush()
    for row in doc.get("match_items") or []:
        if not isinstance(row, dict):
            continue
        rid = run_id_map.get(str(row.get("run_id") or ""))
        if not rid:
            continue
        old_eid = str(row.get("entry_id") or "")
        db.add(KbMatchItem(**_cols(
            KbMatchItem,
            {k: v for k, v in row.items() if k != "id"},
            run_id=rid,
            entry_id=entry_id_map.get(old_eid, old_eid),
        )))
        created_i += 1
    await db.flush()
    if created_b or created_r or created_i or created_e:
        warnings.append(
            f"知识库书内段：绑定 {created_b}、知识副本 {created_e}、"
            f"选择运行 {created_r}、清单 {created_i}"
        )


async def _import_images(
    db, zf: zipfile.ZipFile, names: set[str], book_dir: str, novel,
    user_id: str, id_remap: dict[str, str], warnings: list[str],
) -> None:
    """v7 图像段：manifest + full/thumb BLOB → current 资产与书/角色设置。"""
    import hashlib

    from image_assets.prompt_builder import STYLE_KEYS
    from models.character import Character
    from models.image_asset import (
        BookImageSettings,
        CharacterImageSettings,
        ImageAsset,
        ImageAssetBlob,
        ImageConfig,
    )

    manifest_name = f"{book_dir}images/manifest.yaml"
    if manifest_name not in names:
        return
    try:
        manifest = yaml.safe_load(zf.read(manifest_name)) or {}
    except (yaml.YAMLError, UnicodeDecodeError) as e:
        warnings.append(f"图像 manifest 解析失败，已跳过：{e}")
        return
    if not isinstance(manifest, dict):
        warnings.append("图像 manifest 形状非法，已跳过")
        return

    book = manifest.get("book") if isinstance(manifest.get("book"), dict) else {}
    config_id = None
    config_name = str(book.get("image_config_name") or "").strip()
    if config_name:
        cfg = (await db.execute(select(ImageConfig).where(
            ImageConfig.user_id == user_id,
            ImageConfig.name == config_name,
            ImageConfig.status == "active",
        ))).scalar_one_or_none()
        if cfg:
            config_id = cfg.id
        else:
            warnings.append(f"图像配置「{config_name}」不存在，书绑定已置空")
    style_key = str(book.get("style_key") or "ink")
    if style_key not in STYLE_KEYS:
        warnings.append(f"未知画风「{style_key}」，已回落 ink")
        style_key = "ink"
    db.add(BookImageSettings(
        novel_id=novel.id,
        style_key=style_key,
        cover_prompt=str(book.get("cover_prompt") or ""),
        image_config_id=config_id,
        image_model=str(book.get("image_model") or ""),
    ))

    for row in manifest.get("characters") or []:
        if not isinstance(row, dict):
            continue
        old_id = str(row.get("character_id") or "")
        new_id = id_remap.get(old_id, old_id)
        if not new_id or await db.get(Character, new_id) is None:
            warnings.append(f"角色图像设置找不到角色 {old_id}，已跳过")
            continue
        db.add(CharacterImageSettings(
            character_id=new_id,
            avatar_prompt=str(row.get("avatar_prompt") or ""),
        ))

    existing_asset_ids = set(await db.scalars(select(ImageAsset.id)))
    seen_targets: set[tuple[str, str]] = set()
    for raw in manifest.get("assets") or []:
        if not isinstance(raw, dict):
            continue
        kind = str(raw.get("kind") or "")
        if kind not in {"cover", "avatar"}:
            warnings.append(f"未知图像类型 {kind!r}，已跳过")
            continue
        old_asset_id = str(raw.get("asset_id") or "")
        if not old_asset_id:
            warnings.append("图像 manifest 缺 asset_id，已跳过")
            continue
        old_char_id = str(raw.get("character_id") or "")
        new_char_id = id_remap.get(old_char_id, old_char_id) if old_char_id else None
        if kind == "avatar":
            if not new_char_id or await db.get(Character, new_char_id) is None:
                warnings.append(f"头像找不到角色 {old_char_id}，已跳过")
                continue
        elif new_char_id:
            new_char_id = None
        target = (kind, new_char_id or novel.id)
        if target in seen_targets:
            warnings.append(f"{kind} 出现多张 current，已保留第一张")
            continue
        seen_targets.add(target)
        full_name = f"{book_dir}images/{old_asset_id}-full.webp"
        thumb_name = f"{book_dir}images/{old_asset_id}-thumb.webp"
        if full_name not in names or thumb_name not in names:
            warnings.append(f"图像 {old_asset_id} 缺 full/thumb，已跳过")
            continue
        full = zf.read(full_name)
        thumb = zf.read(thumb_name)
        sha = hashlib.sha256(full).hexdigest()
        if raw.get("sha256") and raw["sha256"] != sha:
            warnings.append(f"图像 {old_asset_id} 哈希不符，已跳过")
            continue
        new_asset_id = old_asset_id if old_asset_id not in existing_asset_ids else str(uuid.uuid4())
        existing_asset_ids.add(new_asset_id)
        db.add(ImageAsset(
            id=new_asset_id, user_id=user_id, novel_id=novel.id,
            character_id=new_char_id, kind=kind, status="current",
            version=int(raw.get("version") or 1), sha256=sha,
            mime=str(raw.get("mime") or "image/webp"),
            width=int(raw.get("width") or 0), height=int(raw.get("height") or 0),
            bytes=len(full), source=str(raw.get("source") or "upload"),
            provider=raw.get("provider"), model=raw.get("model"),
            style_key=raw.get("style_key"),
            prompt_hash=raw.get("prompt_hash"), prompt_text=raw.get("prompt_text"),
            negative_prompt=raw.get("negative_prompt"),
            prompt_template_version=_int_or_none(raw.get("prompt_template_version")),
            seed=_int_or_none(raw.get("seed")),
            adopted_at=_parse_dt(raw.get("adopted_at")),
        ))
        db.add(ImageAssetBlob(asset_id=new_asset_id, variant="full", data=full))
        db.add(ImageAssetBlob(asset_id=new_asset_id, variant="thumb", data=thumb))
    await db.flush()


def _int_or_none(value):
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


async def _import_single_book(
    db, zf: zipfile.ZipFile, book_dir: str, user_id: str, warnings: list[str] | None = None
) -> str:
    """从 zip 内目录恢复一本书的全部资产。

    warnings：可选收集列表——章 ref 解析失败等「容错不丢行」的提示逐条追加，
    由 persist_package 并进恢复摘要（不传则静默容错，直调方兼容旧签名）。
    """
    from chapters.store import (
        _disassemble_scalars,
        _replace_children,
    )
    from filesystem.paths import THREADS_PATH, route_relative_path
    from models.archive import Archive, ChapterPrompt
    from models.chapter import Chapter, ChapterVersion
    from models.character import CharacterRelation
    from models.project import Novel
    from models.project_setting import ProjectSetting
    from models.volume import Volume

    names = set(zf.namelist())
    pn = "project.yaml" if f"{book_dir}project.yaml" in names else "project.json"
    proj_data = yaml.safe_load(zf.read(f"{book_dir}{pn}"))

    slug = proj_data.get("slug", f"imp-{uuid.uuid4().hex[:6]}")
    # 同名书恢复为《书名（备份）》递增命名；slug 冲突同样递增（user+slug 唯一约束）
    base_name = proj_data.get("name", "导入书")
    name = await _unique_book_name(db, user_id, base_name)
    n = 0
    while await _slug_taken(db, user_id, slug):
        n += 1
        slug = f"{slug}-backup{n}"
    root_path = book_root(slug)

    novel = Novel(
        user_id=user_id, name=name,
        slug=slug, root_path=root_path,
        # 备份是恢复而非“新导入”：保留来源与导入身份，否则回填/完本会把作者书当旧导入书。
        source=proj_data.get("source") or "import",
        import_kind=proj_data.get("import_kind") or "authored",
        current_phase=proj_data.get("current_phase", "write"),
        ai_model=proj_data.get("ai_model", ""),
        created_at=_parse_dt(proj_data.get("created_at")),
    )
    db.add(novel)
    await db.flush()

    # 角色段恢复（character-settings-v2）：必须在 chapters 之前落库（出场引用绑定 id）。
    # v2 布局 = characters/*.yaml（直读）；v1 布局 = settings/character-setting/*.yaml（映射）。
    # 设定循环不碰角色文件（route_relative_path 对 character: 前缀会返回 KV 键——
    # 真表上线后那是无人读的死数据；防御性 continue 在下方 settings 分支里）。
    origin_pending, id_remap = await _import_characters(db, zf, names, book_dir, novel)
    await _import_images(
        db, zf, names, book_dir, novel, user_id, id_remap,
        warnings if warnings is not None else [],
    )
    await _import_kb_book(
        db, zf, names, book_dir, novel,
        user_id, warnings,
    )

    # story.yaml / threads.yaml 恢复（与导出侧 dump_book_into 对称；
    # 往返测试发现缺口：此前这两个文件只导出不导入，恢复后简介/线索静默丢失）
    for rel, key in (("story.yaml", "story"), (THREADS_PATH, "threads")):
        arc_name = f"{book_dir}{rel}"
        if arc_name not in set(names):
            continue
        data = yaml.safe_load(zf.read(arc_name))
        if data:
            db.add(ProjectSetting(
                root_path=root_path, key=key,
                content=json.dumps(data, ensure_ascii=False),
            ))

    # 设定恢复
    for name in sorted(names):
        if not name.startswith(f"{book_dir}settings/") or not name.endswith((".yaml", ".yml")):
            continue
        # v1 角色文件已由 _import_characters 处理；这里跳过防写回 character: KV
        if name.startswith(f"{book_dir}settings/character-setting/"):
            continue
        rel = name[len(book_dir):]
        data = yaml.safe_load(zf.read(name))
        if not data:
            continue
        key = route_relative_path(rel)
        if key is None:
            continue  # 未知/未路由的 settings 文件不入 KV（否则 NOT NULL 炸整书）
        db.add(ProjectSetting(
            root_path=root_path, key=key,
            content=json.dumps(data, ensure_ascii=False),
        ))

    # 卷 + 卷纲行集（v4 键集）。v0-v3 包的旧卷纲键（direction_method/stages/
    # conflict_ladders/chapter_plans/character_voices 等）不承载、静默忽略——
    # N-1 读窗对本版豁免（backup-restore 契约 v4；ADJUSTMENTS 登记，无用户口径）
    for name in sorted(names):
        if not name.startswith(f"{book_dir}volumes/") or not name.endswith(".yaml"):
            continue
        vol_data = yaml.safe_load(zf.read(name))
        # c-volume-antagonist（FR-12）：template_name/goal/plants/reveals 与 cast 行集
        # 停读停写——导入不再搬运（旧包里这些键静默忽略；旧包 goal 已由导出侧的 ending
        # 派生值承载，见 backup/export.py 走 get_volume）。导入后卷角色由章纲聚合自动长出来。
        vol = Volume(
            project_id=novel.id, volume_no=vol_data.get("volume", 1),
            title=vol_data.get("title", ""), summary=vol_data.get("summary", ""),
            core_conflict=vol_data.get("core_conflict"),
            ending=vol_data.get("ending"),
            antagonist_type=vol_data.get("antagonist_type"),
            antagonist_line=vol_data.get("antagonist_line"),
            chapter_target=vol_data.get("chapter_target"),
        )
        db.add(vol)
        await db.flush()


    # 章 + 正文 + 子表 + 版本 + 提示词
    retired_field_hits = 0
    for name in sorted(names):
        if not name.startswith(f"{book_dir}chapters/") or not name.endswith(".yaml"):
            continue
        ch_data = yaml.safe_load(zf.read(name))
        retired_field_hits += _count_retired_chapter_fields(ch_data)
        ref = Path(name).stem
        ch_id = str(uuid.uuid4())

        vol_no = ch_data.get("volume", 1)
        vol = (
            await db.scalars(
                select(Volume).where(Volume.project_id == novel.id, Volume.volume_no == vol_no)
            )
        ).first()
        vol_id = vol.id if vol else None

        prose = ch_data.get("prose") or ""
        status = ch_data.get("status", "writing")
        ch = Chapter(
            id=ch_id, project_id=novel.id, volume_id=vol_id,
            ref=ref, title=ch_data.get("title", ""), chapter_no=ref.count("ch-") and int(ref.rsplit("ch-", 1)[-1].split("-")[0].split(".")[0] or 1),
            status=status, word_count=len(prose), has_prose=bool(prose.strip()),
            origin=ch_data.get("origin") or "authored",
            imported_at=_parse_dt(ch_data.get("imported_at")),
            ghost_of=ch_data.get("ghost_of"),
        )

        # 子表恢复（复用 save_chapter 的拆装逻辑）：在 add/flush 前的 pending 对象上
        # 整体替换子表（_replace_children 含 prose 的 ChapterContent），单次 flush 级联
        # 插入——flush 后再赋值子表会触发懒加载越界
        # 出场角色 id 绑定（character-settings-v2）：包里是名字数组，先建角色映射
        # （characters 必须先于 chapters 落库——persist 流程已保证），未命中留 NULL+快照
        _disassemble_scalars(ch, ch_data)
        name_map = await _resolve_character_ids(db, novel.id)
        outline_names = [
            str(n).strip()[:50]
            for n in (ch_data.get("outline") or {}).get("characters") or []
            if str(n).strip()
        ]
        # 章档四域（c-chapter-dossier）：关系双方/认知角色同样按名重绑（包里不携 id）
        _dos = ch_data.get("dossier") if isinstance(ch_data.get("dossier"), dict) else {}
        dossier_names = [
            str(item.get(key, "")).strip()[:50]
            for item in (
                list(_dos.get("relations") or []) + list(_dos.get("knowledge") or [])
            )
            if isinstance(item, dict)
            for key in (("owner", "other") if "owner" in item else ("character",))
            if str(item.get(key, "")).strip()
        ]
        _bind_names = list(dict.fromkeys(outline_names + dossier_names))
        await _replace_children(db, ch, ch_data, character_ids={
            n: name_map.get(n) for n in _bind_names
        })

        db.add(ch)
        await db.flush()

        # 版本快照
        for vn in sorted(n for n in names if n.startswith(f"{book_dir}versions/{ref}/")):
            ver_num = int(Path(vn).stem.lstrip("v"))
            db.add(ChapterVersion(
                chapter_id=ch_id, version=ver_num, comment="导入恢复",
                snapshot=zf.read(vn).decode("utf-8"),
            ))

        # 提示词（归属判定走 backup.format.belongs_to_ref：边界感知，
        # 防主线 ref 吞掉旧稿支线章 `-r{8hex}` 的产品）
        _prompts_prefix = f"{book_dir}prompts/"
        for pn2 in sorted(
            n
            for n in names
            if n.startswith(_prompts_prefix)
            and n.endswith(".md")
            and belongs_to_ref(n[len(_prompts_prefix):], ref)
        ):
            pname = Path(pn2).stem.replace(f"{ref}-", "")
            db.add(ChapterPrompt(chapter_id=ch_id, name=pname, content=zf.read(pn2).decode("utf-8")))

        # 朱雀检测存档（c-zhuque-persist：完整资料迁移）；坏 JSON/缺段 → warning 跳过不中断
        _zq_name = f"{book_dir}zhuque/{ref}.json"
        if _zq_name in names:
            try:
                import json as _json

                from models.zhuque import ZhuqueResultArchive

                _zq = _json.loads(zf.read(_zq_name))
                if not isinstance(_zq, dict) or not _zq.get("prose_hash") or not isinstance(_zq.get("result"), dict):
                    raise ValueError("zhuque archive shape")
                db.add(ZhuqueResultArchive(
                    chapter_id=ch_id,
                    prose_hash=str(_zq["prose_hash"]),
                    result=_json.dumps(_zq["result"], ensure_ascii=False),
                    checked_at=str(_zq.get("checked_at") or ""),
                ))
            except (ValueError, KeyError) as _e:
                if warnings is not None:  # 默认 None 契约：守卫与 772 行退役字段提示同款
                    warnings.append(f"朱雀检测存档跳过（{ref}）：{_e}")
        # 归档（同边界规则）
        _arch_prefix = f"{book_dir}archives/"
        for an in sorted(
            n
            for n in names
            if n.startswith(_arch_prefix)
            and n.endswith(".md")
            and belongs_to_ref(n[len(_arch_prefix):], ref)
        ):
            db.add(Archive(
                chapter_id=ch_id, title=Path(an).stem, content=zf.read(an).decode("utf-8"),
            ))

    if retired_field_hits and warnings is not None:
        warnings.append(
            f"本包有 {retired_field_hits} 处章纲字段已退役（关键事件/地点/时间/叙事视角/"
            "视角指导/预期策略/预期细节/可部分推进/段落规划/本章行动/场景卡/强度与情绪暗字段），"
            "已按忽略处理——这些内容不会恢复"
        )

    # 伏笔段恢复（foreshadow-settings-v2）：必须在「章循环落库之后」执行——
    # ref→id 重绑按本书已落库的 chapters 解析（顺序约束与上方「角色段必须在
    # chapters 之前落库：出场引用绑定 id」并列，落库顺序不得倒置）。
    # 另：settings/hooks.yaml（v1 KV 形状）不会被 settings 循环写进
    # project_settings——route_relative_path 已无 hooks 路由，旧 KV 键零残留。
    hook_warnings: list[str] = warnings if warnings is not None else []
    # archive-reconcile：来源章迟绑（characters 段先于 chapters 落库，重绑
    # 必须在章循环之后；目标章缺失留空并计入告警，不阻断）
    if origin_pending:
        ref_to_id_rel = {
            ref: cid
            for cid, ref in (
                await db.execute(
                    select(Chapter.id, Chapter.ref).where(
                        Chapter.project_id == novel.id
                    )
                )
            ).all()
        }
        for rel_row_id, origin_ref in origin_pending:
            cid = ref_to_id_rel.get(origin_ref)
            if cid:
                await db.execute(
                    update(CharacterRelation)
                    .where(CharacterRelation.id == rel_row_id)
                    .values(origin_chapter_id=cid)
                )
            else:
                warnings.append(
                    f"关系来源章 {origin_ref} 不存在，已留空（不受章界约束）"
                )
        await db.flush()
    await _import_hooks(db, zf, names, book_dir, novel, hook_warnings)

    await db.flush()
    return str(novel.id)


def _safe_int(value, fallback: int) -> int:
    """备份行里手改坏的数值（字符串/空）不炸恢复，落兜底值。"""
    try:
        return int(value)
    except (TypeError, ValueError):
        return fallback


async def _restore_config(db, user_id: str, config_data: dict) -> dict:
    """配置包恢复（backup-restore spec 裁决）：user 子集只补空、api_configs 同名跳过不覆盖。

    包内 api_key 为导出端明文，落库前经 encrypt_api_key 重加密。
    返回摘要 {created, skipped, user_filled} 供恢复摘要透出。
    """
    from api_configs.crypto import encrypt_api_key
    from api_configs.model_limits import serialize_model_output_limits
    from models.api_config import ApiConfig
    from models.image_asset import ImageConfig
    from models.user import User

    created = skipped = 0
    user_filled: list[str] = []

    user = await db.get(User, user_id)
    if user is None:
        raise ValueError("user_not_found")

    # user 子集：只补空（不覆盖已有值——legacy AI 三件套 + display_name）
    u = config_data.get("user") or {}
    for field in ("display_name", "api_key", "api_base_url", "api_model"):
        incoming = u.get(field) or ""
        current = getattr(user, field) or ""
        if incoming and not current:
            setattr(user, field, incoming)
            user_filled.append(field)
    await db.flush()

    # api_configs：同名跳过不覆盖；密钥重加密；时间字段容错落 None
    existing = {
        c.name
        for c in (
            await db.scalars(select(ApiConfig).where(ApiConfig.user_id == user_id))
        ).all()
    }
    for c in config_data.get("api_configs") or []:
        name = c.get("name") or ""
        if name in existing:
            skipped += 1
            continue
        models_updated_at = None
        if c.get("models_updated_at"):
            try:
                models_updated_at = datetime.fromisoformat(c["models_updated_at"])
            except ValueError:
                models_updated_at = None
        db.add(ApiConfig(
            user_id=user_id,
            name=name,
            vendor=c.get("vendor") or "",
            vendor_display_name=c.get("vendor_display_name") or "",
            vendor_override=c.get("vendor_override") or None,
            # 旧包无 api_format 键 → 默认 openai（与旧版运行行为等价）
            api_format=c.get("api_format") or "openai",
            # 旧包无思考参数键 → 关（与旧版运行行为等价，c-thinking-config）
            thinking_enabled=bool(c.get("thinking_enabled", False)),
            thinking_effort=c.get("thinking_effort") or "low",
            # 旧包无此键 → null（全走模型默认），与旧版行为等价
            model_output_limits=serialize_model_output_limits(
                c.get("model_output_limits") or None
            ),
            api_key=encrypt_api_key(c.get("api_key") or ""),
            base_url=c.get("base_url") or "",
            models=c.get("models") or None,
            models_updated_at=models_updated_at,
        ))
        created += 1
    await db.flush()

    image_created = image_skipped = 0
    if "image_configs" in config_data:
        existing_image = {
            c.name
            for c in (
                await db.scalars(
                    select(ImageConfig).where(ImageConfig.user_id == user_id)
                )
            ).all()
        }
        has_default = any(
            c.is_default for c in (
                await db.scalars(
                    select(ImageConfig).where(
                        ImageConfig.user_id == user_id,
                        ImageConfig.status == "active",
                    )
                )
            ).all()
        )
        for c in config_data.get("image_configs") or []:
            name = str(c.get("name") or "")
            if not name or name in existing_image:
                image_skipped += 1
                continue
            status = str(c.get("status") or "active")
            is_default = bool(c.get("is_default")) and status == "active" and not has_default
            if is_default:
                has_default = True
            db.add(ImageConfig(
                user_id=user_id,
                name=name,
                provider=str(c.get("provider") or ""),
                base_url=str(c.get("base_url") or ""),
                api_key=encrypt_api_key(str(c.get("api_key") or "")),
                default_model=str(c.get("default_model") or ""),
                models=str(c.get("models") or "[]"),
                declared_capabilities=str(c.get("declared_capabilities") or "{}"),
                is_default=is_default,
                status=status,
            ))
            existing_image.add(name)
            image_created += 1
        await db.flush()

    summary = {"created": created, "skipped": skipped, "user_filled": user_filled}
    if "image_configs" in config_data:
        summary.update(image_created=image_created, image_skipped=image_skipped)

    # ── 角色库段（v8；复制语义：按卡 id 冲突即忽略；头像缺文件/哈希不符降级 warning） ──
    entries = config_data.get("character_library") or []
    if isinstance(entries, list) and entries:
        import hashlib
        import json as _json

        from models.character_library import CharacterLibrary, CharacterLibraryBlob

        lib_created = lib_skipped = lib_avatar_warnings = 0
        for entry in entries:
            if not isinstance(entry, dict) or not entry.get("id"):
                continue
            cid = str(entry["id"])
            if await db.get(CharacterLibrary, cid) is not None:
                lib_skipped += 1
                continue
            db.add(CharacterLibrary(
                id=cid,
                user_id=user_id,
                name=str(entry.get("name") or "")[:50],
                aliases=_json.dumps(entry.get("aliases") or [], ensure_ascii=False),
                role=str(entry.get("role") or "配角")[:10],
                genre=str(entry.get("genre") or "")[:40],
                kind=str(entry.get("kind") or "")[:20],
                persona=str(entry.get("persona") or "")[:300],
                dossier=_json.dumps(entry.get("dossier") or {}, ensure_ascii=False),
                cog=_json.dumps(entry.get("cog") or {}, ensure_ascii=False),
                src_kind=str(entry.get("src_kind") or "manual")[:20],
                src_ref=str(entry.get("src_ref") or "")[:36],
                src_character_id=str(entry.get("src_character_id") or "")[:36],
                src_novel_name=str(entry.get("src_novel_name") or "")[:200],
                rev=_safe_int(entry.get("rev"), 1),
            ))
            await db.flush()
            for variant in ("full", "thumb"):
                data = (entry.get("avatar_data") or {}).get(variant)
                expect = ((entry.get("avatar") or {}).get(variant) or {}).get("sha256")
                if not data:
                    if expect:
                        lib_avatar_warnings += 1
                    continue
                if expect and hashlib.sha256(data).hexdigest() != expect:
                    lib_avatar_warnings += 1
                    continue
                db.add(CharacterLibraryBlob(library_id=cid, variant=variant, data=data))
            lib_created += 1
        await db.flush()
        summary["library"] = {
            "created": lib_created,
            "skipped": lib_skipped,
            "avatar_warnings": lib_avatar_warnings,
        }
        # 旧备份的库卡镜像进知识库（c-kb-character-migration：恢复后新世界即见）；
        # 幂等（src_key=卡 id），与 v9 knowledge_base 段并存时按 src_key 去重零副本
        from kb.migrate_library import migrate_character_library

        mirrored = await migrate_character_library(db, user_id=user_id)
        summary["library"]["kb_mirrored"] = mirrored["migrated"]

    # ── 知识库段（v9；复制语义按 id 冲突即忽略；tags 不导入、恢复后重建索引；
    #    v8 旧包缺段整体跳过不报错） ──
    kb = config_data.get("knowledge_base")
    if isinstance(kb, dict) and kb:

        from kb.service import rebuild_tag_index
        from models.kb import (
            KbConcept,
            KbEntryMerge,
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

        def _dt(v):
            return None if not v else v

        kb_models = {
            "concepts": KbConcept,
            "entries": KbKnowledge,
            "relations": KbRelation,
            "organize_runs": KbOrganizeRun,
            "organize_outputs": KbOrganizeOutput,
            "organize_findings": KbOrganizeFinding,
            "organize_feedback": KbOrganizeFeedback,
            "entry_merges": KbEntryMerge,
            "libraries": KbLibrary,
            "library_items": KbLibraryItem,
            "prefs": KbPref,
        }
        kb_created: dict[str, int] = {}
        kb_skipped: dict[str, int] = {}
        for name, model in kb_models.items():
            rows = kb.get(name) or []
            if not isinstance(rows, list):
                continue
            created = skipped = 0
            for row in rows:
                if not isinstance(row, dict) or not row.get("id"):
                    continue
                rid = str(row["id"])
                if await db.get(model, rid) is not None:
                    skipped += 1
                    continue
                cols = {}
                for c in model.__table__.columns:
                    if c.name in ("id", "user_id"):
                        cols[c.name] = cols.get(c.name) or (rid if c.name == "id" else user_id)
                        continue
                    if c.name not in row:
                        continue
                    v = row[c.name]
                    if isinstance(v, str) and c.type.python_type is not str:
                        # isoformat 字符串 → datetime；非法原样置 None（列可空）
                        try:
                            from datetime import datetime as _dtc

                            v = _dtc.fromisoformat(v) if v else None
                        except ValueError:
                            v = None
                    cols[c.name] = v
                db.add(model(**cols))
                created += 1
            await db.flush()
            kb_created[name] = created
            kb_skipped[name] = skipped
        # 条目头像字节（刀2c ①；parse_package 已注入 data）：
        # (entry_id, variant) 冲突即忽略；条目行缺失计 missing 不报错
        blob_created = blob_skipped = blob_missing = 0
        from models.kb import KbEntryBlob

        for row in kb.get("entry_blobs") or []:
            if not isinstance(row, dict):
                continue
            eid = str(row.get("entry_id") or "")
            variant = str(row.get("variant") or "")
            data = row.get("data")
            if not eid or variant not in ("full", "thumb") or not data:
                blob_missing += 1
                continue
            if await db.get(KbKnowledge, eid) is None:
                blob_missing += 1
                continue
            if await db.get(KbEntryBlob, (eid, variant)) is not None:
                blob_skipped += 1
                continue
            db.add(KbEntryBlob(entry_id=eid, variant=variant, data=data))
            blob_created += 1
        # 基线覆盖（c-kb-baseline 批B）：按 (user_id, src_key) 幂等 upsert——
        # 不能用通用循环（主键是自增 id，跨账号 id 相撞会误判已存在而丢覆盖）
        from models.kb import KbBaselineEntry, KbBaselineOverlay

        ov_created = ov_skipped = ov_promoted = ov_orphaned = 0
        ov_existing = {
            o.src_key
            for o in (
                await db.scalars(
                    select(KbBaselineOverlay).where(KbBaselineOverlay.user_id == user_id)
                )
            ).all()
        }
        ov_rows = [r for r in (kb.get("baseline_overlays") or []) if isinstance(r, dict)]
        # 当前基线层已有的 src_key：不在的＝官方已下架/本机包更新——edit 副本提升成
        # 用户自有条目（评审 P2：否则恢复带回来的副本永远不可见）
        layer_keys = set(
            (
                await db.scalars(
                    select(KbBaselineEntry.src_key).where(
                        KbBaselineEntry.src_key.in_([str(r.get("src_key") or "") for r in ov_rows])
                    )
                )
            ).all()
        ) if ov_rows else set()
        for row in ov_rows:
            src_key = str(row.get("src_key") or "")
            action = str(row.get("action") or "")
            if not src_key or action not in ("hide", "edit"):
                ov_skipped += 1
                continue
            if src_key in ov_existing:
                ov_skipped += 1
                continue
            if action == "edit":
                # 幂等键：该副本已被前一次导入/同步提升过 → 跳过（提升件无唯一约束，
                # 不查就会重复造条目；层已同步时还会多出一条遮盖官方的覆盖行）
                from kb.baseline import find_promoted_copy

                if await find_promoted_copy(db, user_id=user_id, src_key=src_key) is not None:
                    ov_skipped += 1
                    continue
            meta = row.get("base_meta")
            if action == "edit" and src_key not in layer_keys:
                if isinstance(meta, dict):
                    from kb.baseline import promote_overlay_copy

                    if await promote_overlay_copy(
                        db, user_id=user_id, src_key=src_key,
                        content=str(row.get("content") or ""), meta=meta,
                    ):
                        ov_promoted += 1
                        continue
                else:
                    # 旧包没带原件元数据（概念/题材/载荷都缺）——不能凭空造条目；
                    # 覆盖行保留（未来该条重新上架仍会生效），但必须在摘要里可见
                    ov_orphaned += 1
            elif action == "hide" and src_key not in layer_keys and str(row.get("content") or "").strip():
                # hide 带正文的隐形孤儿（层里没有该条、却存着用户写过的副本）
                ov_orphaned += 1
            db.add(KbBaselineOverlay(
                user_id=user_id,
                src_key=src_key,
                action=action,
                content=str(row.get("content") or ""),
                base_content_sha256=str(row.get("base_content_sha256") or ""),
            ))
            ov_existing.add(src_key)
            ov_created += 1
        await db.flush()

        # 标签索引恢复后自动重建（物化索引可随时重建）
        rebuilt = await rebuild_tag_index(db, user_id=user_id)
        summary["knowledge_base"] = {
            "created": kb_created,
            "skipped": kb_skipped,
            "entry_blobs": {
                "created": blob_created,
                "skipped": blob_skipped,
                "missing": blob_missing,
            },
            "baseline_overlays": {
                "created": ov_created, "skipped": ov_skipped,
                "promoted": ov_promoted, "orphaned": ov_orphaned,
            },
            "tags_rebuilt": rebuilt,
        }
    return summary


async def _name_taken(db, user_id: str, name: str) -> bool:
    from models.project import Novel

    return (
        await db.scalars(
            select(Novel.id).where(Novel.user_id == user_id, Novel.name == name).limit(1)
        )
    ).first() is not None


async def _slug_taken(db, user_id: str, slug: str) -> bool:
    from models.project import Novel

    return (
        await db.scalars(
            select(Novel.id).where(Novel.user_id == user_id, Novel.slug == slug).limit(1)
        )
    ).first() is not None


async def _unique_book_name(db, user_id: str, base_name: str) -> str:
    """同名书恢复为《书名（备份）》递增命名（backup-restore spec 裁决）。"""
    name = base_name
    if not await _name_taken(db, user_id, name):
        return name
    name = f"{base_name}（备份）"
    n = 2
    while await _name_taken(db, user_id, name):
        name = f"{base_name}（备份{n}）"
        n += 1
    return name


async def _reattach_configs(db, user_id: str, novel_ids: list[str]) -> dict:
    """智能挂回（backup-restore spec）：active 配置唯一→全挂；书内模型名命中恰一个
    配置→挂之；否则置空待选。幂等：已有挂回的书不重挂。"""
    from models.api_config import ApiConfig
    from models.project import Novel

    def _models(c) -> list:
        try:
            return json.loads(c.models or "[]")
        except Exception:
            return []

    actives = (await db.scalars(
        select(ApiConfig).where(
            ApiConfig.user_id == user_id,
            ApiConfig.status == "active",
            ApiConfig.vendor != "zhuque",  # c-zhuque-ai-detect：朱雀配置不自动挂接为本书模型
        )
    )).all()
    attached = 0

    if len(actives) == 1:
        mode = "unique_active"
        for nid in novel_ids:
            novel = await db.get(Novel, nid)
            if novel and not novel.ai_config_id:
                novel.ai_config_id = actives[0].id
                attached += 1
    else:
        mode = "by_model"
        for nid in novel_ids:
            novel = await db.get(Novel, nid)
            if not novel or novel.ai_config_id or not novel.ai_model:
                continue
            hits = [c for c in actives if novel.ai_model in _models(c)]
            if len(hits) == 1:
                novel.ai_config_id = hits[0].id
                attached += 1
    return {"mode": mode, "attached": attached}
