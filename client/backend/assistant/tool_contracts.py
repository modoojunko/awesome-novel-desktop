"""工具契约层（c-agent-native-tools）：每个工具的输入/输出契约＋执行前校验。

分层边界：

- 输入契约：`Tool.parameters`（JSON Schema，单一源）＋ `input_examples`（由
  `args_hint` 派生的形状示例）。
- 输出契约：`ToolResult` envelope（ok/summary/card/meta）＋ kind 对应的返回形状。
- 校验在 harness 执行前/结果后调用；模型参数不合声明时不执行工具，回喂具体
  错误＋该工具示例，由调用方做有限重试。

示例只在**校验失败时**回喂，不进系统前缀——61 个工具的案例不占常驻 token。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from assistant.tools import TOOL_REGISTRY, Tool, ToolResult


@dataclass(frozen=True)
class ToolContract:
    name: str
    input_schema: dict[str, Any]
    input_examples: tuple[dict[str, Any], ...]
    input_hint: str
    output_shape: str
    output_example: str


_FIELD_EXAMPLES: dict[str, str] = {
    "chapter_ref": "vol-1-ch-7",
    "ref": "vol-1",
    "scope": "volume",
    "query": "关键词",
    "title": "标题示例",
    "name": "角色名",
    "content": "内容示例",
    "material": "故事素材",
    "constraints": "写法约束",
    "value": "字段值",
    "action": "draft",
    "topic": "世界铁律",
    "shape": "text",
    "chapter": "第1章",
}

# 动态 ID 无法用静态值示例；错误回喂里给取 ID 的路径，避免模型照抄占位符。
_ID_LOOKUP_HINTS: dict[str, str] = {
    "kb_read": "先调 kb_search 取到 entry_id，再重发。",
    "kb_update_entry": "先调 kb_search 取到 entry_id，再重发。",
    "forget_book_memory": "先调 recall_book_memory 取到 memory_id，再重发。",
}

# 高频工具的语义化示例 override（schema 派生是底线，这些让错误回喂更像人话）
_CONTRACT_OVERRIDES: dict[str, dict[str, Any]] = {
    "read_page_fields": {
        "input_examples": ({},),
        "output_shape": "当前页字段名＋已保存值（文本；未保存项有标记）",
    },
    "read_settings": {
        "input_examples": ({"area": "premise"},),
        "output_shape": "按分区返回文本（含哪些没填）",
    },
    "read_progress": {
        "input_examples": ({},),
        "output_shape": "各章归档/正文进度（含 frontier 章）",
    },
    "draft_arc": {
        "input_examples": (
            {
                "action": "draft",
                "material": "主角穿越到魔兽世界，靠术士契约变强",
                "constraints": "冷硬、节奏快",
            },
        ),
        "output_shape": "候选摘要（summary）＋主线产物卡（card）",
    },
    "write_settings_field": {
        "input_examples": (
            {"stype": "world", "field": "constraints", "value": "死了不能复活"},
        ),
        "output_shape": "写入回执（summary）",
    },
    # required 的自由对象/数组没有子 required，生成器会产空容器；这些工具
    # 明确拒绝空 fields/payload/updates/items，错误回喂必须给非空安全形状。
    "write_volume_fields": {
        "input_examples": (
            {"ref": "vol-1", "fields": {"summary": "（按当前卷填写）"}},
        ),
    },
    "write_chapter_fields": {
        "input_examples": (
            {
                "chapter_ref": "vol-1-ch-7",
                "fields": {"summary": "（本章概要）"},
            },
        ),
    },
    "kb_create_entry": {
        "input_examples": (
            {
                "genre": "都市",
                "concept": "手法",
                "title": "（条目标题）",
                "payload": {
                    "instruction": "（条目内容）",
                    "scene": "日常",
                },
            },
        ),
    },
    "kb_update_entry": {
        "input_examples": (
            {
                "entry_id": "（从 kb_search 结果取 entry_id）",
                "fields": {"title": "（新标题）"},
            },
        ),
    },
    "profile_update": {
        "input_examples": (
            {"updates": {"pet_peeves": ["（雷点）"]}},
        ),
    },
    "update_plan": {
        "input_examples": (
            {"items": [{"title": "（第一件事）"}]},
        ),
    },
    "settings_genre_pick": {
        "input_examples": (
            {"theme": "都市"},
        ),
    },
}


def _example_string(spec: dict[str, Any], key: str = "") -> str:
    """字符串示例：枚举取首值；字段名映射优先；描述里「如 xxx」取 xxx。"""
    enum = spec.get("enum")
    if enum:
        return str(enum[0])
    if key in _FIELD_EXAMPLES:
        return _FIELD_EXAMPLES[key]
    desc = str(spec.get("description") or "")
    m = re.search(r"(?:如|例如)[：:\s]*([A-Za-z0-9._\-/]+)", desc)
    if m:
        return m.group(1)
    m = re.match(r"([A-Za-z0-9._\-]+)", desc.strip())
    if m:
        return m.group(1)
    return "示例"


def _example_value(spec: dict[str, Any], key: str = "") -> Any:
    typ = spec.get("type")
    if typ == "object":
        return _example_from_schema(spec)
    if typ == "array":
        return []
    if typ == "boolean":
        # 可选布尔多半是控制位（如 settings_intro.skipped）；默认 True 会改变
        # 工具行为，形状示例必须用安全值。
        return False
    if typ in ("integer", "number"):
        minimum = spec.get("minimum")
        return minimum if isinstance(minimum, (int, float)) else 0
    if typ == "null":
        return None
    return _example_string(spec, key)


def _example_from_schema(schema: dict[str, Any] | None) -> dict[str, Any]:
    """按 schema 生成**只含必填字段**的合法形状示例。

    可选字段不自动补：可选布尔/数字常是控制位（skipped、vol_no 等），随手填
    True/0 会让模型照抄后改变工具行为；可选 ref/ID 也没有通用合法值。工具目录
    已带参数说明，错误回喂只需要一个能通过 schema 的最小形状。
    """
    if not schema:
        return {}
    props = schema.get("properties") or {}
    required = set(schema.get("required") or [])
    return {
        key: _example_value(spec if isinstance(spec, dict) else {}, key)
        for key, spec in props.items()
        if key in required
    }


def _example_from_hint(tool: Tool) -> tuple[dict[str, Any], ...]:
    """有 schema 就用 schema 生成（即使必填为空也返回 {}）；无 schema 才退回 args_hint。"""
    if tool.parameters is not None:
        return (_example_from_schema(tool.parameters),)
    try:
        parsed = json.loads(tool.args_hint or "{}")
        if isinstance(parsed, dict):
            return (parsed,)
    except (TypeError, ValueError):
        pass
    return ({},)


def _output_shape(tool: Tool) -> str:
    if tool.kind == "read":
        return "文本摘要（ToolResult.summary）"
    if tool.kind == "card":
        return "候选摘要（summary）＋产物卡（card）"
    return "写入回执（summary）"


def _output_example(tool: Tool) -> str:
    if tool.kind == "card":
        return '{"ok": true, "summary": "……（候选摘要）", "card": {"...": "..."}}'
    return '{"ok": true, "summary": "……（该工具返回的可读摘要）"}'


def _build() -> dict[str, ToolContract]:
    out: dict[str, ToolContract] = {}
    for tool in TOOL_REGISTRY:
        override = _CONTRACT_OVERRIDES.get(tool.name, {})
        out[tool.name] = ToolContract(
            name=tool.name,
            input_schema=tool.parameters or {"type": "object", "properties": {}},
            input_examples=override.get("input_examples")
            or _example_from_hint(tool),
            input_hint=tool.args_hint or "{}",
            output_shape=override.get("output_shape") or _output_shape(tool),
            output_example=override.get("output_example")
            or _output_example(tool),
        )
    return out


CONTRACTS: dict[str, ToolContract] = _build()


def validate_tool_contracts() -> list[str]:
    """启动校验：注册表与契约双向对拍；缺契约/孤儿/空字段都算错。

    由 app lifespan 显式调用（不在 import 时抛，避免把校验变成导入副作用）。
    """
    names = {t.name for t in TOOL_REGISTRY}
    errs: list[str] = []
    missing = sorted(names - set(CONTRACTS))
    orphan = sorted(set(CONTRACTS) - names)
    if missing:
        errs.append(f"缺工具契约：{missing}")
    if orphan:
        errs.append(f"孤儿工具契约：{orphan}")
    for name in sorted(names & set(CONTRACTS)):
        c = CONTRACTS[name]
        if not c.input_examples:
            errs.append(f"{name}: input_examples 为空")
        if not c.output_shape or not c.output_example:
            errs.append(f"{name}: output 契约为空")
    return errs


def _type_name(v: Any) -> str:
    if isinstance(v, bool):
        return "boolean"
    if isinstance(v, int):
        return "integer"
    if isinstance(v, float):
        return "number"
    if isinstance(v, str):
        return "string"
    if isinstance(v, list):
        return "array"
    if isinstance(v, dict):
        return "object"
    if v is None:
        return "null"
    return type(v).__name__


def _check_type(spec: dict[str, Any], value: Any, path: str, errs: list[str]) -> None:
    expected = spec.get("type")
    if not expected:
        return
    actual = _type_name(value)
    ok = (
        expected == actual
        or (expected == "number" and actual == "integer")
        or (expected == "object" and actual == "object")
    )
    if not ok:
        errs.append(f"{path} 类型应为 {expected}，实际为 {actual}")


def _validate(spec: dict[str, Any], value: Any, path: str, errs: list[str]) -> None:
    if not isinstance(spec, dict):
        return
    _check_type(spec, value, path, errs)
    enum = spec.get("enum")
    if enum is not None and value not in enum:
        errs.append(f"{path} 不在允许值：{'|'.join(str(v) for v in enum)}")
    typ = spec.get("type")
    if typ == "object" and isinstance(value, dict):
        props = spec.get("properties") or {}
        required = spec.get("required") or []
        for key in required:
            if key not in value:
                errs.append(f"缺少必填字段：{path + '.' if path else ''}{key}")
        for key, sub in props.items():
            if key in value and isinstance(sub, dict):
                sub_path = f"{path}.{key}" if path else key
                _validate(sub, value[key], sub_path, errs)
        # 工具函数按 **kwargs 接收参数；schema 未声明的键会让调用失败，直接拒绝。
        # properties 显式为空（零参工具）同样拒绝多余参数；无 properties 键才放行。
        if "properties" in spec:
            for key in value:
                if key not in props:
                    errs.append(f"{path + '.' if path else ''}{key} 是未知参数")
    elif typ == "array" and isinstance(value, list):
        items = spec.get("items")
        if isinstance(items, dict):
            for i, item in enumerate(value):
                _validate(items, item, f"{path}[{i}]", errs)


def validate_args(tool: Tool, args: Any) -> list[str]:
    """校验模型给的工具参数；返回人类可读的违规列表（空＝通过）。

    `parameters=None` 的工具（历史零参工具/测试桩）没有声明面，跳过形状校验；
    有 schema 的工具按 schema 严格校验。
    """
    if not isinstance(args, dict):
        return ["arguments 不是 JSON 对象"]
    if tool.parameters is None:
        return []
    errs: list[str] = []
    _validate(tool.parameters, args, "", errs)
    return errs


def format_arg_error(tool: Tool, violations: list[str]) -> str:
    """回喂给模型的参数错误：具体违规＋该工具的合法形状示例，只说人话。"""
    contract = CONTRACTS.get(tool.name)
    example = (
        json.dumps(contract.input_examples[0], ensure_ascii=False)
        if contract and contract.input_examples
        else "{}"
    )
    lines = ["工具参数不符合声明，未执行："]
    lines.extend(f"- {v}" for v in violations)
    id_hint = _ID_LOOKUP_HINTS.get(tool.name)
    if id_hint:
        lines.append(id_hint)
    lines.append(f"入参示例（只示意字段形状，内容按当前书和作家要求填）：{example}")
    lines.append("请按声明修正后重发。")
    return "\n".join(lines)


def validate_result(result: Any) -> list[str]:
    """工具结果 envelope 校验；工具实现返回坏形状时由 harness 收口为工具错误。"""
    errs: list[str] = []
    if not isinstance(result, ToolResult):
        return [f"工具结果类型应为 ToolResult，实际为 {_type_name(result)}"]
    if not isinstance(result.ok, bool):
        errs.append("ToolResult.ok 必须是布尔")
    if not isinstance(result.summary, str):
        errs.append("ToolResult.summary 必须是字符串")
    if result.card is not None and not isinstance(result.card, dict):
        errs.append("ToolResult.card 必须是对象或 None")
    if not isinstance(result.meta, dict):
        errs.append("ToolResult.meta 必须是对象")
    return errs
