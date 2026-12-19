"""db-generation 迁移显式排除登记与统一消费（c-agent-runtime-sqlite 3.3）。

排除两类源结构，不让它们进入目标 metadata 交集 / 搬运 plan /
``tables_skipped`` / 行损失 / 完整性判定 / 清理门禁：

1. **退役旧助手语义表**（显式登记）：``assistant_sessions`` / ``assistant_messages``。
   新版本不再把它们放进 ``Base.metadata``（旧 ORM 模型隔离到独立 legacy
   metadata），只允许只读专用 importer 读旧源。
2. **FTS5 派生结构**（每次按 sqlite_master 内省，不靠固定表名清单）：
   虚表、shadow 表与引用/挂在其上的触发器。由 ``migration.fts_index`` 识别。

``app_meta``（内部元数据）仍是既有显式排除项，一并纳入同一登记，使所有
读取表清单的消费者拿到同一份排除结果。
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

from migration.fts_index import classify_fts, introspect_fts

# 退役旧助手语义表：仅只读 importer 可读，运行期与通用搬运不触碰。
LEGACY_ASSISTANT_TABLES: tuple[str, ...] = ("assistant_sessions", "assistant_messages")

# 显式排除登记（非 FTS 派生结构必须在此声明并测试）。
EXPLICIT_EXCLUDED_TABLES: dict[str, dict[str, str]] = {
    "assistant_sessions": {
        "kind": "legacy_assistant",
        "reason": "retired_legacy_assistant_table",
    },
    "assistant_messages": {
        "kind": "legacy_assistant",
        "reason": "retired_legacy_assistant_table",
    },
    "app_meta": {"kind": "internal_meta", "reason": "system_meta_not_migrated"},
    # 知识检索派生 sidecar（c-agent-kb-memory 1.2）：FTS 同步触发器只更新这张
    # 计数表而不直接引用虚表；登记后触发器随 FTS 派生结构一并内省排除。
    "kb_search_fts_counters": {
        "kind": "fts_derived_sidecar",
        "reason": "kb_search_index_counter_derived",
    },
}

# 兼容既有 engine 常量名（值为显式登记集合；FTS 派生结构另按内省动态加入）。
EXCLUDED_TABLES = frozenset(EXPLICIT_EXCLUDED_TABLES)

# FTS5 标准 shadow 后缀（仅用于旧 migration report 无 manifest 时的保守分组推断）。
_FTS_SHADOW_SUFFIXES = ("_data", "_idx", "_content", "_docsize", "_config")


def _empty_manifest() -> dict:
    return {
        "tables": [],
        "triggers": [],
        "details": [],
        "trigger_details": [],
        "legacy_tables": [],
        "derived": {
            "virtual_tables": [],
            "shadow_tables": [],
            "sidecar_tables": [],
            "triggers": [],
        },
    }


def build_exclusion_manifest(fts: dict, present_tables: set[str]) -> dict:
    """把显式登记（按源实有表）＋FTS 内省结果合成报告用 excluded 明细。"""
    entries: list[dict] = []
    triggers: list[dict] = []

    legacy = sorted(n for n in LEGACY_ASSISTANT_TABLES if n in present_tables)
    for name in sorted(EXPLICIT_EXCLUDED_TABLES):
        if name not in present_tables:
            continue
        meta = EXPLICIT_EXCLUDED_TABLES[name]
        entries.append({"table": name, "kind": meta["kind"], "reason": meta["reason"]})

    for name in fts.get("virtual_tables") or []:
        entries.append({
            "table": name,
            "kind": "fts_virtual_table",
            "reason": "fts_derived_introspected",
        })
    for name in fts.get("shadow_tables") or []:
        entries.append({
            "table": name,
            "kind": "fts_shadow_table",
            "reason": "fts_derived_introspected",
        })
    for detail in fts.get("trigger_details") or []:
        triggers.append({
            "name": detail.get("name"),
            "table": detail.get("table"),
            "kind": "fts_trigger",
            "reason": "fts_derived_introspected",
        })

    table_names = [e["table"] for e in entries]
    return {
        "tables": table_names,
        "excluded_tables": table_names,
        "triggers": [t["name"] for t in triggers],
        "details": entries,
        "trigger_details": triggers,
        "legacy_tables": legacy,
        "derived": {
            "virtual_tables": list(fts.get("virtual_tables") or []),
            "shadow_tables": list(fts.get("shadow_tables") or []),
            "sidecar_tables": list(fts.get("sidecar_tables") or []),
            "triggers": list(fts.get("triggers") or []),
        },
    }


def inspect_exclusions(con: sqlite3.Connection) -> dict:
    """连接内省：返回源库当前命中的排除明细（不打开额外连接）。"""
    fts = introspect_fts(con)
    present = {
        str(r[0])
        for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        )
    }
    return build_exclusion_manifest(fts, present)


def inspect_exclusions_from_master(
    master_rows: list[tuple], table_list_rows: list[tuple] | None = None
) -> dict:
    """由 sqlite_master/table_list 行构造排除明细（体检同连接复用）。"""
    fts = classify_fts(
        master_rows, table_list_rows, extra_refs=derived_sidecar_table_names()
    )
    present = {
        str(name) for typ, name, _tbl, _sql in master_rows if typ == "table"
    }
    return build_exclusion_manifest(fts, present)


def inspect_exclusions_at_path(path: Path) -> dict:
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
        try:
            return inspect_exclusions(con)
        finally:
            con.close()
    except sqlite3.Error:
        return _empty_manifest()


def explicit_excluded_table_names() -> set[str]:
    return set(EXPLICIT_EXCLUDED_TABLES)


def derived_sidecar_table_names() -> set[str]:
    """显式登记的 FTS 派生 sidecar 表（触发器引用这些表也归 derived）。"""
    return {
        name for name, meta in EXPLICIT_EXCLUDED_TABLES.items()
        if meta.get("kind") == "fts_derived_sidecar"
    }


def manifest_table_names(manifest) -> set[str]:
    """从 excluded 明细（dict/list/扁平名称）提取排除表名，容错旧形态。"""
    names: set[str] = set()
    if manifest is None:
        return names
    if isinstance(manifest, str):
        return {manifest}
    if isinstance(manifest, list):
        for item in manifest:
            if isinstance(item, str):
                names.add(item)
            elif isinstance(item, dict):
                name = item.get("table") or item.get("name")
                if isinstance(name, str):
                    names.add(name)
        return names
    if not isinstance(manifest, dict):
        return names
    for key in ("tables", "excluded_tables", "legacy_tables"):
        value = manifest.get(key)
        if isinstance(value, list):
            for item in value:
                if isinstance(item, str):
                    names.add(item)
                elif isinstance(item, dict):
                    name = item.get("table") or item.get("name")
                    if isinstance(name, str):
                        names.add(name)
    for key in ("details", "entries"):
        value = manifest.get(key)
        if isinstance(value, list):
            for item in value:
                if isinstance(item, dict):
                    name = item.get("table") or item.get("name")
                    if isinstance(name, str):
                        names.add(name)
    derived = manifest.get("derived")
    if isinstance(derived, dict):
        for key in ("virtual_tables", "shadow_tables"):
            for item in derived.get(key) or []:
                if isinstance(item, str):
                    names.add(item)
    return names


def _looks_like_fts_group(names: set[str]) -> set[str]:
    """旧 report 无 excluded manifest 时的保守 FTS shadow 分组识别。

    只在至少一个虚表名出现、或同一前缀命中 ≥2 个标准 shadow 后缀时生效。
    新报告带 manifest，永远走精确名单，不走此推断。
    """
    drop: set[str] = set()
    bases: set[str] = set()
    for name in names:
        for suffix in _FTS_SHADOW_SUFFIXES:
            if name.endswith(suffix) and len(name) > len(suffix):
                bases.add(name[: -len(suffix)])
    for base in bases:
        suffix_hits = sum(1 for s in _FTS_SHADOW_SUFFIXES if base + s in names)
        if base in names or suffix_hits >= 2:
            drop.add(base)
            drop.update(n for n in names if n.startswith(base + "_"))
    return drop


def normalize_skipped_entries(entries, *, manifest=None) -> list:
    """从 tables_skipped 中剔除已登记排除项（新报告精确名单；旧报告兼容推断）。"""
    if not isinstance(entries, list):
        return entries
    drop = explicit_excluded_table_names() | manifest_table_names(manifest)
    if manifest is None:
        names = {
            e.get("table") for e in entries
            if isinstance(e, dict) and isinstance(e.get("table"), str)
        }
        drop |= _looks_like_fts_group(names)
    return [
        e for e in entries
        if not (isinstance(e, dict) and e.get("table") in drop)
    ]


def table_entries_without_excluded(entries, *, manifest=None) -> list:
    """report['tables'] 中历史遗留的排除表条目同样不参与行损失/FK 完整性。"""
    if not isinstance(entries, list):
        return entries
    drop = explicit_excluded_table_names() | manifest_table_names(manifest)
    return [
        e for e in entries
        if not (isinstance(e, dict) and e.get("table") in drop)
    ]


def report_exclusion_names(report: dict) -> set[str]:
    names = explicit_excluded_table_names()
    if isinstance(report, dict):
        names |= manifest_table_names(report.get("excluded"))
        extra = report.get("excluded_tables")
        if isinstance(extra, list):
            names |= {x for x in extra if isinstance(x, str)}
    return names


def legacy_fts_group_names(names: set[str]) -> set[str]:
    """供诊断/测试使用：旧 report 名称分组的 FTS 推断结果。"""
    return _looks_like_fts_group(names)
