"""c-agent-runtime-sqlite 2.7：每 run 的 token/成本预算计量与检查。

口径（design §6.1 / assistant-runtime 资源上限 / PD2-26–29）：

- 预算属于**单次 run**（``agent_runs.id``）；新 run（包括显式继续产生的新 run）
  重新从 0 起算。默认 token 预算 1,000,000，成本上限默认关闭（``None``）；
  两者都是 :class:`RuntimeLimits` 里的产品配置（``AgentWorker.limits``），不是
  作者设置。两者都启用时先到者触发。
- 计量来源与落库：
  * AgentLoop 主调用（native/text 分支）：``AgentLoop.on_usage`` → executor
    ``_on_usage`` → :class:`RunBudgetTracker`；自动压缩由 executor 的
    ``agent_compaction_service`` 走同一 usage sink 计入。
  * 工具内部/摘要/记忆等经 ``ai_client`` 发的模型调用：executor 在 run 执行期间
    把 tracker 绑定为 ContextVar sink（``bind_run_usage_sink``），``ai_client.
    AIClient._log_call`` 成功行调用 :func:`note_model_usage`；主循环自己的
    ``assistant_step``/``assistant_compact`` 经 on_usage 上报，sink 按 operation
    过滤，避免重复计数。
  * 成本：只在调用方/适配器确实提供 ``cost`` 时累计（``RunUsage.cost`` /
    ``note_model_usage(..., cost=...)``）。当前 ``ai_client`` 只回传 token 用量
    （``usage`` 字典与 StreamEvent 都没有金额），因此生产链路在还没有服务端
    计价来源时不会凭空估算成本，成本上限启用也不会被伪造的金额触发。
- 持久化只复用现有 ``run.usage`` 事件（``agent_events``，按 ``run_id`` 归属），
  payload 形状沿用 ``{run_id, tokens_in, tokens_out, cost}``，**每条是增量**：
  ``sum(run.usage)`` 即该 run 已用量，可跨重启/等待审批恢复审计。恢复时还把
  ``agent_attempts`` 的 tokens 与事件累计做对账取较大值，把差额作为下一条增量
  补记，避免重复计数同时不丢已落库的 attempt 用量。不新增表/列。
- 本模块**不**实现循环，不设步数/工具次数上限；只回答“是否已到量”以及
  “到量的是 token 还是启用后的成本”。
"""

from __future__ import annotations

import json
import math
from contextvars import ContextVar, Token
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from assistant.agent_runtime_limits import RuntimeLimits
from models.agent_runtime import AgentAttempt, AgentEvent

#: 与 ``agent_worker.EVENT_RUN_USAGE`` 同名（常量重复定义避免循环 import）。
EVENT_RUN_USAGE = "run.usage"

#: AgentLoop 自己通过 ``on_usage`` 上报的 operation；ai_client sink 要跳过它们，
#: 否则主循环/自动 compact 会被 on_usage + _log_call 记两次。
LOOP_REPORTED_OPERATIONS = frozenset({"assistant_step", "assistant_compact"})

#: 预算触顶的触发来源（也是 RunExecutionResult.budget_trigger 的合法值）。
BUDGET_TRIGGER_TOKENS = "tokens"
BUDGET_TRIGGER_COST = "cost"
BUDGET_TRIGGERS = (BUDGET_TRIGGER_TOKENS, BUDGET_TRIGGER_COST)


class BudgetExhaustedError(Exception):
    """在下一步模型/工具调用前发现预算已到量：抛给 executor 收口。

    loop 的 hooks 抛出的异常原样上抛（fail-closed），executor 捕获后不再发起
    模型/工具调用，改用 ``budget_exhausted`` 非成功终态收口并保留已交付前缀。
    """

    def __init__(self, status: BudgetStatus) -> None:
        super().__init__(status.failure_message())
        self.status = status
        self.trigger = status.trigger


@dataclass(frozen=True)
class BudgetStatus:
    """某 run 当前已用量 + 生效上限 + 是否触顶（及触发类型）。"""

    tokens_in: int
    tokens_out: int
    cost: float | None
    limit_tokens: int
    limit_cost: float | None
    trigger: str | None = None

    @property
    def used_tokens(self) -> int:
        return self.tokens_in + self.tokens_out

    @property
    def exhausted(self) -> bool:
        return self.trigger in BUDGET_TRIGGERS

    @property
    def cost_triggered(self) -> bool:
        return self.trigger == BUDGET_TRIGGER_COST

    def failure_message(self) -> str:
        if self.trigger == BUDGET_TRIGGER_COST and self.limit_cost is not None:
            return f"这一轮已达到单次费用上限（{self.limit_cost}）"
        return f"这一轮已达到单次用量上限（{self.limit_tokens:,} tokens）"

    def as_dict(self) -> dict[str, Any]:
        return {
            "tokens_in": self.tokens_in,
            "tokens_out": self.tokens_out,
            "used_tokens": self.used_tokens,
            "cost": self.cost,
            "limit_tokens": self.limit_tokens,
            "limit_cost": self.limit_cost,
            "trigger": self.trigger,
        }


def evaluate_budget(
    *,
    tokens_in: int,
    tokens_out: int,
    cost: float | None,
    limits: RuntimeLimits,
) -> BudgetStatus:
    """按当前累计用量与产品上限判定是否触顶。

    token 口径 = tokens_in + tokens_out（单次 run 全部模型调用的输入+输出）。
    成本上限为 ``None`` 时是关闭状态，无论 cost 多大都不触发；成本为 ``None``
    （无服务端可得金额）时也不触发成本判定，token 仍然生效。
    两者在同一次增量里都越过阈值时，用“超出比例更高者”近似先到者，相等记 token。
    """
    total = max(0, int(tokens_in or 0)) + max(0, int(tokens_out or 0))
    token_exceeded = total >= limits.run_token_budget
    cost_exceeded = (
        limits.run_cost_budget is not None
        and cost is not None
        and float(cost) >= float(limits.run_cost_budget)
    )
    trigger: str | None = None
    if token_exceeded and cost_exceeded:
        token_ratio = total / float(limits.run_token_budget)
        cost_ratio = float(cost) / float(limits.run_cost_budget)  # type: ignore[arg-type]
        trigger = (
            BUDGET_TRIGGER_COST if cost_ratio > token_ratio else BUDGET_TRIGGER_TOKENS
        )
    elif token_exceeded:
        trigger = BUDGET_TRIGGER_TOKENS
    elif cost_exceeded:
        trigger = BUDGET_TRIGGER_COST
    return BudgetStatus(
        tokens_in=max(0, int(tokens_in or 0)),
        tokens_out=max(0, int(tokens_out or 0)),
        cost=(float(cost) if cost is not None else None),
        limit_tokens=limits.run_token_budget,
        limit_cost=limits.run_cost_budget,
        trigger=trigger,
    )


@dataclass(frozen=True)
class PersistedBudgetUsage:
    """从持久记录汇总出的同 run 已用量（事件增量 + attempts 对账）。"""

    events_tokens_in: int = 0
    events_tokens_out: int = 0
    events_cost: float = 0.0
    events_cost_seen: bool = False
    attempts_tokens_in: int = 0
    attempts_tokens_out: int = 0

    @property
    def reconciled_tokens_in(self) -> int:
        return max(self.events_tokens_in, self.attempts_tokens_in)

    @property
    def reconciled_tokens_out(self) -> int:
        return max(self.events_tokens_out, self.attempts_tokens_out)


@dataclass(frozen=True)
class BudgetDelta:
    """一次待写入 ``run.usage`` 的增量。"""

    tokens_in: int
    tokens_out: int
    cost: float | None = None

    @property
    def is_zero(self) -> bool:
        return (
            self.tokens_in == 0
            and self.tokens_out == 0
            and (self.cost is None or self.cost <= 0)
        )


def _payload_dict(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _non_negative_int(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    try:
        number = int(value)
    except (TypeError, ValueError, OverflowError):
        return 0
    return max(0, number)


def _non_negative_cost(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if not math.isfinite(number) or number < 0:
        return None
    return number


async def load_persisted_usage(
    db: AsyncSession, run_id: str
) -> PersistedBudgetUsage:
    """汇总该 run 已持久化的用量（只读）。

    - ``run.usage`` 事件：按 run_id 归属的所有增量之和（既有 worker/executor 的
      ``record_usage`` 语义就是增量事件）；cost 只累计确实带数值的条目。
    - ``agent_attempts``：该 run 各 attempt 的 tokens_in/out 之和。仅与事件累计
      对账用：取较大值，避免 attempt 已 flush 但 usage 事件尚未写出的尾部丢账，
      也避免恢复时重复计数。
    """
    events_tokens_in = 0
    events_tokens_out = 0
    events_cost = 0.0
    events_cost_seen = False
    rows = await db.execute(
        select(AgentEvent.payload_json).where(
            AgentEvent.run_id == run_id,
            AgentEvent.type == EVENT_RUN_USAGE,
        )
    )
    for raw in rows.scalars().all():
        payload = _payload_dict(raw)
        events_tokens_in += _non_negative_int(payload.get("tokens_in"))
        events_tokens_out += _non_negative_int(payload.get("tokens_out"))
        cost = _non_negative_cost(payload.get("cost"))
        if cost is not None:
            events_cost += cost
            events_cost_seen = True

    attempt_row = (
        await db.execute(
            select(
                func.coalesce(func.sum(AgentAttempt.tokens_in), 0),
                func.coalesce(func.sum(AgentAttempt.tokens_out), 0),
            ).where(AgentAttempt.run_id == run_id)
        )
    ).one()
    return PersistedBudgetUsage(
        events_tokens_in=events_tokens_in,
        events_tokens_out=events_tokens_out,
        events_cost=events_cost,
        events_cost_seen=events_cost_seen,
        attempts_tokens_in=_non_negative_int(attempt_row[0]),
        attempts_tokens_out=_non_negative_int(attempt_row[1]),
    )


class RunBudgetTracker:
    """单次 run 的内存用量记账器（由 executor 每次 execute 新建）。"""

    def __init__(self, limits: RuntimeLimits) -> None:
        self.limits = limits
        self.tokens_in = 0
        self.tokens_out = 0
        self.cost: float | None = None
        self._pending_tokens_in = 0
        self._pending_tokens_out = 0
        self._pending_cost: float | None = None

    def seed(self, persisted: PersistedBudgetUsage) -> None:
        """从持久累计恢复；attempts 超出事件的部分补成待记增量（防重复计数）。"""
        self.tokens_in = persisted.reconciled_tokens_in
        self.tokens_out = persisted.reconciled_tokens_out
        self.cost = (
            float(persisted.events_cost) if persisted.events_cost_seen else None
        )
        self._pending_tokens_in = self.tokens_in - persisted.events_tokens_in
        self._pending_tokens_out = self.tokens_out - persisted.events_tokens_out
        # 事件里的 cost 已经持久化，无需补记；恢复出的 token 差额没有成本。
        self._pending_cost = None

    def record(
        self,
        tokens_in: int = 0,
        tokens_out: int = 0,
        *,
        cost: float | None = None,
    ) -> None:
        """累加一次模型调用的用量；负值/非法值剔除（不信任外部计数）。"""
        ti = _non_negative_int(tokens_in)
        to = _non_negative_int(tokens_out)
        self.tokens_in += ti
        self.tokens_out += to
        self._pending_tokens_in += ti
        self._pending_tokens_out += to
        if cost is not None:
            amount = _non_negative_cost(cost)
            if amount is not None:
                self.cost = amount if self.cost is None else self.cost + amount
                self._pending_cost = (
                    amount
                    if self._pending_cost is None
                    else self._pending_cost + amount
                )

    def record_model_usage(
        self,
        tokens_in: int = 0,
        tokens_out: int = 0,
        *,
        cost: float | None = None,
        operation: str = "",
        model: str = "",
    ) -> None:
        """ContextVar sink 的签名（operation/model 仅保留给未来归因，不落库）。"""
        self.record(tokens_in, tokens_out, cost=cost)

    def take_pending(self) -> BudgetDelta | None:
        """取走自上次持久化以来的增量（无增量返回 None）。"""
        delta = BudgetDelta(
            tokens_in=self._pending_tokens_in,
            tokens_out=self._pending_tokens_out,
            cost=self._pending_cost,
        )
        self._pending_tokens_in = 0
        self._pending_tokens_out = 0
        self._pending_cost = None
        return None if delta.is_zero else delta

    def status(self) -> BudgetStatus:
        return evaluate_budget(
            tokens_in=self.tokens_in,
            tokens_out=self.tokens_out,
            cost=self.cost,
            limits=self.limits,
        )


# ── 进程内 ContextVar sink（ai_client._log_call → 当前 run 的 tracker）────────


_CURRENT_RUN_USAGE_SINK: ContextVar[RunBudgetTracker | None] = ContextVar(
    "agent_run_usage_sink", default=None
)


def bind_run_usage_sink(tracker: RunBudgetTracker) -> Token:
    """executor 在 run 执行期间绑定 sink；返回 reset 用的 token。"""
    return _CURRENT_RUN_USAGE_SINK.set(tracker)


def reset_run_usage_sink(token: Token) -> None:
    _CURRENT_RUN_USAGE_SINK.reset(token)


def current_run_usage_sink() -> RunBudgetTracker | None:
    return _CURRENT_RUN_USAGE_SINK.get()


def note_model_usage(
    tokens_in: int = 0,
    tokens_out: int = 0,
    *,
    cost: float | None = None,
    operation: str = "",
    model: str = "",
) -> None:
    """ai_client 成功模型调用出口的同步计量入口（无绑定 run 时是 no-op）。

    AgentLoop 自己经 ``on_usage`` 上报的 ``assistant_step`` / ``assistant_compact``
    在这里跳过，避免与 on_usage 重复计数；其它 operation（工具内部模型调用、
    摘要/记忆调用等）都计入当前 run。
    """
    sink = _CURRENT_RUN_USAGE_SINK.get()
    if sink is None:
        return
    if operation in LOOP_REPORTED_OPERATIONS:
        return
    sink.record_model_usage(
        tokens_in, tokens_out, cost=cost, operation=operation, model=model
    )


__all__ = [
    "BUDGET_TRIGGERS",
    "BUDGET_TRIGGER_COST",
    "BUDGET_TRIGGER_TOKENS",
    "EVENT_RUN_USAGE",
    "LOOP_REPORTED_OPERATIONS",
    "BudgetDelta",
    "BudgetExhaustedError",
    "BudgetStatus",
    "PersistedBudgetUsage",
    "RunBudgetTracker",
    "bind_run_usage_sink",
    "current_run_usage_sink",
    "evaluate_budget",
    "load_persisted_usage",
    "note_model_usage",
    "reset_run_usage_sink",
]
