"""Agent 提示词读包层（提示词包优先，C 端兜底稿兜底）。

背景（2026-11-30 boss 拍板）：助手提示词以前散在 C 端代码里，改一句话就要发
C 端版本。本模块把「读包」收成一个薄层：调用方仍保留内置兜底稿，包里有模板就
用包里的——以后改文本只发提示词包，不动 C 端。

三种形态：
- text(name, fallback)：单段话术（访谈脚本/纪律片段）；
- layers(name, **values)：``<<system>>``/``<<user>>`` 分层模板（发散/起名/画像）；
- json_map(name)：JSON 映射模板（域纪律、压缩提示词这类多键片段）。

一律不在这里吞掉包错误之外的东西：缺包、坏 JSON、模板缺失都回落兜底稿，
保证离线/旧包也能跑。
"""

from __future__ import annotations

import json
from typing import Any


def text(name: str, fallback: str = "") -> str:
    """单段模板；缺包/空模板回落 fallback。"""
    try:
        from prompts import load

        body = load(name).strip()
    except Exception:  # noqa: BLE001——缺包不阻断对话
        return fallback
    return body or fallback


def layers(name: str, **values: str) -> tuple[str, str] | None:
    """分层模板 → (system, user)；缺包/缺段回落 None（调用方走兜底稿）。

    用 render_template 逐键 replace，不用 str.format——模板里的 JSON 契约
    （{"characters": …}）会被 format 当成占位符炸掉。
    """
    try:
        from prompt.context import render_template
        from prompts import load_layers

        system, user = load_layers(name)
    except Exception:  # noqa: BLE001
        return None
    if not (system or user):
        return None
    if values:
        system = render_template(system, **values)
        user = render_template(user, **values)
    return system, user


def json_map(name: str) -> dict[str, Any] | None:
    """JSON 映射模板；缺包/坏 JSON/非对象回落 None。"""
    try:
        from prompts import load

        raw = load(name).strip()
        data = json.loads(raw) if raw else None
    except Exception:  # noqa: BLE001
        return None
    return data if isinstance(data, dict) else None
