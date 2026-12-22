"""知识全文索引回填/重建命令（c-agent-kb-memory 1.2）。

用法（backend 目录）::

    python -m kb.rebuild_fts                 # 默认当前版本库（DATABASE_URL）
    python -m kb.rebuild_fts --db /path/x.db
    python -m kb.rebuild_fts --json

重建只读源表（kb_entries/kb_book_entries/kb_baseline_entries/overlay/实例/别名），
整库重写派生 FTS，并推进修订号；不改任何源数据。失败退出码 1，并把状态置
needs_rebuild（查询会返回可读「索引需重建」错误，不会使用旧索引）。
"""
from __future__ import annotations

import argparse
import json
import sys


def _path_from_database_url(url: str) -> str:
    # sqlite+aiosqlite:////abs/path → split 后 '/abs/path'；相对库 sqlite:///./x.db → './x.db'
    if ":///" in url:
        return url.split(":///", 1)[1]
    return url


def default_db_path() -> str:
    import os

    from config import DATABASE_URL

    path = _path_from_database_url(DATABASE_URL)
    data_root = os.environ.get("DATA_ROOT")
    if data_root and not os.path.isabs(path):
        return os.path.join(data_root, path)
    return path


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m kb.rebuild_fts",
        description="从源表全量重建知识搜索 FTS 派生索引（只读源数据）",
    )
    parser.add_argument("--db", default="", help="SQLite 库文件路径（缺省取 DATABASE_URL）")
    parser.add_argument("--json", action="store_true", help="输出 JSON 回执")
    return parser


def main(argv: list[str] | None = None) -> int:
    from kb.search_index import rebuild_kb_search_index_for_path

    args = build_parser().parse_args(argv)
    db_path = args.db or default_db_path()
    result = rebuild_kb_search_index_for_path(db_path)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, default=str))
    elif result.get("ok"):
        print(
            "知识搜索索引已重建："
            f"doc_count={result.get('doc_count', 0)} "
            f"generation={result.get('generation', 0)} "
            f"revision={result.get('revision', 0)} db={db_path}"
        )
    else:
        print(
            "知识搜索索引重建失败（索引已置为 needs_rebuild，检索会返回需重建错误）："
            f"{result.get('error')}",
            file=sys.stderr,
        )
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
