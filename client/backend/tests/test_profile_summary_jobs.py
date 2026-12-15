"""c-agent-kb-memory 3.3：画像后台总结持久 job（claim/lease/dedupe/retry/水位）。"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import models  # noqa: F401
from assistant import memory, profile
from db import Base
from models.assistant import (
    BookAgentMemory,
    WriterProfile,
    WriterProfileEvent,
    WriterProfileSummaryJob,
)


def _run(tmp_path, scenario, name="profile_summary_jobs.db"):
    async def _go():
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / name}")
        try:
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            factory = async_sessionmaker(engine, expire_on_commit=False)
            await scenario(factory)
        finally:
            await engine.dispose()

    asyncio.run(_go())


def _t(second: int) -> datetime:
    return datetime(2030, 1, 1, 0, 0, 0) + timedelta(seconds=second)


async def _seed_events(factory, uid: str, n: int = 20, marker: str = "JOB_EVENT"):
    async with factory() as db:
        for i in range(n):
            await profile.record_event(
                db, user_id=uid, novel_id="n-job", kind="adopted",
                payload={"marker": marker, "i": i},
            )


def test_job_enqueue_dedupe_and_atomic_claim_lease(tmp_path):
    async def scenario(factory):
        uid = "u-job-claim"
        await _seed_events(factory, uid)
        async with factory() as db:
            job = await profile.enqueue_profile_summary_job(db, user_id=uid, novel_id="n-job")
            assert job is not None
            assert job.status == profile.SUMMARY_JOB_STATUS_PENDING
            assert job.event_count == 20 and job.attempts == 0
            jid = job.id
        # 去重：再次 enqueue（新 session）返回同一条 active job，不新增行
        async with factory() as db:
            again = await profile.enqueue_profile_summary_job(db, user_id=uid, novel_id="n-job")
            assert again is not None and again.id == jid
            rows = list((await db.scalars(select(WriterProfileSummaryJob))).all())
            assert len(rows) == 1

        # 原子 claim：同一 now 第二个 worker 必须领不到（lease 有效）
        async with factory() as db:
            first = await profile.claim_profile_summary_job(
                db, worker_id="w-1", now=_t(10)
            )
        assert first is not None and first.id == jid
        assert first.status == profile.SUMMARY_JOB_STATUS_RUNNING
        assert first.attempts == 1 and first.lease_owner == "w-1"
        assert first.lease_until == _t(10) + timedelta(
            seconds=profile.SUMMARY_JOB_LEASE_SECONDS
        )
        async with factory() as db:
            second = await profile.claim_profile_summary_job(
                db, worker_id="w-2", now=_t(10)
            )
            assert second is None
        # lease 过期（模拟 worker 崩溃/重启）→ 可被另一 worker 重领，attempts+1
        async with factory() as db:
            recovered = await profile.claim_profile_summary_job(
                db, worker_id="w-2", now=_t(10) + timedelta(
                    seconds=profile.SUMMARY_JOB_LEASE_SECONDS + 1
                )
            )
        assert recovered is not None and recovered.id == jid
        assert recovered.attempts == 2 and recovered.lease_owner == "w-2"

    _run(tmp_path, scenario)


def test_two_concurrent_workers_only_one_processes(tmp_path):
    async def scenario(factory):
        uid = "u-job-concurrent"
        await _seed_events(factory, uid)
        async with factory() as db:
            await profile.enqueue_profile_summary_job(db, user_id=uid, novel_id="n-job")

        calls: list[str] = []

        async def complete(system, user_text):
            calls.append(user_text)
            await asyncio.sleep(0.05)
            return json.dumps({"freeform": "并发只写一次"})

        async def worker(worker_id: str):
            async with factory() as db:
                return await profile.run_profile_summary_worker(
                    db, worker_id=worker_id, complete_fn=complete,
                    now=_t(20), limit=1,
                )

        results = await asyncio.gather(worker("w-a"), worker("w-b"))
        assert len(calls) == 1
        processed = [r for group in results for r in group]
        assert len(processed) == 1 and processed[0].get("ok") is True
        async with factory() as db:
            jobs = list((await db.scalars(select(WriterProfileSummaryJob))).all())
            assert len(jobs) == 1
            assert jobs[0].status == profile.SUMMARY_JOB_STATUS_DONE
            assert jobs[0].attempts == 1
            rows = list((await db.scalars(
                select(WriterProfileEvent).where(WriterProfileEvent.user_id == uid)
            )).all())
            assert sum(1 for e in rows if e.kind == "summary") >= 1
            # 20 条源事件全部已消费打标，且没有任何一条被处理两次
            assert sum(1 for e in rows if e.kind == "summary" and _payload(e).get("summarized")) == 20
            prof = await db.get(WriterProfile, uid)
            assert "并发只写一次" in prof.sections_json

    _run(tmp_path, scenario, name="profile_jobs_concurrent.db")


def _payload(e):
    try:
        v = json.loads(e.payload_json or "{}")
    except (TypeError, ValueError):
        return {}
    return v if isinstance(v, dict) else {}


def test_failure_is_silent_with_attempt_backoff_then_retry(tmp_path):
    async def scenario(factory):
        uid = "u-job-fail"
        await _seed_events(factory, uid)
        async with factory() as db:
            await profile.enqueue_profile_summary_job(db, user_id=uid, novel_id="n-job")
        async with factory() as db:
            res = await profile.run_profile_summary_worker(
                db, worker_id="w-fail", complete_fn=_bad_complete, now=_t(30)
            )
        assert res and res[0].get("error")
        async with factory() as db:
            job = (await db.scalars(select(WriterProfileSummaryJob))).one()
            assert job.status == profile.SUMMARY_JOB_STATUS_PENDING
            assert job.attempts == 1 and job.lease_owner is None
            assert job.next_attempt_at == _t(30) + timedelta(
                seconds=profile.SUMMARY_JOB_BACKOFF_BASE_SECONDS
            )
            assert job.last_error and "boom" in job.last_error
            # 失败不触碰事件/画像：事件仍待总结（下次可重试）
            rows = list((await db.scalars(select(WriterProfileEvent))).all())
            assert all(e.kind != "summary" for e in rows)
            prof = await db.get(WriterProfile, uid)
            assert json.loads(prof.sections_json or "{}") == {}
        # 退避未到不可领
        async with factory() as db:
            assert await profile.claim_profile_summary_job(
                db, worker_id="w-early", now=_t(30) + timedelta(seconds=30)
            ) is None
        # 退避到期可领；成功后 done、事件打标、画像合并
        async with factory() as db:
            res2 = await profile.run_profile_summary_worker(
                db, worker_id="w-ok", complete_fn=_ok_complete, now=_t(30) + timedelta(seconds=61)
            )
        assert res2 and res2[0].get("ok") is True
        async with factory() as db:
            job = (await db.scalars(select(WriterProfileSummaryJob))).one()
            assert job.status == profile.SUMMARY_JOB_STATUS_DONE and job.attempts == 2
            assert job.last_error is None and job.completed_at is not None
            prof = await db.get(WriterProfile, uid)
            assert "失败后重试成功" in prof.sections_json
            rows = list((await db.scalars(select(WriterProfileEvent))).all())
            assert all(e.kind == "summary" for e in rows)
        # 成功后无未总结事件 → 再入队为 None，不会重复
        async with factory() as db:
            assert await profile.enqueue_profile_summary_job(db, user_id=uid) is None

    _run(tmp_path, scenario, name="profile_jobs_failure.db")


async def _bad_complete(system, user_text):
    raise RuntimeError("boom")


async def _ok_complete(system, user_text):
    return json.dumps({"freeform": "失败后重试成功"})


def test_failure_reaches_max_attempts_then_stops_retrying(tmp_path):
    async def scenario(factory):
        uid = "u-job-maxfail"
        await _seed_events(factory, uid)
        async with factory() as db:
            job = await profile.enqueue_profile_summary_job(db, user_id=uid)
            jid = job.id
        ts = _t(1)
        for attempt in range(profile.SUMMARY_JOB_MAX_ATTEMPTS):
            async with factory() as db:
                claimed = await profile.claim_profile_summary_job(
                    db, worker_id="w", now=ts
                )
                assert claimed is not None and claimed.id == jid
                assert claimed.attempts == attempt + 1
                await profile.process_profile_summary_job(
                    db, claimed, complete_fn=_bad_complete, now=ts
                )
            async with factory() as db:
                job = await db.get(WriterProfileSummaryJob, jid)
                if attempt + 1 < profile.SUMMARY_JOB_MAX_ATTEMPTS:
                    assert job.status == profile.SUMMARY_JOB_STATUS_PENDING
                    ts = job.next_attempt_at
                else:
                    assert job.status == profile.SUMMARY_JOB_STATUS_FAILED
                    assert job.next_attempt_at is None
        async with factory() as db:
            assert await profile.claim_profile_summary_job(
                db, worker_id="w", now=ts + timedelta(hours=10)
            ) is None

    _run(tmp_path, scenario, name="profile_jobs_maxfail.db")


def test_clear_cancels_pending_and_running_jobs_no_resurrection(tmp_path):
    async def scenario(factory):
        uid = "u-job-clear"
        await _seed_events(factory, uid, marker="OLD_JOB_EVENT")
        async with factory() as db:
            job = await profile.enqueue_profile_summary_job(db, user_id=uid)
            jid = job.id
        # pending job 被 profile 清空取消：claim 领不到、complete 不被调用
        async with factory() as db:
            await profile.clear_profile(db, uid, now=_t(5))
        async with factory() as db:
            j = await db.get(WriterProfileSummaryJob, jid)
            assert j.status == profile.SUMMARY_JOB_STATUS_CANCELLED
            assert await profile.claim_profile_summary_job(db, worker_id="w", now=_t(6)) is None
            prof = await db.get(WriterProfile, uid)
            assert prof.cleared_at == _t(5) and prof.sections_json == "{}"
            # 清空后旧事件不触发新 job（水位过滤）
            assert await profile.enqueue_profile_summary_job(db, user_id=uid) is None
        # 旧事件仍在审计（只被取消，不删）
        async with factory() as db:
            rows = list((await db.scalars(
                select(WriterProfileEvent).where(WriterProfileEvent.user_id == uid)
            )).all())
            assert len(rows) == 20

        # running job：claim 后清空，complete 返回也不写回（旧结果作废）
        uid2 = "u-job-clear-running"
        await _seed_events(factory, uid2, marker="OLD_RUNNING_EVENT")
        async with factory() as db:
            j2 = await profile.enqueue_profile_summary_job(db, user_id=uid2)
            j2id = j2.id
        async with factory() as db:
            claimed = await profile.claim_profile_summary_job(
                db, worker_id="w-run", now=_t(10), job_id=j2id
            )
            assert claimed is not None

        async def complete(system, user_text):
            return json.dumps({"freeform": "旧任务绝不能写回"})

        async with factory() as db:
            await profile.clear_profile(db, uid2, now=_t(11))
        async with factory() as db:
            res = await profile.process_profile_summary_job(
                db, claimed, complete_fn=complete, now=_t(12)
            )
            assert res.get("skipped") == "job_cancelled"
            prof = await db.get(WriterProfile, uid2)
            assert prof.cleared_at == _t(11)
            assert prof.sections_json == "{}"
            j = await db.get(WriterProfileSummaryJob, j2id)
            assert j.status == profile.SUMMARY_JOB_STATUS_CANCELLED

    _run(tmp_path, scenario, name="profile_jobs_clear.db")


def test_pause_blocks_claim_and_running_result_not_applied(tmp_path):
    async def scenario(factory):
        uid = "u-job-pause"
        await _seed_events(factory, uid)
        async with factory() as db:
            await profile.enqueue_profile_summary_job(db, user_id=uid)
        async with factory() as db:
            await profile.set_paused(db, uid, paused=True)
        async with factory() as db:
            assert await profile.claim_profile_summary_job(
                db, worker_id="w", now=_t(20)
            ) is None
            # 直接注入 maybe_summarize 也 paused 早退（旧行为测试兼容）
            r = await profile.maybe_summarize(
                db, user_id=uid, novel_id="n-job", complete_fn=_ok_complete
            )
            assert r == {"skipped": "paused"}
        # 暂停期间 claim 不到；恢复后可继续领取
        async with factory() as db:
            await profile.set_paused(db, uid, paused=False)
        async with factory() as db:
            claimed = await profile.claim_profile_summary_job(
                db, worker_id="w", now=_t(30)
            )
            assert claimed is not None
            await profile.set_paused(db, uid, paused=True)
        async with factory() as db:
            got = await profile.process_profile_summary_job(
                db, claimed, complete_fn=_ok_complete, now=_t(31)
            )
            assert got.get("skipped") == "paused"
            prof = await db.get(WriterProfile, uid)
            assert json.loads(prof.sections_json or "{}") == {}
        async with factory() as db:
            job = (await db.scalars(select(WriterProfileSummaryJob))).one()
            assert job.status == profile.SUMMARY_JOB_STATUS_PENDING
            await profile.set_paused(db, uid, paused=False)

    _run(tmp_path, scenario, name="profile_jobs_pause.db")


def test_job_success_marks_digest_sources_and_does_not_touch_other_data(tmp_path):
    async def scenario(factory):
        uid = "u-job-digest"
        other = "u-job-other"
        # adopted/rejected/revised 都是事件源；另用户/书级记忆不得被触碰
        async with factory() as db:
            await profile.record_event(
                db, user_id=uid, novel_id="n-job", kind="adopted",
                payload={"marker": "ADOPT"},
            )
            await profile.record_event(
                db, user_id=uid, novel_id="n-job", kind="rejected",
                payload={"marker": "REJECT"},
            )
            await profile.record_event(
                db, user_id=uid, novel_id="n-job", kind="revised",
                payload={"marker": "REVISE"},
            )
            for i in range(17):
                await profile.record_event(
                    db, user_id=uid, novel_id="n-job", kind="chat_collect",
                    payload={"i": i},
                )
            await profile.record_event(
                db, user_id=other, novel_id="n-other", kind="adopted",
                payload={"marker": "OTHER_EVENT"},
            )
            await memory.upsert_memory(
                db, "n-job", "RULE 不碰", kind="writing_rule"
            )
            await memory.upsert_memory(
                db, "n-job", "NOTE 不碰", kind="note"
            )
            await db.commit()
            job = await profile.enqueue_profile_summary_job(db, user_id=uid)
            jid = job.id
        seen: dict[str, str] = {}

        async def complete(system, user_text):
            seen["text"] = user_text
            return json.dumps({"freeform": "从三类事件总结"})

        async with factory() as db:
            res = await profile.run_profile_summary_worker(
                db, worker_id="w-digest", complete_fn=complete, now=_t(40)
            )
        assert res and res[0].get("ok") is True and res[0]["job_id"] == jid
        assert "ADOPT" in seen["text"] and "REJECT" in seen["text"]
        assert "REVISE" in seen["text"] and "OTHER_EVENT" not in seen["text"]
        async with factory() as db:
            prof = await db.get(WriterProfile, uid)
            assert "从三类事件总结" in prof.sections_json
            # 记忆与其它用户事件/画像不动
            mems = list((await db.scalars(select(BookAgentMemory))).all())
            assert {m.kind for m in mems} == {"writing_rule", "note"}
            assert all(m.cleared_at is None for m in mems)
            other_events = list((await db.scalars(
                select(WriterProfileEvent).where(WriterProfileEvent.user_id == other)
            )).all())
            assert len(other_events) == 1 and other_events[0].kind == "adopted"
            job = await db.get(WriterProfileSummaryJob, jid)
            assert job.status == profile.SUMMARY_JOB_STATUS_DONE
            assert json.loads(job.result_json or "{}")["covered"] == 20
            # 已总结源事件保留但 marked summarized；不能再次被 maybe_summarize 触发
            assert await profile.maybe_summarize(
                db, user_id=uid, novel_id="n-job", complete_fn=complete
            ) == {"skipped": "below_threshold", "pending": 0}

    _run(tmp_path, scenario, name="profile_jobs_digest.db")


def test_job_timestamps_are_utc_naive(tmp_path):
    async def scenario(factory):
        uid = "u-job-utc"
        await _seed_events(factory, uid)
        async with factory() as db:
            job = await profile.enqueue_profile_summary_job(
                db, user_id=uid, now=_t(100)
            )
        assert job.created_at == _t(100)
        assert job.next_attempt_at == _t(100)
        assert _t(100).tzinfo is None
        parsed = datetime.strptime(profile._now(), "%Y-%m-%d %H:%M:%S.%f")
        assert abs(
            (parsed - datetime.now(UTC).replace(tzinfo=None)).total_seconds()
        ) < 60

    _run(tmp_path, scenario, name="profile_jobs_utc.db")


def test_concurrent_enqueue_dedupes_to_single_active_job(tmp_path):
    async def scenario(factory):
        uid = "u-job-enqueue-race"
        await _seed_events(factory, uid)

        async def enqueue_once():
            async with factory() as db:
                job = await profile.enqueue_profile_summary_job(
                    db, user_id=uid, novel_id="n-job", now=_t(1)
                )
                return job.id if job is not None else None

        results = await asyncio.gather(enqueue_once(), enqueue_once())
        assert all(results) and results[0] == results[1]
        async with factory() as db:
            rows = list((await db.scalars(select(WriterProfileSummaryJob))).all())
            assert len(rows) == 1
            assert rows[0].user_id == uid and rows[0].status == "pending"

    _run(tmp_path, scenario, name="profile_jobs_enqueue_race.db")
