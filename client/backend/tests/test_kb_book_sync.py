"""c-agent-kb-memory 1.3 后端核心：书级副本三方差异 preview / 显式 apply。"""

from __future__ import annotations

import asyncio
import json
import uuid

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import models  # noqa: F401 —— 注册全表
from db import Base
from kb.book_scope import import_genre_knowledge
from kb.book_sync import (
    CONFLICT_ACTIONS,
    GROUP_LABELS,
    GROUP_ORDER,
    BookSyncError,
    apply_book_knowledge_sync,
    content_of,
    preview_book_knowledge_sync,
)
from models.kb import (
    KbBaselineEntry,
    KbBaselineOverlay,
    KbBookEntry,
    KbEntry,
)


def _run(coro):
    return asyncio.run(coro)


@pytest.fixture()
def env(tmp_path):
    path = tmp_path / f"kbbook-{uuid.uuid4().hex[:8]}.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{path}")
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async def _init():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    _run(_init())
    yield {
        "factory": factory, "engine": engine,
        "uid": "kbs" + uuid.uuid4().hex[:10],
        "novel": "novel-" + uuid.uuid4().hex[:8],
    }
    _run(engine.dispose())


def _payload(instruction: str) -> str:
    return json.dumps({"instruction": instruction, "scene": "日常"}, ensure_ascii=False)


async def _add_account(factory, uid: str, *, title: str, instruction: str,
                       genre: str = "", concept: str = "手法", rev: int = 1,
                       status: str = "active") -> str:
    async with factory() as db:
        row = KbEntry(
            user_id=uid, genre=genre, concept=concept,
            concept_id=f"{genre}:{concept}", title=title, instruction=instruction,
            payload_json=_payload(instruction), when_json="{}", rev=rev,
            status=status,
        )
        db.add(row)
        await db.commit()
        return row.id


async def _add_baseline(factory, *, src_key: str, title: str, instruction: str,
                        genre: str = "", pack_version: int = 1) -> str:
    entry_id = str(uuid.uuid4())
    async with factory() as db:
        db.add(KbBaselineEntry(
            entry_id=entry_id, src_key=src_key, pack_version=pack_version,
            genre=genre, concept="手法", title=title, instruction=instruction,
            payload_json=_payload(instruction), when_json="{}",
        ))
        await db.commit()
    return entry_id


async def _get_account(factory, entry_id: str) -> KbEntry:
    async with factory() as db:
        return await db.get(KbEntry, entry_id)


async def _update_account(factory, entry_id: str, *, instruction: str,
                          title: str | None = None, rev: int) -> None:
    async with factory() as db:
        row = await db.get(KbEntry, entry_id)
        row.instruction = instruction
        row.payload_json = _payload(instruction)
        row.rev = rev
        if title is not None:
            row.title = title
        await db.commit()


async def _add_copy(factory, *, uid: str, novel_id: str, source_key: str,
                    layer: str, content: dict, version: int,
                    source_version: int | None = None,
                    snapshot_content: dict | None = None,
                    local_modified: bool = False,
                    source_state: str = "available",
                    title: str | None = None,
                    src_kind: str = "book_copy") -> str:
    snapshot = {
        "layer": layer,
        "version": int(version if source_version is None else source_version),
        "content": snapshot_content if snapshot_content is not None else content,
    }
    async with factory() as db:
        row = KbBookEntry(
            novel_id=novel_id, user_id=uid,
            genre=content.get("genre", ""), concept=content.get("concept", "手法"),
            concept_id=content.get("concept_id", ":手法"),
            title=title if title is not None else content.get("title", ""),
            instruction=content.get("instruction", ""),
            definition=content.get("definition", ""),
            example=content.get("example", ""),
            negative_example=content.get("negative_example", ""),
            payload_json=json.dumps(content.get("payload") or {}, ensure_ascii=False),
            when_json=json.dumps(content.get("when") or {}, ensure_ascii=False),
            evidence=content.get("evidence", ""),
            evidence_json=json.dumps(content.get("evidence_json") or {}, ensure_ascii=False),
            rev=1, src_kind=src_kind, src_ref=novel_id if source_key else "",
            src_key=source_key,
            source_version=int(version if source_version is None else source_version),
            source_baseline_json=json.dumps(snapshot, ensure_ascii=False),
            local_modified=local_modified, source_state=source_state,
        )
        db.add(row)
        await db.commit()
        return row.id


async def _copy_id_for(factory, novel_id: str, src_key: str) -> str:
    async with factory() as db:
        return (await db.execute(
            select(KbBookEntry.id).where(
                KbBookEntry.novel_id == novel_id, KbBookEntry.src_key == src_key
            )
        )).scalar_one()


async def _copy_row(factory, copy_id: str) -> KbBookEntry:
    async with factory() as db:
        return await db.get(KbBookEntry, copy_id)


async def _preview(factory, env, *, include_baseline: bool = True):
    async with factory() as db:
        return await preview_book_knowledge_sync(
            db, novel_id=env["novel"], user_id=env["uid"],
            genre="", include_baseline=include_baseline,
        )


async def _apply(factory, env, decisions, *, include_baseline: bool = True):
    async with factory() as db:
        return await apply_book_knowledge_sync(
            db, novel_id=env["novel"], user_id=env["uid"], decisions=decisions,
            genre="", include_baseline=include_baseline,
        )


def _item_for(preview: dict, *, copy_id: str = "", source_key: str = "") -> dict:
    for group in preview["groups"]:
        for item in group["items"]:
            if copy_id and item.get("copy_id") == copy_id:
                return item
            if source_key and not copy_id and item.get("source_key") == source_key:
                return item
    raise AssertionError(f"preview 中找不到项 copy_id={copy_id!r} source_key={source_key!r}")


def test_预览固定六组真实计数前后值_只读不应用(env):
    uid, novel, factory = env["uid"], env["novel"], env["factory"]

    async def scenario():
        # 有更新：copy 基线 v1 来源→来源 v2
        u = await _add_account(factory, uid, title="有更新条目", instruction="旧来源")
        urow = await _get_account(factory, u)
        await _add_copy(factory, uid=uid, novel_id=novel, source_key=u, layer="account",
                        content=content_of(urow), version=1)
        await _update_account(factory, u, instruction="新来源", rev=2)

        # 新增：来源未复制
        a = await _add_account(factory, uid, title="新增条目", instruction="新增内容")

        # 来源不再提供
        r = await _add_account(factory, uid, title="已删除来源", instruction="将被删除")
        rrow = await _get_account(factory, r)
        rcopy = await _add_copy(factory, uid=uid, novel_id=novel, source_key=r,
                                layer="account", content=content_of(rrow), version=1)
        async with factory() as db:
            row = await db.get(KbEntry, r)
            row.status = "archived"
            await db.commit()

        # 隐藏：官方基线条目被用户 hide
        h = await _add_baseline(factory, src_key=f"{uid}:h", title="隐藏条目",
                                instruction="基线原文")
        async with factory() as db:
            hb = await db.get(KbBaselineEntry, h)
            hcontent = content_of(hb)
            hsrc_key = hb.src_key
        await _add_copy(factory, uid=uid, novel_id=novel, source_key=h, layer="baseline",
                        content=hcontent, version=1)
        async with factory() as db:
            db.add(KbBaselineOverlay(user_id=uid, src_key=hsrc_key, action="hide"))
            await db.commit()

        # 恢复：之前 source_state=source_hidden，现在基线可见
        t = await _add_baseline(factory, src_key=f"{uid}:t", title="恢复条目",
                                instruction="恢复原文")
        async with factory() as db:
            tb = await db.get(KbBaselineEntry, t)
            tcontent = content_of(tb)
        await _add_copy(factory, uid=uid, novel_id=novel, source_key=t, layer="baseline",
                        content=tcontent, version=1, source_state="source_hidden")

        # 冲突：本地改过 + 来源 v2 又改
        c = await _add_account(factory, uid, title="冲突条目", instruction="冲突旧来源")
        crow = await _get_account(factory, c)
        ccopy = await _add_copy(factory, uid=uid, novel_id=novel, source_key=c,
                                layer="account", content=content_of(crow), version=1)
        async with factory() as db:
            cp = await db.get(KbBookEntry, ccopy)
            cp.instruction = "本地改句"
            cp.payload_json = _payload("本地改句")
            await db.commit()
        await _update_account(factory, c, instruction="冲突新来源", rev=2)

        # 无变化：不入任何组
        n = await _add_account(factory, uid, title="不变条目", instruction="不变内容")
        nrow = await _get_account(factory, n)
        ncopy = await _add_copy(factory, uid=uid, novel_id=novel, source_key=n,
                                layer="account", content=content_of(nrow), version=1)

        async with factory() as db:
            before = [
                (c.id, c.title, c.instruction, c.source_version,
                 c.source_baseline_json, c.local_modified, c.source_state)
                for c in (await db.execute(select(KbBookEntry))).scalars().all()
            ]
            preview = await preview_book_knowledge_sync(
                db, novel_id=novel, user_id=uid, genre="", include_baseline=True,
            )
            # 预览只读：副本行原样
            after = [
                (c.id, c.title, c.instruction, c.source_version,
                 c.source_baseline_json, c.local_modified, c.source_state)
                for c in (await db.execute(select(KbBookEntry))).scalars().all()
            ]
            assert before == after

        return preview, {
            "u": u, "a": a, "r": r, "h": h, "t": t, "c": c,
            "ccopy": ccopy, "n": n, "ncopy": ncopy, "rcopy": rcopy,
        }

    preview, ids = _run(scenario())
    assert [g["key"] for g in preview["groups"]] == list(GROUP_ORDER)
    assert [g["label"] for g in preview["groups"]] == [GROUP_LABELS[k] for k in GROUP_ORDER]
    assert [g["count"] for g in preview["groups"]] == [1, 1, 1, 1, 1, 1]
    assert preview["pending_count"] == 6
    assert preview["summary"] == "有 6 条来源变化待确认"
    assert preview["has_changes"] is True

    added_item = preview["groups"][0]["items"][0]
    assert added_item["source_key"] == ids["a"]
    assert added_item["copy_id"] == ""
    assert added_item["source_layer"] == "account"
    assert added_item["before"] is None and added_item["after"]["instruction"] == "新增内容"

    updated = preview["groups"][1]["items"][0]
    assert updated["source_key"] == ids["u"]
    assert updated["before"]["instruction"] == "旧来源"
    assert updated["after"]["instruction"] == "新来源"
    assert updated["source_version"] == 2 and updated["baseline_version"] == 1

    conflict = preview["groups"][5]["items"][0]
    assert conflict["local"]["instruction"] == "本地改句"
    assert conflict["after"]["instruction"] == "冲突新来源"
    assert conflict["actions"] == list(CONFLICT_ACTIONS)
    assert conflict["default_selected"] is False
    assert conflict["local_modified"] is True
    # 无变化条目不出现
    all_copy_ids = {i["copy_id"] for g in preview["groups"] for i in g["items"]}
    assert ids["ncopy"] not in all_copy_ids


def test_只应用选中项_重复应用幂等_冲突逐条动作(env):
    uid, novel, factory = env["uid"], env["novel"], env["factory"]

    async def setup():
        u = await _add_account(factory, uid, title="更新条目", instruction="更新旧")
        urow = await _get_account(factory, u)
        ucopy = await _add_copy(factory, uid=uid, novel_id=novel, source_key=u,
                                layer="account", content=content_of(urow), version=1)
        await _update_account(factory, u, instruction="更新新", rev=2)

        a = await _add_account(factory, uid, title="新增条目", instruction="新增内容")

        c = await _add_account(factory, uid, title="冲突条目", instruction="冲突旧源")
        crow = await _get_account(factory, c)
        ccopy = await _add_copy(factory, uid=uid, novel_id=novel, source_key=c,
                                layer="account", content=content_of(crow), version=1)
        async with factory() as db:
            cp = await db.get(KbBookEntry, ccopy)
            cp.instruction = "本地版本"
            cp.payload_json = _payload("本地版本")
            await db.commit()
        await _update_account(factory, c, instruction="冲突新源", rev=2)
        return ucopy, a, ccopy

    ucopy, a, ccopy = _run(setup())
    # 仅选新增 A：其它组（更新/冲突）完全不应用
    r = _run(_apply(factory, env, [{"source_key": a}]))
    assert r["synced"] == 1 and r["kept_local"] == 0 and r["saved_as_new"] == 0
    assert r["message"] == "已同步 1 条；保留本地 0 条；另存 0 条"
    assert _run(_copy_id_for(factory, novel, a)) is not None
    assert _run(_copy_row(factory, ucopy)).instruction == "更新旧"
    assert _run(_copy_row(factory, ccopy)).instruction == "本地版本"

    # 重复应用同项：幂等，无重复副本
    r2 = _run(_apply(factory, env, [{"source_key": a}]))
    assert r2["synced"] == 0 and r2["skipped"] == 1

    async def count_copies():
        async with factory() as db:
            return (await db.execute(
                select(func.count()).select_from(KbBookEntry).where(
                    KbBookEntry.novel_id == novel, KbBookEntry.src_key == a)
            )).scalar()

    assert _run(count_copies()) == 1

    # 应用更新项：来源新内容写入、基线/版本更新、本地修改清空
    r3 = _run(_apply(factory, env, [{"copy_id": ucopy}]))
    assert r3["synced"] == 1
    urow = _run(_copy_row(factory, ucopy))
    assert urow.instruction == "更新新" and urow.source_version == 2
    assert urow.local_modified is False
    snap = json.loads(urow.source_baseline_json)
    assert snap["content"]["instruction"] == "更新新" and snap["version"] == 2

    preview = _run(_preview(factory, env))
    assert [g["key"] for g in preview["groups"] if g["count"]] == ["conflict"]
    assert preview["pending_count"] == 1

    # 冲突未给动作 → 报错且不落半份
    with pytest.raises(BookSyncError):
        _run(_apply(factory, env, [{"copy_id": ccopy}]))
    assert _run(_copy_row(factory, ccopy)).instruction == "本地版本"

    # 保留本地：内容不动，记录 resolved_source_version，同来源版本不再弹
    r4 = _run(_apply(factory, env, [{"copy_id": ccopy, "action": "keep_local"}]))
    assert r4["kept_local"] == 1 and r4["synced"] == 0
    crow = _run(_copy_row(factory, ccopy))
    assert crow.instruction == "本地版本"
    assert crow.resolved_source_version == 2 and crow.source_version == 2
    assert crow.local_modified is True
    assert _run(_preview(factory, env))["pending_count"] == 0

    # 来源再变化（版本 3）→ 新变化再次提示冲突（不反复弹同一版本）
    src_key = crow.src_key
    _run(_update_account(factory, src_key, instruction="冲突第三版", rev=3))
    preview2 = _run(_preview(factory, env))
    conflict = _item_for(preview2, copy_id=ccopy)
    assert conflict["group"] == "conflict" and conflict["source_version"] == 3

    # 采用新源：覆盖本地、写新基线、解除冲突
    r5 = _run(_apply(factory, env, [{"copy_id": ccopy, "action": "adopt_source"}]))
    assert r5["synced"] == 1
    crow = _run(_copy_row(factory, ccopy))
    assert crow.instruction == "冲突第三版" and crow.local_modified is False
    assert crow.source_version == 3 and crow.resolved_source_version is None
    assert "冲突第三版" in crow.source_baseline_json
    assert _run(_preview(factory, env))["pending_count"] == 0


def test_冲突另存新源_命名去重_不写账号库(env):
    uid, novel, factory = env["uid"], env["novel"], env["factory"]

    async def setup():
        c = await _add_account(factory, uid, title="原条目", instruction="冲突旧源")
        crow = await _get_account(factory, c)
        ccopy = await _add_copy(factory, uid=uid, novel_id=novel, source_key=c,
                                layer="account", content=content_of(crow), version=1)
        async with factory() as db:
            cp = await db.get(KbBookEntry, ccopy)
            cp.instruction = "本地版本"
            cp.payload_json = _payload("本地版本")
            await db.commit()
        # 同书已有默认新名 → 另存应去重为 ·2
        async with factory() as db:
            db.add(KbBookEntry(
                novel_id=novel, user_id=uid, genre="", concept="手法", concept_id=":手法",
                title="原条目（来源更新）", instruction="已有同名", payload_json="{}",
                when_json="{}", src_kind="manual", src_ref="", src_key="",
            ))
            await db.commit()
        await _update_account(factory, c, instruction="来源新内容", rev=2)
        return c, ccopy

    _c, ccopy = _run(setup())

    async def snapshot():
        async with factory() as db:
            accounts = [
                (r.id, r.title, r.instruction, r.rev)
                for r in (await db.execute(select(KbEntry))).scalars().all()
            ]
            copies = [
                (r.id, r.title, r.instruction, r.local_modified, r.source_version,
                 r.resolved_source_version, r.src_kind, r.src_ref, r.src_key)
                for r in (await db.execute(select(KbBookEntry))).scalars().all()
            ]
            return accounts, copies

    accounts_before, copies_before = _run(snapshot())
    r = _run(_apply(factory, env, [{"copy_id": ccopy, "action": "save_as_new"}]))
    assert r["saved_as_new"] == 1 and r["synced"] == 0 and r["kept_local"] == 0
    assert r["saved_as_new_names"] == ["原条目（来源更新）·2"]
    assert "已另存为「原条目（来源更新）·2」，本地版本保留。" in json.dumps(
        r["results"], ensure_ascii=False
    )
    accounts_after, copies_after = _run(snapshot())
    assert accounts_before == accounts_after, "另存新源不得写账号库"

    orig = _run(_copy_row(factory, ccopy))
    assert orig.instruction == "本地版本"       # 本地原条保留
    assert orig.local_modified is True          # 不修改原条目 local_modified
    assert orig.resolved_source_version == 2 and orig.source_version == 2

    new_rows = [(x[0], x) for x in copies_after if x[1] == "原条目（来源更新）·2"]
    assert len(new_rows) == 1
    _, new_tuple = new_rows[0]
    assert new_tuple[2] == "来源新内容"
    assert new_tuple[6] == "manual" and new_tuple[7] == "" and new_tuple[8] == ""
    # 原 local 副本 + 已有同名 + 新副本 = 3 条；未产生重复
    assert len(copies_after) == len(copies_before) + 1
    preview = _run(_preview(factory, env))
    assert all(i["copy_id"] != ccopy for g in preview["groups"] for i in g["items"])
    # 重复应用同一冲突决策：已无冲突项，skip 且不再新增
    r2 = _run(_apply(factory, env, [{"copy_id": ccopy, "action": "save_as_new"}]))
    assert r2["saved_as_new"] == 0 and r2["skipped"] == 1
    assert len(_run(snapshot())[1]) == len(copies_after)


def test_旧库基线未知_内容不同保守冲突_相同不弹(env):
    uid, novel, factory = env["uid"], env["novel"], env["factory"]

    async def setup():
        a = await _add_account(factory, uid, title="旧库差异", instruction="当前源内容")
        arow = await _get_account(factory, a)
        # 旧库：source_version=0 / 基线空 / local_modified=false；本地内容与当前源不同
        acopy = await _add_copy(
            factory, uid=uid, novel_id=novel, source_key=a, layer="account",
            content={**content_of(arow), "instruction": "旧库本地内容",
                     "payload": {"instruction": "旧库本地内容", "scene": "日常"}},
            version=0, source_version=0, snapshot_content=None,
            local_modified=False,
        )
        b = await _add_account(factory, uid, title="旧库相同", instruction="相同内容")
        brow = await _get_account(factory, b)
        bcopy = await _add_copy(
            factory, uid=uid, novel_id=novel, source_key=b, layer="account",
            content=content_of(brow), version=0, source_version=0,
            snapshot_content=None, local_modified=False,
        )
        # 模拟旧库：source_version=0 / source_baseline_json='' / local_modified=false
        async with factory() as db:
            for cid in (acopy, bcopy):
                row = await db.get(KbBookEntry, cid)
                row.source_version = 0
                row.source_baseline_json = ""
                row.local_modified = False
            await db.commit()
        return a, acopy, b, bcopy

    _a, acopy, _b, bcopy = _run(setup())
    preview = _run(_preview(factory, env))
    conflict = _item_for(preview, copy_id=acopy)
    assert conflict["group"] == "conflict"
    assert conflict["local"]["instruction"] == "旧库本地内容"
    assert conflict["after"]["instruction"] == "当前源内容"
    assert preview["pending_count"] == 1
    assert bcopy not in {i["copy_id"] for i in preview["groups"][5]["items"]}

    # 未知基线冲突未显式选择不得覆盖
    with pytest.raises(BookSyncError):
        _run(_apply(factory, env, [{"copy_id": acopy}]))
    assert _run(_copy_row(factory, acopy)).instruction == "旧库本地内容"

    r = _run(_apply(factory, env, [{"copy_id": acopy, "action": "adopt_source"}]))
    assert r["synced"] == 1
    row = _run(_copy_row(factory, acopy))
    assert row.instruction == "当前源内容" and row.source_version == 1
    assert row.source_baseline_json and row.local_modified is False
    # 内容与当前源相同的旧行不冒冲突
    assert bcopy not in {i["copy_id"] for i in preview["groups"][5]["items"]}


def test_官方降级不泄露不新增_恢复档位后可同步(env):
    uid, novel, factory = env["uid"], env["novel"], env["factory"]

    async def setup():
        b = await _add_baseline(factory, src_key=f"{uid}:vis", title="可见官方",
                                instruction="官方原内容", pack_version=1)
        async with factory() as db:
            brow = await db.get(KbBaselineEntry, b)
            bcontent = content_of(brow)
        bcopy = await _add_copy(factory, uid=uid, novel_id=novel, source_key=b,
                                layer="baseline", content=bcontent, version=1)
        n = await _add_baseline(factory, src_key=f"{uid}:new", title="未复制官方",
                                instruction="不可见官方新内容", pack_version=2)
        return b, bcopy, n

    async def set_state(copy_id: str, state: str):
        async with factory() as db:
            row = await db.get(KbBookEntry, copy_id)
            row.source_state = state
            await db.commit()

    async def delete_baseline(entry_id: str):
        async with factory() as db:
            row = await db.get(KbBaselineEntry, entry_id)
            await db.delete(row)
            await db.commit()

    b, bcopy, n = _run(setup())
    preview = _run(_preview(factory, env, include_baseline=False))
    hidden = _item_for(preview, copy_id=bcopy)
    assert hidden["group"] == "hidden"
    assert hidden["after"] is None
    assert n not in {i["source_key"] for i in preview["groups"][0]["items"]}
    assert preview["groups"][0]["count"] == 0

    # 恢复档位：未复制的可见官方条目进入新增；已复制副本不误入新增
    preview_on = _run(_preview(factory, env, include_baseline=True))
    assert bcopy not in {i["copy_id"] for i in preview_on["groups"][0]["items"]}
    assert n in {i["source_key"] for i in preview_on["groups"][0]["items"]}

    # 之前不可见、当前可见 → 恢复组
    _run(set_state(bcopy, "source_hidden"))
    preview_restore = _run(_preview(factory, env, include_baseline=True))
    restored = _item_for(preview_restore, copy_id=bcopy)
    assert restored["group"] == "restored"

    # 隐藏组应用只改状态标记，不删副本内容；应用后内容仍可读
    _run(set_state(bcopy, "available"))
    r = _run(_apply(factory, env, [{"copy_id": bcopy}], include_baseline=False))
    assert r["synced"] == 1
    row = _run(_copy_row(factory, bcopy))
    assert row.source_state == "source_hidden"
    assert row.instruction == "官方原内容"  # 内容未删除/未禁用

    # 基线来源实际删除 → source_removed（与降级分开）；保内容
    _run(delete_baseline(b))
    preview_removed = _run(_preview(factory, env, include_baseline=True))
    removed = _item_for(preview_removed, copy_id=bcopy)
    assert removed["group"] == "source_removed"
    assert removed["after"] is None


def test_书级导入复制持久来源快照与版本(env):
    uid, novel, factory = env["uid"], env["novel"], env["factory"]

    async def scenario():
        account = await _add_account(factory, uid, title="导入账号条目", instruction="导入内容")
        baseline = await _add_baseline(factory, src_key=f"{uid}:imp", title="导入官方条目",
                                       instruction="导入官方内容", pack_version=3)
        async with factory() as db:
            result = await import_genre_knowledge(
                db, novel_id=novel, user_id=uid, genre="", include_baseline=True,
            )
            copies = (await db.execute(select(KbBookEntry))).scalars().all()
            return result, account, baseline, {
                (c.src_key, c.source_version, c.source_baseline_json,
                 c.local_modified, c.source_state, c.title,
                 c.definition, c.instruction)
                for c in copies
            }

    result, account, baseline, copies = _run(scenario())
    assert result["imported"] == 2
    by_key = {c[0]: c for c in copies}
    assert by_key[account][1] == 1
    snap = json.loads(by_key[account][2])
    assert snap["layer"] == "account" and snap["version"] == 1
    assert snap["content"]["instruction"] == "导入内容"
    assert by_key[account][3] is False and by_key[account][4] == "available"
    assert by_key[baseline][1] == 3
    bsnap = json.loads(by_key[baseline][2])
    assert bsnap["layer"] == "baseline" and bsnap["version"] == 3
    assert bsnap["content"]["instruction"] == "导入官方内容"


def test_并发_apply同一新增_只生效一次且幂等(env):
    """1.3 并发 apply：BEGIN IMMEDIATE 串行；同一决策只落一份，后到幂等 skipped。"""
    uid, novel, factory = env["uid"], env["novel"], env["factory"]

    async def scenario():
        aid = await _add_account(factory, uid, title="并发新增", instruction="并发新增内容")
        preview = await _preview(factory, env)
        assert _item_for(preview, source_key=aid)["group"] == "added"
        decisions = [{"source_key": aid}]
        r1, r2 = await asyncio.gather(
            _apply(factory, env, decisions), _apply(factory, env, decisions)
        )
        return aid, r1, r2

    aid, r1, r2 = _run(scenario())
    assert sorted([r1["synced"], r2["synced"]]) == [0, 1]
    assert sorted([r1["skipped"], r2["skipped"]]) == [0, 1]
    assert r1["novel_id"] == novel and r2["novel_id"] == novel

    async def count_copies():
        async with factory() as db:
            return (await db.execute(
                select(func.count()).select_from(KbBookEntry).where(
                    KbBookEntry.novel_id == novel, KbBookEntry.src_key == aid)
            )).scalar()

    assert _run(count_copies()) == 1
    # 已应用后的再次显式 apply 也幂等（skipped）
    again = _run(_apply(factory, env, [{"source_key": aid}]))
    assert again["synced"] == 0 and again["skipped"] == 1
    assert _run(count_copies()) == 1
    assert _run(_preview(factory, env))["pending_count"] == 0


def test_apply混合决策遇错整段回滚_不留半份(env):
    """1.3 失败保留旧副本可重试：先有合法新增、后有缺 action 的冲突 → 全回滚。"""
    uid, novel, factory = env["uid"], env["novel"], env["factory"]

    async def setup():
        a = await _add_account(factory, uid, title="回滚新增", instruction="回滚新增内容")
        c = await _add_account(factory, uid, title="回滚冲突", instruction="冲突旧源")
        crow = await _get_account(factory, c)
        ccopy = await _add_copy(factory, uid=uid, novel_id=novel, source_key=c,
                                layer="account", content=content_of(crow), version=1)
        async with factory() as db:
            cp = await db.get(KbBookEntry, ccopy)
            cp.instruction = "回滚本地版本"
            cp.payload_json = _payload("回滚本地版本")
            await db.commit()
        await _update_account(factory, c, instruction="冲突新源", rev=2)
        return a, ccopy

    a, ccopy = _run(setup())
    with pytest.raises(BookSyncError):
        _run(_apply(factory, env, [{"source_key": a}, {"copy_id": ccopy}]))

    async def state():
        async with factory() as db:
            return (
                await db.get(KbBookEntry, ccopy),
                (await db.execute(select(KbBookEntry).where(
                    KbBookEntry.novel_id == novel, KbBookEntry.src_key == a))).scalars().all(),
            )

    crow, added = _run(state())
    assert added == []  # 合法前半段也回滚
    assert crow.instruction == "回滚本地版本"
    assert crow.source_version == 1 and crow.resolved_source_version is None
    # 保留旧副本后可重试成功：逐个显式应用
    r = _run(_apply(factory, env, [
        {"source_key": a}, {"copy_id": ccopy, "action": "keep_local"}
    ]))
    assert r["synced"] == 1 and r["kept_local"] == 1
    assert _run(_copy_id_for(factory, novel, a)) is not None
    assert _run(_copy_row(factory, ccopy)).instruction == "回滚本地版本"


def test_同步数据边界_不碰其它书与别的账号(env):
    """1.3 数据边界：preview/apply 只限当前 user+novel，别的书副本与账号库不动。"""
    uid, novel, factory = env["uid"], env["novel"], env["factory"]

    async def scenario():
        # 同账号同源条目，两本书各有副本：只允许更新当前书副本
        aid = await _add_account(factory, uid, title="边界条目", instruction="边界旧")
        arow = await _get_account(factory, aid)
        cur_copy = await _add_copy(factory, uid=uid, novel_id=novel, source_key=aid,
                                   layer="account", content=content_of(arow), version=1)
        other_book = env["novel"] + "-other"
        other_copy = await _add_copy(factory, uid=uid, novel_id=other_book, source_key=aid,
                                     layer="account", content=content_of(arow), version=1)
        await _update_account(factory, aid, instruction="边界新", rev=2)
        # 另一个账号有同名独立源条目：不得成为当前书新增
        other_uid = "oth" + uuid.uuid4().hex[:8]
        other_aid = await _add_account(factory, other_uid, title="别的账号条目",
                                       instruction="不该泄露")
        return aid, cur_copy, other_copy, other_aid

    aid, cur_copy, other_copy, other_aid = _run(scenario())
    p = _run(_preview(factory, env))
    ids = {i["id"] for g in p["groups"] for i in g["items"]}
    source_keys = {i.get("source_key") for g in p["groups"] for i in g["items"]}
    assert cur_copy in ids and aid in source_keys
    assert other_aid not in ids and other_aid not in source_keys
    assert other_copy not in ids
    # 只应用当前书更新；另一书的同源副本不动（不同 novel_id 范围）
    r = _run(_apply(factory, env, [{"copy_id": cur_copy}, {"copy_id": other_copy}]))
    assert r["synced"] == 1 and r["skipped"] == 1
    assert _run(_copy_row(factory, cur_copy)).instruction == "边界新"
    assert _run(_copy_row(factory, other_copy)).instruction == "边界旧"
    # 跨账号 source_key 在 apply 也不得新增
    r2 = _run(_apply(factory, env, [{"source_key": other_aid}]))
    assert r2["synced"] == 0 and r2["skipped"] == 1
    p_all = _run(_preview(factory, env))
    assert all(i.get("source_key") != other_aid for g in p_all["groups"] for i in g["items"])


def test_编辑书级副本_持久local_modified_且不回写账号库(env):
    """1.3 编辑路径：本地改后 local_modified=true；源更新才列冲突；账号库不变。"""
    uid, novel, factory = env["uid"], env["novel"], env["factory"]

    async def setup():
        aid = await _add_account(factory, uid, title="本地编辑", instruction="基线内容")
        row = await _get_account(factory, aid)
        cid = await _add_copy(factory, uid=uid, novel_id=novel, source_key=aid,
                              layer="account", content=content_of(row), version=1)
        return aid, cid

    aid, cid = _run(setup())
    # 直接走服务层更新 path
    async def edit():
        from kb.book_sync import update_book_copy_local

        async with factory() as db:
            entry, _gate, err = await update_book_copy_local(
                db, user_id=uid, entry_id=cid, rev=1,
                instruction="本地修改后的内容",
            )
            return entry, err, await db.get(KbBookEntry, cid)

    entry, err, copy = _run(edit())
    assert err is None and entry is not None
    assert copy.instruction == "本地修改后的内容" and copy.local_modified is True
    assert copy.rev == 2 and copy.source_version == 1
    # 账号库原条目的 instruction 不变
    assert _run(_get_account(factory, aid)).instruction == "基线内容"
    # 仅本地改、源未变：不弹冲突
    assert _run(_preview(factory, env))["pending_count"] == 0
    # 源也更新 → 冲突，不是自动覆盖；采用新源后 local_modified false
    _run(_update_account(factory, aid, instruction="源端更新内容", rev=2))
    c = _item_for(_run(_preview(factory, env)), copy_id=cid)
    assert c["group"] == "conflict" and c["local_modified"] is True
    r = _run(_apply(factory, env, [{"copy_id": cid, "action": "adopt_source"}]))
    assert r["synced"] == 1
    row = _run(_copy_row(factory, cid))
    assert row.instruction == "源端更新内容" and row.local_modified is False
    # 账号库仍是源端更新后的内容（没被本地编辑污染）
    assert _run(_get_account(factory, aid)).instruction == "源端更新内容"


def test_编辑书级副本_旧库未知基线编辑后保守冲突(env):
    uid, novel, factory = env["uid"], env["novel"], env["factory"]

    async def setup():
        aid = await _add_account(factory, uid, title="旧库编辑", instruction="当前来源")
        row = await _get_account(factory, aid)
        cid = await _add_copy(factory, uid=uid, novel_id=novel, source_key=aid,
                              layer="account", content=content_of(row), version=0,
                              snapshot_content=None)
        async with factory() as db:
            cp = await db.get(KbBookEntry, cid)
            cp.source_baseline_json = ""
            cp.local_modified = False
            await db.commit()
        return aid, cid

    _aid, cid = _run(setup())

    async def edit():
        from kb.book_sync import update_book_copy_local

        async with factory() as db:
            return (await update_book_copy_local(
                db, user_id=uid, entry_id=cid, instruction="旧库本地编辑",
            ))[0]

    _run(edit())
    cp = _run(_copy_row(factory, cid))
    assert cp.local_modified is True
    conflict = _item_for(_run(_preview(factory, env)), copy_id=cid)
    assert conflict["group"] == "conflict"


def test_既有PATCH_DELETE条目入口_可编辑删除书级副本且不走账号库(env):
    """1.3 编辑/删除路径接线：PATCH /api/kb/entries/{id} 对书副本 fallback。"""
    uid, novel, factory = env["uid"], env["novel"], env["factory"]

    async def setup():
        aid = await _add_account(factory, uid, title="路由编辑", instruction="路由基线")
        row = await _get_account(factory, aid)
        cid = await _add_copy(factory, uid=uid, novel_id=novel, source_key=aid,
                              layer="account", content=content_of(row), version=1)
        return aid, cid

    aid, cid = _run(setup())

    async def use_route():
        from kb.router import UpdateEntryRequest, delete_entry_api, update_entry_api

        async with factory() as db:
            res = await update_entry_api(
                entry_id=cid, body=UpdateEntryRequest(rev=1, instruction="API本地改"),
                user={"id": uid}, db=db,
            )
            assert res["ok"] is True
            assert res["data"]["instruction"] == "API本地改"
            assert res["data"]["local_modified"] is True
            assert res["data"]["source_version"] == 1
        async with factory() as db:
            res2 = await delete_entry_api(
                entry_id=cid, user={"id": uid}, db=db,
            )
            assert res2["ok"] is True and res2["data"]["deleted"] == cid
        return await _copy_row(factory, cid), await _get_account(factory, aid)

    copy, account = _run(use_route())
    assert copy.instruction == "API本地改" and copy.local_modified is True
    assert copy.status == "archived"
    assert account.instruction == "路由基线"  # 账号库没有被编辑/删除
