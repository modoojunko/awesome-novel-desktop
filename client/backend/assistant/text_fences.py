"""代码围栏剥离（工具调用泄漏检测用）。

模型在围栏里举例说明工具语法，是“讲解”不是真实调用；检测/抢救前先剥掉
```/~~~ 块与行内代码，避免把示例当泄漏。无任何项目内依赖，供 actions 与
tool_call_salvage 共用（防止循环导入）。
"""

from __future__ import annotations

import re

_FENCED = re.compile(r"```.*?```|~~~.*?~~~|`[^`\n]*`", re.DOTALL)


def strip_fenced(text: str) -> str:
    """剥掉代码围栏与行内代码，返回剩余文本。"""
    if not text:
        return ""
    return _FENCED.sub("", text)
