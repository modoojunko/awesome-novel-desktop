"""c-agent-context-compaction 2.3/3.2：canonical outbound + real window + auto compact + overflow retry.

临时 SQLite + AgentWorker + 脚本化 native client 走真实 executor 路径：
- 新 run 的 outbound 从 project_canonical_context 重建，读取最新 compaction 摘要；
- LoopConfig.context_window 来自真实模型窗口（非固定 128k）；
- pre_model 按 context_capacity 自动触发 agent_compaction_service.compact_session，
  摘要调用走统一 client 且 usage 进 run 预算（不重复计）；
- 自动压力两次压缩摘要被后续请求采用；
- context-overflow 错误强制压缩并重试一次；仍失败收错误终态；
- 旧 loop（auto_compact 默认）仍走旧测试路径不受影响。
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta

import pytest
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import ai_client as ai_client_mod
import models  # noqa: F401
from assistant import agent_command_service as cmd
from assistant import agent_compaction_service as compaction_service
from assistant import agent_context_service as context_service
from assistant import agent_repository as repo
from assistant import agent_snapshot_service as snapshot_service
from assistant import agent_sync_service as sync_service
from assistant.agent_budget_service import RunBudgetTracker
from assistant.agent_loop_executor import AgentLoopExecutor
from assistant.agent_runtime_limits import RuntimeLimits
from assistant.agent_worker import AgentWorker
from assistant.tools import Tool, ToolResult
from db import Base
from models.agent_runtime import AgentEvent, AgentSession
from models.api_config import ApiConfig
from models.project import Novel

# ── 基座 ─────────────────────────────────────────────────────────────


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


def _run(tmp_path, scenario, name="agent_auto_compaction.db"):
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


def _t(second: float = 0) -> datetime:
    return datetime(2026, 1, 1, 12, 0) + timedelta(seconds=second)


async def _seed_world(factory, tmp_path) -> None:
    async with factory() as db:
        db.add(
            Novel(
                id="n1",
                user_id="u1",
                name="测试书",
                slug="auto-compact-book",
                root_path=str(tmp_path / "novel"),
                ai_config_id="cfg1",
                ai_model="deepseek-chat",
            )
        )
        db.add(
            ApiConfig(
                id="cfg1",
                user_id="u1",
                name="deepseek",
                vendor="deepseek",
                api_format="openai",
                models=json.dumps(["deepseek-chat"]),
            )
        )
        await db.commit()


async def _submit(factory, text: str, *, command_id: str, snapshot_data=None) -> None:
    async with factory() as db:
        await cmd.dispatch_command(
            db,
            command_id=command_id,
            user_id="u1",
            command_type="submit_input",
            payload={
                "novel_id": "n1",
                "thread_key": "ch:prose",
                "text": text,
                "session_id": None,
                "snapshot": snapshot_data or {"page": "write"},
            },
            now=_t(1),
        )
        await db.commit()


def _worker(factory, limits=None):
    return AgentWorker(
        session_factory=factory,
        executor=AgentLoopExecutor(),
        worker_id="w1",
        lease_ttl=30,
        heartbeat_interval=5,
        limits=limits,
    )


async def _turn(
    factory, client, text: str, command_id: str, monkeypatch, snapshot=None, limits=None
):
    async def _get(_novel_id, *, api_config_id=None, model=None):
        return client

    monkeypatch.setattr(ai_client_mod, "get_ai_client_for_novel", _get)
    await _submit(factory, text, command_id=command_id, snapshot_data=snapshot)
    records = await _worker(factory, limits).run_until_idle()
    assert len(records) == 1, records
    return records[0].run_id, records[0]


async def _requests_for_run(factory, run_id: str):
    async with factory() as db:
        return list(await repo.list_requests(db, run_id=run_id))


async def _session_id(factory) -> str:
    async with factory() as db:
        return str((await db.scalars(select(AgentSession).limit(1))).one().id)


async def _compactions(factory, session_id: str):
    async with factory() as db:
        return list(await compaction_service.list_compactions(db, session_id))


async def _events(factory, session_id: str, event_type: str):
    async with factory() as db:
        rows = await db.scalars(
            select(AgentEvent)
            .where(
                AgentEvent.session_id == session_id,
                AgentEvent.type == event_type,
            )
            .order_by(AgentEvent.id)
        )
        return list(rows.all())


# ── 脚本化 native 客户端 ─────────────────────────────────────────────


class _AutoClient:
    def __init__(
        self,
        steps,
        *,
        native: bool = True,
        chat_text: str = "SUMMARY",
        chat_tokens: tuple[int, int] = (11, 7),
        chat_error: Exception | None = None,
        chat_failures: int = 0,
    ):
        self.steps = list(steps)
        self.native = native
        self.chat_text = chat_text
        self.chat_tokens = chat_tokens
        self.chat_error = chat_error
        self.chat_failures = chat_failures
        self.calls: list[dict] = []
        self.chat_calls: list[dict] = []

    def supports_native_tools(self) -> bool:
        return self.native

    async def chat_stream(self, **kwargs):
        from ai_client import StreamEvent

        self.calls.append(dict(kwargs))
        step = self.steps.pop(0) if self.steps else "done"
        if isinstance(step, dict) and step.get("error"):
            yield StreamEvent(error=str(step["error"]))
            return
        if isinstance(step, dict) and step.get("tool_calls"):
            yield StreamEvent(tool_calls=list(step["tool_calls"]))
        text = step.get("text", "") if isinstance(step, dict) else str(step)
        yield StreamEvent(text=text, is_done=True, tokens=10, tokens_in=20)

    async def chat(self, **kwargs):
        self.chat_calls.append(dict(kwargs))
        if self.chat_failures > 0:
            self.chat_failures -= 1
            raise RuntimeError("summary attempt failed")
        if self.chat_error is not None:
            raise self.chat_error
        usage = kwargs.get("usage")
        if isinstance(usage, dict):
            usage["tokens_in"], usage["tokens_out"] = self.chat_tokens
        return self.chat_text


def _summary_is_first(messages) -> bool:
    return bool(messages) and "<compacted-history>" in str(
        messages[0].get("content") or ""
    )


def _tc(call_id: str, name: str, args: dict) -> dict:
    return {
        "id": call_id,
        "name": name,
        "arguments": args,
        "args_raw": json.dumps(args, ensure_ascii=False),
    }


def _install_fake_tool(monkeypatch, *, summary: str = "读到的结果") -> None:
    async def fake_run_tool(ctx, name, args):
        return ToolResult(ok=True, summary=summary)

    tool = Tool(
        name="read_progress",
        kind="read",
        description="读进度",
        fn=fake_run_tool,
    )
    import assistant.agent_loop_executor as exec_mod
    import assistant.loop as loop_mod

    monkeypatch.setattr(
        loop_mod, "get_tool", lambda n: tool if n == "read_progress" else None
    )
    monkeypatch.setattr(loop_mod, "run_tool", fake_run_tool)
    monkeypatch.setattr(
        exec_mod, "get_tool", lambda n: tool if n == "read_progress" else None
    )


# ── 1) 新 run 读取手动 /compact 摘要 ──────────────────────────────────


async def _manual_summary_scenario(factory, tmp_path, monkeypatch):
    await _seed_world(factory, tmp_path)
    c1 = _AutoClient(["第一轮答复"])
    _run1, rec1 = await _turn(factory, c1, "第一轮问题", "manual-src-1", monkeypatch)
    assert rec1.status == "completed"
    sid = await _session_id(factory)

    async def _complete(_system: str, _user: str) -> str:
        return "MANUAL-SUMMARY"

    async with factory() as db:
        result = await compaction_service.compact_session(
            db, session_id=sid, user_id="u1", complete_fn=_complete, trigger="manual"
        )
        await db.commit()
    assert result.outcome == "compacted"

    c2 = _AutoClient(["第二轮答复"])
    _run2, rec2 = await _turn(factory, c2, "第二轮问题", "manual-src-2", monkeypatch)
    assert rec2.status == "completed"
    sent = c2.calls[0]["messages"]
    assert _summary_is_first(sent)
    assert "MANUAL-SUMMARY" in sent[0]["content"]
    assert not any(
        m.get("role") == "user" and "第一轮问题" in str(m.get("content")) for m in sent
    )
    assert any("第二轮问题" in str(m.get("content")) for m in sent)


def test_new_run_outbound_uses_latest_manual_compaction_summary(tmp_path, monkeypatch):
    _run(
        tmp_path,
        lambda factory: _manual_summary_scenario(factory, tmp_path, monkeypatch),
    )


# ── 2) 真实窗口：自动压力触发 + 两次压缩 + 摘要 usage 预算 ────────────


async def _auto_two_compactions_scenario(factory, tmp_path, monkeypatch):
    # 真实窗口由 resolve_context_window 读取；测试用模型窗口 40k（不是 128k）。
    monkeypatch.setattr(
        context_service,
        "MODEL_CONTEXT_WINDOWS",
        (("deepseek-chat", 40_000),),
    )
    await _seed_world(factory, tmp_path)
    long_reply = "L" * 100_000
    c1 = _AutoClient([long_reply], chat_text="AUTO-SUMMARY-1")
    _run1, rec1 = await _turn(factory, c1, "第一轮问题", "auto-src-1", monkeypatch)
    assert rec1.status == "completed"
    assert c1.chat_calls == []  # 首个 run 上下文未到触发线

    c2 = _AutoClient([long_reply], chat_text="AUTO-SUMMARY-1")
    run2, rec2 = await _turn(factory, c2, "第二轮问题", "auto-src-2", monkeypatch)
    assert rec2.status == "completed"
    assert len(c2.chat_calls) == 1  # pre_model 自动压力压缩一次
    assert _summary_is_first(c2.calls[0]["messages"])
    assert "AUTO-SUMMARY-1" in c2.calls[0]["messages"][0]["content"]

    c3 = _AutoClient(["第三轮答复"], chat_text="AUTO-SUMMARY-2")
    _run3, rec3 = await _turn(factory, c3, "第三轮问题", "auto-src-3", monkeypatch)
    assert rec3.status == "completed"
    assert len(c3.chat_calls) == 1
    assert _summary_is_first(c3.calls[0]["messages"])
    assert "AUTO-SUMMARY-2" in c3.calls[0]["messages"][0]["content"]

    sid = await _session_id(factory)
    compactions = await _compactions(factory, sid)
    assert len(compactions) == 2
    assert [row.covered_through_seq for row in compactions] == sorted(
        (row.covered_through_seq for row in compactions), reverse=True
    )
    # 压缩事件 trigger=auto_pressure，两次都完整闭合。
    starts = await _events(factory, sid, "compaction.start")
    ends = await _events(factory, sid, "compaction.end")
    assert [json.loads(e.payload_json)["trigger"] for e in starts] == [
        "auto_pressure",
        "auto_pressure",
    ]
    assert len(ends) == 2

    # 请求头真实窗口 40k（非 128k）。
    req2 = await _requests_for_run(factory, run2)
    main_reqs = [r for r in req2 if r.prompt_pack_version != "assistant_compact"]
    assert main_reqs and all(r.context_window == 40_000 for r in main_reqs)

    # 摘要调用 usage 计入该 run 预算且不重复：main 20/10 + summary 11/7。
    summary_reqs = [r for r in req2 if r.prompt_pack_version == "assistant_compact"]
    assert summary_reqs
    summary_usage = json.loads(summary_reqs[0].usage_json)
    assert summary_usage["tokens_in"] == 11 and summary_usage["tokens_out"] == 7
    async with factory() as db:
        usage_events = list(
            (
                await db.scalars(
                    select(AgentEvent).where(
                        AgentEvent.session_id == sid,
                        AgentEvent.type == "run.usage",
                        AgentEvent.run_id == run2,
                    )
                )
            ).all()
        )
    assert sum(json.loads(e.payload_json)["tokens_in"] for e in usage_events) == 31
    assert sum(json.loads(e.payload_json)["tokens_out"] for e in usage_events) == 17
    request_total_in = sum(json.loads(r.usage_json).get("tokens_in", 0) for r in req2)
    request_total_out = sum(json.loads(r.usage_json).get("tokens_out", 0) for r in req2)
    assert request_total_in == 31 and request_total_out == 17

    # 4.3：压缩事件经 client-sync 游标可见；snapshot 容量与当前 provider 一致，
    # cursor 停在最新 durable seq；读完尾部没有漏读/重复。
    async with factory() as db:
        cap = await context_service.context_capacity_provider(
            db=db,
            user_id="u1",
            novel_id="n1",
            thread_key="ch:prose",
        )
        snap = await snapshot_service.get_thread_snapshot(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="ch:prose",
            context_provider=context_service.context_capacity_provider,
        )
        assert snap.snapshot_required is False
        assert snap.snapshot is not None
        assert snap.snapshot["context_capacity"] == cap
        page = await sync_service.read_session_events_page(
            db, user_id="u1", session_id=sid, after_seq=0, limit=200
        )
        event_types = [e["type"] for e in page["events"]]
        assert event_types.count("compaction.start") == 2
        assert event_types.count("compaction.summary") == 2
        assert event_types.count("compaction.end") == 2
        assert page["snapshot_required"] is False
        assert page["next_after_seq"] == page["latest_seq"]
        assert page["cursor"] == {"session_id": sid, "session_seq": page["latest_seq"]}
        tail = await sync_service.read_session_events_page(
            db,
            user_id="u1",
            session_id=sid,
            after_seq=page["next_after_seq"],
            limit=200,
        )
        assert tail["events"] == []
        assert tail["next_after_seq"] == page["next_after_seq"]
        assert tail["snapshot_required"] is False


def test_auto_pressure_compacts_twice_with_real_window_and_counted_usage(
    tmp_path, monkeypatch
):
    _run(
        tmp_path,
        lambda factory: _auto_two_compactions_scenario(factory, tmp_path, monkeypatch),
    )


# ── 3) overflow：强制压缩后重试一次成功；再次 overflow 错误终态 ───────


async def _overflow_retry_scenario(factory, tmp_path, monkeypatch):
    await _seed_world(factory, tmp_path)
    c1 = _AutoClient(["第一轮答复"])
    await _turn(factory, c1, "第一轮问题", "ov-1", monkeypatch)
    sid = await _session_id(factory)

    overflow = {"error": "maximum context length exceeded: context_length_exceeded"}
    c2 = _AutoClient([overflow, "从 overflow 恢复的答复"], chat_text="OVERFLOW-SUMMARY")
    run2, rec2 = await _turn(factory, c2, "第二轮问题", "ov-2", monkeypatch)
    assert rec2.status == "completed"
    assert len(c2.calls) == 2
    assert len(c2.chat_calls) == 1
    assert _summary_is_first(c2.calls[1]["messages"])
    assert "OVERFLOW-SUMMARY" in c2.calls[1]["messages"][0]["content"]
    assert any(
        "第二轮问题" in str(m.get("content") or "") for m in c2.calls[1]["messages"]
    )

    starts = await _events(factory, sid, "compaction.start")
    summary_events = await _events(factory, sid, "compaction.summary")
    ends = await _events(factory, sid, "compaction.end")
    assert [json.loads(e.payload_json)["trigger"] for e in starts] == [
        "context_overflow"
    ]
    assert len(summary_events) == 1 and len(ends) == 1
    assert json.loads(ends[0].payload_json)["status"] == "completed"

    req2 = await _requests_for_run(factory, run2)
    assert any(r.prompt_pack_version == "assistant_compact" for r in req2)
    main_reqs = [r for r in req2 if r.prompt_pack_version != "assistant_compact"]
    assert len(main_reqs) == 2  # 溢出请求 + 重试请求


def test_overflow_error_forces_compaction_and_retries_once(tmp_path, monkeypatch):
    _run(
        tmp_path,
        lambda factory: _overflow_retry_scenario(factory, tmp_path, monkeypatch),
    )


async def _overflow_still_fails_scenario(factory, tmp_path, monkeypatch):
    await _seed_world(factory, tmp_path)
    c1 = _AutoClient(["第一轮答复"])
    await _turn(factory, c1, "第一轮问题", "ovf-1", monkeypatch)
    sid = await _session_id(factory)
    overflow = {"error": "context_length_exceeded: input is too long"}
    c2 = _AutoClient([overflow, overflow], chat_text="FAIL-SUMMARY")
    _run2, rec2 = await _turn(factory, c2, "第二轮问题", "ovf-2", monkeypatch)
    assert rec2.status == "failed"
    # 第一次 overflow → 强制压缩 + 重试一次；第二次仍 overflow → 不再无限重试。
    assert len(c2.calls) == 2
    assert len(c2.chat_calls) == 1
    compactions = await _compactions(factory, sid)
    assert len(compactions) == 1
    assert any(
        json.loads(e.payload_json)["trigger"] == "context_overflow"
        for e in await _events(factory, sid, "compaction.start")
    )


def test_overflow_retry_twice_still_overflow_ends_error(tmp_path, monkeypatch):
    _run(
        tmp_path,
        lambda factory: _overflow_still_fails_scenario(factory, tmp_path, monkeypatch),
    )


async def _overflow_summary_failure_scenario(factory, tmp_path, monkeypatch):
    await _seed_world(factory, tmp_path)
    c1 = _AutoClient(["第一轮答复"])
    await _turn(factory, c1, "第一轮问题", "ovs-1", monkeypatch)
    sid = await _session_id(factory)
    overflow = {"error": "prompt is too long"}
    c2 = _AutoClient(
        [overflow, "不应被调用"], chat_error=RuntimeError("summary model down")
    )
    _run2, rec2 = await _turn(factory, c2, "第二轮问题", "ovs-2", monkeypatch)
    assert rec2.status == "failed"
    assert len(c2.calls) == 1  # 摘要失败 → 不重试请求，不伪完成
    assert len(c2.chat_calls) == 2  # 摘要本身最多重试一次
    assert await _compactions(factory, sid) == []
    assert await _events(factory, sid, "compaction.summary") == []
    assert len(await _events(factory, sid, "compaction.start")) == 2
    assert len(await _events(factory, sid, "compaction.failed")) == 2


def test_overflow_summary_failure_does_not_pseudo_complete(tmp_path, monkeypatch):
    _run(
        tmp_path,
        lambda factory: _overflow_summary_failure_scenario(
            factory, tmp_path, monkeypatch
        ),
    )


# ── 4) 自动压缩后当前 run 的 native tool 配对不被拆 ──────────────────


async def _auto_tool_pairing_scenario(factory, tmp_path, monkeypatch):
    monkeypatch.setattr(
        context_service,
        "MODEL_CONTEXT_WINDOWS",
        (("deepseek-chat", 40_000),),
    )
    await _seed_world(factory, tmp_path)
    _install_fake_tool(monkeypatch)
    long_reply = "P" * 100_000
    c1 = _AutoClient([long_reply])
    await _turn(factory, c1, "第一轮问题", "pair-1", monkeypatch)

    c2 = _AutoClient(
        [
            {"tool_calls": [_tc("call_pair", "read_progress", {})], "text": "先读一下"},
            "完成",
        ],
        chat_text="PAIR-SUMMARY",
    )
    _run2, rec2 = await _turn(factory, c2, "第二轮问题", "pair-2", monkeypatch)
    assert rec2.status == "completed"
    assert len(c2.chat_calls) == 1
    assert len(c2.calls) == 2
    first = c2.calls[0]["messages"]
    assert _summary_is_first(first)
    assert "PAIR-SUMMARY" in first[0]["content"]

    # 第二步请求：当前 run 的 assistant.tool_calls + role=tool 成对保留。
    second = c2.calls[1]["messages"]
    call_ids = {
        c.get("id")
        for m in second
        if m.get("role") == "assistant"
        for c in (m.get("tool_calls") or [])
    }
    result_ids = {m.get("tool_call_id") for m in second if m.get("role") == "tool"}
    assert call_ids == {"call_pair"}
    assert result_ids == {"call_pair"}
    assert any(
        m.get("content") == "读到的结果" for m in second if m.get("role") == "tool"
    )
    assert _summary_is_first(second)


def test_auto_compaction_keeps_current_run_native_tool_pairing(tmp_path, monkeypatch):
    _run(
        tmp_path,
        lambda factory: _auto_tool_pairing_scenario(factory, tmp_path, monkeypatch),
    )


# ── 5) 2.2 工具结果优先裁剪：裁剪足够则不摘要；仍超才摘要 ─────────────


async def _base_tokens(factory) -> int:
    async with factory() as db:
        (
            _model,
            _vendor,
            _fmt,
            _native,
            _echo,
            system,
            tools,
            _resolution,
        ) = await context_service._resolve_session_window_and_prompt(
            db, user_id="u1", novel_id="n1", thread_key="ch:prose"
        )
    return int(
        context_service.estimate_context_tokens(system=system, tools=tools)["total"]
    )


def _message_tokens(content: str) -> int:
    return int(
        context_service.estimate_context_tokens(
            messages=[{"role": "tool", "tool_call_id": "x", "content": content}]
        )["total"]
    )


def _set_window_for_threshold(monkeypatch, target_threshold: int) -> None:
    # context_capacity -> compact.trigger_tokens = int(0.8 * window)（<250k cap）。
    window = int(int(target_threshold) / 0.8) + 100
    monkeypatch.setattr(
        context_service,
        "MODEL_CONTEXT_WINDOWS",
        (("deepseek-chat", window),),
    )


async def _prune_sufficient_scenario(factory, tmp_path, monkeypatch):
    await _seed_world(factory, tmp_path)
    big_result = "R" * 40_000
    _install_fake_tool(monkeypatch, summary=big_result)
    # 当前 loop 的折叠 note 默认只留 220 字；此测试模拟旧/大 tool_result 记录，
    # 让 executor 持久化完整 summary，验证 pruner 对真实大结果的裁剪。
    import assistant.loop as loop_mod

    monkeypatch.setattr(
        loop_mod, "_step_note", lambda summary, budget=220: str(summary)
    )
    base = await _base_tokens(factory)
    result_tokens = _message_tokens(big_result)
    _set_window_for_threshold(monkeypatch, base + int(result_tokens * 1.8))

    c = _AutoClient(
        [
            {"tool_calls": [_tc("call_big1", "read_progress", {})], "text": "读1"},
            {
                "tool_calls": [_tc("call_big2", "read_progress", {"i": 2})],
                "text": "读2",
            },
            "完成",
        ],
        chat_text="SHOULD-NOT-SUMMARIZE",
    )
    _run, rec = await _turn(factory, c, "裁剪问题", "prune-ok-1", monkeypatch)
    assert rec.status == "completed"
    assert c.chat_calls == []  # 裁剪后重新计量已低于阈值 → 不发起摘要
    sid = await _session_id(factory)
    assert await _compactions(factory, sid) == []
    assert await _events(factory, sid, "compaction.start") == []
    prune_events = await _events(factory, sid, "compaction.prune")
    assert prune_events
    payload = json.loads(prune_events[0].payload_json)
    assert payload["trigger"] == "auto_pressure"
    assert payload["pruned_count"] >= 1
    assert payload["saved_chars"] > 0

    # 触发裁剪后的下一次请求：旧工具结果变占位，最新结果保留；配对仍在。
    final_request = c.calls[2]["messages"]
    tool_rows = {m["tool_call_id"]: m for m in final_request if m.get("role") == "tool"}
    assert set(tool_rows) == {"call_big1", "call_big2"}
    assert tool_rows["call_big1"]["content"].startswith("［工具结果已裁剪")
    assert big_result not in tool_rows["call_big1"]["content"]
    assert tool_rows["call_big2"]["content"] == big_result
    call_ids = {
        t["id"]
        for m in final_request
        if m.get("role") == "assistant"
        for t in (m.get("tool_calls") or [])
    }
    assert call_ids == {"call_big1", "call_big2"}
    async with factory() as db:
        from models.agent_runtime import AgentMessage

        rows = {
            str(row.tool_call_id): row
            for row in (
                await db.scalars(
                    select(AgentMessage).where(
                        AgentMessage.session_id == sid,
                        AgentMessage.role == "tool",
                    )
                )
            ).all()
        }
    assert big_result not in rows["call_big1"].content
    pruned_payload = json.loads(rows["call_big1"].payload_json)["pruned"]
    assert pruned_payload["trigger"] == "auto_pressure"
    assert pruned_payload["chars_before"] == len(big_result)
    assert json.loads(rows["call_big2"].payload_json).get("pruned") is None


def test_tool_results_pruned_first_and_skip_summary_when_enough(tmp_path, monkeypatch):
    _run(
        tmp_path,
        lambda factory: _prune_sufficient_scenario(factory, tmp_path, monkeypatch),
    )


async def _prune_then_summary_scenario(factory, tmp_path, monkeypatch):
    await _seed_world(factory, tmp_path)
    big_result = "Q" * 30_000
    huge_text = "H" * 60_000
    _install_fake_tool(monkeypatch, summary=big_result)
    import assistant.loop as loop_mod

    monkeypatch.setattr(
        loop_mod, "_step_note", lambda summary, budget=220: str(summary)
    )
    base = await _base_tokens(factory)
    result_tokens = _message_tokens(big_result)
    huge_tokens = _message_tokens(huge_text)
    # 触发时（两个 tool 结果 + 大段 assistant 文本）> 阈值；裁掉旧结果后仍 > 阈值。
    _set_window_for_threshold(monkeypatch, base + result_tokens + huge_tokens // 2)

    c1 = _AutoClient(["第一轮答复"])
    await _turn(factory, c1, "第一轮问题", "prune-then-sum-1", monkeypatch)

    c2 = _AutoClient(
        [
            {"tool_calls": [_tc("call_prune1", "read_progress", {})], "text": "读1"},
            {
                "tool_calls": [_tc("call_prune2", "read_progress", {"i": 2})],
                "text": huge_text,
            },
            "完成",
        ],
        chat_text="POST-PRUNE-SUMMARY",
    )
    _run2, rec2 = await _turn(
        factory, c2, "第二轮问题", "prune-then-sum-2", monkeypatch
    )
    assert rec2.status == "completed"
    assert len(c2.chat_calls) >= 1  # 裁剪后仍超阈值 → 摘要
    assert _summary_is_first(c2.calls[-1]["messages"])
    assert "POST-PRUNE-SUMMARY" in c2.calls[-1]["messages"][0]["content"]

    sid = await _session_id(factory)
    compactions = await _compactions(factory, sid)
    assert compactions
    async with factory() as db:
        all_events = list(
            (
                await db.scalars(
                    select(AgentEvent)
                    .where(
                        AgentEvent.session_id == sid,
                        AgentEvent.type.in_(
                            [
                                "compaction.prune",
                                "compaction.start",
                                "compaction.summary",
                                "compaction.end",
                            ]
                        ),
                    )
                    .order_by(AgentEvent.id)
                )
            ).all()
        )
    types = [e.type for e in all_events]
    assert "compaction.prune" in types and "compaction.start" in types
    assert types.index("compaction.prune") < types.index("compaction.start")
    assert "compaction.summary" in types and "compaction.end" in types
    start = json.loads(
        next(e.payload_json for e in all_events if e.type == "compaction.start")
    )
    assert start["trigger"] == "auto_pressure"


def test_prune_runs_before_summary_when_still_over_threshold(tmp_path, monkeypatch):
    _run(
        tmp_path,
        lambda factory: _prune_then_summary_scenario(factory, tmp_path, monkeypatch),
    )


# ── 6) 摘要失败：重试一次成功后成功；持续失败降级不伪完成 ─────────────


async def _summary_retry_success_scenario(factory, tmp_path, monkeypatch):
    monkeypatch.setattr(
        context_service,
        "MODEL_CONTEXT_WINDOWS",
        (("deepseek-chat", 40_000),),
    )
    await _seed_world(factory, tmp_path)
    c1 = _AutoClient(["L" * 100_000])
    await _turn(factory, c1, "第一轮问题", "retry-sum-1", monkeypatch)

    c2 = _AutoClient(
        ["第二轮答复"],
        chat_text="RETRY-SUMMARY",
        chat_failures=1,
    )
    _run2, rec2 = await _turn(factory, c2, "第二轮问题", "retry-sum-2", monkeypatch)
    assert rec2.status == "completed"
    assert len(c2.chat_calls) == 2  # 首次摘要失败 → 重试一次
    sid = await _session_id(factory)
    compactions = await _compactions(factory, sid)
    assert len(compactions) == 1
    failed = await _events(factory, sid, "compaction.failed")
    assert len(failed) == 1
    starts = await _events(factory, sid, "compaction.start")
    ends = await _events(factory, sid, "compaction.end")
    assert len(starts) == 2 and len(ends) == 1
    assert "RETRY-SUMMARY" in c2.calls[0]["messages"][0]["content"]


def test_summary_failure_retried_once_then_succeeds(tmp_path, monkeypatch):
    _run(
        tmp_path,
        lambda factory: _summary_retry_success_scenario(factory, tmp_path, monkeypatch),
    )


async def _summary_always_fail_scenario(factory, tmp_path, monkeypatch):
    monkeypatch.setattr(
        context_service,
        "MODEL_CONTEXT_WINDOWS",
        (("deepseek-chat", 40_000),),
    )
    await _seed_world(factory, tmp_path)
    c1 = _AutoClient(["L" * 100_000])
    await _turn(factory, c1, "第一轮问题", "fail-sum-1", monkeypatch)

    c2 = _AutoClient(
        ["第二轮答复"],
        chat_error=RuntimeError("summary model permanently down"),
    )
    _run2, rec2 = await _turn(factory, c2, "第二轮问题", "fail-sum-2", monkeypatch)
    assert rec2.status == "completed"  # 压力触发摘要失败 → 降级用原上下文继续
    assert len(c2.chat_calls) == 2  # 最多重试一次
    assert not _summary_is_first(c2.calls[0]["messages"])
    sid = await _session_id(factory)
    assert await _compactions(factory, sid) == []
    assert await _events(factory, sid, "compaction.summary") == []
    assert await _events(factory, sid, "compaction.end") == []
    assert len(await _events(factory, sid, "compaction.failed")) == 2
    assert len(await _events(factory, sid, "compaction.start")) == 2


def test_pressure_summary_failure_retries_then_degrades_no_fake_summary(
    tmp_path, monkeypatch
):
    _run(
        tmp_path,
        lambda factory: _summary_always_fail_scenario(factory, tmp_path, monkeypatch),
    )


# ── 7) 摘要 usage 计入 run 预算：预算仅被摘要推过线时 budget_exhausted ──


async def _summary_budget_scenario(factory, tmp_path, monkeypatch):
    monkeypatch.setattr(
        context_service,
        "MODEL_CONTEXT_WINDOWS",
        (("deepseek-chat", 40_000),),
    )
    await _seed_world(factory, tmp_path)
    limits = RuntimeLimits(run_token_budget=35)
    c1 = _AutoClient(["L" * 100_000])  # main 20+10=30 < 35 → 第一轮 completed
    _run1, rec1 = await _turn(
        factory, c1, "第一轮问题", "budget-1", monkeypatch, limits=limits
    )
    assert rec1.status == "completed"

    c2 = _AutoClient(["第二轮答复"], chat_text="BUDGET-SUMMARY")
    run2, rec2 = await _turn(
        factory, c2, "第二轮问题", "budget-2", monkeypatch, limits=limits
    )
    # summary 11+7=18 + main 20+10=30 = 48 >= 35；单 main 30 本不会触顶。
    assert len(c2.chat_calls) == 1
    assert rec2.status == "budget_exhausted"
    assert rec2.run_id == run2
    sid = await _session_id(factory)
    assert len(await _compactions(factory, sid)) == 1


def test_summary_usage_counts_toward_run_budget_and_exhausts(tmp_path, monkeypatch):
    _run(
        tmp_path,
        lambda factory: _summary_budget_scenario(factory, tmp_path, monkeypatch),
    )


# ── 8) 摘要失败时 provider 真有 usage 也要计入预算/记录 ────────────────


async def _failed_summary_usage_scenario(factory, tmp_path, monkeypatch):
    await _seed_world(factory, tmp_path)
    c1 = _AutoClient(["第一轮答复"])
    await _turn(factory, c1, "第一轮问题", "failusage-1", monkeypatch)
    sid = await _session_id(factory)
    fake = _AutoClient(["unused"], chat_text="", chat_tokens=(11, 7))
    tracker = RunBudgetTracker(RuntimeLimits())
    async with factory() as db:
        with pytest.raises(compaction_service.CompactionError):
            await compaction_service.compact_session(
                db,
                session_id=sid,
                user_id="u1",
                client=fake,
                model="deepseek-chat",
                provider="openai",
                usage_tracker=tracker,
            )
        await db.commit()
    assert tracker.tokens_in == 11 and tracker.tokens_out == 7
    assert await _compactions(factory, sid) == []
    failed = await _events(factory, sid, "compaction.failed")
    assert len(failed) == 1
    payload = json.loads(failed[0].payload_json)
    assert payload["usage"] == {"tokens_in": 11, "tokens_out": 7}
    assert payload["usage_reported"] is True


def test_failed_summary_usage_is_counted_and_recorded(tmp_path, monkeypatch):
    _run(
        tmp_path,
        lambda factory: _failed_summary_usage_scenario(factory, tmp_path, monkeypatch),
    )
