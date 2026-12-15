"""c-agent-runtime-sqlite 2.7：单 run token/成本预算计量与触顶收口测试。

覆盖：
- RuntimeLimits 默认值/产品配置覆盖；成本上限默认关闭，启用后与 token 先到者触发；
- 预算 tracker 增量、持久累计/attempt 对账（不重复计数）；
- AgentLoop 主循环/工具内部/自动 compact 的用量全部计入本 run；
- 触顶在下一步模型/工具调用前生效（不再调用模型/工具）、保留已交付前缀；
- 触顶后队列 paused/budget_exhausted、文案用当前配置值、不自动重试；
- 继续后新 run 新预算；等待审批恢复后从持久用量恢复；
- 取消/checkpoint 失败/fence 失效的优先级不产生第二个终态。
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from datetime import datetime, timedelta

import pytest
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import ai_client as ai_client_mod
import models  # noqa: F401 —— 注册 Base.metadata 全部表
from ai_client import AIClient
from assistant import agent_budget_service as budget
from assistant import agent_command_service as cmd
from assistant import agent_fence_service as fence
from assistant import agent_loop_executor as exec_mod
from assistant import agent_repository as repo
from assistant import loop as loop_mod
from assistant.agent_budget_service import (
    RunBudgetTracker,
    evaluate_budget,
    load_persisted_usage,
    note_model_usage,
)
from assistant.agent_loop_executor import AgentLoopExecutor
from assistant.agent_runtime_limits import RuntimeLimits, budget_exhausted_message
from assistant.agent_worker import (
    AgentWorker,
    mark_run_waiting_approval,
    request_run_cancel,
)
from assistant.loop import AgentLoop, LoopConfig
from assistant.tools import Tool, ToolResult
from db import Base
from models.agent_runtime import (
    AgentAttempt,
    AgentEvent,
    AgentInbox,
    AgentMessage,
    AgentRun,
)
from models.project import Novel

# ── 测试基座（与 test_agent_loop_executor.py 同构，独立以便单跑）───────────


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


def _run(tmp_path, scenario, name="agent_budget.db"):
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


def _t(second: float) -> datetime:
    return datetime(2026, 1, 1, 12, 0) + timedelta(seconds=second)


async def _seed_novel(factory, tmp_path) -> None:
    async with factory() as db:
        db.add(
            Novel(
                id="n1",
                user_id="u1",
                name="测试书",
                slug="budget-book",
                root_path=str(tmp_path / "novel"),
            )
        )
        await db.commit()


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


def _tool_action(name: str, args: dict, reply: str = "") -> str:
    return json.dumps(
        {
            "thought": "干一票",
            "action": "tool",
            "tool": name,
            "args": args,
            "reply": reply,
        },
        ensure_ascii=False,
    )


class _TextClient:
    """脚本化文本协议客户端；每次成功流都报告 tokens_in/tokens_out。"""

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
            text=text, is_done=True, tokens=self.tokens_out, tokens_in=self.tokens_in
        )

    async def chat(self, **kwargs):
        self.calls.append({"compact": kwargs})
        return "压缩摘要"


def _patch_client(monkeypatch, client) -> None:
    async def _get(_novel_id, *, api_config_id=None, model=None):
        return client

    monkeypatch.setattr(ai_client_mod, "get_ai_client_for_novel", _get)


def _install_fake_tool(
    monkeypatch,
    *,
    kind: str = "read",
    called: list | None = None,
    internal_tokens: tuple[int, int] | None = None,
    internal_cost: float | None = None,
):
    """只读假工具；可选在工具内部模拟一次模型调用（经 ai_client._log_call
    或 note_model_usage 的同一计量入口，属于“工具内部模型调用”）。"""

    async def fake_run_tool(ctx, name, args):
        if called is not None:
            called.append({"name": name, "args": args})
        if internal_cost is not None or internal_tokens is not None:
            ti, to = internal_tokens or (0, 0)
            if internal_cost is not None:
                note_model_usage(
                    ti, to, cost=internal_cost, operation="tool_internal_cost"
                )
            else:
                class _C:
                    logger = logging.getLogger("test-budget")
                    _base_url = "https://example.invalid/v1"
                    _model = "fake"
                    _vendor = "fake"

                AIClient._log_call(
                    _C(),
                    "tool_internal_call",
                    "fake",
                    time.perf_counter(),
                    tokens_in=ti,
                    tokens_out=to,
                )
        return ToolResult(ok=True, summary="工具结果")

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


async def _all_events(factory) -> list[AgentEvent]:
    async with factory() as db:
        return list(
            (await db.scalars(select(AgentEvent).order_by(AgentEvent.id))).all()
        )


async def _all_messages(factory) -> list[AgentMessage]:
    async with factory() as db:
        return list(
            (await db.scalars(select(AgentMessage).order_by(AgentMessage.seq))).all()
        )


def _event_payloads(events, event_type):
    return [json.loads(e.payload_json) for e in events if e.type == event_type]


def _usage_totals(events, run_id: str | None = None) -> dict:
    ti = to = 0
    cost = 0.0
    for e in events:
        if e.type != "run.usage":
            continue
        if run_id is not None and e.run_id != run_id:
            continue
        payload = json.loads(e.payload_json)
        ti += int(payload.get("tokens_in") or 0)
        to += int(payload.get("tokens_out") or 0)
        if isinstance(payload.get("cost"), (int, float)):
            cost += float(payload["cost"])
    return {"tokens_in": ti, "tokens_out": to, "cost": cost}


# ── 1) 预算判定纯函数：默认/覆盖/成本关闭/先到者 ──────────────────────────


def test_default_limits_and_product_config_override():
    limits = RuntimeLimits()
    assert limits.run_token_budget == 1_000_000
    assert limits.run_cost_budget is None
    # 成本默认关闭：任意假设金额不触发
    assert evaluate_budget(
        tokens_in=10, tokens_out=10, cost=99999.0, limits=limits
    ).trigger is None
    # token 仍生效
    hit = evaluate_budget(tokens_in=600_000, tokens_out=400_000, cost=None, limits=limits)
    assert hit.trigger == "tokens" and hit.used_tokens == 1_000_000

    overridden = RuntimeLimits.from_product_config(
        {
            "max_active_runs_per_user": 3,
            "run_token_budget": 50,
            "run_cost_budget": 1.5,
        }
    )
    assert overridden.max_active_runs_per_user == 3
    assert overridden.run_token_budget == 50
    assert overridden.run_cost_budget == 1.5
    assert evaluate_budget(
        tokens_in=30, tokens_out=20, cost=None, limits=overridden
    ).trigger == "tokens"


def test_cost_budget_disabled_never_triggers_but_token_still_does():
    limits = RuntimeLimits(run_token_budget=100, run_cost_budget=None)
    assert evaluate_budget(
        tokens_in=10, tokens_out=5, cost=1_000_000.0, limits=limits
    ).trigger is None
    hit = evaluate_budget(tokens_in=60, tokens_out=40, cost=1_000_000.0, limits=limits)
    assert hit.trigger == "tokens"


def test_cost_and_token_first_to_cross_wins():
    limits = RuntimeLimits(run_token_budget=1000, run_cost_budget=2.0)
    # 只有成本越线
    cost_only = evaluate_budget(tokens_in=100, tokens_out=50, cost=2.5, limits=limits)
    assert cost_only.trigger == "cost" and cost_only.cost_triggered is True
    # 只有 token 越线
    token_only = evaluate_budget(
        tokens_in=700, tokens_out=400, cost=1.0, limits=limits
    )
    assert token_only.trigger == "tokens"
    # 同一次增量两者都越线：超出比例更高者（先到者近似）
    both_cost = evaluate_budget(
        tokens_in=1200, tokens_out=0, cost=5.0, limits=limits
    )
    assert both_cost.trigger == "cost"
    both_token = evaluate_budget(
        tokens_in=3000, tokens_out=0, cost=2.1, limits=limits
    )
    assert both_token.trigger == "tokens"
    # 启用成本但服务端没有可得金额：不因成本触发，token 仍生效
    assert evaluate_budget(
        tokens_in=10, tokens_out=10, cost=None, limits=limits
    ).trigger is None
    # 成本关闭：不触发成本；文案函数走 token 文案
    off = RuntimeLimits(run_token_budget=100, run_cost_budget=None)
    assert evaluate_budget(tokens_in=1, tokens_out=1, cost=99.0, limits=off).trigger is None
    assert "100 tokens" in budget_exhausted_message(off, paused_count=1)


def test_tracker_accumulates_and_drains_deltas():
    tracker = RunBudgetTracker(RuntimeLimits(run_token_budget=100, run_cost_budget=3.0))
    tracker.record(20, 10)
    tracker.record(5, 5, cost=1.25)
    delta = tracker.take_pending()
    assert (delta.tokens_in, delta.tokens_out, delta.cost) == (25, 15, 1.25)
    assert tracker.take_pending() is None
    assert tracker.tokens_in == 25 and tracker.tokens_out == 15 and tracker.cost == 1.25
    assert tracker.status().trigger is None
    tracker.record(50, 20, cost=2.0)
    assert tracker.status().trigger == "tokens"  # 90 tokens >= 100? 25+15+70=110
    assert tracker.take_pending().cost == 2.0


def test_seed_reconciles_attempt_tokens_without_double_count():
    persisted = budget.PersistedBudgetUsage(
        events_tokens_in=60,
        events_tokens_out=10,
        events_cost=0.5,
        events_cost_seen=True,
        attempts_tokens_in=100,  # attempt 已落库但 usage 事件还没写出的尾部
        attempts_tokens_out=18,
    )
    tracker = RunBudgetTracker(RuntimeLimits(run_token_budget=500))
    tracker.seed(persisted)
    assert tracker.tokens_in == 100 and tracker.tokens_out == 18
    assert tracker.cost == 0.5
    reconciliation = tracker.take_pending()
    assert (reconciliation.tokens_in, reconciliation.tokens_out) == (40, 8)
    assert reconciliation.cost is None
    assert tracker.take_pending() is None

    # 下一次恢复：事件里已含 reconciled 总量 + 新用量 → attempts 不再额外累加
    persisted2 = budget.PersistedBudgetUsage(
        events_tokens_in=110,
        events_tokens_out=20,
        events_cost=0.5,
        events_cost_seen=True,
        attempts_tokens_in=100,
        attempts_tokens_out=18,
    )
    tracker2 = RunBudgetTracker(RuntimeLimits(run_token_budget=500))
    tracker2.seed(persisted2)
    assert tracker2.tokens_in == 110 and tracker2.tokens_out == 20
    assert tracker2.take_pending() is None


async def _load_persisted_scenario(factory):
    usage_events = [
        {
            "run_id": "r1",
            "tokens_in": 60,
            "tokens_out": 10,
            "cost": None,
        },
        {
            "run_id": "r1",
            "tokens_in": 20,
            "tokens_out": 5,
            "cost": 0.5,
        },
        {
            "run_id": "other",
            "tokens_in": 9999,
            "tokens_out": 9999,
            "cost": 99.0,
        },
    ]
    async with factory() as db:
        for index, payload in enumerate(usage_events, start=1):
            db.add(
                AgentEvent(
                    session_id="s1",
                    session_seq=index,
                    run_id=payload["run_id"],
                    type="run.usage",
                    payload_json=json.dumps(payload),
                )
            )
        db.add(
            AgentAttempt(
                id="a1",
                session_id="s1",
                run_id="r1",
                status="done",
                content="",
                tokens_in=70,
                tokens_out=18,
            )
        )
        db.add(
            AgentAttempt(
                id="a2",
                session_id="s1",
                run_id="r1",
                status="streaming",
                content="",
                tokens_in=30,
                tokens_out=0,
            )
        )
        db.add(
            AgentAttempt(
                id="a3",
                session_id="s1",
                run_id="other",
                status="done",
                content="",
                tokens_in=1,
                tokens_out=1,
            )
        )
        await db.commit()
    async with factory() as db:
        persisted = await load_persisted_usage(db, "r1")
    assert persisted.events_tokens_in == 80
    assert persisted.events_tokens_out == 15
    assert persisted.events_cost == 0.5 and persisted.events_cost_seen is True
    assert persisted.attempts_tokens_in == 100
    assert persisted.attempts_tokens_out == 18
    assert persisted.reconciled_tokens_in == 100
    assert persisted.reconciled_tokens_out == 18


def test_load_persisted_usage_sums_run_usage_events_and_attempts(tmp_path):
    _run(tmp_path, _load_persisted_scenario)


def test_note_model_usage_skips_loop_reported_operations_and_needs_binding():
    tracker = RunBudgetTracker(RuntimeLimits())
    # 无绑定 run：no-op（普通 router 路径不受影响）
    note_model_usage(100, 100, operation="assistant_diverge")
    assert tracker.tokens_in == 0 and tracker.tokens_out == 0

    token = budget.bind_run_usage_sink(tracker)
    try:
        note_model_usage(20, 10, operation="assistant_step")
        note_model_usage(20, 10, operation="assistant_compact")
        assert tracker.tokens_in == 0  # 主循环/compact 只走 on_usage，不重复计
        note_model_usage(7, 3, operation="assistant_diverge")
        note_model_usage(11, 2, cost=0.25, operation="summary")
        assert tracker.tokens_in == 18 and tracker.tokens_out == 5
        assert tracker.cost == 0.25
    finally:
        budget.reset_run_usage_sink(token)
    note_model_usage(9, 9, operation="assistant_diverge")
    assert tracker.tokens_in == 18  # reset 后不再计


def test_budget_exhausted_message_uses_configured_values_and_no_upgrade_language():
    limits = RuntimeLimits(run_token_budget=1_000_000, run_cost_budget=12.5)
    token_text = budget_exhausted_message(limits, paused_count=3)
    assert "1,000,000 tokens" in token_text
    assert "后面 3 条消息已暂停" in token_text
    cost_text = budget_exhausted_message(limits, paused_count=2, cost_triggered=True)
    assert "单次费用上限（12.5）" in cost_text
    assert "单次用量上限" not in cost_text
    for text in (token_text, cost_text):
        assert "升级" not in text and "档位" not in text


# ── 2) AgentLoop：自动 compact 用量通过 on_usage 计入本 run ───────────────


class _CompactUsageClient:
    async def chat_stream(self, **kwargs):
        from ai_client import StreamEvent

        yield StreamEvent(text=_final("好。"), is_done=True, tokens=5, tokens_in=7)

    async def chat(self, **kwargs):
        usage = kwargs.get("usage")
        if isinstance(usage, dict):
            usage["tokens_in"] = 300
            usage["tokens_out"] = 40
        return "这是压缩后的摘要。"


@pytest.mark.asyncio
async def test_auto_compact_usage_is_reported_through_on_usage(monkeypatch):
    monkeypatch.setattr(loop_mod.compact_mod, "should_compact", lambda *a, **k: True)
    usages: list[tuple[int, int]] = []

    async def on_usage(ti, to):
        usages.append((int(ti), int(to)))

    saved: dict = {}

    async def on_compaction(state):
        saved["state"] = state

    loop = AgentLoop(
        client=_CompactUsageClient(),
        system="sys",
        transcript=[
            {"role": "user", "content": "历史一"},
            {"role": "assistant", "content": "历史一答"},
        ],
        tool_ctx=None,
        config=LoopConfig(),
        on_usage=on_usage,
        on_compaction=on_compaction,
        context_window=10,
    )
    events = [e async for e in loop.run("继续")]
    assert events[0]["type"] == "run_start"
    assert "state" in saved
    assert (300, 40) in usages  # compact 调用的用量经 on_usage 上报
    assert (7, 5) in usages
    assert loop.result.tokens_in == 307
    assert loop.result.tokens_out == 45


# ── 3) executor 集成：触顶下一步前停止、保留前缀、文案/事件 ────────────────


async def _budget_before_tool_scenario(factory, tmp_path, monkeypatch):
    await _seed_novel(factory, tmp_path)
    await _submit(factory, "先查查进度", command_id="budget-tool-1")
    called: list = []
    _install_fake_tool(monkeypatch, called=called)
    client = _TextClient(
        [_tool_action("read_progress", {"x": 1}, reply="我先看看进度。")],
        tokens_in=20,
        tokens_out=10,
    )
    _patch_client(monkeypatch, client)
    limits = RuntimeLimits(run_token_budget=30)
    w = _worker(factory, AgentLoopExecutor(), limits=limits)
    records = await w.run_until_idle()
    assert [r.status for r in records] == ["budget_exhausted"]
    assert records[0].status_reason == "budget_exhausted"
    # 第一步模型调用已把预算用满：下一步（工具）不再执行，模型也不再调用
    assert len(client.calls) == 1
    assert called == []

    events = await _all_events(factory)
    assert not any(e.type in ("tool.call", "tool.step_started") for e in events)
    assert sum(1 for e in events if e.type == "run.terminal") == 1
    terminal = _event_payloads(events, "run.terminal")[0]
    assert terminal["status"] == "budget_exhausted"
    assert terminal["status_reason"] == "budget_exhausted"
    assert terminal["budget_trigger"] == "tokens"
    assert terminal["limit_tokens"] == 30
    assert terminal["limit_cost"] is None

    budget_events = _event_payloads(events, "run.budget_exhausted")
    assert len(budget_events) == 1
    b = budget_events[0]
    assert b["trigger"] == "tokens" and b["cost_triggered"] is False
    assert b["limit_tokens"] == 30 and b["paused_count"] == 0
    assert "30 tokens" in b["message"] and "升级" not in b["message"]

    usage = _usage_totals(events)
    assert usage == {"tokens_in": 20, "tokens_out": 10, "cost": 0.0}
    messages = await _all_messages(factory)
    # 文本协议的工具动作 reply 被冻结在协议 JSON 内（不交付正文），因此这一步
    # 没有可保留的 assistant 文本；但绝不能出现已执行的工具消息/意图。
    assert [(m.role, m.kind) for m in messages] == [("user", "text")]
    async with factory() as db:
        run = (await db.scalars(select(AgentRun))).one()
        assert run.status == "budget_exhausted"
        assert run.status_reason == "budget_exhausted"


def test_budget_exhausted_stops_before_tool_and_preserves_prefix(
    tmp_path, monkeypatch
):
    _run(
        tmp_path,
        lambda f: _budget_before_tool_scenario(f, tmp_path, monkeypatch),
    )


async def _budget_before_next_model_scenario(factory, tmp_path, monkeypatch):
    await _seed_novel(factory, tmp_path)
    await _submit(factory, "先读进度再回答", command_id="budget-tool-2")
    called: list = []
    # 第一轮模型调用 20+10=30 (<32)；工具内部模型调用 5+3=8 → 38 越线；
    # 循环进入下一步前（next_step hook）应停止，不再发起第二次模型调用。
    _install_fake_tool(
        monkeypatch, called=called, internal_tokens=(5, 3)
    )
    client = _TextClient(
        [
            _tool_action("read_progress", {}),
            _final("不应该走到第二次模型调用。"),
        ],
        tokens_in=20,
        tokens_out=10,
    )
    _patch_client(monkeypatch, client)
    limits = RuntimeLimits(run_token_budget=32)
    w = _worker(factory, AgentLoopExecutor(), limits=limits)
    records = await w.run_until_idle()
    assert [r.status for r in records] == ["budget_exhausted"]
    assert len(called) == 1  # 工具确实执行了（越线发生在工具内部调用之后）
    assert len(client.calls) == 1  # 第二次模型调用没有发生
    events = await _all_events(factory)
    usage = _usage_totals(events)
    assert usage["tokens_in"] == 25, usage
    assert usage["tokens_out"] == 13, usage
    budget_events = _event_payloads(events, "run.budget_exhausted")
    assert len(budget_events) == 1 and budget_events[0]["trigger"] == "tokens"
    terminal = _event_payloads(events, "run.terminal")
    assert len(terminal) == 1 and terminal[0]["status"] == "budget_exhausted"


def test_budget_includes_tool_internal_usage_and_stops_before_next_model(
    tmp_path, monkeypatch
):
    _run(
        tmp_path,
        lambda f: _budget_before_next_model_scenario(f, tmp_path, monkeypatch),
    )


class _NativeUsageClient:
    """native harness 假客户端：第一轮返回正文 + 一个 tool_call。"""

    def __init__(self, turns, *, tokens_in: int = 20, tokens_out: int = 10):
        self.turns = list(turns)
        self.tokens_in = tokens_in
        self.tokens_out = tokens_out
        self.calls: list[dict] = []

    def supports_native_tools(self) -> bool:
        return True

    async def chat_stream(self, **kwargs):
        from ai_client import StreamEvent

        self.calls.append(dict(kwargs))
        text, calls = self.turns.pop(0) if self.turns else ("好了。", [])
        yield StreamEvent(thinking="嗯")
        if calls:
            yield StreamEvent(tool_calls=calls)
        yield StreamEvent(
            text=text, is_done=True, tokens=self.tokens_out, tokens_in=self.tokens_in
        )

    async def chat(self, **kwargs):
        return "压缩摘要"


async def _native_budget_scenario(factory, tmp_path, monkeypatch):
    await _seed_novel(factory, tmp_path)
    await _submit(factory, "native 也要计预算", command_id="native-budget-1")
    called: list = []
    _install_fake_tool(
        monkeypatch, called=called, internal_tokens=(5, 3)
    )
    client = _NativeUsageClient(
        [
            (
                "我先看看。",
                [
                    {
                        "id": "call_n1",
                        "name": "read_progress",
                        "arguments": {},
                        "args_raw": "{}",
                    }
                ],
            ),
            ("第二次模型调用不该发生。", []),
        ]
    )
    _patch_client(monkeypatch, client)
    limits = RuntimeLimits(run_token_budget=32)
    w = _worker(factory, AgentLoopExecutor(), limits=limits)
    records = await w.run_until_idle()
    assert [r.status for r in records] == ["budget_exhausted"]
    assert len(called) == 1
    assert len(client.calls) == 1  # 下一步模型调用（step 2）没有发生
    events = await _all_events(factory)
    usage = _usage_totals(events)
    assert (usage["tokens_in"], usage["tokens_out"]) == (25, 13)
    messages = await _all_messages(factory)
    assert any("我先看看。" in m.content for m in messages if m.role == "assistant")
    assert _event_payloads(events, "run.budget_exhausted")[0]["trigger"] == "tokens"


def test_native_harness_usage_metered_and_stops_before_next_model(
    tmp_path, monkeypatch
):
    _run(tmp_path, lambda f: _native_budget_scenario(f, tmp_path, monkeypatch))


async def _cost_budget_scenario(factory, tmp_path, monkeypatch, *, enabled):
    await _seed_novel(factory, tmp_path)
    await _submit(factory, "成本开关", command_id=f"cost-{enabled}")
    called: list = []
    _install_fake_tool(
        monkeypatch,
        called=called,
        internal_tokens=(1, 0),
        internal_cost=2.0,
    )
    client = _TextClient(
        [_tool_action("read_progress", {}), _final("完成了。")],
        tokens_in=20,
        tokens_out=10,
    )
    _patch_client(monkeypatch, client)
    limits = RuntimeLimits(
        run_token_budget=1_000_000,
        run_cost_budget=(1.5 if enabled else None),
    )
    w = _worker(factory, AgentLoopExecutor(), limits=limits)
    records = await w.run_until_idle()
    events = await _all_events(factory)
    usage = _usage_totals(events)
    assert usage["cost"] == 2.0  # 服务端给出了成本就记账（即使上限关闭）

    if enabled:
        assert [r.status for r in records] == ["budget_exhausted"]
        assert len(client.calls) == 1 and len(called) == 1
        budget_events = _event_payloads(events, "run.budget_exhausted")
        assert len(budget_events) == 1
        b = budget_events[0]
        assert b["trigger"] == "cost" and b["cost_triggered"] is True
        assert b["limit_cost"] == 1.5
        assert "单次费用上限（1.5）" in b["message"]
        assert "tokens" not in b["message"]
        terminal = _event_payloads(events, "run.terminal")[0]
        assert terminal["budget_trigger"] == "cost"
        assert terminal["cost_triggered"] is True
        assert terminal["limit_cost"] == 1.5
    else:
        assert [r.status for r in records] == ["completed"]
        assert len(client.calls) == 2 and len(called) == 1
        assert _event_payloads(events, "run.budget_exhausted") == []
        terminal = _event_payloads(events, "run.terminal")[0]
        assert terminal["status"] == "completed"


def test_cost_budget_enabled_triggers_with_configured_amount(tmp_path, monkeypatch):
    _run(
        tmp_path,
        lambda f: _cost_budget_scenario(f, tmp_path, monkeypatch, enabled=True),
    )


def test_cost_budget_disabled_does_not_trigger_and_token_still_works(
    tmp_path, monkeypatch
):
    _run(
        tmp_path,
        lambda f: _cost_budget_scenario(f, tmp_path, monkeypatch, enabled=False),
    )


async def _both_cross_first_wins_scenario(factory, tmp_path, monkeypatch):
    await _seed_novel(factory, tmp_path)
    await _submit(factory, "先到者", command_id="both-1")
    called: list = []
    # 模型调用 30 tokens；工具内部 15 tokens + cost 2.0：
    # token limit 40 → 45/40=1.125；cost limit 1.5 → 2/1.5≈1.333 → 成本先到。
    _install_fake_tool(
        monkeypatch,
        called=called,
        internal_tokens=(15, 0),
        internal_cost=2.0,
    )
    client = _TextClient(
        [_tool_action("read_progress", {}), _final("不该再有下一轮")],
        tokens_in=20,
        tokens_out=10,
    )
    _patch_client(monkeypatch, client)
    limits = RuntimeLimits(run_token_budget=40, run_cost_budget=1.5)
    w = _worker(factory, AgentLoopExecutor(), limits=limits)
    records = await w.run_until_idle()
    assert [r.status for r in records] == ["budget_exhausted"]
    events = await _all_events(factory)
    budget_events = _event_payloads(events, "run.budget_exhausted")
    assert budget_events[0]["trigger"] == "cost"
    assert len(client.calls) == 1


def test_token_and_cost_both_enabled_uses_first_to_cross(tmp_path, monkeypatch):
    _run(
        tmp_path,
        lambda f: _both_cross_first_wins_scenario(f, tmp_path, monkeypatch),
    )


async def _below_budget_completes_scenario(factory, tmp_path, monkeypatch):
    await _seed_novel(factory, tmp_path)
    await _submit(factory, "正常完成", command_id="below-1")
    called: list = []
    _install_fake_tool(monkeypatch, called=called)
    client = _TextClient(
        [_tool_action("read_progress", {}), _final("一切正常。")],
        tokens_in=20,
        tokens_out=10,
    )
    _patch_client(monkeypatch, client)
    limits = RuntimeLimits(run_token_budget=100)
    w = _worker(factory, AgentLoopExecutor(), limits=limits)
    records = await w.run_until_idle()
    assert [r.status for r in records] == ["completed"]
    assert len(client.calls) == 2 and len(called) == 1
    events = await _all_events(factory)
    assert _event_payloads(events, "run.budget_exhausted") == []
    assert _usage_totals(events) == {
        "tokens_in": 40,
        "tokens_out": 20,
        "cost": 0.0,
    }
    messages = await _all_messages(factory)
    assert messages[-1].status == "done"
    assert "一切正常。" in messages[-1].content


def test_run_below_budget_completes_and_has_no_extra_limits(
    tmp_path, monkeypatch
):
    _run(tmp_path, lambda f: _below_budget_completes_scenario(f, tmp_path, monkeypatch))


# ── 4) 队列交互：触顶 paused/budget_exhausted、不自动、继续新 run 新预算 ────


async def _queue_budget_scenario(factory, tmp_path, monkeypatch):
    await _seed_novel(factory, tmp_path)
    await _submit(factory, "第一条会触顶", command_id="q-1", now=_t(1))
    await _submit(factory, "第二条等待暂停", command_id="q-2", now=_t(2))
    first_client = _TextClient(
        [_final("写到一半"), _final("如果自动运行就会看到这句")],
        tokens_in=20,
        tokens_out=10,
    )
    _patch_client(monkeypatch, first_client)
    limits = RuntimeLimits(run_token_budget=30)
    w = _worker(factory, AgentLoopExecutor(), limits=limits)
    records = await w.run_until_idle()
    assert [r.status for r in records] == ["budget_exhausted"]
    assert len(first_client.calls) == 1  # 第二条没有自动开始 / 同一 run 不重试

    async with factory() as db:
        inbox = list(
            (
                await db.scalars(
                    select(AgentInbox).order_by(AgentInbox.position)
                )
            ).all()
        )
        assert [i.status for i in inbox] == ["consumed", "paused"]
        assert inbox[1].status_reason == "budget_exhausted"
        thread = await repo.get_thread(db, "u1", "n1", "ch:prose")
        assert thread is not None
        assert thread.queue_state == "paused"
        assert thread.queue_reason == "budget_exhausted"
        runs = list(
            (await db.scalars(select(AgentRun).order_by(AgentRun.started_at))).all()
        )
        assert len(runs) == 1
        first_run_id = runs[0].id

    events = await _all_events(factory)
    budget_events = _event_payloads(events, "run.budget_exhausted")
    assert len(budget_events) == 1
    assert budget_events[0]["paused_count"] == 1
    assert "后面 1 条消息已暂停" in budget_events[0]["message"]
    assert sum(1 for e in events if e.type == "run.terminal") == 1
    # 已交付的最终回复前缀保留（非成功终态但内容不丢）
    messages = await _all_messages(factory)
    assert messages[-1].role == "assistant"
    assert messages[-1].status == "budget_exhausted"
    assert "写到一半" in messages[-1].content
    assert json.loads(messages[-1].payload_json)["incomplete"] is True

    # 显式继续：新 run / 新预算（旧 run 已用量不迁移到新 run）
    async with factory() as db:
        await cmd.dispatch_command(
            db,
            command_id="q-continue",
            user_id="u1",
            command_type="continue_one",
            payload={"novel_id": "n1", "thread_key": "ch:prose"},
            now=_t(3),
        )
        await db.commit()
    second_client = _TextClient(
        [_final("继续后的新 run")], tokens_in=10, tokens_out=5
    )
    _patch_client(monkeypatch, second_client)
    records = await w.run_until_idle()
    assert [r.status for r in records] == ["completed"]
    assert len(second_client.calls) == 1
    async with factory() as db:
        runs = list(
            (await db.scalars(select(AgentRun).order_by(AgentRun.started_at))).all()
        )
        assert len(runs) == 2
        new_run = next(r for r in runs if r.id != first_run_id)
        assert new_run.status == "completed"
        thread = await repo.get_thread(db, "u1", "n1", "ch:prose")
        assert thread.queue_state == "queued" and thread.queue_reason is None

    events = await _all_events(factory)
    # 两个 run 各自的 usage 独立：旧 30，新 15
    assert _usage_totals(events, first_run_id) == {
        "tokens_in": 20,
        "tokens_out": 10,
        "cost": 0.0,
    }
    assert _usage_totals(events, new_run.id) == {
        "tokens_in": 10,
        "tokens_out": 5,
        "cost": 0.0,
    }
    messages = await _all_messages(factory)
    assert messages[-1].status == "done"
    assert "继续后的新 run" in messages[-1].content


def test_budget_exhausted_pauses_queue_and_continue_creates_new_run_budget(
    tmp_path, monkeypatch
):
    _run(tmp_path, lambda f: _queue_budget_scenario(f, tmp_path, monkeypatch))


# ── 5) 恢复：等待审批恢复从持久 usage 恢复已用预算 ─────────────────────────


async def _resume_restores_budget_scenario(factory, tmp_path, monkeypatch):
    await _seed_novel(factory, tmp_path)
    await _submit(factory, "等待后恢复预算", command_id="resume-budget-1")
    client = _TextClient([_final("不应该被调用")])
    _patch_client(monkeypatch, client)
    limits = RuntimeLimits(run_token_budget=100)
    w = _worker(factory, AgentLoopExecutor(), limits=limits)
    claimed = await w.claim_due()
    assert len(claimed) == 1
    run_id = claimed[0].run_id
    async with factory() as db:
        waiting = await mark_run_waiting_approval(
            db, run_id=run_id, worker_id="w1", now=_t(2)
        )
        assert waiting is not None and waiting.status == "waiting_approval"
        await db.commit()
    # 上一次执行已持久化的用量（>= 新预算）：恢复后应直接触顶、不再调用模型
    async with factory() as db:
        await repo.append_event(
            db,
            claimed[0].session_id,
            event_type="run.usage",
            payload_json={
                "run_id": run_id,
                "tokens_in": 80,
                "tokens_out": 20,
                "cost": None,
            },
            run_id=run_id,
            user_id="u1",
        )
        await db.commit()
    record = await w.resume_waiting(run_id)
    assert record is not None
    assert record.status == "budget_exhausted"
    assert client.calls == []
    events = await _all_events(factory)
    assert _usage_totals(events, run_id) == {
        "tokens_in": 80,
        "tokens_out": 20,
        "cost": 0.0,
    }
    assert len(_event_payloads(events, "run.budget_exhausted")) == 1
    async with factory() as db:
        run = await db.get(AgentRun, run_id)
        assert run is not None and run.status == "budget_exhausted"


def test_resume_waiting_run_restores_persisted_budget(tmp_path, monkeypatch):
    _run(
        tmp_path,
        lambda f: _resume_restores_budget_scenario(f, tmp_path, monkeypatch),
    )


# ── 6) 优先级 / 唯一终态：取消、checkpoint 失败、fence 失效 ───────────────


def test_outcome_priority_cancel_checkpoint_failure_before_budget():
    """取消/失败/checkpoint 失败优先于已记录的预算触顶（不产生第二个终态）。"""

    class _Ctx:
        cancel_event = asyncio.Event()

        class worker:
            limits = RuntimeLimits()

    ctx = _Ctx()
    ex = exec_mod._RunLoopExecution(AgentLoopExecutor(), ctx)
    # 构造一个显式「已触顶」状态对象（预算已在前面的 hook 判定）
    from assistant.agent_budget_service import BudgetStatus

    budget_status = BudgetStatus(
        tokens_in=100,
        tokens_out=0,
        cost=None,
        limit_tokens=1,
        limit_cost=None,
        trigger="tokens",
    )
    ex._budget_stop = budget_status
    assert ex._outcome()[0] == "budget_exhausted"

    ex._cancelled = True
    assert ex._outcome()[0] == "cancelled"
    ex._cancelled = False
    ctx.cancel_event.set()
    assert ex._outcome()[0] == "cancelled"
    ctx.cancel_event.clear()

    ex._checkpoint_phase = "next_step"
    ex._failure = RuntimeError("checkpoint boom")
    assert ex._outcome()[:2] == ("failed", "checkpoint_failed")
    ex._checkpoint_phase = None
    ex._failure = None

    ex._error_message = "upstream boom"
    assert ex._outcome()[:2] == ("failed", "upstream_error")
    ex._error_message = ""
    ex._failure = RuntimeError("executor boom")
    assert ex._outcome()[:2] == ("failed", "executor_error")


class _FenceOnSecondStepExecutor(AgentLoopExecutor):
    """在第二步 next_step 的 checkpoint 里取用户级 fence（先于预算检查）。"""

    async def checkpoint(self, context, phase, info):
        if phase == "next_step" and info.get("step") == 2:
            async with context.worker.session_factory() as db:
                await fence.acquire_fence(
                    db,
                    scope_type="user",
                    scope_id="u1",
                    kind=fence.FENCE_KIND_BACKUP_RESTORE,
                    owner="test",
                    cancel_active_runs=False,
                    now=_t(5),
                )
                await db.commit()
        await super().checkpoint(context, phase, info)


async def _fence_beats_budget_scenario(factory, tmp_path, monkeypatch):
    await _seed_novel(factory, tmp_path)
    await _submit(factory, "fence 优先", command_id="fence-budget-1")
    called: list = []
    _install_fake_tool(
        monkeypatch, called=called, internal_tokens=(15, 0)
    )
    client = _TextClient(
        [_tool_action("read_progress", {}), _final("不该有第二次模型调用")],
        tokens_in=20,
        tokens_out=10,
    )
    _patch_client(monkeypatch, client)
    # 38 tokens >= 32：本应在下一步 next_step 停止，但 checkpoint 的 fence 校验
    # 先失败 → 维护取消终态，不产生 budget_exhausted 第二个终态。
    limits = RuntimeLimits(run_token_budget=32)
    w = _worker(
        factory, _FenceOnSecondStepExecutor(), limits=limits
    )
    records = await w.run_until_idle()
    assert [r.status for r in records] == ["cancelled"]
    assert records[0].status_reason == "maintenance_fence"
    assert len(client.calls) == 1
    events = await _all_events(factory)
    assert sum(1 for e in events if e.type == "run.terminal") == 1
    assert _event_payloads(events, "run.budget_exhausted") == []
    # fence 校验失败前的预工具 checkpoint 已持久化第一步模型用量（20/10）；
    # 工具内部用量尚未到下一个 checkpoint，维护取消后写入口已失效（不伪报）。
    assert _usage_totals(events)["tokens_in"] == 20


def test_fence_invalidity_beats_budget_and_writes_only_one_terminal(
    tmp_path, monkeypatch
):
    _run(
        tmp_path,
        lambda f: _fence_beats_budget_scenario(f, tmp_path, monkeypatch),
    )


class _FailCheckpointAfterToolExecutor(AgentLoopExecutor):
    async def checkpoint(self, context, phase, info):
        if phase == "next_step" and info.get("step") == 2:
            raise RuntimeError("injected checkpoint failure at next_step")
        await super().checkpoint(context, phase, info)


async def _checkpoint_failure_beats_budget_scenario(factory, tmp_path, monkeypatch):
    await _seed_novel(factory, tmp_path)
    await _submit(factory, "checkpoint 失败", command_id="cp-budget-1")
    called: list = []
    _install_fake_tool(
        monkeypatch, called=called, internal_tokens=(15, 0)
    )
    client = _TextClient(
        [_tool_action("read_progress", {}), _final("不该有第二次模型调用")],
        tokens_in=20,
        tokens_out=10,
    )
    _patch_client(monkeypatch, client)
    limits = RuntimeLimits(run_token_budget=32)
    w = _worker(factory, _FailCheckpointAfterToolExecutor(), limits=limits)
    records = await w.run_until_idle()
    assert [r.status for r in records] == ["failed"]
    assert records[0].status_reason == "checkpoint_failed"
    assert len(client.calls) == 1
    events = await _all_events(factory)
    assert sum(1 for e in events if e.type == "run.terminal") == 1
    assert _event_payloads(events, "run.budget_exhausted") == []


def test_checkpoint_failure_beats_budget_and_writes_only_one_terminal(
    tmp_path, monkeypatch
):
    _run(
        tmp_path,
        lambda f: _checkpoint_failure_beats_budget_scenario(
            f, tmp_path, monkeypatch
        ),
    )


class _CancelBeforeBudgetCheckExecutor(AgentLoopExecutor):
    """在预算会触顶的那一步 next_step checkpoint 里先发起用户取消。"""

    async def checkpoint(self, context, phase, info):
        if phase == "next_step" and info.get("step") == 2:
            async with context.worker.session_factory() as db:
                await request_run_cancel(
                    db, run_id=context.run_id, user_id="u1", now=_t(5)
                )
                await db.commit()
        await super().checkpoint(context, phase, info)


async def _cancel_beats_budget_scenario(factory, tmp_path, monkeypatch):
    await _seed_novel(factory, tmp_path)
    await _submit(factory, "取消优先", command_id="cancel-budget-1")
    called: list = []
    _install_fake_tool(
        monkeypatch, called=called, internal_tokens=(15, 0)
    )
    client = _TextClient(
        [_tool_action("read_progress", {}), _final("不该有第二次模型调用")],
        tokens_in=20,
        tokens_out=10,
    )
    _patch_client(monkeypatch, client)
    # 25+15=40 tokens >= 32：预算已到量，但同一 checkpoint 先有用户取消请求。
    limits = RuntimeLimits(run_token_budget=32)
    w = _worker(factory, _CancelBeforeBudgetCheckExecutor(), limits=limits)
    records = await w.run_until_idle()
    assert [r.status for r in records] == ["cancelled"]
    assert records[0].status_reason == "user_stop"
    assert len(client.calls) == 1
    events = await _all_events(factory)
    assert sum(1 for e in events if e.type == "run.terminal") == 1
    terminal = _event_payloads(events, "run.terminal")[0]
    assert terminal["status"] == "cancelled"
    assert terminal["status_reason"] == "user_stop"
    assert _event_payloads(events, "run.budget_exhausted") == []
    async with factory() as db:
        run = (await db.scalars(select(AgentRun))).one()
        assert run.status == "cancelled" and run.status_reason == "user_stop"


def test_cancel_beats_budget_and_writes_only_one_terminal(tmp_path, monkeypatch):
    _run(
        tmp_path,
        lambda f: _cancel_beats_budget_scenario(f, tmp_path, monkeypatch),
    )
