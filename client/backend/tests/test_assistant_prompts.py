"""兜底提示词钉子（review 判例 2026-11-14：ACT_PROTOCOL 的 f-string 曾把函数对象
插进提示词——`{tool_catalog_text}` 少调用括号，兜底路径下模型拿到的是
`<function … at 0x…>` 而非工具清单，第一次调工具即被 unknown-tool 收口）。

兜底路径＝提示词包缺 assistant_act 模板时（旧包用户/包加载失败）——本文件把
「兜底协议必须含真实工具名、不得含函数 repr」钉死。
"""

import asyncio

import prompts as prompt_pack
from assistant import identity, prompts


def test_fallback_act_protocol_contains_real_tool_names():
    assert "read_progress" in prompts.ACT_PROTOCOL
    assert "draft_volume_plan" in prompts.ACT_PROTOCOL
    assert "kb_update_entry" in prompts.ACT_PROTOCOL
    assert "<function" not in prompts.ACT_PROTOCOL


def test_fallback_act_protocol_has_examples_and_dsml_ban():
    """2026-12-03 真机：只有抽象说明时 deepseek 回退到自家 DSML 标记——
    兜底稿必须带完整输出示例，并明确禁掉原生工具标记。"""
    assert "只学形状" in prompts.ACT_PROTOCOL
    assert '"action": "tool"' in prompts.ACT_PROTOCOL
    assert '"action": "final"' in prompts.ACT_PROTOCOL
    assert "DSML" in prompts.ACT_PROTOCOL


def test_build_system_prompt_fallback_path_has_tools(monkeypatch):
    monkeypatch.setattr(prompts, "_layer_or_none", lambda *a, **k: None)
    system = prompts.build_system_prompt("", "书名：测试")
    assert "read_progress" in system
    assert "<function" not in system


def test_build_system_prompt_pack_path_still_has_tools(monkeypatch):
    """包在位路径（assistant_act 模板经 tool_catalog 注入）同样必须带真实清单。"""
    monkeypatch.setattr(
        prompts,
        "_layer_or_none",
        lambda name, **values: (
            f"包内协议（工具清单：\n{values['tool_catalog']}）"
            if name == "assistant_act"
            else None
        ),
    )
    system = prompts.build_system_prompt("身份段", "书名：测试")
    assert "read_progress" in system
    assert "<function" not in system


def test_load_identity_does_not_read_prompt_pack(monkeypatch):
    """身份正文由 C 端单一维护：即使提示词包有 load_layers，也不得被读取。"""
    def _forbidden(*args, **kwargs):
        raise AssertionError("assistant identity must not read prompt pack")

    monkeypatch.setattr(prompt_pack, "load_layers", _forbidden)
    assert asyncio.run(identity.load_identity()) == identity.DEFAULT_IDENTITY


def test_build_system_prompt_native_has_no_text_protocol():
    """native harness：系统前缀不得注入 ===ACT===/文本工具目录。"""
    system = prompts.build_system_prompt("", "书名：测试", native=True)
    assert "动作协议" not in system
    assert "工具清单（封闭集" not in system
    assert "read_progress" not in system  # 文本工具目录不注入
    assert "===ACT===" not in system  # 连禁词都不出现，避免负向提示
    assert "DSML" not in system
    assert "tool_calls" in system
    assert "tools" in system


def test_build_system_prompt_text_keeps_protocol_and_catalog():
    system = prompts.build_system_prompt("", "书名：测试", native=False)
    assert "===ACT===" in system
    assert "read_progress" in system
