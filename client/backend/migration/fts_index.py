"""FTS5 派生结构内省、目标库全量重建与就绪门禁（db-generation 3.3）。

口径：
- **不按固定表名清单**：每次从 ``sqlite_master`` 识别 ``USING fts5`` 虚表，
  再按 ``PRAGMA table_list`` 的 ``shadow`` 类型（旧 SQLite 退回 ``<虚表>_``
  前缀）收集 shadow 表；SQL 引用到虚表或其 shadow 的触发器同属 derived。
- **目标库通用搬运不复制**任何 FTS 虚表 / shadow / 触发器；迁移完成后
  （或应用启动/升级时）按目标 FTS 虚表全量重建索引。
- **失败不返回旧结果**：重建前先把持久状态置为 ``needs_rebuild``（崩溃也
  不会落回可读的旧代次）；失败时尽量清空该表索引，``require_fts_index_ready``
  / ``search_fts`` 抛可读的 :class:`FtsIndexNeedsRebuild`，不返回旧/空/半索引。
- 重建状态存 ``app_meta['fts.derived_index']``（app_meta 已在迁移显式排除
  登记中，不随源搬运，也不影响完整性判定）。

本模块不依赖任何具体产品搜索功能；当前仓尚无 FTS 表时所有入口均为 no-op。
"""
from __future__ import annotations

import json
import logging
import re
import sqlite3
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path

logger = logging.getLogger("migration")

FTS_INDEX_STATE_KEY = "fts.derived_index"
INDEX_NEEDS_REBUILD_MESSAGE = "搜索索引需要重建：请重启应用或重新执行旧数据迁移后再试"

_FTS_MODULE_RE = re.compile(
    r"\bUSING\s+[\"`\[]?(fts5vocab|fts5)(?![A-Za-z0-9_])", re.IGNORECASE
)
_CONTENT_OPTION_RE = re.compile(
    r"\bcontent\s*=\s*(?:'((?:[^']|'')*)'|\"((?:[^\"]|\"\")*)\"|([A-Za-z_][A-Za-z0-9_]*))",
    re.IGNORECASE,
)


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


class FtsIndexNeedsRebuild(RuntimeError):
    """派生索引未就绪（未重建/重建失败/半途）时的可读检索错误。"""

    def __init__(self, message: str = INDEX_NEEDS_REBUILD_MESSAGE, *,
                 detail: str | None = None):
        super().__init__(message)
        self.detail = detail


def quote_ident(name: str) -> str:
    return '"' + str(name).replace('"', '""') + '"'


# ── 内省 ──────────────────────────────────────────────────────────────────


def _fts_module(sql: str | None) -> str | None:
    if not sql:
        return None
    m = _FTS_MODULE_RE.search(sql)
    if not m:
        return None
    return m.group(1).lower()


def _content_option(sql: str | None) -> str | None:
    """FTS5 ``content=...`` 选项：None=不存在（普通内容表），''=contentless。"""
    if not sql:
        return None
    m = _CONTENT_OPTION_RE.search(sql)
    if not m:
        return None
    raw = next((g for g in m.groups() if g is not None), "")
    # 单/双引号包裹的值需要反转义；裸标识符原样返回
    if m.group(1) is not None:
        return raw.replace("''", "'")
    if m.group(2) is not None:
        return raw.replace('""', '"')
    return raw


def _strip_sql_literals(sql: str | None) -> str:
    """去掉注释与单引号字符串，余下用于标识符引用匹配。"""
    if not sql:
        return ""
    text = re.sub(r"/\*.*?\*/", " ", sql, flags=re.DOTALL)
    text = re.sub(r"--[^\n]*", " ", text)
    text = re.sub(r"'(?:[^']|'')*'", " ", text)
    return text


def _sql_identifiers(sql: str | None) -> set[str]:
    """SQL 中出现的标识符（含引号/方括号形式），统一转小写。"""
    cleaned = _strip_sql_literals(sql)
    out: set[str] = set()
    token_re = re.compile(
        r'"((?:[^"]|"")*)"'
        r"|`((?:[^`]|``)*)`"
        r"|\[([^\]]*)\]"
        r"|([A-Za-z_][A-Za-z0-9_$]*)"
    )
    for m in token_re.finditer(cleaned):
        raw = next((g for g in m.groups() if g is not None), "")
        if m.group(1) is not None:
            raw = raw.replace('""', '"')
        elif m.group(2) is not None:
            raw = raw.replace("``", "`")
        if raw:
            out.add(raw.lower())
    return out


def _explicit_derived_refs() -> set[str]:
    """显式登记的 FTS 派生 sidecar 表名（如 KB 检索计数表）——供触发器识别用。"""
    try:
        from migration.exclusions import derived_sidecar_table_names

        return set(derived_sidecar_table_names())
    except Exception:  # noqa: BLE001 —— 无 exclusions 上下文（独立工具）时降级
        return set()


def classify_fts(
    master_rows: Iterable[tuple],
    table_list_rows: Iterable[tuple] | None = None,
    *,
    extra_refs: Iterable[str] | None = None,
) -> dict:
    """纯函数：由 sqlite_master / PRAGMA table_list 行分类 FTS5 派生结构。

    ``master_rows`` 元素为 ``(type, name, tbl_name, sql)``；``table_list_rows``
    元素为 ``PRAGMA table_list`` 的 ``(schema, name, type, ...)`` 前缀行。
    后者不可用时退回 ``<虚表>_`` 前缀识别 shadow（SQLite 同族新增自动纳入）。
    ``extra_refs`` 是显式登记的派生 sidecar 表名：引用它们的触发器同样归
    derived（FTS 同步触发器只更新 sidecar 计数表、不直接引用虚表时靠它识别）。
    """
    rows = list(master_rows or [])
    extra = {str(n) for n in (extra_refs or ())}
    master_tables = {
        str(name) for typ, name, _tbl, _sql in rows if typ == "table"
    }
    virtual: dict[str, str] = {}
    for typ, name, _tbl, sql in rows:
        if typ != "table":
            continue
        module = _fts_module(sql)
        if module:
            virtual[str(name)] = module

    types: dict[str, str] = {}
    for row in table_list_rows or []:
        if len(row) < 3:
            continue
        # PRAGMA table_list: schema, name, type, ncol, wr, strict
        schema = str(row[0]).lower()
        if schema != "main":
            continue
        types[str(row[1])] = str(row[2]).lower()

    shadow: set[str] = set()
    for vname in virtual:
        prefix = vname + "_"
        found = {
            name for name, typ in types.items()
            if typ == "shadow" and name.startswith(prefix)
        }
        if types:
            # SQLite 可能只在部分新版本才把 FTS shadow 标为 shadow；某个虚表
            # 一个 shadow 都没标到时退回前缀（仅限 sqlite_master 实有的表）。
            if not found:
                found = {
                    n for n in master_tables
                    if n.startswith(prefix) and n not in virtual
                }
            shadow |= found
        else:
            shadow |= {
                n for n in master_tables if n.startswith(prefix) and n not in virtual
            }

    # 触发器：挂在虚表/shadow 上，或 SQL 引用到它们（同步 FTS 的触发器通常
    # 挂在内容表上，靠 SQL 引用识别）。显式登记的派生 sidecar 一并计入引用面。
    ref_names = set(virtual) | shadow | extra
    ref_lower = {n.lower() for n in ref_names}
    trigger_details: list[dict] = []
    for typ, name, tbl_name, sql in rows:
        if typ != "trigger":
            continue
        tbl = str(tbl_name or "")
        is_attached = tbl in ref_names
        is_referencing = bool(_sql_identifiers(sql) & ref_lower)
        if is_attached or is_referencing:
            trigger_details.append({"name": str(name), "table": tbl})

    vocab = sorted(n for n, m in virtual.items() if m == "fts5vocab")
    fts5 = sorted(n for n, m in virtual.items() if m == "fts5")
    return {
        "virtual_tables": sorted(virtual),
        "fts5_tables": fts5,
        "fts5_vocab_tables": vocab,
        "shadow_tables": sorted(shadow),
        "sidecar_tables": sorted(n for n in extra if n in master_tables),
        "triggers": sorted(d["name"] for d in trigger_details),
        "trigger_details": trigger_details,
        "modules": virtual,
    }


def _master_rows(con: sqlite3.Connection) -> list[tuple]:
    return [
        tuple(r)
        for r in con.execute(
            "SELECT type, name, tbl_name, sql FROM sqlite_master "
            "WHERE type IN ('table', 'trigger')"
        )
    ]


def _table_list_rows(con: sqlite3.Connection) -> list[tuple] | None:
    try:
        return [tuple(r) for r in con.execute("PRAGMA table_list")]
    except sqlite3.DatabaseError:
        return None


def introspect_fts(con: sqlite3.Connection) -> dict:
    """从连接内省 FTS5 虚表 / shadow / 触发器（每次实时，不缓存）。"""
    return classify_fts(
        _master_rows(con), _table_list_rows(con), extra_refs=_explicit_derived_refs()
    )


def introspect_fts_path(path: Path) -> dict:
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
        try:
            return introspect_fts(con)
        finally:
            con.close()
    except sqlite3.Error:
        return classify_fts([], None, extra_refs=_explicit_derived_refs())


# ── 持久状态 ──────────────────────────────────────────────────────────────


def _has_table(con: sqlite3.Connection, name: str) -> bool:
    row = con.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone()
    return row is not None


def _ensure_app_meta(con: sqlite3.Connection) -> None:
    con.execute(
        "CREATE TABLE IF NOT EXISTS app_meta (key TEXT PRIMARY KEY, value TEXT)"
    )


def read_fts_index_state(con: sqlite3.Connection) -> dict | None:
    if not _has_table(con, "app_meta"):
        return None
    try:
        row = con.execute(
            "SELECT value FROM app_meta WHERE key=?", (FTS_INDEX_STATE_KEY,)
        ).fetchone()
    except sqlite3.Error:
        return None
    if not row or not row[0]:
        return None
    try:
        value = json.loads(row[0])
    except (TypeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _write_state(con: sqlite3.Connection, state: dict) -> None:
    _ensure_app_meta(con)
    con.execute(
        "INSERT INTO app_meta (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (FTS_INDEX_STATE_KEY, json.dumps(state, ensure_ascii=False, default=str)),
    )
    con.commit()


def _state_ok_names(state: dict | None) -> set[str]:
    if not isinstance(state, dict) or state.get("status") != "ok":
        return set()
    out: set[str] = set()
    for entry in state.get("tables") or []:
        if isinstance(entry, dict) and entry.get("status") == "ok" and entry.get("name"):
            out.add(str(entry["name"]))
    return out


# ── 重建 ──────────────────────────────────────────────────────────────────


def _sqlite_master_sql(con: sqlite3.Connection, name: str) -> str | None:
    row = con.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone()
    return str(row[0]) if row and row[0] else None


def _columns(con: sqlite3.Connection, name: str) -> list[str]:
    try:
        return [str(r[1]) for r in con.execute(f"PRAGMA table_info({quote_ident(name)})")]
    except sqlite3.Error:
        return []


def _rebuild_fts5_table(
    con: sqlite3.Connection, name: str, *, source_con: sqlite3.Connection | None = None
) -> None:
    sql = _sqlite_master_sql(con, name)
    content = _content_option(sql)
    qname = quote_ident(name)
    if content is not None and content.strip() == "":
        # contentless FTS5 不保存可回放内容，无法全量重建（除非产品另存源表）。
        raise RuntimeError(f"contentless FTS5 表 {name} 无法从内容源重建")

    if content is not None:
        # 外置内容表：FTS5 'rebuild' 从 content=... 指明的目标表全量重灌。
        con.execute(f"INSERT INTO {qname} ({qname}) VALUES ('rebuild')")
        return

    # 普通内容型 FTS5：虚表自身就是内容载体。目标表若为空/缺本次源行，先按
    # 源虚表行补齐（只读源虚表，不复制 shadow/触发器），再整表 rebuild。
    if source_con is not None:
        source_sql = None
        try:
            row = source_con.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (name,)
            ).fetchone()
            source_sql = row[0] if row else None
        except sqlite3.Error:
            source_sql = None
        if source_sql and _fts_module(source_sql) == "fts5":
            t_cols = _columns(con, name)
            s_cols = _columns(source_con, name)
            common = [c for c in t_cols if c in set(s_cols)]
            select_cols = ", ".join(quote_ident(c) for c in common)
            try:
                rows = source_con.execute(
                    f"SELECT rowid{', ' + select_cols if select_cols else ''} "
                    f"FROM {quote_ident(name)}"
                ).fetchall()
            except sqlite3.Error:
                rows = []
            if rows:
                # 按 rowid 用源内容覆盖目标同 id 行（保留目标独有的其它行）。
                con.executemany(
                    f"DELETE FROM {qname} WHERE rowid = ?", [(r[0],) for r in rows]
                )
                if common:
                    placeholders = ", ".join("?" for _ in range(len(common) + 1))
                    col_sql = ", ".join(
                        ["rowid", *(quote_ident(c) for c in common)]
                    )
                    con.executemany(
                        f"INSERT INTO {qname} ({col_sql}) VALUES ({placeholders})", rows
                    )
    con.execute(f"INSERT INTO {qname} ({qname}) VALUES ('rebuild')")


def _invalidate_fts5_table(con: sqlite3.Connection, name: str) -> None:
    """尽力使旧索引内容不可检索（状态门禁之外的第二道防线）。"""
    qname = quote_ident(name)
    sql = _sqlite_master_sql(con, name)
    content = _content_option(sql)
    try:
        if content is None:
            # 普通内容型：DELETE 清空内容＋索引
            con.execute(f"DELETE FROM {qname}")
        else:
            # external content / contentless：优先 delete-all（只清索引，不动内容表）
            try:
                con.execute(f"INSERT INTO {qname} ({qname}) VALUES ('delete-all')")
            except sqlite3.Error:
                con.execute(f"DELETE FROM {qname}")
        con.commit()
    except sqlite3.Error as exc:  # noqa: BLE001 —— 失效尽力而为，状态门禁仍拦截
        logger.warning("event=fts_index_invalidate_failed table=%s err=%s", name, exc)


def _product_rebuild_hook(name: str):
    """按虚表名取产品级全量重建 hook（kb_search_fts → 从 KB 源表重灌）。"""
    try:
        from kb.search_index import KB_FTS_TABLE, rebuild_kb_fts_connection
    except Exception:  # noqa: BLE001 —— 无 KB 模块时纯通用 FTS 行为不变
        return None
    if name == KB_FTS_TABLE:
        return rebuild_kb_fts_connection
    return None


def rebuild_derived_indexes(
    con: sqlite3.Connection, *, source_con: sqlite3.Connection | None = None
) -> dict:
    """重建目标库全部 FTS5 虚表索引；返回结果字典且不抛常规 SQLite 错误。

    结果：``{ok, status, generation, revision, rebuilt, failed, error, updated_at}``。
    无 FTS 虚表时 status=``not_applicable`` 且不改动状态。
    """
    info = introspect_fts(con)
    names = list(info["virtual_tables"])
    if not names:
        prev = read_fts_index_state(con) or {}
        gen = int(prev.get("generation") or 0)
        return {
            "ok": True, "status": "not_applicable", "generation": gen,
            "revision": gen, "rebuilt": [], "failed": [], "error": None,
            "updated_at": _now_iso(),
        }

    prev = read_fts_index_state(con) or {}
    prev_gen = int(prev.get("generation") or 0)
    pending_tables = [
        {"name": n, "module": info["modules"].get(n), "status": "pending", "error": None}
        for n in names
    ]
    # 重建开始前先持久化失效态：进程中途崩溃也不会留下可误用的旧代次状态。
    try:
        _write_state(con, {
            "status": "needs_rebuild", "generation": prev_gen,
            "tables": pending_tables, "error": None, "updated_at": _now_iso(),
        })
    except sqlite3.Error as exc:
        return {
            "ok": False, "status": "needs_rebuild", "generation": prev_gen,
            "revision": prev_gen, "rebuilt": [], "failed": [{"table": "*", "error": str(exc)}],
            "error": str(exc), "updated_at": _now_iso(),
        }

    rebuilt: list[str] = []
    failed: list[dict] = []
    table_states: list[dict] = []
    for name in names:
        module = info["modules"].get(name)
        if module != "fts5":
            # fts5vocab 是从 FTS5 派生的只读虚表视图，本身无需 'rebuild' 命令；
            # 其可用性由底层 fts5 表的就绪状态决定。
            table_states.append({"name": name, "module": module, "status": "ok",
                                 "error": None})
            continue
        try:
            hook = _product_rebuild_hook(name)
            if hook is not None:
                # 产品级派生索引：按源表全量重建（而不是只对虚表自身做 rebuild）。
                hook(con)
            else:
                _rebuild_fts5_table(con, name, source_con=source_con)
            con.commit()
        except Exception as exc:  # noqa: BLE001 —— 单表失败不影响其余表，最终整库不可用门禁
            con.rollback()
            failed.append({"table": name, "error": str(exc)})
            _invalidate_fts5_table(con, name)
            table_states.append({"name": name, "module": module, "status": "failed",
                                 "error": str(exc)})
            logger.warning("event=fts_index_rebuild_failed table=%s err=%s", name, exc)
        else:
            rebuilt.append(name)
            table_states.append({"name": name, "module": module, "status": "ok",
                                 "error": None})
            logger.info("event=fts_index_rebuilt table=%s", name)

    if failed:
        error = "; ".join(f"{f['table']}: {f['error']}" for f in failed)
        state = {
            "status": "needs_rebuild", "generation": prev_gen,
            "tables": table_states, "error": error, "updated_at": _now_iso(),
        }
        try:
            _write_state(con, state)
        except sqlite3.Error as exc:  # noqa: BLE001 —— 状态写入失败仍返回失败
            error = f"{error}; state_write_failed: {exc}"
        return {
            "ok": False, "status": "needs_rebuild", "generation": prev_gen,
            "revision": prev_gen, "rebuilt": rebuilt, "failed": failed,
            "error": error, "updated_at": _now_iso(),
        }

    generation = prev_gen + 1
    state = {
        "status": "ok", "generation": generation, "tables": table_states,
        "error": None, "updated_at": _now_iso(),
    }
    try:
        _write_state(con, state)
    except sqlite3.Error as exc:  # noqa: BLE001
        return {
            "ok": False, "status": "needs_rebuild", "generation": prev_gen,
            "revision": prev_gen, "rebuilt": rebuilt,
            "failed": [{"table": "*", "error": str(exc)}], "error": str(exc),
            "updated_at": _now_iso(),
        }
    return {
        "ok": True, "status": "ok", "generation": generation, "revision": generation,
        "rebuilt": rebuilt, "failed": [], "error": None, "updated_at": _now_iso(),
    }


def rebuild_derived_indexes_for_path(
    db_path: Path, *, source_db_path: Path | None = None
) -> dict:
    """跨进程/迁移入口：打开目标库（可写）并按需只读打开源库。"""
    target = Path(db_path)
    source_con: sqlite3.Connection | None = None
    try:
        con = sqlite3.connect(str(target), timeout=10)
        con.execute("PRAGMA busy_timeout=5000")
        try:
            if source_db_path is not None and Path(source_db_path).exists():
                try:
                    source_con = sqlite3.connect(
                        f"file:{Path(source_db_path)}?mode=ro", uri=True, timeout=5
                    )
                except sqlite3.Error:
                    source_con = None
            return rebuild_derived_indexes(con, source_con=source_con)
        finally:
            if source_con is not None:
                try:
                    source_con.close()
                except sqlite3.Error:
                    pass
            con.close()
    except sqlite3.Error as exc:
        logger.warning("event=fts_index_rebuild_error db=%s err=%s", target, exc)
        return {
            "ok": False, "status": "needs_rebuild", "generation": 0, "revision": 0,
            "rebuilt": [], "failed": [{"table": "*", "error": str(exc)}],
            "error": str(exc), "updated_at": _now_iso(),
        }


def maybe_rebuild_derived_indexes_on_startup(db_path: Path) -> dict:
    """启动/升级入口：有 FTS 表且未就绪（无状态/非 ok/新 FTS 表未覆盖）才重建。"""
    try:
        con = sqlite3.connect(str(db_path), timeout=10)
        con.execute("PRAGMA busy_timeout=5000")
    except sqlite3.Error as exc:
        return {"ok": False, "status": "failed", "error": str(exc), "rebuilt": [],
                "failed": [{"table": "*", "error": str(exc)}]}
    try:
        info = introspect_fts(con)
        names = set(info["virtual_tables"])
        if not names:
            return {"ok": True, "status": "not_applicable", "rebuilt": [], "failed": []}
        state = read_fts_index_state(con)
        ok_names = _state_ok_names(state)
        if state is not None and state.get("status") == "ok" and names <= ok_names:
            return {
                "ok": True, "status": "ready",
                "generation": int(state.get("generation") or 0),
                "revision": int(state.get("generation") or 0),
                "rebuilt": [], "failed": [],
            }
        result = rebuild_derived_indexes(con)
        return result
    except sqlite3.Error as exc:
        logger.warning("event=fts_index_startup_error db=%s err=%s", db_path, exc)
        return {"ok": False, "status": "needs_rebuild", "error": str(exc),
                "rebuilt": [], "failed": [{"table": "*", "error": str(exc)}]}
    finally:
        con.close()


# ── 检索就绪门禁 ──────────────────────────────────────────────────────────


def fts_index_status(con: sqlite3.Connection) -> dict:
    """当前 FTS 派生索引就绪状态（不抛错，供诊断/测试）。"""
    info = introspect_fts(con)
    names = set(info["virtual_tables"])
    state = read_fts_index_state(con) or {}
    ok_names = _state_ok_names(state)
    ready = (not names) or (
        state.get("status") == "ok" and names <= ok_names
    )
    return {
        "ready": bool(ready),
        "status": "not_applicable" if not names else (state.get("status") or "missing"),
        "generation": int(state.get("generation") or 0),
        "revision": int(state.get("generation") or 0),
        "error": state.get("error"),
        "virtual_tables": sorted(names),
        "missing_tables": sorted(names - ok_names),
    }


def require_fts_index_ready(con: sqlite3.Connection, table: str | None = None) -> dict:
    """检索前门禁：索引未就绪时抛可读的 FtsIndexNeedsRebuild（绝不返回旧结果）。"""
    info = introspect_fts(con)
    names = set(info["virtual_tables"])
    if not names:
        return {"status": "not_applicable"}
    if table is not None and table not in names:
        raise FtsIndexNeedsRebuild(
            f"搜索索引不存在或需重建：{table}", detail="unknown_fts_table"
        )
    state = read_fts_index_state(con) or {}
    ok_names = _state_ok_names(state)
    required = {table} if table else names
    if state.get("status") != "ok" or not required <= ok_names:
        detail = state.get("error") or "missing_or_stale"
        raise FtsIndexNeedsRebuild(detail=str(detail))
    return state


def search_fts(
    con: sqlite3.Connection, table: str, query: str, *, limit: int = 50
) -> list[dict]:
    """通用 FTS5 检索 helper（未来产品搜索路径的统一入口）。

    索引未重建/重建失败/半途 → 抛 FtsIndexNeedsRebuild，而不是返回旧/空结果。
    """
    info = introspect_fts(con)
    names = set(info["virtual_tables"])
    if table not in names:
        raise FtsIndexNeedsRebuild(
            f"搜索索引不存在或需重建：{table}", detail="unknown_fts_table"
        )
    require_fts_index_ready(con, table)
    qname = quote_ident(table)
    cur = con.execute(
        f"SELECT rowid, * FROM {qname} WHERE {qname} MATCH ? LIMIT ?",
        (query, max(0, int(limit))),
    )
    col_names = [d[0] for d in cur.description or []]
    return [dict(zip(col_names, row, strict=False)) for row in cur.fetchall()]
