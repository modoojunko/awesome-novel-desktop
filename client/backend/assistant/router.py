"""助手保留端点（v1 对话运行时已退役）。

v2 SQLite runtime 的对话/回看/停止/审批/权限档位/撤销/采纳由独立
``agent_sync_router`` / ``agent_sync_command_router`` 承载；本 router 仅保留
前端仍在用的非对话端点：

- GET  /capabilities            助手能力面（dialog_prose 开关）
- GET/PUT/DELETE /persona       助手人格
- GET/POST /profile*            作家画像
- GET/POST/DELETE /memory*      书级记忆管理
- GET  /writing-context/snapshots 写作规矩注入快照
- POST /diagnostics/sse-ledger  客户端 SSE 账本导出通道

旧 /chat(SSE)、/stop、/session、/session/reset、/approve、/permission-tier、
/undo、/messages/{card_id}/adopt 及其 session_store / write_gate / compact 装配
已随 v1 对话后端一并移除。
"""

from __future__ import annotations

import json
import os
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from assistant import identity as identity_mod
from auth_local.middleware import get_current_user
from db import get_db
from novels.service import get_novel

router = APIRouter(prefix="/api/novels/{project_id}/assistant", tags=["assistant"])


@router.get("/capabilities")
async def assistant_capabilities(
    project_id: str,
    user: dict = Depends(get_current_user),
):
    """助手能力面（c-agent-dialog-prose）：前端按此切 chip 形态，env 熔断回退直开。

    ASSISTANT_PROSE_FLOW=off → dialog_prose=false（正文页「生成正文」回退直开路径，
    不进对话框编排）；缺省/其他值恒 true。轻端点：不查书（chip 形态判定与书无关）。
    """
    import os

    return {
        "dialog_prose": os.environ.get("ASSISTANT_PROSE_FLOW", "").strip().lower() != "off"
    }


@router.get("/persona")
async def get_assistant_persona(
    project_id: str,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """助手人格查看（顶栏控制中心入口）：返回当前生效人格＋是否自定义覆盖。"""
    project = await get_novel(db, project_id, user["id"])
    if not project:
        raise HTTPException(404, "Project not found")
    custom = await identity_mod.load_persona(db, user["id"])
    if custom:
        try:
            identity = identity_mod.validate_identity(custom)
            return {"identity": identity, "customized": True}
        except (RuntimeError, TypeError):
            pass  # 覆盖残缺：照常回落展示生效人格
    return {"identity": await identity_mod.load_identity(), "customized": False}


@router.put("/persona")
async def update_assistant_persona(
    project_id: str,
    request: Request,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """助手人格编辑（作家自定义搭档人设；四字段必需齐全，fail-loud 校验）。"""
    project = await get_novel(db, project_id, user["id"])
    if not project:
        raise HTTPException(404, "Project not found")
    body: dict[str, Any] = {}
    try:
        raw = await request.json()
        if isinstance(raw, dict):
            body = raw
    except (ValueError, UnicodeDecodeError):
        body = {}
    identity_raw = body.get("identity")
    if not isinstance(identity_raw, dict):
        raise HTTPException(422, "identity 必填（对象）")
    try:
        saved = await identity_mod.save_persona(db, user["id"], identity_raw)
    except (RuntimeError, TypeError) as e:
        raise HTTPException(422, f"人格字段不完整：{e}") from e
    return {"ok": True, "identity": saved, "customized": True}


@router.delete("/persona")
async def reset_assistant_persona(
    project_id: str,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """助手人格恢复默认（删除用户覆盖 → 回到提示词包/内置兜底）。"""
    project = await get_novel(db, project_id, user["id"])
    if not project:
        raise HTTPException(404, "Project not found")
    await identity_mod.clear_persona(db, user["id"])
    return {"ok": True, "customized": False}


@router.get("/profile")
async def get_writer_profile(
    project_id: str,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """画像查看（四条件之一：可查看/可编辑/可清空/可暂停——本端点族承载）。"""
    from assistant import memory_management_service as management

    project = await get_novel(db, project_id, user["id"])
    if not project:
        raise HTTPException(404, "Project not found")
    view = await management.profile_management_view(
        db, user_id=user["id"], novel_id=str(project.id)
    )
    return {
        "sections": view["sections"],
        "paused": view["paused"],
        "updatedAt": view["updated_at"],
        "clearedAt": view["cleared_at"],
        "status": view["status"],
        "has_content": view["has_content"],
        "pending_proposals": view["pending_proposals"],
        "entry": view["entry"],
    }


@router.get("/profile/management")
async def get_writer_profile_management(
    project_id: str,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """画像管理面（状态/暂停/清空入口 + pending 敏感提案）；先验书主权。"""
    project = await get_novel(db, project_id, user["id"])
    if not project:
        raise HTTPException(404, "Project not found")
    from assistant import memory_management_service as management

    return await management.profile_management_view(
        db, user_id=user["id"], novel_id=str(project.id)
    )


@router.post("/profile/update")
async def update_writer_profile(
    project_id: str,
    request: Request,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """画像手填/编辑（作家自己改；与 agent 写入同一条 update_sections 链）。"""
    body: dict[str, Any] = {}
    try:
        raw = await request.json()
        if isinstance(raw, dict):
            body = raw
    except (ValueError, UnicodeDecodeError):
        body = {}
    updates = body.get("updates")
    if not isinstance(updates, dict) or not updates:
        raise HTTPException(422, "updates 必填")
    project = await get_novel(db, project_id, user["id"])
    if not project:
        raise HTTPException(404, "Project not found")
    from assistant.profile import update_sections

    result = await update_sections(
        db, user_id=user["id"], novel_id=project_id, updates=updates, kind="manual"
    )
    return result


@router.post("/profile/clear")
async def clear_writer_profile(
    project_id: str,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """一键清空画像（可清空是画像四条件之一）。"""
    project = await get_novel(db, project_id, user["id"])
    if not project:
        raise HTTPException(404, "Project not found")
    from assistant.profile import clear_profile

    await clear_profile(db, user["id"])
    return {"ok": True, "cleared": True}


@router.post("/profile/pause")
async def pause_writer_profile(
    project_id: str,
    request: Request,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """「暂停画像学习」开关（即时生效；已有内容保留）。body {"paused": bool}"""
    body: dict[str, Any] = {}
    try:
        raw = await request.json()
        if isinstance(raw, dict):
            body = raw
    except (ValueError, UnicodeDecodeError):
        body = {}
    paused = bool(body.get("paused"))
    project = await get_novel(db, project_id, user["id"])
    if not project:
        raise HTTPException(404, "Project not found")
    from assistant.profile import set_paused

    await set_paused(db, user["id"], paused)
    return {"ok": True, "paused": paused}


@router.get("/writing-context/snapshots")
async def get_writing_context_snapshots(
    project_id: str,
    chapter_ref: str | None = None,
    limit: int = 20,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """正文写作规矩注入来源快照（owner check；只读回看，不重新注入）。"""
    project = await get_novel(db, project_id, user["id"])
    if not project:
        raise HTTPException(404, "Project not found")
    from assistant.writing_context_snapshot_service import (
        list_writing_context_snapshots,
        writing_context_snapshot_to_dict,
    )

    rows = await list_writing_context_snapshots(
        db, novel_id=str(project.id), chapter_ref=chapter_ref, limit=limit
    )
    return {
        "ok": True,
        "novel_id": str(project.id),
        "items": [
            writing_context_snapshot_to_dict(row, include_text=True) for row in rows
        ],
    }


@router.get("/memory")
async def get_book_memory_management(
    project_id: str,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """书级记忆主入口服务端投影：分組/来源/版本/有效状态/管理入口。

    仅按当前 user 对 project 的 书主权读取；返回分组用于“设定 › 写作记忆”。
    """
    project = await get_novel(db, project_id, user["id"])
    if not project:
        raise HTTPException(404, "Project not found")
    from assistant import memory_management_service as management

    out = await management.book_memory_management_view(
        db, novel_id=str(project.id)
    )
    pv = await management.profile_management_view(
        db, user_id=user["id"], novel_id=str(project.id)
    )
    out["profile"] = {
        "entry": pv["entry"], "status": pv["status"], "paused": pv["paused"],
        "cleared": pv["cleared"], "cleared_at": pv["cleared_at"],
        "has_content": pv["has_content"],
        "pending_proposal_count": len(pv["pending_proposals"]),
        "actions": pv["actions"],
    }
    return out


@router.post("/memory/{memory_id}/disable")
async def disable_book_memory_item(
    project_id: str,
    memory_id: str,
    request: Request,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """逐条停用（body.disabled=false 时恢复）；条目必须属于当前书。"""
    project = await get_novel(db, project_id, user["id"])
    if not project:
        raise HTTPException(404, "Project not found")
    body: dict[str, Any] = {}
    try:
        raw = await request.json()
        if isinstance(raw, dict):
            body = raw
    except (ValueError, UnicodeDecodeError):
        body = {}
    disabled = bool(body.get("disabled", True))
    from assistant import memory_management_service as management

    item = await management.disable_memory_item(
        db, novel_id=str(project.id), item_id=memory_id, disabled=disabled
    )
    if item is None:
        raise HTTPException(404, "Memory item not found")
    await db.commit()
    return {"ok": True, "item": item, "disabled": disabled}


@router.post("/memory/{memory_id}/enable")
async def enable_book_memory_item(
    project_id: str,
    memory_id: str,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """逐条恢复入口（等价 disable body disabled=false）。"""
    project = await get_novel(db, project_id, user["id"])
    if not project:
        raise HTTPException(404, "Project not found")
    from assistant import memory_management_service as management

    item = await management.disable_memory_item(
        db, novel_id=str(project.id), item_id=memory_id, disabled=False
    )
    if item is None:
        raise HTTPException(404, "Memory item not found")
    await db.commit()
    return {"ok": True, "item": item, "disabled": False}


@router.delete("/memory/{memory_id}")
async def delete_book_memory_item(
    project_id: str,
    memory_id: str,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """逐条删除记忆/文件型项目决定（仅当前书归属；不是批量清空）。"""
    project = await get_novel(db, project_id, user["id"])
    if not project:
        raise HTTPException(404, "Project not found")
    from assistant import memory_management_service as management

    deleted = await management.delete_memory_item(
        db, novel_id=str(project.id), item_id=memory_id
    )
    if not deleted:
        raise HTTPException(404, "Memory item not found")
    await db.commit()
    return {"ok": True, "id": memory_id, "deleted": True}


@router.post("/memory/clear")
async def clear_book_memory_group(
    project_id: str,
    request: Request,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """手动按组软清空书级记忆（3.3；只允许 clear_writing_rules / clear_notes）。

    只写 cleared_at 水位，保留审计；该组 pending 同事务转 withdrawn；不碰其它
    记忆组/book_decisions/画像/知识/书稿。不接受 clear_all / 清项目决策。
    """
    project = await get_novel(db, project_id, user["id"])
    if not project:
        raise HTTPException(404, "Project not found")
    body: dict[str, Any] = {}
    try:
        raw = await request.json()
        if isinstance(raw, dict):
            body = raw
    except (ValueError, UnicodeDecodeError):
        body = {}
    group = str(body.get("group") or body.get("memory_group") or "").strip()
    if group not in ("clear_writing_rules", "clear_notes"):
        raise HTTPException(422, "group 必填，且只能是 clear_writing_rules 或 clear_notes")
    from assistant import memory

    result = await memory.clear_memory_group(
        db, str(project.id), group, user_id=user["id"]
    )
    return result


@router.post("/diagnostics/sse-ledger")
async def receive_sse_ledger(
    project_id: str,
    request: Request,
    user: dict = Depends(get_current_user),
):
    """客户端 SSE 账本反向导出通道（c-wkwebview-sse-sink-probe）。

    真机 WKWebView 无 DevTools——window.__sseLedger 经此端点批次出仓，落
    DATA_ROOT/logs/sse_client_ledger.log，与服务侧 assistant_sse_out 对拍定位
    吞点（12-12 案发盲区）。诊断闸控 SSE_DIAG_LEDGER env 置 1 才收（生产
    不设＝404 静默）；只读 append，不改任何业务行为。"""
    if os.environ.get("SSE_DIAG_LEDGER") != "1":
        raise HTTPException(404, "Not Found")
    try:
        raw = await request.json()
    except (ValueError, UnicodeDecodeError):
        raise HTTPException(422, "body 须为 JSON")
    entries = raw.get("entries") if isinstance(raw, dict) else None
    if not isinstance(entries, list) or not entries:
        raise HTTPException(422, "entries 必填且非空")
    from datetime import UTC as _UTC
    from datetime import datetime as _dtm

    from config import DATA_ROOT


    log_path = os.path.join(DATA_ROOT, "logs", "sse_client_ledger.log")
    os.makedirs(os.path.dirname(log_path), exist_ok=True)
    now = _dtm.now(_UTC).replace(tzinfo=None).isoformat(timespec="milliseconds")
    with open(log_path, "a", encoding="utf-8") as f:
        f.writelines(json.dumps(
                    {"received_at": now, "novel_id": project_id, **(e if isinstance(e, dict) else {})},
                    ensure_ascii=False,
                )
                + "\n" for e in entries[:500])
    return {"ok": True, "accepted": min(len(entries), 500)}
