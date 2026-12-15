"""迁入引擎（db-generation）：六步＋预检。preview 与 result 同构（v:1）。"""

from __future__ import annotations

import json
import logging
import shutil
import sqlite3
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

import models  # noqa: F401 —— 注册全表（Base.metadata 依赖副作用 import）
from config import (
    DATA_ROOT,  # noqa: F401 —— 测试经 monkeypatch(engine, "DATA_ROOT") 注入数据目录
)
from db import Base
from db_lifecycle import (
    copy_sidecars,
    inspect_schema,
    migration_probe,
    prepare_staged,
    snapshot_signature,
    version_stamp_payload,
)
from migration.exclusions import (
    EXCLUDED_TABLES,
    inspect_exclusions_at_path,
    normalize_skipped_entries,
    table_entries_without_excluded,
)
from schema_version import parse_db_filename

# c-upgrade-log：无损升级全链走 migration 具名 logger——upgrade.log 专项档
# （logging_setup 同参第三 handler）＋propagate 双写 app.log，升级报错直查专项档。
logger = logging.getLogger("migration")

# 预置种子表清单（c-lossless-upgrade D4）：＝启动期 ensure_seed_* 播种的全部
# 出厂字典表。这些表在搬运路径按「源行胜出」处理（用户编辑优先于新版出厂文案）；
# 将来新增播种表 MUST 同批登记进本清单（specs：预置题材源行胜出）。
SEED_TABLES = ("genres", "genre_vocab")

# 世代门禁：库内含盘上 yaml 世代特征（自存储 ADR 前设定在文件系统）→ 行级
# 迁入会丢设定（specs R5 宁少勿错——引导资产包通道）。探测：novels.root_path
# 下的 settings 目录有 yaml 且库内无对应承载表（settings 键迁库后的形态）。
LEGACY_YAML_MARKER = "settings/genre.yaml"


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


# ── 「完整达成」单源判定（c-lossless-upgrade D8）────────────────────────────
# 三处消费共用：候选/常驻行的抑制与继续提醒（router）、清理白名单（router）、
# 演练对拍（upgrade_drill）。契约＝吃搬运 report dict（migration.last 内嵌完整
# report）；history 侧（计数形态）经 completeness_from_history 适配后消费。


def is_complete_report(report: dict | None) -> bool:
    """完整达成＝无整表跳过 ∧ 源书全部在场 ∧ 无行损失证据下的 FK 违规 ∧ 状态 ok。

    None/缺字段一律 False（宁保守：不完整者继续提醒、不进清理白名单）。

    c-carry-retry-complete 判据修正（重带恒不完整事故）：
    - 书覆盖看 book_count_present（源书在目标库的在场数，幂等于重带）——
      book_count_migrated 是「本次真正 INSERT」数，OR IGNORE 重带时恒 0，
      拿它对拍源数会让任何重带永远不完整；老报告缺 present 时退回 migrated。
    - FK 违规不再一票否决：每张已搬表都能证明「源行全在场」（rows_missing==0）
      时，违规只可能源自旧库自带的孤儿行（一行没丢，带着旧伤过来）→ 仍算完整；
      无表级核对数据（老报告/history 适配形态）或任一表缺证/缺行 → 保守判不完整。
    - 整表跳过维持一票否决（显式损失面，宁少勿错）。
    """
    if not isinstance(report, dict):
        return False
    if report.get("status") != "ok":
        return False
    # 显式排除登记（旧助手源表 / FTS 派生结构）不是损失：旧版本写入的 report
    # 若仍把这些结构记在 tables_skipped / tables 中，按同一份 excluded manifest
    # （或无 manifest 时的保守旧名推断）归一后不参与完整性判定。
    manifest = report.get("excluded") if "excluded" in report else None
    skipped = report.get("tables_skipped")
    if isinstance(skipped, list):
        skipped = normalize_skipped_entries(skipped, manifest=manifest)
    if isinstance(skipped, list) and skipped:
        return False
    # 通用行损失：任一已搬表存在「源行没在目标在场」（CHECK 拒收等重插也进不去
    # 的行）→ 不完整。None（无法核对）不在此判——只作 FK 降级的缺证保守。
    tables = table_entries_without_excluded(report.get("tables") or [],
                                             manifest=manifest)
    if any(isinstance(e, dict) and isinstance(e.get("rows_missing"), int)
           and e["rows_missing"] > 0 for e in tables):
        return False
    src = report.get("book_count_source")
    present = report.get("book_count_present")
    if present is None:
        present = report.get("book_count_migrated")
    if src is not None and present is not None and src != present:
        return False
    fk = report.get("fk_violations")
    if isinstance(fk, list) and fk:
        entries = [e for e in tables if isinstance(e, dict)]
        if not entries or any(e.get("rows_missing") != 0 for e in entries):
            return False
    return True


def completeness_from_history(entry: dict) -> dict:
    """history 条目（计数形态）→ report dict 适配器（老数据走同一条判定）。

    字段**缺失**（老格式）按不完整处理——少删优于误删（沿用既有保守语义）；
    书数两缺一时不在适配器里判（is_complete_report 对缺计数容忍，同旧口径）。
    无表级核对数据（本适配器不带 tables）→ 有 FK 计数即判不完整（保守不变）。
    """
    manifest = entry.get("excluded") if "excluded" in entry else None
    skipped = entry.get("tables_skipped")
    if isinstance(skipped, list):
        skipped = normalize_skipped_entries(skipped, manifest=manifest)
    fk = entry.get("fk_violations")
    skipped_empty = (isinstance(skipped, list) and not skipped) or skipped == 0
    return {
        "status": "ok",
        "tables_skipped": [] if skipped_empty else [{"table": "history"}],
        "fk_violations": [] if fk == 0 else [{"table": "history"}],
        "book_count_source": entry.get("book_count_source"),
        "book_count_present": entry.get("book_count_present"),
        "book_count_migrated": entry.get("book_count_migrated"),
    }



def _sqlite_ro(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10)


def _diag_journal(path: Path) -> str:
    """诊断插桩：只读探测一个库文件的 journal 模式（失败返回错误串，不抛）。"""
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=3)
        try:
            return str(con.execute("PRAGMA journal_mode").fetchone()[0])
        finally:
            con.close()
    except Exception as e:  # noqa: BLE001 —— 诊断探针：任何失败都折成字符串呈现
        return f"<{type(e).__name__}: {e}>"


def _sqlite_rw(path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(str(path), timeout=10)
    con.execute("PRAGMA foreign_keys=OFF")  # 迁移纪律：FK OFF，违规行事后报告
    return con


# ── 第 0 步：预检 ──────────────────────────────────────────────────────────


def _source_fernets(src_con: sqlite3.Connection, data_root: Path) -> list:
    from cryptography.fernet import Fernet

    def _load(raw):
        try:
            return Fernet(raw)
        except Exception:  # noqa: BLE001 —— 非法钥＝不可得，降级
            return None

    source_keys = []
    try:
        row = src_con.execute(
            "SELECT value FROM app_meta WHERE key = 'fernet_key'"
        ).fetchone()
        if row:
            fk = _load(str(row[0]).strip().encode("ascii", "ignore"))
            if fk is not None:
                source_keys.append(fk)
    except sqlite3.Error:
        pass
    try:
        legacy = (Path(data_root) / ".fernet_key")
        if legacy.is_file():
            fk = _load(legacy.read_bytes().strip())
            if fk is not None:
                source_keys.append(fk)
    except OSError:
        pass
    return source_keys


def _reencrypt_table(tgt: sqlite3.Connection, table: str, source_keys: list) -> int:
    """把目标库里「当前钥匙解不开、源钥可解」的 enc: 行按目标钥匙重加密。"""
    from cryptography.fernet import InvalidToken

    from api_configs import crypto as _crypto

    def _decrypt(f, token: str) -> str | None:
        try:
            return f.decrypt(token.encode("utf-8")).decode("utf-8")
        except (InvalidToken, ValueError):
            return None

    if not _has_table(tgt, f"main.{table}"):
        return 0
    rows = tgt.execute(
        f"SELECT rowid, api_key FROM main.{table} WHERE api_key LIKE 'enc:%'"
    ).fetchall()
    dead = 0
    for rowid, stored in rows:
        token = stored[4:]
        if _decrypt(_crypto._get_fernet(), token) is not None:
            continue  # 目标钥匙可解——原生或已转接，永不触碰
        plaintext = next(
            (pt for pt in (_decrypt(f, token) for f in source_keys) if pt is not None),
            None,
        )
        if plaintext is None:
            dead += 1
            continue
        new_stored = _crypto.encrypt_api_key(plaintext)
        tgt.execute(
            f"UPDATE main.{table} SET api_key = ? WHERE rowid = ?",
            (new_stored, rowid),
        )
    return dead


def _reencrypt_dead_ciphertexts(tgt: sqlite3.Connection,
                                src_con: sqlite3.Connection,
                                data_root: Path) -> int:
    """密钥转接（c-lossless-upgrade D3）：修 api_configs 里目标钥匙解不开的行。"""
    return _reencrypt_table(tgt, "api_configs", _source_fernets(src_con, data_root))


def _reencrypt_dead_image_ciphertexts(tgt: sqlite3.Connection,
                                      src_con: sqlite3.Connection,
                                      data_root: Path) -> int:
    """同一把钥匙的 image_configs 转接；图像 Key 不能因只搬写作配置而漏掉。"""
    return _reencrypt_table(tgt, "image_configs", _source_fernets(src_con, data_root))


def precheck(data_root: Path, source_filename: str, active_db_path: Path) -> dict:
    """磁盘与安全预检（specs 第 0 步）。返回 {"ok": bool, "reason": str?}。"""
    src = data_root / source_filename
    if not src.exists():
        return {"ok": False, "reason": "source_missing"}
    if src.resolve() == active_db_path.resolve():
        return {"ok": False, "reason": "source_is_active_db"}
    size = src.stat().st_size + sum(
        (Path(str(src) + s).stat().st_size if Path(str(src) + s).exists() else 0)
        for s in ("-wal", "-shm")
    )
    try:
        free = shutil.disk_usage(data_root).free
    except OSError:
        free = 0
    if free < size * 2:
        return {"ok": False, "reason": "disk_full"}
    # 体检与引擎同口径（一次暂存口径：WAL 库不在源目录留痕迹）
    probe = migration_probe(src)
    if probe["unreadable"]:
        return {"ok": False, "reason": "source_unreadable"}
    # 版本门禁：ADR 前世代（设定在盘上 yaml）不进行级迁入——按 schema 体检判定，
    # 不依赖文件名（版本命名轴换代后这一条天然可留）
    parsed = parse_db_filename(source_filename)
    label = {"source_version": parsed.version, "legacy_generation": parsed.generation}
    if "novels" not in set(probe.get("tables") or []) and "projects" in set(probe.get("tables") or []):
        # 「novel 正名」之前的世代：业务数据挂在 projects/项目外键下，行级搬运行列交集
        # 与表名都对不上 → 搬过去会是「成功但 0 本书」。响亮引走资产包通道（宁少勿错）。
        return {"ok": False, "reason": "pre_rename_generation", **label}
    if _is_pre_adr_generation(data_root, probe):
        return {"ok": False, "reason": "pre_adr_generation", **label}
    return {"ok": True, **label}


def _is_pre_adr_generation(data_root: Path, probe: dict) -> bool:
    """探测 ADR 前世代：库内无 settings 承载表（project_settings）而盘上
    root_path 存在 settings yaml（含 genre.yaml 标记）。

    判定只用 `migration_probe` 的读取结果（不在源上另开连接：WAL 库的只读连接会
    改写 `-shm` 字节）。
    """
    tables = set(probe.get("tables") or [])
    if "project_settings" in tables:
        return False  # 设定已入库（ADR 后）
    if "novels" not in tables:
        return False
    base = Path(data_root).parent  # root_path 相对 DATA_ROOT 父目录解析
    for r in probe.get("novels_roots") or []:
        if r and (base / r / LEGACY_YAML_MARKER).exists():
            return True
    return False


# ── 列交集计划（preview 引擎共享） ────────────────────────────────────────


def _neutral_literal(col) -> str | None:
    """缺失列的中性填充字面量（SQL 直插不经 ORM——Python default 不生效，
    DDL 无 server_default 的 NOT NULL 列必须显式补字面量，否则整行被
    INSERT OR IGNORE 静默吞）。按类型给中性值：数字/布尔 0、字符串空串；
    未知类型返回 None（调用方整表跳过）。"""
    t = str(col.type).upper()
    if any(k in t for k in ("INT", "BIGINT", "BOOLEAN", "BOOL", "REAL", "FLOAT", "NUMERIC", "DECIMAL")):
        return "0"
    if any(k in t for k in ("VARCHAR", "TEXT", "CHAR", "STRING")):
        return "''"
    return None


def _server_default_literal(col) -> str | None:
    """标量 server_default 的 SQL 字面量（只认字符串型简单默认）。

    用于两条路径：① 缺失的 NOT NULL 列由目标 DDL server_default 自动补齐；
    ② 源里该列存在但存量为 NULL 时，COALESCE 回填语义默认（如 kind 缺省
    `note`），不得以中性空串冒充产品语义。函数型默认（now()）返回 None，
    维持既有行为。"""
    if col.server_default is None:
        return None
    arg = col.server_default.arg
    if not isinstance(arg, str):
        return None
    return "'" + arg.replace("'", "''") + "'"


def _server_default_display(col) -> str:
    """报告里的默认值展示：标量默认给原值；函数默认给其 SQL 文本。"""
    arg = col.server_default.arg
    return arg if isinstance(arg, str) else str(arg)


def build_plan(staged: Path) -> dict:
    """第 3 步：列交集计划（对已整备副本）。返回 v:1 报告的计划段。"""
    src_schema = inspect_schema(staged)
    if src_schema is None:
        return {"error": "source_schema_unreadable"}
    exclusions = inspect_exclusions_at_path(staged)
    excluded_names = set(exclusions.get("tables") or [])
    plan: list[dict] = []
    skipped: list[dict] = []
    backfills: list[dict] = []
    meta = {t.name: t for t in Base.metadata.tables.values()}
    for tname in sorted(
        (set(src_schema) & set(meta)) - EXCLUDED_TABLES - excluded_names
    ):
        src_cols = src_schema[tname]
        tgt_cols = [c.name for c in meta[tname].columns]
        inter = [c for c in tgt_cols if c in src_cols]
        skipped_src = [c for c in src_cols if c not in tgt_cols]
        missing_tgt = [c for c in tgt_cols if c not in src_cols]
        # 可迁性：目标存在 NOT NULL 无 server_default 无自增的缺失列 → 整表跳过
        # （Python 侧 default 不经 ORM 不生效——SQL 直插必须显式给值，否则
        # INSERT OR IGNORE 静默吞整行：total_archives 事故根因）
        blocker = []
        entry_backfill: dict[str, str] = {}
        entry_default_fills: list[dict] = []
        # c-carry-retry-complete：源实有列也可能装着目标 NOT NULL 容不下的值
        # （旧世代表没这条约束，NULL 是合法存量）——显式 NULL 直插必被 OR IGNORE
        # 静默吞行。按目标类型给中性字面量 COALESCE，行保住、值取中性（与缺失列
        # backfill 同一哲学：丢一行远比一个空串丢得多）。
        null_guards: dict[str, str] = {}
        for c in meta[tname].columns:
            if c.name in missing_tgt:
                # NOT NULL 且无 server_default → SQL 直插必须显式给值。
                # 注意：server_default=func.now() 是 SQLAlchemy 的函数引用，
                # create_all 生成的 DDL 里有 DEFAULT CURRENT_TIMESTAMP——但源库
                # 没有 created_at 列时 INSERT SELECT 不会用到该 DEFAULT（显式列
                # 清单里没它就行）。真正要 backfill 的是 DDL 里没 DEFAULT 的
                # NOT NULL 列（如 total_archives）。
                if not c.nullable and c.server_default is None:
                    lit = _neutral_literal(c)
                    if lit is None:
                        blocker.append(c.name)
                    else:
                        entry_backfill[c.name] = lit
                elif not c.nullable and c.server_default is not None:
                    # 有 server_default 的 NOT NULL 列：不显式给值——INSERT
                    # SELECT 的列清单里不包含它，DDL DEFAULT 会自动填。
                    # 但 created_at 的 server_default=func.now() 在 create_all
                    # DDL 里是 DEFAULT CURRENT_TIMESTAMP——不进列清单即可。
                    pass
            elif c.name in inter and not c.nullable:
                # 源列存在但存量为 NULL（旧世代无约束）：优先回填目标列声明
                # 的语义 server_default，其次才用中性字面量保行。
                lit = _server_default_literal(c) or _neutral_literal(c)
                if lit is not None:
                    null_guards[c.name] = lit
        for c in meta[tname].columns:
            if c.name in missing_tgt and c.server_default is not None:
                entry_default_fills.append({
                    "column": c.name,
                    "value": _server_default_display(c),
                    "rows": None,  # 执行时填（本次源行数，预览恒 None）
                })
        entry = {
            "table": tname,
            "columns": inter,
            # select 可用列＝交集∩源实有（源缺列处由 backfill 字面量供值）
            "select_columns": [c for c in inter if c in src_cols],
            "rows_source": None,  # 执行时填
            "rows_inserted": None,
            # 存在性核对（执行时填）：源行里没能在目标在场的行数；无法核对的表
            # （无主键、或源缺主键列）恒 None——完整判定按缺证保守
            "rows_missing": None,
            "skipped_source_cols": skipped_src,
            "missing_target_cols": missing_tgt,
            "backfill": entry_backfill,
            "null_guards": null_guards,
            # 缺失目标列由 DDL server_default 补齐的列/默认值/行数（迁移报告
            # 可核对；旧记忆默认 note 的数量即来自这里）。preview 同构：rows None。
            "server_default_fills": entry_default_fills,
        }
        if blocker:
            skipped.append({"table": tname, "reason": "notnull_nodefault",
                            "columns": blocker})
        else:
            plan.append(entry)
    for tname in sorted(set(src_schema) - set(meta) - EXCLUDED_TABLES - excluded_names):
        skipped.append({"table": tname, "reason": "table_retired",
                        "columns": src_schema[tname]})
    # dead_keys/complete 是搬后结果——preview 恒 None（同构＝字段集合一致，不造数）
    return {"v": 1, "tables": plan, "tables_skipped": skipped, "backfills": backfills,
            "dead_keys": None, "dead_api_keys": None, "dead_image_keys": None,
            "complete": None, "excluded": exclusions, "derived_index": None,
            "planned_at": _now_iso()}


# ── 执行（六步） ──────────────────────────────────────────────────────────


def run_migration(data_root: Path, source_filename: str, active_db_path: Path,
                  report_progress=None) -> dict:
    """完整迁入。任何异常下源文件零接触；目标库写入由 OR IGNORE 幂等。

    report_progress 回调收 dict 事件（内部契约 v1，唯一消费方 router._run）：
    {"stage": "copy"|"prepare"|"plan"|"transfer"|"verify",
     "tables_total": N, "tables_done": k, "table": t, "rows_inserted": r}
    """
    data_root = Path(data_root)
    src = data_root / source_filename
    stamp = datetime.now(UTC).replace(tzinfo=None).strftime("%Y%m%d-%H%M%S")
    staging = data_root / "migration-staging" / stamp
    work_dir: Path | None = None  # 早退路径（precheck/拷贝失败）时 finally 不误清
    report = {"v": 1, "source": source_filename, "at": _now_iso(),
              "tables": [], "tables_skipped": [], "fk_violations": [],
              "excluded": None, "derived_index": None,
              "dead_keys": 0, "dead_api_keys": 0, "dead_image_keys": 0,
              "complete": None,
              # source＝源库书数；migrated＝**本次真正带回**的书数（目标已有书时不得虚高）；
              # present＝源书在目标库的在场数（幂等于重带——完整判定与「已带回」
              # 展示的单源，c-carry-retry-complete）；target_after＝合并后目标库总数
              "book_count_source": None, "book_count_migrated": None,
              "book_count_present": None, "book_count_target_after": None,
              "status": "ok", "notes": []}

    def _emit(stage: str, **kw) -> None:
        if report_progress:
            report_progress({"stage": stage, **kw})

    logger.info("event=migration_start source=%s data_root=%s", source_filename, data_root)
    try:
        # 0 预检
        pc = precheck(data_root, source_filename, active_db_path)
        if not pc["ok"]:
            report["status"] = "precheck_failed"
            report["reason"] = pc["reason"]
            logger.warning("event=migration_precheck_failed source=%s reason=%s",
                           source_filename, pc["reason"])
            return report
        report["source_version"] = pc.get("source_version")
        report["legacy_generation"] = pc.get("legacy_generation")

        # 1 暂存拷贝（源零接触；不拷 -shm）＋一致性守卫：拷贝窗口内源被写（旧版本
        #    应用还在跑，自动 checkpoint 与拷贝交错）→ 重试一次，仍变化即拒绝——
        #    否则会「成功但少若干次提交」地静默搬入陈旧快照
        _emit("copy")
        staging.mkdir(parents=True, exist_ok=True)
        staged = staging / source_filename
        for attempt in (1, 2):
            before = snapshot_signature(src)
            copy_sidecars(src, staged)
            if snapshot_signature(src) == before:
                break
            if attempt == 2:
                report["status"] = "source_busy"
                report["reason"] = "source_busy"
                report["notes"].append("旧版本应用可能仍在运行，请关闭后重试")
                logger.warning("event=migration_source_busy source=%s", source_filename)
                return report
            time.sleep(0.3)

        # 2 副本整备：可写打开（按需重建 -shm）→ checkpoint 收编 WAL → integrity
        _emit("prepare")
        if not prepare_staged(staged):
            report["status"] = "source_corrupt"
            logger.warning("event=migration_source_corrupt source=%s stage=prepare",
                           source_filename)
            return report
        for suf in ("-wal", "-shm"):
            side = Path(str(staged) + suf)
            if side.exists():
                side.unlink()  # checkpoint 后边车可清（副本域内）

        # 2.5 搬运用**容器本地**副本（c-db-version-hardening）：数据目录在 docker
        # 部署下是 bind mount，macOS VirtioFS 等共享挂载对刚拷贝文件的 ATTACH
        # 加锁会随机 disk I/O error。落到本地临时目录再 ATTACH；staging 里的
        # 副本仍是清理/审计口径，本地副本用完即删。
        work_dir = Path(tempfile.mkdtemp(prefix="mig-work-"))
        work = work_dir / staged.name
        shutil.copy2(staged, work)

        # 3 计划
        _emit("plan")
        plan = build_plan(staged)
        if plan.get("error"):
            report["status"] = "source_corrupt"
            logger.warning("event=migration_source_corrupt source=%s stage=plan error=%s",
                           source_filename, plan["error"])
            return report
        report["tables_skipped"] = plan["tables_skipped"]
        report["excluded"] = plan.get("excluded")
        tables_total = len(plan["tables"])
        tables_done = 0
        logger.info("event=migration_plan source=%s tables=%d skipped=%d",
                    source_filename, tables_total, len(plan["tables_skipped"]))

        # 4 搬运：ATTACH ro 副本 → 目标（FK OFF 逐表 OR IGNORE）
        # ATTACH 有界重试（c-migration-hardening）：VirtioFS 等共享挂载对刚拷贝文件的
        # ATTACH 有随机 disk I/O error（demo 10-21 实证高失败率、容器重建即愈）；
        # 重拷 work 再试至多 3 次——搬运全 OR IGNORE 幂等，重试安全；仍失败上抛走诊断留现场。
        # ATTACH 传普通路径：file: URI 仅在连接以 uri=True 打开时才被解析
        # 字面量转义（c-backend-infra-hygiene）：sqlite3 不支持 ATTACH 参数绑定，
        # 白名单形状已排除引号，转义为纵深防御
        staged_sql = str(work).replace("'", "''")
        tgt: sqlite3.Connection | None = None
        src_con: sqlite3.Connection | None = None
        for attempt in (1, 2, 3):
            tgt = _sqlite_rw(active_db_path)
            src_con = _sqlite_ro(work)
            try:
                tgt.execute(f"ATTACH DATABASE '{staged_sql}' AS mig_src")
                break
            except sqlite3.OperationalError as e:
                tgt.close()
                src_con.close()
                tgt = src_con = None
                if attempt == 3:
                    raise
                logger.warning("event=migration_attach_retry attempt=%d source=%s err=%s",
                               attempt, source_filename, e)
                shutil.copy2(staged, work)  # 重拷 work：失败的副本可能被摸脏
        try:
            for entry in plan["tables"]:
                t = entry["table"]
                cols = list(entry["columns"])
                guards = entry.get("null_guards") or {}
                # 源实有列按目标 NOT NULL 约束包 COALESCE（旧世代 NULL 存量直插
                # 会被 OR IGNORE 静默吞行——c-carry-retry-complete）
                selects = [
                    f'COALESCE("{c}", {guards[c]})' if c in guards else f'"{c}"'
                    for c in cols
                ]
                # 缺失 NOT NULL 列补中性字面量（SQL 直插不经 ORM——Python
                # default 不生效，DDL 无 DEFAULT 的 NOT NULL 必须显式给值，
                # 否则 INSERT OR IGNORE 静默吞整行）
                for cname, lit in (entry.get("backfill") or {}).items():
                    cols.append(cname)
                    selects.append(lit)
                cl = ",".join(f'"{c}"' for c in cols)
                sl = ",".join(selects)
                rows_src = tgt.execute(f"SELECT COUNT(*) FROM mig_src.\"{t}\"").fetchone()[0]
                cur = tgt.execute(
                    f'INSERT OR IGNORE INTO main."{t}" ({cl}) SELECT {sl} FROM mig_src."{t}"'
                )
                entry["rows_source"] = rows_src
                entry["rows_inserted"] = max(cur.rowcount, 0)
                for fill in entry.get("server_default_fills") or []:
                    fill["rows"] = rows_src
                report["tables"].append(entry)
                tables_done += 1
                logger.info("event=migration_table table=%s rows_source=%d rows_inserted=%d",
                            t, rows_src, entry["rows_inserted"])
                _emit("transfer", tables_total=tables_total, tables_done=tables_done,
                      table=t, rows_inserted=entry["rows_inserted"])
            # 4.5 预置种子表源行胜出（c-lossless-upgrade D4）：清单钉死＝ensure_seed_*
            # 播种表（新增播种表须同批登记 SEED_TABLES）。用户对预置项的编辑优先于
            # 新版出厂文案。实现＝UPDATE 交集列（两表 PK 均为 id）：**不做 DELETE+重插**
            # ——源行常缺目标 NOT NULL 无默认列，重插会被 OR IGNORE 静默吞掉整行
            # （测试实锤）；UPDATE 只写源实有列，目标独有列（含新版新增预置行）原样保留，
            # 源独有行由上方正常搬运路径带 backfill 插入。
            for seed_table in SEED_TABLES:
                if seed_table not in {e["table"] for e in plan["tables"]}:
                    continue
                cols = next(e["columns"] for e in plan["tables"]
                            if e["table"] == seed_table)
                set_cols = [c for c in cols if c != "id"]
                if not set_cols:
                    continue
                assignments = ", ".join(
                    f'"{c}" = (SELECT s."{c}" FROM mig_src."{seed_table}" s '
                    f'WHERE s.id = main."{seed_table}".id)' for c in set_cols)
                tgt.execute(
                    f'UPDATE main."{seed_table}" SET {assignments} '
                    f'WHERE id IN (SELECT id FROM mig_src."{seed_table}")'
                )

            # 4.6 密钥转接：api_configs 与 image_configs 共用同一 Fernet 钥匙；
            # 图像配置不能因“只搬写作配置”而漏转接。
            moved_tables = {
                e["table"] for e in report["tables"] if e.get("rows_inserted")
            }
            if moved_tables & {"api_configs", "image_configs"}:
                try:
                    api_dead = _reencrypt_dead_ciphertexts(tgt, src_con, data_root)
                    image_dead = _reencrypt_dead_image_ciphertexts(tgt, src_con, data_root)
                    report["dead_api_keys"] = api_dead
                    report["dead_image_keys"] = image_dead
                    report["dead_keys"] = api_dead + image_dead
                except Exception:  # noqa: BLE001 —— 转接失败不阻断迁入（沿用死文统计的容错口径）
                    logger.warning("migration: 密钥转接失败（按不转接处理）", exc_info=True)
                else:
                    logger.info(
                        "event=migration_dead_keys api=%d image=%d",
                        report["dead_api_keys"], report["dead_image_keys"],
                    )

            # 5 核对：FK 违规只报不删 + 存在性核对 + 书计数
            _emit("verify", tables_total=tables_total, tables_done=tables_done)
            for row in tgt.execute("PRAGMA foreign_key_check"):
                report["fk_violations"].append({"table": row[0], "rowid": row[1],
                                                "parent": row[2]})
            # 5.1 存在性核对（c-carry-retry-complete）：逐表数「源行有多少真的在
            # 目标在场」。OR IGNORE 的幂等让 rows_inserted 在重带时恒 0——「带回
            # 全了没有」必须以在场数为准；顺带把「被约束静默吞掉的行」显式化。
            # 无主键或源缺主键列的表无从按行配对（rows_missing 保持 None＝缺证，
            # 完整判定保守处理）。
            for entry in report["tables"]:
                pk_cols = [c for c in _table_pk_cols(entry["table"])
                           if c in entry["columns"]]
                if not pk_cols:
                    continue
                tup = ",".join(f'"{c}"' for c in pk_cols)
                present = tgt.execute(
                    f'SELECT COUNT(*) FROM main."{entry["table"]}" WHERE ({tup}) IN '
                    f'(SELECT {tup} FROM mig_src."{entry["table"]}")'
                ).fetchone()[0]
                entry["rows_missing"] = max((entry.get("rows_source") or 0) - present, 0)
                # 5.1.5 主键换血对拍（迁移缺行误报根修）：子表行（chapter_characters
                # 等）在新版「保存章纲」时会整行重建——id 换血、内容逐字在场。按
                # 主键配对把在场内容报成缺行，且 UNIQUE(章,序) 令按源主键重插永远
                # 进不去＝缺口永不闭合、每次重带照旧报警。对仍缺的行按「非主键列
                # 全等（NULL 安全 IS）」找内容孪生：孪生在场＝内容没丢，只记换血
                # 留痕（rows_id_churn），不计缺口；无孪生的行照旧走降级/如实报缺。
                if entry["rows_missing"] > 0:
                    churn = _count_id_churn_twins(tgt, entry)
                    if churn > 0:
                        entry["rows_missing"] -= churn
                        entry["rows_id_churn"] = churn
                        report["notes"].append(
                            f"「{entry['table']}」{churn} 行主键已重建"
                            "（内容原样在场），不计缺口")
                # 5.2 值域降级回迁（c-carry-degrade-remigrate）：被值域约束拒收的
                # 行，按映射登记表（value_mappings 单源）改写声明过的列后重插缺
                # 行——保行优先，降级必须实名；未声明的拒收行不降级（如实报缺口）。
                if entry["rows_missing"] > 0:
                    saved, cols_hit = _degrade_missing_rows(tgt, entry)
                    if saved:
                        present = tgt.execute(
                            f'SELECT COUNT(*) FROM main."{entry["table"]}" WHERE ({tup}) IN '
                            f'(SELECT {tup} FROM mig_src."{entry["table"]}")'
                        ).fetchone()[0]
                        entry["rows_missing"] = max(
                            (entry.get("rows_source") or 0) - present, 0)
                        entry["rows_degraded"] = saved
                        report["notes"].append(
                            f"「{entry['table']}.{','.join(sorted(cols_hit))}」"
                            f"{saved} 行按新值域降级迁入，建议检查")
            book_src = src_con.execute(
                "SELECT COUNT(*) FROM novels").fetchone()[0] \
                if _has_table(src_con, "novels") else 0
            book_tgt = tgt.execute("SELECT COUNT(*) FROM main.novels").fetchone()[0] \
                if _has_table(tgt, "main.novels") else 0
            # present＝源书在目标在场数（完整判定单源；重带幂等，见 5.1）。
            # 源 novels 缺 id 列（不可配对）时保持 None＝按缺证保守。
            book_present = None
            if _has_table(tgt, "main.novels") and _has_table(src_con, "novels"):
                src_cols = {r[1] for r in tgt.execute(
                    'PRAGMA mig_src.table_info("novels")')}
                if "id" in src_cols:
                    book_present = tgt.execute(
                        "SELECT COUNT(*) FROM main.novels WHERE id IN "
                        "(SELECT id FROM mig_src.novels)").fetchone()[0]
            report["book_count_present"] = book_present
            report["book_count_source"] = book_src
            report["book_count_target_after"] = book_tgt
            # migrated＝本次真正写入；books 表被跳过（NOT NULL 阻塞等）时**只能是 0**——
            # 回退成目标总数会把「什么都没带过来」报成「带回了一堆」（检视 P2）
            inserted = next((e.get("rows_inserted") for e in report["tables"]
                             if e["table"] == "novels"), None)
            report["book_count_migrated"] = inserted or 0
            logger.info(
                "event=migration_verify fk_violations=%d books_source=%s "
                "books_migrated=%s books_target_after=%s",
                len(report["fk_violations"]), book_src,
                report["book_count_migrated"], book_tgt,
            )
            # FK 违规＋全表零行损＝违规源自旧库自带孤儿行（一行没丢）——不再判
            # 不完整，但须实名留痕（is_complete_report 同判据降级，c-carry-retry-complete）
            if report["fk_violations"] and report["tables"] and all(
                    e.get("rows_missing") == 0 for e in report["tables"]):
                report["notes"].append(
                    f"{len(report['fk_violations'])} 条数据的关联在旧库里就不完整"
                    "（引用的对象已不存在），已原样迁移，不影响使用")
            # 库自证来源：把本机版本与组件快照写进目标库（app_meta 不随行搬运）
            if _has_table(tgt, "main.app_meta"):
                for k, v in version_stamp_payload().items():
                    tgt.execute(
                        "INSERT INTO main.app_meta (key, value) VALUES (?, ?) "
                        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                        (k, v),
                    )
            # dead_keys 口径（c-lossless-upgrade）：搬后目标库全部不可解 enc: 行数
            # （含目标库既有死文）——文案只报事实；运行期由「密文无法解密」的
            # 503 no_key 引导承接。转接未执行（api_configs 无迁入行）时保持初值 0。
            if report.get("dead_keys"):
                api_n = report.get("dead_api_keys", 0)
                image_n = report.get("dead_image_keys", 0)
                report["notes"].append(
                    f"有 {api_n} 条写作配置、{image_n} 条图像配置的 API Key "
                    "按当前加密钥匙不可解——请在「模型配置」重新粘贴保存"
                )
            tgt.commit()
        finally:
            try:
                tgt.execute("DETACH DATABASE mig_src")
            except sqlite3.Error:
                pass
            tgt.close()
            src_con.close()

        # 6 派生索引重建（FTS5）：目标不通过通用搬运复制虚表/shadow/触发器；
        # 迁移完成后按目标 FTS 虚表全量重建。重建失败只记 derived_index（检索
        # 门禁会拦住旧/空/半索引），绝不改 report.status / complete，更不回滚
        # 作品/模型配置/角色库三块迁移结果。
        try:
            from migration.fts_index import rebuild_derived_indexes_for_path

            derived = rebuild_derived_indexes_for_path(
                active_db_path, source_db_path=work
            )
        except Exception as exc:  # noqa: BLE001 —— 派生索引失败不得阻塞三块迁移
            logger.exception("event=migration_derived_index_error source=%s",
                             source_filename)
            derived = {
                "ok": False, "status": "needs_rebuild", "rebuilt": [],
                "failed": [{"table": "*", "error": str(exc)}], "error": str(exc),
            }
        report["derived_index"] = derived
        if not derived.get("ok", True):
            report["notes"].append(
                "搜索索引需要在下次启动或重试迁移后重建；作品、模型配置与角色库已迁移"
            )

        report["complete"] = is_complete_report(report)

    except Exception:
        logger.exception("event=migration_error source=%s", source_filename)
        report["status"] = "error"
        # 【诊断插桩（demo 迁移 disk I/O error 排查，修复后移除）】失败现场快照：
        # sqlite 错误码／tgt 与 work 的 journal mode／work 目录保留不删供事后尸检。
        try:
            raise
        except Exception as _e:  # noqa: BLE001 —— 诊断插桩：跟随外层盲捕
            code = (getattr(_e, "sqlite_errorcode", None), getattr(_e, "sqlite_errorname", None))
            wd = locals().get("work_dir")
            sg = locals().get("staged")
            logger.error(
                "event=migration_diag source=%s code=%s tmpdir=%s "
                "work_dir=%s staged=%s staged_journal=%s tgt_journal=%s work_ls=%s keep=%s",
                source_filename, code, tempfile.gettempdir(),
                str(wd), str(sg),
                _diag_journal(sg) if sg is not None and Path(sg).exists() else None,
                _diag_journal(active_db_path),
                sorted(p.name for p in wd.glob("*")) if wd is not None and wd.exists() else None,
                wd is not None,  # True＝保留失败现场不清理
            )
    finally:
        # 终局单行＝整份 report JSON（specs：终局行整份单行落迁移报告 JSON）——
        # 与 app_meta.migration.last 存的 payload 同源，失败现场一份行即可复盘。
        # return 路径（precheck_failed/source_busy/corrupt）也经 finally，恰一行。
        logger.info("event=migration_report %s",
                    json.dumps(report, ensure_ascii=False, default=str))
        shutil.rmtree(staging, ignore_errors=True)
        if work_dir is not None and report["status"] == "error":
            logger.error("event=migration_keep_work dir=%s", work_dir)  # 诊断期：失败保留现场
        elif work_dir is not None:
            shutil.rmtree(work_dir, ignore_errors=True)
    return report


def _degrade_missing_rows(tgt: sqlite3.Connection, entry: dict) -> tuple[int, set[str]]:
    """值域降级回迁（c-carry-degrade-remigrate 5.2）：对仍有行损失的表，按映射
    登记表改写**声明过的列**后对缺行重插。

    集合式：与主搬运同一 SELECT 形态（含 null_guards/backfill），声明列包一层
    CASE——精确映射命中取映射值，其余非 NULL 取保守 default，NULL 沿用原守卫。
    只对缺行插（主键 NOT IN 目标），OR IGNORE 保幂等。返回 (救回行数, 降级列集)；
    无登记条目或列不在交集内＝(0, set())（不降级，行损如实保留）。

    不变量（review 钉死）：改写只可能救回「本列值即拒收原因」的行——本列值合法
    而行因其它列违约时，改写后仍插不进、行保持缺失，因此合法值不可能被实际
    落库成降级值；default 的误伤面止于「白费一次重插」，不产生数据篡改。
    """
    from migration.value_mappings import VALUE_MAPPINGS

    t = entry["table"]
    declared = {c: rule for (tab, c), rule in VALUE_MAPPINGS.items()
                if tab == t and c in entry["columns"]}
    if not declared:
        return 0, set()

    cols = list(entry["columns"])
    guards = entry.get("null_guards") or {}
    selects: list[str] = []
    params: list[str] = []
    hit_cols: set[str] = set()
    for c in cols:
        base = f'COALESCE("{c}", {guards[c]})' if c in guards else f'"{c}"'
        rule = declared.get(c)
        if rule is None:
            selects.append(base)
            continue
        branches = []
        for old, new in rule.mapping.items():
            branches.append(f'WHEN "{c}" = ? THEN ?')
            params.extend([old, new])
        if rule.default is not None:
            branches.append(f'WHEN "{c}" IS NOT NULL THEN ?')
            params.append(rule.default)
        if branches:
            selects.append("CASE " + " ".join(branches) + f' ELSE {base} END')
            hit_cols.add(c)
        else:
            selects.append(base)
    for cname, lit in (entry.get("backfill") or {}).items():
        cols.append(cname)
        selects.append(lit)
    pk_cols = [c for c in _table_pk_cols(t) if c in entry["columns"]]
    if not pk_cols:
        return 0, set()
    tup = ",".join(f'"{c}"' for c in pk_cols)
    cl = ",".join(f'"{c}"' for c in cols)
    sl = ",".join(selects)
    cur = tgt.execute(
        f'INSERT OR IGNORE INTO main."{t}" ({cl}) SELECT {sl} FROM mig_src."{t}" '
        f'WHERE ({tup}) NOT IN (SELECT {tup} FROM main."{t}")',
        params,
    )
    return max(cur.rowcount, 0), hit_cols


def _table_pk_cols(tname: str) -> list[str]:
    """主键列名表（存在性核对的按行配对键，支持复合主键的行值 IN）；无主键 → []。"""
    table = Base.metadata.tables.get(tname)
    if table is None:
        return []
    return [c.name for c in table.primary_key.columns]


def _count_id_churn_twins(tgt: sqlite3.Connection, entry: dict) -> int:
    """主键换血孪生计数（5.1.5）：源里缺于目标（按主键）的行中，有多少行的
    **非主键列内容**在目标逐字在场（NULL 安全 IS 全等）。

    只数不写——孪生意味着内容没丢（id 被新版重建），无需也不可重插
    （UNIQUE(章,序) 会吞掉重插）。无主键列或无非主键列 → 0（无从对拍）。
    """
    t = entry["table"]
    pk_cols = [c for c in _table_pk_cols(t) if c in entry["columns"]]
    if not pk_cols:
        return 0
    non_pk = [c for c in entry["columns"] if c not in pk_cols]
    if not non_pk:
        return 0
    tup = ",".join(f'"{c}"' for c in pk_cols)
    match = " AND ".join(f's."{c}" IS g."{c}"' for c in non_pk)
    row = tgt.execute(
        f'SELECT COUNT(*) FROM mig_src."{t}" s WHERE ({tup}) NOT IN '
        f'(SELECT {tup} FROM main."{t}") AND EXISTS ('
        f'SELECT 1 FROM main."{t}" g WHERE {match})'
    ).fetchone()
    return int(row[0])


def _has_table(con: sqlite3.Connection, name: str) -> bool:
    q = "SELECT name FROM sqlite_master WHERE type='table' AND name=?"
    parts = name.split(".")
    tbl = parts[-1].strip('"')
    row = con.execute(q, (tbl,)).fetchone()
    return row is not None
