"""模型级单次输出上限（c-modelconfig-max-output）。

大模型属性，不是连接配置：同一 API 配置下不同模型可有不同的 `max_tokens`。
存储形态＝`ApiConfig.model_output_limits` JSON（model id → tokens）；未显式配置
的模型走模型族默认（有据的取官方/拆书能力表值，其余回系统默认）。

与前端 `vendorDefaults.defaultModelOutputTokens` 同口径；改动两处一起对齐。
"""

from __future__ import annotations

import json
from typing import Any

MODEL_OUTPUT_MIN = 4096
MODEL_OUTPUT_MAX = 1_000_000
DEFAULT_MODEL_OUTPUT_TOKENS = 32_768


def default_model_output_tokens(vendor: str, model: str) -> int:
    """供应商默认输出上限（模型属性；`model` 保留给未来按型号细分）。

    有据的供应商（与 deconstruct/capabilities.py 同源）：
    - DeepSeek 官方：1M 上下文 / 393,216 输出（2026-10 查证）——非思考主力，
      放大不改变正文出的量。
    - GLM 官方 128K 输出，但 GLM 走 openai 协议、当前没有思考预算封顶；正文
      默认按 32K，把 128K 留给用户按模型手动调高（避免思考烧满更大预算）。
    - MiniMax M3/M4：官方未公布单次输出上限，保守 32K；其它中转/兼容供应商
      也回 32K，避免按未核实的数字放大（跨厂托管的同名模型不跟官方值）。
    """
    v = (vendor or "").strip().lower()
    if v == "deepseek":
        return 393_216
    return DEFAULT_MODEL_OUTPUT_TOKENS


def parse_model_output_limits(raw: Any) -> dict[str, int]:
    """JSON 列/字典 → 合法 map；坏 JSON、非法值静默丢弃（不阻塞配置读取）。"""
    if isinstance(raw, dict):
        data: Any = raw
    elif isinstance(raw, str) and raw.strip():
        try:
            data = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            return {}
    else:
        return {}
    if not isinstance(data, dict):
        return {}
    out: dict[str, int] = {}
    for key, value in data.items():
        name = str(key).strip()
        try:
            tokens = int(value)
        except (TypeError, ValueError):
            continue
        if name and MODEL_OUTPUT_MIN <= tokens <= MODEL_OUTPUT_MAX:
            out[name] = tokens
    return out


def serialize_model_output_limits(limits: Any) -> str | None:
    """dict/JSON 串 → JSON 列；非法/空 map 视为无覆盖（None）。"""
    if limits is None:
        return None
    parsed = parse_model_output_limits(limits)
    if not parsed:
        return None
    return json.dumps(parsed, ensure_ascii=False)


def resolve_model_output_tokens(vendor: str, model: str, limits: Any = None) -> int:
    """单个模型的生效上限：显式配置 > 模型族默认。"""
    parsed = parse_model_output_limits(limits)
    if model in parsed:
        return parsed[model]
    return default_model_output_tokens(vendor, model)


def default_model_output_limits(vendor: str, models: list[str]) -> dict[str, int]:
    """配置读出口的默认值面（不入库）：清单内每个模型的供应商默认。

    与显式覆盖 `model_output_limits` 分开返回——前端展示生效值，但只回写
    用户改过/与默认不同的覆盖，避免一次保存把所有默认固化成显式值。
    """
    return {
        model: default_model_output_tokens(vendor, model)
        for model in models
        if model
    }
