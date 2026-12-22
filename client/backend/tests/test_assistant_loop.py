"""AgentLoop 契约测试（c-writing-agent 批A 1.5）。

假客户端（脚本化 StreamEvent 流）＋monkeypatch 工具表——覆盖：final 收口／
工具步（step 事件＋轨迹＋观察写回）／degraded 降级／未知工具按 final 降级／
步数耗尽收尾／compact 触发持久化。护栏常量在 loop 模块级，测试用 config 覆盖。
"""

import logging
import time

import pytest

import ai_client as ai_client_mod
from assistant import loop as loop_mod
from assistant.loop import AgentLoop, LoopConfig
from assistant.tools import Tool, ToolContext, ToolResult


class FakeClient:
    """脚本化客户端：chat_stream 按 step 序吐文本；chat 兜 compact 摘要。"""

    def __init__(self, step_outputs: list[str], summary: str = "压缩摘要"):
        self.step_outputs = list(step_outputs)
        self.summary = summary
        self.calls: list[dict] = []

    async def chat_stream(self, **kwargs):
        from ai_client import StreamEvent

        text = self.step_outputs.pop(0) if self.step_outputs else (
            '{"thought": "收口", "action": "final", "reply": "先到这里。"}'
        )
        self.calls.append({
            "messages": kwargs.get("messages"),
            "thinking": kwargs.get("thinking"),
            "max_tokens": kwargs.get("max_tokens"),
        })
        # 思考先行一步，正文一条事件交付
        yield StreamEvent(thinking="我在想……")
        yield StreamEvent(text=text, is_done=True, tokens=10, tokens_in=20)

    async def chat(self, **kwargs):
        self.calls.append({"compact": kwargs.get("messages")})
        return self.summary


def _final(text: str) -> str:
    import json

    return json.dumps(
        {"thought": "收口", "action": "final", "tool": "", "args": {}, "reply": text},
        ensure_ascii=False,
    )


def _tool(name: str, args: dict) -> str:
    import json

    return json.dumps(
        {"thought": "干一票", "action": "tool", "tool": name, "args": args, "reply": ""},
        ensure_ascii=False,
    )


@pytest.mark.asyncio
async def test_final_reply_path():
    client = FakeClient([_final("主线还差一句结局。")])
    loop = AgentLoop(
        client=client,
        system="sys",
        transcript=[{"role": "user", "content": "帮我看看主线"}],
        tool_ctx=None,
        config=LoopConfig(),
    )
    events = [e async for e in loop.run("帮我看看主线")]
    kinds = [e["type"] for e in events]
    assert kinds[0] == "run_start"
    assert "thinking" in kinds
    # 旧版单 JSON 输出（本测试的 fake 脚本）＝批次交付，无 delta（哨兵流式另钉）
    assert "narration_delta" not in kinds
    assert kinds[-1] == "run_end"
    assert loop.result.final_reply == "主线还差一句结局。"
    assert loop.result.degraded is False
    # 转写追加了 user 输入与 assistant 输出
    assert loop.transcript[0]["role"] == "user"
    assert loop.transcript[-1]["role"] == "assistant"


@pytest.mark.asyncio
async def test_thinking_override_reaches_chat_stream():
    """c-agent-thinking-bubbles：底栏深度思考开关要透传到模型调用。

    None＝沿用配置；enabled/disabled＝显式按次覆盖（压过 API 配置）。
    """
    for override in (None, {"type": "enabled"}, {"type": "disabled"}):
        client = FakeClient([_final("好。")])
        loop = AgentLoop(
            client=client,
            system="sys",
            transcript=[{"role": "user", "content": "说句话"}],
            tool_ctx=None,
            config=LoopConfig(thinking=override),
        )
        _ = [e async for e in loop.run("说句话")]
        assert client.calls[0]["thinking"] == override


@pytest.mark.asyncio
async def test_prime_and_model_steps_get_distinct_ids(monkeypatch):
    """prime 首步与模型第一步不得共用 stepId（c-agent-genre-pick 实锤）。

    read_genre_catalog 走 prime（step 1），模型紧接着 settings_genre_pick——旧实现
    两循环各自从 0 起，两个步骤都发 run-1，前端工具卡同 id 合并、目录步丢失。"""
    async def fake_run_tool(ctx, name, args):
        return ToolResult(ok=True, summary=f"{name} 完成")

    tools = {
        "read_genre_catalog": Tool(
            name="read_genre_catalog", kind="read", args_hint="{}",
            description="读目录", fn=fake_run_tool,
        ),
        "settings_genre_pick": Tool(
            name="settings_genre_pick", kind="card", args_hint="{}",
            description="出卡", fn=fake_run_tool,
        ),
    }
    monkeypatch.setattr(loop_mod, "get_tool", lambda n: tools.get(n))
    monkeypatch.setattr(loop_mod, "run_tool", fake_run_tool)

    client = FakeClient(
        [_tool("settings_genre_pick", {"theme": "都市"}), _final("卡出好了。")]
    )
    loop = AgentLoop(
        client=client, system="sys", transcript=[], tool_ctx=None,
        config=LoopConfig(),
    )
    events = [
        e async for e in loop.run(
            "根据标题帮我选定题材",
            prime={"tool": "read_genre_catalog", "args": {}},
        )
    ]
    starts = [e for e in events if e["type"] == "step_start"]
    assert [e["tool"] for e in starts] == ["read_genre_catalog", "settings_genre_pick"]
    assert len({e["stepId"] for e in starts}) == 2
    # prime 1 ＋ 工具步 2 ＋ 收口 3（步数按模型轮次，不按工具数）
    assert loop.result.steps == 3


@pytest.mark.asyncio
async def test_tool_step_path_with_trace_and_observation(monkeypatch):
    async def fake_run_tool(ctx, name, args):
        assert name == "read_progress"
        return ToolResult(ok=True, summary="frontier 章：第1章（待写）")

    fake = Tool(
        name="read_progress", kind="read", args_hint="{}", description="读进度",
        fn=fake_run_tool,
    )
    monkeypatch.setattr(loop_mod, "get_tool", lambda n: fake if n == "read_progress" else None)
    monkeypatch.setattr(loop_mod, "run_tool", fake_run_tool)

    client = FakeClient([_tool("read_progress", {}), _final("书还在第1章待写。")])
    loop = AgentLoop(
        client=client,
        system="sys",
        transcript=[],
        tool_ctx=None,
        config=LoopConfig(),
    )
    events = [e async for e in loop.run("写到哪了？")]
    kinds = [e["type"] for e in events]
    assert "step_start" in kinds and "step_end" in kinds
    step_end = next(e for e in events if e["type"] == "step_end")
    assert step_end["tool"] == "read_progress"
    assert "第1章" in step_end["resultNote"]
    assert loop.result.trace == [
        {"tool": "read_progress", "ok": True, "note": "frontier 章：第1章（待写）"}
    ]
    # 观察行进转写（tool result 观察行）
    assert any(m["role"] == "user" and m["content"].startswith("[tool result]") for m in loop.transcript)
    # assistant 行带 _tool 元数据（compact 机械抽取用）
    assert any(m.get("_tool", {}).get("name") == "read_progress" for m in loop.transcript)
    assert loop.result.final_reply == "书还在第1章待写。"


@pytest.mark.asyncio
async def test_tool_step_narration_event_for_persistence(monkeypatch):
    """工具步叙述补整段 narration（c-agent-narration-persist）：text harness 的
    正文只走 narration_delta 流式直出，旧路径不补整段——reply_parts 收不到，
    收尾/中断定稿时这段文字从会话里丢失（2026-11-21 真机实锤）。"""
    import json

    async def fake_run_tool(ctx, name, args):
        return ToolResult(ok=True, summary="（主线还没有内容）")

    fake = Tool(
        name="read_progress", kind="read", args_hint="{}", description="读进度",
        fn=fake_run_tool,
    )
    monkeypatch.setattr(loop_mod, "get_tool", lambda n: fake if n == "read_progress" else None)
    monkeypatch.setattr(loop_mod, "run_tool", fake_run_tool)

    tool_out = "我先看一眼设定。\n===ACT===\n" + json.dumps(
        {"action": "tool", "tool": "read_progress", "args": {}}, ensure_ascii=False
    )
    client = FakeClient([tool_out, _final("看完了，设定是空的。")])
    loop = AgentLoop(
        client=client, system="sys", transcript=[], tool_ctx=None, config=LoopConfig()
    )
    events = [e async for e in loop.run("看看设定")]
    narrs = [e for e in events if e["type"] == "narration" and e["text"] == "我先看一眼设定。"]
    assert len(narrs) == 1, events
    # 叙述在工具步之前（落盘 reply_parts 的顺序与界面一致）
    idx = events.index(narrs[0])
    assert any(e["type"] == "step_start" for e in events[idx + 1 :])


@pytest.mark.asyncio
async def test_tool_step_narration_skips_frozen_raw_json(monkeypatch):
    """混排输出（正文后裸协议 JSON 再哨兵）：工具步叙述入账只取已流的干净
    前缀——冻结区的裸 JSON SHALL NOT 借这条路上屏/入库（2026-11-16 红线）。"""
    import json

    async def fake_run_tool(ctx, name, args):
        return ToolResult(ok=True, summary="ok")

    fake = Tool(
        name="read_progress", kind="read", args_hint="{}", description="读进度",
        fn=fake_run_tool,
    )
    monkeypatch.setattr(loop_mod, "get_tool", lambda n: fake if n == "read_progress" else None)
    monkeypatch.setattr(loop_mod, "run_tool", fake_run_tool)

    tool_out = (
        '我先看一眼。\n{"action": "draft_arc", "tool": "", "args": {}}\n'
        "===ACT===\n"
        + json.dumps({"action": "tool", "tool": "read_progress", "args": {}}, ensure_ascii=False)
    )
    client = FakeClient([tool_out, _final("看完了。")])
    loop = AgentLoop(
        client=client, system="sys", transcript=[], tool_ctx=None, config=LoopConfig()
    )
    events = [e async for e in loop.run("看看设定")]
    narr_texts = [e["text"] for e in events if e["type"] == "narration"]
    assert "我先看一眼。" in narr_texts
    assert all('"action"' not in t for t in narr_texts), narr_texts


@pytest.mark.asyncio
async def test_unknown_tool_falls_back_to_final():
    client = FakeClient([_tool("nuke_everything", {})])
    loop = AgentLoop(
        client=client,
        system="sys",
        transcript=[],
        tool_ctx=None,
        config=LoopConfig(),
    )
    events = [e async for e in loop.run("炸了它")]
    # 工具箱里没有 → 按收口降级，不假装调过
    assert not any(e["type"] == "step_start" for e in events)
    assert loop.result.tool_calls == 0
    assert loop.result.final_reply  # 有收口话术


@pytest.mark.asyncio
async def test_plain_text_finalizes_without_retry(monkeypatch):
    """v2 语义：无哨兵非 JSON＝模型直接回答，整段按 final 交付（不重试、
    不包降级外壳）；degraded 遥测标记协议未服从。"""
    client = FakeClient(["这不是JSON，是闲聊。"])
    loop = AgentLoop(
        client=client,
        system="sys",
        transcript=[],
        tool_ctx=None,
        config=LoopConfig(),
    )
    events = [e async for e in loop.run("随便说点什么")]
    assert loop.result.degraded is True
    assert loop.result.final_reply == "这不是JSON，是闲聊。"
    assert any(e["type"] == "narration" for e in events)
    # 纯文本即收口——纠错重试不再触发（一次模型调用）
    assert len(client.calls) == 1


@pytest.mark.asyncio
async def test_degraded_after_retry(monkeypatch):
    """坏输出重试链仍在：哨兵＋烂尾部且无正文（真协议服从失败）→ 纠错重试
    一次，仍坏 → degraded 收口。"""
    bad = "===ACT===\n不是json"
    client = FakeClient([bad, "还是坏输出"])
    loop = AgentLoop(
        client=client,
        system="sys",
        transcript=[],
        tool_ctx=None,
        config=LoopConfig(),
    )
    events = [e async for e in loop.run("随便说点什么")]
    assert loop.result.degraded is True
    assert any(e["type"] == "narration" for e in events)
    # 纠错 nudge 进过转写（两次模型调用）
    assert len(client.calls) == 2


@pytest.mark.asyncio
async def test_wall_clock_tail(monkeypatch):
    """boss 拍板 2026-11-15：SHALL NOT 设步数/工具次数上限——护栏只剩墙钟
    （到点明确收尾话术、已产出卡保留）＋作家停止钮。"""
    async def fake_run_tool(ctx, name, args):
        import asyncio as _asyncio

        await _asyncio.sleep(0.01)  # 每步 10ms——墙钟必然在脚本耗尽前截停
        return ToolResult(ok=True, summary="ok")

    fake = Tool(name="read_progress", kind="read", args_hint="{}", description="读进度", fn=fake_run_tool)
    monkeypatch.setattr(loop_mod, "get_tool", lambda n: fake)
    monkeypatch.setattr(loop_mod, "run_tool", fake_run_tool)

    # 异参序列（去重守卫会拦同参连调——墙钟用例要每步真执行，每步 10ms×200）
    client = FakeClient([_tool("read_progress", {"n": i}) for i in range(200)])
    loop = AgentLoop(
        client=client,
        system="sys",
        transcript=[],
        tool_ctx=None,
        config=LoopConfig(wall_clock=0.15),
    )
    events = [e async for e in loop.run("一直读下去")]
    tail = next(e for e in events if e["type"] == "narration" and "跑得太久" in e.get("text", ""))
    assert tail
    assert loop.result.steps > 3  # 不设步数上限——步数只到墙钟为止
    assert kinds_last(events) == "run_end"


def kinds_last(events):
    return events[-1]["type"]


@pytest.mark.asyncio
async def test_generator_close_is_clean():
    """消费端中途断开（aclose，review 判例 2026-11-14）：finally 不得在
    GeneratorExit 期间再 yield（否则 RuntimeError ignored-GeneratorExit）。"""
    client = FakeClient([_final("好。")])
    loop = AgentLoop(
        client=client,
        system="sys",
        transcript=[],
        tool_ctx=None,
        config=LoopConfig(),
    )
    agen = loop.run("读到一半就关")
    first = await agen.asend(None)
    assert first["type"] == "run_start"
    # 主动关闭——修复前此处抛 RuntimeError("async generator ignored GeneratorExit")
    await agen.aclose()

@pytest.mark.asyncio
async def test_step_end_carries_api_calls(monkeypatch):
    """boss 拍板 2026-11-15：反馈流像 coding agent——本步内的模型 API 调用
    （归集器记录）随 step_end.apiCalls 全量可见；读类无模型调用则不带。"""
    async def fake_run_tool(ctx, name, args):
        # 工具核心不自行 begin/drain——loop 已 begin，同任务内 _log_call 自归集
        class _C:
            logger = logging.getLogger("t")
            _base_url = "https://e.com/v1"

        ai_client_mod.AIClient._log_call(
            _C(), "draft_expand", "glm-5.3", time.perf_counter(), tokens_in=9, tokens_out=4
        )
        from assistant.tools import ToolResult

        return ToolResult(ok=True, summary="出卡")

    fake = Tool(name="draft_volume_expand", kind="card", args_hint="{}", description="d", fn=fake_run_tool)
    monkeypatch.setattr(loop_mod, "get_tool", lambda n: fake)
    monkeypatch.setattr(loop_mod, "run_tool", fake_run_tool)

    client = FakeClient([_tool("draft_volume_expand", {}), _final("好")])
    loop = AgentLoop(client=client, system="sys", transcript=[], tool_ctx=None, config=LoopConfig())
    events = [e async for e in loop.run("铺一下")]

    step_end = next(e for e in events if e["type"] == "step_end")
    calls = step_end.get("apiCalls")
    assert calls and calls[0]["op"] == "draft_expand" and calls[0]["ok"] is True
    assert calls[0]["tokens_in"] == 9 and calls[0]["tokens_out"] == 4



# ── 哨兵分节流式（c-agent-chat-memory 批2） ─────────────────────────


class _ChunkedClient:
    """逐小片吐文本的假客户端（模拟 token 级流）。"""

    def __init__(self, full: str, chunk: int = 3):
        self._full = full
        self._chunk = chunk
        self.calls = 0

    async def chat_stream(self, **kwargs):
        from ai_client import StreamEvent

        s = self._full
        for i in range(0, len(s), self._chunk):
            yield StreamEvent(text=s[i : i + self._chunk])
        yield StreamEvent(text="", is_done=True, tokens=10, tokens_in=20)

    async def chat(self, **kwargs):
        return "压缩摘要"


@pytest.mark.asyncio
async def test_sentinel_streaming_deltas_are_narration_only():
    """哨兵前逐片直通；哨兵与动作 JSON 永不出现在任何 narration_delta。"""
    full = (
        "我先讲两句给你听。\n第二行也在流式。\n"
        "===ACT===\n"
        '{"action": "final"}'
    )
    loop = AgentLoop(
        client=_ChunkedClient(full),
        system="sys",
        transcript=[{"role": "user", "content": "答我"}],
        tool_ctx=None,
        config=LoopConfig(),
    )
    deltas = []
    async for e in loop.run("答我"):
        if e["type"] == "narration_delta":
            deltas.append(e["text"])
    joined = "".join(deltas)
    assert "===ACT===" not in joined
    assert '"action"' not in joined
    assert joined.startswith("我先讲两句给你听。")


@pytest.mark.asyncio
async def test_legacy_pure_json_leaks_nothing_as_delta():
    """旧版纯 JSON 输出（提示词包未升级）：一字 delta 不漏（批次交付同旧口径）。"""
    import json as _json

    full = _json.dumps(
        {"thought": "收口", "action": "final", "reply": "旧协议整段交付。"},
        ensure_ascii=False,
    )
    loop = AgentLoop(
        client=_ChunkedClient(full),
        system="sys",
        transcript=[{"role": "user", "content": "答我"}],
        tool_ctx=None,
        config=LoopConfig(),
    )
    deltas = []
    async for e in loop.run("答我"):
        if e["type"] == "narration_delta":
            deltas.append(e["text"])
    assert deltas == []
    assert loop.result.final_reply == "旧协议整段交付。"


class _InfiniteStreamClient:
    """永不收口的流式假客户端（取消语义测试用）。"""

    def __init__(self) -> None:
        self.chunks = 0

    async def chat_stream(self, **kwargs):
        from ai_client import StreamEvent

        while True:
            self.chunks += 1
            yield StreamEvent(text=f"第{self.chunks}片。")
            await __import__("asyncio").sleep(0.01)

    async def chat(self, **kwargs):
        return "压缩摘要"


@pytest.mark.asyncio
async def test_cancel_event_stops_run_mid_stream():
    """停止/打断协同取消：事件置位后循环在最近 chunk 检查点收口——
    收口话术照发、interrupted 标记为真、run_end 正常落（已产出保留）。"""
    import asyncio as _asyncio

    cancel_event = _asyncio.Event()
    client = _InfiniteStreamClient()
    loop = AgentLoop(
        client=client,
        system="sys",
        transcript=[{"role": "user", "content": "一直说下去"}],
        tool_ctx=None,
        config=LoopConfig(),
        cancel_event=cancel_event,
    )
    kinds: list[str] = []
    async for e in loop.run("一直说下去"):
        kinds.append(e["type"])
        if client.chunks >= 3:
            cancel_event.set()
    assert "narration" in kinds
    assert kinds[-1] == "run_end"
    assert loop.result.interrupted is True
    assert client.chunks < 50  # 没有跑飞


@pytest.mark.asyncio
async def test_no_cancel_event_runs_normally():
    """未置位取消＝行为与旧口径一致（final 收口、interrupted 恒 False）。"""
    loop = AgentLoop(
        client=FakeClient([_final("正常收口。")]),
        system="sys",
        transcript=[{"role": "user", "content": "答我"}],
        tool_ctx=None,
        config=LoopConfig(),
    )
    async for _ in loop.run("答我"):
        pass
    assert loop.result.interrupted is False
    assert loop.result.final_reply == "正常收口。"


class _SlowFirstChunkClient:
    """首 chunk 前长等待（慢 TTFB 桩——停止必须打断等待本身）。"""

    def __init__(self) -> None:
        self.chunks = 0

    async def chat_stream(self, **kwargs):
        import asyncio as _a

        from ai_client import StreamEvent

        await _a.sleep(3)  # 慢桩窗口
        self.chunks += 1
        yield StreamEvent(text="第一片。")
        while True:
            self.chunks += 1
            yield StreamEvent(text="后续片。")
            await _a.sleep(0.01)

    async def chat(self, **kwargs):
        return "压缩摘要"


@pytest.mark.asyncio
async def test_cancel_interrupts_slow_ttfb_wait():
    """停止打断「等模型首 chunk」的等待本身——3s 慢桩窗口内收口（<1.5s）。"""
    import asyncio as _asyncio2
    import time as _time

    cancel_event = _asyncio2.Event()
    loop = AgentLoop(
        client=_SlowFirstChunkClient(),
        system="sys",
        transcript=[{"role": "user", "content": "慢慢来"}],
        tool_ctx=None,
        config=LoopConfig(),
        cancel_event=cancel_event,
    )
    t0 = _time.monotonic()
    kinds: list[str] = []
    async for e in loop.run("慢慢来"):
        kinds.append(e["type"])
        if not cancel_event.is_set():
            cancel_event.set()  # 首个事件（run_start）后立即停止
    elapsed = _time.monotonic() - t0
    assert elapsed < 1.5, f"停止未打断慢等待（{elapsed:.2f}s）"
    assert "narration" in kinds
    assert loop.result.interrupted is True


@pytest.mark.asyncio
async def test_final_streamed_tail_completion_delta():
    """收口尾巴补发（c-agent-narration-tail-loss）：stream_slice 在 `{` 冻结，
    扣尾窗不进 delta；收口时未流部分 MUST 补发 delta——否则 dock（seenDelta
    去重吞整段 narration）显示缺尾（实锤：存档完整、界面缺尾 8 字）。"""
    narration = (
        "就一个卡点：第 7 章到底算完了没。正文 4,199 字、未归档。"
        "示例含 { 花括号冻结点，尾巴你说走哪条，我跟着动。"
    )
    full = narration + "\n===ACT===\n" + _final(narration)
    client = FakeClient([full])
    loop = AgentLoop(
        client=client,
        system="sys",
        transcript=[{"role": "user", "content": "现在我要做什么"}],
        tool_ctx=None,
        config=LoopConfig(),
    )
    events = [e async for e in loop.run("现在我要做什么")]
    deltas = "".join(e["text"] for e in events if e["type"] == "narration_delta")
    narrations = [e["text"] for e in events if e["type"] == "narration"]
    # 冻结点在叙述体内的 `{`——流式 delta 停在冻结点；收口补发未流尾巴到整段
    assert deltas == narration, f"delta 拼接应等于完整叙述：{deltas!r}"
    # 整段 narration 事件照发（协议兼容；dock 去重口径不变）
    assert narration in narrations
    assert loop.result.final_reply == narration


@pytest.mark.asyncio
async def test_latest_reminder_inserted_before_current_user():
    """c-agent-latest-reminder：文本协议窗口最后一条 user 前带提醒。"""
    client = FakeClient([_final("好。")])
    loop = AgentLoop(
        client=client,
        system="sys",
        transcript=[{"role": "user", "content": "旧问题"}],
        tool_ctx=None,
        config=LoopConfig(latest_reminder="2026-11-09,星期一,,App,中文"),
    )
    _ = [e async for e in loop.run("新问题")]
    msgs = client.calls[0]["messages"]
    assert [m["role"] for m in msgs][-2:] == ["latest_reminder", "user"]
    assert msgs[-2]["content"] == "2026-11-09,星期一,,App,中文"
    assert msgs[-1]["content"] == "新问题"


# ── 协议硬化（c-agent-action-contract）─────────────────────────────


def test_retry_nudge_has_example_and_dsml_ban():
    """纠错重试要带可照抄的 JSON 形状与禁原生标记——散文缩写不算示例。"""
    import json

    nudge = loop_mod._RETRY_NUDGE
    tool_obj = '{"action": "tool", "tool": "read_settings", "args": {"area": "premise"}}'
    final_obj = '{"action": "final", "tool": "", "args": {}}'
    assert "===ACT===" in nudge
    assert "read_settings" in nudge
    assert "DSML" in nudge
    assert tool_obj in nudge
    assert final_obj in nudge
    assert json.loads(tool_obj)["action"] == "tool"
    assert json.loads(final_obj)["action"] == "final"


@pytest.mark.asyncio
async def test_protocol_error_retries_once_then_final():
    """无哨兵裸片段 → protocol_error 重试一次；坏原文不入转写。"""
    bad = '"action": "write_prose", "tool": "", "args": {}}'
    client = FakeClient([bad, _final("主线草稿已经出好了。")])
    loop = AgentLoop(
        client=client,
        system="sys",
        transcript=[{"role": "user", "content": "三件事"}],
        tool_ctx=None,
        config=LoopConfig(),
    )
    events = [e async for e in loop.run("三件事")]
    assert len(client.calls) == 2
    assert loop.result.final_reply == "主线草稿已经出好了。"
    narrations = "".join(e["text"] for e in events if e["type"] == "narration")
    assert '"action"' not in narrations
    assistant_rows = [m["content"] for m in loop.transcript if m["role"] == "assistant"]
    assert all('"action"' not in c for c in assistant_rows)


@pytest.mark.asyncio
async def test_protocol_error_after_retry_delivers_cleaned_narration():
    bad = '抱歉，那行格式错了。\n"action": "write_prose", "tool": "", "args": {}}'
    client = FakeClient([bad, bad])
    loop = AgentLoop(
        client=client,
        system="sys",
        transcript=[{"role": "user", "content": "三件事"}],
        tool_ctx=None,
        config=LoopConfig(),
    )
    events = [e async for e in loop.run("三件事")]
    assert len(client.calls) == 2
    assert loop.result.final_reply == "抱歉，那行格式错了。"
    narrations = "".join(e["text"] for e in events if e["type"] == "narration")
    assert '"action"' not in narrations
    assert loop.result.degraded is True


@pytest.mark.asyncio
async def test_protocol_error_without_narration_uses_failure_copy():
    bad = '"action": "write_prose", "args": {}}'
    client = FakeClient([bad, bad])
    loop = AgentLoop(
        client=client,
        system="sys",
        transcript=[],
        tool_ctx=None,
        config=LoopConfig(),
    )
    events = [e async for e in loop.run("三件事")]
    assert loop.result.final_reply == loop_mod._PROTOCOL_FAIL_REPLY
    assert any(e.get("text") == loop_mod._PROTOCOL_FAIL_REPLY for e in events if e["type"] == "narration")


@pytest.mark.asyncio
async def test_empty_final_retries_once_instead_of_completing_blank():
    client = FakeClient(['{"thought": "收口", "action": "final", "reply": ""}', _final("实际回答。")])
    loop = AgentLoop(
        client=client,
        system="sys",
        transcript=[{"role": "user", "content": "主线这页现在填了什么？"}],
        tool_ctx=None,
        config=LoopConfig(),
    )
    events = [e async for e in loop.run("主线这页现在填了什么？")]
    assert len(client.calls) == 2
    assert loop.result.final_reply == "实际回答。"
    assert any(e["type"] == "narration" and e["text"] == "实际回答。" for e in events)


@pytest.mark.asyncio
async def test_empty_final_twice_never_completes_as_blank():
    client = FakeClient(['{"action": "final"}', '{"action": "final"}'])
    loop = AgentLoop(
        client=client,
        system="sys",
        transcript=[{"role": "user", "content": "主线这页现在填了什么？"}],
        tool_ctx=None,
        config=LoopConfig(),
    )
    events = [e async for e in loop.run("主线这页现在填了什么？")]
    assert len(client.calls) == 2
    assert loop.result.final_reply == loop_mod._PROTOCOL_FAIL_REPLY
    assert loop.result.degraded is True
    assert any(e["type"] == "narration" and e.get("text") for e in events)


@pytest.mark.asyncio
async def test_action_slot_tool_name_repairs_and_executes(monkeypatch):
    async def fake_run_tool(ctx, name, args):
        assert name == "draft_arc"
        return ToolResult(ok=True, summary="主线草稿已出（还没写进书里）。")

    fake = Tool(
        name="draft_arc", kind="card", args_hint="{}", description="起草主线",
        fn=fake_run_tool,
    )
    monkeypatch.setattr(loop_mod, "get_tool", lambda n: fake if n == "draft_arc" else None)
    monkeypatch.setattr(loop_mod, "run_tool", fake_run_tool)

    client = FakeClient([
        '{"action": "draft_arc", "args": {"action": "draft", "input": "素材"}}',
        _final("草稿在卡上了。"),
    ])
    loop = AgentLoop(
        client=client,
        system="sys",
        transcript=[],
        tool_ctx=None,
        config=LoopConfig(),
    )
    events = [e async for e in loop.run("起草主线")]
    assert "step_start" in [e["type"] for e in events]
    assert loop.result.steps >= 1
    assert loop.result.final_reply == "草稿在卡上了。"


# ── 计划对象（c-agent-action-contract）────────────────────────────


@pytest.mark.asyncio
async def test_update_plan_emits_plan_event_and_run_end(monkeypatch):
    """计划步发 plan 事件；run_end 带未完成计数；残留 active 收口降为 pending。"""
    from assistant.tools_plan import _update_plan

    async def fake_run_tool(ctx, name, args):
        assert name == "update_plan"
        return await _update_plan(ctx, **args)

    fake = Tool(
        name="update_plan", kind="read", args_hint="{}", description="任务计划",
        fn=fake_run_tool,
    )
    monkeypatch.setattr(loop_mod, "get_tool", lambda n: fake if n == "update_plan" else None)
    monkeypatch.setattr(loop_mod, "run_tool", fake_run_tool)

    ctx = ToolContext(novel_id="n", root_path="", user_id="u")
    client = FakeClient([
        _tool("update_plan", {
            "items": [
                {"title": "主线前提", "status": "done"},
                {"title": "主角陆沉", "status": "active"},
                {"title": "卷一开头", "status": "pending"},
            ],
        }),
        _final("两件做完了，卷一开头是正文，去正文页写。"),
    ])
    loop = AgentLoop(
        client=client, system="sys", transcript=[], tool_ctx=ctx,
        config=LoopConfig(),
    )
    events = [e async for e in loop.run("三件事")]
    plan_events = [e for e in events if e["type"] == "plan"]
    assert len(plan_events) == 1
    assert [i["status"] for i in plan_events[0]["plan"]["items"]] == [
        "done", "active", "pending",
    ]
    run_end = next(e for e in events if e["type"] == "run_end")
    assert run_end["planIncomplete"] == 2
    # 正常收口：残留 active 降为 pending（不永远卡在做）
    assert [i["status"] for i in run_end["plan"]["items"]] == [
        "done", "pending", "pending",
    ]
    assert loop.result.plan == run_end["plan"]


@pytest.mark.asyncio
async def test_update_plan_merge_by_title(monkeypatch):
    from assistant.tools_plan import _update_plan

    async def fake_run_tool(ctx, name, args):
        return await _update_plan(ctx, **args)

    fake = Tool(
        name="update_plan", kind="read", args_hint="{}", description="任务计划",
        fn=fake_run_tool,
    )
    monkeypatch.setattr(loop_mod, "get_tool", lambda n: fake if n == "update_plan" else None)
    monkeypatch.setattr(loop_mod, "run_tool", fake_run_tool)

    ctx = ToolContext(novel_id="n", root_path="", user_id="u")
    client = FakeClient([
        _tool("update_plan", {"items": [{"title": "主线前提"}, {"title": "主角陆沉"}]}),
        _tool("update_plan", {"items": [{"title": "主线前提", "status": "done"}]}),
        _final("第一件做完了。"),
    ])
    loop = AgentLoop(
        client=client, system="sys", transcript=[], tool_ctx=ctx,
        config=LoopConfig(),
    )
    events = [e async for e in loop.run("两件事")]
    plans = [e["plan"] for e in events if e["type"] == "plan"]
    assert len(plans) == 2
    assert len(plans[-1]["items"]) == 2
    assert plans[-1]["items"][0]["status"] == "done"
    assert plans[-1]["items"][1]["status"] == "pending"


def test_finalize_plan_error_marks_active_failed():
    plan = {"items": [{"title": "a", "status": "active"}, {"title": "b", "status": "done"}]}
    out = loop_mod._finalize_plan(plan, failed=True)
    assert out["items"][0]["status"] == "failed"
    assert out["items"][1]["status"] == "done"
    assert loop_mod._finalize_plan(None, failed=True) is None


# ── DSML 原生调用（DeepSeek v4.1 文本协议回退）────────────────────


@pytest.mark.asyncio
async def test_dsml_tool_call_executes_and_never_leaks_markup(monkeypatch):
    """真机 2026-12-03：deepseek-flash 不走 ===ACT===，吐 DSML 原生标记——
    抢救成工具动作执行；原文不得上屏、不得进转写（下一轮会被当范本）。"""

    async def fake_run_tool(ctx, name, args):
        assert name == "read_page_fields"
        return ToolResult(ok=True, summary="当前设定页：世界（已保存值）")

    fake = Tool(
        name="read_page_fields", kind="read", args_hint="{}", description="读字段",
        fn=fake_run_tool,
    )
    monkeypatch.setattr(
        loop_mod, "get_tool", lambda n: fake if n == "read_page_fields" else None
    )
    monkeypatch.setattr(loop_mod, "run_tool", fake_run_tool)

    dsml = (
        "先看这页现值。\n\n"
        "<｜｜DSML｜｜ calls>\n"
        '<｜｜DSML｜｜ invoke name="read_page_fields">\n\n'
        "</｜｜DSML｜｜ invoke>\n"
        "</｜｜DSML｜｜ calls>"
    )
    client = FakeClient([dsml, _final("铁律格空着，我起一稿。")])
    loop = AgentLoop(
        client=client, system="sys", transcript=[], tool_ctx=None, config=LoopConfig()
    )
    events = [e async for e in loop.run("世界的铁律呢")]
    texts = [
        e.get("text", "")
        for e in events
        if e["type"] in ("narration", "narration_delta")
    ]
    assert all("DSML" not in t for t in texts), texts
    assert any(e["type"] == "step_start" for e in events)
    assert loop.result.final_reply == "铁律格空着，我起一稿。"
    assistant_rows = [m["content"] for m in loop.transcript if m["role"] == "assistant"]
    assert all("DSML" not in (c or "") for c in assistant_rows), assistant_rows
    # 历史规范成文本协议形态（模型下一轮看到的仍是 ===ACT=== 契约）
    assert any("===ACT===" in (c or "") for c in assistant_rows)


@pytest.mark.asyncio
async def test_dsml_without_invoke_retries_then_final_never_leaks():
    bad = "我先看看。\n<｜｜DSML｜｜ calls>\n</｜｜DSML｜｜ calls>"
    client = FakeClient([bad, _final("看完了。")])
    loop = AgentLoop(
        client=client, system="sys", transcript=[], tool_ctx=None, config=LoopConfig()
    )
    events = [e async for e in loop.run("看看设定")]
    assert len(client.calls) == 2
    narrations = "".join(e["text"] for e in events if e["type"] == "narration")
    assert "DSML" not in narrations
    assert loop.result.final_reply == "看完了。"
    assistant_rows = [m["content"] for m in loop.transcript if m["role"] == "assistant"]
    assert all("DSML" not in (c or "") for c in assistant_rows), assistant_rows


@pytest.mark.asyncio
async def test_text_invalid_args_not_executed_then_retry_succeeds(monkeypatch):
    """文本协议同样走工具契约：坏参数不执行、发失败步、回喂示例后重试。"""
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

    client = FakeClient(
        [
            _tool("read_progress", {"bogus": 1}),
            _tool("read_progress", {}),
            _final("看完了。"),
        ]
    )
    loop = AgentLoop(
        client=client, system="sys", transcript=[], tool_ctx=None, config=LoopConfig()
    )
    events = [e async for e in loop.run("看看")]
    assert executed["n"] == 1  # 坏参数那次没有执行
    failed = [e for e in events if e["type"] == "step_end" and e.get("ok") is False]
    assert failed and "参数不符合格式" in failed[0]["resultNote"]
    tool_rows = [m for m in loop.transcript if m.get("role") == "user" and "[tool result]" in (m.get("content") or "")]
    assert any("未知参数" in (m.get("content") or "") for m in tool_rows)
    assert loop.result.final_reply == "看完了。"


@pytest.mark.asyncio
async def test_bad_tool_result_envelope_coerced_to_tool_error(monkeypatch):
    """工具实现返回坏 ToolResult：harness 收口为工具错误，不把坏形状喂给模型。"""
    async def fake_run_tool(ctx, name, args):
        bad = ToolResult(ok=True, summary="ok")
        bad.ok = "yes"  # type: ignore[assignment]
        return bad

    fake = Tool(
        name="read_progress", kind="read", description="读进度", fn=fake_run_tool,
        parameters={"type": "object", "properties": {}},
    )
    monkeypatch.setattr(loop_mod, "get_tool", lambda n: fake if n == "read_progress" else None)
    monkeypatch.setattr(loop_mod, "run_tool", fake_run_tool)

    client = FakeClient([_tool("read_progress", {}), _final("看完了。")])
    loop = AgentLoop(
        client=client, system="sys", transcript=[], tool_ctx=None, config=LoopConfig()
    )
    events = [e async for e in loop.run("看看")]
    step_end = next(e for e in events if e["type"] == "step_end")
    assert step_end["ok"] is False
    assert "格式异常" in step_end["resultNote"]


def test_resolve_step_max_tokens_defaults_to_32k_and_uses_model_limit(monkeypatch):
    """PR #1209：助手单步输出上限按当前模型解析（与写正文同源 32K 默认）。"""
    monkeypatch.delenv("ASSISTANT_STEP_MAX_TOKENS", raising=False)
    # 常量在 import 时读 env；钉平避免外部 shell 设了运维开关时测试误红。
    monkeypatch.setattr(loop_mod, "STEP_MAX_TOKENS", 32768)

    class _NoLimitClient:
        pass

    class _ModelLimitClient:
        max_output_tokens = 131072

    assert loop_mod.resolve_step_max_tokens(_NoLimitClient()) == 32768
    assert loop_mod.resolve_step_max_tokens(_ModelLimitClient()) == 131072


def test_resolve_step_max_tokens_env_override(monkeypatch):
    monkeypatch.setenv("ASSISTANT_STEP_MAX_TOKENS", "8192")

    class _ModelLimitClient:
        max_output_tokens = 131072

    assert loop_mod.resolve_step_max_tokens(_ModelLimitClient()) == 8192
