"""c-agent-kb-memory 3.5 后端管理 API：书级记忆分组投影/停用删除/隔離 + 画像面。"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime

from fastapi import HTTPException
from sqlalchemy import delete as sa_delete
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import models  # noqa: F401
from assistant import agent_interaction_service as interactions
from assistant import memory
from assistant import memory_management_service as management
from assistant.router import (
    clear_writer_profile,
    delete_book_memory_item,
    disable_book_memory_item,
    enable_book_memory_item,
    get_book_memory_management,
    get_writer_profile,
    get_writer_profile_management,
    pause_writer_profile,
)
from db import Base
from models.assistant import BookAgentMemory, BookDecision
from models.project import Novel


def _run(tmp_path, scenario, name="memory_management_api.db"):
    async def _go():
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / name}")
        try:
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            factory = async_sessionmaker(engine, expire_on_commit=False)
            await scenario(factory)
        finally:
            await engine.dispose()

    asyncio.run(_go())


class _Req:
    def __init__(self, body):
        self.body = body

    async def json(self):
        return self.body


async def _seed(factory):
    async with factory() as db:
        # 独立测试库里的决策行；每场景先清 n1/n2/n3，避免重复场景累积。
        await db.execute(sa_delete(BookDecision).where(
            BookDecision.novel_id.in_(("n1", "n2", "n3"))
        ))
        db.add(Novel(
            id="n1", user_id="u1", name="管理书", slug="management-book",
            root_path="/tmp/management-book",
        ))
        db.add(Novel(
            id="n2", user_id="u1", name="同作者另一书", slug="management-book-2",
            root_path="/tmp/management-book-2",
        ))
        db.add(Novel(
            id="n3", user_id="u2", name="别人的书", slug="management-book-3",
            root_path="/tmp/management-book-3",
        ))
        await db.commit()

        rule = await memory.upsert_memory(
            db, "n1", "RULE ACTIVE", kind="writing_rule",
            source_message_id="msg-rule", consent_kind="user_message_instruction",
        )
        disabled = await memory.upsert_memory(
            db, "n1", "RULE DISABLED", kind="writing_rule"
        )
        await memory.set_memory_disabled(db, "n1", disabled.id, disabled=True)
        cleared = await memory.upsert_memory(
            db, "n1", "RULE CLEARED", kind="writing_rule"
        )
        cleared.cleared_at = datetime(2026, 8, 1, 0, 0, 0)
        await db.commit()
        note = await memory.upsert_memory(
            db, "n1", "NOTE ACTIVE", kind="note",
            source_message_id="msg-note", consent_kind="user_message_instruction",
        )
        disc = await memory.upsert_memory(
            db, "n1", "DECISION MEMORY", kind="decision"
        )
        other_rule = await memory.upsert_memory(
            db, "n2", "OTHER BOOK RULE", kind="writing_rule"
        )
        await db.commit()
        dec = await memory.add_decision("n1", "FILE DECISION", "理由", db=db)
        await db.commit()
        return {
            "rule": rule.id, "disabled": disabled.id, "cleared": cleared.id,
            "note": note.id, "decision_memory": disc.id,
            "other_rule": other_rule.id, "file_decision": dec.id,
        }


def test_book_memory_management_projection_groups_sources_and_entries(tmp_path):
    async def scenario(factory):
        ids = await _seed(factory)
        async with factory() as db:
            out = await get_book_memory_management(
                project_id="n1", user={"id": "u1"}, db=db
            )
        assert out["ok"] is True
        assert out["novel_id"] == "n1"
        assert out["main_entry"]["label"] == "设定 › 写作记忆"
        assert out["main_entry"]["always_visible"] is True
        assert out["main_entry"]["key"] == "settings.writing_memory"
        groups = {g["key"]: g for g in out["groups"]}
        assert set(groups) == {"for_body", "for_chat"}
        assert groups["for_body"]["label"] == "用于正文"
        assert groups["for_chat"]["label"] == "只用于对话"
        body_ids = [i["id"] for i in groups["for_body"]["items"]]
        assert body_ids == [ids["rule"]]
        assert groups["for_body"]["count"] == 1
        sub = {s["key"]: s for s in groups["for_chat"]["subgroups"]}
        assert set(sub) == {"notes", "decisions"}
        assert [i["id"] for i in sub["notes"]["items"]] == [ids["note"]]
        decision_items = sub["decisions"]["items"]
        decision_ids = {i["id"] for i in decision_items}
        assert ids["decision_memory"] in decision_ids
        assert ids["file_decision"] in decision_ids
        assert "只用于对话" in groups["for_chat"]["label"]
        # disabled/cleared 不进有效组，列 inactive 且状态/有效位真实
        all_effective_ids = {
            i["id"] for g in out["groups"]
            for i in ([*g.get("items", [])] + [
                x for sg in g.get("subgroups", []) for x in sg["items"]
            ])
        }
        assert ids["disabled"] not in all_effective_ids
        assert ids["cleared"] not in all_effective_ids
        inactive = {i["id"]: i for i in out["inactive"]["items"]}
        assert inactive[ids["disabled"]]["status"] == "disabled"
        assert inactive[ids["disabled"]]["effective"] is False
        assert inactive[ids["cleared"]]["status"] == "cleared"
        assert inactive[ids["cleared"]]["effective"] is False
        assert inactive[ids["cleared"]]["cleared_at"].startswith("2026-08-01")

        rule = groups["for_body"]["items"][0]
        assert rule["kind"] == "writing_rule" and rule["effective"] is True
        assert rule["status"] == "active"
        assert rule["source"]["message_id"] == "msg-rule"
        assert rule["source"]["kind"] == "user_message"
        assert rule["source"]["consent_kind"] == "user_message_instruction"
        assert rule["revision"] and rule["version"] == rule["revision"]
        assert "disable" in rule["actions"] and "delete" in rule["actions"]
        assert rule["locator"] == f"settings.writing-memory:{ids['rule']}"
        assert inactive[ids["disabled"]]["actions"] == ["enable", "delete"]
        assert inactive[ids["cleared"]]["actions"] == ["delete"]
        # 同 user 的其它书/其他 user 的数据不泄漏
        assert ids["other_rule"] not in all_effective_ids
        assert all(
            i["id"] != ids["other_rule"] for i in out["inactive"]["items"]
        )
        # 只有两个清空组，没有清空决策/全部
        assert [g["key"] for g in out["clear_groups"]] == [
            "clear_writing_rules", "clear_notes"
        ]
        assert "profile" in out and out["profile"]["entry"]["label"] == "控制中心 › 作家画像"

        # IDOR：别的 user 读不到 n1；同 user 用错书也读不到 n1 条目
        async with factory() as db:
            try:
                await get_book_memory_management(
                    project_id="n1", user={"id": "u2"}, db=db
                )
            except HTTPException as exc:
                assert exc.status_code == 404
            else:
                raise AssertionError("u2 读取 n1 管理面未 404")
            # 用 n2 的 owner 视角读 n2：只有 n2 的 rule，没有 n1 条目
            out2 = await get_book_memory_management(
                project_id="n2", user={"id": "u1"}, db=db
            )
            ids2 = {i["id"] for g in out2["groups"]
                    for i in [*g.get("items", [])] if i}
            assert ids["other_rule"] in ids2
            assert ids["rule"] not in ids2

    _run(tmp_path, scenario)


def test_disable_enable_delete_single_item_and_cross_book_isolation(tmp_path):
    async def scenario(factory):
        ids = await _seed(factory)
        async with factory() as db:
            res = await disable_book_memory_item(
                project_id="n1", memory_id=ids["rule"],
                request=_Req({"disabled": True}), user={"id": "u1"}, db=db,
            )
            assert res["ok"] is True and res["item"]["status"] == "disabled"
            row = await db.get(BookAgentMemory, ids["rule"])
            assert row.disabled_at is not None and row.cleared_at is None
            out = await management.book_memory_management_view(db, novel_id="n1")
            assert ids["rule"] not in {
                i["id"] for i in out["groups"][0]["items"]
            }
            assert ids["rule"] in {i["id"] for i in out["inactive"]["items"]}
            # enable 恢复
            er = await enable_book_memory_item(
                project_id="n1", memory_id=ids["rule"],
                user={"id": "u1"}, db=db,
            )
            assert er["ok"] is True and er["item"]["status"] == "active"
            assert (await db.get(BookAgentMemory, ids["rule"])).disabled_at is None
            # delete 单条 note；其他本书记忆/决策不受影响
            dr = await delete_book_memory_item(
                project_id="n1", memory_id=ids["note"],
                user={"id": "u1"}, db=db,
            )
            assert dr["ok"] is True and dr["deleted"] is True
            assert await db.get(BookAgentMemory, ids["note"]) is None
            assert await db.get(BookAgentMemory, ids["rule"]) is not None
            assert len(await memory.list_decisions("n1", db=db)) == 1
            # SQLite 决策逐条 disable/enable/delete
            await memory.set_decision_disabled(
                "n1", ids["file_decision"], disabled=True, db=db
            )
            assert await memory.list_decisions("n1", db=db) == []
            assert len(await memory.list_decisions(
                "n1", include_inactive=True, db=db
            )) == 1
            await memory.set_decision_disabled(
                "n1", ids["file_decision"], disabled=False, db=db
            )
            assert len(await memory.list_decisions("n1", db=db)) == 1
            assert await memory.delete_decision(
                "n1", ids["file_decision"], db=db
            ) is True
            assert await memory.list_decisions(
                "n1", include_inactive=True, db=db
            ) == []

        # 跨书：用 n1 的 API key 去停用 n2 的记忆 → 404，n2 数据不动
        async with factory() as db:
            try:
                await disable_book_memory_item(
                    project_id="n1", memory_id=ids["other_rule"],
                    request=_Req({"disabled": True}), user={"id": "u1"}, db=db,
                )
            except HTTPException as exc:
                assert exc.status_code == 404
            else:
                raise AssertionError("同用户跨书停用未 404")
            assert (await db.get(BookAgentMemory, ids["other_rule"])).disabled_at is None
            # 别的 user 用自己的书 id 停用 u1 的记忆也 404（书主权先判）
            try:
                await disable_book_memory_item(
                    project_id="n3", memory_id=ids["other_rule"],
                    request=_Req({"disabled": True}), user={"id": "u2"}, db=db,
                )
            except HTTPException as exc:
                assert exc.status_code == 404
            else:
                raise AssertionError("跨账号停用未 404")
            # 用 n2 的 owner u1 试着删 n1 的 rule → 书范围不匹配，404
            try:
                await delete_book_memory_item(
                    project_id="n2", memory_id=ids["rule"],
                    user={"id": "u1"}, db=db,
                )
            except HTTPException as exc:
                assert exc.status_code == 404
            else:
                raise AssertionError("跨书删除未 404")
            assert await db.get(BookAgentMemory, ids["rule"]) is not None

    _run(tmp_path, scenario, name="memory_management_idor.db")


def test_profile_management_surface_pause_clear_and_isolation(tmp_path):
    async def scenario(factory):
        async with factory() as db:
            db.add(Novel(
                id="n1", user_id="u1", name="画像书", slug="profile-management-book",
                root_path="/tmp/profile-management-book",
            ))
            db.add(Novel(
                id="n2", user_id="u2", name="别人书", slug="profile-management-book-2",
                root_path="/tmp/profile-management-book-2",
            ))
            await db.commit()
            # 无项目的 u2 不能访问 u1 书上的 profile 管理面
            try:
                await get_writer_profile_management(
                    project_id="n1", user={"id": "u2"}, db=db
                )
            except HTTPException as exc:
                assert exc.status_code == 404
            else:
                raise AssertionError("跨账号画像管理面未 404")
            out = await get_writer_profile_management(
                project_id="n1", user={"id": "u1"}, db=db
            )
            assert out["entry"]["label"] == "控制中心 › 作家画像"
            assert out["status"] in {"empty", "active", "paused", "cleared"}
            assert out["actions"]["pause"].endswith("/profile/pause")
            # 暂停/恢复 API 需要书主权（u2 用 u1 的书 → 404）
            try:
                await pause_writer_profile(
                    project_id="n1", request=_Req({"paused": True}),
                    user={"id": "u2"}, db=db,
                )
            except HTTPException as exc:
                assert exc.status_code == 404
            else:
                raise AssertionError("跨账号 pause 未 404")
            await pause_writer_profile(
                project_id="n1", request=_Req({"paused": True}),
                user={"id": "u1"}, db=db,
            )
            view = await get_writer_profile_management(
                project_id="n1", user={"id": "u1"}, db=db
            )
            assert view["paused"] is True and view["status"] == "paused"
            await pause_writer_profile(
                project_id="n1", request=_Req({"paused": False}),
                user={"id": "u1"}, db=db,
            )
            # 敏感提案 pending 出现在画像管理面；批准后写入
            from assistant import profile as profile_service

            res = await profile_service.update_sections(
                db, user_id="u1", novel_id="n1",
                updates={"contract": "合同隐藏内容"}, kind="chat_collect",
            )
            assert res["pending"] is True
            iid = res["interaction_id"]
            view2 = await get_writer_profile_management(
                project_id="n1", user={"id": "u1"}, db=db
            )
            assert any(p["id"] == iid for p in view2["pending_proposals"])
            assert all("合同隐藏内容" not in json.dumps(p) for p in view2["pending_proposals"])
            apr = await interactions.approve_interaction(
                db, iid, user_id="u1", final_text='{"contract": "已批准合同"}'
            )
            await db.commit()
            assert apr.status == "approved"
            view3 = await get_writer_profile_management(
                project_id="n1", user={"id": "u1"}, db=db
            )
            assert "已批准合同" in json.dumps(view3["sections"], ensure_ascii=False)
            assert all(p["id"] != iid for p in view3["pending_proposals"])
            # 清空画像并验证 cleared 状态
            cleared = await clear_writer_profile(
                project_id="n1", user={"id": "u1"}, db=db
            )
            assert cleared["ok"] is True
            view4 = await get_writer_profile_management(
                project_id="n1", user={"id": "u1"}, db=db
            )
            assert view4["cleared"] is True and view4["status"] == "cleared"
            assert view4["cleared_at"] is not None
            # GET /profile 仍 owner 校验且返回新管理字段
            try:
                await get_writer_profile(project_id="n1", user={"id": "u2"}, db=db)
            except HTTPException as exc:
                assert exc.status_code == 404
            else:
                raise AssertionError("跨账号 GET profile 未 404")
            got = await get_writer_profile(project_id="n1", user={"id": "u1"}, db=db)
            assert got["clearedAt"] is not None and got["status"] == "cleared"

    _run(tmp_path, scenario, name="profile_management_surface.db")
