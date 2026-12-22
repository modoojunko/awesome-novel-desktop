"""Shared "clarify → draft" coordinator for assistant field tools.

A domain supplies a declarative ``DraftSpec`` (missing-info questions) and a
``DraftAdapter.generate`` callable (its own prompt/capability).  The shared
coordinator reuses the durable question service and the executor's existing
``runtime_ask_user_question`` waiter: missing answers become an ordinary
``agent_questions`` batch shown by QuestionComposer in the same run; no second
user message and no page-specific interview prose.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, replace
from typing import Any

from assistant import agent_question_service as question_service


@dataclass(frozen=True)
class DraftOption:
    label: str
    description: str = ""
    recommended: bool = False
    id: str = ""


@dataclass(frozen=True)
class DraftSlot:
    id: str
    question: str
    header: str = ""
    detail: str = ""
    options: tuple[DraftOption, ...] = ()
    multiple: bool = False
    allow_custom: bool = True
    required: bool = False
    skippable: bool = True

    def to_question(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "id": self.id,
            "question": self.question,
            "multiple": self.multiple,
            "allow_custom": self.allow_custom,
            "options": [
                {
                    "label": opt.label,
                    **({"description": opt.description} if opt.description else {}),
                    **({"recommended": True} if opt.recommended else {}),
                }
                for opt in self.options
            ],
        }
        if self.header:
            out["header"] = self.header
        if self.detail:
            out["detail"] = self.detail
        return out


@dataclass(frozen=True)
class DraftSpec:
    id: str
    slots: tuple[DraftSlot, ...]
    skip_policy: str = "use_defaults"  # use_defaults | require_answers

    def to_questions(self) -> list[dict[str, Any]]:
        return [slot.to_question() for slot in self.slots]


DraftGenerate = Callable[
    ["ToolContextLike", Mapping[str, str], bool], Awaitable[Any]
]


class ToolContextLike:
    """Typing marker only (ToolContext lives in tools.py; avoiding import cycle)."""


@dataclass(frozen=True)
class DraftAdapter:
    id: str
    spec: DraftSpec
    generate: DraftGenerate
    stage: str = ""


@dataclass(frozen=True)
class AskResult:
    """Outcome of the shared durable-question cycle."""

    answers: dict[str, str]
    skipped: bool = False
    failure: Any = None


@dataclass(frozen=True)
class ChoiceResult:
    """Outcome of a fixed single-choice decision."""

    value: str = ""
    label: str = ""
    skipped: bool = False
    failure: Any = None


_DRAFT_ADAPTERS: dict[str, DraftAdapter] = {}


def register_draft(adapter: DraftAdapter) -> None:
    if adapter.id in _DRAFT_ADAPTERS:
        raise ValueError(f"duplicate draft adapter: {adapter.id}")
    _DRAFT_ADAPTERS[adapter.id] = adapter


def get_draft_adapter(adapter_id: str) -> DraftAdapter:
    try:
        return _DRAFT_ADAPTERS[adapter_id]
    except KeyError as exc:
        raise KeyError(f"unknown draft adapter: {adapter_id}") from exc


def draft_adapter_ids() -> tuple[str, ...]:
    return tuple(_DRAFT_ADAPTERS)


def _answer_text(entry: Mapping[str, Any]) -> str:
    selected = [str(x) for x in entry.get("selected") or [] if str(x).strip()]
    custom = str(entry.get("custom") or "").strip()
    parts: list[str] = []
    if selected:
        parts.append("、".join(selected))
    if custom:
        parts.append(custom)
    return "；".join(parts)


def _answers_from_question(
    spec: DraftSpec, raw_answers: Any
) -> dict[str, str]:
    """Normalize question_service answers into slot-id → text inputs."""
    out: dict[str, str] = {}
    slot_ids = {slot.id for slot in spec.slots}
    if not isinstance(raw_answers, list):
        return out
    for entry in raw_answers:
        if not isinstance(entry, Mapping):
            continue
        qid = str(entry.get("question_id") or "").strip()
        if not qid or qid not in slot_ids:
            continue
        text = _answer_text(entry).strip()
        if text:
            out[qid] = text
    return out


def _supplied_answers(spec: DraftSpec, raw: Any) -> dict[str, str]:
    if not isinstance(raw, Mapping):
        return {}
    out: dict[str, str] = {}
    for slot in spec.slots:
        value = raw.get(slot.id)
        if isinstance(value, str) and value.strip():
            out[slot.id] = value.strip()
    return out


async def ask_slots(
    ctx: Any,
    spec: DraftSpec,
    *,
    supplied: Any = None,
    skipped: bool = False,
) -> AskResult:
    """Collect a DraftSpec's answers through the shared durable question dock.

    This is the single implementation of "create question → block in the
    current run → normalize answers → required follow-up".  ``run_draft`` and
    ``run_choice`` both build on it; domain adapters never talk to the
    question service directly.
    """
    from assistant.tools import ToolResult

    clean = _supplied_answers(spec, supplied)
    # A domain with no clarification slots is an explicit one-shot adapter:
    # it must not create an empty question dock (normalize_questions rejects
    # an empty batch). One-shot adapters still go through run_draft so the
    # shared stage/generate pipeline stays the only entry.
    if not spec.slots:
        return AskResult(answers={}, skipped=bool(skipped))
    required = [slot for slot in spec.slots if slot.required]
    if skipped and not clean:
        if spec.skip_policy == "require_answers" or required:
            return AskResult(
                answers={},
                skipped=True,
                failure=ToolResult(ok=False, summary="作家跳过了必填的信息，先不生成。"),
            )
        return AskResult(answers={}, skipped=True)

    def missing_slots() -> list[DraftSlot]:
        return [slot for slot in required if not clean.get(slot.id)]

    if not missing_slots() and clean:
        return AskResult(answers=clean)

    waiter = getattr(ctx, "runtime_ask_user_question", None)
    if waiter is None:
        return AskResult(
            answers={},
            failure=ToolResult(
                ok=False,
                summary="当前运行不能向用户提问，先不生成；请在可交互的会话里重试。",
            ),
        )

    async def ask(slots: list[DraftSlot]) -> tuple[dict[str, Any] | None, Any]:
        try:
            questions = question_service.normalize_questions(
                [slot.to_question() for slot in slots]
            )
        except question_service.QuestionValidationError as exc:
            return None, ToolResult(ok=False, summary=f"提问格式不对：{exc}")
        try:
            result = await waiter({"questions": questions})
        except Exception:  # noqa: BLE001 - tool failures feed back to the model
            import logging

            logging.getLogger(__name__).exception("shared draft question failed")
            return None, ToolResult(ok=False, summary="提问没有完成，先不生成。")
        meta = getattr(result, "meta", None)
        row = meta.get("user_question") if isinstance(meta, dict) else None
        if not getattr(result, "ok", False) or not isinstance(row, dict):
            if isinstance(row, dict) and row.get("status") == question_service.STATUS_CANCELLED:
                return None, ToolResult(ok=False, summary="用户没有回答就停止了。")
            return None, ToolResult(
                ok=False,
                summary=getattr(result, "summary", "") or "提问没有完成，先不生成。",
            )
        return row, None

    first_batch_done = False
    if not clean:
        row, failure = await ask(list(spec.slots))
        first_batch_done = True
        if failure is not None:
            return AskResult(answers={}, failure=failure)
        status = str(row.get("status") or "")
        answers = _answers_from_question(spec, row.get("answers"))
        if status == question_service.STATUS_SKIPPED:
            if spec.skip_policy == "require_answers" or required:
                return AskResult(
                    answers={},
                    skipped=True,
                    failure=ToolResult(ok=False, summary="作家跳过了这些信息，先不生成。"),
                )
            return AskResult(answers={}, skipped=True)
        if not answers:
            if spec.skip_policy == "require_answers" or required:
                return AskResult(
                    answers={},
                    skipped=True,
                    failure=ToolResult(ok=False, summary="作家没有给出有效回答，先不生成。"),
                )
            return AskResult(answers={}, skipped=True)
        clean.update(answers)

    # Missing required fields get one retry after the first batch through the
    # same shared dock; never silently turn a half-filled character into a
    # confirmed draft.
    retries_left = 1
    missing = missing_slots()
    while missing:
        if first_batch_done:
            if retries_left <= 0:
                break
            retries_left -= 1
        row, failure = await ask(missing)
        first_batch_done = True
        if failure is not None:
            return AskResult(answers=clean, failure=failure)
        answers = _answers_from_question(spec, row.get("answers"))
        if answers:
            clean.update(answers)
        missing = missing_slots()
    if missing:
        labels = "、".join(slot.header or slot.id for slot in missing)
        return AskResult(
            answers=clean,
            failure=ToolResult(ok=False, summary=f"还缺必填信息：{labels}，先不生成。"),
        )
    return AskResult(answers=clean)


async def run_draft(
    ctx: Any,
    adapter: DraftAdapter,
    *,
    supplied: Any = None,
    skipped: bool = False,
) -> Any:
    """Run ``clarify → generate`` for one adapter.

    Returns the domain ToolResult unchanged.  ``supplied`` answers skip the
    initial question batch (used by explicit retries / model-provided
    answers); missing *required* slots still get a shared question batch.  If
    the writer skips a required slot in the first batch, it is asked once more
    before giving up instead of generating an incomplete artifact.
    """
    outcome = await ask_slots(
        ctx, adapter.spec, supplied=supplied, skipped=skipped
    )
    if outcome.failure is not None:
        return outcome.failure
    if adapter.stage:
        from assistant.tools import report_tool_progress

        report_tool_progress(ctx, adapter.stage)
    return await adapter.generate(ctx, outcome.answers, outcome.skipped)


async def run_choice(
    ctx: Any,
    spec: DraftSpec,
    *,
    supplied: Any = None,
) -> ChoiceResult:
    """Ask one fixed-choice decision in the shared dock and return its option id.

    Decisions are deliberately strict: one slot, fixed options only
    (``allow_custom=False``), always required.  Skipping or cancelling returns
    a readable failure so callers never pick a default destructive action
    without the writer's explicit answer.
    """
    from assistant.tools import ToolResult

    if len(spec.slots) != 1:
        return ChoiceResult(
            failure=ToolResult(ok=False, summary="决策规格必须且只能包含一个问题。")
        )
    slot = spec.slots[0]
    if not slot.options or slot.allow_custom or slot.multiple:
        return ChoiceResult(
            failure=ToolResult(
                ok=False, summary="决策问题必须是固定选项的单选，不能自由填写或多选。"
            )
        )
    effective = replace(
        spec,
        slots=(replace(slot, required=True, allow_custom=False, multiple=False),),
        skip_policy="require_answers",
    )
    outcome = await ask_slots(ctx, effective, supplied=supplied)
    if outcome.failure is not None:
        return ChoiceResult(skipped=outcome.skipped, failure=outcome.failure)
    raw = str(outcome.answers.get(slot.id) or "").strip()
    for option in slot.options:
        option_id = option.id or option.label
        if raw == option_id or raw == option.label:
            return ChoiceResult(value=option_id, label=option.label)
    return ChoiceResult(
        failure=ToolResult(
            ok=False,
            summary="没有选择有效选项，先不执行；请从固定选项里重新选择。",
        )
    )


__all__ = [
    "AskResult",
    "ChoiceResult",
    "DraftAdapter",
    "DraftOption",
    "DraftSlot",
    "DraftSpec",
    "ask_slots",
    "draft_adapter_ids",
    "get_draft_adapter",
    "register_draft",
    "run_choice",
    "run_draft",
]
