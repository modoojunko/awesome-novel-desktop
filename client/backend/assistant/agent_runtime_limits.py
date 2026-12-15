"""c-agent-runtime-sqlite 1.5/1.6：助手运行时产品配置默认值。

这些上限是**产品配置**，不是作者设置：作者界面不提供修改/调高入口。当前
版本仓内还没有统一的“服务端产品配置下发”层，因此这里只提供明确的默认
常量和一个纯数据覆盖入口 :meth:`RuntimeLimits.from_product_config`；后续
1.4/API 集成应从服务端产品配置读取后把 ``RuntimeLimits`` 传入队列/调度
服务，不要从作者设置或请求体接受这些值。

默认值（``assistant-runtime`` / design §6.1 / PD2-26）：

- 每用户活跃 run 并发 2
- 每书活跃 run 并发 1
- 每线程待处理队列深度 10（四态都算，活跃 run 不算）
- 每 run token 预算 1,000,000
- 每 run 成本上限：默认关闭（``None``），启用后与 token 先到者触发

活跃 run 状态始终是 ``running/waiting_approval/cancelling``（见
``agent_repository.ACTIVE_RUN_STATUSES``），这里不重复定义状态枚举。
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, replace
from enum import Enum
from typing import Any

DEFAULT_MAX_ACTIVE_RUNS_PER_USER = 2
DEFAULT_MAX_ACTIVE_RUNS_PER_BOOK = 1
DEFAULT_MAX_PENDING_ITEMS_PER_THREAD = 10
DEFAULT_RUN_TOKEN_BUDGET = 1_000_000
DEFAULT_RUN_COST_BUDGET: float | None = None


class QueueWaitReason(str, Enum):
    """给并发等待事件/错误用的等待范围标签（不是 inbox status_reason 枚举）。"""

    USER = "user"
    BOOK = "book"


#: 产品配置字段别名：兼容后续产品配置段可能使用的命名。
_FIELD_ALIASES: dict[str, tuple[str, ...]] = {
    "max_active_runs_per_user": (
        "max_active_runs_per_user",
        "user_concurrency_limit",
        "user_active_run_limit",
        "max_concurrent_runs_per_user",
    ),
    "max_active_runs_per_book": (
        "max_active_runs_per_book",
        "book_concurrency_limit",
        "book_active_run_limit",
        "max_concurrent_runs_per_book",
    ),
    "max_pending_items_per_thread": (
        "max_pending_items_per_thread",
        "thread_queue_limit",
        "queue_limit",
        "queue_depth_limit",
    ),
    "run_token_budget": (
        "run_token_budget",
        "max_tokens_per_run",
        "limit_tokens",
        "token_budget",
    ),
    "run_cost_budget": (
        "run_cost_budget",
        "max_cost_per_run",
        "limit_cost",
        "cost_budget",
    ),
}


def _require_positive_int(name: str, value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{name} 必须是正整数，收到 {value!r}")
    return value


@dataclass(frozen=True)
class RuntimeLimits:
    """一次请求/一次调度使用的产品配置快照（不可变）。"""

    max_active_runs_per_user: int = DEFAULT_MAX_ACTIVE_RUNS_PER_USER
    max_active_runs_per_book: int = DEFAULT_MAX_ACTIVE_RUNS_PER_BOOK
    max_pending_items_per_thread: int = DEFAULT_MAX_PENDING_ITEMS_PER_THREAD
    run_token_budget: int = DEFAULT_RUN_TOKEN_BUDGET
    run_cost_budget: float | None = DEFAULT_RUN_COST_BUDGET

    def __post_init__(self) -> None:
        for field_name in (
            "max_active_runs_per_user",
            "max_active_runs_per_book",
            "max_pending_items_per_thread",
            "run_token_budget",
        ):
            _require_positive_int(field_name, getattr(self, field_name))
        cost = self.run_cost_budget
        if cost is not None and (
            isinstance(cost, bool)
            or not isinstance(cost, (int, float))
            or not math.isfinite(float(cost))
            or float(cost) <= 0
        ):
            raise ValueError(f"run_cost_budget 必须为正数或 None，收到 {cost!r}")

    @classmethod
    def from_product_config(
        cls, config: Mapping[str, Any] | None = None
    ) -> RuntimeLimits:
        """从服务端产品配置段读取覆盖项；未给的字段沿用产品默认值。

        未知键被忽略（产品配置段可能同时携带与运行时上限无关的字段）。
        本函数只接受显式传入的配置映射，不读取作者设置/请求体。
        """
        if not config:
            return cls()
        values: dict[str, Any] = {}
        for field_name, aliases in _FIELD_ALIASES.items():
            for alias in aliases:
                if alias in config and config[alias] is not None:
                    values[field_name] = config[alias]
                    break
        if "run_cost_budget" in values and values["run_cost_budget"] is not None:
            raw_cost = values["run_cost_budget"]
            if isinstance(raw_cost, bool) or not isinstance(raw_cost, (int, float)):
                raise ValueError(f"run_cost_budget 必须为正数或 None，收到 {raw_cost!r}")
            values["run_cost_budget"] = float(raw_cost)
        return cls(**values)

    def with_overrides(self, **changes: Any) -> RuntimeLimits:
        """返回替换少量字段后的新快照（不修改全局/原对象）。"""
        return replace(self, **changes)

    def as_dict(self) -> dict[str, int | float | None]:
        return {
            "max_active_runs_per_user": self.max_active_runs_per_user,
            "max_active_runs_per_book": self.max_active_runs_per_book,
            "max_pending_items_per_thread": self.max_pending_items_per_thread,
            "run_token_budget": self.run_token_budget,
            "run_cost_budget": self.run_cost_budget,
        }


DEFAULT_RUNTIME_LIMITS = RuntimeLimits()


def default_runtime_limits() -> RuntimeLimits:
    """返回产品默认上限快照（后续产品配置层可替换为按配置构造的快照）。"""
    return DEFAULT_RUNTIME_LIMITS


# ── 固定文案（使用实际产品配置值；供服务端错误/事件携带）────────────────


def queue_full_message(queue_limit: int) -> str:
    return (
        f"这个对话的待处理消息已满（上限 {queue_limit} 条）。"
        "请等前面的消息处理完，或先移除一条，再发送。"
    )


def concurrency_wait_message(
    *,
    reason: str,
    user_limit: int,
    book_limit: int,
) -> str:
    """按等待范围返回产品固定文案；事件 payload 另行携带实际 limit 数值。"""
    if reason == "book":
        return "这本书已有助手在运行，这条已排队，有空位后自动开始。"
    return (
        f"当前已有 {user_limit} 个助手任务在运行，"
        "这条已排队，有空位后自动开始。"
    )


def budget_exhausted_message(
    limits: RuntimeLimits,
    *,
    paused_count: int,
    cost_triggered: bool = False,
) -> str:
    """预算触顶固定文案（token 或已启用的成本上限先触发）。"""
    if cost_triggered and limits.run_cost_budget is not None:
        head = f"这一轮已达到单次费用上限（{limits.run_cost_budget}）"
    else:
        head = (
            "这一轮已达到单次用量上限"
            f"（{limits.run_token_budget:,} tokens）"
        )
    return (
        f"{head}，已停止继续生成。已生成的内容保留。"
        f"后面 {paused_count} 条消息已暂停，点‘继续’会另起新一轮。"
    )
