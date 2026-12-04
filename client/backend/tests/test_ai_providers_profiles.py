"""Provider 能力描述（c-agent-native-tools）测试。

vendor 差异只应出现在 ai_providers.profiles；AIClient/harness 通过能力位消费。
"""

from ai_client import AIClient
from ai_providers import ThinkingStyle, capabilities_for


def test_capabilities_matrix_openai_family():
    glm = capabilities_for(vendor="glm", provider="openai")
    assert glm.native_tools is True
    assert glm.reasoning_echo is False
    assert glm.thinking_style == ThinkingStyle.GLM_NESTED

    openai = capabilities_for(vendor="openai", provider="openai")
    assert openai.native_tools is True
    assert openai.thinking_style == ThinkingStyle.OPENAI_FLAT

    # DeepSeek 官方 Chat Completion 支持 tools；能力位 native=true，
    # requires_reasoning_echo 同时为 true（带 tools 历史回传约束）。
    deepseek = capabilities_for(vendor="deepseek", provider="openai")
    assert deepseek.native_tools is True
    assert deepseek.reasoning_echo is True
    assert deepseek.latest_reminder is True

    unknown = capabilities_for(vendor="openai-compat", provider="openai")
    assert unknown.native_tools is False
    assert unknown.reasoning_echo is False


def test_capabilities_matrix_special_providers():
    gemini = capabilities_for(vendor="gemini", provider="openai")
    assert gemini.thinking_style == ThinkingStyle.GEMINI_EFFORT

    go_claude = capabilities_for(vendor="opencode-go-claude", provider="openai")
    assert go_claude.thinking_style == ThinkingStyle.OPENCODE_CLAUDE

    anth = capabilities_for(vendor="deepseek", provider="anthropic")
    assert anth.native_tools is False
    assert anth.reasoning_echo is False
    assert anth.latest_reminder is False
    assert anth.thinking_style == ThinkingStyle.ANTHROPIC


def test_ai_client_exposes_capabilities_and_old_methods_delegate(monkeypatch):
    c = AIClient(api_key="k", base_url="https://x/v1", model="m", vendor="deepseek")
    assert c.capabilities().reasoning_echo is True
    assert c.requires_reasoning_echo() is True
    assert c.supports_latest_reminder() is True
    assert c.supports_native_tools() is True

    g = AIClient(api_key="k", base_url="https://x/v1", model="m", vendor="glm")
    assert g.capabilities().native_tools is True
    assert g.supports_native_tools() is True

    # env 强制优先于能力位（测试/路由逃生口）
    monkeypatch.setenv("ASSISTANT_HARNESS", "native")
    assert g.supports_native_tools() is True
    assert AIClient(
        api_key="k", base_url="https://x/anthropic", model="m",
        api_format="anthropic", vendor="deepseek",
    ).supports_native_tools() is True
    monkeypatch.setenv("ASSISTANT_HARNESS", "text")
    assert g.supports_native_tools() is False


def test_capabilities_lazy_for_new_instances():
    """__new__ 直装的测试实例没有 _caps：按当前属性懒派生，不要求构造器。"""
    c = AIClient.__new__(AIClient)
    c._vendor = "not-a-vendor"
    c._provider = "openai"
    c._model = "m"
    c._base_url = "https://x/v1"
    assert c.capabilities().native_tools is False

    c._vendor = "glm"
    c._caps = None
    assert c.capabilities().native_tools is True
