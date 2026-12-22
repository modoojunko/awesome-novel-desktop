"""AgentLoop——文本协议动作循环（c-writing-agent 批A 1.5）。

单进程内、request-scoped 的 async 生成器，挂在 SSE generator 里（判例
write/router.py `_stream_chapter` 多阶段编排；多模型调用链判例
story/character_agent.py:261）。不进 job_runner——全局单飞槽会被 8 步循环占死。

每步：模型流式产出（thinking 实时透传、正文增量静默攒全量）→ parse_action →
  final：叙述收口；
  tool：emit step_start→执行→step_end（结果摘要）→观察写回转写；
  degraded：纠错重试一次，仍败则降级纯 chat 收口（degraded 记入结果）。

护栏：回合墙钟（默认 1800s，env 可覆盖）＋作家停止钮——SHALL NOT 设步数/工具次数上限（boss 拍板 2026-11-15，coding agent 口径）；单步 first_content_timeout=90s
（env fail-soft，判例 write/router.py:43-53）。压缩由 executor（v2 runtime）在
pre_model/context-overflow hook 走 agent_compaction_service；loop 只保留
context-overflow 错误识别与 hook 转发。转写即状态：step/tool_result 由调用方逐步
落库，崩溃留下完整轨迹。
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import os
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from ai_client import (
    AIThinkingTimeoutError,
    AITimeoutError,
    ToolsUnsupportedError,
    api_calls_begin,
    api_calls_drain,
)
from api_configs.model_limits import DEFAULT_MODEL_OUTPUT_TOKENS
from assistant import compact as compact_mod
from assistant.actions import (
    ACT_SENTINEL,
    Action,
    dsml_history_text,
    parse_action,
    protocol_shape_at,
    stream_slice,
)
from assistant.context import build_outbound_window
from assistant.scopes import (
    out_of_scope_guidance,
    tools_for_thread,
)
from assistant.tool_call_salvage import (
    looks_like_text_tool_syntax,
    looks_like_unparsed_tool_call,
    salvage_tool_calls,
)
from assistant.tool_contracts import (
    format_arg_error,
    prepare_tool_args,
    validate_result,
)
from assistant.tools import TOOL_REGISTRY, ToolContext, ToolResult, get_tool, run_tool

# 停止/打断的收口话术（openworker 同款语义：已产出保留，随时可以继续）
_CANCEL_NOTICE = "好，先停在这里。已产出的内容都保留着，想继续随时说。"

logger = logging.getLogger(__name__)

# 同一工具连续坏参数的最大容忍次数（含首次）；超过即错误收口，不无限循环。
ARG_RETRY_LIMIT = 2
# 单 run 参数错误总预算：模型换工具继续试也会被总闸拦住（防止 2×N 工具循环）。
ARG_ERROR_BUDGET = int(os.environ.get("ASSISTANT_ARG_ERROR_BUDGET") or 6)


# env fail-soft（write/router.py:43-53 同款）
def _env_float(name: str, default: float) -> float:
    try:
        raw = os.environ.get(name)
        return float(raw) if raw else default
    except (TypeError, ValueError):
        return default


def _env_int(name: str, default: int) -> int:
    try:
        raw = os.environ.get(name)
        return int(raw) if raw else default
    except (TypeError, ValueError):
        return default


WALL_CLOCK_SECONDS = _env_float("ASSISTANT_TURN_DEADLINE", 1800.0)
STEP_FIRST_CONTENT_TIMEOUT = _env_float("ASSISTANT_STEP_FIRST_CONTENT_TIMEOUT", 90.0)
# 单步输出上限：思考与动作 JSON 共用 max_tokens（c-agent-thinking-bubbles）。
# 默认与写正文同源 32K（ApiConfig.model_output_limits，未显式配置统一 32K）；
# 具体模型值由 router 经 AIClient.max_output_tokens 解析传入。
# env ASSISTANT_STEP_MAX_TOKENS 显式设置时优先（运维收紧口）。
STEP_MAX_TOKENS = _env_int("ASSISTANT_STEP_MAX_TOKENS", DEFAULT_MODEL_OUTPUT_TOKENS)


def resolve_step_max_tokens(client: Any) -> int:
    """助手单步输出上限（PR #1209）：env 显式覆盖 > 当前模型解析值 > 默认 32K。

    与写正文共用模型级输出上限（ApiConfig.model_output_limits）：模型选什么、
    上限配多少，助手对话同步生效；旧版固定 4096 会把带思考的长工具参数截断。
    """
    env_raw = (os.environ.get("ASSISTANT_STEP_MAX_TOKENS") or "").strip()
    if env_raw:
        try:
            env_value = int(env_raw)
        except ValueError:
            env_value = 0
        if env_value > 0:
            return env_value
    resolved = int(getattr(client, "max_output_tokens", 0) or 0)
    return resolved if resolved > 0 else STEP_MAX_TOKENS


_RETRY_NUDGE = (
    "刚才那步的格式坏了，重来一次。只写两段：一小段给作家看的话（可以为空），"
    "然后单独一行 ===ACT===，再跟一个 JSON 动作对象。"
    '要读设定就写 {"action": "tool", "tool": "read_settings", "args": {"area": "premise"}}；'
    '要收口就写 {"action": "final", "tool": "", "args": {}}。'
    "工具名按你原本要做的事选，别改成读设定；别用 DSML 或其它原生调用标记。"
)


def _stream_failure_text(exc: Exception) -> str:
    """模型流失败给模型/持久错误卡的统一可读文案（不吐空冒号）。"""
    if isinstance(exc, AIThinkingTimeoutError):
        return f"模型思考超时，还没有开始输出正文（{exc}）"
    if isinstance(exc, AITimeoutError):
        return f"模型接口没有及时响应（{exc}）"
    detail = str(exc).strip() or type(exc).__name__
    return f"模型调用失败：{detail}"

_PROTOCOL_FAIL_REPLY = "（刚才那一步没走通，我先停住。你再说一句，我重来。）"


def _step_note(summary: str, budget: int = 220) -> str:
    """工具步折叠行：摘要首行（标题/计数行）＋首个条目作区分位，放不下再按 220 裁。

    c-card-digest（2026-11-25）：摘要已改多行（候选逐条），折叠行不再硬切正文——
    硬切会把「候选二」切半，界面和会话存档都像是坏了。
    区分位（评审 P3）：多行摘要只留标题时，两次不同产出的 note 完全相同，前端
    回放去重会把它们并成「同样步骤 ×N」——带上一行开头即可区分。
    """
    lines = [ln.strip() for ln in str(summary or "").splitlines() if ln.strip()]
    if not lines:
        return ""
    note = " ".join(lines[0].split())
    if len(lines) > 1:
        first_item = " ".join(lines[1].split())
        if len(first_item) > 60:
            first_item = first_item[:59].rstrip() + "…"
        # 首行不以句读结尾就补空格：否则「正常 2 条」和「1. …」会粘成「2 条1.」
        sep = "" if note.endswith(("：", ":", "。", "！", "？", "；", "…")) else " "
        note = f"{note}{sep}{first_item}"
    if len(note) <= budget:
        return note
    return note[: budget - 1].rstrip() + "…"


def _text_fallback_transcript(
    rows: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """native 转写→文本协议形态（端点拒 tools 切兜底时用）。

    `build_outbound_window(native=False)` 只保留 user/assistant，role=tool 会被
    丢掉；prime 步或已执行工具步的结果必须转成文本协议熟悉的 `_tool` 元数据＋
    `[tool result]` 观察行，否则模型看不到结果、还可能重复调用。
    """
    results = {
        str(m.get("tool_call_id") or ""): str(m.get("content") or "")
        for m in rows
        if m.get("role") == "tool"
    }
    out: list[dict[str, Any]] = []
    for m in rows:
        role = m.get("role")
        if role == "tool":
            continue
        if role == "assistant" and m.get("tool_calls"):
            content = str(m.get("content") or "")
            for idx, tc in enumerate(m.get("tool_calls") or []):
                fn = tc.get("function") or {}
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                except (TypeError, ValueError):
                    args = {}
                if not isinstance(args, dict):
                    args = {}
                result = results.get(str(tc.get("id") or ""), "")
                out.append(
                    {
                        "role": "assistant",
                        "content": content if idx == 0 else "",
                        "_tool": {
                            "name": str(fn.get("name") or ""),
                            "args": args,
                            "result": _step_note(result),
                        },
                    }
                )
                out.append({"role": "user", "content": f"[tool result] {result}"})
            continue
        clean = {k: v for k, v in m.items() if k != "reasoning_content"}
        out.append(clean)
    return out


def _finalize_plan(plan: dict | None, failed: bool) -> dict | None:
    """收口安全网：残留「在做」按收口结果降级，避免计划永远卡在进行中。"""
    if not isinstance(plan, dict):
        return None
    items = [dict(x) for x in (plan.get("items") or []) if isinstance(x, dict)]
    for it in items:
        if it.get("status") == "active":
            it["status"] = "failed" if failed else "pending"
    return {**plan, "items": items}

_UNKNOWN_TOOL_FALLBACK = (
    "（我伸手去拿的工具不在我的工具箱里，这步作废。{reply}）"
)


@dataclass
class LoopConfig:
    wall_clock: float = WALL_CLOCK_SECONDS
    step_timeout: float = STEP_FIRST_CONTENT_TIMEOUT
    step_max_tokens: int = STEP_MAX_TOKENS
    model_alias: str = "haiku"  # resolve() 落到本书绑定模型（业务层不传字面模型名）
    # 思考覆盖（c-agent-thinking-bubbles）：None＝沿用 API 配置；dict＝显式按次
    # {"type": "enabled"} / {"type": "disabled"}（disabled 不搭车；enabled 未带
    # effort 时按模型配置强度补齐，见 c-agent-thinking-effort）
    thinking: dict[str, Any] | None = None
    # DeepSeek 当前日期标记（c-agent-latest-reminder）：非空＝当前外发窗口最后一条
    # user 前插 latest_reminder；不落库不进 compact。空＝不发（其它 vendor）。
    latest_reminder: str = ""


@dataclass
class LoopResult:
    final_reply: str = ""
    degraded: bool = False
    # 协同取消（c-agent-chat-memory 批8 停止/打断）：作家停止/新消息打断/断连
    # 触发 cancel_event 后，循环在最近检查点收口——已产出保留，收口话术见 _CANCEL_NOTICE
    interrupted: bool = False
    steps: int = 0
    tool_calls: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    error: str = ""
    # 工具轨迹（TraceFolded 数据源；只含真实发生的工具步）
    trace: list[dict] = field(default_factory=list)
    # 任务计划快照（c-agent-action-contract；update_plan 产物，随 run_end 下发）
    plan: dict | None = None


@dataclass
class LoopHooks:
    """可选 durability hooks（c-agent-runtime-sqlite 2.2/2.2a）。

    全部回调都是 awaitable，默认 None＝旧行为逐字节不变。executor 注入后，
    循环会在**模型请求前**／**顶层工具副作用前**／**下一个 step 前** await 对应
    回调；回调抛错即中止循环且不再调用模型/工具（fail-closed）。payload 只用于
    checkpoint 元数据，不写进模型上下文。
    """

    # 进入下一个 step（含 compact 判定前）：{"runId", "step", "harness"}
    next_step: Callable[[dict[str, Any]], Awaitable[None]] | None = None
    # 每次模型 chat_stream 请求前（含文本协议重试）：{"runId","step","attempt","harness"}
    pre_model: Callable[[dict[str, Any]], Awaitable[None]] | None = None
    # 顶层工具实际执行前（gate 放行后）：{"runId","step","tool","args","tool_call_id"}
    pre_tool: Callable[[dict[str, Any]], Awaitable[None]] | None = None
    # 识别 context-overflow 后由 executor 强制压缩/裁剪；返回 True 则 loop 重试
    # 当前步骤一次（executor 可原地替换 loop.transcript，loop 随后重建 messages）。
    context_overflow: Callable[[dict[str, Any]], Awaitable[bool]] | None = None


_CAPS_UNSET = object()


def resolve_harness(client: Any, *, caps: Any = _CAPS_UNSET) -> str:
    """native/text 双 harness 选择（与旧 __init__ 内联逻辑完全同源）。"""
    env = (os.environ.get("ASSISTANT_HARNESS") or "").strip().lower()
    if env in ("native", "text"):
        return env
    if caps is _CAPS_UNSET:
        caps_fn = getattr(client, "capabilities", None)
        caps = caps_fn() if callable(caps_fn) else None
    if caps is not None:
        return "native" if caps.native_tools else "text"
    supports = getattr(client, "supports_native_tools", None)
    return "native" if (supports and supports()) else "text"


class AgentLoop:
    """一次执行 = 一次 run() 迭代。事件经 async generator 逐个 yield（SSE 序列化在
    router）；终态（转写/compact/用量）落在实例属性上供调用方取用。"""

    def __init__(
        self,
        *,
        client: Any,
        system: str,
        fallback_system: str = "",
        transcript: list[dict[str, str]],
        tool_ctx: ToolContext,
        config: LoopConfig | None = None,
        # 批A 传 None；批B 接 write_gate——两种契约（向后兼容）：
        #   1) 协程返回 None=放行；返回事件列表（末项含 approved 布尔）＝先逐个
        #      下发再按批准与否继续/拒绝；
        #   2) 异步生成器逐个 yield 事件——yield 即下发（授权卡必须在停车等待
        #      批复**之前**到达作家眼前，否则默认档每写必确认会空等 300s 超时）。
        gate_fn: (
            Callable[[str, dict], Awaitable[list[dict] | None]]
            | Callable[[str, dict], AsyncIterator[dict[str, Any]]]
            | None
        ) = None,
        # 每步用量回调（router 注入 record_usage 适配，短事务）
        on_usage: Callable[[int, int], Awaitable[None]] | None = None,
        # 协同取消（停止/打断/断连）：置位后循环在最近检查点收口（步界＋模型流
        # chunk 级＋gate 停车等待）——不硬杀任务，工具与落库链照常收尾
        cancel_event: asyncio.Event | None = None,
        # c-agent-harness tasks 4.1："" = 自动路由（client.supports_native_tools，
        # env ASSISTANT_HARNESS 可强制）；"native"/"text" 显式钉死。文本协议分支
        # 为降级路径（能力矩阵外供应商），native 为主路径（spike 全过）
        harness: str = "",
        # 内部工具缓加载（仅 executor 生产路径开启；独立单测默认 False 保持旧全量）
        lazy_tools: bool = False,
        # c-agent-runtime-sqlite 2.2/2.2a：可选持久检查点回调；None＝旧行为
        hooks: LoopHooks | None = None,
    ) -> None:
        self.client = client
        # provider 能力描述（c-agent-native-tools）：harness 只读能力位，不认 vendor。
        # 假客户端可能没有 capabilities()——回落旧能力方法保持测试兼容。
        _caps = getattr(client, "capabilities", None)
        self._caps = _caps() if callable(_caps) else None
        # native 工具历史回传能力（c-agent-native-tool-history）：能力位为真时
        # assistant 行的 reasoning_content 必须完整回传；否则不附加未知字段。
        if self._caps is not None:
            self._reasoning_echo = bool(self._caps.reasoning_echo)
        else:
            _echo = getattr(client, "requires_reasoning_echo", None)
            self._reasoning_echo = bool(_echo()) if callable(_echo) else False
        self.system = system
        # 端点拒绝 native tools 时切文本兜底用的 system prompt（router 预装配；
        # 空＝不提供切换，保持旧行为）。
        self.fallback_system = fallback_system
        self.transcript = transcript
        self.tool_ctx = tool_ctx
        self.cancel_event = cancel_event
        self.cfg = config or LoopConfig()
        self.gate_fn = gate_fn
        self.on_usage = on_usage
        self.hooks = hooks
        self._overflow_retried = False
        # executor 压缩后原地替换 transcript 时递增；text 协议重试临时追加的
        # retry nudge 只在 transcript 没被压缩时保留。
        self.transcript_revision = 0
        # 显式参数 > env 强制 > provider 能力位自动（env 判定在 loop 层做一份——
        # 假客户端没有 capabilities/supports_native_tools 也要能被 env 抬进 native 测试）
        if harness:
            self.harness = harness
        else:
            self.harness = resolve_harness(client, caps=self._caps)
        self.lazy_tools = bool(lazy_tools)
        self._loaded_tool_names: set[str] = set()
        if self.lazy_tools:
            from assistant.tool_contracts import (
                lazy_tool_catalog_text,
                lazy_tool_index_text,
            )

            thread = str(getattr(self.tool_ctx, "thread", "") or "")
            if self.harness == "native":
                index = lazy_tool_index_text(thread)
                if index and "工具索引（缓加载" not in self.system:
                    self.system = f"{self.system}\n\n{index}"
            elif "工具索引（缓加载" not in self.system:
                catalog = lazy_tool_catalog_text(thread)
                if catalog:
                    self.system = f"{self.system}\n\n{catalog}"
        else:
            self.lazy_tools = False
        self.result = LoopResult()
        self._active_run_id = ""

    async def _hook(self, name: str, payload: dict[str, Any]) -> None:
        """按名 await 可选 hook；抛出的异常原样上抛（调用方 fail-closed）。"""
        hooks = self.hooks
        if hooks is None:
            return
        fn = getattr(hooks, name, None)
        if fn is not None:
            await fn(payload)

    # -- 对外主入口 ------------------------------------------------------------
    def _cancelled(self) -> bool:
        return bool(self.cancel_event is not None and self.cancel_event.is_set())

    def _cancel_notice_event(self) -> dict[str, Any]:
        """停止/打断收口：话术＋标记（已产出保留，镜像/落库照常走完）"""
        self.result.interrupted = True
        return {"type": "narration", "text": _CANCEL_NOTICE}

    async def _interruptible(self, stream: AsyncIterator[Any]) -> AsyncIterator[Any]:
        """模型流的可打断包装：等 chunk 与等取消赛跑（150ms 轮询）——慢 TTFB/长
        思考等待中点停止也即时生效（openworker 停止语义；裸 async-for 会被首
        chunk 前的等待卡死，检查点根本没机会跑——e2e 慢桩实锤）。"""
        get_next = asyncio.ensure_future(stream.__anext__())
        while True:
            if self._cancelled():
                get_next.cancel()
                return
            done, _ = await asyncio.wait({get_next}, timeout=0.15)
            if done:
                try:
                    yield get_next.result()
                except StopAsyncIteration:
                    return
                get_next = asyncio.ensure_future(stream.__anext__())

    async def run(
        self,
        user_input: str,
        prime: dict[str, Any] | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        """prime＝chips 结构化触发（c-tool-flow 批2）：{tool, args} 首步确定性
        执行（域校验/授权/去重照走），结果回填后模型接管——作家意图不再依赖
        固定话术被模型猜中。None＝纯 agentic（自由输入）。"""
        run_id = uuid.uuid4().hex[:12]
        self._active_run_id = run_id
        self.result = LoopResult()
        self._overflow_retried = False
        # 工具参数格式重试账（per run，按工具名计数；成功执行/换工具不受影响）
        self._arg_retries: dict[str, int] = {}
        self._arg_errors = 0
        self.transcript.append({"role": "user", "content": user_input})
        yield {"type": "run_start", "runId": run_id}
        started = time.monotonic()
        error_message = ""
        # 消费端断开（aclose/GeneratorExit）标记：关闭期间 finally 不得再 yield
        # ——否则 RuntimeError("async generator ignored GeneratorExit")
        closed = False

        prime_tool = str((prime or {}).get("tool") or "").strip()
        prime_args = (prime or {}).get("args") if isinstance((prime or {}).get("args"), dict) else {}
        if prime_tool:
            async for ev in self._prime_step(run_id, started, prime_tool, prime_args or {}):
                yield ev

        inner = self._run_native(run_id, started) if self.harness == "native" else self._run_text(run_id, started)
        try:
            try:
                async for ev in inner:
                    yield ev
            except ToolsUnsupportedError:
                logger.warning("native_tools_unsupported_fallback run=%s", run_id)
                # 端点拒绝 tools：切文本兜底提示词，重试本轮（native 失败步未发
                # step_start，回退步数计数保持步号一致）。
                await inner.aclose()
                if not self.fallback_system:
                    raise
                if self.result.steps > 0:
                    self.result.steps -= 1
                # native 行（prime/已执行工具步）先归一成文本协议形态，否则
                # build_outbound_window(native=False) 会丢 tool 结果。
                self.transcript[:] = _text_fallback_transcript(self.transcript)
                self.harness = "text"
                self.system = self.fallback_system
                inner = self._run_text(run_id, started)
                async for ev in inner:
                    yield ev
        except (GeneratorExit, asyncio.CancelledError):
            # 消费端关闭/任务取消同口径：关闭态不发 run_end（finally-yield 撞取消
            # 会把生成器挂进「ignored GeneratorExit」险境）；落库由调用方收尾
            closed = True
            raise
        finally:
            # 消费端断开时显式关停内层生成器（其体内无 finally-yield，干净关闭）
            await inner.aclose()
            if not closed:
                final_plan = _finalize_plan(
                    self.result.plan, bool(error_message or self.result.error)
                )
                if final_plan is not None:
                    self.result.plan = final_plan
                incomplete = (
                    sum(
                        1
                        for it in (final_plan or {}).get("items", [])
                        if it.get("status") != "done"
                    )
                    if final_plan
                    else 0
                )
                payload = {
                    "type": "run_end",
                    "runId": run_id,
                    "steps": self.result.steps,
                    "toolCalls": self.result.tool_calls,
                    "degraded": self.result.degraded,
                    "error": error_message,
                    "planIncomplete": incomplete,
                }
                if final_plan is not None:
                    payload["plan"] = final_plan
                yield payload

    # -- 首步结构化触发（c-tool-flow 批2）──────────────────────────────────

    async def _prime_step(
        self, run_id: str, started: float, tool_name: str, args: dict[str, Any]
    ) -> AsyncIterator[dict[str, Any]]:
        """chips tool_hint 首步确定性执行：域校验/授权/去重守卫全程照走；
        结果按 harness 形态回填转写后模型接管（第二步起为普通模型回合）。"""
        if not self._wall_clock_left(started):
            yield self._wall_clock_message()
            return
        self.result.steps = 1

        from assistant.scopes import out_of_scope_guidance

        allowed = self._allowed_tools()
        if allowed is not None and tool_name not in allowed:
            guidance = out_of_scope_guidance(
                tool_name, str(getattr(self.tool_ctx, "thread", "") or "")
            )
            self.transcript.append({"role": "user", "content": f"[system] {guidance}"})
            yield {"type": "narration", "text": guidance}
            return
        tool = get_tool(tool_name)
        if tool is None:
            unavailable = f"工具 {tool_name} 不可用。"
            self.transcript.append({"role": "user", "content": f"[system] {unavailable}"})
            yield {"type": "narration", "text": unavailable}
            return
        args, violations = prepare_tool_args(tool, args)
        if violations:
            self.transcript.append(
                {
                    "role": "user",
                    "content": f"[tool result] {format_arg_error(tool, violations)}",
                }
            )
            for ev in self._arg_error_events(
                run_id, 1, tool_name, args,
                tool_call_id=f"{run_id}-prime",
                reason=violations[0] if violations else "",
            ):
                yield ev
            return

        denied_refusal = None
        step_result = None
        async for kind, payload in self._emit_step(
            run_id, 1, tool_name, "", args, tool_call_id=f"{run_id}-prime"
        ):
            if kind == "event":
                yield payload
            elif kind == "denied":
                denied_refusal = payload
            elif kind == "result":
                step_result = payload

        summary = (step_result.summary if step_result else "") or "（没有产出。）"
        if denied_refusal:
            summary = f"[denied] {denied_refusal}"
        if self.harness == "native":
            self.transcript.append(
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": f"{run_id}-prime",
                            "type": "function",
                            "function": {
                                "name": tool_name,
                                "arguments": json.dumps(args, ensure_ascii=False),
                            },
                        }
                    ],
                }
            )
            self.transcript.append(
                {"role": "tool", "tool_call_id": f"{run_id}-prime", "content": summary}
            )
        else:
            self.transcript.append(
                {
                    "role": "assistant",
                    "content": "",
                    "_tool": {
                        "name": tool_name,
                        "args": args,
                        "result": " ".join(summary.split())[:220],
                    },
                }
            )
            self.transcript.append({"role": "user", "content": f"[tool result] {summary}"})
        self.transcript.append(
            {
                "role": "user",
                "content": "[system] 首步已按作家的点选执行完成——基于以上结果直接回应作家。",
            }
        )

    # -- 共用小件（两模式同构，tasks 4.3）───────────────────────────────────

    def _duplicate_call(self, tool: str, args: dict) -> bool:
        """连续同工具同参数去重（openworker 重复调用劝退口径）：模型自触发
        的原地重跑（抽卡连抽等）→ 劝退并回喂；作家明示重抽由新一轮承载。"""
        import json as _json

        try:
            key = _json.dumps({"t": tool, "a": args or {}}, ensure_ascii=False, sort_keys=True)
        except (TypeError, ValueError):
            key = f"{tool}:{sorted(args or {})}"
        dup = key == getattr(self, "_last_call_key", None)
        self._last_call_key = key
        return dup

    def _allowed_tools(self) -> set[str] | None:
        """本线程可声明的工具集；None＝不收窄（thread 空＝旧调用/测试/兜底路径）。

        页签独立流程（c-agent-fleet）：真实请求恒带 thread——按域收窄声明与执行。"""
        ctx = self.tool_ctx
        thread = str(getattr(ctx, "thread", "") or "") if ctx is not None else ""
        if not thread:
            return None
        return tools_for_thread(thread)

    def _thread_key(self) -> str:
        return str(getattr(self.tool_ctx, "thread", "") or "")

    def _run_protocol_loader(self, args: Any) -> ToolResult:
        """执行内部缓加载工具，并把成功加载的工具加入本 run 可调用集合。"""
        from assistant.tool_contracts import run_tool_loader

        result, loaded = run_tool_loader(args, self._thread_key())
        if result.ok and loaded:
            self._loaded_tool_names.update(loaded)
        return result

    def _is_tool_loaded(self, name: str) -> bool:
        if not self.lazy_tools:
            return True
        from assistant.tool_contracts import active_tool_names

        return name in active_tool_names(self._thread_key(), self._loaded_tool_names)

    def _lazy_unloaded_message(self, name: str) -> str:
        from assistant.tool_contracts import CORE_LAZY_TOOL_NAMES, TOOL_LOADER_NAME

        return (
            f"工具 {name} 尚未加载，未执行。内部工具按需加载："
            f"先调用 {TOOL_LOADER_NAME}(names=[\"{name}\"]) 获取完整说明，"
            "成功后的下一步才能调用；也可先用 query 按关键词搜索索引。"
            f"基础工具（始终可调用）：{', '.join(CORE_LAZY_TOOL_NAMES)}。"
        )

    def _system_for_model(self) -> str:
        """text harness 每步把已加载工具完整契约补到 system；native 走 schemas。"""
        if not self.lazy_tools or self.harness != "text":
            return self.system
        from assistant.tool_contracts import lazy_loaded_tool_docs

        docs = lazy_loaded_tool_docs(self._loaded_tool_names, self._thread_key())
        if not docs:
            return self.system
        return f"{self.system}\n\n{docs}"

    def _wall_clock_left(self, started: float) -> bool:
        return time.monotonic() - started <= self.cfg.wall_clock

    def _wall_clock_message(self) -> dict[str, Any]:
        return {
            "type": "narration",
            "text": "这一轮跑得太久了，我先停在这里——已经产出的内容都在上面。",
        }

    def _arg_error_events(
        self,
        run_id: str,
        step_no: int | str,
        tool_name: str,
        args: dict[str, Any],
        *,
        tool_call_id: str = "",
        reason: str = "",
    ) -> list[dict[str, Any]]:
        """参数校验失败的工具步事件（不执行、不授权，仅可视化失败步）。

        reason 非空时把具体违规写进结果行——截断类失败只显示「参数不符合格式」
        作家看不懂（2026-12-14 实锤：长文本回传被输出上限截断）。"""
        from assistant.scopes import domain_of_thread

        step_id = f"{run_id}-{step_no}"
        domain = domain_of_thread(str(getattr(self.tool_ctx, "thread", "") or ""))
        note = "参数不符合格式，未执行"
        if reason:
            note += "：" + " ".join(str(reason).split())[:120]
        start: dict[str, Any] = {
            "type": "step_start",
            "runId": run_id,
            "stepId": step_id,
            "tool": tool_name,
            "label": "参数不符合格式",
            "args": args,
        }
        end: dict[str, Any] = {
            "type": "step_end",
            "runId": run_id,
            "stepId": step_id,
            "tool": tool_name,
            "resultNote": note,
            "ok": False,
            "args": args,
        }
        if tool_call_id:
            start["tool_call_id"] = tool_call_id
            end["tool_call_id"] = tool_call_id
        if domain:
            start["domain"] = domain
            end["domain"] = domain
        return [start, end]

    async def _emit_step(
        self,
        run_id: str,
        step_no: int | str,
        tool_name: str,
        label: str,
        args: dict[str, Any],
        *,
        tool_call_id: str = "",
    ) -> AsyncIterator[dict[str, Any]]:
        """工具步共用件：授权梯度→step_start→执行→step_end→artifact→轨迹。
        返回 (result, denied_refusal)；denied_refusal 非 None 表示被拒（调用方回喂）。"""
        # 授权梯度（write_gate）：gate_fn 返回 None＝放行；返回事件列表＝先逐个
        # 下发（授权卡/升级卡），末项 gate_result.approved 决定是否执行。denied 时
        # 只给 agent 非诊断性拒绝语（完整理由仅在授权卡上给作家）。
        if self.gate_fn is not None:
            # 新 runtime gate 需要 tool_call_id 作为审批卡的消息归属；
            # 旧 gate（router _gate_fn、测试 fake）只接收 (tool_name, args)，
            # 经签名检查后保持原调用方式，不改变既有契约。
            gate = None
            try:
                gate_params = inspect.signature(self.gate_fn).parameters.values()
                accepts_call_id = any(
                    param.name == "tool_call_id"
                    or param.kind is inspect.Parameter.VAR_KEYWORD
                    for param in gate_params
                )
            except (TypeError, ValueError):
                accepts_call_id = False
            if accepts_call_id:
                gate = self.gate_fn(
                    tool_name, args, tool_call_id=tool_call_id or None
                )
            else:
                gate = self.gate_fn(tool_name, args)
            last: dict[str, Any] | None = None
            if inspect.isasyncgen(gate):
                # 流式闸（授权卡先到再停车）：生成器 yield 的事件立即下发——
                # 批复端收到卡才有得批；生成器内部停在批复等待上，末项
                # gate_result 定去留（2026-11-21 实锤：旧契约等批复才返回事件，
                # 授权卡永远晚于停车结果，客户端只见「进行中」空等 300s）。
                async for ge in gate:
                    last = ge
                    yield ("event", ge)
            else:
                gate_events = await gate
                if gate_events:
                    for ge in gate_events:
                        yield ("event", ge)
                    last = gate_events[-1]
            if last is not None and not last.get("approved", False):
                yield ("denied", last.get("refusal") or "作家没有授权这个操作，我先不做了。")
                return
        if self._cancelled():
            # 停止/打断在 gate 等待后到达：不执行工具，直接收口（步界检查点接力）
            yield ("denied", "已停止——这一步没有执行。")
            return
        # 顶层工具副作用前 durability checkpoint（2.2）：抛错即不再执行工具。
        if self.hooks is not None:
            await self._hook(
                "pre_tool",
                {
                    "runId": run_id,
                    "step": step_no,
                    "tool": tool_name,
                    "args": args,
                    "tool_call_id": tool_call_id,
                },
            )
        self.result.tool_calls += 1
        from assistant.scopes import domain_of_thread

        # 域标签取当前线程域（check_consistency 等多域归属工具按工具首属域会标错页签）
        domain = domain_of_thread(str(getattr(self.tool_ctx, "thread", "") or ""))
        step_start: dict[str, Any] = {
            "type": "step_start",
            "runId": run_id,
            "stepId": f"{run_id}-{step_no}",
            "tool": tool_name,
            "label": label[:80],
            "args": args,
        }
        if tool_call_id:
            step_start["tool_call_id"] = tool_call_id
        if domain:
            step_start["domain"] = domain
        yield ("event", step_start)
        # API 调用归集（c-writing-agent 反馈流：本步内工具核心的模型调用全部可见
        # ——coding agent 口径，boss 拍板 2026-11-15）
        api_calls_begin()
        result = await run_tool(self.tool_ctx, tool_name, args)
        result_errs = validate_result(result)
        if result_errs:
            logger.warning(
                "tool_result_invalid tool=%s errs=%s", tool_name, result_errs
            )
            result = ToolResult(
                ok=False,
                summary=f"工具返回格式异常（{tool_name}），这一步没有产出可用结果。",
            )
        api_calls = api_calls_drain()
        note = _step_note(result.summary)
        step_end: dict[str, Any] = {
            "type": "step_end",
            "runId": run_id,
            "stepId": f"{run_id}-{step_no}",
            "tool": tool_name,
            "resultNote": note,
            "ok": result.ok,  # effect 收集口径：只对成功的写步触发前端刷新（router._consume）
            "args": args,  # effect target 来源（c-agent-nav：effect_target_from 指入参键）
        }
        if tool_call_id:
            step_end["tool_call_id"] = tool_call_id
        from assistant.scopes import domain_of_thread

        domain = domain_of_thread(str(getattr(self.tool_ctx, "thread", "") or ""))
        if domain:
            step_end["domain"] = domain
        if api_calls:
            step_end["apiCalls"] = api_calls
        # 2.5：runtime 写工具在同一事务里已把 tool_result 回执落库（含 effect
        # receipt_message_id）；把该回执 id 交给 executor 的 step_end 消费者，
        # 避免它再追加一条重复的 tool_result 消息。
        runtime_receipt = result.meta.get("runtime_receipt_message_id")
        if runtime_receipt:
            step_end["receipt_message_id"] = str(runtime_receipt)
        yield ("event", step_end)
        if result.card:
            yield ("event", {
                "type": "artifact",
                "runId": run_id,
                "stepId": f"{run_id}-{step_no}",
                # 产物归属：落 agent_artifacts.message_id 后，前端才能把卡放回
                # 产生它的 assistant 消息所在时序，而不是永远追加到对话流末尾。
                "tool_call_id": tool_call_id or f"{run_id}-{step_no}",
                "cardId": f"{run_id}-{step_no}",
                "kind": str(result.card.get("kind", "text")),
                "payload": result.card.get("payload"),
            })
        self.result.trace.append({"tool": tool_name, "ok": result.ok, "note": note})
        yield ("result", result)

    # -- 文本协议分支（tasks 4.4＝原循环原样迁移；解析器＋抢救函数保留）───────

    async def _run_text(self, run_id: str, started: float) -> AsyncIterator[dict[str, Any]]:
        step_no = self.result.steps
        while True:
            if not self._wall_clock_left(started):
                yield self._wall_clock_message()
                break
            if self._cancelled():
                yield self._cancel_notice_event()
                break
            step_no += 1
            self.result.steps = step_no
            if self.hooks is not None:
                await self._hook(
                    "next_step",
                    {"runId": run_id, "step": step_no, "harness": "text"},
                )

            # ── 一步：流式调用（thinking 实时透传；正文增量攒全量）─────────
            action, retry_left, stream_error = None, 1, ""
            full_text = ""
            cancelled_hit = False
            transcript_revision = self.transcript_revision
            messages, _ = build_outbound_window(
                self.transcript,
                reminder=self.cfg.latest_reminder,
            )
            for attempt in range(1 + retry_left):
                full_text = ""
                streamed_upto, frozen = 0, False
                if self.hooks is not None:
                    await self._hook(
                        "pre_model",
                        {
                            "runId": run_id,
                            "step": step_no,
                            "attempt": attempt + 1,
                            "harness": "text",
                        },
                    )
                # pre_model hook 若触发自动压缩并原地替换 transcript（revision
                # 递增），重建外发窗口；否则保留上一轮协议重试临时追加的
                # assistant/nudge messages（只在本步 retry 内有效，不入 transcript）。
                if self.transcript_revision != transcript_revision:
                    transcript_revision = self.transcript_revision
                    messages, _ = build_outbound_window(
                        self.transcript,
                        reminder=self.cfg.latest_reminder,
                    )
                try:
                    async for ev in self.client.chat_stream(
                        model=self.cfg.model_alias,
                        system=self._system_for_model(),
                        messages=messages,
                        max_tokens=self.cfg.step_max_tokens,
                        operation="assistant_step",
                        first_content_timeout=self.cfg.step_timeout,
                        **({"thinking": self.cfg.thinking} if self.cfg.thinking else {}),
                    ):
                        if ev.error:
                            stream_error = ev.error
                            break
                        if self._cancelled():
                            # chunk 级取消（逐字流式下停止即时生效——不等整段）
                            cancelled_hit = True
                            break
                        if ev.thinking:
                            yield {"type": "thinking", "text": ev.thinking}
                        if ev.text:
                            full_text += ev.text
                            # 哨兵分节流式（c-agent-chat-memory 批2）：叙述正文字节
                            # 直通 delta；哨兵/JSON 嫌疑处冻结静默攒——裸 JSON 永不
                            # 外漏（deepseek 回归钉）。切分规则收在 stream_slice 纯函数。
                            if not frozen:
                                old_upto = streamed_upto
                                streamed_upto, frozen = stream_slice(
                                    full_text, streamed_upto, frozen
                                )
                                if streamed_upto > old_upto:
                                    yield {
                                        "type": "narration_delta",
                                        "text": full_text[old_upto:streamed_upto],
                                    }
                        if ev.is_done:
                            self.result.tokens_in += ev.tokens_in
                            self.result.tokens_out += ev.tokens
                            if self.on_usage is not None:
                                await self.on_usage(ev.tokens_in, ev.tokens)
                    if cancelled_hit:
                        break
                except (AITimeoutError, AIThinkingTimeoutError) as e:
                    stream_error = _stream_failure_text(e)
                    break
                except Exception as e:  # noqa: BLE001 - 模型连接失败等也以 error 事件收尾，
                    # SHALL NOT 静默断流（c-prose-stream-silent-hang 同口径）
                    stream_error = _stream_failure_text(e)
                    break

                action = parse_action(
                    full_text, tool_exists=lambda n: get_tool(n) is not None
                )
                # 文本兜底：非 ===ACT=== 的文本工具调用（<tool_call>/Qwen XML/
                # 嵌入对象）先抢救；只认本线程允许的工具，未知名不执行。
                if action.kind in ("degraded", "protocol_error") and full_text:
                    allowed_now = self._allowed_tools()
                    if self.lazy_tools:
                        from assistant.tool_contracts import (
                            TOOL_LOADER_NAME,
                            active_tool_names,
                        )

                        known = set(
                            active_tool_names(
                                self._thread_key(), self._loaded_tool_names
                            )
                        ) | {TOOL_LOADER_NAME}
                    else:
                        known = {
                            t.name
                            for t in TOOL_REGISTRY
                            if allowed_now is None or t.name in allowed_now
                        }
                    salvaged = salvage_tool_calls(full_text, known)
                    if salvaged.calls:
                        first = salvaged.calls[0]
                        logger.info("text_salvage tool=%s", first.name)
                        action = Action(
                            kind="tool",
                            tool=first.name,
                            args=first.arguments,
                            reply=salvaged.prefix,
                            raw=full_text,
                        )
                if action.kind in ("degraded", "protocol_error") and attempt < retry_left:
                    # 纠错重试一次（协议服从度兜底）：回喂清理后的文本，
                    # SHALL NOT 回声坏片段（2026-11-21 真机：坏片段写回历史后
                    # 模型下一轮开始为自己的坏输出道歉重跑）。
                    clean = (
                        action.reply.strip()
                        if action.kind == "protocol_error"
                        else full_text
                    )
                    messages = messages + [
                        {
                            "role": "assistant",
                            "content": clean or "（上一步只有格式坏掉的片段，没有可读正文）",
                        },
                        {"role": "user", "content": _RETRY_NUDGE},
                    ]
                    continue
                break

            # 停止/打断收口（while 层）：attempt 内 break 跳到这里——已产出保留
            if cancelled_hit:
                self.result.interrupted = True
                yield {"type": "narration", "text": _CANCEL_NOTICE}
                break

            if stream_error:
                if await self._try_context_overflow_retry(stream_error):
                    continue
                yield {"type": "error", "message": stream_error}
                break
            if action is None:  # 理论不可达（parse 恒返回 Action）
                break

            # 文本里仍带工具调用标记、又没抢救成动作：可重试错误，不假完成/不落原文
            if action.kind != "tool" and looks_like_unparsed_tool_call(full_text):
                self.transcript.append(
                    {
                        "role": "assistant",
                        "content": "（工具调用格式没解析出来，这一步没有执行。）",
                    }
                )
                self.result.degraded = True
                yield {
                    "type": "error",
                    "message": "模型把工具调用写坏了，这一步没有执行。重试一次，或换一个更稳的模型。",
                    "errorType": "UnparsedToolCall",
                }
                break

            # 坏协议原文不入转写：protocol_error 与无哨兵裸片段都只留清理后的人话
            if action.kind == "protocol_error" or (
                ACT_SENTINEL not in full_text
                and protocol_shape_at(full_text) >= 0
            ):
                stored_text = action.reply.strip()
            elif action.kind == "tool" and looks_like_unparsed_tool_call(full_text):
                # 文本工具标记不入历史：工具动作规范成 ===ACT=== 动作 JSON，
                # 其余按清理后的人话落——原始标记永不进下一轮上下文。
                stored_text = dsml_history_text(action)
            else:
                stored_text = full_text
            self.transcript.append(
                {
                    "role": "assistant",
                    "content": stored_text or "（这一步没有产出可读正文。）",
                }
            )

            # ── 分派 ────────────────────────────────────────────────────
            if action.kind == "protocol_error":
                # 协议坏且重试已用尽：只交付清理后的人话；坏片段不上屏、不落历史
                reply = action.reply.strip()
                self.result.final_reply = reply or _PROTOCOL_FAIL_REPLY
                self.result.degraded = True
                if reply:
                    if 0 < streamed_upto < len(reply):
                        yield {
                            "type": "narration_delta",
                            "text": reply[streamed_upto:],
                        }
                    yield {"type": "narration", "text": reply}
                else:
                    yield {"type": "narration", "text": _PROTOCOL_FAIL_REPLY}
                break

            if action.kind == "final":
                self.result.final_reply = action.reply
                # degraded 遥测随动作透传（v2 纯文本兜底＝final 但协议未服从）
                self.result.degraded = bool(action.degraded)
                if not action.reply.strip():
                    # 防御式守卫：parser 已把空 final 转 protocol_error；此处再
                    # 拦一层，绝不让“空收口 + 上轮旁白”冒充 completed 回答。
                    self.result.degraded = True
                    yield {
                        "type": "error",
                        "message": "模型这一步没有返回可读内容。重试一次，或换一个更稳的模型。",
                        "errorType": "EmptyModelOutput",
                    }
                    break
                if action.reply:
                    # 扣尾/冻结窗补发（c-agent-narration-tail-loss）：stream_slice
                    # 的哨兵扣尾窗与 {/``` 冻结区不进 delta，而 dock 对整段
                    # narration 见 seenDelta 一律去重 ⇒ 显示缺尾（实锤：会话存档
                    # 完整、界面缺「你说走哪条，我跟着动。」尾 8 字）。已流过部分
                    # delta 时把未流尾巴补发；零流式的批次交付不动（整段照发，
                    # dock 无 seenDelta 照常追加——旧契约不变）。
                    if 0 < streamed_upto < len(action.reply):
                        yield {
                            "type": "narration_delta",
                            "text": action.reply[streamed_upto:],
                        }
                    yield {"type": "narration", "text": action.reply}
                break

            if action.kind == "degraded":
                self.result.final_reply = action.reply
                self.result.degraded = True
                if action.reply:
                    # 同上：已流过 delta 时补发未流尾巴（degraded 兜底同口径）
                    if 0 < streamed_upto < len(action.reply):
                        yield {
                            "type": "narration_delta",
                            "text": action.reply[streamed_upto:],
                        }
                    yield {"type": "narration", "text": action.reply}
                break

            # 内部缓加载协议工具：不是书内业务工具，不进 get_tool/授权链；
            # 成功后由 _run_protocol_loader 把完整契约加入本 run 加载集合。
            if self.lazy_tools and action.tool == "load_tool_contract":
                result = self._run_protocol_loader(action.args)
                self.transcript[-1]["_tool"] = {
                    "name": action.tool,
                    "args": action.args,
                    "result": " ".join(result.summary.split())[:220],
                }
                self.transcript.append(
                    {"role": "user", "content": f"[tool result] {result.summary}"}
                )
                continue

            # tool：未知工具按 final 降级（护栏；不假装调过）
            tool = get_tool(action.tool)
            if tool is None:
                fallback = _UNKNOWN_TOOL_FALLBACK.format(
                    reply=action.reply or "这件事我手头的工具做不了。"
                )
                self.result.final_reply = fallback
                yield {"type": "narration", "text": fallback}
                break

            # 工具步叙述入账（c-agent-narration-persist）：正文此前只走
            # narration_delta（流式直出），不补整段 narration——reply_parts 收不到，
            # 整轮收尾/中断定稿时这段文字丢失（2026-11-21 真机实锤：截图有、
            # 会话存档无）。dock 端按前缀对账，不会与已流 delta 翻倍。
            # 只取已流的干净前缀（stream_slice 冻结在哨兵/JSON 嫌疑处）——SHALL NOT
            # 用 action.reply 整段，否则混排输出的裸协议 JSON 会借这条路上屏。
            # 未知工具分支不走此径（上面的 fallback 已含 reply，避免双份）。
            visible = full_text[:streamed_upto].strip()
            if visible:
                yield {"type": "narration", "text": visible}

            # 域外工具＝页签独立流程（c-agent-fleet）：不执行，引导切对应页签
            allowed = self._allowed_tools()
            if allowed is not None and action.tool not in allowed:
                guidance = out_of_scope_guidance(action.tool, str(getattr(self.tool_ctx, "thread", "") or ""))
                self.result.final_reply = guidance
                yield {"type": "narration", "text": guidance}
                break
            # 工具契约：执行前校验 args；不合声明不执行、不授权，回喂具体错误＋
            # 该工具合法示例，模型可重试（同一工具最多 ARG_RETRY_LIMIT 次）。
            tool_args, violations = prepare_tool_args(tool, action.args)
            if violations:
                self._arg_retries[action.tool] = (
                    self._arg_retries.get(action.tool, 0) + 1
                )
                self._arg_errors += 1
                logger.warning(
                    "tool_args_invalid tool=%s errors=%s total=%s",
                    action.tool,
                    self._arg_retries[action.tool],
                    self._arg_errors,
                )
                self.transcript.append(
                    {
                        "role": "user",
                        "content": f"[tool result] {format_arg_error(tool, violations)}",
                    }
                )
                for ev in self._arg_error_events(
                    run_id,
                    step_no,
                    action.tool,
                    tool_args,
                    tool_call_id=f"{run_id}-{step_no}",
                    reason=violations[0] if violations else "",
                ):
                    yield ev
                if (
                    self._arg_retries[action.tool] > ARG_RETRY_LIMIT
                    or self._arg_errors > ARG_ERROR_BUDGET
                ):
                    self.result.degraded = True
                    yield {
                        "type": "error",
                        "message": "模型的工具参数多次不符合格式，这一步先停下。重试一次，或换一个更稳的模型。",
                        "errorType": "InvalidToolArgs",
                    }
                    break
                continue

            self._arg_retries.pop(action.tool, None)
            if self.lazy_tools:
                # 兼容模型直接命中索引里的真实工具名：校验仍走完整隐藏契约；
                # 成功走通后放进已加载集合，后续可随 tools 下发完整 schema。
                self._loaded_tool_names.add(action.tool)

            # 连续同工具同参数＝模型原地重跑（抽卡连抽类）——劝退回喂不执行
            if self._duplicate_call(action.tool, tool_args):
                notice = "这一步和上一步完全相同（同工具同参数），产物已经交付——直接收口，或换一个做法。"
                self.transcript.append({"role": "user", "content": f"[system] {notice}"})
                yield {"type": "narration", "text": notice}
                continue

            # 授权梯度＋执行（_emit_step 共用件）
            denied_refusal = None
            step_result = None
            async for kind, payload in self._emit_step(
                run_id,
                step_no,
                action.tool,
                action.thought,
                tool_args,
                tool_call_id=f"{run_id}-{step_no}",
            ):
                if kind == "event":
                    yield payload
                elif kind == "denied":
                    denied_refusal = payload
                elif kind == "result":
                    step_result = payload
            if denied_refusal:
                self.transcript.append(
                    {"role": "user", "content": f"[system] {denied_refusal}"}
                )
                yield {"type": "narration", "text": denied_refusal}
                continue

            # 计划快照随工具步实时下发（c-agent-action-contract）：只改会话状态
            if step_result is not None and isinstance(step_result.meta, dict):
                plan = step_result.meta.get("plan")
                if isinstance(plan, dict):
                    self.result.plan = plan
                    yield {"type": "plan", "plan": plan, "runId": run_id}

            # 观察写回转写：assistant 消息带 _tool 元数据（compact 抽取用），
            # tool 结果作为 user 观察行进窗口（文本协议的 ReAct 惯例）。
            # apiCalls 只进 step_end 事件（前端轨迹卡）——SHALL NOT 回填模型
            # 历史（openwriter _display 侧车同款：反馈流元数据 agent 不可见）
            note = _step_note(step_result.summary if step_result else "")
            self.transcript[-1]["_tool"] = {
                "name": action.tool,
                "args": tool_args,
                "result": note,
            }
            self.transcript.append(
                {"role": "user", "content": f"[tool result] {step_result.summary if step_result else ''}"}
            )

    # -- compact ----------------------------------------------------------------
    async def _try_context_overflow_retry(self, stream_error: str) -> bool:
        """context-overflow 错误 → executor 强制压缩/裁剪后重试当前步骤一次。"""
        if self._overflow_retried:
            return False
        if self.hooks is None or self.hooks.context_overflow is None:
            return False
        if not compact_mod.is_context_overflow(RuntimeError(stream_error)):
            return False
        self._overflow_retried = True
        handled = await self.hooks.context_overflow(
            {
                "runId": self._active_run_id,
                "step": self.result.steps,
                "harness": self.harness,
                "error": stream_error[:2000],
            }
        )
        return bool(handled)

    # -- native 分支（c-agent-harness tasks 4.2：结构化 tool_calls → 授权 →
    #    执行 → tool 结果回填 → 循环至模型自然收口）──────────────────────────

    async def _run_native(self, run_id: str, started: float) -> AsyncIterator[dict[str, Any]]:
        from assistant.tools import TOOL_REGISTRY

        allowed = self._allowed_tools()
        schemas = [
            t.openai_spec()
            for t in TOOL_REGISTRY
            if allowed is None or t.name in allowed
        ]
        step_no = self.result.steps
        while True:
            if self.lazy_tools:
                from assistant.tool_contracts import active_openai_specs

                # 每步重算：上一轮 load_tool_contract 新加载的 contract 从
                # 下一步才开始随 tools 下发（未加载工具不会出现 schema）。
                schemas = active_openai_specs(
                    self._thread_key(), self._loaded_tool_names
                )
            if not self._wall_clock_left(started):
                yield self._wall_clock_message()
                break
            if self._cancelled():
                yield self._cancel_notice_event()
                break
            step_no += 1
            self.result.steps = step_no
            if self.hooks is not None:
                await self._hook(
                    "next_step",
                    {"runId": run_id, "step": step_no, "harness": "native"},
                )

            full_text = ""
            step_reasoning = ""
            native_calls: list[dict] = []
            stream_error = ""
            cancelled_hit = False
            streamed_upto = 0
            frozen = False
            stream_done = False
            step_finish = ""
            if self.hooks is not None:
                await self._hook(
                    "pre_model",
                    {
                        "runId": run_id,
                        "step": step_no,
                        "attempt": 1,
                        "harness": "native",
                    },
                )
            # 同 text：pre_model hook 可能触发压缩并替换 transcript，hook 后重建。
            messages, _ = build_outbound_window(
                self.transcript,
                native=True,
                reminder=self.cfg.latest_reminder,
            )
            try:
                async for ev in self._interruptible(
                    self.client.chat_stream(
                        model=self.cfg.model_alias,
                        system=self.system,
                        messages=messages,
                        max_tokens=self.cfg.step_max_tokens,
                        operation="assistant_step",
                        first_content_timeout=self.cfg.step_timeout,
                        tools=schemas,
                        **({"thinking": self.cfg.thinking} if self.cfg.thinking else {}),
                    )
                ):
                    if ev.error:
                        stream_error = ev.error
                        break
                    if self._cancelled():
                        cancelled_hit = True
                        break
                    if ev.thinking:
                        step_reasoning += ev.thinking
                        yield {"type": "thinking", "text": ev.thinking}
                    if ev.text:
                        full_text += ev.text
                        if not frozen:
                            old_upto = streamed_upto
                            streamed_upto, frozen = stream_slice(
                                full_text,
                                streamed_upto,
                                frozen,
                                freeze_on_angle=True,
                            )
                            if streamed_upto > old_upto:
                                yield {
                                    "type": "narration_delta",
                                    "text": full_text[old_upto:streamed_upto],
                                }
                    if ev.tool_calls:
                        native_calls = ev.tool_calls
                    if ev.is_done:
                        stream_done = True
                        step_finish = ev.finish_reason
                        self.result.tokens_in += ev.tokens_in
                        self.result.tokens_out += ev.tokens
                        if self.on_usage is not None:
                            await self.on_usage(ev.tokens_in, ev.tokens)
            except (AITimeoutError, AIThinkingTimeoutError) as e:
                stream_error = _stream_failure_text(e)
            except ToolsUnsupportedError:
                # 交给 run() 切文本兜底重试本轮（不在这里当普通模型失败收口）
                raise
            except Exception as e:  # noqa: BLE001 - 同 text 分支口径
                stream_error = _stream_failure_text(e)
            if self._cancelled() and not stream_done:
                # _interruptible 在等 chunk 时收到取消会直接返回，不会进事件循环；
                # 这里补一次检查，否则 partial 会被当自然收口。
                cancelled_hit = True
            if stream_error:
                if await self._try_context_overflow_retry(stream_error):
                    continue
                yield {"type": "error", "message": stream_error}
                break
            if cancelled_hit:
                # 已流出的 delta 保留；未流出的 partial 在取消时补发（不得当完整回答）。
                partial = full_text.strip()
                if partial and not looks_like_unparsed_tool_call(
                    full_text, include_text_protocol=True
                ):
                    yield {"type": "narration", "text": partial}
                yield self._cancel_notice_event()
                break

            # native 端点把工具调用写成文本时：先 salvage（只认本线程允许的工具），
            # 成功则转结构化调用；失败且仍像工具调用 → 可重试错误，不假完成。
            if self.lazy_tools:
                from assistant.tool_contracts import (
                    TOOL_LOADER_NAME,
                    active_tool_names,
                )

                known = set(
                    active_tool_names(
                        self._thread_key(), self._loaded_tool_names
                    )
                ) | {TOOL_LOADER_NAME}
            else:
                known = {
                    t.name
                    for t in TOOL_REGISTRY
                    if allowed is None or t.name in allowed
                }
            if not native_calls and full_text:
                salvaged = salvage_tool_calls(full_text, known, strict=True)
                if salvaged.calls:
                    native_calls = [
                        {
                            "id": f"{run_id}-sv{i}",
                            "name": c.name,
                            "arguments": c.arguments,
                            "args_raw": c.args_raw,
                        }
                        for i, c in enumerate(salvaged.calls)
                    ]
                    full_text = salvaged.prefix
                    logger.info(
                        "native_salvage run=%s tools=%s",
                        run_id,
                        [c.name for c in salvaged.calls],
                    )
                elif (
                    salvage_tool_calls(full_text, known).calls
                    or looks_like_unparsed_tool_call(
                        full_text, include_text_protocol=True
                    )
                    or looks_like_text_tool_syntax(full_text)
                ):
                    # 半截标记/嵌入式/裸工具调用都不落历史；错误卡可重试，
                    # 不执行也不把原文当回答。
                    self.result.degraded = True
                    self.transcript.append(
                        {
                            "role": "assistant",
                            "content": "（工具调用格式没解析出来，这一步没有执行。）",
                        }
                    )
                    yield {
                        "type": "error",
                        "message": "模型把工具调用写坏了，这一步没有执行。重试一次，或换一个更稳的模型。",
                        "errorType": "UnparsedToolCall",
                    }
                    break

            # 即使本轮有合法结构化 tool_calls，正文里混入的工具标记也不能上屏/
            # 入历史：只保留标记前叙述；救不出可读前缀时整段丢弃。
            if native_calls and full_text and looks_like_unparsed_tool_call(
                full_text, include_text_protocol=True
            ):
                cleaned = salvage_tool_calls(full_text, known)
                logger.warning(
                    "native_text_leak_with_tool_calls run=%s tools=%s",
                    run_id,
                    [c.get("name") for c in native_calls],
                )
                full_text = cleaned.prefix if cleaned.calls else ""

            if not native_calls:
                if not full_text.strip():
                    self.result.degraded = True
                    self.transcript.append(
                        {
                            "role": "assistant",
                            "content": "（模型这一步没有产出可读内容。）",
                        }
                    )
                    detail = (
                        "输出撞到长度上限，这一步没有产出可读内容"
                        if step_finish == "length"
                        else "模型这一步没有返回可读内容"
                    )
                    yield {
                        "type": "error",
                        "message": f"{detail}。重试一次，或换一个更稳的模型。",
                        "errorType": "EmptyModelOutput",
                    }
                    break
                # 无工具调用＝模型自然收口（openai 协议 stop 语义）
                final_row: dict[str, Any] = {"role": "assistant", "content": full_text}
                if self._reasoning_echo and step_reasoning:
                    final_row["reasoning_content"] = step_reasoning
                self.transcript.append(final_row)
                self.result.final_reply = full_text
                # 长度截断仍是部分回答：交付但标 degraded，供前端/遥测提示。
                self.result.degraded = step_finish == "length"
                if full_text:
                    yield {"type": "narration", "text": full_text}
                break

            # 有工具调用：先挂 assistant(tool_calls) 行（arguments 原样字符串——
            # openai 校验链要求回喂形态与请求形态一致；坏 JSON 由解析兜底处理）
            call_rows = []
            for idx, tc in enumerate(native_calls):
                call_rows.append(
                    {
                        "id": tc.get("id") or f"{run_id}-tc{idx}",
                        "type": "function",
                        "function": {
                            "name": tc.get("name") or "",
                            "arguments": tc.get("args_raw") or "{}",
                        },
                    }
                )
            self.transcript.append(
                {
                    "role": "assistant",
                    "content": full_text or "",
                    "tool_calls": call_rows,
                    **(
                        {"reasoning_content": step_reasoning}
                        if self._reasoning_echo and step_reasoning
                        else {}
                    ),
                }
            )
            # 随行的正文叙述照常透出（coding agent 口径：边说边做）
            if full_text:
                yield {"type": "narration", "text": full_text}

            for idx, tc in enumerate(native_calls):
                if not self._wall_clock_left(started):
                    # 孤儿 tool_calls 防线：未执行的剩余调用补 tool-error 结果行
                    # （openai 校验链拒孤儿——openworker _interrupted_tool 同款语义）
                    for j in range(idx, len(native_calls)):
                        self.transcript.append(
                            {"role": "tool", "tool_call_id": call_rows[j]["id"],
                             "content": "已停止——这一步没有执行。"}
                        )
                    yield self._wall_clock_message()
                    return
                if self._cancelled():
                    # 停止/打断：剩余调用补 tool-error 结果行，历史不留孤儿
                    self.result.interrupted = True
                    for j in range(idx, len(native_calls)):
                        self.transcript.append(
                            {"role": "tool", "tool_call_id": call_rows[j]["id"],
                             "content": "已停止——这一步没有执行。"}
                        )
                    yield {"type": "narration", "text": _CANCEL_NOTICE}
                    return
                call_id = call_rows[idx]["id"]
                call_step: int | str = (
                    step_no if len(native_calls) == 1 else f"{step_no}-{idx + 1}"
                )
                name = tc.get("name") or ""
                raw_args = tc.get("arguments")
                args = raw_args if isinstance(raw_args, dict) else {}

                if self.lazy_tools and name == "load_tool_contract":
                    loader_args: Any = args
                    if not isinstance(raw_args, dict):
                        raw_text = str(tc.get("args_raw") or "")
                        if raw_text.strip():
                            try:
                                loader_args = json.loads(raw_text)
                            except (TypeError, ValueError):
                                loader_args = raw_text
                    result = self._run_protocol_loader(loader_args)
                    self.transcript.append(
                        {
                            "role": "tool",
                            "tool_call_id": call_id,
                            "content": result.summary,
                        }
                    )
                    continue

                tool = get_tool(name)
                if tool is None or (allowed is not None and name not in allowed):
                    # native 口径：tool 结果行回喂让模型自纠。未知工具与域外工具
                    # 分话术：域外＝页签独立流程引导（c-agent-fleet）
                    guidance = (
                        out_of_scope_guidance(name, str(getattr(self.tool_ctx, "thread", "") or ""))
                        if tool is not None
                        else (
                            f"工具 {name} 不在工具箱里——从可用工具清单里选一个"
                            "真实存在的再试，或直接回复作家。"
                        )
                    )
                    self.transcript.append(
                        {
                            "role": "tool",
                            "tool_call_id": call_id,
                            "content": guidance,
                        }
                    )
                    continue

                # 工具契约：执行前校验 args；不合声明不执行、不授权，回喂具体
                # 错误＋该工具合法示例，模型可重试（同一工具最多 ARG_RETRY_LIMIT 次）。
                if isinstance(raw_args, dict):
                    args, violations = prepare_tool_args(tool, raw_args)
                else:
                    raw_text = str(tc.get("args_raw") or "")
                    parsed_args: Any = None
                    parsed_ok = False
                    if raw_text.strip():
                        try:
                            parsed_args = json.loads(raw_text)
                            parsed_ok = True
                        except (TypeError, ValueError):
                            parsed_ok = False
                    if parsed_ok and isinstance(parsed_args, dict):
                        # 字符串形态的合法对象（适配层未解析时兜底）
                        args, violations = prepare_tool_args(tool, parsed_args)
                    elif parsed_ok:
                        # 合法 JSON 但不是对象（[]/null/"x" 等）：形状错，不是截断
                        violations = ["arguments 不是 JSON 对象"]
                    elif raw_text.strip():
                        # JSON 解析失败＝形状坏掉；最常见是长参数撞输出上限被截断
                        # （2026-12-14 实锤：draft_prose_plan 回传 7000+ 字组装稿，
                        # 两次 tokens_out=4096 恰好截断，报错卡却只说「参数不符」）。
                        violations = [
                            (
                                f"arguments 不是合法 JSON（收到 {len(raw_text)} 字，"
                                "常见于输出被长度上限截断或引号/换行未转义）——"
                                "长文本不要硬塞进参数：精简，或改用支持服务端组装的"
                                "长稿工具（如 draft_prose_plan 只传 chapter_ref）"
                            )
                        ]
                    else:
                        violations = ["arguments 为空或不是 JSON 对象"]
                if violations:
                    self._arg_retries[name] = self._arg_retries.get(name, 0) + 1
                    self._arg_errors += 1
                    logger.warning(
                        "tool_args_invalid tool=%s errors=%s total=%s",
                        name,
                        self._arg_retries[name],
                        self._arg_errors,
                    )
                    self.transcript.append(
                        {
                            "role": "tool",
                            "tool_call_id": call_id,
                            "content": format_arg_error(tool, violations),
                        }
                    )
                    for ev in self._arg_error_events(
                        run_id,
                        call_step,
                        name,
                        args,
                        tool_call_id=call_id,
                        reason=violations[0] if violations else "",
                    ):
                        yield ev
                    if (
                        self._arg_retries[name] > ARG_RETRY_LIMIT
                        or self._arg_errors > ARG_ERROR_BUDGET
                    ):
                        for j in range(idx + 1, len(native_calls)):
                            self.transcript.append(
                                {
                                    "role": "tool",
                                    "tool_call_id": call_rows[j]["id"],
                                    "content": "已停止——参数格式连续错误。",
                                }
                            )
                        self.result.degraded = True
                        yield {
                            "type": "error",
                            "message": "模型的工具参数多次不符合格式，这一步先停下。重试一次，或换一个更稳的模型。",
                            "errorType": "InvalidToolArgs",
                        }
                        return
                    continue

                if self._duplicate_call(name, args):
                    self.transcript.append(
                        {
                            "role": "tool",
                            "tool_call_id": call_id,
                            "content": "这一步和上一步完全相同（同工具同参数），产物已经交付——直接收口，或换一个做法。",
                        }
                    )
                    continue

                self._arg_retries.pop(name, None)
                if self.lazy_tools:
                    # 与 text 同理：允许模型按索引直接命中；仅真实执行成功
                    # 才把该工具加入后续 tools 清单（加载器仍可提前取说明）。
                    self._loaded_tool_names.add(name)
                denied_refusal = None
                step_result = None
                async for kind, payload in self._emit_step(
                    run_id, call_step, name, "", args, tool_call_id=call_id
                ):
                    if kind == "event":
                        yield payload
                    elif kind == "denied":
                        denied_refusal = payload
                    elif kind == "result":
                        step_result = payload
                if denied_refusal:
                    # 拒绝也按 tool 结果行回喂（协议完整性），叙述照常给作家
                    self.transcript.append(
                        {
                            "role": "tool",
                            "tool_call_id": call_id,
                            "content": f"[denied] {denied_refusal}",
                        }
                    )
                    yield {"type": "narration", "text": denied_refusal}
                    continue

                # 计划快照随工具步实时下发（与 text 分支同构）
                if step_result is not None and isinstance(step_result.meta, dict):
                    plan = step_result.meta.get("plan")
                    if isinstance(plan, dict):
                        self.result.plan = plan
                        yield {"type": "plan", "plan": plan, "runId": run_id}

                # tool 结果行回填（openai 协议形态；摘要全文进窗口供模型观察——
                # native 转写以 tool_calls/tool 行为元数据，compact 原生认识）
                self.transcript.append(
                    {"role": "tool", "tool_call_id": call_id, "content": step_result.summary if step_result else ""}
                )
                step_no += 1
                self.result.steps = step_no
