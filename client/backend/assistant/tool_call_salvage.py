"""通用文本工具调用 salvage（c-agent-native-tools）。

模型可能把结构化 tool_calls 写成文本：DSML、`<tool_call>` JSON、Qwen/Hermes
`<function=...>` XML、截断 XML、嵌入 `{name,arguments}`、裸 `toolname {args}`。
本模块只在 provider/harness 边界使用：只认本次允许的工具名；代码围栏里的示例
不参与；抢救失败由调用方走可重试错误，不把原文当回答。
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from assistant.actions import (
    ACT_SENTINEL,
    dsml_shape_at,
    parse_dsml_action,
    protocol_shape_at,
)
from assistant.text_fences import strip_fenced

KnownNames = set[str] | Callable[[str], bool] | None

_TOOLCALL_BLOCK = re.compile(r"<tool_call>\s*(.*?)\s*</tool_call>", re.IGNORECASE | re.DOTALL)
_FUNCTION_BLOCK = re.compile(
    r"<function\s*=\s*(?P<name>[^>\s]+)\s*>(?P<body>.*?)</function\s*>",
    re.IGNORECASE | re.DOTALL,
)
_FUNCTION_OPEN_TRUNCATED = re.compile(
    r"<function\s*=\s*(?P<name>[^>\s]+)\s*>(?P<body>(?:(?!</function\s*>).)*)$",
    re.IGNORECASE | re.DOTALL,
)
_PARAM_BLOCK = re.compile(
    r"<parameter\s*=\s*(?P<key>[^>\s]+)\s*>(?P<val>.*?)</parameter\s*>",
    re.IGNORECASE | re.DOTALL,
)

_LEAK_MARKERS = (
    "<tool_call>",
    "</tool_call>",
    "<function=",
    "</function>",
    "<parameter=",
    "</parameter>",
    "<invoke ",
    "</invoke>",
)
_BARE_TOOL_AT = re.compile(
    r"(?<![A-Za-z0-9_])[A-Za-z_][A-Za-z0-9_]{2,}\s*(?:[:=]\s*)?"
)


@dataclass
class SalvagedCall:
    name: str
    arguments: dict[str, Any]
    args_raw: str
    start: int = 0


@dataclass
class SalvageResult:
    calls: list[SalvagedCall] = field(default_factory=list)
    prefix: str = ""


def _allowed(name: str, known: KnownNames) -> bool:
    if not name:
        return False
    if known is None:
        return False  # 调用方未给白名单时不做抢救（宁漏勿误执行）
    if callable(known):
        return bool(known(name))
    return name in known


def _loads(text: str) -> Any:
    try:
        return json.loads(text)
    except (TypeError, json.JSONDecodeError):
        return None


def _extract_balanced(text: str, start: int) -> str | None:
    """返回从 text[start] 起的平衡 {...}/[...]（字符串感知）；不闭合返回 None。"""
    if start < 0 or start >= len(text):
        return None
    open_ch = text[start]
    if open_ch not in "{[":
        return None
    close_ch = "]" if open_ch == "[" else "}"
    depth = 0
    in_str = False
    esc = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
        elif ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                return text[start : i + 1]
    return None


def _iter_top_objects(text: str):
    """产出 (start, balanced_json_object)；数组括号忽略。"""
    i = 0
    while i < len(text):
        if text[i] == "{":
            sub = _extract_balanced(text, i)
            if sub:
                yield i, sub
                i += len(sub)
                continue
        i += 1


def _coerce_param(raw: str) -> Any:
    s = raw.strip()
    if s and not any(c.isspace() for c in s):
        v = _loads(s)
        if isinstance(v, (dict, list, int, float, bool)):
            return v
    return s


def _from_object(obj: Any, known: KnownNames) -> tuple[str, dict[str, Any]] | None:
    """从 {"name","arguments"}（或数组元素）构造调用；不是工具对象返回 None。"""
    if not isinstance(obj, dict):
        return None
    name = obj.get("name")
    if not isinstance(name, str) or not _allowed(name, known):
        return None
    args = obj.get("arguments", obj.get("parameters"))
    if args is None:
        args = {}
    if isinstance(args, str):
        parsed = _loads(args)
        args = parsed if isinstance(parsed, dict) else {}
    if not isinstance(args, dict):
        return None
    return name, args


def _call_from(name: str, args: dict[str, Any], start: int) -> SalvagedCall:
    return SalvagedCall(
        name=name,
        arguments=args,
        args_raw=json.dumps(args, ensure_ascii=False),
        start=start,
    )


def salvage_tool_calls(
    text: str, known: KnownNames = None, *, strict: bool = False
) -> SalvageResult:
    """从文本抢救工具调用；只认 known 里的名字，返回 calls＋第一个标记前的叙述。

    strict=True（native 分支）：只认显式标记（DSML/`<tool_call>`/Qwen XML/
    截断 XML），不扫嵌入对象和裸 toolname——native 正常回答里的工具 JSON 不能
    被执行。文本协议路径保持默认 False（兼容旧裸片段）。
    """
    raw = text or ""
    clean = strip_fenced(raw)
    if not clean.strip():
        return SalvageResult(prefix=raw.strip())

    # 1) DSML（复用 actions 的解析，单一实现）
    dsml_at = dsml_shape_at(clean)
    if dsml_at >= 0:
        parsed = parse_dsml_action(clean[dsml_at:])
        if parsed is not None:
            name = str(parsed.get("tool") or "")
            args = parsed.get("args")
            if _allowed(name, known) and isinstance(args, dict):
                return SalvageResult(
                    calls=[_call_from(name, args, dsml_at)],
                    prefix=clean[:dsml_at].strip(),
                )

    # 2) <tool_call>{...}</tool_call>（dict / list / 字符串化 arguments）
    calls: list[SalvagedCall] = []
    first_start = -1
    for m in _TOOLCALL_BLOCK.finditer(clean):
        payload = _loads(m.group(1).strip())
        items = payload if isinstance(payload, list) else [payload]
        for item in items:
            got = _from_object(item, known)
            if got:
                if first_start < 0:
                    first_start = m.start()
                calls.append(_call_from(got[0], got[1], m.start()))
    if calls:
        return SalvageResult(
            calls=calls, prefix=clean[:first_start].strip() if first_start >= 0 else ""
        )

    # 3) Qwen/Hermes XML 完整块
    calls = []
    first_start = -1
    for fm in _FUNCTION_BLOCK.finditer(clean):
        name = fm.group("name").strip()
        if not _allowed(name, known):
            continue
        args = {
            pm.group("key").strip(): _coerce_param(pm.group("val"))
            for pm in _PARAM_BLOCK.finditer(fm.group("body"))
        }
        if first_start < 0:
            first_start = fm.start()
        calls.append(_call_from(name, args, fm.start()))
    if calls:
        return SalvageResult(
            calls=calls, prefix=clean[:first_start].strip() if first_start >= 0 else ""
        )

    # 3b) 截断 XML：只保留已闭合 parameter，尾部未闭合参数丢弃
    tm = _FUNCTION_OPEN_TRUNCATED.search(clean)
    if tm:
        name = tm.group("name").strip()
        if _allowed(name, known):
            args = {
                pm.group("key").strip(): _coerce_param(pm.group("val"))
                for pm in _PARAM_BLOCK.finditer(tm.group("body"))
            }
            return SalvageResult(
                calls=[_call_from(name, args, tm.start())],
                prefix=clean[: tm.start()].strip(),
            )

    if strict:
        return SalvageResult(prefix=raw.strip())

    # 4) 正文里嵌入的 {"name","arguments"} 对象
    calls = []
    first_start = -1
    for start, sub in _iter_top_objects(clean):
        obj = _loads(sub)
        if not isinstance(obj, dict) or "name" not in obj:
            continue
        got = _from_object(obj, known)
        if got:
            if first_start < 0:
                first_start = start
            calls.append(_call_from(got[0], got[1], start))
    if calls:
        return SalvageResult(
            calls=calls, prefix=clean[:first_start].strip() if first_start >= 0 else ""
        )

    # 5) 裸 toolname {args} / [args]（只认本次允许的工具名）
    names = sorted(known) if isinstance(known, set) else []
    for name in names:
        for m in re.finditer(re.escape(name) + r"\s*[:=]?\s*", clean):
            j = m.end()
            if j >= len(clean) or clean[j] not in "{[":
                continue
            sub = _extract_balanced(clean, j)
            parsed = _loads(sub) if sub else None
            if isinstance(parsed, dict):
                return SalvageResult(
                    calls=[_call_from(name, parsed, m.start())],
                    prefix=clean[: m.start()].strip(),
                )
            if isinstance(parsed, list):
                # 单参数工具的裸数组：没有 schema 时无法确定参数名，不猜
                continue
    return SalvageResult(prefix=raw.strip())


def looks_like_unparsed_tool_call(
    text: str, *, include_text_protocol: bool = False
) -> bool:
    """剥掉代码围栏后，文本是否仍带工具调用标记（泄漏判据）。

    native 路径额外把 ===ACT=== 文本协议算作泄漏：native 模型应只返回
    结构化 tool_calls，看到文本协议说明它没服从，不能当 final 正文交付。
    文本协议路径不能开这个开关——合法的 ===ACT=== 由 parse_action 先消费。
    """
    clean = strip_fenced(text or "")
    if not clean.strip():
        return False
    if dsml_shape_at(clean) >= 0:
        return True
    if include_text_protocol and ACT_SENTINEL in clean:
        return True
    low = clean.lower()
    return any(marker in low for marker in _LEAK_MARKERS)


def looks_like_text_tool_syntax(text: str) -> bool:
    """不认工具名的文本调用形态检测（native 泄漏用，不执行）。

    覆盖未知工具名的 `{"name":...,"arguments":...}` 和正文里任意位置的
    `toolname {args}`；代码围栏里的讲解先剥除。只用于判泄漏/可重试错误，
    真正的执行仍走 strict salvage 的白名单。
    """
    clean = strip_fenced(text or "")
    if not clean.strip():
        return False
    # 文本动作 JSON（无 ===ACT=== 哨兵）：{"action":"tool","tool":...,"args":...}
    if protocol_shape_at(clean) >= 0:
        return True
    for _start, sub in _iter_top_objects(clean):
        obj = _loads(sub)
        if (
            isinstance(obj, dict)
            and isinstance(obj.get("name"), str)
            and ("arguments" in obj or "parameters" in obj)
        ):
            return True
    for m in _BARE_TOOL_AT.finditer(clean):
        j = m.end()
        if j >= len(clean) or clean[j] not in "{[":
            continue
        sub = _extract_balanced(clean, j)
        if sub and isinstance(_loads(sub), dict):
            return True
    return False
