"""AI client error taxonomy shared by providers and callers."""

from __future__ import annotations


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
