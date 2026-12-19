"""Shared clarify→draft coordinator contract tests."""
from __future__ import annotations

import pytest

from assistant.draft_flow import (
    DraftAdapter,
    DraftOption,
    DraftSlot,
    DraftSpec,
    ask_slots,
    register_draft,
    run_choice,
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
    import assistant.tools_cards  # noqa: F401 - registers settings.arc/style
    import assistant.tools  # noqa: F401 - registers settings.world

    from assistant.draft_flow import draft_adapter_ids, get_draft_adapter

    ids = set(draft_adapter_ids())
    assert {
        "settings.intro",
        "settings.genre",
        "settings.character",
        "settings.character.bootstrap",
        "settings.world",
        "settings.arc",
        "settings.style",
        "settings.genre.core_promise",
        "settings.genre.forbidden_list",
        "settings.genre.cost_ratio",
        "settings.genre.battlefield",
    } <= ids
    assert get_draft_adapter("settings.intro").spec.id == "settings.intro"
    with pytest.raises(ValueError):
        register_draft(get_draft_adapter("settings.intro"))


@pytest.mark.asyncio
async def test_oneshot_adapter_never_opens_empty_question_and_reports_stage():
    from assistant.tools import ToolContext

    class OneCtx:
        def __init__(self):
            self.scratch = {}
            self.stages = []

        def runtime_report_progress(self, label):
            self.stages.append(label)

        async def runtime_ask_user_question(self, payload):
            raise AssertionError("zero-slot adapter must not open a question dock")

    adapter = DraftAdapter(
        id="test.oneshot",
        spec=DraftSpec(id="test.oneshot", slots=()),
        generate=_generate,
        stage="正在准备单次候选…",
    )
    ctx = OneCtx()
    result = await run_draft(ctx, adapter)
    assert result.ok is True
    assert context_result_meta(result) == {"answers": {}, "skipped": False}
    assert ctx.stages == ["正在准备单次候选…"]


def context_result_meta(result):
    return result.meta


@pytest.mark.asyncio
async def test_required_slots_retry_once_then_fail_instead_of_partial_generate():
    required = DraftAdapter(
        id="test.required.retry",
        spec=DraftSpec(
            id="test.required.retry",
            slots=(
                DraftSlot(id="identity", header="身份", question="什么身份？", required=True),
                DraftSlot(id="function", header="剧情功能", question="负责什么？", required=True),
            ),
            skip_policy="require_answers",
        ),
        generate=_generate,
    )
    asked = []

    async def first_only_identity(payload):
        asked.append([q["id"] for q in payload["questions"]])
        if len(asked) == 1:
            return ToolResult(
                ok=True,
                summary="用户已回答：",
                meta={
                    "user_question": {
                        "status": "answered",
                        "answers": [
                            {"question_id": "identity", "selected": [], "custom": "账房先生"}
                        ],
                    }
                },
            )
        return ToolResult(
            ok=True,
            summary="用户已回答：",
            meta={
                "user_question": {
                    "status": "answered",
                    "answers": [
                        {"question_id": "function", "selected": [], "custom": "提供线索"}
                    ],
                }
            },
        )

    result = await run_draft(Ctx(waiter=first_only_identity), required)
    assert asked == [["identity", "function"], ["function"]]
    assert result.ok is True
    assert result.meta == {
        "answers": {"identity": "账房先生", "function": "提供线索"},
        "skipped": False,
    }

    async def skips_function(payload):
        asked.append([q["id"] for q in payload["questions"]])
        if len(asked) == 3:
            return ToolResult(
                ok=True,
                summary="用户已回答：",
                meta={
                    "user_question": {
                        "status": "answered",
                        "answers": [
                            {"question_id": "identity", "selected": [], "custom": "账房先生"}
                        ],
                    }
                },
            )
        return ToolResult(
            ok=True,
            summary="用户已回答：",
            meta={"user_question": {"status": "skipped", "answers": []}},
        )

    result = await run_draft(Ctx(waiter=skips_function), required)
    assert result.ok is False
    assert result.card is None
    assert "剧情功能" in result.summary


@pytest.mark.asyncio
async def test_supplied_partial_answers_trigger_required_followup():
    required = DraftAdapter(
        id="test.required.partial",
        spec=DraftSpec(
            id="test.required.partial",
            slots=(
                DraftSlot(id="identity", question="什么身份？", required=True),
                DraftSlot(id="name", question="名字？"),
            ),
            skip_policy="require_answers",
        ),
        generate=_generate,
    )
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
                        {"question_id": "identity", "selected": [], "custom": "账房先生"}
                    ],
                }
            },
        )

    result = await run_draft(Ctx(waiter=waiter), required, supplied={"name": "周伯"})
    assert [q["id"] for q in asked["questions"]] == ["identity"]
    assert result.meta == {
        "answers": {"name": "周伯", "identity": "账房先生"},
        "skipped": False,
    }


CHOICE_SPEC = DraftSpec(
    id="test.choice",
    slots=(
        DraftSlot(
            id="scope",
            header="范围",
            question="这次怎么处理？",
            options=(
                DraftOption("重写", "清空重写", id="rewrite"),
                DraftOption("续写", "保留现有", id="continue"),
            ),
            allow_custom=False,
            multiple=False,
            required=True,
        ),
    ),
    skip_policy="require_answers",
)


@pytest.mark.asyncio
async def test_ask_slots_returns_normalized_answers_without_generate():
    async def waiter(payload):
        assert [q["id"] for q in payload["questions"]] == ["detail"]
        return ToolResult(
            ok=True,
            summary="用户已回答：",
            meta={
                "user_question": {
                    "status": "answered",
                    "answers": [
                        {"question_id": "detail", "selected": [], "custom": "补一句"}
                    ],
                }
            },
        )

    outcome = await ask_slots(
        Ctx(waiter=waiter),
        DraftSpec(id="test.slots", slots=(DraftSlot(id="detail", question="补充？"),)),
    )
    assert outcome.failure is None
    assert outcome.answers == {"detail": "补一句"}
    assert outcome.skipped is False


@pytest.mark.asyncio
async def test_run_choice_maps_ui_label_to_option_id_and_can_skip_dock_with_explicit_input():
    from assistant.draft_flow import run_choice

    async def waiter(payload):
        question = payload["questions"][0]
        assert question["id"] == "scope"
        assert question["allow_custom"] is False
        assert [o["label"] for o in question["options"]] == ["重写", "续写"]
        return ToolResult(
            ok=True,
            summary="用户已回答：",
            meta={
                "user_question": {
                    "status": "answered",
                    "answers": [{"question_id": "scope", "selected": ["续写"]}],
                }
            },
        )

    result = await run_choice(Ctx(waiter=waiter), CHOICE_SPEC)
    assert result.failure is None
    assert result.value == "continue"
    assert result.label == "续写"

    supplied = await run_choice(
        Ctx(waiter=None), CHOICE_SPEC, supplied={"scope": "continue"}
    )
    assert supplied.failure is None
    assert supplied.value == "continue"
    assert supplied.label == "续写"


@pytest.mark.asyncio
async def test_run_choice_skip_or_invalid_never_picks_default_action():
    from assistant.draft_flow import run_choice

    async def waiter(payload):
        return ToolResult(
            ok=True,
            summary="用户跳过了这个问题。",
            meta={"user_question": {"status": "skipped", "answers": []}},
        )

    skipped = await run_choice(Ctx(waiter=waiter), CHOICE_SPEC)
    assert skipped.failure is not None and skipped.failure.ok is False
    assert skipped.skipped is True
    assert "跳过" in skipped.failure.summary

    invalid = await run_choice(Ctx(waiter=None), CHOICE_SPEC, supplied={"scope": "随便"})
    assert invalid.failure is not None
    assert not invalid.failure.ok
    assert "有效选项" in invalid.failure.summary

    free_form = DraftSpec(
        id="bad.choice",
        slots=(DraftSlot(id="scope", question="随便说？"),),
    )
    bad = await run_choice(Ctx(waiter=None), free_form)
    assert bad.failure is not None
    assert "固定选项" in bad.failure.summary


@pytest.mark.asyncio
async def test_run_draft_reports_real_stage_before_generate_and_helper_swallows_errors():
    from assistant.tools import ToolContext, report_tool_progress

    progress: list[str] = []

    async def generate(ctx, answers, skipped):
        progress.append("generate")
        return ToolResult(ok=True, summary="done", meta={"answers": dict(answers)})

    adapter = DraftAdapter(
        id="test.stage",
        spec=SPEC,
        generate=generate,
        stage="正在生成示例候选…",
    )
    ctx = Ctx(waiter=None)
    ctx.runtime_report_progress = lambda label: progress.append(label)
    result = await run_draft(ctx, adapter, supplied={"choice": "甲"})
    assert result.ok
    assert progress == ["正在生成示例候选…", "generate"]

    broken = ToolContext(
        novel_id="n", root_path="/tmp/n", user_id="u",
        runtime_report_progress=lambda _label: (_ for _ in ()).throw(RuntimeError("bus down")),
    )
    report_tool_progress(broken, "stage")  # best-effort: never raises


@pytest.mark.asyncio
async def test_world_topic_missing_uses_shared_fixed_choice_before_capability_call():
    from assistant.tools import _draft_worldbuilding

    asked = {}

    async def waiter(payload):
        question = payload["questions"][0]
        asked["question"] = question
        return ToolResult(
            ok=True,
            summary="用户跳过了这个问题。",
            meta={"user_question": {"status": "skipped", "answers": []}},
        )

    ctx = Ctx(waiter=waiter)
    res = await _draft_worldbuilding(ctx, topic="")
    assert res.ok is False
    assert "跳过" in res.summary
    assert asked["question"]["id"] == "topic"
    assert asked["question"]["allow_custom"] is False
    labels = [o["label"] for o in asked["question"]["options"]]
    assert "力量体系" in labels and "世界铁律" in labels


@pytest.mark.asyncio
async def test_volume_expand_missing_line_asks_shared_open_question():
    from assistant.tools_cards import _draft_volume_expand

    asked = {}

    async def waiter(payload):
        question = payload["questions"][0]
        asked["question"] = question
        return ToolResult(
            ok=True,
            summary="用户跳过了这个问题。",
            meta={"user_question": {"status": "skipped", "answers": []}},
        )

    ctx = Ctx(waiter=waiter)
    res = await _draft_volume_expand(ctx, line="")
    assert res.ok is False
    assert "跳过" in res.summary
    assert asked["question"]["id"] == "line"
    assert asked["question"]["allow_custom"] is True
