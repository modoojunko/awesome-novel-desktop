"""OpenAI / Anthropic chat transports.

Transport classes only carry protocol-specific request/event flow; shared capabilities
(thinking params, logging, error normalization, SDK client) stay on the AIClient
facade and are reached through a narrow proxy for test compatibility.
"""

from __future__ import annotations

import json
import time
from collections.abc import AsyncIterator
from typing import Any

from ai_providers.errors import (
    AIThinkingTimeoutError,
    AITimeoutError,
    ToolsUnsupportedError,
)
from ai_providers.streaming import _InlineThinkStripper, strip_inline_think
from ai_providers.timeouts import _stream_timeout, _to_sdk_timeout
from ai_providers.types import StreamEvent


class _ChatProviderBase:
    """Provider transport base（c-agent-native-tools 分层）。

    transport 类只承载 openai/anthropic 的请求/事件流差异；共享能力（思考参数、
    日志、错误归一、SDK client）仍由 AIClient 门面提供。provider 通过 __getattr__
    把未定义属性转发给门面，既避免重复实现，也保持测试可直接替换 AIClient._client/
    _log_call 等钩子的兼容性。
    """

    def __init__(self, facade: Any) -> None:
        object.__setattr__(self, "_facade", facade)

    def __getattr__(self, name: str) -> Any:
        return getattr(object.__getattribute__(self, "_facade"), name)


class OpenAIChatProvider(_ChatProviderBase):
    """OpenAI 兼容 transport：结构化 tool_calls、reasoning_content、内联 think。"""

    async def chat(
        self,
        model: str,
        system: str,
        messages: list[dict[str, str]],
        max_tokens: int = 1024,
        usage: dict | None = None,
        operation: str = "",
        meta: dict | None = None,
        **kwargs: Any,
    ) -> str:
        """Non-streaming. Returns full response text.

        usage: 可选 dict，调用成功后填充 {"tokens_in", "tokens_out"}，供 TokenLog 记录。
        operation: 业务动作名（backend-logging D7 留痕行用，与 TokenLog 同名）。
        meta: 可选 dict，调用成功后填充 {"finish_reason"/"stop_reason"}——拆书截断
        判定（c-deconstruct-resilience：finish_reason=length 不得原样重试）依赖它；
        不传则零行为变化。
        """
        model = self.resolve(model)
        start = time.perf_counter()
        openai_messages: list[dict[str, Any]] = []
        if system:
            openai_messages.append({"role": "system", "content": system})
        for m in messages:
            openai_messages.append({"role": m["role"], "content": m["content"]})
        extra = self._openai_thinking_extra(kwargs)
        # json_mode 分层归属（D12）：业务层只传语义参数，客户端层按 api_format 落地
        if kwargs.pop("json_mode", False):
            kwargs["response_format"] = {"type": "json_object"}
        attempt = 1
        try:
            response = await self._guarded(
                self._client.chat.completions.create(
                    model=model,
                    messages=openai_messages,
                    max_tokens=max_tokens,
                    extra_body=extra,
                    **kwargs,
                )
            )
        except Exception as e:  # noqa: BLE001 — 端点不认思考参数时去掉再试一次
            if isinstance(e, AITimeoutError):
                self._log_call(operation, model, start, error=e, attempt=attempt)
                raise  # 网络层失败不做 thinking 重试
            if extra and self._is_thinking_rejection(e):
                self._remember_thinking_rejection(extra.get("thinking"))
                self._log_call(operation, model, start, error=e, attempt=attempt)
                self._strip_thinking_from(extra)
                attempt = 2
                try:
                    response = await self._guarded(
                        self._client.chat.completions.create(
                            model=model,
                            messages=openai_messages,
                            max_tokens=max_tokens,
                            extra_body=extra,
                            **kwargs,
                        )
                    )
                except Exception as e2:  # noqa: BLE001 — 去参重试再失败也留痕（评审 P2）
                    self._log_call(operation, model, start, error=e2, attempt=attempt)
                    raise
            else:
                self._log_call(operation, model, start, error=e, attempt=attempt)
                raise
        if usage is not None:
            u = getattr(response, "usage", None)
            # OpenAI 的 prompt_tokens **已含**缓存命中部分（details.cached_tokens
            # 是它的子集），故不再另加，避免重复计数。
            usage["tokens_in"] = getattr(u, "prompt_tokens", 0) or 0
            usage["tokens_out"] = getattr(u, "completion_tokens", 0) or 0
        choices = list(getattr(response, "choices", None) or [])
        if meta is not None and choices:
            meta["finish_reason"] = getattr(choices[0], "finish_reason", None)
        if not choices:
            # choices 空（usage-only 响应等）＝无产物：按失败留痕，不记 ok
            # （与 anthropic 无 text 块同口径，评审 P3）
            self._log_call(
                operation, model, start,
                tokens_in=(usage or {}).get("tokens_in", 0),
                tokens_out=(usage or {}).get("tokens_out", 0),
                error=ValueError("模型未返回文本内容"),
            )
            raise ValueError("模型未返回文本内容（choices 空），请重试")
        self._log_call(
            operation, model, start,
            tokens_in=(usage or {}).get("tokens_in", 0),
            tokens_out=(usage or {}).get("tokens_out", 0),
            attempt=attempt,
        )
        # 原生 FC 非流式出口（c-agent-harness tasks 3.3）：调用面扩展——
        # 响应带 tool_calls 时进 meta（返回值类型 str 不变，既有调用方零感知；
        # arguments 解析失败保留 args_raw，与流式通道同口径）
        if meta is not None:
            tc_list = getattr(choices[0].message, "tool_calls", None)
            if tc_list:
                calls = []
                for tc in tc_list:
                    raw = tc.function.arguments or ""
                    item = {"id": tc.id, "name": tc.function.name,
                            "arguments": None, "args_raw": raw}
                    try:
                        item["arguments"] = json.loads(raw or "{}")
                    except ValueError:
                        pass
                    calls.append(item)
                meta["tool_calls"] = calls
        # 内联思考剥离（c-inline-think-strip）：非 `<think>` 前缀形态原样返回
        return strip_inline_think(choices[0].message.content or "")
    async def chat_stream(
        self,
        model: str,
        system: str,
        messages: list[dict[str, Any]],
        max_tokens: int = 4096,
        operation: str = "",
        first_content_timeout: float | None = None,
        tools: list[dict[str, Any]] | None = None,
        **kwargs: Any,
    ) -> AsyncIterator[StreamEvent]:
        """Streaming chat. Yields StreamEvent with text, is_done, tokens.

        operation: 业务动作名（backend-logging D7 留痕行用，与 TokenLog 同名）。
        first_content_timeout: 首个正文 delta 前的总时长上限（秒；None/0＝不设，
        openai/anthropic 两分支同构实现）——超时抛 AIThinkingTimeoutError，供
        「思考太久即失败」（c-prose-thinking-timeout）。
        tools: 原生 function calling 工具表（c-agent-harness tasks 3.1，openai
        兼容分支；openai_spec() 形态数组）——模型返回结构化 tool_calls 时按
        流内 index 聚合后以独立 StreamEvent(tool_calls=…) 产出（is_done 之前）；
        思考（reasoning_content）与工具调用并行流出，两通道互不挤占。
        """
        model = self.resolve(model)
        start = time.perf_counter()
        # 思考元数据累积（c-thinking-display 评审 P3a）：上提到外层 try 之前，
        # 守卫判死失败行也要带走 thinking_chars
        thinking_chars = 0
        saw_thinking = False
        kwargs.pop("json_mode", None)  # 流式不落 response_format
        openai_messages: list[dict[str, Any]] = []
        if system:
            openai_messages.append({"role": "system", "content": system})
        echo_reasoning = self.requires_reasoning_echo()
        for m in messages:
            openai_messages.append(
                self._openai_message(m, echo_reasoning=echo_reasoning)
            )
        extra = self._openai_thinking_extra(kwargs)
        # 原生 FC（c-agent-harness 3.1）：tools 只进 openai 兼容分支；
        # anthropic 协议分支不支持（能力矩阵判 text）——此处按 falsy 忽略
        if not tools:
            tools = None
        try:
            try:
                stream = await self._client.chat.completions.create(
                    model=model,
                    messages=openai_messages,
                    max_tokens=max_tokens,
                    stream=True,
                    extra_body=extra,
                    timeout=_to_sdk_timeout("openai", _stream_timeout()),
                    tools=tools,
                    **kwargs,
                )
            except Exception as e:  # noqa: BLE001 — 端点不认思考参数时去参重开一次流（开流前）
                # 端点明确拒绝 tools：记能力并抛专用信号，harness 切文本兜底重试
                # 本轮；不在这里去参重开（tools 不是可去掉的思考参数）。
                if tools and self._is_tools_rejection(e):
                    self._remember_tools_rejection()
                    raise ToolsUnsupportedError(
                        "模型端点不支持原生工具调用（tools 被拒绝），已切换文本协议。"
                    ) from e
                # 思考参数被拒只会发生在开流（请求体校验），流中途不会冒这类错，
                # 故此处重开不会重复产出
                if not extra or not self._is_thinking_rejection(e):
                    raise
                self._remember_thinking_rejection(extra.get("thinking"))
                self._log_call(operation, model, start, error=e)  # 被拒的首次请求留痕（评审 P2）
                self._strip_thinking_from(extra)
                try:
                    stream = await self._client.chat.completions.create(
                        model=model,
                        messages=openai_messages,
                        max_tokens=max_tokens,
                        stream=True,
                        extra_body=extra,
                        timeout=_to_sdk_timeout("openai", _stream_timeout()),
                        tools=tools,
                        **kwargs,
                    )
                except Exception as e2:  # noqa: BLE001 — 去思考后仍可能拒 tools
                    if tools and self._is_tools_rejection(e2):
                        self._remember_tools_rejection()
                        raise ToolsUnsupportedError(
                            "模型端点不支持原生工具调用（tools 被拒绝），已切换文本协议。"
                        ) from e2
                    raise
            done_out, done_in = 0, 0
            done_fr = ""  # 终止原因（c-shortfall-refill 遥测）
            # 缓存命中统计（c-agent-prompt-cache）：DeepSeek usage 顶层的
            # prompt_cache_* 字段；SDK 未声明时落 model_extra。
            cache_hit: int | None = None
            cache_miss: int | None = None
            # 思考呈现可观测（c-thinking-display 2.5）：思考时长/首字时刻/
            # 思考字符数——只进 ai_call 行元数据，思考全文不落日志
            stream_t0 = time.perf_counter()
            first_text_at: float | None = None
            # 首字守卫：思考期 reasoning delta 不带正文、只会让 read 超时
            # （相邻事件间隔口径）一直顺延——核对首字前总时长，超限即判死
            # （零 chunk 静默仍由 read 超时兜底）；秒数记实测值非配置值
            first_started = time.monotonic() if first_content_timeout else 0.0
            first_deadline = (
                first_started + first_content_timeout
                if first_content_timeout
                else None
            )
            # 内联思考剥离（c-inline-think-strip）：思考段零产出且不撤守卫
            # ——守卫口径＝首个「交付正文」片段，内联思考不算首字。
            # c-thinking-display：滑窗外增量经 stripper.thinking 透出为
            # 思考事件（排空后复用列表对象，零额外分配）
            stripper = _InlineThinkStripper()
            # 原生 FC 聚合槽（c-agent-harness 3.1）：index→{id,name,args}
            pending_tc: dict[int, dict[str, str]] = {}
            async for chunk in stream:
                if first_deadline is not None and time.monotonic() >= first_deadline:
                    raise AIThinkingTimeoutError(time.monotonic() - first_started)
                # 兼容供应商流末会发 choices=[] 的 usage-only 块——裸取 [0] 是
                # IndexError（不在 _NETWORK_ERRORS 内，会把成功生成记成 _fail）
                usage = getattr(chunk, "usage", None)
                if usage is not None:
                    done_out = getattr(usage, "completion_tokens", 0) or 0
                    done_in = getattr(usage, "prompt_tokens", 0) or 0
                    cache_hit = getattr(usage, "prompt_cache_hit_tokens", None)
                    cache_miss = getattr(usage, "prompt_cache_miss_tokens", None)
                    if cache_hit is None and cache_miss is None:
                        extra_usage = getattr(usage, "model_extra", None) or {}
                        cache_hit = extra_usage.get("prompt_cache_hit_tokens")
                        cache_miss = extra_usage.get("prompt_cache_miss_tokens")
                if not chunk.choices:
                    continue
                fr = getattr(chunk.choices[0], "finish_reason", None)
                if fr:
                    done_fr = fr  # 终止原因以流内最后一条为准（c-shortfall-refill）
                delta = chunk.choices[0].delta
                # 独立 reasoning_content 字段（DeepSeek/Qwen/Kimi 形态）转
                # 思考事件；与 content 并行时两通道天然无重复（来源不同字段）
                rc = getattr(delta, "reasoning_content", None) if delta else None
                if rc:
                    saw_thinking = True
                    thinking_chars += len(rc)
                    yield StreamEvent(thinking=rc)
                # 原生 FC 聚合（spike 实证：name/arguments 按 index 分片流出；
                # 思考流与工具调用并行——reasoning 已先行透出，不在此处理）
                if delta and getattr(delta, "tool_calls", None):
                    for tc in delta.tool_calls:
                        slot = pending_tc.setdefault(
                            tc.index, {"id": "", "name": "", "args": ""}
                        )
                        if tc.id:
                            slot["id"] += tc.id
                        if tc.function is not None:
                            if tc.function.name:
                                slot["name"] += tc.function.name
                            if tc.function.arguments:
                                slot["args"] += tc.function.arguments
                if delta and delta.content:
                    prose = stripper.feed(delta.content)
                    # 内联 <think> 剥离段滑窗外增量 → 思考事件（含中段
                    # 再开标签的交错思考，M2 系官方口径）
                    if stripper.thinking:
                        saw_thinking = True
                        for tp in stripper.thinking:
                            thinking_chars += len(tp)
                            yield StreamEvent(thinking=tp)
                        stripper.thinking.clear()
                    if prose:
                        if first_text_at is None:
                            first_text_at = time.perf_counter()
                        first_deadline = None  # 首个正文片段已到，守卫即撤
                        yield StreamEvent(text=prose)
            # 流结束收尾：HOLDING 短文本残余按正文交付（未闭合思考不产出）
            tail = stripper.finish()
            if tail:
                if first_text_at is None:
                    first_text_at = time.perf_counter()
                first_deadline = None
                yield StreamEvent(text=tail)
            # 原生 FC 收口（is_done 前独立事件）：arguments 解析为 dict，
            # 解析失败保留 args_raw 供上层抢救—— native 分支按 done 语义执行
            if pending_tc:
                calls: list[dict] = []
                for idx in sorted(pending_tc):
                    slot = pending_tc[idx]
                    item: dict[str, Any] = {
                        "id": slot["id"],
                        "name": slot["name"],
                        "arguments": None,
                        "args_raw": slot["args"],
                    }
                    try:
                        item["arguments"] = json.loads(slot["args"] or "{}")
                    except ValueError:
                        pass
                    calls.append(item)
                yield StreamEvent(tool_calls=calls)
            self._log_call(
                operation, model, start, tokens_in=done_in, tokens_out=done_out,
                thinking_ms=(
                    (first_text_at - stream_t0) * 1000
                    if (first_text_at and saw_thinking)
                    else 0.0
                ),
                first_char_ms=(
                    (first_text_at - start) * 1000 if first_text_at else 0.0
                ),
                thinking_chars=thinking_chars,
                cache_hit=cache_hit,
                cache_miss=cache_miss,
            )
            yield StreamEvent(
                is_done=True, tokens=done_out, tokens_in=done_in,
                finish_reason=done_fr,
            )
        except Exception as e:  # noqa: BLE001 — 归一目标外的异常原样重抛（_raise_normalized 尾行 raise）
            if isinstance(e, AIThinkingTimeoutError):
                # 判死失败行也带思考元数据（评审 P3a）：观测面最需要的场景
                self._log_call(operation, model, start, error=e,
                               thinking_ms=e.seconds * 1000, thinking_chars=thinking_chars)
            else:
                self._log_call(operation, model, start, error=e)
            self._raise_normalized(e)

class AnthropicChatProvider(_ChatProviderBase):
    """Anthropic transport：thinking_delta、text_delta、内联 think。"""

    async def chat(
        self,
        model: str,
        system: str,
        messages: list[dict[str, str]],
        max_tokens: int = 1024,
        usage: dict | None = None,
        operation: str = "",
        meta: dict | None = None,
        **kwargs: Any,
    ) -> str:
        """Non-streaming. Returns full response text.

        usage: 可选 dict，调用成功后填充 {"tokens_in", "tokens_out"}，供 TokenLog 记录。
        operation: 业务动作名（backend-logging D7 留痕行用，与 TokenLog 同名）。
        meta: 可选 dict，调用成功后填充 {"finish_reason"/"stop_reason"}——拆书截断
        判定（c-deconstruct-resilience：finish_reason=length 不得原样重试）依赖它；
        不传则零行为变化。
        """
        model = self.resolve(model)
        start = time.perf_counter()
        kwargs.pop("json_mode", None)  # Anthropic 无 response_format，靠 prompt + 归一化兜底
        kwargs = self._anthropic_kwargs(kwargs)
        kwargs = self._with_thinking_disabled(kwargs)
        attempt = 1
        try:
            response = await self._guarded(
                self._client.messages.create(
                    model=model,
                    system=system,
                    messages=messages,
                    max_tokens=max_tokens,
                    **kwargs,
                )
            )
        except Exception as e:  # noqa: BLE001 — 端点不认 thinking 时去掉再试一次
            if isinstance(e, AITimeoutError):
                self._log_call(operation, model, start, error=e, attempt=attempt)
                raise  # 网络层失败不做 thinking 重试
            if "thinking" in kwargs and self._is_thinking_rejection(e):
                self._remember_thinking_rejection(kwargs.get("thinking"))
                self._log_call(operation, model, start, error=e, attempt=attempt)
                kwargs.pop("thinking", None)
                extra_body = kwargs.get("extra_body")
                if isinstance(extra_body, dict):
                    self._strip_thinking_from(extra_body)  # reasoning_effort 一并去参
                attempt = 2
                try:
                    response = await self._guarded(
                        self._client.messages.create(
                            model=model,
                            system=system,
                            messages=messages,
                            max_tokens=max_tokens,
                            **kwargs,
                        )
                    )
                except Exception as e2:  # noqa: BLE001 — 去参重试再失败也留痕（评审 P2）
                    self._log_call(operation, model, start, error=e2, attempt=attempt)
                    raise
            else:
                self._log_call(operation, model, start, error=e, attempt=attempt)
                raise
        if usage is not None:
            u = getattr(response, "usage", None)
            # Anthropic 的 input_tokens **不含**缓存命中/写入的部分，二者另字段计。
            # 漏掉它们会让「同一模板重复调用」的输入被系统性少算
            # （实测同一 prompt：首调 913；二次 145 + cache_read 768 = 仍 913）。
            usage["tokens_in"] = (
                (getattr(u, "input_tokens", 0) or 0)
                + (getattr(u, "cache_read_input_tokens", 0) or 0)
                + (getattr(u, "cache_creation_input_tokens", 0) or 0)
            )
            usage["tokens_out"] = getattr(u, "output_tokens", 0) or 0
        if meta is not None:
            meta["stop_reason"] = getattr(response, "stop_reason", None)
        for block in response.content:
            if getattr(block, "type", "") == "text" and block.text:
                self._log_call(
                    operation, model, start,
                    tokens_in=(usage or {}).get("tokens_in", 0),
                    tokens_out=(usage or {}).get("tokens_out", 0),
                    attempt=attempt,
                )
                # 内联思考剥离（c-prose-generation-headroom）：anthropic 端点
                # 思考关断时可能把 `<think>` 内联进 text 块；非该形态原样返回
                return strip_inline_think(block.text)
        # 无 text 块（偶发：预算全用在思考 / 供应商只回 thinking）——
        # 明确报错让上层可重试，**不得静默返回空串**（会被当成「非法 JSON」）；
        # ok 行在文本确认后落（评审 P3：先记 ok 再抛错会让日志与调用方 _fail 矛盾）
        blocks = [getattr(b, "type", "?") for b in (response.content or [])]
        self._log_call(
            operation, model, start,
            tokens_in=(usage or {}).get("tokens_in", 0),
            tokens_out=(usage or {}).get("tokens_out", 0),
            attempt=attempt,
            error=ValueError("模型未返回文本内容"),
        )
        raise ValueError(
            f"模型未返回文本内容（返回块：{blocks or '空'}，stop_reason="
            f"{getattr(response, 'stop_reason', '?')}），请重试"
        )

    async def chat_stream(
        self,
        model: str,
        system: str,
        messages: list[dict[str, Any]],
        max_tokens: int = 4096,
        operation: str = "",
        first_content_timeout: float | None = None,
        tools: list[dict[str, Any]] | None = None,
        **kwargs: Any,
    ) -> AsyncIterator[StreamEvent]:
        """Streaming chat. Yields StreamEvent with text, is_done, tokens.

        operation: 业务动作名（backend-logging D7 留痕行用，与 TokenLog 同名）。
        first_content_timeout: 首个正文 delta 前的总时长上限（秒；None/0＝不设，
        openai/anthropic 两分支同构实现）——超时抛 AIThinkingTimeoutError，供
        「思考太久即失败」（c-prose-thinking-timeout）。
        tools: 原生 function calling 工具表（c-agent-harness tasks 3.1，openai
        兼容分支；openai_spec() 形态数组）——模型返回结构化 tool_calls 时按
        流内 index 聚合后以独立 StreamEvent(tool_calls=…) 产出（is_done 之前）；
        思考（reasoning_content）与工具调用并行流出，两通道互不挤占。
        """
        model = self.resolve(model)
        start = time.perf_counter()
        kwargs = self._anthropic_kwargs(kwargs)
        kwargs = self._with_thinking_disabled(kwargs)
        # 首字守卫（与 openai 分支同构，c-prose-thinking-timeout）：思考期只有
        # thinking_delta，read 超时（相邻事件间隔口径）打不到——核对首个
        # text_delta 前的总时长。时钟含建连与至多一次思考拒参重开＝作者真实
        # 等待；判死后 async with 退出即关流。
        first_started = time.monotonic() if first_content_timeout else 0.0
        first_deadline = (
            first_started + first_content_timeout if first_content_timeout else None
        )
        # 思考元数据累积上提（评审 P3a，与 openai 分支同构）
        thinking_chars = 0
        saw_thinking = False
        try:
            # 思考参数被拒只会发生在开流（请求体校验），流中途不会冒这类错——
            # 去参重开一次流不会重复产出（c-thinking-config；此前此路径无重试，
            # 开思考后 anthropic 兼容端点拒缺 budget_tokens 会硬失败）
            for attempt in (1, 2):
                try:
                    async with self._client.messages.stream(
                        model=model,
                        system=system,
                        messages=messages,
                        max_tokens=max_tokens,
                        timeout=_to_sdk_timeout("anthropic", _stream_timeout()),
                        **kwargs,
                    ) as stream:
                        tokens_in = 0
                        tokens_fr = ""  # 终止原因（c-shortfall-refill 遥测）
                        # 思考呈现可观测（c-thinking-display 2.5）＋用量补漏
                        # （2.6）：tokens_out 以 message_delta.usage 为准——
                        # MiniMax anthropic 端点只在 message_delta 带回
                        # output_tokens，message_stop 无 usage（实测恒 0）；
                        # 官方 anthropic 流同字段累计值，末条即全量
                        stream_t0 = time.perf_counter()
                        first_text_at: float | None = None
                        tokens_out_seen = 0
                        # 内联思考剥离（c-prose-generation-headroom，与 openai
                        # 分支同构）：MiniMax anthropic 端点思考关断时把
                        # `<think>` 内联进 text_delta；思考段零产出且不撤守卫
                        stripper = _InlineThinkStripper()
                        async for event in stream:
                            if (
                                first_deadline is not None
                                and time.monotonic() >= first_deadline
                            ):
                                raise AIThinkingTimeoutError(
                                    time.monotonic() - first_started
                                )
                            if event.type == "message_start":
                                usage = getattr(event.message, "usage", None)
                                tokens_in = getattr(usage, "input_tokens", 0) or 0
                            elif event.type == "content_block_delta":
                                delta_type = getattr(event.delta, "type", "")
                                if delta_type == "thinking_delta":
                                    # 思考事件通道（c-thinking-display）：
                                    # thinking_delta 原样透出，不构成首字
                                    t = getattr(event.delta, "thinking", "") or ""
                                    if t:
                                        saw_thinking = True
                                        thinking_chars += len(t)
                                        yield StreamEvent(thinking=t)
                                elif delta_type == "text_delta":
                                    prose = stripper.feed(event.delta.text)
                                    if stripper.thinking:
                                        saw_thinking = True
                                        for tp in stripper.thinking:
                                            thinking_chars += len(tp)
                                            yield StreamEvent(thinking=tp)
                                        stripper.thinking.clear()
                                    if prose:
                                        if first_text_at is None:
                                            first_text_at = time.perf_counter()
                                        first_deadline = None  # 首个正文片段已到
                                        yield StreamEvent(text=prose)
                            elif event.type == "message_delta":
                                # 终止原因在 message_delta.stop_reason（c-shortfall-refill）
                                sr = getattr(
                                    getattr(event, "delta", None), "stop_reason", None
                                )
                                if sr:
                                    tokens_fr = sr
                                u = getattr(event, "usage", None)
                                if u and getattr(u, "output_tokens", 0):
                                    tokens_out_seen = u.output_tokens
                            elif event.type == "message_stop":
                                tail = stripper.finish()
                                if tail:
                                    if first_text_at is None:
                                        first_text_at = time.perf_counter()
                                    first_deadline = None
                                    yield StreamEvent(text=tail)
                                tokens = tokens_out_seen
                                if hasattr(event, "usage") and event.usage:
                                    tokens = tokens or event.usage.output_tokens
                                self._log_call(
                                    operation, model, start,
                                    tokens_in=tokens_in, tokens_out=tokens,
                                    thinking_ms=(
                                        (first_text_at - stream_t0) * 1000
                                        if (first_text_at and saw_thinking)
                                        else 0.0
                                    ),
                                    first_char_ms=(
                                        (first_text_at - start) * 1000
                                        if first_text_at
                                        else 0.0
                                    ),
                                    thinking_chars=thinking_chars,
                                )
                                yield StreamEvent(
                                    is_done=True, tokens=tokens, tokens_in=tokens_in,
                                    finish_reason=tokens_fr,
                                )
                    break
                except Exception as e:  # noqa: BLE001 — 端点不认思考参数时去参重开一次
                    if isinstance(e, AIThinkingTimeoutError):
                        raise  # 首字判死≠拒参：流中途裁决不可重开（重开＝再烧一遍；消息含「thinking」会被下方模糊匹配误判）
                    if (
                        attempt == 1
                        and "thinking" in kwargs
                        and self._is_thinking_rejection(e)
                    ):
                        self._remember_thinking_rejection(kwargs.get("thinking"))
                        self._log_call(
                            operation, model, start, error=e, attempt=attempt
                        )  # 被拒的首次开流留痕（评审 P2）；重开再败由外层统一记录
                        kwargs.pop("thinking", None)
                        extra_body = kwargs.get("extra_body")
                        if isinstance(extra_body, dict):
                            self._strip_thinking_from(extra_body)
                        continue
                    raise
        except Exception as e:  # noqa: BLE001 — 归一目标外的异常原样重抛（_raise_normalized 尾行 raise）
            if isinstance(e, AIThinkingTimeoutError):
                # 判死失败行也带思考元数据（评审 P3a）
                self._log_call(operation, model, start, error=e,
                               thinking_ms=e.seconds * 1000, thinking_chars=thinking_chars)
            else:
                self._log_call(operation, model, start, error=e)
            self._raise_normalized(e)
