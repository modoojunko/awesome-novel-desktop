"""c-agent-runtime-sqlite 3.6：备份 v10 + 助手数据边界 + 恢复映射。

覆盖：v10 完整包内容/排除活动·队列·事件·迁移记录、单书交付无助手私有数据且
含书级知识副本、旧 v9 包缺段不触碰本机助手（本机有/无两文案）、新用户/同名新书
归属重绑、线程指针语义、审批（含 legacy gate）重绑且不可批准、幂等重复恢复、
部分失败重试、画像默认跳过/显式覆盖、书级记忆/决策/画像恢复。
"""

import asyncio
import io
import json
import uuid
import zipfile
from datetime import datetime
from pathlib import Path

import pytest
import yaml
from sqlalchemy import delete, func, select

from backup.format import FORMAT_VERSION
from backup.importer import persist_package
from db import async_session

T1 = datetime(2026, 2, 1, 10, 0, 0)
T2 = datetime(2026, 2, 1, 11, 0, 0)
T3 = datetime(2026, 2, 1, 12, 0, 0)
T4 = datetime(2026, 2, 1, 13, 0, 0)


def _remap_str(value: str, old: str, new: str) -> str:
    return value.replace(old, new) if isinstance(value, str) else value


async def _new_user(prefix: str = "v10u") -> str:
    from models.user import User

    uid = f"{prefix}-{uuid.uuid4().hex[:8]}"
    async with async_session() as db:
        db.add(User(
            id=uid, email=f"{uid}@test.local", password_hash="x",
            display_name="v10 backup user", api_key="", api_base_url="", api_model="",
        ))
        await db.commit()
    return uid


async def _new_book(user_id: str, name: str, root: str) -> str:
    from models.project import Novel

    slug = f"v10-{uuid.uuid4().hex[:8]}"
    async with async_session() as db:
        novel = Novel(
            user_id=user_id, name=name, slug=slug, root_path=str(Path(root) / slug),
            source="manual", current_phase="write",
        )
        db.add(novel)
        await db.commit()
        return novel.id


async def _seed_assistant(uid: str, novel_id: str, tag: str) -> dict:
    """一本书喂满 v10 助手段 + 各种必须排除的运行态/事件态数据。"""
    from models.agent_runtime import (
        AgentAccountState,
        AgentApproval,
        AgentArtifact,
        AgentAttempt,
        AgentBackupBinding,
        AgentBookGrant,
        AgentCommand,
        AgentCompaction,
        AgentContextSource,
        AgentEvent,
        AgentInbox,
        AgentInteraction,
        AgentMaintenanceFence,
        AgentMessage,
        AgentMigrationPending,
        AgentMigrationRecord,
        AgentRequest,
        AgentRun,
        AgentScopeEvent,
        AgentSession,
        AgentThread,
        AgentWriteEffect,
    )
    from models.assistant import (
        BookAgentMemory,
        BookDecision,
        WriterProfile,
        WriterProfileEvent,
    )

    ids = {
        "thread": "tab",
        "session_current": str(uuid.uuid4()),
        "session_archived": str(uuid.uuid4()),
        "session_cleared": str(uuid.uuid4()),
        "msg_user": str(uuid.uuid4()),
        "msg_assistant": str(uuid.uuid4()),
        "msg_archived": str(uuid.uuid4()),
        "msg_cleared": str(uuid.uuid4()),
        "msg_streaming": str(uuid.uuid4()),
        "artifact_adopted": str(uuid.uuid4()),
        "artifact_plan": str(uuid.uuid4()),
        "compaction": str(uuid.uuid4()),
        "approval_runtime": str(uuid.uuid4()),
        "approval_legacy": str(uuid.uuid4()),
        "approval_pending": str(uuid.uuid4()),
        "interaction_approved": str(uuid.uuid4()),
        "interaction_denied_account": str(uuid.uuid4()),
        "interaction_withdrawn": str(uuid.uuid4()),
        "interaction_pending": str(uuid.uuid4()),
        "interaction_standalone": str(uuid.uuid4()),
        "memory_active": str(uuid.uuid4()),
        "memory_cleared": str(uuid.uuid4()),
        "decision_a": str(uuid.uuid4()),
        "decision_b": str(uuid.uuid4()),
        "run": str(uuid.uuid4()),
        "inbox": str(uuid.uuid4()),
        "attempt": str(uuid.uuid4()),
        "request": str(uuid.uuid4()),
        "context_source": str(uuid.uuid4()),
        "command": str(uuid.uuid4()),
        "write_effect": str(uuid.uuid4()),
        "migration_pending": str(uuid.uuid4()),
        "migration_record": str(uuid.uuid4()),
        "event_marker": f"EVENT_SECRET_{tag}",
        "scope_marker": f"SCOPE_SECRET_{tag}",
        "inbox_marker": f"PROSE_SECRET_{tag}",
        "pending_marker": f"PENDING_SECRET_{tag}",
        "migration_marker": f"MIGRATION_SECRET_{tag}",
        "profile_event_marker": f"PROFILE_EVENT_SECRET_{tag}",
    }

    async with async_session() as db:
        db.add(AgentThread(
            user_id=uid, novel_id=novel_id, thread_key="tab",
            current_session_id=ids["session_current"],
            model_override="model-override-1", thinking_override="high",
            queue_state="paused", queue_reason="manual",
        ))
        db.add_all([
            AgentSession(
                id=ids["session_current"], user_id=uid, novel_id=novel_id,
                thread_key="tab", page_cursor="chapter:1", created_at=T1,
                archived_at=None,
            ),
            AgentSession(
                id=ids["session_archived"], user_id=uid, novel_id=novel_id,
                thread_key="tab", page_cursor="", created_at=T2, archived_at=T3,
            ),
            AgentSession(
                id=ids["session_cleared"], user_id=uid, novel_id=novel_id,
                thread_key="tab", created_at=T2, archived_at=T3, cleared_at=T4,
            ),
        ])
        db.add_all([
            AgentMessage(
                id=ids["msg_user"], session_id=ids["session_current"], seq=1,
                role="user", kind="text", content=f"助手对话用户消息_{tag}",
                payload_json='{"note":"payload"}', status="done", created_at=T1,
            ),
            AgentMessage(
                id=ids["msg_assistant"], session_id=ids["session_current"], seq=2,
                role="assistant", kind="text", content=f"助手对话回复_{tag}",
                payload_json='{"card":"none"}', status="done", created_at=T1,
                run_id=ids["run"], attempt_id=ids["attempt"],
            ),
            AgentMessage(
                id=ids["msg_archived"], session_id=ids["session_archived"], seq=1,
                role="user", kind="text", content=f"归档会话消息_{tag}",
                payload_json="{}", status="error", created_at=T2,
            ),
            AgentMessage(
                id=ids["msg_cleared"], session_id=ids["session_cleared"], seq=1,
                role="user", kind="text", content=f"CLEARED_SESSION_SECRET_{tag}",
                payload_json="{}", status="done", created_at=T2,
            ),
            AgentMessage(
                id=ids["msg_streaming"], session_id=ids["session_current"], seq=3,
                role="assistant", kind="text", content=f"STREAMING_SECRET_{tag}",
                payload_json="{}", status="streaming", created_at=T1,
                run_id=ids["run"],
            ),
        ])
        db.add_all([
            AgentArtifact(
                id=ids["artifact_adopted"], session_id=ids["session_current"],
                run_id=ids["run"], message_id=ids["msg_assistant"], kind="chapter_draft",
                payload_json=json.dumps({"content": f"已采纳卡片_{tag}"}, ensure_ascii=False),
                target_key="vol-1-ch-1", target_version="3", status="adopted",
                adopted_at=T3, created_at=T1, origin="runtime",
            ),
            AgentArtifact(
                id=ids["artifact_plan"], session_id=ids["session_current"],
                run_id=ids["run"], message_id=ids["msg_assistant"], kind="plan_snapshot",
                payload_json=json.dumps({"plan": {"id": "p1", "items": [
                    {"id": "1", "title": f"只读计划_{tag}", "status": "pending"}]}},
                    ensure_ascii=False),
                status="read_only", adopted_at=None, created_at=T2, origin="runtime",
            ),
        ])
        db.add(AgentCompaction(
            id=ids["compaction"], session_id=ids["session_current"],
            covered_through_seq=2, summary_text=f"历史压缩摘要_{tag}",
            working_state='{"state":"snapshot"}', model="m-compact", created_at=T2,
        ))
        db.add_all([
            AgentApproval(
                id=ids["approval_runtime"], user_id=uid, novel_id=novel_id,
                thread_key="tab", session_id=ids["session_current"],
                message_id=ids["msg_assistant"], run_id=ids["run"],
                tool_call_id="call-1", tool_name="update_chapter",
                args_hash="ah1", args_json='{"chapter":"1"}',
                preview_json='{"preview":"runtime receipt"}', preview_hash="ph1",
                human_only=True, status="approved", expires_at=T4,
                created_at=T1, decided_at=T2, decided_by=uid,
                target_versions_json='{"vol-1-ch-1":3}',
                tool_policy_hash="tph1", binding_hash="bh1",
                origin="runtime", legacy_status=None,
            ),
            AgentApproval(
                id=ids["approval_legacy"], user_id=uid, novel_id=novel_id,
                thread_key="tab", session_id=ids["session_archived"],
                message_id=ids["msg_archived"], run_id=None,
                tool_call_id="gate-old", tool_name="legacy_tool",
                args_hash="ah2", args_json='{"old":true}',
                preview_json='{"preview":"legacy gate receipt"}', preview_hash="ph2",
                human_only=False, status="approved", created_at=T2,
                decided_at=T3, decided_by="system", target_versions_json=None,
                tool_policy_hash=None, binding_hash=None,
                origin="legacy_import", legacy_status="pending",
            ),
            AgentApproval(
                id=ids["approval_pending"], user_id=uid, novel_id=novel_id,
                thread_key="tab", session_id=ids["session_current"],
                message_id=ids["msg_assistant"], run_id=ids["run"],
                tool_name="pending_tool", status="pending",
                preview_json=json.dumps({"secret": ids["pending_marker"]}),
                args_json="{}", created_at=T1, origin="runtime",
            ),
        ])
        db.add_all([
            AgentInteraction(
                id=ids["interaction_approved"], user_id=uid, novel_id=novel_id,
                session_id=ids["session_current"], kind="writing_rule_confirm",
                payload_json=json.dumps({"proposal": f"规矩提案_{tag}", "final": "定稿"},
                                        ensure_ascii=False),
                source_message_id=ids["msg_assistant"],
                source_run_id=ids["run"], consent_kind="author",
                consent_message_id=ids["msg_assistant"], target_key="writing_rule:1",
                status="approved", created_at=T1, updated_at=T2,
                decided_at=T2, decided_by=uid, revision=2,
            ),
            AgentInteraction(
                id=ids["interaction_denied_account"], user_id=uid, novel_id=None,
                session_id=ids["session_current"], kind="profile_proposal",
                payload_json=json.dumps({"proposal": f"账号级画像提案_{tag}"},
                                        ensure_ascii=False),
                source_message_id=ids["msg_user"], status="denied",
                created_at=T2, updated_at=T2, decided_at=T3, decided_by=uid,
                revision=1,
            ),
            AgentInteraction(
                id=ids["interaction_withdrawn"], user_id=uid, novel_id=novel_id,
                session_id=ids["session_archived"], kind="writing_rule_confirm",
                payload_json=json.dumps({"proposal": f"已撤下提案_{tag}"},
                                        ensure_ascii=False),
                status="withdrawn", created_at=T2, updated_at=T3, decided_at=T3,
                decided_by=uid, revision=1,
            ),
            AgentInteraction(
                id=ids["interaction_pending"], user_id=uid, novel_id=novel_id,
                session_id=ids["session_current"], kind="writing_rule_confirm",
                payload_json=json.dumps({"secret": ids["pending_marker"]}),
                status="pending", created_at=T1, updated_at=T1, revision=1,
            ),
            AgentInteraction(
                id=ids["interaction_standalone"], user_id=uid, novel_id=None,
                session_id=None, kind="profile_proposal",
                payload_json=json.dumps({"proposal": f"独立账号级提案_{tag}"},
                                        ensure_ascii=False),
                status="expired", created_at=T2, updated_at=T2, decided_at=T3,
                decided_by="system", revision=1,
            ),
        ])
        db.add_all([
            BookAgentMemory(
                id=ids["memory_active"], novel_id=novel_id, kind="writing_rule",
                content=f"书级写作规矩_{tag}", created_at=str(T1), updated_at=str(T2),
            ),
            BookAgentMemory(
                id=ids["memory_cleared"], novel_id=novel_id, kind="note",
                content=f"已清空笔记_{tag}", cleared_at=T3,
                created_at=str(T1), updated_at=str(T3),
            ),
            BookDecision(
                id=ids["decision_a"], novel_id=novel_id,
                decision=f"决定一_{tag}", reason="理由一", created_at=str(T1),
            ),
            BookDecision(
                id=ids["decision_b"], novel_id=novel_id,
                decision=f"决定二_{tag}", reason="", created_at=str(T2),
            ),
        ])

        # ── 运行态/事件/迁移/账号状态：全部必须排除 ──────────────────────
        db.add(AgentRun(
            id=ids["run"], user_id=uid, novel_id=novel_id, thread_key="tab",
            session_id=ids["session_current"], inbox_id=ids["inbox"],
            status="running", policy_snapshot_json="{}", model_snapshot_json="{}",
        ))
        db.add(AgentInbox(
            id=ids["inbox"], user_id=uid, novel_id=novel_id, thread_key="tab",
            session_id=ids["session_current"], request_id=f"req-{tag}",
            payload_json=json.dumps({"prose_text": ids["inbox_marker"],
                                     "tool_hint": "x"}, ensure_ascii=False),
            status="queued", position=1, run_id=ids["run"],
        ))
        db.add(AgentAttempt(
            id=ids["attempt"], session_id=ids["session_current"], run_id=ids["run"],
            message_id=ids["msg_assistant"], status="streaming",
            content=ids["event_marker"],
        ))
        db.add(AgentEvent(
            session_id=ids["session_current"], session_seq=1, run_id=ids["run"],
            type="run.started", payload_json=json.dumps({"secret": ids["event_marker"]}),
        ))
        db.add(AgentScopeEvent(
            scope_type="book", scope_id=novel_id, scope_seq=1, type="thread.queue",
            payload_json=json.dumps({"secret": ids["scope_marker"]}),
        ))
        db.add(AgentRequest(
            id=ids["request"], session_id=ids["session_current"], run_id=ids["run"],
            attempt_id=ids["attempt"], provider="p", model="m",
            thinking_json="{}", usage_json="{}",
        ))
        db.add(AgentContextSource(
            id=ids["context_source"], request_id=ids["request"],
            session_id=ids["session_current"], source="story",
            content_ref_json='{"secret":"ctx"}', rendered_text_encrypted=b"enc",
            rendered_text_bytes=3,
        ))
        db.add(AgentCommand(
            id=ids["command"], command_id=f"cmd-{tag}", user_id=uid,
            novel_id=novel_id, thread_key="tab", session_id=ids["session_current"],
            type="submit_input", payload_json='{"secret":"cmd"}',
            result_json='{"ok":true}',
        ))
        db.add(AgentWriteEffect(
            id=ids["write_effect"], run_id=ids["run"], entity_type="chapter",
            entity_id="c1", field_path="prose", before_json='{"b":1}',
            after_json='{"a":2}', undoable=True,
            receipt_message_id=ids["msg_assistant"],
        ))
        db.add(AgentBookGrant(user_id=uid, novel_id=novel_id, tier="allow_book"))
        db.add(AgentMaintenanceFence(
            scope_type="book", scope_id=novel_id, kind="backup",
            generation=1, status="active", owner="test",
        ))
        db.add(AgentMigrationPending(
            id=ids["migration_pending"], user_id=uid, novel_id=novel_id,
            source_type="jsonl", source_path=ids["migration_marker"],
            state="pending", reason="test",
        ))
        db.add(AgentMigrationRecord(
            id=ids["migration_record"], user_id=uid, attempt_seq=1,
            status="succeeded", finished_at=T2, error_message=ids["migration_marker"],
            source_retained=False,
        ))
        db.add(AgentBackupBinding(
            backup_origin_id=f"other-origin-{tag}", user_id=uid, novel_id=novel_id,
            kind="message", source_id=f"other-source-{tag}", target_id=ids["msg_user"],
        ))
        db.add(AgentAccountState(
            user_id=uid, deleted=True, deleted_at=T4, cleanup_status="done",
            signal_version=1,
        ))
        profile = await db.get(WriterProfile, uid)
        if profile is None:
            db.add(WriterProfile(
                user_id=uid, sections_json=json.dumps({
                    "style": f"备份画像风格_{tag}", "naming": ["短句"],
                }, ensure_ascii=False),
                paused=True, cleared_at=T2, updated_at=str(T4),
            ))
        db.add(WriterProfileEvent(
            id=str(uuid.uuid4()), user_id=uid, novel_id=novel_id, kind="summary",
            payload_json=json.dumps({"secret": ids["profile_event_marker"]}),
            created_at=str(T1),
        ))
        await db.commit()

    ids.update({"user_id": uid, "novel_id": novel_id, "tag": tag})
    return ids


async def _export_full(uid: str, tmp_path: Path, name: str = "out") -> dict:
    import job_runner
    from backup.export import export_backup_to_dir

    out = tmp_path / name
    out.mkdir(parents=True, exist_ok=True)
    old_job = job_runner._job
    job_runner._job = {"state": "running"}
    try:
        await export_backup_to_dir(str(out), uid, True)
    finally:
        job_runner._job = old_job
    files = sorted(p for p in out.iterdir() if p.suffix == ".zip")
    assert len(files) == 2, [p.name for p in files]
    assets = next(p for p in files if "配置" not in p.name)
    config = next(p for p in files if "配置" in p.name)
    return {"assets": assets, "config": config, "dir": out}


def _read_zip(path: Path) -> dict[str, bytes]:
    with zipfile.ZipFile(path) as zf:
        return {name: zf.read(name) for name in zf.namelist()}


def _read_section(path: Path, slug: str) -> dict:
    files = _read_zip(path)
    return yaml.safe_load(files[f"projects/{slug}/agent/assistant.yaml"])


async def _assistant_counts(user_id: str) -> dict:
    from models.agent_runtime import (
        AgentApproval,
        AgentArtifact,
        AgentCompaction,
        AgentInteraction,
        AgentMessage,
        AgentSession,
        AgentThread,
    )
    from models.assistant import BookAgentMemory, BookDecision, WriterProfile
    from models.project import Novel

    out = {}
    async with async_session() as db:
        session_ids = list((await db.scalars(
            select(AgentSession.id).where(AgentSession.user_id == user_id)
        )).all())
        novel_ids = list((await db.scalars(
            select(Novel.id).where(Novel.user_id == user_id)
        )).all())
        for name, model in (
            ("threads", AgentThread), ("sessions", AgentSession),
            ("approvals", AgentApproval), ("interactions", AgentInteraction),
        ):
            out[name] = int((await db.scalar(
                select(func.count()).select_from(model).where(model.user_id == user_id)
            )) or 0)
        for name, model in (
            ("messages", AgentMessage), ("artifacts", AgentArtifact),
            ("compactions", AgentCompaction),
        ):
            out[name] = int((await db.scalar(
                select(func.count()).select_from(model).where(
                    model.session_id.in_(session_ids))
            )) or 0)
        out["memories"] = int((await db.scalar(
            select(func.count()).select_from(BookAgentMemory).where(
                BookAgentMemory.novel_id.in_(novel_ids))
        )) or 0)
        out["decisions"] = int((await db.scalar(
            select(func.count()).select_from(BookDecision).where(
                BookDecision.novel_id.in_(novel_ids))
        )) or 0)
        out["profile"] = await db.get(WriterProfile, user_id) is not None
    return out


async def _seed_book_kb_copy(uid: str, novel_id: str, tag: str) -> str:
    from models.kb import KbBookEntry

    entry_id = str(uuid.uuid4())
    async with async_session() as db:
        db.add(KbBookEntry(
            id=entry_id, novel_id=novel_id, user_id=uid, genre="都市",
            concept="文风", concept_id="都市:文风", title="书级知识副本",
            payload_json=json.dumps({"note": f"书级知识副本_{tag}"}, ensure_ascii=False),
            instruction="", example="", negative_example="", when_json="{}",
            evidence="", evidence_json="{}", status="active", rev=2, version=2,
            origin="book_copy", src_kind="book_copy", src_ref=novel_id,
            src_key=f"src-{tag}", src_novel_name="源书",
            local_modified=True, source_state="available", source_version=2,
            source_baseline_json='{"old":true}',
        ))
        await db.commit()
    return entry_id


@pytest.fixture(autouse=True)
def _cleanup_v10_book_copies():
    """The shared test DB must not keep restored book KB copies between files."""
    yield

    async def _clean():
        from models.kb import KbBookEntry

        async with async_session() as db:
            await db.execute(
                delete(KbBookEntry).where(KbBookEntry.user_id.like("v10%"))
            )
            await db.commit()

    asyncio.run(_clean())


def test_full_backup_v10_contains_assistant_and_excludes_runtime(tmp_path):
    async def run():
        uid = await _new_user("v10a")
        novel_id = await _new_book(uid, f"助手备份书-{uid}", str(tmp_path / "root"))
        tag = uid[-8:]
        ids = await _seed_assistant(uid, novel_id, tag)
        kb_id = await _seed_book_kb_copy(uid, novel_id, tag)
        out = await _export_full(uid, tmp_path, "full")
        return uid, novel_id, ids, kb_id, out

    uid, novel_id, ids, kb_id, out = asyncio.run(run())
    with zipfile.ZipFile(out["assets"]) as _zf:
        assert len(_zf.namelist()) == len(set(_zf.namelist()))
    files = _read_zip(out["assets"])
    manifest = yaml.safe_load(files["backup.yaml"])
    assert manifest["format_version"] == FORMAT_VERSION == 10
    assert manifest["backup_origin_id"].startswith("bkp_")
    from assistant.agent_backup_binding_service import validate_backup_origin_id

    assert validate_backup_origin_id(manifest["backup_origin_id"]) == manifest["backup_origin_id"]
    assert manifest["has_assistant_records"] is True
    assert manifest["books"][0]["assistant_present"] is True

    slug = next(n for n in files if n.endswith("/project.yaml")).split("/")[1]
    section = yaml.safe_load(files[f"projects/{slug}/agent/assistant.yaml"])
    assert section["present"] is True
    assert [t["thread_key"] for t in section["agent_threads"]] == ["tab"]
    assert section["agent_threads"][0]["current_session_source_id"] == ids["session_current"]
    assert section["agent_threads"][0]["model_override"] == "model-override-1"
    assert section["agent_threads"][0]["thinking_override"] == "high"

    session_ids = {s["id"] for s in section["agent_sessions"]}
    assert session_ids == {ids["session_current"], ids["session_archived"]}
    assert ids["session_cleared"] not in session_ids

    message_ids = {m["id"] for m in section["agent_messages"]}
    assert message_ids == {ids["msg_user"], ids["msg_assistant"], ids["msg_archived"]}
    assert ids["msg_streaming"] not in message_ids
    assert ids["msg_cleared"] not in message_ids
    for message in section["agent_messages"]:
        assert "run_id" not in message and "attempt_id" not in message
    assert {m["status"] for m in section["agent_messages"]} == {"done", "error"}

    artifacts = {a["id"]: a for a in section["agent_artifacts"]}
    assert set(artifacts) == {ids["artifact_adopted"], ids["artifact_plan"]}
    assert artifacts[ids["artifact_adopted"]]["status"] == "adopted"
    assert artifacts[ids["artifact_adopted"]]["adopted_at"]
    assert artifacts[ids["artifact_adopted"]]["target_version"] == "3"
    assert artifacts[ids["artifact_plan"]]["kind"] == "plan_snapshot"
    assert artifacts[ids["artifact_plan"]]["status"] == "read_only"
    assert artifacts[ids["artifact_plan"]]["adopted_at"] is None
    assert "plan" in json.loads(artifacts[ids["artifact_plan"]]["payload_json"])

    assert [c["id"] for c in section["agent_compactions"]] == [ids["compaction"]]
    assert section["agent_compactions"][0]["covered_through_seq"] == 2

    approvals = {a["id"]: a for a in section["agent_approvals"]}
    assert set(approvals) == {ids["approval_runtime"], ids["approval_legacy"]}
    assert ids["approval_pending"] not in approvals
    runtime = approvals[ids["approval_runtime"]]
    assert runtime["origin"] == "runtime" and runtime["status"] == "approved"
    assert runtime["target_versions_json"] == '{"vol-1-ch-1":3}'
    assert runtime["tool_policy_hash"] == "tph1" and runtime["binding_hash"] == "bh1"
    assert runtime["user_id"] == uid and runtime["novel_id"] == novel_id
    assert runtime["session_id"] == ids["session_current"]
    assert runtime["message_id"] == ids["msg_assistant"]
    assert runtime["thread_key"] == "tab" and runtime["run_id"] == ids["run"]
    legacy = approvals[ids["approval_legacy"]]
    assert legacy["origin"] == "legacy_import"
    assert legacy["legacy_status"] == "pending"
    assert legacy["status"] == "approved"
    assert legacy["run_id"] is None
    assert legacy["user_id"] == uid and legacy["novel_id"] == novel_id
    assert legacy["session_id"] == ids["session_archived"]
    assert legacy["message_id"] == ids["msg_archived"]

    interactions = {i["id"]: i for i in section["agent_interactions"]}
    assert set(interactions) == {
        ids["interaction_approved"], ids["interaction_withdrawn"],
        ids["interaction_denied_account"],
    }
    assert ids["interaction_pending"] not in interactions
    assert ids["interaction_standalone"] not in interactions
    for row in interactions.values():
        assert "source_run_id" not in row
    assert interactions[ids["interaction_approved"]]["status"] == "approved"
    assert interactions[ids["interaction_approved"]]["revision"] == 2
    assert interactions[ids["interaction_denied_account"]]["novel_id"] is None
    assert interactions[ids["interaction_withdrawn"]]["status"] == "withdrawn"

    memories = {m["id"]: m for m in section["book_agent_memory"]}
    assert set(memories) == {ids["memory_active"], ids["memory_cleared"]}
    assert memories[ids["memory_active"]]["kind"] == "writing_rule"
    assert memories[ids["memory_cleared"]]["cleared_at"]
    assert {d["id"] for d in section["book_decisions"]} == {
        ids["decision_a"], ids["decision_b"],
    }

    # 单书交付：不含任何助手私有数据，但有作品与书级知识副本。
    from backup.export import dump_book_into
    from models.project import Novel

    async def single():
        async with async_session() as db:
            novel = await db.get(Novel, novel_id)
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
                await dump_book_into(zf, db, novel)
            return buf.getvalue()

    single_files = _read_zip_bytes(asyncio.run(single()))
    names = set(single_files)
    assert not any(name.startswith("agent/") for name in names)
    assert "kb/kb-book.yaml" in names
    kb_doc = yaml.safe_load(single_files["kb/kb-book.yaml"])
    assert any(e["id"] == kb_id for e in kb_doc["book_entries"])
    assert f"书级知识副本_{uid[-8:]}" in single_files["kb/kb-book.yaml"].decode()
    for name, data in single_files.items():
        if name.endswith((".yaml", ".md", ".json")):
            text = data.decode("utf-8", "ignore")
            for marker in (
                f"助手对话用户消息_{uid[-8:]}", f"助手对话回复_{uid[-8:]}",
                f"书级写作规矩_{uid[-8:]}", f"决定一_{uid[-8:]}",
                f"备份画像风格_{uid[-8:]}",
            ):
                assert marker not in text, (name, marker)

    # config 包：作家画像 + 独立账号级终态交互；画像事件不随包。
    cfg_files = _read_zip(out["config"])
    cfg = yaml.safe_load(cfg_files["config.yaml"])
    assert cfg["format_version"] == 10
    assert cfg["backup_origin_id"] == manifest["backup_origin_id"]
    assistant = cfg["assistant"]
    profile = assistant["writer_profile"]
    assert profile["paused"] is True and profile["cleared_at"]
    assert f"备份画像风格_{uid[-8:]}" in profile["sections_json"]
    assert [i["id"] for i in assistant["interactions"]] == [ids["interaction_standalone"]]
    assert "writer_profile_events" not in cfg

    # 全包不得出现任何被排除的运行态/事件/队列/迁移/账号状态内容。
    all_bytes = b"".join(files.values()) + b"".join(cfg_files.values())
    for marker in (
        ids["inbox_marker"], ids["event_marker"], ids["scope_marker"],
        ids["pending_marker"], ids["migration_marker"],
        ids["profile_event_marker"], "STREAMING_SECRET", "CLEARED_SESSION_SECRET",
        "prose_text",
    ):
        assert marker.encode() not in all_bytes, marker
    for forbidden_name in (
        "agent_runs", "agent_events", "agent_scope_events", "agent_attempts",
        "agent_requests", "agent_context_sources", "agent_commands",
        "agent_write_effects", "agent_migration_records", "agent_inbox",
        "agent_account_states", "agent_maintenance_fences",
    ):
        assert not any(forbidden_name in n for n in files), forbidden_name


def _read_zip_bytes(data: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        return {name: zf.read(name) for name in zf.namelist()}


def test_restore_v10_into_new_account_rebinds_maps_and_is_idempotent(tmp_path):
    async def seed_and_export():
        uid = await _new_user("v10b")
        novel_id = await _new_book(uid, f"跨账号助手书-{uid}", str(tmp_path / "root"))
        tag = uid[-8:]
        ids = await _seed_assistant(uid, novel_id, tag)
        await _seed_book_kb_copy(uid, novel_id, tag)
        out = await _export_full(uid, tmp_path, "src")
        target_user = await _new_user("v10t")
        return uid, novel_id, ids, out, target_user

    source_user, source_novel, ids, out, target_user = asyncio.run(seed_and_export())
    paths = [str(out["assets"]), str(out["config"])]
    tag = source_user[-8:]

    async def restore():
        async with async_session() as db:
            summary = await persist_package(db, target_user, paths)
        return summary

    summary = asyncio.run(restore())
    assert summary["assistant_present"] is True
    assert summary["local_assistant_present"] is False
    assert summary["writer_profile_result"] == "restored"
    counts = summary["assistant"]["counts"]
    assert counts["threads"]["imported"] == 1
    assert counts["sessions"]["imported"] == 2
    assert counts["messages"]["imported"] == 3
    assert counts["artifacts"]["imported"] == 2
    assert counts["compactions"]["imported"] == 1
    assert counts["approvals"]["imported"] == 2
    assert counts["interactions"]["imported"] == 4
    assert counts["book_agent_memory"]["imported"] == 2
    assert counts["book_decisions"]["imported"] == 2
    assert counts["writer_profile"]["imported"] == 1
    assert summary["assistant"]["failed"] == 0
    assert summary["assistant"]["skipped"] == 0, summary["assistant"]
    assert summary["results"][0]["status"] == "ok"
    new_novel = summary["results"][0]["novel_id"]
    assert new_novel != source_novel

    async def inspect():
        from assistant.agent_approval_service import (
            LegacyApprovalReadOnlyError,
            approve_approval,
        )
        from models.agent_runtime import (
            AgentApproval,
            AgentArtifact,
            AgentCompaction,
            AgentInteraction,
            AgentMessage,
            AgentRun,
            AgentSession,
            AgentThread,
        )
        from models.assistant import (
            BookAgentMemory,
            BookDecision,
            WriterProfile,
        )
        from models.project import Novel

        result = {}
        async with async_session() as db:
            novel = await db.get(Novel, new_novel)
            result["novel_user"] = novel.user_id
            result["novel_name"] = novel.name
            thread = (
                await db.scalars(
                    select(AgentThread).where(
                        AgentThread.user_id == target_user,
                        AgentThread.novel_id == new_novel,
                    )
                )
            ).first()
            result["thread"] = thread
            sessions = list((await db.scalars(
                select(AgentSession).where(
                    AgentSession.user_id == target_user,
                    AgentSession.novel_id == new_novel,
                )
            )).all())
            result["sessions"] = sessions
            result["messages"] = list((await db.scalars(
                select(AgentMessage).where(
                    AgentMessage.session_id.in_([s.id for s in sessions])
                )
            )).all())
            result["artifacts"] = list((await db.scalars(
                select(AgentArtifact).where(
                    AgentArtifact.session_id.in_([s.id for s in sessions])
                )
            )).all())
            result["compactions"] = list((await db.scalars(
                select(AgentCompaction).where(
                    AgentCompaction.session_id.in_([s.id for s in sessions])
                )
            )).all())
            result["approvals"] = list((await db.scalars(
                select(AgentApproval).where(AgentApproval.user_id == target_user)
            )).all())
            result["interactions"] = list((await db.scalars(
                select(AgentInteraction).where(AgentInteraction.user_id == target_user)
            )).all())
            result["memories"] = list((await db.scalars(
                select(BookAgentMemory).where(BookAgentMemory.novel_id == new_novel)
            )).all())
            result["decisions"] = list((await db.scalars(
                select(BookDecision).where(BookDecision.novel_id == new_novel)
            )).all())
            result["profile"] = await db.get(WriterProfile, target_user)
            result["runs"] = int((await db.scalar(
                select(func.count()).select_from(AgentRun).where(
                    AgentRun.user_id == target_user)
            )) or 0)
            legacy = next(a for a in result["approvals"] if a.origin == "legacy_import")
            try:
                await approve_approval(db, legacy.id, user_id=target_user)
                result["legacy_approve"] = "no_error"
            except LegacyApprovalReadOnlyError:
                result["legacy_approve"] = "read_only"
            return result

    got = asyncio.run(inspect())
    assert got["novel_user"] == target_user
    assert got["novel_name"] == f"跨账号助手书-{source_user}"
    thread = got["thread"]
    assert thread is not None and thread.thread_key == "tab"
    assert thread.model_override == "model-override-1"
    assert thread.thinking_override == "high"
    assert thread.queue_state == "queued"       # 新线程默认 queued，不恢复队列项
    assert thread.queue_reason is None

    sessions = got["sessions"]
    assert len(sessions) == 2
    assert all(s.id not in {ids["session_current"], ids["session_archived"]} for s in sessions)
    assert thread.current_session_id in {s.id for s in sessions}
    current = next(s for s in sessions if s.id == thread.current_session_id)
    assert current.page_cursor == "chapter:1"
    assert current.archived_at is None
    archived = next(s for s in sessions if s.id != thread.current_session_id)
    assert archived.archived_at is not None
    assert {s.created_at for s in sessions} == {T1, T2}

    messages = got["messages"]
    assert len(messages) == 3
    assert {m.status for m in messages} == {"done", "error"}
    assert {m.content for m in messages} == {
        f"助手对话用户消息_{tag}", f"助手对话回复_{tag}", f"归档会话消息_{tag}",
    }
    assert all(m.id not in {ids["msg_user"], ids["msg_assistant"], ids["msg_archived"]}
               for m in messages)
    assistant_msg = next(m for m in messages if m.content == f"助手对话回复_{tag}")
    assert assistant_msg.session_id == current.id
    assert assistant_msg.run_id is None and assistant_msg.attempt_id is None

    artifacts = got["artifacts"]
    assert len(artifacts) == 2
    adopted = next(a for a in artifacts if a.target_key == "vol-1-ch-1")
    assert adopted.status == "adopted" and adopted.adopted_at is not None
    assert adopted.target_version == "3"
    assert adopted.session_id == current.id
    assert adopted.message_id == assistant_msg.id
    assert adopted.run_id is None
    plan = next(a for a in artifacts if a.kind == "plan_snapshot")
    assert plan.status == "read_only" and plan.adopted_at is None
    assert f"只读计划_{tag}" in plan.payload_json

    assert len(got["compactions"]) == 1
    comp = got["compactions"][0]
    assert comp.session_id == current.id
    assert comp.summary_text == f"历史压缩摘要_{tag}"
    assert comp.covered_through_seq == 2

    approvals = got["approvals"]
    assert len(approvals) == 2
    runtime = next(a for a in approvals if a.origin == "runtime")
    assert runtime.user_id == target_user and runtime.novel_id == new_novel
    assert runtime.thread_key == "tab"
    assert runtime.session_id == current.id
    assert runtime.message_id == assistant_msg.id
    assert runtime.status == "approved" and runtime.decided_by == target_user
    assert runtime.target_versions_json == '{"vol-1-ch-1":3}'
    assert runtime.tool_policy_hash == "tph1" and runtime.binding_hash == "bh1"
    # runtime 审批终态行保留历史 run 引用（run 行不恢复 → 不可执行），DB 约束要求非空。
    assert runtime.run_id == ids["run"] and got["runs"] == 0
    legacy = next(a for a in approvals if a.origin == "legacy_import")
    assert legacy.user_id == target_user and legacy.novel_id == new_novel
    assert legacy.session_id != ids["session_archived"]
    assert legacy.session_id == archived.id
    legacy_msg = next(m for m in messages if m.id == legacy.message_id)
    assert legacy_msg.content == f"归档会话消息_{tag}"
    assert legacy.session_id == legacy_msg.session_id
    assert legacy.run_id is None
    assert legacy.legacy_status == "pending"
    assert legacy.status == "approved"      # 终态只读，不回到 pending
    assert legacy.thread_key == "tab"
    assert got["legacy_approve"] == "read_only"

    interactions = got["interactions"]
    assert len(interactions) == 4
    assert {i.status for i in interactions} == {
        "approved", "withdrawn", "denied", "expired",
    }
    approved = next(i for i in interactions if i.status == "approved")
    assert approved.novel_id == new_novel and approved.user_id == target_user
    assert approved.session_id == current.id
    assert approved.source_message_id == assistant_msg.id
    assert approved.consent_message_id == assistant_msg.id
    assert approved.decided_by == target_user and approved.revision == 2
    assert approved.source_run_id is None
    denied = next(i for i in interactions if i.status == "denied")
    assert denied.novel_id is None and denied.session_id == current.id
    assert denied.user_id == target_user and denied.decided_by == target_user
    standalone = next(i for i in interactions if i.status == "expired")
    assert standalone.novel_id is None and standalone.session_id is None
    assert all(ids["pending_marker"] not in (i.payload_json or "") for i in interactions)

    memories = got["memories"]
    assert len(memories) == 2
    active = next(m for m in memories if m.cleared_at is None)
    assert active.kind == "writing_rule"
    assert active.content == f"书级写作规矩_{tag}"
    cleared = next(m for m in memories if m.cleared_at is not None)
    assert cleared.content == f"已清空笔记_{tag}"
    assert cleared.cleared_at == T3

    assert {d.decision for d in got["decisions"]} == {
        f"决定一_{tag}", f"决定二_{tag}",
    }
    profile = got["profile"]
    assert profile is not None
    assert f"备份画像风格_{tag}" in profile.sections_json
    assert profile.paused is True
    assert profile.cleared_at == T2

    # ── 重复恢复：不新增/不覆盖；本机已有画像默认保留 ─────────────────────
    before = asyncio.run(_assistant_counts(target_user))
    summary2 = asyncio.run(restore())
    after = asyncio.run(_assistant_counts(target_user))
    assert before == after
    assert summary2["assistant_present"] is True
    assert summary2["local_assistant_present"] is True
    assert summary2["assistant"]["imported"] == 0
    assert summary2["assistant"]["failed"] == 0
    assert summary2["assistant"]["skipped"] == 20
    assert "已跳过 20 条本机已有记录" in summary2["assistant_summary"]
    assert summary2["writer_profile_result"] == "skipped_local"
    assert "已保留本机画像（未覆盖）" in summary2["assistant"]["writer_profile_message"]
    # 同一备份重复恢复复用已绑定的目标书（不再新建副本书）；助手项全部跳过、
    # 总数不增长，缺失项可在原目标书上重试补齐。
    second_book = summary2["results"][0]["novel_id"]
    assert second_book == new_novel
    assert summary2["results"][0].get("reused") is True

    async def second_book_threads():
        from models.agent_runtime import AgentThread

        async with async_session() as db:
            return list((await db.scalars(
                select(AgentThread).where(AgentThread.novel_id == second_book)
            )).all())

    assert len(asyncio.run(second_book_threads())) == 1


def test_restore_into_same_named_book_targets_backup_copy_and_legacy_gate(tmp_path):
    async def setup():
        uid = await _new_user("v10c")
        novel_id = await _new_book(uid, "同名助手书", str(tmp_path / "root"))
        tag = uid[-8:]
        ids = await _seed_assistant(uid, novel_id, tag)
        out = await _export_full(uid, tmp_path, "src")
        target = await _new_user("v10c-target")
        old_book = await _new_book(target, "同名助手书", str(tmp_path / "root"))
        return uid, ids, out, target, old_book

    _source_user, _ids, out, target, old_book = asyncio.run(setup())
    paths = [str(out["assets"]), str(out["config"])]

    async def run():
        async with async_session() as db:
            return await persist_package(db, target, paths)

    summary = asyncio.run(run())
    assert summary["assistant_present"] is True
    new_book = summary["results"][0]["novel_id"]
    assert new_book != old_book

    async def inspect():
        from assistant.agent_approval_service import (
            LegacyApprovalReadOnlyError,
            approve_approval,
        )
        from models.agent_runtime import AgentApproval, AgentSession, AgentThread
        from models.project import Novel

        async with async_session() as db:
            novel = await db.get(Novel, new_book)
            legacy = (
                await db.scalars(
                    select(AgentApproval).where(
                        AgentApproval.user_id == target,
                        AgentApproval.origin == "legacy_import",
                    )
                )
            ).first()
            approvals = list((await db.scalars(
                select(AgentApproval).where(AgentApproval.user_id == target)
            )).all())
            old_threads = list((await db.scalars(
                select(AgentThread).where(AgentThread.novel_id == old_book)
            )).all())
            old_sessions = list((await db.scalars(
                select(AgentSession).where(AgentSession.novel_id == old_book)
            )).all())
            thread = (
                await db.scalars(
                    select(AgentThread).where(AgentThread.novel_id == new_book)
                )
            ).first()
            try:
                await approve_approval(db, legacy.id, user_id=target)
                verdict = "no_error"
            except LegacyApprovalReadOnlyError:
                verdict = "read_only"
            return novel.name, legacy, approvals, old_threads, old_sessions, thread, verdict

    name, legacy, approvals, old_threads, old_sessions, thread, verdict = asyncio.run(inspect())
    assert name == "同名助手书（备份）"
    assert len(approvals) == 2
    assert all(a.novel_id == new_book for a in approvals)
    assert all(a.user_id == target for a in approvals)
    assert old_threads == [] and old_sessions == []
    assert thread is not None and thread.novel_id == new_book
    assert legacy is not None and legacy.novel_id == new_book
    assert legacy.origin == "legacy_import" and legacy.legacy_status == "pending"
    assert legacy.status == "approved" and legacy.run_id is None
    assert legacy.user_id == target
    assert legacy.decided_by == "system"   # 系统决定保留 original actor 语义
    # 历史回放状态与时间保持：approved/pending legacy_status 与记录时间不被重写成恢复时刻。
    assert legacy.created_at == T2
    assert legacy.decided_at == T3
    assert verdict == "read_only"


def test_existing_thread_current_and_queue_not_overwritten(tmp_path):
    from backup.assistant_restore import new_assistant_stats, restore_book_assistant

    async def prepare():
        uid = await _new_user("v10d")
        novel_id = await _new_book(uid, f"已有线程书-{uid}", str(tmp_path / "root"))
        tag = uid[-8:]
        ids = await _seed_assistant(uid, novel_id, tag)
        out = await _export_full(uid, tmp_path, "src")
        target = await _new_user("v10d-target")
        target_book = await _new_book(target, "目标书", str(tmp_path / "trg"))
        return uid, ids, out, target, target_book

    _uid, ids, out, target, target_book = asyncio.run(prepare())
    files = _read_zip(out["assets"])
    manifest = yaml.safe_load(files["backup.yaml"])
    origin = manifest["backup_origin_id"]
    slug = next(n for n in files if n.endswith("/project.yaml")).split("/")[1]
    section = yaml.safe_load(files[f"projects/{slug}/agent/assistant.yaml"])
    source_novel = yaml.safe_load(files[f"projects/{slug}/project.yaml"])["id"]

    async def run():
        from models.agent_runtime import AgentBackupBinding, AgentSession, AgentThread

        local_session_id = str(uuid.uuid4())
        async with async_session() as db:
            db.add(AgentSession(
                id=local_session_id, user_id=target, novel_id=target_book,
                thread_key="tab", page_cursor="local", created_at=T1,
            ))
            db.add(AgentThread(
                user_id=target, novel_id=target_book, thread_key="tab",
                current_session_id=local_session_id, queue_state="paused",
                queue_reason="manual", model_override="local-model",
                thinking_override="low",
            ))
            await db.commit()
        stats = new_assistant_stats()
        async with async_session() as db:
            await restore_book_assistant(
                db, backup_origin_id=origin, user_id=target, novel_id=target_book,
                source_novel_id=source_novel, section=section, stats=stats,
            )
            await db.commit()
        async with async_session() as db:
            thread = (
                await db.scalars(
                    select(AgentThread).where(AgentThread.novel_id == target_book)
                )
            ).first()
            sessions = list((await db.scalars(
                select(AgentSession).where(AgentSession.novel_id == target_book)
            )).all())
            bindings = list((await db.scalars(
                select(AgentBackupBinding).where(
                    AgentBackupBinding.user_id == target,
                    AgentBackupBinding.kind == "thread",
                )
            )).all())
            return local_session_id, thread, sessions, bindings

    local_session_id, thread, sessions, bindings = asyncio.run(run())
    assert thread.current_session_id == local_session_id
    assert thread.queue_state == "paused"
    assert thread.queue_reason == "manual"
    assert thread.model_override == "local-model"
    assert thread.thinking_override == "low"
    assert bindings == []
    restored = [s for s in sessions if s.id != local_session_id]
    assert len(restored) == 2
    assert all(s.archived_at is not None for s in restored)
    assert all(s.id != ids["session_current"] for s in restored)


def test_writer_profile_default_skip_explicit_overwrite_and_missing_profile(tmp_path):
    async def prepare():
        uid = await _new_user("v10e")
        novel_id = await _new_book(uid, f"画像备份书-{uid}", str(tmp_path / "root"))
        ids = await _seed_assistant(uid, novel_id, uid[-8:])
        out = await _export_full(uid, tmp_path, "src")
        target = await _new_user("v10e-target")
        return uid, ids, out, target

    source_user, _ids, out, target = asyncio.run(prepare())
    tag = source_user[-8:]
    paths = [str(out["assets"]), str(out["config"])]

    async def import_once(overwrite):
        async with async_session() as db:
            return await persist_package(
                db, target, paths, overwrite_writer_profile=overwrite
            )

    async def seed_local_profile():
        from models.assistant import WriterProfile

        async with async_session() as db:
            db.add(WriterProfile(
                user_id=target, sections_json=json.dumps({"style": "本地画像风格"},
                                                         ensure_ascii=False),
                paused=False, cleared_at=None, updated_at="2025-01-01 00:00:00",
            ))
            await db.commit()

    asyncio.run(seed_local_profile())

    async def preview_v10():
        from backup.router import ImportParseBody, import_parse

        async with async_session() as db:
            return await import_parse(ImportParseBody(paths=paths), {"id": target}, db)

    pv = asyncio.run(preview_v10())["data"]
    assert pv["assistant_present"] is True and pv["local_assistant_present"] is True
    assert "此备份包含助手记录，将补充到本机；不会删除本机现有助手记录。" in (
        pv["assistant_message"]
    )
    assert "本机已有作家画像" in pv["assistant_message"]
    assert pv["assistant"]["writer_profile_option_available"] is True
    assert pv["assistant"]["writer_profile_option_label"] == "用备份画像覆盖本机画像"
    assert pv["assistant"]["writer_profile_confirm"] == (
        "将替换本机当前作家画像，替换前的内容不会保留。"
    )

    first = asyncio.run(import_once(False))
    assert first["writer_profile_result"] == "skipped_local"
    assert first["local_assistant_present"] is True
    assert first["assistant"]["counts"]["writer_profile"] == {
        "imported": 0, "skipped": 1, "failed": 0,
    }
    assert first["assistant"]["counts"]["messages"]["imported"] == 3
    assert "已保留本机画像（未覆盖）" in first["assistant"]["writer_profile_message"]

    async def profile_state():
        from models.assistant import WriterProfile

        async with async_session() as db:
            row = await db.get(WriterProfile, target)
            return row.sections_json, row.paused, row.cleared_at

    sections, paused, cleared = asyncio.run(profile_state())
    assert "本地画像风格" in sections and paused is False and cleared is None
    assert f"备份画像风格_{tag}" not in sections

    before = asyncio.run(_assistant_counts(target))
    second = asyncio.run(import_once(True))
    after = asyncio.run(_assistant_counts(target))
    assert before == after
    assert second["writer_profile_result"] == "overwritten"
    assert second["assistant"]["counts"]["writer_profile"] == {
        "imported": 1, "skipped": 0, "failed": 0,
    }
    assert "已按你的选择用备份画像覆盖" in second["assistant"]["writer_profile_message"]
    sections, paused, cleared = asyncio.run(profile_state())
    assert f"备份画像风格_{tag}" in sections
    assert paused is True and cleared == T2

    # 备份没有画像：本机画像原样保留，摘要说明此备份不含作家画像。
    async def strip_profile():
        src = out["config"]
        dst = tmp_path / "config-no-profile.zip"
        with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zout:
            for name in zin.namelist():
                data = zin.read(name)
                if name == "config.yaml":
                    cfg = yaml.safe_load(data)
                    cfg["assistant"]["writer_profile"] = None
                    cfg["assistant"]["present"] = bool(cfg["assistant"].get("interactions"))
                    data = yaml.safe_dump(cfg, allow_unicode=True, sort_keys=False).encode()
                zout.writestr(name, data)
        return dst

    no_profile = asyncio.run(strip_profile())

    async def import_no_profile():
        async with async_session() as db:
            return await persist_package(db, target, [str(out["assets"]), str(no_profile)])

    third = asyncio.run(import_no_profile())
    assert third["writer_profile_result"] == "absent"
    assert "此备份不含作家画像，本机画像未改动" in third["assistant"]["writer_profile_message"]
    sections, paused, cleared = asyncio.run(profile_state())
    assert f"备份画像风格_{tag}" in sections
    assert paused is True and cleared == T2


async def _snapshot_assistant_tables() -> dict:
    """整库助手相关表逐行快照（旧包导入前后必须逐行不变）。"""
    from models import agent_runtime as ar
    from models import assistant as am

    models = [
        ar.AgentThread, ar.AgentSession, ar.AgentMessage, ar.AgentAttempt,
        ar.AgentEvent, ar.AgentScopeEvent, ar.AgentInbox, ar.AgentCommand,
        ar.AgentRun, ar.AgentRequest, ar.AgentContextSource, ar.AgentApproval,
        ar.AgentArtifact, ar.AgentWriteEffect, ar.AgentCompaction,
        ar.AgentBookGrant, ar.AgentMaintenanceFence, ar.AgentMigrationPending,
        ar.AgentMigrationRecord, ar.AgentInteraction, ar.AgentAccountState,
        ar.AgentBackupBinding,
        am.WriterProfile, am.WriterProfileEvent, am.AssistantPersona,
        am.BookAgentMemory, am.BookDecision,
    ]
    snapshot = {}
    async with async_session() as db:
        for model in models:
            rows = (await db.scalars(select(model))).all()
            cols = [c.name for c in model.__table__.columns]
            snapshot[model.__tablename__] = sorted(
                tuple(repr(getattr(row, col)) for col in cols) for row in rows
            )
    return snapshot


def _rewrite_backup_zip(src: Path, dst: Path, *, version: int, remove_assistant: bool = True):
    """把 v10 导出改写成旧 v9 包 / v10 空助手包（模拟旧备份）。"""
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zout:
        for name in zin.namelist():
            if remove_assistant and name.endswith("/agent/assistant.yaml"):
                continue
            data = zin.read(name)
            if name == "backup.yaml":
                meta = yaml.safe_load(data)
                meta["format_version"] = version
                if version < 10:
                    meta.pop("backup_origin_id", None)
                    meta["has_assistant_records"] = False
                # v10 空段故意保留 has_assistant_records=True：内容为实，
                # 没有助手段仍按“旧备份缺段”处理。
                for entry in meta.get("books", []):
                    entry.pop("assistant_present", None)
                data = yaml.safe_dump(meta, allow_unicode=True, sort_keys=False).encode()
            elif name.endswith("/project.yaml") and version < 10:
                doc = yaml.safe_load(data)
                doc["format_version"] = version
                data = yaml.safe_dump(doc, allow_unicode=True, sort_keys=False).encode()
            zout.writestr(name, data)


def _rewrite_config_zip(src: Path, dst: Path, *, version: int, remove_assistant: bool = True):
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zout:
        for name in zin.namelist():
            data = zin.read(name)
            if name == "config.yaml" and remove_assistant:
                cfg = yaml.safe_load(data)
                cfg["format_version"] = version
                cfg.pop("backup_origin_id", None)
                cfg.pop("assistant", None)
                data = yaml.safe_dump(cfg, allow_unicode=True, sort_keys=False).encode()
            zout.writestr(name, data)


def test_old_v9_backup_does_not_touch_local_assistant_and_two_messages(tmp_path):
    from backup.router import ImportParseBody, import_parse

    async def prepare():
        uid = await _new_user("v10f")
        novel_id = await _new_book(uid, f"旧包来源书-{uid}", str(tmp_path / "root"))
        await _seed_assistant(uid, novel_id, uid[-8:])
        out = await _export_full(uid, tmp_path, "src")
        old_assets = tmp_path / "old-v9-assets.zip"
        old_config = tmp_path / "old-v9-config.zip"
        _rewrite_backup_zip(out["assets"], old_assets, version=9)
        _rewrite_config_zip(out["config"], old_config, version=9)

        existing = await _new_user("v10f-existing")
        local_book = await _new_book(existing, f"本机助手书-{existing}", str(tmp_path / "local"))
        await _seed_assistant(existing, local_book, existing[-8:])

        fresh = await _new_user("v10f-fresh")
        paths = [str(old_assets), str(old_config)]
        return existing, fresh, paths

    existing, fresh, paths = asyncio.run(prepare())
    before = asyncio.run(_snapshot_assistant_tables())

    async def import_one(uid):
        async with async_session() as db:
            return await persist_package(db, uid, paths)

    summary_existing = asyncio.run(import_one(existing))
    after = asyncio.run(_snapshot_assistant_tables())
    assert before == after
    assert summary_existing["assistant_present"] is False
    assert summary_existing["local_assistant_present"] is True
    assert summary_existing["assistant_summary"] == (
        "此备份不含助手记录；本机现有助手对话、决策、记忆与画像未改动。"
    )
    assert summary_existing["assistant"]["imported"] == 0
    assert summary_existing["assistant"]["skipped"] == 0
    assert "已清空" not in json.dumps(summary_existing, ensure_ascii=False)
    assert summary_existing["results"][0]["status"] == "ok"

    async def preview(uid):
        async with async_session() as db:
            return await import_parse(ImportParseBody(paths=paths), {"id": uid}, db)

    pv_existing = asyncio.run(preview(existing))
    data = pv_existing["data"]
    assert data["assistant_present"] is False
    assert data["local_assistant_present"] is True
    assert data["assistant"]["assistant_present"] is False
    assert data["assistant"]["local_assistant_present"] is True
    assert data["assistant_message"] == (
        "此备份不含助手记录；本机现有助手对话、决策、记忆与画像未改动。"
    )
    assert "已清空" not in json.dumps(pv_existing, ensure_ascii=False)

    summary_fresh = asyncio.run(import_one(fresh))
    assert summary_fresh["assistant_present"] is False
    assert summary_fresh["local_assistant_present"] is False
    assert summary_fresh["assistant_summary"] == "此备份不含助手记录，本机助手数据仍为空。"
    assert summary_fresh["assistant"]["imported"] == 0
    pv_fresh = asyncio.run(preview(fresh))
    assert pv_fresh["data"]["assistant_message"] == "此备份不含助手记录，本机助手数据仍为空。"
    assert pv_fresh["data"]["local_assistant_present"] is False

    # 本机没有任何助手数据被旧包“按空恢复”——本机新书无助手行。
    assert asyncio.run(_assistant_counts(fresh)) == {
        "threads": 0, "sessions": 0, "messages": 0, "artifacts": 0,
        "compactions": 0, "approvals": 0, "interactions": 0,
        "memories": 0, "decisions": 0, "profile": False,
    }


def test_v10_empty_assistant_section_behaves_like_old_backup(tmp_path):
    async def prepare():
        uid = await _new_user("v10g")
        novel_id = await _new_book(uid, f"空段来源书-{uid}", str(tmp_path / "root"))
        await _seed_assistant(uid, novel_id, uid[-8:])
        out = await _export_full(uid, tmp_path, "src")
        empty_assets = tmp_path / "v10-empty-assets.zip"
        empty_config = tmp_path / "v10-empty-config.zip"
        _rewrite_backup_zip(out["assets"], empty_assets, version=10)
        _rewrite_config_zip(out["config"], empty_config, version=10)
        fresh = await _new_user("v10g-fresh")
        existing = await _new_user("v10g-existing")
        local_book = await _new_book(existing, f"空段本机书-{existing}", str(tmp_path / "local"))
        await _seed_assistant(existing, local_book, existing[-8:])
        return fresh, existing, [str(empty_assets), str(empty_config)]

    fresh, existing, paths = asyncio.run(prepare())
    before = asyncio.run(_snapshot_assistant_tables())

    async def import_one(uid):
        async with async_session() as db:
            return await persist_package(db, uid, paths)

    existing_summary = asyncio.run(import_one(existing))
    after = asyncio.run(_snapshot_assistant_tables())
    assert before == after
    assert existing_summary["assistant_present"] is False
    assert existing_summary["local_assistant_present"] is True
    assert existing_summary["assistant_summary"] == (
        "此备份不含助手记录；本机现有助手对话、决策、记忆与画像未改动。"
    )

    fresh_summary = asyncio.run(import_one(fresh))
    assert fresh_summary["assistant_present"] is False
    assert fresh_summary["local_assistant_present"] is False
    assert fresh_summary["assistant_summary"] == "此备份不含助手记录，本机助手数据仍为空。"
    assert asyncio.run(_assistant_counts(fresh))["threads"] == 0


def _source_section(out: dict):
    files = _read_zip(out["assets"])
    manifest = yaml.safe_load(files["backup.yaml"])
    slug = next(n for n in files if n.endswith("/project.yaml")).split("/")[1]
    section = yaml.safe_load(files[f"projects/{slug}/agent/assistant.yaml"])
    proj = yaml.safe_load(files[f"projects/{slug}/project.yaml"])
    return manifest["backup_origin_id"], proj["id"], section


def test_partial_failure_counts_and_retry_fills_missing_without_duplicates(tmp_path, monkeypatch):
    import backup.assistant_restore as restore_mod
    from backup.assistant_restore import new_assistant_stats, restore_book_assistant

    async def prepare():
        uid = await _new_user("v10h")
        novel_id = await _new_book(uid, f"重试来源书-{uid}", str(tmp_path / "root"))
        await _seed_assistant(uid, novel_id, uid[-8:])
        out = await _export_full(uid, tmp_path, "src")
        target = await _new_user("v10h-target")
        target_book = await _new_book(target, "重试目标书", str(tmp_path / "trg"))
        return out, target, target_book

    out, target, target_book = asyncio.run(prepare())
    origin, source_novel, section = _source_section(out)

    original = restore_mod.register_binding
    failed_once = {"done": False}

    async def flaky_register(*args, **kwargs):
        if kwargs.get("kind") == "compaction" and not failed_once["done"]:
            failed_once["done"] = True
            raise RuntimeError("injected compaction failure")
        return await original(*args, **kwargs)

    monkeypatch.setattr(restore_mod, "register_binding", flaky_register)

    async def first_pass():
        stats = new_assistant_stats()
        async with async_session() as db:
            await restore_book_assistant(
                db, backup_origin_id=origin, user_id=target, novel_id=target_book,
                source_novel_id=source_novel, section=section, stats=stats,
            )
            await db.commit()
        return stats

    stats1 = asyncio.run(first_pass())
    assert stats1["compactions"]["failed"] == 1
    assert stats1["compactions"]["imported"] == 0
    assert stats1["messages"]["imported"] == 3
    assert stats1["approvals"]["imported"] == 2
    assert any("injected compaction failure" in i or "压缩摘要" in i
               for i in stats1["issues"])
    first_counts = asyncio.run(_assistant_counts(target))
    assert first_counts["compactions"] == 0 and first_counts["messages"] == 3

    monkeypatch.setattr(restore_mod, "register_binding", original)

    async def second_pass():
        stats = new_assistant_stats()
        async with async_session() as db:
            await restore_book_assistant(
                db, backup_origin_id=origin, user_id=target, novel_id=target_book,
                source_novel_id=source_novel, section=section, stats=stats,
            )
            await db.commit()
        return stats

    stats2 = asyncio.run(second_pass())
    assert stats2["compactions"]["imported"] == 1
    assert stats2["messages"]["imported"] == 0
    assert stats2["messages"]["skipped"] == 3
    assert stats2["approvals"]["imported"] == 0
    assert stats2["book_agent_memory"]["imported"] == 0
    second_counts = asyncio.run(_assistant_counts(target))
    assert second_counts["compactions"] == first_counts["compactions"] + 1
    assert second_counts["messages"] == first_counts["messages"]
    assert second_counts["approvals"] == first_counts["approvals"]
    assert second_counts["memories"] == first_counts["memories"]


def test_approval_with_unmapped_ownership_is_failed_without_orphan(tmp_path):
    from backup.assistant_restore import new_assistant_stats, restore_book_assistant
    from models.agent_runtime import AgentApproval, AgentBackupBinding

    async def run():
        target = await _new_user("v10i")
        book = await _new_book(target, "孤儿审批书", str(tmp_path / "root"))
        section = {
            "agent_approvals": [{
                "id": str(uuid.uuid4()), "user_id": "source-user",
                "novel_id": "source-book", "thread_key": "tab",
                "session_id": "missing-session", "message_id": "missing-message",
                "run_id": None, "origin": "legacy_import", "legacy_status": "pending",
                "status": "approved", "tool_name": "legacy_tool", "human_only": False,
            }],
        }
        origin = "bkp_" + uuid.uuid4().hex
        stats = new_assistant_stats()
        async with async_session() as db:
            await restore_book_assistant(
                db, backup_origin_id=origin, user_id=target, novel_id=book,
                source_novel_id="source-book", section=section, stats=stats,
            )
            await db.commit()
        async with async_session() as db:
            approvals = list((await db.scalars(
                select(AgentApproval).where(AgentApproval.user_id == target)
            )).all())
            bindings = list((await db.scalars(
                select(AgentBackupBinding).where(
                    AgentBackupBinding.backup_origin_id == origin)
            )).all())
        return stats, approvals, bindings

    stats, approvals, bindings = asyncio.run(run())
    assert stats["approvals"] == {"imported": 0, "skipped": 0, "failed": 1}
    assert approvals == []
    assert bindings == []
    assert any("来源归属无法映射" in i for i in stats["issues"])


def test_persist_partial_failure_retry_reuses_target_book_and_fills_missing(
    tmp_path, monkeypatch
):
    import backup.assistant_restore as restore_mod

    async def prepare():
        uid = await _new_user("v10j")
        novel_id = await _new_book(uid, f"整链重试来源书-{uid}", str(tmp_path / "root"))
        await _seed_assistant(uid, novel_id, uid[-8:])
        out = await _export_full(uid, tmp_path, "src")
        target = await _new_user("v10j-target")
        return out, target

    out, target = asyncio.run(prepare())
    paths = [str(out["assets"]), str(out["config"])]
    original = restore_mod.register_binding
    failed_once = {"done": False}

    async def flaky_register(*args, **kwargs):
        if kwargs.get("kind") == "compaction" and not failed_once["done"]:
            failed_once["done"] = True
            raise RuntimeError("injected persist compaction failure")
        return await original(*args, **kwargs)

    monkeypatch.setattr(restore_mod, "register_binding", flaky_register)

    async def import_once():
        async with async_session() as db:
            return await persist_package(db, target, paths)

    first = asyncio.run(import_once())
    book_id = first["results"][0]["novel_id"]
    assert first["results"][0]["status"] == "ok"
    assert first["assistant"]["counts"]["compactions"]["failed"] == 1
    counts_first = asyncio.run(_assistant_counts(target))
    assert counts_first["compactions"] == 0
    assert counts_first["messages"] == 3

    monkeypatch.setattr(restore_mod, "register_binding", original)
    second = asyncio.run(import_once())
    assert second["results"][0]["status"] == "ok"
    assert second["results"][0]["novel_id"] == book_id
    assert second["results"][0].get("reused") is True
    assert second["assistant"]["counts"]["compactions"]["imported"] == 1
    assert second["assistant"]["counts"]["messages"]["imported"] == 0
    assert second["assistant"]["counts"]["messages"]["skipped"] == 3
    counts_second = asyncio.run(_assistant_counts(target))
    assert counts_second["compactions"] == 1
    assert counts_second["messages"] == 3
    assert counts_second["approvals"] == 2
    assert counts_second["memories"] == 2
    assert counts_second["decisions"] == 2


# ── 恢复维护 fence（3.6 / 1.6）──────────────────────────────────────


async def _restore_test_paths(tmp_path, tag: str) -> list[str]:
    source = await _new_user(f"v10rf-{tag}")
    source_book = await _new_book(
        source, f"恢复围栏源书-{tag}-{source}", str(tmp_path / "root")
    )
    await _seed_assistant(source, source_book, source[-8:])
    out = await _export_full(source, tmp_path, f"fence-{tag}")
    return [str(out["assets"]), str(out["config"])]


def test_restore_route_fence_cancels_active_run_blocks_submit_and_releases(
    tmp_path, monkeypatch
):
    from fastapi import HTTPException

    from assistant import agent_queue_service as queue
    from assistant import agent_repository as repo
    from backup import importer as importer_mod
    from backup.router import ImportPersistBody, import_persist
    from models.agent_runtime import (
        AgentInbox,
        AgentMaintenanceFence,
        AgentRun,
    )

    async def prepare():
        paths = await _restore_test_paths(tmp_path, "ok")
        target = await _new_user("v10rf-target")
        book = await _new_book(
            target, f"恢复期间活动书-{target}", str(tmp_path / "root")
        )
        async with async_session() as db:
            first = await queue.enqueue_input_for_thread(
                db,
                user_id=target,
                novel_id=book,
                thread_key="tab",
                request_id="restore-active-1",
            )
            second = await queue.enqueue_input_for_thread(
                db,
                user_id=target,
                novel_id=book,
                thread_key="tab",
                request_id="restore-active-2",
            )
            await db.commit()
            assert first.run is not None
            assert second.run is None
            return paths, target, book, first.run.id, second.item.id

    paths, target, book, run_id, queued_id = asyncio.run(prepare())
    body = ImportPersistBody(paths=paths)
    original = importer_mod.persist_package
    started = asyncio.Event()
    proceed = asyncio.Event()

    async def slow_persist(*args, **kwargs):
        started.set()
        await proceed.wait()
        return await original(*args, **kwargs)

    monkeypatch.setattr(importer_mod, "persist_package", slow_persist)

    async def scenario():
        async with async_session() as db:
            task = asyncio.create_task(
                import_persist(body, {"id": target}, db)
            )
            await asyncio.wait_for(started.wait(), 5)

            async with async_session() as probe:
                fence = await repo.get_active_maintenance_fence(
                    probe, "user", target
                )
                run = await probe.get(AgentRun, run_id)
                item = await probe.get(AgentInbox, queued_id)
            assert fence is not None and fence.kind == "backup_restore"
            assert fence.status == "active"
            assert run is not None and run.status == "cancelled"
            assert run.status_reason == "backup_restore"
            assert item.status == "queued"

            # fence 活跃期间新提交被拒绝，不建 inbox/run。
            async with async_session() as probe:
                with pytest.raises(queue.QueueMaintenanceBlockedError):
                    await queue.enqueue_input_for_thread(
                        probe,
                        user_id=target,
                        novel_id=book,
                        thread_key="tab",
                        request_id="restore-blocked",
                    )
                await probe.rollback()

            # 同一用户第二个恢复入口立刻得到可读 409，不叠加 fence 或动队列。
            async with async_session() as probe:
                with pytest.raises(HTTPException) as exc_info:
                    await import_persist(body, {"id": target}, probe)
                assert exc_info.value.status_code == 409
                assert exc_info.value.detail["code"] == "fence_conflict"
                await probe.rollback()

            proceed.set()
            summary = await asyncio.wait_for(task, 20)
            assert summary["code"] == 0
            assert summary["data"]["assistant_present"] is True

            async with async_session() as probe:
                active = await repo.get_active_maintenance_fence(
                    probe, "user", target
                )
                fences = list(
                    (
                        await probe.scalars(
                            select(AgentMaintenanceFence).where(
                                AgentMaintenanceFence.scope_type == "user",
                                AgentMaintenanceFence.scope_id == target,
                                AgentMaintenanceFence.kind == "backup_restore",
                            )
                        )
                    ).all()
                )
                run_after = await probe.get(AgentRun, run_id)
                item_after = await probe.get(AgentInbox, queued_id)
            assert active is None
            assert len(fences) == 1 and fences[0].status == "released"
            assert run_after.status == "cancelled"
            assert item_after.status == "queued"
            assert item_after.maintenance_generation == fences[0].generation

    asyncio.run(scenario())


def test_restore_route_fence_released_on_failure_and_task_cancel(
    tmp_path, monkeypatch
):
    from fastapi import HTTPException

    from assistant import agent_repository as repo
    from backup import importer as importer_mod
    from backup.router import ImportPersistBody, import_persist

    paths = asyncio.run(_restore_test_paths(tmp_path, "fail"))
    target = asyncio.run(_new_user("v10rf-fail"))
    body = ImportPersistBody(paths=paths)

    original = importer_mod.persist_package

    async def failing_persist(*_args, **_kwargs):
        raise ValueError("simulated restore failure")

    monkeypatch.setattr(importer_mod, "persist_package", failing_persist)

    async def failure_scenario():
        async with async_session() as db:
            with pytest.raises(HTTPException) as exc_info:
                await import_persist(body, {"id": target}, db)
            assert exc_info.value.status_code == 422
            assert "simulated restore failure" in exc_info.value.detail
        async with async_session() as probe:
            assert (
                await repo.get_active_maintenance_fence(probe, "user", target)
                is None
            )

    asyncio.run(failure_scenario())

    # 任务被取消（客户端断线/取消协程）也必须释放 fence。
    started = asyncio.Event()

    async def waiting_persist(*_args, **_kwargs):
        started.set()
        await asyncio.sleep(60)

    monkeypatch.setattr(importer_mod, "persist_package", waiting_persist)

    async def cancel_scenario():
        async with async_session() as db:
            task = asyncio.create_task(import_persist(body, {"id": target}, db))
            await asyncio.wait_for(started.wait(), 5)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        async with async_session() as probe:
            assert (
                await repo.get_active_maintenance_fence(probe, "user", target)
                is None
            )

    asyncio.run(cancel_scenario())
    monkeypatch.setattr(importer_mod, "persist_package", original)
