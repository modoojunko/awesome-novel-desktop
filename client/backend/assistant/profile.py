"""作家画像（c-writing-agent 批C 3.2-3.4）。

openwriter memory 模式（拍板⑤）：画像更新不弹授权卡（改的是助手自己的认知，
不是作家数据），配四个保命条件——
  ①画像页可查看/可编辑/可一键清空（端点见 router /profile 系）
  ②写画像时对话里透明告知一句（loop 经 profile 工具的 result 摘要天然呈现）
  ③敏感类目先问再存（SENSITIVE_HINTS：写入敏感分区时 result 要求助手先问）
  ④「暂停画像学习」开关（paused=True 时后台总结与工具写入都停，已有内容保留）

结构：作家级（跨书）sections_json 分区 naming/pet_peeves/pacing/style/freeform；
书级沿用既有书设置不另起炉灶。定期总结＝后台任务（autotitle 模式：非阻塞/防重入/
失败静默），数据源＝writer_profile_events（采纳/拒绝/修改/对话收集）。
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import and_, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from models.assistant import WriterProfile, WriterProfileEvent, WriterProfileSummaryJob

logger = logging.getLogger(__name__)

# 定期总结触发：事件数达到该值即总结一轮（env 可调）
SUMMARY_EVERY_EVENTS = 20
# 敏感类目：先问再存（openwriter 保守保存纪律 agent.py L84-86 同款）
SENSITIVE_KEYS = ("income", "contract", "identity", "red_line")
SENSITIVE_NOTICE = "（这条涉及敏感信息——先跟你确认：要记进画像吗？）"

_PROFILE_SECTIONS = ("naming", "pet_peeves", "pacing", "style", "freeform")

# ── 画像总结持久 job 常量（3.3）──────────────────────────────────────
SUMMARY_JOB_STATUS_PENDING = "pending"
SUMMARY_JOB_STATUS_RUNNING = "running"
SUMMARY_JOB_STATUS_DONE = "done"
SUMMARY_JOB_STATUS_FAILED = "failed"
SUMMARY_JOB_STATUS_CANCELLED = "cancelled"
SUMMARY_JOB_LEASE_SECONDS = 120
SUMMARY_JOB_MAX_ATTEMPTS = 5
SUMMARY_JOB_BACKOFF_BASE_SECONDS = 60
SUMMARY_JOB_BACKOFF_MAX_SECONDS = 3600
SUMMARY_JOB_BATCH_LIMIT = 60


def _as_utc_naive(value: datetime | None) -> datetime:
    """UTC naive；aware 输入规范化为 UTC naive。"""
    if value is None:
        return datetime.now(UTC).replace(tzinfo=None)
    if value.tzinfo is not None:
        return value.astimezone(UTC).replace(tzinfo=None)
    return value


def _now() -> str:
    # 3.3 起统一 UTC naive；微秒精度让“清空水位 → 新事件”同秒也不误判。
    return datetime.now(UTC).replace(tzinfo=None).strftime("%Y-%m-%d %H:%M:%S.%f")


def _parse_event_time(text: str) -> datetime | None:
    raw = (text or "").strip().replace("T", " ")
    if not raw:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(raw[:26], fmt)
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(raw)
    except ValueError:
        return None


async def get_or_create_profile(
    db: AsyncSession, user_id: str, *, commit: bool = True
) -> WriterProfile:
    row = (
        await db.scalars(select(WriterProfile).where(WriterProfile.user_id == user_id))
    ).first()
    if row is not None:
        return row
    row = WriterProfile(
        user_id=user_id, sections_json="{}", paused=False, updated_at=_now()
    )
    try:
        # 并发首次访画像：savepoint 吸收 user_id 主键冲突后重读，避免双写报错。
        async with db.begin_nested():
            db.add(row)
            await db.flush()
    except IntegrityError:
        row = (
            await db.scalars(
                select(WriterProfile).where(WriterProfile.user_id == user_id)
            )
        ).first()
        if row is None:
            raise
        return row
    if commit:
        await db.commit()
        await db.refresh(row)
    return row


async def load_sections(db: AsyncSession, user_id: str) -> dict[str, Any]:
    row = await get_or_create_profile(db, user_id)
    try:
        data = json.loads(row.sections_json or "{}")
    except json.JSONDecodeError:
        data = {}
    return data if isinstance(data, dict) else {}


async def record_event(
    db: AsyncSession,
    *,
    user_id: str,
    novel_id: str = "",
    kind: str,
    payload: dict[str, Any] | None = None,
    commit: bool = True,
) -> None:
    """画像行为事件（采纳/拒绝/修改/对话收集/总结）——定期总结的数据源。"""
    db.add(
        WriterProfileEvent(
            id=uuid.uuid4().hex,
            user_id=user_id,
            novel_id=novel_id or "",
            kind=kind,
            payload_json=json.dumps(payload or {}, ensure_ascii=False),
            created_at=_now(),
        )
    )
    if commit:
        await db.commit()
    else:
        await db.flush()


async def update_sections(
    db: AsyncSession,
    *,
    user_id: str,
    novel_id: str = "",
    updates: dict[str, Any],
    kind: str = "chat_collect",
    commit: bool = True,
    sensitive_confirmed: bool = False,
) -> dict[str, Any]:
    """合并写入画像分区（dict 深合并一层；list 追加去重）。写事件入账。

    返回给助手的结果含透明告知与敏感提示——调用方（工具）直接把它给作家看。
    """
    if not updates:
        return {"ok": False, "notice": "没有要记的内容。"}
    row = await get_or_create_profile(db, user_id, commit=commit)
    if row.paused and kind != "manual":
        # 「暂停画像学习」只拦自动/工具/API 写入；作者手动编辑（kind=manual）
        # 永远可用。书级 writing_rule 不受此开关控制。
        if commit:
            await db.commit()
        return {
            "ok": False,
            "skipped": "paused",
            "paused": True,
            "notice": "画像学习已暂停：这次没有更新画像。恢复学习后可继续，或到画像页手动编辑。",
        }
    sections = await load_sections(db, user_id)
    sensitive_hit = [k for k in updates if k in SENSITIVE_KEYS]
    if sensitive_hit and kind != "manual" and not sensitive_confirmed:
        # 敏感类画像（收入/合同/身份/红线…）先问后存：生成 profile_proposal
        # pending，确认前绝不写入画像；manual 是作者本人手填/编辑，不受此限。
        from assistant import agent_interaction_service as interactions

        proposal_text = json.dumps(updates, ensure_ascii=False, sort_keys=True)
        created = await interactions.create_interaction(
            db,
            user_id=user_id,
            kind=interactions.KIND_PROFILE_PROPOSAL,
            original_text=proposal_text,
            final_text=proposal_text,
            novel_id=novel_id or None,
            extra_payload={
                "profile_updates": updates,
                "sensitive_keys": sensitive_hit,
            },
        )
        if commit:
            await db.commit()
        return {
            "ok": True,
            "notice": (
                "这条涉及敏感信息——已生成待确认卡，确认前不会写入画像；"
                "请在卡片上确认或修改后再保存。"
            ),
            "sensitive": True,
            "pending": True,
            "interaction_id": created.interaction.id,
        }
    for key, value in updates.items():
        section = key if key in _PROFILE_SECTIONS else "freeform"
        existing = sections.get(section)
        if isinstance(existing, dict) and isinstance(value, dict):
            existing.update({k: v for k, v in value.items()})
            sections[section] = existing
        elif isinstance(existing, list) and isinstance(value, list):
            merged = list(existing)
            for item in value:
                if item not in merged:
                    merged.append(item)
            sections[section] = merged
        else:
            sections[section] = value
    row.sections_json = json.dumps(sections, ensure_ascii=False)
    row.updated_at = _now()
    await db.flush()
    await record_event(
        db, user_id=user_id, novel_id=novel_id, kind=kind, payload=updates,
        commit=commit,
    )
    notice = "已记进画像：" + "、".join(f"{k}" for k in updates)
    if sensitive_hit:
        notice += SENSITIVE_NOTICE
    return {"ok": True, "notice": notice, "sensitive": bool(sensitive_hit)}


async def clear_profile(
    db: AsyncSession, user_id: str, *, now: datetime | None = None
) -> None:
    """一键清空（写 cleared_at 水位；待处理画像提案转 withdrawn）。"""
    from assistant.agent_scope_service import clear_profile_state

    await clear_profile_state(db, user_id=user_id, now=now)
    await db.commit()


async def set_paused(db: AsyncSession, user_id: str, paused: bool) -> None:
    """「暂停画像学习」开关（即时生效；已有内容保留）。"""
    from assistant.agent_scope_service import set_profile_paused

    await set_profile_paused(db, user_id=user_id, paused=paused)
    await db.commit()



async def apply_approved_profile_proposal(
    db: AsyncSession, interaction: Any, *, now: datetime | None = None
) -> dict[str, Any] | None:
    """作者确认/改后确认 profile_proposal 后，写入画像（同事务；只影响后续起草）。"""
    if interaction is None:
        return None
    if getattr(interaction, "kind", "") != "profile_proposal":
        return None
    if getattr(interaction, "status", "") != "approved":
        return None
    try:
        payload = json.loads(interaction.payload_json or "{}")
    except (TypeError, ValueError):
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    original = str(payload.get("original_text") or "")
    final = str(payload.get("final_text") or original or "").strip()
    if not final:
        return None
    updates: dict[str, Any] | None = None
    raw_updates = payload.get("profile_updates")
    if final == original and isinstance(raw_updates, dict) and raw_updates:
        updates = dict(raw_updates)
    if updates is None:
        try:
            parsed = json.loads(final)
        except (TypeError, ValueError):
            parsed = None
        if isinstance(parsed, dict) and parsed:
            updates = parsed
    if updates is None:
        # 作者把卡改成自由文本：单键敏感项保留原键名，否则进 freeform。
        if isinstance(raw_updates, dict) and len(raw_updates) == 1:
            updates = {next(iter(raw_updates)): final}
        else:
            updates = {"freeform": final}
    return await update_sections(
        db, user_id=interaction.user_id,
        novel_id=interaction.novel_id or "", updates=updates,
        kind="profile_proposal", commit=False, sensitive_confirmed=True,
    )

# ── 画像总结持久 job（3.3）─────────────────────────────────────────


async def _eligible_profile_events(
    db: AsyncSession, user_id: str, cleared_at: datetime | None
) -> list[WriterProfileEvent]:
    """未总结且晚于 cleared_at 的画像事件，按时间/ID 稳定排序。"""
    all_events = list((await db.scalars(
        select(WriterProfileEvent)
        .where(
            WriterProfileEvent.user_id == user_id,
            WriterProfileEvent.kind.not_in(("summary",)),
        )
        .order_by(WriterProfileEvent.created_at, WriterProfileEvent.id)
    )).all())
    if cleared_at is None:
        return all_events
    out: list[WriterProfileEvent] = []
    for e in all_events:
        created = _parse_event_time(e.created_at)
        if created is not None and created > cleared_at:
            out.append(e)
    return out


def _summary_job_to_dict(job: WriterProfileSummaryJob) -> dict[str, Any]:
    try:
        event_ids = json.loads(job.event_ids_json or "[]")
    except (TypeError, ValueError):
        event_ids = []
    return {
        "id": job.id,
        "user_id": job.user_id,
        "novel_id": job.novel_id,
        "status": job.status,
        "event_count": int(job.event_count or 0),
        "event_ids": event_ids if isinstance(event_ids, list) else [],
        "attempts": int(job.attempts or 0),
        "lease_owner": job.lease_owner,
        "lease_until": job.lease_until.isoformat() if job.lease_until else None,
        "next_attempt_at": (
            job.next_attempt_at.isoformat() if job.next_attempt_at else None
        ),
        "last_error": job.last_error,
        "result": json.loads(job.result_json) if job.result_json else None,
        "created_at": job.created_at.isoformat() if job.created_at else None,
        "updated_at": job.updated_at.isoformat() if job.updated_at else None,
        "completed_at": job.completed_at.isoformat() if job.completed_at else None,
    }


async def enqueue_profile_summary_job(
    db: AsyncSession,
    *,
    user_id: str,
    novel_id: str = "",
    now: datetime | None = None,
    force: bool = False,
    commit: bool = True,
) -> WriterProfileSummaryJob | None:
    """按未总结事件阈值创建持久 job；已有 pending/running 时去重返回该 job。

    ``force=True`` 可忽略阈值（运维/测试）；仍需至少 1 条有效事件。
    不能替作者重建已清空画像：events 过滤在 ``cleared_at`` 之后。
    """
    ts = _as_utc_naive(now)
    row = await get_or_create_profile(db, user_id, commit=False)
    if row.paused:
        if commit:
            await db.commit()
        return None
    events = await _eligible_profile_events(db, user_id, row.cleared_at)
    if not force and len(events) < SUMMARY_EVERY_EVENTS:
        if commit:
            await db.commit()
        return None
    active = (await db.scalars(
        select(WriterProfileSummaryJob)
        .where(
            WriterProfileSummaryJob.user_id == user_id,
            WriterProfileSummaryJob.status.in_(
                (SUMMARY_JOB_STATUS_PENDING, SUMMARY_JOB_STATUS_RUNNING)
            ),
        )
        .order_by(WriterProfileSummaryJob.created_at, WriterProfileSummaryJob.id)
        .limit(1)
    )).first()
    if active is not None:
        return active
    ids = [e.id for e in events[:SUMMARY_JOB_BATCH_LIMIT]]
    if not ids:
        if commit:
            await db.commit()
        return None
    job = WriterProfileSummaryJob(
        id=uuid.uuid4().hex,
        user_id=user_id,
        novel_id=novel_id or "",
        status=SUMMARY_JOB_STATUS_PENDING,
        event_ids_json=json.dumps(ids),
        event_count=len(ids),
        attempts=0,
        next_attempt_at=ts,
        created_at=ts,
        updated_at=ts,
    )
    db.add(job)
    if commit:
        try:
            await db.commit()
        except IntegrityError:
            # 并发 enqueue 同时过了上面的 select 检查：唯一 active-user 部分索引
            # 只放行一条；回滚本事务后重新返回已落库的 active job（同批去重）。
            await db.rollback()
            existing_active = (await db.scalars(
                select(WriterProfileSummaryJob)
                .where(
                    WriterProfileSummaryJob.user_id == user_id,
                    WriterProfileSummaryJob.status.in_(
                        (SUMMARY_JOB_STATUS_PENDING, SUMMARY_JOB_STATUS_RUNNING)
                    ),
                )
                .order_by(WriterProfileSummaryJob.created_at, WriterProfileSummaryJob.id)
                .limit(1)
            )).first()
            if existing_active is not None:
                return existing_active
            raise
        await db.refresh(job)
    else:
        await db.flush()
    return job


async def claim_profile_summary_job(
    db: AsyncSession,
    *,
    worker_id: str,
    now: datetime | None = None,
    job_id: str | None = None,
    user_id: str | None = None,
    lease_seconds: int = SUMMARY_JOB_LEASE_SECONDS,
) -> WriterProfileSummaryJob | None:
    """原子 claim 一条 due job（条件 UPDATE；并发只有一个 worker 成功）。

    claimable：pending；或 running 但 lease 已过（进程重启/中途崩溃恢复）。
    ``next_attempt_at <= now``（失败退避未到则不可领）。成功时 attempts+1
    并写 lease_owner/lease_until；提交后其它 worker 的相同 UPDATE rowcount=0。
    """
    if not str(worker_id or "").strip():
        raise ValueError("worker_id 不能为空")
    ts = _as_utc_naive(now)
    lease_until = ts + timedelta(seconds=max(1, int(lease_seconds)))
    due = or_(
        WriterProfileSummaryJob.next_attempt_at.is_(None),
        WriterProfileSummaryJob.next_attempt_at <= ts,
    )
    claimable = or_(
        WriterProfileSummaryJob.status == SUMMARY_JOB_STATUS_PENDING,
        and_(
            WriterProfileSummaryJob.status == SUMMARY_JOB_STATUS_RUNNING,
            or_(
                WriterProfileSummaryJob.lease_until.is_(None),
                WriterProfileSummaryJob.lease_until <= ts,
            ),
        ),
    )
    # 暂停画像学习：不 claim 该 user 的 job；恢复后才重新可领（旧结果不写回）。
    paused_users = select(WriterProfile.user_id).where(WriterProfile.paused.is_(True))
    conditions = [due, claimable, WriterProfileSummaryJob.user_id.notin_(paused_users)]
    if job_id is not None:
        conditions.append(WriterProfileSummaryJob.id == job_id)
    if user_id is not None:
        conditions.append(WriterProfileSummaryJob.user_id == user_id)
    candidate_id = (await db.scalars(
        select(WriterProfileSummaryJob.id)
        .where(*conditions)
        .order_by(
            WriterProfileSummaryJob.created_at, WriterProfileSummaryJob.id
        )
        .limit(1)
    )).first()
    if candidate_id is None:
        return None
    result = await db.execute(
        update(WriterProfileSummaryJob)
        .where(WriterProfileSummaryJob.id == candidate_id, *conditions)
        .values(
            status=SUMMARY_JOB_STATUS_RUNNING,
            lease_owner=str(worker_id),
            lease_until=lease_until,
            attempts=WriterProfileSummaryJob.attempts + 1,
            next_attempt_at=None,
            updated_at=ts,
        )
        .execution_options(synchronize_session=False)
    )
    if int(result.rowcount or 0) != 1:
        return None
    await db.commit()
    job = await db.get(WriterProfileSummaryJob, candidate_id)
    if job is not None:
        await db.refresh(job)
    return job


def _close_summary_job(
    job: WriterProfileSummaryJob,
    *,
    status: str,
    now: datetime,
    result: dict[str, Any] | None = None,
    error: str | None = None,
) -> None:
    job.status = status
    job.lease_owner = None
    job.lease_until = None
    job.next_attempt_at = None
    job.updated_at = now
    job.completed_at = now
    job.last_error = error
    if result is not None:
        job.result_json = json.dumps(result, ensure_ascii=False)
    else:
        job.result_json = None


def _mark_summary_job_failed_or_retry(
    job: WriterProfileSummaryJob, *, now: datetime, error: str
) -> None:
    """失败静默：attempts 未到上限→pending+指数退避；到上限→failed。"""
    attempts = max(1, int(job.attempts or 0))
    job.last_error = str(error)[:2000]
    job.lease_owner = None
    job.lease_until = None
    job.updated_at = now
    job.result_json = None
    if attempts >= SUMMARY_JOB_MAX_ATTEMPTS:
        job.status = SUMMARY_JOB_STATUS_FAILED
        job.next_attempt_at = None
        job.completed_at = now
        return
    delay = min(
        SUMMARY_JOB_BACKOFF_MAX_SECONDS,
        SUMMARY_JOB_BACKOFF_BASE_SECONDS * (2 ** (attempts - 1)),
    )
    job.status = SUMMARY_JOB_STATUS_PENDING
    job.next_attempt_at = now + timedelta(seconds=delay)
    job.completed_at = None


def _summary_prompt_parts(sections_text: str, digest: str) -> tuple[str, str]:
    from assistant.prompt_text import layers

    pack = layers(
        "assistant_profile_summary", sections=sections_text, events=digest
    )
    if pack:
        return pack
    system = (
        "你在维护一位网文作家的画像（让 AI 搭档越用越懂作家）。"
        "根据下面的行为记录，输出要合并进画像的增量要点 JSON："
        '{"naming": str|dict, "pet_peeves": [str], "pacing": str, "style": str, '
        '"freeform": str}。只输出 JSON。没有把握的分区输出空串/空表。'
    )
    user_text = f"当前画像：{sections_text}\n\n近期行为记录：\n{digest}"
    return system, user_text


async def process_profile_summary_job(
    db: AsyncSession,
    job: WriterProfileSummaryJob,
    *,
    complete_fn: Any,
    now: datetime | None = None,
) -> dict[str, Any]:
    """处理一条已 claim 的 job：复核水位/暂停 → digest → LLM → merge → done。

    失败不冒泡（静默重试/退避）；清空/暂停在加载事件、生成之后都复核，旧结果
    不写回。事件只在成功时打 ``kind=summary`` 标记（保留审计，不再入 digest）。
    """
    ts = _as_utc_naive(now)
    job_id = job.id
    try:
        # 调用方可能传入另一 session（或已关闭 session）的 job 对象；以当前
        # session 的持久行为准，避免 detached 对象的状态修改丢写。
        job = await db.get(WriterProfileSummaryJob, job_id)
        if job is None:
            return {"skipped": "job_missing", "job_id": job_id}
        await db.refresh(job)
        if job.status == SUMMARY_JOB_STATUS_CANCELLED:
            return {"skipped": "job_cancelled", "job_id": job_id}
        if job.status != SUMMARY_JOB_STATUS_RUNNING:
            return {"skipped": "not_claimed", "job_id": job_id}
        user_id = job.user_id
        profile_row = await db.get(WriterProfile, user_id)
        if profile_row is None:
            _close_summary_job(job, status=SUMMARY_JOB_STATUS_CANCELLED, now=ts,
                               result={"reason": "profile_missing"})
            await db.commit()
            return {"skipped": "profile_missing", "job_id": job_id}
        if profile_row.paused:
            job.status = SUMMARY_JOB_STATUS_PENDING
            job.attempts = max(0, int(job.attempts or 0) - 1)
            job.lease_owner = None
            job.lease_until = None
            job.next_attempt_at = ts
            job.updated_at = ts
            await db.commit()
            return {"skipped": "paused", "job_id": job_id}
        cleared_before = profile_row.cleared_at
        try:
            ids = json.loads(job.event_ids_json or "[]")
        except (TypeError, ValueError):
            ids = []
        if not isinstance(ids, list):
            ids = []
        events = []
        if ids:
            events = list((await db.scalars(
                select(WriterProfileEvent)
                .where(
                    WriterProfileEvent.id.in_([str(x) for x in ids]),
                    WriterProfileEvent.user_id == user_id,
                )
                .order_by(WriterProfileEvent.created_at, WriterProfileEvent.id)
            )).all())
        eligible: list[WriterProfileEvent] = []
        for e in events:
            if e.kind == "summary":
                continue
            if cleared_before is not None:
                created = _parse_event_time(e.created_at)
                if created is None or created <= cleared_before:
                    continue
            eligible.append(e)
        sections_text = profile_row.sections_json or "{}"
        digest = "\n".join(
            f"- [{e.kind}] {(e.payload_json or '')[:180]}" for e in eligible
        )
        # 读完快照后先结束只读事务，不持有 SQLite 读锁等待模型；完成后再复核。
        await db.commit()
        job = await db.get(WriterProfileSummaryJob, job_id)
        profile_row = await db.get(WriterProfile, user_id)
        if job is None:  # pragma: no cover - job 不应消失
            return {"skipped": "job_missing", "job_id": job_id}
        await db.refresh(job)
        await db.refresh(profile_row)
        if job.status != SUMMARY_JOB_STATUS_RUNNING:
            return {"skipped": "job_cancelled", "job_id": job_id}
        if not eligible:
            _close_summary_job(job, status=SUMMARY_JOB_STATUS_DONE, now=ts,
                               result={"covered": 0, "reason": "cleared_or_consumed"})
            await db.commit()
            return {"skipped": "no_eligible_events", "job_id": job_id}
        system, user_text = _summary_prompt_parts(sections_text, digest)
        try:
            raw = await complete_fn(system, user_text)
            parsed = json.loads(raw) if raw else None
            if not isinstance(parsed, dict):
                raise TypeError("summary not a dict")
        except Exception as e:  # noqa: BLE001——总结失败静默（不阻塞对话、不冒泡）
            logger.info("profile summarize failed (silent): %s", e)
            await db.rollback()
            fresh = await db.get(WriterProfileSummaryJob, job_id)
            if fresh is not None and fresh.status == SUMMARY_JOB_STATUS_RUNNING:
                _mark_summary_job_failed_or_retry(fresh, now=ts, error=str(e))
                await db.commit()
            return {"error": str(e), "job_id": job_id}

        # 生成完成后复核：清空水位变化、暂停、或 job 已被清空取消 → 旧结果作废
        await db.refresh(job)
        await db.refresh(profile_row)
        if job.status != SUMMARY_JOB_STATUS_RUNNING:
            await db.rollback()
            return {"skipped": "job_cancelled", "job_id": job_id}
        if profile_row.paused:
            job.status = SUMMARY_JOB_STATUS_PENDING
            job.attempts = max(0, int(job.attempts or 0) - 1)
            job.lease_owner = None
            job.lease_until = None
            job.next_attempt_at = ts
            job.updated_at = ts
            await db.commit()
            return {"skipped": "paused", "job_id": job_id}
        if profile_row.cleared_at != cleared_before:
            _close_summary_job(job, status=SUMMARY_JOB_STATUS_CANCELLED, now=ts,
                               result={"reason": "cleared_during_summary"})
            await db.commit()
            return {"skipped": "cleared", "job_id": job_id}

        remaining = list((await db.scalars(
            select(WriterProfileEvent)
            .where(
                WriterProfileEvent.id.in_([e.id for e in eligible]),
                WriterProfileEvent.user_id == user_id,
                WriterProfileEvent.kind.not_in(("summary",)),
            )
        )).all())
        if not remaining:
            _close_summary_job(job, status=SUMMARY_JOB_STATUS_DONE, now=ts,
                               result={"covered": 0, "reason": "already_consumed"})
            await db.commit()
            return {"skipped": "no_eligible_events", "job_id": job_id}

        result = await update_sections(
            db, user_id=user_id, novel_id=job.novel_id or "",
            updates=parsed, kind="summary", commit=False,
        )
        covered = len(remaining)
        for e in remaining:
            try:
                payload = json.loads(e.payload_json or "{}")
            except json.JSONDecodeError:
                payload = {}
            if not isinstance(payload, dict):
                payload = {}
            payload["summarized"] = True
            e.kind = "summary"
            e.payload_json = json.dumps(payload, ensure_ascii=False)
        await db.flush()
        await record_event(
            db, user_id=user_id, novel_id=job.novel_id or "", kind="summary",
            payload={"covered": covered, "result": result.get("ok", False)},
            commit=False,
        )
        _close_summary_job(job, status=SUMMARY_JOB_STATUS_DONE, now=ts,
                           result={"covered": covered})
        await db.commit()
        return {"ok": True, "covered": covered, "job_id": job_id}
    except Exception as e:  # noqa: BLE001——job 失败静默，交回重试/退避
        logger.info("profile summary job failed (silent): %s", e)
        try:
            await db.rollback()
        except Exception:  # noqa: BLE001
            pass
        try:
            fresh = await db.get(WriterProfileSummaryJob, job_id)
            if fresh is not None and fresh.status == SUMMARY_JOB_STATUS_RUNNING:
                _mark_summary_job_failed_or_retry(fresh, now=ts, error=str(e))
                await db.commit()
        except Exception:  # noqa: BLE001
            logger.info("profile summary job failure write failed")
        return {"error": str(e), "job_id": job_id}


async def run_profile_summary_worker(
    db: AsyncSession,
    *,
    worker_id: str,
    complete_fn: Any,
    now: datetime | None = None,
    limit: int = 1,
    user_id: str | None = None,
    lease_seconds: int = SUMMARY_JOB_LEASE_SECONDS,
) -> list[dict[str, Any]]:
    """worker/runner：循环 claim due job 并处理（最多 limit 条；返回结果列表）。

    适合后台定时/进程入口；``complete_fn(system,user_text)->str`` 注入模型调用。
    没有 due job 返回 []；失败的 job 已写回 pending+退避，不抛异常。
    """
    results: list[dict[str, Any]] = []
    for _ in range(max(0, int(limit))):
        job = await claim_profile_summary_job(
            db, worker_id=worker_id, now=now, user_id=user_id,
            lease_seconds=lease_seconds,
        )
        if job is None:
            break
        results.append(await process_profile_summary_job(
            db, job, complete_fn=complete_fn, now=now,
        ))
    return results


async def run_profile_summary_job(
    db: AsyncSession,
    *,
    worker_id: str,
    complete_fn: Any,
    now: datetime | None = None,
    user_id: str | None = None,
    job_id: str | None = None,
) -> dict[str, Any] | None:
    """单条 claim+process convenience；无 due job 返回 None。"""
    job = await claim_profile_summary_job(
        db, worker_id=worker_id, now=now, user_id=user_id, job_id=job_id,
    )
    if job is None:
        return None
    return await process_profile_summary_job(db, job, complete_fn=complete_fn, now=now)


async def maybe_summarize(
    db: AsyncSession,
    *,
    user_id: str,
    novel_id: str,
    complete_fn: Any,
) -> dict[str, Any]:
    """后台调用点兼容入口：阈值 → 持久 job enqueue → claim → process。

    返回形状兼容旧调用（below_threshold/paused/ok/error；额外带 job_id）。
    """
    row = await get_or_create_profile(db, user_id)
    if row.paused:
        return {"skipped": "paused"}
    events = await _eligible_profile_events(db, user_id, row.cleared_at)
    pending = len(events)
    if pending < SUMMARY_EVERY_EVENTS:
        return {"skipped": "below_threshold", "pending": pending}
    job = await enqueue_profile_summary_job(
        db, user_id=user_id, novel_id=novel_id, now=None, commit=True,
    )
    if job is None:
        return {"skipped": "below_threshold", "pending": pending}
    claimed = await claim_profile_summary_job(
        db, worker_id="inline-profile-summary", now=None, job_id=job.id,
    )
    if claimed is None:
        return {"skipped": "already_running", "job_id": job.id}
    result = await process_profile_summary_job(
        db, claimed, complete_fn=complete_fn
    )
    # 保留 3.3 前的 maybe_summarize 返回契约（job id/细节在 worker API 上）。
    if result.get("ok"):
        return {"ok": True, "covered": int(result.get("covered") or 0)}
    if result.get("error"):
        return {"error": str(result["error"])}
    return result
