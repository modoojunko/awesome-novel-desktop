"""c-agent-runtime-sqlite 1.10: agent_backup_bindings 幂等映射/重映射测试。"""

import asyncio
from datetime import datetime

import pytest
from sqlalchemy import delete, event, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import models  # noqa: F401 —— 注册 Base.metadata 全部表
from assistant import agent_backup_binding_service as svc
from assistant import agent_repository as repo
from db import Base
from models.agent_runtime import (
    AgentApproval,
    AgentArtifact,
    AgentBackupBinding,
    AgentInteraction,
    AgentSession,
    AgentThread,
)
from models.project import Novel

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


def _run(tmp_path, scenario, name="agent_backup_bindings.db"):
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


def _t(second: int = 0, minute: int = 0) -> datetime:
    return datetime(2026, 1, 1, 12, minute, second)


def _novel(novel_id: str, user_id: str = "u1") -> Novel:
    return Novel(
        id=novel_id,
        user_id=user_id,
        name=f"Book {novel_id}",
        slug=f"slug-{novel_id}-{user_id}",
        root_path=f"/tmp/book-{novel_id}-{user_id}",
    )


async def _count(db, model) -> int:
    return int((await db.scalar(select(func.count()).select_from(model))) or 0)


async def _seed_novels(factory, *novels: tuple[str, str]) -> None:
    async with factory() as db:
        for novel_id, user_id in novels:
            db.add(_novel(novel_id, user_id))
        await db.commit()


# ── origin / kind 校验 ─────────────────────────────────────────────


def test_origin_generation_and_kind_whitelist():
    first = svc.new_backup_origin_id()
    second = svc.new_backup_origin_id()
    assert first != second
    assert first.startswith(svc.BACKUP_ORIGIN_PREFIX)
    assert len(first) <= svc.MAX_BACKUP_ORIGIN_LEN
    assert svc.validate_backup_origin_id(first) == first
    assert svc.validate_backup_origin_id("origin-1") == "origin-1"

    for bad in ("", " ", "a" * 65, " x", "x ", "x\ny"):
        with pytest.raises(svc.BackupBindingValidationError):
            svc.validate_backup_origin_id(bad)

    for required in (
        "novel",
        "thread",
        "session",
        "message",
        "artifact",
        "approval",
        "interaction",
    ):
        assert required in svc.BINDING_KINDS
    assert svc.validate_binding_kind("message") == "message"
    with pytest.raises(svc.BackupBindingValidationError):
        svc.validate_binding_kind("run")
    with pytest.raises(svc.BackupBindingValidationError):
        svc.validate_binding_kind(None)

    one = svc.thread_binding_source_id("src-book-1", "tab")
    two = svc.thread_binding_source_id("src-book-2", "tab")
    assert one != two
    assert one.endswith(":tab")
    with pytest.raises(svc.BackupBindingValidationError):
        svc.thread_binding_source_id("src-book-1", "")


# ── 幂等注册 / 冲突 / 旧空 target 补全 ─────────────────────────────


async def _register_scenario(factory):
    origin = "origin-a"
    async with factory() as db:
        first = await svc.register_binding(
            db,
            backup_origin_id=origin,
            kind=svc.KIND_MESSAGE,
            source_id="m-src",
            target_id="m-target",
            user_id="u1",
            novel_id="n1",
        )
        assert first.created is True
        assert first.outcome == "created"
        assert first.target_id == "m-target"

        again = await svc.register_binding(
            db,
            backup_origin_id=origin,
            kind=svc.KIND_MESSAGE,
            source_id="m-src",
            target_id="m-target",
            user_id="u1",
            novel_id="n1",
        )
        assert again.created is False
        assert again.outcome == "already_bound"
        assert again.binding.id == first.binding.id
        assert await _count(db, AgentBackupBinding) == 1

        with pytest.raises(svc.BackupBindingConflictError):
            await svc.register_binding(
                db,
                backup_origin_id=origin,
                kind=svc.KIND_MESSAGE,
                source_id="m-src",
                target_id="other-target",
                user_id="u1",
                novel_id="n1",
            )
        assert await _count(db, AgentBackupBinding) == 1

        # 类别 / origin 不同是独立身份。
        other_kind = await svc.register_binding(
            db,
            backup_origin_id=origin,
            kind=svc.KIND_SESSION,
            source_id="m-src",
            target_id="s-target",
            user_id="u1",
            novel_id="n1",
        )
        other_origin = await svc.register_binding(
            db,
            backup_origin_id="origin-b",
            kind=svc.KIND_MESSAGE,
            source_id="m-src",
            target_id="m-target-2",
            user_id="u1",
            novel_id="n1",
        )
        assert other_kind.created and other_origin.created
        assert await _count(db, AgentBackupBinding) == 3

        # 同身份被别的账号/别的目标书占用：明确冲突且不泄漏/不改行。
        with pytest.raises(svc.BackupBindingOwnershipError):
            await svc.register_binding(
                db,
                backup_origin_id=origin,
                kind=svc.KIND_MESSAGE,
                source_id="m-src",
                target_id="m-target",
                user_id="u2",
                novel_id="n1",
            )
        with pytest.raises(svc.BackupBindingOwnershipError):
            await svc.register_binding(
                db,
                backup_origin_id=origin,
                kind=svc.KIND_MESSAGE,
                source_id="m-src",
                target_id="m-target",
                user_id="u1",
                novel_id="n2",
            )
        assert await _count(db, AgentBackupBinding) == 3

        with pytest.raises(svc.BackupBindingValidationError):
            await svc.register_binding(
                db,
                backup_origin_id=origin,
                kind="run",
                source_id="x",
                target_id="y",
                user_id="u1",
                novel_id="n1",
            )
        with pytest.raises(svc.BackupBindingValidationError):
            await svc.register_binding(
                db,
                backup_origin_id=origin,
                kind=svc.KIND_MESSAGE,
                source_id="",
                target_id="y",
                user_id="u1",
                novel_id="n1",
            )
        with pytest.raises(svc.BackupBindingValidationError):
            await svc.register_binding(
                db,
                backup_origin_id=origin,
                kind=svc.KIND_MESSAGE,
                source_id="x",
                target_id="",
                user_id="u1",
                novel_id="n1",
            )
        await db.commit()

    # 历史占位行 target_id 为 NULL：同归属允许补全一次。
    async with factory() as db:
        db.add(
            AgentBackupBinding(
                id="legacy-null",
                backup_origin_id=origin,
                user_id="u1",
                novel_id="n1",
                kind=svc.KIND_ARTIFACT,
                source_id="a-src",
                target_id=None,
            )
        )
        await db.commit()

    async with factory() as db:
        assert (
            await svc.resolve_target_id(
                db,
                backup_origin_id=origin,
                kind=svc.KIND_ARTIFACT,
                source_id="a-src",
                user_id="u1",
                novel_id="n1",
            )
            is None
        )
        filled = await svc.register_binding(
            db,
            backup_origin_id=origin,
            kind=svc.KIND_ARTIFACT,
            source_id="a-src",
            target_id="a-target",
            user_id="u1",
            novel_id="n1",
        )
        assert filled.created is False
        assert filled.completed is True
        assert filled.outcome == "completed"
        assert filled.target_id == "a-target"
        again = await svc.register_binding(
            db,
            backup_origin_id=origin,
            kind=svc.KIND_ARTIFACT,
            source_id="a-src",
            target_id="a-target",
            user_id="u1",
            novel_id="n1",
        )
        assert again.completed is False
        assert again.outcome == "already_bound"
        with pytest.raises(svc.BackupBindingConflictError):
            await svc.register_binding(
                db,
                backup_origin_id=origin,
                kind=svc.KIND_ARTIFACT,
                source_id="a-src",
                target_id="a-target-other",
                user_id="u1",
                novel_id="n1",
            )
        await db.commit()


def test_register_binding_idempotent_conflict_and_null_target_completion(tmp_path):
    _run(tmp_path, _register_scenario, "register.db")


# ── 失败回滚后重试 / 重复恢复 ──────────────────────────────────────


async def _rollback_retry_scenario(factory):
    await _seed_novels(factory, ("n1", "u1"))
    origin = "origin-rollback"

    async with factory() as db:
        thread = await svc.resolve_target_thread(
            db,
            backup_origin_id=origin,
            user_id="u1",
            source_novel_id="src-n1",
            novel_id="n1",
            thread_key="tab",
        )
        assert thread.created is True
        restored = await svc.ensure_restored_session(
            db,
            backup_origin_id=origin,
            source_session_id="src-s1",
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            created_at=_t(1),
            archived_at=None,
            target_session_id="target-s1",
        )
        assert restored.created is True
        # 模拟后续某项失败，整体回滚（映射/线程/会话一起消失）。
        await db.rollback()

    async with factory() as db:
        assert await _count(db, AgentBackupBinding) == 0
        assert await _count(db, AgentThread) == 0
        assert await _count(db, AgentSession) == 0

        retry_thread = await svc.resolve_target_thread(
            db,
            backup_origin_id=origin,
            user_id="u1",
            source_novel_id="src-n1",
            novel_id="n1",
            thread_key="tab",
        )
        assert retry_thread.created is True
        retry = await svc.ensure_restored_session(
            db,
            backup_origin_id=origin,
            source_session_id="src-s1",
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            created_at=_t(1),
            archived_at=None,
            target_session_id="target-s1",
        )
        assert retry.created is True
        assert retry.session.id == "target-s1"
        await db.commit()

    async with factory() as db:
        # 同备份再次恢复：线程/会话都命中映射并跳过，不新增行。
        same_thread = await svc.resolve_target_thread(
            db,
            backup_origin_id=origin,
            user_id="u1",
            source_novel_id="src-n1",
            novel_id="n1",
            thread_key="tab",
        )
        assert same_thread.created is False
        assert same_thread.binding is not None

        same_session = await svc.ensure_restored_session(
            db,
            backup_origin_id=origin,
            source_session_id="src-s1",
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            target_session_id="some-new-id",
        )
        assert same_session.created is False
        assert same_session.already_restored is True
        assert same_session.session.id == "target-s1"
        assert await _count(db, AgentSession) == 1
        assert await _count(db, AgentBackupBinding) == 2
        await db.commit()


def test_failed_restore_rolls_back_and_retry_plus_second_restore_is_idempotent(
    tmp_path,
):
    _run(tmp_path, _rollback_retry_scenario, "rollback.db")


# ── 并发注册唯一冲突 ───────────────────────────────────────────────


async def _concurrent_register_scenario(factory):
    async def _register(index: int):
        async with factory() as db:
            result = await svc.register_binding(
                db,
                backup_origin_id="origin-race",
                kind=svc.KIND_MESSAGE,
                source_id="m-race",
                target_id="m-same",
                user_id="u1",
                novel_id="n1",
            )
            await db.commit()
            return result.created, result.binding.id

    results = await asyncio.gather(*[_register(i) for i in range(6)])
    assert sum(1 for created, _bid in results if created) == 1
    assert len({bid for _created, bid in results}) == 1

    async with factory() as db:
        assert await _count(db, AgentBackupBinding) == 1


def test_concurrent_register_same_target_is_unique_safe(tmp_path):
    _run(tmp_path, _concurrent_register_scenario, "race-same.db")


async def _concurrent_register_conflict_scenario(factory):
    async def _register(index: int):
        async with factory() as db:
            try:
                result = await svc.register_binding(
                    db,
                    backup_origin_id="origin-race-conflict",
                    kind=svc.KIND_MESSAGE,
                    source_id="m-race-conflict",
                    target_id=f"m-target-{index}",
                    user_id="u1",
                    novel_id="n1",
                )
            except svc.BackupBindingConflictError:
                await db.rollback()
                return None
            await db.commit()
            return result.target_id

    winners = await asyncio.gather(*[_register(i) for i in range(6)])
    assert sum(1 for target in winners if target is not None) == 1
    async with factory() as db:
        rows = (await db.scalars(select(AgentBackupBinding))).all()
        assert len(rows) == 1
        assert rows[0].target_id in winners


def test_concurrent_register_different_targets_only_one_wins(tmp_path):
    _run(tmp_path, _concurrent_register_conflict_scenario, "race-diff.db")


# ── thread/session 首恢复、当前指针、二次恢复 ──────────────────────


async def _thread_session_full_scenario(factory):
    await _seed_novels(factory, ("n1", "u1"), ("n2", "u1"))
    origin = "origin-restore"
    async with factory() as db:
        thread = await svc.resolve_target_thread(
            db,
            backup_origin_id=origin,
            user_id="u1",
            source_novel_id="src-n1",
            novel_id="n1",
            thread_key="tab",
            now=_t(0),
        )
        assert thread.created is True
        assert thread.thread.queue_state == "queued"
        assert thread.thread.queue_reason is None
        assert thread.binding is not None
        assert thread.binding.source_id == "src-n1:tab"
        assert thread.binding.target_id == "tab"

        session_a = await svc.ensure_restored_session(
            db,
            backup_origin_id=origin,
            source_session_id="src-sa",
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            created_at=_t(10),
            archived_at=_t(11),
            page_cursor="page-a",
        )
        session_b = await svc.ensure_restored_session(
            db,
            backup_origin_id=origin,
            source_session_id="src-sb",
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            created_at=_t(20),
            archived_at=None,
        )
        assert session_a.created and session_b.created
        assert session_a.session.archived_at == _t(11)
        assert session_b.session.archived_at is None

        chosen = await svc.resolve_target_current_session(
            db,
            backup_origin_id=origin,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            source_current_session_id="src-sb",
        )
        assert chosen == session_b.session.id
        finalized = await svc.finalize_restored_thread(
            db,
            backup_origin_id=origin,
            user_id="u1",
            source_novel_id="src-n1",
            novel_id="n1",
            thread_key="tab",
            source_current_session_id="src-sb",
        )
        assert finalized.current_session_changed is True
        assert finalized.current_session_id == session_b.session.id
        before = finalized.thread.current_session_id

        # 已设置 current 后再次 finalize：即使给别的来源也不覆盖。
        again = await svc.finalize_restored_thread(
            db,
            backup_origin_id=origin,
            user_id="u1",
            source_novel_id="src-n1",
            novel_id="n1",
            thread_key="tab",
            source_current_session_id="src-sa",
        )
        assert again.current_session_changed is False
        assert again.current_session_id == before

        # 同一 origin 不同书/同 thread_key 不会撞唯一键（source_id 带书来源）。
        other_book = await svc.resolve_target_thread(
            db,
            backup_origin_id=origin,
            user_id="u1",
            source_novel_id="src-n2",
            novel_id="n2",
            thread_key="tab",
        )
        assert other_book.created is True
        assert other_book.binding is not None
        assert other_book.binding.source_id == "src-n2:tab"
        assert other_book.binding.target_id == "tab"
        await db.commit()

    async with factory() as db:
        # 二次恢复读回一致身份、跳过创建。
        same_thread = await svc.resolve_target_thread(
            db,
            backup_origin_id=origin,
            user_id="u1",
            source_novel_id="src-n1",
            novel_id="n1",
            thread_key="tab",
        )
        assert same_thread.created is False
        same_b = await svc.ensure_restored_session(
            db,
            backup_origin_id=origin,
            source_session_id="src-sb",
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            target_session_id="another-id",
        )
        assert same_b.created is False
        assert same_b.session.id == session_b.session.id
        assert await _count(db, AgentSession) == 2
        assert await _count(db, AgentThread) == 2
        assert await _count(db, AgentBackupBinding) == 4
        await db.commit()


def test_thread_and_session_first_restore_current_pointer_and_second_restore(tmp_path):
    _run(tmp_path, _thread_session_full_scenario, "thread_session.db")


# ── current 回退 / 已存在线程不覆盖 ────────────────────────────────


async def _current_fallback_scenario(factory):
    await _seed_novels(factory, ("n1", "u1"))
    origin = "origin-fallback"
    async with factory() as db:
        await svc.resolve_target_thread(
            db,
            backup_origin_id=origin,
            user_id="u1",
            source_novel_id="src-n1",
            novel_id="n1",
            thread_key="tab",
        )
        old = await svc.ensure_restored_session(
            db,
            backup_origin_id=origin,
            source_session_id="s-old",
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            created_at=_t(10),
            archived_at=None,
        )
        new = await svc.ensure_restored_session(
            db,
            backup_origin_id=origin,
            source_session_id="s-new",
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            created_at=_t(30),
            archived_at=None,
        )
        cleared = await svc.ensure_restored_session(
            db,
            backup_origin_id=origin,
            source_session_id="s-cleared",
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            created_at=_t(40),
            archived_at=None,
        )
        cleared_row = await db.get(AgentSession, cleared.session.id)
        assert cleared_row is not None
        cleared_row.cleared_at = _t(50)
        await db.flush()

        current_args = {
            "backup_origin_id": origin,
            "user_id": "u1",
            "novel_id": "n1",
            "thread_key": "tab",
        }
        # 来源当前会话已清空 -> 最近未清空的恢复会话。
        assert (
            await svc.resolve_target_current_session(
                db, **current_args, source_current_session_id="s-cleared"
            )
            == new.session.id
        )
        # 来源当前会话映射有效 -> 取它，即使不是最新。
        assert (
            await svc.resolve_target_current_session(
                db, **current_args, source_current_session_id="s-old"
            )
            == old.session.id
        )
        # 来源当前会话未导出/未恢复 -> 最近恢复会话。
        assert (
            await svc.resolve_target_current_session(
                db, **current_args, source_current_session_id="s-never-restored"
            )
            == new.session.id
        )
        assert (
            await svc.resolve_target_current_session(db, **current_args)
            == new.session.id
        )

        # 第二个新线程没有任何会话：指针为空，不瞎填。
        await svc.resolve_target_thread(
            db,
            backup_origin_id=origin,
            user_id="u1",
            source_novel_id="src-n1",
            novel_id="n1",
            thread_key="empty",
        )
        assert (
            await svc.resolve_target_current_session(
                db,
                backup_origin_id=origin,
                user_id="u1",
                novel_id="n1",
                thread_key="empty",
                source_current_session_id="s-old",
            )
            is None
        )
        empty = await svc.finalize_restored_thread(
            db,
            backup_origin_id=origin,
            user_id="u1",
            source_novel_id="src-n1",
            novel_id="n1",
            thread_key="empty",
        )
        assert empty.current_session_changed is False
        assert empty.current_session_id is None

        # 用最新回退值 finalize（来源当前会话用清空的那个）。
        fin = await svc.finalize_restored_thread(
            db,
            backup_origin_id=origin,
            user_id="u1",
            source_novel_id="src-n1",
            novel_id="n1",
            thread_key="tab",
            source_current_session_id="s-cleared",
        )
        assert fin.current_session_changed is True
        assert fin.current_session_id == new.session.id
        await db.commit()


def test_current_session_fallback_skips_cleared_and_picks_latest_alive(tmp_path):
    _run(tmp_path, _current_fallback_scenario, "fallback.db")


async def _existing_thread_scenario(factory):
    await _seed_novels(factory, ("n1", "u1"))
    async with factory() as db:
        thread = await repo.get_or_create_thread(db, "u1", "n1", "tab")
        local = await repo.create_session(
            db, user_id="u1", novel_id="n1", thread_key="tab", make_current=True
        )
        thread.queue_state = "paused"
        thread.queue_reason = "user_stop"
        await db.commit()

    async with factory() as db:
        result = await svc.resolve_target_thread(
            db,
            backup_origin_id="origin-existing",
            user_id="u1",
            source_novel_id="src-n1",
            novel_id="n1",
            thread_key="tab",
            current_session_id=None,
        )
        assert result.created is False
        assert result.binding is None  # 不把本机已有线程改造成本 origin 的映射
        assert result.thread.current_session_id == local.id
        assert result.thread.queue_state == "paused"
        assert result.thread.queue_reason == "user_stop"

        restored = await svc.ensure_restored_session(
            db,
            backup_origin_id="origin-existing",
            source_session_id="src-s1",
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            created_at=_t(5),
            archived_at=None,
        )
        assert restored.created is True
        assert restored.session.archived_at is not None
        # 本机线程 current/queue 原样保留。
        row = await repo.get_thread(db, "u1", "n1", "tab")
        assert row is not None
        assert row.current_session_id == local.id
        assert row.queue_state == "paused"
        assert row.queue_reason == "user_stop"

        finalized = await svc.finalize_restored_thread(
            db,
            backup_origin_id="origin-existing",
            user_id="u1",
            source_novel_id="src-n1",
            novel_id="n1",
            thread_key="tab",
            source_current_session_id="src-s1",
        )
        assert finalized.current_session_changed is False
        assert finalized.current_session_id == local.id
        thread_bindings = await svc.list_bindings(
            db, user_id="u1", kind=svc.KIND_THREAD
        )
        assert thread_bindings == []
        await db.commit()


def test_existing_thread_keeps_current_queue_and_restored_sessions_are_archived(
    tmp_path,
):
    _run(tmp_path, _existing_thread_scenario, "existing_thread.db")


# ── 清空/缺失会话、缺失线程、已删除书 ─────────────────────────────


async def _stale_target_scenario(factory):
    await _seed_novels(factory, ("n1", "u1"), ("foreign", "u2"))
    origin = "origin-stale"
    async with factory() as db:
        await svc.resolve_target_thread(
            db,
            backup_origin_id=origin,
            user_id="u1",
            source_novel_id="src-n1",
            novel_id="n1",
            thread_key="tab",
        )
        restored = await svc.ensure_restored_session(
            db,
            backup_origin_id=origin,
            source_session_id="src-s1",
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
        )
        target_id = restored.session.id
        row = await db.get(AgentSession, target_id)
        assert row is not None
        row.cleared_at = _t(9)
        await db.commit()

    async with factory() as db:
        state = await svc.inspect_restored_session(
            db,
            backup_origin_id=origin,
            source_session_id="src-s1",
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
        )
        assert state.status == svc.SESSION_TARGET_CLEARED
        assert state.session is not None and state.session.id == target_id

        with pytest.raises(svc.BackupTargetUnavailableError) as exc_info:
            await svc.ensure_restored_session(
                db,
                backup_origin_id=origin,
                source_session_id="src-s1",
                user_id="u1",
                novel_id="n1",
                thread_key="tab",
            )
        assert exc_info.value.code == "session_cleared"
        assert await _count(db, AgentSession) == 1
        assert await _count(db, AgentBackupBinding) == 2

        refs = await svc.resolve_restored_references(
            db,
            backup_origin_id=origin,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            source_session_id="src-s1",
            require=False,
        )
        assert refs.resolved is False
        assert refs.session_id is None
        assert refs.unresolved == ("session_cleared",)
        with pytest.raises(svc.BackupTargetUnavailableError) as ref_exc:
            await svc.resolve_restored_references(
                db,
                backup_origin_id=origin,
                user_id="u1",
                novel_id="n1",
                thread_key="tab",
                source_session_id="src-s1",
            )
        assert ref_exc.value.code == "session_cleared"
        await db.commit()

    async with factory() as db:
        await db.execute(delete(AgentSession).where(AgentSession.id == target_id))
        await db.commit()

    async with factory() as db:
        state = await svc.inspect_restored_session(
            db,
            backup_origin_id=origin,
            source_session_id="src-s1",
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
        )
        assert state.status == svc.SESSION_TARGET_MISSING
        with pytest.raises(svc.BackupTargetUnavailableError) as exc_info:
            await svc.ensure_restored_session(
                db,
                backup_origin_id=origin,
                source_session_id="src-s1",
                user_id="u1",
                novel_id="n1",
                thread_key="tab",
            )
        assert exc_info.value.code == "session_missing"
        assert await _count(db, AgentSession) == 0
        await db.commit()

    async with factory() as db:
        # 线程映射存在但线程行不见了：明确 thread_missing，不静默重建。
        await db.execute(delete(AgentThread))
        await db.execute(delete(AgentSession))
        await db.execute(delete(AgentBackupBinding))
        await db.commit()

    async with factory() as db:
        await svc.resolve_target_thread(
            db,
            backup_origin_id=origin,
            user_id="u1",
            source_novel_id="src-n1",
            novel_id="n1",
            thread_key="tab",
        )
        await db.commit()

    async with factory() as db:
        await db.execute(delete(AgentThread))
        await db.commit()

    async with factory() as db:
        with pytest.raises(svc.BackupTargetUnavailableError) as exc_info:
            await svc.resolve_target_thread(
                db,
                backup_origin_id=origin,
                user_id="u1",
                source_novel_id="src-n1",
                novel_id="n1",
                thread_key="tab",
            )
        assert exc_info.value.code == "thread_missing"
        with pytest.raises(svc.BackupTargetUnavailableError) as fin_exc:
            await svc.finalize_restored_thread(
                db,
                backup_origin_id=origin,
                user_id="u1",
                source_novel_id="src-n1",
                novel_id="n1",
                thread_key="tab",
            )
        assert fin_exc.value.code == "thread_missing"

        # 目标书不属于当前账号 / 已删除。
        with pytest.raises(svc.BackupTargetUnavailableError) as owner_exc:
            await svc.resolve_target_thread(
                db,
                backup_origin_id=origin,
                user_id="u1",
                source_novel_id="src-foreign",
                novel_id="foreign",
                thread_key="tab",
            )
        assert owner_exc.value.code == "novel_owner_mismatch"
        with pytest.raises(svc.BackupTargetUnavailableError) as missing_exc:
            await svc.resolve_target_thread(
                db,
                backup_origin_id=origin,
                user_id="u1",
                source_novel_id="src-gone",
                novel_id="gone",
                thread_key="tab",
            )
        assert missing_exc.value.code == "novel_not_found"
        await db.commit()

    async with factory() as db:
        # 删除一本已绑定映射的书后，原书的恢复入口明确报 novel_not_found。
        await db.execute(delete(Novel).where(Novel.id == "n1"))
        await db.commit()

    async with factory() as db:
        with pytest.raises(svc.BackupTargetUnavailableError) as deleted_exc:
            await svc.ensure_restored_session(
                db,
                backup_origin_id=origin,
                source_session_id="src-s1",
                user_id="u1",
                novel_id="n1",
                thread_key="tab",
            )
        assert deleted_exc.value.code == "novel_not_found"
        with pytest.raises(svc.BackupTargetUnavailableError) as ref_exc:
            await svc.resolve_restored_references(
                db,
                backup_origin_id=origin,
                user_id="u1",
                novel_id="n1",
                source_session_id="src-s1",
            )
        assert ref_exc.value.code == "novel_not_found"


def test_cleared_missing_session_thread_and_deleted_foreign_book_errors(tmp_path):
    _run(tmp_path, _stale_target_scenario, "stale.db")


# ── message/artifact/approval/interaction 映射与归属重绑 ───────────


async def _remap_reference_scenario(factory):
    await _seed_novels(factory, ("n1", "u1"))
    origin = "origin-refs"
    async with factory() as db:
        await svc.resolve_target_thread(
            db,
            backup_origin_id=origin,
            user_id="u1",
            source_novel_id="src-n1",
            novel_id="n1",
            thread_key="tab",
        )
        restored_session = await svc.ensure_restored_session(
            db,
            backup_origin_id=origin,
            source_session_id="src-s1",
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            created_at=_t(1),
            archived_at=None,
        )
        message = await repo.append_message(
            db,
            restored_session.session.id,
            role="assistant",
            content="restored answer",
            message_id="target-message",
            user_id="u1",
        )
        assert message.id == "target-message"
        await svc.register_binding(
            db,
            backup_origin_id=origin,
            kind=svc.KIND_MESSAGE,
            source_id="src-message",
            target_id=message.id,
            user_id="u1",
            novel_id="n1",
        )
        for kind, source, target in (
            (svc.KIND_ARTIFACT, "src-artifact", "target-artifact"),
            (svc.KIND_APPROVAL, "src-approval", "target-approval"),
            (svc.KIND_INTERACTION, "src-interaction", "target-interaction"),
            (svc.KIND_COMPACTION, "src-compaction", "target-compaction"),
        ):
            await svc.register_binding(
                db,
                backup_origin_id=origin,
                kind=kind,
                source_id=source,
                target_id=target,
                user_id="u1",
                novel_id="n1",
            )
            assert (
                await svc.resolve_target_id(
                    db,
                    backup_origin_id=origin,
                    kind=kind,
                    source_id=source,
                    user_id="u1",
                    novel_id="n1",
                )
                == target
            )
        assert (
            await svc.require_target_id(
                db,
                backup_origin_id=origin,
                kind=svc.KIND_ARTIFACT,
                source_id="src-artifact",
                user_id="u1",
                novel_id="n1",
            )
            == "target-artifact"
        )
        with pytest.raises(svc.BackupBindingNotFoundError) as miss:
            await svc.require_target_id(
                db,
                backup_origin_id=origin,
                kind=svc.KIND_ARTIFACT,
                source_id="src-artifact-missing",
                user_id="u1",
                novel_id="n1",
            )
        assert miss.value.code == "artifact_unmapped"

        refs = await svc.resolve_restored_references(
            db,
            backup_origin_id=origin,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            source_session_id="src-s1",
            source_message_id="src-message",
        )
        assert refs.resolved is True
        assert refs.unresolved == ()
        assert refs.user_id == "u1"
        assert refs.novel_id == "n1"
        assert refs.thread_key == "tab"
        assert refs.session_id == restored_session.session.id
        assert refs.message_id == message.id

        # 代表性地写一条旧 gate 审批与终态确认卡：归属字段全部重绑，
        # origin/legacy_status 保留，legacy run_id 为空（不可执行）。
        approval = AgentApproval(
            id="target-approval",
            user_id=refs.user_id,
            novel_id=refs.novel_id,
            thread_key=refs.thread_key or "",
            session_id=refs.session_id,
            message_id=refs.message_id,
            run_id=None,
            tool_name="write_chapter",
            status="expired",
            decided_at=_t(2),
            decided_by="u1",
            origin="legacy_import",
            legacy_status="pending",
        )
        interaction = AgentInteraction(
            id="target-interaction",
            user_id=refs.user_id,
            novel_id=refs.novel_id,
            session_id=refs.session_id,
            kind="writing_rule_confirm",
            payload_json="{}",
            source_message_id=refs.message_id,
            status="approved",
            decided_at=_t(2),
            decided_by="u1",
        )
        artifact = AgentArtifact(
            id="target-artifact",
            session_id=refs.session_id,
            message_id=refs.message_id,
            kind="card",
            status="adopted",
            adopted_at=_t(2),
        )
        db.add_all([approval, interaction, artifact])
        await db.flush()
        assert approval.user_id == "u1"
        assert approval.novel_id == "n1"
        assert approval.thread_key == "tab"
        assert approval.session_id == restored_session.session.id
        assert approval.message_id == message.id
        assert approval.origin == "legacy_import"
        assert approval.legacy_status == "pending"
        assert approval.run_id is None
        assert interaction.status == "approved"
        assert interaction.session_id == restored_session.session.id
        await db.commit()


def test_message_artifact_approval_interaction_ids_and_ownership_rebind(tmp_path):
    _run(tmp_path, _remap_reference_scenario, "refs.db")


async def _missing_ref_scenario(factory):
    await _seed_novels(factory, ("n1", "u1"))
    origin = "origin-missing-ref"
    async with factory() as db:
        await svc.resolve_target_thread(
            db,
            backup_origin_id=origin,
            user_id="u1",
            source_novel_id="src-n1",
            novel_id="n1",
            thread_key="tab",
        )
        s1 = await svc.ensure_restored_session(
            db,
            backup_origin_id=origin,
            source_session_id="src-s1",
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            created_at=_t(1),
        )
        s2 = await svc.ensure_restored_session(
            db,
            backup_origin_id=origin,
            source_session_id="src-s2",
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            created_at=_t(2),
        )
        message = await repo.append_message(
            db,
            s2.session.id,
            role="assistant",
            content="on s2",
            message_id="mapped-message",
            user_id="u1",
        )
        await svc.register_binding(
            db,
            backup_origin_id=origin,
            kind=svc.KIND_MESSAGE,
            source_id="src-message",
            target_id=message.id,
            user_id="u1",
            novel_id="n1",
        )

        refs = await svc.resolve_restored_references(
            db,
            backup_origin_id=origin,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            source_session_id="src-never-restored",
            require=False,
        )
        assert refs.session_id is None
        assert refs.unresolved == ("session_unmapped",)
        with pytest.raises(svc.BackupBindingNotFoundError) as unmapped:
            await svc.resolve_restored_references(
                db,
                backup_origin_id=origin,
                user_id="u1",
                novel_id="n1",
                thread_key="tab",
                source_session_id="src-never-restored",
            )
        assert unmapped.value.code == "session_unmapped"

        # 来源 session 映射存在，但 message 被映射到另一个 session。
        cross = await svc.resolve_restored_references(
            db,
            backup_origin_id=origin,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            source_session_id="src-s1",
            source_message_id="src-message",
            require=False,
        )
        assert cross.session_id == s1.session.id
        assert cross.message_id is None
        assert cross.unresolved == ("message_session_mismatch",)
        with pytest.raises(svc.BackupTargetUnavailableError) as mismatch:
            await svc.resolve_restored_references(
                db,
                backup_origin_id=origin,
                user_id="u1",
                novel_id="n1",
                thread_key="tab",
                source_session_id="src-s1",
                source_message_id="src-message",
            )
        assert mismatch.value.code == "message_session_mismatch"
        assert s2.session.id != s1.session.id

        # 无任何孤儿审批被写入（此模块不负责写审批，仅解析引用）。
        assert await _count(db, AgentApproval) == 0
        await db.commit()


def test_missing_or_mismatched_references_are_reported_without_writing(tmp_path):
    _run(tmp_path, _missing_ref_scenario, "missing_refs.db")


# ── 查询 / 隔离 / 清理 / 换书 id 重绑 ─────────────────────────────


async def _query_isolation_scenario(factory):
    async with factory() as db:
        rows = [
            ("o1", svc.KIND_MESSAGE, "s1", "t1", "u1", "n1"),
            ("o1", svc.KIND_SESSION, "s2", "t2", "u1", "n1"),
            ("o2", svc.KIND_MESSAGE, "s1", "t3", "u1", "n1"),
            ("o1", svc.KIND_MESSAGE, "s9", "t9", "u1", "n2"),
            ("o1", svc.KIND_WRITER_PROFILE, "profile", "prof-target", "u1", None),
            ("o1", svc.KIND_MESSAGE, "u2src", "u2target", "u2", "n3"),
        ]
        for origin, kind, source, target, user, novel in rows:
            await svc.register_binding(
                db,
                backup_origin_id=origin,
                kind=kind,
                source_id=source,
                target_id=target,
                user_id=user,
                novel_id=novel,
            )
        await db.commit()

    async with factory() as db:
        assert await svc.count_bindings(db, user_id="u1") == 5
        assert await svc.count_bindings(db, user_id="u1", novel_id="n1") == 3
        assert await svc.count_bindings(db, user_id="u1", novel_id="n2") == 1
        assert await svc.count_bindings(db, user_id="u1", novel_id=None) == 1

        all_u1 = await svc.list_bindings(db, user_id="u1")
        assert len(all_u1) == 5
        assert {row.user_id for row in all_u1} == {"u1"}
        n1_rows = await svc.list_bindings(db, user_id="u1", novel_id="n1")
        assert len(n1_rows) == 3
        filtered = await svc.list_bindings(
            db,
            user_id="u1",
            backup_origin_id="o2",
            kind=svc.KIND_MESSAGE,
            source_id="s1",
        )
        assert [row.target_id for row in filtered] == ["t3"]
        paged = await svc.list_bindings(db, user_id="u1", limit=2, offset=1)
        assert len(paged) == 2
        with pytest.raises(svc.BackupBindingValidationError):
            await svc.list_bindings(db, user_id="u1", kind="run")
        with pytest.raises(svc.BackupBindingValidationError):
            await svc.list_bindings(db, user_id="u1", offset=-1)
        with pytest.raises(svc.BackupBindingValidationError):
            await svc.list_bindings(db, user_id="u1", limit=0)

        # 跨用户查询/解析/删除：看不到、删不掉。
        assert (
            await svc.get_binding(
                db,
                backup_origin_id="o1",
                kind=svc.KIND_MESSAGE,
                source_id="s1",
                user_id="u2",
                novel_id="n1",
            )
            is None
        )
        assert (
            await svc.resolve_target_id(
                db,
                backup_origin_id="o1",
                kind=svc.KIND_MESSAGE,
                source_id="s1",
                user_id="u2",
                novel_id="n1",
            )
            is None
        )
        assert (
            await svc.delete_binding(
                db,
                backup_origin_id="o1",
                kind=svc.KIND_MESSAGE,
                source_id="s1",
                user_id="u2",
            )
            is False
        )
        assert await svc.count_bindings(db, user_id="u1") == 5
        u2_rows = await svc.list_bindings(db, user_id="u2")
        assert [row.target_id for row in u2_rows] == ["u2target"]

        # 同一身份属于其他账号时不能通过普通查询看出 target，也不能覆盖。
        with pytest.raises(svc.BackupBindingOwnershipError):
            await svc.register_binding(
                db,
                backup_origin_id="o1",
                kind=svc.KIND_MESSAGE,
                source_id="s1",
                target_id="hijack",
                user_id="u2",
                novel_id="n1",
            )
        assert (
            await svc.resolve_target_id(
                db,
                backup_origin_id="o1",
                kind=svc.KIND_MESSAGE,
                source_id="s1",
                user_id="u1",
                novel_id="n1",
            )
            == "t1"
        )

        assert (
            await svc.delete_binding(
                db,
                backup_origin_id="o2",
                kind=svc.KIND_MESSAGE,
                source_id="s1",
                user_id="u1",
                novel_id="n1",
            )
            is True
        )
        assert await svc.count_bindings(db, user_id="u1") == 4
        assert (
            await svc.delete_binding(
                db,
                backup_origin_id="o2",
                kind=svc.KIND_MESSAGE,
                source_id="s1",
                user_id="u1",
                novel_id="n1",
            )
            is False
        )
        await db.commit()


def test_queries_cross_user_isolation_and_delete_binding(tmp_path):
    _run(tmp_path, _query_isolation_scenario, "query_isolation.db")


async def _cleanup_scenario(factory):
    async with factory() as db:
        rows = [
            ("o1", svc.KIND_MESSAGE, "m1", "tm1", "u1", "n1"),
            ("o2", svc.KIND_MESSAGE, "m2", "tm2", "u1", "n1"),
            ("o1", svc.KIND_ARTIFACT, "a1", "ta1", "u1", "n1"),
            ("o1", svc.KIND_SESSION, "s3", "ts3", "u1", "n2"),
            ("o1", svc.KIND_WRITER_PROFILE, "w1", "tw1", "u1", None),
            ("o1", svc.KIND_MESSAGE, "u2m", "u2t", "u2", "n3"),
        ]
        for origin, kind, source, target, user, novel in rows:
            await svc.register_binding(
                db,
                backup_origin_id=origin,
                kind=kind,
                source_id=source,
                target_id=target,
                user_id=user,
                novel_id=novel,
            )
        # kind=novel 的 target_id 也指向目标书，按书清理时要一并命中。
        await svc.register_binding(
            db,
            backup_origin_id="o1",
            kind=svc.KIND_NOVEL,
            source_id="src-book",
            target_id="n1",
            user_id="u1",
            novel_id="n1",
        )
        await db.commit()

    async with factory() as db:
        removed = await svc.delete_bindings_for_novel(db, user_id="u1", novel_id="n1")
        assert removed == 4
        assert await svc.delete_bindings_for_novel(db, user_id="u1", novel_id="n1") == 0
        remaining = await svc.list_bindings(db, user_id="u1")
        assert {(row.kind, row.source_id) for row in remaining} == {
            (svc.KIND_SESSION, "s3"),
            (svc.KIND_WRITER_PROFILE, "w1"),
        }
        # 其他账号/其他书/账号级映射都不受影响。
        assert await svc.count_bindings(db, user_id="u2") == 1

        assert (
            await svc.delete_bindings_for_origin(
                db, user_id="u1", backup_origin_id="o1", novel_id="n2"
            )
            == 1
        )
        assert await svc.count_bindings(db, user_id="u1") == 1
        assert (
            await svc.delete_bindings_for_origin(
                db, user_id="u1", backup_origin_id="o1", novel_id=None
            )
            == 1
        )
        assert await svc.count_bindings(db, user_id="u1") == 0

        await svc.register_binding(
            db,
            backup_origin_id="o1",
            kind=svc.KIND_MESSAGE,
            source_id="again",
            target_id="t-again",
            user_id="u1",
            novel_id="n2",
        )
        assert await svc.delete_bindings_for_account(db, user_id="u1") == 1
        assert await svc.delete_bindings_for_account(db, user_id="u1") == 0
        assert await svc.count_bindings(db, user_id="u2") == 1
        await db.commit()


def test_cleanup_helpers_for_novel_account_and_origin_are_scoped_and_idempotent(
    tmp_path,
):
    _run(tmp_path, _cleanup_scenario, "cleanup.db")


async def _rebind_scenario(factory):
    await _seed_novels(factory, ("n-old", "u1"), ("n-new", "u1"), ("n-other", "u1"))
    async with factory() as db:
        rows = [
            (svc.KIND_NOVEL, "src-book", "n-old", "n-old"),
            (svc.KIND_SESSION, "s1", "sess-1", "n-old"),
            (svc.KIND_THREAD, "src-book:tab", "tab", "n-old"),
            (svc.KIND_MESSAGE, "m1", "msg-1", "n-old"),
            (svc.KIND_SESSION, "s2", "sess-2", "n-other"),
            (svc.KIND_WRITER_PROFILE, "w1", "profile-1", None),
        ]
        for kind, source, target, novel in rows:
            await svc.register_binding(
                db,
                backup_origin_id="o1",
                kind=kind,
                source_id=source,
                target_id=target,
                user_id="u1",
                novel_id=novel,
            )
        await svc.register_binding(
            db,
            backup_origin_id="o1",
            kind=svc.KIND_SESSION,
            source_id="u2-s",
            target_id="u2-sess",
            user_id="u2",
            novel_id="n-old",
        )
        await db.commit()

    async with factory() as db:
        changed = await svc.rebind_bindings_to_novel(
            db,
            user_id="u1",
            from_novel_id="n-old",
            to_novel_id="n-new",
            backup_origin_id="o1",
        )
        assert changed == 4
        await db.flush()
        novel_binding = await svc.get_binding(
            db,
            backup_origin_id="o1",
            kind=svc.KIND_NOVEL,
            source_id="src-book",
            user_id="u1",
            novel_id="n-new",
        )
        assert novel_binding is not None
        assert novel_binding.target_id == "n-new"
        for kind, source, target in (
            (svc.KIND_SESSION, "s1", "sess-1"),
            (svc.KIND_THREAD, "src-book:tab", "tab"),
            (svc.KIND_MESSAGE, "m1", "msg-1"),
        ):
            row = await svc.get_binding(
                db,
                backup_origin_id="o1",
                kind=kind,
                source_id=source,
                user_id="u1",
                novel_id="n-new",
            )
            assert row is not None and row.target_id == target
        assert (
            await svc.get_binding(
                db,
                backup_origin_id="o1",
                kind=svc.KIND_SESSION,
                source_id="s2",
                user_id="u1",
                novel_id="n-other",
            )
            is not None
        )
        assert (
            await svc.get_binding(
                db,
                backup_origin_id="o1",
                kind=svc.KIND_WRITER_PROFILE,
                source_id="w1",
                user_id="u1",
                novel_id=None,
            )
            is not None
        )
        # 其他账号的映射不被本次换 id 影响。
        assert (
            await svc.get_binding(
                db,
                backup_origin_id="o1",
                kind=svc.KIND_SESSION,
                source_id="u2-s",
                user_id="u2",
                novel_id="n-old",
            )
            is not None
        )
        assert (
            await svc.rebind_bindings_to_novel(
                db,
                user_id="u1",
                from_novel_id="n-old",
                to_novel_id="n-new",
                backup_origin_id="o1",
            )
            == 0
        )
        assert (
            await svc.rebind_bindings_to_novel(
                db,
                user_id="u1",
                from_novel_id="n-old",
                to_novel_id="n-old",
            )
            == 0
        )
        with pytest.raises(svc.BackupTargetUnavailableError) as missing:
            await svc.rebind_bindings_to_novel(
                db,
                user_id="u1",
                from_novel_id="n-old",
                to_novel_id="n-missing",
            )
        assert missing.value.code == "novel_not_found"
        await db.commit()


def test_rebind_bindings_to_new_novel_id_covers_novel_kind_and_is_idempotent(tmp_path):
    _run(tmp_path, _rebind_scenario, "rebind.db")
