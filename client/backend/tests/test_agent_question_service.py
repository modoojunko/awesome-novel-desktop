"""ask_user_question durable 状态机：校验、回答/跳过、revision/幂等与事件。"""

import asyncio
import json
from datetime import datetime

import pytest
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import models  # noqa: F401
from assistant import agent_question_service as svc
from assistant import agent_repository as repo
from assistant import agent_command_service as command_service
from db import Base
from models.agent_runtime import AgentEvent, AgentQuestion


def _engine(path):
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{path}", connect_args={"check_same_thread": False}
    )

    @event.listens_for(engine.sync_engine, "connect")
    def _pragma(dbapi_connection, _record):
        cur = dbapi_connection.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA busy_timeout=15000")
        cur.close()

    return engine


def _run(tmp_path, scenario):
    async def go():
        engine = _engine(tmp_path / "questions.db")
        try:
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            factory = async_sessionmaker(engine, expire_on_commit=False)
            await scenario(factory)
        finally:
            await engine.dispose()

    asyncio.run(go())


def _t(second=0):
    return datetime(2026, 1, 1, 12, 0, second)


QUESTIONS = [
    {
        "header": "主要看什么",
        "question": "往哪个方向拉？",
        "options": [
            {"label": "算无遗策的掌控感", "description": "每一步算清楚", "recommended": True},
            {"label": "有代价的算计", "description": "每次都付出代价"},
        ],
    },
    {
        "id": "cost",
        "question": "吃苦指数定多少？",
        "multiple": True,
        "options": ["5 分", "7 分", {"label": "8 分", "recommended": True}],
    },
]


def _questions_json():
    return json.dumps(QUESTIONS, ensure_ascii=False)


def test_normalize_questions_and_answers():
    normalized = svc.normalize_questions(QUESTIONS)
    assert normalized[0]["id"] == "q1"
    assert normalized[0]["options"][0]["recommended"] is True
    assert normalized[1]["id"] == "cost"
    assert normalized[1]["options"][2]["label"] == "8 分"
    assert normalized[1]["multiple"] is True

    answers = svc.normalize_answers(
        normalized,
        [
            {"question_id": "q1", "selected": ["算无遗策的掌控感"]},
            {"question_id": "cost", "selected": ["7 分", "8 分"], "custom": "再重一点"},
        ],
    )
    assert answers == [
        {"question_id": "q1", "selected": ["算无遗策的掌控感"]},
        {"question_id": "cost", "selected": ["7 分", "8 分"], "custom": "再重一点"},
    ]
    with pytest.raises(svc.QuestionValidationError):
        svc.normalize_answers(
            normalized,
            [{"question_id": "q1", "selected": ["算无遗策的掌控感", "有代价的算计"]}],
        )
    with pytest.raises(svc.QuestionValidationError):
        svc.normalize_questions([])
    with pytest.raises(svc.QuestionValidationError):
        svc.normalize_answers(normalized, [{"question_id": "nope", "selected": []}])


def test_question_lifecycle_events_and_conflicts(tmp_path):
    async def scenario(factory):
        async with factory() as db:
            session = await repo.create_session(
                db, user_id="u1", novel_id="n1", thread_key="tab", now=_t()
            )
            await db.commit()
            sid = session.id
        async with factory() as db:
            row = await svc.create_question(
                db,
                user_id="u1",
                novel_id="n1",
                thread_key="tab",
                session_id=sid,
                run_id="run-1",
                tool_call_id="call-1",
                message_id="msg-1",
                questions=QUESTIONS,
                now=_t(1),
            )
            await db.commit()
            qid = row.id
        async with factory() as db:
            events = (await db.execute(select(AgentEvent))).scalars().all()
            assert [e.type for e in events] == ["question.changed"]
            payload = json.loads(events[0].payload_json)
            assert payload["id"] == qid
            assert payload["status"] == "pending"
            assert payload["revision"] == 1
            assert row.status == "pending"
        async with factory() as db:
            result = await svc.answer_question(
                db,
                qid,
                user_id="u1",
                expected_revision=1,
                answers=[
                    {"question_id": "q1", "selected": ["算无遗策的掌控感"]},
                    {"question_id": "cost", "selected": ["7 分"], "custom": "再重一点"},
                ],
                now=_t(2),
            )
            await db.commit()
            assert result["outcome"] == "answered"
            assert result["question"]["status"] == "answered"
            assert result["question"]["revision"] == 2
            assert result["question"]["answered_by"] == "u1"
            assert len(result["question"]["answers"]) == 2
        async with factory() as db:
            events = (
                await db.execute(
                    select(AgentEvent).where(AgentEvent.type == "question.changed")
                    .order_by(AgentEvent.session_seq)
                )
            ).scalars().all()
            assert [json.loads(e.payload_json)["status"] for e in events] == [
                "pending",
                "answered",
            ]
            with pytest.raises(svc.QuestionStateConflictError):
                await svc.answer_question(
                    db,
                    qid,
                    user_id="u1",
                    expected_revision=2,
                    answers=[],
                    skipped=True,
                )

    _run(tmp_path, scenario)


def test_skip_and_revision_conflict_and_snapshot_serializer(tmp_path):
    async def scenario(factory):
        async with factory() as db:
            session = await repo.create_session(
                db, user_id="u1", novel_id="n1", thread_key="tab", now=_t()
            )
            await db.commit()
            sid = session.id
        async with factory() as db:
            row = await svc.create_question(
                db,
                user_id="u1",
                novel_id="n1",
                thread_key="tab",
                session_id=sid,
                run_id="run-2",
                tool_call_id="call-2",
                message_id="msg-2",
                questions=QUESTIONS,
                now=_t(3),
            )
            await db.commit()
            qid = row.id
        async with factory() as db:
            with pytest.raises(svc.QuestionRevisionConflictError):
                await svc.answer_question(
                    db,
                    qid,
                    user_id="u1",
                    expected_revision=9,
                    answers=[],
                    skipped=True,
                )
        async with factory() as db:
            result = await svc.answer_question(
                db,
                qid,
                user_id="u1",
                expected_revision=1,
                answers=None,
                skipped=True,
                now=_t(4),
            )
            await db.commit()
            assert result["outcome"] == "skipped"
            assert result["question"]["answers"] == []
            assert "跳过" in svc.format_answer_for_model(
                await svc.get_question(db, qid)
            )
        async with factory() as db:
            rows = await svc.list_questions_for_session(db, sid)
            assert len(rows) == 1 and rows[0].status == "skipped"

    _run(tmp_path, scenario)


def test_question_answer_command_spec_and_normalizer():
    spec = command_service.get_command_spec("question_answer")
    assert spec is not None
    args = spec.normalize(
        {
            "question_id": "q-1",
            "revision": 1,
            "answers": [
                {"question_id": "a", "selected": ["x"], "custom": " 一句话 "}
            ],
            "skipped": False,
        },
        "cmd",
    )
    assert args == {
        "question_id": "q-1",
        "revision": 1,
        "answers": [{"question_id": "a", "selected": ["x"], "custom": "一句话"}],
        "skipped": False,
    }


def test_cancel_pending_for_run_cancels_all_and_emits_events(tmp_path):
    async def scenario(factory):
        async with factory() as db:
            session = await repo.create_session(
                db, user_id="u1", novel_id="n1", thread_key="tab", now=_t()
            )
            await db.commit()
            sid = session.id
        async with factory() as db:
            a = await svc.create_question(
                db, user_id="u1", novel_id="n1", thread_key="tab",
                session_id=sid, run_id="run-c", tool_call_id="call-a",
                message_id="msg-a", questions=QUESTIONS, now=_t(5),
            )
            b = await svc.create_question(
                db, user_id="u1", novel_id="n1", thread_key="tab",
                session_id=sid, run_id="run-c", tool_call_id="call-b",
                message_id="msg-b", questions=QUESTIONS, now=_t(6),
            )
            await db.commit()
            ids = (a.id, b.id)
        async with factory() as db:
            rows = await svc.cancel_pending_for_run(db, "run-c", now=_t(7))
            await db.commit()
            assert len(rows) == 2
            assert {row.status for row in rows} == {"cancelled"}
        async with factory() as db:
            for qid in ids:
                row = await svc.get_question(db, qid)
                assert row.status == "cancelled"
                assert row.answers_json == "[]"
                assert row.revision == 2
            events = list(
                (
                    await db.scalars(
                        select(AgentEvent)
                        .where(AgentEvent.type == "question.changed")
                        .order_by(AgentEvent.session_seq)
                    )
                ).all()
            )
            statuses = [json.loads(e.payload_json)["status"] for e in events]
            assert statuses.count("cancelled") == 2
            assert await svc.list_pending_for_run(db, "run-c") == []

    _run(tmp_path, scenario)
