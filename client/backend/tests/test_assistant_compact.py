"""compact 共享纯函数测试（v2 runtime summarizer / 阈值 / 溢出识别）。

旧 boundary_index 状态机（CompactionState / build_state / trim_state /
apply_to_outbound / remap_boundary）已随 v1 对话后端移除；v2 压缩状态与摘要
投影由 agent_compaction_service / agent_context_service 测试覆盖。
"""

import pytest

from assistant import compact as c


def _msg(role: str, content: str) -> dict:
    return {"role": role, "content": content}


def test_should_compact_threshold():
    # 128k 窗口 × 0.8 = 102400；cap 250k 不生效
    assert c.trigger_tokens(128_000) == 102_400
    # 1M 窗口被 cap 压到 250k（百万上下文模型提前压缩）
    assert c.trigger_tokens(1_000_000) == 250_000
    assert c.should_compact(102_400, 128_000) is True
    assert c.should_compact(102_399, 128_000) is False


def test_context_overflow_detection():
    assert c.is_context_overflow(RuntimeError("This model's maximum context length is 8192 tokens"))
    assert c.is_context_overflow(RuntimeError("prompt is too long: 300000 tokens > 200000"))
    assert not c.is_context_overflow(RuntimeError("connection reset"))


@pytest.mark.asyncio
async def test_summarize_span_returns_complete_fn_text():
    seen: list[tuple[str, str]] = []

    async def fake_complete(system: str, user_text: str) -> str:
        seen.append((system, user_text))
        return "## Primary request and intent\n继续写。"

    out = await c.summarize_span(fake_complete, [_msg("user", "继续写")])
    assert out.startswith("## Primary request and intent")
    assert seen and "继续写" in seen[0][1]


@pytest.mark.asyncio
async def test_summarize_span_rejects_empty_summary():
    async def fake_complete(system: str, user_text: str) -> str:
        return "   "

    with pytest.raises(RuntimeError, match="empty summary"):
        await c.summarize_span(fake_complete, [_msg("user", "继续写")])


def test_extract_working_state_reads_text_tool_metadata():
    span = [
        {
            "role": "assistant",
            "content": "",
            "_tool": {
                "name": "write_chapter_fields",
                "args": {"path": "vol-1-ch-2"},
                "result": "ok",
            },
        },
        {
            "role": "assistant",
            "content": "",
            "_tool": {"name": "read_progress", "args": {}, "result": "ok"},
        },
    ]
    state = c.extract_working_state(span)
    assert "vol-1-ch-2" in state
    assert "write_chapter_fields" in state and "read_progress" in state


def test_compacted_block_from_parts_renders_summary_and_users():
    block = c.compacted_block_from_parts(
        summary_text="摘要",
        working_state="状态",
        user_messages=["用户问题"],
        user_messages_dropped=2,
    )
    assert block.startswith("<compacted-history>")
    assert "摘要" in block and "状态" in block and "用户问题" in block
    assert "earlier user messages omitted" in block
    assert block.rstrip().endswith("</compacted-history>")


def test_compact_prompt_reads_prompt_pack(monkeypatch):
    """压缩提示词包优先；缺包回落 C 端兜底稿（改话术不用发 C 端）。"""
    from assistant import prompt_text

    def fake_layers(name, **values):
        return "包里的摘要契约", "包里的用户段：" + values["span"]

    monkeypatch.setattr(prompt_text, "layers", fake_layers)
    monkeypatch.setattr(prompt_text, "text", lambda name, fallback="": "包里的续跑契约")

    msgs = c.summarizer_messages([_msg("user", "继续写")])
    assert msgs[0]["content"] == "包里的摘要契约"
    assert msgs[1]["content"].startswith("包里的用户段：")
    assert c._continuation_contract() == "包里的续跑契约"

    # 缺包：system/user/continuation 都回落 C 端兜底
    monkeypatch.setattr(prompt_text, "layers", lambda *a, **k: None)
    monkeypatch.setattr(prompt_text, "text", lambda name, fallback="": fallback)
    msgs = c.summarizer_messages([_msg("user", "继续写")])
    assert msgs[0]["content"] == c.SUMMARY_SYSTEM_PROMPT
    assert c._continuation_contract() == c.CONTINUATION_CONTRACT
