# backend/main.py
"""Awesome Novel — C/S 架构本地服务"""

import json
import logging
import os
from contextlib import asynccontextmanager
from datetime import datetime

from logging_setup import setup_logging

# backend-logging（D3）：文件日志单点初始化，必须早于业务 import——任何 router
# 导入期崩溃的 traceback 由 uvicorn error logger 打出时文件 handler 已在位
# （2026-10-06「uvicorn.log 空＝导入期死」判据）。打包态壳层已在起 uvicorn 前预挂，
# 此处幂等重入。AINOVEL_LOG_OFF=1 时跳过（conftest 全局设置）。
setup_logging()

from fastapi import FastAPI
from fastapi.encoders import jsonable_encoder
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import select
from sqlalchemy.exc import OperationalError, SQLAlchemyError

import brand
import models  # noqa: F401
from api_configs.router import router as api_configs_router
from archive.dossier_router import book_router as dossier_book_router
from archive.dossier_router import router as dossier_router
from archive.reconcile_router import router as reconcile_router
from archive.router import archives_router
from archive.router import router as archive_router
from assistant.agent_sync_command_router import router as assistant_sync_command_router
from assistant.agent_sync_router import router as assistant_sync_router
from assistant.router import router as assistant_router

# License 本地验证
from auth_local.account_router import router as account_router
from auth_local.router import router as auth_local_router
from backup.router import router as backup_router
from chapters.ai_cast import router as chapter_cast_router
from chapters.ai_draft import router as chapters_ai_draft_router
from chapters.ai_plan import router as chapter_ai_plan_router
from chapters.ai_plot import router as chapter_plot_router
from chapters.router import router as chapters_router
from chapters.versions import router as chapters_versions_router
from db import Base, async_session, engine
from deconstruct.router import router as deconstruct_router  # c-deconstruct-book
from genres.router import router as genres_router
from image_assets.router import router as image_assets_router
from kb.router import router as kb_router
from library.router import router as character_library_router
from manuscript.router import router as manuscript_router
from models.user import User
from novels.book_knowledge_router import router as book_knowledge_router
from novels.events_router import router as events_router
from novels.router import ai_router
from novels.router import router as novels_router
from prompt.router import book_router as prompt_book_router
from prompt.router import router as prompt_router
from prompt_pack.router import router as prompt_pack_router  # c-prompt-pack-client
from prompts import PromptPackMissing  # c-prompt-pack-client
from settings.book_prefs_router import router as book_prefs_router
from settings.characters_router import router as characters_router
from settings.hooks_router import router as hooks_router
from settings.import_notice_router import router as import_notice_router
from settings.router import router as settings_router
from settings.status import router as settings_status_router
from story.router import router as story_router
from update_check import router as update_check_router
from volumes.ai_plan import router as volume_ai_plan_router
from volumes.pacing_ai import router as volume_pacing_ai_router
from volumes.pacing_router import router as volume_pacing_router
from workflow.router import backfill_router as workflow_backfill_router
from workflow.router import router as workflow_router
from write.ai_check import router as ai_check_router
from write.plot_sim import router as plot_sim_router
from write.router import router as write_router
from write.router import scan_router as write_scan_router
from write.seam_refill import router as seam_refill_router
from zhuque.router import check_router as zhuque_check_router
from zhuque.router import config_router as zhuque_config_router
from zhuque.router import result_router as zhuque_result_router


async def stamp_current_library(schema_fp: str) -> None:
    """把 schema 指纹与版本/组件快照写入当前库 app_meta（库自证来源）。

    c-db-version-hardening：失败 MUST 记 error 日志（含库路径与异常摘要）且 MUST NOT
    静默——下次启动该库会因 schema_id 缺失被判 mismatch 改名（书架空），日志里必须
    留得住这条前因。失败不阻断启动。"""
    from db_lifecycle import SCHEMA_ID_KEY, version_stamp_payload
    from models.app_meta import AppMeta

    try:
        async with async_session() as session:
            existing = await session.get(AppMeta, SCHEMA_ID_KEY)
            if existing is None:
                session.add(AppMeta(key=SCHEMA_ID_KEY, value=schema_fp))
            elif existing.value != schema_fp:
                existing.value = schema_fp
            for _k, _v in version_stamp_payload().items():
                _row = await session.get(AppMeta, _k)
                if _row is None:
                    session.add(AppMeta(key=_k, value=_v))
                elif _row.value != _v:
                    _row.value = _v
            await session.commit()
    except SQLAlchemyError as e:
        _logger = logging.getLogger("uvicorn.error")
        _logger.error(
            "event=app.stamp result=fail db=%s error=%s hint=库指纹/版本快照未写入，下次启动可能按 mismatch 分流",
            os.environ.get("DATA_ROOT", "./data"), e,
        )


async def resume_account_cleanups_on_startup() -> list[dict]:
    """启动续清显式 deleted 账号的助手数据（c-agent-runtime-sqlite 3.7）。

    在 ``create_all`` 之后调用；旧库缺 ``agent_account_states`` 等新表时安全
    降级（记 warning 返回空列表），绝不阻塞写作主链启动。单个账号清理失败
    由 account service 置 ``failed`` 持久化，下次启动/重试继续。
    """
    try:
        from assistant.agent_account_service import resume_deleted_cleanups

        async with async_session() as session:
            results = await resume_deleted_cleanups(session)
            await session.commit()
    except Exception as exc:  # noqa: BLE001 — 旧库缺新表/DB 暂不可用不挡启动
        logging.getLogger("uvicorn.error").warning(
            "agent account deleted cleanup resume skipped: %s", exc
        )
        return []
    return [result.to_dict() for result in results]


@asynccontextmanager
async def lifespan(app: FastAPI):
    # ── 库文件版本治理（c-db-per-version）：先于任何 engine 连接 ──────────
    # 首启状态机（novel-v{本机版本}.db）：不存在或空壳→空库（create_all 兜底）；
    # 指纹匹配→current；指纹不符且可读→改名 .mismatch-<stamp>（可作候选带回）；
    # 不可读→.corrupt 隔离（只读可见）。**没有**代内补列路径（不再对既有库 DDL）。
    # 旧版数据的带路由 migration 端点（候选扫描）；数据目录里的 staging 残留同批清。
    import logging as _logging
    from pathlib import Path

    from config import DATABASE_URL
    from db_lifecycle import (
        clean_stale_staging,
        compute_schema_fingerprint,
    )

    _log = _logging.getLogger("uvicorn.error")
    # 工具契约启动校验（c-agent-native-tools）：注册表与契约双向对拍；
    # 缺契约/孤儿/空字段 fail loud，不带着半套契约面启动。
    from assistant.tool_contracts import validate_tool_contracts

    _contract_errs = validate_tool_contracts()
    if _contract_errs:
        raise RuntimeError("工具契约校验失败：" + "；".join(_contract_errs))
    # 工具策略启动校验（c-agent-policy-approval 1.3）：注册表 × 策略表 × 页签域
    # 双向对拍；缺声明/表外引用/重复冲突/空 thread 可解析到域等 fail loud。
    from assistant.agent_policy import validate_tool_policy_matrix

    _policy_errs = validate_tool_policy_matrix()
    if _policy_errs:
        raise RuntimeError("工具策略矩阵校验失败：" + "；".join(_policy_errs))
    _schema_fp = compute_schema_fingerprint(Base.metadata)
    _db_path = Path(DATABASE_URL.split("///")[-1])
    from db_lifecycle import boot_lifecycle as _boot_lifecycle

    _boot = _boot_lifecycle(_db_path, Base.metadata, _schema_fp)
    _boot_kind = _boot["boot"]
    _log.info("db_lifecycle boot=%s db=%s", _boot_kind, _db_path.name)
    if _boot_kind in ("quarantined_new", "mismatch_renamed"):
        _log.warning("db_lifecycle relocated=%s kind=%s", _boot.get("quarantined_to")
                     or _boot.get("renamed_to"), _boot_kind)
    elif _boot_kind in ("quarantine_failed", "mismatch_rename_failed"):
        _log.error("db_lifecycle 改名失败（文件原位保留，应用继续启动）：%s", _db_path.name)
    _stale = clean_stale_staging(_db_path.parent)
    if _stale:
        _log.info("db_lifecycle: cleaned %d stale staging dir(s)", _stale)

    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
    except SQLAlchemyError as e:
        import logging

        logging.getLogger("uvicorn.error").warning("Failed to create tables: %s", e)

    # ── 助手账号 deleted 续清（c-agent-runtime-sqlite 3.7）──────────────
    # 新表 create_all 后、其它启动钩子前：显式 deleted 且 pending/failed 的
    # 账号先续清，防旧数据被后续迁移/同步重新带入；旧库缺表由 helper 安全降级。
    _account_cleanup_resumed = await resume_account_cleanups_on_startup()
    if _account_cleanup_resumed:
        _log.info(
            "agent account deleted cleanup resumed: %s",
            [
                {
                    "user_id": item.get("user_id"),
                    "cleanup_status": item.get("cleanup_status"),
                    "cleanup_attempts": item.get("cleanup_attempts"),
                }
                for item in _account_cleanup_resumed
            ],
        )

    # ── 决策档案迁移：旧 decisions/*.jsonl → SQLite book_decisions（c-agent-decision-archive）──
    # 一次性＋幂等（按 id 去重；成功文件改名 .jsonl.migrated 归档）＋fail-soft。
    try:
        from assistant.memory import migrate_book_decisions

        _dmig = await migrate_book_decisions()
        if _dmig.get("migrated") or _dmig.get("failed"):
            _log.info(
                "book decision migration: migrated=%s skipped=%s failed=%s",
                _dmig.get("migrated"), _dmig.get("skipped"), _dmig.get("failed"),
            )
    except Exception as _e:  # noqa: BLE001 — 迁移失败不挡启动（下次启动重试）
        _log.warning("book decision migration failed: %s", _e)

    # ── 工具产物采纳分类修复：旧版把 genre.core_promise 卡误判 read_only ──
    try:
        from assistant.agent_artifact_service import (
            repair_core_promise_readonly_artifacts,
        )

        _repaired = await repair_core_promise_readonly_artifacts()
        if _repaired:
            _log.info("repaired historical genre.core_promise artifacts: %s", _repaired)
    except Exception as _e:  # noqa: BLE001 — 修复失败不挡启动（下次启动重试）
        _log.warning("repair core_promise artifacts failed: %s", _e)

    # ── 旧导入书回填（c-import-direct）：只补 origin/import_kind，不改 status ──
    try:
        from novels.import_backfill import backfill_import_origin_v1

        _bf = await backfill_import_origin_v1()
        if not _bf.get("skipped"):
            _log.info("import backfill: books=%s chapters=%s", _bf.get("books"), _bf.get("chapters"))
    except Exception as _e:  # noqa: BLE001 — 回填失败不挡启动（下次启动重试）
        _log.warning("import backfill failed: %s", _e)
    try:
        from novels.import_backfill import cleanup_expired_import_sessions

        _n = await cleanup_expired_import_sessions()
        if _n:
            _log.info("import sessions: cleaned %d expired", _n)
    except Exception as _e:  # noqa: BLE001
        _log.warning("import session cleanup failed: %s", _e)

    # ── 章档（c-chapter-dossier）：启动 sweep 悬空提取 job ＋ 存量收尾 pending 迁移 ──
    try:
        from archive.dossier import sweep_stuck_jobs

        _swept = await sweep_stuck_jobs()
        if _swept:
            _log.info("dossier: swept %d interrupted extraction job(s)", _swept)
    except Exception as _e:  # noqa: BLE001 — sweep 失败不挡启动
        _log.warning("dossier sweep failed: %s", _e)
    # ── 写作能力包（c-prompt-pack-client）：启动补偿同步（未装/档位不符才动） ──
    try:
        from prompt_pack.sync import maybe_after_auth

        maybe_after_auth()
    except Exception as _pe:  # noqa: BLE001 — 包同步失败不挡启动
        _log.warning("prompt-pack sync failed: %s", _pe)
    try:
        from archive.reconcile import migrate_legacy_pending

        _mig = await migrate_legacy_pending()
        if _mig.get("migrated") or _mig.get("char_states_rejected"):
            _log.info("dossier: legacy reconcile migrated=%(migrated)s rejected=%(char_states_rejected)s", _mig)
    except Exception as _e:  # noqa: BLE001 — 迁移失败不挡启动（下次启动重试）
        _log.warning("dossier legacy migration failed: %s", _e)

    # ── 库卡 legacy 头像字节搬迁（c-kb-character-migration 刀2c ③）：
    #    CharacterLibraryBlob → kb_entry_blobs（entry id 键）；搬成功的旧行删除；
    #    失败不挡启动（头像 union 读兜底，下次启动重试） ──
    try:
        from kb.blob_migration import migrate_library_blobs_v1

        _lbm = await migrate_library_blobs_v1()
        if _lbm.get("migrated") or _lbm.get("removed"):
            _log.info(
                "library blobs: migrated=%s skipped=%s orphaned=%s removed=%s",
                _lbm.get("migrated"), _lbm.get("skipped"),
                _lbm.get("orphaned"), _lbm.get("removed"),
            )
    except Exception as _e:  # noqa: BLE001 — 搬迁失败不挡启动
        _log.warning("library blob migration failed: %s", _e)

    # ── 知识 v2 迁移（c-kb-knowledge-v2）：kb_entries 加列＋实例表 ──
    try:
        from kb.knowledge_migration import migrate_kb_knowledge_v2

        _kvm = await migrate_kb_knowledge_v2()
        if _kvm.get("ddl") or _kvm.get("instances"):
            _log.info("kb knowledge v2: ddl=%(ddl)s instances=%(instances)s", _kvm)
    except Exception as _e:  # noqa: BLE001 — 迁移失败不挡启动（下次重试）
        _log.warning("kb knowledge v2 migration failed: %s", _e)

    # ── auto 库 enabled 自愈（批3 潜伏：生成漏传 → 书内启用链对 auto 库全断） ──
    try:
        from kb.blob_migration import heal_auto_libraries_v1

        _healed = await heal_auto_libraries_v1()
        if _healed:
            _log.info("kb auto libraries healed: enabled=%s", _healed)
    except Exception as _e:  # noqa: BLE001 — 自愈失败不挡启动（下次启动重试）
        _log.warning("kb auto library heal failed: %s", _e)

    # ── 官方基线接回过渡（c-kb-baseline-reconnect）：一次性清 retired 戳——
    #    必须先于撤回钩子执行（先解锁再收窄清理）；幂等，无 retired 戳＝零动作 ──
    try:
        from kb.revocation import ensure_reconnected

        await ensure_reconnected()
    except Exception as _e:  # noqa: BLE001 — 过渡失败不挡启动（下次启动重试）
        _log.warning("kb baseline reconnect transition failed: %s", _e)

    # ── 官方基线撤回清理（2026-11-11 版权合规；c-kb-baseline-reconnect 起收窄为
    #    只清低于接回版本的行）：保留用户拆书；失败不挡启动，下次启动/读面重试 ──
    try:
        from kb.revocation import revoke_official_baseline

        _revoked = await revoke_official_baseline()
        if _revoked.get("status") == "revoked":
            _log.info("kb baseline revoked: %s", _revoked)
    except Exception as _e:  # noqa: BLE001 — 清理失败不挡启动
        _log.warning("kb baseline revocation failed: %s", _e)

    # ── v0.47.5：撤回三本书的用户拆书「世界设定/角色设定」（同源合规） ──
    try:
        from kb.world_char_purge import purge_withdrawn_world_char

        _wc = await purge_withdrawn_world_char()
        if _wc.get("status") == "purged":
            _log.info("kb world/char purged: %s", _wc)
    except Exception as _e:  # noqa: BLE001 — 清理失败不挡启动
        _log.warning("kb world/char purge failed: %s", _e)

    # ── 基线知识包同步（c-kb-baseline 批A）：启动补偿，纯 CDN 不要求登录态；
    #    后台任务执行不挡启动，失败静默可重试（未就绪＝写法块不出现） ──
    try:
        from kb.baseline import schedule_sync

        schedule_sync()
    except Exception as _e:  # noqa: BLE001 — 挂接失败不挡启动
        _log.warning("kb baseline sync schedule failed: %s", _e)

    # ── 基线知识包会话内周期复查（c-kb-baseline-periodic-recheck）：常驻应用
    #    不必等下次启动才吃到 CDN 新版；静默，失败分钟级重试，同测试闸 ──
    try:
        from kb.baseline import schedule_periodic_recheck

        schedule_periodic_recheck()
    except Exception as _e:  # noqa: BLE001 — 挂接失败不挡启动
        _log.warning("kb baseline periodic recheck schedule failed: %s", _e)

    # ── 知识树同步（c-kb-tree-cdn）：树是 CDN 数据不是包内资产——启动补偿拉
    #    knowledge/tree；KB_TREE_SYNC=0 关；失败静默（空树＝总结/提炼明确不可用） ──
    try:
        from kb.tree_sync import schedule_sync as schedule_tree_sync

        schedule_tree_sync()
    except Exception as _e:  # noqa: BLE001 — 挂接失败不挡启动
        _log.warning("kb tree sync schedule failed: %s", _e)

    # ── 知识整理启动钩（c-kb-organize）：僵尸 running sweep＋runs 保留＋>7 天题材整理 ──
    try:
        from kb.organize import startup_sweep_and_maybe_run

        _org = await startup_sweep_and_maybe_run()
        if _org.get("swept") or _org.get("triggered"):
            _log.info("kb organize startup: swept=%s genres=%s triggered=%s",
                      _org.get("swept"), _org.get("genres"), _org.get("triggered"))
    except Exception as _e:  # noqa: BLE001 — 失败不挡启动（下次启动重试）
        _log.warning("kb organize startup failed: %s", _e)

    # ── 知识总结启动钩（c-kb-summarize）：ensure 两表＋parent_id 列＋素材积压 ≥5 自动总结 ──
    try:
        from auth_local.service import get_local_config
        from kb.summarize import maybe_auto_summarize

        _cfg = get_local_config()
        _sm_uid = (_cfg.get("username") or "") or None
        if _sm_uid:
            _sm = await maybe_auto_summarize(user_id=_sm_uid)
            if _sm:
                _log.info("kb summarize auto triggered: genres=%s", _sm)
    except Exception as _e:  # noqa: BLE001 — 失败不挡启动（下次启动重试）
        _log.warning("kb summarize startup failed: %s", _e)

    # ── 预置题材播种（#453 重写 lifespan 时被误删，2026-09-21 补回）──────────
    # 两个都是幂等（只插缺失、不覆盖用户改动）；缺了它们**新建库的题材目录是空的**：
    # GET /genres/candidates 返回空 → 题材面板的预置词条 PUT 会 400「未知的候选词汇」，
    # 题材这一步直接确认不了（老库因为历史已播种而看不见这个问题）。
    try:
        from genres.service import ensure_seed_genres

        await ensure_seed_genres()
    except Exception as e:  # noqa: BLE001 —— 播种失败不阻断启动
        import logging

        logging.getLogger("uvicorn.error").warning("Genre seed failed: %s", e)

    try:
        from genres.novel_genre_service import ensure_seed_genre_vocab

        await ensure_seed_genre_vocab()
    except Exception as e:  # noqa: BLE001
        import logging

        logging.getLogger("uvicorn.error").warning("Genre vocab seed failed: %s", e)

    # ── 知识提炼任务 stale 回收（评审 P1：进程重启把 queued/running 卡死＝题材永久 409）──
    # 应用重启＝上次的执行体必死（asyncio task 不跨进程），启动时统一落 failed；
    # 「应用重启中断」是诚实账（材料原样留在「其他」，重提即可）。
    try:
        from kb.refine_task import sweep_stale_on_boot

        await sweep_stale_on_boot()
    except Exception as e:  # noqa: BLE001 —— 回收失败不阻断启动（下次启动重试）
        import logging

        logging.getLogger("uvicorn.error").warning("Refine task sweep failed: %s", e)

    # ── 当前库打戳：schema 指纹 ＋ 本机版本/组件快照（库自证来源） ───────────
    await stamp_current_library(_schema_fp)

    # ── API Key 加密钥匙初始化（key-crypto-selfcontained）─────────────────
    # 钥匙存 app_meta 行（库自包含：搬库/备份/恢复随行）；旧 .fernet_key 文件
    # 仅首启迁移期一次性读取（合法→原样抄库零重加密；非法→新钥匙＋warning），
    # 迁移后文件保留为只读遗留（同机新旧版本混跑/回滚安全）。必须在
    # config.json→User 与 migrate_user_configs（内含 encrypt_api_key）之前、
    # 任何 AI 加解密之前——失败即快速失败（不静默降级）。
    from api_configs.crypto import init_crypto

    async with async_session() as _crypto_session:
        await init_crypto(_crypto_session)

    # ── 图像资产签名密钥 + 过期候选/撤销残留清扫（c-cover-avatar）────────
    # 必须在服务任何请求之前完成：签名 URL 的 GET 读取路径不允许懒建密钥。
    try:
        from image_assets.service import initialize_image_assets

        async with async_session() as _img_session:
            await initialize_image_assets(_img_session)
    except Exception as _e:  # noqa: BLE001 — 图像功能失败不挡写作主链启动
        _log.error("image assets init failed: %s", _e)

    # ── 图像生成 dispatcher（c-image-generation）：独立于写作 job_runner 单飞槽 ──
    try:
        from image_assets.dispatcher import start_dispatcher

        start_dispatcher()
    except Exception as _e:  # noqa: BLE001 — 调度启动失败不挡启动，下次重启 sweep 收敛
        _log.warning("image dispatcher start failed: %s", _e)

    # ── Migrate config.json → User table ────────────────────────────
    # 身份识别统一用 S端 用户标识：users.username 是 S端 主键，C端 User.id /
    # projects.user_id 等均取该标识（即 user_id = S端 用户名），不引入第二套
    # UUID 用户标识。root_path 按 slug 组织、与 user_id 无关，故无身份迁移需求。
    try:
        cfg_path = os.path.join(os.environ.get("DATA_ROOT", "./data"), "config.json")
        if os.path.exists(cfg_path):
            with open(cfg_path, "r", encoding="utf-8") as f:
                cfg = json.load(f)
            if cfg:
                async with async_session() as session:
                    result = await session.execute(select(User).limit(1))
                    user = result.scalar_one_or_none()
                    if user:
                        changed = False
                        for field in [
                            "api_key",
                            "api_base_url",
                            "api_model",
                            "token",
                            "pc_hash",
                            "pc_name",
                            "server_api",
                        ]:
                            if cfg.get(field):
                                setattr(user, field, cfg[field])
                                changed = True
                        # Map legacy license fields
                        if cfg.get("tier") and not user.plan:
                            user.plan = cfg["tier"]
                            changed = True
                        if cfg.get("expires_at") and not user.subscription_expires_at:
                            try:
                                from datetime import date

                                user.subscription_expires_at = date.fromisoformat(
                                    cfg["expires_at"][:10]
                                )
                                changed = True
                            except ValueError:
                                pass
                        if cfg.get("last_login_at") and not user.activated_at:
                            try:
                                user.activated_at = datetime.fromisoformat(
                                    cfg["last_login_at"]
                                )
                                changed = True
                            except ValueError:
                                pass
                        if changed:
                            await session.commit()
            # 不再清空 config.json —— 它是 C端 OAuth 会话的落盘处
            # （token / username / pc_hash），清空会导致每次启动都要重新登录。
    except Exception as e:
        import logging

        logging.getLogger("uvicorn.error").warning("Config migration failed: %s", e)

    # ── Migrate User old fields → ApiConfig ──────────────────────────
    try:
        from api_configs.service import migrate_user_configs

        async with async_session() as session:
            await migrate_user_configs(session)
    except Exception as e:
        import logging

        logging.getLogger("uvicorn.error").warning("ApiConfig migration failed: %s", e)

    # ── 拆书（c-deconstruct-book）：常驻串行 dispatcher（自带启动 sweep）─────
    # 独立于 job_runner 全局单飞槽（备份/成稿下载共用该槽，拆解不得锁死它们）。
    try:
        from deconstruct.dispatcher import start_dispatcher

        start_dispatcher()
    except Exception as _e:  # noqa: BLE001 — 调度启动失败不挡启动（续拆入口可再拉起）
        _log.warning("deconstruct dispatcher start failed: %s", _e)

    # ── FTS5 派生索引启动门禁（db-generation 3.3）──────────────────────
    # 目标库不通过通用搬运复制 FTS 虚表/shadow/触发器；启动/升级后若目标
    # 已有 FTS5 虚表但没有就绪状态（新版本新增/迁移完成），按目标虚表全量
    # 重建一次。放在启动钩最后：未来版本的 FTS schema 初始化若在同段执行，
    # 也能被这里覆盖。失败只记状态并让检索门禁拦住旧结果，不阻塞启动。
    try:
        import asyncio as _asyncio

        from migration.fts_index import maybe_rebuild_derived_indexes_on_startup

        _fts_state = await _asyncio.to_thread(
            maybe_rebuild_derived_indexes_on_startup, _db_path
        )
        if _fts_state.get("status") not in (None, "not_applicable", "ready"):
            _log.info(
                "fts derived index: status=%s generation=%s rebuilt=%s failed=%s error=%s",
                _fts_state.get("status"), _fts_state.get("generation"),
                _fts_state.get("rebuilt"), _fts_state.get("failed"),
                _fts_state.get("error"),
            )
    except Exception as _e:  # noqa: BLE001 — 索引重建失败不挡启动
        _log.warning("fts derived index startup failed: %s", _e)

    _agent_stop = None
    _agent_task = None
    # 生产/桌面应用默认启用；测试（conftest）置 0 以免共享测试库被 daemon 抢跑。
    if os.environ.get("AGENT_RUNTIME_BOOTSTRAP", "1") != "0":
        # ── v2 agent 启动清理 + 常驻 worker（c-agent-runtime-sqlite 2.1/2.3）──────
        # 必须成对且先清理后启动：上次进程遗留的 active run/审批/queued inbox 若不先
        # 收口，worker 会被线程唯一活跃 run/并发名额阻塞或分派旧状态。cleanup 全量、
        # 幂等；worker 是 daemon run_forever，由本 lifespan 显式拉起、关停时取消。
        try:
            import asyncio as _asyncio

            from assistant import agent_startup_service as _agent_startup
            from assistant.agent_loop_executor import (
                AgentLoopExecutor as _AgentLoopExecutor,
            )
            from assistant.agent_worker import AgentWorker as _AgentWorker

            async with async_session() as _cleanup_session:
                _cleanup = await _agent_startup.startup_cleanup(_cleanup_session)
                await _cleanup_session.commit()
            if _cleanup.changed:
                _log.info(
                    "agent startup cleanup: runs=%d approvals=%d held=%d messages=%d attempts=%d synthetic=%d recovered=%d",
                    len(_cleanup.run_ids),
                    len(_cleanup.approval_ids),
                    len(_cleanup.held_item_ids),
                    len(_cleanup.closed_message_ids),
                    len(_cleanup.closed_attempt_ids),
                    len(_cleanup.synthetic_message_ids),
                    len(_cleanup.recovered_message_ids),
                )
            _agent_worker = _AgentWorker(
                session_factory=async_session,
                executor=_AgentLoopExecutor(),
            )
            _agent_stop = _asyncio.Event()
            _agent_task = _asyncio.create_task(
                _agent_worker.run_forever(stop_event=_agent_stop, poll_interval=1.0),
                name="agent-worker",
            )
            _log.info("agent worker started id=%s", _agent_worker.worker_id)
        except Exception as _e:  # noqa: BLE001 — 启动失败留诊断，不让整个 C端 起不来
            _log.exception("agent worker startup failed: %s", _e)

    try:
        yield
    finally:
        if _agent_stop is not None and _agent_task is not None:
            try:
                _agent_stop.set()
                await _asyncio.wait_for(_agent_task, timeout=5.0)
            except TimeoutError:
                _agent_task.cancel()
                try:
                    await _agent_task
                except BaseException:  # noqa: BLE001
                    pass
            except BaseException:  # noqa: BLE001
                pass
            _log.info("agent worker stopped")


# ── 代内 additive 补列机制已退役（c-db-per-version）────────────────────────
# 每版只读写自己的库文件：列/表形状变化由「新版本新建自己的库 + 从旧库副本搬运」
# 承接，不再存在任何对既有库执行 DDL 的路径（ADDITIVE_COLUMNS 一并删除）。

app = FastAPI(title=f"{brand.BRAND_NAME} (Local)", version="0.2.0", lifespan=lifespan)


@app.exception_handler(RequestValidationError)
async def _image_validation_handler(request, exc):
    """图像端点 422 也走 {code,message} 契约；其他端点保持 FastAPI 默认形状。"""
    path = request.url.path
    if (
        path.startswith("/api/image-")
        or "/image-settings" in path
        or "/image-assets" in path
        or "/image-prompt" in path
        or "/image-jobs" in path
        or "/avatar-batches" in path
    ):
        return JSONResponse(
            status_code=422,
            content={"detail": {
                "code": "validation_error",
                "message": "请求参数不合法",
                "fields": jsonable_encoder(exc.errors()),
            }},
        )
    return await request_validation_exception_handler(request, exc)


@app.exception_handler(PromptPackMissing)
async def _prompts_missing_handler(request, exc):
    """写作能力（提示词包）未就绪 → 503＋专用 reason（c-prompt-pack-client 4.1）。

    唯一收敛点：API 模板消费遍历到未装包/包损坏时由 loader 抛 PromptPackMissing，
    此处统一转 503 detail={reason: prompts_missing}；前端据此出四态卡（未登录→
    去登录／失败→重新获取／档位不够→升级卡），手写正文等非模板功能不受影响。
    """
    _path = getattr(getattr(request, "url", None), "path", "-")
    logging.getLogger("uvicorn.error").info("event=prompts_missing path=%s", _path)
    return JSONResponse(
        status_code=503,
        content={
            "detail": {
                "reason": "prompts_missing",
                "message": "写作能力还没就绪 — 登录后会自动获取；也可点「重新获取」重试",
            }
        },
    )


@app.exception_handler(OperationalError)
async def _storage_busy_handler(request, exc):
    """本地库瞬时 I/O 错误 → 503 可重试（不裸 500）。

    桌面端数据目录在宿主/容器共享挂载上时，外部程序触碰该目录可能让 SQLite
    短暂报 `disk I/O error`；这是瞬时态，给前端可重试的明确信号与文案。
    """
    if "disk I/O error" not in str(exc) and "database is locked" not in str(exc):
        raise exc
    logging.getLogger("uvicorn.error").warning(
        "event=storage_busy err=%s", str(exc)[:200]
    )
    return JSONResponse(
        status_code=503,
        content={
            "detail": {
                "reason": "storage_busy",
                "message": "本地数据文件暂时不可读（可能被外部程序占用），请重试",
            }
        },
    )


# ── loginless-data-exit 三层防护之二：CORS 收窄 ──────────────────────────────
# 生产=同源（SPA 由本进程 StaticFiles 伺服，通配符是纯遗留）；开发=vite 白名单。
# 收窄后「JSON POST 必触发预检 + 预检不批 + 响应不可读」封死浏览器 drive-by
# 对免登端点（免登导出/迁入）的读写两端。
import os as _os

_DEV_ORIGINS = ["http://localhost:5173", "http://127.0.0.1:5173"]
_allow_origins = _DEV_ORIGINS if _os.getenv("DEV_CORS", "") else []

app.add_middleware(
    CORSMiddleware,
    allow_origins=_allow_origins,
    allow_methods=["*"],
    allow_headers=["*"],
)

# 之三：回环来源中间件——免登端点只许本机调用（Docker 0.0.0.0 部署的硬边界）
from fastapi import Request as _Request

_LOGINLESS_PATHS = (
    "/api/backup/export/start",
    "/api/backup/export/status",
    "/api/backup/legacy-db/status",
    "/api/backup/db-migration",  # c-db-generation-migration 免登面前缀
    "/api/update-check",
)


@app.middleware("http")
async def _loginless_loopback_guard(request: _Request, call_next):
    if request.url.path in _LOGINLESS_PATHS or request.url.path.startswith(
        "/api/backup/db-migration"
    ):
        host = request.client.host if request.client else ""
        # 回环＋Docker 端口映射网关（172.x/192.168.x——宿主→容器的正常路径；
        # 外部机器不可能经此网段到达本容器）＋测试客户端
        import ipaddress as _ip

        def _is_local(h: str) -> bool:
            if h in ("127.0.0.1", "::1", "testclient"):
                return True
            try:
                addr = _ip.ip_address(h)
                return addr.is_private or addr.is_loopback
            except ValueError:
                return False

        if not _is_local(host):
            return JSONResponse(status_code=403, content={"detail": "仅限本机访问"})
    return await call_next(request)


# backend-logging（D6）：请求一行一条（含耗时）。必须最后注册＝最外层——被上面的
# loginless guard / CORS 短路拦下的响应也要落行；/api/health 豁免。
from request_logging import RequestLoggingMiddleware

app.add_middleware(RequestLoggingMiddleware)

# 迁入端点（db-generation）：免登（回环中间件已覆盖本前缀）
from migration.router import router as migration_router

app.include_router(migration_router)

# c-retire-settings-ai-routes：旧设定 AI 公开入口已退役。保留明确 404 落点，
# 避免泛匹配返回含糊 405；不做重定向/别名（旧请求没有 v2 approval/run 语义）。
@app.api_route(
    "/api/novels/{project_id}/settings/ai/{legacy_path:path}",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    include_in_schema=False,
)
async def retired_settings_ai_route(project_id: str, legacy_path: str):
    return JSONResponse(
        status_code=404,
        content={
            "detail": "旧设定 AI 接口已退役，请通过统一助手使用对应能力。",
            "code": "settings_ai_route_retired",
        },
    )

# License 验证路由
app.include_router(auth_local_router, prefix="/api/auth", tags=["auth"])
app.include_router(account_router, prefix="/api/auth", tags=["auth"])
app.include_router(backup_router)
app.include_router(manuscript_router)

# 版本自报与更新检测（client-update-notify）
app.include_router(update_check_router)
app.include_router(prompt_pack_router)

# 业务路由
app.include_router(ai_router)
app.include_router(novels_router)
app.include_router(book_knowledge_router)
app.include_router(deconstruct_router)  # c-deconstruct-book
app.include_router(events_router)  # 度量落点（PRD §7）：前端意图事件白名单收口
app.include_router(settings_status_router)  # 先注册：GET /settings/status 不能被 /{type} 抢先匹配
app.include_router(characters_router)
app.include_router(character_library_router)  # 角色端点同理：不能被 GET /settings/{type} 兜底吃掉
app.include_router(hooks_router)  # 伏笔端点同理：不能被 GET /settings/{type} 兜底吃掉
app.include_router(book_prefs_router)  # book-prefs 同理：专用端点不能被 /{type} 兜底吃掉
app.include_router(import_notice_router)  # 建书提示：同专用键先例（不进 PATH_TO_KEY）
app.include_router(settings_router)
app.include_router(chapters_router)
app.include_router(chapters_ai_draft_router)
app.include_router(volume_ai_plan_router)  # 卷域 AI：3 套方案/展开/体检（volume-plan-ai）
app.include_router(volume_pacing_router)  # 卷节奏：预设/书默认/卷配置（c-volume-pacing）
app.include_router(volume_pacing_ai_router)  # 卷节奏 AI：排段/调套路/润说明（c-volume-pacing）
app.include_router(chapter_ai_plan_router)  # 章域 AI：拆章 3 方向/自检/进场（c-chapter-plan-ai）
app.include_router(chapter_plot_router)  # 章域 AI：剧情 3 版抽卡（c-plot-split）
app.include_router(chapter_cast_router)  # 章域 AI：人物盘点/提案抽卡（c-character-intro）
app.include_router(prompt_router)
app.include_router(prompt_book_router)  # 书级批量：prompt-summary（提示词总览 N+1 收口）
app.include_router(write_router)
app.include_router(assistant_router)  # c-writing-agent：右栏对话写作 agent（批A 读类先行）
app.include_router(assistant_sync_router)  # c-agent-client-sync：独立前缀 /api/assistant/v2 读侧同步
app.include_router(assistant_sync_command_router)  # c-agent-client-sync 2.3：/api/assistant/v2 命令入口
app.include_router(write_scan_router)  # 章前缀 AI 味检查（c-deai-wizard）
app.include_router(ai_check_router)
app.include_router(seam_refill_router)
app.include_router(archive_router)
app.include_router(archives_router)
app.include_router(plot_sim_router)
app.include_router(reconcile_router)
app.include_router(dossier_router)
app.include_router(dossier_book_router)
app.include_router(chapters_versions_router)
app.include_router(story_router)
app.include_router(workflow_router)
app.include_router(workflow_backfill_router)

# API Key Config management (v1)
app.include_router(api_configs_router)
app.include_router(image_assets_router)
app.include_router(zhuque_config_router)
app.include_router(zhuque_check_router)
app.include_router(zhuque_result_router)

# 全局题材库
app.include_router(genres_router)
app.include_router(kb_router)


@app.get("/api/health")
async def health():
    return {"status": "ok", "mode": "local"}


# 挂载前端静态文件 — 放在最后避免拦截 API 路由
# 开发态: client/backend/../frontend/dist
# 打包态: 通过 FRONTEND_DIST 环境变量指定（由 pywebview_app.py 设置）
frontend_dist = os.environ.get("FRONTEND_DIST") or os.path.join(
    os.path.dirname(__file__), "..", "frontend", "dist"
)
if frontend_dist and os.path.isdir(frontend_dist):
    app.mount("/", StaticFiles(directory=frontend_dist, html=True), name="frontend")
