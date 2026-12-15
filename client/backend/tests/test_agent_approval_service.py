"""c-agent-runtime-sqlite 2.4: 审批绑定、失效状态、superseded 与服务层测试。

每组用例在自己的临时文件 SQLite 上建全量 ``Base.metadata``，用独立 async
engine 验证事务/事件/回放语义；不改旧 assistant 存储，也不要求 worker/loop。
"""

import asyncio
import json
from datetime import datetime, timedelta

import pytest
from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import models  # noqa: F401 —— 注册 Base.metadata 全部表
from assistant import agent_approval_service as svc
from assistant import agent_interaction_service as interaction_svc
from assistant import agent_queue_service as queue_svc
from assistant import agent_repository as repo
from db import Base
from models.agent_runtime import (
    AgentApproval,
    AgentBookGrant,
    AgentEvent,
    AgentRun,
)

# ── 测试基座 ─────────────────────────────────────────────────────────


def _new_engine(path):
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{path}", connect_args={"check_same_thread": False}
    )

    @event.listens_for(engine.sync_engine, "connect")
    def _pragma(dbapi_connection, _connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA busy_timeout=15000")
        cursor.close()

    return engine


def _run(tmp_path, scenario, name="agent_approvals.db"):
    path = tmp_path / name

    async def _go():
        engine = _new_engine(path)
        try:
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            factory = async_sessionmaker(engine, expire_on_commit=False)
            await scenario(factory)
        finally:
            await engine.dispose()

    asyncio.run(_go())


def _t(second: int) -> datetime:
    return datetime(2026, 1, 1, 12, 0) + timedelta(seconds=second)


DEFAULT_ARGS = {"chapter_id": "c1", "field": "title", "value": "新的标题"}
DEFAULT_PREVIEW = {"title": "修改第 1 章标题", "detail": "把标题改成「新的标题」"}
DEFAULT_TARGETS = {"chapter:c1": 3}
DEFAULT_POLICY_HASH = "tool-policy-v1"
DEFAULT_EXPIRES = _t(100)
DEFAULT_POLICY_SNAPSHOT = {"tier": "confirm_each", "features": ["chapter_write"]}
DEFAULT_MODEL_SNAPSHOT = {"model": "m-1", "thinking": "high"}


def _binding(
    *,
    args=None,
    preview=None,
    target_versions=None,
    tool_policy_hash=DEFAULT_POLICY_HASH,
    expires_at=None,
    tool_call_id="call-1",
    tool_name="update_chapter",
    human_only=False,
):
    return svc.build_binding(
        tool_name=tool_name,
        tool_policy_hash=tool_policy_hash,
        expires_at=DEFAULT_EXPIRES if expires_at is None else expires_at,
        args=DEFAULT_ARGS if args is None else args,
        preview=DEFAULT_PREVIEW if preview is None else preview,
        target_versions=DEFAULT_TARGETS if target_versions is None else target_versions,
        tool_call_id=tool_call_id,
        human_only=human_only,
    )


async def _seed(
    factory,
    *,
    user="u1",
    novel="n1",
    thread="tab",
    run_status="running",
    policy=None,
    model=None,
):
    async with factory() as db:
        session = await repo.create_session(
            db,
            user_id=user,
            novel_id=novel,
            thread_key=thread,
            make_current=True,
            now=_t(0),
        )
        run = await repo.create_run(
            db,
            user_id=user,
            novel_id=novel,
            thread_key=thread,
            session_id=session.id,
            status=run_status,
            policy_snapshot_json=(
                DEFAULT_POLICY_SNAPSHOT if policy is None else policy
            ),
            model_snapshot_json=DEFAULT_MODEL_SNAPSHOT if model is None else model,
            now=_t(0),
        )
        message = await repo.append_message(
            db,
            session.id,
            role="assistant",
            kind="tool_call",
            content="",
            run_id=run.id,
            user_id=user,
        )
        await db.commit()
        return {
            "run_id": run.id,
            "session_id": session.id,
            "message_id": message.id,
            "user_id": user,
            "novel_id": novel,
            "thread_key": thread,
        }


async def _create(
    factory,
    seed,
    *,
    binding=None,
    now=_t(1),
    message_id=None,
    supersedes_approval_id=None,
):
    async with factory() as db:
        row = await svc.create_runtime_approval(
            db,
            run_id=seed["run_id"],
            user_id=seed["user_id"],
            message_id=message_id or seed["message_id"],
            binding=binding or _binding(),
            now=now,
            supersedes_approval_id=supersedes_approval_id,
        )
        await db.commit()
        return row.id


async def _validate(
    db,
    approval_id,
    binding,
    *,
    now=_t(2),
    user_id="u1",
    replacement=None,
):
    return await svc.validate_for_execution(
        db,
        approval_id,
        args_hash=binding.args_hash,
        target_versions=binding.target_versions_json,
        tool_policy_hash=binding.tool_policy_hash,
        now=now,
        user_id=user_id,
        replacement=replacement,
    )


async def _events(db, session_id, event_type=None):
    page = await repo.read_session_events(db, session_id, limit=500)
    assert page.snapshot_required is False
    out = []
    for row in page.events:
        if event_type is not None and row.type != event_type:
            continue
        out.append((row.type, json.loads(row.payload_json), row.run_id))
    return out


async def _count(db, model, *conditions):
    stmt = select(func.count()).select_from(model)
    if conditions:
        stmt = stmt.where(*conditions)
    return int((await db.scalar(stmt)) or 0)


async def _legacy_row(
    db,
    *,
    row_id,
    user_id,
    novel_id,
    thread_key,
    session_id,
    message_id,
    status,
    run_id=None,
    created_at=None,
):
    row = AgentApproval(
        id=row_id,
        user_id=user_id,
        novel_id=novel_id,
        thread_key=thread_key,
        session_id=session_id,
        message_id=message_id,
        run_id=run_id,
        tool_name="update_chapter",
        status=status,
        origin=svc.ORIGIN_LEGACY_IMPORT,
        legacy_status=status,
        created_at=created_at or _t(0),
        decided_at=created_at or _t(0),
        decided_by="u1",
    )
    db.add(row)
    await db.flush()
    return row


# ── 创建 / 绑定 / hash ──────────────────────────────────────────────


def test_create_runtime_approval_binds_run_and_emits_created(tmp_path):
    async def scenario(factory):
        seed = await _seed(
            factory,
            policy={"tier": "confirm_each", "features": ["chapter_write"]},
            model={"model": "m-1", "thinking": "high"},
        )
        binding = _binding()
        approval_id = await _create(factory, seed, binding=binding)
        async with factory() as db:
            row = await db.get(AgentApproval, approval_id)
            assert row.origin == svc.ORIGIN_RUNTIME
            assert row.status == svc.STATUS_PENDING
            assert row.run_id == seed["run_id"]
            assert (
                row.user_id,
                row.novel_id,
                row.thread_key,
                row.session_id,
                row.message_id,
            ) == (
                seed["user_id"],
                seed["novel_id"],
                seed["thread_key"],
                seed["session_id"],
                seed["message_id"],
            )
            assert row.tool_call_id == "call-1"
            assert row.tool_name == "update_chapter"
            assert row.args_json == binding.args_json
            assert row.args_hash == binding.args_hash == svc.hash_args(DEFAULT_ARGS)
            assert row.preview_json == binding.preview_json
            assert row.preview_hash == binding.preview_hash == svc.hash_preview(
                DEFAULT_PREVIEW
            )
            assert row.target_versions_json == binding.target_versions_json
            assert row.tool_policy_hash == DEFAULT_POLICY_HASH
            assert row.binding_hash == binding.binding_hash
            assert row.binding_hash == svc.compute_binding_hash(
                args_hash=row.args_hash,
                preview_hash=row.preview_hash,
                target_versions_json=row.target_versions_json,
                tool_policy_hash=row.tool_policy_hash,
            )
            assert row.human_only is False
            assert row.expires_at == DEFAULT_EXPIRES
            assert row.created_at == _t(1)
            assert row.decided_at is None
            assert row.legacy_status is None

            run = await db.get(AgentRun, seed["run_id"])
            assert run.status == "running"
            assert json.loads(run.policy_snapshot_json) == {
                "tier": "confirm_each",
                "features": ["chapter_write"],
            }
            assert json.loads(run.model_snapshot_json) == {
                "model": "m-1",
                "thinking": "high",
            }
            audit = await svc.read_approval_audit(db, approval_id, user_id="u1")
            assert audit is not None
            assert audit.binding_valid is True
            assert audit.run_id == seed["run_id"]
            assert audit.run_status == "running"
            assert audit.policy_snapshot == {
                "tier": "confirm_each",
                "features": ["chapter_write"],
            }
            assert audit.model_snapshot == {"model": "m-1", "thinking": "high"}
            assert await svc.read_approval_audit(
                db, approval_id, user_id="u2"
            ) is None

            events = await _events(db, seed["session_id"])
            assert [item[0] for item in events] == [svc.EVENT_APPROVAL_CREATED]
            _, payload, event_run_id = events[0]
            assert payload["approval_id"] == approval_id
            assert payload["status"] == "pending"
            assert payload["previous_status"] is None
            assert payload["binding_hash"] == binding.binding_hash
            assert payload["tool_name"] == "update_chapter"
            assert payload["supersedes_approval_id"] is None
            assert payload["superseded_by_approval_id"] is None
            assert event_run_id == seed["run_id"]
            assert await svc.count_pending_approvals(
                db, user_id="u1", run_id=seed["run_id"]
            ) == 1
            assert (
                len(
                    await svc.list_approvals_for_run(
                        db, seed["run_id"], user_id="u1", status="pending"
                    )
                )
                == 1
            )

            # human_only 与 run 快照无关：仍必须人工批准，不能被 allow_book 跳过。
            hard_row = await svc.create_runtime_approval(
                db,
                run_id=seed["run_id"],
                user_id="u1",
                message_id=seed["message_id"],
                binding=_binding(tool_call_id="call-hard", human_only=True),
                now=_t(2),
            )
            await db.commit()
            hard_id = hard_row.id
            hard = await db.get(AgentApproval, hard_id)
            assert hard.human_only is True
            assert hard.status == "pending"
            assert await svc.count_pending_approvals(db, user_id="u1") == 2
            hard_check = await _validate(
                db, hard_id, _binding(tool_call_id="call-hard", human_only=True),
                now=_t(3),
            )
            assert hard_check.allowed is False
            assert hard_check.outcome == svc.EXECUTION_NOT_APPROVED
            assert hard.status == "pending"

    _run(tmp_path, scenario)


def test_binding_hash_helpers_cover_all_required_dimensions():
    base = _binding()
    assert svc.canonical_json({"b": 1, "a": 2}) == '{"a":2,"b":1}'
    assert svc.canonical_json_text('{"b":1,"a":2}') == '{"a":2,"b":1}'
    assert svc.hash_args({"b": 1, "a": 2}) == svc.hash_args({"a": 2, "b": 1})
    assert svc.hash_args({"a": 1}) != svc.hash_args({"a": 2})
    assert svc.hash_preview(DEFAULT_PREVIEW) == base.preview_hash
    assert svc.normalize_target_versions({"b": 2, "a": 1}) == '{"a":1,"b":2}'
    assert svc.compute_binding_hash(
        args_hash=base.args_hash,
        preview_hash=base.preview_hash,
        target_versions_json=base.target_versions_json,
        tool_policy_hash=base.tool_policy_hash,
    ) == base.binding_hash

    variants = {
        "args": _binding(args={**DEFAULT_ARGS, "value": "另一个标题"}),
        "targets": _binding(target_versions={"chapter:c1": 4}),
        "tool_policy": _binding(tool_policy_hash="tool-policy-v2"),
        "preview": _binding(preview={"title": "改了预览"}),
    }
    for name, changed in variants.items():
        assert changed.binding_hash != base.binding_hash, name
    assert variants["args"].args_hash != base.args_hash
    assert variants["targets"].target_versions_json != base.target_versions_json
    assert variants["tool_policy"].tool_policy_hash != base.tool_policy_hash
    assert variants["preview"].preview_hash != base.preview_hash
    # 只改 preview hash 也必须改变 binding hash（覆盖要求）。
    changed = svc.compute_binding_hash(
        args_hash=base.args_hash,
        preview_hash=svc.hash_preview({"title": "别的预览"}),
        target_versions_json=base.target_versions_json,
        tool_policy_hash=base.tool_policy_hash,
    )
    assert changed != base.binding_hash
    # 任意一项缺省/空都非法（fail closed）。
    for kwargs in (
        {"args_hash": "", "preview_hash": base.preview_hash,
         "target_versions_json": base.target_versions_json,
         "tool_policy_hash": base.tool_policy_hash},
        {"args_hash": base.args_hash, "preview_hash": "",
         "target_versions_json": base.target_versions_json,
         "tool_policy_hash": base.tool_policy_hash},
        {"args_hash": base.args_hash, "preview_hash": base.preview_hash,
         "target_versions_json": "", "tool_policy_hash": base.tool_policy_hash},
        {"args_hash": base.args_hash, "preview_hash": base.preview_hash,
         "target_versions_json": base.target_versions_json,
         "tool_policy_hash": ""},
    ):
        with pytest.raises(svc.ApprovalValidationError):
            svc.compute_binding_hash(**kwargs)

    with pytest.raises(svc.ApprovalValidationError):
        svc.build_binding(
            tool_name="update_chapter",
            tool_policy_hash=DEFAULT_POLICY_HASH,
            expires_at=DEFAULT_EXPIRES,
            preview="",
        )
    with pytest.raises(svc.ApprovalValidationError):
        svc.build_binding(
            tool_name="update_chapter",
            tool_policy_hash=DEFAULT_POLICY_HASH,
            expires_at=DEFAULT_EXPIRES,
            preview=DEFAULT_PREVIEW,
            args=DEFAULT_ARGS,
            args_json=json.dumps(DEFAULT_ARGS),
        )
    with pytest.raises(svc.ApprovalValidationError):
        svc.build_binding(
            tool_name="update_chapter",
            tool_policy_hash=DEFAULT_POLICY_HASH,
            expires_at=DEFAULT_EXPIRES,
            preview=DEFAULT_PREVIEW,
            target_versions=DEFAULT_TARGETS,
            target_versions_json=json.dumps(DEFAULT_TARGETS),
        )


def test_create_enforces_run_ownership_and_active_status(tmp_path):
    async def scenario(factory):
        seed = await _seed(factory, thread="tab")
        other = await _seed(factory, thread="other")
        waiting = await _seed(factory, thread="wait", run_status="waiting_approval")
        cancelling = await _seed(factory, thread="cancel", run_status="cancelling")
        async with factory() as db:
            binding = _binding()
            base = {
                "run_id": seed["run_id"],
                "user_id": seed["user_id"],
                "message_id": seed["message_id"],
                "binding": binding,
                "now": _t(1),
            }

            async def _create_bad(**overrides):
                kwargs = {**base, **overrides}
                return await svc.create_runtime_approval(db, **kwargs)

            with pytest.raises(svc.ApprovalValidationError):
                await _create_bad(run_id="")
            with pytest.raises(svc.ApprovalNotFoundError):
                await _create_bad(run_id="missing-run")
            with pytest.raises(svc.ApprovalNotFoundError):
                await _create_bad(user_id="u2")
            with pytest.raises(svc.ApprovalOwnershipError):
                await _create_bad(message_id="missing-message")
            with pytest.raises(svc.ApprovalOwnershipError):
                await _create_bad(message_id=other["message_id"])
            with pytest.raises(svc.ApprovalOwnershipError):
                await _create_bad(novel_id="n-other")
            with pytest.raises(svc.ApprovalOwnershipError):
                await _create_bad(thread_key="other")
            with pytest.raises(svc.ApprovalOwnershipError):
                await _create_bad(session_id=other["session_id"])
            with pytest.raises(svc.ApprovalValidationError):
                await _create_bad(
                    binding=_binding(tool_call_id="expired", expires_at=_t(0))
                )

            bad_message = await repo.append_message(
                db,
                seed["session_id"],
                role="assistant",
                content="",
                run_id="another-run",
                user_id="u1",
            )
            with pytest.raises(svc.ApprovalOwnershipError):
                await _create_bad(message_id=bad_message.id)

            # 没有失败写入遗留审批/事件。
            assert await _count(db, AgentApproval) == 0
            assert await _events(db, seed["session_id"]) == []

            # waiting_approval / cancelling 仍是可用活跃态。
            for active_seed, call in ((waiting, "call-wait"), (cancelling, "call-cancel")):
                row = await svc.create_runtime_approval(
                    db,
                    run_id=active_seed["run_id"],
                    user_id=active_seed["user_id"],
                    message_id=active_seed["message_id"],
                    binding=_binding(tool_call_id=call),
                    now=_t(1),
                )
                assert row.status == "pending"
                assert row.run_id == active_seed["run_id"]

            # run 停止后不能新建审批。
            other_run = await db.get(AgentRun, other["run_id"])
            await repo.update_run_status(
                db, other["run_id"], status="cancelled", expected_status="running"
            )
            assert other_run.status == "cancelled"
            with pytest.raises(svc.ApprovalRunInactiveError):
                await svc.create_runtime_approval(
                    db,
                    run_id=other["run_id"],
                    user_id="u1",
                    message_id=other["message_id"],
                    binding=_binding(tool_call_id="call-inactive"),
                    now=_t(2),
                )
            await db.commit()

    _run(tmp_path, scenario)


# ── legacy 只读 ─────────────────────────────────────────────────────


def test_legacy_import_rows_are_read_only(tmp_path):
    async def scenario(factory):
        seed = await _seed(factory)
        async with factory() as db:
            await _legacy_row(
                db,
                row_id="legacy-approved",
                user_id="u1",
                novel_id="n1",
                thread_key="tab",
                session_id=seed["session_id"],
                message_id=seed["message_id"],
                status="approved",
            )
            await _legacy_row(
                db,
                row_id="legacy-pending",
                user_id="u1",
                novel_id="n1",
                thread_key="tab",
                session_id=seed["session_id"],
                message_id=seed["message_id"],
                status="pending",
            )
            await db.commit()
            replacement = _binding(tool_call_id="legacy-replacement")

            assert await svc.get_approval(db, "legacy-approved", user_id="u1") is not None
            assert await svc.get_approval(db, "legacy-approved", user_id="u2") is None
            listed = await svc.list_approvals(db, user_id="u1")
            assert {row.id for row in listed} == {"legacy-approved", "legacy-pending"}
            assert await svc.count_pending_approvals(db, user_id="u1") == 0
            backup = await svc.list_approvals_for_backup(db, user_id="u1")
            assert [row.id for row in backup] == ["legacy-approved"]
            replay = await svc.list_approvals_for_replay(db, user_id="u1")
            assert {row.id for row in replay} == {
                "legacy-approved",
                "legacy-pending",
            }

            for legacy_id in ("legacy-approved", "legacy-pending"):
                with pytest.raises(svc.LegacyApprovalReadOnlyError):
                    await svc.approve_approval(
                        db, legacy_id, user_id="u1", now=_t(2)
                    )
                with pytest.raises(svc.LegacyApprovalReadOnlyError):
                    await svc.deny_approval(db, legacy_id, user_id="u1", now=_t(2))
                with pytest.raises(svc.LegacyApprovalReadOnlyError):
                    await _validate(db, legacy_id, replacement, now=_t(2))
                with pytest.raises(svc.LegacyApprovalReadOnlyError):
                    await svc.supersede_approval(
                        db,
                        legacy_id,
                        replacement=replacement,
                        user_id="u1",
                        now=_t(2),
                    )

            assert await svc.expire_overdue_approvals(db, now=_t(200)) == ()
            assert await svc.expire_pending_for_restart(db, now=_t(200)) == ()
            assert await svc.cancel_pending_for_run(
                db, seed["run_id"], now=_t(200)
            ) == ()
            await db.commit()
            assert (await db.get(AgentApproval, "legacy-pending")).status == "pending"
            assert (await db.get(AgentApproval, "legacy-approved")).status == "approved"
            assert await _events(db, seed["session_id"]) == []

            # run 已停止时 legacy 仍然只读（不会被 settle 改状态）。
            await repo.update_run_status(
                db, seed["run_id"], status="cancelled", expected_status="running"
            )
            await db.commit()
            with pytest.raises(svc.LegacyApprovalReadOnlyError):
                await _validate(db, "legacy-pending", replacement, now=_t(3))
            assert (await db.get(AgentApproval, "legacy-pending")).status == "pending"

            audit = await svc.read_approval_audit(db, "legacy-approved")
            assert audit is not None
            assert audit.binding_valid is False
            assert "binding_incomplete" in audit.binding_problems

    _run(tmp_path, scenario)


# ── 批准 / 拒绝幂等 + 终态不可逆 ──────────────────────────────────


def test_approve_deny_idempotent_and_terminal_irreversible(tmp_path):
    async def scenario(factory):
        seed = await _seed(factory)
        base = _binding(tool_call_id="call-a")
        a_id = await _create(factory, seed, binding=base)
        async with factory() as db:
            result = await svc.approve_approval(db, a_id, user_id="u1", now=_t(2))
            assert result.applied is True
            assert result.outcome == svc.OUTCOME_APPLIED
            assert result.approval.status == "approved"
            assert result.approval.decided_by == "u1"
            assert result.approval.decided_at == _t(2)
            await db.commit()

        async with factory() as db:
            count_before = len(await _events(db, seed["session_id"]))
            again = await svc.approve_approval(db, a_id, user_id="u1", now=_t(3))
            assert again.applied is False
            assert again.outcome == svc.OUTCOME_ALREADY_PROCESSED
            assert again.approval.status == "approved"
            late_deny = await svc.deny_approval(db, a_id, user_id="u1", now=_t(3))
            assert late_deny.applied is False
            assert late_deny.outcome == svc.OUTCOME_ALREADY_PROCESSED
            assert late_deny.approval.status == "approved"
            assert len(await _events(db, seed["session_id"])) == count_before
            with pytest.raises(svc.ApprovalNotFoundError):
                await svc.approve_approval(db, a_id, user_id="u2", now=_t(3))
            # 审批服务不改 run/queue 状态（worker 后续负责）。
            run = await db.get(AgentRun, seed["run_id"])
            assert run.status == "running"
            assert await _count(db, AgentEvent, AgentEvent.type == "run.terminal") == 0

            check = await _validate(db, a_id, base, now=_t(4))
            assert check.allowed is True
            assert check.outcome == svc.EXECUTION_ALLOWED

        # 拒绝也幂等；之后不能再批准。
        b_id = await _create(factory, seed, binding=_binding(tool_call_id="call-b"), now=_t(5))
        async with factory() as db:
            denied = await svc.deny_approval(
                db, b_id, user_id="u1", now=_t(6), reason="不想改标题"
            )
            assert denied.applied is True
            assert denied.approval.status == "denied"
            assert denied.approval.decided_by == "u1"
            assert svc.MODEL_DENIED_TEXT == "这一步没有执行"
            await db.commit()
        async with factory() as db:
            decided_events = await _events(
                db, seed["session_id"], svc.EVENT_APPROVAL_DECIDED
            )
            b_events = [
                payload
                for _, payload, _ in decided_events
                if payload["approval_id"] == b_id
            ]
            assert len(b_events) == 1
            assert b_events[0]["action"] == "denied"
            assert b_events[0]["reason"] == "不想改标题"
            before = len(await _events(db, seed["session_id"]))
            again = await svc.deny_approval(db, b_id, user_id="u1", now=_t(7))
            assert again.applied is False
            assert again.outcome == svc.OUTCOME_ALREADY_PROCESSED
            late_approve = await svc.approve_approval(
                db, b_id, user_id="u1", now=_t(7)
            )
            assert late_approve.applied is False
            assert late_approve.approval.status == "denied"
            assert late_approve.outcome == svc.OUTCOME_ALREADY_PROCESSED
            assert len(await _events(db, seed["session_id"])) == before

        # 批准前已到期 → expired（不是 denied/approved），重复批准不再写。
        c_id = await _create(
            factory,
            seed,
            binding=_binding(tool_call_id="call-c", expires_at=_t(10)),
            now=_t(1),
        )
        async with factory() as db:
            result = await svc.approve_approval(db, c_id, user_id="u1", now=_t(11))
            assert result.applied is True
            assert result.outcome == svc.OUTCOME_EXPIRED
            assert result.approval.status == "expired"
            assert result.approval.decided_by == "system"
            await db.commit()
        async with factory() as db:
            all_events = await _events(db, seed["session_id"])
            c_decided = [
                payload
                for event_type, payload, _ in all_events
                if event_type == svc.EVENT_APPROVAL_DECIDED
                and payload["approval_id"] == c_id
            ]
            c_expired = [
                payload
                for event_type, payload, _ in all_events
                if event_type == svc.EVENT_APPROVAL_EXPIRED
                and payload["approval_id"] == c_id
            ]
            assert c_decided == []
            assert len(c_expired) == 1
            assert c_expired[0]["action"] == "expired"
            assert c_expired[0]["reason"] == "expired_at"
            assert c_expired[0]["previous_status"] == "pending"
            before = len(all_events)
            again = await svc.approve_approval(db, c_id, user_id="u1", now=_t(12))
            assert again.applied is False
            assert again.outcome == svc.OUTCOME_ALREADY_INVALIDATED
            assert again.approval.status == "expired"
            late_deny = await svc.deny_approval(db, c_id, user_id="u1", now=_t(12))
            assert late_deny.applied is False
            assert late_deny.approval.status == "expired"
            assert len(await _events(db, seed["session_id"])) == before

    _run(tmp_path, scenario)


# ── 绑定变化 → superseded + 新 pending ─────────────────────────────


def test_pending_binding_change_supersedes_and_appends_pending(tmp_path):
    async def scenario(factory):
        seed = await _seed(factory)
        changes = {
            "args": (
                _binding(tool_call_id="call-args-change"),
                _binding(
                    tool_call_id="call-args-change",
                    args={**DEFAULT_ARGS, "value": "更新后的标题"},
                    preview={"title": "修改标题", "detail": "改写成更新后的标题"},
                ),
            ),
            "targets": (
                _binding(tool_call_id="call-targets-change"),
                _binding(
                    tool_call_id="call-targets-change",
                    target_versions={"chapter:c1": 4},
                    preview={"title": "修改标题", "detail": "目标版本已变化"},
                ),
            ),
            "tool_policy": (
                _binding(tool_call_id="call-policy-change"),
                _binding(
                    tool_call_id="call-policy-change",
                    tool_policy_hash="tool-policy-v2",
                    preview={"title": "修改标题", "detail": "工具策略已变化"},
                ),
            ),
        }
        for kind, (old_binding, new_binding) in changes.items():
            old_id = await _create(factory, seed, binding=old_binding, now=_t(1))
            async with factory() as db:
                check = await _validate(
                    db,
                    old_id,
                    new_binding,
                    now=_t(2),
                    replacement=new_binding,
                )
                assert check.allowed is False, kind
                assert check.outcome == svc.EXECUTION_RECONFIRM_REQUIRED, kind
                assert check.reasons, kind
                expected_reason = {
                    "args": "args_hash_changed",
                    "targets": "target_versions_changed",
                    "tool_policy": "tool_policy_hash_changed",
                }[kind]
                assert expected_reason in check.reasons, kind
                old = await db.get(AgentApproval, old_id)
                assert old.status == "superseded", kind
                assert old.superseded_by_approval_id == check.replacement.id, kind
                assert old.superseded_at == _t(2), kind
                # 旧预览/旧绑定完整保留，不改写。
                assert old.binding_hash == old_binding.binding_hash, kind
                assert old.preview_hash == old_binding.preview_hash, kind
                assert old.preview_json == old_binding.preview_json, kind
                assert old.args_hash == old_binding.args_hash, kind
                assert old.target_versions_json == old_binding.target_versions_json
                new = check.replacement
                assert new.status == "pending", kind
                assert new.id != old.id, kind
                assert new.supersedes_approval_id == old_id, kind
                assert new.superseded_by_approval_id is None, kind
                assert new.run_id == old.run_id == seed["run_id"], kind
                assert new.binding_hash == new_binding.binding_hash, kind
                assert new.preview_hash == new_binding.preview_hash, kind
                assert new.preview_json == new_binding.preview_json, kind
                assert new.decided_at is None, kind
                assert (
                    await svc.count_pending_approvals(
                        db, user_id="u1", run_id=seed["run_id"]
                    )
                    >= 1
                )

                events = await _events(db, seed["session_id"])
                superseded = [
                    payload
                    for event_type, payload, _ in events
                    if event_type == svc.EVENT_APPROVAL_SUPERSEDED
                    and payload["approval_id"] == old_id
                ]
                created_new = [
                    payload
                    for event_type, payload, _ in events
                    if event_type == svc.EVENT_APPROVAL_CREATED
                    and payload["approval_id"] == new.id
                ]
                assert len(superseded) == 1, kind
                assert superseded[0]["status"] == "superseded", kind
                assert superseded[0]["previous_status"] == "pending", kind
                assert superseded[0]["superseded_by_approval_id"] == new.id, kind
                assert superseded[0]["supersedes_approval_id"] is None, kind
                assert len(created_new) == 1, kind
                assert created_new[0]["status"] == "pending", kind
                assert created_new[0]["supersedes_approval_id"] == old_id, kind
                assert created_new[0]["superseded_by_approval_id"] is None, kind
                # 新旧卡共存于同一 run。
                both = await svc.list_approvals_for_run(
                    db, seed["run_id"], user_id="u1"
                )
                assert {row.id for row in both} >= {old_id, new.id}, kind
                await db.commit()

                count_before = len(await _events(db, seed["session_id"]))
                late_approve = await svc.approve_approval(
                    db, old_id, user_id="u1", now=_t(3)
                )
                assert late_approve.applied is False, kind
                assert late_approve.outcome == svc.OUTCOME_ALREADY_INVALIDATED, kind
                assert late_approve.approval.status == "superseded", kind
                late_deny = await svc.deny_approval(
                    db, old_id, user_id="u1", now=_t(3)
                )
                assert late_deny.applied is False, kind
                assert late_deny.approval.status == "superseded", kind
                assert len(await _events(db, seed["session_id"])) == count_before

                # 重复复核旧卡：不再产生新卡/事件。
                approval_count_before = await _count(
                    db, AgentApproval, AgentApproval.run_id == seed["run_id"]
                )
                expired_check = await _validate(
                    db, old_id, new_binding, now=_t(4), replacement=new_binding
                )
                assert expired_check.allowed is False, kind
                assert expired_check.outcome == svc.EXECUTION_SUPERSEDED, kind
                assert (
                    await _count(
                        db, AgentApproval, AgentApproval.run_id == seed["run_id"]
                    )
                    == approval_count_before
                ), kind
                assert len(await _events(db, seed["session_id"])) == count_before
                await db.commit()

            # 新卡可以批准；旧卡仍是 superseded。
            async with factory() as db:
                approved = await svc.approve_approval(
                    db, new.id, user_id="u1", now=_t(5)
                )
                assert approved.applied is True, kind
                assert approved.approval.status == "approved", kind
                await db.commit()
            async with factory() as db:
                ok = await _validate(db, new.id, new_binding, now=_t(6))
                assert ok.allowed is True, kind
                assert ok.outcome == svc.EXECUTION_ALLOWED, kind
                old_again = await db.get(AgentApproval, old_id)
                assert old_again.status == "superseded", kind
                assert old_again.superseded_by_approval_id == new.id, kind
                assert old_again.superseded_at == _t(2), kind

    _run(tmp_path, scenario)


def test_approved_unexecuted_validation_failure_supersedes_without_restore(tmp_path):
    async def scenario(factory):
        seed = await _seed(factory)
        old_binding = _binding(tool_call_id="call-approved-change")
        old_id = await _create(factory, seed, binding=old_binding, now=_t(1))
        async with factory() as db:
            approved = await svc.approve_approval(
                db, old_id, user_id="u1", now=_t(2)
            )
            assert approved.approval.status == "approved"
            ok = await _validate(db, old_id, old_binding, now=_t(3))
            assert ok.allowed is True
            await db.commit()

        new_binding = _binding(
            tool_call_id="call-approved-change",
            target_versions={"chapter:c1": 7},
            preview={"title": "修改标题", "detail": "目标版本又变了"},
        )
        async with factory() as db:
            check = await _validate(
                db, old_id, new_binding, now=_t(4), replacement=new_binding
            )
            assert check.allowed is False
            assert check.outcome == svc.EXECUTION_RECONFIRM_REQUIRED
            assert "target_versions_changed" in check.reasons
            old = await db.get(AgentApproval, old_id)
            assert old.status == "superseded"
            assert old.superseded_at == _t(4)
            # 原批准决定的时间/决定者保留（审计），新终端时刻用 superseded_at。
            assert old.decided_by == "u1"
            assert old.decided_at == _t(2)
            assert old.superseded_by_approval_id == check.replacement.id
            new = check.replacement
            assert new.status == "pending"
            assert new.supersedes_approval_id == old_id
            superseded_events = await _events(
                db, seed["session_id"], svc.EVENT_APPROVAL_SUPERSEDED
            )
            assert len(superseded_events) == 1
            payload = superseded_events[0][1]
            assert payload["previous_status"] == "approved"
            assert payload["status"] == "superseded"
            assert payload["superseded_by_approval_id"] == new.id
            await db.commit()

            # 旧批准不可再执行/批准。
            before = len(await _events(db, seed["session_id"]))
            old_check = await _validate(
                db, old_id, new_binding, now=_t(5), replacement=new_binding
            )
            assert old_check.allowed is False
            assert old_check.outcome == svc.EXECUTION_SUPERSEDED
            again = await svc.approve_approval(
                db, old_id, user_id="u1", now=_t(5)
            )
            assert again.applied is False
            assert again.approval.status == "superseded"
            assert len(await _events(db, seed["session_id"])) == before

            # 新卡被拒绝也不会让旧卡恢复。
            denied = await svc.deny_approval(db, new.id, user_id="u1", now=_t(6))
            assert denied.approval.status == "denied"
            await db.commit()
        async with factory() as db:
            old = await db.get(AgentApproval, old_id)
            assert old.status == "superseded"
            assert old.superseded_by_approval_id == new.id
            check = await _validate(
                db, old_id, old_binding, now=_t(7), replacement=old_binding
            )
            assert check.allowed is False
            assert check.outcome == svc.EXECUTION_SUPERSEDED
            # 新卡过期/被拒绝后，旧卡仍不可批准。
            late = await svc.approve_approval(db, old_id, user_id="u1", now=_t(7))
            assert late.applied is False
            assert late.approval.status == "superseded"

        # 无 replacement 的复核失败：旧卡立即 superseded（不可再批准），
        # 之后用 supersedes_approval_id 补新 pending 并补上旧→新关联。
        second_old_binding = _binding(tool_call_id="call-no-replacement")
        second_old_id = await _create(
            factory, seed, binding=second_old_binding, now=_t(8)
        )
        async with factory() as db:
            approved = await svc.approve_approval(
                db, second_old_id, user_id="u1", now=_t(9)
            )
            assert approved.approval.status == "approved"
            await db.commit()
        changed = _binding(
            tool_call_id="call-no-replacement",
            args={**DEFAULT_ARGS, "value": "无 replacement 的变更"},
            preview={"title": "修改标题", "detail": "参数变了"},
        )
        async with factory() as db:
            check = await _validate(db, second_old_id, changed, now=_t(10))
            assert check.allowed is False
            assert check.outcome == svc.EXECUTION_RECONFIRM_REQUIRED
            assert check.replacement is None
            old = await db.get(AgentApproval, second_old_id)
            assert old.status == "superseded"
            assert old.superseded_by_approval_id is None
            await db.commit()
        async with factory() as db:
            replacement = await svc.create_runtime_approval(
                db,
                run_id=seed["run_id"],
                user_id="u1",
                message_id=seed["message_id"],
                binding=changed,
                now=_t(11),
                supersedes_approval_id=second_old_id,
            )
            await db.commit()
            old = await db.get(AgentApproval, second_old_id)
            assert old.status == "superseded"
            assert old.superseded_by_approval_id == replacement.id
        async with factory() as db:
            created_events = await _events(
                db, seed["session_id"], svc.EVENT_APPROVAL_CREATED
            )
            new_events = [
                payload
                for _, payload, _ in created_events
                if payload["approval_id"] == replacement.id
            ]
            assert len(new_events) == 1
            assert new_events[0]["supersedes_approval_id"] == second_old_id
            old_event_count = len(
                [
                    payload
                    for _, payload, _ in await _events(
                        db, seed["session_id"], svc.EVENT_APPROVAL_SUPERSEDED
                    )
                    if payload["approval_id"] == second_old_id
                ]
            )
            assert old_event_count == 1

    _run(tmp_path, scenario)


def test_supersede_helper_is_idempotent_and_requires_changed_binding(tmp_path):
    async def scenario(factory):
        seed = await _seed(factory)
        old_binding = _binding(tool_call_id="call-supersede")
        old_id = await _create(factory, seed, binding=old_binding, now=_t(1))
        changed = _binding(
            tool_call_id="call-supersede",
            args={**DEFAULT_ARGS, "value": "直接替换"},
            preview={"title": "修改标题", "detail": "直接替换的新预览"},
        )
        async with factory() as db:
            with pytest.raises(svc.ApprovalValidationError):
                await svc.supersede_approval(
                    db,
                    old_id,
                    replacement=old_binding,
                    user_id="u1",
                    now=_t(2),
                )
            assert (await db.get(AgentApproval, old_id)).status == "pending"
            result = await svc.supersede_approval(
                db,
                old_id,
                replacement=changed,
                user_id="u1",
                now=_t(2),
                reason="binding_changed",
                change_reasons=("args_hash_changed",),
            )
            assert result.applied is True
            assert result.outcome == svc.OUTCOME_SUPERSEDED
            assert result.approval.status == "superseded"
            new = result.replacement
            assert new is not None and new.status == "pending"
            assert new.supersedes_approval_id == old_id
            assert result.approval.superseded_by_approval_id == new.id
            await db.commit()

            before = len(await _events(db, seed["session_id"]))
            repeated = await svc.supersede_approval(
                db,
                old_id,
                replacement=changed,
                user_id="u1",
                now=_t(3),
                reason="binding_changed",
            )
            assert repeated.applied is False
            assert repeated.outcome == svc.OUTCOME_ALREADY_INVALIDATED
            assert repeated.replacement is not None
            assert repeated.replacement.id == new.id
            assert repeated.approval.status == "superseded"
            assert repeated.approval.superseded_by_approval_id == new.id
            assert len(await _events(db, seed["session_id"])) == before
            assert await _count(
                db, AgentApproval, AgentApproval.run_id == seed["run_id"]
            ) == 2

            # 没有独立撤销入口/事件。
            assert not hasattr(svc, "revoke_approval")
            assert not hasattr(svc, "revoke_current_authorization")
            assert not hasattr(svc, "EVENT_APPROVAL_REVOKED")

    _run(tmp_path, scenario)


# ── expired / cancelled / superseded 区分 + run 停止/重启/扫描 ────


def test_expired_cancelled_superseded_are_distinct(tmp_path):
    async def scenario(factory):
        seed_a = await _seed(factory, thread="ta")
        seed_b = await _seed(factory, thread="tb")
        seed_c = await _seed(factory, thread="tc")
        seed_d = await _seed(factory, thread="td")
        seed_e = await _seed(factory, thread="te")
        seed_f = await _seed(factory, thread="tf")

        # A: 时间到期（pending）。
        a_binding = _binding(tool_call_id="call-a", expires_at=_t(10))
        a_id = await _create(factory, seed_a, binding=a_binding, now=_t(1))
        # B: run 被停止 → cancelled（辅助）。
        b_binding = _binding(tool_call_id="call-b")
        b_id = await _create(factory, seed_b, binding=b_binding, now=_t(1))
        # C: 绑定变化 → superseded（然后新卡被拒绝）。
        c_binding = _binding(tool_call_id="call-c")
        c_id = await _create(factory, seed_c, binding=c_binding, now=_t(1))
        # D: 重启后未决 → expired（即使 expires_at 未到）。
        d_binding = _binding(tool_call_id="call-d", expires_at=_t(500))
        d_id = await _create(factory, seed_d, binding=d_binding, now=_t(1))
        # E: run 已被置 cancelled，validate 时区分 cancelled。
        e_binding = _binding(tool_call_id="call-e")
        e_id = await _create(factory, seed_e, binding=e_binding, now=_t(1))
        # F: 已批准未执行，到期扫描 → expired。
        f_binding = _binding(tool_call_id="call-f", expires_at=_t(20))
        f_id = await _create(factory, seed_f, binding=f_binding, now=_t(1))

        async with factory() as db:
            # A: expire scan only hits overdue pending.
            changed = await svc.expire_overdue_approvals(
                db, now=_t(11), user_id="u1"
            )
            assert [row.id for row in changed] == [a_id]
            a = await db.get(AgentApproval, a_id)
            assert a.status == "expired"
            assert a.decided_by == "system"
            assert await svc.expire_overdue_approvals(db, now=_t(12)) == ()
            await db.commit()

        async with factory() as db:
            a_check = await _validate(db, a_id, a_binding, now=_t(13))
            assert a_check.allowed is False
            assert a_check.outcome == svc.EXECUTION_EXPIRED
            a_events = await _events(
                db, seed_a["session_id"], svc.EVENT_APPROVAL_EXPIRED
            )
            assert len(a_events) == 1
            assert a_events[0][1]["previous_status"] == "pending"
            assert a_events[0][1]["reason"] == "expired_at"

            # B: cancel helper.
            cancelled = await svc.cancel_pending_for_run(
                db, seed_b["run_id"], reason="user_stop", now=_t(12)
            )
            assert [row.id for row in cancelled] == [b_id]
            b = await db.get(AgentApproval, b_id)
            assert b.status == "cancelled"
            assert b.decided_by == "system"
            b_check = await _validate(db, b_id, b_binding, now=_t(13))
            assert b_check.allowed is False
            assert b_check.outcome == svc.EXECUTION_CANCELLED
            b_events = await _events(
                db, seed_b["session_id"], svc.EVENT_APPROVAL_CANCELLED
            )
            assert len(b_events) == 1
            assert b_events[0][1]["previous_status"] == "pending"
            assert b_events[0][1]["reason"] == "user_stop"
            await db.commit()

        async with factory() as db:
            # C: binding change -> superseded new pending, then new denied.
            c_new_binding = _binding(
                tool_call_id="call-c",
                args={**DEFAULT_ARGS, "value": "C 的新值"},
                preview={"title": "C 新预览"},
            )
            c_check = await _validate(
                db, c_id, c_new_binding, now=_t(13), replacement=c_new_binding
            )
            assert c_check.allowed is False
            assert c_check.outcome == svc.EXECUTION_RECONFIRM_REQUIRED
            c_new = c_check.replacement
            assert c_new is not None
            assert c_new.status == "pending"
            assert (await db.get(AgentApproval, c_id)).status == "superseded"
            await db.commit()
        async with factory() as db:
            denied = await svc.deny_approval(db, c_new.id, user_id="u1", now=_t(14))
            assert denied.approval.status == "denied"
            await db.commit()
        async with factory() as db:
            c_old = await db.get(AgentApproval, c_id)
            assert c_old.status == "superseded"
            assert c_old.superseded_by_approval_id == c_new.id
            c_check = await _validate(db, c_id, c_binding, now=_t(15))
            assert c_check.allowed is False
            assert c_check.outcome == svc.EXECUTION_SUPERSEDED
            c_new_check = await _validate(db, c_new.id, c_new_binding, now=_t(15))
            assert c_new_check.allowed is False
            assert c_new_check.outcome == svc.EXECUTION_DENIED
            c_superseded_events = await _events(
                db, seed_c["session_id"], svc.EVENT_APPROVAL_SUPERSEDED
            )
            assert len(c_superseded_events) == 1
            assert c_superseded_events[0][1]["previous_status"] == "pending"
            assert (
                c_superseded_events[0][1]["superseded_by_approval_id"]
                == c_new.id
            )
            await db.commit()

        async with factory() as db:
            # D: restart helper expires pending even before expires_at.
            restart = await svc.expire_pending_for_restart(
                db, now=_t(2), user_id="u1", run_id=seed_d["run_id"]
            )
            assert [row.id for row in restart] == [d_id]
            d = await db.get(AgentApproval, d_id)
            assert d.status == "expired"
            assert d.decided_by == "system"
            assert (
                await svc.expire_pending_for_restart(
                    db, now=_t(3), run_id=seed_d["run_id"]
                )
                == ()
            )
            d_validate = await _validate(db, d_id, d_binding, now=_t(4))
            assert d_validate.allowed is False
            assert d_validate.outcome == svc.EXECUTION_EXPIRED
            d_events = await _events(
                db, seed_d["session_id"], svc.EVENT_APPROVAL_EXPIRED
            )
            assert len(d_events) == 1
            assert d_events[0][1]["reason"] == "app_restart"
            late = await svc.approve_approval(db, d_id, user_id="u1", now=_t(5))
            assert late.applied is False
            assert late.approval.status == "expired"
            await db.commit()

        async with factory() as db:
            # E: run cancelled before validate -> approval cancelled.
            await repo.update_run_status(
                db, seed_e["run_id"], status="cancelled", expected_status="running"
            )
            await db.flush()
            e_check = await _validate(db, e_id, e_binding, now=_t(13))
            assert e_check.allowed is False
            assert e_check.outcome == svc.EXECUTION_CANCELLED
            e = await db.get(AgentApproval, e_id)
            assert e.status == "cancelled"
            e_events = await _events(
                db, seed_e["session_id"], svc.EVENT_APPROVAL_CANCELLED
            )
            assert len(e_events) == 1
            assert e_events[0][1]["reason"] == "run_not_active"
            await db.commit()

        async with factory() as db:
            # F: approved then overdue -> scan (approved statuses) expires it.
            approved = await svc.approve_approval(db, f_id, user_id="u1", now=_t(2))
            assert approved.approval.status == "approved"
            await db.commit()
        async with factory() as db:
            expired_approved = await svc.expire_overdue_approvals(
                db, now=_t(21), user_id="u1", statuses=("approved",)
            )
            assert [row.id for row in expired_approved] == [f_id]
            f = await db.get(AgentApproval, f_id)
            assert f.status == "expired"
            assert f.decided_by == "u1"
            f_check = await _validate(db, f_id, f_binding, now=_t(22))
            assert f_check.allowed is False
            assert f_check.outcome == svc.EXECUTION_EXPIRED
            await db.commit()

        # 事件类型不同，不能混用。
        assert svc.EVENT_APPROVAL_EXPIRED == "approval.expired"
        assert svc.EVENT_APPROVAL_CANCELLED == "approval.cancelled"
        assert svc.EVENT_APPROVAL_SUPERSEDED == "approval.superseded"

    _run(tmp_path, scenario)


def test_validate_pending_without_change_is_not_allowed(tmp_path):
    async def scenario(factory):
        seed = await _seed(factory)
        binding = _binding()
        approval_id = await _create(factory, seed, binding=binding, now=_t(1))
        async with factory() as db:
            before = await _count(db, AgentApproval)
            check = await _validate(db, approval_id, binding, now=_t(2))
            assert check.allowed is False
            assert check.outcome == svc.EXECUTION_NOT_APPROVED
            assert check.approval.status == "pending"
            assert await _count(db, AgentApproval) == before
            assert len(await _events(db, seed["session_id"])) == 1

    _run(tmp_path, scenario)


def test_approve_rechecks_binding_and_supersedes_when_changed(tmp_path):
    async def scenario(factory):
        seed = await _seed(factory)
        old_binding = _binding(tool_call_id="call-approve-recheck")
        old_id = await _create(factory, seed, binding=old_binding, now=_t(1))
        changed = _binding(
            tool_call_id="call-approve-recheck",
            args={**DEFAULT_ARGS, "value": "批准时发现参数变了"},
            preview={"title": "修改标题", "detail": "批准时复核失败的新预览"},
        )
        async with factory() as db:
            result = await svc.approve_approval(
                db,
                old_id,
                user_id="u1",
                now=_t(2),
                args_hash=changed.args_hash,
                target_versions=changed.target_versions_json,
                tool_policy_hash=changed.tool_policy_hash,
                replacement=changed,
            )
            assert result.applied is True
            assert result.outcome == svc.OUTCOME_RECONFIRM_REQUIRED
            assert result.approval.status == "superseded"
            new = result.replacement
            assert new is not None
            assert new.status == "pending"
            assert new.supersedes_approval_id == old_id
            assert result.approval.superseded_by_approval_id == new.id
            decided = await _events(
                db, seed["session_id"], svc.EVENT_APPROVAL_DECIDED
            )
            assert decided == []
            await db.commit()

        async with factory() as db:
            approved = await svc.approve_approval(
                db,
                new.id,
                user_id="u1",
                now=_t(3),
                args_hash=changed.args_hash,
                target_versions=changed.target_versions_json,
                tool_policy_hash=changed.tool_policy_hash,
                replacement=changed,
            )
            assert approved.applied is True
            assert approved.outcome == svc.OUTCOME_APPLIED
            assert approved.approval.status == "approved"
            old_again = await svc.approve_approval(
                db, old_id, user_id="u1", now=_t(4)
            )
            assert old_again.applied is False
            assert old_again.approval.status == "superseded"
            await db.commit()

        # 批准时复核失败但未给 replacement：旧卡仍必须失效（fail closed）。
        old2_id = await _create(
            factory,
            seed,
            binding=_binding(tool_call_id="call-approve-recheck-2"),
            now=_t(5),
        )
        changed2 = _binding(
            tool_call_id="call-approve-recheck-2",
            target_versions={"chapter:c1": 9},
            preview={"title": "修改标题", "detail": "目标版本变了"},
        )
        async with factory() as db:
            result = await svc.approve_approval(
                db,
                old2_id,
                user_id="u1",
                now=_t(6),
                args_hash=changed2.args_hash,
                target_versions=changed2.target_versions_json,
                tool_policy_hash=changed2.tool_policy_hash,
            )
            assert result.applied is True
            assert result.outcome == svc.OUTCOME_RECONFIRM_REQUIRED
            assert result.replacement is None
            assert result.approval.status == "superseded"
            superseded_events = await _events(
                db, seed["session_id"], svc.EVENT_APPROVAL_SUPERSEDED
            )
            payload = next(
                item[1]
                for item in superseded_events
                if item[1]["approval_id"] == old2_id
            )
            assert "target_versions_changed" in payload["changed"]
            assert (await db.get(AgentApproval, old2_id)).status == "superseded"
            await db.commit()

    _run(tmp_path, scenario)


# ── 运行中切档不改已绑定快照 / human_only 不跳过 ─────────────────


def test_runtime_tier_change_does_not_alter_bound_snapshot(tmp_path):
    async def scenario(factory):
        policy = {"tier": "confirm_each", "features": ["chapter_write"]}
        seed = await _seed(factory, policy=policy)
        binding = _binding(tool_call_id="call-floor", human_only=True)
        approval_id = await _create(factory, seed, binding=binding, now=_t(1))
        async with factory() as db:
            # run 启动时档位 confirm_each；作者运行中把书级档位切到 allow_book。
            db.add(
                AgentBookGrant(
                    user_id="u1",
                    novel_id="n1",
                    tier="confirm_each",
                    updated_at=_t(0),
                )
            )
            await db.flush()
            grant = await db.get(AgentBookGrant, ("u1", "n1"))
            assert grant.tier == "confirm_each"
            grant.tier = "allow_book"
            await db.commit()

        async with factory() as db:
            approval = await db.get(AgentApproval, approval_id)
            run = await db.get(AgentRun, seed["run_id"])
            assert approval.binding_hash == binding.binding_hash
            assert approval.human_only is True
            assert approval.args_hash == binding.args_hash
            assert approval.preview_hash == binding.preview_hash
            assert approval.target_versions_json == binding.target_versions_json
            assert approval.tool_policy_hash == binding.tool_policy_hash
            assert json.loads(run.policy_snapshot_json) == policy
            assert run.status == "running"
            assert (await db.get(AgentBookGrant, ("u1", "n1"))).tier == "allow_book"
            # 切档不等于批准：待批准硬地板卡仍不可执行。
            check = await _validate(db, approval_id, binding, now=_t(2))
            assert check.allowed is False
            assert check.outcome == svc.EXECUTION_NOT_APPROVED
            # 硬地板步骤必须人工批准自己的卡。
            approved = await svc.approve_approval(
                db, approval_id, user_id="u1", now=_t(3)
            )
            assert approved.approval.status == "approved"
            ok = await _validate(db, approval_id, binding, now=_t(4))
            assert ok.allowed is True
            audit = await svc.read_approval_audit(db, approval_id)
            assert audit.policy_snapshot == policy
            assert audit.model_snapshot == DEFAULT_MODEL_SNAPSHOT
            assert audit.binding_valid is True
            await db.commit()

        # 运行中工具策略元数据变化仍须重新确认（即使 allow_book 已生效）。
        changed = _binding(
            tool_call_id="call-floor",
            tool_policy_hash="tool-policy-v2",
            human_only=True,
            preview={"title": "硬地板操作", "detail": "工具策略元数据已变化"},
        )
        async with factory() as db:
            check = await _validate(
                db, approval_id, changed, now=_t(5), replacement=changed
            )
            assert check.allowed is False
            assert check.outcome == svc.EXECUTION_RECONFIRM_REQUIRED
            assert "tool_policy_hash_changed" in check.reasons
            old = await db.get(AgentApproval, approval_id)
            assert old.status == "superseded"
            assert old.human_only is True
            assert check.replacement.status == "pending"
            assert check.replacement.human_only is True
            assert json.loads(
                (await db.get(AgentRun, seed["run_id"])).policy_snapshot_json
            ) == policy
            await db.commit()

    _run(tmp_path, scenario)


# ── 查询 / 清理 / 备份回放边界 ─────────────────────────────────────


def test_queries_cleanup_and_backup_boundaries_include_legacy(tmp_path):
    async def scenario(factory):
        seed1 = await _seed(factory, thread="t1")
        seed2 = await _seed(factory, user="u1", novel="n2", thread="t2")
        seed3 = await _seed(factory, user="u2", novel="n1", thread="t1")

        a1 = await _create(
            factory, seed1, binding=_binding(tool_call_id="call-a1"), now=_t(1)
        )
        a2 = await _create(
            factory, seed1, binding=_binding(tool_call_id="call-a2"), now=_t(2)
        )
        c = await _create(
            factory, seed2, binding=_binding(tool_call_id="call-c"), now=_t(1)
        )
        d = await _create(
            factory, seed3, binding=_binding(tool_call_id="call-d"), now=_t(1)
        )
        async with factory() as db:
            approved = await svc.approve_approval(db, a2, user_id="u1", now=_t(3))
            assert approved.approval.status == "approved"
            await db.commit()
            await _legacy_row(
                db,
                row_id="legacy-l1",
                user_id="u1",
                novel_id="n1",
                thread_key="t1",
                session_id=seed1["session_id"],
                message_id=seed1["message_id"],
                status="expired",
            )
            # 归属按 message_id 命中（session_id 故意不是该会话）。
            await _legacy_row(
                db,
                row_id="legacy-l2",
                user_id="u1",
                novel_id="n1",
                thread_key="t1",
                session_id="elsewhere-session",
                message_id=seed1["message_id"],
                status="denied",
            )
            await _legacy_row(
                db,
                row_id="legacy-l3",
                user_id="u1",
                novel_id="n2",
                thread_key="t2",
                session_id=seed2["session_id"],
                message_id=seed2["message_id"],
                status="expired",
            )
            await _legacy_row(
                db,
                row_id="legacy-l4",
                user_id="u2",
                novel_id="n1",
                thread_key="t1",
                session_id=seed3["session_id"],
                message_id=seed3["message_id"],
                status="expired",
            )
            await db.commit()

        async with factory() as db:
            by_run = await svc.list_approvals_for_run(
                db, seed1["run_id"], user_id="u1"
            )
            assert {row.id for row in by_run} == {a1, a2}
            by_session = await svc.list_approvals_for_session(
                db, seed1["session_id"], user_id="u1"
            )
            assert {row.id for row in by_session} == {
                a1,
                a2,
                "legacy-l1",
                "legacy-l2",
            }
            by_status = await svc.list_approvals(
                db, user_id="u1", status="pending"
            )
            assert {row.id for row in by_status} == {a1, c}
            assert await svc.count_pending_approvals(db, user_id="u1") == 2
            assert await svc.count_pending_approvals(
                db, user_id="u1", run_id=seed1["run_id"]
            ) == 1
            assert {
                row.id
                for row in await svc.list_approvals(
                    db, user_id="u1", origin=svc.ORIGIN_LEGACY_IMPORT
                )
            } == {"legacy-l1", "legacy-l2", "legacy-l3"}
            backup = await svc.list_approvals_for_backup(db, user_id="u1")
            assert {row.id for row in backup} == {
                a2,
                "legacy-l1",
                "legacy-l2",
                "legacy-l3",
            }
            assert all(row.status != "pending" for row in backup)
            assert svc.BACKUP_INCLUDES_PENDING_APPROVALS is False
            assert svc.SINGLE_BOOK_DELIVERY_INCLUDES_APPROVALS is False
            assert {
                row.id for row in await svc.list_approvals_for_replay(
                    db, user_id="u2"
                )
            } == {d, "legacy-l4"}
            assert await svc.get_approval(db, a1, user_id="u2") is None
            assert await _validate(
                db, a1, _binding(tool_call_id="call-a1"), now=_t(4)
            )

            # 按书清理：legacy run_id 为空的行也要被命中。
            removed_book = await svc.delete_approvals_for_book(
                db, "n2", user_id="u1"
            )
            assert removed_book == 2
            assert await svc.list_approvals(
                db, user_id="u1", novel_id="n2"
            ) == []
            assert await svc.delete_approvals_for_book(
                db, "n2", user_id="u1"
            ) == 0
            assert {
                row.id for row in await svc.list_approvals_for_backup(
                    db, user_id="u1"
                )
            } == {a2, "legacy-l1", "legacy-l2"}

            # 按会话清理：session_id + message_id 双归属命中。
            removed_session = await svc.delete_approvals_for_session(
                db, seed1["session_id"], user_id="u1"
            )
            assert removed_session == 4
            assert await svc.list_approvals_for_session(
                db, seed1["session_id"], user_id="u1"
            ) == []
            assert await svc.list_approvals(
                db, user_id="u1", message_id=seed1["message_id"]
            ) == []
            assert await svc.delete_approvals_for_session(
                db, seed1["session_id"], user_id="u1"
            ) == 0
            await db.commit()

        async with factory() as db:
            # 按线程清理。
            removed_thread = await svc.delete_approvals_for_thread(
                db, user_id="u2", novel_id="n1", thread_key="t1"
            )
            assert removed_thread == 2
            assert await svc.list_approvals(db, user_id="u2") == []
            # 账号级清理（补一条 legacy，确认按 user 清理而非 run_id）。
            await _legacy_row(
                db,
                row_id="legacy-account",
                user_id="u1",
                novel_id="n1",
                thread_key="t1",
                session_id="old-session",
                message_id="old-message",
                status="expired",
            )
            await db.flush()
            removed_account = await svc.delete_approvals_for_account(
                db, user_id="u1"
            )
            assert removed_account == 1
            assert await svc.list_approvals(db, user_id="u1") == []
            assert await svc.delete_approvals_for_account(
                db, user_id="u1"
            ) == 0
            await db.commit()

    _run(tmp_path, scenario)


def test_interaction_module_not_imported_as_approval_and_no_waiting_state_change(tmp_path):
    """服务边界：approval 服务与 interaction 的 pending 语义不能混用。"""

    async def scenario(factory):
        seed = await _seed(factory, run_status="waiting_approval")
        async with factory() as db:
            approval_row = await svc.create_runtime_approval(
                db,
                run_id=seed["run_id"],
                user_id="u1",
                message_id=seed["message_id"],
                binding=_binding(),
                now=_t(1),
            )
            await db.commit()
            approval_id = approval_row.id
        async with factory() as db:
            assert (await db.get(AgentRun, seed["run_id"])).status == "waiting_approval"
            result = await svc.approve_approval(db, approval_id, user_id="u1", now=_t(2))
            assert result.approval.status == "approved"
            # 不负责把 waiting_approval 推进/切回 running；worker 后续处理。
            assert (await db.get(AgentRun, seed["run_id"])).status == "waiting_approval"
            await db.commit()
        # interaction 服务未注册审批事件/状态常量，二者不混用。
        assert not hasattr(interaction_svc, "EVENT_APPROVAL_CREATED")
        assert not hasattr(queue_svc, "ALLOWED_APPROVAL_TRANSITIONS")

    _run(tmp_path, scenario)
