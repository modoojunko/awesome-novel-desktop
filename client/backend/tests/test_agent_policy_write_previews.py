"""c-agent-policy-approval 2.3：剩余写工具的真实写链 preview。

覆盖：每个 write 工具都挂 preview_builder；状态动作读真实章；新增卷/章用
实际下一个号；KB create/update 用真实校验链空跑后 rollback；非法参数/缺目标
抛 PreviewRejected；_prepare_approval_inputs 把 entity 与 target_versions 交给
审批绑定，且 preview 不产生任何业务写或 effect。
"""

from __future__ import annotations

import asyncio
import inspect
import json
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import db as db_mod
import models  # noqa: F401 —— 注册 Base.metadata 全部表
from assistant.agent_loop_executor import _RunLoopExecution
from assistant.tool_contracts import validate_args
from assistant.tools import TOOL_REGISTRY, PreviewRejected, get_tool
from db import Base
from models.agent_runtime import AgentWriteEffect
from models.chapter import Chapter, ChapterContent, ChapterRequiredChange
from models.character import Character
from models.kb import KbEntry, KbEntryTag, KbLibrary
from models.project import Novel
from models.volume import Volume
from repositories import chapter_repo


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


def _run(tmp_path, scenario, name="agent_policy_write_previews.db"):
    path = tmp_path / name

    async def _go():
        engine = _new_engine(path)
        try:
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            factory = async_sessionmaker(engine, expire_on_commit=False)
            await scenario(factory)
        finally:
            await engine.dispose()

    asyncio.run(_go())


def _t(second: int = 0) -> datetime:
    return datetime(2026, 1, 1, 12, 0) + timedelta(seconds=second)


async def _count(db, model) -> int:
    return int(
        (await db.scalar(select(func.count()).select_from(model))) or 0
    )


async def _seed_preview_fixture(factory, tmp_path) -> dict:
    async with factory() as db:
        db.add(
            Novel(
                id="n1",
                user_id="u1",
                name="预览测试书",
                slug="policy-write-preview-book",
                root_path=str(tmp_path / "novel"),
            )
        )
        await db.flush()
        db.add(
            Character(
                id="char-1",
                novel_id="n1",
                seq=1,
                name="甲",
                role="配角",
                persona="旧人设",
                aliases='["阿甲"]',
                dossier='{"background":"旧背景"}',
                cog="{}",
            )
        )
        volume = Volume(
            project_id="n1",
            volume_no=1,
            title="旧卷名",
            summary="旧主旨",
            core_conflict="旧冲突",
            ending="旧结尾",
            chapter_target=3,
            antagonist_type="人物",
            antagonist_line="旧反派",
        )
        db.add(volume)
        await db.flush()

        def chapter(
            ref: str,
            no: int,
            status: str,
            outline_status: str,
            *,
            prose: str = "",
            summary: str = "",
            primary_mood: str | None = None,
            required: str = "",
            confirmed_at: datetime | None = None,
            archived_at: datetime | None = None,
            ghost_of: str | None = None,
        ) -> Chapter:
            row = Chapter(
                project_id="n1",
                volume_id=volume.id,
                chapter_no=no,
                ref=ref,
                title=f"第{no}章",
                status=status,
                outline_status=outline_status,
                summary=summary,
                primary_mood=primary_mood,
                confirmed_at=confirmed_at,
                archived_at=archived_at,
                ghost_of=ghost_of,
            )
            if required:
                row.required_changes.append(
                    ChapterRequiredChange(content=required, sort_order=0)
                )
            if prose:
                row.content = ChapterContent(prose=prose)
            db.add(row)
            return row

        # 有可确认的完整章纲（confirm 的 gate 通过；正文短不影响确认）。
        chapter(
            "vol-1-ch-1",
            1,
            "draft",
            "in_progress",
            summary="旧概要",
            primary_mood="紧张",
            required="完成变化",
            prose="第一章正文",
        )
        # 已确认（unconfirm 前后对比）。正文为空 → 撤销后 outline_status=unfilled。
        chapter(
            "vol-1-ch-2",
            2,
            "confirmed",
            "confirmed",
            confirmed_at=_t(1),
        )
        # 缺确认 gate 必填项（confirm 拒绝）；正文够长（archive 可预览）。
        chapter(
            "vol-1-ch-3",
            3,
            "draft",
            "unfilled",
            prose="正" * 120,
        )
        # 已归档（unarchive 前后对比）。
        chapter(
            "vol-1-ch-4",
            4,
            "archived",
            "unfilled",
            archived_at=_t(2),
            prose="归档正文" * 30,
        )
        # 旧稿支线（archive 拒绝）。
        chapter(
            "vol-1-ch-5",
            5,
            "draft",
            "in_progress",
            ghost_of="vol-1-ch-1",
            prose="正" * 120,
        )
        # 正文不足 100 字（archive 拒绝）。
        chapter("vol-1-ch-6", 6, "draft", "in_progress", prose="太短。")

        kb = KbEntry(
            user_id="u1",
            genre="都市",
            concept="手法",
            concept_id="都市:手法",
            title="旧标题",
            instruction="交手先守后攻。",
            payload_json=json.dumps(
                {"instruction": "交手先守后攻。", "scene": "打斗"},
                ensure_ascii=False,
            ),
            when_json="{}",
            rev=1,
            status="active",
        )
        db.add(kb)
        await db.flush()
        kb_id = kb.id
        await db.commit()
        return {"volume_id": volume.id, "kb_entry_id": kb_id}


async def _preview(name: str, args: dict, project):
    tool = get_tool(name)
    assert tool is not None and tool.preview_builder is not None, name
    built = tool.preview_builder(args, project)
    if inspect.isawaitable(built):
        built = await built
    return built


def _change_map(preview: dict) -> dict:
    return {item["field"]: item for item in preview.get("changes", [])}


def test_every_write_tool_has_preview_builder():
    write_tools = [tool for tool in TOOL_REGISTRY if tool.kind == "write"]
    assert len(write_tools) == 14
    assert [tool.name for tool in write_tools if tool.preview_builder is None] == []


def test_new_write_tool_schemas_reject_bad_shapes():
    bad_shapes = {
        "confirm_chapter": {},
        "unconfirm_chapter": {},
        "archive_chapter": {},
        "unarchive_chapter": {},
        "add_volume": {"title": 1},
        "add_chapter": {"fields": "bad"},
        "kb_create_entry": {"genre": "都市", "concept": "手法"},
        "kb_update_entry": {"entry_id": "x", "fields": "bad"},
    }
    for name, args in bad_shapes.items():
        tool = get_tool(name)
        assert tool is not None, name
        assert validate_args(tool, args), name


async def _chapter_preview_scenario(factory, tmp_path, monkeypatch):
    monkeypatch.setattr(db_mod, "async_session", factory)
    from workflow import tier as tier_mod

    monkeypatch.setattr(tier_mod, "tier_bypass", lambda: False)
    await _seed_preview_fixture(factory, tmp_path)
    project = SimpleNamespace(id="n1")

    card = await _preview(
        "confirm_chapter", {"chapter_ref": "vol-1-ch-1"}, project
    )
    assert card["entity"] == "chapter:vol-1-ch-1"
    changes = _change_map(card)
    assert changes["status"]["before"] == "draft"
    assert changes["status"]["after"] == "confirmed"
    assert changes["outline_status"]["after"] == "confirmed"

    card = await _preview(
        "unconfirm_chapter", {"chapter_ref": "vol-1-ch-2"}, project
    )
    assert card["entity"] == "chapter:vol-1-ch-2"
    changes = _change_map(card)
    assert changes["status"]["before"] == "confirmed"
    assert changes["status"]["after"] == "draft"
    assert changes["outline_status"]["after"] == "unfilled"
    assert changes["confirmed_at"]["before"] is not None
    assert changes["confirmed_at"]["after"] is None

    card = await _preview(
        "archive_chapter", {"chapter_ref": "vol-1-ch-3"}, project
    )
    assert card["entity"] == "chapter:vol-1-ch-3"
    assert _change_map(card)["status"] == {
        "field": "status",
        "label": "章状态",
        "before": "draft",
        "after": "archived",
    }

    card = await _preview(
        "unarchive_chapter", {"chapter_ref": "vol-1-ch-4"}, project
    )
    assert card["entity"] == "chapter:vol-1-ch-4"
    changes = _change_map(card)
    assert changes["status"]["before"] == "archived"
    assert changes["status"]["after"] == "draft"
    assert changes["archived_at"]["before"] is not None
    assert changes["archived_at"]["after"] is None

    # 拒绝路径：缺目标 / 空 ref / 缺确认门槛 / 归档章 / 支线 / 正文字数。
    for name in (
        "confirm_chapter",
        "unconfirm_chapter",
        "archive_chapter",
        "unarchive_chapter",
    ):
        with pytest.raises(PreviewRejected):
            await _preview(name, {"chapter_ref": "vol-1-ch-999"}, project)
        with pytest.raises(PreviewRejected):
            await _preview(name, {}, project)
    with pytest.raises(PreviewRejected) as exc:
        await _preview(
            "confirm_chapter", {"chapter_ref": "vol-1-ch-3"}, project
        )
    assert "章纲确认失败" in str(exc.value)
    with pytest.raises(PreviewRejected):
        await _preview(
            "confirm_chapter", {"chapter_ref": "vol-1-ch-4"}, project
        )
    with pytest.raises(PreviewRejected):
        await _preview(
            "archive_chapter", {"chapter_ref": "vol-1-ch-5"}, project
        )
    with pytest.raises(PreviewRejected) as exc:
        await _preview(
            "archive_chapter", {"chapter_ref": "vol-1-ch-6"}, project
        )
    assert "不足 100 字" in str(exc.value)

    # preview 只读：状态/正文/版本/effect 全未变。
    async with factory() as db:
        row1 = await chapter_repo.get_by_ref(db, "n1", "vol-1-ch-1")
        row2 = await chapter_repo.get_by_ref(db, "n1", "vol-1-ch-2")
        row4 = await chapter_repo.get_by_ref(db, "n1", "vol-1-ch-4")
        assert row1 is not None and row1.status == "draft"
        assert row2 is not None and row2.status == "confirmed"
        assert row4 is not None and row4.status == "archived"
        assert await _count(db, AgentWriteEffect) == 0


def test_chapter_status_previews_read_real_state_and_reject_bad_targets(
    tmp_path, monkeypatch
):
    _run(
        tmp_path,
        lambda factory: _chapter_preview_scenario(
            factory, tmp_path, monkeypatch
        ),
    )


async def _add_preview_scenario(factory, tmp_path, monkeypatch):
    monkeypatch.setattr(db_mod, "async_session", factory)
    await _seed_preview_fixture(factory, tmp_path)
    project = SimpleNamespace(id="n1")

    card = await _preview("add_volume", {}, project)
    assert card["entity"] == "volume:vol-2"
    changes = _change_map(card)
    assert changes["volume_no"]["before"] is None
    assert changes["volume_no"]["after"] == 2
    assert changes["title"]["after"] == "第2卷"

    card = await _preview("add_volume", {"title": "新卷"}, project)
    assert _change_map(card)["title"]["after"] == "新卷"

    args = {
        "volume_ref": "vol-1",
        "title": "新章",
        "fields": {
            "summary": "新概要",
            "primary_mood": "紧张",
            "characters": ["甲"],
            "required_changes": ["发生变化"],
        },
    }
    card = await _preview("add_chapter", args, project)
    assert card["entity"] == "chapter:vol-1-ch-7"
    changes = _change_map(card)
    assert changes["title"]["before"] == ""
    assert changes["title"]["after"] == "新章"
    assert changes["volume_ref"]["after"] == "vol-1《旧卷名》"
    assert changes["chapter_ref"]["after"] == "vol-1-ch-7"
    assert changes["summary"]["before"] == ""
    assert changes["summary"]["after"] == "新概要"
    assert changes["characters"]["before"] == []
    assert changes["characters"]["after"] == ["甲"]
    assert changes["primary_mood"]["after"] == "紧张"
    assert changes["required_changes"]["after"] == ["发生变化"]

    # 默认卷 ref 与空标题仍可预览。
    card = await _preview("add_chapter", {"volume_ref": "vol-1"}, project)
    assert card["entity"] == "chapter:vol-1-ch-7"
    assert _change_map(card)["title"]["after"] == ""

    async with factory() as db:
        assert await _count(db, Volume) == 1
        assert await _count(db, Chapter) == 6
        assert await _count(db, AgentWriteEffect) == 0

    # 参数/目标错误 → PreviewRejected，不弹卡也不写入。
    for bad_args in (
        {"volume_ref": "vol-999", "title": "x"},
        {"volume_ref": "abc", "title": "x"},
        {"volume_ref": "vol-1", "title": "x", "fields": "bad"},
        {"volume_ref": "vol-1", "title": "x", "fields": {"不存在的字段": "x"}},
        {
            "volume_ref": "vol-1",
            "title": "x",
            "fields": {"summary": "长" * 301},
        },
    ):
        with pytest.raises(PreviewRejected):
            await _preview("add_chapter", bad_args, project)
    async with factory() as db:
        assert await _count(db, Chapter) == 6


def test_add_volume_and_add_chapter_previews_use_actual_next_target(
    tmp_path, monkeypatch
):
    _run(
        tmp_path,
        lambda factory: _add_preview_scenario(
            factory, tmp_path, monkeypatch
        ),
    )


async def _kb_preview_scenario(factory, tmp_path, monkeypatch):
    monkeypatch.setattr(db_mod, "async_session", factory)
    seeded = await _seed_preview_fixture(factory, tmp_path)
    entry_id = seeded["kb_entry_id"]
    project = SimpleNamespace(id="n1")

    card = await _preview(
        "kb_update_entry",
        {
            "entry_id": entry_id,
            "fields": {
                "title": "新标题",
                "instruction": "交手先守后攻。",
            },
        },
        project,
    )
    assert card["entity"] == f"kb_entry:{entry_id}"
    changes = _change_map(card)
    assert changes["title"]["before"] == "旧标题"
    assert changes["title"]["after"] == "新标题"
    assert changes["instruction"]["after"] == "交手先守后攻。"

    create_args = {
        "genre": "都市",
        "concept": "手法",
        "title": "新条目",
        "payload": {"instruction": "交手先守后攻。", "scene": "打斗"},
        "instruction": "交手先守后攻。",
    }
    card = await _preview("kb_create_entry", create_args, project)
    assert card["entity"] == "kb_entry:new"
    changes = _change_map(card)
    assert changes["title"]["before"] == ""
    assert changes["title"]["after"] == "新条目"
    assert changes["payload"]["before"] == {}
    assert changes["payload"]["after"] == {
        "instruction": "交手先守后攻。",
        "scene": "打斗",
    }
    assert changes["instruction"]["after"] == "交手先守后攻。"

    # 两次 preview 的校验链都在独立 session 内 rollback：行/标签/默认库/effect 零变化。
    async with factory() as db:
        row = await db.get(KbEntry, entry_id)
        assert row is not None and row.title == "旧标题" and row.rev == 1
        assert await _count(db, KbEntry) == 1
        assert await _count(db, KbEntryTag) == 0
        assert await _count(db, KbLibrary) == 0
        assert await _count(db, AgentWriteEffect) == 0

    # 缺目标、字段白名单、payload、rev CAS、gate 失败均在 preview 前拒绝。
    with pytest.raises(PreviewRejected):
        await _preview(
            "kb_update_entry",
            {"entry_id": "missing", "fields": {"title": "x"}},
            project,
        )
    for args in (
        {"entry_id": entry_id, "fields": "bad"},
        {"entry_id": entry_id, "fields": {}},
        {"entry_id": entry_id, "fields": {"bogus": "x"}},
        {"entry_id": entry_id, "fields": {"payload": "bad"}},
        {"entry_id": entry_id, "fields": {"title": "x"}, "rev": "bad"},
        {"entry_id": entry_id, "fields": {"title": "x"}, "rev": 999},
    ):
        with pytest.raises(PreviewRejected):
            await _preview("kb_update_entry", args, project)
    with pytest.raises(PreviewRejected) as exc:
        await _preview(
            "kb_update_entry",
            {"entry_id": entry_id, "fields": {"title": "x"}, "rev": 999},
            project,
        )
    assert "已被修改" in str(exc.value)
    with pytest.raises(PreviewRejected):
        await _preview("kb_create_entry", {"genre": "", "concept": "手法",
                                            "title": "x",
                                            "payload": {"instruction": "x。",
                                                        "scene": "打斗"}}, project)
    with pytest.raises(PreviewRejected):
        await _preview("kb_create_entry", {**create_args, "payload": {}}, project)
    with pytest.raises(PreviewRejected):
        await _preview(
            "kb_create_entry",
            {**create_args, "payload": {"instruction": "x"}},
            project,
        )
    async with factory() as db:
        assert await _count(db, KbEntry) == 1


def test_kb_previews_use_real_write_validation_and_roll_back(
    tmp_path, monkeypatch
):
    _run(
        tmp_path,
        lambda factory: _kb_preview_scenario(
            factory, tmp_path, monkeypatch
        ),
    )


async def _prepared_card_scenario(factory, tmp_path, monkeypatch):
    """_prepare_approval_inputs 对 8 个剩余写工具都给 entity+changes+targets。"""
    monkeypatch.setattr(db_mod, "async_session", factory)
    from workflow import tier as tier_mod

    monkeypatch.setattr(tier_mod, "tier_bypass", lambda: False)
    seeded = await _seed_preview_fixture(factory, tmp_path)
    entry_id = seeded["kb_entry_id"]
    executor = SimpleNamespace(
        ctx=SimpleNamespace(
        novel_id="n1",
        user_id="u1",
        worker=SimpleNamespace(session_factory=factory),
        )
    )
    cases = {
        "write_volume_fields": (
            {"ref": "vol-1", "fields": {"title": "新卷名"}},
            "volume:vol-1",
        ),
        "write_chapter_fields": (
            {"chapter_ref": "vol-1-ch-1", "fields": {"summary": "新概要"}},
            "chapter:vol-1-ch-1",
        ),
        "confirm_chapter": (
            {"chapter_ref": "vol-1-ch-1"},
            "chapter:vol-1-ch-1",
        ),
        "unconfirm_chapter": (
            {"chapter_ref": "vol-1-ch-2"},
            "chapter:vol-1-ch-2",
        ),
        "archive_chapter": (
            {"chapter_ref": "vol-1-ch-3"},
            "chapter:vol-1-ch-3",
        ),
        "unarchive_chapter": (
            {"chapter_ref": "vol-1-ch-4"},
            "chapter:vol-1-ch-4",
        ),
        "add_volume": ({"title": "新卷"}, "volume:vol-2"),
        "add_chapter": (
            {
                "volume_ref": "vol-1",
                "title": "新章",
                "fields": {"summary": "新概要"},
            },
            "chapter:vol-1-ch-7",
        ),
        "kb_create_entry": (
            {
                "genre": "都市",
                "concept": "手法",
                "title": "新条目",
                "payload": {
                    "instruction": "交手先守后攻。",
                    "scene": "打斗",
                },
                "instruction": "交手先守后攻。",
            },
            "kb_entry:new",
        ),
        "kb_update_entry": (
            {"entry_id": entry_id, "fields": {"title": "新标题"}},
            f"kb_entry:{entry_id}",
        ),
    }
    for tool_name, (args, expected_entity) in cases.items():
        tool = get_tool(tool_name)
        assert tool is not None
        assert validate_args(tool, args) == [], tool_name
        preview, targets = await _RunLoopExecution._prepare_approval_inputs(
            executor,
            tool_name, args
        )
        assert preview["entity"] == expected_entity, tool_name
        assert preview["changes"], tool_name
        assert expected_entity in targets, (tool_name, targets)

    # 非法 preview 从 _prepare_approval_inputs 直接冒泡 PreviewRejected。
    with pytest.raises(PreviewRejected):
        await _RunLoopExecution._prepare_approval_inputs(
            executor, "confirm_chapter", {"chapter_ref": "vol-1-ch-999"}
        )
    with pytest.raises(PreviewRejected):
        await _RunLoopExecution._prepare_approval_inputs(
            executor, "confirm_chapter", {}
        )
    with pytest.raises(PreviewRejected):
        await _RunLoopExecution._prepare_approval_inputs(
            executor, "kb_update_entry",
            {"entry_id": entry_id, "fields": {"bogus": "x"}},
        )


def test_prepare_approval_inputs_carries_entity_and_target_versions(
    tmp_path, monkeypatch
):
    _run(
        tmp_path,
        lambda factory: _prepared_card_scenario(
            factory, tmp_path, monkeypatch
        ),
    )


async def _character_preview_scenario(factory, tmp_path, monkeypatch):
    monkeypatch.setattr(db_mod, "async_session", factory)
    from assistant import tools_settings

    monkeypatch.setattr(tools_settings, "async_session", factory)
    await _seed_preview_fixture(factory, tmp_path)
    project = SimpleNamespace(id="n1")

    card = await _preview(
        "write_character_fields",
        {
            "name": "甲",
            "fields": {
                "persona": "新人设",
                "aliases": ["阿甲", "小甲"],
                "dossier": {"background": "新背景"},
            },
        },
        project,
    )
    assert card["entity"] == "character:甲"
    changes = _change_map(card)
    assert changes["persona"]["before"] == "旧人设"
    assert changes["persona"]["after"] == "新人设"
    assert changes["aliases"]["before"] == ["阿甲"]
    assert changes["dossier"]["before"] == {"background": "旧背景"}

    dotted = await _preview(
        "write_character_fields",
        {"name": "甲", "fields": {"dossier.background": "点号旧背景"}},
        project,
    )
    assert _change_map(dotted)["dossier.background"]["before"] == "旧背景"

    bad_args = [
        {},
        {"name": "甲"},
        {"name": "不存在的角色", "fields": {"persona": "x"}},
        {"character_id": "missing-id", "fields": {"persona": "x"}},
        {"name": "甲", "fields": {"bogus": "x"}},
        {"name": "甲", "fields": {"dossier": "not-a-map"}},
        {"name": "甲", "fields": {"aliases": "not-a-list"}},
        {"name": "甲", "fields": {"role": "工具人"}},
        {"name": "甲", "fields": {"name": "   "}},
    ]
    for args in bad_args:
        with pytest.raises(PreviewRejected):
            await _preview("write_character_fields", args, project)

    # preview 只读：角色字段与版本均未变化。
    async with factory() as db:
        row = await db.get(Character, "char-1")
        assert row is not None
        assert row.persona == "旧人设"
        assert json.loads(row.aliases) == ["阿甲"]
        assert row.rev == 1


def test_write_character_fields_preview_rejects_unknown_target_and_fields(
    tmp_path, monkeypatch
):
    _run(
        tmp_path,
        lambda factory: _character_preview_scenario(
            factory, tmp_path, monkeypatch
        ),
    )
