"""c-agent-context-compaction 2.1/2.3: durable compaction + manual /compact.

覆盖：单次/二次压缩、covered seq、安全切割（tool 配对/未收口尾部）、长用户
消息、失败不留假摘要、未闭合 start 不生效、手动命令空闲守卫（active/paused/
held）、幂等/replay、命令不进消息历史、无内容、projector/capacity 识别摘要、
usage 记录、fence/generation 拒绝与命令 scope/permission。
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta

import pytest
from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import models  # noqa: F401
from assistant import agent_command_service as cmd
from assistant import agent_compaction_service as compaction_service
from assistant import agent_context_service as context_service
from assistant import agent_fence_service as fence
from assistant import agent_queue_service as queue
from assistant import agent_repository as repo
from assistant import agent_snapshot_service as snapshot_service
from assistant.agent_budget_service import RunBudgetTracker
from assistant.agent_runtime_limits import RuntimeLimits
from db import Base
from models.agent_runtime import (
    AgentCommand,
    AgentCompaction,
    AgentEvent,
    AgentInbox,
    AgentMessage,
    AgentRequest,
)
from models.api_config import ApiConfig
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


def _run(tmp_path, scenario, name="agent_compaction.db"):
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


async def _count(db, model, *where) -> int:
    stmt = select(func.count()).select_from(model)
    if where:
        stmt = stmt.where(*where)
    return int((await db.scalar(stmt)) or 0)


async def _seed_conversation(
    factory,
    tmp_path,
    specs,
    *,
    user_id="u1",
    novel_id="n1",
    thread_key="tab",
    ai_model="deepseek-chat",
):
    async with factory() as db:
        if await db.get(Novel, novel_id) is None:
            db.add(
                Novel(
                    id=novel_id,
                    user_id=user_id,
                    name="测试书",
                    slug=f"slug-{novel_id}",
                    root_path=str(tmp_path / "novel-root"),
                    ai_config_id="cfg1",
                    ai_model=ai_model,
                )
            )
        if await db.get(ApiConfig, "cfg1") is None:
            db.add(
                ApiConfig(
                    id="cfg1",
                    user_id=user_id,
                    name="deepseek",
                    vendor="deepseek",
                    api_format="openai",
                    models=json.dumps([ai_model]),
                )
            )
        await db.commit()
    async with factory() as db:
        session = await repo.create_session(
            db,
            user_id=user_id,
            novel_id=novel_id,
            thread_key=thread_key,
            make_current=True,
            now=_t(0),
        )
        session_id = str(session.id)
        await _append_messages(db, session_id, specs, user_id=user_id)
        await db.commit()
    return session_id


async def _append_messages(db, session_id, specs, *, user_id="u1"):
    for spec in specs:
        kwargs = dict(spec)
        kwargs.setdefault("kind", "text")
        kwargs.setdefault("run_id", "r1")
        await repo.append_message(
            db, session_id, user_id=user_id, **kwargs
        )


async def _messages(db, session_id):
    return list(
        (
            await db.scalars(
                select(AgentMessage)
                .where(AgentMessage.session_id == session_id)
                .order_by(AgentMessage.seq)
            )
        ).all()
    )


async def _events(db, session_id):
    return list(
        (
            await db.scalars(
                select(AgentEvent)
                .where(AgentEvent.session_id == session_id)
                .order_by(AgentEvent.session_seq)
            )
        ).all()
    )


async def _compaction_rows(db, session_id):
    return list(
        (
            await db.scalars(
                select(AgentCompaction)
                .where(AgentCompaction.session_id == session_id)
                .order_by(AgentCompaction.covered_through_seq)
            )
        ).all()
    )


async def _request_rows(db, session_id):
    return list(
        (
            await db.scalars(
                select(AgentRequest)
                .where(AgentRequest.session_id == session_id)
                .order_by(AgentRequest.created_at, AgentRequest.id)
            )
        ).all()
    )


def _payload(row) -> dict:
    return json.loads(row.payload_json or "{}")


class FakeChatClient:
    def __init__(self, replies=None, *, usage=None, exc=None, sleep=0.0):
        self.replies = list(replies) if replies is not None else ["FAKE-SUMMARY"]
        self.usage = dict(usage) if usage is not None else None
        self.exc = exc
        self.sleep = sleep
        self.calls: list[dict] = []
        self._model = "deepseek-chat"
        self._provider = "openai"

    async def chat(
        self,
        *,
        model,
        system,
        messages,
        max_tokens=4096,
        usage=None,
        operation="",
        **kwargs,
    ):
        self.calls.append(
            {
                "model": model,
                "system": system,
                "messages": messages,
                "max_tokens": max_tokens,
                "operation": operation,
            }
        )
        if self.sleep:
            await asyncio.sleep(self.sleep)
        if self.exc is not None:
            raise self.exc
        if len(self.replies) > 1:
            text = self.replies.pop(0)
        else:
            text = self.replies[0] if self.replies else ""
        if usage is not None and self.usage is not None:
            usage.update(self.usage)
        return text


def _monkeypatch_client(monkeypatch, client):
    async def _create(db, **kwargs):
        return client

    monkeypatch.setattr(
        compaction_service, "_create_summary_client", _create
    )


# ── 2.1 记录 / 二次压缩 / 安全切割 / 失败 ────────────────────────────


async def _single_and_second_compaction_scenario(factory, tmp_path):
    long_user = "旧问题" * 3000
    long_assistant = "旧回答" * 3000
    sid = await _seed_conversation(
        factory,
        tmp_path,
        [
            {"role": "user", "content": long_user},
            {"role": "assistant", "content": long_assistant},
            {"role": "user", "content": "第二问"},
            {"role": "assistant", "content": "第二答"},
        ],
    )
    fake = FakeChatClient(
        ["SUMMARY-ONE", "SUMMARY-TWO"],
        usage={"tokens_in": 11, "tokens_out": 7},
    )
    async with factory() as db:
        before_cap = await context_service.context_capacity_provider(
            db=db, user_id="u1", novel_id="n1", thread_key="tab", session_id=sid
        )
        assert before_cap is not None
        result = await compaction_service.compact_session(
            db,
            session_id=sid,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            trigger=compaction_service.TRIGGER_MANUAL,
            command_id="manual-1",
            now=_t(2),
            client=fake,
        )
        await db.commit()

        assert result.outcome == "compacted"
        assert result.applied is True
        assert result.covered_through_seq == 4
        assert result.previous_covered_through_seq == 0
        assert result.model == "deepseek-chat"
        assert result.before is not None and result.after is not None
        assert result.after["estimated_tokens"] < result.before["estimated_tokens"]
        assert result.usage == {"tokens_in": 11, "tokens_out": 7}
        assert result.usage_reported is True
        assert result.request_id
        assert result.command_id == "manual-1"

        rows = await _compaction_rows(db, sid)
        assert len(rows) == 1
        row = rows[0]
        assert row.id == result.compaction_id
        assert row.session_id == sid
        assert row.covered_through_seq == 4
        assert row.summary_text == "SUMMARY-ONE"
        assert row.model == "deepseek-chat"
        assert row.created_at == _t(2)
        assert row.working_state is None or isinstance(row.working_state, str)

        events = await _events(db, sid)
        assert [e.type for e in events] == [
            compaction_service.EVENT_COMPACTION_START,
            compaction_service.EVENT_COMPACTION_SUMMARY,
            compaction_service.EVENT_COMPACTION_END,
        ]
        start_payload = _payload(events[0])
        summary_payload = _payload(events[1])
        end_payload = _payload(events[2])
        assert start_payload["compaction_id"] == row.id
        assert start_payload["covered_through_seq"] == 4
        assert start_payload["previous_covered_through_seq"] == 0
        assert summary_payload["usage"] == {"tokens_in": 11, "tokens_out": 7}
        assert summary_payload["summary_chars"] == len("SUMMARY-ONE")
        assert summary_payload["request_id"] == result.request_id
        assert end_payload["status"] == "completed"
        # 事件不泄漏摘要正文/原始对话/system prompt。
        for ev in events:
            dumped = json.dumps(_payload(ev), ensure_ascii=False)
            assert "SUMMARY-ONE" not in dumped
            assert "旧问题" not in dumped
            assert "旧回答" not in dumped
            assert "summary_text" not in dumped

        requests = await _request_rows(db, sid)
        assert len(requests) == 1
        req = requests[0]
        assert req.run_id is None
        assert req.attempt_id is None
        assert req.provider == "openai"
        assert req.model == "deepseek-chat"
        assert req.max_output == 3000
        assert req.prompt_pack_version == "assistant_compact"
        usage_json = json.loads(req.usage_json)
        assert usage_json["tokens_in"] == 11
        assert usage_json["tokens_out"] == 7
        assert usage_json["operation"] == "assistant_compact"
        assert usage_json["source"] == "manual"
        assert usage_json["command_id"] == "manual-1"
        assert usage_json["compaction_id"] == row.id
        assert len(fake.calls) == 1
        assert fake.calls[0]["operation"] == "assistant_compact"
        assert fake.calls[0]["max_tokens"] == 3000
        # 摘要 span 使用 canonical 投影，不是旧 router transcript。
        user_span = fake.calls[0]["messages"][0]["content"]
        assert "旧问题" in user_span
        assert "旧回答" in user_span

        latest = await compaction_service.get_latest_compaction(db, sid)
        assert latest is not None and latest.id == row.id
        coverage = await compaction_service.get_compaction_coverage(db, sid)
        assert coverage["compaction_id"] == row.id
        assert coverage["covered_through_seq"] == 4
        assert coverage["latest_message_seq"] == 4
        assert coverage["uncovered_messages"] == 0
        assert coverage["compactions"] == 1
        assert coverage["latest"]["summary_text"] == "SUMMARY-ONE"
        serialized = compaction_service.serialize_compaction(row)
        assert serialized["id"] == row.id
        assert serialized["covered_through_seq"] == 4
        assert serialized["valid"] is True
        assert serialized["summary_text"] == "SUMMARY-ONE"
        assert serialized["created_at"] == _t(2).isoformat()

        messages = await _messages(db, sid)
        compactions = await compaction_service.list_compactions(db, sid)
        projected = context_service.project_canonical_context(
            messages, compactions=compactions, native=False
        )
        assert projected.covered_through_seq == 4
        assert projected.compaction_id == row.id
        assert len(projected.messages) == 1
        assert "<compacted-history>" in projected.messages[0]["content"]
        assert "SUMMARY-ONE" in projected.messages[0]["content"]
        assert "旧问题" not in json.dumps(projected.messages, ensure_ascii=False)

        after_cap = await context_service.context_capacity_provider(
            db=db, user_id="u1", novel_id="n1", thread_key="tab", session_id=sid
        )
        assert after_cap is not None
        assert after_cap["estimated_tokens"] == result.after["estimated_tokens"]
        assert after_cap["estimated_tokens"] < before_cap["estimated_tokens"]
        assert after_cap["breakdown"]["messages"] < before_cap["breakdown"]["messages"]
        snapshot_result = await snapshot_service.get_thread_snapshot(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            context_provider=context_service.context_capacity_provider,
        )
        assert snapshot_result.snapshot_required is False
        assert snapshot_result.snapshot is not None
        assert (
            snapshot_result.snapshot["context_capacity"]["estimated_tokens"]
            == result.after["estimated_tokens"]
        )

    # 追加两轮后第二次压缩：只摘要新区间，并折叠上一份摘要。
    async with factory() as db:
        await _append_messages(
            db,
            sid,
            [
                {"role": "user", "content": "第三问"},
                {"role": "assistant", "content": "第三答"},
            ],
        )
        await db.commit()
    async with factory() as db:
        second = await compaction_service.compact_session(
            db,
            session_id=sid,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            command_id="manual-2",
            now=_t(3),
            client=fake,
        )
        await db.commit()
        assert second.outcome == "compacted"
        assert second.covered_through_seq == 6
        assert second.previous_covered_through_seq == 4
        assert second.applied is True
        rows = await _compaction_rows(db, sid)
        assert [(r.covered_through_seq, r.summary_text) for r in rows] == [
            (4, "SUMMARY-ONE"),
            (6, "SUMMARY-TWO"),
        ]
        assert rows[0].id == result.compaction_id
        assert rows[1].id == second.compaction_id
        assert len(fake.calls) == 2
        prior_prompt = fake.calls[1]["messages"][0]["content"]
        assert "SUMMARY-ONE" in prior_prompt
        assert "第三问" in prior_prompt
        assert "第二问" not in prior_prompt
        assert second.usage == {"tokens_in": 11, "tokens_out": 7}
        assert len(await _request_rows(db, sid)) == 2
        events = await _events(db, sid)
        assert [e.type for e in events].count(
            compaction_service.EVENT_COMPACTION_SUMMARY
        ) == 2
        last_summary = [
            _payload(e)
            for e in events
            if e.type == compaction_service.EVENT_COMPACTION_SUMMARY
        ][-1]
        assert last_summary["covered_through_seq"] == 6
        assert last_summary["previous_covered_through_seq"] == 4
        projected = context_service.project_canonical_context(
            await _messages(db, sid),
            compactions=await compaction_service.list_compactions(db, sid),
            native=False,
        )
        assert projected.covered_through_seq == 6
        assert projected.compaction_id == second.compaction_id
        dumped = json.dumps(projected.messages, ensure_ascii=False)
        assert "SUMMARY-TWO" in dumped
        assert "SUMMARY-ONE" not in dumped
        assert "第三问" not in dumped
        assert "第二答" not in dumped

        # 无新消息：不产生新 compaction / 事件 / usage。
        before_events = len(await _events(db, sid))
        before_requests = len(await _request_rows(db, sid))
        no_content = await compaction_service.compact_session(
            db,
            session_id=sid,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            command_id="manual-3",
            now=_t(4),
            client=fake,
        )
        await db.commit()
        assert no_content.outcome == "no_content"
        assert no_content.applied is False
        assert no_content.covered_through_seq == 6
        assert no_content.reason == "no_new_messages"
        assert len(await _compaction_rows(db, sid)) == 2
        assert len(await _events(db, sid)) == before_events
        assert len(await _request_rows(db, sid)) == before_requests
        assert len(fake.calls) == 2


def test_single_and_second_compaction_events_usage_projection(tmp_path):
    _run(tmp_path, lambda factory: _single_and_second_compaction_scenario(factory, tmp_path))


async def _tool_pair_safe_cut_scenario(factory, tmp_path):
    call1 = {
        "id": "call_1",
        "type": "function",
        "function": {"name": "read_chapter", "arguments": "{\"n\":1}"},
    }
    call2 = {
        "id": "call_2",
        "type": "function",
        "function": {"name": "write_chapter", "arguments": "{\"n\":2}"},
    }
    sid = await _seed_conversation(
        factory,
        tmp_path,
        [
            {"role": "user", "content": "开始"},
            {
                "role": "assistant",
                "kind": "tool_call",
                "content": "先读",
                "payload_json": {"tool_calls": [call1]},
                "run_id": "r1",
            },
            {
                "role": "tool",
                "kind": "tool_result",
                "content": "第一章正文",
                "tool_call_id": "call_1",
                "run_id": "r1",
            },
            {"role": "user", "content": "继续", "run_id": "r2"},
            {
                "role": "assistant",
                "kind": "tool_call",
                "content": "准备写",
                "payload_json": {"tool_calls": [call2]},
                "run_id": "r3",
            },
            {
                "role": "tool",
                "kind": "tool_result",
                "content": "未完成结果",
                "tool_call_id": "call_2",
                "status": "streaming",
                "run_id": "r3",
            },
        ],
    )
    captured = {}

    async def _complete(system, user_text):
        captured["system"] = system
        captured["user"] = user_text
        return "PAIR-SUMMARY"

    async with factory() as db:
        result = await compaction_service.compact_session(
            db,
            session_id=sid,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            now=_t(2),
            complete_fn=_complete,
            model="deepseek-chat",
        )
        await db.commit()
        # 安全边界只能到 seq 4：seq5 assistant tool_call 的结果 seq6 未收口，
        # 若切到 5 会把 call_2/result 拆开。
        assert result.covered_through_seq == 4
        assert result.previous_covered_through_seq == 0
        rows = await _compaction_rows(db, sid)
        assert len(rows) == 1 and rows[0].covered_through_seq == 4
        assert rows[0].summary_text == "PAIR-SUMMARY"
        # 摘要 span 包含已收口的完整 tool pair，不包含未收口结果。
        assert "read_chapter" in captured["user"]
        assert "第一章正文" in captured["user"]
        assert "未完成结果" not in captured["user"]
        assert "write_chapter" not in captured["user"]
        assert result.after is not None

        messages = await _messages(db, sid)
        projected = context_service.project_canonical_context(
            messages,
            compactions=await compaction_service.list_compactions(db, sid),
            native=True,
        )
        assert projected.covered_through_seq == 4
        assert projected.messages[0]["role"] == "user"
        assert "PAIR-SUMMARY" in projected.messages[0]["content"]
        tail = projected.messages[1:]
        assert tail[0]["role"] == "assistant"
        assert tail[0]["tool_calls"][0]["id"] == "call_2"
        assert tail[1]["role"] == "tool"
        assert tail[1]["tool_call_id"] == "call_2"
        assert not any(
            d.reason == "orphan_tool_result"
            for d in projected.decisions
            if d.source == "message"
        )
        paired_reasons = {
            d.reason for d in projected.decisions if d.source == "message"
        }
        assert "native_tool_call_paired" in paired_reasons
        assert "native_tool_result_paired" in paired_reasons


def test_safe_boundary_keeps_tool_pair_and_unsettled_attempt_tail(tmp_path):
    _run(tmp_path, lambda factory: _tool_pair_safe_cut_scenario(factory, tmp_path))


async def _long_user_message_scenario(factory, tmp_path):
    long_text = "长" * 50_000
    sid = await _seed_conversation(
        factory,
        tmp_path,
        [
            {"role": "user", "content": long_text},
            {"role": "assistant", "content": "已收到"},
        ],
    )
    captured = {}

    async def _complete(system, user_text):
        captured["user"] = user_text
        return "长消息摘要"

    async with factory() as db:
        result = await compaction_service.compact_session(
            db,
            session_id=sid,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            now=_t(2),
            complete_fn=_complete,
            model="deepseek-chat",
        )
        await db.commit()
        assert result.outcome == "compacted"
        assert result.covered_through_seq == 2
        # 长用户消息作为完整 canonical 消息进入摘要，不切在消息中间。
        assert long_text in captured["user"]
        assert "已收到" in captured["user"]
        rows = await _compaction_rows(db, sid)
        assert len(rows) == 1
        projected = context_service.project_canonical_context(
            await _messages(db, sid), compactions=rows, native=False
        )
        assert len(projected.messages) == 1
        assert "长消息摘要" in projected.messages[0]["content"]
        assert long_text not in projected.messages[0]["content"]


def test_long_user_message_is_summarized_atomically(tmp_path):
    _run(tmp_path, lambda factory: _long_user_message_scenario(factory, tmp_path))


async def _failure_and_unclosed_start_scenario(factory, tmp_path):
    sid = await _seed_conversation(
        factory,
        tmp_path,
        [
            {"role": "user", "content": "会失败的问题"},
            {"role": "assistant", "content": "会失败的答案"},
        ],
    )
    calls = {"n": 0}

    async def _failing_complete(system, user_text):
        calls["n"] += 1
        raise RuntimeError("provider exploded")

    async with factory() as db:
        with pytest.raises(compaction_service.CompactionError) as exc_info:
            await compaction_service.compact_session(
                db,
                session_id=sid,
                user_id="u1",
                novel_id="n1",
                thread_key="tab",
                now=_t(2),
                complete_fn=_failing_complete,
                model="deepseek-chat",
            )
        assert exc_info.value.code == "compaction_failed"
        assert exc_info.value.details["reason"] == "summary_failed"
        assert await _compaction_rows(db, sid) == []
        assert await _request_rows(db, sid) == []
        events = await _events(db, sid)
        assert [e.type for e in events] == [
            compaction_service.EVENT_COMPACTION_START,
            compaction_service.EVENT_COMPACTION_FAILED,
        ]
        failed_payload = _payload(events[-1])
        assert failed_payload["reason"] == "summary_failed"
        assert "provider exploded" not in json.dumps(
            failed_payload, ensure_ascii=False
        )
        # 未闭合的 start（模拟进程在写 summary 前中断）不影响后续压缩。
        await repo.append_event(
            db,
            sid,
            event_type=compaction_service.EVENT_COMPACTION_START,
            payload_json={"compaction_id": "interrupted-attempt"},
            user_id="u1",
        )
        await db.commit()

    async with factory() as db:
        assert await compaction_service.get_latest_compaction(db, sid) is None
        coverage = await compaction_service.get_compaction_coverage(db, sid)
        assert coverage["covered_through_seq"] == 0
        assert coverage["uncovered_messages"] == 2

        async def _ok_complete(system, user_text):
            return "RETRY-SUMMARY"

        retry = await compaction_service.compact_session(
            db,
            session_id=sid,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            now=_t(3),
            complete_fn=_ok_complete,
            model="deepseek-chat",
        )
        await db.commit()
        assert retry.outcome == "compacted"
        assert retry.covered_through_seq == 2
        rows = await _compaction_rows(db, sid)
        assert len(rows) == 1
        assert rows[0].summary_text == "RETRY-SUMMARY"
        events = await _events(db, sid)
        assert [e.type for e in events].count(
            compaction_service.EVENT_COMPACTION_START
        ) == 3  # 失败 start + 中断 start + 成功 start
        assert any(
            e.type == compaction_service.EVENT_COMPACTION_END for e in events
        )
        projected = context_service.project_canonical_context(
            await _messages(db, sid),
            compactions=rows,
            events=events,
            native=False,
        )
        assert projected.covered_through_seq == 2
        assert projected.compaction_id == rows[0].id
        compaction_events = [
            d
            for d in projected.decisions
            if d.source == "event"
            and d.source_kind in compaction_service.COMPACTION_EVENT_TYPES
        ]
        assert compaction_events
        assert all(
            d.action == context_service.ACTION_DROP for d in compaction_events
        )


def test_summary_failure_writes_no_compaction_and_retry_ignores_unclosed_start(
    tmp_path,
):
    _run(
        tmp_path,
        lambda factory: _failure_and_unclosed_start_scenario(factory, tmp_path),
    )


# ── 2.3 手动 /compact 命令守卫、幂等、无内容、scope ─────────────────


async def _command_guard_and_idempotency_scenario(factory, tmp_path, fake):
    long_user = "长会话问题" * 1000
    sid = await _seed_conversation(
        factory,
        tmp_path,
        [
            {"role": "user", "content": long_user},
            {"role": "assistant", "content": "长会话回答" * 1000},
        ],
    )
    async with factory() as db:
        before_messages = await _messages(db, sid)
        before_count = len(before_messages)
        before_cap = await context_service.context_capacity_provider(
            db=db, user_id="u1", novel_id="n1", thread_key="tab", session_id=sid
        )
        assert before_cap is not None

    # 活跃 run：拒绝且不写压缩/命令占位。
    async with factory() as db:
        enqueued = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            request_id="busy-1",
            payload_json={},
            now=_t(2),
        )
        await db.commit()
        run_id = enqueued.run.id if enqueued.run is not None else None
    assert run_id is not None
    async with factory() as db:
        with pytest.raises(cmd.CommandRejectedError) as exc_info:
            await cmd.dispatch_command(
                db,
                command_id="compact-busy",
                user_id="u1",
                command_type="compact",
                payload={"novel_id": "n1", "thread_key": "tab"},
                now=_t(3),
            )
        assert exc_info.value.code == "thread_not_idle"
        assert exc_info.value.details["active_run_id"] == run_id
        assert exc_info.value.details["pending_count"] == 0
        await db.rollback()
    async with factory() as db:
        assert await repo.get_command(db, "compact-busy") is None
        assert await _count(db, AgentCompaction) == 0
        assert await _count(db, AgentMessage) == before_count

    async with factory() as db:
        await queue.apply_run_outcome(
            db,
            run_id=run_id,
            status="cancelled",
            status_reason="user_stop",
            now=_t(4),
        )
        await db.commit()

    # paused 队项：拒绝（含 paused）。
    async with factory() as db:
        pending = await queue.enqueue_input_for_thread(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            request_id="busy-2",
            payload_json={"prose_text": "待处理正文"},
            auto_schedule=False,
            now=_t(5),
        )
        item_id = pending.item.id
        await db.commit()
    async with factory() as db:
        item = await db.get(AgentInbox, item_id)
        item.status = "paused"
        item.status_reason = "user_stop"
        await db.commit()
    async with factory() as db:
        with pytest.raises(cmd.CommandRejectedError) as exc_info:
            await cmd.dispatch_command(
                db,
                command_id="compact-paused",
                user_id="u1",
                command_type="/compact",
                payload={"novel_id": "n1", "thread_key": "tab"},
                now=_t(6),
            )
        assert exc_info.value.code == "thread_not_idle"
        assert exc_info.value.details["pending_count"] == 1
        assert exc_info.value.details["active_run_id"] is None
        await db.rollback()
    async with factory() as db:
        assert await repo.get_command(db, "compact-paused") is None
        assert await _count(db, AgentCompaction) == 0

    # held 队项：同样拒绝。
    async with factory() as db:
        item = await db.get(AgentInbox, item_id)
        item.status = "held_after_restart"
        item.status_reason = "app_restart"
        await db.commit()
    async with factory() as db:
        with pytest.raises(cmd.CommandRejectedError) as exc_info:
            await cmd.dispatch_command(
                db,
                command_id="compact-held",
                user_id="u1",
                command_type="compact",
                payload={"novel_id": "n1", "thread_key": "tab"},
                now=_t(7),
            )
        assert exc_info.value.code == "thread_not_idle"
        assert exc_info.value.details["pending_count"] == 1
        await db.rollback()
    async with factory() as db:
        assert await repo.get_command(db, "compact-held") is None
        assert await _count(db, AgentCompaction) == 0

    # 清理队项后空闲：/compact 成功、命令/回执不进消息历史。
    async with factory() as db:
        await queue.remove_inbox_item(
            db, inbox_id=item_id, user_id="u1", now=_t(8)
        )
        await db.commit()
    assert len(fake.calls) == 0
    async with factory() as db:
        receipt = await cmd.dispatch_command(
            db,
            command_id="compact-ok",
            user_id="u1",
            command_type="/compact",
            payload={"novel_id": "n1", "thread_key": "tab"},
            now=_t(9),
        )
        await db.commit()
        result = receipt.result
        assert receipt.command_type == "compact"
        assert result["outcome"] == "compacted"
        assert result["applied"] is True
        assert result["session_id"] == sid
        assert result["covered_through_seq"] == 2
        assert result["previous_covered_through_seq"] == 0
        assert result["compaction_id"]
        assert result["command_id"] == "compact-ok"
        assert result["usage_reported"] is True
        assert result["usage"] == {"tokens_in": 21, "tokens_out": 9}
        assert result["after"] is not None and result["before"] is not None
        assert result["after"]["estimated_tokens"] < result["before"]["estimated_tokens"]
        assert len(fake.calls) == 1

        # 命令/回执不在 agent_messages，也不在 projector 的对话内容里。
        messages = await _messages(db, sid)
        assert len(messages) == before_count
        assert all("compact-ok" not in (m.content or "") for m in messages)
        assert [m.content for m in messages] == [
            m.content for m in before_messages
        ]
        rows = await _compaction_rows(db, sid)
        assert len(rows) == 1
        projected = context_service.project_canonical_context(
            messages,
            compactions=rows,
            events=await _events(db, sid),
            native=False,
        )
        dumped = json.dumps(projected.messages, ensure_ascii=False)
        assert "compact-ok" not in dumped
        assert "FAKE-SUMMARY" in dumped
        assert long_user not in dumped
        assert (
            await _count(
                db, AgentCommand, AgentCommand.command_id == "compact-ok"
            )
            == 1
        )

        after_cap = await context_service.context_capacity_provider(
            db=db, user_id="u1", novel_id="n1", thread_key="tab", session_id=sid
        )
        assert after_cap is not None
        assert after_cap["estimated_tokens"] == result["after"]["estimated_tokens"]
        assert after_cap["estimated_tokens"] < before_cap["estimated_tokens"]

        events = await _events(db, sid)
        compaction_events = [
            e
            for e in events
            if e.type in compaction_service.COMPACTION_EVENT_TYPES
        ]
        assert [e.type for e in compaction_events] == [
            compaction_service.EVENT_COMPACTION_START,
            compaction_service.EVENT_COMPACTION_SUMMARY,
            compaction_service.EVENT_COMPACTION_END,
        ]
        for ev in compaction_events:
            body = json.dumps(_payload(ev), ensure_ascii=False)
            assert "FAKE-SUMMARY" not in body
            assert "长会话问题" not in body
            assert "compact-ok" in body  # 命令 id 只作为审计元数据

    # 同 command_id 重放：原回执、不重复摘要/不新增任何业务行。
    async with factory() as db:
        replay = await cmd.dispatch_command(
            db,
            command_id="compact-ok",
            user_id="u1",
            command_type="compact",
            payload={"novel_id": "n1", "thread_key": "tab"},
            now=_t(10),
        )
        assert replay.replayed is True
        assert replay.result == result
        await db.commit()
        assert len(fake.calls) == 1
        assert await _count(db, AgentCompaction) == 1
        assert await _count(db, AgentMessage) == before_count
        assert await _count(db, AgentCommand) == 1
        assert await _count(db, AgentRequest) == 1
        assert len(await _events(db, sid)) == len(events)

    # 跨用户：命令 handler 校验 book 归属，不能操作别人的书/线程。
    async with factory() as db:
        with pytest.raises(repo.AgentNotFoundError):
            await cmd.dispatch_command(
                db,
                command_id="compact-cross-user",
                user_id="u2",
                command_type="compact",
                payload={"novel_id": "n1", "thread_key": "tab"},
                now=_t(11),
            )
        await db.rollback()
    async with factory() as db:
        assert await repo.get_command(db, "compact-cross-user") is None
        assert await _count(db, AgentCompaction) == 1
        assert await _count(db, AgentMessage) == before_count
        # 无新消息再次 /compact：如实 no_content，不产生残缺摘要。
        empty = await cmd.dispatch_command(
            db,
            command_id="compact-empty",
            user_id="u1",
            command_type="compact",
            payload={"novel_id": "n1", "thread_key": "tab"},
            now=_t(12),
        )
        await db.commit()
        assert empty.result["outcome"] == "no_content"
        assert empty.result["applied"] is False
        assert empty.result["compaction_id"] is None
        assert empty.result["reason"] == "no_new_messages"
        assert await _count(db, AgentCompaction) == 1
        assert len(fake.calls) == 1


def test_compact_command_idle_guards_idempotency_scope_and_history(tmp_path, monkeypatch):
    fake = FakeChatClient(
        ["FAKE-SUMMARY"], usage={"tokens_in": 21, "tokens_out": 9}
    )
    _monkeypatch_client(monkeypatch, fake)
    _run(
        tmp_path,
        lambda factory: _command_guard_and_idempotency_scenario(
            factory, tmp_path, fake
        ),
    )


async def _command_failure_rollback_scenario(factory, tmp_path, fake):
    sid = await _seed_conversation(
        factory,
        tmp_path,
        [
            {"role": "user", "content": "失败命令问题"},
            {"role": "assistant", "content": "失败命令回答"},
        ],
    )
    async with factory() as db:
        before_messages = len(await _messages(db, sid))
    fake.exc = RuntimeError("summary provider down")
    async with factory() as db:
        with pytest.raises(cmd.CommandRejectedError) as exc_info:
            await cmd.dispatch_command(
                db,
                command_id="compact-fail",
                user_id="u1",
                command_type="compact",
                payload={"novel_id": "n1", "thread_key": "tab"},
                now=_t(2),
            )
        assert exc_info.value.code == "compaction_failed"
        await db.rollback()
    async with factory() as db:
        # 命令占位、start/failed 事件、摘要/请求都不会残留。
        assert await repo.get_command(db, "compact-fail") is None
        assert await _count(db, AgentCompaction) == 0
        assert await _count(db, AgentRequest) == 0
        assert await _count(db, AgentEvent) == 0
        assert await _count(db, AgentMessage) == before_messages
    assert len(fake.calls) == 1

    fake.exc = None
    fake.replies = ["RETRY-SUMMARY"]
    async with factory() as db:
        retry = await cmd.dispatch_command(
            db,
            command_id="compact-fail",
            user_id="u1",
            command_type="compact",
            payload={"novel_id": "n1", "thread_key": "tab"},
            now=_t(3),
        )
        await db.commit()
        assert retry.replayed is False
        assert retry.result["outcome"] == "compacted"
        assert retry.result["covered_through_seq"] == 2
        assert len(fake.calls) == 2
        assert await _count(db, AgentCompaction) == 1
        assert await _count(db, AgentCommand) == 1
        assert await _count(db, AgentRequest) == 1

    async with factory() as db:
        replay = await cmd.dispatch_command(
            db,
            command_id="compact-fail",
            user_id="u1",
            command_type="/compact",
            payload={"novel_id": "n1", "thread_key": "tab"},
            now=_t(4),
        )
        assert replay.replayed is True
        assert replay.result == retry.result
        assert len(fake.calls) == 2
        assert await _count(db, AgentCompaction) == 1


def test_compact_command_failure_rolls_back_and_same_id_can_retry(tmp_path, monkeypatch):
    fake = FakeChatClient(["unused"])
    _monkeypatch_client(monkeypatch, fake)
    _run(
        tmp_path,
        lambda factory: _command_failure_rollback_scenario(
            factory, tmp_path, fake
        ),
    )


# ── fence / generation ──────────────────────────────────────────────


async def _fence_generation_scenario(factory, tmp_path, fake):
    sid = await _seed_conversation(
        factory,
        tmp_path,
        [
            {"role": "user", "content": "fence 问题"},
            {"role": "assistant", "content": "fence 回答"},
        ],
    )
    async with factory() as db:
        initial_gen = await queue.current_maintenance_generation(
            db, user_id="u1", novel_id="n1"
        )
        acquisition = await fence.acquire_fence(
            db,
            scope_type="user",
            scope_id="u1",
            kind=fence.FENCE_KIND_BACKUP_RESTORE,
            now=_t(2),
        )
        await db.commit()
        fence_id = acquisition.fence.id

    # active fence：拒绝、无任何写入。
    async with factory() as db:
        with pytest.raises(compaction_service.CompactionRejectedError) as exc_info:
            await compaction_service.compact_session(
                db,
                session_id=sid,
                user_id="u1",
                novel_id="n1",
                thread_key="tab",
                now=_t(3),
                client=fake,
            )
        assert exc_info.value.code == "maintenance_fence_active"
        await db.rollback()
    async with factory() as db:
        assert await _count(db, AgentCompaction) == 0
        assert await _count(db, AgentRequest) == 0
        assert await _count(db, AgentEvent) == 0
        assert len(fake.calls) == 0

    async with factory() as db:
        await fence.release_fence(db, fence_id=fence_id, now=_t(4))
        await db.commit()
    # 旧 generation 过期：拒绝，且不写 start 事件/压缩。
    async with factory() as db:
        with pytest.raises(compaction_service.CompactionRejectedError) as exc_info:
            await compaction_service.compact_session(
                db,
                session_id=sid,
                user_id="u1",
                novel_id="n1",
                thread_key="tab",
                now=_t(5),
                expected_generation=initial_gen,
                client=fake,
            )
        assert exc_info.value.code == "maintenance_generation_changed"
        await db.rollback()
    async with factory() as db:
        assert await _count(db, AgentCompaction) == 0
        assert await _count(db, AgentEvent) == 0
        assert len(fake.calls) == 0

    async with factory() as db:
        ok = await compaction_service.compact_session(
            db,
            session_id=sid,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            now=_t(6),
            client=fake,
        )
        await db.commit()
        assert ok.outcome == "compacted"
        assert ok.covered_through_seq == 2
        assert len(fake.calls) == 1
        assert await _count(db, AgentCompaction) == 1


def test_fence_and_generation_block_compaction_without_writes(tmp_path):
    fake = FakeChatClient(["FENCE-SUMMARY"])
    _run(tmp_path, lambda factory: _fence_generation_scenario(factory, tmp_path, fake))


# ── 2.2 计量挂钩 / 并发幂等 ─────────────────────────────────────────


async def _usage_tracker_scenario(factory, tmp_path, fake):
    sid = await _seed_conversation(
        factory,
        tmp_path,
        [
            {"role": "user", "content": "计入预算的问题"},
            {"role": "assistant", "content": "计入预算的回答"},
        ],
    )
    tracker = RunBudgetTracker(RuntimeLimits())
    async with factory() as db:
        result = await compaction_service.compact_session(
            db,
            session_id=sid,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            now=_t(2),
            client=fake,
            usage_tracker=tracker,
        )
        await db.commit()
        assert result.outcome == "compacted"
        assert tracker.tokens_in == 11
        assert tracker.tokens_out == 7
        delta = tracker.take_pending()
        assert delta is not None
        assert delta.tokens_in == 11 and delta.tokens_out == 7
        # manual 的审计记录仍落在 run_id=NULL 的 session request，不伪造 run。
        req = (await _request_rows(db, sid))[0]
        assert req.run_id is None


def test_compaction_summary_usage_can_be_charged_to_run_tracker(tmp_path):
    fake = FakeChatClient(
        ["TRACKED-SUMMARY"], usage={"tokens_in": 11, "tokens_out": 7}
    )
    _run(tmp_path, lambda factory: _usage_tracker_scenario(factory, tmp_path, fake))


async def _concurrent_commands_scenario(factory, tmp_path, fake, *, same_id: bool):
    await _seed_conversation(
        factory,
        tmp_path,
        [
            {"role": "user", "content": "并发问题" * 500},
            {"role": "assistant", "content": "并发的回答" * 500},
        ],
    )
    command_ids = ["compact-concurrent", "compact-concurrent"] if same_id else [
        "compact-concurrent-a",
        "compact-concurrent-b",
    ]

    async def _dispatch(command_id):
        async with factory() as db:
            try:
                receipt = await cmd.dispatch_command(
                    db,
                    command_id=command_id,
                    user_id="u1",
                    command_type="compact",
                    payload={"novel_id": "n1", "thread_key": "tab"},
                    now=_t(2),
                )
                await db.commit()
                return receipt
            except Exception as exc:  # noqa: BLE001 - 并发路径允许 command_in_progress
                await db.rollback()
                return exc

    results = await asyncio.gather(_dispatch(command_ids[0]), _dispatch(command_ids[1]))
    receipts = [r for r in results if isinstance(r, cmd.CommandReceipt)]
    errors = [r for r in results if isinstance(r, Exception)]
    assert receipts
    assert all(isinstance(e, cmd.CommandInProgressError) for e in errors)
    assert len(fake.calls) == 1
    async with factory() as db:
        assert await _count(db, AgentCompaction) == 1
        assert await _count(db, AgentRequest) == 1
        if same_id:
            assert await _count(db, AgentCommand) == 1
        else:
            # 失败的一方用同一 command id 重试（此时已无新消息 -> no_content）。
            for command_id, result in zip(command_ids, results):
                if isinstance(result, Exception):
                    retry = await cmd.dispatch_command(
                        db,
                        command_id=command_id,
                        user_id="u1",
                        command_type="compact",
                        payload={"novel_id": "n1", "thread_key": "tab"},
                        now=_t(3),
                    )
                    await db.commit()
                    assert retry.result["outcome"] == "no_content"
            assert await _count(db, AgentCommand) == 2
        # 同 command id 重试/读取永远返回首次落库结果，不重复摘要。
        replay = await cmd.dispatch_command(
            db,
            command_id="compact-concurrent" if same_id else "compact-concurrent-a",
            user_id="u1",
            command_type="compact",
            payload={"novel_id": "n1", "thread_key": "tab"},
            now=_t(4),
        )
        await db.commit()
        assert replay.replayed is True
        assert await _count(db, AgentCompaction) == 1
        assert await _count(db, AgentRequest) == 1
        assert len(fake.calls) == 1


def test_concurrent_same_command_id_compacts_once(tmp_path, monkeypatch):
    fake = FakeChatClient(["CONCURRENT-SUMMARY"], sleep=0.05)
    _monkeypatch_client(monkeypatch, fake)
    _run(
        tmp_path,
        lambda factory: _concurrent_commands_scenario(
            factory, tmp_path, fake, same_id=True
        ),
    )


def test_concurrent_different_command_ids_do_not_duplicate_compaction(
    tmp_path, monkeypatch
):
    fake = FakeChatClient(["CONCURRENT-SUMMARY"], sleep=0.05)
    _monkeypatch_client(monkeypatch, fake)
    _run(
        tmp_path,
        lambda factory: _concurrent_commands_scenario(
            factory, tmp_path, fake, same_id=False
        ),
    )


# ── 计数型字段一致性 ────────────────────────────────────────────────


def test_compaction_event_types_declared_drop_in_projector():
    for event_type in compaction_service.COMPACTION_EVENT_TYPES:
        policy = context_service.EVENT_PROJECTION_POLICY.get(event_type)
        assert policy is not None, event_type
        assert policy.action == context_service.ACTION_DROP
    # 旧会话的 covered=0 只读摘要不能成为新边界。
    legacy = {
        "id": "legacy",
        "covered_through_seq": 0,
        "summary_text": "LEGACY-SUMMARY",
        "working_state": None,
    }
    new = {
        "id": "new",
        "covered_through_seq": 2,
        "summary_text": "NEW-SUMMARY",
        "working_state": None,
        "created_at": "2026-01-01T12:00:00",
    }
    assert compaction_service.is_compaction_valid(legacy) is False
    assert compaction_service.is_compaction_valid(new) is True
    messages = [
        {"id": "m1", "seq": 1, "role": "user", "content": "q"},
        {"id": "m2", "seq": 2, "role": "assistant", "content": "a"},
        {"id": "m3", "seq": 3, "role": "user", "content": "tail"},
    ]
    projected = context_service.project_canonical_context(
        messages, compactions=[legacy, new], native=False
    )
    assert projected.covered_through_seq == 2
    assert projected.compaction_id == "new"
    assert "NEW-SUMMARY" in projected.messages[0]["content"]
    assert "LEGACY-SUMMARY" not in json.dumps(
        projected.messages, ensure_ascii=False
    )
