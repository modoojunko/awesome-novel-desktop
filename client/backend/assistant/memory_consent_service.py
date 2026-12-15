"""书级记忆写入证据/确认交互（c-agent-kb-memory 3.1 + 3.2 后端）。

职责：
- 判定服务端可验证的“作者明确记住/记下”指令（只认当前用户已 authored 的
  user 消息；工具参数里自报的同意/引文/转述/否定句永远不算）。
- ``writing_rule`` 写入协议：有有效证据 → 直写记忆并记录 source_message_id /
  consent_kind 与 ``memory_consent`` 证据事件；否则生成
  ``agent_interactions(kind=writing_rule_confirm)`` pending 卡，当前 run 不阻塞、
  不写 memory、不注入。作者经命令 edit/approve（含改后确认）后才在批准事务
  内写 memory（``apply_approved_writing_rule``）；拒绝/撤下只留卡历史。
- note/decision 常规保存不打扰式直写，仅用于对话，不进入正文。

本模块不实现 3.3 清空/总结、3.4 时间统一、3.5 画像写入。
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from assistant import agent_interaction_service as interactions
from assistant import agent_repository as repo
from assistant import memory
from models.agent_runtime import (
    AgentInbox,
    AgentMessage,
    AgentRun,
    AgentSession,
)
from models.assistant import BookAgentMemory

EVENT_MEMORY_CONSENT = "memory_consent"
CONSENT_KIND_USER_MESSAGE = "user_message_instruction"
CONSENT_KIND_INTERACTION = "interaction_approved"
MANAGEMENT_ENTRY = "settings:writing-memory"

# 仅接受“整条作者消息以明确记忆指令开头”。不要/别/不用/否定句、引号开头、
# 转述（他说/书里写/用户原话…）都不命中——这些一律走 pending，不自动写规则。
_DIRECTIVE_PREFIX = (
    r"(?:(?:请|麻烦)(?:你)?(?:帮我)?|帮我|你)?\s*(?:要|得)?\s*"
)
_DIRECTIVE_RE = re.compile(
    r"^(?:" + _DIRECTIVE_PREFIX + r")(?:记住|记下|记牢|记一下)\s*"
    r"(?:一下)?\s*[：:，,]?\s*(?P<body>\S.*)$",
    re.DOTALL,
)
_NEGATED_START_RE = re.compile(r"^(?:不要|别|不用|不必|不是|并非|没有|没|未曾|勿|否)")
_QUESTION_OR_PARTICLE_RE = re.compile(
    r"^(?:了|吗|嘛|呢|吧|没|没有|过|的|得|就|来|对不对|不是吗)"
)
_QUOTE_STARTS = "\"'“”‘’「」『』（）()【】[]"


def is_explicit_memory_instruction(text: str | None) -> bool:
    """保守判定作者消息是否是明确“记住/记下”指令（纯函数，可单测）。

    只认整条消息开头就是直接祈使句（可带“请/麻烦/帮我/你要/以后…”前缀的
    明确记忆动词）。出现否定开头、引号包围、转述/引文上下文均不命中；无法
    可靠判断的自然语言也返回 False → 生成确认卡而不是静默写 writing_rule。
    """
    s = str(text or "").strip()
    if not s:
        return False
    if s[0] in _QUOTE_STARTS:
        return False
    if _NEGATED_START_RE.match(s):
        return False
    m = _DIRECTIVE_RE.match(s)
    if m is None:
        return False
    body = (m.group("body") or "").strip()
    if not body or body[0] in "？?。.!！，,;；:：、":
        return False
    if _QUESTION_OR_PARTICLE_RE.match(body):
        return False
    return not body.endswith(("?", "？", "吗"))


def _payload_dict(interaction: Any) -> dict:
    try:
        parsed = json.loads(interaction.payload_json or "{}")
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _memory_id_from_payload(payload: dict) -> str:
    for value in (
        payload.get("memory_id"),
        (payload.get("target") or {}).get("memory_id")
        if isinstance(payload.get("target"), dict)
        else None,
    ):
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


async def resolve_user_message_consent(
    db: AsyncSession,
    *,
    user_id: str,
    novel_id: str,
    message_id: str | None,
    run_id: str | None = None,
) -> dict[str, Any] | None:
    """验证“作者明确记住/记下”授权证据；不可验证返回 None（→ pending）。"""
    mid = str(message_id or "").strip()
    if not mid:
        return None
    message = await db.get(AgentMessage, mid)
    if message is None or message.role != "user":
        return None
    session = await db.get(AgentSession, message.session_id)
    if (
        session is None
        or session.user_id != user_id
        or session.novel_id != novel_id
        or session.cleared_at is not None
    ):
        return None
    if run_id:
        run = await db.get(AgentRun, run_id)
        if (
            run is None
            or run.user_id != user_id
            or run.novel_id != novel_id
            or run.session_id != message.session_id
        ):
            return None
        if run.inbox_id:
            inbox = await db.get(AgentInbox, run.inbox_id)
            if inbox is not None and inbox.session_id == message.session_id and inbox.request_id:
                try:
                    body = json.loads(message.payload_json or "{}")
                except (TypeError, ValueError):
                    body = {}
                message_request = str(body.get("request_id") or "")
                # 有 request_id 的当前消息必须就是本 run 的收件请求，防止拿旧
                # “记住”消息当本次工具调用的授权；缺 request_id 的旧/手写消息
                # 只做 message_id 级验证（测试/旧导入兼容）。
                if message_request and message_request != inbox.request_id:
                    return None
    if not is_explicit_memory_instruction(message.content):
        return None
    return {
        "message_id": mid,
        "session_id": message.session_id,
        "consent_kind": CONSENT_KIND_USER_MESSAGE,
    }


async def record_memory_consent_event(
    db: AsyncSession,
    *,
    run_id: str | None,
    session_id: str | None,
    user_id: str,
    memory_id: str,
    message_id: str | None,
    consent_kind: str,
    interaction_id: str | None = None,
) -> Any | None:
    """同事务写 ``memory_consent`` 证据事件（有会话才写，不影响记忆本身）。"""
    if not session_id:
        return None
    payload = {
        "memory_id": memory_id,
        "kind": memory.MEMORY_KIND_WRITING_RULE,
        "source_message_id": message_id,
        "consent_kind": consent_kind,
    }
    if interaction_id:
        payload["source_interaction_id"] = interaction_id
    if run_id:
        payload["run_id"] = run_id
    return await repo.append_event(
        db,
        session_id,
        event_type=EVENT_MEMORY_CONSENT,
        payload_json=payload,
        run_id=run_id,
        user_id=user_id,
    )


async def create_writing_rule_confirmation(
    db: AsyncSession,
    *,
    user_id: str,
    novel_id: str,
    content: str,
    memory_id: str | None = None,
    source_message_id: str | None = None,
    source_run_id: str | None = None,
    session_id: str | None = None,
    now: datetime | None = None,
) -> Any:
    """生成 writing_rule_confirm pending 卡（不写 memory、不绑定 run/不阻塞）。"""
    text = str(content or "").strip()
    if not text:
        raise ValueError("写作规矩内容不能为空")
    if len(text) > memory.MAX_MEMORY_CONTENT_LENGTH:
        raise ValueError(f"记忆内容过长（最多 {memory.MAX_MEMORY_CONTENT_LENGTH} 字）")
    target = {
        "memory_kind": memory.MEMORY_KIND_WRITING_RULE,
        "novel_id": novel_id,
        "memory_id": memory_id or None,
        "management_entry": MANAGEMENT_ENTRY,
        "management_label": memory.MEMORY_MANAGEMENT_LABEL,
    }
    extra = {
        "memory_kind": memory.MEMORY_KIND_WRITING_RULE,
        "memory_id": memory_id or None,
        "operation": "update" if memory_id else "create",
        "management_entry": MANAGEMENT_ENTRY,
        "management_label": memory.MEMORY_MANAGEMENT_LABEL,
    }
    if memory_id:
        target_key = f"writing_rule:{novel_id}:{memory_id}"
    else:
        digest = hashlib.sha1(text.encode("utf-8")).hexdigest()[:16]
        target_key = f"writing_rule:{novel_id}:new:{digest}"
    created = await interactions.create_interaction(
        db,
        user_id=user_id,
        kind=interactions.KIND_WRITING_RULE_CONFIRM,
        original_text=text,
        novel_id=novel_id,
        session_id=session_id,
        target=target,
        extra_payload=extra,
        target_key=target_key,
        source_message_id=source_message_id,
        source_run_id=source_run_id,
        now=now,
    )
    return created.interaction


async def remember_memory(
    db: AsyncSession,
    *,
    user_id: str,
    novel_id: str,
    content: str,
    kind: str | None = None,
    memory_id: str | None = None,
    message_id: str | None = None,
    run_id: str | None = None,
    session_id: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """书级记忆写入协议（remember_book_memory 工具的服务端入口）。

    返回 ``{"outcome": "saved"|"pending", "memory": row|None,
    "interaction": row|None, "consent": {...}|None}``。
    - writing_rule：有作者消息明确指令证据 → 直写 + memory_consent 事件；
      否则 → writing_rule_confirm pending（不写、不注入、不阻挡当前 run）。
    - note/decision：不打扰式直写，只供助手对话，不进正文。
    """
    text = str(content or "").strip()
    if not text:
        raise ValueError("记忆内容不能为空")
    if len(text) > memory.MAX_MEMORY_CONTENT_LENGTH:
        raise ValueError(f"记忆内容过长（最多 {memory.MAX_MEMORY_CONTENT_LENGTH} 字）")

    existing: BookAgentMemory | None = None
    if memory_id:
        existing = (
            await db.execute(
                select(BookAgentMemory).where(
                    BookAgentMemory.id == memory_id,
                    BookAgentMemory.novel_id == novel_id,
                )
            )
        ).scalars().first()
    if kind is None:
        target_kind = (
            memory.memory_kind(existing) if existing is not None
            else memory.MEMORY_KIND_NOTE
        )
    else:
        target_kind = memory.normalize_memory_kind(kind)

    resolved_session = session_id
    run = None
    if run_id:
        run = await db.get(AgentRun, run_id)
        if (
            run is None
            or run.user_id != user_id
            or run.novel_id != novel_id
        ):
            run = None
        elif not resolved_session:
            resolved_session = run.session_id

    if target_kind == memory.MEMORY_KIND_WRITING_RULE:
        consent = await resolve_user_message_consent(
            db, user_id=user_id, novel_id=novel_id,
            message_id=message_id, run_id=run_id or None,
        )
        if consent is None:
            interaction = await create_writing_rule_confirmation(
                db, user_id=user_id, novel_id=novel_id, content=text,
                memory_id=memory_id or (existing.id if existing is not None else None),
                source_message_id=message_id, source_run_id=run_id,
                session_id=resolved_session,
                now=now,
            )
            await db.commit()
            return {
                "outcome": "pending",
                "memory": None,
                "interaction": interaction,
                "consent": None,
            }
        row = await memory.upsert_memory(
            db, novel_id, text, existing.id if existing is not None else None,
            kind=memory.MEMORY_KIND_WRITING_RULE, commit=False,
            source_message_id=consent["message_id"],
            consent_kind=consent["consent_kind"],
        )
        await record_memory_consent_event(
            db,
            run_id=run_id if run is not None else None,
            session_id=consent.get("session_id") or resolved_session,
            user_id=user_id,
            memory_id=row.id,
            message_id=consent["message_id"],
            consent_kind=consent["consent_kind"],
        )
        await db.commit()
        await db.refresh(row)
        return {
            "outcome": "saved",
            "memory": row,
            "interaction": None,
            "consent": consent,
        }

    # note / decision：只用于对话，不打扰式直写（保留来源 message id 审计）。
    row = await memory.upsert_memory(
        db, novel_id, text, existing.id if existing is not None else None,
        kind=target_kind, commit=False,
        source_message_id=message_id,
    )
    await db.commit()
    await db.refresh(row)
    return {"outcome": "saved", "memory": row, "interaction": None, "consent": None}


async def apply_approved_writing_rule(
    db: AsyncSession,
    interaction: Any,
    *,
    now: datetime | None = None,
    commit: bool = False,
) -> BookAgentMemory | None:
    """作者确认（含改后确认）后，把终稿写作规矩写入 memory（同事务）。

    仅处理 ``writing_rule_confirm`` 且状态 approved；其他 kind/状态返回 None。
    幂等：同 interaction 已有 source_interaction_id 记忆时直接返回，不重复写。
    旧行 cleared_at 非空不复活（新建行）；原提案/终稿由 interaction 保留。
    """
    if interaction is None:
        return None
    if getattr(interaction, "kind", None) != interactions.KIND_WRITING_RULE_CONFIRM:
        return None
    if getattr(interaction, "status", None) != interactions.STATUS_APPROVED:
        return None
    payload = _payload_dict(interaction)
    final_text = str(payload.get("final_text") or "").strip()
    original_text = str(payload.get("original_text") or "").strip()
    if not final_text:
        final_text = original_text
    if not final_text:
        raise ValueError("approved interaction 缺少终稿文本")
    if len(final_text) > memory.MAX_MEMORY_CONTENT_LENGTH:
        raise ValueError(f"记忆内容过长（最多 {memory.MAX_MEMORY_CONTENT_LENGTH} 字）")

    existing = (
        await db.execute(
            select(BookAgentMemory).where(
                BookAgentMemory.source_interaction_id == interaction.id,
                BookAgentMemory.novel_id == interaction.novel_id,
            )
        )
    ).scalars().first()
    if existing is not None:
        return existing

    memory_id = _memory_id_from_payload(payload)
    target: BookAgentMemory | None = None
    if memory_id:
        target = await db.get(BookAgentMemory, memory_id)
        if target is not None and target.novel_id != interaction.novel_id:
            target = None
    # 软清除旧行不复活：target.cleared_at 非空 → 新建行（新的明确确认）。
    reuse_id = target.id if target is not None and target.cleared_at is None else None
    row = await memory.upsert_memory(
        db,
        interaction.novel_id or "",
        final_text,
        reuse_id,
        kind=memory.MEMORY_KIND_WRITING_RULE,
        commit=False,
        source_message_id=(
            interaction.source_message_id or interaction.consent_message_id
        ),
        source_interaction_id=interaction.id,
        consent_kind=CONSENT_KIND_INTERACTION,
    )
    if target is not None and reuse_id is not None and target.disabled_at is not None:
        # 作者在确认卡上重新确认 = 显式恢复该条有效性。
        row.disabled_at = None
    row.updated_at = memory._now()
    if commit:
        await db.commit()
        await db.refresh(row)
    else:
        await db.flush()
    return row


async def approve_interaction_with_memory(
    db: AsyncSession,
    interaction_id: str,
    *,
    user_id: str,
    final_text: str | None = None,
    expected_revision: int | None = None,
    now: datetime | None = None,
) -> tuple[Any, BookAgentMemory | None]:
    """状态机 approve + 同事务写 writing_rule memory；终态重试不重复写。"""
    result = await interactions.approve_interaction(
        db, interaction_id, user_id=user_id, final_text=final_text,
        expected_revision=expected_revision, now=now,
    )
    row = None
    if result.applied and result.interaction.status == interactions.STATUS_APPROVED:
        row = await apply_approved_writing_rule(db, result.interaction, now=now)
    return result, row


__all__ = [
    "CONSENT_KIND_INTERACTION",
    "CONSENT_KIND_USER_MESSAGE",
    "EVENT_MEMORY_CONSENT",
    "MANAGEMENT_ENTRY",
    "apply_approved_writing_rule",
    "approve_interaction_with_memory",
    "create_writing_rule_confirmation",
    "is_explicit_memory_instruction",
    "record_memory_consent_event",
    "remember_memory",
    "resolve_user_message_consent",
]
