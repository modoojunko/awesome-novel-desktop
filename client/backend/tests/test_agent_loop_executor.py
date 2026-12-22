"""c-agent-runtime-sqlite 2.2/2.2a：AgentLoop 真实模型 executor 集成测试。

假 AI client（native/text 双 harness）+ 临时 SQLite，全程通过 AgentWorker 驱动：
新 user message → assistant 回复/只读工具步、events/messages/attempt 持久化、
取消/上游失败 prefixes、checkpoint 失败 fail-closed、事务前缀 flush、lease/fence
失效拒绝、写工具不绕过 gate；旧 v1 session_store JSONL 已退役，新 runtime
只读写 agent_* SQLite 事实源。
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from datetime import datetime, timedelta

import pytest
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import ai_client as ai_client_mod
import models  # noqa: F401 —— 注册 Base.metadata 全部表
from assistant import agent_approval_service as approval_service
from assistant import agent_artifact_service as artifact_service
from assistant import agent_command_service as cmd
from assistant import agent_fence_service as fence
from assistant import agent_loop_executor as exec_mod
from assistant import agent_repository as repo
from assistant import agent_scope_service as scope_service
from assistant import loop as loop_mod
from assistant.agent_loop_executor import AgentLoopExecutor
from assistant.agent_worker import (
    AgentWorker,
    RunContext,
    mark_run_waiting_approval,
    request_run_cancel,
)
from assistant.tools import PreviewRejected, Tool, ToolResult
from auth_local import service as auth_service
from db import Base
from models.agent_runtime import (
    AgentArtifact,
    AgentAttempt,
    AgentEvent,
    AgentInbox,
    AgentMessage,
    AgentQuestion,
    AgentRun,
)
from models.project import Novel
from models.project_setting import ProjectSetting
from models.volume import Volume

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


def _run(tmp_path, scenario, name="agent_loop_executor.db"):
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
                slug="executor-book",
                root_path=str(tmp_path / "novel"),
            )
        )
        await db.commit()


async def _submit(
    factory,
    text: str,
    *,
    command_id: str = "cmd-1",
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
    """脚本化文本协议客户端：每个元素是一条完整 chat_stream 输出。"""

    def __init__(self, steps: list[str], *, thinking: str = "想一下"):
        self.steps = list(steps)
        self.thinking = thinking
        self.calls: list[dict] = []

    async def chat_stream(self, **kwargs):
        from ai_client import StreamEvent

        self.calls.append(dict(kwargs))
        text = self.steps.pop(0) if self.steps else _final("好了。")
        if self.thinking:
            yield StreamEvent(thinking=self.thinking)
        yield StreamEvent(text=text, is_done=True, tokens=10, tokens_in=20)

    async def chat(self, **kwargs):
        self.calls.append({"compact": kwargs})
        return "压缩摘要"


class _NativeClient:
    """脚本化 native 客户端：每轮 = (正文, [tool_calls])。"""

    def __init__(self, turns: list[tuple[str, list[dict]]]):
        self.turns = list(turns)
        self.calls: list[dict] = []

    def supports_native_tools(self) -> bool:
        return True

    async def chat_stream(self, **kwargs):
        from ai_client import StreamEvent

        text, calls = self.turns.pop(0) if self.turns else ("先到这里。", [])
        self.calls.append(dict(kwargs))
        yield StreamEvent(thinking="嗯")
        if calls:
            yield StreamEvent(tool_calls=calls)
        yield StreamEvent(text=text, is_done=True, tokens=10, tokens_in=20)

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


def _install_fake_tool(
    monkeypatch,
    *,
    kind: str = "read",
    called=None,
    name: str = "read_progress",
    card: dict | None = None,
):
    async def fake_run_tool(ctx, name, args):
        if called is not None:
            called.append(
                {
                    "name": name,
                    "args": args,
                    "page_prose": getattr(ctx, "page_prose", ""),
                }
            )
        return ToolResult(ok=True, summary="读到的结果", card=card)

    tool = Tool(
        name=name,
        kind=kind,
        description=f"假工具 {name}",
        fn=fake_run_tool,
    )
    monkeypatch.setattr(
        loop_mod, "get_tool", lambda n: tool if n == name else None
    )
    monkeypatch.setattr(loop_mod, "run_tool", fake_run_tool)
    # 审批 preview/schema 校验也走 executor 的 get_tool；假工具必须同时被两边
    # 看见（否则真注册表的 schema 会拒绝假工具用的占位参数）。
    monkeypatch.setattr(
        exec_mod, "get_tool", lambda n: tool if n == name else None
    )
    return fake_run_tool


def _set_permission(
    monkeypatch,
    *,
    tier: str = "max",
    features: set[str] | frozenset[str] = frozenset(),
    is_member: bool = True,
) -> None:
    """测试权限判定层：run 创建时会快照这里的 tier/features。"""
    feats = sorted(str(item) for item in features)

    def _perm() -> dict:
        return {
            "allowed": True,
            "tier": tier,
            "is_member": is_member,
            "expired": False,
            "entitlement": {
                "features": feats,
                "limits": {"max_projects": None if is_member else 1},
            },
        }

    monkeypatch.setattr(auth_service, "check_permission", _perm)


def _worker(factory, executor, *, heartbeat_interval: float = 5, lease_ttl: float = 30):
    return AgentWorker(
        session_factory=factory,
        executor=executor,
        worker_id="w1",
        lease_ttl=lease_ttl,
        heartbeat_interval=heartbeat_interval,
    )


async def _policy_gate_events(
    worker,
    claimed,
    *,
    tool: str,
    args: dict | None = None,
    thread: str | None = None,
    snapshot: dict | None = None,
):
    """直接驱动 executor 真实 _gate_fn（不经过模型/loop 的域预检查）。"""
    overrides: dict = {}
    if thread is not None:
        overrides["thread_key"] = thread
    if snapshot is not None:
        overrides["policy_snapshot"] = snapshot
    context = RunContext(worker=worker, claimed=replace(claimed, **overrides))
    execution = exec_mod._RunLoopExecution(AgentLoopExecutor(), context)
    return [event async for event in execution._gate_fn(tool, args or {})]


async def _prepare_approval_schema_rejects_scenario(factory, tmp_path, monkeypatch):
    await _seed_novel(factory, tmp_path)
    _set_permission(
        monkeypatch, tier="pro", features={"assistant-execute", "ai-plan"}
    )
    await _submit(
        factory,
        "改一下卷名",
        command_id="prepare-schema-1",
        thread="vol",
    )
    w = _worker(factory, AgentLoopExecutor())
    claimed = await w.claim_due()
    assert len(claimed) == 1
    context = RunContext(worker=w, claimed=claimed[0])
    execution = exec_mod._RunLoopExecution(AgentLoopExecutor(), context)
    with pytest.raises(PreviewRejected) as excinfo:
        await execution._prepare_approval_inputs(
            "write_volume_fields", {"ref": "vol-1"}
        )
    message = str(excinfo.value)
    assert "不符合声明" in message
    assert "fields" in message


def test_prepare_approval_inputs_validates_schema_before_preview(
    tmp_path, monkeypatch
):
    """2.3：即使绕过 loop 的参数预校验，preview/gate 也在建卡前拒绝 schema 非法参数。"""
    _run(
        tmp_path,
        lambda factory: _prepare_approval_schema_rejects_scenario(
            factory, tmp_path, monkeypatch
        ),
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


async def _wait_for_event_type(factory, event_type: str, *, timeout: float = 5.0):
    """等到指定 durable 事件出现再读取——approval 行先于 gate 事件提交（enter_approval_wait
    先落库，loop 随后才 yield gate），中途断言事件集合会竞态。"""
    deadline = asyncio.get_running_loop().time() + timeout
    while True:
        events = await _all_events(factory)
        if any(e.type == event_type for e in events):
            return events
        if asyncio.get_running_loop().time() >= deadline:
            raise AssertionError(f"没有等到 durable 事件 {event_type}")
        await asyncio.sleep(0.01)


async def _wait_for_pending_approval(factory, run_id: str, *, timeout: float = 5.0) -> str:
    deadline = asyncio.get_running_loop().time() + timeout
    while True:
        async with factory() as db:
            rows = await approval_service.list_approvals_for_run(
                db, run_id, status="pending"
            )
            if rows:
                return rows[-1].id
        if asyncio.get_running_loop().time() >= deadline:
            raise AssertionError(f"run {run_id} 没有等到 pending approval")
        await asyncio.sleep(0.01)


async def _all_attempts(factory) -> list[AgentAttempt]:
    async with factory() as db:
        return list(
            (
                await db.scalars(
                    select(AgentAttempt).order_by(AgentAttempt.started_at, AgentAttempt.id)
                )
            ).all()
        )


# ── 1) 纯最终回复（text harness）＋ 事件/消息/attempt ＋ 只落新 SQLite 事实源 ──


async def _final_reply_scenario(factory, tmp_path, monkeypatch):
    await _seed_novel(factory, tmp_path)
    await _submit(factory, "你好，帮我看看", command_id="final-1")
    client = _TextClient([_final("你好，我在。")])
    _patch_client(monkeypatch, client)

    w = _worker(factory, AgentLoopExecutor())
    records = await w.run_until_idle()
    assert [r.status for r in records] == ["completed"]

    messages = await _all_messages(factory)
    assert [(m.role, m.kind) for m in messages] == [
        ("user", "text"),
        ("assistant", "text"),
    ]
    assert messages[1].content == "你好，我在。"
    assert messages[1].status == "done"
    assert messages[1].run_id is not None

    attempts = await _all_attempts(factory)
    assert len(attempts) == 1
    assert attempts[0].status == "done"
    assert attempts[0].content == "你好，我在。"
    assert attempts[0].message_id == messages[1].id
    assert attempts[0].tokens_in == 20 and attempts[0].tokens_out == 10

    types = [e.type for e in await _all_events(factory)]
    for expected in (
        "run.started",
        "run.step",
        "assistant.attempt_started",
        "assistant.text",
        "assistant.attempt_settled",
        "assistant.message",
        "run.usage",
        "run.terminal",
    ):
        assert expected in types, expected
    # 2.4：thinking/text_delta 是进程内暂态帧，不再落 durable agent_events
    # （不占 session_seq，也不进 events(after)/snapshot 历史）。
    assert "assistant.thinking" not in types
    assert "assistant.text_delta" not in types
    # durable message 事件要带完整 payload（process/思考等），客户端不用等重载快照
    # 才能把思考/工具过程卡渲染进当前对话。
    assistant_message_event = next(
        e for e in await _all_events(factory) if e.type == "assistant.message"
    )
    event_payload = json.loads(assistant_message_event.payload_json)
    assert isinstance(event_payload.get("payload"), dict)
    assert "steps" in event_payload["payload"]


def test_final_reply_persists_message_attempt_events_without_session_store(
    tmp_path, monkeypatch
):
    _run(
        tmp_path,
        lambda factory: _final_reply_scenario(factory, tmp_path, monkeypatch),
    )


async def _process_text_order_scenario(factory, tmp_path, monkeypatch):
    await _seed_novel(factory, tmp_path)
    await _submit(
        factory,
        "先读进度",
        command_id="process-text-order-1",
        snapshot={"page": "write"},
    )
    called: list[dict] = []
    _install_fake_tool(monkeypatch, called=called)
    step = (
        "我先读一下这页的进度。\n===ACT===\n"
        + _tool_action("read_progress", {"chapter": "vol-1-ch-1"})
    )
    client = _TextClient([step, _final("读完了。")], thinking="想一下")
    _patch_client(monkeypatch, client)

    records = await _worker(factory, AgentLoopExecutor()).run_until_idle()
    assert [record.status for record in records] == ["completed"]
    messages = await _all_messages(factory)
    final = next(
        m for m in messages if m.role == "assistant" and m.kind == "text"
    )
    payload = json.loads(final.payload_json)
    process = payload["process"]
    # 中间轮次旁白是真实 process 节点，排在对应工具之前；最终回答仍在 content，
    # 收口剥掉 trailing text 节点，避免最终回答在过程卡里重复一遍。
    assert [item["kind"] for item in process] == [
        "thinking",
        "text",
        "tool",
        "thinking",
    ]
    assert process[1]["text"] == "我先读一下这页的进度。"
    assert (
        process[0]["orderKey"]
        < process[1]["orderKey"]
        < process[2]["orderKey"]
        < process[3]["orderKey"]
    )
    assert final.content == "我先读一下这页的进度。\n读完了。"


def test_process_timeline_keeps_narration_between_thinking_and_tool(
    tmp_path, monkeypatch
):
    _run(
        tmp_path,
        lambda factory: _process_text_order_scenario(
            factory, tmp_path, monkeypatch
        ),
        name="agent_process_text_order.db",
    )


# ── 2) 只读工具步（text harness）＋ prose_text 边界 ─────────────────────


async def _tool_step_text_scenario(factory, tmp_path, monkeypatch):
    await _seed_novel(factory, tmp_path)
    secret = "SECRET-PROSE-DO-NOT-PERSIST"
    await _submit(
        factory,
        "看看进度",
        command_id="tool-text-1",
        snapshot={"page": "write", "prose_text": secret},
    )
    called: list[dict] = []
    _install_fake_tool(monkeypatch, called=called)
    client = _TextClient(
        [_tool_action("read_progress", {"chapter": "vol-1-ch-1"}), _final("读完了。")]
    )
    _patch_client(monkeypatch, client)

    w = _worker(factory, AgentLoopExecutor())
    records = await w.run_until_idle()
    assert [r.status for r in records] == ["completed"]
    assert len(called) == 1
    assert called[0]["page_prose"] == secret

    messages = await _all_messages(factory)
    assert [(m.role, m.kind) for m in messages] == [
        ("user", "text"),
        ("assistant", "tool_call"),
        ("tool", "tool_result"),
        ("assistant", "text"),
    ]
    tool_call = messages[1]
    payload = json.loads(tool_call.payload_json)
    assert payload["tool_calls"][0]["function"]["name"] == "read_progress"
    assert json.loads(payload["tool_calls"][0]["function"]["arguments"]) == {
        "chapter": "vol-1-ch-1"
    }
    tool_row = messages[2]
    assert tool_row.content == "读到的结果"
    assert tool_row.tool_call_id == payload["tool_calls"][0]["id"]
    assert messages[3].content == "读完了。"

    attempts = await _all_attempts(factory)
    assert [a.status for a in attempts] == ["done", "done"]
    by_message = {attempt.message_id: attempt for attempt in attempts}
    assert by_message[tool_call.id].content == ""
    assert by_message[messages[3].id].content == "读完了。"

    events = await _all_events(factory)
    types = [e.type for e in events]
    for expected in (
        "tool.call",
        "tool.step_started",
        "tool.step_finished",
    ):
        assert expected in types, expected

    final_payload = json.loads(messages[3].payload_json)
    process_items = final_payload["process"]
    assert any(item["kind"] == "thinking" for item in process_items)
    assert all(
        item["nodeId"].startswith(f"{messages[3].run_id}:process:")
        and item["orderKey"]
        for item in process_items
    )
    assert len({item["nodeId"] for item in process_items}) == len(process_items)
    process_tool = next(item for item in process_items if item["kind"] == "tool")
    for event_type in ("tool.step_started", "tool.step_finished"):
        event = next(e for e in events if e.type == event_type)
        event_payload = json.loads(event.payload_json)
        assert event_payload["nodeId"] == process_tool["nodeId"]
        assert event_payload["orderKey"] == process_tool["orderKey"]

    # prose_text 只在内存 ToolContext；不进入 prompt、消息、事件或 inbox 残留。
    assert secret not in json.dumps(client.calls, ensure_ascii=False)
    for row in messages:
        assert secret not in (row.content or "")
        assert secret not in (row.payload_json or "")
    for ev in events:
        assert secret not in (ev.payload_json or "")
    async with factory() as db:
        inbox = await db.scalar(select(AgentInbox))
        assert inbox is not None and inbox.payload_json == "{}"


def test_read_only_tool_step_text_persists_and_prose_never_leaks(
    tmp_path, monkeypatch
):
    _run(
        tmp_path,
        lambda factory: _tool_step_text_scenario(factory, tmp_path, monkeypatch),
    )


# ── 2b) tool 产物落 agent_artifacts（1.4）：事件带服务端字段 ─────────────


async def _tool_artifact_persists_scenario(factory, tmp_path, monkeypatch):
    await _seed_novel(factory, tmp_path)
    async with factory() as db:
        db.add(
            ProjectSetting(
                root_path=str(tmp_path / "novel"),
                key="world",
                content=json.dumps(
                    {
                        "no_power": False,
                        "stage": "旧舞台",
                        "power": "",
                        "cost": "",
                        "history": [],
                        "factions": [],
                        "constraints": [],
                        "extra": [],
                    },
                    ensure_ascii=False,
                ),
                version=2,
            )
        )
        await db.commit()
    await _submit(factory, "起草世界舞台", command_id="artifact-1")
    card = {
        "kind": "text",
        "payload": {
            "topic": "世界舞台",
            "draft": "新舞台内容",
            "origin": "divergent",
            "value": None,
            "shape": "text",
        },
    }
    _install_fake_tool(monkeypatch, card=card)
    client = _TextClient(
        [_tool_action("read_progress", {"chapter": "vol-1-ch-1"}), _final("起草好了。")]
    )
    _patch_client(monkeypatch, client)
    w = _worker(factory, AgentLoopExecutor())
    records = await w.run_until_idle()
    assert [r.status for r in records] == ["completed"]

    async with factory() as db:
        rows = list((await db.scalars(select(AgentArtifact))).all())
        assert len(rows) == 1
        artifact = rows[0]
        assert artifact.run_id == records[0].run_id
        messages = list((await db.scalars(select(AgentMessage))).all())
        call_message = next(
            m for m in messages if m.role == "assistant" and m.kind == "tool_call"
        )
        assert artifact.message_id == call_message.id
        assert artifact.kind == "text"
        assert artifact.status == "draft"
        assert artifact.target_key == "world.stage"
        assert artifact.target_version == "2"
        assert artifact.adopted_at is None
        assert json.loads(artifact.payload_json)["draft"] == "新舞台内容"
        event = await db.scalar(
            select(AgentEvent).where(AgentEvent.type == "tool.artifact")
        )
        assert event is not None
        payload = json.loads(event.payload_json)
        assert payload["artifact_id"] == artifact.id
        assert artifact.id == artifact_service.tool_artifact_id(
            records[0].run_id, payload["cardId"]
        )
        assert payload["status"] == "draft"
        assert payload["adoptable"] is True
        assert payload["message_id"] == artifact.message_id
        assert payload["target_key"] == "world.stage"
        assert payload["target_version"] == "2"


def test_tool_artifact_event_persists_draft_artifact(tmp_path, monkeypatch):
    _run(
        tmp_path,
        lambda factory: _tool_artifact_persists_scenario(
            factory, tmp_path, monkeypatch
        ),
    )


# ── 3) native harness 工具步 + 跨 run 历史转写（新 agent_messages 来源）─────


async def _native_and_history_scenario(factory, tmp_path, monkeypatch):
    await _seed_novel(factory, tmp_path)
    await _submit(factory, "第一轮问题", command_id="native-1")
    await _submit(factory, "第二轮问题", command_id="native-2", now=_t(2))
    called: list[dict] = []
    _install_fake_tool(monkeypatch, called=called)
    client = _NativeClient(
        [
            ("我先看看进度。", [_tc("call_1", "read_progress", {})]),
            ("看完啦。", []),
            ("第二轮答复。", []),
        ]
    )
    _patch_client(monkeypatch, client)

    w = _worker(factory, AgentLoopExecutor())
    records = await w.run_until_idle()
    assert [r.status for r in records] == ["completed", "completed"]
    assert len(called) == 1
    assert len(client.calls) == 3

    # 第一轮不得看到更晚入队的第二轮 user message。
    first_run_texts = [
        str(m.get("content") or "") for m in client.calls[0]["messages"]
    ]
    assert any("第一轮问题" in t for t in first_run_texts)
    assert not any("第二轮问题" in t for t in first_run_texts)

    # 第二轮从 agent_messages + canonical projector 重建：跨轮按既有 user/
    # assistant 文本口径，不默认回传上一轮 tool_calls / tool 结果；上一轮
    # assistant 文本保留。当前 run 的工具配对见第一轮第二步请求。
    second_messages = client.calls[2]["messages"]
    assert not any(m.get("role") == "tool" for m in second_messages)
    assert not any(
        m.get("role") == "assistant" and m.get("tool_calls")
        for m in second_messages
    )
    second_texts = [str(m.get("content") or "") for m in second_messages]
    assert any("我先看看进度。" in t for t in second_texts)
    assert any("看完啦。" in t for t in second_texts)
    assert any(
        m.get("role") == "user" and "第二轮问题" in str(m.get("content") or "")
        for m in second_messages
    )
    # 第一轮第二步（当前 run）内仍保留配对的 tool_calls + tool 结果。
    first_second_step = client.calls[1]["messages"]
    assert any(m.get("role") == "tool" and m.get("content") == "读到的结果" for m in first_second_step)
    assert any(
        m.get("role") == "assistant" and m.get("tool_calls")
        for m in first_second_step
    )
    assert client.calls[1].get("tools")

    messages = await _all_messages(factory)
    kinds = [(m.role, m.kind) for m in messages]
    # 物理 seq 按提交/落库顺序（第二条 user 在第一条 run 产出前已入库）；
    # 转写重建按上一轮的 run 归属重排，见上面 client.calls[2] 的断言。
    assert kinds == [
        ("user", "text"),
        ("user", "text"),
        ("assistant", "tool_call"),
        ("tool", "tool_result"),
        ("assistant", "text"),
        ("assistant", "text"),
    ]
    tool_call_payload = json.loads(messages[2].payload_json)
    assert tool_call_payload["tool_calls"][0]["id"] == "call_1"
    assert messages[3].tool_call_id == "call_1"
    assert messages[5].content == "第二轮答复。"


def test_native_tool_step_and_transcripts_rebuilt_from_agent_messages(
    tmp_path, monkeypatch
):
    _run(
        tmp_path,
        lambda factory: _native_and_history_scenario(factory, tmp_path, monkeypatch),
    )


# ── 4) checkpoint 失败 fail-closed ──────────────────────────────────────


class _FailCheckpointExecutor(AgentLoopExecutor):
    def __init__(self, fail_phase: str) -> None:
        super().__init__()
        self.fail_phase = fail_phase
        self.phases: list[str] = []

    async def checkpoint(self, context, phase, info):
        self.phases.append(phase)
        if phase == self.fail_phase:
            raise RuntimeError(f"injected checkpoint failure at {phase}")
        await super().checkpoint(context, phase, info)


async def _checkpoint_before_model_scenario(factory, tmp_path, monkeypatch):
    await _seed_novel(factory, tmp_path)
    await _submit(factory, "别调用模型", command_id="cp-model-1")
    client = _TextClient([_final("不应该出现")])
    _patch_client(monkeypatch, client)
    executor = _FailCheckpointExecutor("pre_model")
    w = _worker(factory, executor)
    records = await w.run_until_idle()
    assert [r.status for r in records] == ["failed"]
    assert records[0].status_reason == "checkpoint_failed"
    assert client.calls == []
    assert executor.phases[:2] == ["next_step", "pre_model"]
    assert await _all_attempts(factory) == []
    messages = await _all_messages(factory)
    assert [(m.role, m.kind) for m in messages] == [("user", "text")]
    async with factory() as db:
        run = await db.scalar(select(AgentRun))
        assert run is not None and run.status == "failed"
        assert run.status_reason == "checkpoint_failed"


def test_checkpoint_failure_before_model_does_not_call_model(
    tmp_path, monkeypatch
):
    _run(
        tmp_path,
        lambda factory: _checkpoint_before_model_scenario(
            factory, tmp_path, monkeypatch
        ),
    )


async def _checkpoint_before_tool_scenario(factory, tmp_path, monkeypatch):
    await _seed_novel(factory, tmp_path)
    await _submit(factory, "先读进度", command_id="cp-tool-1")
    called: list[dict] = []
    _install_fake_tool(monkeypatch, called=called)
    client = _NativeClient(
        [
            ("我先看看进度。", [_tc("call_1", "read_progress", {})]),
            ("不应该走到这一步。", []),
        ]
    )
    _patch_client(monkeypatch, client)
    executor = _FailCheckpointExecutor("pre_tool")
    w = _worker(factory, executor)
    records = await w.run_until_idle()
    assert [r.status for r in records] == ["failed"]
    assert records[0].status_reason == "checkpoint_failed"
    assert len(client.calls) == 1
    assert called == []
    assert "pre_tool" in executor.phases

    attempts = await _all_attempts(factory)
    assert len(attempts) == 1
    assert attempts[0].status == "failed"
    assert attempts[0].content == "我先看看进度。"
    messages = await _all_messages(factory)
    assert [(m.role, m.kind) for m in messages] == [
        ("user", "text"),
        ("assistant", "text"),
    ]
    assert messages[1].status == "failed"
    assert messages[1].content == "我先看看进度。"
    assert json.loads(messages[1].payload_json)["incomplete"] is True
    events = await _all_events(factory)
    assert not any(e.type in ("tool.call", "tool.step_started") for e in events)


def test_checkpoint_failure_before_tool_does_not_execute_tool_and_keeps_prefix(
    tmp_path, monkeypatch
):
    _run(
        tmp_path,
        lambda factory: _checkpoint_before_tool_scenario(
            factory, tmp_path, monkeypatch
        ),
    )


# ── 5) 取消：有界前缀 flush 先持久化，再 cancelled 收口 ─────────────────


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


async def _cancel_scenario(factory, tmp_path, monkeypatch):
    await _seed_novel(factory, tmp_path)
    await _submit(factory, "慢慢说", command_id="cancel-1")
    chunk = "这是已经交付的前缀" * 30
    client = _ChunkThenWaitClient(chunk)
    _patch_client(monkeypatch, client)
    executor = AgentLoopExecutor(attempt_flush_chars=8, attempt_flush_interval=0.01)
    w = _worker(factory, executor, heartbeat_interval=0.05, lease_ttl=5)
    claimed = await w.claim_due()
    assert len(claimed) == 1
    task = asyncio.create_task(w.execute_claimed(claimed[0]))
    try:
        await asyncio.wait_for(client.started.wait(), timeout=3)
        attempt_while_running = await _wait_attempt_content(factory)
        assert attempt_while_running.status == "streaming"
        assert chunk[:20] in attempt_while_running.content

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
    assert client.calls == 1

    async with factory() as db:
        run = await db.get(AgentRun, claimed[0].run_id)
        assert run is not None and run.status == "cancelled"
        assert run.status_reason == "user_stop"
    attempts = await _all_attempts(factory)
    assert len(attempts) == 1
    assert attempts[0].status == "cancelled"
    assert chunk[:20] in attempts[0].content
    messages = await _all_messages(factory)
    assert [(m.role, m.kind) for m in messages] == [
        ("user", "text"),
        ("assistant", "text"),
    ]
    assert messages[1].status == "cancelled"
    assert messages[1].content == attempts[0].content
    payload = json.loads(messages[1].payload_json)
    assert payload["incomplete"] is True
    assert attempts[0].message_id == messages[1].id
    events = await _all_events(factory)
    assert all(
        e.type not in ("assistant.thinking", "assistant.text_delta")
        for e in events
    )
    assert sum(1 for e in events if e.type == "run.terminal") == 1


def test_cancel_flushes_delivered_attempt_prefix_before_settlement(
    tmp_path, monkeypatch
):
    _run(
        tmp_path,
        lambda factory: _cancel_scenario(factory, tmp_path, monkeypatch),
    )


# ── 6) 上游失败：flush 前缀并 failed 收口 ───────────────────────────────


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


async def _upstream_failure_scenario(factory, tmp_path, monkeypatch):
    await _seed_novel(factory, tmp_path)
    await _submit(factory, "说一半就断", command_id="upstream-1")
    chunk = "上游失败前的已交付文本" * 20
    client = _ChunkThenErrorClient(chunk)
    _patch_client(monkeypatch, client)
    w = _worker(factory, AgentLoopExecutor(attempt_flush_chars=8))
    records = await w.run_until_idle()
    assert [r.status for r in records] == ["failed"]
    assert records[0].status_reason == "upstream_error"
    assert records[0].error == "upstream boom"
    assert client.calls == 1

    attempts = await _all_attempts(factory)
    assert len(attempts) == 1
    assert attempts[0].status == "failed"
    assert chunk[:20] in attempts[0].content
    messages = await _all_messages(factory)
    assert [(m.role, m.kind) for m in messages] == [
        ("user", "text"),
        ("assistant", "text"),
    ]
    assert messages[1].status == "failed"
    assert chunk[:20] in messages[1].content
    assert json.loads(messages[1].payload_json)["incomplete"] is True
    assert attempts[0].message_id == messages[1].id
    events = await _all_events(factory)
    assert any(e.type == "assistant.error" for e in events)
    assert sum(1 for e in events if e.type == "run.terminal") == 1


def test_upstream_failure_flushes_prefix_and_fails(tmp_path, monkeypatch):
    _run(
        tmp_path,
        lambda factory: _upstream_failure_scenario(factory, tmp_path, monkeypatch),
    )


class _TimeoutBeforeContentClient:
    """模型首字前连接超时：没有正文/工具结果，仍须落 durable 失败消息。"""

    def __init__(self):
        self.calls = 0

    async def chat_stream(self, **kwargs):
        from ai_client import AITimeoutError

        self.calls += 1
        raise AITimeoutError("AI 服务连接超时或失败：上游连接超时")
        yield  # pragma: no cover - 使方法保持 async generator

    async def chat(self, **kwargs):
        return "压缩摘要"


async def _upstream_timeout_empty_scenario(factory, tmp_path, monkeypatch):
    await _seed_novel(factory, tmp_path)
    await _submit(factory, "先起草主要看什么", command_id="upstream-empty-1", thread="set:genre")
    client = _TimeoutBeforeContentClient()
    _patch_client(monkeypatch, client)
    records = await _worker(factory, AgentLoopExecutor()).run_until_idle()
    assert [r.status for r in records] == ["failed"]
    assert records[0].status_reason == "upstream_error"
    # 错误文案不吐空冒号，告诉作家是超时且可重试
    assert "模型接口没有及时响应" in str(records[0].error)
    assert "上游连接超时" in str(records[0].error)
    messages = await _all_messages(factory)
    assert [(m.role, m.kind) for m in messages] == [
        ("user", "text"),
        ("assistant", "text"),
    ]
    failed_message = messages[1]
    assert failed_message.status == "failed"
    assert failed_message.run_id == records[0].run_id
    payload = json.loads(failed_message.payload_json)
    assert payload["incomplete"] is True
    assert payload["status_reason"] == "upstream_error"
    assert "模型接口没有及时响应" in payload["error"]
    events = await _all_events(factory)
    assert any(
        e.type == "assistant.message" and "模型接口没有及时响应" in e.payload_json
        for e in events
    )


def test_upstream_timeout_before_content_persists_durable_failure_card(
    tmp_path, monkeypatch
):
    _run(
        tmp_path,
        lambda factory: _upstream_timeout_empty_scenario(
            factory, tmp_path, monkeypatch
        ),
    )


# ── 7) lease / fence 失效拒绝写入 ───────────────────────────────────────


class _LeaseThiefExecutor(AgentLoopExecutor):
    async def checkpoint(self, context, phase, info):
        if phase == "next_step":
            async with context.worker.session_factory() as db:
                run = await repo.get_run(db, context.run_id)
                assert run is not None
                run.lease_owner = "someone-else"
                await db.commit()
        await super().checkpoint(context, phase, info)


async def _lease_lost_scenario(factory, tmp_path, monkeypatch):
    await _seed_novel(factory, tmp_path)
    await _submit(factory, "lease 丢了", command_id="lease-1")
    client = _TextClient([_final("不应该被调用")])
    _patch_client(monkeypatch, client)
    w = _worker(factory, _LeaseThiefExecutor(), heartbeat_interval=5, lease_ttl=30)
    records = await w.run_until_idle()
    assert len(records) == 1
    assert records[0].lease_lost is True
    assert client.calls == []
    events = await _all_events(factory)
    assert not any(e.type == "run.terminal" for e in events)
    async with factory() as db:
        run = await db.scalar(select(AgentRun))
        assert run is not None and run.status == "running"


def test_lease_loss_rejects_commit_before_model(tmp_path, monkeypatch):
    _run(
        tmp_path,
        lambda factory: _lease_lost_scenario(factory, tmp_path, monkeypatch),
    )


class _FenceAfterStartExecutor(AgentLoopExecutor):
    async def checkpoint(self, context, phase, info):
        if phase == "next_step":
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


async def _fence_rejected_scenario(factory, tmp_path, monkeypatch):
    await _seed_novel(factory, tmp_path)
    await _submit(factory, "fence 期间", command_id="fence-1")
    client = _TextClient([_final("不应该被调用")])
    _patch_client(monkeypatch, client)
    w = _worker(factory, _FenceAfterStartExecutor())
    records = await w.run_until_idle()
    assert [r.status for r in records] == ["cancelled"]
    assert records[0].status_reason == "maintenance_fence"
    assert client.calls == []
    assert await _all_attempts(factory) == []
    messages = await _all_messages(factory)
    assert [(m.role, m.kind) for m in messages] == [("user", "text")]


def test_active_fence_rejects_commit_without_ghost_writes(tmp_path, monkeypatch):
    _run(
        tmp_path,
        lambda factory: _fence_rejected_scenario(factory, tmp_path, monkeypatch),
    )


# ── 8) 写工具进入真实审批停车，批准后只执行一次并继续 loop ──────────────────


async def _write_tool_gate_scenario(factory, tmp_path, monkeypatch):
    await _seed_novel(factory, tmp_path)
    _set_permission(monkeypatch, tier="pro", features={"assistant-execute"})
    await _submit(factory, "帮我写一章", command_id="gate-1")
    called: list[dict] = []
    _install_fake_tool(
        monkeypatch, kind="write", called=called, name="confirm_chapter"
    )
    client = _TextClient(
        [_tool_action("confirm_chapter", {"x": 1}), _final("批准后已完成。")]
    )
    _patch_client(monkeypatch, client)
    w = _worker(factory, AgentLoopExecutor(approval_poll_interval_seconds=0.02))
    claimed = await w.claim_due()
    assert len(claimed) == 1
    task = asyncio.create_task(w.execute_claimed(claimed[0]))
    try:
        approval_id = await _wait_for_pending_approval(
            factory, claimed[0].run_id
        )
        async with factory() as db:
            row = await approval_service.get_approval(
                db, approval_id, user_id="u1"
            )
            assert row is not None
            assert row.status == "pending" and row.origin == "runtime"
            assert row.run_id == claimed[0].run_id
            assert (
                row.user_id,
                row.novel_id,
                row.thread_key,
                row.session_id,
            ) == ("u1", "n1", "ch:prose", claimed[0].session_id)
            message = await db.get(AgentMessage, row.message_id)
            assert message is not None
            assert message.session_id == row.session_id
            assert message.role == "assistant" and message.kind == "tool_call"
            run = await repo.get_run(db, claimed[0].run_id)
            assert run is not None and run.status == "waiting_approval", (
                run.status,
                run.status_reason,
                run.error,
            )
            assert run.lease_owner == "w1" and run.lease_until is not None
            assert called == []
            events = await _wait_for_event_type(factory, "assistant.gate")
            types = [e.type for e in events]
            assert "approval.created" in types
            assert "run.waiting_approval" in types
            assert "assistant.gate" in types
            assert "run.terminal" not in types
            assert "tool.step_started" not in types
            assert "tool.step_finished" not in types
            created = next(
                json.loads(e.payload_json)
                for e in events
                if e.type == "approval.created"
            )
            assert created["approval_id"] == approval_id
            gate = next(
                json.loads(e.payload_json)["gate_event"]
                for e in events
                if e.type == "assistant.gate"
            )
            assert gate["approval_id"] == approval_id
            assert gate["approval_required"] is True
            assert gate["outcome"] == "approval_required"
        async with factory() as db:
            receipt = await cmd.dispatch_command(
                db,
                command_id="gate-approve-1",
                user_id="u1",
                command_type="approve",
                payload={"approval_id": approval_id},
            )
            await db.commit()
            assert receipt.result["status"] == "approved"
        record = await asyncio.wait_for(task, 5)
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    assert record.status == "completed"
    assert len(called) == 1 and called[0]["name"] == "confirm_chapter"
    assert len(client.calls) == 2
    async with factory() as db:
        row = await approval_service.get_approval(db, approval_id)
        assert row is not None and row.status == "approved"
        run = await repo.get_run(db, claimed[0].run_id)
        assert run is not None and run.status == "completed"
        events = await _all_events(factory)
        types = [e.type for e in events]
        assert types.count("approval.created") == 1
        assert types.count("approval.decided") == 1
        assert types.count("run.waiting_approval") == 1
        assert types.count("run.resumed") == 1
        assert types.count("tool.call") == 1
        assert types.count("tool.step_started") == 1
        assert types.count("tool.step_finished") == 1
        messages = await _all_messages(factory)
        kinds = [(m.role, m.kind) for m in messages]
        assert ("assistant", "tool_call") in kinds
        assert ("tool", "tool_result") in kinds
        assert row.message_id in {m.id for m in messages}
        event_count = len(events)
        replay = await cmd.dispatch_command(
            db,
            command_id="gate-approve-1",
            user_id="u1",
            command_type="approve",
            payload={"approval_id": approval_id},
        )
        await db.commit()
        assert replay.replayed is True
        assert replay.result["status"] == "approved"
        assert len(await _all_events(factory)) == event_count
        assert len(called) == 1


def test_write_tool_gate_waits_for_approval_then_executes_once(
    tmp_path, monkeypatch
):
    _run(
        tmp_path,
        lambda factory: _write_tool_gate_scenario(factory, tmp_path, monkeypatch),
    )


async def _hard_floor_write_gate_scenario(factory, tmp_path, monkeypatch):
    """2.5：无 effect adapter 的 archive_chapter 在 allow_book+MAX 下仍要人工确认。"""
    await _seed_novel(factory, tmp_path)
    _set_permission(
        monkeypatch, tier="max", features={"assistant-execute"}
    )
    async with factory() as db:
        await scope_service.set_book_grant(
            db,
            user_id="u1",
            novel_id="n1",
            tier="allow_book",
            now=_t(1),
        )
        await db.commit()
    await _submit(factory, "归档第一章", command_id="gate-hardfloor-1")
    called: list[dict] = []
    _install_fake_tool(
        monkeypatch, kind="write", called=called, name="archive_chapter"
    )
    client = _TextClient(
        [
            _tool_action("archive_chapter", {"chapter_ref": "vol-1-ch-1"}),
            _final("已处理。"),
        ]
    )
    _patch_client(monkeypatch, client)
    w = _worker(factory, AgentLoopExecutor(approval_poll_interval_seconds=0.02))
    claimed = await w.claim_due()
    assert len(claimed) == 1
    task = asyncio.create_task(w.execute_claimed(claimed[0]))
    try:
        approval_id = await _wait_for_pending_approval(
            factory, claimed[0].run_id
        )
        async with factory() as db:
            row = await approval_service.get_approval(
                db, approval_id, user_id="u1"
            )
            assert row is not None and row.status == "pending"
            assert row.human_only is True
            run = await repo.get_run(db, claimed[0].run_id)
            assert run is not None and run.status == "waiting_approval"
        assert called == []
        async with factory() as db:
            receipt = await cmd.dispatch_command(
                db,
                command_id="hardfloor-approve-1",
                user_id="u1",
                command_type="approve",
                payload={"approval_id": approval_id},
            )
            await db.commit()
            assert receipt.result["status"] == "approved"
        record = await asyncio.wait_for(task, 5)
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    assert record.status == "completed"
    assert len(called) == 1 and called[0]["name"] == "archive_chapter"


def test_hard_floor_write_still_waits_for_approval_under_allow_book_max(
    tmp_path, monkeypatch
):
    _run(
        tmp_path,
        lambda factory: _hard_floor_write_gate_scenario(
            factory, tmp_path, monkeypatch
        ),
    )


async def _hard_floor_direct_gate_scenario(factory, tmp_path, monkeypatch):
    await _seed_novel(factory, tmp_path)
    _set_permission(monkeypatch, tier="pro", features={"assistant-execute"})
    await _submit(factory, "硬地板 gate", command_id="gate-hardfloor-direct-1")
    w = _worker(factory, AgentLoopExecutor())
    claimed = await w.claim_due()
    assert len(claimed) == 1
    snapshot = {
        "tier": "max",
        "is_member": True,
        "features": ["assistant-execute"],
        "grants": {"tier": "allow_book"},
    }
    for tool_name in ("archive_chapter", "add_volume", "add_chapter"):
        events = await _policy_gate_events(
            w,
            claimed[0],
            tool=tool_name,
            thread="ch:prose",
            snapshot=snapshot,
        )
        assert len(events) == 1, tool_name
        assert events[0]["outcome"] == "approval_required", tool_name
        assert events[0]["human_only"] is True, tool_name
        assert events[0]["approval"] == "hard_floor", tool_name


def test_hard_floor_three_tools_never_auto_allowed_at_gate(tmp_path, monkeypatch):
    _run(
        tmp_path,
        lambda factory: _hard_floor_direct_gate_scenario(
            factory, tmp_path, monkeypatch
        ),
    )


async def _deny_approval_flow_scenario(factory, tmp_path, monkeypatch):
    await _seed_novel(factory, tmp_path)
    _set_permission(monkeypatch, tier="pro", features={"assistant-execute"})
    await _submit(factory, "帮我写一章", command_id="gate-deny-1")
    called: list[dict] = []
    _install_fake_tool(
        monkeypatch, kind="write", called=called, name="confirm_chapter"
    )
    client = _TextClient(
        [_tool_action("confirm_chapter", {"x": 1}), _final("那这一步就不写了。")]
    )
    _patch_client(monkeypatch, client)
    w = _worker(factory, AgentLoopExecutor(approval_poll_interval_seconds=0.02))
    claimed = await w.claim_due()
    assert len(claimed) == 1
    task = asyncio.create_task(w.execute_claimed(claimed[0]))
    try:
        approval_id = await _wait_for_pending_approval(
            factory, claimed[0].run_id
        )
        original_get_command = cmd.repo.get_command
        race_state = {"calls": 0, "raced": False}

        async def racing_get_command(db, command_id):
            row = await original_get_command(db, command_id)
            if command_id == "gate-deny-cmd-1":
                race_state["calls"] += 1
                # 第 2 次 get_command 在 claim_command 的 SAVEPOINT 内；此时
                # 另一连接提交（模拟 gate/waiter 落事件），触发 WAL 快照冲突。
                if race_state["calls"] == 2 and not race_state["raced"]:
                    race_state["raced"] = True
                    async with factory() as other:
                        await repo.append_event(
                            other,
                            claimed[0].session_id,
                            event_type="test.race_writer",
                            payload_json={"approval_id": approval_id},
                            user_id="u1",
                        )
                        await other.commit()
            return row

        monkeypatch.setattr(cmd.repo, "get_command", racing_get_command)
        dispatch_attempts: list[int] = []
        original_dispatch_once = cmd._dispatch_command_once

        async def counting_dispatch_once(*args, **kwargs):
            dispatch_attempts.append(1)
            return await original_dispatch_once(*args, **kwargs)

        monkeypatch.setattr(cmd, "_dispatch_command_once", counting_dispatch_once)
        async with factory() as db:
            receipt = await cmd.dispatch_command(
                db,
                command_id="gate-deny-cmd-1",
                user_id="u1",
                command_type="deny",
                payload={
                    "approval_id": approval_id,
                    "reason": "作者完整理由：不要改这一章",
                },
            )
            await db.commit()
            assert receipt.result["status"] == "denied"
        assert race_state["raced"] is True
        assert len(dispatch_attempts) >= 2
        record = await asyncio.wait_for(task, 5)
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    assert record.status == "completed"
    assert called == []
    assert len(client.calls) == 2
    second_messages = json.dumps(client.calls[1].get("messages"), ensure_ascii=False)
    assert "这一步没有执行" in second_messages
    assert "作者完整理由" not in second_messages
    async with factory() as db:
        row = await approval_service.get_approval(db, approval_id)
        assert row is not None and row.status == "denied"
        run = await repo.get_run(db, claimed[0].run_id)
        assert run is not None and run.status == "completed"
        events = await _all_events(factory)
        types = [e.type for e in events]
        assert types.count("approval.decided") == 1
        assert types.count("tool.call") == 0
        assert types.count("tool.step_started") == 0
        decided = next(
            json.loads(e.payload_json)
            for e in events
            if e.type == "approval.decided"
        )
        assert decided["action"] == "denied"
        assert decided["reason"] == "作者完整理由：不要改这一章"
        messages = await _all_messages(factory)
        assert any(
            m.role == "tool"
            and m.kind == "tool_result"
            and "这一步没有执行" in m.content
            for m in messages
        )


def test_deny_approval_does_not_execute_and_feeds_non_diagnostic_refusal(
    tmp_path, monkeypatch
):
    _run(
        tmp_path,
        lambda factory: _deny_approval_flow_scenario(
            factory, tmp_path, monkeypatch
        ),
    )


async def _expired_approval_flow_scenario(factory, tmp_path, monkeypatch):
    await _seed_novel(factory, tmp_path)
    _set_permission(monkeypatch, tier="pro", features={"assistant-execute"})
    await _submit(factory, "帮我写一章", command_id="gate-expire-1")
    called: list[dict] = []
    _install_fake_tool(
        monkeypatch, kind="write", called=called, name="confirm_chapter"
    )
    client = _TextClient(
        [_tool_action("confirm_chapter", {"x": 1}), _final("过期就不写了。")]
    )
    _patch_client(monkeypatch, client)
    w = _worker(
        factory,
        AgentLoopExecutor(
            approval_ttl_seconds=0.3,
            approval_poll_interval_seconds=0.02,
        ),
    )
    claimed = await w.claim_due()
    task = asyncio.create_task(w.execute_claimed(claimed[0]))
    try:
        approval_id = await _wait_for_pending_approval(
            factory, claimed[0].run_id
        )
        record = await asyncio.wait_for(task, 5)
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    assert record.status == "completed"
    assert called == []
    assert len(client.calls) == 2
    async with factory() as db:
        row = await approval_service.get_approval(db, approval_id)
        assert row is not None and row.status == "expired"
        events = await _all_events(factory)
        types = [e.type for e in events]
        assert types.count("approval.expired") == 1
        assert types.count("approval.decided") == 0
        assert types.count("tool.step_started") == 0
        expired = next(
            json.loads(e.payload_json)
            for e in events
            if e.type == "approval.expired"
        )
        assert expired["approval_id"] == approval_id
        assert expired["reason"] == "expired_at"
        assert "这一步没有执行" in json.dumps(
            client.calls[1].get("messages"), ensure_ascii=False
        )


def test_expired_approval_does_not_execute(tmp_path, monkeypatch):
    _run(
        tmp_path,
        lambda factory: _expired_approval_flow_scenario(
            factory, tmp_path, monkeypatch
        ),
    )


async def _cancelled_approval_flow_scenario(factory, tmp_path, monkeypatch):
    await _seed_novel(factory, tmp_path)
    _set_permission(monkeypatch, tier="pro", features={"assistant-execute"})
    await _submit(factory, "帮我写一章", command_id="gate-cancel-1")
    called: list[dict] = []
    _install_fake_tool(
        monkeypatch, kind="write", called=called, name="confirm_chapter"
    )
    client = _TextClient(
        [_tool_action("confirm_chapter", {"x": 1}), _final("已经取消了。")]
    )
    _patch_client(monkeypatch, client)
    w = _worker(factory, AgentLoopExecutor(approval_poll_interval_seconds=0.02))
    claimed = await w.claim_due()
    task = asyncio.create_task(w.execute_claimed(claimed[0]))
    try:
        approval_id = await _wait_for_pending_approval(
            factory, claimed[0].run_id
        )
        async with factory() as db:
            receipt = await cmd.dispatch_command(
                db,
                command_id="gate-cancel-cmd-1",
                user_id="u1",
                command_type="cancel_run",
                payload={"run_id": claimed[0].run_id},
            )
            await db.commit()
            assert receipt.result["status"] == "cancelled"
            assert approval_id in receipt.result["cancelled_approval_ids"]
        record = await asyncio.wait_for(task, 5)
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    assert record.status == "cancelled"
    assert called == []
    async with factory() as db:
        row = await approval_service.get_approval(db, approval_id)
        assert row is not None and row.status == "cancelled"
        run = await repo.get_run(db, claimed[0].run_id)
        assert run is not None and run.status == "cancelled"
        events = await _all_events(factory)
        types = [e.type for e in events]
        assert types.count("approval.cancelled") == 1
        assert types.count("approval.decided") == 0
        assert types.count("tool.step_started") == 0


def test_cancelled_run_approval_does_not_execute(tmp_path, monkeypatch):
    _run(
        tmp_path,
        lambda factory: _cancelled_approval_flow_scenario(
            factory, tmp_path, monkeypatch
        ),
    )


async def _waiting_heartbeat_scenario(factory, tmp_path, monkeypatch):
    await _seed_novel(factory, tmp_path)
    _set_permission(monkeypatch, tier="pro", features={"assistant-execute"})
    await _submit(factory, "帮我写一章", command_id="gate-lease-1")
    called: list[dict] = []
    _install_fake_tool(
        monkeypatch, kind="write", called=called, name="confirm_chapter"
    )
    client = _TextClient(
        [_tool_action("confirm_chapter", {"x": 1}), _final("批准后已完成。")]
    )
    _patch_client(monkeypatch, client)
    w = _worker(
        factory,
        AgentLoopExecutor(approval_poll_interval_seconds=0.02),
        heartbeat_interval=0.05,
        lease_ttl=1.0,
    )
    claimed = await w.claim_due()
    task = asyncio.create_task(w.execute_claimed(claimed[0]))
    try:
        approval_id = await _wait_for_pending_approval(
            factory, claimed[0].run_id
        )
        async with factory() as db:
            run = await repo.get_run(db, claimed[0].run_id)
            assert run is not None and run.status == "waiting_approval"
            assert run.lease_owner == "w1" and run.lease_until is not None
            initial_lease = run.lease_until
        await asyncio.sleep(0.2)
        async with factory() as db:
            run = await repo.get_run(db, claimed[0].run_id)
            assert run is not None and run.status == "waiting_approval"
            assert run.lease_owner == "w1" and run.lease_until is not None
            assert run.lease_until > initial_lease
            assert called == []
        async with factory() as db:
            receipt = await cmd.dispatch_command(
                db,
                command_id="gate-lease-approve-1",
                user_id="u1",
                command_type="approve",
                payload={"approval_id": approval_id},
            )
            await db.commit()
            assert receipt.result["status"] == "approved"
        record = await asyncio.wait_for(task, 5)
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    assert record.status == "completed"
    assert len(called) == 1


def test_waiting_approval_keeps_lease_and_heartbeat(tmp_path, monkeypatch):
    _run(
        tmp_path,
        lambda factory: _waiting_heartbeat_scenario(
            factory, tmp_path, monkeypatch
        ),
    )


async def _fence_cancels_waiting_scenario(factory, tmp_path, monkeypatch):
    await _seed_novel(factory, tmp_path)
    _set_permission(monkeypatch, tier="pro", features={"assistant-execute"})
    await _submit(factory, "帮我写一章", command_id="gate-fence-1")
    called: list[dict] = []
    _install_fake_tool(
        monkeypatch, kind="write", called=called, name="confirm_chapter"
    )
    client = _TextClient(
        [_tool_action("confirm_chapter", {"x": 1}), _final("不会写。")]
    )
    _patch_client(monkeypatch, client)
    w = _worker(factory, AgentLoopExecutor(approval_poll_interval_seconds=0.02))
    claimed = await w.claim_due()
    task = asyncio.create_task(w.execute_claimed(claimed[0]))
    try:
        approval_id = await _wait_for_pending_approval(
            factory, claimed[0].run_id
        )
        async with factory() as db:
            acquisition = await fence.acquire_fence(
                db,
                scope_type="book",
                scope_id="n1",
                kind=fence.FENCE_KIND_BOOK_DELETE,
                now=w._now(),
            )
            await db.commit()
        assert claimed[0].run_id in acquisition.cancelled_run_ids
        assert approval_id in acquisition.cancelled_approval_ids
        record = await asyncio.wait_for(task, 5)
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    assert record.status == "cancelled"
    assert called == []
    async with factory() as db:
        row = await approval_service.get_approval(db, approval_id)
        assert row is not None and row.status == "cancelled"
        run = await repo.get_run(db, claimed[0].run_id)
        assert run is not None and run.status == "cancelled"
        types = [e.type for e in await _all_events(factory)]
        assert types.count("tool.step_started") == 0


def test_maintenance_fence_cancels_waiting_approval_without_execution(
    tmp_path, monkeypatch
):
    _run(
        tmp_path,
        lambda factory: _fence_cancels_waiting_scenario(
            factory, tmp_path, monkeypatch
        ),
    )


async def _supersede_on_target_change_scenario(factory, tmp_path, monkeypatch):
    await _seed_novel(factory, tmp_path)
    async with factory() as db:
        db.add(
            Volume(
                id="v1",
                project_id="n1",
                volume_no=1,
                title="原卷名",
            )
        )
        await db.commit()
    _set_permission(
        monkeypatch,
        tier="pro",
        features={"assistant-execute", "ai-plan"},
    )
    await _submit(
        factory,
        "改一下卷名",
        command_id="gate-supersede-1",
        thread="vol",
    )
    called: list[dict] = []
    _install_fake_tool(
        monkeypatch, kind="write", called=called, name="write_volume_fields"
    )
    # executor 的 preview builder 查全局库；测试里同样用假工具避免跨 DB 读取。
    monkeypatch.setattr(exec_mod, "get_tool", loop_mod.get_tool)
    args = {"ref": "vol-1", "fields": {"title": "新卷名"}}
    client = _TextClient(
        [_tool_action("write_volume_fields", args), _final("改好了。")]
    )
    _patch_client(monkeypatch, client)
    w = _worker(factory, AgentLoopExecutor(approval_poll_interval_seconds=0.02))
    claimed = await w.claim_due()
    task = asyncio.create_task(w.execute_claimed(claimed[0]))
    try:
        old_id = await _wait_for_pending_approval(factory, claimed[0].run_id)
        async with factory() as db:
            old = await approval_service.get_approval(db, old_id)
            assert old is not None and old.status == "pending"
            old_targets = json.loads(old.target_versions_json)
            assert old_targets["volume:vol-1"]["version"] == 1
            volume = await db.get(Volume, "v1")
            assert volume is not None
            volume.title = "别处先改了"
            await db.commit()
            assert volume.version == 2
            receipt = await cmd.dispatch_command(
                db,
                command_id="gate-supersede-approve-old",
                user_id="u1",
                command_type="approve",
                payload={"approval_id": old_id},
            )
            await db.commit()
            assert receipt.result["status"] == "approved"

        # gate 执行前复核发现目标版本变了：旧卡 superseded + 追加新 pending 卡，
        # 在作者批准新卡之前不执行工具。
        deadline = asyncio.get_running_loop().time() + 5
        new_id = None
        while new_id is None:
            async with factory() as db:
                rows = await approval_service.list_approvals_for_run(
                    db, claimed[0].run_id, status="pending"
                )
                if rows:
                    new_id = rows[-1].id
                    break
            if asyncio.get_running_loop().time() >= deadline:
                raise AssertionError("旧卡复核失败后没有追加新 pending 卡")
            await asyncio.sleep(0.01)
        assert new_id != old_id
        assert called == []
        async with factory() as db:
            old = await approval_service.get_approval(db, old_id)
            new = await approval_service.get_approval(db, new_id)
            assert old is not None and old.status == "superseded"
            assert old.superseded_by_approval_id == new_id
            assert new is not None and new.status == "pending"
            assert new.supersedes_approval_id == old_id
            assert json.loads(new.target_versions_json)["volume:vol-1"][
                "version"
            ] == 2
            run = await repo.get_run(db, claimed[0].run_id)
            assert run is not None and run.status == "waiting_approval"
            old_check = await approval_service.validate_for_execution(
                db,
                old_id,
                args_hash=new.args_hash,
                target_versions=new.target_versions_json,
                tool_policy_hash=new.tool_policy_hash,
                user_id="u1",
            )
            assert old_check.allowed is False
            assert old_check.outcome == approval_service.EXECUTION_SUPERSEDED
            await db.commit()
        async with factory() as db:
            receipt = await cmd.dispatch_command(
                db,
                command_id="gate-supersede-approve-new",
                user_id="u1",
                command_type="approve",
                payload={"approval_id": new_id},
            )
            await db.commit()
            assert receipt.result["status"] == "approved"
        record = await asyncio.wait_for(task, 5)
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    assert record.status == "completed"
    assert len(called) == 1 and called[0]["name"] == "write_volume_fields"
    async with factory() as db:
        old = await approval_service.get_approval(db, old_id)
        new = await approval_service.get_approval(db, new_id)
        assert old is not None and old.status == "superseded"
        assert new is not None and new.status == "approved"
        events = await _all_events(factory)
        types = [e.type for e in events]
        assert types.count("approval.superseded") == 1
        assert types.count("approval.created") == 2
        assert types.count("approval.decided") == 2
        assert types.count("tool.step_started") == 1
        assert types.count("tool.step_finished") == 1


def test_approved_but_target_changed_supersedes_and_appends_new_pending(
    tmp_path, monkeypatch
):
    _run(
        tmp_path,
        lambda factory: _supersede_on_target_change_scenario(
            factory, tmp_path, monkeypatch
        ),
    )


async def _approve_time_recheck_failure_scenario(factory, tmp_path, monkeypatch):
    await _seed_novel(factory, tmp_path)
    _set_permission(monkeypatch, tier="pro", features={"assistant-execute"})
    await _submit(factory, "帮我写一章", command_id="gate-recheck-1")
    called: list[dict] = []
    _install_fake_tool(
        monkeypatch, kind="write", called=called, name="confirm_chapter"
    )
    client = _TextClient(
        [_tool_action("confirm_chapter", {"x": 1}), _final("那就不写了。")]
    )
    _patch_client(monkeypatch, client)
    w = _worker(factory, AgentLoopExecutor(approval_poll_interval_seconds=0.02))
    claimed = await w.claim_due()
    task = asyncio.create_task(w.execute_claimed(claimed[0]))
    try:
        old_id = await _wait_for_pending_approval(factory, claimed[0].run_id)
        async with factory() as db:
            receipt = await cmd.dispatch_command(
                db,
                command_id="gate-recheck-approve-old",
                user_id="u1",
                command_type="approve",
                payload={
                    "approval_id": old_id,
                    "args_hash": "f" * 64,
                    "target_versions": {"chapter:c1": 99},
                    "tool_policy_hash": "changed-policy-hash",
                },
            )
            await db.commit()
            assert receipt.result["status"] == "superseded"
            assert receipt.result["outcome"] == "reconfirm_required"
            assert receipt.result["replacement_approval_id"] is None
        assert called == []

        deadline = asyncio.get_running_loop().time() + 5
        new_id = None
        while new_id is None:
            async with factory() as db:
                rows = await approval_service.list_approvals_for_run(
                    db, claimed[0].run_id, status="pending"
                )
                if rows:
                    new_id = rows[-1].id
                    break
            if asyncio.get_running_loop().time() >= deadline:
                raise AssertionError("批准时复核失败后 gate 没有补新 pending 卡")
            await asyncio.sleep(0.01)
        async with factory() as db:
            old = await approval_service.get_approval(db, old_id)
            new = await approval_service.get_approval(db, new_id)
            assert old is not None and old.status == "superseded"
            assert old.superseded_by_approval_id == new_id
            assert new is not None and new.status == "pending"
            assert new.supersedes_approval_id == old_id
            await db.commit()
        async with factory() as db:
            denied = await cmd.dispatch_command(
                db,
                command_id="gate-recheck-deny-new",
                user_id="u1",
                command_type="deny",
                payload={"approval_id": new_id},
            )
            await db.commit()
            assert denied.result["status"] == "denied"
        record = await asyncio.wait_for(task, 5)
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    assert record.status == "completed"
    assert called == []
    async with factory() as db:
        events = await _all_events(factory)
        types = [e.type for e in events]
        assert types.count("approval.superseded") == 1
        assert types.count("approval.created") == 2
        assert types.count("tool.step_started") == 0


def test_approve_command_recheck_failure_creates_replacement_pending(
    tmp_path, monkeypatch
):
    _run(
        tmp_path,
        lambda factory: _approve_time_recheck_failure_scenario(
            factory, tmp_path, monkeypatch
        ),
    )


# ── 8a) 1.2/1.4：统一 PolicyEngine 接入 executor 真实 gate ───────────────


async def _read_feature_gate_scenario(factory, tmp_path, monkeypatch):
    await _seed_novel(factory, tmp_path)
    _set_permission(monkeypatch, tier="free", features=set(), is_member=False)
    await _submit(factory, "看看问题行", command_id="read-feat-1")
    called: list[dict] = []
    _install_fake_tool(
        monkeypatch, called=called, name="read_prose_checks"
    )
    first_client = _TextClient(
        [_tool_action("read_prose_checks", {}), _final("先不查。")]
    )
    _patch_client(monkeypatch, first_client)
    w = _worker(factory, AgentLoopExecutor())
    records = await w.run_until_idle()
    assert [r.status for r in records] == ["completed"]
    assert called == [], "无 human-taste 权益时读工具 handler 不得执行"
    events = await _all_events(factory)
    gates = [
        json.loads(e.payload_json)["gate_event"]
        for e in events
        if e.type == "assistant.gate"
    ]
    assert len(gates) == 1
    assert gates[0]["outcome"] == "upgrade_required"
    assert gates[0]["feature"] == "human-taste"
    assert gates[0]["tier_required"] == "max"
    assert "tool.call" not in [e.type for e in events]
    messages = await _all_messages(factory)
    assert "人味检测" in messages[-1].content
    assert "先不查。" in messages[-1].content

    # 新 run 快照带 human-taste：同一读工具走到 handler；证明不是 kind=read 放行。
    _set_permission(monkeypatch, tier="max", features={"human-taste"})
    await _submit(factory, "查一下问题行", command_id="read-feat-2", now=_t(20))
    second_client = _TextClient(
        [_tool_action("read_prose_checks", {}), _final("查完了。")]
    )
    _patch_client(monkeypatch, second_client)
    records = await w.run_until_idle()
    assert [r.status for r in records] == ["completed"]
    assert [item["name"] for item in called] == ["read_prose_checks"]


def test_executor_read_feature_gate_denies_then_allows_with_entitlement(
    tmp_path, monkeypatch
):
    _run(
        tmp_path,
        lambda factory: _read_feature_gate_scenario(factory, tmp_path, monkeypatch),
    )


async def _all_read_feature_gate_scenario(factory, tmp_path, monkeypatch):
    await _seed_novel(factory, tmp_path)
    _set_permission(monkeypatch, tier="free", features=set(), is_member=False)
    await _submit(factory, "读能力探针", command_id="read-gate-all-1")
    w = _worker(factory, AgentLoopExecutor())
    claimed = await w.claim_due()
    assert len(claimed) == 1

    expected = {
        "read_prose_checks": ("human-taste", "max"),
        "kb_search_craft": ("kb-official", "pro"),
        "kb_read": ("kb-official", "pro"),
    }
    blocked_snapshot = {"tier": "max", "is_member": True, "features": []}
    for tool_name, (feature, tier_required) in expected.items():
        events = await _policy_gate_events(
            w,
            claimed[0],
            tool=tool_name,
            thread="ch:prose",
            snapshot=blocked_snapshot,
        )
        assert len(events) == 1, tool_name
        event = events[0]
        assert event["outcome"] == "upgrade_required", tool_name
        assert event["feature"] == feature, tool_name
        assert event["missing_features"] == [feature], tool_name
        assert event["tier_required"] == tier_required, tool_name
        assert event["approved"] is False, tool_name

        allowed = await _policy_gate_events(
            w,
            claimed[0],
            tool=tool_name,
            thread="ch:prose",
            snapshot={
                "tier": "max",
                "is_member": True,
                "features": [feature],
            },
        )
        assert allowed == [], tool_name


def test_executor_gate_checks_all_three_read_features(tmp_path, monkeypatch):
    _run(
        tmp_path,
        lambda factory: _all_read_feature_gate_scenario(
            factory, tmp_path, monkeypatch
        ),
    )


async def _gate_fail_closed_scenario(factory, tmp_path, monkeypatch):
    await _seed_novel(factory, tmp_path)
    _set_permission(monkeypatch, tier="free", features=set(), is_member=False)
    await _submit(factory, "策略 fail-closed", command_id="gate-closed-1")
    w = _worker(factory, AgentLoopExecutor())
    claimed = await w.claim_due()
    assert len(claimed) == 1
    snapshot = {
        "tier": "max",
        "is_member": True,
        "features": ["assistant-execute", "ai-plan", "human-taste"],
        "grants": {"tier": "confirm_each"},
    }

    invalid_thread = await _policy_gate_events(
        w,
        claimed[0],
        tool="read_chapter",
        thread="",
        snapshot=snapshot,
    )
    assert len(invalid_thread) == 1
    assert invalid_thread[0]["outcome"] == "deny"
    assert invalid_thread[0]["reason"] == "invalid_thread"

    out_of_scope = await _policy_gate_events(
        w,
        claimed[0],
        tool="write_volume_fields",
        thread="ch:prose",
        snapshot=snapshot,
    )
    assert len(out_of_scope) == 1
    assert out_of_scope[0]["outcome"] == "out_of_scope"
    assert out_of_scope[0]["reason"] == "out_of_scope"

    unknown = await _policy_gate_events(
        w,
        claimed[0],
        tool="not_a_real_tool",
        thread="ch:prose",
        snapshot=snapshot,
    )
    assert len(unknown) == 1
    assert unknown[0]["outcome"] == "deny"
    assert unknown[0]["reason"] == "unknown_tool"

    # Policy 放行的普通共享读：真实 gate 不产生拒绝事件。
    allowed = await _policy_gate_events(
        w,
        claimed[0],
        tool="read_chapter",
        thread="ch:prose",
        snapshot=snapshot,
    )
    assert allowed == []

    # confirm_each：写工具停在这里（未接审批恢复 → 不执行）。
    approval = await _policy_gate_events(
        w,
        claimed[0],
        tool="confirm_chapter",
        thread="ch:prose",
        snapshot=snapshot,
    )
    assert len(approval) == 1
    assert approval[0]["outcome"] == "approval_required"
    assert approval[0]["policy_reason"] == "confirmation_required"
    assert approval[0]["human_only"] is False

    # allow_book 只在 run 快照的 tier=max 且 grants=allow_book 时自动放行。
    allow_book = await _policy_gate_events(
        w,
        claimed[0],
        tool="confirm_chapter",
        thread="ch:prose",
        snapshot={
            **snapshot,
            "grants": {"tier": "allow_book"},
        },
    )
    assert allow_book == []
    not_max = await _policy_gate_events(
        w,
        claimed[0],
        tool="confirm_chapter",
        thread="ch:prose",
        snapshot={
            **snapshot,
            "tier": "pro",
            "grants": {"tier": "allow_book"},
        },
    )
    assert len(not_max) == 1
    assert not_max[0]["outcome"] == "approval_required"


def test_executor_gate_fail_closed_for_unknown_empty_thread_and_scope(
    tmp_path, monkeypatch
):
    _run(
        tmp_path,
        lambda factory: _gate_fail_closed_scenario(factory, tmp_path, monkeypatch),
    )


async def _snapshot_origin_scenario(factory, tmp_path, monkeypatch):
    await _seed_novel(factory, tmp_path)
    _set_permission(
        monkeypatch,
        tier="max",
        features={"assistant-execute", "ai-plan", "human-taste"},
    )
    async with factory() as db:
        await scope_service.set_book_grant(
            db,
            user_id="u1",
            novel_id="n1",
            tier="allow_all",
            now=_t(0.5),
        )
        await db.commit()
    await _submit(factory, "快照来源", command_id="snap-origin-1")
    w = _worker(factory, AgentLoopExecutor())
    claimed = await w.claim_due()
    assert len(claimed) == 1
    async with factory() as db:
        runs = list((await db.scalars(select(AgentRun))).all())
    assert len(runs) == 1
    snapshot = json.loads(runs[0].policy_snapshot_json)
    assert snapshot["version"] == 1
    assert snapshot["tier"] == "max"
    assert snapshot["is_member"] is True
    assert set(snapshot["features"]) == {
        "assistant-execute",
        "ai-plan",
        "human-taste",
    }
    # 书级 grants 来自 agent_book_grants；legacy allow_all 捕获即规范成 allow_book。
    assert snapshot["grants"] == {"tier": "allow_book"}
    assert isinstance(snapshot["captured_at"], str)


def test_run_snapshot_captures_permission_and_book_grant(tmp_path, monkeypatch):
    _run(
        tmp_path,
        lambda factory: _snapshot_origin_scenario(factory, tmp_path, monkeypatch),
    )


async def _snapshot_immutability_scenario(factory, tmp_path, monkeypatch):
    await _seed_novel(factory, tmp_path)
    _set_permission(monkeypatch, tier="max", features={"assistant-execute"})
    await _submit(factory, "快照冻结", command_id="snap-freeze-1")
    w = _worker(factory, AgentLoopExecutor())
    claimed = await w.claim_due()
    assert len(claimed) == 1

    # run 领取/启动后改 live 权限与书级授权：当前 run 必须仍按启动时快照判定。
    _set_permission(monkeypatch, tier="max", features={"human-taste"})
    async with factory() as db:
        await scope_service.set_book_grant(
            db,
            user_id="u1",
            novel_id="n1",
            tier="allow_book",
            now=_t(2),
        )
        await db.commit()

    called: list[dict] = []
    _install_fake_tool(
        monkeypatch, kind="write", called=called, name="confirm_chapter"
    )
    client = _TextClient(
        [_tool_action("confirm_chapter", {}), _final("这一步先不写。")]
    )
    _patch_client(monkeypatch, client)
    task = asyncio.create_task(w.execute_claimed(claimed[0]))
    try:
        approval_id = await _wait_for_pending_approval(
            factory, claimed[0].run_id
        )
        async with factory() as db:
            row = await approval_service.get_approval(db, approval_id)
            run = await db.get(AgentRun, claimed[0].run_id)
            assert row is not None and row.status == "pending"
            assert run is not None and run.status == "waiting_approval"
            snapshot = json.loads(run.policy_snapshot_json)
            assert snapshot["features"] == ["assistant-execute"]
            assert snapshot["grants"] == {"tier": "confirm_each"}
        async with factory() as db:
            denied = await cmd.dispatch_command(
                db,
                command_id="snap-deny-1",
                user_id="u1",
                command_type="deny",
                payload={"approval_id": approval_id},
            )
            await db.commit()
            assert denied.result["status"] == "denied"
        record = await asyncio.wait_for(task, 5)
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    assert record.status == "completed"
    assert called == [], "当前 run 不得被 live allow_book/MAX 追上放行"
    events = await _all_events(factory)
    gate = next(
        json.loads(e.payload_json)["gate_event"]
        for e in events
        if e.type == "assistant.gate"
    )
    assert gate["outcome"] == "approval_required"
    assert gate["policy_reason"] == "confirmation_required"
    assert gate["approval_id"] == approval_id
    async with factory() as db:
        run = (await db.scalars(select(AgentRun))).one()
    snapshot = json.loads(run.policy_snapshot_json)
    assert snapshot["features"] == ["assistant-execute"]
    assert snapshot["grants"] == {"tier": "confirm_each"}


def test_executor_gate_uses_run_snapshot_not_live_permission_or_grant(
    tmp_path, monkeypatch
):
    _run(
        tmp_path,
        lambda factory: _snapshot_immutability_scenario(
            factory, tmp_path, monkeypatch
        ),
    )


# ── 9) resume_waiting 协议路径（本切片不接审批恢复，但 executor 协议可用）───


async def _resume_waiting_scenario(factory, tmp_path, monkeypatch):
    await _seed_novel(factory, tmp_path)
    await _submit(factory, "等待后恢复", command_id="resume-1")
    client = _TextClient([_final("恢复后的回复")])
    _patch_client(monkeypatch, client)
    w = _worker(factory, AgentLoopExecutor())
    claimed = await w.claim_due()
    assert len(claimed) == 1
    async with factory() as db:
        waiting = await mark_run_waiting_approval(
            db,
            run_id=claimed[0].run_id,
            worker_id="w1",
            now=_t(2),
        )
        assert waiting is not None and waiting.status == "waiting_approval"
        await db.commit()
    record = await w.resume_waiting(claimed[0].run_id)
    assert record is not None
    assert record.status == "completed"
    messages = await _all_messages(factory)
    assert messages[-1].role == "assistant"
    assert messages[-1].content == "恢复后的回复"
    assert len(client.calls) == 1


def test_resume_waiting_path_runs_executor(tmp_path, monkeypatch):
    _run(
        tmp_path,
        lambda factory: _resume_waiting_scenario(factory, tmp_path, monkeypatch),
    )


async def _resume_waiting_refuses_replay_scenario(factory, tmp_path, monkeypatch):
    """上次 run 已落库步骤后重启恢复：不得重放整轮/重复工具调用。"""
    await _seed_novel(factory, tmp_path)
    await _submit(factory, "上次写了但没确认结果", command_id="resume-replay-1")
    client = _TextClient([_final("不应被调用")])
    _patch_client(monkeypatch, client)
    w = _worker(factory, AgentLoopExecutor())
    claimed = await w.claim_due()
    assert len(claimed) == 1
    run_id = claimed[0].run_id
    async with factory() as db:
        run = await repo.get_run(db, run_id)
        assert run is not None
        waiting = await mark_run_waiting_approval(
            db, run_id=run_id, worker_id="w1", now=_t(2)
        )
        assert waiting is not None and waiting.status == "waiting_approval"
        before = await repo.append_message(
            db,
            run.session_id,
            role="assistant",
            kind="tool_call",
            content="上次已落后仍未确认的写工具调用",
            payload_json=json.dumps(
                {
                    "tool_calls": [
                        {
                            "id": "call-prev",
                            "type": "function",
                            "function": {
                                "name": "write_volume_fields",
                                "arguments": "{}",
                            },
                        }
                    ]
                }
            ),
            run_id=run_id,
        )
        await db.commit()

    record = await w.resume_waiting(run_id)
    assert record is not None
    assert record.status == "failed"
    assert record.status_reason == "approval_resume_unsupported"
    assert "已持久化" in (record.error or "")
    # 未构造模型请求、未追加消息、未执行工具/写 effect。
    assert client.calls == []
    messages = await _all_messages(factory)
    assert [m.id for m in messages if m.run_id == run_id] == [before.id]
    async with factory() as db:
        latest = await repo.get_run(db, run_id)
        assert latest is not None and latest.status == "failed"
        assert latest.status_reason == "approval_resume_unsupported"


def test_resume_waiting_with_persisted_steps_refuses_replay(
    tmp_path, monkeypatch
):
    _run(
        tmp_path,
        lambda factory: _resume_waiting_refuses_replay_scenario(
            factory, tmp_path, monkeypatch
        ),
    )


# ── 10) 失败后重试：新消息 → 新一轮 run 成功 ─────────────────────────────


async def _retry_after_failure_scenario(factory, tmp_path, monkeypatch):
    await _seed_novel(factory, tmp_path)
    await _submit(factory, "第一轮会失败", command_id="retry-1")
    first_client = _ChunkThenErrorClient("失败前缀" * 20)
    _patch_client(monkeypatch, first_client)
    w = _worker(factory, AgentLoopExecutor(attempt_flush_chars=8))
    records = await w.run_until_idle()
    assert [r.status for r in records] == ["failed"]

    await _submit(factory, "再来一次", command_id="retry-2", now=_t(2))
    async with factory() as db:
        thread = await repo.get_thread(db, "u1", "n1", "ch:prose")
        assert thread is not None
        queue_state = thread.queue_state
    if queue_state != "queued":
        async with factory() as db:
            await cmd.dispatch_command(
                db,
                command_id="retry-continue",
                user_id="u1",
                command_type="continue_one",
                payload={"novel_id": "n1", "thread_key": "ch:prose"},
                now=_t(3),
            )
            await db.commit()
    second_client = _TextClient([_final("重试后的回复")])
    _patch_client(monkeypatch, second_client)
    records = await w.run_until_idle()
    assert [r.status for r in records] == ["completed"]
    messages = await _all_messages(factory)
    assert messages[-1].role == "assistant"
    assert messages[-1].content == "重试后的回复"
    assert len(second_client.calls) == 1


def test_failure_then_new_submission_can_retry(tmp_path, monkeypatch):
    _run(
        tmp_path,
        lambda factory: _retry_after_failure_scenario(
            factory, tmp_path, monkeypatch
        ),
    )


# ── 9) 直接单测 transcript builder：孤儿 tool_calls / text 形态 ──────────


def test_transcript_builder_drops_orphan_tool_calls_and_supports_text():
    import types

    def _row(**kwargs):
        return types.SimpleNamespace(**kwargs)

    rows = [
        _row(role="user", kind="text", content="问题", payload_json="{}", tool_call_id=None),
        _row(
            role="assistant",
            kind="tool_call",
            content="我先看看",
            payload_json=json.dumps(
                {
                    "tool_calls": [
                        {
                            "id": "call_1",
                            "type": "function",
                            "function": {"name": "read_progress", "arguments": "{}"},
                        }
                    ]
                }
            ),
            tool_call_id=None,
        ),
        _row(
            role="tool",
            kind="tool_result",
            content="读到的结果",
            payload_json="{}",
            tool_call_id="call_1",
        ),
        _row(
            role="assistant",
            kind="tool_call",
            content="孤儿调用",
            payload_json=json.dumps(
                {
                    "tool_calls": [
                        {
                            "id": "call_orphan",
                            "type": "function",
                            "function": {"name": "x", "arguments": "{}"},
                        }
                    ]
                }
            ),
            tool_call_id=None,
        ),
    ]
    native = exec_mod.build_transcript_from_messages(rows, native=True)
    assert any(m.get("role") == "tool" and m.get("tool_call_id") == "call_1" for m in native)
    assert not any(
        c.get("id") == "call_orphan"
        for m in native
        for c in (m.get("tool_calls") or [])
    )
    assert any(
        m.get("role") == "assistant" and m.get("content") == "孤儿调用" for m in native
    )
    text = exec_mod.build_transcript_from_messages(rows, native=False)
    assert any(
        m.get("role") == "user" and m.get("content") == "[tool result] 读到的结果"
        for m in text
    )


# ── ask_user_question：阻塞等待答案，命令回答后作为工具结果继续 ─────────


async def _ask_user_question_scenario(factory, tmp_path, monkeypatch):
    await _seed_novel(factory, tmp_path)
    _set_permission(
        monkeypatch,
        tier="max",
        features={"assistant-execute", "ai-plan"},
    )
    questions = [
        {
            "id": "main",
            "header": "主要看什么",
            "question": "往哪个方向拉？",
            "options": [
                {"label": "算无遗策的掌控感", "recommended": True},
                {"label": "有代价的算计"},
            ],
        }
    ]
    client = _NativeClient(
        [
            (
                "先让作家选个方向。",
                [_tc("call-q", "ask_user_question", {"questions": questions})],
            ),
            ("好，就按「有代价的算计」来。", []),
        ]
    )
    _patch_client(monkeypatch, client)
    await _submit(
        factory,
        "帮我选主要看什么",
        command_id="q-submit-1",
        thread="set:genre",
        snapshot={"page": "settings"},
    )
    w = _worker(factory, AgentLoopExecutor(), heartbeat_interval=0.05, lease_ttl=8)
    runner = asyncio.create_task(w.run_until_idle())

    row = None
    for _ in range(200):
        async with factory() as db:
            row = await db.scalar(select(AgentQuestion))
        if row is not None:
            break
        await asyncio.sleep(0.02)
    if row is None:
        async with factory() as db:
            _runs = list((await db.scalars(select(AgentRun))).all())
            _msgs = list((await db.scalars(select(AgentMessage))).all())
            _evs = list((await db.scalars(select(AgentEvent).order_by(AgentEvent.session_seq))).all())
        raise AssertionError(
            "no question; runner_done=" + str(runner.done()) + " runs="
            + str([(r.status, r.status_reason, r.error) for r in _runs])
            + " msgs=" + str([(m.role, m.kind, m.content[:120]) for m in _msgs])
            + " events=" + str([(e.type, e.payload_json[:120]) for e in _evs])
        )
    assert row.status == "pending"
    assert row.message_id is not None
    # 等待期间 run 仍在执行，工具确实被挂起，没有提前产出最终回答。
    async with factory() as db:
        before = await db.scalars(select(AgentMessage).order_by(AgentMessage.seq))
        assert [m.kind for m in before.all()][-1] == "tool_call"
    assert not runner.done()

    async with factory() as db:
        receipt = await cmd.dispatch_command(
            db,
            command_id="q-answer-1",
            user_id="u1",
            command_type="question_answer",
            payload={
                "question_id": row.id,
                "revision": 1,
                "answers": [
                    {"question_id": "main", "selected": ["有代价的算计"]}
                ],
                "skipped": False,
            },
            now=_t(20),
        )
        await db.commit()
        assert receipt.result["outcome"] == "answered"

    records = await asyncio.wait_for(runner, timeout=10)
    assert [r.status for r in records] == ["completed"]
    async with factory() as db:
        messages = list(
            (
                await db.scalars(
                    select(AgentMessage).order_by(AgentMessage.seq, AgentMessage.id)
                )
            ).all()
        )
        question = await db.get(AgentQuestion, row.id)
    assert question is not None and question.status == "answered"
    tool_rows = [m for m in messages if m.role == "tool"]
    assert len(tool_rows) == 1
    assert "用户已回答" in tool_rows[0].content
    assert "有代价的算计" in tool_rows[0].content
    assert messages[-1].role == "assistant"
    assert "有代价的算计" in messages[-1].content
    async with factory() as db:
        events = list(
            (
                await db.scalars(
                    select(AgentEvent)
                    .where(AgentEvent.type == "question.changed")
                    .order_by(AgentEvent.session_seq)
                )
            ).all()
        )
    assert [json.loads(e.payload_json)["status"] for e in events] == [
        "pending",
        "answered",
    ]


def test_ask_user_question_blocks_tool_until_answered_then_continues(
    tmp_path, monkeypatch
):
    _run(
        tmp_path,
        lambda factory: _ask_user_question_scenario(factory, tmp_path, monkeypatch),
    )
