"""Canonical context projection + context capacity (c-agent-context-compaction 1.1/1.4).

这个模块只做两件纯读的事，供后续 ``c-agent-context-compaction`` 的压缩/装配接线复用：

1. **canonical 投影器** —— 从新运行时的 durable 记录（``agent_messages`` /
   ``agent_compactions`` / ``agent_artifacts`` / ``agent_events``）确定性重建外发
   prompt 消息。它不读旧 ``session_store``，不修改任何表，也不是旧的
   ``context.build_outbound_window``（旧 builder / 旧 harness 原样保留）。
   投影规则按来源类型显式声明：

   - user/assistant 文本：进入（沿用旧 native/text 的文本口径）；
   - assistant tool_call + role=tool 结果：``native`` 时只在**同一轮 run** 内成对
     进入；跨轮只保留 assistant 文本，不默认回传历史 tool_calls（spec §1）；
     ``text`` 时沿用旧协议（assistant 文本 / ``[tool result]`` user 观察行）；
   - assistant 行上的 ``reasoning_content``：只在 ``echo_reasoning`` 为真时随
     对应 assistant 行回传（DeepSeek 等 provider 的 native 要求）；
   - 事件（``agent_events``）：全部是 UI/审计/过程记录，**不直接进入 outbound**；
     artifact/plan 类事件只在投影报告的决策里标记为 summarize；
   - artifact（``agent_artifacts``）：payload 不进入 prompt，只保留有界的引用摘要
     （id/kind/target/status/title），供 read_artifact 或显式摘要使用；
   - compaction（``agent_compactions``）：取最新一条有摘要的记录的
     ``covered_through_seq``，输出 ``[摘要块] + messages(seq > covered)``，摘要块
     复用 ``assistant.compact.compacted_block`` 的既有格式，不再用下标/文本锚。

2. **上下文容量 API** —— 用与旧 compact 完全相同的 ``estimate_tokens`` 编码启发式
   （``json.dumps`` 字符数 // 4）计量 system prompt、tools schema 与 outbound
   历史消息；模型窗口来自模型表 / provider 表 / 显式配置，未知模型用保守默认并
   带 ``window_source``。不再固定 128k，也不伪造数字：

   - ``resolve_context_window(...)``：返回窗口与来源；
   - ``estimate_context_tokens(...)``：返回分项（system/tools/messages/dynamic）；
   - ``context_capacity(...)``：返回 ``estimated_tokens/window/pct/should_compact``
     等完整字段；
   - ``context_capacity_provider``：``agent_snapshot_service.get_thread_snapshot(
     context_provider=...)`` 可注入的回调；成功返回容量字典，任何读取/估算错误
     返回 ``None``（不让 snapshot 因容量失败）。

字段口径（快照 ``context_capacity`` 槽位）：

.. code-block:: json

    {
      "estimated_tokens": 1234,   // 全部计入：system + tools + messages + dynamic
      "window": 128000,
      "pct": 0.96,                // 百分比 0..100（保留 1 位小数）
      "ratio": 0.0096,            // 0..1，便于程序判定
      "should_compact": false,
      "threshold_tokens": 102400,
      "threshold_pct": 0.8,
      "remaining_tokens": 126766,
      "window_source": "model_table",   // configured | model_table | provider_default | unknown_model_default
      "window_matched": "deepseek",
      "model": "deepseek-chat",
      "provider": "openai",
      "vendor": "deepseek",
      "estimator": "chars/4",
      "breakdown": {
        "system": 900,
        "tools": 2000,
        "messages": 100,
        "dynamic": 0,
        "total": 3000
      }
    }

``threshold_tokens`` / ``should_compact`` 复用现有 ``assistant.compact`` 的
``trigger_tokens`` / ``should_compact``（80% 窗口、250k 上限），不另造阈值算法。
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from assistant import compact as compact_mod

logger = logging.getLogger(__name__)

# ── 投影策略声明 ─────────────────────────────────────────────────────

ACTION_ENTER = "enter"
ACTION_SUMMARIZE = "summarize"
ACTION_DROP = "drop"


@dataclass(frozen=True)
class ProjectionPolicy:
    """一类来源的投影声明：进入 outbound / 以摘要进入 / 丢弃。"""

    action: str
    reason: str


#: 事件投影策略（事件不直接进 prompt；与 durable message 重复的内容由 message 载体投影）。
#: 说明：``enter`` 目前没有事件类型——所有模型可见内容在 canonical 日志里都有
#: message/artifact/compaction 载体；事件只做审计与 UI，不重复喂给模型。
EVENT_PROJECTION_POLICY: dict[str, ProjectionPolicy] = {
    "assistant.thinking": ProjectionPolicy(
        ACTION_DROP, "reasoning 不走事件：仅随原生 assistant 行按 echo 规则回传"
    ),
    "assistant.text_delta": ProjectionPolicy(ACTION_DROP, "流式增量不持久化进上下文"),
    "assistant.text": ProjectionPolicy(
        ACTION_DROP, "与 agent_messages(role=assistant, kind=text) 重复"
    ),
    "assistant.message": ProjectionPolicy(
        ACTION_DROP, "与 agent_messages(role=assistant, kind=text) 重复"
    ),
    "assistant.attempt_started": ProjectionPolicy(
        ACTION_DROP, "attempt 生命周期，不进 prompt"
    ),
    "assistant.attempt_settled": ProjectionPolicy(
        ACTION_DROP, "attempt 生命周期，不进 prompt"
    ),
    "assistant.error": ProjectionPolicy(ACTION_DROP, "错误展示事件，不进 prompt"),
    "assistant.gate": ProjectionPolicy(
        ACTION_DROP, "审批卡是 UI/策略事件，不进 prompt"
    ),
    "assistant.plan": ProjectionPolicy(
        ACTION_SUMMARIZE, "计划卡只以 artifact 引用摘要可读，原文不进 prompt"
    ),
    "tool.call": ProjectionPolicy(
        ACTION_DROP, "与 agent_messages(kind=tool_call) 重复"
    ),
    "tool.step_started": ProjectionPolicy(ACTION_DROP, "工具过程事件，不进 prompt"),
    "tool.step_finished": ProjectionPolicy(
        ACTION_DROP, "与 agent_messages(role=tool) 重复；结果细节仅经配对 tool 行"
    ),
    "tool.artifact": ProjectionPolicy(
        ACTION_SUMMARIZE, "产物卡只保留 artifact 引用摘要，payload 不进 prompt"
    ),
    "run.started": ProjectionPolicy(ACTION_DROP, "run 生命周期，不进 prompt"),
    "run.step": ProjectionPolicy(ACTION_DROP, "run 生命周期，不进 prompt"),
    "run.cancelling": ProjectionPolicy(ACTION_DROP, "run 生命周期，不进 prompt"),
    "run.cancel_requested": ProjectionPolicy(ACTION_DROP, "run 生命周期，不进 prompt"),
    "run.waiting_approval": ProjectionPolicy(ACTION_DROP, "run 生命周期，不进 prompt"),
    "run.resumed": ProjectionPolicy(ACTION_DROP, "run 生命周期，不进 prompt"),
    "run.usage": ProjectionPolicy(ACTION_DROP, "用量审计，不进 prompt"),
    "run.terminal": ProjectionPolicy(ACTION_DROP, "run 终态事件，不进 prompt"),
    "run.budget_exhausted": ProjectionPolicy(ACTION_DROP, "预算事件，不进 prompt"),
    "run.turn_closed": ProjectionPolicy(ACTION_DROP, "轮次收口事件，不进 prompt"),
    "approval.created": ProjectionPolicy(ACTION_DROP, "审批状态事件，不进 prompt"),
    "approval.decided": ProjectionPolicy(ACTION_DROP, "审批状态事件，不进 prompt"),
    "approval.expired": ProjectionPolicy(ACTION_DROP, "审批状态事件，不进 prompt"),
    "approval.cancelled": ProjectionPolicy(ACTION_DROP, "审批状态事件，不进 prompt"),
    "approval.superseded": ProjectionPolicy(ACTION_DROP, "审批状态事件，不进 prompt"),
    "interaction.changed": ProjectionPolicy(ACTION_DROP, "交互卡状态事件，不进 prompt"),
    "write.effect": ProjectionPolicy(ACTION_DROP, "写回执审计事件，不进 prompt"),
    "write.effect.undone": ProjectionPolicy(ACTION_DROP, "撤销审计事件，不进 prompt"),
    "fence.changed": ProjectionPolicy(ACTION_DROP, "维护 fence 事件，不进 prompt"),
    "account.state_changed": ProjectionPolicy(ACTION_DROP, "账号状态事件，不进 prompt"),
    "grants.changed": ProjectionPolicy(ACTION_DROP, "书级授权事件，不进 prompt"),
    "thread.queue_state_changed": ProjectionPolicy(
        ACTION_DROP, "队列状态事件，不进 prompt"
    ),
    "thread.queue_changed": ProjectionPolicy(ACTION_DROP, "队列内容事件，不进 prompt"),
    "thread.current_session_changed": ProjectionPolicy(
        ACTION_DROP, "线程当前会话指针事件，不进 prompt"
    ),
    "user.profile_paused_changed": ProjectionPolicy(
        ACTION_DROP, "画像状态事件，不进 prompt"
    ),
    "user.profile_cleared": ProjectionPolicy(ACTION_DROP, "画像清除事件，不进 prompt"),
    "compaction.start": ProjectionPolicy(
        ACTION_DROP, "压缩生命周期事件，不进 prompt；摘要只经 compaction 记录投影"
    ),
    "compaction.summary": ProjectionPolicy(
        ACTION_DROP, "压缩摘要事件只做审计/UI，摘要正文以 agent_compactions 为准"
    ),
    "compaction.end": ProjectionPolicy(ACTION_DROP, "压缩生命周期事件，不进 prompt"),
    "compaction.failed": ProjectionPolicy(ACTION_DROP, "压缩失败事件，不进 prompt"),
    "compaction.prune": ProjectionPolicy(ACTION_DROP, "工具结果裁剪审计事件，不进 prompt"),
}

#: 未知事件默认丢弃（未知来源不能静默进入模型上下文）。
UNKNOWN_EVENT_POLICY = ProjectionPolicy(ACTION_DROP, "未知事件类型默认丢弃")

#: artifact 的投影声明：payload 不进 prompt，仅保留有界引用摘要。
ARTIFACT_PROJECTION_POLICY = ProjectionPolicy(
    ACTION_SUMMARIZE,
    "artifact payload 不进入 prompt；仅保留有界引用摘要供 read_artifact/显式摘要",
)

#: compaction 的投影声明：被覆盖的 canonical 消息由最新摘要块替代。
COMPACTION_PROJECTION_POLICY = ProjectionPolicy(
    ACTION_SUMMARIZE, "covered_through_seq 内的消息由最新摘要块替代"
)

#: message 的投影声明（按 role/kind；具体动作在投影时还要看配对与 native 模式）。
MESSAGE_PROJECTION_POLICY: dict[str, ProjectionPolicy] = {
    "user.text": ProjectionPolicy(ACTION_ENTER, "user 文本原样进入"),
    "assistant.text": ProjectionPolicy(ACTION_ENTER, "assistant 文本原样进入"),
    "assistant.tool_call": ProjectionPolicy(
        ACTION_ENTER, "native 同轮配对进入；跨轮不默认回传 tool_calls"
    ),
    "tool.tool_result": ProjectionPolicy(
        ACTION_ENTER,
        "native 仅与已发出的同轮 tool_call 配对进入；text 映射为 user 观察行",
    ),
    "other": ProjectionPolicy(ACTION_DROP, "未知 role/kind 默认丢弃"),
}


# ── 数据形状 ─────────────────────────────────────────────────────────


@dataclass
class ProjectionDecision:
    """一条 canonical 记录（或一类策略命中）的投影判断。"""

    source: str  # message | event | artifact | compaction | dynamic
    source_id: str
    action: str  # enter | summarize | drop
    reason: str
    seq: int | None = None
    source_kind: str = ""
    detail: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "source": self.source,
            "source_id": self.source_id,
            "action": self.action,
            "reason": self.reason,
        }
        if self.seq is not None:
            out["seq"] = self.seq
        if self.source_kind:
            out["source_kind"] = self.source_kind
        if self.detail:
            out["detail"] = self.detail
        return out


@dataclass
class ProjectionResult:
    """投影输出：可直接发往模型的 messages + 可审计的决策/引用边车。"""

    messages: list[dict[str, Any]]
    decisions: list[ProjectionDecision]
    covered_through_seq: int = 0
    compaction_id: str | None = None
    artifact_refs: list[dict[str, Any]] = field(default_factory=list)
    native: bool = False
    echo_reasoning: bool = False
    latest_seq: int = 0

    def stats(self) -> dict[str, int]:
        counts = {ACTION_ENTER: 0, ACTION_SUMMARIZE: 0, ACTION_DROP: 0}
        for decision in self.decisions:
            counts[decision.action] = counts.get(decision.action, 0) + 1
        return counts

    def snapshot(self) -> dict[str, Any]:
        """测试/审计用快照：outbound messages + 每条 canonical 记录的判决。"""
        return {
            "messages": self.messages,
            "decisions": [d.to_dict() for d in self.decisions],
            "artifact_refs": self.artifact_refs,
            "covered_through_seq": self.covered_through_seq,
            "compaction_id": self.compaction_id,
            "latest_seq": self.latest_seq,
            "native": self.native,
            "echo_reasoning": self.echo_reasoning,
            "stats": self.stats(),
        }

    # 兼容两种直观命名
    to_dict = snapshot


# ── durable 行读取工具（ORM 行或 dict 均可） ─────────────────────────


_MISSING = object()


def _get(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, Mapping):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _payload_of(obj: Any) -> dict[str, Any]:
    raw = _get(obj, "payload_json", _MISSING)
    if raw is _MISSING:
        raw = _get(obj, "payload", None)
    if isinstance(raw, Mapping):
        return dict(raw)
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
        except (TypeError, ValueError):
            return {}
        if isinstance(parsed, Mapping):
            return dict(parsed)
    return {}


def _seq_of(obj: Any, fallback: int) -> int:
    raw = _get(obj, "seq", None)
    try:
        return int(raw) if raw is not None else fallback
    except (TypeError, ValueError):
        return fallback


def _int_or(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _text_of(content: Any) -> str:
    """content 的纯文本读法（content-parts 的图片项按 common 口径记 [image]）。"""
    if isinstance(content, str):
        return content
    if content is None:
        return ""
    if isinstance(content, list):
        parts: list[str] = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, Mapping):
                if part.get("type") == "text":
                    parts.append(str(part.get("text") or ""))
                elif part.get("type") in ("image_url", "image", "input_image"):
                    parts.append("[image]")
        return "\n".join(parts)
    return str(content)


def _has_content(content: Any) -> bool:
    if content is None:
        return False
    if isinstance(content, str):
        return bool(content)
    if isinstance(content, (list, tuple, dict)):
        return bool(content)
    return bool(content)


def _clone_tool_calls(payload: Mapping[str, Any]) -> list[dict[str, Any]]:
    raw = payload.get("tool_calls")
    if not isinstance(raw, list):
        return []
    return [dict(c) for c in raw if isinstance(c, Mapping)]


def _message_id(obj: Any, fallback: str) -> str:
    raw = _get(obj, "id", None)
    return str(raw) if raw not in (None, "") else fallback


def _run_id_of(obj: Any) -> str:
    return str(_get(obj, "run_id", None) or "")


def _sort_time(value: Any) -> str:
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value or "")


# ── canonical 投影 ───────────────────────────────────────────────────


def _pick_current_run(messages: Sequence[Any], explicit: str | None) -> str:
    """确定“当前轮”的 run_id：显式传入优先；否则取最近一条带 run_id 的 user 行。

    返回 ``""`` 表示整段历史都没有 run_id（旧导入/测试种子）：此时把全部消息视作
    同一轮，仍按配对规则投影 tool call/result。
    """
    if explicit is not None:
        return str(explicit)
    # 取最近一条带 run_id 的消息（不只看 user）：排队提交的 user 行可以没有
    # run_id，但随后该 run 的 assistant/tool 行有——不能因此回退到上一轮。
    for row in reversed(messages):
        run = _run_id_of(row)
        if run:
            return run
    return ""


@dataclass
class _CompactionPick:
    row: Any
    covered: int
    summary: str
    working_state: str
    row_id: str
    model: str
    valid: bool


def _compaction_key(row: Any) -> tuple[int, str, str]:
    covered = _int_or(_get(row, "covered_through_seq", 0) or 0)
    created = _sort_time(_get(row, "created_at", None))
    return covered, created, _message_id(row, "")


def _pick_compaction(
    compactions: Sequence[Any],
) -> tuple[_CompactionPick | None, list[Any]]:
    """选最新 compaction（covered_through_seq 最大，时间/ID 次序确定性）。

    返回 ``(active_pick, other_rows)``。空摘要（summary 与 working_state 都空）
    的 compaction 视为未完成/无效，不覆盖任何消息。
    """
    rows = list(compactions or ())
    if not rows:
        return None, []
    ordered = sorted(rows, key=_compaction_key)
    latest = ordered[-1]
    covered = _int_or(_get(latest, "covered_through_seq", 0) or 0)
    summary = str(_get(latest, "summary_text", _get(latest, "summary", "")) or "")
    working_state = str(_get(latest, "working_state", None) or "")
    pick = _CompactionPick(
        row=latest,
        covered=covered,
        summary=summary,
        working_state=working_state,
        row_id=_message_id(latest, ""),
        model=str(_get(latest, "model", None) or ""),
        valid=bool(covered > 0 and (summary.strip() or working_state.strip())),
    )
    return pick, ordered[:-1]


def _artifact_title(payload: Mapping[str, Any]) -> str:
    for key in ("title", "name", "label", "summary"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    plan = payload.get("plan")
    if isinstance(plan, Mapping):
        for key in ("title", "name", "goal"):
            value = plan.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return ""


ARTIFACT_TITLE_MAX_CHARS = 160


def _clip_title(text: str) -> str:
    if len(text) <= ARTIFACT_TITLE_MAX_CHARS:
        return text
    return text[: ARTIFACT_TITLE_MAX_CHARS - 1] + "…"


def _artifact_ref(
    artifact: Any, seq_by_message_id: Mapping[str, int]
) -> dict[str, Any]:
    payload = _payload_of(artifact)
    message_id = str(_get(artifact, "message_id", None) or "")
    return {
        "id": _message_id(artifact, ""),
        "kind": str(_get(artifact, "kind", "") or ""),
        "target_key": _get(artifact, "target_key", None),
        "target_version": _get(artifact, "target_version", None),
        "status": str(_get(artifact, "status", "") or ""),
        "message_id": message_id or None,
        "message_seq": seq_by_message_id.get(message_id) if message_id else None,
        "title": _clip_title(_artifact_title(payload)),
    }


def project_canonical_context(
    messages: Sequence[Any],
    *,
    compactions: Sequence[Any] = (),
    artifacts: Sequence[Any] = (),
    events: Sequence[Any] = (),
    native: bool = False,
    echo_reasoning: bool = False,
    current_run_id: str | None = None,
    include_cross_turn_tools: bool = False,
    dynamic_suffix: str = "",
    preserve_input_order: bool = False,
) -> ProjectionResult:
    """canonical durable 记录 → outbound prompt 消息（纯函数，不改输入）。

    Args:
        messages: ``agent_messages`` 行或等价 dict（seq/role/kind/content/payload_json/
            tool_call_id/run_id...）。按 seq 升序投影。
        compactions: ``agent_compactions`` 行或 dict。取最新有效记录的
            ``covered_through_seq``。
        artifacts: ``agent_artifacts`` 行或 dict；payload 不进 messages，仅生成
            ``artifact_refs`` 边车摘要。
        events: ``agent_events`` 行或 dict；只生成投影判决（全部不直接进 prompt）。
        native: True 走 OpenAI native 形状（assistant.tool_calls + role=tool），
            False 沿用旧文本协议形状。
        echo_reasoning: native 下是否把 ``payload_json.reasoning_content`` 附回
            assistant 行（provider 要求时由能力位传入）。
        current_run_id: 作为“本轮”的 run_id。None 时自动取最近一轮（带 run_id 的
            最近 user 行）。传 ``""`` 可强制没有任何 run 的 tool 配对（跨轮全文本）。
        include_cross_turn_tools: 旧 builder 的全量 native 行为开关（默认 False；
            新口径跨轮不默认回传历史 tool_calls）。
        dynamic_suffix: 可选的本轮动态上下文后缀（页面/进度/画像等），拼到末条
            user 消息尾部并记一条 dynamic 决策。
        preserve_input_order: True＝不按 seq 重排，按传入顺序投影（executor 用
            ``_history_for_turn`` 重排后的队列顺序；compaction 仍用 seq 过滤）。
            默认 False＝按 seq 升序（canonical 日志的天然顺序）。

    Returns:
        :class:`ProjectionResult`，包含 outbound ``messages`` 与逐条判决。
    """
    decisions: list[ProjectionDecision] = []
    rows = list(messages or ())
    if preserve_input_order:
        normalized = [(idx, row, _seq_of(row, idx + 1)) for idx, row in enumerate(rows)]
    else:
        ordered = sorted(
            enumerate(rows),
            key=lambda pair: (_seq_of(pair[1], pair[0] + 1), pair[0]),
        )
        normalized = [(idx, row, _seq_of(row, idx + 1)) for idx, row in ordered]
    latest_seq = max((seq for _, _, seq in normalized), default=0)

    # ── compaction：最新摘要块 + 未覆盖消息 ────────────────────────
    pick, older = _pick_compaction(compactions)
    active = pick if pick is not None and pick.valid else None
    covered_through = active.covered if active is not None else 0
    if pick is not None:
        if active is not None:
            decisions.append(
                ProjectionDecision(
                    source="compaction",
                    source_id=pick.row_id,
                    action=ACTION_SUMMARIZE,
                    reason=COMPACTION_PROJECTION_POLICY.reason,
                    detail={
                        "covered_through_seq": pick.covered,
                        "model": pick.model or None,
                    },
                )
            )
        else:
            decisions.append(
                ProjectionDecision(
                    source="compaction",
                    source_id=pick.row_id,
                    action=ACTION_DROP,
                    reason="compaction 无摘要内容（未完成），不覆盖消息",
                    detail={"covered_through_seq": pick.covered},
                )
            )
    for old in older:
        decisions.append(
            ProjectionDecision(
                source="compaction",
                source_id=_message_id(old, ""),
                action=ACTION_DROP,
                reason="被更新的 compaction 覆盖",
            )
        )

    outbound: list[dict[str, Any]] = []
    if active is not None:
        # 新上下文只用 covered_through_seq 定位；渲染摘要块不构造旧 CompactionState，
        # 避免把旧轮内下标偷渡进新投影。
        outbound.append(
            {
                "role": "user",
                "content": compact_mod.compacted_block_from_parts(
                    summary_text=active.summary,
                    working_state=active.working_state,
                ),
            }
        )

    remaining = [row for _, row, seq in normalized if seq > covered_through]
    seq_by_message_id = {
        str(_get(row, "id", "") or ""): seq
        for _, row, seq in normalized
        if _get(row, "id", None)
    }

    current_run = _pick_current_run(remaining, current_run_id)
    # 只有位于 assistant tool_call 之后的 tool 结果才算配对（按 seq 校验顺序），
    # 不能把倒序/错位的 tool 行当成合法结果，否则 native 请求会出现孤儿 tool_call。
    result_seq_by_call_id: dict[str, int] = {}
    for _, row, seq in normalized:
        if seq <= covered_through or str(_get(row, "role", "") or "") != "tool":
            continue
        call_id = str(_get(row, "tool_call_id", "") or "")
        if call_id:
            result_seq_by_call_id.setdefault(call_id, seq)
    emitted_call_ids: set[str] = set()

    for _, row, seq in normalized:
        role = str(_get(row, "role", "") or "")
        kind = str(_get(row, "kind", "") or "")
        raw_content = _get(row, "content", "")
        payload = _payload_of(row)
        row_id = _message_id(row, f"seq:{seq}")

        if seq <= covered_through:
            decisions.append(
                ProjectionDecision(
                    source="message",
                    source_id=row_id,
                    seq=seq,
                    source_kind=f"{role}.{kind}" if kind else role,
                    action=ACTION_SUMMARIZE,
                    reason="covered_by_compaction",
                    detail={"covered_through_seq": covered_through},
                )
            )
            continue

        if role == "user":
            content = raw_content if native else _text_of(raw_content)
            if not _has_content(content):
                decisions.append(
                    ProjectionDecision(
                        source="message",
                        source_id=row_id,
                        seq=seq,
                        source_kind=f"{role}.{kind}" if kind else role,
                        action=ACTION_DROP,
                        reason="empty_user_content",
                    )
                )
                continue
            outbound.append({"role": "user", "content": _copy_content(content, native)})
            decisions.append(
                ProjectionDecision(
                    source="message",
                    source_id=row_id,
                    seq=seq,
                    source_kind=f"{role}.{kind}" if kind else role,
                    action=ACTION_ENTER,
                    reason="user_text",
                )
            )
            continue

        if role == "assistant":
            if kind == "tool_call":
                calls = _clone_tool_calls(payload)
                this_turn = include_cross_turn_tools or _run_id_of(row) == current_run
                content = raw_content if native else _text_of(raw_content)
                reasoning = str(payload.get("reasoning_content") or "")
                if native and this_turn:
                    valid = [
                        c
                        for c in calls
                        if result_seq_by_call_id.get(str(c.get("id") or ""), -1) > seq
                    ]
                    if valid:
                        entry: dict[str, Any] = {
                            "role": "assistant",
                            "content": _copy_content(content, True),
                            "tool_calls": valid,
                        }
                        if echo_reasoning and reasoning:
                            entry["reasoning_content"] = reasoning
                        outbound.append(entry)
                        emitted_call_ids.update(str(c.get("id") or "") for c in valid)
                        valid_ids = {str(c.get("id") or "") for c in valid}
                        dropped_calls = [
                            str(c.get("id") or "")
                            for c in calls
                            if str(c.get("id") or "") not in valid_ids
                        ]
                        decisions.append(
                            ProjectionDecision(
                                source="message",
                                source_id=row_id,
                                seq=seq,
                                source_kind=f"{role}.{kind}",
                                action=ACTION_ENTER,
                                reason="native_tool_call_paired",
                                detail=(
                                    {"dropped_orphan_call_ids": dropped_calls}
                                    if dropped_calls
                                    else {}
                                ),
                            )
                        )
                        continue
                    if _has_content(content):
                        # 与旧 native builder 对齐：tool_call 无配对结果时只发文本，
                        # 不额外附加 reasoning。
                        outbound.append(
                            {
                                "role": "assistant",
                                "content": _copy_content(content, True),
                            }
                        )
                        decisions.append(
                            ProjectionDecision(
                                source="message",
                                source_id=row_id,
                                seq=seq,
                                source_kind=f"{role}.{kind}",
                                action=ACTION_ENTER,
                                reason=(
                                    "native_tool_call_unpaired_text_only"
                                    if calls
                                    else "assistant_tool_call_without_tool_calls"
                                ),
                            )
                        )
                        continue
                    decisions.append(
                        ProjectionDecision(
                            source="message",
                            source_id=row_id,
                            seq=seq,
                            source_kind=f"{role}.{kind}",
                            action=ACTION_DROP,
                            reason=(
                                "orphan_tool_call_empty"
                                if calls
                                else "assistant_empty_content"
                            ),
                        )
                    )
                    continue
                # text harness：沿用旧协议——tool_call 行只留 assistant 文本（空则占位）。
                if native:
                    # 跨轮 native：只保留 assistant 文本，不回传历史 tool_calls/结果。
                    if _has_content(content):
                        entry = {
                            "role": "assistant",
                            "content": _copy_content(content, True),
                        }
                        if echo_reasoning and reasoning:
                            entry["reasoning_content"] = reasoning
                        outbound.append(entry)
                        decisions.append(
                            ProjectionDecision(
                                source="message",
                                source_id=row_id,
                                seq=seq,
                                source_kind=f"{role}.{kind}",
                                action=ACTION_ENTER,
                                reason="cross_turn_tool_history_text_only",
                            )
                        )
                    else:
                        decisions.append(
                            ProjectionDecision(
                                source="message",
                                source_id=row_id,
                                seq=seq,
                                source_kind=f"{role}.{kind}",
                                action=ACTION_DROP,
                                reason="cross_turn_tool_history_dropped",
                            )
                        )
                    continue
                text = _text_of(raw_content) or "（这一步没有产出可读正文。）"
                outbound.append({"role": "assistant", "content": text})
                decisions.append(
                    ProjectionDecision(
                        source="message",
                        source_id=row_id,
                        seq=seq,
                        source_kind=f"{role}.{kind}",
                        action=ACTION_ENTER,
                        reason="text_tool_step",
                    )
                )
                continue

            content = raw_content if native else _text_of(raw_content)
            if not _has_content(content):
                decisions.append(
                    ProjectionDecision(
                        source="message",
                        source_id=row_id,
                        seq=seq,
                        source_kind=f"{role}.{kind}" if kind else role,
                        action=ACTION_DROP,
                        reason="assistant_empty_content",
                    )
                )
                continue
            entry = {"role": "assistant", "content": _copy_content(content, native)}
            reasoning = str(payload.get("reasoning_content") or "")
            if native and echo_reasoning and reasoning:
                entry["reasoning_content"] = reasoning
            outbound.append(entry)
            decisions.append(
                ProjectionDecision(
                    source="message",
                    source_id=row_id,
                    seq=seq,
                    source_kind=f"{role}.{kind}" if kind else role,
                    action=ACTION_ENTER,
                    reason="assistant_text",
                )
            )
            continue

        if role == "tool":
            content = raw_content if native else _text_of(raw_content)
            call_id = str(_get(row, "tool_call_id", "") or "")
            if native:
                if call_id and call_id in emitted_call_ids:
                    outbound.append(
                        {
                            "role": "tool",
                            "tool_call_id": call_id,
                            "content": _copy_content(content, True),
                        }
                    )
                    decisions.append(
                        ProjectionDecision(
                            source="message",
                            source_id=row_id,
                            seq=seq,
                            source_kind=f"{role}.{kind}" if kind else role,
                            action=ACTION_ENTER,
                            reason="native_tool_result_paired",
                        )
                    )
                else:
                    decisions.append(
                        ProjectionDecision(
                            source="message",
                            source_id=row_id,
                            seq=seq,
                            source_kind=f"{role}.{kind}" if kind else role,
                            action=ACTION_DROP,
                            reason=(
                                "orphan_tool_result"
                                if call_id
                                else "tool_result_missing_call_id"
                            ),
                        )
                    )
            else:
                outbound.append(
                    {"role": "user", "content": f"[tool result] {_text_of(content)}"}
                )
                decisions.append(
                    ProjectionDecision(
                        source="message",
                        source_id=row_id,
                        seq=seq,
                        source_kind=f"{role}.{kind}" if kind else role,
                        action=ACTION_ENTER,
                        reason="text_tool_result",
                    )
                )
            continue

        decisions.append(
            ProjectionDecision(
                source="message",
                source_id=row_id,
                seq=seq,
                source_kind=f"{role}.{kind}" if kind else role,
                action=ACTION_DROP,
                reason="unsupported_role",
            )
        )

    # ── 动态上下文后缀：只拼末条 user 消息，不创系统前缀 ───────────
    if dynamic_suffix:
        last_user = next(
            (
                i
                for i in range(len(outbound) - 1, -1, -1)
                if outbound[i].get("role") == "user"
            ),
            None,
        )
        if last_user is not None:
            current = outbound[last_user].get("content")
            if isinstance(current, list):
                outbound[last_user] = {
                    **outbound[last_user],
                    "content": [
                        *current,
                        {"type": "text", "text": dynamic_suffix},
                    ],
                }
            else:
                outbound[last_user] = {
                    **outbound[last_user],
                    "content": f"{current or ''}\n{dynamic_suffix}",
                }
        else:
            outbound.append({"role": "user", "content": dynamic_suffix})
        decisions.append(
            ProjectionDecision(
                source="dynamic",
                source_id="dynamic_suffix",
                action=ACTION_ENTER,
                reason="appended_to_last_user_message",
            )
        )

    # ── artifact：payload 不过闸，只留有界引用摘要 ──────────────────
    artifact_refs: list[dict[str, Any]] = []
    for artifact in artifacts or ():
        ref = _artifact_ref(artifact, seq_by_message_id)
        artifact_refs.append(ref)
        decisions.append(
            ProjectionDecision(
                source="artifact",
                source_id=ref["id"] or str(ref.get("message_id") or ""),
                seq=ref.get("message_seq"),
                source_kind=ref.get("kind") or "artifact",
                action=ACTION_SUMMARIZE,
                reason=ARTIFACT_PROJECTION_POLICY.reason,
                detail={
                    "artifact_id": ref["id"],
                    "kind": ref["kind"],
                    "status": ref["status"],
                },
            )
        )

    # ── 事件：声明式判决，不直接进 prompt ─────────────────────────
    for event in events or ():
        event_type = str(_get(event, "type", _get(event, "event_type", "")) or "")
        policy = EVENT_PROJECTION_POLICY.get(event_type, UNKNOWN_EVENT_POLICY)
        decisions.append(
            ProjectionDecision(
                source="event",
                source_id=str(_get(event, "id", _get(event, "event_id", "")) or ""),
                seq=_get(event, "session_seq", None),
                source_kind=event_type,
                action=policy.action,
                reason=policy.reason,
            )
        )

    return ProjectionResult(
        messages=outbound,
        decisions=decisions,
        covered_through_seq=covered_through,
        compaction_id=active.row_id if active is not None else None,
        artifact_refs=artifact_refs,
        native=native,
        echo_reasoning=echo_reasoning,
        latest_seq=latest_seq,
    )


def _copy_content(content: Any, native: bool) -> Any:
    """native 保留 content-parts（图片等）；text 只保留字符串读法。"""
    if native:
        if isinstance(content, list):
            return [dict(p) if isinstance(p, Mapping) else p for p in content]
        return content if content is not None else ""
    return _text_of(content)


# 直观别名（后续接线可直接用更短的名字）
project_messages = project_canonical_context


# ── 上下文容量：模型窗口解析 ─────────────────────────────────────────


#: 未知模型/未知 provider 时的保守默认（不是 128k）。
UNKNOWN_MODEL_CONTEXT_WINDOW = 32_000

SOURCE_CONFIGURED = "configured"
SOURCE_MODEL_TABLE = "model_table"
SOURCE_PROVIDER_DEFAULT = "provider_default"
SOURCE_UNKNOWN_MODEL_DEFAULT = "unknown_model_default"

#: 内置模型窗口表（按 model id 子串匹配，大小写不敏感；更具体的写在前面）。
#: 数值取模型族公开的上下文窗口；厂商/版本变化时可由 ``configured_window`` 覆盖。
MODEL_CONTEXT_WINDOWS: tuple[tuple[str, int], ...] = (
    ("gpt-4.1", 1_047_576),
    ("gpt-4o", 128_000),
    ("gpt-3.5-turbo", 16_385),
    ("claude", 200_000),
    ("gemini", 1_048_576),
    ("deepseek", 128_000),
    ("glm", 128_000),
    ("qwen", 131_072),
)

#: provider/vendor 级别的默认窗口（模型不在模型表但知道供应商时使用）。
PROVIDER_CONTEXT_WINDOWS: dict[str, int] = {
    "anthropic": 200_000,
    "openai": 128_000,
    "google": 1_048_576,
    "gemini": 1_048_576,
    "deepseek": 128_000,
    "glm": 128_000,
    "zhipu": 128_000,
    "qwen": 131_072,
    "dashscope": 131_072,
}


@dataclass(frozen=True)
class ContextWindowResolution:
    window: int
    source: str
    matched: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "window": self.window,
            "window_source": self.source,
            "window_matched": self.matched,
        }


def _positive_int(value: Any) -> int | None:
    try:
        num = int(value)
    except (TypeError, ValueError):
        return None
    return num if num > 0 else None


def resolve_context_window(
    *,
    provider: str = "",
    vendor: str = "",
    model: str = "",
    configured_window: int | None = None,
    model_windows: Mapping[str, int] | None = None,
    provider_windows: Mapping[str, int] | None = None,
) -> ContextWindowResolution:
    """解析当前模型的 context window 与来源（显式配置 > 模型表 > 供应商表 > 保守默认）。"""
    explicit = _positive_int(configured_window)
    if explicit is not None:
        return ContextWindowResolution(explicit, SOURCE_CONFIGURED, "configured_window")

    norm_model = str(model or "").strip().lower()
    table: dict[str, int] = dict(MODEL_CONTEXT_WINDOWS)
    for key, value in (model_windows or {}).items():
        num = _positive_int(value)
        if num is not None:
            table[str(key).strip().lower()] = num
    if norm_model:
        for key in sorted(table, key=len, reverse=True):
            if key and key in norm_model:
                return ContextWindowResolution(table[key], SOURCE_MODEL_TABLE, key)

    provider_table: dict[str, int] = dict(PROVIDER_CONTEXT_WINDOWS)
    for key, value in (provider_windows or {}).items():
        num = _positive_int(value)
        if num is not None:
            provider_table[str(key).strip().lower()] = num
    for candidate in (vendor, provider):
        key = str(candidate or "").strip().lower()
        if key and key in provider_table:
            return ContextWindowResolution(
                provider_table[key], SOURCE_PROVIDER_DEFAULT, key
            )

    return ContextWindowResolution(
        UNKNOWN_MODEL_CONTEXT_WINDOW, SOURCE_UNKNOWN_MODEL_DEFAULT, ""
    )


# ── 上下文容量：token 估算 + 容量视图 ────────────────────────────────


def estimate_context_tokens(
    *,
    messages: Sequence[Mapping[str, Any]] = (),
    system: str = "",
    tools: Sequence[Any] | None = None,
    dynamic_context: str = "",
) -> dict[str, int]:
    """用与 ``assistant.compact.estimate_tokens`` 同一编码估算整段请求上下文。

    返回分项：messages / system / tools / dynamic / total。system 包成 system
    消息、tools 包成工具数组请求片段、dynamic 包成 user 消息，全部走同一个
    ``json.dumps`` 字符数 // 4 口径（不引入新 tokenizer）。
    """
    message_list = list(messages) if messages is not None else []
    tool_list = list(tools) if tools is not None else []

    messages_tokens = compact_mod.estimate_tokens(message_list)
    system_tokens = (
        compact_mod.estimate_tokens([{"role": "system", "content": system}])
        if system
        else 0
    )
    tools_tokens = (
        compact_mod.estimate_tokens([{"tools": tool_list}]) if tool_list else 0
    )
    dynamic_tokens = (
        compact_mod.estimate_tokens([{"role": "user", "content": dynamic_context}])
        if dynamic_context
        else 0
    )
    total = messages_tokens + system_tokens + tools_tokens + dynamic_tokens
    return {
        "system": system_tokens,
        "tools": tools_tokens,
        "messages": messages_tokens,
        "dynamic": dynamic_tokens,
        "total": total,
    }


def context_capacity(
    *,
    messages: Sequence[Mapping[str, Any]] = (),
    system: str = "",
    tools: Sequence[Any] | None = None,
    dynamic_context: str = "",
    model: str = "",
    provider: str = "",
    vendor: str = "",
    configured_window: int | None = None,
    threshold_pct: float = compact_mod.DEFAULT_THRESHOLD_PCT,
    cap_tokens: int = compact_mod.DEFAULT_CAP_TOKENS,
    max_output: int | None = None,
    model_windows: Mapping[str, int] | None = None,
    provider_windows: Mapping[str, int] | None = None,
) -> dict[str, Any]:
    """返回当前上下文的容量视图（快照 ``context_capacity`` 槽位的真实值）。

    估算计入 system / tools / 历史消息 / 动态后缀；``estimated_tokens`` 是四项和。
    ``pct`` 为 0..100 的百分比，``ratio`` 为 0..1；``should_compact`` 与
    ``threshold_tokens`` 复用 ``compact.trigger_tokens/should_compact`` 的既有阈值。
    """
    resolution = resolve_context_window(
        provider=provider,
        vendor=vendor,
        model=model,
        configured_window=configured_window,
        model_windows=model_windows,
        provider_windows=provider_windows,
    )
    breakdown = estimate_context_tokens(
        messages=messages,
        system=system,
        tools=tools,
        dynamic_context=dynamic_context,
    )
    estimated = breakdown["total"]
    window = resolution.window
    threshold = compact_mod.trigger_tokens(
        window, threshold_pct=threshold_pct, cap_tokens=cap_tokens
    )
    ratio = (estimated / window) if window > 0 else 0.0
    return {
        "estimated_tokens": estimated,
        "window": window,
        "pct": round(ratio * 100.0, 1),
        "ratio": ratio,
        "should_compact": bool(
            compact_mod.should_compact(
                estimated,
                window,
                threshold_pct=threshold_pct,
                cap_tokens=cap_tokens,
            )
        ),
        "threshold_tokens": threshold,
        "threshold_pct": threshold_pct,
        "remaining_tokens": max(0, window - estimated),
        "window_source": resolution.source,
        "window_matched": resolution.matched,
        "model": model,
        "provider": provider,
        "vendor": vendor,
        "estimator": "chars/4",
        "breakdown": breakdown,
        "max_output": max_output,
        "cap_tokens": cap_tokens,
    }


# ── 工具清单（实际下发给模型的 manifest；请求头 hash 与预算同源） ──────


def tool_manifest_for_thread(thread: str = "") -> list[dict[str, Any]]:
    """返回 loop-native 实际会下发的工具 schema（按页签域过滤，与 loop 同源）。

    ``thread`` 为空＝全量（旧调用/测试/兜底路径）；非空时取 ``tools_for_thread``。
    输出由 ``ToolContract`` 单源生成，供 tool_manifest_hash 与容量估算共享。
    """
    from assistant.tool_contracts import manifest_for_thread

    return manifest_for_thread(thread, dialect="openai")


def mcp_tool_manifest_for_thread(thread: str = "") -> list[dict[str, Any]]:
    """MCP ``tools/list`` 兼容清单；与 native 清单由同一批 ToolContract 生成。"""
    from assistant.tool_contracts import manifest_for_thread

    return manifest_for_thread(thread, dialect="mcp")


def hash_tool_manifest(tools: Sequence[Any]) -> str:
    """工具 manifest 的稳定 sha256（canonical JSON；键排序、紧凑分隔）。"""
    raw = json.dumps(
        list(tools),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def tool_manifest_hash(thread: str = "") -> str | None:
    """当前页签工具清单的稳定 hash；构建失败返回 None（不伪造 hash）。"""
    try:
        return hash_tool_manifest(tool_manifest_for_thread(thread))
    except Exception:  # noqa: BLE001 - 工具注册表异常不使请求头伪造
        return None


# ── snapshot 注入：从 durable 会话计算真实容量 ────────────────────────


async def _load_all_messages_for_session(
    db: AsyncSession, session_id: str
) -> list[Any]:
    """按 seq 升序取全会话消息（直接读新的 agent_messages，不碰旧 session_store）。"""
    from models.agent_runtime import AgentMessage

    rows = (
        await db.scalars(
            select(AgentMessage)
            .where(AgentMessage.session_id == session_id)
            .order_by(AgentMessage.seq.asc())
        )
    ).all()
    return list(rows)


async def _load_latest_compaction(db: AsyncSession, session_id: str) -> list[Any]:
    from models.agent_runtime import AgentCompaction

    rows = (
        await db.scalars(
            select(AgentCompaction)
            .where(AgentCompaction.session_id == session_id)
            .order_by(
                AgentCompaction.covered_through_seq.desc(),
                AgentCompaction.created_at.desc(),
                AgentCompaction.id.desc(),
            )
            .limit(1)
        )
    ).all()
    return list(rows)


async def _resolve_session_window_and_prompt(
    db: AsyncSession,
    *,
    user_id: str,
    novel_id: str,
    thread_key: str,
) -> tuple[
    str, str, str, bool, bool, str, list[dict[str, Any]], ContextWindowResolution
]:
    """按 executor 同源解析模型窗口、native 形状、system prompt 与 tools schema。

    容量是只读估算：若某块 prompt 组件（人格/书 brief/工具注册表）暂时不可用，
    这里抛错由外层 provider 统一降级为 None，不猜一个数字。工具/系统前缀只在
    native harness 下发送（与 AgentLoop 一致）。
    """
    from ai_providers import capabilities_for
    from assistant.context import build_book_brief_parts
    from assistant.identity import identity_system_section, load_identity_for_user
    from assistant.prompts import build_system_prompt
    from assistant.scopes import discipline_of_thread
    from models.agent_runtime import AgentThread
    from models.api_config import ApiConfig
    from models.project import Novel

    novel = await db.get(Novel, novel_id)
    thread = await db.scalar(
        select(AgentThread).where(
            AgentThread.user_id == user_id,
            AgentThread.novel_id == novel_id,
            AgentThread.thread_key == thread_key,
        )
    )
    model = str(getattr(thread, "model_override", "") or "") or str(
        getattr(novel, "ai_model", "") or ""
    )
    cfg = None
    cfg_id = str(getattr(novel, "ai_config_id", "") or "")
    if cfg_id:
        cfg = await db.get(ApiConfig, cfg_id)
    vendor = str(getattr(cfg, "vendor", "") or "")
    api_format = str(getattr(cfg, "api_format", "") or "")
    caps = capabilities_for(vendor=vendor, provider=api_format or "openai", model=model)
    native = bool(getattr(caps, "native_tools", False))
    echo_reasoning = bool(getattr(caps, "reasoning_echo", False))

    identity = await load_identity_for_user(db, user_id)
    if novel is not None:
        stable_brief, _dynamic = await build_book_brief_parts(novel, db)
    else:
        stable_brief = ""
    system = build_system_prompt(
        identity_system_section(identity),
        stable_brief,
        thread=thread_key,
        domain_discipline=discipline_of_thread(thread_key),
        memory_section="",
        native=native,
    )
    if bool(getattr(caps, "latest_reminder", False)):
        system += (
            "\n\n── 当前时间 ──\n"
            "当前日期/星期由 latest_reminder 消息提供（格式：YYYY-MM-DD,星期X,...）；"
            "问到或用到「今天」时以它为准，不要凭训练记忆猜。"
        )
    tools: list[dict[str, Any]] = []
    if native:
        tools = tool_manifest_for_thread(thread_key)

    resolution = resolve_context_window(
        provider=api_format,
        vendor=vendor,
        model=model,
    )
    return (
        model,
        vendor,
        api_format,
        native,
        echo_reasoning,
        system,
        tools,
        resolution,
    )


async def context_capacity_provider(
    *,
    db: AsyncSession,
    user_id: str,
    novel_id: str,
    thread_key: str,
    session_id: str | None = None,
) -> dict[str, Any] | None:
    """``agent_snapshot_service.get_thread_snapshot(context_provider=...)`` 注入点。

    成功：返回 ``context_capacity(...)`` 的真实容量字典（含 model 窗口/百分比/
    should_compact）。任何读取或估算错误、缺失当前会话、会话已清空 → 返回 ``None``，
    绝不向 snapshot 抛异常。未注入时 snapshot 的 context_capacity 仍为 None。

    计入：同源 system prompt、native tools schema、durable 历史（经投影器，含最新
    compaction 摘要）。不计：提交时的瞬时动态注入（页面焦点/画像/进度/未保存标记），
    它们不落库、无 snapshot 时不可重建；需要时由调用方走
    ``context_capacity(..., dynamic_context=...)`` 显式计入（后续 1.3 接线）。
    """
    try:
        from models.agent_runtime import AgentSession, AgentThread

        sid = session_id
        if not sid:
            thread = await db.scalar(
                select(AgentThread).where(
                    AgentThread.user_id == user_id,
                    AgentThread.novel_id == novel_id,
                    AgentThread.thread_key == thread_key,
                )
            )
            sid = str(getattr(thread, "current_session_id", "") or "") or None
        if not sid:
            return None
        session = await db.get(AgentSession, sid)
        if (
            session is None
            or session.user_id != user_id
            or session.novel_id != novel_id
            or session.cleared_at is not None
        ):
            return None

        messages = await _load_all_messages_for_session(db, sid)
        compactions = await _load_latest_compaction(db, sid)
        (
            model,
            vendor,
            api_format,
            native,
            echo_reasoning,
            system,
            tools,
            _resolution,
        ) = await _resolve_session_window_and_prompt(
            db, user_id=user_id, novel_id=novel_id, thread_key=thread_key
        )
        projection = project_canonical_context(
            messages,
            compactions=compactions,
            native=native,
            echo_reasoning=echo_reasoning,
        )
        return context_capacity(
            messages=projection.messages,
            system=system,
            tools=tools,
            model=model,
            provider=api_format,
            vendor=vendor,
        )
    except Exception as exc:  # noqa: BLE001 - 容量失败不得使 snapshot 失败
        logger.warning("context_capacity_provider failed: %s", exc)
        return None


__all__ = [
    "ACTION_DROP",
    "ACTION_ENTER",
    "ACTION_SUMMARIZE",
    "ARTIFACT_PROJECTION_POLICY",
    "ARTIFACT_TITLE_MAX_CHARS",
    "COMPACTION_PROJECTION_POLICY",
    "EVENT_PROJECTION_POLICY",
    "MESSAGE_PROJECTION_POLICY",
    "MODEL_CONTEXT_WINDOWS",
    "PROVIDER_CONTEXT_WINDOWS",
    "SOURCE_CONFIGURED",
    "SOURCE_MODEL_TABLE",
    "SOURCE_PROVIDER_DEFAULT",
    "SOURCE_UNKNOWN_MODEL_DEFAULT",
    "UNKNOWN_EVENT_POLICY",
    "UNKNOWN_MODEL_CONTEXT_WINDOW",
    "ContextWindowResolution",
    "ProjectionDecision",
    "ProjectionPolicy",
    "ProjectionResult",
    "context_capacity",
    "context_capacity_provider",
    "estimate_context_tokens",
    "hash_tool_manifest",
    "project_canonical_context",
    "project_messages",
    "resolve_context_window",
    "tool_manifest_for_thread",
    "tool_manifest_hash",
]
