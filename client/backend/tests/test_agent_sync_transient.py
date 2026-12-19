"""c-agent-client-sync 2.4：暂态 bus / follow 转发 / attempt settlement 测试。

覆盖：
- 进程内 TransientBus 契约（seq/offset/phase/kind、不占 durable 游标）、多订阅者
  独立、按 session/run 路由隔离、慢订阅者有界 drop 且不阻塞发布；
- executor 的 thinking/text_delta/tool 过程暂态帧：只走 bus，不写 agent_events，
  durable session_seq 稠密、不丢不重，attempt settlement/message 衔接；
- follow SSE 服务层转发暂态帧、不串会话/不推进游标、include_transient=false；
- 运行中 snapshot 含 active_attempt 前缀；客户端断流不改 run/queue/终态；
- 取消/上游失败/预算耗尽/重启四种终态路径的 durable 收口对照。
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta

from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import ai_client as ai_client_mod
import models  # noqa: F401 — 注册 Base.metadata 全部表
from assistant import agent_command_service as cmd
from assistant import agent_loop_executor as exec_mod
from assistant import agent_repository as repo
from assistant import agent_snapshot_service as snapshot_service
from assistant import agent_startup_service as startup
from assistant import agent_sync_contract as contract
from assistant import agent_sync_service as sync
from assistant import loop as loop_mod
from assistant.agent_loop_executor import AgentLoopExecutor
from assistant.agent_runtime_limits import RuntimeLimits
from assistant.agent_transient_bus import TransientBus, reset_transient_bus
from assistant.agent_worker import AgentWorker, request_run_cancel
from assistant.tools import Tool, ToolResult
from db import Base
from models.agent_runtime import (
    AgentAttempt,
    AgentEvent,
    AgentMessage,
    AgentRun,
)
from models.project import Novel

# ── 测试基座（与 test_agent_loop_executor / test_agent_sync_events 同构）──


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


def _run(tmp_path, scenario, name: str = "agent_sync_transient.db"):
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


async def _seed_novel(factory, tmp_path) -> None:
    async with factory() as db:
        db.add(
            Novel(
                id="n1",
                user_id="u1",
                name="测试书",
                slug="transient-book",
                root_path=str(tmp_path / "novel"),
            )
        )
        await db.commit()


async def _seed_session_only(factory) -> str:
    async with factory() as db:
        row = await repo.create_session(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            make_current=True,
            now=_t(1),
        )
        await db.commit()
        return row.id


async def _submit(
    factory,
    text: str,
    *,
    command_id: str,
    snapshot: dict | None = None,
    thread: str = "ch:prose",
    now: datetime | None = None,
) -> dict:
    async with factory() as db:
        receipt = await cmd.dispatch_command(
            db,
            command_id=command_id,
            user_id="u1",
            command_type="submit_input",
            payload={
                "novel_id": "n1",
                "thread_key": thread,
                "text": text,
                "snapshot": snapshot or {"page": "write"},
            },
            now=now or _t(1),
        )
        await db.commit()
        return dict(receipt.result)


def _final(text: str) -> str:
    return json.dumps(
        {"thought": "收口", "action": "final", "tool": "", "args": {}, "reply": text},
        ensure_ascii=False,
    )


def _tool_action(name: str, args: dict) -> str:
    return json.dumps(
        {
            "thought": "干一票",
            "action": "tool",
            "tool": name,
            "args": args,
            "reply": "",
        },
        ensure_ascii=False,
    )


class _TextClient:
    def __init__(
        self,
        steps: list[str],
        *,
        tokens_in: int = 20,
        tokens_out: int = 10,
        thinking: str = "想一下",
    ):
        self.steps = list(steps)
        self.tokens_in = tokens_in
        self.tokens_out = tokens_out
        self.thinking = thinking
        self.calls: list[dict] = []

    async def chat_stream(self, **kwargs):
        from ai_client import StreamEvent

        self.calls.append(dict(kwargs))
        text = self.steps.pop(0) if self.steps else _final("好了。")
        if self.thinking:
            yield StreamEvent(thinking=self.thinking)
        yield StreamEvent(
            text=text,
            is_done=True,
            tokens=self.tokens_out,
            tokens_in=self.tokens_in,
        )

    async def chat(self, **kwargs):
        self.calls.append({"compact": kwargs})
        return "压缩摘要"


class _NativeClient:
    """脚本化 native 客户端：每轮 =(正文, [tool_calls])。"""

    def __init__(
        self,
        turns: list[tuple[str, list[dict]]],
        *,
        thinking: str = "想一下",
        tokens_in: int = 20,
        tokens_out: int = 10,
    ):
        self.turns = list(turns)
        self.thinking = thinking
        self.tokens_in = tokens_in
        self.tokens_out = tokens_out
        self.calls: list[dict] = []

    def supports_native_tools(self) -> bool:
        return True

    async def chat_stream(self, **kwargs):
        from ai_client import StreamEvent

        text, calls = self.turns.pop(0) if self.turns else ("先到这里。", [])
        self.calls.append(dict(kwargs))
        if self.thinking:
            yield StreamEvent(thinking=self.thinking)
        if calls:
            yield StreamEvent(tool_calls=calls)
        yield StreamEvent(
            text=text,
            is_done=True,
            tokens=self.tokens_out,
            tokens_in=self.tokens_in,
        )

    async def chat(self, **kwargs):
        self.calls.append({"compact": kwargs})
        return "压缩摘要"


def _tc(call_id: str, name: str, args: dict) -> dict:
    return {
        "id": call_id,
        "name": name,
        "arguments": args,
        "args_raw": json.dumps(args, ensure_ascii=False),
    }


def _patch_client(monkeypatch, client) -> None:
    async def _get(_novel_id, *, api_config_id=None, model=None):
        return client

    monkeypatch.setattr(ai_client_mod, "get_ai_client_for_novel", _get)


def _install_fake_tool(monkeypatch, *, kind: str = "read", called=None):
    async def fake_run_tool(ctx, name, args):
        if called is not None:
            called.append({"name": name, "args": args})
        return ToolResult(ok=True, summary="读到的结果")

    tool = Tool(
        name="read_progress",
        kind=kind,
        description="读进度",
        fn=fake_run_tool,
    )
    monkeypatch.setattr(
        loop_mod, "get_tool", lambda n: tool if n == "read_progress" else None
    )
    monkeypatch.setattr(loop_mod, "run_tool", fake_run_tool)
    monkeypatch.setattr(
        exec_mod, "get_tool", lambda n: tool if n == "read_progress" else None
    )
    return fake_run_tool


def _worker(factory, executor, *, limits=None, heartbeat_interval=5, lease_ttl=30):
    return AgentWorker(
        session_factory=factory,
        executor=executor,
        worker_id="w1",
        limits=limits,
        lease_ttl=lease_ttl,
        heartbeat_interval=heartbeat_interval,
    )


async def _all_messages(factory) -> list[AgentMessage]:
    async with factory() as db:
        return list(
            (
                await db.scalars(
                    select(AgentMessage).order_by(AgentMessage.seq, AgentMessage.id)
                )
            ).all()
        )


async def _all_events(factory) -> list[AgentEvent]:
    async with factory() as db:
        return list(
            (await db.scalars(select(AgentEvent).order_by(AgentEvent.id))).all()
        )


async def _all_attempts(factory) -> list[AgentAttempt]:
    async with factory() as db:
        return list(
            (
                await db.scalars(
                    select(AgentAttempt).order_by(AgentAttempt.started_at, AgentAttempt.id)
                )
            ).all()
        )


def _event_payloads(events, event_type: str) -> list[dict]:
    return [
        json.loads(e.payload_json or "{}")
        for e in events
        if e.type == event_type
    ]


async def _wait_attempt_content(factory, *, timeout: float = 3.0) -> AgentAttempt:
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        async with factory() as db:
            attempt = await db.scalar(
                select(AgentAttempt).order_by(AgentAttempt.started_at, AgentAttempt.id)
            )
            if attempt is not None and attempt.content:
                return attempt
        await asyncio.sleep(0.01)
    raise AssertionError("attempt 前缀在有界间隔内未落库")


async def _wait_attempt_prefix(
    factory, expected: str, *, timeout: float = 3.0
) -> str:
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        async with factory() as db:
            rows = list(
                (
                    await db.scalars(
                        select(AgentAttempt).order_by(
                            AgentAttempt.started_at, AgentAttempt.id
                        )
                    )
                ).all()
            )
            if rows and expected in (rows[-1].content or ""):
                return rows[-1].content or ""
        await asyncio.sleep(0.01)
    raise AssertionError("attempt 前缀未在预期时间内 flush")


async def _next_frame(gen, timeout: float = 3.0):
    return await asyncio.wait_for(gen.__anext__(), timeout)


async def _collect_until(gen, predicate, *, timeout: float = 3.0):
    frames = []
    while True:
        frame = await _next_frame(gen, timeout)
        frames.append(frame)
        if predicate(frame):
            return frames


async def _all_frames(gen, *, timeout: float = 3.0):
    frames = []
    while True:
        try:
            frames.append(await _next_frame(gen, timeout))
        except StopAsyncIteration:
            return frames


def _make_frame(
    *,
    session_id: str,
    seq: int,
    run_id: str = "r1",
    event_type: str = "assistant.text_delta",
    phase: str = "text",
    offset: int = 0,
    attempt_id: str | None = "a1",
    message_id: str | None = None,
    payload: dict | None = None,
) -> dict:
    return contract.transient_frame(
        event_type=event_type,
        phase=phase,
        session_id=session_id,
        run_id=run_id,
        seq=seq,
        offset=offset,
        attempt_id=attempt_id,
        message_id=message_id,
        payload=payload if payload is not None else {"text": f"t{seq}"},
        user_id="u1",
        novel_id="n1",
        thread_key="tab",
    )


# ── 1) bus 契约：多订阅者/路由隔离/有界 drop ────────────────────────────


async def _bus_scenario() -> None:
    bus = TransientBus(default_queue_size=16)
    s1 = bus.subscribe(session_id="s1", maxsize=2)
    s2 = bus.subscribe(session_id="s1")
    other = bus.subscribe(session_id="s2")

    for seq in (1, 2, 3):
        bus.publish(_make_frame(session_id="s1", seq=seq))

    # s1 有界队列丢最旧（保留最新 2 帧），但 received 统计全部入队尝试。
    assert s1.received == 3 and s1.dropped == 1
    assert [f["seq"] for f in s1.drain()] == [2, 3]
    assert [f["seq"] for f in s2.drain()] == [1, 2, 3]
    assert other.drain() == []

    published = bus.publish(
        _make_frame(session_id="s1", seq=4, message_id="m1", payload={"text": "尾"})
    )
    assert published["kind"] == "transient"
    assert published["durable"] is False
    assert published["cursor"] is None
    assert published["payload"] == {"text": "尾"}
    assert published["message_id"] == "m1"
    assert published["type"] == "assistant.text_delta"
    assert published["phase"] == "text"
    assert published["seq"] == 4 and published["offset"] == 0

    # 按 run 过滤：r1 帧不唤醒 r2 订阅
    run_sub = bus.subscribe(session_id="s1", run_id="r2")
    waiter = asyncio.create_task(run_sub.get(timeout=0.05))
    bus.publish(_make_frame(session_id="s1", seq=5, run_id="r1"))
    assert await asyncio.wait_for(waiter, 1.0) is None
    waiter2 = asyncio.create_task(run_sub.get(timeout=1.0))
    await asyncio.sleep(0)
    bus.publish(_make_frame(session_id="s1", seq=6, run_id="r2"))
    got = await asyncio.wait_for(waiter2, 1.0)
    assert got is not None and got["seq"] == 6

    # 大量发布：发布方同步返回，慢订阅者只丢最旧，其它订阅者独立全收。
    slow = bus.subscribe(session_id="s-low", maxsize=1)
    fast = bus.subscribe(session_id="s-low", maxsize=4096)
    for seq in range(1, 501):
        bus.publish(_make_frame(session_id="s-low", seq=seq))
    assert slow.received == 500 and slow.dropped == 499
    assert [f["seq"] for f in slow.drain()] == [500]
    assert len(fast.drain(None)) == 500

    # close 退订且幂等
    before = bus.subscriber_count
    s1.close()
    s1.close()
    assert bus.subscriber_count == before - 1
    bus.publish(_make_frame(session_id="s1", seq=7))
    assert s1.drain() == []
    bus.close_all()
    assert bus.subscriber_count == 0


def test_transient_bus_contract_multi_subscriber_and_bounded_drop():
    asyncio.run(_bus_scenario())


# ── 2) follow 服务层：暂态转发/游标不动/会话隔离 ─────────────────────────


async def _follow_routing_scenario(factory, tmp_path) -> None:
    await _seed_novel(factory, tmp_path)
    sid = await _seed_session_only(factory)
    bus = reset_transient_bus()
    assert bus is not None
    gen = sync.follow_thread_frames(
        user_id="u1",
        novel_id="n1",
        thread_key="tab",
        session_id=sid,
        after_seq=0,
        limit=50,
        session_factory=factory,
        poll_interval=0.05,
        heartbeat_interval=0.02,
    )
    initial = await _collect_until(gen, lambda f: f["kind"] == "heartbeat")
    hb = initial[-1]
    assert hb["cursor"] == {"session_id": sid, "session_seq": 0}
    assert bus.subscriber_count == 1

    # 别的会话的暂态帧不应被订阅/转发；同会话帧立即产出且不改 durable 游标。
    bus.publish(_make_frame(session_id="other-session", seq=1, run_id="r-other"))
    bus.publish(_make_frame(session_id=sid, seq=1, run_id="r1"))
    frames = await _collect_until(gen, lambda f: f["kind"] == "transient")
    transient = [f for f in frames if f["kind"] == "transient"]
    assert len(transient) == 1
    assert transient[0]["session_id"] == sid
    assert transient[0]["run_id"] == "r1"
    assert transient[0]["durable"] is False and transient[0]["cursor"] is None
    # 暂态帧不压制心跳：心跳仍带 run/队列/游标，且会话游标未因暂态推进。
    for key in ("run_status", "queue_state", "scope_cursors", "cursor"):
        assert key in hb
    next_heartbeat = await _collect_until(gen, lambda f: f["kind"] == "heartbeat")
    hb2 = next_heartbeat[-1]
    assert hb2["cursor"] == {"session_id": sid, "session_seq": 0}
    assert hb2["session_seq"] == 0
    # 暂态帧不会进入 durable 事件表/游标
    assert await _all_events(factory) == []
    await gen.aclose()
    assert bus.subscriber_count == 0

    # include_transient=false：不订阅、不转发暂态帧
    bus.publish(_make_frame(session_id=sid, seq=2, run_id="r1"))
    gen_no = sync.follow_thread_frames(
        user_id="u1",
        novel_id="n1",
        thread_key="tab",
        session_id=sid,
        after_seq=0,
        limit=50,
        include_transient=False,
        session_factory=factory,
        poll_interval=0.01,
        heartbeat_interval=3600.0,
        max_polls=1,
    )
    frames_no = await _all_frames(gen_no)
    assert all(f["kind"] != "transient" for f in frames_no)
    assert bus.subscriber_count == 0
    bus.close_all()


def test_follow_forwards_transient_frames_without_touching_cursor(tmp_path):
    _run(tmp_path, lambda factory: _follow_routing_scenario(factory, tmp_path))


# ── 3) executor：thinking/text/tool 暂态 → durable 边界不丢不重 ───────────


async def _executor_scenario(factory, tmp_path, monkeypatch) -> None:
    bus = reset_transient_bus()
    await _seed_novel(factory, tmp_path)
    receipt = await _submit(factory, "看看进度", command_id="transient-1")
    sid = receipt["session_id"]
    assert isinstance(sid, str)
    slow = bus.subscribe(session_id=sid, maxsize=1)
    sub = bus.subscribe(session_id=sid, maxsize=4096)
    other = bus.subscribe(session_id="unrelated", maxsize=128)
    called: list[dict] = []
    _install_fake_tool(monkeypatch, called=called)
    client = _NativeClient(
        [
            (
                "我先看看进度，把这一章的细节都核对一遍再继续。",
                [_tc("call_1", "read_progress", {"chapter": "c1"})],
            ),
            ("读完了，这一章已经核对完毕，可以继续往下写了。", []),
        ]
    )
    _patch_client(monkeypatch, client)
    executor = AgentLoopExecutor(attempt_flush_chars=4, attempt_flush_interval=0.001)
    w = _worker(factory, executor)
    records = await w.run_until_idle()
    assert [r.status for r in records] == ["completed"]
    assert len(called) == 1
    run_id = records[0].run_id
    assert isinstance(run_id, str)

    frames = sub.drain(None)
    assert other.drain() == []
    types = [f["type"] for f in frames]
    for expected in (
        "assistant.thinking",
        "assistant.text_delta",
        "tool.call",
        "tool.step_started",
        "tool.step_finished",
    ):
        assert expected in types, expected
    for frame in frames:
        assert frame["kind"] == "transient"
        assert frame["durable"] is False
        assert frame["cursor"] is None
        assert frame["session_id"] == sid
        assert frame["run_id"] == run_id
        assert frame["attempt_id"] is not None
        assert isinstance(frame["seq"], int) and frame["seq"] >= 1
        assert isinstance(frame["offset"], int) and frame["offset"] >= 0
        assert frame["phase"] in ("thinking", "text", "tool")
    assert [f["seq"] for f in frames] == list(range(1, len(frames) + 1))
    # 工具帧带已知 message_id；token 帧在 settlement 前 message_id 为空。
    tool_frames = [f for f in frames if f["phase"] == "tool"]
    assert all(isinstance(f["message_id"], str) for f in tool_frames)
    assert all(f["message_id"] is None for f in frames if f["phase"] != "tool")

    attempts = await _all_attempts(factory)
    assert len(attempts) == 2
    for attempt in attempts:
        deltas = [
            f
            for f in frames
            if f["type"] == "assistant.text_delta"
            and f["attempt_id"] == attempt.id
        ]
        streamed = "".join(f["payload"]["text"] for f in deltas)
        assert streamed
        assert attempt.content.startswith(streamed)
        thinking = [
            f
            for f in frames
            if f["type"] == "assistant.thinking"
            and f["attempt_id"] == attempt.id
        ]
        offs = 0
        for frame in thinking:
            assert frame["offset"] == offs
            offs += len(frame["payload"]["text"])

    # 慢订阅者（从不消费，队列 1）被有界 drop，不影响 run/正常订阅者。
    assert slow.received == len(frames)
    assert slow.dropped == max(0, len(frames) - 1)
    assert len(slow.drain(10)) <= 1

    events = await _all_events(factory)
    event_types = [e.type for e in events]
    for transient_type in ("assistant.thinking", "assistant.text_delta"):
        assert transient_type not in event_types
    for durable_boundary in ("tool.call", "tool.step_started", "tool.step_finished"):
        assert durable_boundary in event_types
    # durable event session_seq 稠密（暂态不再抢占序号）
    seqs = [e.session_seq for e in events]
    assert seqs == list(range(1, len(events) + 1))
    settled = _event_payloads(events, "assistant.attempt_settled")
    assert len(settled) == 2
    messages = await _all_messages(factory)
    message_ids = {m.id for m in messages}
    for payload in settled:
        assert payload["status"] == "done"
        assert payload["message_id"] in message_ids
    attempt_by_message = {a.message_id: a for a in attempts}
    assert messages[2].kind == "tool_result"  # user, tool_call, tool_result, text
    assert messages[1].id in attempt_by_message
    assert messages[-1].id in attempt_by_message
    assert messages[-1].role == "assistant" and messages[-1].status == "done"
    assert "读完了，这一章已经核对完毕" in messages[-1].content
    # settlement message / attempt 的内容与 transient 拼接一致，不丢尾不重复。
    assert attempt_by_message[messages[-1].id].content.endswith(
        "可以继续往下写了。"
    )

    # durable events API：不返回暂态类型、游标停在最后一个 durable seq。
    async with factory() as db:
        page = await sync.read_session_events_page(
            db, user_id="u1", session_id=sid, after_seq=0, limit=200
        )
    assert page["snapshot_required"] is False
    assert page["next_after_seq"] == page["latest_seq"] == len(events)
    assert all(e["durable"] for e in page["events"])
    assert not any(
        e["type"] in ("assistant.thinking", "assistant.text_delta")
        for e in page["events"]
    )
    async with factory() as db:
        page2 = await sync.read_session_events_page(
            db, user_id="u1", session_id=sid, after_seq=page["next_after_seq"]
        )
    assert page2["events"] == []
    assert page2["next_after_seq"] == page["next_after_seq"]

    # 完成后 snapshot：active_attempt 为空，messages 只有 durable settlement。
    async with factory() as db:
        result = await snapshot_service.get_thread_snapshot(
            db, user_id="u1", novel_id="n1", thread_key="ch:prose"
        )
    snapshot = result.snapshot
    assert snapshot is not None
    assert snapshot["active_run"] is None
    assert snapshot["active_attempt"] is None
    contents = "\n".join(m.get("content") or "" for m in snapshot["messages"])
    assert "读完了，这一章已经核对完毕" in contents
    assert "想一下" not in contents  # thinking 只在暂态流，不进历史
    bus.close_all()


def test_executor_transient_tool_frames_are_ephemeral_and_settlement_dedupes(
    tmp_path, monkeypatch
):
    _run(
        tmp_path,
        lambda factory: _executor_scenario(factory, tmp_path, monkeypatch),
    )


# ── 4) 运行中 snapshot 前缀 + 断流/重连 + 慢订阅 ────────────────────────


class _GatedNativeClient:
    def __init__(self, prefix: str, middle: str, suffix: str):
        self.prefix = prefix
        self.middle = middle
        self.suffix = suffix
        self.started = asyncio.Event()
        self.middle_sent = asyncio.Event()
        self.release_middle = asyncio.Event()
        self.release_final = asyncio.Event()
        self.calls = 0

    def supports_native_tools(self) -> bool:
        return True

    async def chat_stream(self, **kwargs):
        from ai_client import StreamEvent

        self.calls += 1
        yield StreamEvent(thinking="边想边写")
        yield StreamEvent(text=self.prefix, is_done=False)
        self.started.set()
        await self.release_middle.wait()
        yield StreamEvent(text=self.middle, is_done=False)
        self.middle_sent.set()
        await self.release_final.wait()
        yield StreamEvent(text=self.suffix, is_done=True, tokens=5, tokens_in=6)

    async def chat(self, **kwargs):
        return "压缩摘要"


class _ChunkThenWaitClient:
    def __init__(self, chunk: str):
        self.chunk = chunk
        self.calls = 0
        self.started = asyncio.Event()

    async def chat_stream(self, **kwargs):
        from ai_client import StreamEvent

        self.calls += 1
        yield StreamEvent(text=self.chunk, is_done=False)
        self.started.set()
        await asyncio.sleep(30)
        yield StreamEvent(text=self.chunk, is_done=True, tokens=3, tokens_in=4)

    async def chat(self, **kwargs):
        return "压缩摘要"


class _ChunkThenErrorClient:
    def __init__(self, chunk: str):
        self.chunk = chunk
        self.calls = 0

    async def chat_stream(self, **kwargs):
        from ai_client import StreamEvent

        self.calls += 1
        yield StreamEvent(text=self.chunk, is_done=False)
        yield StreamEvent(error="upstream boom")

    async def chat(self, **kwargs):
        return "压缩摘要"


async def _reconnect_prefix_scenario(factory, tmp_path, monkeypatch) -> None:
    bus = reset_transient_bus()
    await _seed_novel(factory, tmp_path)
    prefix = "这是已经交付的前缀" * 12
    middle = "中段续写"
    suffix = "收尾。"
    receipt = await _submit(factory, "慢慢写", command_id="reconnect-1")
    sid = receipt["session_id"]
    assert isinstance(sid, str)
    sub = bus.subscribe(session_id=sid, maxsize=4096)
    client = _GatedNativeClient(prefix, middle, suffix)
    _patch_client(monkeypatch, client)
    executor = AgentLoopExecutor(attempt_flush_chars=8, attempt_flush_interval=0.001)
    w = _worker(factory, executor, heartbeat_interval=0.05, lease_ttl=5)
    claimed = await w.claim_due()
    assert len(claimed) == 1
    run_id = claimed[0].run_id
    task = asyncio.create_task(w.execute_claimed(claimed[0]))
    gen = None
    base_subscribers = bus.subscriber_count
    try:
        await asyncio.wait_for(client.started.wait(), timeout=3)
        early = await _wait_attempt_content(factory)
        pre_run_frames = sub.drain(4096)
        assert any(f["type"] == "assistant.thinking" for f in pre_run_frames)
        delivered_before = "".join(
            f["payload"]["text"]
            for f in pre_run_frames
            if f["type"] == "assistant.text_delta"
        )
        assert delivered_before
        assert prefix.startswith(delivered_before)
        assert early.content == delivered_before

        # 建立 follow（第一次 __anext__ 时订阅 bus），拿到初始 durable + heartbeat。
        gen = sync.follow_thread_frames(
            user_id="u1",
            novel_id="n1",
            thread_key="ch:prose",
            session_id=sid,
            after_seq=0,
            limit=50,
            session_factory=factory,
            poll_interval=0.02,
            heartbeat_interval=3600.0,
        )
        initial = await _collect_until(gen, lambda f: f["kind"] == "heartbeat")
        assert bus.subscriber_count == base_subscribers + 1
        hb = initial[-1]
        cursor_before = hb["session_seq"]
        assert hb["run_id"] == run_id and hb["run_status"] == "running"
        assert any(
            f["kind"] == "session_event" and f["type"] == "assistant.attempt_started"
            for f in initial
        )
        assert not any(
            f["kind"] == "session_event" and f["type"] == "run.terminal"
            for f in initial
        )

        # 放行中段：executor 发布暂态帧，follow 立即转发且不推进 durable 游标。
        client.release_middle.set()
        await asyncio.wait_for(client.middle_sent.wait(), timeout=3)
        live = await _collect_until(gen, lambda f: f["kind"] == "transient")
        live_transient = [f for f in live if f["kind"] == "transient"]
        assert live_transient
        mid_frame = live_transient[-1]
        assert mid_frame["type"] == "assistant.text_delta"
        assert mid_frame["session_id"] == sid and mid_frame["run_id"] == run_id
        assert mid_frame["attempt_id"]
        assert mid_frame["offset"] == len(delivered_before)
        mid_text = mid_frame["payload"]["text"]
        delivered_after = delivered_before + mid_text
        assert (prefix + middle).startswith(delivered_after)
        assert mid_frame["durable"] is False and mid_frame["cursor"] is None
        # durable cursor 只由 durable 事件推进：暂态帧之后仍是原 durable seq。
        assert all(
            f["kind"] != "session_event" or f["session_seq"] <= cursor_before
            for f in live
        )
        await _wait_attempt_prefix(factory, delivered_after)

        # snapshot 的 active_run / active_attempt 前缀可恢复当前状态。
        async with factory() as db:
            snap_result = await snapshot_service.get_thread_snapshot(
                db, user_id="u1", novel_id="n1", thread_key="ch:prose"
            )
        snap = snap_result.snapshot
        assert snap is not None
        assert snap["active_run"] is not None
        assert snap["active_run"]["id"] == run_id
        assert snap["active_run"]["status"] == "running"
        attempt = snap["active_attempt"]
        assert attempt is not None
        assert attempt["id"] == mid_frame["attempt_id"]
        assert attempt["status"] == "streaming"
        assert attempt["content"] == delivered_after
        assert attempt["content_length"] == len(attempt["content"])
        assert snap["read_only"] is False
        reconnect_after = snap["last_event_cursor"]["session_seq"]

        # 客户端断流：关闭 follow 只退订，不改 run/queue/终态。
        state_before = await _run_state(factory, run_id)
        await gen.aclose()
        gen = None
        assert bus.subscriber_count == base_subscribers
        await asyncio.sleep(0.05)
        assert await _run_state(factory, run_id) == state_before
        assert state_before["run_status"] == "running"
        events_now = await _all_events(factory)
        assert not any(e.type == "run.terminal" for e in events_now)

        # 放行收尾：run 完成并有 durable settlement。
        client.release_final.set()
        record = await asyncio.wait_for(task, timeout=5)
        assert record.status == "completed"
        assert record.status_reason is None

        # 重连：从 snapshot cursor 之后补 durable，拿到 settlement，不含暂态帧。
        async with factory() as db:
            snap_after = await snapshot_service.get_thread_snapshot(
                db, user_id="u1", novel_id="n1", thread_key="ch:prose"
            )
        assert snap_after.snapshot is not None
        assert snap_after.snapshot["active_run"] is None
        gen2 = sync.follow_thread_frames(
            user_id="u1",
            novel_id="n1",
            thread_key="ch:prose",
            session_id=sid,
            after_seq=reconnect_after,
            limit=50,
            session_factory=factory,
            poll_interval=0.01,
            heartbeat_interval=3600.0,
        )
        reconnect = await _collect_until(
            gen2,
            lambda f: f["kind"] == "session_event"
            and f["type"] == "run.terminal",
        )
        await gen2.aclose()
        reconnect_durable = [
            f for f in reconnect if f["kind"] == "session_event"
        ]
        assert reconnect_durable
        assert all(f["durable"] for f in reconnect_durable)
        assert all(
            f["type"] not in ("assistant.thinking", "assistant.text_delta")
            for f in reconnect_durable
        )
        assert any(f["type"] == "assistant.message" for f in reconnect_durable)
        assert any(
            f["type"] == "assistant.attempt_settled" for f in reconnect_durable
        )
        assert [f["session_seq"] for f in reconnect_durable] == list(
            range(
                reconnect_after + 1,
                reconnect_after + 1 + len(reconnect_durable),
            )
        )

        messages = await _all_messages(factory)
        final = messages[-1]
        assert final.role == "assistant" and final.status == "done"
        assert final.content == prefix + middle + suffix
        attempts = await _all_attempts(factory)
        assert len(attempts) == 1
        assert attempts[0].status == "done"
        assert attempts[0].content == prefix + middle + suffix
        assert attempts[0].message_id == final.id
        # 暂态帧从未进入 durable events/snapshot 历史。
        all_events = await _all_events(factory)
        assert not any(
            e.type in ("assistant.thinking", "assistant.text_delta")
            for e in all_events
        )
        assert [e.session_seq for e in all_events] == list(
            range(1, len(all_events) + 1)
        )
        assert "边想边写" not in "\n".join(
            m.content or "" for m in messages
        )
        # 订阅者关闭后不再收到帧
        sub.close()
        assert bus.subscriber_count == 0
    finally:
        if gen is not None:
            await gen.aclose()
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        sub.close()
        bus.close_all()


async def _run_state(factory, run_id: str) -> dict:
    async with factory() as db:
        run = await db.get(AgentRun, run_id)
        assert run is not None
        return {
            "run_status": run.status,
            "run_reason": run.status_reason,
            "ended_at": run.ended_at,
            "cancel_requested": bool(run.cancel_requested),
        }


def test_reconnect_snapshot_has_attempt_prefix_and_disconnect_keeps_run_active(
    tmp_path, monkeypatch
):
    _run(
        tmp_path,
        lambda factory: _reconnect_prefix_scenario(factory, tmp_path, monkeypatch),
    )


# ── 5) 终态路径对照：cancel / upstream fail / budget / restart ───────────


async def _cancel_terminal_scenario(factory, tmp_path, monkeypatch) -> None:
    bus = reset_transient_bus()
    await _seed_novel(factory, tmp_path)
    receipt = await _submit(factory, "慢慢说", command_id="cancel-tr-1")
    sid = receipt["session_id"]
    assert isinstance(sid, str)
    sub = bus.subscribe(session_id=sid, maxsize=4096)
    chunk = "这是已经交付的前缀" * 30
    client = _ChunkThenWaitClient(chunk)
    _patch_client(monkeypatch, client)
    executor = AgentLoopExecutor(attempt_flush_chars=8, attempt_flush_interval=0.01)
    w = _worker(factory, executor, heartbeat_interval=0.05, lease_ttl=5)
    claimed = await w.claim_due()
    task = asyncio.create_task(w.execute_claimed(claimed[0]))
    try:
        await asyncio.wait_for(client.started.wait(), timeout=3)
        await _wait_attempt_content(factory)
        async with factory() as db:
            cancelled = await request_run_cancel(
                db, run_id=claimed[0].run_id, user_id="u1", now=_t(3)
            )
            assert cancelled.status == "cancelling"
            await db.commit()
        record = await asyncio.wait_for(task, timeout=5)
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    assert record.status == "cancelled"
    assert record.status_reason == "user_stop"
    attempts = await _all_attempts(factory)
    assert [a.status for a in attempts] == ["cancelled"]
    assert chunk[:20] in attempts[0].content
    messages = await _all_messages(factory)
    assert [(m.role, m.kind) for m in messages] == [
        ("user", "text"),
        ("assistant", "text"),
    ]
    assert messages[1].status == "cancelled"
    assert messages[1].content == attempts[0].content
    assert json.loads(messages[1].payload_json)["incomplete"] is True
    assert attempts[0].message_id == messages[1].id
    frames = sub.drain(None)
    assert any(f["type"] == "assistant.text_delta" for f in frames)
    assert all(f["cursor"] is None for f in frames)
    events = await _all_events(factory)
    assert all(
        e.type not in ("assistant.thinking", "assistant.text_delta") for e in events
    )
    assert sum(1 for e in events if e.type == "run.terminal") == 1
    assert messages[1].status == "cancelled"
    sub.close()
    bus.close_all()


async def _upstream_terminal_scenario(factory, tmp_path, monkeypatch) -> None:
    bus = reset_transient_bus()
    await _seed_novel(factory, tmp_path)
    receipt = await _submit(factory, "说一半就断", command_id="up-tr-1")
    sid = receipt["session_id"]
    assert isinstance(sid, str)
    sub = bus.subscribe(session_id=sid, maxsize=4096)
    chunk = "上游失败前的已交付文本" * 20
    client = _ChunkThenErrorClient(chunk)
    _patch_client(monkeypatch, client)
    w = _worker(
        factory, AgentLoopExecutor(attempt_flush_chars=8, attempt_flush_interval=0.001)
    )
    records = await w.run_until_idle()
    assert [r.status for r in records] == ["failed"]
    assert records[0].status_reason == "upstream_error"
    attempts = await _all_attempts(factory)
    assert [a.status for a in attempts] == ["failed"]
    assert chunk[:20] in attempts[0].content
    messages = await _all_messages(factory)
    assert messages[-1].status == "failed"
    assert chunk[:20] in messages[-1].content
    assert attempts[0].message_id == messages[-1].id
    assert json.loads(messages[-1].payload_json)["incomplete"] is True
    frames = sub.drain(None)
    assert any(f["type"] == "assistant.text_delta" for f in frames)
    events = await _all_events(factory)
    assert all(
        e.type not in ("assistant.thinking", "assistant.text_delta") for e in events
    )
    assert sum(1 for e in events if e.type == "run.terminal") == 1
    sub.close()
    bus.close_all()


async def _budget_terminal_scenario(factory, tmp_path, monkeypatch) -> None:
    bus = reset_transient_bus()
    await _seed_novel(factory, tmp_path)
    receipt = await _submit(factory, "先写再调用", command_id="budget-tr-1")
    sid = receipt["session_id"]
    assert isinstance(sid, str)
    sub = bus.subscribe(session_id=sid, maxsize=4096)
    _install_fake_tool(monkeypatch)
    budget_text = "先写一段，然后再调用工具核对一下进度。"
    client = _NativeClient(
        [(budget_text, [_tc("budget-call", "read_progress", {"x": 1})])]
    )
    _patch_client(monkeypatch, client)
    w = _worker(
        factory,
        AgentLoopExecutor(attempt_flush_chars=8, attempt_flush_interval=0.001),
        limits=RuntimeLimits(run_token_budget=30),
    )
    records = await w.run_until_idle()
    assert [r.status for r in records] == ["budget_exhausted"]
    assert records[0].status_reason == "budget_exhausted"
    async with factory() as db:
        run = await db.get(AgentRun, records[0].run_id)
        assert run is not None and run.status == "budget_exhausted"
    attempts = await _all_attempts(factory)
    assert len(attempts) == 1
    assert attempts[0].status == "budget_exhausted"
    frames = sub.drain(None)
    assert any(f["type"] == "assistant.text_delta" for f in frames)
    events = await _all_events(factory)
    assert not any(e.type in ("tool.call", "tool.step_started") for e in events)
    assert all(
        e.type not in ("assistant.thinking", "assistant.text_delta") for e in events
    )
    terminals = _event_payloads(events, "run.terminal")
    assert len(terminals) == 1
    assert terminals[0]["status"] == "budget_exhausted"
    messages = await _all_messages(factory)
    assert messages[-1].role == "assistant"
    assert messages[-1].status == "budget_exhausted"
    assert messages[-1].content == budget_text
    sub.close()
    bus.close_all()


async def _restart_terminal_scenario(factory, tmp_path) -> None:
    await _seed_novel(factory, tmp_path)
    sid = await _seed_session_only(factory)
    prefix = "重启前已经落库的前缀"
    async with factory() as db:
        run = await repo.create_run(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            session_id=sid,
            status="running",
            now=_t(10),
        )
        await db.commit()
        run_id = run.id
    async with factory() as db:
        # executor 只在 settlement 时才建 assistant 消息；运行中只有 attempt 前缀。
        await repo.create_attempt(
            db,
            session_id=sid,
            run_id=run_id,
            message_id=None,
            status="streaming",
            content=prefix,
            tokens_in=3,
            tokens_out=2,
            user_id="u1",
        )
        await db.commit()
    async with factory() as db:
        result = await startup.startup_cleanup(db, user_id="u1", now=_t(20))
        await db.commit()
    assert result.run_ids == (run_id,)
    assert len(result.recovered_message_ids) == 1
    async with factory() as db:
        run = await db.get(AgentRun, run_id)
        assert run is not None
        assert run.status == "interrupted"
        assert run.status_reason == "app_restart"
        msg = await db.scalar(
            select(AgentMessage).where(
                AgentMessage.run_id == run_id,
                AgentMessage.role == "assistant",
            )
        )
        assert msg is not None
        assert msg.status == "interrupted"
        assert msg.content == prefix
        assert msg.kind == "text"
        payload = json.loads(msg.payload_json or "{}")
        assert payload["recovered_prefix"] is True
        assert payload["synthetic"] is False
        msg_id = msg.id
        attempt = await db.scalar(
            select(AgentAttempt).where(AgentAttempt.run_id == run_id)
        )
        assert attempt is not None
        assert attempt.status == "interrupted"
        assert attempt.content == prefix
    async with factory() as db:
        snap_result = await snapshot_service.get_thread_snapshot(
            db, user_id="u1", novel_id="n1", thread_key="tab"
        )
    snap = snap_result.snapshot
    assert snap is not None
    assert snap["active_run"] is None
    assert snap["active_attempt"] is None
    assert any(
        m.get("id") == msg_id
        and m.get("status") == "interrupted"
        and m.get("content") == prefix
        for m in snap["messages"]
    )
    events = await _all_events(factory)
    assert any(e.type == "run.terminal" for e in events)
    assert all(
        e.type not in ("assistant.thinking", "assistant.text_delta") for e in events
    )


def test_terminal_paths_keep_durable_settlement_and_no_transient_rows(
    tmp_path, monkeypatch
):
    _run(
        tmp_path,
        lambda factory: _cancel_terminal_scenario(factory, tmp_path, monkeypatch),
        name="transient_cancel.db",
    )
    _run(
        tmp_path,
        lambda factory: _upstream_terminal_scenario(factory, tmp_path, monkeypatch),
        name="transient_upstream.db",
    )
    _run(
        tmp_path,
        lambda factory: _budget_terminal_scenario(factory, tmp_path, monkeypatch),
        name="transient_budget.db",
    )
    _run(
        tmp_path,
        lambda factory: _restart_terminal_scenario(factory, tmp_path),
        name="transient_restart.db",
    )


# ── 5) 2.5 parity：成功工具步的 UI / 数据域 assistant.effect transient ────


async def _tool_effect_transient_scenario(factory, tmp_path, monkeypatch) -> None:
    bus = reset_transient_bus()
    await _seed_novel(factory, tmp_path)
    receipt = await _submit(
        factory,
        "去设置页，把章纲概要指给我看，再切到正文",
        command_id="effect-transient-1",
        thread="ch:og",
    )
    sid = receipt["session_id"]
    sub = bus.subscribe(session_id=sid, maxsize=4096)
    client = _TextClient(
        [
            _tool_action("navigate", {"target": "settings"}),
            _tool_action("point_page_field", {"field": "summary"}),
            _tool_action("switch_tab", {"tab": "prose"}),
            _final("看好了。"),
        ]
    )
    _patch_client(monkeypatch, client)
    w = _worker(factory, AgentLoopExecutor())
    records = await w.run_until_idle()
    assert [r.status for r in records] == ["completed"]

    frames = sub.drain(None)
    effects = [f for f in frames if f["type"] == "assistant.effect"]
    assert [f["payload"]["action"] for f in effects] == [
        "navigate",
        "focus_field",
        "navigate",
    ]
    assert [f["payload"]["domain"] for f in effects] == ["ui", "ui", "ui"]
    assert [f["payload"]["target"] for f in effects] == [
        "settings",
        "summary",
        "prose",
    ]
    for frame in effects:
        assert frame["kind"] == "transient"
        assert frame["phase"] == "tool"
        assert frame["durable"] is False
        assert frame["cursor"] is None
        assert frame["session_id"] == sid
        assert isinstance(frame["message_id"], str) and frame["message_id"]
        assert set(frame["payload"]) == {
            "action", "domain", "target", "description",
        }
        assert 0 < len(frame["payload"]["description"]) <= 120
    # effect 紧跟对应 step_finished，description 取该步 resultNote[:120]。
    for idx, frame in enumerate(frames):
        if frame["type"] != "assistant.effect":
            continue
        assert idx > 0
        prev = frames[idx - 1]
        assert prev["type"] == "tool.step_finished"
        assert prev["message_id"] == frame["message_id"]
        assert frame["payload"]["description"] == (
            str(prev["payload"].get("resultNote") or "")[:120]
        )

    events = await _all_events(factory)
    assert all(e.type != "assistant.effect" for e in events)
    assert [e.session_seq for e in events] == list(range(1, len(events) + 1))
    assert "assistant.effect" not in {e.type for e in events}
    bus.close_all()


def test_tool_effect_transient_navigate_focus_and_refresh(tmp_path, monkeypatch):
    _run(
        tmp_path,
        lambda factory: _tool_effect_transient_scenario(
            factory, tmp_path, monkeypatch
        ),
        name="transient_tool_effect.db",
    )


async def _tool_effect_failure_scenario(factory, tmp_path, monkeypatch) -> None:
    bus = reset_transient_bus()
    await _seed_novel(factory, tmp_path)
    receipt = await _submit(
        factory,
        "看不清的目标",
        command_id="effect-failure-1",
        thread="ch:og",
    )
    sid = receipt["session_id"]
    sub = bus.subscribe(session_id=sid, maxsize=4096)
    client = _TextClient(
        [
            _tool_action("navigate", {"target": "no_such_view"}),
            _tool_action("point_page_field", {"field": "no_such_field"}),
            _final("没找到。"),
        ]
    )
    _patch_client(monkeypatch, client)
    w = _worker(factory, AgentLoopExecutor())
    records = await w.run_until_idle()
    assert [r.status for r in records] == ["completed"]
    frames = sub.drain(None)
    assert not any(f["type"] == "assistant.effect" for f in frames)
    finished = [
        f for f in frames if f["type"] == "tool.step_finished"
    ]
    assert len(finished) == 2
    assert all(f["payload"]["ok"] is False for f in finished)
    bus.close_all()


def test_failed_tool_step_does_not_publish_effect_transient(tmp_path, monkeypatch):
    _run(
        tmp_path,
        lambda factory: _tool_effect_failure_scenario(
            factory, tmp_path, monkeypatch
        ),
        name="transient_tool_effect_failure.db",
    )


def _set_book_grant_allow_permission(monkeypatch) -> None:
    from auth_local import service as auth_service

    def _perm() -> dict:
        return {
            "allowed": True,
            "tier": "max",
            "is_member": True,
            "expired": False,
            "entitlement": {
                "features": ["assistant-execute", "ai-plan"],
                "limits": {"max_projects": None},
            },
        }

    monkeypatch.setattr(auth_service, "check_permission", _perm)


async def _write_effect_tool_no_duplicate_scenario(
    factory, tmp_path, monkeypatch
) -> None:
    bus = reset_transient_bus()
    from assistant import agent_scope_service as scope_service

    await _seed_novel(factory, tmp_path)
    async with factory() as db:
        await scope_service.set_book_grant(
            db,
            user_id="u1",
            novel_id="n1",
            tier="allow_book",
            now=_t(0.5),
        )
        await db.commit()
    _set_book_grant_allow_permission(monkeypatch)
    receipt = await _submit(
        factory,
        "改一下卷名",
        command_id="effect-write-tool-1",
        thread="vol",
    )
    sid = receipt["session_id"]
    sub = bus.subscribe(session_id=sid, maxsize=4096)
    called: list[str] = []

    async def fake_run_tool(ctx, name, args):
        called.append(name)
        return ToolResult(ok=True, summary="已写入 vol-1：卷名")

    fake_tool = Tool(
        name="write_volume_fields",
        kind="write",
        description="假写卷字段",
        effect_domain="volumes",
        fn=fake_run_tool,
    )
    monkeypatch.setattr(
        loop_mod,
        "get_tool",
        lambda n: fake_tool if n == "write_volume_fields" else None,
    )
    monkeypatch.setattr(loop_mod, "run_tool", fake_run_tool)
    monkeypatch.setattr(
        exec_mod,
        "get_tool",
        lambda n: fake_tool if n == "write_volume_fields" else None,
    )
    client = _TextClient(
        [
            _tool_action(
                "write_volume_fields",
                {"ref": "vol-1", "fields": {"title": "新卷名"}},
            ),
            _final("改好了。"),
        ]
    )
    _patch_client(monkeypatch, client)
    w = _worker(factory, AgentLoopExecutor())
    records = await w.run_until_idle()
    assert [r.status for r in records] == ["completed"]
    assert called == ["write_volume_fields"]
    frames = sub.drain(None)
    # durable write.effect 负责刷新；该工具不得再发 transient assistant.effect。
    assert not any(f["type"] == "assistant.effect" for f in frames)
    assert any(f["type"] == "tool.step_finished" for f in frames)
    bus.close_all()


def test_write_effect_tool_does_not_publish_duplicate_effect_transient(
    tmp_path, monkeypatch
):
    _run(
        tmp_path,
        lambda factory: _write_effect_tool_no_duplicate_scenario(
            factory, tmp_path, monkeypatch
        ),
        name="transient_tool_effect_write_no_dupe.db",
    )
