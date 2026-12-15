"""book memory——书级 agent 记忆与项目决策（c-agent-chat-memory 批3/批4）。

四层记忆 scope 的「按书」新增层：助手对一本书积累的写作规矩（book_agent_memory，
DB 表）＋协作方向性结论留痕（决策档案，c-agent-decision-archive 起改文件）。注入
L1 系统提示词（身份→人格→书记忆→围栏→协议→域纪律的书记忆位）；助手经记忆工具
自主维护（免授权——只影响后续提示词，不碰书稿）。生命周期随书：删书时应用层级
联清理（novels/router.py delete 调 delete_book_memory；image_assets 先例同款）。

决策档案（c-agent-decision-archive）：DATA_ROOT/decisions/<novel_id>.jsonl
append-only 全量留痕——**永不截断**。注入分层：预算内最近决策全文→更早决策
降级一行索引→尾注告知在档总数（模型经 recall_decisions 按需召回全文）。
旧的「超限静默丢弃」行为退役——半年前的决定不再被预算挤掉。

容量护栏：记忆段超限截断降级（决策降级为索引而非丢弃），SHALL NOT 因记忆超限
拒答或挤掉身份/围栏段。注入与工具读同源（本模块单一实现）——两套口径漂移禁。
"""

from __future__ import annotations

import asyncio
import json
import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import delete as sa_delete
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from config import DATA_ROOT
from models.assistant import BookAgentMemory, BookDecision

# 注入容量护栏（字符预算）：记忆条目超限裁剪；决策超限降级索引（不丢弃）
MEMORY_CHAR_BUDGET = 800
DECISION_CHAR_BUDGET = 1200
DECISION_INDEX_BUDGET = 600  # 索引行预算（日期+首句一行约 40 字 ≈ 15 条）
MAX_MEMORY_CONTENT_LENGTH = 2000

# 书级记忆的分类（c-agent-kb-memory 3.1）：
#   writing_rule —— 已确认的写作规则，正文生成 + 助手对话都注入
#   decision     —— 只用于对话的项目决定（book_decisions 文件档案仍是另一来源）
#   note         —— 只用于对话的笔记（旧库搬迁默认；历史数据绝不自动进正文）
MEMORY_KIND_WRITING_RULE = "writing_rule"
MEMORY_KIND_DECISION = "decision"
MEMORY_KIND_NOTE = "note"
MEMORY_KINDS = (MEMORY_KIND_WRITING_RULE, MEMORY_KIND_DECISION, MEMORY_KIND_NOTE)
#: 共享写作规矩段的固定标题（正文与助手对话必须逐字同源）。
WRITING_RULES_HEADER = "── 本书写作规矩（作者已确认）──"
#: 卡片/回执定位的主管理入口（4.x UI 实装前先由服务端文案定位）。
MEMORY_MANAGEMENT_LABEL = "每本书 → 设定 → 写作记忆"


def normalize_memory_kind(kind: str | None) -> str:
    """写入时校验分类；旧行/缺失（NULL/空）一律按 note 读，不自动成规矩。"""
    value = str(kind or "").strip()
    if value not in MEMORY_KINDS:
        raise ValueError(f"未知记忆分类: {kind!r}（可选: {', '.join(MEMORY_KINDS)}）")
    return value


def memory_kind(row: object) -> str:
    """读侧归一：旧库缺列/空值默认 note（绝不默认 writing_rule）。"""
    value = str(getattr(row, "kind", "") or "").strip()
    return value if value in MEMORY_KINDS else MEMORY_KIND_NOTE


def is_memory_effective(row: object) -> bool:
    """未被软清除且未被单条停用＝当前有效。"""
    return (
        getattr(row, "cleared_at", None) is None
        and getattr(row, "disabled_at", None) is None
    )


def _utc_naive(value: datetime | None = None) -> datetime:
    """全仓 SQLite 的 naive UTC 口径；aware datetime 转成 naive UTC 再比较。"""
    if value is None:
        return datetime.now(UTC).replace(tzinfo=None)
    if value.tzinfo is not None:
        return value.astimezone(UTC).replace(tzinfo=None)
    return value


def _now(value: datetime | None = None) -> str:
    # 微秒精度（决策同秒追加的倒序稳定——平局由 id 兜底仍可能翻，先提精度）
    # 3.3 起统一 UTC naive（字符串格式与旧数据兼容）。
    return _utc_naive(value).strftime("%Y-%m-%d %H:%M:%S.%f")


def _new_id() -> str:
    return uuid.uuid4().hex


async def list_memories(
    db: AsyncSession,
    novel_id: str,
    *,
    include_inactive: bool = False,
    kind: str | None = None,
) -> list[BookAgentMemory]:
    """该书记忆（按更新时间新→旧）。

    默认只返回有效条目（未 cleared_at 且未停用）——工具召回/注入都用此口径，
    不能说已清除/停用的记忆还生效。管理面可传 ``include_inactive=True`` 看
    全量审计；``kind`` 过滤按读侧归一（旧 NULL kind = note）。
    """
    stmt = select(BookAgentMemory).where(BookAgentMemory.novel_id == novel_id)
    if not include_inactive:
        stmt = stmt.where(
            BookAgentMemory.cleared_at.is_(None),
            BookAgentMemory.disabled_at.is_(None),
        )
    rows = list((await db.execute(
        stmt.order_by(BookAgentMemory.updated_at.desc())
    )).scalars())
    if kind is not None:
        want = str(kind)
        rows = [r for r in rows if memory_kind(r) == want]
    return rows


async def list_decisions(
    novel_id: str, *, include_inactive: bool = False
) -> list[DecisionRow]:
    """该书项目决策（决策档案文件；按时间新→旧——注入与召回同一口径）。

    默认只返回有效（未逐条停用）决策；管理投影可传 include_inactive=True。
    """
    rows = _read_decisions(novel_id)
    if not include_inactive:
        rows = [d for d in rows if not getattr(d, "disabled_at", "")]
    return sorted(rows, key=lambda d: (d.created_at, d.id), reverse=True)


@dataclass
class DecisionRow:
    """决策档案行（文件行的内存形态；字段名与原 BookDecision ORM 行同形）。"""

    id: str
    decision: str
    reason: str
    created_at: str
    # 3.5 逐条停用（NULL/空＝有效）；旧行缺字段默认有效。
    disabled_at: str = ""


def _decisions_path(novel_id: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", novel_id or ""):
        raise ValueError(f"bad novel_id: {novel_id!r}")
    return Path(DATA_ROOT) / "decisions" / f"{novel_id}.jsonl"


def _read_decisions(novel_id: str) -> list[DecisionRow]:
    """读决策档案（坏行/半行跳过——崩溃残迹容忍，会话文件同款口径）。"""
    path = _decisions_path(novel_id)
    if not path.is_file():
        return []
    out: list[DecisionRow] = []
    try:
        raw = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return out
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and obj.get("id"):
            out.append(
                DecisionRow(
                    id=str(obj.get("id") or ""),
                    decision=str(obj.get("decision") or ""),
                    reason=str(obj.get("reason") or ""),
                    created_at=str(obj.get("created_at") or ""),
                    disabled_at=str(obj.get("disabled_at") or ""),
                )
            )
    return out


async def upsert_memory(
    db: AsyncSession,
    novel_id: str,
    content: str,
    memory_id: str | None = None,
    *,
    kind: str | None = None,
    commit: bool = True,
    source_message_id: str | None = None,
    source_interaction_id: str | None = None,
    consent_kind: str | None = None,
) -> BookAgentMemory:
    """增/改一条书级记忆（写协议入口；内容剥空白，空/超长拒绝）。

    - 新建不传 ``kind`` 默认 ``note``（只用于对话，绝不默认 writing_rule）。
    - 带 id 更新：``kind=None`` 保留原分类；显式传 kind 才改分类。
    - ``source_message_id`` / ``source_interaction_id`` / ``consent_kind`` 是
      服务端记录的来源证据（只有 3.2 的校验通过路径才会写 writing_rule）。
    - ``commit=False`` 供调用方把记忆写入与交互/证据事件放进同一事务。
    """
    text = (content or "").strip()
    if not text:
        raise ValueError("记忆内容不能为空")
    if len(text) > MAX_MEMORY_CONTENT_LENGTH:
        raise ValueError(f"记忆内容过长（最多 {MAX_MEMORY_CONTENT_LENGTH} 字）")
    row: BookAgentMemory | None = None
    if memory_id:
        found = await db.execute(
            select(BookAgentMemory).where(
                BookAgentMemory.id == memory_id,
                BookAgentMemory.novel_id == novel_id,
            )
        )
        row = found.scalars().first()
    now = _now()
    if row is None:
        chosen = normalize_memory_kind(kind if kind is not None else MEMORY_KIND_NOTE)
        row = BookAgentMemory(
            id=_new_id(), novel_id=novel_id, content=text, kind=chosen,
            created_at=now, updated_at=now,
        )
        db.add(row)
    else:
        if kind is not None:
            row.kind = normalize_memory_kind(kind)
        row.content = text
        row.updated_at = now
    if source_message_id is not None:
        row.source_message_id = source_message_id
    if source_interaction_id is not None:
        row.source_interaction_id = source_interaction_id
    if consent_kind is not None:
        row.consent_kind = consent_kind
    if commit:
        await db.commit()
        await db.refresh(row)
    else:
        await db.flush()
    return row


async def delete_memory(
    db: AsyncSession, novel_id: str, memory_id: str, *, commit: bool = True
) -> bool:
    """删一条 agent 记忆（id 不存在或非本书＝False，工具层回人话）。"""
    result = await db.execute(
        sa_delete(BookAgentMemory).where(
            BookAgentMemory.id == memory_id,
            BookAgentMemory.novel_id == novel_id,
        )
    )
    if commit:
        await db.commit()
    else:
        await db.flush()
    return bool(result.rowcount)


async def set_memory_disabled(
    db: AsyncSession, novel_id: str, memory_id: str, *,
    disabled: bool = True, commit: bool = True,
) -> BookAgentMemory | None:
    """逐条停用/恢复（停用立即影响后续注入；不删除审计行）。"""
    row = (
        await db.execute(
            select(BookAgentMemory).where(
                BookAgentMemory.id == memory_id,
                BookAgentMemory.novel_id == novel_id,
            )
        )
    ).scalars().first()
    if row is None:
        return None
    row.disabled_at = _utc_naive() if disabled else None
    row.updated_at = _now()
    if commit:
        await db.commit()
        await db.refresh(row)
    else:
        await db.flush()
    return row


async def add_decision(novel_id: str, decision: str, reason: str = "") -> DecisionRow:
    """追加一条项目决策（决策档案 append-only 一行；空决策拒绝）。"""
    text = (decision or "").strip()
    if not text:
        raise ValueError("决策内容不能为空")
    row = DecisionRow(
        id=_new_id(),
        decision=text,
        reason=(reason or "").strip(),
        created_at=_now(),
    )
    path = _decisions_path(novel_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(
            json.dumps(
                {"id": row.id, "decision": row.decision, "reason": row.reason,
                 "created_at": row.created_at},
                ensure_ascii=False,
            )
            + "\n"
        )
    return row


def _write_decisions(novel_id: str, rows: list[DecisionRow]) -> None:
    path = _decisions_path(novel_id)
    if not rows:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = []
    for row in rows:
        obj = {
            "id": row.id, "decision": row.decision, "reason": row.reason,
            "created_at": row.created_at,
        }
        if getattr(row, "disabled_at", ""):
            obj["disabled_at"] = row.disabled_at
        lines.append(json.dumps(obj, ensure_ascii=False))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


async def set_decision_disabled(
    novel_id: str, decision_id: str, *, disabled: bool = True,
) -> DecisionRow | None:
    """逐条停用/恢复项目决策（不删除审计，不提供批量入口）。"""
    rows = _read_decisions(novel_id)
    target = next((d for d in rows if d.id == decision_id), None)
    if target is None:
        return None
    target.disabled_at = _now() if disabled else ""
    _write_decisions(novel_id, rows)
    return target


async def delete_decision(novel_id: str, decision_id: str) -> bool:
    """逐条删除一条项目决策（只删除指定 id；不批量、不碰其它决策/记忆）。"""
    rows = _read_decisions(novel_id)
    kept = [d for d in rows if d.id != decision_id]
    if len(kept) == len(rows):
        return False
    _write_decisions(novel_id, kept)
    return True


async def delete_book_memory(
    db: AsyncSession, novel_id: str, *, commit: bool = True
) -> None:
    """删书级联：清空该书全部 agent 记忆（DB）＋决策档案文件（零孤儿）。

    ``commit=False`` 供删书路由把清理放进同一事务（由路由随后提交）；
    默认保持旧调用方的提交语义。
    """
    await db.execute(sa_delete(BookAgentMemory).where(BookAgentMemory.novel_id == novel_id))
    if commit:
        await db.commit()
    else:
        await db.flush()
    try:
        _decisions_path(novel_id).unlink(missing_ok=True)
    except OSError:
        pass


# ── 分组软清空（3.3）：只写 cleared_at 水位，不删审计，不碰其它组 ────────

MEMORY_GROUP_CLEAR_WRITING_RULES = "clear_writing_rules"
MEMORY_GROUP_CLEAR_NOTES = "clear_notes"
MEMORY_CLEAR_GROUP_KINDS = {
    MEMORY_GROUP_CLEAR_WRITING_RULES: MEMORY_KIND_WRITING_RULE,
    MEMORY_GROUP_CLEAR_NOTES: MEMORY_KIND_NOTE,
}


async def clear_memory_group(
    db: AsyncSession,
    novel_id: str,
    memory_group: str = "",
    *,
    group: str | None = None,
    user_id: str | None = None,
    now: datetime | None = None,
    commit: bool = True,
) -> dict:
    """按组写 cleared_at 水位（保留审计；不物理删除；不碰其它组/决策/画像）。

    - ``clear_writing_rules``：只清本书有效/停用中的 writing_rule，并撤该书
      pending 的 writing_rule_confirm（该范围确认卡 → withdrawn）。
    - ``clear_notes``：只清 note；不撤任何 pending（笔记无确认卡，且不得顺手撤
      写作规矩/画像），不碰 decision 记忆/book_decisions/画像/知识/书稿。
    - 已 cleared 的行不重复写；重复清空幂等。旧行 cleared 后不会被 upsert
      重新激活——author 必须显式新写/确认才会产生新的有效记忆。
    """
    chosen = group if group is not None else memory_group
    if chosen not in MEMORY_CLEAR_GROUP_KINDS:
        raise ValueError(
            f"未知/禁止的记忆清空分组: {chosen!r}（只允许 clear_writing_rules / clear_notes）"
        )
    kind = MEMORY_CLEAR_GROUP_KINDS[chosen]
    ts = _utc_naive(now)
    ts_text = _now(ts)

    # 读侧归一是 note（旧 NULL kind 也属于 clear_notes 范围），不能只靠 SQL =。
    all_rows = list((await db.execute(
        select(BookAgentMemory).where(BookAgentMemory.novel_id == novel_id)
    )).scalars())
    target = [
        row for row in all_rows
        if memory_kind(row) == kind and row.cleared_at is None
    ]
    for row in target:
        row.cleared_at = ts
        row.updated_at = ts_text
    if target:
        await db.flush()

    withdrawn_ids: list[str] = []
    if chosen == MEMORY_GROUP_CLEAR_WRITING_RULES:
        from assistant import agent_interaction_service as interactions
        from models.agent_runtime import AgentInteraction

        candidates: list[str] = []
        if user_id:
            candidates.append(user_id)
        else:
            # 没有给 user_id 时（服务层/测试调用）按本书 pending 的实际归属撤；
            # 正常 HTTP 路径会传已验证归属的 user_id。
            rows = await db.scalars(
                select(AgentInteraction.user_id)
                .where(
                    AgentInteraction.novel_id == novel_id,
                    AgentInteraction.kind == interactions.KIND_WRITING_RULE_CONFIRM,
                    AgentInteraction.status == interactions.STATUS_PENDING,
                )
                .distinct()
            )
            candidates = [str(u) for u in rows.all() if u]
        for uid in candidates:
            removed = await interactions.withdraw_pending_for_memory_clear(
                db, user_id=uid, memory_group=chosen,
                novel_id=novel_id, now=ts,
            )
            withdrawn_ids.extend(str(r.id) for r in removed)

    if commit:
        await db.commit()
    else:
        await db.flush()
    return {
        "ok": True,
        "memory_group": chosen,
        "novel_id": novel_id,
        "kind": kind,
        "cleared": len(target),
        "cleared_ids": [r.id for r in target],
        "withdrawn": len(withdrawn_ids),
        "withdrawn_ids": withdrawn_ids,
        "cleared_at": ts.isoformat() if target or withdrawn_ids else None,
    }


async def clear_writing_rules(
    db: AsyncSession, novel_id: str, *, user_id: str | None = None,
    now: datetime | None = None, commit: bool = True,
) -> dict:
    """只清“用于正文的写作规矩”（writing_rule）及该范围 pending。"""
    return await clear_memory_group(
        db, novel_id, MEMORY_GROUP_CLEAR_WRITING_RULES,
        user_id=user_id, now=now, commit=commit,
    )


async def clear_notes(
    db: AsyncSession, novel_id: str, *, user_id: str | None = None,
    now: datetime | None = None, commit: bool = True,
) -> dict:
    """只清对话笔记（note）；不碰 decision / book_decisions / 画像。"""
    return await clear_memory_group(
        db, novel_id, MEMORY_GROUP_CLEAR_NOTES,
        user_id=user_id, now=now, commit=commit,
    )


def _select_writing_rule_rows(
    memories: list[BookAgentMemory],
) -> tuple[list[tuple[BookAgentMemory, str]], int]:
    """按唯一 800 字预算选有效 writing_rule；返回 (选中行, 超预算省略数)。"""
    candidates: list[tuple[BookAgentMemory, str]] = []
    for m in memories or []:
        if memory_kind(m) != MEMORY_KIND_WRITING_RULE:
            continue
        if not is_memory_effective(m):
            continue
        text = (getattr(m, "content", "") or "").strip()
        if text:
            candidates.append((m, text))
    selected: list[tuple[BookAgentMemory, str]] = []
    used = 0
    omitted = 0
    for idx, (m, text) in enumerate(candidates):
        if used + len(text) > MEMORY_CHAR_BUDGET and selected:
            omitted = len(candidates) - idx
            break
        selected.append((m, text))
        used += len(text)
    return selected, omitted


def render_writing_rules_section(memories: list[BookAgentMemory]) -> str:
    """正文与助手共用写作规矩段（唯一渲染入口）。

    只取 *有效*（未清除/未停用）且 kind==writing_rule 的已确认规则；note、
    decision、book_decisions 与未确认提案（尚在 agent_interactions）永不进入。
    预算 800 字：保留最靠前规则；超出预算不静默丢弃，明确尾注还有 N 条可在
    管理入口查看。空规则返回空串——无规则时正文提示词逐字不变。
    """
    selected, omitted = _select_writing_rule_rows(memories)
    if not selected:
        return ""
    lines = [f"- {text}" for _m, text in selected]
    if omitted > 0:
        lines.append(
            f"（另有 {omitted} 条写作规矩超出预算未注入，"
            f"可在「{MEMORY_MANAGEMENT_LABEL}」查看完整。）"
        )
    return WRITING_RULES_HEADER + "\n" + "\n".join(lines)


async def load_writing_rules_context(db: AsyncSession, novel_id: str) -> dict:
    """正文装配用的写作规矩段 + 来源/版本/预算信息（正文快照落库用）。"""
    import hashlib

    rows = await list_memories(db, novel_id, kind=MEMORY_KIND_WRITING_RULE)
    selected, omitted = _select_writing_rule_rows(rows)
    text = render_writing_rules_section(rows)
    revision = (
        "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
        if text else ""
    )
    included_ids = [str(getattr(m, "id", "")) for m, _ in selected]
    content_ref = None
    if text:
        content_ref = {
            "entity_type": "book_memory_section",
            "entity_id": str(novel_id),
            "field": "writing_rules",
            "version": revision,
            "scope": "chapter_body",
            "memory_ids": included_ids,
            "included_count": len(selected),
            "omitted_count": omitted,
            "budget": MEMORY_CHAR_BUDGET,
        }
    return {
        "text": text,
        "revision": revision,
        "included_ids": included_ids,
        "included_count": len(selected),
        "omitted_count": omitted,
        "budget": MEMORY_CHAR_BUDGET,
        "content_ref": content_ref,
    }


def _render_conversation_only_notes(
    memories: list[BookAgentMemory], kind: str,
) -> list[str]:
    """只用于助手对话的记忆块（note/decision）；有效条目按预算新→旧。"""
    lines: list[str] = []
    used = 0
    for m in memories or []:
        if memory_kind(m) != kind or not is_memory_effective(m):
            continue
        text = (getattr(m, "content", "") or "").strip()
        if not text:
            continue
        if used + len(text) > MEMORY_CHAR_BUDGET and lines:
            break
        lines.append(f"- {text}")
        used += len(text)
    return lines


def render_memory_section(
    memories: list[BookAgentMemory], decisions: list[DecisionRow]
) -> str:
    """书级记忆段（助手对话注入；纯函数——容量护栏可单测）。

    3.1 分类边界：有效 writing_rule 与 note/decision 都供助手读（写作规矩段
    与正文同源于 render_writing_rules_section）；note/decision 与书稿、决策
    档案只用于助手，不进正文。决策分层（c-agent-decision-archive）：预算内最近
    决策全文→更早决策降级索引→尾注总数——不静默丢弃。全部无效/无内容空串。
    """
    block_parts: list[str] = []
    rules_text = render_writing_rules_section(memories)
    if rules_text:
        block_parts.append(rules_text)
    note_lines = _render_conversation_only_notes(memories, MEMORY_KIND_NOTE)
    if note_lines:
        block_parts.append("笔记（只用于对话，不进正文）：\n" + "\n".join(note_lines))
    decision_memory_lines = _render_conversation_only_notes(
        memories, MEMORY_KIND_DECISION
    )
    if decision_memory_lines:
        block_parts.append(
            "项目决定记忆（只用于对话，不进正文）：\n" + "\n".join(decision_memory_lines)
        )

    decision_lines: list[str] = []
    used = 0
    archive: list[str] = []  # 超全文预算的更早决策（索引层素材，新→旧）
    for d in decisions:
        if getattr(d, "disabled_at", ""):
            continue
        text = (d.decision or "").strip()
        if not text:
            continue
        extra = f"（理由：{(d.reason or '').strip()}）" if (d.reason or "").strip() else ""
        line = f"- {text}{extra}"
        if used + len(line) <= DECISION_CHAR_BUDGET or not decision_lines:
            decision_lines.append(line)
            used += len(line)
            continue
        archive.append(d)
    # 索引层：更早决策降级「[日期] 一句话」（首句 40 字封顶），索引预算封顶
    index_lines: list[str] = []
    idx_used = 0
    for d in archive:
        text = (d.decision or "").strip()
        first = re.split(r"[。；;\n]", text, 1)[0].strip()[:40]
        date = (d.created_at or "")[:10]
        line = f"- [{date}] {first}"
        if idx_used + len(line) > DECISION_INDEX_BUDGET and index_lines:
            break
        index_lines.append(line)
        idx_used += len(line)
    indexed = len(index_lines)
    older = len(archive) - indexed

    if decision_lines:
        block_parts.append("项目决定（旧的也在档，可随时查）：\n" + "\n".join(decision_lines))
    if index_lines:
        block_parts.append("更早的决定（索引）：\n" + "\n".join(index_lines))
    if older > 0:
        block_parts.append(
            f"（另有 {older} 条更早的决定在档——作家提起旧决定时用 recall_decisions 查。）"
        )
    if not block_parts:
        return ""
    return "── 这本书我们定下的规矩与决定 ──\n" + "\n\n".join(block_parts)


async def load_book_memory_section(db: AsyncSession, novel_id: str) -> str:
    """按书装载助手记忆段（注入与工具读同源；已清除/停用不注入；空书空串）。"""
    memories = await list_memories(db, novel_id)
    decisions = await list_decisions(novel_id)
    return render_memory_section(memories, decisions)


async def load_writing_rules_section(db: AsyncSession, novel_id: str) -> str:
    """正文生成用：只装载有效、已确认的 writing_rule；绝不包含 note/decision。"""
    memories = await list_memories(db, novel_id, kind=MEMORY_KIND_WRITING_RULE)
    return render_writing_rules_section(memories)


async def migrate_book_decisions() -> dict[str, int]:
    """DB book_decisions 存量 → 决策档案（c-agent-decision-archive D5）。

    幂等：同 id 已在档即跳过；fail-soft 由调用方兜（本函数只管搬）。
    DB 行保留归档（代码不再读写）。"""
    from db import async_session

    out = {"migrated": 0, "skipped": 0}

    async def _read_legacy():
        async with async_session() as db:
            rows = (
                await db.execute(
                    select(BookDecision).order_by(BookDecision.created_at, BookDecision.id)
                )
            )
            return list(rows.scalars())

    # 锁竞争退避重试（CI 实锤）——读幂等＋文件追加按 id 幂等，重试安全
    legacy = []
    for i in range(4):
        try:
            legacy = await _read_legacy()
            break
        except Exception as e:  # noqa: BLE001——重试判定：SQLite 锁竞争
            if "database is locked" not in str(e).lower() or i == 3:
                raise
            await asyncio.sleep(1.5 * (i + 1))
    seen: set[str] = set()
    paths: dict[str, Path] = {}
    for row in legacy:
        if row.novel_id not in paths:
            paths[row.novel_id] = _decisions_path(row.novel_id)
        path = paths[row.novel_id]
        existing = {d.id for d in _read_decisions(row.novel_id)}
        if row.id in seen or row.id in existing:
            out["skipped"] += 1
            seen.add(row.id)
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            f.write(
                json.dumps(
                    {"id": row.id, "decision": row.decision, "reason": row.reason,
                     "created_at": row.created_at},
                    ensure_ascii=False,
                )
                + "\n"
            )
        seen.add(row.id)
        out["migrated"] += 1
    return out
