"""c-agent-context-compaction 4.1: fixed context golden (multi-turn projection + capacity).

Reads `tests/golden/agent_context_golden_v1.json` and compares the full outbound
message list (byte-for-byte field values) plus the capacity fields. The fixture
freezes the model/system-prompt/tool manifest versions; system and tool schema
costs are part of the same capacity estimate as durable messages.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from assistant import agent_context_service as ctx

GOLDEN_PATH = Path(__file__).parent / "golden" / "agent_context_golden_v1.json"
GOLDEN = json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))


def _project():
    return ctx.project_canonical_context(
        GOLDEN["messages"],
        compactions=GOLDEN["compactions"],
        native=GOLDEN["native"],
        echo_reasoning=GOLDEN["echo_reasoning"],
        current_run_id=GOLDEN["current_run_id"],
    )


def test_golden_projection_exact_messages_and_hashes():
    projection = _project()
    assert projection.messages == GOLDEN["expected"]["messages"]
    # The first block is the latest valid manual compaction summary, covering old
    # turns only; the current run's native tool pair + reasoning is kept.
    assert projection.messages[0]["role"] == "user"
    assert "<compacted-history>" in projection.messages[0]["content"]
    assert "第二轮摘要 SUMMARY-2" in projection.messages[0]["content"]
    assert any(
        "第三轮工具调用" in str(m.get("content") or "")
        for m in projection.messages
    )
    assert any(m.get("role") == "tool" for m in projection.messages)
    assert any(
        m.get("reasoning_content") == "第三轮思考" for m in projection.messages
    )
    # Fixed prompt/tool manifest versions are pinned by their canonical hashes.
    assert (
        hashlib.sha256(GOLDEN["system"].encode("utf-8")).hexdigest()
        == GOLDEN["expected"]["system_prompt_hash"]
    )
    assert (
        ctx.hash_tool_manifest(GOLDEN["tools"])
        == GOLDEN["expected"]["tool_manifest_hash"]
    )
    assert GOLDEN["prompt_version"] == "golden-system-v1"


def test_golden_capacity_matches_and_includes_system_and_tools():
    projection = _project()
    capacity = ctx.context_capacity(
        messages=projection.messages,
        system=GOLDEN["system"],
        tools=GOLDEN["tools"],
        model=GOLDEN["model"],
        provider=GOLDEN["provider"],
        vendor=GOLDEN["vendor"],
    )
    assert capacity == GOLDEN["expected"]["capacity"]
    assert capacity["breakdown"]["system"] > 0
    assert capacity["breakdown"]["tools"] > 0
    assert capacity["estimated_tokens"] == sum(
        capacity["breakdown"][key]
        for key in ("system", "tools", "messages", "dynamic")
    )
    # Dropping system/tools strictly lowers the estimate: they are not silently
    # ignored by the budget used for automatic compaction decisions.
    without = ctx.context_capacity(
        messages=projection.messages,
        model=GOLDEN["model"],
        provider=GOLDEN["provider"],
        vendor=GOLDEN["vendor"],
    )
    assert capacity["estimated_tokens"] > without["estimated_tokens"]
    assert capacity["estimated_tokens"] - without["estimated_tokens"] == (
        capacity["breakdown"]["system"] + capacity["breakdown"]["tools"]
    )
