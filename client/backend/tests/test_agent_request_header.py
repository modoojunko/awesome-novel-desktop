"""c-agent-context-compaction 1.2: agent_requests header + usage + stable prefix.

在真实 AgentLoopExecutor 路径（临时 SQLite + AgentWorker + 假客户端）验证：
- 每个主模型请求写一条 agent_requests（model/provider/window/tools/system/persona/
  prompt-pack 版本 hash / thinking / max output），attempt_id 归属该 run；
- 请求用量与 run.usage/budget 同源、只在请求行落 usage_json，不重复计数；
- 同线程跨轮 system prefix hash 稳定，动态页面只进 user 消息尾；
- 不同模型切换、thinking、工具 manifest 变化时请求头记录变化。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from datetime import datetime, timedelta

from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import ai_client as ai_client_mod
import models  # noqa: F401 —— 注册 Base.metadata 全部表
from assistant import agent_command_service as cmd
from assistant import agent_repository as repo
from assistant.agent_loop_executor import AgentLoopExecutor
from assistant.agent_worker import AgentWorker
from assistant.tools import Tool, ToolResult
from db import Base
from models.agent_runtime import AgentAttempt, AgentEvent, AgentRequest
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


def _run(tmp_path, scenario, name="agent_request_header.db"):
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


async def _seed_novel(
    factory,
    tmp_path,
    *,
    ai_model: str = "deepseek-chat",
) -> str:
    async with factory() as db:
        db.add(
            Novel(
                id="n1",
                user_id="u1",
                name="测试书",
                slug="executor-book",
                root_path=str(tmp_path / "novel"),
                ai_config_id="cfg1",
                ai_model=ai_model,
            )
        )
        db.add(
            ApiConfig(
                id="cfg1",
                user_id="u1",
                name="deepseek",
                vendor="deepseek",
                api_format="openai",
                models=json.dumps(["deepseek-chat", "claude-sonnet-4"]),
            )
        )
        await db.commit()
    return "cfg1"


async def _submit(
    factory,
    text: str,
    *,
    command_id: str,
    snapshot: dict | None = None,
    thread: str = "ch:prose",
) -> None:
    async with factory() as db:
        await cmd.dispatch_command(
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
            now=_t(1),
        )
        await db.commit()


def _worker(factory, executor=None):
    return AgentWorker(
        session_factory=factory,
        executor=executor or AgentLoopExecutor(),
        worker_id="w1",
        lease_ttl=30,
        heartbeat_interval=5,
    )


async def _turn(factory, text: str, command_id: str, snapshot=None) -> str:
    await _submit(factory, text, command_id=command_id, snapshot=snapshot)
    records = await _worker(factory).run_until_idle()
    assert len(records) == 1 and records[0].status == "completed", records
    return records[0].run_id


async def _requests_for_run(factory, run_id: str) -> list[AgentRequest]:
    async with factory() as db:
        rows = await repo.list_requests(db, run_id=run_id)
    return list(rows)


async def _requests_for_session(factory, session_id: str) -> list[AgentRequest]:
    async with factory() as db:
        rows = await repo.list_requests(db, session_id=session_id)
    return list(rows)


async def _usage_events(factory) -> list[AgentEvent]:
    async with factory() as db:
        rows = await db.scalars(
            select(AgentEvent)
            .where(AgentEvent.type == "run.usage")
            .order_by(AgentEvent.id)
        )
        return list(rows.all())


# ── 假客户端 / 假工具 ────────────────────────────────────────────────


def _final(text: str) -> str:
    return json.dumps(
        {"thought": "收口", "action": "final", "tool": "", "args": {}, "reply": text},
        ensure_ascii=False,
    )


def _tool_action(name: str, args: dict) -> str:
    return json.dumps(
        {
            "thought": "查一下",
            "action": "tool",
            "tool": name,
            "args": args,
            "reply": "",
        },
        ensure_ascii=False,
    )


class _TextClient:
    """脚本化文本协议客户端；每次 chat_stream 回 20 in / 10 out tokens。"""

    def __init__(self, steps: list[str]):
        self.steps = list(steps)
        self.calls: list[dict] = []

    async def chat_stream(self, **kwargs):
        from ai_client import StreamEvent

        self.calls.append(dict(kwargs))
        text = self.steps.pop(0) if self.steps else _final("好了。")
        yield StreamEvent(text=text, is_done=True, tokens=10, tokens_in=20)

    async def chat(self, **kwargs):
        self.calls.append({"compact": kwargs})
        return "压缩摘要"


def _patch_client(monkeypatch, client) -> None:
    async def _get(_novel_id, *, api_config_id=None, model=None):
        return client

    monkeypatch.setattr(ai_client_mod, "get_ai_client_for_novel", _get)


def _install_fake_tool(monkeypatch, *, called=None) -> None:
    async def fake_run_tool(ctx, name, args):
        if called is not None:
            called.append({"name": name, "args": args})
        return ToolResult(ok=True, summary="读到的结果")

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


# ── 1.2 请求头 + 每次请求用量 ────────────────────────────────────────


async def _header_usage_scenario(factory, tmp_path, monkeypatch):
    import prompt_pack

    monkeypatch.setattr(prompt_pack, "read_receipt", lambda: {"version": "9"})
    await _seed_novel(factory, tmp_path)
    called: list[dict] = []
    _install_fake_tool(monkeypatch, called=called)
    client = _TextClient([_tool_action("read_progress", {}), _final("读完了。")])
    _patch_client(monkeypatch, client)

    # 一次 run 两步（工具步 + 收口步）＝两次模型请求，各自一条 AgentRequest。
    run_id = await _turn(
        factory, "看看进度", "req-header-1", snapshot={"page": "write"}
    )
    assert len(called) == 1
    assert len(client.calls) == 2

    requests = await _requests_for_run(factory, run_id)
    assert len(requests) == 2
    for req in requests:
        assert req.run_id == run_id
        assert req.session_id
        assert req.attempt_id
        assert req.provider == "openai"
        assert req.model == "deepseek-chat"
        assert req.context_window == 128_000
        from assistant.loop import resolve_step_max_tokens

        assert req.max_output == resolve_step_max_tokens(client)
        assert json.loads(req.thinking_json) == {}
        assert req.tool_manifest_hash and len(req.tool_manifest_hash) == 64
        assert req.system_prompt_hash and len(req.system_prompt_hash) == 64
        assert req.persona_hash and len(req.persona_hash) == 64
        assert req.prompt_pack_version == "9"
        usage = json.loads(req.usage_json)
        assert usage == {
            "tokens_in": 20,
            "tokens_out": 10,
            "operation": "assistant_step",
            "usage_reported": True,
        }

    # 每次请求各有一个 attempt（不同 step 不共用请求行）。
    assert len({r.attempt_id for r in requests}) == 2
    async with factory() as db:
        attempts = list((await db.scalars(select(AgentAttempt))).all())
    assert len(attempts) == 2
    assert {r.attempt_id for r in requests} == {a.id for a in attempts}
    assert all(a.tokens_in == 20 and a.tokens_out == 10 for a in attempts)

    # system_prompt_hash 是实际发送的稳定 system 前缀的 sha256。
    systems = [call["system"] for call in client.calls]
    assert {r.system_prompt_hash for r in requests} == {
        hashlib.sha256(s.encode("utf-8")).hexdigest() for s in systems
    }
    assert systems[0] == systems[1]

    # 请求用量总和＝run.usage 事件总和（只记一次，不重复计数）。
    usage_events = await _usage_events(factory)
    assert sum(json.loads(e.payload_json)["tokens_in"] for e in usage_events) == 40
    assert sum(json.loads(e.payload_json)["tokens_out"] for e in usage_events) == 20

    # repo.list_requests(session) 也能查到（snapshot/审计路径同源）。
    async with factory() as db:
        session_id = requests[0].session_id
    session_requests = await _requests_for_session(factory, session_id)
    assert {r.id for r in session_requests} == {r.id for r in requests}


def test_executor_records_request_header_and_usage_per_model_call(
    tmp_path, monkeypatch
):
    _run(
        tmp_path, lambda factory: _header_usage_scenario(factory, tmp_path, monkeypatch)
    )


# ── 同线程跨轮 system prefix 稳定、动态注入不进 system ────────────────


async def _stable_prefix_scenario(factory, tmp_path, monkeypatch):
    await _seed_novel(factory, tmp_path)
    client1 = _TextClient([_final("第一轮答复")])
    _patch_client(monkeypatch, client1)
    run1 = await _turn(
        factory,
        "第一轮",
        "stable-1",
        snapshot={"page": "write", "focus": {"label": "第一章正文"}},
    )
    req1 = (await _requests_for_run(factory, run1))[0]

    client2 = _TextClient([_final("第二轮答复")])
    _patch_client(monkeypatch, client2)
    run2 = await _turn(
        factory,
        "第二轮",
        "stable-2",
        snapshot={
            "page": "settings",
            "focus": {"label": "角色设定"},
            "unsaved": ["简介"],
        },
    )
    req2 = (await _requests_for_run(factory, run2))[0]

    # 跨轮 system prefix hash / persona / tool manifest / window 稳定。
    assert req1.system_prompt_hash == req2.system_prompt_hash
    assert req1.persona_hash == req2.persona_hash
    assert req1.tool_manifest_hash == req2.tool_manifest_hash
    assert req1.context_window == req2.context_window
    assert client1.calls[0]["system"] == client2.calls[0]["system"]
    assert (
        client1.calls[0]["system"]
        and req1.system_prompt_hash
        == hashlib.sha256(client1.calls[0]["system"].encode("utf-8")).hexdigest()
    )
    assert (
        req2.system_prompt_hash
        == hashlib.sha256(client2.calls[0]["system"].encode("utf-8")).hexdigest()
    )

    # 第一轮动态页也只进 user 消息尾。
    assert "［当前页面：write］" in client1.calls[0]["messages"][-1]["content"]
    assert "write" in client1.calls[0]["messages"][-1]["content"]
    assert "［当前页面：write］" not in client1.calls[0]["system"]

    # 动态页面/未保存标记只在 user 消息尾（不进 system prefix）。
    last_user_2 = client2.calls[0]["messages"][-1]["content"]
    assert "［当前页面：settings］" in last_user_2
    assert "未保存：简介" in last_user_2
    assert "［当前页面：settings］" not in client2.calls[0]["system"]


def test_system_prefix_hash_stable_across_turns_and_dynamic_context_stays_out(
    tmp_path, monkeypatch
):
    _run(
        tmp_path,
        lambda factory: _stable_prefix_scenario(factory, tmp_path, monkeypatch),
    )


# ── 模型切换 / thinking / 工具 manifest 变化被记录 ────────────────────


async def _header_changes_scenario(factory, tmp_path, monkeypatch):
    await _seed_novel(factory, tmp_path)

    client1 = _TextClient([_final("回复 1")])
    _patch_client(monkeypatch, client1)
    run1 = await _turn(factory, "默认模型", "change-1")
    req1 = (await _requests_for_run(factory, run1))[0]

    # 同一线程切到另一模型（snapshot 按次覆盖 pair）；窗口与模型记录变化。
    client2 = _TextClient([_final("回复 2")])
    _patch_client(monkeypatch, client2)
    run2 = await _turn(
        factory,
        "切换模型",
        "change-2",
        snapshot={
            "page": "write",
            "model": "claude-sonnet-4",
            "api_config_id": "cfg1",
        },
    )
    req2 = (await _requests_for_run(factory, run2))[0]
    assert req1.model == "deepseek-chat" and req1.context_window == 128_000
    assert req2.model == "claude-sonnet-4" and req2.context_window == 200_000
    assert req2.model != req1.model and req2.context_window != req1.context_window

    # 显式 thinking 覆盖写入 thinking_json（不同配置记录不同）。
    client3 = _TextClient([_final("回复 3")])
    _patch_client(monkeypatch, client3)
    run3 = await _turn(
        factory,
        "开思考",
        "change-3",
        snapshot={"page": "write", "thinking": {"type": "enabled"}},
    )
    req3 = (await _requests_for_run(factory, run3))[0]
    assert json.loads(req3.thinking_json) == {"type": "enabled"}
    assert json.loads(req3.thinking_json) != json.loads(req1.thinking_json)
    assert client3.calls[0]["thinking"] == {"type": "enabled"}

    # 工具注册表变化 → 请求头 tool_manifest_hash 变化（system hash 也随之变化）。
    import assistant.scopes as scopes_mod
    import assistant.tools as tools_mod

    original = tools_mod.TOOL_REGISTRY
    extra = Tool(
        name="extra_probe_tool",
        kind="read",
        description="测试用额外工具",
        parameters={"type": "object", "properties": {}},
    )
    monkeypatch.setattr(tools_mod, "TOOL_REGISTRY", (*original, extra))
    # ch:prose 域按 tools_for_thread 过滤；把额外工具加入共享清单才能进入该线程
    # 的真实 manifest（loop 与请求头 hash 同源）。
    monkeypatch.setattr(
        scopes_mod,
        "_SHARED_TOOLS",
        frozenset(set(scopes_mod._SHARED_TOOLS) | {"extra_probe_tool"}),
    )
    client4 = _TextClient([_final("回复 4")])
    _patch_client(monkeypatch, client4)
    run4 = await _turn(factory, "工具清单变化", "change-4")
    req4 = (await _requests_for_run(factory, run4))[0]
    assert req4.tool_manifest_hash != req1.tool_manifest_hash


def test_request_header_records_model_thinking_and_tool_manifest_changes(
    tmp_path, monkeypatch
):
    _run(
        tmp_path,
        lambda factory: _header_changes_scenario(factory, tmp_path, monkeypatch),
    )
