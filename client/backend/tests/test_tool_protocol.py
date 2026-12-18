"""共享工具协议层：contract 生成多方言清单、入口归一化、内部错误分类。"""

import asyncio

from assistant.tool_contracts import (
    CONTRACTS,
    manifest_for_thread,
    prepare_tool_args,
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
