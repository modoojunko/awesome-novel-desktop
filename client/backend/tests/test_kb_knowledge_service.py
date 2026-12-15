"""c-agent-kb-memory 1.1：KnowledgeService 查询门面（合并域/游标 revision/隔离）。"""

from __future__ import annotations

import asyncio
import json
import uuid

import pytest
from sqlalchemy import delete, select, text

from db import async_session
from kb.knowledge_service import (
    KnowledgeCursorInvalid,
    KnowledgeRevisionChanged,
    KnowledgeService,
)
from models.kb import (
    KbBaselineEntry,
    KbBaselineOverlay,
    KbBookEntry,
    KbEntry,
    KbKnowledgeAlias,
    KbKnowledgeInstance,
    KbLibrary,
)


def _run(coro):
    return asyncio.run(coro)


@pytest.fixture()
def uid():
    value = "kbm" + uuid.uuid4().hex[:12]
    yield value
    _run(_cleanup(value))


async def _cleanup(user_id: str) -> None:
    async with async_session() as db:
        ids = list((await db.execute(
            select(KbEntry.id).where(KbEntry.user_id == user_id)
        )).scalars().all())
        if ids:
            await db.execute(delete(KbKnowledgeInstance).where(
                KbKnowledgeInstance.knowledge_id.in_(ids)))
            await db.execute(delete(KbKnowledgeAlias).where(
                KbKnowledgeAlias.knowledge_id.in_(ids)))
        await db.execute(delete(KbBookEntry).where(KbBookEntry.user_id == user_id))
        await db.execute(delete(KbBaselineOverlay).where(
            KbBaselineOverlay.user_id == user_id))
        await db.execute(delete(KbBaselineEntry).where(
            KbBaselineEntry.src_key.like(f"{user_id}%")))
        await db.execute(delete(KbEntry).where(KbEntry.user_id == user_id))
        await db.execute(delete(KbLibrary).where(KbLibrary.user_id == user_id))
        await db.commit()


async def _add_account(user_id: str, *, title: str, instruction: str,
                       genre: str = "都市", concept: str = "手法",
                       when: dict | None = None, **extra) -> str:
    async with async_session() as db:
        row = KbEntry(
            user_id=user_id, genre=genre, concept=concept,
            concept_id=f"{genre}:{concept}", title=title,
            instruction=instruction,
            payload_json=json.dumps({"instruction": instruction, "scene": "日常"},
                                    ensure_ascii=False),
            when_json=json.dumps(when or {}, ensure_ascii=False), rev=1,
            **extra,
        )
        db.add(row)
        await db.commit()
        return row.id


async def _add_baseline(user_id: str, *, title: str, instruction: str,
                        genre: str = "都市", concept: str = "手法",
                        when: dict | None = None) -> tuple[str, str]:
    entry_id = str(uuid.uuid4())
    src_key = f"{user_id}:base:{entry_id[-8:]}"
    async with async_session() as db:
        db.add(KbBaselineEntry(
            entry_id=entry_id, src_key=src_key, pack_version=1, genre=genre,
            concept=concept, title=title, instruction=instruction,
            payload_json="{}", when_json=json.dumps(when or {}, ensure_ascii=False),
        ))
        await db.commit()
    return entry_id, src_key


async def _add_book(user_id: str, novel_id: str, *, title: str, instruction: str,
                    genre: str = "都市", concept: str = "手法",
                    when: dict | None = None) -> str:
    async with async_session() as db:
        row = KbBookEntry(
            novel_id=novel_id, user_id=user_id, genre=genre, concept=concept,
            concept_id=f"{genre}:{concept}", title=title, instruction=instruction,
            payload_json="{}", when_json=json.dumps(when or {}, ensure_ascii=False),
            src_kind="book_copy", src_ref=novel_id,
            src_key=f"{novel_id}:{uuid.uuid4().hex[:8]}",
        )
        db.add(row)
        await db.commit()
        return row.id


def test_中文查询合并域来源与题材概念条件过滤(uid):
    other = "kbm" + uuid.uuid4().hex[:12]
    novel = "novel-" + uuid.uuid4().hex[:8]

    async def seed():
        aid = await _add_account(
            uid, title="雨巷短打",
            instruction="两人在雨巷里近身交手，拳脚短促凌厉，出招不留余地",
            when={"scene": "打斗", "emotion": "燃"},
        )
        other_id = await _add_account(
            other, title="雨巷短打", instruction="别人的雨巷条目",
        )
        async with async_session() as db:
            db.add(KbKnowledgeInstance(
                knowledge_id=aid, text="巷口雨声里，他侧身让过一拳，反手扣腕",
                quote="雨声里侧身让过一拳", sort=0,
            ))
            db.add(KbKnowledgeAlias(knowledge_id=aid, alias="巷战短打"))
            await db.commit()
            inst_id = (await db.execute(
                select(KbKnowledgeInstance.id).where(
                    KbKnowledgeInstance.knowledge_id == aid)
            )).scalars().first()
        bid, bsrc = await _add_baseline(
            uid, title="剑意如霜", instruction="剑光冷如霜雪，招招逼人",
            when={"emotion": "燃"},
        )
        book_id = await _add_book(
            uid, novel, title="沉沙剑诀", instruction="剑尖贴地掠起沉沙，借势反撩",
        )
        return aid, other_id, inst_id, bid, bsrc, book_id

    aid, other_id, inst_id, bid, _bsrc, book_id = _run(seed())

    async def query():
        async with async_session() as db:
            svc = KnowledgeService(db, user_id=uid)
            by_q = await svc.search("雨巷", limit=20)
            by_alias = await svc.search("巷战短打", limit=20)
            by_author = await svc.search("别人的雨巷", limit=20)
            by_genre = await svc.search("", genre="都市", concept="手法", limit=50)
            by_other_genre = await svc.search("", genre="玄幻", limit=50)
            by_scene = await svc.search("", scene="打斗", limit=50)
            by_no_scene = await svc.search("", scene="日常", limit=50)
            base_off = await svc.search("剑光冷如霜雪", limit=20)
            base_on = await svc.search("剑光冷如霜雪", include_baseline=True, limit=20)
            book_off = await svc.search("沉沙剑诀", limit=20)
            book_on = await svc.search("沉沙剑诀", novel_id=novel, limit=20)
            book_bad = await svc.search("沉沙剑诀", novel_id="other-novel", limit=20)
            return {
                "by_q": by_q, "by_alias": by_alias, "by_author": by_author,
                "by_genre": by_genre, "by_other_genre": by_other_genre,
                "by_scene": by_scene, "by_no_scene": by_no_scene,
                "base_off": base_off, "base_on": base_on, "book_off": book_off,
                "book_on": book_on, "book_bad": book_bad,
            }

    r = _run(query())
    hits = r["by_q"].items
    assert any(h.entry_id == aid and h.source == "account" for h in hits)
    assert any(h.entry_id == inst_id and h.source == "instance"
               and h.parent_entry_id == aid for h in hits)
    assert all(h.entry_id != other_id for h in hits), "跨账号条目不得返回"
    assert all(h.source != "baseline" for h in hits), "未开官方门禁不得返回基线"
    h = next(h for h in hits if h.entry_id == aid and h.source == "account")
    assert h.title == "雨巷短打"
    assert h.summary and "雨巷" in h.summary
    assert h.when == {"scene": "打斗", "emotion": "燃"}
    assert h.genre == "都市" and h.concept == "手法"
    assert h.score >= 0.0
    assert h.entry_id  # 稳定 id

    assert any(h.entry_id == aid for h in r["by_alias"].items), "别名应可召回"
    assert all(h.entry_id != other_id for h in r["by_author"].items)

    genre_ids = {h.entry_id for h in r["by_genre"].items}
    assert aid in genre_ids and inst_id in genre_ids
    assert aid not in {h.entry_id for h in r["by_other_genre"].items}
    assert aid in {h.entry_id for h in r["by_scene"].items}
    assert aid not in {h.entry_id for h in r["by_no_scene"].items}

    assert bid not in {h.entry_id for h in r["base_off"].items}
    base_hit = next(h for h in r["base_on"].items if h.entry_id == bid)
    assert base_hit.source == "baseline"
    assert base_hit.when == {"emotion": "燃"}

    assert book_id not in {h.entry_id for h in r["book_off"].items}
    book_hit = next(h for h in r["book_on"].items if h.entry_id == book_id)
    assert book_hit.source == "book" and book_hit.novel_id == novel
    assert book_id not in {h.entry_id for h in r["book_bad"].items}

    async def reads():
        async with async_session() as db:
            svc = KnowledgeService(db, user_id=uid)
            acc = await svc.read(aid)
            inst = await svc.read(inst_id)
            base_hidden_gate = await svc.read(bid)
            base = await svc.read(bid, include_baseline=True)
            book = await svc.read(book_id, novel_id=novel)
            book_other_novel = await svc.read(book_id, novel_id="other")
            return acc, inst, base_hidden_gate, base, book, book_other_novel

    acc, inst, base_hidden_gate, base, book, book_other_novel = _run(reads())
    assert acc is not None and acc.source == "account" and acc.instruction.startswith("两人在雨巷")
    assert inst is not None and inst.source == "instance"
    assert inst.entry_id == inst_id and inst.parent_entry_id == aid
    assert "侧身让过一拳" in inst.instruction
    assert base_hidden_gate is None, "官方门禁未开时 read 也不得泄露基线"
    assert base is not None and base.entry_id == bid and base.source == "baseline"
    assert book is not None and book.source == "book" and book.novel_id == novel
    assert book_other_novel is None


def test_分页游标与revision失效(uid):
    async def seed_many():
        ids = []
        for i in range(5):
            ids.append(await _add_account(
                uid, title=f"星火条目{i}", instruction=f"星火燎原第{i}式，越打越急",
            ))
        return ids

    ids = _run(seed_many())

    async def pages():
        async with async_session() as db:
            svc = KnowledgeService(db, user_id=uid)
            first = await svc.search("星火", limit=2)
            seen = [h.entry_id for h in first.items]
            cursor = first.next_cursor
            rev = first.revision
            page_count = 1
            while cursor:
                page = await svc.search("星火", limit=2, cursor=cursor)
                assert page.revision == rev
                seen += [h.entry_id for h in page.items]
                cursor = page.next_cursor
                page_count += 1
            return first, seen, page_count, rev

    _first, seen, page_count, _rev = _run(pages())
    assert len(seen) == 5 and len(set(seen)) == 5, "翻页不重不漏"
    assert page_count == 3
    assert set(seen) == set(ids)

    async def stale_after_write():
        async with async_session() as db:
            svc = KnowledgeService(db, user_id=uid)
            page = await svc.search("星火", limit=2)
            cursor = page.next_cursor
            assert cursor
            await _add_account(uid, title="星火新条目", instruction="星火燎原新式")
            with pytest.raises(KnowledgeRevisionChanged) as exc:
                await svc.search("星火", limit=2, cursor=cursor)
            assert exc.value.code == "revision_changed"
            fresh = await svc.search("星火", limit=20)
            assert fresh.revision > page.revision
            assert len(fresh.items) == 6
            # 旧游标对已变更的 revision 一律拒绝（不得静默跳行）
            with pytest.raises(KnowledgeRevisionChanged):
                await svc.search("星火", limit=2, cursor=cursor)
            return page.revision, fresh.revision

    old_rev, new_rev = _run(stale_after_write())
    assert new_rev > old_rev

    async def bad_cursor():
        async with async_session() as db:
            svc = KnowledgeService(db, user_id=uid)
            with pytest.raises(KnowledgeCursorInvalid):
                await svc.search("星火", cursor="not-a-cursor")
            page = await svc.search("星火", limit=2)
            with pytest.raises(KnowledgeCursorInvalid):
                await svc.search("别的查询词", limit=2, cursor=page.next_cursor)

    _run(bad_cursor())


def test_overlay_edit与hide一致生效(uid):
    other = "kbm" + uuid.uuid4().hex[:12]

    async def seed():
        bid, src = await _add_baseline(
            uid, title="剑意如霜", instruction="旧剑意：剑光冷如霜雪",
        )
        return bid, src

    bid, src_key = _run(seed())

    async def scenario():
        async with async_session() as db:
            svc = KnowledgeService(db, user_id=uid)
            base_hits = await svc.search("剑光冷如霜雪", include_baseline=True)
            assert any(h.entry_id == bid and h.source == "baseline"
                       for h in base_hits.items)
            db.add(KbBaselineOverlay(
                user_id=uid, src_key=src_key, action="edit",
                content="新剑意：剑意如寒霜，封喉不留痕",
            ))
            await db.commit()
            overlay_hits = await svc.search("剑意如寒霜", include_baseline=True)
            hit = next(h for h in overlay_hits.items if h.entry_id == bid)
            assert hit.source == "overlay" and hit.overlaid is True
            assert "剑意如寒霜" in hit.summary
            # 已 edit 的 baseline 原件行被替换，不再同时冒出 baseline 命中
            assert all(not (h.entry_id == bid and h.source == "baseline")
                       for h in overlay_hits.items)
            rec = await svc.read(bid, include_baseline=True)
            assert rec is not None and rec.source == "overlay"
            assert "剑意如寒霜" in rec.instruction

            # 另一个用户（无 overlay）仍看到 baseline 原件
            other_svc = KnowledgeService(db, user_id=other)
            other_hits = await other_svc.search(
                "剑光冷如霜雪", include_baseline=True)
            assert any(h.entry_id == bid and h.source == "baseline"
                       for h in other_hits.items)

            # hide：当前用户 merged/搜索/读取都不再返回（另一用户仍可见）
            ov = (await db.execute(text(
                "SELECT id FROM kb_baseline_overlays "
                "WHERE user_id = :u AND src_key = :s"
            ), {"u": uid, "s": src_key})).scalar()
            await db.execute(text(
                "UPDATE kb_baseline_overlays SET action = 'hide', content = '' "
                "WHERE id = :id"), {"id": ov})
            await db.commit()
            hidden = await svc.search("", include_baseline=True, limit=100)
            assert all(h.entry_id != bid for h in hidden.items)
            assert await svc.read(bid, include_baseline=True) is None
            still = await other_svc.search("", include_baseline=True, limit=100)
            assert any(h.entry_id == bid and h.source == "baseline"
                       for h in still.items)

    _run(scenario())


def test_跨账号与跨书隔离(uid):
    other = "kbm" + uuid.uuid4().hex[:12]
    novel = "novel-" + uuid.uuid4().hex[:8]
    other_novel = "novel-" + uuid.uuid4().hex[:8]

    async def seed():
        aid = await _add_account(
            uid, title="专属账号条目", instruction="只有本账号能搜到的独特词藻琉璃",
        )
        book_id = await _add_book(
            uid, novel, title="本书专属副本", instruction="本书副本有独特词藻琥珀",
        )
        other_book = await _add_book(
            other, other_novel, title="别书副本", instruction="别的书有独特词藻翡翠",
        )
        async with async_session() as db:
            db.add(KbKnowledgeInstance(knowledge_id=aid, text="实例里的独特词藻珊瑚"))
            await db.commit()
            inst_id = (await db.execute(select(KbKnowledgeInstance.id).where(
                KbKnowledgeInstance.knowledge_id == aid))).scalars().first()
        return aid, book_id, other_book, inst_id

    aid, book_id, other_book, inst_id = _run(seed())

    async def scenario():
        async with async_session() as db:
            svc = KnowledgeService(db, user_id=uid)
            own = (await svc.search("琉璃")).items
            assert own and all(
                (h.entry_id == aid and h.source == "account")
                or (h.source == "instance" and h.parent_entry_id == aid)
                for h in own
            ), "跨账号条目不得返回"
            assert not (await svc.search("翡翠")).items
            # 未指定 novel：书级副本不进入账号检索
            assert all(h.entry_id != book_id for h in
                       (await svc.search("琥珀", limit=50)).items)
            # 指定本书：才返回本书副本，且别的书/别的账号看不到
            hit = await svc.search("琥珀", novel_id=novel, limit=50)
            assert any(h.entry_id == book_id and h.source == "book"
                       for h in hit.items)
            assert all(h.entry_id != other_book for h in hit.items)
            other_svc = KnowledgeService(db, user_id=other)
            assert all(h.entry_id != book_id for h in
                       (await other_svc.search("琥珀", novel_id=novel,
                                                limit=50)).items)
            # read 按 id 查也做归属校验
            assert await svc.read(other_book, novel_id=other_novel) is None
            assert await svc.read(book_id, novel_id=other_novel) is None
            assert await other_svc.read(aid) is None
            assert await other_svc.read(inst_id) is None
            assert await svc.read(inst_id) is not None

    _run(scenario())
