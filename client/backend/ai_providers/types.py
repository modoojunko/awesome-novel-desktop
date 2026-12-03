"""Streaming event types shared by providers and callers."""

from __future__ import annotations

from dataclasses import dataclass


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
