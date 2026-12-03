"""原生 function calling 通道契约（c-agent-harness tasks 3）。

- chat_stream(tools=…)：tools 下发供应商；流内 delta.tool_calls 按 index 聚合，
  收口产独立 StreamEvent(tool_calls=…)（arguments 已解析；坏 JSON 保留 args_raw）
- supports_native_tools：openai 协议＋vendor 白名单（glm/openai）→True；
  anthropic 协议/未知 vendor →False；env ASSISTANT_HARNESS 强制覆盖
- chat() 非流式：响应带 tool_calls → meta["tool_calls"]（返回类型 str 不变）
"""

import asyncio

import ai_client as ai_client_module
from ai_client import AIClient

TOOL_SPEC = [
    {
        "type": "function",
        "function": {
            "name": "read_chapter",
            "description": "读一章",
            "parameters": {
                "type": "object",
                "properties": {"chapter_ref": {"type": "string"}},
                "required": ["chapter_ref"],
            },
        },
    }
]


def _run_async(coro):
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def _delta(content=None, reasoning=None, tool_calls=None):
    d = type("D", (), {})()
    d.content = content
    d.reasoning_content = reasoning
    d.tool_calls = tool_calls
    return d


def _tool_call_delta(index, id_="", name="", args=""):
    fn = type("F", (), {})()
    fn.name = name or None
    fn.arguments = args or None
    tc = type("T", (), {})()
    tc.index = index
    tc.id = id_ or None
    tc.function = fn
    return tc


def _chunk(delta, finish_reason=None, usage=None):
    choice = type("C", (), {})()
    choice.delta = delta
    choice.finish_reason = finish_reason
    return type("Chunk", (), {"choices": [choice], "usage": usage})()


class _StreamRecorder:
    """记录 create() kwargs，按剧本吐 chunk 流。"""

    def __init__(self, chunks):
        self.chunks = chunks
        self.kwargs: dict = {}

    async def _create(self, **kwargs):
        self.kwargs = kwargs

        async def _gen():
            for c in self.chunks:
                yield c

        return _gen()


class _FakeStreamOpenAI:
    def __init__(self, **kwargs):
        self.recorder: _StreamRecorder | None = None

        class _Completions:
            async def create(self, **kw):  # instance-bound via closure
                return await self.recorder._create(**kw)

        self._completions = _Completions()
        self.chat = type("Chat", (), {"completions": self._completions})()

    def set_script(self, recorder):
        self.recorder = recorder
        self._completions.create = lambda **kw: recorder._create(**kw)


def _make_client(monkeypatch, chunks, vendor: str = "glm"):
    fake = _FakeStreamOpenAI()
    recorder = _StreamRecorder(chunks)
    fake.set_script(recorder)
    monkeypatch.setattr(ai_client_module, "AsyncOpenAI", lambda **kw: fake)
    c = AIClient(api_key="sk-x", base_url="https://x/v1", model="m", vendor=vendor)
    return c, recorder


def test_chat_stream_passes_tools_and_aggregates(monkeypatch):
    chunks = [
        _chunk(_delta(reasoning="想一想")),
        _chunk(_delta(tool_calls=[_tool_call_delta(0, id_="call_1", name="read_chapter")])),
        _chunk(_delta(tool_calls=[_tool_call_delta(0, args='{"chapter_')])),
        _chunk(_delta(tool_calls=[_tool_call_delta(0, args='ref": "vol-1-ch-7"}')])),
        _chunk(_delta(), finish_reason="tool_calls"),
    ]
    c, rec = _make_client(monkeypatch, chunks)
    events = _run_async(
        _collect(
            c.chat_stream(model="m", system="", messages=[{"role": "user", "content": "x"}],
                          tools=TOOL_SPEC)
        )
    )
    assert rec.kwargs.get("tools") == TOOL_SPEC
    tc_events = [e for e in events if e.tool_calls]
    assert len(tc_events) == 1
    call = tc_events[0].tool_calls[0]
    assert call["id"] == "call_1"
    assert call["name"] == "read_chapter"
    assert call["arguments"] == {"chapter_ref": "vol-1-ch-7"}
    done = next(e for e in events if e.is_done)
    assert done.finish_reason == "tool_calls"
    # 思考与工具调用并行流出（spike 口径）
    assert any(e.thinking for e in events)


async def _collect(aiter):
    out = []
    async for ev in aiter:
        out.append(ev)
    return out


def test_chat_stream_bad_json_keeps_args_raw(monkeypatch):
    chunks = [
        _chunk(_delta(tool_calls=[_tool_call_delta(0, id_="c2", name="read_chapter", args='{"chapter_ref": ')])),
        _chunk(_delta(), finish_reason="tool_calls"),
    ]
    c, _rec = _make_client(monkeypatch, chunks)
    events = _run_async(
        _collect(c.chat_stream(model="m", system="", messages=[], tools=TOOL_SPEC))
    )
    call = next(e for e in events if e.tool_calls).tool_calls[0]
    assert call["arguments"] is None
    assert call["args_raw"] == '{"chapter_ref": '


def test_chat_stream_without_tools_no_tool_call_event(monkeypatch):
    chunks = [
        _chunk(_delta(content="正文")), 
        _chunk(_delta(), finish_reason="stop"),
    ]
    c, rec = _make_client(monkeypatch, chunks)
    events = _run_async(
        _collect(c.chat_stream(model="m", system="", messages=[]))
    )
    assert rec.kwargs.get("tools") is None
    assert not [e for e in events if e.tool_calls]
    assert any(e.text == "正文" for e in events)


def test_supports_native_tools_matrix(monkeypatch):
    c = AIClient(api_key="k", base_url="https://x/v1", model="m", vendor="glm")
    assert c.supports_native_tools() is True
    c2 = AIClient(api_key="k", base_url="https://x/v1", model="m", vendor="不认识的家伙")
    assert c2.supports_native_tools() is False
    c3 = AIClient(api_key="k", base_url="https://x/anthropic", model="m",
                  api_format="anthropic", vendor="glm")
    assert c3.supports_native_tools() is False
    monkeypatch.setenv("ASSISTANT_HARNESS", "text")
    assert c.supports_native_tools() is False
    monkeypatch.setenv("ASSISTANT_HARNESS", "native")
    assert c3.supports_native_tools() is True


def test_chat_nonstream_tool_calls_into_meta():
    """非流式出口：响应带 tool_calls → meta 填充；返回类型 str 不变。"""
    import ai_client as mod

    tc = _tool_call_delta(0, id_="c9", name="read_progress")
    tc.id = "c9"
    tc.function.name = "read_progress"
    tc.function.arguments = "{}"
    msg = type("M", (), {"content": "", "tool_calls": [tc]})()
    choice = type("C", (), {"message": msg})()
    usage = type("U", (), {"prompt_tokens": 1, "completion_tokens": 2})()
    response = type("R", (), {"choices": [choice], "usage": usage})()

    class _Recorder2:
        def __init__(self) -> None:
            self.kwargs: dict = {}

        async def _create(self, **kwargs):
            self.kwargs = kwargs
            return response

    rec = _Recorder2()

    class _FakeNonStream:
        def __init__(self, **kw):
            self.recorder = rec

            class _Completions:
                async def create(self, **kw2):
                    return await rec._create(**kw2)

            self.chat = type("Chat", (), {"completions": _Completions()})()

    c = mod.AIClient.__new__(mod.AIClient)
    # 手工装最小依赖面：openai 分支路径所需属性
    c._provider = "openai"
    c._vendor = "glm"
    c._model = "m"
    c._guarded = lambda x: x
    c._log_call = lambda *a, **k: None
    c._client = _FakeNonStream()
    c.resolve = lambda name: name
    c._openai_thinking_extra = lambda kw: {}
    meta: dict = {}
    out = _run_async(
        c.chat(model="m", system="", messages=[{"role": "user", "content": "x"}],
               tools=[t for t in TOOL_SPEC], meta=meta)
    )
    assert out == ""
    assert rec.kwargs.get("tools") == TOOL_SPEC
    assert meta["tool_calls"][0]["name"] == "read_progress"
    assert meta["tool_calls"][0]["arguments"] == {}


_TOOL_CALL_ROW = {
    "id": "call_1",
    "type": "function",
    "function": {"name": "read_chapter", "arguments": "{}"},
}
_TOOL_HISTORY = [
    {"role": "user", "content": "hi"},
    {
        "role": "assistant",
        "content": "",
        "reasoning_content": "想",
        "tool_calls": [_TOOL_CALL_ROW],
    },
    {"role": "tool", "tool_call_id": "call_1", "content": "结果"},
]
_STOP_CHUNKS = [_chunk(_delta(content="ok")), _chunk(_delta(), finish_reason="stop")]


def test_chat_stream_preserves_tool_history_for_deepseek(monkeypatch):
    """c-agent-native-tool-history：DeepSeek 带 tools 的历史必须完整回传
    tool_calls/tool_call_id/reasoning_content（官方文档：漏回传 400）。"""
    c, rec = _make_client(monkeypatch, _STOP_CHUNKS, vendor="deepseek")
    _run_async(
        _collect(
            c.chat_stream(
                model="m", system="", messages=_TOOL_HISTORY, tools=TOOL_SPEC
            )
        )
    )
    sent = rec.kwargs["messages"]
    assert sent[1]["tool_calls"] == [_TOOL_CALL_ROW]
    assert sent[1]["reasoning_content"] == "想"
    assert sent[2]["tool_call_id"] == "call_1"


def test_chat_stream_keeps_tool_history_without_reasoning_for_other_vendors(monkeypatch):
    """非 DeepSeek：工具历史照常保留，不附加 reasoning_content（未知字段风险）。"""
    c, rec = _make_client(monkeypatch, _STOP_CHUNKS, vendor="glm")
    _run_async(
        _collect(
            c.chat_stream(
                model="m", system="", messages=_TOOL_HISTORY, tools=TOOL_SPEC
            )
        )
    )
    sent = rec.kwargs["messages"]
    assert sent[1]["tool_calls"] == [_TOOL_CALL_ROW]
    assert "reasoning_content" not in sent[1]
    assert sent[2]["tool_call_id"] == "call_1"


def test_requires_reasoning_echo_matrix():
    assert AIClient(
        api_key="k", base_url="https://x/v1", model="m", vendor="deepseek"
    ).requires_reasoning_echo() is True
    assert AIClient(
        api_key="k", base_url="https://x/v1", model="m", vendor="glm"
    ).requires_reasoning_echo() is False
    assert AIClient(
        api_key="k", base_url="https://x/anthropic", model="m",
        api_format="anthropic", vendor="deepseek",
    ).requires_reasoning_echo() is False


def test_supports_latest_reminder_matrix():
    """c-agent-latest-reminder：仅 openai 协议的 DeepSeek 支持 latest_reminder。"""
    assert AIClient(
        api_key="k", base_url="https://api.deepseek.com", model="deepseek-flash",
        vendor="deepseek",
    ).supports_latest_reminder() is True
    assert AIClient(
        api_key="k", base_url="https://x/v1", model="m", vendor="glm",
    ).supports_latest_reminder() is False
    assert AIClient(
        api_key="k", base_url="https://x/anthropic", model="m",
        api_format="anthropic", vendor="deepseek",
    ).supports_latest_reminder() is False


class _StatusError(Exception):
    def __init__(self, status: int, message: str) -> None:
        self.status_code = status
        super().__init__(message)


def test_tools_rejection_raises_signal_and_remembers_base(monkeypatch):
    """端点拒 tools：抛 ToolsUnsupportedError，并记住该 base 走文本兜底。"""
    import ai_client as mod

    base = "https://reject-tools.example/v1"
    mod.forget_native_tools_unsupported(base)

    class _Completions:
        async def create(self, **kwargs):
            raise _StatusError(400, "tools are not supported by this model")

    class _Reject:
        def __init__(self, **kwargs) -> None:
            self.chat = type("Chat", (), {"completions": _Completions()})()

    monkeypatch.setattr(mod, "AsyncOpenAI", lambda **kw: _Reject())
    c = mod.AIClient(api_key="k", base_url=base, model="m", vendor="glm")

    async def _run():
        try:
            async for _ev in c.chat_stream(
                model="m", system="", messages=[{"role": "user", "content": "x"}],
                tools=TOOL_SPEC,
            ):
                pass
        except mod.ToolsUnsupportedError:
            return True
        return False

    assert _run_async(_run()) is True
    assert c.supports_native_tools() is False
    assert c.capabilities().native_tools is False
    # 同 base 另一个模型不连坐：拒绝记忆按 base+model
    c_model2 = mod.AIClient(api_key="k", base_url=base, model="m2", vendor="glm")
    assert c_model2.supports_native_tools() is True
    mod.forget_native_tools_unsupported(base)


def test_tools_rejection_requires_unsupported_wording():
    """坏 tool_calls 历史/schema 级 400 不能误判成端点不支持 tools。"""
    assert AIClient._is_tools_rejection(
        _StatusError(400, "Invalid parameter: tool_calls[0].function.arguments")
    ) is False
    assert AIClient._is_tools_rejection(
        _StatusError(400, "tool parameter is not allowed")
    ) is False
    assert AIClient._is_tools_rejection(
        _StatusError(400, "tool_calls is not allowed")
    ) is False
    assert AIClient._is_tools_rejection(
        _StatusError(400, "tools[0].function.name is not allowed")
    ) is False
    assert AIClient._is_tools_rejection(
        _StatusError(400, "function_call is not allowed")
    ) is False
    assert AIClient._is_tools_rejection(
        _StatusError(400, "tools are not supported by this model")
    ) is True
    assert AIClient._is_tools_rejection(
        _StatusError(400, "function calling is not supported")
    ) is True
    assert AIClient._is_tools_rejection(
        _StatusError(400, "this model does not support tools")
    ) is True
    assert AIClient._is_tools_rejection(
        _StatusError(400, "tool calling is not supported")
    ) is True
    assert AIClient._is_tools_rejection(
        _StatusError(400, "does not support function calling")
    ) is True
    assert AIClient._is_tools_rejection(
        _StatusError(400, "functions are not supported")
    ) is True
    assert AIClient._is_tools_rejection(
        _StatusError(400, "function call is not supported")
    ) is True
    assert AIClient._is_tools_rejection(
        _StatusError(400, "tool calls are not supported")
    ) is True
    assert AIClient._is_tools_rejection(
        _StatusError(400, "does not support tool calls")
    ) is True
    assert AIClient._is_tools_rejection(
        _StatusError(400, "tool_calls is not allowed")
    ) is False


def test_tools_rejection_after_thinking_retry_switches(monkeypatch):
    """先拒 thinking、再拒 tools：第二次开流也要抛 ToolsUnsupportedError。"""
    import ai_client as mod

    base = "https://thinking-then-tools.example/v1"
    mod.forget_native_tools_unsupported(base)
    calls: list[dict] = []

    class _Completions:
        async def create(self, **kwargs):
            calls.append(kwargs)
            if len(calls) == 1:
                raise _StatusError(400, "thinking is not supported")
            raise _StatusError(400, "tools are not supported by this model")

    class _Reject:
        def __init__(self, **kwargs) -> None:
            self.chat = type("Chat", (), {"completions": _Completions()})()

    monkeypatch.setattr(mod, "AsyncOpenAI", lambda **kw: _Reject())
    c = mod.AIClient(
        api_key="k", base_url=base, model="m", vendor="glm", thinking_enabled=True
    )

    async def _run():
        try:
            async for _ev in c.chat_stream(
                model="m", system="", messages=[{"role": "user", "content": "x"}],
                tools=TOOL_SPEC,
            ):
                pass
        except mod.ToolsUnsupportedError:
            return True
        return False

    assert _run_async(_run()) is True
    assert len(calls) >= 2
    assert c.supports_native_tools() is False
    mod.forget_native_tools_unsupported(base)


def test_forget_native_tools_unsupported_cache():
    """配置变更重置：按 base 清该 base 所有模型或全清。"""
    import ai_client as mod

    mod._NATIVE_TOOLS_UNSUPPORTED_KEYS.update(
        {"https://a/v1|m1", "https://a/v1|m2", "https://b/v1|m1"}
    )
    mod.forget_native_tools_unsupported("https://a/v1")
    assert "https://a/v1|m1" not in mod._NATIVE_TOOLS_UNSUPPORTED_KEYS
    assert "https://a/v1|m2" not in mod._NATIVE_TOOLS_UNSUPPORTED_KEYS
    assert "https://b/v1|m1" in mod._NATIVE_TOOLS_UNSUPPORTED_KEYS
    mod.forget_native_tools_unsupported()
    assert mod._NATIVE_TOOLS_UNSUPPORTED_KEYS == set()
