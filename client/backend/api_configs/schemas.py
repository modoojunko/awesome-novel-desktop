"""Pydantic schemas for API Key Config management."""

from __future__ import annotations

import json
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from .model_limits import (
    MODEL_OUTPUT_MAX,
    MODEL_OUTPUT_MIN,
    default_model_output_limits,
    parse_model_output_limits,
)

# ── Helpers ────────────────────────────────────────────────────────────────

# 接口格式（wire format）：openai | anthropic。请求体里 None = 未传（旧前端），
# 服务层按 vendor/URL 推荐值兜底，与旧版运行时推断等价。
ApiFormat = Literal["openai", "anthropic"]

# 思考强度（c-thinking-config）：GLM-5.3 契约三档——reasoning_effort 顶层参数
# （low 轻度 / high 增强 / max 深度，厂商默认 max）。默认 low：整条链一直按
# 「省 token 省延迟」取向（现状是干脆关思考），开了思考也先给最省的一档。
ThinkingEffort = Literal["low", "high", "max"]


def _validate_model_output_limits(
    value: dict[str, int] | None,
) -> dict[str, int] | None:
    """模型级输出上限：model id → tokens（4096–1,000,000）。"""
    if value is None:
        return None
    if not isinstance(value, dict):
        raise TypeError("模型输出上限必须是 model → tokens 的对象")
    if len(value) > 500:
        raise ValueError("模型输出上限条目过多")
    out: dict[str, int] = {}
    for key, tokens in value.items():
        name = str(key).strip()
        if not name or len(name) > 200:
            raise ValueError("模型名称不能为空或超长")
        try:
            n = int(tokens)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"模型 {name} 的输出上限必须是整数") from exc
        if not (MODEL_OUTPUT_MIN <= n <= MODEL_OUTPUT_MAX):
            raise ValueError(
                f"模型 {name} 的输出上限需在 {MODEL_OUTPUT_MIN}–{MODEL_OUTPUT_MAX} 之间"
            )
        out[name] = n
    return out

KNOWN_VENDORS = {
    "openai",
    "anthropic",
    "deepseek",
    "glm",
    "kimi",
    "qwen",
    "ollama",
    "gemini",
    "doubao",
    "opencode-go-chat",
    "opencode-go-claude",
    "openai-compat",
}


def mask_api_key(key: str) -> str:
    """Mask an API key: show first 8 and last 4 characters."""
    if len(key) <= 16:
        if len(key) <= 4:
            return "****"
        return key[:4] + "****" + key[-4:]
    return key[:8] + "****" + key[-4:]


# ── Request bodies ─────────────────────────────────────────────────────────


class CreateApiConfigBody(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    vendor_id: str
    base_url: str
    api_key: str = ""
    vendor_override: str | None = None
    api_format: ApiFormat | None = None
    # 预填的模型名称落 models 首项（c-api-config-vendor-defaults）；与更新同语义可手动补清单
    models: list[str] | None = None
    # 思考参数（c-thinking-config）：开＝thinking:{type:enabled}＋reasoning_effort；关＝disabled
    thinking_enabled: bool = False
    thinking_effort: ThinkingEffort = "low"
    # 模型级输出上限（c-modelconfig-max-output）：model id → tokens；None＝全走模型默认
    model_output_limits: dict[str, int] | None = None

    @field_validator("vendor_id")
    @classmethod
    def _validate_vendor(cls, v: str) -> str:
        if v not in KNOWN_VENDORS:
            raise ValueError(
                f"Unknown vendor_id '{v}'. Must be one of: {', '.join(sorted(KNOWN_VENDORS))}"
            )
        return v

    @field_validator("model_output_limits")
    @classmethod
    def _check_model_output_limits(
        cls, v: dict[str, int] | None
    ) -> dict[str, int] | None:
        return _validate_model_output_limits(v)


class UpdateApiConfigBody(BaseModel):
    # 与 create 同契约（长度上限 100）：update 侧曾裸奔，超长名可经 PUT 落库
    name: str | None = Field(default=None, min_length=1, max_length=100)
    base_url: str | None = None
    api_key: str | None = None
    vendor_override: str | None = None
    api_format: ApiFormat | None = None
    # 手动补模型清单（部分 Anthropic 兼容端点不提供 /models 列表）
    models: list[str] | None = None
    # 思考参数：None = 未传（不更新）
    thinking_enabled: bool | None = None
    thinking_effort: ThinkingEffort | None = None
    # 模型级输出上限：None = 未传（不更新）；显式 null 由 router 按 model_fields_set 区分＝清空覆盖
    model_output_limits: dict[str, int] | None = None

    @field_validator("model_output_limits")
    @classmethod
    def _check_model_output_limits(
        cls, v: dict[str, int] | None
    ) -> dict[str, int] | None:
        return _validate_model_output_limits(v)


class SetAiModelBody(BaseModel):
    api_config_id: str | None = None
    model: str | None = None


class ApplyModelToAllBody(BaseModel):
    api_config_id: str
    model: str


# ── Response schemas ───────────────────────────────────────────────────────


class ApiConfigResponse(BaseModel):
    id: str
    name: str
    vendor: str
    vendor_display_name: str
    vendor_override: str | None = None
    api_format: str = "openai"
    thinking_enabled: bool = False
    thinking_effort: str = "low"
    model_output_limits: dict[str, int] = {}
    model_output_defaults: dict[str, int] = {}
    base_url: str
    api_key_masked: str
    status: str
    last_test_status: str | None = None
    last_test_error: str | None = None
    last_tested_at: str | None = None
    models: list[str] = []
    models_updated_at: str | None = None
    created_at: str | None = None
    updated_at: str | None = None

    @classmethod
    def from_orm_row(cls, row: Any) -> ApiConfigResponse:
        """Build from a DB row or model instance."""
        models_list: list[str] = []
        if row.get("models"):
            try:
                parsed = json.loads(row["models"])
                if isinstance(parsed, list):
                    models_list = parsed
            except (json.JSONDecodeError, TypeError):
                pass

        raw_key = row.get("api_key", "")
        return cls(
            id=row["id"],
            name=row["name"],
            vendor=row["vendor"],
            vendor_display_name=row.get("vendor_display_name", ""),
            vendor_override=row.get("vendor_override"),
            api_format=row.get("api_format", "openai") or "openai",
            thinking_enabled=bool(row.get("thinking_enabled", False)),
            thinking_effort=row.get("thinking_effort", "low") or "low",
            model_output_limits=parse_model_output_limits(
                row.get("model_output_limits")
            ),
            model_output_defaults=default_model_output_limits(
                row.get("vendor", ""), models_list
            ),
            base_url=row.get("base_url", ""),
            api_key_masked=mask_api_key(raw_key),
            status=row.get("status", "active"),
            last_test_status=row.get("last_test_status"),
            last_test_error=row.get("last_test_error"),
            last_tested_at=_iso_or_none(row.get("last_tested_at")),
            models=models_list,
            models_updated_at=_iso_or_none(row.get("models_updated_at")),
            created_at=_iso_or_none(row.get("created_at")),
            updated_at=_iso_or_none(row.get("updated_at")),
        )


class StatusEntry(BaseModel):
    id: str
    status: str
    last_test_status: str | None = None
    last_test_error: str | None = None
    last_tested_at: str | None = None
    models: list[str] = []
    api_key_masked: str = ""
    vendor: str = ""
    api_format: str = "openai"


class DeleteConfigResponse(BaseModel):
    ok: bool = True
    affected_projects: int = 0
    affected_names: list[str] = []


class UsageSummaryResponse(BaseModel):
    total_all_time: int = 0
    total_this_month: int = 0
    total_today: int = 0
    by_config: list[dict] = []
    queried_at: str | None = None


class PerConfigUsageResponse(BaseModel):
    total_tokens: int = 0
    breakdown: list[dict] = []


class PerProjectUsageResponse(BaseModel):
    total_tokens: int = 0
    by_model: list[dict] = []
    by_operation: list[dict] = []


class ModelHistoryEntry(BaseModel):
    id: str
    changed_at: str
    old_config_name: str | None = None
    new_config_name: str | None = None
    old_model: str | None = None
    new_model: str | None = None
    change_type: str = "switch"


class ModelHistoryResponse(BaseModel):
    history: list[ModelHistoryEntry] = []


class ApplyModelResult(BaseModel):
    succeeded: list[str] = []
    failed: list[dict] = []


class AiModelResponse(BaseModel):
    api_config_id: str | None = None
    model: str | None = None
    config_name: str | None = None


class TestRawBody(BaseModel):
    vendor_id: str
    base_url: str
    api_key: str = ""
    api_format: ApiFormat = "openai"
    # 探针优先模型 id（表单模型名称）；空则按「列表首个→候选首个」取
    model: str | None = None
    # 思考参数（c-thinking-config）：探针按表单当前值发，与保存后的生成行为同判据
    thinking_enabled: bool = False
    thinking_effort: ThinkingEffort = "low"


class TestConfigBody(BaseModel):
    """已存配置连接测试的可选请求体（编辑弹窗改选模型/思考后试连）。

    model＝探针优先模型覆盖，缺省/空按已存 models 首项取；
    thinking_enabled/thinking_effort＝思考参数覆盖（表单当前值），None 按已存值。
    """

    model: str | None = None
    thinking_enabled: bool | None = None
    thinking_effort: ThinkingEffort | None = None


class FetchModelsBody(BaseModel):
    """只拉清单轻探针的 raw 请求体（未保存态，c-api-config-auto-models）。

    与 TestRawBody 同形去掉 model——轻探针不发生成请求，没有「探针优先模型」概念。
    """

    vendor_id: str
    base_url: str
    api_key: str = ""
    api_format: ApiFormat = "openai"


class EnsureModelsBody(BaseModel):
    """后台保鲜请求体（c-model-list-auto-refresh）。

    config_ids 缺省＝当前用户全部活跃写作配置；force 供手动刷新绕过 TTL/退避。
    """

    config_ids: list[str] | None = None
    force: bool = False


class TestResultResponse(BaseModel):
    ok: bool
    status: str
    models: list[str] | None = None
    error: str | None = None


def _iso_or_none(val: Any) -> str | None:
    if val is None:
        return None
    if hasattr(val, "isoformat"):
        return val.isoformat()
    return str(val)
