"""c-agent-context-compaction 1.1/1.4: canonical projector + context capacity tests.

覆盖：text/native 投影、同轮 tool 配对与 reasoning echo、跨轮不带历史 tool_calls、
图片 content-parts 保留/文本占位、compaction/artifact 摘要边界、事件声明式投影、
system/tools/messages token 计费、多模型窗口/未知模型默认、snapshot
``context_provider`` 注入以及 provider 报错→None fallback。不依赖真实网络。
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import models  # noqa: F401 —— 注册 Base.metadata 全部表
from assistant import agent_context_service as ctx
from assistant import agent_repository as repo
from assistant import agent_snapshot_service as snapshot
from assistant import compact as compact_mod
from db import Base
from models.api_config import ApiConfig
from models.project import Novel

# ── 纯 projector 测试工具 ────────────────────────────────────────────


def _call(call_id: str, name: str, args: str = "{}") -> dict:
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": args},
    }


def _msg(
    seq: int,
    role: str,
    content,
    *,
    kind: str = "text",
    run_id: str = "r1",
    payload: dict | None = None,
    tool_call_id: str | None = None,
    message_id: str | None = None,
) -> dict:
    return {
        "id": message_id or f"m{seq}",
        "seq": seq,
        "role": role,
        "kind": kind,
        "content": content,
        "payload_json": json.dumps(payload or {}, ensure_ascii=False),
        "tool_call_id": tool_call_id,
        "run_id": run_id,
    }


# ── 1.1 canonical 消息投影器 ─────────────────────────────────────────


def test_projector_text_mode_and_event_policy_declarations():
    messages = [
        _msg(1, "user", "帮我看进度"),
        _msg(
            2,
            "assistant",
            "我先查一下",
            kind="tool_call",
            payload={
                "tool_calls": [_call("call_1", "read_progress")],
                "reasoning_content": "先读进度再回答",
            },
        ),
        _msg(
            3, "tool", "第 3 章 已写 1200 字", kind="tool_result", tool_call_id="call_1"
        ),
        _msg(
            4,
            "assistant",
            "",
            kind="tool_call",
            payload={"tool_calls": [_call("call_2", "read_outline")]},
        ),
        _msg(5, "assistant", "已经写好了", payload={"reasoning_content": "收尾"}),
        _msg(6, "system", "不应进入对话"),
    ]

    result = ctx.project_canonical_context(messages, native=False, echo_reasoning=True)

    assert result.messages == [
        {"role": "user", "content": "帮我看进度"},
        {"role": "assistant", "content": "我先查一下"},
        {"role": "user", "content": "[tool result] 第 3 章 已写 1200 字"},
        {"role": "assistant", "content": "（这一步没有产出可读正文。）"},
        {"role": "assistant", "content": "已经写好了"},
    ]
    # text 协议不回传 reasoning / 结构化 tool_calls。
    assert all("reasoning_content" not in m for m in result.messages)
    assert all("tool_calls" not in m for m in result.messages)
    # 未知 role 被显式丢弃
    assert any(
        d.source_kind.startswith("system") and d.action == ctx.ACTION_DROP
        for d in result.decisions
    )

    # 策略表：每类事件都声明了 enter/summarize/drop；未知事件默认 drop。
    assert {p.action for p in ctx.EVENT_PROJECTION_POLICY.values()} <= {
        ctx.ACTION_ENTER,
        ctx.ACTION_SUMMARIZE,
        ctx.ACTION_DROP,
    }
    assert ctx.EVENT_PROJECTION_POLICY["assistant.thinking"].action == ctx.ACTION_DROP
    assert ctx.EVENT_PROJECTION_POLICY["assistant.thinking"].reason
    assert ctx.EVENT_PROJECTION_POLICY["tool.artifact"].action == ctx.ACTION_SUMMARIZE
    assert ctx.EVENT_PROJECTION_POLICY["assistant.text_delta"].action == ctx.ACTION_DROP
    assert ctx.EVENT_PROJECTION_POLICY["tool.step_finished"].action == ctx.ACTION_DROP

    events = [
        {"id": "e1", "type": "assistant.thinking", "session_seq": 3},
        {"id": "e2", "type": "tool.artifact", "session_seq": 4},
        {"id": "e3", "type": "some.future.event", "session_seq": 5},
    ]
    with_events = ctx.project_canonical_context(messages, native=False, events=events)
    by_event = {d.source_id: d for d in with_events.decisions if d.source == "event"}
    assert by_event["e1"].action == ctx.ACTION_DROP
    assert by_event["e2"].action == ctx.ACTION_SUMMARIZE
    # 未知事件不能静默进入 outbound
    assert by_event["e3"].action == ctx.ACTION_DROP
    assert by_event["e3"].reason == ctx.UNKNOWN_EVENT_POLICY.reason
    # 事件不产生额外消息
    assert with_events.messages == result.messages


def test_projector_native_pairs_tool_calls_and_reasoning_echo():
    messages = [
        _msg(1, "user", "查一下"),
        _msg(
            2,
            "assistant",
            "",
            kind="tool_call",
            payload={
                "tool_calls": [
                    _call("call_good", "read_progress"),
                    _call("call_missing", "missing_tool"),
                ],
                "reasoning_content": "先读进度",
            },
        ),
        _msg(3, "tool", "进度完成 30%", kind="tool_result", tool_call_id="call_good"),
        _msg(
            4, "tool", "孤儿结果不能进", kind="tool_result", tool_call_id="call_orphan"
        ),
        _msg(5, "assistant", "好了", payload={"reasoning_content": "收尾思考"}),
        _msg(
            6,
            "assistant",
            "没有结果的一次调用",
            kind="tool_call",
            payload={"tool_calls": [_call("call_no_result", "read_outline")]},
        ),
    ]

    payload_before = json.loads(messages[1]["payload_json"])
    with_echo = ctx.project_canonical_context(
        messages, native=True, echo_reasoning=True, current_run_id="r1"
    )
    assert with_echo.messages == [
        {"role": "user", "content": "查一下"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [_call("call_good", "read_progress")],
            "reasoning_content": "先读进度",
        },
        {"role": "tool", "tool_call_id": "call_good", "content": "进度完成 30%"},
        {"role": "assistant", "content": "好了", "reasoning_content": "收尾思考"},
        {"role": "assistant", "content": "没有结果的一次调用"},
    ]
    assert "孤儿结果不能进" not in json.dumps(with_echo.messages, ensure_ascii=False)
    # 未配对调用的 tool_call 被过滤，只剩 assistant 文本。
    no_result_row = next(
        d
        for d in with_echo.decisions
        if d.source_id == "m6" and d.action == ctx.ACTION_ENTER
    )
    assert no_result_row.reason == "native_tool_call_unpaired_text_only"
    # 原始输入不被投影器修改
    assert json.loads(messages[1]["payload_json"]) == payload_before
    assert payload_before["reasoning_content"] == "先读进度"

    without_echo = ctx.project_canonical_context(
        messages, native=True, echo_reasoning=False, current_run_id="r1"
    )
    assert all("reasoning_content" not in m for m in without_echo.messages)
    # tool_calls 配对仍然保留
    assert any(m.get("tool_calls") for m in without_echo.messages)


def test_projector_cross_turn_does_not_replay_historical_tool_calls():
    messages = [
        _msg(1, "user", "上一轮问题", run_id="r1"),
        _msg(
            2,
            "assistant",
            "上一轮先查",
            kind="tool_call",
            run_id="r1",
            payload={
                "tool_calls": [_call("old_call", "read_progress")],
                "reasoning_content": "上一轮思考",
            },
        ),
        _msg(
            3,
            "tool",
            "上一轮工具结果",
            kind="tool_result",
            run_id="r1",
            tool_call_id="old_call",
        ),
        _msg(4, "assistant", "上一轮答复", run_id="r1"),
        _msg(5, "user", "这一轮问题", run_id="r2"),
        _msg(
            6,
            "assistant",
            "",
            kind="tool_call",
            run_id="r2",
            payload={
                "tool_calls": [_call("new_call", "read_outline")],
                "reasoning_content": "这一轮思考",
            },
        ),
        _msg(
            7,
            "tool",
            "这一轮工具结果",
            kind="tool_result",
            run_id="r2",
            tool_call_id="new_call",
        ),
        _msg(8, "assistant", "这一轮答复", run_id="r2"),
    ]

    # 默认取最近一轮 r2；r1 的 tool_calls/tool 结果不回传，只保留文本。
    result = ctx.project_canonical_context(messages, native=True, echo_reasoning=True)
    assert result.messages == [
        {"role": "user", "content": "上一轮问题"},
        {
            "role": "assistant",
            "content": "上一轮先查",
            "reasoning_content": "上一轮思考",
        },
        {"role": "assistant", "content": "上一轮答复"},
        {"role": "user", "content": "这一轮问题"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [_call("new_call", "read_outline")],
            "reasoning_content": "这一轮思考",
        },
        {"role": "tool", "tool_call_id": "new_call", "content": "这一轮工具结果"},
        {"role": "assistant", "content": "这一轮答复"},
    ]
    # 历史 tool 行被丢弃、历史 assistant tool_call 行降为纯文本。
    codes = {
        (d.source_kind, d.reason) for d in result.decisions if d.source == "message"
    }
    assert ("assistant.tool_call", "cross_turn_tool_history_text_only") in codes
    assert ("tool.tool_result", "orphan_tool_result") in codes
    assert "old_call" not in json.dumps(result.messages, ensure_ascii=False)
    assert "上一轮工具结果" not in json.dumps(result.messages, ensure_ascii=False)

    # 显式切回 r1 时，r2 反而不应带 tool_calls。
    r1_result = ctx.project_canonical_context(
        messages, native=True, current_run_id="r1"
    )
    r1_calls = [
        t["id"] for m in r1_result.messages for t in (m.get("tool_calls") or [])
    ]
    assert r1_calls == ["old_call"]

    # 兼容开关保留旧 builder“全量 native tool 历史”行为（供对照/golden）。
    legacy_shape = ctx.project_canonical_context(
        messages, native=True, include_cross_turn_tools=True
    )
    all_calls = [
        t["id"] for m in legacy_shape.messages for t in (m.get("tool_calls") or [])
    ]
    assert all_calls == ["old_call", "new_call"]


def test_projector_current_run_follows_new_run_when_queued_user_has_no_run_id():
    messages = [
        _msg(1, "user", "上一轮", run_id="r1"),
        _msg(
            2,
            "assistant",
            "",
            kind="tool_call",
            run_id="r1",
            payload={"tool_calls": [_call("old", "read_progress")]},
        ),
        _msg(
            3, "tool", "old-result", kind="tool_result", run_id="r1", tool_call_id="old"
        ),
        _msg(4, "assistant", "上一轮答复", run_id="r1"),
        # 排队提交的 user 行在开跑前没有 run_id
        _msg(5, "user", "排队的问题", run_id=""),
        _msg(
            6,
            "assistant",
            "",
            kind="tool_call",
            run_id="r2",
            payload={"tool_calls": [_call("new", "read_outline")]},
        ),
        _msg(
            7, "tool", "new-result", kind="tool_result", run_id="r2", tool_call_id="new"
        ),
    ]
    result = ctx.project_canonical_context(messages, native=True)
    call_ids = [t["id"] for m in result.messages for t in (m.get("tool_calls") or [])]
    # 当前轮应是 r2（新 run），而不是因 user 行缺 run_id 回退到 r1。
    assert call_ids == ["new"]
    assert {
        "role": "tool",
        "tool_call_id": "new",
        "content": "new-result",
    } in result.messages


def test_projector_compaction_latest_summary_artifact_boundary_and_events():
    messages = [
        _msg(1, "user", "body-1", run_id="r1"),
        _msg(2, "assistant", "body-2", run_id="r1"),
        _msg(3, "user", "body-3", run_id="r1"),
        _msg(4, "assistant", "body-4", run_id="r1"),
        _msg(5, "user", "body-5", run_id="r2"),
    ]
    compactions = [
        {
            "id": "cmp-old",
            "covered_through_seq": 2,
            "summary_text": "OLD-SUMMARY",
            "working_state": "OLD-STATE",
            "model": "deepseek-chat",
        },
        {
            "id": "cmp-new",
            "covered_through_seq": 4,
            "summary_text": "LATEST-SUMMARY",
            "working_state": "LATEST-STATE",
            "model": "deepseek-chat",
        },
    ]
    artifact_payload = {
        "title": "T" * 500,
        "secret_body": "ARTIFACT-SECRET-BODY-DO-NOT-PROJECT",
    }
    artifacts = [
        {
            "id": "artifact-1",
            "kind": "plan_snapshot",
            "message_id": "m2",
            "target_key": "plan-1",
            "target_version": "v3",
            "status": "read_only",
            "payload_json": json.dumps(artifact_payload, ensure_ascii=False),
        },
        {
            "id": "artifact-2",
            "kind": "card",
            "message_id": "m3",
            "status": "adopted",
            "payload_json": json.dumps({"title": "短标题"}, ensure_ascii=False),
        },
    ]
    events = [
        {"id": "ev1", "type": "assistant.thinking", "session_seq": 4},
        {"id": "ev2", "type": "tool.artifact", "session_seq": 4},
        {"id": "ev3", "type": "not.a.real.event", "session_seq": 4},
    ]

    result = ctx.project_canonical_context(
        messages,
        compactions=compactions,
        artifacts=artifacts,
        events=events,
        native=True,
    )

    assert result.covered_through_seq == 4
    assert result.compaction_id == "cmp-new"
    # [最新摘要块] 在最前；被覆盖的 1..4 不再出现，未覆盖的 5 原样在尾部。
    assert result.messages[0]["role"] == "user"
    summary_block = result.messages[0]["content"]
    assert "<compacted-history>" in summary_block
    assert "LATEST-SUMMARY" in summary_block
    assert "LATEST-STATE" in summary_block
    assert "OLD-SUMMARY" not in summary_block
    assert result.messages[1:] == [{"role": "user", "content": "body-5"}]
    dumped = json.dumps(result.messages, ensure_ascii=False)
    for covered_body in ("body-1", "body-2", "body-3", "body-4"):
        assert covered_body not in dumped
    # 被覆盖消息的判决记为 summarize；旧 compaction 记为 drop。
    covered = [
        d
        for d in result.decisions
        if d.source == "message" and d.action == ctx.ACTION_SUMMARIZE
    ]
    assert {d.seq for d in covered} == {1, 2, 3, 4}
    assert any(
        d.source == "compaction"
        and d.source_id == "cmp-old"
        and d.action == ctx.ACTION_DROP
        for d in result.decisions
    )

    # artifact payload 不进 prompt，只保留有界引用摘要（read_artifact 可读）。
    assert "ARTIFACT-SECRET-BODY-DO-NOT-PROJECT" not in dumped
    assert result.artifact_refs == [
        {
            "id": "artifact-1",
            "kind": "plan_snapshot",
            "target_key": "plan-1",
            "target_version": "v3",
            "status": "read_only",
            "message_id": "m2",
            "message_seq": 2,
            "title": "T" * (ctx.ARTIFACT_TITLE_MAX_CHARS - 1) + "…",
        },
        {
            "id": "artifact-2",
            "kind": "card",
            "target_key": None,
            "target_version": None,
            "status": "adopted",
            "message_id": "m3",
            "message_seq": 3,
            "title": "短标题",
        },
    ]
    assert len(result.artifact_refs[0]["title"]) == ctx.ARTIFACT_TITLE_MAX_CHARS
    assert all(
        d.action == ctx.ACTION_SUMMARIZE
        for d in result.decisions
        if d.source == "artifact"
    )

    # 空摘要（未完成 compaction）不覆盖任何消息。
    ignored = ctx.project_canonical_context(
        messages[:2],
        compactions=[
            {
                "id": "cmp-empty",
                "covered_through_seq": 2,
                "summary_text": "",
                "working_state": "",
            }
        ],
        native=False,
    )
    assert ignored.covered_through_seq == 0
    assert ignored.messages == [
        {"role": "user", "content": "body-1"},
        {"role": "assistant", "content": "body-2"},
    ]
    assert any(
        d.source == "compaction" and d.action == ctx.ACTION_DROP
        for d in ignored.decisions
    )


def test_projector_preserves_multimodal_content_parts_native_and_text_reads_them():
    parts = [
        {"type": "text", "text": "看看这张图"},
        {
            "type": "image_url",
            "image_url": {"url": "data:image/png;base64,AAAA", "detail": "high"},
        },
    ]
    messages = [
        {
            "id": "u1",
            "seq": 1,
            "role": "user",
            "kind": "text",
            "content": parts,
            "payload_json": json.dumps(
                {"attachments": [{"secret": "PAYLOAD-FIELD-MUST-NOT-LEAK"}]}
            ),
            "run_id": "r1",
        }
    ]

    native = ctx.project_canonical_context(messages, native=True)
    assert native.messages == [{"role": "user", "content": parts}]
    # 未知 payload 字段（图片附件等）不进入 outbound——只白名单字段。
    assert "PAYLOAD-FIELD-MUST-NOT-LEAK" not in json.dumps(
        native.messages, ensure_ascii=False
    )

    text = ctx.project_canonical_context(messages, native=False)
    assert text.messages == [{"role": "user", "content": "看看这张图\n[image]"}]


def test_projector_dynamic_suffix_goes_to_current_user_tail_and_is_preserved():
    messages = [
        _msg(1, "user", "第一轮", run_id="r1"),
        _msg(2, "assistant", "第一轮答复", run_id="r1"),
        _msg(3, "user", "第二轮", run_id="r2"),
    ]
    result = ctx.project_canonical_context(
        messages, native=True, dynamic_suffix="［当前页面：写作］"
    )
    assert result.messages[-1] == {
        "role": "user",
        "content": "第二轮\n［当前页面：写作］",
    }
    assert any(
        d.source == "dynamic" and d.action == ctx.ACTION_ENTER for d in result.decisions
    )
    # 不改写更早的 user/assistant 文本
    assert result.messages[0] == {"role": "user", "content": "第一轮"}


# ── 1.4 上下文容量：窗口/token 计费 ─────────────────────────────────


def test_context_window_multi_model_unknown_default_and_source():
    deepseek = ctx.resolve_context_window(
        model="deepseek-chat", provider="openai", vendor="deepseek"
    )
    assert (deepseek.window, deepseek.source) == (128_000, ctx.SOURCE_MODEL_TABLE)

    claude = ctx.resolve_context_window(
        model="claude-sonnet-4-20250514", provider="anthropic", vendor="anthropic"
    )
    assert claude.window == 200_000
    assert claude.source == ctx.SOURCE_MODEL_TABLE

    gemini = ctx.resolve_context_window(
        model="gemini-2.5-pro", provider="openai", vendor="gemini"
    )
    assert gemini.window == 1_048_576
    assert gemini.source == ctx.SOURCE_MODEL_TABLE

    # 不固定 128k：窗口跟模型切换变化。
    assert len({deepseek.window, claude.window, gemini.window}) == 3

    unknown = ctx.resolve_context_window(
        model="no-such-model-xyz-9000", provider="mystery", vendor="mystery"
    )
    assert unknown.window == ctx.UNKNOWN_MODEL_CONTEXT_WINDOW == 32_000
    assert unknown.source == ctx.SOURCE_UNKNOWN_MODEL_DEFAULT
    assert unknown.window != 128_000

    # 已知 provider 但模型不在模型表：明确落到 provider default 来源。
    by_provider = ctx.resolve_context_window(
        model="no-such-model-xyz-9000", provider="openai"
    )
    assert by_provider.window == 128_000
    assert by_provider.source == ctx.SOURCE_PROVIDER_DEFAULT

    # 显式窗口配置优先级最高。
    configured = ctx.resolve_context_window(
        configured_window=9_000,
        model="deepseek-chat",
        provider="openai",
        vendor="deepseek",
    )
    assert (configured.window, configured.source) == (9_000, ctx.SOURCE_CONFIGURED)

    # 调用方可注入额外模型表（测试/新模型上线用）。
    extra = ctx.resolve_context_window(
        model="my-extra-model",
        provider="mystery",
        model_windows={"my-extra": 77_777},
    )
    assert (extra.window, extra.source, extra.matched) == (
        77_777,
        ctx.SOURCE_MODEL_TABLE,
        "my-extra",
    )


def test_context_capacity_drops_after_compaction_projection():
    messages = [
        _msg(1, "user", "旧问题" * 2000, run_id="r1"),
        _msg(2, "assistant", "旧回答" * 2000, run_id="r1"),
        _msg(3, "user", "新问题", run_id="r2"),
    ]
    before_projection = ctx.project_canonical_context(messages, native=False)
    before = ctx.context_capacity(
        messages=before_projection.messages,
        model="deepseek-chat",
        provider="openai",
        vendor="deepseek",
    )
    after_projection = ctx.project_canonical_context(
        messages,
        compactions=[
            {
                "id": "cmp",
                "covered_through_seq": 2,
                "summary_text": "很短的新摘要",
                "working_state": "",
            }
        ],
        native=False,
    )
    after = ctx.context_capacity(
        messages=after_projection.messages,
        model="deepseek-chat",
        provider="openai",
        vendor="deepseek",
    )
    # 投影后的最新摘要块替代被覆盖的旧消息，容量估算随之下降。
    assert after["estimated_tokens"] < before["estimated_tokens"]
    assert after_projection.covered_through_seq == 2


def test_context_capacity_estimates_system_tools_prompt_and_history():
    messages = [
        {"role": "user", "content": "帮我改这一章"},
        {"role": "assistant", "content": "好的，我先读一下"},
        {"role": "tool", "tool_call_id": "c1", "content": "章节正文内容" * 100},
    ]
    system = "你是写作助手，遵守围栏纪律。" * 200
    tool = {
        "type": "function",
        "function": {
            "name": "read_progress",
            "description": "读取当前写作进度" * 100,
            "parameters": {
                "type": "object",
                "properties": {"x": {"type": "string"}},
            },
        },
    }
    dynamic = "［当前页面：写作］［作家画像：简洁］"

    bare = ctx.estimate_context_tokens(messages=messages)
    assert bare["system"] == 0 and bare["tools"] == 0 and bare["dynamic"] == 0
    assert bare["messages"] == compact_mod.estimate_tokens(messages)
    assert bare["total"] == bare["messages"]

    full = ctx.estimate_context_tokens(
        messages=messages,
        system=system,
        tools=[tool],
        dynamic_context=dynamic,
    )
    assert full["messages"] == bare["messages"]
    assert full["system"] == compact_mod.estimate_tokens(
        [{"role": "system", "content": system}]
    )
    assert full["tools"] == compact_mod.estimate_tokens([{"tools": [tool]}])
    assert full["dynamic"] == compact_mod.estimate_tokens(
        [{"role": "user", "content": dynamic}]
    )
    assert full["system"] > 0 and full["tools"] > 0 and full["dynamic"] > 0
    assert full["total"] == (
        full["system"] + full["tools"] + full["messages"] + full["dynamic"]
    )

    capacity = ctx.context_capacity(
        messages=messages,
        system=system,
        tools=[tool],
        dynamic_context=dynamic,
        model="deepseek-chat",
        provider="openai",
        vendor="deepseek",
    )
    assert capacity["estimated_tokens"] == full["total"]
    assert capacity["breakdown"] == full
    assert capacity["window"] == 128_000
    assert capacity["window_source"] == ctx.SOURCE_MODEL_TABLE
    assert capacity["estimator"] == "chars/4"
    assert capacity["threshold_tokens"] == int(0.8 * 128_000)
    assert capacity["should_compact"] is False
    assert capacity["remaining_tokens"] == 128_000 - full["total"]
    assert capacity["pct"] == round(full["total"] / 128_000 * 100, 1)
    assert capacity["ratio"] == full["total"] / 128_000
    # system/tools 真的计入总量（不是只统计 messages）。
    assert capacity["estimated_tokens"] > compact_mod.estimate_tokens(messages)

    # 小窗口模型：按 32k 窗口算触发线，不等到 128k。
    small = ctx.context_capacity(
        messages=[{"role": "user", "content": "字" * 60_000}],
        model="deepseek-chat",
        provider="openai",
        vendor="deepseek",
        configured_window=32_000,
    )
    assert small["window"] == 32_000
    assert small["window_source"] == ctx.SOURCE_CONFIGURED
    assert small["threshold_tokens"] == 25_600
    assert small["should_compact"] is True
    assert small["pct"] > 100
    # 1M 窗口沿用旧 compact 的 250k 上限阈值，不写死窗口值。
    huge = ctx.context_capacity(
        messages=[{"role": "user", "content": "hi"}],
        model="gemini-2.5-pro",
        provider="openai",
        vendor="gemini",
    )
    assert huge["window"] == 1_048_576
    assert huge["threshold_tokens"] == 250_000


# ── snapshot context_provider 注入 ───────────────────────────────────


def _new_engine(path):
    from sqlalchemy import event

    engine = create_async_engine(
        f"sqlite+aiosqlite:///{path}", connect_args={"check_same_thread": False}
    )

    @event.listens_for(engine.sync_engine, "connect")
    def _pragma(dbapi_connection, _connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA busy_timeout=15000")
        cursor.close()

    return engine


def _run(tmp_path, scenario, name="agent_context_service.db"):
    path = tmp_path / name

    async def _go():
        engine = _new_engine(path)
        try:
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            factory = async_sessionmaker(engine, expire_on_commit=False)
            await scenario(factory, tmp_path)
        finally:
            await engine.dispose()

    asyncio.run(_go())


async def _seed_session(factory, tmp_path) -> str:
    async with factory() as db:
        db.add(
            Novel(
                id="n1",
                user_id="u1",
                name="测试书",
                slug="n1",
                root_path=str(tmp_path / "novel-root"),
                ai_config_id="cfg1",
                ai_model="deepseek-chat",
            )
        )
        db.add(
            ApiConfig(
                id="cfg1",
                user_id="u1",
                name="deepseek",
                vendor="deepseek",
                api_format="openai",
                models=json.dumps(["deepseek-chat"]),
            )
        )
        await db.commit()
    async with factory() as db:
        row = await repo.create_session(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            make_current=True,
            now=datetime(2026, 1, 1, 12, 0, 0),
        )
        await db.commit()
        sid = row.id
    async with factory() as db:
        await repo.append_message(
            db,
            sid,
            role="user",
            kind="text",
            content="帮我看看目前的进度",
            run_id="r1",
            user_id="u1",
        )
        await repo.append_message(
            db,
            sid,
            role="assistant",
            kind="text",
            content="目前写到第三章。",
            run_id="r1",
            user_id="u1",
        )
        await db.commit()
    return sid


async def _snapshot_provider_scenario(factory, tmp_path):
    sid = await _seed_session(factory, tmp_path)

    async with factory() as db:
        cap = await ctx.context_capacity_provider(
            db=db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            session_id=sid,
        )
        assert cap is not None
        assert cap["window"] == 128_000
        assert cap["window_source"] == ctx.SOURCE_MODEL_TABLE
        assert cap["model"] == "deepseek-chat"
        assert cap["estimated_tokens"] == cap["breakdown"]["total"]
        # system prompt + tools schema + 历史消息都计入
        assert cap["breakdown"]["system"] > 0
        assert cap["breakdown"]["tools"] > 0
        assert cap["breakdown"]["messages"] > 0
        assert cap["should_compact"] is False
        assert 0 < cap["pct"] < 100
        assert cap["remaining_tokens"] == 128_000 - cap["estimated_tokens"]
        assert cap["threshold_tokens"] == 102_400

        snapshot_result = await snapshot.get_thread_snapshot(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            context_provider=ctx.context_capacity_provider,
        )
        assert snapshot_result.snapshot_required is False
        assert snapshot_result.snapshot is not None
        assert snapshot_result.snapshot["context_capacity"] == cap

        # session_id 省略时由线程 current_session_id 解析。
        cap_without_sid = await ctx.context_capacity_provider(
            db=db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
        )
        assert cap_without_sid == cap

        # 不存在的会话 / 清空会话：None，而不是抛错。
        assert (
            await ctx.context_capacity_provider(
                db=db,
                user_id="u1",
                novel_id="n1",
                thread_key="tab",
                session_id="missing-session",
            )
            is None
        )

    # 未知模型：明确保守默认 32k + 来源，不固定 128k。
    async with factory() as db:
        novel = await db.get(Novel, "n1")
        cfg = await db.get(ApiConfig, "cfg1")
        novel.ai_model = "totally-unknown-model"
        cfg.vendor = "mystery-vendor"
        cfg.api_format = "mystery-format"
        await db.commit()
    async with factory() as db:
        unknown = await ctx.context_capacity_provider(
            db=db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            session_id=sid,
        )
        assert unknown is not None
        assert unknown["window"] == ctx.UNKNOWN_MODEL_CONTEXT_WINDOW == 32_000
        assert unknown["window_source"] == ctx.SOURCE_UNKNOWN_MODEL_DEFAULT
        assert unknown["should_compact"] is False
        # 未知 provider 走 text harness → tools schema 不下发、不计 tools。
        assert unknown["breakdown"]["tools"] == 0
        assert unknown["breakdown"]["messages"] > 0

    # provider 自己抛错也不能让 snapshot 失败：槽位保持 None。
    async def broken_provider(**kwargs):
        raise RuntimeError("capacity failed")

    async with factory() as db:
        broken = await snapshot.get_thread_snapshot(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            context_provider=broken_provider,
        )
        assert broken.snapshot_required is False
        assert broken.snapshot is not None
        assert broken.snapshot["context_capacity"] is None

    # provider 调用内部异常（坏 db）同样返回 None，不向调用方抛。
    assert (
        await ctx.context_capacity_provider(
            db=object(),  # type: ignore[arg-type]
            user_id="u1",
            novel_id="n1",
            thread_key="tab",
            session_id=sid,
        )
        is None
    )


def test_snapshot_context_capacity_provider_injection_and_none_fallback(tmp_path):
    _run(tmp_path, _snapshot_provider_scenario)
