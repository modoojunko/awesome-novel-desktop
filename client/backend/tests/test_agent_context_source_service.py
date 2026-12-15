"""c-agent-context-compaction 1.3/1.5：动态上下文来源记录、回放与删除边界。

真实 executor 路径（临时 SQLite + AgentWorker + 假客户端）验证：
- 每次请求按 source 落 agent_context_sources（页面/进度/记忆/画像/未保存/时间锚），
  revision / text_hash / content_ref_json / 受限 Fernet 加密渲染快照齐全；
- 动态内容只进 user 消息尾，system prefix hash 不因动态源变化；
- 回放三路：content_ref 实体版本重建 → 渲染快照兜底 → 显式 not_reconstructable；
  当前实体变化后不复活成新状态；跨账号不可读；
- snapshot 可按 source 读取最近请求来源；
- 不泄漏 prose_text / 未保存草稿字段值；会话范围删除清掉来源行。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from datetime import datetime, timedelta

from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import ai_client as ai_client_mod
import models  # noqa: F401 —— 注册 Base.metadata 全部表
from api_configs.crypto import decrypt_sensitive_text
from assistant import agent_command_service as cmd
from assistant import agent_context_source_service as source_service
from assistant import agent_repository as repo
from assistant import agent_snapshot_service as snapshot
from assistant.agent_loop_executor import AgentLoopExecutor
from assistant.agent_worker import AgentWorker
from assistant.tools import Tool, ToolResult
from db import Base
from models.agent_runtime import AgentContextSource, AgentRequest
from models.api_config import ApiConfig
from models.assistant import BookAgentMemory, WriterProfile
from models.project import Novel

# ── 测试基座 ─────────────────────────────────────────────────────────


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


def _run(tmp_path, scenario, name="agent_context_sources.db"):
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


def _t(second: float = 0) -> datetime:
    return datetime(2026, 1, 1, 12, 0) + timedelta(seconds=second)


async def _seed_world(factory, tmp_path) -> None:
    async with factory() as db:
        db.add(
            Novel(
                id="n1",
                user_id="u1",
                name="测试书",
                slug="context-source-book",
                root_path=str(tmp_path / "novel"),
                ai_config_id="cfg1",
                ai_model="deepseek-chat",
            )
        )
        db.add(
            ApiConfig(
                id="cfg1",
                user_id="u1",
                name="deepseek",
                vendor="deepseek",
                api_format="openai",
                models=json.dumps(["deepseek-chat"]),
            )
        )
        db.add(
            WriterProfile(
                user_id="u1",
                sections_json=json.dumps(
                    {"style": "短句，少形容词", "pacing": "紧凑"},
                    ensure_ascii=False,
                ),
                paused=False,
                updated_at="2026-01-01 12:00:00",
            )
        )
        db.add(
            BookAgentMemory(
                id="mem-1",
                novel_id="n1",
                kind="note",
                content="写作规矩：少用比喻，动作先行。",
                created_at="2026-01-01 12:00:00",
                updated_at="2026-01-01 12:00:00",
            )
        )
        await db.commit()


async def _submit(factory, text: str, *, command_id: str, snapshot_data=None) -> None:
    async with factory() as db:
        await cmd.dispatch_command(
            db,
            command_id=command_id,
            user_id="u1",
            command_type="submit_input",
            payload={
                "novel_id": "n1",
                "thread_key": "ch:prose",
                "text": text,
                "snapshot": snapshot_data or {"page": "write"},
            },
            now=_t(1),
        )
        await db.commit()


def _worker(factory):
    return AgentWorker(
        session_factory=factory,
        executor=AgentLoopExecutor(),
        worker_id="w1",
        lease_ttl=30,
        heartbeat_interval=5,
    )


async def _turn(factory, text: str, command_id: str, snapshot_data=None) -> str:
    await _submit(factory, text, command_id=command_id, snapshot_data=snapshot_data)
    records = await _worker(factory).run_until_idle()
    assert len(records) == 1 and records[0].status == "completed", records
    return records[0].run_id


async def _requests_for_run(factory, run_id: str) -> list[AgentRequest]:
    async with factory() as db:
        return list(await repo.list_requests(db, run_id=run_id))


async def _sources_for_request(factory, request_id: str, *, user_id="u1"):
    async with factory() as db:
        return list(
            await source_service.list_context_sources_for_request(
                db, request_id, user_id=user_id
            )
        )


async def _source_texts(rows) -> dict[str, str]:
    return {
        row.source: decrypt_sensitive_text(row.rendered_text_encrypted) or ""
        for row in rows
    }


# ── 假客户端 / 假工具 ────────────────────────────────────────────────


def _final(text: str) -> str:
    return json.dumps(
        {"thought": "收口", "action": "final", "tool": "", "args": {}, "reply": text},
        ensure_ascii=False,
    )


def _tool_action(name: str, args: dict) -> str:
    return json.dumps(
        {
            "thought": "查一下",
            "action": "tool",
            "tool": name,
            "args": args,
            "reply": "",
        },
        ensure_ascii=False,
    )


class _TextClient:
    def __init__(self, steps: list[str], *, with_reminder: bool = True):
        self.steps = list(steps)
        self.with_reminder = with_reminder
        self.calls: list[dict] = []

    def supports_latest_reminder(self) -> bool:
        return self.with_reminder

    async def chat_stream(self, **kwargs):
        from ai_client import StreamEvent

        self.calls.append(dict(kwargs))
        text = self.steps.pop(0) if self.steps else _final("好了。")
        yield StreamEvent(text=text, is_done=True, tokens=10, tokens_in=20)

    async def chat(self, **kwargs):
        self.calls.append({"compact": kwargs})
        return "压缩摘要"


def _patch_client(monkeypatch, client) -> None:
    async def _get(_novel_id, *, api_config_id=None, model=None):
        return client

    monkeypatch.setattr(ai_client_mod, "get_ai_client_for_novel", _get)


def _install_fake_tool(monkeypatch) -> None:
    async def fake_run_tool(ctx, name, args):
        return ToolResult(ok=True, summary="读到的结果")

    tool = Tool(
        name="read_progress", kind="read", description="读进度", fn=fake_run_tool
    )
    import assistant.agent_loop_executor as exec_mod
    import assistant.loop as loop_mod

    monkeypatch.setattr(
        loop_mod, "get_tool", lambda n: tool if n == "read_progress" else None
    )
    monkeypatch.setattr(loop_mod, "run_tool", fake_run_tool)
    monkeypatch.setattr(
        exec_mod, "get_tool", lambda n: tool if n == "read_progress" else None
    )


# ── 录制：source/revision/hash/加密快照/请求关联/无泄漏 ───────────────


async def _recording_scenario(factory, tmp_path, monkeypatch) -> None:
    await _seed_world(factory, tmp_path)
    _install_fake_tool(monkeypatch)
    client = _TextClient(
        [_tool_action("read_progress", {}), _final("读完了。")], with_reminder=True
    )
    _patch_client(monkeypatch, client)

    secret_prose = "SECRET-PROSE-MUST-NOT-LEAK"
    secret_unsaved = "SECRET-UNSAVED-VALUE-MUST-NOT-LEAK"
    run_id = await _turn(
        factory,
        "看看进度",
        "ctx-source-1",
        snapshot_data={
            "page": "write",
            "focus": {"ref": "vol-1-ch-1", "label": "第一章正文"},
            "unsaved_fields": {"简介": secret_unsaved},
            "prose_text": secret_prose,
        },
    )
    requests = await _requests_for_run(factory, run_id)
    assert len(requests) == 2
    expected_sources = {
        source_service.SOURCE_PAGE,
        source_service.SOURCE_PROGRESS,
        source_service.SOURCE_MEMORY,
        source_service.SOURCE_PROFILE,
        source_service.SOURCE_UNSAVED,
        source_service.SOURCE_TIME_ANCHOR,
        source_service.SOURCE_TAB,
    }

    all_rows: list[AgentContextSource] = []
    for request in requests:
        rows = await _sources_for_request(factory, request.id)
        assert rows
        all_rows.extend(rows)
        assert {row.source for row in rows} >= expected_sources
        # 同一 run 的每个模型请求都会记录同一份动态来源（各自 request_id）。
        assert {row.request_id for row in rows} == {request.id}
        for row in rows:
            assert row.revision
            assert row.session_id == request.session_id
            assert row.rendered_text_bytes > 0
            # 加密快照：密文列不是明文，解密后 hash/字节数精确对得上。
            text = decrypt_sensitive_text(row.rendered_text_encrypted)
            assert text is not None
            assert row.rendered_text_encrypted != text.encode("utf-8")
            assert hashlib.sha256(text.encode("utf-8")).hexdigest() == row.text_hash
            assert row.rendered_text_bytes == len(text.encode("utf-8"))
            ref = json.loads(row.content_ref_json)
            assert ref["entity_type"] and ref["field"]
            if row.source in (
                source_service.SOURCE_PAGE,
                source_service.SOURCE_UNSAVED,
                source_service.SOURCE_TIME_ANCHOR,
                source_service.SOURCE_TAB,
            ):
                assert ref.get("version") is None  # 瞬时注入无版本，快照兜底
            else:
                assert ref.get("version") == row.revision
                assert ref.get("entity_id")
            # 不泄漏队列 prose_text / 本地未保存字段值（只存字段名）。
            assert secret_prose not in text
            assert secret_unsaved not in text
            assert secret_prose not in (row.content_ref_json or "")
            assert secret_unsaved not in (row.content_ref_json or "")
        by_source = await _source_texts(rows)
        assert "［当前页面：write］" in by_source[source_service.SOURCE_PAGE]
        assert "［聚焦对象：第一章正文］" in by_source[source_service.SOURCE_PAGE]
        assert "未保存：简介" in by_source[source_service.SOURCE_UNSAVED]
        assert "短句，少形容词" in by_source[source_service.SOURCE_PROFILE]
        assert "写作规矩：少用比喻" in by_source[source_service.SOURCE_MEMORY]
        assert "进度" in by_source[source_service.SOURCE_PROGRESS]
        assert (
            "page_state"
            == json.loads(next(r.content_ref_json for r in rows if r.source == "page"))[
                "entity_type"
            ]
        )
        unsaved_ref = json.loads(
            next(r.content_ref_json for r in rows if r.source == "unsaved")
        )
        assert unsaved_ref["fields"] == ["简介"]
        assert secret_unsaved not in json.dumps(unsaved_ref, ensure_ascii=False)

    # 时间锚进入来源，且与 loop 下发的 latest_reminder 消息同文。
    first_rows = await _sources_for_request(factory, requests[0].id)
    reminder_rows = [
        m for m in client.calls[0]["messages"] if m.get("role") == "latest_reminder"
    ]
    assert reminder_rows
    anchor = await _source_texts(first_rows)
    assert anchor[source_service.SOURCE_TIME_ANCHOR] == reminder_rows[0]["content"]

    # 提示词里没有任何 prose_text / 未保存 draft 值。
    dumped_calls = json.dumps(client.calls, ensure_ascii=False)
    assert secret_prose not in dumped_calls
    assert secret_unsaved not in dumped_calls
    # 来源快照里同样没有。
    async with factory() as db:
        all_db_rows = list((await db.scalars(select(AgentContextSource))).all())
    for row in all_db_rows:
        text = decrypt_sensitive_text(row.rendered_text_encrypted) or ""
        dumped = (
            f"{row.source}|{row.revision}|{row.text_hash}|{row.content_ref_json}|{text}"
        )
        assert secret_prose not in dumped
        assert secret_unsaved not in dumped

    session_id = requests[0].session_id

    # 压缩只推进 covered 边界，不删除历史来源行。
    from assistant import agent_compaction_service as compaction_service

    async def _fake_summary(_system: str, _user_text: str) -> str:
        return "简短摘要"

    async with factory() as db:
        compacted = await compaction_service.compact_session(
            db,
            session_id=session_id,
            user_id="u1",
            complete_fn=_fake_summary,
        )
        await db.commit()
    assert compacted.outcome == "compacted"
    async with factory() as db:
        after_compact = int(
            (
                await db.scalar(
                    select(func.count())
                    .select_from(AgentContextSource)
                    .where(AgentContextSource.session_id == session_id)
                )
            )
            or 0
        )
    assert after_compact == len(all_db_rows)

    # 会话范围删除（清空归档会话/删书/删账号共用）：来源行全部清除。
    async with factory() as db:
        before = int(
            (
                await db.scalar(
                    select(func.count())
                    .select_from(AgentContextSource)
                    .where(AgentContextSource.session_id == session_id)
                )
            )
            or 0
        )
        assert before == len(all_rows)
        counts = await repo.delete_session_contents(db, session_id, user_id="u1")
        await db.commit()
        after = int(
            (
                await db.scalar(
                    select(func.count())
                    .select_from(AgentContextSource)
                    .where(AgentContextSource.session_id == session_id)
                )
            )
            or 0
        )
    assert counts["agent_context_sources"] == before
    assert after == 0


def test_executor_records_context_sources_encrypted_and_no_leak(tmp_path, monkeypatch):
    _run(tmp_path, lambda factory: _recording_scenario(factory, tmp_path, monkeypatch))


# ── system 前缀稳定：动态来源变化不改 system hash ────────────────────


async def _prefix_stability_scenario(factory, tmp_path, monkeypatch) -> None:
    await _seed_world(factory, tmp_path)
    client1 = _TextClient([_final("第一轮答复")])
    _patch_client(monkeypatch, client1)
    run1 = await _turn(
        factory,
        "第一轮",
        "ctx-prefix-1",
        snapshot_data={"page": "write", "focus": {"label": "第一章正文"}},
    )
    req1 = (await _requests_for_run(factory, run1))[0]
    rows1 = await _sources_for_request(factory, req1.id)
    text1 = await _source_texts(rows1)

    # 改动态实体：画像、记忆、页面/未保存状态全变；system 前缀不该变。
    async with factory() as db:
        profile = await db.get(WriterProfile, "u1")
        profile.sections_json = json.dumps(
            {"style": "华丽长句", "pacing": "舒缓"}, ensure_ascii=False
        )
        profile.updated_at = "2026-01-02 12:00:00"
        memory = await db.get(BookAgentMemory, "mem-1")
        memory.content = "写作规矩：比喻可以更多。"
        memory.updated_at = "2026-01-02 12:00:00"
        await db.commit()

    client2 = _TextClient([_final("第二轮答复")])
    _patch_client(monkeypatch, client2)
    run2 = await _turn(
        factory,
        "第二轮",
        "ctx-prefix-2",
        snapshot_data={
            "page": "settings",
            "focus": {"label": "角色设定"},
            "unsaved": ["简介"],
        },
    )
    req2 = (await _requests_for_run(factory, run2))[0]
    rows2 = await _sources_for_request(factory, req2.id)
    text2 = await _source_texts(rows2)

    assert req1.system_prompt_hash == req2.system_prompt_hash
    assert client1.calls[0]["system"] == client2.calls[0]["system"]
    assert req1.persona_hash == req2.persona_hash
    # 动态源确实变了（不是无差分）。
    assert text1[source_service.SOURCE_PAGE] != text2[source_service.SOURCE_PAGE]
    assert text1[source_service.SOURCE_PROFILE] != text2[source_service.SOURCE_PROFILE]
    assert text1[source_service.SOURCE_MEMORY] != text2[source_service.SOURCE_MEMORY]
    assert "短句，少形容词" in text1[source_service.SOURCE_PROFILE]
    assert "华丽长句" in text2[source_service.SOURCE_PROFILE]
    assert "少用比喻" in text1[source_service.SOURCE_MEMORY]
    assert "比喻可以更多" in text2[source_service.SOURCE_MEMORY]


def test_system_prefix_hash_unchanged_when_dynamic_sources_change(
    tmp_path, monkeypatch
):
    _run(
        tmp_path,
        lambda factory: _prefix_stability_scenario(factory, tmp_path, monkeypatch),
    )


# ── 回放三路 + 不复活旧状态 + snapshot 按 source 读 ──────────────────


async def _replay_scenario(factory, tmp_path, monkeypatch) -> None:
    await _seed_world(factory, tmp_path)
    client = _TextClient([_final("答复")])
    _patch_client(monkeypatch, client)
    run_id = await _turn(
        factory,
        "问一句",
        "ctx-replay-1",
        snapshot_data={
            "page": "write",
            "focus": {"ref": "vol-1-ch-1", "label": "第一章正文"},
            "unsaved": ["简介"],
        },
    )
    request = (await _requests_for_run(factory, run_id))[0]
    original_rows = await _sources_for_request(factory, request.id)
    original_by_source = {row.source: row for row in original_rows}
    original_texts = await _source_texts(original_rows)

    async with factory() as db:
        items = await source_service.replay_context_sources_for_request(
            db, request.id, user_id="u1"
        )
        by_source = {item["source"]: item for item in items}

        # 页面焦点是瞬时注入 → 加密渲染快照兜底。
        page = by_source[source_service.SOURCE_PAGE]
        assert page["status"] == source_service.STATUS_RECONSTRUCTED_SNAPSHOT
        assert page["via"] == source_service.VIA_RENDERED_SNAPSHOT
        assert page["reconstructed"] is True and page["exact"] is True
        assert page["text"] == original_texts[source_service.SOURCE_PAGE]

        # 记忆/画像/进度：实体版本仍可取得 → content_ref 按 hash 重建。
        for source_name in (
            source_service.SOURCE_MEMORY,
            source_service.SOURCE_PROFILE,
            source_service.SOURCE_PROGRESS,
        ):
            item = by_source[source_name]
            assert item["status"] == source_service.STATUS_RECONSTRUCTED_REF, (
                source_name,
                item,
            )
            assert item["via"] == source_service.VIA_CONTENT_REF
            assert item["text"] == original_texts[source_name]
            assert item["content_ref"]["version"] == item["revision"]

        # 按 source 过滤可读。
        only_page = await source_service.replay_context_sources_for_request(
            db, request.id, user_id="u1", source=source_service.SOURCE_PAGE
        )
        assert [x["source"] for x in only_page] == [source_service.SOURCE_PAGE]

        # 跨账号不可读（不泄漏存在性/内容）。
        assert (
            await source_service.replay_context_sources_for_request(
                db, request.id, user_id="u2"
            )
            == []
        )
        assert (
            await source_service.list_context_sources_for_request(
                db, request.id, user_id="u2"
            )
            == []
        )

    # 改当前实体（记忆/画像 → 改成今天的新状态）。
    async with factory() as db:
        memory = await db.get(BookAgentMemory, "mem-1")
        memory.content = "NEW-CURRENT-STATE-MEMORY"
        memory.updated_at = "2026-01-03 12:00:00"
        profile = await db.get(WriterProfile, "u1")
        profile.sections_json = json.dumps({"style": "NEW-CURRENT-STATE-PROFILE"})
        profile.updated_at = "2026-01-03 12:00:00"
        await db.commit()

    async with factory() as db:
        items2 = await source_service.replay_context_sources_for_request(
            db, request.id, user_id="u1"
        )
        by2 = {item["source"]: item for item in items2}
        memory_item = by2[source_service.SOURCE_MEMORY]
        profile_item = by2[source_service.SOURCE_PROFILE]
        # 版本 hash 核对失败 → 必须用旧渲染快照，不用今天的值。
        assert memory_item["status"] == source_service.STATUS_RECONSTRUCTED_SNAPSHOT
        assert "少用比喻" in memory_item["text"]
        assert "NEW-CURRENT-STATE-MEMORY" not in memory_item["text"]
        assert profile_item["status"] == source_service.STATUS_RECONSTRUCTED_SNAPSHOT
        assert "短句，少形容词" in profile_item["text"]
        assert "NEW-CURRENT-STATE-PROFILE" not in profile_item["text"]

        # 再抹掉记忆快照（人为损坏/丢失）→ 两者都不可得，显式 not_reconstructable。
        memory_row = await db.scalar(
            select(AgentContextSource).where(
                AgentContextSource.id == original_by_source["memory"].id
            )
        )
        memory_row.rendered_text_encrypted = None
        await db.commit()

    async with factory() as db:
        items3 = await source_service.replay_context_sources_for_request(
            db, request.id, user_id="u1", source="memory"
        )
        missing = items3[0]
        assert missing["status"] == source_service.STATUS_NOT_RECONSTRUCTABLE
        assert missing["reconstructed"] is False
        assert missing["via"] is None and missing["text"] is None
        assert missing["label"] == (
            f"无法重建（memory/{original_by_source['memory'].revision}）"
        )
        assert "content_ref_hash_mismatch" in missing["reason"]

        # snapshot：按当前会话最近一条带来源请求回放，可按 source 过滤。
        snap = await snapshot.get_thread_snapshot(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="ch:prose",
            context_source="page",
        )
        assert snap.snapshot is not None
        assert snap.snapshot["context_sources_request_id"] == request.id
        items = snap.snapshot["context_sources"]
        assert [item["source"] for item in items] == ["page"]
        assert items[0]["status"] == source_service.STATUS_RECONSTRUCTED_SNAPSHOT
        assert items[0]["text"] == original_texts["page"]

        snap_all = await snapshot.get_thread_snapshot(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="ch:prose",
        )
        assert snap_all.snapshot is not None
        assert snap_all.snapshot["context_sources_request_id"] == request.id
        assert {item["source"] for item in snap_all.snapshot["context_sources"]} >= {
            "page",
            "memory",
            "profile",
            "progress",
        }


def test_context_source_replay_paths_snapshot_and_not_reconstructable(
    tmp_path, monkeypatch
):
    _run(tmp_path, lambda factory: _replay_scenario(factory, tmp_path, monkeypatch))


# ── 渲染快照长度上限：截断后不得冒称精确重建 ─────────────────────────


async def _truncation_scenario(factory) -> None:
    async with factory() as db:
        session = await repo.create_session(
            db, user_id="u1", novel_id="n1", thread_key="tab", make_current=True
        )
        request = await repo.create_request(
            db, session_id=session.id, run_id="r1", user_id="u1"
        )
        full_text = "长" * (source_service.RENDERED_TEXT_MAX_CHARS + 100)
        await source_service.record_context_sources(
            db,
            request_id=request.id,
            session_id=session.id,
            sources=[
                source_service.make_context_source_draft(
                    "page",
                    full_text,
                    entity_type="page_state",
                    entity_id="write",
                    field="page_note",
                    versioned=False,
                )
            ],
        )
        await db.commit()
        row = (
            await db.scalars(
                select(AgentContextSource).where(
                    AgentContextSource.request_id == request.id
                )
            )
        ).one()
        snapshot_text = decrypt_sensitive_text(row.rendered_text_encrypted)
        assert snapshot_text is not None
        assert len(snapshot_text) == source_service.RENDERED_TEXT_MAX_CHARS
        assert row.rendered_text_bytes == len(snapshot_text.encode("utf-8"))
        # text_hash 仍是完整注入文本的 hash（不是截断版），回放不会当完整文本。
        assert row.text_hash == hashlib.sha256(full_text.encode("utf-8")).hexdigest()
        items = await source_service.replay_context_sources_for_request(
            db, request.id, user_id="u1"
        )
    assert len(items) == 1
    item = items[0]
    assert item["status"] == source_service.STATUS_NOT_RECONSTRUCTABLE
    assert item["reconstructed"] is False and item["text"] is None
    assert "rendered_snapshot_truncated" in item["reason"]
    assert item["label"].startswith("无法重建（page/")


def test_rendered_snapshot_is_length_limited_and_truncation_is_not_exact(tmp_path):
    _run(tmp_path, _truncation_scenario)
