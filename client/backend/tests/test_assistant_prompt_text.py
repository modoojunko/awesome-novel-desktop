"""Agent 提示词读包层（assistant.prompt_text）：包优先、缺包回落、JSON 花括号安全。"""

from assistant import prompt_text


def test_text_prefers_prompt_pack(monkeypatch):
    import prompts

    monkeypatch.setattr(prompts, "load", lambda name: "包里的访谈脚本\n")
    assert prompt_text.text("assistant_interview_intro", "兜底") == "包里的访谈脚本"


def test_text_falls_back_when_pack_missing(monkeypatch):
    import prompts

    def _missing(name):
        raise prompts.PromptPackMissing(name)

    monkeypatch.setattr(prompts, "load", _missing)
    assert prompt_text.text("assistant_interview_intro", "兜底") == "兜底"


def test_layers_renders_placeholders_but_keeps_json_braces(monkeypatch):
    """分层模板用逐键 replace：JSON 契约 {"characters": …} 不能被 format 炸掉。"""
    import prompts

    monkeypatch.setattr(
        prompts,
        "load_layers",
        lambda name: (
            '只输出 {"characters": []}，禁令：{naming_taboo}',
            "大概剧情：{premise}",
        ),
    )
    got = prompt_text.layers(
        "assistant_diverge_cast", naming_taboo="禁X", premise="公会仓库出事"
    )
    assert got is not None
    system, user = got
    assert '{"characters": []}' in system
    assert "禁X" in system
    assert user == "大概剧情：公会仓库出事"


def test_layers_returns_none_when_pack_missing(monkeypatch):
    import prompts

    def _missing(name):
        raise prompts.PromptPackMissing(name)

    monkeypatch.setattr(prompts, "load_layers", _missing)
    assert prompt_text.layers("assistant_diverge_cast") is None


def test_json_map_parses_and_rejects_non_object(monkeypatch):
    import prompts

    monkeypatch.setattr(prompts, "load", lambda name: '{"设定": "包里的纪律"}')
    assert prompt_text.json_map("assistant_discipline") == {"设定": "包里的纪律"}

    monkeypatch.setattr(prompts, "load", lambda name: "[1, 2]")
    assert prompt_text.json_map("assistant_discipline") is None

    monkeypatch.setattr(prompts, "load", lambda name: "not json")
    assert prompt_text.json_map("assistant_discipline") is None
