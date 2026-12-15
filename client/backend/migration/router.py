"""迁入免登端点（c-db-per-version）：candidates / preview / start / status / dismiss
＋ retention / cleanup。

specs：迁入端点全家免登录（复用 loginless-data-exit 防护面：回环中间件已在
main.py 注册本前缀）；与导出/下载 job_runner 跨 kind 单飞互斥；dismiss 与
完成态绑定候选身份指纹（回滚编辑后三件套 max(mtime)/体积变化→重新提示合并）。

本版改动（c-db-per-version）：
- 候选载荷改版本语义（`version`/`kind`/`legacy_generation`/`recommended`＋顶层
  `current_version`），退役 `generation`/`schema_version`；
- 活跃库按**路径**排除、白名单形状枚举、`recommended` 后端单源；
- 新增 retention/cleanup：**只允许删「本次成功带回且搬运完整」的件**（`migration.last`
  ＋ history 完整性字段，c-db-version-hardening），默认保留最近 2 份，
  路径校验收口在 `db_lifecycle.delete_candidate`；
- dismiss 补路径校验（原实现直接 `DATA_ROOT / filename`）。
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import sqlite3
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from config import DATA_ROOT
from db_lifecycle import (
    archive_candidate,
    candidate_manifest,
    clean_stale_staging,
    deletable_candidates,
    delete_candidate,
    list_quarantined,
    scan_migration_candidates,
    trace_carry_chain,
)
from migration.engine import completeness_from_history, is_complete_report
from migration.exclusions import manifest_table_names
from schema_version import (
    app_version,
    candidate_stamp,
    candidate_stamp_hash,
    candidate_stamp_legacy,
)

# c-upgrade-log：无损升级全链具名 logger——upgrade.log 专项档＋双写 app.log。
logger = logging.getLogger("migration")

# 子进程墙钟上限（c-migration-hardening）：迁移是一次性低频作业，墙钟兜底防挂死
_MIGRATION_TIMEOUT_S = 60 * 60

router = APIRouter(prefix="/api/backup/db-migration", tags=["db-migration"])

# 旧库留存：带回多少份之后才允许清理（不自动删；用户动作才删）
RETENTION_KEEP = 2
HISTORY_KEY = "migration.history"
HISTORY_LIMIT = 20
# 「稍后带」抑制键（c-lossless-upgrade）：值＝被「本版不再提醒」的候选 stamp。
# 与旧 migration.dismissed 的区别：dismissed 是永久静默（退役口径），snoozed 绑
# 当前库——下一版建新库时键天然不存在＝自动重开；搬完（migration.last 完整达成）
# 亦由 _record_completion 清除。旧 dismissed 键不再参与抑制（存量用户不被永久静默）。
SNOOZE_KEY = "migration.snoozed"
# 完成回执已阅键（c-carry-receipt-ack）：值＝被 × 收起的完成回执候选 stamp。
# 与 snoozed 同纪律：绑当前库 app_meta（下一版建新库天然重评估）；绑候选身份指纹，
# 源数据件变化＝新一次迁移，回执自然重开（不吞新数据的对拍同 SNOOZE_KEY）。
RECEIPT_ACK_KEY = "migration.receipt_acked"
# 助手迁移门槛（绑最近一次迁移源）：助手未完整（失败/部分失败/待补迁/进行中）时，
# 即使三块搬运完整，清理/归档白名单也不得放行这个源。由 start 的助手阶段写入；
# 只用于源保留门槛，不是告知/记录读模型（那走 /assistant 的 agent_migration_records）。
ASSISTANT_GATE_KEY = "migration.assistant_gate"


class StartBody(BaseModel):
    source_filename: str
    # 助手迁移记录按账号归属（与 account_router 同源：config.json 的 username）；
    # 可选显式覆盖仅用于测试/嵌入调用，既有前端只传 source_filename 即可。
    user_id: str | None = None


class DismissBody(BaseModel):
    filename: str


class CleanupBody(BaseModel):
    filenames: list[str]


class ArchiveBody(BaseModel):
    filenames: list[str]


def _active_db_path() -> Path:
    from config import DATABASE_URL

    return Path(DATABASE_URL.split("///")[-1])


def _assistant_account_id(explicit: str | None = None) -> str | None:
    """当前本机账号（config.json 的 username，与 account_router 同源）。

    迁移入口免登：不依赖登录头；本地 config 里仍有账号标识时即可按账号读取
    助手迁移记录。退出登录会清 username，此时读不到任何账号的记录（不泄露）。
    """
    if isinstance(explicit, str) and explicit.strip():
        return explicit.strip()
    try:
        from auth_local.middleware import get_local_config

        return str(get_local_config().get("username") or "").strip() or None
    except Exception:  # noqa: BLE001 — 旧/损坏 config 视为无当前账号
        return None


async def _read_assistant_summary(
    *,
    user_id: str | None,
    legacy_db_filenames: list[str] | None = None,
    include_records: bool = True,
) -> dict:
    """助手迁移告知/记录的只读视图；任何读失败都降级为未迁移骨架（不伪造成功）。"""
    from assistant import agent_migration_entry_service as entry

    try:
        return await entry.read_assistant_summary(
            user_id,
            data_root=Path(DATA_ROOT),
            legacy_db_filenames=legacy_db_filenames,
            include_records=include_records,
        )
    except Exception as exc:  # noqa: BLE001 — 不因助手读失败破坏既有迁移接口
        logger.exception("event=assistant_migration_summary_failed")
        sources = await asyncio.to_thread(
            entry.probe_assistant_sources, Path(DATA_ROOT), legacy_db_filenames
        )
        return entry.empty_summary(user_id, sources, read_error=str(exc))


async def _assistant_blocks_cleanup() -> bool:
    """助手迁移未完成/待补迁时，旧源清理（含归档）必须保守拒绝。"""
    uid = _assistant_account_id()
    from assistant import agent_migration_entry_service as entry

    try:
        return await entry.assistant_migration_blocks_cleanup(
            uid, data_root=Path(DATA_ROOT)
        )
    except Exception as exc:  # noqa: BLE001 — 查不到状态时保守拦截（少删优于误删）
        logger.warning("event=assistant_migration_cleanup_gate_failed error=%s", exc)
        return True


def _assistant_gate_blocks(stamp: str | None, source_filename: str | None) -> bool:
    """同步白名单门槛：最近一次助手尝试未成功 → 对应源不可清理/归档。"""
    raw = _app_meta_value(ASSISTANT_GATE_KEY)
    if not raw:
        return False
    try:
        gate = json.loads(raw)
    except (json.JSONDecodeError, ValueError):
        return False
    if not isinstance(gate, dict):
        return False
    if gate.get("status") in ("succeeded", "no_legacy_data"):
        return False
    if source_filename and gate.get("source_filename") == source_filename:
        return True
    return bool(stamp and gate.get("source_stamp") == stamp)


async def _write_assistant_gate(
    source_filename: str, status: str | None, record_id: str | None
) -> None:
    """把最近一次助手尝试状态绑到迁移源（清理白名单同源门槛）。"""
    src = Path(DATA_ROOT) / source_filename
    if not src.exists():
        return
    try:
        payload = {
            "source_filename": source_filename,
            "source_stamp": candidate_stamp_hash(source_filename, src),
            "record_id": record_id,
            "status": status,
        }
        await _set_app_meta(ASSISTANT_GATE_KEY, json.dumps(payload, ensure_ascii=False))
    except Exception as exc:  # noqa: BLE001 — 门槛写入失败：端点层仍会按记录拦截
        logger.warning("event=assistant_migration_gate_write_failed error=%s", exc)


async def _acquire_migration_fence(user_id: str, source_filename: str) -> str:
    """旧数据迁移是维护操作：取得用户级 fence，取消活动 run、阻止新提交。

    fence 跨越整个迁移 job（三块搬运＋助手导入）存活，由 job 线程结束时释放。
    与其它维护操作一致，fence 冲突回可读错误；调用方负责释放已取得的 fence。
    """
    from assistant import agent_fence_service as fence_service
    from db import async_session

    async with async_session() as db:
        acquisition = await fence_service.acquire_fence(
            db,
            scope_type="user",
            scope_id=user_id,
            kind=fence_service.FENCE_KIND_ASSISTANT_MIGRATION,
            owner="migration.router",
            note=f"legacy migration {source_filename}",
            cancel_active_runs=True,
            cancel_reason="assistant_migration",
        )
        await db.commit()
        return acquisition.fence.id


async def _release_migration_fence(fence_id: str | None) -> None:
    """释放迁移 fence；按通用规则重绑有效待处理项的 generation。"""
    if not fence_id:
        return
    from assistant import agent_fence_service as fence_service
    from db import async_session

    async with async_session() as db:
        await fence_service.release_fence(
            db, fence_id=fence_id, auto_dispatch=False
        )
        await db.commit()


async def _run_assistant_after_carry(
    *, account_id: str | None, source_filename: str, report: dict
) -> None:
    """三块迁移成功并记完成后的助手数据尝试（既有 start 同一次点击内）。

    在 router 的任务线程里、三块迁移子进程/引擎跑完之后执行：父进程持有
    ``db.async_session``/事件循环，助手 importer 是 async SQLAlchemy，不适合塞进
    旧迁移子进程（子进程以 sqlite3 直连、退出会清 -wal/-shm）。助手失败只记录，
    不向上抛，不阻塞/回滚三块成功结果。
    """
    import job_runner
    from assistant import agent_migration_entry_service as entry

    if not account_id:
        logger.warning(
            "event=assistant_migration_skipped source=%s reason=no_account",
            source_filename,
        )
        return

    def _on_start(view: dict) -> None:
        job_runner.set_job(assistant_migration={
            "user_id": account_id,
            "state": view.get("status"),
            "has_records": True,
            "latest": view,
        })

    try:
        view, import_report = await entry.run_assistant_migration_attempt(
            user_id=account_id,
            data_root=Path(DATA_ROOT),
            source_filename=source_filename,
            legacy_version=report.get("source_version"),
            target_version=app_version(),
            on_start=_on_start,
        )
    except Exception:  # noqa: BLE001 — 助手集成失败不阻断三块迁移
        logger.exception(
            "event=assistant_migration_integration_error source=%s",
            source_filename,
        )
        summary = await _read_assistant_summary(
            user_id=account_id,
            legacy_db_filenames=[source_filename],
            include_records=False,
        )
        job_runner.set_job(assistant_migration=summary)
        report["assistant_migration"] = summary
        await _write_assistant_gate(source_filename, "failed", None)
        return

    summary = await _read_assistant_summary(
        user_id=account_id,
        legacy_db_filenames=[source_filename],
        include_records=False,
    )
    if import_report is not None:
        # 完整 importer 报告（by_novel/errors/warnings...）只随本次任务状态展示；
        # 永久记录保留状态/真实计数/未完成项/失败原因/重试关联。
        summary["import_report"] = import_report.to_dict()
    summary["record_id"] = view.get("id")
    summary["status"] = view.get("status")
    job_runner.set_job(assistant_migration=summary)
    report["assistant_migration"] = summary
    await _write_assistant_gate(
        source_filename, view.get("status"), view.get("id")
    )


def _ro_uri(db) -> str:
    """库路径 → 只读 URI。路径必须百分号编码——`?`/`#`/空格落在目录名里时，
    裸 f-string 会在该字符处截断 URI（读到错误文件/报错）。"""
    from urllib.parse import quote

    return "file:" + quote(str(db)) + "?mode=ro"


def _app_meta_value(key: str) -> str | None:
    import sqlite3

    db = _active_db_path()
    if not db.exists():
        return None
    con = sqlite3.connect(_ro_uri(db), uri=True)
    try:
        row = con.execute("SELECT value FROM app_meta WHERE key=?", (key,)).fetchone()
        return row[0] if row else None
    except sqlite3.Error:
        return None
    finally:
        con.close()


def _set_app_meta_sync(key: str, value: str) -> None:
    """app_meta **直连**写入＋mode=ro 回读校验（c-carry-completion-robust）。

    不走 async_session 连接池：迁移引擎子进程退出会删 `-wal/-shm`——在不可靠
    文件系统（Docker Desktop virtiofs）上跨进程锁不传播，子进程误判自己是最后
    连接，池连接随后持有的就是**被删的孤儿 inode**，经它落笔的写会静默进孤儿
    文件（demo 栈实锤 2026-10-24：migration.last 三写三丢，日志恒报完成）。
    直连写＋回读不符即大声抛错，宁失败不可静默。"""
    import sqlite3

    db = _active_db_path()
    con = sqlite3.connect(db)
    try:
        con.execute(
            "INSERT INTO app_meta (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )
        con.commit()
    finally:
        con.close()
    con = sqlite3.connect(_ro_uri(db), uri=True)
    try:
        row = con.execute("SELECT value FROM app_meta WHERE key=?", (key,)).fetchone()
        if row is None or row[0] != value:
            raise RuntimeError(
                f"app_meta 写入回读不符（key={key}）——迁移完成记录未能落盘，"
                "请重试迁移；数据已在目标库，本失败只影响「已迁移」标记")
    finally:
        con.close()


def _migrated_stamps() -> set[str]:
    """可删白名单：仅「本次成功带回且搬运完整」的源（c-db-version-hardening）。

    规格口径（db-generation）：仅 `migration.last.source_stamp` 可删，且含整表跳过/
    FK 违规的搬运 SHALL NOT 出现清理入口。history 条目缺完整性字段（老数据）或
    book_count 对不上时保守排除——少删优于误删。
    """
    last_raw = _app_meta_value("migration.last")
    if not last_raw:
        return set()
    try:
        last = json.loads(last_raw)
    except json.JSONDecodeError:
        return set()
    if not isinstance(last, dict):
        return set()
    stamp = str(last.get("source_stamp") or "")
    if not stamp:
        return set()
    # 完整性单源判定（c-lossless-upgrade D8）：migration.last 内嵌完整 report 时
    # 直接判；老数据（无 report）经 history 适配器归一后走同一条判定。
    report = last.get("report") if isinstance(last.get("report"), dict) else None
    if report is not None:
        complete = is_complete_report(report)
    else:
        complete = any(
            entry.get("source_stamp") == stamp
            and is_complete_report(completeness_from_history(entry))
            for entry in _history_entries()
        )
    if not complete:
        return set()
    # c-carry-modal-reshow 兼容：升级前的完成记录可能编着 -shm 分量（读者会改写、
    # 恒漂移）。现行文件按两种形态对拍，任一命中（＝数据件未变）即换发现行指纹，
    # 让白名单与现行扫描同键；都不命中＝文件已变，保守退回原串（对不上任何扫描
    # 项＝不可删，少删优于误删）。
    fname = str(last.get("source_filename") or "")
    # 助手迁移未完整（失败/部分失败/待补迁/进行中）→ 这个源不进清理白名单。
    if _assistant_gate_blocks(stamp, fname or None):
        return set()
    if fname:
        src = Path(DATA_ROOT) / fname
        if src.exists():
            # 三形态对拍（c-carry-completion-robust）：现行 mtime 指纹/旧三件套/
            # 内容哈希任一命中（＝数据件未变）即换算成扫描项的全形态集合，让
            # 白名单与现行扫描（stamp/stamp_hash 两字段）都能对上。
            current = {
                candidate_stamp(fname, src),
                candidate_stamp_legacy(fname, src),
                candidate_stamp_hash(fname, src),
            }
            if stamp in current:
                return {candidate_stamp(fname, src), candidate_stamp_hash(fname, src)}
    return {stamp}


def _history_entries() -> list[dict]:
    """migration.history 条目（非 list/坏 JSON 一律空表）。"""
    raw = _app_meta_value(HISTORY_KEY)
    if not raw:
        return []
    try:
        items = json.loads(raw)
    except json.JSONDecodeError:
        return []
    return [it for it in items if isinstance(it, dict)] if isinstance(items, list) else []


def _validated_source(filename: str) -> Path:
    """start/preview 入参走与 dismiss/cleanup 同源的白名单校验
    （c-backend-infra-hygiene）：这两条路径会读文件、复制并 ATTACH，
    MUST NOT 未过校验即操作。不合法 → 400 可读拒绝。
    allow_sentinel=True：哨兵候选在迁入白名单内（v0.30.1 真机判例
    c-sentinel-carry-gate——cleanup 的非哨兵规则不得上扩到迁入链）。"""
    from db_lifecycle import validate_candidate_filename

    p = validate_candidate_filename(Path(DATA_ROOT), filename, _active_db_path(),
                                    allow_sentinel=True)
    if p is None or not p.exists():
        logger.warning("event=migration_source_rejected source=%s reason=invalid_filename",
                       filename)
        raise HTTPException(400, "文件名不合法或不在数据目录内")
    return p


@router.get("/candidates")
async def candidates():
    """候选列表＋隔离件只读展示＋提示抑制状态（登录前可调——登录页计数行同源）。

    c-carry-candidates-perf：盘点（链回溯＋候选扫描＋推荐位内容清单）整体下放
    Worker 线程——真机 43 槽场景盘点要读 GB 级字节，在事件循环上同步跑会拖住
    全部并发请求（app.log 排队指纹实锤）；offload 后书架打开不再被盘点拖累。"""
    root = Path(DATA_ROOT)
    ver = app_version()
    active = _active_db_path()

    def _scan_all() -> list[dict]:
        items = scan_migration_candidates(root, ver, active,
                                          chain_map=trace_carry_chain(root, active))
        # 只读清单只挂 recommended（免登端点返回面收敛；密钥永不返回）——
        # 清单读取同样是盘活（开库读 books/configs），与扫描同线程
        for it in items:
            if it.get("recommended") and not it["unreadable"]:
                it["manifest"] = candidate_manifest(root / it["filename"])
        return items

    items = await asyncio.to_thread(_scan_all)
    done_stamp = ""
    done_complete = False
    done_partial = False
    done = _app_meta_value("migration.last")
    if done:
        try:
            last = json.loads(done)
            done_stamp = last.get("source_stamp", "")
            report = last.get("report") if isinstance(last.get("report"), dict) else None
            done_complete = is_complete_report(report)
            # 部分迁移态（c-carry-degrade-remigrate）：有完成记录且搬运「成功跑完」
            # 但完整性未达标——前端据此不再自动重弹完整告知卡（提醒行承接）。
            # status!=ok 的搬运不写完成记录，天然不进这里。
            done_partial = (report is not None and report.get("status") == "ok"
                            and not done_complete)
        except json.JSONDecodeError:
            pass
    snoozed_stamp = _app_meta_value(SNOOZE_KEY) or ""
    acked_stamp = _app_meta_value(RECEIPT_ACK_KEY) or ""
    # 呈现状态四字段（c-lossless-upgrade / c-carry-degrade-remigrate /
    # c-carry-receipt-ack）：carried＝已带回（完整才算）；carried_partial＝曾带回但
    # 不完整（不自动重弹整卡）；suppressed＝被「本版不再提醒」抑制（snoozed 绑
    # stamp；不完整 last 永不抑制）；receipt_acked＝完成回执被用户收起过（× 持久化，
    # 刷新/重开不再复现；数据件变化＝新一次迁移，对拍不命中即重开）。
    # 对拍按三形态：现行 mtime 指纹（数据件）或旧三件套指纹（c-carry-modal-reshow——
    # 升级前写入的记录可能编着 -shm 分量）或内容哈希（c-carry-completion-robust——
    # 不可靠 FS 上 -wal mtime 会漂，demo 栈实锤告知卡复弹）任一命中即同一源；
    # 数据件字节变了三者都不命中。
    for it in items:
        stamps = {it["stamp"], it.get("stamp_legacy") or it["stamp"],
                  it.get("stamp_hash") or it["stamp"]}
        it["carried"] = done_complete and done_stamp in stamps
        it["carried_partial"] = (not it["carried"]) and done_partial \
            and done_stamp in stamps
        it["suppressed"] = it["carried"] or snoozed_stamp in stamps
        it["receipt_acked"] = bool(acked_stamp) and acked_stamp in stamps
    # 独立固定「助手数据迁移」告知区：不是第四块候选，不进 candidates 列表；
    # 永久可读，不受 snoozed / receipt_acked / dismissed 抑制。
    assistant_migration = await _read_assistant_summary(
        user_id=_assistant_account_id(),
        legacy_db_filenames=[
            it["filename"] for it in items if not it.get("unreadable")
        ],
        include_records=True,
    )
    return {"code": 0, "data": {"candidates": items, "quarantined": list_quarantined(root),
                                "current_version": app_version(),
                                "assistant_migration": assistant_migration}}


# 免登端点返回面收敛（MANIFEST_BOOK_CAP 同纪律）：清单封顶、total 保持真值，
# 前端按 total 渲染溢出行
GAP_LIST_CAP = 50


@router.get("/gaps")
async def gaps(filename: str):
    """缺口清单（c-carry-degrade-remigrate）：「旧版有、这一版没有」的实名内容。

    只读免登（candidates 同防护面）：白名单校验 → WAL 源走暂存读取（零接触）→
    按在场判定缺书（源书 id 对拍目标）与缺配置（名称对拍）。密钥红线同 manifest
    （不返回任何密钥材料）。任何读取失败按空清单降级——清单 SHALL NOT 阻塞迁移。
    """
    try:
        src = _validated_source(filename)
    except HTTPException:
        return {"code": 0, "data": {"books": [], "books_total": 0,
                                    "configs": [], "configs_total": 0}}
    staged = _staged_copy(src)
    if staged is None:
        return {"code": 0, "data": {"books": [], "books_total": 0,
                                    "configs": [], "configs_total": 0}}
    try:
        con = sqlite3.connect(f"file:{staged}?mode=ro", uri=True, timeout=5)
        try:
            try:
                src_books = con.execute(
                    "SELECT n.id, n.name, COALESCE((SELECT SUM(c.word_count) FROM chapters c"
                    " WHERE c.novel_id = n.id), 0) FROM novels n ORDER BY n.created_at, n.name"
                ).fetchall()
            except sqlite3.Error:
                # 老库 chapters 无 word_count 列：降级为书名清单（words=0），
                # 与 candidate_manifest 同口径（清单失败不阻塞）
                src_books = con.execute(
                    "SELECT n.id, n.name, 0 FROM novels n ORDER BY n.created_at, n.name"
                ).fetchall()
            try:
                src_cfgs = [r[0] for r in con.execute(
                    "SELECT name FROM api_configs ORDER BY created_at, name")]
            except sqlite3.Error:
                src_cfgs = []
        finally:
            con.close()
        active = _active_db_path()
        tgt = sqlite3.connect(f"file:{active}?mode=ro", uri=True, timeout=5) \
            if active.exists() else None
        try:
            tgt_book_ids = {r[0] for r in tgt.execute("SELECT id FROM novels")} \
                if tgt else set()
            try:
                tgt_cfgs = {r[0] for r in tgt.execute("SELECT name FROM api_configs")} \
                    if tgt else set()
            except sqlite3.Error:
                tgt_cfgs = set()
        finally:
            if tgt is not None:
                tgt.close()
        books_all = [{"name": str(name), "words": int(w or 0)}
                     for bid, name, w in src_books if bid not in tgt_book_ids]
        configs_all = [str(c) for c in src_cfgs if c not in tgt_cfgs]
        return {"code": 0, "data": {"books": books_all[:GAP_LIST_CAP],
                                    "books_total": len(books_all),
                                    "configs": configs_all[:GAP_LIST_CAP],
                                    "configs_total": len(configs_all)}}
    except sqlite3.Error:
        return {"code": 0, "data": {"books": [], "books_total": 0,
                                    "configs": [], "configs_total": 0}}
    finally:
        shutil.rmtree(staged.parent, ignore_errors=True)


def _staged_copy(src: Path) -> Path | None:
    """源库零接触暂存副本（candidate_manifest 同口径）：WAL 库 checkpoint 后可读。"""
    try:
        from db_lifecycle import _is_wal_mode, copy_sidecars, prepare_staged
    except ImportError:  # pragma: no cover — 同包内导入失败即降级
        return None
    tmpdir = tempfile.mkdtemp(prefix="mig-gaps-")
    staged = Path(tmpdir) / src.name
    copy_sidecars(src, staged)
    if not prepare_staged(staged):
        shutil.rmtree(tmpdir, ignore_errors=True)
        return None
    if not _is_wal_mode(src):
        # 非 WAL 源无需整备副本，直读即可——但保留暂存形态统一出口
        pass
    return staged


@router.get("/retention")
async def retention():
    """待删清单：仅**本次成功带回且搬运完整**的件（无用户动作永不删）。"""
    root = Path(DATA_ROOT)
    # keep 保留窗口随白名单收窄（c-db-version-hardening）失去意义：可删集至多一项，
    # 再套 keep=2 会把唯一可删项也保住＝清理功能死亡。置 0，保留窗口由白名单本身承载。
    # c-carry-candidates-perf：待删判定内含候选扫描（重活）——下放 Worker 线程。
    # 助手迁移未完成/待补迁：三块完成也不进待删（旧源校验通过前不删）。
    stamps = _migrated_stamps()
    if await _assistant_blocks_cleanup():
        stamps = set()
        logger.info("event=migration_retention_blocked_by_assistant")
    items = await asyncio.to_thread(
        deletable_candidates, root, stamps, 0, _active_db_path())
    return {"code": 0, "data": {"items": items, "keep": 0}}


@router.post("/cleanup")
async def cleanup(body: CleanupBody):
    """删除用户勾选的旧库（服务端再次收口：只认待删清单内的名字）。"""
    root = Path(DATA_ROOT)
    stamps = _migrated_stamps()
    if await _assistant_blocks_cleanup():
        stamps = set()
        logger.info("event=migration_cleanup_blocked_by_assistant")
    allowed = await asyncio.to_thread(
        deletable_candidates, root, stamps, 0, _active_db_path())
    allowed = {it["filename"] for it in allowed}
    deleted: list[str] = []
    refused: list[str] = []
    for name in body.filenames:
        if name not in allowed:
            refused.append(name)
            continue
        (deleted if delete_candidate(root, name, _active_db_path()) else refused).append(name)
    logger.info("event=migration_cleanup deleted=%s refused=%s", deleted, refused)
    return {"code": 0, "data": {"deleted": deleted, "refused": refused}}


def _archivable_names(root: Path, active: Path) -> set[str]:
    """归档白名单（c-carry-candidates-perf）：链上且完整带回的候选名，判定单源在后端。

    候选扫描（含链回溯与探活缓存）同盘一次出——整理入口的呈现（chain_carried
    字段）与动作白名单同键，前端 SHALL NOT 各算一套。"""
    chain = trace_carry_chain(root, active)
    items = scan_migration_candidates(root, app_version(), active, chain_map=chain)
    return {it["filename"] for it in items if it.get("chain_carried")}


@router.post("/archive")
async def archive(body: ArchiveBody):
    """归档用户勾选的旧库（c-carry-candidates-perf）：**移动到 `data/archive/`，绝不删除**。

    服务端再次收口：只认「链上且完整带回」白名单内的名字（链外件/断链件/复写件
    一律拒绝——少归档优于误归档）；路径校验在 `db_lifecycle.archive_candidate`
    与删除同源（白名单形状＋resolve 收敛＋非活跃库，归档件带路径分隔天然不可二次
    归档）。归档件退出候选/待删/隔离盘点；文件字节不动，可手工放回原处。"""
    root = Path(DATA_ROOT)
    active = _active_db_path()
    allowed = await asyncio.to_thread(_archivable_names, root, active)
    if await _assistant_blocks_cleanup():
        allowed = set()
        logger.info("event=migration_archive_blocked_by_assistant")
    archived: list[str] = []
    refused: list[str] = []
    for name in body.filenames:
        if name not in allowed:
            refused.append(name)
            continue
        (archived if await asyncio.to_thread(archive_candidate, root, name, active)
         else refused).append(name)
    logger.info("event=migration_archive archived=%s refused=%s", archived, refused)
    return {"code": 0, "data": {"archived": archived, "refused": refused}}


@router.post("/preview")
async def preview(body: StartBody):
    """第 3 步计划的只读预演（与 result 同构 v:1）。"""
    import shutil
    import tempfile

    from db_lifecycle import copy_sidecars, prepare_staged
    from migration.engine import build_plan, precheck

    _validated_source(body.source_filename)
    pc = precheck(Path(DATA_ROOT), body.source_filename, _active_db_path())
    if not pc["ok"]:
        logger.warning("event=migration_precheck_rejected source=%s reason=%s entry=preview",
                       body.source_filename, pc["reason"])
        if pc["reason"] in ("pre_adr_generation", "pre_rename_generation"):
            return {"code": 1, "data": {
                "reason": pc["reason"],
                "message": "这份旧版数据是更早的版本写下的格式，请改用「备份包导入」恢复作品。",
            }}
        raise HTTPException(422, {"message": _precheck_msg(pc["reason"])})

    src = Path(DATA_ROOT) / body.source_filename
    tmpdir = tempfile.mkdtemp(prefix="mig-preview-")
    staged = Path(tmpdir) / body.source_filename
    try:
        copy_sidecars(src, staged)
        prepare_staged(staged)
        plan = build_plan(staged)
        plan["source"] = body.source_filename
        plan["source_version"] = pc.get("source_version")
        plan["legacy_generation"] = pc.get("legacy_generation")
        if plan.get("error"):
            logger.warning("event=migration_preview_failed source=%s error=%s",
                           body.source_filename, plan["error"])
        try:
            import sqlite3 as _sq

            con2 = _sq.connect(f"file:{staged}?mode=ro", uri=True)
            try:
                plan["book_count_source"] = con2.execute(
                    "SELECT COUNT(*) FROM novels").fetchone()[0]
            finally:
                con2.close()
        except _sq.Error:
            plan["book_count_source"] = None
        plan["manifest"] = candidate_manifest(staged)
        return {"code": 0, "data": plan}
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


@router.post("/start")
async def start(body: StartBody):
    """异步启动迁入（立即返回初始快照；进度经 status 轮询）。"""
    import job_runner
    from job_runner import running_kind

    rk = running_kind()
    if rk:
        label = {"backup": "备份", "single": "导出", "download": "下载"}.get(rk, rk)
        logger.warning("event=migration_start_rejected source=%s reason=job_busy running_kind=%s",
                       body.source_filename, rk)
        raise HTTPException(409, {"message": f"已有{label}任务在进行中", "running_kind": rk})
    from migration.engine import precheck

    _validated_source(body.source_filename)
    pc = precheck(Path(DATA_ROOT), body.source_filename, _active_db_path())
    if not pc["ok"]:
        logger.warning("event=migration_precheck_rejected source=%s reason=%s entry=start",
                       body.source_filename, pc["reason"])
        raise HTTPException(422, {"message": _precheck_msg(pc["reason"])})
    assistant_user_id = _assistant_account_id(body.user_id)
    fence_id: str | None = None
    if assistant_user_id:
        from assistant import agent_fence_service as fence_service

        try:
            fence_id = await _acquire_migration_fence(
                assistant_user_id, body.source_filename
            )
        except fence_service.MaintenanceFenceConflictError as exc:
            logger.warning(
                "event=migration_start_rejected source=%s reason=fence_conflict",
                body.source_filename,
            )
            raise HTTPException(
                409,
                {
                    "message": "有维护操作正在进行中，请稍后重试。",
                    "code": "fence_conflict",
                },
            ) from exc

    def _run(payload: dict, user_id: str) -> None:
        """线程体：子进程跑完→读 report→记完成→run_thread 兜 state=done。

        c-migration-hardening：搬运经**一次性子进程**执行（migration.worker）——
        隔离服务进程长龄态与已打开连接（demo 10-21：同代码新进程稳定成功、服务进程
        高概率 disk I/O error）；报告由 JSON 文件回传，粒度进度不再逐表上报（子进程
        边界），state 仍由 run_thread 收口。
        必须 run_thread 包装（与 backup/export._run_backup_thread 同款）——否则
        state 永远停在 running，单飞槽卡死到重启。
        """
        import asyncio
        import json
        import subprocess
        import sys
        import tempfile

        from job_runner import run_thread

        def _frozen_app() -> bool:
            """PyInstaller（sys.frozen）与 Nuitka standalone（__compiled__）判定。

            冻结产物的 bootloader 不认 `-m`：`sys.executable -m migration.worker`
            会重启 GUI 实例而非跑 worker（评审 P1——打包态迁移会直接断）。冻结态
            走进程内；用户桌面无 Docker/VirtioFS，事故根因（ATTACH 抖动）不复现，
            失败诊断插桩仍在。源码/测试态恒子进程。
            """
            return getattr(sys, "frozen", False) or "__compiled__" in globals()

        def _run_worker() -> dict:
            # 进程内分支：①测试开关（MIGRATION_WORKER_INPROCESS=1，仅 conftest 设置：
            # 测试套件共享单库，跨进程并发写制造 I/O error 假红）；②冻结应用（见上）。
            # 子进程路径由 worker 专项单测（独立临时库）覆盖。
            if os.environ.get("MIGRATION_WORKER_INPROCESS") == "1" or _frozen_app():
                from migration.engine import run_migration

                return run_migration(
                    Path(DATA_ROOT), body.source_filename, _active_db_path())
            out_dir = Path(tempfile.mkdtemp(prefix="mig-report-"))
            out = out_dir / "report.json"
            cmd = [sys.executable, "-m", "migration.worker",
                   str(Path(DATA_ROOT)), body.source_filename,
                   str(_active_db_path()), str(out)]
            try:
                proc = subprocess.run(  # noqa: S603 —— 固定参数表，无用户输入拼接
                    cmd,
                    cwd=str(Path(__file__).resolve().parents[1]),
                    capture_output=True, text=True, timeout=_MIGRATION_TIMEOUT_S, check=False,
                )
            except subprocess.TimeoutExpired as e:
                raise RuntimeError(
                    f"迁移子进程超时（{_MIGRATION_TIMEOUT_S}s）：{body.source_filename}") from e
            if not out.exists():
                tail = (proc.stderr or proc.stdout or "")[-800:]
                raise RuntimeError(
                    f"迁移子进程未产出报告（exit={proc.returncode}）：{tail}")
            return json.loads(out.read_text(encoding="utf-8"))

        async def _after_carry(report: dict) -> None:
            # 三块结果先按既有规则落完成记录；助手是同一动作内的后续步骤，
            # 失败只写助手记录，不得回滚/阻塞上面的成功结果。
            await _record_completion(body.source_filename, report)
            try:
                await _run_assistant_after_carry(
                    account_id=assistant_user_id,
                    source_filename=body.source_filename,
                    report=report,
                )
            except Exception:  # noqa: BLE001 — 助手集成异常不影响三块任务完成
                logger.exception(
                    "event=assistant_migration_after_carry_error source=%s",
                    body.source_filename,
                )
            job_runner.set_job(report=report)

        def _body() -> None:
            # c-upgrade-log：run_thread 兜底只把 str(e) 吞进 state=error、零落日志
            # ——堆栈必须在重抛前经 migration logger 落双档，否则无法定位。
            try:
                report = _run_worker()
                job_runner.set_job(report=report)
                if report.get("status") == "ok":
                    # 三块成功后，在父进程同一任务线程里推进助手 importer（async
                    # SQLAlchemy 不走旧迁移子进程）。助手失败不冒泡到 job state。
                    asyncio.run(_after_carry(report))
            except Exception:
                logger.exception("event=migration_job_error source=%s", body.source_filename)
                raise
            finally:
                asyncio.run(_release_migration_fence(fence_id))

        run_thread(_body)

    try:
        started = job_runner.start("migration", _run, "local",
                                   target=body.source_filename,
                                   report=None, progress=None)
    except BaseException:
        await _release_migration_fence(fence_id)
        raise
    if started is None:
        await _release_migration_fence(fence_id)
        logger.warning("event=migration_start_rejected source=%s reason=job_busy running_kind=%s",
                       body.source_filename, running_kind())
        raise HTTPException(409, {"message": "已有任务在进行中", "running_kind": running_kind()})
    started["assistant_migration"] = await _read_assistant_summary(
        user_id=assistant_user_id,
        legacy_db_filenames=[body.source_filename],
        include_records=False,
    )
    return {"code": 0, "data": started}


@router.get("/status")
async def status(user_id: str | None = Query(default=None)):
    """job_runner.status()＋按账号的助手迁移最新状态（永久读取，重启后仍在）。"""
    import job_runner

    data = job_runner.status()
    summary = await _read_assistant_summary(
        user_id=_assistant_account_id(user_id),
        include_records=False,
    )
    live = data.get("assistant_migration") if isinstance(data, dict) else None
    if isinstance(live, dict):
        live_latest = live.get("latest")
        latest = summary.get("latest")
        if (
            isinstance(live_latest, dict)
            and isinstance(latest, dict)
            and live_latest.get("id")
            and live_latest.get("id") == latest.get("id")
            and live.get("import_report") is not None
        ):
            summary["import_report"] = live["import_report"]
    if isinstance(data, dict):
        data["assistant_migration"] = summary
    return {"code": 0, "data": data}


@router.get("/assistant")
async def assistant_history(user_id: str | None = Query(default=None)):
    """助手迁移告知/结果/历次记录（只读；按账号永久可读，不是迁移触发入口）。

    不受 ``migration.snoozed`` / ``migration.receipt_acked`` / dismissed 影响；
    没有记录时 ``state=not_migrated``（不伪造成功），并同时返回旧源探测。
    """
    return {"code": 0, "data": await _read_assistant_summary(
        user_id=_assistant_account_id(user_id),
        include_records=True,
    )}


@router.get("/diagnostics")
async def diagnostics():
    """迁移诊断包（c-migration-hardening）：迁移状态/报告＋日志尾部打包下载。

    用户机器上没有外援——失败时一键带回现场（报告 JSON＋upgrade/app 日志尾），
    替代「请描述问题」；失败卡上的「导出诊断包」即调此口。
    """
    import io
    import zipfile

    from fastapi.responses import Response

    def _tail(path: Path, limit: int = 200_000) -> str:
        try:
            return path.read_bytes()[-limit:].decode("utf-8", "replace")
        except OSError:
            return ""

    logs = Path(DATA_ROOT) / "logs"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        import job_runner

        z.writestr("migration-status.json",
                   json.dumps(job_runner.status(), ensure_ascii=False, default=str))
        last = _app_meta_value("migration.last")
        if last:
            z.writestr("migration-last.json", str(last))
        z.writestr("upgrade.log.tail", _tail(logs / "upgrade.log"))
        z.writestr("app.log.tail", _tail(logs / "app.log"))
    ts = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    return Response(
        content=buf.getvalue(),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="migration-diagnostics-{ts}.zip"'},
    )


@router.post("/dismiss")
async def dismiss(body: DismissBody):
    """「本版不再提醒」（稍后带）——snoozed 键绑候选身份指纹（源数据变化自动重开）。

    旧 `migration.dismissed`（永久静默）语义退役：本端点自 c-lossless-upgrade 起
    改写 SNOOZE_KEY；旧键不再被读取抑制（存量用户不被永久静默）。
    """
    from db_lifecycle import validate_candidate_filename

    # allow_sentinel：哨兵候选可 snooze（c-sentinel-carry-gate——迁入链放行哨兵）
    p = validate_candidate_filename(Path(DATA_ROOT), body.filename, _active_db_path(),
                                    allow_sentinel=True)
    if p is None or not p.exists():
        return {"code": 1, "msg": "文件不存在"}
    await _set_app_meta(SNOOZE_KEY, candidate_stamp_hash(body.filename, p))
    return {"code": 0}


@router.post("/receipt-ack")
async def receipt_ack(body: DismissBody):
    """完成回执「收起」（c-carry-receipt-ack）——持久化已阅态。

    用户报修：完成提示条点 × 后刷新即复现（原实现只改组件内 state）。× 语义改为
    「收起并记住」：写 RECEIPT_ACK_KEY（绑候选 stamp），candidates 据此置
    receipt_acked，前端不再渲染完成行；下次打开也不复现。数据件变化＝新一次迁移，
    指纹对拍不命中，回执重开。校验/存储纪律与 /dismiss 同源（白名单 + app_meta）。
    """
    from db_lifecycle import validate_candidate_filename

    p = validate_candidate_filename(Path(DATA_ROOT), body.filename, _active_db_path(),
                                    allow_sentinel=True)
    if p is None or not p.exists():
        return {"code": 1, "msg": "文件不存在"}
    await _set_app_meta(RECEIPT_ACK_KEY, candidate_stamp_hash(body.filename, p))
    return {"code": 0}


@router.post("/staging-sweep")
async def staging_sweep():
    """清理 `migration-staging/*` 残留（硬杀/断电遗留；启动期同源调用）。"""
    return {"code": 0, "data": {"removed": clean_stale_staging(Path(DATA_ROOT))}}


def _precheck_msg(reason: str) -> str:
    return {
        "source_missing": "旧库文件不存在，请重新检测",
        "source_is_active_db": "不能迁移当前正在使用的库",
        "disk_full": "磁盘空间不足（需约旧数据体积两倍），请先清理后重试",
        "source_unreadable": "旧库文件无法读取",
        "source_busy": "旧版数据正在被另一个程序写入，请先关闭旧版本应用再试",
        "pre_rename_generation": "这份旧版数据是更早的版本写下的格式，请改用「备份包导入」恢复作品",
    }.get(reason, reason)


async def _set_app_meta(key: str, value: str) -> None:
    """写侧统一入口：直连写＋回读校验（见 _set_app_meta_sync——不走连接池）。"""
    import asyncio

    await asyncio.to_thread(_set_app_meta_sync, key, value)


async def _record_completion(source_filename: str, report: dict) -> None:
    """完成记录：`migration.last`（幂等/重开判定）＋`migration.history`（cleanup 白名单）。

    source_stamp 记**内容哈希**形态（c-carry-completion-robust）：mtime/size 指纹在
    不可靠文件系统（Docker Desktop virtiofs）上随触碰漂移——demo 栈实锤：迁移时刻
    的 mtime 指纹事后对不上，「已迁移」状态失效、告知卡每次首页复弹。哈希只随
    数据字节变化；旧 mtime 形态记录仍经 stamp/stamp_legacy 兼容对拍。"""
    src = Path(DATA_ROOT) / source_filename
    stamp = candidate_stamp_hash(source_filename, src)
    payload = {"source_filename": source_filename, "source_stamp": stamp,
               "source_version": report.get("source_version"),
               "legacy_generation": report.get("legacy_generation"),
               "book_count_migrated": report.get("book_count_migrated"),
               "finished_at": datetime.now(UTC).isoformat(), "report": report}
    await _set_app_meta("migration.last", json.dumps(payload, ensure_ascii=False))
    await _set_app_meta(SNOOZE_KEY, "")
    await _set_app_meta("migration.dismissed", "")  # 旧键清废（不再参与抑制）
    # 完成行以持久化成功为前提（评审 P2）：migration.last 写库失败时此行不落——
    # upgrade.log 不得在没写进完成记录时谎报已完成。
    logger.info("event=migration_completed source=%s stamp=%s source_version=%s books=%s",
                source_filename, stamp, report.get("source_version"),
                report.get("book_count_migrated"))
    raw = _app_meta_value(HISTORY_KEY)
    history: list[dict] = []
    if raw:
        try:
            loaded = json.loads(raw)
            if isinstance(loaded, list):
                history = [it for it in loaded if isinstance(it, dict)]
        except json.JSONDecodeError:
            history = []
    history = [it for it in history if it.get("source_stamp") != stamp]
    skipped = report.get("tables_skipped") or report.get("skipped") or []
    fk = report.get("fk_violations") or []
    excluded_names = sorted(manifest_table_names(report.get("excluded")))
    history.append({
        **{k: payload[k] for k in
           ("source_filename", "source_stamp", "source_version",
            "legacy_generation", "book_count_migrated", "finished_at")},
        # 完整性字段（c-db-version-hardening）：cleanup 白名单据此拒绝半途搬运的源；
        # present＝源书在场数（c-carry-retry-complete——完整判定按在场不按本次插入）
        "book_count_source": report.get("book_count_source"),
        "book_count_present": report.get("book_count_present"),
        "tables_skipped": len(skipped) if isinstance(skipped, list) else skipped,
        # 已登记排除项明细（旧助手源表/FTS 派生结构；非 skipped、非损失），
        # 供历史审计与后续同源判定复用；旧 history 条目无此字段仍兼容。
        "excluded_tables": excluded_names,
        "fk_violations": len(fk) if isinstance(fk, list) else fk,
    })
    await _set_app_meta(HISTORY_KEY, json.dumps(history[-HISTORY_LIMIT:], ensure_ascii=False))
    # carry 完成后清官方基线派生知识（版权合规）：新版本 DB 启动时是空的，
    # 旧库刚搬进来——不能等下一次重启。失败只留痕，boot/读面会重试。
    try:
        from kb.revocation import revoke_official_baseline

        rv = await revoke_official_baseline(force=True)
        logger.info("event=kb_revocation_after_carry status=%s counts=%s",
                    rv.get("status"), rv)
    except Exception as e:  # noqa: BLE001 — 清理失败不阻断迁移完成记录
        logger.warning("event=kb_revocation_after_carry_failed error=%s", e)
    # v0.47.5：carry 完成后清三本书的用户拆书「世界/角色」（同源合规）。
    try:
        from kb.world_char_purge import purge_withdrawn_world_char

        wc = await purge_withdrawn_world_char(force=True)
        logger.info("event=kb_world_char_after_carry status=%s counts=%s",
                    wc.get("status"), wc)
    except Exception as e:  # noqa: BLE001 — 清理失败不阻断迁移完成记录
        logger.warning("event=kb_world_char_after_carry_failed error=%s", e)
    # carry 完成后才回填旧导入书：启动期空库不落 marker，不能等下一次重启。
    try:
        from novels.import_backfill import backfill_import_origin_v1

        bf = await backfill_import_origin_v1(force=True)
        if not bf.get("skipped"):
            logger.info("event=import_backfill_after_carry books=%s chapters=%s",
                        bf.get("books"), bf.get("chapters"))
    except Exception as e:  # noqa: BLE001 — 回填失败不阻断迁移完成记录
        logger.warning("event=import_backfill_failed error=%s", e)
