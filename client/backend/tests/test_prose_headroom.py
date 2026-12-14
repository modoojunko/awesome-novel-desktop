"""c-prose-generation-headroom — 正文守卫/预算余量＋anthropic 路径内联思考剥离

- MiniMax M3（anthropic 兼容端点＋thinking）实测 effort=low 思考 >90s：正文守卫
  放宽 600s、max_tokens 32768（思考＋正文合计；llm.log 90.034s 判死行实证）
- 内联思考剥离同构扩展到 anthropic 路径：思考关断时端点把 `<think>` 内联进
  text_delta（用户原始泄漏形态）；`<think>` 段不算首字、不撤守卫
- c-prose-first-content-1800：守卫 600→1800（思考代际更迭，600 会掐掉慢端点
  烧满 32K 合计预算前能跑完的健康流）；env PROSE_FIRST_CONTENT_TIMEOUT 可放大
"""

import asyncio
import types

from ai_client import AIClient, AIThinkingTimeoutError


def test_prose_call_site_headroom_constants(monkeypatch):
    from write import router as write_router

    # 默认 1800：env 未设/垃圾值/非正值均回默认（fail-soft）——防误回 90/600
    monkeypatch.delenv("PROSE_FIRST_CONTENT_TIMEOUT", raising=False)
    assert write_router._env_first_content_timeout() == 1800.0
    # 常量钉同值（import 时 env 未设的常态；进程级显式设 env 跑测试者自行负责）
    assert write_router.PROSE_FIRST_CONTENT_TIMEOUT == 1800.0
    # env 显式放大生效
    monkeypatch.setenv("PROSE_FIRST_CONTENT_TIMEOUT", "2400")
    assert write_router._env_first_content_timeout() == 2400.0
    monkeypatch.setenv("PROSE_FIRST_CONTENT_TIMEOUT", "abc")
    assert write_router._env_first_content_timeout() == 1800.0
    monkeypatch.setenv("PROSE_FIRST_CONTENT_TIMEOUT", "-5")
    assert write_router._env_first_content_timeout() == 1800.0
    # 输出预算钉死（思考＋正文合计，防误回 8192）
    assert write_router.PROSE_MAX_TOKENS == 32768


def test_prose_thinking_budget_constant(monkeypatch):
    """c-prose-thinking-budget：思考预算默认 12288，env 可覆盖（非法/越界回默认）。"""
    from write import router as write_router

    monkeypatch.delenv("PROSE_THINKING_BUDGET", raising=False)
    assert write_router._env_prose_thinking_budget() == 12288
    assert write_router.PROSE_THINKING_BUDGET == 12288
    monkeypatch.setenv("PROSE_THINKING_BUDGET", "4096")
    assert write_router._env_prose_thinking_budget() == 4096
    # <1024 / >= max_tokens / 非数字 均回默认（fail-soft）
    for bad in ("100", "999999", "abc", "-5"):
        monkeypatch.setenv("PROSE_THINKING_BUDGET", bad)
        assert write_router._env_prose_thinking_budget() == 12288


def test_bounded_thinking_only_enabled_anthropic():
    """思考预算封顶只对「配置开思考 + anthropic 落位」生效，其它路径不变。"""
    enabled = AIClient(
        api_key="sk-test",
        api_format="anthropic",
        base_url="https://api.minimax.cn/anthropic",
        thinking_enabled=True,
        thinking_effort="low",
    )
    assert enabled.bounded_thinking(12288) == {
        "type": "enabled",
        "budget_tokens": 12288,
    }
    off = AIClient(
        api_key="sk-test",
        api_format="anthropic",
        base_url="https://api.minimax.cn/anthropic",
        thinking_enabled=False,
    )
    assert off.bounded_thinking(12288) is None
    openai_style = AIClient(
        api_key="sk-test",
        api_format="openai",
        base_url="https://api.deepseek.com",
        thinking_enabled=True,
    )
    assert openai_style.bounded_thinking(12288) is None


def test_model_output_defaults_by_vendor():
    """有据的直连供应商用官方值；中转/兼容商保守 32K（不按同名模型跨厂放大）。"""
    from api_configs.model_limits import default_model_output_tokens

    assert default_model_output_tokens("deepseek", "deepseek-v4-pro") == 393_216
    # GLM 官方 128K，但正文默认保守 32K（思考无预算封顶，用户可手动调高）
    assert default_model_output_tokens("glm", "glm-5.4") == 32_768
    assert default_model_output_tokens("openai-compat", "MiniMax-M4") == 32_768
    # 跨厂托管的同名模型不跟官方值（Qwen 直供 deepseek-v4-pro → 32K）
    assert default_model_output_tokens("openai-compat", "deepseek-v4-pro") == 32_768


def test_client_from_config_resolves_model_output_limits():
    """c-modelconfig-max-output：按模型取值；未配→模型族默认；未知→系统默认。"""
    from ai_client import _client_from_config

    cfg = types.SimpleNamespace(
        base_url="https://api.example.com/v1",
        api_format="openai",
        vendor="openai-compat",
        thinking_enabled=False,
        thinking_effort="low",
        model_output_limits='{"m": 65536}',
    )
    assert _client_from_config(cfg, "m", "sk-test").max_output_tokens == 65536

    # 未配的模型走族默认（vendor/model 命中 deepseek）
    cfg.vendor = "deepseek"
    assert _client_from_config(cfg, "deepseek-v4-pro", "sk-test").max_output_tokens == 393_216

    # 未知族 → 系统默认 32768
    cfg.vendor = "openai-compat"
    assert _client_from_config(cfg, "unknown-model", "sk-test").max_output_tokens == 32_768


def test_bounded_thinking_survives_anthropic_param_placement():
    """封顶参数经 anthropic 直参落位后原样保留（budget_tokens 不被剥/覆盖）。"""
    c = AIClient(
        api_key="sk-test",
        api_format="anthropic",
        base_url="https://api.minimax.cn/anthropic",
        thinking_enabled=True,
        thinking_effort="low",
    )
    params = c._with_thinking_disabled({"thinking": c.bounded_thinking(12288)})
    assert params["thinking"] == {"type": "enabled", "budget_tokens": 12288}


def test_chat_stream_forwards_budget_to_sdk():
    """chat_stream 显式 thinking 一路传到 SDK 请求参数（不是只活在 helper 里）。"""
    captured: dict = {}

    class _Stream:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        def __aiter__(self):
            return self

        async def __anext__(self):
            raise StopAsyncIteration

    def _stream(**kw):
        captured.update(kw)
        return _Stream()

    c = AIClient(
        api_key="sk-test",
        api_format="anthropic",
        base_url="https://api.minimax.cn/anthropic",
        thinking_enabled=True,
        thinking_effort="low",
    )
    c._client = types.SimpleNamespace(
        messages=types.SimpleNamespace(stream=_stream)
    )
    _out, err = _run(c, thinking=c.bounded_thinking(12288))
    assert err is None
    assert captured["thinking"] == {"type": "enabled", "budget_tokens": 12288}


# ── anthropic 流式：内联剥离＋守卫口径 ─────────────────────────────────


def _ev(type_, **kw):
    return types.SimpleNamespace(type=type_, **kw)


def _anthropic_stream_client(events):
    client = AIClient(api_key="sk-test", api_format="anthropic",
                      base_url="https://example.com")

    class _Stream:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        def __aiter__(self):
            return self

        async def __anext__(self):
            if not events:
                raise StopAsyncIteration
            return events.pop(0)

    client._client = types.SimpleNamespace(
        messages=types.SimpleNamespace(stream=lambda **kw: _Stream())
    )
    return client


def _anthropic_timed_stream_client(events, gap):
    client = AIClient(api_key="sk-test", api_format="anthropic",
                      base_url="https://example.com")
    served = {"n": 0}

    class _Stream:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        def __aiter__(self):
            return self

        async def __anext__(self):
            if not events:
                raise StopAsyncIteration
            if served["n"]:
                await asyncio.sleep(gap)
            served["n"] += 1
            return events.pop(0)

    client._client = types.SimpleNamespace(
        messages=types.SimpleNamespace(stream=lambda **kw: _Stream())
    )
    return client


def _run(client, **kw):
    async def _go():
        out, err = [], None
        try:
            async for ev in client.chat_stream(
                model="m", system="",
                messages=[{"role": "user", "content": "hi"}], **kw
            ):
                out.append(ev)
        except AIThinkingTimeoutError as e:
            err = e
        return out, err

    return asyncio.new_event_loop().run_until_complete(_go())


def test_anthropic_inline_think_text_delta_stripped():
    events = [
        _ev("message_start", message=types.SimpleNamespace(
            usage=types.SimpleNamespace(input_tokens=9))),
        _ev("content_block_delta", delta=types.SimpleNamespace(
            type="text_delta", text="<think>盘算")),
        _ev("content_block_delta", delta=types.SimpleNamespace(
            type="text_delta", text="中</think>")),
        _ev("content_block_delta", delta=types.SimpleNamespace(
            type="text_delta", text="正文")),
        _ev("message_stop", usage=types.SimpleNamespace(output_tokens=5)),
    ]
    out, err = _run(_anthropic_stream_client(list(events)))
    assert err is None
    assert "".join(e.text for e in out if e.text) == "正文"
    assert any(e.is_done for e in out)


def test_anthropic_guard_not_disarmed_by_inline_think():
    # `<think>` 走 text_delta 也零产出且不撤守卫：思考涓流超限判死、零正文事件
    events = [
        _ev("message_start", message=types.SimpleNamespace(
            usage=types.SimpleNamespace(input_tokens=1))),
        *[
            _ev("content_block_delta", delta=types.SimpleNamespace(
                type="text_delta", text="<think>想"))
        ]
        + [_ev("content_block_delta", delta=types.SimpleNamespace(
            type="text_delta", text="继续想")) for _ in range(8)],
        _ev("message_stop", usage=types.SimpleNamespace(output_tokens=2)),
    ]
    client = _anthropic_timed_stream_client(events, gap=0.03)
    out, err = _run(client, first_content_timeout=0.05)
    assert err is not None and err.seconds >= 0.05
    assert not any(e.text for e in out)
    assert not any(e.is_done for e in out)


def test_anthropic_guard_disarmed_by_first_prose_after_think():
    # thinking_delta 与 `<think>` 段都不算首字；自闭标签后的正文到达才撤守卫——
    # 其后的慢事件只有撤了守卫才活得过去（不撤必在 deadline 判死）
    client = AIClient(api_key="sk-test", api_format="anthropic",
                      base_url="https://example.com")

    def _msg_start():
        return _ev("message_start", message=types.SimpleNamespace(
            usage=types.SimpleNamespace(input_tokens=1)))

    def _td(text=None, thinking=None):
        return _ev("content_block_delta", delta=types.SimpleNamespace(
            type="text_delta" if text else "thinking_delta",
            text=text, thinking=thinking))

    script = [
        (_msg_start(), 0.0),
        (_td(thinking="正规思考块"), 0.005),
        (_td(thinking="正规思考块"), 0.005),
        (_td(thinking="正规思考块"), 0.005),
        (_td(text="<think>内联思考"), 0.005),   # 剥离中，不撤守卫
        (_td(text="</think>首字"), 0.005),      # t≈0.02 < 0.05：正文首字，撤守卫
        (_td(text="其余"), 0.12),               # 不撤守卫此处必判死
        (_ev("message_stop", usage=types.SimpleNamespace(output_tokens=7)), 0.12),
    ]
    queue = list(script)

    class _Stream:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        def __aiter__(self):
            return self

        async def __anext__(self):
            if not queue:
                raise StopAsyncIteration
            ev, delay = queue.pop(0)
            if delay:
                await asyncio.sleep(delay)
            return ev

    client._client = types.SimpleNamespace(
        messages=types.SimpleNamespace(stream=lambda **kw: _Stream())
    )
    out, err = _run(client, first_content_timeout=0.05)
    assert err is None
    assert "".join(e.text for e in out if e.text) == "首字其余"
    assert any(e.is_done for e in out)


def test_anthropic_separate_thinking_blocks_still_dropped_verbatim():
    # 独立 thinking 块形态（GLM/DeepSeek anthropic）：text 通道无 `<think>`，逐字不动
    events = [
        _ev("message_start", message=types.SimpleNamespace(
            usage=types.SimpleNamespace(input_tokens=1))),
        _ev("content_block_delta", delta=types.SimpleNamespace(
            type="thinking_delta", thinking="思考")),
        _ev("content_block_delta", delta=types.SimpleNamespace(
            type="text_delta", text="正文原样")),
        _ev("message_stop", usage=types.SimpleNamespace(output_tokens=3)),
    ]
    out, err = _run(_anthropic_stream_client(list(events)))
    assert err is None
    assert "".join(e.text for e in out if e.text) == "正文原样"


# ── anthropic 非流式：出口剥前缀 ───────────────────────────────────────


def _anthropic_chat_client(blocks):
    client = AIClient(api_key="sk-test", api_format="anthropic",
                      base_url="https://example.com")

    async def create(**kwargs):
        return types.SimpleNamespace(
            content=blocks, usage=None, stop_reason="end_turn")

    client._client = types.SimpleNamespace(
        messages=types.SimpleNamespace(create=create))
    return client


def test_anthropic_nonstream_strips_inline_think():
    async def _go():
        return await _anthropic_chat_client([
            types.SimpleNamespace(type="thinking", thinking="独立块"),
            types.SimpleNamespace(type="text", text="<think>内联</think>正文"),
        ]).chat(model="m", system="", messages=[{"role": "user", "content": "hi"}])

    assert asyncio.new_event_loop().run_until_complete(_go()) == "正文"


def test_anthropic_nonstream_plain_verbatim():
    async def _go():
        return await _anthropic_chat_client([
            types.SimpleNamespace(type="text", text="普通正文"),
        ]).chat(model="m", system="", messages=[{"role": "user", "content": "hi"}])

    assert asyncio.new_event_loop().run_until_complete(_go()) == "普通正文"
