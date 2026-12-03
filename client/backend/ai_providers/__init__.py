"""Provider capability profiles — vendor 差异的唯一收口点。

调用方（assistant harness、router、业务模块）只依赖 `ProviderCapabilities`，
不再按 vendor 字符串分支；transport 仍由 `AIClient` 的 openai/anthropic 两条
协议实现承载，vendor 只影响能力位与思考参数落位。
"""

from .profiles import ProviderCapabilities, ThinkingStyle, capabilities_for

__all__ = ["ProviderCapabilities", "ThinkingStyle", "capabilities_for"]
