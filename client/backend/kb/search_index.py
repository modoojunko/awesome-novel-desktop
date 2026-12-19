"""知识检索派生索引（c-agent-kb-memory 1.2）——SQLite FTS5＋修订号＋增量/重建。

口径：
- **源表是事实源**：`kb_entries` / `kb_knowledge_instances` / `kb_knowledge_aliases`
  / `kb_book_entries` / `kb_baseline_entries` / `kb_baseline_overlays` 永不从本索引
  反推；本模块只做派生投影，随时可整段 DELETE＋重建。
- **索引表** ``kb_search_fts`` 是普通内容型 FTS5 虚表；中文按「CJK 单字＋二元组
  空格分隔、ASCII 词小写」预分词后写入 search_text（unicode61 才能命中两字中文），
  ``raw_text`` 留原文用于展示；其余列（来源/归属/适用条件/rev…）作 UNINDEXED
  过滤投影。排序 = bm25（`-bm25()` 越大越相关）＋doc_key 稳定次序。
- **修订号**：源表上的同步触发器把 ``kb_search_fts_counters`` 的按域计数与全局
  ``revision`` 单调 +1；检索前比较按域计数决定「整域增量重灌」（只重算变了的域：
  account / baseline / book），不靠调用方记得手动调同步。SQLite 触发器对 ORM 与
  原生 SQL 写入都生效。
- **损坏自愈**：全文虚表缺失/内容行数不一致/MATCH 抛错时，整表 DROP 后重建；失败
  把状态置 ``needs_rebuild`` 并清空旧索引，随后抛可读 :class:`FtsIndexNeedsRebuild`，
  绝不返回旧/空/半索引冒充正常。
- **迁移派生登记**：``kb_search_fts``（USING fts5）＋其 shadow 由
  ``migration.fts_index`` 从 sqlite_master 自动识别；同步触发器更新
  ``kb_search_fts_counters``（在 ``migration.exclusions`` 显式登记为 derived
  sidecar），所以内省也会把引用它的触发器归 derived。目标库不复制本索引；
  启动/迁移后的全量重建由 :func:`rebuild_kb_fts_connection`（migration hook）/
  首次检索负责。

状态：``app_meta['kb.fts.state']`` = ``{status, schema, revision, generation,
domains: {account, baseline, book}, doc_count, error, updated_at}``。
``app_meta`` 本就在 db-generation 显式排除登记里，不随源搬运（状态清零→重建）。
"""
from __future__ import annotations

import json
import logging
import re
from datetime import UTC, datetime
from typing import Any

logger = logging.getLogger("migration")

KB_FTS_TABLE = "kb_search_fts"
KB_FTS_COUNTERS_TABLE = "kb_search_fts_counters"
KB_FTS_STATE_KEY = "kb.fts.state"
KB_FTS_SCHEMA = "kb-fts-v1"
KB_FTS_REBUILD_MESSAGE = (
    "知识搜索索引需要重建：请执行 `python -m kb.rebuild_fts` 或重启应用后再试"
)

_DOMAINS = ("account", "baseline", "book")
_DOMAIN_SOURCES = {
    "account": ("account", "instance"),
    "baseline": ("baseline", "overlay"),
    "book": ("book",),
}

_FTS_SHADOW_SUFFIXES = ("_data", "_idx", "_content", "_docsize", "_config")

_FTS_COLUMNS = (
    "doc_key", "entry_id", "source", "parent_entry_id", "instance_id", "user_id",
    "novel_id", "genre", "concept", "concept_id", "title", "summary", "when_json",
    "payload_json", "rev", "src_kind", "src_key", "overlaid", "updated_at",
    "raw_text", "search_text",
)

# (表, 域, 触发器短名)
_TRIGGER_TABLES = (
    ("kb_entries", "account", "account_entries"),
    ("kb_knowledge_instances", "account", "account_instances"),
    ("kb_knowledge_aliases", "account", "account_aliases"),
    ("kb_baseline_entries", "baseline", "baseline_entries"),
    ("kb_baseline_overlays", "baseline", "baseline_overlays"),
    ("kb_book_entries", "book", "book_entries"),
)
_TRIGGER_PREFIX = "kb_search_trg_"

_ASCII_RE = re.compile(r"[A-Za-z0-9_]+")
_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]+")


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def quote_ident(name: str) -> str:
    return '"' + str(name).replace('"', '""') + '"'


# ── 中文预分词 ─────────────────────────────────────────────────────────────


def search_tokens(text: Any) -> list[str]:
    """CJK 单字＋二元组、ASCII 词小写。索引与查询共用同一口径。

    中文无空格：FTS5 unicode61 把整段连续汉字当单个 token（「雨巷」查不到长句),
    trigram 又要 ≥3 字才行。预分词成 ``雨 巷 雨巷`` 后，查询「雨巷」能命中长句，
    单字/两字词都不落空。
    """
    raw = str(text or "")
    out: list[str] = [w.lower() for w in _ASCII_RE.findall(raw)]
    for run in _CJK_RE.findall(raw):
        out.extend(run)
        out.extend(run[i:i + 2] for i in range(len(run) - 1))
    return out


def search_text(text: Any) -> str:
    return " ".join(search_tokens(text))


def match_expression(query: Any) -> tuple[str, list[str]]:
    """查询 → (FTS5 MATCH 表达式, tokens)。空查询返回 ("", [])。"""
    seen: dict[str, None] = {}
    for tok in search_tokens(query):
        seen.setdefault(tok, None)
    toks = list(seen)
    if not toks:
        return "", []
    # 所有 token 以 OR 组合：CJK 二元组可分别命中，bm25 按命中多少排序。
    return " OR ".join(toks), toks


# ── 纯函数：源行 → 索引文档 ─────────────────────────────────────────────────


def _s(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, str):
        return v
    return str(v)


def _clip_summary(text: Any, limit: int = 160) -> str:
    s = _s(text).strip()
    if len(s) <= limit:
        return s
    return s[:limit].rstrip() + "…"


def _make_doc(
    *, doc_key: str, entry_id: str, source: str,
    title: str = "", body: str = "", summary: str = "",
    parent_entry_id: str = "", instance_id: str = "", user_id: str = "",
    novel_id: str = "", genre: str = "", concept: str = "", concept_id: str = "",
    when_json: str = "{}", payload_json: str = "{}", rev: int = 1,
    src_kind: str = "", src_key: str = "", overlaid: int = 0,
    updated_at: Any = "",
) -> dict:
    title_s = _s(title)
    body_s = _s(body)
    # 标题 token 双份加权（不用列权重，方便任意 FTS5 构建）。
    toks = search_tokens(title_s) + search_tokens(title_s) + search_tokens(body_s)
    return {
        "doc_key": doc_key,
        "entry_id": entry_id,
        "source": source,
        "parent_entry_id": parent_entry_id,
        "instance_id": instance_id,
        "user_id": user_id,
        "novel_id": novel_id,
        "genre": genre,
        "concept": concept,
        "concept_id": concept_id,
        "title": title_s,
        "summary": summary or _clip_summary(body_s),
        "when_json": _s(when_json) or "{}",
        "payload_json": _s(payload_json) or "{}",
        "rev": int(rev or 0),
        "src_kind": src_kind,
        "src_key": src_key,
        "overlaid": int(overlaid),
        "updated_at": _s(updated_at),
        "raw_text": (title_s + "\n" + body_s).strip(),
        "search_text": " ".join(toks),
    }


def build_account_documents(
    entries: list[dict], aliases: list[dict], instances: list[dict],
) -> list[dict]:
    aliases_by: dict[str, list[str]] = {}
    for row in aliases:
        aliases_by.setdefault(_s(row.get("knowledge_id")), []).append(_s(row.get("alias")))
    inst_by: dict[str, list[dict]] = {}
    for row in instances:
        inst_by.setdefault(_s(row.get("knowledge_id")), []).append(row)

    docs: list[dict] = []
    by_id: dict[str, dict] = {}
    for e in entries:
        eid = _s(e.get("id"))
        if not eid:
            continue
        by_id[eid] = e
        alias_text = " ".join(aliases_by.get(eid, []))
        body = "\n".join([
            _s(e.get("instruction")), _s(e.get("definition")), _s(e.get("example")),
            _s(e.get("negative_example")), _s(e.get("payload_json")),
            _s(e.get("when_json")), alias_text,
        ])
        docs.append(_make_doc(
            doc_key=f"account:{eid}", entry_id=eid, source="account",
            title=_s(e.get("title")), body=body,
            summary=_clip_summary(e.get("definition") or e.get("instruction")),
            user_id=_s(e.get("user_id")), genre=_s(e.get("genre")),
            concept=_s(e.get("concept")), concept_id=_s(e.get("concept_id")),
            when_json=_s(e.get("when_json")) or "{}",
            payload_json=_s(e.get("payload_json")) or "{}",
            rev=int(e.get("rev") or 0), src_kind=_s(e.get("src_kind")),
            src_key=_s(e.get("src_key")), updated_at=e.get("updated_at"),
        ))
        for inst in inst_by.get(eid, []):
            iid = _s(inst.get("id"))
            if not iid:
                continue
            inst_body = "\n".join([
                _s(inst.get("text")), _s(inst.get("quote")),
                _s(inst.get("fields_json")), _s(inst.get("source_novel")),
                _s(inst.get("source_chapter")), _s(e.get("title")),
                _s(e.get("instruction")), _s(e.get("definition")),
                _s(e.get("payload_json")), _s(e.get("when_json")), alias_text,
            ])
            docs.append(_make_doc(
                doc_key=f"instance:{iid}", entry_id=iid, source="instance",
                parent_entry_id=eid, instance_id=iid,
                title=_s(e.get("title")), body=inst_body,
                summary=_clip_summary(inst.get("text") or inst.get("quote")),
                user_id=_s(e.get("user_id")), genre=_s(e.get("genre")),
                concept=_s(e.get("concept")), concept_id=_s(e.get("concept_id")),
                when_json=_s(e.get("when_json")) or "{}",
                payload_json=_s(inst.get("fields_json")) or "{}",
                rev=int(e.get("rev") or 0),
                src_kind=_s(inst.get("source_kind")),
                src_key=_s(e.get("src_key")), updated_at=inst.get("updated_at"),
            ))
    return docs


def build_book_documents(rows: list[dict]) -> list[dict]:
    docs: list[dict] = []
    for b in rows:
        bid = _s(b.get("id"))
        if not bid:
            continue
        body = "\n".join([
            _s(b.get("instruction")), _s(b.get("definition")), _s(b.get("example")),
            _s(b.get("negative_example")), _s(b.get("payload_json")),
            _s(b.get("when_json")),
        ])
        docs.append(_make_doc(
            doc_key=f"book:{bid}", entry_id=bid, source="book",
            title=_s(b.get("title")), body=body,
            summary=_clip_summary(b.get("definition") or b.get("instruction")),
            user_id=_s(b.get("user_id")), novel_id=_s(b.get("novel_id")),
            genre=_s(b.get("genre")), concept=_s(b.get("concept")),
            concept_id=_s(b.get("concept_id")),
            when_json=_s(b.get("when_json")) or "{}",
            payload_json=_s(b.get("payload_json")) or "{}",
            rev=int(b.get("rev") or 0), src_kind=_s(b.get("src_kind")),
            src_key=_s(b.get("src_key")), updated_at=b.get("updated_at"),
        ))
    return docs


def build_baseline_documents(baseline: list[dict], overlays: list[dict]) -> list[dict]:
    docs: list[dict] = []
    base_by_key: dict[str, dict] = {}
    for b in baseline:
        eid = _s(b.get("entry_id"))
        if not eid:
            continue
        key = _s(b.get("src_key"))
        base_by_key[key] = b
        body = "\n".join([
            _s(b.get("instruction")), _s(b.get("example")), _s(b.get("payload_json")),
            _s(b.get("when_json")), _s(b.get("kind")), _s(b.get("node_key")),
        ])
        docs.append(_make_doc(
            doc_key=f"baseline:{eid}", entry_id=eid, source="baseline",
            title=_s(b.get("title")), body=body,
            summary=_clip_summary(b.get("instruction")),
            genre=_s(b.get("genre")), concept=_s(b.get("concept")),
            concept_id=f"{_s(b.get('genre'))}:{_s(b.get('concept'))}",
            when_json=_s(b.get("when_json")) or "{}",
            payload_json=_s(b.get("payload_json")) or "{}",
            src_kind="baseline", src_key=key, updated_at=b.get("published_at"),
        ))
    for ov in overlays:
        if _s(ov.get("action")) != "edit":
            continue
        content = _s(ov.get("content")).strip()
        if not content:
            continue
        key = _s(ov.get("src_key"))
        b = base_by_key.get(key)
        if b is None:
            continue
        uid = _s(ov.get("user_id"))
        body = "\n".join([
            content, _s(b.get("title")), _s(b.get("payload_json")),
            _s(b.get("when_json")),
        ])
        docs.append(_make_doc(
            doc_key=f"overlay:{uid}:{key}", entry_id=_s(b.get("entry_id")),
            source="overlay", title=_s(b.get("title")), body=body,
            summary=_clip_summary(content), user_id=uid,
            genre=_s(b.get("genre")), concept=_s(b.get("concept")),
            concept_id=f"{_s(b.get('genre'))}:{_s(b.get('concept'))}",
            when_json=_s(b.get("when_json")) or "{}",
            payload_json=_s(b.get("payload_json")) or "{}",
            src_kind="baseline", src_key=key, overlaid=1,
            updated_at=ov.get("updated_at"),
        ))
    return docs


# ── SQL 口径（同步/异步共用）──────────────────────────────────────────────

_ENTRY_SELECT = (
    "SELECT id, user_id, genre, concept, concept_id, title, instruction, example, "
    "negative_example, definition, payload_json, when_json, rev, src_kind, src_key, "
    "updated_at, origin FROM kb_entries "
    "WHERE status = 'active' AND archived_at IS NULL"
)
_INSTANCE_SELECT = (
    "SELECT id, knowledge_id, text, source_kind, source_novel, source_chapter, quote, "
    "fields_json, sort, updated_at FROM kb_knowledge_instances"
)
_ALIAS_SELECT = "SELECT knowledge_id, alias FROM kb_knowledge_aliases"
_BOOK_SELECT = (
    "SELECT id, novel_id, user_id, genre, concept, concept_id, title, instruction, "
    "example, negative_example, definition, payload_json, when_json, rev, src_kind, "
    "src_key, updated_at FROM kb_book_entries WHERE status = 'active'"
)
_BASELINE_SELECT = (
    "SELECT entry_id, src_key, genre, concept, title, instruction, payload_json, "
    "when_json, example, kind, node_key, published_at FROM kb_baseline_entries"
)
_OVERLAY_SELECT = (
    "SELECT user_id, src_key, action, content, updated_at FROM kb_baseline_overlays"
)


def _fts_create_sql() -> str:
    cols = []
    for name in _FTS_COLUMNS:
        if name == "search_text":
            cols.append(name)
        else:
            cols.append(f"{name} UNINDEXED")
    return (
        f"CREATE VIRTUAL TABLE IF NOT EXISTS {KB_FTS_TABLE} USING fts5("
        + ", ".join(cols)
        + ", tokenize='unicode61 remove_diacritics 2')"
    )


def _counters_create_sql() -> str:
    return (
        f"CREATE TABLE IF NOT EXISTS {KB_FTS_COUNTERS_TABLE} "
        "(key TEXT PRIMARY KEY, value INTEGER NOT NULL)"
    )


def _trigger_sql(table: str, domain: str, short: str, timing: str) -> str:
    name = f"{_TRIGGER_PREFIX}{short}_{timing.lower()}"
    return (
        f"CREATE TRIGGER IF NOT EXISTS {quote_ident(name)} AFTER {timing} ON "
        f"{quote_ident(table)} BEGIN "
        f"UPDATE {KB_FTS_COUNTERS_TABLE} SET value = value + 1 "
        f"WHERE key = '{domain}'; "
        f"UPDATE {KB_FTS_COUNTERS_TABLE} SET value = value + 1 "
        "WHERE key = 'revision'; END"
    )


def _trigger_names() -> list[str]:
    out = []
    for _table, _domain, short in _TRIGGER_TABLES:
        for timing in ("INSERT", "UPDATE", "DELETE"):
            out.append(f"{_TRIGGER_PREFIX}{short}_{timing.lower()}")
    return out


def _schema_statements(present_tables: set[str]) -> list[str]:
    stmts = [
        "CREATE TABLE IF NOT EXISTS app_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
        _fts_create_sql(),
        _counters_create_sql(),
    ]
    for key in _DOMAINS:
        stmts.append(
            f"INSERT OR IGNORE INTO {KB_FTS_COUNTERS_TABLE} (key, value) "
            f"VALUES ('{key}', 0)"
        )
    stmts.append(
        f"INSERT OR IGNORE INTO {KB_FTS_COUNTERS_TABLE} (key, value) "
        "VALUES ('revision', 0)"
    )
    for table, domain, short in _TRIGGER_TABLES:
        if table not in present_tables:
            continue
        for timing in ("INSERT", "UPDATE", "DELETE"):
            stmts.append(_trigger_sql(table, domain, short, timing))
    return stmts


def _insert_doc_sql() -> str:
    cols = ", ".join(_FTS_COLUMNS)
    vals = ", ".join(f":{c}" for c in _FTS_COLUMNS)
    return f"INSERT INTO {KB_FTS_TABLE} ({cols}) VALUES ({vals})"


def _state_upsert_sql() -> str:
    return (
        "INSERT INTO app_meta (key, value) VALUES (:key, :value) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value"
    )


def _doc_tuple(doc: dict) -> tuple:
    return tuple(doc.get(c) for c in _FTS_COLUMNS)


def _normalize_state(raw: Any) -> dict | None:
    if not raw:
        return None
    try:
        state = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return state if isinstance(state, dict) else None


def _state_is_ok(state: dict | None) -> bool:
    return bool(
        isinstance(state, dict)
        and state.get("status") == "ok"
        and state.get("schema") == KB_FTS_SCHEMA
    )


def _counter_state(counters: dict[str, int]) -> dict[str, int]:
    return {d: int(counters.get(d) or 0) for d in _DOMAINS}


# ── 同步连接 API（迁移 hook / CLI / 启动）──────────────────────────────────


def _sqlite_rows(con, sql: str) -> list[dict]:
    cur = con.execute(sql)
    cols = [d[0] for d in cur.description or []]
    return [dict(zip(cols, row, strict=False)) for row in cur.fetchall()]


def _sync_present_tables(con) -> set[str]:
    try:
        return {
            str(r[0]) for r in con.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
    except Exception:
        return set()


def _sync_trigger_count(con) -> int:
    try:
        return int(con.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE type = 'trigger' "
            "AND name LIKE 'kb_search_trg_%'"
        ).fetchone()[0])
    except Exception:
        return 0


def ensure_kb_search_schema_sync(con) -> None:
    present = _sync_present_tables(con)
    for stmt in _schema_statements(present):
        con.execute(stmt)
    con.commit()


def ensure_kb_search_schema_for_path(db_path) -> None:
    """应用启动入口：建/修 FTS 虚表、计数表与同步触发器（不重建内容）。"""
    import sqlite3
    from pathlib import Path

    con = sqlite3.connect(str(Path(db_path)), timeout=10)
    con.execute("PRAGMA busy_timeout=5000")
    try:
        ensure_kb_search_schema_sync(con)
    finally:
        con.close()


def _sync_read_state(con) -> dict | None:
    try:
        row = con.execute(
            "SELECT value FROM app_meta WHERE key = ?", (KB_FTS_STATE_KEY,)
        ).fetchone()
    except Exception:
        return None
    return _normalize_state(row[0] if row else None)


def _sync_write_state(con, state: dict) -> None:
    con.execute(_state_upsert_sql(), {
        "key": KB_FTS_STATE_KEY,
        "value": json.dumps(state, ensure_ascii=False, default=str),
    })


def _sync_counters(con) -> dict[str, int]:
    try:
        rows = con.execute(
            f"SELECT key, value FROM {KB_FTS_COUNTERS_TABLE}"
        ).fetchall()
    except Exception:
        return {"revision": 0, **_counter_state({})}
    out = {str(k): int(v or 0) for k, v in rows}
    out.setdefault("revision", 0)
    for d in _DOMAINS:
        out.setdefault(d, 0)
    return out


def _sync_collect_docs(con, domain: str) -> list[dict]:
    if domain == "account":
        entries = _sqlite_rows(con, _ENTRY_SELECT)
        return build_account_documents(
            entries, _sqlite_rows(con, _ALIAS_SELECT),
            _sqlite_rows(con, _INSTANCE_SELECT),
        )
    if domain == "book":
        return build_book_documents(_sqlite_rows(con, _BOOK_SELECT))
    if domain == "baseline":
        return build_baseline_documents(
            _sqlite_rows(con, _BASELINE_SELECT), _sqlite_rows(con, _OVERLAY_SELECT)
        )
    raise ValueError(f"unknown kb search domain: {domain}")


def _sync_replace_domain(con, domain: str) -> int:
    sources = _DOMAIN_SOURCES[domain]
    qs = ", ".join("?" for _ in sources)
    con.execute(
        f"DELETE FROM {KB_FTS_TABLE} WHERE source IN ({qs})", tuple(sources)
    )
    docs = _sync_collect_docs(con, domain)
    if docs:
        cols = ", ".join(_FTS_COLUMNS)
        ph = ", ".join("?" for _ in _FTS_COLUMNS)
        con.executemany(
            f"INSERT INTO {KB_FTS_TABLE} ({cols}) VALUES ({ph})",
            [_doc_tuple(d) for d in docs],
        )
    return len(docs)


def _sync_doc_count(con) -> int:
    return int(con.execute(f"SELECT COUNT(*) FROM {KB_FTS_TABLE}").fetchone()[0])


def _sync_bump_revision(con, prev_rev: int) -> int:
    counters = _sync_counters(con)
    rev = max(int(counters.get("revision") or 0), prev_rev + 1)
    con.execute(
        f"UPDATE {KB_FTS_COUNTERS_TABLE} SET value = ? WHERE key = 'revision'",
        (rev,),
    )
    return rev


def rebuild_kb_fts_connection(con) -> dict:
    """迁移 hook/CLI 用：按源表整库全量重建（同步 sqlite3 连接）。

    失败时（异常上抛）状态已置 needs_rebuild 且旧索引已清空。
    """
    ensure_kb_search_schema_sync(con)
    prev = _sync_read_state(con) or {}
    prev_gen = int(prev.get("generation") or 0)
    prev_rev = int(prev.get("revision") or 0)
    _sync_write_state(con, {
        "status": "needs_rebuild", "schema": KB_FTS_SCHEMA,
        "generation": prev_gen, "revision": prev_rev, "domains": {},
        "doc_count": 0, "error": None, "updated_at": _now_iso(),
    })
    con.commit()
    try:
        con.execute(f"DELETE FROM {KB_FTS_TABLE}")
        total = 0
        for domain in _DOMAINS:
            total += _sync_replace_domain(con, domain)
        counters = _sync_counters(con)
        rev = _sync_bump_revision(con, prev_rev)
        state = {
            "status": "ok", "schema": KB_FTS_SCHEMA, "generation": prev_gen + 1,
            "revision": rev, "domains": _counter_state(counters),
            "doc_count": total, "error": None, "updated_at": _now_iso(),
        }
        _sync_write_state(con, state)
        con.commit()
        return {"ok": True, **state}
    except Exception as exc:  # noqa: BLE001 —— 失败必须落 needs_rebuild 再上抛
        try:
            con.rollback()
        except Exception:
            pass
        _sync_fail_index(con, exc)
        raise


def _kb_fts_shadow_names() -> tuple[str, ...]:
    return tuple(f"{KB_FTS_TABLE}{suffix}" for suffix in _FTS_SHADOW_SUFFIXES)


def force_remove_kb_fts_vtable_sync(con) -> None:
    """极端损坏兜底：用 writable_schema 摘掉无法 DROP 的 FTS5 虚表。

    老版本 SQLite 在 shadow 缺失/损坏时可能让常规 ``DROP TABLE`` 报
    ``vtable constructor failed``；此时同一连接连普通 SQL 都可能无法准备。
    只删 kb_search_fts 的 sqlite_master 表项（不动计数器/其它表），刷新 schema
    cookie 后再把残留 shadow 当普通表 DROP（不让页泄漏、避免随后
    ``PRAGMA integrity_check`` 报 never used）。只用于派生索引，不触碰源表。
    """
    row = con.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (KB_FTS_TABLE,),
    ).fetchone()
    if row is not None:
        con.execute("PRAGMA writable_schema = ON")
        con.execute(
            "DELETE FROM sqlite_master WHERE type = 'table' AND name = ?",
            (KB_FTS_TABLE,),
        )
        con.execute("PRAGMA writable_schema = OFF")
        try:
            ver = con.execute("PRAGMA schema_version").fetchone()
            if ver is not None:
                con.execute(f"PRAGMA schema_version = {int(ver[0]) + 1}")
        except Exception:  # noqa: BLE001
            pass
        con.commit()
    for name in _kb_fts_shadow_names():
        try:
            con.execute(f"DROP TABLE IF EXISTS {quote_ident(name)}")
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "event=kb_fts_force_drop_shadow_failed table=%s err=%s", name, exc
            )
    con.commit()


def force_remove_kb_fts_vtable_for_path(db_path) -> None:
    """force_remove_kb_fts_vtable_sync 的路径入口（供 async 查询自愈用）。"""
    import sqlite3
    from pathlib import Path

    con = sqlite3.connect(str(Path(db_path)), timeout=10)
    con.execute("PRAGMA busy_timeout=5000")
    try:
        force_remove_kb_fts_vtable_sync(con)
    finally:
        con.close()


def _async_session_db_path(db) -> str | None:
    """取 async session 绑定的 SQLite 文件路径；内存库/URI 返回 None。"""
    try:
        url = getattr(db.get_bind(), "url", None)
        database = getattr(url, "database", None)
        if database and database != ":memory:" and not str(database).startswith("file:"):
            return str(database)
    except Exception:  # noqa: BLE001
        pass
    return None


def _sync_fail_index(con, exc: Exception) -> None:
    """失败后清掉旧索引并持久 needs_rebuild 状态（尽力而为）。"""
    cleared = False
    try:
        con.execute(f"DELETE FROM {KB_FTS_TABLE}")
        con.commit()
        cleared = True
    except Exception:  # noqa: BLE001 —— 损坏时 DELETE 也可能无法准备
        try:
            con.rollback()
        except Exception:
            pass
    if not cleared:
        try:
            con.execute(f"DROP TABLE IF EXISTS {KB_FTS_TABLE}")
            con.commit()
            cleared = True
        except Exception:  # noqa: BLE001
            try:
                con.rollback()
            except Exception:
                pass
    if not cleared:
        try:
            force_remove_kb_fts_vtable_sync(con)
        except Exception as force_exc:  # noqa: BLE001
            logger.warning("event=kb_fts_sync_force_remove_failed err=%s", force_exc)
    try:
        con.execute(_state_upsert_sql(), {
            "key": KB_FTS_STATE_KEY,
            "value": json.dumps({
                "status": "needs_rebuild", "schema": KB_FTS_SCHEMA,
                "generation": 0, "revision": 0, "domains": {},
                "doc_count": 0, "error": str(exc), "updated_at": _now_iso(),
            }, ensure_ascii=False),
        })
        con.commit()
    except Exception:
        logger.warning("event=kb_fts_state_write_failed err=%s", exc)


def rebuild_kb_search_index_for_path(db_path) -> dict:
    """全文回填/重建命令入口：打开库文件并整库重建知识 FTS。"""
    import sqlite3
    from pathlib import Path

    con = sqlite3.connect(str(Path(db_path)), timeout=10)
    con.execute("PRAGMA busy_timeout=5000")
    try:
        result = rebuild_kb_fts_connection(con)
        return {"ok": True, **{k: v for k, v in result.items() if k != "ok"}}
    except Exception as exc:  # noqa: BLE001
        logger.warning("event=kb_fts_rebuild_failed db=%s err=%s", db_path, exc)
        return {
            "ok": False, "status": "needs_rebuild", "error": str(exc),
            "rebuilt": [], "failed": [{"table": KB_FTS_TABLE, "error": str(exc)}],
            "updated_at": _now_iso(),
        }
    finally:
        con.close()


def kb_fts_index_status_sync(con) -> dict:
    info = {"virtual_tables": []}
    try:
        rows = con.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' "
            "AND upper(sql) LIKE '%USING FTS5%'"
        ).fetchall()
        info["virtual_tables"] = [str(r[0]) for r in rows]
    except Exception:
        pass
    state = _sync_read_state(con) or {}
    ready = bool(
        KB_FTS_TABLE in info["virtual_tables"] and _state_is_ok(state)
    )
    return {
        "ready": ready, "status": state.get("status") or "missing",
        "error": state.get("error"), "revision": int(state.get("revision") or 0),
        "generation": int(state.get("generation") or 0),
        "doc_count": int(state.get("doc_count") or 0),
        "virtual_tables": info["virtual_tables"],
    }


# ── 异步 API（KnowledgeService 用）────────────────────────────────────────


async def _async_rows(db, sql: str) -> list[dict]:
    from sqlalchemy import text

    result = await db.execute(text(sql))
    return [dict(r) for r in result.mappings().all()]


async def _async_present_tables(db) -> set[str]:
    from sqlalchemy import text

    rows = (await db.execute(text(
        "SELECT name FROM sqlite_master WHERE type = 'table'"
    ))).scalars().all()
    return {str(r) for r in rows}


async def _async_trigger_count(db) -> int:
    from sqlalchemy import text

    return int((await db.execute(text(
        "SELECT COUNT(*) FROM sqlite_master WHERE type = 'trigger' "
        "AND name LIKE 'kb_search_trg_%'"
    ))).scalar() or 0)


async def ensure_kb_search_schema_async(db) -> None:
    from sqlalchemy import text

    present = await _async_present_tables(db)
    for stmt in _schema_statements(present):
        await db.execute(text(stmt))
    await db.commit()


async def _async_read_state(db) -> dict | None:
    from sqlalchemy import text

    try:
        row = (await db.execute(
            text("SELECT value FROM app_meta WHERE key = :key"),
            {"key": KB_FTS_STATE_KEY},
        )).first()
    except Exception:
        return None
    return _normalize_state(row[0] if row else None)


async def _async_write_state(db, state: dict) -> None:
    from sqlalchemy import text

    await db.execute(text(_state_upsert_sql()), {
        "key": KB_FTS_STATE_KEY,
        "value": json.dumps(state, ensure_ascii=False, default=str),
    })


async def _async_counters(db) -> dict[str, int]:
    from sqlalchemy import text

    rows = (await db.execute(text(
        f"SELECT key, value FROM {KB_FTS_COUNTERS_TABLE}"
    ))).all()
    out = {str(k): int(v or 0) for k, v in rows}
    out.setdefault("revision", 0)
    for d in _DOMAINS:
        out.setdefault(d, 0)
    return out


async def _async_collect_docs(db, domain: str) -> list[dict]:
    if domain == "account":
        entries = await _async_rows(db, _ENTRY_SELECT)
        return build_account_documents(
            entries, await _async_rows(db, _ALIAS_SELECT),
            await _async_rows(db, _INSTANCE_SELECT),
        )
    if domain == "book":
        return build_book_documents(await _async_rows(db, _BOOK_SELECT))
    if domain == "baseline":
        return build_baseline_documents(
            await _async_rows(db, _BASELINE_SELECT),
            await _async_rows(db, _OVERLAY_SELECT),
        )
    raise ValueError(f"unknown kb search domain: {domain}")


def _async_insert_sql() -> str:
    from sqlalchemy import text

    return text(_insert_doc_sql())


async def _async_insert_docs(db, docs: list[dict]) -> None:
    if not docs:
        return
    await db.execute(_async_insert_sql(), [{c: d.get(c) for c in _FTS_COLUMNS} for d in docs])


async def _async_doc_count(db) -> int:
    from sqlalchemy import text

    return int((await db.execute(text(
        f"SELECT COUNT(*) FROM {KB_FTS_TABLE}"
    ))).scalar() or 0)


async def _async_fail_index(db, exc: Exception) -> None:
    from sqlalchemy import text

    try:
        await db.rollback()
    except Exception:
        pass
    # 先把 needs_rebuild 落盘（即使损坏到 DELETE 都失败，也先把门禁关上）。
    try:
        await _async_write_state(db, {
            "status": "needs_rebuild", "schema": KB_FTS_SCHEMA,
            "generation": 0, "revision": 0, "domains": {},
            "doc_count": 0, "error": str(exc), "updated_at": _now_iso(),
        })
        await db.commit()
    except Exception:
        try:
            await db.rollback()
        except Exception:
            pass
        logger.warning("event=kb_fts_async_fail_state err=%s", exc)
    try:
        await db.execute(text(f"DELETE FROM {KB_FTS_TABLE}"))
        await db.commit()
    except Exception:
        try:
            await db.rollback()
        except Exception:
            pass
        logger.warning("event=kb_fts_async_fail_clear err=%s", exc)


async def rebuild_kb_search_index(db) -> dict:
    """异步整库重建（KnowledgeService.rebuild / 管理调用）。"""
    from sqlalchemy import text

    await ensure_kb_search_schema_async(db)
    prev = await _async_read_state(db) or {}
    prev_gen = int(prev.get("generation") or 0)
    prev_rev = int(prev.get("revision") or 0)
    await _async_write_state(db, {
        "status": "needs_rebuild", "schema": KB_FTS_SCHEMA,
        "generation": prev_gen, "revision": prev_rev, "domains": {},
        "doc_count": 0, "error": None, "updated_at": _now_iso(),
    })
    await db.commit()
    try:
        await db.execute(text(f"DELETE FROM {KB_FTS_TABLE}"))
        total = 0
        for domain in _DOMAINS:
            docs = await _async_collect_docs(db, domain)
            await _async_insert_docs(db, docs)
            total += len(docs)
        counters = await _async_counters(db)
        rev = max(int(counters.get("revision") or 0), prev_rev + 1)
        await db.execute(text(
            f"UPDATE {KB_FTS_COUNTERS_TABLE} SET value = :rev WHERE key = 'revision'"
        ), {"rev": rev})
        state = {
            "status": "ok", "schema": KB_FTS_SCHEMA, "generation": prev_gen + 1,
            "revision": rev, "domains": _counter_state(counters),
            "doc_count": total, "error": None, "updated_at": _now_iso(),
        }
        await _async_write_state(db, state)
        await db.commit()
        return {"ok": True, **state}
    except Exception as exc:
        await _async_fail_index(db, exc)
        logger.warning("event=kb_fts_rebuild_failed err=%s", exc)
        raise


def _state_diff_domains(state: dict, counters: dict[str, int]) -> list[str]:
    indexed = state.get("domains")
    indexed = indexed if isinstance(indexed, dict) else {}
    return [
        d for d in _DOMAINS
        if int(indexed.get(d) or 0) != int(counters.get(d) or 0)
    ]


async def _async_quick_objects_ok(db) -> bool:
    from sqlalchemy import text

    rows = (await db.execute(text(
        "SELECT name FROM sqlite_master WHERE type = 'table'"
    ))).scalars().all()
    names = {str(r) for r in rows}
    required = {
        KB_FTS_TABLE, *_kb_fts_shadow_names(),
        KB_FTS_COUNTERS_TABLE, "app_meta",
    }
    if not required <= names:
        # 虚表/任一 shadow 缺失（如 _config 被删）时 FTS5 在旧 SQLite 上新连接
        # 直接 vtable constructor failed；不能把它当就绪索引继续查。
        return False
    return await _async_trigger_count(db) == len(_trigger_names())


async def _async_integrity_ok(db) -> bool:
    """FTS5 自检：索引与内容表不一致（如 shadow 被清零）时返回 False。

    ``-bm25``/MATCH 在部分损坏下会静默返回空集，必须靠 ``integrity-check``
    识别并触发整库重建，不能把损坏后的空结果当正常结果返回。
    """
    from sqlalchemy import text

    try:
        await db.execute(text(
            f"INSERT INTO {KB_FTS_TABLE}({KB_FTS_TABLE}) VALUES('integrity-check')"
        ))
        # 这条 INSERT 形式会开启写事务；提交以释放锁（否则后续写入被自己堵住）。
        await db.commit()
        return True
    except Exception:  # noqa: BLE001 —— 损坏标志，交由重建处理
        try:
            await db.rollback()
        except Exception:
            pass
        return False


async def sync_kb_search_index(db) -> dict:
    """检索前同步：按域计数增量重灌；未就绪则整库重建。

    返回就绪 state（含 revision）。失败抛 :class:`FtsIndexNeedsRebuild`。
    """
    from sqlalchemy import text

    from migration.fts_index import FtsIndexNeedsRebuild

    try:
        state = await _async_read_state(db)
        if _state_is_ok(state) and await _async_quick_objects_ok(db):
            counters = await _async_counters(db)
            stale = _state_diff_domains(state, counters)
            doc_count = await _async_doc_count(db)
            if not stale and doc_count == int(state.get("doc_count") or 0):
                if not await _async_integrity_ok(db):
                    # 索引损坏（shadow 被清零）：先强摘坏虚表再整库重建，绝不用旧索引。
                    await hard_reset_kb_search_index(db)
                    return await rebuild_kb_search_index(db)
                state["revision"] = max(
                    int(state.get("revision") or 0), int(counters.get("revision") or 0)
                )
                return state
            if not stale:
                # 索引行数被外部改动/损坏——先强修再整库重建。
                await hard_reset_kb_search_index(db)
                return await rebuild_kb_search_index(db)
            # 增量：只重灌变化了的域。
            for domain in stale:
                sources = _DOMAIN_SOURCES[domain]
                qs = ", ".join(f":s{i}" for i in range(len(sources)))
                await db.execute(text(
                    f"DELETE FROM {KB_FTS_TABLE} WHERE source IN ({qs})"
                ), {f"s{i}": s for i, s in enumerate(sources)})
                docs = await _async_collect_docs(db, domain)
                await _async_insert_docs(db, docs)
            counters = await _async_counters(db)
            new_state = dict(state)
            new_state["domains"] = _counter_state(counters)
            new_state["revision"] = int(counters.get("revision") or 0)
            new_state["doc_count"] = await _async_doc_count(db)
            new_state["updated_at"] = _now_iso()
            await _async_write_state(db, new_state)
            await db.commit()
            return new_state
        # 状态缺失/结构缺失（含首次建索引、迁移后）：先 ensure/强修再全量重建。
        await hard_reset_kb_search_index(db)
        return await rebuild_kb_search_index(db)
    except FtsIndexNeedsRebuild:
        raise
    except Exception as exc:  # noqa: BLE001 —— 任何同步失败都不能返回旧结果
        await _async_fail_index(db, exc)
        logger.warning("event=kb_fts_sync_failed err=%s", exc)
        raise FtsIndexNeedsRebuild(
            KB_FTS_REBUILD_MESSAGE, detail=str(exc)
        ) from exc


async def hard_reset_kb_search_index(db) -> None:
    """结构损坏时：整表 DROP 后重建（供 KnowledgeService 查询异常自愈用）。

    正常 DROP 成功即可；老版本 SQLite 在 shadow 损坏时会报
    ``vtable constructor failed`` 导致连 DROP 都无法准备——此时先用独立的
    sqlite3 连接走 writable_schema 摘掉坏虚表并清残留 shadow（不触碰源表），
    关闭当前被污染的 session 连接后再 ensure 重建。此函数不抛（失败留给
    下一次 sync 的 FtsIndexNeedsRebuild 门禁）。
    """
    from sqlalchemy import text

    try:
        try:
            await db.rollback()
        except Exception:
            pass
        dropped = False
        try:
            await db.execute(text(f"DROP TABLE IF EXISTS {KB_FTS_TABLE}"))
            await db.commit()
            dropped = True
        except Exception as drop_exc:  # noqa: BLE001
            try:
                await db.rollback()
            except Exception:
                pass
            logger.warning("event=kb_fts_hard_drop_failed err=%s", drop_exc)

        if not dropped:
            path = _async_session_db_path(db)
            if path:
                try:
                    import asyncio as _asyncio

                    await _asyncio.to_thread(force_remove_kb_fts_vtable_for_path, path)
                except Exception as force_exc:  # noqa: BLE001
                    logger.warning(
                        "event=kb_fts_force_remove_failed err=%s", force_exc
                    )
            try:
                await db.rollback()
            except Exception:
                pass
            try:
                await db.close()
            except Exception:
                pass

        # 明确失效：下一次 sync 必走整库重建，不复用旧 revision/状态。
        try:
            await _async_write_state(db, {
                "status": "needs_rebuild", "schema": KB_FTS_SCHEMA,
                "generation": 0, "revision": 0, "domains": {},
                "doc_count": 0, "error": None, "updated_at": _now_iso(),
            })
            await db.commit()
        except Exception:
            try:
                await db.rollback()
            except Exception:
                pass
        await ensure_kb_search_schema_async(db)
    except Exception as reset_exc:  # noqa: BLE001 —— 留给下一次 sync 抛可读门禁错误
        logger.warning("event=kb_fts_hard_reset_failed err=%s", reset_exc)
        try:
            await db.rollback()
        except Exception:
            pass
