"""通用文本工具调用 salvage 测试（c-agent-native-tools）。"""

from assistant.tool_call_salvage import (
    looks_like_text_tool_syntax,
    looks_like_unparsed_tool_call,
    salvage_tool_calls,
)

KNOWN = {"read_settings", "read_page_fields", "draft_arc"}


def test_dsml_call_salvaged_with_prefix():
    text = (
        "先看这页现值。\n\n"
        "<｜｜DSML｜｜ calls>\n"
        '<｜｜DSML｜｜ invoke name="read_page_fields">\n'
        "</｜｜DSML｜｜ invoke>\n"
        "</｜｜DSML｜｜ calls>"
    )
    res = salvage_tool_calls(text, KNOWN)
    assert [c.name for c in res.calls] == ["read_page_fields"]
    assert res.calls[0].arguments == {}
    assert res.prefix == "先看这页现值。"


def test_tool_call_json_salvaged():
    text = '<tool_call>{"name":"read_settings","arguments":{"area":"premise"}}</tool_call>'
    res = salvage_tool_calls(text, KNOWN)
    assert res.calls[0].name == "read_settings"
    assert res.calls[0].arguments == {"area": "premise"}


def test_qwen_xml_salvaged():
    text = (
        "<tool_call><function=read_settings>"
        "<parameter=area>premise</parameter>"
        "</function></tool_call>"
    )
    res = salvage_tool_calls(text, KNOWN)
    assert res.calls[0].name == "read_settings"
    assert res.calls[0].arguments == {"area": "premise"}


def test_truncated_xml_keeps_only_closed_params():
    text = "<function=read_settings><parameter=area>premise</parameter><parameter=extra"
    res = salvage_tool_calls(text, KNOWN)
    assert res.calls[0].arguments == {"area": "premise"}


def test_embedded_object_salvaged():
    text = '我先读一下。\n{"name":"read_settings","arguments":{"area":"world"}}'
    res = salvage_tool_calls(text, KNOWN)
    assert res.calls[0].name == "read_settings"
    assert res.calls[0].arguments == {"area": "world"}
    assert res.prefix == "我先读一下。"


def test_bare_toolname_shorthand_salvaged():
    text = 'read_settings {"area": "cast"}'
    res = salvage_tool_calls(text, KNOWN)
    assert res.calls[0].name == "read_settings"
    assert res.calls[0].arguments == {"area": "cast"}


def test_unknown_tool_not_salvaged():
    text = '<tool_call>{"name":"nuke","arguments":{}}</tool_call>'
    res = salvage_tool_calls(text, KNOWN)
    assert res.calls == []
    assert looks_like_unparsed_tool_call(text) is True


def test_fenced_explanation_is_not_leak():
    text = 'Qwen 的工具语法长这样：\n```\n<tool_call><function=x></function></tool_call>\n```\n就这些。'
    assert looks_like_unparsed_tool_call(text) is False
    res = salvage_tool_calls(text, KNOWN)
    assert res.calls == []


def test_text_protocol_is_native_leak_only_when_requested():
    """native 路径看到 ===ACT=== 就是没服从；文本路径由 parse_action 先消费。"""
    text = (
        "我先看进度。\n===ACT===\n"
        '{"action": "tool", "tool": "read_settings", "args": {"area": "premise"}}'
    )
    assert looks_like_unparsed_tool_call(text) is False
    assert looks_like_unparsed_tool_call(text, include_text_protocol=True) is True
    fenced = '示例：\n```\n===ACT===\n{"action": "final"}\n```'
    assert (
        looks_like_unparsed_tool_call(fenced, include_text_protocol=True) is False
    )


def test_unknown_text_tool_syntax_detected_without_known_names():
    """未知工具名也要能判泄漏，不依赖白名单/执行。"""
    assert looks_like_text_tool_syntax(
        '{"name":"nuke","arguments":{}}'
    ) is True
    assert looks_like_text_tool_syntax(
        '{"action":"tool","tool":"read_settings","args":{}}'
    ) is True
    assert looks_like_text_tool_syntax('nuke {"x": 1}') is True
    assert looks_like_text_tool_syntax(
        '你可以用 nuke {"x": 1} 来看。'
    ) is True
    assert looks_like_text_tool_syntax('nuke: {"x": 1}') is True
    assert looks_like_text_tool_syntax(
        '你可以用 nuke={"x": 1} 来看。'
    ) is True
    assert looks_like_text_tool_syntax('用nuke {"x": 1}') is True
    assert looks_like_text_tool_syntax(
        '示例：\n```\n{"name":"nuke","arguments":{}}\n```'
    ) is False
    assert looks_like_text_tool_syntax(
        '```\n{"action":"tool","tool":"read_settings","args":{}}\n```'
    ) is False
    assert looks_like_text_tool_syntax("这里的力量体系只有系统一个来源。") is False


def test_multiple_tool_call_blocks():
    text = (
        '<tool_call>{"name":"read_settings","arguments":{"area":"premise"}}</tool_call>'
        '<tool_call>{"name":"read_page_fields","arguments":{}}</tool_call>'
    )
    res = salvage_tool_calls(text, KNOWN)
    assert [c.name for c in res.calls] == ["read_settings", "read_page_fields"]
