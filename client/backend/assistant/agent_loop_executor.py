"""c-agent-runtime-sqlite 2.2/2.2a：AgentLoop 驱动的真实模型 executor。

把新 runtime 的 ``AgentRun`` 接到既有 ``assistant.loop.AgentLoop``：

- 转写只从 ``agent_messages``（新 SQLite 事实源）按 seq 重建，**不读旧 session_store
  JSONL**；当前用户消息按 ``agent_inbox.request_id`` 定位，之后（更晚入队的）消息
  不进入本轮上下文。
- system/fallback、ToolContext、LoopConfig、模型 client 由 thread/session/novel
  + 提交快照（仅内存的 dispatch_snapshot）构造；保留 native/text 双 harness。
- AgentLoop 事件经 ``RunContext`` 短事务（lease + maintenance fence/generation 每次
  复核）写 ``agent_events`` / ``agent_messages`` / ``agent_attempts``。不绑定客户端
  连接：没有连接生命周期回调，因此客户端断线不会产生终态或 settlement。
- 2.2 检查点：AgentLoop 的可选 ``LoopHooks`` 在 next_step / pre_model / pre_tool
  回调 executor；``pre_model`` 创建 attempt 之前、``pre_tool`` 写工具意图/执行之前
  做 ``RunContext.check_commit`` 与 attempt 写入，任一失败都 fail-closed（模型/工具
  不执行）。未启用 hooks 时 loop 旧行为不变（router 路径零改动）。
- 1.2 请求头：每次主模型请求（pre_model hook，含 text 重试/回退）写一条
  ``agent_requests``（provider/model/context_window/max_output/thinking_json/
  tool_manifest_hash/system_prompt_hash/prompt_pack_version/persona_hash）；用量在
  attempt settle 时写 ``usage_json``，与 attempt/run.usage 同源不重复计。
  ``system_prompt_hash`` 只哈希稳定 system 前缀（动态 brief/page/画像在 user 尾）；
  自动压缩摘要请求仍待 2.2 统一计量接入。
- 1.3 动态来源：每类拼进当前 user 消息尾的注入（page/progress/memory/profile/
  unsaved/history_gap/tab，以及独立 latest_reminder 时间锚）构造为
  ``context_sources`` 草稿，与请求在同一 RunContext 事务内写入
  ``agent_context_sources``（revision/text_hash/content_ref 加密渲染快照）；
  system 前缀不因动态源变化。
- 2.2a attempt：模型文本/thinking/工具步按事件落库；文本前缀按字符/时间有界
  flush 到当前 attempt，工具步前、下一步前、正常结束以及取消/上游失败/异常
  （try/finally）都先 flush 并对 attempt 做 settlement。attempt status 取值：
  ``streaming``（运行中）/``done`` /``cancelled`` /``failed``；进程硬中断由
  ``agent_startup_service`` 统一收口为 ``interrupted``。
- 统一策略 gate：``gate_fn`` 每个工具调用都走 ``evaluate_tool_policy``（读工具
  同样按 feature 判定；空 thread/未知工具/域外 fail-closed）；run 启动时的
  tier/features/书级 grants 只读 claim 的 ``policy_snapshot``。写工具在
  confirm_each/非 MAX/human_only 时创建 pending runtime approval（绑定 run/
  message/tool/args/preview/target versions/tool policy/expires/human_only，
  消息归属为 gate 时落的 assistant tool_call 行），把 run 置 waiting_approval
  并**保留 lease**（heartbeat 继续续租），gate async-generator 在内存中等待
  approve/deny/expire/cancel/supersede：批准后重新复核绑定并只执行这一步一次，
  拒绝/过期/取消不执行并回喂非诊断性“这一步没有执行”。不接跨进程
  ``resume_waiting``：该路径若发现本 run 已有上次落库的步骤会被拒绝
  （``approval_resume_unsupported``），避免把整轮重放成重复工具调用。
- 2.5 写 effect：``write_volume_fields``、``kb_create_entry``、``kb_update_entry``、
  ``write_chapter_fields``、``write_settings_field``、``confirm_chapter``、
  ``unconfirm_chapter``、``unarchive_chapter``
  放行后经 ToolContext 注入的 ``RunContext.write_transaction`` 在同一个
  lease/fence 校验过的事务里写业务值 + ``agent_write_effects`` + preallocated-id
  的 ``tool_result`` 回执消息 + ``write.effect`` 事件；工具通过 step_end 回传
  receipt_message_id，executor 不再重复追加回执。无 runtime 注入的离线
  ToolContext 路径仅完成业务写（旧 write_log 链已随 v1 router 退役）。
- 2.7 单 run 资源预算（``agent_budget_service``）：主循环/自动 compact 经
  ``on_usage``、工具内部等经 ``ai_client`` ContextVar sink 计入同一 tracker；
  用量以 ``run.usage`` 增量事件（按 run_id）持久化并可跨恢复累计。在
  next_step/pre_model/pre_tool checkpoint 之后、真正调用前检查 token（+可选成本）
  预算，到量即抛 ``BudgetExhaustedError`` → 不再调用模型/工具、保留已交付前缀、
  返回 ``budget_exhausted`` 非成功终态（取消/failed/checkpoint 失败优先）。
- 2.6 计划快照只读：``update_plan`` 的 ``plan`` 事件同时 upsert
  ``agent_artifacts(kind='plan_snapshot', status='read_only')``，运行中可经
  snapshot 读到；终态把残留 active 项收口为 pending。快照不驱动任何执行，
  新 run 不继承旧 run 的 plan/完成状态（没有从旧 plan 续跑/恢复的路径）。

终态由 worker ``_finalize`` 统一写（run.terminal + 队列迁移）；executor 只返回
``RunExecutionResult``。暂态帧走进程内 bus（不落库、不占 session_seq）；durable
事件（payload 均含 run_id，按会话 seq 持久化）：

- ``run.step``（step 开始检查点事件）
- ``assistant.thinking`` / ``assistant.text_delta`` / ``tool.call`` /
  ``tool.step_started`` / ``tool.step_finished`` 的**暂态实时帧**：进程内
  transient bus（``kind=transient``，带 run/attempt/seq/offset），不写
  ``agent_events``，不进 ``events(after)``/snapshot 历史。
- 成功工具步若工具元数据带 ``effect_domain`` 且不在 runtime write-effect
  集合，追加 ``assistant.effect`` 暂态帧（payload action/domain/target/
  description；navigate/focus_field 即时 UI 动作与无 adapter 的 refresh 域反馈）。
  runtime write-effect 工具不重复发（由 durable ``write.effect`` 负责）。
- ``assistant.text`` / ``assistant.attempt_started`` /
  ``assistant.attempt_settled`` / ``tool.call``（执行意图） /
  ``tool.step_started`` / ``tool.step_finished``（工具步边界）的 durable 事件
- ``assistant.gate`` / ``assistant.plan`` / ``tool.artifact``
- ``assistant.error`` / ``assistant.message``
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import logging
import time
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from assistant import agent_approval_hub as approval_hub
from assistant import agent_approval_service as approval_service
from assistant import agent_artifact_service as artifact_service
from assistant import agent_compaction_service as compaction_service
from assistant import agent_context_source_service as context_source_service
from assistant import agent_repository as repo
from assistant import identity as identity_mod
from assistant import write_gate
from assistant.agent_budget_service import (
    BudgetExhaustedError,
    BudgetStatus,
    RunBudgetTracker,
    bind_run_usage_sink,
    load_persisted_usage,
    reset_run_usage_sink,
)
from assistant.agent_context_service import (
    context_capacity,
    project_canonical_context,
    resolve_context_window,
    tool_manifest_hash,
)
from assistant.agent_fence_service import WorkerCommitRejectedError
from assistant import agent_question_service as question_service
from assistant import agent_approval_hub
from assistant.agent_plan_snapshot import finalize_plan_for_terminal
from assistant.agent_policy import (
    DEFAULT_POLICY_ENGINE,
    PolicyDecision,
    PolicyOutcome,
    evaluate_tool_policy,
)
from assistant.agent_policy_snapshot import policy_context_for_run
from assistant.agent_worker import (
    EVENT_RUN_USAGE,
    LeaseLostError,
    RunContext,
    RunExecutionResult,
)
from assistant.context import (
    build_book_brief_parts,
    build_outbound_window,
    build_page_note,
    latest_reminder_text,
)
from assistant.loop import AgentLoop, LoopConfig, LoopHooks, resolve_harness
from assistant.prompts import build_system_prompt
from assistant.scopes import (
    discipline_of_thread,
    domain_of_thread,
    out_of_scope_guidance,
)
from assistant.tool_contracts import format_arg_error, prepare_tool_args
from assistant.tools import (  # noqa: F401 - 兼容旧测试 monkeypatch
    PreviewRejected,
    ToolContext,
    ToolResult,
    get_tool,
)
from models.agent_runtime import AgentInbox, AgentMessage, AgentSession
from models.api_config import ApiConfig
from models.project import Novel

logger = logging.getLogger(__name__)

# ── event types（新 runtime 的 assistant 域事件）────────────────────────

EVENT_RUN_STEP = "run.step"
EVENT_ASSISTANT_THINKING = "assistant.thinking"
EVENT_ASSISTANT_TEXT_DELTA = "assistant.text_delta"
EVENT_ASSISTANT_TEXT = "assistant.text"
EVENT_ASSISTANT_ATTEMPT_STARTED = "assistant.attempt_started"
EVENT_ASSISTANT_ATTEMPT_SETTLED = "assistant.attempt_settled"
EVENT_ASSISTANT_MESSAGE = "assistant.message"
EVENT_ASSISTANT_GATE = "assistant.gate"
EVENT_ASSISTANT_PLAN = "assistant.plan"
EVENT_ASSISTANT_ERROR = "assistant.error"
EVENT_TOOL_CALL = "tool.call"
EVENT_TOOL_STEP_STARTED = "tool.step_started"
EVENT_TOOL_STEP_FINISHED = "tool.step_finished"
EVENT_TOOL_ARTIFACT = "tool.artifact"
EVENT_ASSISTANT_EFFECT = "assistant.effect"


class _SetupError(Exception):
    """准备阶段失败（无模型调用）：reason 会作为 run.status_reason。"""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


class _CheckpointFailed(Exception):
    """executor.checkpoint 抛出的非 lease/fence 错误 → fail-closed。"""

    def __init__(self, phase: str, cause: BaseException) -> None:
        super().__init__(
            f"checkpoint failed at {phase}: {type(cause).__name__}: {cause}"
        )
        self.phase = phase
        self.cause = cause


@dataclass
class _Prepared:
    user_input: str
    transcript: list[dict[str, Any]]
    system: str
    fallback_system: str
    tool_ctx: ToolContext
    config: LoopConfig
    client: Any
    harness: str
    prime: dict[str, Any] | None
    # 1.2 请求头（每个模型请求写一条 agent_requests，仅身份/hash，不落 system 明文）
    request_provider: str = ""
    request_model: str = ""
    request_context_window: int | None = None
    tool_manifest_hash: str | None = None
    system_prompt_hash: str = ""
    fallback_system_prompt_hash: str = ""
    prompt_pack_version: str | None = None
    persona_hash: str | None = None
    context_sources: list[Any] = field(default_factory=list)
    # 3.2 自动压缩/重投影：保留本 run 可见的 canonical message id（历史顺序 +
    # 当前 user），避免重投影时带入更晚入队的 user；当前 user 的 seq 用于自动
    # 压缩 protect_from_seq（不覆盖活跃轮次）。
    request_vendor: str = ""
    request_tools: list[dict[str, Any]] = field(default_factory=list)
    echo_reasoning: bool = False
    history_ids: tuple[str, ...] = ()
    current_message_id: str = ""
    current_user_content: str = ""
    current_user_seq: int | None = None


def _parse_payload(raw: Any) -> dict[str, Any]:
    if isinstance(raw, Mapping):
        return dict(raw)
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


async def _load_all_messages(
    db: AsyncSession, session_id: str, user_id: str
) -> list[Any]:
    """按 seq 升序取全会话消息（分页避开 repository 单页上限）。"""
    rows: list[Any] = []
    after = 0
    for _ in range(200):  # 200*500 条上限；正常会话远小于此
        page = await repo.list_messages(
            db, session_id, after_seq=after, limit=500, user_id=user_id
        )
        rows.extend(page.messages)
        if not page.has_more:
            break
        if page.next_after_seq <= after:
            break
        after = page.next_after_seq
    return rows


def _select_current_user_message(
    rows: Sequence[Any], *, request_id: str, run_id: str
) -> tuple[int, Any | None]:
    """定位本 run 的输入消息：先 request_id，再 run_id，最后退回最后一条 user。"""
    for index, row in enumerate(rows):
        if getattr(row, "role", "") != "user":
            continue
        if (
            request_id
            and _parse_payload(getattr(row, "payload_json", "")).get("request_id")
            == request_id
        ):
            return index, row
        if run_id and getattr(row, "run_id", None) == run_id:
            return index, row
    for index in range(len(rows) - 1, -1, -1):
        row = rows[index]
        if getattr(row, "role", "") == "user" and getattr(row, "content", ""):
            return index, row
    return len(rows), None


def _history_for_turn(
    rows: Sequence[Any],
    inbox_rows: Sequence[Any],
    current: Any,
) -> list[Any]:
    """按“上一轮 user → 该 run 的 assistant/tool 输出”重排历史。

    队列允许 user 消息先于前一条 run 的输出了库（提交时即 append_message），
    单纯按 seq 截断会把更早一轮的回复丢掉。这里用 inbox ``request_id → run_id``
    把各轮输出归回各自的 user 行，只包含当前轮之前提交的 user（不泄露更晚排队
    的新消息），再交给 transcript builder 按语义顺序展开。
    """
    by_request: dict[str, str] = {}
    for item in inbox_rows:
        run_id = getattr(item, "run_id", None)
        request_id = getattr(item, "request_id", None)
        if run_id and request_id:
            by_request[str(request_id)] = str(run_id)
    current_seq = int(getattr(current, "seq", 0) or 0)
    prior_users = [
        row
        for row in rows
        if getattr(row, "role", "") == "user"
        and int(getattr(row, "seq", 0) or 0) < current_seq
    ]
    used: set[int] = set()
    out: list[Any] = []
    for user_row in prior_users:
        out.append(user_row)
        used.add(id(user_row))
        payload = _parse_payload(getattr(user_row, "payload_json", ""))
        turn_run_id = getattr(user_row, "run_id", None) or by_request.get(
            str(payload.get("request_id") or "")
        )
        if not turn_run_id:
            continue
        for row in rows:
            if id(row) in used:
                continue
            if getattr(row, "role", "") == "user":
                continue
            if getattr(row, "run_id", None) == turn_run_id:
                out.append(row)
                used.add(id(row))
    # 无 run 归属的历史 assistant/tool 行（旧导入等）仍按 seq 附在最后。
    for row in rows:
        if id(row) in used or getattr(row, "role", "") == "user":
            continue
        if int(getattr(row, "seq", 0) or 0) < current_seq:
            out.append(row)
            used.add(id(row))
    return out


def build_transcript_from_messages(
    messages: Sequence[Any], *, native: bool, echo_reasoning: bool = False
) -> list[dict[str, Any]]:
    """agent_messages → AgentLoop transcript（native / text 两种形态）。

    - user / assistant text 原样进入；
    - assistant(tool_call) + role=tool 结果只在有配对结果时进入 native 转写
      （历史里崩溃留下的孤儿 tool_calls 被丢弃，避免把不合法的 native 消息
      回发给模型）；text harness 则按旧协议转成 assistant + ``[tool result]``
      形态的 user 观察行；
    - 其余 event 类消息与 reasoning（除非客户端要求回传）不进转写。
    """
    result_call_ids = {
        str(getattr(m, "tool_call_id", "") or "")
        for m in messages
        if getattr(m, "role", "") == "tool" and getattr(m, "tool_call_id", None)
    }
    out: list[dict[str, Any]] = []
    emitted_call_ids: set[str] = set()
    for row in messages:
        role = str(getattr(row, "role", "") or "")
        content = str(getattr(row, "content", "") or "")
        kind = str(getattr(row, "kind", "") or "")
        payload = _parse_payload(getattr(row, "payload_json", ""))
        if role == "user":
            if content:
                out.append({"role": "user", "content": content})
            continue
        if role == "assistant":
            if kind == "tool_call":
                calls_raw = payload.get("tool_calls")
                calls = calls_raw if isinstance(calls_raw, list) else []
                if native:
                    valid = [
                        c
                        for c in calls
                        if isinstance(c, dict)
                        and str(c.get("id") or "") in result_call_ids
                    ]
                    if valid:
                        entry: dict[str, Any] = {
                            "role": "assistant",
                            "content": content,
                            "tool_calls": valid,
                        }
                        if echo_reasoning and payload.get("reasoning_content"):
                            entry["reasoning_content"] = str(
                                payload["reasoning_content"]
                            )
                        out.append(entry)
                        emitted_call_ids.update(str(c.get("id") or "") for c in valid)
                    elif content:
                        out.append({"role": "assistant", "content": content})
                else:
                    out.append(
                        {
                            "role": "assistant",
                            "content": content or "（这一步没有产出可读正文。）",
                        }
                    )
                continue
            if not content:
                continue
            entry = {"role": "assistant", "content": content}
            if native and echo_reasoning and payload.get("reasoning_content"):
                entry["reasoning_content"] = str(payload["reasoning_content"])
            out.append(entry)
            continue
        if role == "tool":
            if native:
                call_id = str(getattr(row, "tool_call_id", "") or "")
                if call_id and call_id in emitted_call_ids:
                    out.append(
                        {
                            "role": "tool",
                            "tool_call_id": call_id,
                            "content": content,
                        }
                    )
            else:
                out.append({"role": "user", "content": f"[tool result] {content}"})
    return out


def _history_gap_note(rows: Sequence[Any], *, threshold_hours: float = 6.0) -> str:
    """沿用旧 router 的「隔了较久回来」聚焦提示（不读旧 session_store）。"""
    last: datetime | None = None
    for row in rows:
        created_at = getattr(row, "created_at", None)
        if isinstance(created_at, datetime):
            last = created_at
    if last is None:
        return ""
    try:
        gap_hours = (datetime.now() - last).total_seconds() / 3600
    except (TypeError, ValueError):
        return ""
    if gap_hours < threshold_hours:
        return ""
    if gap_hours < 24:
        gap_text = f"{int(gap_hours)} 个小时"
    elif gap_hours < 24 * 30:
        gap_text = f"{int(gap_hours // 24)} 天"
    else:
        gap_text = f"{int(gap_hours // (24 * 30))} 个月"
    return (
        f"（距上次对话已隔 {gap_text}。聚焦作家本次这条消息；"
        "此前未完的事只在作家提起时才跟进，不主动翻旧账。）"
    )


def _thinking_from_snapshot(
    snapshot: Mapping[str, Any], thread: Any
) -> dict[str, Any] | None:
    for key in ("thinking", "thinking_override"):
        value = snapshot.get(key)
        if isinstance(value, Mapping):
            return dict(value)
        # 前端提交快照的深度思考是开关 boolean（main 同款；LoopConfig.thinking
        # 需要 {"type":"enabled"|"disabled"} 覆盖对象）。只认 Mapping 会静默丢掉
        # 作家打开的思考，模型直接只出正文、连 assistant.thinking 事件都没有。
        if isinstance(value, bool):
            return {"type": "enabled" if value else "disabled"}
    raw = getattr(thread, "thinking_override", None) if thread is not None else None
    if isinstance(raw, str) and raw:
        try:
            parsed = json.loads(raw)
        except (TypeError, ValueError):
            return None
        return dict(parsed) if isinstance(parsed, dict) else None
    if isinstance(raw, Mapping):
        return dict(raw)
    return None


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _canonical_json_hash(value: Any) -> str:
    raw = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return _sha256_text(raw)


def _request_thinking_header(client: Any, thinking: Any) -> dict[str, Any]:
    """请求头里的 thinking：显式覆盖优先；否则取 client 的生效默认（有则记）。

    显式 ``thinking`` 就是传给模型的参数；未显式传时 AIClient 会按 ApiConfig 的
    thinking 配置派生（``_thinking_params``）——真实可得就记录，假客户端/缺方法
    时诚实返回 ``{}``（不猜）。
    """
    if isinstance(thinking, Mapping) and thinking:
        return dict(thinking)
    fn = getattr(client, "_thinking_params", None)
    if callable(fn):
        try:
            params = fn()
        except Exception:  # noqa: BLE001 - 取默认思考参数失败不阻断请求
            params = None
        if isinstance(params, Mapping) and params:
            return dict(params)
    return {}


def _current_prompt_pack_version() -> str | None:
    """已装提示词包的版本号；未安装（走内置/开发模板兜底）时诚实返回 None。"""
    try:
        from prompt_pack import read_receipt

        receipt = read_receipt()
        if isinstance(receipt, Mapping):
            version = receipt.get("version")
            if version is not None:
                text = str(version).strip()
                if text:
                    return text
    except Exception:  # noqa: BLE001 - 缺包不致命，版本留空
        return None
    return None


_POLICY_UPGRADE_REFUSAL = {
    "assistant-execute": "动手的活要 PRO 档起我才能接。升级后我就能替你改设定、建章纲、收知识库。",
    "assistant-diverge": "发散造人是 MAX 档的能力。升级后告诉我大概剧情，我就能自己添人添事给你出草案。",
    "human-taste": "人味检测和逐行改法是 MAX 档的能力。升级后我就能替你查人味、给改法。",
    "kb-official": "官方写作知识库是 PRO 档的能力。升级后我就能用 331 本书的写法帮你。",
    "ai-generate": "写正文是 PRO 档的能力。升级后我就能在对话里出正文方案、整章生成。",
}


def _policy_refusal(decision: PolicyDecision, tool_name: str, thread: str) -> str:
    """策略拒绝给模型的话术：不暴露内部策略/实体细节，只说明这一步没执行。"""
    if decision.outcome is PolicyOutcome.UPGRADE_REQUIRED:
        text = _POLICY_UPGRADE_REFUSAL.get(str(decision.feature or ""))
        if text:
            return text
        if decision.tier_required == "max":
            return "这个要 MAX 档才能让我接。"
        return "这个要 PRO 档才能让我接。"
    if decision.outcome is PolicyOutcome.OUT_OF_SCOPE:
        return (
            out_of_scope_guidance(tool_name, thread)
            or "这个工具不在当前页签的能力范围内，这一步没有执行。"
        )
    if decision.outcome is PolicyOutcome.APPROVAL_REQUIRED:
        return "这一步需要授权，批准后才会执行。"
    if decision.reason == "unknown_tool":
        return f"工具 {tool_name} 不在工具箱里，这一步没有执行。"
    if decision.reason == "invalid_thread":
        return "当前页签状态无效，这一步没有执行。"
    if decision.reason == "invalid_context":
        return "当前会话上下文无效，这一步没有执行。"
    return "这一步没有通过策略检查，没有执行。"


_CHAPTER_TARGET_TOOLS = frozenset(
    {
        "confirm_chapter",
        "unconfirm_chapter",
        "archive_chapter",
        "unarchive_chapter",
        "write_chapter_fields",
    }
)

#: 2.5 已接入同事务 effect/回执写链的 runtime 工具。其余 write 工具
#: （archive_chapter / add_volume / add_chapter）无幂等/撤销 adapter，已在
#: TOOL_SPECS 标 hard_floor/human_only，永不由 allow_book 自动放行，也不走
#: runtime effect 写链（approved 后仅执行这一次）。
_RUNTIME_EFFECT_WRITE_TOOLS = frozenset(
    {
        "write_volume_fields",
        "kb_create_entry",
        "kb_update_entry",
        "write_chapter_fields",
        "write_settings_field",
        "write_style_fields",
        "write_story_arc",
        "write_character_fields",
        "confirm_chapter",
        "unconfirm_chapter",
        "unarchive_chapter",
    }
)


async def _target_versions_for_approval(
    db: AsyncSession,
    *,
    novel_id: str,
    tool_name: str,
    args: Mapping[str, Any],
    user_id: str = "",
) -> dict[str, Any]:
    """写工具目标实体/下一步目标版本集合（供 approval 绑定/执行前复核）。

    覆盖章/卷/设定/KB 的真实实体版本；新增卷/章按当前 MAX+1 记一个
    ``exists=False`` 的下一步目标（别处先建卷/章会令它变化 → 旧卡 superseded）。
    查不到实体时该项缺省（fail-closed 由参数/写链校验前置处理）。章用
    ``version`` + ``updated_at`` + 状态作为版本指纹。
    """
    out: dict[str, Any] = {}
    plain_ref = str(args.get("ref") or "").strip()
    chapter_ref = str(args.get("chapter_ref") or "").strip()
    volume_ref = str(args.get("volume_ref") or "").strip()
    if tool_name in _CHAPTER_TARGET_TOOLS and not chapter_ref:
        chapter_ref = plain_ref
    if tool_name == "write_volume_fields":
        volume_ref = volume_ref or plain_ref
    if tool_name == "add_chapter":
        volume_ref = volume_ref or "vol-1"

    if chapter_ref:
        from models.chapter import Chapter

        chapter = (
            await db.scalars(
                select(Chapter).where(
                    Chapter.project_id == novel_id,
                    Chapter.ref == chapter_ref,
                )
            )
        ).first()
        if chapter is not None:
            out[f"chapter:{chapter_ref}"] = {
                "id": chapter.id,
                "version": int(chapter.version or 0),
                "updated_at": _iso_or_none(chapter.updated_at),
                "status": chapter.status,
            }
    if volume_ref:
        from models.volume import Volume

        clean_ref = (
            volume_ref if volume_ref.startswith("vol-") else f"vol-{volume_ref}"
        )
        try:
            volume_no = int(clean_ref.replace("vol-", "", 1))
        except ValueError:
            volume_no = None
        if volume_no is not None:
            volume = (
                await db.scalars(
                    select(Volume).where(
                        Volume.project_id == novel_id,
                        Volume.volume_no == volume_no,
                    )
                )
            ).first()
            if volume is not None:
                out[f"volume:{clean_ref}"] = {
                    "id": volume.id,
                    "version": int(volume.version or 0),
                }
                if tool_name == "add_chapter":
                    from repositories import chapter_repo

                    chapter_no = (
                        await chapter_repo.max_chapter_no(
                            db, novel_id, volume.id
                        )
                        + 1
                    )
                    out[
                        f"chapter:vol-{volume.volume_no}-ch-{chapter_no}"
                    ] = {"exists": False}
    if tool_name == "add_volume":
        from repositories import volume_repo

        next_volume_no = (
            await volume_repo.max_volume_no(db, novel_id) + 1
        )
        out[f"volume:vol-{next_volume_no}"] = {"exists": False}
    if tool_name == "kb_create_entry":
        out["kb_entry:new"] = {"exists": False}
    if tool_name in ("kb_update_entry", "kb_forget_entry"):
        entry_id = str(args.get("entry_id") or args.get("id") or "").strip()
        if entry_id:
            from models.kb import KbBookEntry, KbEntry

            stmt = select(KbEntry).where(KbEntry.id == entry_id)
            if user_id:
                stmt = stmt.where(KbEntry.user_id == user_id)
            entry = (await db.scalars(stmt)).first()
            if entry is None:
                book_entry = await db.get(KbBookEntry, entry_id)
                if book_entry is None or book_entry.novel_id != novel_id:
                    book_entry = None
                entry = book_entry
            if entry is not None:
                out[f"kb_entry:{entry_id}"] = {
                    "id": entry.id,
                    "version": int(entry.rev or 0),
                }
    if tool_name == "write_settings_field":
        from assistant.agent_setting_effect_adapter import setting_target_version

        stype = str(args.get("stype") or "").strip()
        field = str(args.get("field") or "").strip()
        if stype and field:
            version = await setting_target_version(
                db, novel_id=novel_id, stype=stype, field=field
            )
            if version is not None:
                out[f"setting:{stype}.{field}"] = {
                    "novel_id": novel_id,
                    "version": int(version),
                }
    if tool_name == "write_story_arc":
        from assistant.agent_setting_effect_adapter import setting_target_version

        version = await setting_target_version(
            db, novel_id=novel_id, stype="story", field="arc"
        )
        if version is not None:
            out["setting:story.arc"] = {"version": int(version)}
    if tool_name == "write_style_fields":
        from models.project import Novel
        from models.project_setting import ProjectSetting

        project = await db.get(Novel, novel_id)
        if project is not None:
            row = await db.get(ProjectSetting, (project.root_path, "style"))
            out["style"] = {"version": int(row.version or 0) if row is not None else 0}
    if tool_name == "write_character_fields":
        from models.character import Character

        cid = str(args.get("character_id") or "").strip()
        nm = str(args.get("name") or "").strip()
        row = None
        if cid:
            row = await db.get(Character, cid)
        elif nm:
            row = (
                await db.scalars(
                    select(Character).where(
                        Character.novel_id == novel_id, Character.name == nm
                    )
                )
            ).first()
        if row is not None and row.novel_id == novel_id:
            out[f"character:{row.id}"] = {
                "id": row.id,
                "version": int(row.rev or 0),
            }
    return out


def _iso_or_none(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


class AgentLoopExecutor:
    """用既有 AgentLoop 执行一个 run 的 ``RunExecutor`` 实现。

    无状态（可按 worker 共享）；每次 ``execute`` 的临时状态都在独立对象里，
    因此同一 executor 实例可被并发 run 安全调用。
    """

    def __init__(
        self,
        *,
        attempt_flush_chars: int = 256,
        attempt_flush_interval: float = 0.5,
        approval_ttl_seconds: float = 300.0,
        approval_poll_interval_seconds: float = 0.5,
    ) -> None:
        if attempt_flush_chars <= 0:
            raise ValueError("attempt_flush_chars 必须为正整数")
        if attempt_flush_interval <= 0:
            raise ValueError("attempt_flush_interval 必须为正数")
        if approval_ttl_seconds <= 0:
            raise ValueError("approval_ttl_seconds 必须为正数")
        if approval_poll_interval_seconds <= 0:
            raise ValueError("approval_poll_interval_seconds 必须为正数")
        self.attempt_flush_chars = int(attempt_flush_chars)
        self.attempt_flush_interval = float(attempt_flush_interval)
        self.approval_ttl_seconds = float(approval_ttl_seconds)
        self.approval_poll_interval_seconds = float(
            approval_poll_interval_seconds
        )

    async def checkpoint(
        self, context: RunContext, phase: str, info: Mapping[str, Any]
    ) -> None:
        """durability checkpoint 的默认可覆盖点（测试可注入失败）。"""
        await context.check_commit()

    async def execute(self, context: RunContext) -> RunExecutionResult:
        return await _RunLoopExecution(self, context).run()


class _RunLoopExecution:
    """单次 run 的执行状态（每个 execute 独立；不共享可变状态）。"""

    def __init__(self, executor: AgentLoopExecutor, context: RunContext) -> None:
        self.executor = executor
        self.ctx = context
        self._loop: AgentLoop | None = None
        self._prepared: _Prepared | None = None
        self._current_step: int | str | None = None
        # attempt（模型输出前缀检查点）
        self._attempt_id: str | None = None
        self._attempt_text = ""
        self._attempt_reasoning = ""
        self._attempt_flushed_text = ""
        self._attempt_last_flush = 0.0
        self._attempt_tokens_in = 0
        self._attempt_tokens_out = 0
        # 1.2 当前 attempt 对应的 agent_requests 行与请求级用量（按 attempt settle 落库）
        self._attempt_request_id: str | None = None
        self._attempt_request_tokens_in = 0
        self._attempt_request_tokens_out = 0
        # c-agent-client-sync 2.3：本次 run 的稳定 requestId（用于 assistant.message
        # 事件回显，客户端据 requestId 替换本地 echo）。
        self._request_id = ""
        self._last_attempt_text = ""
        self._last_attempt_reasoning = ""
        # 消息 / 事件上下文
        self._tool_call_message_ids: dict[str, str] = {}
        self._tool_call_event_ids: set[str] = set()
        self._tool_call_attempts: dict[str, str | None] = {}
        self._reply_parts: list[str] = []
        self._process_items: list[dict[str, Any]] = []
        self._plan: dict[str, Any] | None = None
        self._total_tokens_in = 0
        self._total_tokens_out = 0
        self._error_message = ""
        self._error_type = ""
        self._failure: BaseException | None = None
        self._checkpoint_phase: str | None = None
        self._cancelled = False
        # 2.7 单 run 预算：limits 取 worker 的产品配置快照；用量跨步累计并在
        # 每个调用前 checkpoint 通过 run.usage 增量事件持久化（同一 run 可恢复）。
        self._budget = RunBudgetTracker(context.worker.limits)
        self._budget_stop: BudgetStatus | None = None
        self._hooks = LoopHooks(
            next_step=self._on_next_step,
            pre_model=self._on_pre_model,
            pre_tool=self._on_pre_tool,
            context_overflow=self._on_context_overflow,
        )
        # 自动压力压缩：上一次 no_content 时的 transcript 长度（避免同一上下文
        # 每个 step 反复 no_content 查询；上下文/步骤增长后再试）。
        self._auto_compact_skip_len: int = -1

    # ── 准备 ────────────────────────────────────────────────────────

    async def _prepare(self) -> _Prepared:
        ctx = self.ctx
        snapshot = dict(ctx.dispatch_snapshot or {})
        factory = ctx.worker.session_factory
        async with factory() as db:
            # 2.7：同一 run 的已用预算从持久 run.usage 事件 + attempts 对账恢复
            # （等待审批恢复/重启后不归零、不重复计数）。新 run 查不到记录 = 0。
            self._budget.seed(await load_persisted_usage(db, ctx.run_id))
            session = await db.get(AgentSession, ctx.session_id)
            if (
                session is None
                or session.user_id != ctx.user_id
                or session.novel_id != ctx.novel_id
                or session.cleared_at is not None
            ):
                raise _SetupError(
                    "session_unavailable",
                    f"会话不存在、已清空或不属于该 run: {ctx.session_id}",
                )
            novel = await db.get(Novel, ctx.novel_id)
            if (
                novel is None
                or novel.user_id != ctx.user_id
                or getattr(novel, "status", "active") == "deleted"
            ):
                raise _SetupError(
                    "novel_unavailable", f"书不存在或不属于该用户: {ctx.novel_id}"
                )
            thread = await repo.get_thread(
                db, ctx.user_id, ctx.novel_id, ctx.thread_key
            )
            inbox = await db.get(AgentInbox, ctx.inbox_id) if ctx.inbox_id else None
            request_id = (
                str(inbox.request_id)
                if inbox is not None and inbox.session_id == ctx.session_id
                else ""
            )
            self._request_id = request_id
            rows = await _load_all_messages(db, ctx.session_id, ctx.user_id)
            if ctx.claimed.resumed and any(
                getattr(row, "run_id", None) == ctx.run_id for row in rows
            ):
                # 本切片没有接审批恢复：若该 run 已有上次落库的步骤/工具结果，
                # 不能从历史把整轮重新跑一遍（会重复调用/重放未知结果），显式拒绝。
                raise _SetupError(
                    "approval_resume_unsupported",
                    "该 run 有上次已持久化的步骤，审批恢复尚未接入本 executor 切片",
                )
            _index, current = _select_current_user_message(
                rows, request_id=request_id, run_id=ctx.run_id
            )
            if current is None:
                raise _SetupError(
                    "missing_user_message",
                    f"run {ctx.run_id} 找不到对应的用户消息（request_id={request_id!r}）",
                )
            inbox_rows = list(
                (
                    await db.scalars(
                        select(AgentInbox).where(
                            AgentInbox.session_id == ctx.session_id
                        )
                    )
                ).all()
            )
            history = _history_for_turn(rows, inbox_rows, current)
            user_input = str(current.content or "")

            # 模型 client：快照显式覆盖对优先；否则本书绑定；线程 model_override
            # 与本书绑定配置成对使用时按次覆盖（不落库）。
            api_config_id = str(snapshot.get("api_config_id") or "")
            model = str(snapshot.get("model") or "")
            if not (api_config_id and model) and thread is not None:
                override = str(thread.model_override or "")
                if override:
                    api_config_id = str(getattr(novel, "ai_config_id", "") or "")
                    model = override
            try:
                from ai_client import get_ai_client_for_novel

                client = await get_ai_client_for_novel(
                    novel.id,
                    api_config_id=api_config_id or None,
                    model=model or None,
                )
            except Exception as exc:  # noqa: BLE001 - 模型 client 不可用按 failed 收口
                raise _SetupError(
                    "model_client_unavailable", f"模型客户端不可用：{exc}"
                ) from exc

            harness = resolve_harness(client)
            echo_reasoning = False
            caps_fn = getattr(client, "capabilities", None)
            caps = caps_fn() if callable(caps_fn) else None
            if caps is not None:
                echo_reasoning = bool(getattr(caps, "reasoning_echo", False))
            else:
                requires = getattr(client, "requires_reasoning_echo", None)
                echo_reasoning = bool(requires()) if callable(requires) else False

            history_ids = tuple(
                str(getattr(row, "id", "") or "")
                for row in history
                if getattr(row, "id", None)
            )
            current_message_id = str(getattr(current, "id", "") or "")
            raw_current_seq = getattr(current, "seq", None)
            current_user_seq = (
                int(raw_current_seq) if raw_current_seq is not None else None
            )
            # 1.1/3.2：canonical 投影替代旧 transcript builder。最新 compaction
            # 摘要作为首块进入 outbound；跨轮只留文本（不默认回传历史 tool_calls），
            # 当前 run 的 tool call/result 由 run_id 配对。preserve_input_order 保留
            # _history_for_turn 对排队轮次的重排（seq 仍用于 compaction 过滤）。
            compactions = await compaction_service.list_compactions(db, ctx.session_id)
            projection = project_canonical_context(
                history,
                compactions=compactions,
                native=harness == "native",
                echo_reasoning=echo_reasoning,
                current_run_id=ctx.run_id,
                preserve_input_order=True,
            )
            transcript = projection.messages

            # prompt：身份/书级 brief/域纪律与旧 router 同源，只从新表读历史。
            identity = await identity_mod.load_identity_for_user(db, ctx.user_id)
            stable_brief, dynamic_brief = await build_book_brief_parts(novel, db)
            try:
                from assistant.memory import load_book_memory_section

                memory_section = await load_book_memory_section(db, str(novel.id))
            except Exception:  # noqa: BLE001 - 记忆缺席不致命
                memory_section = ""
            identity_section = identity_mod.identity_system_section(identity)
            system_text = build_system_prompt(
                identity_section,
                stable_brief,
                thread=ctx.thread_key,
                domain_discipline=discipline_of_thread(ctx.thread_key),
                memory_section="",
                native=False,
            )
            if harness == "native":
                system = build_system_prompt(
                    identity_section,
                    stable_brief,
                    thread=ctx.thread_key,
                    domain_discipline=discipline_of_thread(ctx.thread_key),
                    memory_section="",
                    native=True,
                )
                fallback_system = system_text
            else:
                system = system_text
                fallback_system = ""

            supports_reminder = getattr(client, "supports_latest_reminder", None)
            latest_reminder = (
                latest_reminder_text()
                if callable(supports_reminder) and supports_reminder()
                else ""
            )
            if latest_reminder:
                time_note = (
                    "\n\n── 当前时间 ──\n"
                    "当前日期/星期由 latest_reminder 消息提供（格式：YYYY-MM-DD,星期X,...）；"
                    "问到或用到「今天」时以它为准，不要凭训练记忆猜。"
                )
                system += time_note
                if fallback_system:
                    fallback_system += time_note

            # L2 页面/画像/进度注入：只进本轮 user 消息尾，不落库。
            page = str(snapshot.get("page") or session.page_cursor or "")
            focus_raw = snapshot.get("focus", snapshot.get("body_focus"))
            focus = dict(focus_raw) if isinstance(focus_raw, Mapping) else None
            unsaved_raw = snapshot.get(
                "page_unsaved", snapshot.get("unsaved", snapshot.get("unsaved_fields"))
            )
            if isinstance(unsaved_raw, Mapping):
                unsaved = [str(k) for k in unsaved_raw]
            elif isinstance(unsaved_raw, (list, tuple, set)):
                unsaved = [str(x) for x in unsaved_raw]
            else:
                unsaved = []
            context_sources: list[Any] = []
            note = ""

            def _add_dynamic_part(source_draft: Any, separator: str = " ") -> None:
                nonlocal note
                if source_draft is None or not source_draft.rendered_text:
                    return
                if note:
                    note += separator
                note += source_draft.rendered_text
                context_sources.append(source_draft)

            page_note = build_page_note(page, focus)
            if page_note:
                _add_dynamic_part(
                    context_source_service.page_source_draft(
                        page_note,
                        page=page,
                        focus_ref=str((focus or {}).get("ref") or ""),
                    )
                )
            if unsaved:
                _add_dynamic_part(
                    context_source_service.unsaved_source_draft(
                        f"［未保存：{'、'.join(unsaved)}——写改该页前先提醒作家，避免覆盖其未保存内容］",
                        page=page,
                        fields=unsaved,
                    )
                )
            try:
                from assistant.profile import load_sections

                sections = await load_sections(db, ctx.user_id)
                if sections:
                    profile_note = context_source_service.render_profile_context(
                        sections
                    )
                    if profile_note:
                        _add_dynamic_part(
                            context_source_service.profile_source_draft(
                                profile_note, user_id=ctx.user_id
                            )
                        )
            except Exception:  # noqa: BLE001 - 画像缺席不致命
                pass
            gap_note = _history_gap_note(history)
            if gap_note:
                _add_dynamic_part(
                    context_source_service.history_gap_source_draft(
                        gap_note, session_id=ctx.session_id
                    )
                )
            tab_label = domain_of_thread(ctx.thread_key)
            if tab_label:
                _add_dynamic_part(
                    context_source_service.tab_source_draft(
                        f"［当前页签：{tab_label}］", thread_key=ctx.thread_key
                    )
                )
            if dynamic_brief:
                _add_dynamic_part(
                    context_source_service.progress_source_draft(
                        dynamic_brief, novel_id=ctx.novel_id
                    ),
                    separator="\n\n",
                )
            if memory_section:
                _add_dynamic_part(
                    context_source_service.memory_source_draft(
                        memory_section, novel_id=ctx.novel_id
                    ),
                    separator="\n\n",
                )
            if latest_reminder:
                context_sources.append(
                    context_source_service.time_anchor_source_draft(latest_reminder)
                )
            message_for_model = f"{user_input}\n{note}" if note else user_input

            # 提交快照：prose_text 只进 ToolContext.page_prose，绝不进 prompt/DB。
            prose_raw = snapshot.get("prose_text")
            page_prose = str(prose_raw) if isinstance(prose_raw, str) else ""
            tool_hint_raw = snapshot.get("tool_hint", snapshot.get("toolHint"))
            prime = (
                dict(tool_hint_raw)
                if isinstance(tool_hint_raw, Mapping) and tool_hint_raw.get("tool")
                else None
            )
            tool_ctx = ToolContext(
                novel_id=ctx.novel_id,
                root_path=str(getattr(novel, "root_path", "") or ""),
                user_id=ctx.user_id,
                page=page,
                focus_ref=str((focus or {}).get("ref") or ""),
                thread=ctx.thread_key,
                page_unsaved=tuple(unsaved),
                page_prose=page_prose,
                runtime_user_message_id=current_message_id,
            )
            # 2.5：工具在 runtime 下经此入口用同一个 lease/fence 校验过的短事务
            # 完成业务写 + effect + 回执；旧 router 不注入 callback。
            tool_ctx.runtime_write_transaction = ctx.write_transaction
            thinking = _thinking_from_snapshot(snapshot, thread)
            config = LoopConfig(thinking=thinking, latest_reminder=latest_reminder)

            # 1.2 请求头元数据：真实有就填（provider/model/窗口/hash），缺则留空。
            # system_prompt_hash 只哈希稳定 system 前缀；动态 brief/page/画像拼在
            # user 消息尾，不进 system（也不参与此 hash）。
            cfg_row = None
            cfg_id = api_config_id or str(getattr(novel, "ai_config_id", "") or "")
            if cfg_id:
                cfg_row = await db.get(ApiConfig, cfg_id)
            request_provider = str(getattr(cfg_row, "api_format", "") or "")
            request_vendor = str(getattr(cfg_row, "vendor", "") or "")
            request_provider = str(getattr(client, "_provider", "") or request_provider)
            request_vendor = str(getattr(client, "_vendor", "") or request_vendor)
            client_model = getattr(client, "model", None)
            request_model = (
                client_model
                if isinstance(client_model, str) and client_model
                else str(model or getattr(novel, "ai_model", "") or "")
            )
            window_resolution = resolve_context_window(
                provider=request_provider,
                vendor=request_vendor,
                model=request_model,
            )
            if harness == "native":
                from assistant.tool_contracts import active_openai_specs

                # 首轮实际下发的只有基础工具＋加载器；后续加载成功的
                # schema 由 AgentLoop 在下一步动态加入。
                request_tools = active_openai_specs(ctx.thread_key, set())
            else:
                # 文本协议的工具由 system 目录承载，不占 tools 输入项
                request_tools = []
            prepared = _Prepared(
                user_input=message_for_model,
                transcript=transcript,
                system=system,
                fallback_system=fallback_system,
                tool_ctx=tool_ctx,
                config=config,
                client=client,
                harness=harness,
                prime=prime,
                request_provider=request_provider,
                request_model=request_model,
                request_context_window=window_resolution.window,
                tool_manifest_hash=tool_manifest_hash(ctx.thread_key),
                system_prompt_hash=_sha256_text(system),
                fallback_system_prompt_hash=(
                    _sha256_text(fallback_system) if fallback_system else ""
                ),
                prompt_pack_version=_current_prompt_pack_version(),
                persona_hash=_sha256_text(identity_section),
                context_sources=context_sources,
                request_vendor=request_vendor,
                request_tools=request_tools,
                echo_reasoning=echo_reasoning,
                history_ids=history_ids,
                current_message_id=current_message_id,
                current_user_content=user_input,
                current_user_seq=current_user_seq,
            )
            return prepared

    # ── 生命周期 ────────────────────────────────────────────────────

    async def _checkpoint(self, phase: str, info: Mapping[str, Any]) -> None:
        try:
            await self.executor.checkpoint(self.ctx, phase, info)
        except (LeaseLostError, WorkerCommitRejectedError):
            raise
        except Exception as exc:  # noqa: BLE001 - checkpoint 失败 fail-closed
            raise _CheckpointFailed(phase, exc) from exc

    async def _is_cancelling_run(self) -> bool:
        try:
            async with self.ctx.worker.session_factory() as db:
                run = await repo.get_run(db, self.ctx.run_id)
                return run is not None and run.status == "cancelling"
        except Exception:  # noqa: BLE001 - 读失败按不是取消处理（lease 错误上抛）
            return False

    async def run(self) -> RunExecutionResult:
        # 2.7：run 执行期间 ai_client 的成功模型调用（工具内部/摘要等）都通过
        # ContextVar sink 计入本 run；主循环/自动 compact 走 on_usage（sink 按
        # operation 过滤），不会重复计数。
        sink_token = bind_run_usage_sink(self._budget)
        try:
            try:
                prepared = await self._prepare()
            except _SetupError as exc:
                return RunExecutionResult(
                    outcome="failed",
                    status_reason=exc.reason[:32],
                    error=str(exc),
                )
            except Exception as exc:  # noqa: BLE001 - 准备失败也必须有明确终态
                return RunExecutionResult(
                    outcome="failed",
                    status_reason="executor_error",
                    error=f"{type(exc).__name__}: {exc}",
                )
            self._prepared = prepared
            loop = AgentLoop(
                client=prepared.client,
                system=prepared.system,
                fallback_system=prepared.fallback_system,
                transcript=prepared.transcript,
                tool_ctx=prepared.tool_ctx,
                config=prepared.config,
                on_usage=self._on_usage,
                gate_fn=self._gate_fn,
                cancel_event=self.ctx.cancel_event,
                harness=prepared.harness,
                hooks=self._hooks,
                lazy_tools=True,
            )
            self._loop = loop
            gen = loop.run(prepared.user_input, prime=prepared.prime)
            try:
                async for event in gen:
                    await self._handle_event(event)
            except asyncio.CancelledError:
                self._cancelled = True
            except _CheckpointFailed as exc:
                self._checkpoint_phase = exc.phase
                self._failure = exc
            except (LeaseLostError, WorkerCommitRejectedError):
                # 取消先把 run 置 cancelling：这不是 lease 丢失，按取消收口并 flush。
                if await self._is_cancelling_run():
                    self._cancelled = True
                else:
                    raise
            except BudgetExhaustedError as exc:
                # 2.7：在下一步模型/工具调用前停止；已交付前缀由 _finish 保留。
                self._budget_stop = exc.status
            except Exception as exc:  # noqa: BLE001 - executor 异常按 failed 收口
                self._failure = exc
            finally:
                try:
                    await gen.aclose()
                except asyncio.CancelledError:
                    pass
                except Exception:  # noqa: BLE001 - 关闭失败不掩盖主结果
                    pass
            return await self._finish_shielded()
        finally:
            reset_run_usage_sink(sink_token)

    async def _finish_shielded(self) -> RunExecutionResult:
        """收口期间再收到取消也不打断前缀 flush/部分消息落库（2.2a）。"""
        finish_task = asyncio.ensure_future(self._finish())
        while True:
            try:
                return await asyncio.shield(finish_task)
            except asyncio.CancelledError:
                if finish_task.done():
                    return finish_task.result()
                continue

    # ── hooks（2.2）────────────────────────────────────────────────

    async def _flush_budget_usage(self) -> None:
        """把内存累计的用量增量写成该 run 的 ``run.usage`` 事件（可审计）。"""
        delta = self._budget.take_pending()
        if delta is None:
            return
        await self._emit(
            EVENT_RUN_USAGE,
            {
                "tokens_in": delta.tokens_in,
                "tokens_out": delta.tokens_out,
                "cost": delta.cost,
            },
        )

    async def _check_budget_before(self, phase: str) -> None:
        """在下一步模型/工具调用前：先持久化用量，再判断是否已到量。"""
        await self._flush_budget_usage()
        status = self._budget.status()
        if status.exhausted:
            self._budget_stop = status
            raise BudgetExhaustedError(status)

    def _harness_system_and_tools(
        self, harness: str
    ) -> tuple[str, list[dict[str, Any]]]:
        prepared = self._prepared
        if prepared is None:
            return "", []
        system = prepared.system
        if harness != prepared.harness:
            system = prepared.fallback_system or prepared.system
        tools = prepared.request_tools if harness == "native" else []
        return system, tools

    def _capacity_messages_for_harness(self, harness: str) -> list[dict[str, Any]]:
        loop = self._loop
        prepared = self._prepared
        if loop is None or prepared is None:
            return []
        messages, _ = build_outbound_window(
            loop.transcript,
            native=(harness == "native"),
            reminder=prepared.config.latest_reminder,
        )
        return messages

    async def _reload_loop_transcript(self) -> None:
        """压缩后从 canonical messages + 最新摘要重建 loop 外发转写（保住当前 run）。"""
        prepared = self._prepared
        loop = self._loop
        if prepared is None or loop is None:
            return
        async with self.ctx.worker.session_factory() as db:
            all_rows = list(
                (
                    await db.scalars(
                        select(AgentMessage)
                        .where(AgentMessage.session_id == self.ctx.session_id)
                        .order_by(AgentMessage.seq.asc())
                    )
                ).all()
            )
            compactions = await compaction_service.list_compactions(
                db, self.ctx.session_id
            )
        by_id = {str(row.id): row for row in all_rows}
        ordered = [by_id[mid] for mid in prepared.history_ids if mid in by_id]
        current_row = by_id.get(prepared.current_message_id)
        if current_row is not None:
            ordered.append(current_row)
        seen = {str(row.id) for row in ordered}
        for row in all_rows:
            if str(row.id) in seen:
                continue
            # 当前 run 新落库的 assistant tool_call / tool 行（run_id=当前 run）；
            # 更晚入队的 user 行不在 history_ids 且 run_id 为空，排除在本轮外。
            if str(getattr(row, "run_id", "") or "") == self.ctx.run_id:
                ordered.append(row)
        projected = project_canonical_context(
            ordered,
            compactions=compactions,
            native=(loop.harness == "native"),
            echo_reasoning=prepared.echo_reasoning,
            current_run_id=self.ctx.run_id,
            preserve_input_order=True,
        )
        outbound = projected.messages
        raw_current = prepared.current_user_content
        for idx in range(len(outbound) - 1, -1, -1):
            if (
                outbound[idx].get("role") == "user"
                and outbound[idx].get("content") == raw_current
            ):
                outbound[idx] = {**outbound[idx], "content": prepared.user_input}
                break
        loop.transcript[:] = outbound
        loop.transcript_revision += 1

    def _capacity_for_harness(self, harness: str) -> dict[str, Any]:
        prepared = self._prepared
        if prepared is None:
            return {}
        messages = self._capacity_messages_for_harness(harness)
        system, tools = self._harness_system_and_tools(harness)
        return context_capacity(
            messages=messages,
            system=system,
            tools=tools,
            model=prepared.request_model,
            provider=prepared.request_provider,
            vendor=prepared.request_vendor,
        )

    async def _prune_run_tool_results(self, trigger: str) -> Any:
        """超阈值时先裁剪旧工具结果（不调摘要模型）；返回 PruneResult 或 None。"""
        prepared = self._prepared
        if prepared is None:
            return None
        try:
            async with self.ctx.worker.session_factory() as db:
                result = await compaction_service.prune_tool_results(
                    db,
                    session_id=self.ctx.session_id,
                    user_id=self.ctx.user_id,
                    trigger=trigger,
                    run_id=self.ctx.run_id,
                    expected_generation=self.ctx.maintenance_generation,
                )
                await db.commit()
            return result
        except Exception as exc:  # noqa: BLE001 - 裁剪失败降级到摘要/原上下文
            logger.warning("auto tool-result prune failed (%s): %s", trigger, exc)
            return None

    async def _compact_run_context(self, trigger: str, *, max_attempts: int = 2) -> Any:
        """自动压力/overflow 触发统一 compact_session；失败重试 1 次不伪完成。

        每个失败尝试由 compaction service 写 start+failed 事件，调用方必须在
        异常后 commit 才能持久化“未完成/失败”记录（不会留下 compaction 行）。
        """
        prepared = self._prepared
        if prepared is None:
            return None
        for attempt in range(max(1, int(max_attempts))):
            try:
                async with self.ctx.worker.session_factory() as db:
                    try:
                        result = await compaction_service.compact_session(
                            db,
                            session_id=self.ctx.session_id,
                            user_id=self.ctx.user_id,
                            novel_id=self.ctx.novel_id,
                            thread_key=self.ctx.thread_key,
                            trigger=trigger,
                            run_id=self.ctx.run_id,
                            require_idle=False,
                            expected_generation=self.ctx.maintenance_generation,
                            client=prepared.client,
                            model=prepared.request_model,
                            provider=prepared.request_provider,
                            usage_tracker=self._budget,
                            protect_from_seq=prepared.current_user_seq,
                        )
                        await db.commit()
                        return result
                    except compaction_service.CompactionError as exc:
                        # 持久化失败的 start/failed 事件；不写 compaction/摘要行。
                        await db.commit()
                        logger.warning(
                            "auto context compaction failed (%s attempt %s): %s",
                            trigger,
                            attempt + 1,
                            exc,
                        )
            except Exception as exc:  # noqa: BLE001 - 压缩失败由调用方降级/报错
                logger.warning(
                    "auto context compaction unexpected error (%s): %s", trigger, exc
                )
                return None
        return None

    async def _maybe_auto_compact(self, info: Mapping[str, Any]) -> None:
        """模型请求前按当前容量：先裁旧工具结果并重测，仍超阈值才摘要。"""
        prepared = self._prepared
        loop = self._loop
        if prepared is None or loop is None or info.get("compact"):
            return
        if len(loop.transcript) == self._auto_compact_skip_len:
            return
        harness = str(info.get("harness") or loop.harness)
        capacity = self._capacity_for_harness(harness)
        if not capacity.get("should_compact"):
            return

        # 工具结果优先裁剪：裁剪后重投影 transcript 并按同一估算重新计量。
        pruned = await self._prune_run_tool_results(
            compaction_service.TRIGGER_AUTO_PRESSURE
        )
        if pruned is not None and getattr(pruned, "pruned_count", 0):
            await self._reload_loop_transcript()
            self._auto_compact_skip_len = -1
            capacity = self._capacity_for_harness(harness)
            if not capacity.get("should_compact"):
                logger.info(
                    "auto pressure prune sufficient session=%s pruned=%s",
                    self.ctx.session_id,
                    getattr(pruned, "pruned_count", 0),
                )
                return

        # 仍不足才发起摘要；摘要失败已重试，最终降级（不伪完成）。
        result = await self._compact_run_context(
            compaction_service.TRIGGER_AUTO_PRESSURE
        )
        if result is None:
            self._auto_compact_skip_len = len(loop.transcript)
            return
        if getattr(result, "outcome", "") == "compacted":
            await self._reload_loop_transcript()
            self._auto_compact_skip_len = -1
            logger.info(
                "auto pressure compaction applied session=%s covered=%s",
                self.ctx.session_id,
                getattr(result, "covered_through_seq", None),
            )
        else:
            self._auto_compact_skip_len = len(loop.transcript)

    async def _on_context_overflow(self, info: Mapping[str, Any]) -> bool:
        """context-overflow 错误后先裁剪旧工具结果，仍不足再强制摘要并重试一次。"""
        loop = self._loop
        if loop is None:
            return False
        harness = str(info.get("harness") or loop.harness)
        pruned = await self._prune_run_tool_results(
            compaction_service.TRIGGER_CONTEXT_OVERFLOW
        )
        if pruned is not None and getattr(pruned, "pruned_count", 0):
            await self._reload_loop_transcript()
            self._auto_compact_skip_len = -1
            # 只有重测后仍超阈值才发摘要；裁剪已足够则直接让 loop 重试一次。
            if not self._capacity_for_harness(harness).get("should_compact"):
                return True

        result = await self._compact_run_context(
            compaction_service.TRIGGER_CONTEXT_OVERFLOW
        )
        if result is None:
            return False
        if getattr(result, "outcome", "") == "compacted":
            await self._reload_loop_transcript()
            self._auto_compact_skip_len = -1
            return True
        # no_content 也允许 loop 受控重试一次；不写假 compaction/摘要行。
        return getattr(result, "outcome", "") == "no_content"

    async def _on_next_step(self, info: Mapping[str, Any]) -> None:
        self._current_step = info.get("step")
        # 进入下一步前，先把上一步已交付前缀 flush/settle。
        await self._settle_active_attempt("done")
        await self._checkpoint("next_step", info)
        # 进入下一步（含自动 compact）之前检查单 run 预算；到量则不调用模型/工具。
        await self._check_budget_before("next_step")
        await self._emit(
            EVENT_RUN_STEP,
            {
                "step": info.get("step"),
                "harness": info.get("harness"),
                "status": "running",
            },
        )

    async def _on_pre_model(self, info: Mapping[str, Any]) -> None:
        self._current_step = info.get("step")
        await self._settle_active_attempt("done")
        await self._checkpoint("pre_model", info)
        # 每次模型请求前（含 text 重试/自动 compact）检查预算；到量不建新 attempt。
        await self._check_budget_before("pre_model")
        # 3.2：模型请求前按真实模型窗口/容量检查自动触发新压缩服务（新表/摘要
        # 事件），成功后原地重投影 transcript；摘要调用已计入预算，再查一次。
        await self._maybe_auto_compact(info)
        await self._check_budget_before("pre_model")
        # attempt 行 = 模型请求前的 durable checkpoint；写失败则模型不调用。
        attempt_id = await self.ctx.create_attempt(status="streaming", content="")
        self._attempt_id = attempt_id
        self._attempt_text = ""
        self._attempt_reasoning = ""
        self._attempt_flushed_text = ""
        self._attempt_last_flush = time.monotonic()
        self._attempt_tokens_in = 0
        self._attempt_tokens_out = 0
        self._attempt_request_id = None
        self._attempt_request_tokens_in = 0
        self._attempt_request_tokens_out = 0
        prepared = self._prepared
        # 1.2：每个主模型请求（不含 2.2 待接线的自动压缩摘要请求）写一条请求头。
        # 自动压缩目前走旧 loop 内部 chat，其摘要请求由 2.2 统一计量接入，这里
        # 不为它造一条错误归属/错误 system hash 的 AgentRequest。
        if not info.get("compact") and prepared is not None:
            harness = str(info.get("harness") or prepared.harness)
            system_hash = prepared.system_prompt_hash
            if harness != prepared.harness and prepared.fallback_system_prompt_hash:
                system_hash = prepared.fallback_system_prompt_hash
            max_output = (
                int(getattr(prepared.config, "step_max_tokens", 0) or 0) or None
            )
            self._attempt_request_id = await self.ctx.create_request(
                attempt_id=attempt_id,
                provider=prepared.request_provider,
                model=prepared.request_model,
                context_window=prepared.request_context_window,
                max_output=max_output,
                thinking_json=_request_thinking_header(
                    prepared.client, prepared.config.thinking
                ),
                tool_manifest_hash=prepared.tool_manifest_hash,
                system_prompt_hash=system_hash,
                prompt_pack_version=prepared.prompt_pack_version,
                persona_hash=prepared.persona_hash,
                context_sources=prepared.context_sources,
            )
        await self._emit(
            EVENT_ASSISTANT_ATTEMPT_STARTED,
            {
                "attempt_id": attempt_id,
                "step": info.get("step"),
                "harness": info.get("harness"),
                "status": "streaming",
            },
        )

    async def _on_pre_tool(self, info: Mapping[str, Any]) -> None:
        self._current_step = info.get("step")
        # checkpoint 失败 → 不写工具意图、不执行工具。
        await self._checkpoint("pre_tool", info)
        # 预算在工具执行前生效：到量不写工具意图、不执行工具。
        await self._check_budget_before("pre_tool")
        tool_name = str(info.get("tool") or "")
        call_id = str(info.get("tool_call_id") or "")
        await self._ensure_tool_intent(
            tool=tool_name,
            args=info.get("args") if isinstance(info.get("args"), dict) else {},
            call_id=call_id,
        )
        self._bind_tool_runtime_context(
            tool=tool_name,
            call_id=call_id,
            step=info.get("step"),
            run_id=str(info.get("runId") or self.ctx.run_id),
        )

    def _bind_tool_runtime_context(
        self, *, tool: str, call_id: str, step: Any, run_id: str
    ) -> None:
        """把当前工具调用的 runtime 上下文注入 ToolContext（仅本次调用）。

        只有已接 effect 写链的工具才预分配 receipt_message_id；该 id 在
        工具事务里作为 ``role=tool/kind=tool_result`` 回执消息的主键落库，
        工具返回 meta 后经 step_end 事件回传，executor 不再重复插消息。
        """
        if self._prepared is None:
            return
        tool_ctx = self._prepared.tool_ctx
        runtime_effect = tool in _RUNTIME_EFFECT_WRITE_TOOLS and bool(call_id)
        # 只有已接 effect 写链的工具才启用 runtime 分支；其余工具（含 call_id
        # 缺失的 fail-closed 情况）即使有事务回调也保持旧路径。
        tool_ctx.runtime_run_id = self.ctx.run_id if runtime_effect else ""
        tool_ctx.runtime_tool_call_id = call_id
        tool_ctx.runtime_step_id = (
            f"{run_id}-{step}" if step is not None and str(step) != "" else ""
        )
        tool_ctx.runtime_attempt_id = self._tool_call_attempts.get(call_id)
        tool_ctx.runtime_receipt_message_id = (
            str(uuid.uuid4()) if runtime_effect else ""
        )
        # Shared wait entry: ask_user_question and registered draft adapters both
        # use this callback; it stays scoped to the current runtime tool call.
        tool_ctx.runtime_ask_user_question = (
            self._ask_user_question if bool(call_id) else None
        )
        tool_ctx.runtime_report_progress = (
            self._report_tool_progress if bool(call_id) else None
        )

    def _report_tool_progress(self, label: str) -> None:
        """为当前运行中工具步发布真实阶段文案（瞬态、不落库、不拉快照）。"""
        if self._prepared is None:
            return
        tool_ctx = self._prepared.tool_ctx
        call_id = str(tool_ctx.runtime_tool_call_id or "")
        text = " ".join(str(label or "").split())[:120]
        if not call_id or not text:
            return
        try:
            self.ctx.publish_transient(
                "tool.progress",
                phase="tool",
                payload={
                    "stepId": str(tool_ctx.runtime_step_id or ""),
                    "tool_call_id": call_id,
                    "label": text,
                },
                attempt_id=tool_ctx.runtime_attempt_id,
                message_id=self._tool_call_message_ids.get(call_id),
            )
        except Exception:  # noqa: BLE001 - report failure never breaks a tool
            logger.exception("tool progress publish failed")

    async def _ask_user_question(
        self, args: Mapping[str, Any]
    ) -> ToolResult:
        """创建 durable question 并阻塞到回答/跳过/取消；答案作为工具结果返回。"""
        if self._prepared is None:
            return ToolResult(ok=False, summary="当前运行不能向用户提问。")
        tool_ctx = self._prepared.tool_ctx
        call_id = str(tool_ctx.runtime_tool_call_id or "")
        message_id = self._tool_call_message_ids.get(call_id)
        if not call_id or not message_id:
            return ToolResult(ok=False, summary="当前工具调用缺少问题落点，先不提问。")
        try:
            async with self.ctx.worker.session_factory() as db:
                question = await question_service.create_question(
                    db,
                    user_id=self.ctx.user_id,
                    novel_id=self.ctx.novel_id,
                    thread_key=self.ctx.thread_key,
                    session_id=self.ctx.session_id,
                    run_id=self.ctx.run_id,
                    tool_call_id=call_id,
                    message_id=message_id,
                    questions=args.get("questions"),
                    now=self.ctx.worker._now(),
                )
                question_id = question.id
                await db.commit()
        except question_service.QuestionValidationError as exc:
            return ToolResult(ok=False, summary=f"提问格式不对：{exc}")
        except Exception:  # noqa: BLE001 - 工具错误回喂模型，不让整轮崩
            logger.exception("ask_user_question create failed")
            return ToolResult(ok=False, summary="现在无法创建问题，先不要提问，继续当前任务。")

        hub = agent_approval_hub.get_approval_hub()
        event = hub.register(question_id)
        try:
            while True:
                event.clear()
                async with self.ctx.worker.session_factory() as db:
                    row = await question_service.get_question(db, question_id)
                    if row is None:
                        return ToolResult(ok=False, summary="问题记录已不存在。")
                    if row.status != question_service.STATUS_PENDING:
                        return ToolResult(
                            ok=row.status != question_service.STATUS_CANCELLED,
                            summary=question_service.format_answer_for_model(row),
                            meta={"user_question": question_service.question_to_dict(row)},
                        )
                if self.ctx.cancel_event.is_set():
                    async with self.ctx.worker.session_factory() as db:
                        await question_service.cancel_pending_for_run(
                            db,
                            self.ctx.run_id,
                            now=self.ctx.worker._now(),
                        )
                        await db.commit()
                    return ToolResult(ok=False, summary="用户没有回答就停止了。")
                try:
                    await asyncio.wait_for(event.wait(), timeout=0.1)
                except asyncio.TimeoutError:
                    pass
        finally:
            hub.unregister(question_id, event)

    def _clear_tool_runtime_context(self) -> None:
        if self._prepared is None:
            return
        tool_ctx = self._prepared.tool_ctx
        tool_ctx.runtime_run_id = ""
        tool_ctx.runtime_tool_call_id = ""
        tool_ctx.runtime_step_id = ""
        tool_ctx.runtime_attempt_id = None
        tool_ctx.runtime_receipt_message_id = ""
        tool_ctx.runtime_ask_user_question = None
        tool_ctx.runtime_report_progress = None

    # ── attempt / message 写入 ──────────────────────────────────────

    async def _emit(self, event_type: str, payload: Mapping[str, Any]) -> None:
        body = dict(payload)
        body.setdefault("run_id", self.ctx.run_id)
        await self.ctx.emit_event(event_type, body)

    async def _flush_attempt(self) -> None:
        if self._attempt_id is None:
            return
        if self._attempt_text == self._attempt_flushed_text:
            return
        await self.ctx.update_attempt(self._attempt_id, content=self._attempt_text)
        self._attempt_flushed_text = self._attempt_text
        self._attempt_last_flush = time.monotonic()

    async def _flush_attempt_if_due(self, *, force: bool = False) -> None:
        if self._attempt_id is None:
            return
        if self._attempt_text == self._attempt_flushed_text:
            return
        size_due = (
            len(self._attempt_text) - len(self._attempt_flushed_text)
            >= self.executor.attempt_flush_chars
        )
        time_due = (
            time.monotonic() - self._attempt_last_flush
            >= self.executor.attempt_flush_interval
        )
        if force or size_due or time_due:
            await self._flush_attempt()

    async def _settle_active_attempt(
        self, status: str, *, message_id: str | None = None
    ) -> None:
        attempt_id = self._attempt_id
        if attempt_id is None:
            return
        content = self._attempt_text
        reasoning = self._attempt_reasoning
        tokens_in = self._attempt_tokens_in
        tokens_out = self._attempt_tokens_out
        request_id = self._attempt_request_id
        request_tokens_in = self._attempt_request_tokens_in
        request_tokens_out = self._attempt_request_tokens_out
        await self.ctx.update_attempt(
            attempt_id,
            status=status,
            content=content,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            message_id=message_id,
        )
        if request_id is not None:
            # 请求级用量与 attempt/run.usage 同源；只写 agent_requests.usage_json，
            # 不再追加 run.usage/预算记录（避免重复计数）。
            await self.ctx.update_request_usage(
                request_id,
                usage_json={
                    "tokens_in": request_tokens_in,
                    "tokens_out": request_tokens_out,
                    "operation": "assistant_step",
                    "usage_reported": bool(request_tokens_in or request_tokens_out),
                },
            )
        self._last_attempt_text = content
        self._last_attempt_reasoning = reasoning
        await self._emit(
            EVENT_ASSISTANT_ATTEMPT_SETTLED,
            {
                "attempt_id": attempt_id,
                "status": status,
                "message_id": message_id,
                "content_chars": len(content),
                "tokens_in": tokens_in,
                "tokens_out": tokens_out,
            },
        )
        self._attempt_id = None
        self._attempt_text = ""
        self._attempt_reasoning = ""
        self._attempt_flushed_text = ""
        self._attempt_tokens_in = 0
        self._attempt_tokens_out = 0
        self._attempt_request_id = None
        self._attempt_request_tokens_in = 0
        self._attempt_request_tokens_out = 0

    async def _ensure_tool_intent(
        self,
        *,
        tool: str,
        args: dict[str, Any],
        call_id: str,
        emit_event: bool = True,
    ) -> None:
        """副作用前持久化工具调用意图（assistant tool_calls 行 + 已交付文本）。

        ``emit_event=False`` 用于审批等待前先落 tool-call message（供审批卡
        message_id 归属）；``tool.call`` 执行意图事件等到 gate 真正放行后的
        step_start 再写，未批准的卡不会留下执行意图事件。
        """
        if not call_id:
            return
        if call_id in self._tool_call_message_ids:
            return
        attempt_id = self._attempt_id
        content = self._attempt_text if attempt_id is not None else ""
        reasoning = self._attempt_reasoning if attempt_id is not None else ""
        payload: dict[str, Any] = {
            "tool_calls": [
                {
                    "id": call_id,
                    "type": "function",
                    "function": {
                        "name": tool,
                        "arguments": json.dumps(args, ensure_ascii=False),
                    },
                }
            ],
            "step": self._current_step,
            "run_id": self.ctx.run_id,
        }
        if attempt_id is not None:
            payload["attempt_id"] = attempt_id
        if reasoning:
            payload["reasoning_content"] = reasoning
        ref = await self.ctx.append_message(
            role="assistant",
            kind="tool_call",
            content=content,
            payload_json=payload,
            status="done",
            attempt_id=attempt_id,
        )
        self._tool_call_message_ids[call_id] = ref.id
        self._tool_call_attempts[call_id] = attempt_id
        if attempt_id is not None:
            await self._settle_active_attempt("done", message_id=ref.id)
        if emit_event:
            await self._emit_tool_call_event(
                tool=tool, args=args, call_id=call_id
            )

    async def _emit_tool_call_event(
        self, *, tool: str, args: dict[str, Any], call_id: str
    ) -> None:
        if not call_id or call_id in self._tool_call_event_ids:
            return
        message_id = self._tool_call_message_ids.get(call_id)
        payload = {
            "tool": tool,
            "args": args,
            "tool_call_id": call_id,
            "step": self._current_step,
            "message_id": message_id,
        }
        await self._emit(EVENT_TOOL_CALL, payload)
        self._tool_call_event_ids.add(call_id)
        # 工具过程暂态帧；durable 的 tool.call 边界事件仍照常落库。
        self.ctx.publish_transient(
            EVENT_TOOL_CALL,
            phase="tool",
            payload=payload,
            attempt_id=self._tool_call_attempts.get(call_id),
            message_id=message_id,
        )

    # ── 事件消费 ────────────────────────────────────────────────────

    async def _handle_event(self, event: Mapping[str, Any]) -> None:
        etype = str(event.get("type") or "")
        if etype == "thinking":
            await self._on_thinking(str(event.get("text") or ""))
        elif etype == "narration_delta":
            await self._on_narration_delta(str(event.get("text") or ""))
        elif etype == "narration":
            await self._on_narration(str(event.get("text") or ""))
        elif etype == "step_start":
            await self._on_step_start(event)
        elif etype == "step_end":
            await self._on_step_end(event)
        elif etype == "plan":
            plan = event.get("plan")
            if isinstance(plan, dict):
                self._plan = plan
                # 2.6：计划只读快照在运行中即可经 snapshot 读（artifact），
                # 与事件并行持久化；同一 run 同一 plan 幂等更新，不建新类型。
                await self.ctx.record_plan_snapshot(plan)
                await self._emit(EVENT_ASSISTANT_PLAN, {"plan": plan})
        elif etype == "artifact":
            card_id = event.get("cardId")
            kind = event.get("kind")
            card_payload = event.get("payload")
            body: dict[str, Any] = {
                "cardId": card_id,
                "kind": kind,
                "payload": card_payload,
            }
            # 1.4：工具产物也落 agent_artifacts（同一 run/step 幂等）；只有形状
            # 可写的世界草案为 draft，其余持久化为 read_only。事件带服务端
            # artifact id/status/target 字段，客户端无需自行推算 adopted/stale。
            if (
                isinstance(card_id, str)
                and card_id
                and isinstance(kind, str)
                and kind
            ):
                artifact_call_id = str(
                    event.get("tool_call_id") or event.get("stepId") or ""
                )
                artifact = await self.ctx.record_tool_artifact(
                    card_id=card_id,
                    kind=kind,
                    payload=card_payload if isinstance(card_payload, Mapping) else {},
                    message_id=self._tool_call_message_ids.get(artifact_call_id),
                )
                if artifact is not None:
                    body.update(
                        artifact_service.artifact_event_payload(
                            artifact, card_id=card_id
                        )
                    )
            await self._emit(EVENT_TOOL_ARTIFACT, body)
        elif etype == "error":
            message = str(event.get("message") or "模型调用失败")
            self._error_message = message
            self._error_type = str(event.get("errorType") or "ModelError")
            await self._emit(
                EVENT_ASSISTANT_ERROR,
                {"message": message, "error_type": self._error_type},
            )
        elif etype in ("gate", "gate_result", "permission_required"):
            await self._emit(
                EVENT_ASSISTANT_GATE,
                {"gate_event": dict(event)},
            )
        elif etype == "run_end":
            plan = event.get("plan")
            if isinstance(plan, dict):
                self._plan = plan
        # run_start / 其它旧事件不重复落新事件。

    async def _on_thinking(self, text: str) -> None:
        if not text:
            return
        attempt_id = self._attempt_id
        offset = len(self._attempt_reasoning) if attempt_id is not None else 0
        last = self._process_items[-1] if self._process_items else None
        if last is not None and last.get("kind") == "thinking":
            last["text"] = str(last.get("text") or "") + text
        else:
            ordinal = len(self._process_items)
            last = {
                "nodeId": f"{self.ctx.run_id}:process:{ordinal}",
                "orderKey": f"{ordinal:06d}",
                "kind": "thinking",
                "text": text,
            }
            self._process_items.append(last)
        attempts_payload: dict[str, Any] = {
            "text": text,
            "nodeId": last["nodeId"],
            "orderKey": last["orderKey"],
        }
        if attempt_id is not None:
            attempts_payload["attempt_id"] = attempt_id
        # 暂态流：只走进程内 bus，不写 durable events、不占 session_seq。
        self.ctx.publish_transient(
            EVENT_ASSISTANT_THINKING,
            phase="thinking",
            payload=attempts_payload,
            attempt_id=attempt_id,
            offset=offset,
        )
        if self._attempt_id is not None:
            self._attempt_reasoning += text

    def _apply_delivered_text(self, text: str) -> None:
        if not text:
            return
        current = self._attempt_text
        if not current or text.startswith(current):
            self._attempt_text = text
        elif current.endswith(text) or text in current:
            return
        else:
            separator = "" if current.endswith("\n") else "\n"
            self._attempt_text = current + separator + text

    async def _on_narration_delta(self, text: str) -> None:
        if not text:
            return
        attempt_id = self._attempt_id
        offset = len(self._attempt_text) if attempt_id is not None else 0
        payload: dict[str, Any] = {"text": text}
        if attempt_id is not None:
            payload["attempt_id"] = attempt_id
        # 暂态流：只走进程内 bus，不写 durable events、不占 session_seq。
        self.ctx.publish_transient(
            EVENT_ASSISTANT_TEXT_DELTA,
            phase="text",
            payload=payload,
            attempt_id=attempt_id,
            offset=offset,
        )
        if self._attempt_id is not None:
            self._attempt_text += text
            await self._flush_attempt_if_due()

    async def _on_narration(self, text: str) -> None:
        if text:
            self._reply_parts.append(text)
            self._append_process_text(text)
        payload: dict[str, Any] = {"text": text}
        if self._attempt_id is not None:
            payload["attempt_id"] = self._attempt_id
        await self._emit(EVENT_ASSISTANT_TEXT, payload)
        if self._attempt_id is not None:
            self._apply_delivered_text(text)
            await self._flush_attempt_if_due(force=True)

    def _append_process_text(self, text: str) -> None:
        """把已交付旁白按发生顺序记入过程时间线。

        thinking/tool 节点原本只有两类；旁白只在最终消息 content 里聚合，
        会造成「思考/工具」与「旁白」展示顺序错位。这里追加 text 节点；同一
        次尝试内重复投递的同一段旁白只保留一份，连续多段按换行合并。
        收口写最终 payload 时再剥掉「最后一段正文」节点（它由 message.content
        原样承载，避免最终回答重复）。
        """
        cleaned = str(text or "").strip()
        if not cleaned:
            return
        last = self._process_items[-1] if self._process_items else None
        if last is not None and last.get("kind") == "text":
            previous = str(last.get("text") or "").strip()
            if previous == cleaned or previous.endswith(cleaned):
                return
            last["text"] = f"{previous}\n{cleaned}" if previous else cleaned
            return
        ordinal = len(self._process_items)
        self._process_items.append(
            {
                "nodeId": f"{self.ctx.run_id}:process:{ordinal}",
                "orderKey": f"{ordinal:06d}",
                "kind": "text",
                "text": cleaned,
            }
        )

    async def _on_step_start(self, event: Mapping[str, Any]) -> None:
        tool = str(event.get("tool") or "")
        step_id = str(event.get("stepId") or "")
        call_id = str(event.get("tool_call_id") or step_id)
        args = event.get("args") if isinstance(event.get("args"), dict) else {}
        if call_id and call_id not in self._tool_call_message_ids:
            await self._ensure_tool_intent(
                tool=tool,
                args=args,
                call_id=call_id,
            )
        elif call_id:
            # 审批等待前已落 tool-call message；门放行后才发执行意图事件。
            await self._emit_tool_call_event(
                tool=tool, args=args, call_id=call_id
            )
        ordinal = len(self._process_items)
        item: dict[str, Any] = {
            "nodeId": f"{self.ctx.run_id}:process:{ordinal}",
            "orderKey": f"{ordinal:06d}",
            "kind": "tool",
            "stepId": step_id,
            "tool": tool,
            "running": True,
        }
        label = str(event.get("label") or "")
        if label:
            item["label"] = label[:80]
        self._process_items.append(item)
        await self._emit(
            EVENT_TOOL_STEP_STARTED,
            {
                "nodeId": item["nodeId"],
                "orderKey": item["orderKey"],
                "stepId": step_id,
                "tool": tool,
                "label": label,
                "domain": event.get("domain"),
                "tool_call_id": call_id,
            },
        )
        self.ctx.publish_transient(
            EVENT_TOOL_STEP_STARTED,
            phase="tool",
            payload={
                "nodeId": item["nodeId"],
                "orderKey": item["orderKey"],
                "stepId": step_id,
                "tool": tool,
                "label": label,
                "domain": event.get("domain"),
                "tool_call_id": call_id,
                "message_id": self._tool_call_message_ids.get(call_id),
            },
            attempt_id=self._tool_call_attempts.get(call_id),
            message_id=self._tool_call_message_ids.get(call_id),
        )

    async def _on_step_end(self, event: Mapping[str, Any]) -> None:
        tool = str(event.get("tool") or "")
        step_id = str(event.get("stepId") or "")
        call_id = str(event.get("tool_call_id") or step_id)
        args = event.get("args") if isinstance(event.get("args"), dict) else {}
        note = str(event.get("resultNote") or "")
        if call_id and call_id not in self._tool_call_message_ids:
            await self._ensure_tool_intent(tool=tool, args=args, call_id=call_id)
        receipt_id = str(event.get("receipt_message_id") or "")
        ref_id: str | None = None
        if call_id and receipt_id and bool(event.get("ok")):
            # 2.5：runtime 写工具在同一事务里已把 tool_result 回执落库（连接
            # effect.receipt_message_id），这里沿用其 id，不能再追加重复消息。
            ref_id = receipt_id
        elif call_id:
            ref = await self.ctx.append_message(
                role="tool",
                kind="tool_result",
                content=note,
                payload_json={
                    "tool": tool,
                    "args": args,
                    "ok": bool(event.get("ok")),
                    "stepId": step_id,
                    "domain": event.get("domain"),
                    "run_id": self.ctx.run_id,
                },
                status="done",
                attempt_id=self._tool_call_attempts.get(call_id),
                tool_call_id=call_id,
            )
            ref_id = ref.id
        # 过程轨迹（与 router._consume 的 process 形状一致）
        item = next(
            (
                it
                for it in self._process_items
                if it.get("kind") == "tool" and it.get("stepId") == step_id
            ),
            None,
        )
        if item is None:
            ordinal = len(self._process_items)
            item = {
                "nodeId": f"{self.ctx.run_id}:process:{ordinal}",
                "orderKey": f"{ordinal:06d}",
                "kind": "tool",
                "stepId": step_id,
                "tool": tool,
                "running": False,
            }
            self._process_items.append(item)
        item["running"] = False
        item["note"] = note
        try:
            from assistant.tools import _clip

            if args:
                item["args"] = _clip(json.dumps(args, ensure_ascii=False), 600)
        except Exception:  # noqa: BLE001 - 预览失败不影响落库
            pass
        if "ok" in event:
            item["ok"] = bool(event.get("ok"))
        if event.get("apiCalls"):
            item["apiCalls"] = event["apiCalls"]
        await self._emit(
            EVENT_TOOL_STEP_FINISHED,
            {
                "nodeId": item.get("nodeId"),
                "orderKey": item.get("orderKey"),
                "stepId": step_id,
                "tool": tool,
                "resultNote": note,
                "ok": event.get("ok"),
                "args": args,
                "step": self._current_step,
                "domain": event.get("domain"),
                "apiCalls": event.get("apiCalls"),
                "tool_call_id": call_id,
                "message_id": ref_id,
            },
        )
        clipped_note = note[:2000]
        self.ctx.publish_transient(
            EVENT_TOOL_STEP_FINISHED,
            phase="tool",
            payload={
                "nodeId": item.get("nodeId"),
                "orderKey": item.get("orderKey"),
                "stepId": step_id,
                "tool": tool,
                "resultNote": clipped_note,
                "note_truncated": len(note) > len(clipped_note),
                "ok": event.get("ok"),
                "args": args,
                "step": self._current_step,
                "domain": event.get("domain"),
                "apiCalls": event.get("apiCalls"),
                "tool_call_id": call_id,
                "message_id": ref_id,
            },
            attempt_id=self._tool_call_attempts.get(call_id),
            message_id=ref_id,
        )
        self._publish_tool_effect(
            tool=tool,
            args=args,
            note=note,
            ok=bool(event.get("ok")),
            call_id=call_id,
            message_id=ref_id,
        )
        self._clear_tool_runtime_context()

    def _publish_tool_effect(
        self,
        *,
        tool: str,
        args: dict[str, Any],
        note: str,
        ok: bool,
        call_id: str,
        message_id: str | None,
    ) -> None:
        """成功工具步的 UI/数据域 effect → transient（不落库，不占 durable seq）。

        旧 router ``_consume`` 在 step_end 里按 tool 元数据发 navigate/focus_field
        即时 effect 与 refresh 批量 effect。新 runtime 没有 step_end 事件消费者
        发这类 effect：这里统一发 transient ``assistant.effect``。已在 runtime
        write-effect 写链里的工具由 durable ``write.effect`` 负责刷新，不重复发；
        未接 write-effect adapter 的 effect 工具（如 hard-floor archive/add_*）仍
        靠本瞬态帧给前端反馈。
        """
        if not ok or not tool or tool in _RUNTIME_EFFECT_WRITE_TOOLS:
            return
        tool_meta = get_tool(tool)
        if tool_meta is None:
            return
        effect_domain = str(getattr(tool_meta, "effect_domain", "") or "")
        if not effect_domain:
            return
        action = str(getattr(tool_meta, "effect_action", "") or "refresh")
        effect: dict[str, Any] = {
            "action": action,
            "domain": effect_domain,
            "description": str(note or "")[:120],
        }
        target_key = str(getattr(tool_meta, "effect_target_from", "") or "")
        if target_key and isinstance(args, dict):
            effect["target"] = str(args.get(target_key) or "")
        self.ctx.publish_transient(
            EVENT_ASSISTANT_EFFECT,
            phase="tool",
            payload=effect,
            attempt_id=self._tool_call_attempts.get(call_id),
            message_id=message_id,
        )

    async def _on_usage(self, tokens_in: int, tokens_out: int) -> None:
        try:
            ti, to = int(tokens_in or 0), int(tokens_out or 0)
        except (TypeError, ValueError):
            return
        self._total_tokens_in += ti
        self._total_tokens_out += to
        # 2.7：主循环（native/text）与自动 compact 的 token 用量计入本 run 预算；
        # 工具内部/摘要等经 ai_client sink 计入，两条来源互斥不重复。
        self._budget.record(ti, to)
        if self._attempt_id is not None:
            self._attempt_tokens_in += ti
            self._attempt_tokens_out += to
        if self._attempt_request_id is not None:
            self._attempt_request_tokens_in += ti
            self._attempt_request_tokens_out += to

    def _policy_context(self):
        """本次 run 的不可变策略上下文：只读 claim 时的 run.policy_snapshot。"""
        return policy_context_for_run(
            user_id=self.ctx.user_id,
            novel_id=self.ctx.novel_id,
            thread=self.ctx.thread_key,
            run_id=self.ctx.run_id,
            snapshot=self.ctx.policy_snapshot,
        )

    def _policy_gate_event(
        self, decision: PolicyDecision, tool_name: str
    ) -> dict[str, Any]:
        event: dict[str, Any] = {
            "type": "gate",
            "outcome": decision.outcome.value,
            "approved": False,
            "tool": tool_name,
            "reason": decision.reason,
            "effect": decision.effect.value if decision.effect is not None else None,
            "feature": decision.feature,
            "missing_features": list(decision.missing_features),
            "tier_required": decision.tier_required,
            "approval": decision.approval.value,
            "human_only": decision.human_only,
            "refusal": _policy_refusal(
                decision, tool_name, str(self.ctx.thread_key or "")
            ),
        }
        if decision.outcome is PolicyOutcome.APPROVAL_REQUIRED:
            event["policy_reason"] = decision.reason
            event["approval_required"] = True
        return event

    async def _prepare_approval_inputs(
        self, tool_name: str, args: dict[str, Any]
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """构造人话 preview + 目标实体版本集合（2.3）。

        授权卡前先走工具注册表的参数 schema 校验（``validate_args``）——与
        AgentLoop 的契约校验同源；schema 不过／preview_builder 的写链校验抛
        ``PreviewRejected`` 时统一上抛，由 gate 回喂人话且不创建 pending
        approval。字段级写的 preview_builder 再按真实写链构造字段前后对比；
        全部注册写工具都有 preview_builder；builder 缺失/读现值失败时仍由
        write_gate._preview 人话摘要兜底。
        """
        tool = get_tool(tool_name)
        if tool is None:
            raise PreviewRejected("这个工具现在不可用，这一步没有执行。")
        args, violations = prepare_tool_args(tool, args)
        if violations:
            raise PreviewRejected(format_arg_error(tool, violations))
        async with self.ctx.worker.session_factory() as db:
            project = await db.get(Novel, self.ctx.novel_id)
            targets = await _target_versions_for_approval(
                db,
                novel_id=self.ctx.novel_id,
                tool_name=tool_name,
                args=args,
                user_id=self.ctx.user_id,
            )
        fallback = write_gate._preview(tool_name, args)
        preview: dict[str, Any] = fallback
        builder = getattr(tool, "preview_builder", None)
        if builder is not None:
            try:
                built = builder(args, project)
                if inspect.isawaitable(built):
                    built = await built
                if isinstance(built, dict) and built:
                    preview = built
            except PreviewRejected:
                raise
            except Exception:  # noqa: BLE001 - preview 增强失败回落基础预览
                preview = fallback
        return preview, targets

    def _approval_gate_event(
        self,
        decision: PolicyDecision,
        tool_name: str,
        approval: Any,
        *,
        message_id: str,
        tool_call_id: str,
    ) -> dict[str, Any]:
        event = self._policy_gate_event(decision, tool_name)
        event.update(
            {
                "reason": "approval_pending",
                "policy_reason": decision.reason,
                "approval_required": True,
                "approved": False,
                "outcome": PolicyOutcome.APPROVAL_REQUIRED.value,
                "approval_id": approval.id,
                "approval_status": approval.status,
                "status": approval.status,
                "run_id": self.ctx.run_id,
                "tool_call_id": tool_call_id,
                "message_id": message_id,
                "expires_at": _iso_or_none(approval.expires_at),
                "args_hash": approval.args_hash,
                "preview_hash": approval.preview_hash,
                "binding_hash": approval.binding_hash,
                "tool_policy_hash": approval.tool_policy_hash,
                "human_only": bool(approval.human_only),
                "refusal": "这一步需要授权，批准后才会执行。",
            }
        )
        try:
            if approval.preview_json:
                event["preview"] = json.loads(approval.preview_json)
        except (TypeError, ValueError):
            pass
        try:
            if approval.target_versions_json:
                event["target_versions"] = json.loads(
                    approval.target_versions_json
                )
        except (TypeError, ValueError):
            pass
        return event

    @staticmethod
    def _approval_result_event(
        *,
        approved: bool,
        approval_id: str,
        status: str,
        tool_name: str,
        tool_call_id: str,
        refusal: str | None = None,
    ) -> dict[str, Any]:
        event: dict[str, Any] = {
            "type": "gate_result",
            "approved": approved,
            "approval_id": approval_id,
            "approval_status": status,
            "status": status,
            "tool": tool_name,
            "tool_call_id": tool_call_id,
            "reason": "approval_approved" if approved else "approval_not_executed",
        }
        if refusal is not None:
            event["refusal"] = refusal
        return event

    async def _wait_for_approval(self, approval_id: str) -> Any:
        """在内存中等待审批终态：hub 唤醒 + 有界轮询兜底（不漏通知/进程内竞态）。"""
        hub = approval_hub.get_approval_hub()
        event = hub.register(approval_id)
        try:
            while True:
                event.clear()
                row = await self.ctx.read_approval_for_wait(approval_id)
                if row is None or row.status != approval_service.STATUS_PENDING:
                    return row
                if self.ctx.cancel_event.is_set():
                    return None
                now = self.ctx.worker._now()
                if row.expires_at is not None and now >= row.expires_at:
                    await self.ctx.expire_overdue_waiting_approvals()
                    continue
                wait_for = float(
                    self.executor.approval_poll_interval_seconds
                )
                if row.expires_at is not None:
                    remaining = (row.expires_at - now).total_seconds()
                    if remaining <= 0:
                        continue
                    wait_for = min(wait_for, remaining)
                try:
                    await asyncio.wait_for(event.wait(), timeout=max(0.001, wait_for))
                except TimeoutError:
                    pass
        finally:
            hub.unregister(approval_id, event)

    async def _persist_denied_tool_result(
        self,
        *,
        tool_name: str,
        args: dict[str, Any],
        tool_call_id: str,
        refusal: str,
    ) -> None:
        """未执行（拒绝/过期/取消/失效）也补配对 tool 结果消息，保持转写完整。"""
        if not tool_call_id or tool_call_id not in self._tool_call_message_ids:
            return
        await self.ctx.append_message(
            role="tool",
            kind="tool_result",
            content=refusal,
            payload_json={
                "tool": tool_name,
                "args": args,
                "ok": False,
                "denied": True,
                "run_id": self.ctx.run_id,
            },
            status="done",
            attempt_id=self._tool_call_attempts.get(tool_call_id),
            tool_call_id=tool_call_id,
        )

    async def _gate_fn(
        self,
        tool_name: str,
        args: dict[str, Any],
        tool_call_id: str | None = None,
    ):
        """新 runtime 的统一策略门（c-agent-policy-approval 1.2）。

        每个工具调用都经 PolicyEngine：未知工具/空 thread/域外/缺 feature 均
        fail-closed；读工具只要声明了 feature 也照样检查（不再按 kind 提前放行）。
        放行时不 yield；拒绝/升级时 yield ``gate`` 事件。``approval_required``
        时创建 pending runtime approval、把 run 置 waiting_approval（保留
        lease，heartbeat 继续续租），在内存中等待作者决定，之后按
        approved 复核并只执行这一步 / denied、expired、cancelled、superseded
        不执行并回喂非诊断性“这一步没有执行”。
        """
        decision = evaluate_tool_policy(self._policy_context(), tool_name, args)
        if decision.allowed:
            return
        if decision.outcome is not PolicyOutcome.APPROVAL_REQUIRED:
            yield self._policy_gate_event(decision, tool_name)
            return
        if not tool_call_id:
            # 没有可用 tool-call 归属时不伪造消息/审批：fail-closed 拒绝。
            event = self._policy_gate_event(decision, tool_name)
            event["reason"] = "approval_unavailable"
            event["refusal"] = "这一步没有执行。"
            yield event
            return

        try:
            preview, target_versions = await self._prepare_approval_inputs(
                tool_name, args
            )
        except PreviewRejected as exc:
            # 2.3：参数不合法/写链预览拒绝不弹卡，回喂可操作拒绝语。
            yield {
                "type": "gate_result",
                "approved": False,
                "outcome": PolicyOutcome.APPROVAL_REQUIRED.value,
                "reason": "preview_rejected",
                "tool": tool_name,
                "tool_call_id": tool_call_id,
                "refusal": str(exc),
            }
            return

        await self._ensure_tool_intent(
            tool=tool_name,
            args=args,
            call_id=tool_call_id,
            emit_event=False,
        )
        message_id = self._tool_call_message_ids.get(tool_call_id)
        if not message_id:
            yield {
                "type": "gate_result",
                "approved": False,
                "outcome": PolicyOutcome.APPROVAL_REQUIRED.value,
                "reason": "approval_unavailable",
                "tool": tool_name,
                "tool_call_id": tool_call_id,
                "refusal": "这一步没有执行。",
            }
            return

        def _binding_for(expires_at: datetime) -> approval_service.ApprovalBinding:
            spec = DEFAULT_POLICY_ENGINE.specs.get(tool_name)
            policy_hash = spec.tool_policy_hash if spec is not None else ""
            return approval_service.build_binding(
                tool_name=tool_name,
                tool_policy_hash=policy_hash,
                expires_at=expires_at,
                args=args,
                preview=preview,
                target_versions=target_versions,
                tool_call_id=tool_call_id,
                human_only=decision.human_only,
            )

        now = self.ctx.worker._now()
        binding = _binding_for(
            now + timedelta(seconds=self.executor.approval_ttl_seconds)
        )
        approval = await self.ctx.enter_approval_wait(
            binding=binding,
            message_id=message_id,
            tool_name=tool_name,
            tool_call_id=tool_call_id,
        )
        approval_id = approval.id
        yield self._approval_gate_event(
            decision,
            tool_name,
            approval,
            message_id=message_id,
            tool_call_id=tool_call_id,
        )

        while True:
            row = await self._wait_for_approval(approval_id)
            if row is None:
                await self.ctx.resume_after_approval()
                refusal = "这一步没有执行"
                await self._persist_denied_tool_result(
                    tool_name=tool_name,
                    args=args,
                    tool_call_id=tool_call_id,
                    refusal=refusal,
                )
                yield self._approval_result_event(
                    approved=False,
                    approval_id=approval_id,
                    status="cancelled",
                    tool_name=tool_name,
                    tool_call_id=tool_call_id,
                    refusal=refusal,
                )
                return

            if row.status == approval_service.STATUS_APPROVED:
                now = self.ctx.worker._now()
                try:
                    preview, target_versions = await self._prepare_approval_inputs(
                        tool_name, args
                    )
                except PreviewRejected:
                    await self.ctx.resume_after_approval()
                    refusal = "这一步没有执行"
                    await self._persist_denied_tool_result(
                        tool_name=tool_name,
                        args=args,
                        tool_call_id=tool_call_id,
                        refusal=refusal,
                    )
                    yield self._approval_result_event(
                        approved=False,
                        approval_id=approval_id,
                        status="expired",
                        tool_name=tool_name,
                        tool_call_id=tool_call_id,
                        refusal=refusal,
                    )
                    return
                fresh_binding = _binding_for(
                    now + timedelta(seconds=self.executor.approval_ttl_seconds)
                )
                check = await self.ctx.validate_waiting_approval(
                    approval_id, binding=fresh_binding
                )
                if check.allowed:
                    await self.ctx.resume_after_approval()
                    yield self._approval_result_event(
                        approved=True,
                        approval_id=approval_id,
                        status="approved",
                        tool_name=tool_name,
                        tool_call_id=tool_call_id,
                    )
                    return
                replacement = check.replacement
                if replacement is not None and replacement.status in (
                    "pending",
                    "approved",
                ):
                    approval_id = replacement.id
                    if replacement.status == "pending":
                        yield self._approval_gate_event(
                            decision,
                            tool_name,
                            replacement,
                            message_id=message_id,
                            tool_call_id=tool_call_id,
                        )
                    continue
                await self.ctx.resume_after_approval()
                refusal = "这一步没有执行"
                await self._persist_denied_tool_result(
                    tool_name=tool_name,
                    args=args,
                    tool_call_id=tool_call_id,
                    refusal=refusal,
                )
                yield self._approval_result_event(
                    approved=False,
                    approval_id=approval_id,
                    status=check.outcome,
                    tool_name=tool_name,
                    tool_call_id=tool_call_id,
                    refusal=refusal,
                )
                return

            if row.status == approval_service.STATUS_SUPERSEDED:
                replacement_id = row.superseded_by_approval_id
                if replacement_id:
                    replacement = await self.ctx.read_approval_for_wait(
                        replacement_id
                    )
                    if replacement is not None and replacement.status in (
                        "pending",
                        "approved",
                    ):
                        approval_id = replacement.id
                        if replacement.status == "pending":
                            yield self._approval_gate_event(
                                decision,
                                tool_name,
                                replacement,
                                message_id=message_id,
                                tool_call_id=tool_call_id,
                            )
                        continue
                if not replacement_id:
                    # 批准命令按新参数复核失败会把旧卡 superseded（命令没有
                    # preview 数据，无法自行追加新卡）；gate 按当前写链重建绑定
                    # 补一张 pending 并继续等作者确认。
                    try:
                        preview, target_versions = (
                            await self._prepare_approval_inputs(tool_name, args)
                        )
                    except PreviewRejected:
                        pass
                    else:
                        now = self.ctx.worker._now()
                        replacement = await self.ctx.create_replacement_approval(
                            approval_id,
                            binding=_binding_for(
                                now
                                + timedelta(
                                    seconds=self.executor.approval_ttl_seconds
                                )
                            ),
                            message_id=message_id,
                            tool_name=tool_name,
                            tool_call_id=tool_call_id,
                        )
                        approval_id = replacement.id
                        yield self._approval_gate_event(
                            decision,
                            tool_name,
                            replacement,
                            message_id=message_id,
                            tool_call_id=tool_call_id,
                        )
                        continue

            # denied / expired / cancelled / superseded（无可用新卡）：不执行。
            await self.ctx.resume_after_approval()
            refusal = "这一步没有执行"
            await self._persist_denied_tool_result(
                tool_name=tool_name,
                args=args,
                tool_call_id=tool_call_id,
                refusal=refusal,
            )
            yield self._approval_result_event(
                approved=False,
                approval_id=approval_id,
                status=row.status,
                tool_name=tool_name,
                tool_call_id=tool_call_id,
                refusal=refusal,
            )
            return

    # ── 收口 ────────────────────────────────────────────────────────

    def _outcome(self) -> tuple[str, str | None, str | None]:
        if self._cancelled or self.ctx.cancel_event.is_set():
            return "cancelled", "user_stop", None
        if self._loop is not None and self._loop.result.interrupted:
            return "cancelled", "user_stop", None
        if self._checkpoint_phase is not None:
            failure = self._failure
            return (
                "failed",
                "checkpoint_failed",
                str(failure) if failure is not None else "checkpoint failed",
            )
        if self._error_message:
            return "failed", "upstream_error", self._error_message
        if self._failure is not None:
            return (
                "failed",
                "executor_error",
                f"{type(self._failure).__name__}: {self._failure}",
            )
        if self._budget_stop is not None:
            # 预算触顶是非成功终态（优先于 completed；取消/failed/checkpoint 已在
            # 前面判定，因此与取消同时发生时只有 cancelled 一个终态）。
            return "budget_exhausted", "budget_exhausted", None
        return "completed", None, None

    def _content(self) -> str:
        content = "\n".join(part for part in self._reply_parts if part)
        if not content:
            content = self._attempt_text or self._last_attempt_text
        if not content and self._loop is not None:
            content = str(self._loop.result.final_reply or "")
        return content

    async def _finish(self) -> RunExecutionResult:
        # 2.7：收口前先把最后的用量增量落成 run.usage（可审计/可恢复）；若最后
        # 一步的模型调用刚好把预算用满（没有下一次可拦截的调用），也按触顶收口。
        try:
            await self._flush_budget_usage()
        except (LeaseLostError, WorkerCommitRejectedError):
            raise
        except Exception as exc:  # noqa: BLE001 - 收口写失败不得伪报完成
            return RunExecutionResult(
                outcome="failed",
                status_reason="settlement_failed",
                error=f"{type(exc).__name__}: {exc}",
            )
        outcome, reason, error = self._outcome()
        if outcome == "completed" and self._budget_stop is None:
            status = self._budget.status()
            if status.exhausted:
                self._budget_stop = status
                outcome, reason, error = self._outcome()
        content = self._content()
        loop = self._loop
        # 2.6：计划快照只读、不续跑。run 终态前把残留 active 降级为未完成
        # （失败为 failed），完成项不丢；即使没有正文/不追加终态消息，也保留
        # artifact 供 snapshot/重启回看。
        plan: dict[str, Any] | None = self._plan
        if plan is None and loop is not None:
            loop_plan = getattr(loop.result, "plan", None)
            if isinstance(loop_plan, dict):
                plan = loop_plan
        if isinstance(plan, dict):
            plan = finalize_plan_for_terminal(plan)
            self._plan = plan
        else:
            plan = None
        if outcome != "completed":
            for item in self._process_items:
                if item.get("kind") == "tool" and item.get("running"):
                    item["running"] = False
                    item["interrupted"] = True
        usage_payload: dict[str, Any] = {
            "tokens_in": self._budget.tokens_in,
            "tokens_out": self._budget.tokens_out,
        }
        if self._budget.cost is not None:
            usage_payload["cost"] = self._budget.cost
        payload: dict[str, Any] = {
            "run_id": self.ctx.run_id,
            "steps": loop.result.steps if loop is not None else 0,
            "tool_calls": loop.result.tool_calls if loop is not None else 0,
            "degraded": bool(loop.result.degraded) if loop is not None else False,
            "usage": usage_payload,
        }
        # 最后一段正文就是最终回答本身，由 message.content 承载；连续 trailing
        # text 节点在收口时剥掉，中间轮次的 text 节点保留给前端按真实顺序展示。
        process_items = list(self._process_items)
        while process_items and process_items[-1].get("kind") == "text":
            process_items.pop()
        if process_items:
            payload["process"] = process_items
        if plan is not None:
            payload["plan"] = plan
        if self._attempt_reasoning or self._last_attempt_reasoning:
            payload["reasoning_content"] = (
                self._attempt_reasoning or self._last_attempt_reasoning
            )
        if outcome != "completed":
            payload["incomplete"] = True
            payload["partial"] = True
            payload["status_reason"] = reason
            if error:
                payload["error"] = error
        if outcome == "budget_exhausted" and self._budget_stop is not None:
            payload["budget_trigger"] = self._budget_stop.trigger
        # c-agent-client-sync 2.3：durable assistant message 自描述 requestId/inboxId，
        # 供 reload snapshot 时把 request→run→assistantMessageId 重新连起来（仅新增字段）。
        if self._request_id:
            payload["request_id"] = self._request_id
        if self.ctx.inbox_id:
            payload["inbox_id"] = self.ctx.inbox_id
        message_ref = None
        try:
            # 模型调用一开始就超时/断网时没有任何正文 content；仍落一条 durable
            # 未完成 assistant 消息，否则前端只能靠 live lastTerminal 显示失败卡，
            # 随后的 merge snapshot 清空 lastTerminal → 错误提示闪一下就消失。
            persist_failed_notice = outcome == "failed" and reason == "upstream_error"
            if content or outcome == "completed" or persist_failed_notice:
                message_ref = await self.ctx.append_message(
                    role="assistant",
                    kind="text",
                    content=content,
                    payload_json=payload,
                    status="done" if outcome == "completed" else outcome,
                    attempt_id=self._attempt_id,
                )
                await self._settle_active_attempt(
                    "done" if outcome == "completed" else outcome,
                    message_id=message_ref.id,
                )
                message_payload: dict[str, Any] = {
                    "message_id": message_ref.id,
                    "seq": message_ref.seq,
                    "role": "assistant",
                    "kind": "text",
                    "status": "done" if outcome == "completed" else outcome,
                    "complete": outcome == "completed",
                    # durable 正文的完整 payload（process/reasoning_content 等）随
                    # message 事件下发：前端即时合并后，思考/工具过程卡与刷新后的
                    # snapshot 一致，不用等下一次重载才出现。
                    "payload": payload,
                }
                # 2.3：带稳定 requestId/inboxId，客户端可在不依赖 snapshot 的情况下
                # 把暂态 echo 与 durable assistant message 关联起来（仅新增字段）。
                if self._request_id:
                    message_payload["request_id"] = self._request_id
                if self.ctx.inbox_id:
                    message_payload["inbox_id"] = self.ctx.inbox_id
                await self._emit(EVENT_ASSISTANT_MESSAGE, message_payload)
            else:
                await self._settle_active_attempt(outcome)
            if plan is not None:
                await self.ctx.record_plan_snapshot(
                    plan,
                    message_id=(message_ref.id if message_ref is not None else None),
                )
        except (LeaseLostError, WorkerCommitRejectedError):
            raise
        except Exception as exc:  # noqa: BLE001 - 收口写失败不得伪报完成
            return RunExecutionResult(
                outcome="failed",
                status_reason="settlement_failed",
                error=f"{type(exc).__name__}: {exc}",
            )
        # 2.7：用量已按增量写进 run.usage 事件（含工具内部/compact），这里不再
        # 通过 result.usage 让 worker 重复追加一条总用量事件。
        return RunExecutionResult(
            outcome=outcome,
            status_reason=reason,
            error=error,
            budget_trigger=(
                self._budget_stop.trigger
                if outcome == "budget_exhausted" and self._budget_stop is not None
                else None
            ),
        )


__all__ = [
    "EVENT_ASSISTANT_ATTEMPT_SETTLED",
    "EVENT_ASSISTANT_ATTEMPT_STARTED",
    "EVENT_ASSISTANT_EFFECT",
    "EVENT_ASSISTANT_ERROR",
    "EVENT_ASSISTANT_GATE",
    "EVENT_ASSISTANT_MESSAGE",
    "EVENT_ASSISTANT_PLAN",
    "EVENT_ASSISTANT_TEXT",
    "EVENT_ASSISTANT_TEXT_DELTA",
    "EVENT_ASSISTANT_THINKING",
    "EVENT_RUN_STEP",
    "EVENT_TOOL_ARTIFACT",
    "EVENT_TOOL_CALL",
    "EVENT_TOOL_STEP_FINISHED",
    "EVENT_TOOL_STEP_STARTED",
    "AgentLoopExecutor",
    "build_transcript_from_messages",
]
