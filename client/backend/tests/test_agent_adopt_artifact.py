"""c-agent-runtime-sqlite 1.4 / client-sync 2.3·4.3：artifact 持久化与 adopt_artifact。

覆盖：tool 产物幂等持久化（draft/read_only、target_key/version、stale 服务端
计算）、adopt 命令成功写设定 + effect + adopted + 事件同一事务、同 id 幂等、
不同 id 再采纳 409、目标版本变化允许且提示并保留撤销、撤销真实生效、非 draft/
越权/坏形状拒绝且零写入。
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta

import pytest
from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import models  # noqa: F401 — 注册 Base.metadata 全部表
from assistant import agent_artifact_service as artifacts
from assistant import agent_command_service as cmd
from assistant import agent_repository as repo
from assistant import agent_snapshot_service as snapshot
from db import Base
from models.agent_runtime import (
    AgentArtifact,
    AgentCommand,
    AgentEvent,
    AgentWriteEffect,
)
from models.project import Novel
from models.project_setting import ProjectSetting


def _new_engine(path):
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


def _run(tmp_path, scenario, name="agent_adopt_artifact.db"):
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


def _t(second: float) -> datetime:
    return datetime(2026, 1, 1, 12, 0) + timedelta(seconds=second)


async def _count(db, model, *where) -> int:
    stmt = select(func.count()).select_from(model)
    if where:
        stmt = stmt.where(*where)
    return int((await db.scalar(stmt)) or 0)


_WORLD = {
    "no_power": False,
    "stage": "旧舞台",
    "power": "旧力量体系",
    "cost": "旧代价",
    "history": [],
    "factions": [],
    "constraints": [],
    "extra": [],
}


async def _seed_book(factory, tmp_path, *, user="u1", novel_id="n1", version=1):
    root = str(tmp_path / f"novel-{user}-{novel_id}")
    async with factory() as db:
        db.add(
            Novel(
                id=novel_id,
                user_id=user,
                name="采纳测试书",
                slug=f"adopt-{novel_id}-{user}",
                root_path=root,
            )
        )
        db.add(
            ProjectSetting(
                root_path=root,
                key="world",
                content=json.dumps(_WORLD, ensure_ascii=False),
                version=version,
            )
        )
        await db.commit()
    return root


async def _seed_session_run(factory, *, user="u1", novel="n1", thread="tab"):
    async with factory() as db:
        session = await repo.create_session(
            db,
            user_id=user,
            novel_id=novel,
            thread_key=thread,
            make_current=True,
            now=_t(0),
        )
        run = await repo.create_run(
            db,
            user_id=user,
            novel_id=novel,
            thread_key=thread,
            session_id=session.id,
            now=_t(0),
        )
        await db.commit()
        return run.id, session.id


_WORLD_DRAFT = {
    "topic": "世界舞台",
    "draft": "新舞台内容",
    "origin": "divergent",
    "value": None,
    "shape": "text",
}


async def _make_draft(factory, *, run_id, session_id, card_id="step-1", payload=None):
    async with factory() as db:
        artifact = await artifacts.upsert_tool_artifact(
            db,
            session_id=session_id,
            novel_id="n1",
            run_id=run_id,
            card_id=card_id,
            kind="text",
            payload=payload if payload is not None else _WORLD_DRAFT,
            now=_t(1),
        )
        await db.commit()
        return artifact.id


async def _dispatch(factory, command_id, payload, *, user="u1", now=2):
    async with factory() as db:
        receipt = await cmd.dispatch_command(
            db,
            command_id=command_id,
            user_id=user,
            command_type="adopt_artifact",
            payload=payload,
            now=_t(now),
        )
        await db.commit()
        return receipt


# ── 1. tool artifact 幂等持久化 + 服务端 stale/adoptable 视图 ────────────


async def _artifact_persistence_scenario(factory, tmp_path):
    await _seed_book(factory, tmp_path)
    run_id, session_id = await _seed_session_run(factory)
    async with factory() as db:
        first = await artifacts.upsert_tool_artifact(
            db,
            session_id=session_id,
            novel_id="n1",
            run_id=run_id,
            card_id="step-1",
            kind="text",
            payload=_WORLD_DRAFT,
            now=_t(1),
        )
        await db.commit()
        artifact_id = first.id
    assert len(artifact_id) == 36
    assert artifact_id == artifacts.tool_artifact_id(run_id, "step-1")

    # 同一 run/step 重复事件不重复插入、不重算版本、不覆盖状态。
    async with factory() as db:
        again = await artifacts.upsert_tool_artifact(
            db,
            session_id=session_id,
            novel_id="n1",
            run_id=run_id,
            card_id="step-1",
            kind="text",
            payload={**_WORLD_DRAFT, "draft": "不同内容"},
            now=_t(2),
        )
        # report 与非世界形状的 text 都只读持久化（不丢历史可回看，但不暗示可写）。
        report = await artifacts.upsert_tool_artifact(
            db,
            session_id=session_id,
            novel_id="n1",
            run_id=run_id,
            card_id="step-2",
            kind="report",
            payload={"title": "报告"},
            now=_t(2),
        )
        bad_text = await artifacts.upsert_tool_artifact(
            db,
            session_id=session_id,
            novel_id="n1",
            run_id=run_id,
            card_id="step-3",
            kind="text",
            payload={"topic": "世界舞台", "draft": ""},
            now=_t(2),
        )
        await db.commit()
        assert again.id == artifact_id
        assert await _count(db, AgentArtifact) == 3
        row = await db.get(AgentArtifact, artifact_id)
        assert row is not None
        assert row.status == "draft"
        assert row.target_key == "world.stage"
        assert row.target_version == "1"
        assert row.adopted_at is None
        assert row.kind == "text"
        assert json.loads(row.payload_json)["draft"] == "新舞台内容"
        assert report.status == "read_only" and report.target_key is None
        assert report.target_version is None
        assert bad_text.status == "read_only"
        assert bad_text.target_version is None

    # 版本推进后：stale 由服务端读时计算，不持久改 status；adoptable 仍为真。
    async with factory() as db:
        setting = await db.get(ProjectSetting, (str(tmp_path / "novel-u1-n1"), "world"))
        setting.version = 3
        await db.commit()
    async with factory() as db:
        res = await snapshot.get_thread_snapshot(
            db, user_id="u1", novel_id="n1", thread_key="tab"
        )
        assert res.snapshot is not None
        view = {row["id"]: row for row in res.snapshot["artifacts"]}
        assert view[artifact_id]["status"] == "draft"
        assert view[artifact_id]["stale"] is True
        assert view[artifact_id]["adoptable"] is True
        assert view[report.id]["adoptable"] is False
        assert view[report.id]["stale"] is False
    async with factory() as db:
        row = await db.get(AgentArtifact, artifact_id)
        assert row.status == "draft"  # snapshot 只读，不写 stale 状态


def test_tool_artifact_persisted_idempotently_with_server_views(tmp_path):
    _run(tmp_path, _artifact_persistence_scenario)


# ── 2. adopt 成功：业务写 + effect + adopted + 事件 + undo ──────────────


async def _adopt_success_scenario(factory, tmp_path):
    root = await _seed_book(factory, tmp_path)
    run_id, session_id = await _seed_session_run(factory)
    artifact_id = await _make_draft(factory, run_id=run_id, session_id=session_id)
    receipt = await _dispatch(
        factory, "cmd-adopt-1", {"artifact_id": artifact_id, "expected_target_version": "1"}
    )
    result = receipt.result
    assert result["outcome"] == "adopted"
    assert result["applied"] is True
    assert result["changed"] is True
    assert result["version_changed"] is False
    assert result["artifact_id"] == artifact_id
    assert result["artifact_status"] == "adopted"
    assert result["target_key"] == "world.stage"
    assert result["version_before"] == 1
    assert result["version_after"] == 2
    assert result["before"] == "旧舞台"
    assert result["after"] == "新舞台内容"
    assert result["effect_id"] == result["effects"][0]["id"]
    assert result["effects"][0]["undoable"] is True
    assert result["message"] == "已写入设定并保存。"
    assert receipt.replayed is False

    async with factory() as db:
        artifact = await db.get(AgentArtifact, artifact_id)
        assert artifact.status == "adopted"
        assert artifact.adopted_at is not None
        effects_rows = list((await db.scalars(select(AgentWriteEffect))).all())
        assert len(effects_rows) == 1
        effect = effects_rows[0]
        assert effect.id == result["effect_id"]
        assert effect.entity_type == "setting"
        assert effect.field_path == "world.stage"
        assert effect.version_before == 1 and effect.version_after == 2
        assert effect.undoable is True
        assert effect.tool_call_id == f"adopt:{artifact_id}"
        assert effect.run_id == run_id
        setting = await db.get(ProjectSetting, (root, "world"))
        assert json.loads(setting.content)["stage"] == "新舞台内容"
        assert setting.version == 2
        event_types = list((await db.scalars(select(AgentEvent.type))).all())
        assert "write.effect" in event_types
        adopted_events = list(
            (
                await db.scalars(
                    select(AgentEvent).where(AgentEvent.type == "tool.artifact")
                )
            ).all()
        )
        assert adopted_events
        payload = json.loads(adopted_events[-1].payload_json)
        assert payload["artifact_id"] == artifact_id
        assert payload["status"] == "adopted"
        assert payload["adoptable"] is False
        assert payload["adopted_at"] is not None
        before_events = await _count(db, AgentEvent)
        before_effects = await _count(db, AgentWriteEffect)

    # 同 command id 重放：原结果、不重复写 effect/事件/业务版本。
    replay = await _dispatch(
        factory, "cmd-adopt-1", {"artifact_id": artifact_id, "expected_target_version": "1"}
    )
    assert replay.replayed is True
    assert replay.result == result
    async with factory() as db:
        assert await _count(db, AgentWriteEffect) == before_effects
        assert await _count(db, AgentEvent) == before_events
        setting = await db.get(ProjectSetting, (root, "world"))
        assert setting.version == 2

    # 不同 command id 再采纳已 adopted 卡 → 409 语义，不再写。
    with pytest.raises(cmd.CommandRejectedError) as excinfo:
        await _dispatch(factory, "cmd-adopt-2", {"artifact_id": artifact_id})
    assert excinfo.value.code == "artifact_already_adopted"
    await _rollback_pending()
    async with factory() as db:
        assert await _count(db, AgentWriteEffect) == before_effects
        assert (await db.get(ProjectSetting, (root, "world"))).version == 2

    # 撤销 effect：版本保护恢复旧值（artifact 仍保持已采纳，不虚构再草稿）。
    async with factory() as db:
        undo = await cmd.dispatch_command(
            db,
            command_id="cmd-undo-1",
            user_id="u1",
            command_type="undo_effect",
            payload={"effect_id": result["effect_id"], "expected_version": 2},
            now=_t(6),
        )
        await db.commit()
        assert undo.result["outcome"] in ("undone", "already_undone")
    async with factory() as db:
        setting = await db.get(ProjectSetting, (root, "world"))
        assert json.loads(setting.content)["stage"] == "旧舞台"
        assert setting.version == 3
        artifact = await db.get(AgentArtifact, artifact_id)
        assert artifact.status == "adopted"


async def _rollback_pending() -> None:
    """pytest.raises 场景里 dispatch 抛出后调用方负责 rollback（真实 HTTP 同）。"""
    await asyncio.sleep(0)


def test_adopt_writes_effect_adopts_artifact_and_undo_is_version_protected(tmp_path):
    _run(tmp_path, _adopt_success_scenario)


# ── 3. 目标版本变化：允许 + 提示 + 当前版本写入 + 撤销 ───────────────


async def _adopt_stale_scenario(factory, tmp_path):
    root = await _seed_book(factory, tmp_path, version=1)
    run_id, session_id = await _seed_session_run(factory)
    artifact_id = await _make_draft(factory, run_id=run_id, session_id=session_id)
    # 产物生成后，目标世界字段被其它写入推进到 version 3。
    async with factory() as db:
        setting = await db.get(ProjectSetting, (root, "world"))
        payload = json.loads(setting.content)
        payload["stage"] = "作者后来改过的舞台"
        setting.content = json.dumps(payload, ensure_ascii=False)
        setting.version = 3
        await db.commit()

    receipt = await _dispatch(
        factory, "cmd-adopt-stale", {"artifact_id": artifact_id, "expected_target_version": "1"}
    )
    result = receipt.result
    assert result["outcome"] == "adopted"
    assert result["version_changed"] is True
    assert result["stale"] is True
    assert result["current_target_version"] == "3"
    assert result["target_version"] == "1"
    assert result["version_before"] == 3
    assert result["version_after"] == 4
    assert result["after"] == "新舞台内容"
    assert "更新" in result["message"]
    async with factory() as db:
        effect = await db.get(AgentWriteEffect, result["effect_id"])
        assert effect.version_before == 3 and effect.version_after == 4
        assert effect.undoable is True
        artifact = await db.get(AgentArtifact, artifact_id)
        assert artifact.status == "adopted"

    # 版本变化仍需可撤销。
    async with factory() as db:
        undo = await cmd.dispatch_command(
            db,
            command_id="cmd-undo-stale",
            user_id="u1",
            command_type="undo_effect",
            payload={"effect_id": result["effect_id"]},
            now=_t(8),
        )
        await db.commit()
        assert undo.result["outcome"] in ("undone", "already_undone")
    async with factory() as db:
        setting = await db.get(ProjectSetting, (root, "world"))
        assert json.loads(setting.content)["stage"] == "作者后来改过的舞台"


def test_adopt_stale_card_allowed_with_notice_and_undo(tmp_path):
    _run(tmp_path, _adopt_stale_scenario)


# ── 4. 非 draft / 越权 / 坏 run：明确拒绝且零写入 ────────────────────


async def _reject_scenario(factory, tmp_path):
    await _seed_book(factory, tmp_path)
    await _seed_book(factory, tmp_path, user="u2", novel_id="n2")
    run_id, session_id = await _seed_session_run(factory)

    # 只读 report 卡。
    async with factory() as db:
        readonly = await artifacts.upsert_tool_artifact(
            db,
            session_id=session_id,
            novel_id="n1",
            run_id=run_id,
            card_id="step-report",
            kind="report",
            payload={"title": "只读"},
            now=_t(1),
        )
        await db.commit()
        readonly_id = readonly.id
    for command_id in ("cmd-readonly-1",):
        with pytest.raises(cmd.CommandRejectedError) as excinfo:
            await _dispatch(factory, command_id, {"artifact_id": readonly_id})
        assert excinfo.value.code == "artifact_not_adoptable"

    # 其它用户读 u1 的 draft：解析阶段 404 语义（不泄漏、不写）。
    draft_id = await _make_draft(
        factory, run_id=run_id, session_id=session_id, card_id="step-owner"
    )
    with pytest.raises(cmd.ArtifactNotFoundError) as excinfo:
        await _dispatch(factory, "cmd-other-user", {"artifact_id": draft_id}, user="u2")
    assert excinfo.value.code == "artifact_not_found"

    # 不存在的 artifact。
    with pytest.raises(cmd.ArtifactNotFoundError):
        await _dispatch(factory, "cmd-missing", {"artifact_id": "no-such-artifact"})

    # run 不存在的 draft（旧/坏数据）→ 拒绝，不写业务/effect。
    async with factory() as db:
        broken = AgentArtifact(
            id="art-broken-run",
            session_id=session_id,
            run_id="missing-run",
            kind="text",
            payload_json=json.dumps(_WORLD_DRAFT, ensure_ascii=False),
            target_key="world.stage",
            target_version="1",
            status="draft",
        )
        db.add(broken)
        await db.commit()
    with pytest.raises(cmd.CommandRejectedError) as excinfo:
        await _dispatch(factory, "cmd-broken-run", {"artifact_id": "art-broken-run"})
    assert excinfo.value.code == "artifact_run_unavailable"

    async with factory() as db:
        # 失败的 dispatch 都 rollback 了（同一 command id 可重试），没有业务写入。
        assert await _count(db, AgentWriteEffect) == 0
        assert await _count(db, AgentCommand) == 0
        assert await _count(db, AgentEvent) == 0
        artifact = await db.get(AgentArtifact, draft_id)
        assert artifact.status == "draft"
        setting = await db.get(ProjectSetting, (str(tmp_path / "novel-u1-n1"), "world"))
        assert setting.version == 1
        assert json.loads(setting.content)["stage"] == "旧舞台"


def test_adopt_rejects_non_draft_cross_user_and_broken_run_without_writes(tmp_path):
    _run(tmp_path, _reject_scenario)


# ── 5. 旧 dock 卡种恢复：分类 + 直接采纳（简介选候选 / 题材目录）──────────


def test_classification_covers_old_dock_artifact_kinds():
    text = "text"
    cases = {
        "world": (text, {"topic": "世界舞台", "draft": "新舞台"}),
        "volume": (text, {"draft": {"name": "第一卷", "summary": "卷纲"}, "vol_no": 1}),
        "chapter": (text, {"chapter_ref": "ch-1", "fills": {"summary": "梗概"}}),
        "character": (text, {"character_draft": {"name": "林舟", "personality": "冷静"}}),
        "style": ("style_draft", {"role": "第三人称", "rules": ["少用形容词"]}),
        "genre_catalog": (text, {"stype": "genre", "field": "catalog", "value": {"theme": "都市", "sub_genre": "都市职场"}}),
        "genre_core_promise": (text, {"stype": "genre", "field": "core_promise", "value": {"value": "以弱破强的痛快", "note": "读者要看到弱者翻盘"}}),
        "arc": (text, {"stype": "story", "field": "arc", "arc_action": "draft", "value": {"fullstory": "新主线", "ending": {}}}),
        "intro": (text, {"stype": "story", "field": "synopsis", "candidates": [{"synopsis": "候选"}]}),
    }
    for name, (kind, payload) in cases.items():
        target = artifacts.classify_adopt_target(kind, payload)
        assert target is not None, name
    assert artifacts.classify_adopt_target(text, {"stype": "story", "field": "synopsis"}) is None
    assert artifacts.classify_adopt_target("report", {"title": "报告"}) is None
    assert artifacts.classify_adopt_target(text, {"chapter_ref": "ch-1", "fills": {"bogus": "x"}}) is None
    # 发散/命名/体检类结果没有写回目标，保持只读（不给假采纳按钮）。
    for payload in (
        {"branches": [{"title": "支线一"}]},
        {"directions": [{"title": "方向一"}]},
        {"names": [{"name": "林舟"}]},
        {"checks": [{"name": "自检", "status": "warn"}]},
        {"items": [{"name": "一致性", "status": "miss"}]},
    ):
        assert artifacts.classify_adopt_target(text, payload) is None, payload


async def _seed_story_setting(factory, root, content, *, version=1):
    async with factory() as db:
        db.add(
            ProjectSetting(
                root_path=root,
                key="story",
                content=json.dumps(content, ensure_ascii=False),
                version=version,
            )
        )
        await db.commit()


async def _adopt_intro_scenario(factory, tmp_path):
    root = await _seed_book(factory, tmp_path)
    await _seed_story_setting(factory, root, {"synopsis": "旧简介"})
    run_id, session_id = await _seed_session_run(factory)
    payload = {
        "stype": "story",
        "field": "synopsis",
        "action": "draft",
        "candidates": [
            {"label": "第一条", "synopsis": "候选一"},
            {"label": "第二条", "synopsis": "候选二"},
        ],
    }
    async with factory() as db:
        artifact = await artifacts.upsert_tool_artifact(
            db, session_id=session_id, novel_id="n1", run_id=run_id,
            card_id="intro-1", kind="text", payload=payload, now=_t(1),
        )
        await db.commit()
        assert artifact.status == "draft"
        assert artifact.target_key == "story.synopsis"
        assert artifact.target_version == "1"
        artifact_id = artifact.id
    receipt = await _dispatch(
        factory,
        "cmd-adopt-intro",
        {"artifact_id": artifact_id, "expected_target_version": "1", "choice_index": 1},
    )
    result = receipt.result
    assert result["outcome"] == "adopted" and result["changed"] is True
    assert result["effect_id"]
    async with factory() as db:
        row = await db.get(ProjectSetting, (root, "story"))
        assert json.loads(row.content)["synopsis"] == "候选二"
        assert (await db.get(AgentArtifact, artifact_id)).status == "adopted"
        effect = await db.get(AgentWriteEffect, result["effect_id"])
        assert effect.field_path == "story.synopsis"
        assert json.loads(effect.after_json) == "候选二"


def test_adopt_intro_candidate_uses_selected_choice_with_effect(tmp_path):
    _run(tmp_path, _adopt_intro_scenario)


async def _adopt_catalog_scenario(factory, tmp_path):
    root = await _seed_book(factory, tmp_path)
    await _seed_story_setting(factory, root, {"genre": "玄幻", "sub_genre": "", "synopsis": "保留"})
    run_id, session_id = await _seed_session_run(factory)
    payload = {"stype": "genre", "field": "catalog", "value": {"theme": "都市", "sub_genre": "都市职场"}}
    async with factory() as db:
        artifact = await artifacts.upsert_tool_artifact(
            db, session_id=session_id, novel_id="n1", run_id=run_id,
            card_id="catalog-1", kind="text", payload=payload, now=_t(1),
        )
        await db.commit()
        assert artifact.status == "draft"
        assert artifact.target_key == "genre.catalog"
        artifact_id = artifact.id
    receipt = await _dispatch(
        factory, "cmd-adopt-catalog", {"artifact_id": artifact_id, "expected_target_version": "1"}
    )
    result = receipt.result
    assert result["outcome"] == "adopted" and result["changed"] is True
    assert result["effect_id"]
    async with factory() as db:
        row = await db.get(ProjectSetting, (root, "story"))
        data = json.loads(row.content)
        assert data["genre"] == "都市" and data["sub_genre"] == "都市职场"
        assert data["synopsis"] == "保留"
        effect = await db.get(AgentWriteEffect, result["effect_id"])
        assert effect.field_path == "genre.catalog"
        assert json.loads(effect.before_json) == {"theme": "玄幻", "sub_genre": ""}
        assert json.loads(effect.after_json) == {"theme": "都市", "sub_genre": "都市职场"}
        assert (await db.get(AgentArtifact, artifact_id)).status == "adopted"

    # 写入可撤销：undo_effect 按同一 adapter 恢复旧题材，版本继续推进。
    async with factory() as db:
        undo = await cmd.dispatch_command(
            db, command_id="cmd-undo-catalog", user_id="u1",
            command_type="undo_effect", payload={"effect_id": result["effect_id"]}, now=_t(8),
        )
        await db.commit()
        assert undo.result["outcome"] in ("undone", "already_undone")
    async with factory() as db:
        row = await db.get(ProjectSetting, (root, "story"))
        data = json.loads(row.content)
        assert data["genre"] == "玄幻" and data.get("sub_genre", "") == ""
        assert data["synopsis"] == "保留"


def test_adopt_genre_catalog_writes_theme_with_effect_and_undo(tmp_path):
    _run(tmp_path, _adopt_catalog_scenario)


async def _adopt_core_promise_scenario(factory, tmp_path):
    from models.novel_genre import NovelGenre

    await _seed_book(factory, tmp_path)
    async with factory() as db:
        db.add(
            NovelGenre(
                novel_id="n1",
                core_promise="旧标签",
                promise_note="旧主句",
                version=1,
            )
        )
        await db.commit()
    run_id, session_id = await _seed_session_run(factory)
    payload = {
        "stype": "genre",
        "field": "core_promise",
        "value": {
            "value": "以弱破强的痛快",
            "note": "读者要看到手无缚鸡之力的教书先生，靠规矩和脑子压过拳头。",
        },
    }
    async with factory() as db:
        artifact = await artifacts.upsert_tool_artifact(
            db,
            session_id=session_id,
            novel_id="n1",
            run_id=run_id,
            card_id="core-promise-1",
            kind="text",
            payload=payload,
            now=_t(1),
        )
        await db.commit()
        assert artifact.status == "draft"
        assert artifact.target_key == "genre.core_promise"
        assert artifact.target_version == "1"
        assert artifacts.artifact_is_adoptable(artifact)
        artifact_id = artifact.id
    receipt = await _dispatch(
        factory,
        "cmd-adopt-core-promise",
        {"artifact_id": artifact_id, "expected_target_version": "1"},
    )
    result = receipt.result
    assert result["outcome"] == "adopted" and result["changed"] is True
    assert result["effect_id"]
    async with factory() as db:
        row = await db.get(NovelGenre, "n1")
        assert row is not None
        assert row.core_promise == "以弱破强的痛快"
        assert "靠规矩和脑子压过拳头" in (row.promise_note or "")
        assert (await db.get(AgentArtifact, artifact_id)).status == "adopted"
        effect = await db.get(AgentWriteEffect, result["effect_id"])
        assert effect.entity_type == "setting"
        assert effect.field_path == "genre.core_promise"
        assert json.loads(effect.before_json) == {
            "core_promise": "旧标签",
            "promise_note": "旧主句",
        }
        assert json.loads(effect.after_json)["core_promise"] == "以弱破强的痛快"
    async with factory() as db:
        undo = await cmd.dispatch_command(
            db,
            command_id="cmd-undo-core-promise",
            user_id="u1",
            command_type="undo_effect",
            payload={"effect_id": result["effect_id"]},
            now=_t(8),
        )
        await db.commit()
        assert undo.result["outcome"] in ("undone", "already_undone")
    async with factory() as db:
        row = await db.get(NovelGenre, "n1")
        assert row is not None
        assert row.core_promise == "旧标签"
        assert row.promise_note == "旧主句"


def test_adopt_genre_core_promise_writes_label_and_note_with_effect_and_undo(tmp_path):
    _run(tmp_path, _adopt_core_promise_scenario)


async def _repair_core_promise_scenario(factory, tmp_path, monkeypatch):
    import db as db_module
    from models.novel_genre import NovelGenre

    await _seed_book(factory, tmp_path)
    async with factory() as db:
        db.add(NovelGenre(novel_id="n1", version=1))
        await db.commit()
    run_id, session_id = await _seed_session_run(factory)
    payload = {
        "stype": "genre",
        "field": "core_promise",
        "value": {"value": "以弱破强的痛快", "note": "靠规矩压过拳头"},
    }
    async with factory() as db:
        artifact = await artifacts.upsert_tool_artifact(
            db,
            session_id=session_id,
            novel_id="n1",
            run_id=run_id,
            card_id="old-core-promise",
            kind="text",
            payload=payload,
            now=_t(1),
        )
        # 模拟旧版本已经落成 read_only 的存量行
        artifact.status = "read_only"
        artifact.target_key = None
        artifact.target_version = None
        await db.commit()
        artifact_id = artifact.id
    monkeypatch.setattr(db_module, "async_session", factory)
    assert await artifacts.repair_core_promise_readonly_artifacts() == 1
    async with factory() as db:
        row = await db.get(AgentArtifact, artifact_id)
        assert row is not None
        assert row.status == "draft"
        assert row.target_key == "genre.core_promise"
        assert row.target_version == "1"
        assert artifacts.artifact_is_adoptable(row)
    # 幂等：已转 draft 后不再重复计数
    assert await artifacts.repair_core_promise_readonly_artifacts() == 0


def test_repair_historical_core_promise_readonly_artifact(tmp_path, monkeypatch):
    _run(
        tmp_path,
        lambda factory, root: _repair_core_promise_scenario(factory, root, monkeypatch),
    )


async def _seed_volume_chapter(factory):
    from models.chapter import Chapter
    from models.volume import Volume

    async with factory() as db:
        vol = Volume(project_id="n1", volume_no=1, title="旧卷名", summary="旧卷纲")
        db.add(vol)
        await db.flush()
        db.add(
            Chapter(
                project_id="n1", volume_id=vol.id, chapter_no=1,
                ref="vol-1-ch-1", title="第1章", summary="旧概要", word_target=2000,
            )
        )
        await db.commit()


async def _make_and_adopt(
    factory, *, run_id, session_id, card_id, kind, payload, command_id, extra=None
):
    async with factory() as db:
        artifact = await artifacts.upsert_tool_artifact(
            db, session_id=session_id, novel_id="n1", run_id=run_id,
            card_id=card_id, kind=kind, payload=payload, now=_t(1),
        )
        await db.commit()
        aid, status, key, version = artifact.id, artifact.status, artifact.target_key, artifact.target_version
    assert status == "draft", (card_id, status, key)
    body = {"artifact_id": aid, "expected_target_version": version}
    body.update(extra or {})
    receipt = await _dispatch(factory, command_id, body)
    return aid, receipt.result


async def _adopt_chapter_scenario(factory, tmp_path):
    from models.chapter import Chapter

    await _seed_book(factory, tmp_path)
    await _seed_volume_chapter(factory)
    run_id, session_id = await _seed_session_run(factory)
    aid, result = await _make_and_adopt(
        factory, run_id=run_id, session_id=session_id, card_id="og-fill-1", kind="text",
        payload={"chapter_ref": "vol-1-ch-1", "fills": {
            "summary": "新概要", "changes": ["主角决定离城"], "mood": "紧张",
        }},
        command_id="cmd-adopt-og",
    )
    assert result["outcome"] == "adopted" and result["changed"] is True
    assert len(result["effect_ids"]) >= 1
    async with factory() as db:
        row = await db.get(Chapter, (await db.scalar(select(Chapter.id).where(Chapter.ref == "vol-1-ch-1"))))
        assert row.summary == "新概要" and row.primary_mood == "紧张"
        assert (await db.get(AgentArtifact, aid)).status == "adopted"


def test_adopt_chapter_fill_writes_fields_with_effects(tmp_path):
    _run(tmp_path, _adopt_chapter_scenario)


async def _adopt_volume_scenario(factory, tmp_path):
    from models.volume import Volume

    await _seed_book(factory, tmp_path)
    await _seed_volume_chapter(factory)
    run_id, session_id = await _seed_session_run(factory)
    aid, result = await _make_and_adopt(
        factory, run_id=run_id, session_id=session_id, card_id="volume-draft-1", kind="text",
        payload={"draft": {
            "name": "新卷名", "summary": "新卷纲", "conflict": "新冲突",
            "ending": "新结局", "chapter_target": 12,
            "antagonist_type": "人物", "antagonist_line": "对手线",
        }, "vol_no": 1},
        command_id="cmd-adopt-volume",
    )
    assert result["outcome"] == "adopted" and result["changed"] is True
    assert len(result["effect_ids"]) >= 1
    async with factory() as db:
        row = (await db.scalars(select(Volume).where(Volume.volume_no == 1))).first()
        assert row.title == "新卷名" and row.summary == "新卷纲"
        assert row.core_conflict == "新冲突" and row.ending == "新结局"
        assert row.chapter_target == 12
        assert (await db.get(AgentArtifact, aid)).status == "adopted"


def test_adopt_volume_draft_writes_volume_fields_with_effects(tmp_path):
    _run(tmp_path, _adopt_volume_scenario)


async def _adopt_character_scenario(factory, tmp_path):
    from models.character import Character

    await _seed_book(factory, tmp_path)
    run_id, session_id = await _seed_session_run(factory)
    aid, result = await _make_and_adopt(
        factory, run_id=run_id, session_id=session_id, card_id="character-draft-1", kind="text",
        payload={"character_draft": {"name": "林舟", "personality": "冷静克制"}},
        command_id="cmd-adopt-character",
    )
    assert result["outcome"] == "adopted" and result["changed"] is True
    assert result["effects"], "角色建卡必须记录统一 write effect"
    assert result["effects"][0]["entity_type"] == "character"
    assert result["effects"][0]["field_path"] == "__created__"
    assert result["effects"][0]["undoable"] is True
    async with factory() as db:
        row = (await db.scalars(select(Character).where(Character.name == "林舟"))).first()
        assert row is not None and row.role == "主角" and row.persona == "冷静克制"
        assert (await db.get(AgentArtifact, aid)).status == "adopted"
        effect_id = result["effects"][0]["id"]
        undo = await cmd.dispatch_command(
            db,
            command_id="cmd-undo-character",
            user_id="u1",
            command_type="undo_effect",
            payload={"effect_id": effect_id},
            now=_t(9),
        )
        await db.commit()
        assert undo.result["outcome"] in ("undone", "already_undone")
    async with factory() as db:
        assert (
            await db.scalars(select(Character).where(Character.name == "林舟"))
        ).first() is None


def test_adopt_character_draft_creates_character(tmp_path):
    _run(tmp_path, _adopt_character_scenario)


async def _adopt_character_bootstrap_scenario(factory, tmp_path):
    from models.character import Character

    await _seed_book(factory, tmp_path)
    run_id, session_id = await _seed_session_run(factory)
    aid, result = await _make_and_adopt(
        factory, run_id=run_id, session_id=session_id, card_id="character-bootstrap-1",
        kind="text",
        payload={
            "character_bootstrap": {
                "name": "许渡",
                "aliases": ["小渡"],
                "persona": "怕麻烦却先替人扛事的摆渡人",
                "cells": [
                    {"path": "dossier.background", "value": "旧码头的摆渡人"},
                    {"path": "cog.s1", "value": "先看清水流再决定靠岸"},
                ],
                "skipped": [],
            },
            "character_draft": {
                "name": "许渡",
                "personality": "怕麻烦却先替人扛事的摆渡人",
                "aliases": ["小渡"],
            },
        },
        command_id="cmd-adopt-character-bootstrap",
    )
    assert result["outcome"] == "adopted" and result["changed"] is True
    assert result["effects"][0]["entity_type"] == "character"
    assert result["effects"][0]["field_path"] == "__created__"
    async with factory() as db:
        row = (await db.scalars(select(Character).where(Character.name == "许渡"))).first()
        assert row is not None and row.persona == "怕麻烦却先替人扛事的摆渡人"
        assert "旧码头的摆渡人" in row.dossier
        assert "先看清水流再决定靠岸" in row.cog
        assert (await db.get(AgentArtifact, aid)).status == "adopted"


def test_adopt_character_bootstrap_writes_cells_with_effect(tmp_path):
    _run(tmp_path, _adopt_character_bootstrap_scenario)


async def _adopt_style_scenario(factory, tmp_path):
    root = await _seed_book(factory, tmp_path)
    await _seed_story_setting(factory, root, {"synopsis": "x"})
    async with factory() as db:
        db.add(ProjectSetting(
            root_path=root, key="style", version=1,
            content=json.dumps({
                "role": "旧身份", "rules": ["旧红线"], "craft": [],
                "banned_words": ["旧词"], "tic_patterns": [], "style_samples": [],
            }, ensure_ascii=False),
        ))
        await db.commit()
    run_id, session_id = await _seed_session_run(factory)
    aid, result = await _make_and_adopt(
        factory, run_id=run_id, session_id=session_id, card_id="style-draft-1", kind="style_draft",
        payload={
            "role": "新身份", "rules": ["少形容"], "craft": ["短句"],
            "banned": ["其实"], "tics": [{"pattern": "不是.{0,5}而是"}],
            "samples": ["一段文风"], "keep": {"role": True},
        },
        command_id="cmd-adopt-style",
    )
    assert result["outcome"] == "adopted" and result["changed"] is True
    assert result["effects"], "文风采纳必须记录统一 write effect"
    assert all(e["entity_type"] == "style" for e in result["effects"])
    assert all(e["undoable"] is True for e in result["effects"])
    rules_effect = next(e for e in result["effects"] if e["field_path"] == "rules")
    async with factory() as db:
        row = await db.get(ProjectSetting, (root, "style"))
        data = json.loads(row.content)
        assert data["role"] == "旧身份"  # keep 标记不覆盖作者已有身份
        assert data["rules"] == ["少形容"] and data["craft"] == ["短句"]
        assert "旧词" in data["banned_words"] and "其实" in data["banned_words"]
        assert (await db.get(AgentArtifact, aid)).status == "adopted"
        undo = await cmd.dispatch_command(
            db,
            command_id="cmd-undo-style-rules",
            user_id="u1",
            command_type="undo_effect",
            payload={"effect_id": rules_effect["id"]},
            now=_t(9),
        )
        await db.commit()
        assert undo.result["outcome"] in ("undone", "already_undone")
    async with factory() as db:
        row = await db.get(ProjectSetting, (root, "style"))
        data = json.loads(row.content)
        assert data["rules"] == ["旧红线"]
        assert row.version == int(rules_effect["version_after"]) + 1


def test_adopt_style_draft_merges_keep_and_increments(tmp_path):
    _run(tmp_path, _adopt_style_scenario)


async def _adopt_arc_scenario(factory, tmp_path):
    root = await _seed_book(factory, tmp_path)
    await _seed_story_setting(factory, root, {
        "synopsis": "保留简介",
        "story_arc": {
            "fullstory": "旧主线", "premise": "旧主线",
            "ending": {"scene": "旧幕", "hero": "旧走法", "tone": "旧调"},
            "volumes": [],
        },
    })
    run_id, session_id = await _seed_session_run(factory)
    aid, result = await _make_and_adopt(
        factory, run_id=run_id, session_id=session_id, card_id="arc-draft-1", kind="text",
        payload={"stype": "story", "field": "arc", "arc_action": "draft",
                 "value": {"fullstory": "新主线", "ending": {
                     "scene": "新幕", "hero": "新走法", "tone": "新调"}}},
        command_id="cmd-adopt-arc",
    )
    assert result["outcome"] == "adopted" and result["changed"] is True
    assert result["effect_id"]
    async with factory() as db:
        row = await db.get(ProjectSetting, (root, "story"))
        data = json.loads(row.content)
        assert data["synopsis"] == "保留简介"
        assert data["story_arc"]["fullstory"] == "新主线"
        assert data["story_arc"]["ending"] == {"scene": "新幕", "hero": "新走法", "tone": "新调"}
        assert (await db.get(AgentArtifact, aid)).status == "adopted"


def test_adopt_story_arc_draft_writes_arc_and_preserves_synopsis(tmp_path):
    _run(tmp_path, _adopt_arc_scenario)


async def _adopt_first_story_arc_scenario(factory, tmp_path):
    """首次起草主线（story 行只有 synopsis、还没有 story_arc）也必须是可采纳 draft。"""
    root = await _seed_book(factory, tmp_path)
    await _seed_story_setting(factory, root, {"synopsis": "保留简介"})
    run_id, session_id = await _seed_session_run(factory)
    aid, result = await _make_and_adopt(
        factory,
        run_id=run_id,
        session_id=session_id,
        card_id="first-arc-draft-1",
        kind="text",
        payload={
            "stype": "story",
            "field": "arc",
            "arc_action": "draft",
            "value": {"fullstory": "第一次主线", "ending": {"scene": "首幕"}},
        },
        command_id="cmd-adopt-first-arc",
    )
    assert result["outcome"] == "adopted" and result["changed"] is True
    assert result["effect_id"]
    async with factory() as db:
        row = await db.get(ProjectSetting, (root, "story"))
        data = json.loads(row.content)
        assert data["synopsis"] == "保留简介"
        assert data["story_arc"]["fullstory"] == "第一次主线"
        assert data["story_arc"]["ending"] == {"scene": "首幕", "hero": "", "tone": ""}
        assert (await db.get(AgentArtifact, aid)).status == "adopted"


def test_adopt_first_story_arc_draft_without_existing_arc(tmp_path):
    _run(tmp_path, _adopt_first_story_arc_scenario)


async def _adopt_hooks_draft_scenario(factory, tmp_path):
    from models.hook import NovelHook

    await _seed_book(factory, tmp_path)
    run_id, session_id = await _seed_session_run(factory)
    candidates = [
        {"description": "候选一：旧钥匙留着争吵声", "type": "clue", "priority": 1},
        {"description": "候选二：修鞋摊总在午夜开", "type": "mystery", "priority": 2},
    ]
    aid, result = await _make_and_adopt(
        factory,
        run_id=run_id,
        session_id=session_id,
        card_id="hooks-draft-1",
        kind="text",
        payload={
            "action": "draft",
            "hooks_action": "draft",
            "candidates": candidates,
            "project_id": "n1",
            "draft": "候选一；候选二",
        },
        command_id="cmd-adopt-hooks-draft",
        extra={"choice_index": 1},
    )
    assert result["outcome"] == "adopted" and result["changed"] is True
    assert result["hook_id"] and result["hook_code"].startswith("#H-")
    assert result["effects"][0]["entity_type"] == "hook"
    assert result["effects"][0]["undoable"] is True
    async with factory() as db:
        rows = list(await db.scalars(select(NovelHook).where(NovelHook.novel_id == "n1")))
        assert len(rows) == 1
        assert rows[0].description == candidates[1]["description"]
        assert rows[0].type == "mystery" and rows[0].priority == 2
        assert (await db.get(AgentArtifact, aid)).status == "adopted"
        undo = await cmd.dispatch_command(
            db,
            command_id="cmd-undo-hooks-draft",
            user_id="u1",
            command_type="undo_effect",
            payload={"effect_id": result["effects"][0]["id"]},
            now=_t(9),
        )
        await db.commit()
        assert undo.result["outcome"] in ("undone", "already_undone")
    async with factory() as db:
        assert (
            await db.scalars(select(NovelHook).where(NovelHook.novel_id == "n1"))
        ).first() is None


def test_adopt_hooks_draft_creates_selected_candidate_and_undo_deletes(tmp_path):
    _run(tmp_path, _adopt_hooks_draft_scenario)


async def _adopt_hooks_payoff_scenario(factory, tmp_path):
    from models.chapter import Chapter
    from models.hook import NovelHook

    await _seed_book(factory, tmp_path)
    await _seed_volume_chapter(factory)
    async with factory() as db:
        chapter = await db.scalar(select(Chapter).where(Chapter.ref == "vol-1-ch-1"))
        db.add(
            NovelHook(
                id="hook-1",
                novel_id="n1",
                seq=1,
                description="旧钥匙里传来争吵声",
                type="mystery",
                priority=2,
                status="active",
            )
        )
        await db.commit()
        chapter_id = chapter.id
    run_id, session_id = await _seed_session_run(factory)
    aid, result = await _make_and_adopt(
        factory,
        run_id=run_id,
        session_id=session_id,
        card_id="hooks-payoff-1",
        kind="text",
        payload={
            "action": "payoff",
            "hooks_action": "payoff",
            "hook_id": "hook-1",
            "resolved_chapter_ref": "vol-1-ch-1",
            "payoff_note": "在第一章结尾由拆楼队揭开钥匙来历",
            "project_id": "n1",
            "draft": "建议收束章 vol-1-ch-1：在第一章结尾由拆楼队揭开钥匙来历",
        },
        command_id="cmd-adopt-hooks-payoff",
    )
    assert result["outcome"] == "adopted" and result["changed"] is True
    assert result["hook_id"] == "hook-1"
    assert result["effects"][0]["undoable"] is True
    async with factory() as db:
        row = await db.get(NovelHook, "hook-1")
        assert row.status == "resolved"
        assert row.resolved_chapter_id == chapter_id
        assert row.payoff_note == "在第一章结尾由拆楼队揭开钥匙来历"
        assert (await db.get(AgentArtifact, aid)).status == "adopted"
        undo = await cmd.dispatch_command(
            db,
            command_id="cmd-undo-hooks-payoff",
            user_id="u1",
            command_type="undo_effect",
            payload={"effect_id": result["effects"][0]["id"]},
            now=_t(9),
        )
        await db.commit()
        assert undo.result["outcome"] in ("undone", "already_undone")
    async with factory() as db:
        row = await db.get(NovelHook, "hook-1")
        assert row.status == "active"
        assert row.resolved_chapter_id is None
        assert row.payoff_note == ""


def test_adopt_hooks_payoff_writes_resolved_fields_and_undo_restores(tmp_path):
    _run(tmp_path, _adopt_hooks_payoff_scenario)


async def _adopt_hooks_draft_multi_scenario(factory, tmp_path):
    from models.hook import NovelHook

    await _seed_book(factory, tmp_path)
    run_id, session_id = await _seed_session_run(factory)
    candidates = [
        {"description": "候选一：旧钥匙", "type": "clue", "priority": 1},
        {"description": "候选二：午夜修鞋摊", "type": "mystery", "priority": 2},
    ]
    aid, result = await _make_and_adopt(
        factory,
        run_id=run_id,
        session_id=session_id,
        card_id="hooks-draft-multi",
        kind="text",
        payload={"hooks_action": "draft", "candidates": candidates, "project_id": "n1"},
        command_id="cmd-adopt-hooks-multi",
        extra={"choice_indices": [0, 1]},
    )
    assert result["outcome"] == "adopted"
    assert len(result["hook_ids"]) == 2
    assert len(result["effects"]) == 2
    assert all(e["entity_type"] == "hook" and e["undoable"] for e in result["effects"])
    async with factory() as db:
        rows = list(await db.scalars(select(NovelHook).where(NovelHook.novel_id == "n1")))
        assert {r.description for r in rows} == {c["description"] for c in candidates}
        assert (await db.get(AgentArtifact, aid)).status == "adopted"
        for i, effect in enumerate(result["effects"]):
            undo = await cmd.dispatch_command(
                db,
                command_id=f"cmd-undo-hooks-multi-{i}",
                user_id="u1",
                command_type="undo_effect",
                payload={"effect_id": effect["id"]},
                now=_t(10 + i),
            )
            await db.commit()
            assert undo.result["outcome"] in ("undone", "already_undone")
    async with factory() as db:
        assert (await db.scalars(select(NovelHook).where(NovelHook.novel_id == "n1"))).first() is None


def test_adopt_hooks_draft_multiple_candidates_and_undo_all(tmp_path):
    _run(tmp_path, _adopt_hooks_draft_multi_scenario)


async def _adopt_hooks_payoff_stale_scenario(factory, tmp_path):
    from assistant.agent_hook_effect_adapter import hook_snapshot
    from models.hook import NovelHook
    from settings import hooks_service

    await _seed_book(factory, tmp_path)
    run_id, session_id = await _seed_session_run(factory)
    async with factory() as db:
        row = NovelHook(
            id="hook-stale",
            novel_id="n1",
            seq=1,
            description="作者最初写的伏笔",
            type="mystery",
            priority=2,
            status="active",
        )
        db.add(row)
        await db.commit()
        base = hook_snapshot(row)
        artifact = await artifacts.upsert_tool_artifact(
            db,
            session_id=session_id,
            novel_id="n1",
            run_id=run_id,
            card_id="hooks-payoff-stale",
            kind="text",
            payload={
                "hooks_action": "payoff",
                "hook_id": "hook-stale",
                "resolved_chapter_ref": "vol-1-ch-1",
                "payoff_note": "AI 建议的收束说明",
                "base_hook_snapshot": base,
                "project_id": "n1",
            },
            now=_t(1),
        )
        await db.commit()
        aid, version = artifact.id, artifact.target_version
        await hooks_service.patch_hook(
            db, "n1", "hook-stale", {"description": "作者后来手动改过的描述"}
        )
    with pytest.raises(cmd.CommandRejectedError) as excinfo:
        await _dispatch(
            factory,
            "cmd-adopt-hooks-stale",
            {"artifact_id": aid, "expected_target_version": version},
        )
    assert excinfo.value.code == "artifact_target_changed"
    async with factory() as db:
        row = await db.get(NovelHook, "hook-stale")
        assert row.description == "作者后来手动改过的描述"
        assert row.status == "active" and row.payoff_note == ""
        artifact = await db.get(AgentArtifact, aid)
        assert artifact.status == "draft"
        stale, adoptable = await artifacts.artifact_view_state(
            db, novel_id="n1", artifact=artifact
        )
        assert stale is True and adoptable is False
        assert await _count(db, AgentWriteEffect) == 0


def test_adopt_hooks_payoff_rejects_stale_generation_snapshot(tmp_path):
    _run(tmp_path, _adopt_hooks_payoff_stale_scenario)


async def _adopt_hooks_undo_conflict_scenario(factory, tmp_path):
    from models.hook import NovelHook

    await _seed_book(factory, tmp_path)
    run_id, session_id = await _seed_session_run(factory)
    async with factory() as db:
        db.add(
            NovelHook(
                id="hook-conflict",
                novel_id="n1",
                seq=1,
                description="会被手改的伏笔",
                type="mystery",
                priority=2,
                status="active",
            )
        )
        await db.commit()
    aid, result = await _make_and_adopt(
        factory,
        run_id=run_id,
        session_id=session_id,
        card_id="hooks-payoff-conflict",
        kind="text",
        payload={
            "hooks_action": "payoff",
            "hook_id": "hook-conflict",
            "resolved_chapter_ref": "vol-1-ch-1",
            "payoff_note": "AI 收束说明",
            "project_id": "n1",
        },
        command_id="cmd-adopt-hooks-conflict",
    )
    assert result["outcome"] == "adopted"
    async with factory() as db:
        row = await db.get(NovelHook, "hook-conflict")
        row.planned_volume_no = 7
        await db.commit()
    with pytest.raises(cmd.CommandRejectedError) as excinfo:
        async with factory() as db:
            await cmd.dispatch_command(
                db,
                command_id="cmd-undo-hooks-conflict",
                user_id="u1",
                command_type="undo_effect",
                payload={"effect_id": result["effects"][0]["id"]},
                now=_t(9),
            )
    assert excinfo.value.code == "effect_version_conflict"
    async with factory() as db:
        row = await db.get(NovelHook, "hook-conflict")
        assert row.status == "resolved" and row.planned_volume_no == 7
        assert (await db.get(AgentArtifact, aid)).status == "adopted"


def test_adopt_hooks_undo_detects_planned_volume_no_edit_conflict(tmp_path):
    _run(tmp_path, _adopt_hooks_undo_conflict_scenario)
