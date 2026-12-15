"""AgentLoop native 分支契约（c-agent-harness tasks 5.1/5.2/5.4）。

假 native 客户端（脚本化 StreamEvent(tool_calls) 流）——覆盖：路由（自动/env
强制）／单工具→收口／同轮多调用批／未知工具回喂自纠／gate 拒绝回喂／native
外发形态（tool_calls+tool 行原样下发）／GeneratorExit 干净关闭／墙钟收尾。
文本协议分支的行为锚点在 test_assistant_loop.py（原样保留）。
"""

import asyncio
import json

import pytest

from assistant import loop as loop_mod
from assistant.loop import AgentLoop, LoopConfig
from assistant.tools import Tool, ToolResult


class FakeNativeClient:
    """脚本化 native 客户端：每轮 = (正文, [tool_calls])；supports_native_tools=True。"""

    def __init__(self, turns: list[tuple[str, list[dict]]], echo_reasoning: bool = False):
        self.turns = list(turns)
        self.calls: list[dict] = []
        self.echo_reasoning = echo_reasoning

    def supports_native_tools(self) -> bool:
        return True

    def requires_reasoning_echo(self) -> bool:
        return self.echo_reasoning

    async def chat_stream(self, **kwargs):
        from ai_client import StreamEvent

        text, calls = (
            self.turns.pop(0) if self.turns else ("先到这里。", [])
        )
        self.calls.append(
            {"messages": kwargs.get("messages"), "tools": kwargs.get("tools")}
        )
        yield StreamEvent(thinking="嗯")
        if calls:
            yield StreamEvent(tool_calls=calls)
        yield StreamEvent(text=text, is_done=True, tokens=10, tokens_in=20)

    async def chat(self, **kwargs):
        self.calls.append({"compact": kwargs.get("messages")})
        return "压缩摘要"


def _tc(idx, name, args: dict, call_id=None):
    return {
        "id": call_id or f"call_{idx}",
        "name": name,
        "arguments": args,
        "args_raw": json.dumps(args, ensure_ascii=False),
    }


def _fake_tool(monkeypatch, summary="frontier 章：第1章（待写）"):
    async def fake_run_tool(ctx, name, args):
        return ToolResult(ok=True, summary=summary)

    fake = Tool(name="read_progress", kind="read", description="读进度", fn=fake_run_tool)
    monkeypatch.setattr(
        loop_mod, "get_tool", lambda n: fake if n == "read_progress" else None
    )
    monkeypatch.setattr(loop_mod, "run_tool", fake_run_tool)
    return fake


@pytest.mark.asyncio
async def test_auto_route_and_native_step(monkeypatch):
    """路由自动判定＋单工具步→自然收口：native 全链最小闭环。"""
    _fake_tool(monkeypatch)
    client = FakeNativeClient(
        [
            ("我先看看进度。", [_tc(0, "read_progress", {})]),
            ("书还在第1章待写。", []),
        ]
    )
    loop = AgentLoop(
        client=client, system="sys", transcript=[], tool_ctx=None, config=LoopConfig()
    )
    assert loop.harness == "native"  # supports_native_tools → 自动 native
    events = [e async for e in loop.run("写到哪了？")]
    kinds = [e["type"] for e in events]
    assert kinds[0] == "run_start" and kinds[-1] == "run_end"
    assert "step_start" in kinds and "step_end" in kinds
    assert loop.result.final_reply == "书还在第1章待写。"
    assert loop.result.degraded is False
    assert loop.result.trace == [{"tool": "read_progress", "ok": True, "note": "frontier 章：第1章（待写）"}]
    # tools 下发供应商（每轮都带）
    assert client.calls[0]["tools"], "native 轮必须下发工具 schema"
    # 转写为 openai 原生形态：assistant(tool_calls) + role=tool 结果行
    assert any(m.get("tool_calls") for m in loop.transcript)
    assert any(m["role"] == "tool" for m in loop.transcript)


@pytest.mark.asyncio
async def test_native_outbound_shapes_preserved(monkeypatch):
    """native 外发形态：第二轮 messages 必须携带 assistant.tool_calls 与 tool 行
    （tool_call_id 对齐）——API 校验链所需。"""
    _fake_tool(monkeypatch)
    client = FakeNativeClient(
        [
            ("", [_tc(0, "read_progress", {"x": 1})]),
            ("好的。", []),
        ]
    )
    loop = AgentLoop(
        client=client, system="sys", transcript=[], tool_ctx=None, config=LoopConfig()
    )
    _ = [e async for e in loop.run("hi")]
    assert len(client.calls) == 2
    second = client.calls[1]["messages"]
    roles = [m["role"] for m in second]
    assert roles == ["user", "assistant", "tool"]  # native 口径：tool 行原样保留
    asst = second[1]
    assert asst["tool_calls"][0]["function"]["name"] == "read_progress"
    assert json.loads(asst["tool_calls"][0]["function"]["arguments"]) == {"x": 1}
    assert second[2]["tool_call_id"] == asst["tool_calls"][0]["id"]
    assert "frontier" in second[2]["content"]


@pytest.mark.asyncio
async def test_native_multi_call_batch(monkeypatch):
    """同轮多调用批：逐个执行→逐行 tool 结果回填（无并行批，openworker 同款串行）。"""
    _fake_tool(monkeypatch, summary="ok结果")
    client = FakeNativeClient(
        [
            ("", [_tc(0, "read_progress", {"n": 1}), _tc(1, "read_progress", {"n": 2})]),
            ("两处都看过了。", []),
        ]
    )
    loop = AgentLoop(
        client=client, system="sys", transcript=[], tool_ctx=None, config=LoopConfig()
    )
    events = [e async for e in loop.run("hi")]
    assert loop.result.tool_calls == 2
    assert [e["type"] for e in events].count("step_end") == 2
    starts = [e for e in events if e["type"] == "step_start"]
    ends = [e for e in events if e["type"] == "step_end"]
    # 同轮多调用必须各有独立 stepId，否则前端第二张卡会永远挂运行中
    assert len({e["stepId"] for e in starts}) == 2
    assert {e["stepId"] for e in starts} == {e["stepId"] for e in ends}
    tool_rows = [m for m in loop.transcript if m.get("role") == "tool"]
    assert len(tool_rows) == 2
    ids = [m["tool_call_id"] for m in tool_rows]
    assert ids == ["call_0", "call_1"]


@pytest.mark.asyncio
async def test_native_text_protocol_leak_is_error_not_final(monkeypatch):
    """native 模型回退到 ===ACT=== 文本协议：不得当 final 上屏/入历史。"""
    _fake_tool(monkeypatch)
    leak = (
        "我先看进度。\n===ACT===\n"
        '{"action": "tool", "tool": "read_settings", "args": {"area": "premise"}}'
    )
    client = FakeNativeClient([(leak, []), ("不该到这里。", [])])
    loop = AgentLoop(
        client=client, system="sys", transcript=[], tool_ctx=None, config=LoopConfig()
    )
    events = [e async for e in loop.run("hi")]
    assert any(
        e["type"] == "error" and e.get("errorType") == "UnparsedToolCall"
        for e in events
    )
    assert not any(
        e["type"] == "narration" and "===ACT===" in e.get("text", "")
        for e in events
    )
    assert all("===ACT===" not in m.get("content", "") for m in loop.transcript)


@pytest.mark.asyncio
async def test_native_empty_answer_is_error_not_done(monkeypatch):
    """native 空正文不得以 degraded=False 静默完成。"""
    client = FakeNativeClient([("", [])])
    loop = AgentLoop(
        client=client, system="sys", transcript=[], tool_ctx=None, config=LoopConfig()
    )
    events = [e async for e in loop.run("hi")]
    assert any(
        e["type"] == "error" and e.get("errorType") == "EmptyModelOutput"
        for e in events
    )
    assert loop.result.degraded is True
    assert not [e for e in events if e["type"] == "narration"]


@pytest.mark.asyncio
async def test_native_final_streams_narration_delta(monkeypatch):
    """native 正常正文也要逐段下发 narration_delta，不再整段等收尾。"""
    text = "这是第一段正文，先写到这里。"
    client = FakeNativeClient([(text, [])])
    loop = AgentLoop(
        client=client, system="sys", transcript=[], tool_ctx=None, config=LoopConfig()
    )
    events = [e async for e in loop.run("hi")]
    assert any(
        e["type"] == "narration_delta" and e.get("text") for e in events
    )
    assert loop.result.final_reply == text


@pytest.mark.asyncio
async def test_native_plain_tool_json_is_rejected_not_executed(monkeypatch):
    """native 正常回答里的裸工具 JSON 不得执行，也不得原样当 final 上屏。"""
    executed = []

    async def fake_run_tool(ctx, name, args):
        executed.append((name, args))
        return ToolResult(ok=True, summary="ok")

    fake = Tool(
        name="read_progress",
        kind="read",
        description="读进度",
        fn=fake_run_tool,
        parameters={"type": "object", "properties": {}},
    )
    monkeypatch.setattr(
        loop_mod, "get_tool", lambda n: fake if n == "read_progress" else None
    )
    monkeypatch.setattr(loop_mod, "run_tool", fake_run_tool)
    text = '你可以用 read_progress {"anything": 1} 来看。'
    client = FakeNativeClient([(text, [])])
    loop = AgentLoop(
        client=client, system="sys", transcript=[], tool_ctx=None, config=LoopConfig()
    )
    events = [e async for e in loop.run("hi")]
    assert executed == []
    assert any(
        e["type"] == "error" and e.get("errorType") == "UnparsedToolCall"
        for e in events
    )
    assert not any(
        e["type"] == "narration" and text in (e.get("text") or "")
        for e in events
    )


@pytest.mark.asyncio
async def test_native_embedded_tool_json_is_rejected_not_executed(monkeypatch):
    """native 的 {"name","arguments"} 文本形态也要当泄漏错误，不能当正文。"""
    executed = []

    async def fake_run_tool(ctx, name, args):
        executed.append((name, args))
        return ToolResult(ok=True, summary="ok")

    fake = Tool(
        name="read_progress",
        kind="read",
        description="读进度",
        fn=fake_run_tool,
        parameters={"type": "object", "properties": {}},
    )
    monkeypatch.setattr(
        loop_mod, "get_tool", lambda n: fake if n == "read_progress" else None
    )
    monkeypatch.setattr(loop_mod, "run_tool", fake_run_tool)
    text = '{"name":"read_progress","arguments":{}}'
    client = FakeNativeClient([(text, [])])
    loop = AgentLoop(
        client=client, system="sys", transcript=[], tool_ctx=None, config=LoopConfig()
    )
    events = [e async for e in loop.run("hi")]
    assert executed == []
    assert any(
        e["type"] == "error" and e.get("errorType") == "UnparsedToolCall"
        for e in events
    )
    assert not any(
        e["type"] == "narration" and text in (e.get("text") or "")
        for e in events
    )


@pytest.mark.asyncio
async def test_native_unknown_embedded_tool_json_is_rejected(monkeypatch):
    """未知工具名的嵌入式 JSON 也不能原样当 final。"""
    text = '{"name":"nuke","arguments":{}}'
    client = FakeNativeClient([(text, [])])
    loop = AgentLoop(
        client=client, system="sys", transcript=[], tool_ctx=None, config=LoopConfig()
    )
    events = [e async for e in loop.run("hi")]
    assert any(
        e["type"] == "error" and e.get("errorType") == "UnparsedToolCall"
        for e in events
    )
    assert not any(
        e["type"] == "narration" and text in (e.get("text") or "")
        for e in events
    )


@pytest.mark.asyncio
async def test_native_unknown_bare_tool_after_prose_is_rejected(monkeypatch):
    """正文前缀后的未知裸工具调用也不能上屏。"""
    text = '你可以用 nuke {"x": 1} 来看。'
    client = FakeNativeClient([(text, [])])
    loop = AgentLoop(
        client=client, system="sys", transcript=[], tool_ctx=None, config=LoopConfig()
    )
    events = [e async for e in loop.run("hi")]
    assert any(
        e["type"] == "error" and e.get("errorType") == "UnparsedToolCall"
        for e in events
    )
    assert not any(
        e["type"] == "narration" and text in (e.get("text") or "")
        for e in events
    )


@pytest.mark.asyncio
async def test_native_text_action_json_is_rejected(monkeypatch):
    """无哨兵的文本动作 JSON 也不能当 final。"""
    text = '{"action":"tool","tool":"read_settings","args":{}}'
    client = FakeNativeClient([(text, [])])
    loop = AgentLoop(
        client=client, system="sys", transcript=[], tool_ctx=None, config=LoopConfig()
    )
    events = [e async for e in loop.run("hi")]
    assert any(
        e["type"] == "error" and e.get("errorType") == "UnparsedToolCall"
        for e in events
    )
    assert not any(
        e["type"] == "narration" and text in (e.get("text") or "")
        for e in events
    )


@pytest.mark.asyncio
async def test_native_cancel_while_waiting_keeps_partial(monkeypatch):
    """取消发生在等下一个 chunk 时，partial 正文保留且 interrupted 置位。"""
    class SlowClient:
        def __init__(self) -> None:
            self.started = asyncio.Event()

        def supports_native_tools(self) -> bool:
            return True

        async def chat_stream(self, **kwargs):
            from ai_client import StreamEvent

            yield StreamEvent(text="先写到这里。")
            self.started.set()
            await asyncio.sleep(30)
            yield StreamEvent(is_done=True)

    client = SlowClient()
    cancel = asyncio.Event()
    loop = AgentLoop(
        client=client,
        system="sys",
        transcript=[],
        tool_ctx=None,
        config=LoopConfig(),
        cancel_event=cancel,
    )

    async def _collect():
        return [e async for e in loop.run("写")]

    task = asyncio.create_task(_collect())
    await asyncio.wait_for(client.started.wait(), timeout=1)
    cancel.set()
    events = await asyncio.wait_for(task, timeout=2)
    assert loop.result.interrupted is True
    assert any(
        e["type"] == "narration" and "先写到这里" in e.get("text", "")
        for e in events
    )
    assert any(
        e["type"] == "narration" and "先停在这里" in e.get("text", "")
        for e in events
    )


@pytest.mark.asyncio
async def test_native_prime_records_real_args(monkeypatch):
    """prime 步 native 历史必须记录真实 args，不能写死 {}。"""
    seen = {}

    async def fake_run_tool(ctx, name, args):
        seen.update(args)
        return ToolResult(ok=True, summary="prime-result")

    fake = Tool(
        name="read_progress",
        kind="read",
        description="读进度",
        fn=fake_run_tool,
        parameters={
            "type": "object",
            "properties": {"chapter_ref": {"type": "string"}},
            "required": ["chapter_ref"],
        },
    )
    monkeypatch.setattr(
        loop_mod, "get_tool", lambda n: fake if n == "read_progress" else None
    )
    monkeypatch.setattr(loop_mod, "run_tool", fake_run_tool)
    client = FakeNativeClient([("基于结果回答。", [])])
    loop = AgentLoop(
        client=client, system="sys", transcript=[], tool_ctx=None, config=LoopConfig()
    )
    _ = [
        e
        async for e in loop.run(
            "hi",
            prime={"tool": "read_progress", "args": {"chapter_ref": "vol-1-ch-7"}},
        )
    ]
    assert seen == {"chapter_ref": "vol-1-ch-7"}
    row = next(m for m in loop.transcript if m.get("tool_calls"))
    assert json.loads(row["tool_calls"][0]["function"]["arguments"]) == {
        "chapter_ref": "vol-1-ch-7"
    }


@pytest.mark.asyncio
async def test_native_prime_invalid_args_not_executed(monkeypatch):
    """prime 参数不合契约时不执行，回喂具体错误交给模型修正。"""
    executed = []

    async def fake_run_tool(ctx, name, args):
        executed.append(name)
        return ToolResult(ok=True, summary="ok")

    fake = Tool(
        name="read_progress",
        kind="read",
        description="读进度",
        fn=fake_run_tool,
        parameters={
            "type": "object",
            "properties": {"chapter_ref": {"type": "string"}},
            "required": ["chapter_ref"],
        },
    )
    monkeypatch.setattr(
        loop_mod, "get_tool", lambda n: fake if n == "read_progress" else None
    )
    monkeypatch.setattr(loop_mod, "run_tool", fake_run_tool)
    client = FakeNativeClient([("我会先补参数。", [])])
    loop = AgentLoop(
        client=client, system="sys", transcript=[], tool_ctx=None, config=LoopConfig()
    )
    events = [
        e
        async for e in loop.run(
            "hi", prime={"tool": "read_progress", "args": {}}
        )
    ]
    assert executed == []
    assert any(
        e["type"] == "step_end" and e.get("ok") is False for e in events
    )
    assert any(
        m.get("role") == "user" and "缺少必填字段" in (m.get("content") or "")
        for m in loop.transcript
    )


@pytest.mark.asyncio
async def test_native_unknown_tool_feed_back(monkeypatch):
    """未知工具：tool 结果行回喂错误→模型自纠收口（native 协议语义；文本协议
    的「按 final 降级」口径不适用）。"""
    _fake_tool(monkeypatch)
    client = FakeNativeClient(
        [
            ("", [_tc(0, "nuke_everything", {})]),
            ("那个工具确实没有，我直接说：做不了。", []),
        ]
    )
    loop = AgentLoop(
        client=client, system="sys", transcript=[], tool_ctx=None, config=LoopConfig()
    )
    events = [e async for e in loop.run("hi")]
    assert loop.result.final_reply == "那个工具确实没有，我直接说：做不了。"
    # 未产出 step 事件（没假装调过），回喂行落转写
    assert not [e for e in events if e["type"] == "step_start"]
    row = next(m for m in loop.transcript if m.get("role") == "tool")
    assert "不在工具箱" in row["content"]


@pytest.mark.asyncio
async def test_native_denied_gate_feed_back(monkeypatch):
    """gate 拒绝：refusal 走叙述＋[denied] tool 行回喂（模型可改道或收口）。"""
    _fake_tool(monkeypatch)

    async def deny_gate(tool, args):
        return [{"type": "gate", "approved": False, "refusal": "作家没有授权这个操作。"}]

    client = FakeNativeClient(
        [
            ("", [_tc(0, "read_progress", {})]),
            ("好吧，不做了。", []),
        ]
    )
    loop = AgentLoop(
        client=client, system="sys", transcript=[], tool_ctx=None,
        config=LoopConfig(), gate_fn=deny_gate,
    )
    events = [e async for e in loop.run("hi")]
    assert any(e["type"] == "gate" for e in events)
    assert any(e["type"] == "narration" and e["text"] == "作家没有授权这个操作。" for e in events)
    row = next(m for m in loop.transcript if m.get("role") == "tool")
    assert row["content"].startswith("[denied]")
    assert loop.result.tool_calls == 0  # 被拒不计数


@pytest.mark.asyncio
async def test_native_gate_card_emitted_before_approval(monkeypatch):
    """授权卡先到、停车在后（2026-11-21 真机实锤回归）：gate_fn 是异步生成器时，
    permission_required 必须在等批复**之前**下发——批复端看到卡才可能批准。
    旧契约（等批复完才返回事件）会让本用例死等超时。"""
    import asyncio

    _fake_tool(monkeypatch)
    gate_id = "g-early"
    approved = asyncio.Event()

    async def stream_gate(tool, args):
        yield {"type": "permission_required", "gateId": gate_id, "preview": {}}
        await approved.wait()  # 消费端看到卡后才会置位
        yield {"type": "gate_result", "gateId": gate_id, "approved": True}

    client = FakeNativeClient(
        [
            ("", [_tc(0, "read_progress", {})]),
            ("批完了，办好了。", []),
        ]
    )
    loop = AgentLoop(
        client=client, system="sys", transcript=[], tool_ctx=None,
        config=LoopConfig(), gate_fn=stream_gate,
    )

    events: list[dict] = []

    async def drive():
        async for e in loop.run("hi"):
            events.append(e)
            if e["type"] == "permission_required":
                # 卡已送达：此刻才模拟作家点「允许」
                approved.set()

    await asyncio.wait_for(drive(), timeout=2)
    kinds = [e["type"] for e in events]
    assert "permission_required" in kinds
    assert kinds.index("step_end") > kinds.index("permission_required")
    assert loop.result.tool_calls == 1
    assert loop.result.final_reply == "批完了，办好了。"


@pytest.mark.asyncio
async def test_routing_force_overrides(monkeypatch):
    """env 强制路由（tasks 4.1）：ASSISTANT_HARNESS=native 把文本客户端抬进
    native；=text 把 native 客户端压回 text。"""
    monkeypatch.setenv("ASSISTANT_HARNESS", "native")
    client = _PlainClient()
    loop = AgentLoop(client=client, system="s", transcript=[], tool_ctx=None, config=LoopConfig())
    assert loop.harness == "native"
    monkeypatch.setenv("ASSISTANT_HARNESS", "text")
    native_client = FakeNativeClient([])
    loop2 = AgentLoop(client=native_client, system="s", transcript=[], tool_ctx=None, config=LoopConfig())
    assert loop2.harness == "text"


class _PlainClient:
    """无 supports_native_tools 的最小文本客户端（模拟旧 FakeClient 路由形态）。"""

    def supports_native_tools(self) -> bool:
        return False

    async def chat_stream(self, **kwargs):
        from ai_client import StreamEvent

        yield StreamEvent(text="好。", is_done=True, tokens=1, tokens_in=1)

    async def chat(self, **kwargs):
        return "摘要"


@pytest.mark.asyncio
async def test_native_wall_clock_tail(monkeypatch):
    """墙钟到点：native 分支同样以收尾话术结束＋run_end（纪律两模式同构）。"""
    _fake_tool(monkeypatch)

    async def slow_tool(ctx, name, args):
        import asyncio

        await asyncio.sleep(0.05)
        return ToolResult(ok=True, summary="慢结果")

    fake = Tool(name="read_progress", kind="read", description="读进度", fn=slow_tool)
    monkeypatch.setattr(loop_mod, "get_tool", lambda n: fake)
    monkeypatch.setattr(loop_mod, "run_tool", slow_tool)
    client = FakeNativeClient(
        [
            ("", [_tc(0, "read_progress", {"n": 1})]),
            ("", [_tc(1, "read_progress", {"n": 2})]),
            ("", [_tc(2, "read_progress", {"n": 3})]),
        ]
    )
    loop = AgentLoop(
        client=client, system="sys", transcript=[], tool_ctx=None,
        config=LoopConfig(wall_clock=0.08),
    )
    events = [e async for e in loop.run("hi")]
    texts = [e["text"] for e in events if e["type"] == "narration"]
    assert any("跑得太久" in t for t in texts)
    assert [e["type"] for e in events][-1] == "run_end"


@pytest.mark.asyncio
async def test_native_generator_exit_clean(monkeypatch):
    """消费端断开（aclose）：GeneratorExit 干净关闭，run_end 不发（断开态），
    已执行的工具行留转写（半截落库由调用方接管）。"""
    _fake_tool(monkeypatch)

    async def slow_tool(ctx, name, args):
        import asyncio

        await asyncio.sleep(0.03)
        return ToolResult(ok=True, summary="半截")

    fake = Tool(name="read_progress", kind="read", description="读进度", fn=slow_tool)
    monkeypatch.setattr(loop_mod, "get_tool", lambda n: fake)
    monkeypatch.setattr(loop_mod, "run_tool", slow_tool)
    client = FakeNativeClient(
        [
            ("", [_tc(0, "read_progress", {})]),
            ("", [_tc(1, "read_progress", {})]),
        ]
    )
    loop = AgentLoop(
        client=client, system="sys", transcript=[], tool_ctx=None, config=LoopConfig()
    )
    gen = loop.run("hi")
    got = []
    async for ev in gen:
        got.append(ev)
        if ev["type"] == "step_end":
            break  # 第一步完成后断开
    await gen.aclose()
    # 断开点＝step_end yield 挂起：assistant(tool_calls) 行已落转写（崩溃留轨迹）；
    # tool 结果行在 step_end 消费后才追加（与 text 分支断开语义一致，不在此断言）
    assert any(m.get("tool_calls") for m in loop.transcript)
    assert not any(e["type"] == "run_end" for e in got)


@pytest.mark.asyncio
async def test_native_compact_trigger_keeps_native_shapes(monkeypatch):
    """native 压缩触发：_maybe_compact 按 native 形态装配——tool_calls/tool 行
    进摘要 span（compact 的 _iter_tool_calls 原生认识），状态经 on_compaction
    持久化，收口不受影响。"""
    _fake_tool(monkeypatch)
    client = FakeNativeClient(
        [
            ("", [_tc(0, "read_progress", {})]),
            ("看完了，主线还稳。", []),
        ]
    )
    saved: list = []

    async def _save(st):
        saved.append(st)

    loop = AgentLoop(
        client=client, system="sys",
        transcript=[
            {"role": "user", "content": "之前的讨论：" + "背景" * 3000},
        ],
        tool_ctx=None, config=LoopConfig(),
        on_compaction=_save,
        context_window=2000,  # 极小窗口逼出压缩判定
    )
    events = [e async for e in loop.run("继续看进度")]
    assert saved, "压缩状态必须持久化"
    assert loop.compaction_state is saved[0]
    # 压缩后 native 循环照常走完：工具步＋自然收口（外发形态经 apply_to_outbound
    # 边界切割后仍合法——remap/边界护栏在 compact 模块自测）
    assert loop.result.tool_calls == 1
    kinds = [e["type"] for e in events]
    assert kinds.count("step_end") == 1
    assert kinds[-1] == "run_end"
    assert loop.result.final_reply == "看完了，主线还稳。"


@pytest.mark.asyncio
async def test_native_cancel_no_orphan_tool_calls(monkeypatch):
    """停止打断多工具步：未执行的剩余 tool_calls 必须补 tool-error 结果行——
    回喂形态不含孤儿（openai 校验链拒孤儿；openworker _interrupted_tool 同款语义）。"""
    import asyncio as _asyncio

    cancel_event = _asyncio.Event()

    async def fake_run_tool(ctx, name, args):
        if name == "read_progress":
            cancel_event.set()  # 第一个工具执行时作家点停止
        from assistant.tools import ToolResult

        return ToolResult(ok=True, summary="ok")

    fake = Tool(name="read_progress", kind="read", args_hint="{}", description="d", fn=fake_run_tool)
    monkeypatch.setattr(loop_mod, "get_tool", lambda n: fake if n == "read_progress" else None)
    monkeypatch.setattr(loop_mod, "run_tool", fake_run_tool)

    client = FakeNativeClient([
        ("先读进度和章纲。", [
            _tc(0, "read_progress", {}),
            _tc(1, "read_outline", {}),
        ]),
    ])
    loop = AgentLoop(
        client=client, system="sys", transcript=[], tool_ctx=None,
        config=LoopConfig(), cancel_event=cancel_event,
    )
    async for _e in loop.run("跑两个工具"):
        pass
    assert loop.result.interrupted is True
    # 转写回喂形态：assistant.tool_calls 的每个 id 都有配对的 role=tool 结果行
    calls = [t for t in loop.transcript if t.get("tool_calls")]
    results = [t for t in loop.transcript if t.get("role") == "tool"]
    call_ids = [c["id"] for row in calls for c in row["tool_calls"]]
    result_ids = [r["tool_call_id"] for r in results]
    assert set(call_ids) == set(result_ids), f"孤儿 tool_calls: {set(call_ids) - set(result_ids)}"
    assert any("已停止" in r["content"] for r in results)


@pytest.mark.asyncio
async def test_native_reasoning_echo_on_tool_history(monkeypatch):
    """c-agent-native-tool-history：DeepSeek 带 tools 时历史 assistant 行必须带
    reasoning_content（工具调用行＋最终收口行都带），否则真实端点 400。"""
    _fake_tool(monkeypatch)
    client = FakeNativeClient(
        [
            ("我先看进度。", [_tc(0, "read_progress", {})]),
            ("书还在第1章。", []),
        ],
        echo_reasoning=True,
    )
    loop = AgentLoop(
        client=client, system="sys", transcript=[], tool_ctx=None, config=LoopConfig()
    )
    _ = [e async for e in loop.run("看看进度")]

    # 第二步请求：assistant(tool_calls) 带 reasoning_content，tool 行带 tool_call_id
    sent = client.calls[1]["messages"]
    asst = next(m for m in sent if m.get("role") == "assistant" and m.get("tool_calls"))
    assert asst["reasoning_content"] == "嗯"
    assert asst["tool_calls"][0]["id"] == "call_0"
    tool_row = next(m for m in sent if m.get("role") == "tool")
    assert tool_row["tool_call_id"] == "call_0"

    # 最终收口行也带（下一轮带 tools 继续对话时要用）
    final = loop.transcript[-1]
    assert final["role"] == "assistant"
    assert final["reasoning_content"] == "嗯"


@pytest.mark.asyncio
async def test_native_reasoning_not_echoed_for_other_vendors(monkeypatch):
    """非 DeepSeek：工具历史字段照常保留，但不附加 reasoning_content（未知字段风险）。"""
    _fake_tool(monkeypatch)
    client = FakeNativeClient(
        [
            ("我先看进度。", [_tc(0, "read_progress", {})]),
            ("书还在第1章。", []),
        ],
        echo_reasoning=False,
    )
    loop = AgentLoop(
        client=client, system="sys", transcript=[], tool_ctx=None, config=LoopConfig()
    )
    _ = [e async for e in loop.run("看看进度")]

    sent = client.calls[1]["messages"]
    assert all("reasoning_content" not in m for m in sent)
    asst = next(m for m in sent if m.get("role") == "assistant" and m.get("tool_calls"))
    assert asst["tool_calls"][0]["id"] == "call_0"
    assert all("reasoning_content" not in row for row in loop.transcript)


@pytest.mark.asyncio
async def test_latest_reminder_in_native_window(monkeypatch):
    """c-agent-latest-reminder：native 窗口同样在最后一条 user 前带提醒。"""
    _fake_tool(monkeypatch)
    client = FakeNativeClient([("收口。", [])])
    loop = AgentLoop(
        client=client, system="sys", transcript=[], tool_ctx=None,
        config=LoopConfig(latest_reminder="2026-11-09,星期一,,App,中文"),
    )
    _ = [e async for e in loop.run("看看进度")]
    msgs = client.calls[0]["messages"]
    assert [m["role"] for m in msgs][-2:] == ["latest_reminder", "user"]
    assert msgs[-2]["content"] == "2026-11-09,星期一,,App,中文"


@pytest.mark.asyncio
async def test_update_plan_native_emits_plan_event(monkeypatch):
    """native 分支同样发 plan 事件（与 text 分支同构；review 实锤缺口）。"""
    from assistant.tools import ToolContext
    from assistant.tools_plan import _update_plan

    async def fake_run_tool(ctx, name, args):
        return await _update_plan(ctx, **args)

    fake = Tool(
        name="update_plan", kind="read", description="任务计划", fn=fake_run_tool
    )
    monkeypatch.setattr(
        loop_mod, "get_tool", lambda n: fake if n == "update_plan" else None
    )
    monkeypatch.setattr(loop_mod, "run_tool", fake_run_tool)

    client = FakeNativeClient(
        [
            (
                "先列个计划。",
                [
                    _tc(
                        0,
                        "update_plan",
                        {
                            "items": [
                                {"title": "主线前提", "status": "active"},
                                {"title": "主角陆沉"},
                            ]
                        },
                    )
                ],
            ),
            ("列好了。", []),
        ]
    )
    ctx = ToolContext(novel_id="n", root_path="", user_id="u")
    loop = AgentLoop(
        client=client, system="sys", transcript=[], tool_ctx=ctx, config=LoopConfig()
    )
    events = [e async for e in loop.run("三件事")]
    plans = [e for e in events if e["type"] == "plan"]
    assert len(plans) == 1
    assert len(plans[0]["plan"]["items"]) == 2
    run_end = next(e for e in events if e["type"] == "run_end")
    assert run_end["planIncomplete"] == 2
    # 收口安全网：active 降为 pending
    assert [i["status"] for i in run_end["plan"]["items"]] == ["pending", "pending"]


@pytest.mark.asyncio
async def test_native_text_tool_call_is_salvaged(monkeypatch):
    """native 端点把调用写成文本：salvage 成结构化调用执行，正文无标记。"""
    _fake_tool(monkeypatch)
    client = FakeNativeClient(
        [
            ('<tool_call>{"name":"read_progress","arguments":{}}</tool_call>', []),
            ("看完了。", []),
        ]
    )
    loop = AgentLoop(
        client=client, system="sys", transcript=[], tool_ctx=None, config=LoopConfig()
    )
    events = [e async for e in loop.run("看看进度")]
    narr = "".join(
        e.get("text", "") for e in events if e["type"] in ("narration", "narration_delta")
    )
    assert "tool_call" not in narr
    assert any(e["type"] == "step_start" for e in events)
    assert loop.result.final_reply == "看完了。"


@pytest.mark.asyncio
async def test_native_unparsed_tool_call_is_retriable_error(monkeypatch):
    """未能抢救的文本调用：可重试错误，不假完成、不入历史。"""
    _fake_tool(monkeypatch)
    client = FakeNativeClient(
        [('<tool_call>{"name":"nope","arguments":{}}</tool_call>', [])]
    )
    loop = AgentLoop(
        client=client, system="sys", transcript=[], tool_ctx=None, config=LoopConfig()
    )
    events = [e async for e in loop.run("看看")]
    err = next(e for e in events if e["type"] == "error")
    assert err.get("errorType") == "UnparsedToolCall"
    assert loop.result.final_reply == ""
    assistant_rows = [m.get("content") or "" for m in loop.transcript if m.get("role") == "assistant"]
    assert all("tool_call" not in c for c in assistant_rows)


@pytest.mark.asyncio
async def test_native_fenced_tool_syntax_is_explanation():
    """代码围栏里的工具语法是讲解，按正常回答收口。"""
    client = FakeNativeClient(
        [("Qwen 写法：\n```\n<tool_call><function=x></function></tool_call>\n```\n就这样。", [])]
    )
    loop = AgentLoop(
        client=client, system="sys", transcript=[], tool_ctx=None, config=LoopConfig()
    )
    events = [e async for e in loop.run("讲讲 qwen 的写法")]
    assert not any(e["type"] == "error" for e in events)
    assert "Qwen" in loop.result.final_reply


class _UnsupportedThenText:
    def __init__(self) -> None:
        self.calls = 0

    def supports_native_tools(self) -> bool:
        return True

    async def chat_stream(self, **kwargs):
        from ai_client import StreamEvent, ToolsUnsupportedError

        self.calls += 1
        if self.calls == 1:
            raise ToolsUnsupportedError("tools not supported")
        yield StreamEvent(
            text='{"action":"final","reply":"好。"}', is_done=True, tokens=1, tokens_in=1
        )

    async def chat(self, **kwargs):
        return "压缩摘要"


@pytest.mark.asyncio
async def test_tools_unsupported_switches_to_text_fallback():
    """端点拒 tools：loop 切线到文本提示词重试本轮，不把 400 抛给作家。"""
    client = _UnsupportedThenText()
    loop = AgentLoop(
        client=client,
        system="native-prompt",
        fallback_system="text-prompt",
        transcript=[],
        tool_ctx=None,
        config=LoopConfig(),
    )
    events = [e async for e in loop.run("看看")]
    assert loop.harness == "text"
    assert loop.system == "text-prompt"
    assert not any(e["type"] == "error" for e in events)
    assert loop.result.final_reply == "好。"


@pytest.mark.asyncio
async def test_tools_unsupported_fallback_keeps_prime_result(monkeypatch):
    """切文本兜底前 native prime 行要归一，不能让 tool 结果在窗口里丢掉。"""
    async def fake_run_tool(ctx, name, args):
        return ToolResult(ok=True, summary="prime-result")

    fake = Tool(
        name="read_progress",
        kind="read",
        description="读进度",
        fn=fake_run_tool,
        parameters={"type": "object", "properties": {}},
    )
    monkeypatch.setattr(
        loop_mod, "get_tool", lambda n: fake if n == "read_progress" else None
    )
    monkeypatch.setattr(loop_mod, "run_tool", fake_run_tool)
    loop = AgentLoop(
        client=_UnsupportedThenText(),
        system="native-prompt",
        fallback_system="text-prompt",
        transcript=[],
        tool_ctx=None,
        config=LoopConfig(),
    )
    _ = [
        e
        async for e in loop.run(
            "看看", prime={"tool": "read_progress", "args": {}}
        )
    ]
    assert any(
        m.get("role") == "user" and "[tool result] prime-result" in (m.get("content") or "")
        for m in loop.transcript
    )
    assert not any(m.get("role") == "tool" for m in loop.transcript)


@pytest.mark.asyncio
async def test_native_invalid_args_not_executed_then_retry_succeeds(monkeypatch):
    """工具参数不合 schema：不执行、发失败步、回喂示例；模型改对后再执行。"""
    executed = {"n": 0}

    async def fake_run_tool(ctx, name, args):
        executed["n"] += 1
        return ToolResult(ok=True, summary="ok")

    fake = Tool(
        name="read_progress", kind="read", description="读进度", fn=fake_run_tool,
        parameters={"type": "object", "properties": {}},
    )
    monkeypatch.setattr(loop_mod, "get_tool", lambda n: fake if n == "read_progress" else None)
    monkeypatch.setattr(loop_mod, "run_tool", fake_run_tool)

    client = FakeNativeClient(
        [
            ("", [_tc(0, "read_progress", {"bogus": 1})]),
            ("", [_tc(1, "read_progress", {})]),
            ("看完了。", []),
        ]
    )
    loop = AgentLoop(
        client=client, system="sys", transcript=[], tool_ctx=None, config=LoopConfig()
    )
    events = [e async for e in loop.run("看看")]
    assert executed["n"] == 1  # 坏参数那次没有执行
    failed = [e for e in events if e["type"] == "step_end" and e.get("ok") is False]
    assert failed and "参数不符合格式" in failed[0]["resultNote"]
    tool_rows = [m for m in loop.transcript if m.get("role") == "tool"]
    assert any("未知参数" in (m.get("content") or "") for m in tool_rows)
    assert loop.result.final_reply == "看完了。"


@pytest.mark.asyncio
async def test_native_truncated_args_json_reports_reason(monkeypatch):
    """输出被长度上限截断时，错误卡/回喂要写明「不是合法 JSON（收到 N 字）」。

    2026-12-14 真机实锤：draft_prose_plan 强要求回传 7000+ 字提示词，两次
    tokens_out=4096 截断，卡片只说「参数不符合格式」，作家/模型都看不出病因。
    """

    async def fake_run_tool(ctx, name, args):
        raise AssertionError("不应执行")

    fake = Tool(
        name="draft_prose_plan", kind="card", description="出方案卡",
        fn=fake_run_tool,
        parameters={
            "type": "object",
            "properties": {"chapter_ref": {"type": "string"}},
            "required": ["chapter_ref"],
        },
    )
    monkeypatch.setattr(
        loop_mod, "get_tool", lambda n: fake if n == "draft_prose_plan" else None
    )
    monkeypatch.setattr(loop_mod, "run_tool", fake_run_tool)

    truncated = _tc(0, "draft_prose_plan", {})
    truncated["arguments"] = None  # ai_providers 解析失败保留 args_raw
    truncated["args_raw"] = '{"chapter_ref": "vol-1-ch-1", "prompt": "很长的开头'
    client = FakeNativeClient([("出方案。", [truncated]), ("我先停一下。", [])])
    loop = AgentLoop(
        client=client, system="sys", transcript=[], tool_ctx=None, config=LoopConfig()
    )
    events = [_e async for _e in loop.run("重写这一章")]
    failed = [e for e in events if e["type"] == "step_end" and e.get("ok") is False]
    assert failed and "不是合法 JSON" in failed[0]["resultNote"]
    assert f"{len(truncated['args_raw'])} 字" in failed[0]["resultNote"]
    tool_rows = [m for m in loop.transcript if m.get("role") == "tool"]
    assert any("不是合法 JSON" in (m.get("content") or "") for m in tool_rows)


@pytest.mark.asyncio
async def test_native_valid_non_object_args_reports_not_object(monkeypatch):
    """合法 JSON 但非对象（[]/null/字符串）≠ 截断：不得误报「不是合法 JSON」。"""

    async def fake_run_tool(ctx, name, args):
        raise AssertionError("不应执行")

    fake = Tool(
        name="draft_prose_plan", kind="card", description="出方案卡",
        fn=fake_run_tool,
        parameters={
            "type": "object",
            "properties": {"chapter_ref": {"type": "string"}},
            "required": ["chapter_ref"],
        },
    )
    monkeypatch.setattr(
        loop_mod, "get_tool", lambda n: fake if n == "draft_prose_plan" else None
    )
    monkeypatch.setattr(loop_mod, "run_tool", fake_run_tool)

    for raw, parsed in (("[]", []), ("null", None), ('"x"', "x")):
        tc = _tc(0, "draft_prose_plan", {})
        tc["arguments"] = parsed
        tc["args_raw"] = raw
        client = FakeNativeClient([("出方案。", [tc]), ("我先停一下。", [])])
        loop = AgentLoop(
            client=client, system="sys", transcript=[], tool_ctx=None, config=LoopConfig()
        )
        events = [_e async for _e in loop.run("出方案")]
        failed = [e for e in events if e["type"] == "step_end" and e.get("ok") is False]
        assert failed and "不是 JSON 对象" in failed[0]["resultNote"], raw
        assert "不是合法 JSON" not in failed[0]["resultNote"], raw


@pytest.mark.asyncio
async def test_native_invalid_args_limit_turns_error(monkeypatch):
    async def fake_run_tool(ctx, name, args):
        raise AssertionError("不应执行")

    fake = Tool(
        name="read_progress", kind="read", description="读进度", fn=fake_run_tool,
        parameters={"type": "object", "properties": {}},
    )
    monkeypatch.setattr(loop_mod, "get_tool", lambda n: fake if n == "read_progress" else None)
    monkeypatch.setattr(loop_mod, "run_tool", fake_run_tool)

    bad = ("", [_tc(0, "read_progress", {"bogus": 1})])
    client = FakeNativeClient([bad, bad, bad])
    loop = AgentLoop(
        client=client, system="sys", transcript=[], tool_ctx=None, config=LoopConfig()
    )
    events = [e async for e in loop.run("看看")]
    err = next(e for e in events if e["type"] == "error")
    assert err.get("errorType") == "InvalidToolArgs"
    assert loop.result.final_reply == ""


@pytest.mark.asyncio
async def test_native_valid_call_with_leaked_text_is_sanitized(monkeypatch):
    """合法 tool_calls 与正文工具标记同时出现：正文只留标记前叙述，标记不上屏/入历史。"""
    _fake_tool(monkeypatch)
    client = FakeNativeClient(
        [
            (
                '先看一眼。\n<tool_call>{"name":"read_progress","arguments":{}}</tool_call>',
                [_tc(0, "read_progress", {})],
            ),
            ("看完了。", []),
        ]
    )
    loop = AgentLoop(
        client=client, system="sys", transcript=[], tool_ctx=None, config=LoopConfig()
    )
    events = [e async for e in loop.run("看看")]
    narr = "".join(
        e.get("text", "") for e in events if e["type"] in ("narration", "narration_delta")
    )
    assert "tool_call" not in narr
    assert "先看一眼。" in narr
    assistant_rows = [
        m.get("content") or "" for m in loop.transcript if m.get("role") == "assistant"
    ]
    assert all("tool_call" not in c for c in assistant_rows)
    assert loop.result.final_reply == "看完了。"


@pytest.mark.asyncio
async def test_arg_error_budget_stops_cross_tool_loop(monkeypatch):
    """全局参数错误预算：未到单工具上限也会被总闸拦（防止换工具继续烧）。"""
    async def fake_run_tool(ctx, name, args):
        raise AssertionError("不应执行")

    fake = Tool(
        name="read_progress", kind="read", description="读进度", fn=fake_run_tool,
        parameters={"type": "object", "properties": {}},
    )
    monkeypatch.setattr(loop_mod, "get_tool", lambda n: fake if n == "read_progress" else None)
    monkeypatch.setattr(loop_mod, "run_tool", fake_run_tool)
    monkeypatch.setattr(loop_mod, "ARG_ERROR_BUDGET", 1)

    bad = ("", [_tc(0, "read_progress", {"bogus": 1})])
    client = FakeNativeClient([bad, bad])
    loop = AgentLoop(
        client=client, system="sys", transcript=[], tool_ctx=None, config=LoopConfig()
    )
    events = [e async for e in loop.run("看看")]
    err = next(e for e in events if e["type"] == "error")
    assert err.get("errorType") == "InvalidToolArgs"
    assert loop.result.final_reply == ""
