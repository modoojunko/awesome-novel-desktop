"""HTTP/SDK timeout helpers shared by providers."""

from __future__ import annotations

from typing import Any

import httpx
from anthropic import Timeout as AnthropicTimeout
from openai import Timeout as OpenAITimeout

_STREAM_READ_TIMEOUT = 120.0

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
