"""ask_user_question 的持久待回答/已回答记录。

一次工具调用是一批 ``questions``；运行中的工具在 executor 里等待，直到
``question_answer`` 命令把状态改为 answered/skipped，或 run 取消/收口时改为
cancelled。所有状态变化在同一事务追加 ``question.changed`` durable 事件；快照
同时带出本会话最近的 questions，断线/刷新后能恢复同一个选择面板。

这里刻意不放进 ``agent_interactions``：交互确认卡是写书前的语义确认（批准/
拒绝/修改文本），而 user question 的答案是工具返回值，需要被模型消费。
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from assistant import agent_repository as repo
from models.agent_runtime import AgentQuestion

EVENT_QUESTION_CHANGED = "question.changed"

STATUS_PENDING = "pending"
STATUS_ANSWERED = "answered"
STATUS_SKIPPED = "skipped"
STATUS_CANCELLED = "cancelled"
STATUSES = (STATUS_PENDING, STATUS_ANSWERED, STATUS_SKIPPED, STATUS_CANCELLED)

COMMAND_QUESTION_ANSWER = "question_answer"

MAX_QUESTIONS = 8
MAX_OPTIONS = 8
MAX_QUESTION_CHARS = 1000
MAX_DETAIL_CHARS = 8000
MAX_OPTION_LABEL_CHARS = 300
MAX_OPTION_DESCRIPTION_CHARS = 2000
MAX_CUSTOM_CHARS = 10000
MAX_ANSWERS_JSON_CHARS = 200_000


class QuestionServiceError(Exception):
    code = "question_error"


class QuestionNotFoundError(QuestionServiceError):
    code = "question_not_found"


class QuestionValidationError(QuestionServiceError):
    code = "invalid_question_payload"


class QuestionStateConflictError(QuestionServiceError):
    code = "question_state_conflict"


class QuestionRevisionConflictError(QuestionServiceError):
    code = "question_revision_conflict"


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _clean_text(value: Any, *, max_len: int, field: str) -> str:
    if not isinstance(value, str):
        raise QuestionValidationError(f"{field} 必须是字符串")
    text = value.strip()
    if len(text) > max_len:
        raise QuestionValidationError(f"{field} 超过 {max_len} 字符")
    return text


def normalize_questions(raw: Any) -> list[dict[str, Any]]:
    """校验模型传入的 questions，规范成稳定 snake_case shape。"""
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        raise QuestionValidationError("questions 必须是数组")
    if not 1 <= len(raw) <= MAX_QUESTIONS:
        raise QuestionValidationError(f"questions 需要 1..{MAX_QUESTIONS} 项")
    normalized: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for index, item in enumerate(raw):
        if not isinstance(item, Mapping):
            raise QuestionValidationError(f"questions[{index}] 必须是对象")
        raw_id = item.get("id")
        question_id = (
            _clean_text(raw_id, max_len=64, field=f"questions[{index}].id")
            if raw_id not in (None, "")
            else f"q{index + 1}"
        )
        if not question_id or question_id in seen_ids:
            raise QuestionValidationError("question id 不能为空或重复")
        seen_ids.add(question_id)
        question_text = _clean_text(
            item.get("question"), max_len=MAX_QUESTION_CHARS, field="question"
        )
        if not question_text:
            raise QuestionValidationError("question 不能为空")
        header = item.get("header")
        detail = item.get("detail")
        out: dict[str, Any] = {
            "id": question_id,
            "question": question_text,
            "multiple": item.get("multiple") is True,
            "allow_custom": item.get("allow_custom", True) is not False,
            "options": [],
        }
        if header not in (None, ""):
            out["header"] = _clean_text(
                header, max_len=120, field="question.header"
            )
        if detail not in (None, ""):
            out["detail"] = _clean_text(
                detail, max_len=MAX_DETAIL_CHARS, field="question.detail"
            )
        raw_options = item.get("options") or []
        if not isinstance(raw_options, Sequence) or isinstance(raw_options, (str, bytes)):
            raise QuestionValidationError("question.options 必须是数组")
        if len(raw_options) > MAX_OPTIONS:
            raise QuestionValidationError(f"question.options 最多 {MAX_OPTIONS} 项")
        seen_labels: set[str] = set()
        for raw_option in raw_options:
            if isinstance(raw_option, str):
                raw_option = {"label": raw_option}
            if not isinstance(raw_option, Mapping):
                raise QuestionValidationError("option 必须是对象或字符串")
            label = _clean_text(
                raw_option.get("label"),
                max_len=MAX_OPTION_LABEL_CHARS,
                field="option.label",
            )
            if not label:
                raise QuestionValidationError("option.label 不能为空")
            if label in seen_labels:
                raise QuestionValidationError("同一题的 option.label 不能重复")
            seen_labels.add(label)
            option: dict[str, Any] = {"label": label}
            description = raw_option.get("description")
            if description not in (None, ""):
                option["description"] = _clean_text(
                    description,
                    max_len=MAX_OPTION_DESCRIPTION_CHARS,
                    field="option.description",
                )
            if raw_option.get("recommended") is True:
                option["recommended"] = True
            out["options"].append(option)
        normalized.append(out)
    return normalized


def _loads_list(value: str | None) -> list[Any]:
    if not value:
        return []
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        return []
    return parsed if isinstance(parsed, list) else []


def question_to_dict(question: AgentQuestion) -> dict[str, Any]:
    return {
        "id": question.id,
        "session_id": question.session_id,
        "run_id": question.run_id,
        "tool_call_id": question.tool_call_id,
        "message_id": question.message_id,
        "status": question.status,
        "revision": int(question.revision or 0),
        "questions": _loads_list(question.questions_json),
        "answers": _loads_list(question.answers_json),
        "created_at": _iso(question.created_at),
        "updated_at": _iso(question.updated_at),
        "answered_at": _iso(question.answered_at),
        "answered_by": question.answered_by,
    }


def normalize_answers(
    questions: Sequence[Mapping[str, Any]], raw: Any
) -> list[dict[str, Any]]:
    if raw is None:
        return []
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        raise QuestionValidationError("answers 必须是数组")
    by_id = {str(q.get("id")): q for q in questions}
    normalized: list[dict[str, Any]] = []
    seen: set[str] = set()
    for answer in raw:
        if not isinstance(answer, Mapping):
            raise QuestionValidationError("answer 必须是对象")
        qid = answer.get("question_id", answer.get("id"))
        if not isinstance(qid, str) or qid not in by_id:
            raise QuestionValidationError(f"未知 question_id: {qid!r}")
        if qid in seen:
            raise QuestionValidationError(f"question_id 重复回答: {qid}")
        seen.add(qid)
        question = by_id[qid]
        raw_selected = answer.get("selected") or []
        if not isinstance(raw_selected, Sequence) or isinstance(
            raw_selected, (str, bytes)
        ):
            raise QuestionValidationError("answer.selected 必须是数组")
        options = {
            str(opt.get("label")) for opt in question.get("options") or [] if isinstance(opt, Mapping)
        }
        selected: list[str] = []
        for label in raw_selected:
            if not isinstance(label, str) or not label:
                raise QuestionValidationError("selected 的项目必须是选项 label")
            if label not in options:
                raise QuestionValidationError(f"选项不存在: {label!r}")
            if label not in selected:
                selected.append(label)
        if not question.get("multiple") and len(selected) > 1:
            raise QuestionValidationError("单选题只能选一个选项")
        custom_raw = answer.get("custom")
        custom = ""
        if custom_raw not in (None, ""):
            custom = _clean_text(
                custom_raw, max_len=MAX_CUSTOM_CHARS, field="answer.custom"
            )
            if not question.get("allow_custom", True):
                raise QuestionValidationError("这题不允许自定义回答")
        if not selected and not custom:
            continue
        item: dict[str, Any] = {"question_id": qid, "selected": selected}
        if custom:
            item["custom"] = custom
        normalized.append(item)
    return normalized


async def _emit_changed(db: AsyncSession, question: AgentQuestion) -> None:
    await repo.append_event(
        db,
        question.session_id,
        event_type=EVENT_QUESTION_CHANGED,
        payload_json=question_to_dict(question),
        run_id=question.run_id,
        user_id=question.user_id,
    )


async def create_question(
    db: AsyncSession,
    *,
    user_id: str,
    novel_id: str,
    thread_key: str,
    session_id: str,
    run_id: str,
    tool_call_id: str,
    message_id: str | None,
    questions: Any,
    now: datetime | None = None,
) -> AgentQuestion:
    normalized = normalize_questions(questions)
    timestamp = now or _utcnow()
    question = AgentQuestion(
        user_id=user_id,
        novel_id=novel_id,
        thread_key=thread_key,
        session_id=session_id,
        run_id=run_id,
        tool_call_id=tool_call_id,
        message_id=message_id,
        status=STATUS_PENDING,
        revision=1,
        questions_json=json.dumps(normalized, ensure_ascii=False, separators=(",", ":")),
        answers_json="[]",
        created_at=timestamp,
        updated_at=timestamp,
    )
    db.add(question)
    await db.flush()
    await _emit_changed(db, question)
    return question


async def get_question(
    db: AsyncSession, question_id: str, *, user_id: str | None = None
) -> AgentQuestion | None:
    row = await db.get(AgentQuestion, question_id)
    if row is None:
        return None
    if user_id is not None and row.user_id != user_id:
        return None
    return row


async def list_questions_for_session(
    db: AsyncSession, session_id: str, *, limit: int = 80
) -> list[AgentQuestion]:
    stmt = (
        select(AgentQuestion)
        .where(AgentQuestion.session_id == session_id)
        .order_by(AgentQuestion.created_at.desc(), AgentQuestion.id.desc())
        .limit(max(1, min(int(limit), 200)))
    )
    rows = (await db.execute(stmt)).scalars().all()
    return list(reversed(rows))


async def list_pending_for_run(db: AsyncSession, run_id: str) -> list[AgentQuestion]:
    stmt = (
        select(AgentQuestion)
        .where(
            AgentQuestion.run_id == run_id,
            AgentQuestion.status == STATUS_PENDING,
        )
        .order_by(AgentQuestion.created_at.asc(), AgentQuestion.id.asc())
    )
    return list((await db.execute(stmt)).scalars().all())


async def answer_question(
    db: AsyncSession,
    question_id: str,
    *,
    user_id: str,
    expected_revision: int,
    answers: Any,
    skipped: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    row = await get_question(db, question_id, user_id=user_id)
    if row is None:
        raise QuestionNotFoundError(f"问题不存在或不属于该用户: {question_id}")
    if row.status != STATUS_PENDING:
        raise QuestionStateConflictError(f"问题已处理: {row.status}")
    if int(row.revision or 0) != int(expected_revision):
        raise QuestionRevisionConflictError("问题版本已变化，请刷新后重试")
    normalized = [] if skipped else normalize_answers(_loads_list(row.questions_json), answers)
    timestamp = now or _utcnow()
    row.status = STATUS_SKIPPED if not normalized else STATUS_ANSWERED
    row.answers_json = json.dumps(normalized, ensure_ascii=False, separators=(",", ":"))
    row.revision = int(row.revision or 0) + 1
    row.updated_at = timestamp
    row.answered_at = timestamp
    row.answered_by = user_id
    await db.flush()
    await _emit_changed(db, row)
    return {"outcome": row.status, "applied": True, "question": question_to_dict(row)}


async def cancel_pending_for_run(
    db: AsyncSession, run_id: str, *, now: datetime | None = None
) -> list[AgentQuestion]:
    rows = await list_pending_for_run(db, run_id)
    timestamp = now or _utcnow()
    for row in rows:
        row.status = STATUS_CANCELLED
        row.revision = int(row.revision or 0) + 1
        row.updated_at = timestamp
        await db.flush()
        await _emit_changed(db, row)
    return rows


def format_answer_for_model(question: AgentQuestion) -> str:
    if question.status == STATUS_CANCELLED:
        return "用户没有回答这个问题就停止了。"
    if question.status == STATUS_SKIPPED:
        return "用户跳过了这个问题，没有给出答案。"
    questions = _loads_list(question.questions_json)
    answers = _loads_list(question.answers_json)
    answer_by_id = {
        str(item.get("question_id")): item
        for item in answers
        if isinstance(item, Mapping)
    }
    lines = ["用户已回答："]
    for question_item in questions:
        if not isinstance(question_item, Mapping):
            continue
        qid = str(question_item.get("id"))
        answer = answer_by_id.get(qid)
        if answer is None:
            continue
        label = str(question_item.get("header") or question_item.get("question") or qid)
        selected = [str(x) for x in answer.get("selected") or []]
        custom = str(answer.get("custom") or "")
        pieces = []
        if selected:
            pieces.append("、".join(selected))
        if custom:
            pieces.append(f"其他：{custom}" if selected else custom)
        if pieces:
            lines.append(f"- {label}：{'；'.join(pieces)}")
    if len(lines) == 1:
        return "用户没有给出有效答案。"
    return "\n".join(lines)


__all__ = [
    "COMMAND_QUESTION_ANSWER",
    "EVENT_QUESTION_CHANGED",
    "STATUS_ANSWERED",
    "STATUS_CANCELLED",
    "STATUS_PENDING",
    "STATUS_SKIPPED",
    "QuestionNotFoundError",
    "QuestionRevisionConflictError",
    "QuestionServiceError",
    "QuestionStateConflictError",
    "QuestionValidationError",
    "answer_question",
    "cancel_pending_for_run",
    "create_question",
    "format_answer_for_model",
    "get_question",
    "list_pending_for_run",
    "list_questions_for_session",
    "normalize_answers",
    "normalize_questions",
    "question_to_dict",
]
