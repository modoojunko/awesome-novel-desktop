"""c-agent-kb-memory 2.1/2.3：agent kb_search→kb_read 闭环、实例归属、门禁与策略矩阵。"""

from __future__ import annotations

import asyncio
import json
import uuid

import pytest
from sqlalchemy import delete, func, select

from assistant.tools import TOOL_REGISTRY, ToolContext
from assistant.tools_kb import _kb_create_entry, _kb_read, _kb_search, _kb_update_entry
from db import async_session
from kb.router import add_instance_api, list_instances_api
from kb.service import add_instance, list_instances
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
def kb_env(monkeypatch):
    """两个账号＋两本书；ai_access_granted 由 state['entitled'] 控制。"""
    state = {
        "uid": "kbt" + uuid.uuid4().hex[:10],
        "other": "kbt" + uuid.uuid4().hex[:10],
        "novel": "novel-" + uuid.uuid4().hex[:8],
        "other_novel": "novel-" + uuid.uuid4().hex[:8],
        "entitled": False,
    }

    def _granted(feature=None):
        if feature == "kb-official":
            return state["entitled"]
        return True

    monkeypatch.setattr("auth_local.deps.ai_access_granted", _granted)
    yield state
    _run(_cleanup(state["uid"]))
    _run(_cleanup(state["other"]))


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
                       when: dict | None = None) -> str:
    async with async_session() as db:
        row = KbEntry(
            user_id=user_id, genre=genre, concept=concept,
            concept_id=f"{genre}:{concept}", title=title, instruction=instruction,
            payload_json=json.dumps({"instruction": instruction, "scene": "日常"},
                                    ensure_ascii=False),
            when_json=json.dumps(when or {}, ensure_ascii=False), rev=1,
        )
        db.add(row)
        await db.commit()
        return row.id


async def _add_baseline(user_id: str, *, title: str, instruction: str,
                        genre: str = "都市", concept: str = "手法") -> tuple[str, str]:
    entry_id = str(uuid.uuid4())
    src_key = f"{user_id}:base:{entry_id[-10:]}"
    async with async_session() as db:
        db.add(KbBaselineEntry(
            entry_id=entry_id, src_key=src_key, pack_version=1, genre=genre,
            concept=concept, title=title, instruction=instruction,
            payload_json="{}", when_json="{}",
        ))
        await db.commit()
    return entry_id, src_key


async def _add_book(user_id: str, novel_id: str, *, title: str,
                    instruction: str) -> str:
    async with async_session() as db:
        row = KbBookEntry(
            novel_id=novel_id, user_id=user_id, genre="都市", concept="手法",
            concept_id="都市:手法", title=title, instruction=instruction,
            payload_json="{}", when_json="{}", src_kind="book_copy",
            src_ref=novel_id, src_key=f"{novel_id}:{uuid.uuid4().hex[:8]}",
        )
        db.add(row)
        await db.commit()
        return row.id


async def _seed(user_id: str, novel_id: str) -> dict:
    tag = uuid.uuid4().hex[:10]
    account_id = await _add_account(
        user_id, title=f"{tag} 账号知识",
        instruction=f"{tag} 账号独有内容琉璃",
        when={"scene": "打斗"},
    )
    baseline_id, src_key = await _add_baseline(
        user_id, title=f"{tag} 官方知识",
        instruction=f"{tag} 官方独有内容霜雪",
    )
    book_id = await _add_book(
        user_id, novel_id, title=f"{tag} 书级知识",
        instruction=f"{tag} 书级独有内容琥珀",
    )
    async with async_session() as db:
        inst = KbKnowledgeInstance(
            knowledge_id=account_id, text=f"{tag} 实例独有内容珊瑚", sort=0
        )
        db.add(inst)
        await db.commit()
        instance_id = inst.id
    return {
        "tag": tag, "account": account_id, "baseline": baseline_id,
        "src_key": src_key, "book": book_id, "instance": instance_id,
    }


def _ctx(env: dict, *, user_id: str | None = None, novel_id: str | None = None):
    return ToolContext(
        novel_id=novel_id if novel_id is not None else env["novel"],
        root_path="",
        user_id=user_id if user_id is not None else env["uid"],
        thread="set:",
    )


def test_kb_search_returns_id_title_summary_source_and_paginates(kb_env):
    seeded = _run(_seed(kb_env["uid"], kb_env["novel"]))
    tag = seeded["tag"]
    kb_env["entitled"] = True

    async def scenario():
        ctx = _ctx(kb_env)
        result = await _kb_search(ctx, q=tag, limit=20)
        assert result.ok is True, result.summary
        summary = result.summary
        for key, source in (
            ("account", "account"), ("baseline", "baseline"),
            ("book", "book"), ("instance", "instance"),
        ):
            assert seeded[key] in summary, key
            assert f"source={source}" in summary, source
        assert set(result.meta["entry_ids"]) == {
            seeded["account"], seeded["baseline"], seeded["book"], seeded["instance"],
        }
        assert "摘要：" in summary and "title=" in summary
        # 来源与命中一起记录（同位置对应）
        zipped = dict(zip(result.meta["entry_ids"], result.meta["sources"]))
        assert zipped[seeded["baseline"]] == "baseline"
        assert zipped[seeded["book"]] == "book"
        assert zipped[seeded["instance"]] == "instance"

        # 稳定分页：limit=2 逐页 cursor 取完，不重不漏
        first = await _kb_search(ctx, q=tag, limit=2)
        assert first.ok is True and len(first.meta["entry_ids"]) == 2
        assert first.meta["next_cursor"]
        seen = list(first.meta["entry_ids"])
        cursor = first.meta["next_cursor"]
        stale_cursor = cursor
        revs = {first.meta["revision"]}
        for _ in range(10):
            page = await _kb_search(ctx, q=tag, limit=2, cursor=cursor)
            assert page.ok is True, page.summary
            revs.add(page.meta["revision"])
            seen += page.meta["entry_ids"]
            cursor = page.meta["next_cursor"]
            if not cursor:
                break
        assert len(seen) == len(set(seen)) == 4
        assert set(seen) == set(result.meta["entry_ids"])
        assert len(revs) == 1, "同一 revision 内翻页应连续"
        assert "cursor=" in first.summary or cursor == ""

        # 翻页之间数据变化 → 旧游标失效（可读错误，不静默跳行）
        new_id = await _add_account(
            kb_env["uid"], title=f"{tag} 新增账号知识",
            instruction=f"{tag} 新增独有内容翡翠",
        )
        stale = await _kb_search(ctx, q=tag, limit=2, cursor=stale_cursor)
        assert stale.ok is False
        assert "重新检索" in stale.summary

        # 题材/概念过滤仍可用
        filtered = await _kb_search(ctx, q=tag, genre="都市", concept="手法", limit=20)
        assert filtered.ok
        assert set(filtered.meta["entry_ids"]) == (
            set(result.meta["entry_ids"]) | {new_id}
        )

    _run(scenario())


def test_kb_read_merged_baseline_instance_and_overlay(kb_env):
    seeded = _run(_seed(kb_env["uid"], kb_env["novel"]))
    tag = seeded["tag"]
    kb_env["entitled"] = True

    async def scenario():
        ctx = _ctx(kb_env)
        # merged 默认：账号条目
        r = await _kb_read(ctx, seeded["account"])
        assert r.ok is True
        data = json.loads(r.summary)
        assert data["id"] == seeded["account"] and data["source"] == "account"
        assert data["title"] == f"{tag} 账号知识"
        assert "账号独有内容琉璃" in data["instruction"]
        assert data["when"] == {"scene": "打斗"}

        # merged：本书书级副本（凭 ctx.novel_id 归属）
        r = await _kb_read(ctx, seeded["book"])
        assert r.ok is True and json.loads(r.summary)["source"] == "book"

        # baseline scope：官方基线（overlay 覆盖后来源为 overlay）
        r = await _kb_read(ctx, seeded["baseline"], scope="baseline")
        assert r.ok is True
        data = json.loads(r.summary)
        assert data["source"] == "baseline"
        assert "官方独有内容霜雪" in data["instruction"]

        async with async_session() as db:
            db.add(KbBaselineOverlay(
                user_id=kb_env["uid"], src_key=seeded["src_key"], action="edit",
                content=f"{tag} 官方覆盖内容寒霜",
            ))
            await db.commit()
        r = await _kb_read(ctx, seeded["baseline"], scope="baseline")
        data = json.loads(r.summary)
        assert data["source"] == "overlay" and "官方覆盖内容寒霜" in data["instruction"]
        r = await _kb_read(ctx, seeded["baseline"])
        assert json.loads(r.summary)["source"] == "overlay"

        # instance scope：按实例 id 读实例正文，并带所属条目
        r = await _kb_read(ctx, seeded["instance"], scope="instance")
        assert r.ok is True
        data = json.loads(r.summary)
        assert data["id"] == seeded["instance"]
        assert data["source"] == "instance"
        assert data["parent_entry_id"] == seeded["account"]
        assert "实例独有内容珊瑚" in data["instruction"]

        # 搜索→读取闭环：实例文本可检索，命中 id 可直接 kb_read
        hits = await _kb_search(ctx, q=f"{tag} 珊瑚", limit=20)
        assert hits.ok
        inst_idx = hits.meta["sources"].index("instance")
        inst_hit = hits.meta["entry_ids"][inst_idx]
        assert inst_hit == seeded["instance"]
        r = await _kb_read(ctx, inst_hit)
        assert r.ok and "实例独有内容珊瑚" in r.summary

        # 非法 scope
        r = await _kb_read(ctx, seeded["account"], scope="bogus")
        assert r.ok is False and "scope" in r.summary

    _run(scenario())


def test_kb_official_gate_and_cross_account_book_isolation(kb_env):
    seeded = _run(_seed(kb_env["uid"], kb_env["novel"]))
    tag = seeded["tag"]
    other_account = _run(_add_account(
        kb_env["other"], title=f"{tag} 他人账号", instruction=f"{tag} 他人独有内容青玉",
    ))

    async def scenario():
        ctx_a = _ctx(kb_env)
        ctx_b = _ctx(kb_env, user_id=kb_env["other"], novel_id=kb_env["other_novel"])
        # 未授权 kb-official：搜索不返回官方 baseline（内容/ID 都不泄露）
        hits = await _kb_search(ctx_a, q=tag, limit=20)
        assert hits.ok
        assert seeded["baseline"] not in hits.meta["entry_ids"]
        assert "baseline" not in hits.meta["sources"]
        assert "官方独有内容霜雪" not in hits.summary
        assert seeded["account"] in hits.meta["entry_ids"]
        assert seeded["book"] in hits.meta["entry_ids"]
        assert seeded["instance"] in hits.meta["entry_ids"]

        # 读官方条目：merged 与 baseline scope 都返回升级提示、不泄内容
        for scope in ("merged", "baseline"):
            r = await _kb_read(ctx_a, seeded["baseline"], scope=scope)
            assert r.ok is False
            assert "kb-official" in r.summary
            assert "官方独有内容霜雪" not in r.summary

        # 本地 layer 仍可读（免费用户不被官方层门禁误伤）
        r = await _kb_read(ctx_a, seeded["account"])
        assert r.ok and "账号独有内容琉璃" in r.summary
        assert (await _kb_read(ctx_a, seeded["account"], scope="instance")).ok is False

        # 跨账号：搜索/读取都不得返回 A 的任何内容
        other_hits = await _kb_search(ctx_b, q=tag, limit=20)
        assert other_hits.ok
        assert set(other_hits.meta["entry_ids"]).isdisjoint({
            seeded["account"], seeded["book"], seeded["instance"], seeded["baseline"],
        })
        assert other_account in other_hits.meta["entry_ids"]
        for entry_id in (seeded["account"], seeded["instance"]):
            r = await _kb_read(ctx_b, entry_id)
            assert r.ok is False
            assert "账号独有内容琉璃" not in r.summary
            assert "实例独有内容珊瑚" not in r.summary
        r = await _kb_read(ctx_b, seeded["book"])
        assert r.ok is False and "书级独有内容琥珀" not in r.summary

        # 同一账号但其它书：书级副本跨书不可见
        ctx_a_other_book = _ctx(kb_env, novel_id=kb_env["other_novel"])
        r = await _kb_read(ctx_a_other_book, seeded["book"])
        assert r.ok is False and "书级独有内容琥珀" not in r.summary
        hits_other_book = await _kb_search(
            ctx_a_other_book, q=tag, limit=20,
        )
        assert seeded["book"] not in hits_other_book.meta["entry_ids"]
        assert seeded["account"] in hits_other_book.meta["entry_ids"]

        # 恢复 kb-official 权益：官方层重新可见；跨账号仍不可见
        kb_env["entitled"] = True
        hits = await _kb_search(ctx_a, q=tag, limit=20)
        assert seeded["baseline"] in hits.meta["entry_ids"]
        assert "baseline" in hits.meta["sources"]
        r = await _kb_read(ctx_a, seeded["baseline"])
        assert r.ok and "官方独有内容霜雪" in r.summary
        r = await _kb_read(ctx_a, seeded["baseline"], scope="baseline")
        assert r.ok
        # 其它账号即使有官方权益，也读不到 A 的账号/书级/实例
        for entry_id in (seeded["account"], seeded["instance"], seeded["book"]):
            assert (await _kb_read(ctx_b, entry_id)).ok is False

        # 另一个账号的条目对 A 也不可见
        assert (await _kb_read(ctx_a, other_account)).ok is False

    _run(scenario())


def test_kb_instance_routes_and_service_enforce_ownership(kb_env):
    seeded = _run(_seed(kb_env["uid"], kb_env["novel"]))
    entry_id = seeded["account"]
    tag = seeded["tag"]

    async def scenario():
        async with async_session() as db:
            # 路由层：跨账号列实例 404，不返回内容
            r = await list_instances_api(entry_id, db=db, user={"id": kb_env["other"]})
            assert getattr(r, "status_code", None) == 404
            assert "实例独有内容珊瑚".encode() not in r.body
            # 跨账号加实例 404，且不落库
            r2 = await add_instance_api(
                entry_id, db=db, user={"id": kb_env["other"]},
                body={"text": "恶意写入"},
            )
            assert getattr(r2, "status_code", None) == 404
            count = (await db.execute(select(func.count()).select_from(KbKnowledgeInstance)
                                      .where(KbKnowledgeInstance.knowledge_id == entry_id))).scalar()
            assert count == 1
            # service join 归属校验：非 owner 查不到、写不进
            assert await list_instances(db, knowledge_id=entry_id, user_id=kb_env["other"]) == []
            assert await add_instance(
                db, knowledge_id=entry_id, user_id=kb_env["other"], text="恶意写入"
            ) is None
            # owner 可列、可加
            rows = await list_instances(db, knowledge_id=entry_id, user_id=kb_env["uid"])
            assert [x.id for x in rows] == [seeded["instance"]]
            r3 = await list_instances_api(entry_id, db=db, user={"id": kb_env["uid"]})
            assert r3["ok"] is True
            assert r3["data"]["instances"][0]["id"] == seeded["instance"]
            r4 = await add_instance_api(
                entry_id, db=db, user={"id": kb_env["uid"]}, body={"text": f"{tag} 新实例"},
            )
            assert r4["ok"] is True
            rows = await list_instances(db, knowledge_id=entry_id, user_id=kb_env["uid"])
            assert len(rows) == 2

        # 新增实例进入 FTS（后续搜索可见），并且跨账号搜索拿不到
        ctx_a = _ctx(kb_env)
        hits = await _kb_search(ctx_a, q=f"{tag} 新实例", limit=20)
        assert any(s == "instance" for s in hits.meta["sources"])
        ctx_b = _ctx(kb_env, user_id=kb_env["other"], novel_id=kb_env["other_novel"])
        other_hits = await _kb_search(ctx_b, q=f"{tag} 新实例", limit=20)
        assert not other_hits.meta["entry_ids"]

    _run(scenario())


def test_kb_tools_policy_matrix_and_feature_gates():
    from assistant.agent_policy import (
        TOOL_SPECS,
        BookGrants,
        PolicyContext,
        PolicyOutcome,
        evaluate_tool_policy,
        validate_tool_policy_matrix,
    )

    specs = {spec.name: spec for spec in TOOL_SPECS}
    registry = {tool.name: tool for tool in TOOL_REGISTRY}

    assert validate_tool_policy_matrix() == []

    # kb_search（本地合并域读）：无 feature、shared 全域、never
    search = specs["kb_search"]
    assert search.effect.value == "read" and search.feature is None
    assert search.domain == frozenset({"shared"})
    assert search.approval.value == "never" and search.requires_execute is False
    # kb_read：注册表旧 feature_key 为空（兼容旧调用），策略矩阵按 kb-official
    read = specs["kb_read"]
    assert read.effect.value == "read" and read.feature == "kb-official"
    assert read.domain == frozenset({"shared"})
    assert read.approval.value == "never" and read.requires_execute is False
    assert registry["kb_read"].feature_key == "" and registry["kb_read"].kind == "read"
    craft = specs["kb_search_craft"]
    assert craft.feature == "kb-official" and craft.domain == frozenset({"shared"})
    for name in ("kb_create_entry", "kb_update_entry"):
        spec = specs[name]
        assert spec.effect.value == "write", name
        assert spec.feature == "ai-plan", name
        assert spec.requires_execute is True, name
        assert spec.approval.value == "confirm", name
        assert spec.domain == frozenset({"set:"}), name
        assert registry[name].requires_feature == "assistant-execute", name

    def ctx(thread="ch:prose", *, features=(), tier="free", grants=None):
        return PolicyContext(
            user_id="u1", novel_id="n1", thread=thread, tier=tier,
            features=frozenset(features),
            grants=grants if grants is not None else BookGrants(),
        )

    # 免费读：kb_search 放行；kb_read / kb_search_craft 按 kb-official 升级
    assert evaluate_tool_policy(ctx(), "kb_search").outcome is PolicyOutcome.ALLOW
    for name in ("kb_read", "kb_search_craft"):
        d = evaluate_tool_policy(ctx(), name)
        assert d.outcome is PolicyOutcome.UPGRADE_REQUIRED, name
        assert d.feature == "kb-official" and d.tier_required == "pro", name
        allow = evaluate_tool_policy(ctx(features={"kb-official"}), name)
        assert allow.outcome is PolicyOutcome.ALLOW, name

    # 写类：域（仅设定页签）+ assistant-execute + ai-plan + 书级授权梯度
    for name in ("kb_create_entry", "kb_update_entry"):
        d = evaluate_tool_policy(ctx("ch:og", features={
            "assistant-execute", "ai-plan"}), name)
        assert d.outcome is PolicyOutcome.OUT_OF_SCOPE, name
        d = evaluate_tool_policy(ctx("set:"), name)
        assert d.outcome is PolicyOutcome.UPGRADE_REQUIRED, name
        assert "assistant-execute" in d.missing_features, name
        d = evaluate_tool_policy(
            ctx("set:", features={"ai-plan"}), name)
        assert d.outcome is PolicyOutcome.UPGRADE_REQUIRED, name
        assert d.missing_features == ("assistant-execute",), name
        d = evaluate_tool_policy(
            ctx("set:", features={"assistant-execute", "ai-plan"}), name)
        assert d.outcome is PolicyOutcome.APPROVAL_REQUIRED, name
        d = evaluate_tool_policy(
            ctx("set:", features={"assistant-execute", "ai-plan"},
                tier="max", grants=BookGrants("allow_book")), name)
        assert d.outcome is PolicyOutcome.ALLOW, name


def test_kb_create_entry_returns_real_entity_and_failure_leaves_no_row(kb_env):
    uid = kb_env["uid"]
    ctx = _ctx(kb_env)

    async def count_title(title: str) -> int:
        async with async_session() as db:
            return int((await db.execute(
                select(func.count()).select_from(KbEntry).where(
                    KbEntry.user_id == uid, KbEntry.title == title
                )
            )).scalar() or 0)

    # 概念拒收：先校验后落库，失败没有行
    bad = _run(_kb_create_entry(
        ctx, "都市", "情节", "坏概念标题",
        {"instruction": "不该落库", "scene": "日常"}, "不该落库",
    ))
    assert bad.ok is False
    assert _run(count_title("坏概念标题")) == 0

    # payload 校验失败：没有半条记录（修复旧代码 tuple 拆错 / 提交后报错）
    bad2 = _run(_kb_create_entry(
        ctx, "都市", "手法", "坏载荷标题", {"unknown": 1}, "坏载荷",
    ))
    assert bad2.ok is False
    assert "校验" in bad2.summary or "不完整" in bad2.summary
    assert _run(count_title("坏载荷标题")) == 0

    good = _run(_kb_create_entry(
        ctx, "都市", "手法", "好条目标题",
        {"instruction": "交手先守后攻。", "scene": "打斗"},
        "交手先守后攻。",
    ))
    assert good.ok is True, good.summary
    eid = good.meta["entry_id"]
    assert eid and int(good.meta["rev"]) >= 1
    assert eid in good.summary and "rev:" in good.summary

    async def load(entry_id: str):
        async with async_session() as db:
            return await db.get(KbEntry, entry_id)

    row = _run(load(eid))
    assert row is not None and row.title == "好条目标题" and row.user_id == uid


def test_kb_update_entry_rev_conflict_and_success(kb_env):
    ctx = _ctx(kb_env)
    created = _run(_kb_create_entry(
        ctx, "都市", "手法", "更新前标题",
        {"instruction": "交手先守后攻。", "scene": "打斗"},
        "交手先守后攻。",
    ))
    assert created.ok
    eid = created.meta["entry_id"]
    rev1 = int(created.meta["rev"])

    ok = _run(_kb_update_entry(ctx, eid, {"title": "更新后标题"}, rev=rev1))
    assert ok.ok is True, ok.summary
    assert ok.meta["entry_id"] == eid and int(ok.meta["rev"]) == rev1 + 1
    assert f"rev {rev1}→{rev1 + 1}" in ok.summary

    # 旧 rev 冲突：不静默覆盖，返回可操作错误
    stale = _run(_kb_update_entry(ctx, eid, {"title": "冲突标题"}, rev=rev1))
    assert stale.ok is False
    assert "rev=" in stale.summary and "重新读取" in stale.summary

    async def load():
        async with async_session() as db:
            return await db.get(KbEntry, eid)

    row = _run(load())
    assert row.title == "更新后标题" and row.rev == rev1 + 1

    # 不给 rev 时用刚读到的 rev 做 CAS；payload 非法不落库不推进 rev
    bad_payload = _run(_kb_update_entry(
        ctx, eid, {"payload": {"not": "valid"}}, rev=rev1 + 1,
    ))
    assert bad_payload.ok is False
    row = _run(load())
    assert row.title == "更新后标题" and row.rev == rev1 + 1

    ok2 = _run(_kb_update_entry(ctx, eid, {"title": "最终标题"}))
    assert ok2.ok is True
    row = _run(load())
    assert row.title == "最终标题" and row.rev == rev1 + 2

    missing = _run(_kb_update_entry(ctx, "no-such-entry", {"title": "x"}, rev=1))
    assert missing.ok is False and "不存在" in missing.summary
