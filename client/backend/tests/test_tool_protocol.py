"""共享工具协议层：contract 生成多方言清单、入口归一化、内部错误分类。"""

import asyncio
import copy
import json
from dataclasses import replace

import pytest

from assistant.tool_contracts import (
    CONTRACTS,
    CORE_LAZY_TOOL_NAMES,
    TOOL_LOADER_NAME,
    active_openai_specs,
    allowed_tool_names,
    lazy_loaded_tool_docs,
    lazy_tool_catalog_text,
    lazy_tool_index_text,
    manifest_for_thread,
    prepare_tool_args,
    run_tool_loader,
)
from assistant.tools import TOOL_REGISTRY, ToolContext, get_tool, run_tool


def test_contract_generates_openai_mcp_and_text_from_same_source():
    """工具说明、native schema、MCP inputSchema、text 目录行同源自 CONTRACTS。"""
    native = manifest_for_thread("", dialect="openai")
    mcp = manifest_for_thread("", dialect="mcp")
    assert len(native) == len(mcp) == len(TOOL_REGISTRY)
    for n, m in zip(native, mcp):
        contract = CONTRACTS[m["name"]]
        assert n == contract.openai_spec()
        assert n["function"]["description"] == m["description"] == contract.description
        assert n["function"]["parameters"] == m["inputSchema"] == contract.input_schema
        assert m["_meta"]["kind"] == contract.kind
    scoped_mcp = manifest_for_thread("ch:og", dialect="mcp")
    from assistant.agent_context_service import tool_manifest_for_thread

    scoped_native = tool_manifest_for_thread("ch:og")
    assert [x["name"] for x in scoped_mcp] == [
        x["function"]["name"] for x in scoped_native
    ]
    assert scoped_mcp and len(scoped_mcp) < len(mcp)


def test_prepare_tool_args_normalizes_aliases_and_json_strings():
    world = get_tool("draft_worldbuilding")
    norm, errs = prepare_tool_args(
        world, {"world_topic": "世界舞台", "shape": "entries"}
    )
    assert errs == []
    assert norm == {"topic": "世界舞台"}  # 不可识别 shape 省略后由 topic 推断
    norm, errs = prepare_tool_args(world, {"topic": "世界舞台", "format": "TEXT"})
    assert errs == [] and norm["shape"] == "text"

    character = get_tool("draft_character")
    norm, errs = prepare_tool_args(
        character,
        {
            "fields": '{"identity": "账房先生"}',
            "character_name": "沈青禾",
            "background": "旧书铺掌柜",
            "story_function": "提供旧案线索",
        },
    )
    assert errs == []
    assert norm["fields"] == {
        "identity": "账房先生",
        "name": "沈青禾",
        "function": "提供旧案线索",
    }

    intro = get_tool("settings_intro")
    norm, errs = prepare_tool_args(intro, {"action": "generate"})
    assert errs == [] and norm["action"] == "draft"
    norm, errs = prepare_tool_args(intro, {})
    assert errs == [] and norm["action"] == "draft"
    norm, errs = prepare_tool_args(
        intro,
        {
            "action": "check_intro",
            "answers": '{"protagonist":"账房"}',
            "skipped": "false",
        },
    )
    assert errs == []
    assert norm["action"] == "check"
    assert norm["answers"] == {"protagonist": "账房"}
    assert norm["skipped"] is False

    volume = get_tool("draft_volume_plan")
    norm, errs = prepare_tool_args(
        volume,
        {
            "direction": "账本里的旧案",
            "ending_direction": "当众翻案",
            "vol": "2",
        },
    )
    assert errs == []
    assert norm == {"line": "账本里的旧案", "ending": "当众翻案", "vol_no": 2}

    prose = get_tool("draft_prose_plan")
    norm, errs = prepare_tool_args(
        prose,
        {
            "chapter": "vol-1-ch-7",
            "picks": '[{"id":"kb-1","rationale":"先写嗅觉"}]',
            "extra": "多写对白",
            "mode": "整章重写",
        },
    )
    assert errs == []
    assert norm["chapter_ref"] == "vol-1-ch-7"
    assert norm["picks"] == [{"entry_id": "kb-1", "reason": "先写嗅觉"}]
    assert norm["extra_requirements"] == "多写对白"
    assert norm["mode"] == "rewrite"

    plan = get_tool("update_plan")
    norm, errs = prepare_tool_args(
        plan,
        {
            "items": "1. 世界观候选\n- 角色候选",
            "mode": "重开",
        },
    )
    assert errs == []
    assert norm == {
        "items": [{"title": "世界观候选"}, {"title": "角色候选"}],
        "mode": "replace",
    }
    norm, errs = prepare_tool_args(
        plan,
        {
            "items": [
                {"task": "世界观", "status": "进行中"},
                {"title": "角色", "status": "做完了"},
            ]
        },
    )
    assert errs == []
    assert norm["items"] == [
        {"title": "世界观", "status": "active"},
        {"title": "角色", "status": "done"},
    ]


def test_normalization_does_not_hide_real_validation_errors():
    world = get_tool("draft_worldbuilding")
    norm, errs = prepare_tool_args(world, {"topic": 123})
    assert norm == {"topic": 123}
    assert any("topic" in e for e in errs)
    character = get_tool("draft_character")
    _, errs = prepare_tool_args(character, {"fields": "不是 JSON"})
    assert any("fields" in e for e in errs)


def test_all_tools_follow_unified_protocol_shape_and_runtime_accept_own_examples():
    """协议门禁覆盖全部注册工具，且每个工具都接受自己的示例/hint。"""
    from assistant.tool_contracts import validate_tool_contracts

    assert validate_tool_contracts() == []
    assert len(TOOL_REGISTRY) == len(CONTRACTS) == 71
    for tool in TOOL_REGISTRY:
        contract = CONTRACTS[tool.name]
        assert contract.description.strip()
        assert contract.kind in ("read", "card", "write")
        assert contract.risk_level in ("low", "medium", "high")
        assert contract.input_schema["type"] == "object"
        assert isinstance(contract.input_schema["properties"], dict)
        assert contract.input_examples
        assert contract.output_shape.strip()
        out = json.loads(contract.output_example)
        assert isinstance(out["ok"], bool) and isinstance(out["summary"], str)
        if contract.kind == "card":
            assert isinstance(out["card"], dict)
        return_val, errs = prepare_tool_args(tool, json.loads(contract.input_hint))
        assert errs == [], (tool.name, return_val, errs)
        for example in contract.input_examples:
            _, ex_errs = prepare_tool_args(tool, example)
            assert ex_errs == [], (tool.name, example, ex_errs)


def test_protocol_gate_catches_missing_nested_property_description(monkeypatch):
    from assistant import tool_contracts as tc

    contract = tc.CONTRACTS["read_settings"]
    bad_schema = copy.deepcopy(contract.input_schema)
    del bad_schema["properties"]["area"]["description"]
    monkeypatch.setitem(
        tc.CONTRACTS,
        "read_settings",
        replace(contract, input_schema=bad_schema),
    )
    errs = tc.validate_tool_contracts()
    assert any("read_settings: area 缺少 description" in e for e in errs)


def test_schema_driven_normalization_applies_to_every_tool_not_only_six_overrides():
    from assistant.tool_contracts import normalize_args

    read = get_tool("read_settings")
    assert normalize_args(read, {"area": " PREMISE "}) == {"area": "premise"}
    kb = get_tool("kb_search_craft")
    assert normalize_args(kb, {"limit": "7"}) == {"limit": 7}
    assert normalize_args(kb, {"limit": "not-a-number"}) == {"limit": "not-a-number"}
    read = get_tool("read_settings")
    for alias in ("synopsis", "简介", "introduction"):
        norm, errs = prepare_tool_args(read, {"area": alias})
        assert errs == [] and norm["area"] == "intro"


def test_model_visible_input_hint_is_safe_minimal_example_not_all_optional_fields():
    """调用示例不能与描述冲突：不自动塞 skipped=true/prompt/旧别名/空对象。"""
    from assistant.tool_contracts import CONTRACTS

    for name, contract in CONTRACTS.items():
        assert json.loads(contract.input_hint) == contract.input_examples[0], name
    intro_hint = json.loads(CONTRACTS["settings_intro"].input_hint)
    assert intro_hint == {"action": "draft"}
    assert "skipped" not in intro_hint and "answers" not in intro_hint
    prose_hint = json.loads(CONTRACTS["draft_prose_plan"].input_hint)
    assert prose_hint == {"chapter_ref": "vol-1-ch-7"}
    assert "prompt" not in prose_hint and "mode" not in prose_hint
    arc_hint = json.loads(CONTRACTS["draft_arc"].input_hint)
    assert "input" not in arc_hint  # 旧兼容别名不再进调用示例
    kb_hint = json.loads(CONTRACTS["kb_create_entry"].input_hint)
    assert kb_hint["payload"]
    chapter_hint = json.loads(CONTRACTS["write_chapter_fields"].input_hint)
    assert chapter_hint["fields"]
    ask_hint = json.loads(CONTRACTS["ask_user_question"].input_hint)
    assert len(ask_hint["questions"]) == 1
    assert ask_hint["questions"][0]["question"]


def test_array_length_constraints_apply_to_examples_and_arguments():
    from assistant.tool_contracts import validate_args

    ask = get_tool("ask_user_question")
    assert validate_args(ask, CONTRACTS["ask_user_question"].input_examples[0]) == []
    errs = validate_args(ask, {"questions": []})
    assert any("至少需要 1 项" in e for e in errs)
    too_many = {
        "questions": [
            {"question": f"问题 {i}"} for i in range(9)
        ]
    }
    assert any("最多允许 8 项" in e for e in validate_args(ask, too_many))


def test_runtime_exception_is_classified_as_internal_not_bad_args(monkeypatch, caplog):
    tool = get_tool("read_progress")
    assert tool is not None and tool.fn is not None
    original = tool.fn

    async def broken(ctx, **kwargs):
        raise KeyError("current")

    monkeypatch.setattr(tool, "fn", broken)
    ctx = ToolContext(novel_id="n", root_path="", user_id="u")
    with caplog.at_level("ERROR"):
        res = asyncio.run(run_tool(ctx, "read_progress", {}))
    monkeypatch.setattr(tool, "fn", original)
    assert res.ok is False
    assert res.meta.get("error_class") == "tool_internal_error"
    assert "内部错误，已记录，不是入参格式问题" in res.summary
    assert "不要反复改写参数重试" in res.summary
    assert "KeyError" not in res.summary
    assert any("tool_internal_error" in rec.getMessage() for rec in caplog.records)


def test_lazy_tool_index_hides_schemas_until_loader_loads_tool():
    index = lazy_tool_index_text("ch:prose")
    assert "工具索引（缓加载" in index
    assert TOOL_LOADER_NAME in index
    assert "draft_prose_plan" in index
    # 索引只有名字/摘要，不把完整入参 schema 常驻 system
    assert '"chapter_ref"' not in index
    assert "chapter_ref" not in lazy_tool_catalog_text("ch:prose")
    initial = active_openai_specs("ch:prose", set())
    initial_names = [item["function"]["name"] for item in initial]
    allowed_core = {
        name for name in CORE_LAZY_TOOL_NAMES if name in allowed_tool_names("ch:prose")
    }
    assert set(initial_names) == {*allowed_core, TOOL_LOADER_NAME}
    assert "draft_prose_plan" not in initial_names

    result, loaded = run_tool_loader(
        {"names": ["draft_prose_plan"]}, "ch:prose"
    )
    assert result.ok is True
    assert loaded == ["draft_prose_plan"]
    assert "chapter_ref" in result.summary
    assert "入参 schema" in result.summary
    after = active_openai_specs("ch:prose", {"draft_prose_plan"})
    after_names = [item["function"]["name"] for item in after]
    assert "draft_prose_plan" in after_names
    assert "draft_prose_plan" in lazy_loaded_tool_docs(
        {"draft_prose_plan"}, "ch:prose"
    )


def test_lazy_loader_query_searches_without_loading_and_rejects_bad_names():
    result, loaded = run_tool_loader({"query": "正文方案"}, "ch:prose")
    assert result.ok is True and loaded == []
    assert "draft_prose_plan" in result.summary
    assert "尚未加载" in result.summary
    assert '"chapter_ref"' not in result.summary

    result, loaded = run_tool_loader({"names": ["no_such_tool"]}, "ch:prose")
    assert result.ok is False and loaded == []
    assert "不在当前页索引" in result.summary

    result, loaded = run_tool_loader(
        {"names": ["read_chapter", "draft_prose_plan", "read_progress", "read_settings", "read_page_fields"]},
        "ch:prose",
    )
    assert result.ok is False and loaded == []
    assert "最多加载 4 个" in result.summary

    # 别名/字符串形态同样归一化
    result, loaded = run_tool_loader({"tools": "read_chapter"}, "ch:prose")
    assert result.ok is True and loaded == ["read_chapter"]


@pytest.mark.asyncio
async def test_native_loop_loads_contract_then_adds_tool_schema_next_step(monkeypatch):
    from assistant import loop as loop_mod
    from assistant.loop import AgentLoop, LoopConfig
    from assistant.tools import Tool, ToolResult

    class NativeClient:
        supports_native_tools = True

        def __init__(self):
            self.turns = [
                [
                    {
                        "id": "c-load",
                        "name": TOOL_LOADER_NAME,
                        "arguments": {"names": ["read_chapter"]},
                        "args_raw": '{"names":["read_chapter"]}',
                    }
                ],
                [
                    {
                        "id": "c-read",
                        "name": "read_chapter",
                        "arguments": {},
                        "args_raw": "{}",
                    }
                ],
                [],
            ]
            self.tool_names = []

        async def chat_stream(self, **kwargs):
            from ai_client import StreamEvent

            self.tool_names.append(
                [item["function"]["name"] for item in kwargs.get("tools") or []]
            )
            calls = self.turns.pop(0)
            if calls:
                yield StreamEvent(tool_calls=calls)
            yield StreamEvent(text="" if calls else "收口", is_done=True)

        async def chat(self, **kwargs):
            return "summary"

    async def fake_handler(ctx, **kwargs):
        return ToolResult(ok=True, summary="已读章节")

    original_get = loop_mod.get_tool
    fake_tool = Tool(
        name="read_chapter",
        kind="read",
        description="读取章节",
        parameters={"type": "object", "properties": {}},
        fn=fake_handler,
    )
    monkeypatch.setattr(
        loop_mod,
        "get_tool",
        lambda name: fake_tool if name == "read_chapter" else original_get(name),
    )
    monkeypatch.setattr(
        loop_mod,
        "run_tool",
        lambda ctx, name, args: fake_handler(ctx, **args),
    )
    client = NativeClient()
    ctx = ToolContext(novel_id="n", root_path="", user_id="u", thread="ch:prose")
    loop = AgentLoop(
        client=client,
        system="sys",
        transcript=[],
        tool_ctx=ctx,
        config=LoopConfig(),
        lazy_tools=True,
        harness="native",
    )
    _ = [event async for event in loop.run("读一下")]
    assert loop.result.final_reply == "收口"
    # 首轮只给基础工具+loader；load 成功后的第二轮才出现 read_chapter schema
    assert "read_chapter" not in client.tool_names[0]
    assert "read_chapter" in client.tool_names[1]
    assert "read_progress" in client.tool_names[0]
    assert "工具索引（缓加载" in loop.system
    assert any(
        message.get("role") == "tool" and "已读章节" in message.get("content", "")
        for message in loop.transcript
    )


@pytest.mark.asyncio
async def test_text_loop_injects_loaded_contract_only_after_loader_success(monkeypatch):
    from assistant import loop as loop_mod
    from assistant.loop import AgentLoop, LoopConfig
    from assistant.tools import Tool, ToolResult

    class TextClient:
        supports_native_tools = False

        def __init__(self):
            self.steps = [
                (
                    '先查工具说明。\n===ACT===\n'
                    '{"action":"tool","tool":"load_tool_contract",'
                    '"args":{"names":["draft_prose_plan"]}}'
                ),
                (
                    '看明白了。\n===ACT===\n'
                    '{"action":"tool","tool":"draft_prose_plan",'
                    '"args":{"chapter_ref":"vol-1-ch-7"}}'
                ),
                (
                    '方案看过了。\n===ACT===\n'
                    '{"action":"final","tool":"","args":{}}'
                ),
            ]
            self.systems: list[str] = []

        async def chat_stream(self, **kwargs):
            from ai_client import StreamEvent

            self.systems.append(kwargs.get("system", ""))
            yield StreamEvent(text=self.steps.pop(0), is_done=True)

        async def chat(self, **kwargs):
            return "summary"

    async def fake_handler(ctx, **kwargs):
        return ToolResult(ok=True, summary="方案已出")

    original_get = loop_mod.get_tool
    fake_tool = Tool(
        name="draft_prose_plan",
        kind="card",
        description="出正文方案",
        parameters={"type": "object", "properties": {"chapter_ref": {"type": "string"}}},
        fn=fake_handler,
    )
    monkeypatch.setattr(
        loop_mod,
        "get_tool",
        lambda name: fake_tool
        if name == "draft_prose_plan"
        else original_get(name),
    )
    monkeypatch.setattr(
        loop_mod,
        "run_tool",
        lambda ctx, name, args: fake_handler(ctx, **args),
    )
    client = TextClient()
    ctx = ToolContext(novel_id="n", root_path="", user_id="u", thread="ch:prose")
    loop = AgentLoop(
        client=client,
        system="sys",
        transcript=[],
        tool_ctx=ctx,
        config=LoopConfig(),
        lazy_tools=True,
        harness="text",
    )
    _ = [event async for event in loop.run("帮我出正文方案")]
    assert loop.result.final_reply == "方案看过了。"
    assert "工具索引（缓加载" in client.systems[0]
    assert "chapter_ref" not in client.systems[0]
    assert "draft_prose_plan〔产卡·不写书〕" in client.systems[1]
    assert "chapter_ref" in client.systems[1]
    assert "已加载工具完整契约" in client.systems[1]
    assert any(
        message.get("role") == "user" and "方案已出" in message.get("content", "")
        for message in loop.transcript
    )
