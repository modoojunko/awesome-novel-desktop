"""模型级单次输出上限（c-modelconfig-max-output）。

大模型属性，不是连接配置：同一 API 配置下不同模型可有不同的 `max_tokens`。
存储形态＝`ApiConfig.model_output_limits` JSON（model id → tokens）；未显式配置
的模型统一走正文安全默认 32K——官方最大值（DeepSeek 393216 / GLM 131072 等）
由用户按模型手填。

与前端 `vendorDefaults.defaultModelOutputTokens` 同口径；改动两处一起对齐。
"""

from __future__ import annotations

import json
from typing import Any

MODEL_OUTPUT_MIN = 4096
MODEL_OUTPUT_MAX = 1_000_000
DEFAULT_MODEL_OUTPUT_TOKENS = 32_768


def default_model_output_tokens(_vendor: str, _model: str) -> int:
    """正文安全默认：所有模型 32K；官方最大值由用户按模型手填。

    单次输出上限＝思考＋正文合计。非 anthropic 落位（GLM、DeepSeek openai、
    其它 OpenAI 兼容）当前没有思考预算封顶；把官方最大值做成默认，会在思考型
    模型上放大「思考烧满预算」的等待/成本窗口。默认统一保守 32K，DeepSeek
    393216 / GLM 131072 等官方上限在模型配置里按需填写。
    """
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
