"""知识库工具（c-writing-agent 批B 余项：能力围栏承诺的 KB 读/写/改域）。

知识库＝作家自己的资产（拍板④围栏内的合法操作域）。读类（kb_search/kb_read）
登录即可；写/改（kb_create_entry/kb_update_entry）走 write_gate 授权梯度＋既有
闸门（kb update_entry 自带 GateResult＋乐观并发，校验链原样生效）。
"""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import select

from assistant.tools import (
    PreviewRejected,
    Tool,
    ToolContext,
    ToolResult,
    _clip,
    _jsonable,
)

_KB_ITEM_BUDGET = 500


async def _kb_search(
    ctx: ToolContext, q: str = "", genre: str = "", concept: str = "",
    cursor: str = "", limit: int = 10,
) -> ToolResult:
    """按关键词/题材/概念检索知识库（只读；官方层需 kb-official）。

    c-agent-kb-memory 2.1：走 KnowledgeService 合并域（账号/书级副本/实例/官方
    baseline+overlay），返回稳定 entry_id、标题、摘要、来源；cursor 绑定检索
    revision，翻页期间数据变化会要求从第一页重查，不静默跳行。
    """
    from auth_local.deps import ai_access_granted
    from db import async_session
    from kb.knowledge_service import (
        KnowledgeCursorInvalid,
        KnowledgeRevisionChanged,
        KnowledgeService,
    )
    from migration.fts_index import FtsIndexNeedsRebuild

    try:
        limit = max(1, min(int(limit or 10), 30))
    except (TypeError, ValueError):
        limit = 10
    try:
        async with async_session() as session:
            page = await KnowledgeService(session, user_id=ctx.user_id).search(
                str(q or "").strip(),
                genre=str(genre or "").strip(),
                concept=str(concept or "").strip(),
                novel_id=str(getattr(ctx, "novel_id", "") or ""),
                include_baseline=ai_access_granted("kb-official"),
                limit=limit,
                cursor=str(cursor or "").strip(),
            )
    except (KnowledgeRevisionChanged, KnowledgeCursorInvalid) as exc:
        return ToolResult(ok=False, summary=str(exc))
    except FtsIndexNeedsRebuild as exc:
        return ToolResult(ok=False, summary=str(exc))

    meta = {
        "entry_ids": [h.entry_id for h in page.items],
        "sources": [h.source for h in page.items],
        "next_cursor": page.next_cursor,
        "revision": page.revision,
    }
    if not page.items:
        return ToolResult(ok=True, summary="（知识库没有匹配的条目）", meta=meta)
    lines = []
    for h in page.items:
        line = (
            f"- id={h.entry_id} source={h.source} "
            f"title={h.title or '（无标题）'}"
        )
        if h.genre or h.concept:
            line += f"｜{h.genre}/{h.concept}"
        if h.when:
            line += f"｜适用条件={json.dumps(h.when, ensure_ascii=False)}"
        if h.parent_entry_id:
            line += f"｜所属条目={h.parent_entry_id}"
        line += f"｜摘要：{_clip(str(h.summary or ''), 120)}"
        lines.append(line)
    if page.next_cursor:
        lines.append(
            "（还有更多结果：用同一组查询参数并传 "
            f"cursor={page.next_cursor} 再调 kb_search 继续）"
        )
    return ToolResult(
        ok=True, summary=_clip("\n".join(lines), _KB_ITEM_BUDGET * 3), meta=meta,
    )


async def _kb_read(ctx: ToolContext, entry_id: str, scope: str = "merged") -> ToolResult:
    """读一条知识条目/实例全文（只读）。

    scope（c-agent-kb-memory 2.1）：
    - merged（默认）：账号条目 / 本书书级副本 / 实例 / 官方 baseline+overlay
      （官方层按 kb-official 档位门禁；overlay 生效）；
    - baseline：只读实时官方基线条目（含当前用户 overlay；需 kb-official）；
    - instance：按 kb_search 返回的实例 id 读实例正文（join 所属条目校验）。
    返回 JSON（含 id/entry_id/source/title/instruction/when/payload…）；不存在或
    跨账号/跨书 id 一律「不存在或无权访问」，不泄露内容。
    """
    from auth_local.deps import ai_access_granted
    from db import async_session
    from kb.knowledge_service import KnowledgeService

    entry_id = str(entry_id or "").strip()
    scope = str(scope or "merged").strip().lower()
    if not entry_id:
        return ToolResult(ok=False, summary="缺少 entry_id。")
    if scope not in ("merged", "baseline", "instance"):
        return ToolResult(
            ok=False, summary="scope 只支持 merged / baseline / instance。"
        )
    entitled = bool(ai_access_granted("kb-official"))
    async with async_session() as session:
        svc = KnowledgeService(session, user_id=ctx.user_id)
        rec = None
        if scope == "baseline":
            if not entitled:
                return ToolResult(
                    ok=False,
                    summary="官方写作知识库是 PRO 档（kb-official）能力；当前账号无权读取，升级后可查看。",
                )
            rec = await svc.read(
                entry_id, include_baseline=True, sources=("baseline", "overlay")
            )
        elif scope == "instance":
            rec = await svc.read(
                entry_id,
                novel_id=str(getattr(ctx, "novel_id", "") or ""),
                include_baseline=entitled,
                sources=("instance",),
            )
        else:
            rec = await svc.read(
                entry_id,
                novel_id=str(getattr(ctx, "novel_id", "") or ""),
                include_baseline=entitled,
            )
            if rec is None and not entitled:
                # 不泄露官方内容，但把「存在但需升级」与「真不存在」分开。
                official = await svc.read(
                    entry_id, include_baseline=True,
                    sources=("baseline", "overlay"),
                )
                if official is not None:
                    return ToolResult(
                        ok=False,
                        summary="该条目属于官方写作知识库（kb-official）；升级后可查看，当前未返回内容。",
                    )
    if rec is None:
        return ToolResult(ok=False, summary=f"条目不存在或无权访问：{entry_id}")
    data = rec.as_dict()
    data["id"] = rec.entry_id
    return ToolResult(
        ok=True,
        summary=_clip(
            json.dumps(data, ensure_ascii=False, default=str),
            _KB_ITEM_BUDGET * 3,
        ),
    )


def _kb_validation_summary(gate: Any, detail: Any) -> str:
    """把 GateResult/detail 转成模型可读的错误（不泄露内部 tuple/异常）。"""
    data = detail if isinstance(detail, dict) else {}
    code = str(data.get("code") or "")
    if code == "rev_conflict":
        return (
            f"条目已被修改（当前 rev={data.get('current_rev')}），"
            "请先用 kb_read 重新读取后再更新；未覆盖任何内容。"
        )
    if code == "not_found":
        return "条目不存在或不属于当前账号。"
    if code == "payload":
        return f"条目内容校验未通过：{data.get('message') or 'payload 不合法'}"
    errors = getattr(gate, "errors", None) or {}
    if isinstance(errors, dict) and errors:
        return "条目校验未通过：" + "；".join(str(v) for v in errors.values())
    return "条目校验未通过。"


def _kb_runtime_ready(ctx: ToolContext) -> bool:
    return (
        getattr(ctx, "runtime_write_transaction", None) is not None
        and bool(str(getattr(ctx, "runtime_run_id", "") or ""))
    )


async def _kb_create_entry_runtime(
    ctx: ToolContext, genre: str, concept: str, title: str,
    payload: dict[str, Any], instruction: str, example: str,
) -> ToolResult:
    from assistant import agent_write_effect_service as effect_service
    from assistant.agent_kb_effect_adapter import create_kb_entry_with_runtime_receipt

    receipt_id = str(getattr(ctx, "runtime_receipt_message_id", "") or "")
    tool_call_id = str(getattr(ctx, "runtime_tool_call_id", "") or "")
    run_id = str(getattr(ctx, "runtime_run_id", "") or "")
    tx = getattr(ctx, "runtime_write_transaction", None)
    if tx is None or not tool_call_id or not receipt_id:
        return ToolResult(ok=False, summary="运行时写上下文缺失，这一步没有写入。")

    async def _writer(db, _now):
        return await create_kb_entry_with_runtime_receipt(
            db, run_id=run_id, user_id=ctx.user_id,
            genre=genre, concept=concept, title=title, payload=payload,
            instruction=instruction, example=example,
            tool_call_id=tool_call_id, receipt_message_id=receipt_id,
            step_id=str(getattr(ctx, "runtime_step_id", "") or ""),
            attempt_id=getattr(ctx, "runtime_attempt_id", None),
        )

    try:
        result = await tx(_writer)
    except effect_service.WriteEffectError as exc:
        return ToolResult(ok=False, summary=str(exc))
    return ToolResult(
        ok=True,
        summary=str(result.get("summary") or ""),
        meta={
            "runtime_receipt_message_id": str(
                result.get("receipt_message_id") or receipt_id
            ),
            "entry_id": str(result.get("entity_id") or ""),
            "rev": int(result.get("rev") or 0),
        },
    )


async def _kb_update_entry_runtime(
    ctx: ToolContext, entry_id: str, fields: dict[str, Any],
    rev: int | None,
) -> ToolResult:
    from assistant import agent_write_effect_service as effect_service
    from assistant.agent_kb_effect_adapter import update_kb_entry_with_runtime_receipt

    receipt_id = str(getattr(ctx, "runtime_receipt_message_id", "") or "")
    tool_call_id = str(getattr(ctx, "runtime_tool_call_id", "") or "")
    run_id = str(getattr(ctx, "runtime_run_id", "") or "")
    tx = getattr(ctx, "runtime_write_transaction", None)
    if tx is None or not tool_call_id or not receipt_id:
        return ToolResult(ok=False, summary="运行时写上下文缺失，这一步没有写入。")

    async def _writer(db, _now):
        return await update_kb_entry_with_runtime_receipt(
            db, run_id=run_id, user_id=ctx.user_id,
            entry_id=entry_id, fields=fields, rev=rev,
            tool_call_id=tool_call_id, receipt_message_id=receipt_id,
            step_id=str(getattr(ctx, "runtime_step_id", "") or ""),
            attempt_id=getattr(ctx, "runtime_attempt_id", None),
        )

    try:
        result = await tx(_writer)
    except effect_service.WriteEffectError as exc:
        return ToolResult(ok=False, summary=str(exc))
    return ToolResult(
        ok=True,
        summary=str(result.get("summary") or ""),
        meta={
            "runtime_receipt_message_id": str(
                result.get("receipt_message_id") or receipt_id
            ),
            "entry_id": str(result.get("entity_id") or entry_id),
            "rev": int(result.get("rev") or 0),
        },
    )


async def _kb_create_entry(
    ctx: ToolContext,
    genre: str,
    concept: str,
    title: str,
    payload: dict[str, Any],
    instruction: str = "",
    example: str = "",
) -> ToolResult:
    """新建知识库条目（写类：write_gate 授权梯度；走既有 create_entry 校验链）。

    2.2：create_entry 返回真实 (entry, gate, error) 实体（不再把 tuple 当条目）；
    参数/闸门失败先返回可读错误且不落行；运行时由 executor 注入的事务入口完成
    业务写 + effect + 回执同事务。
    """
    genre = str(genre or "").strip()
    concept = str(concept or "").strip()
    if not genre or not concept:
        return ToolResult(ok=False, summary="genre 与 concept 必填（先 read_settings/kb_search 确认题材与概念归属）。")
    if not isinstance(payload, dict) or not payload:
        return ToolResult(ok=False, summary="payload 必须是非空对象（条目内容）。")
    if _kb_runtime_ready(ctx):
        return await _kb_create_entry_runtime(
            ctx, genre, concept, str(title or ""), payload,
            str(instruction or ""), str(example or ""),
        )
    from db import async_session
    from kb.service import create_entry

    async with async_session() as session:
        entry, gate, detail = await create_entry(
            session,
            user_id=ctx.user_id,
            genre=genre,
            concept=concept,
            title=str(title or "").strip(),
            payload=payload,
            instruction=str(instruction or ""),
            example=str(example or ""),
            src_kind="assistant",
            src_ref="c-writing-agent",
        )
    if entry is None or detail is not None or not getattr(gate, "ok", False):
        return ToolResult(ok=False, summary=_kb_validation_summary(gate, detail))
    return ToolResult(
        ok=True,
        summary=(
            f"已新建知识库条目（{entry.genre}/{entry.concept}）："
            f"{_clip(str(entry.title) or entry.id, 60)}"
            f"（id: {entry.id}，rev: {entry.rev}）"
        ),
        meta={
            "write_log": {
                "entity": f"kb:{entry.id}",
                "fields": {"genre": genre, "concept": concept, "payload": payload},
                "previous": None,
            },
            "entry_id": entry.id,
            "rev": int(entry.rev or 0),
        },
    )


async def _kb_update_entry(
    ctx: ToolContext, entry_id: str, fields: dict[str, Any],
    rev: int | None = None,
) -> ToolResult:
    """改知识库条目（写类：授权梯度；既有闸门 GateResult＋乐观并发原样生效）。

    2.2：显式 rev 可选；未给时使用刚读到的 rev（同样做 CAS）。冲突/闸门失败返回
    可操作错误，不静默覆盖作者编辑。运行时走同一个 lease/fence 事务写 effect。
    """
    entry_id = str(entry_id or "").strip()
    fields = fields or {}
    if not fields:
        return ToolResult(ok=False, summary="没有要改的字段。")
    allowed = ("title", "instruction", "payload", "example", "negative_example", "genre")
    bad = [k for k in fields if k not in allowed]
    if bad:
        return ToolResult(ok=False, summary=f"字段不在白名单：{bad}（可改：{list(allowed)}）")
    if "payload" in fields and not isinstance(fields["payload"], dict):
        return ToolResult(ok=False, summary="payload 必须是对象。")
    try:
        rev_value = None if rev is None else int(rev)
    except (TypeError, ValueError):
        return ToolResult(ok=False, summary="rev 必须是整数。")
    if _kb_runtime_ready(ctx):
        return await _kb_update_entry_runtime(ctx, entry_id, dict(fields), rev_value)

    from db import async_session
    from kb.service import get_entry, update_entry

    async with async_session() as session:
        from kb.router import _entry_dict

        entry = await get_entry(session, user_id=ctx.user_id, entry_id=entry_id)
        if entry is None:
            return ToolResult(ok=False, summary=f"条目不存在：{entry_id}")
        prev = _entry_dict(entry)
        previous = {k: prev.get(k) for k in fields}
        expected_rev = rev_value if rev_value is not None else int(entry.rev or 0)
        entry2, gate, detail = await update_entry(
            session, user_id=ctx.user_id, entry_id=entry_id,
            rev=expected_rev, **{k: fields[k] for k in fields},
        )
    if entry2 is None or detail is not None or not getattr(gate, "ok", False):
        return ToolResult(ok=False, summary=_kb_validation_summary(gate, detail))
    return ToolResult(
        ok=True,
        summary=(
            f"已更新条目 {entry_id}（id: {entry2.id}，rev {expected_rev}→{entry2.rev}）："
            f"{'、'.join(fields)}"
        ),
        meta={
            "write_log": {
                "entity": f"kb:{entry_id}",
                "fields": fields,
                "previous": {k: _jsonable(v) for k, v in previous.items()},
            },
            "entry_id": entry2.id,
            "rev": int(entry2.rev or 0),
        },
    )


_KB_PREVIEW_LABELS = {
    "title": "标题",
    "instruction": "补充说明",
    "payload": "条目内容",
    "example": "例句",
    "negative_example": "反例",
    "genre": "题材",
}


def _kb_preview_value(entry, field: str):
    if field == "payload":
        try:
            value = json.loads(entry.payload_json or "{}")
        except (TypeError, ValueError):
            return {}
        return value if isinstance(value, dict) else {}
    return getattr(entry, field, "")


async def _preview_kb_create_entry(args: dict, project):
    """KB 新建授权卡：用真实 create_entry 校验链空跑后回滚，不落库。"""
    from db import async_session
    from kb.service import create_entry
    from models.project import Novel

    genre = str(args.get("genre") or "").strip()
    concept = str(args.get("concept") or "").strip()
    payload = args.get("payload")
    if not genre or not concept:
        raise PreviewRejected(
            "genre 与 concept 必填（先 read_settings/kb_search 确认题材与概念归属）。"
        )
    if not isinstance(payload, dict) or not payload:
        raise PreviewRejected("payload 必须是非空对象（条目内容）。")
    title = str(args.get("title") or "").strip()
    instruction = str(args.get("instruction") or "")
    example = str(args.get("example") or "")
    if project is None:
        return {}
    async with async_session() as db:
        project_row = await db.get(Novel, project.id)
        if project_row is None:
            return {}
        # 只验证、不提交：create_entry(commit=False) 在本次 session 内 flush，
        # 随后统一 rollback——授权卡不产生任何业务写/默认库/标签副作用。
        entry, gate, detail = await create_entry(
            db,
            user_id=project_row.user_id,
            genre=genre,
            concept=concept,
            title=title,
            payload=payload,
            instruction=instruction,
            example=example,
            src_kind="assistant",
            src_ref="c-writing-agent",
            commit=False,
        )
        if entry is None or detail is not None or not getattr(gate, "ok", False):
            await db.rollback()
            raise PreviewRejected(_kb_validation_summary(gate, detail))
        changes = [
            {
                "field": "genre",
                "label": _KB_PREVIEW_LABELS["genre"],
                "before": "",
                "after": entry.genre or "",
            },
            {
                "field": "concept",
                "label": "概念",
                "before": "",
                "after": entry.concept,
            },
            {
                "field": "title",
                "label": _KB_PREVIEW_LABELS["title"],
                "before": "",
                "after": entry.title,
            },
            {
                "field": "payload",
                "label": _KB_PREVIEW_LABELS["payload"],
                "before": {},
                "after": _kb_preview_value(entry, "payload"),
            },
        ]
        if instruction:
            changes.append(
                {
                    "field": "instruction",
                    "label": _KB_PREVIEW_LABELS["instruction"],
                    "before": "",
                    "after": instruction,
                }
            )
        if example:
            changes.append(
                {
                    "field": "example",
                    "label": _KB_PREVIEW_LABELS["example"],
                    "before": "",
                    "after": example,
                }
            )
        await db.rollback()
    return {
        "tool": "kb_create_entry",
        "entity": "kb_entry:new",
        "changes": changes,
    }


async def _preview_kb_update_entry(args: dict, project):
    """KB 更新授权卡：同 update_entry 校验链空跑，展示字段前后与 rev CAS。"""
    from db import async_session
    from kb.service import get_entry, update_entry
    from models.project import Novel

    entry_id = str(args.get("entry_id") or "").strip()
    raw_fields = args.get("fields")
    if not isinstance(raw_fields, dict) or not raw_fields:
        raise PreviewRejected("没有要改的字段。")
    allowed = (
        "title",
        "instruction",
        "payload",
        "example",
        "negative_example",
        "genre",
    )
    bad = [key for key in raw_fields if key not in allowed]
    if bad:
        raise PreviewRejected(
            f"字段不在白名单：{bad}（可改：{list(allowed)}）"
        )
    if "payload" in raw_fields and not isinstance(
        raw_fields["payload"], dict
    ):
        raise PreviewRejected("payload 必须是对象。")
    raw_rev = args.get("rev")
    try:
        rev_value = None if raw_rev is None else int(raw_rev)
    except (TypeError, ValueError):
        raise PreviewRejected("rev 必须是整数。") from None
    if not entry_id:
        raise PreviewRejected("没说要改哪一条知识库条目。")
    if project is None:
        return {}
    async with async_session() as db:
        project_row = await db.get(Novel, project.id)
        if project_row is None:
            return {}
        entry = await get_entry(
            db, user_id=project_row.user_id, entry_id=entry_id
        )
        if entry is None:
            raise PreviewRejected("条目不存在或不属于当前账号。")
        before = {
            key: _kb_preview_value(entry, key) for key in raw_fields
        }
        expected_rev = (
            rev_value if rev_value is not None else int(entry.rev or 0)
        )
        entry2, gate, detail = await update_entry(
            db,
            user_id=project_row.user_id,
            entry_id=entry_id,
            rev=expected_rev,
            commit=False,
            **{key: raw_fields[key] for key in raw_fields},
        )
        if (
            entry2 is None
            or detail is not None
            or not getattr(gate, "ok", False)
        ):
            await db.rollback()
            raise PreviewRejected(_kb_validation_summary(gate, detail))
        after = {
            key: _kb_preview_value(entry2, key) for key in raw_fields
        }
        await db.rollback()
    changes = [
        {
            "field": key,
            "label": _KB_PREVIEW_LABELS.get(key, key),
            "before": before[key],
            "after": after[key],
        }
        for key in raw_fields
    ]
    return {
        "tool": "kb_update_entry",
        "entity": f"kb_entry:{entry_id}",
        "changes": changes,
    }


# ── 写法候选检索（c-agent-dialog-prose）：按本章剧情确定性检索题材写法条目 ─────

_CRAFT_CONCEPTS = ("手法", "文风", "文笔")
_CRAFT_LIMIT_DEFAULT = 12
_CRAFT_LIMIT_MAX = 30


def _craft_terms(text: str) -> set[str]:
    """检索词（确定性）：CJK 二字串＋ASCII 词。中文无空格，决策档案的 split()
    分词 AND 用不上——与 chapter_writer lint 的 bigram 覆盖代理同思路。"""
    import re

    text = (text or "").lower()
    words = set(re.findall(r"[a-z0-9]{2,}", text))
    cjk = re.sub(r"[^\u4e00-\u9fff]", "", text)
    if len(cjk) > 1:
        words |= {cjk[i: i + 2] for i in range(len(cjk) - 1)}
    elif cjk:
        words.add(cjk)
    return words


def _when_zh(entry) -> str:
    """when_json → 「场面=打斗；情绪=燃」人话（空＝无适用条件）。"""
    try:
        w = json.loads(entry.when_json or "{}")
    except ValueError:
        return ""
    if not isinstance(w, dict):
        return ""
    parts = []
    for key, label in (("scene", "场面"), ("emotion", "情绪"), ("chapter_pos", "章位")):
        v = str(w.get(key) or "").strip()
        if v:
            parts.append(f"{label}={v}")
    return "；".join(parts)


def _when_chapter_pos(entry) -> str:
    """when_json.chapter_pos → 章位封闭值（开头/中段/卷末）；空/any/未命中＝""
    （any 与「全书适用/判不出」同义——检索侧按中性处理，不降权）。"""
    from kb.concepts import normalize_chapter_pos

    try:
        w = json.loads(entry.when_json or "{}")
    except ValueError:
        return ""
    if not isinstance(w, dict):
        return ""
    return normalize_chapter_pos(str(w.get("chapter_pos") or ""))


def _book_style_draft_lines(entries: list, *, theme: str, limit: int = 6) -> list[str]:
    """全书级文风/文笔草稿行（c-agent-prose-kb-picks）。

    只在本书文风三区未配置时使用：同题材优先，文风/文笔按概念交替取（各占一半），
    不做剧情词打分——全书级声音不是本章场景条目，按剧情筛会挑出不贴调性的条目。
    行格式与检索候选同形，但明确「不进 picks」。只读，不写设定。
    """
    same = [e for e in entries if str(getattr(e, "genre", "") or "") == theme]
    pool = same or entries
    by_concept: dict[str, list] = {}
    for e in pool:
        by_concept.setdefault(str(getattr(e, "concept", "") or ""), []).append(e)
    concepts = sorted(by_concept)  # 稳定：文风/文笔各一桶
    picked: list = []
    idx = 0
    while len(picked) < limit and any(by_concept[c] for c in concepts):
        bucket = by_concept[concepts[idx % len(concepts)]]
        if bucket:
            picked.append(bucket.pop(0))
        idx += 1
        if idx > limit * len(concepts) * 2:  # 防御空桶死循环
            break
    return [
        f"- [{getattr(e, 'concept', '')}] {getattr(e, 'title', '') or getattr(e, 'id', '')}"
        f"｜{_clip(str(getattr(e, 'instruction', '') or ''), 120)}"
        for e in picked
    ]


async def _book_base_style_entries(db, novel_id: str, genre: str) -> list:
    """书级副本里的全书级文风/文笔条目（when 空）——草稿与计数用。

    书副本（kb_book_entries）是开书时的快照，`load_style_entries` 只查账号库＋基线，
    不覆盖副本；这里补上，避免启用库的书被误报「库内没有文笔/文风条目」。
    """
    from models.kb import KbBookEntry

    rows = (
        await db.execute(
            select(KbBookEntry).where(
                KbBookEntry.novel_id == novel_id,
                KbBookEntry.status == "active",
                KbBookEntry.concept.in_(("文风", "文笔")),
            )
        )
    ).scalars().all()
    out = []
    for e in rows:
        try:
            when = json.loads(e.when_json or "{}")
        except ValueError:
            when = {}
        if isinstance(when, dict) and when:
            continue
        if str(getattr(e, "genre", "") or "") not in (genre, ""):
            continue
        out.append(e)
    out.sort(key=lambda e: 0 if str(getattr(e, "genre", "") or "") == genre else 1)
    return out


def _score_tech(rows_: list, q_terms: set, cur_pos: str, prefs: dict, now: float) -> list:
    """手法桶：剧情 bigram 主轴（0.6）＋章位加权（0.4）——零重合不再丢弃
    （保底沉底，开篇贴的条目在剧情命中不足时补位），章位不中降权带 ⚠ 可见。"""
    from kb.match import _freshness, _usefulness

    out = []
    for e in rows_:
        et = _craft_terms(
            f"{getattr(e, 'title', '') or ''} {getattr(e, 'instruction', '') or ''}"
        )
        overlap = len(q_terms & et)
        base = min(1.0, overlap / max(1, len(q_terms))) if overlap else 0.15
        epos = _when_chapter_pos(e)
        if not cur_pos or not epos or epos == "any":
            pf, pos_tag = 0.5, ""
        elif epos == cur_pos:
            pf, pos_tag = 1.0, "｜✓本章"
        else:
            pf, pos_tag = 0.3, f"｜⚠非本章（本章＝{cur_pos}）"
        score = (0.6 * base + 0.4 * pf) * _usefulness(prefs.get(e.id)) * _freshness(e, now)
        out.append((score, pos_tag, e))
    out.sort(
        key=lambda t: (
            -t[0],
            str(getattr(t[2], "title", "") or ""),
            str(getattr(t[2], "id", "")),
        )
    )
    return out


def _score_style(rows_: list, scene_sig: str, emo_sig: str, cur_pos: str, genre: str, prefs: dict, now: float) -> list:
    """文风/文笔桶：剧情 bigram 彻底退出（腔调语感文本与剧情词天然零重合，
    按剧情排＝反选）——排序轴＝题材匹配＋条件命中（章位/场面/情绪）＋有用率。"""
    from kb.concepts import normalize_emotion as _norm_emo
    from kb.concepts import normalize_scene as _norm_scene
    from kb.match import _freshness, _usefulness

    out = []
    for e in rows_:
        egenre = str(getattr(e, "genre", "") or "")
        genre_fit = 1.0 if egenre == genre else (0.7 if not egenre else 0.5)
        try:
            w = json.loads(e.when_json or "{}")
        except ValueError:
            w = {}
        w = w if isinstance(w, dict) else {}
        hits = []
        epos = _when_chapter_pos(e)
        if cur_pos and epos and epos == cur_pos:
            hits.append("章位")
        escene = str(w.get("scene") or "")
        if scene_sig and escene and _norm_scene(escene) == scene_sig:
            hits.append("场面")
        eemo = str(w.get("emotion") or "")
        if emo_sig and eemo and _norm_emo(eemo) == emo_sig:
            hits.append("情绪")
        if hits:
            cond_fit = min(1.0, 0.4 + 0.3 * len(hits))
            cond_tag = "｜命中：" + "、".join(f"{h}✓" for h in hits)
        elif w:
            cond_fit = 0.3
            cond_tag = "｜适用条件不匹配"
        else:
            cond_fit = 0.5
            cond_tag = ""
        score = (0.5 * genre_fit + 0.5 * cond_fit) * _usefulness(prefs.get(e.id)) * _freshness(e, now)
        out.append((score, cond_tag, e))
    out.sort(
        key=lambda t: (
            -t[0],
            str(getattr(t[2], "title", "") or ""),
            str(getattr(t[2], "id", "")),
        )
    )
    return out


async def _kb_search_craft(
    ctx: ToolContext,
    chapter_ref: str = "",
    query: str = "",
    concept: str = "",
    limit: int = _CRAFT_LIMIT_DEFAULT,
) -> ToolResult:
    """检索写法候选（题材内；写法块同源候选域；只读，零成本）。

    候选域与写法块同源（kb.match.digest_candidates：书级副本或账号库＋官方基线
    merged 视图）——这里返回的条目 id 才能进方案卡 picks 并被 write 链注入。
    打分双轴：手法桶＝剧情词 bigram 重合度（0.6）＋章位加权（0.4，接
    global_chapter_position 单源）；文笔/文风桶＝题材匹配＋条件命中（章位/场面/
    情绪，剧情 bigram 不进此桶）；两桶都乘有用率×新鲜度（确定性平序）。"""
    from db import async_session
    from kb.match import digest_candidates
    from models.kb import KbBookEntry, KbKnowledge, KbPref

    concept = str(concept or "").strip()
    if concept and concept not in _CRAFT_CONCEPTS:
        return ToolResult(
            ok=False, summary=f"concept 只认：{'、'.join(_CRAFT_CONCEPTS)}（留空＝全部）。"
        )
    try:
        limit = max(1, min(int(limit or _CRAFT_LIMIT_DEFAULT), _CRAFT_LIMIT_MAX))
    except (TypeError, ValueError):
        limit = _CRAFT_LIMIT_DEFAULT
    query = str(query or "").strip()
    chapter_ref = str(chapter_ref or "").strip()

    async with async_session() as db:
        # 域解析（同 write_block.prepare_write_block 口径）：书级副本非空＝书域；
        # 否则账号域＋基线层，题材必须就绪（空题材＝跨题材串味，宁可不检）
        copy_exists = (
            await db.execute(
                select(KbBookEntry.id).where(
                    KbBookEntry.novel_id == ctx.novel_id, KbBookEntry.status == "active"
                )
            )
        ).scalars().first()
        book_scope = None
        genre = ""
        # 题材名始终从本书 story 取（书域也要）：书级文风/文笔的题材贴合度与
        # 全书级草稿过滤都需要真实 genre，不能因副本存在就置空导致题材条目被排除。
        from kb.book_scope import novel_genre

        genre = await novel_genre(ctx.root_path)
        if copy_exists is None:
            if not genre:
                return ToolResult(
                    ok=True,
                    summary="本书还没设定题材——先在设定里定题材，我再按题材匹配写法条目。",
                )
        else:
            book_scope = ctx.novel_id

        # 查询文本：显式 query 优先；缺省用本章素材（概要/剧情条目/挑战）
        ch = None
        parts: list[str] = []
        if chapter_ref:
            from models.chapter import Chapter

            ch = (
                await db.execute(
                    select(Chapter).where(
                        Chapter.project_id == ctx.novel_id,
                        Chapter.ref == chapter_ref,
                        Chapter.ghost_of.is_(None),
                    )
                )
            ).scalar_one_or_none()
            if ch is not None:
                try:
                    items = json.loads(ch.plot_items or "[]")
                except ValueError:
                    items = []
                parts = [ch.summary or "", ch.challenge or ""] + [
                    str(i) for i in items if isinstance(i, str) and i.strip()
                ]
        query_text = query or "；".join(p for p in parts if p.strip())
        if not query_text.strip():
            return ToolResult(
                ok=False,
                summary="缺查询内容——给一段剧情描述，或指定 chapter_ref（我按本章概要与剧情条目匹配）。",
            )

        # 章位推算（c-kb-craft-pos-style）：接单源 global_chapter_position——章位只
        # 从 chapter_ref 解析（vol/ch 数字），不采信 query 自由文本。首章/黄金三章
        # ＝开头；其余按本章剧情阶段（拆章六档→章位映射）归 中段/卷末；判不出＝
        # 章位未定（条目章位不加权，不硬猜）。
        cur_pos = ""
        pos_label_txt = ""
        import re as _re_mod

        ref_m = _re_mod.match(r"vol-(\d+)-ch-(\d+)", chapter_ref)
        if ref_m:
            try:
                from chapters.ai_plan import global_chapter_position, position_label

                g_ch, pos_tags = await global_chapter_position(
                    db, ctx.novel_id, int(ref_m.group(1)), int(ref_m.group(2))
                )
                pos_label_txt = position_label(g_ch, pos_tags)
                if "ch1" in pos_tags or "golden3" in pos_tags:
                    cur_pos = "开头"
            except Exception:
                cur_pos = ""
        if not cur_pos and ch is not None:
            from write.write_block import _stage_to_pos

            cur_pos = _stage_to_pos(str(getattr(ch, "plot_stage", "") or ""))
        from kb.concepts import normalize_emotion as _norm_emo
        from kb.concepts import normalize_scene as _norm_scene

        scene_sig = _norm_scene(query_text)
        emo_sig = _norm_emo(query_text)

        groups = await digest_candidates(
            db, user_id=ctx.user_id, genre=genre, book_scope=book_scope
        )
        if concept == "手法":
            wanted = groups["tech"]
        elif concept in ("文风", "文笔"):
            wanted = groups["style"]
        else:
            wanted = groups["tech"] | groups["style"]
        if not wanted:
            return ToolResult(
                ok=True,
                summary=(
                    "（写法候选域为空——可直接出方案卡不带写法条目，"
                    "正文会按本书文风设定生成。）"
                ),
            )
        entry_model = KbBookEntry if book_scope else KbKnowledge
        stmt = select(entry_model).where(
            entry_model.id.in_(sorted(wanted)), entry_model.status == "active"
        )
        if not book_scope:
            stmt = stmt.where(entry_model.user_id == ctx.user_id)
        rows = (await db.execute(stmt.order_by(entry_model.id))).scalars().all()
        if not rows:
            from kb.merged import load_baseline_entries

            rows = list(await load_baseline_entries(db, user_id=ctx.user_id, ids=sorted(wanted)))
        if not rows:
            return ToolResult(
                ok=True,
                summary=(
                    "（写法候选域为空——可直接出方案卡不带写法条目，"
                    "正文会按本书文风设定生成。）"
                ),
            )
        prefs = {
            p.entry_id: p
            for p in (
                await db.execute(
                    select(KbPref).where(
                        KbPref.user_id == ctx.user_id, KbPref.entry_id.in_(sorted(wanted))
                    )
                )
            ).scalars()
        }
        # 分桶说明与书级草稿（c-agent-prose-kb-picks）：style 段为零时给出原因；
        # 本书文风三区未配置时附全书级草稿（只读、不进 picks）。
        include_tech = concept in ("", "手法")
        include_style = concept in ("", "文风", "文笔")
        base_style_count = 0
        draft_lines: list[str] = []
        if include_style:
            from assistant.style_gap import style_three_zones_empty
            from settings.style_kb import load_style_entries

            base_entries = (
                await _book_base_style_entries(db, book_scope, genre)
                if book_scope
                else await load_style_entries(db, user_id=ctx.user_id, theme=genre)
            )
            base_style_count = len(base_entries)
            if base_entries and await style_three_zones_empty(db, ctx.root_path):
                draft_lines = _book_style_draft_lines(base_entries, theme=genre)

    import datetime as _dt

    now = _dt.datetime.utcnow()
    q_terms = _craft_terms(query_text)



    # 分桶（c-agent-prose-kb-picks）：手法与场面级文笔/文风分开打分与呈现——
    # 手法＝剧情＋章位双轴；文笔/文风＝题材＋条件轴（剧情 bigram 彻底退出）。
    tech_scored = _score_tech(
        [e for e in rows if getattr(e, "concept", "") == "手法"],
        q_terms,
        cur_pos,
        prefs,
        now,
    )
    style_scored = _score_style(
        [e for e in rows if getattr(e, "concept", "") in ("文风", "文笔")],
        scene_sig,
        emo_sig,
        cur_pos,
        genre,
        prefs,
        now,
    )

    def _fmt(scored: list) -> list[str]:
        # 每段上限 6：两段候选＋草稿合计要落进 2600 字回执预算，否则段头/草稿
        # 会被 _clip 从尾部截掉（分桶就白分了）。
        cap = min(limit, 6)
        out = []
        for _score, tag, e in scored[:cap]:
            when = _when_zh(e)
            line = f"- [{e.concept}] {e.title or e.id}（id: {e.id}）"
            line += f"｜{_clip(str(e.instruction or ''), 90)}"
            if when:
                line += f"｜适用：{when}"
            if tag:
                line += tag
            out.append(line)
        return out

    head_pos = (
        f"｜本章＝{pos_label_txt}，开篇写法已加权"
        if cur_pos == "开头" and pos_label_txt
        else (f"｜本章＝{pos_label_txt}" if pos_label_txt else "｜本章＝章位未定（条目章位不加权）")
    )
    lines = [
        (
            f"写法候选（题材{genre or '书内副本'}{head_pos}；"
            "手法按剧情重合度＋章位、文笔/文风按题材与章位场面排序；"
            "选中后在方案卡 picks 里给条目 id 与一句理由）："
        )
    ]
    if include_tech:
        lines.append("【手法候选】")
        lines.extend(_fmt(tech_scored) or ["（本轮没有与剧情相关的手法候选）"])
    if include_style:
        lines.append("【场面级文笔/文风候选】")
        if style_scored:
            lines.extend(_fmt(style_scored))
        elif base_style_count:
            lines.append(
                f"（无场面级文笔/文风条目；库内 {base_style_count} 条文笔/文风均为全书级，"
                "不参与写章检索）"
            )
        else:
            lines.append("（库内没有文笔/文风条目）")
        if draft_lines:
            lines.append("")
            lines.append("【本书文风三区未配置】")
            lines.append(
                "知识库里的全书级文笔/文风草稿（按题材列出，需按本书基调筛选；"
                "与基调撕裂的不选；非写章块条目、不进 picks；"
                "建议在设定·文风 → 按题材填文风采纳，长期生效）："
            )
            lines.extend(draft_lines)
    return ToolResult(ok=True, summary=_clip("\n".join(lines), 2600))


KB_TOOLS: tuple[Tool, ...] = (
    Tool(
        name="kb_search",
        kind="read",
        parameters={
            "type": "object",
            "properties": {
                "q": {"type": "string", "description": "关键词"},
                "genre": {"type": "string", "description": "题材（可空）"},
                "concept": {"type": "string", "description": "概念（可空）"},
                "cursor": {"type": "string", "description": "分页游标（上一页回执里的 cursor；同查询使用）"},
                "limit": {"type": "integer", "description": "返回条数（默认10，最多30）"},
            },
        },
        description=(
            "检索知识库（账号/本书书级副本/实例/官方基线合并域；只读）。"
            "每条返回 id、标题、摘要与来源 source；多页时用回执里的 cursor 继续。"
        ),
        fn=_kb_search,
    ),
    Tool(
        name="kb_read",
        kind="read",
        parameters={
            "type": "object",
            "properties": {
                "entry_id": {"type": "string", "description": "条目/实例 id（从 kb_search 结果取）"},
                "scope": {
                    "type": "string",
                    "enum": ["merged", "baseline", "instance"],
                    "description": "merged=合并域（默认）；baseline=只读官方基线；instance=按实例 id 读实例",
                },
            },
            "required": ["entry_id"],
        },
        description=(
            "读一条知识条目/实例全文（只读）。scope=merged 读账号/本书书级副本/实例/"
            "官方合并域，baseline 只读官方基线（需 kb-official），instance 按实例 id 读实例正文。"
        ),
        fn=_kb_read,
    ),
    Tool(
        name="kb_create_entry",
        kind="write",
        feature_key="ai-plan",
        requires_feature="assistant-execute",
        parameters={
            "type": "object",
            "properties": {
                "genre": {"type": "string", "description": "题材"},
                "concept": {"type": "string", "description": "概念"},
                "title": {"type": "string", "description": "标题"},
                "payload": {"type": "object", "description": "条目内容（对象）"},
                "instruction": {"type": "string", "description": "补充说明（可空）"},
                "example": {"type": "string", "description": "例句（可空）"},
            },
            "required": ["genre", "concept", "title", "payload"],
        },
        description="新建知识库条目（受作家授权梯度管控；写入后有回执可撤销）。",
        fn=_kb_create_entry,
        preview_builder=_preview_kb_create_entry,
    ),
    Tool(
        name="kb_update_entry",
        kind="write",
        feature_key="ai-plan",
        requires_feature="assistant-execute",
        parameters={
            "type": "object",
            "properties": {
                "entry_id": {"type": "string", "description": "条目 id"},
                "fields": {
                    "type": "object",
                    "description": "要改的字段",
                    "properties": {
                        "title": {"type": "string"},
                        "instruction": {"type": "string"},
                        "payload": {"type": "object"},
                        "example": {"type": "string"},
                        "negative_example": {"type": "string"},
                        "genre": {"type": "string"},
                    },
                },
                "rev": {"type": "integer", "description": "条目当前 rev（来自 kb_read；可空＝使用刚读到的 rev 做 CAS）"},
            },
            "required": ["entry_id", "fields"],
        },
        description="改知识库条目（受作家授权梯度管控；既有闸门校验原样生效；写入后有回执可撤销）。",
        fn=_kb_update_entry,
        preview_builder=_preview_kb_update_entry,
    ),
Tool(
        name="kb_search_craft",
        kind="read",
        risk_level="low",
        feature_key="kb-official",
        parameters={
            "type": "object",
            "properties": {
                "chapter_ref": {"type": "string", "description": "章 ref（缺省查询时按本章概要/剧情条目匹配）"},
                "query": {"type": "string", "description": "剧情描述关键词（可空）"},
                "concept": {"type": "string", "enum": ["手法", "文风", "文笔"], "description": "只要某一类（可空＝全部）"},
                "limit": {"type": "integer", "description": "条数上限（默认 12，最大 30）"},
            },
        },
        description=(
            "检索写法候选：手法段按剧情词匹配；文笔/文风段自动按题材＋章位＋场面排序（开篇期章位加权）。返回条目 id 供方案卡 picks 用。"
            "结果分「手法候选」与「场面级文笔/文风候选」两段；全书级文笔/文风不进写章检索"
            "（走本书设定·文风三区），本书三区未配置时本工具会附全书级草稿提示（不进 picks）。"
            "生成正文前必调：先 read_chapter 看本章素材，再拿剧情调本工具；没命中会明说。"
        ),
        fn=_kb_search_craft,
    ),
)
