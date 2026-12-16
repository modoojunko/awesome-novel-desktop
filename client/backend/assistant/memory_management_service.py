"""c-agent-kb-memory 3.5 后端：书级记忆管理投影与画像管理投影。

只读投影 + 管理动作（逐条停用/恢复/删除、按组清空由既有 memory.clear_*）；
所有写入口按 novel_id/条目 id 约束，再由路由校验 Novel owner，不泄露别的书。
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from assistant import agent_interaction_service as interactions
from assistant import memory
from assistant import profile as profile_service
from models.assistant import BookAgentMemory

MAIN_ENTRY = {
    "key": "settings.writing_memory",
    "label": "设定 › 写作记忆",
    "always_visible": True,
    "tab": "settings",
    "section": "writing_memory",
}
PROFILE_ENTRY = {
    "key": "control_center.writer_profile",
    "label": "控制中心 › 作家画像",
}


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def memory_revision(content: str) -> str:
    return "sha256:" + hashlib.sha256(str(content or "").encode("utf-8")).hexdigest()[:16]


def memory_status(row: BookAgentMemory) -> str:
    if getattr(row, "cleared_at", None) is not None:
        return "cleared"
    if getattr(row, "disabled_at", None) is not None:
        return "disabled"
    return "active"


def _source_of_memory(row: BookAgentMemory) -> dict[str, Any]:
    interaction_id = getattr(row, "source_interaction_id", None) or None
    message_id = getattr(row, "source_message_id", None) or None
    consent_kind = getattr(row, "consent_kind", None) or None
    if interaction_id:
        kind = "interaction"
    elif message_id:
        kind = "user_message"
    else:
        kind = "unknown"
    return {
        "kind": kind,
        "message_id": message_id,
        "interaction_id": interaction_id,
        "consent_kind": consent_kind,
    }


def _actions_for(row: BookAgentMemory) -> list[str]:
    if memory_status(row) == "active":
        return ["disable", "delete"]
    if memory_status(row) == "disabled":
        return ["enable", "delete"]
    return ["delete"]


def memory_item(row: BookAgentMemory) -> dict[str, Any]:
    status = memory_status(row)
    return {
        "id": row.id,
        "kind": memory.memory_kind(row),
        "content": row.content,
        "effective": memory.is_memory_effective(row),
        "status": status,
        "status_label": {"active": "有效", "disabled": "停用", "cleared": "已清除"}.get(
            status, status
        ),
        "cleared": status == "cleared",
        "disabled": status == "disabled",
        "cleared_at": _iso(getattr(row, "cleared_at", None)),
        "disabled_at": _iso(getattr(row, "disabled_at", None)),
        "created_at": getattr(row, "created_at", "") or None,
        "updated_at": getattr(row, "updated_at", "") or None,
        # 版本 = 内容寻址短版本（同上下文来源口径） + 落库更新时间；来源=证据字段
        "revision": memory_revision(row.content),
        "version": memory_revision(row.content),
        "updated_version": getattr(row, "updated_at", "") or "",
        "source": _source_of_memory(row),
        "source_message_id": getattr(row, "source_message_id", None),
        "source_interaction_id": getattr(row, "source_interaction_id", None),
        "consent_kind": getattr(row, "consent_kind", None),
        "actions": _actions_for(row),
        "locator": f"settings.writing-memory:{row.id}",
        "anchor": f"writing-memory-{row.id}",
    }


def decision_item(row: Any) -> dict[str, Any]:
    """book_decisions 条目 → 管理投影条目。"""
    disabled = bool(getattr(row, "disabled_at", ""))
    status = "disabled" if disabled else "active"
    disabled_at = _iso(getattr(row, "disabled_at", None)) if disabled else None
    return {
        "id": row.id,
        "kind": "decision",
        "content": row.decision,
        "reason": row.reason,
        "effective": not disabled,
        "status": status,
        "status_label": "停用" if disabled else "有效",
        "cleared": False,
        "disabled": disabled,
        "cleared_at": None,
        "disabled_at": disabled_at,
        "created_at": row.created_at or None,
        "updated_at": disabled_at or row.created_at or None,
        "revision": memory_revision(f"{row.decision}\n{row.reason}"),
        "version": memory_revision(f"{row.decision}\n{row.reason}"),
        "source": {"kind": "book_decisions", "message_id": None,
                   "interaction_id": None, "consent_kind": None},
        "actions": ["enable", "delete"] if disabled else ["disable", "delete"],
        "locator": f"settings.writing-memory:decision:{row.id}",
        "anchor": f"writing-memory-decision-{row.id}",
    }


async def book_memory_management_view(
    db: AsyncSession, *, novel_id: str
) -> dict[str, Any]:
    """书级记忆主入口投影：用于正文 / 只用于对话（笔记、项目决定）/ inactive。"""
    memories = await memory.list_memories(db, novel_id, include_inactive=True)
    decisions = await memory.list_decisions(
        novel_id, include_inactive=True, db=db
    )
    active = [m for m in memories if memory.is_memory_effective(m)]
    inactive_memories = [m for m in memories if not memory.is_memory_effective(m)]

    body_items = [
        memory_item(m) for m in active
        if memory.memory_kind(m) == memory.MEMORY_KIND_WRITING_RULE
    ]
    note_items = [
        memory_item(m) for m in active
        if memory.memory_kind(m) == memory.MEMORY_KIND_NOTE
    ]
    decision_memory_items = [
        memory_item(m) for m in active
        if memory.memory_kind(m) == memory.MEMORY_KIND_DECISION
    ]
    file_decisions = [decision_item(d) for d in decisions if not d.disabled_at]
    inactive_items = (
        [memory_item(m) for m in inactive_memories]
        + [decision_item(d) for d in decisions if d.disabled_at]
    )
    decision_items = decision_memory_items + file_decisions
    groups = [
        {
            "key": "for_body",
            "label": "用于正文",
            "description": "已确认、当前有效且未清除/停用的写作规矩",
            "kind": "writing_rule",
            "count": len(body_items),
            "items": body_items,
        },
        {
            "key": "for_chat",
            "label": "只用于对话",
            "description": "笔记与项目决定（不进正文）",
            "count": len(note_items) + len(decision_items),
            "subgroups": [
                {
                    "key": "notes", "label": "笔记", "kind": "note",
                    "count": len(note_items), "items": note_items,
                },
                {
                    "key": "decisions", "label": "项目决定", "kind": "decision",
                    "count": len(decision_items), "items": decision_items,
                },
            ],
        },
    ]
    return {
        "ok": True,
        "novel_id": novel_id,
        "entry": MAIN_ENTRY,
        "main_entry": MAIN_ENTRY,
        "groups": groups,
        "inactive": {
            "key": "inactive", "label": "已停用/已清除（不再注入）",
            "count": len(inactive_items), "items": inactive_items,
        },
        "counts": {
            "for_body": len(body_items),
            "notes": len(note_items),
            "decisions": len(decision_items),
            "inactive": len(inactive_items),
        },
        "clear_groups": [
            {"key": "clear_writing_rules", "label": "清空用于正文的规矩",
             "kind": "writing_rule", "enabled": True},
            {"key": "clear_notes", "label": "清空对话笔记",
             "kind": "note", "enabled": True},
        ],
        "profile_entry": PROFILE_ENTRY,
    }


def _interaction_item(row: Any) -> dict[str, Any]:
    try:
        payload = json.loads(row.payload_json or "{}")
    except (TypeError, ValueError):
        payload = {}
    return {
        "id": row.id,
        "kind": row.kind,
        "status": row.status,
        "revision": row.revision,
        "original_text": payload.get("original_text") if isinstance(payload, dict) else None,
        "final_text": payload.get("final_text") if isinstance(payload, dict) else None,
        "source_message_id": row.source_message_id,
        "source_run_id": row.source_run_id,
        "consent_kind": row.consent_kind,
        "consent_message_id": row.consent_message_id,
        "created_at": _iso(row.created_at),
        "decided_at": _iso(row.decided_at),
        "decided_by": row.decided_by,
        "superseded_by_id": row.superseded_by_id,
    }


async def profile_management_view(
    db: AsyncSession, *, user_id: str, novel_id: str = ""
) -> dict[str, Any]:
    """画像管理面：当前状态、暂停/清空/更新 API 入口、敏感提案 pending。"""
    row = await profile_service.get_or_create_profile(db, user_id)
    try:
        sections = json.loads(row.sections_json or "{}")
    except (TypeError, ValueError):
        sections = {}
    if not isinstance(sections, dict):
        sections = {}
    pending = await interactions.list_interactions(
        db, user_id=user_id, kind=interactions.KIND_PROFILE_PROPOSAL,
        status=interactions.STATUS_PENDING,
    )
    # 挂书的 pending 也归同一 user 画像管理面（画像 user 级）；只暴露元数据。
    if row.paused:
        status = "paused"
    elif row.cleared_at is not None and not sections:
        status = "cleared"
    elif sections:
        status = "active"
    else:
        status = "empty"
    return {
        "ok": True,
        "entry": PROFILE_ENTRY,
        "status": status,
        "has_content": bool(sections),
        "paused": bool(row.paused),
        "cleared": bool(row.cleared_at is not None and not sections),
        "cleared_at": _iso(row.cleared_at),
        "updated_at": row.updated_at,
        "sections": sections,
        "pending_proposals": [_interaction_item(i) for i in pending],
        "actions": {
            "update": f"/api/novels/{novel_id}/assistant/profile/update",
            "pause": f"/api/novels/{novel_id}/assistant/profile/pause",
            "clear": f"/api/novels/{novel_id}/assistant/profile/clear",
        },
    }


async def disable_memory_item(
    db: AsyncSession, *, novel_id: str, item_id: str, disabled: bool = True
) -> dict[str, Any] | None:
    """逐条停用/恢复：先查 book_agent_memory；不是记忆 id 再查书级决策档案。"""
    row = await memory.set_memory_disabled(
        db, novel_id, item_id, disabled=disabled
    )
    if row is not None:
        return memory_item(row)
    # SQLite book_decisions 逐条停用
    decision = await memory.set_decision_disabled(
        novel_id, item_id, disabled=disabled, db=db, commit=False
    )
    if decision is not None:
        return decision_item(decision)
    return None


async def delete_memory_item(
    db: AsyncSession, *, novel_id: str, item_id: str
) -> bool:
    """逐条删除记忆/项目决策（按 novel 归属过滤；无批量入口）。"""
    if await memory.delete_memory(db, novel_id, item_id):
        return True
    return await memory.delete_decision(
        novel_id, item_id, db=db, commit=False
    )


__all__ = [
    "MAIN_ENTRY",
    "PROFILE_ENTRY",
    "book_memory_management_view",
    "decision_item",
    "delete_memory_item",
    "disable_memory_item",
    "memory_item",
    "memory_revision",
    "memory_status",
    "profile_management_view",
]
