"""工具契约层（c-agent-native-tools）：每个工具的输入/输出契约＋执行前校验。

分层边界：

- 输入契约：`Tool.parameters`（JSON Schema，单一源）＋ `input_examples`（由
  `args_hint` 派生的形状示例）。
- 输出契约：`ToolResult` envelope（ok/summary/card/meta）＋ kind 对应的返回形状。
- 校验在 harness 执行前/结果后调用；模型参数不合声明时不执行工具，回喂具体
  错误＋该工具示例，由调用方做有限重试。

示例只在**校验失败时**回喂，不进系统前缀——工具契约统一进入轻量索引，
按需经 `load_tool_contract` 加载。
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
    description: str = ""
    kind: str = ""
    feature_key: str = ""
    risk_level: str = ""

    def openai_spec(self) -> dict[str, Any]:
        """native / OpenAI 兼容函数调用清单（由同一 contract 生成）。"""
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.input_schema,
            },
        }

    def mcp_tool(self) -> dict[str, Any]:
        """MCP ``tools/list`` 兼容形态（可被 MCP 网关直接下发）。"""
        return {
            "name": self.name,
            "description": self.description,
            "inputSchema": self.input_schema,
            "_meta": {
                "kind": self.kind,
                "featureKey": self.feature_key or None,
                "riskLevel": self.risk_level or None,
            },
        }

    def text_catalog_line(self) -> str:
        """text harness 用的封闭目录行（说明、示例同源自同一 contract）。"""
        kind_labels = {"read": "读", "card": "产卡·不写书", "write": "写·授权"}
        gate = f"（{self.feature_key}）" if self.feature_key else ""
        kind = kind_labels.get(self.kind, self.kind)
        return (
            f"- {self.name}〔{kind}〕{gate}：{self.description} "
            f"入参示例：{self.input_hint}"
        )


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


def _json_object_if_string(value: Any) -> Any:
    """模型偶尔把对象/数组参数写成 JSON 字符串；只解合法形状，不猜自然语言。"""
    if not isinstance(value, str):
        return value
    text = value.strip()
    if not text or text[0] not in "[{":
        return value
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return value


def _normalize_world_draft(args: dict[str, Any]) -> dict[str, Any]:
    out = dict(args)
    aliases = {
        "element": "topic",
        "field": "topic",
        "world_topic": "topic",
        "subject": "topic",
        "format": "shape",
        "type": "shape",
        "existing": "current",
        "current_text": "current",
        "context": "current",
    }
    for alias, canonical in aliases.items():
        if alias in out:
            value = out.pop(alias)
            if canonical not in out:
                out[canonical] = value
    if "shape" in out:
        raw = out.get("shape")
        if raw is None:
            out.pop("shape", None)
        else:
            shape = str(raw).strip().lower()
            # 同义/猜测形态（entries/list/items）不拒绝整通调用，省略后由
            # 业务层按 topic 推断；明确三形态仍原样传给业务层。
            if shape in ("text", "kv", "faction"):
                out["shape"] = shape
            else:
                out.pop("shape", None)
    return out


_CHARACTER_FIELD_ALIASES: dict[str, str] = {
    "character_name": "name",
    "gender": "gender_age",
    "age": "gender_age",
    "sex_age": "gender_age",
    "background": "identity",
    "identity_background": "identity",
    "relationship": "relation",
    "relationships": "relation",
    "role_function": "function",
    "story_function": "function",
    "traits": "personality",
}


def _normalize_draft_character(args: dict[str, Any]) -> dict[str, Any]:
    out = dict(args)
    fields = _json_object_if_string(out.get("fields"))
    if isinstance(fields, dict):
        fields = dict(fields)
    elif fields is None:
        fields = {}
        out.pop("fields", None)
    else:
        # 保留非法形状交给统一校验报人话，而不是在归一化里吞掉
        return out
    for alias, canonical in _CHARACTER_FIELD_ALIASES.items():
        if alias in out:
            value = out.pop(alias)
            if canonical not in fields:
                fields[canonical] = value
    if fields or "fields" in out:
        out["fields"] = fields
    return out


def _normalize_settings_intro(args: dict[str, Any]) -> dict[str, Any]:
    out = dict(args)
    action = out.get("action")
    if action is None or not str(action).strip():
        # 简介工具的默认动作就是起草；省略 action 不制造一次参数失败。
        out["action"] = "draft"
    else:
        raw = str(action).strip().lower()
        aliases = {
            "draft_intro": "draft",
            "generate": "draft",
            "create": "draft",
            "write": "draft",
            "起草": "draft",
            "生成": "draft",
            "check_intro": "check",
            "verify": "check",
            "体检": "check",
            "检查": "check",
        }
        out["action"] = aliases.get(raw, raw)
    answers = _json_object_if_string(out.get("answers"))
    if isinstance(answers, dict) or answers is None:
        if answers is not None:
            out["answers"] = answers
        else:
            out.pop("answers", None)
    skipped = out.get("skipped")
    if isinstance(skipped, str) and skipped.strip().lower() in ("true", "false"):
        out["skipped"] = skipped.strip().lower() == "true"
    return out


def _normalize_read_settings(args: dict[str, Any]) -> dict[str, Any]:
    """read_settings.area 的栏目别名 → 五个正式枚举值。"""
    out = dict(args)
    raw = out.get("area")
    if isinstance(raw, str):
        key = raw.strip().lower()
        aliases = {
            "synopsis": "intro",
            "story": "intro",
            "introduction": "intro",
            "intro_note": "intro",
            "简介": "intro",
            "主线前提": "premise",
            "主线": "premise",
            "premise_story": "premise",
            "世界观": "world",
            "worldbuilding": "world",
            "world_view": "world",
            "characters": "cast",
            "character": "cast",
            "角色": "cast",
            "foreshadowing": "hooks",
            "伏笔": "hooks",
            "topic": "genre",
            "题材": "genre",
        }
        out["area"] = aliases.get(key, raw)
    return out


def _normalize_volume_plan(args: dict[str, Any]) -> dict[str, Any]:
    out = dict(args)
    aliases = {
        "idea": "line",
        "direction": "line",
        "want": "line",
        "hook": "line",
        "requirement": "line",
        "core_conflict": "conflict",
        "ending_direction": "ending",
        "volume_no": "vol_no",
        "volume_index": "vol_no",
        "vol": "vol_no",
    }
    for alias, canonical in aliases.items():
        if alias in out:
            value = out.pop(alias)
            if canonical not in out:
                out[canonical] = value
    vol_no = out.get("vol_no")
    if isinstance(vol_no, str) and vol_no.strip().isdigit():
        out["vol_no"] = int(vol_no.strip())
    return out


def _normalize_prose_plan(args: dict[str, Any]) -> dict[str, Any]:
    out = dict(args)
    aliases = {
        "chapter": "chapter_ref",
        "chapter_id": "chapter_ref",
        "ref": "chapter_ref",
        "extra": "extra_requirements",
        "requirements": "extra_requirements",
    }
    for alias, canonical in aliases.items():
        if alias in out:
            value = out.pop(alias)
            if canonical not in out:
                out[canonical] = value
    picks = _json_object_if_string(out.get("picks"))
    if isinstance(picks, dict):
        picks = [picks]
    if isinstance(picks, list):
        normalized_picks: list[Any] = []
        for item in picks:
            if not isinstance(item, dict):
                normalized_picks.append(item)
                continue
            row = dict(item)
            entry_id = row.get("entry_id") or row.get("id")
            reason = row.get("reason") or row.get("rationale") or row.get("why")
            clean: dict[str, Any] = {}
            if entry_id is not None:
                clean["entry_id"] = entry_id
            if reason is not None:
                clean["reason"] = reason
            normalized_picks.append(clean)
        out["picks"] = normalized_picks
    mode = out.get("mode")
    if isinstance(mode, str):
        raw = mode.strip().lower()
        mode_aliases = {
            "整章重写": "rewrite",
            "重写": "rewrite",
            "改写": "rewrite",
            "整章": "rewrite",
            "只续写": "continue",
            "续写": "continue",
            "补结尾": "continue",
            "只续写·补结尾": "continue",
        }
        out["mode"] = mode_aliases.get(raw, raw)
    return out


def _normalize_update_plan(args: dict[str, Any]) -> dict[str, Any]:
    """计划清单模型偶尔把 items 回成“一件一行”的字符串/字符串数组。"""
    out = dict(args)
    items = out.get("items")
    if isinstance(items, dict):
        items = [items]
    elif isinstance(items, str):
        text = items.strip()
        parsed = _json_object_if_string(text)
        if isinstance(parsed, list):
            items = parsed
        elif isinstance(parsed, dict):
            items = [parsed]
        else:
            rows: list[dict[str, Any]] = []
            for raw in text.splitlines():
                line = raw.strip()
                if not line:
                    continue
                # 容忍常见列表前缀：`1.` / `1、` / `-` / `*` / `•`
                line = re.sub(r"^(?:[-*•]\s+|\d+\s*[.、)]\s*)", "", line).strip()
                if line:
                    rows.append({"title": line})
            items = rows
    if isinstance(items, list):
        status_aliases = {
            "todo": "pending",
            "待办": "pending",
            "未开始": "pending",
            "还没动": "pending",
            "doing": "active",
            "in_progress": "active",
            "进行中": "active",
            "在做": "active",
            "完成": "done",
            "已完成": "done",
            "做完了": "done",
            "失败": "failed",
            "没做成": "failed",
        }
        normalized: list[Any] = []
        for item in items:
            if isinstance(item, str):
                line = re.sub(
                    r"^(?:[-*•]\s+|\d+\s*[.、)]\s*)", "", item.strip()
                ).strip()
                if line:
                    normalized.append({"title": line})
                continue
            if not isinstance(item, dict):
                normalized.append(item)
                continue
            row = dict(item)
            if "title" not in row:
                for alias in ("task", "name", "label", "item"):
                    if alias in row:
                        row["title"] = row.pop(alias)
                        break
            if isinstance(row.get("status"), str):
                status = row["status"].strip().lower()
                row["status"] = status_aliases.get(status, row["status"].strip())
            normalized.append(row)
        out["items"] = normalized
    mode = out.get("mode")
    if isinstance(mode, str):
        raw = mode.strip().lower()
        mode_aliases = {
            "替换": "replace",
            "重开": "replace",
            "重置": "replace",
            "更新": "merge",
            "合并": "merge",
        }
        out["mode"] = mode_aliases.get(raw, raw)
    return out


_ARG_NORMALIZERS = {
    "draft_worldbuilding": _normalize_world_draft,
    "draft_character": _normalize_draft_character,
    "settings_intro": _normalize_settings_intro,
    "read_settings": _normalize_read_settings,
    "draft_volume_plan": _normalize_volume_plan,
    "draft_prose_plan": _normalize_prose_plan,
    "update_plan": _normalize_update_plan,
}


def _normalize_schema_value(schema: dict[str, Any], value: Any) -> Any:
    """全工具通用的 schema 驱动入口归一化（不猜业务语义，不绕过校验）。

    - object/array 的 JSON 字符串解包为真实容器；
    - integer/number/boolean 字符串转真实类型；
    - enum 去首尾空白并做大小写规范化；
    - 递归处理已声明字段（未知字段原样留给 validate_args 报错）。
    """
    if not isinstance(schema, dict):
        return value
    typ = schema.get("type")
    if isinstance(typ, list):
        typ = next((item for item in typ if item != "null"), typ[0] if typ else None)
    if isinstance(value, str):
        if typ == "object":
            parsed = _json_object_if_string(value)
            if isinstance(parsed, dict):
                value = parsed
        elif typ == "array":
            parsed = _json_object_if_string(value)
            if isinstance(parsed, list):
                value = parsed
        elif typ == "integer":
            stripped = value.strip()
            if re.fullmatch(r"[+-]?\d+", stripped):
                value = int(stripped)
        elif typ == "number":
            stripped = value.strip()
            if re.fullmatch(r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?", stripped):
                value = float(stripped) if any(ch in stripped for ch in ".eE") else int(stripped)
        elif typ == "boolean":
            stripped = value.strip().lower()
            if stripped in ("true", "false"):
                value = stripped == "true"
    enum = schema.get("enum")
    if isinstance(enum, list) and value not in enum and isinstance(value, str):
        stripped = value.strip()
        matches = [
            item
            for item in enum
            if isinstance(item, str) and item.lower() == stripped.lower()
        ]
        if len(matches) == 1:
            value = matches[0]
    if isinstance(value, dict):
        props = schema.get("properties")
        if isinstance(props, dict) and props:
            out = dict(value)
            for key, sub in props.items():
                if key in out and isinstance(sub, dict):
                    out[key] = _normalize_schema_value(sub, out[key])
            return out
    elif isinstance(value, list):
        items = schema.get("items")
        if isinstance(items, dict):
            return [_normalize_schema_value(items, item) for item in value]
    return value


def normalize_args(tool: Tool, args: Any) -> Any:
    """按 contract 做入口归一化（通用 schema 驱动＋专项别名/默认），不替代校验。"""
    if not isinstance(args, dict):
        return args
    base: Any = dict(args)
    if isinstance(tool.parameters, dict):
        base = _normalize_schema_value(tool.parameters, base)
        if not isinstance(base, dict):
            return base
    normalizer = _ARG_NORMALIZERS.get(tool.name)
    return normalizer(dict(base)) if normalizer is not None else dict(base)


def prepare_tool_args(tool: Tool, args: Any) -> tuple[Any, list[str]]:
    """统一入口：先归一化再按 schema 校验，返回 (规范化 args, violations)。"""
    normalized = normalize_args(tool, args)
    return normalized, validate_args(tool, normalized)


# ── 内部 Agent 工具缓加载协议：系统只带轻量索引，按需取完整契约 ──────────

TOOL_LOADER_NAME = "load_tool_contract"
CORE_LAZY_TOOL_NAMES: tuple[str, ...] = (
    "read_progress",
    "read_settings",
    "read_page_fields",
)
TOOL_LOADER_DESCRIPTION = (
    "内部工具缓加载：系统只下发工具索引。调用本工具获取指定工具的完整调用说明"
    "（描述、入参 schema、示例、输出形状）。names 指定工具名并成功后，这些工具"
    "才会进入下一步的可调用工具清单；也可用 query 先按关键词搜索候选（不加载）。"
    "一次最多加载 4 个，优先只加载当前真正要用的工具。"
)
TOOL_LOADER_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "names": {
            "type": "array",
            "items": {"type": "string"},
            "description": "要从当前页工具索引加载的工具名（最多 4 个）",
        },
        "query": {
            "type": "string",
            "description": "不确定工具名时用来搜索当前页工具索引的关键词（不加载，只返回候选）",
        },
    },
}


def _normalize_tool_loader(args: dict[str, Any]) -> dict[str, Any]:
    out = dict(args)
    if "names" not in out and "tools" in out:
        out["names"] = out.pop("tools")
    if "names" not in out and "tool_names" in out:
        out["names"] = out.pop("tool_names")
    names = out.get("names")
    if isinstance(names, str):
        raw = names.strip()
        if raw.startswith("["):
            parsed = _json_object_if_string(raw)
            if isinstance(parsed, list):
                names = parsed
        if isinstance(names, str):
            names = [
                item.strip()
                for item in re.split(r"[\s,，、]+", raw)
                if item.strip()
            ]
        out["names"] = names
    if isinstance(names, list):
        out["names"] = [
            str(item).strip()
            for item in names
            if isinstance(item, str) and item.strip()
        ]
    query = out.get("query")
    if isinstance(query, str):
        q = query.strip()
        if q:
            out["query"] = q
        else:
            out.pop("query", None)
    return out


_ARG_NORMALIZERS[TOOL_LOADER_NAME] = _normalize_tool_loader


def _tool_loader() -> Tool:
    return Tool(
        name=TOOL_LOADER_NAME,
        kind="read",
        description=TOOL_LOADER_DESCRIPTION,
        parameters=TOOL_LOADER_PARAMETERS,
    )


def tool_loader_openai_spec() -> dict[str, Any]:
    return _tool_loader().openai_spec()


def active_openai_specs(
    thread: str, loaded: set[str] | frozenset[str]
) -> list[dict[str, Any]]:
    """native harness 每步实际下发的 schema：基础/已加载工具＋加载器。"""
    return [
        CONTRACTS[name].openai_spec()
        for name in active_tool_names(thread, loaded)
    ] + [tool_loader_openai_spec()]


def allowed_tool_names(thread: str = "") -> list[str]:
    """当前页签实际可用的注册表工具名（稳定顺序）。"""
    from assistant.scopes import tools_for_thread

    allowed = tools_for_thread(thread) if thread else None
    return [
        tool.name
        for tool in TOOL_REGISTRY
        if allowed is None or tool.name in allowed
    ]


def active_tool_names(thread: str, loaded: set[str] | frozenset[str]) -> list[str]:
    """本轮已可调用的真实工具：核心基础工具 + 已显式加载的工具。"""
    core = set(CORE_LAZY_TOOL_NAMES)
    return [name for name in allowed_tool_names(thread) if name in core or name in loaded]


def _short_description(description: str, limit: int = 46) -> str:
    text = " ".join(description.split())
    if not text:
        return ""
    for sep in ("。", "\n", "；"):
        if sep in text and text.index(sep) <= limit:
            text = text[: text.index(sep)]
            break
    return text if len(text) <= limit else text[: limit - 1] + "…"


_KIND_LABELS = {"read": "读", "card": "产卡", "write": "写"}


def lazy_tool_index_text(thread: str = "") -> str:
    """轻量索引：只放工具名、类别、<=46 字摘要与加载方法，不放 schema。"""
    names = allowed_tool_names(thread)
    if not names:
        return "（当前页没有可用工具。）"
    core = [name for name in CORE_LAZY_TOOL_NAMES if name in names]
    lines = [
        f"── 工具索引（缓加载；本页 {len(names)} 个）──",
        (
            "参数协议不随系统常驻。只有基础工具与显式加载过的工具可调用；"
            f"其他工具先调 `{TOOL_LOADER_NAME}`（names 或 query）获取完整说明，加载成功后的下一步才可调用。"
        ),
        f"基础工具（始终可调用）：{', '.join(core)}",
        (
            f"{TOOL_LOADER_NAME}：names=[\"工具名\"] 加载说明（一次最多 4 个）；"
            "query=\"关键词\" 搜索候选（不加载）。"
        ),
    ]
    for kind in ("read", "card", "write"):
        group = [
            name
            for name in names
            if CONTRACTS[name].kind == kind
            and name not in CORE_LAZY_TOOL_NAMES
        ]
        if not group:
            continue
        lines.append(f"{_KIND_LABELS.get(kind, kind)}（按需加载）：")
        for name in group:
            lines.append(
                f"- {name}：{_short_description(CONTRACTS[name].description)}"
            )
    return "\n".join(lines)


def lazy_tool_catalog_text(thread: str = "") -> str:
    """text harness 的轻量目录：索引 + 基础工具完整行（不含其余工具 schema）。"""
    core = [
        name
        for name in CORE_LAZY_TOOL_NAMES
        if name in allowed_tool_names(thread)
    ]
    lines = [lazy_tool_index_text(thread)]
    if core:
        lines.append("基础工具已加载的完整说明：")
        lines.extend(CONTRACTS[name].text_catalog_line() for name in core)
    return "\n".join(lines)


def render_tool_contracts(names: list[str] | tuple[str, ...]) -> str:
    """给已加载工具回喂完整契约（描述、schema、示例、输出形状）。"""
    blocks: list[str] = []
    for name in names:
        contract = CONTRACTS.get(name)
        if contract is None:
            continue
        blocks.append(
            f"### {name}（已加载，可调用）\n"
            f"{contract.description}\n"
            f"入参 schema：{json.dumps(contract.input_schema, ensure_ascii=False, separators=(',', ':'))}\n"
            f"入参示例（只示意字段形状）：{contract.input_hint}\n"
            f"输出：{contract.output_shape}"
        )
    return "\n\n".join(blocks)


def lazy_loaded_tool_docs(
    names: set[str] | frozenset[str], thread: str = ""
) -> str:
    """text harness 追加到 system 的已加载工具完整说明（不含基础工具重复）。"""
    allowed = set(allowed_tool_names(thread))
    selected = [
        name
        for name in TOOL_REGISTRY_NAMES
        if name in names and name in allowed and name not in CORE_LAZY_TOOL_NAMES
    ]
    if not selected:
        return ""
    return "── 已加载工具完整契约 ──\n" + "\n".join(
        CONTRACTS[name].text_catalog_line() for name in selected
    )


def run_tool_loader(
    args: Any,
    thread: str = "",
    *,
    max_load: int = 4,
) -> tuple[ToolResult, list[str]]:
    """执行内部 `load_tool_contract`，返回 (ToolResult, 本次真正加载的工具名)。"""
    tool = _tool_loader()
    normalized, violations = prepare_tool_args(tool, args)
    if violations:
        return ToolResult(ok=False, summary=format_arg_error(tool, violations)), []
    names = normalized.get("names") or []
    query = str(normalized.get("query") or "").strip()
    allowed = allowed_tool_names(thread)
    allowed_set = set(allowed)
    if names:
        if len(names) > max_load:
            return (
                ToolResult(
                    ok=False,
                    summary=(
                        f"一次最多加载 {max_load} 个工具（收到 {len(names)} 个）。"
                        "先只加载本次要用的 1–2 个。"
                    ),
                ),
                [],
            )
        unique: list[str] = []
        for name in names:
            if name not in unique:
                unique.append(name)
        invalid = [name for name in unique if name not in allowed_set]
        if invalid:
            near = allowed[:8]
            return (
                ToolResult(
                    ok=False,
                    summary=(
                        f"这些工具不在当前页索引里，未加载：{', '.join(invalid)}。"
                        f"请从索引选当前页工具，或先用 query 搜索。索引前几项：{', '.join(near)}"
                    ),
                ),
                [],
            )
        loaded = [name for name in unique if name not in CORE_LAZY_TOOL_NAMES]
        summary = render_tool_contracts(unique)
        if loaded:
            summary += f"\n\n已加载：{', '.join(loaded)}。下一步可按说明调用。"
        return ToolResult(ok=True, summary=summary), loaded
    if query:
        tokens = [token.lower() for token in query.split() if token]
        ranked: list[tuple[int, str]] = []
        for name in allowed:
            desc = CONTRACTS[name].description.lower()
            hay = f"{name.lower()} {desc}"
            score = 0
            for token in tokens:
                if token in name.lower():
                    score += 5
                if token in hay:
                    score += 1
            if score:
                ranked.append((score, name))
        ranked.sort(key=lambda item: (-item[0], allowed.index(item[1])))
        if not ranked:
            return (
                ToolResult(
                    ok=True,
                    summary=(
                        f"没有匹配「{query}」的工具。可从工具索引换关键词，"
                        "或直接向作家澄清意图。"
                    ),
                ),
                [],
            )
        rows = [
            f"- {name}：{_short_description(CONTRACTS[name].description)}"
            for _, name in ranked[:8]
        ]
        return (
            ToolResult(
                ok=True,
                summary=(
                    f"匹配「{query}」的候选（尚未加载）：\n"
                    + "\n".join(rows)
                    + "\n用 load_tool_contract(names=[...]) 加载真正要用的（一次最多 4 个）。"
                ),
            ),
            [],
        )
    return (
        ToolResult(
            ok=False,
            summary=(
                "请提供 names（要加载的工具名数组）或 query（关键词搜索）。"
                "基础工具已可调用；其他工具需先加载。"
            ),
        ),
        [],
    )


# 稳定顺序缓存：用于 loaded docs 按注册表顺序生成
TOOL_REGISTRY_NAMES: tuple[str, ...] = tuple(t.name for t in TOOL_REGISTRY)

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
    "ask_user_question": {
        "input_examples": (
            {
                "questions": [
                    {
                        "question": "想往哪个方向写？",
                        "options": [{"label": "方向一"}, {"label": "方向二"}],
                    }
                ]
            },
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
        examples = override.get("input_examples") or _example_from_hint(tool)
        out[tool.name] = ToolContract(
            name=tool.name,
            input_schema=tool.parameters or {"type": "object", "properties": {}},
            input_examples=examples,
            # 模型可见的入参示例＝真实合法的首选示例（而非把所有可选项都塞进
            # 提示：skipped=true / prompt / 旧别名 / 空 fields 会诱导错误调用）。
            input_hint=json.dumps(
                examples[0] if examples else {},
                ensure_ascii=False,
                separators=(", ", ": "),
            ),
            output_shape=override.get("output_shape") or _output_shape(tool),
            output_example=override.get("output_example")
            or _output_example(tool),
            description=tool.description or "",
            kind=tool.kind or "",
            feature_key=tool.feature_key or "",
            risk_level=tool.risk_level or "",
        )
    return out


CONTRACTS: dict[str, ToolContract] = _build()


def manifest_for_thread(
    thread: str = "", *, dialect: str = "openai"
) -> list[dict[str, Any]]:
    """按页签 scope 过滤后的工具清单；native/MCP 共用同一批 contract。

    dialect: ``openai``（native FC）｜``mcp``（MCP tools/list 条目）｜``text``
    若需写 HTTP MCP 适配器，直接序列化 ``dialect="mcp"`` 的结果即可。
    """
    import assistant.tools as tools_mod
    from assistant.scopes import tools_for_thread

    allowed = tools_for_thread(thread) if thread else None
    out: list[dict[str, Any]] = []
    # 动态读模块属性：运行时/测试可增补注册表，manifest/hash 必须随之变化。
    for tool in tools_mod.TOOL_REGISTRY:
        name = tool.name
        if allowed is not None and name not in allowed:
            continue
        contract = CONTRACTS.get(name)
        if contract is not None:
            if dialect == "openai":
                out.append(contract.openai_spec())
            elif dialect == "mcp":
                out.append(contract.mcp_tool())
            elif dialect == "text":
                out.append({"name": name, "text": contract.text_catalog_line()})
            else:
                raise ValueError(f"未知工具清单方言：{dialect}")
        elif dialect == "openai":
            out.append(tool.openai_spec())
        elif dialect == "mcp":
            out.append(
                {
                    "name": name,
                    "description": tool.description,
                    "inputSchema": tool.parameters
                    or {"type": "object", "properties": {}},
                }
            )
        elif dialect == "text":
            out.append(
                {
                    "name": name,
                    "text": f"- {name}：{tool.description} 入参示例：{tool.args_hint}",
                }
            )
        else:
            raise ValueError(f"未知工具清单方言：{dialect}")
    return out


def validate_tool_contracts() -> list[str]:
    """协议门禁：注册表/契约双向对拍＋全量字段/示例/输出格式校验。

    由 app lifespan 显式调用（不在 import 时抛，避免把校验变成导入副作用）。
    """
    names = {t.name for t in TOOL_REGISTRY}
    tools = {t.name: t for t in TOOL_REGISTRY}
    errs: list[str] = []
    missing = sorted(names - set(CONTRACTS))
    orphan = sorted(set(CONTRACTS) - names)
    if missing:
        errs.append(f"缺工具契约：{missing}")
    if orphan:
        errs.append(f"孤儿工具契约：{orphan}")

    def check_schema(node: Any, path: str, name: str) -> None:
        if not isinstance(node, dict):
            errs.append(f"{name}: {path or '<root>'} schema 必须是对象")
            return
        typ = node.get("type")
        if typ is None:
            # 协议允许“任意值”字段（例如 write_settings_field.value 依 field
            # 决定数组/数字/布尔/文本），但必须写清 description 约束。
            if str(node.get("description") or "").strip():
                return
            errs.append(f"{name}: {path or '<root>'} 缺少 type 且无 description")
            return
        valid_types = (
            "object",
            "array",
            "string",
            "integer",
            "number",
            "boolean",
            "null",
        )
        if isinstance(typ, list):
            if not typ or any(item not in valid_types for item in typ):
                errs.append(f"{name}: {path or '<root>'} 缺少合法 type")
                return
            typ = None
        elif typ not in valid_types:
            errs.append(f"{name}: {path or '<root>'} 缺少合法 type")
            return
        enum = node.get("enum")
        if enum is not None and (
            not isinstance(enum, list) or len(enum) == 0
        ):
            errs.append(f"{name}: {path or '<root>'} enum 必须是非空数组")
        if typ == "object":
            props = node.get("properties")
            if props is None:
                # 自由对象允许无子 properties，但必须用 description 说明内容，
                # 供模型按说明传对象（如章纲 fields / 画像 naming）。
                if not str(node.get("description") or "").strip():
                    errs.append(
                        f"{name}: {path or '<root>'} 自由对象缺少 description"
                    )
                return
            if not isinstance(props, dict):
                errs.append(f"{name}: {path or '<root>'} properties 必须是对象")
                return
            required = node.get("required")
            if required is not None:
                if not isinstance(required, list):
                    errs.append(f"{name}: {path or '<root>'} required 必须是数组")
                else:
                    for key in required:
                        if key not in props:
                            errs.append(
                                f"{name}: {path or '<root>'} required 字段 {key} 不在 properties"
                            )
            for key, sub in props.items():
                sub_path = f"{path}.{key}" if path else str(key)
                if not isinstance(sub, dict):
                    errs.append(f"{name}: {sub_path} schema 必须是对象")
                    continue
                if not str(sub.get("description") or "").strip():
                    errs.append(f"{name}: {sub_path} 缺少 description")
                check_schema(sub, sub_path, name)
        elif typ == "array":
            items = node.get("items")
            if not isinstance(items, dict):
                errs.append(f"{name}: {path or '<root>'} 数组缺少 items schema")
            else:
                check_schema(items, f"{path}[]", name)

    for name in sorted(names & set(CONTRACTS)):
        c = CONTRACTS[name]
        tool = tools[name]
        if not c.description.strip():
            errs.append(f"{name}: description 为空")
        if c.kind not in ("read", "card", "write"):
            errs.append(f"{name}: kind 非法：{c.kind!r}")
        if c.risk_level not in ("low", "medium", "high"):
            errs.append(f"{name}: risk_level 非法：{c.risk_level!r}")
        if c.description != (tool.description or ""):
            errs.append(f"{name}: description 与注册表不同源")
        if c.kind != (tool.kind or ""):
            errs.append(f"{name}: kind 与注册表不同源")
        if c.risk_level != (tool.risk_level or ""):
            errs.append(f"{name}: risk_level 与注册表不同源")
        if c.input_schema != (
            tool.parameters or {"type": "object", "properties": {}}
        ):
            errs.append(f"{name}: input_schema 与注册表不同源")
        if c.input_schema.get("type") != "object":
            errs.append(f"{name}: 入参根 schema 必须是 object")
        if not isinstance(c.input_schema.get("properties"), dict):
            errs.append(f"{name}: 入参根 schema 缺少 properties 对象")
        check_schema(c.input_schema, "", name)
        if not c.input_examples:
            errs.append(f"{name}: input_examples 为空")
        for idx, example in enumerate(c.input_examples):
            if not isinstance(example, dict):
                errs.append(f"{name}: input_examples[{idx}] 必须是对象")
                continue
            verrs = validate_args(tool, example)
            if verrs:
                errs.append(
                    f"{name}: input_examples[{idx}] 不合法：{'；'.join(verrs)}"
                )
        if not c.input_hint.strip():
            errs.append(f"{name}: input_hint 为空")
        else:
            try:
                hint = json.loads(c.input_hint)
            except (TypeError, ValueError) as exc:
                errs.append(f"{name}: input_hint 不是合法 JSON：{exc}")
            else:
                if not isinstance(hint, dict):
                    errs.append(f"{name}: input_hint 必须是 JSON 对象")
                else:
                    herrs = validate_args(tool, hint)
                    if herrs:
                        errs.append(
                            f"{name}: input_hint 不符合 schema：{'；'.join(herrs)}"
                        )
        if not c.output_shape or not c.output_example:
            errs.append(f"{name}: output 契约为空")
        else:
            if not c.output_shape.strip():
                errs.append(f"{name}: output_shape 为空")
            try:
                sample = json.loads(c.output_example)
            except (TypeError, ValueError) as exc:
                errs.append(f"{name}: output_example 不是合法 JSON：{exc}")
            else:
                if not isinstance(sample, dict):
                    errs.append(f"{name}: output_example 必须是 JSON 对象")
                else:
                    if not isinstance(sample.get("ok"), bool):
                        errs.append(f"{name}: output_example.ok 必须是布尔")
                    if not isinstance(sample.get("summary"), str):
                        errs.append(f"{name}: output_example.summary 必须是字符串")
                    if c.kind == "card" and not isinstance(sample.get("card"), dict):
                        errs.append(
                            f"{name}: card 工具的 output_example 必须含 card 对象"
                        )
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
    allowed = expected if isinstance(expected, list) else [expected]
    ok = actual in allowed or (
        "number" in allowed and actual in ("integer", "number")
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
        min_items = spec.get("minItems")
        max_items = spec.get("maxItems")
        if isinstance(min_items, int) and len(value) < min_items:
            errs.append(f"{path} 至少需要 {min_items} 项")
        if isinstance(max_items, int) and len(value) > max_items:
            errs.append(f"{path} 最多允许 {max_items} 项")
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
