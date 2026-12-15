"""c-agent-context-compaction 4.2 boundary matrix.

Focused projector/capacity matrix: two compactions, imported legacy zero
boundaries, long user messages, native tool pairing, image/reasoning fields by
provider capability, context-window switching, and missing provider usage.
"""

from __future__ import annotations

import json

from ai_providers.profiles import capabilities_for
from assistant import agent_compaction_service as compaction_service
from assistant import agent_context_service as ctx
from models.agent_runtime import AgentContextSource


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
) -> dict:
    return {
        "id": f"m{seq}",
        "seq": seq,
        "role": role,
        "kind": kind,
        "content": content,
        "payload_json": json.dumps(payload or {}, ensure_ascii=False),
        "tool_call_id": tool_call_id,
        "run_id": run_id,
    }


def test_matrix_two_compactions_latest_summary_and_legacy_zero_boundary():
    messages = [
        _msg(1, "user", "第一轮"),
        _msg(2, "assistant", "第一轮答"),
        _msg(3, "user", "第二轮"),
        _msg(4, "assistant", "第二轮答"),
        _msg(5, "user", "第三轮"),
        _msg(6, "assistant", "第三轮答"),
    ]
    compactions = [
        {"id": "c1", "covered_through_seq": 2, "summary_text": "SUMMARY-1"},
        {"id": "c2", "covered_through_seq": 4, "summary_text": "SUMMARY-2"},
    ]
    result = ctx.project_canonical_context(messages, compactions=compactions)
    assert len(result.messages) == 3
    assert "<compacted-history>" in result.messages[0]["content"]
    assert "SUMMARY-2" in result.messages[0]["content"]
    assert "SUMMARY-1" not in result.messages[0]["content"]
    assert [m["content"] for m in result.messages[1:]] == ["第三轮", "第三轮答"]
    assert "第一轮" not in json.dumps(result.messages, ensure_ascii=False)
    assert "第二轮答" not in json.dumps(result.messages, ensure_ascii=False)

    # 2.4: legacy imported compaction keeps its summary text for audit but
    # covered_through_seq=0 must not hide any canonical message.
    legacy = [
        {
            "id": "legacy",
            "covered_through_seq": 0,
            "summary_text": "旧摘要只读历史，不作新边界",
        }
    ]
    untouched = ctx.project_canonical_context(messages, compactions=legacy)
    assert untouched.messages == [
        {"role": "user", "content": "第一轮"},
        {"role": "assistant", "content": "第一轮答"},
        {"role": "user", "content": "第二轮"},
        {"role": "assistant", "content": "第二轮答"},
        {"role": "user", "content": "第三轮"},
        {"role": "assistant", "content": "第三轮答"},
    ]
    assert all("<compacted-history>" not in str(m.get("content")) for m in untouched.messages)


def test_matrix_long_user_message_is_preserved_verbatim_and_estimated():
    long_text = "长" * 20_000
    result = ctx.project_canonical_context([_msg(1, "user", long_text)])
    assert result.messages == [{"role": "user", "content": long_text}]
    assert len(result.messages[0]["content"]) == 20_000
    cap = ctx.context_capacity(
        messages=result.messages,
        model="deepseek-chat",
        provider="openai",
        vendor="deepseek",
    )
    assert cap["breakdown"]["messages"] >= len(long_text) // 4
    assert cap["estimated_tokens"] >= cap["breakdown"]["messages"]


def test_matrix_tool_pairing_filters_orphans_and_keeps_paired_calls():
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
        _msg(4, "tool", "孤儿结果不能进", kind="tool_result", tool_call_id="call_orphan"),
        _msg(5, "assistant", "好了", payload={"reasoning_content": "收尾思考"}),
    ]
    result = ctx.project_canonical_context(
        messages, native=True, echo_reasoning=True, current_run_id="r1"
    )
    assert result.messages[0] == {"role": "user", "content": "查一下"}
    assistant_calls = [m for m in result.messages if m.get("tool_calls")]
    assert len(assistant_calls) == 1
    assert [c["id"] for c in assistant_calls[0]["tool_calls"]] == ["call_good"]
    tool_results = [m for m in result.messages if m.get("role") == "tool"]
    assert len(tool_results) == 1 and tool_results[0]["tool_call_id"] == "call_good"
    assert "孤儿结果不能进" not in json.dumps(result.messages, ensure_ascii=False)
    # The assistant message with an unpaired call must not leak orphan tool_calls.
    assert all(
        all(c["id"] != "call_missing" for c in (m.get("tool_calls") or []))
        for m in result.messages
    )


def test_matrix_image_and_reasoning_fields_follow_provider_capabilities():
    parts = [
        {"type": "text", "text": "看看这张图"},
        {
            "type": "image_url",
            "image_url": {"url": "data:image/png;base64,AAAA", "detail": "high"},
        },
    ]
    messages = [
        _msg(1, "user", parts),
        _msg(2, "assistant", "答复", payload={"reasoning_content": "内部思考"}),
    ]

    deepseek = capabilities_for(vendor="deepseek", provider="openai", model="deepseek-chat")
    other_openai = capabilities_for(vendor="openai", provider="openai", model="gpt-4o")
    anthropic = capabilities_for(vendor="anthropic", provider="anthropic")
    assert deepseek.native_tools and deepseek.reasoning_echo
    assert other_openai.native_tools and not other_openai.reasoning_echo
    assert not anthropic.native_tools

    echoed = ctx.project_canonical_context(
        messages, native=True, echo_reasoning=deepseek.reasoning_echo
    )
    assert echoed.messages[0]["content"] == parts
    assert echoed.messages[1]["reasoning_content"] == "内部思考"

    no_echo = ctx.project_canonical_context(
        messages, native=True, echo_reasoning=other_openai.reasoning_echo
    )
    assert no_echo.messages[0]["content"] == parts
    assert "reasoning_content" not in no_echo.messages[1]

    text = ctx.project_canonical_context(messages, native=False, echo_reasoning=True)
    assert text.messages[0]["content"] == "看看这张图\n[image]"
    assert "reasoning_content" not in text.messages[1]


def test_matrix_window_switch_changes_threshold():
    assert ctx.resolve_context_window(model="deepseek-chat", provider="openai", vendor="deepseek").window == 128_000
    assert ctx.resolve_context_window(model="claude-sonnet-4", provider="anthropic", vendor="anthropic").window == 200_000
    assert ctx.resolve_context_window(model="gemini-2.5-pro", provider="google", vendor="gemini").window == 1_048_576
    assert ctx.resolve_context_window(model="no-such-model", provider="", vendor="").window == ctx.UNKNOWN_MODEL_CONTEXT_WINDOW

    # Same estimate crosses the threshold for a small window but not a large one.
    messages = [{"role": "user", "content": "x" * 200_000}]
    small = ctx.context_capacity(
        messages=messages, model="no-such-model", provider="", vendor=""
    )
    large = ctx.context_capacity(
        messages=messages, model="gemini-2.5-pro", provider="google", vendor="gemini"
    )
    assert small["window"] == ctx.UNKNOWN_MODEL_CONTEXT_WINDOW
    assert large["window"] == 1_048_576
    assert small["threshold_tokens"] < large["threshold_tokens"]
    assert small["should_compact"] is True
    assert large["should_compact"] is False
    assert small["estimated_tokens"] == large["estimated_tokens"]


class _TrackerStub:
    def __init__(self) -> None:
        self.calls: list[tuple[int, int, object, str, str]] = []

    def record_model_usage(
        self, tokens_in: int, tokens_out: int, *, cost=None, operation="", model=""
    ) -> None:
        self.calls.append((tokens_in, tokens_out, cost, operation, model))


def test_matrix_provider_usage_missing_does_not_fabricate_or_break_estimate():
    tracker = _TrackerStub()
    compaction_service.usage_tracker_for_compaction(
        tracker, recorded_usage={}, model="deepseek-chat"
    )
    compaction_service.usage_tracker_for_compaction(
        tracker,
        recorded_usage={"tokens_in": 0, "tokens_out": 0},
        model="deepseek-chat",
    )
    assert tracker.calls == []
    # Missing usage still has a deterministic chars/4 estimate for capacity UI.
    cap = ctx.context_capacity(
        messages=[{"role": "user", "content": "没有 usage 锚点的估算"}],
        model="deepseek-chat",
        provider="openai",
        vendor="deepseek",
    )
    assert cap["estimator"] == "chars/4"
    assert cap["estimated_tokens"] > 0
    assert cap["window"] == 128_000

    compaction_service.usage_tracker_for_compaction(
        tracker,
        recorded_usage={"tokens_in": 11, "tokens_out": 7, "cost": 0.25},
        model="deepseek-chat",
    )
    assert tracker.calls == [(11, 7, 0.25, "assistant_compact", "deepseek-chat")]


def test_matrix_context_source_schema_defaults_are_declared():
    cols = AgentContextSource.__table__.columns
    assert {"content_ref_json", "rendered_text_encrypted", "rendered_text_bytes"} <= set(cols.keys())
    assert cols["content_ref_json"].nullable is True
    assert cols["rendered_text_encrypted"].nullable is True
    assert cols["rendered_text_bytes"].nullable is False
    assert cols["rendered_text_bytes"].server_default.arg == "0"
    # Python default aligns with the server default (ORM insert without the column).
    assert cols["rendered_text_bytes"].default.arg == 0


def test_matrix_new_context_uses_covered_seq_not_legacy_boundary_index():
    from assistant import compact as legacy_compact

    # The new projector/composer renders summaries from plain text parts (no legacy
    # boundary), byte-identical to the legacy block format.
    state = legacy_compact.CompactionState(
        boundary_index=99,
        summary_text="摘要",
        working_state="状态",
        user_messages=["用户问题"],
        user_messages_dropped=2,
    )
    assert legacy_compact.compacted_block_from_parts(
        summary_text="摘要",
        working_state="状态",
        user_messages=["用户问题"],
        user_messages_dropped=2,
    ) == legacy_compact.compacted_block(state)

    # 3.1 production modules for the new runtime must not mention/use boundary_index.
    from pathlib import Path

    for name in (
        "agent_context_service.py",
        "agent_compaction_service.py",
        "agent_loop_executor.py",
    ):
        source = (Path(__file__).parents[1] / "assistant" / name).read_text(
            encoding="utf-8"
        )
        assert "boundary_index" not in source, name
