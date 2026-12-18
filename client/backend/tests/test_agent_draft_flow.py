"""Shared clarify→draft coordinator contract tests."""
from __future__ import annotations

import pytest

from assistant.draft_flow import (
    DraftAdapter,
    DraftOption,
    DraftSlot,
    DraftSpec,
    register_draft,
    run_draft,
)
from assistant.tools import ToolResult


class Ctx:
    def __init__(self, waiter=None):
        self.runtime_ask_user_question = waiter


SPEC = DraftSpec(
    id="test.demo",
    slots=(
        DraftSlot(
            id="choice",
            header="选一个",
            question="要哪个方向？",
            options=(DraftOption("甲", "第一个", recommended=True), DraftOption("乙")),
        ),
        DraftSlot(id="detail", question="有什么补充？", allow_custom=True),
    ),
)


async def _generate(ctx, answers, skipped):
    return ToolResult(ok=True, summary="generated", meta={"answers": dict(answers), "skipped": skipped})


ADAPTER = DraftAdapter(id="test.demo", spec=SPEC, generate=_generate)


@pytest.mark.asyncio
async def test_supplied_answers_skip_question_and_generate():
    ctx = Ctx(waiter=None)
    result = await run_draft(ctx, ADAPTER, supplied={"choice": "甲", "detail": "补一句"})
    assert result.ok
    assert result.meta == {"answers": {"choice": "甲", "detail": "补一句"}, "skipped": False}


@pytest.mark.asyncio
async def test_question_answer_is_mapped_back_to_slots_and_generated_in_same_call():
    asked = {}

    async def waiter(payload):
        asked["questions"] = payload["questions"]
        return ToolResult(
            ok=True,
            summary="用户已回答：",
            meta={
                "user_question": {
                    "status": "answered",
                    "answers": [
                        {"question_id": "choice", "selected": ["甲"]},
                        {"question_id": "detail", "selected": [], "custom": "想要紧张一点"},
                    ],
                }
            },
        )

    result = await run_draft(Ctx(waiter=waiter), ADAPTER)
    assert result.ok
    assert [q["id"] for q in asked["questions"]] == ["choice", "detail"]
    assert asked["questions"][0]["options"][0]["recommended"] is True
    assert result.meta == {
        "answers": {"choice": "甲", "detail": "想要紧张一点"},
        "skipped": False,
    }


@pytest.mark.asyncio
async def test_all_skipped_uses_skip_policy_or_requires_answers():
    async def skipped_waiter(payload):
        return ToolResult(
            ok=True,
            summary="用户跳过了这个问题。",
            meta={"user_question": {"status": "skipped", "answers": []}},
        )

    result = await run_draft(Ctx(waiter=skipped_waiter), ADAPTER)
    assert result.meta == {"answers": {}, "skipped": True}

    required = DraftAdapter(
        id="test.required",
        spec=DraftSpec(
            id="test.required",
            slots=(DraftSlot(id="choice", question="选哪个？", options=(DraftOption("甲"),)),),
            skip_policy="require_answers",
        ),
        generate=_generate,
    )
    result = await run_draft(Ctx(waiter=skipped_waiter), required)
    assert result.ok is False
    assert "跳过" in result.summary


@pytest.mark.asyncio
async def test_cancelled_question_does_not_generate():
    async def cancelled_waiter(payload):
        return ToolResult(
            ok=False,
            summary="用户没有回答就停止了。",
            meta={"user_question": {"status": "cancelled", "answers": []}},
        )

    result = await run_draft(Ctx(waiter=cancelled_waiter), ADAPTER)
    assert result.ok is False
    assert "没有回答就停止" in result.summary


def test_adapter_registry_is_explicit_and_rejects_duplicates():
    import assistant.tools_settings  # noqa: F401 - registers settings.intro

    from assistant.draft_flow import draft_adapter_ids, get_draft_adapter

    assert "settings.intro" in draft_adapter_ids()
    assert get_draft_adapter("settings.intro").spec.id == "settings.intro"
    with pytest.raises(ValueError):
        register_draft(get_draft_adapter("settings.intro"))
