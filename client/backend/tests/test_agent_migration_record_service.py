"""c-agent-runtime-sqlite 3.2a：``agent_migration_records`` 永久记录读取测试。

全部使用临时 SQLite 文件（可重开模拟重启），不依赖全局测试库状态；不触发
真实 HTTP 路由，也不改旧 runtime/session_store/router。
"""

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import delete, event, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import models  # noqa: F401 —— 注册 Base.metadata 全部表
from assistant import agent_account_service as account
from assistant import agent_importer as imp
from assistant import agent_migration_record_service as svc
from assistant import agent_repository as repo
from assistant.agent_importer import (
    LegacyAssistantImportReport,
    LegacyImportIssue,
)
from db import Base
from models.agent_runtime import (
    AgentMigrationPending,
    AgentMigrationRecord,
    AgentSession,
)
from models.app_meta import AppMeta
from models.assistant import BookDecision
from models.project import Novel

# ── 测试基座 ─────────────────────────────────────────────────────────


def _new_engine(path: Path):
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


def _run(tmp_path: Path, scenario, filename: str = "target.db"):
    target = tmp_path / filename

    async def _go():
        engine = _new_engine(target)
        try:
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            factory = async_sessionmaker(engine, expire_on_commit=False)
            await scenario(factory)
        finally:
            await engine.dispose()

    asyncio.run(_go())


async def _count(factory, model, *conditions) -> int:
    async with factory() as db:
        stmt = select(func.count()).select_from(model)
        if conditions:
            stmt = stmt.where(*conditions)
        return int(await db.scalar(stmt) or 0)


def _issue(
    kind: str = "session",
    source_id: str = "src-1",
    reason: str = "novel_not_migrated",
    **extra,
) -> LegacyImportIssue:
    return LegacyImportIssue(kind=kind, source_id=source_id, reason=reason, **extra)


def _report(user_id: str = "u1", **overrides) -> LegacyAssistantImportReport:
    return LegacyAssistantImportReport(user_id=user_id, **overrides)


def _success_report(
    user_id: str = "u1", *, sessions: int = 1
) -> LegacyAssistantImportReport:
    return _report(
        user_id,
        source_counts={"jsonl_sessions": sessions, "jsonl_decisions": 0},
        imported={
            "sessions": sessions,
            "messages": sessions,
            "decisions": 0,
        },
    )


def _already_imported_report(user_id: str = "u1") -> LegacyAssistantImportReport:
    """旧源仍在、但本次新增为 0（幂等重试）的 succeeded 报告。"""
    return _report(
        user_id,
        source_counts={"jsonl_sessions": 1, "jsonl_decisions": 0},
        imported={"sessions": 0, "messages": 0, "decisions": 0},
    )


class _RichCountsReport(LegacyAssistantImportReport):
    """模拟其它任务提供真实 memory/profile 计数字段时的映射。"""

    @property
    def memory_count(self) -> int:
        return 4

    @property
    def profile_count(self) -> int:
        return 3


# ── 状态 / 计数 / unfinished_json 映射 ───────────────────────────────


def test_report_mapping_real_counts_unfinished_pending_and_versions(tmp_path):
    async def scenario(factory):
        report = _RichCountsReport(
            user_id="u1",
            source_counts={"jsonl_sessions": 2, "jsonl_decisions": 3},
            imported={"sessions": 2, "decisions": 3},
            unfinished=[
                _issue(
                    "gate",
                    "gate-1",
                    "attribution_incomplete",
                    novel_id="n1",
                    source_path="/legacy/x.jsonl",
                )
            ],
            pending=[
                _issue(
                    "session",
                    "sess-pending",
                    "novel_not_migrated",
                    novel_id="n2",
                )
            ],
            legacy_version="legacy-9",
            target_version="v10",
        )
        assert report.outcome_hint == svc.STATUS_PARTIAL_FAILED
        assert svc.infer_status_from_report(report) == svc.STATUS_PARTIAL_FAILED

        async with factory() as db:
            record = await svc.record_attempt_from_report(
                db, user_id="u1", report=report
            )
            await db.commit()
            assert record.attempt_seq == 1
            assert record.status == svc.STATUS_PARTIAL_FAILED
            assert record.conversation_count == 2
            assert record.memory_count == 4  # report 实际字段，不是硬编码 0
            assert record.decision_count == 3
            assert record.profile_count == 3
            assert record.unfinished_count == 2
            assert record.error_message is None
            assert record.legacy_version == "legacy-9"
            assert record.target_version == "v10"
            assert record.source_retained is True
            assert record.finished_at is not None
            assert record.retry_of_record_id is None

            items = svc.parse_unfinished_json(record.unfinished_json)
            assert record.unfinished_count == len(items) == 2
            assert svc.pending_count(record) == 1
            assert [i["category"] for i in items] == ["unfinished", "pending"]
            for item in items:
                assert {"kind", "source_id", "reason"} <= set(item)
            assert items[0]["kind"] == "gate"
            assert items[0]["source_id"] == "gate-1"
            assert items[0]["reason"] == "attribution_incomplete"
            assert items[0]["novel_id"] == "n1"
            assert items[1]["reason"] == "novel_not_migrated"

            as_dict = svc.record_to_dict(record)
            assert as_dict["pending_count"] == 1
            assert as_dict["unfinished"] == items
            assert as_dict["status"] == "partial_failed"

    _run(tmp_path, scenario)


def test_all_six_statuses_and_data_consistency_validation(tmp_path):
    async def scenario(factory):
        success = _success_report(sessions=1)
        no_data = _report()
        failed = _report(
            errors=[_issue("source", "bad.jsonl", "read_failed")],
        )
        partial = _report(
            source_counts={"jsonl_sessions": 1},
            imported={"sessions": 1},
            unfinished=[_issue("gate", "g-1", "attribution_incomplete")],
        )
        pending = _report(
            source_counts={"jsonl_sessions": 1},
            pending=[_issue("session", "s-pending", "novel_not_migrated")],
        )
        assert no_data.outcome_hint == "no_legacy_data"
        assert failed.outcome_hint == "failed"
        assert partial.outcome_hint == "partial_failed"
        assert pending.outcome_hint == "pending_books"

        async with factory() as db:
            in_progress = await svc.start_attempt(db, user_id="u1")
            await db.commit()
            assert in_progress.status == svc.STATUS_IN_PROGRESS
            assert in_progress.finished_at is None
            assert in_progress.conversation_count == 0
            assert in_progress.unfinished_json == "[]"

            for report in (success, no_data, failed, partial, pending):
                record = await svc.record_attempt_from_report(
                    db, user_id="u1", report=report
                )
                assert record.status == report.outcome_hint
            await db.commit()

            records = await svc.list_records(db, user_id="u1", newest_first=False)
            assert [r.status for r in records] == [
                "in_progress",
                "succeeded",
                "no_legacy_data",
                "failed",
                "partial_failed",
                "pending_books",
            ]
            assert [r.attempt_seq for r in records] == [1, 2, 3, 4, 5, 6]
            assert records[2].conversation_count == 0
            assert records[3].error_message is not None
            assert "bad.jsonl" in records[3].error_message
            assert svc.pending_count(records[5]) == 1

            # failed 也可显式写，且要求可读原因。
            explicit = await svc.record_attempt(
                db,
                user_id="u1",
                status=svc.STATUS_FAILED,
                error_message="旧源暂不可用",
                source_retained=True,
            )
            await db.commit()
            assert explicit.attempt_seq == 7
            assert explicit.error_message == "旧源暂不可用"
            assert explicit.source_retained is True

            # 已开始记录的显式状态落定（失败 / 成功）。
            started = await svc.start_attempt(db, user_id="u1")
            await db.commit()
            failed_again = await svc.complete_attempt(
                db,
                record_id=started.id,
                user_id="u1",
                status=svc.STATUS_FAILED,
                error_message="旧源暂不可用",
            )
            await db.commit()
            assert failed_again.attempt_seq == 8
            assert failed_again.error_message == "旧源暂不可用"
            started2 = await svc.start_attempt(db, user_id="u1")
            await db.commit()
            succeeded_again = await svc.complete_attempt(
                db,
                record_id=started2.id,
                user_id="u1",
                status=svc.STATUS_SUCCEEDED,
                outcome=svc.outcome_from_report(_already_imported_report()),
            )
            await db.commit()
            assert succeeded_again.attempt_seq == 9
            assert succeeded_again.status == "succeeded"
            with pytest.raises(svc.MigrationRecordStatusError):
                await svc.complete_attempt(
                    db,
                    record_id=started2.id,
                    user_id="u1",
                    status=svc.STATUS_IN_PROGRESS,
                )

        # 不自洽的结果不落库（不在 AttemptOutcome 上留后门）。
        with pytest.raises(svc.MigrationRecordStatusError):
            svc.AttemptOutcome(
                status=svc.STATUS_SUCCEEDED,
                unfinished_items=(_issue().as_dict(),),
            )
        with pytest.raises(svc.MigrationRecordStatusError):
            svc.AttemptOutcome(status=svc.STATUS_SUCCEEDED, error_message="有错误")
        with pytest.raises(svc.MigrationRecordStatusError):
            svc.AttemptOutcome(status=svc.STATUS_NO_LEGACY_DATA, conversation_count=1)
        with pytest.raises(svc.MigrationRecordStatusError):
            svc.AttemptOutcome(status=svc.STATUS_FAILED)
        with pytest.raises(svc.MigrationRecordStatusError):
            svc.AttemptOutcome(status=svc.STATUS_PARTIAL_FAILED)
        with pytest.raises(svc.MigrationRecordStatusError):
            svc.AttemptOutcome(
                status=svc.STATUS_PENDING_BOOKS,
                unfinished_items=(_issue().as_dict(),),
            )
        with pytest.raises(svc.MigrationRecordStatusError):
            svc.AttemptOutcome(status=svc.STATUS_IN_PROGRESS)
        with pytest.raises(svc.MigrationRecordStatusError):
            svc.AttemptOutcome(status="mystery")
        with pytest.raises(svc.MigrationRecordError):
            svc.AttemptOutcome(
                status=svc.STATUS_FAILED,
                error_message="x",
                conversation_count=-1,
            )
        with pytest.raises(svc.MigrationRecordError):
            svc.AttemptOutcome(
                status=svc.STATUS_FAILED,
                error_message="x",
                unfinished_items=({"kind": "session", "source_id": "s"},),
            )

    _run(tmp_path, scenario)


# ── attempt 序列 / 重试关联 / 历次读取 ──────────────────────────────


def test_attempt_sequence_retry_link_and_history_queries(tmp_path):
    async def scenario(factory):
        failed = _report(
            errors=[_issue("source", "bad.jsonl", "read_failed")],
            legacy_version="legacy-9",
        )
        success = _success_report(sessions=2)
        success.legacy_version = "legacy-9"
        success.target_version = "v10"

        async with factory() as db:
            first = await svc.record_attempt_from_report(
                db, user_id="u1", report=failed
            )
            await db.commit()
            first_finished = first.finished_at

            second = await svc.start_attempt(
                db, user_id="u1", retry_of_record_id=first.id
            )
            assert second.status == "in_progress"
            assert second.retry_of_record_id == first.id
            await db.commit()
            done = await svc.complete_attempt_from_report(
                db,
                record_id=second.id,
                user_id="u1",
                report=success,
                source_retained=False,
            )
            await db.commit()
            assert done.status == "succeeded"
            assert done.conversation_count == 2
            assert done.source_retained is False
            assert done.legacy_version == "legacy-9"
            assert done.target_version == "v10"
            assert done.finished_at is not None

            third = await svc.record_attempt_from_report(
                db,
                user_id="u1",
                report=_already_imported_report(),
                retry_of_record_id=done.id,
            )
            await db.commit()
            assert third.attempt_seq == 3
            assert third.retry_of_record_id == done.id
            assert third.conversation_count == 0

            # 旧记录不被覆盖。
            old = await svc.get_record(db, user_id="u1", record_id=first.id)
            assert old is not None
            assert old.status == "failed"
            assert old.finished_at == first_finished
            assert old.error_message is not None
            assert old.retry_of_record_id is None

            latest = await svc.get_latest_record(db, user_id="u1")
            assert latest is not None and latest.id == third.id
            assert await svc.get_attempt(db, user_id="u1", attempt_seq=2) is not None
            assert (await svc.get_attempt(db, user_id="u1", attempt_seq=99)) is None

            newest = await svc.list_records(db, user_id="u1")
            oldest = await svc.list_records(db, user_id="u1", newest_first=False)
            assert [r.attempt_seq for r in newest] == [3, 2, 1]
            assert [r.attempt_seq for r in oldest] == [1, 2, 3]
            assert [
                r.attempt_seq
                for r in await svc.list_records(db, user_id="u1", limit=1, offset=1)
            ] == [2]
            assert [
                r.attempt_seq
                for r in await svc.list_records(db, user_id="u1", status="succeeded")
            ] == [3, 2]
            assert await svc.count_records(db, user_id="u1") == 3
            assert await svc.count_records(db, user_id="u1", status="failed") == 1

            chain = await svc.get_retry_chain(db, user_id="u1", record_id=third.id)
            assert [r.attempt_seq for r in chain] == [1, 2, 3]
            origin = await svc.get_retry_origin(db, user_id="u1", record_id=third.id)
            assert origin.id == first.id

            # 没有任何记录的账号：不得伪造成功记录。
            assert await svc.get_latest_record(db, user_id="u-none") is None
            summary_empty = await svc.read_migration_history(db, user_id="u-none")
            assert summary_empty.state == svc.STATE_NOT_MIGRATED
            assert summary_empty.latest is None
            assert summary_empty.total == 0
            assert await svc.count_records(db, user_id="u-none") == 0

    _run(tmp_path, scenario)


# ── 重启 / 重读（同一文件重新建引擎）──────────────────────────────


def test_records_survive_restart_and_history_summary(tmp_path):
    created: dict[str, str] = {}

    async def write(factory):
        report = _report(
            source_counts={"jsonl_sessions": 1},
            imported={"sessions": 1},
            unfinished=[_issue("gate", "g-1", "attribution_incomplete")],
            legacy_version="legacy-9",
            target_version="v10",
        )
        async with factory() as db:
            rec = await svc.record_attempt_from_report(db, user_id="u1", report=report)
            await db.commit()
            created["id"] = rec.id

    async def reread(factory):
        async with factory() as db:
            summary = await svc.read_migration_history(db, user_id="u1")
            assert summary.state == "partial_failed"
            assert summary.has_records is True
            assert summary.total == 1
            assert summary.latest is not None
            assert summary.latest.id == created["id"]
            assert summary.latest.conversation_count == 1
            assert summary.latest.unfinished_count == 1
            assert summary.latest.finished_at is not None
            assert summary.latest.legacy_version == "legacy-9"
            assert summary.latest.target_version == "v10"
            payload = svc.summary_to_dict(summary)
            assert payload["state"] == "partial_failed"
            assert payload["latest"]["unfinished"][0]["kind"] == "gate"
            assert payload["records"][0]["id"] == created["id"]
            assert records_have_same_shape(
                svc.parse_unfinished_json(summary.latest.unfinished_json)
            )

    _run(tmp_path, write, "restart.db")
    _run(tmp_path, reread, "restart.db")


def records_have_same_shape(items):
    return all(
        {"kind", "source_id", "reason", "category"} <= set(item) for item in items
    )


# ── 幂等：开始 / 落定 / 重试是两条新记录 ─────────────────────────────


def test_idempotent_start_finish_and_retry_creates_new_attempts(tmp_path):
    async def scenario(factory):
        report = _success_report(sessions=1)
        outcome = svc.outcome_from_report(report)

        async with factory() as db:
            started = await svc.start_attempt(db, user_id="u1", record_id="rec-idem")
            await db.commit()
            started_id = started.id
            assert started.attempt_seq == 1
            again = await svc.start_attempt(db, user_id="u1", record_id="rec-idem")
            assert again.id == started_id
            assert again.attempt_seq == 1
            assert await svc.count_records(db, user_id="u1") == 1

            finished = await svc.finish_attempt(
                db, record_id=started_id, user_id="u1", outcome=outcome
            )
            await db.commit()
            finished_at = finished.finished_at
            assert finished.status == "succeeded"
            # 同一结果重复落定：返回原行，不改 finished_at，不加行。
            repeat = await svc.finish_attempt(
                db, record_id=started_id, user_id="u1", outcome=outcome
            )
            await db.commit()
            assert repeat.id == finished.id
            assert repeat.finished_at == finished_at
            assert await svc.count_records(db, user_id="u1") == 1

            # 已落定后提交不同结果：冲突，不能覆盖旧记录。
            different = svc.AttemptOutcome(status="succeeded", conversation_count=99)
            with pytest.raises(svc.MigrationRecordConflictError):
                await svc.finish_attempt(
                    db, record_id=started_id, user_id="u1", outcome=different
                )
            await db.rollback()
            async with factory() as fresh:
                row = await svc.get_record(fresh, user_id="u1", record_id=started_id)
                assert row is not None
                assert row.conversation_count == 1

            # 已终态 record_id 重放开始：返回原行，不再新写。
            replay = await svc.start_attempt(db, user_id="u1", record_id="rec-idem")
            assert replay.id == started_id
            assert replay.status == "succeeded"

            # 不带幂等 record_id：重试每次都是一条新记录，旧记录保留。
            retry1 = await svc.record_attempt_from_report(
                db,
                user_id="u1",
                report=report,
                retry_of_record_id=started_id,
            )
            retry2 = await svc.record_attempt_from_report(
                db,
                user_id="u1",
                report=report,
                retry_of_record_id=retry1.id,
            )
            await db.commit()
            assert [retry1.attempt_seq, retry2.attempt_seq] == [2, 3]
            assert retry1.id != retry2.id
            assert retry1.retry_of_record_id == started_id
            assert retry2.retry_of_record_id == retry1.id
            assert await svc.count_records(db, user_id="u1") == 3

            # 显式 record_id 的终态记录重放幂等；不同结果冲突。
            one = await svc.record_attempt(
                db,
                user_id="u1",
                status="failed",
                error_message="源暂不可用",
                record_id="rec-failed",
            )
            await db.commit()
            two = await svc.record_attempt(
                db,
                user_id="u1",
                status="failed",
                error_message="源暂不可用",
                record_id="rec-failed",
            )
            assert two.id == one.id
            assert two.attempt_seq == one.attempt_seq
            assert await svc.count_records(db, user_id="u1") == 4
            with pytest.raises(svc.MigrationRecordConflictError):
                await svc.record_attempt(
                    db,
                    user_id="u1",
                    status="failed",
                    error_message="不同原因",
                    record_id="rec-failed",
                )
            await db.rollback()

            with pytest.raises(svc.MigrationRecordNotFoundError):
                await svc.finish_attempt(
                    db, record_id="missing", user_id="u1", outcome=outcome
                )
            with pytest.raises(svc.MigrationRecordNotFoundError):
                await svc.start_attempt(db, user_id="u1", retry_of_record_id="missing")

    _run(tmp_path, scenario)


# ── 并发 ─────────────────────────────────────────────────────────────


def test_concurrent_record_inserts_allocate_dense_attempt_seq(tmp_path):
    async def scenario(factory):
        async def _record():
            async with factory() as db:
                rec = await svc.record_attempt_from_report(
                    db, user_id="u1", report=_already_imported_report()
                )
                await db.commit()
                return rec.attempt_seq

        seqs = await asyncio.gather(*[_record() for _ in range(8)])
        assert sorted(seqs) == list(range(1, 9))
        async with factory() as db:
            assert await svc.count_records(db, user_id="u1") == 8
            rows = await svc.list_records(db, user_id="u1", newest_first=False)
            assert [r.attempt_seq for r in rows] == list(range(1, 9))

    _run(tmp_path, scenario, "seq-race.db")


def test_concurrent_finish_same_outcome_is_idempotent(tmp_path):
    async def scenario(factory):
        async with factory() as db:
            started = await svc.start_attempt(db, user_id="u1")
            await db.commit()
            record_id = started.id
        outcome = svc.outcome_from_report(_success_report(sessions=1))

        async def _finish():
            async with factory() as db:
                row = await svc.finish_attempt(
                    db,
                    record_id=record_id,
                    user_id="u1",
                    outcome=outcome,
                )
                await db.commit()
                return row.id, row.status, row.finished_at

        results = await asyncio.gather(*[_finish() for _ in range(4)])
        assert {r[0] for r in results} == {record_id}
        assert {r[1] for r in results} == {"succeeded"}
        assert len({r[2] for r in results}) == 1
        async with factory() as db:
            assert await svc.count_records(db, user_id="u1") == 1

    _run(tmp_path, scenario, "finish-race.db")


# ── 跨用户隔离 ──────────────────────────────────────────────────────


def test_cross_user_reads_and_retry_reference_are_isolated(tmp_path):
    async def scenario(factory):
        async with factory() as db:
            u1 = await svc.record_attempt_from_report(
                db, user_id="u1", report=_success_report(sessions=1)
            )
            u2 = await svc.record_attempt_from_report(
                db, user_id="u2", report=_success_report(sessions=2)
            )
            await db.commit()
            assert (u1.attempt_seq, u2.attempt_seq) == (1, 1)
            assert u1.conversation_count == 1 and u2.conversation_count == 2

            # 按 id 查别账号：与不存在同口径（None）。
            assert (await svc.get_record(db, user_id="u1", record_id=u2.id)) is None
            assert await svc.get_latest_record(db, user_id="u1") == u1
            assert await svc.get_latest_record(db, user_id="u2") == u2
            assert [r.id for r in await svc.list_records(db, user_id="u1")] == [u1.id]
            assert await svc.count_records(db, user_id="u1") == 1
            summary = await svc.read_migration_history(db, user_id="u2")
            assert summary.total == 1
            assert summary.latest.id == u2.id

            # 重试引用不能跨账号。
            with pytest.raises(svc.MigrationRecordNotFoundError):
                await svc.start_attempt(db, user_id="u1", retry_of_record_id=u2.id)
            with pytest.raises(svc.MigrationRecordNotFoundError):
                await svc.record_attempt_from_report(
                    db,
                    user_id="u1",
                    report=_success_report(),
                    retry_of_record_id=u2.id,
                )

            # 自己的重试链不会串联到别的账号。
            retry = await svc.record_attempt_from_report(
                db,
                user_id="u1",
                report=_already_imported_report(),
                retry_of_record_id=u1.id,
            )
            await db.commit()
            chain = await svc.get_retry_chain(db, user_id="u1", record_id=retry.id)
            assert [r.id for r in chain] == [u1.id, retry.id]
            assert await svc.count_records(db, user_id="u2") == 1

    _run(tmp_path, scenario)


# ── 删书不清 / 账号清理矩阵 / 提醒抑制与已阅 ─────────────────────────


def test_book_deletion_does_not_delete_account_records_and_account_cleanup_does(
    tmp_path,
):
    async def scenario(factory):
        async with factory() as db:
            db.add(
                Novel(
                    id="n1",
                    user_id="u1",
                    name="n1",
                    slug="n1",
                    root_path="projects/n1",
                )
            )
            rec_u1 = await svc.record_attempt_from_report(
                db, user_id="u1", report=_success_report(sessions=1)
            )
            rec_u2 = await svc.record_attempt_from_report(
                db, user_id="u2", report=_success_report(sessions=1)
            )
            db.add(
                AgentMigrationPending(
                    id="migp-n1",
                    user_id="u1",
                    novel_id="n1",
                    source_type="legacy_db",
                    state="pending",
                )
            )
            await db.flush()
            await db.commit()
            u2_id = rec_u2.id

            # 删书（书级受影响表清掉、Novel 删掉）不触碰账号级迁移记录。
            book_counts = await repo.count_scope_rows(db, user_id="u1", novel_id="n1")
            assert "agent_migration_records" not in book_counts
            await db.execute(
                delete(AgentMigrationPending).where(
                    AgentMigrationPending.novel_id == "n1"
                )
            )
            await db.execute(delete(Novel).where(Novel.id == "n1"))
            await db.commit()
            assert (
                await svc.get_record(db, user_id="u1", record_id=rec_u1.id)
            ) is not None
            assert await svc.count_records(db, user_id="u1") == 1

            # 账号删除：按现有清理矩阵按 user 清记录，其它账号保留。
            assert "agent_migration_records" in account.ACCOUNT_CLEANUP_TABLES
            await account.ensure_deleted_state(db, user_id="u1")
            await db.commit()
            result = await account.run_deleted_cleanup(db, user_id="u1")
            await db.commit()
            assert result.performed is True
            assert result.failed is False
            assert result.cleanup_status == "done"
            assert await svc.count_records(db, user_id="u1") == 0
            assert (await svc.get_record(db, user_id="u1", record_id=rec_u1.id)) is None
            kept = await svc.get_record(db, user_id="u2", record_id=u2_id)
            assert kept is not None
            assert await svc.count_records(db, user_id="u2") == 1

    _run(tmp_path, scenario)


def test_reminder_snooze_and_receipt_ack_do_not_hide_or_delete_records(tmp_path):
    async def scenario(factory):
        async with factory() as db:
            db.add(AppMeta(key="migration.snoozed", value="candidate-stamp-A"))
            db.add(AppMeta(key="migration.receipt_acked", value="candidate-stamp-A"))
            db.add(AppMeta(key="migration.dismissed", value="old-permanent-dismiss"))
            rec = await svc.record_attempt_from_report(
                db, user_id="u1", report=_success_report(sessions=1)
            )
            await db.commit()

            before = await svc.read_migration_history(db, user_id="u1")
            assert before.state == "succeeded"
            assert before.latest is not None and before.latest.id == rec.id
            # 读取不读偏好、不缓存、也不改写提醒键。
            stored = {
                row.key: row.value for row in (await db.scalars(select(AppMeta))).all()
            }
            assert stored["migration.snoozed"] == "candidate-stamp-A"
            assert stored["migration.receipt_acked"] == "candidate-stamp-A"
            assert stored["migration.dismissed"] == "old-permanent-dismiss"
            latest = await svc.get_latest_record(db, user_id="u1")
            assert latest is not None and latest.id == rec.id
            by_attempt = await svc.get_attempt(
                db, user_id="u1", attempt_seq=rec.attempt_seq
            )
            assert by_attempt is not None and by_attempt.id == rec.id
            assert len(await svc.list_records(db, user_id="u1")) == 1
            # 改已阅/抑制值也不影响读取。
            snoozed = await db.get(AppMeta, "migration.snoozed")
            assert snoozed is not None
            snoozed.value = "another-stamp"
            acked = await db.get(AppMeta, "migration.receipt_acked")
            assert acked is not None
            acked.value = ""
            await db.commit()
            after = await svc.read_migration_history(db, user_id="u1")
            assert after.latest is not None and after.latest.id == rec.id
            assert after.total == 1

    _run(tmp_path, scenario)


# ── 与 importer 的边界：无写记录副作用 / 不重复导入 / 不自动重试 ────


def _write_session_jsonl(
    root: Path,
    *,
    session_id: str,
    novel_id: str = "n1",
    user_id: str = "u1",
    thread_key: str = "tab",
) -> Path:
    folder = root / novel_id
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"20260101__{thread_key}__{session_id}.jsonl"
    meta = {
        "type": "meta",
        "id": session_id,
        "user_id": user_id,
        "novel_id": novel_id,
        "thread_key": thread_key,
        "page_cursor": "",
        "grants": {},
        "compaction": {},
        "created_at": "2026-01-01 10:00:00",
        "updated_at": "2026-01-01 10:00:00",
    }
    msg = {
        "type": "msg",
        "id": f"m-{session_id}",
        "session_id": session_id,
        "novel_id": novel_id,
        "seq": 1,
        "role": "user",
        "page": "工作台",
        "content": "历史消息",
        "payload": {},
        "card_kind": "",
        "status": "done",
        "run_id": "",
        "tokens_in": 0,
        "tokens_out": 0,
        "created_at": "2026-01-01 10:00:00",
    }
    path.write_text(
        json.dumps(meta, ensure_ascii=False)
        + "\n"
        + json.dumps(msg, ensure_ascii=False)
        + "\n",
        encoding="utf-8",
    )
    return path


def _write_decisions_jsonl(root: Path, novel_id: str = "n1") -> Path:
    root.mkdir(parents=True, exist_ok=True)
    path = root / f"{novel_id}.jsonl"
    row = {
        "id": "bd-1",
        "novel_id": novel_id,
        "decision": "保持节奏",
        "reason": "测试",
        "created_at": "2026-01-01",
    }
    path.write_text(json.dumps(row, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


async def _seed_novel(factory) -> None:
    async with factory() as db:
        db.add(
            Novel(
                id="n1",
                user_id="u1",
                name="n1",
                slug="n1",
                root_path="projects/n1",
            )
        )
        await db.commit()


async def _import(factory, *, sessions_root, decisions_root):
    async with factory() as db:
        report = await imp.import_legacy_assistant_data(
            db,
            user_id="u1",
            sessions_root=sessions_root,
            decisions_root=decisions_root,
        )
        await db.commit()
        return report


def test_import_does_not_write_records_and_record_service_does_not_import(
    tmp_path, monkeypatch
):
    sessions_root = tmp_path / "sessions"
    decisions_root = tmp_path / "decisions"
    _write_session_jsonl(sessions_root, session_id="s1")
    _write_decisions_jsonl(decisions_root)

    async def scenario(factory):
        await _seed_novel(factory)
        report = await _import(
            factory, sessions_root=sessions_root, decisions_root=decisions_root
        )
        assert report.conversation_count == 1
        assert report.decision_count == 1
        # importer 自身从不写迁移记录。
        assert await _count(factory, AgentMigrationRecord) == 0
        assert await _count(factory, AgentSession) == 1

        # 记录层只写记录：不调用 importer，也不改已导入数据。
        def _must_not_import(*_args, **_kwargs):
            raise AssertionError("迁移记录服务不应调用 importer")

        monkeypatch.setattr(imp, "import_legacy_assistant_data", _must_not_import)

        async with factory() as db:
            record = await svc.record_attempt_from_report(
                db, user_id="u1", report=report
            )
            await db.commit()
        assert record.status == "succeeded"
        assert record.conversation_count == 1
        assert record.decision_count == 1
        assert await _count(factory, AgentSession) == 1
        assert await _count(factory, BookDecision) == 1

        # 失败后只读不自动重试、不自动补迁：记录数与数据都不变。
        async with factory() as db:
            failed = await svc.record_attempt(
                db,
                user_id="u1",
                status="failed",
                error_message="旧源暂不可用",
                source_retained=True,
            )
            await db.commit()
        before_records = await _count(factory, AgentMigrationRecord)
        async with factory() as db:
            summary = await svc.read_migration_history(db, user_id="u1")
            assert summary.state == "failed"
            assert summary.latest is not None and summary.latest.id == failed.id
            _ = await svc.list_records(db, user_id="u1")
            _ = await svc.get_latest_record(db, user_id="u1")
        assert await _count(factory, AgentMigrationRecord) == before_records
        assert await _count(factory, AgentSession) == 1
        assert await _count(factory, BookDecision) == 1

    _run(tmp_path, scenario)


def test_real_import_retry_records_do_not_duplicate_rows_or_lose_old_attempts(
    tmp_path,
):
    sessions_root = tmp_path / "sessions"
    decisions_root = tmp_path / "decisions"
    _write_session_jsonl(sessions_root, session_id="s1")
    _write_decisions_jsonl(decisions_root)

    async def scenario(factory):
        await _seed_novel(factory)
        first_report = await _import(
            factory, sessions_root=sessions_root, decisions_root=decisions_root
        )
        assert first_report.outcome_hint == "succeeded"
        assert await _count(factory, AgentSession) == 1

        async with factory() as db:
            first = await svc.record_attempt_from_report(
                db, user_id="u1", report=first_report
            )
            await db.commit()
        assert first.conversation_count == 1
        assert first.decision_count == 1
        assert first.status == "succeeded"
        first_finished = first.finished_at

        # 用户再次从既有入口点击（重试）：importer 幂等，仅新增 0 条。
        retry_report = await _import(
            factory, sessions_root=sessions_root, decisions_root=decisions_root
        )
        assert retry_report.outcome_hint == "succeeded"
        assert retry_report.conversation_count == 0
        assert retry_report.decision_count == 0
        assert await _count(factory, AgentSession) == 1
        assert await _count(factory, BookDecision) == 1

        async with factory() as db:
            retry1 = await svc.record_attempt_from_report(
                db,
                user_id="u1",
                report=retry_report,
                retry_of_record_id=first.id,
            )
            await db.commit()
            retry2 = await svc.record_attempt_from_report(
                db,
                user_id="u1",
                report=retry_report,
                retry_of_record_id=retry1.id,
            )
            await db.commit()
            assert [first.attempt_seq, retry1.attempt_seq, retry2.attempt_seq] == [
                1,
                2,
                3,
            ]
            assert retry1.conversation_count == 0
            assert retry2.conversation_count == 0
            assert retry1.retry_of_record_id == first.id
            assert retry2.retry_of_record_id == retry1.id
            assert await svc.count_records(db, user_id="u1") == 3
            old = await svc.get_record(db, user_id="u1", record_id=first.id)
            assert old is not None
            assert old.finished_at == first_finished
            assert old.status == "succeeded"
            assert old.conversation_count == 1

        assert await _count(factory, AgentSession) == 1
        assert await _count(factory, BookDecision) == 1

        # 空旧源：no_legacy_data 不伪造成功/计数。
        empty_sessions = tmp_path / "empty-sessions"
        empty_decisions = tmp_path / "empty-decisions"
        empty_report = await _import(
            factory,
            sessions_root=empty_sessions,
            decisions_root=empty_decisions,
        )
        assert empty_report.outcome_hint == "no_legacy_data"
        async with factory() as db:
            empty = await svc.record_attempt_from_report(
                db, user_id="u1", report=empty_report
            )
            await db.commit()
            assert empty.status == "no_legacy_data"
            assert empty.conversation_count == 0
            assert empty.decision_count == 0
            assert empty.unfinished_count == 0
            assert empty.error_message is None

    _run(tmp_path, scenario)


def test_get_record_invalid_arguments_do_not_raise_for_missing(tmp_path):
    async def scenario(factory):
        async with factory() as db:
            assert await svc.get_record(db, user_id="u1", record_id="") is None
            assert await svc.get_record(db, user_id="u1", record_id="nope") is None
            with pytest.raises(svc.MigrationRecordError):
                await svc.get_latest_record(db, user_id=" ")
            with pytest.raises(svc.MigrationRecordStatusError):
                await svc.list_records(db, user_id="u1", status="bogus")
            with pytest.raises(svc.MigrationRecordNotFoundError):
                await svc.get_retry_origin(db, user_id="u1", record_id="nope")

    _run(tmp_path, scenario)


def test_datetime_helpers_accept_aware_datetimes(tmp_path):
    async def scenario(factory):
        aware = datetime(2026, 1, 1, 8, 0, tzinfo=UTC)
        async with factory() as db:
            rec = await svc.start_attempt(db, user_id="u1", started_at=aware)
            started = rec.started_at
            done = await svc.finish_attempt(
                db,
                record_id=rec.id,
                user_id="u1",
                outcome=svc.AttemptOutcome(status="succeeded"),
                finished_at=aware,
            )
            await db.commit()
            assert done.finished_at is not None
            assert started is not None
            assert started.tzinfo is None
            assert done.finished_at.tzinfo is None

    _run(tmp_path, scenario)
