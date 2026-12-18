"""Shared "clarify → draft" coordinator for assistant field tools.

A domain supplies a declarative ``DraftSpec`` (missing-info questions) and a
``DraftAdapter.generate`` callable (its own prompt/capability).  The shared
coordinator reuses the durable question service and the executor's existing
``runtime_ask_user_question`` waiter: missing answers become an ordinary
``agent_questions`` batch shown by QuestionComposer in the same run; no second
user message and no page-specific interview prose.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Mapping

from assistant import agent_question_service as question_service


@dataclass(frozen=True)
class DraftOption:
    label: str
    description: str = ""
    recommended: bool = False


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


async def run_draft(
    ctx: Any,
    adapter: DraftAdapter,
    *,
    supplied: Any = None,
    skipped: bool = False,
) -> Any:
    """Run ``clarify → generate`` for one adapter.

    Returns the domain ToolResult unchanged.  ``supplied`` answers skip the
    question phase (used by explicit retries / model-provided answers).  When
    the shared question batch is answered inside the same run, its answers are
    mapped back to slot ids and passed to ``adapter.generate``.
    """
    from assistant.tools import ToolResult

    clean = _supplied_answers(adapter.spec, supplied)
    if clean:
        return await adapter.generate(ctx, clean, False)
    if skipped:
        return await adapter.generate(ctx, {}, True)

    waiter = getattr(ctx, "runtime_ask_user_question", None)
    if waiter is None:
        return ToolResult(
            ok=False,
            summary="当前运行不能向用户提问，先不生成；请在可交互的会话里重试。",
        )

    try:
        questions = question_service.normalize_questions(adapter.spec.to_questions())
    except question_service.QuestionValidationError as exc:
        return ToolResult(ok=False, summary=f"提问格式不对：{exc}")

    try:
        result = await waiter({"questions": questions})
    except Exception:  # noqa: BLE001 - tool failures feed back to the model
        import logging

        logging.getLogger(__name__).exception("shared draft question failed")
        return ToolResult(ok=False, summary="提问没有完成，先不生成。")

    meta = getattr(result, "meta", None)
    row = meta.get("user_question") if isinstance(meta, dict) else None
    if not getattr(result, "ok", False) or not isinstance(row, dict):
        if isinstance(row, dict) and row.get("status") == question_service.STATUS_CANCELLED:
            return ToolResult(ok=False, summary="用户没有回答就停止了。")
        return ToolResult(
            ok=False,
            summary=getattr(result, "summary", "") or "提问没有完成，先不生成。",
        )

    status = str(row.get("status") or "")
    answers = _answers_from_question(adapter.spec, row.get("answers"))
    if status == question_service.STATUS_SKIPPED:
        if adapter.spec.skip_policy == "require_answers":
            return ToolResult(ok=False, summary="作家跳过了这些信息，先不生成。")
        return await adapter.generate(ctx, {}, True)
    if not answers:
        if adapter.spec.skip_policy == "require_answers":
            return ToolResult(ok=False, summary="作家没有给出有效回答，先不生成。")
        return await adapter.generate(ctx, {}, True)
    return await adapter.generate(ctx, answers, False)


__all__ = [
    "DraftAdapter",
    "DraftOption",
    "DraftSlot",
    "DraftSpec",
    "draft_adapter_ids",
    "get_draft_adapter",
    "register_draft",
    "run_draft",
]
