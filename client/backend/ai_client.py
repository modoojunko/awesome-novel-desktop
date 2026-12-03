# backend/ai_client.py
"""AI client — provider-agnostic. Supports Anthropic and OpenAI API formats.

C/S 模式下从本地 config.json 动态读取 API Key/Base URL/Model，而不是从 config.py。
"""

import contextvars
import inspect
import json
import logging
import os
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, replace
from typing import Any
from urllib.parse import urlsplit

import httpx
from anthropic import APIConnectionError as AnthropicConnectionError
from anthropic import APIStatusError as AnthropicStatusError
from anthropic import APITimeoutError as AnthropicTimeoutError
from anthropic import AsyncAnthropic
from anthropic import Timeout as AnthropicTimeout
from openai import APIConnectionError as OpenAIConnectionError
from openai import APIStatusError as OpenAIStatusError
from openai import APITimeoutError as OpenAITimeoutError
from openai import AsyncOpenAI
from openai import Timeout as OpenAITimeout
from sqlalchemy import select

from ai_providers import ProviderCapabilities, ThinkingStyle, capabilities_for
from api_configs.connection import normalize_openai_base
from api_configs.crypto import decrypt_api_key
from api_configs.vendor import (
    gemini_effort,
    is_opencode_base,
    opencode_identity_headers,
)
from db import async_session
from models.api_config import ApiConfig
from models.project import Novel
from models.user import User

# 判定/短答复类调用默认**关闭思考**：实测（DeepSeek anthropic 端点）延迟
# 10s→1.4s、输出 tokens 2079→203；个别端点不认这个字段则去掉后重试一次，
# 并把该 base 记下来不再重复尝试。
_THINKING_UNSUPPORTED_BASES: set[str] = set()
# disabled 被**值级**打回的端点（GLM-5.3 系强制思考）：「关」以 enabled＋low 替代
# （GLM 迁移指引口径）；替代再被拒则升级进 _THINKING_UNSUPPORTED_BASES（不发参）
_THINKING_FORCED_BASES: set[str] = set()

# 端点明确拒绝 tools 的 base（c-agent-native-tools 运行时降级）：进程内记住，
# 后续 AIClient 同 base 直接按 native_tools=false 走文本兜底；不依赖模型配置。
_NATIVE_TOOLS_UNSUPPORTED_BASES: set[str] = set()


def forget_native_tools_unsupported(base_url: str | None = None) -> None:
    """清运行时 tools 拒绝记忆（配置变更/显式重置时调用）。

    base_url=None 清全部；给定时只清该 base。配置改了 key/model/格式后允许重新
    尝试 native tools，不必重启进程。
    """
    if base_url:
        _NATIVE_TOOLS_UNSUPPORTED_BASES.discard(base_url)
    else:
        _NATIVE_TOOLS_UNSUPPORTED_BASES.clear()
_THINKING_DISABLED = {"type": "disabled"}

# 超时纪律（ai-client-timeout-and-usage-accounting D1）：不依赖 SDK 默认
# （600s + 重试，最坏一次点击 ~20 分钟）。read=90 覆盖判定类 4096 tokens
# 生成上限；流式 read 是「相邻事件间隔」上限而非总时长，长文持续出 chunk
# 不受影响，供应商挂起 120s 内判死。max_retries=1 收敛最坏等待 ≈3 分钟。
_CHAT_TIMEOUT = httpx.Timeout(connect=10.0, read=90.0, write=30.0, pool=10.0)

# 原生 function calling 能力已收口到 ai_providers.profiles（ProviderCapabilities）：
# vendor 差异只在能力描述里声明，AIClient/harness 不再按 vendor 字符串分支。
_STREAM_READ_TIMEOUT = 120.0

# 流式首字守卫（c-prose-thinking-timeout）：开思考后「思考」与正文共用 max_tokens
# 预算，reasoning delta 一直滴、read 超时（相邻事件间隔口径）永远打不到——实测
# effort=max 180s 烧光 8192 预算、正文零字（llm.log 指纹 tokens_out=8192 顶格）。
# 首个正文 delta 前的总时长超过该值即按失败收场；首字到达后守卫即撤，长文不受影响。
FIRST_CONTENT_TIMEOUT = 90.0

# 网络层失败（超时/连接不通）——归一为 AITimeoutError 对外统一语义。
_NETWORK_ERRORS: tuple[type[Exception], ...] = (
    OpenAITimeoutError,
    OpenAIConnectionError,
    AnthropicTimeoutError,
    AnthropicConnectionError,
    httpx.TimeoutException,
)


class AITimeoutError(Exception):
    """AI 调用网络层失败（超时/连接不通）——区别于供应商拒绝业务参数。"""


class AIThinkingTimeoutError(AITimeoutError):
    """首字守卫超时：流上有动静但迟迟不出正文（多为思考强度过高烧光输出预算）。

    归一出口按 AITimeoutError 语义原样放行（不在 _NETWORK_ERRORS 内），调用方
    以子类先行捕获给出可读文案；seconds＝判死时刻的**实测**等待秒数（守卫在
    deadline 过线后的下一个流事件才落刀，实测可略超配置上限），作文案与测试取值。"""

    def __init__(self, seconds: float) -> None:
        self.seconds = seconds
        super().__init__(f"thinking timeout: no prose within {seconds:g}s")


class AIRequestError(Exception):
    """上游 HTTP 层拒绝且可归因（404/405＝地址/接口格式不对）——区别于网络层 AITimeoutError。"""


class ToolsUnsupportedError(AIRequestError):
    """端点明确拒绝 tools 参数（不支持原生 function calling）。

    harness 捕获后切文本兜底并重试本轮；客户端同时把该 base_url 记为
    native_tools=false，后续请求不再先发 tools。
    """


# 上游 HTTP 拒绝（非网络层）：仅 404/405 归一化文案（内测 405 案），其余状态保持
# SDK 原始报错透传——避免把供应商的业务 4xx（限流/参数/鉴权细节）改写成二手信息。
_UPSTREAM_STATUS_ERRORS: tuple[type[Exception], ...] = (
    OpenAIStatusError,
    AnthropicStatusError,
)

# backend-logging（D7）：AI 调用链留痕。每次真实调用（无论成败）一行——
# 成功 INFO、失败 WARNING 带归一化分类；正文/Key 不落日志（只记结果与计数）。
# 任务上下文（c-deconstruct-import-async 3.2）：拆书管线/建书执行体把 task（与建书 run_id）
# 放进来，`ai_call` 行带上它——建书改成后台阶段后，请求行（<300ms）与那次 23 秒的精炼
# 调用不再相邻，没有这两个键就无法把一次建书的调用串成一条证据链。
TASK_CTX: contextvars.ContextVar[dict | None] = contextvars.ContextVar("ai_task_ctx", default=None)


def task_ctx_tag() -> str:
    """ai_call 行尾的任务标记（无上下文时为空串，日志格式零变化）。"""
    ctx = TASK_CTX.get()
    if not ctx:
        return ""
    tag = f" task={ctx.get('task', '')}"
    if ctx.get("run"):
        tag += f" run={ctx['run']}"
    return tag


logger = logging.getLogger(__name__)


def _classify_error(e: Exception) -> str:
    """失败分类与 _raise_normalized 同源：超时/上游拒绝/空响应/其他。

    入参可能是归一化后的 AITimeoutError/AIRequestError（chat/chat_stream 出口），
    也可能是原始异常（_guarded 内部路径）——两类都认。"""
    if isinstance(e, (AITimeoutError, *_NETWORK_ERRORS)):
        return "timeout"
    if isinstance(e, AIRequestError):
        return "upstream_reject"
    status = getattr(e, "status_code", None)
    if isinstance(e, _UPSTREAM_STATUS_ERRORS) and status is not None:
        return f"upstream_{status}"
    if isinstance(e, ValueError):
        return "empty_response"
    return type(e).__name__


def _host_of(base_url: str) -> str:
    """供应商主机（只取 host——完整 URL 含路径与可能的 query，不进日志）。"""
    try:
        return urlsplit(base_url).hostname or "-"
    except ValueError:
        return "-"


def _upstream_route_message(exc: Exception, provider: str, base_url: str) -> str:
    """404/405 对外文案：点名实际请求地址与去处，替掉无信息量的裸 `Error code: 405 - {...}`。"""
    status = getattr(exc, "status_code", "?")
    base = (base_url or "").rstrip("/") or "（未填）"
    path = "/chat/completions" if provider == "openai" else "/v1/messages"
    fmt = "OpenAI" if provider == "openai" else "Anthropic"
    return (
        f"模型服务拒绝了请求（HTTP {status}）：当前配置（{fmt} 格式）下实际请求 "
        f"{base}{path}。请到「模型配置」核对 Base URL 与接口格式是否和厂商文档一致"
        "——常见原因是 Base URL 填成了网站地址，或该地址不提供对话接口。"
    )


def _stream_timeout() -> httpx.Timeout:
    return httpx.Timeout(
        connect=10.0, read=_STREAM_READ_TIMEOUT, write=30.0, pool=10.0
    )


# anthropic ≥1.4 把传输层从 httpx 换成 httpx2，并主动拒收任何 MRO 根模块为 httpx
# 的对象（实测构造与请求两级都抛 TypeError）；openai ≥3 传输层同样迁到 httpx2
# （自家 Timeout 即 httpx2.Timeout），当前版本尚容忍 httpx.Timeout。两个 provider
# 都统一换算成各自 re-export 的 Timeout 类：anthropic 是硬要求，openai 是同口径
# 防御（防其后续收紧）。旧版 SDK 的 Timeout 就是 httpx.Timeout，同一写法等价，
# 故不需要按版本分支。逐相位换算以保住 connect/read 的不同口径。
_SDK_TIMEOUTS: dict[str, Any] = {"anthropic": AnthropicTimeout, "openai": OpenAITimeout}


def _to_sdk_timeout(provider: str, t: Any) -> Any:
    """把超时换算成该 provider 传输栈认得的 Timeout 对象。"""
    if not isinstance(t, httpx.Timeout):
        return t  # 非 httpx.Timeout（如秒数）SDK 本来就认，原样透传
    cls = _SDK_TIMEOUTS[provider]
    return cls(connect=t.connect, read=t.read, write=t.write, pool=t.pool)


@dataclass
class StreamEvent:
    text: str = ""
    # 思考增量通道（c-thinking-display）：与正文分流的独立类别——同一结构新字段
    # 而非子类，未升级的调用方按 falsy 天然忽略（正文流/完成事件零行为变化）。
    # 三来源统一走此字段：openai 内联 <think>（剥离状态机边剥边透出）、
    # openai reasoning_content 增量、anthropic thinking_delta。
    # 思考事件不构成首字、不撤首字守卫；交付正文零思考的口径不变。
    thinking: str = ""
    is_done: bool = False
    # 输出侧 tokens（c-ai-usage-correctness：语义收窄，OpenAI 流不再误记 total）
    tokens: int = 0
    # 输入侧 tokens（anthropic=message_start.input_tokens；OpenAI=prompt_tokens）
    tokens_in: int = 0
    # 终止原因（c-shortfall-refill 遥测）：openai=choices[].finish_reason、
    # anthropic=message_delta.delta.stop_reason；length＝输出预算耗尽截断，
    # 供「撞预算截断」与「模型自愿写短」分桶；供应商未回传＝空串（unknown 桶）
    finish_reason: str = ""
    # 原生 function calling（c-agent-harness tasks 3.1）：chat_stream(tools=…)
    # 时供应商返回的结构化调用——按流内 index 聚合完成（name/arguments 分片
    # 拼接、arguments 已解析为 dict；解析失败保留 args_raw）。文本协议路径
    # 恒 None，调用方按 falsy 天然忽略。
    tool_calls: list[dict] | None = None
    error: str = ""


# ── 内联思考剥离（c-inline-think-strip）─────────────────────────────────
# MiniMax M2/M3 系（OpenAI 协议原生格式）把思考以 `<think>…</think>` 内联在
# content 交付（官方文档明示需手动解析）；这是 openai 路径交付前的卫生层。
# c-thinking-display 起：剥离段不再即攒即弃，滑窗外增量经 `thinking` 列表
# 透出为思考事件；PASSING 态亦扫描中段再开标签（M2 系交错思考官方口径，
# think→正文→think 不把第二段思考漏进交付文本）。
_THINK_OPEN = "<think>"
_THINK_CLOSE = "</think>"


class _InlineThinkStripper:
    """跨 chunk 的内联思考剥离状态机。

    HOLDING：以「缓冲是否为 `<think>` 的前缀」判定——凑齐完整开标签转
    STRIPPING；仍可能是前缀（如 "<th"）继续攒；一旦偏离（首个字符 ≠ "<"
    即命中）缓冲整体放行转 PASSING，普通模型首 chunk 零延迟直通；
    STRIPPING：思考段滑窗外增量透出进 `thinking` 列表（调用方逐 chunk
    排空），仅保留尾部 ≤len(闭标签)-1 字符滑窗防 `</think>` 裂在 chunk
    边界，内存有界；PASSING：直通，但以 ≤len(开标签)-1 字符尾部扣留扫描
    中段再开标签（M2 系交错思考：正文后再开 `<think>` 转回 STRIPPING，
    第二段思考不漏进交付文本——尾部扣留仅发生在疑似标签前缀时，普通
    正文仍零延迟直通）。
    流结束仍 HOLDING＝余量按非思考形态交付（未凑齐完整开标签即永不命中
    剥离形态，如 "<th" 截断流）；仍 STRIPPING＝整段按思考处理不交付
    （未闭合兜底，空产物由既有重试/报错路径接管）；PASSING 尾部扣留
    余量按正文交付。内部异常按原始文本兜底——净化尽力而为，不得毁掉
    正常生成。流式逐 chunk feed、非流式 strip_inline_think 一次喂入，
    共用同一核心防双实现漂移。
    """

    def __init__(self) -> None:
        self._mode = "holding"
        self._buf = ""
        self._tail = ""  # PASSING 态的疑似标签前缀扣留（≤len(开标签)-1）
        self._broken = False
        # 思考增量透出（c-thinking-display）：滑窗外增量逐段追加，调用方
        # 每 chunk 后排空；与正文放行共用边界处理，防双实现漂移
        self.thinking: list[str] = []

    def _flush_close(self) -> str:
        """在当前缓冲上找闭标签：未闭合→滑窗外增量透出、保留尾部滑窗（防
        标签裂边界）；闭合→闭标签前思考段透出、余量转 PASSING 放行。"""
        end = self._buf.find(_THINK_CLOSE)
        if end < 0:
            keep = len(_THINK_CLOSE) - 1
            if len(self._buf) > keep:
                self.thinking.append(self._buf[:-keep])
                self._buf = self._buf[-keep:]
            return ""
        self._mode = "passing"
        if end:
            self.thinking.append(self._buf[:end])
        out = self._buf[end + len(_THINK_CLOSE):]
        self._buf = ""
        return out

    def _pass_scan(self, chunk: str) -> str:
        """PASSING 态直通＋中段开标签扫描：疑似 `<think>` 前缀的尾部扣留，
        凑齐完整开标签转 STRIPPING（余量进剥离段）。"""
        self._tail += chunk
        out = ""
        while True:
            i = self._tail.find(_THINK_OPEN)
            if i < 0:
                keep = 0
                for k in range(min(len(_THINK_OPEN) - 1, len(self._tail)), 0, -1):
                    if _THINK_OPEN.startswith(self._tail[-k:]):
                        keep = k
                        break
                cut = len(self._tail) - keep
                out += self._tail[:cut]
                self._tail = self._tail[cut:]
                return out
            out += self._tail[:i]
            self._buf = self._tail[i + len(_THINK_OPEN):]
            self._tail = ""
            self._mode = "stripping"
            return out + self._flush_close()

    def feed(self, chunk: str) -> str:
        """喂入一个增量，返回本次可放行的正文（思考段走 `thinking` 列表）。"""
        if self._broken:
            return chunk
        if not chunk:
            return ""
        try:
            if self._mode == "passing":
                return self._pass_scan(chunk)
            if self._mode == "holding":
                self._buf += chunk
                if self._buf.startswith(_THINK_OPEN):
                    # 判明内联思考：本 chunk 余量（摘除开标签）就地进剥离段
                    self._mode = "stripping"
                    self._buf = self._buf[len(_THINK_OPEN):]
                    return self._flush_close()
                if (
                    len(self._buf) < len(_THINK_OPEN)
                    and _THINK_OPEN.startswith(self._buf)
                ):
                    return ""  # 仍可能是开标签前缀（如 "<th"），继续攒
                # 判明非思考形态：全部放行——首个字符 ≠ "<" 时零延迟直通
                self._mode = "passing"
                self._tail = ""
                out, self._buf = self._buf, ""
                return self._pass_scan(out)
            # stripping：先累积本 chunk 再找闭标签
            self._buf += chunk
            return self._flush_close()
        except Exception:  # noqa: BLE001 — 异常按原始交付兜底（spec 行为钉）
            self._broken = True
            self._buf = ""
            self._tail = ""
            return chunk

    def finish(self) -> str:
        """流结束收尾：返回剩余应交付的正文（见类注的未闭合/短文本兜底）。"""
        if self._broken:
            return ""
        if self._mode == "holding":
            out, self._buf = self._buf, ""
            self._mode = "passing"
            return out
        out, self._tail = self._tail, ""  # PASSING 尾部扣留余量按正文交付
        self._mode = "passing"
        self._buf = ""
        return out


def strip_inline_think(text: str) -> str:
    """非流式出口的内联思考剥离：一次喂入＋收尾，与流式共用状态机。"""
    if not text or not text.startswith(_THINK_OPEN):
        return text
    s = _InlineThinkStripper()
    return s.feed(text) + s.finish()


# ── 会话内 API 调用归集（c-writing-agent 反馈流：思考/工具/模型调用全可见）────
# contextvar 让同一任务（loop → run_tool → 草稿核心 client.chat）内的 provider
# 调用自归集；循环侧 begin/drain 成对使用——无人收集时零开销（不 append）。
_API_CALLS_CV: contextvars.ContextVar[list[dict] | None] = contextvars.ContextVar(
    "ai_api_calls", default=None
)


def api_calls_begin() -> None:
    """开启本任务内的 API 调用归集（循环每个工具步前调用）。"""
    _API_CALLS_CV.set([])


def api_calls_drain() -> list[dict]:
    """取走并清空自 begin 以来的调用记录（op/model/耗时/tokens/成败）。"""
    buf = _API_CALLS_CV.get()
    _API_CALLS_CV.set(None)
    return list(buf) if buf else []


class _ChatProviderBase:
    """Provider transport base（c-agent-native-tools 分层）。

    transport 类只承载 openai/anthropic 的请求/事件流差异；共享能力（思考参数、
    日志、错误归一、SDK client）仍由 AIClient 门面提供。provider 通过 __getattr__
    把未定义属性转发给门面，既避免重复实现，也保持测试可直接替换 AIClient._client/
    _log_call 等钩子的兼容性。
    """

    def __init__(self, facade: "AIClient") -> None:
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




class AIClient:
    """Provider-agnostic AI client.

    Config (api_key, base_url, model) is passed at construction time.
    Use get_ai_client_for_user() to create one from DB, or get_ai_client()
    for the backward-compatible singleton with DB-first + config.json fallback.
    """

    def __init__(
        self,
        api_key: str = "",
        base_url: str = "",
        model: str = "deepseek-v4-flash",
        api_format: str | None = None,
        timeout: httpx.Timeout | None = None,
        max_retries: int = 1,
        vendor: str = "",
        thinking_enabled: bool = False,
        thinking_effort: str = "low",
    ):
        self._provider = "anthropic"  # default
        self._client: Any | None = None
        self._model = model
        self._base_url = base_url
        # 留痕行身份字段（c-llm-call-log）：ApiConfig.vendor，工厂层传入；
        # `__new__` 直装的测试实例可无此属性，_log_call 侧 getattr 兜底
        self._vendor = vendor or ""
        # 思考参数（c-thinking-config）：ApiConfig 落库的两字段随客户端下发；
        # 未传（旧兜底路径）＝关思考，与既有行为等价
        self._thinking_enabled = bool(thinking_enabled)
        self._thinking_effort = thinking_effort or "low"
        self._init_client(api_key, base_url, api_format, timeout, max_retries)
        # 能力描述（c-agent-native-tools）：vendor 差异唯一收口点；__new__ 直装的
        # 测试实例可无此属性，capabilities() 会按当前属性懒派生。
        self._caps = capabilities_for(
            vendor=self._vendor,
            provider=self._provider,
            model=self._model,
            base_url=self._base_url,
        )

    def _init_client(
        self,
        api_key: str,
        base_url: str,
        api_format: str | None = None,
        timeout: httpx.Timeout | None = None,
        max_retries: int = 1,
    ):
        """Initialize the underlying API client with the given credentials.

        api_format 显式优先（"openai" | "anthropic"）；None 时退回旧版行为：
        按 base_url 含 "anthropic" 推断（存量 User.api_key / config.json 兜底路径
        无格式信息，保持原推断）。
        timeout/max_retries 显式设置，不依赖 SDK 默认（600s×重试）。
        """
        if not api_key:
            raise ValueError("未配置 API Key，请在设置页面填写")

        provider = "anthropic" if (
            api_format == "anthropic"
            or (api_format is None and "anthropic" in base_url.lower())
        ) else "openai"

        common = {
            "timeout": _to_sdk_timeout(provider, timeout or _CHAT_TIMEOUT),
            "max_retries": max_retries,
        }
        # c-modelconfig-gemini-go：OpenCode 订阅网关身份头（会话标识＋产品 UA）——
        # 生成与探针（connection.py）同口径；非该网关 SHALL NOT 附带
        if is_opencode_base(base_url):
            common["default_headers"] = opencode_identity_headers(api_key, base_url)
        if provider == "anthropic":
            self._provider = "anthropic"
            kwargs = {"api_key": api_key, **common}
            if base_url:
                kwargs["base_url"] = base_url
            self._client = AsyncAnthropic(**kwargs)
        else:
            self._provider = "openai"
            kwargs = {"api_key": api_key, **common}
            if base_url:
                # SDK 以 base_url 直拼请求路径、不自补版本段——裸域名会打到官方
                # 404 或中转站网页壳（2026-10-09 kakou 案）。与探测链路同源归一
                # （connection.normalize_openai_base）；_base_url 同步成归一形，
                # 留痕行与禁思考记忆（_THINKING_UNSUPPORTED_BASES）才和实际请求
                # base 同一形态。anthropic 分支不归一（惯例相反：SDK 自拼 /v1/…）
                base_url = normalize_openai_base(base_url)
                kwargs["base_url"] = base_url
                self._base_url = base_url
            self._client = AsyncOpenAI(**kwargs)

    def _raise_normalized(self, e: Exception) -> None:
        """异常归一：网络层 → AITimeoutError；上游 404/405 → AIRequestError；其余原样上抛。

        属性只在 404/405 分支读取——业务异常（含裸实例测试路径）不触碰 provider/base_url。
        """
        if isinstance(e, _NETWORK_ERRORS):
            raise AITimeoutError(f"AI 服务连接超时或失败：{e}") from e
        if isinstance(e, _UPSTREAM_STATUS_ERRORS) and getattr(e, "status_code", None) in (
            404,
            405,
        ):
            raise AIRequestError(
                _upstream_route_message(e, self._provider, self._base_url)
            ) from e
        raise e

    async def _guarded(self, coro):
        """网络层失败归一为 AITimeoutError；上游 404/405 归一为 AIRequestError（可诊断）。"""
        try:
            return await coro
        except Exception as e:  # noqa: BLE001 — 归一目标外的异常原样重抛（_raise_normalized 尾行 raise）
            self._raise_normalized(e)

    def _log_call(
        self,
        operation: str,
        model: str,
        start: float,
        *,
        tokens_in: int | None = None,
        tokens_out: int | None = None,
        error: Exception | None = None,
        attempt: int = 1,
        thinking_ms: float | None = None,
        first_char_ms: float | None = None,
        thinking_chars: int | None = None,
        cache_hit: int | None = None,
        cache_miss: int | None = None,
    ) -> None:
        """一次 provider 调用出口的留痕行（D7）：成功 INFO / 失败 WARNING。

        operation 由调用方传入（与 TokenLog 同名）；不落 API Key 与正文——
        请求侧只计字符数由调用方掌握，本行只含结果与计数。error 截 200 字符
        （httpx 异常文本含上游 URL，无 Key——header 鉴权）。
        思考元数据（c-thinking-display 2.5）仅成功行携带：thinking_ms＝流内
        思考期时长（无思考＝0）、first_char_ms＝调用起点至首个正文片段
        （含拒参重开）、thinking_chars＝思考增量字符数；思考全文不落日志。
        """
        duration_ms = (time.perf_counter() - start) * 1000
        _calls = _API_CALLS_CV.get()
        if _calls is not None:
            _calls.append(
                {
                    "op": operation or "-",
                    "model": model,
                    "ms": int(duration_ms),
                    "tokens_in": int(tokens_in or 0),
                    "tokens_out": int(tokens_out or 0),
                    "ok": error is None,
                }
            )
        op = operation or "-"
        mdl = model or self._model or "-"
        vendor = getattr(self, "_vendor", "") or "-"  # c-llm-call-log 身份字段
        host = _host_of(self._base_url)
        if error is None:
            meta = ""
            if thinking_ms is not None:
                meta = (
                    f" thinking_ms={thinking_ms:.0f}"
                    f" first_char_ms={first_char_ms or 0.0:.0f}"
                    f" thinking_chars={thinking_chars or 0}"
                )
            # 缓存命中留痕（c-agent-prompt-cache）：DeepSeek 等返回才记，未返回不加
            cache_meta = (
                f" cache_hit={int(cache_hit)} cache_miss={int(cache_miss)}"
                if cache_hit is not None and cache_miss is not None
                else ""
            )
            logger.info(
                "event=ai_call op=%s model=%s vendor=%s host=%s attempt=%s duration_ms=%.0f"
                " tokens_in=%d tokens_out=%d result=ok%s%s%s",
                op, mdl, vendor, host, attempt, duration_ms,
                tokens_in or 0, tokens_out or 0, meta, cache_meta, task_ctx_tag(),
            )
        else:
            # 判死失败行带思考元数据（c-thinking-display 评审 P3a）：思考时长/字数
            # 是判死场景最需要的观测面；其余失败不携带（无思考语境）
            meta = (
                f" thinking_ms={thinking_ms:.0f} thinking_chars={thinking_chars or 0}"
                if thinking_ms is not None
                else ""
            )
            logger.warning(
                "event=ai_call op=%s model=%s vendor=%s host=%s attempt=%s duration_ms=%.0f"
                " result=%s error=%s%s%s",
                op, mdl, vendor, host, attempt, duration_ms,
                _classify_error(error), str(error)[:200], meta, task_ctx_tag(),
            )

    def _supports_temperature(self) -> bool:
        """Anthropic 1.x SDK 的 messages.create 不再接受 temperature（须走 extra_body）。"""
        cached = getattr(self, "_temp_supported", None)
        if cached is None:
            try:
                cached = "temperature" in inspect.signature(
                    self._client.messages.create
                ).parameters
            except (TypeError, ValueError, AttributeError):
                cached = True
            self._temp_supported = cached
        return cached

    def _thinking_params(self) -> dict[str, Any]:
        """按配置构造思考参数（c-thinking-config，原「默认关思考」语义的推广）。

        开＝thinking:{type:enabled}＋reasoning_effort（GLM-5.3 契约顶层参数）；
        **vendor 分叉（2026-11-16）**：GLM 的 openai 兼容端点（coding/paas）实测
        顶层 reasoning_effort 会**静默吞掉** reasoning_content 流（不报错、工具
        调用照常）——档位嵌套进 thinking{} 才照常流出（探针矩阵四形态对照）；
        方舟等 vendor 扁平形态为 2026-10-24 真机 200 实证的原样形态，不动。
        关（默认）＝_off_thinking_params。base 级进程记忆分级：UNSPORTED（连思考
        参数字段都不认）→ 什么都不发；FORCED（disabled 被**值级**打回，GLM-5.3
        实锤）→「关」以 enabled＋low 替代（GLM 迁移指引口径），替代再被拒则升级
        为 UNSPORTED。"""
        # Gemini 兼容层契约（c-modelconfig-gemini-go）：无 thinking 顶层参数——
        # 开＝reasoning_effort（档位换算 low/high 原样、深 max→high）；
        # 关＝reasoning_effort none（部分型号关不掉，表单提示已告知）
        style = self.capabilities().thinking_style
        if style == ThinkingStyle.GEMINI_EFFORT:
            if getattr(self, "_thinking_enabled", False):
                return {"reasoning_effort": gemini_effort(getattr(self, "_thinking_effort", "low"))}
            return {"reasoning_effort": "none"}
        if style == ThinkingStyle.OPENCODE_CLAUDE:
            # zen claude 上游（c-modelconfig-gemini-go 真机实证）：enabled 必须用
            # adaptive 裸形态（budget_tokens 是多余输入会被拒；经典 enabled/budget
            # 形态「not supported for this model」）；关＝disabled 形态实测可用
            if getattr(self, "_thinking_enabled", False):
                return {"thinking": {"type": "adaptive"}}
            return {"thinking": dict(_THINKING_DISABLED)}
        base = self._base_url or ""
        if base in _THINKING_UNSUPPORTED_BASES:
            return {}
        # getattr 兜底：`__new__` 直装的测试实例可无此属性（与 _vendor 同款约定）
        if getattr(self, "_thinking_enabled", False):
            effort = getattr(self, "_thinking_effort", "low") or "low"
            if style == ThinkingStyle.GLM_NESTED:
                # GLM coding 端点实测（2026-11-16，探针矩阵四形态对照）：顶层
                # reasoning_effort 被静默吞思考流（不报错、工具照常）——档位
                # 嵌套进 thinking{} 才照常流出 reasoning_content。方舟等 vendor
                # 的扁平形态为 2026-10-24 真机 200 实证的原样形态，不动。
                return {"thinking": {"type": "enabled", "reasoning_effort": effort}}
            return {"thinking": {"type": "enabled"}, "reasoning_effort": effort}
        return self._off_thinking_params()

    def _off_thinking_params(self) -> dict[str, Any]:
        """「关思考」在本端点的可发形态（完整参数组）：FORCED＝enabled＋low（最接近
        「关」的档位，GLM 迁移指引口径）；其余＝原样 disabled（UNSPORTED 已在
        _thinking_params 入口拦下）。"""
        if (self._base_url or "") in _THINKING_FORCED_BASES:
            return {"thinking": {"type": "enabled"}, "reasoning_effort": "low"}
        return {"thinking": dict(_THINKING_DISABLED)}

    def _enabled_thinking_params(self, explicit: Any) -> dict[str, Any] | None:
        """显式 enabled 的完整参数组（c-agent-thinking-effort）：未自带 effort 时按
        该配置的 `thinking_effort` 补齐——GLM 嵌套进 thinking{}（顶层会被静默吞掉），
        其余 vendor 随顶层 reasoning_effort（与配置开思考同款）。显式自带 effort 原样
        优先；已实证不支持思考参数的 base 直接不发（不再多打一次被拒请求）。"""
        base = getattr(self, "_base_url", "") or ""
        if base in _THINKING_UNSUPPORTED_BASES:
            return None
        if not isinstance(explicit, dict):
            return {"thinking": explicit}
        if explicit.get("reasoning_effort") or explicit.get("effort"):
            return {"thinking": explicit}
        effort = getattr(self, "_thinking_effort", "low") or "low"
        if self.capabilities().thinking_style == ThinkingStyle.GLM_NESTED:
            return {"thinking": {**explicit, "reasoning_effort": effort}}
        return {"thinking": explicit, "reasoning_effort": effort}

    def _explicit_thinking_params(self, explicit: Any) -> dict[str, Any] | None:
        """调用方显式传的 thinking 的完整参数组。

        c-agent-thinking-effort 起：非 disabled 形态按 `_enabled_thinking_params`
        补齐配置强度（显式自带 effort 优先）；disabled 按端点记忆折算——FORCED＝
        enabled＋low（判定类保「短平快出文本」），UNSPORTED＝None（发了也必被拒）。
        """
        style = self.capabilities().thinking_style
        if style == ThinkingStyle.GEMINI_EFFORT:
            if self._is_disabled_shaped(explicit):
                return {"reasoning_effort": "none"}
            return {"reasoning_effort": gemini_effort(getattr(self, "_thinking_effort", "low"))}
        if style == ThinkingStyle.OPENCODE_CLAUDE:
            if self._is_disabled_shaped(explicit):
                return {"thinking": dict(_THINKING_DISABLED)}
            return {"thinking": {"type": "adaptive"}}
        if not self._is_disabled_shaped(explicit):
            return self._enabled_thinking_params(explicit)
        base = self._base_url or ""
        if base in _THINKING_FORCED_BASES:
            return self._off_thinking_params()
        if base in _THINKING_UNSUPPORTED_BASES:
            return None
        return {"thinking": dict(_THINKING_DISABLED)}

    @staticmethod
    def _is_disabled_shaped(thinking: Any) -> bool:
        return isinstance(thinking, dict) and thinking.get("type") == "disabled"

    def _with_thinking_disabled(self, kwargs: dict) -> dict:
        """anthropic 直参路径的思考参数落位：thinking 走形参，reasoning_effort
        SDK 无此形参、随 extra_body 透传（GLM anthropic 兼容端点认；端点不认时
        去参重试兜底）。调用方显式传的 thinking 最优先——显式 disabled 不搭车配置
        强度；显式 enabled 未带 effort 时按配置强度补齐（_enabled_thinking_params）。"""
        if "thinking" in kwargs:
            params = self._explicit_thinking_params(kwargs.pop("thinking")) or {}
        else:
            params = self._thinking_params()
        effort = params.pop("reasoning_effort", None)
        if "thinking" in params:
            kwargs.setdefault("thinking", params["thinking"])
        if effort:
            extra = dict(kwargs.pop("extra_body", None) or {})
            extra.setdefault("reasoning_effort", effort)
            kwargs["extra_body"] = extra
        return kwargs

    def _openai_thinking_extra(self, kwargs: dict) -> dict[str, Any]:
        """openai 路径的思考参数落位（extra_body）。调用方显式传的 thinking
        最优先——显式 disabled 不搭车配置强度（判定类恒关思考）；显式 enabled
        未带 effort 时按配置强度补齐（_enabled_thinking_params）。"""
        if "thinking" in kwargs:
            return self._explicit_thinking_params(kwargs.pop("thinking")) or {}
        return self._thinking_params()

    def _strip_thinking_from(self, target: dict) -> None:
        """去参重试：thinking/reasoning_effort 全部摘除。"""
        target.pop("thinking", None)
        target.pop("reasoning_effort", None)

    def _remember_thinking_rejection(self, sent_thinking: Any) -> None:
        """按**本次被拒请求实际携带的 thinking** 分级记忆：disabled 形态＝disabled
        被值级打回（FORCED，后续以 enabled＋low 替代）；enabled/无参形态＝参数本身
        不被接受（UNSPORTED，后续不发）。替代请求再被拒时同样落到 UNSPORTED。"""
        if not self._base_url:
            return
        if self._is_disabled_shaped(sent_thinking):
            _THINKING_FORCED_BASES.add(self._base_url)
            _THINKING_UNSUPPORTED_BASES.discard(self._base_url)
        else:
            _THINKING_UNSUPPORTED_BASES.add(self._base_url)
            _THINKING_FORCED_BASES.discard(self._base_url)

    def _is_thinking_rejection(self, exc: Exception) -> bool:
        """端点在打回思考参数（去参重试的判据）。

        判据含中文「思考」与 reasoning/effort：GLM-5.3 拒关思考的报错是纯中文
        （「该模型始终思考，不支持关闭思考；请使用 low、high 或 max」），只按
        英文 thinking 判会漏——正文生成曾因此对 GLM-5.3 全挂（c-thinking-config）。"""
        low = str(exc).lower()
        return (
            "thinking" in low or "思考" in str(exc) or "reasoning" in low or "effort" in low
        )

    @staticmethod
    def _is_tools_rejection(exc: Exception) -> bool:
        """端点是否明确拒绝 tools（原生 function calling 不支持）。

        只在 400/404/405/422 上认，且报错文本须同时提到 tool/function；避免把
        普通参数错误误判成“不支持 tools”而永久降级。
        """
        status = getattr(exc, "status_code", None)
        if status not in (400, 404, 405, 422):
            return False
        low = str(exc).lower()
        return "tool" in low or "function calling" in low or "函数调用" in str(exc)

    def _remember_tools_rejection(self) -> None:
        """记住该 base 不支持 native tools：本进程后续请求直接走文本兜底。"""
        base = getattr(self, "_base_url", "") or ""
        if base:
            _NATIVE_TOOLS_UNSUPPORTED_BASES.add(base)

    def _anthropic_kwargs(self, kwargs: dict) -> dict:
        """把 Anthropic 侧不支持的入参落到 extra_body（跨 SDK 版本兼容）。"""
        temperature = kwargs.pop("temperature", None)
        if temperature is None:
            return kwargs
        if self._supports_temperature():
            kwargs["temperature"] = temperature
        else:
            extra = dict(kwargs.pop("extra_body", None) or {})
            extra["temperature"] = temperature
            kwargs["extra_body"] = extra
        return kwargs

    @property
    def model(self) -> str:
        """本客户端实际使用的模型 id（计量/日志用，勿用于业务判断）。"""
        return self._model

    def resolve(self, model_name: str) -> str:
        """Map haiku/sonnet → actual model ID.

        如果传入了自定义模型名，直接使用；否则使用配置的模型。
        """
        if model_name in ("haiku", "sonnet", "review"):
            return self._model
        return model_name

    def capabilities(self) -> ProviderCapabilities:
        """本 provider/vendor/model 的能力描述（vendor 差异唯一出口）。

        `__new__` 直装的测试实例可能没有 `_caps`：按当前属性懒派生，调用方无需
        关心具体 vendor。
        """
        caps = getattr(self, "_caps", None)
        if caps is None:
            caps = capabilities_for(
                vendor=getattr(self, "_vendor", "") or "",
                provider=getattr(self, "_provider", "") or "openai",
                model=getattr(self, "_model", "") or "",
                base_url=getattr(self, "_base_url", "") or "",
            )
            self._caps = caps
        # 运行时降级记忆（端点拒绝过 tools）：即使 profile 声明 native，也按
        # 文本兜底对外表达；新 run/新客户端同 base 直接受益。
        if (getattr(self, "_base_url", "") or "") in _NATIVE_TOOLS_UNSUPPORTED_BASES:
            caps = replace(caps, native_tools=False)
        return caps

    def supports_native_tools(self, model: str = "") -> bool:
        """原生 function calling 是否可用：能力位＋env 强制。

        env ASSISTANT_HARNESS=native|text 可强制（路由/测试用）；否则读
        `capabilities().native_tools`——vendor 差异不再在这里判断。
        """
        env = (os.environ.get("ASSISTANT_HARNESS") or "").strip().lower()
        if env == "native":
            return True
        if env == "text":
            return False
        if self._provider != "openai":
            return False
        return self.capabilities().native_tools

    def requires_reasoning_echo(self) -> bool:
        """原生 tools 历史是否必须回传 reasoning_content（能力位）。

        DeepSeek 官方要求；其它 vendor 不声明则不发未知字段。anthropic 协议的
        thinking 走签名 block，不在本口径。
        """
        return (
            getattr(self, "_provider", "") == "openai"
            and self.capabilities().reasoning_echo
        )

    def supports_latest_reminder(self) -> bool:
        """是否支持 latest_reminder 用户元信息消息（能力位）。"""
        return (
            getattr(self, "_provider", "") == "openai"
            and self.capabilities().latest_reminder
        )

    @staticmethod
    def _openai_message(m: dict[str, Any], *, echo_reasoning: bool) -> dict[str, Any]:
        """openai 消息组包：保留工具历史字段（native 多步循环必需）。

        - assistant(tool_calls) 与 tool(tool_call_id) 原样保留（OpenAI 协议校验链）
        - reasoning_content 仅在能力位允许时保留（DeepSeek 带 tools 的历史回传要求）
        """
        entry: dict[str, Any] = {
            "role": str(m.get("role") or "user"),
            "content": m.get("content") or "",
        }
        if m.get("tool_calls"):
            entry["tool_calls"] = m["tool_calls"]
        if m.get("tool_call_id"):
            entry["tool_call_id"] = m["tool_call_id"]
        if echo_reasoning and m.get("reasoning_content"):
            entry["reasoning_content"] = m["reasoning_content"]
        return entry

    def _chat_provider(self) -> _ChatProviderBase:
        """按协议选择 transport；__new__ 直装实例也能懒创建。"""
        impl = getattr(self, "_chat_impl", None)
        if impl is None:
            impl = (
                OpenAIChatProvider(self)
                if self._provider == "openai"
                else AnthropicChatProvider(self)
            )
            self._chat_impl = impl
        return impl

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
        return await self._chat_provider().chat(
            model=model,
            system=system,
            messages=messages,
            max_tokens=max_tokens,
            usage=usage,
            operation=operation,
            meta=meta,
            **kwargs,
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
        async for ev in self._chat_provider().chat_stream(
            model=model,
            system=system,
            messages=messages,
            max_tokens=max_tokens,
            operation=operation,
            first_content_timeout=first_content_timeout,
            tools=tools,
            **kwargs,
        ):
            yield ev


async def get_ai_client_for_user(user_id: str | None = None) -> AIClient:
    """Get AI client configured with a user's API settings.

    Priority:
    1. Project's configured ApiConfig (if project_id provided — see get_ai_client_for_project)
    2. Any active ApiConfig for the user
    3. Old User.api_key / api_base_url / api_model (migration fallback)
    4. config.json (legacy fallback)
    """
    try:
        async with async_session() as session:
            if user_id:
                # Check for active ApiConfig records (new system)
                # key-crypto-selfcontained：候选取全量倒序逐个解密（原 limit(1)
                # 在「最新一条死文、第二条活」时误落 User 兜底）
                result = await session.execute(
                    select(ApiConfig)
                    .where(
                        ApiConfig.user_id == user_id,
                        ApiConfig.status == "active",
                        ApiConfig.api_key != "",
                        # c-zhuque-ai-detect：朱雀检测配置不是写作大模型，兜底选取 SHALL NOT 命中
                        ApiConfig.vendor != "zhuque",
                    )
                    .order_by(ApiConfig.created_at.desc())
                )
                for cfg in result.scalars().all():
                    plain_key = decrypt_api_key(cfg.api_key)
                    if not plain_key:
                        continue
                    models_list: list[str] = []
                    if cfg.models:
                        try:
                            parsed = json.loads(cfg.models)
                            if isinstance(parsed, list):
                                models_list = parsed
                        except (json.JSONDecodeError, TypeError):
                            pass
                    # Use first model as the default, or empty
                    model = models_list[0] if models_list else ""
                    return AIClient(
                        api_key=plain_key,
                        base_url=cfg.base_url,
                        model=model or "",
                        api_format=getattr(cfg, "api_format", None),
                        vendor=getattr(cfg, "vendor", "") or "",
                        thinking_enabled=getattr(cfg, "thinking_enabled", False) or False,
                        thinking_effort=getattr(cfg, "thinking_effort", None) or "low",
                    )

                # Fallback: old User.api_key (migration period)
                result = await session.execute(select(User).where(User.id == user_id))
                user = result.scalar_one_or_none()
                if user and user.api_key:
                    return AIClient(
                        api_key=user.api_key,
                        base_url=user.api_base_url,
                        model=user.api_model,
                    )
            else:
                # No user_id: find any user with a config（同上：逐个可解密判定）
                result = await session.execute(
                    select(ApiConfig)
                    .where(
                        ApiConfig.status == "active",
                        ApiConfig.api_key != "",
                        ApiConfig.vendor != "zhuque",  # c-zhuque-ai-detect：同上，朱雀行不进兜底
                    )
                    .order_by(ApiConfig.created_at.desc())
                )
                for cfg in result.scalars().all():
                    plain_key = decrypt_api_key(cfg.api_key)
                    if not plain_key:
                        continue
                    models_list: list[str] = []
                    if cfg.models:
                        try:
                            parsed = json.loads(cfg.models)
                            if isinstance(parsed, list):
                                models_list = parsed
                        except (json.JSONDecodeError, TypeError):
                            pass
                    model = models_list[0] if models_list else ""
                    return AIClient(
                        api_key=plain_key,
                        base_url=cfg.base_url,
                        model=model,
                        api_format=getattr(cfg, "api_format", None),
                        vendor=getattr(cfg, "vendor", "") or "",
                        thinking_enabled=getattr(cfg, "thinking_enabled", False) or False,
                        thinking_effort=getattr(cfg, "thinking_effort", None) or "low",
                    )

                # Fallback: any user with old api_key
                result = await session.execute(
                    select(User)
                    .where(User.api_key != "", User.api_key.isnot(None))
                    .limit(1)
                )
                user = result.scalar_one_or_none()
                if user:
                    return AIClient(
                        api_key=user.api_key,
                        base_url=user.api_base_url,
                        model=user.api_model,
                    )
    except Exception:  # noqa: BLE001, S110
        pass

    # Final fallback: read from config.json
    from auth_local.service import get_local_config

    cfg = get_local_config()
    return AIClient(
        api_key=cfg.get("api_key", ""),
        base_url=cfg.get("api_base_url", ""),
        model=cfg.get("api_model", "deepseek-v4-flash"),
    )


async def get_ai_client_for_novel(
    novel_id: str,
    *,
    api_config_id: str | None = None,
    model: str | None = None,
) -> AIClient:
    """客户端层（D11 ④）：按**本书绑定**的配置与模型构造客户端。

    业务层唯一合法入口（除建书期 `世界 AI 起草（v2 通用起草端点）`/`suggest_meta` 豁免）。
    `ai_model` 权威、与 `ai_config_id` 绑定同一配置；调用方 `chat(model="haiku")`
    经 `resolve()` 落到本书模型，**不要在业务层传字面模型名**。

    前置未就绪（无书/未绑/配置已删/无 Key——含 Key 密文解不开）抛 `ValueError`
    ——业务层应先挂 `require_novel_model` 门控，正常路径不会走到这里。

    c-prose-model-select：`api_config_id` + `model` **成对**给出时改用「按次覆盖对」
    （生成正文弹窗的「生成模型」选择位：仅本次生成、不落库、不改本书绑定）。覆盖对按
    与绑定/就绪同源的谓词校验——配置存在且未删除、归属本书用户、非朱雀检测配置、
    **Key 可用（`config_key_usable`：非空＋可解密＋最近连接测试非失败态）**、
    `model ∈ config.models`——任一不满足抛 `ValueError`，由调用方在**开流前**转成可读 4xx。

    门禁（grep ④，key-crypto-selfcontained）：本函数每个调用文件，其所在路由
    模块（或上游路由模块）须出现 `require_novel_model` 或 `ensure_novel_model_ready`
    （路径无 project_id 的场景如 story/，用后者从会话引擎取值）。豁免：`tests/`、
    `ai_prefill.py`、`novels/router.py` suggest-meta、`archive/service.py`、
    `archive/reconcile.py` 与 `archive/dossier.py`（try/except 降级路径，非门控对象
    ——章档提取按「模型就绪即跑、未就绪放行归档」语义，c-chapter-dossier D8）。
    """
    async with async_session() as session:
        novel = await session.get(Novel, novel_id)
        if novel is None:
            raise ValueError("书籍不存在")
        if api_config_id or model:
            if not (api_config_id and model):
                raise ValueError("按次模型选择不完整：请重新选择模型")
            cfg = await session.get(ApiConfig, api_config_id)
            if cfg is None or getattr(cfg, "status", "active") == "deleted":
                raise ValueError("所选模型配置不存在，请重新选择模型")
            if getattr(cfg, "user_id", None) != novel.user_id:
                raise ValueError("所选模型配置不存在，请重新选择模型")
            if getattr(cfg, "vendor", None) == "zhuque":
                raise ValueError("所选配置不能用于正文生成，请重新选择模型")
            from ai_state import config_key_usable, parse_models

            # Key 可用性＝与本书就绪**同一谓词**（非空 + 可解密 + 最近一次连接测试非失败态，
            # ai_state.config_key_usable）——否则同一状态挡得住本书、挡不住按次覆盖
            # （评审 P3：Key 已吊销但清单还在的配置会被放行到流内才炸）
            if not config_key_usable(cfg):
                raise ValueError("所选配置没有可用 Key（或最近连接失败），去「模型配置」检查或重测后重试")
            if model not in parse_models(cfg.models):
                raise ValueError("所选模型不在该配置的模型清单里，去「模型配置」补上或换一个模型")
            plain_key = decrypt_api_key(cfg.api_key)
            return _client_from_config(cfg, model, plain_key)
        if not novel.ai_config_id or not novel.ai_model:
            raise ValueError("本书尚未选择模型")
        cfg = await session.get(ApiConfig, novel.ai_config_id)
        if cfg is None:
            raise ValueError("本书绑定的 API 配置已删除，请重新选择模型")
        if getattr(cfg, "vendor", None) == "zhuque":  # c-zhuque-ai-detect：绑定侧防注入兜底
            raise ValueError("本书绑定的 API 配置已删除，请重新选择模型")
        plain_key = decrypt_api_key(cfg.api_key)
        if not plain_key:
            raise ValueError("本书绑定的 API 配置没有可用 Key")
        return _client_from_config(cfg, novel.ai_model, plain_key)


def _client_from_config(
    cfg: ApiConfig,
    model: str,
    plain_key: str,
    max_retries: int = 1,
    thinking_enabled: bool | None = None,
    thinking_effort: str | None = None,
) -> AIClient:
    """按配置 + 模型构造客户端（本书绑定路径与按次覆盖路径同一形状）。

    max_retries：拆书链传 0——重试策略单源在 deconstruct/policy（「管线 3 次 ×
    SDK 2 次」的乘法放大是长时间假死的成因之一，c-deconstruct-resilience D1）；
    其余调用方默认 1 不变。
    thinking_enabled/effort：拆书思考档位覆盖（D10）——None＝跟随 ApiConfig；
    显式值（off/low）由 resolve_client 折算传入。
    """
    return AIClient(
        api_key=plain_key,
        base_url=cfg.base_url,
        model=model,
        api_format=getattr(cfg, "api_format", None),
        vendor=getattr(cfg, "vendor", "") or "",
        thinking_enabled=(
            thinking_enabled if thinking_enabled is not None
            else getattr(cfg, "thinking_enabled", False) or False
        ),
        thinking_effort=thinking_effort or getattr(cfg, "thinking_effort", None) or "low",
        max_retries=max_retries,
    )


async def get_ai_client() -> AIClient:
    """Backward-compatible alias. Tries DB first, falls back to config.json."""
    try:
        return await get_ai_client_for_user()
    except Exception:  # noqa: BLE001
        from auth_local.service import get_local_config

        cfg = get_local_config()
        return AIClient(
            api_key=cfg.get("api_key", ""),
            base_url=cfg.get("api_base_url", ""),
            model=cfg.get("api_model", "deepseek-v4-flash"),
        )


async def create_ai_client() -> AIClient:
    """Alias for get_ai_client() — for callers that use this name."""
    return await get_ai_client()


async def resolve_model(name: str) -> str:
    client = await get_ai_client()
    return client.resolve(name)
