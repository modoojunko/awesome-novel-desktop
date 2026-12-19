"""备份导出/恢复导入路由（c-novel-export-roundtrip）。

PR0：旧版数据检测（legacy-db/status——c-db-per-version 起数据源改为候选扫描）。
PR1：备份导出任务化（目录选择+后端直写+真进度）+ 配置包掩码预览。
包导入端点随 PR2 落地。
"""

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from auth_local.middleware import get_current_user, get_user_or_local
from config import DATA_ROOT
from db import get_db
from db_lifecycle import scan_migration_candidates
from schema_version import app_version

# 持有自己的 APIRouter，由 main.py 显式 include（与 account/devices 同款）。
router = APIRouter(prefix="/api/backup", tags=["backup"])


def _scan_prior_libraries(data_root: Path) -> list[dict]:
    """本机旧版数据盘点（最新的在前）。

    c-db-per-version：数据源改由**候选扫描**供给——「升级即整库留档」的 `.legacy-*`
    机制已退役，该端点此前恒 `present:false`（死面）。载荷键保持不变，登录页计数行
    与设置徽标消费方零改动。
    """
    from config import DATABASE_URL

    active = Path(DATABASE_URL.split("///")[-1])
    items = []
    for it in scan_migration_candidates(data_root, app_version(), active):
        items.append({
            "filename": it["filename"],
            "size_bytes": it["size_bytes"],
            "archived_at": it["mtime"],
            "book_count": it["book_count"],
            "unreadable": it["unreadable"],
        })
    return items


@router.get("/legacy-db/status")
async def legacy_db_status():
    """首启检测/设置徽标/登录页计数行数据源（loginless-data-exit：免登——
    登录页升级卡与找回向导都要在登录前读它；只读旧文件，无敏感载荷）。"""
    root = Path(DATA_ROOT)
    archives = _scan_prior_libraries(root)
    latest = archives[0] if archives else None
    return {"code": 0, "data": {
        "present": bool(archives),
        "filename": latest["filename"] if latest else None,
        "book_count": latest["book_count"] if latest else None,
        "size_bytes": latest["size_bytes"] if latest else None,
        "archived_at": latest["archived_at"] if latest else None,
        "all": archives,
    }}


# ── PR1 · 备份导出（目录选择 + 后端直写 + 真进度） ────────────────────────────


class ExportStartBody(BaseModel):
    kind: str  # backup | single
    target_dir: str | None = None      # kind=backup：保存目录
    target_file: str | None = None     # kind=single：完整文件路径
    book_id: str | None = None         # kind=single：书 id
    include_config: bool = True        # kind=backup：是否同时产配置包


class ImportParseBody(BaseModel):
    paths: list[str]                   # 恢复包文件路径（资产包/配置包，至少一个）


class ImportPersistBody(BaseModel):
    paths: list[str]
    include_config: bool = True        # 是否恢复配置包
    # 作家画像是唯一可显式覆盖的助手数据：仅预览页显式选择并二次确认后传 True。
    # 默认 False＝本机已有画像时保留本机画像（不覆盖）。
    overwrite_writer_profile: bool = False


def _mask_config_block(cfg: dict | None) -> dict | None:
    """预览脱敏：配置块的密钥一律 *** 不回传前端。"""
    if not cfg:
        return cfg
    import copy

    out = copy.deepcopy(cfg)
    if isinstance(out.get("user"), dict) and "api_key" in out["user"]:
        out["user"]["api_key"] = "***"
    for c in out.get("api_configs") or []:
        if "api_key" in c:
            c["api_key"] = "***"
    return out


def _guard_target_outside_data_root(*candidate: str | None) -> None:
    """导出目标路径守卫（loginless-data-exit）：拒绝落在 DATA_ROOT 内——
    防「导出写文件」路径直指 novel.db / config.json（免登态尤其必须）。
    读 config.DATA_ROOT 实时值（模块级 from-import 会固化，测试 monkeypatch 失真）。"""
    import config as _config

    root = Path(_config.DATA_ROOT).resolve()
    for c in candidate:
        if not c:
            continue
        p = Path(c)
        # 显式路径前缀判定 + resolve 后包含判定双保险（相对路径/.. 穿越都兜住）
        try:
            rp = p.resolve()
        except OSError:
            rp = p
        if rp == root or root in rp.parents:
            raise HTTPException(422, "保存位置不能选在应用数据目录内，请换个文件夹")


@router.post("/export/start")
async def export_start(
    body: ExportStartBody,
    user: dict = Depends(get_user_or_local),
    db=Depends(get_db),
):
    from backup import export as export_mod

    # loginless-data-exit：免登态（user["id"] is None）整库无主化、强制不含
    # 配置包（配置含 api_key 明文——永不免登）；登录态语义不变
    loginless = user["id"] is None
    include_config = False if loginless else body.include_config
    _guard_target_outside_data_root(body.target_dir, body.target_file)

    if body.kind == "backup":
        if not body.target_dir:
            raise HTTPException(422, "缺少保存目录")
        started = export_mod.start_backup_job(
            target_dir=body.target_dir,
            user_id=user["id"],
            include_config=include_config,
        )
    elif body.kind == "single":
        if not (body.target_file and body.book_id):
            raise HTTPException(422, "缺少保存路径或作品")
        started = export_mod.start_single_job(
            target_file=body.target_file,
            user_id=user["id"],
            book_id=body.book_id,
        )
    else:
        raise HTTPException(422, f"未知导出类型：{body.kind}")
    if started is None:
        # 单飞是全局的（备份/单书/下载互斥，job_runner 单源）；409 带 running_kind
        # 让前端说人话（「已有备份在进行」/「已有下载在进行」）。
        from job_runner import running_kind

        kind = running_kind()
        label = {"backup": "备份", "single": "导出", "download": "下载"}.get(kind or "", "导出")
        raise HTTPException(
            409, detail={"message": f"已有{label}任务在进行中", "running_kind": kind}
        )
    return {"code": 0, "data": started}


@router.get("/export/status")
async def export_status(user: dict = Depends(get_user_or_local)):
    from backup import export as export_mod

    return {"code": 0, "data": export_mod.job_status()}


@router.get("/export/config/preview")
async def export_config_preview(user: dict = Depends(get_current_user), db=Depends(get_db)):
    from backup import export as export_mod

    return {"code": 0, "data": await export_mod.config_preview(db, user["id"])}


@router.post("/import/parse")
async def import_parse(
    body: ImportParseBody,
    user: dict = Depends(get_current_user),
    db=Depends(get_db),
):
    """恢复预览：解析包归并出作品块+配置块（密钥脱敏）+warnings，供确认弹层。

    助手预览：旧备份/空段明确说明不含助手记录且不会清空本机助手数据；
    v10 含助手记录说明只补充不删除；本机已有画像时给出显式覆盖选项文案。
    """
    import zipfile

    from backup.assistant_export import profile_has_content
    from backup.assistant_restore import (
        PREVIEW_PROFILE_CONFIRM,
        PREVIEW_PROFILE_LABEL,
        detect_local_assistant_present,
        preview_assistant_message,
    )
    from backup.importer import parse_package
    from models.assistant import WriterProfile

    if not body.paths:
        raise HTTPException(422, "缺少恢复包路径")
    try:
        info = parse_package(body.paths)
    except (zipfile.BadZipFile, KeyError, ValueError) as e:
        raise HTTPException(422, f"备份包无法识别：{e}")
    if not info["books"] and not info["config"]:
        raise HTTPException(422, "无法识别的备份包（未找到作品或配置内容）")

    cfg = info.get("config") if isinstance(info.get("config"), dict) else {}
    cfg_assistant = cfg.get("assistant") if isinstance(cfg.get("assistant"), dict) else {}
    backup_profile = cfg_assistant.get("writer_profile")
    backup_profile_present = isinstance(backup_profile, dict) and bool(backup_profile)
    local_profile = await db.get(WriterProfile, user["id"])
    local_profile_present = profile_has_content(local_profile)
    local_assistant_present = await detect_local_assistant_present(db, user["id"])
    assistant_present = bool(info.get("assistant_present"))
    message = preview_assistant_message(
        assistant_present=assistant_present,
        local_assistant_present=local_assistant_present,
        backup_profile_present=backup_profile_present,
        local_profile_present=local_profile_present,
    )
    profile_option = bool(assistant_present and backup_profile_present and local_profile_present)
    return {
        "code": 0,
        "data": {
            "books": info["books"],
            "config": _mask_config_block(info["config"]),
            "warnings": info["warnings"],
            "schema_version": info["schema_version"],
            "backup_origin_id": info.get("backup_origin_id"),
            "assistant_present": assistant_present,
            "local_assistant_present": local_assistant_present,
            "assistant_message": message,
            "assistant": {
                "assistant_present": assistant_present,
                "backup_assistant_present": assistant_present,
                "local_assistant_present": local_assistant_present,
                "writer_profile_present": backup_profile_present,
                "local_writer_profile_present": local_profile_present,
                "message": message,
                "writer_profile_option_available": profile_option,
                "writer_profile_option_label": PREVIEW_PROFILE_LABEL,
                "writer_profile_confirm": PREVIEW_PROFILE_CONFIRM,
                "overwrite_writer_profile_param": "overwrite_writer_profile",
            },
        },
    }


@router.post("/import/persist")
async def import_persist(
    body: ImportPersistBody,
    user: dict = Depends(get_current_user),
    db=Depends(get_db),
):
    """恢复落库：逐书原子（单书 SAVEPOINT 全成全败）+ 配置恢复 + 智能挂回。"""
    import zipfile

    from assistant import agent_fence_service as fence_service
    from backup.importer import persist_package

    if not body.paths:
        raise HTTPException(422, "缺少恢复包路径")
    try:
        acquisition = await fence_service.acquire_fence(
            db,
            scope_type="user",
            scope_id=user["id"],
            kind=fence_service.FENCE_KIND_BACKUP_RESTORE,
            owner="backup.router",
            note="backup restore",
            cancel_active_runs=True,
            cancel_reason="backup_restore",
        )
        await db.commit()
    except fence_service.MaintenanceFenceConflictError as exc:
        await db.rollback()
        raise HTTPException(
            409,
            {
                "message": "有维护操作正在进行中，请稍后重试。",
                "code": "fence_conflict",
            },
        ) from exc
    try:
        try:
            summary = await persist_package(
                db, user["id"], body.paths, include_config=body.include_config,
                overwrite_writer_profile=bool(body.overwrite_writer_profile),
            )
        except (zipfile.BadZipFile, KeyError, ValueError) as e:
            raise HTTPException(422, f"恢复失败：{e}") from e
    except BaseException:
        await db.rollback()
        raise
    finally:
        await fence_service.release_fence(
            db, fence_id=acquisition.fence.id, auto_dispatch=False
        )
        await db.commit()
    return {"code": 0, "data": summary}
