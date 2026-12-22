"""完整备份 v10 助手数据的恢复逻辑。

只补充、不清理：同身份（``backup_origin_id + kind + source_id``）已有绑定就
跳过，本机已有同 thread_key 不覆盖 current/queue；所有目标行用新 UUID 并
用 ``agent_backup_bindings`` 保存来源→目标映射。审批回执按来源归属字段
（user/novel/thread/session/message）重绑；旧 gate 的 legacy 审批保留
``origin``/``legacy_status`` 且不再可执行。未决审批/pending 交互、run、
队列、事件永远不会在此写入。
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import select

from assistant.agent_approval_service import TERMINAL_RECEIPT_STATUSES
from assistant.agent_backup_binding_service import (
    KIND_APPROVAL,
    KIND_ARTIFACT,
    KIND_BOOK_AGENT_MEMORY,
    KIND_BOOK_DECISION,
    KIND_COMPACTION,
    KIND_INTERACTION,
    KIND_MESSAGE,
    KIND_SESSION,
    KIND_THREAD,
    KIND_WRITER_PROFILE,
    BackupBindingConflictError,
    BackupBindingOwnershipError,
    BackupTargetUnavailableError,
    ensure_restored_session,
    finalize_restored_thread,
    get_binding,
    register_binding,
    resolve_restored_references,
    resolve_target_thread,
    thread_binding_source_id,
    validate_backup_origin_id,
)
from assistant.agent_interaction_service import TERMINAL_STATUSES
from models.agent_runtime import (
    AgentApproval,
    AgentArtifact,
    AgentCompaction,
    AgentInteraction,
    AgentMessage,
    AgentSession,
)
from models.assistant import BookAgentMemory, BookDecision, WriterProfile

CATEGORY_NAMES = (
    "threads",
    "sessions",
    "messages",
    "artifacts",
    "compactions",
    "approvals",
    "interactions",
    "book_agent_memory",
    "book_decisions",
    "writer_profile",
)


def new_assistant_stats() -> dict:
    stats = {name: {"imported": 0, "skipped": 0, "failed": 0} for name in CATEGORY_NAMES}
    stats["issues"] = []
    return stats


def merge_assistant_stats(target: dict, source: dict) -> None:
    for name in CATEGORY_NAMES:
        for key in ("imported", "skipped", "failed"):
            target[name][key] += int((source.get(name) or {}).get(key) or 0)
    target.setdefault("issues", []).extend(source.get("issues") or [])


def _bump(stats: dict, category: str, outcome: str) -> None:
    stats[category][outcome] += 1


def _issue(stats: dict, message: str) -> None:
    issues = stats.setdefault("issues", [])
    if len(issues) < 200 and message not in issues:
        issues.append(message)


def _dt(value) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value
    try:
        return datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None


def _opt_dt(kwargs: dict, key: str, value) -> None:
    parsed = _dt(value)
    if parsed is not None:
        kwargs[key] = parsed


def _text(value, default: str = "") -> str:
    return default if value is None else str(value)


def _rebind_actor(value, user_id: str):
    """决定者归属重绑：系统自动决定保留 ``system``，账号用户改为当前账号。"""
    if value in (None, ""):
        return None
    if str(value) == "system":
        return "system"
    return user_id


async def _pre_binding(db, *, origin: str, kind: str, source_id: str, user_id: str):
    """同身份的已有绑定（不限目标书）——已有即跳过，不覆盖本机。"""
    if not source_id:
        return None
    return await get_binding(
        db, backup_origin_id=origin, kind=kind, source_id=source_id, user_id=user_id
    )


async def _binding_target_same_novel(
    db, *, origin: str, kind: str, source_id: str, user_id: str, novel_id: str
) -> str | None:
    """已有绑定且属于当前目标书时返回 target_id；否则 None。"""
    row = await _pre_binding(
        db, origin=origin, kind=kind, source_id=source_id, user_id=user_id
    )
    if row is None or row.novel_id != novel_id:
        return None
    return row.target_id


async def restore_book_assistant(
    db,
    *,
    backup_origin_id: str,
    user_id: str,
    novel_id: str,
    source_novel_id: str,
    section: dict,
    stats: dict,
) -> None:
    """恢复一本书的助手段（调用方拥有事务/提交；本函数只 flush）。

    逐项 SAVEPOINT 隔离失败项：一项失败只计 failed，已成功项保留。同一份
    备份重复调用由 ``agent_backup_bindings`` 幂等跳过。
    """
    if not isinstance(section, dict):
        return
    origin = validate_backup_origin_id(backup_origin_id)
    user_id = str(user_id)
    novel_id = str(novel_id)
    source_novel_id = str(source_novel_id or "")

    threads = [r for r in (section.get("agent_threads") or []) if isinstance(r, dict)]
    sessions = [r for r in (section.get("agent_sessions") or []) if isinstance(r, dict)]
    messages = [r for r in (section.get("agent_messages") or []) if isinstance(r, dict)]
    artifacts = [r for r in (section.get("agent_artifacts") or []) if isinstance(r, dict)]
    compactions = [r for r in (section.get("agent_compactions") or []) if isinstance(r, dict)]
    approvals = [r for r in (section.get("agent_approvals") or []) if isinstance(r, dict)]
    interactions = [r for r in (section.get("agent_interactions") or []) if isinstance(r, dict)]
    memories = [r for r in (section.get("book_agent_memory") or []) if isinstance(r, dict)]
    decisions = [r for r in (section.get("book_decisions") or []) if isinstance(r, dict)]

    # thread_key 集合：threads 段（带 current 指针）∪ sessions 里出现的线程。
    thread_entries: dict[str, dict] = {}
    for entry in threads:
        key = _text(entry.get("thread_key"))
        if key:
            thread_entries[key] = entry
    for session in sessions:
        key = _text(session.get("thread_key"))
        if key and key not in thread_entries:
            thread_entries[key] = {
                "thread_key": key,
                "current_session_source_id": None,
                "model_override": None,
                "thinking_override": None,
            }

    thread_state: dict[str, str] = {}

    # ── 线程：已存在不覆盖；新线程 queue_state=queued（服务原语）───────────
    for key, entry in thread_entries.items():
        try:
            source_thread_id = thread_binding_source_id(source_novel_id, key)
        except Exception as exc:  # noqa: BLE001 — 坏数据只计失败
            _bump(stats, "threads", "failed")
            _issue(stats, f"线程 {key!r} 来源身份非法：{exc}")
            thread_state[key] = "failed"
            continue
        existing = await _pre_binding(
            db, origin=origin, kind=KIND_THREAD, source_id=source_thread_id, user_id=user_id
        )
        if existing is not None and existing.novel_id != novel_id:
            _bump(stats, "threads", "skipped")
            thread_state[key] = "foreign"
            continue
        try:
            async with db.begin_nested():
                result = await resolve_target_thread(
                    db,
                    backup_origin_id=origin,
                    user_id=user_id,
                    source_novel_id=source_novel_id,
                    novel_id=novel_id,
                    thread_key=key,
                )
                if result.created:
                    thread = result.thread
                    thread.model_override = entry.get("model_override")
                    thread.thinking_override = entry.get("thinking_override")
                    await db.flush()
        except BackupTargetUnavailableError as exc:
            if getattr(exc, "code", "") == "thread_missing":
                _bump(stats, "threads", "failed")
                _issue(stats, f"线程 {key} 映射目标已清理，未复活")
                thread_state[key] = "failed"
            else:
                _bump(stats, "threads", "failed")
                _issue(stats, f"线程 {key} 恢复失败：{exc.code}")
                thread_state[key] = "failed"
            continue
        except (BackupBindingOwnershipError, BackupBindingConflictError):
            _bump(stats, "threads", "skipped")
            thread_state[key] = "foreign"
            continue
        except Exception as exc:  # noqa: BLE001
            _bump(stats, "threads", "failed")
            _issue(stats, f"线程 {key} 恢复失败：{exc}")
            thread_state[key] = "failed"
            continue
        if result.created:
            _bump(stats, "threads", "imported")
            thread_state[key] = "ok"
        else:
            # 本机原本已有的 thread_key：跳过、不写 thread 映射（后续会话归档）。
            _bump(stats, "threads", "skipped")
            thread_state[key] = "ok"

    # ── 会话 ────────────────────────────────────────────────────────────
    # source_session_id -> ("ok"|"foreign"|"cleared"|"failed", target_id|None)
    session_state: dict[str, tuple[str, str | None]] = {}

    for session in sessions:
        source_id = _text(session.get("id"))
        key = _text(session.get("thread_key"))
        if not source_id:
            _bump(stats, "sessions", "failed")
            _issue(stats, "会话缺少来源 id，已跳过")
            continue
        existing = await _pre_binding(
            db, origin=origin, kind=KIND_SESSION, source_id=source_id, user_id=user_id
        )
        if existing is not None:
            if existing.novel_id == novel_id and existing.target_id:
                target = await db.get(AgentSession, existing.target_id)
                if (
                    target is not None
                    and target.user_id == user_id
                    and target.novel_id == novel_id
                    and target.cleared_at is None
                ):
                    session_state[source_id] = ("ok", target.id)
                elif target is not None and target.cleared_at is not None:
                    session_state[source_id] = ("cleared", None)
                else:
                    session_state[source_id] = ("foreign", None)
            else:
                session_state[source_id] = ("foreign", None)
            _bump(stats, "sessions", "skipped")
            continue
        if not key:
            _bump(stats, "sessions", "failed")
            _issue(stats, f"会话 {source_id} 缺少 thread_key")
            session_state[source_id] = ("failed", None)
            continue
        tstate = thread_state.get(key)
        if tstate in ("foreign", "failed"):
            # 线程绑在别的书/目标已清空：不往其它书或墓碑里塞会话。
            _bump(stats, "sessions", "skipped" if tstate == "foreign" else "failed")
            session_state[source_id] = (tstate, None)
            continue
        try:
            result = await ensure_restored_session(
                db,
                backup_origin_id=origin,
                source_session_id=source_id,
                user_id=user_id,
                novel_id=novel_id,
                thread_key=key,
                created_at=_dt(session.get("created_at")),
                archived_at=_dt(session.get("archived_at")),
                page_cursor=_text(session.get("page_cursor")),
            )
        except BackupTargetUnavailableError as exc:
            code = getattr(exc, "code", "")
            if code == "session_cleared":
                _bump(stats, "sessions", "skipped")
                session_state[source_id] = ("cleared", None)
                _issue(stats, f"会话 {source_id} 已清空，未复活")
            else:
                _bump(stats, "sessions", "failed")
                session_state[source_id] = ("failed", None)
                _issue(stats, f"会话 {source_id} 恢复失败：{code}")
            continue
        except (BackupBindingOwnershipError, BackupBindingConflictError):
            _bump(stats, "sessions", "skipped")
            session_state[source_id] = ("foreign", None)
            continue
        except Exception as exc:  # noqa: BLE001
            _bump(stats, "sessions", "failed")
            session_state[source_id] = ("failed", None)
            _issue(stats, f"会话 {source_id} 恢复失败：{exc}")
            continue
        session_state[source_id] = ("ok", result.session.id)
        _bump(stats, "sessions", "imported" if result.created else "skipped")

    # ── 消息 ────────────────────────────────────────────────────────────
    message_target: dict[str, str] = {}

    for message in messages:
        source_id = _text(message.get("id"))
        if not source_id:
            _bump(stats, "messages", "failed")
            continue
        existing = await _pre_binding(
            db, origin=origin, kind=KIND_MESSAGE, source_id=source_id, user_id=user_id
        )
        if existing is not None:
            _bump(stats, "messages", "skipped")
            if existing.novel_id == novel_id and existing.target_id:
                message_target[source_id] = existing.target_id
            continue
        status = _text(message.get("status"), "done")
        if status == "streaming":
            # 半成品（活动 run 的流式消息）不恢复。
            _bump(stats, "messages", "skipped")
            continue
        source_session = _text(message.get("session_id"))
        sstate, target_session = session_state.get(source_session, ("failed", None))
        if sstate != "ok" or not target_session:
            _bump(stats, "messages", "skipped" if sstate in ("foreign", "cleared") else "failed")
            continue
        new_id = str(uuid.uuid4())
        try:
            kwargs = {
                "id": new_id,
                "session_id": target_session,
                "seq": int(message.get("seq") or 0),
                "role": _text(message.get("role")),
                "kind": _text(message.get("kind")),
                "content": _text(message.get("content")),
                "payload_json": _text(message.get("payload_json"), "{}"),
                "status": status,
            }
            _opt_dt(kwargs, "created_at", message.get("created_at"))
            _opt_dt(kwargs, "updated_at", message.get("updated_at") or message.get("created_at"))
            async with db.begin_nested():
                db.add(AgentMessage(**kwargs))
                await db.flush()
                registration = await register_binding(
                    db,
                    backup_origin_id=origin,
                    kind=KIND_MESSAGE,
                    source_id=source_id,
                    target_id=new_id,
                    user_id=user_id,
                    novel_id=novel_id,
                )
                if not (registration.created or registration.completed):
                    raise BackupBindingConflictError("消息身份已被占用")
        except (BackupBindingOwnershipError, BackupBindingConflictError):
            _bump(stats, "messages", "skipped")
            continue
        except Exception as exc:  # noqa: BLE001
            _bump(stats, "messages", "failed")
            _issue(stats, f"消息 {source_id} 恢复失败：{exc}")
            continue
        message_target[source_id] = new_id
        _bump(stats, "messages", "imported")

    # ── 产物（含 adopted 状态/时间、只读计划快照）────────────────────────
    for artifact in artifacts:
        source_id = _text(artifact.get("id"))
        if not source_id:
            _bump(stats, "artifacts", "failed")
            continue
        existing = await _pre_binding(
            db, origin=origin, kind=KIND_ARTIFACT, source_id=source_id, user_id=user_id
        )
        if existing is not None:
            _bump(stats, "artifacts", "skipped")
            continue
        source_session = _text(artifact.get("session_id"))
        sstate, target_session = session_state.get(source_session, ("failed", None))
        if sstate != "ok" or not target_session:
            _bump(stats, "artifacts", "skipped" if sstate in ("foreign", "cleared") else "failed")
            continue
        src_message = artifact.get("message_id")
        target_message = (
            message_target.get(_text(src_message)) if src_message else None
        )
        if src_message and not target_message:
            # 可选引用无法映射时留空（产物本身是历史资产，不因此丢）。
            _issue(stats, f"产物 {source_id} 的来源消息未映射，message_id 留空")
        new_id = str(uuid.uuid4())
        try:
            kwargs = {
                "id": new_id,
                "session_id": target_session,
                "message_id": target_message,
                "kind": _text(artifact.get("kind")),
                "payload_json": _text(artifact.get("payload_json"), "{}"),
                "target_key": artifact.get("target_key"),
                "target_version": artifact.get("target_version"),
                "status": _text(artifact.get("status"), "read_only"),
                "origin": _text(artifact.get("origin"), "runtime"),
            }
            _opt_dt(kwargs, "adopted_at", artifact.get("adopted_at"))
            _opt_dt(kwargs, "created_at", artifact.get("created_at"))
            async with db.begin_nested():
                db.add(AgentArtifact(**kwargs))
                await db.flush()
                registration = await register_binding(
                    db,
                    backup_origin_id=origin,
                    kind=KIND_ARTIFACT,
                    source_id=source_id,
                    target_id=new_id,
                    user_id=user_id,
                    novel_id=novel_id,
                )
                if not (registration.created or registration.completed):
                    raise BackupBindingConflictError("产物身份已被占用")
        except (BackupBindingOwnershipError, BackupBindingConflictError):
            _bump(stats, "artifacts", "skipped")
            continue
        except Exception as exc:  # noqa: BLE001
            _bump(stats, "artifacts", "failed")
            _issue(stats, f"产物 {source_id} 恢复失败：{exc}")
            continue
        _bump(stats, "artifacts", "imported")

    # ── 压缩摘要历史（只读快照；不作为运行检查点）────────────────────────
    for compaction in compactions:
        source_id = _text(compaction.get("id"))
        if not source_id:
            _bump(stats, "compactions", "failed")
            continue
        existing = await _pre_binding(
            db, origin=origin, kind=KIND_COMPACTION, source_id=source_id, user_id=user_id
        )
        if existing is not None:
            _bump(stats, "compactions", "skipped")
            continue
        source_session = _text(compaction.get("session_id"))
        sstate, target_session = session_state.get(source_session, ("failed", None))
        if sstate != "ok" or not target_session:
            _bump(stats, "compactions", "skipped" if sstate in ("foreign", "cleared") else "failed")
            continue
        new_id = str(uuid.uuid4())
        try:
            kwargs = {
                "id": new_id,
                "session_id": target_session,
                "covered_through_seq": int(compaction.get("covered_through_seq") or 0),
                "summary_text": _text(compaction.get("summary_text")),
                "working_state": compaction.get("working_state"),
                "model": compaction.get("model"),
            }
            _opt_dt(kwargs, "created_at", compaction.get("created_at"))
            async with db.begin_nested():
                db.add(AgentCompaction(**kwargs))
                await db.flush()
                registration = await register_binding(
                    db,
                    backup_origin_id=origin,
                    kind=KIND_COMPACTION,
                    source_id=source_id,
                    target_id=new_id,
                    user_id=user_id,
                    novel_id=novel_id,
                )
                if not (registration.created or registration.completed):
                    raise BackupBindingConflictError("压缩摘要身份已被占用")
        except (BackupBindingOwnershipError, BackupBindingConflictError):
            _bump(stats, "compactions", "skipped")
            continue
        except Exception as exc:  # noqa: BLE001
            _bump(stats, "compactions", "failed")
            _issue(stats, f"压缩摘要 {source_id} 恢复失败：{exc}")
            continue
        _bump(stats, "compactions", "imported")

    # ── 终态审批回执（含 legacy gate；只读历史，不恢复为 pending）────────
    pending_approval_links: list[tuple[str, str | None, str | None]] = []
    for approval in approvals:
        source_id = _text(approval.get("id"))
        if not source_id:
            _bump(stats, "approvals", "failed")
            continue
        existing = await _pre_binding(
            db, origin=origin, kind=KIND_APPROVAL, source_id=source_id, user_id=user_id
        )
        if existing is not None:
            _bump(stats, "approvals", "skipped")
            continue
        status = _text(approval.get("status"))
        if status not in TERMINAL_RECEIPT_STATUSES:
            # pending/未知态永不恢复成可操作卡。
            _bump(stats, "approvals", "skipped")
            continue
        origin_kind = _text(approval.get("origin"), "runtime")
        if origin_kind not in ("runtime", "legacy_import"):
            _bump(stats, "approvals", "failed")
            _issue(stats, f"审批 {source_id} origin 非法：{origin_kind}")
            continue
        source_thread = approval.get("thread_key") or None
        source_session = approval.get("session_id") or None
        source_message = approval.get("message_id") or None
        try:
            refs = await resolve_restored_references(
                db,
                backup_origin_id=origin,
                user_id=user_id,
                novel_id=novel_id,
                thread_key=source_thread if source_thread else None,
                source_session_id=str(source_session) if source_session else None,
                source_message_id=str(source_message) if source_message else None,
                require=False,
            )
        except Exception as exc:  # noqa: BLE001
            _bump(stats, "approvals", "failed")
            _issue(stats, f"审批 {source_id} 归属解析失败：{exc}")
            continue
        if refs.unresolved or not refs.session_id or not refs.message_id:
            _bump(stats, "approvals", "failed")
            _issue(
                stats,
                f"审批 {source_id} 来源归属无法映射（{','.join(refs.unresolved) or 'missing_session_message'}），未写孤儿",
            )
            continue
        run_id = approval.get("run_id")
        if origin_kind == "legacy_import":
            # 旧 gate 历史：保留 origin/legacy_status，run 引用不恢复。
            run_id = None
        elif not run_id:
            _bump(stats, "approvals", "failed")
            _issue(stats, f"审批 {source_id} 为 runtime 但缺少历史 run_id，无法满足约束")
            continue
        thread_key = _text(approval.get("thread_key"))
        if not thread_key:
            target_session = await db.get(AgentSession, refs.session_id)
            thread_key = target_session.thread_key if target_session else ""
        new_id = str(uuid.uuid4())
        try:
            kwargs = {
                "id": new_id,
                "user_id": user_id,
                "novel_id": novel_id,
                "thread_key": thread_key,
                "session_id": refs.session_id,
                "message_id": refs.message_id,
                "run_id": run_id,
                "tool_call_id": approval.get("tool_call_id"),
                "tool_name": _text(approval.get("tool_name")),
                "args_hash": approval.get("args_hash"),
                "args_json": approval.get("args_json"),
                "preview_json": approval.get("preview_json"),
                "preview_hash": approval.get("preview_hash"),
                "human_only": bool(approval.get("human_only")),
                "status": status,
                "decided_by": _rebind_actor(approval.get("decided_by"), user_id),
                "target_versions_json": approval.get("target_versions_json"),
                "tool_policy_hash": approval.get("tool_policy_hash"),
                "binding_hash": approval.get("binding_hash"),
                "origin": origin_kind,
                "legacy_status": approval.get("legacy_status"),
            }
            _opt_dt(kwargs, "expires_at", approval.get("expires_at"))
            _opt_dt(kwargs, "created_at", approval.get("created_at"))
            _opt_dt(kwargs, "decided_at", approval.get("decided_at"))
            _opt_dt(kwargs, "superseded_at", approval.get("superseded_at"))
            async with db.begin_nested():
                db.add(AgentApproval(**kwargs))
                await db.flush()
                registration = await register_binding(
                    db,
                    backup_origin_id=origin,
                    kind=KIND_APPROVAL,
                    source_id=source_id,
                    target_id=new_id,
                    user_id=user_id,
                    novel_id=novel_id,
                )
                if not (registration.created or registration.completed):
                    raise BackupBindingConflictError("审批身份已被占用")
        except (BackupBindingOwnershipError, BackupBindingConflictError):
            _bump(stats, "approvals", "skipped")
            continue
        except Exception as exc:  # noqa: BLE001
            _bump(stats, "approvals", "failed")
            _issue(stats, f"审批 {source_id} 恢复失败：{exc}")
            continue
        _bump(stats, "approvals", "imported")
        pending_approval_links.append(
            (new_id, approval.get("supersedes_approval_id"), approval.get("superseded_by_approval_id"))
        )

    # 审批间 supersede 引用按本备份映射重绑（未映射留空）。
    for target_id, src_prev, src_next in pending_approval_links:
        prev_id = next_id = None
        if src_prev:
            prev_id = await _binding_target_same_novel(
                db, origin=origin, kind=KIND_APPROVAL, source_id=str(src_prev),
                user_id=user_id, novel_id=novel_id,
            )
        if src_next:
            next_id = await _binding_target_same_novel(
                db, origin=origin, kind=KIND_APPROVAL, source_id=str(src_next),
                user_id=user_id, novel_id=novel_id,
            )
        row = await db.get(AgentApproval, target_id)
        if row is not None:
            row.supersedes_approval_id = prev_id
            row.superseded_by_approval_id = next_id

    # ── 终态确认交互（pending 永不恢复）──────────────────────────────────
    pending_interaction_links: list[tuple[str, str | None]] = []

    async def _mapped_ref(kind: str, source_id) -> str | None:
        if not source_id:
            return None
        return await _binding_target_same_novel(
            db, origin=origin, kind=kind, source_id=str(source_id),
            user_id=user_id, novel_id=novel_id,
        )

    for interaction in interactions:
        source_id = _text(interaction.get("id"))
        if not source_id:
            _bump(stats, "interactions", "failed")
            continue
        existing = await _pre_binding(
            db, origin=origin, kind=KIND_INTERACTION, source_id=source_id, user_id=user_id
        )
        if existing is not None:
            _bump(stats, "interactions", "skipped")
            continue
        status = _text(interaction.get("status"))
        if status not in TERMINAL_STATUSES:
            _bump(stats, "interactions", "skipped")
            continue
        try:
            target_session = await _mapped_ref(KIND_SESSION, interaction.get("session_id"))
            target_source_message = await _mapped_ref(
                KIND_MESSAGE, interaction.get("source_message_id")
            )
            target_consent_message = await _mapped_ref(
                KIND_MESSAGE, interaction.get("consent_message_id")
            )
        except Exception as exc:  # noqa: BLE001
            _bump(stats, "interactions", "failed")
            _issue(stats, f"交互 {source_id} 引用映射失败：{exc}")
            continue
        if interaction.get("session_id") and not target_session:
            _issue(stats, f"交互 {source_id} 的来源会话未映射，session_id 留空")
        source_novel = interaction.get("novel_id")
        target_novel = None if source_novel in (None, "") else novel_id
        new_id = str(uuid.uuid4())
        try:
            kwargs = {
                "id": new_id,
                "user_id": user_id,
                "novel_id": target_novel,
                "session_id": target_session,
                "kind": _text(interaction.get("kind")),
                "payload_json": _text(interaction.get("payload_json"), "{}"),
                "source_message_id": target_source_message,
                "consent_kind": interaction.get("consent_kind"),
                "consent_message_id": target_consent_message,
                "target_key": interaction.get("target_key"),
                "status": status,
                "decided_by": _rebind_actor(interaction.get("decided_by"), user_id),
                "revision": int(interaction.get("revision") or 1),
            }
            _opt_dt(kwargs, "created_at", interaction.get("created_at"))
            _opt_dt(kwargs, "updated_at", interaction.get("updated_at") or interaction.get("created_at"))
            _opt_dt(kwargs, "decided_at", interaction.get("decided_at"))
            async with db.begin_nested():
                db.add(AgentInteraction(**kwargs))
                await db.flush()
                registration = await register_binding(
                    db,
                    backup_origin_id=origin,
                    kind=KIND_INTERACTION,
                    source_id=source_id,
                    target_id=new_id,
                    user_id=user_id,
                    novel_id=novel_id,
                )
                if not (registration.created or registration.completed):
                    raise BackupBindingConflictError("交互身份已被占用")
        except (BackupBindingOwnershipError, BackupBindingConflictError):
            _bump(stats, "interactions", "skipped")
            continue
        except Exception as exc:  # noqa: BLE001
            _bump(stats, "interactions", "failed")
            _issue(stats, f"交互 {source_id} 恢复失败：{exc}")
            continue
        _bump(stats, "interactions", "imported")
        pending_interaction_links.append((new_id, interaction.get("superseded_by_id")))

    for target_id, src_superseded_by in pending_interaction_links:
        if not src_superseded_by:
            continue
        mapped = await _binding_target_same_novel(
            db, origin=origin, kind=KIND_INTERACTION, source_id=str(src_superseded_by),
            user_id=user_id, novel_id=novel_id,
        )
        row = await db.get(AgentInteraction, target_id)
        if row is not None:
            row.superseded_by_id = mapped

    # ── 书级记忆 / 决策（已清空水位原样保留，不复活为活跃）─────────────
    for memory in memories:
        source_id = _text(memory.get("id"))
        if not source_id:
            _bump(stats, "book_agent_memory", "failed")
            continue
        existing = await _pre_binding(
            db, origin=origin, kind=KIND_BOOK_AGENT_MEMORY, source_id=source_id, user_id=user_id
        )
        if existing is not None:
            _bump(stats, "book_agent_memory", "skipped")
            continue
        new_id = str(uuid.uuid4())
        try:
            target_source_message = await _mapped_ref(
                KIND_MESSAGE, memory.get("source_message_id")
            )
            target_source_interaction = await _mapped_ref(
                KIND_INTERACTION, memory.get("source_interaction_id")
            )
            kwargs = {
                "id": new_id,
                "novel_id": novel_id,
                "kind": _text(memory.get("kind"), "note"),
                "content": _text(memory.get("content")),
                "created_at": _text(memory.get("created_at")),
                "updated_at": _text(memory.get("updated_at")),
                "source_message_id": target_source_message,
                "source_interaction_id": target_source_interaction,
                "consent_kind": memory.get("consent_kind") or None,
            }
            _opt_dt(kwargs, "cleared_at", memory.get("cleared_at"))
            _opt_dt(kwargs, "disabled_at", memory.get("disabled_at"))
            async with db.begin_nested():
                db.add(BookAgentMemory(**kwargs))
                await db.flush()
                registration = await register_binding(
                    db,
                    backup_origin_id=origin,
                    kind=KIND_BOOK_AGENT_MEMORY,
                    source_id=source_id,
                    target_id=new_id,
                    user_id=user_id,
                    novel_id=novel_id,
                )
                if not (registration.created or registration.completed):
                    raise BackupBindingConflictError("书级记忆身份已被占用")
        except (BackupBindingOwnershipError, BackupBindingConflictError):
            _bump(stats, "book_agent_memory", "skipped")
            continue
        except Exception as exc:  # noqa: BLE001
            _bump(stats, "book_agent_memory", "failed")
            _issue(stats, f"书级记忆 {source_id} 恢复失败：{exc}")
            continue
        _bump(stats, "book_agent_memory", "imported")

    for decision in decisions:
        source_id = _text(decision.get("id"))
        if not source_id:
            _bump(stats, "book_decisions", "failed")
            continue
        existing = await _pre_binding(
            db, origin=origin, kind=KIND_BOOK_DECISION, source_id=source_id, user_id=user_id
        )
        if existing is not None:
            _bump(stats, "book_decisions", "skipped")
            continue
        new_id = str(uuid.uuid4())
        try:
            kwargs = {
                "id": new_id,
                "novel_id": novel_id,
                "decision": _text(decision.get("decision")),
                "reason": _text(decision.get("reason")),
                "created_at": _text(decision.get("created_at")),
            }
            _opt_dt(kwargs, "disabled_at", decision.get("disabled_at"))
            async with db.begin_nested():
                db.add(BookDecision(**kwargs))
                await db.flush()
                registration = await register_binding(
                    db,
                    backup_origin_id=origin,
                    kind=KIND_BOOK_DECISION,
                    source_id=source_id,
                    target_id=new_id,
                    user_id=user_id,
                    novel_id=novel_id,
                )
                if not (registration.created or registration.completed):
                    raise BackupBindingConflictError("书级决策身份已被占用")
        except (BackupBindingOwnershipError, BackupBindingConflictError):
            _bump(stats, "book_decisions", "skipped")
            continue
        except Exception as exc:  # noqa: BLE001
            _bump(stats, "book_decisions", "failed")
            _issue(stats, f"书级决策 {source_id} 恢复失败：{exc}")
            continue
        _bump(stats, "book_decisions", "imported")

    # ── 线程当前会话指针：只对本次新建的空指针线程补（服务原语）────────
    for key, entry in thread_entries.items():
        if thread_state.get(key) != "ok":
            continue
        try:
            await finalize_restored_thread(
                db,
                backup_origin_id=origin,
                user_id=user_id,
                source_novel_id=source_novel_id,
                novel_id=novel_id,
                thread_key=key,
                source_current_session_id=(
                    str(entry.get("current_session_source_id"))
                    if entry.get("current_session_source_id")
                    else None
                ),
            )
        except Exception as exc:  # noqa: BLE001
            _issue(stats, f"线程 {key} 当前会话指针未补：{exc}")
    await db.flush()


# ── 账号级：作家画像（唯一可显式覆盖项）+ 独立账号级交互 ─────────────────


def writer_profile_meaningful(row: WriterProfile | None) -> bool:
    from backup.assistant_export import profile_has_content

    return profile_has_content(row)


async def restore_writer_profile(
    db,
    *,
    backup_origin_id: str,
    user_id: str,
    profile_payload: dict | None,
    stats: dict,
    overwrite: bool = False,
) -> str:
    """恢复账号级作家画像，返回处理结果 action。

    - 备份没有画像 → ``absent``，本机不动；
    - 本机已有画像且未显式覆盖 → ``skipped_local``（只保留本机）；
    - 本机已有画像且 ``overwrite=True`` → ``overwritten``；
    - 本机无画像/空自动行 → ``restored``。
    """
    origin = validate_backup_origin_id(backup_origin_id)
    if not isinstance(profile_payload, dict) or not (
        profile_payload.get("sections_json") is not None
        or profile_payload.get("paused") is not None
        or profile_payload.get("cleared_at") is not None
    ):
        return "absent"

    local = await db.get(WriterProfile, user_id)
    local_meaningful = writer_profile_meaningful(local)
    if local_meaningful and not overwrite:
        _bump(stats, "writer_profile", "skipped")
        return "skipped_local"

    sections = _text(profile_payload.get("sections_json"), "{}")
    paused = bool(profile_payload.get("paused"))
    cleared_at = _dt(profile_payload.get("cleared_at"))
    updated_at = _text(profile_payload.get("updated_at"))
    try:
        async with db.begin_nested():
            if local is None:
                local = WriterProfile(
                    user_id=user_id,
                    sections_json=sections,
                    paused=paused,
                    cleared_at=cleared_at,
                    updated_at=updated_at,
                )
                db.add(local)
            else:
                local.sections_json = sections
                local.paused = paused
                local.cleared_at = cleared_at
                local.updated_at = updated_at
            await db.flush()
            source_profile_id = str(profile_payload.get("user_id") or user_id)
            registration = await register_binding(
                db,
                backup_origin_id=origin,
                kind=KIND_WRITER_PROFILE,
                source_id=source_profile_id,
                target_id=user_id,
                user_id=user_id,
                novel_id=None,
            )
            if not (registration.created or registration.completed):
                # 绑定已存在（可能上次已恢复/覆盖）：本次仍是显式覆盖或补齐，保持幂等。
                pass
    except Exception as exc:  # noqa: BLE001
        _bump(stats, "writer_profile", "failed")
        _issue(stats, f"作家画像恢复失败：{exc}")
        return "failed"
    _bump(stats, "writer_profile", "imported")
    return "overwritten" if local_meaningful else "restored"


def profile_action_message(action: str) -> str:
    return {
        "restored": "作家画像：已恢复。",
        "skipped_local": "作家画像：本机已有画像，已保留本机画像（未覆盖）。",
        "overwritten": "作家画像：已按你的选择用备份画像覆盖。",
        "absent": "此备份不含作家画像，本机画像未改动。",
        "failed": "作家画像恢复失败，本机画像未改动。",
    }.get(action, "此备份不含作家画像，本机画像未改动。")


async def restore_account_interactions(
    db,
    *,
    backup_origin_id: str,
    user_id: str,
    interactions: list,
    stats: dict,
) -> None:
    """恢复配置包里独立账号级（无会话）的终态确认交互。"""
    origin = validate_backup_origin_id(backup_origin_id)
    for interaction in interactions or []:
        if not isinstance(interaction, dict):
            continue
        source_id = _text(interaction.get("id"))
        if not source_id:
            _bump(stats, "interactions", "failed")
            continue
        existing = await _pre_binding(
            db, origin=origin, kind=KIND_INTERACTION, source_id=source_id, user_id=user_id
        )
        if existing is not None:
            _bump(stats, "interactions", "skipped")
            continue
        status = _text(interaction.get("status"))
        if status not in TERMINAL_STATUSES:
            _bump(stats, "interactions", "skipped")
            continue
        new_id = str(uuid.uuid4())
        try:
            kwargs = {
                "id": new_id,
                "user_id": user_id,
                "novel_id": None,
                "session_id": None,
                "kind": _text(interaction.get("kind")),
                "payload_json": _text(interaction.get("payload_json"), "{}"),
                "source_message_id": None,
                "consent_kind": interaction.get("consent_kind"),
                "consent_message_id": None,
                "target_key": interaction.get("target_key"),
                "status": status,
                "decided_by": _rebind_actor(interaction.get("decided_by"), user_id),
                "revision": int(interaction.get("revision") or 1),
            }
            _opt_dt(kwargs, "created_at", interaction.get("created_at"))
            _opt_dt(kwargs, "updated_at", interaction.get("updated_at") or interaction.get("created_at"))
            _opt_dt(kwargs, "decided_at", interaction.get("decided_at"))
            async with db.begin_nested():
                db.add(AgentInteraction(**kwargs))
                await db.flush()
                registration = await register_binding(
                    db,
                    backup_origin_id=origin,
                    kind=KIND_INTERACTION,
                    source_id=source_id,
                    target_id=new_id,
                    user_id=user_id,
                    novel_id=None,
                )
                if not (registration.created or registration.completed):
                    raise BackupBindingConflictError("交互身份已被占用")
        except (BackupBindingOwnershipError, BackupBindingConflictError):
            _bump(stats, "interactions", "skipped")
            continue
        except Exception as exc:  # noqa: BLE001
            _bump(stats, "interactions", "failed")
            _issue(stats, f"账号级交互 {source_id} 恢复失败：{exc}")
            continue
        _bump(stats, "interactions", "imported")
    await db.flush()


# ── 本机助手数据存在性（预览/摘要文案用；只读）─────────────────────────


async def detect_local_assistant_present(db, user_id: str) -> bool:
    """当前账号是否已有任何助手私有数据（只读）。"""
    from sqlalchemy import func

    from models.agent_runtime import AgentApproval as _A
    from models.agent_runtime import AgentArtifact as _Ar
    from models.agent_runtime import AgentCompaction as _C
    from models.agent_runtime import AgentInteraction as _I
    from models.agent_runtime import AgentMessage as _M
    from models.agent_runtime import AgentSession as _S
    from models.agent_runtime import AgentThread as _T

    checks = (
        select(func.count()).select_from(_T).where(_T.user_id == user_id),
        select(func.count()).select_from(_S).where(_S.user_id == user_id),
        select(func.count()).select_from(_I).where(_I.user_id == user_id),
        select(func.count()).select_from(_A).where(_A.user_id == user_id),
    )
    for stmt in checks:
        if int((await db.scalar(stmt)) or 0) > 0:
            return True
    # 消息/产物/压缩/记忆/决策经书或会话归属；用存在性查询防跨账号。
    from models.project import Novel

    novel_ids = select(Novel.id).where(Novel.user_id == user_id)
    session_ids = select(_S.id).where(_S.user_id == user_id)
    for stmt in (
        select(func.count()).select_from(_M).where(_M.session_id.in_(session_ids)),
        select(func.count()).select_from(_Ar).where(_Ar.session_id.in_(session_ids)),
        select(func.count()).select_from(_C).where(_C.session_id.in_(session_ids)),
        select(func.count()).select_from(BookAgentMemory).where(BookAgentMemory.novel_id.in_(novel_ids)),
        select(func.count()).select_from(BookDecision).where(BookDecision.novel_id.in_(novel_ids)),
    ):
        if int((await db.scalar(stmt)) or 0) > 0:
            return True
    profile = await db.get(WriterProfile, user_id)
    return bool(writer_profile_meaningful(profile))


def summarize_counts(stats: dict) -> dict:
    """汇总 categories + 总计（供恢复报告消费）。"""
    totals = {"imported": 0, "skipped": 0, "failed": 0}
    for name in CATEGORY_NAMES:
        entry = stats.get(name) or {}
        for key in totals:
            totals[key] += int(entry.get(key) or 0)
    return {
        "counts": {name: dict(stats.get(name) or {"imported": 0, "skipped": 0, "failed": 0})
                   for name in CATEGORY_NAMES},
        "imported": totals["imported"],
        "skipped": totals["skipped"],
        "failed": totals["failed"],
    }


# ── 恢复报告与固定文案 ────────────────────────────────────────────────

OBS_LOCAL_EMPTY = "此备份不含助手记录，本机助手数据仍为空。"
OBS_LOCAL_PRESENT = "此备份不含助手记录；本机现有助手对话、决策、记忆与画像未改动。"
PREVIEW_PRESENT = "此备份包含助手记录，将补充到本机；不会删除本机现有助手记录。"
RESTORED_PRESENT = "此备份包含助手记录，已补充到本机；未删除本机现有助手记录。"
PREVIEW_PROFILE_OPTION = (
    "本机已有作家画像：默认保留本机画像。只有勾选下面的选项才会用备份画像覆盖。"
)
PREVIEW_PROFILE_LABEL = "用备份画像覆盖本机画像"
PREVIEW_PROFILE_CONFIRM = "将替换本机当前作家画像，替换前的内容不会保留。"


def old_backup_message(local_present: bool) -> str:
    return OBS_LOCAL_PRESENT if local_present else OBS_LOCAL_EMPTY


def preview_assistant_message(
    *,
    assistant_present: bool,
    local_assistant_present: bool,
    backup_profile_present: bool,
    local_profile_present: bool,
) -> str:
    if not assistant_present:
        return old_backup_message(local_assistant_present)
    message = PREVIEW_PRESENT
    if local_profile_present and backup_profile_present:
        message += PREVIEW_PROFILE_OPTION
    return message


def build_assistant_report(
    *,
    assistant_present: bool,
    local_assistant_present: bool,
    stats: dict,
    writer_profile_action: str,
    backup_profile_present: bool,
    config_included: bool = True,
) -> dict:
    summary = summarize_counts(stats)
    messages: list[str] = []
    if assistant_present:
        messages.append(RESTORED_PRESENT)
    else:
        messages.append(old_backup_message(local_assistant_present))

    skipped = summary["skipped"]
    if skipped:
        messages.append(f"已跳过 {skipped} 条本机已有记录。")

    profile_action = writer_profile_action
    if not config_included:
        profile_message = "未恢复配置包，本机画像未改动。"
        profile_action = "not_restored"
    elif not backup_profile_present:
        profile_message = "此备份不含作家画像，本机画像未改动。"
        profile_action = "absent"
    elif profile_action == "absent":
        profile_message = "此备份不含作家画像，本机画像未改动。"
    else:
        profile_message = profile_action_message(profile_action)
    if assistant_present:
        messages.append(profile_message)

    report = {
        "assistant_present": bool(assistant_present),
        "backup_assistant_present": bool(assistant_present),
        "local_assistant_present": bool(local_assistant_present),
        **summary,
        "writer_profile": {
            "action": profile_action,
            "result": profile_action,
            "message": profile_message,
            "backup_present": bool(backup_profile_present),
        },
        "writer_profile_result": profile_action,
        "writer_profile_message": profile_message,
        "writer_profile_present": bool(backup_profile_present),
        "messages": messages,
        "summary": " ".join(messages),
        "issues": list(stats.get("issues") or []),
    }
    return report
