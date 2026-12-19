"""工具契约层测试（c-agent-native-tools）：契约覆盖、示例合法、args/结果校验。"""

from assistant.tool_contracts import (
    CONTRACTS,
    format_arg_error,
    manifest_for_thread,
    prepare_tool_args,
    validate_args,
    validate_result,
    validate_tool_contracts,
)
from assistant.tools import TOOL_REGISTRY, ToolResult, get_tool


def test_every_registry_tool_has_contract_and_no_orphans():
    assert validate_tool_contracts() == []
    assert {t.name for t in TOOL_REGISTRY} == set(CONTRACTS)


def test_generated_examples_are_schema_valid():
    for name, contract in CONTRACTS.items():
        tool = get_tool(name)
        assert tool is not None
        for example in contract.input_examples:
            assert validate_args(tool, example) == [], (name, example)


def test_validate_args_reports_missing_enum_unknown_and_type():
    read = get_tool("read_settings")
    assert validate_args(read, {"area": "premise"}) == []
    assert any("缺少必填" in e for e in validate_args(read, {}))
    assert any("不在允许值" in e for e in validate_args(read, {"area": "nope"}))
    assert any("未知参数" in e for e in validate_args(read, {"area": "premise", "x": 1}))

    write = get_tool("write_settings_field")
    errs = validate_args(write, {"stype": "world", "field": "constraints", "value": 1})
    # value 无 type 声明（自由文本/数字），不应误报；stype/field 均合法
    assert errs == []


def test_validate_args_nested_object_and_array():
    write = get_tool("write_chapter_fields")
    assert any(
        "fields" in e
        for e in validate_args(write, {"chapter_ref": "第1章", "fields": "bad"})
    )
    # fields 是无 properties 的自由对象（schema 只给说明）；嵌套对象用例
    # 由带 properties 的 schema 覆盖（见下）
    nested = get_tool("read_progress")
    assert validate_args(nested, {}) == []


def test_format_arg_error_contains_example_and_reason():
    tool = get_tool("read_settings")
    msg = format_arg_error(tool, ["缺少必填字段：area"])
    assert "缺少必填字段：area" in msg
    assert "入参示例" in msg
    assert "只示意" in msg


def test_validate_result_envelope():
    assert validate_result(ToolResult(ok=True, summary="好")) == []
    assert validate_result(ToolResult(ok=True, summary="好", card={"a": 1})) == []
    bad = ToolResult(ok=True, summary="好")
    bad.ok = "yes"  # type: ignore[assignment]
    assert any("ok" in e for e in validate_result(bad))
    assert validate_result(object()) != []


def test_high_traffic_examples_are_semantic_overrides():
    assert CONTRACTS["read_settings"].input_examples == ({"area": "premise"},)
    assert "已保存值" in CONTRACTS["read_page_fields"].output_shape
    assert CONTRACTS["write_settings_field"].input_examples == (
        {"stype": "world", "field": "constraints", "value": "死了不能复活"},
    )
    assert CONTRACTS["draft_arc"].input_examples[0]["action"] == "draft"


def test_chapter_ref_examples_use_resolvable_refs():
    """章 ref 示例必须能被 load_chapter 命中；标题不是 ref。"""
    assert CONTRACTS["read_chapter"].input_examples == (
        {"chapter_ref": "vol-1-ch-7"},
    )
    assert CONTRACTS["write_chapter_fields"].input_examples[0]["chapter_ref"] == (
        "vol-1-ch-7"
    )


def test_contract_examples_only_required_fields():
    """可选控制位/数字不得自动填：skipped=True、vol_no=0 会改变工具行为。"""
    assert CONTRACTS["settings_intro"].input_examples == ({"action": "draft"},)
    assert CONTRACTS["read_story_state"].input_examples == ({},)
    vol_plan = CONTRACTS["draft_volume_plan"].input_examples[0]
    assert "line" in vol_plan
    assert "vol_no" not in vol_plan


def test_draft_prose_plan_minimal_call_only_chapter_ref():
    """提示词不进 tool args（2026-12-14 实锤：模型回传 7000+ 字组装稿撞
    4096 输出上限，JSON 截断→「参数不符合格式」连败）。prompt 必须可选，
    最小合法调用只有 chapter_ref；错误示例只提示 chapter_ref，不示范长文本。"""
    tool = get_tool("draft_prose_plan")
    assert validate_args(tool, {"chapter_ref": "vol-1-ch-1"}) == []
    assert (
        validate_args(
            tool, {"chapter_ref": "vol-1-ch-1", "extra_requirements": "多写对话"}
        )
        == []
    )
    # 显式整份 custom prompt 仍可传（老路径），但不带 chapter_ref 一律拒绝
    assert validate_args(tool, {"chapter_ref": "vol-1-ch-1", "prompt": "整份"}) == []
    assert any("chapter_ref" in e for e in validate_args(tool, {"prompt": "整份"}))
    assert CONTRACTS["draft_prose_plan"].input_examples == (
        {"chapter_ref": "vol-1-ch-7"},
    )


def test_required_container_examples_are_non_empty():
    """required 自由对象/数组不能被工具自身以“空”拒绝。"""
    assert CONTRACTS["write_volume_fields"].input_examples[0]["fields"]
    assert CONTRACTS["write_chapter_fields"].input_examples[0]["fields"]
    assert CONTRACTS["kb_create_entry"].input_examples[0]["payload"]
    assert "scene" in CONTRACTS["kb_create_entry"].input_examples[0]["payload"]
    assert CONTRACTS["kb_update_entry"].input_examples[0]["fields"]
    assert CONTRACTS["profile_update"].input_examples[0]["updates"]
    assert CONTRACTS["update_plan"].input_examples[0]["items"]


def test_closed_catalog_example_uses_real_theme():
    from genres.theme_catalog import theme_entry

    theme = CONTRACTS["settings_genre_pick"].input_examples[0]["theme"]
    assert theme != "示例"
    assert theme_entry(theme) is not None


def test_dynamic_id_error_points_to_lookup_tool():
    kb = format_arg_error(get_tool("kb_read"), ["缺少必填字段：entry_id"])
    assert "kb_search" in kb
    kb_update = format_arg_error(
        get_tool("kb_update_entry"), ["缺少必填字段：entry_id"]
    )
    assert "kb_search" in kb_update
    forget = format_arg_error(
        get_tool("forget_book_memory"), ["缺少必填字段：memory_id"]
    )
    assert "recall_book_memory" in forget
