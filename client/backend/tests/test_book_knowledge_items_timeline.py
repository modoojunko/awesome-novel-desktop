"""物品聚合 + 时间线只读接口（c-book-knowledge items/timeline）。"""

import asyncio
import uuid

from fastapi.testclient import TestClient

from auth_local.middleware import get_current_user
from db import async_session
from main import app
from models.chapter import (
    Chapter,
    ChapterItemChange,
    ChapterKnowledgeChange,
    ChapterRelationChange,
    ChapterSettingChange,
)
from models.hook import NovelHook
from models.project import Novel
from models.user import User
from models.volume import Volume


def _run(coro):
    return asyncio.run(coro)


async def _seed():
    uid = f"bk{uuid.uuid4().hex[:10]}"
    async with async_session() as db:
        db.add(User(id=uid, email=f"{uid}@t.local", password_hash="x", display_name="知识总览"))
        novel = Novel(
            user_id=uid, name=f"物品书{uuid.uuid4().hex[:6]}", slug=uuid.uuid4().hex[:12],
            root_path=f"./data/{uuid.uuid4().hex[:12]}", source="manual", current_phase="write",
        )
        db.add(novel)
        await db.flush()
        vol1 = Volume(project_id=novel.id, volume_no=1, title="第一卷")
        vol2 = Volume(project_id=novel.id, volume_no=2, title="第二卷")
        db.add_all([vol1, vol2])
        await db.flush()
        ch1 = Chapter(project_id=novel.id, volume_id=vol1.id, chapter_no=1, ref="vol-1-ch-1", title="灰港", status="archived")
        ch2 = Chapter(project_id=novel.id, volume_id=vol1.id, chapter_no=2, ref="vol-1-ch-2", title="旧星区", status="archived")
        ch3 = Chapter(project_id=novel.id, volume_id=vol2.id, chapter_no=1, ref="vol-2-ch-1", title="回响", status="archived")
        db.add_all([ch1, ch2, ch3])
        await db.flush()
        db.add_all([
            ChapterItemChange(chapter_id=ch1.id, sort_order=1, item_name="半块玉佩", change_type="obtain", holder_name="阿蓟", detail="灰港得到半块玉佩", status="accepted", evidence="她拾起半块玉佩"),
            ChapterItemChange(chapter_id=ch2.id, sort_order=2, item_name="半块玉佩", change_type="transfer", holder_name="林野", detail="旧星区入口交给林野", status="accepted", evidence="阿蓟把玉佩递了过去"),
            ChapterItemChange(chapter_id=ch2.id, sort_order=3, item_name="半块玉佩", change_type="destroy", holder_name="", detail="待确认的损毁猜测", status="pending", evidence=""),
            ChapterItemChange(chapter_id=ch1.id, sort_order=4, item_name="假物品", change_type="obtain", holder_name="某人", detail="驳回", status="rejected", evidence=""),
            ChapterItemChange(chapter_id=ch3.id, sort_order=1, item_name="旧地图", change_type="modify", holder_name="", detail="地图上多了一道新航线", status="accepted", evidence=""),
            ChapterSettingChange(chapter_id=ch1.id, sort_order=0, area="势力", content="守夜人接管城门", status="accepted", evidence="守夜人接管了城门"),
            ChapterRelationChange(chapter_id=ch2.id, sort_order=0, owner_name="阿蓟", other_name="林野", rel_type="搭档", change_note="从戒备转为并肩", status="accepted", evidence="两人背靠背站着"),
            ChapterKnowledgeChange(chapter_id=ch2.id, sort_order=1, character_name="阿蓟", fact="林野的真实身份", learned=False, status="accepted", evidence="她并不知道他是谁"),
        ])
        db.add_all([
            NovelHook(id=str(uuid.uuid4()), novel_id=novel.id, seq=1, description="旧航标熄灭", type="mystery", priority=2, status="resolved", introduced_chapter_id=ch1.id, resolved_chapter_id=ch3.id, payoff_note="林野承认是他关掉了航标"),
            NovelHook(id=str(uuid.uuid4()), novel_id=novel.id, seq=2, description="尚未发生", type="clue", priority=1, status="active"),
        ])
        await db.commit()
        return uid, novel.id


def test_items_and_timeline_aggregate_only_accepted_changes_in_volume_order():
    uid, novel_id = _run(_seed())

    async def _override():
        return {"id": uid}

    app.dependency_overrides[get_current_user] = _override
    try:
        with TestClient(app) as c:
            r = c.get(f"/api/novels/{novel_id}/book-knowledge/items")
            assert r.status_code == 200, r.text
            data = r.json()["data"]
            names = [it["name"] for it in data["items"]]
            assert names == ["半块玉佩", "旧地图"]
            jade = data["items"][0]
            assert jade["holder"] == "林野"
            assert jade["first_chapter"]["chapter_no"] == 1
            assert [ch["change_type"] for ch in jade["changes"]] == ["obtain", "transfer"]
            assert jade["changes"][0]["chapter_ref"] == "vol-1-ch-1"
            assert jade["changes"][1]["holder_name"] == "林野"
            assert jade["changes"][0]["is_current"] is False
            assert jade["changes"][1]["is_current"] is True
            assert "假物品" not in names

            t = c.get(f"/api/novels/{novel_id}/book-knowledge/timeline")
            assert t.status_code == 200, t.text
            events = t.json()["data"]["events"]
            assert len(events) == 8
            orders = [(e["volume_no"], e["chapter_no"]) for e in events]
            assert orders == sorted(orders)
            kinds = [e["kind"] for e in events]
            assert kinds.count("item") == 3
            assert kinds.count("hook") == 2
            assert kinds.count("setting") == 1 and kinds.count("relation") == 1 and kinds.count("knowledge") == 1
            assert all("假物品" not in e["title"] for e in events)
            assert any("旧航标熄灭" in e["title"] and "收束" in e["title"] for e in events)

            missing = c.get("/api/novels/missing/book-knowledge/timeline")
            assert missing.status_code == 404
    finally:
        app.dependency_overrides.clear()
