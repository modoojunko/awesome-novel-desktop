"""Provider capability profiles.

设计边界（c-agent-native-tools 的分层）：

- **harness 层**（AgentLoop / router / 业务调用方）只读 `ProviderCapabilities`：
  是否原生 tools、是否回传 reasoning、思考参数落位风格、是否支持 deferred tools。
- **provider 层**（AIClient 的 openai/anthropic transport）负责协议组包/解析；
  本模块只回答“这个 provider/vendor/model 有哪些能力”，不承载传输实现。

新增 vendor 时只在这里补一行能力，不改 harness 循环。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class ThinkingStyle(str, Enum):
    """思考参数的落位风格（vendor 差异收口；具体参数构造在 AIClient）。"""

    OPENAI_FLAT = "openai_flat"  # thinking:{type:enabled} + 顶层 reasoning_effort
    GLM_NESTED = "glm_nested"  # 档位嵌套进 thinking{}（GLM 实测顶层会被吞）
    GEMINI_EFFORT = "gemini_effort"  # 只有 reasoning_effort；关= none
    OPENCODE_CLAUDE = "opencode_claude"  # zen claude：adaptive / disabled 裸形态
    ANTHROPIC = "anthropic"  # anthropic 协议：thinking 走 SDK 形参/extra_body


@dataclass(frozen=True)
class ProviderCapabilities:
    """一个 provider/vendor/model 组合的能力声明（数据，不是逻辑）。"""

    # 原生 function calling：tools 随请求下发，模型返回结构化 tool_calls
    native_tools: bool = False
    # 带 tools 的历史是否必须回传 reasoning_content（DeepSeek 等）
    reasoning_echo: bool = False
    # 是否支持 latest_reminder 用户元信息消息（目前仅 DeepSeek）
    latest_reminder: bool = False
    # 思考参数落位风格
    thinking_style: ThinkingStyle = ThinkingStyle.OPENAI_FLAT
    # deferred tool loading / tool_search（Chat Completion 目前不支持）
    deferred_tools: bool = False
    # 流式 tool_calls 的聚合方式（当前 openai 兼容为按 index 增量拼接）
    tool_call_stream: str = "index_deltas"
    # openai 协议的 response 是否可能内联 <think>（卫生层需要剥离）
    inline_think_strip: bool = True


# 已实证/受控白名单：native tools 只对这些 vendor 开放。DeepSeek 官方 Chat
# Completion 支持 tool calls（2026-12 文档核对），且 requires_reasoning_echo 已就绪；
# 未知 openai-compat 仍走文本兜底（2026-11-16 e2e 判例：未知 vendor 误纳会把桩模型
# 的文本动作当自然收口）。其它已知 vendor 按需一行加入，不动 harness。
_NATIVE_TOOLS_VENDORS = frozenset({"glm", "openai", "deepseek"})
_DEEPSEEK_VENDORS = frozenset({"deepseek"})


def capabilities_for(
    *,
    vendor: str = "",
    provider: str = "openai",
    model: str = "",
    base_url: str = "",
) -> ProviderCapabilities:
    """按 provider 协议＋vendor 派生能力位；model/base_url 预留给后续按模型细分。"""
    v = (vendor or "").strip().lower()
    is_openai = provider == "openai"

    if provider == "anthropic":
        style = ThinkingStyle.ANTHROPIC
    elif v == "glm":
        style = ThinkingStyle.GLM_NESTED
    elif v == "gemini":
        style = ThinkingStyle.GEMINI_EFFORT
    elif v == "opencode-go-claude":
        style = ThinkingStyle.OPENCODE_CLAUDE
    else:
        style = ThinkingStyle.OPENAI_FLAT

    return ProviderCapabilities(
        native_tools=is_openai and v in _NATIVE_TOOLS_VENDORS,
        reasoning_echo=is_openai and v in _DEEPSEEK_VENDORS,
        latest_reminder=is_openai and v in _DEEPSEEK_VENDORS,
        thinking_style=style,
        deferred_tools=False,
        tool_call_stream="index_deltas",
        inline_think_strip=True,
    )
