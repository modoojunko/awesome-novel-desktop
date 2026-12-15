"""书级知识副本三方差异同步（c-agent-kb-memory 1.3 后端核心）。

事实源＝账号库（kb_entries，含 merged 基线可见面）与官方基线（kb_baseline_entries
＋当前用户 overlay）。书级副本（kb_book_entries）是复制即脱离的本地快照；本模块
只做**显式预览 / 显式应用**，不自动改动任何副本，也不回写账号库或其它书。

行字段：
- ``source_version`` / ``source_baseline_json``：上次确认的来源版本与内容快照；
- ``local_modified``：本地内容相对基线快照是否改过（未知基线的旧行首次同步按
  保守冲突处理）；
- ``source_state``：available / source_hidden（降级或用户 hide）/ source_removed；
- ``resolved_source_version``：冲突「保留本地/另存新源」解决时记录的来源版本。

差异固定六组（标签是 UI 合同，顺序亦固定）：
  新增 / 有更新 / 来源不再提供（保留本地副本） / 隐藏 / 恢复 / 本地已修改 · 需选择
冲突行永不默认选中；apply 只处理调用方明确给出的 decisions。
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from models.kb import (
    KbBaselineEntry,
    KbBaselineOverlay,
    KbBookEntry,
    KbBookEntryTag,
    KbEntry,
)

GROUP_ORDER = ("added", "updated", "source_removed", "hidden", "restored", "conflict")
GROUP_LABELS = {
    "added": "新增",
    "updated": "有更新",
    "source_removed": "来源不再提供（保留本地副本）",
    "hidden": "隐藏",
    "restored": "恢复",
    "conflict": "本地已修改 · 需选择",
}
CONFLICT_ACTIONS = ("keep_local", "adopt_source", "save_as_new")
_GROUP_DEFAULT_ACTION = {
    "added": "add",
    "updated": "update",
    "hidden": "hide",
    "restored": "restore",
    "source_removed": "mark_removed",
}
_CONTENT_FIELDS = (
    "title", "instruction", "definition", "example", "negative_example",
    "genre", "concept", "concept_id", "evidence",
)


class BookSyncError(RuntimeError):
    """书级同步决策非法/冲突行未显式选择（apply 前抛，不落半份）。"""


def _s(value: Any) -> str:
    return "" if value is None else str(value)


def _json_dict(raw: Any) -> dict:
    if isinstance(raw, dict):
        return raw
    try:
        value = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def content_of(entry: Any) -> dict:
    """来源/副本的规范化内容（快照比较 & 前后值展示共用同一形状）。"""
    out = {field: _s(getattr(entry, field, "")) for field in _CONTENT_FIELDS}
    out["payload"] = _json_dict(getattr(entry, "payload_json", "{}"))
    out["when"] = _json_dict(getattr(entry, "when_json", "{}"))
    out["evidence_json"] = _json_dict(getattr(entry, "evidence_json", "{}"))
    return out


def content_key(content: dict | None) -> str:
    if not isinstance(content, dict):
        return ""
    return json.dumps(content, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _source_layer(src: Any) -> str:
    return "baseline" if getattr(src, "layer", "") == "baseline" else "account"


def source_snapshot_for(src: Any) -> dict:
    """来源对象 → 可持久化快照（供首建副本/同步写回 source_baseline_json）。"""
    layer = _source_layer(src)
    version = (
        int(getattr(src, "pack_version", 0) or 0)
        if layer == "baseline"
        else int(getattr(src, "rev", 0) or 0)
    )
    return {
        "layer": layer,
        "version": version,
        "content": content_of(src),
    }


def _parse_snapshot(raw: Any) -> dict | None:
    if not raw:
        return None
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(value, dict) or not isinstance(value.get("content"), dict):
        return None
    return value


def _snapshot_json(layer: str, version: int, content: dict) -> str:
    return json.dumps(
        {"layer": layer, "version": int(version), "content": content},
        ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    )


def _now() -> str:
    return datetime.now(UTC).replace(tzinfo=None).isoformat(timespec="seconds")


async def _account_source_map(
    db: AsyncSession, user_id: str, ids: list[str],
) -> dict[str, KbEntry]:
    if not ids:
        return {}
    rows = (await db.execute(
        select(KbEntry).where(KbEntry.user_id == user_id, KbEntry.id.in_(ids))
    )).scalars().all()
    return {r.id: r for r in rows}


async def _baseline_source_map(
    db: AsyncSession, user_id: str, ids: list[str],
) -> tuple[dict[str, KbBaselineEntry], dict[str, KbBaselineOverlay]]:
    if not ids:
        return {}, {}
    rows = (await db.execute(
        select(KbBaselineEntry).where(KbBaselineEntry.entry_id.in_(ids))
    )).scalars().all()
    base = {r.entry_id: r for r in rows}
    ovs: dict[str, KbBaselineOverlay] = {}
    if base:
        ov_rows = (await db.execute(
            select(KbBaselineOverlay).where(
                KbBaselineOverlay.user_id == user_id,
                KbBaselineOverlay.src_key.in_([r.src_key for r in rows]),
            )
        )).scalars().all()
        ovs = {o.src_key: o for o in ov_rows}
    return base, ovs


def _baseline_visible_content(
    base: KbBaselineEntry, overlay: KbBaselineOverlay | None,
) -> dict:
    """与 kb.merged._to_merged 同口径：edit 覆盖 instruction（非空），hide 不可见。"""
    content = content_of(base)
    if overlay is not None and overlay.action == "edit":
        text = _s(overlay.content).strip()
        if text:
            content["instruction"] = text
    return content


def _title_exists(titles: set[str], base_name: str) -> str:
    """命名去重：〈原条目名〉（来源更新）, ·2, ·3 …（同书同名）。"""
    if base_name not in titles:
        return base_name
    n = 2
    while f"{base_name}·{n}" in titles:
        n += 1
    return f"{base_name}·{n}"


def _item(
    *, group: str, copy: KbBookEntry | None, source_key: str, source_layer: str,
    source_version: int, baseline_version: int, title: str,
    before: dict | None, after: dict | None, local: dict | None,
    local_modified: bool, source_state: str,
) -> dict:
    return {
        "id": copy.id if copy is not None else source_key,
        "group": group,
        "group_label": GROUP_LABELS[group],
        "copy_id": copy.id if copy is not None else "",
        "source_key": source_key,
        "source_layer": source_layer,
        "title": title,
        "source_version": int(source_version or 0),
        "baseline_version": int(baseline_version or 0),
        "local_modified": bool(local_modified),
        "source_state": source_state,
        "before": before,
        "after": after,
        "local": local,
        "actions": list(CONFLICT_ACTIONS) if group == "conflict" else (
            [_GROUP_DEFAULT_ACTION[group]] if group in _GROUP_DEFAULT_ACTION else []
        ),
        "default_selected": False,
    }


async def preview_book_knowledge_sync(
    db: AsyncSession, *, novel_id: str, user_id: str, genre: str = "",
    include_baseline: bool = False,
) -> dict:
    """计算固定六组的三方差异（只读，不写库、不动副本）。"""
    from kb.book_scope import load_import_state

    copies = list((await db.execute(
        select(KbBookEntry).where(
            KbBookEntry.novel_id == novel_id, KbBookEntry.user_id == user_id
        )
    )).scalars().all())
    managed = [c for c in copies if c.src_kind == "book_copy" and c.src_key]
    active_copies = [c for c in managed if c.status == "active"]
    all_managed_keys = {c.src_key for c in managed}

    keys = [c.src_key for c in active_copies]
    accounts = await _account_source_map(db, user_id, keys)
    baselines, overlays = await _baseline_source_map(db, user_id, keys)

    # 新增候选：与旧导入同一可见/题材口径；若存在任何管理副本（含归档）则不重复新增
    _sources, todo = await load_import_state(
        db, novel_id=novel_id, user_id=user_id, genre=genre,
        include_baseline=include_baseline,
    )
    new_sources = [
        src for src in todo
        if getattr(src, "id", "") and src.id not in all_managed_keys
    ]

    groups: dict[str, list[dict]] = {key: [] for key in GROUP_ORDER}

    for src in new_sources:
        snapshot = source_snapshot_for(src)
        layer = snapshot["layer"]
        groups["added"].append(_item(
            group="added", copy=None, source_key=str(src.id),
            source_layer=layer, source_version=snapshot["version"],
            baseline_version=0, title=_s(getattr(src, "title", "")),
            before=None, after=snapshot["content"], local=None,
            local_modified=False, source_state="available",
        ))

    for copy in active_copies:
        stored = _parse_snapshot(copy.source_baseline_json)
        layer = (
            str(stored.get("layer") or "")
            if stored else ""
        ) or ("account" if copy.src_key in accounts else (
            "baseline" if copy.src_key in baselines else "account"
        ))
        local = content_of(copy)
        baseline_content = stored.get("content") if stored else None
        baseline_version = (
            int(stored.get("version") or 0) if stored else int(copy.source_version or 0)
        )
        local_modified = (
            content_key(local) != content_key(baseline_content)
            if isinstance(baseline_content, dict)
            else bool(getattr(copy, "local_modified", False))
        )

        source_content: dict | None = None
        source_version = 0
        source_state = "source_removed"

        if layer == "account":
            acct = accounts.get(copy.src_key)
            if acct is not None and acct.status == "active" and acct.archived_at is None:
                source_content = content_of(acct)
                source_version = int(acct.rev or 0)
                source_state = "available"
            elif acct is not None:
                source_state = "source_removed"
            else:
                source_state = "source_removed"
        else:
            base = baselines.get(copy.src_key)
            if base is None:
                source_state = "source_removed"
            else:
                overlay = overlays.get(base.src_key)
                # 实时官方 feature 门禁：未授权时不展示/不比较官方新内容
                hidden_by_user = overlay is not None and overlay.action == "hide"
                if not include_baseline or hidden_by_user:
                    source_state = "source_hidden"
                else:
                    source_content = _baseline_visible_content(base, overlay)
                    source_version = int(base.pack_version or 0)
                    source_state = "available"

        if source_state == "source_hidden":
            groups["hidden"].append(_item(
                group="hidden", copy=copy, source_key=copy.src_key, source_layer=layer,
                source_version=baseline_version, baseline_version=baseline_version,
                title=copy.title, before=baseline_content,
                after=None, local=local,
                local_modified=local_modified, source_state=source_state,
            ))
            continue
        if source_state == "source_removed":
            groups["source_removed"].append(_item(
                group="source_removed", copy=copy, source_key=copy.src_key,
                source_layer=layer, source_version=baseline_version,
                baseline_version=baseline_version, title=copy.title,
                before=baseline_content, after=None, local=local,
                local_modified=local_modified, source_state=source_state,
            ))
            continue

        assert source_content is not None
        source_key = content_key(source_content)
        baseline_key = content_key(baseline_content) if baseline_content else ""
        unknown_baseline = not isinstance(baseline_content, dict)
        # 已按「保留本地/另存新源」解决过的同来源版本不再反复弹冲突（除非来源又变）
        resolved = (
            copy.resolved_source_version is not None
            and int(copy.resolved_source_version) == int(source_version)
        )
        source_changed = (
            source_key != baseline_key
        ) if not unknown_baseline else (source_key != content_key(local))
        # 旧库基线未知：只要本地与当前源不同就保守列冲突（不自动覆盖）
        conflict = bool(local_modified and source_changed and not resolved)
        if unknown_baseline and not local_modified:
            conflict = source_key != content_key(local)
        previous_state = str(copy.source_state or "available")
        if conflict:
            groups["conflict"].append(_item(
                group="conflict", copy=copy, source_key=copy.src_key,
                source_layer=layer, source_version=source_version,
                baseline_version=baseline_version, title=copy.title,
                before=baseline_content, after=source_content, local=local,
                local_modified=True, source_state="available",
            ))
        elif previous_state != "available":
            groups["restored"].append(_item(
                group="restored", copy=copy, source_key=copy.src_key,
                source_layer=layer, source_version=source_version,
                baseline_version=baseline_version, title=copy.title,
                before=baseline_content, after=source_content, local=local,
                local_modified=local_modified, source_state="available",
            ))
        elif source_changed:
            groups["updated"].append(_item(
                group="updated", copy=copy, source_key=copy.src_key,
                source_layer=layer, source_version=source_version,
                baseline_version=baseline_version, title=copy.title,
                before=baseline_content, after=source_content, local=local,
                local_modified=False, source_state="available",
            ))

    # 稳定顺序：新增按标题+源 key；其余按标题+copy id
    for key in ("added",):
        groups[key].sort(key=lambda x: (x["title"], x["source_key"]))
    for key in ("updated", "source_removed", "hidden", "restored", "conflict"):
        groups[key].sort(key=lambda x: (x["title"], x["copy_id"] or x["source_key"]))
    count_total = sum(len(v) for v in groups.values())
    return {
        "novel_id": novel_id,
        "include_baseline": bool(include_baseline),
        "groups": [
            {
                "key": key, "label": GROUP_LABELS[key],
                "count": len(groups[key]), "items": groups[key],
            }
            for key in GROUP_ORDER
        ],
        "pending_count": count_total,
        "has_changes": count_total > 0,
        "summary": (
            f"有 {count_total} 条来源变化待确认" if count_total else "暂无更新"
        ),
    }


async def _replace_copy_tags(db: AsyncSession, copy: KbBookEntry, content: dict) -> None:
    from kb.service import _tags_for

    await db.execute(delete(KbBookEntryTag).where(KbBookEntryTag.entry_id == copy.id))
    for dim, value in _tags_for(copy, content.get("payload") or {}, content.get("when") or {}):
        db.add(KbBookEntryTag(
            entry_id=copy.id, novel_id=copy.novel_id, user_id=copy.user_id,
            dim=dim, value=value,
        ))


def _apply_content(copy: KbBookEntry, content: dict) -> None:
    for field in _CONTENT_FIELDS:
        setattr(copy, field, _s(content.get(field, "")))
    copy.payload_json = json.dumps(content.get("payload") or {}, ensure_ascii=False)
    copy.when_json = json.dumps(content.get("when") or {}, ensure_ascii=False)
    copy.evidence_json = json.dumps(content.get("evidence_json") or {}, ensure_ascii=False)


async def _all_titles(db: AsyncSession, novel_id: str, user_id: str) -> set[str]:
    rows = (await db.execute(
        select(KbBookEntry.title).where(
            KbBookEntry.novel_id == novel_id, KbBookEntry.user_id == user_id
        )
    )).scalars().all()
    return {str(t or "") for t in rows}


async def _new_copy_from_content(
    db: AsyncSession, *, novel_id: str, user_id: str, content: dict, title: str,
    source_version: int, layer: str, source_key: str, linked: bool = True,
) -> KbBookEntry:
    payload = content.get("payload") or {}
    when = content.get("when") or {}
    row = KbBookEntry(
        novel_id=novel_id, user_id=user_id, genre=_s(content.get("genre")),
        concept=_s(content.get("concept")), concept_id=_s(content.get("concept_id")),
        title=title, instruction=_s(content.get("instruction")),
        definition=_s(content.get("definition")), example=_s(content.get("example")),
        negative_example=_s(content.get("negative_example")),
        payload_json=json.dumps(payload, ensure_ascii=False),
        when_json=json.dumps(when, ensure_ascii=False),
        evidence=_s(content.get("evidence")),
        evidence_json=json.dumps(content.get("evidence_json") or {}, ensure_ascii=False),
        rev=1, src_kind="book_copy" if linked else "manual",
        src_ref=novel_id if linked else "", src_key=source_key if linked else "",
        source_version=int(source_version), source_baseline_json=_snapshot_json(
            layer, source_version, content
        ),
        local_modified=False, source_state="available", resolved_source_version=None,
    )
    db.add(row)
    await db.flush()
    await _replace_copy_tags(db, row, content)
    return row


async def update_book_copy_local(
    db: AsyncSession,
    *,
    user_id: str,
    entry_id: str,
    rev: int | None = None,
    title: str | None = None,
    instruction: str | None = None,
    payload: dict | None = None,
    example: str | None = None,
    negative_example: str | None = None,
    when_json: dict | None = None,
    commit: bool = True,
):
    """编辑书级副本本地内容（不回写账号库；立即重算并持久 local_modified）。

    与账号 kb.update_entry 共用同一 payload/闸门校验；editing 后基线未变的行
    local_modified 由本地内容 vs source_baseline_json 判定；旧库基线未知的编辑
    直接置 True（下次同步保守列冲突）。返回 (copy, gate, error) 与 update_entry 同形。
    """
    from kb.gates import GateResult, check_gates
    from kb.payloads import validate_payload

    copy = (
        await db.execute(
            select(KbBookEntry).where(
                KbBookEntry.id == entry_id,
                KbBookEntry.user_id == user_id,
                KbBookEntry.status == "active",
            )
        )
    ).scalar_one_or_none()
    if copy is None:
        return None, GateResult(ok=False), {"code": "not_found"}
    if rev is not None and int(rev) != int(copy.rev or 0):
        return None, GateResult(ok=False), {
            "code": "rev_conflict", "current_rev": int(copy.rev or 0)
        }
    clean_payload = None
    if payload is not None:
        try:
            clean_payload = validate_payload(copy.concept, payload)
        except ValueError as exc:
            return None, GateResult(ok=False), {"code": "payload", "message": str(exc)}
    gate = check_gates(
        concept=copy.concept,
        instruction=instruction if instruction is not None else copy.instruction,
        payload=(
            clean_payload if clean_payload is not None
            else _json_dict(copy.payload_json)
        ),
        example=example if example is not None else copy.example,
        negative_example=(
            negative_example if negative_example is not None
            else copy.negative_example
        ),
        when_json=(
            when_json if when_json is not None else _json_dict(copy.when_json)
        ),
    )
    if not gate.ok:
        return None, gate, {"code": "gates"}
    if title is not None:
        copy.title = str(title)[:40]
    if instruction is not None:
        copy.instruction = instruction
    if clean_payload is not None:
        copy.payload_json = json.dumps(clean_payload, ensure_ascii=False)
    if example is not None:
        copy.example = example
    if negative_example is not None:
        copy.negative_example = negative_example
    if when_json is not None:
        copy.when_json = json.dumps(when_json, ensure_ascii=False)
    copy.rev = int(copy.rev or 0) + 1
    content = content_of(copy)
    stored = _parse_snapshot(copy.source_baseline_json)
    if stored is not None and isinstance(stored.get("content"), dict):
        copy.local_modified = (
            content_key(content) != content_key(stored.get("content"))
        )
    else:
        # 旧库基线未知：本地编辑后标记已修改，首次同步按保守冲突处理。
        copy.local_modified = True
    await _replace_copy_tags(db, copy, content)
    if commit:
        await db.commit()
        await db.refresh(copy)
    else:
        await db.flush()
    return copy, gate, None


async def archive_book_copy_local(
    db: AsyncSession, *, user_id: str, entry_id: str
) -> bool:
    """作者主动删除书级副本＝本地软归档（不回写账号库/不再参与正文选材）。"""
    copy = (
        await db.execute(
            select(KbBookEntry).where(
                KbBookEntry.id == entry_id,
                KbBookEntry.user_id == user_id,
                KbBookEntry.status == "active",
            )
        )
    ).scalar_one_or_none()
    if copy is None:
        return False
    copy.status = "archived"
    copy.archived_at = datetime.now(UTC).replace(tzinfo=None)
    copy.rev = int(copy.rev or 0) + 1
    await db.commit()
    return True


async def _begin_apply_transaction(db: AsyncSession) -> None:
    """以 BEGIN IMMEDIATE 开串行写事务：并发 apply 逐个按最新预览执行。

    调用方（HTTP route）在进入本函数前可能已有只读事务（get_novel 等），
    先 rollback 读事务再拿写锁；并发第二个请求会在锁释放后用新快照重新 preview，
    已应用的项按 skipped 幂等返回，不产生重复副本/半份写入。
    """
    if db.in_transaction():
        await db.rollback()
    for attempt in range(4):
        try:
            await db.execute(text("BEGIN IMMEDIATE"))
            return
        except OperationalError as exc:
            await db.rollback()
            if "locked" not in str(exc).lower() and "busy" not in str(exc).lower():
                raise
            if attempt == 3:
                raise
            await asyncio.sleep(0.05 * (attempt + 1))


async def apply_book_knowledge_sync(
    db: AsyncSession, *, novel_id: str, user_id: str, decisions: list[dict] | None,
    genre: str = "", include_baseline: bool = False,
) -> dict:
    """只应用调用方明确选择的差异项（未给出的绝不应用；冲突必须显式动作）。

    decisions 元素：``{"copy_id": ..., "action": ...}`` 或 ``{"source_key": ...,
    "action": "add"}``。action 对非冲突项可省略（按分组推断）；conflict 必须
    在 keep_local / adopt_source / save_as_new 中逐条选择。整个 apply 单事务；
    异常回滚（旧副本/索引保持原样），可重试；重复提交已无差异的项按 skip 处理。
    """
    decisions = list(decisions or [])
    await _begin_apply_transaction(db)
    preview = await preview_book_knowledge_sync(
        db, novel_id=novel_id, user_id=user_id, genre=genre,
        include_baseline=include_baseline,
    )
    by_copy: dict[str, dict] = {}
    by_source: dict[str, dict] = {}
    for group in preview["groups"]:
        for item in group["items"]:
            if item.get("copy_id"):
                by_copy[item["copy_id"]] = item
            by_source[item["source_key"]] = item

    synced = kept_local = saved_as_new = skipped = 0
    results: list[dict] = []
    saved_names: list[str] = []
    seen: set[str] = set()
    titles = await _all_titles(db, novel_id, user_id)

    try:
        for raw in decisions:
            if not isinstance(raw, dict):
                raise BookSyncError("decisions 每项必须是对象")
            copy_id = _s(raw.get("copy_id") or raw.get("id")).strip()
            source_key = _s(raw.get("source_key")).strip()
            item = by_copy.get(copy_id) if copy_id else by_source.get(source_key)
            action = _s(raw.get("action")).strip()
            if item is None:
                skipped += 1
                continue
            item_key = f"{item['group']}:{item.get('copy_id') or item['source_key']}"
            if item_key in seen:
                continue
            seen.add(item_key)
            group = item["group"]
            if not action:
                if group == "conflict":
                    raise BookSyncError(
                        "冲突行必须逐条明确选择 keep_local / adopt_source / save_as_new"
                    )
                action = _GROUP_DEFAULT_ACTION.get(group, "")
            if group == "conflict":
                if action not in CONFLICT_ACTIONS:
                    raise BookSyncError(
                        f"冲突行动作非法：{action!r}（只认 keep_local/adopt_source/save_as_new）"
                    )
            elif action not in _GROUP_DEFAULT_ACTION.values():
                raise BookSyncError(f"动作非法：{action!r}")

            if group == "added":
                src_content = item["after"]
                # source_key 即来源 id；新增必须用当前预览里真实可见的来源内容
                copy = await _new_copy_from_content(
                    db, novel_id=novel_id, user_id=user_id, content=src_content,
                    title=_title_exists(
                        titles, _s(item.get("title")) or "知识条目"
                    ),
                    source_version=int(item["source_version"]),
                    layer=item["source_layer"], source_key=item["source_key"],
                )
                titles.add(copy.title)
                synced += 1
                results.append({
                    "action": "add", "copy_id": copy.id,
                    "source_key": item["source_key"], "group": group,
                    "title": copy.title,
                })
                continue

            copy = None
            if item.get("copy_id"):
                copy = (await db.execute(
                    select(KbBookEntry).where(
                        KbBookEntry.id == item["copy_id"],
                        KbBookEntry.novel_id == novel_id,
                        KbBookEntry.user_id == user_id,
                    )
                )).scalar_one_or_none()
            if copy is None:
                skipped += 1
                continue

            if group in ("updated", "restored"):
                if action not in ("update", "restore"):
                    raise BookSyncError(f"分组 {group} 不支持动作 {action!r}")
                content = item["after"]
                _apply_content(copy, content)
                copy.rev = int(copy.rev or 0) + 1
                copy.source_version = int(item["source_version"])
                copy.source_baseline_json = _snapshot_json(
                    item["source_layer"], item["source_version"], content
                )
                copy.local_modified = False
                copy.source_state = "available"
                copy.resolved_source_version = None
                await _replace_copy_tags(db, copy, content)
                synced += 1
                results.append({
                    "action": action, "copy_id": copy.id, "source_key": copy.src_key,
                    "group": group, "title": copy.title,
                })
            elif group == "hidden":
                copy.source_state = "source_hidden"
                synced += 1
                results.append({
                    "action": "hide", "copy_id": copy.id,
                    "source_key": copy.src_key, "group": group,
                })
            elif group == "source_removed":
                copy.source_state = "source_removed"
                synced += 1
                results.append({
                    "action": "mark_removed", "copy_id": copy.id,
                    "source_key": copy.src_key, "group": group,
                })
            elif group == "conflict":
                content = item["after"]
                layer = item["source_layer"]
                source_version = int(item["source_version"])
                if action == "adopt_source":
                    _apply_content(copy, content)
                    copy.rev = int(copy.rev or 0) + 1
                    copy.source_version = source_version
                    copy.source_baseline_json = _snapshot_json(
                        layer, source_version, content
                    )
                    copy.local_modified = False
                    copy.source_state = "available"
                    copy.resolved_source_version = None
                    await _replace_copy_tags(db, copy, content)
                    synced += 1
                    results.append({
                        "action": action, "copy_id": copy.id,
                        "source_key": copy.src_key, "group": group,
                        "title": copy.title,
                    })
                elif action == "keep_local":
                    copy.source_version = source_version
                    copy.source_baseline_json = _snapshot_json(
                        layer, source_version, content
                    )
                    copy.resolved_source_version = source_version
                    copy.source_state = "available"
                    copy.local_modified = content_key(item["local"]) != content_key(content)
                    kept_local += 1
                    results.append({
                        "action": action, "copy_id": copy.id,
                        "source_key": copy.src_key, "group": group,
                        "title": copy.title,
                    })
                else:  # save_as_new
                    base_name = f"{copy.title or item.get('title') or '知识条目'}（来源更新）"
                    new_title = _title_exists(titles, base_name)
                    new_copy = await _new_copy_from_content(
                        db, novel_id=novel_id, user_id=user_id, content=content,
                        title=new_title, source_version=source_version,
                        layer=layer, source_key="", linked=False,
                    )
                    # 独立本地副本：不挂来源链接（避免被再当来源管理副本/唯一键冲突）
                    evidence = _json_dict(new_copy.evidence_json)
                    evidence["saved_as_new_from"] = {
                        "source_key": copy.src_key, "source_layer": layer,
                        "source_version": source_version,
                        "original_entry_id": copy.id,
                    }
                    new_copy.evidence_json = json.dumps(evidence, ensure_ascii=False)
                    titles.add(new_title)
                    # 原条目保留本地内容与 local_modified；仅记录此来源版本已解决，
                    # 防止同一来源版本重复弹冲突（来源以后有新变化会再出现）。
                    copy.source_version = source_version
                    copy.source_baseline_json = _snapshot_json(
                        layer, source_version, content
                    )
                    copy.resolved_source_version = source_version
                    copy.local_modified = content_key(item["local"]) != content_key(content)
                    copy.source_state = "available"
                    saved_as_new += 1
                    saved_names.append(new_title)
                    results.append({
                        "action": action, "copy_id": copy.id,
                        "source_key": copy.src_key, "group": group,
                        "title": copy.title, "saved_as_new_id": new_copy.id,
                        "saved_as_new_title": new_title,
                        "message": f"已另存为「{new_title}」，本地版本保留。",
                    })
            else:
                raise BookSyncError(f"未知分组：{group!r}")

        await db.commit()
    except Exception:
        await db.rollback()
        raise

    message = f"已同步 {synced} 条；保留本地 {kept_local} 条；另存 {saved_as_new} 条"
    return {
        "novel_id": novel_id,
        "synced": synced,
        "kept_local": kept_local,
        "saved_as_new": saved_as_new,
        "skipped": skipped,
        "message": message,
        "saved_as_new_names": saved_names,
        "results": results,
    }
